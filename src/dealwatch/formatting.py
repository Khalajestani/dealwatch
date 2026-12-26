"""How prices, dates and times read in the app. The database holds naive UTC; it is converted here, for display only."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = ZoneInfo("UTC")


def money(value: float | None, currency: str = "EUR") -> str:
    if value is None:
        return "-"
    symbol = {"EUR": "€", "USD": "$", "GBP": "£"}.get(currency.upper(), currency + " ")
    return f"{symbol}{value:,.2f}"


def unit_scale(unit: str | None) -> tuple[int, str]:
    """How a price per unit is shown: what to multiply it by, and what to put after it."""
    if unit in ("ml", "g"):  # a price per ml or gram says nothing
        return 100, f"/100 {unit}"
    if unit == "piece":
        return 1, " each"
    return 1, f"/{unit}" if unit else ""


def per_unit(value: float | None, unit: str | None, currency: str = "EUR") -> str:
    """'€0.62/roll', '€1.11/100 ml', '€3.19 each'; without a unit it is the price of the pack."""
    if value is None:
        return "-"
    times, label = unit_scale(unit)
    return money(value * times, currency) + label


def pack(quantity: float, unit: str | None) -> str:
    """'24 rolls', '3 pieces', '2400 ml'."""
    if not unit or quantity == 1 or unit in ("ml", "l", "g", "kg", "m"):
        return f"{quantity:g} {unit or ''}".strip()
    return f"{quantity:g} {unit}{'es' if unit.endswith('sh') else 's'}"


def _local(value: datetime, tz_name: str) -> datetime:
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):  # unknown name in the settings
        tz = UTC
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(tz)


def local_time(value: datetime | None, tz_name: str) -> str:
    return "-" if value is None else f"{_local(value, tz_name):%a %d/%m/%Y %H:%M}"


def local_date(value: datetime | None, tz_name: str) -> str | None:
    """dd/mm/yyyy in the app's time zone, or None."""
    return f"{_local(value, tz_name):%d/%m/%Y}" if value else None


def friendly_time(value: datetime | None, tz_name: str, now: datetime | None = None, clock: bool = True) -> str:
    """'today 07:00', 'yesterday 07:00', 'tomorrow 07:00', 'Wed 14/10' within a week, else dd/mm/yyyy.

    Takes naive UTC (the database) or an aware time (the scheduler); `clock=False` leaves out the time of day."""
    if value is None:
        return "-"
    local = _local(value, tz_name)
    days = (local.date() - _local(now or datetime.now(UTC), tz_name).date()).days
    named = {-1: "yesterday", 0: "today", 1: "tomorrow"}.get(days)
    if named:
        return f"{named} {local:%H:%M}" if clock else named
    return f"{local:%a %d/%m}" if abs(days) < 7 else f"{local:%d/%m/%Y}"
