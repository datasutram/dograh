"""Internal Prometheus port for in-cluster scraping (fork-owned, datasutram).

Upstream serves runtime metrics only at ``GET /api/v1/metrics``, guarded by the
``X-Dograh-Devops-Secret`` header. The prod node collector holds no application
secrets, so when ``DATASUTRAM_METRICS_PORT`` is set this module serves the same
per-process registry, without auth, on a separate pod port. That port is not in
the Service or the ingress; the namespace NetworkPolicy decides who can reach it.

Unset (the default): nothing starts and behaviour matches upstream.
Requires ``ENABLE_PROMETHEUS_METRICS=true``; otherwise there is no registry.
"""

import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from loguru import logger

_ENV = "DATASUTRAM_METRICS_PORT"
_PATH = "/metrics"

_server: ThreadingHTTPServer | None = None


def _configured_port() -> int | None:
    raw = os.getenv(_ENV, "").strip()
    if not raw:
        return None
    try:
        port = int(raw)
    except ValueError:
        logger.warning(
            f"{_ENV}={raw!r} is not a port number; internal metrics port off"
        )
        return None
    if not 1 <= port <= 65535:
        logger.warning(f"{_ENV}={port} is out of range; internal metrics port off")
        return None
    return port


class _MetricsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?", 1)[0] != _PATH:
            self._reply(404, b"not found\n", "text/plain; charset=utf-8")
            return

        from api.services.observability.metrics import get_runtime

        runtime = get_runtime()
        if runtime is None:
            self._reply(404, b"metrics disabled\n", "text/plain; charset=utf-8")
            return
        try:
            body = runtime.render()
        except Exception:  # noqa: BLE001 - a scrape must never kill the server
            logger.exception("Internal metrics port failed to render metrics")
            self._reply(500, b"render failed\n", "text/plain; charset=utf-8")
            return

        from prometheus_client import CONTENT_TYPE_LATEST

        self._reply(200, body, CONTENT_TYPE_LATEST)

    def _reply(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        # One scrape every 30s per pod; keep it out of the application log.
        return


def start() -> bool:
    """Start the internal port once per process. Never raises."""
    global _server
    if _server is not None:
        return True
    port = _configured_port()
    if port is None:
        return False

    from api.services.observability.metrics import get_runtime

    if get_runtime() is None:
        logger.warning(
            f"{_ENV} is set but ENABLE_PROMETHEUS_METRICS is off; "
            "internal metrics port not started"
        )
        return False
    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), _MetricsHandler)
    except OSError:
        logger.exception(
            f"Internal metrics port could not bind :{port}; continuing without it"
        )
        return False
    server.daemon_threads = True
    threading.Thread(
        target=server.serve_forever, name="datasutram-metrics-port", daemon=True
    ).start()
    _server = server
    logger.info(f"Internal metrics port listening on :{port}{_PATH}")
    return True


def stop() -> None:
    global _server
    server, _server = _server, None
    if server is not None:
        server.shutdown()
        server.server_close()
