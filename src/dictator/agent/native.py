"""NativeRuntime: Hermes Agent running on Windows itself (the default "full control" mode).

- Installed with Hermes' official install.ps1 (pinned release) into %LOCALAPPDATA%\\DictatorLocal\\hermes, running only
  the runtime stages (prerequisites, repository, venv, python-deps, config) so the user's PATH and Start menu are
  untouched and a Hermes the user installed themselves is never affected.
- Configured each boot by applying the same settings upstream's bootstrap.sh applies, in ONE Hermes Python
  process (hermes_batch_config.py), skipping settings already applied to an unchanged config.yaml.
- `hermes gateway run` is a child process in a Windows Job Object (it dies with Dictator), listening on
  127.0.0.1:<random port> with a per-boot API key. MCP servers (harness_mcp.py) and the Hermes plugins reach the
  proxy with HARNESS_URL + HARNESS_TOKEN; the model api_key is the same per-boot token.
- The native gateway uses a per-profile home for shell expansion, guides and agent-provided secrets.
  MCP tools use the separate workspace for downloads and HARNESS_DIR for their guides.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import signal
import ssl
import subprocess
import sys
import time
from pathlib import Path

from ..app.i18n import tr
from ..core.harness import Harness
from ..core.jsonstore import atomic_write_bytes, atomic_write_json, load_json
from ..guest import bootstrap as gb
from ..guest.provider import native_patch
from .runtime import AgentRuntime, free_port

HERMES_TAG = "v0.23.6"
HERMES_COMMIT = "a6d60eda2aa6d0bf59189a79647ca8e35600a141"
HERMES_INSTALLER_SHA256 = "956ffc4d1268ea470bfbbd610666fa3190caaeb7ccd1395a05ee33832775dca5"
INSTALL_STAGES = ["prerequisites", "repository", "venv", "python-deps", "config"]
STOP_GRACE = 20
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_NEW_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0


def windows_ca_bundle(dest: Path) -> Path:
    """certifi's roots + every root/intermediate the Windows store trusts (incl. a corporate TLS-inspection CA),
    so Hermes' Python, Node and uv accept what Windows accepts."""
    import certifi

    ctx = ssl.create_default_context()
    pems = [Path(certifi.where()).read_text(encoding="utf-8")]
    if sys.platform == "win32":
        for store in ("ROOT", "CA"):
            for cert, encoding, _trust in ssl.enum_certificates(store):
                if encoding == "x509_asn":
                    pems.append(ssl.DER_cert_to_PEM_cert(cert))
    else:
        for der in ctx.get_ca_certs(binary_form=True):
            pems.append(ssl.DER_cert_to_PEM_cert(der))
    data = "\n".join(pems).encode("ascii", "ignore")
    if not dest.exists() or dest.read_bytes() != data:
        atomic_write_bytes(dest, data)
    return dest


def _write_changed(dest: Path, data: bytes) -> None:
    if not dest.exists() or dest.read_bytes() != data:
        atomic_write_bytes(dest, data)      # bytes as given: LF stays LF


class _Job:
    """A Windows Job Object that kills its processes when Dictator exits (even if it crashes)."""

    def __init__(self) -> None:
        self.handle = None
        if sys.platform != "win32":
            return
        try:
            import win32job  # type: ignore[import-not-found]

            self.handle = win32job.CreateJobObject(None, "")
            info = win32job.QueryInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation)
            info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self.handle, win32job.JobObjectExtendedLimitInformation, info)
        except Exception:  # noqa: BLE001 - without a job the process still runs; stop() kills the tree
            self.handle = None

    def add(self, pid: int) -> None:
        if self.handle is None:
            return
        try:
            import win32api  # type: ignore[import-not-found]
            import win32con  # type: ignore[import-not-found]
            import win32job  # type: ignore[import-not-found]

            h = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid)
            win32job.AssignProcessToJobObject(self.handle, h)
        except Exception:  # noqa: BLE001
            pass


class NativeRuntime(AgentRuntime):
    mode = "native"

    def __init__(self, harness: Harness):
        super().__init__(harness)
        self.home = harness.paths.home / "hermes"           # HERMES_HOME
        self.agent_dir = self.home / "hermes-agent"
        self.workspace = harness.paths.workspace             # ~ for harness_mcp.py (downloads, uploads, previews)
        self.stamp = harness.paths.vm / "native-configured.json"
        self.proc: asyncio.subprocess.Process | None = None
        self._job = _Job()
        self._reader: asyncio.Task | None = None
        self._supervisor: asyncio.Task | None = None

    @property
    def harness_dir(self) -> Path:
        """`~/.harness` as the agent sees it (guides, secrets.env, plugin guides)."""
        return self.h.paths.home / "agent-home" / ".harness"

    # ------------------------------------------------------------------ install
    @property
    def exe(self) -> Path:
        return self.agent_dir / ".hermes" / "bin" / "hermes.exe"

    def python(self) -> Path | None:
        found = sorted(self.home.glob("installs/*/environments/*/venv/Scripts/python.exe"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        return found[0] if found else None

    async def installed(self) -> bool:
        return self.exe.exists() and self.python() is not None

    def _env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        bundle = windows_ca_bundle(self.h.paths.cache / "ca-bundle.pem")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "PYTHON"))}
        if env.pop("DICTATOR_SET_OPENBLAS", None):      # the app's own BLAS cap (app.main) is not the agent's
            env.pop("OPENBLAS_NUM_THREADS", None)
        env.update({
            "HERMES_HOME": str(self.home), "UV_SYSTEM_CERTS": "1", "UV_NATIVE_TLS": "1",
            "SSL_CERT_FILE": str(bundle), "REQUESTS_CA_BUNDLE": str(bundle), "NODE_EXTRA_CA_CERTS": str(bundle),
            "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1",
        })
        env.update(extra or {})
        return env

    async def install(self) -> None:
        import httpx

        script = self.h.paths.cache / f"hermes-install-{HERMES_TAG}.ps1"
        if not script.exists() or hashlib.sha256(script.read_bytes()).hexdigest() != HERMES_INSTALLER_SHA256:
            url = f"https://raw.githubusercontent.com/NousResearch/hermes-agent/{HERMES_COMMIT}/scripts/install.ps1"
            async with httpx.AsyncClient(verify=ssl.create_default_context(), timeout=60) as c:
                r = await c.get(url)
                r.raise_for_status()
                if hashlib.sha256(r.content).hexdigest() != HERMES_INSTALLER_SHA256:
                    raise RuntimeError(f"Hermes {HERMES_TAG}: install.ps1 SHA-256 mismatch")
                atomic_write_bytes(script, r.content)
        installer_env = self._env({"HERMES_INSTALL_CHANNEL": "stable"})
        if os.name == "nt":
            # A PowerShell 7 host can export incompatible modules to the Windows PowerShell 5 installer.
            ps_modules = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/Modules"
            installer_env["PSModulePath"] = str(ps_modules)
        for i, stage in enumerate(INSTALL_STAGES, 1):
            self.h.set_status("provisioning", tr("runtime.install_stage", step=i, total=len(INSTALL_STAGES), stage=stage),
                              progress={"step": i, "total": len(INSTALL_STAGES), "stage": stage})
            proc = await asyncio.create_subprocess_exec(
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-Channel", "stable", "-Commit", HERMES_COMMIT, "-HermesHome", str(self.home), "-NonInteractive",
                "-SkipBrowser", "-SkipComputerUse", "-Stage", stage, "-Json",
                env=installer_env, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, creationflags=_NO_WINDOW)
            assert proc.stdout is not None
            tail: list[str] = []
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip()
                if line:
                    tail = (tail + [line])[-20:]
                    self.h.log("install", line[:300])
            if await proc.wait() != 0:
                raise RuntimeError(f"Hermes install stage {stage} failed: {' | '.join(tail[-3:])}")
        self.h.set_status(progress=None)

    # ------------------------------------------------------------------ configuration
    def _services(self) -> list[gb.McpService]:
        return [s for s in gb.SERVICES if s.id in self.h.tool_services]

    def settings(self, proxy_port: int, token: str) -> tuple[list[tuple[str, str]], list[str]]:
        cfg = self.h.config
        llm = f"http://127.0.0.1:{proxy_port}/llm/v1"
        ctx = str(gb.context_length(cfg))
        chatgpt = cfg.provider == "chatgpt"
        s: list[tuple[str, str]] = [
            ("model.provider", "custom"), ("model.base_url", llm), ("model.api_key", token),
            ("model.default", cfg.model)]
        for aux in ("vision", "compression"):
            s += [(f"auxiliary.{aux}.provider", "custom"), (f"auxiliary.{aux}.base_url", llm),
                  (f"auxiliary.{aux}.api_key", token), (f"auxiliary.{aux}.model", cfg.model)]
        s += [
            ("model.context_length", ctx), ("auxiliary.compression.context_length", ctx),
            ("compression.enabled", "true"), ("compression.threshold", gb.COMPRESSION_THRESHOLD),
            ("tools.tool_search.listing_max_tokens", str(gb.TOOL_LISTING_TOKENS)),
            ("tools.tool_search.defer", "[" + ", ".join(gb.DEFERRED_TOOLS) + "]"),
            ("tools.tool_search.threshold_pct", str(gb.TOOL_LISTING_PERCENT)),
            ("platform_toolsets.api_server", "[" + ", ".join(gb.toolsets(cfg)) + "]"),
            ("delegation.max_concurrent_children", str(gb.PARALLEL_AGENTS)),
        ]
        for route in gb.LANES:
            s += [(f"platforms.api_server.extra.model_routes.{route}.model", route),
                  (f"platforms.api_server.extra.model_routes.{route}.provider", "custom"),
                  (f"platforms.api_server.extra.model_routes.{route}.base_url", llm),
                  (f"platforms.api_server.extra.model_routes.{route}.api_key", token),
                  (f"model_overrides.custom.{route}.context_window", ctx)]
        s += [
            ("skills.creation_nudge_interval", str(gb.SKILL_NUDGE_INTERVAL)),
            ("agent.api_max_retries", "1" if chatgpt else "3"),
            ("agent.auto_recovery_cycles", "0" if chatgpt else "5"),
            ("API_SERVER_KEY", self.api_key), ("API_SERVER_HOST", "127.0.0.1"),
            ("API_SERVER_PORT", str(self.api_port)),
            ("approvals.mode", "off" if cfg.autoApprove or cfg.bypassPermissions else "manual"),
            ("memory.memory_enabled", "false"), ("memory.user_profile_enabled", "false"),
            ("plugins.hook_callback_timeout", str(gb.GUARD_HOOK_TIMEOUT)),
            ("plugins.enabled", "[harness-web, harness-guard, harness-context, harness-activity]" if cfg.internet
             else "[harness-guard, harness-context, harness-activity]"),
        ]
        if cfg.internet:
            s.append(("web.backend", "harness"))
        python = str(self.python())
        addons = self.h.components.get("packs")
        if addons is not None:
            extra, gone = addons.hermes_settings(self.home, python if self.python() else None)
            s += extra
        else:
            gone = []
        mcp_script = str(self.home / "harness" / "harness_mcp.py")
        harness_url = f"http://127.0.0.1:{proxy_port}/harness/"
        unset: list[str] = ([] if cfg.internet else ["web.backend"]) + gone
        for svc in gb.SERVICES:
            if svc not in self._services():
                unset.append(f"mcp_servers.{svc.id}")
                continue
            args = json.dumps([mcp_script, svc.id, *svc.server_arguments()])
            s += [(f"mcp_servers.{svc.id}.command", python), (f"mcp_servers.{svc.id}.args", args),
                  (f"mcp_servers.{svc.id}.timeout", str(svc.timeout)),
                  (f"mcp_servers.{svc.id}.supports_parallel_tool_calls", str(svc.runs_in_parallel).lower()),
                  # One JSON mapping: `config set` would turn a scalar like "1" into an int, and the MCP
                  # client only accepts string env values.
                  (f"mcp_servers.{svc.id}.env", json.dumps({
                      "HARNESS_URL": harness_url, "HARNESS_TOKEN": token, "USERPROFILE": str(self.workspace),
                      "HOME": str(self.workspace), "HARNESS_DIR": str(self.harness_dir),
                      "PYTHONIOENCODING": "utf-8"}))]
        return s, unset

    def _config_hash(self) -> str:
        try:
            return hashlib.sha256((self.home / "config.yaml").read_bytes()).hexdigest()
        except FileNotFoundError:
            return ""

    async def configure(self, proxy_port: int, token: str) -> None:
        wanted, unset = self.settings(proxy_port, token)
        stamp = load_json(self.stamp, dict)
        applied = set(map(tuple, stamp.get("applied", []))) if stamp.get("hash") == self._config_hash() else set()
        todo = [kv for kv in wanted if tuple(kv) not in applied]
        if todo or unset:
            job = json.dumps({"set": todo, "unset": unset}).encode()
            proc = await asyncio.create_subprocess_exec(
                str(self.python()), str(Path(__file__).with_name("hermes_batch_config.py")),
                env=self._env({"PYTHONPATH": str(self.agent_dir)}), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, creationflags=_NO_WINDOW,
                cwd=str(self.agent_dir))
            out, err = await asyncio.wait_for(proc.communicate(job), timeout=180)
            try:
                result = json.loads(out.decode("utf-8", "replace").strip().splitlines()[-1])
            except (IndexError, ValueError):
                raise RuntimeError(f"Hermes config failed: {err.decode('utf-8', 'replace')[-400:]}") from None
            for key, msg in result.get("failed", []):
                self.h.log("runtime", f"hermes config {key}: {self.h.journal.redact(msg)}")
        atomic_write_json(self.stamp, {"hash": self._config_hash(), "applied": [list(kv) for kv in wanted]})
        self.h.log("runtime", f"hermes configured for {self.h.config.model} via the host proxy "
                              f"({len(todo)} changed settings)")

    def secrets_env(self) -> str | None:
        """secrets.env as bootstrap.sh fetches it at boot (empty under Lockdown); None without the secrets service."""
        if self.h.config.lockdown:
            return ""
        requests = self.h.components.get("secret_requests")
        return None if requests is None else requests.env_file()

    def write_files(self) -> None:
        """Native counterpart of the bootstrap.sh fetches."""
        files = self.guest_files.files
        self.workspace.mkdir(parents=True, exist_ok=True)
        targets = {
            "SOUL.md": self.home / "SOUL.md",
            "ASSISTANT.md": self.harness_dir / "ASSISTANT.md",
            "PLUGINS.md": self.harness_dir / "PLUGINS.md",
            "harness_mcp.py": self.home / "harness" / "harness_mcp.py",
            "harness-context/plugin.yaml": self.home / "plugins" / "harness-context" / "plugin.yaml",
            "harness-activity/plugin.yaml": self.home / "plugins" / "harness-activity" / "plugin.yaml",
            "harness-activity/__init__.py": self.home / "plugins" / "harness-activity" / "__init__.py",
            "harness-context/__init__.py": self.home / "plugins" / "harness-context" / "__init__.py",
            "harness-guard/plugin.yaml": self.home / "plugins" / "harness-guard" / "plugin.yaml",
            "harness-guard/__init__.py": self.home / "plugins" / "harness-guard" / "__init__.py",
        }
        if self.h.config.internet:
            targets["harness-web/plugin.yaml"] = self.home / "plugins" / "harness-web" / "plugin.yaml"
            targets["harness-web/__init__.py"] = self.home / "plugins" / "harness-web" / "__init__.py"
        else:
            shutil.rmtree(self.home / "plugins" / "harness-web", ignore_errors=True)
        for skill in gb.SKILLS:
            path = self.home / "skills" / "harness" / skill / "SKILL.md"
            if not path.exists():
                targets[f"skills/{skill}.md"] = path
        for name, dest in targets.items():
            data = files.file(name)
            if data is None:
                self.h.log("runtime", f"guest file missing: {name}")
                continue
            if name.endswith(".py") and name not in ("harness-context/__init__.py", "harness-activity/__init__.py"):
                data = native_patch(data.decode("utf-8")).encode("utf-8")
            _write_changed(dest, data)
        env = self.secrets_env()
        if env is not None:
            _write_changed(self.harness_dir / "secrets.env", env.encode("utf-8"))
        # Where these lived before they moved to ~/.harness; a stale secrets.env would keep removed secrets.
        for stale in (self.home / "harness" / "ASSISTANT.md", self.home / "harness" / "PLUGINS.md",
                      self.workspace / ".harness" / "secrets.env"):
            stale.unlink(missing_ok=True)

    def apply_addons(self) -> dict:
        """Skill packs (contracts.AgentAddons): their skills and hook scripts into HERMES_HOME."""
        addons = self.h.components.get("packs")
        if addons is None:
            return {}
        python = self.python()
        try:
            return addons.apply(self.home, str(python) if python else None)
        except Exception as e:  # noqa: BLE001 - a broken pack must not stop the agent
            self.h.log("runtime", f"skill packs not applied: {e!r}")
            return {"error": str(e)}

    async def refresh_addons(self) -> dict:
        """Apply the packs now; while the agent runs, also update config.yaml (hooks). Hermes reads new skills
        on its next turn and re-reads hooks within about 30 s, so nothing restarts."""
        report = await asyncio.to_thread(self.apply_addons)
        configured = getattr(self, "_configured_with", None)
        if configured and self.proc is not None and self.proc.returncode is None:
            await self.configure(*configured)
        return report

    # ------------------------------------------------------------------ process
    def boot_ready_timeout(self) -> int:
        # On the first Windows boot Hermes also builds its JavaScript dependencies.
        return super().boot_ready_timeout() if self.stamp.exists() else 600

    async def _boot(self) -> None:
        proxy = self._proxy()
        relay, _root = proxy.rotate_tokens()
        self.api_port = free_port()
        self.write_files()
        self.apply_addons()
        self._configured_with = (proxy.port, relay)
        await self.configure(proxy.port, relay)
        await self._spawn(proxy.port, relay)
        self._supervisor = asyncio.create_task(self._supervise(proxy.port, relay))

    async def _spawn(self, proxy_port: int, token: str) -> None:
        console = self.h.paths.vm / "console.log"
        if console.exists():
            console.replace(self.h.paths.vm / "console.previous.log")
        agent_home = str(self.harness_dir.parent)
        env = self._env({"HOME": agent_home, "USERPROFILE": agent_home,
                         "HARNESS_URL": f"http://127.0.0.1:{proxy_port}/harness/", "HARNESS_TOKEN": token})
        self.proc = await asyncio.create_subprocess_exec(
            str(self.exe), "gateway", "run", "--replace", env=env, cwd=str(self.workspace),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            creationflags=_NO_WINDOW | _NEW_GROUP)
        self._job.add(self.proc.pid)
        self._reader = asyncio.create_task(self._read_output(self.proc, console))
        self.h.log("runtime", f"hermes gateway started (pid {self.proc.pid}, port {self.api_port})")

    async def _read_output(self, proc: asyncio.subprocess.Process, console: Path) -> None:
        assert proc.stdout is not None
        with console.open("a", encoding="utf-8") as f:
            async for raw in proc.stdout:
                line = self.h.journal.redact(raw.decode("utf-8", "replace").rstrip())
                f.write(f"{time.strftime('%H:%M:%S')} {line}\n")
                f.flush()
                if any(w in line for w in ("ERROR", "Traceback", "error:")):
                    self.h.log("hermes", line[:500])

    async def _supervise(self, proxy_port: int, token: str) -> None:
        """Restart the gateway if it exits on its own (hermes-gateway.service: Restart=always, RestartSec=5)."""
        while not self._stopping:
            proc = self.proc
            if proc is None:
                return
            code = await proc.wait()
            if self._stopping:
                return
            self.h.log("runtime", f"hermes gateway exited ({code}); restarting in 5 s")
            if code == 78:
                self.h.set_status("failed", tr("runtime.config_rejected"))
                return
            await asyncio.sleep(5)
            if not self._stopping:
                await self._spawn(proxy_port, token)

    async def _halt(self) -> None:
        if self._supervisor:
            self._supervisor.cancel()
            self._supervisor = None
        proc, self.proc = self.proc, None
        if proc is None or proc.returncode is not None:
            return
        try:
            if sys.platform == "win32":
                os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
            else:
                proc.send_signal(signal.SIGINT)
            await asyncio.wait_for(proc.wait(), timeout=STOP_GRACE)
        except (TimeoutError, ProcessLookupError, OSError):
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True,
                               creationflags=_NO_WINDOW)
            else:
                proc.kill()
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except TimeoutError:
                pass
        if self._reader:
            self._reader.cancel()
            self._reader = None

    async def reset(self) -> None:
        """Forget the agent's conversations and learned state; keep the installation."""
        await self.stop()
        for name in ("sessions", "memories"):
            shutil.rmtree(self.home / name, ignore_errors=True)
        for db in self.home.glob("*.db*"):
            db.unlink(missing_ok=True)
        self.h.paths.state_file("sessions.json").unlink(missing_ok=True)
        self.stamp.unlink(missing_ok=True)
        self.h.log("runtime", "native agent reset: sessions and agent memory cleared")

    async def version(self) -> str:
        proc = await asyncio.create_subprocess_exec(str(self.exe), "--version", env=self._env(),
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL, creationflags=_NO_WINDOW)
        out, _ = await proc.communicate()
        return out.decode("utf-8", "replace").splitlines()[0] if out else ""
