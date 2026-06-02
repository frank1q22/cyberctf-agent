from __future__ import annotations

import json
import re
from typing import Any


FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*\n?(.*?)```", re.IGNORECASE | re.DOTALL)


def extract_json_object(text: str) -> dict[str, Any]:
    decoder = json.JSONDecoder()
    seen: set[str] = set()

    for candidate in _candidate_segments(text):
        segments = []
        for segment in _repair_candidates(candidate):
            segment = segment.strip()
            if segment and segment not in seen:
                seen.add(segment)
                segments.append(segment)

        for segment in segments:
            try:
                parsed = json.loads(segment)
            except json.JSONDecodeError:
                pass
            else:
                if isinstance(parsed, dict):
                    return parsed

        for segment in segments:
            starts = _object_start_positions(segment)
            first_start = starts[0] if starts else None
            for start in starts:
                try:
                    parsed, _end = decoder.raw_decode(segment[start:])
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict) and _looks_like_top_level_output(parsed, start == first_start):
                    return parsed

    raise ValueError("no JSON object found in output")


def _candidate_segments(text: str) -> list[str]:
    segments = [text.strip()]
    segments.extend(match.group(1).strip() for match in FENCED_BLOCK_RE.finditer(text))
    return segments


def _object_start_positions(text: str) -> list[int]:
    return [index for index, char in enumerate(text) if char == "{"]


def _looks_like_top_level_output(value: dict[str, Any], is_first_object: bool) -> bool:
    keys = set(value)
    if keys & {"accepted", "data", "fact", "complete", "intent", "intents"}:
        return True
    return is_first_object and keys == {"description"}


def _repair_candidates(text: str) -> list[str]:
    stripped = text.strip()
    repaired = _repair_unescaped_string_quotes(stripped)
    if repaired == stripped:
        return [stripped]
    return [stripped, repaired]


def _repair_unescaped_string_quotes(text: str) -> str:
    """Repair common LLM output where prose quotes inside strings are raw."""

    result: list[str] = []
    in_string = False
    escaped = False

    for index, char in enumerate(text):
        if not in_string:
            result.append(char)
            if char == '"':
                in_string = True
            continue

        if escaped:
            result.append(char)
            escaped = False
            continue

        if char == "\\":
            result.append(char)
            escaped = True
            continue

        if char == '"':
            next_char = _next_non_space(text, index + 1)
            if next_char is None or next_char in {":", ",", "}", "]"}:
                result.append(char)
                in_string = False
            else:
                result.append('\\"')
            continue

        result.append(char)

    return "".join(result)


def _next_non_space(text: str, start: int) -> str | None:
    for char in text[start:]:
        if not char.isspace():
            return char
    return None
