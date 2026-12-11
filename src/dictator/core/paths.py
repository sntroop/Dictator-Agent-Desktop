"""Where Dictator keeps its files on Windows.

macOS used ~/Library/Application Support/AgentHarness. On Windows everything lives in
%LOCALAPPDATA%\\DictatorLocal (not roaming: it holds large caches and per-machine secrets).
DICTATOR_HOME overrides it (tests, portable installs).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path


def default_home() -> Path:
    override = os.environ.get("DICTATOR_HOME")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "DictatorLocal"


@dataclass(frozen=True)
class Paths:
    home: Path

    @classmethod
    def default(cls) -> Paths:
        return cls(default_home())

    def ensure(self) -> Paths:
        for d in (self.home, self.state, self.vm, self.cache, self.logs, self.seals, self.secrets, self.widgets,
                  self.uploads):
            d.mkdir(parents=True, exist_ok=True)
        return self

    # --- top-level files (same names as the macOS app where one exists) ---
    @cached_property
    def config(self) -> Path:
        return self.home / "config.json"

    @cached_property
    def journal(self) -> Path:
        return self.logs / "journal.log"

    @cached_property
    def lock(self) -> Path:
        return self.home / "harness.lock"

    @cached_property
    def client_token(self) -> Path:
        """DPAPI-protected bearer token for the local client API (full scope)."""
        return self.home / "client-token.bin"

    @cached_property
    def setup_token(self) -> Path:
        """DPAPI-protected bearer token for the `dictator` setup CLI (setup scope only)."""
        return self.home / "setup-token.bin"

    @cached_property
    def endpoint(self) -> Path:
        """JSON {"port": n} of the running client API, for the CLIs."""
        return self.home / "endpoint.json"

    # --- directories ---
    @cached_property
    def state(self) -> Path:
        """JSON state files (sessions.json, memory.json, automations.json, ...)."""
        return self.home / "state"

    @cached_property
    def vm(self) -> Path:
        """Agent container bookkeeping (running marker, console logs, image.json)."""
        return self.home / "vm"

    @cached_property
    def cache(self) -> Path:
        return self.home / "cache"

    @cached_property
    def logs(self) -> Path:
        return self.home / "logs"

    @cached_property
    def seals(self) -> Path:
        return self.home / "seals"

    @cached_property
    def secrets(self) -> Path:
        """DPAPI blobs (core.secrets.SecretStore)."""
        return self.home / "secrets"

    @cached_property
    def widgets(self) -> Path:
        return self.home / "widgets"

    @cached_property
    def uploads(self) -> Path:
        return self.home / "uploads"

    @cached_property
    def workspace(self) -> Path:
        """The native agent's home (~ for harness_mcp.py): the files it makes and downloads."""
        return self.home / "workspace"

    def state_file(self, name: str) -> Path:
        return self.state / name
