import asyncio
import threading
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton

from ..dictation.call_notes import CallNotes, record, transcribe_available
from .i18n import tr
from .pages.common import alive
from .sheets import Sheet


class CallNotebook(Sheet):
    def __init__(self, host, page):
        super().__init__(host, tr("calls.title"), width=620)
        self.page, self.chat = page, page.chat
        self.store = CallNotes(page.h.paths.state / "call-notes.sqlite")
        self.service = page.h.components.get("dictation")
        self.stop_signal = threading.Event()
        self.closed = threading.Event()
        self.recording = self.decoding = self.failed = False
        self.calls, self.lang = QComboBox(), QComboBox()
        self.calls.setAccessibleName(tr("calls.title"))
        self.lang.setAccessibleName(tr("calls.language"))
        for code, name in (("", tr("calls.auto")), ("ru", "Русский"), ("en", "English"), ("uz", "O‘zbekcha")):
            self.lang.addItem(name, code)
        self.lang.setEditable(True)
        row = QHBoxLayout()
        row.addWidget(self.calls, 1)
        row.addWidget(self.lang)
        self.body.addLayout(row)
        self.mic, self.system = QCheckBox(tr("calls.mic")), QCheckBox(tr("calls.system"))
        self.mic.setChecked(True)
        row = QHBoxLayout()
        for box in (self.mic, self.system):
            row.addWidget(box)
        self.body.addLayout(row)
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setMinimumHeight(145)
        self.body.addWidget(self.text)
        self.status = QLabel(tr("calls.hint"), wordWrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.body.addWidget(self.status)
        row = QHBoxLayout()
        self.start = QPushButton(tr("calls.start"))
        self.start.clicked.connect(self.toggle)
        self.resume = QPushButton(tr("calls.resume"))
        self.resume.clicked.connect(self.decode)
        row.addWidget(self.start)
        row.addWidget(self.resume)
        self.body.addLayout(row)
        self.button(tr("btn.close"), self.reject)
        self.insert = self.button(tr("calls.draft"), self.to_draft, primary=True)
        for key, when in self.store.list(self.chat):
            self.calls.addItem(time.strftime("%d.%m.%Y %H:%M", time.localtime(when)), key)
        self.calls.currentIndexChanged.connect(self.refresh)
        self.timer = QTimer(self, interval=1200)
        self.timer.timeout.connect(self.tick)
        self.refresh()

    def refresh(self):
        key = self.calls.currentData()
        lines = self.store.transcript(key) if key else []
        self.text.setPlainText("\n".join(f"{int(t)//60:02}:{int(t)%60:02} · {tr('calls.' + who)}\n{body}"
                                         for t, who, body in lines))
        self.insert.setEnabled(bool(lines) and not self.recording and not self.decoding)
        self.resume.setEnabled(bool(key and self.service and self.store.pending(key)) and not self.decoding)
        self.calls.setEnabled(not self.recording and not self.decoding)
        for box in (self.mic, self.system, self.lang):
            box.setEnabled(not self.recording)
        self.start.setEnabled(bool(self.service) and (self.recording or not self.decoding))

    def toggle(self):
        if self.recording:
            self.stop_signal.set()
            self.start.setEnabled(False)
            return
        if not (self.mic.isChecked() or self.system.isChecked()):
            self.status.setText(tr("calls.hint"))
            return
        idx = self.lang.findText(self.lang.currentText())
        lang = self.lang.itemData(idx) if idx >= 0 else self.lang.currentText()
        key = self.store.new(self.chat, (lang or "").strip() or None)
        self.calls.insertItem(0, time.strftime("%d.%m.%Y %H:%M"), key)
        self.calls.setCurrentIndex(0)
        self.recording, self.failed = True, False
        self.stop_signal.clear()
        self.status.setText(tr("voice.opening"))
        self.start.setText(tr("calls.stop"))
        self.refresh()
        self.timer.start()

        def ready():
            self.page.bridge.ui(lambda: alive(self) and not self.closed.is_set() and self.status.setText(tr("calls.live")))

        def finished(result):
            if not alive(self) or self.closed.is_set():
                return
            self.recording = False
            self.timer.stop()
            self.start.setText(tr("calls.start"))
            self.status.setText(str(result) if isinstance(result, BaseException) else tr("calls.stopped"))
            self.refresh()
            self.tick()
        self.page.bridge.run_async(asyncio.to_thread(record, self.store, key, self.mic.isChecked(),
                                                     self.system.isChecked(), self.stop_signal, ready), finished)

    def tick(self):
        if not self.failed and not self.decoding and self.store.pending(self.calls.currentData()):
            self.decode()

    def decode(self):
        if self.decoding or not self.service:
            return
        self.decoding, self.failed = True, False
        self.refresh()
        def progress():
            self.page.bridge.ui(lambda: alive(self) and not self.closed.is_set() and self.refresh())
        def done(result):
            if not alive(self) or self.closed.is_set():
                return
            self.decoding = False
            if isinstance(result, BaseException):
                self.failed = True
                self.status.setText(str(result))
            self.refresh()
        self.page.bridge.run_async(transcribe_available(self.store, self.calls.currentData(), self.service.transcriber,
                                                        self.closed, progress), done)

    def to_draft(self):
        self.page.quote_message(self.text.toPlainText())
        self.accept()

    def done(self, result):
        self.stop_signal.set()
        self.closed.set()
        self.timer.stop()
        super().done(result)

    def hideEvent(self, event):  # noqa: N802
        self.stop_signal.set()
        super().hideEvent(event)
