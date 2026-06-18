import asyncio
import logging
from dataclasses import dataclass
from html import escape
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from config import config
from src.analyzer import Analyzer
from src.message_mapper import entities_to_html
from src.models import ThreadGroup, Message as M
from src.period import Period, parse_period, _plural as _pl
from src.stats import build_stats
from src.user_client import UserClient

logger = logging.getLogger(__name__)

START_IMAGE_PATH = Path(__file__).resolve().parent.parent / "assets" / "start-banner.png"
CHANNEL_CHECK_CALLBACK = "sub:check"
SUBSCRIBED_STATUSES = {"member", "administrator", "creator"}
UNSUBSCRIBED_STATUSES = {"left", "kicked", "restricted"}


@dataclass(frozen=True)
class SubscriptionCheck:
    ok: bool
    can_check: bool = True
    reason: str = ""

# (label, hours)
DATE_RANGES: list[tuple[str, int]] = [
    ("12 ч", 12),
    ("1 день", 24),
    ("3 дня", 72),
    ("неделя", 168),
    ("2 недели", 336),
]
HTML_PARSE = "HTML"
TELEGRAM_TEXT_LIMIT = 4096
SUMMARY_PREVIEW_LIMIT = 3600
THREAD_PREVIEW_LIMIT = 3800

PROGRESS_STEPS = 4
DIGIT_EMOJI = {
    1: "1️⃣", 2: "2️⃣", 3: "3️⃣",
    4: "4️⃣", 5: "5️⃣", 6: "6️⃣",
    7: "7️⃣", 8: "8️⃣", 9: "9️⃣",
}

# Иконки и подписи для типов веток
THREAD_TYPE_ICON = {
    "question":   "❓",
    "answer":     "💡",
    "decision":   "✅",
    "discussion": "💬",
    "news":       "📢",
    "insight":    "🔥",
    "problem":    "⚠",
    "task":       "📌",
}
THREAD_TYPE_LABEL = {
    "question":   "Вопрос",
    "answer":     "Ответ",
    "decision":   "Решение",
    "discussion": "Обсуждение",
    "news":       "Анонс",
    "insight":    "Инсайт",
    "problem":    "Проблема",
    "task":       "Задача",
}

THIN_SEP = "─────────────────"
THICK_SEP = "━━━━━━━━━━━━━━━"

# Сколько тем-кнопок показываем на одной странице
THREADS_PER_PAGE = 8
# Максимальная длина подписи кнопки темы
THEME_BTN_MAXLEN = 40

# Эмодзи «по смыслу темы» — подбираются по ключевым словам в комментарии.
# Если совпадений нет, используется иконка по типу ветки (THREAD_TYPE_ICON).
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


def _required_channel_username() -> str:
    raw = (config.required_channel or "").strip()
    if not raw:
        return ""
    if raw.startswith("https://t.me/"):
        raw = raw.removeprefix("https://t.me/")
    elif raw.startswith("http://t.me/"):
        raw = raw.removeprefix("http://t.me/")
    return raw.strip("/").lstrip("@")


def _required_channel_id() -> str:
    username = _required_channel_username()
    return f"@{username}" if username else ""


def _required_channel_url() -> str:
    username = _required_channel_username()
    return f"https://t.me/{username}" if username else "https://t.me/sutbot_chn"


def _subscription_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=_required_channel_url())],
        [InlineKeyboardButton(text="✅ Проверить подписку", callback_data=CHANNEL_CHECK_CALLBACK)],
    ])


def _subscription_required_text() -> str:
    return (
        "🔒 <b>Сначала подпишись на канал СутьБота</b>\n\n"
        f"Канал: <a href=\"{escape(_required_channel_url())}\">{escape(_required_channel_id())}</a>\n\n"
        "После подписки нажми кнопку <b>«Проверить подписку»</b>."
    )


def _subscription_check_failed_text(reason: str = "") -> str:
    details = f"\n\n<code>{escape(reason)}</code>" if reason else ""
    return (
        "⚠️ <b>Не могу проверить подписку на канал.</b>\n\n"
        "Добавьте бота администратором в канал "
        f"<a href=\"{escape(_required_channel_url())}\">{escape(_required_channel_id())}</a> "
        "и попробуйте ещё раз."
        f"{details}"
    )


def _digit(i: int) -> str:
    return DIGIT_EMOJI.get(i, f"#{i}")


def _theme_icon(thread: ThreadGroup) -> str:
    """Эмодзи для темы: сперва по ключевым словам, затем по типу ветки."""
    low = (thread.comment or "").lower()
    for keywords, emoji in THEME_KEYWORDS:
        if any(k in low for k in keywords):
            return emoji
    return THREAD_TYPE_ICON.get(thread.type, "💬")


def _theme_btn_label(thread: ThreadGroup) -> str:
    text = " ".join((thread.comment or "Тема").split())
    if len(text) > THEME_BTN_MAXLEN:
        text = text[: THEME_BTN_MAXLEN - 1].rstrip() + "…"
    return text


def _date_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for label, hours in DATE_RANGES:
        row.append(InlineKeyboardButton(text=label, callback_data=f"hours:{hours}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="✖ Отмена", callback_data="cancel_pick")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _page_count(total: int) -> int:
    return max(1, (total + THREADS_PER_PAGE - 1) // THREADS_PER_PAGE)


def _themes_keyboard(threads: list[ThreadGroup], page: int = 0) -> InlineKeyboardMarkup:
    """Список тем в виде именованных кнопок с эмодзи + пагинация."""
    rows: list[list[InlineKeyboardButton]] = []
    pages = _page_count(len(threads))
    page = max(0, min(page, pages - 1))
    start = page * THREADS_PER_PAGE
    end = min(start + THREADS_PER_PAGE, len(threads))

    for i in range(start, end):
        t = threads[i]
        rows.append([InlineKeyboardButton(
            text=f"{_theme_icon(t)} {_theme_btn_label(t)}",
            callback_data=f"thr:{i}",
        )])

    if pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"pg:{page - 1}"))
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{pages}", callback_data="noop"))
        if page < pages - 1:
            nav.append(InlineKeyboardButton(text="След ▶️", callback_data=f"pg:{page + 1}"))
        rows.append(nav)

    rows.append([
        InlineKeyboardButton(text="📊 Статистика", callback_data="stats"),
        InlineKeyboardButton(text="🔄 Обновить", callback_data="refresh"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _back_to_themes_button() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад к темам", callback_data="back")]
    ])


def _stats_close_button() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✖ Закрыть статистику", callback_data="stats_close")]
    ])


START_CAPTION = (
    "✨ <b>СутьБот</b> ✨\n"
    "<i>Извлекает суть из чата — ключевые сообщения с кратким комментарием.</i>\n\n"
    "📢 <b>Перед использованием подпишись на канал:</b>\n"
    f"<a href=\"{escape(_required_channel_url())}\">{escape(_required_channel_id())}</a>\n\n"
    "📌 <b>Как пользоваться</b>\n"
    "  <b>1.</b> Отправь ссылку на чат\n"
    "  <b>2.</b> Выбери период <i>(или напиши свой: «12 часов», «300 дней»)</i>\n"
    "  <b>3.</b> Получи разбитую по темам сводку\n\n"
    "📖 Команды: /help · /cancel"
)

HELP_TEXT = (
    "📚 <b>СПРАВКА</b>\n"
    "─────────────────\n\n"
    "🔗 <b>Ссылки</b>\n"
    "<blockquote>"
    "Публичные: <code>t.me/имя_чата</code>\n"
    "Приватные: <code>t.me/+xxxxxx</code>"
    "</blockquote>\n"
    "🕒 <b>Период анализа</b>\n"
    "<blockquote>"
    "Кнопкой <b>или</b> вручную:\n"
    "• <code>12 часов</code> · <code>2 дня</code> · <code>1 неделя</code>\n"
    "• Короткая запись: <code>5д</code>, <code>12ч</code>, <code>1н</code>\n"
    "• Просто число → дни: <code>3</code> → 3 дня\n"
    "<i>Максимум 365 дней.</i>"
    "</blockquote>\n"
    "⌨️ <b>Команды</b>\n"
    "<blockquote>"
    "/start — начало\n"
    "/help — эта справка\n"
    "/cancel — отменить ожидание периода"
    "</blockquote>\n"
    "🎯 <b>В сводке</b>\n"
    "<blockquote>"
    "📊 Статистика — топ авторов, активные дни/часы\n"
    "🔄 Обновить — перезапустить анализ\n"
    "1️⃣ 2️⃣ 3️⃣ — раскрыть тему с сообщениями"
    "</blockquote>"
)


def _group_summary_instructions(bot_username: str | None) -> str:
    """Инструкция «добавь бота в группу для /summary» (для личных /start и /help).

    Использует реальный @username бота (`bot.me()`), а не зашитую строку.
    """
    handle = f"@{escape(bot_username)}" if bot_username else "этого бота"
    return (
        "👥 <b>СВОДКИ ПРЯМО В ГРУППЕ</b>\n"
        "─────────────────\n"
        f"Добавь {handle} в свой чат — и администратор сможет получать "
        "краткий разбор обсуждений за период.\n\n"
        "📌 <b>Как добавить</b> <i>(только админ чата)</i>\n"
        "<blockquote>"
        "<b>1.</b> Настройки группы → <i>Участники</i> → <i>Добавить</i>\n"
        f"<b>2.</b> Выбери {handle}\n"
        "<b>3.</b> Выдай права администратора <i>(или отключи приватность "
        "у @BotFather)</i> — иначе бот не видит сообщения\n"
        "<b>4.</b> Открой <code>/settings</code> и задай время — автосводка "
        "включится и будет приходить по расписанию"
        "</blockquote>\n"
        "📊 <code>/summary</code> — сводка по запросу в любой момент "
        "<i>(для админов)</i>"
    )


def _progress_bar(step: int, total: int = PROGRESS_STEPS) -> str:
    step = max(0, min(total, step))
    return "🟩" * step + "⬜" * (total - step)


def _progress_text(step: int, label: str, total: int = PROGRESS_STEPS) -> str:
    pct = int(step * 100 / total) if total else 0
    return (
        f"{_progress_bar(step, total)}  <b>{pct}%</b>\n"
        f"<i>Шаг {step} из {total}</i>\n\n"
        f"⏳ {escape(label)}"
    )


def _summary_header(
    chat_title: str, threads: list[ThreadGroup], msgs: list[M], period: Period,
) -> list[str]:
    unique_authors = len({m.sender_name for m in msgs})
    n_msgs = len(msgs)
    n_thr = len(threads)
    return [
        f"📋 <b>СВОДКА ЧАТА</b>",
        f"<i>«{escape(chat_title)}»</i>",
        THICK_SEP,
        (
            f"🕒 <b>{escape(period.label)}</b>   "
            f"💬 <b>{n_msgs}</b> <i>{_pl(n_msgs, 'сообщение', 'сообщения', 'сообщений')}</i>\n"
            f"👥 <b>{unique_authors}</b> <i>{_pl(unique_authors, 'автор', 'автора', 'авторов')}</i>   "
            f"🧩 <b>{n_thr}</b> <i>{_pl(n_thr, 'тема', 'темы', 'тем')}</i>"
        ),
        THIN_SEP,
        "",
    ]


def _summary_thread_block(i: int, t: ThreadGroup, msg_by_id: dict[int, M]) -> list[str]:
    names = sorted({
        m.sender_name for mid in t.message_ids
        if (m := msg_by_id.get(mid)) is not None
    })
    msg_count = len(t.message_ids)
    icon = THREAD_TYPE_ICON.get(t.type, "💬")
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


def _build_summary_texts(
    chat_title: str, threads: list[ThreadGroup], msgs: list[M], period: Period,
) -> tuple[str, str, bool]:
    msg_by_id = {m.id: m for m in msgs}
    preview = _summary_header(chat_title, threads, msgs, period)
    plain = [
        f"Сводка чата: {chat_title}",
        f"Период: {period.label}",
        f"Сообщений: {len(msgs)}",
        f"Тем: {len(threads)}",
        "",
        "Темы",
    ]

    shown_count = 0
    can_add_preview = True
    for i, t in enumerate(threads, 1):
        block = _summary_thread_block(i, t, msg_by_id)
        candidate = "\n".join([*preview, *block])
        if can_add_preview and len(candidate) <= SUMMARY_PREVIEW_LIMIT:
            preview.extend(block)
            shown_count += 1
        else:
            can_add_preview = False

        names = sorted({
            m.sender_name for mid in t.message_ids
            if (m := msg_by_id.get(mid)) is not None
        })
        msg_count = len(t.message_ids)
        plain.extend([
            "",
            f"{i}. {t.comment}",
            f"Тип: {THREAD_TYPE_LABEL.get(t.type, 'Обсуждение')}",
            f"Сообщений в теме: {msg_count}",
        ])
        if names:
            plain.append(f"Авторы: {', '.join(names)}")

    truncated = shown_count < len(threads)
    if truncated:
        preview.extend([
            (
                f"<i>Показано {shown_count} из {len(threads)} "
                f"{_pl(len(threads), 'темы', 'тем', 'тем')}."
                " Полная сводка прикреплена TXT-файлом ниже.</i>"
            )
        ])
    return "\n".join(preview).rstrip(), "\n".join(plain), truncated


def _build_summary(
    chat_title: str, threads: list[ThreadGroup], msgs: list[M], period: Period,
) -> str:
    return _build_summary_texts(chat_title, threads, msgs, period)[0]


MEDIA_ICONS = {
    "фото": "🖼",
    "видео": "🎬",
    "документ": "📎",
    "стикер": "🎭",
    "голосовое": "🎙",
    "аудио": "🎵",
    "GIF": "🌀",
    "видеокружок": "🎥",
}


def _format_message(msg: M, chat_username: str | None = None) -> str:
    if msg.sender_id:
        sender = f'<b><a href="tg://user?id={msg.sender_id}">{escape(msg.sender_name)}</a></b>'
    else:
        sender = f"<b>{escape(msg.sender_name)}</b>"

    date_str = msg.date.strftime("%d.%m %H:%M")
    txt = entities_to_html(msg.text, msg.entities) if msg.entities else escape(msg.text)

    media_badge = ""
    if msg.has_media and msg.media_type:
        icon = MEDIA_ICONS.get(msg.media_type, "📦")
        media_badge = f" <code>{icon} {escape(msg.media_type)}</code>"
        # Если текст — это просто плейсхолдер «[документ]», не дублируем
        if txt == escape(f"[{msg.media_type}]"):
            txt = f"<i>[{escape(msg.media_type)}]</i>"

    # Ссылка на оригинал — только для публичных чатов с @username
    link = ""
    if chat_username:
        link = f'  <a href="https://t.me/{chat_username}/{msg.id}">↗</a>'

    # Длинные сообщения — сворачиваем
    plain_len = len(msg.text or "")
    quote_tag = "blockquote expandable" if plain_len > 350 else "blockquote"

    return (
        f"👤 {sender}  <i>· {date_str}</i>{media_badge}{link}\n"
        f"<{quote_tag}>{txt}</blockquote>"
    )


def _format_message_plain(msg: M, chat_username: str | None = None) -> str:
    date_str = msg.date.strftime("%d.%m %H:%M")
    media = f" [{msg.media_type}]" if msg.media_type else ""
    link = f"\nОригинал: https://t.me/{chat_username}/{msg.id}" if chat_username else ""
    return f"{msg.sender_name} · {date_str}{media}\n{msg.text}{link}"


def _safe_txt_filename(idx: int) -> str:
    return f"thread_{idx + 1}_full.txt"


def _build_thread_texts(
    thread: ThreadGroup,
    messages: list[M],
    idx: int,
    chat_username: str | None,
) -> tuple[str, str, bool]:
    n = len(thread.message_ids)
    icon = _theme_icon(thread)
    label = THREAD_TYPE_LABEL.get(thread.type, "Обсуждение")
    header = [
        f"{icon} <b>{escape(thread.comment)}</b>",
        f"<i>{label}</i>  ·  <code>{n}</code> <i>{_pl(n, 'сообщение', 'сообщения', 'сообщений')}</i>",
        THIN_SEP,
        "",
        "💬 <b>Сообщения по теме</b>",
    ]
    plain_parts = [
        f"Тема {idx + 1}: {thread.comment}",
        f"{label} · {n} {_pl(n, 'сообщение', 'сообщения', 'сообщений')}",
        "",
        "Сообщения по теме",
    ]

    preview_parts = header[:]
    shown = 0
    total = 0
    for mid in thread.message_ids:
        msg = next((m for m in messages if m.id == mid), None)
        if msg is None:
            continue
        total += 1
        html_block = _format_message(msg, chat_username)
        plain_parts.extend(["", _format_message_plain(msg, chat_username)])
        candidate = "\n".join([*preview_parts, "", html_block])
        if len(candidate) <= THREAD_PREVIEW_LIMIT:
            preview_parts.extend(["", html_block])
            shown += 1

    truncated = shown < total
    if truncated:
        preview_parts.extend([
            "",
            (
                f"<i>Показано {shown} из {total} "
                f"{_pl(total, 'сообщения', 'сообщений', 'сообщений')}."
                " Полная тема прикреплена TXT-файлом ниже.</i>"
            ),
        ])

    preview = "\n".join(preview_parts)
    if len(preview) > TELEGRAM_TEXT_LIMIT:
        preview = preview[: THREAD_PREVIEW_LIMIT] + "\n\n<i>Полная тема прикреплена TXT-файлом ниже.</i>"

    return preview, "\n".join(plain_parts), truncated


def create_router(user_client: UserClient, analyzer: Analyzer) -> Router:
    router = Router()
    processing: set[int] = set()
    pending: dict[int, dict] = {}
    sessions: dict[int, dict] = {}
    locks: dict[int, asyncio.Lock] = {}

    def _get_lock(uid: int) -> asyncio.Lock:
        return locks.setdefault(uid, asyncio.Lock())

    async def _check_subscription(bot, uid: int) -> SubscriptionCheck:
        channel_id = _required_channel_id()
        if not channel_id:
            return SubscriptionCheck(ok=True)
        try:
            member = await bot.get_chat_member(channel_id, uid)
            status = str(member.status).rsplit(".", 1)[-1].lower()
            if status in SUBSCRIBED_STATUSES:
                return SubscriptionCheck(ok=True)
            if status in UNSUBSCRIBED_STATUSES:
                return SubscriptionCheck(ok=False)
            return SubscriptionCheck(ok=False, reason=f"unknown status: {status}")
        except TelegramBadRequest as e:
            reason = str(e)
            logger.warning(
                "Subscription check failed for uid=%s channel=%s: %s",
                uid, channel_id, reason,
            )
            lowered = reason.lower()
            if "user not found" in lowered or "member not found" in lowered:
                return SubscriptionCheck(ok=False)
            return SubscriptionCheck(ok=False, can_check=False, reason=reason)
        except Exception as e:
            reason = str(e)
            logger.warning(
                "Subscription check failed for uid=%s channel=%s: %s",
                uid, channel_id, reason,
            )
            return SubscriptionCheck(ok=False, can_check=False, reason=reason)

    async def _ensure_subscription_for_message(msg: Message) -> bool:
        if msg.from_user is None:
            return False
        check = await _check_subscription(msg.bot, msg.from_user.id)
        if check.ok:
            return True
        if not check.can_check:
            await msg.answer(
                _subscription_check_failed_text(check.reason),
                reply_markup=_subscription_keyboard(),
                parse_mode=HTML_PARSE,
                disable_web_page_preview=True,
            )
            return False
        await msg.answer(
            _subscription_required_text(),
            reply_markup=_subscription_keyboard(),
            parse_mode=HTML_PARSE,
            disable_web_page_preview=True,
        )
        return False

    async def _ensure_subscription_for_callback(cq: CallbackQuery) -> bool:
        if cq.from_user is None:
            return False
        check = await _check_subscription(cq.message.bot, cq.from_user.id)
        if check.ok:
            return True
        if not check.can_check:
            await cq.answer("Бот не может проверить канал.", show_alert=True)
            text = _subscription_check_failed_text(check.reason)
        else:
            await cq.answer("Сначала подпишись на канал.", show_alert=True)
            text = _subscription_required_text()
        try:
            await cq.message.answer(
                text,
                reply_markup=_subscription_keyboard(),
                parse_mode=HTML_PARSE,
                disable_web_page_preview=True,
            )
        except Exception:
            pass
        return False

    async def _wipe_session(bot, uid: int) -> None:
        old = sessions.pop(uid, None)
        if not old:
            return
        for key in ("summary_msg_id", "details_msg_id", "stats_msg_id"):
            if mid := old.get(key):
                try:
                    await bot.delete_message(chat_id=uid, message_id=mid)
                except Exception:
                    pass
        for mid in old.get("doc_msg_ids", []):
            try:
                await bot.delete_message(chat_id=uid, message_id=mid)
            except Exception:
                pass

    async def _run_analysis(
        bot, uid: int, link: str, period: Period, status_msg_id: int | None,
    ) -> None:
        async def set_status(step: int, label: str):
            if status_msg_id is None:
                return
            try:
                await bot.edit_message_text(
                    chat_id=uid, message_id=status_msg_id,
                    text=_progress_text(step, label),
                    parse_mode=HTML_PARSE,
                )
            except TelegramBadRequest:
                pass
            except Exception:
                pass

        chat_id: int | None = None
        joined_now = False
        try:
            await set_status(1, "Открываю чат…")
            join = await user_client.join_chat(link)
            chat_id = join.chat_id
            joined_now = join.joined_now

            await set_status(2, "Читаю историю сообщений…")
            messages = await user_client.get_messages(chat_id, hours=period.hours)
            chat_title = await user_client.get_chat_title(chat_id)

            if not messages:
                if status_msg_id is not None:
                    try:
                        await bot.edit_message_text(
                            chat_id=uid, message_id=status_msg_id,
                            text=(
                                f"🤷 В чате «{escape(chat_title)}» нет сообщений за {escape(period.label)}.\n\n"
                                "Можно отправить ещё одну ссылку на чат."
                            ),
                            parse_mode=HTML_PARSE,
                        )
                    except Exception:
                        pass
                return

            await set_status(
                3, f"Прочитано {len(messages)} из «{chat_title}». Анализирую…",
            )

            async def on_chunk_progress(completed: int, total: int, new_threads):
                if status_msg_id is None:
                    return
                try:
                    await bot.edit_message_text(
                        chat_id=uid, message_id=status_msg_id,
                        text=_progress_text(
                            3, f"Анализ: {completed}/{total} чанков готово ({len(new_threads)} тем)"
                        ),
                        parse_mode=HTML_PARSE,
                    )
                except Exception:
                    pass

            threads = await analyzer.analyze(messages, chat_title, on_progress=on_chunk_progress)

            if not threads:
                if status_msg_id is not None:
                    try:
                        await bot.edit_message_text(
                            chat_id=uid, message_id=status_msg_id,
                            text=(
                                f"🤔 Не удалось выделить ветки в «{escape(chat_title)}».\n\n"
                                "Можно отправить ещё одну ссылку на чат."
                            ),
                            parse_mode=HTML_PARSE,
                        )
                    except Exception:
                        pass
                return

            await set_status(4, "Готовлю сводку…")
            if status_msg_id is not None:
                try:
                    await bot.delete_message(chat_id=uid, message_id=status_msg_id)
                except Exception:
                    pass

            chat_username = await user_client.get_chat_username(chat_id)

            summary, full_summary, summary_truncated = _build_summary_texts(
                chat_title, threads, messages, period,
            )
            sent = await bot.send_message(
                chat_id=uid, text=summary,
                reply_markup=_themes_keyboard(threads, 0),
                parse_mode=HTML_PARSE,
                disable_web_page_preview=True,
            )
            initial_doc_msg_ids = []
            if summary_truncated:
                f = BufferedInputFile(
                    full_summary.encode("utf-8"),
                    filename="summary_full.txt",
                )
                doc = await bot.send_document(
                    chat_id=uid,
                    document=f,
                    caption="📄 Полная сводка TXT",
                )
                initial_doc_msg_ids.append(doc.message_id)

            sessions[uid] = {
                "chat_title": chat_title,
                "chat_id": chat_id,
                "chat_username": chat_username,
                "link": link,
                "period": period,
                "messages": messages,
                "threads": threads,
                "page": 0,
                "view": "themes",
                "summary_msg_id": sent.message_id,
                "details_msg_id": None,
                "stats_msg_id": None,
                "doc_msg_ids": initial_doc_msg_ids,
            }

        except ValueError as e:
            if status_msg_id is not None:
                try:
                    await bot.edit_message_text(
                        chat_id=uid, message_id=status_msg_id,
                        text=f"❌ {escape(str(e))}", parse_mode=HTML_PARSE,
                    )
                except Exception:
                    pass
        except RuntimeError as e:
            logger.warning("Process error uid=%s: %s", uid, e)
            if status_msg_id is not None:
                try:
                    await bot.edit_message_text(
                        chat_id=uid, message_id=status_msg_id,
                        text=f"❌ {escape(str(e))}", parse_mode=HTML_PARSE,
                    )
                except Exception:
                    pass
        except Exception:
            logger.exception("Unexpected error uid=%s", uid)
            if status_msg_id is not None:
                try:
                    await bot.edit_message_text(
                        chat_id=uid, message_id=status_msg_id,
                        text=(
                            "❌ Внутренняя ошибка. Попробуйте позже.\n\n"
                            "Можно отправить ещё одну ссылку на чат."
                        ),
                        parse_mode=HTML_PARSE,
                    )
                except Exception:
                    pass
        finally:
            user_client.clear_cache()
            processing.discard(uid)
            if joined_now and chat_id is not None:
                try:
                    left = await user_client.leave_chat(chat_id)
                    if left:
                        logger.info("Left chat %s after analysis", chat_id)
                except Exception:
                    logger.exception("Failed to leave chat %s", chat_id)

    @router.message(Command("start"), F.chat.type == "private")
    async def start(msg: Message):
        check = (
            await _check_subscription(msg.bot, msg.from_user.id)
            if msg.from_user is not None else SubscriptionCheck(ok=False)
        )
        text = START_CAPTION
        if check.ok:
            text += "\n\n✅ <b>Подписка подтверждена.</b> Пришли ссылку на чат."
        elif not check.can_check:
            text += "\n\n" + _subscription_check_failed_text(check.reason)
        else:
            text += "\n\n👇 Подпишись и нажми <b>«Проверить подписку»</b>."
        reply_markup = None if check.ok else _subscription_keyboard()
        if START_IMAGE_PATH.exists():
            await msg.answer_photo(
                FSInputFile(START_IMAGE_PATH),
                caption=text,
                reply_markup=reply_markup,
                parse_mode=HTML_PARSE,
            )
        else:
            await msg.answer(
                text,
                reply_markup=reply_markup,
                parse_mode=HTML_PARSE,
                disable_web_page_preview=True,
            )
        # Отдельным сообщением (caption фото ограничен 1024 символами):
        # как добавить бота в группу для /summary.
        me = await msg.bot.me()
        await msg.answer(
            _group_summary_instructions(me.username),
            parse_mode=HTML_PARSE,
            disable_web_page_preview=True,
        )

    @router.callback_query(F.data == CHANNEL_CHECK_CALLBACK)
    async def check_subscription(cq: CallbackQuery):
        if cq.from_user is None:
            return
        check = await _check_subscription(cq.message.bot, cq.from_user.id)
        if check.ok:
            await cq.answer("Подписка подтверждена ✅", show_alert=True)
            try:
                await cq.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            await cq.message.answer(
                "✅ <b>Готово.</b> Теперь пришли ссылку на чат для анализа.",
                parse_mode=HTML_PARSE,
            )
            return
        if not check.can_check:
            await cq.answer("Бот не может проверить канал.", show_alert=True)
            try:
                await cq.message.answer(
                    _subscription_check_failed_text(check.reason),
                    reply_markup=_subscription_keyboard(),
                    parse_mode=HTML_PARSE,
                    disable_web_page_preview=True,
                )
            except Exception:
                pass
            return
        await cq.answer("Подписка пока не найдена.", show_alert=True)

    @router.message(Command("help"), F.chat.type == "private")
    async def help_cmd(msg: Message):
        if not await _ensure_subscription_for_message(msg):
            return
        me = await msg.bot.me()
        await msg.answer(
            HELP_TEXT + "\n\n" + _group_summary_instructions(me.username),
            parse_mode=HTML_PARSE,
            disable_web_page_preview=True,
        )

    @router.message(Command("cancel"), F.chat.type == "private")
    async def cancel_cmd(msg: Message):
        if msg.from_user is None:
            return
        if not await _ensure_subscription_for_message(msg):
            return
        uid = msg.from_user.id
        had_pending = pending.pop(uid, None) is not None
        was_processing = uid in processing
        if was_processing:
            await msg.answer(
                "⏹ Дождитесь окончания текущего анализа — он скоро завершится.",
            )
            return
        if had_pending:
            await msg.answer("✖ Отменено. Пришлите ссылку на чат, когда понадобится.")
            return
        await msg.answer("Сейчас нечего отменять. Пришлите ссылку, чтобы начать.")

    @router.message(F.chat.type == "private")
    async def text_handler(msg: Message):
        if msg.from_user is None:
            return
        if not await _ensure_subscription_for_message(msg):
            return
        uid = msg.from_user.id
        text = (msg.text or "").strip()
        if not text:
            return

        # If a chat link is already chosen and waiting for period — try parse as period
        state = pending.get(uid)
        if state and state.get("link") and not state.get("period"):
            period = parse_period(text)
            if period is not None:
                if uid in processing:
                    await msg.answer("Уже анализирую, подождите.")
                    return
                processing.add(uid)
                pending.pop(uid, None)
                status = await msg.answer(
                    _progress_text(0, "Подготовка…"),
                    parse_mode=HTML_PARSE,
                )
                asyncio.create_task(
                    _run_analysis(msg.bot, uid, state["link"], period, status.message_id),
                )
                return
            # fallthrough — treat as new link below

        async with _get_lock(uid):
            await _wipe_session(msg.bot, uid)

        pending[uid] = {"link": text, "period": None}
        await msg.answer(
            "🗓 <b>За какой период?</b>\n"
            "<i>Или пришлите свой: «12 часов», «2 дня», «5д»</i>",
            reply_markup=_date_keyboard(),
            parse_mode=HTML_PARSE,
        )

    @router.callback_query(F.data == "cancel_pick")
    async def cancel_pick(cq: CallbackQuery):
        if cq.from_user is None:
            return
        if not await _ensure_subscription_for_callback(cq):
            return
        uid = cq.from_user.id
        pending.pop(uid, None)
        if cq.message:
            try:
                await cq.message.edit_text("✖ Отменено. Пришлите ссылку, чтобы начать заново.")
            except Exception:
                pass
        await cq.answer()

    @router.callback_query(F.data.startswith("hours:"))
    async def choose_hours(cq: CallbackQuery):
        if cq.from_user is None or cq.data is None:
            return
        if not await _ensure_subscription_for_callback(cq):
            return
        uid = cq.from_user.id
        state = pending.get(uid)
        if not state or not state.get("link"):
            await cq.answer("Сначала отправьте ссылку на чат.", show_alert=True)
            return
        if uid in processing:
            await cq.answer("Уже анализирую, подождите.", show_alert=True)
            return
        try:
            hours = int(cq.data.split(":", 1)[1])
        except ValueError:
            await cq.answer("Не понял период.", show_alert=True)
            return
        if hours < 1 or hours > 24 * 30:
            await cq.answer("Период вне допустимых пределов.", show_alert=True)
            return

        period = Period(hours=hours)
        processing.add(uid)
        pending.pop(uid, None)
        await cq.answer()
        status = cq.message
        status_msg_id = status.message_id if status else None
        if status:
            try:
                await status.edit_text(
                    _progress_text(0, "Подготовка…"), parse_mode=HTML_PARSE,
                )
            except Exception:
                pass

        asyncio.create_task(
            _run_analysis(cq.message.bot, uid, state["link"], period, status_msg_id),
        )

    @router.callback_query(F.data == "refresh")
    async def refresh(cq: CallbackQuery):
        if cq.from_user is None:
            return
        if not await _ensure_subscription_for_callback(cq):
            return
        uid = cq.from_user.id
        s = sessions.get(uid)
        if not s:
            await cq.answer("Сессия не найдена. Пришлите ссылку заново.", show_alert=True)
            return
        if uid in processing:
            await cq.answer("Уже анализирую, подождите.", show_alert=True)
            return
        link = s.get("link")
        period = s.get("period")
        if not link or not period:
            await cq.answer("Не хватает данных для обновления.", show_alert=True)
            return

        await cq.answer("Обновляю…")
        bot = cq.message.bot
        await _wipe_session(bot, uid)
        processing.add(uid)
        status = await bot.send_message(
            chat_id=uid,
            text=_progress_text(0, "Подготовка…"),
            parse_mode=HTML_PARSE,
        )
        asyncio.create_task(_run_analysis(bot, uid, link, period, status.message_id))

    @router.callback_query(F.data == "stats")
    async def show_stats(cq: CallbackQuery):
        if cq.from_user is None:
            return
        if not await _ensure_subscription_for_callback(cq):
            return
        uid = cq.from_user.id
        s = sessions.get(uid)
        if not s:
            await cq.answer("Сессия не найдена.", show_alert=True)
            return
        await cq.answer()
        bot = cq.message.bot
        text = build_stats(s["messages"], s["chat_title"])

        if s.get("stats_msg_id"):
            try:
                await bot.delete_message(chat_id=uid, message_id=s["stats_msg_id"])
            except Exception:
                pass
            s["stats_msg_id"] = None
            return

        sent = await bot.send_message(
            chat_id=uid, text=text,
            reply_markup=_stats_close_button(),
            parse_mode=HTML_PARSE,
        )
        s["stats_msg_id"] = sent.message_id

    @router.callback_query(F.data == "stats_close")
    async def close_stats(cq: CallbackQuery):
        if cq.from_user is None:
            return
        if not await _ensure_subscription_for_callback(cq):
            return
        uid = cq.from_user.id
        s = sessions.get(uid)
        if s and s.get("stats_msg_id"):
            try:
                await cq.message.bot.delete_message(chat_id=uid, message_id=s["stats_msg_id"])
            except Exception:
                pass
            s["stats_msg_id"] = None
        else:
            try:
                await cq.message.delete()
            except Exception:
                pass
        await cq.answer()

    @router.callback_query(F.data == "noop")
    async def noop(cq: CallbackQuery):
        if not await _ensure_subscription_for_callback(cq):
            return
        await cq.answer()

    @router.callback_query(F.data.startswith("pg:"))
    async def paginate(cq: CallbackQuery):
        """Перелистывание страниц списка тем."""
        if cq.from_user is None or cq.data is None:
            return
        if not await _ensure_subscription_for_callback(cq):
            return
        uid = cq.from_user.id
        s = sessions.get(uid)
        if not s:
            await cq.answer("Сессия не найдена.", show_alert=True)
            return
        try:
            page = int(cq.data.split(":", 1)[1])
        except (ValueError, IndexError):
            await cq.answer()
            return
        s["page"] = page
        try:
            await cq.message.edit_reply_markup(
                reply_markup=_themes_keyboard(s["threads"], page),
            )
        except TelegramBadRequest:
            pass
        await cq.answer()

    @router.callback_query(F.data.startswith("thr:"))
    async def show_thread(cq: CallbackQuery):
        if cq.from_user is None or cq.data is None:
            return
        if not await _ensure_subscription_for_callback(cq):
            return
        uid = cq.from_user.id

        # Гасим «часики» сразу — до взятия блокировки и любых сетевых вызовов.
        # Иначе при параллельных кликах (пока под локом идёт отправка документов)
        # ответ на callback опаздывает → "query is too old", и кнопка «висит».
        try:
            await cq.answer()
        except Exception:
            pass

        try:
            async with _get_lock(uid):
                s = sessions.get(uid)
                if not s:
                    try:
                        await cq.message.edit_text("Отправьте ссылку на чат заново.")
                    except Exception:
                        pass
                    return

                try:
                    idx = int(cq.data.split(":", 1)[1])
                except (ValueError, IndexError):
                    await cq.answer()
                    return

                threads = s["threads"]
                if idx < 0 or idx >= len(threads):
                    await cq.answer()
                    return

                thread = threads[idx]
                msgs = s["messages"]
                chat_id = s["chat_id"]
                chat_username = s.get("chat_username")
                bot = cq.message.bot

                text, full_text, is_truncated = _build_thread_texts(
                    thread, msgs, idx, chat_username,
                )
                docs = []
                for mid in thread.message_ids:
                    msg = next((m for m in msgs if m.id == mid), None)
                    if msg is not None and msg.media_type == "документ":
                        docs.append(msg)

                # Удаляем ранее присланные документы предыдущей темы
                for did in s.get("doc_msg_ids", []):
                    try:
                        await bot.delete_message(chat_id=uid, message_id=did)
                    except Exception:
                        pass
                s["doc_msg_ids"] = []

                # Редактируем то же сообщение-сводку, показывая сообщения темы
                s["view"] = "thread"
                force_full_txt = False
                try:
                    await cq.message.edit_text(
                        text, reply_markup=_back_to_themes_button(),
                        parse_mode=HTML_PARSE, disable_web_page_preview=True,
                    )
                except TelegramBadRequest as e:
                    logger.warning("Thread preview edit failed uid=%s idx=%s: %s", uid, idx, e)
                    force_full_txt = True
                    fallback = (
                        f"{_theme_icon(thread)} <b>{escape(thread.comment[:200])}</b>\n\n"
                        "Тема слишком большая или содержит сложную разметку. "
                        "Полная версия прикреплена TXT-файлом ниже."
                    )
                    try:
                        await cq.message.edit_text(
                            fallback,
                            reply_markup=_back_to_themes_button(),
                            parse_mode=HTML_PARSE,
                            disable_web_page_preview=True,
                        )
                    except Exception:
                        sent_fallback = await bot.send_message(
                            chat_id=uid,
                            text=fallback,
                            reply_markup=_back_to_themes_button(),
                            parse_mode=HTML_PARSE,
                            disable_web_page_preview=True,
                        )
                        s["summary_msg_id"] = sent_fallback.message_id

                sent_doc_ids: list[int] = []
                if is_truncated or force_full_txt:
                    f = BufferedInputFile(
                        full_text.encode("utf-8"),
                        filename=_safe_txt_filename(idx),
                    )
                    sent = await bot.send_document(
                        chat_id=uid,
                        document=f,
                        caption="📄 Полная тема TXT",
                    )
                    sent_doc_ids.append(sent.message_id)

                if docs:
                    async def _send_doc(m):
                        media = await user_client.get_media_data(chat_id, m.id)
                        if not media:
                            return []
                        data, fname, _ = media
                        f = BufferedInputFile(data, filename=fname)
                        h = await bot.send_message(
                            chat_id=uid, text=f"📎 {fname}" if fname else "📎 Документ",
                        )
                        d = await bot.send_document(chat_id=uid, document=f)
                        return [h.message_id, d.message_id]

                    results = await asyncio.gather(*[_send_doc(m) for m in docs])
                    sent_doc_ids.extend(m for r in results for m in r)

                s["doc_msg_ids"] = sent_doc_ids
        except Exception as e:
            logger.exception("show_thread error for uid=%s: %s", uid, e)
            try:
                await cq.answer("Ошибка. Попробуйте заново.", show_alert=True)
            except Exception:
                pass

    @router.callback_query(F.data == "back")
    async def back_to_themes(cq: CallbackQuery):
        """Возврат от сообщений темы к списку тем."""
        if cq.from_user is None:
            return
        if not await _ensure_subscription_for_callback(cq):
            return
        uid = cq.from_user.id
        s = sessions.get(uid)
        if not s:
            await cq.answer()
            return

        bot = cq.message.bot
        # Убираем присланные документы темы
        for mid in s.get("doc_msg_ids", []):
            try:
                await bot.delete_message(chat_id=uid, message_id=mid)
            except Exception:
                pass
        s["doc_msg_ids"] = []

        s["view"] = "themes"
        summary = _build_summary(
            s["chat_title"], s["threads"], s["messages"], s["period"],
        )
        try:
            await cq.message.edit_text(
                summary, reply_markup=_themes_keyboard(s["threads"], s.get("page", 0)),
                parse_mode=HTML_PARSE, disable_web_page_preview=True,
            )
        except TelegramBadRequest:
            pass
        await cq.answer()

    return router
