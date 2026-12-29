"""Price normalisation, baselines from history, and the deal decision."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import mean, median

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..formatting import money, per_unit
from ..models import Item, Observation, PricePoint
from ..settings import Settings

MIN_CONFIDENCE = 0.5  # below this an offer is remembered but never called a deal
SOLID_HISTORY = 3  # checks after which the item's own history alone decides
THIN_HISTORY_PCT = 25.0  # until then the discount has to be this big, whatever the priority


def unit_price(price: float | None, pack_quantity: float | None) -> float | None:
    if price is None or not pack_quantity or pack_quantity <= 0:
        return None
    return round(price / pack_quantity, 4)


@dataclass
class Baseline:
    value: float | None = None  # median comparable price in the window
    basis: str | None = None  # "unit" | "pack"
    n: int = 0
    lowest: float | None = None

    def comparable(self, price: float, unit_price_value: float | None) -> float | None:
        """The offer's price on the same footing as this one, None when it cannot be compared."""
        return unit_price_value if self.basis == "unit" else price


def baseline_for_item(session: Session, item_id: int, *, before: datetime, window_days: int) -> Baseline:
    """The item's normal price: median of the best price seen per check (price points) inside the window, strictly
    before `before`, so a check never compares against itself. Per unit when the history has unit prices (fair
    across pack sizes), else per pack."""
    since = before - timedelta(days=window_days)
    return baseline_of(
        session.scalars(
            select(PricePoint).where(
                PricePoint.item_id == item_id, PricePoint.observed_at >= since, PricePoint.observed_at < before
            )
        ).all()
    )


def baseline_of(points: Sequence[PricePoint]) -> Baseline:
    unit_values = [p.min_unit_price for p in points if p.min_unit_price is not None]
    if unit_values:
        return Baseline(value=round(median(unit_values), 4), basis="unit", n=len(unit_values), lowest=min(unit_values))
    pack_values = [p.min_price for p in points]
    if pack_values:
        return Baseline(value=round(median(pack_values), 4), basis="pack", n=len(pack_values), lowest=min(pack_values))
    return Baseline()


def deal_bar(item_priority: str, baseline: Baseline, settings: Settings) -> float:
    """How far below normal (%) a price has to be: what the priority asks, and more while there is little history."""
    bar = settings.discount_for(item_priority)
    return bar if baseline.n >= SOLID_HISTORY else max(bar, THIN_HISTORY_PCT)


@dataclass
class Assessment:
    discount_pct: float | None = None  # below the usual price, or below the shop's regular one without history
    under_target: bool = False
    is_deal: bool = False
    reason: str = ""


def assess_offer(
    *,
    price: float,
    unit_price_value: float | None,
    list_price: float | None,
    confidence: float,
    baseline: Baseline,
    item: Item,
    settings: Settings,
    cheapest: float | None = None,
) -> Assessment:
    """Is this offer worth telling about?

    The item's own history decides. A shop's "van" price is easily inflated, so it only counts while there is little
    history, and never for an offer that is dearer than what was seen before or than `cheapest`, the best comparable
    price of the same check. At or under the owner's target is always worth telling."""
    result = Assessment()
    currency = settings.currency
    unit = item.unit if baseline.basis == "unit" else None
    comparable = baseline.comparable(price, unit_price_value)

    if baseline.value and comparable is not None:
        result.discount_pct = round((baseline.value - comparable) / baseline.value * 100, 1)
        if result.discount_pct > 0:
            result.reason = (
                f"{result.discount_pct:.0f}% under its usual {per_unit(baseline.value, unit, currency)}"
                f" ({baseline.n} check{'s' if baseline.n != 1 else ''})"
            )
            if baseline.lowest is not None and comparable < baseline.lowest:
                result.reason += ", the lowest so far"
    if baseline.n < SOLID_HISTORY and list_price and list_price > price:
        footing = unit_price_value if unit_price_value is not None else price
        seen = [p for p in (baseline.lowest, cheapest) if p is not None]
        off_list = round((list_price - price) / list_price * 100, 1)
        if all(footing <= p + 1e-9 for p in seen) and off_list > (result.discount_pct or 0):
            result.discount_pct = off_list
            result.reason = (
                f"{off_list:.0f}% under the shop's regular {money(list_price, currency)}, little history yet"
            )

    if (
        item.target_unit_price is not None
        and unit_price_value is not None
        and unit_price_value <= item.target_unit_price
    ):
        result.under_target = True
        result.reason = f"At or under your target of {per_unit(item.target_unit_price, item.unit, currency)}"
    if item.target_price is not None and price <= item.target_price:
        result.under_target = True
        result.reason = f"At or under your target of {money(item.target_price, currency)}"

    big_enough = result.discount_pct is not None and result.discount_pct >= deal_bar(item.priority, baseline, settings)
    result.is_deal = confidence >= MIN_CONFIDENCE and (result.under_target or big_enough)
    return result


def summarize_offers(observations: list[Observation]) -> dict:
    """Aggregate one run's offers for an item into the fields of a PricePoint (without ids)."""
    if not observations:
        raise ValueError("no observations to summarise")
    prices = [o.price for o in observations]
    unit_prices = [o.unit_price for o in observations if o.unit_price is not None]
    best = min(observations, key=lambda o: (0, o.unit_price) if o.unit_price is not None else (1, o.price))
    units = [o.unit for o in observations if o.unit]
    return {
        "n_offers": len(observations),
        "n_retailers": len({o.retailer_domain for o in observations}),
        "unit": max(set(units), key=units.count) if units else None,
        "min_price": round(min(prices), 4),
        "avg_price": round(mean(prices), 4),
        "median_price": round(median(prices), 4),
        "max_price": round(max(prices), 4),
        "min_unit_price": round(min(unit_prices), 4) if unit_prices else None,
        "avg_unit_price": round(mean(unit_prices), 4) if unit_prices else None,
        "median_unit_price": round(median(unit_prices), 4) if unit_prices else None,
        "max_unit_price": round(max(unit_prices), 4) if unit_prices else None,
        "best_price": best.price,
        "best_unit_price": best.unit_price,
        "best_pack_quantity": best.pack_quantity,
        "best_domain": best.retailer_domain,
        "best_url": best.url,
        "best_promo_type": best.promo_type or "none",
        "promo_count": sum(1 for o in observations if o.promo_type and o.promo_type != "none"),
        "deal_count": sum(1 for o in observations if o.is_deal),
    }
