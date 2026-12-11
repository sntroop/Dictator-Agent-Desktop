"""User-approved project work in the installed Claude Code CLI."""
import asyncio
import json
import os
import secrets
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from ..contracts import ConfirmRequest
from ..core.jsonstore import JsonStore
from ..proxy.claude_code import find_cli
from ..tools.kit import tool

TOOLS = [
    tool("claude_code", "Delegate an editing task in a specific Windows project to the owner's local Claude Code CLI. "
         "The user approves the folder and task. The CLI can read and edit project files. Return to this job "
         "with claude_code_status. For a follow-up, supply the session returned for this chat and folder.",
         {"folder": {"type": "string"}, "task": {"type": "string"}, "session": {"type": "string"}}, ["folder", "task"]),
    tool("claude_code_status", "Inspect steps and result of this chat's Claude Code job.", {"job": {"type": "integer"}}, ["job"]),
    tool("claude_code_stop", "Stop this chat's active Claude Code job.", {"job": {"type": "integer"}}, ["job"]),
]


@dataclass
class Job:
    chat: str
    session: str
    state: str = "running"
    steps: list = field(default_factory=list)
    result: str = ""
    runner: asyncio.Task | None = None

    def json(self, number):
        return {"job": number, "session": self.session, "state": self.state, "steps": self.steps[-20:], "result": self.result}


def project(files, raw):
    path = files.normalize(str(raw or ""))
    problem = files._shape_error(path)
    if problem:
        raise ValueError(problem)
    root = Path(files.resolve(path))
    if not root.is_dir() or files.too_broad(str(root)) or files.blocked_reason(str(root)) or not files.allowed_root(str(root)):
        raise ValueError("Select a specific local project folder permitted in Dictator.")
    return root


async def run_cli(exe, root, prompt, resume, job):
    command = [exe, "-p", "--restricted", "--strict-mcp-config", "--disable-slash-commands",
               "--tools", "Read,Edit,Write,Glob,Grep", "--disallowedTools", "mcp__*", "--permission-mode", "acceptEdits",
               "--output-format", "stream-json", "--verbose", "--resume" if resume else "--session-id", job.session]
    process = await asyncio.create_subprocess_exec(*command, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, limit=4 * 1024 * 1024,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        async with asyncio.timeout(1800):
            process.stdin.write(prompt.encode("utf-8"))
            await process.stdin.drain()
            process.stdin.close()
            async for line in process.stdout:
                try:
                    event = json.loads(line)
                except (UnicodeDecodeError, ValueError):
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "assistant":
                    for part in (event.get("message") or {}).get("content") or []:
                        if isinstance(part, dict) and part.get("type") == "tool_use":
                            job.steps = [*job.steps[-19:], str(part.get("name", ""))[:64]]
                if event.get("type") == "result":
                    job.result = str(event.get("result", ""))[:20000]
                    job.state = "failed" if event.get("is_error") else "finished"
            code = await process.wait()
            if code or job.state == "running":
                job.state = "failed"
                if not job.result:
                    job.result = f"Claude Code exited with code {code}. Check its local login and restricted-mode support."
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


class CodeJobs:
    def __init__(self, confirm, files, state):
        self.confirm, self.files = confirm, files
        self.sessions = JsonStore(state)
        self.jobs = {}

    async def run(self, exe, directory, prompt, resume, job):
        try:
            await run_cli(exe, directory, prompt, resume, job)
        except asyncio.CancelledError:
            job.state = "stopped"
            raise
        except (OSError, ValueError, TimeoutError) as e:
            job.state, job.result = "failed", str(e) or type(e).__name__

    async def call(self, action, args, ctx):
        if not ctx.chat or ctx.source != "chat":
            raise ValueError("Open a conversation to delegate work on a Windows project.")
        if action != "claude_code":
            number = args.get("job")
            job = self.jobs.get(number) if type(number) is int else None
            if not job or job.chat != ctx.chat:
                raise ValueError("Unknown Claude Code job in this chat.")
            if action == "claude_code_stop" and job.runner and not job.runner.done():
                job.runner.cancel()
                await asyncio.gather(job.runner, return_exceptions=True)
                job.state = "stopped"
            return job.json(number)
        if ctx.plan:
            raise ValueError("Finish plan mode before delegating edits.")
        prompt = args.get("task")
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 16000:
            raise ValueError("Supply a project task of 1 to 16000 characters.")
        directory = project(self.files, args.get("folder"))
        exe = find_cli()
        if not exe or os.name == "nt" and Path(exe).suffix.lower() != ".exe":
            raise ValueError("Install the native Claude Code executable for Windows first.")
        resume = args.get("session")
        origin = {"chat": ctx.chat, "folder": str(directory)}
        if resume is not None and (not isinstance(resume, str) or self.sessions.value.get(resume) != origin):
            raise ValueError("This session belongs to a different chat or project.")
        approved = await self.confirm(ConfirmRequest("code-project", "Let Claude Code edit this project?",
            f"{directory}\n\n{prompt}\n\nThe installed CLI sends project context to its configured model.",
            allow_always=False, chat=ctx.chat))
        if approved.answer != "approved":
            raise ValueError("The owner declined the project task.")
        if project(self.files, args.get("folder")) != directory:
            raise ValueError("The project folder changed during approval.")
        active = [j for j in self.jobs.values() if j.runner and not j.runner.done()]
        if len(active) >= 3 or any(self.sessions.value.get(j.session, {}).get("folder") == str(directory) for j in active):
            raise ValueError("Wait for the running project job or stop it first.")
        if len(self.jobs) >= 40:
            del self.jobs[next(i for i, j in self.jobs.items() if j not in active)]
        session = resume or str(uuid4())
        self.sessions.update(lambda values: {**values, session: origin})
        number = secrets.randbits(52)
        job = self.jobs[number] = Job(ctx.chat, session)
        job.runner = asyncio.create_task(self.run(exe, directory, prompt, bool(resume), job))
        await asyncio.wait({job.runner}, timeout=1)
        return job.json(number)

    async def close(self):
        tasks = [j.runner for j in self.jobs.values() if j.runner]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
