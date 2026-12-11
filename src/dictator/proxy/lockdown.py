"""Lockdown Mode policy (LockdownPolicy.swift; study 02 §3.6)."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

DISABLED_SERVICES = {"mac", "macmcp", "gmail", "googlecalendar", "phone", "web", "secrets", "plugins", "widgets", "winctl"}
HARNESS_TOOLS = {"current_chat_project", "status", "list_models", "set_model", "telegram_permissions", "mac_script_rules", "show_window",
                 "recent_log", "list_vm_servers", "block_chat"}
TASK_TOOLS = {"list_background_tasks", "start_background_task", "list_automations", "pause_automation",
              "remove_automation", "list_hooks", "pause_hook", "remove_hook", "remove_agent_from_chat", "list_timers",
              "cancel_timer", "list_agents", "list_groups", "mission_get", "mission_list", "ask_agent", "ask_agents",
              "delegate_to_agent"}
BUILDING_TELEGRAM = {"addon_new", "addon_write", "addon_check", "addon_test", "addon_preview"}
INTERACTIVE_TELEGRAM = {"widget_click", "widget_keys", "widget_script", "mini_app_click", "mini_app_button",
                        "close_mini_app", "player_control", "call_control", "voice_chat_control", "download_control",
                        "start_download", "app_icon", "set_app_appearance", "create_app_theme"}

DISABLED_SUMMARY = {
    "uz": ["Avtomatlashtirish, hooklar, kuzatuvlar, jadvallar, /loop va /goal ishlamaydi",
           "Agentning interneti yo‘q; faqat model ulanishi chiqadi",
           "Agent buyruqlari bajarilishidan oldin so‘raladi",
           "Maxfiy kalitlar agentga berilmaydi",
           "Gmail, telefon, kompyuterni boshqarish, skriptlar va MCP serverlar o‘chiq",
           "Veb qidiruv va sahifa ochish o‘chiq",
           "Agent Telegram’da faqat o‘qiy oladi: yuborish, tahrirlash, o‘chirish yo‘q",
           "HTML yoki 3D vidjetlar yo‘q"],
    "en": ["Automations, hooks, watches, schedules, /loop and /goal don't run",
           "The agent has no internet; only the model connection gets out",
           "Commands ask before they run",
           "Secrets aren't passed to the agent",
           "Gmail, phone calls, PC control, scripts and MCP servers are off",
           "Web search and fetch are off",
           "The agent can only read in Telegram; no sending, editing or deleting",
           "No HTML or 3D widgets"],
    "ru": ["Автоматизации, хуки, наблюдения, расписания, /loop и /goal не работают",
           "У агента нет интернета; наружу выходит только подключение к модели",
           "Команды спрашивают перед запуском",
           "Секреты не передаются агенту",
           "Gmail, звонки, управление компьютером, скрипты и MCP-серверы выключены",
           "Веб-поиск и открытие страниц выключены",
           "Агент может только читать в Telegram: без отправки, правки и удаления",
           "Без HTML- и 3D-виджетов"],
}


def allows(service: str, tool: str, telegram_rule: Callable[[str], str | None] = lambda _t: None) -> bool:
    if service in DISABLED_SERVICES:
        return False
    if service == "harness":
        return tool in HARNESS_TOOLS
    if service == "tasks":
        return tool in TASK_TOOLS
    if service == "telegram":
        return telegram_rule(tool) == "allow" and tool not in INTERACTIVE_TELEGRAM and tool not in BUILDING_TELEGRAM
    return True


def catalog(service_name: str, catalog_json: dict[str, Any],
            telegram_rule: Callable[[str], str | None] = lambda _t: None) -> dict[str, Any]:
    """The tool catalog with the tools Lockdown turns off removed."""
    out = dict(catalog_json)
    out["tools"] = [t for t in catalog_json.get("tools") or []
                    if allows(service_name, str(t.get("name") or ""), telegram_rule)]
    if service_name in DISABLED_SERVICES:
        out["instructions"] = "Off while Lockdown Mode is on in Dictator."
    return out


def refusal(service: str, tool: str) -> str:
    return (f"Lockdown Mode is on in Dictator: {service}/{tool} is turned off. Tell the user it needs Lockdown off "
            "(Settings › Agent computer › Lockdown).")


def status(enabled: bool, language: str = "uz", restarting: bool = False) -> dict[str, Any]:
    return {"enabled": enabled, "restarting": restarting,
            "disabled": DISABLED_SUMMARY.get(language or "uz", DISABLED_SUMMARY["uz"]) if enabled else []}
