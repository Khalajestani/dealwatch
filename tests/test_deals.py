"""The life of a deal: found, kept, set aside, back when something changes, ended, bought; and the old data."""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import select, text

from dealwatch.db import init_db, make_engine, make_session_factory
from dealwatch.items import apply_action
from dealwatch.models import Deal, Item, Observation, PricePoint, Run, RunItem
from dealwatch.queries import live_deals, past_deals
from dealwatch.services import deals
from dealwatch.services.runner import execute_run
from dealwatch.services.search import GroupSearchResult, ItemResult, Offer
from dealwatch.settings import Settings

NOW = datetime(2026, 9, 14, 0, 30)


class Shop:
    """One item, one price per check: `check(price)` is what the shop asks that week."""

    def __init__(self, session_factory):
        self.factory, self.at = session_factory, NOW
        with session_factory() as s:
            for item in s.scalars(select(Item)):
                item.active = item.name == "Kitchen towels"
            s.commit()
        for _ in range(3):  # a solid history: 8 rolls for 8 euro
            self.check(8.0)

    def search_group(self, group, settings, today):
        [item] = group.items
        offers = [Offer(**{"retailer_domain": "ah.nl", "title": "Page", "url": "https://www.ah.nl/1", **self.offer})]
        result = GroupSearchResult(group.index, "x", tokens=900, lookups=["page: https://www.ah.nl/1"])
        result.results = [ItemResult(item_id=item.id, offers=offers if self.offer["price"] else [])]
        return result

    def check(self, price, days=7, **offer) -> list[Deal]:
        """Check after `days`; returns the open deals."""
        self.at += timedelta(days=days)
        self.offer = {"price": price or 0, "pack_quantity": 8, "unit": "roll", "confidence": 0.8, **offer}
        execute_run(self.factory, self, now=self.at, force=True)
        return self.open()

    def open(self) -> list[Deal]:
        with self.factory() as s:
            return [d for d, _ in live_deals(s, self.at)]

    def dismiss(self, monkeypatch) -> None:
        monkeypatch.setattr(deals, "utcnow", lambda: self.at)
        with self.factory() as s:
            [(deal, _)] = live_deals(s, self.at)
            deals.dismiss(s, deal)


@pytest.fixture
def shop(session_factory):
    return Shop(session_factory)


def test_a_deal_stays_one_deal_while_it_lasts_and_ends_with_the_price(shop):
    assert shop.open() == []
    [deal] = shop.check(5.0, seen_on="page")
    assert deal.price == 5.0 and deal.usual_price == 1.0 and deal.discount_pct == 37.5 and deal.verified
    [same] = shop.check(4.8)
    assert same.id == deal.id and same.price == 4.8 and same.first_seen_at == deal.first_seen_at
    assert not same.verified, "this time it was only seen in a search result"
    assert shop.check(8.0) == []
    with shop.factory() as s:
        [(past, _)] = past_deals(s, shop.at.date())
        assert past.id == deal.id and past.status == "open" and past.ended_at == shop.at
        assert s.scalars(select(Run).order_by(Run.id.desc())).first().tokens == 900


def test_an_offer_with_an_end_date_survives_a_missed_search_but_not_its_date(shop):
    until = (shop.at + timedelta(days=10)).date()
    [deal] = shop.check(5.0, days=1, valid_until=until.isoformat())
    assert [d.id for d in shop.check(None, days=2)] == [deal.id]
    shop.at = datetime(until.year, until.month, until.day) + timedelta(days=1)
    assert shop.open() == []


def test_not_now_is_quiet_until_it_gets_clearly_cheaper(shop, monkeypatch):
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    assert shop.check(5.0) == [] and shop.check(4.9) == [], "2% less is not news"
    [back] = shop.check(4.0)
    assert back.status == "open" and back.passed_price == 0.625, "says what you passed on"
    with shop.factory() as s:
        assert [d.status for d in s.scalars(select(Deal).order_by(Deal.id))] == ["dismissed", "open"]


def test_not_now_ends_with_the_offer_and_a_new_one_is_news(shop, monkeypatch):
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    shop.check(8.0, days=3)
    assert shop.check(5.0, days=3) == [], "missed by one check, back in the next: the same offer"
    shop.check(8.0)
    [new] = shop.check(5.0, days=21)
    assert new.passed_price is None


def test_not_now_stays_quiet_for_an_offer_that_ran_on_and_was_missed_once(shop, monkeypatch):
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    assert shop.check(5.0) == [] and shop.check(5.0) == []
    shop.check(8.0)  # three weeks after Not now it drops out of one check
    assert shop.check(5.0) == [], "still the same offer: gone for a week, not for two"
    shop.check(8.0)
    shop.check(8.0)
    assert len(shop.check(5.0)) == 1, "gone for two weeks: a new one"


def test_an_offer_ends_on_its_date_not_when_a_check_notices(shop, monkeypatch):
    until = (shop.at + timedelta(days=3)).date()
    shop.check(5.0, days=1, valid_until=until.isoformat())
    shop.dismiss(monkeypatch)
    [new] = shop.check(5.0, days=20)
    with shop.factory() as s:
        [(old, _)] = past_deals(s, shop.at.date())
        assert old.ended_at == datetime(until.year, until.month, until.day) + timedelta(days=1) and new.id != old.id


def test_the_last_day_of_an_offer_is_the_one_on_the_calendar_here(shop):
    until = (shop.at + timedelta(days=3)).date()
    shop.check(5.0, days=1, valid_until=until.isoformat())
    evening = datetime(until.year, until.month, until.day, 21, 30)  # 23:30 in Amsterdam
    with shop.factory() as s:
        assert len(live_deals(s, evening)) == 1
        assert live_deals(s, evening + timedelta(hours=1)) == [], "00:30 the next day there, though not yet in UTC"


def test_bring_back_shows_the_offer_as_it_is_now_not_as_you_passed_it(shop, monkeypatch):
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    until = (shop.at + timedelta(days=12)).date()
    assert shop.check(5.1, url="https://www.jumbo.com/1", valid_until=until.isoformat()) == []
    monkeypatch.setattr(deals, "utcnow", lambda: shop.at)
    with shop.factory() as s:
        [(deal, _)] = live_deals(s, shop.at, "dismissed")
        assert deal.price == 5.0, "what a later price is held against"
        deals.restore(s, deal)
    [back] = shop.open()
    assert (back.id, back.price, back.retailer_domain, back.valid_until) == (deal.id, 5.1, "jumbo.com", until)
    assert back.url == "https://www.jumbo.com/1"


def test_a_price_that_creeps_down_still_comes_back(shop, monkeypatch):
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    assert shop.check(4.9) == [] and shop.check(4.8) == [], "each step is small"
    [back] = shop.check(4.7)
    assert back.passed_price == 0.625, "6% under what you passed at"


def test_another_unit_is_not_a_cheaper_price(shop, monkeypatch):
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    with shop.factory() as s:
        s.scalar(select(Item).where(Item.name == "Kitchen towels")).unit = "m"
        s.commit()
    assert shop.check(5.0, pack_quantity=100, unit="m") == [], "0.05 per metre is not 92% under 0.63 per roll"


def test_bring_back_and_what_cannot_be_decided_twice(shop, monkeypatch):
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    with shop.factory() as s:
        [(deal, _)] = live_deals(s, shop.at, "dismissed")
        with pytest.raises(ValueError):
            deals.dismiss(s, deal)
        deals.restore(s, deal)
        with pytest.raises(ValueError):
            deals.restore(s, deal)
    assert len(shop.open()) == 1


def test_a_deal_that_ended_cannot_be_brought_back(shop, monkeypatch):
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    shop.check(8.0, days=3)
    with shop.factory() as s:
        [(deal, _)] = past_deals(s, shop.at.date())
        with pytest.raises(ValueError, match="ended"):
            deals.restore(s, deal)
        assert deal.status == "dismissed", "the record keeps what you decided"


@pytest.mark.parametrize("action", ["bought", "already_bought"])
def test_buying_closes_the_deal_and_undo_opens_it(shop, monkeypatch, action):
    monkeypatch.setattr("dealwatch.items.utcnow", lambda: shop.at)
    monkeypatch.setattr(deals, "utcnow", lambda: shop.at)
    shop.check(5.0)
    with shop.factory() as s:
        item = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        apply_action(s, item, action, Settings())
        [(deal, _)] = past_deals(s, shop.at.date())
        assert deal.status == "bought" and live_deals(s, shop.at) == []
        apply_action(s, item, "undo_bought", Settings())
        assert item.watched and item.snooze_until is None
    assert len(shop.open()) == 1


@pytest.mark.parametrize("before, after", [("open", ["bought"]), ("set aside", ["dismissed"]), ("no deal", [])])
def test_what_you_buy_while_a_check_runs_is_not_a_deal_you_missed(shop, monkeypatch, before, after):
    if before != "no deal":
        shop.check(5.0)
    if before == "set aside":
        shop.dismiss(monkeypatch)
    search = shop.search_group

    def buying_meanwhile(group, settings, today):
        monkeypatch.setattr("dealwatch.items.utcnow", lambda: shop.at + timedelta(minutes=1))
        with shop.factory() as s:
            apply_action(s, s.scalar(select(Item).where(Item.name == "Kitchen towels")), "bought", Settings())
        return search(group, settings, today)

    monkeypatch.setattr(shop, "search_group", buying_meanwhile)
    shop.check(4.0)  # also clearly cheaper than what was set aside
    with shop.factory() as s:
        found = s.scalars(select(Deal)).all()
        assert [d.status for d in found] == after and all(d.ended_at for d in found)


def test_buying_what_you_had_set_aside_is_not_that_deal(shop, monkeypatch):
    monkeypatch.setattr("dealwatch.items.utcnow", lambda: shop.at)
    shop.check(5.0)
    shop.dismiss(monkeypatch)
    with shop.factory() as s:
        item = s.scalar(select(Item).where(Item.name == "Kitchen towels"))
        apply_action(s, item, "already_bought", Settings())
        [(deal, _)] = past_deals(s, shop.at.date())
        assert deal.status == "dismissed" and deal.ended_at == shop.at, "it is over, and nothing was saved on it"
        apply_action(s, item, "undo_bought", Settings())
        assert [d.id for d, _ in live_deals(s, shop.at, "dismissed")] == [deal.id], "set aside again"
        assert item.last_bought_at is None


def test_an_item_a_check_did_not_reach_keeps_its_deal(shop):
    shop.check(5.0)

    class Broken:
        def search_group(self, group, settings, today):
            return GroupSearchResult(group.index, "x", error="too slow")

    execute_run(shop.factory, Broken(), now=shop.at + timedelta(days=7), force=True)
    assert len(shop.open()) == 1


def test_an_older_database_gets_its_deals_from_its_history_once(tmp_path):
    engine = make_engine(tmp_path / "old.db")
    init_db(engine)
    factory = make_session_factory(engine)
    with factory() as s:
        item = Item(name="Tuna", unit="piece", category="groceries", last_bought_at=NOW + timedelta(days=37))
        s.add(item)
        # normal, normal, normal, "44% off" but dearer than normal, normal, a real deal
        prices = [(3.19, None), (3.19, None), (3.19, None), (5.99, 10.78), (3.19, None), (2.13, None)]
        for week, (price, was) in enumerate(prices):
            at = NOW + timedelta(days=7 * week)
            run = Run(started_at=at, status="success", items_planned=1)
            s.add_all([run, Run(started_at=at + timedelta(days=1), status="success")])  # and a day with nothing due
            s.flush()
            s.add(RunItem(run_id=run.id, item_id=1, status="found"))
            s.add(
                Observation(
                    run_id=run.id, item_id=1, retailer_domain="ah.nl", title="t", url="u", price=price, list_price=was,
                    unit_price=price, unit="piece", confidence=0.6, observed_at=at, is_deal=was is not None,
                )
            )  # fmt: skip
            same = dict.fromkeys(("min_price", "avg_price", "median_price", "max_price", "best_price"), price)
            s.add(
                PricePoint(
                    item_id=1, run_id=run.id, observed_at=at, min_unit_price=price, best_domain="ah.nl", best_url="u",
                    **same,
                )
            )  # fmt: skip
        first = s.scalars(select(Run).order_by(Run.started_at)).first()  # with a price Claude was not sure of
        s.add(
            Observation(
                run_id=first.id, item_id=1, retailer_domain="bol.com", title="t", url="u", price=0.17, unit_price=0.17,
                unit="piece", confidence=0.3, observed_at=first.started_at,
            )
        )  # fmt: skip
        s.scalars(select(PricePoint).where(PricePoint.run_id == first.id)).one().min_unit_price = 0.17
        s.commit()
    with engine.begin() as conn:  # as it was before deals had a table
        conn.execute(text("DROP TABLE deals"))
        conn.execute(text("CREATE TABLE reports (id INTEGER PRIMARY KEY, run_id INTEGER REFERENCES runs(id))"))
        conn.execute(text("ALTER TABLE observations ADD COLUMN score FLOAT NOT NULL DEFAULT 0"))
        conn.execute(text("PRAGMA user_version = 0"))

    for _ in range(2):  # every start, but the step runs once
        init_db(engine)
        with factory() as s:
            [deal] = s.scalars(select(Deal))
            assert deal.price == 2.13 and deal.status == "bought" and deal.first_seen_at.date() == date(2026, 10, 19)
            assert min(p.min_unit_price for p in s.scalars(select(PricePoint))) == 2.13, "without the misread 0.17"
            assert len(s.scalars(select(Run)).all()) == 6, "checks with nothing to do are gone"
    with engine.connect() as conn:
        tables = set(conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).scalars())
        columns = {row[1] for row in conn.execute(text("PRAGMA table_info(observations)"))}
    assert "reports" not in tables and "score" not in columns
