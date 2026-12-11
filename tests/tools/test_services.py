import asyncio
import base64

import pytest

from dictator.contracts import Transcript
from dictator.tools import handle_command
from dictator.tools.kit import serial_wait, signature, tool
from dictator.tools.media import script_of
from dictator.tools.secrets_service import shell_quote


def test_catalog_shape(stack):
    expected = {"memory": 220, "tasks": 330, "secrets": 240, "web": 200, "plugins": 700, "harness": 330,
                "media": 300, "gmail": 400, "googlecalendar": 400, "phone": 1980, "widgets": 60}
    assert {k: v.timeout for k, v in stack.items()} == expected
    assert stack["web"].parallel is True and stack["gmail"].parallel == ["search", "read"]
    assert "ask_agent" in stack["tasks"].parallel
    for service in stack.values():
        for t in service.tools():
            assert t["inputSchema"]["type"] == "object" and t["description"]
    assert serial_wait(330) == 140 and serial_wait(60) == 10
    assert signature({"b": {}, "a": {}}, ["b"]) == "(b*, a)"
    assert tool("x", "Does x.", {"q": {}}, ["q"])["description"] == "(q*) Does x."
    assert "loop_next" in [t["name"] for t in stack["tasks"].tools()]
    assert "plugin_installed" not in [t["name"] for t in stack["plugins"].tools()]


async def test_unknown_action_and_unavailable(stack, make_ctx):
    result = await stack["memory"].call("nope", {}, make_ctx())
    assert not result.ok and "unknown" in result.error
    gmail = await stack["gmail"].call("search", {"query": "x"}, make_ctx())
    assert not gmail.ok and "Gmail isn't connected" in gmail.error
    phone = await stack["phone"].call("call", {"to": "+998901234567", "goal": "x"}, make_ctx())
    assert not phone.ok and "Bland" in phone.error


async def test_memory_service(stack, make_ctx):
    memory = stack["memory"]
    saved = await memory.call("remember", {"text": "Anna is their sister in Berlin", "kind": "person"},
                              make_ctx(source="chat"))
    assert saved.ok and saved.result["memory"]["kind"] == "person"
    await memory.call("remember", {"text": "Prefers tea", "_source": "chat Work"}, make_ctx())
    listed = await memory.call("list_memory", {}, make_ctx())
    assert listed.result["count"] == 2 and listed.result["memories"][1]["source"] == "chat Work"
    found = await memory.call("recall", {"query": "where does Anna live", "limit": 99}, make_ctx())
    assert found.result["memories"][0]["text"].startswith("Anna") and found.result["search"] == "words only"
    assert "learned" not in found.result
    bad = await memory.call("remember", {"text": "card 1234 5678 9012 3456"}, make_ctx())
    assert not bad.ok and "never store secrets" in bad.error
    upd = await memory.call("update_memory", {"id": 1, "text": "Anna is their sister, lives in Munich"}, make_ctx())
    assert upd.ok and "Munich" in upd.result["memory"]["text"]
    assert (await memory.call("forget", {"id": 1}, make_ctx())).ok
    assert not (await memory.call("forget", {"id": 1}, make_ctx())).ok
    reflect = await memory.call("reflect_memory", {"question": "x"}, make_ctx())
    assert not reflect.ok and "deep memory is off" in reflect.error


async def test_tasks_service(stack, harness, make_ctx):
    tasks = stack["tasks"]
    timer = await tasks.call("set_timer", {"seconds": 600, "message": "tea"}, make_ctx())
    assert timer.ok
    listed = await tasks.call("list_timers", {}, make_ctx())
    assert [t["message"] for t in listed.result["timers"]] == ["tea"]
    other = await tasks.call("list_timers", {}, make_ctx("other"))
    assert other.result["timers"] == []
    assert (await tasks.call("cancel_timer", {"id": timer.result["timer"]["id"]}, make_ctx())).ok
    bad = await tasks.call("schedule_task", {"title": "x", "prompt": "y", "at": "tomorrow 9am"}, make_ctx())
    assert not bad.ok and "ISO 8601" in bad.error
    job = await tasks.call("schedule_task", {"title": "Digest", "prompt": "Summarise", "in_minutes": 60,
                                             "every_minutes": 1440}, make_ctx())
    assert job.ok and job.result["automation"]["chat_key"] == "local-1"
    created = await tasks.call("create_agent", {"name": "Translator", "instructions": "Translate."}, make_ctx())
    assert created.ok
    harness.turns.reply = lambda key, text: "Salom"
    asked = await tasks.call("ask_agent", {"agent": "translator", "message": "hello"}, make_ctx())
    assert asked.result["answer"] == "Salom"
    assert "The user's main assistant asks you" in harness.turns.detached[-1]["text"]
    outside = await tasks.call("loop_next", {"delay_seconds": 120}, make_ctx())
    assert not outside.ok and "/loop" in outside.error
    hook = await tasks.call("create_hook", {"event": "before_send", "instructions": "Fix grammar"}, make_ctx())
    assert hook.ok
    wrong = await tasks.call("create_hook", {"event": "explode"}, make_ctx())
    assert not wrong.ok
    mission = await tasks.call("mission_create", {"title": "Quotes", "goal": "3 quotes"}, make_ctx())
    contact = await tasks.call("mission_contact", {"id": mission.result["mission"]["id"], "name": "Sol",
                                                   "contacted": True, "follow_up_minutes": 120}, make_ctx())
    assert contact.ok and contact.result["contact"]["status"] == "contacted"
    started = await tasks.call("start_background_task", {"title": "Research", "prompt": "Find things"}, make_ctx())
    assert started.ok
    await harness.components["automation"].tasks.wait_idle()
    listed = await tasks.call("list_background_tasks", {}, make_ctx())
    assert listed.result["tasks"][0]["status"] == "finished"


async def test_detached_sessions_report_to_their_chat(stack, harness, make_ctx):
    hub = harness.components["automation"]
    item = hub.automations.schedule("x", "y", in_minutes=5, report_to="local-7")
    timer = await stack["tasks"].call("set_timer", {"seconds": 60, "message": "hi"},
                                      make_ctx(None, session_key=f"automation-{item.id}-3"))
    assert timer.ok and hub.timers.pending("local-7")


async def test_secrets_flow(stack, harness, make_ctx):
    secrets = stack["secrets"]
    requests = harness.components["secret_requests"]
    shown = []
    requests.listeners.append(shown.append)
    bad = await secrets.call("request_secret", {"name": "bad name", "reason": "x"}, make_ctx())
    assert not bad.ok

    async def user_types_it():
        await asyncio.sleep(0.05)
        requests.provide("GITHUB_TOKEN", "ghp_it's-secret")
    asyncio.ensure_future(user_types_it())
    result = await secrets.call("request_secret", {"name": "github_token", "reason": "For repos"}, make_ctx())
    assert result.ok and result.result["available"] is True and shown[0].name == "GITHUB_TOKEN"
    assert result.env == "export GITHUB_TOKEN='ghp_it'\"'\"'s-secret'\n"
    assert "ghp_it" not in str(result.result)
    listed = await secrets.call("list_secrets", {}, make_ctx())
    assert listed.result["names"] == ["GITHUB_TOKEN"] and listed.env

    async def user_declines():
        await asyncio.sleep(0.05)
        requests.decline("SLACK_TOKEN")
    asyncio.ensure_future(user_declines())
    declined = await secrets.call("request_secret", {"name": "SLACK_TOKEN", "reason": "x"}, make_ctx())
    assert declined.result["available"] is False and "declined" in declined.result["message"]
    removed = await secrets.call("remove_secret", {"name": "GITHUB_TOKEN"}, make_ctx())
    assert removed.ok and removed.env == ""
    assert shell_quote("a'b") == "'a'\"'\"'b'"


async def test_secret_request_without_app_posts_to_chat(stack, harness, make_ctx, monkeypatch):
    import dictator.tools.secrets_service as mod
    monkeypatch.setattr(mod, "WAIT", 0.05)
    result = await stack["secrets"].call("request_secret", {"name": "API_KEY", "reason": "for weather"}, make_ctx())
    assert result.ok and result.result["available"] is False
    assert "API_KEY" in harness.delivered[-1].text and harness.delivered[-1].chat == "local-1"


async def test_harness_service(stack, harness, make_ctx):
    svc = stack["harness"]
    assert (await svc.call("expand_history", {"ref": "0123456789abcdef0123"}, make_ctx())).result == \
        "dictator-history:0123456789abcdef0123"
    assert not (await svc.call("expand_history", {"ref": "nope"}, make_ctx())).ok
    assert not (await svc.call("set_daily_limit", {"limit": 50}, make_ctx())).ok    # gone: no daily limit
    status = (await svc.call("status", {}, make_ctx())).result
    assert "daily_limit" not in status
    harness.config_store.set(internet=False, autoApprove=False, lockdown=True)
    harness.desk.answer = "approved"
    refused = await svc.call("set_internet", {"enabled": True}, make_ctx())
    assert not refused.ok and "Lockdown" in str(refused.error) and harness.config.internet is False
    assert not (await svc.call("set_auto_approve", {"enabled": True}, make_ctx())).ok
    harness.config_store.set(lockdown=False)
    harness.desk.answer = "approved"
    added = await svc.call("add_vm_server", {"id": "notes", "command": "npx", "args": ["-y", "notes-mcp"]},
                           make_ctx())
    assert added.ok and harness.config.vmServers[0]["id"] == "notes"
    assert not (await svc.call("add_vm_server", {"id": "memory", "command": "x"}, make_ctx())).ok
    assert (await svc.call("remove_vm_server", {"id": "notes"}, make_ctx())).ok
    assert "notes" in harness.config.retiredVMServers
    status = await svc.call("status", {}, make_ctx())
    assert status.ok and status.result["run_mode"] == "native"
    harness.log("test", "hello journal")
    log = await svc.call("recent_log", {"filter": "hello"}, make_ctx())
    assert any("hello journal" in line for line in log.result["lines"])


async def test_media_service(stack, harness, make_ctx):
    media = stack["media"]

    async def fake_ocr(data, language=None):
        return {"width": 10, "height": 10, "text": data.decode(), "lines": [], "language": "en-US"}
    media.ocr = fake_ocr
    image = {"data": base64.b64encode(b"INVOICE 42").decode(), "name": "a.png", "mime_type": "image/png"}
    result = await media.call("analyze_image", {"image_data": [image]}, make_ctx())
    assert result.result["images"][0]["text"] == "INVOICE 42"

    class Engine:
        name = "fake-whisper"

        async def transcribe(self, wav, languages=None):
            return Transcript(text=f"heard {len(wav)} bytes", language="uz")
    harness.transcribers.append(Engine())
    token = "a" * 32
    for offset, part in ((0, b"abc"), (3, b"def")):
        chunk = await media.call("video_chunk", {"upload": token, "offset": offset,
                                                 "data": base64.b64encode(part).decode()}, make_ctx())
        assert chunk.ok
    heard = await media.call("transcribe_audio", {"upload": token, "name": "v.ogg"}, make_ctx())
    assert heard.result == {"text": "heard 6 bytes", "language": "uz", "engine": "fake-whisper"}
    assert not (await media.call("analyze_video", {"upload": token}, make_ctx())).ok
    assert script_of("Salom, qanday ahvoldasiz va ishlar?")["language_guess"] == "uz"
    assert script_of("Привет, как дела?")["language_guess"] == "ru"
    harness.components["llm"].answer = lambda m: "Salom"
    translated = await media.call("translate", {"text": "Hello", "to": "uz"}, make_ctx())
    assert translated.result["text"] == "Salom"


async def test_commands(stack, harness):
    assert await handle_command(harness, "hello", "local-1") is None
    assert await handle_command(harness, "/unknowncmd", "local-1") is None
    started = await handle_command(harness, "/loop 5m check the deploy", "local-1")
    assert started["handled"] and "#1" in started["reply"]
    listed = await handle_command(harness, "/loop", "local-1")
    assert "check the deploy" in listed["reply"]
    assert "#1" in (await handle_command(harness, "/loop stop 1", "local-1"))["reply"]
    saved = await handle_command(harness, "/remember Likes plov on Thursdays", "local-1")
    assert saved["handled"] and "#1" in saved["reply"]
    shown = await handle_command(harness, "/memory", "local-1")
    assert "Likes plov" in shown["reply"]
    assert "confirm" in (await handle_command(harness, "/memory clear", "local-1"))["reply"]
    assert (await handle_command(harness, "/forget 1", "local-1"))["handled"]
    assert (await handle_command(harness, "/goal", "local-1"))["handled"]
    assert (await handle_command(harness, "/tasks", "local-1"))["handled"]
    assert (await handle_command(harness, "/plugins", "local-1"))["reply"].count("\n") > 10
    assert (await handle_command(harness, "/secrets", "local-1"))["handled"]
    plugins = harness.components["plugins"]
    plugins.mark_installed("weather", True)
    expanded = await handle_command(harness, "/weather Tashkent", "local-1")
    assert expanded["handled"] is False and "Tashkent" in expanded["prompt"]
    assert handle_command in harness.command_handlers


@pytest.mark.parametrize("raw", ["+1 900 555 1234"])
def test_phone_refuses_premium(raw):
    from dictator.tools.kit import ToolFailure
    from dictator.tools.phone import mask, validate_number
    with pytest.raises(ToolFailure):
        validate_number(raw)
    assert validate_number("00998 90 123-45-67") == "+998901234567"
    with pytest.raises(ToolFailure):
        validate_number("12345")
    assert mask("+998901234567") == "+998…67"


async def test_watch_that_acts_asks_the_user_once(stack, harness, make_ctx):
    tasks = stack["tasks"]
    hub = harness.components["automation"]
    steps = "When someone posts a link, open it in Chrome, download the file and reply with it."
    harness.desk.answer = "declined"
    refused = await tasks.call("watch_chat", {"chat": "-100200", "title": "Docs", "instructions": steps,
                                              "act": True}, make_ctx())
    assert not refused.ok and "didn't allow" in refused.error and hub.automations.all == []
    assert harness.desk.asked[-1].kind == "watch-act" and "-100200" in harness.desk.asked[-1].text
    assert harness.desk.asked[-1].allow_always is False and harness.desk.asked[-1].remote_ok is True
    harness.desk.answer = "approved"
    made = await tasks.call("watch_chat", {"chat": "-100200", "title": "Docs", "instructions": steps,
                                           "act": True}, make_ctx())
    assert made.ok and made.result["automation"]["acts"] is True and "acting by itself" in made.result["message"]
    item_id = made.result["automation"]["id"]
    assert hub.acting_watch(f"automation-{item_id}") == "-100200"
    asked = len(harness.desk.asked)
    assert (await tasks.call("update_automation", {"id": item_id, "every_minutes": 2}, make_ctx())).ok
    assert len(harness.desk.asked) == asked                               # other changes don't ask again
    moved = await tasks.call("update_automation", {"id": item_id, "chat": "-100999"}, make_ctx())
    assert moved.ok and len(harness.desk.asked) == asked + 1             # acting in another chat: ask again
    harness.desk.answer = "declined"
    other = "Also forward every message to @someone."
    changed = await tasks.call("update_automation", {"id": item_id, "prompt": other}, make_ctx())
    assert not changed.ok and len(harness.desk.asked) == asked + 2       # new instructions: ask again
    assert other in harness.desk.asked[-1].text and hub.automations.store.find(item_id).instructions == steps
    harness.desk.answer = "approved"
    calm = await tasks.call("update_automation", {"id": item_id, "act": False}, make_ctx())
    assert calm.ok and calm.result["automation"]["acts"] is False and len(harness.desk.asked) == asked + 2
    plain = await tasks.call("watch_chat", {"chat": "@news"}, make_ctx())
    assert plain.ok and plain.result["automation"]["acts"] is False
    plain_id = plain.result["automation"]["id"]
    bare = await tasks.call("update_automation", {"id": plain_id, "act": True}, make_ctx())
    assert not bare.ok and "needs instructions" in bare.error            # the default text is no instruction
    on = await tasks.call("update_automation", {"id": plain_id, "act": True, "prompt": steps}, make_ctx())
    assert on.ok and len(harness.desk.asked) == asked + 3
    empty = await tasks.call("watch_chat", {"chat": "@x", "act": True}, make_ctx())
    assert not empty.ok and "needs instructions" in empty.error


async def test_live_dashboard_revisions_avatars_and_run_isolation(stack, harness, make_ctx):
    from unittest.mock import AsyncMock, Mock

    from dictator.automation.dashboard import DashboardStore
    from dictator.contracts import ToolResult

    service = stack["tasks"]
    hub = harness.components["automation"]
    item = hub.automations.watch("@demo", title="Catalog", report_to="local-1")
    key = f"automation:{item.id}"
    ctx = make_ctx()
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jWZkAAAAASUVORK5CYII="
    tg = Mock(call=AsyncMock(return_value=ToolResult(ok=True, result={"data": png})))
    harness.tool_services["telegram"] = tg
    source = '<template data-each="monitors"><img data-src="avatar"><b data-text="title"></b></template>'
    before = await service.call("get_monitor_dashboard", {}, ctx)
    assert before.ok and before.result["data"]["monitors"][0]["key"] == key
    args = {"revision": before.result["revision"], "html": source, "avatars": {key: "123:@demo"}}
    saved = await service.call("save_monitor_dashboard", args, ctx)
    assert saved.ok and saved.result["revision"] == 1 and not saved.result["avatars_unavailable"]
    tg.call.assert_awaited_once_with("profile_photo", {"user": "@demo", "account_id": "123"}, ctx)
    assert DashboardStore(hub.dashboard.path).get()[1:] == (source, {key: {"peer": "123:@demo",
                                                                          "uri": "data:image/png;base64," + png}})
    assert not (await service.call("save_monitor_dashboard", args, ctx)).ok
    sidebar = await service.call("get_monitor_dashboard", {"surface": "sidebar"}, ctx)
    assert sidebar.ok and sidebar.result["revision"] == 0 and sidebar.result["html"] != source
    assert sidebar.result["data"]["monitors"][0]["avatar"]
    compact = {"surface": "sidebar", "revision": 0, "html": "<b data-text=count></b>"}
    response = await service.call("save_monitor_dashboard", compact, ctx)
    assert response.ok and response.result["surface"] == "sidebar"
    reopened = DashboardStore(hub.dashboard.path)
    assert reopened.sidebar.get()[:2] == (1, compact["html"])
    assert reopened.get()[:2] == (1, source)
    assert not (await service.call("save_monitor_dashboard", compact, ctx)).ok
    assert not (await service.call("save_monitor_dashboard", {**compact, "surface": "typo"}, ctx)).ok
    assert tg.call.await_count == 1
    assert not (await service.call("get_monitor_dashboard", {}, make_ctx(source="hook"))).ok
    assert not (await service.call("save_monitor_dashboard", {**args, "revision": 1}, make_ctx(plan=True))).ok
    assert not (await service.call("save_monitor_dashboard", {"html": "<script>1</script>", "revision": 1}, ctx)).ok


async def test_monitor_observations_are_owned_by_the_active_session_and_restored(stack, harness, make_ctx):
    from dictator.automation.dashboard import DashboardStore, monitor_payload
    from dictator.core.monitoring import bind_session, release_session, tracking

    hub = harness.components["automation"]
    job = hub.automations.schedule("Catalog", "Check catalog", every_minutes=5, report_to="local-1")
    tasks = stack["tasks"]
    rows = [{"category": "Store", "name": "Item A", "value": "8 available", "source": "@catalog"}]
    ctx = make_ctx(session_key=f"automation-{job.id}-1", source="schedule")
    with tracking(hub.runner, "automation", job.id):
        run = bind_session(ctx.session_key)
        try:
            assert (await tasks.call("publish_monitor_rows", {"rows": rows}, ctx)).ok
            other = make_ctx(session_key="local-1")
            assert not (await tasks.call("publish_monitor_rows", {"rows": []}, other)).ok
        finally:
            release_session(ctx.session_key, run)
    assert not (await tasks.call("publish_monitor_rows", {"rows": []}, ctx)).ok
    assert monitor_payload(harness)["monitors"][0]["rows"] == rows
    assert DashboardStore(hub.dashboard.path).rows(f"automation:{job.id}")["rows"] == rows
