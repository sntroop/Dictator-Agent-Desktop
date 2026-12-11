"""Scheduled tasks page: the automations store (scheduled jobs and Telegram watches) as a list you can add to,
edit, pause, run now and delete. Results are posted to the chosen chat (a desktop chat or the Telegram bot)."""
from __future__ import annotations

import datetime as dt
from typing import Any

from PySide6.QtCore import QDateTime, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..contracts import BOT_CHAT
from ..core.harness import Harness
from . import theme
from .bridge import Bridge
from .i18n import tr
from .settings_list import SettingsList, describe

# (label key, minutes; None = custom)
REPEATS = [("sched.once", 0), ("sched.hourly", 60), ("sched.daily", 1440), ("sched.weekly", 10080),
           ("sched.every", None)]


def every_text(minutes: int) -> str:
    if not minutes:
        return tr("sched.once")
    for key, value in REPEATS:
        if value == minutes:
            return tr(key)
    if minutes % 1440 == 0:
        return tr("sched.every_days", n=minutes // 1440)
    if minutes % 60 == 0:
        return tr("sched.every_hours", n=minutes // 60)
    return tr("sched.every_minutes", n=minutes)


def local(iso_text: str | None) -> str:
    if not iso_text:
        return "—"
    try:
        when = dt.datetime.fromisoformat(iso_text.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return iso_text
    return when.strftime("%d.%m %H:%M")


class ScheduleDialog(QDialog):
    """New or edited job: name, what to do, first run, repeat, where the result goes."""

    def __init__(self, parent: QWidget, targets: list[tuple[str, str]], item: Any = None,
                 default_target: str | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("sched.edit") if item else tr("sched.new"))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 16, 12)
        title = QLabel(tr("sched.edit") if item else tr("sched.new"))
        title.setObjectName("BigTitle")
        lay.addWidget(title)
        form = QFormLayout()
        form.setVerticalSpacing(12)
        form.setHorizontalSpacing(18)
        self.name = QLineEdit(item.title if item else "")
        self.name.setPlaceholderText(tr("sched.name.hint"))
        self.prompt = QPlainTextEdit(item.instructions if item else "")
        self.prompt.setPlaceholderText(tr("sched.prompt.hint"))
        self.prompt.setMinimumHeight(110)
        self.when = QDateTimeEdit()
        self.when.setCalendarPopup(True)
        self.when.setDisplayFormat("dd.MM.yyyy  HH:mm")
        start = QDateTime.currentDateTime().addSecs(5 * 60)
        if item and item.nextRun:
            try:
                start = QDateTime(dt.datetime.fromisoformat(item.nextRun.replace("Z", "+00:00")).astimezone()
                                  .replace(tzinfo=None))
            except ValueError:
                pass
        self.when.setDateTime(start)
        rep = QHBoxLayout()
        self.repeat = QComboBox()
        for key, minutes in REPEATS:
            self.repeat.addItem(tr(key), minutes)
        self.minutes = QSpinBox(minimum=1, maximum=31 * 24 * 60, value=30)
        self.minutes.setSuffix(" " + tr("sched.min"))
        rep.addWidget(self.repeat, 1)
        rep.addWidget(self.minutes)
        self.target = QComboBox()
        for chat, label in targets:
            self.target.addItem(label, chat)
        form.addRow(tr("sched.name"), self.name)
        form.addRow(tr("sched.prompt"), self.prompt)
        form.addRow(tr("sched.when"), self.when)
        form.addRow(tr("sched.repeat"), rep)
        form.addRow(tr("sched.target"), self.target)
        lay.addLayout(form)
        if item:
            every = item.everyMinutes
            idx = self.repeat.findData(every)
            self.repeat.setCurrentIndex(idx if idx >= 0 else len(REPEATS) - 1)
            if every:
                self.minutes.setValue(every)
            idx = self.target.findData(item.reportTo)
            if idx < 0:
                self.target.addItem(item.reportTo, item.reportTo)
                idx = self.target.count() - 1
            self.target.setCurrentIndex(idx)
            self.target.setEnabled(False)          # the store can't move a job to another chat
        elif default_target:
            idx = self.target.findData(default_target)
            if idx >= 0:
                self.target.setCurrentIndex(idx)
        self.repeat.currentIndexChanged.connect(self._repeat_changed)
        self._repeat_changed()
        buttons = QDialogButtonBox()
        ok = buttons.addButton(tr("btn.save"), QDialogButtonBox.ButtonRole.AcceptRole)
        theme.mark(ok, primary=True)
        buttons.addButton(tr("btn.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        theme.dark_title_bar(self, theme.current().night)

    def _repeat_changed(self) -> None:
        self.minutes.setVisible(self.repeat.currentData() is None)

    def _check(self) -> None:
        if not self.name.text().strip() or not self.prompt.toPlainText().strip():
            QMessageBox.information(self, tr("app.name"), tr("sched.need_fields"))
            return
        self.accept()

    def values(self) -> dict[str, Any]:
        minutes = self.repeat.currentData()
        if minutes is None:
            minutes = self.minutes.value()
        at = self.when.dateTime().toPython().astimezone()
        return {"title": self.name.text().strip(), "prompt": self.prompt.toPlainText().strip(), "at": at,
                "every": int(minutes), "target": self.target.currentData()}


class SchedulesPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge, hub: Any, window: Any = None):
        super().__init__()
        self.h, self.bridge, self.hub, self.main = h, bridge, hub, window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 12)
        from .window import card, muted_label

        box, bl = card(tr("page.schedules"))
        bl.addWidget(muted_label(tr("sched.hint")))
        self.tree = SettingsList(tr("page.schedules"))
        self.tree.actionRequested.connect(self.job_menu)
        bl.addWidget(self.tree, 1)
        row = QHBoxLayout()
        row.addStretch()
        add = theme.mark(QPushButton(tr("sched.new")), primary=True)
        add.clicked.connect(self.add)
        row.addWidget(add)
        bl.addLayout(row)
        self.note = muted_label()
        bl.addWidget(self.note)
        lay.addWidget(box, 1)
        background, rows = card(tr("tasks.finished"))
        self.background_box = background
        self.background = SettingsList(tr("tasks.finished"))
        self.background.actionRequested.connect(self.task_menu)
        rows.addWidget(self.background)
        self.clear_tasks = QPushButton(tr("tasks.clear"))
        self.clear_tasks.clicked.connect(self.clear_finished)
        rows.addWidget(self.clear_tasks)
        lay.addWidget(background)
        self._timer = QTimer(self, interval=5000)           # runs only while the page shows (showEvent)
        self._timer.timeout.connect(lambda: self.isVisible() and self.refresh())
        theme.on_change(self, lambda _c: self.refresh())
        self.refresh()

    # data ------------------------------------------------------------------------------------------------------------
    @property
    def store(self) -> Any:
        return self.hub.automations

    def targets(self) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        if self.main is not None:
            for chat in self.main.chat_ids():
                out.append((chat, "💬 " + self.main.display_chat_name(chat, self.main._messages(chat))))
        if self.h.components.get("bot") is not None:
            out.append((BOT_CHAT, "🤖 " + tr("page.bot")))
        return out or [("local-1", tr("app.name"))]

    def showEvent(self, e) -> None:  # noqa: N802 - jobs may have run or been added from a chat meanwhile
        super().showEvent(e)
        self.refresh()
        self._timer.start()

    def hideEvent(self, e) -> None:  # noqa: N802
        super().hideEvent(e)
        self._timer.stop()

    def refresh(self) -> None:
        tasks = self.hub.tasks.all
        self.background_box.setVisible(bool(tasks))
        self.background.clear()
        self.clear_tasks.setEnabled(any(t.status != "running" for t in tasks))
        for task in reversed(tasks):
            row = QTreeWidgetItem([task.title])
            row.setData(0, Qt.ItemDataRole.UserRole, task.id)
            describe(row, subtitle=(task.result or task.prompt)[:160], badge=task.status,
                     tone="ok" if task.status == "finished" else "muted", glyph="list", trailing="more_horizontal")
            self.background.addTopLevelItem(row)
        current = self.tree.currentItem()
        keep = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        scroll = self.tree.verticalScrollBar().value()
        self.tree.clear()
        items = self.store.all
        for a in items:
            state = tr("sched.paused") if a.paused else tr("sched.active")
            repeat = every_text(a.everyMinutes) if a.kind == "schedule" else tr("sched.watch_every", n=a.everyMinutes)
            meta = " · ".join(filter(None, (None if a.paused else local(a.nextRun), repeat,
                                             f"{tr('sched.col.runs')} {a.runs}")))
            row = QTreeWidgetItem([a.title])
            row.setData(0, Qt.ItemDataRole.UserRole, a.id)
            glyph = "clock" if a.kind == "schedule" else ("bolt" if a.act else "monitors")
            describe(row, subtitle=meta, badge=state, tone="muted" if a.paused else "ok",
                     glyph=glyph, trailing="more_horizontal")
            tip = a.instructions[:600]
            if a.kind == "watch" and a.act:
                tip = tr("sched.acts_tip") + "\n\n" + tip
            if a.lastResult:
                tip += f"\n\n{tr('sched.last')} ({local(a.lastRun)}):\n{a.lastResult[:600]}"
            row.setToolTip(0, tip)
            self.tree.addTopLevelItem(row)
            if keep == a.id:
                self.tree.setCurrentItem(row)
        self.tree.verticalScrollBar().setValue(scroll)       # a 5 s refresh must not jump the list to the top
        self.tree.set_empty_text("" if items else tr("sched.empty"))
        if self.h.status.phase != "ready" and items:
            self.note.setText(tr("sched.agent_off"))
        elif not self.note.property("sticky"):
            self.note.setText("")

    def task_action(self, fn):
        from .pages.common import run

        async def on_harness_loop():
            return fn()

        def finished(result):
            if isinstance(result, Exception):
                QMessageBox.warning(self, tr("tasks.finished"), str(result))
            self.refresh()
        run(self.bridge, self, on_harness_loop(), finished)

    def task_menu(self, row):
        number = row.data(0, Qt.ItemDataRole.UserRole)
        task = self.hub.tasks.store.find(number)
        if not task:
            return
        menu = QMenu(self.background)
        if self.main and task.chat:
            menu.addAction(tr("sheet.chat"), lambda: self.main.open_library_chat(task.chat))
        if task.status == "running":
            menu.addAction(tr("btn.stop"), lambda: self.task_action(lambda: self.hub.tasks.stop(number)))
        else:
            menu.addAction(tr("tasks.retry"), lambda: self.task_action(lambda: self.hub.tasks.retry(number)))
        menu.exec(self.background.viewport().mapToGlobal(self.background.visualItemRect(row).bottomLeft()))
        menu.deleteLater()

    def clear_finished(self):
        from .window import confirm_box

        if confirm_box(self, tr("tasks.clear_q"), tr("tasks.clear"), danger=True):
            self.task_action(self.hub.tasks.clear_finished)

    def job_menu(self, row):
        job_id = row.data(0, Qt.ItemDataRole.UserRole)
        job = next((entry for entry in self.store.all if entry.id == job_id), None)
        if not job:
            return
        menu = QMenu(self.tree)

        def add(key, callback):
            # The five-second refresh can replace every row while the menu is open.
            def invoke():
                current = next((entry for entry in self.store.all if entry.id == job_id), None)
                if current is not None:
                    callback(current)
            menu.addAction(tr(key), invoke)

        pause = not job.paused
        add("sched.pause" if pause else "sched.resume",
            lambda current: self._try(lambda: self.store.pause(current.id, pause)))
        add("sched.run_now", self.run_now)
        if job.kind == "schedule":
            add("sched.edit", self.edit)
        if job.kind == "watch" and job.act:
            add("sched.stop_acting", self.stop_acting)
        menu.addSeparator()
        add("btn.remove", self.remove)
        self.tree.popup(row, menu)

    def _try(self, fn, done: str = "") -> bool:
        try:
            fn()
        except Exception as e:  # noqa: BLE001 - AutomationError and friends: show the reason
            QMessageBox.warning(self, tr("app.name"), str(e) or e.__class__.__name__)
            return False
        if done:
            self.note.setText(done)
        self.refresh()
        if self.main is not None:
            self.main.refresh_rows()
        return True

    # actions ---------------------------------------------------------------------------------------------------------
    def add(self) -> None:
        current = None
        if self.main is not None and self.main.chat_ids():
            current = self.main.chat_ids()[0]
        dlg = ScheduleDialog(self, self.targets(), default_target=current)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        v = dlg.values() if accepted else None
        dlg.deleteLater()
        if v is None:
            return
        if self._try(lambda: self.store.schedule(v["title"], v["prompt"], at=v["at"],
                                                 every_minutes=v["every"] or None, report_to=v["target"]),
                     tr("sched.added", when=v["at"].strftime("%d.%m %H:%M"))):
            self.h.log("schedules", f"added from the app: {v['title']}")

    def edit(self, a) -> None:
        if a is None or a.kind != "schedule":
            return
        dlg = ScheduleDialog(self, self.targets(), item=a)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        v = dlg.values() if accepted else None
        dlg.deleteLater()
        if v is None:
            return
        self._try(lambda: self.store.update(a.id, title=v["title"], instructions=v["prompt"],
                                            every_minutes=v["every"], at=v["at"]), tr("sched.saved"))

    def stop_acting(self, a) -> None:
        if a is not None and a.kind == "watch" and a.act:
            self._try(lambda: self.store.update(a.id, act=False), tr("sched.stopped_acting"))

    def run_now(self, a) -> None:
        if a is None:
            return

        def go() -> None:
            if a.paused:
                self.store.pause(a.id, False)
            self.store.update(a.id, at=dt.datetime.now().astimezone())
        self._try(go, tr("sched.run_soon"))

    def remove(self, a) -> None:
        if a is None:
            return
        from .window import confirm_box

        if confirm_box(self, tr("sched.remove_confirm", title=a.title), tr("btn.remove"), danger=True):
            self._try(lambda: self.store.remove(a.id))


def build(h: Harness, bridge: Bridge, window: Any = None) -> QWidget:
    hub = h.components.get("automation")
    if hub is None:
        from .window import card, muted_label

        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        box, bl = card()
        bl.addWidget(muted_label(tr("area.unavailable")))
        lay.addWidget(box)
        lay.addStretch()
        return w
    return SchedulesPage(h, bridge, hub, window)
