"""Fixes from the 0.5.0 review of the desktop app: chats that go on in the bot, long chats, dialogs, approvals."""
from __future__ import annotations

import asyncio
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QWidget  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


def _flush(qapp) -> None:
    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(autouse=True)
def _delete_later(qapp):
    yield
    _flush(qapp)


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


def test_compact_chat_skips_hidden_navigation(harness, bridge, monkeypatch):
    from dictator.app.window import MainWindow

    win = MainWindow(harness, bridge)
    try:
        chat = "local-td-1a"
        win.open_library_chat(chat)
        workspace = win.telegram_workspace
        workspace.chat, workspace.compact = chat, True
        calls = []
        original = win.subtitles

        def record():
            calls.append(True)
            return original()

        monkeypatch.setattr(win, "subtitles", record)
        win.refresh_rows()
        assert not calls
        workspace.compact = False
        win.refresh_rows()
        assert calls
    finally:
        win.deleteLater()


def test_appended_finds_only_what_the_saved_history_added():
    from dictator.app.window import appended

    shown = [{"role": "user", "text": "a", "at": 1.0}, {"role": "assistant", "text": "b", "at": 2.0}]
    saved = [{"role": "user", "text": "older", "at": 0.5}, *[dict(m) for m in shown],
             {"role": "user", "text": "c", "at": 3.0}]
    assert appended(shown, saved) == [saved[-1]]
    assert appended(shown, saved[:-1]) == []
    assert appended(shown, [{"role": "user", "text": "x", "at": 9.0}] * 3) is None        # cleared and rewritten
    assert appended([], saved) is None


def test_bot_chat_going_on_adds_the_new_bubble_and_keeps_the_old_ones(harness, bridge, qapp):
    from dictator.app.window import MainWindow
    from dictator.contracts import BOT_CHAT

    hist = harness.components["history"]
    hist.append("local-1", "user", "Desktop")
    for i in range(6):
        hist.append(BOT_CHAT, "user" if i % 2 == 0 else "assistant", f"xabar {i}")
    win = MainWindow(harness, bridge)
    win.show_page("chat:" + BOT_CHAT)
    page = win.pages[BOT_CHAT]
    before = [b for _r, _w, b in page.view.rows if b is not None]
    entry = hist.append(BOT_CHAT, "assistant", "Yangi javob")
    path = hist.folder / f"{BOT_CHAT}.json"
    os.utime(path, (entry["at"] + 5, entry["at"] + 5))
    win._sync_chats()
    after = [b for _r, _w, b in page.view.rows if b is not None]
    assert after[:len(before)] == before                 # the same widgets: nothing was rebuilt
    assert len(after) == len(before) + 1 and after[-1].raw == "Yangi javob"
    assert page.messages[-1]["text"] == "Yangi javob"
    hist.clear(BOT_CHAT)                                 # a rewritten history is shown again from scratch
    hist.append(BOT_CHAT, "user", "Boshqatdan")
    os.utime(path, (entry["at"] + 9, entry["at"] + 9))
    win._sync_chats()
    assert [b.raw for _r, _w, b in page.view.rows if b is not None] == ["Boshqatdan"]
    win.hide()
    win.deleteLater()


def test_a_long_chat_keeps_a_bounded_number_of_bubbles(qapp, monkeypatch):
    from dictator.app import chatview

    monkeypatch.setattr(chatview, "MAX_BUBBLES", 5)
    view = chatview.MessageView()
    view.resize(600, 400)
    start = time.time() - 4 * 86400
    for i in range(12):                                  # spread over several days, so day chips come and go
        view.add({"role": "user" if i % 2 else "assistant", "text": f"m{i}", "at": start + i * 30000})
    bubbles = [b for _r, _w, b in view.rows if b is not None]
    assert [b.raw for b in bubbles] == [f"m{i}" for i in range(7, 12)]
    assert view.rows[0][0] == "chip"                     # the oldest day left still says which day it is
    in_layout = [view.lay.itemAt(i).widget() for i in range(view.lay.count())]
    assert [w for w in in_layout if w is not None] == [w for _r, w, _b in view.rows]
    view._stick = False                                  # reading older messages: nothing moves under the reader
    view.add({"role": "assistant", "text": "m12", "at": start + 12 * 30000}, scroll=False)
    assert len([b for _r, _w, b in view.rows if b is not None]) == 6
    view.deleteLater()


def test_a_deleted_chat_page_lets_go_of_the_bridge(harness, bridge, qapp):
    from dictator.app.window import ChatPage

    before = bridge.receivers("2status_changed(PyObject)")
    page = ChatPage(harness, bridge, "local-7")
    assert bridge.receivers("2status_changed(PyObject)") == before + 1
    page.deleteLater()
    _flush(qapp)
    assert bridge.receivers("2status_changed(PyObject)") == before
    bridge.status_changed.emit(harness.status)           # used to raise "already deleted" from the lambda


def test_text_and_question_dialogs_are_freed(qapp, monkeypatch):
    from dictator.app import window as w

    parent = QWidget()
    monkeypatch.setattr(QInputDialog, "exec", lambda self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(w.QMessageBox, "exec", lambda self: 0)
    for _ in range(3):
        assert w.ask_text(parent, "Secret", "Value", text="s3cr3t-value", password=True) == "s3cr3t-value"
        w.confirm_box(parent, "Sure?", "Remove", danger=True)
    _flush(qapp)
    assert not parent.findChildren(QInputDialog) and not parent.findChildren(w.QMessageBox)
    parent.deleteLater()


def test_a_cancelled_approval_closes_its_dialog(qapp):
    from dictator.app.approvals import UiDesk
    from dictator.contracts import ConfirmRequest

    class Bridge:
        def ui(self, fn):
            fn()

        async def ask_ui(self, fn):
            fut = asyncio.get_running_loop().create_future()
            fn(lambda value: fut.done() or fut.set_result(value))
            return await fut

    from PySide6.QtWidgets import QMainWindow

    window = QMainWindow()
    window.setCentralWidget(QWidget())
    desk = UiDesk(Bridge(), window)
    req = ConfirmRequest(kind="script", title="Run a script", text="echo hi", id="req-1")

    async def main() -> None:
        task = asyncio.create_task(desk.ask(req))
        await asyncio.sleep(0)
        dlg = desk._open["req-1"]
        assert dlg.isVisible()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert "req-1" not in desk._open and not dlg.isVisible()

    asyncio.run(main())
    window.deleteLater()


def test_approval_cards_wait_their_turn_and_escape_declines_once(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMainWindow

    from dictator.app.approvals import ApprovalSheet
    from dictator.contracts import ConfirmRequest

    win = QMainWindow()
    host = QWidget()
    win.setCentralWidget(host)
    win.resize(820, 520)
    win.show()
    def card(title):
        item = ApprovalSheet(host, ConfirmRequest(kind="demo", title=title, text="Text " * 600))
        item.present()
        return item
    first, second, last = [card(title) for title in ("First", "Second", "Third")]
    qapp.processEvents()
    assert first.isVisible() and second.isHidden() and last.isHidden()
    assert host.rect().contains(first.card.geometry())
    assert first.scroll.verticalScrollBar().maximum() > 0
    second.reject()  # the paired desk answered while this one waited
    first.always.setChecked(True)
    QTest.keyClick(first.deny, Qt.Key.Key_Escape)
    assert first.result_code == 0 and not first.remember and last.isVisible()
    last.always.setChecked(True)
    last.allow.click()
    assert last.result_code == 1 and last.remember and not host._sheet_queue
    win.deleteLater()


async def test_setup_doctor_sees_a_paired_bot(tmp_path, monkeypatch):
    from dictator.app import setup
    from dictator.core.harness import Harness
    from dictator.core.paths import Paths

    monkeypatch.setenv("DICTATOR_INSECURE_SECRETS", "1")
    h = Harness(Paths(tmp_path))
    setup.install(h)

    class Bot:
        def identity(self):
            return {"username": "example_bot", "paired": True}

    h.components["bot"] = Bot()
    steps = {s["id"]: s for s in await h.components["doctor"]()}
    assert steps["bot"]["done"] is True


def test_model_page_claude_code_status_arrives(harness, bridge, qapp):
    from dictator.app.model_page import ModelPage

    page = ModelPage(harness, bridge)
    page._cc_status_loaded({"installed": True, "version": "9.9.9"})   # was hidden by a bool of the same name
    assert page._cc_status == {"installed": True, "version": "9.9.9"}
    page.deleteLater()
