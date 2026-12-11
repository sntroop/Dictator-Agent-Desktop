"""Deep Memory: an optional Hindsight server derived from memory.json (port of DeepMemory.swift, client side).

Upstream talks to Hindsight inside the VM over vsock 8888. Here the endpoint comes from
`harness.components["deep_memory_url"]` (a URL string, or a callable returning one or None), e.g.
http://127.0.0.1:8888 when Hindsight runs natively or is published by the container. Without an endpoint, or while
paused, deep memory is simply inactive: every call returns quickly and nothing is retained.

The bank is derived data: a 404 on it rebuilds it from the host memory (all turns and facts are re-sent).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import statistics
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from ..core.jsonstore import atomic_write_json, load_json
from .store import ConversationTurn, MemoryItem, UserMemory, iso, normalized

BANK = "telegram-user"
CONTEXT_TIMEOUT = 1.5
RECALL_TIMEOUT = 8.0
TOOL_RECALL_TIMEOUT = 15.0
REFLECT_TIMEOUT = 90.0
RECENT_RECALL_COUNT = 5
RECALLS_BEFORE_SKIPPING = 1
SLOW_RECALLS_BEFORE_PAUSE = 3
RECALL_PAUSE = 10 * 60.0
CONTEXT_MINIMUM_SCORE = 0.15
BATCH_TURNS = 4
FLUSH_AFTER = 10 * 60.0
MAXIMUM_ITEM_CHARACTERS = 12_000
ITEMS_PER_REQUEST = 10
SYNC_EVERY = 5 * 60.0
RETRY_CHECK_EVERY = 30 * 60.0
EVAL_CHAT_PREFIX = "-77777"

MISSION = ("Learn about the person who uses this Telegram app, so their AI assistant knows them better over time: "
           "who they are, the people in their life and how they relate, preferences and dislikes, routines and habits "
           "(when they do what), projects, plans, decisions and commitments. Messages from the assistant are "
           "context, not facts about the user. Never keep passwords, codes, keys, card or account numbers.")


class DeepMemoryError(Exception):
    pass


@dataclass
class DeepFact:
    text: str
    type: str = "world"
    date: dt.date | None = None
    entities: list[str] = field(default_factory=list)
    score: float | None = None

    def json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"text": self.text, "type": self.type}
        if self.date:
            out["date"] = self.date.isoformat()
        if self.entities:
            out["entities"] = self.entities
        return out


def retains(chat: str) -> bool:
    return not chat.startswith(EVAL_CHAT_PREFIX) and not chat.startswith("memory-review")


def _date(value: Any) -> dt.date | None:
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def facts_from(obj: dict[str, Any]) -> list[DeepFact]:
    out = []
    for item in obj.get("results") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
        score = scores.get("reranker", scores.get("final"))
        entities = []
        raw = item.get("entities") or []
        if isinstance(raw, str):                       # /memories/list: "Alice, Google"
            raw = [part.strip() for part in raw.split(",")]
        for entry in raw:
            if isinstance(entry, str) and entry.strip():
                entities.append(entry.strip())
            elif isinstance(entry, dict) and entry.get("canonical_name"):
                entities.append(str(entry["canonical_name"]))
        out.append(DeepFact(text=text, type=str(item.get("type") or "world"),
                            date=_date(item.get("occurred_start")) or _date(item.get("mentioned_at")),
                            entities=entities, score=float(score) if isinstance(score, (int, float)) else None))
    return out


def transcript(turns: list[ConversationTurn], redact: Callable[[str], str]) -> list[str]:
    blocks: list[str] = []
    current = ""
    for turn in turns:
        stamp = turn.at.strftime("%Y-%m-%d %H:%M")
        block = f"[{stamp}] User: {redact(turn.user[:3000])}\nAssistant: {redact(turn.reply[:1500])}\n\n"
        if current and len(current) + len(block) > MAXIMUM_ITEM_CHARACTERS:
            blocks.append(current)
            current = ""
        current += block
    if current:
        blocks.append(current)
    return blocks


def conversation_items(turns: list[ConversationTurn], redact: Callable[[str], str]) -> list[dict[str, Any]]:
    groups: dict[str, list[ConversationTurn]] = {}
    for turn in turns:
        groups.setdefault(f"chat-{turn.chat}-{turn.at.date().isoformat()}", []).append(turn)
    items = []
    for doc, group in groups.items():
        for part, content in enumerate(transcript(group, redact)):
            items.append({"content": content, "timestamp": group[0].date,
                          "context": "A conversation between the user and their AI assistant in Telegram",
                          "document_id": doc if part == 0 else f"{doc}-{part + 1}", "update_mode": "append",
                          "tags": ["conversation"]})
    return items


def fact_item(item: MemoryItem) -> dict[str, Any]:
    return {"content": f"About the user ({item.kind}): {item.text}", "timestamp": item.updated,
            "context": "A detail the user's assistant saved about them", "document_id": f"fact-{item.id}",
            "update_mode": "replace", "tags": ["fact", item.kind]}


@dataclass
class DeepState:
    turnsThrough: float | None = None
    facts: dict[str, float] = field(default_factory=dict)
    usageThrough: str | None = None
    retried: list[str] = field(default_factory=list)
    bankReady: bool = False
    lastSync: str | None = None
    lastError: str | None = None
    paused: bool = False
    recalls: list[float] = field(default_factory=list)


class DeepMemory:
    def __init__(self, state_path: Path | None, *, endpoint: Callable[[], str | None],
                 redact: Callable[[str], str] = lambda s: s, log: Callable[[str], None] = lambda _m: None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 usage: Callable[[str], list[tuple[str, str]]] | None = None):
        self.state_path = state_path
        self._usage = usage
        self._endpoint = endpoint
        self._redact = redact
        self._log = log
        self._transport = transport
        self._lock = threading.Lock()
        self.state = self._load()
        self._recent = list(self.state.recalls)
        self._slow = 0
        self._paused_until: float | None = None
        self._probing = False
        self._checked_bank = False
        self._checked_failures_at: float | None = None
        self._sync_task: asyncio.Task | None = None
        self.on_change: list[Callable[[], None]] = []

    def _load(self) -> DeepState:
        if self.state_path is None:
            return DeepState()
        raw = load_json(self.state_path, dict)
        if not isinstance(raw, dict):
            return DeepState()
        known = DeepState.__dataclass_fields__
        return DeepState(**{k: v for k, v in raw.items() if k in known})

    def _save(self) -> None:
        if self.state_path is not None:
            atomic_write_json(self.state_path, self.state.__dict__)

    # --- availability ---
    @property
    def url(self) -> str | None:
        try:
            value = self._endpoint()
        except Exception:
            return None
        return value.rstrip("/") if isinstance(value, str) and value.strip() else None

    @property
    def configured(self) -> bool:
        return self.url is not None

    @property
    def active(self) -> bool:
        return self.configured and not self.state.paused

    def set_paused(self, paused: bool) -> None:
        self.state.paused = paused
        self._save()
        self._log(f"deep memory {'paused' if paused else 'resumed'}")

    # --- HTTP ---
    @staticmethod
    def bank_path(suffix: str = "") -> str:
        return f"/v1/default/banks/{BANK}{suffix}"

    async def request(self, method: str, path: str, body: Any = None, *, timeout: float = 10.0) -> dict[str, Any]:
        url = self.url
        if url is None:
            raise DeepMemoryError("deep memory isn't set up")
        try:
            async with httpx.AsyncClient(base_url=url, timeout=timeout, transport=self._transport) as client:
                response = await client.request(method, path, json=body)
        except httpx.TimeoutException as e:
            raise DeepMemoryError("deep memory didn't answer in time") from e
        except httpx.HTTPError as e:
            raise DeepMemoryError(f"deep memory isn't running ({e.__class__.__name__})") from e
        if response.status_code >= 300:
            raise DeepMemoryError(f"deep memory failed ({response.status_code}): {response.text[:200]}")
        try:
            data = response.json() if response.content else {}
        except ValueError:
            data = {}
        return data if isinstance(data, dict) else {"value": data}

    async def is_running(self) -> bool:
        try:
            await self.request("GET", "/health/ready", timeout=2)
            return True
        except DeepMemoryError:
            return False

    # --- recall ---
    async def recall(self, query: str, budget: str = "mid", max_tokens: int = 2000,
                     timeout: float = 10.0) -> list[DeepFact]:
        trimmed = query.strip()[:1200]
        if not trimmed:
            return []
        body = {"query": trimmed, "budget": budget, "max_tokens": max_tokens,
                "types": ["observation", "world", "experience"], "query_timestamp": iso(dt.datetime.now(dt.UTC))}
        return facts_from(await self.request("POST", self.bank_path("/memories/recall"), body, timeout=timeout))

    async def reflect(self, question: str) -> str:
        body = {"query": question[:1200], "budget": "low", "max_tokens": 1500}
        obj = await self.request("POST", self.bank_path("/reflect"), body, timeout=REFLECT_TIMEOUT)
        text = str(obj.get("text") or "").strip()
        if not text:
            raise DeepMemoryError("deep memory had nothing to say about that")
        return text

    async def tool_recall(self, query: str, max_tokens: int) -> list[DeepFact]:
        started = time.monotonic()
        try:
            found = await self.recall(query, budget="low", max_tokens=max_tokens, timeout=TOOL_RECALL_TIMEOUT)
        except DeepMemoryError as e:
            self.note_recall(time.monotonic() - started, False, timed=False)
            if str(e) == "deep memory didn't answer in time":
                raise DeepMemoryError(f"deep memory didn't answer within {int(TOOL_RECALL_TIMEOUT)} s") from e
            raise
        self.note_recall(time.monotonic() - started, True, timed=False)
        return found

    @property
    def recall_paused_until(self) -> float | None:
        """Wall-clock epoch until which chats don't ask deep memory, or None."""
        if self._paused_until is None or time.monotonic() >= self._paused_until:
            return None
        return time.time() + (self._paused_until - time.monotonic())

    @property
    def context_wait(self) -> float:
        if len(self._recent) < RECALLS_BEFORE_SKIPPING:
            return CONTEXT_TIMEOUT
        return CONTEXT_TIMEOUT if statistics.median_high(self._recent) <= CONTEXT_TIMEOUT else 0.0

    def note_recall(self, seconds: float, succeeded: bool, timed: bool = True) -> None:
        message = None
        with self._lock:
            if succeeded and timed:
                self._recent = (self._recent + [seconds])[-RECENT_RECALL_COUNT:]
                self.state.recalls = [round(x, 1) for x in self._recent]
            if succeeded:
                if self._paused_until is not None:
                    message = f"deep memory recall works again ({seconds:.1f}s); using it in chats"
                self._slow = 0
                self._paused_until = None
            else:
                self._slow += 1
                if self._slow >= SLOW_RECALLS_BEFORE_PAUSE and (
                        self._paused_until is None or time.monotonic() >= self._paused_until):
                    self._paused_until = time.monotonic() + RECALL_PAUSE
                    message = (f"deep memory recall keeps failing ({seconds:.1f}s); chats stop asking it for "
                               f"{int(RECALL_PAUSE / 60)} minutes")
        if succeeded and timed:
            self._save()
        if message:
            self._log(message)

    async def _timed_recall(self, text: str) -> list[DeepFact] | None:
        started = time.monotonic()
        try:
            found = await self.recall(text, budget="low", max_tokens=600, timeout=RECALL_TIMEOUT)
        except DeepMemoryError:
            self.note_recall(time.monotonic() - started, False)
            return None
        self.note_recall(time.monotonic() - started, True)
        return found

    async def context_lines(self, text: str, known: list[str] | None = None) -> list[str]:
        if not self.active or not self.state.bankReady or len(text) < 12:
            return []
        if self._paused_until is not None and time.monotonic() < self._paused_until:
            if not self._probing:  # background probe; chats don't wait for it
                self._probing = True

                async def probe() -> None:
                    try:
                        await self._timed_recall(text)
                    finally:
                        self._probing = False
                asyncio.ensure_future(probe())
            return []
        found = await self._timed_recall(text)
        if not found:
            return []
        seen = {normalized(k) for k in known or []}
        lines = []
        for fact in found:
            if (fact.score if fact.score is not None else 1) < CONTEXT_MINIMUM_SCORE or normalized(fact.text) in seen:
                continue
            lines.append((f"- ({fact.date.isoformat()}) " if fact.date else "- ") + fact.text)
            if len(lines) >= 6:
                break
        return lines

    async def pending_operations(self) -> int | None:
        try:
            obj = await self.request("GET", self.bank_path("/operations?status=pending&limit=100"), timeout=2)
        except DeepMemoryError:
            return None
        ops = obj.get("operations")
        return len(ops) if isinstance(ops, list) else None

    async def learned(self, limit: int = 100) -> list[DeepFact]:
        obj = await self.request("GET", self.bank_path(f"/memories/list?type=observation&limit={limit}"), timeout=8)
        return facts_from({"results": [{**i, "type": i.get("fact_type", "observation")}
                                       for i in obj.get("items") or [] if isinstance(i, dict)]})

    async def entities(self, limit: int = 200) -> list[tuple[str, int]]:
        """People, places and things deep memory found in conversations, most mentioned first."""
        obj = await self.request("GET", self.bank_path(f"/entities?limit={limit}"), timeout=8)
        out = []
        for item in obj.get("items") or []:
            if isinstance(item, dict) and str(item.get("canonical_name") or "").strip():
                out.append((str(item["canonical_name"]).strip(), int(item.get("mention_count") or 0)))
        return out

    async def entity_graph(self, limit: int = 400) -> list[tuple[str, str, int]]:
        """Pairs of entities that came up together in conversations, with how often."""
        obj = await self.request("GET", self.bank_path(f"/entities/graph?limit={limit}&min_count=1"), timeout=8)
        names = {}
        for node in obj.get("nodes") or []:
            data = node.get("data") if isinstance(node, dict) else None
            if isinstance(data, dict) and data.get("id") and str(data.get("label") or "").strip():
                names[str(data["id"])] = str(data["label"]).strip()
        out = []
        for edge in obj.get("edges") or []:
            data = edge.get("data") if isinstance(edge, dict) else None
            if not isinstance(data, dict):
                continue
            a, b = names.get(str(data.get("source"))), names.get(str(data.get("target")))
            if a and b and a != b:
                out.append((a, b, int(data.get("weight") or 1)))
        return out

    async def status(self, memory: UserMemory) -> dict[str, Any]:
        through = self.state.turnsThrough if self.state.turnsThrough is not None else float("-inf")
        pending = sum(1 for t in memory.turns if retains(t.chat) and t.at.timestamp() > through)
        out: dict[str, Any] = {"configured": self.configured, "paused": self.state.paused, "running": False,
                               "facts": 0, "observations": 0, "documents": 0, "pending_operations": 0,
                               "failed_operations": 0, "pending_turns": pending, "last_sync": self.state.lastSync,
                               "last_error": self.state.lastError}
        if not self.configured:
            return out
        try:
            if not self.state.bankReady:
                raise DeepMemoryError("no bank yet")
            stats = await self.request("GET", self.bank_path("/stats"), timeout=4)
        except DeepMemoryError:
            out["running"] = await self.is_running()
            return out
        by_type = stats.get("nodes_by_fact_type") if isinstance(stats.get("nodes_by_fact_type"), dict) else {}
        out.update(running=True,
                   facts=sum(int(by_type.get(k) or 0) for k in ("world", "experience")),
                   observations=int(stats.get("total_observations") or by_type.get("observation") or 0),
                   documents=int(stats.get("total_documents") or 0),
                   pending_operations=int(stats.get("pending_operations") or 0),
                   failed_operations=int(stats.get("failed_operations") or 0))
        return out

    # --- sync ---
    async def ensure_bank(self) -> None:
        if self.state.bankReady and self._checked_bank:
            return
        if self.state.bankReady:
            try:
                await self.request("GET", self.bank_path("/stats"), timeout=8)
                self._checked_bank = True
                return
            except DeepMemoryError as e:
                if "(404)" not in str(e):
                    raise
                self._log("deep memory lost its data; rebuilding it from the memory on this PC")
                self.state = DeepState(paused=self.state.paused, recalls=self.state.recalls)
        body = {"name": "Telegram user", "mission": MISSION, "retain_mission": MISSION, "enable_observations": True}
        await self.request("PUT", self.bank_path(), body, timeout=30)
        self.state.bankReady = True
        self._checked_bank = True
        self._save()
        self._log("deep memory bank is ready")

    async def retain(self, items: list[dict[str, Any]]) -> None:
        if items:
            await self.request("POST", self.bank_path("/memories"), {"items": items, "async": True}, timeout=60)

    async def retry_crashed_retains(self) -> int:
        now = time.monotonic()
        if self._checked_failures_at is not None and now - self._checked_failures_at < RETRY_CHECK_EVERY:
            return 0
        self._checked_failures_at = now
        try:
            obj = await self.request("GET", self.bank_path("/operations?status=failed&limit=50"), timeout=10)
        except DeepMemoryError:
            return 0
        retried = set(self.state.retried)
        count = 0
        for op in obj.get("operations") or []:
            op_id = op.get("id") if isinstance(op, dict) else None
            if (not op_id or op_id in retried or op.get("task_type") != "retain"
                    or "recovery attempts" not in str(op.get("error_message") or "")):
                continue
            self.state.retried = (self.state.retried + [op_id])[-200:]
            self._save()
            try:
                await self.request("POST", self.bank_path(f"/operations/{op_id}/retry"), timeout=10)
                count += 1
            except DeepMemoryError:
                pass
        if count:
            self._log(f"retried {count} deep memory batch{'es' if count != 1 else ''} that stopped when Hindsight "
                      f"restarted")
        return count

    async def sync(self, memory: UserMemory, *, force: bool = False) -> bool:
        """Send pending turns and changed facts; returns True when something was sent. Raises DeepMemoryError."""
        await self.ensure_bank()
        did_work = await self.retry_crashed_retains() > 0
        through = self.state.turnsThrough if self.state.turnsThrough is not None else float("-inf")
        pending = [t for t in memory.turns if t.at.timestamp() > through and retains(t.chat)]
        due = force or len(pending) >= BATCH_TURNS or (
            bool(pending) and time.time() - pending[0].at.timestamp() >= FLUSH_AFTER)
        if pending and due:
            start = 0
            while start < len(pending):
                limit = min(start + 40, len(pending))
                end = start + 1
                items = conversation_items(pending[start:end], self._redact)
                while end < limit:
                    wider = conversation_items(pending[start:end + 1], self._redact)
                    if len(wider) > ITEMS_PER_REQUEST:
                        break
                    items, end = wider, end + 1
                for chunk in range(0, len(items), ITEMS_PER_REQUEST):
                    await self.retain(items[chunk:chunk + ITEMS_PER_REQUEST])
                self.state.turnsThrough = pending[end - 1].at.timestamp()
                self._save()
                start = end
                did_work = True
            self._log(f"sent {len(pending)} conversation turn{'s' if len(pending) != 1 else ''} to deep memory")
        known = dict(self.state.facts)
        items_now = memory.items
        changed = [i for i in items_now
                   if str(i.id) not in known or abs(known[str(i.id)] - i.updated_at.timestamp()) >= 1]
        for chunk in range(0, len(changed), ITEMS_PER_REQUEST):
            part = changed[chunk:chunk + ITEMS_PER_REQUEST]
            await self.retain([fact_item(i) for i in part])
            for i in part:
                known[str(i.id)] = i.updated_at.timestamp()
            did_work = True
        live = {str(i.id) for i in items_now}
        for fact_id in [k for k in known if k not in live]:
            try:
                await self.request("DELETE", self.bank_path(f"/documents/fact-{fact_id}"), timeout=20)
            except DeepMemoryError as e:
                if "(404)" not in str(e):
                    self.state.facts = known
                    self._save()
                    raise
            known.pop(fact_id, None)
            did_work = True
        self.state.facts = known
        if self._usage:
            for day, summary in self._usage(self.state.usageThrough or ""):
                await self.retain([{"document_id": f"telegram-usage-{day}", "content": self._redact(summary),
                                    "context": "Telegram navigation counts for one day", "tags": ["usage"],
                                    "update_mode": "replace"}])
                self.state.usageThrough = day
                self._save()
                did_work = True
        self._save()
        return did_work

    def schedule_sync(self, memory: UserMemory, *, force: bool = False) -> None:
        if not self.active:
            return
        if self._sync_task is not None and not self._sync_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def run() -> None:
            try:
                worked = await self.sync(memory, force=force)
                self.state.lastError = None
                if worked:
                    self.state.lastSync = iso(dt.datetime.now(dt.UTC))
            except DeepMemoryError as e:
                self.state.lastError = str(e)[:300]
            self._save()
        self._sync_task = loop.create_task(run())

    async def clear(self) -> None:
        if self.configured:
            try:
                await self.request("DELETE", self.bank_path(), timeout=60)
            except DeepMemoryError as e:
                if "(404)" not in str(e):
                    raise
        self.state = DeepState(turnsThrough=time.time(), paused=self.state.paused, recalls=self.state.recalls)
        self._checked_bank = False
        self._save()
        self._log("deep memory cleared")
