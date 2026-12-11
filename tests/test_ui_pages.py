"""The area settings pages build against a real harness (offscreen Qt), and degrade when a component is missing."""
from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402

PAGES = {
    "ui.telegram": ("telegram_account", "telegram_permissions", "telegram_activity"),
    "ui.bot": ("bot",),
    "ui.dictation": ("dictation",),
    "ui.winctl": ("winctl",),
    "ui.memory": ("memory",),
    "ui.packs": ("packs",),
}


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _delete_later(qapp):
    """Outside an event loop deleteLater() never runs: without this every test's windows pile up and the later
    tests build theirs next to thousands of old widgets."""
    yield
    from PySide6.QtCore import QCoreApplication, QEvent

    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def harness(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("DICTATOR_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DICTATOR_INSECURE_SECRETS", "1")
    from dictator.app import pages
    from dictator.app.wiring import build_harness

    h = build_harness(headless=True)
    pages.register(h)
    return h


@pytest.fixture
def bridge(harness):
    from dictator.app.bridge import Bridge

    return Bridge(harness)


def _texts(widget: QWidget) -> str:
    return "\n".join(lbl.text() for lbl in widget.findChildren(QLabel))


def test_dock_page_motion_and_retargeting(harness, bridge, qapp, monkeypatch):
    from PySide6.QtCore import QAbstractAnimation

    from dictator.app import theme
    from dictator.app.motion import SlidingTabs
    from dictator.app.window import MainWindow

    # The original three-button dock stays on screen throughout navigation in Classic.
    monkeypatch.setattr(theme, "_current", theme.DAY)
    monkeypatch.setattr(theme, "saved_appearance", lambda: "classic")
    monkeypatch.setattr(theme, "reduced_motion", lambda: False)
    win = MainWindow(harness, bridge)
    win.side.tabs["chat"].click()
    win.show()
    qapp.processEvents()
    slide, pill = win.pane_motion.slide, win.side.indicator
    chat, accounts, settings = (win.side.tabs[key] for key in ("chat", "telegram", "settings"))
    assert pill.geometry() == chat.geometry()
    accounts.click()
    assert slide.isVisible() and slide.forward and not slide.after.isNull()
    slide.clock.setCurrentTime(100)
    pill.clock.setCurrentTime(100)
    assert chat.x() < pill.x() < accounts.x()
    intermediate = slide.grab().toImage()
    settings.click()
    assert slide.forward and slide.before.toImage() == intermediate
    accounts.click()
    assert not slide.forward and win.settings.current_key() == "telegram"
    chat.click()
    assert not slide.forward
    slide.clock.setCurrentTime(slide.clock.duration())
    pill.clock.setCurrentTime(pill.clock.duration())
    assert slide.isHidden() and slide.before.isNull() and pill.geometry() == chat.geometry()

    accounts.click()
    slide.clock.setCurrentTime(slide.clock.duration())
    tabs = win.settings.currentWidget().findChild(SlidingTabs)
    tabs.setCurrentIndex(1)
    assert tabs.motion.slide.isVisible()
    tabs.motion.slide.clock.setCurrentTime(tabs.motion.slide.clock.duration())

    monkeypatch.setattr(theme, "reduced_motion", lambda: True)
    chat.click()
    assert slide.isHidden() and pill.clock.state() == QAbstractAnimation.State.Stopped
    assert pill.geometry() == chat.geometry()
    win.hide()
    win.deleteLater()


def test_switch_keyboard_and_blocked_state_rollback(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from dictator.app import theme
    from dictator.app.motion import Switch

    monkeypatch.setattr(theme, "reduced_motion", lambda: False)
    switch = Switch("Test")
    switch.show()
    qapp.processEvents()
    QTest.keyClick(switch, Qt.Key.Key_Space)
    switch.clock.setCurrentTime(55)
    assert switch.isChecked() and 0 < switch.position < 1
    halfway = switch.position
    switch.blockSignals(True)
    switch.setChecked(False)
    switch.blockSignals(False)
    switch.grab()
    assert switch.clock.startValue() == halfway and switch.clock.endValue() == 0.0
    switch.clock.setCurrentTime(switch.clock.duration())
    assert switch.position == 0
    monkeypatch.setattr(theme, "reduced_motion", lambda: True)
    switch.click()
    assert switch.position == 1
    switch.close()


def test_bubble_animation_only_for_new_messages(qapp, monkeypatch):
    from dictator.app import theme
    from dictator.app.chatview import MessageView

    monkeypatch.setattr(theme, "reduced_motion", lambda: False)
    view = MessageView()
    view.show()
    qapp.processEvents()
    entry = {"role": "user", "text": "Example"}
    view.set_messages([entry])
    assert view.rows[-1][2].graphicsEffect() is None
    assert view.add(entry).graphicsEffect() is not None
    view.set_live("first")
    effect = view.live.graphicsEffect()
    assert effect is not None
    view.set_live("first and second")
    assert view.live.graphicsEffect() is effect
    view.set_live(None)
    assert view.add(entry, animate=False).graphicsEffect() is None
    monkeypatch.setattr(theme, "reduced_motion", lambda: True)
    assert view.add(entry).graphicsEffect() is None
    view.close()
    view.deleteLater()


def test_chat_activity_is_live_expandable_and_restored(harness, bridge, qapp):
    from dictator.app.turn_activity import TurnActivity
    from dictator.app.window import ChatPage

    page = ChatPage(harness, bridge)
    msg = {"role": "user", "text": "test", "at": 123}
    page.view.add(msg)
    page._turn_message = msg
    page.busy = True
    page._line({"queued": True, "position": 2})
    assert "2" in page.progress
    page._line({"started": True})
    page._line({"progress": {"type": "tool", "id": "1", "tool": "read_file", "status": "running", "label": "my_file.txt"}})
    assert "my_file.txt" in page.progress
    page._line({"progress": {"type": "tool", "id": "2", "tool": "terminal", "status": "running", "label": "test"}})
    page._line({"progress": {"type": "tool", "id": "2", "tool": "terminal", "status": "failed",
                             "command": "test", "exit_code": 1, "output": "example error"}})
    assert "my_file.txt" in page.progress
    panel = page.view.activity
    assert not panel.head.isChecked() and "my_file.txt" in panel.head.text()
    panel.head.click()
    assert len(panel.rows) == 2 and not panel.rows[0].button.isCheckable()
    panel.rows[1].button.click()
    assert "example error" in panel.rows[1].detail.toPlainText()
    page._line({"stopped": True})
    page._finished()
    assert msg["steps"][0]["status"] == "stopped"
    page.view.set_messages([msg])
    restored = page.view.findChild(TurnActivity)
    assert not restored.head.isChecked()
    restored.head.click()
    assert restored.rows[1].step["exit_code"] == 1
    page.deleteLater()


def test_register_sets_every_factory(harness):
    for key in PAGES:
        assert callable(harness.components[key])


def test_register_keeps_an_area_page(harness):
    from dictator.app import pages

    own = object()
    harness.components["ui.bot"] = own
    pages.register(harness)
    assert harness.components["ui.bot"] is own


@pytest.mark.parametrize("key", list(PAGES))
def test_page_builds(harness, bridge, qapp, key):
    for component in PAGES[key]:
        assert harness.components.get(component) is not None, f"{component} not installed"
    page = harness.components[key](harness, bridge)
    assert isinstance(page, QWidget)
    page.resize(900, 700)
    page.show()
    qapp.processEvents()
    page.close()
    page.deleteLater()
    qapp.processEvents()


@pytest.mark.parametrize("key", list(PAGES))
def test_page_without_component(harness, bridge, qapp, key):
    from dictator.app.i18n import tr

    for component in PAGES[key]:
        harness.components.pop(component, None)
    page = harness.components[key](harness, bridge)
    assert tr("area.unavailable") in _texts(page)
    page.deleteLater()
    qapp.processEvents()


def test_main_window_shows_area_pages(harness, bridge, qapp):
    from dictator.app.i18n import tr
    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    for key in ("telegram", "bot", "dictation", "windows", "memory", "skills"):
        win.show_page(key)
        qapp.processEvents()
        assert win.stack.currentWidget() is win.settings
        assert win.settings.currentWidget() is win.settings.shells[key]
        assert tr("area.unavailable") not in _texts(win.settings.currentWidget()), key
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_qr_errors_use_the_window_language(harness, bridge, monkeypatch):
    from dictator.app.pages import telegram

    monkeypatch.setattr(telegram, "language", lambda: "ru")
    account = harness.components["telegram_accounts"].primary
    account.set_api(123, "ab" * 16)
    tab = telegram.AccountTab(harness, bridge, account)
    tab.render(account._fail("login.qr_expired"))
    assert "Срок действия QR-кода истёк" in tab.message.text()
    tab.deleteLater()


def test_add_account_button_opens_new_qr_with_existing_api(harness, bridge, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from dictator.app.pages import telegram

    group = harness.components["telegram_accounts"]
    group.primary.set_api(123, "ab" * 16)
    group.primary.known_id = group.primary.key = "123"
    group.primary.state, group.primary.display = "ready", "First"
    group.primary.client = Mock()
    page = telegram.AccountTab(harness, bridge, group.primary)
    pending = group.new_login()
    pending.begin_qr_login = AsyncMock(return_value={"state": "qr_waiting", "api_configured": True,
                                                     "qr_url": "tg://login?token=only-a-test"})
    import asyncio

    monkeypatch.setattr(telegram, "run", lambda bridge, widget, coro, done: done(asyncio.run(coro)))
    page.add_btn.click()
    assert page.account is pending and page.selector.count() == 2
    assert page.api_box.isHidden() and not page.qr_row.isHidden()
    assert not page.qr_image.pixmap().isNull()
    pending.begin_qr_login.assert_awaited_once()
    page.selector.setCurrentRow(0)
    assert page.account is group.primary and group.primary.connected
    page.deleteLater()


def test_telegram_permission_tightening_saves_without_asking(harness, bridge):
    from dictator.app.pages.telegram import PermissionsTab

    store = harness.components["telegram_permissions"]
    tab = PermissionsTab(harness, store)
    action = next(a for a, r in store.load().actions.items() if r == "allow")
    assert tab.apply(["set", action, "deny"])
    assert store.load().rule(action) == "deny"
    assert tab.apply(["block", "@someone"])
    assert "@someone" in store.load().blockedChats
    tab.deleteLater()


def test_memory_page_lists_items(harness, bridge, qapp):
    from dictator.app.pages.memory import MemoryPage

    memory = harness.components["memory"]
    memory.remember("Likes green tea", "preference", "test")
    memory.remember("[[Anna]] is their sister", "person", "test")
    memory.remember("Anna lives in Berlin", "person", "test")
    page = MemoryPage(harness, bridge, memory)
    texts = [page.notes.list.item(i).text() for i in range(page.notes.list.count())]
    assert "Likes green tea" in texts
    assert any(t.startswith("Anna") for t in texts)                       # the page made by [[Anna]]
    page.notes.show_node("p:anna")
    html = page.notes.reader.toHtml()
    assert "Anna lives in Berlin" in html and "link:3:anna" in html          # unlinked mention, one click to link
    assert page.graph.view.nodes and any(e[2] == "mention" for e in page.graph.view.edges)
    page.notes.follow("link:3:anna")                                        # no harness loop here: an error note
    page.deleteLater()
    qapp.processEvents()


def test_graph_view_settles_and_stops(qapp):
    from PySide6.QtCore import QPointF

    from dictator.app.graph_view import GraphView

    view = GraphView()
    view.resize(500, 400)
    nodes = [{"id": f"n:{i}", "type": "note", "kind": "fact", "label": f"note {i}"} for i in range(30)]
    nodes.append({"id": "p:x", "type": "page", "kind": "page", "label": "X"})
    edges = [{"source": f"n:{i}", "target": "p:x", "type": "link"} for i in range(30)]
    view.set_data(nodes, edges)
    view.show()
    for _ in range(400):
        if not view.sim.moving:
            break
        view._frame()
    assert not view.sim.moving                                          # cools down by itself: no idle CPU
    xs, ys = view.sim.positions()
    hub = view.index["p:x"]
    pos = view.to_screen(xs[hub], ys[hub])
    assert view.node_at(QPointF(pos)) == hub
    picked = []
    view.selected.connect(picked.append)
    view.select("p:x", center=False)
    assert view.chosen == hub
    view.set_data(nodes[:10] + nodes[-1:], edges[:10])                   # reload keeps known positions
    assert abs(view.sim.positions()[0][view.index["p:x"]] - xs[hub]) < 1e-6
    view.grab()                                                          # paints without errors
    view.close()
    view.deleteLater()
    qapp.processEvents()


def test_new_chat_keeps_the_old_one(harness, bridge, qapp):
    from dictator.app.window import MainWindow

    harness.components["history"].append("local-1", "user", "Birinchi suhbat")
    win = MainWindow(harness, bridge)
    assert win.chat_ids() == ["local-1"]
    win.new_chat()
    ids = win.chat_ids()
    assert len(ids) == 2 and ids[1] == "local-1" and ids[0] != "local-1"
    win.new_chat()                                    # the empty new chat is reused, not stacked
    assert len(win.chat_ids()) == 2
    assert harness.components["history"].messages("local-1")[0]["text"] == "Birinchi suhbat"
    win.deleteLater()
    qapp.processEvents()


def test_messages_for_desktop_chats_are_delivered(harness, bridge, qapp):
    import asyncio

    from dictator.app.window import MainWindow
    from dictator.contracts import AssistantMessage

    win = MainWindow(harness, bridge)
    delivered = asyncio.run(win._deliver(AssistantMessage(chat="local-1", text="Ertalabki hisobot tayyor")))
    assert delivered
    qapp.processEvents()
    assert harness.components["history"].messages("local-1")[-1]["text"] == "Ertalabki hisobot tayyor"
    assert not asyncio.run(win._deliver(AssistantMessage(chat="-268268", text="bot")))
    win.deleteLater()
    qapp.processEvents()


def test_inline_rules_apply_only_visible_actions_and_restore_groups(harness, qapp, monkeypatch):
    from PySide6.QtWidgets import QMenu

    from dictator.app.i18n import tr
    from dictator.app.pages.telegram import ACTION_ROLE, PermissionsTab
    from dictator.app.settings_list import BADGE

    store = harness.components["telegram_permissions"]
    page = PermissionsTab(harness, store)
    group = page.tree.topLevelItem(0)
    group.setExpanded(True)
    child = group.child(0)
    key = child.data(0, ACTION_ROLE)
    before = store.load()
    page.search.setText(key)
    visible = {group.child(j).data(0, ACTION_ROLE) for j in range(group.childCount()) if not group.child(j).isHidden()}
    assert key in visible and len(visible) < group.childCount()
    page.rule_menu(group)
    menu = page.tree.findChild(QMenu)
    next(a for a in menu.actions() if a.text() == tr("rule.deny")).trigger()
    menu.close()
    after = store.load()
    assert child.data(0, BADGE) == tr("rule.deny")
    for j in range(group.childCount()):
        action = group.child(j).data(0, ACTION_ROLE)
        assert after.rule(action) == ("deny" if action in visible else before.rule(action))
    monkeypatch.setattr("dictator.app.pages.telegram.confirm", lambda *args, **kwargs: False)
    page.rule_menu(child)
    menu = next(m for m in page.tree.findChildren(QMenu) if m.isVisible())
    next(a for a in menu.actions() if a.text() == tr("rule.allow")).trigger()
    assert store.load().rule(key) == "deny"
    menu.close()
    page.search.setText("no-matching-action")
    assert page.tree.empty_text
    page.search.clear()
    assert group.isExpanded() and not page.tree.empty_text
    page.deleteLater()
    qapp.processEvents()


def test_schedules_page_lists_jobs(harness, bridge, qapp):
    import datetime as dt

    from dictator.app.schedules import SchedulesPage

    hub = harness.components["automation"]
    hub.automations.schedule("Ertalabki hisobot", "Xabarlarni ko'rib chiq", every_minutes=1440,
                             at=dt.datetime.now().astimezone() + dt.timedelta(hours=1), report_to="local-1")
    page = SchedulesPage(harness, bridge, hub)
    assert page.tree.topLevelItemCount() == 1
    assert page.tree.topLevelItem(0).text(0) == "Ertalabki hisobot"
    page.deleteLater()
    qapp.processEvents()


def test_schedules_page_marks_an_acting_watch_and_can_calm_it(harness, bridge, qapp):
    from dictator.app.schedules import SchedulesPage

    hub = harness.components["automation"]
    item = hub.automations.watch("-100200", title="Hujjatlar", instructions="Havolani yuklab, javob qilib yubor.",
                                 report_to="local-1", act=True)
    page = SchedulesPage(harness, bridge, hub)
    from PySide6.QtWidgets import QMenu

    from dictator.app.i18n import tr
    from dictator.app.settings_list import GLYPH

    row = page.tree.topLevelItem(0)
    assert row.text(0) == "Hujjatlar" and row.data(0, GLYPH) == "bolt"
    page.tree.activate_row(row)
    menu = page.tree.findChild(QMenu)
    calm = next(action for action in menu.actions() if action.text() == tr("sched.stop_acting"))
    page.refresh()  # the timer may rebuild all rows while this menu is visible
    calm.trigger()
    menu.close()
    assert hub.automations.store.find(item.id).act is False
    assert page.tree.topLevelItem(0).data(0, GLYPH) == "monitors"
    page.deleteLater()
    qapp.processEvents()


# --- UI review regressions ------------------------------------------------------------------------------------------


def _visit_all(win, qapp):
    for i in range(len(win.keys)):
        win.nav.setCurrentRow(i)
        qapp.processEvents()
    for key in ("settings", *win.settings.shells):
        win.show_page(key)
        qapp.processEvents()
    win.start_guide()
    for step in range(7):
        win.settings.guide_go(step)
        qapp.processEvents()
    win.settings.close_guide()


def test_window_can_shrink_to_its_minimum(harness, bridge, qapp):
    """No page (Telegram tabs, a long chat title, the agent cards) may push the window's minimum size up."""
    from dictator.app.window import MainWindow

    harness.components["history"].append("local-1", "user", "Juda uzun birinchi xabar " * 8)
    win = MainWindow(harness, bridge)
    win.resize(1400, 900)
    win.show()
    _visit_all(win, qapp)
    hint = win.minimumSizeHint()
    assert hint.width() <= 760 and hint.height() <= 520, hint
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_side_panel_gives_way_on_a_narrow_window(harness, bridge, qapp):
    import time

    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    win.resize(760, 520)
    win.show()
    for _ in range(5):
        qapp.processEvents()
        time.sleep(0.01)
    assert win.split.sizes()[0] == win.side.minimumWidth()
    win.resize(1300, 800)
    for _ in range(5):
        qapp.processEvents()
        time.sleep(0.01)
    assert win.split.sizes()[0] == win.side_width
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_drawer_closes_on_escape_and_keeps_tab_inside(harness, bridge, qapp):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    win.show()
    win.open_drawer()
    qapp.processEvents()
    assert win.drawer.isVisible()
    assert win.drawer.focusNextPrevChild(True)            # Tab is handled by the drawer, not the page behind
    QApplication.sendEvent(win.drawer, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                                 Qt.KeyboardModifier.NoModifier))
    assert win.drawer.closing or not win.drawer.isVisible()            # it slides out (150 ms), then hides
    QApplication.sendEvent(win.drawer, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape,
                                                 Qt.KeyboardModifier.NoModifier))   # a second Esc changes nothing
    deadline = time.monotonic() + 2
    while win.drawer.isVisible() and time.monotonic() < deadline:
        qapp.processEvents()
    assert not win.drawer.isVisible() and not win.drawer.closing
    win.open_drawer()                                                   # reopens from closed, fully shaded
    qapp.processEvents()
    assert win.drawer.isVisible() and not win.drawer.closing
    win.drawer.close_drawer()
    win.open_drawer()                                                   # reopened while sliding out: stays open
    deadline = time.monotonic() + 2
    while win.drawer._anim.state() == win.drawer._anim.State.Running and time.monotonic() < deadline:
        qapp.processEvents()
    assert win.drawer.isVisible() and win.drawer._shade == 1.0
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_deleting_another_chat_keeps_the_open_page(harness, bridge, qapp, monkeypatch):
    from dictator.app import window as w

    harness.components["history"].append("local-1", "user", "Birinchi")
    harness.components["history"].append("local-2", "user", "Ikkinchi")
    win = w.MainWindow(harness, bridge)
    win.show_page("model")
    win.delete_chat("local-2", ask=False)
    assert win.stack.currentWidget() is win.settings
    assert win.settings.currentWidget() is win.settings.shells["model"]
    assert "local-2" not in win.chat_ids()
    win.show_page("chat:local-1")
    win.delete_chat("local-2", ask=False)                 # already gone: nothing changes
    assert win.stack.currentWidget() is win.holders["local-1"]
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_graph_view_drag_survives_reloads_and_hiding(qapp):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    from dictator.app.graph_view import GraphView

    def mouse(kind, pos, buttons=Qt.MouseButton.LeftButton):
        return QMouseEvent(kind, QPointF(pos), QPointF(pos), Qt.MouseButton.LeftButton, buttons,
                           Qt.KeyboardModifier.NoModifier)

    view = GraphView()
    view.resize(500, 400)
    nodes = [{"id": f"n:{i}", "type": "note", "kind": "fact", "label": f"note {i}"} for i in range(25)]
    edges = [{"source": f"n:{i}", "target": "n:0", "type": "link"} for i in range(1, 25)]
    view.set_data(nodes, edges)
    view.show()
    view._settle(2.0)
    xs, ys = view.sim.positions()
    last = view.index["n:24"]
    at = view.to_screen(xs[last], ys[last])
    view.mousePressEvent(mouse(QEvent.Type.MouseButtonPress, at))
    view.mouseMoveEvent(mouse(QEvent.Type.MouseMove, at + QPointF(30, 30)))
    assert view._drag == last and view.sim.target > 0
    view.set_data(nodes[:10], edges[:9])                     # memory changed mid-drag: the drag ends cleanly
    assert view._drag == -1 and view.sim.target == 0
    view.mouseMoveEvent(mouse(QEvent.Type.MouseMove, at + QPointF(40, 40)))
    view.grab()                                              # no stale index while painting
    sig = view._sig
    sim = view.sim
    view.set_data(nodes[:10], edges[:9])                     # the same data again changes nothing
    assert view.sim is sim and view._sig == sig

    xs, ys = view.sim.positions()
    at = view.to_screen(xs[1], ys[1])
    view.mousePressEvent(mouse(QEvent.Type.MouseButtonPress, at))
    view.mouseMoveEvent(mouse(QEvent.Type.MouseMove, at + QPointF(30, 30)))
    assert view._drag == 1
    view.hide()                                              # hidden mid-drag: the release never comes
    assert view._drag == -1 and view.sim.target == 0
    view.show()
    for _ in range(2000):
        if not view.sim.moving:
            break
        view._frame()
    assert not view.sim.moving                               # cools down: no endless 60 fps
    view.mousePressEvent(mouse(QEvent.Type.MouseButtonPress, at))
    view.mouseMoveEvent(mouse(QEvent.Type.MouseMove, at + QPointF(20, 0), Qt.MouseButton.NoButton))
    assert view._press is None                               # a release that went elsewhere doesn't keep dragging
    view.close()
    view.deleteLater()
    qapp.processEvents()


def test_newest_chat_is_the_latest_message_even_under_a_pin(harness, bridge, qapp):
    import time as _time

    from dictator.app.window import MainWindow

    hist = harness.components["history"]
    hist.append("local-1", "user", "Eski")
    _time.sleep(0.01)
    hist.append("local-2", "user", "Yangi")
    win = MainWindow(harness, bridge)
    win.pin_chat("local-1")
    assert win.chat_ids()[0] == "local-1"
    assert win._newest_chat() == "local-2"
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_any_chat_can_be_pinned_on_top(harness, bridge, qapp):
    import json
    import time as _time

    from dictator.app.i18n import tr
    from dictator.app.window import ROW, MainWindow

    hist = harness.components["history"]
    for chat in ("local-1", "local-2", "local-3"):
        hist.append(chat, "user", f"Salom {chat}")
        _time.sleep(0.01)
    win = MainWindow(harness, bridge)
    assert win.chat_ids() == ["local-3", "local-2", "local-1"]
    win.show_page("chat:local-2")
    win.pin_chat("local-1")
    assert win.chat_ids() == ["local-1", "local-3", "local-2"]
    assert win.keys[len(win.PINNED)] == "chat:local-1"
    assert win.keys[win.nav.currentRow()] == "chat:local-2"           # the open chat stays selected
    assert win.nav.item(len(win.PINNED)).data(ROW)["pinned"]
    assert not win.nav.item(len(win.PINNED) + 1).data(ROW)["pinned"]
    win._chat_activity("local-3")                                       # activity never lifts above a pin
    win._chat_activity("local-1")
    assert win.chat_ids()[0] == "local-1"
    win.new_chat()                                                      # a new chat goes under the pins
    assert win.chat_ids()[0] == "local-1" and win.chat_ids()[1].startswith("local-")
    saved = json.loads(harness.paths.state_file("pinned-chats.json").read_text(encoding="utf-8"))
    assert saved == ["local-1"]
    win.toggle_pin("local-3")                                           # the newest pin goes first
    assert win.pins == ["local-3", "local-1"]
    assert win.chat_ids()[:2] == ["local-3", "local-1"]
    win.pin_chat("local-1", False)                                      # back among the others by its last message
    assert win.chat_ids()[0] == "local-3" and win.chat_ids()[-1] == "local-1"
    page = win._page("local-3")
    page._pin_look()
    assert page.pin_action.isVisible() and page.pin_action.text() == tr("chat.unpin")
    win.hide()
    win.deleteLater()
    qapp.processEvents()

    again = MainWindow(harness, bridge)                                 # pins survive a restart
    assert again.pins == ["local-3"] and again.chat_ids()[0] == "local-3"
    again.delete_chat("local-3", ask=False)                             # deleting a chat drops its pin
    assert again.pins == []
    assert json.loads(harness.paths.state_file("pinned-chats.json").read_text(encoding="utf-8")) == []
    again.hide()
    again.deleteLater()
    qapp.processEvents()


def test_slash_command_without_an_agent_explains_instead_of_crashing(harness, bridge, qapp, monkeypatch):
    from dictator.app import window as w

    shown: list[str] = []
    monkeypatch.setattr(w.QMessageBox, "information", lambda *a, **k: shown.append(a[2]))
    harness.turns = None
    page = w.ChatPage(harness, bridge)
    page.input.setPlainText("/help")
    page.send()
    assert shown and not page.busy
    page.deleteLater()
    qapp.processEvents()



def test_unconfigured_chat_opens_model_settings_and_keeps_draft(harness, bridge, qapp, monkeypatch):
    from dictator.app import window as w

    pages = []
    monkeypatch.setattr(w, "confirm_box", lambda *_: True)
    page = w.ChatPage(harness, bridge, open_page=pages.append)
    harness.set_status("ready")
    page.input.setPlainText("draft")
    page.send()
    assert pages == ["model"] and page.input.toPlainText() == "draft"
    assert not page.busy and not page.messages
    page.deleteLater()


@pytest.mark.parametrize("phase", ["starting", "provisioning", "stopping"])
def test_chat_explains_transition_without_dispatch(harness, bridge, qapp, monkeypatch, phase):
    from dictator.app import window as w

    harness.config_store.set(provider="ollama", providerConfigured=True)
    harness.set_status(phase)
    shown = []
    monkeypatch.setattr(w.QMessageBox, "information", lambda _parent, _title, msg: shown.append(msg))
    page = w.ChatPage(harness, bridge)
    page.input.setPlainText("draft")
    page.send()
    assert shown == [w.tr("chat.preparing" if phase == "provisioning" else "chat." + phase)]
    assert page.input.toPlainText() == "draft" and not page.busy
    page.deleteLater()


def test_chat_starts_stopped_runtime_and_keeps_draft(harness, bridge, qapp, monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock

    from dictator.app import window as w

    harness.config_store.set(provider="ollama", providerConfigured=True)
    runtime = harness.components["runtime"]
    start = AsyncMock(return_value=True)
    monkeypatch.setattr(runtime, "start", start)
    monkeypatch.setattr(w, "confirm_box", lambda *_: True)
    monkeypatch.setattr(bridge, "run_async", lambda task: asyncio.run(task))
    page = w.ChatPage(harness, bridge)
    page.input.setPlainText("draft")
    page.send()
    start.assert_awaited_once()
    assert not page.busy and page.input.toPlainText() == "draft"
    page.deleteLater()


def test_fork_desktop_has_no_upstream_updater(tmp_path, monkeypatch, qapp):
    from dictator.app.wiring import build_harness

    monkeypatch.setenv("DICTATOR_HOME", str(tmp_path / "local"))
    assert "updater" not in build_harness().components


def test_model_picker_motion_and_checkmark_only(harness, bridge, qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QVBoxLayout

    from dictator.app import theme
    from dictator.app.model_page import ModelCombo
    from dictator.app.settings_list import TRAILING
    from dictator.app.window import SettingsShell

    monkeypatch.setattr(theme, "reduced_motion", lambda: False)
    content = QWidget()
    content.setMinimumHeight(700)
    layout = QVBoxLayout(content)
    combo = ModelCombo()
    combo.setEditable(True)
    combo.addItems(["alpha", "beta"])
    layout.addWidget(combo)
    layout.addStretch()
    shell = SettingsShell("model", "Models", content)
    shell.resize(550, 400)
    shell.show()
    qapp.processEvents()
    heading = shell.top.heading
    origin = heading.title_rect(0).x()
    shell.scroll.verticalScrollBar().setValue(100)
    heading.clock.setCurrentTime(100)
    assert 0 < heading.progress < 1 and heading.title_rect(heading.progress).x() > origin
    in_motion = heading.grab().toImage()
    speed = heading.velocity
    heading.velocity = 0.0
    assert in_motion != heading.grab().toImage()
    heading.velocity = speed
    shell.frost.capture()
    frost = shell.frost.image.toImage()
    assert frost.hasAlphaChannel() and frost.pixelColor(10, shell.top.height() - 1).alpha() < 10
    heading.clock.setCurrentTime(heading.clock.duration())
    shell.scroll_to_top()
    heading.clock.setCurrentTime(heading.clock.duration())
    assert heading.title_rect(heading.progress).x() == origin
    combo.showPopup()
    picker = combo.picker
    picker.animation.setCurrentTime(65)
    assert 0 < picker.progress < 1 and not picker.grab().isNull()
    picker.animation.setCurrentTime(picker.animation.duration())
    first, second = (picker.list.topLevelItem(i) for i in (0, 1))
    assert first.isSelected() and first.data(0, TRAILING) == "check" and not second.data(0, TRAILING)
    pic = picker.list.viewport().grab()
    image = pic.toImage()
    x = image.width() // 2
    def background(row):
        y = round(picker.list.visualItemRect(row).center().y() * pic.devicePixelRatio())
        return image.pixelColor(x, y)
    assert background(first) == background(second)
    picker.search.setText("missing")
    assert picker.list.empty_text and picker.list.currentItem() is None
    picker.search.setText("beta")
    QTest.keyClick(picker.search, Qt.Key.Key_Return)
    assert combo.currentText() == "beta" and combo.picker is None
    shell.deleteLater()
    qapp.processEvents()


def test_chat_header_sets_this_chats_model_and_bypass(harness, bridge, qapp, monkeypatch):
    from dictator.app import window as w
    from dictator.app.i18n import tr

    harness.components["seal"].migrate()                 # the app does this at start (bypass "on" is sealed)
    harness.config_store.set(provider="openrouter", model="anthropic/claude-sonnet-5.5")
    page = w.ChatPage(harness, bridge, "local-7")
    other = w.ChatPage(harness, bridge, "local-8")
    assert page.model_button.text() == "claude-sonnet-5.5"
    button = page.model_button
    button._models, button._loaded_for = [{"id": "openai/gpt-5.5"}, {"id": "google/gemini-3-pro"}], "openrouter"
    button.click()
    picker = button.picker
    texts = [picker.list.topLevelItem(i).text(0) for i in range(picker.list.topLevelItemCount())]
    assert any("anthropic/claude-sonnet-5.5" in t for t in texts) and "google/gemini-3-pro" in texts
    picker.search.setText("gpt-5.5")
    picker.return_action()
    assert harness.chat_settings.model_for("local-7", "openrouter") == "openai/gpt-5.5"
    assert page.model_button.text() == "gpt-5.5" and other.model_button.text() == "claude-sonnet-5.5"

    asked: list[str] = []
    monkeypatch.setattr(w, "confirm_box", lambda *a, **k: asked.append(a[1]) or False)
    page.permission_menu.choose("on")                     # declined: nothing changes
    assert asked and harness.chat_settings.bypass_choice("local-7") == "default"
    monkeypatch.setattr(w, "confirm_box", lambda *a, **k: True)
    page.permission_menu.choose("on")
    assert harness.bypass_permissions("local-7") and tr("bypass.badge") in page.permission_menu.title()
    assert not harness.bypass_permissions("local-8") and tr("bypass.badge") not in other.permission_menu.title()
    page.permission_menu.choose("default")
    assert not harness.bypass_permissions("local-7")
    for p in (page, other):
        p.deleteLater()
    qapp.processEvents()


def test_chat_header_texts_exist_in_every_language():
    from dictator.app.i18n import STRINGS

    keys = [k for k in STRINGS if k.startswith(("chat.model.", "chat.bypass."))]
    assert len(keys) > 15
    for key in keys:
        assert all(STRINGS[key].get(lang) for lang in ("uz", "en", "ru")), key

def test_windows_page_picks_which_chrome_and_keeps_the_token(harness, bridge, qapp, monkeypatch):
    from dictator.app.i18n import tr
    from dictator.winctl import chrome

    monkeypatch.setattr(chrome, "extension_profiles", lambda user_data: [])        # no extension in this test
    monkeypatch.setattr(chrome, "chrome_installed", lambda: True)
    page = harness.components["ui.winctl"](harness, bridge)
    page.show()
    qapp.processEvents()
    component = harness.components["chrome"]
    assert page.chrome_mode.count() == len(chrome.MODES) and page.chrome_mode.currentData() == "auto"
    assert tr("win.chrome.why.no_extension") in page.chrome_where.text()
    assert not page.chrome_store.isHidden() and page.chrome_retry.isHidden()
    page.chrome_mode.setCurrentIndex(page.chrome_mode.findData("incognito"))
    assert component.mode() == "incognito" and component.plan().kind == "incognito"
    assert page.chrome_store.isHidden()
    page.chrome_token.setText("abc-123")
    page.save_chrome_token()
    assert component.has_token() and page.chrome_token.text() == ""
    assert page.chrome_token.placeholderText() == tr("win.chrome.token.saved")
    page.clear_chrome_token()
    assert not component.has_token() and not page.chrome_token_clear.isEnabled()
    page.close()
    page.deleteLater()
    qapp.processEvents()


def test_chrome_texts_exist_in_every_language():
    from dictator.app.i18n import STRINGS

    keys = [k for k in STRINGS if k.startswith("win.chrome.")]
    assert len(keys) > 25
    for key in keys:
        assert all(STRINGS[key].get(lang) for lang in ("uz", "en", "ru")), key


def test_attachments_respect_the_message_limits(harness, bridge, qapp, monkeypatch, tmp_path):
    from dictator.app import window as w

    notices: list[str] = []
    monkeypatch.setattr(w.QMessageBox, "information", lambda *a, **k: notices.append(a[2]))
    monkeypatch.setattr(w, "MAX_FILE_BYTES", 10)
    small, big = tmp_path / "a.txt", tmp_path / "b.txt"
    small.write_bytes(b"12345")
    big.write_bytes(b"x" * 50)
    page = w.ChatPage(harness, bridge)
    page.add_files([str(small), str(big)])
    assert [a["name"] for a in page.attachments] == ["a.txt"]
    assert notices and "b.txt" in notices[0]
    page.deleteLater()
    qapp.processEvents()


def test_paste_remove_send_and_reopen_media(harness, bridge, qapp, monkeypatch, tmp_path):
    from PySide6.QtCore import QMimeData
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QToolButton

    from dictator.app import attachments, window

    page = window.ChatPage(harness, bridge)
    page.show()
    qapp.processEvents()
    image = QImage(320, 160, QImage.Format.Format_RGB32)
    image.fill(0xff3176b0)
    source = QMimeData()
    source.setImageData(image)
    assert page.input.canInsertFromMimeData(source)
    page.input.insertFromMimeData(source)
    photo = page.attachments[0]
    assert page.preview.isVisible() and page.preview.files == [photo] and not page.messages
    page.preview.caption.setPlainText("Local caption")
    page.preview.reject()
    assert page.preview is None and page.input.toPlainText() == "Local caption"
    assert not page.strip.tiles[0].photo.isNull() and page.bar.has_files

    doc = tmp_path / "notes.txt"
    doc.write_bytes(b"exact original")
    page.add_files([str(doc)] * 2)
    page.strip.tiles[1].findChild(QToolButton).click()
    assert len(page.strip.tiles) == 2 and page.attachments[0] is photo

    monkeypatch.setattr(page, "_can_send", lambda _: True)
    monkeypatch.setattr(bridge, "run_async", lambda coro, callback: coro.close())
    page.strip.review.click()
    assert page.preview.isVisible()
    page.preview.send.click()
    assert page.preview is None and not page.strip.isVisible() and not page.bar.has_files
    assert page.messages[-1]["text"] == "Local caption"
    bubble = next(b for _role, _row, b in reversed(page.view.rows) if b is not None)
    assert bubble.label.text() == "Local caption" and len(bubble.media) == 2
    uploads = harness.components["uploads"].add_many(page.messages[-1]["attachments"])
    refs = [{"id": u.id, "name": u.name, "mime_type": u.mime, "size": len(u.data)} for u in uploads]
    page._line({"attachments": refs, "at": 1234})
    assert page.messages[-1]["attachments"] == refs and all("data" not in tile.file for tile in bubble.media)
    page.view.set_messages(page.messages)
    picture, document = page.view.rows[-1][2].media
    assert picture.photo.size() == image.size()
    picture.click()
    viewer = page.findChild(attachments.PhotoViewer)
    assert viewer and viewer.photo.size() == image.size()
    viewer.close()
    output = tmp_path / "saved.txt"
    monkeypatch.setattr(attachments.QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
    document.click()
    assert output.read_bytes() == doc.read_bytes()
    page.hide()
    page.deleteLater()


def test_secret_names_are_validated(harness, bridge, qapp, monkeypatch):
    from dictator.app import window as w

    warnings: list[str] = []
    answers = iter(["my-key"])
    monkeypatch.setattr(w, "ask_text", lambda *a, **k: next(answers))
    monkeypatch.setattr(w.QMessageBox, "warning", lambda *a, **k: warnings.append(a[2]))
    page = w.SecretsPage(harness)
    page.add()
    assert warnings and harness.secrets.env_names() == []
    answers = iter(["github_token", "s3cret"])
    page.add()
    assert harness.secrets.env_names() == ["GITHUB_TOKEN"]
    page.deleteLater()
    qapp.processEvents()


def test_destructive_confirmations_default_to_cancel(qapp, monkeypatch):
    from dictator.app import window as w

    seen = {}

    def fake_exec(box):
        seen["default"] = box.defaultButton().text()
        seen["escape"] = box.escapeButton().text()
        seen["buttons"] = [b.text() for b in box.buttons()]
        return 0

    monkeypatch.setattr(w.QMessageBox, "exec", fake_exec)
    assert not w.confirm_box(None, "Delete?", "Remove", danger=True)
    assert seen["default"] == seen["escape"] == w.tr("btn.cancel")
    assert "Remove" in seen["buttons"] and not any(b.replace("&", "") in ("Yes", "No") for b in seen["buttons"])


def test_review_button_is_not_styled_as_destructive(harness, bridge, qapp):
    from PySide6.QtWidgets import QPushButton

    from dictator.app.i18n import tr
    from dictator.app.window import AreaPage

    page = AreaPage(harness, bridge, "memory", tr("page.memory"))
    review = next(b for b in page.findChildren(QPushButton) if b.text() == tr("mem.review"))
    assert review.property("danger") is not True
    page.deleteLater()
    qapp.processEvents()


# --- chat list, Settings, setup guide, conversations from the bot ---------------------------------------------------


def _wait(qapp, cond, seconds=5.0):
    import time

    deadline = time.time() + seconds
    while not cond() and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)


def test_chat_list_holds_only_conversations_and_the_pinned_pages(harness, bridge, qapp):
    from dictator.app.window import MainWindow

    harness.components["history"].append("local-1", "user", "Salom")
    win = MainWindow(harness, bridge)
    assert win.keys[:2] == ["schedules", "activity"]
    assert all(k.startswith("chat:") for k in win.keys[2:])
    for key in ("home", "model", "agent", "telegram", "bot", "dictation", "windows", "memory", "secrets", "about"):
        assert key not in win.keys
    assert win.keys[win.nav.currentRow()] == "chat:local-1"   # opens on the newest chat, not a pinned page
    win.deleteLater()
    qapp.processEvents()


def test_composer_uses_model_capabilities_and_real_effort_setting(harness, bridge, qapp):
    from dictator.app.window import ChatPage

    harness.config_store.set(provider="openai", model="gpt-5.1", effort="high")
    page = ChatPage(harness, bridge)
    page.show()
    effort = page.effort_button
    assert page.bar.isAncestorOf(page.model_button) and page.bar.isAncestorOf(effort)
    assert effort.isVisible() and effort.text() == effort.label("high")
    effort._fill()
    next(action for action in effort.menu().actions() if action.text() == effort.label("low")).trigger()
    assert harness.config.effort == "low" and effort.text() == effort.label("low")
    harness.config_store.set(provider="custom", model="gpt-6.1-terra")
    page.show_header()
    assert effort.isVisible() and effort.text() == effort.label("low")
    harness.config_store.set(provider="custom", model="local")
    page.show_header()
    assert effort.isHidden()
    page.close()
    page.deleteLater()


def test_sidebar_project_members_and_agent_survive_reopen(harness, bridge, qapp, monkeypatch):
    from PySide6.QtCore import QTimer

    from dictator.app import window as w

    win = w.MainWindow(harness, bridge)
    monkeypatch.setattr(w, "ask_text", lambda *a, **kw: "Notes")
    win.side.projects.add.click()
    chat = win.chat.chat
    assert "Notes" in win.chat.top.subtitle.full_text()
    assert win.projects.owner(chat) == "Notes" and win.chat_ids().count(chat) == 1
    win.chat.compose_button.click()
    assert win.chat.chat != chat and win.projects.owner(win.chat.chat) == "Notes"
    win.side.new_row.click()
    assert win.chat.chat != chat
    win.move_chat(win.chat.chat, "Notes")
    def fill_agent():
        editor = win.findChild(w.AgentEditor)
        ok = editor.create_button
        assert not ok.isEnabled()
        editor.name.setText("Reviewer")
        editor.instructions.setPlainText("Find missing dates.")
        ok.click()
    QTimer.singleShot(0, fill_agent)
    win.side.agents.add.click()
    agent = harness.components["automation"].agents.find("Reviewer")
    assert win.chat.chat == agent.chat_key and win.chat.top.title.full_text() == agent.name
    win.side.search.setText("review")
    assert win.side.agents.tree.topLevelItemCount() == 1
    second = w.MainWindow(harness, bridge)
    assert chat in second.holders and len(second.projects.folders["Notes"]) == 3
    second.open_library_chat(chat)
    assert second.chat.chat == chat
    second.move_chat(chat, None)
    assert second.projects.owner(chat) is None and not second.nav.isRowHidden(second.keys.index("chat:" + chat))
    for window in (win, second):
        window.hide()
        window.deleteLater()
    qapp.processEvents()


def test_chat_microphone_returns_to_its_draft_and_cancels_on_navigation(harness, bridge, qapp, monkeypatch):
    import asyncio
    from threading import Event
    from types import SimpleNamespace

    from dictator.app.window import MainWindow

    class Capture:
        def __init__(self):
            self.cancelled = Event()
            self.open = False

        def start(self):
            self.open = True

        def close(self):
            self.open = False

        async def finish(self):
            self.close()
            return "Билеты куплены"

    capture = Capture()
    harness.components["dictation"] = SimpleNamespace(
        chat_capture=lambda *_: capture, worker=SimpleNamespace(status=SimpleNamespace(state="ready")))
    def run(coro, done=None):
        result = asyncio.run(coro)
        if done:
            done(result)
    monkeypatch.setattr(bridge, "run_async", run)
    win = MainWindow(harness, bridge)
    win.show_page("local-1")
    page = win.chat
    bar = page.bar
    assert bar.mic.isVisible() and not bar.send_btn.isVisible()
    bar.mic.click()
    assert capture.open and bar.voice_state == "recording" and bar.voice_note.isVisible()
    bar.input.send.emit()
    assert bar.voice_state == "recording"
    bar.mic.click()
    assert not capture.open and not bar.voice_state
    assert bar.input.toPlainText() == "Билеты куплены" and bar.send_btn.isVisible()
    assert not page.messages
    bar.mic.click()
    win.new_chat()
    assert capture.cancelled.is_set() and not capture.open and not bar.voice_state
    assert bar.input.toPlainText() == "Билеты куплены" and not win.chat.input.toPlainText()
    win.hide()
    win.deleteLater()


def test_dropdown_windows_clip_corners_after_open_and_resize(harness, bridge, qapp):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QComboBox, QMenu

    from dictator.app import theme
    from dictator.app.window import MainWindow

    theme.apply(qapp)
    win = MainWindow(harness, bridge)
    win.show()
    win.show_page("local-1")
    menu = win.chat.effort_button.menu()
    menu.addAction("Initial")
    submenu = QMenu(win)
    submenu.addAction("Action")
    combo = QComboBox(win)
    combo.addItems(["First", "Second"])
    try:
        for popup in (menu, submenu, combo.view().window()):
            if popup is combo.view().window():
                combo.showPopup()
            else:
                popup.popup(QPoint(30, 30))
            qapp.processEvents()
            for width in (popup.width(), popup.width() + 23):
                popup.resize(width, popup.height())
                qapp.processEvents()
                region = popup.mask()
                assert region.contains(popup.rect().center())
                assert not any(region.contains(point) for point in (
                    popup.rect().topLeft(), popup.rect().topRight(), popup.rect().bottomRight()))
            popup.hide()
    finally:
        combo.hidePopup()
        win.hide()
        win.deleteLater()


def test_provider_rows_and_popup_stay_rounded_during_motion(qapp, monkeypatch):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QComboBox, QVBoxLayout

    from dictator.app import theme
    from dictator.app.menu_motion import MenuExit

    monkeypatch.setattr(theme, "reduced_motion", lambda: False)
    theme.apply(qapp)
    host = QWidget()
    host.resize(500, 330)
    layout = QVBoxLayout(host)
    combo = QComboBox()
    combo.addItems(["OpenRouter", "OpenAI", "Custom"])
    layout.addWidget(combo)
    layout.addStretch()
    host.show()
    try:
        combo.showPopup()
        view = combo.view()
        popup = view.window()
        clock = popup._appearance_clock
        clock.pause()
        for ms in (45, 110, clock.duration()):
            clock.setCurrentTime(ms)
            pic = popup.grab()
            pixels = pic.toImage()
            for point in (pixels.rect().topLeft(), pixels.rect().topRight(), pixels.rect().bottomLeft()):
                assert pixels.pixelColor(point).alpha() == 0
        rect = view.visualRect(view.currentIndex()).translated(view.viewport().mapTo(popup, QPoint()))
        dpr = pic.devicePixelRatio()
        def color(x, y):
            return pixels.pixelColor(round(x * dpr), round(y * dpr)).name()
        assert color(rect.x() + 1, rect.y() + 1) == theme.current().card
        assert color(rect.x() + rect.width() // 2, rect.center().y()) == theme.current().hover
        combo.hidePopup()
        tail = host.findChild(MenuExit)
        assert tail is not None and tail.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        combo.showPopup()
        assert popup._appearance_clock is not None
        QTest.keyClick(view, Qt.Key.Key_Down)
        QTest.keyClick(view, Qt.Key.Key_Return)
        assert combo.currentText() == "OpenAI" and not popup.isVisible()
        monkeypatch.setattr(theme, "reduced_motion", lambda: True)
        combo.showPopup()
        assert popup.graphicsEffect() is None
    finally:
        combo.hidePopup()
        host.close()
        host.deleteLater()


def test_inspector_reverses_from_current_layout(harness, bridge, qapp, monkeypatch):
    from dictator.app import theme
    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    win.resize(880, 650)
    win.show()
    win.show_page("local-1")
    panel = win.monitor_panel
    panel.tabs.setCurrentIndex(1)
    qapp.processEvents()
    original = win.chat.width()
    monkeypatch.setattr(theme, "reduced_motion", lambda: False)
    win.chat.monitor_button.click()
    panel.animation.setCurrentTime(120)
    mid = panel.x()
    assert 0 < panel.progress < 1 and win.chat.view._preview is not None
    assert win.chat.mapTo(win.centralWidget(), win.chat.rect().topRight()).x() < mid
    panel.dismiss()
    assert panel.x() == mid
    panel.animation.setCurrentTime(panel.animation.duration())
    _wait(qapp, lambda: panel.isHidden() and win.chat.view._preview is None)
    assert win.chat.width() == original and win.chat.view.scroll.isVisible()
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_sidebar_routes_and_search_return_to_open_chat(harness, bridge, qapp):
    from dictator.app.i18n import tr
    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    from PySide6.QtWidgets import QMenu

    win.side.compose_btn.click()
    menu = win.side.compose_btn.findChild(QMenu)
    assert menu.isVisible()
    assert [action.text() for action in menu.actions()] == [
        tr("btn.new_chat"), tr("workspace.new_project"), tr("workspace.new_agent")]
    menu.actions()[0].trigger()
    menu.close()
    current = win.chat.chat
    win.side.tabs["telegram"].click()
    assert win.settings.current_key() == "telegram" and win.side.tabs["telegram"].isChecked()
    win.side.tabs["settings"].click()
    assert win.settings.current_key() == "home" and win.side.tabs["settings"].isChecked()
    win.side.shortcuts["activity"].click()
    assert win.stack.currentWidget() is win.shells["activity"]
    row = win.keys.index("activity")
    assert win.nav.isRowHidden(row)
    win.side.chats_button.click()
    _wait(qapp, win.side.recents_body.isHidden)
    win.side.search.setText(tr("page.activity"))
    assert not win.side.recents_body.isHidden() and not win.nav.isRowHidden(row)
    win.side.tabs["chat"].click()
    assert win.chat.chat == current and win.nav.isRowHidden(row)
    win.deleteLater()
    qapp.processEvents()


async def test_desktop_tool_file_review_and_call_sheet(harness, bridge, qapp):
    import base64

    from PySide6.QtWidgets import QPushButton

    from dictator.api.turns import install
    from dictator.app.call_notes import CallNotebook
    from dictator.app.message_card import MessageCard
    from dictator.app.window import MainWindow
    from dictator.contracts import ToolContext

    turns = install(harness, None)
    win = MainWindow(harness, bridge)
    win.show()
    page = win.chat
    ctx = ToolContext(chat=page.chat, session_key="sample")
    turns.desktop_project_turns["sample"] = (page.chat, None)
    service = harness.tool_services["widgets"]
    data = {"name": "guide.txt", "data": base64.b64encode(b"hello").decode(), "caption": "Guide"}
    assert (await service.call("send_file", data, ctx)).ok
    files = turns.history.messages(page.chat)[-1]["attachments"]
    assert turns.uploads.get(files[0]["id"]).data == b"hello"
    assert not (await service.call("send_file", data, ToolContext(chat="local-else", session_key="sample"))).ok
    assert (await service.call("show_table", {"rows": [[0, True], [7, ""]]}, ctx)).ok
    assert (await service.call("show_review", {"text": "draft", "to": "Alice"}, ctx)).ok
    qapp.processEvents()
    review = next(c for c in page.findChildren(MessageCard) if c.card["kind"] == "review")
    review.findChildren(QPushButton)[1].click()
    assert "draft" in page.input.toPlainText() and "Alice" in page.input.toPlainText()
    win.open_call_notes(page)
    sheet = win.findChild(CallNotebook)
    assert sheet.isVisible() and not sheet.recording and not sheet.store.list(page.chat)
    sheet.reject()
    assert sheet.stop_signal.is_set()
    from dictator.app.card_library import CardLibrarySheet

    win.open_card_library(page)
    cards = win.findChild(CardLibrarySheet)
    cards.name.setText("sample-counter")
    cards.save()
    cards.preview()
    preview = next(c for c in cards.findChildren(MessageCard) if c.card["kind"] == "interactive")
    preview.findChild(QPushButton).click()
    assert preview.card["values"]["score"] == 1
    assert harness.card_library.get("sample-counter")["version"] == 1
    win.deleteLater()
    qapp.processEvents()


def test_group_editor_shortcuts_and_temporary_chat(harness, bridge, qapp):
    from PySide6.QtCore import Qt

    from dictator.app.group_editor import GroupEditor
    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    win.show()
    hub = win.agent_hub
    first = hub.agents.create("Reader", "Read the brief.")
    second = hub.agents.create("Editor", "Edit the text.")
    editor = GroupEditor(win, hub.agents.visible(), {"name": "Desk", "members": [second.id, first.id]})
    assert editor.save.isEnabled() and editor.values()["members"] == [second.id, first.id]
    editor.summary.setCheckState(Qt.CheckState.Checked)
    group = hub.groups.create(**editor.values())
    win.open_library_chat(group.chat_key)
    assert win.chat.source == "group" and win.chat.top.title.full_text() == "Desk"
    win.new_chat()
    original = win.chat.chat
    shortcut = harness.shortcuts.save("Review", "Read {{name}} and {{name}}", original, True)
    win.chat.shortcut_bar.refresh()
    assert win.chat.shortcut_bar.isVisible()
    win.chat.view.quote.emit("first\nsecond")
    assert win.chat.input.toPlainText() == "> first\n> second\n\n"
    assert harness.shortcuts.expand(shortcut["prompt"], {"name": "sample"}) == "Read sample and sample"
    win.new_temporary_chat()
    temporary = win.chat.chat
    assert win.chat.drafts is None and harness.shortcuts.visible(temporary) == []
    win.chat.input.setPlainText("private draft")
    win.open_library_chat(original)
    _wait(qapp, lambda: temporary not in win.holders)
    assert win.chat.input.toPlainText() == "> first\n> second\n\n"
    assert not win.history.messages(temporary) and temporary not in win.history.drafts.chats()
    win.toggle_floating()
    assert win.side.isHidden() and win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    win.toggle_floating()
    assert not win.side.isHidden()
    editor.deleteLater()
    win.deleteLater()
    qapp.processEvents()


def test_contextual_specialists_and_prompt_shortcuts(harness, bridge, qapp):
    from PySide6.QtWidgets import QMenu

    from dictator.app.i18n import tr
    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    win.new_chat()
    page = win.chat
    agent = win.agent_hub.agents.create("Blender", "Render images and models.")
    win.agent_hub.agents.create("Calendar", "Plan meetings.")
    prompt = "Render this in Blender please"
    messages = [{"role": "user", "text": prompt}] * 2
    page.messages = messages
    win._saved[page.chat] = messages
    menu = QMenu(win)
    win.fill_chat_profile(page.chat, menu)
    matching = next(action.menu() for action in menu.actions() if action.text() == tr("workspace.suggested_agents"))
    assert [a.text() for a in matching.actions()] == ["Blender"]
    matching.actions()[0].trigger()
    assert harness.chat_profiles.get(page.chat)["agent"] == agent.id
    assert harness.shortcuts.suggestions(page.chat, messages) == [prompt]
    harness.shortcuts.save("Saved", prompt, page.chat)
    assert harness.shortcuts.suggestions(page.chat, messages) == []
    harness.shortcuts.save("Translate this", "Translate: {{message}}", page.chat)
    message_menu = QMenu(win)
    page.shortcut_bar.add_message_actions(message_menu, "selected passage")
    message_menu.actions()[0].menu().actions()[0].trigger()
    assert page.input.toPlainText() == "Translate: selected passage"
    assert len(page.messages) == 2
    win.deleteLater()
    qapp.processEvents()


def test_workspace_close_before_open_cannot_reopen_and_invalid_lease_cannot_take_over(harness, bridge, qapp):
    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    workspace = win.telegram_workspace
    chat = "local-td-42"
    assert workspace.command("close", "1" * 32, chat) == {}
    assert "error" in workspace.command("open", "1" * 32, chat)
    assert "error" in workspace.command("touch", "2" * 32, chat)
    assert workspace.surface is None
    win.deleteLater()


def test_settings_holds_every_section_and_goes_back(harness, bridge, qapp):
    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    win.show_page("settings")
    assert win.stack.currentWidget() is win.settings
    assert win.settings.currentWidget() is win.settings.home
    assert win.nav.currentRow() == -1                           # no chat row looks selected meanwhile
    assert set(win.settings.shells) == {"model", "agent", "memory", "secrets", "telegram", "bot", "dictation",
                                        "windows", "skills", "about", "calendar", "phone", "appearance"}
    win.settings.home_page.rows["agent"].clicked.emit()
    assert win.settings.currentWidget() is win.settings.shells["agent"]
    win.settings.shells["agent"].top.back.click()
    assert win.settings.currentWidget() is win.settings.home
    win.show_page("home")                                       # the old home page is the settings home now
    assert win.settings.currentWidget() is win.settings.home
    win.nav.setCurrentRow(win.keys.index("schedules"))
    assert win.stack.currentWidget() is win.shells["schedules"]
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_first_run_opens_the_setup_guide_once(harness, bridge, qapp):
    from dictator.app import settings_page as sp
    from dictator.app.window import MainWindow

    assert sp.needs_guide(harness)
    win = MainWindow(harness, bridge)
    win.start_guide()
    area = win.settings
    assert area.guiding and area.currentWidget() is area.welcome
    area.bars.next_btn.click()                                  # "Get started"
    assert area.currentWidget() is area.shells["model"]
    assert area.bars.stepper.current == 0
    assert area.bars.skip_btn.isVisibleTo(area.bars.foot) and not area.bars.next_btn.isVisibleTo(area.bars.foot)
    area.bars.skip_btn.click()                                  # the model is not set up yet: Skip, not Next
    assert area.currentWidget() is area.shells["agent"]
    win.show_page("telegram")                                   # a section of the guide opens as its step
    assert area.guide_step == sp.GUIDE.index("telegram") + 1
    area.guide_go(len(sp.GUIDE) + 1)
    assert area.currentWidget() is area.done
    area.bars.next_btn.click()                                  # "Open the chat"
    assert not area.guiding and win.stack.currentWidget() is not area
    assert sp.guide_finished(harness) and not sp.needs_guide(harness)
    assert area.shells["model"].top.back.isVisibleTo(area.shells["model"].top)   # the back arrows return
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_guide_texts_exist_in_every_language():
    from dictator.app.i18n import STRINGS
    from dictator.app.settings_page import GUIDE

    keys = [f"{prefix}.{k}" for k in GUIDE for prefix in ("guide.why", "guide.what", "guide.short", "home.step")]
    keys += ["chat.src.bot_note", "chat.src.api_note", "page.settings"]
    for key in keys:
        assert set(STRINGS[key]) >= {"uz", "en", "ru"}, key


def test_bot_and_app_chats_are_listed_and_can_be_continued(harness, bridge, qapp, monkeypatch):
    from dictator.app import window as w
    from dictator.contracts import BOT_CHAT

    hist = harness.components["history"]
    hist.append("local-1", "user", "Desktop")
    hist.append(BOT_CHAT, "user", "Botdan salom")
    hist.append(BOT_CHAT, "assistant", "Salom!")
    hist.append("cli-7", "user", "CLI dan vazifa")

    def run_now(coro, on_done=None):                           # the turn runs right here, no harness thread
        import asyncio

        try:
            result = asyncio.run(coro)
        except BaseException as e:  # noqa: BLE001
            result = e
        if on_done is not None:
            on_done(result)

    monkeypatch.setattr(bridge, "run_async", run_now)
    win = w.MainWindow(harness, bridge)
    assert {"local-1", BOT_CHAT, "cli-7"} <= set(win.chat_ids())
    win.show_page("chat:" + BOT_CHAT)
    page = win.pages[BOT_CHAT]
    assert page.top.title.full_text() == w.tr("chat.src.bot") and page.banner is not None
    assert [m["text"] for m in page.messages] == ["Botdan salom", "Salom!"]
    sent: list[tuple[str, str]] = []

    class Turns:
        async def message(self, chat, text, **_kw):
            sent.append((chat, text))
            yield {"reply": "Davom etamiz"}

    monkeypatch.setattr(harness, "turns", Turns())
    monkeypatch.setattr(harness.status, "phase", "ready")
    harness.config_store.set(provider="ollama", providerConfigured=True)
    page.input.setPlainText("Davom et")
    page.send()
    _wait(qapp, lambda: not page.busy)
    assert sent == [(BOT_CHAT, "Davom et")]                 # the same conversation, so the agent remembers it
    assert page.messages[-1]["text"] == "Davom etamiz"
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_conversation_going_on_in_the_bot_shows_up(harness, bridge, qapp):
    import os

    from dictator.app.window import MainWindow
    from dictator.contracts import BOT_CHAT

    hist = harness.components["history"]
    hist.append("local-1", "user", "Desktop")
    win = MainWindow(harness, bridge)
    assert BOT_CHAT not in win.chat_ids()
    hist.append(BOT_CHAT, "user", "Telefondan yozdim")          # the bot talks while the window is open
    win._sync_chats()
    assert win.chat_ids()[0] == BOT_CHAT and win.unread.get(BOT_CHAT) is None   # the last message is the user's
    win.show_page("chat:" + BOT_CHAT)
    win.show_page("chat:local-1")
    entry = hist.append(BOT_CHAT, "assistant", "Javob tayyor")
    path = hist.folder / f"{BOT_CHAT}.json"
    os.utime(path, (entry["at"] + 5, entry["at"] + 5))            # a new mtime even on a coarse clock
    win._sync_chats()
    assert win.pages[BOT_CHAT].messages[-1]["text"] == "Javob tayyor"
    assert win.unread.get(BOT_CHAT) == 1
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_idle_tick_leaves_unchanged_rows_and_the_hidden_window_alone(harness, bridge, qapp):
    from dictator.app.window import ROW, MainWindow

    harness.components["history"].append("local-1", "user", "Salom")
    win = MainWindow(harness, bridge)
    win.show()
    qapp.processEvents()
    changed: list[int] = []
    win.nav.model().dataChanged.connect(lambda top, _bottom, _roles=(): changed.append(top.row()))
    win._tick()
    assert changed == []                                       # nothing changed: no row is repainted
    win.unread["local-1"] = 2
    win._tick()
    assert changed                                             # a real change still updates its row
    win.hide()
    win.unread["local-1"] = 3
    changed.clear()
    win._tick()
    assert changed == []                                       # in the tray the tick doesn't touch the rows
    win.show()                                                 # ... and showing the window catches up at once
    qapp.processEvents()
    assert win.nav.item(win.keys.index("chat:local-1")).data(ROW)["badge"] == "3"
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_setup_checks_are_not_restyled_when_nothing_changed(qapp, monkeypatch):
    from dictator.app.settings_page import CheckRow

    row = CheckRow("Model")
    calls: list[str] = []
    monkeypatch.setattr(row, "setStyleSheet", calls.append)
    row.set_done(False)
    row.set_done(False)
    assert len(calls) == 1
    row.set_done(True)
    assert len(calls) == 2 and row.done
    row.deleteLater()


@pytest.mark.parametrize("key", ["ui.bot", "ui.telegram"])
def test_page_polls_only_while_it_shows(harness, bridge, qapp, key):
    from PySide6.QtCore import QTimer

    page = harness.components[key](harness, bridge)
    timers = [t for t in page.findChildren(QTimer) if t.interval() in (1000, 1500)]
    assert timers
    assert not any(t.isActive() for t in timers)               # built but not shown: no polling
    page.show()
    qapp.processEvents()
    assert any(t.isActive() for t in timers)
    page.hide()
    qapp.processEvents()
    assert not any(t.isActive() for t in timers)
    page.deleteLater()
    qapp.processEvents()


MODELS = {"models": [{"id": "gpt-6.2-sol", "name": "GPT-6.2 Sol", "efforts": ["low", "medium", "high"],
                      "default_effort": "medium", "context": 400000},
                     {"id": "gpt-6-luna", "name": "GPT-6 Luna"}], "source": "live", "error": "", "current": ""}
USAGE = {"provider": "chatgpt", "source": "live", "plan": "plus", "account": "me@example.com", "error": "",
         "windows": [{"key": "5h", "label": "", "used_percent": 62.0, "resets_at": 1900000000.0, "window_minutes": 300,
                      "used": None, "limit": None, "unit": ""},
                     {"key": "week", "label": "", "used_percent": 18.0, "resets_at": 1900500000.0,
                      "window_minutes": 10080, "used": None, "limit": None, "unit": ""}],
         "credits": {"has_credits": True, "unlimited": False, "balance": "0"}, "limit_reached": False, "notes": [],
         "fetched_at": 1800000000.0, "extra": {}, "dictator": {"active": True, "requests": 37}}


def test_model_page_lists_models_and_draws_usage(harness, bridge, qapp):
    from dictator.app.model_page import ModelPage, UsageBar

    harness.config_store.set(provider="chatgpt", model="gpt-6-luna")
    page = ModelPage(harness, bridge)
    page._fill_models("chatgpt", MODELS)
    assert [page.model.itemText(i) for i in range(page.model.count())] == ["gpt-6.2-sol", "gpt-6-luna"]
    assert page.model.currentText() == "gpt-6-luna"                       # the configured model stays chosen
    page.model.setEditText("gpt-6.2-sol")
    info = page.model_info.text()
    assert "GPT-6.2 Sol" in info and "low, medium, high" in info and "400K" in info
    page._render_usage("chatgpt", USAGE)
    bars = page.windows.findChildren(UsageBar)
    assert [b.value for b in bars] == [62.0, 18.0]
    text = _texts(page)
    assert "62% " in text and "38% " in text and "Plus" in text and "bugun: 37 " in text and " / " not in text.split("bugun:")[1]
    assert not page.bridge_row.isVisibleTo(page) and not page.tokens.isVisibleTo(page)
    page.deleteLater()
    qapp.processEvents()


def test_model_page_claude_code_option(harness, bridge, qapp):
    from dictator.app.i18n import tr
    from dictator.app.model_page import CLAUDE_CODE, ModelPage

    page = ModelPage(harness, bridge)
    page.provider.setCurrentIndex(page.provider.findData(CLAUDE_CODE))
    assert page.cc_notice.isVisibleTo(page) and page.use_api.isVisibleTo(page)
    assert not page.form.isRowVisible(page.key) and not page.form.isRowVisible(page.base)   # no key, no address
    assert page.save_button.text() == tr("cc.save")
    page._fill_models(CLAUDE_CODE, {"models": [{"id": "default", "name": "Account default", "tag": "alias"},
                                               {"id": "opus", "name": "Opus", "tag": "alias"},
                                               {"id": "claude-opus-5-5", "name": "Claude Opus 5.5"}],
                                    "current": "opus", "source": "builtin", "error": "", "where": "settings"})
    assert page.model.currentText() == "opus"
    page._cc_status = {"installed": True, "version": "2.1.302", "model": "opus"}
    page._render_usage(CLAUDE_CODE, {
        "provider": CLAUDE_CODE, "source": "local", "windows": [], "credits": None, "notes": [], "error": "",
        "plan": "", "account": "", "limit_reached": False, "fetched_at": 1800000000.0,
        "extra": {"bridge": {"connected": False, "other": ""}, "tokens": {"files": 1, "5h": [], "7d": [], "today": [
            {"model": "claude-opus-5-5", "requests": 12, "input": 1200, "output": 34000, "cache_write": 1,
             "cache_read": 2_500_000, "cost": 1.25}]}},
        "dictator": {"active": False, "requests": 0, "limit": 0}})
    assert page.connect_btn.isVisibleTo(page) and not page.disconnect_btn.isVisibleTo(page)
    text = _texts(page)
    assert "2.1.302" in text and "claude-opus-5-5" in text and "34K" in text and "$1.25" in text
    page.model.setEditText("sonnet")
    page.claude_with_api_key()
    assert page.provider.currentData() == "anthropic" and page.model.currentText() == "claude-sonnet-5-5"
    page.deleteLater()
    qapp.processEvents()


def test_model_page_texts_exist_in_every_language():
    from dictator.app.i18n import STRINGS

    keys = [k for k in STRINGS if k.startswith(("usage.", "cc.", "model."))]
    assert len(keys) > 50
    for key in keys:
        assert all(STRINGS[key].get(lang) for lang in ("uz", "en", "ru")), key


def test_model_page_forgets_a_typed_key_when_the_provider_changes(harness, bridge, qapp):
    from dictator.app.model_page import CLAUDE_CODE, ModelPage

    harness.config_store.set(provider="openai", model="gpt-5.5")
    page = ModelPage(harness, bridge)
    page._fill_models("openai", MODELS)
    page.key.setText("sk-typed-for-openai")
    page.provider.setCurrentIndex(page.provider.findData("xai"))
    assert page.key.text() == ""                                          # never sent to xAI's listing
    assert page.model.count() == 0                                        # OpenAI's ids aren't offered for xAI
    page.provider.setCurrentIndex(page.provider.findData(CLAUDE_CODE))
    page.model.setEditText("")
    page.save_claude_code()                                               # list not loaded: nothing is written
    assert harness.config.provider == "openai"
    page.deleteLater()
    qapp.processEvents()


def test_update_button_dialog_and_about_card(harness, bridge, qapp):
    from dictator.app.i18n import tr
    from dictator.app.update_ui import UpdateDialog, outcome_message
    from dictator.app.window import MainWindow
    from dictator.update import Release, Updater

    updater = Updater(harness, current="0.2.0")
    harness.components["updater"] = updater
    win = MainWindow(harness, bridge)
    assert not win.side.update_btn.isVisibleTo(win)
    release = Release("0.3.0", "v0.3.0", "https://github.com/o/r/releases/tag/v0.3.0", "Dictator-Setup-0.3.0.exe",
                      "u", 10, "s", notes="## New\n- model list")
    updater.state.latest = release.to_json()
    win.show_update(updater.status())
    assert win.side.update_btn.isVisibleTo(win) and "0.3.0" in win.side.update_btn.text()
    from dictator.app.update_ui import UpdatesCard

    card = win.findChildren(UpdatesCard)[0]                  # About → Updates
    card.render(updater.status())
    assert "0.3.0" in card.line.text() and not card.install_btn.isHidden()
    updater.state.latest = None
    card.render(updater.status())
    assert tr("update.uptodate") in card.line.text() and card.install_btn.isHidden()
    updater.state.latest = release.to_json()
    dialog = UpdateDialog(win, harness, bridge)
    assert "model list" in dialog.notes.toPlainText()
    assert not dialog.go_btn.isVisibleTo(dialog)            # a dev checkout can't run Setup: link only
    assert tr("update.not_installed") in dialog.state.text()
    dialog.skip()
    assert updater.status()["skipped"]
    win.show_update(updater.status())
    assert not win.side.update_btn.isVisibleTo(win)          # a skipped version stays out of the way
    assert outcome_message({"ok": True, "version": "0.3.0"})[2] is True
    assert outcome_message({"ok": False, "version": "0.3.0", "log": "x.log"})[1].endswith("x.log")
    assert outcome_message(None) is None
    dialog.deleteLater()
    win.hide()
    win.deleteLater()
    qapp.processEvents()


def test_update_texts_exist_in_every_language():
    from dictator.app.i18n import STRINGS

    keys = [k for k in STRINGS if k.startswith("update.")]
    assert len(keys) > 25
    for key in keys:
        assert all(STRINGS[key].get(lang) for lang in ("uz", "en", "ru")), key


def test_monitor_drawer_shows_actual_checks_and_keeps_expansion(harness, bridge, qapp, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from dictator.app import theme
    from dictator.app.monitor_panel import records
    from dictator.app.window import MainWindow

    monkeypatch.setattr(theme, "reduced_motion", lambda: True)
    hub = harness.components["automation"]
    harness.components.pop("telegram_accounts", None)
    harness.set_status("ready")
    harness.turns = object()
    harness.telegram = SimpleNamespace(connected=True, call=AsyncMock(return_value={
        "chat": {"username": "@test_bot"}, "messages": [{"id": 3, "text": "<b>Menu</b>", "buttons": [["Stock"]]}]}))
    watch = hub.automations.watch("@test_bot", title="Stock monitor", report_to="local-1")
    schedule = hub.automations.schedule("Later", "Check again", every_minutes=10, report_to="local-1")
    hub.automations.pause(schedule.id, True)

    async def check():
        hub.automations.tick()
        await hub.automations.wait_idle()

    asyncio.run(check())
    win = MainWindow(harness, bridge)
    win.resize(1220, 720)
    win.show()
    win.show_page("local-1")
    win.chat.monitor_button.click()
    qapp.processEvents()
    panel = win.monitor_panel
    panel.tabs.setCurrentIndex(1)
    card = panel.cards["automation", watch.id]
    assert card.data.preview[3:] == ("<b>Menu</b>", (("Stock",),))
    assert "&lt;b&gt;Menu&lt;/b&gt;" in card.details.text()
    assert panel.cards["automation", schedule.id].data.state == "paused"
    assert panel.x() + panel.width() == win.centralWidget().width()
    card.toggle.click()
    panel.refresh()
    assert not card.toggle.isChecked()
    panel.close_btn.click()
    qapp.processEvents()
    assert not panel.isVisible() and not panel.timer.isActive()
    assert len(records(harness)) == 2 and harness.telegram.call.await_count == 1
    win.hide()
    win.deleteLater()


def test_html_dashboard_reacts_to_agent_edits_and_live_results(harness, bridge, qapp):
    from dictator.app.window import MainWindow

    def until(check):
        end = time.monotonic() + 12
        while time.monotonic() < end:
            qapp.processEvents()
            if check():
                return
            time.sleep(.02)
        pytest.fail("Dashboard did not render the expected data")

    hub = harness.components["automation"]
    job = hub.automations.watch("@sample", title="Demo", report_to="local-1")
    win = MainWindow(harness, bridge)
    win.resize(920, 660)
    win.show()
    win.show_page("local-1")
    source = """<script type="application/dictator-transform">
    function transform(d) { return {rows:d.monitors.map(x=>({label:x.title+' / '+x.runs}))}; }
    </script><template data-each="rows"><template data-if="label"><b data-text="label"></b></template></template>"""
    hub.dashboard.save(0, source)
    win._tick()
    panel = win.monitor_panel
    view = panel.dashboard
    assert view.isVisible() and panel.opened
    until(lambda: view.ready)

    def rendered(text):
        result = []
        view.browser.page().runJavaScript("document.querySelector('b')?.textContent || ''", 1,
                                          lambda *reply: result.append(reply[0]))
        until(lambda: result)
        return result[0] == text

    until(lambda: rendered("Demo / 0"))
    job.runs = 2
    panel.refresh()
    until(lambda: rendered("Demo / 2"))
    full = view
    full.back.click()
    assert not full.isVisible()
    # A sidebar edit opens only the right pane, even on a narrow display.
    sidebar_html = '<template data-each="monitors"><b data-text="runs"></b></template>'
    hub.dashboard.sidebar.save(0, sidebar_html)
    win._tick()
    view = panel.sidebar
    until(lambda: view.ready and rendered("2"))
    until(lambda: win.chat.mapToGlobal(win.chat.rect().topRight()).x() < panel.mapToGlobal(panel.rect().topLeft()).x())
    assert panel.isAncestorOf(view) and not full.isVisible() and win.chat.isVisible()
    job.runs = 3
    panel.refresh()
    until(lambda: rendered("3"))
    panel.tabs.setCurrentIndex(1)
    assert panel.scroll.isVisible() and not view.isVisible()
    panel.tabs.setCurrentIndex(0)
    assert view.isVisible() and not panel.scroll.isVisible()
    panel.view_btn.click()
    assert full.isVisible() and hub.dashboard.get()[1] == source
    panel.close_btn.click()
    until(lambda: win.side.isVisible())
    win.hide()
    win.deleteLater()

def test_chat_and_project_names_survive_reopen_and_folder_removal(harness, bridge, qapp, monkeypatch):
    from dictator.api.history import ChatHistory
    from dictator.app import window as w
    from dictator.core.chat_projects import ChatProjects

    win = w.MainWindow(harness, bridge)
    chat = win.chat.chat
    history = harness.components["history"]
    history.append(chat, "user", "Original request")
    history.append(chat, "assistant", "Preserve this answer.")
    win.projects.add("Drafts")
    win.move_chat(chat, "Drafts")
    monkeypatch.setattr(w, "ask_text", lambda *args, **kwargs: "Release notes")
    win.rename_chat(chat)
    monkeypatch.setattr(w, "ask_text", lambda *args, **kwargs: "Studio")
    win.rename_project("Drafts")
    assert win.chat.top.title.full_text() == "Release notes"
    assert "Studio" in win.chat.top.subtitle.full_text()
    assert ChatProjects(win.projects.path).owner(chat) == "Studio"
    reloaded = ChatHistory(history.folder)
    assert reloaded.project_context((chat,), "local-other")[0]["title"] == "Release notes"
    monkeypatch.setattr(w, "confirm_box", lambda *args, **kwargs: False)
    win.remove_project("Studio")
    assert win.projects.owner(chat) == "Studio"
    monkeypatch.setattr(w, "confirm_box", lambda *args, **kwargs: True)
    win.remove_project("Studio")
    assert ChatProjects(win.projects.path).owner(chat) is None
    assert not win.nav.isRowHidden(win.keys.index("chat:" + chat))
    assert reloaded.messages(chat)[-1]["text"] == "Preserve this answer."
    reloaded.rename(chat, "")
    assert reloaded.title(chat, reloaded.messages(chat)) == "Original request"
    win.hide()
    win.deleteLater()
    qapp.processEvents()

def test_unsent_desktop_draft_restores_caption_and_attachment(tmp_path, harness, bridge, qapp):
    from dictator.api.history import ChatHistory
    from dictator.app import window as w

    win = w.MainWindow(harness, bridge)
    page = win.chat
    cid = page.chat
    source = tmp_path / "catalog.txt"
    source.write_bytes(b"Inventory")
    page.add_files([str(source)])
    source.unlink()
    page.input.setPlainText("Send after review")
    page.flush_draft()

    reopened = w.MainWindow(harness, bridge)
    reopened.open_library_chat(cid)
    assert reopened.chat.input.toPlainText() == "Send after review"
    assert reopened.chat.attachments[0]["data"] == b"Inventory"
    reopened.new_chat()
    assert reopened.chat.chat != cid and not reopened.chat.input.toPlainText()
    reopened.open_library_chat(cid)
    reopened.chat.clear_attachments()
    reopened.chat.input.clear()
    reopened.chat.flush_draft()
    drafts = ChatHistory(harness.components["history"].folder).drafts
    assert drafts.load(cid) == ("", [])
    assert cid not in drafts.chats()
    for window in (win, reopened):
        window.hide()
        window.deleteLater()
    qapp.processEvents()


def test_animated_agent_sticker_survives_reopen(qapp, harness, tmp_path):
    Image = pytest.importorskip("PIL.Image")

    from dictator.app.agent_sticker import install, resource
    from dictator.app.window import Avatar

    path = tmp_path / "wave.gif"
    Image.new("RGB", (24, 24), "red").save(path, save_all=True,
        append_images=[Image.new("RGB", (24, 24), "blue")], duration=200, loop=0)
    install(harness, "agent:7", path)
    avatar = Avatar("blue")
    avatar.set_sticker(resource(harness, "agent:7"))
    assert avatar.movie is not None and avatar.movie.frameCount() == 2
    assert avatar.movie.jumpToFrame(1) and not avatar.movie.currentPixmap().isNull()
    harness.chat_profiles.show_in_account("agent:7", "1", True)
    harness.chat_profiles.forget("agent:7")
    assert not resource(harness, "agent:7") and not harness.chat_profiles.listed("1")
    avatar.set_sticker("")
    avatar.deleteLater()
