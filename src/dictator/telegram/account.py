"""The user's Telegram account for the executor: login API for the UI (study 03 §5.3).

- `api_id`/`api_hash` (from my.telegram.org) are in the DPAPI secret `telegram-api` as JSON.
- The Telethon StringSession is a full account credential: only in the DPAPI secret `telethon-session`, never in a
  file, the config, the journal or the container. Nothing here logs it, the phone code or the password.
- The user types the phone, code and password in Dictator's own window; they never go through the agent.

States: no_api → signed_out → code_sent → (password_needed →) ready; qr_waiting is the QR alternative.
The stored session is deleted only when Telegram says it is over (401 / AUTH_KEY_DUPLICATED); a network, flood-wait or
server problem keeps it, shows "retrying" in signed_out, and reconnects in the background.
All methods return `status()` (a dict for the UI) and put a localized message in `status()["message"]`.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Callable

from .executor import ChatResolver, display_name
from .i18n import tr, ui_lang

API_SECRET = "telegram-api"
SESSION_SECRET = "telethon-session"
FIRST_TRY = 15.0                               # the connect at app start; the other startup hooks wait for it
RETRY_TRY = 60.0                               # each later attempt
RETRY_DELAYS = (5.0, 15.0, 30.0, 60.0, 120.0, 300.0)   # then every 300 s until it connects

ClientFactory = Callable[[str, int, str], Any]


def session_gone(error: BaseException) -> bool:
    """Telegram itself says this session can't be used any more (signed out elsewhere, revoked, account deleted),
    as opposed to a network, flood-wait or server problem, after which the session is still good."""
    from telethon import errors

    return isinstance(error, (errors.UnauthorizedError, errors.AuthKeyDuplicatedError))


async def signed_in_user(client: Any) -> Any:
    """The account the session belongs to, or None when Telegram says the session is over. Raises on anything else
    (no connection, flood wait, Telegram's 500/503): unlike Telethon's is_user_authorized(), that isn't "signed out"."""
    from telethon.tl import functions, types

    try:
        users = await client(functions.users.GetUsersRequest([types.InputUserSelf()]))
    except Exception as e:
        if session_gone(e):
            return None
        raise
    if not users:
        raise RuntimeError("Telegram returned no user for this session")
    return users[0]


def default_client_factory(session: str, api_id: int, api_hash: str) -> Any:
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    try:
        from importlib.metadata import version

        app_version = version("dictator-win")
    except Exception:
        app_version = "0.1"
    return TelegramClient(
        StringSession(session or None),
        api_id,
        api_hash,
        device_model="Dictator for Windows",
        system_version="Windows",
        app_version=app_version,
        lang_code="uz",
        system_lang_code="uz",
        flood_sleep_threshold=5,
        request_retries=3,
        auto_reconnect=True,
    )


def mask_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) < 6:
        return "+" + "•" * len(digits) if digits else ""
    return "+" + digits[:3] + "•" * (len(digits) - 5) + digits[-2:]


class TelegramAccount:
    def __init__(
        self,
        harness: Any,
        *,
        client_factory: ClientFactory | None = None,
        permissions: Callable[[], Any] | None = None,
        on_ready: Callable[[TelegramAccount], None] | None = None,
        on_signed_out: Callable[[TelegramAccount], None] | None = None,
    ):
        self.harness = harness
        self.session_secret = SESSION_SECRET
        self.client_factory = client_factory or default_client_factory
        self.permissions = permissions
        self.on_ready = on_ready
        self.on_signed_out = on_signed_out
        self.client: Any = None
        self._client_api: tuple[int, str] | None = None
        self.resolver: ChatResolver | None = None
        self.state = "no_api"
        self.message = ""
        self._message_key = ""
        self._message_args: dict[str, Any] = {}
        self.error = ""
        self.key = ""  # Telegram user id once signed in
        self.display = ""
        self.username = ""
        self._phone = ""
        self._phone_code_hash = ""
        self._qr: Any = None
        self._qr_url = ""
        self._qr_task: asyncio.Task[Any] | None = None
        self._retry_task: asyncio.Task[Any] | None = None
        self._lock = asyncio.Lock()
        if self.api() is not None:
            self.state = "signed_out"

    # --- secrets ---
    @property
    def secrets(self) -> Any:
        return self.harness.secrets

    def api(self) -> tuple[int, str] | None:
        try:
            raw = self.secrets.get(API_SECRET)
        except Exception:
            return None
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return int(data["api_id"]), str(data["api_hash"])
        except (ValueError, KeyError, TypeError):
            return None

    def set_api(self, api_id: Any, api_hash: str) -> dict[str, Any]:
        try:
            number = int(str(api_id).strip())
        except ValueError:
            return self._fail("login.bad_api")
        api_hash = (api_hash or "").strip()
        if number <= 0 or not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
            return self._fail("login.bad_api")
        self.secrets.set(API_SECRET, json.dumps({"api_id": number, "api_hash": api_hash}))
        if self.state == "no_api":
            self.state = "signed_out"
        self.error = ""
        return self.status()

    def _session(self) -> str:
        try:
            return self.secrets.get(self.session_secret) or ""
        except Exception:
            return ""

    def _save_session(self) -> None:
        try:
            value = self.client.session.save()
        except Exception:
            return
        if value:
            self.secrets.set(self.session_secret, value)

    # --- status ---
    @property
    def connected(self) -> bool:
        return self.state == "ready" and self.client is not None and bool(self.client.is_connected())

    @property
    def lang(self) -> str:
        return ui_lang(self.harness)

    def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"state": self.state, "message": self.message, "api_configured": self.api() is not None}
        if self._message_key:
            out["message_key"], out["message_args"] = self._message_key, self._message_args
        if self.error:
            out["error"] = self.error
        if self._phone:
            out["phone"] = mask_phone(self._phone)
        if self.state == "ready":
            out["user"] = {"id": self.key, "name": self.display, "username": self.username or None}
        if self.state == "qr_waiting" and self._qr is not None:
            out["qr_url"] = self._qr_url
        return out

    def _set(self, state: str, key: str = "", **args: Any) -> dict[str, Any]:
        self.state = state
        self._message_key, self._message_args = key, args
        self.message = tr(key, self.lang, **args) if key else ""
        self.error = ""
        return self.status()

    def _fail(self, key: str, **args: Any) -> dict[str, Any]:
        self._message_key, self._message_args = key, args
        self.message = tr(key, self.lang, **args)
        self.error = key
        return self.status()

    def _log(self, text: str) -> None:
        try:
            self.harness.log("telegram", text)
        except Exception:
            pass

    # --- connection ---
    async def _client(self) -> Any:
        api = self.api()
        if self.client is not None and self._client_api != api:
            await self._drop_client()
        if self.client is None:
            if api is None:
                return None
            self.client = self.client_factory(self._session(), api[0], api[1])
            self._client_api = api
            self.resolver = ChatResolver(self.client, self.permissions or _default_permissions)
        if not self.client.is_connected():
            await self.client.connect()
        return self.client

    async def start(self) -> dict[str, Any]:
        """At app start: connect with the stored session, if any. The session is forgotten only when Telegram says it
        is over; when Telegram can't be reached (or asks to wait, or fails), it is kept and the connect is retried in
        the background, and start() returns within FIRST_TRY so the other startup hooks don't wait on it."""
        if self.api() is None:
            return self._set("no_api")
        if not self._session():
            return self._set("signed_out")
        try:
            settled = await self._connect_saved(FIRST_TRY, RETRY_DELAYS[0])
        except Exception as e:  # noqa: BLE001 - e.g. the signed-in session couldn't be stored
            self._log(f"start failed: {type(e).__name__}")
            return self._fail("login.failed", error=type(e).__name__)
        if not settled:
            self._stop_retrying()
            self._retry_task = asyncio.ensure_future(self._keep_trying())
        return self.status()

    async def _connect_saved(self, timeout: float, next_delay: float) -> bool:
        """One attempt with the stored session. True when it's settled (ready, or the session is over); False after a
        problem that leaves the session good (the message says when the next attempt is)."""
        async with self._lock:
            if self.state != "signed_out" or not self._session() or self.api() is None:
                return True  # signed in meanwhile, signing in by hand, or nothing to connect with
            try:
                me = await asyncio.wait_for(self._connect_and_check(), timeout)
            except Exception as e:  # noqa: BLE001 - every other failure keeps the session
                await self._drop_client()
                name = type(e).__name__
                wait = max(next_delay, float(getattr(e, "seconds", 0) or 0))
                self.error = name
                self._message_key, self._message_args = "login.reconnecting", {"error": name, "seconds": int(wait)}
                self.message = tr(self._message_key, self.lang, **self._message_args)
                self._log(f"connect failed ({name}); the session is kept, trying again in {int(wait)} s")
                return False
            if me is None:
                await self._drop_client()
                self.secrets.delete(self.session_secret)
                self._set("signed_out", "login.session_ended")
                if self.on_signed_out:
                    self.on_signed_out(self)
                self._log("Telegram ended the saved session; the user signs in again")
                return True
            await self._became_ready(me)
            return True

    async def _connect_and_check(self) -> Any:
        client = await self._client()
        return await signed_in_user(client)

    async def _keep_trying(self) -> None:
        attempt = 0
        while True:
            delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
            await asyncio.sleep(delay)
            attempt += 1
            following = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
            try:
                if await self._connect_saved(RETRY_TRY, following):
                    return
            except Exception as e:  # noqa: BLE001
                self._log(f"reconnect failed: {type(e).__name__}")
                return

    def _stop_retrying(self) -> None:
        task, self._retry_task = self._retry_task, None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def _drop_client(self) -> None:
        """Forget a client whose connect failed half-way; the next attempt builds a fresh one."""
        client, self.client, self.resolver = self.client, None, None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001, S110
                pass

    async def ensure_connected(self) -> None:
        if self.state != "ready":
            from ..contracts import TelegramActionError

            raise TelegramActionError("No Telegram account is signed in. The user can sign in in Dictator › Telegram.")
        if self.client is not None and not self.client.is_connected():
            await self.client.connect()

    async def stop(self) -> None:
        self._stop_retrying()
        await self._cancel_qr_wait()
        if self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:
                pass

    async def _became_ready(self, me: Any = None) -> dict[str, Any]:
        if me is None:
            me = await self.client.get_me()
        self.key = str(me.id)
        self.display = display_name(me)
        self.username = me.username or ""
        self._phone = ""
        self._phone_code_hash = ""
        self._save_session()
        self._set("ready", "login.ready", name=self.display)
        self._log(f"signed in as user {self.key}")
        if self.on_ready:
            self.on_ready(self)
        return self.status()

    # --- phone login ---
    async def begin_login(self, phone: str) -> dict[str, Any]:
        from telethon import errors

        self._stop_retrying()  # the user signs in by hand now
        async with self._lock:
            if self.api() is None:
                return self._fail("login.no_api")
            phone = re.sub(r"[\s()-]", "", phone or "")
            if not re.fullmatch(r"\+?\d{7,15}", phone):
                return self._fail("login.phone_invalid")
            await self._cancel_qr_wait()
            try:
                client = await self._client()
                sent = await client.send_code_request(phone)
            except errors.FloodWaitError as e:
                return self._fail("login.flood", seconds=e.seconds)
            except (errors.PhoneNumberInvalidError, errors.PhoneNumberUnoccupiedError):
                return self._fail("login.phone_invalid")
            except errors.PhoneNumberBannedError:
                return self._fail("login.phone_banned")
            except errors.RPCError as e:
                return self._fail("login.failed", error=getattr(e, "message", type(e).__name__))
            self._phone = phone
            self._phone_code_hash = getattr(sent, "phone_code_hash", "")
            return self._set("code_sent", "login.code_sent")

    async def submit_code(self, code: str) -> dict[str, Any]:
        from telethon import errors

        async with self._lock:
            if self.state != "code_sent":
                return self._fail("login.wrong_state")
            code = re.sub(r"\D", "", code or "")
            try:
                await self.client.sign_in(phone=self._phone, code=code, phone_code_hash=self._phone_code_hash)
            except errors.SessionPasswordNeededError:
                return self._set("password_needed", "login.password_needed")
            except errors.PhoneCodeInvalidError:
                return self._fail("login.code_invalid")
            except errors.PhoneCodeExpiredError:
                self._set("signed_out")
                return self._fail("login.code_expired")
            except errors.FloodWaitError as e:
                return self._fail("login.flood", seconds=e.seconds)
            except errors.RPCError as e:
                return self._fail("login.failed", error=getattr(e, "message", type(e).__name__))
            return await self._became_ready()

    async def submit_password(self, password: str) -> dict[str, Any]:
        from telethon import errors

        async with self._lock:
            if self.state != "password_needed":
                return self._fail("login.wrong_state")
            try:
                await self.client.sign_in(password=password)
            except errors.PasswordHashInvalidError:
                return self._fail("login.password_invalid")
            except errors.FloodWaitError as e:
                return self._fail("login.flood", seconds=e.seconds)
            except errors.RPCError as e:
                return self._fail("login.failed", error=getattr(e, "message", type(e).__name__))
            finally:
                password = ""  # noqa: F841  (drop the reference early)
            return await self._became_ready()

    # --- QR login ---
    async def begin_qr_login(self, ignored_ids: list[int] | None = None) -> dict[str, Any]:
        """Show `status()["qr_url"]` as a QR code; the result arrives by itself (poll `status()`)."""
        from telethon import errors

        self._stop_retrying()
        async with self._lock:
            if self.state == "ready" or self._session():
                return self.status()
            if self.api() is None:
                return self._fail("login.no_api")
            refreshing = self.state == "qr_waiting" and self._qr is not None
            await self._cancel_qr_wait()
            self._set("signed_out")
            try:
                client = await self._client()
                if refreshing:
                    await self._qr.recreate()
                else:
                    self._qr = await client.qr_login(ignored_ids=ignored_ids) if ignored_ids else await client.qr_login()
                if await self._publish_qr(self._qr):
                    return self.status()
            except errors.SessionPasswordNeededError:
                return self._set("password_needed", "login.password_needed")
            except errors.AuthTokenExpiredError:
                return self._fail("login.qr_expired")
            except errors.FloodWaitError as e:
                return self._fail("login.flood", seconds=e.seconds)
            except errors.RPCError as e:
                return self._fail("login.failed", error=getattr(e, "message", type(e).__name__))
            self._qr_task = asyncio.create_task(self._wait_qr(self._qr))
            return self._set("qr_waiting", "login.qr_scan")

    async def _cancel_qr_wait(self) -> None:
        task, self._qr_task = self._qr_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._qr_url = ""

    async def _publish_qr(self, qr: Any) -> bool:
        """A scan racing renewal can return an authorization instead of another QR image."""
        from telethon.tl import functions, types

        response = getattr(qr, "_resp", None)
        if isinstance(response, types.auth.LoginTokenMigrateTo):
            # Same DC handshake Telethon performs inside QRLogin.wait after a scan.
            await self.client._switch_dc(response.dc_id)
            response = await self.client(functions.auth.ImportLoginTokenRequest(response.token))
        if isinstance(response, types.auth.LoginTokenSuccess):
            await self.client._on_login(response.authorization.user)
            await self._became_ready()
            return True
        self._qr_url = qr.url
        return False

    async def _wait_qr(self, qr: Any) -> None:
        from telethon import errors

        # Telethon uses the expiry returned by Telegram when no timeout is supplied.
        # Stop renewing an unattended sign-in after ten minutes.
        deadline = asyncio.get_running_loop().time() + 600
        try:
            while True:
                try:
                    await qr.wait()
                except (asyncio.TimeoutError, errors.AuthTokenExpiredError):
                    self._qr_url = ""
                    if asyncio.get_running_loop().time() >= deadline:
                        self._set("signed_out")
                        self._fail("login.qr_expired")
                        return
                    await qr.recreate()
                    if await self._publish_qr(qr):
                        return
                    continue
                await self._became_ready()
                return
        except errors.SessionPasswordNeededError:
            self._set("password_needed", "login.password_needed")
        except errors.FloodWaitError as e:
            self._set("signed_out")
            self._fail("login.flood", seconds=e.seconds)
        except Exception as e:
            self._set("signed_out")
            self._fail("login.qr_expired" if isinstance(e, errors.AuthTokenExpiredError) else "login.failed",
                       error=type(e).__name__)
        finally:
            self._qr_url = ""

    async def wait_qr(self) -> dict[str, Any]:
        if self._qr_task is not None:
            try:
                await self._qr_task
            except asyncio.CancelledError:
                pass
        return self.status()

    async def recreate_qr(self) -> dict[str, Any]:
        return await self.begin_qr_login()

    # --- logout ---
    async def cancel_login(self) -> dict[str, Any]:
        async with self._lock:
            await self._cancel_qr_wait()
            if self.state == "ready":
                return self.status()
            self._qr = None
            self._phone = ""
            self._phone_code_hash = ""
            return self._set("signed_out" if self.api() else "no_api")

    async def logout(self) -> dict[str, Any]:
        """End this session at Telegram and forget it here. When Telegram can't be reached (or fails), nothing is
        forgotten, so the session doesn't stay alive at Telegram with no way to end it from here; a session Telegram
        already ended counts as logged out."""
        from telethon.tl import functions

        self._stop_retrying()
        async with self._lock:
            if self._session() or self.client is not None:
                try:
                    client = await asyncio.wait_for(self._client(), FIRST_TRY)
                    if client is not None:
                        await client(functions.auth.LogOutRequest())
                except Exception as e:  # noqa: BLE001
                    if not session_gone(e):
                        self._log(f"log_out failed ({type(e).__name__}); the session is kept")
                        if self.state == "signed_out" and self._session():  # it was still reconnecting: go on
                            self._retry_task = asyncio.ensure_future(self._keep_trying())
                        return self._fail("login.logout_failed", error=type(e).__name__)
            await self._drop_client()
        self.secrets.delete(self.session_secret)
        old = self.key
        self.key = self.display = self.username = ""
        self._set("signed_out", "login.signed_out")
        self._log(f"signed out (user {old})" if old else "signed out")
        if self.on_signed_out:
            self.on_signed_out(self)
        return self.status()

    def forget_api(self) -> dict[str, Any]:
        self.secrets.delete(API_SECRET)
        return self._set("no_api")


def _default_permissions() -> Any:
    from .permissions import TelegramPermissions

    return TelegramPermissions()
