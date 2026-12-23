"""Pause caller IDs whose answer rate collapses (likely spam-flagged).

Runs lazily: the selector asks for the numbers currently cooling down and, at
most every ``REFRESH_SECONDS`` per (configuration, scope), kicks off a
background refresh that recounts outcomes and pauses failing numbers. No ARQ
cron registration is needed, so no upstream file changes.

Cooldowns are shared per configuration (a spam label belongs to the number,
not the campaign); only callers with health enabled act on them. A number is
never flipped to inactive: that stays an operator decision.
"""

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger

from api.db import db_client
from api.db.caller_id_client import caller_id_outcome_counts
from api.services.caller_id.config import REDIS_PREFIX, HealthSettings

REFRESH_SECONDS = 300

_background: set[asyncio.Task] = set()
_last_scheduled: dict[tuple[int, int, str], float] = {}


def cooldown_key(org_id: int, config_id: int, address: str) -> str:
    return f"{REDIS_PREFIX}:cool:{org_id}:{config_id}:{address}"


def probation_key(org_id: int, config_id: int, address: str) -> str:
    """Start of the window a number is judged on after a pause or resume."""
    return f"{REDIS_PREFIX}:probation:{org_id}:{config_id}:{address}"


def answer_rate(row: dict) -> float | None:
    return row["answered"] / row["attempts"] if row["attempts"] else None


async def cooling_numbers(
    redis: Any, org_id: int, config_id: int, addresses: list[str]
) -> dict[str, dict]:
    """Numbers in cooldown -> stored details (until, answer_rate, attempts)."""
    if not addresses:
        return {}
    values = await redis.mget([cooldown_key(org_id, config_id, a) for a in addresses])
    cooling = {}
    for address, value in zip(addresses, values):
        if value:
            try:
                cooling[address] = json.loads(value)
            except ValueError:
                cooling[address] = {}
    return cooling


def schedule_refresh(
    redis: Any,
    *,
    org_id: int,
    config_id: int,
    scope: str,
    settings: HealthSettings,
    addresses: list[str],
    campaign_id: int | None = None,
) -> None:
    """Start a background refresh if this scope has not refreshed recently.

    An in-process throttle keeps this to one task per window per worker; the
    Redis lock then makes it one refresh per window across all workers.
    """
    throttle_key = (org_id, config_id, scope)
    now = time.monotonic()
    if _last_scheduled.get(throttle_key, 0.0) > now - REFRESH_SECONDS:
        return
    _last_scheduled[throttle_key] = now

    async def run():
        lock = f"{REDIS_PREFIX}:health_lock:{org_id}:{config_id}:{scope}"
        if not await redis.set(lock, "1", nx=True, ex=REFRESH_SECONDS):
            return
        await refresh(
            redis,
            org_id=org_id,
            config_id=config_id,
            settings=settings,
            addresses=addresses,
            campaign_id=campaign_id,
        )

    task = asyncio.create_task(run())
    _background.add(task)
    task.add_done_callback(_finish)


def _finish(task: asyncio.Task) -> None:
    _background.discard(task)
    if not task.cancelled() and task.exception():
        logger.warning(f"caller-ID health refresh failed: {task.exception()}")


async def refresh(
    redis: Any,
    *,
    org_id: int,
    config_id: int,
    settings: HealthSettings,
    addresses: list[str],
    campaign_id: int | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Recount outcomes and pause failing numbers. Returns newly paused numbers."""
    now = now or datetime.now(UTC)
    window_start = now - timedelta(hours=settings.window_hours)
    cooling = await cooling_numbers(redis, org_id, config_id, addresses)
    candidates = [a for a in addresses if a not in cooling]
    if not candidates:
        return []

    probations = await redis.mget(
        [probation_key(org_id, config_id, a) for a in candidates]
    )
    on_probation = {
        a: datetime.fromtimestamp(float(p), UTC)
        for a, p in zip(candidates, probations)
        if p and float(p) > window_start.timestamp()
    }

    regular = [a for a in candidates if a not in on_probation]
    rows = {}
    if regular:
        rows = {
            r["caller_number"]: r
            for r in await caller_id_outcome_counts(
                db_client,
                organization_id=org_id,
                telephony_configuration_id=config_id,
                since=window_start,
                addresses=regular,
            )
        }
    # Numbers just back from a pause are judged only on calls placed since.
    for address, since in on_probation.items():
        for r in await caller_id_outcome_counts(
            db_client,
            organization_id=org_id,
            telephony_configuration_id=config_id,
            since=since,
            addresses=[address],
        ):
            rows[address] = r

    paused = []
    for address in candidates:
        row = rows.get(address)
        if not row or row["attempts"] < settings.min_attempts:
            continue
        rate = answer_rate(row)
        if rate is None or rate >= settings.min_answer_rate:
            continue
        until = now + timedelta(minutes=settings.cooldown_minutes)
        details = {
            "until": until.isoformat(),
            "answer_rate": round(rate, 4),
            "attempts": row["attempts"],
            "paused_at": now.isoformat(),
        }
        ttl = settings.cooldown_minutes * 60
        if not await redis.set(
            cooldown_key(org_id, config_id, address),
            json.dumps(details),
            nx=True,
            ex=ttl,
        ):
            continue
        await redis.set(
            probation_key(org_id, config_id, address),
            str(until.timestamp()),
            ex=ttl + settings.window_hours * 3600,
        )
        paused.append(address)
        message = (
            f"Caller ID {address} paused for {settings.cooldown_minutes} min: "
            f"answer rate {rate:.1%} over {row['attempts']} calls"
        )
        logger.warning(f"org {org_id} config {config_id}: {message}")
        if campaign_id is not None:
            try:
                await db_client.append_campaign_log(
                    campaign_id,
                    "warning",
                    "caller_id_paused",
                    message,
                    {"caller_number": address, **details},
                )
            except Exception as exc:
                logger.warning(f"campaign_id: {campaign_id} - log append failed: {exc}")
    return paused


async def resume(redis: Any, org_id: int, config_id: int, address: str) -> None:
    """Lift a cooldown by hand; the number then starts a fresh window."""
    await redis.delete(cooldown_key(org_id, config_id, address))
    await redis.set(
        probation_key(org_id, config_id, address),
        str(time.time()),
        ex=168 * 3600,
    )
