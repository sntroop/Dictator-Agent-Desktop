"""Right-hand monitor drawer with a live editable view and the scheduler journal."""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from ..automation.monitor_data import records, stamp
from . import icons, theme
from .i18n import tr
from .menu_motion import SlideExposure, spring


def result_text(text):
    standard = {"Started watching.": "baseline", "No new messages.": "no_new", "NO_REPLY": "silent",
                "NOTHING": "silent", "Done.": "completed"}
    return tr("monitor." + standard[text]) if text in standard else text


def event_text(kind, text, extra):
    if kind == "tool":
        status = "started" if extra == "running" else extra
        label = tr("monitor." + status) if status in ("started", "completed", "failed") else status
        return " · ".join(filter(None, (text, label)))
    if kind == "telegram":
        known = {"read_messages", "get_messages", "press_button", "inspect_button"}
        action = tr("monitor." + text) if text in known else text
        return " · ".join(filter(None, (action, extra)))
    return tr("monitor." + kind)


def detail_html(m, c):
    parts = []

    def caption(text):
        parts.append(f'<div style="margin-top:9px; margin-bottom:3px; color:{c.muted}"><b>{escape(text)}</b></div>')

    def line(text):
        parts.append(escape(str(text)).replace("\n", "<br>") + "<br>")

    if m.preview:
        at, target, title, body, buttons = m.preview
        caption(tr("monitor.preview") + " · " + stamp(at))
        origin = escape(" · ".join(dict.fromkeys(t for t in (target, title) if t)))
        message = escape(body or tr("monitor.no_incoming")).replace("\n", "<br>")
        parts.append(f'<table width="100%" cellspacing="0" cellpadding="7"><tr><td bgcolor="{c.bubble_in}">'
                     f'<b style="color:{c.accent}">{origin}</b><br>{message}</td></tr></table>')
        for row in buttons:
            cells = "".join(f'<td bgcolor="{c.accent_soft}" align="center"><font color="{c.accent}">{escape(b)}</font>'
                            '</td>' for b in row)
            parts.append(f'<table width="100%" cellspacing="2" cellpadding="4"><tr>{cells}</tr></table>')
    if m.result:
        caption(tr("monitor.result"))
        line(result_text(m.result))
    if m.events:
        caption(tr("monitor.history"))
        for at, kind, text, extra in reversed(m.events):
            if kind == "result":
                continue
            description = event_text(kind, text, extra)
            line(stamp(at) + "　" + description)
    return "".join(parts)


class MonitorCard(QFrame):
    def __init__(self, expanded=False):
        super().__init__()
        self.setObjectName("MonitorCard")
        self.data = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(13, 10, 13, 10)
        lay.setSpacing(4)
        self.toggle = QPushButton(checkable=True, checked=expanded)
        self.toggle.setObjectName("MonitorToggle")
        self.toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        lay.addWidget(self.toggle)
        self.status = QLabel()
        self.timing = QLabel()
        self.details = QLabel(wordWrap=True, textFormat=Qt.TextFormat.RichText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for label in (self.status, self.timing, self.details):
            lay.addWidget(label)
        self.toggle.toggled.connect(self.render)

    def render(self):
        if not self.data:
            return
        m, c = self.data, theme.current()
        expanded = self.toggle.isChecked()
        self.toggle.setText(("▾  " if expanded else "▸  ") + self.fontMetrics().elidedText(
            m.title, Qt.TextElideMode.ElideRight, 255))
        self.toggle.setToolTip(m.title)
        self.toggle.setAccessibleName(m.title)
        color = {"running": c.ok, "error": c.danger, "offline": c.warn, "tg_offline": c.warn}.get(m.state, c.muted)
        self.status.setText(f'<span style="color:{color}">●　{tr("monitor." + m.state)}</span> &nbsp;·&nbsp; '
                            f'<span style="color:{c.muted}">{tr("monitor." + m.kind)}</span>')
        lines = [m.target] if m.target else []
        lines.append(tr("monitor.last") + "  " + stamp(m.last) if m.last else tr("monitor.never"))
        if m.state == "running":
            started = next((at for at, kind, _, _ in reversed(m.events) if kind == "start"), None)
            if started:
                lines.append(tr("monitor.start") + "  " + stamp(started))
        elif m.next and m.state != "paused":
            lines.append(tr("monitor.next") + "  " + stamp(m.next))
        self.timing.setTextFormat(Qt.TextFormat.PlainText)
        self.timing.setWordWrap(True)
        self.timing.setText("\n".join(lines))
        self.timing.setStyleSheet(f"color:{c.muted}; font-size:12px;")
        body = detail_html(m, c) if expanded else ""
        self.details.setVisible(bool(body))
        if self.details.text() != body:
            self.details.setText(body)


class ConversationStage(QWidget):
    """Clip the navigation as the inspector slides in on smaller windows."""

    def __init__(self, splitter):
        super().__init__()
        self.splitter = splitter
        splitter.setParent(self)
        self.reveal = self.offset = 0
        self.moving_views = []

    def begin_motion(self):
        from .chatview import MessageView

        for view in self.findChildren(MessageView):
            if view.isVisible() and view not in self.moving_views:
                view.freeze_layout()
                self.moving_views.append(view)

    def end_motion(self):
        views, self.moving_views = self.moving_views, []
        for view in views:
            if isValid(view):
                view.thaw_layout()

    def place(self, reveal, offset):
        self.reveal, self.offset = reveal, offset
        self.splitter.setGeometry(-offset, 0, max(1, self.width() - reveal + offset), self.height())

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self.place(self.reveal, self.offset)


class MonitorPanel(QFrame):
    def __init__(self, harness, parent, navigation, stage):
        super().__init__(parent)
        self.harness = harness
        self.setObjectName("MonitorPanel")
        self.opened = False
        self.navigation = navigation
        self.stage = stage
        self.progress = 0.0
        self.dashboard = None
        self.sidebar = None
        self.before_dashboard = None
        hub = harness.components.get("automation")
        self.dashboard_store = hub.dashboard if hub else None
        self.dashboard_seen = self.dashboard_store.changes if hub else 0
        self.sidebar_seen = self.dashboard_store.sidebar.changes if hub else 0
        self.trigger = None
        self.cards = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 10)
        self.chrome = QWidget()
        chrome = QVBoxLayout(self.chrome)
        chrome.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.chrome)
        self.exposure = None
        header = QHBoxLayout()
        self.title = QLabel(tr("monitor.title"))
        self.title.setStyleSheet("font-size:15px; font-weight:600;")
        self.title.setMinimumHeight(38)
        header.addWidget(self.title)
        header.addStretch()
        self.view_btn = QPushButton(tr("dashboard.view"))
        self.view_btn.setVisible(self.dashboard_store is not None)
        self.view_btn.clicked.connect(self.show_dashboard)
        header.addWidget(self.view_btn)
        self.close_btn = QToolButton()
        self.close_btn.setAccessibleName(tr("monitor.close"))
        self.close_btn.setToolTip(tr("monitor.close"))
        self.close_btn.clicked.connect(self.dismiss)
        header.addWidget(self.close_btn)
        chrome.addLayout(header)
        modes = QHBoxLayout()
        self.tabs = QTabBar()
        self.tabs.setObjectName("MonitorModes")
        self.tabs.setDrawBase(False)
        self.tabs.addTab(tr("monitor.panel"))
        self.tabs.addTab(tr("monitor.log"))
        modes.addWidget(self.tabs)
        modes.addStretch()
        self.edit = QPushButton("HTML")
        self.edit.setAccessibleName(tr("dashboard.code"))
        self.edit.setToolTip(tr("dashboard.code"))
        self.edit.clicked.connect(lambda: self.sidebar.edit_source())
        modes.addWidget(self.edit)
        chrome.addLayout(modes)
        self.tabs.setVisible(self.dashboard_store is not None)
        self.scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lay.addWidget(self.scroll)
        content = QWidget()
        self.list = QVBoxLayout(content)
        self.list.setContentsMargins(0, 5, 0, 0)
        self.list.setSpacing(9)
        self.empty = QLabel(tr("monitor.empty"), wordWrap=True)
        self.list.addWidget(self.empty)
        self.list.addStretch()
        self.scroll.setWidget(content)
        self.tabs.currentChanged.connect(self.select_mode)
        self.select_mode()
        self.timer = QTimer(self, interval=750)
        self.timer.timeout.connect(self.refresh)
        self.animation = QVariantAnimation(self, startValue=0.0, endValue=1.0)
        self.animation.valueChanged.connect(self._advance_slide)
        self.animation.finished.connect(self._settled)
        QShortcut(QKeySequence("Esc"), self, activated=self.dismiss, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        theme.on_change(self, self.apply_theme)
        self.apply_theme(theme.current())
        self.hide()

    def apply_theme(self, c):
        self.close_btn.setIcon(icons.icon("close", c.muted, 18))
        self.setStyleSheet(f"""
            QFrame#MonitorPanel {{background:{c.page}; border-left:1px solid {c.divider};}}
            QTabBar#MonitorModes {{background:{c.input_bg}; border-radius:9px;}}
            QTabBar#MonitorModes::tab {{color:{c.muted}; background:transparent; padding:4px 10px;
                                        margin:2px; border:0; border-radius:7px;}}
            QTabBar#MonitorModes::tab:selected {{color:{c.text}; background:{c.card};}}
            QFrame#MonitorCard {{background:{c.card}; border:1px solid {c.divider}; border-radius:14px;}}
            QPushButton#MonitorToggle {{background:transparent; color:{c.text}; border:0; text-align:left;
                                        font-size:15px; font-weight:650; padding:4px 0;}}
            QPushButton#MonitorToggle:hover {{color:{c.accent};}}
            QScrollArea, QScrollArea > QWidget > QWidget {{background:{c.page};}}
        """)
        for card in self.cards.values():
            card.render()

    def select_mode(self, _index=None, *, refresh=True):
        custom = self.dashboard_store is not None and self.tabs.currentIndex() == 0
        if self.opened and custom and self.sidebar is None and self.progress >= 1:
            from .dashboard_view import DashboardView

            self.sidebar = DashboardView(self.harness, self, surface="sidebar")
            self.layout().addWidget(self.sidebar, 1)
        self.edit.setVisible(custom)
        self.scroll.setVisible(not custom or self.sidebar is None)
        if self.sidebar is not None:
            self.sidebar.setVisible(custom)
        if self.opened and refresh:
            self.refresh()

    def refresh(self):
        rows = records(self.harness)
        self.empty.setVisible(not rows)
        if self.dashboard and self.dashboard.isVisible():
            self.dashboard.refresh(rows)
        if self.sidebar and self.sidebar.isVisible():
            self.sidebar.refresh(rows)
        if self.scroll.isHidden():
            return
        keys = {m.key for m in rows}
        for key in self.cards.keys() - keys:
            self.cards.pop(key).deleteLater()
        for m in rows:
            card = self.cards.get(m.key)
            if card is None:
                card = MonitorCard(expanded=not self.cards)
                self.cards[m.key] = card
                self.list.insertWidget(self.list.count() - 1, card)
            if card.data != m:
                card.data = m
                card.render()

    def show_dashboard(self):
        if self.dashboard_store is None:
            return
        if self.before_dashboard is None:
            self.before_dashboard = self.tabs.currentIndex()
            self.tabs.setCurrentIndex(1)
        if not self.opened:
            self.toggle(self.trigger)
        if self.dashboard is None:
            from .dashboard_view import DashboardView

            self.dashboard = DashboardView(self.harness, self.parentWidget(), self.close_dashboard)
        self.dashboard.show()
        self.dashboard.raise_()
        self.raise_()
        self.align()
        self.dashboard.refresh()
        self.dashboard_seen = self.dashboard_store.changes

    def check_dashboard_edit(self):
        if self.dashboard_store and self.dashboard_seen != self.dashboard_store.changes:
            self.show_dashboard()
        if self.dashboard_store and self.sidebar_seen != self.dashboard_store.sidebar.changes:
            self.sidebar_seen = self.dashboard_store.sidebar.changes
            if self.dashboard:
                self.dashboard.hide()
            self.before_dashboard = None
            self.tabs.setCurrentIndex(0)
            if not self.opened:
                self.toggle(self.trigger)
            self.refresh()

    def close_dashboard(self):
        if self.dashboard:
            self.dashboard.hide()
        self.dismiss()

    def _advance_slide(self, t):
        position, speed = spring(t)
        if self.exposure is not None:
            self.exposure.advance(speed * abs(self._distance))
        self._frame(self._origin + self._distance * position)

    def _frame(self, value):
        self.progress = float(value)
        self.align()

    def _geometry(self, progress):
        parent = self.parentWidget()
        width = min(352, max(275, parent.width() // 3))
        reveal = round(width * progress)
        # Slide navigation out of view only as the conversation runs short of space.
        nav = self.navigation.width()
        shortage = max(0, 540 - (parent.width() - nav - width))
        offset = round(nav * min(1.0, shortage / 120) * progress)
        return width, reveal, offset

    def align(self):
        parent = self.parentWidget()
        width, reveal, offset = self._geometry(self.progress)
        self.stage.place(reveal, offset)
        self.setGeometry(parent.width() - reveal, 0, width, parent.height())
        if self.dashboard and self.dashboard.isVisible():
            self.dashboard.setGeometry(0, 0, max(1, parent.width() - reveal), parent.height())

    def toggle(self, trigger):
        if self.opened:
            self.dismiss()
            return
        self.trigger = trigger
        self.animation.stop()
        self.align()
        self.opened = True
        self.select_mode(refresh=self.isVisible())
        self.show()
        self.timer.start()
        self.raise_()
        self.close_btn.setFocus()
        self.slide()

    def dismiss(self):
        if self.dashboard_store:
            self.dashboard_seen = self.dashboard_store.changes
        if self.dashboard:
            self.dashboard.hide()
        self.opened = False
        if self.before_dashboard is not None:
            self.tabs.setCurrentIndex(self.before_dashboard)
            self.before_dashboard = None
        self.timer.stop()
        self.slide()

    def hideEvent(self, e) -> None:  # noqa: N802
        self.timer.stop()
        super().hideEvent(e)

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if self.opened:
            self.refresh()

    def slide(self):
        self.animation.stop()
        target = float(self.opened)
        if theme.reduced_motion() or self.progress == target:
            self._frame(target)
            self._settled()
            return
        self.stage.begin_motion()
        if self.exposure is None:
            self.exposure = SlideExposure(self.chrome)
            self.chrome.setGraphicsEffect(self.exposure)
        self._origin, self._distance = self.progress, target - self.progress
        self.animation.setDuration(max(80, round(260 * abs(self._distance))))
        self.animation.start()

    def _release_layout(self):
        if self.animation.state() != self.animation.State.Running:
            self.stage.end_motion()

    def _settled(self):
        self.chrome.setGraphicsEffect(None)
        self.exposure = None
        self.align()
        # Let the terminal animation frame paint before rewrapping older messages.
        QTimer.singleShot(16, self, self._release_layout)

        if self.opened:
            self.select_mode(refresh=self.sidebar is None and self.tabs.currentIndex() == 0)
        else:
            self.hide()
            if self.trigger and isValid(self.trigger) and self.trigger.isVisible():
                self.trigger.setFocus()
