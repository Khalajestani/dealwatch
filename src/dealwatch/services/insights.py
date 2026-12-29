"""What the recorded prices say: one item's statistics, the card of a deal, and the look back on Past.

Everything here is derived from `price_points` (one row per item per check), `observations`, `deals` and `runs`;
nothing is stored.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from statistics import mean

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import DEFAULT_UNIT, Deal, Item, Observation, PricePoint, Run
from ..settings import Settings
from .pricing import MIN_CONFIDENCE, Baseline, baseline_of

TREND_THRESHOLD_PCT = 1.5  # per check; below this the trend is "flat"
TREND_WINDOW = 8  # last N checks used for the trend slope
SHOPS_ON_A_CARD = 3
CHECKS_IN_THE_CHART = 8  # of what each check used


# --- one item ---------------------------------------------------------------------------------


@dataclass
class SeriesPoint:
    at: datetime
    best: float  # best comparable price seen that check (per unit when the item has units)
    domain: str
    shops: int  # with a price that check


@dataclass
class ItemInsight:
    basis: str = "pack"  # "unit" | "pack"
    item_unit: str | None = None
    points: list[SeriesPoint] = field(default_factory=list)
    usual: Baseline = field(default_factory=Baseline)  # before the latest check, on the same basis
    low: SeriesPoint | None = None
    avg_30d: float | None = None
    trend: str = "n/a"  # falling | flat | rising | n/a
    best_domain: str | None = None  # most often the cheapest

    @property
    def last(self) -> SeriesPoint | None:
        return self.points[-1] if self.points else None

    @property
    def unit(self) -> str | None:
        """The unit its prices are per, None when they are per pack."""
        return (self.item_unit or DEFAULT_UNIT) if self.basis == "unit" else None

    @property
    def usual_price(self) -> float | None:
        return self.usual.value

    @property
    def under_pct(self) -> int | None:
        """How far the latest price is under the usual one; negative when it is over."""
        return round((self.usual_price - self.last.best) / self.usual_price * 100) if self.usual_price else None


def _slope_pct_per_step(values: list[float]) -> float | None:
    """Least-squares slope of values over their index, as % of the mean per step."""
    n = len(values)
    if n < 3:
        return None
    x_mean, y_mean = (n - 1) / 2, mean(values)
    if y_mean == 0:
        return None
    slope = sum((x - x_mean) * (y - y_mean) for x, y in enumerate(values)) / sum((x - x_mean) ** 2 for x in range(n))
    return slope / y_mean * 100


def item_insight(points: list[PricePoint], item: Item, settings: Settings, now: datetime) -> ItemInsight:
    """The statistics of one item from its price points, oldest first."""
    insight = ItemInsight(item_unit=item.unit)
    if not points:
        return insight
    by_unit = [p for p in points if p.per_unit(item.unit) is not None]
    if len(by_unit) * 2 >= len(points):
        insight.basis, points = "unit", by_unit
    series = insight.points = [
        SeriesPoint(
            at=p.observed_at,
            best=p.min_unit_price if insight.basis == "unit" else p.min_price,
            domain=p.best_domain,
            shops=p.n_retailers,
        )
        for p in points
    ]
    since = series[-1].at - timedelta(days=settings.baseline_window_days)
    insight.usual = baseline_of([p for p in points[:-1] if p.observed_at >= since], item.unit, insight.basis)
    insight.low = min(series, key=lambda s: s.best)
    recent = [s.best for s in series if s.at >= now - timedelta(days=30)]
    insight.avg_30d = mean(recent) if recent else None
    slope = _slope_pct_per_step([s.best for s in series[-TREND_WINDOW:]])
    if slope is not None:
        insight.trend = (
            "falling" if slope < -TREND_THRESHOLD_PCT else ("rising" if slope > TREND_THRESHOLD_PCT else "flat")
        )
    insight.best_domain = Counter(s.domain for s in series).most_common(1)[0][0]
    return insight


def item_insights(session: Session, items: list[Item], settings: Settings, now: datetime) -> dict[int, ItemInsight]:
    points = _points_of(session, [i.id for i in items])
    return {item.id: item_insight(points[item.id], item, settings, now) for item in items}


def _points_of(session: Session, item_ids: list[int]) -> dict[int, list[PricePoint]]:
    """Each item's price points, oldest first."""
    by_item: dict[int, list[PricePoint]] = defaultdict(list)
    query = select(PricePoint).where(PricePoint.item_id.in_(item_ids))
    for point in session.scalars(query.order_by(PricePoint.observed_at, PricePoint.id)):
        by_item[point.item_id].append(point)
    return by_item


@dataclass
class ShopStat:
    domain: str
    low: float
    last: float
    last_seen: datetime


def shop_breakdown(session: Session, item: Item, basis: str) -> list[ShopStat]:
    """What each shop asked for the item: its lowest and its latest price, cheapest shop now first."""
    column = Observation.unit_price if basis == "unit" else Observation.price
    query = select(Observation.retailer_domain, column, Observation.observed_at).where(
        Observation.item_id == item.id, column.is_not(None), Observation.confidence >= MIN_CONFIDENCE
    )
    if basis == "unit":  # not what was counted in another unit, before the item's was changed
        query = query.where(func.coalesce(Observation.unit, item.unit, DEFAULT_UNIT) == (item.unit or DEFAULT_UNIT))
    # Of one check, the cheapest counts.
    rows = session.execute(query.order_by(Observation.observed_at, column.desc()))
    stats: dict[str, ShopStat] = {}
    for domain, price, at in rows:
        known = stats.get(domain)
        stats[domain] = ShopStat(domain, min(price, known.low) if known else price, price, at)
    return sorted(stats.values(), key=lambda s: (s.last, s.low))


# --- the card of a deal -----------------------------------------------------------------------


@dataclass
class ShopOffer:
    domain: str
    url: str
    price: float  # to pay in all
    value: float  # on the footing of the deal
    pack_quantity: float | None
    promo_text: str | None
    verified: bool


@dataclass
class DealCard:
    """A deal with what helps to decide: the other shops of the same check, and how it compares with before."""

    deal: Deal
    item: Item
    offers: list[ShopOffer]  # the deal first, then the cheapest offer of the next cheapest shops
    checks: int  # that had a price for the item, this one included
    low: SeriesPoint | None  # the lowest price before this check

    @property
    def unit(self) -> str | None:
        """What `value` and `usual` are per; None when that is the pack."""
        return (self.deal.unit or DEFAULT_UNIT) if self.deal.by_unit else None

    @property
    def is_lowest(self) -> bool:
        return self.low is not None and self.deal.value <= self.low.best + 1e-9

    @property
    def saving(self) -> float | None:
        """What it saves, when being under the usual price is what makes it a deal (not a shop's "van" price)."""
        usual, off = self.deal.usual, self.deal.discount_pct
        if not usual or off is None or abs((usual - self.deal.value) / usual * 100 - off) > 0.1:
            return None
        return self.deal.saving if self.deal.saving >= 0.01 else None

    @property
    def on_target(self) -> bool:
        item, deal = self.item, self.deal
        return (item.target_price is not None and deal.price <= item.target_price) or (
            item.target_unit_price is not None
            and deal.unit_price is not None
            and deal.unit_price <= item.target_unit_price
        )

    def width(self, value: float) -> float:
        """How long the bar of a price is, in % of the room there is."""
        longest = max([o.value for o in self.offers] + [self.deal.usual or 0]) * 1.04
        return round(value / longest * 100, 2)


def deal_cards(session: Session, deals: list[tuple[Deal, Item]]) -> list[DealCard]:
    points = _points_of(session, [item.id for _, item in deals])
    seen: dict[tuple[int, datetime], list[Observation]] = defaultdict(list)
    for obs in session.scalars(
        select(Observation).where(
            Observation.item_id.in_([item.id for _, item in deals]),
            Observation.observed_at.in_({deal.last_seen_at for deal, _ in deals}),
            Observation.confidence >= MIN_CONFIDENCE,
        )
    ):
        seen[obs.item_id, obs.observed_at].append(obs)
    return [_card(deal, item, points[item.id], seen[item.id, deal.last_seen_at]) for deal, item in deals]


def _card(deal: Deal, item: Item, points: list[PricePoint], seen: list[Observation]) -> DealCard:
    offers = [ShopOffer(deal.retailer_domain, deal.url, deal.price, deal.value, deal.pack_quantity, deal.promo_text, deal.verified)]  # fmt: skip
    others: dict[str, ShopOffer] = {}
    for obs in seen:
        value = obs.unit_price if deal.by_unit else obs.price
        known = others.get(obs.retailer_domain)
        if value is not None and obs.retailer_domain != deal.retailer_domain and (not known or value < known.value):
            others[obs.retailer_domain] = ShopOffer(
                obs.retailer_domain, obs.url, obs.price, value, obs.pack_quantity, obs.promo_text, obs.verified
            )
    offers += sorted(others.values(), key=lambda o: o.value)[: SHOPS_ON_A_CARD - 1]

    before = [
        SeriesPoint(p.observed_at, price, p.best_domain, p.n_retailers)
        for p in points
        if p.observed_at < deal.last_seen_at
        and (price := p.per_unit(deal.unit) if deal.by_unit else p.min_price) is not None
    ]
    low = min(before, key=lambda p: p.best, default=None)
    return DealCard(deal=deal, item=item, offers=offers, checks=len(before) + 1, low=low)


# --- looking back -----------------------------------------------------------------------------


@dataclass
class LookBack:
    """What came of it all: what was saved, where was looked and what that used."""

    since: datetime
    bought: list[tuple[Deal, Item]]
    left: int  # deals passed on or missed
    left_saving: float
    checks: int
    lookups: int  # searches and page reads
    prices: int
    shops_searched: int
    shops_with_price: int
    cheapest: list[tuple[str, int]]  # shop and how often it had the best price
    tokens: list[tuple[datetime, int]]  # the latest checks that kept count, oldest first
    tokens_per_check: int

    @property
    def saved(self) -> float:
        return sum(max(0.0, deal.saving or 0) for deal, _ in self.bought)


def look_back(session: Session, past: list[tuple[Deal, Item]]) -> LookBack | None:
    """The numbers above the past deals; None before the first finished check."""
    runs = session.scalars(select(Run).where(Run.status.in_(["success", "partial"])).order_by(Run.started_at)).all()
    if not runs:
        return None
    left = [deal for deal, _ in past if deal.status != "bought"]
    used = [(run.started_at, run.tokens) for run in runs if run.tokens]
    priced = set(session.scalars(select(Observation.retailer_domain).distinct()))
    return LookBack(
        since=runs[0].started_at,
        bought=[(deal, item) for deal, item in past if deal.status == "bought"],
        left=len(left),
        left_saving=sum(max(0.0, deal.saving or 0) for deal in left),
        checks=len(runs),
        lookups=sum(run.web_lookups for run in runs),
        prices=session.scalar(select(func.count()).select_from(Observation)),
        shops_searched=len(priced | {shop for run in runs for shop in _shops_of(run)}),
        shops_with_price=len(priced),
        cheapest=Counter(session.scalars(select(PricePoint.best_domain))).most_common(6),
        tokens=used[-CHECKS_IN_THE_CHART:],
        tokens_per_check=round(mean(tokens for _, tokens in used)) if used else 0,
    )


def _shops_of(run: Run) -> set[str]:
    """The shops a check looked in (a plan from before 25/12/2026 has them in one list per batch)."""
    groups = json.loads(run.plan_json or "{}").get("groups", [])
    return {
        shop
        for group in groups
        for shops in (group.get("shops") or {"": group.get("allowed_domains") or []}).values()
        for shop in shops
    }
