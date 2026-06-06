import logging

from aiogram import Bot, Router
from aiogram.filters import Command
from aiogram.types import Message

from src.analyzer import Analyzer
from src.user_client import UserClient

logger = logging.getLogger(__name__)
MESSAGE_LIMIT = 100


def create_router(
    user_client: UserClient,
    analyzer: Analyzer,
) -> Router:
    router = Router()
    processing = set[int]()

    @router.message(Command("start"))
    async def start_handler(msg: Message):
        await msg.answer(
            "Привет! Отправь мне ссылку на Telegram-чат, "
            "и я проанализирую последние 100 сообщений."
        )

    @router.message()
    async def link_handler(msg: Message, bot: Bot):
        if msg.from_user is None:
            return

        user_id = msg.from_user.id

        if user_id in processing:
            await msg.answer("Уже обрабатываю ваш предыдущий запрос, подождите.")
            return

        chat_link = msg.text or msg.caption or ""
        if not chat_link.strip():
            return

        processing.add(user_id)
        status_msg = await msg.answer("Открываю чат...")

        try:
            chat = await user_client.join_chat(chat_link)
            await status_msg.edit_text("Чат открыт. Читаю сообщения...")

            messages = await user_client.get_messages(chat, limit=MESSAGE_LIMIT)
            chat_title = await user_client.get_chat_title(chat)

            if not messages:
                await status_msg.edit_text(
                    f"В чате «{chat_title}» нет текстовых сообщений для анализа."
                )
                return

            await status_msg.edit_text(
                f"Прочитано {len(messages)} сообщений из «{chat_title}». Анализирую..."
            )

            result = await analyzer.analyze(messages)

            text = (
                f"Анализ чата «{chat_title}»\n"
                f"Проанализировано сообщений: {len(messages)}\n\n"
                f"{result}"
            )
            await status_msg.edit_text(text)

        except ValueError as e:
            await status_msg.edit_text(str(e))
        except RuntimeError as e:
            logger.warning("Processing error for user %s: %s", user_id, e)
            await status_msg.edit_text(str(e))
        except Exception:
            logger.exception("Unexpected error for user %s", user_id)
            await status_msg.edit_text("Произошла внутренняя ошибка. Попробуйте позже.")
        finally:
            processing.discard(user_id)

    return router
