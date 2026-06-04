import re
import logging

from telethon import TelegramClient, errors
from telethon.tl.functions.messages import ImportChatInviteRequest
from telethon.tl.functions.channels import InviteToChannelRequest, JoinChannelRequest
from telethon.tl.types import (
    Chat,
    Channel,
    updates,
    updates.TCChatUpdates,
)

from config import config

logger = logging.getLogger(__name__)


class UserClient:
    def __init__(self):
        self.client = TelegramClient(
            "sessions/user",
            config.tg_api_id,
            config.tg_api_hash,
        )

    async def start(self):
        await self.client.start()
        logger.info("User client started")

    async def stop(self):
        await self.client.disconnect()
        logger.info("User client stopped")

    @staticmethod
    def _parse_invite_hash(link: str) -> str | None:
        patterns = [
            r"(?:https?://)?t\.me/\+([a-zA-Z0-9_-]+)",
            r"(?:https?://)?t\.me/joinchat/([a-zA-Z0-9_-]+)",
            r"(?:https?://)?telegram\.me/\+([a-zA-Z0-9_-]+)",
            r"(?:https?://)?telegram\.me/joinchat/([a-zA-Z0-9_-]+)",
        ]
        for pat in patterns:
            if m := re.search(pat, link.strip()):
                return m.group(1)
        return None

    async def join_and_invite_bot(self, invite_link: str) -> int | None:
        hash_ = self._parse_invite_hash(invite_link)
        if not hash_:
            raise ValueError("Не удалось распознать ссылку-приглашение")

        try:
            updates_result = await self.client(ImportChatInviteRequest(hash_))
        except errors.FloodWaitError as e:
            raise RuntimeError(f"Flood wait: нужно подождать {e.seconds} секунд") from e
        except errors.InviteHashExpiredError as e:
            raise ValueError("Ссылка-приглашение истекла или недействительна") from e
        except errors.InviteHashInvalidError as e:
            raise ValueError("Ссылка-приглашение некорректна") from e

        chat_id = self._extract_chat_id(updates_result)
        if not chat_id:
            raise RuntimeError("Не удалось определить ID чата после вступления")

        await self._invite_bot(chat_id)
        return chat_id

    @staticmethod
    def _extract_chat_id(upd) -> int | None:
        if hasattr(upd, "chats") and upd.chats:
            chat = upd.chats[0]
            if isinstance(chat, (Chat, Channel)):
                return chat.id
        if hasattr(upd, "chat_id"):
            return upd.chat_id
        return None

    async def _invite_bot(self, chat_id: int):
        chat_entity = await self.client.get_entity(chat_id)
        bot_username = config.bot_username.lstrip("@")

        try:
            await self.client(InviteToChannelRequest(chat_entity, [bot_username]))
            logger.info("Bot @%s invited to chat %s", bot_username, chat_id)
        except errors.FloodWaitError as e:
            raise RuntimeError(f"Flood wait: нужно подождать {e.seconds} секунд") from e
        except errors.UserPrivacyRestrictedError as e:
            raise RuntimeError("Бот не может быть добавлен из-за настроек приватности") from e
        except errors.UserNotMutualContactError as e:
            raise RuntimeError("Бот не может быть добавлен (не взаимный контакт)") from e
        except Exception as e:
            logger.warning("Failed to invite bot to %s: %s", chat_id, e)
            raise RuntimeError(f"Не удалось добавить бота в чат: {e}") from e
