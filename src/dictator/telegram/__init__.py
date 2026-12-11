"""dictator.telegram: the agent's actions in the user's own Telegram account (study 03).

    catalog / catalog_spec   the 343 agent tools (schemas, groups, rules, timeouts) + titles in uz/en/ru
    permissions              telegram-permissions.json (v2), Full Access, hard rules, the decision
    executor + actions_*     TelethonExecutor (contracts.TelegramExecutor)
    account                  TelegramAccount: login API for the UI (phone/code/password, QR), logout, status
    service                  Gate (policy + approvals) and TelegramToolService (contracts.ToolService "telegram")
    fastpath                 regex intents answered without the model (contracts.FastPath)
    activity                 telegram-activity.json for the UI
    commands                 /permissions, /block, /unblock (contracts.CommandHandler)

`dictator.telegram.bot` (the remote-control bot) is a separate area.
"""

from __future__ import annotations

from typing import Any

from .account import TelegramAccount
from .accounts import AccountGroup
from .activity import FILE_NAME as ACTIVITY_FILE
from .activity import ActivityLog
from .catalog import CATALOG
from .commands import make_handler
from .executor import TelethonExecutor
from .fastpath import fast_path
from .permissions import FILE_NAME as PERMISSIONS_FILE
from .permissions import PermissionStore, TelegramPermissions
from .phrasebook import Phrasebook
from .service import Gate, TelegramToolService

__all__ = [
    "CATALOG",
    "ActivityLog",
    "Gate",
    "PermissionStore",
    "TelegramAccount",
    "TelegramPermissions",
    "TelegramToolService",
    "TelethonExecutor",
    "fast_path",
    "install",
]


def install(harness: Any, *, client_factory: Any = None) -> TelethonExecutor:
    """Wire the Telegram area into the harness.

    Sets harness.telegram (executor) and registers: tool service "telegram", components "telegram_account",
    "telegram_permissions" (PermissionStore), "telegram_activity", "telegram_gate", "fast_path", and the permissions
    command handler. The account connects at startup when a session is stored.
    """
    store = PermissionStore(
        harness.paths.state_file(PERMISSIONS_FILE),
        seal=harness.components.get("seal"),
        log=lambda m: harness.log("telegram", m),
    )
    activity = ActivityLog(harness.paths.state_file(ACTIVITY_FILE))
    executor = TelethonExecutor(harness, permissions=store.load)
    gate = Gate(harness, executor, store, activity)
    executor.gate = gate

    accounts = AccountGroup(harness, executor, client_factory, store.load)

    harness.telegram = executor
    harness.register_service(TelegramToolService(harness, gate))
    harness.components["telegram_account"] = accounts.primary
    harness.components["telegram_accounts"] = accounts
    harness.components["telegram_permissions"] = store
    harness.components["telegram_activity"] = activity
    harness.components["telegram_gate"] = gate
    harness.components["fast_path"] = fast_path
    harness.components["telegram_phrasebook"] = Phrasebook(harness.paths.state_file("telegram-phrasebook.json"))
    handlers = getattr(harness, "command_handlers", None)
    if isinstance(handlers, list):
        handlers.append(make_handler(store))
    harness.on_startup(accounts.start)
    harness.on_shutdown(accounts.stop)
    return executor
