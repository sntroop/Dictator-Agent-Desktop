"""Bounded public activity for one turn. No model reasoning or request bodies enter the timeline."""
from __future__ import annotations

import re

_CREDENTIAL = re.compile(r"(?i)(\b(?:bearer\s+|(?:api[_-]?key|api[_-]?hash|password|token|secret)\b[\"']?\s*[:=]\s*[\"']?))([^\s,;\"']+)")


def display_text(value, limit, redact):
    if not isinstance(value, str):
        return ""
    text = _CREDENTIAL.sub(r"\1•••", redact(value[:limit + 256])).strip()
    return text if len(text) <= limit else text[:limit] + "…"


def tool_details(data, redact):
    details = {}
    for key, limit in (("action", 120), ("target", 240), ("command", 3000), ("output", 4000)):
        if text := display_text(data.get(key), limit, redact):
            details[key] = text
    for key in ("exit_code", "duration_ms"):
        if type(data.get(key)) is int:
            details[key] = data[key]
    if data.get("failed") is True or details.get("exit_code", 0) != 0:
        details["status"] = "failed"
    return details


def update_steps(steps: list[dict], event: dict) -> None:
    if event.get("type") == "tool" and event.get("id"):
        for old in reversed(steps):
            if old.get("type") == "tool" and old.get("id") == event["id"]:
                old.update({k: v for k, v in event.items() if v != ""})
                return
    if not steps or steps[-1] != event:
        steps.append(dict(event))
        if len(steps) > 80:
            first = steps.pop(0)
            steps.pop(0)
            steps.insert(0, {"type": "omitted", "count": first.get("count", 1) + 1})


def finish_steps(steps: list[dict], stopped: bool = False) -> None:
    for step in steps:
        if step.get("type") == "tool" and step.get("status") == "running":
            step["status"] = "stopped" if stopped else "unconfirmed"
