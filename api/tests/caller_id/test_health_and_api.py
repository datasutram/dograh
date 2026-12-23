"""Caller-ID health cooldowns, API-call rotation and the outcome query."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.dialects import postgresql

from api.db import caller_id_client
from api.services.caller_id import health
from api.services.caller_id.config import (
    ROTATION_KEY,
    HealthSettings,
    api_call_settings,
)
from api.tests.caller_id.helpers import FakeRedis, make_campaign, make_row, make_run

HEALTH = "api.services.caller_id.health"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def counts(address, attempts, answered, voicemail=0):
    return {
        "caller_number": address,
        "attempts": attempts,
        "connected": answered + voicemail,
        "answered": answered,
        "voicemail": voicemail,
        "busy": 0,
        "no_answer": attempts - answered - voicemail,
        "failed": 0,
        "avg_duration_seconds": 30.0,
    }


async def run_refresh(redis, rows, settings=None, campaign_id=None, calls=None):
    outcome = AsyncMock(
        side_effect=lambda *_a, **kw: [
            r for r in rows if r["caller_number"] in kw["addresses"]
        ]
    )
    log = AsyncMock()
    with (
        patch(f"{HEALTH}.caller_id_outcome_counts", outcome),
        patch(f"{HEALTH}.db_client.append_campaign_log", log),
    ):
        paused = await health.refresh(
            redis,
            org_id=11,
            config_id=3,
            settings=settings
            or HealthSettings(enabled=True, min_attempts=50, min_answer_rate=0.05),
            addresses=["a", "b"],
            campaign_id=campaign_id,
            now=NOW,
        )
    if calls is not None:
        calls.extend(outcome.await_args_list)
    return paused, log


# ------------------------------------------------------------------ health


async def test_refresh_pauses_low_answer_rate_numbers():
    redis = FakeRedis()
    paused, log = await run_refresh(
        redis,
        [counts("a", 100, 2), counts("b", 100, 40)],
        campaign_id=7,
    )
    assert paused == ["a"]
    details = json.loads(redis.data["ds:cid:cool:11:3:a"])
    assert details["answer_rate"] == 0.02 and details["attempts"] == 100
    assert "ds:cid:cool:11:3:b" not in redis.data
    log.assert_awaited_once()
    assert log.await_args.args[:3] == (7, "warning", "caller_id_paused")


async def test_refresh_needs_min_attempts_and_counts_voicemail_as_unanswered():
    redis = FakeRedis()
    # 'a' has too few calls; 'b' connected mostly to voicemail.
    paused, _ = await run_refresh(
        redis, [counts("a", 10, 0), counts("b", 60, 1, voicemail=50)]
    )
    assert paused == ["b"]


async def test_number_back_from_pause_is_judged_on_new_calls_only():
    redis = FakeRedis()
    since = NOW - timedelta(hours=1)
    redis.data["ds:cid:probation:11:3:a"] = str(since.timestamp())
    calls = []
    await run_refresh(redis, [counts("a", 100, 1)], calls=calls)
    windows = {tuple(c.kwargs["addresses"]): c.kwargs["since"] for c in calls}
    assert windows[("b",)] == NOW - timedelta(hours=24)
    assert windows[("a",)] == since


async def test_already_paused_number_is_not_recounted():
    redis = FakeRedis()
    redis.data["ds:cid:cool:11:3:a"] = json.dumps({"until": "later"})
    calls = []
    paused, _ = await run_refresh(redis, [counts("a", 100, 0)], calls=calls)
    assert paused == []
    assert all("a" not in c.kwargs["addresses"] for c in calls)


async def test_resume_clears_pause_and_starts_probation():
    redis = FakeRedis()
    redis.data["ds:cid:cool:11:3:a"] = "{}"
    await health.resume(redis, 11, 3, "a")
    assert "ds:cid:cool:11:3:a" not in redis.data
    assert float(redis.data["ds:cid:probation:11:3:a"]) > 0


async def test_schedule_refresh_runs_once_per_window():
    redis = FakeRedis()
    health._last_scheduled.clear()
    with patch(f"{HEALTH}.refresh", AsyncMock()) as refresh:
        for _ in range(3):
            health.schedule_refresh(
                redis,
                org_id=11,
                config_id=3,
                scope="campaign:7",
                settings=HealthSettings(enabled=True),
                addresses=["a"],
            )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert refresh.await_count == 1


async def test_selector_skips_paused_numbers(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b")]
    rotation._redis.data["ds:cid:cool:11:3:a"] = "{}"
    campaign = make_campaign(health={"enabled": True})
    with patch(f"{HEALTH}.schedule_refresh"):
        picks = {
            await rotation.select_for_campaign(
                campaign, make_run(to=str(i)), ["a", "b"]
            )
            for i in range(4)
        }
    assert picks == {"b"}


async def test_selector_dials_when_every_number_is_paused(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b")]
    rotation._redis.data["ds:cid:cool:11:3:a"] = "{}"
    rotation._redis.data["ds:cid:cool:11:3:b"] = "{}"
    campaign = make_campaign(health={"enabled": True})
    with patch(f"{HEALTH}.schedule_refresh"):
        picks = {
            await rotation.select_for_campaign(
                campaign, make_run(to=str(i)), ["a", "b"]
            )
            for i in range(4)
        }
    assert picks == {"a", "b"}


async def test_selector_ignores_pauses_when_health_off(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b")]
    rotation._redis.data["ds:cid:cool:11:3:a"] = "{}"
    picks = {
        await rotation.select_for_campaign(
            make_campaign(), make_run(to=str(i)), ["a", "b"]
        )
        for i in range(4)
    }
    assert picks == {"a", "b"}


# --------------------------------------------------------------- API calls


def api_value(**settings):
    return {"api_calls": {"3": {"enabled": True, **settings}}}


async def test_api_rotation_off_keeps_upstream_choice(rotation, monkeypatch):
    rotation.rows += [make_row(1, "a"), make_row(2, "b")]
    assert await rotation.select_for_api_call(11, 3, ["a", "b"], "+91x") is None
    rotation.org_value = {"api_calls": {"3": {"enabled": False}}}
    assert await rotation.select_for_api_call(11, 3, ["a", "b"], "+91x") is None
    rotation.org_value = api_value()
    rotation.invalidate_org_settings(11)
    assert await rotation.select_for_api_call(11, None, ["a", "b"], "+91x") is None
    assert await rotation.select_for_api_call(11, 3, [], "+91x") is None
    monkeypatch.setenv("CALLER_ID_ROTATION_ENABLED", "false")
    assert await rotation.select_for_api_call(11, 3, ["a", "b"], "+91x") is None


async def test_api_rotation_round_robins(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b")]
    rotation.org_value = api_value(avoid_previous_on_retry=False)
    picks = [
        await rotation.select_for_api_call(11, 3, ["a", "b"], f"+91{i}")
        for i in range(4)
    ]
    assert picks == ["a", "b", "a", "b"]


async def test_api_repeat_call_gets_a_different_number(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b"), make_row(3, "c")]
    rotation.org_value = api_value()
    previous = await rotation.select_for_api_call(11, 3, ["a", "b", "c"], "+91x")
    for counter in range(6):
        rotation._redis.data["ds:cid:rr:11:3"] = str(counter)
        current = await rotation.select_for_api_call(11, 3, ["a", "b", "c"], "+91x")
        assert current != previous
        previous = current


async def test_api_settings_are_cached_until_invalidated(rotation):
    rotation.rows += [make_row(1, "a")]
    rotation.org_value = api_value()
    assert await rotation.select_for_api_call(11, 3, ["a"], "+91x") == "a"
    rotation.org_value = None
    assert await rotation.select_for_api_call(11, 3, ["a"], "+91x") == "a"
    rotation.invalidate_org_settings(11)
    assert await rotation.select_for_api_call(11, 3, ["a"], "+91x") is None


def test_api_call_settings_parsing():
    assert api_call_settings(None, 3).enabled is False
    assert api_call_settings({"api_calls": "junk"}, 3).enabled is False
    assert api_call_settings(api_value(), 3).enabled is True
    assert api_call_settings(api_value(), 4).enabled is False
    assert api_call_settings({ROTATION_KEY: 1}, 3).enabled is False


# ------------------------------------------------------------ outcome query


class FakeSession:
    def __init__(self, store):
        self.store = store

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def scalar(self, stmt):
        self.store["first"] = stmt
        return 41

    async def execute(self, stmt):
        self.store["main"] = stmt
        return SimpleNamespace(
            mappings=lambda: [
                {
                    "caller_number": "a",
                    "attempts": 10,
                    "connected": 6,
                    "voicemail": 2,
                    "busy": 1,
                    "no_answer": 3,
                    "failed": None,
                    "avg_duration_seconds": 12.5,
                }
            ]
        )


async def test_outcome_query_shape_and_postgres_sql():
    store = {}
    db = SimpleNamespace(async_session=lambda: FakeSession(store))
    rows = await caller_id_client.caller_id_outcome_counts(
        db,
        organization_id=11,
        telephony_configuration_id=3,
        since=NOW,
        addresses=["a"],
    )
    assert rows == [
        {
            "caller_number": "a",
            "attempts": 10,
            "connected": 6,
            "voicemail": 2,
            "busy": 1,
            "no_answer": 3,
            "failed": 0,
            "answered": 4,
            "avg_duration_seconds": 12.5,
        }
    ]
    sql = str(
        store["main"].compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "workflow_runs.id >= 42" in sql
    assert "initial_context ->> 'caller_number'" in sql
    assert "initial_context ->> 'telephony_configuration_id'" in sql
    assert "workflows.organization_id = 11" in sql
    assert "GROUP BY" in sql
    first = str(store["first"].compile(dialect=postgresql.dialect()))
    assert "ORDER BY workflow_runs.id DESC" in first and "LIMIT" in first


async def test_redis_lock_limits_refresh_across_workers():
    redis = FakeRedis()
    with patch(f"{HEALTH}.refresh", AsyncMock()) as refresh:
        for _ in range(2):
            # A fresh worker has no in-process throttle entry.
            health._last_scheduled.clear()
            health.schedule_refresh(
                redis,
                org_id=11,
                config_id=4,
                scope="api",
                settings=HealthSettings(enabled=True),
                addresses=["a"],
            )
            await asyncio.sleep(0)
            await asyncio.sleep(0)
    assert refresh.await_count == 1


async def test_refresh_with_every_number_on_probation_skips_window_query():
    redis = FakeRedis()
    since = (NOW - timedelta(hours=1)).timestamp()
    redis.data["ds:cid:probation:11:3:a"] = str(since)
    redis.data["ds:cid:probation:11:3:b"] = str(since)
    calls = []
    await run_refresh(redis, [], calls=calls)
    assert sorted(tuple(c.kwargs["addresses"]) for c in calls) == [("a",), ("b",)]
