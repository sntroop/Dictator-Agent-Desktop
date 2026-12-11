"""Lease the existing desktop workspace to the local Telegram client's native window."""
import time
from collections import deque

from . import theme
from .chatview import recolor, tool_button
from .i18n import tr

from PySide6.QtCore import QEasingCurve, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QWidget


class WorkspaceSurface(QWidget):
    def __init__(self, main):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.main = main
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setWindowTitle("Dictator Workspace")
        self.resize(main.size())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.main is not None and self.main.windowHandle() is not None:
            self.main.windowHandle().setGeometry(0, 0, self.width(), self.height())


class TelegramWorkspace:
    def __init__(self, main):
        self.main = main
        self.surface = None
        self.lease = self.chat = ""
        self.last_touch = 0.0
        self.return_requested = False
        self.inline = self.compact = False
        self.controls = []
        self.return_buttons = []
        self.layout_reply = None
        self.layout_timeout = QTimer(main, singleShot=True, interval=2000)
        self.layout_timeout.timeout.connect(self.notify_host)
        self.rail_moving = False
        self.rail_slide = QVariantAnimation(main)
        self.rail_slide.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.rail_slide.valueChanged.connect(self.resize_rail)
        self.rail_slide.finished.connect(self.finish_rail)
        self.quotes = deque(maxlen=256)
        self.views = {}
        self.last_drafts = {}
        self.retired = {}
        self.watch = QTimer(main, interval=1500)
        self.watch.timeout.connect(self.check_connection)
        self.escape = QShortcut(QKeySequence("Ctrl+Shift+Return"), main)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.setEnabled(False)
        self.escape.activated.connect(self.toggle_layout)
        theme.on_change(main, lambda _: self.notify_host())
        main.stack.currentChanged.connect(self.navigation_changed)
        QApplication.instance().aboutToQuit.connect(self.release)

    def request_return(self):
        if self.inline and not self.compact:
            self.set_compact(True)
        else:
            self.return_requested = True
            self.notify_host()

    def toggle_layout(self):
        if self.inline:
            self.set_compact(not self.compact)
        else:
            self.request_return()

    def navigation_changed(self, _index):
        if self.compact and self.main.stack.currentWidget() is not self.main.holders.get(self.chat):
            self.set_compact(False, restore=False)

    def remember_view(self):
        main = self.main
        if main.stack.currentWidget() is main.settings:
            self.views[self.chat] = main.settings.current_key()
        elif 0 <= main.nav.currentRow() < len(main.keys):
            self.views[self.chat] = main.keys[main.nav.currentRow()]

    def restore_view(self):
        previous = self.views.get(self.chat)
        if previous and (previous in self.main.keys or previous in self.main.SETTINGS):
            self.main.show_page(previous)

    def set_compact(self, compact, *, restore=True):
        if compact == self.compact:
            return
        if compact:
            self.remember_view()
        self.compact = compact
        if compact:
            self.main.open_library_chat(self.chat)
        else:
            if restore:
                self.restore_view()
            self.main.refresh_rows()
        self.notify_host()
        for button in self.controls:
            button.setVisible(compact)
        self.animate_rail()

    def animate_rail(self):
        main = self.main
        self.rail_slide.stop()
        if theme.reduced_motion():
            self.finish_rail()
            return
        start = 0 if main.rail.isHidden() else main.rail.width()
        preferred = main.settings_side_width if main.rail.currentWidget() is main.mac_sidebar else main.side_width
        target = 0 if self.compact else max(self.rail_min, min(self.rail_max, preferred))
        if start == target:
            self.finish_rail()
            return
        self.rail_moving = True
        self.resize_rail(start)
        main.rail.show()
        self.rail_slide.setDuration(max(1, round(280 * min(1, abs(target - start) / max(1, preferred)))))
        self.rail_slide.setStartValue(start)
        self.rail_slide.setEndValue(target)
        self.rail_slide.start()

    def resize_rail(self, width):
        if self.rail_moving:
            self.main.rail.setFixedWidth(width)

    def finish_rail(self):
        rail = self.main.rail
        rail.setVisible(not self.compact)
        rail.setMinimumWidth(self.rail_min)
        rail.setMaximumWidth(self.rail_max)
        self.rail_moving = False
        self.main._fit_side()

    def layout_state(self):
        return {"mode": "compact" if self.compact else "full",
                "back": self.return_requested, "motion": not theme.reduced_motion(), "night": theme.current().night}

    def notify_host(self):
        reply, self.layout_reply = self.layout_reply, None
        self.layout_timeout.stop()
        if reply:
            reply(self.layout_state())

    def add_controls(self, page):
        for icon, label, callback in (("back", "chat.telegram_back", self.request_return),
                                      ("expand_chat", "chat.expand_dictator", self.toggle_layout)):
            button = tool_button(icon, tr(label), 18, 32)
            page.top.actions.insertWidget(len(self.controls), button)
            button.clicked.connect(callback)
            theme.on_change(button, lambda palette, b=button: recolor(b, palette.muted))
            self.controls.append(button)
        for sidebar in (self.main.side, self.main.mac_sidebar):
            button = tool_button("collapse_chat", tr("chat.telegram_back"), 18, 32)
            sidebar.header_actions.insertWidget(0, button)
            button.clicked.connect(lambda: self.set_compact(True))
            theme.on_change(button, lambda palette, b=button: recolor(b, palette.muted))
            self.return_buttons.append(button)

    async def handle(self, action, lease, chat, draft, quote_id=None, wait_mode=None):
        def dispatch(reply):
            try:
                result = self.command(action, lease, chat, draft, quote_id)
                if wait_mode and result.get("mode") == wait_mode and not (quote_id or result.get("back")):
                    self.notify_host()
                    self.layout_reply = reply
                    self.layout_timeout.start()
                else:
                    reply(result)
            except Exception as error:
                if self.lease == lease:
                    self.release()
                self.main.h.log("ui", f"Telegram workspace failed ({type(error).__name__})")
                reply({"error": "Dictator could not display the workspace."})
        return await self.main.bridge.ask_ui(dispatch)

    def command(self, action, lease, chat, draft="", quote_id=None):
        now = time.monotonic()
        self.retired = {key: until for key, until in self.retired.items() if until > now}
        if action in {"open", "inline"}:
            if lease in self.retired:
                return {"error": "This workspace was closed."}
            if self.lease and (self.lease, self.chat) != (lease, chat):
                return {"error": "Dictator is open in another Telegram window."}
            if not self.surface:
                self.mount(lease, chat, draft, inline=action == "inline")
            self.last_touch = now
            return {"window": str(int(self.surface.winId())), "liveLayout": self.inline}
        if (lease, chat) != (self.lease, self.chat):
            if action == "close":
                self.retired[lease] = now + 30
                return {}
            return {"error": "This workspace is no longer open."}
        if action == "close":
            return {"draft": self.release()}
        self.last_touch = now
        if action == "compact" and self.inline:
            self.set_compact(True)
        if not self.surface.isVisible():
            self.surface.show()
            self.main.show()
            self.fit()
        if self.inline:
            result = {}
            if quote_id:
                if quote_id not in self.quotes:
                    self.set_compact(True)
                    page = self.main.pages[chat]
                    existing = page.input.toPlainText()
                    page.input.setPlainText((existing.rstrip() + "\n\n" if existing.strip() else "") + draft)
                    page.flush_draft()
                    self.quotes.append(quote_id)
                result["quote_id"] = quote_id
            result.update(self.layout_state())
            return result
        return {"collapse": self.return_requested}

    def mount(self, lease, chat, draft, *, inline=False):
        main = self.main
        if main._floating_geometry is not None:
            main.toggle_floating()
        self.lease, self.chat = lease, chat
        self.rail_hidden = main.rail.isHidden()
        self.rail_min, self.rail_max = main.rail.minimumWidth(), main.rail.maximumWidth()
        self.geometry = main.saveGeometry()
        self.flags = main.windowFlags()
        self.minimum = main.minimumSize()
        self.surface = WorkspaceSurface(main)
        main.hide()
        main.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        main.setMinimumSize(0, 0)
        self.surface.winId()
        main.winId()
        main.windowHandle().setParent(self.surface.windowHandle())
        main.open_library_chat(chat)
        page = main.pages[chat]
        existing = page.input.toPlainText()
        base = self.last_drafts.get(chat)
        if not inline and draft != existing and draft != base:
            if existing == base or not existing:
                page.input.setPlainText(draft)
            elif draft:
                # Preserve two independently edited drafts.
                page.input.setPlainText(existing + "\n\n" + draft)
            page.flush_draft()
        self.inline = self.compact = inline
        if inline:
            self.add_controls(page)
            main.rail.hide()
        else:
            self.restore_view()
        self.fit()
        self.return_requested = False
        self.escape.setEnabled(True)
        self.watch.start()

    def fit(self):
        self.main.windowHandle().setGeometry(0, 0, self.surface.width(), self.surface.height())

    def check_connection(self):
        if self.surface and time.monotonic() - self.last_touch > 15:
            self.release()

    def release(self):
        if not self.surface:
            return ""
        main, surface = self.main, self.surface
        self.watch.stop()
        self.escape.setEnabled(False)
        if not self.compact:
            self.remember_view()
        self.rail_slide.stop()
        self.rail_moving = False
        self.layout_timeout.stop()
        if self.layout_reply:
            reply, self.layout_reply = self.layout_reply, None
            reply({"error": "This workspace was closed."})
        self.inline = self.compact = False
        for button in self.controls + self.return_buttons:
            button.hide()
            button.deleteLater()
        self.controls.clear()
        self.return_buttons.clear()
        page = main.pages.get(self.chat)
        draft = page.input.toPlainText() if page else ""
        if page:
            page.flush_draft()
        self.last_drafts[self.chat] = draft
        self.retired[self.lease] = time.monotonic() + 30
        self.surface = None
        self.lease = self.chat = ""
        surface.main = None
        main.hide()
        main.windowHandle().setParent(None)
        main.setWindowFlags(self.flags)
        main.rail.setMinimumWidth(self.rail_min)
        main.rail.setMaximumWidth(self.rail_max)
        main.rail.setVisible(not self.rail_hidden)
        main.setMinimumSize(self.minimum)
        main.restoreGeometry(self.geometry)
        surface.hide()
        surface.deleteLater()
        return draft
