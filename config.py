import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    tg_api_id: int = int(os.getenv("TG_API_ID", "0"))
    tg_api_hash: str = os.getenv("TG_API_HASH", "")
    tg_bot_token: str = os.getenv("TG_BOT_TOKEN", "")
    bot_username: str = os.getenv("BOT_USERNAME", "")
    ai_api_key: str = os.getenv("AI_API_KEY", "")
    ai_model: str = os.getenv("AI_MODEL", "gpt-4o-mini")
    ai_base_url: str = os.getenv("AI_BASE_URL", "https://api.openai.com/v1")


config = Config()
