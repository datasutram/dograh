"""Shared fakes for caller-ID rotation tests."""

from types import SimpleNamespace

from api.services.caller_id.config import ROTATION_KEY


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
