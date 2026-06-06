import logging

from openai import AsyncOpenAI

from config import config
from src.models import Message

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Ты - аналитик Telegram-чатов. Твоя задача - анализировать сообщения "
    "и выделять самое важное. Отвечай кратко и по делу на русском языке."
)

USER_PROMPT_TEMPLATE = (
    "Проанализируй следующие {count} сообщений из Telegram-чата.\n"
    "Выдели:\n"
    "1. Главные темы обсуждения\n"
    "2. Ключевые выводы, вопросы и решения (если есть)\n"
    "3. Общий тон и настроение\n\n"
    "Сообщения:\n"
    "{messages}"
)


class Analyzer:
    def __init__(self):
        self.client = AsyncOpenAI(
            api_key=config.ai_api_key,
            base_url=config.ai_base_url,
        )

    async def analyze(self, messages: list[Message]) -> str:
        if not messages:
            return "В чате нет сообщений для анализа."

        lines = []
        for msg in messages:
            ts = msg.date.strftime("%d.%m %H:%M")
            lines.append(f"[{ts}] {msg.sender_name}: {msg.text}")

        text = "\n".join(lines)
        prompt = USER_PROMPT_TEMPLATE.format(count=len(messages), messages=text)

        try:
            resp = await self.client.chat.completions.create(
                model=config.ai_model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.3,
                max_tokens=1500,
            )
            return resp.choices[0].message.content or "AI не вернул ответа."
        except Exception as e:
            logger.error("AI API error: %s", e)
            raise RuntimeError(f"Ошибка при обращении к AI: {e}") from e
