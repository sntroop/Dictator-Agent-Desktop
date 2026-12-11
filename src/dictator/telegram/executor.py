"""TelethonExecutor: runs the agent's Telegram actions in the user's own account (replaces Telegram for macOS's
LocalAgentActionService, study 03 §5.1).

The executor only *executes*. Policy (Allow/Ask/Never, Full Access, Lockdown, plan turns, approvals) lives in
`service.Gate`; `TelethonExecutor.call` (the contracts.TelegramExecutor entry point for other areas) goes through that
gate too. What the executor itself guarantees on every action:

- hard rules on every chat it resolves: secret chats and 777000 never, `blockedChats` refused (`check_target`);
- Telegram's flood waits: a short one is waited out once, a long one becomes "Telegram asks to wait N s";
- its own write pacing (one write per second, 20 per minute) so the account doesn't look like a bot;
- model-readable errors (`TelegramActionError`).

Handlers live in `actions_*.py` and register with `@action(...)`. Each gets an `X` (this call's context) and `P`
(the parameters with typed getters).
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import re
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..contracts import TelegramActionError
from .catalog import CATALOG
from .permissions import TelegramPermissions, check_target

Handler = Callable[["X", "P"], Awaitable[Any]]


@dataclass
class Registered:
    fn: Handler
    needs: tuple[str, ...] = ()


HANDLERS: dict[str, Registered] = {}
UNAVAILABLE: dict[str, str] = {}

MACOS_ONLY = (
    "{action} only works inside Telegram for macOS (it drives that app's window, add-ons or widgets). "
    "On Windows Dictator acts on the user's Telegram account through its own connection, so this isn't "
    "available here. Tell the user plainly and don't retry it."
)
APP_SETTING = (
    "{action} is a setting of the Telegram app itself. Dictator on Windows has no access to Telegram "
    "Desktop's own settings; tell the user to change it in Telegram Desktop › Settings. Don't retry it."
)
NOT_ON_WINDOWS = (
    "{action} isn't available in Dictator for Windows yet (no local equivalent). Tell the user plainly "
    "and don't retry it."
)
LAYER = "{action} needs a newer Telegram API than this Dictator build has. Tell the user plainly and don't retry it."


def action(*names: str, needs: tuple[str, ...] = ()) -> Callable[[Handler], Handler]:
    """Register a handler for one or more action names. `needs`: TL functions like "channels.SearchPostsRequest"."""

    def wrap(fn: Handler) -> Handler:
        for name in names:
            HANDLERS[name] = Registered(fn, needs)
        return fn

    return wrap


def unavailable(reason: str, *names: str) -> None:
    for name in names:
        UNAVAILABLE[name] = reason


def tl_has(path: str) -> bool:
    from telethon.tl import functions

    module, _, name = path.rpartition(".")
    obj: Any = functions
    for part in module.split(".") if module else ():
        obj = getattr(obj, part, None)
        if obj is None:
            return False
    return hasattr(obj, name)


def tl(path: str) -> Any:
    """telethon.tl.functions.<module>.<Request> by dotted name (raises a model-readable error if missing)."""
    from telethon.tl import functions

    module, _, name = path.rpartition(".")
    obj: Any = getattr(functions, module, None) if module else functions
    cls = getattr(obj, name, None)
    if cls is None:
        raise TelegramActionError(f"This Dictator build's Telegram API has no {path}.")
    return cls


def tt(name: str) -> Any:
    from telethon.tl import types

    cls = getattr(types, name, None)
    if cls is None:
        raise TelegramActionError(f"This Dictator build's Telegram API has no type {name}.")
    return cls


# ---------------------------------------------------------------------------------------------------------------------
# Parameters


class P:
    """Typed, model-friendly access to an action's parameters."""

    def __init__(self, action: str, params: dict[str, Any]):
        self.action = action
        self.raw = {k: v for k, v in params.items() if not k.startswith("_")}

    def __contains__(self, key: str) -> bool:
        return self.raw.get(key) not in (None, "")

    def get(self, key: str, default: Any = None) -> Any:
        value = self.raw.get(key)
        return default if value is None else value

    def need(self, key: str) -> Any:
        value = self.raw.get(key)
        if value is None or value == "" or value == []:
            raise TelegramActionError(f"{self.action}: '{key}' is required")
        return value

    def str(self, key: str, default: str | None = None, *, required: bool = False) -> str | None:
        value = self.need(key) if required else self.raw.get(key)
        if value is None:
            return default
        return str(value)

    def int(
        self,
        key: str,
        default: int | None = None,
        *,
        required: bool = False,
        lo: int | None = None,
        hi: int | None = None,
    ) -> int | None:
        value = self.need(key) if required else self.raw.get(key)
        if value is None or value == "":
            return default
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise TelegramActionError(f"{self.action}: '{key}' must be a whole number") from None
        if lo is not None:
            number = max(lo, number)
        if hi is not None:
            number = min(hi, number)
        return number

    def float(self, key: str, *, required: bool = False) -> float | None:
        value = self.need(key) if required else self.raw.get(key)
        if value is None:
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            raise TelegramActionError(f"{self.action}: '{key}' must be a number") from None

    def bool(self, key: str, default: bool = False) -> bool:
        value = self.raw.get(key)
        if value is None:
            return default
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    def list(self, key: str, *, required: bool = False) -> list[Any]:
        value = self.need(key) if required else self.raw.get(key)
        if value is None or value == "":
            return []
        if isinstance(value, (list, tuple)):
            return list(value)
        if isinstance(value, str) and "," in value:
            return [v.strip() for v in value.split(",") if v.strip()]
        return [value]

    def ints(self, key: str, *, required: bool = False) -> list[int]:
        out = []
        for v in self.list(key, required=required):
            try:
                out.append(int(v))
            except (TypeError, ValueError):
                raise TelegramActionError(f"{self.action}: '{key}' must be a list of whole numbers") from None
        return out

    def date(self, key: str) -> dt.datetime | None:
        value = self.raw.get(key)
        if value in (None, ""):
            return None
        return parse_date(str(value), self.action, key)

    def _inline(self) -> bytes | None:
        """The inline `data` (base64) decoded, or None when the call has none."""
        data = self.raw.get("data")
        if not (isinstance(data, str) and data):
            return None
        try:
            return base64.b64decode(data, validate=False)
        except (ValueError, TypeError):
            raise TelegramActionError(f"{self.action}: 'data' is not valid base64") from None

    async def read_file(self) -> tuple[bytes, str]:
        """(bytes, name) from data (base64) or path, for actions that hold the whole file in memory (photos, stickers,
        stories, sounds, chat imports). A path is read on this PC (the gate checked it first), in a thread, and only up
        to the action's limit (`read_limit`), so a huge file can neither fill the memory nor stall the loop."""
        name = self.str("name") or ""
        limit = read_limit(self.action)
        raw = self._inline()
        if raw is not None:
            if len(raw) > limit:
                raise TelegramActionError(too_big(self.action, len(raw), limit))
            return raw, name or "file"
        path = self.raw.get("path")
        if isinstance(path, str) and path:
            file = Path(path)
            return await asyncio.to_thread(read_capped, file, limit, self.action), name or file.name
        raise TelegramActionError(f"{self.action}: give the file as 'data' (base64) or 'path'")

    def file_source(self) -> tuple[bytes | Path, str, int]:
        """(content, name, size) for a file to upload: inline data as bytes; a path on this PC (the gate checked it)
        as the Path itself, so Telethon streams it in parts instead of holding it in memory."""
        raw = self._inline()
        if raw is not None:
            return raw, self.str("name") or "file", len(raw)
        path = self.raw.get("path")
        if isinstance(path, str) and path:
            file = Path(path)
            try:
                size = file.stat().st_size if file.is_file() else -1
            except OSError:
                size = -1
            if size < 0:
                raise TelegramActionError(f"{self.action}: no file at {path}")
            return file, self.str("name") or file.name, size
        raise TelegramActionError(f"{self.action}: give the file as 'data' (base64) or 'path'")


MB = 1024 * 1024
# How much of a file an action may read into memory (send_file streams instead and has Telegram's own 2000 MB cap).
READ_LIMIT = 50 * MB
FILE_LIMITS = {
    "my_sticker_sets": 512 * 1024,       # Telegram: a sticker file is at most 512 KB (each one is read)
    "notification_sounds": 300 * 1024,   # Telegram: a notification sound is at most 300 KB
    "set_photo": 10 * MB,                # Telegram: photos up to 10 MB
    "contact_photo": 10 * MB,
    "post_story": 100 * MB,
    "edit_story": 100 * MB,
    "import_chat": 100 * MB,
}


def read_limit(action: str) -> int:
    return FILE_LIMITS.get(action, READ_LIMIT)


def too_big(action: str, size: int, limit: int) -> str:
    def text(n: int) -> str:
        return f"{max(1, round(n / 1024))} KB" if n < MB else f"{n / MB:.1f} MB"

    return f"{action}: the file is {text(size)}; {action} takes files up to {text(limit)}."


def read_capped(file: Path, limit: int, action: str) -> bytes:
    """A file's bytes, refusing one over `limit` without reading it all. Blocking: call it in a thread."""
    try:
        if not file.is_file():
            raise TelegramActionError(f"{action}: no file at {file}")
        size = file.stat().st_size
        if size > limit:
            raise TelegramActionError(too_big(action, size, limit))
        with open(file, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError as e:
        raise TelegramActionError(f"{action}: can't read {file}: {e.strerror or type(e).__name__}") from None
    if len(data) > limit:  # it grew since stat()
        raise TelegramActionError(too_big(action, len(data), limit))
    return data


def parse_date(value: str, action: str = "", key: str = "date") -> dt.datetime:
    text = value.strip().replace("Z", "+00:00")
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            day = dt.date.fromisoformat(text)
            return dt.datetime(day.year, day.month, day.day).astimezone()
        when = dt.datetime.fromisoformat(text)
    except ValueError:
        raise TelegramActionError(f"{action}: '{key}' must be an ISO date (YYYY-MM-DD or YYYY-MM-DDTHH:MM)") from None
    return when if when.tzinfo else when.astimezone()


def iso(value: Any) -> str | None:
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=dt.UTC)
        return value.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")
    return None


# ---------------------------------------------------------------------------------------------------------------------
# Serialization


def display_name(entity: Any) -> str:
    if entity is None:
        return ""
    title = getattr(entity, "title", None)
    if title:
        return str(title)
    parts = [getattr(entity, "first_name", None) or "", getattr(entity, "last_name", None) or ""]
    name = " ".join(p for p in parts if p).strip()
    if getattr(entity, "deleted", False) and not name:
        return "Deleted account"
    return name or (("@" + entity.username) if getattr(entity, "username", None) else str(getattr(entity, "id", "")))


def entity_kind(entity: Any) -> str:
    cls = type(entity).__name__
    if cls == "User":
        return "bot" if getattr(entity, "bot", False) else "user"
    if cls in ("Chat", "ChatForbidden"):
        return "group"
    if cls in ("Channel", "ChannelForbidden"):
        if getattr(entity, "megagroup", False) or getattr(entity, "gigagroup", False):
            return "forum" if getattr(entity, "forum", False) else "supergroup"
        return "channel"
    return cls.lower()


def peer_id(entity: Any) -> int | None:
    """Bot-API style id (-100… channels, -… basic groups)."""
    try:
        from telethon import utils

        return utils.get_peer_id(entity)
    except Exception:
        return getattr(entity, "id", None)


def chat_json(entity: Any, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"id": peer_id(entity), "title": display_name(entity), "type": entity_kind(entity)}
    username = getattr(entity, "username", None)
    if username:
        out["username"] = "@" + username
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


MEDIA_NAMES = {
    "MessageMediaPhoto": "photo",
    "MessageMediaDocument": "document",
    "MessageMediaGeo": "location",
    "MessageMediaGeoLive": "live_location",
    "MessageMediaVenue": "venue",
    "MessageMediaContact": "contact",
    "MessageMediaPoll": "poll",
    "MessageMediaDice": "dice",
    "MessageMediaWebPage": "link_preview",
    "MessageMediaGame": "game",
    "MessageMediaInvoice": "invoice",
    "MessageMediaStory": "story",
    "MessageMediaGiveaway": "giveaway",
    "MessageMediaToDo": "checklist",
    "MessageMediaPaidMedia": "paid_media",
}


def media_kind(msg: Any) -> str | None:
    media = getattr(msg, "media", None)
    if media is None:
        return None
    for attr, name in (
        ("voice", "voice"),
        ("video_note", "round_video"),
        ("sticker", "sticker"),
        ("gif", "gif"),
        ("video", "video"),
        ("audio", "audio"),
    ):
        try:
            if getattr(msg, attr, None):
                return name
        except Exception:
            pass
    name = MEDIA_NAMES.get(type(media).__name__, "media")
    if name == "document":
        return "file"
    return name


def message_json(msg: Any, *, chat: Any = None, short: bool = False) -> dict[str, Any]:
    sender = getattr(msg, "sender", None)
    out: dict[str, Any] = {
        "id": msg.id,
        "date": iso(getattr(msg, "date", None)),
        "from": "You" if getattr(msg, "out", False) else display_name(sender) or (display_name(chat) if chat else ""),
        "outgoing": bool(getattr(msg, "out", False)),
        "text": getattr(msg, "message", None) or getattr(msg, "text", None) or "",
        "has_media": getattr(msg, "media", None) is not None,
    }
    sender_id = getattr(msg, "sender_id", None)
    if sender_id is not None and not short:
        out["from_id"] = sender_id
    kind = media_kind(msg)
    if kind:
        out["media"] = kind
        file = getattr(msg, "file", None)
        if file is not None and not short:
            name = getattr(file, "name", None)
            if name:
                out["file_name"] = name
            size = getattr(file, "size", None)
            if size:
                out["file_size"] = size
    if type(getattr(msg, "action", None)).__name__ not in ("NoneType",):
        out["service"] = type(msg.action).__name__.removeprefix("MessageAction")
    fwd = getattr(msg, "fwd_from", None)
    if fwd is not None:
        out["forwarded_from"] = getattr(fwd, "from_name", None) or str(peer_of(getattr(fwd, "from_id", None)) or "")
    reply = getattr(msg, "reply_to", None)
    if reply is not None and not short:
        if getattr(reply, "reply_to_msg_id", None):
            out["reply_to"] = reply.reply_to_msg_id
        top = getattr(reply, "reply_to_top_id", None)
        if getattr(reply, "forum_topic", False):
            out["topic"] = top or reply.reply_to_msg_id
    if getattr(msg, "edit_date", None) and not short:
        out["edited"] = iso(msg.edit_date)
    if getattr(msg, "pinned", False):
        out["pinned"] = True
    reactions = getattr(msg, "reactions", None)
    if reactions is not None and not short:
        counts = []
        for r in getattr(reactions, "results", None) or []:
            emoji = getattr(r.reaction, "emoticon", None) or "custom"
            counts.append({"emoji": emoji, "count": r.count})
        if counts:
            out["reactions"] = counts
    buttons = getattr(msg, "buttons", None)
    if buttons and not short:
        out["buttons"] = [[getattr(b, "text", "") for b in row] for row in buttons]
    links = hidden_links(msg)
    if links and not short:
        out["links"] = links
    return out


def hidden_links(msg: Any) -> list[str]:
    """Addresses behind linked words (text links) and URL buttons, which the plain text doesn't show."""
    found: list[str] = []
    for entity in getattr(msg, "entities", None) or []:
        url = getattr(entity, "url", None)
        if type(entity).__name__ == "MessageEntityTextUrl" and isinstance(url, str) and url:
            found.append(url)
    markup = getattr(msg, "reply_markup", None)
    for row in getattr(markup, "rows", None) or []:
        for button in getattr(row, "buttons", None) or []:
            kind = getattr(button, "type", None)  # newer layers: KeyboardButton(text, type=InlineButtonTypeUrl(url))
            if type(kind).__name__ == "InlineButtonTypeUrl":
                url = getattr(kind, "url", None)
            elif type(button).__name__ == "KeyboardButtonUrl":
                url = getattr(button, "url", None)
            else:
                url = None
            if isinstance(url, str) and url:
                found.append(url)
    return list(dict.fromkeys(found))[:20]


def peer_of(peer: Any) -> int | None:
    if peer is None:
        return None
    try:
        from telethon import utils

        return utils.get_peer_id(peer)
    except Exception:
        return None


def to_plain(obj: Any, depth: int = 0) -> Any:
    """A TLObject (or anything) as JSON-able data, for actions that return Telegram's own structures."""
    if depth > 6:
        return None
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, bytes):
        return f"<{len(obj)} bytes>"
    if isinstance(obj, dt.datetime):
        return iso(obj)
    if isinstance(obj, (list, tuple)):
        return [to_plain(v, depth + 1) for v in obj[:200]]
    if isinstance(obj, dict):
        return {str(k): to_plain(v, depth + 1) for k, v in obj.items()}
    to_dict = getattr(obj, "to_dict", None)
    if callable(to_dict):
        try:
            data = to_dict()
        except Exception:
            data = None
        if isinstance(data, dict):
            return {
                k: to_plain(v, depth + 1)
                for k, v in data.items()
                if k
                not in (
                    "file_reference",
                    "access_hash",
                    "bytes",
                    "stripped_thumb",
                    "thumbs",
                    "video_thumbs",
                    "dc_id",
                    "attributes",
                    "status_emoji",
                    "phone_code_hash",
                )
            }
    return str(obj)


# ---------------------------------------------------------------------------------------------------------------------
# Rate limits


class WritePacer:
    """At most one write per `gap` seconds, and `per_minute` writes per rolling minute (all chats together)."""

    def __init__(
        self,
        gap: float = 1.0,
        per_minute: int = 20,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.gap = gap
        self.per_minute = per_minute
        self.clock = clock
        self.sleep = sleep
        self._times: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = self.clock()
            while self._times and now - self._times[0] > 60:
                self._times.popleft()
            if len(self._times) >= self.per_minute:
                wait = 60 - (now - self._times[0])
                if wait > 15:
                    raise TelegramActionError(
                        f"Dictator paces writes to protect the account ({self.per_minute} a minute). "
                        f"Wait about {int(wait)} s before the next one, or do fewer writes."
                    )
                await self.sleep(wait)
            elif self._times and now - self._times[-1] < self.gap:
                await self.sleep(self.gap - (now - self._times[-1]))
            self._times.append(self.clock())


async def flood_guarded(
    run: Callable[[], Awaitable[Any]], *, short_wait: int = 5, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
) -> Any:
    """Run a Telegram call; wait out one short flood wait; turn errors into model-readable text."""
    from telethon import errors

    for attempt in (1, 2):
        try:
            return await run()
        except errors.FloodWaitError as e:
            seconds = int(getattr(e, "seconds", 0) or 0)
            if attempt == 1 and seconds <= short_wait:
                await sleep(seconds + 0.5)
                continue
            raise TelegramActionError(
                f"Telegram asks to wait {seconds} s before doing this again (flood limit); "
                "try later and do fewer requests."
            ) from None
        except errors.SlowModeWaitError as e:
            raise TelegramActionError(f"Slow mode is on in this chat: wait {getattr(e, 'seconds', '?')} s.") from None
        except errors.RPCError as e:
            raise TelegramActionError(rpc_text(e)) from None
    raise TelegramActionError("Telegram kept asking to wait; try later.")


RPC_TEXTS = {
    "CHAT_WRITE_FORBIDDEN": "The user can't write in this chat.",
    "CHAT_ADMIN_REQUIRED": "This needs admin rights in that chat, which the user doesn't have.",
    "USER_PRIVACY_RESTRICTED": "That person's privacy settings don't allow this.",
    "MESSAGE_ID_INVALID": "There is no such message (check the message id and the chat).",
    "MESSAGE_NOT_MODIFIED": "Nothing changed: the new content is the same as the old.",
    "MESSAGE_AUTHOR_REQUIRED": "Only the author can edit this message.",
    "USERNAME_NOT_OCCUPIED": "No one has that username.",
    "USERNAME_INVALID": "That username isn't valid.",
    "PEER_ID_INVALID": "Telegram doesn't know that chat or person.",
    "CHANNEL_PRIVATE": "That channel is private or the user isn't in it.",
    "USER_BANNED_IN_CHANNEL": "The user is restricted from writing in public groups or channels.",
    "PREMIUM_ACCOUNT_REQUIRED": "This needs Telegram Premium.",
    "INVITE_HASH_EXPIRED": "That invite link has expired.",
    "USER_ALREADY_PARTICIPANT": "The user is already a member.",
    "USER_NOT_PARTICIPANT": "The user isn't a member of that chat.",
    "TOPIC_CLOSED": "That forum topic is closed.",
    "SCHEDULE_DATE_TOO_LATE": "The scheduled date is too far ahead.",
    "AUTH_KEY_UNREGISTERED": "The Telegram session ended. The user needs to sign in again in Dictator › Telegram.",
}


def rpc_text(e: Any) -> str:
    message = str(getattr(e, "message", "") or type(e).__name__)
    from_class = re.sub(r"(?<!^)(?=[A-Z])", "_", type(e).__name__.removesuffix("Error")).upper()
    for key, text in RPC_TEXTS.items():
        if key in message or key == from_class:
            return text
    return f"Telegram refused: {message if message not in ('FORBIDDEN', 'BAD_REQUEST') else from_class}"


# ---------------------------------------------------------------------------------------------------------------------
# Chat resolution

LINK_RE = re.compile(r"^(?:https?://)?(?:t(?:elegram)?\.me|telegram\.dog)/(.+)$", re.I)
TG_RE = re.compile(r"^tg://(resolve|privatepost|join|user|boost)\?(.+)$", re.I)


@dataclass
class LinkTarget:
    username: str | None = None
    invite: str | None = None
    channel_id: int | None = None
    post: int | None = None
    phone: str | None = None
    user_id: int | None = None


def parse_link(link: str) -> LinkTarget | None:
    text = link.strip()
    m = TG_RE.match(text)
    if m:
        from urllib.parse import parse_qs

        q = {k: v[0] for k, v in parse_qs(m.group(2)).items()}
        kind = m.group(1).lower()
        if kind == "resolve":
            post = q.get("post")
            return LinkTarget(
                username=q.get("domain"), phone=q.get("phone"), post=int(post) if post and post.isdigit() else None
            )
        if kind == "join":
            return LinkTarget(invite=q.get("invite"))
        if kind == "user":
            uid = q.get("id")
            return LinkTarget(user_id=int(uid) if uid and uid.isdigit() else None)
        if kind == "boost" and q.get("domain"):
            return LinkTarget(username=q.get("domain"))
        channel, post = q.get("channel"), q.get("post")
        return LinkTarget(
            channel_id=int(channel) if channel and channel.isdigit() else None,
            post=int(post) if post and post.isdigit() else None,
        )
    m = LINK_RE.match(text)
    if not m:
        return None
    path = m.group(1).split("?")[0].strip("/")
    parts = path.split("/")
    if parts[0].startswith("+") and len(parts[0]) > 1:
        rest = parts[0][1:]
        return LinkTarget(phone="+" + rest) if rest.isdigit() else LinkTarget(invite=rest)
    if parts[0] == "joinchat" and len(parts) > 1:
        return LinkTarget(invite=parts[1])
    if parts[0] == "c" and len(parts) >= 2 and parts[1].isdigit():
        post = parts[-1] if len(parts) >= 3 and parts[-1].isdigit() else None
        return LinkTarget(channel_id=int(parts[1]), post=int(post) if post else None)
    if parts[0] in ("s", "boost") and len(parts) >= 2 and parts[1]:  # t.me/s/<channel>: its web preview
        post = parts[2] if len(parts) >= 3 and parts[2].isdigit() else None
        return LinkTarget(username=parts[1], post=int(post) if post else None)
    if parts[0] in (
        "s",
        "addstickers",
        "addemoji",
        "addlist",
        "addtheme",
        "proxy",
        "socks",
        "share",
        "bg",
        "setlanguage",
        "login",
        "invoice",
        "$",
        "giftcode",
        "boost",
        "m",
        "nft",
        "contact",
    ):
        return LinkTarget()
    post = parts[-1] if len(parts) >= 2 and parts[-1].isdigit() else None
    return LinkTarget(username=parts[0], post=int(post) if post else None)


def fold(text: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).casefold().strip()


class ChatResolver:
    """Turns the agent's `chat` argument into a Telethon entity and applies the hard rules to it."""

    DIALOG_TTL = 60.0

    def __init__(self, client: Any, permissions: Callable[[], TelegramPermissions]):
        self.client = client
        self.permissions = permissions
        self._dialogs: tuple[float, list[Any]] | None = None

    async def dialogs(self, refresh: bool = False) -> list[Any]:
        now = time.monotonic()
        if refresh or self._dialogs is None or now - self._dialogs[0] > self.DIALOG_TTL:
            dialogs = await flood_guarded(lambda: self.client.get_dialogs(limit=500))
            self._dialogs = (now, list(dialogs))
        return self._dialogs[1]

    def forget(self) -> None:
        self._dialogs = None

    async def resolve(self, chat: Any, *, what: str = "chat", loose: bool = False) -> Any:
        """The chat `chat` names, with the hard rules applied. A title resolves to the chat with exactly that title,
        else the contact or username that is exactly it; only `loose` (reads) also accepts the one chat whose title
        merely contains it. Anything that could be another chat fails with the candidates, so a write never lands in
        a chat the agent only guessed."""
        entity = await self._find(chat, what, loose)
        self.guard(entity)
        return entity

    def guard(self, entity: Any) -> None:
        names: list[Any] = [display_name(entity), getattr(entity, "id", None)]
        if getattr(entity, "username", None):
            names.append(entity.username)
        for u in getattr(entity, "usernames", None) or []:
            names.append(getattr(u, "username", None))
        refusal = check_target(
            self.permissions(),
            peer_id=peer_id(entity),
            names=names,
            secret=type(entity).__name__.startswith("EncryptedChat"),
        )
        if refusal is None and getattr(entity, "id", None) == 777000 and type(entity).__name__ == "User":
            refusal = check_target(self.permissions(), peer_id=777000, names=[])
        if refusal:
            raise TelegramActionError(refusal)

    async def _find(self, chat: Any, what: str, loose: bool = False) -> Any:
        if chat is None or (isinstance(chat, str) and not chat.strip()):
            raise TelegramActionError(f'Say which {what}: "me", @username, id, link or its title.')
        if isinstance(chat, bool):
            raise TelegramActionError(f"Not a {what}: {chat}")
        if isinstance(chat, int):
            return await self._entity(chat)
        text = str(chat).strip()
        low = text.lower()
        if low in ("me", "self", "saved", "saved messages", "myself"):
            return await flood_guarded(lambda: self.client.get_me())
        if re.fullmatch(r"-?\d+", text):
            return await self._entity(int(text))
        if text.startswith("@"):
            return await self._entity(text)
        if re.fullmatch(r"\+\d[\d\s-]{5,}", text):
            return await self._entity(re.sub(r"[\s-]", "", text))
        link = parse_link(text)
        if link is not None:
            if link.username:
                return await self._entity(link.username)
            if link.phone:
                return await self._entity(link.phone)
            if link.channel_id:
                return await self._entity(int(f"-100{link.channel_id}"))
            if link.user_id:
                return await self._entity(link.user_id)
            if link.invite:
                return await self._invite(link.invite)
            raise TelegramActionError(f"That link isn't a {what}.")
        return await self._by_title(text, what, loose)

    async def _entity(self, ref: Any) -> Any:
        try:
            return await flood_guarded(lambda: self.client.get_entity(ref))
        except TelegramActionError:
            raise
        except ValueError:
            # Numeric ids work only for peers the session has seen: look in the dialogs too.
            if isinstance(ref, int):
                for d in await self.dialogs():
                    if peer_id(d.entity) == ref or getattr(d.entity, "id", None) == ref:
                        return d.entity
            raise TelegramActionError(
                f"Telegram doesn't know {ref!r}. Use @username, a link, or the exact title."
            ) from None

    async def _invite(self, invite: str) -> Any:
        result = await flood_guarded(lambda: self.client(tl("messages.CheckChatInviteRequest")(hash=invite)))
        chat = getattr(result, "chat", None)
        if chat is not None:
            return chat
        raise TelegramActionError(
            f'The user isn\'t in the chat behind that invite link ("{getattr(result, "title", "")}").'
            " join_chat with the link joins it."
        )

    async def _by_title(self, text: str, what: str, loose: bool = False) -> Any:
        wanted = fold(text.lstrip("@"))
        dialogs = await self.dialogs()
        # 1. a chat with exactly that title, 2. a chat or contact whose name or username is exactly it
        found = _unique(d.entity for d in dialogs if fold(display_name(d.entity)) == wanted)
        if not found:
            found = _unique(d.entity for d in dialogs if wanted in (fold(u) for u in usernames(d.entity)))
        if not found:
            found = await self._contacts(text, wanted)
        if len(found) == 1:
            return next(iter(found.values()))
        if found:
            raise TelegramActionError(
                f'Several chats match "{text}": {_names(found)}. Ask the user which one, then use its id.'
            )
        # 3. titles that only contain it: a guess, so only for reading, and only when there is just one
        close = _unique(d.entity for d in dialogs if wanted and wanted in fold(display_name(d.entity)))
        if not close:
            raise TelegramActionError(
                f'No {what} called "{text}" among the user\'s chats. Ask the user which one '
                "they mean, or use search_chats."
            )
        if loose and len(close) == 1:
            return next(iter(close.values()))
        if loose:
            raise TelegramActionError(
                f'Several chats match "{text}": {_names(close)}. Ask the user which one, then use its id.'
            )
        raise TelegramActionError(
            f'Which {what}? No chat is called exactly "{text}"; close matches: {_names(close)}. Ask the user which '
            "one they mean, then use its id."
        )

    async def _contacts(self, text: str, wanted: str) -> dict[Any, Any]:
        """The user's own contacts (not strangers from the global search) whose name or username is exactly it."""
        try:
            result = await flood_guarded(lambda: self.client(tl("contacts.SearchRequest")(q=text, limit=5)))
        except TelegramActionError:
            return {}
        mine = {peer_of(p) for p in getattr(result, "my_results", None) or []}
        return _unique(
            u
            for u in getattr(result, "users", None) or []
            if (getattr(u, "contact", False) or getattr(u, "mutual_contact", False) or peer_id(u) in mine)
            and (fold(display_name(u)) == wanted or wanted in (fold(n) for n in usernames(u)))
        )


def usernames(entity: Any) -> list[str]:
    names = [getattr(entity, "username", None)]
    names += [getattr(u, "username", None) for u in getattr(entity, "usernames", None) or []]
    return [n for n in names if isinstance(n, str) and n]


def _unique(entities: Any) -> dict[Any, Any]:
    out: dict[Any, Any] = {}
    for e in entities:
        out.setdefault(peer_id(e), e)
    return out


def _names(found: dict[Any, Any]) -> str:
    return ", ".join(f'"{display_name(e)}" (id {pid})' for pid, e in list(found.items())[:6])


# ---------------------------------------------------------------------------------------------------------------------
# One call's context


class X:
    """What a handler gets: the client, the resolver, the policy limits and helpers."""

    def __init__(self, executor: TelethonExecutor, account: Any, action: str):
        self.executor = executor
        self.account = account
        self.client = account.client
        self.action = action
        self.resolver: ChatResolver = account.resolver

    @property
    def harness(self) -> Any:
        return self.executor.harness

    @property
    def permissions(self) -> TelegramPermissions:
        return self.executor.permissions()

    @property
    def max_messages(self) -> int:
        return self.permissions.maxMessages

    def limit(self, p: P, default: int = 20, key: str = "limit", cap: int | None = None) -> int:
        top = cap if cap is not None else self.max_messages
        return p.int(key, default, lo=1, hi=max(1, top)) or default

    @property
    def loose(self) -> bool:
        """Reads may take the one chat whose title contains the name; writes need an exact match."""
        tool = CATALOG.get(self.action)
        return tool is not None and not tool.writes

    async def chat(self, ref: Any, what: str = "chat") -> Any:
        return await self.resolver.resolve(ref, what=what, loose=self.loose)

    async def user(self, ref: Any) -> Any:
        entity = await self.resolver.resolve(ref, what="person", loose=self.loose)
        if type(entity).__name__ != "User":
            raise TelegramActionError(f"{ref!r} is a chat, not a person.")
        return entity

    async def input(self, entity: Any) -> Any:
        return await self.client.get_input_entity(entity)

    async def call(self, request: Any) -> Any:
        return await flood_guarded(lambda: self.client(request))

    async def run(self, fn: Callable[[], Awaitable[Any]]) -> Any:
        return await flood_guarded(fn)

    async def write(self) -> None:
        """Pace a write (call before each write request)."""
        await self.executor.pacer.wait()
        self.resolver.forget()

    async def messages(self, entity: Any, ids: list[int]) -> list[Any]:
        found = await self.run(lambda: self.client.get_messages(entity, ids=ids))
        found = found if isinstance(found, list) else [found]
        missing = [i for i, m in zip(ids, found, strict=False) if m is None]
        if missing and len(missing) == len(ids):
            raise TelegramActionError(f'No message {", ".join(map(str, missing))} in "{display_name(entity)}".')
        return [m for m in found if m is not None]

    async def message(self, entity: Any, message_id: int) -> Any:
        return (await self.messages(entity, [message_id]))[0]


# ---------------------------------------------------------------------------------------------------------------------
# The executor


class TelethonExecutor:
    """contracts.TelegramExecutor on top of one or more TelegramAccount objects (account.py)."""

    def __init__(
        self,
        harness: Any,
        accounts: dict[str, Any] | None = None,
        permissions: Callable[[], TelegramPermissions] | None = None,
        gate: Any = None,
        pacer: WritePacer | None = None,
    ):
        self.harness = harness
        self.accounts: dict[str, Any] = accounts or {}
        self.default_account: str | None = next(iter(self.accounts), None)
        self.permissions = permissions or TelegramPermissions
        self.gate = gate  # service.Gate: policy for direct calls
        self.pacer = pacer or WritePacer()
        _load_handlers()

    # --- contracts.TelegramExecutor ---
    @property
    def connected(self) -> bool:
        account = self._account(None, required=False)
        return bool(account and account.connected)

    def available_actions(self) -> set[str]:
        return {name for name in CATALOG.tools if self.why_unavailable(name) is None}

    async def call(self, action: str, params: dict[str, Any], *, account: str | None = None) -> Any:
        """Direct call by another area (bot, fast path, /v1/telegram/<action>): the full policy applies."""
        if self.gate is not None:
            return await self.gate.run(action, params, ctx=None, account=account)
        return await self.execute(action, params, account=account)

    async def peer_id_of(self, chat: Any, *, account: str | None = None) -> int | None:
        """The resolved chat's peer id, or None when it can't be resolved (the gate's acting-watch check)."""
        acct = self._account(account, required=False)
        if acct is None:
            return None
        try:
            if not acct.connected:
                await acct.ensure_connected()
            resolver = getattr(acct, "resolver", None)
            if resolver is None:
                return None
            return peer_id(await resolver.resolve(chat))
        except Exception:
            return None

    async def folder_peers(self, account, folder_id):
        from .actions_core import folders, in_folder, visible_dialogs

        acct = self._account(account)
        if not acct.connected:
            await acct.ensure_connected()
        x = X(self, acct, "list_chats")
        selected = next((item for item in await folders(x) if item.id == folder_id), None)
        if selected is None:
            raise TelegramActionError("The assigned Telegram folder is unavailable.")
        return {peer_id(d.entity) for d in await visible_dialogs(x, refresh=True) if in_folder(selected, d)}

    async def describe(
        self, chat: Any, *, account: str | None = None, what: str = "chat", loose: bool = False
    ) -> dict[str, Any]:
        """{id, title, type[, username]} of the chat `chat` names, resolved exactly as the action will resolve it (the
        gate shows it in the approval and keys "Always" on its id). Raises TelegramActionError like the action would."""
        acct = self._account(account)
        if not acct.connected:
            await acct.ensure_connected()
        return chat_json(await acct.resolver.resolve(chat, what=what, loose=loose))

    # --- execution ---
    def add_account(self, key: str, account: Any) -> None:
        self.accounts[key] = account
        if self.default_account is None:
            self.default_account = key

    def account_inventory(self) -> dict[str, Any]:
        accounts = [
            {"id": key, "name": acct.display, "username": acct.username, "connected": acct.connected,
             "incoming_since_connection": getattr(acct, "received", 0)}
            for key, acct in self.accounts.items()
        ]
        return {"current": self.default_account, "accounts": accounts,
                "connected_count": sum(item["connected"] for item in accounts)}

    def _account(self, key: str | None, *, required: bool = True) -> Any:
        if key and "-" in key and not key.startswith("-"):
            key = key.split("-", 1)[0]  # assistant chat id "<accountId>-<conversation>"
        account = self.accounts.get(key or "") if key else None
        if account is None and not key:
            account = self.accounts.get(self.default_account or "")
        if account is None and required:
            raise TelegramActionError("No Telegram account is signed in. The user can sign in in Dictator › Telegram.")
        return account

    def why_unavailable(self, action: str) -> str | None:
        if action not in CATALOG:
            return f"unknown Telegram action {action}"
        if action in UNAVAILABLE:
            return UNAVAILABLE[action].format(action=action)
        handler = HANDLERS.get(action)
        if handler is None:
            return NOT_ON_WINDOWS.format(action=action)
        missing = [n for n in handler.needs if not tl_has(n)]
        if missing:
            return LAYER.format(action=action)
        return None

    async def execute(
        self, action: str, params: dict[str, Any], *, account: str | None = None, timeout: float | None = None
    ) -> Any:
        """Run one action with no policy beyond the hard rules (the gate already decided). `timeout` replaces the
        catalog's (a big file uploading in the background)."""
        reason = self.why_unavailable(action)
        if reason:
            raise TelegramActionError(reason)
        if action == "switch_account":
            selection = P(action, params or {})
            if selection.bool("count_only"):
                if selection.str("account"):
                    raise TelegramActionError("Use count_only without account to read the current count.")
                return {"connected_count": sum(acct.connected for acct in self.accounts.values())}
            if not selection.str("account"):
                return self.account_inventory()
        acct = self._account(account)
        if not acct.connected:
            await acct.ensure_connected()
        x = X(self, acct, action)
        p = P(action, params or {})
        timeout = timeout or CATALOG.timeout(action)
        try:
            return await asyncio.wait_for(HANDLERS[action].fn(x, p), timeout)
        except asyncio.TimeoutError:
            raise TelegramActionError(
                f"Telegram did not answer {action} in time ({timeout} s); check before trying again."
            ) from None
        except TelegramActionError:
            raise
        except Exception as e:  # a handler bug or an unexpected Telethon error: keep it model-readable
            from telethon import errors

            if isinstance(e, errors.RPCError):
                raise TelegramActionError(rpc_text(e)) from None
            raise TelegramActionError(f"{action} failed: {type(e).__name__}: {e}") from None


_loaded = False


def _load_handlers() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    from . import actions_account, actions_core, actions_groups, actions_organize, actions_unavailable  # noqa: F401  (registration)
