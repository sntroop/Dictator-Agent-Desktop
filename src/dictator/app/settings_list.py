"""Compact settings rows with an inline action and a second line for context."""
from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import QAbstractItemView, QMenu, QPlainTextEdit, QStyle, QStyledItemDelegate, QTreeWidget

from . import icons, theme
from .i18n import tr
from .sheets import Sheet, sheet_host

SUBTITLE, BADGE, TONE, GLYPH, TRAILING = range(int(Qt.ItemDataRole.UserRole) + 1, int(Qt.ItemDataRole.UserRole) + 6)


def describe(item, *, subtitle="", badge="", tone="muted", glyph="", trailing=""):
    for role, value in ((SUBTITLE, subtitle), (BADGE, badge), (TONE, tone), (GLYPH, glyph), (TRAILING, trailing)):
        item.setData(0, role, value)
    item.setData(0, Qt.ItemDataRole.AccessibleDescriptionRole, " · ".join(filter(None, (subtitle, badge))))


class RowDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):  # noqa: N802
        lines = bool(index.data(SUBTITLE))
        return QSize(80, max(48 if lines else 38, option.fontMetrics.height() * (2 if lines else 1) + 12))

    def paint(self, painter, option, index):
        c = theme.current()
        rect = option.rect.adjusted(3, 0, -3, 0)
        painter.save()
        painter.setClipRect(rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        keyboard = self.parent().hasFocus() and self.parent().property("focusVisible")
        highlight = selected and (not self.parent().check_only or keyboard)
        if highlight or option.state & QStyle.StateFlag.State_MouseOver:
            painter.setBrush(QColor(c.accent_soft if highlight else c.hover))
            painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 9, 9)
        left, right, mid = rect.left() + 10, rect.right() - 10, rect.center().y()
        subtitle, badge = index.data(SUBTITLE), index.data(BADGE)
        glyph, trailing = index.data(GLYPH), index.data(TRAILING)
        tone = getattr(c, index.data(TONE) or "muted")
        if glyph:
            tile = QRect(left, mid - 14, 28, 28)
            painter.setBrush(QColor(c.input_bg))
            painter.drawRoundedRect(tile, 8, 8)
            icons.icon(glyph, c.accent, 17).paint(painter, tile.adjusted(5, 5, -5, -5))
            left += 38
        elif index.parent().isValid():
            left += 57
        if trailing:
            icons.icon(trailing, c.accent if trailing == "check" else c.muted, 16).paint(painter, QRect(right - 16, mid - 8, 16, 16))
            right -= 24
        if index.model().hasChildren(index):
            arrow = "down" if self.parent().isExpanded(index) else "chevron_right"
            icons.icon(arrow, c.muted, 13).paint(painter, QRect(left, mid - 7, 13, 14))
            left += 19
        title_font = QFont(option.font)
        title_font.setWeight(QFont.Weight.DemiBold if glyph else QFont.Weight.Normal)
        small = QFont(option.font)
        small.setPointSizeF(max(8.0, small.pointSizeF() - 1.0))
        sm = QFontMetrics(small)
        if badge:
            width = min(sm.horizontalAdvance(badge) + 16, max(0, (right - left) // 2))
            pill = QRect(right - width, mid - 11, width, 22)
            wash = QColor(tone)
            wash.setAlpha(32 if c.night else 24)
            painter.setBrush(wash)
            painter.drawRoundedRect(pill, 11, 11)
            painter.setPen(QColor(tone))
            painter.setFont(small)
            label = sm.elidedText(badge, Qt.TextElideMode.ElideRight, max(0, width - 10))
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
            right -= width + 8
        width = max(0, right - left)
        metrics = QFontMetrics(title_font)
        title = metrics.elidedText(str(index.data() or ""), Qt.TextElideMode.ElideRight, width)
        painter.setFont(title_font)
        painter.setPen(QColor(c.text))
        top = mid - (metrics.height() + sm.height()) // 2 if subtitle else mid - metrics.height() // 2
        painter.drawText(left, top + metrics.ascent(), title)
        if subtitle:
            painter.setFont(small)
            painter.setPen(QColor(c.muted))
            subtitle = sm.elidedText(subtitle, Qt.TextElideMode.ElideRight, width)
            painter.drawText(left, top + metrics.height() + sm.ascent(), subtitle)
        painter.restore()


class SettingsList(QTreeWidget):
    """One fluid column. Mouse, keyboard and the context key reach the same row actions."""

    actionRequested = Signal(object)

    def __init__(self, name, *, check_only=False):
        super().__init__()
        self.check_only = check_only
        self.setObjectName("SettingsList")
        self.setAccessibleName(name)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setAnimated(not theme.reduced_motion())
        self.setExpandsOnDoubleClick(False)
        self.setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setItemDelegate(RowDelegate(self))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_text = ""
        theme.on_change(self, lambda _: self.viewport().update())

    def set_empty_text(self, text):
        self.empty_text = text
        self.viewport().update()

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        if self.empty_text:
            painter = QPainter(self.viewport())
            painter.setPen(QColor(theme.current().muted))
            painter.drawText(self.viewport().rect().adjusted(10, 2, -10, -2),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty_text)

    def activate_row(self, item, *, action=False):
        if item.childCount() and not action:
            item.setExpanded(not item.isExpanded())
        else:
            self.actionRequested.emit(item)

    def mouseReleaseEvent(self, event):  # noqa: N802
        pos = event.position().toPoint()
        item = self.itemAt(pos)
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and item:
            self.activate_row(item, action=pos.x() >= self.visualItemRect(item).right() - 42)

    def keyPressEvent(self, event):  # noqa: N802
        item = self.currentItem()
        if item and (event.key() == Qt.Key.Key_Menu or
                     (event.key() == Qt.Key.Key_F10 and event.modifiers() & Qt.KeyboardModifier.ShiftModifier)):
            self.actionRequested.emit(item)
            return
        if item and event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return, Qt.Key.Key_Space):
            self.activate_row(item)
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        item = self.currentItem() if event.reason() == event.Reason.Keyboard else self.itemAt(event.pos())
        if item:
            self.actionRequested.emit(item)
            event.accept()

    def popup(self, item, menu: QMenu):
        rect = self.visualItemRect(item)
        x = max(0, rect.right() - menu.sizeHint().width())
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(self.viewport().mapToGlobal(QPoint(x, rect.bottom() + 1)))

    def show_detail(self, item):
        sheet = Sheet(sheet_host(self) or self.window(), item.text(0), width=470)
        body = QPlainTextEdit(item.toolTip(0), sheet)
        body.setReadOnly(True)
        body.setFixedHeight(min(220, max(84, sheet.host.height() // 3)))
        sheet.body.addWidget(body)
        sheet.button(tr("btn.close"), sheet.accept, primary=True)
        sheet.finished.connect(sheet.deleteLater)
        sheet.present()
