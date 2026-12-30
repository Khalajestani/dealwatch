"""One price check: plan -> one Claude run per batch -> store offers -> settle deals -> record price points.

Only one check can be active per process (`_run_lock`); the daily schedule and Run now both go through
`execute_run`. A check with nothing due leaves no trace. Batches run one after another, so the Pi only ever runs one
Claude Code for a check. Every step records what happened on the Run row, so Past shows lookups and errors even
when something failed half-way.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..domains import domain_matches, domain_of_url
from ..formatting import local, local_time
from ..models import DEFAULT_UNIT, Item, Observation, Retailer, Run, RunItem, utcnow
from ..settings import Settings, get_settings
from . import deals
from .planner import PlannedGroup, build_plan
from .pricing import quantity_in, record_price_points, unit_price
from .search import GroupSearchResult, SearchClient

log = logging.getLogger(__name__)
_run_lock = threading.Lock()


class RunInProgress(RuntimeError):
    pass


def is_run_active() -> bool:
    return _run_lock.locked()


def execute_run(
    session_factory: sessionmaker[Session],
    search_client: SearchClient,
    *,
    trigger: str = "manual",
    force: bool = False,
    now: datetime | None = None,
) -> int | None:
    """Run the pipeline and return the Run id, None when nothing was due. Raises RunInProgress if another check is
    active."""
    if not _run_lock.acquire(blocking=False):
        raise RunInProgress("A price check is already in progress")
    try:
        return _execute(session_factory, search_client, trigger=trigger, force=force, now=now or utcnow())
    finally:
        _run_lock.release()


def _execute(session_factory, search_client, *, trigger, force, now) -> int | None:
    with session_factory() as session:
        settings = get_settings(session)
        plan = build_plan(session, settings, now=now, force=force)
        if not plan.groups:
            log.info("no price check (%s): %s", trigger, " ".join(plan.warnings))
            return None
        run = Run(
            trigger=trigger,
            status="running",
            started_at=now,
            model=settings.search_model,
            effort=settings.search_effort,
            search_mode=settings.search_mode,
            groups_planned=len(plan.groups),
            items_planned=plan.items_planned,
            plan_json=json.dumps(plan.to_dict(), ensure_ascii=False),
        )
        session.add(run)
        session.commit()
        run_id = run.id
    log.info(
        "run %s started %s (%s): %d batches, %d items",
        run_id,
        local_time(now, settings.timezone),
        trigger,
        len(plan.groups),
        plan.items_planned,
    )

    log_data: dict[str, Any] = {"lookups": {}, "errors": [], "dropped_offers": [], "warnings": list(plan.warnings)}
    try:
        stopped: str | None = None
        for group in plan.groups:
            if stopped:  # plan limit or failed sign-in: the rest waits for the next check, nothing is retried now
                result = GroupSearchResult(group_index=group.index, model=settings.search_model, error=stopped)
            else:
                try:
                    result = search_client.search_group(group, settings, local(now, settings.timezone).date())
                except Exception as exc:  # a bug in one batch must not stop the others
                    log.exception("batch %s crashed", group.index)
                    result = GroupSearchResult(group.index, settings.search_model, error=f"unexpected error: {exc!r}")
                if result.stop:
                    stopped = result.error
            with session_factory() as session:
                _persist_group(session, run_id, group, result, log_data, now)
        with session_factory() as session:
            run = session.get(Run, run_id)
            deals.assess_run(session, run, settings)
            record_price_points(session, run)
            _finalize(session, run, log_data)
            _log_end(run, settings)
    except Exception as exc:
        log.exception("run %s failed", run_id)
        with session_factory() as session:
            run = session.get(Run, run_id)
            run.status = "failed"
            run.error = repr(exc)
            run.finished_at = utcnow()
            run.log_json = json.dumps(log_data, ensure_ascii=False)
            session.commit()
            _log_end(run, settings)
        raise
    return run_id


def close_interrupted(session: Session) -> None:
    """At start: a check cut off by a restart would show as running for ever. It is not run again, so what its finished
    batches found is settled like that of any check; the items it did not reach stay due."""
    settings = get_settings(session)
    for run in session.scalars(select(Run).where(Run.status == "running").order_by(Run.id)).all():
        log.warning("run %s was interrupted by a restart", run.id)
        deals.assess_run(session, run, settings)
        record_price_points(session, run)
        run.status = "partial" if run.groups_completed else "failed"
        run.error, run.finished_at = "interrupted by a restart", utcnow()
        session.commit()


def _log_end(run: Run, settings: Settings) -> None:
    log.info(
        "run %s finished %s: %s in %.0f s",
        run.id,
        local_time(run.finished_at, settings.timezone),
        run.status,
        run.duration_seconds,
    )


def _domain_permitted(domain: str, group: PlannedGroup) -> bool:
    if group.allowed_domains:
        return any(domain_matches(domain, allowed) for allowed in group.allowed_domains)
    if group.blocked_domains:
        return not any(domain_matches(domain, blocked) for blocked in group.blocked_domains)
    return True


def _match_retailer(domain: str, retailers: list[Retailer]) -> Retailer | None:
    return next((r for r in retailers if domain_matches(domain, r.domain)), None)


def _persist_group(
    session: Session, run_id: int, group: PlannedGroup, result: GroupSearchResult, log_data: dict, now: datetime
) -> None:
    """Store what the batch recorded, with the log so far. Items it did not get to are errors when the batch failed
    (they stay due), and not found when it finished without them."""
    run = session.get(Run, run_id)
    run.web_lookups += len(result.lookups)
    run.tokens += result.tokens
    if result.lookups:
        log_data["lookups"][str(group.index)] = result.lookups
    if result.error:
        run.groups_failed += 1
        log_data["errors"].append({"batch": group.index, "error": result.error})
    else:
        run.groups_completed += 1

    retailers = list(session.scalars(select(Retailer)))
    by_item = {r.item_id: r for r in result.results}
    for planned in group.items:
        item = session.get(Item, planned.id)
        if item is None:
            continue
        item_result = by_item.get(planned.id)
        if item_result is None and result.error:
            session.add(
                RunItem(run_id=run_id, item_id=item.id, group_index=group.index, status="error", note=result.error)
            )
            continue
        kept = 0
        for offer in item_result.offers if item_result else []:
            domain = domain_of_url(offer.url)  # not the shop the model names
            reason = None
            if offer.price <= 0:
                reason = "no price"
            elif not _domain_permitted(domain, group):
                reason = f"domain {domain} not permitted"
            retailer = _match_retailer(domain, retailers)
            if reason is None and retailer is not None and retailer.status == "blocked":
                reason = f"retailer {domain} is blocked"
            if reason:
                log_data["dropped_offers"].append({"item": planned.display_name, "reason": reason, "url": offer.url})
                continue
            quantity = quantity_in(item.unit, offer.pack_quantity, offer.unit)
            session.add(
                Observation(
                    run_id=run_id,
                    item_id=item.id,
                    retailer_id=retailer.id if retailer else None,
                    retailer_domain=domain,
                    title=offer.title[:500],
                    url=offer.url[:2000],
                    price=offer.price,
                    currency=offer.currency,
                    list_price=offer.list_price,
                    pack_quantity=quantity,
                    unit=item.unit or DEFAULT_UNIT,
                    unit_price=unit_price(offer.price, quantity),
                    promo_type=offer.promo_type,
                    promo_text=offer.promo_text,
                    valid_until=offer.valid_until_date,
                    confidence=offer.confidence,
                    evidence=(offer.evidence or "")[:1000] or None,
                    # Only when the app saw the page being opened, whatever the model says.
                    verified=offer.seen_on == "page" and result.opened(offer.url),
                    observed_at=now,
                )
            )
            kept += 1
        note = (item_result.note if item_result else "Claude recorded nothing for this item") or None
        session.add(
            RunItem(
                run_id=run_id,
                item_id=item.id,
                group_index=group.index,
                status="found" if kept else "not_found",
                note=note,
            )
        )
        run.items_found += 1 if kept else 0
        run.items_checked += 1
        item.last_checked_at = now
    run.log_json = json.dumps(log_data, ensure_ascii=False)
    session.commit()


def _finalize(session: Session, run: Run, log_data: dict) -> None:
    run.finished_at = utcnow()
    if run.groups_planned and run.groups_completed == 0:
        run.status = "failed"
        run.error = log_data["errors"][0]["error"] if log_data["errors"] else "every batch failed"
    elif run.groups_failed:
        run.status = "partial"
    else:
        run.status = "success"
    session.commit()
