"""Searchable model selection inside the application window."""
from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QToolButton, QTreeWidgetItem

from . import icons, theme
from .i18n import tr
from .settings_list import SettingsList, describe
from .sheets import Sheet, sheet_host


class ModelPicker(Sheet):
    def __init__(self, parent, title, choose):
        host = sheet_host(parent) or parent.window()
        super().__init__(host, title, width=410)
        self.choose = choose
        self.content.removeWidget(self.heading)
        header = QHBoxLayout()
        close = QToolButton()
        close.setFixedSize(30, 30)
        close.setIconSize(QSize(16, 16))
        close.setIcon(icons.icon("close", theme.current().muted, 16))
        close.setToolTip(tr("btn.close"))
        close.setAccessibleName(tr("btn.close"))
        close.clicked.connect(self.reject)
        header.addWidget(close)
        self.heading.setStyleSheet("font-size:14px; font-weight:600;")
        self.heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.heading, 1)
        header.addSpacing(30)
        self.content.insertLayout(0, header)
        self.search = QLineEdit(placeholderText=tr("search.placeholder"))
        self.search.setAccessibleName(tr("search.placeholder"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", theme.current().muted, 16), QLineEdit.ActionPosition.LeadingPosition)
        self.body.addWidget(self.search)
        self.list = SettingsList(title, check_only=True)
        self.list.setFixedHeight(max(80, min(330, host.height() - 230)))
        self.body.addWidget(self.list)
        self.note = QLabel()
        self.note.setObjectName("SheetHint")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.note.hide()
        self.body.addWidget(self.note)
        self.search.textChanged.connect(self.filter)
        self.list.actionRequested.connect(self.select)
        self.initial_focus = self.search
        self.return_action = lambda: self.select(self.list.currentItem())

    def fill(self, rows, selected, note=""):
        self.list.clear()
        for value, title, description in rows:
            item = QTreeWidgetItem(self.list, [title])
            item.setData(0, Qt.ItemDataRole.UserRole, value)
            item.setToolTip(0, description or title)
            if value == selected:
                describe(item, trailing="check")
                self.list.setCurrentItem(item)
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.filter()

    def filter(self, *_):
        query = self.search.text().strip().casefold()
        first = None
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            match = query in (item.text(0) + " " + item.toolTip(0)).casefold()
            item.setHidden(not match)
            if match and first is None:
                first = item
        self.list.set_empty_text(tr("model.no_match") if first is None and not self.note.text() else "")
        current = self.list.currentItem()
        if current is None or current.isHidden():
            self.list.setCurrentItem(first)

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.search and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Down:
            self.list.setFocus()
            return True
        return super().eventFilter(watched, event)

    def select(self, item):
        if self.result_code is not None or item is None or item.isHidden():
            return
        value = item.data(0, Qt.ItemDataRole.UserRole)
        self.accept()
        self.choose(value)
