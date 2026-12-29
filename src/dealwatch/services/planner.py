"""Decide what to check this run and how to batch it so each Claude run covers several items.

Every Claude run has a fixed cost, so the plan aims for few, full batches: due items are sorted by urgency and
grouped by category, small categories share a batch, and items that are nearly due ride along when a batch has
room (which also lines their schedules up, so later checks share a run too). Each batch gets the shops that serve
its categories; they become the allowlist the app holds Claude's searches and page reads to.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import DEFAULT_UNIT, Item, Retailer
from ..settings import Settings
from .pricing import Baseline, baseline_for_item, deal_bar

PRIORITY_RANK = {"need": 0, "stock_up": 1, "wishlist": 2}
DUE_SLACK = timedelta(hours=12)  # so a weekly item checked Mon 02:35 is due again Mon 02:30
RIDE_ALONG = timedelta(days=2)  # how early an item may join a batch that runs anyway, at most a third of its interval


@dataclass
class PlannedItem:
    id: int
    name: str
    brand: str | None
    category: str
    search_hints: str | None
    unit: str | None
    bulk_ok: bool
    priority: str
    target_price: float | None
    target_unit_price: float | None
    baseline: float | None = None
    baseline_basis: str | None = None
    good_price: float | None = None  # at or under this it is a deal, on the baseline's footing

    @property
    def display_name(self) -> str:
        return f"{self.brand} {self.name}".strip() if self.brand else self.name

    def to_prompt_dict(self) -> dict:
        data = {
            "item_id": self.id,
            "category": self.category,
            "name": self.name,
            "brand": self.brand,
            "hints": self.search_hints,
            "unit": self.unit or DEFAULT_UNIT,
            "bulk_ok": self.bulk_ok,
            "usual_price": self.baseline,
            "good_price": self.good_price,
            "prices_are_per": ("unit" if self.baseline_basis == "unit" else "pack") if self.baseline else None,
            "target_price": self.target_price,
            "target_unit_price": self.target_unit_price,
        }
        return {k: v for k, v in data.items() if v is not None}


@dataclass
class PlannedGroup:
    index: int
    items: list[PlannedItem]
    shops: dict[str, list[str]]  # category -> domains of the shops to look in
    allowed_domains: list[str]
    blocked_domains: list[str]
    max_uses: int  # web lookups (searches and page reads) allowed for the batch

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "items": [
                {"id": i.id, "name": i.display_name, "priority": i.priority, "baseline": i.baseline} for i in self.items
            ],
            "shops": self.shops,
            "blocked_domains": self.blocked_domains,
            "max_uses": self.max_uses,
        }


@dataclass
class RunPlan:
    groups: list[PlannedGroup] = field(default_factory=list)
    deferred: list[str] = field(default_factory=list)  # names of due items over the batch cap
    not_due: list[str] = field(default_factory=list)  # names of watched items skipped this run
    warnings: list[str] = field(default_factory=list)

    @property
    def items_planned(self) -> int:
        return sum(len(g.items) for g in self.groups)

    def to_dict(self) -> dict:
        return {
            "groups": [g.to_dict() for g in self.groups],
            "deferred": self.deferred,
            "not_due": self.not_due,
            "warnings": self.warnings,
        }


def _interval(item: Item, settings: Settings) -> timedelta:
    return timedelta(days=item.check_interval_days or settings.interval_for(item.priority))


def due_at(item: Item, settings: Settings) -> datetime | None:
    """When an active item is next due: after its interval and any snooze. None means due now (never checked)."""
    times = [item.snooze_until] if item.snooze_until else []
    if item.last_checked_at is not None:
        times.append(item.last_checked_at + _interval(item, settings) - DUE_SLACK)
    return max(times, default=None)


def is_due(item: Item, now: datetime, settings: Settings) -> bool:
    if not item.watched:
        return False
    at = due_at(item, settings)
    return at is None or at <= now


def is_checkable(item: Item, now: datetime, *, everything: bool, settings: Settings) -> bool:
    """Whether a check may look for it: what is due, or with `everything` all that is watched and not just bought."""
    return is_due(item, now, settings) or (everything and item.watched and not item.snoozed(now))


def _may_ride_along(item: Item, now: datetime, settings: Settings) -> bool:
    """Nearly due, and not skipped because it was bought."""
    if item.snoozed(now):
        return False
    return due_at(item, settings) <= now + min(RIDE_ALONG, _interval(item, settings) / 3)


def _urgency_key(item: Item) -> tuple:
    return (PRIORITY_RANK.get(item.priority, 9), item.last_checked_at or datetime.min, item.id)


def _chunks(seq: list, size: int) -> list[list]:
    return [seq[i : i + size] for i in range(0, len(seq), max(1, size))]


def _batches(items: list[Item], size: int) -> list[list[Item]]:
    """Items by category in batches of at most `size`, small categories together, most urgent batch first."""
    by_category: dict[str, list[Item]] = {}
    for item in items:
        by_category.setdefault(item.category, []).append(item)
    batches: list[list[Item]] = []
    for chunk in (c for group in by_category.values() for c in _chunks(group, size)):
        room = next((b for b in batches if len(b) + len(chunk) <= size), None)
        if room is None:
            batches.append(chunk)
        else:
            room.extend(chunk)
    return sorted(batches, key=lambda b: min(_urgency_key(i) for i in b))


def _to_planned_item(item: Item, baseline: Baseline, settings: Settings) -> PlannedItem:
    return PlannedItem(
        id=item.id,
        name=item.name,
        brand=item.brand,
        category=item.category,
        search_hints=item.search_hints,
        unit=item.unit,
        bulk_ok=item.bulk_ok,
        priority=item.priority,
        target_price=item.target_price,
        target_unit_price=item.target_unit_price,
        baseline=baseline.value,
        baseline_basis=baseline.basis,
        good_price=round(baseline.value * (1 - deal_bar(item.priority, baseline, settings) / 100), 4)
        if baseline.value
        else None,
    )


def build_plan(session: Session, settings: Settings, *, now: datetime, force: bool = False) -> RunPlan:
    plan = RunPlan()
    items = list(session.scalars(select(Item).where(Item.watched).order_by(Item.id)))
    retailers = list(session.scalars(select(Retailer).order_by(Retailer.sort_order, Retailer.name)))
    enabled = [r for r in retailers if r.status == "enabled"]
    blocked = [r for r in retailers if r.status == "blocked"]

    due = [i for i in items if is_checkable(i, now, everything=force, settings=settings)]
    plan.not_due = [i.display_name for i in items if i not in due]
    if not due:
        plan.warnings.append("Nothing is due for a check right now.")
        return plan
    if settings.search_mode == "allowlist" and not enabled:
        plan.warnings.append(
            "No shop is enabled: enable at least one on the Shops page, or switch search mode to 'open'."
        )
        return plan

    due.sort(key=_urgency_key)
    batches = _batches(due, settings.group_size)
    kept, over = batches[: settings.max_groups_per_run], batches[settings.max_groups_per_run :]
    plan.deferred = [i.display_name for batch in over for i in batch]
    if over:
        plan.warnings.append(
            f"{len(plan.deferred)} due item(s) deferred to the next run by the batch cap ({settings.max_groups_per_run})."
        )
    else:
        room = sum(settings.group_size - len(b) for b in kept)
        early = [i for i in items if i not in due and _may_ride_along(i, now, settings)]
        early = sorted(early, key=lambda i: due_at(i, settings))[:room]
        # Only as many as fit without starting another batch.
        while early and len(_batches([*due, *early], settings.group_size)) > len(kept):
            early.pop()
        kept = _batches([*due, *early], settings.group_size)
    planned = {i.id for batch in batches for i in batch} | {i.id for batch in kept for i in batch}
    plan.not_due = [i.display_name for i in items if i.id not in planned]

    for index, batch in enumerate(kept, start=1):
        shops: dict[str, list[str]] = {}
        for category in dict.fromkeys(i.category for i in batch):
            serving = [r.domain for r in enabled if r.serves(category)]
            if settings.search_mode == "allowlist" and not serving:
                serving = [r.domain for r in enabled]
                plan.warnings.append(f"No enabled shop is tagged for '{category}': all enabled shops are used for it.")
            shops[category] = serving
        plan.groups.append(
            PlannedGroup(
                index=index,
                items=[
                    _to_planned_item(
                        i,
                        baseline_for_item(session, i, before=now, window_days=settings.baseline_window_days),
                        settings,
                    )
                    for i in batch
                ],
                shops=shops,
                allowed_domains=list(dict.fromkeys(d for domains in shops.values() for d in domains))
                if settings.search_mode == "allowlist"
                else [],
                blocked_domains=[r.domain for r in blocked] if settings.search_mode == "open" else [],
                max_uses=max(1, min(settings.max_searches_per_group, 2 * len(batch) + 1)),
            )
        )
    return plan
