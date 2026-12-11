"""Motion for Qt menu surfaces. Input and focus stay with the real controls throughout."""
import math

from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QCursor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QGraphicsEffect, QWidget


def spring(t):
    """Position and speed of a critically damped entrance, normalised at the endpoints."""
    decay = math.exp(-7.5 * t)
    norm = 1 - 8.5 * math.exp(-7.5)
    return (1 - (1 + 7.5 * t) * decay) / norm, 56.25 * t * decay / norm


def spring_curve():
    # Build a Qt-owned spline. QVariantAnimation copies its easing curve.
    curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
    for i in range(4):
        start, end = i / 4, (i + 1) / 4
        position, speed = spring(start)
        target, end_speed = spring(end)
        curve.addCubicBezierSegment(QPointF(start + 1 / 12, position + speed / 12),
                                    QPointF(end - 1 / 12, target - end_speed / 12), QPointF(end, target))
    return curve


class MotionTexture:
    """A short directional exposure from one reduced-resolution sample, reused during the transition."""

    def __init__(self, horizontal=False):
        self.horizontal = horizontal
        self.key = None
        self.soft = QPixmap()

    def draw(self, painter, image, rect, amount, opacity=1.0):
        if rect.isEmpty() or image.isNull():
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        opacity *= painter.opacity()
        amount = min(1.0, max(0.0, amount))
        if amount > .04:
            key = image.cacheKey()
            if key != self.key:
                # Convolve along the travel axis once per source image; keep glyphs sharp across that axis.
                factor = min(1.0, math.sqrt(420_000 / max(1, image.width() * image.height())))
                base = image if factor == 1 else image.scaled(
                    max(1, round(image.width() * factor)), max(1, round(image.height() * factor)),
                    Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
                size = base.size()
                self.soft = QPixmap(size)
                self.soft.fill(Qt.GlobalColor.transparent)
                mix = QPainter(self.soft)
                mix.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
                radius = max(2, round(3 * image.devicePixelRatio() * factor))
                for step, weight in ((-1, .12), (-.5, .23), (0, .30), (.5, .23), (1, .12)):
                    shift = round(radius * step)
                    target = QRectF(shift if self.horizontal else 0, 0 if self.horizontal else shift,
                                    size.width(), size.height())
                    mix.setOpacity(weight)
                    mix.drawPixmap(target, base, QRectF(base.rect()))
                mix.end()
                self.key = key
            sharp_alpha = opacity * (1 - amount)
            painter.setOpacity(opacity * amount / max(.0001, 1 - sharp_alpha))
            painter.drawPixmap(rect, self.soft, QRectF(self.soft.rect()))
        if amount < .96:
            painter.setOpacity(opacity * (1 - amount) if amount > .04 else opacity)
            painter.drawPixmap(rect, image, QRectF(image.rect()))
        painter.restore()


class MenuEffect(QGraphicsEffect):
    def __init__(self, owner, *, popup=False, card=False):
        super().__init__(owner)
        self.texture = MotionTexture()
        self.progress = 0.0
        self.blur = 0.0
        self.card, self.popup = card, popup
        # A popup above its trigger unfolds upward; its input geometry remains fixed.
        self.direction = 1 if popup and QCursor.pos().y() > owner.frameGeometry().center().y() else -1

    def advance(self, t):
        self.progress, speed = spring(t)
        self.blur = min(1.0, speed * .34)
        self.update()

    def draw(self, painter):
        offset = QPoint()
        image = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates, offset, QGraphicsEffect.PixmapPadMode.NoPad)
        if image.isNull():
            return
        rect = QRectF(offset, image.deviceIndependentSize())
        remaining = 1 - self.progress
        inset = (.065 if self.card else .016) * remaining
        target = rect.adjusted(rect.width() * inset, rect.height() * inset, -rect.width() * inset, -rect.height() * inset)
        target.translate(0, self.direction * min(11, rect.height() * .07) * remaining)
        painter.save()
        if self.popup:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            clip = QPainterPath()
            clip.addRoundedRect(target, 12, 12)
            painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        self.texture.draw(painter, image, target, self.blur, min(1.0, self.progress * 1.3))
        painter.restore()


class SlideExposure(QGraphicsEffect):
    """Directional blur on a panel whose position is already animated by its layout."""

    def __init__(self, widget):
        super().__init__(widget)
        self.texture = MotionTexture(horizontal=True)
        self.strength = 0.0

    def advance(self, speed):
        self.strength = min(1.0, abs(speed) * .38)
        self.update()

    def draw(self, painter):
        offset = QPoint()
        image = self.sourcePixmap(Qt.CoordinateSystem.LogicalCoordinates, offset, QGraphicsEffect.PixmapPadMode.NoPad)
        self.texture.draw(painter, image, QRectF(offset, image.deviceIndependentSize()), self.strength)


class MenuExit(QWidget):
    """Finish an in-window dismissal without taking a popup grab or delaying the chosen command."""

    def __init__(self, host, rect, snapshot, direction):
        super().__init__(host)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setGeometry(rect)
        self.snapshot, self.direction = snapshot, direction
        self.texture = MotionTexture()
        self.clock = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=105)
        self.clock.valueChanged.connect(lambda _: self.update())
        self.clock.finished.connect(self.deleteLater)
        self.show()
        self.raise_()
        self.clock.start()

    def paintEvent(self, _event):  # noqa: N802
        t = self.clock.currentValue() or 0.0
        rect = QRectF(self.rect())
        shrink = .016 * t
        rect.adjust(rect.width() * shrink, rect.height() * shrink, -rect.width() * shrink, -rect.height() * shrink)
        rect.translate(0, self.direction * 5 * t)
        painter = QPainter(self)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 12, 12)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipPath(clip)
        self.texture.draw(painter, self.snapshot, rect, t * .8, (1 - t) ** 2)
