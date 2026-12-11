"""Telegram bot page: token from @BotFather, on/off, pairing with the owner, and ignored strangers.

Uses only harness.components["bot"] (TelegramBotRunner): status, identity, set_token, remove_token, enable,
start_pairing, cancel_pairing, unpair, remove_webhook, security_entries.
"""
from __future__ import annotations

import time
from html import escape
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...core.harness import Harness
from ..bridge import Bridge
from ..i18n import tr
from ..motion import Switch
from ..settings_list import SettingsList, describe
from ..window import page_title
from .common import (
    confirm,
    error_text,
    hint,
    local_time,
    note_label,
    run,
    scrolled,
    section,
    show_note,
    unavailable,
)


class BotPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge, bot: Any):
        super().__init__()
        self.h, self.bridge, self.bot = h, bridge, bot
        self.busy = False
        self._loading = False
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_title(tr("page.bot")))
        lay.addWidget(hint(tr("bot.hint")))
        self.state = QLabel()
        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.TextFormat.RichText)
        self.state.setStyleSheet("font-size: 15px; margin-top: 8px;")
        lay.addWidget(self.state)

        # token
        token_box = QGroupBox(tr("bot.token.title"))
        tl = QVBoxLayout(token_box)
        tl.addWidget(hint(tr("bot.token.hint")))
        row = QHBoxLayout()
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("123456789:AA…")
        self.token.returnPressed.connect(self.save_token)
        self.save_btn = QPushButton(tr("btn.save"))
        self.save_btn.clicked.connect(self.save_token)
        self.remove_btn = QPushButton(tr("bot.token.remove"))
        self.remove_btn.clicked.connect(self.remove_token)
        row.addWidget(self.token, 1)
        row.addWidget(self.save_btn)
        row.addWidget(self.remove_btn)
        tl.addLayout(row)
        self.enabled = Switch(tr("bot.enabled"))
        self.enabled.toggled.connect(self.toggle)
        tl.addWidget(self.enabled)
        lay.addWidget(token_box)

        # pairing
        self.pair_box = QGroupBox(tr("bot.pair.title"))
        pl = QVBoxLayout(self.pair_box)
        self.owner = QLabel()
        self.owner.setWordWrap(True)
        pl.addWidget(self.owner)
        self.code = QLabel()
        self.code.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code.setObjectName("PairingCode")
        code_row = QHBoxLayout()
        code_row.addWidget(self.code, 1)
        self.copy_code = QPushButton(tr("bot.pair.copy"))
        self.copy_code.clicked.connect(lambda: QApplication.clipboard().setText(self.code.text()))
        code_row.addWidget(self.copy_code)
        pl.addLayout(code_row)
        self.code_hint = QLabel()
        self.code_hint.setWordWrap(True)
        self.code_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code_hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pl.addWidget(self.code_hint)
        prow = QHBoxLayout()
        self.pair_btn = QPushButton(tr("bot.pair.start"))
        self.pair_btn.clicked.connect(self.start_pairing)
        self.cancel_btn = QPushButton(tr("bot.pair.cancel"))
        self.cancel_btn.clicked.connect(self.cancel_pairing)
        self.unpair_btn = QPushButton(tr("bot.pair.unpair"))
        self.unpair_btn.clicked.connect(self.unpair)
        for b in (self.pair_btn, self.cancel_btn, self.unpair_btn):
            prow.addWidget(b)
        prow.addStretch()
        pl.addLayout(prow)
        lay.addWidget(self.pair_box)

        # webhook that blocks polling
        self.webhook_row = QWidget()
        wl = QHBoxLayout(self.webhook_row)
        wl.setContentsMargins(0, 0, 0, 0)
        self.webhook_text = QLabel()
        self.webhook_text.setWordWrap(True)
        self.webhook_text.setStyleSheet("color: #e67700;")
        wl.addWidget(self.webhook_text, 1)
        self.webhook_btn = QPushButton(tr("bot.webhook.remove"))
        self.webhook_btn.clicked.connect(self.remove_webhook)
        wl.addWidget(self.webhook_btn)
        lay.addWidget(self.webhook_row)

        self.note = note_label()
        lay.addWidget(self.note)

        # approvals from the phone
        approve_box = QGroupBox(tr("bot.approve.title"))
        al = QVBoxLayout(approve_box)
        al.addWidget(hint(tr("bot.approve.hint")))
        self.approve_all = Switch(tr("bot.approve.all"))
        self.approve_all.setChecked(bool(getattr(self.bot, "approve_all", False)))
        self.approve_all.toggled.connect(self.toggle_approve_all)
        al.addWidget(self.approve_all)
        lay.addWidget(approve_box)

        # strangers
        lay.addWidget(section(tr("bot.security.title")))
        lay.addWidget(hint(tr("bot.security.hint")))
        self.security = SettingsList(tr("bot.security.title"))
        self.security.setMinimumHeight(120)
        self.security.actionRequested.connect(self.security.show_detail)
        lay.addWidget(self.security, 1)
        srow = QHBoxLayout()
        srow.addStretch()
        refresh = QPushButton(tr("ui.refresh"))
        refresh.clicked.connect(self.refresh_security)
        srow.addWidget(refresh)
        lay.addLayout(srow)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scrolled(inner))
        self.timer = QTimer(self, interval=1000)            # runs only while the page shows (showEvent)
        self.timer.timeout.connect(self.poll)
        self.render()
        self.refresh_security()

    # --- display ---
    def _status(self) -> dict[str, Any]:
        try:
            return self.bot.status()
        except Exception as e:  # noqa: BLE001
            return {"error": error_text(e)}

    def poll(self) -> None:
        if self.isVisible():
            self.render()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self.poll()
        self.timer.start()

    def hideEvent(self, e) -> None:  # noqa: N802 - nothing to poll for while another page (or the tray) shows
        super().hideEvent(e)
        self.timer.stop()

    def render(self) -> None:
        st = self._status()
        has_token = bool(st.get("hasToken"))
        state = st.get("state") or "off"
        line = f"<b>{tr('bot.state.' + state) if state in _STATES else state}</b>"
        if st.get("bot"):
            line += f" — @{st['bot']}"
        if st.get("busy"):
            line += f" · {tr('bot.busy')}"
        if st.get("error"):
            line += f"<br><span style='color:#e03131'>{escape(str(st['error']))}</span>"
        if st.get("conflict"):
            line += f"<br><span style='color:#e67700'>{tr('bot.conflict')}</span>"
        if not has_token:
            line = f"<b>{tr('bot.no_token')}</b>"
        self.state.setText(line)
        self.token.setPlaceholderText(tr("bot.token.saved") if has_token else "123456789:AA…")
        self.remove_btn.setVisible(has_token)
        self._loading = True
        self.enabled.setChecked(bool(st.get("enabled")))
        self._loading = False
        approve_all = bool(getattr(self.bot, "approve_all", False))   # may change from the bot (/approve)
        if self.approve_all.isChecked() != approve_all:
            self.approve_all.blockSignals(True)
            self.approve_all.setChecked(approve_all)
            self.approve_all.blockSignals(False)
        self.enabled.setEnabled(has_token and not self.busy)

        owner = st.get("owner")
        code = st.get("pairingCode")
        self.pair_box.setEnabled(has_token)
        if owner:
            self.owner.setText(tr("bot.pair.owner", owner=owner))
        elif st.get("pairingBurned"):
            self.owner.setText(tr("bot.pair.burned"))
        else:
            self.owner.setText(tr("bot.pair.none"))
        self.code.setVisible(bool(code))
        self.copy_code.setVisible(bool(code))
        self.code_hint.setVisible(bool(code))
        if code:
            self.code.setText(code)
            left = max(0, int((st.get("pairingExpires") or 0) - time.time()))
            bot = f"@{st['bot']}" if st.get("bot") else tr("bot.your_bot")
            self.code_hint.setText(tr("bot.pair.instructions", code=code, bot=bot)
                                   + f"<br>{tr('bot.pair.left', time=f'{left // 60}:{left % 60:02d}')}")
            if not st.get("running"):
                self.code_hint.setText(self.code_hint.text() + f"<br><b>{tr('bot.pair.not_running')}</b>")
        self.pair_btn.setVisible(not owner and not code)
        self.cancel_btn.setVisible(bool(code))
        self.unpair_btn.setVisible(bool(owner))
        self.webhook_row.setVisible(bool(st.get("webhook")))
        if st.get("webhook"):
            self.webhook_text.setText(tr("bot.webhook.text", url=st["webhook"]))
        for b in (self.save_btn, self.remove_btn, self.pair_btn, self.cancel_btn, self.unpair_btn, self.webhook_btn):
            b.setEnabled(not self.busy)

    def refresh_security(self) -> None:
        try:
            entries = self.bot.security_entries(200)
        except Exception:  # noqa: BLE001
            entries = []
        scroll = self.security.verticalScrollBar().value()
        self.security.clear()
        for e in reversed(entries):
            chat = str(e.get("chat") or "—")
            detail = str(e.get("detail") or "")
            stamp = local_time(e.get("date"))
            item = QTreeWidgetItem(self.security, [chat])
            describe(item, subtitle=detail.replace("\n", " ") or "—", badge=stamp, glyph="person")
            item.setToolTip(0, "\n".join(filter(None, (chat, stamp, detail))))
        self.security.verticalScrollBar().setValue(scroll)
        self.security.set_empty_text("" if entries else tr("bot.security.empty"))

    # --- actions ---
    def toggle_approve_all(self, on: bool) -> None:
        if on and not confirm(self, tr("bot.approve.confirm"), tr("btn.loosen"), danger=True):
            self.approve_all.blockSignals(True)
            self.approve_all.setChecked(False)
            self.approve_all.blockSignals(False)
            return
        try:
            self.bot.set_approve_all(on)
        except Exception as e:  # noqa: BLE001 - e.g. the seal refuses; show it and put the switch back
            show_note(self.note, error_text(e), False)
        self.render()

    def _call(self, coro: Any, ok_text: str = "") -> None:
        self.busy = True
        self.render()

        def done(result: Any) -> None:
            self.busy = False
            if isinstance(result, BaseException):
                show_note(self.note, error_text(result), False)
            elif ok_text:
                show_note(self.note, ok_text, True)
            self.render()

        run(self.bridge, self, coro, done)

    def save_token(self) -> None:
        raw = self.token.text().strip()
        if not raw:
            return
        self.token.clear()
        self._call(self.bot.set_token(raw), tr("bot.token.saved_note"))

    def remove_token(self) -> None:
        if confirm(self, tr("bot.token.remove_confirm"), tr("bot.token.remove"), danger=True):
            self._call(self.bot.remove_token(), tr("bot.token.removed"))

    def toggle(self, on: bool) -> None:
        if not self._loading:
            self._call(self.bot.enable(on))

    def start_pairing(self) -> None:
        try:
            self.bot.start_pairing()
            show_note(self.note, "")
        except ValueError as e:
            show_note(self.note, str(e), False)
        self.render()

    def cancel_pairing(self) -> None:
        self.bot.cancel_pairing()
        self.render()

    def unpair(self) -> None:
        if confirm(self, tr("bot.pair.unpair_confirm"), tr("bot.pair.unpair"), danger=True):
            self._call(self.bot.unpair(), tr("bot.pair.unpaired"))

    def remove_webhook(self) -> None:
        if confirm(self, tr("bot.webhook.confirm"), tr("bot.webhook.remove"), danger=True):
            self._call(self.bot.remove_webhook())


_STATES = ("off", "validating", "polling", "backoff", "failed")


def build(h: Harness, bridge: Bridge) -> QWidget:
    bot = h.components.get("bot")
    if bot is None:
        return unavailable(tr("page.bot"))
    return BotPage(h, bridge, bot)
