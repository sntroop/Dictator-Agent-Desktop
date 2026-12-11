"""Memory page: what Dictator remembers about the user, as linked notes (Obsidian style).

Three tabs:
- Notes: every memory and every [[page]] in one list; the reader shows a note with its links clickable, or a page
  with its backlinks, its unlinked mentions (one click turns a mention into a link), what comes up with it and what
  deep memory learned about it. Back / forward like a browser. Add, edit (typing [[ offers the pages), forget, clear.
- Graph: the same notes and pages as a force-directed graph (app.graph_view), filtered by tags / related notes /
  deep memory / lone notes, searchable, and openable in its own window.
- How it works: the memory pipeline with live numbers (conversations -> notes -> meaning index -> deep memory ->
  recall into chats), a live feed of what memory just recalled, saved, synced and learned, and its settings.

Uses harness.components["memory"] (MemoryManager): list, remember, update, forget, clear, settings, set_settings,
deep_status, review, graph, graph_local, link_mention, activity, recalls, on_activity. Writes run on the harness loop.
Nothing polls while the page is hidden: the graph and the feed refresh when the page is shown or memory changes.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from html import escape
from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainter, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ...core.harness import Harness
from .. import icons, theme
from ..bridge import Bridge
from ..graph_view import GraphView, node_color
from ..i18n import tr
from ..motion import SlidingTabs, Switch
from ..window import page_title
from .common import (
    FlowLayout,
    alive,
    confirm,
    error_text,
    hint,
    local_time,
    note_label,
    on_loop,
    run,
    show_note,
    unavailable,
    wrapping_check,
)

KINDS = ("profile", "preference", "person", "project", "routine", "fact")
ID_ROLE = Qt.ItemDataRole.UserRole
# the same syntax as dictator.memory.graph (kept here so the UI doesn't reach into the memory area)
LINK = re.compile(r"\[\[([^\[\]|\n]{1,80}?)(?:\|([^\[\]\n]{1,80}?))?\]\]")
TAG = re.compile(r"(?<![\w&/#])#([^\W\d_][\w'/-]{0,39})")
OPEN_LINK = re.compile(r"\[\[([^\[\]|\n]*)$")
REFRESH_DEBOUNCE_MS = 400


def page_key(name: str) -> str:
    return " ".join("".join(ch if ch.isalnum() else " " for ch in name.lower()).split())


def _dot(color: QColor, size: int = 12) -> QPixmap:
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawEllipse(2, 2, size - 4, size - 4)
    p.end()
    return pm


class GraphData:
    """The graph JSON from MemoryManager.graph(), indexed for the reader and the list."""

    def __init__(self, raw: dict[str, Any] | None = None):
        raw = raw or {}
        self.nodes: dict[str, dict[str, Any]] = {n["id"]: n for n in raw.get("nodes") or []}
        self.edges: list[dict[str, Any]] = list(raw.get("edges") or [])
        self.stats: dict[str, Any] = dict(raw.get("stats") or {})
        self.deep_included = bool(raw.get("deep_included"))
        self.adj: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        for e in self.edges:
            self.adj[e["source"]].append((e["target"], e))
            self.adj[e["target"]].append((e["source"], e))
        self.by_ref = {n["ref"]: n for n in self.nodes.values() if n.get("type") == "note"}

    def neighbours(self, node_id: str, *types: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        out = []
        for other, e in self.adj.get(node_id, ()):
            if (not types or e["type"] in types) and other in self.nodes:
                out.append((self.nodes[other], e))
        return out

    def page_names(self) -> list[str]:
        return sorted((n["label"] for n in self.nodes.values() if n.get("type") == "page" and n.get("kind") == "page"),
                      key=str.lower)

    @property
    def link_count(self) -> int:
        return sum(1 for e in self.edges if e["type"] in ("link", "mention"))


# --- editing ----------------------------------------------------------------------------------------------------
class LinkEdit(QPlainTextEdit):
    """A memory's text; typing [[ offers the existing pages and closes the link."""

    def __init__(self, text: str, pages: list[str]):
        super().__init__(text)
        self.completer = QCompleter(pages, self)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.completer.setWidget(self)
        self.completer.activated.connect(self._insert)
        self.textChanged.connect(self._maybe_complete)

    def _open_link(self) -> str | None:
        cursor = self.textCursor()
        before = self.toPlainText()[:cursor.position()]
        m = OPEN_LINK.search(before[-90:])
        return m.group(1) if m else None

    def _maybe_complete(self) -> None:
        prefix = self._open_link()
        popup = self.completer.popup()
        if prefix is None or self.completer.model().rowCount() == 0:
            popup.hide()
            return
        self.completer.setCompletionPrefix(prefix)
        if self.completer.completionCount() == 0:
            popup.hide()
            return
        rect = self.cursorRect()
        rect.setWidth(max(220, popup.sizeHintForColumn(0) + 24))
        self.completer.complete(rect)

    def _insert(self, name: str) -> None:
        prefix = self._open_link() or ""
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.Left, QTextCursor.MoveMode.KeepAnchor, len(prefix))
        after = self.toPlainText()[cursor.selectionEnd():cursor.selectionEnd() + 2]
        cursor.insertText(name + ("" if after == "]]" else "]]"))
        self.setTextCursor(cursor)
        self.completer.popup().hide()

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802 - keys for the open list go to the list
        if self.completer.popup().isVisible() and e.key() in (
                Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape, Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            e.ignore()
            return
        super().keyPressEvent(e)


class ItemDialog(QDialog):
    def __init__(self, parent: QWidget, title: str, text: str = "", kind: str = "fact", pages: list[str] = ()):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(520, 260)
        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.text = LinkEdit(text, list(pages))
        self.kind = QComboBox()
        for k in KINDS:
            self.kind.addItem(tr("mem.kind." + k), k)
        self.kind.setCurrentIndex(max(0, self.kind.findData(kind)))
        form.addRow(tr("mem.text"), self.text)
        form.addRow(tr("mem.kind"), self.kind)
        lay.addLayout(form)
        lay.addWidget(hint(tr("mem.edit.link_hint")))
        buttons = QDialogButtonBox()
        save = buttons.addButton(tr("btn.save"), QDialogButtonBox.ButtonRole.AcceptRole)
        theme.mark(save, primary=True)
        buttons.addButton(tr("btn.cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.text.setFocus()


# --- notes ------------------------------------------------------------------------------------------------------
def _dialog_values(dlg: ItemDialog) -> tuple[str, Any]:
    """(text, kind) when the note dialog was saved with some text, else ("", None); the dialog is freed after."""
    saved = dlg.exec() == QDialog.DialogCode.Accepted
    text = dlg.text.toPlainText().strip() if saved else ""
    kind = dlg.kind.currentData() if saved else None
    dlg.deleteLater()
    return text, kind


def _linked_html(text: str, data: GraphData) -> str:
    """A note's text with [[links]] and #tags as anchors."""
    out, last = [], 0
    spans = [(m.start(), m.end(), "link", m) for m in LINK.finditer(text)]
    spans += [(m.start(), m.end(), "tag", m) for m in TAG.finditer(text)
              if not any(a <= m.start() < b for a, b, _k, _m in spans)]
    for start, end, kind, m in sorted(spans, key=lambda s: s[0]):
        out.append(escape(text[last:start]))
        if kind == "link":
            shown = (m.group(2) or m.group(1)).strip()
            out.append(f"<a href='node:p:{escape(page_key(m.group(1)))}'>{escape(shown)}</a>")
        else:
            tag = m.group(1).rstrip("'/-").lower()
            out.append(f"<a href='node:t:{escape(tag)}'>#{escape(m.group(1))}</a>")
        last = end
    out.append(escape(text[last:]))
    return "".join(out)


class NotesTab(QWidget):
    changed = Signal()                 # something was written: reload the graph

    def __init__(self, page: MemoryPage):
        super().__init__()
        self.page = page
        self.data = GraphData()
        self.history: list[str] = []
        self.at = -1
        self._dots: dict[str, QPixmap] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        top = QHBoxLayout()
        self.filter = QComboBox()
        self.filter.addItem(tr("mem.kind.all"), None)
        self.filter.addItem(tr("mem.filter.pages"), "page")
        for k in KINDS:
            self.filter.addItem(tr("mem.kind." + k), k)
        self.filter.addItem(tr("mem.filter.tags"), "tag")
        self.filter.addItem(tr("mem.filter.deep"), "deep")
        self.filter.currentIndexChanged.connect(self.fill)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("mem.search"))
        self.search.setClearButtonEnabled(True)
        self._search_timer = QTimer(self, interval=150, singleShot=True)
        self._search_timer.timeout.connect(self.fill)
        self.search.textChanged.connect(lambda _t: self._search_timer.start())
        top.addWidget(self.filter)
        top.addWidget(self.search, 1)
        lay.addLayout(top)
        split = QSplitter()
        split.setChildrenCollapsible(False)
        self.list = QListWidget()
        self.list.setIconSize(QSize(12, 12))
        self.list.setUniformItemSizes(True)
        self.list.setMinimumWidth(220)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self._picked)
        split.addWidget(self.list)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(8, 0, 0, 0)
        nav = QHBoxLayout()
        self.back = self._nav_button("back", tr("mem.back"), -1)
        self.forward = self._nav_button("forward", tr("mem.forward"), 1)
        self.crumb = QLabel()
        self.crumb.setObjectName("Muted")
        nav.addWidget(self.back)
        nav.addWidget(self.forward)
        nav.addWidget(self.crumb, 1)
        rl.addLayout(nav)
        self.reader = QTextBrowser()
        self.reader.setOpenLinks(False)
        self.reader.anchorClicked.connect(lambda url: self.follow(url.toString()))
        rl.addWidget(self.reader, 1)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        split.setSizes([300, 520])
        lay.addWidget(split, 1)
        self.empty = QLabel()
        self.empty.setObjectName("Muted")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(120)
        self.empty.hide()
        lay.addWidget(self.empty)
        row = FlowLayout()
        for text, fn in ((tr("btn.add"), self.add), (tr("mem.edit"), self.edit), (tr("mem.forget"), self.forget)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.add_stretch()
        self.count = QLabel()
        self.count.setObjectName("Muted")
        row.addWidget(self.count)
        clear = QPushButton(tr("mem.clear"))
        clear.clicked.connect(self.clear)
        row.addWidget(clear)
        lay.addLayout(row)
        self.note = note_label()
        lay.addWidget(self.note)
        self._update_nav()
        theme.signals.changed.connect(self._themed)

    def _nav_button(self, glyph: str, tip: str, step: int) -> QToolButton:
        b = QToolButton()
        b.setProperty("glyph", glyph)
        b.setIcon(icons.icon(glyph, theme.current().muted, 18))
        b.setIconSize(QSize(18, 18))
        b.setFixedSize(30, 30)
        b.setToolTip(tip)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda: self.go(step))
        return b

    def _themed(self, _c=None) -> None:
        self._dots.clear()
        for b in (self.back, self.forward):
            b.setIcon(icons.icon(b.property("glyph"), theme.current().muted, 18))
        self.fill()
        current = self.history[self.at] if 0 <= self.at < len(self.history) else ""
        if current in self.data.nodes:
            self.show_node(current, remember=False)

    def _dot(self, node: dict[str, Any]) -> QPixmap:
        color = node_color(node)
        key = color.name()
        if key not in self._dots:
            self._dots[key] = _dot(color)
        return self._dots[key]

    # list
    def set_data(self, data: GraphData) -> None:
        self.data = data
        self.fill()
        current = self.history[self.at] if 0 <= self.at < len(self.history) else ""
        if current and current in data.nodes:
            self.show_node(current, remember=False)
        elif current:
            self.reader.setHtml(self._pick_text())

    def _visible(self) -> list[dict[str, Any]]:
        want = self.filter.currentData()
        needle = self.search.text().strip().lower()
        nodes = []
        for n in self.data.nodes.values():
            kind_type, kind = n.get("type"), n.get("kind")
            if want == "page" and kind_type != "page":
                continue
            if want == "tag" and kind_type != "tag":
                continue
            if want == "deep" and not (kind_type == "deep" or kind == "deep"):
                continue
            if want in KINDS and (kind_type != "note" or kind != want):
                continue
            if want is None and kind_type == "deep":
                continue              # deep memory's own observations have their filter; pages stay
            if needle and needle not in f"{n.get('label', '')} {n.get('text', '')}".lower():
                continue
            nodes.append(n)

        def order(n: dict[str, Any]) -> tuple:
            rank = {"page": 0, "tag": 1, "note": 2, "deep": 3}.get(n.get("type"), 4)
            degree = n.get("meta", {}).get("degree", 0)
            updated = n.get("meta", {}).get("updated", "")
            return (rank, -degree if rank < 2 else 0, "" if rank < 2 else _desc(updated), n.get("label", "").lower())
        return sorted(nodes, key=order)

    def fill(self) -> None:
        nodes = self._visible()
        current = self.list.currentItem().data(ID_ROLE) if self.list.currentItem() else None
        self.list.blockSignals(True)
        self.list.clear()
        for n in nodes:
            label = n.get("label", "")
            if n.get("type") == "page":
                meta = n.get("meta", {})
                label = f"{label}   ·  {meta.get('links', 0) + meta.get('mentions', 0)}"
            item = QListWidgetItem(self._dot(n), label)
            item.setData(ID_ROLE, n["id"])
            item.setToolTip(n.get("text") or n.get("label", ""))
            if n.get("type") == "page":
                f = item.font()
                f.setBold(True)
                item.setFont(f)
            self.list.addItem(item)
            if n["id"] == current:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        notes = self.data.stats.get("notes", 0)
        self.count.setText(tr("mem.count", n=notes))
        has_any = bool(self.data.nodes)
        filtered = bool(self.search.text().strip()) or self.filter.currentData() is not None
        self.empty.setText(tr("mem.empty_filtered") if (filtered and has_any) else tr("mem.empty"))
        self.empty.setVisible(not nodes)
        if not self.history or self.at < 0:
            self.reader.setHtml(self._pick_text())

    def _picked(self, item: QListWidgetItem | None, _old=None) -> None:
        if item is not None:
            self.show_node(item.data(ID_ROLE))

    def selected_note(self) -> dict[str, Any] | None:
        current = self.history[self.at] if 0 <= self.at < len(self.history) else ""
        node = self.data.nodes.get(current)
        return node if node and node.get("type") == "note" else None

    # reader
    def _pick_text(self) -> str:
        return f"<p style='color:{theme.current().muted}'>{escape(tr('mem.note.pick'))}</p>"

    def follow(self, href: str) -> None:
        if href.startswith("node:"):
            node_id = href[5:]
            if node_id in self.data.nodes:
                self.show_node(node_id)
        elif href.startswith("link:"):
            _, note_id, key = href.split(":", 2)
            page = self.data.nodes.get("p:" + key)
            if page is not None:
                self.page.write(self.page.memory.link_mention, int(note_id), page["label"], ok=tr("mem.link.done"))

    def go(self, step: int) -> None:
        target = self.at + step
        if 0 <= target < len(self.history) and self.history[target] in self.data.nodes:
            self.at = target
            self.show_node(self.history[target], remember=False)

    def _update_nav(self) -> None:
        self.back.setEnabled(self.at > 0)
        self.forward.setEnabled(0 <= self.at < len(self.history) - 1)

    def show_node(self, node_id: str, remember: bool = True) -> None:
        node = self.data.nodes.get(node_id)
        if node is None:
            return
        if remember and not (0 <= self.at < len(self.history) and self.history[self.at] == node_id):
            del self.history[self.at + 1:]
            self.history.append(node_id)
            self.history = self.history[-60:]
            self.at = len(self.history) - 1
        self._update_nav()
        self.crumb.setText(escape(node.get("label", ""))[:80])
        self.reader.setHtml(self.render(node))
        for i in range(self.list.count()):
            if self.list.item(i).data(ID_ROLE) == node_id:
                self.list.blockSignals(True)
                self.list.setCurrentRow(i)
                self.list.blockSignals(False)
                break

    def render(self, node: dict[str, Any]) -> str:
        c = theme.current()
        kind_type = node.get("type")
        meta = node.get("meta", {})
        css = (f"<style>a {{ color: {c.accent}; text-decoration: none; }} h2 {{ margin: 0 0 4px 0; }} "
               f"h4 {{ color: {c.accent}; margin: 16px 0 4px 0; }} .m {{ color: {c.muted}; }} "
               f"p {{ margin: 3px 0; }}</style>")
        parts = [css]
        if kind_type == "note":
            kind = node.get("kind", "fact")
            parts.append(f"<p class='m'>{escape(tr('mem.kind.' + kind) if kind in KINDS else kind)} · "
                         f"{escape(str(meta.get('source', '')))} · {escape(local_time(meta.get('updated')))} · "
                         f"{escape(tr('mem.note.uses', n=meta.get('uses', 0)))}</p>")
            parts.append(f"<p style='font-size:12pt; margin-top:8px'>{_linked_html(node.get('text', ''), self.data)}"
                         "</p>")
            pages = self.data.neighbours(node["id"], "link", "mention")
            if pages:
                parts.append(f"<h4>{escape(tr('mem.note.pages'))}</h4><p>" + " · ".join(
                    f"<a href='node:{escape(p['id'])}'>{escape(p['label'])}</a>"
                    + ("" if e["type"] == "link" else f" <span class='m'>({escape(tr('mem.note.mentioned'))})</span>")
                    for p, e in pages) + "</p>")
            tags = self.data.neighbours(node["id"], "tag")
            if tags:
                parts.append("<p>" + " ".join(f"<a href='node:{escape(t['id'])}'>{escape(t['label'])}</a>"
                                              for t, _e in tags) + "</p>")
            related = sorted(self.data.neighbours(node["id"], "related"), key=lambda pe: -pe[1].get("weight", 0))
            if related:
                parts.append(f"<h4>{escape(tr('mem.note.related'))}</h4>")
                parts += [self._note_line(r) for r, _e in related[:8]]
        elif kind_type == "page":
            links = [n for n, e in self.data.neighbours(node["id"], "link") if n.get("type") == "note"]
            mentions = [n for n, e in self.data.neighbours(node["id"], "mention") if n.get("type") == "note"]
            parts.append(f"<h2>{escape(node.get('label', ''))}</h2>")
            facts = [tr("mem.page.counts", links=len(links), mentions=len(mentions))]
            if meta.get("deep_mentions"):
                facts.append(tr("mem.page.deep_mentions", n=meta["deep_mentions"]))
            parts.append(f"<p class='m'>{escape(' · '.join(facts))}</p>")
            parts.append(f"<h4>{escape(tr('mem.page.links', n=len(links)))}</h4>")
            parts += [self._note_line(n) for n in links] or [f"<p class='m'>{escape(tr('mem.page.none'))}</p>"]
            if mentions:
                key = node["id"][2:]
                parts.append(f"<h4>{escape(tr('mem.page.mentions', n=len(mentions)))}</h4>")
                for n in mentions:
                    parts.append(self._note_line(n, f" &nbsp;<a href='link:{n['ref']}:{escape(key)}'>"
                                                    f"[{escape(tr('mem.page.link_it'))}]</a>"))
            together = [n for n, _e in self.data.neighbours(node["id"], "cooccur")]
            shared = defaultdict(int)
            for n in links + mentions:
                for p, _e in self.data.neighbours(n["id"], "link", "mention"):
                    if p["id"] != node["id"]:
                        shared[p["id"]] += 1
            near = list(dict.fromkeys([p["id"] for p in together] + sorted(shared, key=lambda k: -shared[k])))
            if near:
                parts.append(f"<h4>{escape(tr('mem.page.with'))}</h4><p>" + " · ".join(
                    f"<a href='node:{escape(k)}'>{escape(self.data.nodes[k]['label'])}</a>"
                    for k in near[:16] if k in self.data.nodes) + "</p>")
            learned = [n for n, _e in self.data.neighbours(node["id"], "deep")]
            if learned:
                parts.append(f"<h4>{escape(tr('mem.page.learned'))}</h4>")
                parts += [self._note_line(n) for n in learned[:12]]
        elif kind_type == "tag":
            notes = [n for n, _e in self.data.neighbours(node["id"], "tag")]
            parts.append(f"<h2>{escape(node.get('label', ''))}</h2>")
            parts.append(f"<p class='m'>{escape(tr('mem.count', n=len(notes)))}</p>")
            parts += [self._note_line(n) for n in notes]
        else:                                         # deep memory's own observation
            parts.append(f"<p class='m'>{escape(tr('mem.filter.deep'))}"
                         + (f" · {escape(meta['date'])}" if meta.get("date") else "") + "</p>")
            parts.append(f"<p style='font-size:12pt; margin-top:8px'>{escape(node.get('text', ''))}</p>")
            pages = self.data.neighbours(node["id"], "deep")
            if pages:
                parts.append(f"<h4>{escape(tr('mem.note.pages'))}</h4><p>" + " · ".join(
                    f"<a href='node:{escape(p['id'])}'>{escape(p['label'])}</a>" for p, _e in pages) + "</p>")
        return "".join(parts)

    def _note_line(self, n: dict[str, Any], extra: str = "") -> str:
        color = node_color(n).name()
        text = _linked_html(n.get("text") or n.get("label", ""), self.data)
        return (f"<p><span style='color:{color}'>●</span> <a href='node:{escape(n['id'])}' "
                f"style='color:{theme.current().text}'>↗</a> {text}{extra}</p>")

    # writing
    def add(self) -> None:
        dlg = ItemDialog(self, tr("mem.add"), pages=self.data.page_names())
        text, kind = _dialog_values(dlg)
        if text:
            self.page.write(self.page.memory.remember, text, kind, "Dictator", ok=tr("ui.saved"))

    def edit(self) -> None:
        node = self.selected_note()
        if node is None:
            show_note(self.note, tr("mem.select_first"), False)
            return
        dlg = ItemDialog(self, tr("mem.edit"), node.get("text", ""), node.get("kind", "fact"),
                         pages=self.data.page_names())
        text, kind = _dialog_values(dlg)
        if text:
            self.page.write(self.page.memory.update, node["ref"], text, kind, ok=tr("ui.saved"))

    def forget(self) -> None:
        node = self.selected_note()
        if node is None:
            show_note(self.note, tr("mem.select_first"), False)
            return
        if confirm(self, tr("mem.forget_confirm", text=node.get("label", "")[:120]), tr("mem.forget"), danger=True):
            self.page.write(self.page.memory.forget, node["ref"], ok=tr("mem.forgotten"))

    def clear(self) -> None:
        if not confirm(self, tr("mem.clear_confirm"), tr("mem.clear"), danger=True):
            return

        def done(result: Any) -> None:
            show_note(self.note, error_text(result) if isinstance(result, BaseException) else tr("mem.cleared"),
                      not isinstance(result, BaseException))
            self.history, self.at = [], -1
            self.page.reload()

        self.page.h.log("settings", "memory cleared by the user")
        run(self.page.bridge, self, self.page.memory.clear(), done)


def _desc(stamp: str) -> str:
    """Sort key that puts newer ISO stamps first."""
    return "".join(chr(0x10FFFF - ord(ch)) for ch in stamp)


# --- graph ------------------------------------------------------------------------------------------------------
class GraphPane(QWidget):
    """The graph with its filters; used in the tab and in the separate window."""

    opened = Signal(str)               # a node to show in the Notes tab

    def __init__(self, page: MemoryPage, window: bool = False):
        super().__init__()
        self.page = page
        self.data = GraphData()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        bar = FlowLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("mem.graph.search"))
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(200)
        bar.addWidget(self.search)
        self.checks: dict[str, QCheckBox] = {}
        for key, on in (("tags", True), ("related", True), ("deep", True), ("orphans", True)):
            box = Switch(tr("mem.graph." + key))
            box.setChecked(on)
            box.toggled.connect(self.apply)
            self.checks[key] = box
            bar.addWidget(box)
        bar.add_stretch()
        fit = QPushButton(tr("mem.graph.fit"))
        bar.addWidget(fit)
        if not window:
            self.window_btn = QPushButton(tr("mem.graph.window"))
            self.window_btn.clicked.connect(page.open_graph_window)
            bar.addWidget(self.window_btn)
        lay.addLayout(bar)
        self.view = GraphView()
        self.view.empty_text = tr("mem.graph.empty")
        self.view.setMinimumHeight(420)
        lay.addWidget(self.view, 1)
        fit.clicked.connect(lambda: (setattr(self.view, "_auto_fit", True), self.view.fit()))
        self._search_timer = QTimer(self, interval=150, singleShot=True)
        self._search_timer.timeout.connect(lambda: self.view.set_query(self.search.text()))
        self.search.textChanged.connect(lambda _t: self._search_timer.start())
        foot = QHBoxLayout()
        self.legend = QLabel()
        self.legend.setTextFormat(Qt.TextFormat.RichText)
        self.legend.setObjectName("Muted")
        self.legend.setWordWrap(True)
        self.stats = QLabel()
        self.stats.setObjectName("Muted")
        foot.addWidget(self.legend, 1)
        foot.addWidget(self.stats)
        lay.addLayout(foot)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.TextFormat.RichText)
        self.info.setOpenExternalLinks(False)
        self.info.linkActivated.connect(lambda href: self.opened.emit(href[5:]) if href.startswith("node:") else None)
        self.info.hide()
        lay.addWidget(self.info)
        self.view.selected.connect(self._selected)
        self.view.activated.connect(self.opened.emit)
        theme.on_change(self, lambda _c: self._legend())
        self._legend()

    def _legend(self) -> None:
        def dot(node: dict[str, str], text: str) -> str:
            return f"<span style='color:{node_color(node).name()}'>●</span> {escape(text)}"
        self.legend.setText(" &nbsp; ".join((
            dot({"type": "page", "kind": "page"}, tr("mem.legend.page")),
            dot({"type": "note", "kind": "person"}, tr("mem.kind.person")),
            dot({"type": "note", "kind": "project"}, tr("mem.kind.project")),
            dot({"type": "note", "kind": "fact"}, tr("mem.legend.note")),
            dot({"type": "tag"}, tr("mem.legend.tag")),
            dot({"type": "deep"}, tr("mem.filter.deep")))) + f" &nbsp; <span>{escape(tr('mem.graph.hint'))}</span>")

    def set_data(self, data: GraphData) -> None:
        self.data = data
        self.apply()

    def apply(self) -> None:
        show = {k: box.isChecked() for k, box in self.checks.items()}
        nodes = []
        for n in self.data.nodes.values():
            if n.get("type") == "tag" and not show["tags"]:
                continue
            if (n.get("type") == "deep" or n.get("kind") == "deep") and not show["deep"]:
                continue
            nodes.append(n)
        ids = {n["id"] for n in nodes}
        edges = [e for e in self.data.edges if e["source"] in ids and e["target"] in ids
                 and (show["related"] or e["type"] != "related")]
        if not show["orphans"]:
            linked = {e["source"] for e in edges} | {e["target"] for e in edges}
            nodes = [n for n in nodes if n["id"] in linked]
        self.view.set_data(nodes, edges)
        s = self.data.stats
        self.stats.setText(tr("mem.graph.stats", notes=s.get("notes", 0), pages=s.get("pages", 0),
                              links=self.data.link_count))

    def _selected(self, node_id: str) -> None:
        node = self.data.nodes.get(node_id)
        if node is None:
            self.info.hide()
            return
        text = node.get("text") or node.get("label", "")
        degree = node.get("meta", {}).get("degree", 0)
        self.info.setText(f"<span style='color:{node_color(node).name()}'>●</span> {escape(text[:300])} "
                          f"<span style='color:{theme.current().muted}'>· {escape(tr('mem.graph.degree', n=degree))}"
                          f"</span> &nbsp; <a href='node:{escape(node_id)}' style='color:{theme.current().accent}'>"
                          f"{escape(tr('mem.graph.open'))}</a>")
        self.info.show()


class GraphWindow(QDialog):
    def __init__(self, page: MemoryPage):
        super().__init__(page.window())
        self.setWindowTitle(f"{tr('page.memory')} — {tr('mem.tab.graph')}")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1100, 760)
        lay = QVBoxLayout(self)
        self.pane = GraphPane(page, window=True)
        lay.addWidget(self.pane)
        self.pane.opened.connect(page.open_node)

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        theme.dark_title_bar(self, theme.current().night)


# --- how it works -------------------------------------------------------------------------------------------------
class FlowCard(QFrame):
    """One stage of the memory pipeline: title, a big number, a line of detail and a status dot."""

    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("FlowCard")
        self.setMinimumWidth(170)
        self.setMaximumWidth(260)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(2)
        head = QHBoxLayout()
        self.dot = QLabel("●")
        self.title = QLabel(title)
        self.title.setStyleSheet("font-weight: 600;")
        head.addWidget(self.dot)
        head.addWidget(self.title, 1)
        lay.addLayout(head)
        self.value = QLabel("—")
        self.value.setStyleSheet("font-size: 17pt; font-weight: 600;")
        lay.addWidget(self.value)
        self.detail = QLabel()
        self.detail.setObjectName("Muted")
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)
        self.state = "off"
        self.restyle()

    def set(self, value: str, detail: str, state: str) -> None:
        if self.value.text() != value:
            self.value.setText(value)
        if self.detail.text() != detail:
            self.detail.setText(detail)
        if state != self.state:
            self.state = state
            self.restyle()

    def restyle(self) -> None:
        c = theme.current()
        color = {"on": c.ok, "busy": c.warn, "error": c.danger}.get(self.state, c.muted)
        self.dot.setStyleSheet(f"color: {color};")
        self.setStyleSheet(f"#FlowCard {{ background: {c.card}; border-radius: 12px; }}")


ACT_GLYPH = {"recall": "brain", "save": "edit", "forget": "trash", "sync": "send", "review": "spark",
             "deep": "brain", "index": "search", "info": "info"}


class ProcessTab(QWidget):
    def __init__(self, page: MemoryPage):
        super().__init__()
        self.page = page
        self.h, self.bridge, self.memory = page.h, page.bridge, page.memory
        self._loading = False
        self._deep: dict[str, Any] = {}
        self._ticks = 0
        self._shown_activity: tuple = ()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.addWidget(hint(tr("mem.flow.explain")))
        flow = FlowLayout(spacing=4)
        self.cards: dict[str, FlowCard] = {}
        for i, key in enumerate(("chats", "notes", "index", "deep", "recall")):
            if i:
                arrow = QLabel("→")
                arrow.setObjectName("Muted")
                arrow.setStyleSheet("font-size: 16pt; padding: 0 2px;")
                flow.addWidget(arrow)
            card = FlowCard(tr("mem.flow." + key))
            self.cards[key] = card
            flow.addWidget(card)
        lay.addLayout(flow)
        cap = QLabel(tr("mem.activity"))
        cap.setObjectName("Caption")
        cap.setStyleSheet("margin-top: 10px;")
        lay.addWidget(cap)
        self.feed = QListWidget()
        self.feed.setIconSize(QSize(18, 18))
        self.feed.setMinimumHeight(180)
        self.feed.setWordWrap(True)
        self.feed.currentItemChanged.connect(self._feed_picked)
        lay.addWidget(self.feed, 1)
        self.feed_detail = QLabel()
        self.feed_detail.setObjectName("Muted")
        self.feed_detail.setWordWrap(True)
        self.feed_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.feed_detail.hide()
        lay.addWidget(self.feed_detail)
        self.note = note_label()
        lay.addWidget(self.note)
        lay.addWidget(self._settings_box())
        self._timer = QTimer(self, interval=2000)
        self._timer.timeout.connect(self.tick)
        theme.on_change(self, lambda _c: (alive(self) and [c.restyle() for c in self.cards.values()]))

    def _settings_box(self) -> QGroupBox:
        box = QGroupBox(tr("mem.settings"))
        bl = QVBoxLayout(box)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        mrow = QHBoxLayout()
        self.model = QLineEdit()
        self.model.setPlaceholderText(tr("mem.model.placeholder"))
        save_model = QPushButton(tr("btn.save"))
        save_model.clicked.connect(self.save_model)
        mrow.addWidget(self.model, 1)
        mrow.addWidget(save_model)
        form.addRow(tr("mem.model"), mrow)
        bl.addLayout(form)
        self.stats = QLabel()
        self.stats.setObjectName("Muted")
        self.stats.setWordWrap(True)
        bl.addWidget(self.stats)
        self.deep_local = Switch(tr("mem.deep.local"))
        self.deep_local.setChecked(bool(getattr(self.h.config, "deepMemoryLocal", True)))
        self.deep_local.toggled.connect(self.toggle_local)
        bl.addWidget(wrapping_check(self.deep_local))
        self.deep_paused = Switch(tr("mem.deep.paused"))
        self.deep_paused.toggled.connect(self.toggle_deep)
        bl.addWidget(wrapping_check(self.deep_paused))
        self.deep = QLabel()
        self.deep.setObjectName("Muted")
        self.deep.setWordWrap(True)
        self.deep.setTextFormat(Qt.TextFormat.RichText)
        bl.addWidget(self.deep)
        drow = FlowLayout()
        deep_btn = QPushButton(tr("mem.deep.check"))
        deep_btn.clicked.connect(lambda: self.check_deep(announce=True))
        self.deep_restart = QPushButton(tr("mem.deep.restart"))
        self.deep_restart.clicked.connect(self.restart_local)
        self.review_btn = QPushButton(tr("mem.review"))
        self.review_btn.clicked.connect(self.review)
        drow.addWidget(deep_btn)
        drow.addWidget(self.deep_restart)
        drow.addWidget(self.review_btn)
        bl.addLayout(drow)
        return box

    def showEvent(self, e) -> None:  # noqa: N802 - live numbers only while the tab is on screen
        super().showEvent(e)
        self.load_settings()
        self.tick()
        self.check_deep()
        self._timer.start()

    def hideEvent(self, e) -> None:  # noqa: N802
        super().hideEvent(e)
        self._timer.stop()

    def tick(self) -> None:
        self._ticks += 1
        if self._ticks % 5 == 0:
            self.check_deep()
        self.update_cards()
        self.update_feed()

    def update_cards(self) -> None:
        try:
            s = self.memory.settings()
        except Exception:  # noqa: BLE001 - shown on the settings line instead
            return
        data = self.page.data
        self.cards["chats"].set(str(s.get("turns", 0)), tr("mem.flow.chats.detail"), "on" if s.get("turns") else "off")
        self.cards["notes"].set(str(s.get("items", 0)), tr("mem.flow.notes.detail", pages=data.stats.get("pages", 0),
                                                           links=data.link_count),
                                "on" if s.get("items") else "off")
        if s.get("semantic"):
            self.cards["index"].set(str(s.get("vectors", 0)), tr("mem.flow.index.on", model=s.get("model_in_use", "")),
                                    "on")
        else:
            self.cards["index"].set("—", tr("mem.flow.index.off"), "off")
        d = self._deep
        if d.get("configured") and d.get("running"):
            pending = d.get("pending_turns", 0) + d.get("pending_operations", 0)
            self.cards["deep"].set(str(d.get("facts", 0) + d.get("observations", 0)),
                                   tr("mem.flow.deep.on", facts=d.get("facts", 0), observations=d.get("observations", 0),
                                      pending=pending),
                                   "busy" if pending else ("error" if d.get("last_error") else "on"))
        else:
            local = d.get("local") or {}
            state = local.get("state", "off")
            busy = state in ("installing", "starting")
            self.cards["deep"].set("—", tr("mem.deep.local." + state) if local and state != "running"
                                   else tr("mem.flow.deep.off"), "busy" if busy else
                                   ("error" if state == "failed" else "off"))
        r = getattr(self.memory, "recalls", {}) or {}
        count = int(r.get("count", 0))
        avg = round(r.get("ms", 0) / count) if count else 0
        self.cards["recall"].set(str(count), tr("mem.flow.recall.detail", hits=r.get("with_lines", 0), ms=avg),
                                 "on" if count else "off")

    def update_feed(self) -> None:
        try:
            items = self.memory.activity(80)
        except Exception:  # noqa: BLE001
            return
        key = tuple((a["at"], a["kind"]) for a in items[:3]) + (len(items),)
        if key == self._shown_activity:
            return
        self._shown_activity = key
        c = theme.current()
        self.feed.setUpdatesEnabled(False)
        self.feed.clear()
        for a in items:
            when = time.strftime("%H:%M:%S", time.localtime(a["at"]))
            kind = a.get("kind", "info")
            if kind == "recall":
                lines = a.get("lines") or []
                what = (tr("mem.act.recall", n=len(lines), ms=a.get("ms", 0)) if lines
                        else tr("mem.act.recall_none", ms=a.get("ms", 0)))
                text = f"{when} · {what}\n“{a.get('text', '')}”"
                tip = "\n".join(lines) if lines else ""
            elif kind == "sync" and a.get("turns"):
                text = f"{when} · {tr('mem.act.sync_turns', n=a['turns'])}"
                tip = ""
            else:
                text = f"{when} · {tr('mem.act.' + kind)} — {a.get('text', '')}"
                tip = a.get("text", "")
            item = QListWidgetItem(icons.icon(ACT_GLYPH.get(kind, "info"), c.accent if kind == "recall" else c.muted,
                                              18), text)
            item.setToolTip(tip)
            item.setData(ID_ROLE, tip)
            self.feed.addItem(item)
        if not items:
            item = QListWidgetItem(tr("mem.activity.empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.feed.addItem(item)
        self.feed.setUpdatesEnabled(True)

    def _feed_picked(self, item: QListWidgetItem | None, _old=None) -> None:
        detail = item.data(ID_ROLE) if item is not None else ""
        self.feed_detail.setText(detail or "")
        self.feed_detail.setVisible(bool(detail))

    # settings
    def load_settings(self) -> None:
        try:
            s = self.memory.settings()
        except Exception as e:  # noqa: BLE001
            self.stats.setText(error_text(e))
            return
        self._loading = True
        if not self.model.hasFocus():
            self.model.setText(s.get("embedding_model") or "")
        self.deep_paused.setChecked(bool(s.get("deep_paused")))
        self.deep_paused.setVisible(bool(s.get("deep_configured")))
        self._loading = False
        semantic = tr("mem.semantic.on", model=s.get("model_in_use") or "") if s.get("semantic") \
            else tr("mem.semantic.off")
        review = local_time(s["last_review"]) if s.get("last_review") else tr("mem.never")
        self.stats.setText(tr("mem.stats", items=s.get("items", 0), turns=s.get("turns", 0),
                              vectors=s.get("vectors", 0), semantic=semantic, review=review))

    def save_model(self) -> None:
        model = self.model.text().strip()
        self.model.clearFocus()
        self.page.write(self.memory.set_settings, embedding_model=model, ok=tr("ui.saved"), note=self.note)

    def toggle_deep(self, paused: bool) -> None:
        if not self._loading:
            self.page.write(self.memory.set_settings, deep_paused=paused, note=self.note)

    def _local(self) -> Any:
        return self.h.components.get("deep_memory_local")

    def toggle_local(self, on: bool) -> None:
        local = self._local()
        self.h.config_store.set(deepMemoryLocal=on)
        self.h.log("settings", f"deep memory on this PC {'on' if on else 'off'}")
        if local is not None:
            run(self.bridge, self, local.restart() if on else local.stop(), lambda _r: self.check_deep())

    def restart_local(self) -> None:
        local = self._local()
        if local is not None:
            self.deep.setText(tr("mem.deep.local.starting"))
            run(self.bridge, self, local.restart(), lambda _r: self.check_deep())

    def check_deep(self, announce: bool = False) -> None:
        if announce:
            self.deep.setText(tr("mem.deep.checking"))

        def done(result: Any) -> None:
            if isinstance(result, BaseException):
                self.deep.setText(error_text(result))
                return
            self._deep = result
            self.update_cards()
            local = result.get("local") or {}
            busy = local.get("state") in ("installing", "starting")
            if busy and self.isVisible():
                QTimer.singleShot(4000, lambda: alive(self) and self.isVisible() and self.check_deep())
            self.deep_restart.setVisible(bool(local) and local.get("enabled", False))
            if not result.get("configured"):
                state = local.get("state", "off")
                if state in ("installing", "starting", "failed", "stopped"):
                    text = tr("mem.deep.local." + state)
                    if local.get("detail"):
                        color = theme.current().danger if state == "failed" else "inherit"
                        text += f"<br><span style='color:{color}'>{escape(str(local['detail']))}</span>"
                    self.deep.setText(text)
                else:
                    self.deep.setText(tr("mem.deep.local.off") if local else tr("mem.deep.none"))
                return
            text = tr("mem.deep.status", state=tr("mem.deep.running") if result.get("running")
                      else tr("mem.deep.stopped"), facts=result.get("facts", 0),
                      observations=result.get("observations", 0), pending=result.get("pending_turns", 0))
            if result.get("last_sync"):
                text += " · " + tr("mem.deep.last_sync", when=local_time(result["last_sync"]))
            text = escape(text)
            if result.get("last_error"):
                text += (f"<br><span style='color:{theme.current().danger}'>"
                         f"{escape(str(result['last_error']))}</span>")
            self.deep.setText(text)

        run(self.bridge, self, self.memory.deep_status(), done)

    def review(self) -> None:
        self.review_btn.setEnabled(False)
        show_note(self.note, tr("mem.review.running"))

        def done(result: Any) -> None:
            self.review_btn.setEnabled(True)
            if isinstance(result, BaseException):
                show_note(self.note, error_text(result), False)
            else:
                show_note(self.note, tr("mem.review.done", n=result), True)
            self.page.reload()

        run(self.bridge, self, self.memory.review(force=True), done)


# --- the page ---------------------------------------------------------------------------------------------------
class MemoryPage(QWidget):
    def __init__(self, h: Harness, bridge: Bridge, memory: Any):
        super().__init__()
        self.h, self.bridge, self.memory = h, bridge, memory
        self.data = GraphData()
        self._dirty = True
        self._loading = False
        self._graph_window: GraphWindow | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_title(tr("page.memory")))
        lay.addWidget(hint(tr("mem.hint")))
        if hasattr(memory, "usage"):
            self.usage_switch = Switch(tr("mem.usage"))
            self.usage_switch.setChecked(memory.usage.enabled)
            lay.addWidget(self.usage_switch)
            lay.addWidget(hint(tr("mem.usage.hint")))
            clear = QPushButton(tr("mem.usage.clear"))
            clear.setEnabled(memory.usage.enabled)
            clear.clicked.connect(lambda: memory.usage.clear())
            self.usage_switch.toggled.connect(memory.usage.set_enabled)
            self.usage_switch.toggled.connect(clear.setEnabled)
            lay.addWidget(clear, 0, Qt.AlignmentFlag.AlignLeft)
        self.tabs = SlidingTabs()
        self.tabs.setDocumentMode(True)
        self.notes = NotesTab(self)
        self.graph = GraphPane(self)
        self.process = ProcessTab(self)
        self.tabs.addTab(self.notes, tr("mem.tab.notes"))
        self.tabs.addTab(self.graph, tr("mem.tab.graph"))
        self.tabs.addTab(self.process, tr("mem.tab.process"))
        self.tabs.setMinimumHeight(560)
        lay.addWidget(self.tabs, 1)
        self.graph.opened.connect(self.open_node)
        # memory changed elsewhere (a chat saved something, the daily review): reload once things settle
        self._reload_timer = QTimer(self, interval=REFRESH_DEBOUNCE_MS, singleShot=True)
        self._reload_timer.timeout.connect(self.reload)
        # (called on the harness loop; they only post to the UI thread, and are removed with the page)
        hooks = [(getattr(getattr(memory, "store", None), "on_change", None),
                  lambda: bridge.ui(lambda: alive(self) and self._changed())),
                 (getattr(memory, "on_activity", None),
                  lambda: bridge.ui(lambda: alive(self) and self.process.isVisible() and self.process.update_feed()))]
        for holder, fn in hooks:
            if isinstance(holder, list):
                holder.append(fn)
        self.destroyed.connect(lambda *_: _unhook(hooks))
        self.reload()

    def _changed(self) -> None:
        self._dirty = True
        if self.isVisible():
            self._reload_timer.start()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if self._dirty:
            self.reload()

    def reload(self) -> None:
        """Local notes at once, then again with deep memory's part when it is running."""
        self._dirty = False
        if self._loading:
            self._dirty = True
            return

        def apply(result: Any, then_deep: bool) -> None:
            first = then_deep
            if isinstance(result, BaseException):
                if "loop is not running" in str(result) or isinstance(result, RuntimeError):
                    try:
                        result = self.memory.graph_local()
                    except Exception as e:  # noqa: BLE001
                        self._loading = False
                        show_note(self.notes.note, error_text(e), False)
                        return
                    then_deep = False
                else:
                    self._loading = False
                    show_note(self.notes.note, error_text(result), False)
                    return
            data = GraphData(result)
            if first or data.deep_included:              # without deep memory the second graph is the first again
                self.set_data(data)
            if then_deep:
                run(self.bridge, self, self.memory.graph(deep=True), lambda r: apply(r, False))
            else:
                self._loading = False
                if self._dirty and self.isVisible():
                    self._reload_timer.start()

        self._loading = True
        run(self.bridge, self, self.memory.graph(deep=False), lambda r: apply(r, True))

    def set_data(self, data: GraphData) -> None:
        self.data = data
        self.notes.set_data(data)
        self.graph.set_data(data)
        if self._graph_window is not None and alive(self._graph_window):
            self._graph_window.pane.set_data(data)
        self.process.update_cards()

    def write(self, fn: Any, *args: Any, ok: str = "", note: QLabel | None = None, **kwargs: Any) -> None:
        target = note or self.notes.note

        def done(result: Any) -> None:
            if isinstance(result, BaseException):
                show_note(target, error_text(result), False)
            else:
                show_note(target, ok, True if ok else None)
            self.process.load_settings()
            self.reload()

        run(self.bridge, self, on_loop(fn, *args, **kwargs), done)

    def open_node(self, node_id: str) -> None:
        self.tabs.setCurrentWidget(self.notes)
        self.notes.show_node(node_id)
        win = self.window()
        if win is not None:
            win.raise_()
            win.activateWindow()

    def open_graph_window(self) -> None:
        if self._graph_window is None or not alive(self._graph_window):
            self._graph_window = GraphWindow(self)
            self._graph_window.pane.set_data(self.data)
        self._graph_window.show()
        self._graph_window.raise_()
        self._graph_window.activateWindow()


def _unhook(hooks: list[tuple[Any, Any]]) -> None:
    for holder, fn in hooks:
        if isinstance(holder, list) and fn in holder:
            holder.remove(fn)


def build(h: Harness, bridge: Bridge) -> QWidget:
    memory = h.components.get("memory")
    if memory is None:
        return unavailable(tr("page.memory"))
    return MemoryPage(h, bridge, memory)
