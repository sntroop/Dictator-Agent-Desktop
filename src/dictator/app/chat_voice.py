"""Local, click-to-dictate input, scoped to the composer that opened the microphone."""
from __future__ import annotations

import asyncio
import time

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from shiboken6 import isValid

from .i18n import tr


class ChatVoice(QObject):
    def __init__(self, bar, service, bridge):
        super().__init__(bar)
        self.bar = bar
        self.service = service
        self.bridge = bridge
        self.capture = None
        self.started = 0.0
        self.escape = QShortcut(QKeySequence("Esc"), bar, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape.setEnabled(False)
        self.escape.activated.connect(self.cancel)
        self.clock = QTimer(self, interval=300)
        self.clock.timeout.connect(self._tick)
        bar.mic.clicked.connect(self.toggle)
        bar.voice_cancel.clicked.connect(self.cancel)

    def toggle(self):
        if self.bar.voice_state == "recording":
            self._finish(self.capture)
            return
        if self.capture is not None:
            return
        if self.service is None:
            self.bar.voice_status("", tr("voice.unavailable"))
            return
        capture = self.service.chat_capture(
            lambda: self.bridge.ui(lambda: self._finish(capture)),
            lambda _reason: self.bridge.ui(lambda: self._lost(capture)))
        self.capture = capture
        self.escape.setEnabled(True)
        self.bar.voice_status("opening", tr("voice.opening"))
        self.bridge.run_async(asyncio.to_thread(capture.start), lambda result: self._opened(capture, result))

    def _current(self, capture):
        return isValid(self) and capture is not None and self.capture is capture

    def _opened(self, capture, result):
        if not self._current(capture):
            return
        if isinstance(result, BaseException):
            self._lost(capture)
            return
        self.started = time.monotonic()
        self.bar.voice_status("recording")
        self._tick()
        self.clock.start()

    def _tick(self):
        if self.bar.voice_state == "recording":
            elapsed = int(time.monotonic() - self.started)
            note = tr("voice.recording", time=f"{elapsed // 60}:{elapsed % 60:02}")
        else:
            loading = self.service.worker.status.state in ("starting", "loading")
            note = tr("voice.loading" if loading else "voice.decoding")
        self.bar.voice_note.setText(note)
        self.bar.voice_note.show()

    def _finish(self, capture):
        if not self._current(capture) or self.bar.voice_state != "recording":
            return
        self.bar.voice_status("decoding", tr("voice.decoding"))
        self.bridge.run_async(capture.finish(), lambda result: self._decoded(capture, result))

    def _decoded(self, capture, result):
        if not self._current(capture):
            return
        self.capture = None
        self.escape.setEnabled(False)
        self.clock.stop()
        if isinstance(result, BaseException) or not result:
            self.bar.voice_status("", tr("voice.model_error" if isinstance(result, BaseException) else "voice.silent"))
            return
        edit = self.bar.input
        cursor = edit.textCursor()
        doc = edit.document()
        left = doc.characterAt(max(0, cursor.selectionStart() - 1)) if cursor.selectionStart() else ""
        right = doc.characterAt(cursor.selectionEnd()) if cursor.selectionEnd() < doc.characterCount() - 1 else ""
        cursor.insertText((" " if left and not left.isspace() else "") + result +
                          (" " if right and not right.isspace() else ""))
        edit.setTextCursor(cursor)
        self.bar.voice_status("")
        if edit.isVisible():
            edit.setFocus()

    def _lost(self, capture):
        if self._current(capture):
            self.cancel()
            self.bar.voice_status("", tr("voice.mic_error"))

    def cancel(self):
        capture, self.capture = self.capture, None
        if capture is not None:
            self.escape.setEnabled(False)
            capture.cancelled.set()
            self.bridge.run_async(asyncio.to_thread(capture.close))
            self.clock.stop()
            self.bar.voice_status("")
