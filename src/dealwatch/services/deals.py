"""The life of a deal: found by a check, open until it ends or you decide, quiet after Not now until something changes.

A check calls `assess_run`, which judges every offer against the item's history and then settles each checked item:
its best deal opens, refreshes, stays set aside or ends. The pages and Ask call `dismiss`, `restore` and `bought`.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Deal, Item, Observation, Run, RunItem, utcnow
from ..settings import Settings
from .pricing import MIN_CONFIDENCE, assess_offer, baseline_for_item

# A set-aside offer that drops out of one check and is back in the next is the same offer, not news.
QUIET = timedelta(days=14)
_COPIED = (
    "retailer_domain",
    "title",
    "url",
    "price",
    "list_price",
    "pack_quantity",
    "unit",
    "unit_price",
    "discount_pct",
    "promo_text",
    "valid_until",
    "verified",
)


def assess_run(session: Session, run: Run, settings: Settings) -> None:
    """Judge the check's offers and settle the deal of every item it checked. Items it did not reach keep theirs."""
    offers: dict[int, list[Observation]] = defaultdict(list)
    for obs in session.scalars(select(Observation).where(Observation.run_id == run.id)):
        offers[obs.item_id].append(obs)
    checked = session.scalars(
        select(Item)
        .join(RunItem, RunItem.item_id == Item.id)
        .where(RunItem.run_id == run.id, RunItem.status != "error")
        .order_by(Item.id)
    )
    found = 0
    for item in checked.all():
        deal = _best_deal(session, item, offers[item.id], run.started_at, settings)
        found += deal is not None
        _settle(session, item, deal, run.started_at, settings)
    run.deal_count = found
    session.commit()


def _best_deal(
    session: Session, item: Item, offers: list[Observation], at: datetime, settings: Settings
) -> Observation | None:
    baseline = baseline_for_item(session, item.id, before=at, window_days=settings.baseline_window_days)
    credible = [o.comparable_price for o in offers if o.confidence >= MIN_CONFIDENCE]
    for obs in offers:
        result = assess_offer(
            price=obs.price,
            unit_price_value=obs.unit_price,
            list_price=obs.list_price,
            confidence=obs.confidence,
            baseline=baseline,
            item=item,
            settings=settings,
            cheapest=min(credible, default=None),
        )
        obs.baseline_price, obs.baseline_basis = baseline.value, baseline.basis
        obs.discount_pct, obs.under_target = result.discount_pct, result.under_target
        obs.is_deal, obs.reasons = result.is_deal, result.reason or None
    return min((o for o in offers if o.is_deal), key=lambda o: o.comparable_price, default=None)


def latest(session: Session, item_id: int) -> Deal | None:
    return session.scalars(select(Deal).where(Deal.item_id == item_id).order_by(Deal.id.desc())).first()


def _settle(session: Session, item: Item, found: Observation | None, at: datetime, settings: Settings) -> None:
    last = latest(session, item.id)
    if last and last.ended_at is None and last.is_over(at.date()):
        last.ended_at = at
    live = last if last and last.ended_at is None else None

    if found is None:
        # An offer with an end date runs until then, also when a search misses it once.
        if live and live.valid_until is None:
            live.ended_at = at
        return
    if last is None or last.status == "bought" or (last.status == "open" and live is None):
        session.add(_opened(item, found, at))
        return
    if last.status == "open":
        _copy(last, found, at)
        return
    # Set aside: back only when it got clearly cheaper, or when it ended a while ago and this is a new offer.
    cheaper = _clearly_cheaper(found, last, settings.return_drop_pct)
    if cheaper or (live is None and at - last.decided_at >= QUIET):
        last.ended_at = last.ended_at or at
        deal = _opened(item, found, at)
        if cheaper and (found.unit_price is None) == (last.unit_price is None):  # shown on the same footing
            deal.passed_price = last.comparable_price
        session.add(deal)
    else:
        last.last_seen_at, last.ended_at, last.valid_until = at, None, found.valid_until


def _clearly_cheaper(found: Observation, passed: Deal, drop_pct: float) -> bool:
    if (found.unit_price is None) != (passed.unit_price is None):  # not on the same footing: by the pack
        return found.price <= passed.price * (1 - drop_pct / 100)
    return found.comparable_price <= passed.comparable_price * (1 - drop_pct / 100)


def _opened(item: Item, found: Observation, at: datetime) -> Deal:
    deal = Deal(item_id=item.id, status="open", first_seen_at=at)
    _copy(deal, found, at)
    return deal


def _copy(deal: Deal, found: Observation, at: datetime) -> None:
    for name in _COPIED:
        setattr(deal, name, getattr(found, name))
    deal.usual_price, deal.usual_basis = found.baseline_price, found.baseline_basis
    deal.reason, deal.last_seen_at = found.reasons, at


# --- what you decide --------------------------------------------------------------------------


def dismiss(session: Session, deal: Deal) -> str:
    """Not now: quiet until it gets clearly cheaper or a new offer starts."""
    if deal.status != "open":
        raise ValueError("this deal is not open any more")
    deal.status, deal.decided_at = "dismissed", utcnow()
    session.commit()
    return "Set aside until a better or a new offer."


def restore(session: Session, deal: Deal) -> str:
    """Undo Not now."""
    if deal.status != "dismissed":
        raise ValueError("this deal was not set aside")
    if deal.is_over(utcnow().date()):
        raise ValueError("this deal has ended")
    deal.status, deal.decided_at = "open", None
    session.commit()
    return "Back in your deals."


def bought(session: Session, item: Item, at: datetime) -> None:
    """The item was bought: its live deal, if any, is what it was bought for. The caller commits."""
    deal = latest(session, item.id)
    if deal and not deal.is_over(at.date()):
        deal.status, deal.decided_at, deal.ended_at = "bought", at, at


def undo_bought(session: Session, item: Item) -> None:
    """The purchase was a slip: the deal it closed just now is open again, and the last purchase is the one before
    (as far as deals tell). The caller commits."""
    deal = latest(session, item.id)
    if deal and deal.status == "bought" and utcnow() - deal.decided_at < timedelta(days=1):
        deal.status, deal.decided_at, deal.ended_at = "open", None, None
    item.last_bought_at = max((d.decided_at for d in item.deals if d.status == "bought"), default=None)
