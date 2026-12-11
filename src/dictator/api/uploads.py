"""User attachments the agent can open (port of Uploads.swift / UploadStore).

Kept in memory and mirrored to %LOCALAPPDATA%\\Dictator\\uploads for up to 24 h so an agent restart can still
open them. Limits as upstream: at most 10 files and 40 MB per message.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import secrets
import threading
import time
from pathlib import Path

from ..contracts import Upload

MAX_FILES = 10
MAX_BYTES = 40 * 1024 * 1024
KEEP_SECONDS = 24 * 3600


class UploadLimit(Exception):
    pass


def decode_attachment(payload: dict) -> dict:
    encoded = payload.get("data")
    if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValueError("Provide a base64 file up to 40 MB.")
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError("Invalid attachment data.") from exc
    if len(data) > MAX_BYTES:
        raise ValueError("The attachment is larger than 40 MB.")
    name = str(payload.get("name") or "file").replace("\\", "/").rsplit("/", 1)[-1] or "file"
    mime = payload.get("mime") or mimetypes.guess_type(name)[0] or "application/octet-stream"
    return {"name": name, "mime_type": mime, "data": data, "size": len(data)}


class FileUploadStore:
    def __init__(self, folder: Path):
        self.folder = folder
        self._lock = threading.Lock()
        self._items: dict[str, Upload] = {}

    def add(self, name: str, mime: str, data: bytes, *, memory_only=False) -> Upload:
        if len(data) > MAX_BYTES:
            raise UploadLimit(f"{name} is larger than 40 MB")
        uid = "up_" + secrets.token_hex(8)
        up = Upload(id=uid, name=Path(name).name or "file", mime=mime or "application/octet-stream", data=data,
                    created=time.time())
        with self._lock:
            self._items[uid] = up
            if memory_only:
                return up
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / f"{uid}.bin").write_bytes(data)
            (self.folder / f"{uid}.json").write_text(json.dumps({"name": up.name, "mime": up.mime,
                                                                  "created": up.created}), encoding="utf-8")
        self.sweep()
        return up

    def add_many(self, files: list[dict], *, memory_only=False) -> list[Upload]:
        if len(files) > MAX_FILES:
            raise UploadLimit("at most 10 files per message")
        total = sum(len(f["data"]) for f in files)
        if total > MAX_BYTES:
            raise UploadLimit("at most 40 MB of files per message")
        return [self.add(f.get("name", "file"), f.get("mime_type") or f.get("mime", ""), f["data"],
                         memory_only=memory_only) for f in files]

    def forget_memory(self, ids):
        with self._lock:
            for uid in ids:
                self._items.pop(uid, None)

    def get(self, upload_id: str) -> Upload | None:
        if not upload_id.startswith("up_") or not upload_id[3:].isalnum():
            return None
        with self._lock:
            if upload_id in self._items:
                return self._items[upload_id]
            meta = self.folder / f"{upload_id}.json"
            blob = self.folder / f"{upload_id}.bin"
            if meta.exists() and blob.exists():
                m = json.loads(meta.read_text(encoding="utf-8"))
                up = Upload(id=upload_id, name=m["name"], mime=m["mime"], data=blob.read_bytes(), created=m["created"])
                self._items[upload_id] = up
                return up
        return None

    def sweep(self) -> None:
        cutoff = time.time() - KEEP_SECONDS
        with self._lock:
            for uid in [k for k, v in self._items.items() if v.created < cutoff]:
                self._items.pop(uid, None)
            for meta in self.folder.glob("up_*.json"):
                try:
                    if json.loads(meta.read_text(encoding="utf-8")).get("created", 0) < cutoff:
                        meta.unlink(missing_ok=True)
                        meta.with_suffix(".bin").unlink(missing_ok=True)
                except (OSError, ValueError):
                    continue
