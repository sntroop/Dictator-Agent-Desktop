"""Telegram page: sign in to the user's account, the agent's Telegram permissions, and what the agent did there.

Uses only harness.components "telegram_account" (TelegramAccount), "telegram_permissions" (PermissionStore) and
"telegram_activity" (ActivityLog); the action titles and groups come from the package's public CATALOG.
"""
from __future__ import annotations

from html import escape
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSpinBox,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...core.harness import Harness
from ...telegram.i18n import tr as telegram_text
from .. import icons, theme
from ..bridge import Bridge
from ..i18n import language, tr
from ..motion import SlidingTabs, Switch
from ..settings_list import SettingsList, describe
from ..window import ask_text, page_title
from .common import (
    alive,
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
    wrapping_check,
)

RULES = ("allow", "confirm", "deny")
ACTION_ROLE = Qt.ItemDataRole.UserRole


def _catalog() -> Any:
    try:
        from ...telegram import CATALOG

        return CATALOG
    except Exception:  # noqa: BLE001 - titles fall back to action names
        return None


def qr_pixmap(url: str, size: int = 210) -> QPixmap | None:
    """The tg://login link as a QR image, when the optional `qrcode` package is installed."""
    try:
        import qrcode  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        qr = qrcode.QRCode(border=4)
        qr.add_data(url)
        qr.make(fit=True)
        matrix = qr.get_matrix()
    except Exception:  # noqa: BLE001
        return None
    n = len(matrix)
    scale = max(3, size // max(n, 1))
    side = max(size, n * scale)
    pm = QPixmap(side, side)
    pm.fill(QColor("white"))
    p = QPainter(pm)
    inset = (side - n * scale) // 2
    p.translate(inset, inset)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("black"))
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                p.drawRect(x * scale, y * scale, scale, scale)
    p.end()
    return pm


# ---------------------------------------------------------------------------------------------------------------------
# Account


class AccountTab(QWidget):
    def __init__(self, h: Harness, bridge: Bridge, account: Any):
        super().__init__()
        self.h, self.bridge, self.account = h, bridge, account
        self.group = h.components.get("telegram_accounts")
        self.busy = False
        self.editing_api = False
        self._qr_url = ""
        inner = QWidget()
        lay = QVBoxLayout(inner)
        self.accounts_box = QGroupBox(tr("tg.accounts"))
        account_layout = QVBoxLayout(self.accounts_box)
        self.selector = QListWidget()
        self.selector.setObjectName("AccountList")
        self.selector.setAccessibleName(tr("tg.accounts"))
        self.selector.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.selector.setUniformItemSizes(True)
        self.selector.setIconSize(QSize(28, 28))
        self.selector.currentRowChanged.connect(self.select_account)
        account_layout.addWidget(self.selector)
        self.add_btn = QPushButton(tr("tg.add_account"))
        self.add_btn.setIcon(icons.icon("plus", theme.current().accent, 17))
        theme.on_change(self.add_btn, lambda c: self.add_btn.setIcon(icons.icon("plus", c.accent, 17)))
        self.add_btn.clicked.connect(self.add_account)
        account_layout.addWidget(self.add_btn, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.accounts_box)
        self.edit_api_btn = QPushButton(tr("tg.change_api"))
        self.edit_api_btn.clicked.connect(self.edit_api)
        lay.addWidget(self.edit_api_btn)
        self.state = QLabel()
        self.state.setWordWrap(True)
        self.state.setStyleSheet("font-size: 15px;")
        lay.addWidget(self.state)
        self.message = note_label()
        lay.addWidget(self.message)

        # api_id / api_hash
        self.api_box = QGroupBox(tr("tg.api.title"))
        api_lay = QVBoxLayout(self.api_box)
        api_lay.addWidget(hint(tr("tg.api.hint")))
        form = QFormLayout()
        self.api_id = QLineEdit()
        self.api_id.setMaximumWidth(220)
        self.api_hash = QLineEdit()
        self.api_hash.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_hash.setMaxLength(32)
        form.addRow("api_id", self.api_id)
        form.addRow("api_hash", self.api_hash)
        api_lay.addLayout(form)
        row = QHBoxLayout()
        self.api_save = theme.mark(QPushButton(tr("btn.save")), primary=True)
        self.api_save.clicked.connect(self.save_api)
        row.addWidget(self.api_save)
        row.addStretch()
        api_lay.addLayout(row)
        lay.addWidget(self.api_box)

        # sign in
        self.login_box = QGroupBox(tr("tg.login.title"))
        login_lay = QVBoxLayout(self.login_box)
        self.login_help = hint(tr("tg.login.hint"))
        login_lay.addWidget(self.login_help)
        self.phone_row = QWidget()
        phone_layout = QVBoxLayout(self.phone_row)
        phone_layout.setContentsMargins(0, 0, 0, 0)
        pr = QHBoxLayout()
        phone_layout.addLayout(pr)
        self.phone = QLineEdit()
        self.phone.setPlaceholderText("+998 90 123 45 67")
        self.phone.returnPressed.connect(self.send_code)
        self.send_btn = QPushButton(tr("tg.login.send_code"))
        self.send_btn.clicked.connect(self.send_code)
        self.qr_btn = QPushButton(tr("tg.login.qr"))
        self.qr_btn.clicked.connect(self.begin_qr)
        pr.addWidget(QLabel(tr("tg.login.phone")))
        pr.addWidget(self.phone, 1)
        pr.addWidget(self.send_btn)
        self.qr_btn.setIcon(icons.icon("qr", theme.current().accent, 17))
        theme.on_change(self.qr_btn, lambda c: self.qr_btn.setIcon(icons.icon("qr", c.accent, 17)))
        phone_layout.addWidget(self.qr_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        login_lay.addWidget(self.phone_row)

        self.code_row = QWidget()
        cr = QHBoxLayout(self.code_row)
        cr.setContentsMargins(0, 0, 0, 0)
        self.code = QLineEdit()
        self.code.setMaximumWidth(160)
        self.code.returnPressed.connect(self.submit_code)
        self.code_btn = QPushButton(tr("tg.login.confirm"))
        self.code_btn.clicked.connect(self.submit_code)
        cr.addWidget(QLabel(tr("tg.login.code")))
        cr.addWidget(self.code)
        cr.addWidget(self.code_btn)
        cr.addStretch()
        login_lay.addWidget(self.code_row)

        self.password_row = QWidget()
        pw = QHBoxLayout(self.password_row)
        pw.setContentsMargins(0, 0, 0, 0)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.returnPressed.connect(self.submit_password)
        self.password_btn = QPushButton(tr("tg.login.sign_in"))
        self.password_btn.clicked.connect(self.submit_password)
        pw.addWidget(QLabel(tr("tg.login.password")))
        pw.addWidget(self.password, 1)
        pw.addWidget(self.password_btn)
        login_lay.addWidget(self.password_row)

        self.qr_row = QWidget()
        qr_lay = QVBoxLayout(self.qr_row)
        qr_lay.setContentsMargins(0, 0, 0, 0)
        self.qr_image = QLabel()
        self.qr_image.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.qr_image.setWordWrap(True)
        self.qr_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr_lay.addWidget(self.qr_image)
        prompt = QLabel(tr("tg.login.qr_title"))
        prompt.setObjectName("TopTitle")
        prompt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr_lay.addWidget(prompt)
        for number, key in enumerate(("open", "devices", "scan"), 1):
            step = QLabel(f"{number}.  " + tr("tg.login.qr_" + key))
            step.setWordWrap(True)
            step.setAlignment(Qt.AlignmentFlag.AlignCenter)
            qr_lay.addWidget(step)
        qbtns = QHBoxLayout()
        self.qr_again = QPushButton(tr("tg.login.qr_refresh"))
        self.qr_again.clicked.connect(self.recreate_qr)
        qbtns.addStretch()
        qbtns.addWidget(self.qr_again)
        qbtns.addStretch()
        qr_lay.addLayout(qbtns)
        login_lay.addWidget(self.qr_row)

        crow = QHBoxLayout()
        self.cancel_btn = QPushButton(tr("tg.login.cancel"))
        self.cancel_btn.clicked.connect(self.cancel)
        crow.addWidget(self.cancel_btn)
        crow.addStretch()
        login_lay.addLayout(crow)
        lay.addWidget(self.login_box)

        # signed in
        self.ready_box = QGroupBox(tr("tg.ready.title"))
        rl = QHBoxLayout(self.ready_box)
        self.who = QLabel()
        self.who.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        rl.addWidget(self.who, 1)
        self.logout_btn = QPushButton(tr("tg.ready.logout"))
        self.logout_btn.clicked.connect(self.logout)
        rl.addWidget(self.logout_btn)
        lay.addWidget(self.ready_box)
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scrolled(inner))
        self.timer = QTimer(self, interval=1500)            # runs only while the tab shows (showEvent)
        self.timer.timeout.connect(self.poll)
        self.render(self._status())

    def _status(self) -> dict[str, Any]:
        try:
            return self.account.status()
        except Exception as e:  # noqa: BLE001
            return {"state": "no_api", "message": error_text(e), "error": "status"}

    def add_account(self) -> None:
        self.account = self.group.new_login()
        self.clear_login_fields()
        self.begin_qr()

    def edit_api(self) -> None:
        self.editing_api = True
        self.render(self._status())
        self.api_id.setFocus()

    def clear_login_fields(self) -> None:
        for field in (self.phone, self.code, self.password, self.api_id, self.api_hash):
            field.clear()
        self._qr_url = ""
        self.qr_image.clear()

    def select_account(self, index: int) -> None:
        item = self.selector.item(index)
        account = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if account is not None and account is not self.account:
            self.account = account
            self.clear_login_fields()
            self.render(self._status())

    def refresh_accounts(self) -> None:
        self.accounts_box.setVisible(self.group is not None)
        self.selector.setVisible(self.group is not None)
        if self.group is None:
            return
        members = self.group.members
        self.selector.blockSignals(True)
        try:
            for i, member in enumerate(members):
                label = member.display or member.known_id or tr("tg.new_account")
                if member.known_id:
                    label = f"{label} · {member.known_id}" if member.display else member.known_id
                item = self.selector.item(i)
                if item is None:
                    item = QListWidgetItem(self.selector)
                    item.setSizeHint(QSize(0, 42))
                if item.text() != label or item.data(Qt.ItemDataRole.UserRole) is not member:
                    item.setText(label)
                    item.setToolTip(label)
                    item.setData(Qt.ItemDataRole.UserRole, member)
                    ratio = self.devicePixelRatioF()
                    avatar = QPixmap(round(28 * ratio), round(28 * ratio))
                    avatar.setDevicePixelRatio(ratio)
                    avatar.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(avatar)
                    colors = ("blue", "violet", "green", "orange")
                    theme.paint_avatar(painter, QRectF(0, 0, 28, 28), colors[i % len(colors)], letter=label[:1])
                    painter.end()
                    item.setIcon(QIcon(avatar))
            while self.selector.count() > len(members):
                self.selector.takeItem(self.selector.count() - 1)
            self.selector.setFixedHeight(42 * max(1, min(4, len(members))) + 2)
            self.selector.setCurrentRow(members.index(self.account))
        finally:
            self.selector.blockSignals(False)

    def poll(self) -> None:
        if self.isVisible() and not self.busy:
            self.render(self._status())

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self.poll()
        self.timer.start()

    def hideEvent(self, e) -> None:  # noqa: N802 - nothing to poll for while another page (or the tray) shows
        super().hideEvent(e)
        self.timer.stop()

    def render(self, st: dict[str, Any]) -> None:
        if self.group is not None and self.account not in self.group.members:
            self.account = next((a for a in self.group.members if a.connected), self.group.primary)
            self.clear_login_fields()
            st = self._status()
        self.refresh_accounts()
        state = st.get("state", "no_api")
        self.state.setText(f"<b>{tr('tg.state.' + state)}</b>")
        text = (telegram_text(st["message_key"], language(), **st.get("message_args", {}))
                if st.get("message_key") else st.get("message") or "")
        if st.get("phone") and state == "code_sent":
            text = f"{text} ({st['phone']})".strip()
        show_note(self.message, text, False if st.get("error") else None)
        configured = bool(st.get("api_configured"))
        self.api_box.setVisible(not configured or self.editing_api)
        self.edit_api_btn.setVisible(configured and state == "signed_out" and not self.editing_api)
        self.add_btn.setVisible(self.group is not None)
        self.add_btn.setEnabled(configured and not self.busy and state not in ("qr_waiting", "password_needed", "code_sent"))
        self.selector.setEnabled(not self.busy)
        self.api_id.setPlaceholderText(tr("tg.api.saved") if configured else "12345678")
        self.api_hash.setPlaceholderText(tr("tg.api.saved") if configured else "0123456789abcdef…")
        self.login_box.setVisible(configured and state != "ready")
        self.phone_row.setVisible(state == "signed_out")
        self.code_row.setVisible(state == "code_sent")
        self.password_row.setVisible(state == "password_needed")
        self.qr_row.setVisible(state == "qr_waiting")
        self.login_help.setVisible(state != "qr_waiting")
        self.cancel_btn.setVisible(state in ("code_sent", "password_needed", "qr_waiting"))
        self.ready_box.setVisible(state == "ready")
        if state == "ready":
            user = st.get("user") or {}
            name = user.get("name") or ""
            if user.get("username"):
                name += f" (@{user['username']})"
            self.who.setText(tr("tg.ready.as", name=escape(name)))
            if self.group is not None:
                self.who.setText(self.who.text() + "<br>" + tr("tg.incoming_count", n=self.account.received))
        url = st.get("qr_url") or ""
        if state == "qr_waiting" and url != self._qr_url:
            self._qr_url = url
            self.qr_image.clear()
            pm = qr_pixmap(url) if url else None
            if pm is not None:
                self.qr_image.setPixmap(pm)
            elif url:
                self.qr_image.setText(f"{tr('tg.login.qr_no_image')}<br><code>{url}</code>")
        for b in (self.api_save, self.send_btn, self.qr_btn, self.code_btn, self.password_btn, self.qr_again,
                  self.cancel_btn, self.logout_btn):
            b.setEnabled(not self.busy)

    def _call(self, coro: Any) -> None:
        self.busy = True
        self.render(self._status())

        def done(result: Any) -> None:
            self.busy = False
            if isinstance(result, BaseException):
                st = self._status()
                st.pop("message_key", None)
                st["message"], st["error"] = error_text(result), "call"
                self.render(st)
            else:
                self.render(result if isinstance(result, dict) else self._status())

        run(self.bridge, self, coro, done)

    def save_api(self) -> None:
        api_id, api_hash = self.api_id.text().strip(), self.api_hash.text().strip()
        if not api_id or not api_hash:
            return
        try:
            st = self.account.set_api(api_id, api_hash)
        except Exception as e:  # noqa: BLE001
            st = {**self._status(), "message_key": "", "message": error_text(e), "error": "api"}
        if not st.get("error"):
            self.editing_api = False
            self.api_id.clear()
            self.api_hash.clear()
        self.render(st)

    def send_code(self) -> None:
        if self.phone.text().strip():
            self._call(self.account.begin_login(self.phone.text().strip()))

    def submit_code(self) -> None:
        code = self.code.text().strip()
        if code:
            self.code.clear()
            self._call(self.account.submit_code(code))

    def submit_password(self) -> None:
        password = self.password.text()
        if password:
            self.password.clear()
            self._call(self.account.submit_password(password))

    def begin_qr(self) -> None:
        self._qr_url = ""
        self._call(self.account.begin_qr_login())

    def recreate_qr(self) -> None:
        self._qr_url = ""
        self._call(self.account.recreate_qr())

    def cancel(self) -> None:
        self._qr_url = ""
        self._call(self.account.cancel_login())

    def logout(self) -> None:
        if confirm(self, tr("tg.ready.logout_confirm"), tr("tg.ready.logout"), danger=True):
            self._call(self.account.logout())


# ---------------------------------------------------------------------------------------------------------------------
# Permissions


class PermissionsTab(QWidget):
    def __init__(self, h: Harness, store: Any):
        super().__init__()
        self.h, self.store = h, store
        self.catalog = _catalog()
        self.lang = language()
        self._loading = False
        inner = QWidget()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scrolled(inner))
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(8, 8, 8, 8)
        access = QGroupBox(tr("tg.tab.permissions"))
        controls = QVBoxLayout(access)
        controls.setSpacing(8)
        self.enabled = Switch(tr("tg.perm.enabled"))
        self.enabled.toggled.connect(lambda on: self.apply(["enable" if on else "disable"]))
        controls.addWidget(wrapping_check(self.enabled, trailing=True))
        self.full = Switch(tr("tg.perm.full"))
        self.full.toggled.connect(lambda on: self.apply(["full-access", "on" if on else "off"]))
        controls.addWidget(wrapping_check(self.full, trailing=True))
        controls.addWidget(hint(tr("tg.perm.full_hint")))
        mm = QHBoxLayout()
        mm.addWidget(QLabel(tr("tg.perm.max_messages")))
        self.max_messages = QSpinBox(minimum=1, maximum=100)
        self.max_messages.editingFinished.connect(
            lambda: self.apply(["max-messages", str(self.max_messages.value())]))
        mm.addStretch()
        mm.addWidget(self.max_messages)
        controls.addLayout(mm)
        lay.addWidget(access)

        lay.addWidget(section(tr("tg.perm.actions")))
        self.search = QLineEdit(placeholderText=tr("tg.perm.search"))
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName(tr("tg.perm.search"))
        search_icon = self.search.addAction(icons.icon("search", theme.current().muted, 16),
                                            QLineEdit.ActionPosition.LeadingPosition)
        theme.on_change(self.search, lambda c: search_icon.setIcon(icons.icon("search", c.muted, 16)))
        self._before_filter = None
        self.search.textChanged.connect(self.filter)
        lay.addWidget(self.search)
        self.tree = SettingsList(tr("tg.perm.actions"))
        self.tree.setMinimumHeight(248)
        self.tree.actionRequested.connect(self.rule_menu)
        lay.addWidget(self.tree, 1)

        brow = QHBoxLayout()
        brow.addWidget(section(tr("tg.perm.blocked")), 1)
        add = QPushButton(tr("tg.perm.block"))
        add.clicked.connect(self.block)
        brow.addWidget(add)
        lay.addLayout(brow)
        lay.addWidget(hint(tr("tg.perm.blocked_hint")))
        self.blocked = SettingsList(tr("tg.perm.blocked"))
        self.blocked.actionRequested.connect(lambda item: self.apply(["unblock", item.text(0)]))
        lay.addWidget(self.blocked)
        self.note = note_label()
        lay.addWidget(self.note)
        self._build_tree()
        self.refresh()

    # --- data ---
    def _title(self, action: str) -> str:
        tool = self.catalog.get(action) if self.catalog is not None else None
        return tool.title(self.lang) if tool is not None else action

    def _build_tree(self) -> None:
        self.tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        if self.catalog is not None:
            for gid in self.catalog.groups:
                item = QTreeWidgetItem([self.catalog.group_title(gid, self.lang)])
                item.setData(0, ACTION_ROLE, gid)
                groups[gid] = item
                self.tree.addTopLevelItem(item)
            tools = list(self.catalog.tools.values())
        else:
            tools = []
        names = {t.name for t in tools}
        p = self.store.load()
        other: QTreeWidgetItem | None = None
        for tool in tools:
            child = QTreeWidgetItem([self._title(tool.name)])
            child.setData(0, ACTION_ROLE, tool.name)
            child.setToolTip(0, f"{tool.name}\n{tool.subtitle(self.lang)}".strip())
            groups[tool.group].addChild(child)
        for action in sorted(set(p.actions) - names):
            if other is None:
                other = QTreeWidgetItem([tr("tg.perm.other")])
                self.tree.addTopLevelItem(other)
            child = QTreeWidgetItem([action])
            child.setData(0, ACTION_ROLE, action)
            other.addChild(child)

    def _children(self):
        for i in range(self.tree.topLevelItemCount()):
            group = self.tree.topLevelItem(i)
            for j in range(group.childCount()):
                yield group, group.child(j)

    def refresh(self) -> None:
        try:
            p = self.store.load()
        except Exception as e:  # noqa: BLE001
            show_note(self.note, error_text(e), False)
            return
        self._loading = True
        try:
            self.enabled.setChecked(p.enabled)
            self.full.setChecked(p.fullAccess)
            self.max_messages.setValue(p.maxMessages)
            tones = {"allow": "ok", "confirm": "warn", "deny": "danger"}
            glyphs = {"chats": "chat", "screen": "monitor", "messages": "search", "writing": "send",
                      "business": "folder", "media": "attach", "account": "person", "storage": "brain",
                      "groups": "chat", "organize": "folder", "people": "person", "news": "globe",
                      "bots": "bot", "stories": "play", "miniapps": "chip", "widgets": "monitors", "addons": "plus"}
            counts: dict[int, dict[str, int]] = {}
            for group, child in self._children():
                rule = p.rule(child.data(0, ACTION_ROLE))
                describe(child, badge=tr("rule." + rule), tone=tones[rule], trailing="down")
                c = counts.setdefault(id(group), {})
                c[rule] = c.get(rule, 0) + 1
            for i in range(self.tree.topLevelItemCount()):
                group = self.tree.topLevelItem(i)
                c = counts.get(id(group), {})
                summary = " · ".join(tr("tg.perm.count_" + r, n=c[r]) for r in RULES if c.get(r))
                describe(group, subtitle=summary, glyph=glyphs.get(group.data(0, ACTION_ROLE), "list"),
                         trailing="more_horizontal")
            self.blocked.clear()
            for chat in p.blockedChats:
                item = QTreeWidgetItem(self.blocked, [chat])
                describe(item, badge=tr("tg.perm.unblock"), tone="accent")
            self.blocked.setFixedHeight(min(3, len(p.blockedChats)) * 38 + 10)
            self.blocked.setVisible(bool(p.blockedChats))
        finally:
            self._loading = False

    def filter(self, text: str) -> None:
        needle = text.strip().casefold()
        groups = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        if needle and self._before_filter is None:
            self._before_filter = {i for i, group in enumerate(groups) if group.isExpanded()}
        any_hit = False
        for i, group in enumerate(groups):
            shown = False
            group_hit = needle in group.text(0).casefold()
            for j in range(group.childCount()):
                child = group.child(j)
                hit = group_hit or needle in child.text(0).casefold() or needle in str(child.data(0, ACTION_ROLE)).casefold()
                child.setHidden(not hit)
                shown |= hit
            group.setHidden(not shown)
            if needle:
                group.setExpanded(shown)
            elif self._before_filter is not None:
                group.setExpanded(i in self._before_filter)
            any_hit |= shown
        if not needle:
            self._before_filter = None
        self.tree.set_empty_text("" if any_hit else tr("tg.perm.no_results"))

    # --- edits ---
    def apply(self, *commands: list[str]) -> bool:
        """Apply CLI-style verbs (TelegramPermissions.applied); loosening asks first, tightening never asks."""
        if self._loading or not commands:
            return False
        try:
            current = self.store.load()
            new = current
            for args in commands:
                new = new.applied(args)
        except ValueError as e:
            show_note(self.note, str(e), False)
            self.refresh()
            return False
        if new.to_json() == current.to_json():
            return False
        if current.loosens(new) and not confirm(self, tr("loosen.confirm"), tr("btn.loosen"), danger=True):
            self.refresh()
            return False
        try:
            self.store.change(lambda cur: _apply_all(cur, commands))
        except Exception as e:  # noqa: BLE001 - e.g. the seal refuses while locked
            show_note(self.note, error_text(e), False)
            self.refresh()
            return False
        self.h.log("settings", "telegram permissions: " + "; ".join(" ".join(a) for a in commands))
        show_note(self.note, tr("ui.saved"), True)
        self.refresh()
        return True

    def rule_menu(self, item) -> None:
        actions = ([item.child(j).data(0, ACTION_ROLE) for j in range(item.childCount())
                    if not item.child(j).isHidden()] if item.childCount() else [item.data(0, ACTION_ROLE)])
        if not actions or not all(actions):
            return
        current = self.store.load()
        rules = {current.rule(name) for name in actions}
        menu = QMenu(self.tree)
        if item.childCount():
            menu.addSection(tr("tg.perm.for_actions", n=len(actions)))
        for rule in RULES:
            entry = menu.addAction(tr("rule." + rule))
            entry.setCheckable(True)
            entry.setChecked(rules == {rule})
            entry.triggered.connect(lambda _=False, r=rule: self.apply(*[["set", a, r] for a in actions]))
        self.tree.popup(item, menu)

    def block(self) -> None:
        chat = ask_text(self, tr("tg.perm.block"), tr("tg.perm.block_prompt"), ok=tr("tg.perm.block"))
        if chat and chat.strip():
            self.apply(["block", chat.strip()])

    def showEvent(self, e) -> None:  # noqa: N802 - the bot or the agent may have changed the rules meanwhile
        super().showEvent(e)
        self.refresh()


def _apply_all(p: Any, commands: tuple[list[str], ...]) -> Any:
    for args in commands:
        p = p.applied(args)
    return p


# ---------------------------------------------------------------------------------------------------------------------
# Activity


class ActivityTab(QWidget):
    def __init__(self, h: Harness, bridge: Bridge, activity: Any):
        super().__init__()
        self.h, self.bridge, self.activity = h, bridge, activity
        self.catalog = _catalog()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(hint(tr("tg.act.hint")))
        self.tree = SettingsList(tr("tg.tab.activity"))
        self.tree.actionRequested.connect(self.tree.show_detail)
        lay.addWidget(self.tree, 1)
        row = QHBoxLayout()
        self.count = QLabel()
        row.addWidget(self.count)
        row.addStretch()
        refresh = QPushButton(tr("ui.refresh"))
        refresh.clicked.connect(self.refresh)
        clear = QPushButton(tr("tg.act.clear"))
        clear.clicked.connect(self.clear)
        row.addWidget(refresh)
        row.addWidget(clear)
        lay.addLayout(row)
        try:
            activity.on_change(lambda _e: bridge.ui(lambda: self.refresh() if alive(self) else None))
        except Exception:  # noqa: BLE001
            pass
        self.refresh()

    def _title(self, action: str) -> str:
        if action == "bot_ignored":
            return tr("tg.act.bot_ignored")
        tool = self.catalog.get(action) if self.catalog is not None else None
        return tool.title(language()) if tool is not None else action

    def refresh(self) -> None:
        try:
            data = self.activity.read(300)
        except Exception as e:  # noqa: BLE001
            self.count.setText(error_text(e))
            return
        scroll = self.tree.verticalScrollBar().value()
        self.tree.clear()
        tones = {"done": "ok", "declined": "warn", "blocked": "danger", "failed": "danger"}
        for e in data.get("entries", []):
            title = self._title(e.get("action", ""))
            meta = " · ".join(filter(None, [local_time(e.get("date")), str(e.get("chat") or "")]))
            outcome = e.get("outcome") or "failed"
            status = tr("tg.outcome." + outcome)
            detail = "\n".join(str(part) for part in (meta, status, e.get("detail"), e.get("error")) if part)
            item = QTreeWidgetItem(self.tree, [title])
            describe(item, subtitle=meta, badge=status, tone=tones.get(outcome, "muted"), glyph="list")
            item.setToolTip(0, detail)
        self.tree.verticalScrollBar().setValue(scroll)
        self.tree.set_empty_text("" if self.tree.topLevelItemCount() else tr("tg.act.empty"))
        self.count.setText(tr("tg.act.count", n=data.get("total", 0)))

    def clear(self) -> None:
        if confirm(self, tr("tg.act.clear_confirm"), tr("tg.act.clear"), danger=True):
            self.activity.clear()
            self.refresh()


# ---------------------------------------------------------------------------------------------------------------------


class TelegramPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_title(tr("page.telegram")))
        tabs = SlidingTabs()
        account = h.components.get("telegram_account")
        store = h.components.get("telegram_permissions")
        activity = h.components.get("telegram_activity")
        tabs.addTab(AccountTab(h, bridge, account) if account is not None else _missing(), tr("tg.tab.account"))
        tabs.addTab(PermissionsTab(h, store) if store is not None else _missing(), tr("tg.tab.permissions"))
        tabs.addTab(ActivityTab(h, bridge, activity) if activity is not None else _missing(), tr("tg.tab.activity"))
        from .telegram_dialogues import TelegramDialogues

        tabs.addTab(TelegramDialogues(h, bridge), tr("tg.dialogues"))
        lay.addWidget(tabs, 1)


def _missing() -> QWidget:
    w = QWidget()
    lay = QVBoxLayout(w)
    lay.addWidget(QLabel(tr("area.unavailable")))
    lay.addStretch()
    return w


def build(h: Harness, bridge: Bridge) -> QWidget:
    if not any(h.components.get(k) is not None
               for k in ("telegram_account", "telegram_permissions", "telegram_activity")):
        return unavailable(tr("page.telegram"))
    return TelegramPage(h, bridge)
