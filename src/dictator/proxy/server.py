"""The host proxy (ProxyServer.swift; study 02 §1, study 01 §2.3), aiohttp on 127.0.0.1:<free port>.

Every request must carry a per-boot token:
  * `X-Harness-Relay: <relay token>` (docker relay socket, native `harness_mcp.py` and plugins), or
  * on `/llm/*` only, `Authorization: Bearer <relay token>` (native Hermes sends it as its model api_key).
Root-only routes (`/harness/egress`, `/harness/guardian/*`) need the root token in `X-Harness-Relay`.
The proxy never forwards the client's copies: upstream requests are built from an allowlist of headers plus
the provider's own auth headers.
"""
# ruff: noqa: BLE001, S110 - a broken store, desk or hook must never take the proxy down
from __future__ import annotations

import asyncio
import base64
import hmac
import json
import re
import secrets as _random
import threading
import time
from collections.abc import Callable
from typing import Any

import aiohttp
from aiohttp import web

from . import catalog, claude_code, lockdown, policy, responses
from . import usage as usage_info
from .chatgpt import ChatGPTAccount, ChatGPTError, ChatGPTForwarder
from .codex import CodexAccount, CodexForwarder, DeviceCode
from .guard import EgressProcess, InjectionGuard
from .jobs import VMJobQueue
from .learning import ToolLearning, TurnRecipes
from .providers import (
    LOCAL_KEY,
    PROVIDERS,
    EffortStore,
    Provider,
    guess_provider,
    key_account,
    parse_efforts,
    pick_model,
    provider,
)
from .redact import Redactor
from .tools import ProxySessions, ToolRouter

RELAY_HEADER = "X-Harness-Relay"
CLIENT_HEADER = "X-Harness-Client"
MAX_BODY = 64 * 1024 * 1024
ROOT_ONLY = {"/harness/egress", "/harness/guardian/next", "/harness/guardian/result", "/harness/guardian/claim"}
FORWARDED_HEADERS = ("Content-Type", "Accept", "User-Agent")
MAC_ONLY_SECRETS = {"TGCLOUD_TOKEN"}
REQUEST_TIMEOUT = 600.0
IDLE_TIMEOUT = 300.0
CHUNK = 1024 * 1024
CATALOG_FRESH = 600.0
OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
LEGACY_KEY = "llm"          # the shared model key first-run setup and the CLI save (ProxyServer.adopt_legacy_key)


def _json(status: int, body: Any, headers: dict[str, str] | None = None) -> web.Response:
    return web.Response(status=status, body=json.dumps(body, ensure_ascii=False).encode(),
                        content_type="application/json", headers=headers)


def _policy_error(status: int, message: str, kind: str = "harness_policy") -> web.Response:
    return _json(status, {"error": {"message": message, "type": kind}})


def guest_log_line(line: str) -> str | None:
    if "[plugin-install]" in line:
        return None
    if not line.startswith("hermes: "):
        return line
    text = line[len("hermes: "):]
    if text.startswith("tar: Ignoring unknown extended header") or (text and text[0] in "┌├│└"):
        return None
    return "agent: " + text


def secrets_env(values: dict[str, str]) -> str:
    lines = []
    for name in sorted(values):
        if name in MAC_ONLY_SECRETS or not re.match(r"^[A-Z_][A-Z0-9_]{0,63}$", name):
            continue
        quoted = values[name].replace("'", "'\\''")
        lines.append(f"export {name}='{quoted}'")
    return "\n".join(lines) + ("\n" if lines else "")


def previous_tool_calls(chat: dict[str, Any]) -> str | None:
    messages = [m for m in chat.get("messages") or [] if isinstance(m, dict)]
    last = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("role") == "assistant"), None)
    if last is None or not all(m.get("role") == "tool" for m in messages[last + 1:]):
        return None
    names = []
    for call in messages[last].get("tool_calls") or []:
        function = call.get("function") if isinstance(call, dict) else None
        if isinstance(function, dict) and isinstance(function.get("name"), str):
            names.append(function["name"][:60])
    return ", ".join(names) if names else None


def _acting_scope(harness: Any, session: str) -> Any:
    """contracts.ActingWatches through the automation area: the acting watch's run in progress in this session."""
    finder = getattr(harness.components.get("automation"), "acting_scope", None)
    return finder(session) if callable(finder) else None


class ProxyServer:
    def __init__(self, harness: Any, *, host: str = "127.0.0.1", port: int = 0,
                 session_factory: Callable[[], aiohttp.ClientSession] | None = None):
        self.harness = harness
        self.host = host
        self.requested_port = port
        self.port: int | None = None
        self.relay_token = ""
        self.root_token = ""
        self.llm_tokens: set[str] = set()     # extra long-lived tokens for /llm/ only (local Hindsight)
        self._legacy_lock = threading.Lock()
        self.rotate_tokens()
        self._runner: web.AppRunner | None = None
        self._client: aiohttp.ClientSession | None = None
        self._session_factory = session_factory
        native = (getattr(harness.config, "runMode", "native") or "native") == "native"
        self.redactor = Redactor(self._secret_values)
        self.guard = InjectionGuard(ask=self._ask, log=lambda m: harness.log("guard", m),
                                    telegram_rule=self._telegram_rule,
                                    exposures_path=harness.paths.state_file("guard-exposures.json"),
                                    windows_path=harness.paths.state_file("guard-windows.json"), native=native,
                                    language=lambda: getattr(harness.config, "language", "") or "uz")
        if native:
            from .guard import WindowsPlaces
            self.guard.places = WindowsPlaces.current(harness.paths.home)
        self.guard.acting = lambda session: _acting_scope(harness, session)
        self.sessions = ProxySessions(self.guard)
        self.recipes = TurnRecipes(harness.paths.state_file("recipes.json"), lambda m: harness.log("recipes", m))
        self.learning = ToolLearning(harness.paths.state_file("tool-learning.json"), self.recipes,
                                     lambda m: harness.log("tools", m))
        self.tools = ToolRouter(harness, self.guard, self.sessions, self._telegram_rule, self.learning)
        self.vm_jobs = VMJobQueue("widgets")
        self.guardian_jobs = VMJobQueue("guardian")
        self.usage = policy.UsageCounter(harness.paths.state_file("usage.json"))
        self.memory_calls = policy.RateWindow(policy.MEMORY_CALLS_PER_HOUR, 3600)
        self.efforts = EffortStore()
        chatgpt_log = lambda m: harness.log("chatgpt", m)  # noqa: E731
        if (getattr(harness.config, "chatGPTBackend", "codex") or "codex") == "codex":
            self.chatgpt = CodexAccount(harness.secrets, chatgpt_log, session=self._http)
            self.chatgpt_forwarder = CodexForwarder(self.chatgpt, self._http, chatgpt_log)
        else:
            self.chatgpt = ChatGPTAccount(harness.secrets, chatgpt_log, session=self._http)
            self.chatgpt_forwarder = ChatGPTForwarder(self.chatgpt, self._http, chatgpt_log)
        self._sign_in_task: asyncio.Task | None = None
        self._catalogs: dict[tuple[str, str], tuple[float, list[catalog.ModelInfo]]] = {}
        self.rate_limits: dict[str, usage_info.Usage] = {}      # provider id -> last answer's rate-limit headers
        self.claude_code = claude_code.Bridge(harness.paths.state)
        self.claude_code_logs = claude_code.LogScanner()
        self.telegram_rule_source: Callable[[str], str | None] | None = None
        self.on_completion_request: Callable[[dict[str, Any]], None] | None = None
        self.app = self._make_app()

    # --- tokens and lifecycle ---
    def rotate_tokens(self) -> tuple[str, str]:
        self.relay_token = _random.token_hex(24)
        self.root_token = _random.token_hex(24)
        return self.relay_token, self.root_token

    async def start(self) -> int:
        if self._runner is not None:
            return self.port or 0
        self._runner = web.AppRunner(self.app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.requested_port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.harness.log("proxy", f"listening on {self.host}:{self.port}")
        return self.port

    async def stop(self) -> None:
        self.vm_jobs.cancel_all()
        self.guardian_jobs.cancel_all()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        if self._client is not None:
            await self._client.close()
            self._client = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _http(self) -> aiohttp.ClientSession:
        if self._session_factory is not None:
            return self._session_factory()
        if self._client is None or self._client.closed:
            self._client = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit_per_host=4, use_dns_cache=True),
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=30), cookie_jar=aiohttp.DummyCookieJar())
        return self._client

    # --- helpers wired to the harness ---
    def _telegram_rule(self, tool: str) -> str | None:
        if self.telegram_rule_source is not None:
            try:
                return self.telegram_rule_source(tool)
            except Exception:
                return None
        return None

    def _secret_values(self) -> dict[str, str]:
        values: dict[str, str] = {}
        try:
            values.update(self.harness.secrets.env_values())
        except Exception:
            pass
        if not self.provider().sign_in:      # signed in, llm_key() is the word "chatgpt", not a secret
            key = self.llm_key()
            if key and key != LOCAL_KEY:
                values["llm"] = key
        try:                                 # a shared key no provider took is never sent, also not as text
            legacy = self.harness.secrets.get(LEGACY_KEY)
        except Exception:
            legacy = None
        if legacy and legacy != values.get("llm"):
            values["llm-saved"] = legacy
        return values

    async def _ask(self, approval: Any) -> bool | None:
        from ..contracts import ConfirmRequest
        subject = approval.subject or approval.title
        request = ConfirmRequest(kind=f"guard-{approval.kind}", title=approval.title, text=approval.text,
                                 key=f"guard-{approval.kind}\x1f{subject}", allow_always=approval.remembers,
                                 remote_ok=True, lifetime=185.0, chat=approval.chat)
        result = await self.harness.approvals.confirm(request)
        if result.answer == "approved":
            return True
        if result.answer == "declined":
            return False
        return None

    # --- ChatGPT (Codex) sign-in ---
    async def chatgpt_sign_in(self, open_url: Callable[[str], None] | None = None) -> dict[str, Any]:
        """Start the ChatGPT sign-in for a client that can't wait (setup API, CLI, MCP).

        Codex: returns the device code and page at once; the sign-in finishes in the background and switches
        the provider to ChatGPT. The upstream plan sign-in has no code, so it just opens the browser."""
        if self._sign_in_task is not None and not self._sign_in_task.done():
            raise ValueError("a ChatGPT sign-in is already waiting for the browser")
        account = self.chatgpt
        if isinstance(account, CodexAccount):
            code = await account.start_sign_in()
            if open_url is not None:
                try:
                    open_url(code.url)
                except Exception:  # noqa: BLE001
                    pass
            self._sign_in_task = asyncio.create_task(self._finish_sign_in(account, code))
            return {"userCode": code.user_code, "url": code.url,
                    "note": "Open the page, enter the code and approve; Dictator switches to ChatGPT by itself."}
        import webbrowser

        self._sign_in_task = asyncio.create_task(self._finish_sign_in(account, None, open_url or webbrowser.open))
        return {"note": "Sign in to ChatGPT in the browser that opened."}

    async def _finish_sign_in(self, account: Any, code: DeviceCode | None,
                              open_url: Callable[[str], None] | None = None) -> None:
        try:
            if code is not None:
                await account.finish_sign_in(code)
            else:
                await account.sign_in(open_url=open_url)
            await self.use_chatgpt()
        except Exception as e:  # noqa: BLE001
            self.harness.log("chatgpt", f"sign-in failed: {e}")

    async def use_chatgpt(self) -> str:
        """After a sign-in: switch the provider to ChatGPT and pick a model the plan offers."""
        self.chatgpt_forwarder._models = None
        status, listed = await self.chatgpt_forwarder.models()
        available = [m["id"] for m in listed.get("data") or [] if isinstance(m, dict) and m.get("id")]             if status == 200 else []
        p = provider("chatgpt")
        current = self.harness.config.model if self.harness.config.provider == "chatgpt" else ""
        model = current if current in available else (pick_model(p, available) if available else current)
        changes: dict[str, Any] = {"provider": "chatgpt", "providerConfigured": True, "llmBaseURL": p.base_url}
        if model:
            changes["model"] = model
        self.harness.config_store.set(**changes)
        self.harness.log("chatgpt", f"using ChatGPT, model {model or '(none)'}; {len(available)} models on the plan")
        return model

    # --- model lists and usage for the Model page ---
    def key_for(self, p: Provider) -> str | None:
        """The stored key of provider `p` (`llm-<provider>`; see adopt_legacy_key for the old shared `llm`)."""
        if p.sign_in:
            return "chatgpt" if self.chatgpt.signed_in else None
        value = self._stored_key(p)
        if value:
            return value
        return LOCAL_KEY if p.is_local or p.is_custom else None

    def _stored_key(self, p: Provider) -> str | None:
        self.adopt_legacy_key()
        try:
            return self.harness.secrets.get(key_account(p.id)) or None
        except Exception:
            return None

    def adopt_legacy_key(self) -> None:
        """Give the shared `llm` key to the provider it was saved for, once.

        First-run setup and `agent-harness secret set llm` save the key as `llm`, without saying for which provider.
        It used to be the fallback for every provider, so after a switch a key saved for one vendor went to another
        vendor or to a custom endpoint. Now it is moved to `llm-<provider>` of the configured provider, and only
        when that is a known cloud vendor whose own key is still empty and the key doesn't look like another
        vendor's (sk-ant-, sk-or-, xai-, sk-). Otherwise it stays where it is and is never sent anywhere; it is
        not deleted either, so nothing is lost. Custom endpoints, local servers and ChatGPT never get it."""
        secrets = self.harness.secrets
        with self._legacy_lock:
            try:
                legacy = secrets.get(LEGACY_KEY)
            except Exception:
                return
            if not legacy:
                return
            p = self.provider()
            if p.id not in PROVIDERS or p.sign_in or p.is_local or p.is_custom:
                return
            guessed = guess_provider(legacy)
            if guessed is not None and guessed != p.id:
                return
            account = key_account(p.id)
            error = ""
            try:
                own = secrets.get(account)
                if own and own != legacy:
                    return                  # this provider has its own key: the shared one belongs to another
                if not own:
                    secrets.set(account, legacy)
                secrets.delete(LEGACY_KEY)
            except Exception as e:
                error = e.__class__.__name__
        if error:
            self.harness.log("proxy", f"couldn't move the saved model key to {p.title}: {error}")
            return
        self.redactor.invalidate()
        self.harness.log("proxy", f"the saved model key is now {p.title}'s own key")

    async def model_catalog(self, provider_id: str, base_url: str = "", key: str | None = None,
                            refresh: bool = False) -> dict[str, Any]:
        """{"models": [ModelInfo json], "current": id, "source": live|cached|builtin, "error": str}.

        `key` is a key typed on the page but not saved yet; it is used for this listing only."""
        config = self.harness.config
        if provider_id == claude_code.PROVIDER_ID:
            scan = await asyncio.to_thread(self.claude_code_logs.scan)
            seen = [row["model"] for row in scan.get("7d") or []]
            model, where = claude_code.current_model()
            return {"models": [m.to_json() for m in claude_code.catalog(seen)], "current": model, "where": where,
                    "source": "builtin", "error": ""}
        p = provider(provider_id, base_url)
        current = config.model if config.provider == p.id else ""
        cache_key = (p.id, p.base_url)
        cached = self._catalogs.get(cache_key)
        now = time.time()
        if cached and not refresh and key is None and now - cached[0] < CATALOG_FRESH:
            return {"models": [m.to_json() for m in cached[1]], "current": current, "source": "cached", "error": ""}
        error, source = "", "live"
        try:
            if p.sign_in:
                if not self.chatgpt.signed_in:
                    raise ChatGPTError("Sign in with ChatGPT to see the plan's models.")
                if not hasattr(self.chatgpt_forwarder, "catalog"):
                    raise ChatGPTError("this ChatGPT sign-in has no model details")
                models, live = await self.chatgpt_forwarder.catalog(refresh)
                source = "live" if live else "builtin"
            else:
                auth = key or self.key_for(p)
                if auth is None and not (p.public_model_list or p.id == "openrouter"):
                    raise ValueError("Save the API key to see this provider's models.")
                models = catalog.preferred_first(p, await catalog.fetch(self._http(), p,
                                                                        None if auth == LOCAL_KEY else auth))
            if not models:
                raise ValueError("the provider listed no models")
            if source == "live" and key is None:
                self._catalogs[cache_key] = (now, models)
        except Exception as e:
            error = str(e) or e.__class__.__name__
            models = cached[1] if cached else catalog.fallback(p, current)
            source = "cached" if cached else "builtin"
        return {"models": [m.to_json() for m in models], "current": current, "source": source, "error": error}

    async def plan_usage(self, provider_id: str, refresh: bool = False) -> dict[str, Any]:
        """usage.Usage json for the page, plus Dictator's own request counter for the provider in use."""
        config = self.harness.config
        if provider_id == claude_code.PROVIDER_ID:
            result = await claude_code.usage(self.claude_code, self.claude_code_logs)
        elif provider_id == "chatgpt":
            if not self.chatgpt.signed_in:
                result = usage_info.Usage("chatgpt", "none", error="Sign in with ChatGPT to see the plan's limits.")
            elif hasattr(self.chatgpt_forwarder, "usage"):
                result = await self.chatgpt_forwarder.usage(refresh)
            else:
                result = usage_info.Usage("chatgpt", "none", error="this ChatGPT sign-in has no usage endpoint")
            describe = getattr(self.chatgpt, "describe", None)
            if callable(describe):
                info = describe()
                result.account = info.get("email") or result.account
                result.plan = result.plan or info.get("plan") or ""
        elif provider_id == "openrouter":
            result = self.rate_limits.get(provider_id) or usage_info.Usage(provider_id, "none")
            key = self.key_for(provider("openrouter"))
            if key and key != LOCAL_KEY:
                try:
                    async with self._http().get(OPENROUTER_KEY_URL, headers={"Authorization": f"Bearer {key}"},
                                                timeout=aiohttp.ClientTimeout(total=15)) as resp:
                        parsed = usage_info.parse_openrouter_key(await resp.json(content_type=None))
                        if resp.status == 200 and parsed is not None:
                            parsed.windows += [w for w in result.windows if w.key.startswith("rl:")]
                            result = parsed
                        else:
                            result.error = f"HTTP {resp.status}"
                except Exception as e:
                    result.error = str(e) or e.__class__.__name__
        else:
            result = self.rate_limits.get(provider_id) or usage_info.Usage(provider_id, "none")
        out = result.to_json()
        today = time.strftime("%Y-%m-%d")
        out["dictator"] = {"active": config.provider == provider_id,
                           "requests": self.usage.count if self.usage.day == today else 0}
        return out

    def _note_rate_limits(self, p: Provider, headers: Any) -> None:
        try:
            snapshot = usage_info.parse_rate_headers(p.id, headers)
        except Exception:
            snapshot = None
        if snapshot is not None:
            self.rate_limits[p.id] = snapshot

    # --- Claude Code (models and limits only; see claude_code.py for why it is never a model source) ---
    async def claude_code_status(self) -> dict[str, Any]:
        path = await asyncio.to_thread(claude_code.find_cli)
        version = await claude_code.cli_version(path) if path else ""
        model, where = await asyncio.to_thread(claude_code.current_model)
        bridge = await asyncio.to_thread(self.claude_code.status)
        return {"installed": bool(path), "path": path or "", "version": version, "model": model, "where": where,
                "bridge": bridge, "config": str(claude_code.config_dir()), "docs": claude_code.INSTALL_DOCS}

    async def claude_code_set_model(self, model: str) -> str:
        await asyncio.to_thread(claude_code.set_model, model)
        self.harness.log("claude-code", f"Claude Code's default model set to {model}")
        return model

    async def claude_code_connect(self, replace: bool = False) -> dict[str, Any]:
        await asyncio.to_thread(self.claude_code.connect, replace)
        self.harness.log("claude-code", "status line bridge connected (Claude Code's plan limits)")
        return await asyncio.to_thread(self.claude_code.status)

    async def claude_code_disconnect(self) -> dict[str, Any]:
        await asyncio.to_thread(self.claude_code.disconnect)
        self.harness.log("claude-code", "status line bridge disconnected")
        return await asyncio.to_thread(self.claude_code.status)

    def provider(self) -> Provider:
        config = self.harness.config
        return provider(config.provider, config.llmBaseURL)

    def llm_key(self) -> str | None:
        """The configured provider's own key (never another provider's, never the old shared `llm` as such)."""
        return self.key_for(self.provider())

    def current_policy(self) -> policy.LLMPolicy:
        provider_id = self.provider().id
        settings = getattr(self.harness, "chat_settings", None)
        try:
            chosen = settings.chosen_models(provider_id) if settings is not None else set()
        except Exception:  # noqa: BLE001 - unreadable chat settings: only the configured models
            chosen = set()
        return policy.LLMPolicy.from_config(self.harness.config, provider_id, chat_models=chosen)

    def _check_config(self) -> None:
        seals = self.harness.components.get("seal")
        if seals is not None:
            try:
                seals.check_config()
            except Exception as e:
                self.harness.log("seal", f"couldn't check config.json: {e}")

    # --- app ---
    def _make_app(self) -> web.Application:
        app = web.Application(client_max_size=MAX_BODY, middlewares=[self._auth])
        r = app.router
        r.add_get("/harness/ping", self.ping)
        r.add_get("/harness/bootstrap.sh", self.bootstrap)
        r.add_get("/harness/maintenance.sh", self.maintenance)
        r.add_get("/harness/files/{name:.+}", self.files)
        r.add_post("/harness/log", self.guest_log)
        r.add_get("/harness/tools/{service}", self.tool_catalog)
        r.add_get("/harness/uploads/{id}", self.upload)
        r.add_get("/harness/secrets.env", self.secrets_env)
        r.add_get("/harness/models/status", self.models_status)
        r.add_get("/harness/models/files/{name:.+}", self.models_file)
        r.add_post("/harness/builtin", self.builtin)
        r.add_post("/harness/activity", self.tool_activity)
        r.add_post("/harness/egress", self.egress)
        r.add_get("/harness/guardian/next", self.guardian_next)
        r.add_post("/harness/guardian/result", self.guardian_result)
        r.add_get("/harness/widgets/next", self.widgets_next)
        r.add_post("/harness/widgets/result", self.widgets_result)
        r.add_get("/harness/widgets/names", self.widget_names)
        r.add_get("/harness/widgets/bundle/{name}", self.widget_bundle)
        r.add_post("/harness/{service}/{tool}", self.tool_call)
        r.add_route("*", "/llm/{path:.*}", self.llm)
        return app

    def _authorized(self, request: web.Request, root: bool) -> bool:
        given = request.headers.get(RELAY_HEADER, "")
        if not given and request.path.startswith("/llm/"):
            auth = request.headers.get("Authorization", "")
            if auth[:7].lower() == "bearer ":
                given = auth[7:].strip()
        if not given:
            return False
        if root:
            return hmac.compare_digest(given.encode(), self.root_token.encode())
        if request.path.startswith("/llm/") and any(hmac.compare_digest(given.encode(), t.encode())
                                                    for t in self.llm_tokens):
            return True
        return hmac.compare_digest(given.encode(), self.relay_token.encode()) or \
            hmac.compare_digest(given.encode(), self.root_token.encode())

    @web.middleware
    async def _auth(self, request: web.Request, handler: Callable) -> web.StreamResponse:
        path = request.path
        if not path.startswith(("/harness/", "/llm/")):
            self.harness.log("proxy", f"blocked unknown route {request.method} {path[:120]}")
            return _json(404, {"error": "unknown route"})
        root = path in ROOT_ONLY
        if not self._authorized(request, root):
            if root and self._authorized(request, False):
                self.harness.log("guard", f"refused {request.method} {path}: only the root token may call it")
                return _json(403, {"error": "only Dictator's root services may call this"})
            self.harness.log("proxy", f"refused {request.method} {path[:120]}: missing or wrong relay token")
            return _json(403, {"error": "forbidden"})
        heavy = path.startswith("/harness/") and ((request.method == "POST" and path != "/harness/log")
                                                  or path == "/harness/widgets/next")
        if heavy and not self.tools.enter():
            self.harness.log("proxy", f"busy: 32 tool calls already waiting; refused {request.method} {path}")
            return _json(503, {"ok": False, "error": "Dictator is busy with 32 other tool calls; try again in a moment"})
        try:
            return await handler(request)
        except web.HTTPException as e:
            if e.status == 404:
                return _json(404, {"error": "unknown harness route" if path.startswith("/harness/") else "unknown route"})
            if e.status == 413:
                return _json(413, {"error": "request too large"})
            raise
        finally:
            if heavy:
                self.tools.leave()

    # --- /harness/* ---
    async def ping(self, request: web.Request) -> web.Response:
        return web.Response(text="pong\n")

    def _guest_files(self) -> Any:
        return self.harness.components.get("guest_files")

    async def bootstrap(self, request: web.Request) -> web.Response:
        files = self._guest_files()
        if files is None:
            return _json(503, {"error": "guest files aren't ready"})
        return web.Response(body=files.bootstrap_sh().replace("\r\n", "\n").encode(), content_type="text/x-shellscript")

    async def maintenance(self, request: web.Request) -> web.Response:
        files = self._guest_files()
        script = files.maintenance_sh() if files is not None else None
        if not script:
            return _json(404, {"error": "no maintenance script"})
        return web.Response(body=script.replace("\r\n", "\n").encode(), content_type="text/x-shellscript")

    async def files(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        files = self._guest_files()
        if ".." in name.split("/") or name.startswith("/") or "\\" in name or files is None:
            return _json(404, {"error": "no such file"})
        data = files.file(name)
        if data is None:
            return _json(404, {"error": "no such file"})
        return web.Response(body=data, content_type="text/plain", charset="utf-8")

    async def guest_log(self, request: web.Request) -> web.Response:
        text = (await request.read()).decode("utf-8", "replace")
        files = self._guest_files()
        for line in text.splitlines():
            if not line:
                continue
            if files is not None:
                try:
                    files.on_guest_log(line)
                except Exception:
                    pass
            shown = guest_log_line(line)
            if shown is not None:
                self.harness.log("guest", self.redactor.redact(shown))
        return web.Response(status=204)

    async def tool_catalog(self, request: web.Request) -> web.Response:
        catalog = self.tools.catalog(request.match_info["service"])
        if catalog is None:
            return _json(404, {"error": "unknown tool service"})
        return _json(200, catalog)

    async def tool_call(self, request: web.Request) -> web.Response:
        self._check_config()
        body = await request.read()
        reply = await self.tools.call(request.match_info["service"], request.match_info["tool"], body, request.headers)
        if reply is None:
            return _json(404, {"error": "unknown harness route"})
        return _json(200, reply)

    async def upload(self, request: web.Request) -> web.Response:
        store = self.harness.components.get("uploads")
        item = store.get(request.match_info["id"]) if store is not None else None
        if item is None:
            return _json(404, {"ok": False, "error": "no attachment with that id; it may have expired"})
        self.harness.log("proxy", f"attachment {item.name} opened by the agent")
        session = self.sessions.resolve(request.headers.get("X-Harness-Session"), request.headers.get("X-Harness-Chat"))
        scoped = self.guard.scoped_attachment(session, item.data)
        if session != "unattributed-call":
            self.guard.note_outside(session, private=not scoped, because="telegram/open_attachment")
        return _json(200, {"ok": True, "result": {"id": item.id, "name": item.name, "mime_type": item.mime,
                                                  "bytes": len(item.data),
                                                  "data": base64.b64encode(item.data).decode()}})

    async def secrets_env(self, request: web.Request) -> web.Response:
        self._check_config()
        if self.harness.config.lockdown:
            return web.Response(text="", content_type="text/plain")
        try:
            values = self.harness.secrets.env_values()
        except Exception:
            values = {}
        return web.Response(text=secrets_env(values), content_type="text/plain")

    def _models(self) -> Any:
        return self.harness.components.get("deep_memory_models")

    async def models_status(self, request: web.Request) -> web.Response:
        models = self._models()
        text = models.status() if models is not None else "not installed"
        return web.Response(text=text, content_type="text/plain")

    async def models_file(self, request: web.Request) -> web.StreamResponse:
        models = self._models()
        name = request.match_info["name"]
        path = models.file(name) if models is not None and ".." not in name else None
        if path is None:
            return _json(404, {"error": "no such model file"})
        response = web.StreamResponse(headers={"Content-Type": "application/octet-stream"})
        await response.prepare(request)
        with open(path, "rb") as f:  # noqa: ASYNC230 - 1 MiB reads, as upstream; model files are local
            while chunk := f.read(CHUNK):
                await response.write(chunk)
        await response.write_eof()
        return response

    async def tool_activity(self, request: web.Request) -> web.Response:
        if request.content_length is not None and request.content_length > 64000:
            return _json(413, {"ok": False})
        try:
            data = await request.json()
        except ValueError:
            return _json(400, {"ok": False})
        if isinstance(data, dict) and self.harness.turns:
            self.harness.turns.observe_tool(data, self.redactor.redact)
        return web.Response(status=204)

    async def builtin(self, request: web.Request) -> web.Response:
        try:
            obj = json.loads(await request.read())
        except ValueError:
            obj = None
        tool = obj.get("tool") if isinstance(obj, dict) else None
        if not isinstance(tool, str) or not tool:
            return _json(400, {"error": 'expected {"tool": ..., "args": {...}}'})
        args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
        hermes_session = str(obj.get("session_id") or request.headers.get("X-Harness-Session") or "")
        conversation = str(obj.get("conversation_id") or "")
        session = self.sessions.resolve(hermes_session or conversation or None)
        refusal = await self.guard.builtin(session, tool, args, str(obj.get("tool_call_id") or ""))
        return _json(200, {"allow": True} if refusal is None else {"allow": False, "message": refusal})

    async def egress(self, request: web.Request) -> web.Response:
        try:
            obj = json.loads(await request.read())
        except ValueError:
            obj = {}
        obj = obj if isinstance(obj, dict) else {}
        host = str(obj.get("host") or "")
        port = obj.get("port") if isinstance(obj.get("port"), int) else 443
        allow = await self.guard.egress(host, port, obj.get("dns") is True, self.sessions.running(),
                                        EgressProcess.from_json(obj.get("process")))
        return _json(200, {"allow": allow})

    @staticmethod
    def _wait(request: web.Request) -> float:
        try:
            return float(request.query.get("wait", "25"))
        except ValueError:
            return 25.0

    async def _next(self, queue: VMJobQueue, request: web.Request) -> web.Response:
        job = await queue.next(self._wait(request))
        if job is None:
            return web.Response(status=204)
        return _json(200, job)

    async def _result(self, queue: VMJobQueue, request: web.Request) -> web.Response:
        try:
            obj = json.loads(await request.read())
        except ValueError:
            obj = None
        if not isinstance(obj, dict):
            return _json(400, {"ok": False, "error": "bad result"})
        return _json(200 if queue.complete(obj) else 404, {"ok": True})

    async def guardian_next(self, request: web.Request) -> web.Response:
        return await self._next(self.guardian_jobs, request)

    async def guardian_result(self, request: web.Request) -> web.Response:
        return await self._result(self.guardian_jobs, request)

    async def widgets_next(self, request: web.Request) -> web.Response:
        return await self._next(self.vm_jobs, request)

    async def widgets_result(self, request: web.Request) -> web.Response:
        return await self._result(self.vm_jobs, request)

    async def widget_names(self, request: web.Request) -> web.Response:
        library = self.harness.components.get("widgets")
        names = library.names() if library is not None else []
        return web.Response(text="".join(n + "\n" for n in names), content_type="text/plain")

    async def widget_bundle(self, request: web.Request) -> web.Response:
        library = self.harness.components.get("widgets")
        data = library.bundle(request.match_info["name"]) if library is not None else None
        if data is None:
            return _json(404, {"error": "no such widget"})
        return web.Response(body=data, content_type="application/gzip")

    # --- /llm/* ---
    async def llm(self, request: web.Request) -> web.StreamResponse:
        self._check_config()
        body = await request.read()
        llm = self.current_policy()
        p = self.provider()
        decision = llm.decide(request.path, request.method, body,
                              efforts=lambda model: self.efforts.efforts(p.id, model))
        if decision.status == 404:
            return _policy_error(404, decision.message)
        key = self.llm_key()
        if key is None:
            self.harness.log("proxy", f"no model key, refusing {request.method} {request.path}")
            return _policy_error(403, "the harness has no model key in this mode")
        if not decision.forward:
            self.harness.log("llm", f"rejected {request.method} {request.path}: {decision.message}")
            return _policy_error(decision.status, decision.message)
        completion = decision.path == "chat/completions" and request.method == "POST"
        # stored secrets out first: every path below (API key, Responses, the ChatGPT/Codex sign-in) sends this body
        out_body = decision.body
        if request.method != "GET" and out_body:
            out_body, changed = self.redactor.redact_bytes(out_body)
            if changed:
                self.harness.log("secrets", "removed secret values from a model request")
        chat: dict[str, Any] = {}
        if completion:
            if policy.is_background_memory_call(body) and not self.memory_calls.allow():
                if self.memory_calls.should_report():
                    self.harness.log("llm", f"deep memory made {policy.MEMORY_CALLS_PER_HOUR} model requests this hour; "
                                            "holding the rest until the hour passes so chats keep their budget")
                return _policy_error(429, "deep memory's hourly model budget is used up; try again later",
                                     "rate_limit_exceeded")
            count = self.usage.consume()
            if decision.rewritten_model is not None and decision.rewritten_model != self.harness.config.model:
                self.harness.log("llm", f"model {decision.rewritten_model or '<none>'} is not allowed, using "
                                        f"{llm.default_model}")
            try:
                chat = json.loads(out_body)
            except ValueError:
                chat = {}
            client = re.sub(r"[^A-Za-z0-9-]", "", request.headers.get(CLIENT_HEADER, ""))[:24]
            after = previous_tool_calls(chat)
            self.harness.log("llm", f"request #{count} today → chat/completions ({len(decision.body)} bytes)"
                                    f"{' from ' + client if client else ''}{' after ' + after if after else ''}")
            self._feed_learning(body)
            self._maybe_fetch_efforts(p, key, str(chat.get("model") or ""))
        if p.sign_in:
            return await self._forward_chatgpt(request, decision, chat)
        if completion and policy.wants_responses(p.id, str(chat.get("model") or "")):
            return await self._forward_responses(request, p, key, json.loads(out_body))
        return await self._forward(request, p, key, decision.path, out_body, completion)

    def _feed_learning(self, raw: bytes) -> None:
        try:
            redacted = json.loads(self.redactor.redact_bytes(raw)[0])
        except ValueError:
            return
        if not isinstance(redacted, dict):
            return
        for fn in (self.learning.note, self.recipes.note, self.on_completion_request):
            if fn is None:
                continue
            try:
                fn(redacted)
            except Exception as e:
                self.harness.log("tools", f"learning failed: {e!r}")

    def _maybe_fetch_efforts(self, p: Provider, key: str, model: str) -> None:
        now = time.time()
        if not self.efforts.needs_fetch(p.id, model, now) or p.sign_in:
            return
        self.efforts.store(p.id, {}, now)

        async def fetch() -> None:
            try:
                async with self._http().get(p.base_url.rstrip("/") + "/models", headers=p.headers(key),
                                            timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    if resp.status == 200:
                        self.efforts.store(p.id, parse_efforts(p.id, await resp.json(content_type=None)), time.time())
            except Exception:
                pass

        asyncio.ensure_future(fetch())

    @staticmethod
    def _peer_closed(request: web.Request) -> bool:
        transport = request.transport
        return transport is None or transport.is_closing()

    async def _forward(self, request: web.Request, p: Provider, key: str, path: str, body: bytes,
                       completion: bool) -> web.StreamResponse:
        url = p.base_url.rstrip("/") + "/" + path + (f"?{request.query_string}" if request.query_string else "")
        headers = {h: request.headers[h] for h in FORWARDED_HEADERS if h in request.headers}
        headers.update(p.headers(None if key == LOCAL_KEY else key))
        try:
            upstream = await asyncio.wait_for(
                self._http().request(request.method, url, data=body if request.method != "GET" else None,
                                     headers=headers, allow_redirects=False), REQUEST_TIMEOUT)
        except (aiohttp.ClientConnectorError, ConnectionRefusedError) as e:
            if p.is_local:
                return _json(503, {"ok": False, "error": {"message": f"{p.title} isn't running at {p.base_url}",
                                                          "type": "local_model_unavailable", "code": "notRunning"}})
            return _json(502, {"ok": False, "error": {"message": f"upstream request failed: {e}"}})
        except (TimeoutError, aiohttp.ClientError) as e:
            return _json(502, {"ok": False, "error": {"message": f"upstream request failed: {e or 'timeout'}"}})
        async with upstream:
            self._note_rate_limits(p, upstream.headers)
            if upstream.status >= 400:
                data = await upstream.read()
                self._log_upstream_error(upstream.status, data, body)
                return web.Response(status=upstream.status, body=data,
                                    headers={"Content-Type": upstream.headers.get("Content-Type", "application/json")})
            out_headers = {k: v for k, v in upstream.headers.items()
                           if k.lower() in ("content-type", "cache-control", "x-request-id", "openai-processing-ms")}
            response = web.StreamResponse(status=upstream.status, headers=out_headers)
            response.enable_chunked_encoding()
            await response.prepare(request)
            sse = "text/event-stream" in upstream.headers.get("Content-Type", "")
            try:
                while True:
                    if self._peer_closed(request):
                        return response
                    chunk = await asyncio.wait_for(upstream.content.readany(), IDLE_TIMEOUT if completion else REQUEST_TIMEOUT)
                    if not chunk:
                        break
                    await response.write(chunk)
            except (TimeoutError, aiohttp.ClientError, ConnectionResetError) as e:
                if sse:
                    error = {"error": {"message": f"the model's reply was cut off: {e or 'no data for a while'}",
                                       "type": "upstream_disconnected"}}
                    try:
                        await response.write(responses.sse(error))
                    except ConnectionResetError:
                        return response
            try:
                await response.write_eof()
            except ConnectionResetError:
                pass
            return response

    def _log_upstream_error(self, status: int, data: bytes, body: bytes) -> None:
        shown = self.redactor.redact(data[:300].decode("utf-8", "replace"))
        self.harness.log("llm", f"model provider answered {status}: {shown}")
        if status == 400:
            try:
                obj = json.loads(body)
                fields = {k: v for k, v in obj.items() if k not in ("messages", "tools", "input")}
                self.harness.log("llm", "request fields: " + self.redactor.redact(json.dumps(fields)[:600]))
            except (ValueError, AttributeError):
                pass
        elif status == 401:
            self.harness.log("llm", "the provider didn't accept the model key; store the right one in Dictator → Model")

    async def _streamer(self, request: web.Request) -> tuple[Callable, Callable, Callable[[], web.StreamResponse | None]]:
        holder: dict[str, web.StreamResponse] = {}

        async def start(status: int, headers: dict[str, str]) -> None:
            response = web.StreamResponse(status=status, headers=headers)
            response.enable_chunked_encoding()
            await response.prepare(request)
            holder["r"] = response

        async def write(data: bytes) -> None:
            if "r" in holder:
                await holder["r"].write(data)

        return start, write, lambda: holder.get("r")

    async def _forward_chatgpt(self, request: web.Request, decision: policy.Decision,
                               chat: dict[str, Any]) -> web.StreamResponse:
        if decision.path == "models":
            status, body = await self.chatgpt_forwarder.models()
            return _json(status, body)
        if decision.path != "chat/completions":
            return _policy_error(404, "ChatGPT plan sign-in supports chat and models only")
        config = self.harness.config
        options = {k: v for k, v in (("verbosity", config.verbosity), ("service_tier", config.serviceTier)) if v}
        start, write, response = await self._streamer(request)
        if config.chatGPTWebSocket:
            options["websocket"] = True
        reply = await self.chatgpt_forwarder.complete(chat, options, start, write, lambda: self._peer_closed(request))
        streamed = response()
        if streamed is not None:
            try:
                await streamed.write_eof()
            except ConnectionResetError:
                pass
            return streamed
        status, body = reply or (502, responses.error_json("ChatGPT gave no answer.", None))
        headers = {"x-should-retry": "false"} if status == 504 else None
        return web.Response(status=status, body=body, content_type="application/json", headers=headers)

    async def _forward_responses(self, request: web.Request, p: Provider, key: str,
                                 chat: dict[str, Any]) -> web.StreamResponse:
        """OpenAI/custom gpt-6*: chat -> Responses API with the API key, translated back."""
        translated = responses.request_from_chat(chat)
        headers = dict(p.headers(None if key == LOCAL_KEY else key), **{"Content-Type": "application/json",
                                                                       "Accept": "text/event-stream"})
        translator = responses.StreamTranslator(chat.get("stream") is True, str(chat.get("model") or ""),
                                                responses.StreamTranslator.output_limit_for(
                                                    chat.get("max_tokens") or chat.get("max_completion_tokens")))
        start, write, response = await self._streamer(request)
        emitted: tuple[int, bytes] | None = None

        async def emit(items: list[tuple[str, Any]]) -> None:
            nonlocal emitted
            for kind, value in items:
                if kind == "start":
                    await start(200, {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
                elif kind == "chunk":
                    await write(value)
                else:
                    emitted = value

        try:
            async with self._http().post(p.base_url.rstrip("/") + "/responses", data=json.dumps(translated).encode(),
                                         headers=headers, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as up:
                translator.head(up.status)
                self._note_rate_limits(p, up.headers)
                while True:
                    chunk = await asyncio.wait_for(up.content.readany(), IDLE_TIMEOUT)
                    if not chunk:
                        break
                    await emit(translator.feed(chunk))
                    if translator.capped or self._peer_closed(request):
                        break
            await emit(translator.finish())
        except (TimeoutError, aiohttp.ClientError) as e:
            await emit(translator.finish(str(e) or "timeout"))
        streamed = response()
        if streamed is not None:
            await streamed.write_eof()
            return streamed
        status, body = emitted or (502, responses.error_json("the model gave no answer", None))
        return web.Response(status=status, body=body, content_type="application/json")

    # --- lockdown status for the UI ---
    def lockdown_status(self) -> dict[str, Any]:
        return lockdown.status(bool(self.harness.config.lockdown), getattr(self.harness.config, "language", "") or "uz")
