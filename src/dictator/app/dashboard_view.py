"""Live local HTML/CSS view. The renderer never receives credentials or a native bridge."""
from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from ..automation.dashboard import ASSETS, monitor_payload
from . import theme
from .i18n import tr
from .monitor_panel import event_text, result_text

BINDINGS = (ASSETS / "bindings.js").read_text(encoding="utf-8")
SHELL = """<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
content="default-src 'none'; script-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none';
form-action 'none'; frame-src 'none'; object-src 'none'; worker-src blob:; connect-src 'none'"><style>
body{margin:0;color:var(--fg);background:var(--bg);font-family:'Segoe UI',sans-serif}
[hidden]{display:none!important}</style></head><body><div id="mount"></div></body></html>"""


def make_browser(parent):
    from PySide6.QtWebEngineCore import (
        QWebEnginePage,
        QWebEngineProfile,
        QWebEngineSettings,
        QWebEngineUrlRequestInterceptor,
    )
    from PySide6.QtWebEngineWidgets import QWebEngineView

    class LocalOnly(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):  # noqa: N802
            info.block(info.requestUrl().scheme() not in ("data", "about", "blob"))

    class Page(QWebEnginePage):
        boot = True

        def acceptNavigationRequest(self, url, kind, main):  # noqa: N802
            if self.boot and main and url.scheme() == "data":
                self.boot = False
                return True
            return False

        def createWindow(self, kind):  # noqa: N802
            return None

    view = QWebEngineView(parent)
    view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
    view.setAcceptDrops(False)
    profile = QWebEngineProfile(view)
    profile.blocker = LocalOnly(profile)
    profile.setUrlRequestInterceptor(profile.blocker)
    profile.downloadRequested.connect(lambda item: item.cancel())
    page = Page(profile, view)
    # Destroy the page before its isolated profile, including on application exit.
    profile.setParent(page)
    view.setPage(page)
    settings = page.settings()
    for flag in ("JavascriptEnabled", "LocalStorageEnabled", "LocalContentCanAccessFileUrls",
                 "LocalContentCanAccessRemoteUrls", "JavascriptCanOpenWindows", "PluginsEnabled",
                 "HyperlinkAuditingEnabled", "DnsPrefetchEnabled"):
        settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, flag), False)
    return view


class DashboardView(QFrame):
    def __init__(self, harness, parent, back=None, *, surface="dashboard"):
        super().__init__(parent)
        self.harness, self.surface = harness, surface
        self.store = harness.components["automation"].dashboard.layout(surface)
        self.ready, self.last = False, None
        self.setObjectName("MonitorDashboard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        if back is not None:
            toolbar = QHBoxLayout()
            toolbar.setContentsMargins(12, 7, 12, 7)
            self.back = QPushButton("‹  " + tr("dashboard.chat"))
            self.back.clicked.connect(back)
            toolbar.addWidget(self.back)
            toolbar.addStretch()
            self.edit = QPushButton(tr("dashboard.code"))
            self.edit.clicked.connect(self.edit_source)
            toolbar.addWidget(self.edit)
            lay.addLayout(toolbar)
        try:
            self.browser = make_browser(self)
        except ImportError:
            self.browser = None
            lay.addWidget(QLabel(tr("dashboard.unavailable")), 1)
        else:
            lay.addWidget(self.browser, 1)
            self.browser.loadFinished.connect(self.loaded)
            self.browser.setHtml(SHELL)
        self.apply_theme(theme.current())
        theme.on_change(self, self.apply_theme)

    def apply_theme(self, c):
        self.setStyleSheet(f"QFrame#MonitorDashboard {{background:{c.window};}}")
        if self.browser:
            self.browser.page().setBackgroundColor(QColor(c.page))
        self.last = None

    def loaded(self, ok):
        self.ready = ok
        if ok:
            self.browser.page().runJavaScript(BINDINGS, 1)
            self.refresh()

    def refresh(self, rows=None):
        if not self.ready or not self.isVisible():
            return
        revision, html, _ = self.store.get()
        data = monitor_payload(self.harness, rows, include_images=True, surface=self.surface)
        if self.last == (revision, data):
            return
        self.last = revision, data
        localized = []
        for m in data["monitors"]:
            events = [dict(e, display=event_text(e["kind"], e["text"], e["detail"])) for e in m["events"]]
            localized.append(dict(m, stateLabel=tr("monitor." + m["state"]), kindLabel=tr("monitor." + m["kind"]),
                                  lastDisplay=m["last"] or tr("monitor.never"), resultLabel=result_text(m["result"]),
                                  latestMenu=m["menus"][:1], events=events, latestEvent=events[:1]))
        data = dict(data, monitors=localized)
        data["labels"] = {"title": tr("dashboard.title"), "empty": tr("monitor.empty"), "search": tr("dashboard.search"),
                          "last": tr("monitor.last"), "next": tr("monitor.next"), "result": tr("monitor.result"),
                          "history": tr("monitor.history"), "runs": tr("dashboard.runs"), "tooLarge": tr("dashboard.large"),
                          "transformError": tr("dashboard.transform_error"), "timeout": tr("dashboard.timeout")}
        c = theme.current()
        palette = dict(bg=c.page, card=c.card, fg=c.text, muted=c.muted, line=c.divider, accent=c.accent)
        args = ",".join(json.dumps(x, ensure_ascii=True, separators=(",", ":")) for x in (html, data, palette))
        self.browser.page().runJavaScript("window.renderDashboard(" + args + ")", 1)

    def edit_source(self):
        revision, source, _ = self.store.get()
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("dashboard.code"))
        dlg.resize(760, 540)
        lay = QVBoxLayout(dlg)
        editor = QPlainTextEdit(source)
        from PySide6.QtWidgets import QComboBox

        versions = QComboBox()
        versions.setAccessibleName(tr("dashboard.versions"))
        for version in [revision, *reversed(self.store.versions())]:
            versions.addItem(tr("dashboard.version", n=version), version)
        versions.activated.connect(lambda _: editor.setPlainText(self.store.source(versions.currentData())))
        lay.addWidget(versions)
        lay.addWidget(editor)
        note = QLabel(wordWrap=True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(note)
        buttons = QDialogButtonBox()
        save = buttons.addButton(tr("dashboard.save"), QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(tr("dashboard.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)

        def apply():
            try:
                self.store.save(revision, editor.toPlainText())
            except (ValueError, OSError) as exc:
                note.setText(str(exc))
                return
            dlg.accept()
            self.refresh()

        save.clicked.connect(apply)
        dlg.exec()
