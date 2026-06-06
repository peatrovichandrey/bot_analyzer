import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def env_int(name: str, default: int = 0) -> int:
    value = os.getenv(name)
    if not value:
        return default
    return int(value)


@dataclass(frozen=True)
class Config:
    tg_api_id: int = env_int("TG_API_ID")
    tg_api_hash: str = os.getenv("TG_API_HASH", "")
    tg_bot_token: str = os.getenv("TG_BOT_TOKEN", "")
    bot_username: str = os.getenv("BOT_USERNAME", "")

    ai_provider: str = os.getenv("AI_PROVIDER", "ollama").lower()
    ai_api_key: str = os.getenv("AI_API_KEY", "")
    ai_model: str = os.getenv("AI_MODEL", "gpt-4o-mini")
    ai_base_url: str = os.getenv("AI_BASE_URL", "https://api.openai.com/v1")

    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5:0.5b")

    def validate_telegram_api(self):
        missing = []
        if not self.tg_api_id:
            missing.append("TG_API_ID")
        if not self.tg_api_hash:
            missing.append("TG_API_HASH")

        if missing:
            raise RuntimeError(
                "Заполните переменные в .env: " + ", ".join(missing)
            )

    def validate(self):
        missing = []
        if not self.tg_api_id:
            missing.append("TG_API_ID")
        if not self.tg_api_hash:
            missing.append("TG_API_HASH")
        if not self.tg_bot_token:
            missing.append("TG_BOT_TOKEN")
        if not self.bot_username:
            missing.append("BOT_USERNAME")

        if self.ai_provider == "openai" and not self.ai_api_key:
            missing.append("AI_API_KEY")
        if self.ai_provider == "ollama" and not self.ollama_model:
            missing.append("OLLAMA_MODEL")
        if self.ai_provider not in {"ollama", "openai"}:
            missing.append("AI_PROVIDER must be ollama or openai")

        if missing:
            raise RuntimeError(
                "Заполните переменные в .env: " + ", ".join(missing)
            )


config = Config()
