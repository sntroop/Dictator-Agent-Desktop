import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidget, QListWidgetItem

from .i18n import tr
from .motion import Switch
from .sheets import Sheet, label


class NavigationSheet(Sheet):
    def __init__(self, main):
        super().__init__(main, tr("visits.title"), width=500)
        self.main, self.store = main, main.h.navigation
        self.enabled = Switch(tr("visits.enabled"))
        self.enabled.setChecked(self.store.enabled)
        self.body.addWidget(self.enabled)
        self.body.addWidget(label(tr("visits.hint"), "SheetHint"))
        self.entries = QListWidget()
        self.entries.setMinimumHeight(180)
        self.entries.itemActivated.connect(self.open_entry)
        self.body.addWidget(self.entries)
        self.button(tr("btn.close"), self.reject)
        self.enabled.toggled.connect(self.toggle)
        self.refresh()

    def toggle(self, on):
        self.store.enable(on)
        self.refresh()

    def refresh(self):
        self.entries.clear()
        titles = {}
        for v in reversed(self.store.recent()):
            key = v["key"]
            if v["kind"] == "chat":
                if key not in titles:
                    titles[key] = self.main.display_chat_name(key, self.main._messages(key))
                name = titles[key]
            else:
                name = tr("page." + key)
            when = time.strftime("%d.%m %H:%M", time.localtime(v["at"]))
            row = QListWidgetItem(f"{when}   {name}", self.entries)
            row.setData(Qt.ItemDataRole.UserRole, ("chat:" if v["kind"] == "chat" else "") + key)

    def open_entry(self, item):
        key = item.data(Qt.ItemDataRole.UserRole)
        self.accept()
        self.main.show_page(key)
