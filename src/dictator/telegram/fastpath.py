"""Answer simple Telegram questions without the model (port of TelegramFastPath.swift, study 03 §1.4 step 6).

`intent(text)` recognizes, in English, Uzbek and Russian: the last N messages of a chat, what's unread, how many
unread, the user's chats, and a message search (in one chat or everywhere). `fast_path(harness, chat, text)` is the
contracts.FastPath hook for the turns pipeline: it runs the reads through the same Gate as the agent (so the policy
and the hard rules apply) and returns {"reply", "direct": True, "note"} or None to let the agent answer.

With a fast model configured, short Telegram requests can also be classified by the fast lane. The phrasebook
retains successful read shapes and text offsets for repeats.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..contracts import TelegramActionError, ToolContext
from .i18n import tr
from .permissions import is_eval_chat

DEFAULT_MESSAGES = 20
MAX_MESSAGES = 200
MAX_PAGES = 20
MAX_TEXT = 600
MAX_CHAT_NAME = 64
MAX_QUERY_WORDS = 5


@dataclass(frozen=True)
class Intent:
    action: str  # messages | unread | unread_count | list_chats | search
    chat: str | None = None
    count: int = 0
    query: str | None = None
    lang: str = "en"

    def json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"action": self.action}
        if self.action == "messages":
            out.update(chat=self.chat, count=self.count)
        if self.action == "search":
            out.update(query=self.query, chat=self.chat)
        return out


def _re(pattern: str) -> re.Pattern[str]:
    return re.compile("^" + pattern + "$", re.I | re.U)


# --- English (upstream patterns) --
_FETCH = (
    r"(?:please\s+)?(?:(?:can|could)\s+you\s+)?(?:(?:(?:give|show|get|read|fetch|list|display|pull)(?:\s+me)?|"
    r"send\s+me)\s+)?(?:the\s+)?"
)
EN_LAST = [
    _re(
        _FETCH + r"(?:(\d{1,3})\s+)?(?:last|latest|recent|newest)\s+(?:(\d{1,3})\s+)?(messages?|msgs?)\s+"
        r"(?:in|from|of|at)\s+(?:the\s+)?(?:chat\s+|group\s+|channel\s+)?(.+)"
    )
]
EN_UNREAD = [
    _re(r"(?:(?:show|list|give|get)(?:\s+me)?\s+)?(?:my\s+)?(?:the\s+)?unread(?:\s+(?:chats|messages))?"),
    _re(r"what(?:'s|\s+is)\s+unread"),
    _re(r"what\s+did\s+i\s+miss"),
    _re(r"do\s+i\s+have\s+(?:any\s+)?unread\s+messages"),
]
EN_COUNT = [_re(r"how\s+many\s+unread(?:\s+(?:messages|chats))?(?:\s+do\s+i\s+have)?")]
EN_CHATS = [
    _re(r"(?:(?:list|show)(?:\s+me)?\s+)?my\s+(?:recent\s+)?chats"),
    _re(r"(?:list|show)(?:\s+me)?\s+(?:recent\s+)?chats"),
]
EN_SCOPED = [
    (
        _re(
            r"(?:search|find|look\s+for)\s+(?:messages\s+)?(?:about\s+|for\s+|with\s+)?[\"“«'](.+?)[\"”»']\s+in\s+"
            r"(?:the\s+)?(?:chat\s+|group\s+|channel\s+)?(.+)"
        ),
        True,
    ),
    (_re(r"search\s+in\s+(?:the\s+)?(?:chat\s+|group\s+|channel\s+)?(.+?)\s+for\s+(.+)"), False),
]
EN_GLOBAL = [_re(r"search\s+(?:my\s+)?messages\s+(?:for|about)\s+(.+)")]

# --- Uzbek --
_UZ_SHOW = r"(?:\s+(?:ko'rsat|ko'rsating|o'qi|o'qib\s+ber|ber|bering|chiqar))?"
UZ_LAST = [
    _re(
        r"(.+?)(?:\s+(?:chati|chat|guruhi|guruh|kanali|kanal))?dagi\s+(?:so'nggi|oxirgi)\s+(?:(\d{1,3})\s*ta\s+)?"
        r"xabar(?:lar)?(?:ni)?" + _UZ_SHOW
    ),
    _re(r"(?:so'nggi|oxirgi)\s+(?:(\d{1,3})\s*ta\s+)?xabar(?:lar)?(?:ni)?\s*[:,-]?\s+(.+?)" + _UZ_SHOW),
]
UZ_UNREAD = [
    _re(r"(?:mening\s+)?o'qilmagan(?:lar|\s+xabarlar|\s+chatlar)?(?:ni)?(?:\s+(?:bormi|qani))?" + _UZ_SHOW),
    _re(r"(?:yangi|o'qilmagan)\s+xabarlar(?:im)?\s+bormi"),
    _re(r"nimalarni\s+o'tkazib\s+yubordim"),
    _re(r"nima\s+o'tkazib\s+yubordim"),
]
UZ_COUNT = [
    _re(r"nechta\s+o'qilmagan(?:\s+(?:xabar|xabarlar|xabarim|chat))?(?:\s+bor)?"),
    _re(r"o'qilmagan\s+xabarlar\s+soni"),
]
UZ_CHATS = [
    _re(r"(?:mening\s+)?(?:so'nggi\s+)?chatlarim(?:ni)?" + _UZ_SHOW),
    _re(r"chatlar\s+ro'yxati(?:ni)?" + _UZ_SHOW),
]
UZ_SCOPED = [
    (
        _re(
            r"(.+?)(?:\s+(?:chati|chat|guruhi|guruh|kanali|kanal))?dan\s+[\"“«'](.+?)[\"”»']\s*(?:ni|so'zini)?\s+"
            r"(?:qidir|qidiring|top|toping)"
        ),
        False,
    )
]
UZ_GLOBAL = [_re(r"(?:xabarlar(?:im)?dan\s+)?[\"“«'](.+?)[\"”»']\s*(?:ni|so'zini)?\s+(?:qidir|qidiring|top|toping)")]

# --- Russian --
_RU_SHOW = r"(?:(?:покажи|покажите|прочитай|прочитайте|выведи|дай)\s+(?:мне\s+)?)?"
RU_LAST = [
    _re(
        _RU_SHOW + r"(?:(\d{1,3})\s+)?последни[ехй]\s+(?:(\d{1,3})\s+)?сообщени[йея]\s+(?:в|из)\s+"
        r"(?:чате\s+|группе\s+|канале\s+)?(.+)"
    )
]
RU_UNREAD = [
    _re(_RU_SHOW + r"(?:мои\s+)?непрочитанн(?:ые|ое)(?:\s+(?:сообщения|чаты))?"),
    _re(r"что\s+(?:я\s+)?пропустил[аи]?"),
    _re(r"есть\s+(?:ли\s+)?непрочитанные(?:\s+сообщения)?"),
]
RU_COUNT = [_re(r"сколько\s+(?:у\s+меня\s+)?непрочитанных(?:\s+(?:сообщений|чатов))?")]
RU_CHATS = [_re(_RU_SHOW + r"(?:мои\s+)?(?:последние\s+)?чаты"), _re(r"список\s+(?:моих\s+)?чатов")]
RU_SCOPED = [
    (
        _re(
            r"(?:найди|найти|поищи|поиск)\s+(?:сообщения\s+)?[\"“«'](.+?)[\"”»']\s+в\s+"
            r"(?:чате\s+|группе\s+|канале\s+)?(.+)"
        ),
        True,
    )
]
RU_GLOBAL = [_re(r"(?:найди|найти|поищи|поиск)\s+(?:в\s+(?:моих\s+)?сообщениях\s+)?[\"“«'](.+?)[\"”»']")]

QUOTES = "\"'“”«»„`"
CLAUSE_MARKERS = [
    " and ",
    " then ",
    " & ",
    ",",
    ";",
    " but ",
    " summar",
    " translat",
    " reply",
    " answer",
    " send",
    " write",
    " delete",
    " forward",
    " va ",
    " keyin ",
    " so'ng",
    " javob",
    " yoz",
    " yubor",
    " tarjima",
    " qisqacha",
    " o'chir",
    " и ",
    " потом ",
    " затем ",
    " ответь",
    " напиши",
    " отправь",
    " перевед",
    " перескаж",
    " удали",
]
QUESTION_MARKERS = [
    " why ",
    " how ",
    " when ",
    " where ",
    " who ",
    " what ",
    " which ",
    " is it ",
    " was it ",
    " did ",
    " nega ",
    " qanday ",
    " qachon ",
    " qayerda ",
    " kim ",
    " nima ",
    " почему ",
    " как ",
    " когда ",
    " где ",
    " кто ",
    " что ",
]
SELF_NAMES = {"me", "my", "myself", "self", "i", "men", "meni", "mening", "я", "мне", "мои", "мой"}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    for ch in "ʻʼ‘’`´":
        text = text.replace(ch, "'")
    return re.sub(r"\s+", " ", text).strip()


def _clean(raw: str | None) -> str:
    return (raw or "").strip().strip(QUOTES).strip()


def _names(markers: list[str], text: str) -> bool:
    low = " " + text.lower() + " "
    return any(m in low for m in markers)


def chat_name(raw: str | None) -> str | None:
    name = _clean(raw)
    for suffix in (" chat", " group", " channel", " chati", " guruhi", " kanali", " чат", " группа", " канал"):
        if name.lower().endswith(suffix) and len(name) > len(suffix) + 1:
            name = name[: -len(suffix)].strip()
    name = _clean(name)
    if not name or len(name) > MAX_CHAT_NAME or _names(CLAUSE_MARKERS, name) or ":" in name or "?" in name:
        return None
    if name.lower() in SELF_NAMES:
        return None
    if name.isdigit() and len(name) < 5:
        return None
    return name


def is_quoted(raw: str) -> bool:
    t = raw.strip()
    return len(t) > 2 and t[0] in QUOTES and t[-1] in QUOTES and not any(c in QUOTES for c in t[1:-1])


def search_query(raw: str, quoted: bool) -> str | None:
    query = _clean(raw)
    if not query:
        return None
    if quoted:
        return None if any(c in QUOTES for c in query) else query
    if len(query.split()) > MAX_QUERY_WORDS or _names(CLAUSE_MARKERS, query) or _names(QUESTION_MARKERS, query):
        return None
    return query


def _count(*groups: str | None, singular: bool = False) -> int | None:
    for g in groups:
        if g and g.isdigit():
            n = int(g)
            return n if 1 <= n <= MAX_MESSAGES else None
    return 1 if singular else DEFAULT_MESSAGES


def intent(raw: str) -> Intent | None:
    text = normalize(raw or "")
    if not text or len(text) > 200 or "\n" in raw or text.startswith("/"):
        return None
    t = text.strip("?!.… ")
    # English
    for p in EN_LAST:
        if m := p.match(t):
            chat = chat_name(m.group(4))
            n = _count(m.group(1), m.group(2), singular=m.group(3).lower() in ("message", "msg"))
            return Intent("messages", chat=chat, count=n, lang="en") if chat and n else None
    if any(p.match(t) for p in EN_COUNT):
        return Intent("unread_count", lang="en")
    if any(p.match(t) for p in EN_UNREAD):
        return Intent("unread", lang="en")
    if any(p.match(t) for p in EN_CHATS):
        return Intent("list_chats", lang="en")
    for p, query_first in EN_SCOPED:
        if m := p.match(t):
            a, b = m.group(1), m.group(2)
            q = search_query(a if query_first else b, query_first or is_quoted(b))
            chat = chat_name(b if query_first else a)
            return Intent("search", chat=chat, query=q, lang="en") if q and chat else None
    for p in EN_GLOBAL:
        if m := p.match(t):
            q = search_query(m.group(1), is_quoted(m.group(1)))
            if q and (is_quoted(m.group(1)) or not _names([" in "], q)):
                return Intent("search", query=q, lang="en")
            return None
    # Uzbek
    if m := UZ_LAST[0].match(t):
        chat, n = chat_name(m.group(1)), _count(m.group(2))
        return Intent("messages", chat=chat, count=n, lang="uz") if chat and n else None
    if m := UZ_LAST[1].match(t):
        chat, n = chat_name(m.group(2)), _count(m.group(1))
        return Intent("messages", chat=chat, count=n, lang="uz") if chat and n else None
    if any(p.match(t) for p in UZ_COUNT):
        return Intent("unread_count", lang="uz")
    if any(p.match(t) for p in UZ_UNREAD):
        return Intent("unread", lang="uz")
    if any(p.match(t) for p in UZ_CHATS):
        return Intent("list_chats", lang="uz")
    for p, _ in UZ_SCOPED:
        if m := p.match(t):
            chat, q = chat_name(m.group(1)), search_query(m.group(2), True)
            if chat and q and chat.lower() not in ("xabarlar", "xabarlarim"):
                return Intent("search", chat=chat, query=q, lang="uz")
    for p in UZ_GLOBAL:
        if m := p.match(t):
            q = search_query(m.group(1), True)
            return Intent("search", query=q, lang="uz") if q else None
    # Russian
    for p in RU_LAST:
        if m := p.match(t):
            chat, n = chat_name(m.group(3)), _count(m.group(1), m.group(2))
            return Intent("messages", chat=chat, count=n, lang="ru") if chat and n else None
    if any(p.match(t) for p in RU_COUNT):
        return Intent("unread_count", lang="ru")
    if any(p.match(t) for p in RU_UNREAD):
        return Intent("unread", lang="ru")
    if any(p.match(t) for p in RU_CHATS):
        return Intent("list_chats", lang="ru")
    for p, _ in RU_SCOPED:
        if m := p.match(t):
            q, chat = search_query(m.group(1), True), chat_name(m.group(2))
            return Intent("search", chat=chat, query=q, lang="ru") if q and chat else None
    for p in RU_GLOBAL:
        if m := p.match(t):
            q = search_query(m.group(1), True)
            return Intent("search", query=q, lang="ru") if q else None
    return None


# ---------------------------------------------------------------------------------------------------------------------
# Running an intent

Call = Callable[[str, dict[str, Any]], Awaitable[Any]]
MARKERS = ["**", "__", "~~", "||", "``", "](", "$$", "\\(", "\\["]


class Declined(Exception):
    """The fast path can't answer this well: let the agent do it."""


def escape(text: str) -> str:
    words = []
    for word in text.split(" "):
        if any(m in word for m in MARKERS):
            if word.startswith(("https://", "http://")) and "`" not in word:
                word = f"`{word}`"
            else:
                for m in MARKERS:
                    word = word.replace(m, m[0] + "⁠" + m[1:])
        words.append(word)
    return " ".join(words)


def skeleton(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in folded if c.isalnum())


def resembles(title: str, requested: str) -> bool:
    req = requested.strip()
    if req.startswith("@") or "t.me/" in req.lower() or re.fullmatch(r"-?\d+", req) or re.fullmatch(r"\+[\d -]+", req):
        return bool(title)
    found, wanted = skeleton(title), skeleton(req)
    return bool(found and wanted) and (wanted in found or found in wanted)


def _date(message: dict[str, Any]) -> dt.datetime | None:
    raw = message.get("date")
    if not isinstance(raw, str):
        return None
    try:
        return dt.datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def line(message: dict[str, Any], lang: str, with_day: bool) -> str:
    when = _date(message)
    stamp = f"`{when.strftime('%d.%m %H:%M' if with_day else '%H:%M')}` " if when else ""
    sender = tr("fp.you", lang) if message.get("outgoing") else (message.get("from") or tr("fp.someone", lang))
    text = (message.get("text") or "").replace("\n", " ").strip()
    if not text:
        text = tr("fp.media", lang) if message.get("has_media") else tr("fp.empty", lang)
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "…"
    fwd = f" ↪︎ {escape(message['forwarded_from'])}" if message.get("forwarded_from") else ""
    return f"{stamp}**{escape(sender)}**{fwd}: {escape(text)}"


def render(messages: list[dict[str, Any]], lang: str, days: bool = True) -> str:
    lines: list[str] = []
    last_day = None
    for m in messages:
        when = _date(m)
        if days and when is not None and when.date() != last_day:
            lines.append(("\n" if lines else "") + f"__{when.strftime('%d.%m.%Y')}__")
            last_day = when.date()
        lines.append(line(m, lang, with_day=False))
    return "\n".join(lines)


def _by_id(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(messages, key=lambda m: m.get("id") or 0)


async def run(it: Intent, call: Call) -> dict[str, Any]:
    """{"reply", "note"} or raises Declined."""
    lang = it.lang
    footer = tr("fp.footer", lang)
    if it.action == "unread_count":
        r = await call("unread_count", {})
        messages, chats = int(r.get("messages", 0)), int(r.get("chats", 0))
        text = (
            tr("fp.no_unread", lang) if messages == 0 else tr("fp.unread_summary", lang, messages=messages, chats=chats)
        )
        return {
            "reply": text + footer,
            "note": f"The user asked how many unread messages they have; Dictator answered from Telegram "
            f"directly: {messages} in {chats} chats.",
        }
    if it.action == "list_chats":
        chats = await call("list_chats", {"limit": 30})
        if not chats:
            return {"reply": tr("fp.no_chats", lang) + footer, "note": "The user asked for their chats; none found."}
        lines = []
        for c in chats:
            unread = int(c.get("unread") or 0)
            lines.append(f"• **{escape(c.get('title') or tr('fp.chat', lang))}**" + (f" · {unread}" if unread else ""))
        return {
            "reply": tr("fp.recent_chats", lang) + "\n".join(lines) + footer,
            "note": f"The user asked for their recent chats; Dictator listed {len(chats)} from Telegram directly.",
        }
    if it.action == "unread":
        r = await call("unread_chats", {"limit": 15, "messages": 3})
        chats = r.get("chats") or []
        if not chats:
            return {"reply": tr("fp.nothing_unread", lang) + footer, "note": "The user asked what's unread; nothing."}
        parts = []
        for c in chats:
            block = tr(
                "fp.chat_unread", lang, title=escape(c.get("title") or tr("fp.chat", lang)), n=c.get("unread", 0)
            )
            msgs = _by_id(c.get("messages") or [])
            if msgs:
                block += "\n" + render(msgs, lang, days=False)
            parts.append(block)
        return {
            "reply": tr("fp.unread_heading", lang) + "\n\n".join(parts) + footer,
            "note": f"The user asked what's unread; Dictator showed {len(chats)} unread chats with their latest "
            "messages straight from Telegram, without you.",
        }
    if it.action == "search":
        params: dict[str, Any] = {"query": it.query, "limit": 20}
        if it.chat:
            params["chat"] = it.chat
        r = await call("search_messages", params)
        results = r.get("results") or []
        if not results:
            raise Declined("the search found nothing")
        lines = []
        for item in results:
            where = "" if it.chat else f"{escape((item.get('chat') or {}).get('title') or '')} › "
            lines.append(where + line(item, lang, with_day=True))
        scope = tr("fp.in_chat", lang, chat=escape(it.chat)) if it.chat else ""
        return {
            "reply": tr("fp.results", lang, n=len(results), query=escape(it.query or ""), scope=scope)
            + "\n\n"
            + "\n".join(lines)
            + footer,
            "note": f"The user searched their messages for “{it.query}”"
            + (f" in “{it.chat}”" if it.chat else "")
            + f"; Dictator showed {len(results)} results straight from Telegram, without you.",
        }
    if it.action == "messages":
        return await _last_messages(it, call, footer)
    raise Declined("unknown intent")


async def _last_messages(it: Intent, call: Call, footer: str) -> dict[str, Any]:
    lang, wanted = it.lang, it.count
    collected: dict[int, dict[str, Any]] = {}
    before: int | None = None
    title = it.chat or ""
    end = False
    pages = 0
    while len(collected) < wanted and pages < MAX_PAGES:
        params: dict[str, Any] = {"chat": it.chat, "limit": wanted - len(collected)}
        if before:
            params["before"] = before
        pages += 1
        try:
            r = await call("read_messages", params)
        except TelegramActionError:
            if not collected:
                raise
            break
        if pages == 1:
            found = (r.get("chat") or {}).get("title") or ""
            if not resembles(found, it.chat or ""):
                raise Declined("Telegram found a chat with another title")
            title = found
        fresh = [m for m in r.get("messages") or [] if isinstance(m.get("id"), int) and m["id"] not in collected]
        if not fresh:
            end = True
            break
        for m in fresh:
            collected[m["id"]] = m
        before = min(m["id"] for m in fresh)
    ordered = _by_id(list(collected.values()))
    shown = len(ordered)
    head = tr("fp.last_messages", lang, n=shown, title=escape(title))
    if shown < wanted:
        head += tr("fp.all_there_is", lang) if end else tr("fp.of_asked", lang, shown=shown, wanted=wanted)
    body = render(ordered, lang) if ordered else tr("fp.no_messages", lang)
    ids = f" (message ids {ordered[0]['id']}–{ordered[-1]['id']})" if ordered else ""
    return {
        "reply": head + "\n\n" + body + footer,
        "note": f"The user asked for the last {wanted} messages in “{title}”; Dictator showed them {shown}{ids} "
        "straight from Telegram, without you. If they ask about them, read them with your tools.",
    }


async def fast_path(harness: Any, chat: str, text: str) -> dict[str, Any] | None:
    """contracts.FastPath: {"reply", "direct": True, "note"} or None (let the agent answer)."""
    try:
        if not harness.config.telegramFastPath:
            return None
    except Exception:
        pass
    if is_eval_chat(chat):
        return None
    it = intent(text)
    gate = harness.components.get("telegram_gate")
    executor = getattr(harness, "telegram", None)
    if gate is None or executor is None or not executor.connected:
        return None
    book = harness.components.get("telegram_phrasebook")
    llm = harness.components.get("llm")
    learned = None
    if it is None and book and llm and harness.config.fastModel and not chat.startswith("temp-"):
        it, learned = await book.route(text, llm)
    if it is None:
        return None
    ctx = ToolContext(chat=chat, session_key=f"telegram-chat-{chat}", said=text, source="chat")

    async def call(action: str, params: dict[str, Any]) -> Any:
        return await gate.run(action, params, ctx=ctx)

    try:
        out = await run(it, call)
    except Declined:
        return None
    except TelegramActionError as e:
        if str(e).startswith("The user declined"):
            return {
                "reply": tr("fp.declined", it.lang),
                "direct": True,
                "note": "The user asked to read their Telegram and declined the request, so nothing was read.",
            }
        return None
    if learned:
        book.remember(learned)
    return {**out, "direct": True}
