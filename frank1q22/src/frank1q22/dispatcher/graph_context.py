"""Focused graph context for explore workers.

An explore worker is assigned exactly one intent. It does not need the entire
project graph; it needs the causal lineage of its own intent plus the current
exploration frontier. For large graphs, feeding the whole snapshot wastes
tokens and dilutes attention. This module builds a relevance- and
recency-selected subgraph that mirrors the server YAML export format.

reason (global planning) intentionally keeps the full graph and is not routed
through this module.
"""

from __future__ import annotations

import yaml

from frank1q22.server.models import Intent, ProjectDetail

SPECIAL_FACT_IDS = ("origin", "goal")


def build_focused_graph_yaml(
    project: ProjectDetail,
    *,
    focus_intent: Intent | None,
    max_facts: int,
    recent_facts: int,
) -> str:
    """Render a YAML snapshot focused on ``focus_intent``.

    When the project has no more than ``max_facts`` facts the full graph is
    rendered, so small projects behave exactly as before. Larger graphs are
    trimmed to: origin/goal, the lineage of the focus intent, the frontier
    (sources of every open intent), and the most recent facts, up to the
    budget. Omitted concluded steps are summarized in a ``note`` field so the
    worker knows the view is partial.
    """
    facts_by_id = {fact.id: fact.description for fact in project.facts}
    all_fact_ids = list(facts_by_id)

    if len(all_fact_ids) <= max_facts:
        selected = set(all_fact_ids)
        pruned = False
    else:
        selected = _select_fact_ids(
            project,
            focus_intent=focus_intent,
            max_facts=max_facts,
            recent_facts=recent_facts,
        )
        pruned = len(selected) < len(all_fact_ids)

    return _render_yaml(project, selected, pruned=pruned)


def _select_fact_ids(
    project: ProjectDetail,
    *,
    focus_intent: Intent | None,
    max_facts: int,
    recent_facts: int,
) -> set[str]:
    facts_by_id = {fact.id: fact.description for fact in project.facts}
    produced_by = {
        intent.to: intent for intent in project.intents if intent.to is not None
    }

    # Mandatory facts: never dropped even if they exceed the budget.
    mandatory: set[str] = {fid for fid in SPECIAL_FACT_IDS if fid in facts_by_id}
    if focus_intent is not None:
        mandatory |= _lineage(focus_intent.from_, produced_by, facts_by_id)
    for intent in project.intents:
        if intent.to is None:  # open intent: keep its frontier sources
            mandatory |= {fid for fid in intent.from_ if fid in facts_by_id}

    selected = set(mandatory)

    # Fill the remaining budget with the most recent facts.
    remaining = max(0, max_facts - len(selected))
    if remaining and recent_facts:
        ordered_recent = sorted(
            (fid for fid in facts_by_id if fid not in selected),
            key=_fact_order_key,
            reverse=True,
        )
        for fid in ordered_recent[: min(remaining, recent_facts)]:
            selected.add(fid)

    return selected


def _lineage(
    start: list[str],
    produced_by: dict[str, Intent],
    facts_by_id: dict[str, str],
) -> set[str]:
    """Walk concluded intents backwards to collect ancestor facts."""
    collected: set[str] = set()
    stack = [fid for fid in start if fid in facts_by_id]
    while stack:
        fid = stack.pop()
        if fid in collected:
            continue
        collected.add(fid)
        producer = produced_by.get(fid)
        if producer is None:
            continue
        for source in producer.from_:
            if source in facts_by_id and source not in collected:
                stack.append(source)
    return collected


def _render_yaml(project: ProjectDetail, selected: set[str], *, pruned: bool) -> str:
    facts_by_id = {fact.id: fact.description for fact in project.facts}
    origin_desc = facts_by_id.get("origin", "")
    goal_desc = facts_by_id.get("goal", "")

    data: dict = {
        "project": {
            "title": project.project.title,
            "origin": origin_desc,
            "goal": goal_desc,
        }
    }

    omitted_concluded = 0
    intent_list: list[dict] = []
    for intent in project.intents:
        is_open = intent.to is None
        sources_in = all(src in selected for src in intent.from_)
        target_in = is_open or intent.to in selected
        # Always keep open intents (the frontier); keep concluded edges only
        # when both endpoints survived selection so the graph stays consistent.
        if not is_open and not (sources_in and target_in):
            omitted_concluded += 1
            continue
        intent_list.append(
            {
                "from": list(intent.from_),
                "to": intent.to,
                "description": intent.description,
                "creator": intent.creator,
                "worker": intent.worker,
                "created_at": intent.created_at,
                "concluded_at": intent.concluded_at,
            }
        )

    if pruned:
        shown = len([fid for fid in facts_by_id if fid in selected])
        note = (
            f"focused view: showing {shown} of {len(facts_by_id)} facts selected by "
            f"relevance to the current intent and recency"
        )
        if omitted_concluded:
            note += f"; {omitted_concluded} earlier concluded step(s) omitted"
        note += ". Use a reason step if you need the full graph."
        data["note"] = note

    if project.hints:
        data["hints"] = [
            {
                "content": hint.content,
                "creator": hint.creator,
                "created_at": hint.created_at,
            }
            for hint in project.hints
        ]

    data["facts"] = [
        _fact_entry(fact)
        for fact in _ordered_facts(project)
        if fact.id in selected
    ]

    if intent_list:
        data["intents"] = intent_list

    return yaml.dump(data, allow_unicode=True, default_flow_style=False, sort_keys=False)


def _fact_entry(fact) -> dict:
    entry: dict = {"id": fact.id, "description": fact.description}
    fact_type = getattr(fact, "type", None)
    if fact_type:
        entry["type"] = fact_type
    if getattr(fact, "verified", False):
        entry["verified"] = True
    artifacts = getattr(fact, "artifacts", None)
    if artifacts:
        entry["artifacts"] = list(artifacts)
    return entry


def _ordered_facts(project: ProjectDetail):
    return sorted(project.facts, key=lambda fact: _fact_order_key(fact.id))


def _fact_order_key(fact_id: str) -> tuple[int, int, str]:
    """Order: origin first, goal second, then facts by numeric id."""
    if fact_id == "origin":
        return (0, 0, "")
    if fact_id == "goal":
        return (1, 0, "")
    digits = "".join(ch for ch in fact_id if ch.isdigit())
    if digits:
        return (2, int(digits), fact_id)
    return (3, 0, fact_id)
