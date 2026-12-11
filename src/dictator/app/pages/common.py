"""Small helpers shared by the area settings pages."""
from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable, Coroutine
from typing import Any

import shiboken6
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

from ..bridge import Bridge
from ..i18n import tr
from ..window import confirm_box, page_title

ERROR_STYLE = "color: #e03131;"
OK_STYLE = "color: #2f9e44;"


def muted() -> str:
    """Secondary text colour: the window text blended towards the background (works in light and dark themes)."""
    pal = QApplication.palette()
    fg, bg = pal.color(QPalette.ColorRole.WindowText), pal.color(QPalette.ColorRole.Window)

    def mix(a: int, b: int) -> int:
        return round(a * 0.62 + b * 0.38)
    return f"rgb({mix(fg.red(), bg.red())}, {mix(fg.green(), bg.green())}, {mix(fg.blue(), bg.blue())})"


def muted_style() -> str:
    return f"color: {muted()};"


def alive(obj: Any) -> bool:
    """False once Qt deleted the widget (callbacks from other threads may arrive late)."""
    try:
        return obj is not None and shiboken6.isValid(obj)
    except Exception:  # noqa: BLE001
        return False


def run(bridge: Bridge, owner: QWidget, coro: Coroutine[Any, Any, Any],
        on_done: Callable[[Any], None] | None = None) -> None:
    """bridge.run_async, but: nothing reaches a deleted widget, and a stopped harness loop becomes an error value."""
    try:
        bridge.h.loop  # noqa: B018 - raises when the harness loop isn't running
    except RuntimeError as e:
        coro.close()
        if on_done is not None:
            on_done(e)
        return

    def done(result: Any) -> None:
        if on_done is not None and alive(owner):
            on_done(result)

    bridge.run_async(coro, done if on_done is not None else None)


def run_blocking(bridge: Bridge, owner: QWidget, fn: Callable[..., Any], *args: Any,
                 on_done: Callable[[Any], None] | None = None) -> None:
    """Run a blocking call in a worker thread (via the harness loop) and deliver the result on the UI thread."""
    run(bridge, owner, asyncio.to_thread(fn, *args), on_done)


async def on_loop(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run a quick sync call on the harness loop (for APIs that schedule loop work, e.g. debounced saves)."""
    return fn(*args, **kwargs)


def hint(text: str) -> QLabel:
    """Secondary text; the app style sheet colours #Muted, so it follows a day/night switch."""
    lbl = QLabel(text)
    lbl.setObjectName("Muted")
    lbl.setWordWrap(True)
    lbl.setTextFormat(Qt.TextFormat.RichText)
    lbl.setOpenExternalLinks(True)
    return lbl


def note_label() -> QLabel:
    lbl = QLabel()
    lbl.setWordWrap(True)
    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lbl.setVisible(False)
    return lbl


def show_note(lbl: QLabel, text: str, ok: bool | None = None) -> None:
    lbl.setText(text)
    lbl.setVisible(bool(text))
    lbl.setStyleSheet(OK_STYLE if ok is True else ERROR_STYLE if ok is False else "")


def section(text: str) -> QLabel:
    """A section caption in the accent colour (messenger settings style)."""
    lbl = QLabel(text)
    lbl.setObjectName("Caption")
    lbl.setStyleSheet("margin-top: 14px; margin-left: 4px;")
    return lbl


def error_text(e: BaseException) -> str:
    if isinstance(e, RuntimeError) and "loop is not running" in str(e):
        return tr("ui.loop_not_running")
    return str(e) or e.__class__.__name__


def confirm(parent: QWidget, text: str, action: str | None = None, danger: bool = False) -> bool:
    """Ask before acting, with the action's verb on the button (Qt's own Yes/No would stay in English)."""
    return confirm_box(parent, text, action or tr("btn.confirm"), danger=danger)


def scrolled(inner: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidget(inner)
    return area


def unavailable(title: str) -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(page_title(title))
    lay.addWidget(QLabel(tr("area.unavailable")))
    lay.addStretch()
    return w


def local_time(value: Any) -> str:
    """ISO-8601 (or epoch seconds) → local "YYYY-MM-DD HH:MM"."""
    try:
        if isinstance(value, (int, float)):
            when = dt.datetime.fromtimestamp(value)
        else:
            when = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if when.tzinfo is not None:
                when = when.astimezone()
        return when.strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return str(value or "")


class FlowLayout(QLayout):
    """A row of buttons that continues on the next line when the page is narrow (no horizontal scrolling).
    Items added with stretch=True (`add_stretch`) push what follows to the right edge of the line."""

    def __init__(self, parent: QWidget | None = None, spacing: int = 6):
        super().__init__(parent)
        self._items: list = []
        self._gap = spacing
        self._push: set[int] = set()
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:  # noqa: N802 - Qt API
        self._items.append(item)

    def addWidget(self, w: QWidget) -> None:  # noqa: N802 - Qt API
        self.addChildWidget(w)
        self.addItem(QWidgetItem(w))

    def add_stretch(self) -> None:
        """What comes next goes to the right edge (like QHBoxLayout.addStretch)."""
        self._push.add(len(self._items))

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i: int):  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i: int):  # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._place(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._place(rect, apply=True)

    def sizeHint(self) -> QSize:  # noqa: N802
        visible = [it for it in self._items if not it.isEmpty()]
        w = sum(it.sizeHint().width() for it in visible) + self._gap * max(0, len(visible) - 1)
        h = max((it.sizeHint().height() for it in visible), default=0)
        return QSize(w, h)

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for it in self._items:
            if not it.isEmpty():
                size = size.expandedTo(it.minimumSize())
        return size

    def _place(self, rect: QRect, apply: bool) -> int:
        """Lay the items out in lines; returns the height used."""
        lines: list[list] = [[]]
        x = 0
        for i, it in enumerate(self._items):
            if it.isEmpty():
                continue
            w = it.sizeHint().width()
            if lines[-1] and x + w > rect.width():
                lines.append([])
                x = 0
            lines[-1].append((i, it))
            x += w + self._gap
        y = rect.y()
        for line in lines:
            if not line:
                continue
            h = max(it.sizeHint().height() for _i, it in line)
            if apply:
                used = sum(it.sizeHint().width() for _i, it in line) + self._gap * (len(line) - 1)
                spare = max(0, rect.width() - used)
                x = rect.x()
                for i, it in line:
                    if i in self._push and (i, it) != line[0]:
                        x += spare
                        spare = 0
                    it.setGeometry(QRect(QPoint(x, y + (h - it.sizeHint().height()) // 2), it.sizeHint()))
                    x += it.sizeHint().width() + self._gap
            y += h + self._gap
        return max(0, y - rect.y() - self._gap)


class _FocusMirror(QObject):
    """Keeps the separate label in step with its check box: keyboard focus (the box has no text to colour; it
    follows the box's focusVisible property from app/focus.py, so a click doesn't colour it), shown/hidden and
    enabled/disabled."""

    def __init__(self, box: QCheckBox, label: QLabel):
        super().__init__(box)
        self.label = label

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        t = e.type()
        if t == QEvent.Type.DynamicPropertyChange and e.propertyName().data() == b"focusVisible":
            on = bool(obj.property("focusVisible"))
            if bool(self.label.property("focused")) != on:
                self.label.setProperty("focused", on)
                self.label.style().unpolish(self.label)
                self.label.style().polish(self.label)
        elif t in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self.label.setVisible(t == QEvent.Type.ShowToParent)
        elif t == QEvent.Type.EnabledChange:
            self.label.setEnabled(obj.isEnabled())
        return False


class _BoxLabel(QLabel):
    def __init__(self, text: str, box: QCheckBox):
        super().__init__(text)
        self.box = box
        self.setWordWrap(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("CheckLabel")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(120)

    def mousePressEvent(self, _e) -> None:  # noqa: N802
        if self.box.isEnabled():
            self.box.toggle()
            self.box.setFocus(Qt.FocusReason.MouseFocusReason)


def wrapping_check(box: QCheckBox, *, trailing: bool = False) -> QWidget:
    """A check box whose label wraps on a narrow page (a plain QCheckBox keeps one line and widens the page).
    The box keeps its signals and state; its text moves to a label that toggles it when clicked."""
    holder = QWidget()
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(12)
    text = box.text()
    box.setText("")
    box.setAccessibleName(text)
    label = _BoxLabel(text, box)
    label.setEnabled(box.isEnabled())
    if box.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide) and box.isHidden():
        label.hide()
    box.installEventFilter(_FocusMirror(box, label))
    lay.addWidget(label, 1)
    lay.insertWidget(1 if trailing else 0, box, 0, Qt.AlignmentFlag.AlignVCenter)
    return holder
