"""Bounded, process-local observations of scheduler work, shared with the desktop UI."""
from __future__ import annotations

import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import RLock
from typing import Any


@dataclass
class Trace:
    active: int = 0
    events: deque = field(default_factory=lambda: deque(maxlen=18))
    preview: tuple = ()
    menus: deque = field(default_factory=lambda: deque(maxlen=24))


_current: ContextVar[tuple | None] = ContextVar("monitor_run", default=None)


class MonitorFeed:
    def __init__(self):
        self.lock = RLock()
        self.traces: OrderedDict[tuple, Trace] = OrderedDict()
        self.sessions: dict[str, tuple] = {}

    def snapshot(self, key: tuple) -> tuple:
        with self.lock:
            trace = self.traces.get(key)
            return (trace.active, tuple(trace.events), trace.preview) if trace else (0, (), ())

    def menus(self, key: tuple) -> tuple:
        with self.lock:
            trace = self.traces.get(key)
            return tuple(trace.menus) if trace else ()

    def telegram(self, key: tuple, action: str, target: str, result: Any) -> None:
        with self.lock:
            trace = self.traces.get(key)
            if trace is None or not trace.active:
                return
            detail = str(target or "")[:150]
            if action == "press_button" and isinstance(result, dict):
                action = "press_button" if result.get("pressed") else "inspect_button"
                detail = " · ".join(filter(None, (detail, str(result.get("button") or "")[:70])))
            trace.events.append((time.time(), "telegram", str(action)[:80], detail))
            if action not in ("read_messages", "get_messages") or not isinstance(result, dict):
                return
            chat = result.get("chat")
            title = (chat.get("username") or chat.get("title")) if isinstance(chat, dict) else ""
            messages = result.get("messages")
            if not isinstance(messages, list):
                return
            msg = next((m for m in messages if isinstance(m, dict) and not (m.get("outgoing") or m.get("out"))), {})
            rows = msg.get("buttons")
            buttons = tuple(tuple(str(b)[:70] for b in row[:4]) for row in rows[:6]
                            if isinstance(row, list)) if isinstance(rows, list) else ()
            trace.preview = (time.time(), str(target)[:150], str(title or "")[:100],
                             str(msg.get("text") or "")[:700], buttons)
            if msg and (buttons or trace.preview[3]):
                # A bot can edit the same message as you visit different menu pages.
                previous = next((p for p in trace.menus if p[1:] == trace.preview[1:]), None)
                if previous:
                    trace.menus.remove(previous)
                trace.menus.appendleft(trace.preview)


@contextmanager
def tracking(runner, group: str, number: int):
    feed = getattr(runner, "monitor_feed", None)
    if feed is None:
        yield
        return
    key = group, number
    with feed.lock:
        trace = feed.traces.setdefault(key, Trace())
        feed.traces.move_to_end(key)
        if len(feed.traces) > 256:
            victim = next((k for k, t in feed.traces.items() if k != key and not t.active), None)
            if victim is not None:
                del feed.traces[victim]
        trace.active += 1
        trace.events.append((time.time(), "start", "", ""))
    token = _current.set((feed, key))
    try:
        yield
    finally:
        _current.reset(token)
        with feed.lock:
            trace.active -= 1
            trace.events.append((time.time(), "end", "", ""))


def event(kind: str, text: str = "", detail: str = "") -> None:
    run = _current.get()
    if run:
        feed, key = run
        with feed.lock:
            feed.traces[key].events.append((time.time(), kind, str(text)[:180], str(detail)[:150]))


def telegram_read(target: str, result: Any) -> None:
    run = _current.get()
    if run:
        run[0].telegram(run[1], "read_messages", target, result)


def bind_session(session: str):
    run = _current.get()
    if run:
        with run[0].lock:
            run[0].sessions[session] = run
    return run


def release_session(session: str, run) -> None:
    if run:
        with run[0].lock:
            if run[0].sessions.get(session) is run:
                del run[0].sessions[session]
