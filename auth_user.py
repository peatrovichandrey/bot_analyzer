import asyncio
from pathlib import Path

from telethon import TelegramClient

from config import config


async def main():
    config.validate_telegram_api()
    Path("sessions").mkdir(exist_ok=True)

    client = TelegramClient(
        "sessions/user",
        config.tg_api_id,
        config.tg_api_hash,
    )

    await client.start()
    me = await client.get_me()
    username = f"@{me.username}" if me and me.username else "без username"
    print(f"Telegram user session saved: {username}")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
