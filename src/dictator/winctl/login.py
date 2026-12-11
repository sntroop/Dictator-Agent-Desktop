"""Open at login (study 07 §5.4): HKCU Run value `Dictator`, honoring the user's Startup switch.

Effective state = the Run value exists AND `Explorer\\StartupApproved\\Run\\Dictator` doesn't mark it disabled (the
user can turn it off in Task Manager or Settings › Apps › Startup; Dictator never overrides that choice). A login
launch carries `--login`.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE = "DictatorLocal"
LOGIN_FLAG = "--login"
SETTINGS_URI = "ms-settings:startupapps"


@dataclass
class LoginState:
    registered: bool
    approved: bool | None      # None: Windows has no switch for it yet (counts as on)
    command: str = ""

    @property
    def effective(self) -> bool:
        return self.registered and self.approved is not False

    @property
    def needs_approval(self) -> bool:
        return self.registered and self.approved is False


def default_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" {LOGIN_FLAG}'
    exe = sys.executable
    windowed = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(windowed):
        exe = windowed
    return f'"{exe}" -m dictator.app.main {LOGIN_FLAG}'


def approved_from_bytes(data: bytes | None) -> bool | None:
    """StartupApproved data: first byte even (02, 06) = enabled, odd (03, 07) = disabled by the user."""
    if not data:
        return None
    return data[0] % 2 == 0


def state(run_key: str = RUN_KEY, approved_key: str = APPROVED_KEY, value: str = VALUE) -> LoginState:
    if sys.platform != "win32":
        return LoginState(False, None)
    import winreg
    command = ""
    registered = False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key) as key:
            command, _ = winreg.QueryValueEx(key, value)
            registered = True
    except OSError:
        pass
    approved: bool | None = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, approved_key) as key:
            data, _ = winreg.QueryValueEx(key, value)
            approved = approved_from_bytes(bytes(data) if data else None)
    except OSError:
        pass
    return LoginState(registered, approved, str(command))


def enable(command: str | None = None, run_key: str = RUN_KEY, value: str = VALUE) -> None:
    if sys.platform != "win32":
        raise OSError("launch at login needs Windows")
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, value, 0, winreg.REG_SZ, command or default_command())


def disable(run_key: str = RUN_KEY, value: str = VALUE) -> None:
    if sys.platform != "win32":
        return
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, value)
    except OSError:
        pass


def set_enabled(on: bool, command: str | None = None) -> LoginState:
    enable(command) if on else disable()
    return state()


def launched_at_login(argv: list[str] | None = None) -> bool:
    return LOGIN_FLAG in (sys.argv if argv is None else argv)


def open_startup_settings() -> None:
    if sys.platform == "win32":
        os.startfile(SETTINGS_URI)
