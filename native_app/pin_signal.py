"""Four-digit masked PIN field with animated lock-to-slot signal paths."""
from PyQt5.QtCore import Qt, QRectF, QTimer, QRegularExpression
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen, QFont, QRegularExpressionValidator, QRegion
from PyQt5.QtWidgets import QDialog, QLineEdit


class RoundedPinDialog(QDialog):
    """Rounded rectangular window, including on the Pi's uncomposited X11 UI."""

    CORNER_RADIUS = 28

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.FramelessWindowHint, True)

    def _apply_window_shape(self):
        # A stylesheet border-radius alone leaves a rectangular native window
        # on non-composited X11. Shape its actual visible/clickable region
        # instead, so the rest of the thermostat is visible at the corners.
        radius = min(self.CORNER_RADIUS, self.width() / 2, self.height() / 2)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), radius, radius)
        region = QRegion(path.toFillPolygon().toPolygon())
        if self.mask() != region:
            self.setMask(region)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_window_shape()

    def showEvent(self, event):
        self._apply_window_shape()
        super().showEvent(event)


class PinSignalEdit(QLineEdit):
    """A real password input for local and mirrored keyboards, painted as PIN slots."""
    def __init__(self, parent=None, *, accent="#6bc7fa", compact=False):
        super().__init__(parent)
        self.accent = QColor(accent)
        self.setEchoMode(QLineEdit.Password)
        self.setMaxLength(4)
        self.setValidator(QRegularExpressionValidator(QRegularExpression("[0-9]{0,4}"), self))
        self.setAccessibleName("Four-digit PIN")
        self.setFixedHeight(105 if compact else 136)
        self.setMinimumWidth(230)
        self.setStyleSheet("QLineEdit{background:transparent;border:0;}")
        self._progress = [0.0] * 4
        self._error = False
        self._checking = False
        self._phase = 0
        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._animate)
        self.textChanged.connect(self._start_animation)

    def _start_animation(self, *_):
        self._error = False
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def set_feedback(self, *, error=False, checking=False):
        self._error = error
        self._checking = checking
        if checking or any(self._progress):
            self._timer.start()
        self.update()

    def _animate(self):
        count = len(self.text())
        running = self._checking
        for index in range(4):
            target = float(index < count)
            delta = target - self._progress[index]
            self._progress[index] += max(-.22, min(.14, delta))
            running |= abs(delta) > .001
        self._phase = (self._phase + 8) % 360
        self.update()
        if not running:
            self._timer.stop()

    def mousePressEvent(self, event):
        # The custom slots intentionally behave as one PIN input.
        self.setFocus(Qt.MouseFocusReason)
        self.setCursorPosition(len(self.text()))
        event.accept()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        scale = min(self.width()/340.0, self.height()/136.0)
        p.translate((self.width()-340*scale)/2, (self.height()-136*scale)/2)
        p.scale(scale, scale)
        accent = QColor("#ff5577") if self._error else self.accent
        center = 170
        p.setPen(QPen(QColor("#385064"), 1))
        p.setBrush(QColor("#101b27"))
        p.drawEllipse(QRectF(center-29, 1, 58, 58))
        p.setPen(QPen(accent, 2, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(center-24, 6, 48, 48), self._phase*16 if self._checking else 10*16, 360*16)
        p.setPen(QPen(QColor("#dff5ff"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawRoundedRect(QRectF(center-8, 28, 16, 13), 3, 3)
        p.drawArc(QRectF(center-5, 19, 10, 17), 0, 180*16)
        p.drawLine(center, 33, center, 36)
        count = len(self.text())
        for i in range(4):
            x = 49+80*i
            start_x = center + (i-1.5)*10
            path = QPainterPath()
            path.moveTo(start_x, 55)
            path.cubicTo(start_x, 74, x, 65, x, 85)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#263d4d"), 1.5))
            p.drawPath(path)
            progress = self._progress[i]
            if progress > 0:
                # Trace from the lock towards the digit box, not across the PIN.
                trace = QPainterPath(path.pointAtPercent(0))
                for n in range(1, 21):
                    trace.lineTo(path.pointAtPercent(progress*n/20))
                p.setPen(QPen(accent, 2.3, Qt.SolidLine, Qt.RoundCap))
                p.drawPath(trace)
            filled = i < count
            selected = i == count and self.hasFocus() and not self.isReadOnly()
            rect = QRectF(x-32, 85, 64, 46)
            p.setBrush(QColor("#162e40") if filled else QColor("#0b141f"))
            p.setPen(QPen(accent if filled or selected or self._error else QColor("#354657"), 2 if selected else 1.2))
            p.drawRoundedRect(rect, 10, 10)
            if filled:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#eefaff"))
                p.drawEllipse(QRectF(x-5, 103, 10, 10))
