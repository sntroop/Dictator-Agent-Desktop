"""Agent groups: groups.json (port of AgentGroups.swift, study 06 §5.8).

All members answer the user's message in parallel from their own roles; an optional discussion round lets them see
each other's answers once, and an optional summary has the lead (first member) combine them.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agents import CustomAgent, CustomAgents
from .common import AutomationError, ListStore, Runner, is_silent, iso, now

MAXIMUM = 20
MAXIMUM_MEMBERS = 8
ANSWER_TIMEOUT = 300.0


@dataclass
class AgentGroup:
    id: int
    name: str
    members: list[int]
    created: str
    discuss: bool | None = None
    summary: bool | None = None
    avatar: dict[str, Any] | None = None

    @property
    def chat_key(self) -> str:
        return f"group-{self.id}"

    def json(self, agents: CustomAgents) -> dict[str, Any]:
        names = []
        for member in self.members:
            agent = agents.find(member)
            names.append({"id": member, "name": agent.name if agent else f"#{member} (removed)"})
        return {"id": self.id, "name": self.name, "members": names, "lead": names[0]["name"] if names else None,
                "discuss": bool(self.discuss), "summary": bool(self.summary)}


class AgentGroups:
    def __init__(self, path: Path | None, runner: Runner, agents: CustomAgents):
        self.store = ListStore(path, AgentGroup)
        self.runner = runner
        self.agents = agents
        agents.on_removed.append(self._agent_removed)

    @property
    def all(self) -> list[AgentGroup]:
        return list(self.store.items)

    def find(self, ref: Any) -> AgentGroup | None:
        text = str(ref or "").strip().lstrip("#")
        if text.isdigit():
            return self.store.find(int(text))
        return next((g for g in self.store.items if g.name.lower() == text.lower()), None)

    def _members(self, refs: Any) -> list[int]:
        if not isinstance(refs, list) or not refs:
            raise AutomationError("members is required: a list of agent names or ids, the lead first")
        if len(refs) > MAXIMUM_MEMBERS:
            raise AutomationError(f"a group has at most {MAXIMUM_MEMBERS} agents")
        ids: list[int] = []
        for ref in refs:
            agent = self.agents.find(ref)
            if agent is None:
                raise AutomationError(f"no custom agent {ref}; see list_agents")
            if agent.id not in ids:
                ids.append(agent.id)
        return ids

    def create(self, name: str, members: Any, *, discuss: bool | None = None,
               summary: bool | None = None) -> AgentGroup:
        name = (name or "").strip()[:60]
        if not name:
            raise AutomationError("name is required")
        ids = self._members(members)
        with self.store.lock:
            if len(self.store.items) >= MAXIMUM:
                raise AutomationError(f"there are already {MAXIMUM} groups; remove one first")
            if any(g.name.lower() == name.lower() for g in self.store.items):
                raise AutomationError(f"there is already a group named {name}")
            group = AgentGroup(id=self.store.next_id(), name=name, members=ids, created=iso(now()) or "",
                               discuss=discuss or None, summary=summary or None)
            self.store.items.append(group)
            self.store.save()
        return group

    def update(self, ref: Any, *, name: str | None = None, members: Any = None, discuss: bool | None = None,
               summary: bool | None = None) -> AgentGroup:
        group = self.find(ref)
        if group is None:
            raise AutomationError(f"no group {ref}; see list_groups")
        with self.store.lock:
            new_name = (name or "").strip()[:60] or group.name
            if any(other.id != group.id and other.name.casefold() == new_name.casefold() for other in self.store.items):
                raise AutomationError(f"there is already a group named {new_name}")
            new_members = group.members if members is None else self._members(members)
            group.name, group.members = new_name, new_members
            if discuss is not None:
                group.discuss = discuss or None
            if summary is not None:
                group.summary = summary or None
            self.store.save()
        return group

    def remove(self, ref: Any) -> AgentGroup:
        group = self.find(ref)
        if group is None:
            raise AutomationError(f"no group {ref}; see list_groups")
        self.store.remove(group.id)
        return group

    def _agent_removed(self, agent_id: int) -> None:
        with self.store.lock:
            for group in self.store.items:
                if agent_id in group.members:
                    group.members.remove(agent_id)
            self.store.items = [g for g in self.store.items if g.members]
            self.store.save()

    # --- a group turn ---
    async def answer(self, ref: Any, text: str) -> list[dict[str, Any]]:
        """Every member answers (in parallel); then optional discussion and summary rounds.
        Returns [{agent, name, text, round, summary?}] in posting order; silent answers are left out."""
        group = self.find(ref)
        if group is None:
            raise AutomationError(f"no group {ref}")
        members = [a for a in (self.agents.find(m) for m in group.members) if a is not None]
        if not members:
            raise AutomationError("this group has no agents left")
        lowered = text.lower()
        named = [a for a in members if a.name.lower() in lowered]

        async def one(agent: CustomAgent, prompt: str) -> str:
            try:
                return (await self.runner.detached(agent.member_key(group.chat_key), prompt, chat=group.chat_key,
                                                   timeout=ANSWER_TIMEOUT)).strip()
            except Exception as e:
                return f"⚠️ {e}"

        speakers = named or members
        first = await asyncio.gather(*(one(a, a.group_prompt(text, members, bool(named))) for a in speakers))
        out = [{"agent": a.id, "name": a.name, "text": r, "round": 1}
               for a, r in zip(speakers, first, strict=True) if not is_silent(r)]
        if group.discuss and len(out) > 1:
            shared = "\n\n".join(f"{x['name']}: {x['text']}" for x in out)
            prompt = ("The other agents answered:\n" + shared + "\n\nAdd to or disagree with them once, only if it "
                      "matters; otherwise reply NO_REPLY.")
            more = await asyncio.gather(*(one(a, prompt) for a in speakers))
            out += [{"agent": a.id, "name": a.name, "text": r, "round": 2}
                    for a, r in zip(speakers, more, strict=True) if not is_silent(r)]
        if group.summary and len(out) > 1:
            lead = members[0]
            shared = "\n\n".join(f"{x['name']}: {x['text']}" for x in out)
            summary = await one(lead, f"Combine the group's answers into one short reply to the user:\n\n{shared}")
            if not is_silent(summary):
                out.append({"agent": lead.id, "name": lead.name, "text": summary, "round": 3, "summary": True})
        return out
