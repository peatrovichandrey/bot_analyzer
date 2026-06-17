import asyncio
import logging

from aiogram import Bot, Dispatcher

from config import config
from src.analyzer import Analyzer
from src.database import Database
from src.group_handlers import create_group_router
from src.handlers import create_router
from src.scheduler import run_scheduler
from src.user_client import UserClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def main():
    logger.info("Starting...")

    user_client = UserClient()
    analyzer = Analyzer()
    db = Database(config.db_path)
    await db.init()

    bot = Bot(token=config.tg_bot_token)
    dp = Dispatcher()

    # Личный чат: анализ по ссылке (существующая логика)
    dp.include_router(create_router(user_client, analyzer))
    # Группы: логирование сообщений + /settings + автосводка
    dp.include_router(create_group_router(db, analyzer))

    await user_client.start()

    # Фоновый планировщик автосводок
    stop = asyncio.Event()
    scheduler_task = asyncio.create_task(run_scheduler(bot, db, analyzer, stop))

    logger.info("Bot is running")
    try:
        await dp.start_polling(bot)
    finally:
        stop.set()
        scheduler_task.cancel()
        try:
            await scheduler_task
        except (asyncio.CancelledError, Exception):
            pass
        await user_client.stop()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
