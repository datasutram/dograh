"""Pick the caller ID for a campaign call or an API-triggered call.

With the feature flag off, or rotation not enabled for the campaign / the
configuration's API calls, callers keep using upstream's own selection
unchanged. Any error inside the rotation path also falls back to it: rotation
must never be the reason a call is not placed.

Rotation rules, in order:
1. Start from the configuration's active pool (optionally a chosen subset).
2. Health: drop numbers in cooldown (unless that would drop them all).
3. Sticky: reuse the customer's last caller ID if it is still allowed.
4. Repeat call: skip the caller ID the customer saw last time (if another exists).
5. Pick by round-robin or smooth weighted round-robin.
6. Admit the pick only if its minimum gap has passed and its daily cap
   is not reached; otherwise drop it and pick again.
7. If nothing is admitted, fall back to upstream selection and log a warning.
"""

import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import redis.asyncio as aioredis
from loguru import logger

from api.constants import REDIS_URL
from api.db import db_client
from api.services.call_concurrency.rate_limiter import rate_limiter
from api.services.caller_id import health
from api.services.caller_id.config import (
    DAILY_COUNT_TTL_SECONDS,
    LAST_NUMBER_TTL_SECONDS,
    REDIS_PREFIX,
    ROTATION_KEY,
    ROUND_ROBIN_TTL_SECONDS,
    NumberRotationSettings,
    RotationSettings,
    api_call_settings,
    campaign_settings,
    cap_timezone,
    feature_enabled,
    number_settings,
)

POOL_CACHE_TTL_SECONDS = 30.0
SETTINGS_CACHE_TTL_SECONDS = 30.0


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


@dataclass
class RotationRequest:
    org_id: int
    config_id: int
    to_number: str | None
    repeat_call: bool
    settings: RotationSettings
    from_numbers: list[str]
    scope: str  # "campaign:<id>" or "api"
    campaign_id: int | None = None

    @property
    def label(self) -> str:
        return f"{self.scope} (org {self.org_id}, config {self.config_id})"


class CallerIdRotation:
    def __init__(self) -> None:
        self._redis: aioredis.Redis | None = None
        self._pool_cache: dict[int, tuple[float, dict[str, PoolNumber]]] = {}
        self._org_settings_cache: dict[int, tuple[float, Any]] = {}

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

    def invalidate_org_settings(self, organization_id: int) -> None:
        self._org_settings_cache.pop(organization_id, None)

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

    async def _org_rotation_value(self, organization_id: int) -> Any:
        cached = self._org_settings_cache.get(organization_id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        value = await db_client.get_configuration_value(
            organization_id, ROTATION_KEY, None
        )
        self._org_settings_cache[organization_id] = (
            time.monotonic() + SETTINGS_CACHE_TTL_SECONDS,
            value,
        )
        return value

    async def api_settings(
        self, organization_id: int, telephony_configuration_id: int
    ) -> RotationSettings:
        value = await self._org_rotation_value(organization_id)
        return api_call_settings(value, telephony_configuration_id)

    # ------------------------------------------------------------- campaigns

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
    ) -> str | None:
        """Caller ID for one campaign call (drop-in for the stock selector)."""
        settings = campaign_settings(campaign)
        if not feature_enabled() or not settings.enabled or not from_numbers:
            return await self._stock(campaign, from_numbers)
        context = queued_run.context_variables or {}
        request = RotationRequest(
            org_id=campaign.organization_id,
            config_id=campaign.telephony_configuration_id,
            to_number=context.get("phone_number"),
            repeat_call=bool(
                context.get("is_retry") or getattr(queued_run, "retry_count", 0)
            ),
            settings=settings,
            from_numbers=from_numbers,
            scope=f"campaign:{campaign.id}",
            campaign_id=campaign.id,
        )
        picked = await self._rotate_safely(request)
        if picked is None:
            return await self._stock(campaign, from_numbers)
        return picked

    async def _stock(self, campaign: Any, from_numbers: list[str]) -> str | None:
        return await rate_limiter.select_from_number(
            campaign.organization_id,
            campaign.telephony_configuration_id,
            from_numbers,
        )

    # ------------------------------------------------------------- API calls

    async def select_for_api_call(
        self,
        organization_id: int,
        telephony_configuration_id: int | None,
        from_numbers: list[str],
        to_number: str | None,
    ) -> str | None:
        """Caller ID for an API-triggered call, or None to keep upstream's choice.

        Upstream picks the default caller ID, else a random pool number. When
        rotation is on for the configuration's API calls it overrides that.
        """
        if not feature_enabled() or not telephony_configuration_id or not from_numbers:
            return None
        try:
            settings = await self.api_settings(
                organization_id, telephony_configuration_id
            )
        except Exception as exc:
            logger.warning(f"caller-ID API rotation settings unavailable: {exc}")
            return None
        if not settings.enabled:
            return None
        return await self._rotate_safely(
            RotationRequest(
                org_id=organization_id,
                config_id=telephony_configuration_id,
                to_number=to_number,
                # Any repeat call to the same customer counts as a retry.
                repeat_call=True,
                settings=settings,
                from_numbers=from_numbers,
                scope="api",
            )
        )

    # -------------------------------------------------------------- rotation

    async def _rotate_safely(self, request: RotationRequest) -> str | None:
        try:
            picked = await self._rotate(request)
        except Exception as exc:
            logger.warning(
                f"{request.label} - caller-ID rotation failed, "
                f"using upstream selection: {exc}"
            )
            return None
        if picked is None:
            logger.warning(
                f"{request.label} - every caller ID is capped or in its "
                "minimum gap; using upstream selection"
            )
        return picked

    async def _rotate(self, request: RotationRequest) -> str | None:
        org_id, config_id = request.org_id, request.config_id
        settings = request.settings
        pool = await self._pool_numbers(config_id)
        # The provider's list is the live active pool; a number missing from
        # our cached rows (added in the last few seconds) still rotates with
        # default settings rather than being skipped.
        candidates: dict[str, NumberRotationSettings] = {
            address: (
                pool[address].settings if address in pool else NumberRotationSettings()
            )
            for address in sorted(set(request.from_numbers))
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
                    f"{request.label} - none of the chosen caller IDs are "
                    "active; rotating over the whole pool"
                )

        redis = await self._get_redis()

        if settings.health.enabled:
            health.schedule_refresh(
                redis,
                org_id=org_id,
                config_id=config_id,
                scope=request.scope,
                settings=settings.health,
                addresses=list(candidates),
                campaign_id=request.campaign_id,
            )
            cooling = await health.cooling_numbers(
                redis, org_id, config_id, list(candidates)
            )
            if cooling and len(cooling) < len(candidates):
                candidates = {a: n for a, n in candidates.items() if a not in cooling}
            elif cooling:
                logger.warning(
                    f"{request.label} - every caller ID is paused for low answer "
                    "rate; dialing anyway"
                )

        to_number = request.to_number
        last_key = f"{REDIS_PREFIX}:last:{org_id}:{config_id}:{to_number}"
        avoid_previous = settings.avoid_previous_on_retry and request.repeat_call
        wants_last = to_number and (settings.sticky_per_customer or avoid_previous)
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
            if avoid_previous and last in eligible and len(eligible) > 1:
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

    async def cooling(
        self, organization_id: int, config_id: int, addresses: list[str]
    ) -> dict[str, dict]:
        try:
            redis = await self._get_redis()
            return await health.cooling_numbers(
                redis, organization_id, config_id, addresses
            )
        except Exception as exc:
            logger.warning(f"caller-ID cooldowns unavailable: {exc}")
            return {}

    async def resume(self, organization_id: int, config_id: int, address: str) -> None:
        redis = await self._get_redis()
        await health.resume(redis, organization_id, config_id, address)


caller_id_rotation = CallerIdRotation()
