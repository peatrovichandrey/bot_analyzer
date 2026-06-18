"""Формирование автоматической сводки для чата, в котором сидит бот.

Берёт залогированные сообщения из БД, прогоняет их через тот же
``Analyzer``, что и ручной анализ, и собирает HTML-сводку:
основные темы, ключевые решения и активность участников.
"""

import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from src.analyzer import Analyzer
from src.database import LoggedMessage
from src.models import Message
from src.period import _plural as _pl

logger = logging.getLogger(__name__)

THIN_SEP = "─────────────────"
THICK_SEP = "━━━━━━━━━━━━━━━"
TELEGRAM_TEXT_LIMIT = 4096
THREAD_PREVIEW_LIMIT = 3800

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
KEY_TYPES = {"decision", "task", "insight", "answer"}

MAX_THEMES = 12
MAX_KEY_MESSAGES = 6
TOP_AUTHORS = 5
MEDALS = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
THREADS_PER_PAGE = 8
THEME_BTN_MAXLEN = 40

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


@dataclass
class SummaryResult:
    """Результат автосводки: текст + данные для интерактивных кнопок."""
    text: str
    threads: list
    messages: list[Message]
    chat_title: str


def _digit(i: int) -> str:
    return DIGIT_EMOJI.get(i, f"#{i}")


def _theme_icon(comment: str, thread_type: str) -> str:
    low = (comment or "").lower()
    for keywords, emoji in THEME_KEYWORDS:
        if any(k in low for k in keywords):
            return emoji
    return THREAD_TYPE_ICON.get(thread_type, "💬")


def _theme_btn_label(thread) -> str:
    text = " ".join((thread.comment or "Тема").split())
    if len(text) > THEME_BTN_MAXLEN:
        text = text[: THEME_BTN_MAXLEN - 1].rstrip() + "…"
    return text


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


def _page_count(total: int) -> int:
    return max(1, (total + THREADS_PER_PAGE - 1) // THREADS_PER_PAGE)


def themes_keyboard(threads: list, page: int = 0) -> InlineKeyboardMarkup:
    """Клавиатура списка тем с пагинацией ( для группы)."""
    rows: list[list[InlineKeyboardButton]] = []
    pages = _page_count(len(threads))
    page = max(0, min(page, pages - 1))
    start = page * THREADS_PER_PAGE
    end = min(start + THREADS_PER_PAGE, len(threads))

    for i in range(start, end):
        t = threads[i]
        icon = _theme_icon(t.comment, t.type)
        rows.append([InlineKeyboardButton(
            text=f"{icon} {_theme_btn_label(t)}",
            callback_data=f"gthr:{i}",
        )])

    if pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"gpg:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text="След ▶️", callback_data=f"gpg:{page + 1}"))
        rows.append(nav)

    return InlineKeyboardMarkup(inline_keyboard=rows)


def back_to_themes_button() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад к темам", callback_data="gthr_back")]
    ])


def _format_message(msg: Message) -> str:
    if msg.sender_id:
        sender = f'<b><a href="tg://user?id={msg.sender_id}">{escape(msg.sender_name)}</a></b>'
    else:
        sender = f"<b>{escape(msg.sender_name)}</b>"
    date_str = msg.date.strftime("%d.%m %H:%M")
    txt = escape(msg.text or "")
    plain_len = len(msg.text or "")
    quote_tag = "blockquote expandable" if plain_len > 350 else "blockquote"
    return (
        f"👤 {sender}  <i>· {date_str}</i>\n"
        f"<{quote_tag}>{txt}</blockquote>"
    )


def build_thread_detail(thread, messages: list[Message], idx: int) -> str:
    """Текст темы со всеми сообщениями (для показа по кнопке)."""
    n = len(thread.message_ids)
    icon = _theme_icon(thread.comment, thread.type)
    label = THREAD_TYPE_LABEL.get(thread.type, "Обсуждение")
    header = [
        f"{icon} <b>{escape(thread.comment)}</b>",
        f"<i>{label}</i>  ·  <code>{n}</code> <i>{_pl(n, 'сообщение', 'сообщения', 'сообщений')}</i>",
        THIN_SEP,
        "",
        "💬 <b>Сообщения по теме</b>",
    ]

    preview_parts = header[:]
    shown = 0
    for mid in thread.message_ids:
        msg = next((m for m in messages if m.id == mid), None)
        if msg is None:
            continue
        html_block = _format_message(msg)
        candidate = "\n".join([*preview_parts, "", html_block])
        if len(candidate) <= THREAD_PREVIEW_LIMIT:
            preview_parts.extend(["", html_block])
            shown += 1

    if shown < n:
        preview_parts.extend([
            "",
            f"<i>Показано {shown} из {n} "
            f"{_pl(n, 'сообщения', 'сообщений', 'сообщений')}.</i>",
        ])

    preview = "\n".join(preview_parts)
    if len(preview) > TELEGRAM_TEXT_LIMIT:
        preview = preview[:THREAD_PREVIEW_LIMIT] + "\n\n<i>… тема обрезана</i>"
    return preview


async def build_chat_summary(
    messages: list[LoggedMessage],
    chat_title: str,
    period_label: str,
    analyzer: Analyzer,
) -> SummaryResult:
    """Собрать текст автосводки (HTML) + данные для интерактивных кнопок."""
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

    return SummaryResult(
        text=text,
        threads=threads,
        messages=models,
        chat_title=chat_title,
    )
