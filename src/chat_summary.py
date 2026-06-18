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
from src.period import _plural as _pl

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
THREAD_TYPE_LABEL = {
    "question": "Вопрос",
    "answer": "Ответ",
    "decision": "Решение",
    "discussion": "Обсуждение",
    "news": "Анонс",
    "insight": "Инсайт",
    "problem": "Проблема",
    "task": "Задача",
}
# Типы веток, которые считаем «ключевыми» (решения/итоги)
KEY_TYPES = {"decision", "task", "insight", "answer"}

MAX_THEMES = 12
MAX_KEY_MESSAGES = 6
TOP_AUTHORS = 5
MEDALS = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]

# Эмодзи «по смыслу темы» — подбираются по ключевым словам в комментарии.
THEME_KEYWORDS: list[tuple[tuple[str, ...], str]] = [
    (("работ", "задач", "проект", "дедлайн", "релиз", "deploy", "деплой", "баг", "код"), "💼"),
    (("встреч", "событие", "праздник", "вечеринк", "мероприят", "созвон", "митап"), "🎉"),
    (("деньг", "оплат", "счёт", "счет", "бюджет", "цена", "стоимост", "зарплат", "платёж"), "💰"),
    (("путеше", "поездк", "отпуск", "билет", "отель", "виза"), "✈"),
    (("еда", "обед", "ужин", "ресторан", "кафе", "рецепт", "кофе"), "🍽"),
    (("здоров", "врач", "болезн", "спорт", "трениров"), "🏥"),
    (("учеб", "курс", "лекци", "экзамен", "обучен", "книг"), "📚"),
    (("игр", "game", "матч", "турнир"), "🎮"),
    (("новост", "анонс", "объявлен"), "📰"),
    (("вопрос", "помог", "как ", "почему", "что делать"), "❓"),
]

DIGIT_EMOJI = {
    1: "1️⃣", 2: "2️⃣", 3: "3️⃣",
    4: "4️⃣", 5: "5️⃣", 6: "6️⃣",
    7: "7️⃣", 8: "8️⃣", 9: "9️⃣",
}


def _digit(i: int) -> str:
    return DIGIT_EMOJI.get(i, f"#{i}")


def _theme_icon(comment: str, thread_type: str) -> str:
    """Эмодзи для темы: сперва по ключевым словам, затем по типу ветки."""
    low = (comment or "").lower()
    for keywords, emoji in THEME_KEYWORDS:
        if any(k in low for k in keywords):
            return emoji
    return THREAD_TYPE_ICON.get(thread_type, "💬")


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


def _thread_block(i: int, t, msg_by_id: dict[int, Message]) -> list[str]:
    """Блок темы в формате, аналогичном handlers._summary_thread_block."""
    names = sorted({
        m.sender_name for mid in t.message_ids
        if (m := msg_by_id.get(mid)) is not None
    })
    msg_count = len(t.message_ids)
    icon = _theme_icon(t.comment, t.type)
    digit = _digit(i)
    lines = [f"{digit} {icon} <b>{escape(t.comment)}</b>"]
    meta_parts = [
        f"<i>{THREAD_TYPE_LABEL.get(t.type, 'Обсуждение')}</i>",
        f"<code>{msg_count}</code> {_pl(msg_count, 'сообщ.', 'сообщ.', 'сообщ.')}",
    ]
    if names:
        short_names = ', '.join(names[:3])
        if len(names) > 3:
            short_names += f" +{len(names) - 3}"
        meta_parts.append(f"<i>👤 {escape(short_names)}</i>")
    lines.append(f"   <i>└</i> {' · '.join(meta_parts)}")
    lines.append("")
    return lines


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

    # === Шапка (как в handlers._summary_header) ===
    lines = [
        f"📋 <b>СВОДКА ЧАТА</b>",
        f"<i>«{escape(chat_title)}»</i>",
        THICK_SEP,
        (
            f"🕒 <b>{escape(period_label)}</b>   "
            f"💬 <b>{n_msgs}</b> <i>{_pl(n_msgs, 'сообщение', 'сообщения', 'сообщений')}</i>\n"
            f"👥 <b>{n_authors}</b> <i>{_pl(n_authors, 'автор', 'автора', 'авторов')}</i>   "
            f"🧩 <b>{len(threads)}</b> <i>{_pl(len(threads), 'тема', 'темы', 'тем')}</i>"
        ),
        THIN_SEP,
        "",
    ]

    # === Темы (нумерованные, как в handlers) ===
    if threads:
        for i, t in enumerate(threads[:MAX_THEMES], 1):
            lines.extend(_thread_block(i, t, by_id))
        if len(threads) > MAX_THEMES:
            lines.append(
                f"<i>… и ещё {len(threads) - MAX_THEMES} "
                f"{_pl(len(threads) - MAX_THEMES, 'тема', 'темы', 'тем')}</i>"
            )
            lines.append("")
    else:
        lines.append("<i>Не удалось выделить отдельные темы.</i>")
        lines.append("")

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
        lines.append("✅ <b>Ключевые сообщения</b>")
        for icon, msg in key_msgs:
            lines.append(
                f"{icon} <b>{escape(msg.sender_name)}</b>: "
                f"<i>{escape(_trim(msg.text))}</i>"
            )
        lines.append("")

    # === Активность участников ===
    top = authors.most_common(TOP_AUTHORS)
    if top:
        lines.append("📊 <b>Активность участников</b>")
        for i, (name, cnt) in enumerate(top):
            medal = MEDALS[i] if i < len(MEDALS) else f"{i + 1}."
            lines.append(f"{medal} <b>{escape(name)}</b> — <code>{cnt}</code> сообщ.")
        lines.append("")

    text = "\n".join(lines)
    if len(text) > 4000:
        text = text[:4000] + "\n\n<i>… сводка обрезана</i>"
    return text
