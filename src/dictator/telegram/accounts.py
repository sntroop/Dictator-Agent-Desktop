"""Manage independent Telegram sessions under one set of application credentials."""
from __future__ import annotations

import asyncio
from typing import Any

from telethon import events

from ..contracts import TelegramActionError
from .account import SESSION_SECRET, TelegramAccount
from .executor import display_name
from .permissions import CallInfo, decide

SESSION_PREFIX = SESSION_SECRET + ":"
PRIMARY_ID = "telegram-primary-user"


class ManagedAccount(TelegramAccount):
    def __init__(self, group: AccountGroup, secret: str, user_id: str = ""):
        super().__init__(group.harness, client_factory=group.factory, permissions=group.permissions,
                         on_ready=group.ready, on_signed_out=group.signed_out)
        self.group = group
        self.session_secret = secret
        self.known_id = user_id
        self.received = 0
        self.last_chat = ""

    async def begin_qr_login(self) -> dict[str, Any]:
        ignored = [int(a.known_id) for a in self.group.members if a is not self and a.known_id]
        return await super().begin_qr_login(ignored)

    async def _became_ready(self, me: Any = None) -> dict[str, Any]:
        me = me or await self.client.get_me()
        key = str(me.id)
        if self.known_id and self.known_id != key or any(
            a is not self and a.known_id == key for a in self.group.members
        ):
            await self._drop_client()
            self._set("signed_out")
            return self._fail("login.account_conflict")
        if self is not self.group.primary:
            self.session_secret = SESSION_PREFIX + key
        self.known_id = key
        return await super()._became_ready(me)

    async def cancel_login(self) -> dict[str, Any]:
        result = await super().cancel_login()
        if self is self.group.pending:
            await self._drop_client()
            self.group.pending = None
        return result

    async def incoming(self, event: Any) -> None:
        if not self.connected or self.group.executor.accounts.get(self.key) is not self:
            return
        permissions = self.group.permissions()
        if decide(permissions, CallInfo(action="read_messages", lockdown=self.harness.config.lockdown)).verdict != "allow":
            return
        if event.chat_id in (None, 777000) or event.sender_id == 777000:
            return
        entity = await event.get_chat()
        if entity is None:
            return
        try:
            self.resolver.guard(entity)
        except TelegramActionError:
            return
        if self.group.executor.accounts.get(self.key) is not self:
            return
        self.received += 1
        self.last_chat = display_name(entity) or str(event.chat_id)
        hooks = self.harness.components.get("hooks")
        if hooks is not None:
            chat = str(event.chat_id)
            data = {"id": event.id, "text": event.raw_text, "from": str(event.sender_id or "")}
            for kind in ("message_received", "mention_received") if event.message.mentioned else ("message_received",):
                hooks.emit(kind, chat=chat, account=self.key, primary=self is self.group.primary,
                           title=self.last_chat, messages=[data], private=bool(event.is_private))


class AccountGroup:
    def __init__(self, harness: Any, executor: Any, factory: Any, permissions: Any):
        self.harness, self.executor = harness, executor
        self.factory, self.permissions = factory, permissions
        self.primary = ManagedAccount(self, SESSION_SECRET, harness.secrets.get(PRIMARY_ID) or "")
        self.saved: dict[str, ManagedAccount] = {}
        self.pending: ManagedAccount | None = None
        for name in harness.secrets.names():
            key = name.removeprefix(SESSION_PREFIX)
            if name.startswith(SESSION_PREFIX) and key.isascii() and key.isdigit():
                self.saved[key] = ManagedAccount(self, name, key)

    @property
    def members(self) -> tuple[ManagedAccount, ...]:
        saved = (self.primary, *self.saved.values())
        return (*saved, self.pending) if self.pending is not None else saved

    def new_login(self) -> ManagedAccount:
        if not self.primary.known_id and not self.primary._session() and self.primary.state != "ready":
            return self.primary
        if self.pending is None:
            self.pending = ManagedAccount(self, "telegram-pending-login")
        return self.pending

    def ready(self, account: ManagedAccount) -> None:
        if account is self.primary:
            self.harness.secrets.set(PRIMARY_ID, account.key)
        else:
            self.saved[account.key] = account
            if self.pending is account:
                self.pending = None
        self.executor.add_account(account.key, account)
        if account is self.primary:
            self.executor.default_account = account.key
        account.client.remove_event_handler(account.incoming)
        account.client.add_event_handler(account.incoming, events.NewMessage(incoming=True))

    def signed_out(self, account: ManagedAccount) -> None:
        self.executor.accounts.pop(account.known_id, None)
        if self.executor.default_account == account.known_id:
            self.executor.default_account = next(iter(self.executor.accounts), None)
        if account is self.primary:
            self.harness.secrets.delete(PRIMARY_ID)
        else:
            self.saved.pop(account.known_id, None)
        account.known_id = account.last_chat = ""
        account.received = 0

    async def start(self) -> None:
        await asyncio.gather(*(a.start() for a in self.members))

    async def stop(self) -> None:
        await asyncio.gather(*(a.stop() for a in self.members))
