"""Setup doctor + setup actions (port of DictatorSetup's server side: /v1/setup, /v1/setup/<action>).

The setup scope may only do things that don't loosen security: start provisioning, set a provider key the
user gave (once; changing a configured provider needs the app), start the ChatGPT sign-in, open Windows
settings pages, install built-in plugins, set harmless preferences. Everything else stays with the user.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import Any

from ..core.harness import Harness

SETTINGS_PAGES = {
    "microphone": "ms-settings:privacy-microphone",
    "notifications": "ms-settings:notifications",
    "startup": "ms-settings:startupapps",
    "sound": "ms-settings:sound",
    "power": "ms-settings:powersleep",
    "speech": "ms-settings:speech",
}


def install(harness: Harness) -> None:
    async def doctor() -> list[dict[str, Any]]:
        h = harness
        cfg = h.config
        steps: list[dict[str, Any]] = []

        def step(sid: str, done: bool, title: str, who: str = "agent", detail: str = "") -> None:
            steps.append({"id": sid, "done": done, "title": title, "who": who, "detail": detail})

        from .keys import model_connected

        step("provider", model_connected(h),
             "Model provider and key", "user" if cfg.providerConfigured else "agent",
             f"{cfg.provider}/{cfg.model}")
        runtime = h.components.get("runtime")
        installed = bool(runtime and await runtime.installed())
        step("provision", installed, "Agent computer installed", "agent")
        step("agent", h.status.phase == "ready", "Agent running", "agent", h.status.detail)
        if cfg.runMode == "docker":
            docker_ok = shutil.which("docker") is not None
            step("docker", docker_ok, "Docker Desktop installed and running", "user")
        tg = h.telegram
        step("telegram", bool(tg and tg.connected), "Telegram account connected", "user",
             "Sign in on the Telegram page of Dictator (phone + code are typed by the user).")
        bot = h.components.get("bot")
        step("bot", bool(bot and (bot.identity() or {}).get("paired")), "Telegram bot paired (optional)", "user")
        dictation = h.components.get("dictation")
        step("dictation", bool(dictation), "Dictation available", "user", "Microphone access: Settings → Privacy")
        return steps

    async def provision(_body: dict) -> dict:
        import asyncio

        runtime = harness.components["runtime"]
        task = asyncio.create_task(runtime.start())
        harness.components["_provision_task"] = task
        return {"ok": True, "started": True}

    async def provider(body: dict) -> dict:
        cfg = harness.config
        if cfg.providerConfigured:
            raise PermissionError("a provider is already set up; change it in the Dictator app")
        pid = str(body.get("provider", "")).strip()
        if pid not in ("openrouter", "anthropic", "openai", "xai", "ollama", "lmstudio"):
            raise ValueError("unsupported provider for setup (custom endpoints are set in the app)")
        key = str(body.get("apiKey", "")).strip()
        if pid not in ("ollama", "lmstudio") and len(key) < 8:
            raise ValueError("apiKey missing")
        if key:
            from ..proxy.providers import key_account

            harness.secrets.set(key_account(pid), key)    # the provider's own key, never a shared one
        changes: dict[str, Any] = {"provider": pid, "providerConfigured": True}
        if body.get("model"):
            changes["model"] = str(body["model"])
        harness.config_store.set(**changes)
        harness.log("setup", f"provider {pid} set by the setup tool")
        return {"ok": True, "provider": pid}

    async def open_page(body: dict) -> dict:
        page = SETTINGS_PAGES.get(str(body.get("page", "")))
        if not page:
            raise ValueError(f"unknown page; one of {', '.join(SETTINGS_PAGES)}")
        if os.name == "nt":
            os.startfile(page)  # noqa: S606 - fixed ms-settings: URIs only
        return {"ok": True, "opened": page}

    async def preferences(body: dict) -> dict:
        allowed = {"launchAtLogin": bool, "keepAwake": bool, "autoUpdateAgent": bool}
        changes = {k: allowed[k](v) for k, v in body.items() if k in allowed}
        if changes:
            harness.config_store.set(**changes)
        return {"ok": True, **changes}

    async def chatgpt(_body: dict) -> dict:
        fn = getattr(harness.components.get("proxy"), "chatgpt_sign_in", None)
        if fn is None:
            raise ValueError("ChatGPT sign-in is not available in this build")
        import webbrowser

        return {"ok": True, "result": await fn(open_url=webbrowser.open)}

    harness.components["doctor"] = doctor
    harness.components["setup_actions"] = {
        "provision": provision, "provider": provider, "open": open_page, "preferences": preferences,
        "chatgpt": chatgpt,
    }


def launch_app() -> bool:
    """Start dictator-app detached (used by `dictator launch`)."""
    args = [sys.executable, "-m", "dictator.app.launch"]
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, creationflags=flags, close_fds=True)  # noqa: S603
    return True
