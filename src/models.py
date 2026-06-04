from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Message:
    id: int
    sender_id: int | None
    sender_name: str
    text: str
    date: datetime


@dataclass
class AnalysisResult:
    summary: str
    message_count: int
    chat_title: str
