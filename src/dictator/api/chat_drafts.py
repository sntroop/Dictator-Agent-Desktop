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
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY, chat TEXT NOT NULL, "
                       "text TEXT NOT NULL, status TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS outgoing_files (item INTEGER REFERENCES outbox ON DELETE CASCADE, "
                       "position INTEGER, name TEXT NOT NULL, mime TEXT NOT NULL, data BLOB NOT NULL, "
                       "PRIMARY KEY (item, position))")
            yield db

    def chats(self) -> list[str]:
        if not self.path.is_file():
            return []
        try:
            with self._connection() as db:
                return [row[0] for row in db.execute("SELECT chat FROM drafts UNION SELECT chat FROM files "
                                                     "UNION SELECT chat FROM outbox")]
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

    def enqueue(self, chat, text, files, status):
        with self._connection() as db:
            number = db.execute("INSERT INTO outbox(chat,text,status) VALUES(?,?,?)", (chat, text, status)).lastrowid
            db.executemany("INSERT INTO outgoing_files VALUES(?,?,?,?,?)",
                           ((number, i, f["name"], f["mime_type"], f["data"]) for i, f in enumerate(files)))
            # Move the composer into the outbox atomically, including after a crash during send.
            db.execute("DELETE FROM drafts WHERE chat=?", (chat,))
            db.execute("DELETE FROM files WHERE chat=?", (chat,))
            return number

    def pending(self, chat):
        if not self.path.exists():
            return []
        with self._connection() as db:
            return list(db.execute("SELECT id,text,status FROM outbox WHERE chat=? ORDER BY id", (chat,)))

    def outgoing(self, chat, number):
        with self._connection() as db:
            row = db.execute("SELECT text FROM outbox WHERE chat=? AND id=?", (chat, number)).fetchone()
            if row is None:
                return None
            files = db.execute("SELECT name,mime,data FROM outgoing_files WHERE item=? ORDER BY position", (number,))
            return row[0], [dict(name=name, mime_type=mime, data=data, size=len(data)) for name, mime, data in files]

    def edit_outgoing(self, chat, number, text):
        with self._connection() as db:
            db.execute("UPDATE outbox SET text=? WHERE chat=? AND id=?", (text, chat, number))

    def mark_sending(self, chat, number):
        with self._connection() as db:
            db.execute("UPDATE outbox SET status='sending' WHERE chat=? AND id=?", (chat, number))

    def restore(self, chat, number):
        with self._connection() as db:
            original = db.execute("SELECT text FROM outbox WHERE chat=? AND id=?", (chat, number)).fetchone()
            if original is None:
                return False
            previous = db.execute("SELECT text FROM drafts WHERE chat=?", (chat,)).fetchone()
            has_files = db.execute("SELECT 1 FROM files WHERE chat=? LIMIT 1", (chat,)).fetchone()
            if previous or has_files:
                saved = db.execute("INSERT INTO outbox(chat,text,status) VALUES(?,?,'queued')",
                                   (chat, previous[0] if previous else "")).lastrowid
                db.execute("INSERT INTO outgoing_files SELECT ?,position,name,mime,data FROM files WHERE chat=?",
                           (saved, chat))
            db.execute("DELETE FROM files WHERE chat=?", (chat,))
            db.execute("INSERT INTO files SELECT ?,position,name,mime,data FROM outgoing_files WHERE item=?",
                       (chat, number))
            db.execute("INSERT OR REPLACE INTO drafts VALUES(?,?)", (chat, original[0]))
            db.execute("DELETE FROM outbox WHERE chat=? AND id=?", (chat, number))
            return True

    def forget_outgoing(self, chat, number=None):
        if self.path.exists():
            with self._connection() as db:
                if number is None:
                    db.execute("DELETE FROM outbox WHERE chat=?", (chat,))
                else:
                    db.execute("DELETE FROM outbox WHERE chat=? AND id=?", (chat, number))
