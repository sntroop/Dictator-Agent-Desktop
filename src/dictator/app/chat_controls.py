"""Chat model picker, reasoning effort and per-chat approval controls."""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QMenu, QMessageBox, QToolButton, QWidget

from ..core.harness import Harness
from ..proxy.providers import effort_table, resolve_effort
from . import icons, theme
from .bridge import Bridge
from .i18n import tr
from .model_picker import ModelPicker


def short_model(model: str) -> str:
    """"anthropic/claude-sonnet-5.5" -> "claude-sonnet-5.5" (the header has little room)."""
    name = model.rsplit("/", 1)[-1] or model
    return name if len(name) <= 28 else name[:27] + "…"


def _alive(widget: QWidget) -> bool:
    try:
        widget.objectName()
        return True
    except RuntimeError:
        return False


class _Pill(QToolButton):
    def __init__(self, *, popup=True) -> None:
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        if popup:
            self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            self.setMenu(QMenu(self))
            self.menu().aboutToShow.connect(self._fill)

    def _fill(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def _style(self, fg: str, bg: str, border: str, bold: bool = False) -> None:
        sheet = (f"QToolButton {{ color: {fg}; background: {bg}; border: 0; "
                 f"border-radius: 11px; padding: 3px 9px; font-size: 9pt; "
                 f"font-weight: {600 if bold else 500}; }}"
                 f"QToolButton:hover {{ background: {border}; }}"
                 f"QToolButton::menu-indicator {{ image: none; width: 0; }}")
        if self.styleSheet() != sheet:
            self.setStyleSheet(sheet)


class ChatModelButton(_Pill):
    def __init__(self, h: Harness, bridge: Bridge, chat: str):
        super().__init__(popup=False)
        self.picker = None
        self.clicked.connect(self.open_picker)
        self.h, self.bridge, self.chat = h, bridge, chat
        self._models: list[dict[str, Any]] = []
        self._loaded_for = ""
        self._error = ""
        self._loading = False
        self.setToolTip(tr("chat.model.tip"))
        self.refresh()

    # --- state ---
    def own_model(self) -> str:
        return self.h.chat_settings.model_for(self.chat, self.h.config.provider)

    def refresh(self) -> None:
        own = self.own_model()
        self.setText(short_model(own or self.h.config.model or "—"))
        self.setToolTip(f"{tr('chat.model.tip')}: {own or self.h.config.model}"
                        + ("" if own else f" ({tr('chat.model.default_word')})"))
        c = theme.current()
        if own:
            self._style(c.accent, c.accent_soft, c.accent_soft, bold=True)
        else:
            self._style(c.text, c.input_bg if not c.night else "#44505e", c.hover)

    # --- catalog ---
    def load(self, refresh: bool = False) -> None:
        provider = self.h.config.provider
        proxy = self.h.components.get("proxy")
        fetch = getattr(proxy, "model_catalog", None)
        if fetch is None or self._loading:
            return
        self._loading = True

        def done(result: Any) -> None:
            if not _alive(self):
                return
            self._loading = False
            if provider != self.h.config.provider:
                if self.picker:
                    self.load()
                return
            if isinstance(result, BaseException):
                self._error = str(result) or result.__class__.__name__
            else:
                self._loaded_for = provider
                self._error = str(result.get("error") or "") if not result.get("models") else ""
                self._models = [m for m in result.get("models") or [] if isinstance(m, dict) and m.get("id")]
            self.fill_picker()

        self.bridge.run_async(fetch(provider, "", None, refresh), done)

    def open_picker(self):
        if self.picker:
            return
        picker = self.picker = ModelPicker(self, tr("chat.model.head"), self.pick)
        reload = picker.search.addAction(icons.icon("refresh", theme.current().muted, 16),
                                         picker.search.ActionPosition.TrailingPosition)
        reload.setToolTip(tr("chat.model.refresh"))
        reload.triggered.connect(lambda: self.load(refresh=True))
        picker.button(tr("chat.model.other"), self.ask_other)
        picker.finished.connect(self._closed)
        if self._loaded_for != self.h.config.provider:
            self._models = []
            self._error = ""
            self.load()
        self.fill_picker()
        picker.present()

    def _closed(self):
        self.picker.deleteLater()
        self.picker = None

    def fill_picker(self):
        if self.picker is None:
            return
        own = self.own_model()
        rows = [("", tr("chat.model.default", model=self.h.config.model or "—"), "")]
        if own and not any(m["id"] == own for m in self._models):
            rows.append((own, own, ""))
        rows.extend((m["id"], m["id"], " · ".join(filter(None, (m.get("name"), m.get("description")))))
                    for m in self._models)
        note = tr("chat.model.loading") if self._loading else (tr("chat.model.failed", error=self._error[:120])
                                                               if self._error else "")
        self.picker.fill(rows, own, note)

    def ask_other(self):
        from .window import ask_text

        draft = self.picker.search.text() or self.own_model() or self.h.config.model
        self.picker.reject()
        value = ask_text(self, tr("chat.model.tip"), tr("chat.model.other.label"), text=draft)
        if value and value.strip():
            self.pick("" if value.strip() == self.h.config.model else value.strip())

    def pick(self, model: str) -> None:
        try:
            self.h.chat_settings.set_model(self.chat, model, self.h.config.provider)
        except ValueError as e:
            QMessageBox.warning(self, tr("chat.model.tip"), str(e))
        self.refresh()


class EffortButton(_Pill):
    """The proxy's shared reasoning preference, shown for supported models."""

    def __init__(self, h: Harness, model_button: ChatModelButton):
        super().__init__()
        self.h = h
        self.model_button = model_button
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setIconSize(QSize(15, 15))
        self.setToolTip(tr("chat.effort.scope"))
        self.refresh()

    def options(self):
        cfg = self.h.config
        model = self.model_button.own_model() or cfg.model
        store = getattr(self.h.components.get("proxy"), "efforts", None)
        return store.efforts(cfg.provider, model) if store else effort_table(cfg.provider, model)

    def label(self, value):
        key = "chat.effort." + (value or "auto")
        label = tr(key)
        return value if label == key else label

    def refresh(self):
        options = self.options()
        self.setVisible(bool(options and options.levels))
        if options and options.levels:
            c = theme.current()
            value = resolve_effort(self.h.config.effort, options)
            self.setText(self.label(value))
            self.setAccessibleName(tr("chat.effort.scope") + " · " + self.text())
            self.setIcon(icons.icon("brain", c.text, 15))
            self._style(c.text, c.input_bg if not c.night else "#44505e", c.hover)

    def _fill(self):
        menu = self.menu()
        menu.clear()
        menu.addAction(tr("chat.effort.scope")).setEnabled(False)
        options = self.options()
        if not options:
            return
        current = resolve_effort(self.h.config.effort, options)
        group = QActionGroup(menu)
        for level in ("", *options.levels):
            action = menu.addAction(self.label(level))
            group.addAction(action)
            action.setCheckable(True)
            action.setChecked(level == current)
            action.triggered.connect(lambda _checked=False, value=level: self.pick(value))

    def pick(self, value):
        self.h.config_store.set(effort=value)
        self.refresh()


class ChatPermissionMenu(QMenu):
    def __init__(self, h: Harness, chat: str, parent=None):
        super().__init__(parent)
        self.h, self.chat = h, chat
        self.aboutToShow.connect(self._fill)
        self.refresh()

    def refresh(self) -> None:
        on = self.h.bypass_permissions(self.chat)
        label = tr("workspace.permissions")
        if on:
            label += " · " + tr("bypass.badge")
        self.setTitle(label)
        c = theme.current()
        self.setIcon(icons.icon("key", c.danger if on else c.muted, 18))

    def _fill(self) -> None:
        menu = self
        menu.clear()
        head = menu.addAction(tr("chat.bypass.head"))
        head.setEnabled(False)
        own = self.h.chat_settings.bypass_choice(self.chat)
        state = tr("chat.bypass.state.on" if self.h.bypass_permissions() else "chat.bypass.state.off")
        group = QActionGroup(menu)
        for choice, text in (("default", tr("chat.bypass.default", state=state)), ("on", tr("chat.bypass.on")),
                             ("off", tr("chat.bypass.off"))):
            act = QAction(text, menu, checkable=True)
            act.setChecked(own == choice)
            act.triggered.connect(lambda _=False, ch=choice: self.choose(ch))
            group.addAction(act)
            menu.addAction(act)
        if self.h.config.lockdown:
            menu.addSeparator()
            note = menu.addAction(tr("chat.bypass.lockdown"))
            note.setEnabled(False)

    def choose(self, choice: str) -> None:
        # under Lockdown bypass is off everywhere: turning it on here also turns Lockdown off (said in the question)
        lockdown = choice == "on" and self.h.config.lockdown
        if choice == "on" and (self.h.chat_settings.bypass_choice(self.chat) != "on" or lockdown):
            from .window import confirm_box
            text = tr("chat.bypass.confirm") + ("\n\n" + tr("bypass.lockdown_off") if lockdown else "")
            if not confirm_box(self, text, tr("bypass.turn_on"), danger=True):
                return
        try:
            if lockdown:
                self.h.set_lockdown(False)
            self.h.set_chat_bypass(self.chat, choice)
        except Exception as e:  # noqa: BLE001 - e.g. the protected key can't be read right now
            QMessageBox.warning(self, tr("bypass.title"), str(e))
        if lockdown:
            theme.signals.changed.emit(theme.current())     # the settings toggles repaint too
        self.refresh()
