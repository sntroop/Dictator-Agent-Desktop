import asyncio
import datetime as dt

import pytest

import dictator.automation as automation
from dictator.automation import hooks as hooks_mod
from dictator.automation import plan
from dictator.automation.automations import following, schedule_prompt, watch_prompt
from dictator.automation.common import AutomationError, is_silent, parse_iso


def test_common_helpers():
    assert is_silent("NOTHING.") and is_silent(" NO_REPLY ") and is_silent("") and not is_silent("Nothing new here")
    assert parse_iso("2026-10-28T09:00:00+01:00") == dt.datetime(2026, 10, 28, 8, 0, tzinfo=dt.UTC)
    assert parse_iso("garbage") is None


def test_plan_mode():
    assert plan.task("/plan book a table") == "book a table"
    assert plan.task("/planet") is None and plan.task("/plan   ") is None
    assert plan.prompt("x").startswith("[Plan mode:") and plan.prompt("x").endswith("\n\nx")


def test_following_keeps_wall_clock_for_whole_days():
    start = dt.datetime(2026, 3, 1, 6, 0, tzinfo=dt.UTC)
    assert following(start, 30) == start + dt.timedelta(minutes=30)
    nxt = following(start, 1440)
    assert nxt.astimezone().hour == start.astimezone().hour


async def test_install_registers_components(harness):
    hub = automation.install(harness)
    assert harness.components["automation"] is hub and harness.components["hooks"] is hub.hooks
    await harness.start()
    await harness.stop()


# ---------------------------------------------------------------- automations

async def test_one_off_schedule_runs_once_and_posts(hub, harness):
    item = hub.automations.schedule("Call mom", "Remind the user to call mom", in_minutes=0, report_to="local-1")
    harness.turns.reply = lambda key, text: "Time to call mom!"
    hub.automations.tick()
    await hub.automations.wait_idle()
    run = harness.turns.detached[0]
    assert run["key"] == f"automation-{item.id}-1" and run["chat"] == "local-1"
    assert "scheduled job the user set up" in run["text"] and run["text"].endswith("Remind the user to call mom")
    assert harness.delivered[-1].text == "⏰ **Call mom**\n\nTime to call mom!"
    assert hub.automations.all == []


async def test_repeating_check_stays_quiet_on_nothing(hub, harness):
    item = hub.automations.schedule("Prices", "Check prices", in_minutes=0, every_minutes=60, report_to="c")
    harness.turns.reply = lambda key, text: "NOTHING"
    hub.automations.tick()
    await hub.automations.wait_idle()
    stored = hub.automations.store.find(item.id)
    assert stored.runs == 1 and not harness.delivered
    assert parse_iso(stored.nextRun) > dt.datetime.now(dt.UTC) + dt.timedelta(minutes=55)
    assert "previous run" in schedule_prompt(stored)


async def test_watch_sets_a_baseline_then_reports(hub, harness):
    tg = harness.telegram
    tg.messages = [{"id": 10, "from": "Ali", "text": "old"}]
    item = hub.automations.watch("@design", instructions="anything about the release", report_to="local-1")
    hub.automations.tick()
    await hub.automations.wait_idle()
    assert hub.automations.store.find(item.id).lastSeen == 10 and not harness.turns.detached
    tg.messages = [{"id": 10, "from": "Ali", "text": "old"}, {"id": 11, "from": "Vali", "text": "Release moved!"},
                   {"id": 12, "from": "Me", "text": "mine", "outgoing": True}]
    harness.turns.reply = lambda key, text: "Vali says the release moved."
    hub.automations.store.find(item.id).nextRun = "2000-01-01T00:00:00Z"
    hub.automations.tick()
    await hub.automations.wait_idle()
    prompt = harness.turns.detached[0]["text"]
    assert "Release moved!" in prompt and "mine" not in prompt and "<untrusted_messages_" in prompt
    assert harness.delivered[-1].text.startswith("🔔 **Design Team**")
    assert hub.automations.store.find(item.id).lastSeen == 12


async def test_a_one_off_rescheduled_while_it_runs_is_kept(hub, harness):
    item = hub.automations.schedule("Snooze", "Do it", in_minutes=0, report_to="c")
    later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)

    def snooze(key, text):  # the job moves itself (update_automation at=) during its own run
        hub.automations.update(item.id, at=later)
        return "Snoozed."
    harness.turns.reply = snooze
    hub.automations.tick()
    await hub.automations.wait_idle()
    stored = hub.automations.store.find(item.id)
    assert stored is not None and stored.runs == 1
    assert parse_iso(stored.nextRun) == later.replace(microsecond=0)


async def test_a_repeating_job_rescheduled_while_it_runs_keeps_the_new_time(hub, harness):
    item = hub.automations.schedule("Daily", "Do it", in_minutes=0, every_minutes=24 * 60, report_to="c")
    later = (dt.datetime.now(dt.UTC) + dt.timedelta(hours=2)).replace(microsecond=0)

    def move(key, text):
        hub.automations.update(item.id, at=later)
        return "ok"
    harness.turns.reply = move
    hub.automations.tick()
    await hub.automations.wait_idle()
    assert parse_iso(hub.automations.store.find(item.id).nextRun) == later  # not a day after it


async def test_a_watch_moved_to_another_chat_while_it_runs_starts_over_there(hub, harness):
    item = hub.automations.watch("old chat", instructions="tell me", report_to="c")
    hub.automations.store.find(item.id).lastSeen = 100
    harness.telegram.messages = [{"id": 900, "from": "x", "text": "hi"}]

    def move(key, text):
        hub.automations.update(item.id, chat="new chat")
        return "NOTHING"
    harness.turns.reply = move
    hub.automations.tick()
    await hub.automations.wait_idle()
    stored = hub.automations.store.find(item.id)
    assert stored.chat == "new chat" and stored.lastSeen is None  # the old chat's message ids mean nothing there


async def test_a_run_that_is_not_moved_still_advances(hub, harness):
    item = hub.automations.watch("@x", instructions="tell me", report_to="c")
    hub.automations.store.find(item.id).lastSeen = 100
    harness.telegram.messages = [{"id": 101, "from": "x", "text": "hi"}]
    before = hub.automations.store.find(item.id).nextRun
    harness.turns.reply = lambda key, text: "NOTHING"
    hub.automations.tick()
    await hub.automations.wait_idle()
    stored = hub.automations.store.find(item.id)
    assert stored.lastSeen == 101 and parse_iso(stored.nextRun) > parse_iso(before)


def test_automation_validation(hub):
    with pytest.raises(AutomationError):
        hub.automations.schedule("x", "y", report_to="c")
    with pytest.raises(AutomationError):
        hub.automations.schedule("x", "y", at=dt.datetime(2000, 1, 1, tzinfo=dt.UTC), report_to="c")
    with pytest.raises(AutomationError):
        hub.automations.watch("", report_to="c")
    with pytest.raises(AutomationError):
        hub.automations.watch("@x", report_to=None)
    item = hub.automations.watch("@x", report_to="c", every_minutes=99999)
    assert item.everyMinutes == 1440
    assert hub.automations.pause(item.id, True).paused
    with pytest.raises(AutomationError):
        hub.automations.update(item.id, title="")
    assert "Their instructions" in watch_prompt(item, 'A "chat"', [{"from": "x", "text": "y"}])


# ---------------------------------------------------------------- agents

def test_agent_store_and_persona(hub):
    a = hub.agents.create("Translator", "Translate between Uzbek and English. Be brief.", "fast")
    b = hub.agents.create("Researcher", "Find sources.")
    assert hub.agents.find("translator") is a and hub.agents.find(str(b.id)) is b and hub.agents.find("#1") is a
    assert a.session_key.startswith(f"custom-agent-{a.id}-") and a.chat_key.startswith(f"agent-{a.id}-")
    assert a.work_folder == "~/work/agents/translator" and a.lane == "fast"
    prompt = a.prompt("hello", "Researcher", [a, b])
    assert prompt.startswith('You are "Translator"') and "Researcher (Find sources)" in prompt
    assert prompt.endswith("Researcher asks you:\nhello")
    assert a.json()["avatar"]["palette"] == a.id % 12
    with pytest.raises(AutomationError):
        hub.agents.create("translator", "dup")
    with pytest.raises(AutomationError):
        hub.agents.create("X", "y", "turbo")
    hub.agents.update("Translator", speed="auto")
    assert hub.agents.find("Translator").speed is None


async def test_ask_agent_and_limits(hub, harness):
    a = hub.agents.create("Translator", "Translate.")
    harness.turns.reply = lambda key, text: "Salom!"
    answer = await hub.agents.ask("Translator", "Say hello in Uzbek", caller="The user's main assistant",
                                  session_key="telegram-chat-local-1", chat="local-1")
    assert answer == {"agent": "Translator", "id": a.id, "answer": "Salom!"}
    assert harness.turns.detached[0]["key"] == a.session_key
    with pytest.raises(AutomationError):
        await hub.agents.ask("Translator", "hi", session_key=a.session_key)  # asking itself
    with pytest.raises(AutomationError):
        await hub.agents.ask_many([{"agent": "Translator", "message": "x"}] * 6)
    result = await hub.agents.ask_many([{"agent": "Translator", "message": "x"}, {"agent": "Nobody", "message": "y"}])
    assert result[0]["answer"] == "Salom!" and "error" in result[1]


async def test_removing_an_agent_cleans_up(hub):
    a = hub.agents.create("Watcher", "Watch.")
    hub.automations.watch("@x", report_to="c", agent=a.id)
    hub.loops.start("c", "job", 600, agent=a.id)
    hub.hooks.create("message_received", instructions="note it", agent=a.id, report_to="c")
    hub.agents.remove("Watcher")
    assert hub.automations.all == [] and hub.loops.store.items == [] and hub.hooks.all == []


# ---------------------------------------------------------------- background tasks and delegation

async def test_background_task_reports(hub, harness):
    harness.turns.reply = lambda key, text: "Deployed to https://example.org"
    task = hub.tasks.start("Deploy", "Deploy the bot", chat="local-1")
    await hub.tasks.wait_idle()
    run = harness.turns.detached[0]
    assert run["key"].startswith(f"background-task-{task.id}-") and 'Task "Deploy"' in run["text"]
    assert hub.tasks.store.find(task.id).status == "finished"
    assert "Deploy" in harness.delivered[-1].text and "example.org" in harness.delivered[-1].text
    with pytest.raises(AutomationError):
        hub.tasks.start("x", "y", chat="c", session_key=run["key"])


async def test_background_task_failure_and_limit(hub, harness):
    def fail(key, text):
        raise RuntimeError("compiler exploded")
    harness.turns.reply = fail
    task = hub.tasks.start("Build", "Build it", chat="c")
    await hub.tasks.wait_idle()
    assert hub.tasks.store.find(task.id).status == "failed" and "compiler exploded" in harness.delivered[-1].text
    harness.turns.delay = 0.3
    harness.turns.reply = lambda key, text: "ok"
    for i in range(3):
        hub.tasks.start(f"t{i}", "p", chat="c")
    with pytest.raises(AutomationError):
        hub.tasks.start("t4", "p", chat="c")
    for task_id in [t.id for t in hub.tasks.running()]:
        assert hub.tasks.stop(task_id)
    await hub.tasks.wait_idle()


async def test_delegation_wakes_the_caller(hub, harness):
    hub.agents.create("Researcher", "Find sources.")

    def reply(key, text):
        return "Found 3 hotels." if key.startswith("custom-agent-") else "Here are 3 hotels for you."
    harness.turns.reply = reply
    task = hub.tasks.delegate("Researcher", "Find hotels in Lisbon", title="Hotels", wake=True, chat="local-1",
                              session_key="telegram-chat-local-1", caller="The user's main assistant")
    await hub.tasks.wait_idle()
    run = harness.turns.detached[0]
    assert run["key"].startswith("custom-agent-") and "This job was delegated to you" in run["text"]
    wake = harness.turns.messages[0]
    assert wake["chat"] == "local-1" and "Found 3 hotels." in wake["text"] and "NO_REPLY" in wake["text"]
    assert harness.delivered[-1].text == "Here are 3 hotels for you."
    assert hub.tasks.store.find(task.id).status == "finished"


async def test_interrupted_tasks_resume(harness):
    first = automation.AutomationHub(harness)
    first.tasks._launch = lambda task: None  # simulate Dictator quitting while it runs
    task = first.tasks.start("Long", "work", chat="c")
    second = automation.AutomationHub(harness)
    harness.turns.reply = lambda key, text: "done after restart"
    second.tasks.resume_interrupted()
    await second.tasks.wait_idle()
    stored = second.tasks.store.find(task.id)
    assert stored.status == "finished" and stored.attempts == 2
    assert "interrupted by a restart" in harness.turns.detached[0]["text"]


# ---------------------------------------------------------------- groups

async def test_group_answers_and_summary(hub, harness):
    hub.agents.create("Lead", "Lead the trip planning.")
    hub.agents.create("Budget", "Watch the budget.")
    group = hub.groups.create("Trip", ["Lead", "Budget"], summary=True)
    harness.turns.reply = lambda key, text: "Combined plan" if "Combine" in text else (
        "Under $1000" if text.startswith('You are "Budget"') else "Go in May")
    answers = await hub.groups.answer(group.id, "Plan our trip")
    assert [a["text"] for a in answers] == ["Go in May", "Under $1000", "Combined plan"] and answers[-1]["summary"]
    harness.turns.reply = lambda key, text: "NO_REPLY" if text.startswith('You are "Budget"') else "Only me"
    assert [a["text"] for a in await hub.groups.answer("Trip", "Lead, what now?")] == ["Only me"]
    with pytest.raises(AutomationError):
        hub.groups.create("Empty", [])


# ---------------------------------------------------------------- hooks and chat ties

async def test_same_message_id_in_two_accounts_reaches_both_batches(hub, harness):
    hook = hub.hooks.create("message_received", instructions="Report", report_to="local-1")
    targeted = hub.hooks.create("message_received", instructions="Report", chats=["22:555"], report_to="local-1")
    legacy = hub.hooks.create("message_received", instructions="Report", chats=["555"], report_to="local-1")
    for account in ("11", "22"):
        assert hub.hooks.emit("message_received", account=account, primary=account == "11", chat="555",
                              private=True, messages=[{"id": 7, "text": account}]) == 2
    assert set(hub.hooks._batches) == {(hook.id, "11:555"), (hook.id, "22:555"),
                                       (legacy.id, "11:555"), (targeted.id, "22:555")}
    await hub.hooks.stop()


async def test_hook_batches_screens_and_reports(hub, harness, monkeypatch):
    monkeypatch.setattr(hooks_mod, "COALESCE", 0.05)
    hook = hub.hooks.create("message_received", instructions="Tell me when my landlord writes", chats=["555"],
                            report_to="local-1")
    harness.components["llm"].answer = lambda m: "RUN"
    harness.turns.reply = lambda key, text: "Your landlord asked about rent."
    assert hub.hooks.emit("message_received", chat="555", title="Landlord",
                          messages=[{"id": 1, "from": "Landlord", "text": "Rent?"}]) == 1
    assert hub.hooks.emit("message_received", chat="555", title="Landlord",
                          messages=[{"id": 1, "from": "Landlord", "text": "Rent?"}]) == 0  # duplicate id
    hub.hooks.emit("message_received", chat="555", title="Landlord", messages=[{"id": 2, "text": "Hello?"}])
    await asyncio.sleep(0.1)
    await hub.hooks.wait_idle()
    run = harness.turns.detached[0]
    assert run["key"].startswith(f"hook-{hook.id}-") and "Rent?" in run["text"] and "Hello?" in run["text"]
    assert harness.delivered[-1].text.endswith("Your landlord asked about rent.")
    assert hub.hooks.store.find(hook.id).runs == 1
    assert hub.hooks.emit("message_received", chat="999", messages=[{"id": 3, "text": "x"}]) == 0
    harness.components["llm"].answer = lambda m: "SKIP"
    hub.hooks.emit("message_received", chat="555", messages=[{"id": 4, "text": "spam"}])
    await asyncio.sleep(0.1)
    await hub.hooks.wait_idle()
    assert len(harness.turns.detached) == 1


async def test_hook_runs_one_batch_at_a_time_and_keeps_the_follow_ups_retry(hub, harness, monkeypatch):
    monkeypatch.setattr(hooks_mod, "COALESCE", 0.05)
    hook = hub.hooks.create("message_received", instructions="Tell me what they want", chats=["555"],
                            report_to="local-1")
    harness.components["llm"].answer = lambda m: "RUN"
    active, peak, texts = 0, 0, []

    async def run_detached(session_key, text, *, model="hermes-agent", chat=None):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        texts.append(text)
        try:
            await asyncio.sleep(0.3)                      # the agent takes longer than the coalescing window
            if len(texts) == 2:
                raise ConnectionError("the agent isn't running")
            return "NOTHING"
        finally:
            active -= 1
    harness.turns.run_detached = run_detached
    hub.hooks.emit("message_received", chat="555", title="X", messages=[{"id": 1, "text": "first"}])
    await asyncio.sleep(0.15)                             # the first batch is running now
    hub.hooks.emit("message_received", chat="555", title="X", messages=[{"id": 2, "text": "second"}])
    await asyncio.sleep(1.0)
    await hub.hooks.wait_idle()
    slot = (hook.id, "555")
    try:
        assert peak == 1                                  # never two runs for the same hook and chat
        assert len(texts) == 2 and "second" not in texts[0] and "second" in texts[1]
        waiting = hub.hooks._batches[slot]                # the follow-up failed: kept for its retry, not lost
        assert [m["id"] for m in waiting.messages] == [2] and waiting.attempts == 1
        assert slot in hub.hooks._timers
    finally:
        if slot in hub.hooks._timers:
            hub.hooks._timers.pop(slot).cancel()


async def test_transform_hook_rewrites_or_keeps_text(hub, harness):
    hub.hooks.create("before_send", instructions="Fix grammar.")
    harness.components["llm"].answer = lambda m: "Hello, how are you?"
    assert await hub.hooks.transform("before_send", "helo how r u", chat="1") == "Hello, how are you?"
    system = harness.components["llm"].calls[-1]["messages"][0]["content"]
    assert system.startswith("What to do:\nFix grammar.") and "Never answer the message" in system

    async def slow(*a, **k):
        raise TimeoutError
    harness.components["llm"].complete = slow
    assert await hub.hooks.transform("before_send", "keep me", chat="1") == "keep me"


def test_chat_ties(hub):
    a = hub.agents.create("Oleg", "Help in chats.")
    hook, added = hub.hooks.add_to_chat(a.id, "-100123", "local-1")
    assert added and hook.title == hooks_mod.CHAT_AGENT_TITLE and hook.chats == ["-100123"]
    again, added2 = hub.hooks.add_to_chat(a.id, "-100456", "local-1")
    assert added2 and again.id == hook.id and again.chats == ["-100123", "-100456"]
    assert hub.hooks.is_in_chat(a.id, "-100456")
    with pytest.raises(AutomationError):
        hub.hooks.add_to_chat(a.id, "@group", "local-1")
    assert hub.hooks.remove_from_chat(a.id, "-100123") == 1
    assert hub.hooks.store.find(hook.id).chats == ["-100456"]


def test_poll_transform_acceptance():
    original = '{"kind":"poll","question":"Lunch?","options":["Yes","No"],"question_max":20,"option_max":10}'
    ok = hooks_mod.accept('{"question":"Lunch today?","options":["Yes!","No"]}', original, "before_poll_send")
    assert ok and '"Lunch today?"' in ok
    assert hooks_mod.accept('{"question":"Q","options":["only one"]}', original, "before_poll_send") is None


# ---------------------------------------------------------------- missions

async def test_mission_follow_up_wakes_the_agent(hub, harness):
    m = hub.missions.create("Lisbon hotel", "3 quotes for 12-15 May", chat="local-1", kind="booking")
    hub.missions.contact(m.id, "Hotel Sol", channel="email", address="sol@example.org", contacted=True,
                         follow_up_minutes=60)
    assert hub.missions.due() == []
    contacts = m.contact_objs()
    contacts[0].followUpAt = "2000-01-01T00:00:00Z"
    m.set_contacts(contacts)
    harness.turns.reply = lambda key, text: "Hotel Sol replied with 120€/night."
    hub.missions.tick()
    await hub.missions.wait_idle()
    run = harness.turns.detached[0]
    assert run["key"].startswith(f"mission-{m.id}-") and "Follow-up due for Hotel Sol (contacted)" in run["text"]
    assert "Show every message to a contact" in run["text"]
    assert harness.delivered[-1].text == "🎯 **Lisbon hotel**\n\nHotel Sol replied with 120€/night."
    assert hub.missions.find(m.id).contact_objs()[0].followUps == 1
    assert hub.missions.find(m.id).json()["safety"]
    hub.missions.update(m.id, status="done", note="Booked")
    assert hub.missions.list("open") == []
    with pytest.raises(AutomationError):
        hub.missions.contact(m.id, "X", status="weird")
    assert hub.chat_for_session(f"mission-{m.id}-123") == "local-1"


async def test_schedule_monitor_tracks_only_its_own_telegram_session(hub, harness):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from dictator.api.turns import Turns
    from dictator.contracts import AgentEvent, ToolContext
    from dictator.telegram.service import TelegramToolService

    harness.components["automation"] = hub
    job = hub.automations.schedule("Stock", "check stock", in_minutes=0, every_minutes=5, report_to="local-1")
    feed = hub.runner.monitor_feed
    key = "automation", job.id
    gate = SimpleNamespace(run=AsyncMock(return_value={
        "messages": [{"text": "Catalog", "buttons": [["Stock"]]}], "chat": {"username": "@sample_bot"}}))
    service = TelegramToolService(harness, gate)

    class Link:
        async def stream(self, *, session_key, **kwargs):
            assert feed.snapshot(key)[0] == 1
            yield AgentEvent("tool", {"tool": "telegram", "status": "running"})
            await service.call("read_messages", {"chat": "@unrelated"}, ToolContext(session_key="local-1"))
            assert not feed.snapshot(key)[2]
            await service.call("read_messages", {"chat": "@sample_bot"}, ToolContext(session_key=session_key))
            yield AgentEvent("tool", {"tool": "telegram", "status": "completed"})
            yield AgentEvent("delta", text="NO_REPLY")

    harness.turns = Turns(harness, Link())
    hub.automations.tick()
    await hub.automations.wait_idle()
    active, events, preview = feed.snapshot(key)
    assert active == 0 and not feed.sessions
    assert ("tool", "telegram", "completed") in [e[1:] for e in events]
    assert preview[1:] == ("@sample_bot", "@sample_bot", "Catalog", (("Stock",),))
    assert not any("@unrelated" in e for e in events)
