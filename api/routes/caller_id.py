"""Caller-ID rotation settings (fork-owned, datasutram).

Kept out of the upstream campaign / phone-number request schemas on purpose:
settings are read and written here and stored in JSON columns upstream
already merges, so upstream merges never conflict with them.
"""

from datetime import UTC, datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from api.db import db_client
from api.db.caller_id_client import caller_id_outcome_counts
from api.db.models import UserModel
from api.services.auth.depends import get_user
from api.services.caller_id import caller_id_rotation
from api.services.caller_id.config import (
    ROTATION_KEY,
    CampaignRotationSettings,
    NumberRotationSettings,
    RotationSettings,
    api_call_settings,
    campaign_settings,
    feature_enabled,
    number_settings,
)

router = APIRouter(prefix="/caller-id", tags=["caller-id"])


class CallerIdStatusResponse(BaseModel):
    enabled: bool


class CallerIdNumberResponse(BaseModel):
    id: int
    address: str
    label: Optional[str]
    is_active: bool
    rotation: NumberRotationSettings
    used_today: int


class CampaignRotationResponse(BaseModel):
    campaign_id: int
    telephony_configuration_id: Optional[int]
    settings: CampaignRotationSettings


class ApiCallRotationResponse(BaseModel):
    telephony_configuration_id: int
    settings: RotationSettings


class CallerIdStatsRow(BaseModel):
    id: int
    address: str
    label: Optional[str]
    is_active: bool
    attempts: int
    answered: int
    connected: int
    voicemail: int
    busy: int
    no_answer: int
    failed: int
    answer_rate: Optional[float]
    avg_duration_seconds: Optional[float]
    used_today: int
    daily_cap: Optional[int]
    paused_until: Optional[str]
    paused_answer_rate: Optional[float]


class CallerIdStatsResponse(BaseModel):
    window_hours: int
    numbers: list[CallerIdStatsRow]


def _organization_id(user: UserModel) -> int:
    if not user.selected_organization_id:
        raise HTTPException(status_code=400, detail="No organization selected")
    return user.selected_organization_id


def _require_feature() -> None:
    if not feature_enabled():
        raise HTTPException(
            status_code=409, detail="Caller-ID rotation is disabled on this server"
        )


async def _config_for_org(config_id: int, organization_id: int):
    cfg = await db_client.get_telephony_configuration_for_org(
        config_id, organization_id, active_only=False
    )
    if not cfg:
        raise HTTPException(status_code=404, detail="Telephony configuration not found")
    return cfg


async def _validate_number_ids(config_id: int, number_ids: list[int]) -> None:
    rows = await db_client.list_phone_numbers_for_config(config_id)
    unknown = set(number_ids) - {row.id for row in rows}
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Numbers not in the telephony configuration: {sorted(unknown)}",
        )


async def _campaign_for_org(campaign_id: int, organization_id: int):
    campaign = await db_client.get_campaign(campaign_id, organization_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return campaign


@router.get("/status")
async def get_caller_id_status(
    user: UserModel = Depends(get_user),
) -> CallerIdStatusResponse:
    """Whether caller-ID rotation is available on this server."""
    return CallerIdStatusResponse(enabled=feature_enabled())


@router.get("/telephony-configurations/{config_id}/numbers")
async def list_caller_id_numbers(
    config_id: int,
    user: UserModel = Depends(get_user),
) -> list[CallerIdNumberResponse]:
    """Numbers of a telephony configuration with their rotation settings."""
    organization_id = _organization_id(user)
    await _config_for_org(config_id, organization_id)
    rows = await db_client.list_phone_numbers_for_config(config_id)
    used = await caller_id_rotation.used_today(
        organization_id, [row.address_normalized for row in rows]
    )
    return [
        CallerIdNumberResponse(
            id=row.id,
            address=row.address,
            label=row.label,
            is_active=row.is_active,
            rotation=number_settings(row.extra_metadata),
            used_today=used.get(row.address_normalized, 0),
        )
        for row in rows
    ]


@router.put("/telephony-configurations/{config_id}/numbers/{number_id}")
async def update_caller_id_number(
    config_id: int,
    number_id: int,
    request: NumberRotationSettings,
    user: UserModel = Depends(get_user),
) -> CallerIdNumberResponse:
    """Set a number's weight, daily cap and minimum gap."""
    _require_feature()
    organization_id = _organization_id(user)
    await _config_for_org(config_id, organization_id)
    row = await db_client.get_phone_number_for_config(number_id, config_id)
    if not row:
        raise HTTPException(status_code=404, detail="Phone number not found")

    # update_phone_number replaces the operator keys, so send them all back.
    metadata = dict(row.extra_metadata or {})
    metadata[ROTATION_KEY] = request.model_dump()
    updated = await db_client.update_phone_number(
        number_id, config_id, extra_metadata=metadata
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Phone number not found")
    caller_id_rotation.invalidate_pool(config_id)
    used = await caller_id_rotation.used_today(
        organization_id, [updated.address_normalized]
    )
    return CallerIdNumberResponse(
        id=updated.id,
        address=updated.address,
        label=updated.label,
        is_active=updated.is_active,
        rotation=number_settings(updated.extra_metadata),
        used_today=used.get(updated.address_normalized, 0),
    )


@router.get("/campaigns/{campaign_id}")
async def get_campaign_rotation(
    campaign_id: int,
    user: UserModel = Depends(get_user),
) -> CampaignRotationResponse:
    """A campaign's rotation settings (defaults when never set)."""
    campaign = await _campaign_for_org(campaign_id, _organization_id(user))
    return CampaignRotationResponse(
        campaign_id=campaign.id,
        telephony_configuration_id=campaign.telephony_configuration_id,
        settings=campaign_settings(campaign),
    )


@router.put("/campaigns/{campaign_id}")
async def update_campaign_rotation(
    campaign_id: int,
    request: CampaignRotationSettings,
    user: UserModel = Depends(get_user),
) -> CampaignRotationResponse:
    """Turn rotation on/off for a campaign and set its options.

    Takes effect from the campaign's next dispatch batch.
    """
    _require_feature()
    organization_id = _organization_id(user)
    campaign = await _campaign_for_org(campaign_id, organization_id)

    if request.number_ids:
        if campaign.telephony_configuration_id is None:
            raise HTTPException(
                status_code=400,
                detail="Campaign has no telephony configuration to pick numbers from",
            )
        await _validate_number_ids(
            campaign.telephony_configuration_id, request.number_ids
        )

    try:
        updated = await db_client.update_campaign_settings(
            campaign_id,
            organization_id,
            settings={},
            metadata_patch={ROTATION_KEY: request.model_dump()},
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return CampaignRotationResponse(
        campaign_id=updated.id,
        telephony_configuration_id=updated.telephony_configuration_id,
        settings=campaign_settings(updated),
    )


@router.get("/telephony-configurations/{config_id}/stats")
async def get_caller_id_stats(
    config_id: int,
    window_hours: int = Query(default=24, ge=1, le=168),
    user: UserModel = Depends(get_user),
) -> CallerIdStatsResponse:
    """Per caller ID outcomes over the last ``window_hours`` (all outbound calls
    on this configuration, rotated or not), plus today's count and any pause."""
    organization_id = _organization_id(user)
    await _config_for_org(config_id, organization_id)
    rows = await db_client.list_phone_numbers_for_config(config_id)
    addresses = [row.address_normalized for row in rows]
    counts = {
        c["caller_number"]: c
        for c in await caller_id_outcome_counts(
            db_client,
            organization_id=organization_id,
            telephony_configuration_id=config_id,
            since=datetime.now(UTC) - timedelta(hours=window_hours),
            addresses=addresses,
        )
    }
    used = await caller_id_rotation.used_today(organization_id, addresses)
    cooling = await caller_id_rotation.cooling(organization_id, config_id, addresses)
    numbers = []
    for row in rows:
        c = counts.get(row.address_normalized, {})
        attempts = c.get("attempts", 0)
        paused = cooling.get(row.address_normalized)
        numbers.append(
            CallerIdStatsRow(
                id=row.id,
                address=row.address,
                label=row.label,
                is_active=row.is_active,
                attempts=attempts,
                answered=c.get("answered", 0),
                connected=c.get("connected", 0),
                voicemail=c.get("voicemail", 0),
                busy=c.get("busy", 0),
                no_answer=c.get("no_answer", 0),
                failed=c.get("failed", 0),
                answer_rate=(c.get("answered", 0) / attempts) if attempts else None,
                avg_duration_seconds=c.get("avg_duration_seconds"),
                used_today=used.get(row.address_normalized, 0),
                daily_cap=number_settings(row.extra_metadata).daily_cap,
                paused_until=paused.get("until") if paused is not None else None,
                paused_answer_rate=(
                    paused.get("answer_rate") if paused is not None else None
                ),
            )
        )
    return CallerIdStatsResponse(window_hours=window_hours, numbers=numbers)


@router.delete("/telephony-configurations/{config_id}/numbers/{number_id}/pause")
async def resume_caller_id_number(
    config_id: int,
    number_id: int,
    user: UserModel = Depends(get_user),
) -> CallerIdStatusResponse:
    """Lift a low-answer-rate pause by hand; the number starts a fresh window."""
    _require_feature()
    organization_id = _organization_id(user)
    await _config_for_org(config_id, organization_id)
    row = await db_client.get_phone_number_for_config(number_id, config_id)
    if not row:
        raise HTTPException(status_code=404, detail="Phone number not found")
    await caller_id_rotation.resume(organization_id, config_id, row.address_normalized)
    return CallerIdStatusResponse(enabled=True)


@router.get("/telephony-configurations/{config_id}/api-calls")
async def get_api_call_rotation(
    config_id: int,
    user: UserModel = Depends(get_user),
) -> ApiCallRotationResponse:
    """Rotation settings for API-triggered calls on this configuration."""
    organization_id = _organization_id(user)
    await _config_for_org(config_id, organization_id)
    value = await db_client.get_configuration_value(organization_id, ROTATION_KEY, None)
    return ApiCallRotationResponse(
        telephony_configuration_id=config_id,
        settings=api_call_settings(value, config_id),
    )


@router.put("/telephony-configurations/{config_id}/api-calls")
async def update_api_call_rotation(
    config_id: int,
    request: RotationSettings,
    user: UserModel = Depends(get_user),
) -> ApiCallRotationResponse:
    """Turn rotation on/off for API-triggered calls on this configuration.

    When on, it overrides the default caller ID for calls that do not name a
    ``from_phone_number_id``.
    """
    _require_feature()
    organization_id = _organization_id(user)
    await _config_for_org(config_id, organization_id)
    if request.number_ids:
        await _validate_number_ids(config_id, request.number_ids)
    value = await db_client.get_configuration_value(organization_id, ROTATION_KEY, None)
    value = dict(value) if isinstance(value, dict) else {}
    api_calls = dict(value.get("api_calls") or {})
    api_calls[str(config_id)] = request.model_dump()
    value["api_calls"] = api_calls
    await db_client.upsert_configuration(organization_id, ROTATION_KEY, value)
    caller_id_rotation.invalidate_org_settings(organization_id)
    return ApiCallRotationResponse(
        telephony_configuration_id=config_id,
        settings=api_call_settings(value, config_id),
    )
