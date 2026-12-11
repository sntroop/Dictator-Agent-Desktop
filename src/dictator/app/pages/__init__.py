"""Settings pages for the areas (Telegram, bot, dictation, Windows, memory, skill packs).

`register(harness)` puts a page factory `factory(harness, bridge) -> QWidget` at harness.components["ui.<key>"],
which window.AreaPage shows. An area that registered its own page keeps it. Each factory shows
tr("area.unavailable") when its component is missing.
"""
from __future__ import annotations

from typing import Any

from . import bot, calendar, dictation, memory, packs, phone, telegram, windows

FACTORIES = {
    "ui.calendar": calendar.CalendarPage,
    "ui.phone": phone.PhonePage,
    "ui.telegram": telegram.build,
    "ui.bot": bot.build,
    "ui.dictation": dictation.build,
    "ui.winctl": windows.build,
    "ui.memory": memory.build,
    "ui.packs": packs.build,
}


def register(harness: Any) -> None:
    for key, factory in FACTORIES.items():
        harness.components.setdefault(key, factory)
