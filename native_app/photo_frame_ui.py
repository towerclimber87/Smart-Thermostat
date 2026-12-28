"""Touchscreen photo frame. One decoded image, two inactive-when-closed timers."""
from PyQt5.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PyQt5.QtCore import QPointF
from PyQt5.QtWidgets import QAbstractButton
from photo_frame import shuffled_cycle


class PhotoFrameButton(QAbstractButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(58, 58)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Photo Frame")
        self.setToolTip("Start Photo Frame")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        opacity = 255 if self.isEnabled() else 105
        p.setPen(QPen(QColor(186, 226, 220, 140), 1.4))
        p.setBrush(QColor(32, 57, 65, 235))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 20, 20)
        p.setPen(QPen(QColor(235, 246, 255, opacity), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(13, 15, 32, 28), 4, 4)
        p.drawEllipse(QRectF(20, 20, 6, 6))
        p.drawPolyline(QPolygonF([QPointF(15, 38), QPointF(24, 29), QPointF(30, 35),
                                  QPointF(37, 27), QPointF(43, 33)]))


class PhotoFrameOverlay(QAbstractButton):
    finished = pyqtSignal()

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.setAccessibleName("Photo Frame — tap anywhere to exit")
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._pixmap = QPixmap()
        self._settings = {}
        self._revision = None
        self._order = []
        self._ids = []
        self._previous = None
        self._slide_timer = QTimer(self)
        self._slide_timer.setSingleShot(True)
        self._slide_timer.timeout.connect(self._advance)
        self._duration_timer = QTimer(self)
        self._duration_timer.setSingleShot(True)
        self._duration_timer.timeout.connect(self.finished)
        self.clicked.connect(self.finished)
        self.hide()

    def active(self):
        return self._revision is not None

    def start(self, snapshot):
        self.stop()
        self._settings = snapshot["settings"]
        self._ids = [p["id"] for p in snapshot["photos"]]
        if not self._settings["enabled"] or not self._ids:
            return False
        self._revision = snapshot["revision"]
        self._order = shuffled_cycle(self._ids, self._settings["shuffle"])
        if not self._load_next():
            self.stop()
            return False
        self.show()
        self.raise_()
        if len(self._ids) > 1:
            self._slide_timer.start(self._settings["intervalSeconds"] * 1000)
        if self._settings["durationMinutes"]:
            self._duration_timer.start(self._settings["durationMinutes"] * 60000)
        return True

    def _load_next(self):
        # A missing/corrupted image must not trap the user on a black display.
        for _ in range(len(self._ids)):
            if not self._order:
                self._order = shuffled_cycle(self._ids, self._settings["shuffle"], self._previous)
            photo_id = self._order.pop(0)
            pixmap = QPixmap(str(self.store.path_for(photo_id)))
            if not pixmap.isNull():
                self._pixmap = pixmap
                self._previous = photo_id
                self.update()
                return True
        return False

    def _advance(self):
        if not self.active():
            return
        if not self._load_next():
            self.finished.emit()
            return
        self._slide_timer.start(self._settings["intervalSeconds"] * 1000)

    def matches(self, snapshot):
        return self._revision == snapshot["revision"] and snapshot["settings"]["enabled"]

    def stop(self):
        self._slide_timer.stop()
        self._duration_timer.stop()
        self._revision = None
        self._order = []
        self._ids = []
        self._previous = None
        self.hide()
        self._pixmap = QPixmap()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.black)
        if not self._pixmap.isNull():
            size = self._pixmap.size()
            size.scale(self.size(), Qt.KeepAspectRatio)
            target = QRectF((self.width()-size.width())/2, (self.height()-size.height())/2, size.width(), size.height())
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(target, self._pixmap, QRectF(self._pixmap.rect()))
