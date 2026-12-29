from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from dealwatch.formatting import friendly_time, pack, per_unit
from dealwatch.models import Item, Retailer
from dealwatch.services.planner import DUE_SLACK, build_plan, due_at, is_due
from dealwatch.settings import Settings

NOW = datetime(2026, 9, 14, 7, 0)


def test_is_due_rules():
    s = Settings()
    assert is_due(Item(name="a", active=True, priority="stock_up"), NOW, s)
    assert not is_due(Item(name="a", active=False), NOW, s)
    assert not is_due(Item(name="a", active=True, priority="stock_up", last_checked_at=NOW - timedelta(days=1)), NOW, s)
    assert is_due(Item(name="a", active=True, priority="stock_up", last_checked_at=NOW - timedelta(days=7)), NOW, s)
    assert is_due(
        Item(name="a", active=True, priority="stock_up", last_checked_at=NOW - timedelta(days=6, hours=13)), NOW, s
    )
    assert not is_due(Item(name="a", active=True, priority="wishlist", last_checked_at=NOW - timedelta(days=7)), NOW, s)
    assert is_due(
        Item(name="a", active=True, priority="need", check_interval_days=1, last_checked_at=NOW - timedelta(days=1)),
        NOW,
        s,
    )
    assert not is_due(Item(name="a", active=True, snooze_until=NOW + timedelta(days=3)), NOW, s)


def test_due_at_takes_the_later_of_interval_and_snooze():
    s = Settings()
    checked = NOW - timedelta(days=2)
    assert due_at(Item(name="a", priority="stock_up"), s) is None, "never checked: due now"
    assert due_at(Item(name="a", priority="stock_up", last_checked_at=checked), s) == checked + timedelta(7) - DUE_SLACK
    snoozed = Item(name="a", priority="need", last_checked_at=checked, snooze_until=NOW + timedelta(days=30))
    assert due_at(snoozed, s) == NOW + timedelta(days=30)


def test_friendly_times_in_the_local_zone():
    tz = "Europe/Amsterdam"
    assert friendly_time(NOW, tz, NOW) == "today 09:00"
    assert friendly_time(NOW - timedelta(days=1), tz, NOW, clock=False) == "yesterday"
    assert friendly_time(NOW.replace(tzinfo=UTC) + timedelta(days=1), tz, NOW) == "tomorrow 09:00"
    assert friendly_time(NOW + timedelta(days=3), tz, NOW) == "Thu 17/09"
    assert friendly_time(NOW - timedelta(days=30), tz, NOW) == "15/08/2026"
    assert friendly_time(None, tz) == "-"


def test_prices_per_unit_read_naturally():
    assert per_unit(0.0111, "ml") == "€1.11/100 ml" and per_unit(3.19, "piece") == "€3.19 each"
    assert per_unit(0.624, "roll") == "€0.62/roll" and per_unit(4.5, None) == "€4.50" and per_unit(None, "ml") == "-"
    assert pack(24, "roll") == "24 rolls" and pack(40, "wash") == "40 washes" and pack(2400, "ml") == "2400 ml"
    assert pack(1, "piece") == "1 piece" and pack(2, None) == "2"


def test_small_categories_share_a_batch_with_their_own_shops(session_factory):
    with session_factory() as s:
        plan = build_plan(s, Settings(), now=NOW)
    assert [[i.category for i in g.items] for g in plan.groups] == [
        ["household"] * 4 + ["personal_care"] * 2,
        ["groceries", "tools_diy"],
    ]
    first, second = plan.groups
    assert "kruidvat.nl" in first.allowed_domains and "mediamarkt.nl" not in first.allowed_domains
    assert "gamma.nl" in second.shops["tools_diy"] and "gamma.nl" not in second.shops["groceries"]
    assert set(second.allowed_domains) == {*second.shops["tools_diy"], *second.shops["groceries"]}
    assert first.max_uses == 10 and second.max_uses == 5 and second.blocked_domains == []
    assert plan.items_planned == 8 and not plan.deferred and not plan.not_due


def test_nearly_due_items_ride_along_only_in_a_batch_that_runs_anyway(session_factory):
    with session_factory() as s:
        towels, paper, tablets, *rest = s.scalars(select(Item).order_by(Item.id))
        for item in (paper, tablets, *rest):
            item.last_checked_at = NOW - timedelta(days=1)
        towels.last_checked_at = NOW - timedelta(days=5)  # weekly: due in a day and a half
        s.commit()
        assert not build_plan(s, Settings(), now=NOW).groups, "nothing is due, so nothing runs"

        paper.last_checked_at = NOW - timedelta(days=7)
        s.commit()
        plan = build_plan(s, Settings(), now=NOW)
        assert [i.id for g in plan.groups for i in g.items] == [paper.id, towels.id]
        assert tablets.display_name in plan.not_due and towels.display_name not in plan.not_due
        assert build_plan(s, Settings(group_size=1), now=NOW).items_planned == 1, "never an extra batch for it"

        towels.snooze_until = NOW + timedelta(days=1)
        s.commit()
        assert build_plan(s, Settings(), now=NOW).items_planned == 1, "just bought: left alone"


def test_batch_cap_defers_least_urgent(session_factory):
    with session_factory() as s:
        plan = build_plan(s, Settings(max_groups_per_run=1), now=NOW)
    assert len(plan.groups) == 1 and len(plan.deferred) == 2
    assert {i.category for i in plan.groups[0].items} == {"household", "personal_care"}, "the wishlist waits"
    assert any("deferred" in w for w in plan.warnings)


def test_group_size_chunks(session_factory):
    with session_factory() as s:
        plan = build_plan(s, Settings(group_size=3), now=NOW)
    assert [len(g.items) for g in plan.groups] == [3, 3, 2]


def test_open_mode_uses_blocklist(session_factory):
    with session_factory() as s:
        kruidvat = s.scalar(select(Retailer).where(Retailer.domain == "kruidvat.nl"))
        kruidvat.status = "blocked"
        s.commit()
        plan = build_plan(s, Settings(search_mode="open"), now=NOW)
    g = plan.groups[0]
    assert g.allowed_domains == [] and g.blocked_domains == ["kruidvat.nl"]
    assert all("kruidvat.nl" not in domains for domains in g.shops.values())


def test_nothing_due_after_check(session_factory):
    with session_factory() as s:
        for item in s.scalars(select(Item)):
            item.last_checked_at = NOW - timedelta(hours=2)
        s.commit()
        plan = build_plan(s, Settings(), now=NOW)
        assert not plan.groups and len(plan.not_due) == 8
        forced = build_plan(s, Settings(), now=NOW, force=True)
        assert forced.items_planned == 8


def test_no_enabled_retailers_warns(session_factory):
    with session_factory() as s:
        for r in s.scalars(select(Retailer)):
            r.status = "disabled"
        s.commit()
        plan = build_plan(s, Settings(), now=NOW)
    assert not plan.groups and any("No shop is enabled" in w for w in plan.warnings)


def test_check_now_leaves_out_what_was_just_bought(session_factory):
    now = datetime(2026, 9, 14, 7, 0)
    with session_factory() as s:
        first, second = s.scalars(select(Item).order_by(Item.id).limit(2))
        first.snooze_until, second.last_checked_at = now + timedelta(days=30), now
        planned = {i.id for g in build_plan(s, Settings(), now=now, force=True).groups for i in g.items}
        assert first.id not in planned and second.id in planned
