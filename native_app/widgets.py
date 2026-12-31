from __future__ import annotations

import math
from typing import Callable, Iterable

from PyQt5.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QConicalGradient, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PyQt5.QtWidgets import (
    QApplication,
    QAbstractButton,
    QAbstractItemView,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QLayout,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QScroller,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from theme import T, button_style, css_color, font, SLIDER_H, SLIDER_V, slider_style, current_theme, original_theme, themed_stylesheet


def fmt_temp(value, default="--") -> str:
    try:
        return f"{float(value):.0f}°"
    except Exception:
        return default


def compact_name(name: str, max_len: int = 26) -> str:
    name = str(name or "").replace("_", " ").strip()
    if len(name) <= max_len:
        return name
    return name[: max_len - 1].rstrip() + "…"


def fit_dialog_to_available_screen(dialog: QDialog, margin: int = 0):
    screen = dialog.screen() or QApplication.primaryScreen()
    if not screen:
        return
    geo = screen.availableGeometry()
    margin = max(0, int(margin))
    dialog.resize(max(320, geo.width() - (margin * 2)), max(260, geo.height() - (margin * 2)))
    dialog.move(geo.x() + margin, geo.y() + margin)


def ambient_glass_background(width: int, height: int, primary=None, secondary=None,
                             *, strength: float = 1.0, phase: int = 0) -> QPixmap:
    """A cached, image-free ambient backdrop; no GPU blur or disk writes."""
    pixmap = QPixmap(max(1, width), max(1, height))
    pixmap.fill(T.BG)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    w, h = float(width), float(height)
    r = QRectF(0, 0, w, h)
    primary = QColor(primary) if primary is not None else QColor("#4d9e9b")
    secondary = QColor(secondary) if secondary is not None else QColor("#bf8c62")
    base = QLinearGradient(0, 0, w, h)
    base.setColorAt(0, QColor("#253137"))
    base.setColorAt(0.46, QColor("#152429"))
    base.setColorAt(1, QColor("#0b141a"))
    p.fillRect(r, base)
    # Soft pools of light evoke a warmly lit room, not a busy circuit grid.
    pulse = 0.90 + 0.10 * math.sin(phase * 0.18) if phase else 1.0
    for cx, cy, radius, color, opacity in (
        (0.13, 0.04, 0.67, secondary, 120),
        (0.49, 0.48, 0.72, primary, 153),
        (0.98, 0.84, 0.59, secondary, 112),
        (0.10, 1.02, 0.51, primary, 65),
    ):
        g = QRadialGradient(QPointF(w * cx, h * cy), max(w, h) * radius)
        g.setColorAt(0, QColor(color.red(), color.green(), color.blue(), min(255, int(opacity * strength * pulse))))
        g.setColorAt(0.45, QColor(color.red(), color.green(), color.blue(), min(255, int(opacity * strength * pulse * 0.42))))
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.fillRect(r, g)
    # Quiet curved reflections create the sense of a single glass surface.
    for offset, opacity in ((0.0, 21), (0.12, 10)):
        path = QPainterPath(QPointF(-w * 0.12, h * (0.28 + offset)))
        path.cubicTo(QPointF(w * 0.24, -h * 0.08), QPointF(w * 0.55, h * (0.96 + offset)), QPointF(w * 1.13, h * (0.46 + offset)))
        p.setPen(QPen(QColor(213, 242, 235, opacity), 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
    vignette = QRadialGradient(QPointF(w * 0.5, h * 0.45), max(w, h) * 0.72)
    vignette.setColorAt(0, QColor(0, 0, 0, 0))
    vignette.setColorAt(0.58, QColor(0, 0, 0, 0))
    vignette.setColorAt(1, QColor(0, 0, 0, 110))
    p.fillRect(r, vignette)
    p.end()
    return pixmap


class Background(QWidget):
    def paintEvent(self, event):
        key = (current_theme(), self.width(), self.height())
        if getattr(self, "_glass_background_size", None) != key:
            self._glass_background = self._render_original_background() if original_theme() else ambient_glass_background(self.width(), self.height())
            self._glass_background_size = key
        p = QPainter(self)
        p.drawPixmap(0, 0, self._glass_background)

    def _render_original_background(self):
        pixmap = QPixmap(max(1, self.width()), max(1, self.height()))
        pixmap.fill(T.BG)
        p = QPainter(pixmap)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        r = self.rect()
        p.fillRect(r, T.BG)

        g = QLinearGradient(0, 0, r.width(), r.height())
        g.setColorAt(0.0, QColor(23, 31, 44))
        g.setColorAt(0.55, QColor(15, 20, 34))
        g.setColorAt(1.0, QColor(6, 10, 22))
        p.fillRect(r, g)

        for x in range(0, r.width(), 72):
            p.setPen(QPen(QColor(255, 255, 255, 10), 1))
            p.drawLine(x, 0, x, r.height())
        for y in range(0, r.height(), 72):
            p.setPen(QPen(QColor(255, 255, 255, 8), 1))
            p.drawLine(0, y, r.width(), y)

        for cx, cy, col, rad in [
            (0.06, 0.18, QColor(65, 231, 255, 48), 240),
            (0.42, 0.54, QColor(71, 127, 255, 54), 330),
            (0.92, 0.18, QColor(173, 126, 255, 34), 300),
            (0.86, 0.78, QColor(54, 228, 178, 34), 260),
        ]:
            rg = QRadialGradient(QPointF(r.width() * cx, r.height() * cy), rad)
            rg.setColorAt(0.0, col)
            rg.setColorAt(0.45, QColor(col.red(), col.green(), col.blue(), max(0, col.alpha() // 3)))
            rg.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.fillRect(r, rg)

        p.end()
        return pixmap


def paint_glass(p: QPainter, rect: QRectF, radius: float, strong=False, dashed=False):
    """Layered translucent surface with directional rim light."""
    if rect.width() <= 2 or rect.height() <= 2:
        return
    p.save()
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
    gradient.setColorAt(0, QColor(150, 181, 185, 87 if strong else 61))
    gradient.setColorAt(0.42, QColor(50, 72, 76, 123 if strong else 70))
    gradient.setColorAt(1, QColor(12, 26, 31, 211 if strong else 158))
    p.fillPath(path, gradient)
    rim = QLinearGradient(rect.topLeft(), rect.bottomRight())
    rim.setColorAt(0, QColor(244, 255, 251, 125))
    rim.setColorAt(0.45, QColor(190, 221, 220, 43))
    rim.setColorAt(1, QColor(180, 213, 209, 85))
    pen = QPen(QBrush(rim), 1.25)
    if dashed:
        pen = QPen(T.BORDER_DASH, 1.4, Qt.DashLine)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    if not dashed and rect.width() > 10 and rect.height() > 10:
        inset = rect.adjusted(3, 3, -3, -3)
        p.setPen(QPen(QColor(255, 255, 255, 20), 1))
        p.drawRoundedRect(inset, max(2, radius - 3), max(2, radius - 3))
    p.restore()


class GlassPanel(QFrame):
    def __init__(self, parent=None, radius: int = 24, strong: bool = False, dashed: bool = False):
        super().__init__(parent)
        self.radius = radius
        self.strong = strong
        self.dashed = dashed
        self.setAttribute(Qt.WA_TranslucentBackground)

    def paintEvent(self, event):
        if original_theme():
            return GlassPanel._original_paintEvent(self, event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        paint_glass(p, QRectF(self.rect()).adjusted(1, 1, -1, -1), self.radius, self.strong, self.dashed)
        p.end()
        super().paintEvent(event)

    def _original_paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if self.strong:
            g.setColorAt(0.0, QColor(70, 83, 101, 208))
            g.setColorAt(1.0, QColor(23, 31, 48, 224))
        else:
            g.setColorAt(0.0, QColor(66, 79, 96, 128))
            g.setColorAt(1.0, QColor(18, 27, 45, 178))
        p.setBrush(QBrush(g))
        pen = QPen(T.BORDER_DASH if self.dashed else T.BORDER, 1.4)
        if self.dashed:
            pen.setStyle(Qt.DashLine)
        p.setPen(pen)
        p.drawRoundedRect(rect, self.radius, self.radius)
        p.end()
        super().paintEvent(event)


class RoundButton(QPushButton):
    """Standard button with touchscreen release tolerance.

    The control keeps its original visual size.  The small tolerance is used
    only when a touchscreen press begins inside the button and the synthesized
    mouse release lands a few pixels outside because of normal finger drift.
    """

    def __init__(self, text: str = "", active: bool = False, kind: str = "normal", min_h: int = 46, parent=None):
        super().__init__(text, parent)
        self._active = active
        self._kind = kind
        self._relaxed_press_active = False
        self._release_slop = 8
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(min_h)
        self.setFont(font(12))
        self.refresh()

    def setActive(self, active: bool):
        self._active = bool(active)
        self.refresh()

    def setKind(self, kind: str):
        self._kind = kind
        self.refresh()

    def refresh(self):
        self._round_theme_style = button_style(active=self._active, danger=self._kind == "danger", green=self._kind == "green", purple=self._kind == "purple")
        self.setStyleSheet(self._round_theme_style)

    def refresh_theme(self):
        if self.styleSheet() == getattr(self, "_round_theme_style", None):
            self.refresh()

    def mousePressEvent(self, event):
        self._relaxed_press_active = bool(
            self.isEnabled()
            and event.button() == Qt.LeftButton
            and self.rect().contains(event.pos())
        )
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        recover_touch_release = bool(
            self._relaxed_press_active
            and self.isEnabled()
            and event.button() == Qt.LeftButton
            and not self.rect().contains(event.pos())
            and QRectF(self.rect()).adjusted(
                -self._release_slop,
                -self._release_slop,
                self._release_slop,
                self._release_slop,
            ).contains(QPointF(event.pos()))
        )
        self._relaxed_press_active = False
        if recover_touch_release:
            self.setDown(False)
            self.click()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class KeypadButton(RoundButton):
    """Keypad button with lightweight touchscreen feedback.

    The former 180 ms QVariantAnimation generated repeated software-painted
    frames for every digit.  A single short feedback pulse gives the same
    confirmation without adding animation work to the input path.
    """

    def __init__(self, text: str = "", active: bool = False, kind: str = "normal", min_h: int = 46, parent=None):
        self._release_feedback = False
        super().__init__(text, active=active, kind=kind, min_h=min_h, parent=parent)
        self._release_feedback_timer = QTimer(self)
        self._release_feedback_timer.setSingleShot(True)
        self._release_feedback_timer.setInterval(90)
        self._release_feedback_timer.timeout.connect(self._clear_release_feedback)
        self.clicked.connect(self._show_release_feedback)
        self.refresh()

    def refresh(self):
        base = button_style(
            active=self._active,
            danger=self._kind == "danger",
            green=self._kind == "green",
            purple=self._kind == "purple",
        )
        if self._kind == "danger":
            down_bg = "qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #c96535, stop:1 #9d3843)"
            down_border = "rgba(255,231,208,0.96)"
            down_color = "#ffffff"
        elif self._active:
            down_bg = "qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #147a9b, stop:1 #2255a0)"
            down_border = "rgba(221,252,255,0.98)"
            down_color = "#ffffff"
        else:
            down_bg = "qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 rgba(39,54,72,0.98), stop:1 rgba(12,19,32,0.98))"
            down_border = "rgba(205,239,255,0.88)"
            down_color = "#ffffff"
        base += f"""
        QPushButton:pressed {{
            background:{down_bg};
            color:{down_color};
            border:3px solid {down_border};
            padding-top:13px;
            padding-bottom:5px;
        }}
        """
        self.setStyleSheet(base)

    def _clear_release_feedback(self):
        self._release_feedback = False
        self.update()

    def _show_release_feedback(self):
        self._release_feedback = True
        self._release_feedback_timer.start()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._release_feedback_timer.stop()
            self._clear_release_feedback()
        super().mousePressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._release_feedback:
            return
        if self._kind == "danger":
            accent = QColor(255, 166, 111)
        elif self._active:
            accent = QColor(85, 240, 255)
        else:
            accent = QColor(203, 231, 255)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2.5, 2.5, -2.5, -2.5)
        p.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 42))
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 220), 2.4))
        p.drawRoundedRect(rect, 19, 19)


class IconCircle(QAbstractButton):
    clickedValue = pyqtSignal(str)

    def __init__(self, text: str, value: str = "", diameter: int = 58, active: bool = False, parent=None):
        super().__init__(parent)
        self.text = text
        self.value = value or text
        self.active = active
        self._relaxed_press_active = False
        self._release_slop = 8
        self._press_feedback_active = False
        self._press_feedback_timer = QTimer(self)
        self._press_feedback_timer.setSingleShot(True)
        self._press_feedback_timer.setInterval(100)
        self._press_feedback_timer.timeout.connect(self._clear_press_feedback)
        self.clicked.connect(self._handle_clicked)
        self.setCursor(Qt.PointingHandCursor)
        # Keep the exact original visual and layout dimensions.
        self.setFixedSize(diameter, diameter)
        self.setFont(font(max(12, diameter // 3)))

    def _clear_press_feedback(self):
        self._press_feedback_active = False
        self.update()

    def _show_press_feedback(self):
        self._press_feedback_active = True
        self._press_feedback_timer.start()
        self.update()

    def _handle_clicked(self, checked: bool = False):
        self._show_press_feedback()
        self.clickedValue.emit(self.value)

    def paintEvent(self, event):
        if original_theme():
            return IconCircle._original_paintEvent(self, event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pressed = self.isDown() or self._press_feedback_active
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if pressed:
            rect = rect.adjusted(4, 5, -4, -3)
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if pressed:
            g.setColorAt(0, QColor(35, 54, 72, 215))
            g.setColorAt(1, QColor(12, 19, 31, 235))
            text = QColor(164, 223, 236, 205)
        elif self.active:
            g.setColorAt(0, QColor(190, 251, 232))
            g.setColorAt(1, QColor(74, 153, 144))
            text = QColor(9, 39, 39)
        else:
            g.setColorAt(0, QColor(166, 188, 192, 100))
            g.setColorAt(1, QColor(26, 44, 51, 200))
            text = T.TEXT
        p.setBrush(g)
        p.setPen(QPen(QColor(89, 183, 207, 82) if pressed else T.BORDER, 1.2))
        p.drawEllipse(rect)
        p.setPen(text)
        p.setFont(self.font())
        if self.value == "info":
            self._paint_update_symbol(p, rect, text)
        elif self.value == "page-config":
            self._paint_config_symbol(p, rect, text)
        elif self.value in {"previous", "next", "play_pause"}:
            # Draw transport symbols as vectors rather than emoji glyphs.
            p.setPen(Qt.NoPen)
            p.setBrush(text)
            d = rect.width() * 0.22
            cx, cy = rect.center().x(), rect.center().y()
            if self.value == "play_pause" and self.text not in {"▶", "►", "⏵"}:
                p.drawRoundedRect(QRectF(cx-d*0.62, cy-d, d*0.42, d*2), 2, 2)
                p.drawRoundedRect(QRectF(cx+d*0.20, cy-d, d*0.42, d*2), 2, 2)
            else:
                direction = -1 if self.value == "previous" else 1
                shifts = (0,) if self.value == "play_pause" else (-d*0.42, d*0.42)
                for shift in shifts:
                    x = cx + shift
                    triangle = QPainterPath(QPointF(x-direction*d*0.50, cy-d*0.72))
                    triangle.lineTo(QPointF(x+direction*d*0.65, cy))
                    triangle.lineTo(QPointF(x-direction*d*0.50, cy+d*0.72))
                    triangle.closeSubpath()
                    p.drawPath(triangle)
        else:
            p.drawText(rect, Qt.AlignCenter, self.text)

    def _original_paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pressed = self.isDown() or self._press_feedback_active
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if pressed:
            rect = rect.adjusted(4, 5, -4, -3)
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if pressed:
            g.setColorAt(0, QColor(35, 54, 72, 215))
            g.setColorAt(1, QColor(12, 19, 31, 235))
            text = QColor(164, 223, 236, 205)
        elif self.active:
            g.setColorAt(0, QColor(72, 225, 255))
            g.setColorAt(1, QColor(75, 142, 255))
            text = QColor(2, 15, 30)
        else:
            g.setColorAt(0, QColor(70, 80, 99, 180))
            g.setColorAt(1, QColor(25, 31, 46, 210))
            text = T.TEXT
        p.setBrush(g)
        p.setPen(QPen(QColor(89, 183, 207, 82) if pressed else T.BORDER, 1.2))
        p.drawEllipse(rect)
        p.setPen(text)
        p.setFont(self.font())
        if self.value == "info":
            self._paint_update_symbol(p, rect, text)
        elif self.value == "page-config":
            self._paint_config_symbol(p, rect, text)
        else:
            p.drawText(rect, Qt.AlignCenter, self.text)

    @staticmethod
    def _paint_config_symbol(p, rect, color):
        # Three adjustment sliders clearly distinguish page configuration
        # from the global thermostat settings gear.
        cx, cy = rect.center().x(), rect.center().y()
        d = rect.width() * .25
        p.setPen(QPen(color, max(1.5, d * .17), Qt.SolidLine, Qt.RoundCap))
        for i, offset in enumerate((-.35, .42, -.05)):
            y = cy + (i - 1) * d * .72
            x = cx + offset * d
            p.drawLine(QPointF(cx - d, y), QPointF(cx + d, y))
            p.setBrush(color)
            p.drawEllipse(QPointF(x, y), d * .20, d * .20)

    @staticmethod
    def _paint_update_symbol(p, rect, color):
        # Download/update arrow and tray, drawn identically in both themes.
        cx, cy = rect.center().x(), rect.center().y()
        d = rect.width() * .23
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(color, max(1.5, d * .21), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(cx, cy-d), QPointF(cx, cy+d*.18))
        p.drawLine(QPointF(cx-d*.52, cy-d*.33), QPointF(cx, cy+d*.18))
        p.drawLine(QPointF(cx+d*.52, cy-d*.33), QPointF(cx, cy+d*.18))
        tray = QPainterPath(QPointF(cx-d, cy+d*.15))
        tray.lineTo(QPointF(cx-d, cy+d*.8))
        tray.lineTo(QPointF(cx+d, cy+d*.8))
        tray.lineTo(QPointF(cx+d, cy+d*.15))
        p.drawPath(tray)

    def mousePressEvent(self, event):
        self._relaxed_press_active = bool(
            self.isEnabled()
            and event.button() == Qt.LeftButton
            and self.rect().contains(event.pos())
        )
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        recover_touch_release = bool(
            self._relaxed_press_active
            and self.isEnabled()
            and event.button() == Qt.LeftButton
            and not self.rect().contains(event.pos())
            and QRectF(self.rect()).adjusted(
                -self._release_slop,
                -self._release_slop,
                self._release_slop,
                self._release_slop,
            ).contains(QPointF(event.pos()))
        )
        self._relaxed_press_active = False
        if recover_touch_release:
            self.setDown(False)
            self.click()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class TopPill(QWidget):
    def __init__(self, big: str, small: str, active: bool = False, parent=None):
        super().__init__(parent)
        self.big = big
        self.small = small
        self.active = active
        self.setMinimumSize(88, 50)
        self.setMaximumHeight(52)

    def setValues(self, big: str, small: str):
        if self.big == big and self.small == small:
            return
        self.big = big
        self.small = small
        self.update()

    def paintEvent(self, event):
        if original_theme():
            return TopPill._original_paintEvent(self, event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if self.active:
            g.setColorAt(0, QColor(84, 129, 121, 164))
            g.setColorAt(1, QColor(20, 48, 51, 218))
            big_col = T.GLASS_ACCENT
        else:
            g.setColorAt(0, QColor(174, 191, 190, 90))
            g.setColorAt(1, QColor(32, 48, 53, 209))
            big_col = T.TEXT
        p.setBrush(g)
        p.setPen(QPen(T.BORDER, 1.2))
        p.drawRoundedRect(rect, 18, 18)
        p.setFont(font(16, QFont.Black))
        p.setPen(big_col)
        p.drawText(QRectF(rect.x(), rect.y() + 7, rect.width(), 22), Qt.AlignCenter, self.big)
        p.setFont(font(7, QFont.Black, 18))
        p.setPen(T.TEXT_DIM)
        p.drawText(QRectF(rect.x(), rect.y() + 31, rect.width(), 14), Qt.AlignCenter, self.small.upper())

    def _original_paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        g = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if self.active:
            g.setColorAt(0, QColor(67, 58, 100, 230))
            g.setColorAt(1, QColor(82, 66, 132, 220))
            big_col = T.CYAN
        else:
            g.setColorAt(0, QColor(68, 78, 96, 180))
            g.setColorAt(1, QColor(31, 37, 52, 210))
            big_col = T.TEXT
        p.setBrush(g)
        p.setPen(QPen(T.BORDER, 1.2))
        p.drawRoundedRect(rect, 18, 18)
        p.setFont(font(16, QFont.Black))
        p.setPen(big_col)
        p.drawText(QRectF(rect.x(), rect.y() + 7, rect.width(), 22), Qt.AlignCenter, self.big)
        p.setFont(font(7, QFont.Black, 18))
        p.setPen(T.TEXT_DIM)
        p.drawText(QRectF(rect.x(), rect.y() + 31, rect.width(), 14), Qt.AlignCenter, self.small.upper())


class SectionTitle(QLabel):
    def __init__(self, eyebrow: str, title: str, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.RichText)
        self.setMinimumHeight(82)
        self.set_theme_title(eyebrow, title)

    def set_theme_title(self, eyebrow: str, title: str):
        self._theme_title = (eyebrow.upper(), title)
        self.refresh_theme()

    def refresh_theme(self):
        eyebrow, title = self._theme_title
        if original_theme():
            self.setText(f"<span style='color:#46e8ff; letter-spacing:3px; font-size:10px; font-weight:900'>{eyebrow}</span><br><span style='font-size:38px; font-weight:1000; color:#ffffff'>{title}</span>")
        else:
            self.setText(f"<span style='color:#a9ebd9; letter-spacing:2px; font-size:11px; font-weight:700'>{eyebrow}</span><br><span style='font-size:34px; font-weight:700; color:#ffffff'>{title}</span>")


class HouseTile(RoundButton):
    """One touch target for the dial, panel name and network address."""
    def __init__(self, peer):
        super().__init__()
        self.name, self.address = peer["name"], peer["host"]
        self.setAccessibleName(f"{self.name} {self.address}")
        self.setFixedSize(218, 238)
        self.readings = None

    def set_readings(self, readings):
        if self.readings == readings:
            return
        self.readings = readings
        current, target = readings or (None, None)
        self.setAccessibleDescription(f"Current {fmt_temp(current)}, Set {fmt_temp(target)} Fahrenheit")
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        if self.isDown():
            p.translate(0, 3)
        surface = QRectF(3, 3, 212, 228)
        paint_glass(p, surface, 26, strong=True)
        accent = QColor("#53deff" if original_theme() else "#96f4da")
        if self.isDown() or self.hasFocus():
            p.setPen(QPen(accent, 2))
            p.drawRoundedRect(surface, 26, 26)
        p.save()
        p.translate(109, 66)
        lens = QRadialGradient(-12, -20, 78)
        lens.setColorAt(0, QColor("#355963"))
        lens.setColorAt(0.75, QColor("#102630"))
        lens.setColorAt(1, QColor("#071620"))
        p.setPen(QPen(QColor(214, 248, 245, 145), 2))
        p.setBrush(lens)
        p.drawEllipse(QPointF(), 46, 46)
        p.setBrush(Qt.NoBrush)
        arc = QRectF(-36, -36, 72, 72)
        p.setPen(QPen(QColor(154, 195, 208, 90), 4, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(arc, 225*16, -270*16)
        p.setPen(QPen(accent, 4, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(arc, 225*16, -180*16)
        p.setPen(QPen(QColor("#eefbff"), 3, Qt.SolidLine, Qt.RoundCap))
        tube = QPainterPath(QPointF(-5, 5))
        tube.lineTo(-5, -13)
        tube.cubicTo(-5, -20, 5, -20, 5, -13)
        tube.lineTo(5, 5)
        tube.cubicTo(17, 15, -17, 23, -5, 5)
        p.drawPath(tube)
        p.setPen(QPen(accent, 3, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(0, -5, 0, 11)
        p.setBrush(accent)
        p.drawEllipse(QPointF(0, 11), 2, 2)
        p.restore()
        p.setPen(QColor("#ffffff"))
        p.setFont(font(14, QFont.Bold))
        text = p.fontMetrics().elidedText(self.name, Qt.ElideRight, 194)
        p.drawText(QRectF(10, 119, 198, 30), Qt.AlignCenter, text)
        p.setPen(QColor("#d2e7ed"))
        p.setFont(font(11, QFont.DemiBold))
        p.drawText(QRectF(10, 145, 198, 24), Qt.AlignCenter, self.address)
        p.setPen(QPen(QColor(213, 243, 240, 55), 1))
        p.drawLine(20, 173, 198, 173)
        p.drawLine(109, 182, 109, 220)
        if self.readings == (None, None):
            p.setPen(QColor("#d2e7ed"))
            p.drawText(QRectF(6, 176, 206, 50), Qt.AlignCenter, "Unavailable")
            return
        current, target = self.readings or (None, None)
        for x, label, value, color in ((9, "Current", current, QColor("#ffffff")),
                                       (109, "Set", target, accent)):
            p.setPen(QColor("#d2e7ed"))
            p.setFont(font(10, QFont.DemiBold))
            p.drawText(QRectF(x, 177, 100, 20), Qt.AlignCenter, label)
            p.setPen(color)
            p.setFont(font(16, QFont.Bold))
            text = f"{float(value):.1f}".removesuffix(".0") + "°" if value is not None else "…"
            p.drawText(QRectF(x, 195, 100, 30), Qt.AlignCenter, text)


class GlassNavButton(RoundButton):
    """Keep the original QPushButton signals, release tolerance and lock path."""
    def refresh(self):
        if original_theme():
            self.setMinimumHeight(42)
            self.setStyleSheet(button_style(self._active))
        else:
            self.setMinimumHeight(58)
            self.setStyleSheet("QPushButton {background:transparent;border:0;padding:0;}")
        self.update()

    def refresh_theme(self):
        self.refresh()

    def setActive(self, active: bool):
        active = bool(active)
        if active == self._active:
            return
        self._active = active
        if original_theme():
            self.refresh()
        else:
            self.update()

    def paintEvent(self, event):
        if original_theme():
            return QPushButton.paintEvent(self, event)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        rect = QRectF(self.rect())
        active = self._active
        enabled = self.isEnabled()
        color = T.GLASS_ACCENT if active else T.TEXT_DIM
        if not enabled:
            color = QColor(157, 176, 179, 105)
        cx = rect.center().x()
        # Move the selected icon slightly upward into its raised glass alcove.
        dy = 2 if self.isDown() else 0
        y = (7 if active else 13) + dy
        if self.isDown() and enabled:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(208, 255, 238, 37))
            p.drawRoundedRect(rect.adjusted(7, 3, -7, -4), 23, 23)
        p.save()
        p.translate(cx - 12, y)
        p.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        name = self.text()
        def line(x1, y1, x2, y2):
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        if name == "Blinds":
            p.drawRoundedRect(QRectF(3, 3, 18, 18), 3, 3)
            for yy in (7, 11, 15):
                line(5, yy, 19, yy)
            line(17, 15, 17, 20)
        elif name == "Audio":
            path = QPainterPath(QPointF(3, 9))
            for x, yy in ((7, 9), (12, 4), (12, 20), (7, 15), (3, 15)):
                path.lineTo(x, yy)
            path.closeSubpath()
            p.drawPath(path)
            p.drawArc(QRectF(11, 7, 8, 10), -55 * 16, 110 * 16)
            p.drawArc(QRectF(10, 3, 13, 18), -52 * 16, 104 * 16)
        elif name == "Thermostat":
            path = QPainterPath(QPointF(9, 13))
            path.lineTo(9, 5)
            path.cubicTo(9, 1, 15, 1, 15, 5)
            path.lineTo(15, 13)
            path.cubicTo(22, 21, 2, 25, 9, 13)
            p.drawPath(path)
            line(12, 8, 12, 17)
            p.setBrush(color)
            p.drawEllipse(QPointF(12, 18), 2.5, 2.5)
        elif name == "Lights":
            path = QPainterPath(QPointF(8, 17))
            path.cubicTo(8, 14, 4, 12, 4, 8)
            path.cubicTo(4, 0, 20, 0, 20, 8)
            path.cubicTo(20, 12, 16, 14, 16, 17)
            path.closeSubpath()
            p.drawPath(path)
            line(8, 20, 16, 20)
            line(10, 23, 14, 23)
        elif name == "Camera":
            p.drawRoundedRect(QRectF(2, 6, 16, 13), 3, 3)
            p.drawEllipse(QPointF(10, 12.5), 3.5, 3.5)
            line(18, 10, 23, 7)
            line(23, 7, 23, 18)
            line(23, 18, 18, 15)
        elif name == "Apps":
            # Stacked rounded app cards with a small sparkle; visually distinct
            # from House's four-tile glyph while keeping the header's line style.
            back = QPainterPath(QPointF(5, 16))
            back.lineTo(3, 16)
            back.quadTo(1.5, 16, 1.5, 14.5)
            back.lineTo(1.5, 4.5)
            back.quadTo(1.5, 2.5, 3.5, 2.5)
            back.lineTo(15, 2.5)
            back.quadTo(17, 2.5, 17, 4.5)
            p.drawPath(back)
            p.drawRoundedRect(QRectF(6, 7, 16, 15), 3.5, 3.5)
            star = QPainterPath(QPointF(14, 10))
            star.quadTo(14.8, 14.1, 19, 14.5)
            star.quadTo(14.8, 15.1, 14, 19)
            star.quadTo(13.2, 15.1, 9, 14.5)
            star.quadTo(13.2, 14.1, 14, 10)
            p.setPen(Qt.NoPen)
            p.setBrush(color)
            p.drawPath(star)
        elif name == "House":
            for x, y in ((2, 4), (13, 4), (2, 15), (13, 15)):
                p.drawRoundedRect(QRectF(x, y, 8, 7), 2, 2)
        elif name == "Room":
            path = QPainterPath(QPointF(2, 11))
            path.lineTo(12, 2)
            path.lineTo(22, 11)
            p.drawPath(path)
            path = QPainterPath(QPointF(5, 10))
            for x, yy in ((5, 21), (19, 21), (19, 10)):
                path.lineTo(x, yy)
            p.drawPath(path)
            p.drawRoundedRect(QRectF(10, 14, 5, 7), 1, 1)
        p.restore()
        p.setFont(font(9, QFont.Bold if active else QFont.DemiBold))
        p.setPen(color)
        p.drawText(QRectF(2, y + 28, rect.width()-4, 20), Qt.AlignCenter, self.text())


class NavBar(QWidget):
    changed = pyqtSignal(str)

    def __init__(self, tabs: Iterable[str], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.tabs = list(tabs)
        self.buttons: dict[str, RoundButton] = {}
        self.active = self.tabs[0]
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 3, 10, 7)
        lay.setSpacing(0)
        self.setFixedHeight(70)
        for tab in self.tabs:
            b = GlassNavButton(tab, tab == self.active, min_h=58)
            b.clicked.connect(lambda checked=False, t=tab: self.setActive(t, emit=True))
            b.setMinimumWidth(102 if len(self.tabs) > 5 else 122)
            b.setAccessibleName(tab)
            b.setToolTip(tab)
            self.buttons[tab] = b
            lay.addWidget(b)
        self.refresh_theme()

    def refresh_theme(self):
        self.layout().setContentsMargins(0, 0, 0, 0) if original_theme() else self.layout().setContentsMargins(10, 3, 10, 7)
        self.layout().setSpacing(10 if original_theme() else 0)
        self.setFixedHeight(58 if original_theme() else 70)
        for button in self.buttons.values():
            button.refresh_theme()
        self.update()

    def setActive(self, tab: str, emit: bool = False):
        if tab not in self.buttons:
            return
        if self.active != tab:
            previous = self.active
            self.active = tab
            self.buttons[previous].setActive(False)
            self.buttons[tab].setActive(True)
            self.update()
        if emit:
            self.changed.emit(tab)

    def paintEvent(self, event):
        if original_theme():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        shell = QRectF(self.rect()).adjusted(2, 7, -2, -5)
        paint_glass(p, shell, shell.height() / 2, strong=True)
        btn = self.buttons.get(self.active)
        if btn is None:
            return
        # A soft luminous contour follows the selected tab. All painting is
        # decorative; the actual full-size touch buttons remain on top.
        x = float(btn.geometry().center().x())
        half = min(55.0, btn.width() * 0.44)
        left = max(shell.left() + 25, x - half - 17)
        right = min(shell.right() - 25, x + half + 17)
        bottom, peak = shell.bottom() - 2, shell.top() + 1
        # Follow the rounded end cap when the first or last visible
        # tab is selected, including Room when House is hidden.
        visible = [button for button in self.buttons.values() if not button.isHidden()]
        if not visible or btn.isHidden():
            return
        diameter = bottom - peak
        if btn is visible[0]:
            cap = QRectF(shell.left()+1, peak, diameter, diameter)
            left = cap.center().x()
            path = QPainterPath(QPointF(left, bottom))
            path.arcTo(cap, -90, -180)
        else:
            path = QPainterPath(QPointF(left, bottom))
            run = max(1.0, x - 20 - left)
            path.cubicTo(left + run*0.50, bottom, left + run*0.40, peak, x-20, peak)
        if btn is visible[-1]:
            cap = QRectF(shell.right()-1-diameter, peak, diameter, diameter)
            right = cap.center().x()
            path.lineTo(right, peak)
            path.arcTo(cap, 90, -180)
        else:
            path.lineTo(x+20, peak)
            run = max(1.0, right - x - 20)
            path.cubicTo(right - run*0.40, peak, right - run*0.50, bottom, right, bottom)
        shell_path = QPainterPath()
        shell_path.addRoundedRect(shell, shell.height()/2, shell.height()/2)
        p.setClipPath(shell_path)
        fill = QPainterPath(path)
        fill.closeSubpath()
        enabled = btn.isEnabled()
        tint = QLinearGradient(0, peak, 0, bottom)
        tint.setColorAt(0, QColor(161, 250, 223, 72 if enabled else 13))
        tint.setColorAt(0.50, QColor(100, 205, 185, 46 if enabled else 10))
        tint.setColorAt(1, QColor(41, 115, 109, 50 if enabled else 12))
        p.fillPath(fill, tint)
        p.setBrush(Qt.NoBrush)
        for width, alpha in ((11, 14), (6, 34), (2.2, 187)):
            p.setPen(QPen(QColor(149, 255, 220, alpha if enabled else alpha // 5), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path)
        edge = QLinearGradient(shell.left(), 0, shell.right(), 0)
        edge.setColorAt(0, QColor(152, 240, 218, 0))
        edge.setColorAt(0.2, QColor(152, 240, 218, 90 if enabled else 30))
        edge.setColorAt(0.8, QColor(152, 240, 218, 90 if enabled else 30))
        edge.setColorAt(1, QColor(152, 240, 218, 0))
        p.setPen(QPen(QBrush(edge), 1.4, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(shell.left()+25, bottom), QPointF(left, bottom))
        p.drawLine(QPointF(right, bottom), QPointF(shell.right()-25, bottom))


class GlassModeButton(RoundButton):
    """Text-only thermostat segment; the rail paints the shared active arch."""

    def refresh(self):
        # Retain the original QPushButton mechanics (including touch slop).
        # The transparent button is only responsible for its label and feedback.
        self.setProperty("quietSelected", self._active)
        if original_theme():
            self.setStyleSheet(button_style(self._active) + "QPushButton{border-radius:19px;padding:0;} QPushButton:pressed{padding:0;}")
        else:
            self.setStyleSheet("QPushButton{background:transparent;border:0;padding:0;}")
        self.update()
        if self.parentWidget() is not None:
            self.parentWidget().update()

    def refresh_theme(self):
        self.refresh()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.EnabledChange and self.parentWidget() is not None:
            self.parentWidget().update()

    def focusInEvent(self, event):
        self._keyboard_focus = event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason)
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event):
        self._keyboard_focus = False
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event):
        if original_theme():
            return QPushButton.paintEvent(self, event)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        rect = QRectF(self.rect())
        enabled = self.isEnabled()
        color = T.GLASS_ACCENT if self._active else T.TEXT_DIM
        if not enabled:
            color = QColor(161, 183, 184, 123)
        if enabled and self.isDown():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(190, 255, 237, 28))
            p.drawRoundedRect(rect.adjusted(5, 4, -5, -4), 15, 15)
        p.setFont(font(11, QFont.Bold if self._active else QFont.DemiBold))
        p.setPen(color)
        dy = (-3 if self._active else 2) + (1 if self.isDown() else 0)
        p.drawText(rect.translated(0, dy), Qt.AlignCenter, self.text())
        if enabled and self.hasFocus() and getattr(self, "_keyboard_focus", False):
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(T.TEXT, 1.1, Qt.DashLine))
            p.drawRoundedRect(rect.adjusted(4, 4, -4, -4), 13, 13)


class GlassModeRail(QWidget):
    """Quiet, compact version of the header's luminous selected-tab arch.

    The actual selected state is supplied by the thermostat screen, never by
    this decorative rail. No clicks, HVAC commands or timers live here.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.buttons = {}
        self.layout_bar = QHBoxLayout(self)
        self.layout_bar.setContentsMargins(13, 3, 13, 3)
        self.layout_bar.setSpacing(12 if original_theme() else 3)
        self.layout_bar.setSizeConstraint(QLayout.SetFixedSize)

    def add_mode(self, name: str, label: str, width: int):
        button = GlassModeButton(label, min_h=38, parent=self)
        button.setFixedSize(width, 38)
        button.setAccessibleName(label)
        self.buttons[name] = button
        self.layout_bar.addWidget(button)
        return button

    def refresh_theme(self):
        self.layout_bar.setSpacing(12 if original_theme() else 3)
        for button in self.buttons.values():
            button.refresh_theme()
        self.layout_bar.activate()
        self.updateGeometry()
        self.update()

    def active_button(self):
        return next((b for b in self.buttons.values() if b._active and not b.isHidden()), None)

    def paintEvent(self, event):
        if original_theme():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        shell = QRectF(self.rect()).adjusted(2.0, 2.5, -2.0, -2.5)
        paint_glass(p, shell, shell.height() / 2, strong=False)
        button = self.active_button()
        if button is None:
            return

        # Adapt the header contour to text-only segments and retain space at
        # the outer corners when Off or Arriving/Babysitter is selected.
        x = float(button.geometry().center().x())
        half_peak = min(29.0, button.width() * 0.29)
        shoulder = button.width() * 0.53 + 12.0
        left = max(shell.left() + 13.0, x - shoulder)
        right = min(shell.right() - 13.0, x + shoulder)
        bottom, peak = shell.bottom() - 2.0, shell.top() + 1.0
        left_run = x - half_peak - left
        right_run = right - x - half_peak
        path = QPainterPath(QPointF(left, bottom))
        path.cubicTo(QPointF(left + left_run * 0.55, bottom),
                     QPointF(left + left_run * 0.46, peak),
                     QPointF(x - half_peak, peak))
        path.lineTo(x + half_peak, peak)
        path.cubicTo(QPointF(right - right_run * 0.46, peak),
                     QPointF(right - right_run * 0.55, bottom),
                     QPointF(right, bottom))
        clip = QPainterPath()
        clip.addRoundedRect(shell, shell.height() / 2, shell.height() / 2)
        p.setClipPath(clip)
        enabled = button.isEnabled()
        fill = QPainterPath(path)
        fill.closeSubpath()
        tint = QLinearGradient(0.0, peak, 0.0, bottom)
        tint.setColorAt(0, QColor(161, 250, 223, 63 if enabled else 14))
        tint.setColorAt(0.50, QColor(100, 205, 185, 32 if enabled else 8))
        tint.setColorAt(1, QColor(41, 115, 109, 40 if enabled else 12))
        p.fillPath(fill, tint)
        p.setBrush(Qt.NoBrush)
        # The mode arch echoes the header, but with a narrower, quieter halo.
        for width, alpha in ((8.0, 12), (4.0, 28), (1.7, 176)):
            p.setPen(QPen(QColor(149, 255, 220, alpha if enabled else alpha // 4),
                          width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path)
        edge = QLinearGradient(shell.left(), 0.0, shell.right(), 0.0)
        edge.setColorAt(0, QColor(152, 240, 218, 0))
        edge.setColorAt(0.25, QColor(152, 240, 218, 74 if enabled else 24))
        edge.setColorAt(0.75, QColor(152, 240, 218, 74 if enabled else 24))
        edge.setColorAt(1, QColor(152, 240, 218, 0))
        p.setPen(QPen(QBrush(edge), 1.1, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(shell.left()+13, bottom), QPointF(left, bottom))
        p.drawLine(QPointF(right, bottom), QPointF(shell.right()-13, bottom))


class ThermostatDial(QWidget):
    targetChanged = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current = 71.0
        self.target = 73.0
        self.mode = "auto"
        self.active_mode = "cool"
        self.off_mode = False
        self.min_temp = 60.0
        self.max_temp = 80.0
        self.dragging = False
        self.setMinimumSize(360, 360)
        self.setMaximumSize(470, 470)
        self.setCursor(Qt.PointingHandCursor)

    def setData(self, current=None, target=None, mode=None, active_mode=None, limits=None):
        if current is not None:
            try: self.current = float(current)
            except Exception: pass
        if target is not None and not self.dragging:
            try: self.target = float(target)
            except Exception: pass
        if mode:
            self.mode = str(mode)
        if active_mode:
            self.active_mode = str(active_mode)
        self.off_mode = str(self.mode or "").strip().lower() == "off"
        self.setCursor(Qt.ArrowCursor if self.off_mode else Qt.PointingHandCursor)
        if isinstance(limits, dict):
            mode_key = str(self.mode or "auto").lower()
            active_key = str(self.active_mode or "").lower()
            range_key = active_key if mode_key == "auto" and active_key in {"cool", "heat"} else mode_key
            lim = limits.get(range_key) or limits.get(mode_key) or limits.get("auto") or {}
            try:
                self.min_temp = float(lim.get("min", 60))
                self.max_temp = float(lim.get("max", 80))
            except Exception:
                self.min_temp = 60.0
                self.max_temp = 80.0
            if self.max_temp <= self.min_temp:
                self.max_temp = self.min_temp + 1
            self.target = max(self.min_temp, min(self.max_temp, self.target))
        self.update()

    def sizeHint(self):
        return QSize(455, 455)

    def _angle_for_temp(self, temp: float) -> float:
        t = max(self.min_temp, min(self.max_temp, float(temp)))
        pct = (t - self.min_temp) / max(1, self.max_temp - self.min_temp)
        return 225 - (270 * pct)

    def _raw_angle_for_pos(self, pos) -> float:
        c = QPointF(self.width() / 2, self.height() / 2)
        dx = pos.x() - c.x()
        dy = pos.y() - c.y()
        return math.degrees(math.atan2(-dy, dx))

    def _is_lower_dead_gap_pos(self, pos) -> bool:
        # The visible temperature arc intentionally leaves a black inactive gap
        # between the low/high labels at the bottom of the dial. Earlier builds
        # still mapped touches in that gap to the minimum/maximum setpoint, so a
        # casual tap between the two labels would shove the setpoint to the
        # bottom of the scale. Treat that lower 90-degree gap as non-interactive.
        ang = self._raw_angle_for_pos(pos)
        return -135.0 < ang < -45.0

    def _can_adjust_from_pos(self, pos) -> bool:
        if self.off_mode:
            return False
        return not self._is_lower_dead_gap_pos(pos)

    def _temp_for_pos(self, pos) -> float:
        ang = self._raw_angle_for_pos(pos)
        # map 225 -> min, -45/315 -> max around the lower gap
        if ang < -45:
            ang += 360
        pct = (225 - ang) / 270
        pct = max(0, min(1, pct))
        return round(self.min_temp + pct * (self.max_temp - self.min_temp))

    @staticmethod
    def _glass_reflection(p: QPainter, lens: QRectF, tint: QColor, alpha: int):
        """Paint a soft, swept reflection across the top of a circular lens."""
        p.save()
        clip = QPainterPath()
        clip.addEllipse(lens)
        p.setClipPath(clip)
        x, y, w, h = lens.x(), lens.y(), lens.width(), lens.height()
        reflection = QPainterPath(QPointF(x, y))
        reflection.lineTo(x+w, y)
        reflection.lineTo(x+w, y+h*0.28)
        reflection.cubicTo(QPointF(x+w*0.73, y+h*0.49),
                           QPointF(x+w*0.24, y+h*0.41),
                           QPointF(x, y+h*0.63))
        reflection.closeSubpath()
        light = QLinearGradient(x+w*0.22, y, x+w*0.40, y+h*0.56)
        light.setColorAt(0, QColor(tint.red(), tint.green(), tint.blue(), alpha))
        light.setColorAt(0.42, QColor(tint.red(), tint.green(), tint.blue(), alpha // 3))
        light.setColorAt(1, QColor(tint.red(), tint.green(), tint.blue(), 0))
        p.fillPath(reflection, light)
        p.restore()

    def paintEvent(self, event):
        if original_theme():
            return ThermostatDial._original_paintEvent(self, event)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        side = min(self.width(), self.height()) - 12
        rect = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        center = rect.center()

        shadow = QRadialGradient(center, side * 0.54)
        shadow.setColorAt(0.0, QColor(0, 0, 0, 0))
        shadow.setColorAt(0.70, QColor(6, 16, 21, 135))
        shadow.setColorAt(1.00, QColor(0, 0, 0, 0))
        p.fillRect(self.rect(), shadow)

        outer = rect.adjusted(side * 0.035, side * 0.035, -side * 0.035, -side * 0.035)
        # Deep, almost-black glass with a narrow polished edge. The conical
        # specular reflections read as a glossy rim without washing out the face.
        rim = QConicalGradient(center, 124)
        for pos, color in (
            (0.00, "#c4e4e6"), (0.07, "#61949e"), (0.20, "#21343c"),
            (0.36, "#0b171f"), (0.52, "#688f96"), (0.59, "#25434c"),
            (0.77, "#101c25"), (0.91, "#40646b"), (1.00, "#c4e4e6"),
        ):
            rim.setColorAt(pos, QColor(color))
        face = QLinearGradient(outer.topLeft(), outer.bottomRight())
        face.setColorAt(0, QColor("#213943"))
        face.setColorAt(0.36, QColor("#111f2a"))
        face.setColorAt(0.70, QColor("#071119"))
        face.setColorAt(1, QColor("#040b12"))
        p.setBrush(face)
        p.setPen(QPen(QBrush(rim), side * 0.021))
        p.drawEllipse(outer)

        # A restrained curved reflection follows the upper glass face. This is
        # clipped before the tick marks are drawn, keeping all readings crisp.
        polished_face = outer.adjusted(5, 5, -5, -5)
        self._glass_reflection(p, polished_face, QColor(210, 248, 255), 43)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(191, 232, 235, 56), 1.0))
        p.drawEllipse(outer.adjusted(8, 8, -8, -8))
        specular = QLinearGradient(outer.topLeft(), outer.bottomRight())
        specular.setColorAt(0, QColor(242, 255, 255, 205))
        specular.setColorAt(0.24, QColor(190, 240, 241, 125))
        specular.setColorAt(0.58, QColor(190, 240, 241, 0))
        specular.setColorAt(1, QColor(190, 240, 241, 0))
        p.setPen(QPen(QBrush(specular), 1.8, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(outer.adjusted(4, 4, -4, -4), 48 * 16, 106 * 16)
        p.setPen(QPen(QColor(151, 207, 219, 56), 1.2, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(outer.adjusted(4, 4, -4, -4), 222 * 16, 98 * 16)

        tick_rect = rect.adjusted(side * 0.12, side * 0.12, -side * 0.12, -side * 0.12)
        c = tick_rect.center()
        radius_outer = tick_rect.width() / 2
        radius_inner = radius_outer - side * 0.08
        heat_active = (not self.off_mode) and str(self.active_mode or self.mode).lower() == "heat"
        heat_color = QColor(255, 72, 83)
        cool_color = T.CYAN
        neutral_color = QColor(182, 196, 218)
        active_color = neutral_color if self.off_mode else (heat_color if heat_active else cool_color)

        def pct_for_temp(temp: float) -> float:
            return max(0.0, min(1.0, (float(temp) - self.min_temp) / max(1.0, self.max_temp - self.min_temp)))

        current_pct = pct_for_temp(self.current)
        target_pct = pct_for_temp(self.target)
        band_low = min(current_pct, target_pct)
        band_high = max(current_pct, target_pct)
        has_gap = (not self.off_mode) and abs(current_pct - target_pct) > 0.015

        # Home Assistant-style progress:
        # - the full dial track stays neutral gray
        # - a faint heat/cool color runs only from the low end to the first existing marker
        # - the existing current-to-target band stays the stronger/darker color
        # Nothing after the second marker should get the faint active color.
        faint_band_high = band_low if has_gap else current_pct

        for i in range(91):
            pct = i / 90
            angle = math.radians(225 - pct * 270)
            is_major = i % 10 == 0
            is_mid = i % 5 == 0
            in_dark_band = (not self.off_mode) and band_low <= pct <= band_high and has_gap
            in_faint_band = (not self.off_mode) and pct <= faint_band_high + 1e-6 and not in_dark_band
            inner_offset = side * (0.105 if is_major else 0.087 if is_mid else 0.066)
            x1 = c.x() + math.cos(angle) * (radius_outer - inner_offset)
            y1 = c.y() - math.sin(angle) * (radius_outer - inner_offset)
            x2 = c.x() + math.cos(angle) * radius_outer
            y2 = c.y() - math.sin(angle) * radius_outer
            if in_dark_band:
                alpha = 230 if is_major else 205 if is_mid else 175
                col = QColor(active_color.red(), active_color.green(), active_color.blue(), alpha)
                width = 5 if is_major else 4 if is_mid else 3
            elif in_faint_band:
                alpha = 78 if is_major else 62 if is_mid else 46
                col = QColor(active_color.red(), active_color.green(), active_color.blue(), alpha)
                width = 5 if is_major else 4 if is_mid else 3
            else:
                col = QColor(191, 220, 226, 132 if is_major else 81 if is_mid else 47)
                width = 4 if is_major else 3 if is_mid else 2
            p.setPen(QPen(col, width, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        arc_rect = rect.adjusted(side * 0.165, side * 0.165, -side * 0.165, -side * 0.165)
        start_angle = int(225 * 16)
        span = int(-270 * 16)
        p.setPen(QPen(QColor(155, 186, 192, 60), side * 0.048, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(arc_rect, start_angle, span)
        target_ang = self._angle_for_temp(self.target)
        current_ang = self._angle_for_temp(self.current)

        def angle_for_pct(pct: float) -> float:
            pct = max(0.0, min(1.0, pct))
            return 225 - (270 * pct)

        # Faint mode-colored track from the low end only to the first marker.
        # This is intentionally not a full-scale color wash.
        if (not self.off_mode) and faint_band_high > 0.001:
            faint_end_ang = angle_for_pct(faint_band_high)
            faint_span = int((faint_end_ang - 225) * 16)
            p.setPen(QPen(QColor(active_color.red(), active_color.green(), active_color.blue(), 66), side * 0.052, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(arc_rect, int(225 * 16), faint_span)

        # Strong highlight only between the current and target markers.
        if has_gap:
            band_start_ang = angle_for_pct(band_low)
            band_end_ang = angle_for_pct(band_high)
            band_span = int((band_end_ang - band_start_ang) * 16)
            grad_pen = QPen(active_color, side * 0.052, Qt.SolidLine, Qt.RoundCap)
            p.setPen(grad_pen)
            p.drawArc(arc_rect, int(band_start_ang * 16), band_span)

        inner = rect.adjusted(side * 0.29, side * 0.29, -side * 0.29, -side * 0.29)
        # A richer dark lens keeps the large white temperature numerals clear
        # while retaining the existing cool/heat/off distinction.
        g = QLinearGradient(inner.topLeft(), inner.bottomRight())
        if self.off_mode:
            g.setColorAt(0, QColor("#31444d"))
            g.setColorAt(0.48, QColor("#14232d"))
            g.setColorAt(1, QColor("#09131d"))
        elif heat_active:
            # Crimson glass: saturated red through the shadows, instead of
            # the muted orange/brown tones of the previous heating lens.
            g.setColorAt(0, QColor("#b62630"))
            g.setColorAt(0.47, QColor("#780e20"))
            g.setColorAt(1, QColor("#360810"))
        else:
            g.setColorAt(0, QColor("#23516a"))
            g.setColorAt(0.47, QColor("#102c40"))
            g.setColorAt(1, QColor("#080f20"))
        accent = QColor(active_color.red(), active_color.green(), active_color.blue(), 195)
        lens_rim = QLinearGradient(inner.topLeft(), inner.bottomRight())
        lens_rim.setColorAt(0, QColor(236, 252, 255, 190))
        lens_rim.setColorAt(0.30, accent)
        lens_rim.setColorAt(0.70, QColor(active_color.red(), active_color.green(), active_color.blue(), 70))
        lens_rim.setColorAt(1, accent)
        p.setPen(QPen(QBrush(lens_rim), 1.8))
        p.setBrush(g)
        p.drawEllipse(inner)
        self._glass_reflection(p, inner.adjusted(2, 2, -2, -2), QColor(230, 248, 255), 48)
        p.setPen(QPen(QColor(255, 255, 255, 44), 1))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(inner.adjusted(4, 4, -4, -4))
        p.setPen(QPen(QColor(230, 249, 255, 145), 1.3, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(inner.adjusted(4, 4, -4, -4), 62 * 16, 62 * 16)

        p.setPen(T.TEXT)
        # The mode/equipment text is already shown above the dial, so keep the
        # center clean and make the current temperature the visual focus. Draw
        # the number and °F as one measured group so the unit never sits on top
        # of the last digit when the value gets wider.
        current_text = fmt_temp(self.current).replace("°", "")
        number_font = font(max(50, int(side * 0.162)), QFont.Black)
        unit_font = font(max(16, int(side * 0.039)), QFont.Black)
        number_rect = QRectF(inner.x(), inner.y() + inner.height() * 0.22, inner.width(), inner.height() * 0.44)

        p.setFont(number_font)
        number_w = p.fontMetrics().horizontalAdvance(current_text)
        p.setFont(unit_font)
        unit_w = p.fontMetrics().horizontalAdvance("°F")
        unit_gap = max(10, int(side * 0.026))
        group_w = number_w + unit_gap + unit_w
        number_left = inner.center().x() - group_w / 2

        p.setFont(number_font)
        p.drawText(QRectF(number_left, number_rect.y(), number_w, number_rect.height()), Qt.AlignRight | Qt.AlignVCenter, current_text)
        p.setFont(unit_font)
        p.drawText(QRectF(number_left + number_w + unit_gap, inner.y() + inner.height() * 0.315, max(52, unit_w + 10), 36), Qt.AlignLeft | Qt.AlignVCenter, "°F")

        if not self.off_mode:
            set_rect = QRectF(inner.x(), inner.y() + inner.height() * 0.66, inner.width(), 34)
            p.setFont(font(12, QFont.Black))
            p.setPen(QColor(224, 241, 255))
            p.drawText(set_rect, Qt.AlignCenter, f"Set Temp  {fmt_temp(self.target)}")

        for label, temp in ([] if self.off_mode else [(str(int(self.min_temp)), self.min_temp), (str(int(self.max_temp)), self.max_temp)]):
            ang = math.radians(self._angle_for_temp(temp))
            rr = arc_rect.width() / 2 + 10
            x = c.x() + math.cos(ang) * rr
            y = c.y() - math.sin(ang) * rr
            tag = QRectF(x - 22, y - 13, 44, 26)
            p.setBrush(QColor(2, 4, 8, 210))
            p.setPen(QPen(QColor(255,255,255,35),1))
            p.drawRoundedRect(tag, 13, 13)
            p.setFont(font(10, QFont.Black))
            p.setPen(T.TEXT_DIM)
            p.drawText(tag, Qt.AlignCenter, label + "°")

        rr = arc_rect.width() / 2

        # Current room temperature marker.
        current_ang_rad = math.radians(current_ang)
        current_knob = QPointF(c.x() + math.cos(current_ang_rad) * rr, c.y() - math.sin(current_ang_rad) * rr)
        p.setBrush(QColor(active_color.red(), active_color.green(), active_color.blue(), 120 if self.off_mode else 145))
        p.setPen(QPen(QColor(255, 255, 255, 120), 2))
        p.drawEllipse(current_knob, 8, 8)

        # Target setpoint marker.
        if not self.off_mode:
            ang = math.radians(target_ang)
            knob = QPointF(c.x() + math.cos(ang) * rr, c.y() - math.sin(ang) * rr)
            knob_glass = QLinearGradient(knob.x()-7, knob.y()-12, knob.x()+7, knob.y()+12)
            knob_glass.setColorAt(0, QColor("#ffffff"))
            knob_glass.setColorAt(0.45, QColor("#e8fbff"))
            knob_glass.setColorAt(1, QColor("#a8c9d6"))
            p.setBrush(knob_glass)
            p.setPen(QPen(QColor(active_color.red(), active_color.green(), active_color.blue(), 225), 3))
            p.drawEllipse(knob, 12, 12)
            if self.dragging:
                self._draw_drag_bubble(p, c, rr, side, active_color)

    def _original_paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        side = min(self.width(), self.height()) - 12
        rect = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        center = rect.center()

        shadow = QRadialGradient(center, side * 0.54)
        shadow.setColorAt(0.70, QColor(70, 120, 255, 54))
        shadow.setColorAt(1.00, QColor(0, 0, 0, 0))
        p.fillRect(self.rect(), shadow)

        p.setBrush(QColor(4, 6, 11))
        p.setPen(QPen(QColor(24, 31, 42), side * 0.045))
        p.drawEllipse(rect.adjusted(side * 0.04, side * 0.04, -side * 0.04, -side * 0.04))

        tick_rect = rect.adjusted(side * 0.12, side * 0.12, -side * 0.12, -side * 0.12)
        c = tick_rect.center()
        radius_outer = tick_rect.width() / 2
        radius_inner = radius_outer - side * 0.08
        heat_active = (not self.off_mode) and str(self.active_mode or self.mode).lower() == "heat"
        heat_color = QColor(255, 72, 83)
        cool_color = T.CYAN
        neutral_color = QColor(182, 196, 218)
        active_color = neutral_color if self.off_mode else (heat_color if heat_active else cool_color)

        def pct_for_temp(temp: float) -> float:
            return max(0.0, min(1.0, (float(temp) - self.min_temp) / max(1.0, self.max_temp - self.min_temp)))

        current_pct = pct_for_temp(self.current)
        target_pct = pct_for_temp(self.target)
        band_low = min(current_pct, target_pct)
        band_high = max(current_pct, target_pct)
        has_gap = (not self.off_mode) and abs(current_pct - target_pct) > 0.015

        # Home Assistant-style progress:
        # - the full dial track stays neutral gray
        # - a faint heat/cool color runs only from the low end to the first existing marker
        # - the existing current-to-target band stays the stronger/darker color
        # Nothing after the second marker should get the faint active color.
        faint_band_high = band_low if has_gap else current_pct

        for i in range(91):
            pct = i / 90
            angle = math.radians(225 - pct * 270)
            is_major = i % 10 == 0
            is_mid = i % 5 == 0
            in_dark_band = (not self.off_mode) and band_low <= pct <= band_high and has_gap
            in_faint_band = (not self.off_mode) and pct <= faint_band_high + 1e-6 and not in_dark_band
            inner_offset = side * (0.105 if is_major else 0.087 if is_mid else 0.066)
            x1 = c.x() + math.cos(angle) * (radius_outer - inner_offset)
            y1 = c.y() - math.sin(angle) * (radius_outer - inner_offset)
            x2 = c.x() + math.cos(angle) * radius_outer
            y2 = c.y() - math.sin(angle) * radius_outer
            if in_dark_band:
                alpha = 230 if is_major else 205 if is_mid else 175
                col = QColor(active_color.red(), active_color.green(), active_color.blue(), alpha)
                width = 5 if is_major else 4 if is_mid else 3
            elif in_faint_band:
                alpha = 78 if is_major else 62 if is_mid else 46
                col = QColor(active_color.red(), active_color.green(), active_color.blue(), alpha)
                width = 5 if is_major else 4 if is_mid else 3
            else:
                col = QColor(112, 118, 126, 58 if is_major else 40 if is_mid else 26)
                width = 4 if is_major else 3 if is_mid else 2
            p.setPen(QPen(col, width, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        arc_rect = rect.adjusted(side * 0.165, side * 0.165, -side * 0.165, -side * 0.165)
        start_angle = int(225 * 16)
        span = int(-270 * 16)
        p.setPen(QPen(QColor(106, 112, 120, 36), side * 0.065, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(arc_rect, start_angle, span)
        target_ang = self._angle_for_temp(self.target)
        current_ang = self._angle_for_temp(self.current)

        def angle_for_pct(pct: float) -> float:
            pct = max(0.0, min(1.0, pct))
            return 225 - (270 * pct)

        # Faint mode-colored track from the low end only to the first marker.
        # This is intentionally not a full-scale color wash.
        if (not self.off_mode) and faint_band_high > 0.001:
            faint_end_ang = angle_for_pct(faint_band_high)
            faint_span = int((faint_end_ang - 225) * 16)
            p.setPen(QPen(QColor(active_color.red(), active_color.green(), active_color.blue(), 66), side * 0.07, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(arc_rect, int(225 * 16), faint_span)

        # Strong highlight only between the current and target markers.
        if has_gap:
            band_start_ang = angle_for_pct(band_low)
            band_end_ang = angle_for_pct(band_high)
            band_span = int((band_end_ang - band_start_ang) * 16)
            grad_pen = QPen(active_color, side * 0.07, Qt.SolidLine, Qt.RoundCap)
            p.setPen(grad_pen)
            p.drawArc(arc_rect, int(band_start_ang * 16), band_span)

        inner = rect.adjusted(side * 0.29, side * 0.29, -side * 0.29, -side * 0.29)
        g = QRadialGradient(inner.center(), inner.width() / 2)
        if self.off_mode:
            g.setColorAt(0, QColor(48, 58, 72))
            g.setColorAt(0.58, QColor(30, 38, 50))
            g.setColorAt(1, QColor(12, 16, 24))
        elif heat_active:
            g.setColorAt(0, QColor(255, 95, 92))
            g.setColorAt(0.58, QColor(232, 55, 70))
            g.setColorAt(1, QColor(126, 26, 44))
        else:
            g.setColorAt(0, QColor(70, 225, 255))
            g.setColorAt(1, QColor(58, 108, 255))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawEllipse(inner)

        p.setPen(T.TEXT)
        # The mode/equipment text is already shown above the dial, so keep the
        # center clean and make the current temperature the visual focus. Draw
        # the number and °F as one measured group so the unit never sits on top
        # of the last digit when the value gets wider.
        current_text = fmt_temp(self.current).replace("°", "")
        number_font = font(max(50, int(side * 0.162)), QFont.Black)
        unit_font = font(max(16, int(side * 0.039)), QFont.Black)
        number_rect = QRectF(inner.x(), inner.y() + inner.height() * 0.22, inner.width(), inner.height() * 0.44)

        p.setFont(number_font)
        number_w = p.fontMetrics().horizontalAdvance(current_text)
        p.setFont(unit_font)
        unit_w = p.fontMetrics().horizontalAdvance("°F")
        unit_gap = max(10, int(side * 0.026))
        group_w = number_w + unit_gap + unit_w
        number_left = inner.center().x() - group_w / 2

        p.setFont(number_font)
        p.drawText(QRectF(number_left, number_rect.y(), number_w, number_rect.height()), Qt.AlignRight | Qt.AlignVCenter, current_text)
        p.setFont(unit_font)
        p.drawText(QRectF(number_left + number_w + unit_gap, inner.y() + inner.height() * 0.315, max(52, unit_w + 10), 36), Qt.AlignLeft | Qt.AlignVCenter, "°F")

        if not self.off_mode:
            set_rect = QRectF(inner.x(), inner.y() + inner.height() * 0.66, inner.width(), 34)
            p.setFont(font(12, QFont.Black))
            p.setPen(QColor(224, 241, 255))
            p.drawText(set_rect, Qt.AlignCenter, f"Set Temp  {fmt_temp(self.target)}")

        for label, temp in ([] if self.off_mode else [(str(int(self.min_temp)), self.min_temp), (str(int(self.max_temp)), self.max_temp)]):
            ang = math.radians(self._angle_for_temp(temp))
            rr = arc_rect.width() / 2 + 10
            x = c.x() + math.cos(ang) * rr
            y = c.y() - math.sin(ang) * rr
            tag = QRectF(x - 22, y - 13, 44, 26)
            p.setBrush(QColor(2, 4, 8, 210))
            p.setPen(QPen(QColor(255,255,255,35),1))
            p.drawRoundedRect(tag, 13, 13)
            p.setFont(font(10, QFont.Black))
            p.setPen(T.TEXT_DIM)
            p.drawText(tag, Qt.AlignCenter, label + "°")

        rr = arc_rect.width() / 2

        # Current room temperature marker.
        current_ang_rad = math.radians(current_ang)
        current_knob = QPointF(c.x() + math.cos(current_ang_rad) * rr, c.y() - math.sin(current_ang_rad) * rr)
        p.setBrush(QColor(active_color.red(), active_color.green(), active_color.blue(), 120 if self.off_mode else 145))
        p.setPen(QPen(QColor(255, 255, 255, 120), 2))
        p.drawEllipse(current_knob, 8, 8)

        # Target setpoint marker.
        if not self.off_mode:
            ang = math.radians(target_ang)
            knob = QPointF(c.x() + math.cos(ang) * rr, c.y() - math.sin(ang) * rr)
            p.setBrush(T.TEXT)
            p.setPen(QPen(QColor(active_color.red(), active_color.green(), active_color.blue(), 170), 3))
            p.drawEllipse(knob, 12, 12)
            if self.dragging:
                self._draw_drag_bubble(p, c, rr, side, active_color)

    def mousePressEvent(self, event):
        if not self._can_adjust_from_pos(event.pos()):
            self.dragging = False
            event.accept()
            return
        self.dragging = True
        self.target = self._temp_for_pos(event.pos())
        self.update()

    def mouseMoveEvent(self, event):
        if self.off_mode:
            return
        if self.dragging and self._can_adjust_from_pos(event.pos()):
            self.target = self._temp_for_pos(event.pos())
            self.update()

    def _draw_drag_bubble(self, p: QPainter, center: QPointF, arc_radius: float, side: float, active_color: QColor):
        """Draw a large live setpoint badge just outside the dial while dragging.

        The user's finger is usually on the arc/knob, so the center setpoint text
        can be covered.  This badge rides the same temperature angle as the knob
        but is pulled outward and clamped inside the widget so it remains visible
        on the 10-inch touchscreen.
        """
        target_ang_rad = math.radians(self._angle_for_temp(self.target))
        knob = QPointF(
            center.x() + math.cos(target_ang_rad) * arc_radius,
            center.y() - math.sin(target_ang_rad) * arc_radius,
        )
        bubble_w = max(92.0, side * 0.225)
        bubble_h = max(54.0, side * 0.132)
        lift = max(42.0, side * 0.105)
        bubble_center = QPointF(
            center.x() + math.cos(target_ang_rad) * (arc_radius + lift),
            center.y() - math.sin(target_ang_rad) * (arc_radius + lift),
        )

        margin = 8.0
        bubble_center.setX(max(margin + bubble_w / 2, min(self.width() - margin - bubble_w / 2, bubble_center.x())))
        bubble_center.setY(max(margin + bubble_h / 2, min(self.height() - margin - bubble_h / 2, bubble_center.y())))
        bubble = QRectF(
            bubble_center.x() - bubble_w / 2,
            bubble_center.y() - bubble_h / 2,
            bubble_w,
            bubble_h,
        )

        glow = QRadialGradient(bubble.center(), max(bubble_w, bubble_h) * 0.78)
        glow.setColorAt(0.0, QColor(active_color.red(), active_color.green(), active_color.blue(), 115))
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(self.rect(), glow)

        # Small connector makes it clear which point on the curve is being set.
        p.setPen(QPen(QColor(active_color.red(), active_color.green(), active_color.blue(), 125), max(2, int(side * 0.008)), Qt.SolidLine, Qt.RoundCap))
        p.drawLine(knob, bubble_center)

        bg = QLinearGradient(bubble.topLeft(), bubble.bottomRight())
        bg.setColorAt(0.0, QColor(255, 255, 255, 244))
        bg.setColorAt(1.0, QColor(210, 232, 255, 232))
        p.setBrush(bg)
        p.setPen(QPen(QColor(active_color.red(), active_color.green(), active_color.blue(), 210), max(2, int(side * 0.007))))
        p.drawRoundedRect(bubble, bubble_h / 2, bubble_h / 2)

        p.setFont(font(max(24, int(side * 0.073)), QFont.Black))
        p.setPen(QColor(8, 18, 32))
        p.drawText(bubble, Qt.AlignCenter, fmt_temp(self.target))

    def mouseReleaseEvent(self, event):
        if self.off_mode:
            return
        if self.dragging:
            self.dragging = False
            if self._can_adjust_from_pos(event.pos()):
                self.target = self._temp_for_pos(event.pos())
            self.targetChanged.emit(self.target)
            self.update()


DEVICE_ASSIGN_HOLD_MS = 2000


class HoldCard(GlassPanel):
    clicked = pyqtSignal()
    held = pyqtSignal()

    def __init__(self, parent=None, hold_ms: int = DEVICE_ASSIGN_HOLD_MS, dashed: bool = False):
        super().__init__(parent, radius=24, dashed=dashed)
        self.setCursor(Qt.PointingHandCursor)
        self._held_fired = False
        self._press_started_inside = False
        self._release_slop = 10
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(hold_ms)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._fire_hold)

    def _fire_hold(self):
        self._held_fired = True
        if not getattr(self, "hold_on_release", False):
            self.held.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._held_fired = False
            self._press_started_inside = self.rect().contains(event.pos())
            self._timer.start()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._timer.isActive() and not self.rect().contains(event.pos()):
            self._timer.stop()
            self._press_started_inside = False
            self._held_fired = True  # cancel the tap too
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._timer.isActive():
            self._timer.stop()
        inside_or_touch_slop = bool(
            self.rect().contains(event.pos())
            or (
                self._press_started_inside
                and QRectF(self.rect()).adjusted(
                    -self._release_slop,
                    -self._release_slop,
                    self._release_slop,
                    self._release_slop,
                ).contains(QPointF(event.pos()))
            )
        )
        if (getattr(self, "hold_on_release", False) and event.button() == Qt.LeftButton
                and self._held_fired and self._press_started_inside and inside_or_touch_slop):
            QTimer.singleShot(0, self.held.emit)
        if event.button() == Qt.LeftButton and not self._held_fired and inside_or_touch_slop:
            # The whole card is the tap target.  RoomControlCard uses this signal
            # for its on/off action; long-press remains reserved for assignment.
            self.clicked.emit()
        self._press_started_inside = False
        super().mouseReleaseEvent(event)


class RoomControlCard(HoldCard):
    def __init__(self, control: dict, parent=None):
        super().__init__(parent, dashed=not bool(control.get("haEntityId")))
        self.control = control
        self.setToolTip("Hold 2 seconds to assign or reassign this entry")
        # The Room page is designed for a 6 x 3 grid on the 10.1" panel.
        # Keep cards compact enough to avoid overlap while still scaling up
        # when the window has more space.
        self.setMinimumSize(132, 142)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def setControl(self, control: dict):
        self.control = control
        self.dashed = not bool(control.get("haEntityId"))
        self.update()

    def _icon_kind(self) -> str:
        entity_id = str(self.control.get("haEntityId") or "").lower()
        domain = str(self.control.get("domain") or (entity_id.split(".", 1)[0] if "." in entity_id else "switch")).lower()
        icon = str(self.control.get("icon") or "").lower()
        device_class = str(self.control.get("deviceClass") or self.control.get("device_class") or "").lower()
        name = str(self.control.get("haName") or self.control.get("name") or entity_id).lower()
        hay = " ".join([icon, device_class, domain, name, entity_id])
        if not self.control.get("haEntityId"):
            return "assign"
        if domain == "lock" or "lock" in hay:
            return "lock"
        if domain == "cover" or any(x in hay for x in ("blind", "shade", "shutter", "garage", "curtain", "door")):
            return "cover"
        if domain == "fan" or "fan" in hay:
            return "fan"
        if domain == "light" or any(x in hay for x in ("light", "lamp", "bulb", "sconce")):
            return "light"
        if any(x in hay for x in ("tv", "television", "projector", "display", "screen")):
            return "screen"
        if any(x in hay for x in ("outlet", "plug", "socket")):
            return "outlet"
        if domain in {"button", "input_button", "scene", "script"}:
            return "button"
        return "switch"

    def _draw_room_icon(self, p: QPainter, rect: QRectF, kind: str, active: bool, assigned: bool):
        fg = T.GREEN if active else (T.CYAN if not assigned else QColor(210, 232, 240, 170))
        p.setPen(QPen(fg, max(2.0, rect.width() * 0.045), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        cx, cy = rect.center().x(), rect.center().y()
        w, h = rect.width(), rect.height()

        if kind == "assign":
            p.drawLine(QPointF(cx - w * 0.18, cy), QPointF(cx + w * 0.18, cy))
            p.drawLine(QPointF(cx, cy - h * 0.18), QPointF(cx, cy + h * 0.18))
            return

        if kind == "light":
            p.drawEllipse(QRectF(cx - w * 0.19, cy - h * 0.25, w * 0.38, h * 0.38))
            p.drawLine(QPointF(cx - w * 0.10, cy + h * 0.03), QPointF(cx + w * 0.10, cy + h * 0.03))
            p.drawLine(QPointF(cx - w * 0.08, cy + h * 0.14), QPointF(cx + w * 0.08, cy + h * 0.14))
            p.drawLine(QPointF(cx - w * 0.05, cy + h * 0.24), QPointF(cx + w * 0.05, cy + h * 0.24))
            return

        if kind == "fan":
            p.drawEllipse(QRectF(cx - 3, cy - 3, 6, 6))
            for angle in (90, 210, 330):
                a = math.radians(angle)
                bx, by = math.cos(a), math.sin(a)
                path = QPainterPath(QPointF(cx + bx * w * 0.07, cy + by * h * 0.07))
                path.quadTo(QPointF(cx + bx * w * 0.29 - by * w * 0.08, cy + by * h * 0.29 + bx * h * 0.08),
                            QPointF(cx + bx * w * 0.35, cy + by * h * 0.35))
                p.drawPath(path)
            return

        if kind == "lock":
            unlocked = str(self.control.get("state") or "").lower() in {"unlocked", "open"}
            if unlocked:
                p.drawArc(QRectF(cx - w * 0.30, cy - h * 0.36, w * 0.34, h * 0.34), 25 * 16, 155 * 16)
            else:
                p.drawArc(QRectF(cx - w * 0.22, cy - h * 0.36, w * 0.44, h * 0.40), 0, 180 * 16)
            body = QRectF(cx - w * 0.28, cy - h * 0.06, w * 0.56, h * 0.38)
            p.setBrush(QColor(fg.red(), fg.green(), fg.blue(), 30))
            p.drawRoundedRect(body, 7, 7)
            p.setBrush(fg)
            p.setPen(Qt.NoPen)
            p.drawEllipse(QRectF(cx - 2.4, cy + h * 0.08, 4.8, 4.8))
            return

        if kind == "cover":
            frame = QRectF(cx - w * 0.30, cy - h * 0.31, w * 0.60, h * 0.60)
            p.drawRoundedRect(frame, 4, 4)
            for y in (0.18, 0.02, -0.14):
                p.drawLine(QPointF(frame.left() + 4, cy + h * y), QPointF(frame.right() - 4, cy + h * y))
            return

        if kind == "screen":
            body = QRectF(cx - w * 0.32, cy - h * 0.24, w * 0.64, h * 0.42)
            p.drawRoundedRect(body, 5, 5)
            p.drawLine(QPointF(cx - w * 0.10, cy + h * 0.28), QPointF(cx + w * 0.10, cy + h * 0.28))
            p.drawLine(QPointF(cx, cy + h * 0.18), QPointF(cx, cy + h * 0.28))
            return

        if kind == "outlet":
            p.drawEllipse(QRectF(cx - w * 0.24, cy - h * 0.28, w * 0.48, h * 0.56))
            p.drawLine(QPointF(cx - w * 0.08, cy - h * 0.07), QPointF(cx - w * 0.08, cy + h * 0.08))
            p.drawLine(QPointF(cx + w * 0.08, cy - h * 0.07), QPointF(cx + w * 0.08, cy + h * 0.08))
            return

        if kind == "button":
            path = QPainterPath(QPointF(cx - w * 0.16, cy - h * 0.22))
            path.lineTo(QPointF(cx - w * 0.16, cy + h * 0.22))
            path.lineTo(QPointF(cx + w * 0.20, cy))
            path.closeSubpath()
            p.setBrush(QColor(fg.red(), fg.green(), fg.blue(), 35))
            p.drawPath(path)
            return

        # Default modern power/switch glyph.
        p.drawArc(QRectF(cx - w * 0.26, cy - h * 0.21, w * 0.52, h * 0.52), 35 * 16, 290 * 16)
        p.drawLine(QPointF(cx, cy - h * 0.31), QPointF(cx, cy - h * 0.04))

    def _code_protected(self) -> bool:
        if not str(self.control.get("accessCode") or "").strip():
            return False
        required = self.control.get("codeRequiredStates")
        if isinstance(required, dict):
            return any(bool(value) for value in required.values())
        if isinstance(required, (list, tuple, set)):
            return bool(required)
        return True

    def paintEvent(self, event):
        if original_theme():
            return RoomControlCard._original_paintEvent(self, event)
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        r = QRectF(self.rect())
        active = bool(self.control.get("on"))
        assigned = bool(self.control.get("haEntityId"))
        protected = self._code_protected()

        if assigned and not active:
            # Off devices should be obvious at a glance without overpowering the
            # room UI.  Use a soft red wash/border while preserving the glass card.
            off_glow = QLinearGradient(r.topLeft(), r.bottomRight())
            off_glow.setColorAt(0, QColor(255, 92, 92, 42))
            off_glow.setColorAt(1, QColor(185, 42, 62, 24))
            p.setBrush(off_glow)
            p.setPen(QPen(QColor(255, 118, 118, 105), 1.8))
            p.drawRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), self.radius, self.radius)

        if active:
            glow = QRadialGradient(QPointF(r.width()*0.28, r.height()*0.28), r.width()*0.58)
            glow.setColorAt(0, QColor(84, 255, 197, 95))
            glow.setColorAt(1, QColor(0,0,0,0))
            surface = QPainterPath()
            surface.addRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), self.radius, self.radius)
            p.fillPath(surface, glow)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(139, 255, 220, 145), 1.7))
            p.drawPath(surface)

        pad = max(10, min(18, int(r.width() * 0.10)))
        icon_size = max(42, min(62, int(r.height() * 0.38)))

        # icon glass square
        icon = QRectF(pad, 12, icon_size, icon_size)
        g = QLinearGradient(icon.topLeft(), icon.bottomRight())
        g.setColorAt(0, QColor(98, 140, 152, 94))
        g.setColorAt(1, QColor(42, 54, 71, 170))
        p.setBrush(g)
        p.setPen(QPen(QColor(89, 229, 249, 66), 1.2))
        p.drawRoundedRect(icon, 14, 14)
        self._draw_room_icon(p, icon.adjusted(7, 7, -7, -7), self._icon_kind(), active, assigned)

        badge_w = max(42, min(54, int(r.width() * 0.36)))
        badge = QRectF(r.width()-badge_w-pad, 18, badge_w, 24)
        if assigned and not active:
            p.setBrush(QColor(255, 105, 105, 78))
        else:
            p.setBrush(QColor(93, 255, 206, 90 if active else 45))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(badge, 14, 14)
        p.setFont(font(7, QFont.Black, 10))
        p.setPen(T.TEXT if active else (QColor(255, 205, 205) if assigned else T.TEXT_DIM))
        p.drawText(badge, Qt.AlignCenter, "ON" if active else "OFF" if assigned else "ASSIGN")

        name = self.control.get("haName") or self.control.get("name") or "Unassigned"
        words = str(name).replace("-", "-").split()
        lines = []
        cur = ""
        for w in words:
            if len(cur + " " + w) > 16 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = (cur + " " + w).strip()
        if cur:
            lines.append(cur)
        lines = lines[:2]
        p.setFont(font(max(10, min(14, int(r.width() * 0.085))), QFont.Black))
        p.setPen(T.TEXT if assigned else T.TEXT_DIM)
        p.drawText(QRectF(pad, r.height()-64, r.width()-(pad*2), 38), Qt.AlignLeft | Qt.AlignVCenter, "\n".join(lines))
        p.setFont(font(6, QFont.Black, 10))
        p.setPen(T.TEXT_MUTED)
        domain_text = (self.control.get("domain") or "switch").upper() if assigned else "UNASSIGNED"
        if protected:
            domain_text = f"{domain_text}  •  CODE"
        p.drawText(QRectF(pad, r.height()-24, r.width()-(pad*2), 14), Qt.AlignLeft, domain_text)
        p.setPen(QPen(QColor(188, 221, 219, 40), 1))
        p.drawLine(pad, int(r.height()-8), int(r.width()-pad), int(r.height()-8))

    def _original_paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        r = QRectF(self.rect())
        active = bool(self.control.get("on"))
        assigned = bool(self.control.get("haEntityId"))
        protected = self._code_protected()

        if assigned and not active:
            # Off devices should be obvious at a glance without overpowering the
            # room UI.  Use a soft red wash/border while preserving the glass card.
            off_glow = QLinearGradient(r.topLeft(), r.bottomRight())
            off_glow.setColorAt(0, QColor(255, 92, 92, 42))
            off_glow.setColorAt(1, QColor(185, 42, 62, 24))
            p.setBrush(off_glow)
            p.setPen(QPen(QColor(255, 118, 118, 105), 1.8))
            p.drawRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), self.radius, self.radius)

        if active:
            glow = QRadialGradient(QPointF(r.width()*0.28, r.height()*0.28), r.width()*0.58)
            glow.setColorAt(0, QColor(84, 255, 197, 95))
            glow.setColorAt(1, QColor(0,0,0,0))
            p.fillRect(self.rect(), glow)
            p.setPen(QPen(QColor(86, 255, 206, 120), 2))
            p.drawRoundedRect(r.adjusted(1.5,1.5,-1.5,-1.5), self.radius, self.radius)

        pad = max(10, min(18, int(r.width() * 0.10)))
        icon_size = max(42, min(62, int(r.height() * 0.38)))

        # icon glass square
        icon = QRectF(pad, 12, icon_size, icon_size)
        g = QLinearGradient(icon.topLeft(), icon.bottomRight())
        g.setColorAt(0, QColor(98, 140, 152, 94))
        g.setColorAt(1, QColor(42, 54, 71, 170))
        p.setBrush(g)
        p.setPen(QPen(QColor(89, 229, 249, 66), 1.2))
        p.drawRoundedRect(icon, 14, 14)
        self._draw_room_icon(p, icon.adjusted(7, 7, -7, -7), self._icon_kind(), active, assigned)

        badge_w = max(42, min(54, int(r.width() * 0.36)))
        badge = QRectF(r.width()-badge_w-pad, 18, badge_w, 24)
        if assigned and not active:
            p.setBrush(QColor(255, 105, 105, 78))
        else:
            p.setBrush(QColor(93, 255, 206, 90 if active else 45))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(badge, 14, 14)
        p.setFont(font(7, QFont.Black, 10))
        p.setPen(T.TEXT if active else (QColor(255, 205, 205) if assigned else T.TEXT_DIM))
        p.drawText(badge, Qt.AlignCenter, "ON" if active else "OFF" if assigned else "ASSIGN")

        name = self.control.get("haName") or self.control.get("name") or "Unassigned"
        words = str(name).replace("-", "-").split()
        lines = []
        cur = ""
        for w in words:
            if len(cur + " " + w) > 16 and cur:
                lines.append(cur)
                cur = w
            else:
                cur = (cur + " " + w).strip()
        if cur:
            lines.append(cur)
        lines = lines[:2]
        p.setFont(font(max(10, min(14, int(r.width() * 0.085))), QFont.Black))
        p.setPen(T.TEXT if assigned else T.TEXT_DIM)
        p.drawText(QRectF(pad, r.height()-64, r.width()-(pad*2), 38), Qt.AlignLeft | Qt.AlignVCenter, "\n".join(lines))
        p.setFont(font(6, QFont.Black, 10))
        p.setPen(T.TEXT_MUTED)
        domain_text = (self.control.get("domain") or "switch").upper() if assigned else "UNASSIGNED"
        if protected:
            domain_text = f"{domain_text}  •  CODE"
        p.drawText(QRectF(pad, r.height()-24, r.width()-(pad*2), 14), Qt.AlignLeft, domain_text)
        p.setPen(QPen(QColor(160, 180, 210, 42), 2))
        p.drawLine(pad, int(r.height()-8), int(r.width()-pad), int(r.height()-8))


class LightCard(HoldCard):
    brightnessChanged = pyqtSignal(dict, int)
    powerClicked = pyqtSignal(dict)
    colorRequested = pyqtSignal(dict)

    def __init__(self, light: dict, parent=None):
        super().__init__(parent, dashed=not bool(light.get("haEntityId")))
        self.light = light
        # Six cards have to fit across the 10.1" panel. Keep the card narrow,
        # then spend the vertical room on the brightness slider.
        self.setMinimumSize(118, 340)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.slider = QSlider(Qt.Vertical, self)
        self.slider.setRange(0, 100)
        self.slider.setValue(int(light.get("brightness") or 0))
        themed_stylesheet(self.slider, slider_style("vertical", 16, 38, 12, theme="glassy"), slider_style("vertical", 16, 38, 12, theme="original"))
        self.slider.sliderReleased.connect(self._release)
        self.slider.valueChanged.connect(self._value_changed)
        self.slider.installEventFilter(self)
        self.slider.setCursor(Qt.PointingHandCursor)
        self._slider_dragging = False

        self._power_pressed = False
        self._power_held = False
        self._power_timer = QTimer(self)
        self._power_timer.setSingleShot(True)
        # Make the RGB long-press feel responsive on the touch panel while
        # still leaving normal quick taps available for simple on/off toggles.
        self._power_timer.setInterval(260)
        self._power_timer.timeout.connect(self._fire_power_hold)
        self.setToolTip("Hold the light name or card for 2 seconds to assign. Hold an assigned RGB power icon for color.")

    def _power_rect(self) -> QRectF:
        w = float(self.width())
        return QRectF(w / 2.0 - 36.0, 62.0, 72.0, 56.0)

    def _power_hit_rect(self) -> QRectF:
        return self._power_rect().adjusted(-30.0, -24.0, 30.0, 24.0)

    def _slider_value_from_pos(self, pos) -> int:
        y = max(0.0, min(float(self.slider.height() - 1), float(pos.y())))
        span = max(1.0, float(self.slider.height() - 1))
        pct = 1.0 - (y / span)
        raw = self.slider.minimum() + pct * (self.slider.maximum() - self.slider.minimum())
        return int(max(self.slider.minimum(), min(self.slider.maximum(), round(raw))))

    def _set_slider_from_pos(self, pos):
        self.slider.setValue(self._slider_value_from_pos(pos))

    def eventFilter(self, obj, event):
        if obj is self.slider:
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self._slider_dragging = True
                self.slider.setSliderDown(True)
                self._set_slider_from_pos(event.pos())
                event.accept()
                return True
            if event.type() == QEvent.MouseMove and self._slider_dragging:
                self._set_slider_from_pos(event.pos())
                event.accept()
                return True
            if event.type() == QEvent.MouseButtonRelease and self._slider_dragging:
                self._set_slider_from_pos(event.pos())
                self._slider_dragging = False
                self._release()
                self.slider.setSliderDown(False)
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        supports_brightness = self.light.get("brightnessSupported") is not False
        self.slider.setVisible(supports_brightness)
        if supports_brightness:
            top = 128 if self.height() >= 320 else 118
            # Leave just enough room for the percent/brightness labels; the light
            # page now stretches the card rows, so this gives the slider more throw.
            bottom = 60
            self.slider.setGeometry(int(self.width() / 2 - 21), top, 42, max(78, self.height() - top - bottom))

    def isSliderActive(self) -> bool:
        return bool(self.slider.isSliderDown() or self._slider_dragging)

    def setLight(self, light: dict, preserve_slider: bool = False):
        self.light = light
        self.dashed = not bool(light.get("haEntityId"))
        supports_brightness = light.get("brightnessSupported") is not False
        self.slider.setVisible(supports_brightness)
        val = int(light.get("brightness") or (100 if light.get("on") else 0))
        if not preserve_slider and not self.slider.isSliderDown():
            # External HA updates should not be interpreted as user input.
            was_blocked = self.slider.blockSignals(True)
            self.slider.setValue(val)
            self.slider.blockSignals(was_blocked)
        self.update()

    def _value_changed(self, value: int):
        self.update()
        # While the user is actively sliding, emit live previews so the light can
        # follow the finger. Programmatic setLight() updates are signal-blocked.
        if self.light.get("brightnessSupported") is not False and self.slider.isSliderDown():
            self.brightnessChanged.emit(self.light, int(value))

    def _release(self):
        if self.light.get("brightnessSupported") is not False:
            self.brightnessChanged.emit(self.light, int(self.slider.value()))

    def _fire_power_hold(self):
        self._power_held = True
        self._power_pressed = False
        if not self.light.get("haEntityId") or not self.light.get("colorSupported"):
            self.held.emit()
        else:
            self.colorRequested.emit(self.light)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._power_hit_rect().contains(QPointF(event.pos())):
            self._power_pressed = True
            self._power_held = False
            self._power_timer.setTimerType(Qt.PreciseTimer)
            self._power_timer.setInterval(260 if self.light.get("haEntityId") and self.light.get("colorSupported") else DEVICE_ASSIGN_HOLD_MS)
            self._power_timer.start()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._power_pressed:
            if self._power_timer.isActive():
                self._power_timer.stop()
            pressed_inside = self._power_hit_rect().contains(QPointF(event.pos()))
            was_held = self._power_held
            self._power_pressed = False
            self._power_held = False
            if pressed_inside and not was_held:
                # Only the dedicated top plate toggles the light.
                self.powerClicked.emit(self.light)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        if original_theme():
            return LightCard._original_paintEvent(self, event)
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        r = QRectF(self.rect())
        name = self.light.get("haName") or self.light.get("name") or "Light"
        assigned = bool(self.light.get("haEntityId"))
        supports_brightness = self.light.get("brightnessSupported") is not False
        bright = int(self.slider.value()) if supports_brightness else (100 if self.light.get("on") else 0)
        # Power state comes from Home Assistant state, not from brightness.  A
        # switch-like light can be ON without exposing any brightness attribute.
        on = bool(self.light.get("on", bright > 0))
        color = QColor(str(self.light.get("color") or "#ffd76f"))
        if not color.isValid():
            color = T.YELLOW
        if on:
            glow = QRadialGradient(QPointF(r.width()*0.50, r.height()*0.50), r.width()*0.70)
            glow.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 94))
            glow.setColorAt(1, QColor(0,0,0,0))
            surface = QPainterPath()
            surface.addRoundedRect(r.adjusted(1.5, 1.5, -1.5, -1.5), self.radius, self.radius)
            p.fillPath(surface, glow)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(color.red(), color.green(), color.blue(), 135), 1.5))
            p.drawPath(surface)

        # Name area. Keep it compact so the power button and slider get the room.
        p.setFont(font(max(10, min(13, int(r.width() * 0.095))), QFont.Black))
        p.setPen(T.TEXT if assigned else T.TEXT_DIM)
        lines = []
        cur = ""
        for w in str(name).replace("-", "-").split():
            if len((cur + " " + w).strip()) > 13 and cur:
                lines.append(cur); cur = w
            else:
                cur = (cur + " " + w).strip()
        if cur: lines.append(cur)
        p.drawText(QRectF(12, 13, r.width()-24, 48), Qt.AlignLeft | Qt.AlignTop, "\n".join(lines[:2]))

        # Dedicated on/off plate. Tapping toggles. Holding opens RGB color picker.
        plate = self._power_rect()
        pg = QLinearGradient(plate.topLeft(), plate.bottomRight())
        if on:
            pg.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 220))
            pg.setColorAt(1, QColor(30, 44, 70, 220))
        else:
            pg.setColorAt(0, QColor(85, 100, 122, 150))
            pg.setColorAt(1, QColor(32, 41, 60, 210))
        p.setBrush(pg)
        p.setPen(QPen(QColor(255,255,255,90 if on else 42), 1.3))
        p.drawRoundedRect(plate, 17, 17)
        p.setFont(font(17, QFont.Black))
        p.setPen(T.TEXT if on else QColor(170, 188, 208, 160))
        p.drawText(plate.adjusted(0, -6, 0, -4), Qt.AlignCenter, "⏻" if assigned else "+")
        p.setFont(font(7, QFont.Black, 12))
        p.setPen(T.TEXT if on else T.TEXT_DIM)
        p.drawText(plate.adjusted(0, 24, 0, -3), Qt.AlignCenter, "ON" if on else "OFF" if assigned else "ASSIGN")
        if self.light.get("colorSupported"):
            p.setBrush(color)
            p.setPen(QPen(QColor(255,255,255,150), 1))
            p.drawEllipse(QPointF(plate.right()-7, plate.bottom()-7), 7, 7)

        p.setFont(font(18, QFont.Black))
        p.setPen(T.TEXT if on else T.TEXT_DIM)
        if supports_brightness:
            p.drawText(QRectF(0, r.height()-55, r.width(), 23), Qt.AlignCenter, f"{bright}%")
            p.setFont(font(7, QFont.Black, 16))
            p.setPen(T.TEXT_DIM)
            p.drawText(QRectF(0, r.height()-33, r.width(), 18), Qt.AlignCenter, "BRIGHTNESS")
        else:
            p.drawText(QRectF(0, r.height()-55, r.width(), 23), Qt.AlignCenter, "ON" if on else "OFF")
            p.setFont(font(7, QFont.Black, 16))
            p.setPen(T.TEXT_DIM)
            p.drawText(QRectF(0, r.height()-33, r.width(), 18), Qt.AlignCenter, "POWER ONLY")

    def _original_paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        r = QRectF(self.rect())
        name = self.light.get("haName") or self.light.get("name") or "Light"
        assigned = bool(self.light.get("haEntityId"))
        supports_brightness = self.light.get("brightnessSupported") is not False
        bright = int(self.slider.value()) if supports_brightness else (100 if self.light.get("on") else 0)
        # Power state comes from Home Assistant state, not from brightness.  A
        # switch-like light can be ON without exposing any brightness attribute.
        on = bool(self.light.get("on", bright > 0))
        color = QColor(str(self.light.get("color") or "#ffd76f"))
        if not color.isValid():
            color = T.YELLOW
        if on:
            glow = QRadialGradient(QPointF(r.width()*0.50, r.height()*0.50), r.width()*0.70)
            glow.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 94))
            glow.setColorAt(1, QColor(0,0,0,0))
            p.fillRect(self.rect(), glow)

        # Name area. Keep it compact so the power button and slider get the room.
        p.setFont(font(max(10, min(13, int(r.width() * 0.095))), QFont.Black))
        p.setPen(T.TEXT if assigned else T.TEXT_DIM)
        lines = []
        cur = ""
        for w in str(name).replace("-", "-").split():
            if len((cur + " " + w).strip()) > 13 and cur:
                lines.append(cur); cur = w
            else:
                cur = (cur + " " + w).strip()
        if cur: lines.append(cur)
        p.drawText(QRectF(12, 13, r.width()-24, 48), Qt.AlignLeft | Qt.AlignTop, "\n".join(lines[:2]))

        # Dedicated on/off plate. Tapping toggles. Holding opens RGB color picker.
        plate = self._power_rect()
        pg = QLinearGradient(plate.topLeft(), plate.bottomRight())
        if on:
            pg.setColorAt(0, QColor(color.red(), color.green(), color.blue(), 220))
            pg.setColorAt(1, QColor(30, 44, 70, 220))
        else:
            pg.setColorAt(0, QColor(85, 100, 122, 150))
            pg.setColorAt(1, QColor(32, 41, 60, 210))
        p.setBrush(pg)
        p.setPen(QPen(QColor(255,255,255,90 if on else 42), 1.3))
        p.drawRoundedRect(plate, 17, 17)
        p.setFont(font(17, QFont.Black))
        p.setPen(T.TEXT if on else QColor(170, 188, 208, 160))
        p.drawText(plate.adjusted(0, -6, 0, -4), Qt.AlignCenter, "⏻" if assigned else "+")
        p.setFont(font(7, QFont.Black, 12))
        p.setPen(T.TEXT if on else T.TEXT_DIM)
        p.drawText(plate.adjusted(0, 24, 0, -3), Qt.AlignCenter, "ON" if on else "OFF" if assigned else "ASSIGN")
        if self.light.get("colorSupported"):
            p.setBrush(color)
            p.setPen(QPen(QColor(255,255,255,150), 1))
            p.drawEllipse(QPointF(plate.right()-7, plate.bottom()-7), 7, 7)

        p.setFont(font(18, QFont.Black))
        p.setPen(T.TEXT if on else T.TEXT_DIM)
        if supports_brightness:
            p.drawText(QRectF(0, r.height()-55, r.width(), 23), Qt.AlignCenter, f"{bright}%")
            p.setFont(font(7, QFont.Black, 16))
            p.setPen(T.TEXT_DIM)
            p.drawText(QRectF(0, r.height()-33, r.width(), 18), Qt.AlignCenter, "BRIGHTNESS")
        else:
            p.drawText(QRectF(0, r.height()-55, r.width(), 23), Qt.AlignCenter, "ON" if on else "OFF")
            p.setFont(font(7, QFont.Black, 16))
            p.setPen(T.TEXT_DIM)
            p.drawText(QRectF(0, r.height()-33, r.width(), 18), Qt.AlignCenter, "POWER ONLY")


class BlindPreview(QWidget):
    positionPreviewed = pyqtSignal(int)
    positionRequested = pyqtSignal(int)

    def __init__(self, position: int = 100, parent=None):
        super().__init__(parent)
        self.position = position
        self.dragging = False
        self.setMinimumHeight(230)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)

    def setPosition(self, pos):
        try:
            self.position = max(0, min(100, int(pos)))
        except Exception:
            self.position = 0
        self.update()

    def position_from_pos(self, pos) -> int:
        # Top of preview = open/up/100. Bottom = closed/down/0.
        r = QRectF(self.rect()).adjusted(18, 24, -18, -18)
        pct = 100.0 - ((float(pos.y()) - r.top()) / max(1.0, r.height()) * 100.0)
        return int(max(0, min(100, round(pct))))

    def preview_position_from_pos(self, pos):
        value = self.position_from_pos(pos)
        self.setPosition(value)
        self.positionPreviewed.emit(value)
        return value

    def mousePressEvent(self, event):
        self.dragging = True
        self.preview_position_from_pos(event.pos())
        event.accept()

    def mouseMoveEvent(self, event):
        if self.dragging and event.buttons() & Qt.LeftButton:
            self.preview_position_from_pos(event.pos())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.dragging:
            value = self.preview_position_from_pos(event.pos())
            self.dragging = False
            self.positionRequested.emit(value)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def event(self, event):
        if event.type() in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd):
            pts = event.touchPoints()
            if pts:
                value = self.preview_position_from_pos(pts[0].pos().toPoint())
                if event.type() == QEvent.TouchEnd:
                    self.dragging = False
                    self.positionRequested.emit(value)
                else:
                    self.dragging = True
                event.accept()
                return True
        return super().event(event)

    def paintEvent(self, event):
        if original_theme():
            return BlindPreview._original_paintEvent(self, event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        p.setBrush(QColor(14, 31, 35, 218))
        p.setPen(QPen(QColor(255, 255, 255, 32), 1))
        p.drawRoundedRect(r, 17, 17)

        bg = QLinearGradient(r.topLeft(), r.bottomRight())
        bg.setColorAt(0, QColor(103, 169, 173, 200))
        bg.setColorAt(0.48, QColor(236, 206, 151, 170))
        bg.setColorAt(1, QColor(45, 93, 100, 205))
        inner = r.adjusted(14, 18, -14, -14)
        pane = QPainterPath()
        pane.addRoundedRect(inner, 9, 9)
        p.fillPath(pane, bg)
        p.setPen(QPen(QColor(225, 246, 241, 90), 1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(pane)
        p.drawLine(QPointF(inner.center().x(), inner.top()), QPointF(inner.center().x(), inner.bottom()))

        # Header cassette. Home Assistant cover position is 100=open and 0=closed.
        p.setBrush(QColor(238, 235, 220, 215))
        p.setPen(QPen(QColor(255, 255, 255, 190), 1.6))
        cassette = QRectF(inner.left() + 14, inner.top() + 6, inner.width() - 28, 10)
        p.drawRoundedRect(cassette, 5, 5)

        count = 20
        pos = max(0, min(100, int(self.position)))
        # Draw open as a tight stack at the top, closed as slats filling the window.
        covered_count = int(round(count * (100 - pos) / 100))
        stacked_count = max(2, int(round(7 * pos / 100)))
        gap = (inner.height() - 40) / count

        # The pulled-up stack grows when opening.
        for i in range(stacked_count):
            y = inner.top() + 24 + i * 2.3
            alpha = max(80, 184 - i * 13)
            p.setPen(QPen(QColor(255, 255, 255, alpha), 1.5))
            p.drawLine(QPointF(inner.left() + 22, y), QPointF(inner.right() - 22, y))

        # The lowered section grows downward as the blind closes.
        for i in range(covered_count):
            y = inner.top() + 38 + i * gap
            slat = QRectF(inner.left() + 10, y, inner.width() - 20, max(2, gap - 2))
            sheen = QLinearGradient(slat.topLeft(), slat.bottomLeft())
            sheen.setColorAt(0, QColor(232, 233, 211, 242))
            sheen.setColorAt(1, QColor(143, 160, 155, 238))
            p.setBrush(sheen)
            p.setPen(QPen(QColor(245, 246, 226, 132), 0.8))
            p.drawRoundedRect(slat, 3, 3)

        # Small thumb marker only; no text/guide line.
        thumb_y = inner.top() + (100 - pos) / 100.0 * inner.height()
        thumb = QRectF(inner.right() - 13, thumb_y - 10, 8, 20)
        p.setBrush(QColor(159, 249, 221, 220))
        p.setPen(QPen(QColor(210, 248, 255, 145), 1))
        p.drawRoundedRect(thumb, 4, 4)

    def _original_paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        p.setBrush(QColor(5, 9, 15, 210))
        p.setPen(QPen(QColor(255, 255, 255, 32), 1))
        p.drawRoundedRect(r, 8, 8)

        bg = QLinearGradient(r.topLeft(), r.bottomRight())
        bg.setColorAt(0, QColor(68, 92, 102, 180))
        bg.setColorAt(0.52, QColor(245, 230, 160, 112))
        bg.setColorAt(1, QColor(32, 50, 66, 190))
        inner = r.adjusted(14, 18, -14, -14)
        p.fillRect(inner, bg)

        # Header cassette. Home Assistant cover position is 100=open and 0=closed.
        p.setBrush(QColor(238, 235, 220, 215))
        p.setPen(QPen(QColor(255, 255, 255, 190), 1.6))
        cassette = QRectF(inner.left() + 14, inner.top() + 6, inner.width() - 28, 10)
        p.drawRoundedRect(cassette, 5, 5)

        count = 20
        pos = max(0, min(100, int(self.position)))
        # Draw open as a tight stack at the top, closed as slats filling the window.
        covered_count = int(round(count * (100 - pos) / 100))
        stacked_count = max(2, int(round(7 * pos / 100)))
        gap = (inner.height() - 40) / count

        # The pulled-up stack grows when opening.
        for i in range(stacked_count):
            y = inner.top() + 24 + i * 2.3
            alpha = max(80, 184 - i * 13)
            p.setPen(QPen(QColor(255, 255, 255, alpha), 1.5))
            p.drawLine(QPointF(inner.left() + 22, y), QPointF(inner.right() - 22, y))

        # The lowered section grows downward as the blind closes.
        for i in range(covered_count):
            y = inner.top() + 38 + i * gap
            p.setPen(QPen(QColor(255, 255, 255, 186), 1.45))
            p.drawLine(QPointF(inner.left() + 20, y), QPointF(inner.right() - 20, y))
            p.setPen(QPen(QColor(0, 0, 0, 45), 1))
            p.drawLine(QPointF(inner.left() + 22, y + 2), QPointF(inner.right() - 22, y + 2))

        # Small thumb marker only; no text/guide line.
        thumb_y = inner.top() + (100 - pos) / 100.0 * inner.height()
        thumb = QRectF(inner.right() - 13, thumb_y - 10, 8, 20)
        p.setBrush(QColor(73, 224, 255, 180))
        p.setPen(QPen(QColor(210, 248, 255, 145), 1))
        p.drawRoundedRect(thumb, 4, 4)


class MiniTextKeyboardDialog(QDialog):
    max_text_length = 80
    secret = False
    placeholder = "Enter text"
    def __init__(self, title: str, value: str = "", parent=None):
        super().__init__(parent)
        self.result_text = str(value or "")
        self.setModal(True)
        self.setWindowTitle(title)
        self.setFixedSize(640, 390)
        themed_stylesheet(self, """
            QDialog { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #2a3d40,stop:0.48 #182c31,stop:1 #101c23); color:#f7fbff; }
            QLabel { color:#f7fbff; font-family:Arial; font-weight:900; }
        """, """
            QDialog { background:#09111f; color:#f7fbff; }
            QLabel { color:#f7fbff; font-family:Arial; font-weight:900; }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        title_label = QLabel(title)
        title_label.setAlignment(Qt.AlignCenter)
        title_label.setFont(font(22, QFont.Black))
        root.addWidget(title_label)
        self.display = QLineEdit(self.result_text)
        self.display.setMaxLength(self.max_text_length)
        self.display.setPlaceholderText(self.placeholder)
        self.display.setEchoMode(QLineEdit.Password if self.secret else QLineEdit.Normal)
        self.display.setProperty("mirrorTextDone", True)
        self.display.textChanged.connect(self._text_changed)
        self.display.returnPressed.connect(self.accept)
        self.display.setAlignment(Qt.AlignCenter)
        self.display.setFont(font(22, QFont.Black))
        self.display.setStyleSheet("color:#f7fbff; background:rgba(255,255,255,0.08); border:1px solid rgba(85,240,255,0.34); border-radius:18px; padding:12px;")
        root.addWidget(self.display)

        self.uppercase = False
        self.letter_buttons: list[tuple[KeypadButton, str]] = []
        rows = [
            "1234567890",
            "QWERTYUIOP",
            "ASDFGHJKL",
            "ZXCVBNM._-",
        ]
        for row_text in rows:
            row = QHBoxLayout()
            row.setSpacing(6)
            for ch in row_text:
                is_letter = ch.isalpha()
                label = ch.lower() if is_letter else ch
                b = KeypadButton(label, active=True, min_h=42)
                b.setFixedHeight(42)
                b.setFocusPolicy(Qt.NoFocus)
                if is_letter:
                    b.clicked.connect(lambda checked=False, c=ch: self.add_letter(c))
                    self.letter_buttons.append((b, ch))
                else:
                    b.clicked.connect(lambda checked=False, c=ch: self.add_char(c))
                row.addWidget(b)
            root.addLayout(row)

        bottom = QHBoxLayout()
        bottom.setSpacing(6)
        self.shift = KeypadButton("⇧ UPPER", active=False, min_h=46)
        space = KeypadButton("Space", active=False, min_h=46)
        back = KeypadButton("⌫", active=False, min_h=46)
        clear = KeypadButton("Clear", active=False, min_h=46)
        cancel = KeypadButton("Cancel", active=False, kind="danger", min_h=46)
        done = KeypadButton("Done", active=True, min_h=46)
        for b in [self.shift, space, back, clear, cancel, done]:
            b.setFixedHeight(46)
            b.setFocusPolicy(Qt.NoFocus)
            b.setAutoDefault(False)
        self.shift.setMinimumWidth(92)
        self.shift.clicked.connect(self.toggle_uppercase)
        space.clicked.connect(lambda: self.add_char(" "))
        back.clicked.connect(self.backspace)
        clear.clicked.connect(self.clear_text)
        cancel.clicked.connect(self.reject)
        done.clicked.connect(self.accept)
        bottom.addWidget(self.shift)
        bottom.addWidget(space, 2)
        bottom.addWidget(back)
        bottom.addWidget(clear)
        bottom.addWidget(cancel)
        bottom.addWidget(done)
        root.addLayout(bottom)
        self.refresh_keyboard()
        self.result_text = self.display.text()
        self.display.setCursorPosition(len(self.result_text))
        self.display.setFocus(Qt.OtherFocusReason)

    def refresh_keyboard(self):
        for button, ch in self.letter_buttons:
            button.setText(ch if self.uppercase else ch.lower())
            if hasattr(button, "setActive"):
                button.setActive(True)
        self.shift.setText("abc lower" if self.uppercase else "⇧ UPPER")
        if hasattr(self.shift, "setActive"):
            self.shift.setActive(self.uppercase)

    def toggle_uppercase(self):
        self.uppercase = not self.uppercase
        self.refresh_keyboard()

    def _text_changed(self, value):
        self.result_text = value

    def refresh(self):
        if self.display.text() != self.result_text:
            self.display.setText(self.result_text)

    def add_letter(self, ch: str):
        self.add_char(ch if self.uppercase else ch.lower())

    def add_char(self, ch: str):
        self.display.insert(ch)
        self.display.setFocus(Qt.OtherFocusReason)

    def backspace(self):
        self.display.backspace()
        self.display.setFocus(Qt.OtherFocusReason)

    def clear_text(self):
        self.display.clear()
        self.display.setFocus(Qt.OtherFocusReason)

    @staticmethod
    def get_text(parent, title: str, value: str = "") -> str | None:
        dlg = MiniTextKeyboardDialog(title, value, parent)
        if dlg.exec_() == QDialog.Accepted:
            return dlg.result_text.strip()
        return None



class EntityPickerDialog(QDialog):
    selected = pyqtSignal(dict)
    selectedMany = pyqtSignal(object)

    def __init__(
        self,
        title: str,
        entities: list[dict],
        parent=None,
        *,
        multi_select: bool = False,
        selected_entity_ids: Iterable[str] | None = None,
        friendly_names_only: bool = False,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.entities = sorted(entities or [], key=lambda e: str(e.get("name") or e.get("entityId") or "").lower())
        self.multi_select = bool(multi_select)
        self.friendly_names_only = bool(friendly_names_only)
        self._duplicate_names = set()
        if self.friendly_names_only:
            seen = set()
            for entry in self.entities:
                name = str(entry.get("name") or entry.get("friendly_name") or entry.get("entityId") or "").casefold()
                if name in seen:
                    self._duplicate_names.add(name)
                seen.add(name)
        self._selected_entity_ids = {str(x or "").strip() for x in (selected_entity_ids or []) if str(x or "").strip()}
        self._refreshing_selection = False
        self.setModal(True)
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.setMinimumSize(720, 520)
        self.resize(1280, 800)
        themed_stylesheet(self, """
            QDialog { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #29383d,stop:1 #101d24); color:#f6f8ff; }
            QLabel { color: #f6f8ff; font-family: Arial; font-weight: 900; }
            QLineEdit { background: rgba(55,66,86,0.85); color:#f6f8ff; border:1px solid rgba(150,170,205,0.25); border-radius:14px; padding:10px; font-weight:800; }
            QListWidget { background: rgba(28,36,54,0.92); color:#eef3ff; border:1px solid rgba(150,170,205,0.24); border-radius:18px; padding:6px; }
            QListWidget::item { padding:12px; border-bottom:1px solid rgba(255,255,255,0.06); }
            QListWidget::item:selected { background:#3edfff; color:#06121d; border-radius:10px; }
            QScrollBar:vertical { background:rgba(255,255,255,0.06); width:28px; margin:2px; border-radius:14px; }
            QScrollBar::handle:vertical { background:rgba(180,210,255,0.55); min-height:54px; border-radius:12px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:transparent; }
        """, """
            QDialog { background: #0b1020; color: #f6f8ff; }
            QLabel { color: #f6f8ff; font-family: Arial; font-weight: 900; }
            QLineEdit { background: rgba(55,66,86,0.85); color:#f6f8ff; border:1px solid rgba(150,170,205,0.25); border-radius:14px; padding:10px; font-weight:800; }
            QListWidget { background: rgba(28,36,54,0.92); color:#eef3ff; border:1px solid rgba(150,170,205,0.24); border-radius:18px; padding:6px; }
            QListWidget::item { padding:12px; border-bottom:1px solid rgba(255,255,255,0.06); }
            QListWidget::item:selected { background:#3edfff; color:#06121d; border-radius:10px; }
            QScrollBar:vertical { background:rgba(255,255,255,0.06); width:28px; margin:2px; border-radius:14px; }
            QScrollBar::handle:vertical { background:rgba(180,210,255,0.55); min-height:54px; border-radius:12px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background:transparent; }
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12,10,12,10)
        lay.setSpacing(8)
        header = QHBoxLayout()
        header.setSpacing(10)
        label = QLabel(title)
        label.setFont(font(22, QFont.Black))
        self.cancel = RoundButton("Cancel", active=False, min_h=48)
        self.use = RoundButton("Use Selected" if self.multi_select else "Assign Selected", active=True, min_h=48)
        self.use.setMinimumWidth(170)
        header.addWidget(label, 1)
        header.addWidget(self.cancel)
        header.addWidget(self.use)
        lay.addLayout(header)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search Home Assistant entities…")
        self.search.mousePressEvent = lambda event: self.open_search_keyboard()
        lay.addWidget(self.search)
        self.list = QListWidget()
        if self.multi_select:
            # MultiSelection works naturally on a touchscreen: each tap toggles
            # one person without requiring Ctrl/Shift keyboard modifiers.
            self.list.setSelectionMode(QAbstractItemView.MultiSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setAutoScroll(False)
        try:
            self.list.setWheelScrollLines(6)
        except Exception:
            pass
        try:
            QScroller.grabGesture(self.list.viewport(), QScroller.LeftMouseButtonGesture)
        except Exception:
            pass
        lay.addWidget(self.list, 1)
        self.cancel.clicked.connect(self._cancel)
        self.use.clicked.connect(self._choose_current)
        if not self.multi_select:
            self.list.itemDoubleClicked.connect(lambda item: self._choose_item(item))
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.search.textChanged.connect(self.refresh)
        self.refresh()
        QTimer.singleShot(0, self.fit_to_screen)

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_to_screen()

    def fit_to_screen(self):
        fit_dialog_to_available_screen(self, margin=0)

    def open_search_keyboard(self):
        value = MiniTextKeyboardDialog.get_text(self, "Search", self.search.text())
        if value is not None:
            self.search.setText(value)
            self.refresh()

    def refresh(self):
        q = self.search.text().strip().lower()
        self._refreshing_selection = True
        try:
            self.list.clear()
            for e in self.entities:
                name = str(e.get("name") or e.get("friendly_name") or e.get("entityId") or "")
                entity = str(e.get("entityId") or e.get("entity_id") or "")
                domain = str(e.get("domain") or entity.split(".")[0] if "." in entity else "")
                search_text = f"{name}\n{entity}"
                if q and q not in search_text.lower():
                    continue
                text = name if self.friendly_names_only and name.casefold() not in self._duplicate_names else search_text
                item = QListWidgetItem(text)
                item.setData(Qt.UserRole, {"name": name, "entityId": entity, "domain": domain})
                self.list.addItem(item)
                if self.multi_select and entity in self._selected_entity_ids:
                    item.setSelected(True)
        finally:
            self._refreshing_selection = False
        self._update_use_button()

    def _selection_changed(self):
        if self._refreshing_selection or not self.multi_select:
            return
        # Only replace selection state for rows currently visible through the
        # search filter. Hidden selections remain selected.
        visible_ids: set[str] = set()
        selected_visible: set[str] = set()
        for index in range(self.list.count()):
            item = self.list.item(index)
            data = item.data(Qt.UserRole) or {}
            entity_id = str(data.get("entityId") or "").strip()
            if not entity_id:
                continue
            visible_ids.add(entity_id)
            if item.isSelected():
                selected_visible.add(entity_id)
        self._selected_entity_ids.difference_update(visible_ids)
        self._selected_entity_ids.update(selected_visible)
        self._update_use_button()

    def _update_use_button(self):
        if self.multi_select and hasattr(self, "use"):
            count = len(self._selected_entity_ids)
            self.use.setText(f"Use Selected ({count})" if count else "Use Selected")

    def _cancel(self):
        self.reject()
        self.close()

    def _choose_current(self):
        if self.multi_select:
            self._selection_changed()
            selected: list[dict] = []
            wanted = set(self._selected_entity_ids)
            for entity in self.entities:
                entity_id = str(entity.get("entityId") or entity.get("entity_id") or "").strip()
                if entity_id not in wanted:
                    continue
                selected.append({
                    "name": str(entity.get("name") or entity.get("friendly_name") or entity_id),
                    "entityId": entity_id,
                    "domain": str(entity.get("domain") or (entity_id.split(".", 1)[0] if "." in entity_id else "")),
                })
            self.selectedMany.emit(selected)
            QTimer.singleShot(0, self.accept)
            return
        item = self.list.currentItem()
        if item:
            self._choose_item(item)

    def _choose_item(self, item: QListWidgetItem):
        data = item.data(Qt.UserRole)
        self.selected.emit(data)
        # Close on the next event-loop pass so any connected save handler can
        # finish first, but every single-select picker closes after Assign Selected.
        QTimer.singleShot(0, self.accept)
