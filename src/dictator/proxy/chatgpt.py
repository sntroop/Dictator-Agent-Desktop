"""ChatGPT plan sign-in and forwarding (ChatGPTAccount.swift, ChatGPTSignIn.swift, Harness+ChatGPT; study 02 §1.6, §2.7).

GAP (study 02 §6): `dynamic_agent_client`, `ext_agent_host_id`, the `chatgpt.tokens.use.direct` scope and
`x-codex-turn-state` belong to ChatGPT's private "agent plan sharing" interface. They are ported as the
upstream app uses them. Live account compatibility depends on the provider. The optional WebSocket mode
falls back to HTTP SSE only when socket negotiation fails before sending a model request.

Credentials JSON in the DPAPI secret `chatgpt-oauth`:
  {clientId, hostId, email, subject, idToken, accessToken, refreshToken, expiresAt, scopes, savedAt}
"""
# ruff: noqa: BLE001, S110 - a broken store, desk or hook must never take the proxy down
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets as _random
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp
from aiohttp import web

from . import responses

SECRET = "chatgpt-oauth"
ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
JWKS_URL = "https://auth.openai.com/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
SCOPE = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
REGISTRATION_CLIENT = "dynamic_agent_client"
APP_NAME = "Telegram Dictator"
CALLBACK_PORT = 1455
CALLBACK_TIMEOUT = 300.0
REFRESH_MARGIN = 300.0
RENEW_MARGIN = 900.0
REFRESH_BACKOFF = 60.0
TERMINAL_ERRORS = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                   "refresh_token_invalidated", "refresh_token_reused"}

FIRST_BYTE = 45.0
IDLE = 240.0
ATTEMPTS = 3
GIVE_UP_REPEAT = 3.0
TURN_STATE_LIFETIME = 900.0
TURN_STATE_MAX = 4096
TURN_STATE_ENTRIES = 200
LOOP_CUT_LIFETIME = 120.0
MODELS_FRESH = 600.0
MODELS_USABLE = 86400.0


class ChatGPTError(Exception):
    def __init__(self, message: str, status: int = 401, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


@dataclass
class Credentials:
    clientId: str = ""
    hostId: str = field(default_factory=lambda: f"urn:uuid:{uuid.uuid4()}")
    email: str | None = None
    subject: str | None = None
    idToken: str | None = None
    accessToken: str | None = None
    refreshToken: str | None = None
    expiresAt: float | None = None
    scopes: list[str] = field(default_factory=list)
    savedAt: float = 0.0

    @property
    def signed_in(self) -> bool:
        return bool(self.refreshToken) and bool(self.clientId)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Credentials:
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def pkce_pair() -> tuple[str, str]:
    verifier = _b64url(os.urandom(48))
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


@dataclass
class Authorization:
    url: str
    state: str
    nonce: str
    verifier: str
    redirect_uri: str


class ChatGPTAccount:
    secret_name = SECRET

    def __init__(self, secrets: Any, log: Callable[[str], None] = lambda _m: None,
                 session: Callable[[], aiohttp.ClientSession] | None = None):
        self.secrets = secrets
        self.log = log
        self._session_factory = session
        self._lock = asyncio.Lock()
        self._cache: tuple[float, Credentials] | None = None
        self._failed_at = 0.0
        self.on_sign_in_ended: Callable[[], None] = lambda: None
        self.verify_id_token: Callable[[str, str, str], Awaitable[dict[str, Any]]] = self._verify_id_token

    # --- storage ---
    def load(self) -> Credentials:
        now = time.time()
        if self._cache and now - self._cache[0] < 30:
            return self._cache[1]
        creds = Credentials()
        try:
            raw = self.secrets.get(self.secret_name)
            if raw:
                creds = Credentials.from_json(json.loads(raw))
        except Exception:
            pass
        self._cache = (now, creds)
        return creds

    def save(self, creds: Credentials) -> None:
        creds.savedAt = time.time()
        self.secrets.set(self.secret_name, json.dumps(asdict(creds)))
        self._cache = (time.time(), creds)

    def sign_out(self) -> None:
        creds = self.load()
        self.save(Credentials(clientId=creds.clientId, hostId=creds.hostId, email=creds.email))
        self.on_sign_in_ended()

    @property
    def signed_in(self) -> bool:
        return self.load().signed_in

    def _session(self) -> aiohttp.ClientSession:
        if self._session_factory:
            return self._session_factory()
        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30))

    # --- sign-in ---
    def authorization(self, redirect_uri: str) -> Authorization:
        creds = self.load()
        state, nonce = _b64url(os.urandom(24)), _b64url(os.urandom(32))
        verifier, challenge = pkce_pair()
        items = [("client_id", creds.clientId or REGISTRATION_CLIENT)]
        if not creds.clientId:
            items.append(("agent_name_hint", APP_NAME))
        items += [("ext_agent_host_id", creds.hostId), ("response_type", "code"), ("redirect_uri", redirect_uri),
                  ("scope", SCOPE), ("resource", RESOURCE), ("state", state), ("nonce", nonce),
                  ("code_challenge", challenge), ("code_challenge_method", "S256")]
        if creds.clientId and creds.email:
            items.append(("login_hint", creds.email))
        query = urlencode(items).replace("+", "%20")
        if not creds.hostId:
            creds.hostId = f"urn:uuid:{uuid.uuid4()}"
        return Authorization(f"{AUTHORIZE_URL}?{query}", state, nonce, verifier, redirect_uri)

    async def sign_in(self, open_url: Callable[[str], None], timeout: float = CALLBACK_TIMEOUT) -> Credentials:
        """Run the loopback OAuth flow on 127.0.0.1:1455 (else an ephemeral port)."""
        done: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()

        async def callback(request: web.Request) -> web.Response:
            query = {k: v[-1] for k, v in parse_qs(request.query_string).items()}
            if not done.done():
                done.set_result(query)
            ok = "code" in query and "error" not in query
            text = ("Dictator: ChatGPT ulandi. Bu oynani yopishingiz mumkin." if ok
                    else "Dictator: ChatGPT ulanmadi. Dictator oynasiga qayting.")
            return web.Response(text=f"<html><body><p>{text}</p></body></html>", content_type="text/html")

        app = web.Application()
        app.router.add_get("/auth/callback", callback)
        runner = web.AppRunner(app)
        await runner.setup()
        site = None
        for port in (CALLBACK_PORT, 0):
            try:
                site = web.TCPSite(runner, "127.0.0.1", port)
                await site.start()
                break
            except OSError:
                site = None
        if site is None:
            await runner.cleanup()
            raise ChatGPTError("couldn't open the sign-in callback port")
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        auth = self.authorization(f"http://127.0.0.1:{port}/auth/callback")
        try:
            open_url(auth.url)
            query = await asyncio.wait_for(done, timeout)
        except TimeoutError:
            raise ChatGPTError("the ChatGPT sign-in timed out") from None
        finally:
            await runner.cleanup()
        return await self.complete(auth, query)

    async def complete(self, auth: Authorization, query: dict[str, str]) -> Credentials:
        if query.get("error"):
            raise ChatGPTError(f"ChatGPT sign-in failed: {query.get('error_description') or query['error']}")
        if query.get("state") != auth.state or not query.get("code"):
            raise ChatGPTError("the ChatGPT sign-in answer didn't match this request")
        creds = self.load()
        issued = query.get("client_id") or ""
        if issued:
            if creds.clientId and creds.clientId != issued:
                raise ChatGPTError("ChatGPT answered for a different app registration; try signing in again")
            creds.clientId = issued
        if not creds.clientId:
            raise ChatGPTError("ChatGPT didn't register Dictator")
        form = {"grant_type": "authorization_code", "client_id": creds.clientId, "code": query["code"],
                "code_verifier": auth.verifier, "redirect_uri": auth.redirect_uri, "resource": RESOURCE}
        tokens = await self._token(form)
        claims: dict[str, Any] = {}
        if tokens.get("id_token"):
            claims = await self.verify_id_token(tokens["id_token"], creds.clientId, auth.nonce)
        scopes = str(tokens.get("scope") or "").split()
        if PLAN_SCOPE not in scopes:
            raise ChatGPTError("This ChatGPT account didn't allow plan usage in other apps.")
        creds.idToken = tokens.get("id_token")
        creds.accessToken = tokens.get("access_token")
        creds.refreshToken = tokens.get("refresh_token") or creds.refreshToken
        creds.expiresAt = time.time() + float(tokens.get("expires_in") or 3600)
        creds.scopes = scopes
        creds.email = claims.get("email") or creds.email
        creds.subject = claims.get("sub") or creds.subject
        self.save(creds)
        self.log(f"signed in to ChatGPT{' as ' + creds.email if creds.email else ''}")
        return creds

    async def _token(self, form: dict[str, str]) -> dict[str, Any]:
        own = self._session_factory is None
        session = self._session()
        try:
            async with session.post(self._token_url(), data=form, headers={"Accept": "application/json"}) as resp:
                text = await resp.text()
                status = resp.status
        finally:
            if own:
                await session.close()
        try:
            body = json.loads(text)
        except ValueError:
            body = {}
        if status >= 400:
            code = body.get("error") if isinstance(body, dict) else None
            if isinstance(code, dict):
                code = code.get("code")
            err = ChatGPTError(str(code or f"token endpoint answered {status}"), status=401, retryable=status >= 500)
            err.code = code  # type: ignore[attr-defined]
            raise err
        return body if isinstance(body, dict) else {}

    def _token_url(self) -> str:
        return TOKEN_URL

    @staticmethod
    async def _verify_id_token(token: str, client_id: str, nonce: str) -> dict[str, Any]:
        try:
            import jwt  # PyJWT, optional group "proxy"
        except ImportError as e:
            raise ChatGPTError("PyJWT is missing (uv sync --extra proxy); can't check the ChatGPT sign-in") from e

        def check() -> dict[str, Any]:
            key = jwt.PyJWKClient(JWKS_URL).get_signing_key_from_jwt(token)
            claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=client_id, issuer=ISSUER, leeway=60)
            if claims.get("nonce") != nonce:
                raise ChatGPTError("the ChatGPT sign-in token didn't match this request")
            return claims

        try:
            return await asyncio.to_thread(check)
        except ChatGPTError:
            raise
        except Exception as e:
            raise ChatGPTError(f"the ChatGPT sign-in token couldn't be checked: {e}") from e

    # --- tokens ---
    async def access_token(self, margin: float = REFRESH_MARGIN) -> str:
        async with self._lock:
            creds = self.load()
            if not creds.signed_in:
                raise ChatGPTError("Sign in to ChatGPT first: /login chatgpt or Dictator → Model.", 401)
            now = time.time()
            valid = bool(creds.accessToken) and (creds.expiresAt or 0) > now
            if valid and (creds.expiresAt or 0) - now > margin:
                return creds.accessToken or ""
            if now - self._failed_at < REFRESH_BACKOFF:
                if valid:
                    return creds.accessToken or ""
                raise ChatGPTError("ChatGPT sign-in couldn't be renewed; trying again shortly.", 503, True)
            try:
                return await self._refresh(creds)
            except ChatGPTError as e:
                self._failed_at = time.time()
                if getattr(e, "code", None) in TERMINAL_ERRORS:
                    self._cache = None
                    newer = self.load()
                    if newer.refreshToken and newer.refreshToken != creds.refreshToken:
                        try:
                            return await self._refresh(newer)
                        except ChatGPTError:
                            pass
                    self.log("ChatGPT ended the sign-in; sign in again")
                    self.sign_out()
                    raise ChatGPTError(responses.SIGN_IN_AGAIN, 401) from None
                if valid:
                    return creds.accessToken or ""
                raise ChatGPTError("ChatGPT sign-in couldn't be renewed; try again in a minute.", 503, True) from None

    async def _refresh(self, creds: Credentials) -> str:
        tokens = await self._token({"grant_type": "refresh_token", "client_id": creds.clientId,
                                    "refresh_token": creds.refreshToken or "", "resource": RESOURCE})
        creds.accessToken = tokens.get("access_token")
        if tokens.get("refresh_token"):
            creds.refreshToken = tokens["refresh_token"]
        creds.expiresAt = time.time() + float(tokens.get("expires_in") or 3600)
        if tokens.get("scope"):
            creds.scopes = str(tokens["scope"]).split()
        self.save(creds)
        self._failed_at = 0.0
        return creds.accessToken or ""


class TurnStates:
    """x-codex-turn-state per conversation (sticky routing)."""

    def __init__(self) -> None:
        self._items: dict[str, tuple[str, float]] = {}

    def get(self, conversation: str) -> str | None:
        item = self._items.get(conversation)
        if item and time.time() - item[1] < TURN_STATE_LIFETIME:
            return item[0]
        self._items.pop(conversation, None)
        return None

    def put(self, conversation: str, value: str) -> None:
        if not conversation or not value or len(value) > TURN_STATE_MAX:
            return
        self._items[conversation] = (value, time.time())
        if len(self._items) > TURN_STATE_ENTRIES:
            oldest = min(self._items, key=lambda k: self._items[k][1])
            self._items.pop(oldest, None)

    def clear(self, conversation: str) -> None:
        self._items.pop(conversation, None)


def new_user_turn(chat: dict[str, Any]) -> bool:
    """A new user turn starts unless the last messages are tool results of the last assistant call."""
    messages = [m for m in chat.get("messages") or [] if isinstance(m, dict)]
    return not (messages and messages[-1].get("role") in ("tool", "function"))


def fingerprint(chat: dict[str, Any]) -> str:
    data = json.dumps(chat.get("messages") or [], sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()[:12]


SendStart = Callable[[int, dict[str, str]], Awaitable[None]]
SendChunk = Callable[[bytes], Awaitable[None]]


class ChatGPTForwarder:
    """Forward a chat/completions request to the ChatGPT plan over the Responses API (HTTP SSE)."""

    def __init__(self, account: ChatGPTAccount, session: Callable[[], aiohttp.ClientSession],
                 log: Callable[[str], None], base: str = RESOURCE):
        self.account = account
        self._session = session
        self.log = log
        self.base = base
        self.turn_states = TurnStates()
        self._ws_retry_after = 0.0
        self.drop_service_tier = False
        self._gave_up: dict[str, float] = {}
        self._loop_cuts: dict[str, float] = {}
        self._models: tuple[float, dict[str, Any]] | None = None
        self._catalog: list[Any] = []                        # catalog.ModelInfo from the last full listing
        self.last_usage: Any = None                          # usage.Usage from the last answer's x-codex-* headers

    def build_request(self, chat: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        return responses.request_from_chat(chat, options)

    def request_headers(self, token: str, conversation: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                "Accept": "text/event-stream", "session_id": conversation, "conversation_id": conversation}

    async def models(self) -> tuple[int, dict[str, Any]]:
        now = time.time()
        if self._models and now - self._models[0] < MODELS_FRESH:
            return 200, self._models[1]
        try:
            token = await self.account.access_token()
            async with self._session().get(f"{self.base}/models", headers={"Authorization": f"Bearer {token}"},
                                           timeout=aiohttp.ClientTimeout(total=20)) as resp:
                body = await resp.json(content_type=None)
                if resp.status == 200:
                    listed = responses.models_list(body)
                    self._models = (now, listed)
                    return 200, listed
        except ChatGPTError as e:
            return e.status, {"error": {"message": str(e), "type": "chatgpt"}}
        except Exception:
            pass
        if self._models and now - self._models[0] < MODELS_USABLE:
            return 200, self._models[1]
        return 502, {"error": {"message": "ChatGPT's model list isn't available right now", "type": "chatgpt"}}

    async def complete(self, chat: dict[str, Any], options: dict[str, Any], start: SendStart, write: SendChunk,
                       peer_closed: Callable[[], bool] = lambda: False) -> tuple[int, bytes] | None:
        """Stream or answer. Returns (status, body) when the reply was not streamed, else None."""
        try:
            token = await self.account.access_token()
        except ChatGPTError as e:
            return e.status, json.dumps({"error": {"message": str(e), "type": "chatgpt"}}).encode()
        streaming = chat.get("stream") is True
        opts = dict(options)
        socket_mode = opts.pop("websocket", False)
        if self.drop_service_tier:
            opts.pop("service_tier", None)
        request = self.build_request(chat, opts)
        conversation = request.get("prompt_cache_key") or ""
        print_ = fingerprint(chat)
        if time.time() - self._gave_up.get(conversation, 0) < GIVE_UP_REPEAT:
            return 504, _timeout_body()
        if new_user_turn(chat):
            self.turn_states.clear(conversation)
        loop_guard = time.time() - self._loop_cuts.get(print_, 0) >= LOOP_CUT_LIFETIME
        max_tokens = chat.get("max_tokens") or chat.get("max_completion_tokens")
        headers = self.request_headers(token, conversation)
        state = self.turn_states.get(conversation)
        if state:
            headers["x-codex-turn-state"] = state
        body = json.dumps(request, ensure_ascii=False).encode()
        for attempt in range(1, ATTEMPTS + 1):
            translator = responses.StreamTranslator(streaming, str(chat.get("model") or ""),
                                                    responses.StreamTranslator.output_limit_for(
                                                        max_tokens if isinstance(max_tokens, int) else None),
                                                    loop_guard)
            result = await self._attempt(headers, body, translator, start, write, peer_closed, conversation, socket_mode)
            if result == "stalled" and not translator.started:
                self.log(f"ChatGPT didn't answer (attempt {attempt} of {ATTEMPTS})")
                continue
            if translator.looping:
                self._loop_cuts[print_] = time.time()
            if isinstance(result, tuple):
                status, payload = result
                mentions = any(w in payload for w in (b"service_tier", b"priority", b"unsupported"))
                if "service_tier" in opts and (status == 429 or (status in (400, 403) and mentions)):
                    self.drop_service_tier = True
                    self.log("ChatGPT refused the service tier; it is left out from now on")
                return result
            return None
        self._gave_up[conversation] = time.time()
        return 504, _timeout_body()

    def _upstream_headers(self, headers, conversation):
        from .usage import parse_codex_headers

        limits = parse_codex_headers(headers)
        if limits is not None:
            self.last_usage = limits
        if value := headers.get("x-codex-turn-state"):
            self.turn_states.put(conversation, value)

    async def _attempt(self, headers: dict[str, str], body: bytes, translator: responses.StreamTranslator,
                       start: SendStart, write: SendChunk, peer_closed: Callable[[], bool], conversation: str, socket_mode: bool = False
                       ) -> str | tuple[int, bytes] | None:
        emitted: tuple[int, bytes] | None = None

        async def emit(items: list[tuple[str, Any]]) -> None:
            nonlocal emitted
            for kind, value in items:
                if kind == "start":
                    await start(200, {"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
                elif kind == "chunk":
                    await write(value)
                elif kind == "respond":
                    emitted = value

        if socket_mode and time.monotonic() >= self._ws_retry_after:
            try:
                ws_headers = {k: v for k, v in headers.items() if k.lower() not in ("content-type", "accept")}
                ws_headers["OpenAI-Beta"] = "responses_websockets=2026-02-06"
                ws = await asyncio.wait_for(self._session().ws_connect(f"{self.base}/responses", headers=ws_headers,
                                              max_msg_size=8 * 1024 * 1024), min(5, FIRST_BYTE))
            except (TimeoutError, aiohttp.ClientError):
                self._ws_retry_after = time.monotonic() + 120
            else:
                try:
                    # aiohttp exposes the upgrade headers on the underlying ClientResponse.
                    if upgraded := getattr(ws, "_response", None):
                        self._upstream_headers(upgraded.headers, conversation)
                    payload = json.loads(body)
                    for k in ("stream", "background"):
                        payload.pop(k, None)
                    payload["type"] = "response.create"
                    if peer_closed():
                        return None
                    await asyncio.wait_for(ws.send_json(payload), FIRST_BYTE)
                    translator.head(200)
                    first = True
                    while not peer_closed():
                        packet = await ws.receive(timeout=FIRST_BYTE if first else IDLE)
                        if packet.type not in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                            break
                        event = json.loads(packet.data)
                        if not isinstance(event, dict):
                            raise ValueError("Malformed Responses event")
                        await emit(translator.feed(b"data: " + json.dumps(event).encode() + b"\n\n"))
                        first = False
                        if event.get("type") in ("response.completed", "response.failed", "response.incomplete", "error") or translator.capped:
                            break
                    if not peer_closed():
                        await emit(translator.finish())
                except (TimeoutError, ValueError, aiohttp.ClientError, OSError) as e:
                    if not peer_closed():
                        await emit(translator.finish(str(e) or "WebSocket timed out"))
                finally:
                    await ws.close()
                return emitted
        try:
            resp = await asyncio.wait_for(self._session().post(f"{self.base}/responses", data=body, headers=headers),
                                          FIRST_BYTE)
        except TimeoutError:
            return "stalled"
        except aiohttp.ClientError as e:
            await emit(translator.finish(str(e)))
            return emitted
        async with resp:
            translator.head(resp.status)
            self._upstream_headers(resp.headers, conversation)
            first = True
            while True:
                if peer_closed():
                    return None
                try:
                    chunk = await asyncio.wait_for(resp.content.readany(), FIRST_BYTE if first else IDLE)
                except TimeoutError:
                    if not translator.started:
                        return "stalled"
                    await emit(translator.finish("no data for a while"))
                    return emitted
                except aiohttp.ClientError as e:
                    await emit(translator.finish(str(e)))
                    return emitted
                first = False
                if not chunk:
                    break
                await emit(translator.feed(chunk))
                if translator.capped:
                    break
        await emit(translator.finish())
        return emitted


def _timeout_body() -> bytes:
    return json.dumps({"error": {"message": "ChatGPT is not answering right now. Try again in a minute.",
                                 "type": "chatgpt", "code": "timeout"}}).encode()


def random_state() -> str:
    return _random.token_urlsafe(24)


def callback_query(url: str) -> dict[str, str]:
    return {k: v[-1] for k, v in parse_qs(urlsplit(url).query).items()}
