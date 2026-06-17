import re


def parse_invite_hash(link: str) -> str | None:
    patterns = [
        r"(?:https?://)?t\.me/\+([a-zA-Z0-9_-]+)",
        r"(?:https?://)?t\.me/joinchat/([a-zA-Z0-9_-]+)",
        r"(?:https?://)?telegram\.me/\+([a-zA-Z0-9_-]+)",
        r"(?:https?://)?telegram\.me/joinchat/([a-zA-Z0-9_-]+)",
    ]
    for pattern in patterns:
        if match := re.search(pattern, link.strip()):
            return match.group(1)
    return None


def parse_public_username(link: str) -> str | None:
    patterns = [
        r"(?:https?://)?t\.me/([a-zA-Z][a-zA-Z0-9_]{4,31})(?:[/?#].*)?$",
        r"(?:https?://)?telegram\.me/([a-zA-Z][a-zA-Z0-9_]{4,31})(?:[/?#].*)?$",
        r"@([a-zA-Z][a-zA-Z0-9_]{4,31})$",
    ]
    for pattern in patterns:
        if match := re.search(pattern, link.strip()):
            username = match.group(1)
            if username.lower() not in {"joinchat", "addstickers", "share", "c"}:
                return username
    return None
