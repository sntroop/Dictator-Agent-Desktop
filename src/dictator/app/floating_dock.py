"""Attach the floating conversation to an explicitly selected Windows window."""
import ctypes
import os
import sys
from ctypes import wintypes
from html import escape

from PySide6.QtCore import QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QToolButton

from . import icons, theme
from .i18n import tr


def window_at_cursor():
    if sys.platform != "win32":
        return None
    api = ctypes.windll.user32
    point = wintypes.POINT()
    if not api.GetCursorPos(ctypes.byref(point)):
        return None
    api.WindowFromPoint.argtypes = [wintypes.POINT]
    api.WindowFromPoint.restype = wintypes.HWND
    api.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    api.GetAncestor.restype = wintypes.HWND
    hwnd = api.GetAncestor(api.WindowFromPoint(point), 2)
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    api.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value or pid.value == os.getpid():
        return None
    title = ctypes.create_unicode_buffer(256)
    api.GetWindowTextW(wintypes.HWND(hwnd), title, len(title))
    return (hwnd, pid.value, title.value) if title.value else None


def target_rect(target):
    hwnd, pid, _ = target
    api = ctypes.windll.user32
    handle = wintypes.HWND(hwnd)
    actual = wintypes.DWORD()
    api.GetWindowThreadProcessId(handle, ctypes.byref(actual))
    if actual.value != pid or not api.IsWindowVisible(handle) or api.IsIconic(handle):
        return None
    rect = wintypes.RECT()
    if not api.GetWindowRect(handle, ctypes.byref(rect)):
        return None
    # Qt uses native origins but device-independent sizes on Windows multi-monitor desktops.
    cx, cy = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
    screens = QGuiApplication.screens()
    def distance(screen):
        g, scale = screen.geometry(), screen.devicePixelRatio()
        return (max(g.x()-cx, 0, cx-g.x()-g.width()*scale)**2 +
                max(g.y()-cy, 0, cy-g.y()-g.height()*scale)**2)
    screen = min(screens, key=distance)
    origin, scale = screen.geometry().topLeft(), screen.devicePixelRatio()
    left = origin.x() + round((rect.left-origin.x())/scale)
    top = origin.y() + round((rect.top-origin.y())/scale)
    return QRect(left, top, round((rect.right-rect.left)/scale), round((rect.bottom-rect.top)/scale)), screen.availableGeometry()


def dock_point(target, area, size):
    right, left = target.right() + 6, target.left() - size.width() - 6
    x = right if right + size.width() <= area.right() + 1 else left
    if x < area.left():
        x = target.right() - size.width() + 1
    return QPoint(max(area.left(), min(x, area.right() - size.width() + 1)),
                  max(area.top(), min(target.top(), area.bottom() - size.height() + 1)))


class DockHandle(QToolButton):
    def __init__(self, page):
        super().__init__()
        self.page = page
        self.target = self.candidate = self.armed = None
        self.dragging = False
        self.setFixedSize(32, 32)
        self.setIcon(icons.icon("link", theme.current().accent, 18))
        self.setAccessibleName(tr("float.attach"))
        self.setToolTip(tr("float.attach"))
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.dwell = QTimer(self, interval=320, singleShot=True)
        self.dwell.timeout.connect(self.arm)
        self.follow = QTimer(self, interval=160)
        self.follow.timeout.connect(self.move_with_target)
        self.hide()

    def arm(self):
        if self.dragging and self.candidate and self.candidate == window_at_cursor():
            self.armed = self.candidate
            self.setDown(True)
            from PySide6.QtWidgets import QToolTip
            QToolTip.showText(QCursor.pos() + QPoint(12, 18), tr("float.release", name=escape(self.armed[2])), self)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        self.detach()
        self.dragging = True
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.grabMouse()
        event.accept()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self.dragging:
            hit = window_at_cursor()
            if hit != self.candidate:
                self.candidate, self.armed = hit, None
                self.setDown(False)
                self.dwell.start()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if not self.dragging:
            return super().mouseReleaseEvent(event)
        self.dragging = False
        self.releaseMouse()
        self.dwell.stop()
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.target = self.armed if self.armed and self.armed == window_at_cursor() else None
        if self.target:
            self.page.h.components.setdefault("floating_context", {})[self.page.chat] = self.target[2]
            self.setToolTip(tr("float.attached", name=escape(self.target[2])))
            self.move_with_target()
            self.follow.start()
        event.accept()

    def move_with_target(self):
        pair = target_rect(self.target) if self.target else None
        if not pair:
            self.detach()
            return
        point = dock_point(*pair, self.window().frameGeometry().size())
        if self.window().pos() != point:
            self.window().move(point)

    def detach(self):
        self.dwell.stop()
        self.follow.stop()
        self.page.h.components.get("floating_context", {}).pop(self.page.chat, None)
        self.target = self.armed = self.candidate = None
        self.setDown(False)
        self.setToolTip(tr("float.attach"))

    def hideEvent(self, event):  # noqa: N802
        if self.dragging:
            self.releaseMouse()
            self.dragging = False
        self.detach()
        super().hideEvent(event)
