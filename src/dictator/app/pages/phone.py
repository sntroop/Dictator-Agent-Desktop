from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QPushButton, QWidget

from ..i18n import tr


class PhonePage(QWidget):
    def __init__(self, h, bridge):
        super().__init__()
        self.h = h
        self.service = h.tool_services.get("phone")
        layout = QFormLayout(self)
        self.provider = QComboBox()
        self.provider.addItem("Bland AI", "bland")
        self.provider.addItem("Speko", "speko")
        layout.addRow(tr("phone.provider"), self.provider)
        self.key = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        layout.addRow(tr("phone.key"), self.key)
        self.note = QLabel(wordWrap=True)
        layout.addRow(self.note)
        save = QPushButton(tr("btn.save"))
        layout.addRow(save)
        if not self.service:
            self.setEnabled(False)
            return
        self.provider.setCurrentIndex(max(0, self.provider.findData(self.service.settings.value.get("provider", "bland"))))
        self.provider.currentIndexChanged.connect(self.refresh)
        save.clicked.connect(self.save)
        self.refresh()

    def refresh(self):
        self.key.clear()
        exists = bool(self.service._key(self.provider.currentData()))
        self.note.setText(tr("phone.saved" if exists else "phone.empty"))

    def save(self):
        provider = self.provider.currentData()
        if key := self.key.text().strip():
            self.h.secrets.set(f"{provider}-api-key", key)
        self.service.settings.update(lambda d: {**d, "provider": provider})
        self.refresh()
