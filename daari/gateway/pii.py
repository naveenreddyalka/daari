"""Local PII scrubbing before frontier escalation (Trust PRD T5c).

Regex-based, applied only to the outbound L6 copy of a request — local
processing always sees the original text. A privacy differentiator no
cloud gateway can offer client-side.
"""

from __future__ import annotations

import json
import re
from typing import Any

from daari.gateway.content import rewrite_message_text
from daari.gateway.internal import Message

# Order matters: SSN and card before phone so digit runs aren't half-eaten.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("card", re.compile(r"\b(?:\d[ -]?){13,16}\b")),
    (
        "phone",
        re.compile(r"\b(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}\b"),
    ),
    ("ip", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
]


def scrub_pii(
    text: str, *, _seen: dict[str, str] | None = None
) -> tuple[str, dict[str, int]]:
    """Replace PII with typed placeholders. Returns (scrubbed, counts by type).

    Identical values map to the same placeholder so cross-references in the
    prompt stay coherent for the model.
    """
    seen = _seen if _seen is not None else {}
    counts: dict[str, int] = {}
    # Resume numbering from placeholders already assigned in earlier messages.
    per_type_next: dict[str, int] = {}
    for placeholder in seen.values():
        kind = placeholder.strip("<>").rsplit("-", 1)[0]
        index = int(placeholder.strip("<>").rsplit("-", 1)[1])
        per_type_next[kind] = max(per_type_next.get(kind, 0), index)

    scrubbed = text
    for kind, pattern in _PATTERNS:
        def _replace(match: re.Match[str], kind: str = kind) -> str:
            value = match.group(0)
            counts[kind] = counts.get(kind, 0) + 1
            if value not in seen:
                per_type_next[kind] = per_type_next.get(kind, 0) + 1
                seen[value] = f"<{kind}-{per_type_next[kind]}>"
            return seen[value]

        scrubbed = pattern.sub(_replace, scrubbed)
    return scrubbed, counts


def scrub_arguments(
    arguments: dict[str, Any], *, _seen: dict[str, str] | None = None
) -> tuple[dict[str, Any], dict[str, int]]:
    """Return a copy of tool arguments with PII scrubbed from every string value (#2783)."""
    seen = _seen if _seen is not None else {}
    totals: dict[str, int] = {}

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            scrubbed, counts = scrub_pii(value, _seen=seen)
            for kind, count in counts.items():
                totals[kind] = totals.get(kind, 0) + count
            return scrubbed
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [walk(item) for item in value]
        return value

    return walk(arguments), totals


def _add_counts(totals: dict[str, int], counts: dict[str, int]) -> None:
    for kind, count in counts.items():
        totals[kind] = totals.get(kind, 0) + count


def _scrub_tool_arguments(arguments: Any, seen: dict[str, str]) -> tuple[Any, dict[str, int]]:
    if isinstance(arguments, dict | list):
        return scrub_arguments(arguments, _seen=seen)
    if not isinstance(arguments, str) or not arguments:
        return arguments, {}
    try:
        parsed = json.loads(arguments)
    except (ValueError, RecursionError):
        return scrub_pii(arguments, _seen=seen)
    scrubbed, counts = scrub_arguments(parsed, _seen=seen)
    if not counts:
        return arguments, {}
    return json.dumps(scrubbed, ensure_ascii=False), counts


def scrub_messages(
    messages: list[Message], *, _seen: dict[str, str] | None = None
) -> tuple[list[Message], dict[str, int]]:
    """Scrub non-system messages; system prompts are the operator's own text."""
    seen = _seen if _seen is not None else {}
    totals: dict[str, int] = {}
    result: list[Message] = []
    for message in messages:
        if message.role == "system":
            result.append(message)
            continue
        counts: dict[str, int] = {}
        replay_counts: dict[str, int] = {}

        def counted(text: str, into: dict[str, int] = counts) -> str:
            scrubbed, found = scrub_pii(text, _seen=seen)
            _add_counts(into, found)
            return scrubbed

        def replayed(text: str, into: dict[str, int] = replay_counts) -> str:
            return counted(text, into)

        updated = rewrite_message_text(message, counted, rewrite_replay=replayed)
        for kind, count in replay_counts.items():
            counts[kind] = max(counts.get(kind, 0), count)
        if message.tool_calls:
            calls: list[Any] = []
            changed = False
            for call in message.tool_calls:
                function = call.get("function") if isinstance(call, dict) else None
                if isinstance(function, dict):
                    arguments, found = _scrub_tool_arguments(function.get("arguments"), seen)
                    if found:
                        _add_counts(counts, found)
                        call = {**call, "function": {**function, "arguments": arguments}}
                        changed = True
                calls.append(call)
            if changed:
                updated = updated.model_copy(update={"tool_calls": calls})
        _add_counts(totals, counts)
        result.append(updated)
    return result, totals
