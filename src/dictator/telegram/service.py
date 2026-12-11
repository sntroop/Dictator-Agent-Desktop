"""The `telegram` tool service and the Gate every Telegram action goes through.

Gate.run = the work Telegram for macOS's LocalAgentActionDispatcher + Dictator's ActionBroker/ToolRouter did:
Lockdown, Allow/Ask/Never, Full Access exceptions, plan turns, evaluation chats, mass-action asks, the user's
approval (showing the exact values and the user's own words), duplicate send_file within 600 s, then the executor
(which applies the hard rules on the resolved chat), and a line in the activity log.

A file given by path alone (no inline data) is read on this PC, so the gate checks it first, wherever the call names
it (`path`, or a `path` inside a list item such as stickers[i]): the agent's own folders (the native agent's workspace,
Chrome's download folder) are fine; anything else must pass the PC file gate (contracts.PCFiles: no Windows, AppData,
.ssh, Dictator's data...) and, unless a tool showed the agent that path, the user approves that very file (the
approval lists every such file first, in full). send_file has no 40 MB limit on that path: Telethon streams the file,
up to Telegram's own 2000 MB (4000 MB with Premium), and a file over 40 MB is sent in the background: the call returns
at once and the chat is told when it's sent or why it failed. Every other action reads the file into memory, up to its
own limit (executor.read_limit), checked here before asking.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..contracts import (
    AssistantMessage,
    ConfirmRequest,
    TelegramActionError,
    ToolContext,
    ToolResult,
    browser_download_dir,
)
from ..core.chat_profiles import native_telegram_account
from .actions_core import checked_link
from .activity import ActivityLog, preview
from .catalog import CATALOG
from .catalog_spec import FULL_ACCESS_ASKS, PARALLEL_READS
from .executor import P, read_limit, too_big
from .i18n import tr, ui_lang
from .permissions import CallInfo, Decision, PermissionStore, decide

REMOTE_ACTIONS = frozenset({"send_message", "edit_message", "send_file"})
# What a run of a watch the user set to act (contracts.ActingScope) may do without asking each time (the user
# approved that when they turned acting on): send back, into the watched chat, as a reply to one of the run's
# messages, a file Chrome downloaded during the run, under its own name and without a caption. Nothing the model
# writes itself goes out unasked, so the session can't leak what it read. Every other write still asks.
ACTING_WRITES = frozenset({"send_file"})
MTIME_SLACK = 2.0                # file times are coarse on some file systems
# Playwright MCP's own files in its output folder (page snapshots, console logs, ...) are not downloads
TOOL_ARTIFACT = re.compile(r"^(page|console|network|trace|video|screenshot)-\d{4}-\d{2}-\d{2}T", re.I)
APPROVAL_LIFETIME = 170.0
BACKGROUND_FROM = 40 * 1024 * 1024      # bigger files upload in the background
SLOWEST_UPLOAD = 64 * 1024               # bytes/s the background upload's time limit allows for

INSTRUCTIONS = (
    "Each signed-in account receives incoming events concurrently. List accounts with switch_account without arguments. "
    "For lookups on several accounts pass account_id on each call. For watches use an account-qualified chat "
    "such as 12345:-10098765. To connect another account the owner scans a QR in Telegram settings > Add account. "
    "Tools that act on the user's own Telegram account (through Dictator on their Windows PC) under a "
    "permission policy the user controls: reading and searching usually run at once, anything that "
    "writes asks the user first unless they allowed it. Secret chats and Telegram's service "
    "notifications are never available. When a chat name is ambiguous, ask the user which one."
)

ATTACHMENT_TOOL = {
    "name": "open_attachment",
    "description": "Open a file the user attached in the chat with Dictator: returns its name, type and content "
    "(base64). Attachments are listed in the user's message with their ids.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "The attachment id from the user's message, e.g. up_1a2b3c."}
        },
        "required": ["id"],
    },
}
MAX_ATTACHMENT_INLINE = 25 * 1024 * 1024


# ---------------------------------------------------------------------------------------------------------------------
# SentFiles (duplicate send_file guard)


@dataclass
class _Sent:
    target: str
    note: str
    at: float


class SentFiles:
    WINDOW = 600.0
    IN_CHAT_NOTE = (
        "This file was already sent to {place} a moment ago. Nothing was sent again; don't send it another way."
    )
    SENDING_NOTE = (
        "This file is being sent to that chat right now (a big file uploads in the background); Dictator tells "
        "the chat when it's done. Nothing was sent again; don't send it another way."
    )

    def __init__(self, clock: Any = time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, list[_Sent]] = {}

    @staticmethod
    def digest(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def earlier(self, caller: str, digest: str, target: str) -> _Sent | None:
        now = self.clock()
        with self._lock:
            for entry in reversed(self._entries.get(f"{caller}|{digest}", [])):
                if now - entry.at < self.WINDOW and entry.target == target:
                    return entry
        return None

    def note(self, caller: str, digest: str, target: str, result: Any, text: str | None = None) -> None:
        now = self.clock()
        if text is None:
            title = (result.get("chat") or {}).get("title") if isinstance(result, dict) else None
            text = self.IN_CHAT_NOTE.format(place=f"“{title}”" if title else "that chat")
        with self._lock:
            self._entries = {
                k: kept for k, v in self._entries.items() if (kept := [e for e in v if now - e.at < self.WINDOW])
            }
            entries = self._entries.setdefault(f"{caller}|{digest}", [])
            entries[:] = [e for e in entries if e.target != target]
            entries.append(_Sent(target, text, now))

    def forget(self, caller: str, digest: str, target: str) -> None:
        """A send that failed: the file may be sent again."""
        with self._lock:
            key = f"{caller}|{digest}"
            kept = [e for e in self._entries.get(key, []) if e.target != target]
            if kept:
                self._entries[key] = kept
            else:
                self._entries.pop(key, None)


@dataclass(frozen=True)
class LocalFile:
    """A file a call names by path alone, read on this PC (checked by Gate._local_file)."""

    path: Path            # resolved
    size: int
    pc: bool              # True: one of the user's files (the PC file gate let it through); False: the agent's own
    mentioned: bool = False


def sent_file_key(params: dict[str, Any], local: LocalFile | None = None) -> tuple[str, str] | None:
    """(digest, target) for a send_file call: of its inline data, or of the file's path, size and time (a big file
    isn't read just to compare it); None when there is neither."""
    if local is not None:
        try:
            stamp = local.path.stat().st_mtime_ns
        except OSError:
            stamp = 0
        digest = SentFiles.digest(f"{os.path.normcase(str(local.path))}|{local.size}|{stamp}".encode())
    else:
        raw = file_bytes(params)
        if not raw:
            return None
        digest = SentFiles.digest(raw)
    target = str(params.get("chat", "")).strip().lower()
    topic = params.get("topic")
    reply_to = params.get("reply_to")
    return digest, (target + (f"#{topic}" if topic not in (None, "") else "")
                    + (f">{reply_to}" if reply_to not in (None, "") else ""))


def file_bytes(params: dict[str, Any]) -> bytes | None:
    """The inline data a call would send, or None."""
    data = params.get("data")
    if isinstance(data, str) and data:
        try:
            return base64.b64decode(data, validate=False) or None
        except (ValueError, TypeError):
            return None
    return None


def own_file(raw: str, folders: list[Path]) -> LocalFile | None:
    """The file at `raw` if it lies in one of the agent's own folders (links resolved first), else None."""
    expanded = os.path.expanduser(raw)
    if not os.path.isabs(expanded):
        return None
    try:
        resolved = Path(os.path.realpath(expanded))
    except (OSError, ValueError):
        return None
    for folder in folders:
        try:
            root = Path(os.path.realpath(folder))
        except (OSError, ValueError):
            continue
        if resolved != root and resolved.is_relative_to(root):
            try:
                if resolved.is_file():
                    return LocalFile(resolved, resolved.stat().st_size, pc=False)
            except OSError:
                pass
            raise TelegramActionError(f"No file at {raw}.")
    return None


def size_text(size: int) -> str:
    if size < 1024 * 1024:
        return f"{max(1, round(size / 1024))} KB"
    return f"{size / (1024 * 1024):.1f} MB" if size < 1024**3 else f"{size / 1024**3:.2f} GB"


def upload_timeout(size: int) -> float:
    return max(float(CATALOG.timeout("send_file")), 300.0 + size / SLOWEST_UPLOAD)


def downloaded_during(path: Path, folder: Path, since: float) -> bool:
    """`path` (resolved) is a file Chrome saved straight in `folder` at or after `since`. Blocking."""
    try:
        if Path(os.path.realpath(folder)) != path.parent or TOOL_ARTIFACT.match(path.name):
            return False
        return path.is_file() and path.stat().st_mtime >= since - MTIME_SLACK
    except OSError:
        return False


def run_download(raw: bytes, folder: Path, since: float) -> Path | None:
    """The file Chrome saved in `folder` (its output folder: downloads land there, not in subfolders) at or after
    `since` whose content is exactly `raw`; else None. Blocking: call it in a thread."""
    digest = hashlib.sha256(raw).digest()
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return None
    for entry in entries:
        try:
            if entry.is_symlink() or not entry.is_file() or TOOL_ARTIFACT.match(entry.name):
                continue
            info = entry.stat()
            if info.st_size != len(raw) or info.st_mtime < since - MTIME_SLACK:
                continue
            if hashlib.sha256(Path(entry.path).read_bytes()).digest() == digest:
                return Path(entry.path)
        except OSError:
            continue
    return None


# ---------------------------------------------------------------------------------------------------------------------
# The gate


def _is_hard_rule(error: str) -> bool:
    return error.startswith(
        ("Secret chats are never", "Telegram's service notifications", "The user blocked this chat")
    )


def same_chat_ref(first: Any, second: Any) -> bool:
    """Only the very same reference (the same id, or the same text exactly); anything else is resolved and compared
    by peer id, since a title, @username and link that look alike can be different chats."""
    a, b = str(first).strip(), str(second).strip()
    return bool(a) and a == b


BULK_KEYS = ("message_ids", "users", "chats", "story_ids")


def bulk_size(action: str, params: dict[str, Any]) -> int:
    """How many items the call touches, counted the way the handler will read them (P.list also splits "1,2,3")."""
    if action == "mark_all_read":
        return 10_000
    p = P(action, params)
    return max([len(p.list(key)) for key in BULK_KEYS if key in p] or [1])


# The parameters that say what a call acts on: the first one present is resolved and named in the approval (and
# "Always" is keyed on its peer id); the others go into the "Always" key as given.
PRIMARY_TARGETS = ("chat", "to_chat", "user", "bot")
KEY_TARGETS = ("from_chat", "user", "bot", "link", "folder", "set", "shortcut", "username", "target", "id")
TARGET_WHAT = {"user": "person", "bot": "bot"}


def primary_target(params: dict[str, Any]) -> tuple[str, Any] | None:
    for key in PRIMARY_TARGETS:
        value = params.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return key, value
    return None


def approval_key(
    action: str, params: dict[str, Any], resolved: dict[str, Any] | None, files: Sequence[LocalFile] = (),
    account: str | None = None,
) -> str:
    """telegram|<action>|<what it acts on>: the resolved peer id when there is one (a name that later means another
    chat isn't covered), every other target as given, and each PC file the agent wasn't shown."""
    primary = primary_target(params)
    if resolved is not None and resolved.get("id") is not None:
        head = f"peer:{resolved['id']}"
    else:
        head = str(primary[1]).strip().lower() if primary else ""
    scope = f"account={account}|" if account else ""
    key = f"telegram|{scope}{action}|{head}"
    for name in KEY_TARGETS:
        value = params.get(name)
        if (primary is None or name != primary[0]) and value not in (None, "", [], {}):
            key += f"|{name}={str(value).strip().lower()}"
    for f in files:
        if f.pc and not f.mentioned:  # "Always" for the chat doesn't cover other files
            key += f"|{os.path.normcase(str(f.path))}"
    return key


def show_value(key: str, value: Any) -> str:
    if key == "data" and isinstance(value, str):
        return f"<{len(value) * 3 // 4 // 1024} KB file>"
    if isinstance(value, (list, tuple)):
        value = [_without_data(v) for v in value]
    elif isinstance(value, dict):
        value = _without_data(value)
    if isinstance(value, (list, dict)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    return text if len(text) <= 1500 else text[:1500] + "…"


def _without_data(value: Any) -> Any:
    """Inline file data inside a list item ({data, emoji}) as its size, so it doesn't fill the approval."""
    if isinstance(value, dict):
        return {k: (show_value(k, v) if k == "data" else v) for k, v in value.items()}
    return value


class Gate:
    def __init__(self, harness: Any, executor: Any, store: PermissionStore, activity: ActivityLog):
        self.harness = harness
        self.executor = executor
        self.store = store
        self.activity = activity
        self.sent_files = SentFiles()
        self._uploads: set[asyncio.Task] = set()     # big files uploading in the background

    @property
    def lang(self) -> str:
        return ui_lang(self.harness)

    def _lockdown(self) -> bool:
        try:
            return bool(self.harness.config.lockdown)
        except Exception:
            return False

    async def run(
        self, action: str, params: dict[str, Any] | None, *, ctx: ToolContext | None = None, account: str | None = None
    ) -> Any:
        params = {k: v for k, v in (params or {}).items() if not str(k).startswith("_")}
        source = (ctx.source if ctx else "host") or "chat"
        chat_key = ctx.chat if ctx else None
        explicit = params.pop("account_id", None)
        qualified = re.fullmatch(r"(\d+):(.+)", str(params.get("chat") or ""))
        origin = re.search(r":tg:(\d+):-?\d+$", (ctx.session_key or "")) if ctx else None
        watch_account = None
        if ctx and ctx.acting and ctx.source == "watch" and ctx.session_key:
            finder = getattr(self.harness.components.get("automation"), "acting_scope", None)
            scope = finder(ctx.session_key) if finder else None
            match = re.match(r"^(\d+):", str(scope.chat)) if scope else None
            if match:
                watch_account = match[1]
        selected = {str(x) for x in (explicit, qualified[1] if qualified else None,
                                      origin[1] if origin else None, watch_account) if x is not None}
        if action == "batch" and not selected and account is None:
            return await self._batch(params, ctx, None)
        if len(selected) > 1:
            raise TelegramActionError("Conflicting Telegram accounts for this action.")
        if selected:
            chosen = selected.pop()
            if chosen not in self.executor.accounts or (account and account != chosen):
                raise TelegramActionError("The requested Telegram account is unavailable or does not match the caller.")
            account = chosen
        if qualified:
            params["chat"] = qualified[2]
        if account is None:
            native = native_telegram_account(chat_key)
            prefix = re.match(r"^(\d+)-", chat_key or "")
            if native is not None:
                if native not in self.executor.accounts and action != "switch_account":
                    raise TelegramActionError("Connect this Telegram account in Dictator › Telegram › Add account.")
                account = native
            else:
                account = prefix[1] if prefix else getattr(self.executor, "default_account", None)
        if action == "batch":
            return await self._batch(params, ctx, account)
        tool = CATALOG.get(action)
        if tool is None:
            raise TelegramActionError(f"unknown Telegram action {action}")
        reason = self.executor.why_unavailable(action)
        if reason:
            raise TelegramActionError(reason)
        permissions = self.store.load()
        info = CallInfo(
            action=action,
            chat=chat_key,
            source=source,
            plan=bool(getattr(ctx, "plan", False)),
            lockdown=self._lockdown(),
            bulk=bulk_size(action, params),
            params=params,
        )
        decision = decide(permissions, info)
        target = params.get("chat") or params.get("to_chat") or params.get("user") or params.get("bot")
        log = dict(
            chat=target,
            detail=preview(params),
            chat_key=chat_key,
            agent=ctx.agent if ctx else None,
            source=source if source != "chat" else "agent",
        )
        if decision.verdict == "deny":
            self.activity.add(action, outcome="blocked", error=decision.reason, **log)
            raise TelegramActionError(decision.reason)

        try:
            from .agent_access import restrict
            await restrict(self.harness, self.executor, ctx, account, tool, params)
            if action == "open_in_app" and isinstance(params.get("link"), str):
                params["link"] = checked_link(params["link"])  # the approval shows the very link that opens
            local, nested = await self._local_files(action, params)
        except TelegramActionError as e:
            self.activity.add(action, outcome="blocked", error=str(e), **log)
            raise
        files = [f for f in (local, *nested) if f is not None]
        if files:
            log["detail"] = preview(params)
            if any(f.pc and not f.mentioned for f in files) and decision.verdict == "allow":
                decision = Decision("ask", "a file on the PC the agent wasn't shown", decision.rule)

        dedup = sent_file_key(params, local) if action == "send_file" else None
        caller = f"{account}|{chat_key or 'host'}" if account else (chat_key or "host")
        if dedup is not None:
            earlier = self.sent_files.earlier(caller, *dedup)
            if earlier is not None:
                return {"already_sent": True, "note": earlier.note}

        if decision.verdict == "ask" and await self._acting_grant(action, params, ctx, info, account, local):
            decision = Decision("allow", "a watch the user set to act, writing into the chat it watches", decision.rule)
            log["detail"] = preview(params)
        if decision.verdict == "ask":
            try:
                resolved = await self._resolve_target(action, params, account)
            except TelegramActionError as e:  # ambiguous, unknown or a hard rule: refused before asking
                self.activity.add(action, outcome="blocked" if _is_hard_rule(str(e)) else "failed", error=str(e),
                                  **log)
                raise
            await self._approve(action, params, ctx, decision.reason, info, files, resolved, account)

        if action == "send_file" and local is not None and local.size > BACKGROUND_FROM:
            return self._upload_later(action, params, ctx, account, log, dedup, caller, local)
        try:
            result = await self.executor.execute(action, params, account=account)
        except TelegramActionError as e:
            self.activity.add(action, outcome="blocked" if _is_hard_rule(str(e)) else "failed", error=str(e), **log)
            raise
        self.activity.add(action, outcome="done", **log)
        if dedup is not None:
            self.sent_files.note(caller, *dedup, result)
        return result

    # --- files named by path ---
    async def _local_files(self, action: str, params: dict[str, Any]) -> tuple[LocalFile | None, list[LocalFile]]:
        """The top-level file and every file named inside a parameter (stickers: [{path, emoji}, ...]), each checked
        like the top-level one and made its resolved path. An action that reads the file into memory (all but
        send_file, which streams) is refused before asking when a file is over its limit."""
        top = await self._check_path(params)
        nested: list[LocalFile] = []
        for value in params.values():
            items = value if isinstance(value, (list, tuple)) else [value] if isinstance(value, dict) else []
            for item in items:
                if isinstance(item, dict):
                    found = await self._check_path(item)
                    if found is not None:
                        nested.append(found)
        if action != "send_file":
            limit = read_limit(action)
            for f in (top, *nested):
                if f is not None and f.size > limit:
                    raise TelegramActionError(too_big(action, f.size, limit))
        return top, nested

    async def _check_path(self, holder: dict[str, Any]) -> LocalFile | None:
        """A file given by `path` without inline data: checked (see the module docstring), `path` made the resolved
        one. None when it carries its data (or no path)."""
        data, path = holder.get("data"), holder.get("path")
        if (isinstance(data, str) and data) or not isinstance(path, str) or not path.strip():
            return None
        found = await asyncio.to_thread(self._find_local, path.strip())
        holder["path"] = str(found.path)
        return found

    async def _resolve_target(self, action: str, params: dict[str, Any], account: str | None) -> dict[str, Any] | None:
        """The chat the call acts on, resolved as the action will resolve it (exact names only for writes), so the
        approval names it and "Always" covers that chat only. None when the call names none."""
        primary = primary_target(params)
        describe = getattr(self.executor, "describe", None)
        if primary is None or describe is None:
            return None
        tool = CATALOG.tools[action]
        return await describe(primary[1], account=account, what=TARGET_WHAT.get(primary[0], "chat"),
                              loose=not tool.writes)

    def _own_folders(self) -> list[Path]:
        folders = [browser_download_dir()]
        workspace = getattr(getattr(self.harness, "paths", None), "workspace", None)
        if workspace is not None:
            folders.append(Path(workspace))
        return folders

    def _find_local(self, raw: str) -> LocalFile:
        own = own_file(raw, self._own_folders())
        if own is not None:
            return own
        pc_files = self.harness.components.get("pc_files") if self.harness is not None else None
        if pc_files is None:
            raise TelegramActionError(
                f"Can't read {raw}: files on the PC aren't available right now; pass the file's content as data."
            )
        try:
            found = pc_files.check_send(raw)
        except ValueError as e:
            raise TelegramActionError(f"Can't send {raw}: {e}") from None
        return LocalFile(Path(found.path), int(found.size), pc=True, mentioned=bool(found.mentioned))

    def _upload_later(
        self,
        action: str,
        params: dict[str, Any],
        ctx: ToolContext | None,
        account: str | None,
        log: dict[str, Any],
        dedup: tuple[str, str] | None,
        caller: str,
        local: LocalFile,
    ) -> dict[str, Any]:
        """Send a big file in the background; the chat is told how it went."""
        name = str(params.get("name") or local.path.name)
        target = str(params.get("chat") or "")
        size = size_text(local.size)
        if dedup is not None:
            self.sent_files.note(caller, *dedup, None, text=SentFiles.SENDING_NOTE)

        async def upload() -> None:
            self.harness.log("telegram", f"sending {name} ({size}) in the background")
            try:
                result = await self.executor.execute(action, params, account=account, timeout=upload_timeout(local.size))
            except Exception as e:  # noqa: BLE001 - whatever went wrong is reported to the chat
                error = str(e) or e.__class__.__name__
                if dedup is not None:
                    self.sent_files.forget(caller, *dedup)
                self.activity.add(action, outcome="blocked" if _is_hard_rule(error) else "failed", error=error, **log)
                await self._tell(ctx, tr("upload.failed", self.lang, name=name, chat=target, error=error[:300]),
                                 f"send_file: sending {name} ({size}) to {target} failed: {error[:300]}")
                return
            self.activity.add(action, outcome="done", **log)
            if dedup is not None:
                self.sent_files.note(caller, *dedup, result)
            title = ((result.get("chat") or {}).get("title") if isinstance(result, dict) else None) or target
            await self._tell(ctx, tr("upload.done", self.lang, name=name, size=size, chat=title),
                             f"send_file: {name} ({size}) was sent to {title}.")

        task = asyncio.get_running_loop().create_task(upload())
        self._uploads.add(task)
        task.add_done_callback(self._uploads.discard)
        return {
            "uploading": True,
            "name": name,
            "bytes": local.size,
            "chat": target,
            "note": f"{name} is {size}, so Dictator uploads it in the background (this can take a while); it tells this "
            "chat when it's sent or if it fails. Don't send it again or another way; carry on.",
        }

    async def _tell(self, ctx: ToolContext | None, user_text: str, agent_text: str) -> None:
        """How a background send went: a message in the chat that asked, and a note for the agent's next turn."""
        self.harness.log("telegram", agent_text)
        chat = ctx.chat if ctx else None
        if not chat:
            return
        add_note = getattr(getattr(self.harness, "turns", None), "add_note", None)
        if callable(add_note):
            try:
                add_note(chat, agent_text)
            except Exception:  # noqa: BLE001
                pass
        try:
            await self.harness.deliver(AssistantMessage(chat=chat, text=user_text))
        except Exception:  # noqa: BLE001 - the activity log has it either way
            pass

    async def _acting_grant(
        self,
        action: str,
        params: dict[str, Any],
        ctx: ToolContext | None,
        info: CallInfo,
        account: str | None,
        local: LocalFile | None = None,
    ) -> bool:
        """A run of an acting watch replying to one of its messages with a file Chrome downloaded during the run, in
        the chat it watches: allowed without asking (the user turned acting on). Sends exactly the bytes checked (or
        that very file, when given by path), under the downloaded file's name."""
        if ctx is None or not ctx.acting or ctx.source != "watch" or action not in ACTING_WRITES or info.bulk != 1:
            return False
        finder = getattr(self.harness.components.get("automation"), "acting_scope", None)
        scope = finder(ctx.session_key) if callable(finder) and ctx.session_key else None
        target, reply_to = params.get("chat"), params.get("reply_to")
        if scope is None or target in (None, "") or not isinstance(reply_to, int) or isinstance(reply_to, bool):
            return False
        if reply_to not in scope.messages or params.get("topic") not in (None, ""):
            return False
        if str(params.get("caption") or "").strip() or params.get("as") not in (None, "", "auto", "document"):
            return False
        if local is not None:
            fresh = await asyncio.to_thread(downloaded_during, local.path, browser_download_dir(), scope.started)
            if not fresh or not await self._same_chat(scope.chat, target, account):
                return False
            params["name"] = local.path.name
            return True
        raw = file_bytes(params)
        if not raw:
            return False
        found = await asyncio.to_thread(run_download, raw, browser_download_dir(), scope.started)
        if found is None or not await self._same_chat(scope.chat, target, account):
            return False
        params["data"] = base64.b64encode(raw).decode()
        params.pop("path", None)
        params["name"] = found.name
        return True

    async def _same_chat(self, watched: Any, target: Any, account: str | None) -> bool:
        qualified = re.fullmatch(r"(\d+):(.+)", str(watched))
        if qualified:
            if account != qualified[1]:
                return False
            watched = qualified[2]
        elif len(getattr(self.executor, "accounts", {})) > 1:
            return False  # a legacy acting watch has no account-scoped grant
        if same_chat_ref(watched, target):
            return True
        try:
            first = await self.executor.peer_id_of(watched, account=account)
            second = await self.executor.peer_id_of(target, account=account)
        except Exception:
            return False
        return first is not None and first == second

    async def _batch(self, params: dict[str, Any], ctx: ToolContext | None, account: str | None) -> Any:
        calls = params.get("calls")
        if not isinstance(calls, list) or not calls:
            raise TelegramActionError("batch: 'calls' must be a list of {name, arguments}")
        if len(calls) > 10:
            raise TelegramActionError("batch takes at most 10 calls")
        results = []
        for item in calls:
            if not isinstance(item, dict):
                results.append({"ok": False, "error": "each call must be {name, arguments}"})
                continue
            name = item.get("name") or item.get("tool") or item.get("tool_name")
            args = item.get("arguments") or item.get("args") or {}
            if not isinstance(name, str) or name == "batch" or not isinstance(args, dict):
                results.append({"name": name, "ok": False, "error": "each call needs a name (not batch) and arguments"})
                continue
            try:
                results.append(
                    {"name": name, "ok": True, "result": await self.run(name, args, ctx=ctx, account=account)}
                )
            except TelegramActionError as e:
                results.append({"name": name, "ok": False, "error": str(e)})
        return {"results": results}

    async def _approve(
        self,
        action: str,
        params: dict[str, Any],
        ctx: ToolContext | None,
        why: str,
        info: CallInfo,
        files: Sequence[LocalFile] = (),
        resolved: dict[str, Any] | None = None,
        account: str | None = None,
    ) -> None:
        tool = CATALOG.tools[action]
        lang = self.lang
        title = tr("confirm.title", lang, action=tool.title(lang))
        lines: list[str] = []
        facts = []
        if account is not None:
            acct = getattr(self.executor, "accounts", {}).get(account)
            account_label = f"{getattr(acct, 'display', '')} ({account})".strip()
            lines.append(f"Telegram · {account_label}")
            facts.append(("sheet.account", account_label))
        if resolved is not None:
            lines.append(tr("confirm.resolved", lang, title=resolved.get("title") or "?",
                            kind=resolved.get("type") or "chat", id=resolved.get("id")))
            chat_label = f"{resolved.get('title') or '?'} · {resolved.get('type') or 'chat'} · {resolved.get('id')}"
            facts.append(("sheet.chat", chat_label))
        if params.get("bot"):
            facts.append(("sheet.bot", show_value("bot", params["bot"])))
        details_start = len(lines)
        pc = [f for f in files if f.pc]
        top = params.get("path")
        nested_pc = [f for f in pc if str(f.path) != top]
        if nested_pc:  # first, in full: a long parameter below is cut at 1500 characters
            lines.append(tr("confirm.pc_files", lang, count=len(pc)))
            lines += [f"  {f.path} ({size_text(f.size)})" for f in pc]
        details = lines[details_start:]
        for key, value in params.items():
            if value not in (None, ""):
                detail = f"{key}: {show_value(key, value)}"
                lines.append(detail)
                if key != "bot":
                    details.append(detail)
        if pc and not nested_pc:
            lines.append(tr("confirm.pc_file", lang, size=size_text(pc[0].size)))
            details.append(lines[-1])
        notices_start = len(lines)
        said = (ctx.said if ctx else "").strip()
        if said:
            lines.append("")
            lines.append(tr("confirm.you_asked", lang, said=said[:500]))
        if ctx and ctx.tainted:
            lines.append(tr("confirm.tainted", lang))
        notices = [line for line in lines[notices_start:] if line]
        if ctx and ctx.source not in ("chat", "host", ""):
            lines.append(tr("confirm.automated", lang, source=ctx.source))
        if info.bulk > 5:
            lines.append(tr("confirm.bulk", lang, count=info.bulk if info.bulk < 10_000 else "∞"))
            notices.append(lines[-1])
        primary = primary_target(params)
        target = str(primary[1]) if primary else ""
        destructive = action in FULL_ACCESS_ASKS or info.bulk > 5 or (ctx is not None and ctx.tainted)
        request = ConfirmRequest(
            kind=action,
            title=title,
            text="\n".join(lines),
            action_label=tool.title(lang), facts=tuple(facts), source=(ctx.source if ctx else "") or "unknown",
            details=tuple(details), notices=tuple(notices),
            peer_context=(str(account), str(resolved["id"]), str(resolved.get("title") or resolved["id"]))
            if account and resolved and str(resolved.get("id", "")).lstrip("-").isdigit() else None,
            key=approval_key(action, params, resolved, files, account),
            allow_always=not destructive,
            remote_ok=action in REMOTE_ACTIONS,
            lifetime=APPROVAL_LIFETIME,
            chat=ctx.chat if ctx else None,
        )
        result = await self.harness.approvals.confirm(request)
        if result.answer == "approved":
            return
        log = dict(
            chat=target or None,
            detail=preview(params),
            chat_key=ctx.chat if ctx else None,
            source=(ctx.source if ctx else "host") or "agent",
        )
        if result.answer == "expired":
            self.activity.add(action, outcome="declined", error="not answered in time", **log)
            raise TelegramActionError(
                f"The user didn't answer the request to {action} in time, so nothing was done. "
                "Don't retry on your own; mention it if it still matters."
            )
        self.activity.add(action, outcome="declined", **log)
        raise TelegramActionError(f"The user declined {action}; nothing was done. Don't try another way.")


# ---------------------------------------------------------------------------------------------------------------------
# The tool service


class TelegramToolService:
    """contracts.ToolService `telegram` (study 01 §1.6: timeout 240, parallel reads)."""

    name = "telegram"
    timeout = 240
    parallel: list[str] = list(PARALLEL_READS)
    instructions = INSTRUCTIONS

    def __init__(self, harness: Any, gate: Gate):
        self.harness = harness
        self.gate = gate

    def _lockdown(self) -> bool:
        return self.gate._lockdown()

    def tools(self) -> list[dict[str, Any]]:
        available = self.gate.executor.available_actions()
        lockdown = self._lockdown()
        permissions = self.gate.store.load()
        out = []
        for name, tool in CATALOG.tools.items():
            if name not in available or (permissions.rule(name) == "deny"):
                continue
            if lockdown and decide(permissions, CallInfo(action=name, lockdown=True)).verdict == "deny":
                continue
            spec = tool.mcp()
            schema = spec["inputSchema"]
            schema["properties"] = {**schema["properties"], "account_id": {
                "type": "string", "description": "Signed-in Telegram user ID to use for this call."}}
            out.append(spec)
        out.append(ATTACHMENT_TOOL)
        return out

    async def call(self, action: str, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            if action == "open_attachment":
                return ToolResult(ok=True, result=self.open_attachment(str((args or {}).get("id", ""))))
            result = await self.gate.run(action, args or {}, ctx=ctx)
            hub = getattr(self.harness, "components", {}).get("automation")
            feed = getattr(getattr(hub, "runner", None), "monitor_feed", None)
            if feed is not None and ctx:
                with feed.lock:
                    run = feed.sessions.get(ctx.session_key)
                    if run:
                        feed.telegram(run[1], action, (args or {}).get("chat", ""), result)
            return ToolResult(ok=True, result=result)
        except TelegramActionError as e:
            return ToolResult(ok=False, error=str(e))

    def open_attachment(self, upload_id: str) -> dict[str, Any]:
        uploads = self.harness.components.get("uploads") if self.harness is not None else None
        if uploads is None:
            raise TelegramActionError("Attachments aren't available right now.")
        if not upload_id.startswith("up_"):
            raise TelegramActionError("open_attachment: 'id' is the attachment id from the message, like up_1a2b3c")
        upload = uploads.get(upload_id)
        if upload is None:
            raise TelegramActionError(f"No attachment {upload_id} (it may have expired).")
        out: dict[str, Any] = {
            "id": upload.id,
            "name": upload.name,
            "mime": upload.mime,
            "bytes": len(upload.data),
            "url": f"/harness/uploads/{upload.id}",
        }
        if len(upload.data) <= MAX_ATTACHMENT_INLINE:
            out["data"] = base64.b64encode(upload.data).decode()
        else:
            out["note"] = "Too big to pass inline; fetch it from url."
        return out
