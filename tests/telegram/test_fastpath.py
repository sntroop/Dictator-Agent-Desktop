"""Fast path intents (en/uz/ru) and answers."""

from __future__ import annotations

import pytest
from tg_fakes import Desk, make_harness

from dictator.contracts import TelegramActionError
from dictator.telegram import fastpath, install
from dictator.telegram.fastpath import Intent, intent


@pytest.mark.parametrize(
    "text,expected",
    [
        ("show me the last 5 messages in Family chat", Intent("messages", chat="Family", count=5, lang="en")),
        ("last message from @ali", Intent("messages", chat="@ali", count=1, lang="en")),
        ("latest messages in Oilam", Intent("messages", chat="Oilam", count=20, lang="en")),
        ("what's unread?", Intent("unread", lang="en")),
        ("what did I miss", Intent("unread", lang="en")),
        ("how many unread messages do I have", Intent("unread_count", lang="en")),
        ("show my chats", Intent("list_chats", lang="en")),
        ('search "invoice" in Work group', Intent("search", chat="Work", query="invoice", lang="en")),
        ("search messages for passport", Intent("search", query="passport", lang="en")),
        ("Oilam guruhidagi so'nggi 10 ta xabar", Intent("messages", chat="Oilam", count=10, lang="uz")),
        ("Alidagi oxirgi xabarlarni ko'rsat", Intent("messages", chat="Ali", count=20, lang="uz")),
        ("o'qilmagan xabarlar", Intent("unread", lang="uz")),
        ("oʻqilmaganlarni koʻrsat", Intent("unread", lang="uz")),
        ("nechta o'qilmagan xabar bor?", Intent("unread_count", lang="uz")),
        ("chatlarimni ko'rsat", Intent("list_chats", lang="uz")),
        ('Ishdan "hisobot" ni qidir', Intent("search", chat="Ish", query="hisobot", lang="uz")),
        ("«shartnoma» so'zini qidir", Intent("search", query="shartnoma", lang="uz")),
        ("покажи последние 3 сообщения в чате Работа", Intent("messages", chat="Работа", count=3, lang="ru")),
        ("непрочитанные", Intent("unread", lang="ru")),
        ("сколько непрочитанных", Intent("unread_count", lang="ru")),
        ("мои чаты", Intent("list_chats", lang="ru")),
        ("найди «отчёт» в группе Работа", Intent("search", chat="Работа", query="отчёт", lang="ru")),
    ],
)
def test_intents(text, expected):
    assert intent(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "/status",
        "send the last 5 messages in Family to Ali",
        "last 5 messages in me",
        "summarize the last messages in Family and reply",
        "search messages for why did the build fail",
        "what is the weather",
        "дарова скок акков у тебя щас видно моих?",
        "How many of my Telegram accounts are connected?",
        "Oilam guruhidagi so'nggi xabarlarni qisqacha yoz va yubor",
        "line one\nline two",
        "last 500 messages in Family",
    ],
)
def test_not_intents(text):
    assert intent(text) is None


def fake_call(responses):
    calls = []

    async def call(action, params):
        calls.append((action, params))
        value = responses[action]
        if isinstance(value, Exception):
            raise value
        return value(params) if callable(value) else value

    return call, calls


async def test_run_unread_count_localized():
    call, _ = fake_call({"unread_count": {"messages": 7, "chats": 2}})
    out = await fastpath.run(Intent("unread_count", lang="uz"), call)
    assert "2 ta chatda 7 ta o'qilmagan xabar" in out["reply"]
    assert "7 in 2 chats" in out["note"]


async def test_run_last_messages_pages_and_checks_title():
    def read(params):
        before = params.get("before") or 100
        ids = [i for i in range(before - 1, max(before - 1 - params["limit"], 0), -1)][:3]  # 3 per page
        return {
            "chat": {"title": "Oilam"},
            "messages": [{"id": i, "date": "2026-12-01T09:00:00Z", "from": "Vali", "text": f"m{i}"} for i in ids],
        }

    call, calls = fake_call({"read_messages": read})
    out = await fastpath.run(Intent("messages", chat="Oilam", count=7, lang="en"), call)
    assert len(calls) == 3 and "Last 7 messages in “Oilam”" in out["reply"]
    assert out["reply"].index("m93") < out["reply"].index("m99")

    call, _ = fake_call({"read_messages": {"chat": {"title": "Totally different"}, "messages": [{"id": 1}]}})
    with pytest.raises(fastpath.Declined):
        await fastpath.run(Intent("messages", chat="Oilam", count=3), call)


async def test_run_search_nothing_found_lets_agent_answer():
    call, _ = fake_call({"search_messages": {"results": []}})
    with pytest.raises(fastpath.Declined):
        await fastpath.run(Intent("search", query="x"), call)


def test_escape_markdown():
    assert fastpath.escape("**bold**") != "**bold**"
    assert fastpath.escape("https://a.b/**x") == "`https://a.b/**x`"


async def test_fast_path_hook_end_to_end(tmp_path, monkeypatch):
    harness = make_harness(tmp_path, monkeypatch)
    install(harness)
    assert await fastpath.fast_path(harness, "1000-1", "o'qilmagan xabarlar") is None  # not signed in

    class Exec:
        connected = True

    gate_calls = []

    class G:
        async def run(self, action, params, ctx=None, account=None):
            gate_calls.append((action, ctx.chat, ctx.said))
            return {"messages": 3, "chats": 1}

    harness.telegram = Exec()
    harness.components["telegram_gate"] = G()
    out = await fastpath.fast_path(harness, "1000-1", "how many unread?")
    assert out["direct"] is True and "3 unread messages in 1 chats" in out["reply"]
    assert gate_calls == [("unread_count", "1000-1", "how many unread?")]
    assert await fastpath.fast_path(harness, "-77777" + "0" * 17, "how many unread?") is None
    assert await fastpath.fast_path(harness, "1000-1", "write a poem") is None

    class Declining:
        async def run(self, *a, **k):
            raise TelegramActionError("The user declined unread_count; nothing was done.")

    harness.components["telegram_gate"] = Declining()
    out = await fastpath.fast_path(harness, "1000-1", "how many unread?")
    assert out["reply"] == "Not read: you declined it."
    harness.config_store.set(telegramFastPath=False)
    assert await fastpath.fast_path(harness, "1000-1", "how many unread?") is None


async def test_fast_path_through_real_gate(tmp_path, monkeypatch):
    from tg_fakes import make_executor

    harness = make_harness(tmp_path, monkeypatch)
    install(harness)
    gate = harness.components["telegram_gate"]
    executor, _client = make_executor(permissions=gate.store.load, harness=harness)
    executor.gate = gate
    gate.executor = executor
    harness.telegram = executor
    harness.approvals.add_desk(Desk("approved"))
    out = await fastpath.fast_path(harness, "1000-1", "how many unread messages")
    # 777000 (1 unread) and nothing blocked: Ali 2 + Oilam 5 + Secret plans 3
    assert "10 unread messages in 3 chats" in out["reply"]
