"""Background tasks and delegations: tasks.json (port of BackgroundTasks.swift, study 06 §5.6, §5.7).

A task is one detached agent turn on its own session (`background-task-<id>-<epoch>[-attempt]`) with none of the
chat's conversation; its report is posted to the chat. A delegation runs the same way in a custom agent's role and,
with `wake`, gives the caller's chat a turn to continue with the result.
"""
from __future__ import annotations

import asyncio
import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .agents import CustomAgents
from .common import NO_REPLY, AutomationError, ListStore, Runner, is_silent, iso, now, parse_iso, retryable
from .text import tr

MAX_RUNNING = 3
MAX_DELEGATIONS = 5
MAX_DELEGATION_DEPTH = 4
MAX_ATTEMPTS = 3
TIMEOUT = 3600.0
WAKE_TIMEOUT = 900.0
MAX_KEPT = 50
MAX_ENTRIES = 400
MAX_ENTRY_TEXT = 6000


@dataclass
class BackgroundTask:
    id: int
    title: str
    prompt: str
    chat: str
    startedAt: str
    status: str = "running"         # running | finished | failed | stopped
    finishedAt: str | None = None
    result: str | None = None
    attempts: int = 1
    transcript: list[dict[str, Any]] = field(default_factory=list)
    session: str | None = None
    agent: int | None = None
    agentName: str | None = None
    agentSession: str | None = None
    briefing: str | None = None     # delegated job text (agent role)
    caller: str | None = None       # who delegated (name)
    callerSession: str | None = None
    callerAgent: str | None = None
    wake: bool | None = None
    relay: str | None = None
    depth: int = 0

    @property
    def started(self) -> dt.datetime:
        return parse_iso(self.startedAt) or now()

    def run_key(self) -> str:
        suffix = f"-{self.attempts}" if self.attempts > 1 else ""
        return f"background-task-{self.id}-{int(self.started.timestamp())}{suffix}"

    def json(self) -> dict[str, Any]:
        end = parse_iso(self.finishedAt) or now()
        out: dict[str, Any] = {"id": self.id, "title": self.title, "status": self.status,
                               "running_seconds": int((end - self.started).total_seconds()),
                               "started": self.startedAt}
        if self.result is not None:
            out["report"] = self.result[:4000]
        if self.agentName:
            out["agent"] = self.agentName
        if self.attempts > 1:
            out["attempts"] = self.attempts
        return out


def instructions(task: BackgroundTask) -> str:
    resumed = ("\n\nThis task was interrupted by a restart and is starting again. Check what earlier attempts already "
               "did (files in ~/work, deploys, messages) before redoing anything.") if task.attempts > 1 else ""
    if task.briefing is not None:
        back = ", who continues the work with it" if task.wake else " and to the user's chat"
        return ("This job was delegated to you and runs in the background. Nobody is watching this session, so don't "
                "ask questions: make reasonable choices and note them. You may ask other agents (ask_agent) but don't "
                "delegate this job onward unless a part clearly belongs to another agent. Your final message goes "
                f"back to whoever delegated it{back}, so make it a complete, self-contained report: results, "
                f'decisions, open questions, and file paths.\n\nJob "{task.title}":\n{task.briefing}{resumed}')
    return ("You are working on a background task the user started from their chat with you. They are not watching "
            "this session, so don't ask questions: make reasonable choices and note them. Do not start other "
            "background tasks. When you are done, your final message is delivered to the user's chat as the result, "
            "so make it a short report with what you did, the outcome, and links or file paths they need.\n\n"
            f'Task "{task.title}":\n{task.prompt}{resumed}')


def wake_prompt(task: BackgroundTask, note: str, pending: list[BackgroundTask]) -> str:
    waiting = ""
    if pending:
        waiting = ("\n\nStill running for you: " + ", ".join(
            f'#{p.id} "{p.title}" ({p.agentName or "background"})' for p in pending)
            + ". If you need those results before going on, reply exactly NO_REPLY now; you are woken again as each "
              "one finishes.")
    return (f"[{note}]{waiting}\n\nContinue the request this was for, using this result: do the next step, or give "
            "the user the answer. The user sees your reply in the chat. If nothing is left to do or say, reply "
            f"exactly {NO_REPLY}.")


class BackgroundTasks:
    def __init__(self, path: Path | None, runner: Runner, agents: CustomAgents):
        self.store = ListStore(path, BackgroundTask)
        self.runner = runner
        self.agents = agents
        self._tasks: dict[int, asyncio.Task] = {}

    @property
    def all(self) -> list[BackgroundTask]:
        return list(self.store.items)

    def running(self) -> list[BackgroundTask]:
        return [t for t in self.store.items if t.status == "running"]

    def busy(self, chat: str) -> bool:
        return any(t.chat == chat for t in self.running())

    def find_session(self, key: str) -> BackgroundTask | None:
        return next((t for t in self.running() if key.startswith(f"background-task-{t.id}-")), None)

    # --- starting ---
    def start(self, title: str, prompt: str, *, chat: str | None, session_key: str = "") -> BackgroundTask:
        title, prompt = (title or "").strip()[:80], (prompt or "").strip()
        if not title or not prompt:
            raise AutomationError("title and prompt are required")
        if not chat:
            raise AutomationError("there is no chat to report back to")
        if session_key.startswith("background-task-"):
            raise AutomationError("a background task can't start other background tasks")
        if len([t for t in self.running() if t.briefing is None]) >= MAX_RUNNING:
            raise AutomationError(f"{MAX_RUNNING} background tasks are already running; wait for one to finish")
        task = self._add(BackgroundTask(id=0, title=title, prompt=prompt, chat=chat, startedAt=iso(now()) or ""))
        self._launch(task)
        return task

    def delegate(self, ref: Any, job: str, *, title: str | None, wake: bool, chat: str | None, session_key: str,
                 caller: str, caller_agent: str | None = None) -> BackgroundTask:
        agent = self.agents.find(ref)
        if agent is None:
            raise AutomationError(f"no custom agent {ref}; see list_agents")
        if not (job or "").strip():
            raise AutomationError("task is required")
        if not chat:
            raise AutomationError("there is no chat to report back to")
        own = self.agents.for_session(session_key) if session_key else None
        if own is not None and own.id == agent.id:
            raise AutomationError("an agent can't delegate to itself")
        parent = self.find_session(session_key)
        depth = (parent.depth + 1) if parent else 1
        if depth > MAX_DELEGATION_DEPTH:
            raise AutomationError("delegations can go 4 levels deep at most; finish this part yourself")
        if parent is not None and parent.status != "running":
            raise AutomationError("the job this call came from has ended, so nothing new is started for it")
        if len([t for t in self.running() if t.briefing is not None]) >= MAX_DELEGATIONS:
            raise AutomationError(f"{MAX_DELEGATIONS} delegated jobs are already running; wait for one to finish")
        name = (title or "").strip()[:80] or job.strip().split("\n", 1)[0][:80]
        task = self._add(BackgroundTask(
            id=0, title=name, prompt=job.strip(), chat=chat, startedAt=iso(now()) or "", agent=agent.id,
            agentName=agent.name, agentSession=agent.session_key, briefing=job.strip(), caller=caller,
            callerSession=session_key or None, callerAgent=caller_agent, wake=wake,
            relay=parent.agentName if parent else None, depth=depth))
        self._launch(task)
        return task

    def _add(self, task: BackgroundTask) -> BackgroundTask:
        with self.store.lock:
            task.id = self.store.next_id()
            task.session = task.run_key()
            task.transcript.append({"kind": "status", "text": "started", "started": task.startedAt})
            self.store.items.append(task)
            finished = [t for t in self.store.items if t.status != "running"]
            for old in finished[: max(0, len(finished) - MAX_KEPT)]:
                self.store.items.remove(old)
            self.store.save()
        self.runner.log("tasks", f"#{task.id} started: {task.title}")
        return task

    def _launch(self, task: BackgroundTask) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._tasks[task.id] = loop.create_task(self._run(task))

    def resume_interrupted(self) -> None:
        for task in self.running():
            if task.id in self._tasks:
                continue
            if task.attempts >= MAX_ATTEMPTS:
                self._settle(task, "failed", "Dictator restarted while this ran too many times.")
                continue
            task.attempts += 1
            task.session = task.run_key()
            task.transcript.append({"kind": "status", "text": f"Resumed after a restart · attempt {task.attempts}"})
            self.store.save()
            self._launch(task)

    def stop(self, task_id: int) -> bool:
        task = self.store.find(task_id)
        if task is None or task.status != "running":
            return False
        runner = self._tasks.pop(task_id, None)
        if runner is not None:
            runner.cancel()
        self._settle(task, "stopped", None)
        return True

    def retry(self, task_id):
        task = self.store.find(task_id)
        if not task or task.status == "running":
            raise AutomationError("Choose a finished task.")
        if task.agent is None:
            return self.start(task.title, task.prompt, chat=task.chat)
        return self.delegate(task.agent, task.prompt, title=task.title, wake=False, chat=task.chat, session_key="",
                             caller=task.caller or "User")

    def clear_finished(self):
        with self.store.lock:
            keep = [task for task in self.store.items if task.status == "running"]
            if len(keep) != len(self.store.items):
                self.store.items = keep
                self.store.save()

    async def shutdown(self) -> None:
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    # --- running ---
    def _settle(self, task: BackgroundTask, status: str, result: str | None) -> None:
        with self.store.lock:
            task.status, task.finishedAt, task.result = status, iso(now()), result
            task.transcript.append({"kind": "status", "text": status})
            task.transcript = task.transcript[-MAX_ENTRIES:]
            self.store.save()

    async def _run(self, task: BackgroundTask) -> None:
        h = self.runner.h
        try:
            while True:
                text = instructions(task)
                key = task.session or task.run_key()
                if task.agent is not None:
                    agent = self.agents.find(task.agent)
                    if agent is None:
                        raise AutomationError(f"agent #{task.agent} was removed")
                    key = f"{agent.session_key}-{key}"
                    text = agent.prompt(text, task.caller, self.agents.visible())
                try:
                    result = await self.runner.detached(key, text, chat=task.chat, timeout=TIMEOUT)
                    break
                except AutomationError:
                    raise
                except Exception as e:
                    if retryable(e) and task.attempts < MAX_ATTEMPTS:
                        task.attempts += 1
                        task.session = task.run_key()
                        self.store.save()
                        await asyncio.sleep(5)
                        continue
                    raise
        except asyncio.CancelledError:
            raise
        except Exception as e:
            message = str(e) or e.__class__.__name__
            if isinstance(e, TimeoutError):
                message = f"it ran longer than {int(TIMEOUT / 60)} minutes"
            self._settle(task, "failed", message)
            self.runner.log("tasks", f"#{task.id} failed: {message[:120]}")
            notice = (tr("task.agent.failed", task.agentName, task.title, harness=h) if task.agentName
                      else tr("task.failed", task.title, harness=h)) + "\n\n" + message
            await self._report(task, notice, f"{task.agentName or 'The background task'} couldn't finish job "
                                             f'#{task.id} "{task.title}": {message}')
            return
        finally:
            self._tasks.pop(task.id, None)
        result = (result or "").strip()
        self._settle(task, "finished", result)
        self.runner.log("tasks", f"#{task.id} finished")
        notice = (tr("task.agent.done", task.agentName, task.title, harness=h) if task.agentName
                  else tr("task.done", task.title, harness=h)) + ("\n\n" + result if result else "")
        await self._report(task, notice, f'{task.agentName or "The background task"} finished job #{task.id} '
                                         f'"{task.title}". Its report:\n{result}')

    async def _report(self, task: BackgroundTask, notice: str, note: str) -> None:
        agent = self.agents.find(task.agent) if task.agent is not None else None
        if task.wake and task.callerSession:
            pending = [t for t in self.running() if t.callerSession == task.callerSession and t.wake and
                       t.id != task.id]
            try:
                reply, _tools = await self.runner.in_chat(task.chat, wake_prompt(task, note, pending),
                                                          agent=task.callerAgent, own=f"↩︎ #{task.id} {task.title}",
                                                          timeout=WAKE_TIMEOUT)
            except Exception as e:
                self.runner.log("tasks", f"#{task.id} couldn't wake the caller: {e}")
            else:
                if not is_silent(reply):
                    await self.runner.post_with_retry(task.chat, reply)
                    return
                if pending:
                    return
        await self.runner.post_with_retry(task.chat, notice, agent=str(agent.id) if agent else None,
                                          agent_name=agent.name if agent else None)

    async def wait_idle(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)
