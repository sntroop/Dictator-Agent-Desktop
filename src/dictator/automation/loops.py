"""/loop: repeat a prompt in a chat, fixed or self-paced (port of ChatLoops.swift, study 06 §5.3)."""
from __future__ import annotations

import asyncio
import datetime as dt
import random
import re
import string
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.monitoring import tracking
from .common import AutomationError, ListStore, Runner, is_silent, iso, now, parse_iso, retryable
from .text import tr

MIN_INTERVAL = 60
MAX_INTERVAL = 7 * 24 * 3600
MAX_PER_CHAT = 10
MAXIMUM = 50
LIFETIME = 7 * 24 * 3600
FALLBACK_DELAY = 20 * 60
DELAY_RANGE = (60, 3600)
MAX_JITTER = 120
MAX_FAILURES = 3
RESTART_RETRY_DELAY = 120
LIMIT_RETRY_DELAY = 30 * 60
TICK = 5.0
IDLE_TICK = 60.0
NEXT_TOOL = "loop_next"

_UNITS = {**dict.fromkeys(("s", "sec", "secs", "second", "seconds"), 1),
          **dict.fromkeys(("m", "min", "mins", "minute", "minutes"), 60),
          **dict.fromkeys(("h", "hr", "hrs", "hour", "hours"), 3600),
          **dict.fromkeys(("d", "day", "days"), 86400)}


def unit_seconds(value: int, unit: str) -> int | None:
    factor = _UNITS.get(unit)
    return value * factor if factor else None


def interval(word: str) -> int | None:
    lowered = word.lower()
    digits = re.match(r"\d*", lowered).group(0)  # type: ignore[union-attr]
    if not digits or int(digits) <= 0:
        return None
    return unit_seconds(int(digits), lowered[len(digits):])


def trailing_interval(words: list[str]) -> tuple[int, int] | None:
    lowered = [w.lower().strip(string.punctuation) for w in words]
    if len(lowered) < 3 or "every" not in lowered[1:]:
        return None
    every = len(lowered) - 1 - lowered[::-1].index("every")
    if every == 0:
        return None
    tail = lowered[every + 1:]
    if len(tail) == 1:
        value = interval(tail[0]) or unit_seconds(1, tail[0])
        return (value, 2) if value else None
    if len(tail) == 2 and tail[0].isdigit() and int(tail[0]) > 0:
        value = unit_seconds(int(tail[0]), tail[1])
        return (value, 3) if value else None
    return None


def describe(seconds: int, exact: bool = False) -> str:
    if exact and (seconds < 60 or seconds % 60):
        return "1 second" if seconds == 1 else f"{seconds} seconds"
    minutes = max(1, seconds // 60)
    if minutes % 1440 == 0:
        return "day" if minutes == 1440 else f"{minutes // 1440} days"
    if minutes % 60 == 0:
        return "hour" if minutes == 60 else f"{minutes // 60} hours"
    return "minute" if minutes == 1 else f"{minutes} min"


@dataclass
class LoopCommand:
    action: str                    # start | list | stop | stop_all | invalid
    prompt: str = ""
    interval: int | None = None
    note: str | None = None        # i18n key + args for a rounding note: ("loop.rounded", a, b)
    id: int | None = None
    error: str | None = None       # i18n key


def parse(rest: str) -> LoopCommand:
    text = rest.strip()
    words = text.split()
    if not words:
        return LoopCommand("list")
    first = words[0].lower()
    if len(words) == 1 and first in ("list", "ls"):
        return LoopCommand("list")
    if first in ("stop", "cancel", "off", "end"):
        if len(words) > 2:
            return LoopCommand("invalid", error="loop.stop.usage")
        if len(words) == 1:
            return LoopCommand("stop")
        target = words[1].lower()
        if target == "all":
            return LoopCommand("stop_all")
        if not target.lstrip("#").isdigit():
            return LoopCommand("invalid", error="loop.stop.usage")
        return LoopCommand("stop", id=int(target.lstrip("#")))
    prompt, seconds = text, None
    lead = interval(words[0])
    if lead:
        seconds, prompt = lead, text[len(words[0]):]
    elif len(words) > 1 and first == "every" and (interval(words[1]) or interval("1" + words[1])):
        seconds = interval(words[1]) or interval("1" + words[1])
        prompt = " ".join(words[2:])
    else:
        trail = trailing_interval(words)
        if trail:
            seconds, prompt = trail[0], " ".join(words[: -trail[1]])
    prompt = prompt.strip()
    if not prompt:
        return LoopCommand("invalid", error="loop.what")
    if seconds is None:
        return LoopCommand("start", prompt=prompt)
    bounded = min(seconds, MAX_INTERVAL)
    rounded = min(MAX_INTERVAL, max(MIN_INTERVAL, (bounded + 59) // 60 * 60))
    note = None if rounded == seconds else f"{describe(rounded)}|{describe(seconds, exact=True)}"
    return LoopCommand("start", prompt=prompt, interval=rounded, note=note)


@dataclass
class ChatLoop:
    id: int
    chat: str
    prompt: str
    pace: str                       # fixed | self_paced
    scheduled: str
    nextRun: str
    created: str
    expires: str
    agent: int | None = None
    interval: int | None = None
    runs: int = 0
    quiet: int = 0
    failures: int = 0
    lastRun: str | None = None
    lastReply: str | None = None
    reason: str | None = None
    fallback: bool = False

    @property
    def title(self) -> str:
        line = self.prompt.split("\n", 1)[0]
        return line if len(line) <= 60 else line[:59] + "…"

    @property
    def pace_text(self) -> str:
        if self.pace != "fixed" or not self.interval:
            return "self-paced"
        return "every " + describe(self.interval)

    @property
    def next_at(self) -> dt.datetime:
        return parse_iso(self.nextRun) or now()

    def json(self, running: bool = False) -> dict[str, Any]:
        return {"id": self.id, "chat": self.chat, "prompt": self.prompt, "title": self.title, "pace": self.pace,
                "pace_text": self.pace_text, "next": int(self.next_at.timestamp()), "runs": self.runs,
                "quiet": self.quiet, "running": running,
                "expires": int((parse_iso(self.expires) or now()).timestamp()), "interval": self.interval,
                "agent": self.agent, "reason": self.reason,
                "last_run": int(parse_iso(self.lastRun).timestamp()) if parse_iso(self.lastRun) else None}


@dataclass
class _Decision:
    delay: int | None = None
    reason: str | None = None
    stop: bool = False
    quiet: bool = False


def loop_prompt(loop: ChatLoop, final: bool) -> str:
    notes = []
    if loop.runs == 0:
        intro = (f"[The user started a loop in this chat with /loop (loop #{loop.id}, {loop.pace_text}). Every run is "
                 "a turn in this chat, but the user isn't watching it, so don't ask questions. Post only what is new "
                 "or needs their attention; when nothing changed or there is nothing worth telling them, answer "
                 "exactly NO_REPLY and nothing is posted.")
        if loop.pace == "self_paced":
            intro += (f" You choose when it runs again: at the end of every run call mcp__tasks__{NEXT_TOOL} with "
                      "delay_seconds (60 to 3600, matched to how fast the thing you watch changes) and a short reason, "
                      "or stop: true when the job is done or can't go on. If you don't, it runs once more after 20 "
                      "minutes and then ends.")
        else:
            intro += (f" It runs {loop.pace_text} until the user stops it (/loop stop {loop.id}); if the job is done "
                      f"for good, call mcp__tasks__{NEXT_TOOL} with stop: true to end it.")
        notes.append(intro + "]")
    else:
        notes.append(f"[Loop #{loop.id}, run {loop.runs + 1}. Report only what is new since the last run, or answer "
                     "NO_REPLY.]")
    if final:
        notes.append("[This is the loop's last run: loops end after 7 days. Mention it in one short line if you post "
                     "anything.]")
    return "\n\n".join(notes + [loop.prompt])


def _limit_failure(message: str) -> bool:
    lowered = message.lower()
    return len(message) < 800 and any(w in lowered for w in (
        "usage limit", "rate limit", "rate limiting", "out of credits", "insufficient_quota", "credits exhausted",
        "http 429", "quota"))


class ChatLoops:
    def __init__(self, path: Path | None, runner: Runner, agent_exists: Any = None):
        self.store = ListStore(path, ChatLoop)
        self.runner = runner
        self.agent_exists = agent_exists
        self._running: dict[int, asyncio.Task] = {}
        self._decisions: dict[int, _Decision] = {}

    def for_chat(self, chat: str) -> list[ChatLoop]:
        return [x for x in self.store.items if x.chat == chat]

    def is_running(self, loop_id: int) -> bool:
        return loop_id in self._running

    def start(self, chat: str, prompt: str, interval_seconds: int | None, agent: int | None = None) -> ChatLoop:
        with self.store.lock:
            if len(self.store.items) >= MAXIMUM:
                raise AutomationError(tr("loop.too.many", MAXIMUM, harness=self.runner.h))
            if len(self.for_chat(chat)) >= MAX_PER_CHAT:
                raise AutomationError(tr("loop.chat.too.many", MAX_PER_CHAT, harness=self.runner.h))
            date = now()
            first = date if interval_seconds is None else date
            loop = ChatLoop(id=self.store.next_id(), chat=chat, prompt=prompt,
                            pace="fixed" if interval_seconds else "self_paced", interval=interval_seconds,
                            scheduled=iso(first) or "", nextRun=iso(first) or "", created=iso(date) or "",
                            expires=iso(date + dt.timedelta(seconds=LIFETIME)) or "", agent=agent)
            self.store.items.append(loop)
            self.store.save()
        self.runner.log("loops", f"#{loop.id} started in {chat} ({loop.pace_text})")
        return loop

    def stop(self, loop_id: int, chat: str | None = None) -> ChatLoop | None:
        loop = self.store.find(loop_id)
        if loop is None or (chat is not None and loop.chat != chat):
            return None
        self.store.remove(loop_id)
        task = self._running.pop(loop_id, None)
        if task is not None:
            task.cancel()
        return loop

    def stop_all(self, chat: str) -> int:
        ids = [x.id for x in self.for_chat(chat)]
        for loop_id in ids:
            self.stop(loop_id)
        return len(ids)

    def remove_for_agent(self, agent_id: int) -> list[ChatLoop]:
        gone = [x for x in self.store.items if x.agent == agent_id]
        for x in gone:
            self.stop(x.id)
        return gone

    # --- loop_next (called by the agent during a run) ---
    def next(self, *, chat: str | None, agent: str | None, session_key: str, delay: int | None, reason: str | None,
             stop: bool, quiet: bool) -> dict[str, Any]:
        running = [self.store.find(i) for i in self._running]
        candidates = [x for x in running if x is not None and x.chat == chat
                      and (agent is None or str(x.agent) == str(agent))]
        if not candidates:
            raise AutomationError("loop_next only works inside a run of a loop the user started with /loop")
        loop = candidates[0]
        decision = self._decisions.setdefault(loop.id, _Decision())
        decision.stop, decision.quiet = stop, quiet
        decision.reason = (reason or "").strip()[:200] or None
        if delay is not None and not stop:
            if loop.pace != "self_paced":
                return {"loop": loop.id, "note": f"loop #{loop.id} runs {loop.pace_text}; delay_seconds is ignored"}
            decision.delay = max(DELAY_RANGE[0], min(DELAY_RANGE[1], delay))
        result: dict[str, Any] = {"loop": loop.id}
        if stop:
            result["ends"] = True
        elif decision.delay is not None:
            result["next_in_seconds"] = decision.delay
        if quiet:
            result["quiet"] = True
        return result

    # --- running ---
    def tick(self) -> None:
        if self.agent_exists is not None:
            for loop in [x for x in self.store.items if x.agent is not None and not self.agent_exists(x.agent)]:
                self.stop(loop.id)
                asyncio.ensure_future(self.runner.post(loop.chat, tr("loop.agent.removed", loop.id,
                                                                     harness=self.runner.h)))
        if not self.runner.ready:
            return
        date = now()
        busy_chats = {(self.store.find(i).chat, self.store.find(i).agent) for i in self._running
                      if self.store.find(i) is not None}
        claimed: set[tuple[str, int | None]] = set()
        for loop in sorted(self.store.items, key=lambda x: x.next_at):
            key = (loop.chat, loop.agent)
            if loop.next_at > date or loop.id in self._running or key in busy_chats or key in claimed:
                continue
            claimed.add(key)
            self._decisions.pop(loop.id, None)
            self._running[loop.id] = asyncio.ensure_future(self._perform(loop, date))

    async def _perform(self, loop: ChatLoop, date: dt.datetime) -> None:
        final = date >= (parse_iso(loop.expires) or date)
        error: Exception | None = None
        reply = ""
        try:
            with tracking(self.runner, "loop", loop.id):
                reply, _tools = await self.runner.in_chat(loop.chat, loop_prompt(loop, final),
                                                          agent=str(loop.agent) if loop.agent is not None else None,
                                                          own=f"🔁 /loop #{loop.id}: {loop.title}")
        except asyncio.CancelledError:
            self._running.pop(loop.id, None)
            raise
        except Exception as e:
            error = e
        posts: list[str] = []
        lang = self.runner.h
        with self.store.lock:
            decision = self._decisions.pop(loop.id, None)
            self._running.pop(loop.id, None)
            current = self.store.find(loop.id)
            if current is None:
                return
            current.runs += 1
            current.lastRun = iso(date)
            ended: str | None = None
            retry_after: int | None = None
            if error is None:
                current.failures = 0
                text = reply.strip()
                if is_silent(text) or (decision and decision.quiet):
                    current.quiet += 1
                else:
                    current.quiet = 0
                    current.lastReply = text[:1500]
                    posts.append(f"🔁 **{current.title}**\n\n{text}")
            elif _limit_failure(str(error)):
                retry_after = LIMIT_RETRY_DELAY
            elif retryable(error):
                retry_after = RESTART_RETRY_DELAY
            else:
                retry_after = FALLBACK_DELAY
                current.failures += 1
                posts.append(tr("loop.run.failed", current.title, error, harness=lang))
                if current.failures >= MAX_FAILURES:
                    ended = tr("loop.failures", current.id, MAX_FAILURES, harness=lang)
            if ended is None:
                if final:
                    ended = tr("loop.week", current.id, harness=lang)
                elif decision and decision.stop:
                    ended = tr("loop.done", current.id, f": {decision.reason}" if decision.reason else ".",
                               harness=lang)
                elif current.pace == "fixed" and current.interval:
                    step = dt.timedelta(seconds=current.interval)
                    scheduled = (parse_iso(current.scheduled) or date) + step
                    while scheduled <= date:
                        scheduled += step
                    current.scheduled = iso(scheduled) or current.scheduled
                    spread = 0 if current.interval <= 60 else min(MAX_JITTER, current.interval // 10)
                    jitter = random.randint(0, spread) if spread else 0
                    current.nextRun = iso(scheduled + dt.timedelta(seconds=jitter)) or current.nextRun
                elif decision is None and retry_after is not None:
                    current.nextRun = current.scheduled = iso(date + dt.timedelta(seconds=retry_after)) or ""
                    current.reason = "the last run couldn't finish, so it tries again"
                elif decision is not None and decision.delay is not None:
                    current.nextRun = current.scheduled = iso(date + dt.timedelta(seconds=decision.delay)) or ""
                    current.reason, current.fallback = decision.reason, False
                elif current.fallback:
                    ended = tr("loop.no.choice", current.id, harness=lang)
                else:
                    current.nextRun = current.scheduled = iso(date + dt.timedelta(seconds=FALLBACK_DELAY)) or ""
                    current.reason = "the agent didn't choose a time, so it checks once more in 20 min"
                    current.fallback = True
            if ended is not None:
                self.store.items.remove(current)
                posts.append("🔁 " + ended)
            self.store.save()
        self.runner.log("loops", f"#{loop.id} ran (run {current.runs}{', ended' if ended else ''})")
        for post in posts:
            await self.runner.post(loop.chat, post)

    def sleep_after_tick(self) -> float:
        nxt = min((x.next_at for x in self.store.items), default=None)
        if nxt is None:
            return IDLE_TICK
        return min(IDLE_TICK, max(TICK, (nxt - now()).total_seconds()))

    async def wait_idle(self) -> None:
        if self._running:
            await asyncio.gather(*list(self._running.values()), return_exceptions=True)
