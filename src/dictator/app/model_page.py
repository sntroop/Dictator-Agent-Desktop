"""Settings → Model: provider, a model list per provider, and the plan's usage and limits.

The model list comes from the provider itself through the proxy (`ProxyServer.model_catalog`): names, reasoning
levels, context window and price where the provider says them; any id can still be typed. The usage card shows
what the provider reports (`ProxyServer.plan_usage`): the ChatGPT plan's 5-hour and weekly limits, an API key's
rate limits from the last answer, OpenRouter credit, and Dictator's own request counter.

"Claude Code" is listed as well, but differently from the others: Anthropic doesn't let other apps use the Claude
plan login, so it is never Dictator's model source. Choosing it shows Claude Code's own models (saving writes
Claude Code's default model), its plan limits (through an opt-in status line bridge) and its token use.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QCompleter,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..core.harness import Harness
from . import theme
from .bridge import Bridge
from .chatview import recolor, tool_button
from .i18n import STRINGS, tr
from .keys import has_model_key
from .model_picker import ModelPicker
from .motion import Switch
from .window import card, muted_label, page_title, provider_rows

CLAUDE_CODE = "claude-code"
INFO = Qt.ItemDataRole.UserRole + 1
REFRESH_MS = 60_000
BUCKETS = ("5h", "today", "7d")
NO_LIMITS = (CLAUDE_CODE, "ollama", "lmstudio", "custom", "omniroute")   # local servers have no plan limits


def compact(n: float | int | None) -> str:
    """12345 → 12.3K, 4758805 → 4.76M."""
    if n is None:
        return "—"
    n = float(n)
    for size, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= size:
            value = n / size
            return f"{value:.3g}{suffix}" if value < 100 else f"{value:.0f}{suffix}"
    return f"{n:.0f}"


def when(ts: float | None, now: float | None = None) -> str:
    """Reset time in local time: "14:35" today, "07.12 14:35" on another day."""
    if not ts:
        return ""
    moment = datetime.fromtimestamp(ts)
    today = datetime.fromtimestamp(time.time() if now is None else now).date()
    return moment.strftime("%H:%M") if moment.date() == today else moment.strftime("%d.%m %H:%M")


def window_title(win: dict[str, Any]) -> str:
    key = str(win.get("key") or "")
    base = key.removeprefix("extra:")
    name = tr(f"usage.window.{base}") if f"usage.window.{base}" in STRINGS else (win.get("label") or base)
    if key.startswith("extra:") and win.get("label"):
        return f"{win['label']} · {name}"
    return name


def window_text(win: dict[str, Any]) -> str:
    parts = []
    used = win.get("used_percent")
    if isinstance(used, (int, float)):
        shown = max(0, round(used))
        parts.append(tr("usage.used", used=shown, left=max(0, 100 - shown)))
    count, limit = win.get("used"), win.get("limit")
    if isinstance(count, (int, float)) and isinstance(limit, (int, float)):
        if win.get("unit") == "usd":
            parts.append(f"${count:,.2f} / ${limit:,.2f}")
        else:
            parts.append(tr("usage.count", used=compact(count), limit=compact(limit)))
    reset = when(win.get("resets_at"))
    if reset:
        parts.append(tr("usage.resets", when=reset))
    return " · ".join(parts)


class UsageBar(QWidget):
    """A thin rounded bar: the used share in the accent colour, amber from 75 %, red from 90 %."""

    def __init__(self, value: float = 0.0):
        super().__init__()
        self.value = value
        self.setFixedHeight(8)
        self.setMinimumWidth(80)

    def set_value(self, value: float) -> None:
        self.value = value
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        c = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        r = QRectF(self.rect())
        radius = r.height() / 2
        p.setBrush(QColor(c.divider))
        p.drawRoundedRect(r, radius, radius)
        share = max(0.0, min(1.0, self.value / 100))
        if share > 0:
            color = c.danger if self.value >= 90 else c.warn if self.value >= 75 else c.accent
            p.setBrush(QColor(color))
            p.drawRoundedRect(QRectF(r.x(), r.y(), max(r.height(), r.width() * share), r.height()), radius, radius)
        p.end()


class LinesLabel(QLabel):
    """Muted lines that never wrap: each is elided to the label's width (the full text is the tooltip).
    A word-wrapped label inside a QFormLayout field gets a wrong height; this one's height is exact."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("Muted")
        self.setWordWrap(False)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lines: list[str] = []

    def set_lines(self, lines: list[str]) -> None:
        self._lines = [line for line in lines if line]
        self.setToolTip("\n".join(self._lines))
        self.setVisible(bool(self._lines))
        self._apply()

    def _apply(self) -> None:
        if not self.isVisible():
            self.setText("\n".join(self._lines))
            return
        fm, width = self.fontMetrics(), max(40, self.width())
        self.setText("\n".join(fm.elidedText(line, Qt.TextElideMode.ElideRight, width) for line in self._lines))

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._apply()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self._apply()


class ModelCombo(QComboBox):
    picker = None

    def showPopup(self):  # noqa: N802
        if self.picker is not None:
            return
        picker = self.picker = ModelPicker(self, tr("page.model"), self._choose)
        picker.finished.connect(self._closed)
        self.refresh_picker()
        picker.present()

    def _choose(self, value):
        index = self.findText(value)
        if index >= 0:
            self.setCurrentIndex(index)
            self.activated.emit(index)
        else:
            self.setEditText(value)

    def refresh_picker(self):
        if self.picker is None:
            return
        rows = []
        for i in range(self.count()):
            value = self.itemText(i)
            info = self.itemData(i, INFO) or {}
            name = info.get("name")
            title = f"{name} · {value}" if name and name != value else value
            rows.append((value, title, self.itemData(i, Qt.ItemDataRole.ToolTipRole)))
        typed = self.currentText().strip()
        if typed and self.findText(typed) < 0:
            rows.insert(0, (typed, typed, ""))
        self.picker.fill(rows, typed)

    def _closed(self):
        self.picker.deleteLater()
        self.picker = None
        self.hidePopup()


class ModelPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge):
        super().__init__()
        self.h, self.bridge = h, bridge
        self._seq = 0
        self._usage_seq = 0
        self._infos: dict[str, dict[str, Any]] = {}
        self._loaded_for: str | None = None
        self._usage: dict[str, Any] | None = None
        self._usage_at = 0.0
        self._cc_status: dict[str, Any] | None = None
        self._cc_loaded = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_title(tr("page.model")))

        # --- provider, model, address, key ---
        box, bl = card(tr("model.section"))
        self.form = form = QFormLayout()
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(18)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.provider = QComboBox()
        self.provider.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.provider.setMinimumContentsLength(14)
        for pid, title, _url, _m, _page in provider_rows():
            self.provider.addItem(tr("chatgpt.title") if pid == "chatgpt" else title, pid)
        self.provider.addItem(tr("cc.title"), CLAUDE_CODE)
        self.model = ModelCombo()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(14)
        self.model.setMaxVisibleItems(14)
        completer = QCompleter(self.model.model(), self.model)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.model.setCompleter(completer)
        self.model.setEditText(h.config.model)
        self.model.currentTextChanged.connect(lambda _t: self.update_model_info())
        self.reload = tool_button("refresh", tr("model.refresh"), size=20, box=32)
        self.reload.clicked.connect(lambda: self.load_models(refresh=True))
        model_field = QWidget()                      # the list, its reload button, and what is known of the model
        mf = QVBoxLayout(model_field)
        mf.setContentsMargins(0, 0, 0, 0)
        mf.setSpacing(4)
        mr = QHBoxLayout()
        mr.setSpacing(6)
        mr.addWidget(self.model, 1)
        mr.addWidget(self.reload)
        mf.addLayout(mr)
        self.model_info = LinesLabel()
        mf.addWidget(self.model_info)
        self.base = QLineEdit(h.config.llmBaseURL)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText(tr("model.key_saved") if self._has_key() else "")
        self.key.editingFinished.connect(self._key_entered)
        form.addRow(tr("model.provider"), self.provider)
        form.addRow(tr("model.model"), model_field)
        form.addRow(tr("model.base_url"), self.base)
        form.addRow(tr("model.key"), self.key)
        bl.addLayout(form)
        self.cc_notice = QLabel(tr("cc.notice"))
        self.cc_notice.setWordWrap(True)
        bl.addWidget(self.cc_notice)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setObjectName("Muted")
        bl.addWidget(self.note)
        self.websocket = Switch(tr("model.websocket"))
        self.websocket.setChecked(self.h.config.chatGPTWebSocket)
        self.websocket.toggled.connect(lambda on: self.h.config_store.set(chatGPTWebSocket=on))
        bl.addWidget(self.websocket)
        row = QHBoxLayout()
        row.addStretch()
        self.use_api = QPushButton(tr("cc.use_api"))
        self.use_api.clicked.connect(self.claude_with_api_key)
        row.addWidget(self.use_api)
        self.chatgpt = QPushButton(tr("chatgpt.sign_in"))
        self.chatgpt.clicked.connect(self.chatgpt_sign_in)
        row.addWidget(self.chatgpt)
        self.save_button = theme.mark(QPushButton(tr("btn.save")), primary=True)
        self.save_button.clicked.connect(self.save)
        row.addWidget(self.save_button)
        bl.addLayout(row)
        lay.addWidget(box)

        # --- usage and limits ---
        ubox, ul = card(tr("usage.section"))
        head = QHBoxLayout()
        self.usage_head = muted_label()
        head.addWidget(self.usage_head, 1)
        self.usage_reload = tool_button("refresh", tr("usage.refresh"), size=20, box=32)
        self.usage_reload.clicked.connect(lambda: self.refresh_usage(force=True))
        head.addWidget(self.usage_reload, 0, Qt.AlignmentFlag.AlignTop)
        ul.addLayout(head)
        self.windows = QWidget()
        self.windows_lay = QVBoxLayout(self.windows)
        self.windows_lay.setContentsMargins(0, 0, 0, 0)
        self.windows_lay.setSpacing(10)
        ul.addWidget(self.windows)
        self.usage_note = muted_label()
        ul.addWidget(self.usage_note)
        # Claude Code: the status line bridge
        self.bridge_row = QWidget()
        br = QVBoxLayout(self.bridge_row)
        br.setContentsMargins(0, 0, 0, 0)
        self.bridge_text = muted_label()
        br.addWidget(self.bridge_text)
        brow = QHBoxLayout()
        brow.addStretch()
        self.connect_btn = QPushButton(tr("cc.connect"))
        self.connect_btn.clicked.connect(lambda: self.claude_code_bridge(connect=True))
        self.replace_btn = QPushButton(tr("cc.replace"))
        self.replace_btn.clicked.connect(lambda: self.claude_code_bridge(connect=True, replace=True))
        self.disconnect_btn = QPushButton(tr("cc.disconnect"))
        self.disconnect_btn.clicked.connect(lambda: self.claude_code_bridge(connect=False))
        for b in (self.connect_btn, self.replace_btn, self.disconnect_btn):
            brow.addWidget(b)
        br.addLayout(brow)
        ul.addWidget(self.bridge_row)
        # Claude Code: token table
        self.tokens = QWidget()
        tl = QVBoxLayout(self.tokens)
        tl.setContentsMargins(0, 6, 0, 0)
        th = QHBoxLayout()
        title = QLabel(tr("cc.tokens"))
        title.setObjectName("Muted")
        th.addWidget(title, 1)
        self.bucket = QComboBox()
        for b in BUCKETS:
            self.bucket.addItem(tr(f"cc.bucket.{b}"), b)
        self.bucket.setCurrentIndex(1)
        self.bucket.currentIndexChanged.connect(lambda _i: self._render_tokens())
        th.addWidget(self.bucket)
        tl.addLayout(th)
        self.table = QWidget()
        self.grid = QGridLayout(self.table)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(4)
        tl.addWidget(self.table)
        self.cost_note = muted_label(tr("cc.cost_note"))
        tl.addWidget(self.cost_note)
        ul.addWidget(self.tokens)
        self.usage_foot = muted_label()
        ul.addWidget(self.usage_foot)
        lay.addWidget(ubox)
        lay.addStretch()

        self.timer = QTimer(self, interval=REFRESH_MS)     # runs only while the page shows (showEvent)
        self.timer.timeout.connect(self.refresh_usage)
        theme.on_change(self, lambda _c: self._recolor())
        self._recolor()
        idx = max(0, self.provider.findData(h.config.provider))
        self.provider.setCurrentIndex(idx)
        self.provider.currentIndexChanged.connect(self.provider_changed)
        self.provider_changed()

    # --- helpers ---
    @property
    def proxy(self) -> Any:
        return self.h.components.get("proxy")

    def _has_key(self) -> bool:
        return has_model_key(self.h)

    def _saved_key(self, pid: str) -> bool:
        """Whether a key is stored for provider `pid` (not just for the configured one)."""
        if pid in (CLAUDE_CODE, "chatgpt"):
            return False
        try:
            from ..proxy.providers import LOCAL_KEY, provider

            key = self.proxy.key_for(provider(pid)) if hasattr(self.proxy, "key_for") else None
            return key is not None and key != LOCAL_KEY
        except Exception:  # noqa: BLE001 - only a placeholder
            return pid == self.h.config.provider and self._has_key()

    def _pid(self) -> str:
        return str(self.provider.currentData() or "")

    def _recolor(self) -> None:
        recolor(self.reload)
        recolor(self.usage_reload)
        self.cc_notice.setStyleSheet(f"color: {theme.current().warn};")

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self.timer.start()
        if self._loaded_for != self._pid():
            self.load_models()
        if time.time() - self._usage_at > 20:
            self.refresh_usage()

    def hideEvent(self, e) -> None:  # noqa: N802 - nothing to poll for while another page (or the tray) shows
        super().hideEvent(e)
        self.timer.stop()

    # --- provider ---
    def provider_changed(self) -> None:
        pid = self._pid()
        cc = pid == CLAUDE_CODE
        # A typed, unsaved key belongs to the provider it was typed for: never list another provider's models
        # with it. The previous provider's models must not stay pickable either.
        self.key.clear()
        self.key.setPlaceholderText(tr("model.key_saved") if self._saved_key(pid) else "")
        self.model.blockSignals(True)
        self.model.clear()
        self.model.blockSignals(False)
        self._cc_loaded = False
        for p, _t, url, model, key_page in provider_rows():
            if p == pid:
                if pid != self.h.config.provider:
                    self.base.setText(url)
                    self.model.setEditText(model)
                else:
                    self.base.setText(self.h.config.llmBaseURL or url)
                    self.model.setEditText(self.h.config.model)
                self.note.setTextFormat(Qt.TextFormat.RichText)
                self.note.setText(f'<a href="{key_page}">{key_page}</a>' if key_page else "")
                self.note.setOpenExternalLinks(True)
        if cc:
            self.note.setText("")
            self.model.setEditText("")
        self.form.setRowVisible(self.base, not cc)
        self.form.setRowVisible(self.key, not cc and pid != "chatgpt")
        self.chatgpt.setVisible(pid == "chatgpt")
        self.websocket.setVisible(pid == "chatgpt")
        self.cc_notice.setVisible(cc)
        self.use_api.setVisible(cc)
        self.save_button.setText(tr("cc.save") if cc else tr("btn.save"))
        self.bridge_row.setVisible(False)
        self.tokens.setVisible(False)
        self._infos = {}
        self._usage = None
        self._clear_windows()
        self.usage_head.setText("")
        self.usage_note.setText("")
        self.usage_foot.setText("")
        self._cc_status = None
        if self.isVisible():
            self.load_models()
            self.refresh_usage()
        else:
            self._loaded_for = None
            self._usage_at = 0.0

    # --- model list ---
    def load_models(self, refresh: bool = False) -> None:
        pid = self._pid()
        self._loaded_for = pid
        self._seq += 1
        seq = self._seq
        fetch = getattr(self.proxy, "model_catalog", None)
        if fetch is None:
            self._fill_models(pid, {"models": [{"id": m} for _p, _t, _u, m, _k in provider_rows()
                                               if _p == pid and m], "source": "builtin",
                                    "error": tr("area.unavailable"), "current": ""})
            return
        self.model_info.set_lines([tr("model.list.loading")])
        key = self.key.text().strip() or None if pid != CLAUDE_CODE else None
        base = self.base.text().strip() if pid != CLAUDE_CODE else ""
        self.bridge.run_async(fetch(pid, base, key, refresh),
                              lambda result: seq == self._seq and self._fill_models(pid, result))

    def _key_entered(self) -> None:
        if self.key.text().strip() and self.isVisible():
            self.load_models(refresh=True)

    def _fill_models(self, pid: str, result: Any) -> None:
        if isinstance(result, BaseException):
            result = {"models": [], "source": "builtin", "error": str(result) or result.__class__.__name__,
                      "current": ""}
        models = [m for m in result.get("models") or [] if isinstance(m, dict) and m.get("id")]
        typed = self.model.currentText().strip()
        self.model.blockSignals(True)
        self.model.clear()
        self._infos = {}
        for m in models:
            self.model.addItem(m["id"], m["id"])
            i = self.model.count() - 1
            self.model.setItemData(i, m, INFO)
            tip = " · ".join(x for x in (m.get("name"), m.get("description")) if x)
            if tip:
                self.model.setItemData(i, tip, Qt.ItemDataRole.ToolTipRole)
            self._infos[m["id"]] = m
        want = typed
        if pid == CLAUDE_CODE:
            want = str(result.get("current") or "")          # unknown: leave it empty, saving is refused
            self._cc_loaded = bool(want)
        elif not want:
            want = str(result.get("current") or (models[0]["id"] if models else ""))
        self.model.setEditText(want)
        self.model.blockSignals(False)
        self.model.refresh_picker()
        source, error = result.get("source"), result.get("error") or ""
        if source == "live" or (pid == CLAUDE_CODE and not error):
            self._list_note = tr("model.list.live", n=len(models)) if pid != CLAUDE_CODE else ""
        elif error:
            self._list_note = tr("model.list.cached" if source == "cached" else "model.list.builtin", error=error)
        else:
            self._list_note = ""
        if pid == CLAUDE_CODE and result.get("where") == "env":
            self._list_note = tr("cc.env")
        self.update_model_info()

    def update_model_info(self) -> None:
        info = self._infos.get(self.model.currentText().strip())
        parts: list[str] = []
        if info:
            if info.get("tag") == "alias":
                parts.append(tr("model.info.alias") + (f": {info['name']}" if info.get("name") else ""))
            elif info.get("name") and info["name"] != info["id"]:
                parts.append(info["name"])
            if info.get("efforts"):
                levels = tr("model.info.efforts", levels=", ".join(info["efforts"]))
                if info.get("default_effort"):
                    levels += f" ({tr('model.info.default_effort', level=info['default_effort'])})"
                parts.append(levels)
            if info.get("context"):
                parts.append(tr("model.info.context", n=compact(info["context"])))
            if info.get("price_in") is not None and info.get("price_out") is not None:
                parts.append(tr("model.info.price", inp=f"{info['price_in']:g}", out=f"{info['price_out']:g}"))
        lines = [" · ".join(parts)] if parts else []
        if info and info.get("description") and info.get("tag") != "alias":
            lines.append(str(info["description"])[:200])
        note = getattr(self, "_list_note", "")
        if note:
            lines.append(note)
        self.model_info.set_lines(lines)

    # --- saving ---
    def save(self) -> None:
        pid = self._pid()
        if pid == CLAUDE_CODE:
            self.save_claude_code()
            return
        key = self.key.text().strip()
        if key:
            try:
                from ..proxy.providers import key_account

                account = key_account(pid)
            except ImportError:
                account = "llm"
            self.h.secrets.set(account, key)
            self.key.clear()
            self.key.setPlaceholderText(tr("model.key_saved"))
        self.h.config_store.set(provider=pid, model=self.model.currentText().strip() or self.h.config.model,
                                llmBaseURL=self.base.text().strip(), providerConfigured=True)
        self.h.log("settings", f"provider {pid}, model {self.h.config.model}")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        runtime = self.h.components.get("runtime")
        if runtime is not None and self.h.status.phase == "ready":
            self.note.setText(tr("phase.starting") + "…")
            self.bridge.run_async(runtime.restart())
        elif runtime is not None and self.h.status.phase in ("stopped", "failed") and has_model_key(self.h):
            self.note.setText(tr("phase.starting") + "…")
            self.bridge.run_async(runtime.start())
        else:
            self.note.setText(tr("agent.restart_needed"))
        if self.isVisible():
            self.refresh_usage(force=True)

    def save_claude_code(self) -> None:
        model = self.model.currentText().strip()
        setter = getattr(self.proxy, "claude_code_set_model", None)
        if not model or not self._cc_loaded:              # never turn "not loaded yet" into "remove the model"
            self.note.setTextFormat(Qt.TextFormat.PlainText)
            self.note.setText(tr("model.list.loading") if not self._cc_loaded else tr("cc.pick"))
            return
        if setter is None:
            self.note.setText(tr("area.unavailable"))
            return
        self.note.setTextFormat(Qt.TextFormat.PlainText)

        def done(result: Any) -> None:
            if isinstance(result, BaseException):
                self.note.setText(tr("cc.failed", error=result))
                return
            self.note.setText(tr("cc.saved", model=result))
            self._cc_status = None
            self.refresh_usage(force=True)

        self.bridge.run_async(setter(model), done)

    def claude_with_api_key(self) -> None:
        """Move to the Anthropic API key provider with the API model the chosen Claude Code alias stands for."""
        chosen = self.model.currentText().strip()
        try:
            from ..proxy.claude_code import API_MODEL

            model = API_MODEL.get(chosen, chosen if chosen.startswith("claude-") else API_MODEL["default"])
        except ImportError:
            model = chosen
        self.provider.setCurrentIndex(max(0, self.provider.findData("anthropic")))
        self.model.setEditText(model)
        self.key.setFocus()

    # --- usage ---
    def refresh_usage(self, force: bool = False) -> None:
        pid = self._pid()
        fetch = getattr(self.proxy, "plan_usage", None)
        self._usage_at = time.time()
        if fetch is None:
            self.usage_head.setText(tr("area.unavailable"))
            return
        self._usage_seq += 1
        seq = self._usage_seq
        if self._usage is None:
            self.usage_head.setText(tr("usage.loading"))
        self.bridge.run_async(fetch(pid, force),
                              lambda result: seq == self._usage_seq and self._render_usage(pid, result))
        status = getattr(self.proxy, "claude_code_status", None)
        if pid == CLAUDE_CODE and status is not None and (force or self._cc_status is None):
            self.bridge.run_async(status(), lambda result: seq == self._usage_seq and self._cc_status_loaded(result))

    def _cc_status_loaded(self, result: Any) -> None:
        if isinstance(result, BaseException):
            return
        self._cc_status = result
        if self._usage is not None:
            self._render_usage(CLAUDE_CODE, self._usage)

    def _clear_windows(self) -> None:
        while self.windows_lay.count():
            item = self.windows_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _window_row(self, win: dict[str, Any]) -> QWidget:
        row = QWidget()
        rl = QVBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        top = QHBoxLayout()
        name = QLabel(window_title(win))
        top.addWidget(name, 1)
        value = muted_label(window_text(win))
        value.setWordWrap(False)
        value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(value)
        rl.addLayout(top)
        used = win.get("used_percent")
        rl.addWidget(UsageBar(float(used) if isinstance(used, (int, float)) else 0.0))
        return row

    def _render_usage(self, pid: str, data: Any) -> None:
        if pid != self._pid():
            return
        if isinstance(data, BaseException):
            self.usage_head.setText(tr("usage.error", error=str(data) or data.__class__.__name__))
            return
        self._usage = data
        self._clear_windows()
        head: list[str] = []
        if data.get("plan"):
            head.append(tr("usage.plan", plan=str(data["plan"]).capitalize()))
        if data.get("account"):
            head.append(str(data["account"]))
        windows = [w for w in data.get("windows") or [] if isinstance(w, dict)]
        for win in windows:
            self.windows_lay.addWidget(self._window_row(win))
        self.windows.setVisible(bool(windows))
        notes: list[str] = []
        credits = data.get("credits") or {}
        if credits.get("unlimited"):
            notes.append(tr("usage.credits.unlimited"))
        elif credits.get("has_credits"):
            balance = credits.get("balance")
            try:
                shown = f"{float(balance):g}" if balance is not None and float(balance) > 0 else ""
            except ValueError:
                shown = str(balance)
            notes.append(tr("usage.credits", balance=shown) if shown else tr("usage.credits.available"))
        if data.get("limit_reached"):
            notes.append(tr("usage.reached"))
        spent = (data.get("extra") or {}).get("spent_usd") or {}
        if spent.get("usage_daily") is not None:
            notes.append(tr("usage.spent", day=f"{spent.get('usage_daily') or 0:.2f}",
                            week=f"{spent.get('usage_weekly') or 0:.2f}",
                            month=f"{spent.get('usage_monthly') or 0:.2f}"))
        if data.get("source") == "headers" and windows:
            notes.append(tr("usage.from_headers"))
        if data.get("error"):
            notes.append(tr("usage.error", error=data["error"]))
        elif not windows and pid not in NO_LIMITS and data.get("source") == "none":
            notes.append(tr("usage.none"))
        for extra in data.get("notes") or []:
            notes.append(str(extra))
        if pid == CLAUDE_CODE:
            head = self._render_claude_code(data, head, notes)
        else:
            self.bridge_row.setVisible(False)
            self.tokens.setVisible(False)
        self.usage_head.setText(" · ".join(head))
        self.usage_head.setVisible(bool(head))
        self.usage_note.setText("\n".join(notes))
        self.usage_note.setVisible(bool(notes))
        foot: list[str] = []
        own = data.get("dictator") or {}
        if own.get("active"):
            foot.append(tr("usage.dictator", n=own.get("requests", 0)))
        foot.append(tr("usage.updated", time=datetime.fromtimestamp(data.get("fetched_at") or time.time())
                       .strftime("%H:%M")))
        self.usage_foot.setText(" · ".join(foot))

    # --- Claude Code ---
    def _render_claude_code(self, data: dict[str, Any], head: list[str], notes: list[str]) -> list[str]:
        st = self._cc_status
        if st is not None:
            if not st.get("installed"):
                head = [tr("cc.not_installed", url=st.get("docs") or "")]
            else:
                head = [tr("cc.installed", version=st.get("version") or "?", model=st.get("model") or "default")]
        extra = data.get("extra") or {}
        bridge = extra.get("bridge") or {}
        connected = bool(bridge.get("connected"))
        other = str(bridge.get("other") or "")
        windows = data.get("windows") or []
        if connected and not windows:
            text = tr("cc.waiting")
        elif connected:
            at = extra.get("limits_at")
            text = tr("cc.limits_at", time=when(at)) if at else ""
        elif other:
            text = tr("cc.connect_hint") + "\n" + tr("cc.other", command=other[:80])
        else:
            text = tr("cc.connect_hint")
        if bridge.get("error"):
            text = (text + "\n" if text else "") + str(bridge["error"])
        self.bridge_text.setText(text)
        self.bridge_text.setVisible(bool(text))
        self.connect_btn.setVisible(not connected and not other)
        self.replace_btn.setVisible(not connected and bool(other))
        self.disconnect_btn.setVisible(connected)
        self.bridge_row.setVisible(True)
        self._tokens = extra.get("tokens")
        self.tokens.setVisible(self._tokens is not None)
        self._render_tokens()
        return head

    def _render_tokens(self) -> None:
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        data = getattr(self, "_tokens", None) or {}
        rows = data.get(self.bucket.currentData()) or []
        if not rows:
            self.grid.addWidget(muted_label(tr("cc.no_logs")), 0, 0, 1, 6)
            self.cost_note.setVisible(False)
            return
        heads = ("cc.col.model", "cc.col.requests", "cc.col.input", "cc.col.output", "cc.col.cache", "cc.col.cost")
        for col, key in enumerate(heads):
            lbl = muted_label(tr(key))
            lbl.setWordWrap(False)
            if col:
                lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.grid.addWidget(lbl, 0, col)
        total = 0.0
        for r, row in enumerate(rows, start=1):
            values = (row.get("model", ""), str(row.get("requests", 0)), compact(row.get("input", 0)),
                      compact(row.get("output", 0)), compact(row.get("cache_read", 0)),
                      f"${row['cost']:,.2f}" if isinstance(row.get("cost"), (int, float)) else "—")
            if isinstance(row.get("cost"), (int, float)):
                total += row["cost"]
            for col, value in enumerate(values):
                lbl = QLabel(value)
                lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                if col:
                    lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
                self.grid.addWidget(lbl, r, col)
        self.grid.setColumnStretch(0, 1)
        self.cost_note.setText(tr("cc.cost_note") + (f" Σ ${total:,.2f}" if total else ""))
        self.cost_note.setVisible(True)

    def claude_code_bridge(self, connect: bool, replace: bool = False) -> None:
        action = (getattr(self.proxy, "claude_code_connect", None) if connect
                  else getattr(self.proxy, "claude_code_disconnect", None))
        if action is None:
            self.bridge_text.setText(tr("area.unavailable"))
            return

        def done(result: Any) -> None:
            if isinstance(result, BaseException):
                self.bridge_text.setText(tr("cc.failed", error=result))
                return
            self.refresh_usage(force=True)

        self.bridge.run_async(action(replace) if connect else action(), done)

    # --- ChatGPT sign-in (Codex device code) ---
    def chatgpt_sign_in(self) -> None:
        """Codex device sign-in: show the code, open auth.openai.com/codex/device, wait for the approval."""
        import webbrowser

        proxy = self.proxy
        account = getattr(proxy, "chatgpt", None)
        if account is None:
            self.note.setText(tr("area.unavailable"))
            return
        self.chatgpt.setEnabled(False)

        def failed(error: BaseException) -> None:
            self.chatgpt.setEnabled(True)
            self.note.setText(tr("chatgpt.failed").format(error=error))

        def switched(model) -> None:
            self.chatgpt.setEnabled(True)
            if isinstance(model, BaseException):
                failed(model)
                return
            self.provider.setCurrentIndex(max(0, self.provider.findData("chatgpt")))
            if model:
                self.model.setEditText(model)
            self.note.setText(tr("chatgpt.done").format(model=model or "—"))
            self.load_models(refresh=True)
            self.refresh_usage(force=True)
            runtime = self.h.components.get("runtime")
            if runtime is not None and self.h.status.phase == "ready":
                self.bridge.run_async(runtime.restart())
            elif runtime is not None and self.h.status.phase in ("stopped", "failed"):
                self.bridge.run_async(runtime.start())

        def signed_in(result) -> None:
            if isinstance(result, BaseException):
                failed(result)
                return
            self.note.setText(tr("chatgpt.connecting"))
            self.bridge.run_async(proxy.use_chatgpt(), switched)

        if not hasattr(account, "start_sign_in"):     # upstream plan sign-in: loopback browser flow
            self.note.setText(tr("chatgpt.browser"))
            self.bridge.run_async(account.sign_in(open_url=webbrowser.open), signed_in)
            return

        def got_code(code) -> None:
            if isinstance(code, BaseException):
                failed(code)
                return
            QApplication.clipboard().setText(code.user_code)
            self.note.setTextFormat(Qt.TextFormat.RichText)
            self.note.setText(tr("chatgpt.code").format(
                code=f"<b style='font-size:18px'>{code.user_code}</b>", url=f'<a href="{code.url}">{code.url}</a>'))
            self.note.setOpenExternalLinks(True)
            webbrowser.open(code.url)
            self.bridge.run_async(account.finish_sign_in(code), signed_in)

        self.note.setText(tr("chatgpt.starting"))
        self.bridge.run_async(account.start_sign_in(), got_code)
