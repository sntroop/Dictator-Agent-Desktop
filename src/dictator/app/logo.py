"""The Dictator logo: a white "D" with a voice-level wave in its counter, on a blue rounded-square tile.

One geometry, drawn in code, serves every place the logo appears: the tray and window icon (main.make_icon), the
badges in Settings, and the generated files (scripts/make_installer_art.py writes assets/dictator.ico,
assets/dictator-512.png, installer/art/*.png and the website's site/assets/*). Below 32 px the mark gets a heavier
stroke and three bars instead of five, so it stays readable in the taskbar and the tray.
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPaintEvent
from PySide6.QtWidgets import QWidget

TOP = "#3DB2FF"         # tile gradient, top-left
BOTTOM = "#1F63E0"      # tile gradient, bottom-right
CORNER = 0.225          # tile corner radius / tile size
INK = "#FFFFFF"


@dataclass(frozen=True)
class Mark:
    """Proportions of the "D" and its bars, as fractions of the D's height (bars) or of the tile (height)."""
    height: float                   # D height / tile size
    stroke: float                   # D stroke / D height
    bars: tuple[float, ...]         # bar heights / D height, left to right
    bar_width: float                # / D height
    pitch: float                    # bar centre to centre / D height
    shift: float                    # bars' centre left of the counter's centre / D height (optical balance)


FULL = Mark(height=0.53, stroke=0.105, bars=(0.15, 0.39, 0.56, 0.39, 0.15), bar_width=0.07, pitch=0.112,
            shift=0.04)
SMALL = Mark(height=0.60, stroke=0.16, bars=(0.30, 0.54, 0.30), bar_width=0.10, pitch=0.17, shift=0.02)
STEM = 0.383            # straight part of the D's top and bottom edges / D height (then a half circle)
OUTER_ROUND = 0.04      # outer corners of the stem / D height
INNER_ROUND = 0.02      # inner corners of the counter / D height


def mark_for(pixels: float) -> Mark:
    return SMALL if pixels < 32 else FULL


@dataclass(frozen=True)
class Shapes:
    """Everything needed to draw the logo in a square of side `size` at (x, y), in that square's units."""
    tile: QRectF
    radius: float
    outer: tuple[float, float, float, float, float, float]   # left, top, bottom, arc centre x, arc radius, corner
    inner: tuple[float, float, float, float, float, float]
    bars: list[QRectF]


def shapes(x: float, y: float, size: float, mark: Mark | None = None) -> Shapes:
    m = mark or mark_for(size)
    h = size * m.height
    w = h * m.stroke
    width = h * (STEM + 0.5)
    left = x + (size - width) / 2 + h * 0.012          # a hair right: the heavy stem pulls the eye left
    top = y + (size - h) / 2
    bottom = top + h
    cx = left + h * STEM
    r = h / 2
    outer = (left, top, bottom, cx, r, h * OUTER_ROUND)
    inner = (left + w, top + w, bottom - w, cx, r - w, h * INNER_ROUND)
    counter_mid = (left + w + cx + r - w) / 2 - h * m.shift
    mid_y = (top + bottom) / 2
    bw = h * m.bar_width
    n = len(m.bars)
    bars = []
    for i, frac in enumerate(m.bars):
        bx = counter_mid + (i - (n - 1) / 2) * h * m.pitch
        bh = max(bw, h * frac)
        bars.append(QRectF(bx - bw / 2, mid_y - bh / 2, bw, bh))
    return Shapes(QRectF(x, y, size, size), size * CORNER, outer, inner, bars)


def _d_path(left: float, top: float, bottom: float, cx: float, r: float, corner: float) -> QPainterPath:
    p = QPainterPath()
    p.moveTo(left + corner, top)
    p.lineTo(cx, top)
    p.arcTo(QRectF(cx - r, (top + bottom) / 2 - r, 2 * r, 2 * r), 90, -180)
    p.lineTo(left + corner, bottom)
    p.arcTo(QRectF(left, bottom - 2 * corner, 2 * corner, 2 * corner), 270, -90)
    p.lineTo(left, top + corner)
    p.arcTo(QRectF(left, top, 2 * corner, 2 * corner), 180, -90)
    p.closeSubpath()
    return p


def mark_path(s: Shapes) -> QPainterPath:
    """The white mark (D ring + bars) as one path."""
    path = _d_path(*s.outer).subtracted(_d_path(*s.inner))
    for b in s.bars:
        bar = QPainterPath()
        bar.addRoundedRect(b, b.width() / 2, b.width() / 2)
        path = path.united(bar)
    return path


def paint(p: QPainter, rect: QRectF, *, tile: bool = True, mark: Mark | None = None, monochrome: bool = False) -> None:
    """Draw the logo into a square `rect` (the shorter side is used, centred)."""
    side = min(rect.width(), rect.height())
    x = rect.left() + (rect.width() - side) / 2
    y = rect.top() + (rect.height() - side) / 2
    s = shapes(x, y, side, mark)
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    if tile:
        grad = QLinearGradient(QPointF(x, y), QPointF(x + side, y + side))
        grad.setColorAt(0, QColor("#39393b" if monochrome else TOP))
        grad.setColorAt(1, QColor("#161618" if monochrome else BOTTOM))
        p.setBrush(grad)
        p.drawRoundedRect(s.tile, s.radius, s.radius)
    p.setBrush(QColor(INK))
    p.drawPath(mark_path(s))
    p.restore()


def svg(size: int = 1024, *, tile: bool = True) -> str:
    """The same drawing as an SVG document (for the website and anything that scales)."""
    s = shapes(0, 0, size, FULL)

    def d(left: float, top: float, bottom: float, cx: float, r: float, c: float) -> str:
        return (f"M{left + c:.2f} {top:.2f}H{cx:.2f}A{r:.2f} {r:.2f} 0 0 1 {cx:.2f} {bottom:.2f}"
                f"H{left + c:.2f}A{c:.2f} {c:.2f} 0 0 1 {left:.2f} {bottom - c:.2f}V{top + c:.2f}"
                f"A{c:.2f} {c:.2f} 0 0 1 {left + c:.2f} {top:.2f}Z")

    bars = "".join(f'<rect x="{b.x():.2f}" y="{b.y():.2f}" width="{b.width():.2f}" height="{b.height():.2f}" '
                   f'rx="{b.width() / 2:.2f}"/>' for b in s.bars)
    plate = (f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{TOP}"/>'
             f'<stop offset="1" stop-color="{BOTTOM}"/></linearGradient></defs>'
             f'<rect width="{size}" height="{size}" rx="{s.radius:.2f}" fill="url(#g)"/>') if tile else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size}" height="{size}">'
            f'<title>Dictator</title>{plate}<g fill="{INK}">'
            f'<path fill-rule="evenodd" d="{d(*s.outer)}{d(*s.inner)}"/>{bars}</g></svg>\n')


class LogoBadge(QWidget):
    """The logo as a fixed-size widget (Settings home, the first-run welcome page)."""

    def __init__(self, size: int, parent: QWidget | None = None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)

    def sizeHint(self) -> QSize:
        return QSize(self._size, self._size)

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        from . import theme
        paint(p, QRectF(self.rect()), monochrome=theme.current() is theme.MAC)
        p.end()
