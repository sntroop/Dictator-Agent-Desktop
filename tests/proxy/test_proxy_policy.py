from __future__ import annotations

import json
from datetime import datetime

from dictator.proxy import policy, providers, responses
from dictator.proxy.redact import Redactor


def decide(p: policy.LLMPolicy, body: dict, path: str = "/llm/v1/chat/completions", method: str = "POST",
           efforts=lambda m: None) -> tuple[policy.Decision, dict]:
    d = p.decide(path, method, json.dumps(body).encode(), efforts)
    return d, (json.loads(d.body) if d.forward and d.body else {})


def make(provider: str = "openrouter", **kw) -> policy.LLMPolicy:
    lanes = {"fast": policy.LaneRoute("fast/model", "low"), "deep": policy.LaneRoute("main/model", "high")}
    return policy.LLMPolicy(default_model="main/model", allowed_models=kw.pop("allowed", []), max_tokens=16384,
                            provider=provider, lanes=lanes, **kw)


def test_paths():
    p = make()
    assert p.decide("/llm/api/tags", "GET", b"").status == 404
    assert p.decide("/llm/v1/props", "GET", b"").status == 404
    assert p.decide("/llm/v1/files", "POST", b"{}").status == 403
    assert p.decide("/llm/v1/models/../x", "GET", b"").status == 404
    d = p.decide("/llm/v1/models", "GET", b"")
    assert d.forward and d.path == "models"
    assert p.decide("/llm/v1/embeddings", "POST", b'{"input":"x"}').forward
    chatgpt = make("chatgpt")
    assert chatgpt.decide("/llm/v1/embeddings", "POST", b"{}").status == 403
    assert chatgpt.decide("/llm/v1/models", "GET", b"").forward


def test_model_rewrite_lanes_and_cap():
    d, obj = decide(make(), {"model": "other/x", "max_tokens": 50000})
    assert obj["model"] == "main/model" and d.rewritten_model == "other/x" and obj["max_tokens"] == 16384
    d, obj = decide(make(), {"model": "harness-fast"})
    assert obj["model"] == "fast/model" and obj["reasoning"] == {"effort": "low"} and obj["max_tokens"] == 16384
    d, obj = decide(make(), {"model": "harness-deep", "max_completion_tokens": 100})
    assert obj["model"] == "main/model" and "max_tokens" not in obj and obj["max_completion_tokens"] == 100
    _, obj = decide(make(allowed=["ok/x"]), {"model": "ok/x"})
    assert obj["model"] == "ok/x"


def test_openai_completion_tokens_and_effort():
    p = policy.LLMPolicy("gpt-5", [], 16384, effort="xhigh", provider="openai")
    _, obj = decide(p, {"model": "gpt-5", "max_tokens": 10}, efforts=lambda m: providers.effort_table("openai", m))
    assert "max_tokens" not in obj and obj["max_completion_tokens"] == 10
    assert obj["reasoning_effort"] == "high"  # xhigh -> nearest supported


def test_custom_terra_effort_reaches_responses():
    from dictator.proxy.responses import request_from_chat

    model = "gpt-6.1-terra"
    for level in ("", "low", "medium", "high"):
        p = policy.LLMPolicy(model, [], 16384, effort=level, provider="custom")
        _, obj = decide(p, {"model": model}, efforts=lambda m: providers.effort_table("custom", m))
        assert request_from_chat(obj).get("reasoning", {}).get("effort") == (level or None)


def test_openrouter_disabled_reasoning_and_anthropic_budget():
    p = make()
    _, obj = decide(p, {"model": "main/model", "reasoning_effort": "none"})
    assert "reasoning_effort" not in obj and obj["reasoning"] == {"effort": "low"}
    a = policy.LLMPolicy("claude-opus-4-6", [], 16384, effort="medium", provider="anthropic")
    _, obj = decide(a, {"model": "claude-opus-4-6", "temperature": 1},
                    efforts=lambda m: providers.effort_table("anthropic", m))
    assert obj["thinking"] == {"type": "enabled", "budget_tokens": 4000} and "temperature" not in obj
    _, obj = decide(policy.LLMPolicy("claude-sonnet-5-5", [], 16384, effort="high", provider="anthropic"),
                    {"model": "claude-sonnet-5-5"}, efforts=lambda m: providers.effort_table("anthropic", m))
    assert obj["output_config"] == {"effort": "high"}


def test_projection_and_stable_encoding():
    big = "x" * 3000
    messages = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": big},
        {"role": "tool", "tool_call_id": "b", "content": big},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "again"},
    ]
    _, obj = decide(make(), {"model": "main/model", "messages": messages, "dictator_fold_batches": [[1, 3, "stub"]]})
    assert obj["messages"][1] == {"role": "assistant", "content": "stub"} and len(obj["messages"]) == 4
    assert "dictator_fold_batches" not in obj
    _, obj = decide(make(), {"model": "main/model", "messages": messages})
    assert obj["messages"][3]["content"] == "[Identical full tool output above at call_id a.]"
    raw = policy.encode({"messages": [1], "b": 1, "a": 2, "tools": [3], "instructions": "i"})
    assert raw == b'{"tools":[3],"instructions":"i","a":2,"b":1,"messages":[1]}'


def test_usage_counter_and_rate_window(tmp_path):
    now = datetime(2026, 12, 2, 10)
    path = tmp_path / "usage.json"
    counter = policy.UsageCounter(path, now=lambda: now)
    assert [counter.consume() for _ in range(150)][-1] == 150      # counts only, never refuses
    assert json.loads(path.read_text()) == {"day": "2026-12-02", "count": 150}
    later = policy.UsageCounter(path, now=lambda: datetime(2026, 12, 3, 0, 1))
    assert later.consume() == 1
    t = [0.0]
    window = policy.RateWindow(2, 3600, clock=lambda: t[0])
    assert window.allow() and window.allow() and not window.allow()
    t[0] = 3601
    assert window.allow()
    assert policy.is_background_memory_call(b'{"model":"harness-fast","messages":[]}')
    assert not policy.is_background_memory_call(b'{"model":"harness-fast","tools":[]}')


def test_redactor_escaped_forms():
    r = Redactor(lambda: {"TOKEN": "ab/cd\"ef", "SHORT": "12345"})
    data = json.dumps({"a": "ab/cd\"ef", "b": "12345"}).encode()
    out, changed = r.redact_bytes(data)
    assert changed and b"[secret TOKEN]" in out and b"12345" in out
    escaped = b'{"a":"ab\\/cd\\"ef"}'
    assert b"[secret TOKEN]" in r.redact_bytes(escaped)[0]


def test_providers_headers_and_addresses():
    assert providers.PROVIDERS["anthropic"].headers("k")["x-api-key"] == "k"
    assert providers.PROVIDERS["openrouter"].headers("k")["X-Title"] == "Telegram Dictator"
    assert providers.provider("custom", "http://127.0.0.1:9/v1").headers("local") == {}
    assert providers.provider("openai", "http://x/v1").base_url == "http://x/v1"
    assert providers.custom_address("http://10.0.0.2:8000/v1/chat/completions") == "http://10.0.0.2:8000/v1"
    assert providers.custom_address("http://example.com/v1") is None
    assert providers.guess_provider("sk-ant-xx") == "anthropic"
    assert providers.resolve_effort("xhigh", providers.ModelEfforts.make(["low", "medium", "high"], "medium")) == "high"
    assert providers.resolve_effort("minimal", providers.ModelEfforts.make(["low", "high"], "low")) == "low"
    assert providers.pick_model(providers.PROVIDERS["ollama"], ["nomic-embed", "qwen3:8b"]) == "qwen3:8b"


# --- Responses bridge ---

def test_bridge_request_translation():
    chat = {"model": "gpt-6", "reasoning_effort": "high", "tool_choice": {"function": {"name": "b"}},
            "response_format": {"type": "json_object"},
            "tools": [{"function": {"name": "b", "parameters": {"type": "object"}}},
                      {"function": {"name": "a", "description": "A"}}],
            "messages": [{"role": "system", "content": "be nice"},
                         {"role": "user", "content": [{"type": "text", "text": "hi"},
                                                      {"type": "image_url", "image_url": {"url": "data:x"}}]},
                         {"role": "assistant", "content": "ok",
                          "tool_calls": [{"id": "c1", "function": {"name": "a", "arguments": "{}"}}]},
                         {"role": "tool", "tool_call_id": "c1", "content": "res"},
                         {"role": "system", "content": "later"}]}
    out = responses.request_from_chat(chat, {"verbosity": "low"})
    assert out["instructions"] == "be nice" and out["store"] is False and out["stream"] is True
    assert out["input"][0] == {"type": "message", "role": "user", "content": [
        {"type": "input_text", "text": "hi"}, {"type": "input_image", "image_url": "data:x"}]}
    assert out["input"][2]["type"] == "function_call" and out["input"][2]["namespace"] == "harness"
    assert out["input"][3] == {"type": "function_call_output", "call_id": "c1", "output": "res"}
    assert out["input"][4]["role"] == "system"
    names = [t["name"] for t in out["tools"][0]["tools"]]
    assert names == ["a", "b"] and out["tool_choice"] == {"type": "function", "name": "b"}
    assert out["reasoning"] == {"effort": "high"}
    assert out["text"] == {"format": {"type": "json_object"}, "verbosity": "low"}
    assert out["prompt_cache_key"].startswith("harness-") and len(out["prompt_cache_key"]) == 8 + 24


def _events(*events: dict) -> bytes:
    return b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)


def test_stream_translator_streaming_and_buffered():
    events = _events(
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.output_text.delta", "delta": "Hi"},
        {"type": "response.output_item.added", "item": {"type": "function_call", "id": "i1", "call_id": "c1",
                                                         "name": "tool"}},
        {"type": "response.function_call_arguments.delta", "item_id": "i1", "delta": '{"a":'},
        {"type": "response.output_item.done", "item": {"type": "function_call", "id": "i1", "arguments": '{"a":1}'}},
        {"type": "response.completed", "response": {"usage": {"input_tokens": 5, "output_tokens": 2,
                                                              "input_tokens_details": {"cached_tokens": 3}}}})
    t = responses.StreamTranslator(True, "m")
    out = t.feed(events[:40]) + t.feed(events[40:]) + t.finish()
    chunks = b"".join(v for k, v in out if k == "chunk").decode()
    assert out[0] == ("start", None)
    assert '"content":"Hi"' in chunks and '"arguments":"1}"' in chunks and chunks.endswith("data: [DONE]\n\n")
    assert '"finish_reason":"tool_calls"' in chunks and '"cached_tokens":3' in chunks
    b = responses.StreamTranslator(False, "m")
    out = b.feed(events) + b.finish()
    status, body = out[-1][1]
    obj = json.loads(body)
    assert status == 200 and obj["id"] == "resp_1"
    assert obj["choices"][0]["message"]["tool_calls"][0]["function"] == {"name": "tool", "arguments": '{"a":1}'}


def test_stream_translator_errors():
    t = responses.StreamTranslator(False, "m")
    out = t.feed(_events({"type": "response.failed", "response": {"error": {
        "code": "subscription_sharing_usage_limit_exceeded", "message": "x"}}})) + t.finish()
    status, body = out[-1][1]
    assert status == 429 and "usage limit" in json.loads(body)["error"]["message"]
    early = responses.StreamTranslator(False, "m")
    assert early.finish()[-1][1][0] == 502
    http = responses.StreamTranslator(False, "m")
    http.head(401)
    http.feed(b'{"error":{"message":"no"}}')
    status, body = http.finish()[-1][1]
    assert status == 401 and json.loads(body)["error"]["type"] == "chatgpt"
    assert responses.StreamTranslator.repair("skill_view", '{"name":" a/b c"}') == '{"name": "a/b"}'
    assert responses.StreamTranslator.repeats(b"ab" * 3000)
    assert not responses.StreamTranslator.repeats(__import__("os").urandom(4096))


def test_models_picked_for_chats_pass_like_the_default():
    p = policy.LLMPolicy("main/model", [], 16384, provider="openrouter", chat_models={"openai/gpt-5.5"})
    d = p.decide("/llm/v1/chat/completions", "POST", json.dumps({"model": "openai/gpt-5.5", "messages": []}).encode())
    assert json.loads(d.body)["model"] == "openai/gpt-5.5" and d.rewritten_model is None
    d = p.decide("/llm/v1/chat/completions", "POST", json.dumps({"model": "x/other", "messages": []}).encode())
    assert json.loads(d.body)["model"] == "main/model" and d.rewritten_model == "x/other"
