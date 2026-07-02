"""Server-Sent Events for live graph updates.

The UI otherwise polls GET /projects/{id} every few seconds. This endpoint
lets the client subscribe to a lightweight change stream instead: the server
watches a cheap structural fingerprint of the project and emits a `change`
event only when the graph actually mutates (new fact/intent, a conclusion, a
claim/release, a status or reason change, a new hint). Heartbeat timestamp
churn deliberately does not move the fingerprint, so idle projects stay quiet.

On each `change` the client re-fetches the project (its conditional GET makes
that cheap). Polling remains as a fallback when EventSource is unavailable.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from frank1q22.server.db import get_conn
from frank1q22.server.services import expire_reason_leases, expire_workers

router = APIRouter(tags=["events"])

_POLL_INTERVAL_SECONDS = 2.0


def _project_version(conn, project_id: str) -> str | None:
    """Cheap structural fingerprint. None means the project no longer exists.

    Counts + status + reason presence capture every graph-meaningful change
    while ignoring last_heartbeat_at churn, so a busy-but-unchanged project
    does not spam the stream.
    """
    row = conn.execute(
        """
        SELECT
            (SELECT status FROM projects WHERE id = :p) AS status,
            (SELECT reason_worker FROM projects WHERE id = :p) AS reason_worker,
            (SELECT COUNT(*) FROM facts WHERE project_id = :p) AS fact_count,
            (SELECT COUNT(*) FROM intents WHERE project_id = :p) AS intent_count,
            (SELECT COUNT(*) FROM intents WHERE project_id = :p AND to_fact_id IS NOT NULL) AS concluded_count,
            (SELECT COUNT(*) FROM intents WHERE project_id = :p AND to_fact_id IS NULL AND worker IS NOT NULL) AS claimed_open_count,
            (SELECT COUNT(*) FROM hints WHERE project_id = :p) AS hint_count
        """,
        {"p": project_id},
    ).fetchone()
    if row is None or row["status"] is None:
        return None
    return ":".join(
        str(part)
        for part in (
            row["status"],
            1 if row["reason_worker"] else 0,
            row["fact_count"],
            row["intent_count"],
            row["concluded_count"],
            row["claimed_open_count"],
            row["hint_count"],
        )
    )


def _current_version(project_id: str) -> str | None:
    with get_conn() as conn:
        # Mirror the timeout sweeps that normal reads perform so a claim that
        # expired while streaming shows up as a change.
        expire_workers(conn, project_id)
        expire_reason_leases(conn, project_id)
        return _project_version(conn, project_id)


@router.get("/projects/{project_id}/events")
async def project_events(project_id: str, request: Request):
    async def stream():
        last_version: str | None = None
        first = True
        while True:
            if await request.is_disconnected():
                break
            version = await asyncio.to_thread(_current_version, project_id)
            if version is None:
                yield "event: deleted\ndata: {}\n\n"
                break
            if version != last_version:
                last_version = version
                yield f"event: change\ndata: {version}\n\n"
            elif first:
                # Emit one hello so the client knows the stream is live even
                # when the very first read already matches.
                yield "event: hello\ndata: connected\n\n"
            else:
                yield ": keepalive\n\n"
            first = False
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
