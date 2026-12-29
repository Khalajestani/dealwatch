"""Reads shared by the pages and Ask."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .formatting import local
from .models import Deal, Item, Observation, Retailer, Run
from .services.pricing import MIN_CONFIDENCE
from .settings import get_settings


def _latest_check_per_item(item_ids: list[int]):
    """Each item's most recent check with a price Claude was sure of, as (item_id, run_id)."""
    return (
        select(Observation.item_id, func.max(Observation.run_id).label("run_id"))
        .where(Observation.item_id.in_(item_ids), Observation.confidence >= MIN_CONFIDENCE)
        .group_by(Observation.item_id)
        .subquery()
    )


def latest_best_offers(session: Session, item_ids: list[int]) -> dict[int, Observation]:
    """The best offer of each item's most recent check with a price Claude was sure of."""
    best: dict[int, Observation] = {}
    if not item_ids:
        return best
    latest = _latest_check_per_item(item_ids)
    rows = session.scalars(
        select(Observation)
        .join(latest, (Observation.item_id == latest.c.item_id) & (Observation.run_id == latest.c.run_id))
        .where(Observation.confidence >= MIN_CONFIDENCE)
    )
    for obs in rows:
        current = best.get(obs.item_id)
        if current is None or obs.rank < current.rank:
            best[obs.item_id] = obs
    return best


def last_complete_run(session: Session) -> Run | None:
    return session.scalars(select(Run).where(Run.status.in_(["success", "partial"])).order_by(Run.id.desc())).first()


def live_deals(session: Session, now: datetime, status: str = "open") -> list[tuple[Deal, Item]]:
    """The deals that are still on, best first: the open ones, or those set aside. Paused items and items bought,
    for now or for good, are left out."""
    today = local(now, get_settings(session).timezone).date()
    rows = session.execute(
        select(Deal, Item)
        .join(Item, Item.id == Deal.item_id)
        .where(
            Item.watched,
            or_(Item.snooze_until.is_(None), Item.snooze_until <= now),
            Deal.status == status,
            Deal.ended_at.is_(None),
            or_(Deal.valid_until.is_(None), Deal.valid_until >= today),
        )
        .order_by(func.coalesce(Deal.discount_pct, 0).desc(), Deal.id)
    )
    return [(deal, item) for deal, item in rows]


def past_deals(session: Session, today: date) -> list[tuple[Deal, Item]]:
    """Every deal that is over, newest first."""
    rows = session.execute(
        select(Deal, Item)
        .join(Item, Item.id == Deal.item_id)
        .where(or_(Deal.ended_at.is_not(None), Deal.valid_until < today))
        .order_by(Deal.first_seen_at.desc(), Deal.id.desc())
    )
    return [(deal, item) for deal, item in rows]


def shop_namer(session: Session) -> Callable[[str], str]:
    """How a shop reads on the pages: 'Albert Heijn' for ah.nl and its subdomains, else the domain itself."""
    names = dict(session.execute(select(Retailer.domain, Retailer.name)).all())

    def name(domain: str) -> str:
        parts = domain.split(".")
        known = (names.get(".".join(parts[i:])) for i in range(len(parts) - 1))
        return next(filter(None, known), domain)

    return name
