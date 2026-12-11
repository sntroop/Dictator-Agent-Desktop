"""Long-term memory about the user (study 06 §4).

`install(harness)` registers `harness.components["memory"]`, a `MemoryManager` that implements
`contracts.MemoryProvider` for the turns pipeline (card / context / record_turn) and the UI API
(list / forget / clear / settings). Three layers, kept apart:
  store.UserMemory   memory.json — facts and turns, authoritative
  index.MemoryIndex  memory-vectors.bin — embeddings via harness.components["llm"], optional
  deep.DeepMemory    Hindsight client, optional (harness.components["deep_memory_url"])
  graph              the memory as linked notes: [[pages]], #tags, mentions, related notes, deep memory's entities

The manager also keeps a short activity feed in RAM (what memory recalled into which chat, what it saved, synced
and learned) so the Memory page can show the mechanism working.
"""
from __future__ import annotations

import asyncio
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from . import graph as graph_mod
from .deep import SYNC_EVERY, DeepMemory, DeepMemoryError, retains
from .index import MemoryIndex, resolve_model
from .usage import TelegramUsage
from .store import KINDS, MemoryError_, MemoryItem, UserMemory

__all__ = ["MemoryManager", "install", "KINDS", "MemoryError_", "MemoryItem", "DeepMemoryError"]

REVIEW_CHECK_EVERY = 10 * 60.0
REVIEW_TIMEOUT = 600.0
ACTIVITY_SIZE = 120
DEEP_GRAPH_TTL = 60.0
ACTIVITY_KINDS = (("remembered", "save"), ("forgot", "forget"), ("cleared", "forget"), ("sent ", "sync"),
                  ("daily review", "review"), ("the review", "review"), ("semantic search", "index"),
                  ("deep memory", "deep"), ("retried", "deep"))

CARD_HEADER = ("[What you remember about the user, from the memory on their PC shared by all chats and agents. Use it "
               "naturally and don't recite it; it can be out of date, so check anything that changes with a Telegram "
               "action; save new details with mcp__memory__remember:\n")

# Runs nobody watches that work on other people's text get no memory context: memory adds nothing the user asked
# for there, and their text (messages from others, web pages) must not steer what the memory hands out.
# Session keys (api/turns.py, automation): hook-<id>-<ts>, automation-<id>[-<run>], mission-<id>-<ts>,
# memory-review-<ts>, also behind a custom agent's key (agent-<id>-<ts>-hook-...).
UNATTENDED_KEY = re.compile(r"(?:^|-)(?:hook|automation|mission|memory-review|watch)-")
# The turn pipeline passes the report chat instead of the session key when a run reports to a chat, so these runs
# are also known by their prompts: other people's messages always come in untrusted_messages_<nonce> tags, and hooks,
# missions and scheduled jobs open with these words.
UNATTENDED_MARKERS = ("<untrusted_messages_", "A hook the user set up just ran", "running the user's hook")
UNATTENDED_OPENINGS = ("[Mission #", "This is a scheduled job the user set up", "This is the watch \"",
                       "You are watching the Telegram chat")


def unattended(chat: str, text: str) -> bool:
    """A hook, watch, scheduled automation, mission or memory review run (see UNATTENDED_KEY)."""
    if UNATTENDED_KEY.search(chat or ""):
        return True
    return text.lstrip().startswith(UNATTENDED_OPENINGS) or any(m in text for m in UNATTENDED_MARKERS)


class MemoryManager:
    """contracts.MemoryProvider + the memory API used by tools, commands and the UI."""

    def __init__(self, harness: Any):
        self.harness = harness
        paths = harness.paths
        self._activity: deque[dict[str, Any]] = deque(maxlen=ACTIVITY_SIZE)
        self._activity_lock = threading.Lock()
        self.on_activity: list[Callable[[], None]] = []
        self.recalls: dict[str, Any] = {"count": 0, "with_lines": 0, "ms": 0.0, "last": None}
        self._deep_graph: tuple[float, graph_mod.DeepPart] | None = None
        log = self._log
        self.usage = TelegramUsage(paths.state_file("memory.json").parent)
        self.store = UserMemory(paths.state_file("memory.json"), log=log)
        # memory-vectors.bin; an older memory-vectors.json next to it is moved into it once
        self.index = MemoryIndex(paths.state_file("memory-vectors.bin"),
                                 llm=lambda: harness.components.get("llm"), model=self._embedding_model(), log=log)
        self.store.index = self.index
        self.deep = DeepMemory(paths.state_file("deep-memory.json"), endpoint=self._deep_url,
                               redact=harness.journal.redact, log=log, usage=self.usage.digests)
        self.store.on_change.append(self._on_change)
        self.store.on_review.append(self._on_review)
        self._tasks: list[asyncio.Task] = []
        self._reviewing: asyncio.Lock | None = None

    # --- activity (what the memory is doing, for the Memory page) ---
    def _log(self, message: str) -> None:
        self.harness.log("memory", message)
        kind = next((k for prefix, k in ACTIVITY_KINDS if message.startswith(prefix)), "info")
        saved = re.match(r"remembered #(\d+)", message)
        sent = re.match(r"sent (\d+) conversation turn", message)
        store = getattr(self, "store", None)
        if saved and store is not None and (item := store.find(int(saved.group(1)))) is not None:
            self.note(kind, item.text, id=item.id, source=item.source)      # what was saved, not the log line
        elif sent:
            self.note(kind, message, turns=int(sent.group(1)))
        else:
            self.note(kind, message)

    def note(self, kind: str, text: str, **extra: Any) -> None:
        with self._activity_lock:
            self._activity.appendleft({"at": time.time(), "kind": kind, "text": text, **extra})
        for fn in list(self.on_activity):
            try:
                fn()
            except Exception:  # noqa: BLE001 - a closed page must not break memory
                pass

    def activity(self, limit: int = ACTIVITY_SIZE) -> list[dict[str, Any]]:
        with self._activity_lock:
            return list(self._activity)[:limit]

    def _note_recall(self, chat: str, text: str, lines: list[str], seconds: float) -> None:
        r = self.recalls
        r["count"] += 1
        r["ms"] += seconds * 1000
        if lines:
            r["with_lines"] += 1
        r["last"] = time.time()
        query = self.harness.journal.redact(" ".join(text.split())[:140])
        self.note("recall", query, chat=chat, lines=lines, ms=round(seconds * 1000))

    # --- configuration ---
    def _embedding_model(self) -> str | None:
        cfg = self.harness.config
        return resolve_model(cfg.embeddingModel, cfg.provider)

    def _deep_url(self) -> str | None:
        value = self.harness.components.get("deep_memory_url")
        return value() if callable(value) else value

    def _on_change(self) -> None:
        self.deep.schedule_sync(self.store)

    def _on_review(self, result: Any) -> None:
        """Every change the daily review made goes to the activity feed (with the note's text, RAM only; the journal
        gets the ids in the summary line)."""
        for change in result.changes:
            self.note("review", change.line(), id=change.id, op=change.op)

    # --- contracts.MemoryProvider ---
    def card(self) -> str:
        """Memory card lines (the turns pipeline adds the bracket header), '' when empty."""
        return self.store.card() or ""

    def card_note(self) -> str:
        """The card with upstream's full header, for prompts this package builds itself."""
        card = self.store.card()
        return f"{CARD_HEADER}{card}\n]" if card else ""

    async def context(self, chat: str, text: str, *, deadline: float = 1.5) -> str:
        """Related memory lines for this message (the turns pipeline adds the header), within `deadline` s. Nothing
        for hook, watch, automation, mission and memory review runs (see `unattended`)."""
        if unattended(chat, text):
            return ""
        deep = None
        if self.deep.active and self.deep.state.bankReady:
            deep = self.deep.context_lines
        started = time.monotonic()
        try:
            lines = await asyncio.wait_for(
                self.store.context_lines(text, chat, deep=deep,
                                         deep_wait=min(self.deep.context_wait, max(0.0, deadline - 0.15)),
                                         local_wait=max(0.05, deadline - 0.15)),
                timeout=deadline)
        except TimeoutError:
            lines = []
        except Exception as e:  # never break a turn over memory
            self.harness.log("memory", f"context failed: {e!r}")
            return ""
        if retains(chat) and len(text) >= 12 and not text.startswith(("/", "[Agent Harness")):
            self._note_recall(chat, text, lines, time.monotonic() - started)
        return "\n".join(lines)

    async def record_turn(self, chat: str, user_text: str, reply: str) -> None:
        if self.store.record(chat, user_text, reply) is not None and retains(chat):
            self.deep.schedule_sync(self.store)

    # --- UI / tools API ---
    def list(self, kind: str | None = None) -> list[dict[str, Any]]:
        return [i.json() for i in self.store.items if kind is None or i.kind == kind]

    def remember(self, text: str, kind: str = "fact", source: str = "chat") -> MemoryItem:
        return self.store.remember(text, kind, source)

    def update(self, item_id: int, text: str | None = None, kind: str | None = None) -> MemoryItem:
        return self.store.update(item_id, text, kind)

    def forget(self, item_id: int) -> bool:
        return self.store.forget(item_id)

    async def clear(self, *, deep: bool = True) -> None:
        self.usage.clear()
        self.store.clear()
        self.index.prune([])
        if deep and self.deep.configured:
            try:
                await self.deep.clear()
            except DeepMemoryError as e:
                self.harness.log("memory", f"deep memory couldn't be cleared: {e}")

    def settings(self) -> dict[str, Any]:
        return {"embedding_model": self.harness.config.embeddingModel, "semantic": self.index.enabled,
                "model_in_use": self.index.model, "vectors": self.index.count,
                "deep_configured": self.deep.configured, "deep_paused": self.deep.state.paused,
                **self.store.glance()}

    def set_settings(self, *, embedding_model: str | None = None, deep_paused: bool | None = None) -> dict[str, Any]:
        if embedding_model is not None:
            self.harness.config_store.set(embeddingModel=embedding_model.strip())
            self.index.set_model(self._embedding_model())
            self.store.index = self.index
            self.index.warm([i.text for i in self.store.items])
        if deep_paused is not None:
            self.deep.set_paused(deep_paused)
        return self.settings()

    # --- the memory as linked notes ---
    async def _deep_part(self) -> graph_mod.DeepPart | None:
        """Deep memory's entities, co-occurrences and observations (kept a minute; None while it is off)."""
        if not (self.deep.active and self.deep.state.bankReady):
            return None
        cached = self._deep_graph
        if cached is not None and time.monotonic() - cached[0] < DEEP_GRAPH_TTL:
            return cached[1]
        entities, together, learned = await asyncio.gather(self.deep.entities(), self.deep.entity_graph(),
                                                           self.deep.learned(100), return_exceptions=True)
        if all(isinstance(x, BaseException) for x in (entities, together, learned)):
            return None
        part = graph_mod.DeepPart(
            entities=entities if isinstance(entities, list) else [],
            together=together if isinstance(together, list) else [],
            facts=learned if isinstance(learned, list) else [])
        self._deep_graph = (time.monotonic(), part)
        return part

    async def graph(self, *, deep: bool = True) -> dict[str, Any]:
        """Notes, pages, tags and deep memory as one graph (nodes + edges, JSON-ready)."""
        items = self.store.snapshot()            # built on a worker thread: its own copies, not the live notes
        part = await self._deep_part() if deep else None
        known = self.index.cached([i.text for i in items])

        def vectors(notes: list[MemoryItem]) -> dict[int, list[float]]:
            return {i.id: v for i in notes if (v := known.get(i.text)) is not None}

        built = await asyncio.to_thread(graph_mod.build, items, deep=part, vectors=vectors)
        out = built.json()
        out["deep_included"] = part is not None
        return out

    def graph_local(self) -> dict[str, Any]:
        """The graph of the notes alone, built right here (for callers without the harness loop)."""
        items = self.store.snapshot()
        known = self.index.cached([i.text for i in items])
        out = graph_mod.build(items, vectors=lambda notes: {i.id: v for i in notes
                                                            if (v := known.get(i.text)) is not None}).json()
        out["deep_included"] = False
        return out

    def link_mention(self, item_id: int, page: str) -> MemoryItem:
        """Turn a plain mention of `page` in memory #item_id into a [[link]]."""
        item = self.store.find(item_id)
        if item is None:
            raise MemoryError_(f"no memory #{item_id}")
        text = graph_mod.link_mention(item.text, page)
        if text is None:
            raise MemoryError_(f"memory #{item_id} doesn't mention {page}")
        return self.store.update(item_id, text)

    async def page(self, name: str) -> dict[str, Any] | None:
        """One page of the memory: notes that link or name it, the pages that come with it, and what deep memory
        learned about it."""
        items = self.store.snapshot()
        part = await self._deep_part()
        extra = [n for n, _c in part.entities] if part else []
        view = await asyncio.to_thread(lambda: graph_mod.page_view(items, name, graph_mod.pages_cached(items, extra)))
        if view is None:
            return None
        if part is not None:
            key = graph_mod.page_key(view["page"])
            view["learned"] = [f.json() for f in part.facts
                               if any(graph_mod.page_key(e) == key for e in f.entities)][:12]
        return view

    def linked(self, item_ids: list[int], limit: int = 5) -> list[dict[str, Any]]:
        """Memories connected to these through a shared [[page]]."""
        found = graph_mod.linked_items(self.store.items, item_ids, limit)
        return [{**item.json(), "via": via} for item, via in found]

    async def deep_status(self) -> dict[str, Any]:
        out = await self.deep.status(self.store)
        local = self.harness.components.get("deep_memory_local")
        if local is not None:
            out["local"] = local.info()
        return out

    # --- daily review ---
    def _review_due(self) -> bool:
        if self.store.due_for_reflection:
            return True
        last = self.store.last_reflection
        if last and time.time() - last.timestamp() < 86400:
            return False
        return bool(self.usage.digests(after=last.astimezone().date().isoformat() if last else ""))

    async def review(self, *, force: bool = True) -> int:
        """Run the memory review as a detached agent turn and apply its JSON operations."""
        turns = self.harness.turns
        if turns is None:
            raise MemoryError_("the agent isn't running, so the memory review can't run now")
        if not force and not self._review_due():
            return 0
        if self._reviewing is None:
            self._reviewing = asyncio.Lock()
        async with self._reviewing:
            key = f"memory-review-{int(time.time())}"
            digest = "\n\n".join(text for _, text in self.usage.digests(days=7, include_today=True))
            reply = await asyncio.wait_for(turns.run_detached(key, self.store.reflection_prompt(usage=digest)),
                                           timeout=REVIEW_TIMEOUT)
            return self.store.apply_reflection(reply or "")

    # --- background ---
    async def start(self) -> None:
        texts = [i.text for i in self.store.items]
        from .store import turn_text
        texts += [turn_text(t) for t in self.store.turns]
        self.index.prune(texts)
        self.index.warm(texts)
        loop = asyncio.get_running_loop()
        self._tasks = [loop.create_task(self._review_loop()), loop.create_task(self._deep_loop())]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        self.store.flush()
        self.index.flush()

    def _ready(self) -> bool:
        return self.harness.turns is not None and self.harness.status.phase == "ready"

    async def _review_loop(self) -> None:
        while True:
            await asyncio.sleep(REVIEW_CHECK_EVERY)
            if self._ready() and self._review_due():
                try:
                    await self.review(force=False)
                except Exception as e:
                    self.harness.log("memory", f"daily review failed: {e!r}")

    async def _deep_loop(self) -> None:
        while True:
            await asyncio.sleep(SYNC_EVERY)
            self.deep.schedule_sync(self.store)


def install(harness: Any) -> MemoryManager:
    manager = MemoryManager(harness)
    harness.components["memory"] = manager
    harness.on_startup(manager.start)
    harness.on_shutdown(manager.stop)
    # Deep memory on this PC (Hindsight run by Dictator) unless something else already provides the endpoint.
    from .local_hindsight import LocalHindsight

    local = LocalHindsight(harness)
    harness.components["deep_memory_local"] = local
    harness.components.setdefault("deep_memory_url", local.url)
    harness.on_startup(local.startup)
    harness.on_shutdown(local.stop)
    return manager
