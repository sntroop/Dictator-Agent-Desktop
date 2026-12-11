"""Lease the existing desktop workspace to the local Telegram client's native window."""
import time

from PySide6.QtCore import Qt, QTimer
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
        self.views = {}
        self.last_drafts = {}
        self.retired = {}
        self.watch = QTimer(main, interval=1500)
        self.watch.timeout.connect(self.check_connection)
        self.escape = QShortcut(QKeySequence("Ctrl+Shift+Return"), main)
        self.escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.setEnabled(False)
        self.escape.activated.connect(self.request_return)
        QApplication.instance().aboutToQuit.connect(self.release)

    def request_return(self):
        self.return_requested = True

    async def handle(self, action, lease, chat, draft):
        def dispatch(reply):
            try:
                reply(self.command(action, lease, chat, draft))
            except Exception as error:
                if self.lease == lease:
                    self.release()
                self.main.h.log("ui", f"Telegram workspace failed ({type(error).__name__})")
                reply({"error": "Dictator could not display the workspace."})
        return await self.main.bridge.ask_ui(dispatch)

    def command(self, action, lease, chat, draft=""):
        now = time.monotonic()
        self.retired = {key: until for key, until in self.retired.items() if until > now}
        if action == "open":
            if lease in self.retired:
                return {"error": "This workspace was closed."}
            if self.lease and (self.lease, self.chat) != (lease, chat):
                return {"error": "Dictator is expanded in another Telegram window."}
            if not self.surface:
                self.mount(lease, chat, draft)
            self.last_touch = now
            return {"window": str(int(self.surface.winId()))}
        if (lease, chat) != (self.lease, self.chat):
            if action == "close":
                self.retired[lease] = now + 30
                return {}
            return {"error": "This workspace is no longer open."}
        if action == "close":
            return {"draft": self.release()}
        self.last_touch = now
        if not self.surface.isVisible():
            self.surface.show()
            self.fit()
        return {"collapse": self.return_requested}

    def mount(self, lease, chat, draft):
        main = self.main
        if main._floating_geometry is not None:
            main.toggle_floating()
        self.lease, self.chat = lease, chat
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
        if draft != existing and draft != base:
            if existing == base or not existing:
                page.input.setPlainText(draft)
            elif draft:
                # Preserve two independently edited drafts.
                page.input.setPlainText(existing + "\n\n" + draft)
            page.flush_draft()
        previous = self.views.get(chat)
        if previous and (previous in main.keys or previous in main.SETTINGS):
            main.show_page(previous)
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
        if main.stack.currentWidget() is main.settings:
            self.views[self.chat] = main.settings.current_key()
        elif 0 <= main.nav.currentRow() < len(main.keys):
            self.views[self.chat] = main.keys[main.nav.currentRow()]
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
        main.setMinimumSize(self.minimum)
        main.restoreGeometry(self.geometry)
        surface.hide()
        surface.deleteLater()
        return draft
