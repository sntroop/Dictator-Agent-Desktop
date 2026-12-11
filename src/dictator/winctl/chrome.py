"""The user's Chrome as a host MCP server (Playwright MCP).

Which Chrome the agent drives ("mode", kept in `chrome.json`):

  auto            the user's own Chrome when the Playwright Extension is installed in it, else Dictator's profile
  auto-incognito  the same, else an incognito-like window (`--isolated`: nothing is kept)
  profile         always Dictator's own profile (~/.dictator-chrome: sign-ins made there stay)
  incognito       always an incognito-like window

The user's own Chrome ("own"): Playwright MCP `--extension` connects through the Playwright Extension
(Chrome Web Store, EXTENSION_ID) to the Chrome the user already runs, with their sign-ins. The agent's tabs go into
one tab group named "Dictator" (`--session-name`, `--session-color`), and the extension lets a client reach only its
own tabs — the ones it opened and the ones the user drags into its group — so the user's other tabs are never
touched; its tabs open in the background, so the tab the user is on stays in front. With the extension's token (Dictator keeps it in DPAPI, never in mcp.json) the connection needs no "Allow"
click; without it, Chrome shows the extension's page to allow each connection. Downloads land in the user's own
Downloads folder there (the extension can't redirect them).

No Google Chrome: Microsoft Edge (Playwright's `msedge` channel), the same way. When the user's Chrome can't be
reached during a call (no extension connection, no browser), the call is retried once in the fallback window and
auto mode stays on the fallback until the user changes something on the Windows page or Dictator restarts.

Acting watch runs (contracts.ActingScope) never use the user's own Chrome: links posted by other people open in
Dictator's window, whose downloads land in contracts.browser_download_dir() where the Telegram gate expects them.

Every browser tool is allowed except the two that reach outside the page (uploading a local file, running arbitrary
Playwright code), which ask; the injection guard still asks for non-read-only tools after the session has read
outside text.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

from ..core.jsonstore import JsonStore
from .mcp_import import MCPImport
from .mcp_servers import Adapter, ServerConfig

CHROME_ID = "chrome"
ACTING_ID = CHROME_ID + "~acting"          # the separate window acting watch runs use (never saved in mcp.json)
PACKAGE = "@playwright/mcp@latest"
ASK = ("browser_file_upload", "browser_run_code_unsafe")
TOOLS = ("browser_click", "browser_close", "browser_console_messages", "browser_drag", "browser_drop",
         "browser_emulate_media", "browser_evaluate", "browser_fill_form", "browser_find", "browser_handle_dialog",
         "browser_hover", "browser_navigate", "browser_navigate_back", "browser_network_request",
         "browser_network_requests", "browser_press_key", "browser_resize", "browser_select_option",
         "browser_snapshot", "browser_tabs", "browser_take_screenshot", "browser_type", "browser_wait_for")
CHROME_PATHS = (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe")
EDGE_PATHS = (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")

EXTENSION_ID = "mmlmfjhmonkocbjadbfplnigmagldckm"
EXTENSION_URL = f"https://chromewebstore.google.com/detail/playwright-extension/{EXTENSION_ID}"
GROUP_NAME = "Dictator Local"
GROUP_COLOR = "blue"
TOKEN_SECRET = "chrome-extension-token"          # DPAPI secret name (not an "env:" secret: the agent never sees it)
TOKEN_ENV = "PLAYWRIGHT_MCP_EXTENSION_TOKEN"
MODES = ("auto", "auto-incognito", "profile", "incognito")
# a call that failed because the user's own Chrome couldn't be reached (then the fallback window is used)
OWN_FAILURES = ("extension did not connect", "extension connection", "executable not found", "is not found at",
                "unsupported channel")


def _local() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))


def chrome_installed() -> bool:
    local = _local() / "Google/Chrome/Application/chrome.exe"
    return any(Path(p).exists() for p in CHROME_PATHS) or local.exists()


def edge_installed() -> bool:
    return any(Path(p).exists() for p in EDGE_PATHS)


def browser_installed() -> bool:
    return chrome_installed() or edge_installed()


def node_installed() -> bool:
    return shutil.which("npx") is not None


def profile_dir(browser: str = "chrome") -> str:
    return str(Path.home() / (".dictator-local-chrome" if browser == "chrome" else ".dictator-local-edge"))


def user_data_dir(browser: str) -> Path:
    return _local() / ("Google/Chrome/User Data" if browser == "chrome" else "Microsoft/Edge/User Data")


def extension_profiles(user_data: Path) -> list[str]:
    """Profile folders ("Default", "Profile 2", ...) with the Playwright Extension, the last used one first.

    Only folder names and Local State's `profile.last_used` are read — nothing from inside the profiles.
    """
    try:
        found = sorted(p.name for p in user_data.iterdir()
                       if p.is_dir() and (p / "Extensions" / EXTENSION_ID).is_dir()
                       and any((p / "Extensions" / EXTENSION_ID).iterdir()))
    except OSError:
        return []
    last = ""
    try:
        state = json.loads((user_data / "Local State").read_text(encoding="utf-8"))
        last = str(((state.get("profile") or {}).get("last_used")) or "")
    except (OSError, ValueError, AttributeError):
        pass
    return sorted(found, key=lambda name: (name != last, name != "Default", name))


@dataclass(frozen=True)
class Plan:
    """Which browser a Chrome server process drives."""
    kind: str                 # own | profile | incognito
    browser: str = "chrome"   # chrome | msedge
    profile: str = ""         # own: the profile folder with the extension
    reason: str = ""          # why the fallback is used instead of the user's own Chrome

    def args(self) -> list[str]:
        base = ["-y", PACKAGE, "--browser", self.browser]
        if self.kind == "own":
            return [*base, "--extension", "--profile-dir-name", self.profile, "--session-name", GROUP_NAME,
                    "--session-color", GROUP_COLOR]
        if self.kind == "incognito":
            return [*base, "--isolated"]
        return [*base, "--user-data-dir", profile_dir(self.browser)]


class ChromePrefs:
    """chrome.json = {"mode": ...}; plus, for this run of Dictator, why the user's own Chrome failed."""

    def __init__(self, path: Path | None, *, chrome: Callable[[], bool] = chrome_installed,
                 edge: Callable[[], bool] = edge_installed,
                 profiles: Callable[[str], list[str]] = lambda b: extension_profiles(user_data_dir(b))):
        self.store = JsonStore(path, dict) if path is not None else None
        self._chrome, self._edge, self._profiles = chrome, edge, profiles
        self.own_failed = ""

    @property
    def mode(self) -> str:
        value = self.store.value.get("mode") if self.store is not None and isinstance(self.store.value, dict) else ""
        return value if value in MODES else "auto"

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        if self.store is not None:
            self.store.update(lambda data: data.__setitem__("mode", mode))
        self.own_failed = ""

    def _browser(self) -> str:
        return "chrome" if self._chrome() or not self._edge() else "msedge"

    def own(self) -> Plan | None:
        """The user's own browser with the extension, if there is one (Chrome first, then Edge)."""
        for browser, installed in (("chrome", self._chrome), ("msedge", self._edge)):
            if not installed():
                continue
            profiles = self._profiles(browser)
            if profiles:
                return Plan("own", browser, profiles[0])
        return None

    def fallback(self, reason: str = "") -> Plan:
        kind = "incognito" if self.mode in ("incognito", "auto-incognito") else "profile"
        return Plan(kind, self._browser(), reason=reason)

    def plan(self, acting: bool = False) -> Plan:
        if acting:
            return self.fallback("acting")
        if self.mode in ("profile", "incognito"):
            return self.fallback()
        own = self.own()
        if own is None:
            return self.fallback("no-extension")
        if self.own_failed:
            return self.fallback("failed")
        return own


def chrome_import(plan: Plan | None = None) -> MCPImport:
    plan = plan or Plan("profile")
    return MCPImport(source="command", name="Chrome", preset_id="playwright", command="npx", args=plan.args(),
                     env={"NODE_USE_SYSTEM_CA": "1"})


def chrome_rules() -> dict[str, str]:
    rules = {t: "allow" for t in TOOLS}
    rules.update({t: "confirm" for t in ASK})
    return rules


def chrome_config(existing: ServerConfig | None = None, enabled: bool = True,
                  plan: Plan | None = None) -> ServerConfig:
    item = chrome_import(plan)
    rules = chrome_rules()
    env = dict(item.env)
    if existing is not None:
        rules.update(existing.rules)            # keep what the user changed
        env.update({k: v for k, v in existing.env.items() if k != TOKEN_ENV})
    return ServerConfig(id=CHROME_ID, name="Chrome", command=item.command, args=list(item.args), env=env,
                        enabled=enabled, rules=rules,
                        setupHint="Needs Google Chrome (or Edge) and Node.js (npx). With the Playwright Extension "
                                  "the agent works in your own Chrome, in its \"Dictator\" tab group.")


def effective(server: ServerConfig, prefs: ChromePrefs, *, acting: bool = False,
              token: Callable[[], str | None] = lambda: None) -> ServerConfig:
    """The configuration a Chrome call runs with: the saved rules and switches, the browser of the current plan.

    The extension token goes only into this in-memory copy (the process environment), never into mcp.json.
    """
    plan = prefs.plan(acting)
    env = {k: v for k, v in server.env.items() if k != TOKEN_ENV}
    if plan.kind == "own":
        value = token()
        if value:
            env[TOKEN_ENV] = value
        env.setdefault("PLAYWRIGHT_MCP_RESUME_SESSION", "1")     # reuse a free grey "Dictator" group, if any
        # the user's tab stays in front: the agent's tabs open in the background, inside its group (extension 0.5+)
        env.setdefault("PLAYWRIGHT_MCP_BACKGROUND", "1")
    return replace(server, id=ACTING_ID if acting else server.id, command="npx", args=plan.args(), env=env)


def own_failure(error: str) -> bool:
    text = (error or "").lower()
    return any(marker in text for marker in OWN_FAILURES)


def describe(plan: Plan) -> str:
    """One line for the agent: which Chrome it drives and what that means."""
    name = "Microsoft Edge" if plan.browser == "msedge" else "Chrome"
    if plan.kind == "own":
        return (f"This is the user's own {name} (profile \"{plan.profile}\"), where they are signed in. You work only "
                f"in its \"{GROUP_NAME}\" tab group: tabs you open go there, and you can't see or touch the user's "
                "other tabs. Downloads land in the user's Downloads folder.")
    if plan.kind == "incognito":
        return (f"This is a separate incognito-like {name} window: nothing is kept after it closes, and the user "
                "isn't signed in anywhere there.")
    return (f"This is Dictator's own {name} profile, not the user's main one: if a site needs a sign-in, ask the "
            "user to sign in once in that window (it is remembered there).")


def sync(servers: Any, prefs: ChromePrefs) -> ServerConfig | None:
    """Keep mcp.json's Chrome entry on the current plan (what the Windows page shows); a no-op when it already is."""
    existing = servers.find(CHROME_ID)
    if existing is None:
        return None
    wanted = prefs.plan().args()
    if existing.args == wanted and existing.command == "npx":
        return existing
    return servers.save(chrome_config(existing, existing.enabled, prefs.plan()))


def enable(servers: Any, on: bool = True, prefs: ChromePrefs | None = None) -> ServerConfig | None:
    """The user turns Chrome on/off in the app (no prompt: they are the one doing it)."""
    existing = servers.find(CHROME_ID)
    if not on:
        if existing is not None:
            return servers.set_enabled(CHROME_ID, False)
        return None
    return servers.save(chrome_config(existing, True, (prefs or ChromePrefs(None)).plan()))


async def enable_by_agent(servers: Any, chat: str | None = None, prefs: ChromePrefs | None = None) -> ServerConfig:
    """The agent connects Chrome; the user approves adding it (on the PC, or the phone if they allowed that)."""
    plan = (prefs or ChromePrefs(None)).plan()
    existing = servers.find(CHROME_ID)
    if existing is not None and existing.enabled:
        return existing
    if existing is None:
        await servers.add_by_agent(chrome_import(plan), chat=chat, server_id=CHROME_ID, name="Chrome")
    return servers.save(chrome_config(servers.find(CHROME_ID), True, plan))


def recover(prefs: ChromePrefs, acting: bool, error: str, log: Callable[[str], None] = lambda m: None) -> str:
    """A call in the user's own Chrome failed because it couldn't be reached: use the fallback window from now on.

    Returns the note for the agent ("" = not that kind of failure, or already on the fallback).
    """
    if acting or prefs.plan().kind != "own" or not own_failure(error):
        return ""
    prefs.own_failed = (error or "").strip().splitlines()[0][:200] if (error or "").strip() else "failed"
    fallback = prefs.fallback("failed")
    log(f"chrome: the user's own browser couldn't be reached ({prefs.own_failed}); using the fallback")
    window = "an incognito-like window" if fallback.kind == "incognito" else "Dictator's own Chrome profile"
    return (f"The user's own Chrome couldn't be reached through the Playwright Extension, so this ran in {window} "
            "instead (a fresh window: open the page again if you were in the middle of something)")


def adapter(prefs: ChromePrefs, token: Callable[[], str | None] = lambda: None,
            log: Callable[[str], None] = lambda m: None) -> Adapter:
    """MCPServers.adapters["chrome"]: which Chrome each call runs in."""
    return Adapter(effective=lambda server, acting: effective(server, prefs, acting=acting, token=token),
                   recover=lambda server, acting, error: recover(prefs, acting, error, log),
                   describe=lambda server: describe(prefs.plan()))
