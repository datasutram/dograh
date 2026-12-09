"""Pick the caller ID for a campaign call.

With the feature flag off, or rotation not enabled on the campaign, this
defers to the stock selector (``rate_limiter.select_from_number``) unchanged.
Any error inside the rotation path also falls back to the stock selector:
rotation must never be the reason a call is not placed.

Rotation rules, in order:
1. Start from the configuration's active pool (optionally a chosen subset).
2. Sticky: reuse the customer's last caller ID if it is still allowed.
3. Retry: skip the caller ID the customer saw last time (if another exists).
4. Pick by round-robin or smooth weighted round-robin.
5. Admit the pick only if its minimum gap has passed and its daily cap
   is not reached; otherwise drop it and pick again.
6. If nothing is admitted, fall back to the stock selector and log a warning.
"""

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import redis.asyncio as aioredis
from loguru import logger

from api.constants import REDIS_URL
from api.db import db_client
from api.services.call_concurrency.rate_limiter import rate_limiter
from api.services.caller_id.config import (
    DAILY_COUNT_TTL_SECONDS,
    LAST_NUMBER_TTL_SECONDS,
    REDIS_PREFIX,
    ROUND_ROBIN_TTL_SECONDS,
    CampaignRotationSettings,
    NumberRotationSettings,
    campaign_settings,
    cap_timezone,
    feature_enabled,
    number_settings,
)

POOL_CACHE_TTL_SECONDS = 30.0


@dataclass(frozen=True)
class PoolNumber:
    id: int
    address: str
    settings: NumberRotationSettings


def smooth_weighted_sequence(weights: dict[str, int]) -> list[str]:
    """One cycle of smooth weighted round-robin (the nginx algorithm).

    Deterministic for a given input, and spreads heavier numbers out instead
    of bunching them: weights {a: 2, b: 1} -> [a, b, a].
    """
    items = sorted(weights.items())
    total = sum(weight for _, weight in items)
    current = {address: 0 for address, _ in items}
    sequence = []
    for _ in range(total):
        for address, weight in items:
            current[address] += weight
        chosen = max(items, key=lambda item: current[item[0]])[0]
        current[chosen] -= total
        sequence.append(chosen)
    return sequence


def daily_count_key(organization_id: int, address: str, now: datetime | None = None):
    day = (now or datetime.now(cap_timezone())).strftime("%Y%m%d")
    return f"{REDIS_PREFIX}:cap:{organization_id}:{address}:{day}"


class CallerIdRotation:
    def __init__(self) -> None:
        self._redis: Optional[aioredis.Redis] = None
        self._pool_cache: dict[int, tuple[float, dict[str, PoolNumber]]] = {}

    async def _get_redis(self) -> aioredis.Redis:
        if self._redis is None:
            self._redis = await aioredis.from_url(REDIS_URL, decode_responses=True)
        return self._redis

    # ------------------------------------------------------------------ pool

    def invalidate_pool(self, telephony_configuration_id: int) -> None:
        """Drop this worker's cached pool after a number's settings change.

        Other workers pick the change up when their cache entry expires.
        """
        self._pool_cache.pop(telephony_configuration_id, None)

    async def _pool_numbers(
        self, telephony_configuration_id: int
    ) -> dict[str, PoolNumber]:
        cached = self._pool_cache.get(telephony_configuration_id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        rows = await db_client.list_phone_numbers_for_config(telephony_configuration_id)
        pool = {
            row.address_normalized: PoolNumber(
                id=row.id,
                address=row.address_normalized,
                settings=number_settings(row.extra_metadata),
            )
            for row in rows
            if row.is_active
        }
        self._pool_cache[telephony_configuration_id] = (
            time.monotonic() + POOL_CACHE_TTL_SECONDS,
            pool,
        )
        return pool

    # ------------------------------------------------------------ selection

    def applies_to(self, campaign: Any) -> bool:
        """True when this campaign's caller ID should come from rotation.

        The dispatcher hook keeps upstream's own call in its else-branch, so
        with this False the dispatcher runs exactly the upstream code.
        """
        return feature_enabled() and campaign_settings(campaign).enabled

    async def select_for_campaign(
        self,
        campaign: Any,
        queued_run: Any,
        from_numbers: list[str],
    ) -> Optional[str]:
        """Caller ID for one campaign call (drop-in for the stock selector)."""
        settings = campaign_settings(campaign)
        if not feature_enabled() or not settings.enabled or not from_numbers:
            return await self._stock(campaign, from_numbers)
        try:
            picked = await self._rotate(campaign, queued_run, from_numbers, settings)
        except Exception as exc:
            logger.warning(
                f"campaign_id: {campaign.id} - caller-ID rotation failed, "
                f"using stock selection: {exc}"
            )
            return await self._stock(campaign, from_numbers)
        if picked is None:
            logger.warning(
                f"campaign_id: {campaign.id} - every caller ID is capped or "
                "in its minimum gap; using stock selection"
            )
            return await self._stock(campaign, from_numbers)
        return picked

    async def _stock(self, campaign: Any, from_numbers: list[str]) -> Optional[str]:
        return await rate_limiter.select_from_number(
            campaign.organization_id,
            campaign.telephony_configuration_id,
            from_numbers,
        )

    async def _rotate(
        self,
        campaign: Any,
        queued_run: Any,
        from_numbers: list[str],
        settings: CampaignRotationSettings,
    ) -> Optional[str]:
        org_id = campaign.organization_id
        config_id = campaign.telephony_configuration_id
        to_number = (queued_run.context_variables or {}).get("phone_number")

        pool = await self._pool_numbers(config_id)
        # The provider's list is the live active pool; a number missing from
        # our cached rows (added in the last few seconds) still rotates with
        # default settings rather than being skipped.
        candidates: dict[str, NumberRotationSettings] = {
            address: (
                pool[address].settings if address in pool else NumberRotationSettings()
            )
            for address in sorted(set(from_numbers))
        }
        if settings.number_ids:
            chosen_ids = set(settings.number_ids)
            subset = {
                address: number
                for address, number in candidates.items()
                if address in pool and pool[address].id in chosen_ids
            }
            if subset:
                candidates = subset
            else:
                logger.warning(
                    f"campaign_id: {campaign.id} - none of the chosen caller IDs "
                    "are active; rotating over the whole pool"
                )

        redis = await self._get_redis()
        last_key = f"{REDIS_PREFIX}:last:{org_id}:{config_id}:{to_number}"
        is_retry = bool(
            (queued_run.context_variables or {}).get("is_retry")
            or getattr(queued_run, "retry_count", 0)
        )
        wants_last = to_number and (
            settings.sticky_per_customer
            or (settings.avoid_previous_on_retry and is_retry)
        )
        last = await redis.get(last_key) if wants_last else None

        excluded: set[str] = set()
        if settings.sticky_per_customer and last in candidates:
            if await self._admit(redis, org_id, last, candidates[last]):
                await redis.set(last_key, last, ex=LAST_NUMBER_TTL_SECONDS)
                return last
            excluded.add(last)

        rr_key = f"{REDIS_PREFIX}:rr:{org_id}:{config_id}"
        weighted = settings.strategy == "weighted_round_robin"
        for _ in range(len(candidates)):
            eligible = [a for a in candidates if a not in excluded]
            if (
                settings.avoid_previous_on_retry
                and is_retry
                and last in eligible
                and len(eligible) > 1
            ):
                eligible.remove(last)
            if not eligible:
                break
            sequence = smooth_weighted_sequence(
                {a: (candidates[a].weight if weighted else 1) for a in eligible}
            )
            counter = await redis.incr(rr_key)
            await redis.expire(rr_key, ROUND_ROBIN_TTL_SECONDS)
            picked = sequence[(int(counter) - 1) % len(sequence)]
            if await self._admit(redis, org_id, picked, candidates[picked]):
                if to_number:
                    await redis.set(last_key, picked, ex=LAST_NUMBER_TTL_SECONDS)
                return picked
            excluded.add(picked)
        return None

    async def _admit(
        self,
        redis: aioredis.Redis,
        org_id: int,
        address: str,
        number: NumberRotationSettings,
    ) -> bool:
        """Claim the number's minimum gap and one unit of its daily cap.

        Both claims are atomic Redis operations, so parallel dispatchers never
        push a number past its cap or inside its gap.
        """
        gap_key = None
        if number.min_gap_seconds:
            gap_key = f"{REDIS_PREFIX}:gap:{org_id}:{address}"
            claimed = await redis.set(gap_key, "1", nx=True, ex=number.min_gap_seconds)
            if not claimed:
                return False
        count_key = daily_count_key(org_id, address)
        count = await redis.incr(count_key)
        await redis.expire(count_key, DAILY_COUNT_TTL_SECONDS)
        if number.daily_cap is not None and int(count) > number.daily_cap:
            await redis.decr(count_key)
            if gap_key:
                await redis.delete(gap_key)
            return False
        return True

    # -------------------------------------------------------------- reporting

    async def used_today(
        self, organization_id: int, addresses: list[str]
    ) -> dict[str, int]:
        """Calls placed today through rotation, per caller ID (0 when unknown)."""
        if not addresses:
            return {}
        try:
            redis = await self._get_redis()
            values = await redis.mget(
                [daily_count_key(organization_id, a) for a in addresses]
            )
        except Exception as exc:
            logger.warning(f"caller-ID daily counts unavailable: {exc}")
            return {a: 0 for a in addresses}
        return {a: int(v or 0) for a, v in zip(addresses, values)}


caller_id_rotation = CallerIdRotation()
