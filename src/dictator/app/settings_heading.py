"""Settings title and frosted navigation chrome. Only transparent glyph pixels take part in the motion blur."""
import math
from time import monotonic

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from . import icons, theme


class SettingsHeading(QWidget):
    def __init__(self, title, glyph):
        super().__init__()
        self.title, self.glyph, self.subtitle = title, glyph, ""
        self.setAccessibleName(title)
        self.progress = self.velocity = self.target = 0.0
        self.last_ms = 0
        self.texture = QPixmap()
        self.cache_key = None
        self.clock = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=580)
        self.clock.valueChanged.connect(self._advance)
        self.clock.finished.connect(self._settle)
        theme.on_change(self, lambda _: self.update())

    def set_subtitle(self, text):
        if text != self.subtitle:
            self.subtitle = text
            self.setAccessibleDescription(text)
            self.update()

    def follow(self, offset):
        target = max(0.0, min(1.0, offset / 64))
        if self.target == target:
            return
        self.target = target
        if not self.isVisible() or theme.reduced_motion():
            self.clock.stop()
            self.progress, self.velocity = target, 0.0
            self.update()
        elif self.clock.state() == self.clock.State.Stopped:
            self.last_ms = 0
            self.clock.start()

    def _advance(self, _tick):
        # A critically damped spring preserves velocity when new wheel/trackpad samples arrive.
        ms = self.clock.currentTime()
        dt = max(0, ms - self.last_ms) / 1000
        self.last_ms = ms
        delta = self.progress - self.target
        omega = 17.0
        rate = self.velocity + omega * delta
        decay = math.exp(-omega * dt)
        self.progress = self.target + (delta + rate * dt) * decay
        self.velocity = (self.velocity - omega * rate * dt) * decay
        if abs(self.progress - self.target) < .0005 and abs(self.velocity) < .01:
            self.progress, self.velocity = self.target, 0.0
            self.clock.stop()
        self.update()

    def _settle(self):
        if abs(self.progress - self.target) > .003 or abs(self.velocity) > .06:
            self.last_ms = 0
            self.clock.start()
        else:
            self.progress, self.velocity = self.target, 0.0
            self.update()

    def _surface(self):
        c = theme.current()
        dpr = self.devicePixelRatioF()
        key = (self.width(), dpr, c.text, self.font().family())
        if self.cache_key == key:
            return
        font = QFont(self.font())
        font.setPixelSize(18)
        font.setWeight(QFont.Weight.DemiBold)
        fm = QFontMetricsF(font)
        title = fm.elidedText(self.title, Qt.TextElideMode.ElideRight, max(1, self.width() - 38))
        width = math.ceil(32 + fm.horizontalAdvance(title))
        pm = QPixmap(math.ceil(width * dpr), math.ceil(26 * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(c.input_bg))
        p.drawRoundedRect(QRectF(0, 1, 23, 23), 7, 7)
        icons.paint(p, self.glyph, c.accent, QRectF(4, 5, 15, 15))
        p.setFont(font)
        p.setPen(QColor(c.text))
        p.drawText(QPointF(29, (26 - fm.height()) / 2 + fm.ascent()), title)
        p.end()
        self.texture, self.cache_key = pm, key

    def _geometry(self):
        self._surface()
        size = self.texture.deviceIndependentSize()
        center = self.parentWidget().width() / 2 - self.x()
        dest = max(2, min(self.width() - .75 * size.width(), center - .375 * size.width()))
        start_y = 0 if self.subtitle else (self.height() - size.height()) / 2
        return size.width(), size.height(), dest, start_y, (self.height() - .75 * size.height()) / 2

    @staticmethod
    def _rect(progress, width, height, dest, start_y, end_y):
        p = max(0.0, min(1.0, progress))
        scale = 1 - .25 * p
        y = start_y + (end_y - start_y) * p - 22 * math.sin(math.pi * p)
        return QRectF(4 + (dest - 4) * p, y, width * scale, height * scale)

    def title_rect(self, progress):
        return self._rect(progress, *self._geometry())

    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        geometry = self._geometry()
        rect = self._rect(self.progress, *geometry)
        source = QRectF(self.texture.rect())
        shutter = max(-.026, min(.026, self.velocity * .0045))
        if abs(shutter) * self.width() < .8 and rect.top() >= 0:
            p.drawPixmap(rect, self.texture, source)
        else:
            # Integrate a short exposure in premultiplied alpha. The window background never enters this layer.
            count = min(7, max(2, math.ceil(abs(shutter) * abs(geometry[2] - 4))))
            rects = [self._rect(self.progress + shutter * (2 * i / (count - 1) - 1), *geometry)
                     for i in range(count)]
            bounds = rects[0].united(rects[-1]).adjusted(-2, -2, 2, 2).toAlignedRect()
            dpr = self.devicePixelRatioF()
            layer = QPixmap(math.ceil(bounds.width() * dpr), math.ceil(bounds.height() * dpr))
            layer.setDevicePixelRatio(dpr)
            layer.fill(Qt.GlobalColor.transparent)
            brush = QPainter(layer)
            brush.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            brush.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            brush.translate(-bounds.x(), -bounds.y())
            brush.setOpacity(1 / len(rects))
            for sample in rects:
                brush.drawPixmap(sample, self.texture, source)
            if bounds.top() < 0:
                # Feather the moving glyphs as they pass the upper edge, including at the turn of the arc.
                feather = QLinearGradient(0, 0, 0, 9)
                feather.setColorAt(0, Qt.GlobalColor.transparent)
                feather.setColorAt(1, Qt.GlobalColor.black)
                brush.setOpacity(1)
                brush.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
                brush.fillRect(bounds, feather)
            brush.end()
            p.drawPixmap(bounds.topLeft(), layer)
        if self.subtitle and self.progress < .5:
            font = QFont(self.font())
            font.setPixelSize(12)
            p.setFont(font)
            p.setPen(QColor(theme.current().muted))
            p.setOpacity(max(0.0, 1 - 2 * self.progress))
            sub = p.fontMetrics().elidedText(self.subtitle, Qt.TextElideMode.ElideRight, max(0, self.width() - 8))
            p.drawText(QPointF(4, self.height() - 2 - self.progress * 32), sub)


class HeaderFrost(QWidget):
    """Sample just the scroll viewport underneath the bar. Fade the blur into the live page at its lower edge."""

    def __init__(self, bar, scroll):
        super().__init__(bar)
        self.bar, self.scroll = bar, scroll
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.image = QPixmap()
        self.sample = QPixmap()
        self.sample_rect = QRect()
        self.last_capture = 0.0
        self.timer = QTimer(self, singleShot=True, interval=0)
        self.timer.timeout.connect(self.capture)
        self.lower()
        theme.on_change(self, lambda _: self.schedule())

    def schedule(self, *, invalidate=True):
        if invalidate:
            self.sample_rect = QRect()
        if self.isVisible() and not self.timer.isActive():
            self.timer.start()

    def capture(self):
        if not self.isVisible() or self.width() < 2 or self.height() < 2:
            return
        # Neighbouring scroll positions share a low-resolution strip in content coordinates.
        # The moving text remains at native resolution on its own layer.
        content = self.scroll.widget()
        viewport = self.scroll.viewport()
        origin = content.mapFrom(viewport, viewport.rect().topLeft())
        area = QRect(origin.x(), origin.y(), min(self.width(), viewport.width()), self.height() + 12)
        now = monotonic()
        if not self.sample_rect.contains(area) or now - self.last_capture > .18:
            self.sample_rect = area.adjusted(0, -192, 0, 192).intersected(content.rect())
            if self.sample_rect.isEmpty():
                return
            crop = content.grab(self.sample_rect)
            if crop.isNull():
                self.sample_rect = QRect()
                return
            self.sample = crop.scaled(max(1, self.sample_rect.width() // 9),
                                      max(1, self.sample_rect.height() // 9), Qt.AspectRatioMode.IgnoreAspectRatio,
                                      Qt.TransformationMode.SmoothTransformation)
            self.sample.setDevicePixelRatio(1)
            self.last_capture = now
        sx = self.sample.width() / self.sample_rect.width()
        sy = self.sample.height() / self.sample_rect.height()
        source = QRectF((area.x() - self.sample_rect.x()) * sx, (area.y() - self.sample_rect.y()) * sy,
                        area.width() * sx, self.height() * sy)
        blurred = QPixmap(max(1, self.sample.width()), self.height())
        blurred.fill(Qt.GlobalColor.transparent)
        p = QPainter(blurred)
        p.fillRect(blurred.rect(), QColor(theme.current().page))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(QRectF(blurred.rect()), self.sample, source)
        tint = QColor(theme.current().page)
        tint.setAlpha(150)
        p.fillRect(blurred.rect(), tint)
        gradient = QLinearGradient(0, 0, 0, self.height())
        gradient.setColorAt(0, QColor(0, 0, 0, 250))
        gradient.setColorAt(.55, QColor(0, 0, 0, 232))
        gradient.setColorAt(1, QColor(0, 0, 0, 0))
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        p.fillRect(blurred.rect(), gradient)
        p.end()
        self.image = blurred
        self.update()

    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(self.rect(), self.image)
