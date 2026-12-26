"""User-editable behaviour settings stored in the DB (`settings` table) and edited on /settings.

To add a setting: add a field with a default on `Settings`, then a `SettingSpec` in SPECS
(the spec drives the settings page and validation). Nothing else is needed.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Setting

# Claude Code's names for the models on the plan. Prices are read from web pages by the model, so a sharper model
# pays off; Haiku is quicker and uses less of the plan's allowance.
MODEL_CHOICES = [
    ("sonnet", "Sonnet: careful and quick enough (recommended)"),
    ("opus", "Opus: most careful, uses the most of your plan"),
    ("haiku", "Haiku: quickest, least of your plan"),
]
EFFORT_CHOICES = [
    ("low", "low: quickest"),
    ("medium", "medium: good balance (recommended)"),
    ("high", "high: most thorough"),
]
SEARCH_MODE_CHOICES = [
    ("allowlist", "Only search enabled retailers (recommended)"),
    ("open", "Search the whole web except blocked retailers"),
]


@dataclass
class SettingSpec:
    key: str
    label: str
    help: str
    group: str
    kind: str = "str"  # str | int | float | bool | choice | time
    choices: list[tuple[str, str]] | None = None
    min: float | None = None
    max: float | None = None


@dataclass
class Settings:
    # Claude / search
    search_model: str = "sonnet"
    search_effort: str = "medium"
    search_mode: str = "allowlist"
    # budget / batching
    group_size: int = 6
    max_groups_per_run: int = 10
    max_searches_per_group: int = 10
    # deal logic
    discount_need_pct: float = 10.0
    discount_stock_up_pct: float = 20.0
    discount_wishlist_pct: float = 30.0
    return_drop_pct: float = 5.0
    baseline_window_days: int = 90
    interval_need_days: int = 3
    interval_stock_up_days: int = 7
    interval_wishlist_days: int = 14
    bought_snooze_days: int = 60
    # locale
    country: str = "NL"
    city: str = "Amsterdam"
    timezone: str = "Europe/Amsterdam"
    currency: str = "EUR"
    # schedule: 02:30, so the 5-hour usage window a check opens on the Claude plan has closed by 07:30
    schedule_enabled: bool = True
    schedule_time: str = "02:30"

    def interval_for(self, priority: str) -> int:
        return {
            "need": self.interval_need_days,
            "stock_up": self.interval_stock_up_days,
            "wishlist": self.interval_wishlist_days,
        }.get(priority, self.interval_stock_up_days)

    def discount_for(self, priority: str) -> float:
        return {
            "need": self.discount_need_pct,
            "stock_up": self.discount_stock_up_pct,
            "wishlist": self.discount_wishlist_pct,
        }.get(priority, self.discount_stock_up_pct)


SPECS: list[SettingSpec] = [
    SettingSpec(
        "search_model",
        "Model",
        "The Claude model on your plan that searches the shops and reads the prices. Nothing is billed: every check counts against your plan's usage limits.",
        "Claude & search",
        "choice",
        MODEL_CHOICES,
    ),
    SettingSpec(
        "search_effort",
        "Effort",
        "How hard the model thinks per batch. Medium is plenty for reading prices; raise it if results look sloppy.",
        "Claude & search",
        "choice",
        EFFORT_CHOICES,
    ),
    SettingSpec(
        "search_mode",
        "Search mode",
        "Allowlist keeps every search and page read to the enabled retailers. Open searches everywhere except blocked retailers.",
        "Claude & search",
        "choice",
        SEARCH_MODE_CHOICES,
    ),
    SettingSpec(
        "group_size",
        "Items per batch",
        "How many items share one Claude run. Bigger batches mean fewer runs, but too big and the model gets sloppy. 4 to 8 works well.",
        "Budget & batching",
        "int",
        min=1,
        max=12,
    ),
    SettingSpec(
        "max_groups_per_run",
        "Max batches per check",
        "Cap on Claude runs per price check. Items beyond the cap wait for the next check (most urgent first).",
        "Budget & batching",
        "int",
        min=1,
        max=100,
    ),
    SettingSpec(
        "max_searches_per_group",
        "Max web lookups per batch",
        "Cap on searches and page reads in one batch, enforced by the app. It is also capped at 2 per item + 1.",
        "Budget & batching",
        "int",
        min=1,
        max=30,
    ),
    SettingSpec(
        "discount_need_pct",
        "Deal from: need (%)",
        "How far below its usual price a need item has to be before you hear about it.",
        "Deal logic",
        "float",
        min=0,
        max=90,
    ),
    SettingSpec(
        "discount_stock_up_pct",
        "Deal from: stock up (%)",
        "The same for stock up items: a real deal.",
        "Deal logic",
        "float",
        min=0,
        max=90,
    ),
    SettingSpec(
        "discount_wishlist_pct",
        "Deal from: wishlist (%)",
        "The same for wishlist items: only a great deal.",
        "Deal logic",
        "float",
        min=0,
        max=90,
    ),
    SettingSpec(
        "return_drop_pct",
        "Show again when cheaper by (%)",
        "A deal you set aside with Not now comes back when its price drops this much further, or when a new offer starts after it ended.",
        "Deal logic",
        "float",
        min=1,
        max=50,
    ),
    SettingSpec(
        "baseline_window_days",
        "Baseline window (days)",
        "Price history window used to compute the normal (median) price per item.",
        "Deal logic",
        "int",
        min=7,
        max=365,
    ),
    SettingSpec(
        "interval_need_days",
        "Check interval: need (days)",
        "How often items with priority need are checked.",
        "Deal logic",
        "int",
        min=1,
        max=90,
    ),
    SettingSpec(
        "interval_stock_up_days",
        "Check interval: stock up (days)",
        "How often stock up items are checked.",
        "Deal logic",
        "int",
        min=1,
        max=90,
    ),
    SettingSpec(
        "interval_wishlist_days",
        "Check interval: wishlist (days)",
        "How often wishlist items are checked.",
        "Deal logic",
        "int",
        min=1,
        max=180,
    ),
    SettingSpec(
        "bought_snooze_days",
        "Snooze after buying (days)",
        "Bought it on a refill (toilet paper, detergent) skips it for this many days. Already bought on a one-off (a charger) moves it to Purchased for good.",
        "Deal logic",
        "int",
        min=0,
        max=365,
    ),
    SettingSpec("country", "Country code", "Two-letter ISO code the searches are aimed at.", "Locale", "str"),
    SettingSpec("city", "City", "Helps the searches find local prices (optional).", "Locale", "str"),
    SettingSpec("timezone", "Time zone", "IANA time zone for the schedule and the times shown.", "Locale", "str"),
    SettingSpec("currency", "Currency", "Currency the prices are expected in.", "Locale", "str"),
    SettingSpec(
        "schedule_enabled",
        "Daily price check",
        "Check the items that are due automatically. Each item is still checked only as often as its priority says.",
        "Schedule",
        "bool",
    ),
    SettingSpec(
        "schedule_time",
        "Start time",
        "When the daily check starts (HH:MM, your time zone, summer and winter time alike). Default 02:30: the 5-hour usage window the check opens on your Claude plan has closed by 07:30, so the morning starts with a fresh one.",
        "Schedule",
        "time",
    ),
]
SPEC_BY_KEY = {spec.key: spec for spec in SPECS}
_FIELD_TYPES = {f.name: f.type for f in fields(Settings)}


def _coerce(key: str, raw: Any) -> Any:
    ftype = _FIELD_TYPES[key]
    if ftype in ("bool", bool):
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in {"1", "true", "yes", "on"}
    if ftype in ("int", int):
        return int(float(str(raw).strip().replace(",", ".")))
    if ftype in ("float", float):
        return float(str(raw).strip().replace(",", "."))
    return str(raw).strip()


def validate_setting(key: str, value: Any) -> Any:
    """Coerce and validate one setting. Raises ValueError with a user-facing message."""
    if key not in SPEC_BY_KEY:
        raise ValueError(f"Unknown setting '{key}'")
    spec = SPEC_BY_KEY[key]
    try:
        value = _coerce(key, value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{spec.label}: invalid value") from exc
    if spec.kind == "choice" and spec.choices and value not in {c[0] for c in spec.choices}:
        raise ValueError(f"{spec.label}: '{value}' is not one of the allowed choices")
    if spec.kind in ("int", "float"):
        if spec.min is not None and value < spec.min:
            raise ValueError(f"{spec.label}: must be at least {spec.min:g}")
        if spec.max is not None and value > spec.max:
            raise ValueError(f"{spec.label}: must be at most {spec.max:g}")
    if spec.kind == "time":
        try:
            value = datetime.strptime(value, "%H:%M").strftime("%H:%M")
        except ValueError:
            raise ValueError(f"{spec.label}: use HH:MM, e.g. 02:30") from None
    if key == "country" and len(value) != 2:
        raise ValueError("Country code must be two letters, e.g. NL")
    if key == "country":
        value = value.upper()
    if key == "timezone":
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"Time zone: '{value}' is not a known IANA time zone, e.g. Europe/Amsterdam") from None
    return value


def get_settings(session: Session) -> Settings:
    settings = Settings()
    for row in session.scalars(select(Setting)):
        if row.key in _FIELD_TYPES:
            with suppress(TypeError, ValueError):  # a corrupt value keeps the default
                setattr(settings, row.key, _coerce(row.key, row.value))
    return settings


def save_settings(session: Session, values: dict[str, Any]) -> list[str]:
    """Validate and persist. Returns a list of error messages (empty on success). Nothing is saved on error."""
    errors: list[str] = []
    clean: dict[str, Any] = {}
    for key, raw in values.items():
        if key not in _FIELD_TYPES:
            continue
        try:
            clean[key] = validate_setting(key, raw)
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        return errors
    for key, value in clean.items():
        row = session.get(Setting, key)
        text_value = str(value).lower() if isinstance(value, bool) else str(value)
        if row is None:
            session.add(Setting(key=key, value=text_value))
        else:
            row.value = text_value
    session.commit()
    return []
