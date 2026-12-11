import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QLabel, QListWidget, QPushButton, QVBoxLayout, QWidget

from ..i18n import tr
from .common import run


class CalendarPage(QWidget):
    def __init__(self, harness, bridge):
        super().__init__()
        self.h, self.bridge = harness, bridge
        self.auth = harness.components.get("calendar_connector")
        box = QVBoxLayout(self)
        box.addWidget(QLabel(tr("cal.hint"), wordWrap=True))
        self.note = QLabel(wordWrap=True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.note)
        self.choose = QPushButton(tr("cal.import"))
        self.choose.clicked.connect(self.choose_client)
        box.addWidget(self.choose)
        self.connect_button = QPushButton()
        self.connect_button.clicked.connect(self.connect_calendar)
        box.addWidget(self.connect_button)
        self.read = QPushButton(tr("cal.accounts"))
        self.read.clicked.connect(self.load_calendars)
        box.addWidget(self.read)
        self.list = QListWidget()
        self.list.setAccessibleName(tr("cal.accounts"))
        box.addWidget(self.list)
        self.refresh()

    def refresh(self):
        connected = bool(self.auth and self.auth.signed_in())
        self.choose.setEnabled(bool(self.auth and not connected))
        self.connect_button.setEnabled(bool(self.auth and self.auth.configured()))
        self.connect_button.setText(tr("cal.disconnect" if connected else "cal.connect"))
        self.read.setEnabled(connected)
        if connected:
            self.note.setText(tr("cal.connected", name=self.auth.credentials().get("email") or "Google"))
        else:
            self.list.clear()
            self.note.clear()

    def choose_client(self):
        name, _ = QFileDialog.getOpenFileName(self, tr("cal.import"), "", "JSON (*.json)")
        if not name:
            return
        try:
            data = json.loads(Path(name).read_text(encoding="utf-8-sig"))["installed"]
            if not isinstance(data["client_id"], str) or not data["client_id"].strip():
                raise ValueError
            self.h.secrets.set("calendar-oauth-client", json.dumps({"client_id": data["client_id"],
                                                                    "client_secret": data.get("client_secret", "")}))
        except (OSError, TypeError, KeyError, ValueError):
            self.note.setText(tr("cal.invalid"))
            return
        self.refresh()

    def connect_calendar(self):
        self.connect_button.setEnabled(False)
        self.choose.setEnabled(False)
        self.read.setEnabled(False)
        def done(result):
            self.refresh()
            if isinstance(result, Exception):
                self.note.setText(str(result))
        run(self.bridge, self, self.auth.sign_out() if self.auth.signed_in() else self.auth.sign_in(), done)

    def load_calendars(self):
        service = self.h.tool_services["googlecalendar"]

        def done(result):
            self.refresh()
            if isinstance(result, Exception):
                self.note.setText(str(result))
                return
            self.list.clear()
            self.list.addItems([item.get("summary", item["id"]) for item in result.get("items", [])])

        self.read.setEnabled(False)
        run(self.bridge, self, service.t_calendar_list_calendars({}, None), done)
