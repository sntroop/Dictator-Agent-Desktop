"""Interactive assistant message objects. All controls are native Qt widgets."""
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .i18n import tr


class MessageCard(QFrame):
    def __init__(self, card, changed, *, loop_status=None):
        super().__init__()
        self.card = card
        self.setObjectName("Card")
        self.setMaximumWidth(680)
        self.controls = []
        box = QVBoxLayout(self)
        kind = card["kind"]
        self.loop_timer = None
        if kind == "loop":
            self.loop_status = loop_status
            self.note = QLabel(wordWrap=True)
            self.note.setTextFormat(Qt.TextFormat.PlainText)
            box.addWidget(self.note)
            self.stop = QPushButton(tr("calls.loop_stop"))
            self.stop.clicked.connect(lambda: changed.emit(self, 0))
            box.addWidget(self.stop)
            self.loop_timer = QTimer(self, interval=3000)
            self.loop_timer.timeout.connect(self.refresh_loop)
            self.refresh_loop()
        elif kind == "table":
            rows = card["rows"]
            header = int(card.get("header", True))
            table = QTableWidget(len(rows) - header, len(rows[0]))
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            if header:
                table.setHorizontalHeaderLabels(rows[0])
            else:
                table.horizontalHeader().hide()
            table.verticalHeader().hide()
            for i, row in enumerate(rows[header:]):
                for j, cell in enumerate(row):
                    table.setItem(i, j, QTableWidgetItem(cell))
            table.setMaximumHeight(min(300, 34 + 31 * len(rows)))
            table.resizeColumnsToContents()
            box.addWidget(table)
        elif kind == "board":
            self.score = QLabel()
            box.addWidget(self.score)
            grid = QGridLayout()
            grid.setSpacing(3)
            self.squares = []
            for index in range(len(card["cells"])):
                button = QPushButton()
                button.setFixedSize(35, 35)
                row, col = divmod(index, card["size"])
                button.setAccessibleName(tr("card.square", r=row + 1, c=col + 1))
                button.clicked.connect(lambda _, n=index: changed.emit(self, n))
                self.squares.append(button)
                grid.addWidget(button, row, col)
            box.addLayout(grid)
            self.restart = QPushButton(tr("card.replay"))
            self.restart.clicked.connect(lambda: changed.emit(self, -1))
            box.addWidget(self.restart)
        elif kind == "interactive":
            self.values = {}
            for field in card["form"]["fields"]:
                row = QHBoxLayout()
                label = QLabel(field["label"])
                label.setTextFormat(Qt.TextFormat.PlainText)
                row.addWidget(label, 1)
                self.values[field["key"]] = QLabel()
                row.addWidget(self.values[field["key"]])
                box.addLayout(row)
            for i, action in enumerate(card["form"]["buttons"]):
                button = QPushButton(action["label"].replace("&", "&&"))
                button.clicked.connect(lambda _, choice=i: changed.emit(self, choice))
                box.addWidget(button)
        elif kind == "review":
            for key in ("to", "text", "file_name", "note"):
                if card[key]:
                    label = QLabel(card[key])
                    label.setTextFormat(Qt.TextFormat.PlainText)
                    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    label.setWordWrap(True)
                    box.addWidget(label)
            buttons = QHBoxLayout()
            for i, key in enumerate(("send", "redo", "more")):
                button = QPushButton(tr("review." + key))
                button.clicked.connect(lambda _, index=i: changed.emit(self, index))
                buttons.addWidget(button)
            box.addLayout(buttons)
        elif kind == "counter":
            row = QHBoxLayout()
            self.number = QLabel()
            self.number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            for symbol, delta in (("−", -1), ("+", 1)):
                button = QPushButton(symbol)
                button.clicked.connect(lambda _, d=delta: changed.emit(self, d))
                row.addWidget(button)
            row.insertWidget(1, self.number)
            box.addLayout(row)
        else:
            for i, text in enumerate(card["items"]):
                button = (QRadioButton if kind == "poll" else QCheckBox)(text.replace("&", "&&"))
                button.clicked.connect(lambda _, choice=i: changed.emit(self, choice))
                self.controls.append(button)
                box.addWidget(button)
        self.apply(card)

    def refresh_loop(self):
        state = self.loop_status(self.card["loop_id"]) if self.loop_status else None
        self.stop.setVisible(state is not None)
        if state:
            label = tr("monitor.running" if state["running"] else "monitor.scheduled")
            self.note.setText(tr("calls.loop_info", state=label, n=state["runs"],
                                 next=time.strftime("%H:%M", time.localtime(state["next"]))))
        else:
            self.note.setText(tr("calls.loop_finished"))

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if self.loop_timer is not None:
            self.refresh_loop()
            self.loop_timer.start()

    def hideEvent(self, event):  # noqa: N802
        if self.loop_timer is not None:
            self.loop_timer.stop()
        super().hideEvent(event)

    def apply(self, card):
        self.card = card
        if card["kind"] == "interactive":
            for key, label in self.values.items():
                label.setText(str(card["values"][key]))
        if card["kind"] == "board":
            result = card["result"]
            self.score.setText(tr("card.draw") if result == "draw" else tr("card.winner", player=result)
                               if result else tr("card.turn", player=card["turn"], target=card["target"]))
            self.restart.setVisible(bool(result))
            for button, value in zip(self.squares, card["cells"], strict=True):
                button.setText(value)
                button.setEnabled(not value and not result)
        if card["kind"] == "counter":
            self.number.setText(str(card["value"]))
        for i, widget in enumerate(self.controls):
            widget.setChecked(i in card["selected"])
