"""Sentry start-up for every Dograh process (fork-owned, datasutram).

Upstream initialises Sentry only in ``api/app.py`` (the web process) and only
when ``DEPLOYMENT_MODE != "oss"`` or ``ENABLE_TELEMETRY`` is true. That leaves
two gaps for our deployment:

* the ARQ worker, ARI manager and campaign orchestrator never report, and
* when the upstream gate is off, Sentry is skipped silently - the only trace is
  a ``print`` that is missing from the logs.

``init_sentry(service)`` closes both gaps behind one flag,
``DATASUTRAM_SENTRY_ENABLED``:

* flag unset/false -> upstream behaviour (no init here); we only log one line
  saying whether Sentry is active and, if not, why.
* flag true -> initialise Sentry (same options as upstream) in whichever process
  calls this, regardless of the upstream telemetry gate.

If upstream already initialised Sentry in this process we never re-initialise;
we only tag events with the service name.
"""

import os
import sys
from urllib.parse import urlparse

import sentry_sdk
from loguru import logger

_ARQ_SETTINGS_PATH = "api.tasks.arq.WorkerSettings"


def _flag_enabled() -> bool:
    return os.getenv("DATASUTRAM_SENTRY_ENABLED", "false").strip().lower() == "true"


def _describe_dsn(dsn: str) -> str:
    """Host and project id only - never log the DSN key."""
    parsed = urlparse(dsn)
    project_id = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    return f"{parsed.hostname}/{project_id}"


def _decide(dsn: str | None, flag_enabled: bool) -> tuple[bool, str]:
    """Return (should_init, reason) for a process where upstream did not init."""
    if not dsn:
        return False, "SENTRY_DSN is empty or unset"
    if not flag_enabled:
        return False, (
            "DATASUTRAM_SENTRY_ENABLED is not 'true' (upstream gate: "
            f"DEPLOYMENT_MODE={os.getenv('DEPLOYMENT_MODE', 'oss')!r}, "
            f"ENABLE_TELEMETRY={os.getenv('ENABLE_TELEMETRY', 'true')!r})"
        )
    return True, "DATASUTRAM_SENTRY_ENABLED=true"


def init_sentry(service: str) -> bool:
    """Initialise Sentry for ``service`` if enabled. Returns True when active."""
    dsn = os.getenv("SENTRY_DSN")

    if sentry_sdk.is_initialized():
        sentry_sdk.get_global_scope().set_tag("service", service)
        logger.info(f"Sentry active for service={service} (initialised by upstream)")
        return True

    should_init, reason = _decide(dsn, _flag_enabled())
    if not should_init:
        logger.warning(f"Sentry NOT initialised for service={service}: {reason}")
        return False

    # Local import: api.constants is cheap, but keep this module import-light.
    from api.constants import ENVIRONMENT

    # Error reporting must never take a process down: sentry-sdk 2.38 raised
    # ImportError at init under Starlette 1.x when jinja2 was missing.
    try:
        sentry_sdk.init(
            dsn=dsn,
            send_default_pii=True,  # same as upstream api/app.py
            environment=ENVIRONMENT,
        )
    except Exception:
        logger.exception(
            f"Sentry init FAILED for service={service}; continuing without Sentry"
        )
        return False
    sentry_sdk.get_global_scope().set_tag("service", service)
    logger.info(
        f"Sentry initialised for service={service} env={ENVIRONMENT} "
        f"dsn={_describe_dsn(dsn)} ({reason})"
    )
    return True


def init_sentry_if_arq_worker() -> bool:
    """Init Sentry only in the ``arq api.tasks.arq.WorkerSettings`` process.

    ``api.tasks.arq`` is also imported by the web process and the campaign
    orchestrator (to enqueue jobs), so it must not claim to be the worker there.
    The argv check matches what the k8s liveness probe greps for. It runs at
    import time, before arq builds its Worker, so Sentry's ARQ integration can
    wrap the job functions.
    """
    if _ARQ_SETTINGS_PATH not in sys.argv:
        return False
    return init_sentry("arq-worker")
