"""Local editable dashboard source, versioned separately from live monitor observations."""
from __future__ import annotations

import base64
import binascii
from html.parser import HTMLParser
from pathlib import Path
from threading import RLock

from ..core.jsonstore import atomic_write_json, load_json
from .monitor_data import records, stamp

ASSETS = Path(__file__).with_name("dashboard_assets")
DEFAULT_HTML = (ASSETS / "default.html").read_text(encoding="utf-8")
SIDEBAR_HTML = (ASSETS / "sidebar.html").read_text(encoding="utf-8")
MAX_HTML = 128 * 1024
GUIDE = (
    "Supply an HTML fragment with inline <style>. This local desktop view supports HTML/CSS and declarative "
    "live bindings. Put data-text=field on a leaf to assign textContent, data-src=avatar on an img, "
    "data-if=field or data-unless=field for visibility, data-state=state to set [data-value]. "
    "Repeat a <template data-each=monitors>...</template>; inside it use title, key, kind, state, stateLabel, "
    "kindLabel, target, runs, last, next, result, observed, avatar and arrays rows, menus, latestMenu, buttons, events. "
    "Rows are real saved observations with name, value, category, source. observed is their check time. Each menu has text, "
    "target, seen, buttons; each button has label; events have time, kind, text, detail and a localized display. latestEvent contains the newest event. Use nested templates. "
    "Root fields are count, running, monitors and labels. For search add <input data-search> and data-search-item "
    "on each card. Native <details>, CSS controls, grids and inline SVG charts are supported. Use a stable "
    "data-key on details to retain expansion. Use actual observations; missing availability is unknown. "
    "Optional CSS variables --bg, --card, --fg, --muted, --line, --accent follow the app theme. Alternatively set your own palette. No external URLs or "
    "page scripts. For custom derived fields, filtering or sorting, include one inert "
    "<script type='application/dictator-transform'>function transform(data) { /* derive fields */ return data; }"
    "</script>. It runs in an isolated worker with a time limit; return a plain object. Compare observed menu labels "
    "or text, preserve unknowns and timestamps. Bind derived arrays with data-each. The editable default is a "
    "working example. Keep Telegram content in data-text, never paste it into the markup."
)


class TemplateCheck(HTMLParser):
    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs) == {"type": "application/dictator-transform"}:
            return
        if tag in {"script", "iframe", "object", "embed", "link", "meta", "base", "form", "foreignobject"}:
            raise ValueError(f"<{tag}> is unavailable in dashboard templates. " + GUIDE[:115])
        if any(k.startswith("on") or k in ("srcdoc", "formaction", "action") for k, _ in attrs):
            raise ValueError("Executable attributes are unavailable. Use the desktop dashboard bindings.")


def validate_html(source: str):
    if not isinstance(source, str) or not source.strip() or len(source.encode("utf-8")) > MAX_HTML:
        raise ValueError("Supply a nonempty HTML template of up to 128 KiB.")
    parser = TemplateCheck()
    parser.feed(source)
    parser.close()


class LayoutStore:
    def __init__(self, path, default_html):
        self.default_html = default_html
        self.path = path
        self.lock = RLock()
        raw = load_json(path, dict)
        self._data = raw if isinstance(raw, dict) else {}
        self.changes = 0

    def get(self):
        with self.lock:
            return (self._data.get("revision", 0), self._data.get("html") or self.default_html,
                    dict(self._data.get("avatars") or {}))

    def save(self, revision, html, avatars=None):
        validate_html(html)
        with self.lock:
            current, previous, saved = self.get()
            if type(revision) is not int or revision != current:
                raise ValueError("The dashboard was edited. Read the current revision and apply your edit to it.")
            saved.update(avatars or {})
            if len(saved) > 80:
                raise ValueError("Too many cached dashboard avatars.")
            history = [*self._data.get("history", []), {"revision": current, "html": previous}][-12:]
            data = {"revision": current + 1, "html": html, "avatars": saved, "history": history}
            atomic_write_json(self.path, data)
            self._data = data
            self.changes += 1
            return current + 1

    def versions(self):
        with self.lock:
            return [entry["revision"] for entry in self._data.get("history", [])]

    def source(self, revision):
        with self.lock:
            current, html, _ = self.get()
            if revision == current:
                return html
            for entry in self._data.get("history", []):
                if entry["revision"] == revision:
                    return entry["html"]
        raise ValueError("This revision is no longer in the layout history.")


class DashboardStore(LayoutStore):
    def __init__(self, path):
        super().__init__(path, DEFAULT_HTML)
        self.sidebar = LayoutStore(path.with_name("monitor-sidebar.json"), SIDEBAR_HTML)
        self.rows_path = path.with_name("monitor-observations.json")
        rows = load_json(self.rows_path, dict)
        self.observed = rows if isinstance(rows, dict) else {}

    def layout(self, surface):
        if surface == "dashboard":
            return self
        if surface == "sidebar":
            return self.sidebar
        raise ValueError("Choose the sidebar or dashboard surface.")

    def avatars(self, surface):
        images = self.get()[2]
        if surface == "sidebar":
            images.update(self.sidebar.get()[2])
        return images

    def rows(self, key):
        with self.lock:
            return self.observed.get(key, {})

    def publish(self, key, rows, valid_keys):
        from time import time

        if not isinstance(rows, list) or len(rows) > 200:
            raise ValueError("Supply at most 200 observed rows.")
        normalized = []
        for row in rows:
            if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                                                    for k in ("name", "value")):
                raise ValueError("Each observation needs a name and its observed value.")
            normalized.append({k: str(row.get(k) or "")[:400] for k in ("name", "value", "category", "source")})
        with self.lock:
            updated = {k: v for k, v in self.observed.items() if k in valid_keys}
            if key not in valid_keys:
                raise ValueError("This monitor is no longer registered.")
            updated[key] = {"at": time(), "rows": normalized}
            atomic_write_json(self.rows_path, updated)
            self.observed = updated


def image_uri(result):
    if not isinstance(result, dict) or not isinstance(result.get("data"), str) or len(result["data"]) > 350_000:
        return ""
    try:
        data = base64.b64decode(result["data"], validate=True)
    except (ValueError, binascii.Error):
        return ""
    if data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    else:
        return ""
    return "data:" + mime + ";base64," + result["data"]


def monitor_payload(harness, rows=None, *, include_images=False, surface="dashboard"):
    hub = harness.components["automation"]
    avatars = hub.dashboard.avatars(surface)
    items = []
    for m in records(harness) if rows is None else rows:
        key = f"{m.key[0]}:{m.key[1]}"
        menus = [{"seen": stamp(ts), "target": title or target, "text": body,
                  "buttons": [{"label": b} for row in buttons for b in row]}
                 for ts, target, title, body, buttons in hub.runner.monitor_feed.menus(m.key)]
        observed = hub.dashboard.rows(key)
        logo = avatars.get(key) or {}
        target = m.target or (m.preview[2] or m.preview[1] if m.preview else "") or logo.get("peer", "")
        items.append({"key": key, "title": m.title, "target": target, "kind": m.kind, "state": m.state,
                      "runs": m.runs, "last": stamp(m.last), "next": stamp(m.next) if m.state != "paused" else "",
                      "rows": observed.get("rows", []), "observed": stamp(observed.get("at")),
                      "result": m.result, "menus": menus, "buttons": menus[0]["buttons"] if menus else [],
                      "avatar": logo.get("uri", "") if include_images else bool(logo.get("uri")),
                      "events": [{"time": stamp(at), "kind": k, "text": text, "detail": extra}
                                 for at, k, text, extra in reversed(m.events)]})
    return {"count": len(items), "running": sum(m["state"] == "running" for m in items), "monitors": items}
