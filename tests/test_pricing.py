from datetime import datetime, timedelta

from dealwatch.models import Item, PricePoint, Run
from dealwatch.services.pricing import Baseline, assess_offer, baseline_for_item, baseline_of, quantity_in, unit_price
from dealwatch.settings import Settings


def _item(**kw) -> Item:
    base = dict(name="Towels", unit="roll", priority="stock_up")
    base.update(kw)
    return Item(**base)


def test_unit_price():
    assert unit_price(4.99, 8) == 0.6238
    assert unit_price(4.99, None) is None
    assert unit_price(4.99, 0) is None


def test_a_pack_is_counted_in_the_items_unit():
    assert quantity_in("kg", 500, "g") == 0.5 and quantity_in("ml", 1.5, "l") == 1500
    assert (
        quantity_in("roll", 8, "roll") == 8 and quantity_in("roll", 8, None) == 8 and quantity_in(None, 2, "piece") == 2
    )
    assert quantity_in("ml", 6, "piece") is None and quantity_in(None, 500, "g") is None, "says nothing per unit"
    assert quantity_in("kg", None, "g") is None


def _assess(price, per_unit=None, *, was=None, sure=0.8, usual=None, n=5, lowest=None, cheapest=None, **item):
    basis = "unit" if per_unit is not None else "pack"
    return assess_offer(
        price=price,
        unit_price_value=per_unit,
        list_price=was,
        confidence=sure,
        baseline=Baseline(value=usual, basis=basis, n=n, lowest=lowest) if usual else Baseline(),
        item=_item(**item),
        settings=Settings(),
        cheapest=cheapest,
    )


def test_history_decides_and_the_priority_sets_the_bar():
    a = _assess(4.99, 0.62, usual=0.86, lowest=0.70)
    assert a.is_deal and a.discount_pct == 27.9
    assert a.reason == "28% under its usual €0.86/roll (5 checks), the lowest so far"
    assert not _assess(4.99, 0.62, usual=0.86, priority="wishlist").is_deal, "wishlist: only great deals"
    assert not _assess(6.10, 0.76, usual=0.86).is_deal, "12% is no deal for stock up"
    assert _assess(6.10, 0.76, usual=0.86, priority="need").is_deal, "but it is when you need it"


def test_a_shops_van_price_does_not_make_a_deal_once_there_is_history():
    # Real finds that were shown as deals: "44% off", yet far above what the item usually costs.
    assert not _assess(5.99, 0.75, was=10.78, usual=0.38, lowest=0.17).is_deal
    assert not _assess(2.77, 2.77, was=3.69, usual=1.89, n=1, lowest=1.89, unit="piece").is_deal


def test_without_history_only_a_big_discount_on_the_cheapest_offer_counts():
    a = _assess(4.99, was=6.99)
    assert a.is_deal and a.discount_pct == 28.6 and "little history yet" in a.reason
    assert not _assess(4.99, was=5.99).is_deal, "17% is not enough yet"
    assert not _assess(4.99, was=6.99, cheapest=4.50).is_deal, "another shop is simply cheaper"
    assert not _assess(4.99).is_deal, "a promotion without a price to compare is not a deal"


def test_a_price_per_unit_is_not_set_against_a_price_per_pack():
    # Little history, all of it per pack: 12.00 for 8 rolls is dearer than the 5.00 seen before, though 1.50 a roll is not.
    before = Baseline(value=5.0, basis="pack", n=1, lowest=5.0)
    offer = dict(unit_price_value=1.5, list_price=20.0, confidence=0.8, item=_item(), settings=Settings())
    assert not assess_offer(price=12.0, baseline=before, **offer).is_deal
    assert assess_offer(price=12.0, baseline=Baseline(), **offer).is_deal, "without that history it would count"
    # And the other way round: an unknown pack cannot be shown to be cheaper than a price per roll.
    unknown = offer | {"unit_price_value": None}
    assert not assess_offer(price=0.5, baseline=Baseline(value=0.9, basis="unit", n=1, lowest=0.9), **unknown).is_deal


def test_an_item_without_a_unit_is_counted_in_pieces_in_words_too():
    assert _assess(20.0, 10.0, usual=16.0, unit=None).reason == "38% under its usual €16.00 each (5 checks)"
    assert _assess(20.0, 10.0, target_unit_price=11.0, unit=None).reason == "At or under your target of €11.00 each"


def test_a_target_is_always_worth_telling_but_an_unsure_price_never():
    a = _assess(6.40, 0.80, usual=0.86, target_unit_price=0.80)
    assert a.is_deal and a.under_target and a.reason == "At or under your target of €0.80/roll"
    assert _assess(4.50, usual=4.60, target_price=4.50, unit=None).is_deal
    assert not _assess(5.37, 0.17, sure=0.35, usual=0.45).is_deal


def _usual(*best, basis="unit"):
    baseline = baseline_of([PricePoint(min_unit_price=price, min_price=price) for price in best], None, basis)
    return baseline.value, baseline.n


def test_a_price_far_off_the_others_does_not_move_the_usual_one():
    assert _usual(1.89, 1.89, 5.17) == (1.89, 2), "a check that only found a dear brand"
    assert _usual(1.89, 5.17, 1.99, 5.17) == (1.94, 2), "as often as not: what it can be had for counts"
    assert _usual(15.50, 5.60, 5.80, basis="pack") == (5.70, 2), "per pack too"
    assert _usual(0.27, 0.71, 0.65, 0.75) == (0.71, 3), "a misread pack"
    assert _usual(2.00, 2.00, 4.40, 4.40, 4.40) == (4.40, 3), "it really went up: most checks say so"
    assert _usual(0.50, 1.05, 1.00) == (1.00, 3), "1+1 free is the same product, also when shops differ a little"
    assert _usual(0.50, 0.50, 1.00, 1.05) == (0.75, 4), "so the next 1+1 is still well under it"
    assert _usual(0.0013, 0.0006, 0.0013) == (0.0013, 3), "1+1 on a cheap litre, rounded per ml"
    assert _usual() == (None, 0)


def test_baseline_median_and_window(session_factory):
    now = datetime(2026, 9, 14, 7, 0)
    with session_factory() as s:
        item = s.query(Item).first()
        for days_ago, price, qty in [(1, 8.0, 8), (10, 6.0, 8), (20, 7.0, 8), (200, 1.0, 8)]:
            run = Run(started_at=now - timedelta(days=days_ago), status="success")
            s.add(run)
            s.flush()
            per_unit = unit_price(price, qty)
            s.add(
                PricePoint(
                    item_id=item.id,
                    run_id=run.id,
                    observed_at=run.started_at,
                    min_price=price,
                    avg_price=price,
                    median_price=price,
                    max_price=price,
                    min_unit_price=per_unit,
                    best_price=price,
                    best_unit_price=per_unit,
                    best_domain="x.nl",
                    best_url="https://x.nl/p",
                )
            )
        s.commit()
        b = baseline_for_item(s, item, before=now, window_days=90)
        assert b.basis == "unit" and b.n == 3 and b.value == 0.875 and b.lowest == 0.75
        # points at or after `before` are excluded (the current check's own prices)
        b2 = baseline_for_item(s, item, before=now - timedelta(days=5), window_days=90)
        assert b2.n == 2
        # what was counted in another unit, before the item's was changed, only says what a pack costs
        for point in item.price_points:
            point.unit = "roll"
        item.unit = "ml"
        b3 = baseline_for_item(s, item, before=now, window_days=90)
        assert (b3.basis, b3.value, b3.n) == ("pack", 7.0, 3)
