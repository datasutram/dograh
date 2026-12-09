"""Caller-ID rotation settings (fork-owned, datasutram).

Kept out of the upstream campaign / phone-number request schemas on purpose:
settings are read and written here and stored in JSON columns upstream
already merges, so upstream merges never conflict with them.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from api.db import db_client
from api.db.models import UserModel
from api.services.auth.depends import get_user
from api.services.caller_id import caller_id_rotation
from api.services.caller_id.config import (
    ROTATION_KEY,
    CampaignRotationSettings,
    NumberRotationSettings,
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
        rows = await db_client.list_phone_numbers_for_config(
            campaign.telephony_configuration_id
        )
        unknown = set(request.number_ids) - {row.id for row in rows}
        if unknown:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Numbers not in the campaign's telephony configuration: "
                    f"{sorted(unknown)}"
                ),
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
