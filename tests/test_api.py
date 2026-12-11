import json

import pytest

from dictator.api.server import ClientAPI
from dictator.core.harness import Harness
from dictator.core.paths import Paths


class FakeTurns:
    def __init__(self):
        self.cancelled = []
        self.messages = []

    async def message(self, chat, text, **kw):
        self.messages.append((chat, kw))
        yield {"turn": "t1"}
        yield {"delta": "sa"}
        yield {"delta": "lom"}
        yield {"reply": "salom"}

    async def cancel(self, chat, agent=None):
        self.cancelled.append(chat)
        return True

    async def reset(self, chat, agent=None):
        pass

    async def command(self, text, chat=None):
        return {"handled": text == "/status", "reply": "ok"}


@pytest.fixture
async def client(tmp_path, aiohttp_client, monkeypatch):
    monkeypatch.setenv("DICTATOR_INSECURE_SECRETS", "1")
    h = Harness(Paths(tmp_path))
    h.turns = FakeTurns()
    api = ClientAPI(h)

    async def setup_ping(body):
        return {"ok": True, "got": body}

    h.components["setup_actions"] = {"ping": setup_ping}
    c = await aiohttp_client(api.app)
    return c, api


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def test_telegram_usage_requires_full_scope_and_current_consent(client):
    from types import SimpleNamespace
    from dictator.memory.usage import TelegramUsage

    c, api = client
    usage = TelegramUsage(api.h.paths.state)
    api.h.components["memory"] = SimpleNamespace(usage=usage)
    usage.set_enabled(True)
    data = {"kind": "chat", "type": "group", "name": "Trips", "consent": usage.marker.read_text()}
    path = "/v1/telegram/usage"
    for headers in ({}, auth(api.setup_token)):
        assert (await c.post(path, json=data, headers=headers)).status == 403
    assert (await c.post(path, json={**data, "text": "message"}, headers=auth(api.full_token))).status == 400
    assert (await c.post(path, json={**data, "consent": "old"}, headers=auth(api.full_token))).status == 204
    assert not usage.digests(include_today=True)
    assert (await c.post(path, json=data, headers=auth(api.full_token))).status == 204
    assert "Trips" in usage.digests(include_today=True)[0][1]


async def test_workspace_bound_to_full_scope_and_native_chat(client):
    c, api = client
    seen = []
    async def workspace(action, lease, chat, draft):
        seen.append((action, chat, draft))
        return {"window": "42"} if action == "open" else {"draft": "written in full view"}
    api.h.components["telegram_workspace"] = workspace
    path = "/v1/telegram/workspace"
    body = {"action": "open", "lease": "0" * 32, "chat": "local-td-2a", "draft": "unfinished"}
    for token in ("", api.setup_token):
        assert (await c.post(path, json=body, headers=auth(token))).status == 403
    for change in ({"chat": "local-1"}, {"action": []}, {"lease": "bad"}):
        assert (await c.post(path, json={**body, **change}, headers=auth(api.full_token))).status == 400
    result = await c.post(path, json=body, headers=auth(api.full_token))
    assert await result.json() == {"window": "42"}
    assert seen == [("open", "local-td-2a", "unfinished")]


async def test_status_is_public_but_reduced(client):
    c, api = client
    r = await c.get("/v1/status")
    assert r.status == 200 and set(await r.json()) == {"phase", "ready"}
    full = await (await c.get("/v1/status", headers=auth(api.full_token))).json()
    assert "model" in full and full["mode"] == "native"


async def test_scopes(client):
    c, api = client
    assert (await c.post("/v1/command", json={"text": "/status"})).status == 403
    assert (await c.post("/v1/command", json={"text": "/status"}, headers=auth(api.setup_token))).status == 403
    r = await c.post("/v1/setup/ping", json={"a": 1}, headers=auth(api.setup_token))
    assert (await r.json()) == {"ok": True, "got": {"a": 1}}
    r = await c.post("/v1/command", json={"text": "/status"}, headers=auth(api.full_token))
    assert (await r.json())["handled"] is True


async def test_browser_origin_refused(client):
    c, api = client
    r = await c.get("/v1/status", headers={**auth(api.full_token), "Origin": "https://evil.example"})
    assert r.status == 403


async def test_message_stream_ndjson(client):
    c, api = client
    r = await c.post("/v1/message", json={"chat": "local-1", "text": "hi", "stream": True},
                     headers=auth(api.full_token))
    assert r.headers["Content-Type"].startswith("application/x-ndjson")
    lines = [json.loads(x) for x in (await r.text()).splitlines()]
    assert lines[-1] == {"reply": "salom"} and [x.get("delta") for x in lines[1:3]] == ["sa", "lom"]


async def test_message_plain_and_bad_chat(client):
    c, api = client
    r = await c.post("/v1/message", json={"chat": "c", "text": "hi"}, headers=auth(api.full_token))
    assert (await r.json())["reply"] == "salom"
    r = await c.post("/v1/message", json={"chat": "", "text": "hi"}, headers=auth(api.full_token))
    assert r.status == 400


@pytest.mark.parametrize(("chat", "desktop"), [
    ("local-td-1a2b", True), ("local-td-deadbeef01", True),
    ("local-1", False), ("local-td-bogus", False), ("local-td-" + "a" * 17, False),
])
async def test_native_telegram_chat_context(client, chat, desktop):
    c, api = client
    response = await c.post("/v1/message", json={"chat": chat, "text": "hi", "desktop": True},
                            headers=auth(api.full_token))
    assert response.status == 200
    assert api.h.turns.messages[-1][1]["desktop"] is desktop


async def test_native_routes_require_full_token_and_account_id(client):
    c, api = client
    for token, expected in [(api.setup_token, 403), (api.full_token, 200)]:
        headers = auth(token)
        assert (await c.get("/v1/telegram/history?chat=local-td-1a", headers=headers)).status == expected
        assert (await c.post("/v1/telegram/message", json={"chat": "local-td-1a", "text": "hi"},
                             headers=headers)).status == expected
    assert (await c.get("/v1/telegram/history?chat=local-1", headers=auth(api.full_token))).status == 400
    assert (await c.post("/v1/telegram/message", json={"chat": "local-1", "text": "hi"},
                         headers=auth(api.full_token))).status == 400


async def test_tokens_persist_across_instances(tmp_path, monkeypatch):
    monkeypatch.setenv("DICTATOR_INSECURE_SECRETS", "1")
    h = Harness(Paths(tmp_path))
    a, b = ClientAPI(h), ClientAPI(h)
    assert a.full_token == b.full_token and a.setup_token == b.setup_token != a.full_token


async def test_desktop_shortcuts_require_full_scope_and_deliver_editable_draft(client):
    from unittest.mock import AsyncMock

    c, api = client
    desk = api.h.components["desktop_intent"] = AsyncMock(return_value={"opened": True})
    url = "/v1/desktop/draft"
    body = {"chat": "local-example", "text": "Review this"}
    assert (await c.post(url, json=body, headers=auth(api.setup_token))).status == 403
    assert (await c.post(url, json={**body, "chat": "../example"}, headers=auth(api.full_token))).status == 400
    assert (await c.post(url, json=body, headers=auth(api.full_token))).status == 200
    desk.assert_awaited_once_with("draft", "local-example", "Review this")
