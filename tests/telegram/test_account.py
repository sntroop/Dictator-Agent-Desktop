"""TelegramAccount login state machine with a fake Telethon client (no network)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from telethon import errors
from tg_fakes import ME, make_harness

from dictator.telegram.account import API_SECRET, SESSION_SECRET, TelegramAccount, mask_phone

API_HASH = "0123456789abcdef0123456789abcdef"
SESSION = "1BVtsOK8Bu0-fake-session-string"


async def test_two_qr_accounts_receive_independently_and_restore(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from tg_fakes import ALI, user

    from dictator.telegram import install

    h = make_harness(tmp_path, monkeypatch)
    ids = iter((1001, 1002))
    created = []

    class MultiClient(LoginClient):
        async def get_me(self):
            return self.me

        async def __call__(self, request):
            if type(request).__name__ == "GetUsersRequest":
                return [self.me]
            return await super().__call__(request)

        async def qr_login(self, ignored_ids=None):
            self.ignored_ids = ignored_ids
            return await super().qr_login()

    def factory(session, api_id, api_hash):
        assert (api_id, api_hash) == (111, API_HASH)
        uid = int(session.split("/")[1]) if session else next(ids)
        client = MultiClient(session, authorized=bool(session))
        client.me = user(uid, f"User {uid}")
        client.session = SimpleNamespace(save=lambda: f"test/{uid}")
        client.add_event_handler, client.remove_event_handler = Mock(), Mock()
        created.append(client)
        return client

    executor = install(h, client_factory=factory)
    group = h.components["telegram_accounts"]
    group.primary.set_api(111, API_HASH)
    for uid in ("1001", "1002"):
        account = group.new_login()
        assert (await account.begin_qr_login())["state"] == "qr_waiting"
        account.client.qr_ready.set()
        assert (await account.wait_qr())["user"]["id"] == uid
    assert created[1].ignored_ids == [1001]
    assert set(executor.accounts) == {"1001", "1002"}
    assert executor.default_account == "1001"
    hooks = h.components["hooks"] = Mock()
    event = SimpleNamespace(chat_id=ALI.id, id=7, sender_id=ALI.id, get_chat=AsyncMock(return_value=ALI),
                            raw_text="hello", message=SimpleNamespace(mentioned=False), is_private=True)
    for client in created:
        callback, _builder = client.add_event_handler.call_args.args
        await callback(event)
    assert [c.kwargs["account"] for c in hooks.emit.call_args_list] == ["1001", "1002"]
    assert all(a.received == 1 for a in group.members)
    event.chat_id = 777000
    await group.primary.incoming(event)
    assert hooks.emit.call_count == 2
    await group.stop()

    restored_h = make_harness(tmp_path, monkeypatch)
    restored = install(restored_h, client_factory=factory)
    group = restored_h.components["telegram_accounts"]
    await group.start()
    assert set(restored.accounts) == {"1001", "1002"}
    assert all(a.connected for a in group.members)
    assert group.primary._session() == "test/1001"
    await group.saved["1002"].logout()
    assert list(restored.accounts) == ["1001"]
    assert group.primary.connected and group.primary._session() == "test/1001"
    assert not restored_h.secrets.get("telethon-session:1002")
    await group.stop()


class LoginClient:
    def __init__(self, session: str, *, authorized: bool = False, password: bool = False):
        self.session = SimpleNamespace(save=lambda: SESSION)
        self.started_with = session
        self.authorized = authorized
        self.needs_password = password
        self.connected = False
        self.codes: list[str] = []
        self.logged_out = False
        self.qr_ready = asyncio.Event()
        self.fail: list[BaseException] = []        # raised by the next requests, in order
        self.fail_connect: list[BaseException] = []
        self.hang_connect = False

    def is_connected(self):
        return self.connected

    async def connect(self):
        if self.hang_connect:
            await asyncio.Event().wait()
        if self.fail_connect:
            raise self.fail_connect.pop(0)
        self.connected = True

    async def __call__(self, request):
        name = type(request).__name__
        if self.fail:
            raise self.fail.pop(0)
        if name == "GetUsersRequest":
            if not self.authorized:
                raise errors.AuthKeyUnregisteredError(request=None)
            return [ME]
        if name == "LogOutRequest":
            if not self.authorized:
                raise errors.AuthKeyUnregisteredError(request=None)
            self.logged_out, self.authorized = True, False
            return True
        raise AssertionError(f"unexpected request {name}")

    async def disconnect(self):
        self.connected = False

    async def is_user_authorized(self):  # what Telethon does: any RPC error at all reads as "not signed in"
        from telethon.tl import functions, types

        try:
            await self(functions.users.GetUsersRequest([types.InputUserSelf()]))
            return True
        except errors.RPCError:
            return False

    async def send_code_request(self, phone):
        if phone.endswith("000"):
            raise errors.PhoneNumberInvalidError(request=None)
        self.codes.append(phone)
        return SimpleNamespace(phone_code_hash="hash1")

    async def sign_in(self, phone=None, code=None, phone_code_hash=None, password=None):
        if password is not None:
            if password != "secret":
                raise errors.PasswordHashInvalidError(request=None)
            self.authorized = True
            return ME
        assert phone_code_hash == "hash1"
        if code != "12345":
            raise errors.PhoneCodeInvalidError(request=None)
        if self.needs_password:
            raise errors.SessionPasswordNeededError(request=None)
        self.authorized = True
        return ME

    async def get_me(self):
        return ME

    async def log_out(self):
        self.logged_out = True
        return True

    async def qr_login(self):
        client = self

        class QR:
            url = "tg://login?token=abc"

            async def wait(self, timeout=None):
                await client.qr_ready.wait()
                if client.needs_password:
                    raise errors.SessionPasswordNeededError(request=None)
                client.authorized = True
                return ME

            async def recreate(self):
                QR.url = "tg://login?token=def"

        return QR()


@pytest.fixture
def env(tmp_path, monkeypatch):
    harness = make_harness(tmp_path, monkeypatch)
    made: list[LoginClient] = []
    options: dict = {}

    def factory(session, api_id, api_hash):
        assert api_id == 12345 and api_hash == API_HASH
        made.append(LoginClient(session, **options))
        return made[-1]

    ready: list = []
    account = TelegramAccount(harness, client_factory=factory, on_ready=ready.append)
    return harness, account, made, options, ready


def secrets_text(harness) -> str:
    return " ".join(harness.secrets.get(n) or "" for n in harness.secrets.names())


async def test_needs_api_first(env):
    harness, account, made, options, ready = env
    assert account.status()["state"] == "no_api"
    s = await account.begin_login("+998901234567")
    assert s["error"] == "login.no_api" and made == []
    assert account.set_api("abc", "short")["error"] == "login.bad_api"
    s = account.set_api("12345", API_HASH)
    assert s["state"] == "signed_out" and s["api_configured"] is True
    assert json.loads(harness.secrets.get(API_SECRET)) == {"api_id": 12345, "api_hash": API_HASH}


async def test_phone_code_flow_saves_session_only_in_secret(env, monkeypatch):
    from dictator.core import language

    monkeypatch.setattr(language.locale, "getlocale", lambda: ("ru_RU", "UTF-8"))
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    s = await account.begin_login("+998 90 000")
    assert s["error"] == "login.phone_invalid"
    s = await account.begin_login("+998 90 123-45-67")
    assert s["state"] == "code_sent" and s["phone"] == "+998•••••••67"
    assert "Код" in s["message"]  # follow the system language when no preference is set
    s = await account.submit_code("11111")
    assert s["state"] == "code_sent" and s["error"] == "login.code_invalid"
    s = await account.submit_code("12-345")
    assert s["state"] == "ready" and s["user"]["id"] == str(ME.id) and ready == [account]
    assert harness.secrets.get(SESSION_SECRET) == SESSION
    assert SESSION not in json.dumps(account.status())
    # never on disk in plain text or in the journal
    for path in harness.paths.home.rglob("*"):
        if path.is_file():
            assert SESSION.encode() not in path.read_bytes(), path


async def test_two_step_password(env):
    harness, account, made, options, ready = env
    options["password"] = True
    account.set_api(12345, API_HASH)
    await account.begin_login("+998901234567")
    s = await account.submit_code("12345")
    assert s["state"] == "password_needed"
    s = await account.submit_password("wrong")
    assert s["state"] == "password_needed" and s["error"] == "login.password_invalid"
    s = await account.submit_password("secret")
    assert s["state"] == "ready"


async def test_wrong_step_is_refused(env):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    assert (await account.submit_code("12345"))["error"] == "login.wrong_state"
    assert (await account.submit_password("x"))["error"] == "login.wrong_state"


async def test_qr_login(env):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    s = await account.begin_qr_login()
    assert s["state"] == "qr_waiting" and s["qr_url"] == "tg://login?token=abc"
    await account.recreate_qr()
    assert account.status()["qr_url"] == "tg://login?token=def"
    made[0].qr_ready.set()
    s = await account.wait_qr()
    assert s["state"] == "ready"


@pytest.mark.parametrize("expire", [asyncio.TimeoutError, lambda: errors.AuthTokenExpiredError(request=None)])
async def test_expired_qr_rotates_and_new_code_signs_in(env, monkeypatch, expire):
    from unittest.mock import AsyncMock

    _, account, _, _, _ = env
    account.set_api(12345, API_HASH)
    refreshed = asyncio.Event()

    class ExpiringQR:
        url = "tg://login?token=first"

        async def wait(self):
            if not refreshed.is_set():
                raise expire()
            await account.client.qr_ready.wait()
            return ME

        async def recreate(self):
            self.url = "tg://login?token=second"
            refreshed.set()

    monkeypatch.setattr(LoginClient, "qr_login", AsyncMock(return_value=ExpiringQR()))
    assert (await account.begin_qr_login())["qr_url"].endswith("first")
    await asyncio.wait_for(refreshed.wait(), 1)
    assert account.status()["qr_url"].endswith("second") and not account.error
    account.client.qr_ready.set()
    assert (await asyncio.wait_for(account.wait_qr(), 1))["state"] == "ready"


async def test_scan_accepted_while_replacing_qr(env, monkeypatch):
    from unittest.mock import AsyncMock

    from telethon.tl import types

    _, account, _, _, _ = env
    account.set_api(12345, API_HASH)
    qr = SimpleNamespace(url="tg://login?token=first", wait=AsyncMock(side_effect=asyncio.TimeoutError))

    async def renew():
        qr._resp = types.auth.LoginTokenSuccess(authorization=SimpleNamespace(user=ME))

    qr.recreate = renew
    monkeypatch.setattr(LoginClient, "qr_login", AsyncMock(return_value=qr))
    monkeypatch.setattr(LoginClient, "_on_login", AsyncMock(), raising=False)
    await account.begin_qr_login()
    assert (await asyncio.wait_for(account.wait_qr(), 1))["state"] == "ready"
    account.client._on_login.assert_awaited_once_with(ME)


async def test_cancel_qr_during_renewal(env, monkeypatch):
    from unittest.mock import AsyncMock

    _, account, _, _, _ = env
    account.set_api(12345, API_HASH)
    renewing = asyncio.Event()

    async def renew():
        renewing.set()
        await asyncio.Event().wait()

    qr = SimpleNamespace(url="tg://login?token=first", wait=AsyncMock(side_effect=asyncio.TimeoutError),
                         recreate=renew)
    monkeypatch.setattr(LoginClient, "qr_login", AsyncMock(return_value=qr))
    await account.begin_qr_login()
    await asyncio.wait_for(renewing.wait(), 1)
    assert not account.status()["qr_url"]
    assert (await account.cancel_login())["state"] == "signed_out"
    assert "qr_url" not in account.status()
    assert account._qr_task is None


async def test_qr_login_with_password(env):
    harness, account, made, options, ready = env
    options["password"] = True
    account.set_api(12345, API_HASH)
    await account.begin_qr_login()
    made[0].qr_ready.set()
    s = await account.wait_qr()
    assert s["state"] == "password_needed"
    assert (await account.submit_password("secret"))["state"] == "ready"


async def test_logout_forgets_session(env):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    await account.begin_login("+998901234567")
    await account.submit_code("12345")
    s = await account.logout()
    assert s["state"] == "signed_out" and made[0].logged_out
    assert harness.secrets.get(SESSION_SECRET) is None
    assert account.client is None


async def test_start_with_stored_session(env):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    assert (await account.start())["state"] == "signed_out" and made == []
    harness.secrets.set(SESSION_SECRET, SESSION)
    options["authorized"] = True
    s = await account.start()
    assert s["state"] == "ready" and made[0].started_with == SESSION and account.connected


async def test_start_with_revoked_session(env):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    harness.secrets.set(SESSION_SECRET, SESSION)
    s = await account.start()
    assert s["state"] == "signed_out" and harness.secrets.get(SESSION_SECRET) is None


def test_mask_phone():
    assert mask_phone("+998901234567") == "+998•••••••67"
    assert mask_phone("") == ""


@pytest.fixture
def quick_retries(monkeypatch):
    from dictator.telegram import account as account_module

    monkeypatch.setattr(account_module, "RETRY_DELAYS", (0.01, 0.01, 0.01))
    monkeypatch.setattr(account_module, "FIRST_TRY", 0.2)
    monkeypatch.setattr(account_module, "RETRY_TRY", 0.2)


async def wait_for_state(account, state, timeout=3.0):
    async def poll():
        while account.state != state:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), timeout)


@pytest.mark.parametrize(
    "problem",
    [
        errors.FloodWaitError(request=None, capture=30),       # Telethon's is_user_authorized() said False on these
        errors.RpcCallFailError(request=None),                   # Telegram's 500
        ConnectionError("network is down"),
    ],
)
async def test_a_server_or_network_problem_keeps_the_session_and_retries(env, quick_retries, problem):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    harness.secrets.set(SESSION_SECRET, SESSION)
    options["authorized"] = True
    original = account.client_factory

    def factory(session, api_id, api_hash):
        client = original(session, api_id, api_hash)
        if len(made) == 1:                      # the first client fails, the retry's client works
            client.fail = [problem]
        return client

    account.client_factory = factory
    s = await account.start()
    assert s["state"] == "signed_out" and s["error"] == type(problem).__name__
    assert harness.secrets.get(SESSION_SECRET) == SESSION              # not deleted
    assert SESSION not in json.dumps(s)
    await wait_for_state(account, "ready")                             # the background retry connected
    assert ready == [account] and harness.secrets.get(SESSION_SECRET) == SESSION
    await account.stop()


async def test_a_hanging_connect_doesnt_hold_up_startup(env, quick_retries):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    harness.secrets.set(SESSION_SECRET, SESSION)
    options["authorized"] = True
    original = account.client_factory

    def factory(session, api_id, api_hash):
        client = original(session, api_id, api_hash)
        client.hang_connect = len(made) == 1
        return client

    account.client_factory = factory
    s = await asyncio.wait_for(account.start(), 2)                     # bounded by FIRST_TRY
    assert s["state"] == "signed_out" and harness.secrets.get(SESSION_SECRET) == SESSION
    await wait_for_state(account, "ready")
    await account.stop()


async def test_only_telegrams_own_answer_ends_the_session(env, quick_retries):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    for gone in (errors.SessionRevokedError(request=None), errors.UserDeactivatedError(request=None),
                 errors.AuthKeyDuplicatedError(request=None)):
        harness.secrets.set(SESSION_SECRET, SESSION)
        options["authorized"] = True
        original = account.client_factory

        def factory(session, api_id, api_hash, gone=gone, original=original):
            client = original(session, api_id, api_hash)
            client.fail = [gone]
            return client

        account.client_factory = factory
        s = await account.start()
        assert s["state"] == "signed_out" and harness.secrets.get(SESSION_SECRET) is None, gone
        assert account._retry_task is None
        account.client_factory = original


async def test_stop_ends_the_retries(env, quick_retries, monkeypatch):
    from dictator.telegram import account as account_module

    monkeypatch.setattr(account_module, "RETRY_DELAYS", (30.0,))
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    harness.secrets.set(SESSION_SECRET, SESSION)
    options["authorized"] = True
    original = account.client_factory

    def factory(session, api_id, api_hash):
        client = original(session, api_id, api_hash)
        client.fail_connect = [OSError("unreachable")]
        return client

    account.client_factory = factory
    await account.start()
    task = account._retry_task
    assert task is not None and not task.done()
    await account.stop()
    await asyncio.sleep(0)
    assert task.cancelled() and harness.secrets.get(SESSION_SECRET) == SESSION


async def test_logout_keeps_the_session_when_telegram_cant_be_reached(env):
    harness, account, made, options, ready = env
    account.set_api(12345, API_HASH)
    await account.begin_login("+998901234567")
    await account.submit_code("12345")
    made[0].fail = [errors.RpcCallFailError(request=None)]
    s = await account.logout()
    assert s["state"] == "ready" and s["error"] == "login.logout_failed" and not made[0].logged_out
    assert harness.secrets.get(SESSION_SECRET) == SESSION and account.client is made[0]
    s = await account.logout()                                          # tried again, it works
    assert s["state"] == "signed_out" and made[0].logged_out and harness.secrets.get(SESSION_SECRET) is None


async def test_logout_of_a_session_telegram_already_ended(env):
    harness, account, made, options, ready = env
    signed_out: list = []
    account.on_signed_out = signed_out.append
    account.set_api(12345, API_HASH)
    await account.begin_login("+998901234567")
    await account.submit_code("12345")
    made[0].fail = [errors.AuthKeyUnregisteredError(request=None)]
    s = await account.logout()
    assert s["state"] == "signed_out" and harness.secrets.get(SESSION_SECRET) is None and signed_out == [account]
