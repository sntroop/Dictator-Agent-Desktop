from PySide6.QtWidgets import QComboBox, QLabel, QPushButton

from ..contracts import ToolContext
from ..telegram import agent_access
from .i18n import tr
from .pages.common import run
from .sheets import Sheet


class AgentAccessSheet(Sheet):
    def __init__(self, main, agent):
        super().__init__(main, tr("access.agent", name=agent.name), width=520)
        self.main, self.agent = main, agent
        policy = agent_access.load(main.h, agent)
        self.level, self.account, self.folder = QComboBox(), QComboBox(), QComboBox()
        for mode in ("normal", "read", "off"):
            self.level.addItem(tr("access." + mode), mode)
        self.level.setCurrentIndex(max(0, self.level.findData(policy.get("mode", "normal"))))
        group = main.h.components.get("telegram_accounts")
        for member in group.members if group else ():
            if member.known_id:
                self.account.addItem(member.display or member.known_id, member.known_id)
        saved_account = policy.get("account")
        if saved_account and self.account.findData(saved_account) < 0:
            self.account.addItem(saved_account, saved_account)
        if saved_account:
            self.account.setCurrentIndex(self.account.findData(saved_account))
        self.folder.addItem(tr("access.all"))
        if "folder" in policy:
            self.folder.addItem(f"#{policy['folder']}", policy["folder"])
            self.folder.setCurrentIndex(1)
        for field, text in ((self.level, "access.level"), (self.account, "tg.tab.account"), (self.folder, "access.folder")):
            label = QLabel(tr(text))
            label.setBuddy(field)
            self.body.addWidget(label)
            self.body.addWidget(field)
        self.status = QLabel(wordWrap=True)
        self.body.addWidget(self.status)
        self.load_button = QPushButton(tr("access.load"))
        self.load_button.setEnabled(self.account.count() > 0)
        self.body.addWidget(self.load_button)
        self.load_button.clicked.connect(self.load_folders)
        self.account.currentIndexChanged.connect(self.clear)
        self.button(tr("btn.cancel"), self.reject)
        self.button(tr("btn.save"), self.save, primary=True)

    def clear(self):
        self.folder.clear()
        self.folder.addItem(tr("access.all"))

    def load_folders(self):
        account = self.account.currentData()
        svc = self.main.h.tool_services.get("telegram")
        if not svc or not account:
            return
        self.load_button.setEnabled(False)
        def done(result):
            self.load_button.setEnabled(True)
            if self.account.currentData() != account:
                return
            if isinstance(result, Exception) or not result.ok:
                self.status.setText(str(result) if isinstance(result, Exception) else result.error)
                return
            selected = self.folder.currentData()
            self.clear()
            for v in result.result:
                self.folder.addItem(str(v["title"]), v["id"])
            if selected is not None and self.folder.findData(selected) < 0:
                self.folder.addItem(f"#{selected}", selected)
            self.folder.setCurrentIndex(max(0, self.folder.findData(selected)))
        run(self.main.bridge, self, svc.call("list_folders", {"account_id": account}, ToolContext()), done)

    def save(self):
        agent_access.save(self.main.h, self.agent, self.level.currentData(), self.account.currentData(), self.folder.currentData())
        self.accept()
