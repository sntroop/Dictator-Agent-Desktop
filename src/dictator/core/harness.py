"""The composition root: one Harness object owns the asyncio loop and every part.

Parts register themselves on the Harness (each area exposes `install(harness)`), so the core
never imports the optional areas (Telegram, dictation, UI, ...). Wiring order lives in
`dictator.app.main` (desktop app) and `dictator.cli.agent_harness` (headless `run`).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Coroutine, TypeVar

from ..contracts import AgentLink, AssistantMessage, Deliverer, TelegramExecutor, ToolService, Transcriber, TurnService
from .approvals import ApprovalCenter, RememberedAnswers
from .card_library import CardLibrary
from .chat_profiles import ChatProfiles
from .chat_projects import ChatProjects
from .chat_settings import ChatSettings
from .config import ConfigStore, HarnessConfig
from .journal import Journal
from .jsonstore import JsonStore
from .navigation_history import NavigationHistory
from .paths import Paths
from .secrets import SecretStore
from .shortcuts import Shortcuts

T = TypeVar("T")


@dataclass
class Status:
    """What /v1/status and the UI show (subset of Harness.statusJSON upstream)."""
    phase: str = "stopped"        # stopped | provisioning | starting | ready | stopping | failed
    detail: str = ""
    progress: dict[str, Any] | None = None
    agent_version: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


class Harness:
    def __init__(self, paths: Paths | None = None):
        self.paths = (paths or Paths.default()).ensure()
        self.config_store = ConfigStore(self.paths)
        self.journal = Journal(self.paths.journal)
        self.secrets = SecretStore(self.paths.secrets, log=lambda m: self.log("secrets", m))
        self.chat_projects = ChatProjects(self.paths.state_file("chat-projects.json"))
        self.chat_profiles = ChatProfiles(self.paths.state_file("chat-profiles.json"))
        self.shortcuts = Shortcuts(self.paths.state_file("prompt-shortcuts.json"))
        self.card_library = CardLibrary(self.paths.state_file("desktop-cards.json"))
        self.chat_ui = JsonStore(self.paths.state_file("desktop-chat-ui.json"))
        self.navigation = NavigationHistory(self.paths.state_file("navigation-history.json"))
        self.chat_settings = ChatSettings(self.paths.state_file("chat-settings.json"),
                                          seal=lambda: getattr(self.components.get("seal"), "state", None),
                                          log=lambda m: self.log("chat", m))
        self.approvals = ApprovalCenter(RememberedAnswers(self.paths.state_file("remembered-answers.json")),
                                        lockdown=lambda: self.config.lockdown,
                                        bypass=lambda chat=None: self.bypass_permissions(chat),
                                        log=lambda m: self.log("bypass", m))
        self.status = Status()

        # Filled in by the areas' install() functions.
        self.tool_services: dict[str, ToolService] = {}
        self.telegram: TelegramExecutor | None = None
        self.agent_link: AgentLink | None = None
        self.turns: TurnService | None = None
        self.transcribers: list[Transcriber] = []
        self.deliverers: list[Deliverer] = []
        self.command_handlers: list[Any] = []      # contracts.CommandHandler
        self.components: dict[str, Any] = {}       # free-form registry: "proxy", "runtime", "bot", ...

        self._status_listeners: list[Callable[[Status], None]] = []
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._startup: list[Callable[[], Awaitable[None]]] = []
        self._shutdown: list[Callable[[], Awaitable[None]]] = []

    # --- config ---
    @property
    def config(self) -> HarnessConfig:
        return self.config_store.config

    # --- registration ---
    def register_service(self, service: ToolService) -> None:
        self.tool_services[service.name] = service

    def on_startup(self, fn: Callable[[], Awaitable[None]]) -> None:
        self._startup.append(fn)

    def on_shutdown(self, fn: Callable[[], Awaitable[None]]) -> None:
        self._shutdown.append(fn)

    def on_status(self, fn: Callable[[Status], None]) -> Callable[[], None]:
        self._status_listeners.append(fn)
        return lambda: self._status_listeners.remove(fn) if fn in self._status_listeners else None

    def set_status(self, phase: str | None = None, detail: str | None = None, **extra: Any) -> None:
        if phase is not None:
            self.status.phase = phase
        if detail is not None:
            self.status.detail = detail
        for k, v in extra.items():
            if hasattr(self.status, k):
                setattr(self.status, k, v)
            else:
                self.status.extra[k] = v
        for fn in list(self._status_listeners):
            try:
                fn(self.status)
            except Exception:
                pass

    def bypass_permissions(self, chat: str | None = None) -> bool:
        """Bypass permissions is on, for `chat` when given (its own on/off wins over the global switch).

        Sealed: a hand edit of config.json or of the chat settings can't turn it on; Lockdown wins over both.
        """
        seal = self.components.get("seal") if hasattr(self, "components") else None
        if seal is not None:
            try:
                seal.check_config()
            except Exception:  # noqa: BLE001 - an unreadable seal means "off"
                return False
        cfg = self.config
        if cfg.lockdown:
            return False
        if chat:
            choice = self.chat_settings.bypass_choice(chat)
            if choice != "default":
                return choice == "on"
        return bool(getattr(cfg, "bypassPermissions", False))

    def set_chat_bypass(self, chat: str, choice: str) -> None:
        """default | on | off for one chat (app-side; turning it on is refused from the bot by the callers)."""
        self.chat_settings.set_bypass(chat, choice)
        if choice == "on":
            self.log("bypass", f"bypass permissions ON for chat {chat}: its confirmations are approved without asking")

    def save_guarded(self, **changes: Any) -> Any:
        """App-side change of sealed settings (internet, autoApprove, lockdown, bypass, ...): re-seals config.json.

        A plain config_store.set() of these looks like a hand edit to the seal, which then drops the loosening part
        on its next check."""
        seal = self.components.get("seal")
        if seal is not None:
            return seal.save_config(**changes)
        return self.config_store.set(**changes)

    def set_bypass_permissions(self, on: bool) -> None:
        """App-side switch (re-seals config.json, so it sticks; a hand edit can't do the same)."""
        self.save_guarded(bypassPermissions=bool(on))
        self.log("bypass", "bypass permissions " + ("ON: confirmations are approved without asking" if on
                                                   else "off: confirmations ask again"))
        self.chat_settings.notify_all()

    def set_lockdown(self, on: bool) -> None:
        """Lockdown on: internet and auto-approve off (kept to restore), bypass off everywhere. Off: they come back.

        Lockdown also comes on by itself when the sealed settings can't be trusted (core.seal "strictest"); this is
        the app-side way out of it."""
        cfg = self.config
        if on:
            if cfg.lockdown:
                return
            self.save_guarded(lockdown=True, lockdownRestore={"internet": cfg.internet,
                                                              "autoApprove": cfg.autoApprove},
                              internet=False, autoApprove=False)
            self.log("settings", "Lockdown on: internet, auto-approve and bypass permissions are off")
        else:
            restore = cfg.lockdownRestore or {}
            internet = bool(cfg.internet or restore.get("internet"))
            auto = bool(cfg.autoApprove or restore.get("autoApprove"))
            self.save_guarded(lockdown=False, lockdownRestore=None, internet=internet, autoApprove=auto)
            self.log("settings", f"Lockdown off: internet {internet}, autoApprove {auto}")
        self.chat_settings.notify_all()

    def log(self, category: str, message: str) -> None:
        self.journal.write(category, message)

    # --- out-of-band messages ---
    async def deliver(self, message: AssistantMessage) -> bool:
        for deliverer in list(self.deliverers):
            try:
                if await deliverer(message):
                    return True
            except Exception as e:  # one broken deliverer must not hide the message
                self.log("deliver", f"{getattr(deliverer, '__name__', deliverer)} failed: {e}")
        self.log("deliver", f"undelivered message for chat {message.chat}")
        return False

    # --- loop ownership ---
    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            raise RuntimeError("harness loop is not running")
        return self._loop

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        for fn in self._startup:
            try:
                await fn()
            except Exception as e:
                self.log("startup", f"{getattr(fn, '__qualname__', fn)} failed: {e!r}")

    async def stop(self) -> None:
        for fn in reversed(self._shutdown):
            try:
                await fn()
            except Exception as e:
                self.log("shutdown", f"{getattr(fn, '__qualname__', fn)} failed: {e!r}")

    def start_in_thread(self) -> None:
        """Run the loop in a daemon thread (desktop app: Qt owns the main thread)."""
        ready = threading.Event()

        def runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            loop.run_until_complete(self.start())
            ready.set()
            loop.run_forever()

        self._thread = threading.Thread(target=runner, name="harness-loop", daemon=True)
        self._thread.start()
        ready.wait()

    def stop_thread(self, timeout: float = 45.0) -> None:
        if self._loop is None:
            return
        fut = asyncio.run_coroutine_threadsafe(self.stop(), self._loop)
        try:
            fut.result(timeout)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)

    def submit(self, coro: Coroutine[Any, Any, T]) -> concurrent.futures.Future[T]:
        """Run a coroutine on the harness loop from any thread (UI callbacks)."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop)
