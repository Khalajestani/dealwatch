from datetime import datetime, timedelta

from dealwatch.models import Item, PricePoint, Run
from dealwatch.services.pricing import Baseline, assess_offer, baseline_for_item, unit_price
from dealwatch.settings import Settings


def _item(**kw) -> Item:
    base = dict(name="Towels", unit="roll", priority="stock_up")
    base.update(kw)
    return Item(**base)


def test_unit_price():
    assert unit_price(4.99, 8) == 0.6238
    assert unit_price(4.99, None) is None
    assert unit_price(4.99, 0) is None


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


def test_a_target_is_always_worth_telling_but_an_unsure_price_never():
    a = _assess(6.40, 0.80, usual=0.86, target_unit_price=0.80)
    assert a.is_deal and a.under_target and a.reason == "At or under your target of €0.80/roll"
    assert _assess(4.50, usual=4.60, target_price=4.50, unit=None).is_deal
    assert not _assess(5.37, 0.17, sure=0.35, usual=0.45).is_deal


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
        b = baseline_for_item(s, item.id, before=now, window_days=90)
        assert b.basis == "unit" and b.n == 3 and b.value == 0.875 and b.lowest == 0.75
        # points at or after `before` are excluded (the current check's own prices)
        b2 = baseline_for_item(s, item.id, before=now - timedelta(days=5), window_days=90)
        assert b2.n == 2
