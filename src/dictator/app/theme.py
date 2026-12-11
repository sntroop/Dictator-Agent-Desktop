"""Messenger look for the whole app: two palettes (day / night), one style sheet, avatars and the chat wallpaper.

apply(app, night) sets the palette + style sheet; `current()` is the active Palette; `signals.changed` fires after a
switch so custom-painted widgets repaint. The choice is kept in QSettings("Dictator", "ui") → "night".
"""
from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, replace

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QRectF,
    QSettings,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPalette,
    QRegion,
    QTransform,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QListView,
    QScrollArea,
    QTreeView,
    QWidget,
)

from . import icons
from .menu_motion import MenuEffect, MenuExit

FONT_FAMILY = "Segoe UI"


@dataclass(frozen=True)
class Palette:
    night: bool
    accent: str            # links, active controls, primary buttons
    accent_hover: str
    accent_soft: str       # tinted backgrounds (hover on flat buttons)
    window: str            # side panel / header / input bar background
    page: str              # settings background behind cards
    card: str
    divider: str           # thin separators
    band: str              # thick section separators
    text: str
    muted: str
    hover: str
    selected: str          # selected chat row
    selected_text: str
    selected_muted: str
    bubble_in: str
    bubble_out: str
    bubble_in_text: str
    bubble_out_text: str
    time_in: str
    time_out: str
    check_out: str
    input_bg: str          # search field
    badge: str
    danger: str
    ok: str
    warn: str
    service_bg: str        # date pills on the wallpaper (rgba)
    chat_background: str
    bubble_out_top: str
    scroll: str


DAY = Palette(
    night=False, accent="#2481cc", accent_hover="#1769ac", accent_soft="#e4f1fb",
    window="#ffffff", page="#efeff3", card="#ffffff", divider="#e1e2e5", band="#efeff3",
    text="#181819", muted="#62666b", hover="#f2f3f5", selected="#4c91c7", selected_text="#ffffff",
    selected_muted="#f4faff", bubble_in="#f7f7fa", bubble_out="#4889bf", bubble_in_text="#151516",
    bubble_out_text="#ffffff", time_in="#696d72", time_out="#f0f8ff", check_out="#ffffff",
    input_bg="#f0f1f3", badge="#338cc9", danger="#be3541", ok="#21834e", warn="#925300",
    service_bg="rgba(249,250,252,244)", chat_background="#ffffff", bubble_out_top="#5097cb", scroll="rgba(83,88,95,86)",
)

MAC = replace(
    DAY, accent="#161617", accent_hover="#333335", accent_soft="#ececee", window="#ffffff",
    page="#f5f5f7", card="#ffffff", divider="#e1e1e4", band="#f5f5f7", text="#171719",
    muted="#64646b", hover="#f1f1f3", selected="#242426", selected_muted="#eeeeef",
    bubble_in="#f7f7f8", bubble_out="#eeeeef", bubble_out_top="#eeeeef", bubble_out_text="#171719",
    time_out="#595960", check_out="#45454a", badge="#222224", input_bg="#f1f1f3",
)

NIGHT = Palette(
    night=True, accent="#65b4f0", accent_hover="#87c9fb", accent_soft="#273d54",
    window="#19222d", page="#101820", card="#1e2c3b", divider="#293847", band="#101820",
    text="#ffffff", muted="#afbfce", hover="#213040", selected="#3b6ba5", selected_text="#ffffff",
    selected_muted="#edf5fd", bubble_in="#1e2c3b", bubble_out="#213040", bubble_in_text="#ffffff",
    bubble_out_text="#ffffff", time_in="#a9bdce", time_out="#d7e8fb", check_out="#d7e8fb",
    input_bg="#213040", badge="#307fba", danger="#ff8790", ok="#70c584", warn="#eeb968",
    service_bg="rgba(35,49,64,243)", chat_background="#19222d", bubble_out_top="#213040", scroll="rgba(174,192,208,82)",
)

# avatar gradients (top → bottom), one per page
AVATAR_COLORS = {
    "red": ("#ff885e", "#ff516a"), "orange": ("#ffcd6a", "#ffa85c"), "violet": ("#82b1ff", "#665fff"),
    "green": ("#a0de7e", "#54cb68"), "cyan": ("#53edd6", "#28c9b7"), "blue": ("#72d5fd", "#2a9ef1"),
    "pink": ("#e0a2f3", "#d669ed"),
}


class _Signals(QObject):
    changed = Signal(object)          # Palette


signals = _Signals()


class _Hook(QObject):
    """Lives as a child of its owner, so the connection to signals.changed goes when the owner is destroyed."""

    def __init__(self, owner: QObject, fn: Callable[[Palette], object]):
        super().__init__(owner)
        self.fn = fn

    def fire(self, palette: Palette) -> None:
        self.fn(palette)


def on_change(owner: QObject, fn: Callable[[Palette], object]) -> None:
    """Call fn(palette) on every theme switch for as long as `owner` lives. A lambda connected straight to
    signals.changed stays connected after its widget is deleted: every message bubble then leaks, and each
    switch calls into widgets that are gone."""
    signals.changed.connect(_Hook(owner, fn).fire)
_current: Palette = DAY


def current() -> Palette:
    return _current


def saved_appearance() -> str:
    value = QSettings("Dictator", "ui").value("appearance", "mac")
    return "classic" if value == "classic" else "mac"


def set_appearance(app: QApplication, style: str) -> None:
    if style not in {"mac", "classic"}:
        raise ValueError(style)
    QSettings("Dictator", "ui").setValue("appearance", style)
    apply(app)


def saved_night() -> bool:
    return QSettings("Dictator", "ui").value("night", False, type=bool)


def font(size: float = 10, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    f = QFont(FONT_FAMILY)
    f.setPointSizeF(size)
    f.setWeight(weight)
    return f


class _PopupCorners(QObject):
    """Clip the actual popup surface, including Qt's separate combo-box list window."""

    @staticmethod
    def clip(widget):
        rect = widget.rect()
        if rect.isEmpty() or (getattr(widget, "_rounded_size", None) == rect.size() and not widget.mask().isEmpty()):
            return
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect), 12, 12)
        widget.setMask(QRegion(path.toFillPolygon().toPolygon()))
        widget._rounded_size = rect.size()

    def reveal(self, widget, popup):
        self.finish(widget)
        if reduced_motion() or widget.graphicsEffect() is not None:
            widget._menu_direction = None
            return
        effect = MenuEffect(widget, popup=popup)
        widget.setGraphicsEffect(effect)
        clock = QVariantAnimation(widget, startValue=0.0, endValue=1.0, duration=205)
        widget._appearance_clock = clock
        widget._menu_effect = effect
        widget._menu_direction = effect.direction
        clock.valueChanged.connect(effect.advance)
        clock.finished.connect(lambda: self.finish(widget))
        clock.start()

    @staticmethod
    def finish(widget):
        clock = getattr(widget, "_appearance_clock", None)
        if clock is not None:
            widget._appearance_clock = None
            clock.stop()
            clock.deleteLater()
            if widget.graphicsEffect() is widget._menu_effect:
                widget.setGraphicsEffect(None)
            widget._menu_effect = None

    def dismiss(self, widget, popup):
        effect = getattr(widget, "_menu_effect", None)
        visible = effect is None or effect.progress > .65
        self.finish(widget)
        if not popup or not visible or reduced_motion() or getattr(widget, "_menu_direction", None) is None:
            return
        owner = widget.parentWidget()
        while owner and QWidget.window(owner).windowType() == Qt.WindowType.Popup:
            owner = QWidget.window(owner).parentWidget()
        if owner is None:
            return
        host = QWidget.window(owner)
        if not host.isVisible() or host.isMinimized():
            return
        rect = widget.rect().translated(host.mapFromGlobal(widget.mapToGlobal(QPoint(0, 0))))
        if host.rect().contains(rect):
            MenuExit(host, rect, widget.grab(), widget._menu_direction)

    def wheel(self, widget, event):
        if not isinstance(widget, QWidget) or event.modifiers() or not event.pixelDelta().isNull():
            return False
        area = widget.parentWidget()
        if not isinstance(area, (QScrollArea, QListView, QTreeView)) or widget is not area.viewport():
            return False
        if isinstance(area, QAbstractItemView) and area.verticalScrollMode() != area.ScrollMode.ScrollPerPixel:
            return False
        delta = event.angleDelta()
        if not delta.y() or abs(delta.x()) >= abs(delta.y()) or reduced_motion():
            return False
        bar = area.verticalScrollBar()
        if bar.isSliderDown() or bar.maximum() <= bar.minimum():
            return False
        clock = getattr(bar, "_wheel_clock", None)
        if clock is None:
            clock = bar._wheel_clock = QVariantAnimation(bar, duration=175, easingCurve=QEasingCurve.Type.OutCubic)
            clock.valueChanged.connect(bar.setValue)
            bar.sliderPressed.connect(clock.stop)
            bar.actionTriggered.connect(clock.stop)
        forward = delta.y() < 0
        if bar.value() == (bar.maximum() if forward else bar.minimum()):
            clock.stop()
            return False
        current = bar.value()
        target = clock.endValue() if clock.state() == clock.State.Running else current
        if (target > current) != forward:
            target = current
        step = QApplication.wheelScrollLines() * max(1, bar.singleStep()) * delta.y() / 120
        dest = min(bar.maximum(), max(bar.minimum(), round(target - step)))
        if dest == current:
            return False
        clock.stop()
        clock.setStartValue(current)
        clock.setEndValue(dest)
        clock.start()
        event.accept()
        return True

    def eventFilter(self, widget, event):  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.Wheel:
            return self.wheel(widget, event)
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress) and isinstance(widget, QWidget):
            surface = QWidget.window(widget)
            if getattr(surface, "_appearance_clock", None) is not None:
                self.finish(surface)
            return False
        if kind not in (QEvent.Type.Polish, QEvent.Type.Show, QEvent.Type.Resize, QEvent.Type.Hide):
            return False
        if not isinstance(widget, QWidget):
            return False
        popup = widget.windowType() == Qt.WindowType.Popup
        if not popup and not (isinstance(widget, QDialog) and widget.parentWidget() is not None):
            return False
        if kind == QEvent.Type.Polish:
            if popup:
                widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        elif kind == QEvent.Type.Hide:
            self.dismiss(widget, popup)
        else:
            if popup:
                self.clip(widget)
                # A native combo can clear its mask in its own show/resize handler, after this filter.
                QTimer.singleShot(0, widget, lambda: self.clip(widget))
            if kind == QEvent.Type.Show:
                self.reveal(widget, popup)
        return False


def apply(app: QApplication, night: bool | None = None) -> Palette:
    global _current
    if night is not None:
        QSettings("Dictator", "ui").setValue("night", bool(night))
    if night is None and saved_appearance() == "mac":
        _current = MAC
    else:
        use_night = saved_night() if night is None else night
        _current = NIGHT if use_night else DAY
    c = _current
    if not hasattr(app, "_popup_corners"):
        app._popup_corners = _PopupCorners(app)
        app.installEventFilter(app._popup_corners)
    # Our popup owns its transition. Qt's additional Windows roll effect paints an opaque rectangle.
    for effect in (Qt.UIEffect.UI_AnimateMenu, Qt.UIEffect.UI_FadeMenu, Qt.UIEffect.UI_AnimateCombo):
        app.setEffectEnabled(effect, False)
    app.setFont(font(10))
    pal = QPalette()
    for role, value in (
        (QPalette.ColorRole.Window, c.window), (QPalette.ColorRole.WindowText, c.text),
        (QPalette.ColorRole.Base, c.card), (QPalette.ColorRole.AlternateBase, c.hover),
        (QPalette.ColorRole.Text, c.text), (QPalette.ColorRole.Button, c.window),
        (QPalette.ColorRole.ButtonText, c.accent), (QPalette.ColorRole.Highlight, c.accent),
        (QPalette.ColorRole.HighlightedText, "#ffffff"), (QPalette.ColorRole.Link, c.accent),
        (QPalette.ColorRole.ToolTipBase, c.card), (QPalette.ColorRole.ToolTipText, c.text),
        (QPalette.ColorRole.PlaceholderText, c.muted),
    ):
        pal.setColor(role, QColor(value))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(c.muted))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, QColor(c.muted))
    pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(c.muted))
    app.setPalette(pal)
    app.setStyleSheet(style_sheet(c))
    signals.changed.emit(c)
    return c


def style_sheet(c: Palette) -> str:
    knob = "#ffffff"
    toggle_off = icons.control_file("toggle_off", track="#8998ab" if not c.night else "#53647b", knob=knob)
    toggle_on = icons.control_file("toggle_on", track=c.accent if c is MAC else "#218660" if not c.night else "#299666", knob=knob)
    toggle_dis = icons.control_file("toggle_off", track=c.divider, knob=knob, ring=c.divider)
    radio_off = icons.control_file("radio_off", ring=c.muted)
    radio_on = icons.control_file("radio_on", ring=c.accent)
    box_off = icons.control_file("box_off", ring=c.muted)
    box_on = icons.control_file("box_on", ring=c.accent)
    chevron = icons.control_file("chevron", ring=c.muted)
    branch_right = icons.control_file("branch_right", ring=c.muted)
    ring = "#67676d" if c is MAC else "#1a5fb4" if not c.night else "#a9d6ff"     # keyboard focus ring (contrasts with accent fills too)
    chrome = "#37404d" if c.night else "#f0f1f4"
    return f"""
* {{ outline: none; }}
/* keyboard focus: buttons and switches take focus from Tab only (a mouse click doesn't), and the rings below match
   [focusVisible="true"], which app/focus.py sets only while the keyboard drives focus - the desktop :focus-visible.
   A dialog's default button or a menu handing focus back after a click shows no ring. */
QPushButton, QCheckBox, QRadioButton {{ qproperty-focusPolicy: TabFocus; }}
QWidget {{ color: {c.text}; font-family: "{FONT_FAMILY}"; font-size: 10pt; }}
QMainWindow, QDialog, QMessageBox {{ background: {c.window}; }}
QToolTip {{ background: {c.card}; color: {c.text}; border: 1px solid {c.divider}; padding: 5px 8px;
            border-radius: 6px; }}

/* panels */
#SidePanel, #TopBar, #Drawer {{ background: {c.window}; }}
#SidePanel {{ border-right: 1px solid {c.divider}; }}
#TopBar {{ border-bottom: 1px solid {c.divider}; }}
#ChatHeader {{ background: transparent; border: none; }}
#ChatIdentity, #ChatActions, #InputBar, #Dock {{ background: {chrome}; border: none; border-radius: 20px; }}
#ChatIdentity, #ChatActions {{ border-radius: 19px; }}
#EmptyChat {{ background: {c.service_bg}; border: 1px solid {c.divider}; border-radius: 20px; }}
#AttachButton {{ background: transparent; padding: 0; border-radius: 10px; }}
#AttachButton:hover {{ background: {c.hover}; }}
#AttachStrip {{ background: {c.card}; border: 1px solid {c.divider}; border-radius: 12px; }}
#SidebarTitle {{ font-size: 14px; font-weight: 600; }}
#SidebarSections {{ background: {c.window}; }}
#SidebarDivider {{ background: {c.divider}; }}
QPushButton#SidebarShortcut {{ background: transparent; color: {c.accent}; text-align: left;
    border: none; border-radius: 8px; font-size: 14px; font-weight: 400; padding: 6px 10px; }}
QPushButton#SidebarShortcut:hover, QPushButton#SidebarShortcut[active="true"] {{ background: {c.hover}; }}
QPushButton#SidebarShortcut[alert="true"] {{ color: {c.danger}; }}
QToolButton#RecentsButton {{ background: transparent; color: {c.text}; padding: 4px 8px; border-radius: 10px; font-size: 13px; font-weight: 600; border: none; }}
QToolButton#RecentsButton:hover {{ background: {c.hover}; }}
QToolButton#RecentsButton:pressed {{ background: {c.divider}; }}
QPushButton#SidebarShortcut[focusVisible="true"], QToolButton#RecentsButton[focusVisible="true"],
QToolButton#DockTab[focusVisible="true"] {{ border: 2px solid {ring}; }}
QToolButton#DockTab {{ color: {c.muted}; padding: 0; border-radius: 18px; }}
#DockSelection {{ background: {"#43505d" if c.night else c.accent_soft}; border: none; border-radius: 18px; }}
#TurnActivity, QToolButton#ActivityStep {{ background: transparent; border: none; }}
QToolButton#ActivityStep {{ font-size: 9pt; padding: 0; }}
QPlainTextEdit#ActivityDetail {{ background: {c.page}; color: {c.text}; margin: 0 0 5px 20px;
    border: none; border-radius: 7px; padding: 6px; font-family: Consolas, monospace; font-size: 9pt; }}
QToolButton#DockTab:checked {{ background: transparent; color: {c.accent}; }}
#PairingCode {{ background: {c.input_bg}; color: {c.text}; font-family: Consolas; font-size: 22pt;
    font-weight: 600; padding: 10px; border-radius: 14px; }}
#SendButton {{ background: {c.selected}; border-radius: 15px; padding: 0; }}
#SendButton:hover {{ background: {c.accent_hover if c is MAC else "#3d65bd" if c.night else "#184fae"}; }}
#SendButton[idle="true"] {{ background: transparent; border: none; }}
#SettingsPage {{ background: {c.page}; }}
#SettingsCard, #Card {{ background: {c.card}; border: 1px solid {c.divider}; border-radius: 12px; }}
#Card {{ margin-top: 6px; margin-bottom: 6px; }}
#TopTitle {{ font-size: 14px; font-weight: 600; }}
#TopSubtitle {{ color: {c.muted}; font-size: 11px; }}
#TopSubtitle[active="true"] {{ color: {c.accent}; }}
#Muted {{ color: {c.muted}; }}
#BigTitle {{ font-size: 18px; font-weight: 700; }}
#Caption {{ color: {c.accent}; font-weight: 600; font-size: 10pt; }}

/* search field */
#Search {{ background: {c.input_bg}; border: 1px solid transparent; border-radius: 16px;
           padding: 0 6px; font-size: 14px; min-height: 30px; max-height: 30px; }}
#SidebarScroll, #SidebarScroll > QWidget > QWidget, #LibraryTree {{ background: {c.window}; border: none; }}
QTreeWidget#LibraryTree {{ padding: 0; }}
QTreeWidget#LibraryTree::item {{ height: 30px; padding: 0 2px; border-radius: 6px; }}
QTreeWidget#LibraryTree::item:hover, QTreeWidget#LibraryTree::item:selected {{ background: {c.hover}; color: {c.text}; border-radius: 7px; }}
QTreeWidget#LibraryTree::branch {{ background: transparent; }}
QTreeWidget#LibraryTree::branch:closed:has-children {{ image: url("{branch_right}"); }}
QTreeWidget#LibraryTree::branch:open:has-children {{ image: url("{chevron}"); }}
QTreeWidget#SettingsList {{ padding: 3px; border-radius: 12px; selection-background-color: transparent; }}
QTreeWidget#SettingsList::item, QTreeWidget#SettingsList::item:selected, QTreeWidget#SettingsList::item:hover,
QTreeWidget#SettingsList::branch:selected {{ background: transparent; border: none; }}
#ChatActions QToolButton {{ padding: 0; border-radius: 15px; }}
#ChatActions QToolButton:hover {{ background: {c.hover}; }}

#Search:focus {{ border-color: {c.accent}; background: {c.window}; }}

/* text inputs: underline fields */
QLineEdit, QSpinBox, QComboBox {{ background: {c.input_bg}; border: 1px solid transparent; border-radius: 10px;
    padding: 7px 10px; selection-background-color: {c.bubble_out}; min-height: 20px; }}
QLineEdit:focus, QSpinBox:focus, QComboBox:editable:focus, QComboBox[focusVisible="true"] {{
    border-color: {c.accent}; }}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{ color: {c.muted}; }}
QPlainTextEdit, QTextEdit, QTextBrowser {{ background: {c.card}; border: 1px solid {c.divider}; border-radius: 10px;
    padding: 6px; selection-background-color: {c.accent}; }}
#Composer {{ background: transparent; border: none; padding: 3px 0; font-size: 14px; }}
QComboBox {{ padding-right: 22px; combobox-popup: 0; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 12px; }}
QComboBoxPrivateContainer {{ background: {c.card}; border: 1px solid {c.divider}; border-radius: 12px; }}
QComboBox QAbstractItemView {{ background: {c.card}; border: 1px solid {c.divider}; border-radius: 12px;
    selection-background-color: {c.hover}; selection-color: {c.text}; padding: 6px; outline: none; }}
QComboBox QAbstractItemView::item {{ padding: 4px 9px; min-height: 21px; border: none; border-radius: 8px; }}
QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {{
    border-radius: 8px; background: {c.hover}; color: {c.text}; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 0; border: none; }}

/* buttons: flat accent text; primary = filled */
QPushButton {{ background: transparent; color: {c.accent}; border: none; border-radius: 8px; padding: 8px 16px;
    font-weight: 600; min-height: 18px; }}
QPushButton:hover {{ background: {c.accent_soft}; }}
QPushButton:pressed {{ background: {c.divider}; }}
QPushButton:disabled {{ color: {c.muted}; }}
QPushButton[primary="true"] {{ background: {c.selected}; color: #ffffff; border-radius: 8px; }}
QPushButton[primary="true"]:hover {{ background: {c.accent_hover if c is MAC else "#3d65bd" if c.night else "#184fae"}; }}
QPushButton[primary="true"]:disabled {{ background: {c.divider}; color: {c.muted}; }}
QPushButton[danger="true"] {{ color: {c.danger}; }}
QPushButton[danger="true"]:hover {{ background: {"#fdecec" if not c.night else "#3a2328"}; }}
QToolButton {{ background: transparent; border: none; border-radius: 9px; padding: 4px; }}
QToolButton:hover {{ background: {c.hover}; }}
QToolButton:pressed {{ background: {c.divider}; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QPushButton[focusVisible="true"] {{ border: 2px solid {ring}; padding: 6px 14px; }}
QToolButton[focusVisible="true"] {{ border: 2px solid {ring}; }}
QCheckBox[focusVisible="true"], QRadioButton[focusVisible="true"] {{ color: {c.accent}; }}
#CheckLabel[focused="true"] {{ color: {c.accent}; }}
QTabBar[focusVisible="true"]::tab:focus {{ color: {c.text}; background: {c.hover}; border-top-left-radius: 8px;
    border-top-right-radius: 8px; }}

/* toggles, radios */
QCheckBox {{ spacing: 12px; padding: 4px 0; }}
QCheckBox::indicator {{ width: 36px; height: 20px; image: url("{toggle_off}"); }}
QCheckBox::indicator:checked {{ image: url("{toggle_on}"); }}
QCheckBox::indicator:disabled {{ image: url("{toggle_dis}"); }}
Switch::indicator, Switch::indicator:checked, Switch::indicator:disabled {{
    image: none; background: transparent; border: none; width: 36px; height: 20px;
}}
QRadioButton {{ spacing: 12px; padding: 5px 0; }}
QRadioButton::indicator {{ width: 22px; height: 22px; image: url("{radio_off}"); }}
QRadioButton::indicator:checked {{ image: url("{radio_on}"); }}
QTreeView::indicator, QListView::indicator {{ width: 20px; height: 20px; image: url("{box_off}"); }}
QTreeView::indicator:checked, QListView::indicator:checked {{ image: url("{box_on}"); }}

/* section cards: white rounded blocks on the grey settings page, accent caption inside */
QGroupBox {{ background: {c.card}; border: 1px solid {c.divider}; border-radius: 12px; margin-top: 5px; margin-bottom: 5px;
    padding: 33px 14px 10px 14px; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: padding; subcontrol-position: top left; left: 18px; top: 14px;
    color: {c.text}; padding: 0; }}
QGroupBox QLabel, QGroupBox QCheckBox, QGroupBox QRadioButton {{ font-weight: normal; }}
#SettingsPage QScrollArea > QWidget > QWidget {{ background: transparent; }}
#SettingsPage #qt_scrollarea_viewport {{ background: transparent; }}
#SettingsPage QTabWidget > QStackedWidget > QWidget {{ background: transparent; }}
#SettingsPage QTreeWidget, #SettingsPage QListWidget {{ border-radius: 10px; }}

QTabWidget::pane {{ border: none; background: transparent; }}
QTabBar {{ qproperty-drawBase: 0; background: {c.input_bg}; border-radius: 15px; }}
QTabBar::tab {{ background: transparent; color: {c.muted}; padding: 6px 12px; margin: 3px;
    border: 1px solid transparent; border-radius: 12px; font-weight: 600; }}
QTabBar::tab:hover {{ color: {c.text}; background: {c.hover}; }}
QTabBar::tab:selected {{ background: {c.card}; color: {c.text}; border-color: {c.divider}; }}

/* lists, trees */
QListWidget, QTreeWidget, QTreeView, QListView, QTableView {{ background: {c.card}; border: none;
    alternate-background-color: {c.hover}; selection-background-color: {c.accent_soft}; selection-color: {c.text}; }}
QTreeView::item, QListView::item {{ padding: 6px 4px; border: none; border-radius: 8px; }}
QTreeView::item:hover, QListView::item:hover {{ background: {c.hover}; }}
QTreeView::item:selected, QListView::item:selected {{ background: {c.accent_soft}; color: {c.text}; }}
QHeaderView::section {{ background: {c.card}; color: {c.muted}; border: none; border-bottom: 1px solid {c.divider};
    padding: 6px 4px; font-weight: 600; }}
#AccountList {{ background: {c.card}; border: 0; }}
#AccountList::item {{ padding: 0 8px; border-radius: 8px; }}
#AccountList::item:selected {{ background: {c.accent_soft}; color: {c.text}; }}
#ChatList {{ background: {c.window}; }}
#ChatList::item, #ChatList::item:hover, #ChatList::item:selected {{ background: transparent; border: none; }}

/* menus */
QMenu {{ background: {c.card}; color: {c.text}; font-family: "{FONT_FAMILY}"; font-size: 10pt;
    font-weight: normal; border: 1px solid {c.divider}; border-radius: 12px; padding: 5px; }}
QMenu::item {{ padding: 6px 28px 6px 10px; border-radius: 7px; background: transparent; }}
QMenu::item:selected {{ background: {c.hover}; }}
QMenu::icon {{ padding-left: 12px; }}
QMenu::separator {{ height: 1px; background: {c.divider}; margin: 5px 0; }}

/* scroll bars: thin, rounded */
QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {c.scroll}; border-radius: 2px; min-height: 30px; }}
QScrollBar::handle:horizontal {{ background: {c.scroll}; border-radius: 2px; min-width: 30px; }}
QScrollBar::handle:hover {{ background: {c.muted}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSplitter::handle {{ background: {c.divider}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QDialogButtonBox QPushButton {{ min-width: 64px; }}
"""


# --------------------------------------------------------------------------------------------------------------------
# painting helpers


def paint_avatar(p: QPainter, rect: QRectF, color: str, glyph: str = "", letter: str = "", *, tile=False) -> None:
    top, bottom = AVATAR_COLORS.get(color, AVATAR_COLORS["blue"])
    if current() is MAC and glyph:
        top, bottom = "#343436", "#171719"
    grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    grad.setColorAt(0, QColor(top))
    grad.setColorAt(1, QColor(bottom))
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(grad))
    if tile:
        p.drawRoundedRect(rect, 7, 7)
    else:
        p.drawEllipse(rect)
    if glyph:
        s = rect.width() * 0.5
        icons.paint(p, glyph, "#ffffff", QRectF(rect.center().x() - s / 2, rect.center().y() - s / 2, s, s))
    elif letter:
        p.setPen(QColor("#ffffff"))
        p.setFont(font(rect.height() * 0.3, QFont.Weight.DemiBold))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, letter[:2].upper())
    p.restore()


def paint_wallpaper(p: QPainter, rect: QRectF) -> None:
    """Fill the conversation surface used by the White and Night Accent palettes."""
    p.fillRect(rect, QColor(current().chat_background))


def bubble_path(rect: QRectF, outgoing: bool, tail: bool, radius: float = 14.0) -> QPainterPath:
    """A rounded bubble; with `tail`, the bottom corner on the sender's side becomes a small curled tail."""
    path = QPainterPath()
    r = min(radius, rect.width() / 2, rect.height() / 2)
    if not tail:
        path.addRoundedRect(rect, r, r)
        return path
    width, height = rect.width(), rect.height()
    edge = width - 4
    path.moveTo(r, 0)
    path.lineTo(edge - r, 0)
    path.quadTo(edge, 0, edge, r)
    path.lineTo(edge, height - 9)
    path.cubicTo(edge, height - 5, width - 2, height - 2, width, height - 1)
    path.quadTo(width - 4, height, edge - 7, height - 3)
    path.quadTo(edge - 10, height, edge - r, height)
    path.lineTo(r, height)
    path.quadTo(0, height, 0, height - r)
    path.lineTo(0, r)
    path.quadTo(0, 0, r, 0)
    path.closeSubpath()
    transform = QTransform()
    transform.translate(rect.left() if outgoing else rect.right(), rect.top())
    if not outgoing:
        transform.scale(-1, 1)
    path = transform.map(path)
    return path


def mark(button: QWidget, **props: bool) -> QWidget:
    """Set style properties (primary / danger) on a button and re-polish it."""
    for k, v in props.items():
        button.setProperty(k, v)
    button.style().unpolish(button)
    button.style().polish(button)
    return button


def reduced_motion() -> bool:
    """True when Windows "Animation effects" is off (Settings → Accessibility → Visual effects): slide-ins and
    animated scrolling then jump straight to their end state."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        value = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(value), 0):   # SPI_GETCLIENTAREAANIMATION
            return not value.value
    except Exception:  # noqa: BLE001 - assume animations are fine
        pass
    return False


def dark_title_bar(widget: QWidget, night: bool) -> None:
    """Windows 10/11: match the native title bar to the theme (DWMWA_USE_IMMERSIVE_DARK_MODE)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        value = ctypes.c_int(1 if night else 0)
        hwnd = int(widget.winId())
        for attr in (20, 19):
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception:  # noqa: BLE001 - cosmetic only
        pass
