"""Хендлеры для работы бота внутри групп/чатов.

Логирует текстовые сообщения в БД и предоставляет команду /settings
(только для администраторов) с инлайн-меню управления автосводкой.
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta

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
from src.chat_summary import (
    build_chat_summary,
    SummaryResult,
    themes_keyboard,
    back_to_themes_button,
    build_thread_detail,
)
from src.database import (
    Database,
    ChatSettings,
    MODE_DAILY,
    MODE_HOURS,
    MODE_WEEKLY,
    WEEKDAY_ANY,
)
from src.period import Period, parse_period
from src.scheduler import generate_and_send_summary

logger = logging.getLogger(__name__)

HTML = "HTML"
GROUP_TYPES = {"group", "supergroup"}
ADMIN_STATUSES = {"creator", "administrator"}
# Анонимные админы действуют от имени группы через этот служебный бот.
ANON_BOT_USERNAME = "groupanonymousbot"

THIN_SEP = "─────────────────"
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

# Названия дней недели (0=Пн … 6=Вс) — индекс совпадает с datetime.weekday()
WEEKDAY_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WEEKDAY_FULL = [
    "понедельник", "вторник", "среда", "четверг",
    "пятница", "суббота", "воскресенье",
]

MIN_PERIOD_HOURS = 1
MAX_PERIOD_HOURS = 24 * 30

PROGRESS_STEPS = 4


def _progress_bar(step: int, total: int = PROGRESS_STEPS) -> str:
    step = max(0, min(total, step))
    return "🟩" * step + "⬜" * (total - step)


def _progress_text(step: int, label: str, total: int = PROGRESS_STEPS) -> str:
    pct = int(step * 100 / total) if total else 0
    return (
        f"{_progress_bar(step, total)}  <b>{pct}%</b>\n"
        f"<i>Шаг {step} из {total}</i>\n\n"
        f"⏳ {label}"
    )

SUMMARY_PERIODS = [
    (1, "1ч"), (2, "2ч"), (3, "3ч"), (6, "6ч"),
    (12, "12ч"), (24, "24ч"), (72, "3 дня"), (168, "Неделя"),
]


def _weekday_name(weekday: int) -> str:
    if 0 <= weekday < len(WEEKDAY_SHORT):
        return WEEKDAY_SHORT[weekday]
    return "любой день"


def _period_label(s: ChatSettings) -> str:
    if s.mode == MODE_HOURS:
        return f"Каждые {Period(hours=s.period_hours).label}"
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
        [InlineKeyboardButton(text="⏱ Свой промежуток", callback_data="gs:m_hours")],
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


PRESET_TIMES = [
    ("08:00", "🕗 08:00"), ("10:00", "🕙 10:00"),
    ("12:00", "🕛 12:00"), ("14:00", "🕑 14:00"),
    ("16:00", "🕓 16:00"), ("18:00", "🕕 18:00"),
    ("20:00", "🕗 20:00"), ("22:00", "🕦 22:00"),
]


def _back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ Назад", callback_data="gs:back")],
    ])


def _time_kb() -> InlineKeyboardMarkup:
    """Клавиатура выбора времени отправки сводки."""
    rows = []
    row = []
    for value, label in PRESET_TIMES:
        row.append(InlineKeyboardButton(text=label, callback_data=f"gs:set_time:{value}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="✍️ Своё время", callback_data="gs:set_time:custom")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="gs:back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _summary_period_kb() -> InlineKeyboardMarkup:
    """Клавиатура выбора периода для ручной сводки (для админов)."""
    rows = []
    row = []
    for hours, label in SUMMARY_PERIODS:
        row.append(InlineKeyboardButton(text=label, callback_data=f"gs:sum:{hours}"))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="✍️ Свой период", callback_data="gs:sum:custom")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def create_group_router(db: Database, analyzer: Analyzer) -> Router:
    router = Router()
    # chat_id -> (user_id, menu_message_id, kind): ждём текстовый ввод.
    # kind ∈ {"time", "hours", "summary_period"} — что именно ожидаем от админа.
    pending_input: dict[int, tuple[int, int, str]] = {}
    # chat_id -> SummaryResult: последняя автосводка для интерактивных кнопок
    summary_state: dict[int, SummaryResult] = {}

    async def _is_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
        try:
            member = await bot.get_chat_member(chat_id, user_id)
            return member.status in ADMIN_STATUSES
        except Exception as e:
            logger.warning("admin check failed chat=%s user=%s: %s", chat_id, user_id, e)
            return False

    async def _added_by_admin(bot: Bot, chat_id: int, user) -> bool:
        """True, если бота добавил админ/создатель чата (или мы не смогли проверить)."""
        if user is None:
            # Без сведений о том, кто добавил — не наказываем, остаёмся.
            logger.warning("my_chat_member without from_user in chat %s", chat_id)
            return True
        # Анонимный админ действует от имени группы (@GroupAnonymousBot).
        if user.is_bot and (user.username or "").lower() == ANON_BOT_USERNAME:
            return True
        return await _is_admin(bot, chat_id, user.id)

    async def _render_menu(cq: CallbackQuery, s: ChatSettings) -> None:
        try:
            await cq.message.edit_text(
                _settings_text(s), reply_markup=_settings_kb(s), parse_mode=HTML,
            )
        except Exception:
            pass

    async def _resolve_title(bot: Bot, chat_id: int) -> str:
        try:
            chat = await bot.get_chat(chat_id)
            if chat.title:
                return chat.title
        except Exception:
            pass
        return "Чат"

    async def _access_hint(bot: Bot, chat_id: int) -> str:
        """Подсказка, если бот не админ: вероятно, он не видит сообщения чата.

        Telegram не доставляет боту обычные сообщения, пока у него включена
        приватность и он не администратор — поэтому логировать нечего.
        """
        try:
            me = await bot.me()
            member = await bot.get_chat_member(chat_id, me.id)
            if member.status == "administrator":
                return ""  # админ видит все сообщения — причина не в правах
        except Exception:
            return ""
        return (
            "\n\n⚠️ <b>Похоже, я не админ в этом чате.</b> Я сохраняю сообщения "
            "только если у меня есть доступ к ним: выдайте мне права "
            "администратора <i>(или отключите приватность у @BotFather)</i> — "
            "иначе Telegram не передаёт мне сообщения и собирать сводку не из чего."
        )

    async def _run_group_summary(
        bot: Bot, chat_id: int, chat_title: str, hours: int, status_msg_id: int | None,
    ) -> None:
        """Забрать сообщения из БД за N часов, проанализировать, отправить сводку."""
        try:
            if status_msg_id:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id, message_id=status_msg_id,
                        text=_progress_text(1, f"Читаю сообщения за {Period(hours=hours).label}…"),
                        parse_mode=HTML,
                    )
                except Exception:
                    pass

            since_ts = (datetime.now() - timedelta(hours=hours)).timestamp()
            messages = await db.get_messages_since(chat_id, since_ts)

            if not messages:
                hint = await _access_hint(bot, chat_id)
                if status_msg_id:
                    try:
                        await bot.edit_message_text(
                            chat_id=chat_id, message_id=status_msg_id,
                            text=f"🤷 Нет сохранённых сообщений за последние "
                                 f"{Period(hours=hours).label}.{hint}",
                            parse_mode=HTML,
                        )
                    except Exception:
                        pass
                return

            if status_msg_id:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id, message_id=status_msg_id,
                        text=_progress_text(2, f"Анализирую {len(messages)} сообщений…"),
                        parse_mode=HTML,
                    )
                except Exception:
                    pass

            period = Period(hours=hours)

            if status_msg_id:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id, message_id=status_msg_id,
                        text=_progress_text(3, "Готовлю сводку…"),
                        parse_mode=HTML,
                    )
                except Exception:
                    pass

            result = await build_chat_summary(messages, chat_title, period.label, analyzer)

            if status_msg_id:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id, message_id=status_msg_id,
                        text=_progress_text(4, "Отправляю…"),
                        parse_mode=HTML,
                    )
                except Exception:
                    pass

            kb = themes_keyboard(result.threads, 0) if result.threads else None
            await bot.send_message(
                chat_id, result.text, parse_mode=HTML,
                reply_markup=kb, disable_web_page_preview=True,
            )

            if status_msg_id:
                try:
                    await bot.delete_message(chat_id=chat_id, message_id=status_msg_id)
                except Exception:
                    pass

            if result.threads:
                summary_state[chat_id] = result

        except Exception as e:
            logger.exception("Group summary error for chat %s: %s", chat_id, e)
            if status_msg_id:
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id, message_id=status_msg_id,
                        text="❌ Ошибка при формировании сводки.",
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
        if not (old in {"left", "kicked"}
                and new in {"member", "administrator", "creator"}):
            return

        # Бота в чат может добавить только администратор — иначе выходим.
        if not await _added_by_admin(event.bot, event.chat.id, event.from_user):
            try:
                await event.bot.send_message(
                    event.chat.id,
                    "⛔ <b>Добавить меня может только администратор чата.</b>\n"
                    "Пусть бота добавит админ — тогда я начну работать.",
                    parse_mode=HTML,
                )
            except Exception:
                pass
            try:
                await event.bot.leave_chat(event.chat.id)
            except Exception:
                pass
            logger.info(
                "Left chat %s: added by non-admin user=%s",
                event.chat.id, getattr(event.from_user, "id", None),
            )
            return

        await db.ensure_settings(event.chat.id, event.chat.title or "")
        try:
            await event.answer(
                "👋 <b>Привет!</b> Я буду собирать сводки обсуждений этого чата.\n\n"
                "📊 <b>/summary</b> — получить краткую сводку за период <i>(админам)</i>\n"
                "⚙️ <b>/settings</b> — настроить автосводку <i>(админам)</i>\n\n"
                "⏰ <b>Чтобы включить автосводку:</b> откройте /settings и задайте "
                "время отправки — с этого момента бот будет присылать сводку "
                "автоматически по расписанию.\n\n"
                "<i>Важно: выдайте боту права администратора или отключите приватность "
                "у @BotFather, иначе бот не видит сообщения.</i>",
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

    # ---- /summary (только админ) --------------------------------------------

    @router.message(Command("summary", "сводка"), F.chat.type.in_(GROUP_TYPES))
    async def summary_cmd(msg: Message):
        """Сводку по запросу может вызвать только администратор чата."""
        if msg.from_user is None:
            return
        if not await _is_admin(msg.bot, msg.chat.id, msg.from_user.id):
            await msg.reply("⛔ Сводку по запросу могут вызывать только администраторы чата.")
            return
        await msg.answer(
            "📊 <b>Сводка по чату</b>\n"
            "Выберите период или введите свой:",
            reply_markup=_summary_period_kb(),
            parse_mode=HTML,
        )

    # ---- callbacks меню -----------------------------------------------------

    @router.callback_query(F.data.startswith("gs:"))
    async def settings_cb(cq: CallbackQuery):
        if cq.from_user is None or cq.message is None or cq.data is None:
            return
        chat_id = cq.message.chat.id
        bot = cq.message.bot
        action = cq.data[len("gs:"):]

        # Все групповые callbacks (включая ручную сводку) — только для админов.
        if not await _is_admin(bot, chat_id, cq.from_user.id):
            await cq.answer("⛔ Только для администраторов.", show_alert=True)
            return

        # Ручная сводка по запросу (период кнопкой или своим вводом).
        if action.startswith("sum:"):
            parts = action.split(":", 2)
            if len(parts) < 2:
                await cq.answer()
                return

            if parts[1] == "custom":
                pending_input[chat_id] = (
                    cq.from_user.id, cq.message.message_id, "summary_period",
                )
                try:
                    await cq.message.edit_text(
                        "✍️ <b>Введите период</b>\n"
                        "<i>Примеры: «3 часа», «2 дня», «1 неделя», «12ч»</i>",
                        reply_markup=_back_kb(), parse_mode=HTML,
                    )
                except Exception:
                    pass
                await cq.answer("Жду период…")
                return

            try:
                hours = int(parts[1])
            except ValueError:
                await cq.answer()
                return

            await cq.answer("Формирую сводку…")
            title = await _resolve_title(bot, chat_id)
            status = await bot.send_message(chat_id, "⏳ Подготовка…")
            asyncio.create_task(
                _run_group_summary(bot, chat_id, title, hours, status.message_id)
            )
            return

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
            pending_input.pop(chat_id, None)
            try:
                await cq.message.edit_text(
                    _settings_text(s, "⏰ <b>Выберите время отправки сводки:</b>"),
                    reply_markup=_time_kb(), parse_mode=HTML,
                )
            except Exception:
                pass
            await cq.answer()
            return

        if action.startswith("set_time:"):
            value = action[len("set_time:"):]
            if value == "custom":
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

            if not TIME_RE.match(value):
                await cq.answer()
                return

            s_cur = await db.ensure_settings(chat_id, cq.message.chat.title or "")
            fields_update: dict = {"summary_time": value}
            if not s_cur.enabled:
                fields_update["enabled"] = True
                from datetime import datetime as _dt
                fields_update["last_summary_ts"] = _dt.now().timestamp()
            await db.update_settings(chat_id, **fields_update)
            s.summary_time = value
            if not s.enabled:
                s.enabled = True
            await _render_menu(cq, s)
            await cq.answer(f"⏰ Время сводки: {value}")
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
                        "✍️ <b>Как часто присылать сводку?</b>\n"
                        "<i>Напишите промежуток: «12 часов», «2 дня», «1 неделя» "
                        "или просто число часов (например, 4). "
                        f"Максимум — {MAX_PERIOD_HOURS // 24} дней.</i>",
                    ),
                    reply_markup=_back_kb(), parse_mode=HTML,
                )
            except Exception:
                pass
            await cq.answer("Жду промежуток…")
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
                hint = await _access_hint(bot, chat_id)
                try:
                    await bot.send_message(
                        chat_id,
                        "🤷 Пока нечего обобщать — в чате нет сохранённых сообщений "
                        f"за период.{hint}",
                        parse_mode=HTML,
                    )
                except Exception:
                    pass
            return

        await cq.answer()

    # ---- интерактивные кнопки тем автосводки --------------------------------

    @router.callback_query(F.data.startswith("gthr:"))
    async def group_show_thread(cq: CallbackQuery):
        """Показать сообщения темы по кнопке в автосводке."""
        if cq.from_user is None or cq.message is None or cq.data is None:
            return
        chat_id = cq.message.chat.id
        bot = cq.message.bot

        if not await _is_admin(bot, chat_id, cq.from_user.id):
            await cq.answer("⛔ Только для администраторов.", show_alert=True)
            return

        st = summary_state.get(chat_id)
        if not st:
            await cq.answer("Сессия устарела. Запустите /summary заново.", show_alert=True)
            return

        try:
            idx = int(cq.data.split(":", 1)[1])
        except (ValueError, IndexError):
            await cq.answer()
            return

        if idx < 0 or idx >= len(st.threads):
            await cq.answer()
            return

        thread = st.threads[idx]
        text = build_thread_detail(thread, st.messages, idx)
        try:
            await cq.message.edit_text(
                text, reply_markup=back_to_themes_button(),
                parse_mode=HTML, disable_web_page_preview=True,
            )
        except Exception:
            pass
        await cq.answer()

    @router.callback_query(F.data == "gthr_back")
    async def group_back_to_themes(cq: CallbackQuery):
        """Возврат от сообщений темы к списку тем."""
        if cq.from_user is None or cq.message is None:
            return
        chat_id = cq.message.chat.id
        bot = cq.message.bot

        if not await _is_admin(bot, chat_id, cq.from_user.id):
            await cq.answer("⛔ Только для администраторов.", show_alert=True)
            return

        st = summary_state.get(chat_id)
        if not st:
            await cq.answer()
            return

        try:
            await cq.message.edit_text(
                st.text, reply_markup=themes_keyboard(st.threads, 0),
                parse_mode=HTML, disable_web_page_preview=True,
            )
        except Exception:
            pass
        await cq.answer()

    @router.callback_query(F.data.startswith("gpg:"))
    async def group_paginate(cq: CallbackQuery):
        """Перелистывание страниц списка тем."""
        if cq.from_user is None or cq.message is None or cq.data is None:
            return
        chat_id = cq.message.chat.id
        bot = cq.message.bot

        if not await _is_admin(bot, chat_id, cq.from_user.id):
            await cq.answer("⛔ Только для администраторов.", show_alert=True)
            return

        st = summary_state.get(chat_id)
        if not st:
            await cq.answer()
            return

        try:
            page = int(cq.data.split(":", 1)[1])
        except (ValueError, IndexError):
            await cq.answer()
            return

        try:
            await cq.message.edit_reply_markup(
                reply_markup=themes_keyboard(st.threads, page),
            )
        except Exception:
            pass
        await cq.answer()

    @router.callback_query(F.data == "noop")
    async def group_noop(cq: CallbackQuery):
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

        if kind == "summary_period":
            period = parse_period(text)
            if not period:
                try:
                    await msg.reply(
                        "⛔ Не понял период. Примеры:\n"
                        "• <code>3 часа</code>\n• <code>2 дня</code>\n"
                        "• <code>1 неделя</code>\n• <code>12ч</code>",
                        parse_mode=HTML,
                    )
                except Exception:
                    pass
                return True  # остаёмся в ожидании

            pending_input.pop(msg.chat.id, None)
            title = await _resolve_title(msg.bot, msg.chat.id)
            status = await msg.answer("⏳ Подготовка…")
            asyncio.create_task(
                _run_group_summary(
                    msg.bot, msg.chat.id, title, period.hours, status.message_id,
                )
            )
            return True

        if kind == "time":
            m = TIME_RE.match(text)
            if not m:
                try:
                    await msg.reply("⛔ Нужен формат <b>HH:MM</b> (например, 09:30).", parse_mode=HTML)
                except Exception:
                    pass
                return True  # остаёмся в ожидании
            value = f"{int(m.group(1)):02d}:{m.group(2)}"
            # Установка времени активирует автосводку, если она была выключена.
            s_cur = await db.ensure_settings(msg.chat.id, msg.chat.title or "")
            fields: dict = {"summary_time": value}
            if not s_cur.enabled:
                fields["enabled"] = True
                fields["last_summary_ts"] = datetime.now().timestamp()
            await db.update_settings(msg.chat.id, **fields)
            pending_input.pop(msg.chat.id, None)
            await _refresh_menu()
            try:
                await msg.reply(
                    f"⏰ Время сводки: <b>{value}</b>\n"
                    "✅ Автосводка включена — буду присылать её автоматически "
                    "по расписанию.",
                    parse_mode=HTML,
                )
            except Exception:
                pass
            return True

        if kind == "hours":
            # Голое число трактуем как ЧАСЫ; иначе — свободный период
            # («2 дня», «1 неделя», «12 часов») через parse_period.
            raw = text.strip()
            if raw.isdigit():
                n = int(raw)
            else:
                parsed = parse_period(raw)
                n = parsed.hours if parsed else -1
            if not (MIN_PERIOD_HOURS <= n <= MAX_PERIOD_HOURS):
                try:
                    await msg.reply(
                        "⛔ Не понял промежуток. Примеры: <code>12 часов</code>, "
                        "<code>2 дня</code>, <code>1 неделя</code> или число часов. "
                        f"От 1 ч до {MAX_PERIOD_HOURS // 24} дней.",
                        parse_mode=HTML,
                    )
                except Exception:
                    pass
                return True  # остаёмся в ожидании
            await db.update_settings(msg.chat.id, mode=MODE_HOURS, period_hours=n)
            pending_input.pop(msg.chat.id, None)
            await _refresh_menu()
            try:
                await msg.reply(
                    f"🔁 Сводка будет приходить <b>каждые {Period(hours=n).label}</b>.",
                    parse_mode=HTML,
                )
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
