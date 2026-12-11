"""The main window in a messenger layout (port of AgentHarnessApp's settings window + the AI Assistant chat).

Left: a menu button, a search field and a chat list (one row per page: avatar, title, live preview, time, badge).
Right: the open page under a header bar — the assistant chat on a wallpaper, or a settings page made of cards.
The ☰ button slides in a drawer with night mode, language, start/stop and "about".
"""
from __future__ import annotations

import asyncio
import mimetypes
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from sqlite3 import Error as SQLiteError

from PySide6.QtCore import (
    QBuffer,
    QEvent,
    QIODevice,
    QModelIndex,
    QPoint,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QKeySequence, QPainter, QPaintEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabWidget,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from ..api.activity import finish_steps, update_steps
from ..api.uploads import decode_attachment
from ..contracts import BOT_CHAT, LOCAL_CHAT
from ..core.chat_projects import first_chat_title, message_preview, plain
from ..core.harness import Harness
from ..core.jsonstore import atomic_write_json, load_json
from . import icons, theme
from .attachments import AttachmentPreview
from .bridge import Bridge
from .chat_controls import ChatModelButton, ChatPermissionMenu, EffortButton
from .chat_voice import ChatVoice
from .chatview import AttachStrip, InputBar, MessageView, Wallpaper, recolor, tool_button
from .i18n import language, tr
from .keys import has_model_key, model_connected
from .logo import LogoBadge
from .menu_motion import SlideExposure, spring
from .motion import DockIndicator, PageSlide, StackMotion, Switch
from .settings_heading import HeaderFrost, SettingsHeading
from .sheets import Sheet, sheet_host, text_sheet
from .sheets import label as sheet_label
from .shortcut_bar import ShortcutBar
from .turn_activity import step_title
from .workspace_sidebar import AgentEditor, LibrarySection, SectionBody, SectionToggle, SidebarSearch

PROVIDERS = [
    # id, title, default base URL, default model
    ("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "anthropic/claude-sonnet-5.5"),
    ("anthropic", "Anthropic", "https://api.anthropic.com/v1", "claude-sonnet-5-5"),
    ("openai", "OpenAI", "https://api.openai.com/v1", "gpt-5.5"),
    ("chatgpt", "ChatGPT (obuna)", "https://chatgpt.com/backend-api/codex", "gpt-5.5"),
    ("xai", "xAI", "https://api.x.ai/v1", "grok-5"),
    ("ollama", "Ollama (lokal)", "http://localhost:11434/v1", "qwen3:32b"),
    ("lmstudio", "LM Studio (lokal)", "http://localhost:1234/v1", "local-model"),
    ("custom", "Boshqa (OpenAI-mos)", "", ""),
]

# page key → (avatar colour, glyph or "" for a letter avatar)
PAGE_LOOK = {
    "calendar": ("red", "clock"),
    "phone": ("green", "mic"),
    "chat": ("blue", ""), "home": ("green", "home"), "model": ("violet", "spark"), "agent": ("orange", "chip"),
    "telegram": ("blue", "plane"), "bot": ("cyan", "bot"), "dictation": ("red", "mic"),
    "windows": ("violet", "monitor"), "memory": ("pink", "brain"), "secrets": ("orange", "key"),
    "skills": ("cyan", "bolt"),
    "activity": ("green", "list"), "about": ("blue", "info"), "schedules": ("red", "clock"),
    "settings": ("blue", "settings"), "appearance": ("violet", "edit"),
}
RUNNING = ("starting", "ready", "provisioning")
ROW = Qt.ItemDataRole.UserRole
# attachment limits of one message (the same as dictator.api.uploads: MAX_FILES, MAX_BYTES)
MAX_FILES = 10
MAX_FILE_BYTES = 40 * 1024 * 1024
SECRET_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def provider_rows() -> list[tuple[str, str, str, str, str]]:
    """(id, title, base URL, default model, key page) from the proxy's catalog, or the built-in list."""
    try:
        from ..proxy.providers import PROVIDERS as CATALOG

        return [(p.id, p.title, p.base_url, p.default_model, p.key_page) for p in CATALOG.values()]
    except ImportError:
        return [(pid, title, url, model, "") for pid, title, url, model in PROVIDERS]


def page_title(text: str) -> QLabel:
    """Pages used to start with a big title; the header bar shows it now, so this label stays hidden."""
    lbl = QLabel(text)
    lbl.setObjectName("BigTitle")
    lbl.setVisible(False)
    return lbl


def card(title: str = "") -> tuple[QWidget, QVBoxLayout]:
    """A white rounded settings block; with a title it is a QGroupBox whose caption is drawn in the accent colour."""
    if title:
        box: QWidget = QGroupBox(title)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(4, 0, 4, 2)
    else:
        box = QFrame()
        box.setObjectName("Card")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(18, 16, 18, 14)
    return box, lay


def muted_label(text: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("Muted")
    lbl.setWordWrap(True)
    return lbl


def ask_bypass(parent: QWidget, h: Harness, on: bool) -> bool:
    """Turn bypass permissions on (after a clear warning) or off. Returns the state now in effect.

    Lockdown keeps bypass off everywhere, so turning bypass on under Lockdown turns Lockdown off too (the question
    says so); otherwise the switch would just jump back off."""
    lockdown = on and h.config.lockdown
    text = tr("bypass.confirm") + ("\n\n" + tr("bypass.lockdown_off") if lockdown else "")
    if on and not confirm_box(parent, text, tr("bypass.turn_on"), danger=True):
        return h.bypass_permissions()
    try:
        if lockdown:
            h.set_lockdown(False)
        h.set_bypass_permissions(on)
    except Exception as e:  # noqa: BLE001 - e.g. the seal key is unreadable
        QMessageBox.warning(parent, tr("app.name"), str(e) or e.__class__.__name__)
    theme.signals.changed.emit(theme.current())     # badges and toggles repaint
    return h.bypass_permissions()


def chat_title(messages: list[dict]) -> str:
    return first_chat_title(messages) or tr("chat.new_title")


CHAT_COLORS = ("blue", "violet", "green", "orange", "cyan", "pink", "red")


def chat_color(chat: str) -> str:
    source = chat_source(chat)
    if source == "bot":
        return "cyan"
    if source == "api":
        return "orange"
    return "blue" if chat == LOCAL_CHAT else CHAT_COLORS[sum(map(ord, chat)) % len(CHAT_COLORS)]


def chat_source(chat: str) -> str:
    """Where a conversation happened: "desktop" (this window), "bot" (the Telegram bot), "api" (another app)."""
    if re.fullmatch(r"temp-[a-f0-9]{32}", chat):
        return "temporary"
    if chat.startswith("local-"):
        return "desktop"
    if re.fullmatch(r"agent-\d+-\d+", chat):
        return "agent"
    if re.fullmatch(r"group-\d+", chat):
        return "group"
    return "bot" if chat == BOT_CHAT else "api"


def chat_name(chat: str, messages: list[dict], history=None) -> str:
    """The row title: the bot chat is one long conversation, the others are named after their first message."""
    if chat_source(chat) == "bot":
        return tr("chat.src.bot")
    if history and chat_source(chat) == "desktop":
        return history.custom_title(chat) or chat_title(messages)
    return chat_title(messages)


def chat_glyph(chat: str) -> str:
    return {"bot": "bot", "api": "link", "agent": "person", "group": "graph"}.get(chat_source(chat), "")


# --------------------------------------------------------------------------------------------------------------------
# small widgets


class Avatar(QWidget):
    def __init__(self, color: str, glyph: str = "", letter: str = "", size: int = 42, *, tile=False):
        super().__init__()
        self.color, self.glyph, self.letter = color, glyph, letter
        self.sticker = ""
        self.movie = None
        self.tile = tile
        self.setFixedSize(size, size)

    def set_look(self, color: str, letter: str, glyph: str | None = None) -> None:
        glyph = self.glyph if glyph is None else glyph
        if (color, letter, glyph) != (self.color, self.letter, self.glyph):
            self.color, self.letter, self.glyph = color, letter, glyph
            self.update()

    def set_sticker(self, path):
        if self.sticker == path:
            return
        from .agent_sticker import movie
        if self.movie:
            self.movie.stop()
            self.movie.deleteLater()
        self.sticker = path
        self.movie = movie(path, self.size(), self, lambda _p: self.update()) if path else None
        self.update()

    def paintEvent(self, _e: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        if self.movie and not self.movie.currentPixmap().isNull():
            p.drawPixmap(self.rect(), self.movie.currentPixmap())
        else:
            theme.paint_avatar(p, QRectF(self.rect()), self.color, self.glyph, self.letter, tile=self.tile)
        p.end()


class ElidedLabel(QLabel):
    """One line that shortens itself with "…" to the room the layout gives it.

    A plain QLabel asks for the width of its whole text, so a long title (or a subtitle elided to the current width)
    became the window's minimum width and the window could no longer be made narrower.
    """

    full_text_changed = Signal()

    def __init__(self, text: str = ""):
        super().__init__()
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - QLabel API
        changed = self._full != (text or "")
        self._full = text or ""
        self._elide()
        if changed:
            self.full_text_changed.emit()

    def full_text(self) -> str:
        return self._full

    def _elide(self) -> None:
        shown = QFontMetrics(self.font()).elidedText(self._full, Qt.TextElideMode.ElideRight, max(0, self.width()))
        super().setText(shown)
        self.setToolTip(self._full if shown != self._full else "")

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._elide()

    def changeEvent(self, e) -> None:  # noqa: N802 - the style sheet sets the font after construction
        super().changeEvent(e)
        if e.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._elide()


class TopBar(QWidget):
    """The header above a page: [back arrow], avatar, title, subtitle (accent when "active"), then action buttons."""

    def __init__(self, key: str, title: str, back: Callable[[], None] | None = None, *, assistant=False):
        super().__init__()
        self.setObjectName("TopBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedHeight(56 if key == "chat" else 52)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0 if key == "chat" else 10, 0, 0 if key == "chat" else 10, 0)
        lay.setSpacing(8)
        self.back: QWidget | None = None
        if back is not None:
            self.back = tool_button("back", tr("guide.back"), 22, 40)
            self.back.clicked.connect(back)
            QShortcut(QKeySequence("Alt+Left"), self.back, activated=back)
            theme.on_change(self, lambda _c: alive(self) and recolor(self.back))
            lay.addWidget(self.back)
        color, glyph = PAGE_LOOK.get(key, ("blue", "info"))
        self.heading = None
        self.scroll_viewport = None
        if key == "chat":
            self.avatar = LogoBadge(32) if assistant else Avatar(color, glyph, "D" if not glyph else "", 32)
            self.title = ElidedLabel(title)
            self.title.setObjectName("TopTitle")
            self.subtitle = ElidedLabel()
            self.subtitle.setObjectName("TopSubtitle")
            identity = QFrame()
            identity.setObjectName("ChatIdentity")
            ident = QHBoxLayout(identity)
            ident.setContentsMargins(4, 0, 12, 0)
            ident.setSpacing(8)
            ident.addWidget(self.avatar)
            col = QVBoxLayout()
            col.setSpacing(0)
            col.addStretch()
            col.addWidget(self.title)
            col.addWidget(self.subtitle)
            col.addStretch()
            ident.addLayout(col, 1)
        else:
            self.setObjectName("SettingsNavBar")
            self.heading = identity = SettingsHeading(title, glyph)
        identity.setFixedHeight(40)
        identity.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        lay.addWidget(identity, 100)
        if key == "chat":
            def fit_identity():
                for label in (self.title, self.subtitle):
                    label.ensurePolished()
                width = max(label.fontMetrics().horizontalAdvance(label.full_text()) for label in (self.title, self.subtitle))
                identity.setMaximumWidth(min(400, max(95, width + 65)))

            for label in (self.title, self.subtitle):
                label.full_text_changed.connect(fit_identity)
            theme.on_change(identity, lambda _c: fit_identity())
            QTimer.singleShot(0, identity, fit_identity)
            fit_identity()
            lay.addStretch(1)
        action_bar = QFrame()
        action_bar.setFixedHeight(40)
        action_bar.setObjectName("ChatActions" if key == "chat" else "PageActions")
        self.actions = QHBoxLayout(action_bar)
        self.actions.setContentsMargins(4, 0, 4, 0)
        self.actions.setSpacing(0)
        lay.addWidget(action_bar)

    def wheelEvent(self, event):  # noqa: N802
        if self.scroll_viewport is not None:
            QApplication.sendEvent(self.scroll_viewport, event)
        else:
            super().wheelEvent(event)

    def set_subtitle(self, text: str, active: bool = False) -> None:
        if self.heading is not None:
            self.heading.set_subtitle(text)
            return
        if self.subtitle.full_text() != text:
            self.subtitle.setText(text)
        if self.subtitle.property("active") != active:
            theme.mark(self.subtitle, active=active)


class SettingsShell(QWidget):
    """Header bar + grey page with a centred column; the page's own widgets (cards) sit in the column, which
    scrolls when the window is shorter than the page (so no page dictates the window's minimum size)."""

    def __init__(self, key: str, title: str, content: QWidget, back: Callable[[], None] | None = None):
        super().__init__()
        self.top = TopBar(key, title, back)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.top)
        self.head_slot = QVBoxLayout()              # the setup guide's stepper goes here while it runs
        self.head_slot.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(self.head_slot)
        page = QFrame()
        page.setObjectName("SettingsPage")
        pl = QVBoxLayout(page)
        pl.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        hl = QHBoxLayout(holder)
        hl.setContentsMargins(14, 12, 14, 12)
        hl.addStretch()
        content.setMaximumWidth(650)
        hl.addWidget(content, 100)
        hl.addStretch()
        scroll.setWidget(holder)
        pl.addWidget(scroll)
        lay.addWidget(page, 1)
        self.foot_slot = QVBoxLayout()              # … and its Back / Skip / Next bar here
        self.foot_slot.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(self.foot_slot)
        self.scroll = scroll
        self.content = content
        self._scroll_areas = [scroll, *content.findChildren(QScrollArea), *content.findChildren(QTreeView),
                              *content.findChildren(QListWidget)]
        self.top.scroll_viewport = scroll.viewport()
        self.frost = HeaderFrost(self.top, scroll)
        self._overlay = False
        self._set_overlay(True)
        scroll.viewport().installEventFilter(self)
        for area in self._scroll_areas:
            area.verticalScrollBar().valueChanged.connect(self._scroll_heading)
        for tabs in content.findChildren(QTabWidget):
            tabs.currentChanged.connect(self._scroll_heading)

    def _set_overlay(self, overlay):
        if self._overlay == overlay:
            return
        self._overlay = overlay
        if overlay:
            self.layout().removeWidget(self.top)
            self.top.setParent(self.scroll.parentWidget())
            self.top.raise_()
        else:
            self.top.setParent(self)
            self.layout().insertWidget(0, self.top)
        self.scroll.widget().layout().setContentsMargins(14, 12 + (self.top.height() if overlay else 0), 14, 12)
        self.frost.setVisible(overlay)
        self.top.show()
        self._place_header()

    def _place_header(self):
        if self._overlay:
            self.top.setGeometry(0, 0, self.scroll.viewport().width(), self.top.height())
            self.frost.setGeometry(self.top.rect())
            self.frost.schedule()

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self.scroll.viewport() and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._place_header()
        return super().eventFilter(watched, event)

    def _scroll_heading(self, *_):
        offset = 0
        for area in self._scroll_areas:
            if not area.isVisibleTo(self):
                continue
            bar = area.verticalScrollBar()
            if bar.maximum() <= 0:
                continue
            unit = (max(1, area.fontMetrics().height()) if isinstance(area, (QListWidget, QTreeView)) and
                    area.verticalScrollMode() == area.ScrollMode.ScrollPerItem else 1)
            travel = min(64, bar.maximum() * unit)
            offset = max(offset, 64 * bar.value() * unit / travel)
        self.top.heading.follow(offset)
        outer_bar = self.scroll.verticalScrollBar()
        if self.sender() is outer_bar:
            self.frost.schedule(invalidate=False)
        elif outer_bar.value() or not offset:
            self.frost.schedule()

    def set_guide(self, head: QWidget | None, foot: QWidget | None) -> None:
        """Put the guide's bars around this page (or take them away); the back arrow hides meanwhile."""
        for slot, bar in ((self.head_slot, head), (self.foot_slot, foot)):
            while slot.count():
                w = slot.takeAt(0).widget()
                if w is not None and w is not bar:
                    w.hide()
            if bar is not None:
                slot.addWidget(bar)
        self._set_overlay(head is None)
        if self.top.back is not None:
            self.top.back.setVisible(head is None)

    def scroll_to_top(self) -> None:
        self.scroll.verticalScrollBar().setValue(0)


# --------------------------------------------------------------------------------------------------------------------
# pages


class ChatPage(Wallpaper):
    """The desktop "AI Assistant" chat (chat id local-1)."""

    def __init__(self, h: Harness, bridge: Bridge, chat: str = LOCAL_CHAT,
                 on_activity: Callable[[], None] | None = None, on_new: Callable[[], None] | None = None,
                 on_delete: Callable[[], None] | None = None, on_pin: Callable[[], None] | None = None,
                 is_pinned: Callable[[], bool] | None = None, open_page: Callable[[str], None] | None = None,
                 open_monitors: Callable[[QWidget], None] | None = None):
        super().__init__()
        self.h, self.bridge, self.chat = h, bridge, chat
        self.on_activity = on_activity or (lambda: None)
        self.open_page = open_page
        self.on_new = on_new
        self.on_delete = on_delete
        self.on_pin = on_pin
        self.is_pinned = is_pinned or (lambda: False)
        self.messages: list[dict] = []
        self.live = ""
        self.progress = ""
        self._turn_message: dict | None = None
        self._steps: list[dict] = []
        self.busy = False
        self.attachments: list[dict] = []
        self._pending_media: dict | None = None
        self.turn_over: asyncio.Event | None = None   # set on the harness loop when this page's turn has ended
        self.setAcceptDrops(True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 3, 12, 12)
        lay.setSpacing(2)
        self.source = chat_source(chat)
        self.top = TopBar("chat", tr("app.name"), assistant=self.source == "desktop")
        from .floating_dock import DockHandle
        self.dock_handle = DockHandle(self)
        self.top.actions.addWidget(self.dock_handle)
        self.top.setObjectName("ChatHeader")
        self.more = tool_button("more_horizontal", tr("chat.more"), 20, 32)
        menu = QMenu(self)
        self.new_action = menu.addAction(tr("btn.new_chat"), self.new_chat)
        self.attach_action = menu.addAction(tr("btn.attach"), self.attach)
        self.move_menu = menu.addMenu(tr("workspace.move"))
        self.move_menu.menuAction().setVisible(False)
        self.pin_action = menu.addAction(tr("chat.pin"), lambda: self.on_pin and self.on_pin())
        self.pin_action.setVisible(on_pin is not None)
        self.delete_action = menu.addAction(tr("chat.delete"), lambda: self.on_delete and self.on_delete())
        self.delete_action.setVisible(on_delete is not None)
        menu.aboutToShow.connect(self._pin_look)
        self.more.setMenu(menu)
        self.more.setPopupMode(self.more.ToolButtonPopupMode.InstantPopup)
        # this chat's own settings: its model and its bypass permissions (core.chat_settings)
        self.model_button = ChatModelButton(h, bridge, chat)
        self.permission_menu = ChatPermissionMenu(h, chat, self)
        menu.insertMenu(self.delete_action, self.permission_menu)
        self.model_button.setMaximumWidth(135)
        self.effort_button = EffortButton(h, self.model_button)
        self.compose_button = tool_button("compose", tr("btn.new_chat"), 18, 32)
        self.compose_button.clicked.connect(self.new_chat)
        self.compose_button.setVisible(on_new is not None)
        self.top.actions.addWidget(self.compose_button)
        if open_monitors:
            self.monitor_button = tool_button("monitors", tr("monitor.title"), 18, 32)
            self.monitor_button.clicked.connect(lambda: open_monitors(self.monitor_button))
            self.monitor_button.setAccessibleName(tr("monitor.title"))
            self.monitor_button.setToolTip(tr("monitor.title"))
            self.top.actions.addWidget(self.monitor_button)
            self.top.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.top.actions.addWidget(self.more)
        lay.addWidget(self.top)
        self.banner = QLabel(tr(f"chat.src.{self.source}_note")) if self.source in ("api", "bot", "temporary") else None
        if self.banner is not None:
            self.banner.setObjectName("SourceBanner")
            self.banner.setWordWrap(True)
            self.banner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            lay.addWidget(self.banner)
        if self.source != "desktop":
            self.top.avatar.set_look(chat_color(chat), "", chat_glyph(chat))
        self.view = MessageView(shared_background=True, uploads=h.paths.uploads, loop_status=self.loop_status)
        self.view.card_choice.connect(self.choose_card)
        lay.addWidget(self.view, 1)
        self.shortcut_bar = ShortcutBar(self, menu)
        self.view.message_actions = self.shortcut_bar.add_message_actions
        self.view.quote.connect(self.quote_message)
        self.view.save_prompt.connect(lambda text: self.shortcut_bar.edit(seed=text))
        lay.addWidget(self.shortcut_bar)
        self.strip = AttachStrip(h.paths.uploads)
        self.strip.removed.connect(self.remove_attachment)
        self.strip.review.clicked.connect(self.preview_files)
        lay.addWidget(self.strip)
        self.bar = InputBar(self.send, self.attach)
        self.voice = ChatVoice(self.bar, h.components.get("dictation"), bridge)
        self.bar.controls.insertWidget(1, self.model_button)
        self.bar.controls.insertWidget(2, self.effort_button)
        self.bar.input.files.connect(lambda paths: self.add_files(paths, preview=True))
        self.bar.input.photo.connect(lambda image: self.add_photo(image, preview=True))
        self.preview = None
        lay.addWidget(self.bar)
        self.input = self.bar.input
        history = h.components.get("history")
        self.drafts = history.drafts if history and self.source in {"desktop", "group", "agent"} else None
        self._in_flight = None
        self._auto_queue = []
        self._editing_outbox = False
        self._delivered = False
        self.outbox = QPushButton()
        self.outbox.setAccessibleName(tr("outbox.title"))
        self.outbox_menu = QMenu(self.outbox)
        self.outbox.setMenu(self.outbox_menu)
        self.outbox_menu.aboutToShow.connect(self.fill_outbox)
        self.bar.controls.insertWidget(3, self.outbox)
        self.bar.can_queue = bool(self.drafts)
        self.refresh_outbox()
        self._draft_timer = QTimer(self, interval=350, singleShot=True)
        self._draft_timer.timeout.connect(self._save_draft)
        if self.drafts:
            try:
                text, files = self.drafts.load(chat)
            except (OSError, SQLiteError) as exc:
                self.h.log("chat", f"Draft load failed: {exc}")
                self.drafts = None
                text, files = "", []
            self.input.setPlainText(text)
            self.attachments = files
            self.strip.show_files(files)
            self.bar.has_files = bool(files)
            self.bar.refresh()
            self.input.textChanged.connect(self._draft_timer.start)
            QApplication.instance().aboutToQuit.connect(self.flush_draft)
        self._render_timer = QTimer(self, interval=80, singleShot=True)
        self._render_timer.timeout.connect(self._flush_live)
        hist = h.components.get("history")
        if hist:
            self.messages = hist.messages(chat)[-100:]
        self.view.set_messages(self.messages)
        self.top.title.setText(self.title())
        bridge.status_changed.connect(self._status_changed)    # a bound slot: dropped when the page is deleted
        theme.on_change(self, lambda _c: (self._menu_icons(), self.show_header()))
        # a /model or /bypass command (here, in the bot, from another app) changes the header too
        self._unwatch = h.chat_settings.on_change(
            lambda changed: changed in (self.chat, "*") and bridge.ui(lambda: alive(self) and self.show_header()))
        self.destroyed.connect(lambda *_: self._unwatch())
        self._menu_icons()
        self.show_header()

    def showEvent(self, e) -> None:  # noqa: N802 - the default model may have changed on the Model page
        super().showEvent(e)
        self.shortcut_bar.refresh()
        self.show_header()

    def quote_message(self, text):
        quote = "\n".join("> " + line for line in text.splitlines())
        cursor = self.input.textCursor()
        cursor.movePosition(cursor.MoveOperation.Start)
        cursor.insertText(quote + "\n\n")
        cursor.movePosition(cursor.MoveOperation.End)
        self.input.setTextCursor(cursor)
        self.input.setFocus()

    def loop_status(self, key):
        hub = self.h.components.get("automation")
        loop = hub.loops.store.find(key) if hub else None
        return loop.json(hub.loops.is_running(key)) if loop and loop.chat == self.chat else None

    def choose_card(self, widget, choice):
        if widget.card["kind"] == "loop":
            async def stop():
                self.h.components["automation"].loops.stop(widget.card["loop_id"], self.chat)
            self.bridge.run_async(stop(), lambda _: alive(widget) and widget.refresh_loop())
            return
        if widget.card["kind"] == "review":
            card = widget.card
            command = tr(("review.send", "review.redo", "review.more")[choice])
            preview = "\n".join(str(card[k]) for k in ("title", "to", "text", "file_name") if card.get(k))
            self.quote_message(preview)
            self.input.insertPlainText(command)
            return
        history = self.h.components.get("history")
        if history is None:
            return
        try:
            updated = history.choose_card(self.chat, widget.card["id"], widget.card["revision"], choice)
        except (ValueError, OSError, KeyError) as exc:
            QMessageBox.warning(self, tr("app.name"), str(exc))
            return
        for msg in reversed(self.messages):
            if (msg.get("card") or {}).get("id") == updated["id"]:
                msg["card"] = updated
                break
        widget.apply(updated)

    def hideEvent(self, event) -> None:  # noqa: N802
        if self.bar.voice_state in ("opening", "recording"):
            self.voice.cancel()
        self.flush_draft()
        super().hideEvent(event)

    def _save_draft(self, files=None):
        if self.drafts:
            try:
                self.drafts.save(self.chat, self.input.toPlainText(), files)
            except (OSError, SQLiteError) as exc:
                self.h.log("chat", f"Draft save failed: {exc}")
                self.input.setToolTip(tr("workspace.draft_save_failed"))

    def flush_draft(self):
        if self._draft_timer.isActive():
            self._draft_timer.stop()
            self._save_draft()

    def _status_changed(self, _status: object) -> None:
        if self.isVisible():                      # a hidden page refreshes in showEvent
            self.show_header()

    def _pin_look(self) -> None:
        pinned = self.is_pinned()
        self.pin_action.setText(tr("chat.unpin" if pinned else "chat.pin"))
        self.pin_action.setIcon(icons.icon("unpin" if pinned else "pin", theme.current().muted, 20))

    def _menu_icons(self) -> None:
        c = theme.current()
        self.new_action.setIcon(icons.icon("edit", c.muted, 20))
        self.attach_action.setIcon(icons.icon("attach", c.muted, 20))
        self.delete_action.setIcon(icons.icon("trash", c.danger, 20))
        self._pin_look()
        recolor(self.more, c.text)
        recolor(self.compose_button, c.text)
        if hasattr(self, "monitor_button"):
            recolor(self.monitor_button, c.text)
        if self.banner is not None:
            self.banner.setStyleSheet(f"#SourceBanner {{ background: {c.accent_soft}; color: {c.text}; "
                                      f"border-bottom: 1px solid {c.divider}; padding: 8px 16px; }}")

    def reload(self, messages: list[dict]) -> None:
        """The conversation went on elsewhere (the bot, another app): add what's new at the end. Only a rewritten
        history (cleared, edited) is shown again from scratch: that re-parses every bubble and loses the reader's
        place, which took most of a second on every bot message."""
        new = appended(self.messages, messages)
        if new is None:
            self.messages = messages[-100:]
            self.view.set_messages(self.messages)
            return
        for m in new:
            self.messages.append(m)
            self.view.add(m, scroll=False)

    def show_header(self) -> None:
        self.model_button.refresh()
        self.effort_button.refresh()
        self.permission_menu.refresh()
        st = self.h.status
        if self.busy:
            status = self.progress or tr("chat.typing")
        elif st.phase == "ready":
            status = tr("chat.online")
        else:
            status = tr("phase." + st.phase).lower()
        project = self.h.chat_projects.owner(self.chat)
        if project:
            status += " · " + project
        self.top.set_subtitle(status, self.busy or st.phase == "ready")

    # kept for callers of the old page: re-render everything
    def render(self) -> None:
        self.view.set_messages(self.messages)
        self.show_header()

    # attachments ------------------------------------------------------------------------------------------------
    def attach(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, tr("btn.attach"))
        self.add_files(paths, preview=True)

    def add_files(self, paths: list[str], *, preview=False) -> None:
        """Attach files up to the message limits (count and total size); the rest are named in a notice."""
        before = len(self.attachments)
        total = sum(a.get("size", 0) for a in self.attachments)
        skipped: list[str] = []
        for p in paths:
            path = Path(p)
            try:
                if not path.is_file():
                    continue
                size = path.stat().st_size
                if len(self.attachments) >= MAX_FILES or total + size > MAX_FILE_BYTES:
                    skipped.append(path.name)
                    continue
                with path.open("rb") as source:
                    data = source.read(MAX_FILE_BYTES - total + 1)
                if total + len(data) > MAX_FILE_BYTES:
                    skipped.append(path.name)
                    continue
            except OSError:
                skipped.append(path.name)
                continue
            total += len(data)
            self.attachments.append({"name": path.name, "mime_type": mimetypes.guess_type(p)[0] or "",
                                     "data": data, "size": len(data)})
        self._update_files(skipped)
        if preview and len(self.attachments) > before:
            self.preview_files()

    def add_photo(self, image: QImage, *, preview=False) -> None:
        if image.isNull():
            return
        name = f"{tr('attachment.clipboard')} {time.strftime('%Y-%m-%d %H-%M-%S')}.png"
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if (len(self.attachments) >= MAX_FILES or not image.save(buf, "PNG")
                or buf.size() + sum(f["size"] for f in self.attachments) > MAX_FILE_BYTES):
            self._update_files([name])
            return
        self.attachments.append({"name": name, "mime_type": "image/png", "data": bytes(buf.data()), "size": buf.size()})
        self._update_files()
        if preview:
            self.preview_files()

    def preview_files(self):
        if self.busy or self.preview is not None or not self.attachments:
            return
        preview = AttachmentPreview(self.attachments, self.input.toPlainText(), self.h.paths.uploads, self)
        self.preview = preview

        def finish(result):
            self.preview = None
            self.attachments = preview.files
            caption = preview.caption.toPlainText()
            if caption != self.input.toPlainText():
                self.input.setPlainText(caption)
            self._update_files()
            if result == QDialog.DialogCode.Accepted and not self.busy:
                self.send()

        preview.finished.connect(finish)
        preview.open()

    def _update_files(self, skipped: list[str] | None = None) -> None:
        self._save_draft(self.attachments)
        self.strip.show_files(self.attachments)
        self.bar.has_files = bool(self.attachments)
        self.bar.refresh()
        self.input.setFocus()
        if skipped:
            QMessageBox.information(self, tr("app.name"), tr("chat.files_skipped", n=MAX_FILES,
                                                             mb=MAX_FILE_BYTES // (1024 * 1024),
                                                             names=", ".join(skipped[:8])))

    def remove_attachment(self, file: dict) -> None:
        self.attachments = [f for f in self.attachments if f is not file]
        self._update_files()

    def clear_attachments(self) -> None:
        self.attachments = []
        self._update_files()

    def dragEnterEvent(self, e) -> None:  # noqa: N802
        if e.mimeData().hasImage() or any(u.isLocalFile() for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:  # noqa: N802
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.add_files(paths, preview=True)
        elif e.mimeData().hasImage():
            self.input.insertFromMimeData(e.mimeData())
        e.acceptProposedAction()

    # sending ----------------------------------------------------------------------------------------------------
    def title(self) -> str:
        if self.source == "temporary":
            return tr("chat.temporary")
        return chat_name(self.chat, self.messages, self.h.components.get("history"))

    def new_chat(self) -> None:
        """Start another chat; this one stays in the list. Without a window, fall back to clearing this one."""
        if self.on_new is not None:
            self.on_new()
            return
        if self.h.turns:
            self.bridge.run_async(self.h.turns.reset(self.chat))
        self.messages = []
        self.view.set_messages([])
        self.on_activity()

    def receive(self, entry: dict) -> None:
        """A message posted to this chat from outside a turn (scheduled job, background task)."""
        self.messages.append(entry)
        self.view.add(entry)
        self.on_activity()

    def _can_send(self, text: str) -> bool:
        if self.h.turns is None:
            QMessageBox.information(self, tr("app.name"), tr("chat.agent_missing"))
            return False
        if text.startswith("/"):
            return True
        if not model_connected(self.h):
            if self.open_page is None:
                QMessageBox.information(self, tr("app.name"), tr("chat.model_missing"))
            elif confirm_box(self, tr("chat.model_missing"), tr("chat.connect_model")):
                self.open_page("model")
            return False
        status = self.h.status
        if status.phase == "ready":
            return True
        runtime = self.h.components.get("runtime")
        if runtime is None:
            QMessageBox.information(self, tr("app.name"), tr("chat.agent_missing"))
        elif status.phase in ("stopped", "failed"):
            message = tr("chat.agent_stopped") if status.phase == "stopped" else tr("chat.start_failed")
            if status.phase == "failed" and status.detail:
                message += "\n" + status.detail
            if confirm_box(self, message, tr("tray.start")) and self.h.status.phase in ("stopped", "failed"):
                self.bridge.run_async(runtime.start())
        else:
            key = "chat.preparing" if status.phase == "provisioning" else "chat." + status.phase
            QMessageBox.information(self, tr("app.name"), tr(key))
        return False

    def send(self) -> None:
        if self.bar.voice_state:
            return
        text = self.input.toPlainText().strip()
        if self.busy and (not self.drafts or not (text or self.attachments)):
            if self.h.turns:
                self.bridge.run_async(self.h.turns.cancel(self.chat))
            return
        if not text and not self.attachments:
            return
        if not self.busy and not self.attachments and text.lower() in ("/new", "/reset") and self.on_new is not None:
            self.input.clear()
            self.on_new()
            return
        # chat commands (/help, /model …) work while the agent is off; anything else needs it ready
        if not self.busy and not self._can_send(text):
            return
        draft = self.attachments
        number = None
        if self.drafts:
            try:
                number = self.drafts.enqueue(self.chat, text, draft, "queued" if self.busy else "sending")
            except (OSError, SQLiteError) as exc:
                self.h.log("chat", f"Outbox save failed: {exc}")
                QMessageBox.warning(self, tr("outbox.title"), tr("outbox.failed"))
                return
        self.input.clear()
        self.clear_attachments()
        self._draft_timer.stop()
        if self.busy:
            self._auto_queue.append(number)
            self.refresh_outbox()
            return
        self.start_outgoing(text, draft, number)

    def start_outgoing(self, text, draft, number):
        self._in_flight = number
        self._delivered = False
        self.refresh_outbox()
        files = [{k: v for k, v in f.items() if k != "size"} for f in draft]
        msg = {"role": "user", "text": text, "at": time.time()}
        if draft:
            msg["attachments"] = draft
            self._pending_media = msg
        self.messages.append(msg)
        self.view.add(msg)
        self.top.title.setText(self.title())
        self.view.scroll_to_bottom()
        self.busy, self.live, self.progress = True, "", tr("step.sending")
        self._turn_message, self._steps = msg, []
        self.view.show_activity(self._steps, self.progress)
        self.bar.set_busy(True)
        self.view.set_live("")
        self.show_header()
        self.on_activity()
        self.turn_over = asyncio.Event()
        self.bridge.run_async(self._consume(text, files, self.turn_over), self._done)

    def refresh_outbox(self):
        pending = self.drafts.pending(self.chat) if self.drafts else []
        count = sum(number != self._in_flight for number, _, _ in pending)
        self.outbox.setText(tr("outbox.count", n=count))
        self.outbox.setVisible(bool(count))

    def fill_outbox(self):
        self.outbox_menu.clear()
        for number, text, status in self.drafts.pending(self.chat) if self.drafts else ():
            if number == self._in_flight:
                continue
            title = " ".join(text.split())[:55] or tr("btn.attach")
            row = self.outbox_menu.addMenu(title.replace("&", "&&"))
            callback = self.restore_outgoing if status == "sending" else self.dispatch_outgoing
            action = row.addAction(tr("outbox.recover" if status == "sending" else "outbox.send"),
                                   lambda checked=False, n=number, fn=callback: fn(n))
            action.setEnabled(not self.busy)
            row.addAction(tr("short.edit"), lambda checked=False, n=number: self.edit_outgoing(n))
            row.addAction(tr("workspace.remove"), lambda checked=False, n=number: self.drop_outgoing(n))

    def dispatch_outgoing(self, number):
        if not self.drafts or self.busy or self._editing_outbox or not (item := self.drafts.outgoing(self.chat, number)):
            return
        if not self._can_send(item[0]):
            return
        self.drafts.mark_sending(self.chat, number)
        if number in self._auto_queue:
            self._auto_queue.remove(number)
        self.start_outgoing(*item, number)

    def restore_outgoing(self, number):
        if self.busy or not self.drafts:
            return
        if (self.input.toPlainText() or self.attachments) and not confirm_box(
                self, tr("outbox.swap"), tr("outbox.recover")):
            return
        self.flush_draft()
        if self.drafts.restore(self.chat, number):
            text, self.attachments = self.drafts.load(self.chat)
            self.input.setPlainText(text)
            self.strip.show_files(self.attachments)
            self.bar.has_files = bool(self.attachments)
            self.bar.refresh()
            self.refresh_outbox()
            self.input.setFocus()

    def edit_outgoing(self, number):
        if not self.drafts or not (item := self.drafts.outgoing(self.chat, number)):
            return
        # An open editor reserves this item until the user accepts or cancels.
        self._editing_outbox = True
        sheet = Sheet(sheet_host(self), tr("short.edit"))
        editor = QPlainTextEdit()
        editor.setPlainText(item[0])
        editor.setFixedHeight(120)
        sheet.initial_focus = editor
        sheet.body.addWidget(editor)
        if item[1]:
            sheet.body.addWidget(sheet_label(", ".join(f["name"] for f in item[1])))
        sheet.button(tr("btn.cancel"), sheet.reject)
        save = sheet.button(tr("btn.save"), sheet.accept, primary=True)
        editor.textChanged.connect(lambda: save.setEnabled(bool(editor.toPlainText().strip() or item[1])))
        if sheet.exec():
            self.drafts.edit_outgoing(self.chat, number, editor.toPlainText().strip())
        sheet.deleteLater()
        self._editing_outbox = False
        if self._auto_queue and not self.busy and self._delivered:
            QTimer.singleShot(0, self, lambda: self.dispatch_outgoing(self._auto_queue[0]) if self._auto_queue else None)

    def drop_outgoing(self, number):
        if number in self._auto_queue:
            self._auto_queue.remove(number)
        self.drafts.forget_outgoing(self.chat, number)
        self.refresh_outbox()

    async def _consume(self, text: str, files: list[dict], over: asyncio.Event) -> None:
        try:
            extra = {"temporary": True} if self.source == "temporary" else {}
            async for line in self.h.turns.message(self.chat, text, files=files or None, desktop=True, **extra):
                self.bridge.ui(lambda line=line: alive(self) and self._line(line))
        finally:
            over.set()

    def _done(self, result: object) -> None:
        """The turn ended; a failure that never reached the stream (agent gone, loop stopped) shows as a reply."""
        if not alive(self):
            return
        if isinstance(result, Exception):          # not CancelledError: a stopped turn already said so
            self._reply(f"⚠️ {str(result) or result.__class__.__name__}")
        self._finished()
        if self.drafts and self._in_flight is not None and self._delivered and not isinstance(result, Exception):
            self.drafts.forget_outgoing(self.chat, self._in_flight)
        self._in_flight = None
        self.refresh_outbox()
        if self._auto_queue and self._delivered:
            number = self._auto_queue[0]
            QTimer.singleShot(0, self, lambda: self.dispatch_outgoing(number))
        self.on_activity()

    def _reply(self, text: str, card=None) -> None:
        was_streaming = self.view.live is not None
        self.view.set_live(None)
        msg = {"role": "assistant", "text": text, "at": time.time()}
        if card:
            msg["card"] = card
        self.messages.append(msg)
        self.view.add(msg, animate=not was_streaming)
        self.live = ""
        self.on_activity()

    def _line(self, line: dict) -> None:
        if "attachments" in line and self._pending_media is not None:
            pending = self._pending_media
            for file, saved in zip(pending["attachments"], line["attachments"], strict=True):
                file.clear()
                file.update(saved)
            if line.get("at") is not None:
                pending["at"] = line["at"]
            self._pending_media = None
            return
        if line.get("queued"):
            self._set_phase(tr("step.queue", n=line.get("position", 1)))
        elif line.get("started"):
            self._set_phase(tr("step.wait"))
        elif "delta" in line:
            self.live += line["delta"]
            self._set_phase(tr("step.reply"))
            self._render_timer.start()
        elif "progress" in line:
            p = line["progress"]
            update_steps(self._steps, p)
            active = next((s for s in reversed(self._steps) if s.get("status") == "running"), None)
            if p.get("type") == "status":
                self.progress = step_title(p)
            else:
                self.progress = step_title(active) if active else tr("step.wait")
            self.view.show_activity(self._steps, self.progress)
            self.show_header()
        elif "reply" in line:
            self._delivered = True
            if line["reply"]:
                self._reply(line["reply"], line.get("card"))
                if self.h.chat_ui.value.get("reply_sound"):
                    QApplication.beep()
        elif "error" in line:
            self._reply(f"⚠️ {line['error']}")
        elif line.get("stopped"):
            finish_steps(self._steps, True)
            self._reply((line.get("partial") or "") + "\n\n_(" + tr("chat.stopped") + ")_")

    def _set_phase(self, phase):
        if self.progress != phase:
            self.progress = phase
            self.view.show_activity(self._steps, phase)
            self.show_header()

    def _flush_live(self) -> None:
        if self.busy and self.live:
            self.view.set_live(self.live)

    def _finished(self) -> None:
        finish_steps(self._steps)
        if self._turn_message is not None and self._steps:
            self._turn_message["steps"] = self._steps
        self.view.finish_activity(self._steps)
        self._turn_message, self._steps = None, []
        self._pending_media = None
        self.busy, self.live, self.progress = False, "", ""
        self.view.set_live(None)
        self.bar.set_busy(False)
        self.show_header()

    def last_preview(self) -> tuple[str, float | None, bool]:
        if self.busy:
            return self.progress or tr("step.wait"), time.time(), False
        if not self.messages:
            return tr("chat.empty.title"), None, False
        m = self.messages[-1]
        return plain(message_preview(m)), m.get("at"), m.get("role") == "user"


class AgentPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge):
        super().__init__()
        self.h, self.bridge = h, bridge
        cfg = h.config
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_title(tr("page.agent")))
        mode_box, ml = card(tr("agent.mode"))
        self.native = QRadioButton(tr("agent.mode.native"))
        self.docker = QRadioButton(tr("agent.mode.docker"))
        (self.native if cfg.runMode == "native" else self.docker).setChecked(True)
        ml.addWidget(self.native)
        warn = QLabel(tr("agent.mode.native_warning"))
        warn.setWordWrap(True)
        warn.setStyleSheet(f"color: {theme.current().warn}; margin-left: 34px;")
        ml.addWidget(warn)
        ml.addWidget(self.docker)
        lay.addWidget(mode_box)
        opts, ol = card(tr("agent.options"))
        self.internet = Switch(tr("agent.internet"))
        self.internet.setChecked(cfg.internet)
        self.auto = Switch(tr("agent.auto_approve"))
        self.auto.setChecked(cfg.autoApprove)
        ol.addWidget(self.internet)
        ol.addWidget(self.auto)
        form = QFormLayout()
        form.setHorizontalSpacing(18)
        self.cpus = QSpinBox(minimum=1, maximum=64, value=cfg.cpus)
        self.mem = QSpinBox(minimum=2048, maximum=65536, singleStep=512, value=cfg.memoryMB)
        self.cpus.setMaximumWidth(120)
        self.mem.setMaximumWidth(120)
        form.addRow(tr("agent.cpus"), self.cpus)
        form.addRow(tr("agent.memory"), self.mem)
        ol.addLayout(form)
        self.note = muted_label()
        ol.addWidget(self.note)
        row = QHBoxLayout()
        reset = theme.mark(QPushButton(tr("btn.reset_agent")), danger=True)
        reset.clicked.connect(self.reset)
        save = theme.mark(QPushButton(tr("btn.save")), primary=True)
        save.clicked.connect(self.save)
        row.addWidget(reset)
        row.addStretch()
        row.addWidget(save)
        ol.addLayout(row)
        lay.addWidget(opts)
        lock_box, lol = card(tr("lockdown.title"))
        lol.addWidget(muted_label(tr("lockdown.hint")))
        self.lockdown = Switch(tr("lockdown.toggle"))
        self.lockdown.toggled.connect(self._lockdown_toggled)
        lol.addWidget(self.lockdown)
        lay.addWidget(lock_box)
        bypass_box, byl = card(tr("bypass.title"))
        byl.addWidget(muted_label(tr("bypass.hint")))
        self.bypass = Switch(tr("bypass.toggle"))
        self.bypass.toggled.connect(self._bypass_toggled)
        byl.addWidget(self.bypass)
        self.bypass_note = muted_label(tr("bypass.lockdown_note"))
        self.bypass_note.setStyleSheet(f"color: {theme.current().warn};")
        byl.addWidget(self.bypass_note)
        lay.addWidget(bypass_box)
        self._sync_guards()
        theme.on_change(self, lambda _c: self._sync_guards())
        lay.addStretch()

    def _bypass_toggled(self, on: bool) -> None:
        state = ask_bypass(self, self.h, on)
        if state != on:
            self._sync_guards()

    def _lockdown_toggled(self, on: bool) -> None:
        if not on and not confirm_box(self, tr("lockdown.off_confirm"), tr("lockdown.turn_off")):
            self._sync_guards()
            return
        try:
            self.h.set_lockdown(on)
        except Exception as e:  # noqa: BLE001 - e.g. the seal key is unreadable
            QMessageBox.warning(self, tr("app.name"), str(e) or e.__class__.__name__)
        self.note.setText(tr("agent.restart_needed"))
        theme.signals.changed.emit(theme.current())     # this page, chat badges and the Windows checks repaint

    def _sync_guards(self) -> None:
        """Lockdown, internet, auto-approve and bypass as they are in effect now (they move each other)."""
        cfg = self.h.config
        for box, value in ((self.lockdown, cfg.lockdown), (self.internet, cfg.internet),
                           (self.auto, cfg.autoApprove), (self.bypass, self.h.bypass_permissions())):
            box.blockSignals(True)
            box.setChecked(bool(value))
            box.blockSignals(False)
        # Lockdown keeps both off; the bypass switch stays usable and offers to end Lockdown (ask_bypass)
        self.internet.setEnabled(not cfg.lockdown)
        self.auto.setEnabled(not cfg.lockdown)
        self.bypass_note.setVisible(bool(cfg.lockdown))
        self.bypass_note.setStyleSheet(f"color: {theme.current().warn};")

    def save(self) -> None:
        cfg = self.h.config
        mode = "native" if self.native.isChecked() else "docker"
        loosening = ((self.internet.isChecked() and not cfg.internet) or (self.auto.isChecked() and not cfg.autoApprove)
                     or (mode == "native" and cfg.runMode != "native"))
        if loosening and not confirm_box(self, tr("loosen.confirm"), tr("btn.loosen"), danger=True):
            return
        guarded: dict[str, bool] = {}
        if not cfg.lockdown:     # under Lockdown both stay off (their switches are disabled)
            guarded = {"internet": self.internet.isChecked(), "autoApprove": self.auto.isChecked()}
        try:
            # sealed settings go through the seal, or its next check would take a loosening back
            if guarded:
                self.h.save_guarded(**guarded)
        except Exception as e:  # noqa: BLE001 - e.g. the seal key is unreadable
            QMessageBox.warning(self, tr("app.name"), str(e) or e.__class__.__name__)
            return
        self.h.config_store.set(runMode=mode, cpus=self.cpus.value(), memoryMB=self.mem.value())
        self.h.log("settings", f"agent: mode {mode}, internet {self.internet.isChecked()}, "
                               f"autoApprove {self.auto.isChecked()}")
        note = tr("agent.restart_needed")
        if mode != getattr(self.h.components.get("runtime"), "mode", mode):
            note += " " + tr("agent.reopen_for_mode")
        self.note.setText(note)

    def reset(self) -> None:
        runtime = self.h.components.get("runtime")
        if runtime is None:
            self.note.setText(tr("area.unavailable"))
            return
        if confirm_box(self, tr("agent.reset_confirm"), tr("btn.reset_agent"), danger=True):
            self.h.log("settings", "agent reset requested from the app")
            self.bridge.run_async(runtime.reset())


class SecretsPage(QWidget):
    def __init__(self, h: Harness):
        super().__init__()
        self.h = h
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_title(tr("page.secrets")))
        box, bl = card(tr("page.secrets"))
        bl.addWidget(muted_label(tr("secrets.hint")))
        self.list = QListWidget()
        self.list.setIconSize(QSize(22, 22))
        self.list.itemSelectionChanged.connect(self._selection)
        bl.addWidget(self.list, 1)
        self.empty = muted_label(tr("secrets.empty"))
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(self.empty, 1)
        row = QHBoxLayout()
        self.rm = theme.mark(QPushButton(tr("btn.remove")), danger=True)
        self.rm.clicked.connect(self.remove)
        add = theme.mark(QPushButton(tr("btn.add")), primary=True)
        add.clicked.connect(self.add)
        row.addWidget(self.rm)
        row.addStretch()
        row.addWidget(add)
        bl.addLayout(row)
        lay.addWidget(box, 1)
        theme.on_change(self, lambda _c: self.refresh())
        self.refresh()

    def refresh(self) -> None:
        self.list.clear()
        glyph = icons.icon("key", theme.current().accent, 22)
        try:
            names = self.h.secrets.env_names()
        except Exception as e:  # noqa: BLE001 - e.g. the secret store is unreadable
            names = []
            self.empty.setText(str(e) or e.__class__.__name__)
        for name in names:
            QListWidgetItem(glyph, name, self.list)
        self.list.setVisible(bool(names))
        self.empty.setVisible(not names)
        self._selection()

    def _selection(self) -> None:
        self.rm.setEnabled(self.list.currentItem() is not None and bool(self.list.selectedItems()))

    def add(self) -> None:
        name = ask_text(self, tr("page.secrets"), tr("secrets.name"), ok=tr("btn.add"))
        if name is None:
            return
        name = name.strip().upper()
        if not SECRET_NAME.match(name):
            QMessageBox.warning(self, tr("page.secrets"), tr("secrets.bad_name"))
            return
        value = ask_text(self, tr("page.secrets"), f"{name}\n{tr('secrets.value')}", password=True)
        if value:
            self.h.secrets.set("env:" + name, value)
            self.h.log("secrets", f"secret {name} saved")
            self.refresh()

    def remove(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        name = item.text()
        if not confirm_box(self, tr("secrets.remove_confirm", name=name), tr("btn.remove"), danger=True):
            return
        if self.h.secrets.delete("env:" + name):
            self.h.log("secrets", f"secret {name} removed")
        self.refresh()


class ActivityPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 12)
        lay.addWidget(page_title(tr("page.activity")))
        box, bl = card(tr("page.activity"))
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(5000)
        self.view.setStyleSheet("QPlainTextEdit { font-family: Consolas, monospace; font-size: 9pt; border: none; "
                                "padding: 0; }")
        bl.addWidget(self.view)
        lay.addWidget(box, 1)
        for line in h.journal.tail(500):
            self.view.appendPlainText(line)
        bridge.journal_line.connect(self.view.appendPlainText)


class AreaPage(QWidget):
    """A page provided by an area: harness.components["ui.<key>"] = callable(harness, bridge) -> QWidget."""

    def __init__(self, h: Harness, bridge: Bridge, key: str, title: str):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        factory = h.components.get(f"ui.{key}")
        if factory is not None:
            try:
                page = factory(h, bridge)
                polish_buttons(page)
                lay.addWidget(page)
                return
            except Exception as e:  # noqa: BLE001
                h.log("ui", f"{key} page failed: {e!r}")
        lay.addWidget(page_title(title))
        box, bl = card()
        bl.addWidget(muted_label(tr("area.unavailable")))
        lay.addWidget(box)
        lay.addStretch()


# destructive verbs (not bare "chiqish": "Hozir ko'rib chiqish" is "Review now", not "Sign out")
DANGER_WORDS = ("o'chir", "remove", "delete", "удал", "tozala", "clear", "очист", "unut", "forget", "забы",
                "sign out", "log out", "выйти", "uzish", "unpair", "отвяз")


def polish_buttons(root: QWidget) -> None:
    """Area pages build plain buttons; give the main actions the filled style and destructive ones red text."""
    primary = {tr(k) for k in ("btn.save", "btn.start", "btn.add", "tg.login.send_code", "tg.login.confirm",
                               "tg.login.sign_in", "btn.allow")}
    danger = {tr(k) for k in ("btn.remove", "btn.reset_agent", "btn.stop", "tg.ready.logout")}
    for b in root.findChildren(QPushButton):
        text = b.text().replace("&", "")
        if text in primary:
            theme.mark(b, primary=True)
        elif text in danger or any(w in text.lower() for w in DANGER_WORDS):
            theme.mark(b, danger=True)
        b.setCursor(Qt.CursorShape.PointingHandCursor)


class AboutPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge | None = None):
        super().__init__()
        from .. import WEBSITE, __version__

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_title(tr("page.about")))
        box, bl = card()
        head = QVBoxLayout()
        head.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        av = LogoBadge(96)
        head.addWidget(av, 0, Qt.AlignmentFlag.AlignHCenter)
        name = QLabel(tr("app.name"))
        name.setObjectName("BigTitle")
        head.addWidget(name, 0, Qt.AlignmentFlag.AlignHCenter)
        ver = muted_label(f"{tr('about.version')} {__version__} · {h.config.runMode}")
        ver.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        head.addWidget(ver)
        site = QLabel(f'<a href="{WEBSITE}">{WEBSITE.split("//", 1)[1]}</a>')
        site.setObjectName("AboutWebsite")
        site.setOpenExternalLinks(True)
        site.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        head.addWidget(site)
        bl.addSpacing(10)
        bl.addLayout(head)
        text = QLabel(tr("about.text"))
        text.setWordWrap(True)
        text.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        bl.addSpacing(8)
        bl.addWidget(text)
        lay.addWidget(box)
        if bridge is not None:
            from .update_ui import UpdatesCard

            updates, ul = card(tr("update.section"))
            self.updates = UpdatesCard(h, bridge)
            ul.addWidget(self.updates)
            lay.addWidget(updates)
        info, il = card(tr("about.data"))
        path = QLabel(str(h.paths.home))
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        il.addWidget(path)
        diagnostics = QPushButton(tr("about.diagnostics"))
        diagnostics.clicked.connect(lambda: self.export_diagnostics(h))
        il.addWidget(diagnostics)
        if os.name == "nt" and bridge is not None:
            from .diagnostic_share import DiagnosticShare, prepare

            sharing = DiagnosticShare(self)
            share = QPushButton(tr("about.share_diagnostics"))

            def show_sheet(result):
                share.setEnabled(True)
                try:
                    if isinstance(result, BaseException):
                        raise result
                    sharing.show(result, tr("about.diagnostics"))
                except (OSError, RuntimeError, ImportError) as exc:
                    QMessageBox.warning(self, tr("about.share_diagnostics"), str(exc))

            def share_zip():
                share.setEnabled(False)
                bridge.run_async(prepare(h), show_sheet)

            share.clicked.connect(share_zip)
            il.addWidget(share)
        lay.addWidget(info)
        lay.addStretch()

    def export_diagnostics(self, h):
        from ..core.diagnostics import export_diagnostics

        path, _ = QFileDialog.getSaveFileName(self, tr("about.diagnostics"), "dictator-diagnostics.zip", "ZIP (*.zip)")
        if path:
            try:
                export_diagnostics(h, Path(path))
            except OSError as exc:
                QMessageBox.warning(self, tr("about.diagnostics"), str(exc))


# --------------------------------------------------------------------------------------------------------------------
# chat list


class ChatRowDelegate(QStyledItemDelegate):
    """Compact recent conversations. The full preview is available on hover."""

    def sizeHint(self, _option: QStyleOptionViewItem, _index: QModelIndex) -> QSize:  # noqa: N802
        return QSize(160, 37)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        c = theme.current()
        data = index.data(ROW) or {}
        r = QRectF(option.rect).adjusted(0, 1, 0, -1)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if selected or hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c.hover if not selected else ("#2c3642" if c.night else c.accent_soft)))
            p.drawRoundedRect(r, 8, 8)
        center = r.center().y()
        icons.paint(p, data.get("glyph") or "chat", c.text if selected else c.muted, QRectF(r.left() + 11, center - 9, 18, 18))
        right = r.right() - 11
        if badge := data.get("badge"):
            p.setFont(theme.font(8.5, QFont.Weight.DemiBold))
            width = max(18, p.fontMetrics().horizontalAdvance(badge) + 10)
            badge_rect = QRectF(right - width, center - 9, width, 18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c.danger if data.get("alert") else c.badge))
            p.drawRoundedRect(badge_rect, 9, 9)
            p.setPen(QColor(c.page if c.night and data.get("alert") else "#ffffff"))
            p.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, badge)
            right -= width + 6
        elif data.get("pinned"):
            icons.paint(p, "pin", c.muted, QRectF(right - 13, center - 6.5, 13, 13))
            right -= 19
        p.setFont(theme.font(10.5, QFont.Weight.DemiBold if selected else QFont.Weight.Normal))
        p.setPen(QColor(c.text))
        text_rect = QRectF(r.left() + 39, r.top(), max(0, right - r.left() - 39), r.height())
        title = p.fontMetrics().elidedText(data.get("title", ""), Qt.TextElideMode.ElideRight, int(text_rect.width()))
        p.drawText(text_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        p.restore()


class ChatList(QListWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("ChatList")
        self.setItemDelegate(ChatRowDelegate(self))
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setSpacing(0)
        theme.on_change(self, lambda _c: self.viewport().update())


class SidePanel(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("SidePanel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        top = QHBoxLayout()
        self.header_actions = top
        top.setContentsMargins(10, 5, 10, 3)
        top.setSpacing(4)
        self.menu_btn = tool_button("menu", tr("menu.title"), 18, 36)
        top.addWidget(self.menu_btn)
        self.title = QLabel(tr("sidebar.assistant"))
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setObjectName("SidebarTitle")
        top.addWidget(self.title, 1)
        self.compose_btn = tool_button("compose", tr("workspace.compose"), 20, 36)
        top.addWidget(self.compose_btn)
        lay.addLayout(top)
        self.search = SidebarSearch()
        search_row = QHBoxLayout()
        search_row.setContentsMargins(16, 6, 16, 8)
        search_row.addWidget(self.search)
        lay.addLayout(search_row)
        scroll = QScrollArea()
        scroll.setObjectName("SidebarScroll")
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        contents = QWidget()
        sections = QVBoxLayout(contents)
        sections.setContentsMargins(0, 0, 0, 0)
        sections.setSpacing(3)
        scroll.setWidget(contents)
        lay.addWidget(scroll, 1)
        self.shortcuts_bar = QFrame()
        self.shortcuts_bar.setObjectName("SidebarSections")
        shortcuts = QVBoxLayout(self.shortcuts_bar)
        shortcuts.setContentsMargins(12, 10, 12, 4)
        shortcuts.setSpacing(2)
        self.new_row = QPushButton(tr("btn.new_chat"))
        self.new_row.setObjectName("SidebarShortcut")
        shortcuts.addWidget(self.new_row)
        self.shortcuts: dict[str, QPushButton] = {}
        for key, label in (("schedules", "nav.tasks"), ("activity", "page.activity")):
            button = QPushButton(tr(label))
            button.setObjectName("SidebarShortcut")
            button.setIconSize(QSize(17, 17))
            self.shortcuts[key] = button
            shortcuts.addWidget(button)
        shortcuts.addSpacing(9)
        divider = QFrame()
        divider.setObjectName("SidebarDivider")
        divider.setFixedHeight(1)
        shortcuts.addWidget(divider)
        sections.addWidget(self.shortcuts_bar)
        self.projects = LibrarySection("projects")
        sections.addWidget(self.projects)
        self.groups = LibrarySection("groups")
        sections.addWidget(self.groups)
        self.chats_button = SectionToggle(tr("sidebar.recents"))
        recents = QHBoxLayout()
        recents.setContentsMargins(12, 0, 12, 0)
        recents.addWidget(self.chats_button, 0, Qt.AlignmentFlag.AlignLeft)
        recents.addStretch()
        sections.addLayout(recents)
        self.list = ChatList()
        self.recents_body = SectionBody()
        self.recents_body.content.setContentsMargins(12, 0, 12, 0)
        self.recents_body.content.addWidget(self.list)
        sections.addWidget(self.recents_body)
        self.agents = LibrarySection("agents")
        sections.addWidget(self.agents)
        sections.addStretch()
        from .update_ui import UpdateButton

        self.update_btn = UpdateButton()             # "Update Dictator to x.y.z", as Telegram Desktop shows it
        bottom = QHBoxLayout()
        bottom.setContentsMargins(12, 8, 12, 12)
        bottom.addWidget(self.update_btn)
        lay.addLayout(bottom)
        dock = QFrame()
        dock.setObjectName("Dock")
        tabs = QHBoxLayout(dock)
        tabs.setContentsMargins(4, 4, 4, 4)
        tabs.setSpacing(3)
        self.tabs: dict[str, QToolButton] = {}
        for key, glyph, title in (("chat", "chat", "nav.chats"), ("telegram", "plane", "nav.accounts"),
                                  ("settings", "settings", "page.settings")):
            button = QToolButton()
            button.setObjectName("DockTab")
            button.setProperty("glyph", glyph)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setToolTip(tr(title))
            button.setIconSize(QSize(23, 23))
            button.setText(tr(title))
            button.setAccessibleName(tr(title))
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.setFixedHeight(40)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.tabs[key] = button
            tabs.addWidget(button, 1)
        self.indicator = DockIndicator(dock)
        dock_row = QHBoxLayout()
        dock_row.setContentsMargins(20, 0, 20, 16)
        dock_row.addWidget(dock)
        lay.addLayout(dock_row)
        self._icons()
        theme.on_change(self, lambda _c: self._icons())

    def _icons(self) -> None:
        recolor(self.menu_btn)
        recolor(self.compose_btn, theme.current().accent)
        self.new_row.setIcon(icons.icon("compose", theme.current().accent, 17))
        for button in self.tabs.values():
            recolor(button, theme.current().accent if button.isChecked() else theme.current().muted)
        for key, button in self.shortcuts.items():
            button.setIcon(icons.icon(PAGE_LOOK[key][1], theme.current().accent, 16))
        self.search.update()


# --------------------------------------------------------------------------------------------------------------------
# drawer


class DrawerRow(QPushButton):
    def __init__(self, glyph: str, text: str):
        super().__init__(text)
        self.glyph = glyph
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(22, 22))
        self.setMinimumHeight(44)
        self.restyle()
        theme.on_change(self, lambda _c: self.restyle())

    def restyle(self) -> None:
        c = theme.current()
        self.setIcon(icons.icon(self.glyph, c.muted, 22))
        self.setStyleSheet(f"QPushButton {{ text-align: left; color: {c.text}; font-weight: 600; padding: 8px 20px; "
                           f"border: none; border-radius: 10px; }} QPushButton:hover {{ background: {c.hover}; }}"
                           f"QPushButton[focusVisible=\"true\"] {{ background: {c.hover}; border: none; "
                           f"border-left: 3px solid {c.accent}; padding-left: 17px; }}")


class Drawer(QWidget):
    """Slide-in menu over the window with a dimmed backdrop; a click outside or Esc closes it. It slides in over
    200 ms (ease-out) and back out over 150 ms (ease-in) while the backdrop fades; with Windows animations off it
    just appears and goes."""

    OPEN_MS, CLOSE_MS = 200, 150

    WIDTH = 300

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.hide()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)    # so Esc reaches keyPressEvent right after opening
        self.trigger: QWidget | None = None                # focus goes back here when the drawer closes
        self.panel = QFrame(self)
        self.panel.setObjectName("Drawer")
        self.panel.setFixedWidth(self.WIDTH)
        self.lay = QVBoxLayout(self.panel)
        self.lay.setContentsMargins(0, 0, 0, 12)
        self.lay.setSpacing(0)
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(20, 22, 16, 14)
        hl.addWidget(LogoBadge(54))
        hl.addSpacing(10)
        self.name = QLabel(tr("app.name"))
        self.name.setObjectName("TopTitle")
        self.status = muted_label()
        hl.addWidget(self.name)
        hl.addWidget(self.status)
        self.lay.addWidget(head)
        sep = QFrame()
        sep.setFixedHeight(1)
        sep.setObjectName("Sep")
        self.lay.addWidget(sep)
        self.lay.addSpacing(6)
        self._anim = QVariantAnimation(self, startValue=0.0, endValue=1.0)
        self._anim.valueChanged.connect(self._advance_slide)
        self._anim.finished.connect(self._settled)
        self._shade = 0.0                                  # 0 = closed, 1 = open: panel offset and backdrop alpha
        self.closing = False
        self.exposure = None
        theme.on_change(self, lambda _c: self._restyle())
        self._restyle()

    def _restyle(self) -> None:
        c = theme.current()
        self.panel.setStyleSheet(f"#Drawer {{ background: {c.window}; }} #Sep {{ background: {c.divider}; }}")

    def add_row(self, row: QWidget) -> None:
        self.lay.addWidget(row)

    def finish(self, footer: str) -> None:
        self.lay.addStretch()
        foot = muted_label(footer)
        foot.setContentsMargins(20, 0, 20, 0)
        self.lay.addWidget(foot)

    def _advance_slide(self, t):
        position, speed = spring(t)
        if self.exposure is not None:
            self.exposure.advance(speed * abs(self._distance))
        self._step(self._origin + self._distance * position)

    def _step(self, value) -> None:
        self._shade = float(value)
        self.panel.move(round(-self.WIDTH * (1.0 - self._shade)), 0)
        self.update()

    def _settled(self) -> None:
        self.panel.setGraphicsEffect(None)
        self.exposure = None
        if self.closing:
            self.closing = False
            self.hide()

    def _slide(self, to: float, ms: int) -> None:
        self._anim.stop()
        if theme.reduced_motion():
            self._step(to)
            self._settled()
            return
        if self.exposure is None:
            self.exposure = SlideExposure(self.panel)
            self.panel.setGraphicsEffect(self.exposure)
        self._origin, self._distance = self._shade, to - self._shade
        self._anim.setDuration(max(75, round(ms * abs(self._distance))))
        self._anim.start()

    def open(self) -> None:
        if not self.isVisible():
            self._step(0.0)
        self.closing = False
        self.setGeometry(self.parentWidget().rect())
        self.panel.setFixedHeight(self.height())
        self.show()
        self.raise_()
        self._slide(1.0, self.OPEN_MS)
        self.setFocus(Qt.FocusReason.PopupFocusReason)

    def close_drawer(self) -> None:
        if not self.isVisible() or self.closing:
            return
        self.closing = True
        if self.trigger is not None and self.trigger.isVisible():
            self.trigger.setFocus(Qt.FocusReason.PopupFocusReason)
        self._slide(0.0, self.CLOSE_MS)

    def _focusable(self) -> list[QWidget]:
        return [w for w in self.panel.findChildren(QWidget)
                if w.isVisible() and w.isEnabled() and w.focusPolicy() & Qt.FocusPolicy.TabFocus]

    def focusNextPrevChild(self, forward: bool) -> bool:  # noqa: N802 - Tab stays inside the open drawer
        items = self._focusable()
        if not items:
            return True
        current = QApplication.focusWidget()
        i = items.index(current) if current in items else (-1 if forward else 0)
        items[(i + (1 if forward else -1)) % len(items)].setFocus(Qt.FocusReason.TabFocusReason)
        return True

    def paintEvent(self, _e: QPaintEvent) -> None:  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, round(90 * self._shade)))
        p.end()

    def mousePressEvent(self, e) -> None:  # noqa: N802
        if not self.panel.geometry().contains(e.position().toPoint()):
            self.close_drawer()

    def keyPressEvent(self, e) -> None:  # noqa: N802
        if e.key() == Qt.Key.Key_Escape:
            self.close_drawer()
        else:
            super().keyPressEvent(e)


class ToggleRow(QWidget):
    """A drawer row with a switch on the right (night mode)."""

    def __init__(self, glyph: str, text: str, checked: bool, on_toggle: Callable[[bool], None]):
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(44)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(24, 0, 18, 0)
        lay.setSpacing(0)
        self.glyph = QLabel()
        self.glyph_name = glyph
        lay.addWidget(self.glyph)
        lay.addSpacing(6)
        lbl = QLabel(text)
        lbl.setStyleSheet("font-weight: 600;")
        lay.addWidget(lbl, 1)
        self.box = Switch()
        self.box.setChecked(checked)
        self.box.toggled.connect(on_toggle)
        lay.addWidget(self.box)
        theme.on_change(self, lambda _c: self._icon())
        self._icon()

    def _icon(self) -> None:
        self.glyph.setPixmap(icons.pixmap(self.glyph_name, theme.current().muted, 22, self.devicePixelRatioF() or 1))

    def mousePressEvent(self, _e) -> None:  # noqa: N802
        self.box.toggle()


# --------------------------------------------------------------------------------------------------------------------
# window


class MainWindow(QMainWindow):
    """Conversations on the left — desktop chats, the Telegram bot chat and chats from other apps, newest first —
    under the pinned "Scheduled tasks" and "Activity" rows. Any chat can be pinned too: pinned chats sit right under
    those rows, newest pin first, and stay there whatever comes in. Every setting lives in Settings (☰ → Settings),
    which also runs the step-by-step setup guide."""

    PINNED = ("schedules", "activity")
    SETTINGS = ("settings", "home", "model", "agent", "telegram", "bot", "dictation", "windows", "memory", "skills",
                "secrets", "about", "calendar", "phone", "appearance")

    def __init__(self, h: Harness, bridge: Bridge):
        super().__init__()
        self.h, self.bridge = h, bridge
        self.setWindowTitle(tr("app.name"))
        self.resize(1180, 780)
        self.setMinimumSize(760, 520)
        app = QApplication.instance()
        if app is not None and not app.styleSheet():
            theme.apply(app)
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(1)
        self.split = split
        self.side = SidePanel()
        self.side.setMinimumWidth(260)
        self.side.setMaximumWidth(480)
        self.settings_side_width = 272
        self.side_width = 350                          # what the user chose (dragging the divider)
        self.nav = self.side.list
        self.stack = QStackedWidget()
        from .appearance import AppearancePage, SettingsSidebar

        self.rail = QStackedWidget()
        self.rail.setMinimumWidth(self.side.minimumWidth())
        self.rail.setMaximumWidth(self.side.maximumWidth())
        self.rail.addWidget(self.side)
        self.mac_sidebar = SettingsSidebar(self.show_page)
        self.rail.addWidget(self.mac_sidebar)
        split.addWidget(self.rail)
        split.addWidget(self.stack)
        split.setStretchFactor(1, 1)
        split.setSizes([350, 830])
        split.splitterMoved.connect(self._save_side_width)
        from .monitor_panel import ConversationStage, MonitorPanel

        stage = ConversationStage(split)
        root.addWidget(stage)
        self.setCentralWidget(central)
        self.last_journal = ("", 0.0)
        self.keys: list[str] = []                     # one per chat-list row: the pinned pages, then "chat:<id>"
        self.titles: dict[str, str] = {}
        self.shells: dict[str, SettingsShell] = {}    # the pinned pages
        self.pages: dict[str, ChatPage] = {}          # chat id -> page (built when first opened)
        self.holders: dict[str, QWidget] = {}
        self.unread: dict[str, int] = {}
        self._saved: dict[str, list[dict]] = {}       # history of chats not opened yet (read once, not every tick)
        self._mtimes: dict[str, float] = {}           # chat id -> its history file's mtime (talks that go on elsewhere)
        from .telegram_workspace import TelegramWorkspace
        self.telegram_workspace = TelegramWorkspace(self)
        h.components["telegram_workspace"] = self.telegram_workspace.handle
        h.components["desktop_intent"] = self.desktop_intent
        self.history = h.components.get("history")
        self.pins: list[str] = self._load_pins()      # pinned chats, top first (pinned-chats.json)
        pinned: list[tuple[str, str, QWidget]] = [
            ("schedules", tr("page.schedules"), _schedules_page(h, bridge, self)),
            ("activity", tr("page.activity"), ActivityPage(h, bridge)),
        ]
        for key, title, widget in pinned:
            item = QListWidgetItem(title, self.nav)
            item.setHidden(True)  # visible as a full search result when the user filters the list
            color, glyph = PAGE_LOOK[key]
            item.setData(ROW, {"title": title, "color": color, "glyph": glyph, "letter": "", "pinned": True})
            shell = SettingsShell(key, title, widget)
            self.shells[key] = shell
            self.stack.addWidget(shell)
            self.keys.append(key)
            self.titles[key] = title
        from .model_page import ModelPage
        from .settings_page import SettingsArea

        sections: list[tuple[str, str, QWidget]] = [
            ("calendar", tr("page.calendar"), AreaPage(h, bridge, "calendar", tr("page.calendar"))),
            ("phone", tr("page.phone"), AreaPage(h, bridge, "phone", tr("page.phone"))),
            ("model", tr("page.model"), ModelPage(h, bridge)),
            ("agent", tr("page.agent"), AgentPage(h, bridge)),
            ("memory", tr("page.memory"), AreaPage(h, bridge, "memory", tr("page.memory"))),
            ("skills", tr("page.skills"), AreaPage(h, bridge, "packs", tr("page.skills"))),
            ("secrets", tr("page.secrets"), SecretsPage(h)),
            ("telegram", tr("page.telegram"), AreaPage(h, bridge, "telegram", tr("page.telegram"))),
            ("bot", tr("page.bot"), AreaPage(h, bridge, "bot", tr("page.bot"))),
            ("dictation", tr("page.dictation"), AreaPage(h, bridge, "dictation", tr("page.dictation"))),
            ("windows", tr("page.windows"), AreaPage(h, bridge, "winctl", tr("page.windows"))),
            ("appearance", tr("page.appearance"), AppearancePage()),
            ("about", tr("page.about"), AboutPage(h, bridge)),
        ]
        self.settings = SettingsArea(self, h, bridge, sections)
        self.stack.addWidget(self.settings)
        pane_slide = PageSlide(self.stack)
        self.pane_motion = StackMotion(self.stack, pane_slide, lambda page: int(page is self.settings))
        self.settings_motion = StackMotion(self.settings, pane_slide)
        self.projects = h.chat_projects
        self.agent_hub = h.components.get("automation")
        self.side.projects.create.connect(self.new_project)
        self.side.projects.open_chat.connect(self.open_library_chat)
        self.side.projects.project_chat.connect(self.new_project_chat)
        self.side.projects.move_chat.connect(self._project_menu)
        self.side.projects.rename_project.connect(self.rename_project)
        self.side.projects.remove_project.connect(self.remove_project)
        self.side.agents.create.connect(self.new_agent)
        self.side.groups.create.connect(self.edit_group)
        self.side.groups.open_chat.connect(self.open_library_chat)
        self.side.groups.profile.connect(self.library_profile_menu)
        self.side.agents.profile.connect(self.library_profile_menu)
        self.side.agents.open_chat.connect(self.open_library_chat)
        self._last_chat = LOCAL_CHAT
        self._temp_chat = None
        self._floating_geometry = None
        self.side.compose_btn.clicked.connect(self.compose_menu)
        self.side.new_row.clicked.connect(self.new_chat)
        self.side.chats_button.toggled.connect(self._show_recents)
        self.side.chats_button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.side.chats_button.customContextMenuRequested.connect(self.recents_menu)
        self.side.tabs["chat"].clicked.connect(self._return_to_chat)
        self.side.tabs["telegram"].clicked.connect(lambda: self._open_dock_settings("telegram"))
        self.side.tabs["settings"].clicked.connect(lambda: self._open_dock_settings(None))
        for key, button in self.side.shortcuts.items():
            button.clicked.connect(lambda _checked=False, k=key: self.show_page(k))
        self.stack.currentChanged.connect(self._sync_dock)
        self.stack.currentChanged.connect(self.discard_inactive_temp)
        self.settings.currentChanged.connect(self._sync_dock)
        self.side.update_btn.clicked.connect(self.open_update)
        self._mtimes = self._scan_chats()
        for chat in reversed(self._saved_chats() or [LOCAL_CHAT]):
            self._insert_chat(chat)
        for chat in (*self.history.named_chats(), *self.history.drafts.chats()) if self.history else ():
            if chat not in self.holders:
                self._insert_chat(chat)
        for chats in self.projects.folders.values():
            for chat in chats:
                if chat not in self.holders:
                    self._insert_chat(chat)
        if any("chat:" + c not in self.keys for c in self.pins):   # a pinned chat's history is gone
            self.pins = [c for c in self.pins if "chat:" + c in self.keys]
            self._save_pins()
        self.nav.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.nav.customContextMenuRequested.connect(self._row_menu)
        self.nav.currentRowChanged.connect(self._row_changed)
        self.side.search.textChanged.connect(self._filter)
        self.side.menu_btn.clicked.connect(self.open_drawer)
        self.monitor_panel = MonitorPanel(h, central, self.side, stage)
        self.drawer = Drawer(central)
        self.drawer.trigger = self.side.menu_btn
        self._build_drawer()
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda: (
            self.mac_sidebar.search if self.rail.currentWidget() is self.mac_sidebar else self.side.search).setFocus())
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.new_chat)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=lambda: self.show_page("settings"))
        QShortcut(QKeySequence("Esc"), self.side.search, activated=self.side.search.clear,
                  context=Qt.ShortcutContext.WidgetShortcut)
        bridge.status_changed.connect(lambda _st: self.refresh_rows())
        bridge.journal_line.connect(self._journal)
        theme.on_change(self, lambda c: (theme.dark_title_bar(self, c.night), self._sync_dock()))
        h.deliverers.append(self._deliver)
        self._timer = QTimer(self, interval=3000)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self.nav.setCurrentRow(self.keys.index("chat:" + self._newest_chat()))
        self.refresh_rows()

    # chats ----------------------------------------------------------------------------------------------------------
    @property
    def chat(self) -> ChatPage:
        """The open chat, or the newest desktop one (older callers used a single chat page)."""
        row = self.nav.currentRow()
        key = self.keys[row] if 0 <= row < len(self.keys) else ""
        return self._page(key[5:] if key.startswith("chat:") else self._newest_chat())

    def chat_ids(self) -> list[str]:
        return [k[5:] for k in self.keys if k.startswith("chat:")]

    def _newest_chat(self) -> str:
        """The newest desktop chat by its last message, pinned or not (a new one when only bot or app chats are
        left). Rows of equal age keep their order, so it is the top one of those."""
        local = [c for c in self.chat_ids() if chat_source(c) == "desktop"]
        if local:
            return max(local, key=self._last_at)
        chat = f"local-{int(time.time() * 1000)}"
        self._insert_chat(chat)
        return chat

    def _insert_chat(self, chat: str, row: int | None = None) -> None:
        """A row (newest first, under the pinned pages and chats) and an empty holder; the page is built when first
        opened."""
        row = self._slot(chat) if row is None else row
        holder = QWidget()
        QVBoxLayout(holder).setContentsMargins(0, 0, 0, 0)
        self.holders[chat] = holder
        item = QListWidgetItem()
        glyph = chat_glyph(chat)
        item.setData(ROW, {"title": "", "color": chat_color(chat), "glyph": glyph, "letter": "" if glyph else "D"})
        self.nav.insertItem(row, item)
        self.stack.addWidget(holder)
        self.keys.insert(row, "chat:" + chat)

    def _page(self, chat: str) -> ChatPage:
        page = self.pages.get(chat)
        if page is None:
            page = ChatPage(self.h, self.bridge, chat, on_activity=lambda c=chat: self._chat_activity(c),
                            on_new=lambda: self.new_chat_from(chat), on_delete=lambda c=chat: self.delete_chat(c),
                            on_pin=lambda c=chat: self.toggle_pin(c), is_pinned=lambda c=chat: c in self.pins,
                            open_page=self.show_page, open_monitors=self.monitor_panel.toggle)
            if chat_source(chat) == "desktop":
                profile = page.more.menu().addMenu(tr("workspace.profile"))
                page.more.menu().addAction(tr("calls.title"), lambda: self.open_call_notes(page))
                page.more.menu().addAction(tr("cards.library"), lambda: self.open_card_library(page))
                profile.aboutToShow.connect(lambda: self.fill_chat_profile(chat, profile))
                listing = page.more.menu().addMenu(tr("tg.show_in_dialogues"))
                listing.aboutToShow.connect(lambda: self.fill_account_listing(chat, listing))
                rename_action = page.more.menu().addAction(tr("workspace.rename_chat"), lambda: self.rename_chat(chat))
                page.more.menu().insertAction(page.pin_action, rename_action)

                def fill_project_menu():
                    page.move_menu.clear()
                    self._move_menu(chat, page.move_menu)
                page.move_menu.aboutToShow.connect(fill_project_menu)
                page.move_menu.menuAction().setVisible(True)
            self.pages[chat] = page
            menu = page.more.menu()
            menu.addAction(tr("visits.title"), self.show_navigation)
            menu.addAction(tr("chat.temporary"), self.new_temporary_chat)
            floating = menu.addAction(tr("chat.float"), self.toggle_floating)
            menu.aboutToShow.connect(lambda: floating.setText(tr("chat.dock" if self._floating_geometry else "chat.float")))
            sound = menu.addAction(tr("chat.sound"))
            sound.setCheckable(True)
            menu.aboutToShow.connect(lambda: sound.setChecked(bool(self.h.chat_ui.value.get("reply_sound"))))
            sound.triggered.connect(lambda checked: self.h.chat_ui.update(lambda d: {**d, "reply_sound": checked}))
            if chat_source(chat) in ("group", "agent"):
                page.more.menu().addAction(tr("workspace.profile"), lambda: self.edit_profile(chat))
            self.holders[chat].layout().addWidget(page)
        return page

    def _messages(self, chat: str) -> list[dict]:
        page = self.pages.get(chat)
        if page is not None:
            return page.messages
        if chat not in self._saved:
            self._saved[chat] = self.history.messages(chat) if self.history else []
        return self._saved[chat]

    def _scan_chats(self) -> dict[str, float]:
        """Saved conversations on disk: chat id -> mtime of its history file (a cheap look, no file is read)."""
        folder = getattr(self.history, "folder", None)
        out: dict[str, float] = {}
        if folder is None:
            return out
        try:
            with os.scandir(folder) as entries:
                for e in entries:
                    if e.name.endswith(".json") and e.is_file():
                        out[e.name[:-5]] = e.stat().st_mtime
        except OSError:
            pass
        return out

    def _file_mtime(self, chat: str) -> float | None:
        folder = getattr(self.history, "folder", None)
        try:
            return os.stat(os.path.join(folder, chat + ".json")).st_mtime if folder is not None else None
        except OSError:
            return None

    def _saved_chats(self) -> list[str]:
        """Every saved conversation, newest first: the desktop ones and those held through the bot or another app."""
        found: list[tuple[str, float]] = []
        for chat, mtime in self._mtimes.items():
            msgs = self.history.messages(chat) if self.history else []
            if msgs:
                self._saved[chat] = msgs
                found.append((chat, float(msgs[-1].get("at") or mtime)))
        return [c for c, _at in sorted(found, key=lambda x: x[1], reverse=True)]

    def _sync_chats(self) -> None:
        """A conversation went on outside this window (the Telegram bot, another app): show what changed on disk."""
        if not self.history:
            return
        seen = self._scan_chats()
        for chat, mtime in seen.items():
            if self._mtimes.get(chat) == mtime:
                continue
            page = self.pages.get(chat)
            if page is not None and page.busy:            # our own turn is writing it; the page reports when done
                continue
            self._mtimes[chat] = mtime
            msgs = self.history.messages(chat)
            if not msgs:                                  # cleared or being deleted
                continue
            self._saved[chat] = msgs
            if chat not in self.holders:
                self._insert_chat(chat)
            elif page is not None:
                page.reload(msgs)
            self._chat_activity(chat)
        for chat in set(self._mtimes) - set(seen):
            self._mtimes.pop(chat, None)

    def _tick(self) -> None:
        self._sync_chats()
        if self.isVisible() and not self.isMinimized():  # in the tray nothing shows; showEvent catches up
            if not self.telegram_workspace.compact:
                self.refresh_rows()
            self.monitor_panel.check_dashboard_edit()

    def compose_menu(self):
        button = self.side.compose_btn
        menu = QMenu(button)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        color = theme.current().accent
        for glyph, key, callback in (("compose", "btn.new_chat", self.new_chat),
                                     ("folder_add", "workspace.new_project", self.new_project),
                                     ("person_add", "workspace.new_agent", self.new_agent)):
            menu.addAction(icons.icon(glyph, color, 17), tr(key), callback)
        menu.popup(button.mapToGlobal(QPoint(0, button.height() + 3)))

    def new_chat(self) -> None:
        """Open a fresh desktop chat at the top; an untouched empty one is reused instead of piling up."""
        saved_drafts = self.history.drafts.chats() if self.history else []
        for chat in self.chat_ids():
            page = self.pages.get(chat)
            if (chat_source(chat) == "desktop" and self.projects.owner(chat) is None and not self._messages(chat)
                    and not (self.history and (self.history.custom_title(chat) or chat in saved_drafts))
                    and not (page and (page.busy or page.input.toPlainText() or page.attachments))):
                self.show_page("chat:" + chat)
                return
        stamp = int(time.time() * 1000)
        while f"local-{stamp}" in self.holders:
            stamp += 1
        chat = f"local-{stamp}"
        self._insert_chat(chat)
        self.show_page("chat:" + chat)

    def new_chat_from(self, chat: str) -> None:
        project = self.projects.owner(chat)
        if project is None:
            self.new_chat()
        else:
            self.new_project_chat(project)

    def show_navigation(self):
        from .navigation_history import NavigationSheet

        sheet = NavigationSheet(self)
        sheet.finished.connect(sheet.deleteLater)
        sheet.present()

    def open_card_library(self, page):
        from .card_library import CardLibrarySheet

        sheet = CardLibrarySheet(self, page)
        sheet.finished.connect(sheet.deleteLater)
        sheet.present()

    def open_call_notes(self, page):
        from .call_notes import CallNotebook

        sheet = CallNotebook(self, page)
        sheet.finished.connect(sheet.deleteLater)
        sheet.present()

    def new_temporary_chat(self):
        from uuid import uuid4

        if self._temp_chat is None:
            self._temp_chat = "temp-" + uuid4().hex
        self.open_library_chat(self._temp_chat)

    def discard_inactive_temp(self, *_):
        chat = self._temp_chat
        if chat and self.stack.currentWidget() is not self.holders.get(chat):
            self._temp_chat = None
            QTimer.singleShot(0, self, lambda: self.delete_chat(chat, ask=False))

    def toggle_floating(self):
        if self.telegram_workspace.surface:
            self.telegram_workspace.request_return()
            return
        if self._floating_geometry is None:
            self._floating_geometry = (self.saveGeometry(), self.minimumSize(), self.rail.isVisible())
            self.monitor_panel.dismiss()
            self.rail.currentWidget().hide()
            self.rail.hide()
            self.setMinimumSize(320, 300)
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            self.showNormal()
            self.resize(510, 600)
        else:
            geometry, minimum, sidebar = self._floating_geometry
            self._floating_geometry = None
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
            self.setMinimumSize(minimum)
            self.rail.setVisible(sidebar)
            self.rail.currentWidget().show()
            self.restoreGeometry(geometry)
        self.chat.dock_handle.setVisible(self._floating_geometry is not None)
        self.show()
        self.raise_()
        self.activateWindow()

    async def desktop_intent(self, action, chat, text):
        def open_in_window(reply):
            target = chat or self._newest_chat()
            self.open_library_chat(target)
            page = self.pages.get(target)
            if not page:
                reply({"error": "The conversation is unavailable."})
                return
            if action == "draft":
                cursor = page.input.textCursor()
                cursor.movePosition(cursor.MoveOperation.End)
                cursor.insertText(("\n" if page.input.toPlainText() else "") + text)
                page.input.setTextCursor(cursor)
                page.flush_draft()
                page.input.setFocus()
            reply({"chat": target, "opened": True, "draft": action == "draft"})
        return await self.bridge.ask_ui(open_in_window)

    def open_library_chat(self, chat: str) -> None:
        if chat not in self.holders:
            self._insert_chat(chat)
        self.show_page("chat:" + chat)

    def new_project(self, chat=None):
        name = ask_text(self, tr("workspace.new_project"), tr("workspace.name"),
                        ok=tr("workspace.create"), hint=tr("workspace.project_hint"))
        if not name or not name.strip():
            return
        try:
            name = self.projects.add(name)
            self.side.projects.head.setChecked(True)
            if chat:
                self.move_chat(chat, name)
            elif members := self.projects.folders[name]:
                self.open_library_chat(members[0])
            else:
                self.new_project_chat(name)
        except OSError as exc:
            QMessageBox.warning(self, tr("workspace.projects"), str(exc))

    def new_project_chat(self, project):
        from uuid import uuid4

        chat = "local-" + uuid4().hex[:20]
        self.projects.move(chat, project)
        self.open_library_chat(chat)

    def new_agent(self):
        if self.agent_hub is None:
            QMessageBox.information(self, tr("workspace.agents"), tr("chat.agent_missing"))
            return
        dialog = AgentEditor(self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.create_agent(dialog.name.text(), dialog.instructions.toPlainText())
        finally:
            dialog.deleteLater()

    def create_agent(self, name, instructions):
        from ..automation.common import AutomationError

        try:
            agent = self.agent_hub.agents.create(name, instructions)
        except (AutomationError, OSError) as exc:
            QMessageBox.warning(self, tr("workspace.new_agent"), str(exc))
            return
        self.side.agents.head.setChecked(True)
        self.open_library_chat(agent.chat_key)

    def library_profile_menu(self, chat, position):
        menu = QMenu(self)
        menu.addAction(tr("workspace.profile"), lambda: self.edit_profile(chat))
        if self.agent_hub and (agent := self.agent_hub.agents.for_session(chat)):
            menu.addAction(tr("access.menu"), lambda: self.open_agent_access(agent))
            menu.addAction(tr("agent.sticker"), lambda: self.agent_sticker(chat))
        menu.addAction(tr("workspace.remove"), lambda: self.remove_profile(chat))
        menu.exec(position)
        menu.deleteLater()

    def agent_sticker(self, chat):
        from .agent_sticker import install
        path, _ = QFileDialog.getOpenFileName(self, tr("agent.sticker"), "", "GIF, WebP, PNG (*.gif *.webp *.png)")
        if path:
            try:
                install(self.h, chat, path)
                self.refresh_rows()
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, tr("agent.sticker"), str(exc))

    def open_agent_access(self, agent):
        from .agent_access import AgentAccessSheet

        sheet = AgentAccessSheet(self, agent)
        sheet.finished.connect(sheet.deleteLater)
        sheet.present()

    def edit_profile(self, chat):
        if not self.agent_hub:
            return
        if chat_source(chat) == "group":
            if group := self.agent_hub.groups.find(chat[6:]):
                self.edit_group(group)
        elif agent := self.agent_hub.agents.for_session(chat):
            self.agent_editor(agent)

    def agent_editor(self, agent=None):
        from ..automation.common import AutomationError

        dialog = AgentEditor(self, agent)
        if agent:
            routines = self.agent_routines(agent.id)
            dialog.body.addWidget(sheet_label(tr("workspace.procedures")))
            entries = QListWidget()
            entries.setMaximumHeight(85)
            entries.addItems([r.title or str(r.id) for r in routines] or [tr("workspace.no_procedures")])
            dialog.body.addWidget(entries)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                fields = dict(name=dialog.name.text(), instructions=dialog.instructions.toPlainText())
                if agent:
                    result = self.agent_hub.agents.update(agent.id, **fields)
                else:
                    result = self.agent_hub.agents.create(**fields)
                self.refresh_rows()
                return result
        except (AutomationError, OSError) as exc:
            QMessageBox.warning(self, tr("workspace.agents"), str(exc))
        finally:
            dialog.deleteLater()

    def agent_routines(self, agent_id):
        hub = self.agent_hub
        return [item for item in (*hub.automations.all, *hub.hooks.all) if item.agent == agent_id]

    def edit_group(self, group=None):
        from ..automation.common import AutomationError
        from .group_editor import GroupEditor

        if not self.agent_hub:
            QMessageBox.information(self, tr("workspace.groups"), tr("chat.agent_missing"))
            return
        values = vars(group).copy() if group else {}
        while True:
            dialog = GroupEditor(self, self.agent_hub.agents.visible(), values, editing=bool(group))
            result = dialog.exec()
            values = dialog.values()
            dialog.deleteLater()
            if result == GroupEditor.ADD_AGENT:
                if created := self.agent_editor():
                    values["members"].append(created.id)
                continue
            if result != QDialog.DialogCode.Accepted:
                return
            try:
                groups = self.agent_hub.groups
                saved = groups.update(group.id, **values) if group else groups.create(**values)
            except (AutomationError, OSError) as exc:
                QMessageBox.warning(self, tr("workspace.groups"), str(exc))
                continue
            self.side.groups.head.setChecked(True)
            self.open_library_chat(saved.chat_key)
            self.refresh_rows()
            return

    def remove_profile(self, chat):
        hub = self.agent_hub
        if not hub:
            return
        if chat_source(chat) == "group":
            store = hub.groups
            record = store.find(chat[6:])
            if not record:
                return
            message = tr("workspace.remove_group_q", name=record.name)
        else:
            store = hub.agents
            record = store.for_session(chat)
            if not record:
                return
            message = tr("workspace.agent_impact", name=record.name, routines=len(self.agent_routines(record.id)),
                         loops=sum(x.agent == record.id for x in hub.loops.store.items),
                         goals=sum(str(x.agent) == str(record.id) for x in hub.goals.goals.values()),
                         groups=sum(record.id in x.members for x in hub.groups.all))
        if confirm_box(self, message, tr("workspace.remove"), danger=True):
            store.remove(record.id)
            self.refresh_rows()

    def _move_menu(self, chat, menu):
        current = self.projects.owner(chat)
        for name in self.projects.folders:
            action = menu.addAction(name.replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(name == current)
            action.triggered.connect(lambda _=False, target=name: self.move_chat(chat, target))
        if current:
            menu.addAction(tr("workspace.unfile"), lambda: self.move_chat(chat, None))
        if self.projects.folders:
            menu.addSeparator()
        menu.addAction(tr("workspace.new_project"), lambda: self.new_project(chat))

    def move_chat(self, chat, name):
        self.projects.move(chat, name)
        if chat in self.pages:
            self.pages[chat].show_header()
        self.refresh_rows()

    def display_chat_name(self, chat, messages):
        if chat_source(chat) == "temporary":
            return tr("chat.temporary")
        return chat_name(chat, messages, self.history)

    def fill_chat_profile(self, chat, menu):
        menu.clear()
        profile = self.h.chat_profiles.get(chat)
        if peer := profile.get("peer"):
            menu.addAction(tr("workspace.linked", name=peer["title"])).setEnabled(False)
            menu.addAction(tr("workspace.clear_link"), lambda: self.h.chat_profiles.set(chat, peer=None))
        choose = menu.addMenu(tr("workspace.assistant"))
        agents = self.agent_hub.agents.visible() if self.agent_hub else []
        suggestions = self.h.chat_profiles.suggested_agents(agents, self._messages(chat), self.history.custom_title(chat) if self.history else "")
        if suggestions:
            suggested = menu.addMenu(tr("workspace.suggested_agents"))
            for agent in suggestions:
                action = suggested.addAction(agent.name.replace("&", "&&"))
                action.setToolTip(agent.instructions[:220])
                action.triggered.connect(lambda _, n=agent.id: self.h.chat_profiles.set(chat, agent=n))
        for number, title in [(None, tr("workspace.default_agent")), *((a.id, a.name) for a in agents)]:
            action = choose.addAction(title.replace("&", "&&"))
            action.setCheckable(True)
            action.setChecked(number == profile.get("agent"))
            action.triggered.connect(lambda _, n=number: self.h.chat_profiles.set(chat, agent=n))

    def fill_account_listing(self, chat, menu):
        menu.clear()
        group = self.h.components.get("telegram_accounts")
        for account in group.members if group else ():
            key = account.known_id
            if key:
                action = menu.addAction((account.display or str(key)).replace("&", "&&"))
                action.setCheckable(True)
                action.setChecked(chat in self.h.chat_profiles.listed(key))
                action.triggered.connect(lambda checked, uid=key: self.h.chat_profiles.show_in_account(chat, uid, checked))
        if menu.isEmpty():
            menu.addAction(tr("tg.no_linked_account")).setEnabled(False)

    def open_peer_assistant(self, account, peer, message=None, attachment=None):
        chat = self.h.chat_profiles.link(account, peer["id"], peer.get("title", str(peer["id"])))
        if self.history and not self.history.custom_title(chat):
            self.history.rename(chat, str(peer.get("title") or peer["id"]))
        self.open_library_chat(chat)
        if message:
            author = message.get("from", "")
            text = message.get("text") or message.get("media") or ""
            self.chat.quote_message(f"{author} · #{message['id']}\n{text}")
        if attachment:
            existing = self.chat.attachments
            if len(existing) >= MAX_FILES or sum(f["size"] for f in existing) + attachment["size"] > MAX_FILE_BYTES:
                self.chat._update_files([attachment["name"]])
            else:
                existing.append(attachment)
                self.chat._update_files()

    def rename_chat(self, chat):
        if self.history is None:
            return
        name = ask_text(self, tr("workspace.rename_chat"), tr("workspace.name"),
                        self.display_chat_name(chat, self._messages(chat)))
        if name is not None:
            self.history.rename(chat, name)
            self._refresh_library()

    def _refresh_library(self):
        for page in self.pages.values():
            page.show_header()
        self.refresh_rows()

    def rename_project(self, project):
        name = ask_text(self, tr("workspace.rename_project"), tr("workspace.name"), project)
        if name is None or not name.strip():
            return
        try:
            self.projects.rename(project, name)
        except ValueError:
            QMessageBox.information(self, tr("workspace.projects"), tr("workspace.duplicate_project"))
            return
        self._refresh_library()

    def remove_project(self, project):
        if confirm_box(self, tr("workspace.remove_explanation", name=project),
                       tr("workspace.remove_project"), danger=True):
            self.projects.remove(project)
            self._refresh_library()

    def _project_menu(self, chat, pos):
        menu = QMenu(self)
        menu.addAction(tr("workspace.rename_chat"), lambda: self.rename_chat(chat))
        self._move_menu(chat, menu.addMenu(tr("workspace.move")))
        menu.exec(pos)
        menu.deleteLater()

    def delete_chat(self, chat: str, ask: bool = True) -> None:
        if ask and not confirm_box(self, tr("chat.delete.confirm"), tr("chat.delete"), danger=True):
            return
        key = "chat:" + chat
        if key not in self.keys:
            return
        if self._temp_chat == chat:
            self._temp_chat = None
        page = self.pages.pop(chat, None)
        self.h.navigation.forget(chat)
        notebook = self.h.paths.state / "call-notes.sqlite"
        if notebook.exists():
            from ..dictation.call_notes import CallNotes
            CallNotes(notebook).forget(chat)
        if page is not None:
            page._draft_timer.stop()
            page.drafts = None
        over = page.turn_over if page is not None and page.busy else None
        if self.h.turns is not None:
            self.bridge.run_async(self._forget(chat, over))
        elif self.history:
            self.history.delete(chat)
        try:
            self.h.chat_settings.forget(chat)             # its model and bypass go with it
        except Exception as e:  # noqa: BLE001 - e.g. the protected key can't be read; the chat still goes
            self.h.log("chat", f"couldn't drop the settings of {chat}: {e}")
        showing = self.stack.currentWidget()
        current_row = self.nav.currentRow()
        current = self.keys[current_row] if 0 <= current_row < len(self.keys) else ""
        row = self.keys.index(key)
        holder = self.holders.pop(chat)
        self.nav.blockSignals(True)
        self.nav.takeItem(row)
        self.stack.removeWidget(holder)
        del self.keys[row]
        self.nav.blockSignals(False)
        holder.deleteLater()
        if page is not None:
            page.deleteLater()
        self.projects.move(chat, None)
        if self.h.chat_profiles.get(chat):
            self.h.chat_profiles.forget(chat)
        if any(i["scope"] == chat for i in self.h.shortcuts.visible(chat)):
            self.h.shortcuts.forget_chat(chat)
        self.unread.pop(chat, None)
        self._saved.pop(chat, None)
        if chat in self.pins:
            self.pins.remove(chat)
            self._save_pins()
        mtime = self._file_mtime(chat)                    # only a later change (a new bot message) brings it back
        if mtime is not None:
            self._mtimes[chat] = mtime
        if not any(chat_source(c) == "desktop" for c in self.chat_ids()):
            self._insert_chat(f"local-{int(time.time() * 1000)}")
        if showing is not holder:                         # deleted from the context menu: stay where we were
            self.nav.blockSignals(True)
            self.nav.setCurrentRow(self.keys.index(current) if current in self.keys else -1)
            self.nav.blockSignals(False)
            self.refresh_rows()
            return
        rows = [i for i, k in enumerate(self.keys) if k.startswith("chat:")]
        target = next((i for i in rows if i >= row), rows[-1])   # deleted the open chat: open the next one
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(target)
        self.nav.blockSignals(False)
        self._row_changed(target)

    async def _forget(self, chat: str, over: asyncio.Event | None = None) -> None:
        """Delete a chat's conversation. A running turn is stopped first and waited for: a stopped turn saves its
        partial reply, and saving it after the delete wrote the file again and brought the chat back."""
        if over is not None:
            await self.h.turns.cancel(chat)
            try:
                await asyncio.wait_for(over.wait(), 15)
            except asyncio.TimeoutError:
                self.h.log("chat", f"the turn in {chat} didn't stop in time; deleting anyway")
        await self.h.turns.reset(chat)
        if self.history:
            self.history.delete(chat)

    def _move_to_top(self, chat: str) -> None:
        """New activity lifts a chat to the top of the unpinned ones; a pinned chat keeps its place."""
        if chat not in self.pins:
            self._move_row(self.keys.index("chat:" + chat), self._slot(chat))

    def _move_row(self, row: int, to: int) -> None:
        """Move a chat-list row (to = its index once taken out), keeping the selection where it was."""
        if row == to:
            return
        current = self.keys[self.nav.currentRow()] if self.nav.currentRow() >= 0 else ""
        self.nav.blockSignals(True)
        item = self.nav.takeItem(row)
        self.nav.insertItem(to, item)
        self.keys.insert(to, self.keys.pop(row))
        if current:
            self.nav.setCurrentRow(self.keys.index(current))
        else:
            self.nav.setCurrentRow(-1)
            self.nav.clearSelection()
        self.nav.blockSignals(False)

    # pins -----------------------------------------------------------------------------------------------------------
    def _pins_file(self) -> Path:
        return self.h.paths.state_file("pinned-chats.json")

    def _load_pins(self) -> list[str]:
        try:
            raw = load_json(self._pins_file(), list)
        except OSError:
            return []
        if not isinstance(raw, list):
            return []
        return list(dict.fromkeys(c for c in raw if isinstance(c, str) and c))

    def _save_pins(self) -> None:
        try:
            atomic_write_json(self._pins_file(), self.pins, sort_keys=False)
        except OSError as e:
            self.h.log("chat", f"couldn't save the pinned chats: {e}")

    def _slot(self, chat: str) -> int:
        """Where a chat's row belongs: a pinned chat in pin order under the pinned pages, any other chat at the top
        of the unpinned ones. Counted without the chat's own row, so it is also the target of _move_row."""
        base = len(self.PINNED)
        pins = self.pins[:self.pins.index(chat)] if chat in self.pins else self.pins
        return base + sum(1 for c in pins if c != chat and "chat:" + c in self.keys)

    def _last_at(self, chat: str) -> float:
        """When a chat last had a message; an empty new chat counts from when it was made (local-<ms>)."""
        msgs = self._messages(chat)
        if msgs and msgs[-1].get("at"):
            return float(msgs[-1]["at"])
        made = chat.removeprefix("local-")
        if not msgs and made.isdigit() and len(made) >= 12:
            return int(made) / 1000
        return float(self._mtimes.get(chat) or 0)

    def pin_chat(self, chat: str, pinned: bool = True) -> None:
        """Pin a chat on top of the others (the newest pin first), or put it back among them by its last message."""
        key = "chat:" + chat
        if key not in self.keys or pinned == (chat in self.pins):
            return
        row = self.keys.index(key)
        if pinned:
            self.pins.insert(0, chat)
            to = self._slot(chat)
        else:
            self.pins.remove(chat)
            at = self._last_at(chat)
            rest = [k for k in self.keys if k != key]
            to = self._slot(chat)
            while to < len(rest) and rest[to].startswith("chat:") and self._last_at(rest[to][5:]) > at:
                to += 1
        self._save_pins()
        self._move_row(row, to)
        self.refresh_rows()

    def toggle_pin(self, chat: str) -> None:
        self.pin_chat(chat, chat not in self.pins)

    def _chat_activity(self, chat: str) -> None:
        if chat not in self.holders:
            return
        mtime = self._file_mtime(chat)                    # this window knows the file's latest state now
        if mtime is not None:
            self._mtimes[chat] = mtime
        self._move_to_top(chat)
        msgs = self._messages(chat)
        row = self.nav.currentRow()
        open_now = (self.isVisible() and self.isActiveWindow() and 0 <= row < len(self.keys)
                    and self.keys[row] == "chat:" + chat)
        page = self.pages.get(chat)
        if not open_now and msgs and msgs[-1].get("role") != "user" and not (page and page.busy):
            self.unread[chat] = self.unread.get(chat, 0) + 1
        self.refresh_rows()

    async def _deliver(self, message) -> bool:
        """harness.deliverers: messages for desktop chats (scheduled jobs, tasks) land in that chat."""
        chat = getattr(message, "chat", "") or ""
        if chat_source(chat) not in ("desktop", "agent") or not alive(self):
            return False
        text = message.text or ""
        extras = {"card": message.card} if getattr(message, "card", None) else {}
        if message.file:
            file = decode_attachment(message.file)
            uploaded = self.h.turns.uploads.add(file["name"], file["mime_type"], file["data"])
            extras["attachments"] = [{"id": uploaded.id, "name": uploaded.name, "mime_type": uploaded.mime,
                                      "size": file["size"]}]
        entry = (self.history.append(chat, "assistant", text, **extras) if self.history
                 else {"role": "assistant", "text": text, "at": time.time(), **extras})
        self.bridge.ui(lambda: alive(self) and self.incoming(chat, entry))
        return True

    def incoming(self, chat: str, entry: dict) -> None:
        page = self.pages.get(chat)
        known = page.messages if page is not None else self._saved.get(chat, [])
        shown = any(m.get("at") == entry.get("at") and m.get("text") == entry.get("text") for m in known[-5:])
        if not shown:                                    # (the disk scan may have shown it already)
            self._saved.pop(chat, None)                  # the history file has the new message now
            if chat not in self.holders:
                self._insert_chat(chat)
            if page is not None:
                page.receive(entry)
            else:
                self._chat_activity(chat)
        if not self.isActiveWindow():
            tray = self.h.components.get("tray")
            if tray is not None:
                tray.showMessage(self.display_chat_name(chat, self._messages(chat)), plain(entry.get("text", ""), 200))

    def _row_menu(self, pos: QPoint) -> None:
        item = self.nav.itemAt(pos)
        if item is None:
            return
        key = self.keys[self.nav.row(item)]
        if not key.startswith("chat:"):
            return
        c = theme.current()
        chat = key[5:]
        pinned = chat in self.pins
        menu = QMenu(self)
        menu.addAction(icons.icon("edit", c.muted, 20), tr("btn.new_chat"), self.new_chat)
        menu.addAction(icons.icon("unpin" if pinned else "pin", c.muted, 20),
                       tr("chat.unpin" if pinned else "chat.pin"), lambda: self.pin_chat(chat, not pinned))
        if chat_source(chat) == "desktop":
            menu.addAction(tr("workspace.rename_chat"), lambda: self.rename_chat(chat))
            self._move_menu(chat, menu.addMenu(tr("workspace.move")))
        menu.addAction(icons.icon("trash", c.danger, 20), tr("chat.delete"), lambda: self.delete_chat(chat))
        menu.exec(self.nav.viewport().mapToGlobal(pos))

    # drawer ---------------------------------------------------------------------------------------------------------
    def _build_drawer(self) -> None:
        """Actions and the night switch; everything else that is a setting is in Settings."""
        d = self.drawer
        for glyph, text, action in (
            ("edit", tr("btn.new_chat"), self.new_chat),
            ("clock", tr("page.schedules"), lambda: self.show_page("schedules")),
            (PAGE_LOOK["memory"][1], tr("page.memory"), lambda: self.show_page("memory")),
            ("settings", tr("page.settings"), lambda: self.show_page("settings")),
        ):
            row = DrawerRow(glyph, text)
            row.clicked.connect(lambda _=False, a=action: (d.close_drawer(), a()))
            d.add_row(row)
        self.power_row = DrawerRow("power", tr("tray.start"))
        self.power_row.clicked.connect(lambda: (d.close_drawer(), self.toggle_agent()))
        d.add_row(self.power_row)
        self.night_row = ToggleRow("moon", tr("menu.night"), theme.current().night, self.set_night)
        d.add_row(self.night_row)
        self.night_row.setVisible(theme.current() is not theme.MAC)
        theme.on_change(self, lambda c: alive(self) and self._sync_night(c.night))
        from .. import __version__

        d.finish(f"{tr('app.name')} for Windows\n{tr('about.version')} {__version__}")

    def _sync_night(self, night: bool) -> None:
        self.night_row.setVisible(theme.current() is not theme.MAC)
        self.night_row.box.blockSignals(True)
        self.night_row.box.setChecked(night)
        self.night_row.box.blockSignals(False)

    def open_drawer(self) -> None:
        st = self.h.status
        self.drawer.status.setText(tr("phase." + st.phase))
        self.power_row.setText(tr("tray.stop") if st.phase in RUNNING else tr("tray.start"))
        self.drawer.open()

    def language_menu(self, anchor: QWidget) -> None:
        from .settings_page import language_menu

        language_menu(self, anchor, self.set_language)

    def set_language(self, code: str) -> None:
        """Save the language; the window is built in one language, so offer to reopen Dictator now."""
        self.drawer.close_drawer()
        if code != self.h.config.language:
            self.h.config_store.set(language=code)
        if code == language():                          # back to the language on screen: nothing to reopen
            return
        restart = self.h.components.get("restart_app")
        if restart is None:
            QMessageBox.information(self, tr("app.name"), tr("lang.restart"))
            return
        box = QMessageBox(self)
        box.setWindowTitle(tr("app.name"))
        box.setText(tr("lang.restart"))
        now = theme.mark(box.addButton(tr("lang.restart_now"), QMessageBox.ButtonRole.AcceptRole), primary=True)
        box.addButton(tr("lang.later"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is now:
            restart()

    def set_night(self, night: bool) -> None:
        app = QApplication.instance()
        if app is not None and night != theme.current().night:
            theme.apply(app, night)

    def toggle_agent(self) -> None:
        rt = self.h.components.get("runtime")
        if rt is None:
            return
        self.bridge.run_async(rt.stop() if self.h.status.phase in RUNNING else rt.start())

    # list -----------------------------------------------------------------------------------------------------------
    def _return_to_chat(self) -> None:
        chat = self._last_chat if "chat:" + self._last_chat in self.keys else self._newest_chat()
        self.show_page("chat:" + chat)

    def _open_dock_settings(self, section: str | None) -> None:
        # Accounts is to the left of Settings in the dock, including when both share this pane.
        self.settings_motion.direction = section is None
        try:
            self.open_settings(section)
        finally:
            self.settings_motion.direction = None

    def _sync_dock(self) -> None:
        mac_settings = theme.current() is theme.MAC and self.stack.currentWidget() is self.settings
        self.rail.setCurrentWidget(self.mac_sidebar if mac_settings else self.side)
        if mac_settings:
            self.mac_sidebar.select(self.settings.current_key())
        if hasattr(self, "drawer"):
            self._fit_side()
        key = "chat"
        if self.stack.currentWidget() is self.settings:
            key = "telegram" if self.settings.current_key() == "telegram" else "settings"
        self.side.tabs[key].setChecked(True)
        self.side.indicator.select(self.side.tabs[key])
        for section, button in self.side.shortcuts.items():
            theme.mark(button, active=self.stack.currentWidget() is self.shells[section])
        self.side._icons()

    def _row_changed(self, row: int) -> None:
        if row < 0 or row >= len(self.keys):
            return
        key = self.keys[row]
        if key.startswith("chat:"):
            chat = key[5:]
            self._last_chat = chat
            self.h.navigation.add("chat", chat)
            page = self._page(chat)
            page.dock_handle.setVisible(self._floating_geometry is not None)
            self.unread.pop(chat, None)
            self.stack.setCurrentWidget(self.holders[chat])
            page.input.setFocus()
        else:
            self.stack.setCurrentWidget(self.shells[key])
            self.h.navigation.add("screen", key)
        self.refresh_rows()

    def _show_recents(self, show: bool) -> None:
        self.side.chats_button.show_expanded(show)
        self._filter(self.side.search.text())

    def recents_menu(self, position):
        button = self.side.chats_button
        menu = QMenu(button)
        menu.addAction(tr("chat.recents_clear"), self.clear_recents)
        menu.exec(button.mapToGlobal(position))
        menu.deleteLater()

    def clear_recents(self):
        chats = [c for c in self.chat_ids() if chat_source(c) == "desktop" and c not in self.pins
                 and self.projects.owner(c) is None]
        if chats and confirm_box(self, tr("chat.recents_q", n=len(chats)), tr("workspace.remove"), danger=True):
            for chat in chats:
                self.delete_chat(chat, ask=False)

    def _filter(self, text: str) -> None:
        q = text.strip().casefold()
        self.side.shortcuts_bar.setVisible(not q)
        self.side.chats_button.setVisible(not q)
        row = self.nav.currentRow()
        selected = self.keys[row][5:] if 0 <= row < len(self.keys) and self.keys[row].startswith("chat:") else ""
        projects = [(None, name, [(cid, self.display_chat_name(cid, self._messages(cid))) for cid in chats])
                    for name, chats in self.projects.folders.items()]
        agents = [(a.chat_key, a.name, []) for a in self.agent_hub.agents.visible()] if self.agent_hub else []
        self.side.projects.render(projects, selected, q)
        groups = [(g.chat_key, g.name, []) for g in self.agent_hub.groups.all] if self.agent_hub else []
        self.side.groups.render(groups, selected, q)
        from .agent_sticker import resource
        self.side.agents.render(agents, selected, q, {key: resource(self.h, key) for key, _, _ in agents})
        grouped = {cid for _, _, chats in projects for cid, _ in chats} | {key for key, _, _ in agents + groups}
        visible = 0
        for i, key in enumerate(self.keys):
            d = self.nav.item(i).data(ROW) or {}
            hay = f"{d.get('title', '')} {d.get('subtitle', '')}".casefold()
            match = key[5:] not in grouped if key.startswith("chat:") else bool(q)
            if q:
                match = match and q in hay
            self.nav.setRowHidden(i, not match)
            visible += int(match)
        self.side.chats_button.setText(f"{tr('sidebar.recents')}   {visible}")
        height = min(8, visible) * 37 + 2 if visible else 0
        self.nav.setFixedHeight(height)
        self.side.recents_body.reveal(height if self.side.chats_button.isChecked() or q else 0)

    def _journal(self, line: str) -> None:
        self.last_journal = (line, time.time())

    def subtitles(self) -> dict[str, tuple[str, bool]]:
        """Live preview line per page (the pinned rows and the settings rows); the flag marks an alert."""
        h, st, cfg = self.h, self.h.status, self.h.config
        out: dict[str, tuple[str, bool]] = {}

        def put(key: str, fn: Callable[[], tuple[str, bool]]) -> None:
            try:
                out[key] = fn()
            except Exception:  # noqa: BLE001 - a broken area must not break the list
                out[key] = ("", False)

        put("model", lambda: (f"{cfg.provider} · {cfg.model}" if cfg.providerConfigured else tr("sub.model.none"),
                              not (cfg.providerConfigured or self._slow("key", lambda: has_model_key(h)))))
        put("agent", lambda: (f"{tr('phase.' + st.phase)} · {cfg.runMode}", st.phase == "failed"))
        def telegram() -> tuple[str, bool]:
            group = h.components.get("telegram_accounts")
            count = (sum(account.connected for account in group.members) if group is not None
                     else int(bool(h.telegram and h.telegram.connected)))
            return (tr("tg.connected_count", n=count) if count else tr("tg.state.signed_out")), False

        put("telegram", telegram)

        def bot() -> tuple[str, bool]:
            b = h.components.get("bot")
            if b is None:
                return tr("area.unavailable"), False
            ident = b.identity() or {}
            name = f"@{ident['username']}" if ident.get("username") else tr("sub.bot.none")
            return (f"{name} · {tr('sub.bot.paired')}" if ident.get("paired") else name), False

        def schedules() -> tuple[str, bool]:
            hub = h.components.get("automation")
            items = [a for a in hub.automations.all if not a.paused] if hub else []
            return (tr("sub.schedules", n=len(items)) if items else tr("sub.schedules.none")), False

        put("bot", bot)
        put("schedules", schedules)
        put("dictation", lambda: (tr("sub.dictation"), False))
        put("windows", lambda: (tr("sub.windows"), False))
        put("memory", lambda: (tr("sub.memory"), False))
        put("skills", lambda: self._skills_sub())
        put("secrets", lambda: (tr("sub.secrets", n=self._slow("env", lambda: len(h.secrets.env_names()))), False))
        put("activity", lambda: (self.last_journal[0] or tr("sub.activity"), False))
        put("about", lambda: (tr("sub.about"), False))
        return out

    def _skills_sub(self) -> tuple[str, bool]:
        mgr = self.h.components.get("packs")
        on = mgr.enabled_total() if mgr is not None else 0
        return (tr("sub.skills", n=on) if on else tr("sub.skills.none")), False

    SLOW_TTL = 15.0

    def _slow(self, key: str, fn: Callable[[], object]) -> object:
        """A lookup that reads protected files (a key check, the secret store's folder): the rows refresh every 3 s,
        so its answer is reused for SLOW_TTL seconds."""
        cache = self.__dict__.setdefault("_slow_cache", {})
        hit = cache.get(key)
        now = time.monotonic()
        if hit is None or now - hit[0] > self.SLOW_TTL:
            hit = cache[key] = (now, fn())
        return hit[1]

    def refresh_rows(self) -> None:
        workspace = self.telegram_workspace
        if workspace.compact:
            page = self.pages.get(workspace.chat)
            if page is not None:
                title = self.display_chat_name(workspace.chat, page.messages)
                if page.top.title.full_text() != title:
                    page.top.title.setText(title)
            return
        subs = self.subtitles()
        st = self.h.status
        for i, key in enumerate(self.keys):
            item = self.nav.item(i)
            old = item.data(ROW) or {}
            d = dict(old)
            if key.startswith("chat:"):
                chat = key[5:]
                page = self.pages.get(chat)
                msgs = self._messages(chat)
                if page is not None:
                    text, at, mine = page.last_preview()
                elif msgs:
                    m = msgs[-1]
                    text, at, mine = plain(message_preview(m)), m.get("at"), m.get("role") == "user"
                else:
                    text, at, mine = tr("chat.empty.title"), None, False
                specialist = self.agent_hub.agents.for_session(chat) if self.agent_hub and chat_source(chat) == "agent" else None
                title = specialist.name if specialist else self.display_chat_name(chat, msgs)
                if self.agent_hub and chat_source(chat) == "group" and (group := self.agent_hub.groups.find(chat[6:])):
                    title = group.name
                glyph = chat_glyph(chat)
                n = self.unread.get(chat, 0)
                letter = "" if glyph else (title[:1].upper() if msgs else "D")
                d.update(title=title, letter=letter, glyph=glyph, subtitle=text,
                         time=_when(at), checks=mine, pinned=chat in self.pins, online=st.phase == "ready",
                         badge=str(n) if n else "", alert=False)
                if page is not None:
                    if page.top.title.full_text() != title:
                        page.top.title.setText(title)
                    if page.source != "desktop":
                        page.top.avatar.set_look(d.get("color", "blue"), letter, glyph)
                    if page.source == "agent":
                        from .agent_sticker import resource
                        page.top.avatar.set_sticker(resource(self.h, chat))
            else:
                text, alert = subs.get(key, ("", False))
                when = ""
                if key == "activity" and self.last_journal[1]:
                    when = _when(self.last_journal[1])
                d.update(subtitle=text, time=when, badge="!" if alert else "", alert=alert, pinned=True)
                shortcut = self.side.shortcuts[key]
                shortcut.setToolTip(text)
                if bool(shortcut.property("alert")) != bool(alert):
                    theme.mark(shortcut, alert=bool(alert))
                shell = self.shells.get(key)
                if shell is not None:
                    shell.top.set_subtitle(text)
            if d != old:                                  # an unchanged row needs no repaint (this runs every 3 s)
                item.setData(ROW, d)
                item.setData(Qt.ItemDataRole.AccessibleTextRole, d["title"])
                item.setToolTip("\n".join(x for x in (d["title"], d.get("subtitle"), d.get("time")) if x))
        self.settings.refresh(subs)
        self._filter(self.side.search.text())

    # window ---------------------------------------------------------------------------------------------------------
    def show_update(self, status: dict) -> None:
        """Show or hide "Update Dictator to x.y.z" under the chat list (a skipped version stays hidden)."""
        release = status.get("available") or {}
        self.side.update_btn.show_version(None if status.get("skipped") else release.get("version"))

    def open_update(self) -> None:
        from .update_ui import open_update_dialog

        if self.isHidden() or self.isMinimized():
            self.showNormal()
        open_update_dialog(self, self.h, self.bridge)

    def show_page(self, key: str) -> None:
        """Open a row ("chat" = the newest desktop chat, "chat:<id>", "schedules", "activity") or Settings
        ("settings", or one of its sections; the old "home" page is the settings home now)."""
        if key == "chat":
            key = "chat:" + self._newest_chat()
        elif key.startswith("local-") or key == BOT_CHAT:
            key = "chat:" + key
        if key in self.keys:
            self.side.search.clear()
            row = self.keys.index(key)
            if self.nav.currentRow() == row:
                self._row_changed(row)
            else:
                self.nav.setCurrentRow(row)
        elif key in self.SETTINGS:
            self.open_settings(None if key in ("settings", "home") else key)
        self.show()
        self.raise_()
        self.activateWindow()

    def open_settings(self, section: str | None = None) -> None:
        self.settings.open(section)
        self.open_settings_view()

    def open_settings_view(self) -> None:
        """Settings fills the right pane; no chat-list row is selected meanwhile."""
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(-1)
        self.nav.clearSelection()
        self.nav.blockSignals(False)
        self.stack.setCurrentWidget(self.settings)
        key = self.settings.current_key()
        self.h.navigation.add("screen", key if key in self.settings.shells else "settings")
        self.refresh_rows()

    def start_guide(self) -> None:
        """The step-by-step setup (first run, or the "Setup guide" row)."""
        self.settings.start_guide()
        self.show()
        self.raise_()
        self.activateWindow()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        theme.dark_title_bar(self, theme.current().night)
        QTimer.singleShot(0, self._fit_side)
        if hasattr(self, "_timer"):
            self.refresh_rows()                           # the tick skips the rows while the window is hidden

    PAGE_ROOM = 500        # the chat list gives way (down to its minimum) before the page gets narrower than this

    def _save_side_width(self, width, _index):
        if self.rail.currentWidget() is self.mac_sidebar:
            self.settings_side_width = width
        else:
            self.side_width = width

    def _fit_side(self) -> None:
        if not alive(self) or not self.split.isVisible() or self.rail.isHidden():
            return
        if self.telegram_workspace.rail_moving:
            return
        total = self.split.width() - self.split.handleWidth()
        base = self.centralWidget().width() - self.split.handleWidth()
        width = self.settings_side_width if self.rail.currentWidget() is self.mac_sidebar else self.side_width
        want = max(self.side.minimumWidth(), min(width, base - self.PAGE_ROOM))
        if total > 0 and self.split.sizes()[0] != want:
            self.split.setSizes([want, total - want])

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        if not hasattr(self, "drawer"):
            return
        QTimer.singleShot(0, self._fit_side)          # after the layout has given the splitter its new width
        if self.monitor_panel.isVisible():
            self.monitor_panel.align()
        if self.drawer.isVisible():
            self.drawer.setGeometry(self.centralWidget().rect())
            self.drawer.panel.setFixedHeight(self.drawer.height())

    def changeEvent(self, e) -> None:  # noqa: N802
        super().changeEvent(e)
        if e.type() == QEvent.Type.WindowStateChange and hasattr(self, "_timer") and not self.isMinimized():
            self.refresh_rows()                           # restored: the tick skipped the rows while minimized
        if e.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            row = self.nav.currentRow()
            key = self.keys[row] if 0 <= row < len(self.keys) else ""
            if key.startswith("chat:") and self.unread.pop(key[5:], None):
                self.refresh_rows()

    def closeEvent(self, e) -> None:  # noqa: N802 - hide to the tray, like the macOS menu bar app
        e.ignore()
        if self.telegram_workspace.surface:
            self.telegram_workspace.request_return()
            return
        if self._temp_chat:
            self.delete_chat(self._temp_chat, ask=False)
        self.hide()


def _when(at: float | None) -> str:
    """Row time like a messenger: HH:MM today, a weekday this week, else the date."""
    if not at:
        return ""
    t = time.localtime(at)
    if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d"):
        return time.strftime("%H:%M", t)
    if (time.time() - at) / 86400 < 6:
        return tr("weekday." + str(t.tm_wday))
    return time.strftime("%d.%m.%y", t)


def alive(obj) -> bool:
    try:
        import shiboken6

        return shiboken6.isValid(obj)
    except Exception:  # noqa: BLE001
        return False


def _msg_key(m: dict) -> tuple:
    return m.get("role"), m.get("text"), m.get("at")


def appended(old: list[dict], new: list[dict]) -> list[dict] | None:
    """The messages `new` adds after `old` when the saved history only grew; None when it was rewritten."""
    if not old or len(new) < len(old):
        return None
    keys = [_msg_key(m) for m in old]
    for end in range(len(new), len(old) - 1, -1):            # newest first: usually a message or two were added
        if _msg_key(new[end - 1]) == keys[-1] and [_msg_key(m) for m in new[end - len(old):end]] == keys:
            return new[end:]
    return None


def confirm_box(parent: QWidget, text: str, action: str, danger: bool = False) -> bool:
    """A question with a verb on the button ("Remove", "Sign out") and Cancel — translated, unlike Qt's Yes/No.
    For a destructive action Enter picks Cancel; Esc always cancels."""
    host = sheet_host(parent)
    if host is not None:
        sheet = Sheet(host, action)
        sheet.body.addWidget(sheet_label(text))
        cancel = sheet.button(tr("btn.cancel"), sheet.reject)
        yes = sheet.button(action, sheet.accept, primary=not danger, danger=danger)
        sheet.initial_focus = cancel if danger else yes
        sheet.return_action = sheet.initial_focus.click
        accepted = bool(sheet.exec())
        sheet.deleteLater()
        return accepted
    box = QMessageBox(parent)
    box.setWindowTitle(tr("app.name"))
    box.setOption(QMessageBox.Option.DontUseNativeDialog)
    box.setIconPixmap(icons.pixmap("info", theme.current().danger if danger else theme.current().accent,
                                  30, parent.devicePixelRatioF() if parent is not None else 1.0))
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    yes = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    cancel = box.addButton(tr("btn.cancel"), QMessageBox.ButtonRole.RejectRole)
    box.setEscapeButton(cancel)
    if danger:
        theme.mark(yes, danger=True)
        box.setDefaultButton(cancel)
    else:
        theme.mark(yes, primary=True)
        box.setDefaultButton(yes)
    box.exec()
    chosen = box.clickedButton() is yes
    box.deleteLater()
    return chosen


def ask_text(parent: QWidget, title: str, label: str, text: str = "", password: bool = False,
             ok: str | None = None, hint: str = "") -> str | None:
    host = sheet_host(parent)
    if host is not None:
        return text_sheet(host, title, label, text, password, ok or tr("btn.save"), tr("btn.cancel"), hint)
    dlg = QInputDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setLabelText(label)
    dlg.setTextValue(text)
    dlg.setOkButtonText(ok or tr("btn.save"))
    dlg.setCancelButtonText(tr("btn.cancel"))
    if password:
        dlg.setTextEchoMode(QLineEdit.EchoMode.Password)
    dlg.setMinimumWidth(380)
    value = dlg.textValue() if dlg.exec() == QDialog.DialogCode.Accepted else None
    if password:
        dlg.setTextValue("")                      # don't leave a secret in the field until Qt frees it
    dlg.deleteLater()
    return value


def _schedules_page(h: Harness, bridge: Bridge, window: MainWindow) -> QWidget:
    from .schedules import build

    return build(h, bridge, window)
