"""Model providers, auth headers and reasoning-effort tables (LLMProviders.swift, ModelEfforts.swift; study 02 §2)."""
from __future__ import annotations

import dataclasses
import ipaddress
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

LOCAL_KEY = "local"


@dataclass(frozen=True)
class Provider:
    id: str
    title: str
    base_url: str
    default_model: str = ""
    preferred: tuple[str, ...] = ()
    key_page: str = ""
    sign_in: bool = False
    is_local: bool = False
    is_custom: bool = False
    public_model_list: bool = False
    alternate_ports: tuple[int, ...] = field(default=())

    def headers(self, key: str | None) -> dict[str, str]:
        """LLMProvider.headers(key:)."""
        if (self.is_custom or self.is_local) and (not key or key == LOCAL_KEY):
            return {}
        if not key:
            return {}
        out = {"Authorization": f"Bearer {key}"}
        if self.id == "anthropic":
            out["x-api-key"] = key
            out["anthropic-version"] = "2023-06-01"
        elif self.id == "openrouter":
            out["HTTP-Referer"] = "https://telegram.org"
            out["X-Title"] = "Telegram Dictator"
        return out


PROVIDERS: dict[str, Provider] = {p.id: p for p in (
    Provider("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "anthropic/claude-sonnet-5.5",
             ("anthropic/claude-sonnet-5.5", "anthropic/claude-opus-5.5", "openai/gpt-5", "anthropic/claude-sonnet"),
             "https://openrouter.ai/keys"),
    Provider("anthropic", "Claude (Anthropic)", "https://api.anthropic.com/v1", "claude-sonnet-5-5",
             ("claude-sonnet-5-5", "claude-opus-5-5", "claude-sonnet", "claude-opus"),
             "https://console.anthropic.com/settings/keys"),
    Provider("openai", "OpenAI API key", "https://api.openai.com/v1", "gpt-5",
             ("gpt-5.5", "gpt-5.1", "gpt-5", "gpt-4.1", "gpt-4o"), "https://platform.openai.com/api-keys"),
    Provider("chatgpt", "ChatGPT plan (Codex sign-in)", "https://chatgpt.com/backend-api/codex", "",
             ("gpt-6.2-sol", "gpt-6.1-sol", "gpt-6-sol", "gpt-6.1", "gpt-6", "gpt-5.6-sol", "gpt-6-luna",
              "gpt-5.6-terra"), "https://chatgpt.com/codex/settings/usage", sign_in=True),
    Provider("xai", "Grok (xAI)", "https://api.x.ai/v1", "grok-4", ("grok-4", "grok-4-fast", "grok-3"),
             "https://console.x.ai"),
    Provider("ollama-cloud", "Ollama Cloud", "https://ollama.com/v1", "glm-5.3",
             ("glm-5.3", "kimi-k3", "deepseek-v4.1-flash", "gpt-oss:120b"), "https://ollama.com/settings/keys",
             public_model_list=True),
    Provider("ollama", "Ollama (local)", "http://127.0.0.1:11434/v1", "",
             ("qwen3", "gpt-oss", "llama3.3", "gemma3", "mistral", "llama3"), "https://ollama.com/download",
             is_local=True),
    Provider("lmstudio", "LM Studio (local)", "http://127.0.0.1:1234/v1", "",
             ("qwen3", "openai/gpt-oss", "gpt-oss", "llama-3.3", "gemma-3", "mistral"), "https://lmstudio.ai",
             is_local=True, alternate_ports=(1234, 1235)),
    Provider("custom", "Custom OpenAI-compatible", "", "", is_custom=True),
    Provider("omniroute", "OmniRoute AI gateway", "http://127.0.0.1:20128/v1", "",
             key_page="https://github.com/diegosouzapw/OmniRoute", is_custom=True),
)}


def provider(provider_id: str, base_url: str = "") -> Provider:
    """Provider by id, at `base_url` (config.llmBaseURL) when given; `custom-*` ids are custom endpoints."""
    if provider_id in PROVIDERS:
        p = PROVIDERS[provider_id]
        return dataclasses.replace(p, base_url=base_url.rstrip("/")) if base_url else p
    if provider_id.startswith("custom"):
        return Provider(provider_id, "Custom OpenAI-compatible", base_url, is_custom=True)
    return Provider(provider_id or "custom", provider_id or "custom", base_url, is_custom=True)


def key_account(provider_id: str) -> str:
    """Secret name of a provider's key (`llm-<provider>`; the shared `llm`: ProxyServer.adopt_legacy_key)."""
    return f"llm-{provider_id}"


def guess_provider(key: str) -> str | None:
    for prefix, pid in (("sk-or-", "openrouter"), ("sk-ant-", "anthropic"), ("xai-", "xai"), ("sk-", "openai")):
        if key.startswith(prefix):
            return pid
    return None


def key_shape_ok(key: str) -> bool:
    return 8 <= len(key) <= 512 and not re.search(r"\s", key)


def is_private_host(host: str) -> bool:
    host = (host or "").strip("[]").lower()
    if host in ("localhost", "::1") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def custom_address(raw: str) -> str | None:
    """Normalise a custom base URL; None if not allowed (http only for private hosts, no query)."""
    text = raw.strip()
    for suffix in ("/chat/completions", "/completions", "/models"):
        text = text.removesuffix(suffix)
    text = text.rstrip("/")
    parts = urlsplit(text)
    if parts.query or not parts.hostname or parts.scheme not in ("http", "https"):
        return None
    if parts.scheme == "http" and not is_private_host(parts.hostname):
        return None
    return text


def pick_model(p: Provider, available: list[str]) -> str:
    """LLMProvider.pickModel."""
    if p.default_model and p.default_model in available:
        return p.default_model
    for wanted in p.preferred:
        if wanted in available:
            return wanted
    for wanted in p.preferred:
        matching = sorted((m for m in available if m.startswith(wanted)), reverse=True)
        if matching:
            return matching[0]
    if p.sign_in and available:
        return available[0]
    if p.is_local:
        usable = sorted(m for m in available if "embed" not in m)
        if usable:
            return usable[0]
    return p.default_model


# ---------------------------------------------------------------------------
# Reasoning levels (ModelEfforts.swift)
# ---------------------------------------------------------------------------

ORDER = ["none", "minimal", "low", "medium", "high", "xhigh", "max"]
API_PROVIDERS = {"chatgpt", "openrouter", "anthropic"}
LOCAL_PROVIDERS = {"ollama", "lmstudio", "custom", "omniroute"}


@dataclass(frozen=True)
class ModelEfforts:
    levels: tuple[str, ...]
    default: str = ""
    source: str = "table"
    thinking_budget: bool = False

    @property
    def ids(self) -> list[str]:
        return list(self.levels)

    @classmethod
    def make(cls, levels: list[str], default: str, source: str = "table", thinking_budget: bool = False
             ) -> ModelEfforts:
        return cls(tuple(levels), default if default in levels else "", source, thinking_budget)


UNSUPPORTED = ModelEfforts((), "", "none")


def _anthropic_default(model: str) -> str:
    m = model.lower()
    return "medium" if any(s in m for s in ("opus-5-5", "haiku-5-5", "opus-5.5", "haiku-5.5")) else "high"


def effort_table(provider_id: str, model: str) -> ModelEfforts | None:
    mid = model.split("/")[-1].lower()
    if (provider_id in ("openai", "chatgpt", "openrouter") or provider_id.startswith("custom")) and re.fullmatch(
            r"gpt-6(?:\.\d+)?-terra(?:-\d{4}-\d{2}-\d{2})?", mid):
        return ModelEfforts.make(["low", "medium", "high"], "")
    if provider_id in LOCAL_PROVIDERS or provider_id.startswith("custom"):
        return UNSUPPORTED
    if provider_id == "anthropic":
        if any(mid.startswith(p) for p in ("claude-fable-5", "claude-mythos-5", "claude-opus-5", "claude-opus-4-8",
                                           "claude-opus-4-7", "claude-sonnet-5", "claude-haiku-5")):
            return ModelEfforts.make(["low", "medium", "high", "xhigh", "max"], _anthropic_default(mid))
        if mid.startswith(("claude-opus-4-6", "claude-sonnet-4-6")):
            return ModelEfforts.make(["low", "medium", "high", "max"], "high", thinking_budget=True)
        if mid.startswith("claude-opus-4-5"):
            return ModelEfforts.make(["low", "medium", "high"], "high", thinking_budget=True)
        return None
    if provider_id == "openai":
        if re.match(r"^o[134](-|$)", mid):
            return ModelEfforts.make(["low", "medium", "high"], "medium")
        if mid in ("gpt-5", "gpt-5-mini", "gpt-5-nano"):
            return ModelEfforts.make(["minimal", "low", "medium", "high"], "medium")
        if mid == "gpt-5.1":
            return ModelEfforts.make(["none", "low", "medium", "high"], "none")
        if mid.startswith("gpt-4"):
            return UNSUPPORTED
        return None
    if provider_id == "xai":
        if mid.startswith("grok-3-mini"):
            return ModelEfforts.make(["low", "high"], "low")
        return UNSUPPORTED
    return None


def _sorted_levels(ids: list[str]) -> list[str]:
    return [o for o in ORDER if o in ids] + [i for i in ids if i not in ORDER and i]


def parse_efforts(provider_id: str, body: Any) -> dict[str, ModelEfforts]:
    """ModelEffortCatalog.parse: efforts from a provider's model listing."""
    obj = body if isinstance(body, dict) else {}
    result: dict[str, ModelEfforts] = {}
    if isinstance(obj.get("models"), list):
        for model in obj["models"]:
            if not isinstance(model, dict):
                continue
            mid = model.get("slug") or model.get("id")
            if not isinstance(mid, str):
                continue
            levels = [lv["effort"] for lv in model.get("supported_reasoning_levels") or []
                      if isinstance(lv, dict) and isinstance(lv.get("effort"), str) and lv["effort"]]
            result[mid] = ModelEfforts.make(levels, str(model.get("default_reasoning_level") or ""), "api")
        return result
    for model in obj.get("data") or []:
        if not isinstance(model, dict) or not isinstance(model.get("id"), str):
            continue
        mid = model["id"]
        reasoning = model.get("reasoning")
        if isinstance(reasoning, dict) and isinstance(reasoning.get("supported_efforts"), list):
            result[mid] = ModelEfforts.make(_sorted_levels([str(x) for x in reasoning["supported_efforts"]]),
                                            str(reasoning.get("default_effort") or ""), "api")
        elif provider_id == "openrouter" and any(k in model for k in ("supported_parameters", "reasoning", "pricing")):
            result[mid] = UNSUPPORTED
        elif isinstance(model.get("capabilities"), dict):
            caps = model["capabilities"]
            effort = caps.get("effort") if isinstance(caps.get("effort"), dict) else {}
            supported = [o for o in ORDER if isinstance(effort.get(o), dict) and effort[o].get("supported") is True] \
                if effort.get("supported") is True else []
            thinking = ((caps.get("thinking") or {}).get("types") or {}) if isinstance(caps.get("thinking"), dict) else {}
            budget = bool((thinking.get("enabled") or {}).get("supported")) if isinstance(thinking, dict) else False
            if not supported and budget:
                result[mid] = ModelEfforts.make(["low", "medium", "high"], "low", "api", True)
            else:
                result[mid] = ModelEfforts.make(supported, _anthropic_default(mid), "api", budget)
    return result


def resolve_effort(requested: str, efforts: ModelEfforts | None) -> str:
    """Nearest supported level (ties to the lower one); unknown request -> model default."""
    if efforts is None or not requested:
        return requested
    if not efforts.levels:
        return ""
    if requested in efforts.levels:
        return requested
    if requested not in ORDER:
        return efforts.default
    wanted = ORDER.index(requested)
    ranked = [(abs(ORDER.index(i) - wanted), ORDER.index(i), i) for i in efforts.levels if i in ORDER]
    return min(ranked)[2] if ranked else efforts.default


class EffortStore:
    """Efforts learned from model listings, falling back to the static table."""

    REFRESH = 600.0

    def __init__(self) -> None:
        self._by_provider: dict[str, dict[str, ModelEfforts]] = {}
        self._fetched: dict[str, float] = {}

    def store(self, provider_id: str, efforts: dict[str, ModelEfforts], now: float) -> None:
        if efforts:
            self._by_provider[provider_id] = efforts
        self._fetched[provider_id] = now

    def efforts(self, provider_id: str, model: str) -> ModelEfforts | None:
        listed = self._by_provider.get(provider_id, {}).get(model)
        return listed or effort_table(provider_id, model)

    def needs_fetch(self, provider_id: str, model: str, now: float) -> bool:
        if provider_id not in API_PROVIDERS:
            return False
        fetched = self._fetched.get(provider_id)
        if model in self._by_provider.get(provider_id, {}) and fetched is not None and now - fetched < 6 * 3600:
            return False
        return fetched is None or now - fetched >= self.REFRESH
