"""Agent runtimes: where Hermes runs (port of Harness+Lifecycle / HarnessVirtualMachine).

  NativeRuntime (agent/native.py) - Hermes on Windows itself, full control of the PC (default).
  DockerRuntime (this file)       - Hermes in the `dictator-agent` container behind `dictator-relay` (isolated).

Both expose the same small surface to the rest of the app and register `harness.components["runtime"]`.
Lifecycle rules kept from upstream (docs/study/01 §3): crash marker `vm/running`, boot readiness 180 s with up
to 3 restarts, health probe every 15 s ("not responding" after 3 failures, restart after 8).
"""
from __future__ import annotations

import asyncio
import secrets
import socket
import time
from abc import ABC, abstractmethod
from pathlib import Path

from ..app.i18n import tr
from ..core.harness import Harness
from ..guest.bootstrap import bootstrap_script
from ..guest.provider import GuestFileSet

BOOT_READY_TIMEOUT = 180
BOOT_RESTARTS = 3
HEALTH_INTERVAL = 15
HEALTH_SLOW = 3
HEALTH_RESTART = 8


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def random_key() -> str:
    return secrets.token_hex(24)  # 48 hex chars, as Harness.randomKey()


class GuestFilesAdapter:
    """contracts.GuestFiles for the proxy (docker mode fetches everything through it)."""

    def __init__(self, harness: Harness, runtime: AgentRuntime):
        self.h = harness
        self.runtime = runtime
        self.files = GuestFileSet(lambda: harness.config, lambda: harness.tool_services,
                                  lambda: getattr(harness.components.get("plugins"), "guide", lambda: "")())

    def bootstrap_sh(self) -> str:
        return bootstrap_script(self.h.config, self.runtime.api_key, services=sorted(self.h.tool_services),
                                guard_digests=self.files.guard_digests())

    def maintenance_sh(self) -> str | None:
        return self.runtime.maintenance_script()

    def file(self, name: str) -> bytes | None:
        return self.files.file(name)

    def on_guest_log(self, line: str) -> None:
        self.runtime.on_guest_line(line)


class AgentRuntime(ABC):
    mode = "base"

    def __init__(self, harness: Harness):
        self.h = harness
        self.api_key = random_key()
        self.api_port: int | None = None
        self.marker: Path = harness.paths.vm / "running"
        self._watch: asyncio.Task | None = None
        self._failures = 0
        self._stopping = False
        self.guest_files = GuestFilesAdapter(harness, self)

    # --- what the rest of the app uses ---
    def endpoint(self) -> tuple[str, str] | None:
        if self.api_port is None or self.h.status.phase not in ("starting", "ready"):
            return None
        return f"http://127.0.0.1:{self.api_port}", self.api_key

    @abstractmethod
    async def installed(self) -> bool: ...

    @abstractmethod
    async def install(self) -> None:
        """Provision: build images / install Hermes. Reports progress through harness.set_status."""

    @abstractmethod
    async def _boot(self) -> None:
        """Start the agent processes for this boot (api_key and api_port already chosen)."""

    @abstractmethod
    async def _halt(self) -> None: ...

    async def reset(self) -> None:
        """Back to a clean agent (upstream: disk from the clean snapshot); sessions are forgotten."""
        await self.stop()
        self.h.paths.state_file("sessions.json").unlink(missing_ok=True)

    def maintenance_script(self) -> str | None:
        return None

    def on_guest_line(self, line: str) -> None:
        self.h.log("guest", line)
        if line.startswith(("provision:", "plugin ")):
            self.h.set_status(detail=line)

    # --- lifecycle ---
    def _proxy(self):
        proxy = self.h.components.get("proxy")
        if proxy is None:
            raise RuntimeError("the proxy is not installed")
        return proxy

    def boot_ready_timeout(self) -> int:
        return BOOT_READY_TIMEOUT

    async def start(self) -> bool:
        if self.h.status.phase in ("starting", "ready"):
            return True
        self._stopping = False
        if not await self.installed():
            self.h.set_status("provisioning", tr("runtime.provision"))
            try:
                await self.install()
            except Exception as e:
                self.h.set_status("failed", tr("runtime.install_failed", error=e))
                self.h.log("runtime", f"install failed: {e!r}")
                return False
        link = self.h.agent_link
        for attempt in range(1, BOOT_RESTARTS + 2):
            timeout = self.boot_ready_timeout()
            self.api_key = random_key()
            self.api_port = None
            self.h.set_status("starting", tr("runtime.boot", attempt=attempt, total=BOOT_RESTARTS + 1))
            self.marker.write_text(f"booting {attempt} {self.mode} {int(time.time())}\n", encoding="utf-8")
            try:
                await self._boot()
            except Exception as e:
                self.h.log("runtime", f"boot failed: {e!r}")
                self.h.set_status("failed", tr("runtime.boot_failed", error=e))
                return False
            if link is not None and await link.wait_ready(timeout):
                self.marker.write_text("ready\n", encoding="utf-8")
                self.h.set_status("ready", "")
                self.h.log("runtime", f"agent ready ({self.mode}) on 127.0.0.1:{self.api_port}")
                self._watch = asyncio.create_task(self._health_watch())
                return True
            self.h.log("runtime", f"agent did not answer within {timeout} s (attempt {attempt})")
            await self._halt()
        self.h.set_status("failed", tr("runtime.timeout"))
        return False

    async def stop(self) -> None:
        self._stopping = True
        if self._watch:
            self._watch.cancel()
            self._watch = None
        if self.h.status.phase in ("ready", "starting", "failed"):
            self.h.set_status("stopping", "")
        try:
            await self._halt()
        finally:
            self.marker.unlink(missing_ok=True)
            self.api_port = None
            self.h.set_status("stopped", "")

    async def restart(self) -> bool:
        await self.stop()
        return await self.start()

    async def _health_watch(self) -> None:
        link = self.h.agent_link
        while not self._stopping:
            await asyncio.sleep(HEALTH_INTERVAL)
            ok = link is not None and await link.ready()
            if ok:
                if self._failures >= HEALTH_SLOW:
                    self.h.set_status("ready", "")
                self._failures = 0
                continue
            self._failures += 1
            if self._failures == HEALTH_SLOW:
                self.h.set_status("ready", tr("runtime.slow"))
            if self._failures >= HEALTH_RESTART:
                self.h.log("runtime", "agent stopped answering; restarting")
                self._failures = 0
                asyncio.create_task(self.restart())
                return

    def proxy_endpoint(self) -> tuple[int, str, str]:
        proxy = self._proxy()
        return proxy.port, proxy.relay_token, proxy.root_token
