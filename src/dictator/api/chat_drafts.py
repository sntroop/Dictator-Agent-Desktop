"""Local unsent desktop messages. Text updates never rewrite attachment payloads."""
from __future__ import annotations

import logging
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


class ChatDrafts:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS drafts (chat TEXT PRIMARY KEY, text TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS files (chat TEXT NOT NULL, position INTEGER NOT NULL, "
                       "name TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY(chat, position))")
            yield db

    def chats(self) -> list[str]:
        if not self.path.is_file():
            return []
        try:
            with self._connection() as db:
                return [row[0] for row in db.execute("SELECT chat FROM drafts UNION SELECT chat FROM files")]
        except (OSError, sqlite3.Error) as exc:
            logging.getLogger(__name__).warning("Could not list saved drafts: %s", exc)
            return []

    def load(self, chat: str) -> tuple[str, list[dict]]:
        if not self.path.is_file():
            return "", []
        with self._connection() as db:
            text = db.execute("SELECT text FROM drafts WHERE chat=?", (chat,)).fetchone()
            files = db.execute("SELECT name, mime, data FROM files WHERE chat=? ORDER BY position", (chat,))
            return (text[0] if text else ""), [
                {"name": name, "mime_type": mime, "data": data, "size": len(data)} for name, mime, data in files
            ]

    def save(self, chat: str, text: str, files: list[dict] | None = None):
        if not text and not files and not self.path.exists():
            return
        with self._connection() as db:
            if text:
                db.execute("INSERT INTO drafts VALUES (?, ?) ON CONFLICT(chat) DO UPDATE SET text=excluded.text",
                           (chat, text))
            else:
                db.execute("DELETE FROM drafts WHERE chat=?", (chat,))
            if files is not None:
                db.execute("DELETE FROM files WHERE chat=?", (chat,))
                db.executemany("INSERT INTO files VALUES (?, ?, ?, ?, ?)",
                               ((chat, i, f["name"], f["mime_type"], f["data"]) for i, f in enumerate(files)))
