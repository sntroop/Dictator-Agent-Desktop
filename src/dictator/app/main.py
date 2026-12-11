"""dictator-app: the tray application (port of AgentHarnessApp: menu bar item + window).

One copy per Windows user (named mutex). Closing the window hides it to the tray; Quit stops the agent
(up to 45 s, as upstream's graceful shutdown) and exits.
"""
from __future__ import annotations

import sys
import time

from PySide6.QtCore import QLibraryInfo, QLockFile, QRectF, Qt, QTimer, QTranslator
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from ..core.harness import Harness, Status
from . import focus, logo, pages, theme
from .approvals import UiDesk
from .bridge import Bridge
from .i18n import language, set_language, tr
from .window import MainWindow

PHASE_COLORS = {"ready": "#2f9e44", "starting": "#f08c00", "provisioning": "#f08c00", "failed": "#e03131",
                "stopping": "#868e96", "stopped": "#868e96"}


def make_icon(dot: str | None = None) -> QIcon:
    """The app icon (dictator.app.logo) at the sizes Windows asks for, with a status dot for the tray."""
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        logo.paint(p, QRectF(0, 0, size, size).adjusted(size / 32, size / 32, -size / 32, -size / 32))
        if dot:
            d = size * 0.34
            p.setBrush(QColor(dot))
            p.setPen(QPen(QColor("white"), max(1.0, size / 21)))
            p.drawEllipse(QRectF(size - d - size / 64, size - d - size / 64, d, d))
        p.end()
        icon.addPixmap(pm)
    return icon


class TrayApp:
    def __init__(self, app: QApplication, harness: Harness):
        self.app, self.h = app, harness
        self._phase = ""
        self._quitting = False
        self.restart_requested = False
        harness.components["restart_app"] = self.restart
        self.bridge = Bridge(harness)
        pages.register(harness)               # idempotent; main() registers right after build_harness too
        self.hud = self._attach_dictation_hud()
        self.window = MainWindow(harness, self.bridge)
        harness.approvals.add_desk(UiDesk(self.bridge, self.window))
        self.tray = QSystemTrayIcon(make_icon(), app)
        harness.components["tray"] = self.tray          # chat notifications
        menu = QMenu()
        self.status_action = QAction("", menu, enabled=False)
        menu.addAction(self.status_action)
        menu.addSeparator()
        for text, page in ((tr("tray.open"), "chat"), (tr("page.settings"), "settings")):
            act = QAction(text, menu)
            act.triggered.connect(lambda _=False, p=page: self.window.show_page(
                "settings" if p == "chat" and theme.current() is theme.MAC else p))
            menu.addAction(act)
        self.start_action = QAction(tr("tray.start"), menu)
        self.start_action.triggered.connect(self.toggle_agent)
        menu.addAction(self.start_action)
        menu.addSeparator()
        quit_action = QAction(tr("tray.quit"), menu)
        quit_action.triggered.connect(self.quit)
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_tray)
        self.tray.setToolTip(tr("app.name"))
        self.tray.show()
        self.bridge.status_changed.connect(self.on_status)
        self.on_status(harness.status)
        self._update_message_at: float | None = None
        self.tray.messageClicked.connect(self._message_clicked)
        self._wire_updater()

    # --- updates (dictator.update) ---
    def _wire_updater(self) -> None:
        updater = self.h.components.get("updater")
        if updater is None:
            return
        updater.release_mutex = _release_setup_mutex
        updater.hold_mutex = _hold_setup_mutex
        updater.quit_app = lambda: self.bridge.ui(self.quit)         # called from the harness loop
        updater.on_change(lambda st: self.bridge.ui(lambda: self._update_changed(st)))
        self.window.show_update(updater.status())
        from .update_ui import outcome_message

        message = outcome_message(updater.outcome)
        if message is not None:
            title, text, ok = message
            icon = QSystemTrayIcon.MessageIcon.Information if ok else QSystemTrayIcon.MessageIcon.Warning
            QTimer.singleShot(1500, lambda: self.tray.showMessage(title, text, icon))

    def _update_changed(self, st: dict) -> None:
        self.window.show_update(st)
        release = st.get("available")
        updater = self.h.components.get("updater")
        if release and not st.get("skipped") and updater is not None and updater.mark_notified(release["version"]):
            self.tray.showMessage(tr("update.tray_title", version=release["version"]), tr("update.tray_text"),
                                  QSystemTrayIcon.MessageIcon.Information)
            self._update_message_at = time.time()

    def _message_clicked(self) -> None:
        # chat notifications share the tray balloon: only a click soon after the update message opens the dialog
        from .update_ui import recent

        if recent(self._update_message_at, 30.0):
            self._update_message_at = None
            self.window.open_update()

    def _attach_dictation_hud(self):
        """The dictation HUD lives on the Qt main thread; the service calls it from its own threads."""
        service = self.h.components.get("dictation")
        if service is None:
            return None
        try:
            from ..dictation.hud import DictationHUD

            hud = DictationHUD()
            service.attach_hud(hud)
            return hud
        except Exception as e:  # noqa: BLE001 - dictation without a HUD still works
            self.h.log("ui", f"dictation HUD unavailable: {e!r}")
            return None

    def on_tray(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            chat = self.h.status.phase == "ready" and theme.current() is not theme.MAC
            self.window.show_page("chat" if chat else "settings")

    def on_status(self, st: Status) -> None:
        detail = f" — {st.detail}" if st.detail else ""
        self.status_action.setText(f"{tr('phase.' + st.phase)}{detail}"[:80])
        running = st.phase in ("starting", "ready", "provisioning")
        self.start_action.setText(tr("tray.stop") if running else tr("tray.start"))
        if st.phase != self._phase:                       # the icon only changes with the phase
            self.tray.setIcon(make_icon(dot=PHASE_COLORS.get(st.phase)))
        self.tray.setToolTip(f"{tr('app.name')} — {tr('phase.' + st.phase)}")
        if st.phase == "failed" and self._phase != "failed":   # once per failure, not on every detail update
            self.tray.showMessage(tr("app.name"), st.detail or tr("phase.failed"), QSystemTrayIcon.MessageIcon.Warning)
        self._phase = st.phase

    def toggle_agent(self) -> None:
        rt = self.h.components.get("runtime")
        if rt is None:
            return
        running = self.h.status.phase in ("starting", "ready", "provisioning")
        self.bridge.run_async(rt.stop() if running else rt.start())

    def restart(self) -> None:
        """Quit and start a fresh copy once this one has let go of the single-instance lock (language change)."""
        self.restart_requested = True
        self.quit()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.tray.hide()
        self.window.hide()                                # stopping the agent can take a while; don't look frozen
        QApplication.processEvents()
        rt = self.h.components.get("runtime")
        if rt is not None:
            try:
                self.h.submit(rt.stop()).result(45)
            except Exception:  # noqa: BLE001 - quitting anyway
                pass
        self.h.stop_thread()
        if self.hud is not None:
            self.hud.close()
        self.app.quit()


def main() -> int:
    from ..core.tls import use_system_certs

    _cap_blas_threads()
    use_system_certs()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(tr("app.name"))
    app.setStyle("Fusion")
    from ..app.wiring import build_harness

    harness = Harness()
    set_language(harness.config.language)
    _qt_translations(app, language())
    lock = QLockFile(str(harness.paths.home / "app.lock"))
    if not lock.tryLock(100):
        if "--telegram-host" not in sys.argv:
            QMessageBox.information(None, tr("app.name"), tr("app.already_running"))
        return 0
    _hold_setup_mutex()
    theme.apply(app)
    focus.install(app)
    app.setWindowIcon(make_icon())
    build_harness(harness=harness)
    pages.register(harness)
    harness.start_in_thread()
    tray = TrayApp(app, harness)
    from .keys import model_connected

    has_key = model_connected(harness)
    if has_key and harness.components.get("runtime") is not None:
        tray.bridge.run_async(harness.components["runtime"].start())
    from .settings_page import needs_guide

    if "--telegram-host" in sys.argv:
        pass  # Telegram is the visible entry point. The tray and the local API stay available.
    elif needs_guide(harness):                          # the very first run: the step-by-step setup
        QTimer.singleShot(0, tray.window.start_guide)
    elif theme.current() is theme.MAC:
        QTimer.singleShot(0, lambda: tray.window.show_page("settings" if has_key else "model"))
    elif has_key:
        QTimer.singleShot(0, lambda: tray.window.show_page("chat"))
    else:
        QTimer.singleShot(0, lambda: tray.window.show_page("model"))
    code = app.exec()
    lock.unlock()
    if tray.restart_requested:
        _relaunch()
    return code


BLAS_THREADS = "4"
BLAS_MARK = "DICTATOR_SET_OPENBLAS"     # NativeRuntime drops the cap again for the agent's own commands


def _cap_blas_threads() -> None:
    """OpenBLAS (numpy) reserves a buffer per thread: ~750 MB of address space on a 32-thread PC for an app that
    only does light audio math. Four threads reserve ~110 MB. Must run before numpy is first imported (the
    dictation area imports it in build_harness); the user's own setting wins."""
    import os

    if "OPENBLAS_NUM_THREADS" not in os.environ:
        os.environ["OPENBLAS_NUM_THREADS"] = BLAS_THREADS
        os.environ[BLAS_MARK] = "1"


SETUP_MUTEX = "DictatorLocalAppMutex"     # installer/dictator.iss AppMutex: Setup and Uninstall wait until Dictator quits
_mutexes: list[int] = []


def _hold_setup_mutex() -> None:
    """Named mutexes (session and global) that live as long as this process, so an update or uninstall asks the
    user to quit Dictator first instead of replacing libraries that are in use."""
    if sys.platform != "win32":
        return
    import ctypes

    create = ctypes.windll.kernel32.CreateMutexW
    create.restype = ctypes.c_void_p
    for name in (SETUP_MUTEX, "Global\\" + SETUP_MUTEX):
        handle = create(None, False, name)
        if handle:
            _mutexes.append(handle)


def _release_setup_mutex() -> None:
    """Let go of the AppMutex right before the updater starts Setup (Setup refuses to run while it exists);
    Setup then waits for this process to exit before it replaces any file."""
    if sys.platform != "win32":
        return
    import ctypes

    close = ctypes.windll.kernel32.CloseHandle
    while _mutexes:
        close(ctypes.c_void_p(_mutexes.pop()))


def _qt_translations(app: QApplication, lang: str) -> None:
    """Qt's own texts (context menus, standard buttons) in Russian; Qt ships no Uzbek, so uz/en keep English."""
    if lang != "ru":
        return
    translator = QTranslator(app)
    if translator.load(f"qtbase_{lang}", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)


def _relaunch() -> None:
    import os
    import subprocess
    from pathlib import Path

    exe = Path(sys.executable)
    windowed = exe.with_name("pythonw.exe")
    python = str(windowed if windowed.exists() else exe)
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([python, "-m", "dictator.app.main"], creationflags=flags, close_fds=True)  # noqa: S603


if __name__ == "__main__":
    raise SystemExit(main())
