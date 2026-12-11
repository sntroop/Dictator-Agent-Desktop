"""AgentLink: the host's client for the Hermes API server (port of AgentLink.swift + SSEReply).

Works the same for both run modes: native (Hermes on 127.0.0.1:<port>) and docker (the relay publishes the
container's API on 127.0.0.1:<port>). Contract: docs/study/08-hermes-agent.md §4, docs/study/03 §2.
"""
from __future__ import annotations

import json
from typing import AsyncIterator, Callable

import httpx

from ..contracts import AgentEvent


class SessionGone(Exception):
    """Hermes answered 404/409 for a stored session id: the caller should drop it and start fresh."""


class AgentError(Exception):
    pass


def parse_sse(lines: list[str]) -> AgentEvent | None:
    """One SSE event (its raw lines, without the blank separator) -> AgentEvent, or None to ignore."""
    event, data_parts = "", []
    for line in lines:
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_parts.append(line[5:].lstrip(" "))
    if not data_parts:
        return None
    raw = "\n".join(data_parts)
    if raw.strip() == "[DONE]":
        return AgentEvent(type="done")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if event == "hermes.tool.progress":
        return AgentEvent(type="tool", data=data)
    if event == "hermes.status":
        return AgentEvent(type="status", data=data, text=str(data.get("text", "")))
    if event == "approval.request":
        return AgentEvent(type="status", data={"kind": "approval"})
    if event:
        return None  # unknown named events are ignored, as upstream
    if isinstance(data, dict) and "error" in data:
        err = data["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return AgentEvent(type="error", text=msg or "agent error", data=data)
    choices = data.get("choices") if isinstance(data, dict) else None
    if choices:
        delta = (choices[0] or {}).get("delta") or {}
        text = delta.get("content") or ""
        ev = AgentEvent(type="delta", text=text, data={"id": data.get("id", ""),
                                                        "finish_reason": choices[0].get("finish_reason")})
        return ev
    return None


class HermesLink:
    """contracts.AgentLink over HTTP. `endpoint()` returns (base_url, api_key) for the current boot."""

    def __init__(self, endpoint: Callable[[], tuple[str, str] | None], *, connect_timeout: float = 10.0):
        self._endpoint = endpoint
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(connect=connect_timeout, read=None, write=60.0,
                                                               pool=30.0), trust_env=False)

    def _base(self) -> tuple[str, dict[str, str]]:
        ep = self._endpoint()
        if not ep:
            raise AgentError("the agent is not running")
        base, key = ep
        return base.rstrip("/"), {"Authorization": f"Bearer {key}"}

    async def ready(self) -> bool:
        try:
            base, _ = self._base()
            r = await self._client.get(base + "/health", timeout=5)
            return r.status_code == 200
        except (AgentError, httpx.HTTPError):
            return False

    async def wait_ready(self, timeout: float = 180.0, interval: float = 1.0) -> bool:
        import asyncio

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if await self.ready():
                return True
            await asyncio.sleep(interval)
        return False

    async def stream(self, *, session_key: str, session_id: str | None, text: str,
                     model: str = "hermes-agent", provider: str | None = None) -> AsyncIterator[AgentEvent]:
        """One turn. `model` + `provider` pick this turn's model (Hermes honours a model only with an explicit
        provider); the default "hermes-agent" means the model in Hermes' config."""
        base, headers = self._base()
        headers = {**headers, "X-Hermes-Session-Key": session_key, "Accept": "text/event-stream"}
        if session_id:
            headers["X-Hermes-Session-Id"] = session_id
        body: dict = {"model": model, "stream": True, "messages": [{"role": "user", "content": text}]}
        if provider:
            body["provider"] = provider
        run_id_sent = False
        async with self._client.stream("POST", base + "/v1/chat/completions", json=body, headers=headers) as resp:
            if resp.status_code in (404, 409) and session_id:
                raise SessionGone(session_id)
            if resp.status_code >= 400:
                detail = (await resp.aread()).decode("utf-8", "replace")[:500]
                raise AgentError(f"agent answered {resp.status_code}: {detail}")
            sid = resp.headers.get("X-Hermes-Session-Id")
            if sid:
                yield AgentEvent(type="session_id", text=sid)
            pending: list[str] = []
            async for line in resp.aiter_lines():
                if line == "":
                    ev = parse_sse(pending)
                    pending = []
                    if ev is None:
                        continue
                    if ev.type == "delta" and not run_id_sent and ev.data.get("id"):
                        run_id_sent = True
                        yield AgentEvent(type="run_id", text=ev.data["id"])
                    yield ev
                    if ev.type == "done":
                        return
                else:
                    pending.append(line)
            if pending:
                ev = parse_sse(pending)
                if ev:
                    yield ev

    async def complete(self, *, session_key: str, session_id: str | None, text: str,
                       model: str = "hermes-agent") -> tuple[str, str | None]:
        """Run a turn to the end; returns (final text, session id)."""
        out, sid = [], session_id
        async for ev in self.stream(session_key=session_key, session_id=session_id, text=text, model=model):
            if ev.type == "delta":
                out.append(ev.text)
            elif ev.type == "session_id":
                sid = ev.text
            elif ev.type == "error":
                raise AgentError(ev.text)
        return "".join(out), sid

    async def stop_run(self, run_id: str) -> None:
        base, headers = self._base()
        try:
            await self._client.post(f"{base}/v1/runs/{run_id}/stop", headers=headers, timeout=10)
        except httpx.HTTPError:
            pass

    async def delete_session(self, session_id: str) -> None:
        base, headers = self._base()
        try:
            await self._client.delete(f"{base}/api/sessions/{session_id}", headers=headers, timeout=10)
        except httpx.HTTPError:
            pass

    async def aclose(self) -> None:
        await self._client.aclose()
