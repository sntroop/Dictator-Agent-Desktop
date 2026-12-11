"""The same live scheduler records for the desktop inspector and dashboard."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .hooks import TRANSFORMS


@dataclass(frozen=True)
class Monitor:
    key: tuple
    title: str
    kind: str
    state: str
    target: str
    next: str
    last: str
    result: str
    events: tuple
    preview: tuple
    runs: int


def records(harness) -> list[Monitor]:
    hub = harness.components.get("automation")
    if not hub:
        return []
    feed = hub.runner.monitor_feed
    rows = []
    accounts = harness.components.get("telegram_accounts")
    for group, store in (("automation", hub.automations.store), ("hook", hub.hooks.store), ("loop", hub.loops.store)):
        with store.lock:
            for m in store.items:
                if group == "hook" and m.event in TRANSFORMS:
                    continue
                key = (group, m.id)
                active, events, preview = feed.snapshot(key)
                kind = getattr(m, "kind", group)
                target = ", ".join(m.chats or []) if group == "hook" else getattr(m, "chat", "") or ""
                result = (getattr(m, "lastError", "") or getattr(m, "lastResult", "") or
                          getattr(m, "lastReply", "") or "")
                state = "listening" if group == "hook" else "waiting"
                if result.startswith(("Failed:", "Couldn't ", "The agent couldn't ", "Interrupted (")) or (
                        getattr(m, "lastError", None) or getattr(m, "failures", 0)):
                    state = "error"
                if accounts and kind == "watch":
                    prefix, sep, _ = target.partition(":")
                    account = next((a for a in accounts.members if a.known_id == prefix), None
                                   ) if sep and prefix.isdigit() else accounts.primary
                    if not account or not account.connected:
                        state = "tg_offline"
                if accounts and group == "hook" and m.event in ("message_received", "mention_received"):
                    if not any(a.connected for a in accounts.members):
                        state = "tg_offline"
                if not hub.runner.ready:
                    state = "offline"
                if getattr(m, "paused", False):
                    state = "paused"
                if active:
                    state = "running"
                rows.append(Monitor(key, m.title, kind, state, target, getattr(m, "nextRun", "") or "",
                                    m.lastRun or "", result[:1200], events, preview, m.runs))
    return rows


def stamp(value) -> str:
    if not value:
        return ""
    try:
        moment = (datetime.fromtimestamp(value).astimezone() if isinstance(value, (float, int))
                  else datetime.fromisoformat(value).astimezone())
    except (ValueError, OSError, OverflowError):
        return ""
    return moment.strftime("%H:%M:%S" if moment.date() == datetime.now().date() else "%d.%m %H:%M")
