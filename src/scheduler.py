"""Фоновый планировщик автосводок.

Реализован на чистом ``asyncio`` (без APScheduler): раз в минуту проверяет
все чаты с включённой автосводкой и, если подошло время по расписанию,
формирует и отправляет сводку прямо в чат.
"""

import asyncio
import logging
from datetime import datetime, timedelta

from aiogram import Bot

from src.analyzer import Analyzer
from src.chat_summary import build_chat_summary
from src.database import (
    Database,
    ChatSettings,
    MODE_DAILY,
    MODE_HOURS,
    MODE_WEEKLY,
)
from src.period import Period

logger = logging.getLogger(__name__)

CHECK_INTERVAL = 60          # секунд между тиками планировщика
MIN_MESSAGES_FOR_SUMMARY = 3  # меньше — не дёргаем людей пустой сводкой
WEEKLY_GAP = 6.5 * 24 * 3600  # «почти неделя», чтобы не пропустить тик


def _parse_hhmm(value: str) -> tuple[int, int]:
    try:
        hh, mm = value.split(":", 1)
        return max(0, min(23, int(hh))), max(0, min(59, int(mm)))
    except (ValueError, AttributeError):
        return 20, 0


def period_label(s: ChatSettings) -> str:
    if s.mode == MODE_HOURS:
        return f"за последние {Period(hours=s.period_hours).label}"
    if s.mode == MODE_WEEKLY:
        return "за неделю"
    return "за сутки"


def is_due(s: ChatSettings, now: datetime) -> bool:
    """Пора ли отправлять сводку для чата (now — локальное время сервера)."""
    now_ts = now.timestamp()

    if s.mode == MODE_HOURS:
        if s.last_summary_ts <= 0:
            return False  # базовая точка ставится при включении
        return (now_ts - s.last_summary_ts) >= s.period_hours * 3600

    hh, mm = _parse_hhmm(s.summary_time)
    scheduled = now.replace(hour=hh, minute=mm, second=0, microsecond=0)

    if s.mode == MODE_WEEKLY:
        if 0 <= s.weekday <= 6:
            # Привязка к конкретному дню недели: шлём в этот день после времени,
            # но не чаще одного раза за день (значит — раз в неделю).
            if now.weekday() != s.weekday:
                return False
            if now < scheduled:
                return False
            return s.last_summary_ts < scheduled.timestamp()
        # Без привязки ко дню — «почти неделя» с момента прошлой сводки.
        if now < scheduled:
            return False
        return (now_ts - s.last_summary_ts) >= WEEKLY_GAP

    # MODE_DAILY — раз в сутки в назначенное время
    if now < scheduled:
        return False
    return s.last_summary_ts < scheduled.timestamp()


async def _resolve_title(bot: Bot, s: ChatSettings) -> str:
    try:
        chat = await bot.get_chat(s.chat_id)
        if chat.title:
            return chat.title
    except Exception:
        pass
    return s.title or "Чат"


async def generate_and_send_summary(
    bot: Bot,
    db: Database,
    analyzer: Analyzer,
    s: ChatSettings,
    *,
    force: bool = False,
) -> bool:
    """Сформировать и отправить сводку. Возвращает True, если отправлена.

    ``force`` — ручной запуск из меню (отправляем, даже если сообщений мало,
    но не отправляем при полном отсутствии сообщений).
    """
    now = datetime.now()
    since = s.last_summary_ts
    if since <= 0:
        # На первый раз берём окно по режиму, чтобы не тянуть всю историю
        if s.mode == MODE_HOURS:
            since = (now - timedelta(hours=s.period_hours)).timestamp()
        elif s.mode == MODE_WEEKLY:
            since = (now - timedelta(days=7)).timestamp()
        else:
            since = (now - timedelta(days=1)).timestamp()

    messages = await db.get_messages_since(s.chat_id, since)
    if len(messages) < (1 if force else MIN_MESSAGES_FOR_SUMMARY):
        # Нечего обсуждать — просто сдвигаем точку отсчёта (для расписания)
        if not force:
            await db.update_settings(s.chat_id, last_summary_ts=now.timestamp())
        return False

    title = await _resolve_title(bot, s)
    text = await build_chat_summary(messages, title, period_label(s), analyzer)

    try:
        await bot.send_message(
            s.chat_id, text, parse_mode="HTML", disable_web_page_preview=True,
        )
    except Exception as e:
        logger.warning("Failed to send summary to chat %s: %s", s.chat_id, e)
        return False

    await db.update_settings(s.chat_id, last_summary_ts=now.timestamp())
    logger.info("Sent auto-summary to chat %s (%d messages)", s.chat_id, len(messages))
    return True


async def run_scheduler(
    bot: Bot, db: Database, analyzer: Analyzer, stop: asyncio.Event,
) -> None:
    """Главный цикл планировщика. Завершается при установке ``stop``."""
    logger.info("Scheduler started (tick every %ds)", CHECK_INTERVAL)
    while not stop.is_set():
        try:
            now = datetime.now()
            chats = await db.get_enabled_chats()
            for s in chats:
                try:
                    if is_due(s, now):
                        await generate_and_send_summary(bot, db, analyzer, s)
                except Exception:
                    logger.exception("Scheduler error for chat %s", s.chat_id)
        except Exception:
            logger.exception("Scheduler tick failed")

        try:
            await asyncio.wait_for(stop.wait(), timeout=CHECK_INTERVAL)
        except asyncio.TimeoutError:
            pass
    logger.info("Scheduler stopped")
