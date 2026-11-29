"""Conservative bounds for dates without inventing a publication day."""
from calendar import monthrange
from datetime import date


def latest_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        parts = value.split("-")
        if len(parts) == 1:
            return date(int(parts[0]), 12, 31)
        if len(parts) == 2:
            year, month = map(int, parts)
            return date(year, month, monthrange(year, month)[1])
        return date.fromisoformat(value[:10])
    except (ValueError, TypeError):
        return None
