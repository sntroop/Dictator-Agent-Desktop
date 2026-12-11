"""Motion for native Qt navigation and switches. Widgets keep their normal input and state."""
from __future__ import annotations

from collections.abc import Callable

import shiboken6
from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QPropertyAnimation, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QTabWidget,
    QWidget,
)

from . import theme
from .menu_motion import MotionTexture, spring


class PageSlide(QWidget):
    """Composite two page renders above the stack; the destination stays live underneath."""

    def __init__(self, canvas: QWidget):
        super().__init__(canvas)
        self.hide()
        self.before = QPixmap()
        self.after = QPixmap()
        self.forward = True
        self.progress = self.speed = 0.0
        self.texture = MotionTexture(horizontal=True)
        self.clock = QVariantAnimation(self)
        self.clock.setStartValue(0.0)
        self.clock.setEndValue(1.0)
        self.clock.setDuration(260)
        self.clock.valueChanged.connect(self._frame)
        self.clock.finished.connect(self.clear)
        canvas.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Hide):
            self.clear()
        return False

    def clear(self):
        self.clock.stop()
        self.hide()
        self.before = QPixmap()
        self.after = QPixmap()
        self.texture = MotionTexture(horizontal=True)

    def start(self, old: QWidget, new: QWidget, forward: bool):
        # A second click continues from the frame already on screen.
        before = self.grab() if self.isVisible() else old.grab()
        self.clock.stop()
        self.setGeometry(self.parentWidget().rect())
        self.before, self.after = before, new.grab()
        self.forward, self.progress = forward, 0.0
        self.raise_()
        self.show()
        self.clock.start()

    def _frame(self, value):
        self.progress, self.speed = spring(value)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        width, height = self.width(), self.height()
        # During a push the arriving page travels the full width. The underlying page
        # recedes more slowly. A pop runs the same composition in reverse.
        travel = self.progress if self.forward else 1 - self.progress
        back, front = (self.before, self.after) if self.forward else (self.after, self.before)
        edge = round(width * (1 - travel))
        base = QColor(theme.current().page)
        p.fillRect(self.rect(), base)
        p.drawPixmap(QPoint(-round(width * 0.24 * travel), 0), back)
        p.fillRect(0, 0, edge, height, QColor(0, 0, 0, round(36 * travel)))
        shadow = QLinearGradient(edge - 14, 0, edge, 0)
        shadow.setColorAt(0, QColor(0, 0, 0, 0))
        shadow.setColorAt(1, QColor(0, 0, 0, 35))
        p.fillRect(edge - 14, 0, 14, height, shadow)
        p.fillRect(edge, 0, width - edge, height, base)
        self.texture.draw(p, front, QRectF(QPoint(edge, 0), front.deviceIndependentSize()), self.speed * .42)


class StackMotion(QObject):
    """Follow real selection changes, including keyboard and programmatic navigation."""

    def __init__(self, stack: QStackedWidget, slide: PageSlide, rank: Callable | None = None):
        super().__init__(stack)
        self.stack, self.slide = stack, slide
        self.rank = rank or stack.indexOf
        self.direction: bool | None = None
        self.previous = stack.currentWidget()
        stack.currentChanged.connect(self._changed)
        stack.widgetRemoved.connect(self._removed)

    def _removed(self, _index):
        self.previous = self.stack.currentWidget()

    def _changed(self, _index):
        old, self.previous = self.previous, self.stack.currentWidget()
        new = self.previous
        if not self.stack.isVisible() or old is new:
            return
        has_source = old is not None and shiboken6.isValid(old) and self.stack.indexOf(old) >= 0
        if not has_source or new is None or theme.reduced_motion():
            self.slide.clear()
            return
        forward = self.direction if self.direction is not None else self.rank(new) >= self.rank(old)
        self.slide.start(old, new, forward)


class SlidingTabs(QTabWidget):
    def __init__(self):
        super().__init__()
        stack = self.findChild(QStackedWidget, "qt_tabwidget_stackedwidget")
        self.motion = StackMotion(stack, PageSlide(stack))


class DockIndicator(QFrame):
    """A single rounded selection that moves between the dock's buttons."""

    def __init__(self, dock: QWidget):
        super().__init__(dock)
        self.setObjectName("DockSelection")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.target = None
        self.hide()
        self.clock = QPropertyAnimation(self, b"geometry", self)
        self.clock.setDuration(220)
        self.clock.setEasingCurve(QEasingCurve.Type.OutCubic)

    def select(self, button):
        if self.target is button:
            return
        if self.target is not None:
            self.target.removeEventFilter(self)
        self.clock.stop()
        animate = self.isVisible() and not theme.reduced_motion()
        self.target = button
        button.installEventFilter(self)
        self.lower()
        self.show()
        if animate:
            self.clock.setStartValue(self.geometry())
            self.clock.setEndValue(button.geometry())
            self.clock.start()
        else:
            self.setGeometry(button.geometry())

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show):
            self.clock.stop()
            self.setGeometry(watched.geometry())
        return False


class Switch(QCheckBox):
    """A standard check box with a painted, continuously moving thumb."""

    def __init__(self, *args):
        super().__init__(*args)
        self.position = 0.0
        self.target = False
        self.clock = QVariantAnimation(self)
        self.clock.setDuration(195)
        self.clock.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.clock.valueChanged.connect(self._frame)
        self.toggled.connect(self._sync)

    def _frame(self, value):
        self.position = value
        self.update()

    def _sync(self):
        checked = self.isChecked()
        if self.target == checked:
            return
        self.target = checked
        self.clock.stop()
        if self.isVisible() and not theme.reduced_motion():
            self.clock.setStartValue(self.position)
            self.clock.setEndValue(float(checked))
            self.clock.start()
        else:
            self._frame(float(checked))

    def showEvent(self, event):
        self.clock.stop()
        self.target = self.isChecked()
        self.position = float(self.target)
        super().showEvent(event)

    def paintEvent(self, event):
        # Refreshes and permission rollbacks can update the checked state with signals blocked.
        self._sync()
        super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        box = QRectF(self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, opt, self))
        if box.isEmpty():
            return
        c = theme.current()
        off = QColor("#53647b" if c.night else "#8998ab")
        on = QColor(c.accent if c is theme.MAC else "#299666" if c.night else "#218660")
        v = self.position
        channels = zip(off.getRgbF()[:3], on.getRgbF()[:3], strict=True)
        track = QColor.fromRgbF(*(a + (b - a) * v for a, b in channels))
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setOpacity(1.0 if self.isEnabled() else 0.5)
        p.setBrush(track)
        radius = box.height() / 2
        p.drawRoundedRect(box, radius, radius)
        v = 1 - v if self.layoutDirection() == Qt.LayoutDirection.RightToLeft else v
        x = box.x() + (box.width() - box.height()) * v + 2
        p.setBrush(QColor("white"))
        p.drawEllipse(QRectF(x, box.y() + 2, box.height() - 4, box.height() - 4))
