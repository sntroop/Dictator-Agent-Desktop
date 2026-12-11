"""Chat widgets in a messenger style: wallpaper, message bubbles with tails, date chips, a typing bubble,
the composer bar with an attachment strip, and a floating "scroll to bottom" button."""
from __future__ import annotations

import datetime as dt
import math
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPoint, QPropertyAnimation, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QImage,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import icons, theme
from .attachments import MediaTile
from .i18n import tr
from .logo import LogoBadge
from .turn_activity import TurnActivity

BUBBLE_MAX = 560
GROUP_SECONDS = 300
MAX_BUBBLES = 300          # live bubbles in one view; older ones are dropped while the reader is at the bottom


def _discard(w: QWidget | None) -> None:
    if w is not None:
        w.hide()
        w.setParent(None)
        w.deleteLater()


def _clock(at: float | None) -> str:
    return time.strftime("%H:%M", time.localtime(at)) if at else ""


def _day_label(at: float) -> str:
    day = dt.date.fromtimestamp(at)
    today = dt.date.today()
    if day == today:
        return tr("chat.today")
    if day == today - dt.timedelta(days=1):
        return tr("chat.yesterday")
    return day.strftime("%d.%m.%Y")


def tool_button(name: str, tip: str = "", size: int = 24, box: int = 40) -> QToolButton:
    b = QToolButton()
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setIconSize(QSize(size, size))
    b.setFixedSize(box, box)
    b.setToolTip(tip)
    b.setAccessibleName(tip)
    b.setProperty("glyph", name)
    b.setIcon(icons.icon(name, theme.current().muted, size))
    return b


def recolor(button: QToolButton, color: str | None = None) -> None:
    name = button.property("glyph")
    if name:
        button.setIcon(icons.icon(name, color or theme.current().muted, button.iconSize().width()))


class Wallpaper(QWidget):
    """The chat background. The messages scroll over it on a transparent viewport, so every scroll step repaints
    the part they uncover: it is drawn once per size and theme into a pixmap, and each repaint only copies the
    damaged part (no gradients and a thousand dots per frame)."""

    def __init__(self) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._cache: QPixmap | None = None
        self._key: tuple = ()
        theme.on_change(self, lambda _c: self._drop())

    def _drop(self) -> None:
        self._cache = None
        self.update()

    def hideEvent(self, e) -> None:  # noqa: N802 - a window-sized picture per chat adds up: keep the shown one only
        super().hideEvent(e)
        self._cache = None

    def _pixmap(self) -> QPixmap:
        dpr = self.devicePixelRatioF() or 1.0
        key = (self.width(), self.height(), dpr, theme.current().night)
        if self._cache is None or self._key != key:
            pm = QPixmap(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)))
            pm.setDevicePixelRatio(dpr)
            p = QPainter(pm)
            theme.paint_wallpaper(p, QRectF(0, 0, self.width(), self.height()))
            p.end()
            self._cache, self._key = pm, key
        return self._cache

    def paintEvent(self, e: QPaintEvent) -> None:  # noqa: N802
        pm = self._pixmap()
        if not self.isVisible():
            # A transition can render a hidden page once after hideEvent released its wallpaper.
            self._cache = None
        r = QRectF(e.rect())
        dpr = pm.devicePixelRatio()
        p = QPainter(self)
        p.drawPixmap(r, pm, QRectF(r.x() * dpr, r.y() * dpr, r.width() * dpr, r.height() * dpr))
        p.end()


class Pill(QLabel):
    """A centred translucent chip on the wallpaper (dates, service notes)."""

    def __init__(self, text: str):
        super().__init__(text)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.restyle()
        theme.on_change(self, lambda _c: self.restyle())

    def restyle(self) -> None:
        c = theme.current()
        self.setStyleSheet(f"background: {c.service_bg}; color: {c.text}; border: none;"
                           "border-radius: 10px; padding: 3px 8px; font-size: 9pt; font-weight: 600;")


class Bubble(QWidget):
    """One message: text (Markdown) plus the time (and read checks for own messages) in the corner."""

    quote = Signal(str)
    save_prompt = Signal(str)

    def __init__(self, text: str, outgoing: bool, at: float | None, tail: bool = True, *,
                 files: list[dict] | None = None, uploads: Path | None = None):
        super().__init__()
        self.message_actions = None
        self.outgoing, self.tail, self.at = outgoing, tail, at
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        lay = QVBoxLayout(self)
        if outgoing:
            lay.setContentsMargins(12, 7, 11, 6)
        else:
            lay.setContentsMargins(0, 4, 0, 5)
        lay.setSpacing(0)
        self.media = [MediaTile(file, uploads, outgoing=outgoing) for file in files or []]
        for tile in self.media:
            lay.addWidget(tile)
        if self.media:
            lay.setSpacing(4)
        self.label = QLabel()
        self.label.setTextFormat(Qt.TextFormat.MarkdownText)
        self.label.setWordWrap(True)
        self.label.setOpenExternalLinks(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                           | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        self.label.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.caption = QBoxLayout(QBoxLayout.Direction.TopToBottom)
        self.caption.setContentsMargins(0, 0, 0, 0)
        self.caption.setSpacing(0)
        self.caption.addWidget(self.label)
        lay.addLayout(self.caption)
        self.meta = QLabel()
        self.meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        self.caption.addWidget(self.meta)
        if self.outgoing and self.media and not self.media[0].photo.isNull():
            lay.setContentsMargins(4, 3, 4, 4)
            self.caption.setContentsMargins(6, 1, 6, 0)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self._doc: QTextDocument | None = None
        self._doc_key: tuple = ()
        self._natural = 0.0
        self._fitted: tuple = ()
        self._meta_width = 0
        self.raw = text
        self.label.setText(text or " ")
        self.label.setVisible(bool(text) or not self.media)
        self.restyle()
        theme.on_change(self, lambda _c: self.restyle())

    def set_text(self, text: str) -> None:
        if text == self.raw and self._fitted:
            return
        self.raw = text
        self.label.setText(text or " ")
        self.fit()

    def _layout(self) -> QTextDocument:
        """The Markdown is parsed once per text and font, not on every resize of the window."""
        key = (self.raw, self.label.font().key())
        if self._doc is None or self._doc_key != key:
            doc = QTextDocument()
            doc.setDefaultFont(self.label.font())
            doc.setDocumentMargin(0)
            doc.setMarkdown(self.raw or " ")
            doc.setTextWidth(-1)
            self._natural = doc.idealWidth()        # the longest line, unwrapped
            self._doc, self._doc_key = doc, key
        return self._doc

    def fit(self, max_width: int | None = None) -> None:
        """Shrink-wrap: as wide as the longest line (and the time), at most max_width."""
        if max_width is not None:
            self.max_width = max_width
        limit = max(24, getattr(self, "max_width", BUBBLE_MAX) - 24)
        doc = self._layout()
        key = (self._doc_key, limit, self._meta_width)
        if key == self._fitted:                    # same text, font and room: nothing moves
            return
        self._fitted = key
        if self._natural + 4 <= limit:             # fits on its lines: no wrapping to lay out
            ideal = self._natural
        else:
            doc.setTextWidth(limit)
            ideal = doc.idealWidth()
        media_width = max((tile.preferred_width() for tile in self.media), default=0)
        width = max(1, min(limit, max(int(ideal) + 4, self._meta_width, media_width)))
        for tile in self.media:
            tile.fit(width)
        inline = (self.outgoing and not self.media and doc.blockCount() == 1
                  and self._natural + self._meta_width + 12 <= limit)
        self.caption.setDirection(QBoxLayout.Direction.LeftToRight if inline else QBoxLayout.Direction.TopToBottom)
        self.caption.setSpacing(6 if inline else 0)
        if inline:
            width = max(1, round(self._natural) + 2)
        self.label.setVisible(bool(self.raw) or not self.media)
        if self.label.width() != width or self.label.minimumWidth() != width:
            self.label.setFixedWidth(width)
        self.label.setMinimumHeight(self.label.heightForWidth(width))

    def set_tail(self, tail: bool) -> None:
        self.tail = tail
        self.update()

    def restyle(self) -> None:
        c = theme.current()
        fg = c.bubble_out_text if self.outgoing else c.bubble_in_text
        self.label.setStyleSheet(f"color: {fg}; background: transparent; font-size: 15px;")
        self.meta.setFont(theme.font(8.5))
        self._meta_width = QFontMetrics(self.meta.font()).horizontalAdvance("00:00 ✓✓") + 8
        tc = c.time_out if self.outgoing else c.time_in
        checks = ""
        if self.outgoing:
            checks = " ✓✓"
        self.meta.setText(f"<span style='color:{tc}; font-size:8.5pt'>{_clock(self.at)}{checks}</span>")
        self.meta.setVisible(self.outgoing)
        if not self.outgoing:
            self.setToolTip(_clock(self.at))
            self._meta_width = 0
        self.fit()
        self.update()

    def _menu(self, pos) -> None:
        c = theme.current()
        menu = QMenu(self)
        copy = menu.addAction(icons.icon("copy", c.muted, 20), tr("chat.copy"))
        selected = self.label.selectedText()
        quote = menu.addAction(tr("chat.quote")) if self.raw and self.receivers("2quote(QString)") else None
        save = menu.addAction(tr("short.save_selection")) if self.raw and self.receivers("2save_prompt(QString)") else None
        if self.message_actions and (selected or self.raw):
            self.message_actions(menu, selected or self.raw)
        picked = menu.exec(self.mapToGlobal(pos))
        if picked is copy:
            QApplication.clipboard().setText(selected or self.raw)
        elif picked is not None and picked is quote:
            self.quote.emit(selected or self.raw)
        elif picked is not None and picked is save:
            self.save_prompt.emit(selected or self.raw)
        menu.deleteLater()

    def paintEvent(self, _e: QPaintEvent) -> None:  # noqa: N802
        if not self.outgoing:
            return
        c = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = theme.bubble_path(rect, True, self.tail)
        p.fillPath(path, QColor(c.bubble_out))


class TypingBubble(QWidget):
    """Three pulsing dots in an incoming bubble while the reply hasn't started."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(64, 36)
        self.timer = QTimer(self, interval=32)
        self.timer.timeout.connect(self.update)
        self.started = 0.0

    def showEvent(self, event):
        super().showEvent(event)
        self.started = time.monotonic()
        if not theme.reduced_motion():
            self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, _e: QPaintEvent) -> None:  # noqa: N802
        c = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        phase = (time.monotonic() - self.started) / 1.18
        for i in range(3):
            pulse = max(0.0, math.sin(math.tau * (phase - i * 0.14))) if self.timer.isActive() else 0.0
            color = QColor(c.time_in)
            color.setAlphaF(0.65 + 0.35 * pulse)
            p.setBrush(color)
            p.setPen(Qt.PenStyle.NoPen)
            size = 6.5 + 1.4 * pulse
            p.drawEllipse(QRectF(22 + i * 10 - size / 2, 18 - size / 2 - 2.5 * pulse, size, size))
        p.end()


class EmptyCard(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("EmptyChat")
        self.setFixedWidth(250)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 21, 20, 20)
        layout.setSpacing(9)
        layout.addWidget(LogoBadge(48), 0, Qt.AlignmentFlag.AlignCenter)
        title = QLabel(tr("chat.empty.title"))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 17px; font-weight: 600;")
        layout.addWidget(title)
        hint = QLabel(tr("chat.empty.text"))
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(hint)


class _Row(QWidget):
    """Aligns a bubble left or right and keeps the room for its tail."""

    def __init__(self, child: QWidget, outgoing: bool, center: bool = False):
        super().__init__()
        self.child = child
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        if center:
            lay.addStretch()
            lay.addWidget(child)
            lay.addStretch()
        elif outgoing:
            lay.addStretch()
            lay.addWidget(child)
            lay.addSpacing(8)
        else:
            lay.addSpacing(8)
            lay.addWidget(child)
            lay.addStretch()


class HistoryPreview(QWidget):
    """Keep the visible message rows aligned while the live scroll area changes width."""

    def __init__(self, view):
        super().__init__(view)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.frame = view.scroll.viewport().grab()
        self.original_width = view.width()
        self.column_limit = view.column.maximumWidth()
        self.bands = []
        self.anchor = None
        rows = [(role, row) for role, row, _ in view.rows]
        if view.live_row is not None:
            rows.append(("in", view.live_row))
        if view.empty is not None:
            rows.append(("chip", view.empty))
        for role, row in rows:
            y = row.mapTo(view.scroll.viewport(), QPoint()).y()
            if y < view.height() and y + row.height() > 0:
                self.bands.append((role, y, row.height()))
                if self.anchor is None:
                    self.anchor = row, y
        self.setGeometry(view.rect())

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        old = min(self.original_width - 24, self.column_limit)
        new = min(self.width() - 24, self.column_limit)
        left = (self.width() - self.original_width - new + old) / 2
        for role, y, height in self.bands:
            shift = new - old
            dx = left + (shift if role == "out" else shift / 2 if role == "chip" else 0)
            p.setClipRect(0, y, self.width(), height)
            p.drawPixmap(round(dx), 0, self.frame)


class MessageView(QWidget):
    """Wallpaper + scrolling column of messages, centred at most 720 px wide, with a scroll-to-bottom button."""

    quote = Signal(str)
    card_choice = Signal(object, int)
    save_prompt = Signal(str)

    def __init__(self, *, shared_background: bool = False, uploads: Path | None = None, loop_status=None) -> None:
        super().__init__()
        self.uploads = uploads
        self.loop_status = loop_status
        self.message_actions = None
        self._preview = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.wall = QWidget() if shared_background else Wallpaper()
        outer.addWidget(self.wall)
        wl = QVBoxLayout(self.wall)
        wl.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.scroll.viewport().setAutoFillBackground(False)
        wl.addWidget(self.scroll)
        holder = QWidget()
        holder.setAutoFillBackground(False)
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(12, 0, 12, 0)
        hl.addStretch()
        self.column = QWidget()
        self.column.setMaximumWidth(760)
        self.column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        hl.addWidget(self.column, 100)
        hl.addStretch()
        self.lay = QVBoxLayout(self.column)
        self.lay.setContentsMargins(0, 10, 0, 12)
        self.lay.setSpacing(0)
        self.lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.lay.addSpacing(0)  # stable leading item for history trimming
        self.scroll.setWidget(holder)
        self.rows: list[tuple[str, QWidget, Bubble | None]] = []    # (role, row, bubble)
        self.last_at: float | None = None
        self.live: Bubble | None = None
        self.live_row: QWidget | None = None
        self.empty: QWidget | None = None
        self.activity: TurnActivity | None = None
        self.down = tool_button("down", tr("chat.down"), 26, 44)
        self.down.setParent(self.wall)
        self.down.hide()
        self.down.clicked.connect(lambda: self.scroll_to_bottom(animated=True))
        self._restyle_down()
        theme.on_change(self, lambda _c: self._restyle_down())
        bar = self.scroll.verticalScrollBar()
        bar.valueChanged.connect(self._scrolled)
        bar.rangeChanged.connect(self._range_changed)
        self._stick = True
        self._anim: QPropertyAnimation | None = None

    # building ------------------------------------------------------------------------------------------------
    def clear(self) -> None:
        while self.lay.count() > 1:
            _discard(self.lay.takeAt(1).widget())
        self.rows, self.last_at, self.live, self.live_row, self.empty = [], None, None, None, None
        self.activity = None

    def set_messages(self, messages: list[dict]) -> None:
        self.clear()
        for m in messages:
            self.add(m, scroll=False)
        if not messages:
            self._show_empty()
        self._stick = True
        QTimer.singleShot(0, self.scroll_to_bottom)

    def _show_empty(self) -> None:
        if self.empty is None:
            self.empty = _Row(EmptyCard(), False, center=True)
            self.lay.addStretch()
            self.lay.addWidget(self.empty)
            self.lay.addStretch()

    def _drop_empty(self) -> None:
        if self.empty is not None:
            # remove the card and the trailing stretch added with it
            for i in reversed(range(1, self.lay.count())):
                _discard(self.lay.takeAt(i).widget())
            self.empty = None

    def add(self, message: dict, scroll: bool = True, *, animate: bool = True) -> Bubble:
        self._drop_empty()
        role = "out" if message.get("role") == "user" else "in"
        at = message.get("at") or time.time()
        if self.last_at is None or dt.date.fromtimestamp(self.last_at) != dt.date.fromtimestamp(at):
            self.lay.addSpacing(8)
            chip = _Row(Pill(_day_label(at)), False, center=True)
            self.lay.addWidget(chip)
            self.lay.addSpacing(8)
            self.rows.append(("chip", chip, None))
        same = bool(self.rows) and self.rows[-1][0] == role and self.last_at is not None \
            and at - self.last_at < GROUP_SECONDS
        if same and self.rows[-1][2] is not None:
            self.rows[-1][2].set_tail(False)
        self.lay.addSpacing(4 if same else 12)
        bubble = Bubble(str(message.get("text", "")), role == "out", at,
                        files=message.get("attachments"), uploads=self.uploads)
        bubble.message_actions = self.message_actions
        if self.receivers("2quote(QString)"):
            bubble.quote.connect(self.quote.emit)
        if self.receivers("2save_prompt(QString)"):
            bubble.save_prompt.connect(self.save_prompt.emit)
        row = _Row(bubble, role == "out")
        self.lay.addWidget(row)
        self.rows.append((role, row, bubble))
        if isinstance(message.get("card"), dict):
            from .message_card import MessageCard

            widget = MessageCard(message["card"], self.card_choice, loop_status=self.loop_status)
            self.lay.addWidget(widget)
            self.rows.append(("card", widget, None))
        if message.get("steps"):
            self._activity_row(message["steps"], live=False)
        self.last_at = at
        self._fit(bubble)
        if scroll:
            self._stick = self._stick or role == "out"
            if animate:
                self._reveal(bubble)
        self._trim()
        return bubble

    def _activity_row(self, steps, live):
        panel = TurnActivity(steps, live=live)
        self.lay.addWidget(panel)
        self.rows.append(("activity", panel, None))
        return panel

    def show_activity(self, steps, phase):
        if self.activity is None:
            self.activity = self._activity_row(steps, live=True)
        self.activity.refresh(steps, phase)

    def finish_activity(self, steps):
        panel, self.activity = self.activity, None
        if panel is None:
            return
        if steps:
            panel.refresh(steps)
        else:
            self.rows.remove(("activity", panel, None))
            self.lay.removeWidget(panel)
            _discard(panel)

    def _reveal(self, bubble: Bubble) -> None:
        if not self._stick or not self.isVisible() or theme.reduced_motion():
            return
        effect = QGraphicsOpacityEffect(bubble)
        effect.setOpacity(0.3)
        bubble.setGraphicsEffect(effect)
        animation = QPropertyAnimation(effect, b"opacity", bubble)
        animation.setDuration(190)
        animation.setStartValue(0.3)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.finished.connect(lambda: bubble.setGraphicsEffect(None))
        animation.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    def _trim(self) -> None:
        """Drop the oldest bubbles above MAX_BUBBLES (a chat open for days kept thousands, each re-fitted on every
        resize). Only while the reader is at the bottom: removing rows above them would move what they read."""
        extra = sum(1 for _r, _w, b in self.rows if b is not None) - MAX_BUBBLES
        if extra <= 0 or not self._stick:
            return
        while extra > 0 and self.rows:
            _role, row, bubble = self.rows.pop(0)
            while self.lay.count() > 1:                       # the row and the spacing in front of it
                w = self.lay.takeAt(1).widget()
                if w is not None:
                    _discard(w)
                    if w is row:
                        break
            if bubble is not None:
                extra -= 1
        while self.rows and self.rows[0][0] in ("activity", "card"):
            _role, orphan, _bubble = self.rows.pop(0)
            self.lay.removeWidget(orphan)
            _discard(orphan)
        first = self.rows[0][2] if self.rows else None
        if first is not None:                                 # the oldest day left keeps its chip
            chip = _Row(Pill(_day_label(first.at or time.time())), False, center=True)
            self.lay.insertSpacing(1, 8)
            self.lay.insertWidget(2, chip)
            self.lay.insertSpacing(3, 8)
            self.rows.insert(0, ("chip", chip, None))

    def set_live(self, text: str | None) -> None:
        """None removes the streaming bubble; "" shows the typing dots; text shows a growing reply."""
        if text is None:
            if self.live_row is not None:
                self.lay.removeWidget(self.live_row)
                _discard(self.live_row)
            self.live, self.live_row = None, None
            return
        self._drop_empty()
        if not text:
            if self.live_row is None or self.live is not None:
                self.set_live(None)
                self.live_row = _Row(TypingBubble(), False)
                self.lay.addWidget(self.live_row)
            return
        if self.live is None:
            self.set_live(None)
            self.live = Bubble(text, False, time.time())
            self.live_row = _Row(self.live, False)
            self.lay.addWidget(self.live_row)
            self._fit(self.live)
            self._reveal(self.live)
        else:
            self.live.set_text(text)

    # geometry ------------------------------------------------------------------------------------------------
    def _fit(self, bubble: Bubble) -> None:
        # from the viewport, not the column: the column is held as wide as its widest bubble, so after the window
        # got narrower it still reported the old width and the bubbles were cut off at the right edge
        room = self.scroll.viewport().width() - 24                     # holder margins 12 + 12
        width = min(self.column.maximumWidth(), room) if room > 0 else (self.width() or 700)
        room = max(48, width - 20)
        bubble.fit(min(room, 650, int(width * .88)) if bubble.outgoing else room)

    def freeze_layout(self):
        if self._preview is None and self.isVisible():
            self._preview = HistoryPreview(self)
            self.scroll.hide()
            self._preview.show()
            self._preview.raise_()

    def thaw_layout(self):
        if self._preview is None:
            return
        preview, self._preview = self._preview, None
        anchor = preview.anchor if not self._stick else None
        self.scroll.show()
        self._refit()
        preview.hide()
        preview.deleteLater()
        def restore():
            if self._preview is not None:
                return
            if self._stick:
                self.scroll_to_bottom()
            elif anchor and any(row is anchor[0] for _, row, _ in self.rows):
                row, y = anchor
                bar = self.scroll.verticalScrollBar()
                bar.setValue(bar.value() + row.mapTo(self.scroll.viewport(), QPoint()).y() - y)
        QTimer.singleShot(0, self, restore)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if self._preview is not None:
            self._preview.setGeometry(self.rect())
        else:
            self._refit()
        self.down.move(self.wall.width() - self.down.width() - 18, self.wall.height() - self.down.height() - 14)

    def _refit(self):
        for _role, _row, bubble in self.rows:
            if bubble is not None:
                self._fit(bubble)
        if self.live is not None:
            self._fit(self.live)

    def _restyle_down(self) -> None:
        c = theme.current()
        self.down.setStyleSheet(f"QToolButton {{ background: {c.window}; border-radius: 22px; }}"
                                f"QToolButton:hover {{ background: {c.hover}; }}")
        recolor(self.down)

    def at_bottom(self) -> bool:
        bar = self.scroll.verticalScrollBar()
        return bar.value() >= bar.maximum() - 40

    def _scrolled(self, _v: int) -> None:
        self._stick = self.at_bottom()
        self.down.setVisible(not self._stick)
        self.down.raise_()

    def _range_changed(self, _lo: int, _hi: int) -> None:
        if self._stick:
            self.scroll_to_bottom()

    def scroll_to_bottom(self, animated: bool = False) -> None:
        bar = self.scroll.verticalScrollBar()
        self._stick = True
        if animated and not theme.reduced_motion():
            self._anim = QPropertyAnimation(bar, b"value", self)
            self._anim.setDuration(200)
            self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._anim.setEndValue(bar.maximum())
            self._anim.start()
        else:
            bar.setValue(bar.maximum())


class Composer(QPlainTextEdit):
    """Grows from one line to eight; Enter sends, Shift+Enter breaks the line; pasted/dropped files attach."""

    send = Signal()
    files = Signal(list)
    photo = Signal(QImage)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("Composer")
        self.setPlaceholderText(tr("chat.placeholder"))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().contentsChanged.connect(self._grow)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._grow()

    def _grow(self) -> None:
        fm = QFontMetrics(self.font())
        lines = int(self.document().size().height())
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if lines > 8
                                        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(max(40, min(8, lines) * fm.lineSpacing() + 17))

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (e.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send.emit()
            return
        super().keyPressEvent(e)

    def canInsertFromMimeData(self, source) -> bool:  # noqa: N802
        local_files = source.hasUrls() and all(u.isLocalFile() for u in source.urls())
        return local_files or source.hasImage() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:  # noqa: N802
        if source.hasUrls() and all(u.isLocalFile() for u in source.urls()):
            self.files.emit([u.toLocalFile() for u in source.urls()])
            return
        if source.hasImage():
            image = source.imageData()
            self.photo.emit(image.toImage() if isinstance(image, QPixmap) else QImage(image))
            return
        super().insertFromMimeData(source)


class AttachStrip(QWidget):
    """The bar above the composer listing files waiting to be sent."""

    removed = Signal(object)

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder
        self.setObjectName("AttachStrip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        self.scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        self.row = QHBoxLayout(holder)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(6)
        self.row.addStretch()
        self.tiles: list[MediaTile] = []
        self.scroll.setWidget(holder)
        self.scroll.setFixedHeight(80)
        lay.addWidget(self.scroll, 1)
        self.review = tool_button("more", tr("attachment.preview"), 20, 32)
        lay.addWidget(self.review)
        self.hide()

    def show_files(self, files: list[dict]) -> None:
        for tile in self.tiles.copy():
            if not any(tile.file is f for f in files):
                self.row.removeWidget(tile)
                self.tiles.remove(tile)
                _discard(tile)
        for file in files:
            if any(tile.file is file for tile in self.tiles):
                continue
            tile = MediaTile(file, self.folder, draft=True)
            remove = tool_button("close", tr("btn.remove") + " · " + tile.name, 12, 22)
            remove.setParent(tile)
            remove.setStyleSheet("QToolButton { background: rgba(16,23,36,210); border-radius: 11px; padding: 0; }")
            recolor(remove, "#ffffff")
            remove.move(tile.width() - 25, 3)
            remove.clicked.connect(lambda _=False, f=file: self.removed.emit(f))
            self.row.insertWidget(len(self.tiles), tile)
            self.tiles.append(tile)
        self.setVisible(bool(files))


class InputBar(QWidget):
    """[attach] [composer……] [send/stop] — the bottom bar of the chat."""

    def __init__(self, on_send: Callable[[], None], on_attach: Callable[[], None]):
        super().__init__()
        self.setObjectName("InputBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 3, 10, 6)
        lay.setSpacing(1)
        self.input = Composer()
        lay.addWidget(self.input)
        self.controls = QHBoxLayout()
        self.controls.setContentsMargins(0, 0, 0, 0)
        self.controls.setSpacing(4)
        lay.addLayout(self.controls)
        self.attach = tool_button("attach", tr("btn.attach"), 21, 30)
        self.attach.setObjectName("AttachButton")
        self.attach.clicked.connect(on_attach)
        self.controls.addWidget(self.attach)
        self.controls.addStretch()
        self.voice_cancel = tool_button("close", tr("btn.cancel"), 15, 26)
        self.voice_cancel.hide()
        self.controls.addWidget(self.voice_cancel)
        self.mic = tool_button("mic", tr("voice.start"), 21, 30)
        self.mic.setObjectName("ChatMic")
        self.controls.addWidget(self.mic)
        self.voice_note = QLabel()
        self.voice_note.setTextFormat(Qt.TextFormat.PlainText)
        self.voice_note.setObjectName("Muted")
        self.voice_note.setWordWrap(True)
        self.voice_note.hide()
        lay.insertWidget(1, self.voice_note)
        self.voice_state = ""
        self.send_btn = tool_button("send", tr("btn.send"), 19, 30)
        self.send_btn.setObjectName("SendButton")
        self.send_btn.clicked.connect(on_send)
        self.input.send.connect(on_send)
        self.controls.addWidget(self.send_btn)
        self.busy = False
        self.has_files = False
        self.can_queue = False
        self._look: tuple = ()
        self.input.textChanged.connect(self._typed)
        theme.on_change(self, lambda _c: self.refresh(force=True))
        self.refresh()

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.refresh()

    def voice_status(self, state, note=""):
        self.voice_state = state
        self.voice_note.setText(note)
        self.voice_note.setVisible(bool(note))
        self.refresh(force=True)

    def _typed(self) -> None:
        """Every key press lands here: only an empty <-> non-empty change recolours the send button."""
        if self.busy and not self.can_queue:
            return
        has_text = self.has_files or bool(self.input.toPlainText().strip())
        if self._look and self._look[1] == has_text:
            return
        self.refresh()

    def refresh(self, force: bool = False) -> None:
        c = theme.current()
        look = (self.busy, self.has_files or bool(self.input.toPlainText().strip()), c.night)
        if look == self._look and not force:
            return
        self._look = look
        recolor(self.attach, c.text)
        self.send_btn.setVisible(bool(self.busy or look[1]))
        self.send_btn.setEnabled(not self.voice_state)
        self.mic.setVisible(not self.busy)
        self.mic.setEnabled(self.voice_state in ("", "recording"))
        recording = self.voice_state == "recording"
        self.mic.setProperty("glyph", "stop" if recording else "mic")
        self.mic.setToolTip(tr("voice.finish" if recording else "voice.start"))
        self.mic.setAccessibleName(self.mic.toolTip())
        recolor(self.mic, c.danger if recording else c.text)
        recolor(self.voice_cancel, c.muted)
        self.voice_cancel.setVisible(bool(self.voice_state))
        theme.mark(self.send_btn, idle=not (self.busy or look[1]))
        if self.busy and self.can_queue and look[1]:
            self.send_btn.setProperty("glyph", "send")
            self.send_btn.setToolTip(tr("outbox.queue"))
            recolor(self.send_btn, "#ffffff")
        elif self.busy:
            self.send_btn.setProperty("glyph", "stop")
            self.send_btn.setToolTip(tr("btn.stop"))
            recolor(self.send_btn, "#ffffff")
        else:
            self.send_btn.setProperty("glyph", "send")
            self.send_btn.setToolTip(tr("btn.send"))
            recolor(self.send_btn, "#ffffff" if look[1] else c.muted)
        self.send_btn.setAccessibleName(self.send_btn.toolTip())
