"""Filters Telegram does not combine in a single history query."""
import datetime as dt
import re

from ..contracts import TelegramActionError
from .executor import media_kind, peer_id

TYPES = {"text", "photo", "video", "voice", "audio", "file", "link", "sticker", "poll"}


def boundary(p, key):
    raw = p.str(key)
    if not raw:
        return None
    if amount := re.fullmatch(r"(\d{1,5})([mhdw])", raw.strip()):
        unit = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}[amount[2]]
        return dt.datetime.now(dt.UTC) - dt.timedelta(**{unit: int(amount[1])})
    if re.fullmatch(r"\d{4}-\d\d-\d\d", raw):
        return p.date(key).replace(tzinfo=dt.UTC)
    return p.date(key)


async def message_filter(x, p):
    since, until = boundary(p, "since"), boundary(p, "until")
    kinds = p.list("types")
    if any(not isinstance(k, str) or k not in TYPES for k in kinds):
        raise TelegramActionError("types: choose from " + ", ".join(sorted(TYPES)))
    if since and until and since >= until:
        raise TelegramActionError("since must precede until")
    forwarded = p.str("forwarded")
    if forwarded not in (None, "only", "exclude"):
        raise TelegramActionError("forwarded must be only or exclude")
    source = p.str("forwarded_from")
    origin = peer_id(await x.chat(source, what="forward source")) if source else None
    sender = p.str("from")
    sender_id = peer_id(await x.chat(sender, what="sender")) if sender and sender not in ("me", "others") else None
    if p.str("audience") not in (None, "public"):
        raise TelegramActionError("audience must be public")

    def matches(msg):
        when = getattr(msg, "date", None)
        if when and when.tzinfo is None:
            when = when.replace(tzinfo=dt.UTC)
        if (since and (not when or when < since)) or (until and (not when or when >= until)):
            return False
        out = bool(getattr(msg, "out", False))
        if sender == "me" and not out or sender == "others" and out:
            return False
        if sender_id is not None and getattr(msg, "sender_id", None) != sender_id:
            return False
        if p.str("audience") and (getattr(msg, "id", 0) <= 0 or getattr(msg, "is_scheduled", False)):
            return False
        header = getattr(msg, "fwd_from", None)
        forwarded_match = bool(header and (origin is None or peer_id(getattr(header, "from_id", None)) == origin))
        if (forwarded == "only" or source and forwarded != "exclude") and not forwarded_match:
            return False
        if forwarded == "exclude" and forwarded_match:
            return False
        if not kinds:
            return True
        kind = media_kind(msg)
        tags = {kind or "text"}
        if kind in ("document", "file"):
            tags.add("file")
        if kind == "round_video":
            tags.add("video")
        if kind == "link_preview" or any(type(e).__name__ in ("MessageEntityUrl", "MessageEntityTextUrl")
                                         for e in getattr(msg, "entities", None) or []):
            tags.add("link")
        return not tags.isdisjoint(kinds)

    return matches
