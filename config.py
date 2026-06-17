import os
from dataclasses import dataclass

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv():
        return None

load_dotenv()


@dataclass(frozen=True)
class Config:
    tg_api_id: int = int(os.getenv("TG_API_ID", "0"))
    tg_api_hash: str = os.getenv("TG_API_HASH", "")
    tg_bot_token: str = os.getenv("TG_BOT_TOKEN", "")
    openrouter_api_key: str = os.getenv("OPENROUTER_API_KEY", os.getenv("AI_API_KEY", ""))
    ai_model: str = os.getenv("AI_MODEL", "deepseek/deepseek-v4-flash")
    ai_base_url: str = os.getenv("AI_BASE_URL", "https://openrouter.ai/api/v1")
    # Путь к SQLite-базе логов чатов и настроек автосводки
    db_path: str = os.getenv("DB_PATH", "sessions/chat_log.db")
    required_channel: str = os.getenv("REQUIRED_CHANNEL", "@sutbot_chn")


config = Config()
