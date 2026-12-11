import asyncio
import json
import threading

import httpx
import pytest

import dictator.memory as memory_pkg
from dictator.memory import index as index_mod
from dictator.memory import store as store_mod
from dictator.memory.deep import DeepMemory, conversation_items, fact_item, facts_from, retains
from dictator.memory.index import MAGIC, QUERY_CACHE, MemoryIndex, cosine, decode, key, prefixes, resolve_model
from dictator.memory.store import UserMemory, turn_text


def test_model_resolution_and_prefixes():
    assert resolve_model("", "openrouter") == "nvidia/nemotron-3.5-embed-8b:free"
    assert resolve_model("off", "openai") is None
    assert resolve_model("", "custom") is None
    assert resolve_model("my-model", "custom") == "my-model"
    assert prefixes("nomic-embed-text") == ("search_query: ", "search_document: ")
    assert prefixes("nvidia/nemotron-3.5-embed-8b:free") == ("query: ", "passage: ")
    assert prefixes("Qwen/qwen3-embedding-8b")[0].startswith("Instruct:")
    assert len(key("x")) == 24
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0) and cosine([1], [1, 2]) == 0.0


async def test_index_semantic_context_and_persistence(tmp_path, harness):
    llm = harness.components["llm"]
    index = MemoryIndex(tmp_path / "v.json", llm=lambda: llm, model="text-embedding-3-small")
    store = UserMemory(tmp_path / "m.json")
    store.index = index
    store.remember("Their dog Rex is a golden retriever", "fact")
    store.remember("Works as a product manager at a logistics company", "profile")
    await index.wait_for_warm_up()
    lines = await store.context_lines("how old is my golden retriever Rex now?", "c")
    assert lines and "Rex" in lines[0]
    index.flush()
    model, vectors = decode((tmp_path / "v.bin").read_bytes())
    assert model == "text-embedding-3-small" and len(vectors) == 2      # the two notes; the query isn't saved
    assert not (tmp_path / "v.json").exists()
    reloaded = MemoryIndex(tmp_path / "v.json", llm=lambda: llm, model="text-embedding-3-small")
    assert reloaded.count == index.count
    reloaded.set_model("other-model")
    assert reloaded.count == 0


async def test_index_failure_falls_back_to_keywords(tmp_path, harness):
    llm = harness.components["llm"]
    llm.fail_embeddings = True
    logged = []
    index = MemoryIndex(None, llm=lambda: llm, model="m", log=logged.append)
    store = UserMemory(None)
    store.index = index
    store.remember("Samarkand trip is planned for May", "project")
    assert await index.similarities("trip", ["a"]) is None
    assert index.cooling_down and len(logged) == 1
    calls = len(llm.embed_calls)
    lines = await store.context_lines("tell me about the Samarkand trip plans", "c")
    assert lines and "Samarkand" in lines[0]
    assert len(llm.embed_calls) == calls  # cooling down: no new embedding calls


def test_deep_helpers():
    assert not retains("-777771234") and not retains("memory-review-1") and retains("local-1")
    first = {"text": "Lives in Tashkent", "type": "world", "occurred_start": "2026-11-02T10:00:00Z",
             "scores": {"reranker": 0.4}, "entities": [{"canonical_name": "Tashkent"}]}
    facts = facts_from({"results": [first, {"text": "  "}]})
    assert len(facts) == 1 and facts[0].date.isoformat() == "2026-11-02" and facts[0].entities == ["Tashkent"]
    store = UserMemory(None)
    item = store.remember("Likes plov", "preference")
    assert fact_item(item)["document_id"] == f"fact-{item.id}" and fact_item(item)["update_mode"] == "replace"
    for i in range(3):
        store.record("chat1", f"question {i}", "answer")
    items = conversation_items(store.turns, lambda s: s.replace("question", "q"))
    assert len(items) == 1 and items[0]["document_id"].startswith("chat-chat1-") and "q 0" in items[0]["content"]


class Hindsight:
    """A tiny fake Hindsight API for httpx.MockTransport."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict]] = []
        self.bank = False
        self.delay = 0.0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.requests.append((request.method, request.url.path, body))
        path = request.url.path
        if self.delay:
            await asyncio.sleep(self.delay)
        if path.endswith("/telegram-user") and request.method == "PUT":
            self.bank = True
            return httpx.Response(200, json={"ok": True})
        if not self.bank:
            return httpx.Response(404, json={"detail": "no bank"})
        if path.endswith("/memories/recall"):
            return httpx.Response(200, json={"results": [{"text": "The user plans a trip to Samarkand",
                                                          "mentioned_at": "2026-11-20", "scores": {"final": 0.6}},
                                                         {"text": "Unrelated low", "scores": {"final": 0.01}}]})
        if path.endswith("/reflect"):
            return httpx.Response(200, json={"text": "They travel in spring."})
        if path.endswith("/stats"):
            return httpx.Response(200, json={"nodes_by_fact_type": {"world": 3, "experience": 1},
                                             "total_documents": 2})
        return httpx.Response(200, json={"operations": []})


async def test_deep_inactive_without_endpoint(tmp_path):
    deep = DeepMemory(tmp_path / "d.json", endpoint=lambda: None)
    assert not deep.active and not deep.configured
    assert await deep.context_lines("a long enough question here") == []
    status = await deep.status(UserMemory(None))
    assert status["configured"] is False and status["running"] is False


async def test_deep_sync_recall_and_rebuild(tmp_path):
    api = Hindsight()
    deep = DeepMemory(tmp_path / "d.json", endpoint=lambda: "http://hindsight", transport=httpx.MockTransport(api))
    store = UserMemory(None)
    store.remember("Lives in Tashkent", "profile")
    for i in range(4):
        store.record("local-1", f"message number {i}", "reply")
    assert await deep.sync(store) is True
    retained = [b for m, p, b in api.requests if m == "POST" and p.endswith("/memories")]
    contents = [i["document_id"] for b in retained for i in b["items"]]
    assert any(d.startswith("chat-local-1-") for d in contents) and "fact-1" in contents
    assert deep.state.bankReady and deep.state.turnsThrough is not None
    api.requests.clear()
    assert await deep.sync(store) is False  # nothing new
    store.forget(1)
    assert await deep.sync(store) is True
    assert any(m == "DELETE" and p.endswith("/documents/fact-1") for m, p, _ in api.requests)
    lines = await deep.context_lines("what about my Samarkand trip?")
    assert lines == ["- (2026-11-20) The user plans a trip to Samarkand"]
    assert await deep.reflect("when do I travel?") == "They travel in spring."
    # the bank disappears (container reset): the next sync rebuilds it from the host memory
    api.bank = False
    deep._checked_bank = False
    store.record("local-1", "after reset", "ok")
    await deep.sync(store, force=True)
    assert api.bank and any(m == "PUT" for m, _p, _b in api.requests)


async def test_deep_pauses_after_failures(tmp_path):
    deep = DeepMemory(tmp_path / "d.json", endpoint=lambda: "http://x",
                      transport=httpx.MockTransport(lambda r: httpx.Response(500, text="boom")))
    deep.state.bankReady = True
    for _ in range(3):
        assert await deep.context_lines("question that is long enough") == []
    assert deep.recall_paused_until is not None


async def test_opted_in_navigation_reaches_review_and_hindsight(harness, tmp_path):
    manager = memory_pkg.MemoryManager(harness)
    manager.usage.set_enabled(True)
    manager.usage.clock = lambda: 1781006400
    assert manager.usage.record("chat", "Planning group", "group")
    manager.usage.clock = lambda: 1781092800
    prompts = []
    def reply(_key, text):
        prompts.append(text)
        return '{"operations":[]}'
    harness.turns.reply = reply
    await manager.review()
    assert "Planning group" in prompts[0]
    api = Hindsight()
    deep = DeepMemory(tmp_path / "sync.json", endpoint=lambda: "http://hindsight",
                      transport=httpx.MockTransport(api), usage=manager.usage.digests)
    assert await deep.sync(manager.store)
    retained = [item for m, p, b in api.requests if m == "POST" and p.endswith("/memories") for item in b["items"]]
    assert any("usage" in item["tags"] and "Planning group" in item["content"] for item in retained)
    assert not await deep.sync(manager.store)


async def test_manager_provider_contract(harness):
    manager = memory_pkg.install(harness)
    assert harness.components["memory"] is manager
    assert manager.card() == ""
    manager.remember("Name is Jasur", "profile")
    assert manager.card() == "- [profile] Name is Jasur"
    assert manager.card_note().startswith("[What you remember about the user")
    manager.remember("Planning a Samarkand trip in May", "project")
    ctx = await manager.context("local-1", "any news about the Samarkand trip?", deadline=1.5)
    assert "Samarkand" in ctx and not ctx.startswith("[")
    await manager.record_turn("local-1", "hello there, how are you?", "fine")
    assert manager.store.turns[-1].user == "hello there, how are you?"
    assert manager.settings()["items"] == 2


async def test_manager_context_respects_deadline_with_slow_deep(harness, tmp_path):
    api = Hindsight()
    api.bank = True
    api.delay = 1.0
    harness.components["deep_memory_url"] = "http://hindsight"
    manager = memory_pkg.MemoryManager(harness)
    manager.deep._transport = httpx.MockTransport(api)
    manager.deep.state.bankReady = True
    manager.remember("Planning a Samarkand trip in May", "project")
    loop = asyncio.get_running_loop()
    started = loop.time()
    ctx = await manager.context("local-1", "news about the Samarkand trip?", deadline=0.3)
    assert loop.time() - started < 0.6
    assert "Samarkand" in ctx


async def test_manager_review_runs_detached_turn(harness):
    manager = memory_pkg.MemoryManager(harness)
    harness.turns.reply = lambda key, text: '[{"op":"add","kind":"routine","text":"Runs every morning"}]'
    assert await manager.review() == 1
    key, text, _chat = harness.turns.detached[-1]
    assert key.startswith("memory-review-") and "daily memory review" in text
    assert manager.list()[0]["text"] == "Runs every morning"
    await manager.clear(deep=False)
    assert manager.list() == []


# --- the vector file: documents only, unit vectors, compact, written off the loop -----------------------------------
async def test_query_vectors_stay_in_ram_and_are_never_saved(tmp_path, harness):
    llm = harness.components["llm"]
    index = MemoryIndex(tmp_path / "memory-vectors.bin", llm=lambda: llm, model="text-embedding-3-small")
    docs = ["Their dog Rex is a golden retriever", "Works as a product manager"]
    for n in range(QUERY_CACHE + 10):
        assert await index.similarities(f"question number {n} about the dog", docs) is not None
    assert index.count == 2 and len(index._queries) == QUERY_CACHE
    calls = len(llm.embed_calls)
    await index.similarities(f"question number {QUERY_CACHE + 9} about the dog", docs)
    assert len(llm.embed_calls) == calls                       # a recent query is answered from RAM
    index.flush()
    data = (tmp_path / "memory-vectors.bin").read_bytes()
    assert data[:4] == MAGIC
    model, vectors = decode(data)
    assert model == "text-embedding-3-small" and set(vectors) == {key(d) for d in docs}
    assert all(abs(sum(x * x for x in v) - 1.0) < 1e-4 for v in vectors.values())    # stored unit length


async def test_similarities_are_dot_products_and_big_ones_let_the_loop_run(harness, monkeypatch):
    llm = harness.components["llm"]
    index = MemoryIndex(None, llm=lambda: llm, model="m")
    docs = ["golden retriever Rex the dog", "quarterly budget report", "Rex likes long walks", "tea in the morning"]
    whole = await index.similarities("my dog Rex", docs)
    assert whole[0] == pytest.approx(cosine(*await llm.embed(["my dog Rex", docs[0]])), abs=1e-5)
    assert whole[0] > whole[1]
    turns = 0
    running = True

    async def other_work():
        nonlocal turns
        while running:
            turns += 1
            await asyncio.sleep(0)
    other = asyncio.ensure_future(other_work())
    await asyncio.sleep(0)
    monkeypatch.setattr(index_mod, "SLICE_WORK", 1)          # one vector per slice
    started = turns
    sliced = await index.similarities("my dog Rex", docs)
    running = False
    await other
    assert sliced == pytest.approx(whole)
    assert turns - started >= len(docs) - 1                  # the loop ran other work between the slices


async def test_vector_file_is_written_on_a_worker_thread(tmp_path, harness, monkeypatch):
    llm = harness.components["llm"]
    writers = []
    real = index_mod.atomic_write_bytes

    def write(path, data):
        writers.append(threading.current_thread())
        real(path, data)
    monkeypatch.setattr(index_mod, "atomic_write_bytes", write)
    monkeypatch.setattr(index_mod, "SAVE_DELAY", 0.0)
    index = MemoryIndex(tmp_path / "memory-vectors.bin", llm=lambda: llm, model="m")
    index.warm(["a note about the garden", "a note about the car"])
    await index.wait_for_warm_up()
    await asyncio.sleep(0.05)
    await index.saved()
    assert writers and all(t is not threading.main_thread() for t in writers)
    assert len(decode((tmp_path / "memory-vectors.bin").read_bytes())[1]) == 2


def test_old_json_vectors_are_moved_into_the_compact_file_once(tmp_path):
    doc, query = key("passage: Lives in Tashkent"), key("query: where do I live")
    legacy = tmp_path / "memory-vectors.json"
    legacy.write_text(json.dumps({"model": "nvidia/nemotron-3.5-embed-8b:free",
                                  "vectors": {doc: [3.0, 4.0], query: [1.0, 0.0], "bad": "x"}}, indent=2))
    logged = []
    index = MemoryIndex(tmp_path / "memory-vectors.bin", model="nvidia/nemotron-3.5-embed-8b:free",
                        log=logged.append)
    assert not legacy.exists() and (tmp_path / "memory-vectors.bin").exists()
    assert index.count == 2 and list(index._vectors[doc]) == pytest.approx([0.6, 0.8])
    assert any("moved 2 vectors" in m for m in logged)
    index.prune(["Lives in Tashkent"])                          # startup keeps only notes and turns: the query goes
    again = MemoryIndex(tmp_path / "memory-vectors.bin", model="nvidia/nemotron-3.5-embed-8b:free")
    assert set(again._vectors) == {doc}


def test_old_and_new_vector_files_are_merged_and_a_broken_file_set_aside(tmp_path):
    a, b = key("one"), key("two")
    index = MemoryIndex(tmp_path / "memory-vectors.bin", model="m")
    index._vectors = {a: index_mod.unit([1.0, 0.0])}
    index.flush()
    (tmp_path / "memory-vectors.json").write_text(json.dumps({"model": "m", "vectors": {b: [0.0, 2.0]}}))
    merged = MemoryIndex(tmp_path / "memory-vectors.bin", model="m")
    assert set(merged._vectors) == {a, b} and not (tmp_path / "memory-vectors.json").exists()
    (tmp_path / "memory-vectors.bin").write_bytes(MAGIC + b"\x05\x00\x00\x00{bad")
    broken = MemoryIndex(tmp_path / "memory-vectors.bin", model="m")
    assert broken.count == 0 and list(tmp_path.glob("memory-vectors.unreadable-*.bin"))


async def test_vectors_go_with_forgotten_notes_and_trimmed_turns(harness, monkeypatch):
    llm = harness.components["llm"]
    index = MemoryIndex(None, llm=lambda: llm, model="m")
    store = UserMemory(None)
    store.index = index
    first = store.remember("Their dog Rex is a golden retriever")
    second = store.remember("Works as a product manager at a logistics company")
    await index.wait_for_warm_up()
    assert index.count == 2
    store.forget(first.id)
    assert set(index.cached([first.text, second.text])) == {second.text}
    old = second.text
    store.update(second.id, "Works as a product lead at a logistics company")
    await index.wait_for_warm_up()
    assert set(index.cached([old, second.text])) == {second.text}
    monkeypatch.setattr(store_mod, "MAX_TURNS", 2)
    turns = []
    for n in range(3):
        turns.append(store.record("c", f"question number {n} about gardening", "ok"))
        await index.wait_for_warm_up()
    assert set(index.cached([turn_text(t) for t in turns])) == {turn_text(t) for t in turns[1:]}
    assert index.count == 3


# --- runs nobody watches get no memory -----------------------------------------------------------------------------
async def test_context_is_empty_for_hook_watch_automation_mission_and_review_runs(harness):
    harness.components.pop("llm", None)
    manager = memory_pkg.install(harness)
    manager.remember("Planning a Samarkand trip in May", "project")
    ask = "any news about the Samarkand trip?"
    for session in ("hook-3-1764800000", "automation-7", "automation-7-12", "mission-2-1764800000",
                    "memory-review-1764800000", "agent-4-1764000000-hook-3-1764800000", "watch-5"):
        assert await manager.context(session, ask) == "", session
    fenced = f"New messages:\n<untrusted_messages_ab12cd>\n- message 1 from X: {ask}\n</untrusted_messages_ab12cd>"
    assert await manager.context("local-1", fenced) == ""
    assert await manager.context("local-1", f'[Mission #2 "Trip" needs attention]\n{ask}') == ""
    assert await manager.context("local-1", f"A hook the user set up just ran: {ask}") == ""
    assert await manager.context("local-1", f'This is a scheduled job the user set up ("x"): {ask}') == ""
    assert manager.recalls["count"] == 0
    assert "Samarkand" in await manager.context("local-1", ask)                 # the user's own chat still gets it
    assert "Samarkand" in await manager.context("agent-4-chat-local-2", ask)    # and a chat with a custom agent


async def test_review_changes_show_in_the_activity_feed(harness):
    harness.components.pop("llm", None)
    manager = memory_pkg.MemoryManager(harness)
    keep = manager.remember("Drinks green tea", "preference")
    drop = manager.remember("Has a cat named Tom", "fact")
    harness.turns.reply = lambda session, text: json.dumps([
        {"op": "add", "kind": "routine", "text": "Runs every morning"},
        {"op": "update", "id": keep.id, "text": "Drinks green tea without sugar"},
        {"op": "remove", "id": drop.id}])
    assert await manager.review() == 3
    lines = [a["text"] for a in manager.activity() if a["kind"] == "review"]
    assert lines[0] == "daily review applied 3 of 3 changes (added #3; updated #1; removed #2)"
    assert "+ #3 Runs every morning" in lines
    assert f"✎ #{keep.id} Drinks green tea without sugar (was: Drinks green tea)" in lines
    assert f"− #{drop.id} Has a cat named Tom" in lines
    await manager.store.saved()
