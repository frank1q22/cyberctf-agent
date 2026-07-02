from __future__ import annotations

from typing import Any

from frank1q22.dispatcher.output_parser import extract_json_object


def parse_json_output(stdout: str) -> dict[str, Any]:
    return extract_json_object(stdout)


def _unwrap_wrapped_payload(payload: dict[str, Any]) -> tuple[bool | None, dict[str, Any] | None]:
    accepted = payload.get("accepted")
    if accepted is False:
        return False, None
    if accepted is True:
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ValueError("data must be an object")
        return True, data
    return None, None


def _is_dict(value: Any) -> bool:
    return isinstance(value, dict)


def _looks_like_reason_data(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    keys = set(payload)
    if keys == {"complete"}:
        complete = payload["complete"]
        return isinstance(complete, dict) and "from" in complete and "description" in complete
    if keys == {"intents"}:
        return isinstance(payload["intents"], list)
    if keys == {"intent"}:
        intent = payload["intent"]
        return isinstance(intent, dict) and "from" in intent and "description" in intent
    return False


def _looks_like_bootstrap_execute_data(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    keys = set(payload)
    if "fact" not in keys:
        return False
    if not keys <= {"fact", "complete", "attack_path"}:
        return False
    complete = payload.get("complete")
    return _is_dict(payload.get("fact")) and (complete is None or _is_dict(complete))


def _looks_like_bootstrap_conclude_data(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    keys = set(payload)
    if keys not in ({"fact"}, {"fact", "complete"}):
        return False
    return _is_dict(payload.get("fact"))


_EXPLORE_OPTIONAL_KEYS = {"type", "artifacts", "verified"}


def _looks_like_explore_data(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict):
        return False
    keys = set(payload)
    return "description" in keys and keys <= ({"description"} | _EXPLORE_OPTIONAL_KEYS)


def _extract_fact_meta(data: dict[str, Any]) -> dict[str, Any]:
    meta: dict[str, Any] = {"fact_type": None, "artifacts": [], "verified": False}
    raw_type = data.get("type")
    if isinstance(raw_type, str) and raw_type.strip():
        meta["fact_type"] = raw_type.strip().lower()
    raw_artifacts = data.get("artifacts")
    if isinstance(raw_artifacts, list):
        meta["artifacts"] = [item.strip() for item in raw_artifacts if isinstance(item, str) and item.strip()]
    meta["verified"] = bool(data.get("verified"))
    return meta


def extract_reason_plan(payload: dict[str, Any]) -> str | None:
    """Return the planner's optional free-text plan, if present.

    The reason contract is unchanged: ``plan`` is an optional sibling of
    ``intents``/``complete`` inside the wrapped ``data`` object (or at the top
    level for bare payloads). This reader never raises so plan persistence can
    never break the core reason flow.
    """
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    source = data if isinstance(data, dict) else payload
    plan = source.get("plan")
    if isinstance(plan, str) and plan.strip():
        return plan.strip()
    return None


def validate_reason_payload(
    payload: dict[str, Any], open_intents_empty: bool, max_intents: int,
) -> tuple[str, dict[str, Any] | list[dict[str, Any]] | None]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None
    if accepted is None:
        if not _looks_like_reason_data(payload):
            raise ValueError("accepted must be true or false")
        data = payload
    if not isinstance(data, dict):
        raise ValueError("accepted must be true or false")
    complete = data.get("complete")
    intents = data.get("intents")
    # backward compat: accept singular "intent" key from LLMs
    if intents is None:
        singular = data.get("intent")
        if isinstance(singular, dict):
            intents = [singular]
    if complete is not None:
        if intents is not None:
            raise ValueError("complete and intents cannot coexist")
        if not isinstance(complete, dict) or "from" not in complete or "description" not in complete:
            raise ValueError("invalid complete payload")
        return "complete", complete
    if intents is not None:
        if not isinstance(intents, list):
            raise ValueError("intents must be an array")
        for i, intent in enumerate(intents):
            if not isinstance(intent, dict) or "from" not in intent or "description" not in intent:
                raise ValueError(f"invalid intent at index {i}")
        if not intents and open_intents_empty:
            raise ValueError("intents must not be empty when open_intents is empty")
        intents = intents[:max_intents]
        if not intents:
            return "noop", None
        return "intents", intents
    if open_intents_empty:
        raise ValueError("intents is required when open_intents is empty")
    return "noop", None


def validate_bootstrap_execute_payload(payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None
    if accepted is None:
        if not _looks_like_bootstrap_execute_data(payload):
            raise ValueError("accepted must be true or false")
        data = payload
    if not isinstance(data, dict):
        raise ValueError("accepted must be true or false")

    fact = data.get("fact")
    if not isinstance(fact, dict):
        raise ValueError("fact is required")
    fact_description = fact.get("description")
    if not isinstance(fact_description, str) or not fact_description.strip():
        raise ValueError("fact.description is required")

    result: dict[str, Any] = {
        "fact_description": fact_description.strip(),
        "attack_path": _normalize_attack_path(data.get("attack_path")),
    }
    complete = data.get("complete")
    if complete is None:
        return "fact", result
    if not isinstance(complete, dict):
        raise ValueError("complete must be an object")
    complete_description = complete.get("description")
    if not isinstance(complete_description, str) or not complete_description.strip():
        raise ValueError("complete.description is required")
    result["complete_description"] = complete_description.strip()
    return "complete", result


def validate_bootstrap_conclude_payload(payload: dict[str, Any]) -> tuple[str, str | None]:
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None
    if accepted is None:
        if not _looks_like_bootstrap_conclude_data(payload):
            raise ValueError("accepted must be true or false")
        data = payload
    if not isinstance(data, dict):
        raise ValueError("accepted must be true or false")
    extra_keys = set(data) - {"fact", "complete", "attack_path"}
    if extra_keys:
        raise ValueError("unexpected keys in conclude payload")
    fact = data.get("fact")
    if not isinstance(fact, dict):
        raise ValueError("fact is required")
    fact_description = fact.get("description")
    if not isinstance(fact_description, str) or not fact_description.strip():
        raise ValueError("fact.description is required")
    return "fact", fact_description.strip()


def _normalize_attack_path(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("attack_path must be an array")
    steps: list[dict[str, str]] = []
    for index, item in enumerate(value, start=1):
        title = f"步骤 {index}"
        description: str | None = None
        if isinstance(item, str):
            description = item
        elif isinstance(item, dict):
            raw_title = item.get("title") or item.get("name") or item.get("step")
            if isinstance(raw_title, str) and raw_title.strip():
                title = raw_title.strip()
            raw_description = (
                item.get("description")
                or item.get("evidence")
                or item.get("detail")
                or item.get("summary")
            )
            if isinstance(raw_description, str):
                description = raw_description
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"attack_path[{index}] description is required")
        steps.append({"title": title, "description": description.strip()})
    return steps[:12]


def validate_explore_payload(payload: dict[str, Any]) -> tuple[str, str | None, dict[str, Any]]:
    empty_meta = {"fact_type": None, "artifacts": [], "verified": False}
    accepted, data = _unwrap_wrapped_payload(payload)
    if accepted is False:
        return "rejected", None, empty_meta
    if accepted is None:
        if not _looks_like_explore_data(payload):
            raise ValueError("accepted must be true or false")
        data = payload
    if not isinstance(data, dict):
        raise ValueError("accepted must be true or false")
    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("description is required")
    return "fact", description.strip(), _extract_fact_meta(data)
