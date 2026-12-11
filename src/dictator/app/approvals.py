"""Show pending permission requests inside the main window. The paired bot can resolve the same request."""
from __future__ import annotations

import asyncio

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFrame, QGridLayout, QMainWindow, QPushButton, QScrollArea, QVBoxLayout

from ..contracts import ConfirmRequest, ConfirmResult
from .bridge import Bridge
from .i18n import tr
from .motion import Switch
from .sheets import Sheet, label


class ApprovalSheet(Sheet):
    def __init__(self, host, request: ConfirmRequest):
        title = request.action_label or request.title
        if request.kind == "start_bot" and request.action_label:
            title = tr("sheet.start_bot")
        super().__init__(host, title, width=488)
        self.remember = False
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        panel = QFrame()
        panel.setObjectName("SheetFacts")
        rows = QVBoxLayout(panel)
        rows.setContentsMargins(14, 12, 14, 12)
        rows.setSpacing(6)

        def line(text, style=""):
            item = label(text, style)
            item.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            rows.addWidget(item)

        if request.action_label:
            self.body.addWidget(label(tr("approve.title"), "SheetHint"))
            source_key = "sheet.source." + request.source
            source = tr(source_key)
            facts = [("sheet.source", request.source if source == source_key else source), *request.facts]
            grid = QGridLayout()
            grid.setHorizontalSpacing(16)
            grid.setVerticalSpacing(10)
            grid.setColumnStretch(1, 1)
            for row, (key, value) in enumerate(facts):
                key_label = label(tr(key), "SheetHint")
                key_label.setWordWrap(False)
                value_label = label(value)
                value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                grid.addWidget(key_label, row, 0, Qt.AlignmentFlag.AlignTop)
                grid.addWidget(value_label, row, 1)
            rows.addLayout(grid)
            for notice in request.notices:
                line(notice, "SheetWarning")
            if request.details:
                rows.addSpacing(4)
                line(tr("sheet.details"), "SheetHint")
                for detail in request.details:
                    line(detail)
        elif request.text:
            line(request.text)
        if rows.count():
            scroll.setWidget(panel)
            self.body.addWidget(scroll)
            self.scroll, self.rows = scroll, rows
        else:
            panel.deleteLater()
            scroll.deleteLater()
            self.scroll = None
        self.always = Switch(tr("sheet.remember"))
        self.always.setVisible(request.allow_always)
        self.body.addWidget(self.always)
        self.deny = self.button(tr("btn.deny"), lambda: self.choose(False))
        self.allow = self.button(tr("btn.allow"), lambda: self.choose(True), primary=True)
        self.initial_focus = self.deny
        self.return_action = self.reject

    def _place(self):
        if self.scroll is not None:
            width = min(self.target_width, self.host.width() - 32) - 68
            needed = self.rows.heightForWidth(max(1, width))
            self.scroll.setFixedHeight(min(max(50, needed + 2), max(60, self.host.height() - 254), 390))
        super()._place()

    def choose(self, allow):
        self.remember = self.always.isVisible() and self.always.isChecked()
        self.done(int(allow))


class UiDesk:
    name = "ui"

    def __init__(self, bridge: Bridge, window: QMainWindow):
        self.bridge = bridge
        self.window = window
        self._open: dict[str, ApprovalSheet] = {}

    async def ask(self, request: ConfirmRequest) -> ConfirmResult | None:
        def show(reply) -> None:
            dlg = ApprovalSheet(self.window.centralWidget(), request)
            go = None
            if request.peer_context and hasattr(self.window, "open_peer_assistant"):
                account, peer, title = request.peer_context
                go = lambda: self.window.open_peer_assistant(account, {"id": peer, "title": title})
                caption = tr("sheet.go_chat", title=title[:64])
            elif request.chat and request.chat in getattr(self.window, "holders", {}):
                go = lambda: self.window.open_library_chat(request.chat)
                caption = tr("sheet.go_chat", title=self.window.display_chat_name(
                    request.chat, self.window._messages(request.chat))[:64])
            if go is not None:
                origin = QPushButton(caption)
                origin.clicked.connect(go)
                dlg.body.insertWidget(0, origin)
            self._open[request.id] = dlg

            def finished(code: int) -> None:
                pending = self._open.pop(request.id, None)
                if pending is not None:
                    answer = "approved" if code else "declined"
                    reply(ConfirmResult(answer=answer, always=dlg.remember, answered_by="ui"))
                dlg.deleteLater()

            dlg.finished.connect(finished)
            if self.window.isMinimized():
                self.window.setWindowState(self.window.windowState() & ~Qt.WindowState.WindowMinimized)
            self.window.show()
            dlg.present()
            QApplication.alert(self.window)

        try:
            return await self.bridge.ask_ui(show)
        except asyncio.CancelledError:
            self.bridge.ui(lambda: self._close(request.id))
            raise

    def _close(self, request_id: str) -> None:
        dlg = self._open.pop(request_id, None)
        if dlg is not None:
            dlg.reject()

    async def resolved(self, request: ConfirmRequest, result: ConfirmResult) -> None:
        if result.answered_by != "ui":
            self.bridge.ui(lambda: self._close(request.id))
