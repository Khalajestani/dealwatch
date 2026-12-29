"""The daily check starts at one time from Settings (02:30), on the local clock of the Settings time zone."""

import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from conftest import FakeSearchClient
from sqlalchemy import select

from dealwatch.models import Run, utcnow
from dealwatch.services.scheduler import BACKUP_JOB, CHECK_JOB, RunScheduler, check_trigger
from dealwatch.settings import Settings, save_settings, validate_setting

AMSTERDAM, UTC = ZoneInfo("Europe/Amsterdam"), ZoneInfo("UTC")


def next_check(settings: Settings, after: str) -> datetime:
    return check_trigger(settings).get_next_fire_time(None, datetime.fromisoformat(after).replace(tzinfo=AMSTERDAM))


def test_the_check_starts_at_0230_amsterdam_in_summer_and_winter_time():
    s = Settings()
    assert (s.schedule_time, s.timezone) == ("02:30", "Europe/Amsterdam")
    summer, winter = next_check(s, "2026-07-01 12:00"), next_check(s, "2026-12-01 12:00")
    assert (
        f"{summer.astimezone(AMSTERDAM):%d/%m %H:%M}" == "02/07 02:30" and f"{summer.astimezone(UTC):%H:%M}" == "00:30"
    )
    assert (
        f"{winter.astimezone(AMSTERDAM):%d/%m %H:%M}" == "02/12 02:30" and f"{winter.astimezone(UTC):%H:%M}" == "01:30"
    )
    assert f"{next_check(s, '2026-10-25 12:00').astimezone(AMSTERDAM):%d/%m %H:%M}" == "26/10 02:30", (
        "after the clocks go back"
    )
    assert f"{next_check(Settings(schedule_time='05:15'), '2026-07-01 12:00'):%H:%M}" == "05:15"


def test_the_start_time_is_hh_mm():
    assert validate_setting("schedule_time", "2:30") == "02:30"
    for wrong in ("25:00", "0 7 * * *", "02:30:00", ""):
        with pytest.raises(ValueError, match="HH:MM"):
            validate_setting("schedule_time", wrong)


def test_only_the_check_and_the_backup_are_scheduled(session_factory, env):
    scheduler = RunScheduler(session_factory, lambda: None, env)
    scheduler.start()
    try:
        assert {job.id for job in scheduler._scheduler.get_jobs()} == {CHECK_JOB, BACKUP_JOB}
        at = scheduler.next_run_time().astimezone(AMSTERDAM)
        assert (at.hour, at.minute) == (2, 30)
        with session_factory() as s:
            assert save_settings(s, {"schedule_time": "03:45"}) == []
        scheduler.reload()  # what saving the settings page does
        at = scheduler.next_run_time().astimezone(AMSTERDAM)
        assert (at.hour, at.minute) == (3, 45)
    finally:
        scheduler.shutdown()


@pytest.mark.parametrize(
    ("last_check", "caught_up"),
    [(timedelta(days=1), True), (timedelta(minutes=9), False)],
    ids=["down at the start time", "it had started"],
)
def test_a_check_missed_while_the_app_was_down_runs_when_it_is_back(session_factory, env, last_check, caught_up):
    ten_minutes_ago = datetime.now(AMSTERDAM) - timedelta(minutes=10)
    with session_factory() as s:
        assert save_settings(s, {"schedule_time": f"{ten_minutes_ago:%H:%M}"}) == []
        s.add(Run(started_at=utcnow() - last_check, status="failed", items_planned=1))
        s.commit()
    scheduler = RunScheduler(session_factory, lambda: FakeSearchClient(), env)
    scheduler.start()
    try:
        assert scheduler._scheduler.get_job(BACKUP_JOB).misfire_grace_time == 3600, "a busy Pi may start it late"
        for _ in range(50 if caught_up else 5):
            with session_factory() as s:
                done = s.scalars(select(Run).where(Run.trigger == "schedule", Run.status == "success")).all()
            if done:
                break
            time.sleep(0.1)
        assert len(done) == caught_up
        assert scheduler.next_run_time() > datetime.now(UTC), "and tomorrow as always"
    finally:
        scheduler.shutdown()
