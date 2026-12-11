"""DockerRuntime: Hermes in an isolated container (docs/ARCHITECTURE.md, docs/study/01 §5).

  dictator-local-relay  python:3.12-slim, holds the per-boot proxy tokens, publishes Hermes on 127.0.0.1:<port>
  dictator-local-agent  dictator-local-agent:base, --network none (internet off) or bridge + NET_ADMIN (internet on)
  dictator-local-run    named volume shared at /run/harness (AF_UNIX sockets replace vsock)

The container's writable layer is the agent's disk; `docker commit` keeps the before-reset copy (7 days).
"""
from __future__ import annotations

import asyncio
import hashlib
import shutil
import ssl
import sys
import time
from importlib import resources
from pathlib import Path

from ..core.harness import Harness
from ..core.jsonstore import JsonStore
from . import toolbox
from .docker import Docker, DockerError
from .runtime import AgentRuntime, free_port

AGENT = "dictator-local-agent"
RELAY = "dictator-local-relay"
VOLUME = "dictator-local-run"
IMAGE_VERSION = "2"


def docker_context_dir(name: str) -> Path:
    """docker/agent and docker/relay ship inside the package data in a build, or at the repo root in dev."""
    here = Path(__file__).resolve()
    for root in (here.parents[3], here.parents[2]):
        candidate = root / "docker" / name
        if (candidate / "Dockerfile").exists():
            return candidate
    packaged = resources.files("dictator") / "docker" / name
    return Path(str(packaged))


def build_context(name: str, scratch: Path) -> Path:
    """The folder to `docker build` from. A dev checkout that already holds CA exports in docker/agent/certs/ is
    used as is. Otherwise (an installed Dictator: the packaged context is read-only and ships no certificates) the
    context is copied to `scratch` and every root CA this PC trusts is added, so a TLS-inspecting company proxy
    that Windows trusts is trusted by apt, pip, uv and git inside the image too."""
    src = docker_context_dir(name)
    if name != "agent" or any((src / "certs").glob("*.crt")):
        return src
    dest = scratch / "docker-context" / name
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(src, dest)
    certs = dest / "certs"
    certs.mkdir(exist_ok=True)
    if sys.platform == "win32":
        for der, encoding, _trust in ssl.enum_certificates("ROOT"):
            if encoding == "x509_asn":
                pem = ssl.DER_cert_to_PEM_cert(der)
                name = f"win-{hashlib.sha1(der).hexdigest()[:16]}.crt"
                (certs / name).write_bytes(pem.encode("ascii"))            # LF, as update-ca-certificates wants
    return dest


class DockerRuntime(AgentRuntime):
    mode = "docker"

    def __init__(self, harness: Harness):
        super().__init__(harness)
        self.docker = Docker(harness.config.dockerContext)
        self.toolbox = JsonStore(harness.paths.state_file("docker-toolbox.json"))
        self.package_lock = asyncio.Lock()
        self._logs: asyncio.Task | None = None

    @property
    def base_image(self) -> str:
        return toolbox.image_name(self.h.config.agentImage, self.toolbox.value)

    async def _build_toolbox(self, spec):
        if not self.h.config.internet or self.h.config.lockdown:
            raise ValueError("Package downloads require internet access in the agent settings.")
        repository = self.h.config.agentImage
        target = toolbox.image_name(repository, spec)
        await self.docker.run("build", "--progress=plain", "-t", target, "-", timeout=280,
                              input=toolbox.recipe(repository + ":base", spec))
        return target

    async def add_packages(self, updates):
        async with self.package_lock:
            current = self.toolbox.value
            combined = toolbox.merge(current, updates)
            target = toolbox.image_name(self.h.config.agentImage, combined)
            if not await self.docker.image_exists(self.h.config.agentImage + ":base"):
                raise ValueError("Provision the Docker agent first.")
            if combined != current or not await self.docker.image_exists(target):
                await self._build_toolbox(combined)
                self.toolbox.replace(combined)
            return {"packages": combined, "image": target, "applies_to": "new containers and clean resets"}

    @property
    def relay_image(self) -> str:
        return f"{self.h.config.relayImage}:latest"

    async def installed(self) -> bool:
        return await self.docker.image_exists(self.base_image) and await self.docker.image_exists(self.relay_image)

    async def _build(self, ref: str, context: Path, label: str) -> None:
        self.h.log("runtime", f"building {ref} from {context}")
        steps = 0
        async for line in self.docker.stream("build", "--progress=plain", "-t", ref, str(context)):
            if line.startswith("#") and " [" in line and "/" in line.split(" [", 1)[1][:8]:
                steps += 1
                self.h.set_status(detail=f"{label}: {line.split(' ', 1)[1][:120]}")
            if "ERROR" in line:
                self.h.log("build", line)

    async def install(self) -> None:
        if not await self.docker.available():
            raise RuntimeError("Docker Desktop ishlamayapti. Uni ishga tushiring.")
        if not await self.docker.image_exists(self.relay_image):
            await self._build(self.relay_image, build_context("relay", self.h.paths.cache), "Relay")
        stock = self.h.config.agentImage + ":base"
        if not await self.docker.image_exists(stock):
            await self._build(stock, build_context("agent", self.h.paths.cache), "Agent tasviri")
        async with self.package_lock:
            if self.base_image != stock and not await self.docker.image_exists(self.base_image):
                await self._build_toolbox(self.toolbox.value)
        (self.h.paths.vm / "image.json").write_text(f'{{"version": {IMAGE_VERSION}}}\n', encoding="utf-8")

    async def _wanted_network(self) -> list[str]:
        return ["--network", "bridge", "--cap-add", "NET_ADMIN"] if self.h.config.internet else ["--network", "none"]

    async def _ensure_agent_container(self) -> None:
        cfg = self.h.config
        info = await self.docker.inspect(AGENT)
        wanted_net = "bridge" if cfg.internet else "none"
        if info is not None:
            net = info.get("HostConfig", {}).get("NetworkMode", "")
            if net != wanted_net:
                # Network mode can't change on an existing container: keep its disk, recreate.
                self.h.log("runtime", f"internet {'on' if cfg.internet else 'off'}: recreating the agent container")
                await self.docker.stop(AGENT)
                await self.docker.commit(AGENT, f"{cfg.agentImage}:current")
                await self.docker.rm(AGENT)
                await self._create(f"{cfg.agentImage}:current")
            else:
                await self.docker.update_limits(AGENT, cfg.cpus, cfg.memoryMB)
            return
        image = f"{cfg.agentImage}:current" if await self.docker.image_exists(f"{cfg.agentImage}:current") \
            else self.base_image
        await self._create(image)

    async def _create(self, image: str) -> None:
        cfg = self.h.config
        args = ["create", "--name", AGENT, "--hostname", "dictator-local-agent", "--init=false",
                "-v", f"{VOLUME}:/run/harness", "--cpus", str(cfg.cpus), "--memory", f"{cfg.memoryMB}m",
                "--memory-swap", f"{int(cfg.memoryMB * 1.5)}m", "--pids-limit", "4096",
                "--label", "dictator=agent", "--stop-timeout", "20", *(await self._wanted_network()), image]
        await self.docker.run(*args, timeout=120)

    async def _start_relay(self) -> None:
        port, relay_token, root_token = self.proxy_endpoint()
        await self.docker.rm(RELAY)
        self.api_port = free_port()
        await self.docker.run(
            "run", "-d", "--name", RELAY, "--label", "dictator=relay", "--restart", "no",
            "-v", f"{VOLUME}:/run/harness", "--add-host", "host.docker.internal:host-gateway",
            "-e", f"PROXY_PORT={port}", "-e", f"RELAY_TOKEN={relay_token}", "-e", f"ROOT_TOKEN={root_token}",
            "-e", "FORWARDS=8642=agent.sock,8643=whisper.sock,8644=tinyasr.sock,8888=memory.sock",
            "-p", f"127.0.0.1:{self.api_port}:8642", self.relay_image, timeout=120)

    async def _boot(self) -> None:
        if not await self.docker.available():
            raise RuntimeError("Docker Desktop ishlamayapti")
        proxy = self._proxy()
        proxy.rotate_tokens()
        await self.docker.ensure_volume(VOLUME)
        await self._start_relay()
        await self._ensure_agent_container()
        state = await self.docker.state(AGENT)
        if state == "running":
            await self.docker.stop(AGENT)
        await self.docker.start(AGENT)
        self._follow_logs()

    def _follow_logs(self) -> None:
        if self._logs and not self._logs.done():
            self._logs.cancel()
        console = self.h.paths.vm / "console.log"
        if console.exists():
            console.replace(self.h.paths.vm / "console.previous.log")

        async def follow() -> None:
            try:
                with console.open("a", encoding="utf-8") as f:
                    async for line in self.docker.stream("logs", "-f", "--since", "1s", "--timestamps", AGENT):
                        f.write(line + "\n")
                        f.flush()
            except (DockerError, asyncio.CancelledError):
                pass

        self._logs = asyncio.create_task(follow())

    async def _halt(self) -> None:
        if self._logs:
            self._logs.cancel()
            self._logs = None
        await self.docker.stop(AGENT, grace=20)
        await self.docker.rm(RELAY)

    async def reset(self) -> None:
        await self.stop()
        cfg = self.h.config
        if await self.docker.inspect(AGENT):
            stamp = time.strftime("%Y%m%d")
            await self.docker.commit(AGENT, f"{cfg.agentImage}:before-reset",
                                     {"dictator.beforeReset": stamp})
            await self.docker.rm(AGENT)
        await self.docker.rmi(f"{cfg.agentImage}:current")
        self.h.paths.state_file("sessions.json").unlink(missing_ok=True)
        self.h.log("runtime", "agent reset to the clean image (previous disk kept as :before-reset)")

    async def exec(self, cmd: list[str], user: str = "hermes", timeout: float = 120):
        return await self.docker.exec(AGENT, cmd, user=user, timeout=timeout)
