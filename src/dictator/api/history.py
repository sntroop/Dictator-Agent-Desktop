"""Chat history kept by Dictator (on macOS Telegram kept it in ai-assistant/history.json).

Used to show the desktop chat window and to seed a new Hermes session with the conversation so far
(`[This chat so far, as the user sees it …]`, last turns up to 24 KB, as upstream).
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from ..core.chat_projects import first_chat_title
from ..core.jsonstore import JsonStore
from .chat_drafts import ChatDrafts

MAX_MESSAGES = 400
SEED_BYTES = 24 * 1024
UPLOAD_NOTE = ('\n\n[The user attached files. Open one with mcp__telegram__open_attachment {"id": "<id>"}, '
               'which saves it to ~/uploads:]\n')
_OLD_FILE = re.compile(r"^- (.+) \(([^()\n]+), (\d+) bytes\): id (up_[0-9a-f]{16})$")


def attachment_note(files: list[dict]) -> str:
    return UPLOAD_NOTE + "\n".join(f"- {f['name']} ({f['mime_type']}, {f['size']} bytes): id {f['id']}" for f in files)


def _read_entry(entry: dict) -> dict:
    # Earlier versions saved the agent's attachment instructions verbatim in the user's message.
    if entry.get("role") != "user" or "attachments" in entry:
        return entry
    caption, marker, listing = str(entry.get("text", "")).rpartition(UPLOAD_NOTE)
    if not marker:
        return entry
    files = []
    for line in listing.splitlines():
        match = _OLD_FILE.fullmatch(line)
        if not match:
            return entry
        name, mime, size, uid = match.groups()
        files.append({"id": uid, "name": name, "mime_type": mime, "size": int(size)})
    return {**entry, "text": caption, "attachments": files} if files else entry


def _safe(chat: str) -> str:
    return re.sub(r"[^0-9A-Za-z_-]", "_", chat)[:64] or "chat"


class ChatHistory:
    def __init__(self, folder: Path):
        self.folder = folder
        self.drafts = ChatDrafts(folder / "metadata" / "drafts.sqlite3")
        self._names = JsonStore(folder / "metadata" / "titles.json", dict)

    def named_chats(self) -> tuple[str, ...]:
        return tuple(self._names.value)

    def custom_title(self, chat: str) -> str:
        return self._names.value.get(chat, "")

    def rename(self, chat: str, title: str) -> None:
        title = " ".join(title.split())[:100].rstrip()
        if title == self.custom_title(chat):
            return

        def change(names):
            updated = dict(names)
            if title:
                updated[chat] = title
            else:
                updated.pop(chat, None)
            return updated

        self._names.update(change)

    def title(self, chat: str, messages: list[dict]) -> str:
        return self.custom_title(chat) or first_chat_title(messages)

    def _store(self, chat: str) -> JsonStore:
        return JsonStore(self.folder / f"{_safe(chat)}.json", list)

    def messages(self, chat: str) -> list[dict]:
        v = self._store(chat).value
        return [_read_entry(m) for m in v if isinstance(m, dict)] if isinstance(v, list) else []

    def append(self, chat: str, role: str, text: str, **extra) -> dict:
        entry = {"role": role, "text": text, "at": time.time(), **extra}
        if role == "user" and UPLOAD_NOTE in text:
            entry.setdefault("attachments", [])  # a pasted example in a new message is literal text

        def add(items: list) -> list:
            items.append(entry)
            return items[-MAX_MESSAGES:]

        self._store(chat).update(add)
        return entry

    def save_steps(self, chat: str, at: float, steps: list[dict]) -> None:
        def update(items):
            for m in reversed(items):
                if m.get("role") == "user" and m.get("at") == at:
                    m["steps"] = steps
                    break
        self._store(chat).update(update)

    def choose_card(self, chat, card_id, revision, choice):
        from ..core.chat_cards import apply_card

        result = None

        def change(items):
            nonlocal result
            for msg in items:
                card = msg.get("card")
                if isinstance(card, dict) and card.get("id") == card_id:
                    result = apply_card(card, choice) if card["revision"] == revision else card
                    msg["card"] = result
                    return
            raise KeyError(card_id)
        self._store(chat).update(change)
        return result

    def clear(self, chat: str) -> None:
        self._store(chat).replace([])

    def project_context(self, members: tuple[str, ...], current: str) -> list[dict]:
        """A bounded cross-chat handoff drawn from the most recently updated conversations."""
        siblings = []
        for chat in members:
            if chat != current:
                try:
                    siblings.append((self._store(chat).path.stat().st_mtime_ns, chat))
                except FileNotFoundError:
                    continue
        result = []
        for _, chat in sorted(siblings, reverse=True):
            messages = self.messages(chat)
            excerpt = []
            for msg in reversed(messages):
                role, text = msg.get("role"), msg.get("text")
                if role in ("user", "assistant") and isinstance(text, str) and text.strip():
                    if len(text) > 650:
                        text = text[:400] + " […] " + text[-240:]
                    excerpt.append({"role": role, "text": text})
                if len(excerpt) == 6:
                    break
            if excerpt:
                result.append({"chat_id": chat, "title": self.title(chat, messages), "messages": excerpt[::-1]})
            if len(result) == 4:
                break
        return result

    def project_page(self, chat: str, before: int | None = None, *, limit=6, chunk_size=1800) -> dict:
        """Page back through visible dialogue. Cursors are character offsets in the saved conversation."""
        messages = self.messages(chat)
        remaining = max(0, before) if before is not None else None
        position = 0
        chunks = []
        for msg in messages:
            role, value = msg.get("role"), msg.get("text")
            if role not in ("user", "assistant") or not isinstance(value, str) or not value.strip():
                continue
            end = len(value) if remaining is None else min(len(value), max(0, remaining - position))
            if not end:
                break
            # Keep the end of a long reply, without constructing chunks for its entire prefix.
            start = max(0, end - limit * chunk_size)
            for offset in range(start, end, chunk_size):
                chunks.append((position + offset, {"role": role, "text": value[offset:min(offset + chunk_size, end)]}))
            chunks = chunks[-limit:]
            position += len(value)
        older = chunks[0][0] if chunks else 0
        return {"messages": [item for _, item in chunks], "next_before": older or None}

    def search_project(self, members: tuple[str, ...], query: str, offset: int) -> dict:
        matches = []
        count = 0
        for chat in members:
            for msg in reversed(self.messages(chat)):
                role, value = msg.get("role"), msg.get("text")
                if role not in ("user", "assistant") or not isinstance(value, str):
                    continue
                pos = value.lower().find(query.lower())
                if pos < 0:
                    continue
                if count >= offset:
                    if len(matches) == 12:
                        return {"matches": matches, "next_offset": count}
                    matches.append({"chat_id": chat, "role": role, "excerpt": value[max(0, pos - 160):pos + 500]})
                count += 1
        return {"matches": matches, "next_offset": None}

    def chats(self, prefix: str = "local-") -> list[tuple[str, float]]:
        """Chats with a saved history whose id starts with `prefix`, newest activity first: [(chat, epoch)]."""
        out: list[tuple[str, float]] = []
        if not self.folder.is_dir():
            return out
        for f in self.folder.glob(f"{_safe(prefix)}*.json"):
            if f.name.endswith(".tmp"):
                continue
            items = self.messages(f.stem)
            if items:
                out.append((f.stem, float(items[-1].get("at") or f.stat().st_mtime)))
        return sorted(out, key=lambda x: x[1], reverse=True)

    def delete(self, chat: str) -> None:
        """Forget a chat entirely (its file goes too)."""
        self.drafts.forget_outgoing(chat)
        self.rename(chat, "")
        self.drafts.save(chat, "", [])
        path = self.folder / f"{_safe(chat)}.json"
        try:
            path.unlink(missing_ok=True)
        except OSError:
            self.clear(chat)

    def seed(self, chat: str, exclude_last_user: bool = True) -> str:
        """The recent conversation as plain text, newest last, at most SEED_BYTES."""
        items = self.messages(chat)
        if exclude_last_user and items and items[-1].get("role") == "user":
            items = items[:-1]
        lines: list[str] = []
        size = 0
        for m in reversed(items):
            who = "User" if m.get("role") == "user" else "You"
            line = f"{who}: {m.get('text', '')}"
            if m.get("attachments"):
                line += attachment_note(m["attachments"])
            size += len(line.encode("utf-8")) + 1
            if size > SEED_BYTES:
                break
            lines.append(line)
        return "\n".join(reversed(lines))
