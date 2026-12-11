"""Appearance preferences and the monochrome settings sidebar."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QRadioButton, QScrollArea, QVBoxLayout, QWidget,
)

from . import icons, theme
from .i18n import tr
from .motion import Switch


class AppearancePage(QWidget):
    def __init__(self):
        super().__init__()
        from .window import card, muted_label

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        group = QButtonGroup(self)
        self.choices = {}
        for style in ("mac", "classic"):
            panel, body = card()
            button = QRadioButton(tr(f"appearance.{style}"))
            group.addButton(button)
            self.choices[style] = button
            body.addWidget(button)
            detail = muted_label(tr(f"appearance.{style}.detail"))
            detail.setWordWrap(True)
            body.addWidget(detail)
            layout.addWidget(panel)
            button.clicked.connect(lambda _checked, key=style: theme.set_appearance(QApplication.instance(), key))
        self.night = Switch(tr("menu.night"))
        body.addWidget(self.night)
        self.night.toggled.connect(lambda on: theme.apply(QApplication.instance(), on))
        layout.addStretch()
        theme.on_change(self, self.refresh)
        self.refresh(theme.current())

    def refresh(self, palette):
        classic = palette is not theme.MAC
        self.choices["classic" if classic else "mac"].setChecked(True)
        self.night.setVisible(classic)
        self.night.blockSignals(True)
        self.night.setChecked(theme.saved_night())
        self.night.blockSignals(False)


class SettingsSidebar(QFrame):
    def __init__(self, navigate):
        super().__init__()
        from .settings_page import GROUPS
        from .window import PAGE_LOOK

        self.setObjectName("MacSettingsSidebar")
        self.setStyleSheet("""
            #MacSettingsSidebar { background: #f7f7f8; }
            #MacSettingsSidebar QLabel { background: transparent; }
            #MacSettingsSidebar QPushButton { background: transparent; text-align: left;
                padding: 5px 10px; color: #252527; border-radius: 8px; }
            #MacSettingsSidebar QPushButton:hover { background: #eaeaec; }
            #MacSettingsSidebar QPushButton:checked { background: #212123; color: white; }
            #MacSettingsSidebar QPushButton[focusVisible="true"] { border: 2px solid #75757b; }
            #MacSettingsSidebar QScrollArea, #MacSettingsSidebar QWidget#MacRailBody { background: transparent; }
            QLabel#RailGroup { color: #64646b; font-size: 9pt; font-weight: 600; }
            QLabel#RailBrand { font-size: 17pt; font-weight: 650; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 20, 14, 10)
        layout.setSpacing(8)
        title = QLabel("Dictator")
        title.setObjectName("RailBrand")
        self.header_actions = QHBoxLayout()
        self.header_actions.addWidget(title, 1)
        layout.addLayout(self.header_actions)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("menu.settings_search"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", "#64646b", 16), QLineEdit.ActionPosition.LeadingPosition)
        layout.addWidget(self.search)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("MacRailBody")
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 4, 2, 4)
        rows.setSpacing(2)
        self.groups = []
        self.buttons = {}
        for label, keys in (("", ("chat", "settings")), *GROUPS, ("settings.group.app", ("appearance", "about"))):
            heading = QLabel(tr(label)) if label else None
            if heading:
                heading.setObjectName("RailGroup")
                heading.setContentsMargins(10, 10, 0, 2)
                rows.addWidget(heading)
            self.groups.append((heading, keys))
            for key in keys:
                glyph = "chat" if key == "chat" else PAGE_LOOK[key][1]
                button = QPushButton(tr("page." + key))
                button.setCheckable(True)
                button.setIconSize(QSize(17, 17))
                button.setIcon(icons.icon(glyph, "#38383b", 17))
                button.setMinimumHeight(34)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda _checked, dest=key: navigate(dest))
                rows.addWidget(button)
                self.buttons[key] = (button, glyph)
        rows.addStretch()
        scroll.setWidget(body)
        layout.addWidget(scroll)
        self.search.textChanged.connect(self.filter)

    def filter(self, query):
        query = query.strip().casefold()
        for heading, keys in self.groups:
            visible = False
            for key in keys:
                button = self.buttons[key][0]
                text = button.text() + (" " + tr("mem.usage") if key == "memory" else "")
                match = query in text.casefold()
                button.setVisible(match)
                visible |= match
            if heading:
                heading.setVisible(visible)

    def select(self, key):
        for dest, (button, glyph) in self.buttons.items():
            selected = dest == key or (dest == "settings" and key in {"home", "welcome", "done"})
            if button.isChecked() != selected:
                button.setChecked(selected)
            button.setIcon(icons.icon(glyph, "#ffffff" if selected else "#38383b", 17))
