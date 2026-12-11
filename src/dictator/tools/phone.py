"""AI phone calls through Bland AI (port of Phone/*.swift + PhoneTools.swift; service `phone`, timeout 1980).

Optional and off until the user stores a Bland API key (secret `bland-api-key`). Every call states that it is an
AI assistant, is confirmed by the user unless they turned that off, and is limited per day and in parallel.
"""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any
from uuid import uuid4

import httpx

from ..contracts import ConfirmRequest, ToolContext
from ..core.jsonstore import JsonStore
from . import speko
from .kit import Service, ToolFailure, bool_arg, caller_chat, int_arg, text_arg, tool

API = "https://api.bland.ai/v1"
SECRET = "bland-api-key"
DEFAULT_MINUTES = 5
MAX_MINUTES = 30
MAX_GOAL = 4000
POLL = 5.0
FINAL = frozenset({"completed", "failed", "busy", "no-answer", "canceled", "cancelled", "ended", "error"})
# Emergency/short service codes and premium-rate ranges never dialled.
REFUSED_PREFIXES = ("+1900", "+1976", "+44871", "+44872", "+44873", "+449", "+4990", "+33899", "+7809", "+998900")


def validate_number(raw: str) -> str:
    number = re.sub(r"[\s().-]", "", raw or "")
    if number.startswith("00"):
        number = "+" + number[2:]
    if not re.fullmatch(r"\+\d{8,15}", number):
        raise ToolFailure("give the number in international format, like +998901234567")
    if number.startswith(REFUSED_PREFIXES):
        raise ToolFailure("premium-rate and service numbers can't be called")
    return number


def mask(number: str) -> str:
    return number[:4] + "…" + number[-2:] if len(number) > 6 else "…"


class PhoneService(Service):
    name = "phone"
    timeout = (30 + 3) * 60
    instructions = ("AI voice phone calls through the user's selected Bland AI or Speko provider. The call says it is an AI assistant calling "
                    "for the user, follows the goal, and returns a summary and transcript.")
    unavailable = "phone calls aren't set up; choose Bland AI or Speko and add its key under Settings → Voice calls"
    TOOLS = [
        tool("call", "Phone someone for the user with an AI voice that says it is an AI assistant, to reach a goal "
             "(book a table, ask opening hours). Returns status, minutes, summary and transcript, or a call_id with "
             "wait false.",
             {"to": {"type": "string", "description": "International format, e.g. +998901234567."},
              "goal": {"type": "string", "description": "What the call should achieve, with every detail needed."},
              "caller_name": {"type": "string"}, "first_sentence": {"type": "string"},
              "language": {"type": "string"}, "voice": {"type": "string"},
              "max_minutes": {"type": "integer", "minimum": 1, "maximum": MAX_MINUTES},
              "wait": {"type": "boolean"}}, ["to", "goal"]),
        tool("status", "A call's status.", {"call_id": {"type": "string"}}, ["call_id"]),
        tool("transcript", "A call's transcript and summary.", {"call_id": {"type": "string"}}, ["call_id"]),
        tool("hang_up", "End a call that is still running.", {"call_id": {"type": "string"}}, ["call_id"]),
    ]

    def __init__(self, harness: Any, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(harness)
        self._transport = transport
        self.settings = JsonStore(harness.paths.state_file("phone.json"), lambda: {
            "from": "", "dailyLimit": 10, "concurrentLimit": 2, "askFirst": True, "calls": []})
        self.sleep = asyncio.sleep

    def _key(self, provider=None) -> str | None:
        try:
            provider = provider or self.settings.value.get("provider", "bland")
            return self.h.secrets.get("speko-api-key" if provider == "speko" else SECRET)
        except Exception:
            return None

    def available(self) -> bool:
        return bool(self._key("bland") or self._key("speko"))

    async def _api(self, method: str, path: str, provider="bland", **kw: Any) -> dict[str, Any]:
        key = self._key(provider)
        if not key:
            raise ToolFailure(f"Connect {provider} in Settings → Voice calls.")
        base = "https://api.speko.dev/v1" if provider == "speko" else API
        headers = {"authorization": ("Bearer " if provider == "speko" else "") + key}
        if provider == "speko" and path == "/sessions/phone":
            headers["Idempotency-Key"] = uuid4().hex
        async with httpx.AsyncClient(timeout=30, transport=self._transport) as http:
            response = await http.request(method, base + path, headers=headers, **kw)
        if response.status_code >= 300:
            raise ToolFailure(f"{provider} answered HTTP {response.status_code}.")
        body = response.json() if response.content else {}
        return body if isinstance(body, dict) else {}

    def _record(self, entry: dict[str, Any]) -> None:
        def change(d: dict[str, Any]) -> None:
            calls = d.get("calls", [])
            old = next((c for c in calls if c.get("id") == entry["id"]), {})
            merged = {**old, **{k: v for k, v in entry.items() if v not in (None, "")}}
            d["calls"] = ([c for c in calls if c.get("id") != entry["id"]] + [merged])[-200:]
        self.settings.update(change)

    async def t_call(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        number = validate_number(text_arg(args, "to"))
        goal = text_arg(args, "goal")
        if not goal or len(goal) > MAX_GOAL:
            raise ToolFailure(f"goal is required, up to {MAX_GOAL} characters")
        settings = self.settings.value
        provider = settings.get("provider", "bland")
        if not self._key(provider):
            raise ToolFailure(f"Connect {provider} in Settings → Voice calls.")
        day_ago = time.time() - 86400
        calls = settings.get("calls", [])
        today = [c for c in calls if c.get("started", 0) >= day_ago]
        if len(today) >= min(100, int(settings.get("dailyLimit", 10))):
            raise ToolFailure("the daily call limit is reached")
        running = [c for c in calls if c.get("status") not in FINAL and c.get("started", 0) >= day_ago]
        if len(running) >= min(5, int(settings.get("concurrentLimit", 2))):
            raise ToolFailure("too many calls are running; wait for one to end")
        minutes = min(max(int_arg(args, "max_minutes") or DEFAULT_MINUTES, 1), MAX_MINUTES)
        if settings.get("askFirst", True):
            request = ConfirmRequest(kind="phone-call", title=f"Let the AI call {number} ({provider})?",
                                     text=f"Goal: {goal[:1200]}\nUp to {minutes} min.", allow_always=False,
                                     remote_ok=True, chat=caller_chat(self.h, ctx))
            if not await self.h.approvals.approved(request):
                raise ToolFailure("The user declined this call.")
        name = text_arg(args, "caller_name") or "the user"
        task = (f"You are an AI assistant calling on behalf of {name}. Say early in the call that you are an AI "
                f"assistant. Goal: {goal}")
        body: dict[str, Any] = {"phone_number": number, "task": task, "max_duration": minutes,
                                "wait_for_greeting": True, "record": False,
                                "first_sentence": text_arg(args, "first_sentence")
                                or f"Hello, this is an AI assistant calling for {name}."}
        for key in ("language", "voice"):
            if text_arg(args, key):
                body[key] = text_arg(args, key)
        if settings.get("from"):
            body["from"] = settings["from"]
        if provider == "speko":
            result = await self._api("POST", "/sessions/phone", provider, json=speko.start_body(body))
            call_id = "speko:" + result["sessionId"] if result.get("sessionId") else ""
        else:
            result = await self._api("POST", "/calls", json=body)
            call_id = str(result.get("call_id") or "")
        if not call_id:
            raise ToolFailure(f"{provider} didn't start the call")
        self._record({"id": call_id, "provider": provider, "to": number, "goal": goal[:300], "started": time.time(),
                      "status": "queued"})
        self.log(f"call {call_id} to {mask(number)} started")
        if bool_arg(args, "wait") is False:
            return {"call_id": call_id, "status": "started"}
        deadline = time.monotonic() + minutes * 60 + 180
        while time.monotonic() < deadline:
            await self.sleep(POLL)
            info = await self._details(call_id)
            if info["status"] in FINAL:
                return info
        return {"call_id": call_id, "status": "running", "note": "Still running; check with status later."}

    @staticmethod
    def route(call_id):
        remote = call_id.removeprefix("speko:")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,180}", remote):
            raise ToolFailure("Invalid call ID.")
        return ("speko" if call_id.startswith("speko:") else "bland"), f"/calls/{remote}"

    async def _details(self, call_id: str) -> dict[str, Any]:
        provider, path = self.route(call_id)
        data = await self._api("GET", path, provider)
        if provider == "speko":
            data = speko.details(data)
        status = str(data.get("status") or ("completed" if data.get("completed") else "running")).lower()
        info = {"call_id": call_id, "status": status, "minutes": data.get("call_length"),
                "answered_by": data.get("answered_by"), "summary": data.get("summary"),
                "transcript": str(data.get("concatenated_transcript") or "")[:20_000]}
        self._record({"id": call_id, "status": status, "minutes": data.get("call_length"),
                      "price": data.get("price")})
        return info

    async def t_status(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        info = await self._details(text_arg(args, "call_id"))
        info.pop("transcript", None)
        return info

    async def t_transcript(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        return await self._details(text_arg(args, "call_id"))

    async def t_hang_up(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        call_id = text_arg(args, "call_id")
        provider, path = self.route(call_id)
        await self._api("POST", path + ("/end" if provider == "speko" else "/stop"), provider)
        return {"call_id": call_id, "stopped": True}
