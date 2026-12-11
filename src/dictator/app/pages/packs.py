"""Settings → Skills: skill packs (ECC built in), what is on, and the security check (dictator.packs)."""
from __future__ import annotations

from html import escape
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ...core.harness import Harness
from ..bridge import Bridge
from ..i18n import tr
from ..motion import Switch
from ..window import page_title
from .common import alive, confirm, error_text, hint, note_label, run, scrolled, show_note, unavailable

KIND_ORDER = ("skill", "command", "agent", "rule", "context", "hook", "mcp")
VERDICT_MARK = {"risky": "⚠⚠", "caution": "⚠", "blocked": "⛔", "clean": ""}
MAX_ROWS = 400
KEY = Qt.ItemDataRole.UserRole


class PacksPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge, mgr: Any):
        super().__init__()
        self.h, self.bridge, self.mgr = h, bridge, mgr
        self.busy = False
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_title(tr("page.skills")))
        lay.addWidget(hint(tr("skills.hint")))
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("font-size: 15px; margin-top: 6px;")
        lay.addWidget(self.summary)
        self.note = note_label()
        lay.addWidget(self.note)

        # packs
        self.packs_box = QGroupBox(tr("skills.packs"))
        self.packs_lay = QVBoxLayout(self.packs_box)
        self.pack_rows = QVBoxLayout()
        self.packs_lay.addLayout(self.pack_rows)
        add_row = QHBoxLayout()
        self.repo = QLineEdit()
        self.repo.setPlaceholderText(tr("skills.add.placeholder"))
        self.repo.returnPressed.connect(self.add_pack)
        self.add_btn = QPushButton(tr("btn.add"))
        self.add_btn.clicked.connect(self.add_pack)
        add_row.addWidget(self.repo, 1)
        add_row.addWidget(self.add_btn)
        self.packs_lay.addLayout(add_row)
        self.suggested = hint("")
        self.suggested.setOpenExternalLinks(False)
        self.suggested.linkActivated.connect(lambda name: (self.repo.setText(name), self.add_pack()))
        self.packs_lay.addWidget(self.suggested)
        lay.addWidget(self.packs_box)

        # contents
        box = QGroupBox(tr("skills.items"))
        bl = QVBoxLayout(box)
        filters = QHBoxLayout()
        self.pack_pick = QComboBox()
        self.kind_pick = QComboBox()
        self.kind_pick.addItem(tr("skills.kind.all"), "")
        for kind in KIND_ORDER:
            self.kind_pick.addItem(tr(f"skills.kind.{kind}"), kind)
        self.group_pick = QComboBox()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("skills.search"))
        self.only_on = Switch(tr("skills.only_on"))
        for w in (self.pack_pick, self.kind_pick, self.group_pick):
            filters.addWidget(w)
        filters.addWidget(self.search, 1)
        bl.addLayout(filters)
        bl.addWidget(self.only_on)
        self.list = QListWidget()
        self.list.setMinimumHeight(320)
        self.list.setUniformItemSizes(True)
        self.list.itemChanged.connect(lambda _i: self._dirty())
        self.list.itemDoubleClicked.connect(lambda _i: self.view_item())
        bl.addWidget(self.list)
        self.count = hint("")
        bl.addWidget(self.count)
        row = QHBoxLayout()
        self.view_btn = QPushButton(tr("skills.view"))
        self.view_btn.clicked.connect(self.view_item)
        self.apply_btn = QPushButton(tr("btn.save"))
        self.apply_btn.clicked.connect(self.apply)
        row.addWidget(self.view_btn)
        row.addStretch()
        row.addWidget(self.apply_btn)
        bl.addLayout(row)
        lay.addWidget(box)

        # audit
        abox = QGroupBox(tr("skills.audit"))
        al = QVBoxLayout(abox)
        al.addWidget(hint(tr("skills.audit.hint")))
        arow = QHBoxLayout()
        self.audit_btn = QPushButton(tr("skills.audit.run"))
        self.audit_btn.clicked.connect(self.run_audit)
        arow.addWidget(self.audit_btn)
        arow.addStretch()
        al.addLayout(arow)
        self.audit_out = QLabel()
        self.audit_out.setWordWrap(True)
        self.audit_out.setTextFormat(Qt.TextFormat.RichText)
        self.audit_out.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.audit_out.setVisible(False)
        al.addWidget(self.audit_out)
        lay.addWidget(abox)
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scrolled(inner))

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(200)
        self._filter_timer.timeout.connect(self.fill)
        self.search.textChanged.connect(lambda _t: self._filter_timer.start())
        self.pack_pick.currentIndexChanged.connect(lambda _i: (self._groups(), self.fill()))
        self.kind_pick.currentIndexChanged.connect(lambda _i: self.fill())
        self.group_pick.currentIndexChanged.connect(lambda _i: self.fill())
        self.only_on.toggled.connect(lambda _b: self.fill())
        self.changed: dict[tuple[str, str], bool] = {}
        self.refresh()

    # ------------------------------------------------------------------ overview
    def refresh(self) -> None:
        view = self.mgr.overview()
        text = tr("skills.summary", on=view["on"], limit=view["limit"], tokens=view["prompt_tokens"])
        if view["prompt_warning"]:
            text += "<br><span style='color:#e8590c'>" + escape(tr("skills.too_many")) + "</span>"
        if getattr(self.h.components.get("runtime"), "mode", "native") != "native":
            text += "<br>" + escape(tr("skills.docker"))
        self.summary.setText(text)
        while self.pack_rows.count():
            item = self.pack_rows.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        current = self.pack_pick.currentData()
        self.pack_pick.blockSignals(True)
        self.pack_pick.clear()
        for p in view["packs"]:
            self.pack_rows.addWidget(self._pack_row(p))
            if p["downloaded"]:
                self.pack_pick.addItem(p["title"], p["id"])
        idx = self.pack_pick.findData(current)
        self.pack_pick.setCurrentIndex(max(0, idx))
        self.pack_pick.blockSignals(False)
        names = [s["name"] for s in view["suggested"]]
        self.suggested.setText(tr("skills.add.suggested", names=", ".join(
            f"<a href='{escape(n)}'>{escape(n)}</a>" for n in names)) if names else "")
        self.suggested.setVisible(bool(names))
        self._groups()
        self.fill()

    def _pack_row(self, p: dict[str, Any]) -> QWidget:
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 4, 0, 4)
        col = QVBoxLayout()
        title = QLabel(f"<b>{escape(p['title'])}</b> · <a href='{escape(p['url'])}'>{escape(p['url'][8:])}</a>"
                       + (f" · {escape(p['license'])}" if p["license"] else ""))
        title.setOpenExternalLinks(True)
        title.setWordWrap(True)
        col.addWidget(title)
        state = (tr("skills.pack.state", on=p["on"], total=sum(p["items"].values()), commit=p["commit"])
                 if p["downloaded"] else tr("skills.pack.not_downloaded"))
        sub = hint(escape(state) + (f"<br>{escape(p['description'])}" if p["description"] else ""))
        col.addWidget(sub)
        row.addLayout(col, 1)
        if not p["downloaded"]:
            b = QPushButton(tr("skills.download"))
            b.clicked.connect(lambda _=False, pid=p["id"], btn=b: self.download(pid, btn))
            row.addWidget(b)
        if not p["builtin"]:
            up = QPushButton(tr("skills.update"))
            up.clicked.connect(lambda _=False, pid=p["id"]: self.update_pack(pid))
            rm = QPushButton(tr("skills.remove"))
            rm.clicked.connect(lambda _=False, pid=p["id"]: self.remove(pid))
            row.addWidget(up)
            row.addWidget(rm)
        return w

    def _groups(self) -> None:
        current = self.group_pick.currentData()
        self.group_pick.blockSignals(True)
        self.group_pick.clear()
        self.group_pick.addItem(tr("skills.group.all"), "")
        idx = self.mgr.index(self.pack_pick.currentData() or "") if self.pack_pick.currentData() else None
        for g in idx.groups if idx else []:
            self.group_pick.addItem(f"{g['id']} ({g['count']})", g["id"])
            self.group_pick.setItemData(self.group_pick.count() - 1, g["description"], Qt.ItemDataRole.ToolTipRole)
        self.group_pick.setCurrentIndex(max(0, self.group_pick.findData(current)))
        self.group_pick.blockSignals(False)

    # ------------------------------------------------------------------ the list
    def fill(self) -> None:
        if not alive(self):
            return
        pack = self.pack_pick.currentData() or ""
        self.list.blockSignals(True)
        self.list.clear()
        query = self.search.text().strip()
        rows = self.mgr.search(query, pack, self.kind_pick.currentData() or "", self.group_pick.currentData() or "",
                               limit=0) if pack else []
        if self.only_on.isChecked():
            rows = [r for r in rows if self.changed.get((r["pack"], r["key"]), r["on"])]
        if query:                       # best matches first (the search's order), what's on above the rest
            rows.sort(key=lambda r: not self.changed.get((r["pack"], r["key"]), r["on"]))
        else:
            rows.sort(key=lambda r: (not self.changed.get((r["pack"], r["key"]), r["on"]),
                                     KIND_ORDER.index(r["kind"]) if r["kind"] in KIND_ORDER else 9, r["id"]))
        for r in rows[:MAX_ROWS]:
            mark = VERDICT_MARK.get(r["verdict"], "")
            text = f"{tr('skills.kind.' + r['kind'])} · {r['id']}{'  ' + mark if mark else ''} — {r['description']}"
            item = QListWidgetItem(text if len(text) < 180 else text[:179] + "…")
            item.setData(KEY, (r["pack"], r["key"]))
            tip = f"{r['name']}\n{r['description']}"
            if r["verdict"] != "clean":
                tip += "\n\n" + tr(f"skills.verdict.{r['verdict']}")
            item.setToolTip(tip)
            on = self.changed.get((r["pack"], r["key"]), r["on"])
            if r["kind"] == "mcp" or r["verdict"] == "blocked":
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            else:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.count.setText(tr("skills.shown", shown=self.list.count(), total=len(rows)))
        self._update_apply()

    def _dirty(self) -> None:
        for i in range(self.list.count()):
            item = self.list.item(i)
            if not item.flags() & Qt.ItemFlag.ItemIsUserCheckable:
                continue
            pack, key = item.data(KEY)
            on = item.checkState() == Qt.CheckState.Checked
            was = key in self.mgr.enabled(pack)
            if on == was:
                self.changed.pop((pack, key), None)
            else:
                self.changed[(pack, key)] = on
        self._update_apply()

    def _update_apply(self) -> None:
        self.apply_btn.setEnabled(bool(self.changed) and not self.busy)

    def apply(self) -> None:
        if not self.changed or self.busy:
            return
        by_pack: dict[str, tuple[list[str], list[str]]] = {}
        for (pack, key), on in self.changed.items():
            by_pack.setdefault(pack, ([], []))[0 if on else 1].append(key)
        plans = []
        for pack, (on_keys, off_keys) in by_pack.items():
            src, idx, on_items = self.mgr.resolve(pack, on_keys)
            _s, _i, off_items = self.mgr.resolve(pack, off_keys)
            plan = self.mgr.check_enable(src, idx, on_items)
            if plan["risky"] and not confirm(self, tr("skills.confirm.risky", text=self.mgr.approval_text(
                    src, idx, plan["risky"])), tr("skills.confirm.on")):
                plan["risky"] = []
            plans.append((src, plan, off_items))

        async def save() -> dict[str, Any]:
            refused, conflicts, on_n, off_n = [], [], 0, 0
            for src, plan, off_items in plans:
                wanted = plan["ok"] + plan["risky"]
                refused += [f"{i.id}: {why}" for i, why in plan["refused"]]
                report = await self.mgr.set_items(src.id, on=wanted, off=off_items)
                conflicts += [c["item"] for c in report.get("conflicts", [])]
                on_n, off_n = on_n + len(wanted), off_n + len(off_items)
            return {"on": on_n, "off": off_n, "refused": refused, "conflicts": conflicts}

        self._async(save(), done=self._saved)

    def _saved(self, result: Any) -> None:
        self.changed.clear()
        if isinstance(result, BaseException):
            show_note(self.note, error_text(result), ok=False)
        else:
            parts = [tr("skills.saved", on=result["on"], off=result["off"])]
            if result["refused"]:
                parts.append(tr("skills.refused", items="; ".join(result["refused"])[:600]))
            if result["conflicts"]:
                parts.append(tr("skills.conflicts", items=", ".join(result["conflicts"])))
            show_note(self.note, "\n".join(parts), ok=not result["refused"] and not result["conflicts"])
        self.refresh()

    def view_item(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        pack, key = item.data(KEY)
        try:
            data = self.mgr.read(pack, key)
        except Exception as e:  # noqa: BLE001
            show_note(self.note, error_text(e), ok=False)
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"{data['pack']} · {data['key']}")
        dlg.resize(760, 620)
        dl = QVBoxLayout(dlg)
        if data["findings"]:
            dl.addWidget(hint("<br>".join(escape(f"[{f['severity']}] {f['title']} — {f['file']}:{f['line']}")
                                          for f in data["findings"][:8])))
        text = QTextBrowser()
        text.setPlainText(data["text"])
        dl.addWidget(text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dlg.reject)
        dl.addWidget(buttons)
        dlg.exec()

    # ------------------------------------------------------------------ actions
    def _async(self, coro: Any, done: Any = None) -> None:
        self.busy = True
        self._update_apply()

        def finished(result: Any) -> None:
            self.busy = False
            if done is not None:
                done(result)
            else:
                if isinstance(result, BaseException):
                    show_note(self.note, error_text(result), ok=False)
                self.refresh()

        run(self.bridge, self, coro, finished)

    def download(self, pid: str, btn: QPushButton) -> None:
        btn.setEnabled(False)
        btn.setText(tr("skills.downloading"))
        self._async(self.mgr.fetch(pid))

    def add_pack(self) -> None:
        text = self.repo.text().strip()
        if not text:
            return
        from ...packs import flows

        self.add_btn.setEnabled(False)

        def done(result: Any) -> None:
            self.add_btn.setEnabled(True)
            if isinstance(result, BaseException):
                show_note(self.note, error_text(result), ok=False)
            else:
                self.repo.clear()
                show_note(self.note, f"{result['pack']}: {sum(result['items'].values())}", ok=True)
            self.refresh()

        self._async(flows.add(self.h, self.mgr, text), done=done)

    def update_pack(self, pid: str) -> None:
        from ...packs import commands

        def done(result: Any) -> None:
            if isinstance(result, BaseException):
                show_note(self.note, error_text(result), ok=False)
            else:
                show_note(self.note, commands.update_text(self.h, result), ok=not result.get("off"))
            self.refresh()

        self._async(self.mgr.update_source(pid), done=done)

    def remove(self, pid: str) -> None:
        if confirm(self, tr("skills.remove.ask", pack=pid), tr("skills.remove"), danger=True):
            self._async(self.mgr.remove_source(pid))

    def run_audit(self) -> None:
        from ...packs import flows
        from ...packs import text as packs_text

        self.audit_btn.setEnabled(False)

        def done(report: Any) -> None:
            self.audit_btn.setEnabled(True)
            if isinstance(report, BaseException):
                show_note(self.note, error_text(report), ok=False)
                return
            colors = {"high": "#e03131", "medium": "#e8590c", "low": "#868e96"}
            c = report["counts"]
            lines = [escape(packs_text.t("audit.head", self.h, high=c["high"], medium=c["medium"], low=c["low"],
                                         skills=report["skills_scanned"]))]
            for f in report["findings"][:30]:
                lines.append(f"<span style='color:{colors.get(f['severity'], '')}'>●</span> {escape(f['title'])}"
                             + (f"<br><span style='font-size:11px'>{escape(f['detail'][:240])}</span>"
                                if f["detail"] else ""))
            self.audit_out.setText("<br>".join(lines))
            self.audit_out.setVisible(True)

        run(self.bridge, self, flows.audit(self.h), done)


def build(h: Harness, bridge: Bridge) -> QWidget:
    mgr = h.components.get("packs")
    if mgr is None:
        return unavailable(tr("page.skills"))
    return PacksPage(h, bridge, mgr)
