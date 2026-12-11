"""Local project folders. Chat histories keep their original identifiers when moved."""
import re
from pathlib import Path

from .jsonstore import atomic_write_json, load_json


class ChatProjects:
    def __init__(self, path: Path):
        self.path = path
        saved = load_json(path, dict)
        self.folders: dict[str, list[str]] = {}
        seen = set()
        for name, chats in saved.items() if isinstance(saved, dict) else ():
            if name.strip() and isinstance(chats, list):
                ids = [key for key in dict.fromkeys(c for c in chats if isinstance(c, str)) if key and key not in seen]
                self.folders[name] = ids
                seen.update(ids)

    def add(self, name: str) -> str:
        name = name.strip()[:80].strip()
        if not name:
            raise ValueError("Empty project name")
        existing = next((key for key in self.folders if key.casefold() == name.casefold()), None)
        if existing is not None:
            return existing
        self._save({**self.folders, name: []})
        return name

    def rename(self, current: str, name: str) -> None:
        if current not in self.folders:
            raise KeyError(current)
        name = name.strip()[:80].strip()
        if not name or any(key.casefold() == name.casefold() for key in self.folders if key != current):
            raise ValueError(name)
        if current != name:
            self._save({name if key == current else key: chats for key, chats in self.folders.items()})

    def remove(self, name: str) -> None:
        if name in self.folders:
            self._save({key: members for key, members in self.folders.items() if key != name})

    def owner(self, chat: str) -> str | None:
        return next((name for name, chats in self.folders.items() if chat in chats), None)

    def current(self, chat: str) -> tuple[str | None, tuple[str, ...]]:
        for name, chats in self.folders.items():
            if chat in chats:
                return name, tuple(chats)
        return None, ()

    def move(self, chat: str, name: str | None):
        if name is not None and name not in self.folders:
            raise KeyError(name)
        if self.owner(chat) == name:
            return
        folders = {key: [c for c in chats if c != chat] for key, chats in self.folders.items()}
        if name is not None:
            folders[name].insert(0, chat)
        self._save(folders)

    def _save(self, folders):
        atomic_write_json(self.path, folders, sort_keys=False)
        self.folders = folders


def message_preview(message: dict) -> str:
    return message.get("text") or ", ".join(f["name"] for f in message.get("attachments", []))


def first_chat_title(messages: list[dict]) -> str:
    """A chat is named after its first message, like a new conversation in a messenger."""
    for m in messages:
        if m.get("role") == "user":
            text = plain(message_preview(m).replace("📎", ""), 48)
            if text:
                return text
    return ""


def plain(text: str, limit: int = 120) -> str:
    """One line of preview text from Markdown."""
    text = re.sub(r"[`*_>#~\[\]]|\(https?://[^)]*\)", "", text or "")
    return " ".join(text.split())[:limit]
