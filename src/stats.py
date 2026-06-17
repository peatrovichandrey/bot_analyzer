from collections import Counter
from datetime import datetime, timezone
from html import escape

from src.models import Message

TOP_AUTHORS = 7
DAYS_HISTOGRAM = 10

MEDALS = ["🥇", "🥈", "🥉"]
RANK_DOTS = ["④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩"]

SEP = "━━━━━━━━━━━━━━━"


def _bar(value: int, max_value: int, width: int = 10) -> str:
    if max_value <= 0:
        return "▱" * width
    filled = round(value * width / max_value)
    filled = max(0, min(width, filled))
    return "▰" * filled + "▱" * (width - filled)


def _rank(i: int) -> str:
    if i < len(MEDALS):
        return MEDALS[i]
    idx = i - len(MEDALS)
    if idx < len(RANK_DOTS):
        return RANK_DOTS[idx]
    return f"{i + 1}."


def build_stats(messages: list[Message], chat_title: str) -> str:
    if not messages:
        return f"📊 <b>Статистика — {escape(chat_title)}</b>\n\n<i>Нет сообщений.</i>"

    total = len(messages)
    media_count = sum(1 for m in messages if m.has_media)
    authors = Counter(m.sender_name for m in messages)
    unique_authors = len(authors)

    first_dt = min(m.date for m in messages)
    last_dt = max(m.date for m in messages)

    lines = [
        f"📊 <b>Статистика чата</b>",
        f"<i>«{escape(chat_title)}»</i>",
        SEP,
        f"💬 <b>Всего сообщений:</b> <code>{total}</code>",
        f"👥 <b>Активных авторов:</b> <code>{unique_authors}</code>",
        f"📎 <b>С медиа:</b> <code>{media_count}</code>",
        (
            f"🕒 <b>Период:</b> <i>"
            f"{first_dt.strftime('%d.%m %H:%M')} → "
            f"{last_dt.strftime('%d.%m %H:%M')}</i>"
        ),
    ]

    # === Топ авторов — самое заметное ===
    top = authors.most_common(TOP_AUTHORS)
    if top:
        lines.append("")
        lines.append("🏆 <b>ТОП АВТОРОВ</b>")
        lines.append(SEP)
        max_cnt = top[0][1]
        for i, (name, cnt) in enumerate(top):
            bar = _bar(cnt, max_cnt, width=10)
            rank = _rank(i)
            pct = round(cnt * 100 / total)
            if i < 3:
                # Топ-3 жирным
                lines.append(
                    f"{rank} <b>{escape(name)}</b>\n"
                    f"    {bar}  <code>{cnt}</code> сообщ. <i>({pct}%)</i>"
                )
            else:
                lines.append(
                    f"{rank} {escape(name)}\n"
                    f"    {bar}  <code>{cnt}</code> сообщ. <i>({pct}%)</i>"
                )

    # === По дням ===
    by_day = _bucket_by_day(messages)
    if len(by_day) > 1:
        lines.append("")
        lines.append("📅 <b>АКТИВНОСТЬ ПО ДНЯМ</b>")
        lines.append(SEP)
        max_cnt = max(by_day.values())
        for day, cnt in sorted(by_day.items()):
            bar = _bar(cnt, max_cnt, width=14)
            lines.append(f"<b>{day}</b>  {bar}  <code>{cnt}</code>")

    # === По времени суток ===
    by_hour = _bucket_by_hour(messages)
    if by_hour and any(v > 0 for v in by_hour.values()):
        lines.append("")
        lines.append("⏰ <b>ВРЕМЯ АКТИВНОСТИ</b>")
        lines.append(SEP)
        max_cnt = max(by_hour.values())
        for label, cnt in by_hour.items():
            bar = _bar(cnt, max_cnt, width=12)
            lines.append(f"<b>{label}</b>  {bar}  <code>{cnt}</code>")

    text = "\n".join(lines)
    # Telegram message limit is 4096
    if len(text) > 4000:
        text = text[:4000] + "\n\n<i>… статистика обрезана</i>"
    return text


def _bucket_by_day(messages: list[Message]) -> dict[str, int]:
    buckets: Counter = Counter()
    for m in messages:
        d = m.date.astimezone(timezone.utc) if m.date.tzinfo else m.date
        buckets[d.strftime("%d.%m")] += 1
    if len(buckets) <= DAYS_HISTOGRAM:
        return dict(buckets)
    keys = sorted(buckets.keys())[-DAYS_HISTOGRAM:]
    return {k: buckets[k] for k in keys}


def _bucket_by_hour(messages: list[Message]) -> dict[str, int]:
    bands = [
        ("🌙 00–04", range(0, 4)),
        ("🌅 04–08", range(4, 8)),
        ("☀ 08–12", range(8, 12)),
        ("🌤 12–16", range(12, 16)),
        ("🌆 16–20", range(16, 20)),
        ("🌃 20–24", range(20, 24)),
    ]
    counts: dict[str, int] = {label: 0 for label, _ in bands}
    for m in messages:
        d = m.date
        for label, rng in bands:
            if d.hour in rng:
                counts[label] += 1
                break
    return counts


def now_local_label() -> str:
    return datetime.now().strftime("%d.%m.%Y %H:%M")
