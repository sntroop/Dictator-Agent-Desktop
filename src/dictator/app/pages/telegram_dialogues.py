from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...api.uploads import decode_attachment
from ...contracts import ToolContext
from ..i18n import tr
from .common import run

ROLE = Qt.ItemDataRole.UserRole


class TelegramDialogues(QWidget):
    def __init__(self, h, bridge):
        super().__init__()
        self.h, self.bridge = h, bridge
        self.generation = 0
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.accounts = QComboBox()
        self.accounts.setAccessibleName(tr("tg.tab.account"))
        self.accounts.currentIndexChanged.connect(self.clear)
        row.addWidget(self.accounts, 1)
        load = QPushButton(tr("tg.load_dialogues"))
        load.clicked.connect(self.load)
        row.addWidget(load)
        lay.addLayout(row)
        self.note = QLabel(tr("tg.select_dialogue"))
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.peers, self.messages = QListWidget(), QListWidget()
        self.peers.setAccessibleName(tr("tg.dialogues"))
        self.messages.setAccessibleName(tr("sheet.chat"))
        lay.addWidget(self.peers)
        lay.addWidget(self.messages)
        self.peers.currentItemChanged.connect(self.read)
        buttons = QHBoxLayout()
        self.open = QPushButton(tr("tg.open_assistant"))
        self.open.clicked.connect(lambda: self.open_chat(False))
        self.forward = QPushButton(tr("tg.forward_assistant"))
        self.forward.clicked.connect(lambda: self.open_chat(True))
        self.messages.currentItemChanged.connect(self.message_selected)
        buttons.addWidget(self.open)
        buttons.addWidget(self.forward)
        lay.addLayout(buttons)
        self.clear()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        current = self.accounts.currentData()
        group = self.h.components.get("telegram_accounts")
        members = [(m.known_id, m.display or m.known_id) for m in group.members if m.known_id] if group else []
        known = [(self.accounts.itemData(i), self.accounts.itemText(i)) for i in range(self.accounts.count())]
        if known != members:
            self.accounts.clear()
            for uid, name in members:
                self.accounts.addItem(name, uid)
            index = self.accounts.findData(current)
            if index >= 0:
                self.accounts.setCurrentIndex(index)

    def clear(self, *_):
        self.generation += 1
        self.peers.clear()
        self.messages.clear()
        self.open.setEnabled(False)
        self.forward.setEnabled(False)
        self.note.setText(tr("tg.select_dialogue"))

    def request(self, tool, args, callback):
        service = self.h.tool_services.get("telegram")
        account = self.accounts.currentData()
        if not service or not account:
            return
        generation = self.generation
        def done(result):
            if generation != self.generation:
                return
            if isinstance(result, Exception) or not result.ok:
                self.note.setText(str(result) if isinstance(result, Exception) else result.error or "")
                return
            self.note.clear()
            callback(result.result)
        run(self.bridge, self, service.call(tool, {**args, "account_id": str(account)}, ToolContext()), done)

    def load(self):
        self.clear()
        ui = self.window()
        for chat in self.h.chat_profiles.listed(self.accounts.currentData()):
            title = ui.display_chat_name(chat, ui._messages(chat))
            item = QListWidgetItem("◈  " + title, self.peers)
            item.setData(ROLE, {"local_chat": chat})
        def show(peers):
            for peer in peers:
                item = QListWidgetItem(str(peer.get("title") or peer["id"]), self.peers)
                item.setData(ROLE, peer)
        self.request("list_chats", {"limit": 100}, show)

    def read(self, item, _previous):
        self.generation += 1
        self.messages.clear()
        self.open.setEnabled(item is not None)
        self.forward.setEnabled(False)
        if item is None:
            return
        if "local_chat" in item.data(ROLE):
            self.note.setText(tr("tg.local_assistant"))
            return
        peer = item.data(ROLE)
        def show(result):
            memory = self.h.components.get("memory")
            if self.isVisible() and self.window().isActiveWindow() and memory and peer.get("title"):
                kind = {"user": "private", "supergroup": "group"}.get(peer.get("type"), peer.get("type"))
                from ...memory.usage import PEER_TYPES
                memory.usage.record("chat", peer["title"], kind if kind in PEER_TYPES else "unknown")
            for msg in sorted(result["messages"], key=lambda m: m["id"]):
                body = str(msg.get("text") or msg.get("media") or "")
                line = QListWidgetItem(f"{msg.get('from', '')} · {' '.join(body.split())[:140]}", self.messages)
                line.setToolTip(body)
                line.setData(ROLE, msg)
        self.request("read_messages", {"chat": str(item.data(ROLE)["id"]), "limit": 30}, show)

    def message_selected(self, item, _previous):
        self.generation += 1
        self.forward.setEnabled(item is not None)

    def open_chat(self, forward):
        peer = self.peers.currentItem()
        msg = self.messages.currentItem()
        if peer is None or (forward and msg is None):
            return
        account, target = self.accounts.currentData(), peer.data(ROLE)
        if "local_chat" in target:
            self.window().open_library_chat(target["local_chat"])
            return
        message = msg.data(ROLE) if forward else None
        if not message or message.get("media") not in ("photo", "video", "file", "document", "audio", "voice",
                                                       "round_video", "sticker", "animation", "gif"):
            self.window().open_peer_assistant(account, target, message)
            return
        self.generation += 1

        def received(payload):
            try:
                attachment = decode_attachment(payload)
            except ValueError as exc:
                self.note.setText(str(exc))
                return
            self.window().open_peer_assistant(account, target, message, attachment)

        self.request("download_media", {"chat": str(target["id"]), "message_id": message["id"]}, received)
