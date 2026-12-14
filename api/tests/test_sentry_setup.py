"""Tests for fork-owned Sentry start-up (datasutram: sentry-everywhere)."""

import pytest

from api.utils import sentry_setup

DSN = "https://publickey123@o1.ingest.de.sentry.io/4512576169574480"


class _FakeScope:
    def __init__(self):
        self.tags = {}

    def set_tag(self, key, value):
        self.tags[key] = value


@pytest.fixture
def fake_sdk(monkeypatch):
    state = {"initialized": False, "init_calls": [], "scope": _FakeScope()}

    def fake_init(**kwargs):
        state["init_calls"].append(kwargs)
        state["initialized"] = True

    monkeypatch.setattr(sentry_setup.sentry_sdk, "init", fake_init)
    monkeypatch.setattr(
        sentry_setup.sentry_sdk, "is_initialized", lambda: state["initialized"]
    )
    monkeypatch.setattr(
        sentry_setup.sentry_sdk, "get_global_scope", lambda: state["scope"]
    )
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.delenv("DATASUTRAM_SENTRY_ENABLED", raising=False)
    return state


def test_decide_without_dsn_is_off():
    ok, reason = sentry_setup._decide(None, flag_enabled=True)
    assert not ok
    assert "SENTRY_DSN" in reason


def test_decide_flag_off_keeps_upstream_behaviour():
    ok, reason = sentry_setup._decide(DSN, flag_enabled=False)
    assert not ok
    assert "DATASUTRAM_SENTRY_ENABLED" in reason


def test_decide_flag_on_inits():
    ok, _ = sentry_setup._decide(DSN, flag_enabled=True)
    assert ok


def test_describe_dsn_never_contains_key():
    described = sentry_setup._describe_dsn(DSN)
    assert "publickey123" not in described
    assert described == "o1.ingest.de.sentry.io/4512576169574480"


def test_flag_off_does_not_init(fake_sdk, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", DSN)
    assert sentry_setup.init_sentry("ari-manager") is False
    assert fake_sdk["init_calls"] == []


def test_flag_on_inits_with_service_tag(fake_sdk, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", DSN)
    monkeypatch.setenv("DATASUTRAM_SENTRY_ENABLED", "true")
    assert sentry_setup.init_sentry("campaign-orchestrator") is True
    assert len(fake_sdk["init_calls"]) == 1
    assert fake_sdk["init_calls"][0]["dsn"] == DSN
    assert fake_sdk["scope"].tags == {"service": "campaign-orchestrator"}


def test_init_failure_does_not_crash_process(fake_sdk, monkeypatch):
    def boom(**kwargs):
        raise ImportError("jinja2 must be installed to use Jinja2Templates")

    monkeypatch.setattr(sentry_setup.sentry_sdk, "init", boom)
    monkeypatch.setenv("SENTRY_DSN", DSN)
    monkeypatch.setenv("DATASUTRAM_SENTRY_ENABLED", "true")
    assert sentry_setup.init_sentry("arq-worker") is False
    assert fake_sdk["scope"].tags == {}


def test_upstream_init_is_never_repeated(fake_sdk, monkeypatch):
    fake_sdk["initialized"] = True  # upstream api/app.py already ran init
    monkeypatch.setenv("SENTRY_DSN", DSN)
    monkeypatch.setenv("DATASUTRAM_SENTRY_ENABLED", "true")
    assert sentry_setup.init_sentry("web") is True
    assert fake_sdk["init_calls"] == []
    assert fake_sdk["scope"].tags == {"service": "web"}


def test_arq_hook_is_noop_outside_worker(fake_sdk, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", DSN)
    monkeypatch.setenv("DATASUTRAM_SENTRY_ENABLED", "true")
    monkeypatch.setattr(sentry_setup.sys, "argv", ["uvicorn", "api.app:app"])
    assert sentry_setup.init_sentry_if_arq_worker() is False
    assert fake_sdk["init_calls"] == []


def test_arq_hook_inits_in_worker(fake_sdk, monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", DSN)
    monkeypatch.setenv("DATASUTRAM_SENTRY_ENABLED", "true")
    monkeypatch.setattr(
        sentry_setup.sys,
        "argv",
        ["/x/arq/__main__.py", "api.tasks.arq.WorkerSettings", "--custom-log-dict"],
    )
    assert sentry_setup.init_sentry_if_arq_worker() is True
    assert fake_sdk["scope"].tags == {"service": "arq-worker"}
