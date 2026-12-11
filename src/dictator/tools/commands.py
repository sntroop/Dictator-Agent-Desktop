"""Chat commands for memory, automation, plugins and secrets (port of Commands/*.swift, study 06 §5.17).

`handle_command` is a `contracts.CommandHandler`: `async (harness, text, chat) -> {"handled": True, "reply"} | None`.
Installed plugins' own commands (`/notes budget`) can't be answered here: they become a prompt for the agent, returned
as `{"handled": False, "prompt": ...}` for a turns pipeline that supports it (None otherwise is equivalent).
"""
from __future__ import annotations

from typing import Any

from ..automation import loops as loop_mod
from ..automation.common import AutomationError, short
from ..automation.text import tr
from ..memory import KINDS, MemoryError_


def _reply(text: str) -> dict[str, Any]:
    return {"handled": True, "reply": text}


async def handle_command(harness: Any, text: str, chat: str | None) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped.startswith("/"):
        return None
    word, _, rest = stripped.partition(" ")
    word = word.lower().split("@", 1)[0]
    rest = rest.strip()
    try:
        handler = COMMANDS.get(word)
        if handler is not None:
            return await handler(harness, rest, chat)
        return await _plugin_command(harness, word[1:], rest)
    except (AutomationError, MemoryError_, ValueError) as e:
        return _reply(str(e))


def _hub(harness: Any) -> Any:
    hub = harness.components.get("automation")
    if hub is None:
        raise AutomationError("automation is not available")
    return hub


# ---------------------------------------------------------------- loops and goals

async def _loop(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    if not chat:
        return _reply(tr("loop.usage", harness=harness))
    loops = _hub(harness).loops
    command = loop_mod.parse(rest)
    if command.action == "invalid":
        return _reply(tr(command.error or "loop.usage", harness=harness))
    if command.action == "list":
        items = loops.for_chat(chat)
        if not items:
            return _reply(tr("loop.none", harness=harness) + "\n\n" + tr("loop.usage", harness=harness))
        return _reply("\n".join(f"#{x.id} · {x.pace_text} · {x.title}" + (f" — {x.reason}" if x.reason else "")
                                for x in items))
    if command.action == "stop_all":
        return _reply(tr("loop.stopped.all", loops.stop_all(chat), harness=harness))
    if command.action == "stop":
        target = command.id
        if target is None:
            items = loops.for_chat(chat)
            if len(items) != 1:
                return _reply(tr("loop.stop.usage", harness=harness))
            target = items[0].id
        return _reply(tr("loop.stopped", target, harness=harness) if loops.stop(target, chat)
                      else tr("loop.not.found", harness=harness))
    loop = loops.start(chat, command.prompt, command.interval)
    pace = (tr("loop.every", loop_mod.describe(loop.interval), harness=harness) if loop.interval
            else tr("loop.self.paced", harness=harness))
    message = tr("loop.started", loop.id, pace, short(loop.prompt), harness=harness)
    if command.note:
        a, b = command.note.split("|", 1)
        message += "\n" + tr("loop.rounded", a, b, harness=harness)
    return {**_reply(message), "loop_id": loop.id}


async def _goal(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    if not chat:
        return _reply(tr("goal.usage", harness=harness))
    reply = await _hub(harness).goals.handle(chat, ("/goal " + rest).strip())
    return _reply(reply or tr("goal.usage", harness=harness))


# ---------------------------------------------------------------- memory

def _memory_manager(harness: Any) -> Any:
    manager = harness.components.get("memory")
    if manager is None:
        raise MemoryError_("memory is not available")
    return manager


async def _memory(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    manager = _memory_manager(harness)
    words = rest.lower().split()
    if words[:1] == ["review"]:
        return _reply(tr("memory.reviewed", await manager.review(force=True), harness=harness))
    if words[:1] == ["clear"]:
        if words[1:2] != ["confirm"]:
            return _reply(tr("memory.clear.confirm", harness=harness))
        await manager.clear()
        return _reply(tr("memory.cleared", harness=harness))
    kind = words[0] if words and words[0] in KINDS else None
    items = manager.list(kind)
    if not items:
        return _reply(tr("memory.empty", harness=harness))
    lines = [f"#{i['id']} [{i['kind']}] {i['text']}" for i in items[-60:]]
    return _reply(tr("memory.header", len(items), harness=harness) + "\n" + "\n".join(lines))


async def _recall(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    found = await _memory_manager(harness).store.search(rest, 10)
    if not found:
        return _reply(tr("memory.nothing", harness=harness))
    return _reply("\n".join(f"#{i.id} [{i.kind}] {i.text}" for i in found))


async def _remember(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    item = _memory_manager(harness).remember(rest, "fact", "command")
    return _reply(tr("memory.saved", item.id, harness=harness))


async def _forget(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    target = rest.lstrip("#")
    if not target.isdigit():
        return _reply(tr("usage", "/forget <id>", harness=harness))
    if not _memory_manager(harness).forget(int(target)):
        return _reply(tr("not.found", f"#{target}", harness=harness))
    return _reply(tr("memory.forgot", target, harness=harness))


# ---------------------------------------------------------------- tasks, automations, agents, hooks

async def _tasks(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    tasks = _hub(harness).tasks
    words = rest.split()
    if words[:1] == ["stop"] and len(words) == 2 and words[1].lstrip("#").isdigit():
        task_id = int(words[1].lstrip("#"))
        return _reply(tr("task.stopped", task_id, harness=harness) if tasks.stop(task_id)
                      else tr("not.found", f"#{task_id}", harness=harness))
    items = tasks.all[-15:]
    if not items:
        return _reply(tr("tasks.none", harness=harness))
    return _reply("\n".join(f"#{t.id} · {t.status} · {t.title}" + (f" ({t.agentName})" if t.agentName else "")
                            for t in reversed(items)))


async def _automations(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    items = _hub(harness).automations.all
    if not items:
        return _reply(tr("automations.none", harness=harness))
    lines = []
    for a in items:
        when = "⏸" if a.paused else a.nextRun
        lines.append(f"#{a.id} · {a.kind} · {a.title} · {when}")
    return _reply("\n".join(lines))


async def _pause_resume(harness: Any, rest: str, chat: str | None, paused: bool) -> dict[str, Any]:
    target = rest.lstrip("#")
    if not target.isdigit():
        return _reply(tr("usage", "/pause <id>" if paused else "/resume <id>", harness=harness))
    item = _hub(harness).automations.pause(int(target), paused)
    return _reply(tr("paused" if paused else "resumed", item.id, harness=harness))


async def _pause(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    return await _pause_resume(harness, rest, chat, True)


async def _resume(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    return await _pause_resume(harness, rest, chat, False)


async def _cancel(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    target = rest.lstrip("#")
    if not target.isdigit():
        return _reply(tr("usage", "/cancel <id>", harness=harness))
    removed = _hub(harness).automations.remove(int(target))
    return _reply(tr("removed", target, harness=harness) if removed else tr("not.found", f"#{target}",
                                                                              harness=harness))


async def _agents(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    agents = _hub(harness).agents
    words = rest.split(maxsplit=1)
    if words[:1] == ["remove"] and len(words) == 2:
        agent = agents.remove(words[1])
        return _reply(tr("removed", agent.name, harness=harness))
    items = agents.visible()
    if not items:
        return _reply(tr("agents.none", harness=harness))
    return _reply("\n".join(f"{a.shown_avatar['emoji']} #{a.id} {a.name} — {a.json()['role']}" for a in items))


async def _ask(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    name, _, message = rest.partition(" ")
    if not name or not message.strip():
        return _reply(tr("usage", "/ask <agent> <message>", harness=harness))
    answer = await _hub(harness).agents.ask(name, message, caller="The user", chat=chat)
    return _reply(f"**{answer['agent']}:** {answer['answer']}")


async def _hooks(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    items = _hub(harness).hooks.all
    if not items:
        return _reply(tr("hooks.none", harness=harness))
    return _reply("\n".join(f"#{h.id} · {h.event} · {h.title}" + (" ⏸" if h.paused else "") for h in items))


async def _kick(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    hub = _hub(harness)
    agent = hub.agents.find(rest)
    if agent is None or not chat:
        return _reply(tr("not.found", rest, harness=harness))
    target = chat.rsplit("-", 1)[-1] if not chat.lstrip("-").isdigit() else chat
    changed = hub.hooks.remove_from_chat(agent.id, target)
    return _reply(tr("removed", agent.name, harness=harness) if changed else tr("not.found", agent.name,
                                                                                harness=harness))


async def _timers(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    items = _hub(harness).timers.pending(chat)
    if not items:
        return _reply(tr("timer.none", harness=harness))
    return _reply("\n".join(f"⏰ #{t.id} · {t.json()['seconds_left']} s · {short(t.message, 60)}" for t in items))


async def _missions(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    items = _hub(harness).missions.list("open")
    if not items:
        return _reply(tr("not.found", "missions", harness=harness))
    return _reply("\n".join(f"🎯 #{m.id} · {m.status} · {m.title}" for m in items))


# ---------------------------------------------------------------- plugins and secrets

def _plugins_manager(harness: Any) -> Any:
    manager = harness.components.get("plugins")
    if manager is None:
        raise AutomationError("plugins are not available")
    return manager


async def _plugins(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    manager = _plugins_manager(harness)
    installed = manager.installed()
    items = manager.all()
    if not items:
        return _reply(tr("plugins.none", harness=harness))
    return _reply("\n".join(f"{'✅' if i.id in installed else '▫️'} {i.id} — {i.summary}" for i in items))


async def _plugin(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    from .plugins import ManifestError, parse
    try:
        manifest = parse(rest)
    except ManifestError as e:
        return _reply(str(e))
    path = _plugins_manager(harness).save_custom(manifest)
    return _reply(f"✅ {manifest.id} ({path.name})")


async def _install(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    result = await _plugins_manager(harness).install_in_vm(rest.strip().lower(), chat)
    return _reply(("✅ " if result["installed"] else "⚠️ ") + result["id"] + (
        "" if result["installed"] else "\n" + result.get("output", "")[-800:]))


async def _uninstall(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    result = _plugins_manager(harness).remove(rest.strip().lower())
    return _reply(f"🗑 {rest.strip()} — {result}")


async def _secrets(harness: Any, rest: str, chat: str | None) -> dict[str, Any]:
    requests = harness.components.get("secret_requests")
    if requests is None:
        raise AutomationError("secrets are not available")
    words = rest.split()
    if words[:1] == ["remove"] and len(words) == 2:
        name = words[1].upper()
        return _reply(tr("removed", name, harness=harness) if requests.remove(name)
                      else tr("not.found", name, harness=harness))
    names = requests.names()
    if not names:
        return _reply(tr("secrets.none", harness=harness))
    return _reply("🔑 " + ", ".join(names))


async def _plugin_command(harness: Any, name: str, rest: str) -> dict[str, Any] | None:
    manager = harness.components.get("plugins")
    if manager is None:
        return None
    for _plugin_id, command in manager.commands():
        if command.name == name:
            return {"handled": False, "prompt": command.expand(rest)}
    return None


COMMANDS = {
    "/loop": _loop, "/goal": _goal, "/memory": _memory, "/recall": _recall, "/remember": _remember,
    "/forget": _forget, "/tasks": _tasks, "/automations": _automations, "/pause": _pause, "/resume": _resume,
    "/cancel": _cancel, "/agents": _agents, "/ask": _ask, "/hooks": _hooks, "/kick": _kick, "/timers": _timers,
    "/missions": _missions, "/plugins": _plugins, "/plugin": _plugin, "/install": _install,
    "/uninstall": _uninstall, "/secrets": _secrets,
}
