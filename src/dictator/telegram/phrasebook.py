"""Classify short Telegram reads and remember successful routes without storing message text."""
import asyncio
import hashlib
import json
import re

from ..contracts import LLMUnavailable
from ..core.jsonstore import JsonStore
from .fastpath import MAX_MESSAGES, Intent, chat_name, normalize, search_query

TOPIC = re.compile(r"telegram|телеграм|непрочит|переписк|сообщени|чат(?:ы|а|ах|е|ов)?\b|unread|messages?|chats?\b|xabar|o'qilmagan", re.I)
EXCLUDE = re.compile(r"\b(?:не|not|don't|never|then|write|send|delete|forward|reply|summarize|translate|"
                     r"напиши|отправь|удали|перешли|переведи|перескажи|ответь|потом|затем|yubor|yoz|o'chir)\b", re.I)
PROMPT = ("Classify one simple request to READ Telegram. Return JSON only. action is unread, unread_count, "
          "list_chats, messages (last messages in one named chat), search (exact search words), or none. "
          "Compound, ambiguous, unsupported, negative or hypothetical requests are none. chat and query must "
          "be exact contiguous quotes from the input. Use null for absent slots. count must be explicitly present "
          "or null. lang is en, ru or uz. Never invent a person, chat, search term or action.")


def spans(text, obj):
    action, lang = obj.get("action"), obj.get("lang")
    if action not in {"unread", "unread_count", "list_chats", "messages", "search"} or lang not in {"en", "ru", "uz"}:
        return None
    slots = {}
    for key in ("chat", "query"):
        word = obj.get(key)
        if word is None:
            continue
        if not isinstance(word, str) or not word or text.count(word) != 1:
            return None
        start = text.index(word)
        slots[key] = [start, start + len(word)]
    if (action == "messages" and slots.keys() != {"chat"}) or (action == "search" and "query" not in slots) or (
            action not in {"messages", "search"} and slots):
        return None
    count = obj.get("count")
    if count is not None and (action != "messages" or type(count) is not int or not 1 <= count <= MAX_MESSAGES
                              or not re.search(rf"(?<!\d){count}(?!\d)", text)):
        return None
    return {"action": action, "lang": lang, "count": count, **slots}


class Phrasebook:
    def __init__(self, path):
        self.store = JsonStore(path)

    async def route(self, message, llm):
        text = normalize(message)
        if not 3 <= len(text) <= 160 or "\n" in message or not TOPIC.search(text) or EXCLUDE.search(text) or text.startswith("/"):
            return None, None
        key = hashlib.sha256(text.encode()).hexdigest()
        entry = self.store.value.get(key)
        if not entry:
            try:
                answer = await asyncio.wait_for(llm.complete([{"role": "system", "content": PROMPT},
                    {"role": "user", "content": text}], lane="fast", max_tokens=130, temperature=0,
                    response_format={"type": "json_object"}), timeout=4)
                obj = json.loads(answer)
                entry = spans(text, obj) if isinstance(obj, dict) else None
            except (LLMUnavailable, TimeoutError, ValueError):
                return None, None
        if not entry:
            return None, None
        fields = {k: text[slice(*entry[k])] for k in ("chat", "query") if k in entry}
        if "chat" in fields and chat_name(fields["chat"]) != fields["chat"] or (
                "query" in fields and not search_query(fields["query"], True)):
            return None, None
        result = Intent(entry["action"], fields.get("chat"), entry.get("count") or 20, fields.get("query"), entry["lang"])
        return result, (key, entry)

    def remember(self, cached):
        key, entry = cached
        if key in self.store.value:
            return
        def change(data):
            return dict([*data.items(), (key, entry)][-300:])
        self.store.update(change)
