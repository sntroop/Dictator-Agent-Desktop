"""sessions.json: chat -> Hermes session id (port of AgentSessions).

Session keys follow upstream: `telegram-chat-<chat>` for chats, `<agent.chatKey>` for custom agents, and
`background-task-…`, `mission-…`, `hook-…`, `agent-…` for detached runs. A change of the tool catalog
("generation") resets every session, as upstream.

Keys made for one detached run and never used again (`hook-<id>-<ts>`, `mission-<id>-<epoch>`,
`automation-<id>-<run>`, `memory-review-<ts>`, also behind a custom agent's session key) are kept in memory only:
writing them would grow the file by one entry per run, forever. Background tasks keep theirs on disk (an
interrupted task resumes its session after a restart), but only the newest MAX_TASK_SESSIONS. A session id that
hasn't changed is not written again; an older file's one-shot keys go with the next write.
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

from ..core.jsonstore import JsonStore

ONE_SHOT = re.compile(r"(?:^|-)(?:(?:hook|mission|automation)-\d+-\d+|memory-review-\d+)$")
TASK = re.compile(r"(?:^|-)background-task-(\d+)-(\d+)(?:-\d+)?$")
MAX_ONE_SHOT = 200          # in memory: the runs going on now and just finished
MAX_TASK_SESSIONS = 100     # on disk: background tasks (50 are kept in tasks.json)


def chat_session_key(chat: str, agent: str | None = None) -> str:
    if re.fullmatch(r"agent-\d+-\d+", chat):
        return chat
    return f"agent-{agent}-chat-{chat}" if agent else f"telegram-chat-{chat}"


def one_shot(key: str) -> bool:
    """A key for a single detached run: its session is never continued, so it isn't worth a line on disk."""
    return bool(ONE_SHOT.search(key) or re.fullmatch(r"telegram-chat-temp-[a-f0-9]{32}", key))


def _pruned(sessions: dict[str, str]) -> bool:
    """Drop one-shot keys and all but the newest background-task keys, in place. Returns whether it changed."""
    changed = False
    for key in [k for k in sessions if one_shot(k)]:
        del sessions[key]
        changed = True
    tasks = []
    for key in sessions:
        found = TASK.search(key)
        if found:
            tasks.append(((int(found.group(2)), int(found.group(1))), key))
    if len(tasks) > MAX_TASK_SESSIONS:
        for _, key in sorted(tasks)[: len(tasks) - MAX_TASK_SESSIONS]:
            del sessions[key]
        changed = True
    return changed


class AgentSessions:
    def __init__(self, path: Path):
        self.store = JsonStore(path, lambda: {"generation": "", "sessions": {}})
        self._passing: dict[str, str] = {}    # one-shot key -> session id (memory only)

    def _data(self) -> dict:
        v = self.store.value
        if not isinstance(v, dict) or not isinstance(v.get("sessions"), dict):
            v = {"generation": "", "sessions": {}}
            self.store.replace(v)
        return v

    @staticmethod
    def persistent(key: str) -> bool:
        """Whether set/drop for this key write the file (callers on the event loop do those writes off it)."""
        return not one_shot(key)

    def get(self, key: str) -> str | None:
        if one_shot(key):
            return self._passing.get(key)
        return self._data()["sessions"].get(key)

    def new_id(self) -> str:
        return f"dictator-{uuid.uuid4()}"

    def set(self, key: str, session_id: str) -> None:
        if one_shot(key):
            self._passing.pop(key, None)
            self._passing[key] = session_id
            while len(self._passing) > MAX_ONE_SHOT:
                self._passing.pop(next(iter(self._passing)))
            return
        if self._data()["sessions"].get(key) == session_id:
            return

        def change(d: dict) -> None:
            d["sessions"][key] = session_id
            _pruned(d["sessions"])
        self.store.update(change)

    def drop(self, key: str) -> str | None:
        if one_shot(key):
            return self._passing.pop(key, None)
        old = self.get(key)
        if old is not None:
            def change(d: dict) -> None:
                d["sessions"].pop(key, None)
                _pruned(d["sessions"])
            self.store.update(change)
        return old

    def align_project(self, key: str, scope: str) -> None:
        """A resumed model session may contain excerpts from a previous project membership."""
        if self._data().get("project_scopes", {}).get(key, "") == scope:
            return

        def change(data: dict) -> None:
            data["sessions"].pop(key, None)
            scopes = data.setdefault("project_scopes", {})
            if scope:
                scopes[key] = scope
            else:
                scopes.pop(key, None)
        self.store.update(change)

    def ensure_generation(self, generation: str) -> bool:
        """Reset every session when the tool catalog changed. Returns True if it reset."""
        if self._data().get("generation") == generation:
            return False
        self._passing.clear()
        self.store.replace({"generation": generation, "sessions": {}})
        return True

    def clear(self) -> None:
        self._passing.clear()
        self.store.replace({"generation": self._data().get("generation", ""), "sessions": {}})
