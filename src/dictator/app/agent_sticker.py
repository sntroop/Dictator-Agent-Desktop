import hashlib
import re
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QSaveFile
from PySide6.QtGui import QImageReader, QMovie

from . import theme

MAX_BYTES = 3 * 1024 * 1024


def install(h, chat, source):
    path = Path(source)
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Choose a sticker of up to 3 MB.")
    buf = QBuffer()
    buf.setData(data)
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buf)
    size = reader.size()
    if not reader.canRead() or bytes(reader.format()).lower() not in (b"gif", b"webp", b"png") or not (
            1 <= size.width() <= 1024 and 1 <= size.height() <= 1024):
        raise ValueError("Choose a GIF, WebP or PNG up to 1024 × 1024.")
    folder = h.paths.state / "agent-stickers"
    folder.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()
    out = QSaveFile(str(folder / digest))
    if not out.open(QIODevice.OpenModeFlag.WriteOnly) or out.write(data) != len(data) or not out.commit():
        raise OSError("The sticker could not be saved.")
    h.chat_profiles.set(chat, sticker=digest)


def resource(h, chat):
    key = h.chat_profiles.get(chat).get("sticker", "")
    return str(h.paths.state / "agent-stickers" / key) if isinstance(key, str) and re.fullmatch(r"[a-f0-9]{64}", key) else ""


def movie(path, size, parent, changed):
    clip = QMovie(path, parent=parent)
    if not clip.isValid():
        clip.deleteLater()
        return None
    clip.setScaledSize(size)
    clip.frameChanged.connect(lambda _: changed(clip.currentPixmap()))
    clip.jumpToFrame(0)
    if clip.frameCount() != 1 and not theme.reduced_motion():
        clip.start()
    return clip
