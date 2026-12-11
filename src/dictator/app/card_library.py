import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton

from ..contracts import AssistantMessage
from ..core.chat_cards import apply_card, make_card
from .i18n import tr
from .message_card import MessageCard
from .pages.common import alive
from .sheets import Sheet


class CardLibrarySheet(Sheet):
    choice = Signal(object, int)

    def __init__(self, host, page):
        super().__init__(host, tr("cards.library"), width=640)
        self.page, self.store = page, page.h.card_library
        self.key, self.versions = QComboBox(), QComboBox()
        self.key.setAccessibleName(tr("cards.library"))
        self.versions.setAccessibleName(tr("cards.version"))
        self.key.currentIndexChanged.connect(self.load_key)
        self.versions.currentIndexChanged.connect(self.load_form)
        row = QHBoxLayout()
        row.addWidget(self.key, 1)
        row.addWidget(self.versions)
        self.body.addLayout(row)
        self.name = QLineEdit()
        self.name.setPlaceholderText("card-id")
        self.body.addWidget(self.name)
        self.source = QPlainTextEdit()
        self.source.setAccessibleName(tr("dashboard.code"))
        self.source.setMinimumHeight(110)
        self.body.addWidget(self.source)
        self.note = QLabel(wordWrap=True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.body.addWidget(self.note)
        row = QHBoxLayout()
        for text, fn in (("cards.import", self.import_form), ("cards.export", self.export_form),
                         ("cards.preview", self.preview), ("workspace.remove", self.remove_card)):
            btn = QPushButton(tr(text))
            btn.clicked.connect(fn)
            row.addWidget(btn)
        self.body.addLayout(row)
        self.button(tr("btn.close"), self.reject)
        self.button(tr("btn.save"), self.save)
        self.button(tr("cards.post"), self.post, primary=True)
        self.choice.connect(lambda widget, index: self.preview_choice(widget, index))
        self.reload()

    def reload(self, selected=None):
        self.key.blockSignals(True)
        self.key.clear()
        self.key.addItem(tr("cards.new"), "")
        for v in self.store.list():
            self.key.addItem(v["title"], v["key"])
        self.key.setCurrentIndex(max(0, self.key.findData(selected)))
        self.key.blockSignals(False)
        self.load_key()

    def load_key(self, *_):
        key = self.key.currentData() or ""
        self.name.setText(key)
        self.name.setReadOnly(bool(key))
        self.versions.blockSignals(True)
        self.versions.clear()
        self.base_version = 0
        if key:
            item = self.store.get(key)
            self.base_version = item["version"]
            for version in reversed(item["versions"]):
                self.versions.addItem(f"v{version}", version)
        self.versions.blockSignals(False)
        self.load_form()

    def load_form(self, *_):
        key = self.key.currentData()
        if key:
            form = self.store.get(key, self.versions.currentData())["form"]
        else:
            form = {"title": tr("cards.score"), "fields": [{"key": "score", "label": tr("cards.score"), "value": 0}],
                    "buttons": [{"label": "+1", "changes": [{"op": "add", "key": "score", "value": 1}]}]}
        self.source.setPlainText(json.dumps(form, indent=2, ensure_ascii=False))
        self.note.clear()

    def build_card(self):
        form = json.loads(self.source.toPlainText())
        return make_card({"kind": "interactive", "title": form.get("title") if isinstance(form, dict) else None,
                          "form": form})

    def preview_choice(self, widget, index):
        try:
            widget.apply(apply_card(widget.card, index))
        except ValueError as exc:
            self.note.setText(str(exc))

    def preview(self):
        try:
            card = self.build_card()
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        # Sheets on the main window queue behind the library. Host this preview in the library instead.
        sheet = Sheet(self, card["title"], width=440)
        sheet.body.addWidget(MessageCard(card, self.choice))
        sheet.button(tr("btn.close"), sheet.reject, primary=True)
        sheet.finished.connect(sheet.deleteLater)
        sheet.present()

    def save(self):
        try:
            key = self.name.text().strip()
            self.store.save(key, self.base_version, self.build_card()["form"])
            self.reload(key)
            self.note.setText(tr("cards.saved"))
        except (ValueError, OSError) as exc:
            self.note.setText(str(exc))

    def remove_card(self):
        key = self.key.currentData()
        if not key:
            return
        confirm = Sheet(self, tr("workspace.remove"))
        confirm.body.addWidget(QLabel(tr("cards.remove_confirm", name=self.key.currentText()), wordWrap=True,
                                      textFormat=Qt.TextFormat.PlainText))
        confirm.initial_focus = confirm.button(tr("btn.cancel"), confirm.reject)
        confirm.button(tr("workspace.remove"), confirm.accept, danger=True)
        if confirm.exec():
            try:
                self.store.remove(key, self.base_version)
                self.reload()
            except (ValueError, OSError) as exc:
                self.note.setText(str(exc))
        confirm.deleteLater()

    def post(self):
        try:
            card = self.build_card()
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        def done(result):
            if alive(self):
                if result is True:
                    self.accept()
                else:
                    self.note.setText(tr("cards.failed"))
        self.page.bridge.run_async(self.page.h.deliver(AssistantMessage(self.page.chat, card["title"], card=card)), done)

    def import_form(self):
        name, _ = QFileDialog.getOpenFileName(self, tr("cards.import"), "", "JSON (*.json)")
        if name:
            try:
                path = Path(name)
                if path.stat().st_size > 128 * 1024:
                    raise ValueError("The definition exceeds 128 KB.")
                source = path.read_text(encoding="utf-8-sig")
                self.source.setPlainText(source)
                self.build_card()
            except (ValueError, OSError) as exc:
                self.note.setText(str(exc))

    def export_form(self):
        try:
            form = self.build_card()["form"]
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        name, _ = QFileDialog.getSaveFileName(self, tr("cards.export"), "card.json", "JSON (*.json)")
        if name:
            from ..core.jsonstore import atomic_write_json
            try:
                atomic_write_json(Path(name), form)
            except OSError as exc:
                self.note.setText(str(exc))
