"""Harness tool services served to the agent as MCP servers (study 06 §3, ids and timeouts from study 01 §1.6).

`install(harness)` registers the services `memory`, `tasks`, `secrets`, `web`, `plugins`, `harness`, `media`,
`gmail` and `phone` on `harness.tool_services`, the chat command handler on `harness.command_handlers`, and the
components `plugins` (PluginManager), `secret_requests` (SecretRequests, for the app's Secrets prompt) and
`gmail_connector` (GoogleAuth). Install `dictator.memory` and `dictator.automation` first.
"""
from __future__ import annotations

from typing import Any

from .commands import handle_command
from .gmail import GmailService, GoogleAuth
from .google_calendar import CalendarAuth, CalendarService
from .harness_service import HarnessService
from .media import MediaService
from .memory_service import MemoryService
from .phone import PhoneService
from .plugins import PluginManager, PluginsService
from .secrets_service import SecretRequests, SecretsService
from .tasks_service import TasksService
from .web import WebService
from .widgets import WidgetsService

__all__ = ["handle_command", "install"]


def install(harness: Any) -> dict[str, Any]:
    requests = SecretRequests(harness)
    plugins = PluginManager(harness)
    google = GoogleAuth(harness)
    harness.components["secret_requests"] = requests
    harness.components["plugins"] = plugins
    harness.components["gmail_connector"] = google
    calendar = CalendarAuth(harness)
    harness.components["calendar_connector"] = calendar
    services = [MemoryService(harness), TasksService(harness), SecretsService(harness, requests), WebService(harness),
                PluginsService(harness, plugins), HarnessService(harness), MediaService(harness),
                GmailService(harness, google), CalendarService(harness, calendar), PhoneService(harness),
                WidgetsService(harness)]
    for service in services:
        harness.register_service(service)
    if handle_command not in harness.command_handlers:
        harness.command_handlers.append(handle_command)
    return {s.name: s for s in services}
