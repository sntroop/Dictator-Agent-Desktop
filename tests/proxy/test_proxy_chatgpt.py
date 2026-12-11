from __future__ import annotations

import json
import time
from urllib.parse import parse_qs, urlsplit

import aiohttp
from aiohttp import web

from dictator.proxy.chatgpt import (
    REGISTRATION_CLIENT,
    ChatGPTAccount,
    ChatGPTForwarder,
    Credentials,
    new_user_turn,
    pkce_pair,
)


def test_authorization_url_and_pkce(harness):
    account = ChatGPTAccount(harness.secrets)
    auth = account.authorization("http://127.0.0.1:1455/auth/callback")
    q = {k: v[0] for k, v in parse_qs(urlsplit(auth.url).query).items()}
    assert q["client_id"] == REGISTRATION_CLIENT and q["agent_name_hint"] == "Telegram Dictator"
    assert q["code_challenge_method"] == "S256" and "chatgpt.tokens.use.direct" in q["scope"]
    assert "+" not in auth.url.split("?", 1)[1]
    verifier, challenge = pkce_pair()
    assert len(verifier) == 64 and len(challenge) == 43


async def test_complete_sign_in_and_refresh(harness, upstream):
    tokens = {"access_token": "at1", "refresh_token": "rt1", "expires_in": 3600, "id_token": "jwt",
              "scope": "openid chatgpt.tokens.use.direct"}

    async def handler(request, body):
        form = parse_qs(body.decode())
        if form["grant_type"] == ["refresh_token"]:
            return web.json_response({"access_token": "at2", "expires_in": 3600})
        return web.json_response(tokens)

    upstream.handler = handler
    import dictator.proxy.chatgpt as module
    module_token = module.TOKEN_URL
    module.TOKEN_URL = upstream.url + "/token"
    try:
        account = ChatGPTAccount(harness.secrets)

        async def verify(token, client, nonce):
            return {"email": "me@example.com", "sub": "u1", "nonce": nonce}

        account.verify_id_token = verify
        auth = account.authorization("http://127.0.0.1:1455/auth/callback")
        creds = await account.complete(auth, {"state": auth.state, "code": "c", "client_id": "client-9"})
        assert creds.clientId == "client-9" and creds.accessToken == "at1" and account.signed_in
        assert json.loads(harness.secrets.get("chatgpt-oauth"))["refreshToken"] == "rt1"
        assert await account.access_token() == "at1"
        creds.expiresAt = time.time() + 10
        account.save(creds)
        assert await account.access_token() == "at2"
    finally:
        module.TOKEN_URL = module_token


async def test_forwarder_bridges_chat_to_responses(harness, upstream):
    events = [{"type": "response.created", "response": {"id": "r1"}},
              {"type": "response.output_text.delta", "delta": "Salom"},
              {"type": "response.completed", "response": {"usage": {"input_tokens": 1, "output_tokens": 1}}}]

    async def handler(request, body):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "x-codex-turn-state": "ts1"})
        await response.prepare(request)
        for e in events:
            await response.write(b"data: " + json.dumps(e).encode() + b"\n\n")
        await response.write_eof()
        return response

    upstream.handler = handler
    account = ChatGPTAccount(harness.secrets)
    account.save(Credentials(clientId="c", accessToken="tok", refreshToken="r", expiresAt=time.time() + 3600))
    async with aiohttp.ClientSession() as session:
        forwarder = ChatGPTForwarder(account, lambda: session, lambda m: None, base=upstream.url)
        chunks: list[bytes] = []
        started = []

        async def start(status, headers):
            started.append(status)

        async def write(data):
            chunks.append(data)

        chat = {"model": "gpt-6", "stream": True, "prompt_cache_key": "conv1",
                "messages": [{"role": "user", "content": "hi"}]}
        assert await forwarder.complete(chat, {"service_tier": "flex"}, start, write) is None
        text = b"".join(chunks).decode()
        assert started == [200] and "Salom" in text and text.endswith("data: [DONE]\n\n")
        sent = upstream.requests[-1]
        assert sent["path"] == "/responses" and sent["headers"]["Authorization"] == "Bearer tok"
        assert sent["headers"]["session_id"] == "conv1"
        assert json.loads(sent["body"])["service_tier"] == "flex"
        assert forwarder.turn_states.get("conv1") == "ts1"
        chat["stream"] = False
        status, body = await forwarder.complete(chat, {}, start, write)
        assert status == 200 and json.loads(body)["choices"][0]["message"]["content"] == "Salom"


def test_new_user_turn():
    assert new_user_turn({"messages": [{"role": "user"}]})
    assert not new_user_turn({"messages": [{"role": "assistant"}, {"role": "tool"}]})


async def test_websocket_uses_one_create_and_no_replay_on_disconnect(harness, upstream):
    from unittest.mock import AsyncMock

    account = ChatGPTAccount(harness.secrets)
    account.save(Credentials(clientId="app", accessToken="test", refreshToken="test-refresh", expiresAt=time.time() + 3600))
    received = []

    async def handler(request, _):
        socket = web.WebSocketResponse()
        socket.headers["x-codex-turn-state"] = "turn-over-socket"
        await socket.prepare(request)
        received.append(await socket.receive_json())
        await socket.send_json({"type": "response.output_text.delta", "delta": "hello"})
        if len(received) == 1:
            await socket.send_json({"type": "response.completed", "response": {"status": "completed"}})
        await socket.close()
        return socket

    upstream.handler = handler
    async with aiohttp.ClientSession() as session:
        forward = ChatGPTForwarder(account, lambda: session, lambda _: None, base=upstream.url)
        chat = {"model": "test", "prompt_cache_key": "conv-socket", "messages": [{"role": "user", "content": "hello"}]}
        status, reply = await forward.complete(chat, {"websocket": True}, AsyncMock(), AsyncMock())
        assert status == 200 and json.loads(reply)["choices"][0]["message"]["content"] == "hello"
        assert forward.turn_states.get("conv-socket") == "turn-over-socket"
        assert received[0]["type"] == "response.create" and "stream" not in received[0]
        status, reply = await forward.complete(chat, {"websocket": True}, AsyncMock(), AsyncMock())
        assert status == 502 and len(received) == 2
        assert all(row["method"] == "GET" for row in upstream.requests)


async def test_websocket_negotiation_falls_back_before_sending_and_cools_down(harness, upstream):
    from unittest.mock import AsyncMock

    async def handler(request, _):
        if request.method == "GET":
            return web.Response(status=405)
        return web.Response(content_type="text/event-stream", text=(
            'data: {"type":"response.output_text.delta","delta":"via SSE"}\n\n'
            'data: {"type":"response.completed","response":{"status":"completed"}}\n\n'))

    upstream.handler = handler
    account = ChatGPTAccount(harness.secrets)
    account.save(Credentials(clientId="app", accessToken="test", refreshToken="test-refresh", expiresAt=time.time() + 3600))
    async with aiohttp.ClientSession() as session:
        forward = ChatGPTForwarder(account, lambda: session, lambda _: None, base=upstream.url)
        for _ in range(2):
            status, reply = await forward.complete({"model": "test", "messages": [{"role": "user", "content": "hi"}]},
                                                   {"websocket": True}, AsyncMock(), AsyncMock())
            assert status == 200 and json.loads(reply)["choices"][0]["message"]["content"] == "via SSE"
        assert [row["method"] for row in upstream.requests] == ["GET", "POST", "POST"]
