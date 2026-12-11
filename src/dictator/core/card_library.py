"""Versioned local definitions for interactive desktop cards."""
import re
from copy import deepcopy

from .jsonstore import JsonStore

ID = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")
LIMIT = 1_000_000_000


def checked_text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"Supply a label of 1 to {limit} characters.")
    return value.strip()


def validate_form(form):
    if not isinstance(form, dict):
        raise ValueError("Supply a card definition.")
    title = checked_text(form.get("title"), 120)
    fields, buttons = form.get("fields"), form.get("buttons")
    if not isinstance(fields, list) or not 1 <= len(fields) <= 16:
        raise ValueError("Supply 1 to 16 numeric fields.")
    if not isinstance(buttons, list) or not 1 <= len(buttons) <= 24:
        raise ValueError("Supply 1 to 24 buttons.")
    controls, actions, keys = [], [], set()
    for field in fields:
        if not isinstance(field, dict):
            raise ValueError("Invalid field.")
        key, value = field.get("key"), field.get("value", 0)
        if not isinstance(key, str) or not ID.fullmatch(key) or key in keys:
            raise ValueError("Each field needs a unique lowercase key.")
        if type(value) is not int or abs(value) > LIMIT:
            raise ValueError("Invalid initial value.")
        keys.add(key)
        controls.append(dict(key=key, label=checked_text(field.get("label"), 80), value=value))
    for button in buttons:
        if not isinstance(button, dict) or not isinstance(button.get("changes"), list) or not 1 <= len(button["changes"]) <= 16:
            raise ValueError("Each button needs 1 to 16 changes.")
        changes = []
        for change in button["changes"]:
            if not isinstance(change, dict) or change.get("key") not in keys or change.get("op") not in ("add", "set", "multiply"):
                raise ValueError("Use add, set or multiply on an existing field.")
            value = change.get("value")
            if not ((type(value) is int and abs(value) <= LIMIT) or (isinstance(value, str) and value in keys)):
                raise ValueError("Use an integer or the key of a field as the value.")
            changes.append(dict(key=change["key"], op=change["op"], value=value))
        actions.append(dict(label=checked_text(button.get("label"), 80), changes=changes))
    return dict(title=title, fields=controls, buttons=actions)


def press(form, state, index):
    if type(index) is not int or not 0 <= index < len(form["buttons"]):
        raise ValueError("Unknown button.")
    result = dict(state)
    for change in form["buttons"][index]["changes"]:
        key, op, value = change["key"], change["op"], change["value"]
        if isinstance(value, str):
            value = result[value]
        if op == "add":
            value += result[key]
        elif op == "multiply":
            value *= result[key]
        if abs(value) > LIMIT:
            raise ValueError("The result exceeds the card's numeric range.")
        result[key] = value
    return result


class CardLibrary:
    def __init__(self, path):
        self.store = JsonStore(path)

    def list(self):
        return [{"key": key, "title": values[-1]["form"]["title"], "version": values[-1]["version"]}
                for key, values in sorted(self.store.value.items())]

    def get(self, key, version=None):
        entries = self.store.value.get(key, [])
        if not entries:
            raise ValueError("Unknown card.")
        item = entries[-1] if version is None else next((v for v in entries if v["version"] == version), None)
        if item is None:
            raise ValueError("Unknown card version.")
        return {**deepcopy(item), "key": key, "versions": [e["version"] for e in entries]}

    def save(self, key, revision, form):
        if not isinstance(key, str) or not ID.fullmatch(key):
            raise ValueError("Use a lowercase local card ID.")
        form = validate_form(form)
        def change(data):
            entries = data.get(key, [])
            current = entries[-1]["version"] if entries else 0
            if type(revision) is not int or revision != current:
                raise ValueError("The card changed. Read the latest version first.")
            return {**data, key: [*entries[-11:], {"version": current + 1, "form": form}]}
        self.store.update(change)
        return self.get(key)

    def remove(self, key, version):
        def change(data):
            entries = data.get(key, [])
            if not entries or entries[-1]["version"] != version:
                raise ValueError("The card changed. Read the latest version first.")
            return {k: v for k, v in data.items() if k != key}
        self.store.update(change)
