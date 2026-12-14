"""Tests for the fork-owned internal metrics port (datasutram: metrics-port)."""

import socket
import urllib.error
import urllib.request

import pytest

from api.services.observability import metrics
from api.utils import metrics_port


class _FakeRuntime:
    def __init__(self, body=b"dograh_active_calls 0.0\n", fail=False):
        self.body = body
        self.fail = fail

    def render(self):
        if self.fail:
            raise RuntimeError("boom")
        return self.body


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _get(port, path="/metrics"):
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}{path}", timeout=5
        ) as resp:
            return resp.status, resp.headers.get("Content-Type"), resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.headers.get("Content-Type"), err.read()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("DATASUTRAM_METRICS_PORT", raising=False)
    metrics_port.stop()
    yield
    metrics_port.stop()


@pytest.fixture
def runtime(monkeypatch):
    fake = _FakeRuntime()
    monkeypatch.setattr(metrics, "get_runtime", lambda: fake)
    return fake


def test_unset_flag_starts_nothing(runtime):
    assert metrics_port.start() is False
    assert metrics_port._server is None


@pytest.mark.parametrize("value", ["abc", "0", "70000", "  "])
def test_invalid_port_starts_nothing(monkeypatch, runtime, value):
    monkeypatch.setenv("DATASUTRAM_METRICS_PORT", value)
    assert metrics_port.start() is False


def test_metrics_disabled_starts_nothing(monkeypatch):
    monkeypatch.setattr(metrics, "get_runtime", lambda: None)
    monkeypatch.setenv("DATASUTRAM_METRICS_PORT", str(_free_port()))
    assert metrics_port.start() is False


def test_serves_runtime_metrics_without_auth(monkeypatch, runtime):
    port = _free_port()
    monkeypatch.setenv("DATASUTRAM_METRICS_PORT", str(port))
    assert metrics_port.start() is True

    status, ctype, body = _get(port)
    assert status == 200
    assert ctype.startswith("text/plain")
    assert body == runtime.body

    assert _get(port, "/metrics?x=1")[0] == 200
    assert _get(port, "/api/v1/metrics")[0] == 404
    assert _get(port, "/")[0] == 404


def test_render_failure_returns_500(monkeypatch, runtime):
    runtime.fail = True
    port = _free_port()
    monkeypatch.setenv("DATASUTRAM_METRICS_PORT", str(port))
    assert metrics_port.start() is True
    assert _get(port)[0] == 500


def test_runtime_stopped_after_start_returns_404(monkeypatch, runtime):
    port = _free_port()
    monkeypatch.setenv("DATASUTRAM_METRICS_PORT", str(port))
    assert metrics_port.start() is True
    monkeypatch.setattr(metrics, "get_runtime", lambda: None)
    assert _get(port)[0] == 404


def test_port_in_use_does_not_raise(monkeypatch, runtime):
    with socket.socket() as busy:
        busy.bind(("0.0.0.0", 0))
        busy.listen()
        monkeypatch.setenv("DATASUTRAM_METRICS_PORT", str(busy.getsockname()[1]))
        assert metrics_port.start() is False
    assert metrics_port._server is None


def test_start_is_idempotent_and_stop_frees_port(monkeypatch, runtime):
    port = _free_port()
    monkeypatch.setenv("DATASUTRAM_METRICS_PORT", str(port))
    assert metrics_port.start() is True
    first = metrics_port._server
    assert metrics_port.start() is True
    assert metrics_port._server is first

    metrics_port.stop()
    assert metrics_port._server is None
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))


def test_real_runtime_exposition(monkeypatch):
    """End to end with the upstream registry: the active-calls gauge is served."""
    monkeypatch.setattr(metrics, "ENABLE_PROMETHEUS_METRICS", True)
    metrics.stop()
    metrics.start()
    try:
        port = _free_port()
        monkeypatch.setenv("DATASUTRAM_METRICS_PORT", str(port))
        assert metrics_port.start() is True
        status, _ctype, body = _get(port)
        assert status == 200
        assert b"dograh_active_calls" in body
    finally:
        metrics_port.stop()
        metrics.stop()
