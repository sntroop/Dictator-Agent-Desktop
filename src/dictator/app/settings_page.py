"""Every setting in one place (☰ → Settings), and the step-by-step setup guide of the first run.

The chat list keeps only conversations, scheduled tasks and the activity log; the settings live here:
- `SettingsArea` is a stack in the right pane: the settings home (the agent's status, the setup checklist and the
  setting groups) and one page per section, opened from a row and left with the back arrow.
- The setup guide walks through the sections in order — welcome, model, agent computer, Telegram, bot, dictation,
  done — with a stepper above the page and Back / Skip / Next under it. It opens by itself on the very first run and
  from the "Setup guide" row any time later.
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.harness import Harness, Status
from ..core.jsonstore import JsonStore
from . import icons, theme
from .bridge import Bridge
from .chatview import recolor, tool_button
from .i18n import language, tr
from .keys import model_connected
from .logo import LogoBadge
from .motion import Switch
from .window import PAGE_LOOK, RUNNING, Avatar, ElidedLabel, SettingsShell, alive, card, muted_label

# the guide's sections, in order; the first two are needed before the agent can work, the rest are optional
GUIDE = ("model", "agent", "telegram", "bot", "dictation")
OPTIONAL = {"telegram", "bot", "dictation"}
GROUPS = (
    ("settings.group.agent", ("model", "agent", "memory", "skills", "secrets")),
    ("settings.group.connections", ("telegram", "bot", "calendar", "phone")),
    ("settings.group.computer", ("dictation", "windows")),
)
SECTIONS = ("model", "agent", "memory", "skills", "secrets", "telegram", "bot", "calendar", "phone", "dictation", "windows", "appearance", "about")
UI_STATE = "app-ui.json"


# --------------------------------------------------------------------------------------------------------------------
# what is set up already


def step_done(h: Harness, key: str) -> bool:
    """Whether a guide step is done (a broken area counts as not done, never as an error)."""
    try:
        if key == "model":
            return model_connected(h)
        if key == "agent":
            return h.status.phase == "ready"
        if key == "telegram":
            return bool(h.telegram and h.telegram.connected)
        if key == "bot":
            bot = h.components.get("bot")
            return bool(bot and (bot.identity() or {}).get("paired"))
        if key == "dictation":
            svc = h.components.get("dictation")
            return bool(svc is not None and getattr(svc.settings, "enabled", False))
    except Exception:  # noqa: BLE001 - a broken area must not break the settings
        return False
    return False


def _state(h: Harness) -> JsonStore:
    return JsonStore(h.paths.state_file(UI_STATE), dict)


def guide_finished(h: Harness) -> bool:
    try:
        value = _state(h).value
        return bool(isinstance(value, dict) and value.get("setupGuideDone"))
    except Exception:  # noqa: BLE001
        return False


def needs_guide(h: Harness) -> bool:
    """The first run: the guide was never closed and no model is set up yet (existing setups are left alone)."""
    return not guide_finished(h) and not step_done(h, "model")


def finish_guide(h: Harness) -> None:
    def put(value):
        value = value if isinstance(value, dict) else {}
        value["setupGuideDone"] = True
        return value

    try:
        _state(h).update(put)
    except Exception as e:  # noqa: BLE001 - not remembering only means the guide may show once more
        h.log("ui", f"could not save the setup guide state: {e}")


# --------------------------------------------------------------------------------------------------------------------
# widgets


class SettingsRow(QFrame):
    """One settings row: a round icon, a title with a live subtitle, an optional value or switch, and a chevron.
    The whole row is the click target; Enter or Space opens it from the keyboard."""

    clicked = Signal()

    def __init__(self, key: str, title: str, glyph: str = "", color: str = "", switch: bool = False):
        super().__init__()
        self.key = key
        self.setObjectName("SettingsRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMinimumHeight(42)
        look = PAGE_LOOK.get(key, ("blue", "info"))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 3, 10, 3)
        lay.setSpacing(10)
        self.avatar = Avatar(color or look[0], glyph or look[1], "", 28, tile=True)
        lay.addWidget(self.avatar)
        col = QVBoxLayout()
        col.setSpacing(1)
        col.addStretch()
        self.title = ElidedLabel(title)
        self.title.setObjectName("RowTitle")
        self.subtitle = ElidedLabel()
        self.subtitle.setObjectName("Muted")
        self.subtitle.setVisible(False)
        col.addWidget(self.title)
        col.addWidget(self.subtitle)
        col.addStretch()
        lay.addLayout(col, 1)
        self.value = QLabel()
        self.value.setObjectName("Muted")
        self.value.setVisible(False)
        lay.addWidget(self.value)
        self.switch: QCheckBox | None = None
        if switch:
            self.switch = Switch()
            self.switch.setFocusPolicy(Qt.FocusPolicy.NoFocus)     # the row takes the focus and toggles it
            lay.addWidget(self.switch)
        else:
            self.chevron = QLabel("›")
            self.chevron.setObjectName("Chevron")
            lay.addWidget(self.chevron)
        theme.on_change(self, lambda _c: alive(self) and self._restyle())
        self._restyle()

    def _restyle(self) -> None:
        c = theme.current()
        self.setStyleSheet(
            f"#SettingsRow {{ border-radius: 10px; border: 2px solid transparent; }}"
            f"#SettingsRow:hover {{ background: {c.hover}; }}"
            f"#SettingsRow[focusVisible=\"true\"] {{ border-color: {c.accent}; }}"
            f"#RowTitle {{ font-size: 13px; font-weight: 500; }}"
            f"#Chevron {{ color: {c.muted}; font-size: 17pt; padding-bottom: 3px; }}")

    def set_subtitle(self, text: str, alert: bool = False) -> None:
        if self.subtitle.full_text() != text:
            self.subtitle.setText(text)
        self.subtitle.setVisible(bool(text))
        if self.subtitle.property("alert") != alert:
            self.subtitle.setStyleSheet(f"color: {theme.current().danger};" if alert else "")
            self.subtitle.setProperty("alert", alert)

    def set_value(self, text: str) -> None:
        self.value.setText(text)
        self.value.setVisible(bool(text))

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        if e.button() == Qt.MouseButton.LeftButton and self.rect().contains(e.position().toPoint()):
            self._activate()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._activate()
        else:
            super().keyPressEvent(e)

    def _activate(self) -> None:
        if self.switch is not None:
            self.switch.toggle()
        self.clicked.emit()


class CheckRow(QPushButton):
    """A setup-checklist row: a check (done) or an empty circle, and the step; a click opens the step's page."""

    def __init__(self, text: str):
        super().__init__()
        self.setObjectName("CheckRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(40)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(10)
        self.mark = QLabel()
        self.text_lbl = QLabel(text)
        lay.addWidget(self.mark)
        lay.addWidget(self.text_lbl, 1)
        self.done = False
        self._look: tuple | None = None

    def set_done(self, done: bool) -> None:
        c = theme.current()
        self.done = done
        dpr = self.devicePixelRatioF() or 1.0
        look = (done, dpr, c.ok, c.accent, c.muted, c.text, c.hover)
        if look == self._look:              # called every 3 s: a style sheet set again re-polishes the whole row
            return
        self._look = look
        self.mark.setPixmap(icons.pixmap("check" if done else "plus", c.ok if done else c.accent, 20, dpr))
        self.text_lbl.setStyleSheet(f"color: {c.muted if done else c.text}; background: transparent;")
        self.setStyleSheet("QPushButton#CheckRow { text-align: left; padding: 0; border-radius: 8px; "
                           "background: transparent; min-height: 40px; }"
                           f"QPushButton#CheckRow:hover {{ background: {c.hover}; }}")


class Stepper(QWidget):
    """The guide's progress: numbered circles joined by a line (done = green check, current = accent);
    a click on a step jumps to it."""

    picked = Signal(int)

    def __init__(self, labels: list[str]):
        super().__init__()
        self.labels = labels
        self.current = 0
        self.done: list[bool] = [False] * len(labels)
        self.setMinimumHeight(56)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.on_change(self, lambda _c: alive(self) and self.update())

    def set_state(self, current: int, done: list[bool]) -> None:
        if (current, done) != (self.current, self.done):
            self.current, self.done = current, list(done)
            self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(80 * len(self.labels), 56)

    def _slot(self) -> float:
        return self.width() / max(1, len(self.labels))

    def paintEvent(self, _e: QPaintEvent) -> None:  # noqa: N802
        c = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        slot, r = self._slot(), 13.0
        cy = 16.0
        for i in range(len(self.labels) - 1):            # the line under the circles
            x1, x2 = slot * (i + 0.5) + r + 3, slot * (i + 1.5) - r - 3
            p.setPen(QColor(c.ok if self.done[i] else c.divider))
            p.drawLine(int(x1), int(cy), int(x2), int(cy))
        nf = theme.font(9, QFont.Weight.DemiBold)
        lf = theme.font(8.5)
        for i, label in enumerate(self.labels):
            cx = slot * (i + 0.5)
            circle = QRectF(cx - r, cy - r, 2 * r, 2 * r)
            if self.done[i] and i != self.current:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(c.ok))
                p.drawEllipse(circle)
                icons.paint(p, "check", "#ffffff", circle.adjusted(5, 5, -5, -5))
            elif i == self.current:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(c.accent))
                p.drawEllipse(circle)
                p.setFont(nf)
                p.setPen(QColor("#ffffff"))
                p.drawText(circle, Qt.AlignmentFlag.AlignCenter, str(i + 1))
            else:
                p.setPen(QColor(c.muted))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(circle.adjusted(1, 1, -1, -1))
                p.setFont(nf)
                p.drawText(circle, Qt.AlignmentFlag.AlignCenter, str(i + 1))
            p.setFont(lf)
            p.setPen(QColor(c.text if i == self.current else c.muted))
            text = QFontMetrics(lf).elidedText(label, Qt.TextElideMode.ElideRight, int(slot - 6))
            p.drawText(QRectF(cx - slot / 2, cy + r + 4, slot, 18), Qt.AlignmentFlag.AlignHCenter, text)
        p.end()

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        i = int(e.position().x() // self._slot())
        if 0 <= i < len(self.labels):
            self.picked.emit(i)


# --------------------------------------------------------------------------------------------------------------------
# the settings home


class SettingsHome(QWidget):
    """The agent's status card, the setup checklist (while something is left) and the setting groups."""

    def __init__(self, area: SettingsArea, h: Harness, bridge: Bridge):
        super().__init__()
        self.area, self.h, self.bridge = area, h, bridge
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        # status
        head, hl = card()
        top = QHBoxLayout()
        top.addStretch()
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(LogoBadge(64), 0, Qt.AlignmentFlag.AlignCenter)
        name = QLabel(tr("app.name"))
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name.setObjectName("BigTitle")
        col.addWidget(name)
        self.state = QLabel()
        self.state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(self.state)
        col.addStretch()
        top.addLayout(col)
        top.addStretch()
        hl.addLayout(top)
        self.detail = muted_label()
        self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        hl.addWidget(self.detail)
        row = QHBoxLayout()
        row.addStretch()
        self.start_btn = theme.mark(QPushButton(tr("btn.start")), primary=True)
        self.stop_btn = QPushButton(tr("btn.stop"))
        self.restart_btn = QPushButton(tr("btn.restart"))
        for b, action in ((self.start_btn, "start"), (self.stop_btn, "stop"), (self.restart_btn, "restart")):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, a=action: self._runtime(a))
            row.addWidget(b)
        row.addStretch()
        hl.addSpacing(6)
        hl.addLayout(row)
        lay.addWidget(head)
        # setup checklist
        self.setup_box, sl = card(tr("settings.setup.title"))
        self.progress = muted_label()
        sl.addWidget(self.progress)
        self.checks: dict[str, CheckRow] = {}
        for key in GUIDE:
            text = tr(f"home.step.{key}")
            check = CheckRow(text)
            check.clicked.connect(lambda _=False, k=key: area.open(k))
            sl.addWidget(check)
            self.checks[key] = check
        guide_row = QHBoxLayout()
        guide_row.addStretch()
        self.guide_btn = theme.mark(QPushButton(tr("settings.setup.open")), primary=True)
        self.guide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.guide_btn.clicked.connect(lambda: area.start_guide())
        guide_row.addWidget(self.guide_btn)
        sl.addSpacing(4)
        sl.addLayout(guide_row)
        lay.addWidget(self.setup_box)
        # groups
        self.rows: dict[str, SettingsRow] = {}
        for title_key, keys in GROUPS:
            box, bl = card(tr(title_key))
            bl.setSpacing(0)
            for key in keys:
                row_w = SettingsRow(key, tr(f"page.{key}"))
                row_w.clicked.connect(lambda k=key: area.open(k))
                bl.addWidget(row_w)
                self.rows[key] = row_w
            lay.addWidget(box)
        box, bl = card(tr("settings.group.app"))
        bl.setSpacing(0)
        appearance = SettingsRow("appearance", tr("page.appearance"))
        appearance.clicked.connect(lambda: area.open("appearance"))
        bl.addWidget(appearance)
        self.rows["appearance"] = appearance
        self.lang_row = SettingsRow("language", tr("menu.language"), "globe", "green")
        self.lang_row.clicked.connect(lambda: area.window.language_menu(self.lang_row))
        bl.addWidget(self.lang_row)
        self.night_row = SettingsRow("night", tr("menu.night"), "moon", "violet", switch=True)
        self.night_row.switch.setChecked(theme.current().night)
        self.night_row.switch.toggled.connect(area.window.set_night)
        bl.addWidget(self.night_row)
        self.night_row.setVisible(theme.current() is not theme.MAC)
        self.guide_row = SettingsRow("guide", tr("settings.setup.open"), "list", "cyan")
        self.guide_row.set_subtitle(tr("settings.setup.sub"))
        self.guide_row.clicked.connect(lambda: area.start_guide())
        bl.addWidget(self.guide_row)
        about = SettingsRow("about", tr("page.about"))
        about.clicked.connect(lambda: area.open("about"))
        bl.addWidget(about)
        self.rows["about"] = about
        lay.addWidget(box)
        lay.addStretch()
        bridge.status_changed.connect(lambda st: alive(self) and self.show_status(st))
        theme.on_change(self, lambda _c: alive(self) and self._themed())
        self.show_status(h.status)

    def _themed(self) -> None:
        self.night_row.setVisible(theme.current() is not theme.MAC)
        self.night_row.switch.blockSignals(True)
        self.night_row.switch.setChecked(theme.current().night)
        self.night_row.switch.blockSignals(False)
        self.show_status(self.h.status)

    def show_status(self, st: Status) -> None:
        c = theme.current()
        color = c.ok if st.phase == "ready" else c.danger if st.phase == "failed" else c.muted
        self.state.setText(f"<span style='color:{color}; font-weight:600'>{tr('phase.' + st.phase)}</span>")
        self.detail.setText(st.detail or "")
        self.detail.setVisible(bool(st.detail))
        running = st.phase in RUNNING
        has_runtime = self.h.components.get("runtime") is not None
        self.start_btn.setEnabled(has_runtime and not running)
        self.stop_btn.setEnabled(has_runtime and running)
        self.restart_btn.setEnabled(has_runtime and (running or st.phase == "failed"))
        self.refresh_checks()

    def refresh_checks(self) -> None:
        done = {key: step_done(self.h, key) for key in GUIDE}
        for key, check in self.checks.items():
            check.set_done(done[key])
        n = sum(done.values())
        self.progress.setText(tr("settings.setup.progress", done=n, total=len(GUIDE)))
        required_left = any(not done[k] for k in GUIDE if k not in OPTIONAL)
        self.setup_box.setVisible(required_left or not guide_finished(self.h))
        self.lang_row.set_value(tr("lang." + language()))

    def _runtime(self, action: str) -> None:
        rt = self.h.components.get("runtime")
        if rt is not None:
            self.bridge.run_async(getattr(rt, action)())


# --------------------------------------------------------------------------------------------------------------------
# the setup guide


class WelcomePage(QWidget):
    """Step 0: what Dictator is, the steps ahead, and the interface language."""

    def __init__(self, area: SettingsArea):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        box, bl = card()
        av = LogoBadge(72)
        bl.addWidget(av, 0, Qt.AlignmentFlag.AlignHCenter)
        bl.addSpacing(6)
        title = QLabel(tr("guide.welcome.title"))
        title.setObjectName("BigTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        title.setWordWrap(True)
        bl.addWidget(title)
        text = muted_label(tr("guide.welcome.text"))
        text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        bl.addWidget(text)
        bl.addSpacing(10)
        for i, key in enumerate(GUIDE, start=1):
            line = QHBoxLayout()
            line.setSpacing(12)
            num = QLabel(str(i))
            num.setObjectName("StepNum")
            num.setFixedSize(26, 26)
            num.setAlignment(Qt.AlignmentFlag.AlignCenter)
            line.addWidget(num, 0, Qt.AlignmentFlag.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(0)
            name = QLabel(tr(f"page.{key}") + (f"  ·  {tr('guide.optional')}" if key in OPTIONAL else ""))
            name.setStyleSheet("font-weight: 600;")
            col.addWidget(name)
            col.addWidget(muted_label(tr(f"guide.what.{key}")))
            line.addLayout(col, 1)
            bl.addLayout(line)
            bl.addSpacing(4)
        lay.addWidget(box)
        lang_box, ll = card(tr("guide.welcome.language"))
        row = QHBoxLayout()
        row.setSpacing(28)
        self.lang_buttons: dict[str, QRadioButton] = {}
        for code in ("uz", "en", "ru"):
            rb = QRadioButton(tr("lang." + code))
            rb.setChecked(code == language())
            rb.toggled.connect(lambda on, c=code: on and area.window.set_language(c))
            row.addWidget(rb)
            self.lang_buttons[code] = rb
        row.addStretch()
        ll.addLayout(row)
        lay.addWidget(lang_box)
        lay.addStretch()
        theme.on_change(self, lambda _c: alive(self) and self._restyle())
        self._restyle()

    def _restyle(self) -> None:
        c = theme.current()
        self.setStyleSheet(f"#StepNum {{ background: {c.accent_soft}; color: {c.accent}; border-radius: 13px; "
                           "font-weight: 600; }")


class DonePage(QWidget):
    """The last step: what is ready, what was skipped (it stays in Settings), and the way to the chat."""

    def __init__(self, h: Harness):
        super().__init__()
        self.h = h
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        box, bl = card()
        self.avatar = Avatar("green", "check", "", 72)
        bl.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignHCenter)
        bl.addSpacing(6)
        self.title = QLabel()
        self.title.setObjectName("BigTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.title.setWordWrap(True)
        bl.addWidget(self.title)
        self.text = muted_label()
        self.text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        bl.addWidget(self.text)
        bl.addSpacing(8)
        self.items: dict[str, CheckRow] = {}
        for key in GUIDE:
            item = CheckRow(tr(f"page.{key}"))
            item.setEnabled(False)
            bl.addWidget(item)
            self.items[key] = item
        lay.addWidget(box)
        lay.addStretch()

    def refresh(self) -> None:
        done = {key: step_done(self.h, key) for key in GUIDE}
        for key, item in self.items.items():
            item.set_done(done[key])
        ready = all(done[k] for k in GUIDE if k not in OPTIONAL)
        self.title.setText(tr("guide.done.title" if ready else "guide.done.almost"))
        left = [tr(f"page.{k}") for k in GUIDE if not done[k]]
        text = tr("guide.done.text")
        if left:
            text += "\n\n" + tr("guide.done.pending", items=", ".join(left))
        self.text.setText(text)
        self.avatar.set_look("green" if ready else "orange", "")
        self.avatar.glyph = "check" if ready else "info"
        self.avatar.update()


class GuideBars:
    """The guide's header (step caption, stepper, why this step matters) and footer (Back / Skip / Next).
    One pair is moved into the page of the current step."""

    def __init__(self, area: SettingsArea, h: Harness):
        self.area, self.h = area, h
        self.head = QFrame()
        self.head.setObjectName("GuideHead")
        hl = QVBoxLayout(self.head)
        hl.setContentsMargins(18, 10, 10, 12)
        hl.setSpacing(6)
        top = QHBoxLayout()
        self.caption = QLabel()
        self.caption.setObjectName("Caption")
        top.addWidget(self.caption, 1)
        self.close_btn = tool_button("close", tr("guide.close"), 20, 34)
        self.close_btn.clicked.connect(area.close_guide)
        top.addWidget(self.close_btn)
        hl.addLayout(top)
        self.stepper = Stepper([tr(f"guide.short.{k}") for k in GUIDE])
        self.stepper.picked.connect(lambda i: area.guide_go(i + 1))
        hl.addWidget(self.stepper)
        self.why = QLabel()
        self.why.setWordWrap(True)
        self.why.setContentsMargins(0, 0, 8, 0)
        hl.addWidget(self.why)
        status = QHBoxLayout()
        self.status = muted_label()
        status.addWidget(self.status, 1)
        self.start_btn = theme.mark(QPushButton(tr("btn.start")), primary=True)
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self._start_agent)
        status.addWidget(self.start_btn)
        self.status_row = QWidget()
        self.status_row.setLayout(status)
        status.setContentsMargins(0, 0, 8, 0)
        hl.addWidget(self.status_row)
        self.foot = QFrame()
        self.foot.setObjectName("GuideFoot")
        fl = QHBoxLayout(self.foot)
        fl.setContentsMargins(16, 10, 16, 10)
        self.back_btn = QPushButton(tr("guide.back"))
        self.skip_btn = QPushButton(tr("guide.skip"))
        self.next_btn = theme.mark(QPushButton(tr("guide.next")), primary=True)
        for b in (self.back_btn, self.skip_btn, self.next_btn):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_btn.clicked.connect(lambda: area.guide_go(area.guide_step - 1))
        self.skip_btn.clicked.connect(self._skip)
        self.next_btn.clicked.connect(self._next)
        fl.addWidget(self.back_btn)
        fl.addStretch()
        fl.addWidget(self.skip_btn)
        fl.addWidget(self.next_btn)
        theme.on_change(self.head, lambda _c: alive(self.head) and self.restyle())
        self.restyle()

    def restyle(self) -> None:
        c = theme.current()
        self.head.setStyleSheet(f"#GuideHead {{ background: {c.window}; border-bottom: 1px solid {c.divider}; }}")
        self.foot.setStyleSheet(f"#GuideFoot {{ background: {c.window}; border-top: 1px solid {c.divider}; }}")
        recolor(self.close_btn)

    def show_step(self, step: int) -> None:
        """Fill both bars for step `step` (0 = welcome, 1..len(GUIDE) = sections, last = done)."""
        last = len(GUIDE) + 1
        key = GUIDE[step - 1] if 1 <= step <= len(GUIDE) else ""
        done = [step_done(self.h, k) for k in GUIDE]
        self.stepper.setVisible(step > 0)
        self.stepper.set_state(step - 1 if key else (len(GUIDE) if step == last else -1), done)
        if key:
            self.caption.setText(tr("guide.step", n=step, total=len(GUIDE)) + " · " + tr(f"page.{key}")
                                 + (f" ({tr('guide.optional')})" if key in OPTIONAL else ""))
            self.why.setText(tr(f"guide.why.{key}"))
        else:
            n = sum(done)
            self.caption.setText(tr("settings.setup.progress", done=n, total=len(GUIDE)))
            self.why.setText("")
        self.why.setVisible(bool(key))
        self.status_row.setVisible(key == "agent")
        if key == "agent":
            st = self.h.status
            self.status.setText(f"{tr('phase.' + st.phase)}" + (f" — {st.detail}" if st.detail else ""))
            can_start = (self.h.components.get("runtime") is not None and st.phase in ("stopped", "failed")
                         and step_done(self.h, "model"))
            self.start_btn.setVisible(can_start)
        self.back_btn.setVisible(step > 0)
        if step == 0:
            self.skip_btn.setText(tr("guide.later"))
            self.skip_btn.setVisible(True)
            self.next_btn.setText(tr("guide.start"))
            self.next_btn.setVisible(True)
        elif step == last:
            self.skip_btn.setVisible(False)
            self.next_btn.setText(tr("guide.finish"))
            self.next_btn.setVisible(True)
        else:
            ok = step_done(self.h, key)
            self.skip_btn.setText(tr("guide.skip"))
            self.skip_btn.setVisible(not ok)
            self.next_btn.setText(tr("guide.next"))
            self.next_btn.setVisible(ok)

    def _skip(self) -> None:
        if self.area.guide_step == 0:
            self.area.close_guide()
        else:
            self.area.guide_go(self.area.guide_step + 1)

    def _next(self) -> None:
        if self.area.guide_step == len(GUIDE) + 1:
            self.area.close_guide(open_chat=True)
        else:
            self.area.guide_go(self.area.guide_step + 1)

    def _start_agent(self) -> None:
        rt = self.h.components.get("runtime")
        if rt is not None:
            self.area.window.bridge.run_async(rt.start())


# --------------------------------------------------------------------------------------------------------------------
# the area


class SettingsArea(QStackedWidget):
    """The right pane while Settings is open: the home, one page per section, and the guide's pages."""

    def __init__(self, window, h: Harness, bridge: Bridge, sections: list[tuple[str, str, QWidget]]):
        super().__init__()
        self.window, self.h = window, h
        self.home_page = SettingsHome(self, h, bridge)
        self.home = SettingsShell("settings", tr("page.settings"), self.home_page)
        self.addWidget(self.home)
        self.shells: dict[str, SettingsShell] = {}
        for key, title, widget in sections:
            shell = SettingsShell(key, title, widget, back=self.go_home)
            self.shells[key] = shell
            self.addWidget(shell)
        self.welcome = SettingsShell("settings", tr("settings.setup.open"), WelcomePage(self))
        self.done_page = DonePage(h)
        self.done = SettingsShell("settings", tr("settings.setup.open"), self.done_page)
        self.addWidget(self.welcome)
        self.addWidget(self.done)
        self.bars = GuideBars(self, h)
        self.bars.head.hide()
        self.bars.foot.hide()
        self.guiding = False
        self.guide_step = 0
        bridge.status_changed.connect(lambda _st: alive(self) and self.guiding and self.bars.show_step(self.guide_step))

    # navigation -------------------------------------------------------------------------------------------------
    def open(self, key: str | None = None) -> None:
        """Show a section (or the home); while the guide runs, its sections open as guide steps."""
        if self.guiding:
            if key in GUIDE:
                self.guide_go(GUIDE.index(key) + 1)
                return
            if key is None:
                self.guide_go(self.guide_step)
                return
            self._leave_guide()
        if key in self.shells:
            self.shells[key].scroll_to_top()
            self.setCurrentWidget(self.shells[key])
            self.shells[key].scroll.setFocus()
        else:
            self.go_home()

    def go_home(self) -> None:
        self.home_page.refresh_checks()
        self.setCurrentWidget(self.home)
        self.home.scroll.setFocus()

    def current_key(self) -> str:
        w = self.currentWidget()
        for key, shell in self.shells.items():
            if shell is w:
                return key
        return "welcome" if w is self.welcome else "done" if w is self.done else "home"

    # the guide --------------------------------------------------------------------------------------------------
    def _shell(self, step: int) -> SettingsShell:
        if step <= 0:
            return self.welcome
        if step > len(GUIDE):
            return self.done
        return self.shells[GUIDE[step - 1]]

    def start_guide(self, step: int = 0) -> None:
        self.guiding = True
        self.window.open_settings_view()
        self.guide_go(step)

    def guide_go(self, step: int) -> None:
        step = max(0, min(step, len(GUIDE) + 1))
        if step > len(GUIDE):
            self.done_page.refresh()
        old = self._shell(self.guide_step)
        old.set_guide(None, None)
        self.guide_step = step
        shell = self._shell(step)
        shell.set_guide(self.bars.head, self.bars.foot)
        self.bars.head.setVisible(step > 0)          # the welcome page explains itself; its footer has "later"
        self.bars.foot.show()
        self.bars.show_step(step)
        shell.scroll_to_top()
        self.setCurrentWidget(shell)
        (self.bars.next_btn if self.bars.next_btn.isVisible() else self.bars.skip_btn).setFocus()

    def _leave_guide(self) -> None:
        self._shell(self.guide_step).set_guide(None, None)
        self.bars.head.hide()
        self.bars.foot.hide()
        self.guiding = False
        finish_guide(self.h)

    def close_guide(self, open_chat: bool = False) -> None:
        if not self.guiding:
            return
        self._leave_guide()
        if open_chat:
            self.window.show_page("chat")
        else:
            self.go_home()

    def refresh(self, subs: dict[str, tuple[str, bool]]) -> None:
        """Live subtitles of the rows and the section headers (called with the chat list's tick)."""
        for key, row in self.home_page.rows.items():
            text, alert = subs.get(key, ("", False))
            row.set_subtitle(text, alert)
        for key, shell in self.shells.items():
            shell.top.set_subtitle(subs.get(key, ("", False))[0])
        if self.currentWidget() is self.home and self.isVisible():   # go_home / showing Settings refresh it too
            self.home_page.refresh_checks()
        if self.guiding:
            self.bars.show_step(self.guide_step)


def language_menu(parent: QWidget, anchor: QWidget, choose: Callable[[str], None]) -> None:
    menu = QMenu(parent)
    for code in ("uz", "en", "ru"):
        act = QAction(tr("lang." + code), menu, checkable=True, checked=code == language())
        act.triggered.connect(lambda _=False, c=code: choose(c))
        menu.addAction(act)
    menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))
