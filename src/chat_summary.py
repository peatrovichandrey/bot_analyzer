"""Формирование автоматической сводки для чата, в котором сидит бот.

Берёт залогированные сообщения из БД, прогоняет их через тот же
``Analyzer``, что и ручной анализ, и собирает HTML-сводку:
основные темы, ключевые решения и активность участников.
"""

import logging
from collections import Counter
from datetime import datetime, timezone
from html import escape

from src.analyzer import Analyzer
from src.database import LoggedMessage
from src.models import Message

logger = logging.getLogger(__name__)

THIN_SEP = "─────────────────"
THICK_SEP = "━━━━━━━━━━━━━━━"

# Иконки по типу ветки (по смыслу темы)
THREAD_TYPE_ICON = {
    "question": "❓",
    "answer": "💡",
    "decision": "✅",
    "discussion": "💬",
    "news": "📢",
    "insight": "🔥",
    "problem": "⚠",
    "task": "📌",
}
# Типы веток, которые считаем «ключевыми» (решения/итоги)
KEY_TYPES = {"decision", "task", "insight", "answer"}

MAX_THEMES = 12
MAX_KEY_MESSAGES = 6
TOP_AUTHORS = 5
MEDALS = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]


def _to_models(messages: list[LoggedMessage]) -> list[Message]:
    out: list[Message] = []
    for m in messages:
        out.append(
            Message(
                id=m.message_id,
                sender_id=m.user_id,
                sender_name=m.user_name or "Аноним",
                text=m.text,
                date=datetime.fromtimestamp(m.ts, tz=timezone.utc),
            )
        )
    return out


def _trim(text: str, limit: int = 160) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


async def build_chat_summary(
    messages: list[LoggedMessage],
    chat_title: str,
    period_label: str,
    analyzer: Analyzer,
) -> str:
    """Собрать текст автосводки (HTML). Возвращает готовое сообщение."""
    models = _to_models(messages)
    by_id = {m.id: m for m in models}

    try:
        threads = await analyzer.analyze(models, chat_title)
    except Exception as e:
        logger.warning("Auto-summary analysis failed for «%s»: %s", chat_title, e)
        threads = []

    n_msgs = len(models)
    authors = Counter(m.sender_name for m in models)
    n_authors = len(authors)

    lines = [
        "📋 <b>АВТОСВОДКА ЧАТА</b>",
        f"<i>«{escape(chat_title)}»</i>",
        THICK_SEP,
        (
            f"🕒 <b>{escape(period_label)}</b>\n"
            f"💬 <b>{n_msgs}</b> сообщ.   "
            f"👥 <b>{n_authors}</b> уч.   "
            f"🧩 <b>{len(threads)}</b> тем"
        ),
        THIN_SEP,
        "",
    ]

    # === Основные темы ===
    lines.append("📌 <b>Темы обсуждений</b>")
    if threads:
        for t in threads[:MAX_THEMES]:
            icon = THREAD_TYPE_ICON.get(t.type, "💬")
            cnt = len(t.message_ids)
            lines.append(f"{icon} <b>{escape(t.comment)}</b> <i>({cnt})</i>")
        if len(threads) > MAX_THEMES:
            lines.append(f"<i>… и ещё {len(threads) - MAX_THEMES} тем</i>")
    else:
        lines.append("<i>Не удалось выделить отдельные темы.</i>")

    # === Ключевые сообщения / решения ===
    key_msgs: list[tuple[str, Message]] = []
    for t in threads:
        if t.type not in KEY_TYPES:
            continue
        icon = THREAD_TYPE_ICON.get(t.type, "✅")
        for mid in t.message_ids:
            msg = by_id.get(mid)
            if msg is not None:
                key_msgs.append((icon, msg))
                break
        if len(key_msgs) >= MAX_KEY_MESSAGES:
            break

    if key_msgs:
        lines.append("")
        lines.append("✅ <b>Ключевые сообщения</b>")
        for icon, msg in key_msgs:
            lines.append(
                f"{icon} <b>{escape(msg.sender_name)}</b>: "
                f"<i>{escape(_trim(msg.text))}</i>"
            )

    # === Активность участников ===
    top = authors.most_common(TOP_AUTHORS)
    if top:
        lines.append("")
        lines.append("📊 <b>Активность участников</b>")
        for i, (name, cnt) in enumerate(top):
            medal = MEDALS[i] if i < len(MEDALS) else f"{i + 1}."
            lines.append(f"{medal} <b>{escape(name)}</b> — <code>{cnt}</code> сообщ.")

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:4000] + "\n\n<i>… сводка обрезана</i>"
    return text
