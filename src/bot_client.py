import logging

from telethon import TelegramClient, errors
from telethon.tl.types import Message as TLMessage, User, Chat, Channel

from config import config
from src.models import Message

logger = logging.getLogger(__name__)


class BotClient:
    def __init__(self):
        self.client = TelegramClient(
            "sessions/bot",
            config.tg_api_id,
            config.tg_api_hash,
        )

    async def start(self):
        await self.client.start(bot_token=config.tg_bot_token)
        logger.info("Bot Telethon client started")

    async def stop(self):
        await self.client.disconnect()
        logger.info("Bot Telethon client stopped")

    async def get_messages(self, chat_id: int, limit: int = 100) -> list[Message]:
        try:
            entity = await self.client.get_entity(chat_id)
        except errors.ChannelPrivateError:
            raise RuntimeError("Бот не имеет доступа к чату")
        except errors.ChannelInvalidError:
            raise RuntimeError("Чат не найден")
        except ValueError as e:
            raise RuntimeError(f"Не удалось найти чат: {e}")

        raw_messages = await self.client.get_messages(entity, limit=limit)

        result: list[Message] = []
        for m in raw_messages:
            if not isinstance(m, TLMessage) or not m.text:
                continue

            sender_name = self._get_sender_name(m)
            result.append(
                Message(
                    id=m.id,
                    sender_id=m.sender_id,
                    sender_name=sender_name,
                    text=m.text,
                    date=m.date,
                )
            )

        result.reverse()
        return result

    async def get_chat_title(self, chat_id: int) -> str:
        try:
            entity = await self.client.get_entity(chat_id)
            if isinstance(entity, Chat):
                return entity.title or "Чат"
            if isinstance(entity, Channel):
                return entity.title or "Канал"
            return "Чат"
        except Exception:
            return "Чат"

    @staticmethod
    def _get_sender_name(msg: TLMessage) -> str:
        if not msg.sender:
            return f"User {msg.sender_id}"
        if isinstance(msg.sender, User):
            name = (
                msg.sender.first_name or ""
            ) + f" {msg.sender.last_name or ""}".strip()
            return name.strip() or f"User {msg.sender_id}"
        if isinstance(msg.sender, (Chat, Channel)):
            return msg.sender.title or f"Channel {msg.sender_id}"
        return f"User {msg.sender_id}"
