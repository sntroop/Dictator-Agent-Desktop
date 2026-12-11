"""Line icons for the messenger-style UI (drawn for this app: 24×24 strokes, recoloured per theme).

icon(name, color, size) -> QIcon, pixmap(name, color, size, dpr) -> QPixmap, svg_file(name, color) -> path for QSS.
"""
from __future__ import annotations

import hashlib
import tempfile
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_S = 'fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"'

PATHS: dict[str, str] = {
    "collapse_chat": f'<path {_S} d="M20 4l-7 7m0-6v6h6M4 20l7-7m0 6v-6H5"/>',
    "expand_chat": f'<path {_S} d="M14 4h6v6m0-6-7 7M10 20H4v-6m0 6 7-7"/>',
    "monitors": f'<rect {_S} x="3" y="4.5" width="18" height="15" rx="3"/><path {_S} d="M14 5v14"/>',
    "menu": f'<path {_S} d="M4 7h16M4 12h16M4 17h16"/>',
    "search": f'<circle {_S} cx="10.5" cy="10.5" r="6"/><path {_S} d="M15 15l5 5"/>',
    "attach": f'<path {_S} d="M20 11.5l-7.6 7.6a5 5 0 0 1-7.1-7.1l8-8a3.4 3.4 0 0 1 4.8 4.8l-8 8a1.7 1.7 0 0 1'
              f'-2.4-2.4l7.3-7.3"/>',
    "send": f'<path {_S} d="M12 19V5M5.7 11.2 12 4.8l6.3 6.4"/>',
    "stop": '<rect fill="currentColor" x="7" y="7" width="10" height="10" rx="2"/>',
    "more": '<g fill="currentColor"><circle cx="12" cy="5.5" r="1.8"/><circle cx="12" cy="12" r="1.8"/>'
            '<circle cx="12" cy="18.5" r="1.8"/></g>',
    "back": f'<path {_S} d="M20 12H5M11 5l-7 7 7 7"/>',
    "forward": f'<path {_S} d="M4 12h15M13 5l7 7-7 7"/>',
    "unpin": f'<path {_S} d="M14.5 3.5l6 6-3 1.5-3.5 3.5.5 4.5-1.5 1.5-4-4-5 5M3 3l18 18"/>',
    "graph": f'<circle {_S} cx="6" cy="7" r="2.5"/><circle {_S} cx="18" cy="6" r="2.5"/><circle {_S} cx="12" '
             f'cy="18" r="2.5"/><path {_S} d="M8.3 8.2 10.8 16M15.8 7.4 13.1 15.8M8.5 6.8l7-.6"/>',
    "close": f'<path {_S} d="M6 6l12 12M18 6 6 18"/>',
    "check": f'<path {_S} d="M5 12.5l4.5 4.5L19 7.5"/>',
    "checks": f'<path {_S} d="M2.5 12.5 7 17l9.5-9.5M12.5 16l1 1L23 7.5"/>',
    "pin": f'<path {_S} d="M14.5 3.5l6 6-3 1.5-3.5 3.5.5 4.5-1.5 1.5-4-4-5 5M9 9.5 7.5 8 6 9.5l8.5 8.5"/>',
    "compose": f'<path {_S} d="M11 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5M11 14l.7-3.4L18.8 3.5l2 2-7.1 7.2z"/>',
    "chevron_right": f'<path {_S} d="m9 6 6 6-6 6"/>',
    "down": f'<path {_S} d="M6 9.5l6 6 6-6"/>',
    "download": f'<path {_S} d="M12 3v12m-5-5 5 5 5-5M4 16v3.5A1.5 1.5 0 0 0 5.5 21h13a1.5 1.5 0 0 0 1.5-1.5V16"/>',
    "moon": f'<path {_S} d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z"/>',
    "globe": f'<circle {_S} cx="12" cy="12" r="8.5"/><path {_S} d="M3.5 12h17M12 3.5c2.5 2.6 3.6 5.4 3.6 8.5'
             f's-1.1 5.9-3.6 8.5c-2.5-2.6-3.6-5.4-3.6-8.5S9.5 6.1 12 3.5z"/>',
    "power": f'<path {_S} d="M12 3.5v8M7 6.2a7.5 7.5 0 1 0 10 0"/>',
    "qr": f'<path {_S} d="M3 3h6v6H3z M15 3h6v6h-6z M3 15h6v6H3z M15 15h3v3h3v3h-6z"/>',
    "folder": f'<path {_S} d="M3 7V5.5A1.5 1.5 0 0 1 4.5 4h5l2 3H20a1.5 1.5 0 0 1 1.5 1.5v10A1.5 1.5 0 0 1 20 20H4.5A1.5 1.5 0 0 1 3 18.5z"/>',
    "folder_add": f'<path {_S} d="M20 10V8a1.5 1.5 0 0 0-1.5-1.5h-7l-2-2h-5A1.5 1.5 0 0 0 3 6v12a1.5 1.5 0 0 0 1.5 1.5h8M18 13v8m-4-4h8"/>',
    "person": f'<circle {_S} cx="12" cy="8" r="3.5"/><path {_S} d="M4.5 20v-1c0-6.5 15-6.5 15 0v1z"/>',
    "person_add": f'<circle {_S} cx="9" cy="7.5" r="3.5"/><path {_S} d="M13 14c-5-2-10 0-10 5v1h9m6-7v8m-4-4h8"/>',
    "more_horizontal": '<g fill="currentColor"><circle cx="5" cy="12" r="1.7"/><circle cx="12" cy="12" r="1.7"/>'
                       '<circle cx="19" cy="12" r="1.7"/></g>',
    "plus": f'<path {_S} d="M12 5v14M5 12h14"/>',
    "edit": f'<path {_S} d="M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4"/>',
    "trash": f'<path {_S} d="M5 7h14M10 7V4.5h4V7M7 7l1 13h8l1-13M10.5 11v5.5M13.5 11v5.5"/>',
    "copy": f'<rect {_S} x="8" y="8" width="12" height="12" rx="2.5"/><path {_S} d="M16 8V5.5A1.5 1.5 0 0 0 '
            f'14.5 4h-9A1.5 1.5 0 0 0 4 5.5v9A1.5 1.5 0 0 0 5.5 16H8"/>',
    "file": f'<path {_S} d="M14 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10a1.5 1.5 0 0 0 1.5-1.5V8z'
            f'M14 3.5V8h4.5"/>',
    "settings": f'<circle {_S} cx="12" cy="12" r="3"/><path {_S} d="M12 2.8l1.6 2.4 2.8-.6.6 2.8 2.4 1.6-1.3 '
                f'2.5 1.3 2.5-2.4 1.6-.6 2.8-2.8-.6L12 21.2l-1.6-2.4-2.8.6-.6-2.8-2.4-1.6L5.9 12 4.6 9.5 7 7.9l.6'
                f'-2.8 2.8.6z"/>',
    # page avatars
    "chat": f'<path {_S} d="M4.5 18.5 6 15a7.5 7 0 1 1 3 2.6z"/><path {_S} d="M9 10.5h6M9 13.5h3.5"/>',
    "home": f'<path {_S} d="M4 11 12 4l8 7M6.5 9v10.5h4V15h3v4.5h4V9"/>',
    "spark": f'<path {_S} d="M12 3.5l2 5.2 5.5 1.3-4.4 3.4.9 5.6L12 16l-4 3 .9-5.6L4.5 10l5.5-1.3z"/>',
    "chip": f'<rect {_S} x="6.5" y="6.5" width="11" height="11" rx="2"/><path {_S} d="M9.5 3.5v3M14.5 3.5v3'
            f'M9.5 17.5v3M14.5 17.5v3M3.5 9.5h3M3.5 14.5h3M17.5 9.5h3M17.5 14.5h3"/>',
    "plane": f'<path {_S} d="M20.5 4 3.5 11l6 2.2L18 6.5l-6.4 7.9.4 5.6 3-3.7 3.5 2.7z"/>',
    "bot": f'<rect {_S} x="4.5" y="8" width="15" height="11" rx="3"/><path {_S} d="M12 4.5V8M9 13h.01M15 13h.01'
           f'M2.5 12.5v2.5M21.5 12.5v2.5"/><circle fill="currentColor" cx="12" cy="4" r="1.3"/>',
    "mic": f'<rect {_S} x="9" y="3.5" width="6" height="11" rx="3"/><path {_S} d="M5.5 11.5a6.5 6.5 0 0 0 13 0'
           f'M12 18v2.5"/>',
    "monitor": f'<rect {_S} x="3.5" y="4.5" width="17" height="11.5" rx="2"/><path {_S} d="M9 20h6M12 16v4"/>',
    "brain": f'<path {_S} d="M9 4.5a3 3 0 0 0-3 3 3 3 0 0 0-1.5 5.3A3 3 0 0 0 7 17.5a2.5 2.5 0 0 0 5 1V6'
             f'A1.8 1.8 0 0 0 9 4.5zM15 4.5a3 3 0 0 1 3 3 3 3 0 0 1 1.5 5.3 3 3 0 0 1-2.5 4.7 2.5 2.5 0 0 1-5 1"/>',
    "key": f'<circle {_S} cx="8" cy="15" r="4"/><path {_S} d="M11 12l8.5-8.5M16 7l2.5 2.5M14 9l2 2"/>',
    "list": f'<path {_S} d="M9 6.5h11M9 12h11M9 17.5h11"/><g fill="currentColor"><circle cx="4.8" cy="6.5" '
            f'r="1.3"/><circle cx="4.8" cy="12" r="1.3"/><circle cx="4.8" cy="17.5" r="1.3"/></g>',
    "link": f'<path {_S} d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 '
            f'5.7 5.7l1-1"/>',
    "clock": f'<circle {_S} cx="12" cy="12" r="8.5"/><path {_S} d="M12 7v5l3.5 2"/>',
    "refresh": f'<path {_S} d="M19.5 12a7.5 7.5 0 1 1-2.3-5.4M19.5 4.5v4.2h-4.2"/>',
    "play": '<path fill="currentColor" d="M8 5.5v13l10.5-6.5z"/>',
    "pause": '<g fill="currentColor"><rect x="7" y="5.5" width="3.6" height="13" rx="1.2"/>'
             '<rect x="13.4" y="5.5" width="3.6" height="13" rx="1.2"/></g>',
    "bolt": f'<path {_S} d="M13 3 5 13.5h6L10 21l8-10.5h-6z"/>',
    "info": f'<circle {_S} cx="12" cy="12" r="8.5"/><path {_S} d="M12 11v5.5"/><circle fill="currentColor" '
            f'cx="12" cy="7.8" r="1.2"/>',
}

# UI controls drawn into files for the style sheet (QSS can only reference images by path)
CONTROLS: dict[str, str] = {
    "toggle_off": '<svg xmlns="http://www.w3.org/2000/svg" width="36" height="20" viewBox="0 0 36 20">'
                  '<rect x="0" y="0" width="36" height="20" rx="10" fill="{track}"/>'
                  '<circle cx="10" cy="10" r="7.6" fill="{knob}"/></svg>',
    "toggle_on": '<svg xmlns="http://www.w3.org/2000/svg" width="36" height="20" viewBox="0 0 36 20">'
                 '<rect x="0" y="0" width="36" height="20" rx="10" fill="{track}"/>'
                 '<circle cx="26" cy="10" r="7.6" fill="{knob}"/></svg>',
    "radio_off": '<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22" viewBox="0 0 22 22">'
                 '<circle cx="11" cy="11" r="9" fill="none" stroke="{ring}" stroke-width="2"/></svg>',
    "radio_on": '<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22" viewBox="0 0 22 22">'
                '<circle cx="11" cy="11" r="9" fill="none" stroke="{ring}" stroke-width="2"/>'
                '<circle cx="11" cy="11" r="5" fill="{ring}"/></svg>',
    "branch_right": '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24">'
                    '<path fill="none" stroke="{ring}" stroke-width="2.2" stroke-linecap="round" '
                    'stroke-linejoin="round" d="m9 6 6 6-6 6"/></svg>',
    "chevron": '<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24">'
               '<path fill="none" stroke="{ring}" stroke-width="2.6" stroke-linecap="round" '
               'stroke-linejoin="round" d="M6 9.5l6 6 6-6"/></svg>',
    "box_off": '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 20 20">'
               '<rect x="2" y="2" width="16" height="16" rx="4" fill="none" stroke="{ring}" stroke-width="2"/></svg>',
    "box_on": '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 20 20">'
              '<rect x="1" y="1" width="18" height="18" rx="5" fill="{ring}"/><path fill="none" stroke="#fff" '
              'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" d="M5.5 10.2l3 3 6-6.4"/></svg>',
}


def svg(name: str, color: str) -> bytes:
    body = PATHS.get(name, PATHS["info"]).replace("currentColor", color)
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'.encode()


@lru_cache(maxsize=512)
def pixmap(name: str, color: str, size: int = 24, dpr: float = 1.0) -> QPixmap:
    px = max(1, round(size * dpr))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg(name, color)))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(p, QRectF(0, 0, px, px))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


@lru_cache(maxsize=256)
def icon(name: str, color: str, size: int = 24) -> QIcon:
    ic = QIcon()
    for dpr in (1.0, 1.25, 1.5, 2.0):
        ic.addPixmap(pixmap(name, color, size, dpr))
    return ic


def paint(p: QPainter, name: str, color: str, rect: QRectF) -> None:
    """Draw an icon into rect. Delegates and avatars call this on every repaint (each row while the list scrolls),
    so it blits a cached pixmap at the device's pixel ratio instead of parsing the SVG again. A scaled painter
    (zoom) still gets the vector drawing, so it stays sharp."""
    device = p.device()
    dpr = float(device.devicePixelRatio()) if device is not None else 1.0
    px = rect.width() * dpr
    if p.worldTransform().isScaling() or rect.width() != rect.height() or abs(px - round(px)) > 0.01:
        QSvgRenderer(QByteArray(svg(name, color))).render(p, rect)   # a pixmap would be stretched: blurry
        return
    pm = pixmap(name, color, max(1, round(rect.width())), round(dpr, 2))
    p.save()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawPixmap(rect, pm, QRectF(pm.rect()))
    p.restore()


def control_file(kind: str, **colors: str) -> str:
    """Write a control image (toggle, radio, checkbox, chevron) once per colour set; return a QSS-safe path."""
    text = CONTROLS[kind].format(**colors)
    digest = hashlib.sha1(text.encode()).hexdigest()[:12]
    folder = Path(tempfile.gettempdir()) / "dictator-ui"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{kind}-{digest}.svg"
    if not path.exists():
        path.write_text(text, encoding="utf-8")
    return path.as_posix()
