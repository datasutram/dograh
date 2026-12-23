from unittest.mock import AsyncMock, patch

import pytest

from api.services.caller_id.selector import CallerIdRotation
from api.tests.caller_id.helpers import FakeRedis

MODULE = "api.services.caller_id.selector"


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
        patch(
            f"{MODULE}.db_client.get_configuration_value",
            AsyncMock(side_effect=lambda *_args, **_kw: rot.org_value),
        ),
    ):
        rot.org_value = None
        rot.rows = rows
        rot.stock = stock
        yield rot
