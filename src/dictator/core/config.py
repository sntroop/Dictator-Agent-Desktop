"""config.json (port of HarnessConfig.swift).

Unknown keys are kept on disk untouched, missing keys take defaults, and the file is written
pretty with sorted keys, like upstream. Security-relevant fields (paired, internet, autoApprove,
lockdown, bypassPermissions, ...) are additionally sealed by core.seal so that editing this file
can never loosen them; see docs/ARCHITECTURE.md "Seals".
"""
from __future__ import annotations

import copy
import dataclasses
import threading
from dataclasses import dataclass, field, fields
from typing import Any

from .jsonstore import atomic_write_json, load_json
from .paths import Paths

DEFAULT_MODEL = "anthropic/claude-sonnet-5.5"
DEFAULT_TOOLSETS = ["terminal", "file", "skills", "todo", "cronjob"]


@dataclass
class HarnessConfig:
    # --- model / provider (proxy side) ---
    model: str = DEFAULT_MODEL
    allowedModels: list[str] = field(default_factory=list)
    llmBaseURL: str = "https://openrouter.ai/api/v1"
    provider: str = "openrouter"
    providerConfigured: bool = False
    providerModels: dict[str, str] = field(default_factory=dict)
    customProviders: list[dict[str, Any]] = field(default_factory=list)
    maxTokens: int = 16384
    fastModel: str = ""
    effort: str = ""
    verbosity: str = ""
    serviceTier: str = ""
    embeddingModel: str = ""
    autoSpeed: bool = True
    chatGPTWebSocket: bool = True
    chatGPTBackend: str = "codex"  # "codex" (Codex sign-in) or "plan" (upstream's plan-sharing sign-in)

    # --- agent (Hermes in Docker) ---
    toolsets: list[str] = field(default_factory=lambda: list(DEFAULT_TOOLSETS))
    cpus: int = 2
    memoryMB: int = 4096
    diskGB: int = 16  # advisory on Docker (no per-container quota on WSL2 overlay2)
    hermesChannel: str = "stable"
    agentVersion: str = ""
    agentCommit: str = ""
    autoUpdateAgent: bool = False
    agentFailedVersion: str = ""
    internet: bool = True
    autoApprove: bool = True
    vmServers: list[dict[str, Any]] = field(default_factory=list)
    retiredVMServers: list[str] = field(default_factory=list)
    gatewayBlocked: bool = False

    # --- Telegram ---
    paired: bool = False
    pairingSeal: str = ""
    telegramFastPath: bool = True
    telegramRouterOnDevice: bool = False
    reviewReports: bool = True

    # --- safety ---
    lockdown: bool = False
    lockdownRestore: dict[str, Any] | None = None
    deepMemoryLocal: bool = False       # run deep memory (Hindsight) on this PC
    bypassPermissions: bool = False   # approve every confirmation at once (only the app can turn it on)

    # --- Windows-only ---
    runMode: str = "native"          # "native": Hermes runs on Windows (full control) | "docker": isolated container
    dockerContext: str = ""          # empty = current docker context
    agentImage: str = "dictator-local-agent"
    relayImage: str = "dictator-local-relay"
    launchAtLogin: bool = False
    keepAwake: bool = False
    language: str = ""               # UI language: "" = system, "uz", "en", "ru"
    autoUpdate: bool = False          # look for a new release on GitHub every few hours (dictator.update)

    @classmethod
    def field_names(cls) -> set[str]:
        return {f.name for f in fields(cls)}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> HarnessConfig:
        known = cls.field_names()
        kwargs: dict[str, Any] = {}
        defaults = cls()
        for name in known:
            if name not in data:
                continue
            value = data[name]
            default = getattr(defaults, name)
            # Type-tolerant decode: a wrong type falls back to the default, as upstream.
            if default is None or value is None or isinstance(value, type(default)) or (
                isinstance(default, int) and not isinstance(default, bool) and isinstance(value, int)
                and not isinstance(value, bool)
            ):
                kwargs[name] = value
        cfg = cls(**kwargs)
        if "provider" not in data:
            cfg.provider = _provider_from_base_url(cfg.llmBaseURL)
        return cfg

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def _provider_from_base_url(url: str) -> str:
    u = url.lower()
    for needle, name in (("openrouter.ai", "openrouter"), ("api.anthropic.com", "anthropic"),
                         ("api.openai.com", "openai"), ("api.x.ai", "xai"), ("localhost:11434", "ollama"),
                         ("127.0.0.1:11434", "ollama"), ("localhost:1234", "lmstudio")):
        if needle in u:
            return name
    return "custom"


# keys older versions wrote that mean nothing now: dropped on the next save instead of kept as unknown keys
RETIRED = frozenset({"dailyRequestLimit"})   # 0.6.1: Dictator no longer limits model requests per day


class ConfigStore:
    """Thread-safe config.json access that preserves keys this version does not know."""

    def __init__(self, paths: Paths):
        self.path = paths.config
        self._lock = threading.RLock()
        self._extra: dict[str, Any] = {}
        self._config: HarnessConfig | None = None
        self._held: dict[str, Any] = {}       # field -> its value in config.json while memory uses another (hold)

    def load(self) -> HarnessConfig:
        with self._lock:
            raw = load_json(self.path, dict)
            if not isinstance(raw, dict):
                raw = {}
            known = HarnessConfig.field_names()
            self._extra = {k: v for k, v in raw.items() if k not in known and k not in RETIRED}
            self._config = HarnessConfig.from_json(raw)
            self._held = {}
            return self._config

    @property
    def config(self) -> HarnessConfig:
        with self._lock:
            return self._config or self.load()

    def hold(self, **values: Any) -> None:
        """Use `values` in memory only: config.json keeps its own values for these fields when anything is saved.

        core.seal applies the strictest settings this way while the seal key can't be read; they must never be
        written, also not by a later, unrelated `set()`. Ends with `load()`, or per field when `set()` changes it."""
        with self._lock:
            cfg = self.config
            for name, value in values.items():
                if name not in self._held:
                    self._held[name] = copy.deepcopy(getattr(cfg, name))
                setattr(cfg, name, value)

    @property
    def held(self) -> bool:
        with self._lock:
            return bool(self._held)

    def save(self, config: HarnessConfig | None = None) -> None:
        with self._lock:
            if config is not None:
                self._config = config
            data = {**self._extra, **self.config.to_json(), **copy.deepcopy(self._held)}
            atomic_write_json(self.path, data)

    def set(self, **changes: Any) -> HarnessConfig:
        with self._lock:
            for name in changes:
                self._held.pop(name, None)       # an explicit change is written as given
            cfg = dataclasses.replace(self.config, **changes)
            self.save(cfg)
            return cfg
