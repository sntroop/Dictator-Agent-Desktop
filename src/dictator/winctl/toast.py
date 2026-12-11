"""Windows toast notifications for an unpackaged app (study 07 §5.3).

An unpackaged process can show toasts only under a registered AppUserModelID. Dictator registers
`HKCU\\Software\\Classes\\AppUserModelId\\Dictator.Local` (DisplayName, IconUri) — a per-user key, no admin —
and sets the same id on its own process. Toast XML is built with escaped values only.
"""
from __future__ import annotations

import datetime as dt
import secrets
import sys
from pathlib import Path
from xml.sax.saxutils import escape

AUMID = "Dictator.Local"
DISPLAY_NAME = "Dictator Local"
REMINDER_GROUP = "reminders"
_AUMID_KEY = rf"Software\Classes\AppUserModelId\{AUMID}"


class ToastError(Exception):
    pass


def set_process_aumid(aumid: str = AUMID) -> None:
    """SetCurrentProcessExplicitAppUserModelID: groups the app's windows/taskbar button with its toasts."""
    if sys.platform != "win32":
        return
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(aumid))


def aumid_registered(aumid: str = AUMID) -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{aumid}"):
            return True
    except OSError:
        return False


def register_aumid(display_name: str = DISPLAY_NAME, icon: Path | None = None, aumid: str = AUMID) -> None:
    """Idempotent. The app calls this at start; uninstall calls unregister_aumid()."""
    if sys.platform != "win32":
        raise ToastError("toasts need Windows")
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{aumid}", 0,
                            winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, display_name)
        if icon is not None:
            winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(icon))


def unregister_aumid(aumid: str = AUMID) -> None:
    if sys.platform != "win32":
        return
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{aumid}")
    except OSError:
        pass


def toast_xml(title: str, text: str, attribution: str = "") -> str:
    parts = [f"<text>{escape(title)}</text>", f"<text>{escape(text)}</text>"]
    if attribution:
        parts.append(f'<text placement="attribution">{escape(attribution)}</text>')
    return ('<toast><visual><binding template="ToastGeneric">' + "".join(parts)
            + "</binding></visual></toast>")


def _notifier(aumid: str):
    from winrt.windows.ui.notifications import NotificationSetting, ToastNotificationManager
    notifier = ToastNotificationManager.create_toast_notifier_with_id(aumid)
    try:
        setting = notifier.setting
    except OSError:
        # Registry-registered (unpackaged) app ids raise "Element not found" here although show() works;
        # Windows then applies the user's per-app notification switch itself.
        return notifier
    if setting != NotificationSetting.ENABLED:
        reason = {
            NotificationSetting.DISABLED_FOR_APPLICATION: "notifications are off for Dictator in Windows Settings",
            NotificationSetting.DISABLED_FOR_USER: "notifications are off for this Windows user",
            NotificationSetting.DISABLED_BY_GROUP_POLICY: "notifications are turned off by group policy",
        }.get(setting, "notifications are turned off")
        raise ToastError(reason)
    return notifier


def _document(xml: str):
    from winrt.windows.data.xml.dom import XmlDocument
    doc = XmlDocument()
    doc.load_xml(xml)
    return doc


def show(title: str, text: str, *, aumid: str = AUMID) -> None:
    """Show a toast now. Raises ToastError with a readable reason when Windows won't show it."""
    if sys.platform != "win32":
        raise ToastError("toasts need Windows")
    if not aumid_registered(aumid):
        register_aumid(aumid=aumid)
    from winrt.windows.ui.notifications import ToastNotification
    notifier = _notifier(aumid)
    notifier.show(ToastNotification(_document(toast_xml(title, text))))


def schedule(title: str, text: str, when: dt.datetime, *, aumid: str = AUMID) -> str:
    """Schedule a toast held by Windows itself (it appears even when Dictator isn't running). Returns its tag."""
    if sys.platform != "win32":
        raise ToastError("toasts need Windows")
    if not aumid_registered(aumid):
        register_aumid(aumid=aumid)
    from winrt.windows.ui.notifications import ScheduledToastNotification
    notifier = _notifier(aumid)
    aware = when if when.tzinfo else when.astimezone()
    scheduled = ScheduledToastNotification(_document(toast_xml(title, text)), aware)
    tag = secrets.token_hex(8)   # tags are at most 16 characters on older builds
    scheduled.tag = tag
    scheduled.group = REMINDER_GROUP
    notifier.add_to_schedule(scheduled)
    return tag


def scheduled(aumid: str = AUMID) -> list[dict]:
    if sys.platform != "win32":
        return []
    notifier = _notifier(aumid)
    return [{"tag": s.tag, "group": s.group, "at": s.delivery_time.isoformat()}
            for s in notifier.get_scheduled_toast_notifications()]


def cancel(tag: str, aumid: str = AUMID) -> bool:
    if sys.platform != "win32":
        return False
    notifier = _notifier(aumid)
    for s in notifier.get_scheduled_toast_notifications():
        if s.tag == tag:
            notifier.remove_from_schedule(s)
            return True
    return False
