"""Pinned prompts, their library and variable fields in the chat composer."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QFrame, QHBoxLayout, QLineEdit, QPlainTextEdit, QPushButton

from .i18n import tr
from .sheets import Sheet, label, sheet_host, text_sheet


class ShortcutBar(QFrame):
    def __init__(self, page, menu):
        super().__init__(page)
        self.page = page
        self.library = page.h.shortcuts
        self.menu = menu.addMenu(tr("short.library"))
        self.menu.aboutToShow.connect(self.fill)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(12, 1, 12, 1)
        self.row.setSpacing(4)
        self.signature = None
        self.refresh()

    def refresh(self):
        items = [] if self.library.hidden else [i for i in self.library.visible(self.page.chat) if i["pinned"]]
        if items == self.signature:
            return
        self.signature = items
        while self.row.count():
            widget = self.row.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        self.setVisible(bool(items))
        for item in items[:4]:
            button = QPushButton(item["title"].replace("&", "&&"))
            button.setMaximumWidth(150)
            button.setToolTip(item["prompt"])
            button.clicked.connect(lambda _, data=item: self.insert(data))
            self.row.addWidget(button)
        if len(items) > 4:
            more = QPushButton("…")
            more.setAccessibleName(tr("short.library"))
            more.setMenu(self.menu)
            self.row.addWidget(more)
        self.row.addStretch()

    def fill(self):
        self.menu.clear()
        for item in self.library.visible(self.page.chat):
            sub = self.menu.addMenu(item["title"].replace("&", "&&"))
            sub.addAction(tr("short.use"), lambda checked=False, data=item: self.insert(data))
            sub.addAction(tr("short.edit"), lambda checked=False, data=item: self.edit(data))
            sub.addAction(tr("workspace.remove"), lambda checked=False, data=item: self.remove(data))
        ideas = self.library.suggestions(self.page.chat, self.page.messages)
        if ideas:
            suggestions = self.menu.addMenu(tr("short.suggested"))
            for prompt in ideas:
                action = suggestions.addAction(" ".join(prompt.split())[:72].replace("&", "&&"))
                action.setToolTip(prompt)
                action.triggered.connect(lambda _, text=prompt: self.edit(seed=text))
        self.menu.addSeparator()
        self.menu.addAction(tr("short.new"), self.edit)
        toggle = self.menu.addAction(tr("short.show"))
        toggle.setCheckable(True)
        toggle.setChecked(not self.library.hidden)
        toggle.toggled.connect(self.set_shown)

    def set_shown(self, shown):
        self.library.hide(not shown)
        self.refresh()

    def edit(self, item=None, seed=""):
        item = item or {}
        sheet = Sheet(sheet_host(self.page), tr("short.edit" if item else "short.new"))
        title = QLineEdit(item.get("title", ""), maxLength=80)
        prompt = QPlainTextEdit()
        prompt.setPlainText(item.get("prompt", seed))
        prompt.setFixedHeight(110)
        for field, key in ((title, "workspace.name"), (prompt, "short.prompt")):
            field.setAccessibleName(tr(key))
            sheet.body.addWidget(label(tr(key)))
            sheet.body.addWidget(field)
        sheet.body.addWidget(label(tr("short.message_hint")))
        local = QCheckBox(tr("short.chat_only"))
        local.setChecked(bool(item.get("scope")) if item else bool(seed))
        pin = QCheckBox(tr("short.pinned"))
        pin.setChecked(item.get("pinned", True))
        sheet.body.addWidget(local)
        sheet.body.addWidget(pin)
        sheet.initial_focus = title
        sheet.button(tr("btn.cancel"), sheet.reject)
        ok = sheet.button(tr("btn.save"), sheet.accept, primary=True)

        def validate():
            ok.setEnabled(bool(title.text().strip() and 0 < len(prompt.toPlainText().strip()) <= 16_000))
        title.textChanged.connect(validate)
        prompt.textChanged.connect(validate)
        validate()
        try:
            if sheet.exec():
                self.library.save(title.text(), prompt.toPlainText(), self.page.chat if local.isChecked() else "",
                                  pin.isChecked(), item.get("id"))
                self.refresh()
        finally:
            sheet.deleteLater()

    def remove(self, item):
        from .window import confirm_box

        if confirm_box(self.page, tr("short.remove_q", name=item["title"]), tr("workspace.remove"), danger=True):
            self.library.remove(item["id"])
            self.refresh()

    def add_message_actions(self, menu, passage):
        items = [item for item in self.library.visible(self.page.chat) if "message" in self.library.fields(item["prompt"])]
        if items:
            sub = menu.addMenu(tr("short.message_actions"))
            for item in items:
                action = sub.addAction(item["title"].replace("&", "&&"))
                action.triggered.connect(lambda _, data=item: self.insert(data, {"message": passage}))

    def insert(self, item, supplied=None):
        values = dict(supplied or {})
        for name in self.library.fields(item["prompt"]):
            if name in values:
                continue
            value = text_sheet(sheet_host(self.page), item["title"], name, "", False, tr("short.use"), tr("btn.cancel"))
            if value is None:
                return
            values[name] = value
        body = self.library.expand(item["prompt"], values)
        editor = self.page.input
        editor.insertPlainText(body)
        editor.setFocus(Qt.FocusReason.OtherFocusReason)
