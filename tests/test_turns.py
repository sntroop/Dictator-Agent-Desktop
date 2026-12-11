"""Turn pipeline against a fake Hermes API server (SSE)."""
import asyncio
import json

import pytest
from aiohttp import web

from dictator.agent.link import HermesLink, parse_sse
from dictator.api.turns import Turns
from dictator.core.harness import Harness
from dictator.core.paths import Paths


def sse(event=None, data=None):
    out = ""
    if event:
        out += f"event: {event}\n"
    out += f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n"
    return out.encode()


class FakeHermes:
    def __init__(self):
        self.requests = []
        self.sessions = {}
        self.stopped = set()
        self.reply = "Salom!"
        self.on_request = None           # called with each request while its turn runs (a tool call arriving)

    async def chat(self, request):
        assert request.headers["Authorization"] == "Bearer k" * 1
        body = await request.json()
        sid = request.headers.get("X-Hermes-Session-Id")
        self.requests.append({"headers": dict(request.headers), "body": body})
        if self.on_request is not None:
            self.on_request(request)
        if sid == "gone":
            return web.Response(status=404)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream",
                                           "X-Hermes-Session-Id": sid or "s-new"})
        await resp.prepare(request)
        await resp.write(sse("hermes.tool.progress", {"toolCallId": "c1", "status": "running", "tool": "terminal",
                                                      "emoji": "💻", "label": "ls"}))
        await resp.write(sse("hermes.tool.progress", {"toolCallId": "c1", "status": "completed", "tool": "terminal"}))
        for part in [self.reply[:3], self.reply[3:]]:
            await resp.write(sse(data={"id": "chatcmpl-1", "choices": [{"delta": {"content": part}}]}))
            if "chatcmpl-1" in self.stopped:
                break
            await asyncio.sleep(0.05)
        await resp.write(sse(data="[DONE]"))
        return resp

    async def stop(self, request):
        self.stopped.add(request.match_info["rid"])
        return web.json_response({"ok": True})

    async def health(self, request):
        return web.json_response({"status": "ok"})


@pytest.fixture
async def setup(tmp_path, aiohttp_server, monkeypatch):
    monkeypatch.setenv("DICTATOR_INSECURE_SECRETS", "1")
    fake = FakeHermes()
    app = web.Application()
    app.router.add_post("/v1/chat/completions", fake.chat)
    app.router.add_post("/v1/runs/{rid}/stop", fake.stop)
    app.router.add_get("/health", fake.health)
    server = await aiohttp_server(app)
    h = Harness(Paths(tmp_path))
    link = HermesLink(lambda: (str(server.make_url("")), "k"))
    turns = Turns(h, link)
    h.turns = turns
    yield h, turns, fake
    await link.aclose()


async def collect(it):
    return [x async for x in it]


async def test_activity_uses_matching_session_and_call_and_preserves_failure(setup):
    _, turns, fake = setup
    def executed(request):
        detail = {"id": "c1", "tool": "terminal", "command": "git status", "output": "token=example",
                  "exit_code": 1, "duration_ms": 32}
        turns.observe_tool({**detail, "session": "different", "output": "wrong session"}, str)
        turns.observe_tool({**detail, "session": request.headers["X-Hermes-Session-Id"]}, str)
    fake.on_request = executed
    lines = await collect(turns.message("local-test", "test"))
    events = [line["progress"] for line in lines if "progress" in line]
    assert [e["status"] for e in events] == ["running", "failed"]
    step, = turns.history.messages("local-test")[0]["steps"]
    assert step["id"] == "c1" and step["label"] == "ls" and step["command"] == "git status"
    assert step["output"] == "token=•••" and step["exit_code"] == 1
    assert not turns._tool_details
    await collect(turns.message("local-temp", "test", temporary=True))
    assert not turns.history.messages("local-temp")


async def test_turn_streams_and_stores_session(setup):
    h, turns, fake = setup
    lines = await collect(turns.message("local-1", "salom"))
    assert lines[0]["turn"]
    assert {"started": True} in lines
    assert any(x.get("progress", {}).get("tool") == "terminal" for x in lines)
    assert "".join(x["delta"] for x in lines if "delta" in x) == "Salom!"
    assert lines[-1] == {"reply": "Salom!"}
    assert turns.sessions.get("telegram-chat-local-1") == fake.requests[0]["headers"]["X-Hermes-Session-Id"]
    assert [m["role"] for m in turns.history.messages("local-1")] == ["user", "assistant"]
    hdr = fake.requests[0]["headers"]
    assert hdr["X-Hermes-Session-Key"] == "telegram-chat-local-1"


async def test_desktop_project_recall_and_membership_isolation(setup):
    from dictator.contracts import ToolContext
    from dictator.tools.harness_service import HarnessService

    h, turns, fake = setup
    for name in ("Поездка", "Другая тема"):
        h.chat_projects.add(name)
    chat, other = "local-1", "local-2"
    for member in (other, chat):
        h.chat_projects.move(member, "Поездка")
    turns.history.append(other, "user", "**Список** вещей")
    turns.history.append(other, "assistant", "Билеты куплены на пятницу.")
    turns.history.append("local-unrelated", "user", "UNRELATED CHAT")
    h.chat_projects.move("local-unrelated", "Другая тема")
    tool = HarnessService(h)
    key = "telegram-chat-local-1"
    seen = []
    details = []
    searches = []
    async def inspect():
        context = ToolContext(chat=chat, session_key=key)
        seen.append(await tool.call("current_chat_project", {}, context))
        details.append(await tool.call("current_chat_project", {"chat_id": other}, context))
        searches.append(await tool.call("current_chat_project", {"query": "билеты"}, context))
        forbidden = await tool.call("current_chat_project", {}, ToolContext(chat=chat, session_key=key, source="watch"))
        assert not forbidden.ok

    pending = []
    fake.on_request = lambda _: pending.append(asyncio.create_task(inspect()))
    for name in ("Поездка", "Другая тема", None):
        h.chat_projects.move(chat, name)
        await collect(turns.message(chat, "Какой это проект?", desktop=True))
        await asyncio.gather(*pending)
        prompt = fake.requests[-1]["body"]["messages"][-1]["content"]
        assert json.dumps({"project": name, "chat_count": 2 if name else 0},
                          ensure_ascii=False) in prompt
        assert ("Билеты куплены на пятницу." in prompt) == (name == "Поездка")
        assert ("UNRELATED CHAT" in prompt) == (name == "Другая тема")
        assert details[-1].ok == (name == "Поездка")
        assert bool(searches[-1].result["matches"]) == (name == "Поездка")
        assert seen[-1].ok and seen[-1].result["project"] == name
    assert details[0].result["messages"][-1]["text"] == "Билеты куплены на пятницу."
    assert seen[0].result["titles"] == ["Какой это проект?", "Список вещей"]
    assert all("[Dictator sidebar" not in m["text"] for m in turns.history.messages(chat))
    fake.on_request = None
    await collect(turns.message(chat, "API turn"))
    assert "Dictator sidebar context" not in fake.requests[-1]["body"]["messages"][-1]["content"]
    assert not (await tool.call("current_chat_project", {}, ToolContext(chat=chat, session_key=key))).ok


def test_project_history_pages_preserve_a_long_reply_without_tool_or_attachment_data(tmp_path):
    from dictator.api.history import ChatHistory

    history = ChatHistory(tmp_path)
    body = "Длинное сообщение " * 1400
    history.append("example", "assistant", body, steps=[{"tool": "terminal", "output": "hidden"}])
    history.append("example", "user", "", attachments=[{"name": "file", "id": "never-include"}])
    before = None
    parts = []
    while True:
        page = history.project_page("example", before)
        parts.insert(0, "".join(m["text"] for m in page["messages"]))
        before = page["next_before"]
        if before is None:
            break
    assert "".join(parts) == body


async def test_specialist_chat_runs_with_its_role_and_own_history(setup):
    from dictator.automation import install

    h, turns, fake = setup
    hub = install(h)
    specialist = hub.agents.create("Editor", "Check punctuation in Russian.")
    for message in ("First draft", "Second draft"):
        lines = await collect(turns.message(specialist.chat_key, message))
        assert lines[-1] == {"reply": fake.reply}
        req = fake.requests[-1]
        assert req["headers"]["X-Hermes-Session-Key"] == specialist.chat_key
        assert specialist.instructions in str(req["body"]) and message in str(req["body"])
    assert [m["text"] for m in turns.history.messages(specialist.chat_key) if m["role"] == "user"] == [
        "First draft", "Second draft"]
    await collect(turns.message("local-1", "Main chat"))
    assert specialist.instructions not in str(fake.requests[-1]["body"])
    assert fake.requests[-1]["headers"]["X-Hermes-Session-Id"] != turns.sessions.get(specialist.chat_key)
    assert (await collect(turns.message("agent-9999-12345", "Hello")))[-1].get("error")


async def test_second_turn_reuses_session_and_seeds_only_first(setup):
    h, turns, fake = setup
    await collect(turns.message("c", "birinchi"))
    await collect(turns.message("c", "ikkinchi"))
    first, second = (r["body"]["messages"][0]["content"] for r in fake.requests)
    assert second == "ikkinchi"
    assert fake.requests[1]["headers"]["X-Hermes-Session-Id"] == fake.requests[0]["headers"]["X-Hermes-Session-Id"]


async def test_memory_card_and_context_injected(setup):
    h, turns, fake = setup

    class Mem:
        def card(self):
            return "Ismi Jasur."

        async def context(self, chat, text, *, deadline=1.5):
            return "- yoqtiradi: choy"

        recorded = []

        async def record_turn(self, chat, user_text, reply):
            self.recorded.append((chat, reply))

    mem = Mem()
    h.components["memory"] = mem
    await collect(turns.message("c", "nima ichay?"))
    prompt = fake.requests[0]["body"]["messages"][0]["content"]
    assert "Ismi Jasur." in prompt and "choy" in prompt and prompt.endswith("nima ichay?")
    assert mem.recorded == [("c", "Salom!")]


async def test_session_gone_is_retried_fresh(setup):
    h, turns, fake = setup
    turns.sessions.set("telegram-chat-c", "gone")
    lines = await collect(turns.message("c", "hi"))
    assert lines[-1] == {"reply": "Salom!"}
    assert turns.sessions.get("telegram-chat-c") != "gone"


async def test_commands_and_handlers(setup):
    h, turns, fake = setup

    async def handler(harness, text, chat):
        return {"handled": True, "reply": "eslab qoldim"} if text.startswith("/remember") else None

    h.command_handlers.append(handler)
    lines = await collect(turns.message("c", "/remember choy"))
    assert lines[-1] == {"reply": "eslab qoldim", "direct": True}
    assert not fake.requests
    assert (await turns.command("/unknown"))["handled"] is False


async def test_fast_path_answers_without_agent(setup):
    h, turns, fake = setup

    async def fast(harness, chat, text):
        return {"reply": "3 ta o'qilmagan", "direct": True} if "o'qilmagan" in text else None

    h.components["fast_path"] = fast
    lines = await collect(turns.message("c", "nechta o'qilmagan bor?"))
    assert lines[-1]["reply"] == "3 ta o'qilmagan" and not fake.requests


async def test_cancel_stops_run(setup):
    h, turns, fake = setup
    fake.reply = "a" * 3 + "b" * 3
    agen = turns.message("c", "uzun ish")
    lines = []
    async for line in agen:
        lines.append(line)
        if "delta" in line:
            assert await turns.cancel("c")
    assert lines[-1]["stopped"] is True


async def test_files_become_uploads(setup):
    h, turns, fake = setup
    from dictator.api.history import ChatHistory

    lines = await collect(turns.message("c", "qara", files=[{"name": "a.txt", "mime_type": "text/plain", "data": b"hello"}]))
    prompt = fake.requests[0]["body"]["messages"][0]["content"]
    uid = prompt.split("id ")[-1].strip()
    assert turns.uploads.get(uid).data == b"hello"
    entry = ChatHistory(turns.history.folder).messages("c")[0]
    assert entry["text"] == "qara"
    expected = [{"name": "a.txt", "mime_type": "text/plain", "size": 5, "id": uid}]
    assert entry["attachments"] == expected
    assert {"attachments": expected, "at": entry["at"]} in lines


def test_old_attachment_message_recovers_caption_and_upload_refs(tmp_path):
    from dictator.api.history import ChatHistory, attachment_note

    history = ChatHistory(tmp_path)
    file = {"id": "up_abcdef0123456789", "name": "a (2).png", "mime_type": "image/png", "size": 7}
    text = "Look at this" + attachment_note([file])
    history._store("old").replace([{"role": "user", "text": text}])
    assert history.messages("old") == [{"role": "user", "text": "Look at this", "attachments": [file]}]
    history.append("literal", "user", text)
    assert history.messages("literal")[0]["text"] == text


async def test_run_detached(setup):
    h, turns, fake = setup
    assert await turns.run_detached("background-task-1", "ish") == "Salom!"
    assert turns.history.messages("background-task-1") == []


async def test_a_detached_run_that_reports_to_a_chat_asks_memory_with_its_own_key(setup):
    h, turns, fake = setup
    asked = []

    class Mem:
        def card(self):
            return ""

        async def context(self, chat, text, *, deadline=1.5):
            asked.append(chat)
            return ""

    h.components["memory"] = Mem()
    await turns.run_detached("hook-7-1800000000", "Ali yozdi: ...", chat="c")
    assert asked == ["hook-7-1800000000"]             # memory knows a hook run by its key, not by the chat


def test_parse_sse_variants():
    assert parse_sse(["data: [DONE]"]).type == "done"
    assert parse_sse(["event: hermes.status", 'data: {"text": "retrying", "kind": "retry"}']).text == "retrying"
    assert parse_sse(['data: {"error": {"message": "boom"}}']).text == "boom"
    assert parse_sse(["event: other", "data: {}"]) is None
    assert parse_sse([": keepalive"]) is None


async def test_plugin_command_prompt_goes_to_agent(setup):
    h, turns, fake = setup

    async def plugin(harness, text, chat):
        return {"handled": False, "prompt": "Summarise my unread chats"} if text.startswith("/brief") else None

    h.command_handlers.append(plugin)
    lines = await collect(turns.message("c", "/brief"))
    assert lines[-1] == {"reply": "Salom!"}
    assert fake.requests[0]["body"]["messages"][0]["content"].endswith("Summarise my unread chats")


async def test_a_chat_runs_on_its_own_model(setup):
    h, turns, fake = setup
    h.config_store.set(provider="openrouter", model="anthropic/claude-sonnet-5.5")
    h.chat_settings.set_model("local-2", "openai/gpt-5.5", "openrouter")
    await collect(turns.message("local-2", "salom"))
    await collect(turns.message("local-1", "salom"))
    own, default = (r["body"] for r in fake.requests)
    assert own["model"] == "openai/gpt-5.5" and own["provider"] == "custom"
    assert default["model"] == "hermes-agent" and "provider" not in default
    # picked for another provider: the default model, never an id the provider doesn't know
    h.config_store.set(provider="anthropic")
    await collect(turns.message("local-2", "salom"))
    assert fake.requests[-1]["body"]["model"] == "hermes-agent"


async def test_model_command_picks_shows_and_resets(setup):
    h, turns, fake = setup
    h.config_store.set(provider="openrouter", model="anthropic/claude-sonnet-5.5")

    class Proxy:
        async def model_catalog(self, provider, base_url="", key=None, refresh=False):
            return {"source": "live", "models": [{"id": "openai/gpt-5.5"}, {"id": "openai/gpt-5.5-mini"},
                                                 {"id": "google/gemini-3-pro"}]}

    h.components["proxy"] = Proxy()
    assert "standart" in (await turns.command("/model", "local-1"))["reply"]
    reply = (await turns.command("/model gemini", "local-1"))["reply"]
    assert "google/gemini-3-pro" in reply
    assert h.chat_settings.model_for("local-1", "openrouter") == "google/gemini-3-pro"
    assert "Bir nechta" in (await turns.command("/model gpt", "local-1"))["reply"]
    assert "topilmadi" in (await turns.command("/model llama", "local-1"))["reply"]
    assert h.chat_settings.model_for("local-1", "openrouter") == "google/gemini-3-pro"
    await turns.command("/model default", "local-1")
    assert h.chat_settings.model_for("local-1", "openrouter") == ""
    assert h.chat_settings.model_for("local-2", "openrouter") == ""


async def test_plan_turn_tool_calls_get_a_plan_context(setup):
    """A /plan turn's tool calls carry ToolContext.plan (built by the proxy from the session), so the Telegram gate
    refuses changes during it; the next turn is back to normal."""
    from types import SimpleNamespace

    from dictator.api.turns import PLAN_WRAPPER
    from dictator.contracts import ToolContext
    from dictator.proxy.guard import InjectionGuard
    from dictator.proxy.tools import ProxySessions, ToolRouter
    from dictator.telegram.permissions import CallInfo, TelegramPermissions, decide

    h, turns, fake = setup
    guard = InjectionGuard()
    sessions = ProxySessions(guard)
    h.components["proxy"] = SimpleNamespace(sessions=sessions)
    router = ToolRouter(h, guard, sessions)
    seen = []
    fake.on_request = lambda request: seen.append(
        router.context({"X-Harness-Session": request.headers.get("X-Hermes-Session-Id")}, "telegram"))

    lines = await collect(turns.message("c", "/plan book a table for Friday"))
    assert lines[-1] == {"reply": "Salom!"}
    assert PLAN_WRAPPER.strip() in fake.requests[-1]["body"]["messages"][0]["content"]
    ctx = seen[-1]
    assert ctx.session_key == "telegram-chat-c" and ctx.plan is True
    refused = decide(TelegramPermissions(), CallInfo(action="send_message", chat="c", plan=ctx.plan))
    assert refused.verdict == "deny" and "planning turn" in refused.reason

    await collect(turns.message("c", "go ahead"))
    assert seen[-1].session_key == "telegram-chat-c" and seen[-1].plan is False
    assert ToolContext(session_key="telegram-chat-c").plan is False
    assert ToolContext(session_key="x", plan=True).plan is True


async def test_one_run_sessions_stay_off_disk_and_writes_leave_the_loop(setup, monkeypatch):
    import threading

    from dictator.core import jsonstore

    h, turns, fake = setup
    writes = []
    real = jsonstore.atomic_write_json

    def counting(path, value, **kw):
        writes.append((path.name, threading.current_thread()))
        return real(path, value, **kw)
    monkeypatch.setattr(jsonstore, "atomic_write_json", counting)
    one_run = ["hook-3-1700000000", "mission-2-1700000001", "automation-4-7", "memory-review-1700000002",
               "custom-agent-2-1700000000-hook-5-1700000003"]
    for key in one_run:
        await turns.run_detached(key, "ish")
        assert turns.sessions.get(key)                     # still known while Dictator runs
    assert not [w for w in writes if w[0] == "sessions.json"]
    for key in ("automation-4", "telegram-chat-c", "custom-agent-2-1700000000", "background-task-9-1700000004"):
        await turns.run_detached(key, "ish")               # these sessions continue later: kept on disk
    on_disk = json.loads(turns.sessions.store.path.read_text("utf-8"))["sessions"]
    assert set(on_disk) == {"automation-4", "telegram-chat-c", "custom-agent-2-1700000000",
                            "background-task-9-1700000004"}
    session_writes = [w for w in writes if w[0] == "sessions.json"]
    assert session_writes and all(t is not threading.current_thread() for _, t in session_writes)  # off the loop
    before = len(session_writes)
    await collect(turns.message("c", "yana"))              # same session id again: nothing to write
    assert len([w for w in writes if w[0] == "sessions.json"]) == before


def test_old_session_files_are_pruned_on_the_next_write(tmp_path):
    from dictator.agent.sessions import MAX_TASK_SESSIONS, AgentSessions

    path = tmp_path / "sessions.json"
    old = {f"hook-1-{1700000000 + i}": f"s{i}" for i in range(300)}
    old.update({f"background-task-{i}-{1700000000 + i}": f"t{i}" for i in range(1, 151)})
    old["telegram-chat-c"] = "chat"
    path.write_text(json.dumps({"generation": "g", "sessions": old}), "utf-8")
    sessions = AgentSessions(path)
    assert sessions.get("hook-1-1700000000") is None      # a one-run key is never continued
    sessions.set("telegram-chat-d", "new")
    kept = json.loads(path.read_text("utf-8"))["sessions"]
    tasks = sorted(int(k.split("-")[2]) for k in kept if k.startswith("background-task-"))
    assert not [k for k in kept if k.startswith("hook-")]
    assert len(tasks) == MAX_TASK_SESSIONS and tasks[0] == 151 - MAX_TASK_SESSIONS   # the newest are kept
    assert kept["telegram-chat-c"] == "chat" and kept["telegram-chat-d"] == "new"
    assert sessions.drop("telegram-chat-c") == "chat" and sessions.get("telegram-chat-c") is None
