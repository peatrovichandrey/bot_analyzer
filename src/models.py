from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class Message:
    id: int
    sender_id: int | None
    sender_name: str
    text: str
    date: datetime
    has_media: bool = False
    media_type: str | None = None
    entities: list[Any] | None = None


@dataclass
class ThreadGroup:
    message_ids: list[int] = field(default_factory=list)
    comment: str = ""
    type: str = "discussion"
