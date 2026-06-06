import asyncio
import json
import logging
import urllib.error
import urllib.request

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
        self.provider = config.ai_provider
        self.openai_client = None
        if self.provider == "openai":
            self.openai_client = AsyncOpenAI(
                api_key=config.ai_api_key,
                base_url=config.ai_base_url,
            )

    async def analyze(self, messages: list[Message]) -> str:
        if not messages:
            return "В чате нет сообщений для анализа."

        prompt = self._build_prompt(messages)
        if self.provider == "ollama":
            return await self._analyze_with_ollama(prompt)
        if self.provider == "openai":
            return await self._analyze_with_openai(prompt)
        raise RuntimeError(f"Неизвестный AI_PROVIDER: {self.provider}")

    @staticmethod
    def _build_prompt(messages: list[Message]) -> str:
        lines = []
        for msg in messages:
            ts = msg.date.strftime("%d.%m %H:%M")
            lines.append(f"[{ts}] {msg.sender_name}: {msg.text}")

        text = "\n".join(lines)
        return USER_PROMPT_TEMPLATE.format(count=len(messages), messages=text)

    async def _analyze_with_openai(self, prompt: str) -> str:
        try:
            resp = await self.openai_client.chat.completions.create(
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
            logger.error("OpenAI API error: %s", e)
            raise RuntimeError(f"Ошибка при обращении к OpenAI API: {e}") from e

    async def _analyze_with_ollama(self, prompt: str) -> str:
        full_prompt = f"{SYSTEM_PROMPT}\n\n{prompt}"
        payload = {
            "model": config.ollama_model,
            "prompt": full_prompt,
            "stream": False,
            "options": {
                "temperature": 0.3,
                "num_predict": 1200,
            },
        }

        try:
            return await asyncio.to_thread(self._ollama_generate, payload)
        except urllib.error.URLError as e:
            raise RuntimeError(
                "Ollama не отвечает. Запустите локальную модель: "
                f"ollama run {config.ollama_model}"
            ) from e
        except Exception as e:
            logger.error("Ollama error: %s", e)
            raise RuntimeError(f"Ошибка при обращении к локальной модели Ollama: {e}") from e

    @staticmethod
    def _ollama_generate(payload: dict) -> str:
        url = config.ollama_base_url.rstrip("/") + "/api/generate"
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with urllib.request.urlopen(request, timeout=180) as response:
            raw = response.read().decode("utf-8")
            result = json.loads(raw)

        text = result.get("response", "").strip()
        return text or "Локальная модель не вернула ответа."
