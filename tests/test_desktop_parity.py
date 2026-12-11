import asyncio
import base64
import datetime as dt
import json
import zipfile
from types import SimpleNamespace

import httpx
import pytest

from dictator.api.chat_drafts import ChatDrafts
from dictator.api.turns import Turns
from dictator.automation import AutomationHub
from dictator.automation.dashboard import LayoutStore
from dictator.contracts import ToolContext
from dictator.core.diagnostics import export_diagnostics
from dictator.core.harness import Harness
from dictator.core.paths import Paths
from dictator.telegram.executor import P
from dictator.telegram.message_filters import message_filter
from dictator.tools.google_calendar import CalendarService
from dictator.tools.harness_service import HarnessService


def test_tinyasr_install_validates_before_replacing_and_retries(tmp_path, monkeypatch):
    import hashlib

    from dictator.dictation import tinyasr
    from dictator.dictation.engine_plan import EnginePlan

    good = b"pinned wasm"
    monkeypatch.setattr(tinyasr, "ASSETS", {"web/engine": hashlib.sha256(good).hexdigest()})
    decoder = tinyasr.TinyASR(tmp_path)
    answers = iter((b"wrong payload", good))
    client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=next(answers)))
    monkeypatch.setattr(tinyasr.httpx, "Client", lambda **kwargs: client(transport=transport, **kwargs))
    with pytest.raises(ValueError, match="Checksum"):
        decoder.install()
    assert not decoder.ready
    decoder.install()
    decoder.install()
    assert decoder.ready and (decoder.folder / "engine").read_bytes() == good
    assert EnginePlan.choose("tinyasr", whisper_ready=True, tinyasr_ready=False).primary is None
    assert EnginePlan.choose("tinyasr", whisper_ready=False, tinyasr_ready=True).primary == "tinyasr"


async def test_windows_share_passes_only_diagnostic_zip(tmp_path, monkeypatch):
    from pathlib import Path
    from unittest.mock import Mock

    interop = pytest.importorskip("winrt.windows.applicationmodel.datatransfer.interop")
    from winrt.windows.applicationmodel.datatransfer import DataPackage

    from dictator.app.diagnostic_share import DiagnosticShare, prepare

    h = Harness(Paths(tmp_path).ensure())
    file = await prepare(h)
    assert Path(file.path).name == "dictator-diagnostics.zip"
    package = DataPackage()
    manager = Mock()
    def register(handler):
        handler(None, SimpleNamespace(request=SimpleNamespace(data=package)))
        return 12
    manager.add_data_requested.side_effect = register
    monkeypatch.setattr(interop, "get_for_window", lambda hwnd: manager)
    show_sheet = Mock()
    monkeypatch.setattr(interop, "show_share_ui_for_window", show_sheet)
    owner = Mock()
    owner.window.return_value.winId.return_value = 17
    sharing = DiagnosticShare(owner)
    sharing.show(file, "Diagnostics")
    show_sheet.assert_called_once_with(17)
    items = await package.get_view().get_storage_items_async()
    assert len(items) == 1 and items[0].path == file.path
    sharing.clear()
    manager.remove_data_requested.assert_called_once_with(12)


def test_card_versions_do_not_mutate_posted_copies(tmp_path):
    from dictator.core.card_library import CardLibrary
    from dictator.core.chat_cards import apply_card, make_card

    path = tmp_path / "forms.json"
    library = CardLibrary(path)
    form = {"title": "Score", "fields": [{"key": "score", "label": "Score", "value": 3}],
            "buttons": [{"label": "Double", "changes": [{"op": "add", "key": "score", "value": "score"}]}]}
    entry = library.save("scores", 0, form)
    card = make_card({"kind": "interactive", "form": entry["form"], "title": form["title"]})
    assert apply_card(card, 0)["values"] == {"score": 6}
    library.save("scores", 1, {**form, "title": "Updated"})
    reopened = CardLibrary(path)
    with pytest.raises(ValueError):
        reopened.save("scores", 1, form)
    reopened.save("scores", 2, reopened.get("scores", 1)["form"])
    assert reopened.get("scores")["version"] == 3
    reopened.remove("scores", 3)
    assert reopened.list() == [] and card["values"] == {"score": 3}


async def test_agent_folder_and_read_only_are_enforced_on_member_sessions(tmp_path):
    from unittest.mock import AsyncMock

    from dictator.contracts import TelegramActionError
    from dictator.telegram import agent_access
    from dictator.telegram.catalog import CATALOG

    h = Harness(Paths(tmp_path))
    hub = h.components["automation"] = AutomationHub(h)
    a = hub.agents.create("Notes", "Summarize")
    ctx = ToolContext(chat="group-1", session_key=a.member_key("group-1"))
    executor = SimpleNamespace(peer_id_of=AsyncMock(return_value=91), folder_peers=AsyncMock(return_value={91}))
    agent_access.save(h, a, "read", "17", 4)
    params = {"chat": "sample"}
    await agent_access.restrict(h, executor, ctx, "17", CATALOG.get("read_messages"), params)
    assert params["chat"] == "91"
    for action, args, account in (("send_message", {"chat": "91"}, "17"), ("list_contacts", {}, "17"),
                                 ("read_messages", {"chat": "91"}, "18"), ("list_chats", {"folder": 2}, "17")):
        with pytest.raises(TelegramActionError):
            await agent_access.restrict(h, executor, ctx, account, CATALOG.get(action), args)
    executor.folder_peers.return_value = {92}
    with pytest.raises(TelegramActionError):
        await agent_access.restrict(h, executor, ctx, "17", CATALOG.get("read_messages"), params)


def test_navigation_cleanup_and_eval_comparison(tmp_path):
    from dictator.cli.evals import check, save_comparison
    from dictator.core.navigation_history import NavigationHistory

    nav = NavigationHistory(tmp_path / "history.json")
    nav.add("chat", "local-1")
    nav.enable(True)
    nav.add("chat", "temp-private")
    nav.add("screen", "settings")
    nav.add("chat", "local-1")
    assert [v["key"] for v in nav.recent()] == ["settings", "local-1"]
    nav.forget("local-1")
    assert len(nav.recent()) == 1
    nav.enable(False)
    assert not nav.recent()
    api = SimpleNamespace(stream=lambda path, body: iter([{"reply": "153"}]))
    result = check(api, "arithmetic")
    assert result["passed"]
    assert save_comparison(tmp_path / "evals.sqlite", "quick", [result]) == {}
    assert save_comparison(tmp_path / "evals.sqlite", "quick", [{**result, "passed": False}]) == {"arithmetic": "failed"}


async def test_speko_uses_its_own_key_and_keeps_call_route_after_switch(tmp_path):
    from unittest.mock import AsyncMock

    from dictator.tools.phone import PhoneService

    h = Harness(Paths(tmp_path))
    h.secrets.set("speko-api-key", "test-key")
    h.approvals.approved = AsyncMock(return_value=True)
    calls = []
    def endpoint(request):
        calls.append(request)
        assert request.headers["authorization"] == "Bearer test-key"
        if request.url.path.endswith("/sessions/phone"):
            assert request.headers["Idempotency-Key"] and json.loads(request.content)["intent"]["language"] == "ru-RU"
            return httpx.Response(200, json={"sessionId": "sample"})
        return httpx.Response(200, json={"status": "ended", "duration_seconds": 60, "report": {"summary": "Done"},
                                         "transcript": {"entries": [{"source": "agent", "text": "hello"}]}})
    phone = PhoneService(h, httpx.MockTransport(endpoint))
    phone.settings.update(lambda data: {**data, "provider": "speko"})
    started = await phone.call("call", {"to": "+12025550122", "goal": "Test", "wait": False, "language": "ru_ru"}, ToolContext())
    assert started.ok and started.result["call_id"] == "speko:sample"
    phone.settings.update(lambda data: {**data, "provider": "bland"})
    result = await phone.call("transcript", {"call_id": "speko:sample"}, ToolContext())
    assert result.ok and result.result["transcript"] == "agent: hello" and result.result["minutes"] == 1
    assert (await phone.call("hang_up", {"call_id": "speko:sample"}, ToolContext())).ok
    assert calls[-1].url.path.endswith("/calls/sample/end")


async def test_call_notes_recovers_sources_and_drops_audio_after_success(tmp_path):
    from unittest.mock import AsyncMock

    from dictator.dictation.call_notes import CallNotes

    path = tmp_path / "notes.sqlite"
    store = CallNotes(path)
    key = store.new("local-a", "ru")
    store.append(key, "system", 10, b"second")
    store.append(key, "mic", 0, b"first")
    store = CallNotes(path)
    model = SimpleNamespace(transcribe=AsyncMock(side_effect=[RuntimeError("offline"), SimpleNamespace(text="one"),
                                                              SimpleNamespace(text="two")]))
    with pytest.raises(RuntimeError):
        await store.decode_one(key, model)
    assert store.pending(key) == 2
    assert await store.decode_one(key, model) and await store.decode_one(key, model)
    assert not await store.decode_one(key, model)
    assert model.transcribe.call_args_list[1].args == (b"first", ["ru"])
    assert store.transcript(key) == [(0, "mic", "one"), (10, "system", "two")]
    store.forget("local-b", key)
    assert store.transcript(key)
    store.forget("local-a")
    assert not store.transcript(key)


def test_received_attachment_rejects_invalid_data_and_stays_local(tmp_path):
    from dictator.api.uploads import FileUploadStore, decode_attachment

    data = decode_attachment({"name": r"C:\cache\test.png", "data": base64.b64encode(b"image").decode()})
    uploads = FileUploadStore(tmp_path)
    file = uploads.add(data["name"], data["mime_type"], data["data"])
    reopened = FileUploadStore(tmp_path).get(file.id)
    assert (reopened.name, reopened.mime, reopened.data) == ("test.png", "image/png", b"image")
    with pytest.raises(ValueError):
        decode_attachment({"name": "broken.jpg", "data": "bad?"})


def test_outbox_restart_edit_and_draft_isolation(tmp_path):
    path = tmp_path / "drafts.sqlite"
    drafts = ChatDrafts(path)
    data = {"name": "test.txt", "mime_type": "text/plain", "data": b"original", "size": 8}
    drafts.save("local-1", "one", [data])
    item = drafts.enqueue("local-1", "one", [data], "queued")
    assert drafts.load("local-1") == ("", [])
    drafts.save("local-1", "next", [])
    reopened = ChatDrafts(path)
    assert reopened.pending("local-1") == [(item, "one", "queued")]
    assert reopened.outgoing("local-2", item) is None
    reopened.edit_outgoing("local-1", item, "new caption")
    reopened.mark_sending("local-1", item)
    assert reopened.outgoing("local-1", item) == ("new caption", [data])
    reopened.forget_outgoing("local-1", item)
    assert reopened.load("local-1") == ("next", []) and not reopened.pending("local-1")
    with reopened._connection() as db:
        assert not db.execute("SELECT 1 FROM outgoing_files").fetchone()


def test_diagnostics_and_optimistic_layout_rollback(tmp_path):
    store = LayoutStore(tmp_path / "layout.json", "<p>Default</p>")
    store.save(0, "<h1>New</h1>")
    store.save(1, store.source(0))
    restored = LayoutStore(store.path, store.default_html)
    assert restored.versions() == [0, 1] and restored.get()[:2] == (2, "<p>Default</p>")
    with pytest.raises(ValueError):
        restored.save(1, "<p>Old editor</p>")
    h = Harness(Paths(tmp_path / "profile"))
    h.log("chat", "private test message")
    dest = tmp_path / "report.zip"
    export_diagnostics(h, dest)
    with zipfile.ZipFile(dest) as archive:
        assert json.loads(archive.read("recent-event-counts.json"))["chat"] == 1
        assert all(b"private test message" not in archive.read(n) for n in archive.namelist())


async def test_group_normal_entry_point_posts_member_replies_and_cancels(tmp_path):
    h = Harness(Paths(tmp_path))
    hub = h.components["automation"] = AutomationHub(h)
    a = hub.agents.create("Reader", "Read")
    b = hub.agents.create("Editor", "Edit")
    group = hub.groups.create("Review", [a.id, b.id])
    turns = Turns(h, None)

    async def detached(key, prompt, **kwargs):
        return "reviewed"
    hub.runner.detached = detached
    lines = [line async for line in turns.message(group.chat_key, "hi", desktop=True)]
    assert [line["reply"] for line in lines if "reply" in line] == ["Reader\n\nreviewed", "Editor\n\nreviewed"]
    assert len(turns.history.messages(group.chat_key)) == 3
    active = asyncio.Event()

    async def stalled(*args, **kwargs):
        active.set()
        await asyncio.Future()
    hub.runner.detached = stalled

    async def consume():
        return [line async for line in turns.message(group.chat_key, "wait", desktop=True)]
    task = asyncio.create_task(consume())
    await asyncio.wait_for(active.wait(), 2)
    assert await turns.cancel(group.chat_key)
    assert {"stopped": True} in await task


async def test_filter_checks_date_and_forward_before_returning():
    async def resolve(*args, **kwargs):
        return SimpleNamespace(id=11)
    x = SimpleNamespace(chat=resolve)
    p = P("read_messages", {"since": "2026-08-01", "until": "2026-08-03", "from": "others",
                            "types": ["text"], "forwarded": "only"})
    match = await message_filter(x, p)
    message = SimpleNamespace(id=4, date=dt.datetime(2026, 8, 1, tzinfo=dt.UTC), out=False, fwd_from=object())
    assert match(message)
    message.fwd_from = None
    assert not match(message)
    message.fwd_from = object()
    message.date = dt.datetime(2026, 8, 3, tzinfo=dt.UTC)
    assert not match(message)


async def test_calendar_intersection_writes_and_decline(tmp_path):
    h = Harness(Paths(tmp_path))
    calls = []

    async def http(request):
        calls.append(request)
        if request.url.path.endswith("/freeBusy"):
            return httpx.Response(200, json={"calendars": {"a": {"busy": [
                {"start": "2026-08-01T11:00Z", "end": "2026-08-01T12:00Z"}]}, "b": {"busy": [
                {"start": "2026-08-01T11:30Z", "end": "2026-08-01T13:00Z"}]}}})
        return httpx.Response(200, json={"id": "event"})
    from unittest.mock import AsyncMock

    auth = SimpleNamespace(configured=lambda: True, signed_in=lambda: True, access_token=AsyncMock(return_value="test"))
    svc = CalendarService(h, auth, httpx.MockTransport(http))
    times = {"start": "2026-08-01T10:00Z", "end": "2026-08-01T14:00Z"}
    res = await svc.call("calendar_find_free_time", {**times, "calendars": ["a", "b"]}, ToolContext())
    assert res.ok and len(res.result["free"]) == 2
    assert res.result["free"][1]["start"] == "2026-08-01T13:00:00+00:00"
    h.approvals.approved = AsyncMock(return_value=False)
    denied = await svc.call("calendar_delete_event", {"id": "event"}, ToolContext())
    assert not denied.ok and len(calls) == 1
    h.approvals.approved = AsyncMock(return_value=True)
    sent = await svc.call("calendar_create_event", {**times, "title": "Review"}, ToolContext())
    assert sent.ok and calls[-1].method == "POST" and json.loads(calls[-1].content)["summary"] == "Review"


async def test_card_bound_to_desktop_turn_and_click_survives_restart(tmp_path):
    h = Harness(Paths(tmp_path))
    h.turns = turns = Turns(h, None)
    turns.desktop_project_turns["session"] = ("local-1", None)
    svc = HarnessService(h)

    async def receive(msg):
        turns.history.append(msg.chat, "assistant", msg.text, card=msg.card)
        return True
    h.deliver = receive
    ctx = ToolContext(chat="local-1", session_key="session")
    args = {"kind": "poll", "title": "Pick one", "items": ["A", "B"]}
    posted = await svc.call("send_chat_card", args, ctx)
    assert posted.ok
    uid = posted.result["id"]
    updated = turns.history.choose_card("local-1", uid, 0, 1)
    assert updated["selected"] == [1]
    assert turns.history.choose_card("local-1", uid, 0, 0) == updated
    assert (await svc.call("read_chat_cards", {}, ctx)).result["cards"][0] == updated
    assert not (await svc.call("read_chat_cards", {}, ToolContext(chat="local-2", session_key="session"))).ok


async def test_host_blender_result_bound_to_approved_scene_and_chat(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from dictator.contracts import ConfirmResult
    from dictator.winctl import render

    monkeypatch.setattr(render, "executable", lambda: "blender.exe")
    image = b"example PNG"
    engine = AsyncMock(return_value=image)
    monkeypatch.setattr(render, "render", engine)
    jobs = render.RenderJobs(AsyncMock(return_value=ConfirmResult("approved")))
    ctx = ToolContext(chat="local-project")
    args = {"name": "camera.blend", "data": base64.b64encode(b"BLENDER-test").decode(), "frame": 9}
    output = await jobs.call("render_on_mac", args, ctx)
    assert output["state"] == "finished" and base64.b64decode(output["data"]) == image
    engine.assert_awaited_once_with("blender.exe", b"BLENDER-test", 9)
    with pytest.raises(ValueError, match="this chat"):
        await jobs.call("mac_render_status", {"job": output["job"]}, ToolContext(chat="local-other"))
    assert await jobs.call("mac_render_status", {"job": output["job"]}, ctx) == output
    jobs.confirm = AsyncMock(return_value=ConfirmResult("denied"))
    with pytest.raises(ValueError, match="declined"):
        await jobs.call("render_on_mac", args, ctx)
    assert engine.await_count == 1
    await jobs.close()


async def test_owner_mini_app_files_menu_and_polling(tmp_path):
    from unittest.mock import AsyncMock, Mock

    from dictator.core.jsonstore import JsonStore
    from dictator.telegram.bot.api import WebhookInfo

    h = Harness(Paths(tmp_path))
    svc = HarnessService(h)
    ctx = ToolContext(chat="local-test")
    bot = h.components["bot"] = SimpleNamespace(api=AsyncMock(), owner=SimpleNamespace(chat_id=8, user_id=8),
               enabled=True, generation=2, bot={"username": "test_bot"}, token=lambda: "fake-pairing",
               now=lambda: 105, last_polled=105, poll_timeout=2, retry_now=Mock(),
               settings=JsonStore(tmp_path / "bot.json"))
    bot.api.call.return_value = {"type": "default"}
    hooks = WebhookInfo("app123.tgcloud.ai", 0)
    empty = WebhookInfo(None, 0)
    h.approvals.approved = AsyncMock(return_value=True)
    schema = {"tables": {"stock": {"columns": {"quantity": {"type": "integer", "min": 0, "required": True}}}}}
    files = (await svc.call("mini_app_files", {"spec_json": json.dumps(schema)}, ctx)).result["files"]
    assert "OWNER_ID = 8;" in files["tgcloud/lib/owner.js"] and "t_stock" in files["tgcloud/schema.js"]
    assert "tgcloud/lib/guard.js" in files and "web/loader.js" in files
    broken = await svc.call("mini_app_files", {"spec_json": '{"tables":{},"tables":{}}'}, ctx)
    assert not broken.ok
    menu = await svc.call("set_bot_menu_app", {"url": "https://example.org/app", "text": "Stock"}, ctx)
    assert menu.ok and bot.api.call.call_args.args[1]["chat_id"] == 8
    assert not (await svc.call("set_bot_menu_app", {"url": "https://other.tgcloud.ai/"}, ctx)).ok
    bot.api.get_webhook_info.return_value = empty
    assert (await svc.call("confirm_serverless_ready", {}, ctx)).ok
    bot.api.get_webhook_info.side_effect = [hooks, hooks, empty]
    recovery = await svc.call("restore_bot_polling", {}, ctx)
    assert recovery.ok and recovery.result["verified"] and not recovery.result["asked"]
    bot.api.delete_webhook.assert_awaited_once_with(drop_pending=False)
    bot.api.get_webhook_info.side_effect = None
    bot.api.get_webhook_info.return_value = WebhookInfo("other.example", 0)
    h.approvals.approved = AsyncMock(return_value=False)
    assert not (await svc.call("restore_bot_polling", {}, ctx)).ok
    assert bot.api.delete_webhook.await_count == 1


async def test_learned_read_requires_success_and_keeps_no_original_words(tmp_path):
    from unittest.mock import AsyncMock

    from dictator.telegram.phrasebook import Phrasebook

    raw = "Show the newest chat messages in Cedar"
    llm = SimpleNamespace(complete=AsyncMock(return_value=json.dumps(
        {"action": "messages", "chat": "Cedar", "count": None, "lang": "en"})))
    path = tmp_path / "phrases.json"
    book = Phrasebook(path)
    found, entry = await book.route(raw, llm)
    assert found.chat == "Cedar" and not path.exists()
    book.remember(entry)
    assert "Cedar" not in path.read_text() and raw not in path.read_text()
    assert (await Phrasebook(path).route(raw, llm))[0] == found and llm.complete.await_count == 1
    llm.complete.return_value = '{"action":"messages","chat":"Invented","lang":"en"}'
    assert (await book.route("Recent messages in Oak", llm))[0] is None
    assert (await book.route("Don't send messages", llm))[0] is None


def test_board_blocks_overwriting_and_preserves_a_win():
    from dictator.core.chat_cards import apply_card, make_card

    board = make_card({"kind": "board", "title": "Play"})
    for cell in (2, 3, 4, 5, 6):
        board = apply_card(board, cell)
    assert board["result"] == "X" and board["revision"] == 5
    with pytest.raises(ValueError):
        apply_card(board, 7)
    assert apply_card(board, -1)["cells"] == [""] * 9


async def test_clean_container_package_change_commits_only_after_build(tmp_path):
    from unittest.mock import AsyncMock

    from dictator.agent import toolbox
    from dictator.agent.docker_runtime import DockerRuntime

    h = Harness(Paths(tmp_path))
    rt = DockerRuntime(h)
    rt.docker = SimpleNamespace(image_exists=AsyncMock(return_value=True), run=AsyncMock())
    spec = {"apt": ["ffmpeg"], "pip": ["Pillow==11.3.0"]}
    out = await rt.add_packages(spec)
    assert rt.base_image == out["image"] and b"Pillow==11.3.0" in rt.docker.run.call_args.kwargs["input"]
    assert out["packages"] == spec
    previous = rt.base_image
    rt.docker.run.side_effect = RuntimeError("build failed")
    with pytest.raises(RuntimeError):
        await rt.add_packages({"apt": ["jq"]})
    assert rt.base_image == previous and DockerRuntime(h).base_image == previous
    with pytest.raises(ValueError):
        toolbox.merge(spec, {"pip": ["--index-url=example"]})


async def test_project_delegation_session_ownership_stop_and_continue(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock

    from dictator.contracts import ConfirmResult
    from dictator.winctl import code_jobs

    monkeypatch.setattr(code_jobs, "project", lambda files, folder: tmp_path / folder)
    monkeypatch.setattr(code_jobs, "find_cli", lambda: "claude.exe")
    async def run(exe, directory, prompt, resume, job):
        if prompt == "wait":
            await asyncio.Future()
        job.state, job.result = "finished", "done"
    monkeypatch.setattr(code_jobs, "run_cli", run)
    jobs = code_jobs.CodeJobs(AsyncMock(return_value=ConfirmResult("approved")), None, tmp_path / "sessions.json")
    owner = ToolContext(chat="local-1")
    spec = {"folder": "project", "task": "wait"}
    first = await jobs.call("claude_code", spec, owner)
    assert first["state"] == "running"
    with pytest.raises(ValueError, match="Unknown"):
        await jobs.call("claude_code_status", {"job": first["job"]}, ToolContext(chat="local-other"))
    stopped = await jobs.call("claude_code_stop", {"job": first["job"]}, owner)
    assert stopped["state"] == "stopped"
    with pytest.raises(ValueError, match="different"):
        await jobs.call("claude_code", {**spec, "folder": "other", "session": first["session"]}, owner)
    resumed = await jobs.call("claude_code", {**spec, "task": "review", "session": first["session"]}, owner)
    assert resumed["session"] == first["session"] and resumed["state"] == "finished"
    await jobs.close()
