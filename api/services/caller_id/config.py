"""Settings for caller-ID rotation.

Nothing here needs a migration. Settings live in JSON columns that already
exist and that the rest of the codebase merges key by key:

* campaign  -> ``campaigns.orchestrator_metadata[ROTATION_KEY]``
* number    -> ``telephony_phone_numbers.extra_metadata[ROTATION_KEY]``

Runtime state (round-robin counters, daily counts, last number per customer)
lives in Redis under ``REDIS_PREFIX``.
"""

import os
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

ROTATION_KEY = "caller_id_rotation"
REDIS_PREFIX = "ds:cid"

# Weighted round-robin expands each number ``weight`` times per cycle, so the
# cap keeps a cycle short even on large pools.
MAX_WEIGHT = 10
MAX_MIN_GAP_SECONDS = 86_400

# How long the last caller ID used for a customer is remembered (retry / sticky).
LAST_NUMBER_TTL_SECONDS = 7 * 86_400
# Daily counters outlive their day so a late read across midnight still works.
DAILY_COUNT_TTL_SECONDS = 2 * 86_400
ROUND_ROBIN_TTL_SECONDS = 86_400


def feature_enabled() -> bool:
    """Server-wide switch. Off means every call uses the stock selector."""
    return os.getenv("CALLER_ID_ROTATION_ENABLED", "false").lower() == "true"


def cap_timezone() -> ZoneInfo:
    """Timezone whose midnight resets the per-number daily caps."""
    return ZoneInfo(os.getenv("CALLER_ID_CAP_TZ", "Asia/Kolkata"))


class NumberRotationSettings(BaseModel):
    """Per caller ID settings, stored on the phone number."""

    model_config = ConfigDict(extra="ignore")

    weight: int = Field(default=1, ge=1, le=MAX_WEIGHT)
    daily_cap: Optional[int] = Field(default=None, ge=1)
    min_gap_seconds: int = Field(default=0, ge=0, le=MAX_MIN_GAP_SECONDS)


class CampaignRotationSettings(BaseModel):
    """Per campaign settings, stored in the campaign's orchestrator metadata."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    strategy: Literal["round_robin", "weighted_round_robin"] = "round_robin"
    avoid_previous_on_retry: bool = True
    sticky_per_customer: bool = False
    # Subset of the configuration's numbers to rotate over; None = all active.
    number_ids: Optional[list[int]] = None

    @model_validator(mode="after")
    def _sticky_excludes_avoid_previous(self):
        if self.sticky_per_customer and self.avoid_previous_on_retry:
            raise ValueError(
                "sticky_per_customer and avoid_previous_on_retry cannot both be on"
            )
        if self.number_ids is not None:
            self.number_ids = sorted(set(self.number_ids)) or None
        return self


def campaign_settings(campaign: Any) -> CampaignRotationSettings:
    """Read a campaign's settings; anything unreadable counts as disabled."""
    raw = (getattr(campaign, "orchestrator_metadata", None) or {}).get(ROTATION_KEY)
    if not isinstance(raw, dict):
        return CampaignRotationSettings()
    try:
        return CampaignRotationSettings.model_validate(raw)
    except ValueError:
        return CampaignRotationSettings()


def number_settings(extra_metadata: Optional[dict]) -> NumberRotationSettings:
    """Read a phone number's settings; anything unreadable gets the defaults."""
    raw = (extra_metadata or {}).get(ROTATION_KEY)
    if not isinstance(raw, dict):
        return NumberRotationSettings()
    try:
        return NumberRotationSettings.model_validate(raw)
    except ValueError:
        return NumberRotationSettings()
