"""Update UI: the "Update Dictator" button under the chat list (as Telegram Desktop shows it), the update dialog
(what's new, download with progress, install) and the Updates card on the About page.

The work itself is dictator.update.Updater (Qt-free); everything here runs on the Qt thread and reaches the
updater's coroutines through Bridge.run_async.
"""
from __future__ import annotations

import html
import time
from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..core.harness import Harness
from . import theme
from .bridge import Bridge
from .i18n import tr
from .motion import Switch


def open_web_link(url: QUrl) -> None:
    """Release notes come from the release page: only web links are opened (no file:, no custom handlers)."""
    if url.scheme() in ("http", "https"):
        QDesktopServices.openUrl(url)


def _link(url: str, text: str) -> str:
    safe = url if url.startswith("https://github.com/") else ""
    return f'<a href="{html.escape(safe, quote=True)}">{html.escape(text)}</a>' if safe else ""


def _muted(text: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setObjectName("Muted")
    lbl.setWordWrap(True)
    return lbl


class UpdateButton(QPushButton):
    """Full-width primary button at the bottom of the chat list; hidden until a newer release is found."""

    def __init__(self) -> None:
        super().__init__()
        theme.mark(self, primary=True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(40)
        self.setVisible(False)

    def show_version(self, version: str | None) -> None:
        if version:
            self.setText(tr("update.button", version=version))
        self.setVisible(bool(version))


class UpdateDialog(QDialog):
    def __init__(self, parent: QWidget | None, h: Harness, bridge: Bridge):
        super().__init__(parent)
        self.h, self.bridge = h, bridge
        self.updater = h.components.get("updater")
        self.setWindowTitle(tr("update.title"))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(10)
        status = self.updater.status() if self.updater is not None else {}
        release = status.get("available") or {}
        self.release = release
        self._closed = False
        head = QLabel(tr("update.available", new=release.get("version", "?"), current=status.get("current", "?")))
        head.setObjectName("BigTitle")
        head.setWordWrap(True)
        head.setStyleSheet("font-size: 17px;")
        lay.addWidget(head)
        notes_title = _muted(tr("update.notes"))
        lay.addWidget(notes_title)
        self.notes = QTextBrowser()
        self.notes.setOpenLinks(False)
        self.notes.anchorClicked.connect(open_web_link)
        self.notes.setMarkdown(release.get("notes") or "—")
        self.notes.setMinimumHeight(180)
        lay.addWidget(self.notes, 1)
        link = QLabel(_link(str(release.get("page") or ""), tr("update.release_page")))
        link.setOpenExternalLinks(False)
        link.linkActivated.connect(lambda url: open_web_link(QUrl(url)))
        lay.addWidget(link)
        self.keeps = _muted(tr("update.keeps"))
        lay.addWidget(self.keeps)
        from .model_page import UsageBar

        self.bar = UsageBar(0.0)
        self.bar.setVisible(False)
        lay.addWidget(self.bar)
        self.state = _muted()
        self.state.setVisible(False)
        lay.addWidget(self.state)
        row = QHBoxLayout()
        self.skip_btn = QPushButton(tr("update.skip"))
        self.skip_btn.clicked.connect(self.skip)
        row.addWidget(self.skip_btn)
        row.addStretch()
        self.later_btn = QPushButton(tr("update.later"))
        self.later_btn.clicked.connect(self.reject)
        row.addWidget(self.later_btn)
        self.go_btn = theme.mark(QPushButton(tr("update.now")), primary=True)
        self.go_btn.clicked.connect(self.start)
        self.go_btn.setDefault(True)
        row.addWidget(self.go_btn)
        lay.addLayout(row)
        if not status.get("installable", False):
            self.go_btn.setVisible(False)
            self._say(tr("update.not_installed"))

    def _say(self, text: str, progress: float | None = None) -> None:
        self.state.setText(text)
        self.state.setVisible(bool(text))
        self.bar.setVisible(progress is not None)
        if progress is not None:
            self.bar.set_value(progress * 100)

    def _busy(self, busy: bool) -> None:
        for b in (self.go_btn, self.skip_btn):
            b.setEnabled(not busy)

    def skip(self) -> None:
        if self.updater is not None and self.release.get("version"):
            self.updater.skip(self.release["version"])
        self.reject()

    def start(self) -> None:
        from ..update import Release

        release = Release.from_json(self.release)
        if self.updater is None or release is None:
            return
        self._busy(True)
        self._say(tr("update.downloading", p=0), 0.0)

        def progress(fraction: float) -> None:
            self.bridge.ui(lambda: self._closed or self._say(tr("update.downloading", p=round(fraction * 100)),
                                                             fraction))

        def downloaded(result: Any) -> None:
            if self._closed:                       # "Later" during the download: keep the file, install nothing
                return
            if isinstance(result, BaseException):
                self._busy(False)
                self._say(tr("update.failed", error=result))
                return
            self._say(tr("update.starting"))
            self.install(release)

        self.bridge.run_async(self.updater.download(release, progress), downloaded)

    def install(self, release: Any) -> None:
        def done(result: Any) -> None:
            if self._closed:
                return
            if isinstance(result, BaseException):
                self._busy(False)
                cancelled = str(result) == "cancelled"
                self._say(tr("update.cancelled") if cancelled else tr("update.failed", error=result))
                return
            self.accept()                          # Dictator quits now; Setup starts it again when it's done

        self.bridge.run_async(self.updater.install(release), done)


    def done(self, result: int) -> None:  # noqa: D102 - Later, Esc and the close button all end here
        self._closed = True
        super().done(result)


def open_update_dialog(parent: QWidget | None, h: Harness, bridge: Bridge) -> None:
    updater = h.components.get("updater")
    if updater is None or not updater.status().get("available"):
        return
    dlg = UpdateDialog(parent, h, bridge)
    dlg.exec()
    dlg.deleteLater()                              # a parented dialog would otherwise live as long as the window


class UpdatesCard(QWidget):
    """About → Updates: version, last check, "Check for updates", automatic checks on/off."""

    def __init__(self, h: Harness, bridge: Bridge):
        super().__init__()
        self.h, self.bridge = h, bridge
        self.updater = h.components.get("updater")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.line = QLabel()
        self.line.setWordWrap(True)
        lay.addWidget(self.line)
        self.detail = _muted()
        lay.addWidget(self.detail)
        self.auto = Switch(tr("update.auto"))
        self.auto.setChecked(bool(getattr(h.config, "autoUpdate", True)))
        self.auto.toggled.connect(lambda on: h.config_store.set(autoUpdate=on))
        lay.addWidget(self.auto)
        row = QHBoxLayout()
        self.page = QLabel()
        self.page.linkActivated.connect(lambda url: open_web_link(QUrl(url)))
        row.addWidget(self.page)
        row.addStretch()
        self.install_btn = theme.mark(QPushButton(tr("update.now")), primary=True)
        self.install_btn.clicked.connect(lambda: open_update_dialog(self.window(), self.h, self.bridge))
        row.addWidget(self.install_btn)
        self.check_btn = QPushButton(tr("update.check"))
        self.check_btn.clicked.connect(self.check)
        row.addWidget(self.check_btn)
        lay.addLayout(row)
        if self.updater is not None:
            self.updater.on_change(lambda st: self.bridge.ui(lambda: self._render_safely(st)))
            self.render(self.updater.status())
        else:
            self.line.setText(tr("update.local_build"))
            for w in (self.auto, self.check_btn, self.install_btn):
                w.setVisible(False)

    def check(self) -> None:
        self.check_btn.setEnabled(False)
        self.detail.setText(tr("update.checking"))

        def done(_result: Any) -> None:
            self.check_btn.setEnabled(True)
            self.render(self.updater.status())

        self.bridge.run_async(self.updater.check(force=True), done)

    def _render_safely(self, st: dict[str, Any]) -> None:
        try:
            self.render(st)
        except RuntimeError:          # the page was destroyed (the app is quitting)
            pass

    def render(self, st: dict[str, Any]) -> None:
        from .. import __version__

        release = st.get("available")
        if release:
            self.line.setText(tr("update.available", new=release["version"], current=st.get("current", __version__)))
        else:
            self.line.setText(tr("update.current", version=st.get("current", __version__)) + " — "
                              + tr("update.uptodate"))
        details = []
        if st.get("phase") == "checking":
            details.append(tr("update.checking"))
        elif st.get("error"):
            details.append(tr("update.check_failed", error=st["error"]))
        if release and st.get("skipped"):
            details.append(tr("update.skipped"))
        if st.get("checked_at"):
            details.append(tr("update.checked", time=datetime.fromtimestamp(st["checked_at"]).strftime("%d.%m %H:%M")))
        self.detail.setText(" · ".join(details))
        self.install_btn.setVisible(bool(release))
        self.page.setText(_link(str((release or {}).get("page") or st.get("releases", "")), tr("update.release_page")))


def outcome_message(outcome: dict[str, Any] | None) -> tuple[str, str, bool] | None:
    """(title, text, ok) for the tray after Setup ran, or None."""
    if not outcome:
        return None
    if outcome.get("ok"):
        return tr("update.done_title"), tr("update.done_text", version=outcome.get("version", "")), True
    return (tr("update.failed_title"),
            tr("update.failed_text", version=outcome.get("version", ""), log=outcome.get("log", "")), False)


def recent(ts: float | None, seconds: float = 60.0) -> bool:
    return ts is not None and time.time() - ts < seconds
