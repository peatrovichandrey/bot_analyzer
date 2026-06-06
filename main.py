import asyncio
import logging

from aiogram import Bot, Dispatcher

from config import config
from src.analyzer import Analyzer
from src.handlers import create_router
from src.user_client import UserClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def main():
    logger.info("Starting...")
    config.validate()

    user_client = UserClient()
    analyzer = Analyzer()
    bot = Bot(token=config.tg_bot_token)
    dp = Dispatcher()

    router = create_router(user_client, analyzer)
    dp.include_router(router)

    await user_client.start()

    logger.info("Bot is running")
    try:
        await dp.start_polling(bot)
    finally:
        await user_client.stop()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
