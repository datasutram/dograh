"""Read-only call outcome counts per caller ID (fork-owned, datasutram).

Plain functions over the shared ``db_client`` rather than a mixin on
``DBClient``, so ``api/db/db_client.py`` (upstream) stays untouched.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import Float, and_, case, cast, func, select

from api.db.models import WorkflowModel, WorkflowRunModel

# Telephony dispositions of calls that never connected (status_processor).
NOT_CONNECTED = ("failed", "busy", "no-answer", "canceled", "error")
FAILED = ("failed", "canceled", "error")
# Calls the answering-machine detection ended (answer_handling).
VOICEMAIL = ("voicemail_detected", "voicemail_no_message")


async def _first_run_id_since(db: Any, since: datetime) -> int:
    """Smallest workflow_runs.id created at or after ``since``.

    Walks the primary key backwards from the newest row until it reaches one
    older than ``since``. Cost grows with the runs inside the window, not the
    table, so no created_at index is needed.
    """
    async with db.async_session() as session:
        older = await session.scalar(
            select(WorkflowRunModel.id)
            .where(WorkflowRunModel.created_at < since)
            .order_by(WorkflowRunModel.id.desc())
            .limit(1)
        )
    return (older or 0) + 1


async def caller_id_outcome_counts(
    db: Any,
    *,
    organization_id: int,
    telephony_configuration_id: int,
    since: datetime,
    addresses: list[str] | None = None,
) -> list[dict]:
    """Finished outbound calls per caller ID since ``since``.

    Returns one dict per caller number with: attempts (finished calls),
    connected, voicemail, busy, no_answer, failed, answered (connected minus
    voicemail) and avg_duration_seconds (connected calls).
    """
    first_id = await _first_run_id_since(db, since)
    caller = WorkflowRunModel.initial_context["caller_number"].as_string()
    config_id = WorkflowRunModel.initial_context[
        "telephony_configuration_id"
    ].as_string()
    disposition = func.coalesce(
        WorkflowRunModel.gathered_context["call_disposition"].as_string(), ""
    )
    duration = cast(
        WorkflowRunModel.usage_info["call_duration_seconds"].as_string(), Float
    )

    def count_if(condition):
        return func.sum(case((condition, 1), else_=0))

    not_connected = disposition.in_(NOT_CONNECTED)
    voicemail = disposition.in_(VOICEMAIL)
    conditions = [
        WorkflowRunModel.id >= first_id,
        WorkflowRunModel.created_at >= since,
        WorkflowModel.organization_id == organization_id,
        config_id == str(telephony_configuration_id),
        caller.isnot(None),
        WorkflowRunModel.is_completed.is_(True),
        # Same rule as upstream's traffic counts: skip setups never dialed.
        func.coalesce(
            WorkflowRunModel.logs["campaign_dispatch"]["outcome"].as_string(),
            "unknown",
        )
        != "not_started",
    ]
    if addresses is not None:
        conditions.append(caller.in_(addresses))

    async with db.async_session() as session:
        result = await session.execute(
            select(
                caller.label("caller_number"),
                func.count().label("attempts"),
                count_if(~not_connected).label("connected"),
                count_if(voicemail).label("voicemail"),
                count_if(disposition == "busy").label("busy"),
                count_if(disposition == "no-answer").label("no_answer"),
                count_if(disposition.in_(FAILED)).label("failed"),
                func.avg(case((~not_connected, duration), else_=None)).label(
                    "avg_duration_seconds"
                ),
            )
            .join(WorkflowModel, WorkflowModel.id == WorkflowRunModel.workflow_id)
            .where(and_(*conditions))
            .group_by(caller)
        )
        rows = []
        for row in result.mappings():
            data = dict(row)
            for key in (
                "attempts",
                "connected",
                "voicemail",
                "busy",
                "no_answer",
                "failed",
            ):
                data[key] = int(data[key] or 0)
            data["answered"] = data["connected"] - data["voicemail"]
            avg = data["avg_duration_seconds"]
            data["avg_duration_seconds"] = float(avg) if avg is not None else None
            rows.append(data)
        return rows
