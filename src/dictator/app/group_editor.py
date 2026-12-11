"""Choose the members and response rounds of an assistant group."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QListWidget, QListWidgetItem, QPushButton

from ..automation.groups import MAXIMUM_MEMBERS
from .i18n import tr
from .sheets import Sheet, label, sheet_host


class GroupEditor(Sheet):
    ADD_AGENT = 2

    def __init__(self, parent, agents, values, *, editing=False):
        super().__init__(sheet_host(parent), tr("workspace.profile" if editing else "workspace.new_group"))
        self.name = QLineEdit(values.get("name", ""), maxLength=60)
        self.name.setAccessibleName(tr("workspace.name"))
        self.initial_focus = self.name
        self.body.addWidget(label(tr("workspace.name")))
        self.body.addWidget(self.name)
        self.members = QListWidget()
        self.members.setAccessibleName(tr("workspace.members"))
        self.members.setMaximumHeight(135)
        self.body.addWidget(label(tr("workspace.members")))
        self.body.addWidget(self.members)
        saved = values.get("members", [])
        for agent in agents:
            item = QListWidgetItem(agent.name, self.members)
            item.setData(Qt.ItemDataRole.UserRole, agent.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if agent.id in saved else Qt.CheckState.Unchecked)
        create = QPushButton(tr("workspace.new_agent"))
        create.clicked.connect(lambda: self.done(self.ADD_AGENT))
        self.body.addWidget(create)
        self.lead = QComboBox()
        self.lead.setAccessibleName(tr("workspace.lead"))
        self.body.addWidget(label(tr("workspace.lead")))
        self.body.addWidget(self.lead)
        self.discuss = QCheckBox(tr("workspace.discuss"))
        self.summary = QCheckBox(tr("workspace.summary"))
        for key in ("discuss", "summary"):
            widget = getattr(self, key)
            widget.setChecked(bool(values.get(key)))
            self.body.addWidget(widget)
        self.button(tr("btn.cancel"), self.reject)
        self.save = self.button(tr("btn.save" if editing else "workspace.create"), self.accept, primary=True)
        self.members.itemChanged.connect(self.refresh)
        self.name.textChanged.connect(self.refresh)
        self.refresh()
        if saved and self.lead.findData(saved[0]) >= 0:
            self.lead.setCurrentIndex(self.lead.findData(saved[0]))

    def selected(self):
        return [item for i in range(self.members.count()) if
                (item := self.members.item(i)).checkState() == Qt.CheckState.Checked]

    def refresh(self, *_):
        lead = self.lead.currentData()
        self.lead.clear()
        for item in self.selected():
            self.lead.addItem(item.text(), item.data(Qt.ItemDataRole.UserRole))
        if (index := self.lead.findData(lead)) >= 0:
            self.lead.setCurrentIndex(index)
        self.save.setEnabled(bool(self.name.text().strip() and 0 < self.lead.count() <= MAXIMUM_MEMBERS))

    def values(self):
        lead = self.lead.currentData()
        members = [item.data(Qt.ItemDataRole.UserRole) for item in self.selected()]
        if lead in members:
            members.remove(lead)
            members.insert(0, lead)
        return dict(name=self.name.text(), members=members, discuss=self.discuss.isChecked(),
                    summary=self.summary.isChecked())
