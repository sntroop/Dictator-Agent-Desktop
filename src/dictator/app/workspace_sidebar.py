"""Search, project folders and named assistants in the desktop sidebar."""
from PySide6.QtCore import QRectF, QSize, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from ..automation.agents import MAX_INSTRUCTIONS
from . import icons, theme
from .i18n import tr
from .menu_motion import spring_curve
from .sheets import Sheet, sheet_host


class SidebarSearch(QLineEdit):
    def __init__(self):
        super().__init__()
        self.setObjectName("Search")
        self.setFixedHeight(32)
        self.setTextMargins(25, 0, 4, 0)
        self.setClearButtonEnabled(True)
        self.setAccessibleName(tr("search.placeholder"))

    def focusInEvent(self, event):  # noqa: N802
        self.setPlaceholderText(tr("search.placeholder"))
        super().focusInEvent(event)

    def focusOutEvent(self, event):  # noqa: N802
        self.setPlaceholderText("")
        super().focusOutEvent(event)

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        color = theme.current().muted
        x = 11
        if not self.text() and not self.hasFocus():
            label = tr("search.placeholder")
            width = self.fontMetrics().horizontalAdvance(label)
            x = (self.width() - width - 23) / 2
            p.setPen(QColor(color))
            p.drawText(QRectF(x + 23, 0, width + 3, self.height()), Qt.AlignmentFlag.AlignVCenter, label)
        icons.paint(p, "search", color, QRectF(x, (self.height() - 16) / 2, 16, 16))


class SectionBody(QFrame):
    def __init__(self):
        super().__init__()
        self.content = QVBoxLayout(self)
        self.content.setContentsMargins(0, 0, 0, 0)
        self.content.setSpacing(1)
        self.content.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.content.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.goal = None
        self.clock = QVariantAnimation(self, duration=180, easingCurve=spring_curve())
        self.clock.valueChanged.connect(self.setFixedHeight)
        self.clock.finished.connect(lambda: self.setVisible(bool(self.goal)))

    def reveal(self, height):
        if height == self.goal:
            return
        animate = self.goal is not None and self.parentWidget().isVisible() and not theme.reduced_motion()
        self.goal = height
        self.clock.stop()
        if not animate:
            self.setFixedHeight(height)
            self.setVisible(bool(height))
            return
        self.show()
        self.clock.setStartValue(self.height())
        self.clock.setEndValue(height)
        self.clock.start()


class SectionToggle(QToolButton):
    def __init__(self, title):
        super().__init__()
        self.setObjectName("RecentsButton")
        self.setText(title)
        self.setCheckable(True)
        self.setChecked(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setIconSize(QSize(14, 14))
        self.setMinimumHeight(29)
        self.expanded = True
        self.angle = 90.0
        self.clock = QVariantAnimation(self, duration=170, easingCurve=spring_curve())
        self.clock.valueChanged.connect(self.draw_chevron)
        self.draw_chevron(self.angle)
        theme.on_change(self, lambda _: self.draw_chevron(self.angle))

    def initStyleOption(self, option):  # noqa: N802
        super().initStyleOption(option)
        # Put the chevron after the text without mirroring the layout around the button.
        option.direction = Qt.LayoutDirection.RightToLeft

    def show_expanded(self, opened):
        if self.expanded == opened:
            return
        self.expanded = opened
        dest = 90.0 if opened else 0.0
        self.clock.stop()
        if self.isVisible() and not theme.reduced_motion():
            self.clock.setStartValue(self.angle)
            self.clock.setEndValue(dest)
            self.clock.start()
        else:
            self.draw_chevron(dest)

    def draw_chevron(self, angle):
        self.angle = angle
        pm = QPixmap(28, 28)
        pm.setDevicePixelRatio(2)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(7, 7)
        painter.rotate(angle)
        icons.paint(painter, "chevron_right", theme.current().muted, QRectF(-7, -7, 14, 14))
        painter.end()
        self.setIcon(QIcon(pm))


class LibrarySection(QFrame):
    open_chat = Signal(str)
    project_chat = Signal(str)
    rename_project = Signal(str)
    remove_project = Signal(str)
    move_chat = Signal(str, object)
    profile = Signal(str, object)
    create = Signal()

    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.signature = None
        self.query = ""
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 0, 12, 3)
        box.setSpacing(1)
        self.head = SectionToggle(tr("workspace." + kind))
        box.addWidget(self.head, 0, Qt.AlignmentFlag.AlignLeft)
        self.body = SectionBody()
        box.addWidget(self.body)
        self.tree = QTreeWidget()
        self.tree.setAnimated(not theme.reduced_motion())
        self.tree.setObjectName("LibraryTree")
        self.tree.setAccessibleName(self.head.text())
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(2 if kind == "projects" else 1)
        self.tree.setRootIsDecorated(kind == "projects")
        self.tree.setIndentation(15)
        self.tree.setUniformRowHeights(True)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        if kind == "projects":
            self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
            self.tree.setColumnWidth(1, 30)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.itemClicked.connect(self._activate)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self.tree, context=Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self._keyboard_activate)
        self.tree.itemExpanded.connect(self._size)
        self.tree.itemCollapsed.connect(self._size)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context)
        self.body.content.addWidget(self.tree)
        create_key = {"projects": "new_project", "agents": "new_agent", "groups": "new_group"}[kind]
        self.add = QPushButton(tr("workspace." + create_key))
        self.add.setObjectName("SidebarShortcut")
        self.add.clicked.connect(self.create.emit)
        self.add.setIconSize(QSize(17, 17))
        self.body.content.addWidget(self.add)
        self.head.toggled.connect(self._size)
        theme.on_change(self, lambda _c: self.restyle())
        self.restyle()
        self._size()

    def restyle(self):
        self.add.setIcon(icons.icon("folder_add" if self.kind == "projects" else "person_add", theme.current().accent, 17))
        self.signature = None

    def _activate(self, item, column):
        key = item.data(0, Qt.ItemDataRole.UserRole)
        if key is None:
            if column == 1:
                self.project_chat.emit(item.text(0))
            elif item.childCount():
                item.setExpanded(not item.isExpanded())
            else:
                self.project_chat.emit(item.text(0))
        else:
            self.open_chat.emit(key)

    def _keyboard_activate(self):
        if item := self.tree.currentItem():
            self._activate(item, self.tree.currentColumn())

    def _context(self, pos):
        item = self.tree.itemAt(pos)
        if item and self.kind in ("agents", "groups"):
            self.profile.emit(item.data(0, Qt.ItemDataRole.UserRole), self.tree.viewport().mapToGlobal(pos))
            return
        if item and self.kind == "projects":
            key = item.data(0, Qt.ItemDataRole.UserRole)
            if key:
                self.move_chat.emit(key, self.tree.viewport().mapToGlobal(pos))
            else:
                menu = QMenu(self)
                menu.addAction(tr("workspace.in_project", name=item.text(0)),
                               lambda: self.project_chat.emit(item.text(0)))
                name = item.text(0)
                menu.addAction(tr("workspace.rename_project"), lambda: self.rename_project.emit(name))
                menu.addAction(tr("workspace.remove_project"), lambda: self.remove_project.emit(name))
                menu.exec(self.tree.viewport().mapToGlobal(pos))
                menu.deleteLater()

    def render(self, rows, selected, query="", stickers=None):
        # Each row is (chat id or None for a folder, title, child chat rows).
        signature = (rows, selected, query, stickers)
        if self.signature == signature:
            return
        self.signature = signature
        expanded = {item.text(0) for i in range(self.tree.topLevelItemCount())
                    if (item := self.tree.topLevelItem(i)).isExpanded()}
        self.query = query
        self.tree.blockSignals(True)
        for clip in getattr(self, "_clips", []):
            clip.stop()
            clip.deleteLater()
        self._clips = []
        self.tree.clear()
        c = theme.current()
        for key, title, children in rows:
            matched = query in title.casefold()
            visible = [(cid, text) for cid, text in children if matched or query in text.casefold()]
            if not matched and not visible:
                continue
            item = QTreeWidgetItem(self.tree, [title])
            item.setToolTip(0, title)
            item.setData(0, Qt.ItemDataRole.UserRole, key)
            item.setIcon(0, icons.icon("folder" if key is None else "person", c.muted, 16))
            if stickers and stickers.get(key):
                from .agent_sticker import movie
                clip = movie(stickers[key], QSize(20, 20), self.tree,
                             lambda pixmap, row=item: row.setIcon(0, QIcon(pixmap)))
                if clip:
                    self._clips.append(clip)
            if key is None:
                item.setIcon(1, icons.icon("plus", c.accent, 16))
                item.setToolTip(1, tr("workspace.in_project", name=title))
            if key and key == selected:
                self.tree.setCurrentItem(item)
            for cid, text in visible:
                child = QTreeWidgetItem(item, [text])
                child.setToolTip(0, text)
                child.setData(0, Qt.ItemDataRole.UserRole, cid)
                child.setIcon(0, icons.icon("chat", c.muted, 16))
                if cid == selected:
                    self.tree.setCurrentItem(child)
            item.setExpanded(bool(query) or title in expanded or any(cid == selected for cid, _ in visible))
        self.tree.blockSignals(False)
        self.setVisible(not query or self.tree.topLevelItemCount() > 0)
        self._size()

    def _size(self, *_):
        opened = self.head.isChecked() or bool(self.query)
        self.head.show_expanded(opened)
        count = self.tree.topLevelItemCount()
        count += sum(item.childCount() for i in range(self.tree.topLevelItemCount())
                     if (item := self.tree.topLevelItem(i)).isExpanded())
        self.tree.setVisible(count > 0)
        self.tree.setFixedHeight(min(5, count) * 30 + 2)
        self.add.setVisible(not self.query)
        height = (self.tree.height() if count else 0) + (self.add.sizeHint().height() if not self.query else 0)
        self.body.reveal(height + int(bool(count and not self.query)) if opened else 0)


class AgentEditor(Sheet):
    def __init__(self, parent, agent=None):
        super().__init__(sheet_host(parent), tr("workspace.profile" if agent else "workspace.new_agent"))
        box = self.body
        self.name = QLineEdit(maxLength=60)
        self.initial_focus = self.name
        self.instructions = QPlainTextEdit()
        self.instructions.setFixedHeight(104)
        for field, key in ((self.name, "workspace.name"), (self.instructions, "workspace.instructions")):
            label = QLabel(tr(key))
            label.setBuddy(field)
            field.setAccessibleName(label.text())
            box.addWidget(label)
            box.addWidget(field)
        self.instructions.setPlaceholderText(tr("workspace.example"))
        self.button(tr("btn.cancel"), self.reject)
        self.create_button = self.button(tr("btn.save" if agent else "workspace.create"), self.accept, primary=True)
        if agent:
            self.name.setText(agent.name)
            self.instructions.setPlainText(agent.instructions)

        def validate():
            value = self.instructions.toPlainText().strip()
            self.create_button.setEnabled(bool(self.name.text().strip() and value and len(value) <= MAX_INSTRUCTIONS))
        self.name.textChanged.connect(validate)
        self.instructions.textChanged.connect(validate)
        validate()
