"""Native attachment tiles and the in-chat photo viewer."""
from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QLocale, QRect, QRectF, QSaveFile, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImageReader, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme
from .i18n import tr


def _source(file: dict, folder: Path):
    if isinstance(file.get("data"), bytes):
        buf = QBuffer()
        buf.setData(file["data"])
        buf.open(QIODevice.OpenModeFlag.ReadOnly)
        return buf
    uid = file.get("id")
    if folder is not None and isinstance(uid, str) and re.fullmatch(r"up_[0-9a-f]{16}", uid):
        path = folder / (uid + ".bin")
        if path.is_file():
            return str(path)
    return None


def _photo(file: dict, folder: Path, bound: QSize | None) -> QPixmap:
    name = str(file.get("name", "")).lower()
    if not str(file.get("mime_type", "")).startswith("image/") and not name.endswith(
        (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".avif", ".heic", ".tif", ".tiff")
    ):
        return QPixmap()
    src = _source(file, folder)
    if src is None:
        return QPixmap()
    reader = QImageReader(src)
    reader.setDecideFormatFromContent(True)
    fmt = bytes(reader.format()).lower()
    if fmt not in (b"png", b"jpeg", b"gif", b"bmp", b"webp", b"avif", b"heif", b"tiff", b"ico"):
        return QPixmap()
    reader.setAutoTransform(True)
    size = reader.size()
    if not size.isValid():
        return QPixmap()
    if bound and (size.width() > bound.width() or size.height() > bound.height()):
        reader.setScaledSize(size.scaled(bound, Qt.AspectRatioMode.KeepAspectRatio))
    return QPixmap.fromImage(reader.read())


def _save(file: dict, folder: Path, parent: QWidget) -> None:
    name = Path(file["name"]).name or "file"
    path, _ = QFileDialog.getSaveFileName(parent, tr("attachment.save"), name)
    if not path:
        return
    src = _source(file, folder)
    if src is None:
        QMessageBox.information(parent, name, tr("attachment.unavailable"))
        return
    try:
        data = bytes(src.data()) if isinstance(src, QBuffer) else Path(src).read_bytes()
        out = QSaveFile(path)
        if not out.open(QIODevice.OpenModeFlag.WriteOnly) or out.write(data) != len(data) or not out.commit():
            raise OSError(out.errorString())
    except OSError as exc:
        QMessageBox.warning(parent, tr("attachment.save"), str(exc))


class PhotoViewer(QDialog):
    def __init__(self, file: dict, folder: Path, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(file["name"])
        self.photo = _photo(file, folder, None)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll = QScrollArea()
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll.setWidget(self.image)
        layout = QVBoxLayout(self)
        layout.addWidget(self.scroll, 1)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QWidget()
        bar.setObjectName("ViewerBar")
        buttons = QHBoxLayout(bar)
        buttons.setContentsMargins(14, 6, 10, 6)
        title = QLabel(file["name"])
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setMinimumWidth(0)
        title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        buttons.addWidget(title, 1)
        self.setObjectName("PhotoViewer")
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setStyleSheet("""
            QDialog#PhotoViewer, QScrollArea, QScrollArea > QWidget > QWidget {background:#101114;}
            QWidget#ViewerBar {background:#222428;}
            #ViewerBar QLabel, #ViewerBar QPushButton {color:#f5f5f5;}
            #ViewerBar QPushButton:hover, #ViewerBar QPushButton:checked {background:#393b40;}
        """)
        self.zoom = QPushButton("100 %")
        self.zoom.setCheckable(True)
        self.zoom.toggled.connect(self.fit)
        buttons.addWidget(self.zoom)
        save = QPushButton(tr("attachment.save"))
        save.clicked.connect(lambda: _save(file, folder, self))
        buttons.addWidget(save)
        close = QPushButton(tr("btn.close"))
        close.clicked.connect(self.close)
        buttons.addWidget(close)
        layout.insertWidget(0, bar)
        room = parent.screen().availableGeometry().size()
        self.resize(min(1000, round(room.width() * 0.85)), min(760, round(room.height() * 0.85)))

    def fit(self):
        if self.photo.isNull():
            self.image.setText(tr("attachment.unavailable"))
            self.image.adjustSize()
            return
        area = self.scroll.viewport().size().boundedTo(self.photo.size())
        pm = self.photo if self.zoom.isChecked() else self.photo.scaled(
            area, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        self.image.setPixmap(pm)
        self.image.resize(pm.size())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()


class MediaTile(QAbstractButton):
    def __init__(self, file: dict, folder: Path, *, draft: bool = False, outgoing: bool = False):
        super().__init__()
        self.file, self.folder, self.draft, self.outgoing = file, folder, draft, outgoing
        self.photo = _photo(file, folder, QSize(560, 360))
        self.name = str(file.get("name") or "file")
        self.available = isinstance(file.get("data"), bytes) or _source(file, folder) is not None
        action = tr("attachment.save") if self.photo.isNull() else tr("attachment.open_photo")
        self.setToolTip(self.name + "\n" + (action if self.available else tr("attachment.missing")))
        self.setAccessibleName(self.name)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self.activate)
        self.fit(self.preferred_width())

    def preferred_width(self):
        if self.draft:
            return 72 if not self.photo.isNull() else 190
        return 300 if self.photo.isNull() else max(90, min(self.photo.width(), 390))

    def fit(self, width: int):
        if self.draft:
            self.setFixedSize(self.preferred_width(), 64)
        elif self.photo.isNull():
            self.setFixedSize(width, 58)
        else:
            height = round(width * self.photo.height() / self.photo.width())
            self.setFixedSize(width, max(38, min(255, height)))

    def activate(self):
        if _source(self.file, self.folder) is None:
            QMessageBox.information(self, self.name, tr("attachment.unavailable"))
        elif not self.photo.isNull():
            viewer = PhotoViewer(self.file, self.folder, self.window())
            viewer.open()
        else:
            _save(self.file, self.folder, self)

    def paintEvent(self, event):
        c = theme.current()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(bounds, 10, 10)
        p.setClipPath(clip)
        fg = c.bubble_out_text if self.outgoing else c.text
        if not self.photo.isNull():
            p.fillPath(clip, QColor(15, 22, 32))
            size = self.photo.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding
                                            if self.draft else Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(0, 0, size.width(), size.height())
            target.moveCenter(self.rect().center())
            p.drawPixmap(target, self.photo)
        else:
            p.fillPath(clip, QColor(255, 255, 255, 28) if self.outgoing else QColor(c.card))
            icon_color = fg if self.outgoing else c.accent
            circle = QRectF(6, (self.height() - 36) / 2, 36, 36)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 40) if self.outgoing else QColor(c.accent_soft))
            p.drawEllipse(circle)
            p.drawPixmap(14, (self.height() - 20) // 2, 20, 20, icons.pixmap("file", icon_color, 20, self.devicePixelRatioF()))
            pad = 28 if self.draft else 40
            if not self.draft and self.available:
                p.drawPixmap(self.width() - 31, (self.height() - 18) // 2, 18, 18,
                             icons.pixmap("download", icon_color, 18, self.devicePixelRatioF()))
            room = max(1, self.width() - 47 - pad)
            p.setFont(theme.font(10, QFont.Weight.DemiBold))
            p.setPen(QColor(fg))
            p.drawText(QRect(46, 6, room, 25), Qt.AlignmentFlag.AlignVCenter,
                       QFontMetrics(p.font()).elidedText(self.name, Qt.TextElideMode.ElideMiddle, room))
            p.setFont(theme.font(8.5))
            p.setPen(QColor(c.time_out if self.outgoing else c.muted))
            size = self.file.get("size", 0)
            info = QLocale().formattedDataSize(size)
            ext = Path(self.name).suffix[1:9].upper()
            detail = "  ·  ".join(x for x in (ext, info) if x) if self.available else tr("attachment.missing")
            p.drawText(QRect(46, 29, room, 23), Qt.AlignmentFlag.AlignVCenter, detail)
        if self.hasFocus():
            p.setPen(QColor(c.accent))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(bounds.adjusted(1, 1, -1, -1), 11, 11)


class AttachmentPreview(QDialog):
    """Review a local draft. Files are submitted only by the chat's normal send action."""

    def __init__(self, files, caption, folder, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(tr("attachment.preview"))
        self.resize(min(465, parent.window().width() - 40), min(560, parent.window().height() - 50))
        self.files = list(files)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        self.title = QLabel()
        self.title.setObjectName("TopTitle")
        layout.addWidget(self.title)
        gallery = QScrollArea(widgetResizable=True)
        gallery.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setContentsMargins(2, 2, 2, 2)
        for file in files:
            line = QWidget()
            item = QHBoxLayout(line)
            item.setContentsMargins(0, 0, 0, 0)
            tile = MediaTile(file, folder)
            tile.fit(min(310, tile.preferred_width()))
            item.addWidget(tile)
            item.addStretch()
            remove = QPushButton("×")
            remove.setToolTip(tr("btn.remove") + " · " + tile.name)
            remove.setAccessibleName(remove.toolTip())
            remove.setFixedSize(30, 30)
            remove.setStyleSheet("padding:0;")
            remove.clicked.connect(lambda _=False, f=file, row=line: self.remove_file(f, row))
            item.addWidget(remove, 0, Qt.AlignmentFlag.AlignTop)
            rows.addWidget(line)
        rows.addStretch()
        gallery.setWidget(body)
        layout.addWidget(gallery, 1)
        self.caption = QPlainTextEdit()
        self.caption.setPlaceholderText(tr("attachment.caption"))
        self.caption.setAccessibleName(tr("attachment.caption"))
        self.caption.setPlainText(caption)
        self.caption.setFixedHeight(66)
        layout.addWidget(self.caption)
        actions = QHBoxLayout()
        back = QPushButton(tr("dashboard.chat"))
        back.clicked.connect(self.reject)
        actions.addWidget(back)
        actions.addStretch()
        self.send = theme.mark(QPushButton(tr("btn.send")), primary=True)
        self.send.clicked.connect(self.accept)
        actions.addWidget(self.send)
        layout.addLayout(actions)
        self.refresh_title()

    def remove_file(self, file, row):
        self.files = [other for other in self.files if other is not file]
        row.hide()
        row.deleteLater()
        self.refresh_title()

    def refresh_title(self):
        self.title.setText(tr("attachment.preview_count", n=len(self.files)))
        self.send.setEnabled(bool(self.files))
