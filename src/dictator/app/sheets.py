"""Modal cards inside the desktop window. Requests share one FIFO so a new request never replaces a clicked one."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QEvent, QEventLoop, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from . import theme
from .menu_motion import MenuEffect, MotionTexture, spring


def sheet_host(widget):
    while widget is not None:
        if isinstance(widget, QMainWindow):
            return widget.centralWidget()
        widget = widget.parentWidget()
    return None


def label(text, name=""):
    result = QLabel()
    result.setObjectName(name)
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setWordWrap(True)
    result.setText(text)
    return result


def _scaled_card(rect, progress):
    rect = QRectF(rect)
    inset = (1 - progress) * .065
    return rect.adjusted(rect.width() * inset, rect.height() * inset, -rect.width() * inset, -rect.height() * inset)


class _ClosingCard(QWidget):
    """Finish the visual dismissal after the caller has received its answer and released the sheet."""

    def __init__(self, sheet):
        super().__init__(sheet.host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setGeometry(sheet.rect())
        self.card_rect = sheet.card.geometry()
        self.picture = sheet.card.grab()
        self.texture = MotionTexture()
        self.progress = sheet.progress
        self.clock = QVariantAnimation(self, startValue=self.progress, endValue=0.0, duration=130,
                                       easingCurve=QEasingCurve.Type.InCubic)
        self.clock.valueChanged.connect(self.frame)
        self.clock.finished.connect(self.deleteLater)
        self.show()
        self.raise_()
        self.clock.start()

    def frame(self, value):
        self.progress = value
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(5, 11, 18, round(148 * self.progress)))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = _scaled_card(self.card_rect, self.progress).translated(0, -6 * (1 - self.progress))
        self.texture.draw(painter, self.picture, rect, (1 - self.progress) * .8, self.progress)


class Sheet(QFrame):
    finished = Signal(int)

    def __init__(self, host: QWidget, title: str, width=440):
        super().__init__(host)
        self.host = host
        self.target_width = width
        self.result_code = None
        self.initial_focus = None
        self.return_action = None
        self.previous_focus = None
        self.setObjectName("SheetBackdrop")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.card = QFrame(self)
        self.card.setObjectName("SheetCard")
        self.content = QVBoxLayout(self.card)
        self.content.setContentsMargins(24, 22, 24, 20)
        self.content.setSpacing(12)
        self.heading = label(title, "SheetTitle")
        self.setAccessibleName(title)
        self.content.addWidget(self.heading)
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(8)
        self.buttons.addStretch()
        self.body = QVBoxLayout()
        self.body.setSpacing(9)
        self.content.addLayout(self.body)
        self.content.addSpacing(2)
        self.content.addLayout(self.buttons)
        self.hide()
        if not hasattr(host, "_sheet_queue"):
            host._sheet_queue = []
        self.progress = 1.0
        self.effect = None
        self.animation = None
        self.style_card(theme.current())
        theme.on_change(self, self.style_card)

    def style_card(self, c):
        self.setStyleSheet(
            f"QFrame#SheetBackdrop {{background:transparent;}} "
            f"QFrame#SheetCard {{background:{c.card};border:1px solid {c.divider};border-radius:19px;}} "
            f"QLabel {{background:transparent;color:{c.text};}} "
            f"QLabel#SheetTitle {{font-size:17pt;font-weight:600;}} "
            f"QLabel#SheetHint {{color:{c.muted};}} QLabel#SheetWarning {{color:{c.warn};}} "
            f"QFrame#SheetFacts {{background:{c.window};border-radius:12px;}} "
            f"QLineEdit {{background:{c.input_bg};border-radius:10px;padding:8px;}} "
            f"QLineEdit:focus {{border:1px solid {c.accent};}}"
        )

    def button(self, text, action, *, primary=False, danger=False):
        button = QPushButton(text, self.card)
        theme.mark(button, primary=primary, danger=danger)
        button.clicked.connect(action)
        self.buttons.addWidget(button)
        return button

    def present(self):
        queue = self.host._sheet_queue
        queue.append(self)
        if len(queue) == 1:
            self._reveal()

    def _reveal(self):
        self.previous_focus = QApplication.focusWidget()
        QApplication.instance().installEventFilter(self)
        self._place()
        self.show()
        self.raise_()
        (self.initial_focus or self).setFocus()
        if not theme.reduced_motion():
            self.effect = MenuEffect(self.card, card=True)
            self.card.setGraphicsEffect(self.effect)
            self.animation = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=205)
            self.animation.valueChanged.connect(self._frame)
            self.animation.finished.connect(self._clear_effect)
            self._frame(0.0)
            self.animation.start()

    def _frame(self, progress):
        self.progress, _ = spring(progress)
        if self.effect:
            self.effect.advance(progress)
        self.update()

    def _clear_effect(self):
        self.effect = None
        self.card.setGraphicsEffect(None)

    def paintEvent(self, _event):  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(5, 11, 18, round(148 * self.progress)))

    def _place(self):
        self.setGeometry(self.host.rect())
        width = min(self.target_width, max(1, self.width() - 32))
        self.card.setFixedWidth(width)
        self.content.activate()
        height = max(self.card.minimumSizeHint().height(), self.content.heightForWidth(width))
        self.card.setGeometry((self.width() - width) // 2, max(0, (self.height() - height) // 2), width, height)

    def eventFilter(self, watched, event):  # noqa: N802
        kind = event.type()
        if watched is self.host and kind == QEvent.Type.Resize:
            self._place()
        if kind == QEvent.Type.Shortcut and QApplication.activeWindow() is self.window():
            return True
        if kind not in (QEvent.Type.FocusIn, QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return False
        if not isinstance(watched, QWidget) or QWidget.window(watched) is not self.window():
            return False
        if kind == QEvent.Type.FocusIn and watched is not self and not self.isAncestorOf(watched):
            (self.initial_focus or self).setFocus()
            return True
        if kind == QEvent.Type.ShortcutOverride:
            event.accept()
            return True
        if kind == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
            if key in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
                if self.return_action and not event.isAutoRepeat():
                    if isinstance(watched, (QPushButton, QToolButton)) and self.card.isAncestorOf(watched):
                        watched.click()
                    else:
                        self.return_action()
                if self.return_action:
                    return True
            if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                forward = key == Qt.Key.Key_Tab and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                node = watched
                for _ in range(len(self.window().findChildren(QWidget)) + 2):
                    node = node.nextInFocusChain() if forward else node.previousInFocusChain()
                    if self.card.isAncestorOf(node) and node.isVisible() and node.isEnabled() and (
                            node.focusPolicy() & Qt.FocusPolicy.TabFocus):
                        node.setFocus()
                        break
                return True
        return False

    def exec(self):
        loop = QEventLoop()
        self.finished.connect(loop.quit)
        self.destroyed.connect(loop.quit)
        self.present()
        if self.result_code is None:
            loop.exec()
        return self.result_code or 0

    def accept(self):
        self.done(1)

    def reject(self):
        self.done(0)

    def done(self, result):
        if self.result_code is not None:
            return
        self.result_code = result
        queue = self.host._sheet_queue
        active = bool(queue) and queue[0] is self
        if self in queue:
            queue.remove(self)
        if active:
            QApplication.instance().removeEventFilter(self)
            if self.animation is not None:
                self.animation.stop()
                self._clear_effect()
            if self.isVisible() and self.progress > 0 and not theme.reduced_motion() and len(queue) == 0:
                _ClosingCard(self)
            self.hide()
            if self.previous_focus is not None and isValid(self.previous_focus):
                self.previous_focus.setFocus()
            if queue:
                queue[0]._reveal()
        self.finished.emit(result)


def text_sheet(host, title, prompt, value, password, action, cancel, hint=""):
    sheet = Sheet(host, title)
    if hint:
        sheet.body.addWidget(label(hint, "SheetHint"))
    field = QLineEdit(value)
    field.setAccessibleName(prompt)
    field_label = label(prompt, "SheetHint")
    field_label.setBuddy(field)
    sheet.body.addWidget(field_label)
    sheet.body.addWidget(field)
    if password:
        field.setEchoMode(QLineEdit.EchoMode.Password)
    sheet.button(cancel, sheet.reject)
    ok = sheet.button(action, sheet.accept, primary=True)
    if hint:
        field.setMaxLength(80)
        field.textChanged.connect(lambda s: ok.setEnabled(bool(s.strip())))
        ok.setEnabled(bool(value.strip()))
    sheet.initial_focus = field
    sheet.return_action = ok.click
    result = field.text() if sheet.exec() else None
    if isValid(sheet):
        field.clear()
        sheet.deleteLater()
    return result
