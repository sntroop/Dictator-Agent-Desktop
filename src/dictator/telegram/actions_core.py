"""Core actions: chats, folders, reading, search, writing, files, contacts, profile, deep links (study 03 §3.1-3.3)."""

from __future__ import annotations

import asyncio
import base64
import io
import os
import re
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from ..contracts import TelegramActionError
from .executor import (
    P,
    X,
    action,
    chat_json,
    display_name,
    entity_kind,
    flood_guarded,
    message_json,
    parse_link,
    peer_id,
    tl,
    tt,
)
from .message_filters import message_filter

MAX_FILE = 40 * 1024 * 1024
# Telegram's own upload caps: 4000 parts of 512 KB (2000 MB), twice that with Premium.
UPLOAD_LIMIT = 4000 * 512 * 1024
PREMIUM_UPLOAD_LIMIT = 2 * UPLOAD_LIMIT


# --- helpers ----------------------------------------------------------------------------------------------------------


def visible(x: X, entity: Any) -> bool:
    """False for chats the agent must never see (777000, secret chats, blocked chats)."""
    try:
        x.resolver.guard(entity)
        return True
    except TelegramActionError:
        return False


def text_of(value: Any) -> str:
    """DialogFilter.title is a plain str in older layers and TextWithEntities in newer ones."""
    return getattr(value, "text", value) or ""


async def folders(x: X) -> list[Any]:
    result = await x.call(tl("messages.GetDialogFiltersRequest")())
    items = getattr(result, "filters", result)
    return [f for f in items if type(f).__name__ in ("DialogFilter", "DialogFilterChatlist")]


async def find_folder(x: X, ref: Any) -> Any:
    items = await folders(x)
    text = str(ref).strip()
    for f in items:
        if text.isdigit() and f.id == int(text):
            return f
    if text.isdigit():
        raise TelegramActionError(f"No Telegram folder with id {text}.")
    wanted = text.casefold()
    matches = [f for f in items if text_of(f.title).casefold() == wanted] or [
        f for f in items if wanted and wanted in text_of(f.title).casefold()
    ]
    if len(matches) == 1:
        return matches[0]
    titles = ", ".join(f'"{text_of(f.title)}" (id {f.id})' for f in items) or "none"
    raise TelegramActionError(f'No single folder matches "{text}". The user\'s folders: {titles}.')


def _peer_ids(peers: list[Any]) -> set[int]:
    from telethon import utils

    out = set()
    for p in peers or []:
        try:
            out.add(utils.get_peer_id(p))
        except Exception:
            pass
    return out


def in_folder(f: Any, dialog: Any) -> bool:
    pid = peer_id(dialog.entity)
    if pid in _peer_ids(getattr(f, "exclude_peers", [])):
        return False
    if pid in _peer_ids(getattr(f, "include_peers", [])) | _peer_ids(getattr(f, "pinned_peers", [])):
        return True
    if type(f).__name__ == "DialogFilterChatlist":
        return False
    if getattr(f, "exclude_archived", False) and getattr(dialog, "archived", False):
        return False
    if getattr(f, "exclude_read", False) and not getattr(dialog, "unread_count", 0):
        return False
    if getattr(f, "exclude_muted", False) and is_muted(dialog):
        return False
    kind = entity_kind(dialog.entity)
    e = dialog.entity
    if kind == "user":
        return bool(getattr(f, "contacts", False) and getattr(e, "contact", False)) or bool(
            getattr(f, "non_contacts", False) and not getattr(e, "contact", False)
        )
    if kind == "bot":
        return bool(getattr(f, "bots", False))
    if kind == "channel":
        return bool(getattr(f, "broadcasts", False))
    return bool(getattr(f, "groups", False))


def is_muted(dialog: Any) -> bool:
    import datetime as dt

    settings = getattr(getattr(dialog, "dialog", None), "notify_settings", None)
    until = getattr(settings, "mute_until", None)
    if until is None:
        return False
    if isinstance(until, dt.datetime):
        return until > dt.datetime.now(dt.UTC)
    return bool(until)


def dialog_json(d: Any) -> dict[str, Any]:
    out = chat_json(d.entity, unread=getattr(d, "unread_count", 0) or 0)
    if getattr(d, "unread_mentions_count", 0):
        out["mentions"] = d.unread_mentions_count
    if getattr(d, "pinned", False):
        out["pinned"] = True
    if getattr(d, "archived", False):
        out["archived"] = True
    if is_muted(d):
        out["muted"] = True
    if getattr(getattr(d, "dialog", None), "unread_mark", False):
        out["marked_unread"] = True
    return out


async def visible_dialogs(x: X, *, refresh: bool = False) -> list[Any]:
    return [d for d in await x.resolver.dialogs(refresh=refresh) if visible(x, d.entity)]


def unread_of(dialogs: list[Any], entity: Any) -> int:
    pid = peer_id(entity)
    for d in dialogs:
        if peer_id(d.entity) == pid:
            return getattr(d, "unread_count", 0) or 0
    return 0


SEARCH_FILTERS = {
    "photo": "InputMessagesFilterPhotos",
    "video": "InputMessagesFilterVideo",
    "file": "InputMessagesFilterDocument",
    "link": "InputMessagesFilterUrl",
    "url": "InputMessagesFilterUrl",
    "voice": "InputMessagesFilterVoice",
    "music": "InputMessagesFilterMusic",
    "gif": "InputMessagesFilterGif",
    "poll": "InputMessagesFilterPoll",
    "pinned": "InputMessagesFilterPinned",
    "round": "InputMessagesFilterRoundVideo",
    "mention": "InputMessagesFilterMyMentions",
}


# --- batch (direct executor use; the service's Gate runs batch itself, checking each call's rule) --------------


@action("batch")
async def batch(x: X, p: P) -> Any:
    calls = p.list("calls", required=True)
    if len(calls) > 10:
        raise TelegramActionError("batch takes at most 10 calls")
    results = []
    for item in calls:
        name = item.get("name") or item.get("tool") or item.get("tool_name") if isinstance(item, dict) else None
        args = (item.get("arguments") or item.get("args") or {}) if isinstance(item, dict) else {}
        if not name or name == "batch":
            results.append({"ok": False, "error": "each call needs a name (not batch)"})
            continue
        try:
            results.append(
                {"name": name, "ok": True, "result": await x.executor.call(name, args, account=x.account.key)}
            )
        except TelegramActionError as e:
            results.append({"name": name, "ok": False, "error": str(e)})
    return {"results": results}


# --- chats and folders -----------------------------------------------------------------------------------------------


@action("list_chats")
async def list_chats(x: X, p: P) -> Any:
    limit = x.limit(p, 30, cap=200)
    if "folder" in p:
        f = await find_folder(x, p.get("folder"))
        dialogs = [d for d in await visible_dialogs(x, refresh=True) if in_folder(f, d)]
    elif p.bool("archived"):
        found = await x.run(lambda: x.client.get_dialogs(limit=limit + 10, archived=True))
        dialogs = [d for d in found if visible(x, d.entity)]
    else:
        dialogs = [d for d in await visible_dialogs(x, refresh=True) if not getattr(d, "archived", False)]
    return [dialog_json(d) for d in dialogs[:limit]]


@action("search_chats")
async def search_chats(x: X, p: P) -> Any:
    from .executor import fold

    query = p.str("query", required=True) or ""
    limit = x.limit(p, 20, cap=50)
    wanted = fold(query.lstrip("@"))
    results: dict[Any, dict[str, Any]] = {}
    for d in await visible_dialogs(x):
        name = fold(display_name(d.entity))
        user = fold(getattr(d.entity, "username", None) or "")
        if wanted in name or (user and wanted in user):
            results[peer_id(d.entity)] = {**dialog_json(d), "member": True}
    if len(results) < limit:
        found = await x.call(tl("contacts.SearchRequest")(q=query, limit=limit))
        for e in list(getattr(found, "chats", [])) + list(getattr(found, "users", [])):
            if peer_id(e) not in results and visible(x, e):
                results[peer_id(e)] = chat_json(e, member=not getattr(e, "left", True) if hasattr(e, "left") else None)
    return {"results": list(results.values())[:limit]}


@action("unread_count")
async def unread_count(x: X, p: P) -> Any:
    dialogs = await visible_dialogs(x, refresh=True)
    unread = [d for d in dialogs if (getattr(d, "unread_count", 0) or 0) > 0]
    return {
        "messages": sum(d.unread_count for d in unread),
        "chats": len(unread),
        "mentions": sum(getattr(d, "unread_mentions_count", 0) or 0 for d in dialogs),
    }


@action("unread_chats")
async def unread_chats(x: X, p: P) -> Any:
    limit = x.limit(p, 15, cap=50)
    per_chat = p.int("messages", 3, lo=0, hi=min(10, x.max_messages)) or 0
    dialogs = [
        d
        for d in await visible_dialogs(x, refresh=True)
        if (getattr(d, "unread_count", 0) or 0) > 0 or getattr(getattr(d, "dialog", None), "unread_mark", False)
    ]
    out = []
    for d in dialogs[:limit]:
        item = dialog_json(d)
        count = min(per_chat, max(1, d.unread_count or 1))
        if count:
            msgs = await x.run(lambda d=d, count=count: x.client.get_messages(d.entity, limit=count))
            item["messages"] = [message_json(m, chat=d.entity, short=True) for m in msgs]
        out.append(item)
    return {"chats": out, "total_chats": len(dialogs)}


@action("list_folders")
async def list_folders(x: X, p: P) -> Any:
    out = []
    dialogs = await visible_dialogs(x)
    by_id = {peer_id(d.entity): d.entity for d in dialogs}
    for f in await folders(x):
        includes = [by_id.get(i) for i in _peer_ids(getattr(f, "include_peers", []))]
        item: dict[str, Any] = {
            "id": f.id,
            "title": text_of(f.title),
            "emoji": getattr(f, "emoticon", None) or None,
            "shared": type(f).__name__ == "DialogFilterChatlist",
            "chats": [display_name(e) for e in includes if e is not None][:30],
        }
        flags = [
            k
            for k in (
                "contacts",
                "non_contacts",
                "groups",
                "broadcasts",
                "bots",
                "exclude_muted",
                "exclude_read",
                "exclude_archived",
            )
            if getattr(f, k, False)
        ]
        if flags:
            item["includes"] = flags
        item["count"] = sum(1 for d in dialogs if in_folder(f, d))
        out.append(item)
    return {"folders": out}


@action("chat_info")
async def chat_info(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    kind = entity_kind(entity)
    info = chat_json(entity)
    if kind in ("user", "bot"):
        full = await x.call(tl("users.GetFullUserRequest")(await x.input(entity)))
        fu = full.full_user
        info.update(
            {
                "first_name": entity.first_name,
                "last_name": entity.last_name,
                "is_contact": bool(entity.contact),
                "bio": fu.about or "",
                "common_groups": fu.common_chats_count,
                "blocked": bool(fu.blocked),
                "premium": bool(getattr(entity, "premium", False)),
                "verified": bool(entity.verified),
                "scam": bool(entity.scam),
                "fake": bool(entity.fake),
                "is_self": bool(entity.is_self),
                "last_seen": status_text(entity.status),
            }
        )
        if entity.phone and entity.contact:
            info["phone"] = "+" + entity.phone
        if getattr(fu, "birthday", None):
            b = fu.birthday
            info["birthday"] = f"{b.year or '????'}-{b.month:02d}-{b.day:02d}"
        if kind == "bot" and getattr(fu, "bot_info", None):
            info["bot_description"] = fu.bot_info.description
        info["is_member"] = True
    elif type(entity).__name__ == "Chat":
        full = await x.call(tl("messages.GetFullChatRequest")(entity.id))
        info.update(
            {
                "about": full.full_chat.about or "",
                "members": entity.participants_count,
                "is_member": not entity.left and not entity.deactivated,
            }
        )
    else:
        full = await x.call(tl("channels.GetFullChannelRequest")(await x.input(entity)))
        fc = full.full_chat
        info.update(
            {
                "about": fc.about or "",
                "members": fc.participants_count,
                "admins": fc.admins_count,
                "online": getattr(fc, "online_count", None),
                "is_member": not entity.left,
                "forum": bool(getattr(entity, "forum", False)),
                "verified": bool(entity.verified),
                "scam": bool(entity.scam),
                "fake": bool(entity.fake),
                "linked_chat": fc.linked_chat_id,
                "slow_mode": fc.slowmode_seconds,
                "creator": bool(entity.creator),
                "admin": entity.admin_rights is not None,
            }
        )
    info["unread"] = unread_of(await x.resolver.dialogs(), entity)
    return info


def status_text(status: Any) -> str | None:
    name = type(status).__name__
    if name == "UserStatusOnline":
        return "online"
    if name == "UserStatusOffline":
        from .executor import iso

        return iso(status.was_online)
    return {
        "UserStatusRecently": "recently",
        "UserStatusLastWeek": "within a week",
        "UserStatusLastMonth": "within a month",
        "UserStatusEmpty": None,
    }.get(name, None)


# --- reading ----------------------------------------------------------------------------------------------------------


@action("read_messages")
async def read_messages(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    limit = x.limit(p, 20)
    kwargs: dict[str, Any] = {"limit": limit}
    if p.int("before"):
        kwargs["offset_id"] = p.int("before")
    if p.int("after"):
        kwargs["min_id"] = p.int("after")
    day = p.date("date")
    if day is not None:
        import datetime as dt

        kwargs["offset_date"] = day + dt.timedelta(days=1) if (day.hour, day.minute) == (0, 0) else day
    if p.int("topic"):
        kwargs["reply_to"] = p.int("topic")
    advanced = any(k in p for k in ("oldest", "since", "until", "types", "from", "forwarded", "forwarded_from", "audience"))
    if advanced:
        forward = bool(p.bool("oldest") or p.int("after"))
        if forward:
            kwargs["reverse"] = True
        kwargs["limit"] = 500
        matches = await message_filter(x, p)
        scanned = await x.run(lambda: x.client.get_messages(entity, **kwargs))
        found = []
        last = None
        for msg in scanned:
            last = msg.id
            if matches(msg):
                found.append(message_json(msg, chat=entity))
                if len(found) == limit:
                    break
        result = {"chat": chat_json(entity), "messages": found if forward else list(reversed(found))}
        if last is not None and (len(found) == limit or len(scanned) == 500):
            result["next_after" if forward else "next_before"] = last
            result["scan_limit_reached"] = len(scanned) == 500 and last == scanned[-1].id
        return result
    msgs = await x.run(lambda: x.client.get_messages(entity, **kwargs))
    dialogs = await x.resolver.dialogs()
    return {
        "chat": chat_json(entity, unread=unread_of(dialogs, entity)),
        "messages": [message_json(m, chat=entity) for m in msgs],
    }


@action("get_messages")
async def get_messages(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    ids = p.ints("message_ids", required=True)[: x.max_messages]
    msgs = await x.messages(entity, ids)
    return {"chat": chat_json(entity), "messages": [message_json(m, chat=entity) for m in msgs]}


@action("message_context")
async def message_context(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    mid = p.int("message_id", required=True)
    around = p.int("around", 5, lo=1, hi=max(1, x.max_messages // 2))
    older = await x.run(lambda: x.client.get_messages(entity, limit=around, offset_id=mid))
    newer = await x.run(lambda: x.client.get_messages(entity, limit=around, min_id=mid, reverse=True))
    center = await x.messages(entity, [mid])
    seen: dict[int, Any] = {}
    for m in list(older) + center + list(newer):
        seen[m.id] = m
    return {
        "chat": chat_json(entity),
        "message_id": mid,
        "messages": [message_json(seen[i], chat=entity) for i in sorted(seen)],
    }


@action("read_comments")
async def read_comments(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    mid = p.int("message_id", required=True)
    limit = x.limit(p, 20)
    msgs = await x.run(lambda: x.client.get_messages(entity, reply_to=mid, limit=limit))
    return {"chat": chat_json(entity), "post": mid, "comments": [message_json(m) for m in msgs]}


@action("search_messages")
async def search_messages(x: X, p: P) -> Any:
    query = p.str("query", "") or ""
    limit = x.limit(p, 20, cap=min(50, x.max_messages))
    kwargs: dict[str, Any] = {"limit": limit}
    if query:
        kwargs["search"] = query
    kind = p.str("type")
    if kind:
        if kind not in SEARCH_FILTERS:
            raise TelegramActionError(f"type must be one of {', '.join(SEARCH_FILTERS)}")
        kwargs["filter"] = tt(SEARCH_FILTERS[kind])
    entity = await x.chat(p.get("chat")) if "chat" in p else None
    advanced = any(k in p for k in ("since", "until", "types", "forwarded", "forwarded_from", "offset", "context"))
    advanced = advanced or p.str("from") in ("me", "others")
    if "from" in p and p.str("from") not in ("me", "others"):
        if entity is None:
            raise TelegramActionError("search_messages: 'from' needs a 'chat' too")
        kwargs["from_user"] = await x.chat(p.get("from"), what="sender")
    if p.int("topic") and entity is not None:
        kwargs["reply_to"] = p.int("topic")
    if not query and not kind and "from" not in p and not (advanced and entity is not None):
        raise TelegramActionError("search_messages: give a query, a type or a sender")
    if advanced and entity is None and not (query or kind):
        raise TelegramActionError("A chat, search text or media type is required")
    matches = await message_filter(x, p) if advanced else None
    offset = p.int("offset", 0, lo=0, hi=1000) or 0
    if advanced:
        kwargs["limit"] = offset + 500
    msgs = await x.run(lambda: x.client.get_messages(entity, **kwargs))
    results = []
    scanned = offset
    for m in msgs[offset:]:
        scanned += 1
        chat = entity or getattr(m, "chat", None)
        if entity is None and (chat is None or not visible(x, chat)):
            continue
        if matches and not matches(m):
            continue
        item = message_json(m, chat=chat)
        item["chat"] = chat_json(chat) if chat is not None else {"id": peer_id(m.peer_id)}
        results.append(item)
        if len(results) == limit:
            break
    context = p.int("context", 0, lo=0, hi=5) or 0
    if context:
        for item in results[:3]:
            target = entity or await x.chat(item["chat"]["id"])
            mid = item["id"]
            before = await x.run(lambda target=target, mid=mid: x.client.get_messages(target, limit=context, offset_id=mid))
            after = await x.run(lambda target=target, mid=mid: x.client.get_messages(target, limit=context, min_id=mid, reverse=True))
            item["context"] = [message_json(m, chat=target) for m in [*reversed(before), *after]]
    result = {"results": results, "query": query}
    if advanced:
        result["more"] = scanned < 1000 and (scanned < len(msgs) or len(msgs) == kwargs["limit"])
        if result["more"]:
            result["next_offset"] = scanned
    return result


@action("list_topics")
async def list_topics(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    limit = x.limit(p, 30, cap=100)
    query = p.str("query")
    if not getattr(entity, "forum", False):
        raise TelegramActionError(f'"{display_name(entity)}" isn\'t a forum: it has no topics.')
    try:
        req = tl("messages.GetForumTopicsRequest")(
            peer=await x.input(entity), offset_date=None, offset_id=0, offset_topic=0, limit=limit, q=query
        )
    except TelegramActionError:
        req = tl("channels.GetForumTopicsRequest")(
            channel=await x.input(entity), offset_date=None, offset_id=0, offset_topic=0, limit=limit, q=query
        )
    result = await x.call(req)
    topics = []
    for t in getattr(result, "topics", []):
        if type(t).__name__ != "ForumTopic":
            continue
        topics.append(
            {
                "id": t.id,
                "title": t.title,
                "closed": bool(t.closed),
                "pinned": bool(t.pinned),
                "hidden": bool(getattr(t, "hidden", False)),
                "unread": t.unread_count,
                "mentions": t.unread_mentions_count,
            }
        )
    return {"chat": chat_json(entity), "topics": topics}


@action("resolve_link")
async def resolve_link(x: X, p: P) -> Any:
    link = p.str("link", required=True) or ""
    target = parse_link(link)
    if target is None:
        raise TelegramActionError("Not a Telegram link (t.me/… or tg://…).")
    if target.invite:
        result = await x.call(tl("messages.CheckChatInviteRequest")(hash=target.invite))
        if getattr(result, "chat", None) is not None:
            x.resolver.guard(result.chat)
            return {"chat": chat_json(result.chat, is_member=True)}
        return {
            "invite": {
                "title": getattr(result, "title", ""),
                "about": getattr(result, "about", None),
                "members": getattr(result, "participants_count", None),
                "channel": bool(getattr(result, "broadcast", False)),
                "request_needed": bool(getattr(result, "request_needed", False)),
            },
            "is_member": False,
        }
    entity = await x.chat(link)
    out: dict[str, Any] = {"chat": chat_json(entity)}
    if target.post:
        msg = await x.message(entity, target.post)
        out["message"] = message_json(msg, chat=entity)
    return out


@action("read_draft")
async def read_draft(x: X, p: P) -> Any:
    if "chat" in p:
        entity = await x.chat(p.get("chat"))
        draft = await x.run(lambda: x.client.get_drafts(entity))
        return {"chat": chat_json(entity), "text": getattr(draft, "text", "") or ""}
    drafts = await x.run(lambda: x.client.get_drafts())
    out = []
    for d in drafts:
        entity = getattr(d, "entity", None)
        if entity is None or not visible(x, entity) or not getattr(d, "text", ""):
            continue
        out.append({"chat": chat_json(entity), "text": d.text})
    return {"drafts": out}


# --- writing ----------------------------------------------------------------------------------------------------------


def sent_json(entity: Any, msg: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"chat": chat_json(entity)}
    if isinstance(msg, list):
        out["message_ids"] = [m.id for m in msg if m is not None]
    elif msg is not None:
        out["message_id"] = msg.id
        if getattr(msg, "date", None) is not None:
            from .executor import iso

            out["date"] = iso(msg.date)
    return out


@action("send_message")
async def send_message(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    text = p.str("text", required=True) or ""
    if len(text) > 4096:
        raise TelegramActionError("The text is longer than Telegram's 4096 characters: split it into several messages.")
    kwargs: dict[str, Any] = {"silent": p.bool("silent"), "link_preview": p.bool("link_preview", True)}
    reply_to = p.int("reply_to") or p.int("topic")
    if reply_to:
        kwargs["reply_to"] = reply_to
    when = p.date("schedule_at") or p.date("schedule")
    online, quote, effect = p.bool("when_online"), p.str("quote"), p.str("effect")
    if (online or effect) and entity_kind(entity) != "user":
        raise TelegramActionError("when_online and effects require a one-to-one chat with a person")
    if online and when is not None:
        raise TelegramActionError("Choose either when_online or a scheduled time")
    if online:
        when = 0x7FFFFFFE  # Telegram's schedule_date sentinel for delivery when the peer comes online.
    if quote or effect:
        from .actions_organize import random_id, sent_id

        offset = None
        if quote:
            if not p.int("reply_to"):
                raise TelegramActionError("quote requires reply_to")
            parent = await x.message(entity, reply_to)
            body = getattr(parent, "message", "") or ""
            position = body.find(quote)
            if position < 0:
                raise TelegramActionError("The quote must be an exact part of the original message")
            offset = len(body[:position].encode("utf-16-le")) // 2
        effect_id = None
        if effect:
            effects = await x.call(tl("messages.GetAvailableEffectsRequest")(hash=0))
            options = {e.emoticon.replace("\ufe0f", ""): e.id for e in effects.effects}
            effect_id = options.get(effect.replace("\ufe0f", ""))
            if effect_id is None:
                raise TelegramActionError("Available message effects: " + ", ".join(options))
        reply = (tt("InputReplyToMessage")(reply_to_msg_id=reply_to, top_msg_id=p.int("topic"),
                                           quote_text=quote, quote_offset=offset) if reply_to else None)
        request = tl("messages.SendMessageRequest")(peer=await x.input(entity), message=text, random_id=random_id(),
                                                    reply_to=reply, silent=kwargs["silent"], effect=effect_id,
                                                    schedule_date=when, no_webpage=not kwargs["link_preview"])
        await x.write()
        response = await x.call(request)
        mid = sent_id(response)
        return {"chat": chat_json(entity), **({"message_id": mid} if mid is not None else {}),
                **({"scheduled": True} if when is not None else {})}
    if when is not None:
        kwargs["schedule"] = when
    await x.write()
    msg = await x.run(lambda: x.client.send_message(entity, text, **kwargs))
    out = sent_json(entity, msg)
    if when is not None:
        out["scheduled"] = True
    return out


@action("edit_message")
async def edit_message(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    mid = p.int("message_id", required=True)
    text = p.str("text", required=True) or ""
    await x.write()
    msg = await x.run(lambda: x.client.edit_message(entity, mid, text))
    return sent_json(entity, msg)


@action("delete_messages")
async def delete_messages(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    ids = p.ints("message_ids", required=True)
    if len(ids) > 100:
        raise TelegramActionError("Delete at most 100 messages at once.")
    await x.write()
    result = await x.run(lambda: x.client.delete_messages(entity, ids, revoke=p.bool("for_everyone", True)))
    count = sum(getattr(r, "pts_count", 0) for r in (result or []))
    return {"chat": chat_json(entity), "deleted": count or len(ids), "message_ids": ids}


@action("forward_messages")
async def forward_messages(x: X, p: P) -> Any:
    source = await x.chat(p.need("from_chat"))
    target = await x.chat(p.need("to_chat"))
    ids = p.ints("message_ids", required=True)
    if len(ids) > 100:
        raise TelegramActionError("Forward at most 100 messages at once.")
    await x.write()
    msgs = await x.run(
        lambda: x.client.forward_messages(
            target, ids, source, silent=p.bool("silent"), drop_author=p.bool("hide_author")
        )
    )
    out = sent_json(target, msgs if isinstance(msgs, list) else [msgs])
    out["from_chat"] = chat_json(source)
    return out


@action("draft_message")
async def draft_message(x: X, p: P) -> Any:
    from telethon.extensions import markdown

    entity = await x.chat(p.need("chat"))
    text, entities = markdown.parse(p.str("text", required=True) or "")
    reply_to = None
    if p.int("reply_to") or p.int("topic"):
        reply_to = tt("InputReplyToMessage")(
            reply_to_msg_id=p.int("reply_to") or p.int("topic"),
            top_msg_id=p.int("topic") if p.int("reply_to") else None,
        )
    await x.call(
        tl("messages.SaveDraftRequest")(
            peer=await x.input(entity), message=text, entities=entities or None, reply_to=reply_to
        )
    )
    return {
        "chat": chat_json(entity),
        "draft": True,
        "note": "The text is in the chat's input field in Telegram; nothing was sent.",
    }


@action("react")
async def react(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    mid = p.int("message_id", required=True)
    emoji = p.str("emoji")
    reaction = [tt("ReactionEmoji")(emoticon=emoji)] if emoji else []
    await x.write()
    await x.call(tl("messages.SendReactionRequest")(peer=await x.input(entity), msg_id=mid, reaction=reaction))
    return {"chat": chat_json(entity), "message_id": mid, "reaction": emoji or None}


@action("pin_message")
async def pin_message(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    mid = p.int("message_id", required=True)
    await x.write()
    if p.bool("unpin"):
        await x.run(lambda: x.client.unpin_message(entity, mid))
    else:
        await x.run(lambda: x.client.pin_message(entity, mid, notify=not p.bool("silent")))
    return {"chat": chat_json(entity), "message_id": mid, "pinned": not p.bool("unpin")}


@action("unpin_all")
async def unpin_all(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    await x.write()
    await x.call(tl("messages.UnpinAllMessagesRequest")(peer=await x.input(entity), top_msg_id=p.int("topic")))
    return {"chat": chat_json(entity), "unpinned": "all"}


# --- files ------------------------------------------------------------------------------------------------------------


@action("send_file")
async def send_file(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    content, name, size = p.file_source()
    if not size:
        raise TelegramActionError("The file is empty.")
    if size > UPLOAD_LIMIT:
        me = await x.run(lambda: x.client.get_me())
        premium = bool(getattr(me, "premium", False))
        if size > (PREMIUM_UPLOAD_LIMIT if premium else UPLOAD_LIMIT):
            raise TelegramActionError(
                f"The file is {mb(size)}; Telegram takes files up to "
                + ("4000 MB (with Premium)." if premium else "2000 MB (4000 MB with Telegram Premium).")
            )
    how = p.str("as", "auto")
    kwargs: dict[str, Any] = {"caption": p.str("caption") or "", "silent": p.bool("silent")}
    if how == "voice":
        kwargs["voice_note"] = True
    elif how == "document":
        kwargs["force_document"] = True
    elif how == "video":
        kwargs["supports_streaming"] = True
    reply_to = p.int("reply_to") or p.int("topic")
    if reply_to:
        kwargs["reply_to"] = reply_to
    if isinstance(content, Path):  # a file on the PC: Telethon reads and uploads it part by part
        file: Any = str(content)
        if name != content.name:
            kwargs["attributes"] = [tt("DocumentAttributeFilename")(file_name=name)]
        if size > MAX_FILE:
            kwargs["progress_callback"] = upload_progress(x, name)
    else:
        file = io.BytesIO(content)
        file.name = name
    await x.write()
    msg = await x.run(lambda: x.client.send_file(entity, file, **kwargs))
    out = sent_json(entity, msg)
    out["name"] = name
    out["bytes"] = size
    return out


def mb(size: int) -> str:
    return f"{size / (1024 * 1024):.0f} MB" if size < 1024**3 else f"{size / 1024**3:.2f} GB"


def upload_progress(x: X, name: str) -> Any:
    """A Telethon progress callback: a line in Dictator's log at each quarter of a big upload."""
    shown = [0]

    def progress(sent: int, total: int) -> None:
        quarter = sent * 4 // max(total, 1)
        if 0 < quarter < 4 and quarter > shown[0]:
            shown[0] = quarter
            try:
                x.harness.log("telegram", f"sending {name}: {quarter * 25}% of {mb(total)}")
            except Exception:  # noqa: BLE001 - logging must never break the upload
                pass

    return progress


@action("download_media")
async def download_media(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    msg = await x.message(entity, p.int("message_id", required=True))
    if getattr(msg, "media", None) is None:
        raise TelegramActionError("That message has no photo or file.")
    file = getattr(msg, "file", None)
    size = getattr(file, "size", None) or 0
    if size > MAX_FILE:
        raise TelegramActionError(f"The file is {size // (1024 * 1024)} MB; Dictator passes files up to 40 MB.")
    data = await x.run(lambda: x.client.download_media(msg, file=bytes))
    if not data:
        raise TelegramActionError("Nothing to download in that message (maybe a link preview or a poll).")
    name = getattr(file, "name", None) or f"{msg.id}{getattr(file, 'ext', '') or ''}"
    return {
        "name": name,
        "mime": getattr(file, "mime_type", None) or "application/octet-stream",
        "bytes": len(data),
        "data": base64.b64encode(data).decode(),
    }


@action("profile_photo")
async def profile_photo(x: X, p: P) -> Any:
    entity = await x.chat(p.get("user") or "me")
    data = await x.run(lambda: x.client.download_profile_photo(entity, file=bytes, download_big=p.bool("big")))
    if not data:
        return {"chat": chat_json(entity), "photo": None, "note": "No profile photo (or it is hidden by privacy)."}
    return {
        "chat": chat_json(entity),
        "name": f"{peer_id(entity)}.jpg",
        "mime": "image/jpeg",
        "bytes": len(data),
        "data": base64.b64encode(data).decode(),
    }


# --- organizing -------------------------------------------------------------------------------------------------------


@action("mark_read")
async def mark_read(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    topic = p.int("topic")
    if topic:
        latest = await x.run(lambda: x.client.get_messages(entity, limit=1, reply_to=topic))
        if latest:
            await x.call(
                tl("messages.ReadDiscussionRequest")(peer=await x.input(entity), msg_id=topic, read_max_id=latest[0].id)
            )
    else:
        await x.run(lambda: x.client.send_read_acknowledge(entity, clear_mentions=True, clear_reactions=True))
    x.resolver.forget()
    return {"chat": chat_json(entity), "read": True}


@action("mark_unread")
async def mark_unread(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    peer = tt("InputDialogPeer")(peer=await x.input(entity))
    await x.call(tl("messages.MarkDialogUnreadRequest")(peer=peer, unread=True))
    x.resolver.forget()
    return {"chat": chat_json(entity), "marked_unread": True}


@action("mark_all_read")
async def mark_all_read(x: X, p: P) -> Any:
    dialogs = await visible_dialogs(x, refresh=True)
    if "folder" in p:
        f = await find_folder(x, p.get("folder"))
        dialogs = [d for d in dialogs if in_folder(f, d)]
    unread = [
        d
        for d in dialogs
        if (getattr(d, "unread_count", 0) or 0) > 0 or getattr(getattr(d, "dialog", None), "unread_mark", False)
    ][:200]
    done = 0
    for d in unread:
        await flood_guarded(lambda d=d: x.client.send_read_acknowledge(d.entity, clear_mentions=True))
        done += 1
        await asyncio.sleep(0.3)
    x.resolver.forget()
    return {"chats_marked_read": done}


# --- people and profile -----------------------------------------------------------------------------------------------


def person_json(u: Any, *, phone: bool = False) -> dict[str, Any]:
    out = chat_json(u)
    if phone and getattr(u, "phone", None):
        out["phone"] = "+" + u.phone
    if getattr(u, "mutual_contact", False):
        out["mutual"] = True
    return out


@action("list_contacts")
async def list_contacts(x: X, p: P) -> Any:
    from .executor import fold

    limit = p.int("limit", 100, lo=1, hi=1000) or 100
    result = await x.call(tl("contacts.GetContactsRequest")(hash=0))
    users = [u for u in getattr(result, "users", []) if visible(x, u)]
    query = fold(p.str("query") or "")
    if query:
        users = [u for u in users if query in fold(display_name(u)) or query in fold(getattr(u, "username", "") or "")]
    users.sort(key=lambda u: display_name(u).casefold())
    return {"contacts": [person_json(u, phone=True) for u in users[:limit]], "total": len(users)}


@action("search_public")
async def search_public(x: X, p: P) -> Any:
    query = p.str("query", required=True) or ""
    limit = p.int("limit", 10, lo=1, hi=50)
    found = await x.call(tl("contacts.SearchRequest")(q=query, limit=limit))
    results = [
        chat_json(e, members=getattr(e, "participants_count", None))
        for e in list(getattr(found, "chats", [])) + list(getattr(found, "users", []))
        if visible(x, e)
    ]
    return {"results": results[:limit]}


@action("my_profile")
async def my_profile(x: X, p: P) -> Any:
    me = await x.run(lambda: x.client.get_me())
    full = await x.call(tl("users.GetFullUserRequest")(tt("InputUserSelf")()))
    fu = full.full_user
    out = {
        "id": me.id,
        "name": display_name(me),
        "first_name": me.first_name,
        "last_name": me.last_name,
        "username": ("@" + me.username) if me.username else None,
        "phone": ("+" + me.phone) if me.phone else None,
        "bio": fu.about or "",
        "premium": bool(getattr(me, "premium", False)),
    }
    if getattr(fu, "birthday", None):
        b = fu.birthday
        out["birthday"] = f"{b.year or '????'}-{b.month:02d}-{b.day:02d}"
    return out


@action("switch_account")
async def switch_account(x: X, p: P) -> Any:
    ex = x.executor
    wanted = p.str("account")
    if wanted:
        for key, acct in ex.accounts.items():
            if wanted.lstrip("@").casefold() in (
                key.casefold(),
                (acct.display or "").casefold(),
                (acct.username or "").casefold(),
            ):
                ex.default_account = key
                break
        else:
            raise TelegramActionError(f"No signed-in account matches {wanted!r}.")
    return ex.account_inventory()


# --- deep links into Telegram Desktop ---------------------------------------------------------------------------------

REFUSED_LINK_WORDS = (
    "login",
    "passport",
    "proxy",
    "socks",
    "invoice",
    "/$",
    "giftcode",
    "settings/devices",
    "privacy",
    "password",
    "phone",
    "change_number",
    "settings/edit",
    "premium_offer",
    "stars_topup",
)


LINK_HOSTS = frozenset({"t.me", "telegram.me", "telegram.dog"})
# tg:// links the agent may open: chats, posts, invites, sticker/emoji sets, folders, boosts and the share sheet.
# Every other kind (login, passport, proxy, settings, ...) is refused, whatever its spelling.
TG_LINKS = frozenset({"resolve", "privatepost", "join", "user", "addstickers", "addemoji", "addlist", "boost",
                      "msg_url", "share"})
TG_CHAT_LINKS = frozenset({"resolve", "privatepost", "join", "user", "boost"})   # must name a chat, which is checked
LINK_SEGMENT = re.compile(r"[A-Za-z0-9_+\-.$]+")
NOT_A_LINK = (
    "Only tg:// links and https://t.me/… links open in Telegram Desktop (no spaces, backslashes, '..' or other "
    "addresses)."
)


def canonical_link(raw: str) -> str:
    """The link rebuilt from its parsed parts (scheme, exact host, checked path, re-encoded query), so only a real
    tg:// or https://t.me/… address ever reaches os.startfile; a bare "t.me/…" gets https://. Anything that could be
    read as a file path or another address raises."""
    text = str(raw or "").strip()
    if not text or "\\" in text or any(c.isspace() or unicodedata.category(c)[0] == "C" for c in text):
        raise TelegramActionError(NOT_A_LINK)
    if "://" not in text and text.lower().startswith(tuple(h + "/" for h in LINK_HOSTS)):
        text = "https://" + text
    try:
        parts = urlsplit(text)
        pairs = parse_qsl(parts.query, keep_blank_values=True)
    except ValueError:
        raise TelegramActionError(NOT_A_LINK) from None
    query = urlencode(pairs, quote_via=quote)
    scheme, host = parts.scheme.lower(), parts.netloc.lower()
    if scheme == "tg":
        if host not in TG_LINKS or parts.path not in ("", "/"):
            raise TelegramActionError(
                "Telegram Desktop links the agent may open: tg://resolve, privatepost, join, user, addstickers, "
                "addemoji, addlist, boost, msg_url and share (or https://t.me/… links)."
            )
        return f"tg://{host}" + (f"?{query}" if query else "")
    if scheme != "https" or host not in LINK_HOSTS or not parts.path.startswith("/"):
        raise TelegramActionError(NOT_A_LINK)
    path = parts.path[1:].removesuffix("/")
    segments = path.split("/") if path else []
    if not segments or any(s in (".", "..") or not LINK_SEGMENT.fullmatch(s) for s in segments):
        raise TelegramActionError(NOT_A_LINK)
    return urlunsplit(("https", host, "/" + "/".join(segments), query, ""))


def openable(url: str) -> bool:
    return url.startswith(("tg://", "https://")) and not any(c.isspace() or c == "\\" for c in url)


def open_url(x: X, url: str) -> None:
    if not openable(url):  # every caller passes a link it built or canonical_link rebuilt; never a path
        raise TelegramActionError(NOT_A_LINK)
    opener = getattr(x.executor, "open_url", None)
    if opener is not None:
        opener(url)
    elif hasattr(os, "startfile"):
        os.startfile(url)  # type: ignore[attr-defined]  # noqa: S606
    else:
        raise TelegramActionError("Opening links in Telegram Desktop needs Windows.")


def link_for(entity: Any, message_id: int | None = None) -> str:
    username = getattr(entity, "username", None)
    if username:
        return f"tg://resolve?domain={username}" + (f"&post={message_id}" if message_id else "")
    if entity_kind(entity) in ("user", "bot"):
        return f"tg://user?id={entity.id}"
    if type(entity).__name__ == "Channel":
        return f"tg://privatepost?channel={entity.id}&post={message_id or 1}"
    raise TelegramActionError("Telegram Desktop can't open this basic group by link; open it there by hand.")


@action("open_chat")
async def open_chat(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    url = link_for(entity, p.int("message_id"))
    open_url(x, url)
    return {"opened": url, "chat": chat_json(entity), "note": "Opened in Telegram Desktop."}


@action("open_profile")
async def open_profile(x: X, p: P) -> Any:
    entity = await x.chat(p.need("chat"))
    url = link_for(entity)
    open_url(x, url)
    return {"opened": url, "chat": chat_json(entity), "note": "Opened in Telegram Desktop."}


def checked_link(raw: str) -> str:
    """canonical_link, refusing login, privacy, payment and proxy screens (asked before and after rebuilding, so an
    encoded spelling doesn't slip through). The gate runs it before asking, so the approval shows the exact link."""

    def refuse_screens(text: str) -> None:
        if any(word in text.lower() for word in REFUSED_LINK_WORDS):
            raise TelegramActionError(
                "That link opens a login, privacy, payment or proxy screen, which the agent never "
                "opens. The user can open it themselves."
            )

    refuse_screens(str(raw or ""))
    link = canonical_link(raw)
    refuse_screens(link)
    return link


@action("open_in_app")
async def open_in_app(x: X, p: P) -> Any:
    link = checked_link(p.str("link", required=True) or "")
    target = parse_link(link)
    names_chat = target is not None and any(
        (target.username, target.phone, target.channel_id, target.user_id, target.invite)
    )
    if link.startswith("tg://") and urlsplit(link).netloc in TG_CHAT_LINKS and not names_chat:
        raise TelegramActionError("That link doesn't name a chat Dictator can check; use a t.me link or open_chat.")
    if target is not None and target.invite:
        # a chat the user is in gets the hard rules; one they aren't in only shows Telegram's own join preview
        check = await x.call(tl("messages.CheckChatInviteRequest")(hash=target.invite))
        if getattr(check, "chat", None) is not None:
            x.resolver.guard(check.chat)
    elif target is not None and (target.username or target.channel_id or target.phone or target.user_id):
        await x.chat(link)  # resolves it and applies the hard rules (secret chats, 777000, blocked chats)
    open_url(x, link)
    return {"opened": link}
