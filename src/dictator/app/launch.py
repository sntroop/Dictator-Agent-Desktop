"""dictator-app's entry point: a light gate in front of the tray app.

While Setup runs (an update or a reinstall holds its SetupMutex), Dictator must not start: the app loads Python,
Qt and the libraries Setup is replacing, and a locked file would break the update half way. So this module only
uses the standard library and ctypes, and:
  * started by the user during an update: says that Dictator is being updated and opens by itself, and exits;
  * started by Setup at the end of the update (--after-update): waits for Setup to finish, then starts normally.
"""
from __future__ import annotations

import json
import os
import sys
import time

SETUP_MUTEX = "DictatorLocalSetupMutex"           # installer/dictator.iss SetupMutex
AFTER_UPDATE = "--after-update"
WAIT_FOR_SETUP = 120.0

MESSAGES = {
    "uz": "Dictator hozir yangilanmoqda. Yangilash tugagach u o'zi ochiladi.",
    "en": "Dictator is being updated right now. It opens by itself when the update is done.",
    "ru": "Dictator сейчас обновляется. Он откроется сам, когда обновление закончится.",
}


def _mutex_exists(name: str) -> bool:
    """Also True on ERROR_ACCESS_DENIED: Setup's mutex belongs to the elevated administrator. (The same check as
    dictator.update.updater.mutex_exists, kept here so this gate imports nothing but ctypes.)"""
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenMutexW.restype = ctypes.c_void_p
    kernel.OpenMutexW.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p)
    handle = kernel.OpenMutexW(0x00100000, False, name)          # SYNCHRONIZE
    if handle:
        kernel.CloseHandle(ctypes.c_void_p(handle))
        return True
    return ctypes.get_last_error() == 5


def setup_running() -> bool:
    if sys.platform != "win32":
        return False
    return _mutex_exists(SETUP_MUTEX) or _mutex_exists("Global\\" + SETUP_MUTEX)


def _language() -> str:
    home = os.environ.get("DICTATOR_HOME") or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DictatorLocal")
    try:
        with open(os.path.join(home, "config.json"), encoding="utf-8") as fh:
            lang = json.load(fh).get("language") or ""
    except (OSError, ValueError, AttributeError):
        lang = ""
    return lang if lang in MESSAGES else "uz"


def _tell(text: str) -> None:
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "Dictator", 0x40 | 0x40000)   # MB_ICONINFORMATION|TOPMOST
    else:
        print(text, file=sys.stderr)


def main() -> int:
    after_update = AFTER_UPDATE in sys.argv
    if after_update:
        sys.argv = [a for a in sys.argv if a != AFTER_UPDATE]
    if setup_running():
        if not after_update:
            _tell(MESSAGES[_language()])
            return 0
        deadline = time.monotonic() + WAIT_FOR_SETUP
        while setup_running() and time.monotonic() < deadline:
            time.sleep(0.5)
    from .main import main as run_app

    return run_app()


if __name__ == "__main__":
    raise SystemExit(main())
