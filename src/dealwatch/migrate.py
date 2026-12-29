"""Migration steps for an existing database, each run once; SQLite's `user_version` counts those it has had.

A backup from before a step goes through it when the app starts, so older archives can still be restored."""

from __future__ import annotations

import logging

from sqlalchemy import Engine, delete, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from .models import Deal, Item, Observation, Run
from .services import deals
from .services.pricing import MIN_CONFIDENCE, record_price_points
from .settings import get_settings

log = logging.getLogger(__name__)


def _deals_from_history(engine: Engine, session_factory: sessionmaker[Session]) -> None:
    """25/12/2026: deals get their own table and the per-check report goes. The checks so far are replayed through
    the current deal rule, so the record starts with the deals there really were; checks with nothing to do go."""
    _only_sure_prices(engine, session_factory)  # what the current rule goes by
    with session_factory() as session:
        session.execute(delete(Deal))  # a replay that was cut short starts again
        settings = get_settings(session)
        for run in session.scalars(select(Run).where(Run.status != "running").order_by(Run.started_at, Run.id)).all():
            deals.assess_run(session, run, settings)
        for deal, at in session.execute(select(Deal, Item.last_bought_at).join(Item, Item.id == Deal.item_id)).all():
            if at and deal.first_seen_at <= at and (deal.ended_at is None or at <= deal.ended_at):
                deal.status, deal.decided_at, deal.ended_at = "bought", at, at
        session.execute(delete(Run).where(Run.items_planned == 0))
        session.commit()
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS reports"))
        if "score" in {c["name"] for c in inspect(conn).get_columns("observations")}:
            conn.execute(text("ALTER TABLE observations DROP COLUMN score"))


def _only_sure_prices(engine: Engine, session_factory: sessionmaker[Session]) -> None:
    """29/12/2026: offers Claude was not sure of no longer count in an item's prices. The price points of the checks that
    had such offers are made again without them; the offers themselves stay."""
    unsure = select(Observation.run_id).where(Observation.confidence < MIN_CONFIDENCE)
    with session_factory() as session:
        for run in session.scalars(select(Run).where(Run.id.in_(unsure))).all():
            record_price_points(session, run)


STEPS = [_deals_from_history, _only_sure_prices]


def migrate(engine: Engine, session_factory: sessionmaker[Session], *, is_new: bool) -> None:
    with engine.connect() as conn:
        done = conn.execute(text("PRAGMA user_version")).scalar_one()
    for version, step in enumerate(STEPS[done:], start=done + 1):
        if not is_new:
            log.info("migrating the database to version %d", version)
            step(engine, session_factory)
        with engine.begin() as conn:
            conn.execute(text(f"PRAGMA user_version = {version}"))
