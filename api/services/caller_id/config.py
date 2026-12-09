"""Settings for caller-ID rotation.

Nothing here needs a migration. Settings live in JSON columns that already
exist and that the rest of the codebase merges key by key:

* campaign   -> ``campaigns.orchestrator_metadata[ROTATION_KEY]``
* number     -> ``telephony_phone_numbers.extra_metadata[ROTATION_KEY]``
* API calls  -> organization configuration ``ROTATION_KEY``:
                ``{"api_calls": {"<telephony_configuration_id>": {...}}}``

Runtime state (round-robin counters, daily counts, last number per customer,
health cooldowns) lives in Redis under ``REDIS_PREFIX``.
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


class HealthSettings(BaseModel):
    """Pause caller IDs whose answer rate collapses (likely spam-flagged).

    A number is paused when, over the last ``window_hours``, it has at least
    ``min_attempts`` finished calls and fewer than ``min_answer_rate`` of them
    were answered by a person. It is paused for ``cooldown_minutes`` and then
    judged only on calls placed after the pause, so old bad calls do not
    immediately pause it again.
    """

    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    min_attempts: int = Field(default=50, ge=5, le=100_000)
    window_hours: int = Field(default=24, ge=1, le=168)
    min_answer_rate: float = Field(default=0.05, ge=0.0, le=1.0)
    cooldown_minutes: int = Field(default=360, ge=5, le=10_080)


class RotationSettings(BaseModel):
    """Rotation settings for a campaign, or for API calls on one configuration."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    strategy: Literal["round_robin", "weighted_round_robin"] = "round_robin"
    # Campaigns: on a retry. API calls: on any repeat call to the same customer.
    avoid_previous_on_retry: bool = True
    sticky_per_customer: bool = False
    # Subset of the configuration's numbers to rotate over; None = all active.
    number_ids: Optional[list[int]] = None
    health: HealthSettings = Field(default_factory=HealthSettings)

    @model_validator(mode="after")
    def _sticky_excludes_avoid_previous(self):
        if self.sticky_per_customer and self.avoid_previous_on_retry:
            raise ValueError(
                "sticky_per_customer and avoid_previous_on_retry cannot both be on"
            )
        if self.number_ids is not None:
            self.number_ids = sorted(set(self.number_ids)) or None
        return self


# Kept for readability at the campaign call sites.
CampaignRotationSettings = RotationSettings


def parse_rotation_settings(raw: Any) -> RotationSettings:
    """Stored settings -> model; anything unreadable counts as disabled."""
    if not isinstance(raw, dict):
        return RotationSettings()
    try:
        return RotationSettings.model_validate(raw)
    except ValueError:
        return RotationSettings()


def campaign_settings(campaign: Any) -> RotationSettings:
    """Read a campaign's settings; anything unreadable counts as disabled."""
    meta = getattr(campaign, "orchestrator_metadata", None) or {}
    return parse_rotation_settings(meta.get(ROTATION_KEY))


def api_call_settings(
    org_value: Any, telephony_configuration_id: int
) -> RotationSettings:
    """Read one configuration's API-call settings from the org configuration value."""
    api_calls = (
        (org_value or {}).get("api_calls") if isinstance(org_value, dict) else None
    )
    if not isinstance(api_calls, dict):
        return RotationSettings()
    return parse_rotation_settings(api_calls.get(str(telephony_configuration_id)))


def number_settings(extra_metadata: Optional[dict]) -> NumberRotationSettings:
    """Read a phone number's settings; anything unreadable gets the defaults."""
    raw = (extra_metadata or {}).get(ROTATION_KEY)
    if not isinstance(raw, dict):
        return NumberRotationSettings()
    try:
        return NumberRotationSettings.model_validate(raw)
    except ValueError:
        return NumberRotationSettings()
