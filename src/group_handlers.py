"""Хендлеры для работы бота внутри групп/чатов.

Логирует текстовые сообщения в БД и предоставляет команду /settings
(только для администраторов) с инлайн-меню управления автосводкой.
"""

import logging
import re

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from src.analyzer import Analyzer
from src.database import (
    Database,
    ChatSettings,
    MODE_DAILY,
    MODE_HOURS,
    MODE_WEEKLY,
    WEEKDAY_ANY,
)
from src.scheduler import generate_and_send_summary

logger = logging.getLogger(__name__)

HTML = "HTML"
GROUP_TYPES = {"group", "supergroup"}
ADMIN_STATUSES = {"creator", "administrator"}

THIN_SEP = "─────────────────"
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

# Названия дней недели (0=Пн … 6=Вс) — индекс совпадает с datetime.weekday()
WEEKDAY_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WEEKDAY_FULL = [
    "понедельник", "вторник", "среда", "четверг",
    "пятница", "суббота", "воскресенье",
]

MIN_PERIOD_HOURS = 1
MAX_PERIOD_HOURS = 168  # неделя — верхняя граница для режима «раз в N часов»


def _weekday_name(weekday: int) -> str:
    if 0 <= weekday < len(WEEKDAY_SHORT):
        return WEEKDAY_SHORT[weekday]
    return "любой день"


def _period_label(s: ChatSettings) -> str:
    if s.mode == MODE_HOURS:
        return f"Каждые {s.period_hours} ч"
    if s.mode == MODE_WEEKLY:
        if 0 <= s.weekday < len(WEEKDAY_FULL):
            return f"Раз в неделю ({WEEKDAY_SHORT[s.weekday]})"
        return "Раз в неделю"
    return "Каждый день"


def _settings_text(s: ChatSettings, hint: str = "") -> str:
    status = "✅ <b>включена</b>" if s.enabled else "❌ <b>выключена</b>"
    body = (
        "⚙️ <b>НАСТРОЙКИ АВТОСВОДКИ</b>\n"
        f"<i>«{s.title or 'этот чат'}»</i>\n"
        f"{THIN_SEP}\n"
        f"Состояние: {status}\n"
        f"⏰ Время отправки: <b>{s.summary_time}</b>\n"
        f"🔁 Периодичность: <b>{_period_label(s)}</b>\n"
        f"{THIN_SEP}\n"
        "<i>Настройки доступны только администраторам чата.</i>"
    )
    if hint:
        body += f"\n\n{hint}"
    return body


def _settings_kb(s: ChatSettings) -> InlineKeyboardMarkup:
    toggle = "❌ Выключить автосводку" if s.enabled else "✅ Включить автосводку"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=toggle, callback_data="gs:toggle")],
        [InlineKeyboardButton(text=f"⏰ Время: {s.summary_time}", callback_data="gs:time")],
        [InlineKeyboardButton(
            text=f"🔁 Периодичность: {_period_label(s)}", callback_data="gs:period",
        )],
        [InlineKeyboardButton(text="📊 Сводка сейчас", callback_data="gs:now")],
        [InlineKeyboardButton(text="✖ Закрыть", callback_data="gs:close")],
    ])


def _period_kb() -> InlineKeyboardMarkup:
    """Подменю периодичности: день / раз в N часов / раз в неделю."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📅 Каждый день", callback_data="gs:m_daily")],
        [InlineKeyboardButton(text="⏱ Раз в N часов", callback_data="gs:m_hours")],
        [InlineKeyboardButton(text="🗓 Раз в неделю", callback_data="gs:m_weekly")],
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="gs:back")],
    ])


def _weekday_kb() -> InlineKeyboardMarkup:
    """Выбор дня недели для режима «раз в неделю»."""
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for i, name in enumerate(WEEKDAY_SHORT):
        row.append(InlineKeyboardButton(text=name, callback_data=f"gs:wday:{i}"))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="🔄 Любой день", callback_data="gs:wday:any")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="gs:period")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="gs:back")],
    ])


def create_group_router(db: Database, analyzer: Analyzer) -> Router:
    router = Router()
    # chat_id -> (user_id, menu_message_id, kind): ждём текстовый ввод.
    # kind ∈ {"time", "hours"} — что именно ожидаем от админа.
    pending_input: dict[int, tuple[int, int, str]] = {}

    async def _is_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
        try:
            member = await bot.get_chat_member(chat_id, user_id)
            return member.status in ADMIN_STATUSES
        except Exception as e:
            logger.warning("admin check failed chat=%s user=%s: %s", chat_id, user_id, e)
            return False

    async def _render_menu(cq: CallbackQuery, s: ChatSettings) -> None:
        try:
            await cq.message.edit_text(
                _settings_text(s), reply_markup=_settings_kb(s), parse_mode=HTML,
            )
        except Exception:
            pass

    # ---- бот добавили в чат -------------------------------------------------

    @router.my_chat_member()
    async def on_added(event: ChatMemberUpdated):
        if event.chat.type not in GROUP_TYPES:
            return
        old = event.old_chat_member.status
        new = event.new_chat_member.status
        if old in {"left", "kicked"} and new in {"member", "administrator", "creator"}:
            await db.ensure_settings(event.chat.id, event.chat.title or "")
            try:
                await event.answer(
                    "👋 <b>Привет!</b> Я буду собирать сводки обсуждений этого чата.\n\n"
                    "📌 Команда /settings (для админов) — включить автосводку, "
                    "задать время и периодичность.\n"
                    "<i>Для чтения сообщений отключите приватность бота у @BotFather "
                    "или выдайте права администратора.</i>",
                    parse_mode=HTML,
                )
            except Exception:
                pass

    # ---- /settings ----------------------------------------------------------

    @router.message(Command("settings"), F.chat.type.in_(GROUP_TYPES))
    async def settings_cmd(msg: Message):
        if msg.from_user is None:
            return
        if not await _is_admin(msg.bot, msg.chat.id, msg.from_user.id):
            await msg.reply("⛔ Настройки доступны только администраторам чата.")
            return
        s = await db.ensure_settings(msg.chat.id, msg.chat.title or "")
        await msg.answer(
            _settings_text(s), reply_markup=_settings_kb(s), parse_mode=HTML,
        )

    # ---- callbacks меню -----------------------------------------------------

    @router.callback_query(F.data.startswith("gs:"))
    async def settings_cb(cq: CallbackQuery):
        if cq.from_user is None or cq.message is None or cq.data is None:
            return
        chat_id = cq.message.chat.id
        bot = cq.message.bot

        if not await _is_admin(bot, chat_id, cq.from_user.id):
            await cq.answer("⛔ Только для администраторов.", show_alert=True)
            return

        action = cq.data[len("gs:"):]
        s = await db.ensure_settings(chat_id, cq.message.chat.title or "")

        if action == "close":
            pending_input.pop(chat_id, None)
            try:
                await cq.message.delete()
            except Exception:
                pass
            await cq.answer("Закрыто")
            return

        if action == "toggle":
            pending_input.pop(chat_id, None)
            new_enabled = not s.enabled
            fields = {"enabled": new_enabled}
            if new_enabled:
                # ставим точку отсчёта, чтобы первая сводка пришла по расписанию
                from datetime import datetime
                fields["last_summary_ts"] = datetime.now().timestamp()
            await db.update_settings(chat_id, **fields)
            s.enabled = new_enabled
            await _render_menu(cq, s)
            await cq.answer("Включено ✅" if new_enabled else "Выключено ❌")
            return

        if action == "time":
            pending_input[chat_id] = (cq.from_user.id, cq.message.message_id, "time")
            try:
                await cq.message.edit_text(
                    _settings_text(
                        s,
                        "✍️ <b>Отправьте время в формате HH:MM</b> "
                        "<i>(например, 09:30)</i>",
                    ),
                    reply_markup=_back_kb(), parse_mode=HTML,
                )
            except Exception:
                pass
            await cq.answer("Жду время HH:MM…")
            return

        if action == "period":
            pending_input.pop(chat_id, None)
            try:
                await cq.message.edit_text(
                    _settings_text(s, "🔁 <b>Выберите периодичность:</b>"),
                    reply_markup=_period_kb(), parse_mode=HTML,
                )
            except Exception:
                pass
            await cq.answer()
            return

        if action == "m_daily":
            await db.update_settings(chat_id, mode=MODE_DAILY)
            s.mode = MODE_DAILY
            await _render_menu(cq, s)
            await cq.answer("Периодичность: каждый день")
            return

        if action == "m_hours":
            pending_input[chat_id] = (cq.from_user.id, cq.message.message_id, "hours")
            try:
                await cq.message.edit_text(
                    _settings_text(
                        s,
                        "✍️ <b>Сколько часов между сводками?</b> "
                        f"<i>Отправьте число от {MIN_PERIOD_HOURS} "
                        f"до {MAX_PERIOD_HOURS} (например, 4).</i>",
                    ),
                    reply_markup=_back_kb(), parse_mode=HTML,
                )
            except Exception:
                pass
            await cq.answer("Жду число часов…")
            return

        if action == "m_weekly":
            try:
                await cq.message.edit_text(
                    _settings_text(s, "🗓 <b>Выберите день недели:</b>"),
                    reply_markup=_weekday_kb(), parse_mode=HTML,
                )
            except Exception:
                pass
            await cq.answer()
            return

        if action.startswith("wday:"):
            key = action[len("wday:"):]
            weekday = WEEKDAY_ANY if key == "any" else int(key)
            await db.update_settings(chat_id, mode=MODE_WEEKLY, weekday=weekday)
            s.mode = MODE_WEEKLY
            s.weekday = weekday
            await _render_menu(cq, s)
            await cq.answer(f"Раз в неделю: {_weekday_name(weekday)}")
            return

        if action == "back":
            pending_input.pop(chat_id, None)
            await _render_menu(cq, s)
            await cq.answer()
            return

        if action == "now":
            pending_input.pop(chat_id, None)
            await cq.answer("Формирую сводку…")
            sent = await generate_and_send_summary(bot, db, analyzer, s, force=True)
            if not sent:
                try:
                    await bot.send_message(
                        chat_id,
                        "🤷 Пока нечего обобщать — в чате нет сохранённых сообщений "
                        "за период.",
                    )
                except Exception:
                    pass
            return

        await cq.answer()

    # ---- логирование всех текстовых сообщений группы ------------------------

    async def _handle_pending_input(msg: Message, text: str) -> bool:
        """Если ждём ввод (время/часы) от этого админа — обработать. True = поглощено."""
        pending = pending_input.get(msg.chat.id)
        if not pending or pending[0] != msg.from_user.id:
            return False
        _, menu_msg_id, kind = pending

        async def _refresh_menu(hint: str = "") -> None:
            s = await db.ensure_settings(msg.chat.id, msg.chat.title or "")
            try:
                await msg.bot.edit_message_text(
                    chat_id=msg.chat.id, message_id=menu_msg_id,
                    text=_settings_text(s, hint), reply_markup=_settings_kb(s),
                    parse_mode=HTML,
                )
            except Exception:
                pass

        if kind == "time":
            m = TIME_RE.match(text)
            if not m:
                try:
                    await msg.reply("⛔ Нужен формат <b>HH:MM</b> (например, 09:30).", parse_mode=HTML)
                except Exception:
                    pass
                return True  # остаёмся в ожидании
            value = f"{int(m.group(1)):02d}:{m.group(2)}"
            await db.update_settings(msg.chat.id, summary_time=value)
            pending_input.pop(msg.chat.id, None)
            await _refresh_menu()
            try:
                await msg.reply(f"⏰ Время отправки сводки: <b>{value}</b>", parse_mode=HTML)
            except Exception:
                pass
            return True

        if kind == "hours":
            try:
                n = int(text)
            except ValueError:
                n = -1
            if not (MIN_PERIOD_HOURS <= n <= MAX_PERIOD_HOURS):
                try:
                    await msg.reply(
                        f"⛔ Нужно число от {MIN_PERIOD_HOURS} до {MAX_PERIOD_HOURS}.",
                    )
                except Exception:
                    pass
                return True  # остаёмся в ожидании
            await db.update_settings(msg.chat.id, mode=MODE_HOURS, period_hours=n)
            pending_input.pop(msg.chat.id, None)
            await _refresh_menu()
            try:
                await msg.reply(f"🔁 Периодичность: <b>каждые {n} ч</b>", parse_mode=HTML)
            except Exception:
                pass
            return True

        return False

    @router.message(F.chat.type.in_(GROUP_TYPES))
    async def log_message(msg: Message):
        if msg.from_user is None or msg.from_user.is_bot:
            return

        text = (msg.text or msg.caption or "").strip()

        # Ожидание ввода для меню настроек (время/часы)
        if text and await _handle_pending_input(msg, text):
            return

        if not text or text.startswith("/"):
            return

        await db.add_message(
            chat_id=msg.chat.id,
            message_id=msg.message_id,
            user_id=msg.from_user.id,
            user_name=msg.from_user.full_name or "Аноним",
            text=text,
            ts=msg.date.timestamp(),
            username=msg.from_user.username,
        )

    return router
