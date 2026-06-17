import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict

from config import config
from src.models import Message, ThreadGroup

logger = logging.getLogger(__name__)

# Кэш результатов анализа: ключ = чат + диапазон id сообщений → список тем.
# Один и тот же набор сообщений (повторная сводка, двойной клик, тик
# планировщика) не пересчитывается заново через LLM.
ANALYSIS_CACHE_MAX = 64

PROMPT_TEMPLATE = (
    'Выдели ключевые обсуждения из {count} сообщений чата «{chat_title}».\n'
    'Сгруппируй по темам. Типы: question, answer, decision, discussion, news, insight, problem, task\n'
    'Ответ — ТОЛЬКО JSON:\n'
    '{{"threads": [{{"message_ids": [1,2,3], "type": "decision", "comment": "суть"}}]}}\n\n'
    '{messages}'
)

VALID_THREAD_TYPES = {
    "question", "answer", "decision", "discussion",
    "news", "insight", "problem", "task",
}

# === Thresholds tuned for speed ===
CHUNK_THRESHOLD = 200       # above this — chunk and parallelize
CHUNK_SIZE = 100            # messages per chunk (smaller = faster AI response)
MAX_PARALLEL_CHUNKS = 15    # cap concurrency
MIN_OUTPUT_TOKENS = 800
MAX_OUTPUT_TOKENS = 2000
AI_TIMEOUT = 60             # seconds per AI call

# Trivial / noise messages — filtered before sending to AI
_TRIVIAL_EXACT = {
    "ок", "ок.", "окей", "окей.", "ok", "ok.", "okay",
    "+1", "+", "-1", "плюс", "плюсую",
    "да", "нет", "ага", "угу", "не", "неа",
    "понял", "понятно", "пон", "ясно", "got it",
    "спасибо", "спс", "пасиб", "thanks", "thx",
    "привет", "хай", "hi", "hello", "hey", "здравствуйте",
    "хорошо", "норм", "круто", "класс", "топ", "база",
    "lol", "lmao", "хах", "ахах", "хаха", "лол",
    "👍", "👎", "❤", "🔥", "✅", "💯", "🙏",
}
_EMOJI_ONLY_RE = re.compile(
    r"^[\s\W\d_"
    r"\U0001F300-\U0001FAFF"
    r"\U00002600-\U000027BF"
    r"\U0001F000-\U0001F2FF]+$"
)


def is_trivial(msg: Message) -> bool:
    """True if message is too short or fillery to be worth sending to AI."""
    if msg.has_media and msg.media_type in {"документ", "фото", "видео", "GIF", "аудио"}:
        return False
    if msg.has_media and msg.media_type == "стикер":
        return True
    text = (msg.text or "").strip()
    if not text:
        return True
    low = text.lower().rstrip("!?.,…")
    if low in _TRIVIAL_EXACT:
        return True
    if len(text) <= 10:
        return True
    if _EMOJI_ONLY_RE.match(text) and len(text) < 30:
        return True
    return False


def filter_messages(messages: list[Message]) -> list[Message]:
    return [m for m in messages if not is_trivial(m)]

RETRY_PROMPT_TEMPLATE = (
    'Выбери ВАЖНЫЕ сообщения. Верни ТОЛЬКО их ID числами через запятую.\n'
    'Пример: 2, 3, 4\n\n'
    '{messages}\n\n'
    'ID:'
)


def _fmt(msg: Message) -> str:
    tag = ""
    if msg.has_media and msg.media_type:
        if msg.text != f"[{msg.media_type}]":
            tag = f" [{msg.media_type}]"
    return f"[{msg.id}] {msg.sender_name}: {msg.text}{tag}"


def build_prompt(messages: list[Message], chat_title: str) -> str:
    return PROMPT_TEMPLATE.format(
        chat_title=chat_title,
        count=len(messages),
        messages="\n".join(_fmt(m) for m in messages),
    )


def build_retry_prompt(messages: list[Message]) -> str:
    return RETRY_PROMPT_TEMPLATE.format(
        messages="\n".join(_fmt(m) for m in messages),
    )


def _strip_fences(s: str) -> str:
    s = s.strip()
    s = re.sub(r"^```(?:json)?\s*\n?", "", s)
    s = re.sub(r"\n?\s*```$", "", s)
    return s.strip()


def _first_json(text: str) -> dict | None:
    s = _strip_fences(text)

    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass

    try:
        start = s.index("{")
    except ValueError:
        return None

    # Balanced-brace scan respecting strings
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(s[start : i + 1])
                except json.JSONDecodeError:
                    return None

    # Truncated JSON — try to auto-close
    return _try_recover_truncated(s, start, depth, in_str)


def _try_recover_truncated(s: str, start: int, depth: int, in_str: bool) -> dict | None:
    """Best-effort recovery of a JSON that was cut off mid-stream."""
    body = s[start:]
    # Drop the last (likely partial) object/array item to make it parseable
    # Strategy: find last comma at top-of-stack level, cut there, then close.
    if in_str:
        # Cut everything after the last unescaped quote we can find
        last_q = body.rfind('"')
        if last_q != -1:
            body = body[:last_q]

    # Trim trailing comma/whitespace
    body = re.sub(r"[,\s]+$", "", body)

    # Recount braces/brackets ignoring strings
    open_curly = 0
    open_sq = 0
    in_str2 = False
    esc2 = False
    for ch in body:
        if esc2:
            esc2 = False
            continue
        if ch == "\\":
            esc2 = True
            continue
        if ch == '"':
            in_str2 = not in_str2
            continue
        if in_str2:
            continue
        if ch == "{":
            open_curly += 1
        elif ch == "}":
            open_curly -= 1
        elif ch == "[":
            open_sq += 1
        elif ch == "]":
            open_sq -= 1

    # Close everything in the right order
    tail = ""
    for _ in range(open_sq):
        tail += "]"
    for _ in range(open_curly):
        tail += "}"

    candidate = body + tail
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        pass

    # Last resort — drop the last item: cut at the last "}," at top level
    # then close.
    # Find a safe cut: rightmost "}," before any unclosed thing
    idx = candidate.rfind("},")
    while idx != -1:
        trial = candidate[: idx + 1]  # keep the }
        # close arrays/objects after
        # Count open again on trial
        oc = 0; os_ = 0; in_s = False; e = False
        for ch in trial:
            if e:
                e = False; continue
            if ch == "\\":
                e = True; continue
            if ch == '"':
                in_s = not in_s; continue
            if in_s:
                continue
            if ch == "{": oc += 1
            elif ch == "}": oc -= 1
            elif ch == "[": os_ += 1
            elif ch == "]": os_ -= 1
        try:
            return json.loads(trial + "]" * os_ + "}" * oc)
        except json.JSONDecodeError:
            idx = candidate.rfind("},", 0, idx)
    return None


_THREAD_OBJ_RE = re.compile(
    r'\{[^{}]*?"message_ids"\s*:\s*\[([0-9,\s]*)\][^{}]*?"comment"\s*:\s*"([^"]+)"[^{}]*?\}'
    r'|'
    r'\{[^{}]*?"comment"\s*:\s*"([^"]+)"[^{}]*?"message_ids"\s*:\s*\[([0-9,\s]*)\][^{}]*?\}',
    re.DOTALL,
)
_TYPE_NEAR_RE = re.compile(r'"type"\s*:\s*"([a-z]+)"')


def _regex_extract_threads(raw: str, valid_ids: set[int]) -> list[ThreadGroup]:
    """Last-resort regex parser — pulls message_ids/comment pairs from broken JSON."""
    out: list[ThreadGroup] = []
    for m in _THREAD_OBJ_RE.finditer(raw):
        ids_str, comment, comment2, ids_str2 = m.group(1), m.group(2), m.group(3), m.group(4)
        ids_text = ids_str if ids_str is not None else ids_str2
        comment_text = (comment or comment2 or "").strip()
        if not ids_text or not comment_text:
            continue
        ids = [int(n) for n in re.findall(r"\d+", ids_text) if int(n) in valid_ids]
        if not ids:
            continue
        ttype = "discussion"
        type_match = _TYPE_NEAR_RE.search(m.group(0))
        if type_match and type_match.group(1) in VALID_THREAD_TYPES:
            ttype = type_match.group(1)
        out.append(ThreadGroup(message_ids=ids, comment=comment_text, type=ttype))
    return out


def parse_threads(raw: str, valid_ids: set[int]) -> list[ThreadGroup]:
    logger.info("AI response (first 500 chars): %s", raw[:500])

    data = _first_json(raw)
    items: list = []
    if data is None:
        logger.warning("No parseable JSON, trying regex fallback")
        fallback = _regex_extract_threads(raw, valid_ids)
        if fallback:
            logger.info("Regex fallback found %d threads", len(fallback))
        return fallback

    items = data.get("threads") or data.get("thread") or []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        items = []

    out = []
    for t in items:
        if not isinstance(t, dict):
            continue

        raw_ids = t.get("message_ids") or t.get("message_id") or []
        if isinstance(raw_ids, (int, str)):
            raw_ids = [raw_ids]
        if not isinstance(raw_ids, list):
            continue

        ids = []
        for i in raw_ids:
            if isinstance(i, int) and i in valid_ids:
                ids.append(i)
            elif isinstance(i, str):
                try:
                    p = int(i)
                    if p in valid_ids:
                        ids.append(p)
                except ValueError:
                    pass

        comment = (t.get("comment") or "").strip()
        ttype = (t.get("type") or "discussion").strip().lower()
        if ttype not in VALID_THREAD_TYPES:
            ttype = "discussion"
        if ids and comment:
            out.append(ThreadGroup(message_ids=ids, comment=comment, type=ttype))

    if not out:
        # JSON was parsed but had no usable threads — try regex on raw text
        out = _regex_extract_threads(raw, valid_ids)
        if out:
            logger.info("Regex fallback (post-JSON) found %d threads", len(out))

    return out


def parse_ids_from_list(raw: str, valid_ids: set[int]) -> list[int]:
    """Parse a comma-separated list of IDs from AI retry response."""
    nums = re.findall(r"\d+", raw)
    return [int(n) for n in nums if int(n) in valid_ids]


def _estimate_tokens(messages: list[Message]) -> int:
    """Output tokens budget — scaled with input size, but capped."""
    base = 800 + len(messages) * 12
    return max(MIN_OUTPUT_TOKENS, min(MAX_OUTPUT_TOKENS, base))


class Analyzer:
    def __init__(self):
        from openai import AsyncOpenAI

        self.client = AsyncOpenAI(
            api_key=config.openrouter_api_key or "ollama",
            base_url=config.ai_base_url,
            default_headers={
                "HTTP-Referer": "https://github.com/peatrovichandrey/bot_analyzer",
                "X-Title": "Bot Analyzer",
            },
        )
        # LRU-кэш результатов анализа (см. ANALYSIS_CACHE_MAX)
        self._cache: "OrderedDict[str, list[ThreadGroup]]" = OrderedDict()

    @staticmethod
    def _cache_key(messages: list[Message], chat_title: str) -> str:
        ids = ",".join(str(m.id) for m in sorted(messages, key=lambda m: m.id))
        raw = f"{chat_title}|{len(messages)}|{ids}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> "list[ThreadGroup] | None":
        result = self._cache.get(key)
        if result is not None:
            self._cache.move_to_end(key)
        return result

    def _cache_put(self, key: str, value: list[ThreadGroup]) -> None:
        self._cache[key] = value
        self._cache.move_to_end(key)
        while len(self._cache) > ANALYSIS_CACHE_MAX:
            self._cache.popitem(last=False)

    async def _call(self, prompt: str, temp: float = 0.3, tokens: int = MAX_OUTPUT_TOKENS) -> str:
        """Send a single user message (no system prompt) for better compat."""
        try:
            resp = await asyncio.wait_for(
                self.client.chat.completions.create(
                    model=config.ai_model,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=temp,
                    max_tokens=tokens,
                ),
                timeout=AI_TIMEOUT,
            )
            return resp.choices[0].message.content or ""
        except asyncio.TimeoutError:
            logger.warning("AI call timed out after %ds", AI_TIMEOUT)
            return ""

    async def _analyze_chunk(
        self, messages: list[Message], chat_title: str,
    ) -> list[ThreadGroup]:
        """Analyze a single chunk — used directly for small chats or per-chunk in parallel mode."""
        valid_ids = {m.id for m in messages}
        prompt = build_prompt(messages, chat_title)
        tokens = _estimate_tokens(messages)

        raw = await self._call(prompt, tokens=tokens)
        result = parse_threads(raw, valid_ids)
        if result:
            return result

        logger.info("Chunk empty, using heuristic fallback")
        return []

    async def analyze(
        self,
        messages: list[Message],
        chat_title: str = "Чат",
        on_progress: callable = None,
    ) -> list[ThreadGroup]:
        if not messages:
            return []

        # Step 0: кэш по диапазону сообщений — не пересчитываем одно и то же
        cache_key = self._cache_key(messages, chat_title)
        cached = self._cache_get(cache_key)
        if cached is not None:
            logger.info("Analysis cache hit (%d threads)", len(cached))
            return cached

        # Step 1: cheap pre-filter
        filtered = filter_messages(messages)
        dropped = len(messages) - len(filtered)
        if dropped:
            logger.info(
                "Pre-filter dropped %d trivial messages (%d → %d)",
                dropped, len(messages), len(filtered),
            )
        if not filtered:
            return _heuristic_fallback(messages)

        try:
            t0 = time.monotonic()
            if len(filtered) <= CHUNK_THRESHOLD:
                logger.info("Single-call analysis: %d messages", len(filtered))
                result = await self._analyze_chunk(filtered, chat_title)
            else:
                logger.info(
                    "Parallel analysis: %d messages → %d-chunks",
                    len(filtered), CHUNK_SIZE,
                )
                result = await self._analyze_parallel(filtered, chat_title, on_progress)
            logger.info(
                "AI analysis done in %.1fs — %d threads",
                time.monotonic() - t0, len(result),
            )

            if result:
                # Кэшируем только успешный AI-результат (эвристику — нет,
                # чтобы при сбое модели повтор анализа мог попробовать снова).
                self._cache_put(cache_key, result)
                return result

            logger.warning("AI failed all attempts — using heuristic fallback")
            return _heuristic_fallback(messages)
        except Exception as e:
            logger.error("AI API error: %s", e)
            raise RuntimeError(f"Ошибка AI: {e}") from e

    async def _analyze_parallel(
        self, messages: list[Message], chat_title: str, on_progress: callable = None,
    ) -> list[ThreadGroup]:
        """Split messages into chunks and run analyses in parallel."""
        chunks = [
            messages[i:i + CHUNK_SIZE]
            for i in range(0, len(messages), CHUNK_SIZE)
        ]
        sem = asyncio.Semaphore(MAX_PARALLEL_CHUNKS)
        completed = 0

        async def run_chunk(idx: int, chunk: list[Message]) -> list[ThreadGroup]:
            nonlocal completed
            async with sem:
                label = f"{chat_title} (ч.{idx + 1}/{len(chunks)})"
                try:
                    result = await self._analyze_chunk(chunk, label)
                    completed += 1
                    if on_progress:
                        await on_progress(completed, len(chunks), result)
                    return result
                except Exception as e:
                    logger.warning("Chunk %d failed: %s", idx + 1, e)
                    completed += 1
                    if on_progress:
                        await on_progress(completed, len(chunks), [])
                    return []

        results = await asyncio.gather(*[
            run_chunk(i, c) for i, c in enumerate(chunks)
        ])
        merged: list[ThreadGroup] = []
        for r in results:
            merged.extend(r)
        return merged


def _heuristic_fallback(messages: list[Message]) -> list[ThreadGroup]:
    """When AI fails completely — group remaining messages by simple rules.

    1. All messages with media/documents → one bucket.
    2. Long text messages (>80 chars) → one bucket.
    3. Top-3 most active authors → bucket each.
    """
    from collections import Counter

    out: list[ThreadGroup] = []

    media_ids = [m.id for m in messages if m.has_media]
    if media_ids:
        out.append(ThreadGroup(
            message_ids=media_ids[:50],
            comment=f"Сообщения с медиа ({len(media_ids)} шт.)",
            type="news",
        ))

    long_ids = [m.id for m in messages if len(m.text) > 80 and not m.has_media]
    if long_ids:
        out.append(ThreadGroup(
            message_ids=long_ids[:50],
            comment=f"Длинные сообщения ({len(long_ids)} шт.)",
            type="discussion",
        ))

    counts = Counter(m.sender_name for m in messages)
    top_authors = [a for a, _ in counts.most_common(3)]
    for author in top_authors:
        ids = [m.id for m in messages if m.sender_name == author][:30]
        if len(ids) >= 3:
            out.append(ThreadGroup(
                message_ids=ids,
                comment=f"Сообщения от {author}",
                type="discussion",
            ))

    if not out:
        # Absolute last resort — first 20 messages
        out.append(ThreadGroup(
            message_ids=[m.id for m in messages[:20]],
            comment="Все собранные сообщения",
            type="discussion",
        ))

    logger.info("Heuristic fallback produced %d threads", len(out))
    return out
