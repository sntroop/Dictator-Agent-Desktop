"""Automations, timers, loops, goals, plan mode, background tasks, custom agents, groups, chat ties, app hooks and
missions (study 06 §5).

`install(harness)` registers `harness.components["automation"]` (an `AutomationHub`) and
`harness.components["hooks"]` (event sources call `emit()` / `transform()` on it), and starts one scheduler task per
store on the harness loop. Turns run through `harness.turns`; results are posted with `harness.deliver`.
"""
from __future__ import annotations

import asyncio
from typing import Any

from ..core.monitoring import MonitorFeed
from .agents import CustomAgents
from .automations import Automations
from .common import AutomationError, Runner
from .dashboard import DashboardStore
from .goals import ChatGoals
from .groups import AgentGroups
from .hooks import AppHooks
from .loops import ChatLoops
from .missions import Missions
from .tasks import BackgroundTasks
from .timers import ChatTimers

__all__ = ["AutomationError", "AutomationHub", "install"]


class AutomationHub:
    def __init__(self, harness: Any):
        self.harness = harness
        state = harness.paths.state_file
        self.dashboard = DashboardStore(state("monitor-dashboard.json"))
        self.runner = Runner(harness)
        self.runner.monitor_feed = MonitorFeed()
        self.agents = CustomAgents(state("agents.json"), self.runner)
        self.automations = Automations(state("automations.json"), self.runner, self.agents)
        self.timers = ChatTimers(state("timers.json"), self.runner)
        self.loops = ChatLoops(state("loops.json"), self.runner,
                               agent_exists=lambda agent_id: self.agents.find(agent_id) is not None)
        self.tasks = BackgroundTasks(state("tasks.json"), self.runner, self.agents)
        self.goals = ChatGoals(state("goals.json"), self.runner, busy=self.tasks.busy)
        self.groups = AgentGroups(state("groups.json"), self.runner, self.agents)
        self.hooks = AppHooks(state("hooks.json"), self.runner, self.agents)
        self.missions = Missions(state("missions.json"), self.runner)
        self.agents.on_removed.append(self._agent_removed)
        self._loops: list[asyncio.Task] = []

    def _agent_removed(self, agent_id: int) -> None:
        self.loops.remove_for_agent(agent_id)
        for chat, goal in list(self.goals.goals.items()):
            if goal.agent == str(agent_id):
                self.goals.clear(chat)

    def acting_watch(self, session_key: str) -> str | None:
        """contracts.ActingWatches: the watched chat when this session runs a watch the user set to act."""
        item = self.automations.acting_watch(session_key)
        return item.chat if item is not None else None

    def acting_scope(self, session_key: str) -> Any:
        """contracts.ActingWatches: the acting watch's run in progress in this session, or None."""
        return self.automations.acting_scope(session_key)

    def chat_for_session(self, session_key: str) -> str | None:
        """Which chat a detached session reports to (automations, tasks, missions), for caller attribution."""
        found = self.automations.chat_for_session(session_key)
        if found:
            return found
        task = self.tasks.find_session(session_key)
        if task is not None:
            return task.chat
        if session_key.startswith("mission-"):
            parts = session_key.split("-")
            if len(parts) > 1 and parts[1].isdigit():
                mission = self.missions.store.find(int(parts[1]))
                return mission.chat if mission else None
        return None

    # --- scheduler ---
    async def start(self) -> None:
        self.timers.start()
        self.hooks.start()
        self.goals.start()
        self.tasks.resume_interrupted()
        loop = asyncio.get_running_loop()
        self._loops = [
            loop.create_task(self._every(15.0, self.automations.tick, "automations")),
            loop.create_task(self._every(5.0, self.timers.tick, "timers")),
            loop.create_task(self._every(30.0, self.missions.tick, "missions")),
            loop.create_task(self._loop_ticks()),
        ]

    async def stop(self) -> None:
        for task in self._loops:
            task.cancel()
        await asyncio.gather(*self._loops, return_exceptions=True)
        self._loops = []
        await self.automations.stop()
        self.timers.stop()
        await self.hooks.stop()
        await self.goals.stop()
        await self.tasks.shutdown()

    async def _every(self, seconds: float, tick: Any, name: str) -> None:
        while True:
            try:
                tick()
            except Exception as e:  # one bad record must not stop the scheduler
                self.harness.log(name, f"tick failed: {e!r}")
            await asyncio.sleep(seconds)

    async def _loop_ticks(self) -> None:
        while True:
            try:
                self.loops.tick()
            except Exception as e:
                self.harness.log("loops", f"tick failed: {e!r}")
            await asyncio.sleep(self.loops.sleep_after_tick())


def install(harness: Any) -> AutomationHub:
    hub = AutomationHub(harness)
    harness.components["automation"] = hub
    harness.components["hooks"] = hub.hooks
    harness.on_startup(hub.start)
    harness.on_shutdown(hub.stop)
    return hub
