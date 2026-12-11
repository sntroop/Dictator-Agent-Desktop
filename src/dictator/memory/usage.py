"""Opt-in navigation history from the foreground Telegram client."""
import datetime as dt
import secrets
import sqlite3
import threading
import time
from collections import defaultdict
from pathlib import Path

from ..core.jsonstore import atomic_write_bytes

DAY = 86_400
PEER_TYPES = {"private", "group", "bot", "channel", "saved", "unknown"}
FEATURES = {"Profile", "Search", "Settings"}


class TelegramUsage:
    def __init__(self, directory: Path, clock=time.time):
        self.marker = directory / "telegram-usage-consent"
        self.database = directory / "telegram-usage.sqlite"
        self.clock = clock
        self.lock = threading.RLock()

    def _epoch(self) -> str:
        try:
            value = self.marker.read_bytes()
        except FileNotFoundError:
            return ""
        return value.decode("ascii") if len(value) == 32 and value.isalnum() else ""

    @property
    def enabled(self) -> bool:
        return bool(self._epoch())

    def set_enabled(self, enabled: bool) -> None:
        with self.lock:
            if enabled and not self.enabled:
                self.clear()
                atomic_write_bytes(self.marker, secrets.token_hex(16).encode())
            elif not enabled:
                self.marker.unlink(missing_ok=True)
                self.clear()

    def clear(self) -> None:
        with self.lock:
            self.database.unlink(missing_ok=True)

    def record(self, kind: str, name: str, peer_type: str, consent: str | None = None) -> bool:
        with self.lock:
            epoch = self._epoch()
            if not epoch or (consent is not None and consent != epoch):
                return False
            name = " ".join(name.split())[:80]
            if not name or not ((kind == "feature" and name in FEATURES and not peer_type)
                                or (kind == "chat" and peer_type in PEER_TYPES)):
                return False
            now = int(self.clock())
            db = sqlite3.connect(self.database)
            try:
                with db:
                    db.execute("CREATE TABLE IF NOT EXISTS visits (at INTEGER, kind TEXT, name TEXT, type TEXT)")
                    db.execute("CREATE INDEX IF NOT EXISTS by_time ON visits(at)")
                    db.execute("DELETE FROM visits WHERE at < ?", (now - 30 * DAY,))
                    if db.execute("SELECT 1 FROM visits WHERE at > ? AND kind=? AND name=? AND type=? LIMIT 1",
                                  (now - 120, kind, name, peer_type)).fetchone():
                        return False
                    db.execute("INSERT INTO visits VALUES (?,?,?,?)", (now, kind, name, peer_type))
                    db.execute("DELETE FROM visits WHERE rowid <= (SELECT rowid FROM visits "
                               "ORDER BY rowid DESC LIMIT 1 OFFSET 20000)")
                return True
            finally:
                db.close()

    def digests(self, after: str = "", days: int = 14, include_today: bool = False) -> list[tuple[str, str]]:
        with self.lock:
            if not self.enabled or not self.database.exists():
                return []
            now = self.clock()
            today = dt.date.fromtimestamp(now)
            oldest = today - dt.timedelta(days=days - int(include_today))
            start = dt.datetime.combine(oldest, dt.time()).timestamp()
            db = sqlite3.connect(self.database)
            try:
                with db:
                    db.execute("DELETE FROM visits WHERE at < ?", (now - 30 * DAY,))
                    rows = db.execute("SELECT at, name, type, kind FROM visits WHERE at >= ? ORDER BY at",
                                      (start,)).fetchall()
            finally:
                db.close()
        grouped = defaultdict(lambda: defaultdict(list))
        for at, name, peer_type, kind in rows:
            stamp = dt.datetime.fromtimestamp(at)
            day = stamp.date().isoformat()
            if day > after and (include_today or stamp.date() < today):
                grouped[day][(peer_type or kind, name)].append(stamp.strftime("%H:%M"))
        result = []
        for day, entries in grouped.items():
            ranked = sorted(entries.items(), key=lambda entry: -len(entry[1]))[:20]
            lines = [f"{kind} · {name} — {len(times)} ({times[0]}–{times[-1]})"
                     for (kind, name), times in ranked]
            result.append((day, day + "\n" + "\n".join(lines)))
        return result
