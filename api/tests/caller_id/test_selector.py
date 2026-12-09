"""Caller-ID rotation selector (datasutram fork feature)."""

import asyncio
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from api.services.caller_id.config import (
    ROTATION_KEY,
    CampaignRotationSettings,
    campaign_settings,
)
from api.services.caller_id.selector import CallerIdRotation, smooth_weighted_sequence

MODULE = "api.services.caller_id.selector"


class FakeRedis:
    """Just the commands the selector uses; TTLs are accepted and ignored."""

    def __init__(self):
        self.data: dict[str, str] = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = str(value)
        return True

    async def incr(self, key):
        self.data[key] = str(int(self.data.get(key, 0)) + 1)
        return int(self.data[key])

    async def decr(self, key):
        self.data[key] = str(int(self.data.get(key, 0)) - 1)
        return int(self.data[key])

    async def expire(self, key, seconds):
        return True

    async def delete(self, *keys):
        for key in keys:
            self.data.pop(key, None)

    async def mget(self, keys):
        return [self.data.get(key) for key in keys]


def make_row(row_id, address, *, active=True, **rotation):
    return SimpleNamespace(
        id=row_id,
        address=address,
        address_normalized=address,
        label=None,
        is_active=active,
        extra_metadata={ROTATION_KEY: rotation} if rotation else {},
    )


def make_campaign(**settings):
    meta = {ROTATION_KEY: {"enabled": True, **settings}} if settings is not None else {}
    return SimpleNamespace(
        id=7,
        organization_id=11,
        telephony_configuration_id=3,
        orchestrator_metadata=meta,
    )


def make_run(to="+911111111111", retry=0):
    ctx = {"phone_number": to}
    if retry:
        ctx.update({"is_retry": True, "retry_attempt": retry})
    return SimpleNamespace(context_variables=ctx, retry_count=retry)


@pytest.fixture
def rotation(monkeypatch):
    monkeypatch.setenv("CALLER_ID_ROTATION_ENABLED", "true")
    rot = CallerIdRotation()
    rot._redis = FakeRedis()
    rows: list = []
    stock = AsyncMock(return_value="stock-pick")
    with (
        patch(
            f"{MODULE}.db_client.list_phone_numbers_for_config",
            AsyncMock(side_effect=lambda _id: rows),
        ),
        patch(f"{MODULE}.rate_limiter.select_from_number", stock),
    ):
        rot.rows = rows
        rot.stock = stock
        yield rot


async def pick(rot, campaign, run, numbers):
    return await rot.select_for_campaign(campaign, run, numbers)


def test_smooth_weighted_sequence_spreads_heavier_numbers():
    assert smooth_weighted_sequence({"a": 2, "b": 1}) == ["a", "b", "a"]
    assert smooth_weighted_sequence({"b": 1, "a": 1}) == ["a", "b"]
    assert Counter(smooth_weighted_sequence({"a": 3, "b": 1, "c": 2})) == {
        "a": 3,
        "b": 1,
        "c": 2,
    }


async def test_flag_off_uses_stock_selector(rotation, monkeypatch):
    monkeypatch.setenv("CALLER_ID_ROTATION_ENABLED", "false")
    assert await pick(rotation, make_campaign(), make_run(), ["a", "b"]) == "stock-pick"
    rotation.stock.assert_awaited_once_with(11, 3, ["a", "b"])


async def test_applies_to_needs_flag_and_campaign_toggle(rotation, monkeypatch):
    assert rotation.applies_to(make_campaign()) is True
    off = make_campaign()
    off.orchestrator_metadata = {ROTATION_KEY: {"enabled": False}}
    assert rotation.applies_to(off) is False
    off.orchestrator_metadata = {}
    assert rotation.applies_to(off) is False
    monkeypatch.setenv("CALLER_ID_ROTATION_ENABLED", "false")
    assert rotation.applies_to(make_campaign()) is False


async def test_campaign_toggle_off_uses_stock_selector(rotation):
    campaign = make_campaign()
    campaign.orchestrator_metadata = {}
    assert await pick(rotation, campaign, make_run(), ["a", "b"]) == "stock-pick"
    campaign.orchestrator_metadata = {ROTATION_KEY: {"enabled": False}}
    assert await pick(rotation, campaign, make_run(), ["a", "b"]) == "stock-pick"


async def test_round_robin_cycles_sorted_pool(rotation):
    rotation.rows += [make_row(1, "b"), make_row(2, "a")]
    picks = [
        await pick(rotation, make_campaign(), make_run(to=str(i)), ["b", "a"])
        for i in range(4)
    ]
    assert picks == ["a", "b", "a", "b"]


async def test_weighted_round_robin_honours_weights(rotation):
    rotation.rows += [make_row(1, "a", weight=3), make_row(2, "b", weight=1)]
    campaign = make_campaign(strategy="weighted_round_robin")
    picks = await asyncio.gather(
        *[pick(rotation, campaign, make_run(to=str(i)), ["a", "b"]) for i in range(400)]
    )
    assert Counter(picks) == {"a": 300, "b": 100}


async def test_retry_avoids_previous_number(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b"), make_row(3, "c")]
    campaign = make_campaign(avoid_previous_on_retry=True)
    previous = await pick(rotation, campaign, make_run(), ["a", "b", "c"])
    # Whatever position the shared round-robin counter is at, a retry for the
    # same customer never gets the number they saw on the previous attempt.
    for counter in range(9):
        rotation._redis.data["ds:cid:rr:11:3"] = str(counter)
        retry = await pick(rotation, campaign, make_run(retry=1), ["a", "b", "c"])
        assert retry != previous
        previous = retry


async def test_retry_with_single_number_still_dials(rotation):
    rotation.rows += [make_row(1, "a")]
    campaign = make_campaign(avoid_previous_on_retry=True)
    assert await pick(rotation, campaign, make_run(), ["a"]) == "a"
    assert await pick(rotation, campaign, make_run(retry=1), ["a"]) == "a"


async def test_sticky_reuses_customer_number(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b"), make_row(3, "c")]
    campaign = make_campaign(sticky_per_customer=True, avoid_previous_on_retry=False)
    first = await pick(rotation, campaign, make_run(to="+91x"), ["a", "b", "c"])
    for attempt in range(1, 4):
        assert (
            await pick(
                rotation, campaign, make_run(to="+91x", retry=attempt), ["a", "b", "c"]
            )
            == first
        )
    # A different customer still rotates.
    assert await pick(rotation, campaign, make_run(to="+91y"), ["a", "b", "c"]) != first


async def test_sticky_number_deactivated_gets_new_pick(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b")]
    campaign = make_campaign(sticky_per_customer=True, avoid_previous_on_retry=False)
    first = await pick(rotation, campaign, make_run(to="+91x"), ["a", "b"])
    other = "b" if first == "a" else "a"
    assert (
        await pick(rotation, campaign, make_run(to="+91x", retry=1), [other]) == other
    )


async def test_daily_cap_is_exact_under_parallel_dispatch(rotation):
    rotation.rows += [make_row(1, "a", daily_cap=5), make_row(2, "b")]
    picks = await asyncio.gather(
        *[
            pick(rotation, make_campaign(), make_run(to=str(i)), ["a", "b"])
            for i in range(40)
        ]
    )
    assert Counter(picks)["a"] == 5
    assert Counter(picks)["b"] == 35


async def test_all_capped_falls_back_to_stock(rotation):
    rotation.rows += [make_row(1, "a", daily_cap=1), make_row(2, "b", daily_cap=1)]
    campaign = make_campaign()
    picks = [
        await pick(rotation, campaign, make_run(to=str(i)), ["a", "b"])
        for i in range(3)
    ]
    assert sorted(picks[:2]) == ["a", "b"]
    assert picks[2] == "stock-pick"


async def test_min_gap_skips_recent_number(rotation):
    rotation.rows += [make_row(1, "a", min_gap_seconds=60), make_row(2, "b")]
    picks = [
        await pick(rotation, make_campaign(), make_run(to=str(i)), ["a", "b"])
        for i in range(4)
    ]
    assert picks.count("a") == 1


async def test_number_subset(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b"), make_row(3, "c")]
    campaign = make_campaign(number_ids=[2, 3])
    picks = {
        await pick(rotation, campaign, make_run(to=str(i)), ["a", "b", "c"])
        for i in range(6)
    }
    assert picks == {"b", "c"}


async def test_subset_all_inactive_uses_whole_pool(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b", active=False)]
    campaign = make_campaign(number_ids=[2])
    assert await pick(rotation, campaign, make_run(), ["a"]) == "a"


async def test_redis_failure_falls_back_to_stock(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b")]
    rotation._redis.incr = AsyncMock(side_effect=ConnectionError("offline"))
    assert await pick(rotation, make_campaign(), make_run(), ["a", "b"]) == "stock-pick"


async def test_empty_pool_uses_stock(rotation):
    rotation.stock.return_value = None
    assert await pick(rotation, make_campaign(), make_run(), []) is None


async def test_used_today_counts_rotation_picks(rotation):
    rotation.rows += [make_row(1, "a"), make_row(2, "b")]
    for i in range(3):
        await pick(rotation, make_campaign(), make_run(to=str(i)), ["a", "b"])
    assert await rotation.used_today(11, ["a", "b", "c"]) == {"a": 2, "b": 1, "c": 0}


def test_settings_validation():
    with pytest.raises(ValueError):
        CampaignRotationSettings(sticky_per_customer=True, avoid_previous_on_retry=True)
    assert CampaignRotationSettings(number_ids=[3, 1, 3]).number_ids == [1, 3]
    assert CampaignRotationSettings(number_ids=[]).number_ids is None
    bad = SimpleNamespace(
        orchestrator_metadata={ROTATION_KEY: {"strategy": "nope", "enabled": True}}
    )
    assert campaign_settings(bad).enabled is False
