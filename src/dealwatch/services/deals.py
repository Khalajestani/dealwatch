"""The life of a deal: found by a check, open until it ends or you decide, quiet after Not now until something changes.

A check calls `assess_run`, which judges every offer against the item's history and then settles each checked item:
its best deal opens, refreshes, stays set aside or ends. The pages and Ask call `dismiss`, `restore` and `bought`.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..formatting import local
from ..models import Deal, Item, Observation, Run, RunItem, utcnow
from ..settings import Settings, get_settings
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
    """Judge the check's offers and settle the deal of every item it checked. Items it did not reach keep theirs, and one
    bought while the check ran is left as the purchase left it: what was found is not a deal you missed."""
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
        # Only while it is running: a check that `migrate.py` replays also sees what was bought long after it.
        if run.status == "running" and item.last_bought_at and item.last_bought_at >= run.started_at:
            continue
        _settle(session, item, deal, run.started_at, settings)
    run.deal_count = found
    session.commit()


def _best_deal(
    session: Session, item: Item, offers: list[Observation], at: datetime, settings: Settings
) -> Observation | None:
    baseline = baseline_for_item(session, item, before=at, window_days=settings.baseline_window_days)
    sure = [o for o in offers if o.confidence >= MIN_CONFIDENCE]
    per_unit = min((o.unit_price for o in sure if o.unit_price is not None), default=None)
    per_pack = min((o.price for o in sure), default=None)
    for obs in offers:
        result = assess_offer(
            price=obs.price,
            unit_price_value=obs.unit_price,
            list_price=obs.list_price,
            confidence=obs.confidence,
            baseline=baseline,
            item=item,
            settings=settings,
            cheapest=per_unit if obs.unit_price is not None else per_pack,
        )
        obs.baseline_price, obs.baseline_basis = baseline.value, baseline.basis
        obs.discount_pct, obs.under_target = result.discount_pct, result.under_target
        obs.is_deal, obs.reasons = result.is_deal, result.reason or None
    return min((o for o in offers if o.is_deal), key=lambda o: o.rank, default=None)


def _today(at: datetime, settings: Settings) -> date:
    """The date an offer's end date is held against: the one on the calendar here, not in UTC."""
    return local(at, settings.timezone).date()


def latest(session: Session, item_id: int) -> Deal | None:
    return session.scalars(select(Deal).where(Deal.item_id == item_id).order_by(Deal.id.desc())).first()


def _settle(session: Session, item: Item, found: Observation | None, at: datetime, settings: Settings) -> None:
    last = latest(session, item.id)
    if last and last.ended_at is None and last.is_over(_today(at, settings)):
        last.ended_at = datetime.combine(last.valid_until + timedelta(days=1), time.min)  # not when it was noticed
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
    if cheaper or (live is None and at - last.ended_at >= QUIET):
        last.ended_at = last.ended_at or at
        deal = _opened(item, found, at)
        if cheaper and _same_footing(found, last):  # else the two prices cannot be shown side by side
            deal.passed_price = last.comparable_price
        session.add(deal)
    else:  # the row keeps the price that was passed on; `restore` fetches the offer as it is now
        last.last_seen_at, last.ended_at, last.valid_until = at, None, found.valid_until


def _same_footing(found: Observation, passed: Deal) -> bool:
    """Both per the same unit, or both per pack."""
    if found.unit_price is None or passed.unit_price is None:
        return found.unit_price is passed.unit_price
    return found.unit == passed.unit


def _clearly_cheaper(found: Observation, passed: Deal, drop_pct: float) -> bool:
    by_unit = found.unit_price is not None and _same_footing(found, passed)
    now, then = (found.unit_price, passed.unit_price) if by_unit else (found.price, passed.price)
    return now <= then * (1 - drop_pct / 100)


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
    """Undo Not now. While it was set aside a check may have found it elsewhere or at another price: that is what comes
    back."""
    if deal.status != "dismissed":
        raise ValueError("this deal was not set aside")
    if deal.is_over(_today(utcnow(), get_settings(session))):
        raise ValueError("this deal has ended")
    seen = session.scalars(
        select(Observation).where(
            Observation.item_id == deal.item_id, Observation.observed_at == deal.last_seen_at, Observation.is_deal
        )
    )
    if offer := min(seen, key=lambda o: o.rank, default=None):
        _copy(deal, offer, deal.last_seen_at)
    deal.status, deal.decided_at = "open", None
    session.commit()
    return "Back in your deals."


def bought(session: Session, item: Item, at: datetime) -> None:
    """The item was bought: its open deal, if any, is what it was bought for. One you had set aside is not, so it only
    ends and counts as no purchase. The caller commits."""
    deal = latest(session, item.id)
    if deal and not deal.is_over(_today(at, get_settings(session))):
        if deal.status == "open":
            deal.status, deal.decided_at = "bought", at
        deal.ended_at = at


def undo_bought(session: Session, item: Item) -> None:
    """The purchase was a slip: the deal it closed just now is on again, and the last purchase is the one before (as
    far as deals tell). The caller commits."""
    deal = latest(session, item.id)
    if deal and deal.ended_at and deal.ended_at == item.last_bought_at and utcnow() - deal.ended_at < timedelta(days=1):
        deal.ended_at = None
        if deal.status == "bought":
            deal.status, deal.decided_at = "open", None
    item.last_bought_at = max((d.decided_at for d in item.deals if d.status == "bought"), default=None)
