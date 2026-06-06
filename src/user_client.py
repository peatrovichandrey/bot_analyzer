import logging
import re
from pathlib import Path
from typing import Any

from telethon import TelegramClient, errors
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
from telethon.tl.types import Channel, Chat, ChatInviteAlready, Message as TLMessage, User

from config import config
from src.models import Message

logger = logging.getLogger(__name__)


class UserClient:
    def __init__(self):
        Path("sessions").mkdir(exist_ok=True)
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

    @staticmethod
    def _parse_public_username(link: str) -> str | None:
        value = link.strip()
        if value.startswith("@"):
            return value[1:]

        patterns = [
            r"(?:https?://)?t\.me/([a-zA-Z][a-zA-Z0-9_]{3,31})(?:[/?].*)?$",
            r"(?:https?://)?telegram\.me/([a-zA-Z][a-zA-Z0-9_]{3,31})(?:[/?].*)?$",
        ]
        for pat in patterns:
            if m := re.search(pat, value):
                username = m.group(1)
                if username not in {"joinchat", "addstickers", "share", "c"}:
                    return username
        return None

    async def join_chat(self, link: str) -> Any:
        invite_hash = self._parse_invite_hash(link)
        if invite_hash:
            return await self._join_private_invite(invite_hash)

        username = self._parse_public_username(link)
        if username:
            return await self._join_public_chat(username)

        raise ValueError(
            "Не удалось распознать ссылку. Пришлите ссылку вида https://t.me/name или https://t.me/+invite"
        )

    async def _join_private_invite(self, invite_hash: str) -> Any:
        try:
            updates_result = await self.client(ImportChatInviteRequest(invite_hash))
            return self._extract_chat(updates_result)
        except errors.UserAlreadyParticipantError:
            invite = await self.client(CheckChatInviteRequest(invite_hash))
            if isinstance(invite, ChatInviteAlready):
                return invite.chat
            raise RuntimeError("Аккаунт уже в чате, но не удалось получить сам чат")
        except errors.FloodWaitError as e:
            raise RuntimeError(f"Flood wait: нужно подождать {e.seconds} секунд") from e
        except errors.InviteHashExpiredError as e:
            raise ValueError("Ссылка-приглашение истекла или недействительна") from e
        except errors.InviteHashInvalidError as e:
            raise ValueError("Ссылка-приглашение некорректна") from e

    async def _join_public_chat(self, username: str) -> Any:
        try:
            entity = await self.client.get_entity(username)
            if isinstance(entity, Channel):
                try:
                    await self.client(JoinChannelRequest(entity))
                except errors.UserAlreadyParticipantError:
                    pass
            return entity
        except errors.UsernameInvalidError as e:
            raise ValueError("Некорректная публичная ссылка Telegram") from e
        except errors.UsernameNotOccupiedError as e:
            raise ValueError("Такой публичный Telegram-чат не найден") from e
        except errors.ChannelPrivateError as e:
            raise RuntimeError("Чат приватный или недоступен для сервисного аккаунта") from e
        except errors.FloodWaitError as e:
            raise RuntimeError(f"Flood wait: нужно подождать {e.seconds} секунд") from e

    @staticmethod
    def _extract_chat(upd) -> Any:
        if hasattr(upd, "chats") and upd.chats:
            chat = upd.chats[0]
            if isinstance(chat, (Chat, Channel)):
                return chat
        if isinstance(upd, (Chat, Channel)):
            return upd
        raise RuntimeError("Не удалось определить чат после вступления")

    async def get_messages(self, chat: Any, limit: int = 100) -> list[Message]:
        raw_messages = await self.client.get_messages(chat, limit=limit)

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

    async def get_chat_title(self, chat: Any) -> str:
        try:
            entity = await self.client.get_entity(chat)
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
            name = f"{msg.sender.first_name or ''} {msg.sender.last_name or ''}"
            return name.strip() or f"User {msg.sender_id}"
        if isinstance(msg.sender, (Chat, Channel)):
            return msg.sender.title or f"Channel {msg.sender_id}"
        return f"User {msg.sender_id}"
