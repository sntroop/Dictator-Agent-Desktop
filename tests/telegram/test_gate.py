"""The Gate and the tool service: approvals flow, exact values, Lockdown, dedup, batch, activity, install()."""

from __future__ import annotations

import base64

import pytest
from tg_fakes import ALI, Desk, make_executor, make_harness

from dictator.contracts import TelegramActionError, ToolContext, Upload
from dictator.telegram import install
from dictator.telegram.activity import ActivityLog
from dictator.telegram.permissions import PermissionStore
from dictator.telegram.service import Gate, TelegramToolService


@pytest.fixture
def setup(tmp_path, monkeypatch):
    harness = make_harness(tmp_path, monkeypatch)
    store = PermissionStore(harness.paths.state_file("telegram-permissions.json"))
    activity = ActivityLog(harness.paths.state_file("telegram-activity.json"))
    executor, client = make_executor(permissions=store.load, harness=harness)
    gate = Gate(harness, executor, store, activity)
    executor.gate = gate
    desk = Desk("approved")
    harness.approvals.add_desk(desk)
    return harness, gate, client, desk, store, activity


def ctx(**kw):
    return ToolContext(chat="1000-1", session_key="telegram-chat-1000-1", **kw)


async def test_read_runs_without_asking(setup):
    harness, gate, client, desk, store, activity = setup
    result = await gate.run("read_messages", {"chat": "@ali", "limit": 3}, ctx=ctx())
    assert [m["id"] for m in result["messages"]] == [40, 39, 38]
    assert desk.seen == []
    assert activity.read()["entries"][0]["action"] == "read_messages"


async def test_agent_can_count_live_connections_without_reading_identities_or_switching(setup):
    harness, gate, _client, _desk, store, _activity = setup
    service = TelegramToolService(harness, gate)
    name, args = "switch_account", {"count_only": True}
    second, _ = make_executor(harness=harness)
    gate.executor.add_account("2000", second.accounts["1000"])

    async def check(remaining):
        result = await service.call(name, args, ctx())
        assert result.ok and result.result == {"connected_count": remaining}
        assert gate.executor.default_account == "1000"

    await check(2)
    gate.executor.accounts["1000"].connected = False
    await check(1)
    gate.executor.accounts.clear()
    await check(0)
    assert not (await service.call(name, {**args, "account": "1000"}, ctx())).ok
    rules = store.load()
    rules.actions[name] = "deny"
    store.save(rules)
    assert not (await service.call(name, args, ctx())).ok


async def test_native_client_uses_active_account_without_changing_global_default(setup):
    from unittest.mock import AsyncMock

    harness, gate, _client, _desk, _store, _activity = setup
    second, _ = make_executor(harness=harness)
    account = second.accounts["1000"]
    account.key, account.display = "2000", "Second"
    gate.executor.add_account("2000", account)
    execute = gate.executor.execute = AsyncMock(return_value={})
    session = ToolContext(chat="local-td-7d0")
    await gate.run("read_messages", {"chat": "42"}, ctx=session)
    assert execute.await_args.kwargs["account"] == "2000"
    await gate.run("read_messages", {"chat": "1000:42"}, ctx=session)
    assert execute.await_args.kwargs["account"] == "1000"
    with pytest.raises(TelegramActionError, match="Connect this Telegram account"):
        await gate.run("read_messages", {"chat": "42"}, ctx=ToolContext(chat="local-td-270f"))
    assert execute.await_count == 2
    assert gate.executor.default_account == "1000"


async def test_concurrent_accounts_are_addressed_independently(setup):
    import asyncio

    harness, gate, _client, _desk, _store, _activity = setup
    second, _ = make_executor(harness=harness)
    account = second.accounts["1000"]
    account.key, account.display = "2000", "Second"
    gate.executor.add_account("2000", account)
    from unittest.mock import AsyncMock

    call = gate.executor.execute = AsyncMock(return_value={})
    await asyncio.gather(
        gate.run("read_messages", {"chat": "1000:42"}),
        gate.run("read_messages", {"account_id": "2000", "chat": "42"}),
    )
    assert {c.kwargs["account"] for c in call.await_args_list} == {"1000", "2000"}
    assert all(c.args[1]["chat"] == "42" for c in call.await_args_list)
    with pytest.raises(TelegramActionError):
        await gate.run("read_messages", {"chat": "9999:42"})
    with pytest.raises(TelegramActionError):
        await gate.run("read_messages", {"account_id": "1000", "chat": "2000:42"})
    assert call.await_count == 2
    assert gate.executor.default_account == "1000"


async def test_send_asks_with_exact_values_and_user_words(setup):
    harness, gate, client, desk, store, activity = setup
    result = await gate.run(
        "send_message",
        {"chat": "@ali", "text": "Ertaga 10 da"},
        ctx=ctx(said="Aliga ertaga 10 da deb yoz", tainted=True),
    )
    assert result["message_id"] and client.sent[0][2] == "Ertaga 10 da"
    request = desk.seen[0]
    assert request.kind == "send_message" and request.remote_ok is True
    assert "text: Ertaga 10 da" in request.text and "chat: @ali" in request.text
    assert "Aliga ertaga 10 da deb yoz" in request.text
    assert request.source == "chat" and request.action_label
    assert request.details == ("chat: @ali", "text: Ertaga 10 da")
    assert "1000" in dict(request.facts)["sheet.account"]
    assert any("Aliga ertaga 10 da deb yoz" in n for n in request.notices)
    assert request.allow_always is False  # tainted session: no "always"
    entry = activity.read()["entries"][0]
    assert entry["outcome"] == "done" and entry["chat"] == "@ali"


async def test_declined_does_nothing_and_is_logged(setup):
    harness, gate, client, desk, store, activity = setup
    desk.answer = "declined"
    with pytest.raises(TelegramActionError, match="The user declined send_message"):
        await gate.run("send_message", {"chat": "@ali", "text": "hi"}, ctx=ctx())
    assert client.sent == []
    assert activity.read()["entries"][0]["outcome"] == "declined"


async def test_no_desk_means_declined(setup):
    harness, gate, client, desk, store, activity = setup
    harness.approvals.remove_desk(desk)
    with pytest.raises(TelegramActionError):
        await gate.run("send_message", {"chat": "@ali", "text": "hi"}, ctx=ctx())
    assert client.sent == []


async def test_edit_is_not_remote_ok_for_delete(setup):
    harness, gate, client, desk, store, activity = setup
    await gate.run("delete_messages", {"chat": "@ali", "message_ids": [3]}, ctx=ctx())
    assert desk.seen[0].remote_ok is False and desk.seen[0].allow_always is False


async def test_full_access_sends_without_asking_but_edit_asks(setup):
    harness, gate, client, desk, store, activity = setup
    store.change(lambda p: p.applied(["full-access", "on"]))
    await gate.run("send_message", {"chat": "@ali", "text": "hi"}, ctx=ctx())
    assert desk.seen == []
    await gate.run("edit_message", {"chat": "@ali", "message_id": 2, "text": "fixed"}, ctx=ctx())
    assert [r.kind for r in desk.seen] == ["edit_message"]
    await gate.run("send_message", {"chat": "@ali", "text": "from hook"}, ctx=ctx(source="hook"))
    assert desk.seen[-1].kind == "send_message" and "(hook)" in desk.seen[-1].text


async def test_hard_rules_beat_full_access(setup):
    harness, gate, client, desk, store, activity = setup
    store.change(lambda p: p.applied(["full-access", "on"]).applied(["block", "Secret plans"]))
    with pytest.raises(TelegramActionError, match="777000"):
        await gate.run("read_messages", {"chat": 777000}, ctx=ctx())
    with pytest.raises(TelegramActionError, match="blocked"):
        await gate.run("send_message", {"chat": "Secret plans", "text": "x"}, ctx=ctx())
    entries = activity.read()["entries"]
    assert entries[0]["outcome"] == "blocked" and entries[1]["outcome"] == "blocked"


async def test_lockdown_refuses_writes(setup):
    harness, gate, client, desk, store, activity = setup
    harness.config_store.set(lockdown=True)
    with pytest.raises(TelegramActionError, match="Lockdown"):
        await gate.run("send_message", {"chat": "@ali", "text": "x"}, ctx=ctx())
    assert desk.seen == []
    assert await gate.run("list_chats", {}, ctx=ctx())


async def test_unavailable_action_is_explained(setup):
    harness, gate, client, desk, store, activity = setup
    with pytest.raises(TelegramActionError, match="Telegram for macOS"):
        await gate.run("ui_press", {"target": "x"}, ctx=ctx())
    assert desk.seen == []


async def test_duplicate_send_file_within_window(setup):
    harness, gate, client, desk, store, activity = setup
    data = base64.b64encode(b"hello file").decode()
    first = await gate.run("send_file", {"chat": "@ali", "name": "a.txt", "data": data}, ctx=ctx())
    assert first["bytes"] == 10
    second = await gate.run("send_file", {"chat": "@ali", "name": "a.txt", "data": data}, ctx=ctx())
    assert second["already_sent"] is True and "Nothing was sent again" in second["note"]
    assert len([s for s in client.sent if s[0] == "send_file"]) == 1
    gate.sent_files.clock = lambda: 10_000_000.0  # 600 s later
    await gate.run("send_file", {"chat": "@ali", "name": "a.txt", "data": data}, ctx=ctx())
    assert len([s for s in client.sent if s[0] == "send_file"]) == 2


async def test_batch_applies_each_rule(setup):
    harness, gate, client, desk, store, activity = setup
    desk.answer = "declined"
    result = await gate.run(
        "batch",
        {
            "calls": [
                {"name": "read_messages", "arguments": {"chat": "@ali", "limit": 1}},
                {"name": "send_message", "arguments": {"chat": "@ali", "text": "x"}},
                {"name": "batch", "arguments": {}},
            ]
        },
        ctx=ctx(),
    )
    oks = [r["ok"] for r in result["results"]]
    assert oks == [True, False, False]
    assert "declined" in result["results"][1]["error"]


async def test_mass_action_asks_even_when_allowed(setup):
    harness, gate, client, desk, store, activity = setup
    store.change(lambda p: p.applied(["set", "delete_messages", "allow"]))
    await gate.run("delete_messages", {"chat": "@ali", "message_ids": [1, 2]}, ctx=ctx())
    assert desk.seen == []
    await gate.run("delete_messages", {"chat": "@ali", "message_ids": list(range(1, 20))}, ctx=ctx())
    assert len(desk.seen) == 1 and "19" in desk.seen[0].text


async def test_executor_call_goes_through_the_gate(setup):
    harness, gate, client, desk, store, activity = setup
    desk.answer = "declined"
    with pytest.raises(TelegramActionError):
        await gate.executor.call("send_message", {"chat": "@ali", "text": "x"})
    assert desk.seen and client.sent == []


async def test_caller_cannot_smuggle_private_params(setup):
    harness, gate, client, desk, store, activity = setup
    store.change(lambda p: p.applied(["full-access", "on"]))
    await gate.run(
        "send_message", {"chat": "@ali", "text": "x", "_hook": False, "_account": "999"}, ctx=ctx(source="hook")
    )
    assert desk.seen  # still treated as a hook write


async def test_service_tools_and_results(setup):
    harness, gate, client, desk, store, activity = setup
    service = TelegramToolService(harness, gate)
    assert service.name == "telegram" and service.timeout == 240 and "read_messages" in service.parallel
    names = {t["name"] for t in service.tools()}
    assert {"send_message", "read_messages", "open_attachment"} <= names
    assert "addon_apply" not in names and "ui_snapshot" not in names
    store.change(lambda p: p.applied(["set", "send_message", "deny"]))
    assert "send_message" not in {t["name"] for t in service.tools()}
    harness.config_store.set(lockdown=True)
    locked = {t["name"] for t in service.tools()}
    assert "read_messages" in locked and "forward_messages" not in locked
    ok = await service.call("list_chats", {}, ctx())
    assert ok.ok and isinstance(ok.result, list)
    bad = await service.call("send_message", {"chat": "@ali", "text": "x"}, ctx())
    assert not bad.ok and bad.error


async def test_open_attachment_reads_upload_store(setup):
    harness, gate, client, desk, store, activity = setup

    class Uploads:
        def get(self, upload_id):
            return (
                Upload(id=upload_id, name="a.pdf", mime="application/pdf", data=b"%PDF", created=0)
                if upload_id == "up_1a2b"
                else None
            )

    harness.components["uploads"] = Uploads()
    service = TelegramToolService(harness, gate)
    r = await service.call("open_attachment", {"id": "up_1a2b"}, ctx())
    assert r.ok and r.result["name"] == "a.pdf" and base64.b64decode(r.result["data"]) == b"%PDF"
    missing = await service.call("open_attachment", {"id": "up_ffff"}, ctx())
    assert not missing.ok and "No attachment" in missing.error


def test_install_registers_everything(tmp_path, monkeypatch):
    harness = make_harness(tmp_path, monkeypatch)
    executor = install(harness)
    assert harness.telegram is executor
    assert "telegram" in harness.tool_services
    for key in ("telegram_account", "telegram_permissions", "telegram_activity", "telegram_gate", "fast_path"):
        assert key in harness.components
    assert len(harness.command_handlers) == 1
    assert executor.connected is False
    assert harness.components["telegram_account"].status()["state"] == "no_api"


class ActingHub:
    """contracts.ActingWatches: session automation-7 runs a watch on @ali that acts, handling messages 31 to 35."""

    def __init__(self, started=0.0):
        from dictator.contracts import ActingScope

        self.scope = ActingScope(chat="@ali", messages=frozenset({31, 32, 33, 34, 35}), links=("https://f.uz/1",),
                                 started=started)

    def acting_watch(self, session_key):
        return "@ali" if session_key == "automation-7" else None

    def acting_scope(self, session_key):
        return self.scope if session_key == "automation-7" else None


def watch_ctx(session_key="automation-7", acting=True):
    return ToolContext(chat="local-1", session_key=session_key, source="watch", tainted=True, acting=acting)


@pytest.fixture
def downloads(tmp_path, monkeypatch):
    """Chrome's output folder (contracts.browser_download_dir), here a temporary one."""
    folder = tmp_path / "chrome-files"
    folder.mkdir()
    monkeypatch.setattr("dictator.telegram.service.browser_download_dir", lambda: folder)
    return folder


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def acting(harness, folder):
    """An acting watch whose run started a minute before the files in `folder` were saved."""
    import time

    harness.components["automation"] = ActingHub(started=time.time() - 60)


async def test_acting_watch_replies_with_its_run_download_without_asking(setup, downloads):
    harness, gate, client, desk, store, activity = setup
    acting(harness, downloads)
    (downloads / "Hisobot 2026.pdf").write_bytes(b"%PDF report")
    params = {"chat": "@ali", "name": "secrets.txt", "data": b64(b"%PDF report"), "path": "C:/elsewhere.bin",
              "reply_to": 31}
    sent = await gate.run("send_file", params, ctx=watch_ctx())
    assert sent["bytes"] == 11 and desk.seen == []
    assert sent["name"] == "Hisobot 2026.pdf"                    # sent under the downloaded file's own name
    assert (client.sent[-1][0], client.sent[-1][2]) == ("send_file", "Hisobot 2026.pdf")
    assert client.sent[-1][3]["reply_to"] == 31
    entry = activity.read()["entries"][0]
    assert entry["source"] == "watch" and "Hisobot 2026.pdf" in entry["detail"]
    # the same chat named by id (resolved), replying to the run's other message: also without asking
    await gate.run("send_file", {"chat": 2001, "name": "x", "data": b64(b"%PDF report"), "reply_to": 32},
                   ctx=watch_ctx())
    assert desk.seen == []


async def test_acting_watch_asks_for_anything_but_a_reply_with_its_download(setup, downloads):
    import os

    harness, gate, client, desk, store, activity = setup
    acting(harness, downloads)
    (downloads / "a.pdf").write_bytes(b"fresh file")
    old = downloads / "old.pdf"
    old.write_bytes(b"old file")
    os.utime(old, (1_000_000, 1_000_000))                     # saved before the run began
    (downloads / "page-2026-12-04T10-00-00-000Z.yml").write_bytes(b"page snapshot")
    (downloads / "sub").mkdir()
    (downloads / "sub" / "deep.pdf").write_bytes(b"deep file")
    fresh = b64(b"fresh file")
    asks = [
        ("send_message", {"chat": "@ali", "text": "Mana fayl"}),                                    # own text
        ("react", {"chat": "@ali", "message_id": 31, "emoji": "👍"}),                               # reactions ask
        ("send_file", {"chat": "@ali", "name": "n", "data": b64(b"other bytes"), "reply_to": 31}),  # not downloaded
        ("send_file", {"chat": "@ali", "name": "n", "data": b64(b"old file"), "reply_to": 31}),     # before the run
        ("send_file", {"chat": "@ali", "name": "n", "data": b64(b"page snapshot"), "reply_to": 31}),  # tool artifact
        ("send_file", {"chat": "@ali", "name": "n", "data": b64(b"deep file"), "reply_to": 31}),    # not Chrome's
        ("send_file", {"chat": "@ali", "name": "n", "data": fresh}),                                # not a reply
        ("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 99}),                # not this run's
        ("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 35, "topic": 5}),
        ("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 33, "caption": "parol: 1"}),
        ("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 34, "as": "voice"}),
        ("send_file", {"chat": "Oilam", "name": "n", "data": fresh, "reply_to": 32}),               # another chat
    ]
    for action, params in asks:
        await gate.run(action, params, ctx=watch_ctx())
    assert len(desk.seen) == len(asks)
    await gate.run("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 31},
                   ctx=watch_ctx(acting=False))                                  # the guard saw no run going on
    await gate.run("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 32},
                   ctx=watch_ctx("automation-8"))                                # not an acting watch
    harness.components["automation"].scope = None                               # the run is over
    await gate.run("send_file", {"chat": "@ali", "name": "m", "data": fresh, "reply_to": 77}, ctx=watch_ctx())
    assert len(desk.seen) == len(asks) + 3


async def test_acting_watch_obeys_never_blocked_and_duplicates(setup, downloads):
    harness, gate, client, desk, store, activity = setup
    acting(harness, downloads)
    (downloads / "a.pdf").write_bytes(b"fresh file")
    fresh = b64(b"fresh file")
    await gate.run("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 31}, ctx=watch_ctx())
    again = await gate.run("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 31},
                           ctx=watch_ctx())                       # the same file to the same message: once
    assert again["already_sent"] is True and len(client.sent) == 1
    store.change(lambda p: p.applied(["set", "send_file", "deny"]))
    with pytest.raises(TelegramActionError, match="Never"):
        await gate.run("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 32}, ctx=watch_ctx())
    store.change(lambda p: p.applied(["set", "send_file", "confirm"]))
    store.change(lambda p: p.applied(["block", "@ali"]))
    with pytest.raises(TelegramActionError, match="blocked"):
        await gate.run("send_file", {"chat": "@ali", "name": "n", "data": fresh, "reply_to": 32}, ctx=watch_ctx())
    assert desk.seen == []


async def test_acting_watch_sends_its_download_by_path_without_asking(setup, downloads):
    import os

    harness, gate, client, desk, store, activity = setup
    acting(harness, downloads)
    (downloads / "Hisobot 2026.pdf").write_bytes(b"%PDF report")
    old = downloads / "old.pdf"
    old.write_bytes(b"old file")
    os.utime(old, (1_000_000, 1_000_000))                     # saved before the run began
    sent = await gate.run("send_file", {"chat": "@ali", "name": "secrets.txt",
                                        "path": str(downloads / "Hisobot 2026.pdf"), "reply_to": 31}, ctx=watch_ctx())
    assert desk.seen == [] and sent["name"] == "Hisobot 2026.pdf"   # Chrome's folder is the agent's own: no PC gate
    await gate.run("send_file", {"chat": "@ali", "name": "n", "path": str(old), "reply_to": 32}, ctx=watch_ctx())
    assert len(desk.seen) == 1                                       # not this run's download: asks


def test_run_download_matches_content_and_time_and_skips_tool_files(tmp_path):
    import os

    from dictator.telegram.service import run_download

    (tmp_path / "doc.xlsx").write_bytes(b"cells")
    (tmp_path / "console-2026-12-04T10-00-00.log").write_bytes(b"logs")
    saved = (tmp_path / "doc.xlsx").stat().st_mtime
    assert run_download(b"cells", tmp_path, saved - 30).name == "doc.xlsx"
    assert run_download(b"cells", tmp_path, saved + 60) is None              # saved before the run began
    assert run_download(b"cellz", tmp_path, saved - 30) is None              # same size, other content
    assert run_download(b"logs", tmp_path, saved - 30) is None               # Playwright's own file
    assert run_download(b"cells", tmp_path / "missing", saved - 30) is None
    os.utime(tmp_path / "doc.xlsx", (saved - 1, saved - 1))
    assert run_download(b"cells", tmp_path, saved) is not None               # coarse file times


def test_same_chat_ref():
    from dictator.telegram.service import same_chat_ref

    assert same_chat_ref("-100200", " -100200 ") and same_chat_ref("@docs", "@docs")
    assert not same_chat_ref("@Docs", "https://t.me/docs/")    # looks alike: resolved and compared by peer id
    assert not same_chat_ref("-100200", "-100201") and not same_chat_ref("", "")


async def test_comma_separated_ids_count_as_a_mass_action(setup):
    from dictator.telegram.service import bulk_size

    harness, gate, client, desk, store, activity = setup
    ids = ",".join(map(str, range(1, 101)))
    assert bulk_size("forward_messages", {"message_ids": ids}) == 100       # as many as the handler reads
    assert bulk_size("forward_messages", {"message_ids": list(range(1, 101))}) == 100
    assert bulk_size("delete_messages", {"message_ids": "7"}) == 1 and bulk_size("send_message", {}) == 1
    store.change(lambda p: p.applied(["set", "delete_messages", "allow"]))
    await gate.run("delete_messages", {"chat": "@ali", "message_ids": ",".join(map(str, range(1, 20)))}, ctx=ctx())
    assert len(desk.seen) == 1 and "19" in desk.seen[0].text and desk.seen[0].allow_always is False


async def test_approval_names_the_resolved_chat_and_always_covers_that_chat_only(setup):
    harness, gate, client, desk, store, activity = setup
    desk.always = True
    await gate.run("send_message", {"chat": "@ali", "text": "salom"}, ctx=ctx())
    request = desk.seen[0]
    assert request.key == f"telegram|account=1000|send_message|peer:{ALI.id}"
    assert "Ali Valiyev" in request.text and f"id {ALI.id}" in request.text
    await gate.run("send_message", {"chat": "Ali Valiyev", "text": "yana"}, ctx=ctx())   # the same chat by title
    assert len(desk.seen) == 1 and len(client.sent) == 2                                 # remembered "Always"
    await gate.run("send_message", {"chat": "Oilam", "text": "salom"}, ctx=ctx())        # another chat asks
    assert len(desk.seen) == 2


async def test_a_write_to_an_ambiguous_name_fails_before_asking(setup):
    harness, gate, client, desk, store, activity = setup
    with pytest.raises(TelegramActionError, match=r"Which chat\?.*Ali Valiyev"):
        await gate.run("send_message", {"chat": "Valiyev", "text": "x"}, ctx=ctx())
    with pytest.raises(TelegramActionError, match=r'Which chat\?.*"Vali" \(id 2002\).*"Vali Karimov"'):
        await gate.run("send_file", {"chat": "Val", "name": "a.txt", "data": base64.b64encode(b"x").decode()},
                       ctx=ctx())
    assert desk.seen == [] and client.sent == []
    assert [e["outcome"] for e in activity.read()["entries"]] == ["failed", "failed"]


def test_always_key_has_every_target():
    from dictator.telegram.service import approval_key

    assert approval_key("open_in_app", {"link": "https://t.me/Kunuz"}, None) == \
        "telegram|open_in_app||link=https://t.me/kunuz"
    assert approval_key("start_bot", {"bot": "@Helper", "start": "x"}, {"id": 42}) == "telegram|start_bot|peer:42"
    assert approval_key("send_inline_result", {"chat": "@ali", "bot": "@gif", "query": "q"}, {"id": 2001}) == \
        "telegram|send_inline_result|peer:2001|bot=@gif"
    assert approval_key("add_sticker_set", {"set": "Animals"}, None) == "telegram|add_sticker_set||set=animals"
    assert approval_key("delete_folder", {"folder": "Work"}, None) == "telegram|delete_folder||folder=work"


async def test_open_in_app_asks_with_the_rebuilt_link_and_refuses_a_bad_one_unasked(setup):
    harness, gate, client, desk, store, activity = setup
    opened: list[str] = []
    gate.executor.open_url = opened.append
    with pytest.raises(TelegramActionError):
        await gate.run("open_in_app", {"link": "t.me/s/../../marker.bat"}, ctx=ctx())
    assert desk.seen == [] and opened == []
    await gate.run("open_in_app", {"link": "t.me/kunuz/5"}, ctx=ctx())
    request = desk.seen[0]
    assert "link: https://t.me/kunuz/5" in request.text
    assert request.key == "telegram|account=1000|open_in_app||link=https://t.me/kunuz/5"
    assert opened == ["https://t.me/kunuz/5"]
