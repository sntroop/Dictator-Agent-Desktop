"""The /llm/* policy (LLMPolicy.swift; study 02 §1.3-1.4): allowed paths, model rewrite, lanes, token cap,
reasoning normalisation, history projection, stable encoding, the request count and the deep-memory budget."""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .providers import ModelEfforts, resolve_effort

ALLOWED_PATHS = ("chat/completions", "embeddings", "models", "generation", "key")
CHATGPT_PATHS = ("chat/completions", "models")
LANE_PREFIX = "harness-"
LANES = ("fast", "deep")
QUICK_LENGTH = 60
MEMORY_CALLS_PER_HOUR = 240
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


@dataclass(frozen=True)
class LaneRoute:
    model: str
    effort: str


def lane_routes(config: Any) -> dict[str, LaneRoute]:
    """HarnessConfig.lane: fast -> fastModel (or model) at low effort; deep -> model at high effort."""
    return {"fast": LaneRoute(config.fastModel or config.model, "low"), "deep": LaneRoute(config.model, "high")}


def lane_of(model: str) -> str | None:
    if not model.startswith(LANE_PREFIX):
        return None
    lane = model[len(LANE_PREFIX):]
    return lane if lane in LANES else None


def auto_lane(text: str) -> str | None:
    """AgentLane.auto: single-line text of <= 60 characters goes to the fast lane."""
    t = text.strip()
    if not t or len(t) > QUICK_LENGTH or "\n" in t:
        return None
    return "fast"


@dataclass
class Decision:
    status: int = 200
    message: str = ""
    path: str = ""
    body: bytes = b""
    rewritten_model: str | None = None

    @property
    def forward(self) -> bool:
        return self.status == 200


def _basename(model: str) -> str:
    return model.lower().split("/")[-1]


def wants_responses(provider: str, model: str) -> bool:
    return (provider == "openai" or provider.startswith("custom")) and _basename(model).startswith("gpt-6")


def wants_completion_tokens(provider: str, model: str) -> bool:
    return (provider == "openai" or provider.startswith("custom")) and \
        any(_basename(model).startswith(p) for p in ("gpt-5", "gpt-6", "o1", "o3", "o4"))


def disables_reasoning(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    max_tokens = value.get("max_tokens")
    return (value.get("enabled") is False or (value.get("exclude") is True and "effort" not in value)
            or value.get("effort") in ("none", "minimal")
            or (isinstance(max_tokens, (int, float)) and not isinstance(max_tokens, bool) and int(max_tokens) == 0))


def raises_disabled_reasoning(efforts: ModelEfforts | None, requested: str) -> bool:
    if efforts is None or not efforts.levels:
        return True
    return requested not in efforts.levels


def apply_effort(effort: str, provider: str, max_tokens: int, efforts: ModelEfforts | None, obj: dict[str, Any]) -> None:
    if efforts is not None and not efforts.levels and provider in ("openai", "xai"):
        obj.pop("reasoning_effort", None)
    sent = obj.get("reasoning_effort")
    if efforts is not None and efforts.levels and isinstance(sent, str) and sent not in efforts.levels:
        obj["reasoning_effort"] = resolve_effort(sent, efforts)
    effort = resolve_effort(effort, efforts)
    if not effort:
        return
    if provider == "openrouter":
        obj["reasoning"] = {"effort": effort}
    elif provider in ("openai", "xai", "chatgpt") or (provider.startswith("custom") and efforts and efforts.levels):
        obj["reasoning_effort"] = effort
    elif provider == "anthropic":
        if efforts is not None and not efforts.thinking_budget:
            obj["output_config"] = {"effort": effort}
            return
        if effort == "low":
            obj.pop("thinking", None)
            return
        budget = min(4000 if effort == "medium" else 12000, max_tokens - 1024)
        if budget >= 1024:
            obj["thinking"] = {"type": "enabled", "budget_tokens": budget}
            obj.pop("temperature", None)


def project(request: dict[str, Any]) -> None:
    """LLMRequestJSON.project: fold batches and identical big tool outputs before the last assistant message."""
    batches = request.pop("dictator_fold_batches", None)
    messages = request.get("messages")
    if not isinstance(messages, list):
        return
    messages = list(messages)

    def last_assistant() -> int:
        for i in range(len(messages) - 1, -1, -1):
            if isinstance(messages[i], dict) and messages[i].get("role") == "assistant":
                return i
        return 0

    latest = last_assistant()
    for batch in reversed(batches if isinstance(batches, list) else []):
        if not (isinstance(batch, list) and len(batch) == 3):
            continue
        start, count, stub = batch
        if not (isinstance(start, int) and isinstance(count, int) and isinstance(stub, str)) or isinstance(start, bool):
            continue
        if not (len(stub.encode()) <= 512 and 0 <= start < latest and 1 < count <= latest - start
                and start + count <= len(messages)):
            continue
        head = messages[start]
        calls = head.get("tool_calls") if isinstance(head, dict) else None
        if not (isinstance(calls, list) and len(calls) == count - 1 and head.get("role") == "assistant"):
            continue
        ids = {c.get("id") for c in calls if isinstance(c, dict) and isinstance(c.get("id"), str)}
        outputs = messages[start + 1:start + count]
        if len(ids) != len(calls) or not all(isinstance(o, dict) and o.get("role") == "tool" for o in outputs):
            continue
        if {o.get("tool_call_id") for o in outputs} != ids:
            continue
        messages[start:start + count] = [{"role": "assistant", "content": stub}]
    tools = request.get("tools") if isinstance(request.get("tools"), list) else []
    has_history_tool = any(isinstance(t, dict) and isinstance(t.get("function"), dict)
                           and t["function"].get("name") in ("tool_search", "mcp__harness__expand_history")
                           for t in tools)
    if not has_history_tool:
        latest = last_assistant()
        originals: dict[str, str] = {}
        for i in range(latest):
            m = messages[i]
            if not (isinstance(m, dict) and m.get("role") == "tool"):
                continue
            output, cid = m.get("content"), m.get("tool_call_id")
            if not (isinstance(output, str) and len(output.encode()) > 2048 and isinstance(cid, str) and _ID_RE.match(cid)):
                continue
            if output in originals:
                messages[i] = dict(m, content=f"[Identical full tool output above at call_id {originals[output]}.]")
            else:
                originals[output] = cid
    request["messages"] = messages


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def encode(request: dict[str, Any], history_key: str = "messages") -> bytes:
    """LLMRequestJSON.encode: tools, instructions, sorted settings, history last (prompt-cache prefix stability)."""
    settings = dict(request)
    history = settings.pop(history_key, None)
    parts: list[str] = []
    for key in ("tools", "instructions"):
        value = settings.pop(key, None)
        if value is not None:
            parts.append(f'"{key}":{_dump(value)}')
    if settings:
        parts.append(_dump(settings)[1:-1])
    if history is not None:
        parts.append(f'"{history_key}":{_dump(history)}')
    return ("{" + ",".join(parts) + "}").encode("utf-8")


@dataclass
class LLMPolicy:
    default_model: str
    allowed_models: list[str] = field(default_factory=list)
    max_tokens: int = 16384
    effort: str = ""
    provider: str = ""
    lanes: dict[str, LaneRoute] = field(default_factory=dict)
    chat_models: set[str] = field(default_factory=set)    # models the user picked for single chats

    @classmethod
    def from_config(cls, config: Any, provider: str | None = None,
                    chat_models: set[str] | None = None) -> LLMPolicy:
        return cls(default_model=config.model, allowed_models=list(config.allowedModels),
                   max_tokens=config.maxTokens, effort=config.effort, provider=provider or config.provider,
                   lanes=lane_routes(config), chat_models=set(chat_models or ()))

    @property
    def allowed(self) -> set[str]:
        return (set(self.allowed_models) | {self.default_model} | {r.model for r in self.lanes.values()}
                | self.chat_models)

    def decide(self, path: str, method: str, body: bytes,
               efforts: Callable[[str], ModelEfforts | None] = lambda _m: None) -> Decision:
        if not path.startswith("/llm/v1/"):
            return Decision(404, "unknown llm route")
        upstream = path[len("/llm/v1/"):]
        ok = any(upstream == p or upstream.startswith(p + "/") for p in ALLOWED_PATHS)
        if not ok or ".." in upstream or (self.provider == "chatgpt" and upstream not in CHATGPT_PATHS):
            # Hermes probes /llm/v1/props, /version, ... at startup: a quick 404 keeps that fast (GET only).
            return Decision(404 if method == "GET" else 403, f"llm endpoint {upstream} is not allowed by the harness")
        if method != "POST" or upstream != "chat/completions":
            return Decision(path=upstream, body=body)
        try:
            obj = json.loads(body)
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            return Decision(400, "request body is not a json object")
        rewritten: str | None = None
        requested = obj.get("model") if isinstance(obj.get("model"), str) else ""
        lane_name = lane_of(requested)
        lane = self.lanes.get(lane_name) if lane_name else None
        if lane is not None:
            obj["model"] = lane.model
        elif requested not in self.allowed:
            obj["model"] = self.default_model
            rewritten = requested
        for key in ("max_tokens", "max_completion_tokens"):
            value = obj.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > self.max_tokens:
                obj[key] = self.max_tokens
        if "max_tokens" not in obj and "max_completion_tokens" not in obj:
            obj["max_tokens"] = self.max_tokens
        model = obj.get("model") if isinstance(obj.get("model"), str) else ""
        if wants_completion_tokens(self.provider, model) and "max_tokens" in obj:
            limit = obj.pop("max_tokens")
            obj.setdefault("max_completion_tokens", limit)
        model_efforts = efforts(model)
        lowest = model_efforts.levels[0] if model_efforts and model_efforts.levels else "low"
        reasoning = obj.get("reasoning")
        sent = (reasoning.get("effort") if isinstance(reasoning, dict) and isinstance(reasoning.get("effort"), str)
                else obj.get("reasoning_effort") if isinstance(obj.get("reasoning_effort"), str) else "none")
        disabled = disables_reasoning(reasoning) or obj.get("reasoning_effort") in ("none", "minimal")
        if self.provider == "openrouter" and disabled and raises_disabled_reasoning(model_efforts, sent):
            obj.pop("reasoning_effort", None)
            obj["reasoning"] = {"effort": lowest}
        if self.provider == "chatgpt" and disabled:
            obj.pop("reasoning", None)
            obj["reasoning_effort"] = lowest if raises_disabled_reasoning(model_efforts, sent) else sent
        apply_effort(lane.effort if lane else self.effort, self.provider, self.max_tokens, model_efforts, obj)
        if self.provider == "openrouter":
            if "reasoning" not in obj and isinstance(obj.get("reasoning_effort"), str):
                obj["reasoning"] = {"effort": obj["reasoning_effort"]}
            obj.pop("reasoning_effort", None)
        project(obj)
        return Decision(path=upstream, body=encode(obj, "messages"), rewritten_model=rewritten)


# ---------------------------------------------------------------------------
# Budgets
# ---------------------------------------------------------------------------

class UsageCounter:
    """usage.json = {"day": "YYYY-MM-DD", "count": N}, local day, atomic write per request.

    Only counts (Settings → Model shows "Dictator today: N requests"): Dictator never refuses a request for it."""

    def __init__(self, path: Path | None, now: Callable[[], datetime] = datetime.now):
        self.path = path
        self._now = now
        self._lock = threading.Lock()
        self.day = self._today()
        self.count = 0
        if path is not None:
            try:
                data = json.loads(path.read_text("utf-8"))
                if isinstance(data, dict) and data.get("day") == self.day and isinstance(data.get("count"), int):
                    self.count = data["count"]
            except (OSError, ValueError):
                pass

    def _today(self) -> str:
        return self._now().strftime("%Y-%m-%d")

    def consume(self) -> int:
        """Count one request; returns today's count with it."""
        with self._lock:
            today = self._today()
            if today != self.day:
                self.day, self.count = today, 0
            self.count += 1
            if self.path is not None:
                from ..core.jsonstore import atomic_write_bytes
                try:
                    atomic_write_bytes(self.path, json.dumps({"day": self.day, "count": self.count}).encode())
                except OSError:
                    pass
            return self.count


class RateWindow:
    """At most `limit` events per sliding `window` seconds."""

    def __init__(self, limit: int, window: float, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window, self._clock = limit, window, clock
        self._events: deque[float] = deque()
        self._reported = -1e18

    def allow(self) -> bool:
        now = self._clock()
        while self._events and now - self._events[0] >= self.window:
            self._events.popleft()
        if len(self._events) >= self.limit:
            return False
        self._events.append(now)
        return True

    def should_report(self) -> bool:
        now = self._clock()
        if now - self._reported >= self.window:
            self._reported = now
            return True
        return False


def is_background_memory_call(body: bytes) -> bool:
    if b'"harness-fast"' not in body and b"harness-fast" not in body:
        return False
    try:
        obj = json.loads(body)
    except ValueError:
        return False
    return isinstance(obj, dict) and obj.get("model") == "harness-fast" and "tools" not in obj
