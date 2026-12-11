"""User-authored prompt templates shared by the desktop composers in a profile."""
import re
from collections import Counter
from uuid import uuid4

from .jsonstore import JsonStore

FIELD = re.compile(r"\{\{\s*([\w][\w .-]{0,59}?)\s*\}\}")


class Shortcuts:
    def __init__(self, path):
        self.store = JsonStore(path, lambda: {"items": [], "hidden": False})

    def visible(self, chat):
        return [item.copy() for item in self.store.value["items"] if item["scope"] in ("", chat)]

    def suggestions(self, chat, messages):
        existing = {" ".join(item["prompt"].casefold().split()) for item in self.visible(chat)}
        counts = Counter()
        originals = {}
        for message in reversed(messages[-100:]):
            text = (message.get("text") or "").strip()
            if message.get("role") != "user" or message.get("attachments") or not 15 <= len(text) <= 320:
                continue
            key = " ".join(text.casefold().split())
            if key not in existing:
                counts[key] += 1
                originals.setdefault(key, text)
        return [originals[key] for key, count in counts.most_common(3) if count >= 2]

    @property
    def hidden(self):
        return bool(self.store.value["hidden"])

    def hide(self, hidden):
        self.store.update(lambda data: {**data, "hidden": bool(hidden)})

    def save(self, title, prompt, scope="", pinned=False, uid=None):
        title, prompt = title.strip(), prompt.strip()
        if not 0 < len(title) <= 80 or not 0 < len(prompt) <= 16_000:
            raise ValueError("short.invalid")
        item = dict(id=uid or uuid4().hex, title=title, prompt=prompt, scope=scope, pinned=pinned)

        def change(data):
            items = data["items"]
            if uid is None:
                return {**data, "items": [*items, item]}
            if not any(i["id"] == uid for i in items):
                raise KeyError(uid)
            return {**data, "items": [item if i["id"] == uid else i for i in items]}
        self.store.update(change)
        return item

    def remove(self, uid):
        self.store.update(lambda data: {**data, "items": [i for i in data["items"] if i["id"] != uid]})

    def forget_chat(self, chat):
        self.store.update(lambda data: {**data, "items": [i for i in data["items"] if i["scope"] != chat]})

    @staticmethod
    def fields(prompt):
        return list(dict.fromkeys(FIELD.findall(prompt)))

    @staticmethod
    def expand(prompt, values):
        return FIELD.sub(lambda match: values[match.group(1)], prompt)
