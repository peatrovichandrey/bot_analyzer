from html import escape
from typing import Any

from telethon.tl.types import (
    MessageEntityBold,
    MessageEntityCode,
    MessageEntityItalic,
    MessageEntityMentionName,
    MessageEntityPre,
    MessageEntityStrike,
    MessageEntityTextUrl,
    MessageEntityUnderline,
)

from src.models import Message


def get_sender_name(sender: Any, sender_id: int | None) -> str:
    if sender is None:
        return f"User {sender_id}"

    first = getattr(sender, "first_name", None)
    last = getattr(sender, "last_name", None)
    if first or last:
        return " ".join(p for p in [first, last] if p).strip() or f"User {sender_id}"

    title = getattr(sender, "title", None)
    return title or f"User {sender_id}"


def get_media_type(raw: Any) -> str | None:
    for attr, label in [
        ("photo", "фото"),
        ("video", "видео"),
        ("document", "документ"),
        ("sticker", "стикер"),
        ("voice", "голосовое"),
        ("audio", "аудио"),
        ("animation", "GIF"),
        ("video_note", "видеокружок"),
    ]:
        if getattr(raw, attr, None):
            return label
    return None


TAG_MAP = {
    MessageEntityBold: "b",
    MessageEntityItalic: "i",
    MessageEntityCode: "code",
    MessageEntityPre: "pre",
    MessageEntityUnderline: "u",
    MessageEntityStrike: "s",
}


def _entity_tag(ent: Any):
    if isinstance(ent, MessageEntityTextUrl):
        return ("a", ent.url)
    if isinstance(ent, MessageEntityMentionName):
        return ("a", f"tg://user?id={ent.user_id}")
    return TAG_MAP.get(type(ent))


def entities_to_html(text: str, entities: list | None) -> str:
    if not entities:
        return escape(text)

    opens: dict[int, list] = {}
    closes: dict[int, list] = {}
    for e in entities:
        start = e.offset
        end = e.offset + e.length
        tag = _entity_tag(e)
        if tag is None:
            continue
        opens.setdefault(start, []).append(tag)
        closes.setdefault(end, []).append(tag)

    result = []
    for i, ch in enumerate(text):
        for tag in closes.get(i, []):
            result.append(f"</{tag if isinstance(tag, str) else tag[0]}>")
        for tag in opens.get(i, []):
            if isinstance(tag, tuple):
                result.append(f'<{tag[0]} href="{escape(tag[1])}">')
            else:
                result.append(f"<{tag}>")
        result.append(escape(ch))
    for tag in closes.get(len(text), []):
        result.append(f"</{tag if isinstance(tag, str) else tag[0]}>")

    return "".join(result)


def to_message(raw: Any) -> Message | None:
    text = getattr(raw, "text", None) or ""
    has_media = get_media_type(raw)
    if not has_media and not text.strip():
        return None

    if not text.strip():
        text = f"[{has_media}]"

    from_id = getattr(raw, "from_id", None)
    sender_id = getattr(from_id, "user_id", None) if from_id else None
    if not sender_id:
        sender_id = getattr(raw, "sender_id", None)

    return Message(
        id=raw.id,
        sender_id=sender_id,
        sender_name=get_sender_name(getattr(raw, "sender", None), sender_id),
        text=text,
        entities=getattr(raw, "entities", None),
        date=raw.date,
        has_media=has_media is not None,
        media_type=has_media,
    )
