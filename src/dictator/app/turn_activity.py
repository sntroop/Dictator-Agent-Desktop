"""Expandable execution steps inside a chat."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import QFrame, QPlainTextEdit, QSizePolicy, QToolButton, QVBoxLayout

from . import icons, theme
from .i18n import tr


def tool_title(step):
    name = step.get("action") or step.get("tool") or ""
    short = name.rsplit("__", 1)[-1]
    label = step.get("label", "")
    action = {
        "terminal": "shell", "shell": "shell", "exec_command": "shell", "read_file": "read",
        "write_file": "write", "patch": "edit", "search_files": "search", "web_search": "web",
        "tool_search": "tools", "tool_call": "call", "read_messages": "messages",
        "open_attachment": "attachment", "web_extract": "page",
    }.get(short)
    title = tr("step." + action) if action else short.replace("_", " ")
    detail = step.get("command") or step.get("target") or (label if label not in (name, step.get("tool"), short) else "")
    return title + (" · " + " ".join(detail.split())[:90] if detail else "")


def step_title(step):
    if step.get("type") == "omitted":
        return tr("step.older", n=step["count"])
    if step.get("type") == "status":
        if step.get("kind") == "approval":
            return tr("step.approval")
        return step.get("text") or tr("step.wait")
    return tool_title(step)


def detail_text(step):
    lines = []
    if step.get("command"):
        lines.append("$ " + step["command"])
    elif target := step.get("target") or step.get("label"):
        if target not in (step.get("tool"), step.get("action")):
            lines.append(target)
    if step.get("output"):
        lines.append(step["output"])
    if "exit_code" in step:
        lines.append(tr("step.exit", n=step["exit_code"]))
    if "duration_ms" in step:
        lines.append(tr("step.time", n=round(step["duration_ms"] / 1000, 2)))
    status = step.get("status")
    if status in ("failed", "stopped", "unconfirmed", "running", "completed"):
        lines.append(tr("step." + status))
    return "\n".join(lines)


class ActivityButton(QToolButton):
    """A text-width disclosure that still elides in a narrow chat."""

    def __init__(self, *, header=False):
        super().__init__()
        self.header = header
        self.state = ""
        self.setObjectName("ActivityStep")
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def sizeHint(self):  # noqa: N802
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 40, 28 if self.header else 25)

    def minimumSizeHint(self):  # noqa: N802
        return QSize(36, self.sizeHint().height())

    def paintEvent(self, _event):  # noqa: N802
        c = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = c.text if self.isCheckable() and self.underMouse() else c.muted
        state_color = {"running": c.accent, "completed": c.ok, "failed": c.danger,
                       "stopped": c.warn, "unconfirmed": c.warn}.get(self.state, c.muted)
        middle = self.height() / 2
        if self.header:
            icons.paint(p, "clock" if self.state == "running" else "list", state_color,
                        QRectF(2, middle - 7, 14, 14))
        else:
            p.setPen(QPen(QColor(state_color), 1.4))
            p.setBrush(QColor(c.chat_background if self.state == "running" else state_color))
            p.drawEllipse(QPointF(9, middle), 3, 3)
        fm = self.fontMetrics()
        label = fm.elidedText(self.text(), Qt.TextElideMode.ElideRight, max(0, self.width() - 40))
        p.setPen(QColor(c.danger if self.state == "failed" and not self.header else ink))
        p.drawText(QRectF(22, 0, self.width() - 22, self.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
        if self.isCheckable():
            x = 27 + fm.horizontalAdvance(label)
            p.setPen(QPen(QColor(ink), 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if self.isChecked():
                p.drawPolyline([QPointF(x, middle - 2), QPointF(x + 3, middle + 1), QPointF(x + 6, middle - 2)])
            else:
                p.drawPolyline([QPointF(x + 1, middle - 3), QPointF(x + 4, middle), QPointF(x + 1, middle + 3)])
        if self.property("focusVisible"):
            p.setPen(QPen(QColor(c.accent), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)


class StepRow(QFrame):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.button = ActivityButton()
        self.button.toggled.connect(self.expand)
        layout.addWidget(self.button)
        self.detail = None
        self.step = {}
        self.first = self.last = False

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setPen(QColor(theme.current().divider))
        mid = self.button.height() // 2
        p.drawLine(9, mid if self.first else 0, 9, mid if self.last else self.height())

    def set_step(self, step):
        self.step = dict(step)
        self.button.state = step.get("status", "")
        title = step_title(step)
        self.button.setText(title)
        status = tr("step." + self.button.state) if self.button.state else ""
        description = " · ".join(filter(None, (title, status)))
        tool = step.get("tool", "")
        if tool and tool != title:
            self.button.setAccessibleDescription(tool)
            description += "\n" + tool
        else:
            self.button.setAccessibleDescription("")
        self.button.setToolTip(description)
        self.button.setAccessibleName(description)
        target = step.get("target") or step.get("label") or ""
        expandable = bool(step.get("command") or step.get("output") or "exit_code" in step
                          or "duration_ms" in step or len(target) > 90 or "\n" in target)
        if not expandable:
            self.button.setChecked(False)
        self.button.setCheckable(expandable)
        self.button.setFocusPolicy(Qt.FocusPolicy.TabFocus if expandable else Qt.FocusPolicy.NoFocus)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor if expandable else Qt.CursorShape.ArrowCursor)
        self.button.updateGeometry()
        self.button.update()
        self.expand(self.button.isChecked())

    def expand(self, opened):
        if opened and self.detail is None:
            self.detail = QPlainTextEdit()
            self.detail.setObjectName("ActivityDetail")
            self.detail.setReadOnly(True)
            self.detail.setAccessibleName(tr("step.details"))
            self.detail.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            self.layout().addWidget(self.detail)
        if self.detail is not None:
            if opened:
                content = detail_text(self.step)
                if self.detail.toPlainText() != content:
                    self.detail.setPlainText(content)
                    self.detail.setFixedHeight(min(165, max(52, self.detail.fontMetrics().lineSpacing()
                                                            * (content.count("\n") + 2) + 12)))
            self.detail.setVisible(opened)


class TurnActivity(QFrame):
    def __init__(self, steps, *, live=False):
        super().__init__()
        self.setObjectName("TurnActivity")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 3, 8, 1)
        layout.setSpacing(0)
        self.head = ActivityButton(header=True)
        self.head.setCheckable(True)
        self.head.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(self.head)
        self.body = QFrame()
        self.items = QVBoxLayout(self.body)
        self.items.setContentsMargins(0, 0, 0, 2)
        self.items.setSpacing(0)
        self.rows = []
        layout.addWidget(self.body)
        self.head.toggled.connect(self.expand)
        self.body.hide()
        self.refresh(steps, tr("step.sending") if live and not steps else "")

    def expand(self, opened):
        self.body.setVisible(opened)
        if opened:
            self._show_rows()

    def refresh(self, steps, phase=""):
        self.steps = steps
        count = sum(s["count"] if s.get("type") == "omitted" else 1 for s in steps)
        failed = any(s.get("status") == "failed" for s in steps)
        title = tr("step.group", n=count) if count else tr("step.work")
        if phase:
            title = phase
        elif failed:
            title += " · " + tr("step.failed").lower()
        self.head.state = "running" if phase else "failed" if failed else ""
        self.head.setCheckable(bool(steps))
        self.head.setText(title)
        self.head.setAccessibleName(title)
        self.head.setToolTip(title)
        self.head.updateGeometry()
        self.head.update()
        if self.head.isChecked():
            self._show_rows()

    def _show_rows(self):
        for index, step in enumerate(self.steps):
            if index == len(self.rows):
                row = StepRow()
                self.items.addWidget(row)
                self.rows.append(row)
            row = self.rows[index]
            row.first, row.last = index == 0, index == len(self.steps) - 1
            row.update()
            if row.step != step:
                if row.step.get("id") != step.get("id"):
                    row.button.setChecked(False)
                row.set_step(step)
        while len(self.rows) > len(self.steps):
            row = self.rows.pop()
            row.hide()
            self.items.removeWidget(row)
            row.deleteLater()
