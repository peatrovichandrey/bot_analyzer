import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from telethon import TelegramClient, errors
from telethon.tl.functions.messages import (
    CheckChatInviteRequest,
    DeleteChatUserRequest,
    ImportChatInviteRequest,
)
from telethon.tl.functions.channels import JoinChannelRequest, LeaveChannelRequest
from telethon.tl.types import Chat, Channel

from config import config
from src.invite_links import parse_invite_hash, parse_public_username
from src.message_mapper import to_message
from src.models import Message

logger = logging.getLogger(__name__)

MAX_MESSAGES = 3000


@dataclass(frozen=True)
class JoinResult:
    chat_id: int
    joined_now: bool


class UserClient:
    def __init__(self):
        self.client = TelegramClient(
            "sessions/user",
            config.tg_api_id,
            config.tg_api_hash,
        )
        self._raw_cache: dict[int, Any] = {}

    async def start(self):
        await self.client.start()
        logger.info("User client started")

    async def stop(self):
        await self.client.disconnect()
        logger.info("User client stopped")

    @staticmethod
    def _parse_invite_hash(link: str) -> str | None:
        return parse_invite_hash(link)

    @staticmethod
    def _parse_public_username(link: str) -> str | None:
        return parse_public_username(link)

    async def join_chat(self, chat_link: str) -> JoinResult:
        hash_ = self._parse_invite_hash(chat_link)
        if hash_:
            return await self._join_private_invite(hash_)

        username = self._parse_public_username(chat_link)
        if username:
            return await self._join_public_chat(username)

        raise ValueError("Не удалось распознать ссылку на чат")

    async def _join_private_invite(self, invite_hash: str) -> JoinResult:
        joined_now = True
        try:
            updates_result = await self.client(ImportChatInviteRequest(invite_hash))
        except errors.UserAlreadyParticipantError:
            joined_now = False
            updates_result = await self.client(CheckChatInviteRequest(invite_hash))
        except errors.FloodWaitError as e:
            raise RuntimeError(f"Flood wait: нужно подождать {e.seconds} секунд") from e
        except errors.InviteRequestSentError as e:
            raise ValueError("Для вступления в чат требуется одобрение администратора") from e
        except errors.InviteHashExpiredError as e:
            raise ValueError("Ссылка-приглашение истекла или недействительна") from e
        except errors.InviteHashInvalidError as e:
            raise ValueError("Ссылка-приглашение некорректна") from e

        chat_id = self._extract_chat_id(updates_result)
        if not chat_id:
            raise RuntimeError("Не удалось определить ID чата после вступления")

        return JoinResult(chat_id=chat_id, joined_now=joined_now)

    async def _join_public_chat(self, username: str) -> JoinResult:
        joined_now = True
        try:
            entity = await self.client.get_entity(username)
            try:
                updates_result = await self.client(JoinChannelRequest(entity))
            except errors.UserAlreadyParticipantError:
                return JoinResult(chat_id=entity.id, joined_now=False)
        except errors.FloodWaitError as e:
            raise RuntimeError(f"Flood wait: нужно подождать {e.seconds} секунд") from e
        except (errors.UsernameInvalidError, errors.UsernameNotOccupiedError, ValueError) as e:
            raise ValueError("Публичный чат не найден или ссылка некорректна") from e
        except errors.ChannelPrivateError as e:
            raise RuntimeError("Аккаунт не имеет доступа к этому чату") from e

        chat_id = self._extract_chat_id(updates_result)
        if not chat_id:
            chat_id = entity.id

        return JoinResult(chat_id=chat_id, joined_now=joined_now)

    @staticmethod
    def _extract_chat_id(upd) -> int | None:
        if hasattr(upd, "chats") and upd.chats:
            chat = upd.chats[0]
            if isinstance(chat, (Chat, Channel)):
                return chat.id
        if hasattr(upd, "chat_id"):
            return upd.chat_id
        if hasattr(upd, "chat"):
            chat = upd.chat
            if isinstance(chat, (Chat, Channel)):
                return chat.id
        return None

    async def get_messages(
        self, chat_id: int, days: int | None = None, hours: int | None = None,
    ) -> list[Message]:
        try:
            entity = await self.client.get_entity(chat_id)
        except errors.ChannelPrivateError as e:
            raise RuntimeError("Аккаунт не имеет доступа к чату") from e
        except errors.ChannelInvalidError as e:
            raise RuntimeError("Чат не найден") from e
        except ValueError as e:
            raise RuntimeError(f"Не удалось найти чат: {e}") from e

        if hours is None:
            hours = (days or 1) * 24
        start_date = datetime.now(timezone.utc) - timedelta(hours=hours)

        try:
            raw_messages = await self.client.get_messages(
                entity,
                limit=MAX_MESSAGES,
                offset_date=start_date,
                reverse=True,
            )
        except errors.FloodWaitError as e:
            raise RuntimeError(f"Flood wait: нужно подождать {e.seconds} секунд") from e

        result: list[Message] = []
        for raw_message in raw_messages:
            self._raw_cache[raw_message.id] = raw_message
            message = to_message(raw_message)
            if message is not None:
                result.append(message)

        return result

    async def get_chat_title(self, chat_id: int) -> str:
        try:
            entity = await self.client.get_entity(chat_id)
            if isinstance(entity, Chat):
                return entity.title or "Чат"
            if isinstance(entity, Channel):
                return entity.title or "Канал"
            return "Чат"
        except Exception as e:
            logger.warning("Failed to get chat title for %s: %s", chat_id, e)
            return "Чат"

    async def get_chat_username(self, chat_id: int) -> str | None:
        """Публичный @username чата (для ссылок на сообщения) либо None."""
        try:
            entity = await self.client.get_entity(chat_id)
            return getattr(entity, "username", None)
        except Exception:
            return None

    async def forward_messages(
        self, chat_id: int, message_ids: list[int], target_user_id: int
    ) -> None:
        try:
            source_entity = await self.client.get_entity(chat_id)
        except Exception as e:
            logger.exception("Failed to get source entity %s: %s", chat_id, e)
            return

        try:
            target_entity = await self.client.get_entity(target_user_id)
        except Exception as e:
            logger.exception(
                "Cannot forward: user %s not accessible by Telethon account: %s",
                target_user_id, e,
            )
            return

        try:
            await self.client.forward_messages(
                entity=target_entity,
                messages=message_ids,
                from_peer=source_entity,
            )
            logger.info(
                "Forwarded %d messages from %s to user %s",
                len(message_ids), chat_id, target_user_id,
            )
        except errors.FloodWaitError as e:
            logger.warning("Flood wait on forward: %s seconds", e.seconds)
        except Exception as e:
            logger.exception("Failed to forward messages %s: %s", message_ids, e)

    def clear_cache(self):
        self._raw_cache.clear()

    async def leave_chat(self, chat_id: int) -> bool:
        """Leave the chat/channel after analysis. Returns True on success."""
        try:
            entity = await self.client.get_entity(chat_id)
        except Exception as e:
            logger.warning("leave_chat: cannot resolve entity %s: %s", chat_id, e)
            return False

        try:
            if isinstance(entity, Channel):
                await self.client(LeaveChannelRequest(entity))
            elif isinstance(entity, Chat):
                me = await self.client.get_me()
                await self.client(DeleteChatUserRequest(entity.id, me))
            else:
                logger.info("leave_chat: entity type %s not leavable", type(entity).__name__)
                return False
            logger.info("Left chat %s", chat_id)
            return True
        except errors.FloodWaitError as e:
            logger.warning("leave_chat flood wait %ss for %s", e.seconds, chat_id)
        except Exception as e:
            logger.warning("leave_chat failed for %s: %s", chat_id, e)
        return False

    async def get_media_data(
        self, chat_id: int, message_id: int,
    ) -> tuple[bytes, str, str] | None:
        """Returns (bytes, filename, mime_type) for a message's media, or None."""
        import io
        import os

        msg = self._raw_cache.get(message_id)
        if msg is None:
            logger.warning("Message %s not in cache, fetching...", message_id)
            try:
                entity = await self.client.get_entity(chat_id)
                raw = await self.client.get_messages(entity, ids=[message_id])
                if raw:
                    msg = raw[0]
            except Exception as e:
                logger.exception("Failed to fetch msg %s: %s", message_id, e)
                return None

        if msg is None or not msg.media or not hasattr(msg, "media"):
            return None

        try:
            buf = io.BytesIO()
            path = await self.client.download_media(msg, file=buf)
            buf.seek(0)

            filename = ""
            if hasattr(msg.media, "document") and msg.media.document:
                for attr in msg.media.document.attributes:
                    if hasattr(attr, "file_name"):
                        filename = attr.file_name
                        break
            if not filename and path:
                filename = os.path.basename(path)
            if not filename:
                filename = f"file_{message_id}"

            mime_type = ""
            if hasattr(msg.media, "document") and msg.media.document:
                mime_type = msg.media.document.mime_type or ""
            elif hasattr(msg.media, "photo") and msg.media.photo:
                mime_type = "image/jpeg"

            return (buf.read(), filename, mime_type)
        except Exception as e:
            logger.exception("Failed to get media for msg %s in chat %s", message_id, chat_id)
            return None
