"""Resolve the language used by the desktop and its Telegram services."""
import locale


def system_language() -> str:
    try:
        code = (locale.getlocale()[0] or "").lower()
    except ValueError:
        code = ""
    if code.startswith(("ru", "russian")):
        return "ru"
    if code.startswith(("en", "english")):
        return "en"
    return "uz"


def resolve_language(lang: str) -> str:
    return lang if lang in ("uz", "en", "ru") else system_language()
