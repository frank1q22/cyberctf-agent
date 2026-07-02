from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from datetime import datetime
import json
import yaml

from frank1q22.server.db import get_conn
from frank1q22.server.services import expire_reason_leases, expire_workers, get_project_or_404

router = APIRouter(tags=["export"])


def _fact_entry(row) -> dict:
    """Render one fact for export, omitting empty typed attributes so the
    YAML stays stable for facts that carry no structured metadata."""
    entry: dict = {"id": row["id"], "description": row["description"]}
    keys = row.keys()
    if "type" in keys and row["type"]:
        entry["type"] = row["type"]
    if "verified" in keys and row["verified"]:
        entry["verified"] = True
    if "artifacts" in keys and row["artifacts"]:
        try:
            decoded = json.loads(row["artifacts"])
        except (ValueError, TypeError):
            decoded = []
        if isinstance(decoded, list) and decoded:
            entry["artifacts"] = [str(item) for item in decoded]
    return entry


def format_export_timestamp(value: str | None) -> str | None:
    if not value:
        return value
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _load_project_data(conn, project_id: str):
    expire_workers(conn, project_id)
    expire_reason_leases(conn, project_id)
    proj = get_project_or_404(conn, project_id)

    facts = conn.execute(
        "SELECT * FROM facts WHERE project_id = ?", (project_id,)
    ).fetchall()
    hints = conn.execute(
        "SELECT content, creator, created_at FROM hints WHERE project_id = ? ORDER BY created_at",
        (project_id,),
    ).fetchall()
    intents = conn.execute(
        "SELECT * FROM intents WHERE project_id = ? ORDER BY created_at",
        (project_id,),
    ).fetchall()

    sources_by_intent = {}
    for i in intents:
        rows = conn.execute(
            "SELECT fact_id FROM intent_sources WHERE intent_id = ? AND project_id = ? ORDER BY rowid",
            (i["id"], project_id),
        ).fetchall()
        sources_by_intent[i["id"]] = [r["fact_id"] for r in rows]

    return proj, facts, hints, intents, sources_by_intent


def _export_yaml(conn, project_id: str) -> str:
    proj, facts, hints, intents, sources_by_intent = _load_project_data(conn, project_id)

    origin_desc = ""
    goal_desc = ""
    for f in facts:
        if f["id"] == "origin":
            origin_desc = f["description"]
        elif f["id"] == "goal":
            goal_desc = f["description"]

    data: dict = {
        "project": {
            "title": proj["title"],
            "origin": origin_desc,
            "goal": goal_desc,
        }
    }

    if hints:
        data["hints"] = [
            {
                "content": h["content"],
                "creator": h["creator"],
                "created_at": format_export_timestamp(h["created_at"]),
            }
            for h in hints
        ]

    data["facts"] = [_fact_entry(f) for f in facts]

    intent_list = []
    for i in intents:
        entry: dict = {
            "from": sources_by_intent.get(i["id"], []),
            "to": i["to_fact_id"],
            "description": i["description"],
            "creator": i["creator"],
            "worker": i["worker"],
            "created_at": format_export_timestamp(i["created_at"]),
            "concluded_at": format_export_timestamp(i["concluded_at"]),
        }
        intent_list.append(entry)

    if intent_list:
        data["intents"] = intent_list

    return yaml.dump(data, allow_unicode=True, default_flow_style=False, sort_keys=False)


def _resolve_timeline_bucket(bucket: list[dict]) -> list[dict]:
    """Causally order events that share the same timestamp.

    Millisecond timestamps make same-instant collisions rare, but legacy
    second-granularity rows and truly-simultaneous writes can still tie. A
    plain (timestamp, insertion order) sort would then risk showing a
    conclusion before its declaration or a fact being consumed before it is
    produced. Within each equal-timestamp bucket we run a stable topological
    sort keyed by insertion order, mirroring the frontend timeline so both
    views agree. This is a Kahn topological sort; a cycle can never form
    because facts and intents are append-only in the graph.
    """
    if len(bucket) <= 1:
        return bucket

    declare_id_by_intent: dict[str, int] = {}
    produce_id_by_fact: dict[str, int] = {}
    for event in bucket:
        if event["kind"] == "intent_declared" and event["intent_id"]:
            declare_id_by_intent[event["intent_id"]] = event["id"]
        if event["produced_fact_id"]:
            produce_id_by_fact[event["produced_fact_id"]] = event["id"]

    outgoing: dict[int, set[int]] = {event["id"]: set() for event in bucket}
    incoming: dict[int, int] = {event["id"]: 0 for event in bucket}

    def add_dependency(before_id: int | None, after_id: int) -> None:
        if before_id is None or before_id == after_id:
            return
        deps = outgoing.get(before_id)
        if deps is None or after_id in deps:
            return
        deps.add(after_id)
        incoming[after_id] += 1

    for event in bucket:
        if event["kind"] in ("intent_concluded", "external_feedback", "project_completed") and event["intent_id"]:
            add_dependency(declare_id_by_intent.get(event["intent_id"]), event["id"])
        for fact_id in event["source_fact_ids"]:
            add_dependency(produce_id_by_fact.get(fact_id), event["id"])

    event_by_id = {event["id"]: event for event in bucket}
    ready = sorted((e for e in bucket if incoming[e["id"]] == 0), key=lambda e: e["id"])
    ordered: list[dict] = []
    while ready:
        event = ready.pop(0)
        ordered.append(event)
        for next_id in outgoing[event["id"]]:
            incoming[next_id] -= 1
            if incoming[next_id] == 0:
                ready.append(event_by_id[next_id])
                ready.sort(key=lambda e: e["id"])

    if len(ordered) == len(bucket):
        return ordered
    placed = {e["id"] for e in ordered}
    remaining = sorted((e for e in bucket if e["id"] not in placed), key=lambda e: e["id"])
    return [*ordered, *remaining]


def _order_timeline_events(events: list[dict]) -> list[dict]:
    chronological = sorted(events, key=lambda e: (e["timestamp"], e["id"]))
    resolved: list[dict] = []
    i = 0
    while i < len(chronological):
        j = i + 1
        while j < len(chronological) and chronological[j]["timestamp"] == chronological[i]["timestamp"]:
            j += 1
        resolved.extend(_resolve_timeline_bucket(chronological[i:j]))
        i = j
    return resolved


def _export_timeline(conn, project_id: str) -> str:
    proj, facts, hints, intents, sources_by_intent = _load_project_data(conn, project_id)

    facts_by_id = {f["id"]: f["description"] for f in facts}

    events: list[dict] = []

    def add_event(kind: str, timestamp: str | None, text: str, *, intent_id=None, produced_fact_id=None, source_fact_ids=None):
        events.append({
            "id": len(events),  # stable insertion order, also the tie-break key
            "kind": kind,
            "timestamp": timestamp or "",
            "text": text,
            "intent_id": intent_id,
            "produced_fact_id": produced_fact_id,
            "source_fact_ids": source_fact_ids or [],
        })

    origin_desc = facts_by_id.get("origin", "")
    goal_desc = facts_by_id.get("goal", "")
    ts = format_export_timestamp(proj["created_at"]) or ""
    add_event(
        "project_created",
        proj["created_at"],
        f"[{ts}] PROJECT CREATED\n  origin: {origin_desc}\n  goal: {goal_desc}",
    )

    for h in hints:
        ts = format_export_timestamp(h["created_at"]) or ""
        add_event("hint_added", h["created_at"], f"[{ts}] HINT by {h['creator']}\n  {h['content']}")

    for i in intents:
        src = sources_by_intent.get(i["id"], [])
        from_str = ", ".join(src)

        ts = format_export_timestamp(i["created_at"]) or ""
        meta = f"  from: {from_str}"
        if i["worker"] and not i["concluded_at"]:
            meta += f"\n  worker: {i['worker']} (in progress)"
        add_event(
            "intent_declared",
            i["created_at"],
            f"[{ts}] INTENT DECLARED {i['id']} by {i['creator']}\n{meta}\n  {i['description']}",
            intent_id=i["id"],
            source_fact_ids=list(src),
        )

        if not i["concluded_at"] or not i["to_fact_id"]:
            continue

        ts = format_export_timestamp(i["concluded_at"]) or ""
        actor = i["worker"] or i["creator"]

        if i["to_fact_id"] == "goal":
            add_event(
                "project_completed",
                i["concluded_at"],
                f"[{ts}] PROJECT COMPLETED by {actor}\n  via: {i['id']} from {from_str}",
                intent_id=i["id"],
                produced_fact_id="goal",
                source_fact_ids=list(src),
            )
        elif i["description"] == "external_feedback":
            # A reopen writes this concluded intent; the original goal edge is
            # gone, so this is the only timeline trace that the project was
            # completed once and then reopened.
            fact_desc = facts_by_id.get(i["to_fact_id"], "")
            add_event(
                "external_feedback",
                i["concluded_at"],
                f"[{ts}] PROJECT REOPENED (external feedback) by {actor}\n  from: {from_str}\n  produced: {i['to_fact_id']}\n  {fact_desc}",
                intent_id=i["id"],
                produced_fact_id=i["to_fact_id"],
                source_fact_ids=list(src),
            )
        else:
            fact_desc = facts_by_id.get(i["to_fact_id"], "")
            add_event(
                "intent_concluded",
                i["concluded_at"],
                f"[{ts}] INTENT CONCLUDED {i['id']} by {actor}\n  from: {from_str}\n  produced: {i['to_fact_id']}\n  {fact_desc}",
                intent_id=i["id"],
                produced_fact_id=i["to_fact_id"],
                source_fact_ids=list(src),
            )

    ordered = _order_timeline_events(events)
    return "\n\n".join(e["text"] for e in ordered) + "\n"


@router.get("/projects/{project_id}/export")
def export_project(project_id: str, format: str = "yaml"):
    if format not in ("yaml", "timeline"):
        raise HTTPException(400, "Supported formats: yaml, timeline")

    with get_conn() as conn:
        if format == "timeline":
            text = _export_timeline(conn, project_id)
        else:
            text = _export_yaml(conn, project_id)

        return Response(content=text, media_type="text/plain")
