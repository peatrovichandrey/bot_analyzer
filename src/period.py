import re
from dataclasses import dataclass

MIN_HOURS = 1
MAX_HOURS = 24 * 365  # 1 year

_UNIT_HOURS = {
    "ч": 1,
    "час": 1,
    "часа": 1,
    "часов": 1,
    "h": 1,
    "hour": 1,
    "hours": 1,
    "д": 24,
    "дн": 24,
    "день": 24,
    "дня": 24,
    "дней": 24,
    "d": 24,
    "day": 24,
    "days": 24,
    "н": 24 * 7,
    "нед": 24 * 7,
    "неделя": 24 * 7,
    "недели": 24 * 7,
    "недель": 24 * 7,
    "w": 24 * 7,
    "week": 24 * 7,
    "weeks": 24 * 7,
    "м": 24 * 7,  # м == неделя (м==minute would conflict with месяц; treat as неделя? actually skip)
}

# Drop ambiguous "м" — we don't want minutes here
_UNIT_HOURS.pop("м", None)


@dataclass(frozen=True)
class Period:
    hours: int

    @property
    def days_float(self) -> float:
        return self.hours / 24

    @property
    def label(self) -> str:
        if self.hours < 24:
            n = self.hours
            return f"{n} {_plural(n, 'час', 'часа', 'часов')}"
        if self.hours % (24 * 7) == 0:
            n = self.hours // (24 * 7)
            return f"{n} {_plural(n, 'неделя', 'недели', 'недель')}"
        if self.hours % 24 == 0:
            n = self.hours // 24
            return f"{n} {_plural(n, 'день', 'дня', 'дней')}"
        return f"{self.hours} ч"


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    last = n % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


def parse_period(text: str) -> Period | None:
    """Parse strings like '12 часов', '2 дня', '5д', '1 неделя', '3'.

    Returns None if input is not a recognizable period.
    """
    if not text:
        return None
    s = text.strip().lower().replace(",", ".")

    # Plain number → assume days
    m = re.fullmatch(r"(\d{1,5})", s)
    if m:
        hours = int(m.group(1)) * 24
        return _clamp(hours)

    m = re.fullmatch(r"(\d{1,5})\s*([a-zа-яё]+)", s)
    if not m:
        return None

    value = int(m.group(1))
    unit = m.group(2).rstrip(".")

    multiplier = _UNIT_HOURS.get(unit)
    if multiplier is None:
        # try shorter prefix
        for k, v in _UNIT_HOURS.items():
            if unit.startswith(k):
                multiplier = v
                break
    if multiplier is None:
        return None

    return _clamp(value * multiplier)


def _clamp(hours: int) -> Period | None:
    if hours < MIN_HOURS:
        return None
    if hours > MAX_HOURS:
        hours = MAX_HOURS
    return Period(hours=hours)
