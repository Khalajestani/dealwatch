from datetime import datetime, timedelta

from conftest import FakeSearchClient
from sqlalchemy import select

from dealwatch.items import apply_action
from dealwatch.models import Item, Observation, PricePoint, Run
from dealwatch.queries import latest_best_offers, live_deals, past_deals
from dealwatch.services.insights import deal_cards, item_insights, look_back, shop_breakdown
from dealwatch.services.pricing import baseline_for_item
from dealwatch.services.runner import execute_run
from dealwatch.services.search import GroupSearchResult, ItemResult, Offer
from dealwatch.settings import Settings
from dealwatch.web.charts import price_chart, token_bars

NOW = datetime(2026, 9, 14, 7, 0)


def test_price_points_recorded_per_item_per_run(session_factory):
    run_id = execute_run(session_factory, FakeSearchClient(seed=1), now=NOW)
    with session_factory() as s:
        points = list(s.scalars(select(PricePoint).where(PricePoint.run_id == run_id)))
        found_items = {o.item_id for o in s.scalars(select(Observation).where(Observation.run_id == run_id))}
        assert found_items and {p.item_id for p in points} == found_items and len(points) == len(found_items)
        for p in points:
            assert p.min_price <= p.median_price <= p.max_price and p.min_price <= p.avg_price <= p.max_price
            assert p.n_offers >= 1 and p.n_retailers >= 1 and p.best_domain and p.best_url.startswith("https://")
            assert p.observed_at == NOW and p.best_price >= p.min_price
            if p.unit:
                assert p.min_unit_price is not None and p.best_unit_price == p.min_unit_price


def test_baseline_uses_price_points(session_factory):
    execute_run(session_factory, FakeSearchClient(seed=1), now=NOW)
    execute_run(session_factory, FakeSearchClient(seed=2), now=NOW + timedelta(days=7))
    execute_run(session_factory, FakeSearchClient(seed=3), now=NOW + timedelta(days=14))
    with session_factory() as s:
        before = NOW + timedelta(days=14)
        for item in s.scalars(select(Item)):
            prior = [
                p for p in s.scalars(select(PricePoint).where(PricePoint.item_id == item.id)) if p.observed_at < before
            ]
            b = baseline_for_item(s, item, before=before, window_days=90)
            assert b.n == len(prior)
            assert (b.basis == "unit" and b.value is not None) if prior else b.value is None


def _add_points(session, item_id, unit_values, domains=("ah.nl",), start=NOW - timedelta(days=60)):
    for i, v in enumerate(unit_values):
        run = Run(started_at=start + timedelta(days=7 * i), status="success")
        session.add(run)
        session.flush()
        session.add(
            PricePoint(
                item_id=item_id,
                run_id=run.id,
                observed_at=run.started_at,
                n_offers=2,
                n_retailers=2,
                unit="roll",
                min_price=v * 8,
                avg_price=v * 8 * 1.1,
                median_price=v * 8 * 1.05,
                max_price=v * 8 * 1.2,
                min_unit_price=v,
                avg_unit_price=v * 1.1,
                median_unit_price=v * 1.05,
                max_unit_price=v * 1.2,
                best_price=v * 8,
                best_unit_price=v,
                best_pack_quantity=8,
                best_domain=domains[i % len(domains)],
                best_url="https://x.nl/1",
                promo_count=1 if i % 2 else 0,
            )
        )
    session.commit()


def test_item_insight_statistics(session_factory):
    with session_factory() as s:
        item = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        shampoo = s.scalar(select(Item).where(Item.name == "Shampoo"))
        _add_points(s, item.id, [0.90, 0.88, 0.86, 0.84, 0.82, 0.70], domains=("ah.nl", "jumbo.com"))
        both = item_insights(s, [item, shampoo], Settings(), NOW)
        ins, empty = both[item.id], both[shampoo.id]
    assert ins.basis == "unit" and len(ins.points) == 6 and ins.unit == "roll"
    assert ins.last.best == 0.70 and ins.low.best == 0.70 and ins.low.domain == "jumbo.com"
    assert ins.usual_price == 0.86 and ins.under_pct == 19, "against the checks before the latest"
    assert ins.trend == "falling" and ins.best_domain == "ah.nl" and ins.avg_30d == 0.70
    assert not empty.points and empty.trend == "n/a" and empty.last is None and empty.under_pct is None


def test_shop_breakdown(session_factory):
    execute_run(session_factory, FakeSearchClient(seed=4), now=NOW)
    with session_factory() as s:
        item = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        stats = shop_breakdown(s, item, "unit")
        assert stats and stats == sorted(stats, key=lambda r: (r.last, r.low))
        assert all(r.low <= r.last and r.last_seen == NOW for r in stats)


def test_most_checks_decide_the_footing_and_the_usual_price_follows(session_factory):
    with session_factory() as s:
        item = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        _add_points(s, item.id, [0.90, 0.88, 0.86, 0.84])
        for point in s.scalars(select(PricePoint).where(PricePoint.item_id == item.id)).all()[1:]:
            point.min_unit_price = None  # one check in four knew the pack
        ins = item_insights(s, [item], Settings(), NOW)[item.id]
    assert ins.basis == "pack" and len(ins.points) == 4 and ins.usual.n == 3
    assert ins.usual_price == 0.88 * 8 and ins.under_pct is not None, "not a dash"


class Shelf:
    """Finds exactly these offers, one batch per check."""

    def __init__(self, **offers):
        self.offers = offers

    def search_group(self, group, settings, today):
        found = GroupSearchResult(group.index, "fake", tokens=30000, lookups=["search: x", "page: https://www.ah.nl/1"])
        for item in group.items:
            offers = self.offers.get(item.name.split()[0], [])
            found.results.append(ItemResult(item_id=item.id, status="found" if offers else "not_found", offers=offers))
        return found


def offer(url, price, pack, **more):
    return Offer(
        retailer_domain="ah.nl", title="Page", url=url, price=price, pack_quantity=pack, confidence=0.8, **more
    )


def test_a_deal_shows_its_shops_and_the_look_back_adds_up(session_factory):
    with session_factory() as s:
        towels = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        towels.target_price = towels.target_unit_price = None
        _add_points(s, towels.id, [0.90, 0.88, 0.86])
    offers = [
        offer("https://www.ah.nl/1", 4.00, 8, seen_on="page"),
        offer("https://www.jumbo.com/1", 9.60, 12),
        offer("https://www.jumbo.com/2", 6.00, 8),
        offer("https://www.kruidvat.nl/1", 7.00, 8),
        offer("https://www.bol.com/1", 8.00, 8),
        offer("https://www.example.org/1", 1.00, 8),
        offer("ah.nl.example.org/2", 1.00, 8),
    ]
    execute_run(session_factory, Shelf(Kitchen=offers), now=NOW)
    with session_factory() as s:
        (card,) = deal_cards(s, live_deals(s, NOW))
        assert [(o.domain, o.value) for o in card.offers] == [
            ("ah.nl", 0.5),
            ("jumbo.com", 0.75),
            ("kruidvat.nl", 0.875),
        ]
        assert card.unit == "roll" and card.deal.usual == 0.88 and card.saving == 3.04 and card.is_lowest
        assert card.checks == 4 and card.low.best == 0.86 and not card.on_target
        assert card.width(0.5) < card.width(card.deal.usual) < 100
        apply_action(s, s.get(Item, card.item.id), "bought", Settings())
        back = look_back(s, past_deals(s, NOW.date()))
        assert len(back.bought) == 1 and round(back.saved, 2) == 3.04 and back.left == 0
        assert back.checks == 4 and back.tokens_per_check == back.tokens[-1][1] and back.shops_with_price >= 4
        assert back.cheapest[0] == ("ah.nl", 4)


def test_a_price_without_its_pack_is_not_held_against_a_unit_price(session_factory):
    with session_factory() as s:
        towels = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        towels.target_price = 5.0
        _add_points(s, towels.id, [0.90, 0.88, 0.86])
    execute_run(session_factory, Shelf(Kitchen=[offer("https://www.ah.nl/1", 4.00, None)]), now=NOW)
    with session_factory() as s:
        (card,) = deal_cards(s, live_deals(s, NOW))
        assert card.unit is None and card.deal.value == 4.00 and card.on_target
        assert card.saving is None and (card.deal.usual is None or card.deal.usual > 1), "never 4.00 against 0.88"


def test_a_price_claude_was_not_sure_of_is_kept_but_never_counts(session_factory):
    """Kitchen towels were once "usually €0.27 a roll" because of a misread €0.17, and no real deal could beat that."""
    with session_factory() as s:
        towels = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        _add_points(s, towels.id, [0.90, 0.88, 0.86])
    unsure = offer("https://www.bol.com/1", 1.34, 8).model_copy(update={"confidence": 0.35})
    execute_run(session_factory, Shelf(Kitchen=[offer("https://www.ah.nl/1", 6.80, 8), unsure]), now=NOW)
    later = NOW + timedelta(days=7)
    execute_run(session_factory, Shelf(Kitchen=[unsure]), now=later)
    with session_factory() as s:
        towels = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        [sure, only_unsure] = [
            s.scalars(select(PricePoint).where(PricePoint.item_id == towels.id, PricePoint.observed_at == at)).all()
            for at in (NOW, later)
        ]
        assert [(p.min_unit_price, p.n_offers, p.best_domain) for p in sure] == [(0.85, 1, "ah.nl")]
        assert only_unsure == [], "a check with nothing sure is no price"
        assert len([o for o in towels.observations if o.confidence < 0.5]) == 2, "the offers themselves stay"
        assert [shop.domain for shop in shop_breakdown(s, towels, "unit")] == ["ah.nl"]
        assert latest_best_offers(s, [towels.id])[towels.id].price == 6.80


def test_a_check_that_only_finds_a_dear_brand_makes_no_deal_of_the_normal_price(session_factory):
    """Tuna in olive oil, €1.89 a tin: two checks that only found one of €5.17 made it "46% under its usual €3.53"."""
    with session_factory() as s:
        item = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        item.target_price = item.target_unit_price = None
        _add_points(s, item.id, [1.89, 1.89], start=NOW - timedelta(days=74))
    for week, (each, usual) in enumerate([(5.17, None), (5.17, None), (1.89, None), (1.20, 1.89)]):
        at = NOW + timedelta(days=7 * week)
        found = [offer("https://www.ah.nl/1", round(each * 8, 2), 8)]
        execute_run(session_factory, Shelf(Kitchen=found), now=at, force=True)
        with session_factory() as s:
            assert [deal.usual for deal, _ in live_deals(s, at)] == ([usual] if usual else []), (week, each)


def test_charts():
    points = [(NOW - timedelta(days=7 * i), 1.0 + 0.1 * i) for i in range(4)][::-1]
    chart = price_chart(points, 1.25, lambda v: f"€{v:.2f}")
    assert chart.count("<path") == 1 and chart.count("<circle") == 4 and 'class="usual"' in chart
    assert "now €1.00, usually €1.25" in chart and "14/09/2026: €1.00" in chart
    single = price_chart(points[-1:], None, lambda v: "<b>")
    assert "<circle" in single and 'class="usual"' not in single and "<b>" not in single, "text is escaped"
    many = price_chart([(NOW + timedelta(days=i), 2.0) for i in range(60)], 2.0, str)
    assert many.count("<circle") == 1, "only the latest price has a dot"
    bars = token_bars([(NOW, 40000), (NOW + timedelta(days=1), 20000)])
    assert bars.count("<rect") == 2 and "14/09 40k, 15/09 20k" in bars
