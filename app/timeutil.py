"""Время клиники. В базе храним «наивное» локальное время клиники (Asia/Almaty)."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.config import settings

TZ = ZoneInfo(settings.timezone)


def now() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None, microsecond=0)


def today() -> date:
    return now().date()


def fmt_date(d: date | datetime | None) -> str:
    return d.strftime("%d.%m.%Y") if d else "—"


def fmt_dt(d: datetime | None) -> str:
    return d.strftime("%d.%m.%Y %H:%M") if d else "—"


def fmt_num(n: int | None) -> str:
    return f"{n or 0:,}".replace(",", " ")
