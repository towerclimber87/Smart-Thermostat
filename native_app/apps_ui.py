"""Touchscreen Apps launcher, Draw Pad, Storage and temporary drawing layer."""
from __future__ import annotations

import base64
import math
import time
from concurrent.futures import ThreadPoolExecutor

from PyQt5.QtCore import QByteArray, QBuffer, QEvent, QIODevice, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QObject, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QFont
from PyQt5.QtWidgets import (QApplication, QButtonGroup, QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                             QScrollArea, QSizePolicy, QSpacerItem, QVBoxLayout, QWidget)

from games_ui import GameCenter
from chores_ui import ChoresBoard

NAMES = {"drawPad": "Draw Pad", "storage": "Storage", "games": "Games", "chores": "Chores"}
COLORS = ("#111827", "#e53935", "#1976ed", "#f8c51b", "#16a86a", "#8a43d5", "#ffffff")


def button(text, color="#29394d", height=58):
    b = QPushButton(text)
    b.setMinimumHeight(height)
    b.setStyleSheet(f"QPushButton {{background:{color};color:white;border:0;border-radius:12px;"
                    "font-size:18px;font-weight:700;padding:8px;} QPushButton:pressed {background:#667788;}"
                    "QPushButton:disabled {background:#8290a1;color:#e4e9ef;}")
    b.setCursor(Qt.PointingHandCursor)
    return b


def app_icon(key, locked=False):
    pix = QPixmap(116, 116)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    grad = QLinearGradient(0, 0, 116, 116)
    a, b = ("#5ac8ff", "#1461e8") if key == "drawPad" else ("#70c59d", "#247458") if key == "games" else ("#ffc363", "#e86c20") if key == "chores" else ("#c09aff", "#7540da")
    grad.setColorAt(0, QColor(a)); grad.setColorAt(1, QColor(b))
    p.setPen(Qt.NoPen); p.setBrush(grad)
    p.drawRoundedRect(QRectF(2, 2, 112, 112), 26, 26)
    p.setPen(QPen(QColor("white"), 6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(Qt.NoBrush)
    if key == "drawPad":
        p.drawRoundedRect(QRectF(25, 24, 57, 68), 9, 9)
        p.setPen(QPen(QColor("#d3edff"), 4, Qt.SolidLine, Qt.RoundCap))
        for y in (45, 59, 73):
            p.drawLine(35, y, 55, y)
        p.setPen(QPen(QColor("white"), 9, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(54, 79, 88, 38)
        p.setPen(QPen(QColor("#ffce58"), 7, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(60, 72, 84, 43)
    elif key == "games":
        p.drawRoundedRect(QRectF(22, 36, 72, 48), 15, 15)
        p.drawLine(35, 60, 55, 60); p.drawLine(45, 50, 45, 70)
        p.setBrush(QColor("#ffdb85")); p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(69, 49, 10, 10)); p.drawEllipse(QRectF(80, 62, 10, 10))
    elif key == "chores":
        p.drawRoundedRect(QRectF(27, 23, 63, 72), 10, 10)
        for y in (43, 62, 81):
            p.setPen(QPen(QColor("#eaffc8"), 5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(38, y, 43, y + 5)
            p.drawLine(43, y + 5, 51, y - 4)
            p.setPen(QPen(QColor("white"), 5, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(61, y, 78, y)
    else:
        p.drawRoundedRect(QRectF(24, 43, 68, 46), 8, 8)
        p.drawRoundedRect(QRectF(20, 27, 76, 17), 5, 5)
        p.drawLine(49, 59, 67, 59)
    if locked:
        p.setPen(Qt.NoPen); p.setBrush(QColor("#202b3a"))
        p.drawEllipse(QRectF(77, 77, 37, 37))
        p.setPen(QPen(QColor("white"), 2.5))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(89, 83, 13, 15), 6, 6)
        p.setBrush(QColor("white")); p.drawRoundedRect(QRectF(86, 93, 19, 14), 3, 3)
    p.end()
    return pix


def style_app_tile(tile, name, *, compact=False):
    """Use the same icon tile appearance on launcher and Storage screens."""
    tile.setFixedSize(158, 126 if compact else 155)
    tile.setIconSize(QSize(94, 94) if compact else QSize(100, 100))
    tile.setStyleSheet("QPushButton {background:rgba(120,150,185,25);color:white;"
                       "border:1px solid rgba(180,200,230,65);border-radius:22px;"
                       "font-size:20px;font-weight:700;padding:10px;}"
                       "QPushButton:pressed {background:rgba(140,170,205,90);}")
    tile.setText("")
    tile.setAccessibleName(name)
    tile.setCursor(Qt.PointingHandCursor)


def app_tile_label(name):
    label = QLabel(name)
    label.setStyleSheet("color:white;font-size:21px;font-weight:700;")
    label.setAlignment(Qt.AlignCenter)
    return label


class AppsPage(QWidget):
    requestToast = pyqtSignal(str)
    requestAssign = pyqtSignal(str, object, str)
    configChanged = pyqtSignal()
    opened = pyqtSignal(str)
    held = pyqtSignal(str)

    def __init__(self, hold_button):
        super().__init__()
        self.tiles = {}
        self._rendered_locks = {}
        # A compact two-row grid fits the 378px content area of the
        # 800x480 wall panel, even when the locked captions wrap.
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        grid.setAlignment(Qt.AlignCenter)
        for key, row, column in (("drawPad", 0, 0), ("games", 0, 1),
                                 ("chores", 0, 2), ("storage", 1, 0)):
            name = NAMES[key]
            tile = hold_button(name, hold_ms=2000)
            style_app_tile(tile, name, compact=True)
            tile.setToolTip(name + " — hold for two seconds to manage lock")
            tile.clicked.connect(lambda _=False, k=key: self.opened.emit(k))
            tile.held.connect(lambda k=key: self.held.emit(k))
            col = QVBoxLayout()
            col.setSpacing(3)
            col.addWidget(tile, 0, Qt.AlignHCenter)
            label = app_tile_label(name)
            label.setStyleSheet("color:white;font-size:18px;font-weight:700;")
            label.setFixedSize(158, 44)
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
            col.addWidget(label, 0, Qt.AlignHCenter)
            grid.addLayout(col, row, column)
            self.tiles[key] = (tile, label)
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.addLayout(grid)
        self.set_locks({})
    
    def set_locks(self, locks):
        for key, (tile, label) in self.tiles.items():
            locked = locks.get(key) is True
            if self._rendered_locks.get(key) is locked:
                continue
            self._rendered_locks[key] = locked
            tile.setIcon(QIcon(app_icon(key, locked)))
            label.setText(NAMES[key] + (" · Locked" if locked else ""))

    def sync(self, config, thermostat):
        pass

    def poll(self):
        pass


MAX_CANVAS_WIDTH = 1280
MAX_CANVAS_HEIGHT = 800
UNDO_TILE = 64


def encode_image(image):
    """QImage is reentrant; a detached/implicit-share snapshot can encode off the UI thread."""
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise ValueError("Could not encode drawing.")
    buffer.close()
    return base64.b64encode(bytes(data)).decode("ascii")


def decode_image(data):
    if not data:
        return QImage()
    if isinstance(data, QImage):
        return data
    return QImage.fromData(base64.b64decode(data), "PNG")


class Canvas(QWidget):
    """Native-size, opaque ink surface. Qt coalesces small dirty-region updates.

    A typical wall panel draws and presents one raster pixel per display pixel
    (no per-move image resizing). Only touched 64px tiles are copied for undo.
    PNG output and the three-stroke history remain bounded and entirely in RAM.
    """
    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.image = QImage()
        self.color = QColor(COLORS[0])
        self.width_px = 4
        self.last = None
        self._previous_sample = None
        self._mouse_down = False
        self._raw_touch_point = None
        self._raw_touch_until = 0.0
        self.undo_stack = []
        self._active_undo = None
        self._touch_id = None
        self._target = QRect()
        self.dirty = False
        self.reset()

    def _raster_size(self):
        size = QSize(max(1, self.width()), max(1, self.height()))
        if size.width() > MAX_CANVAS_WIDTH or size.height() > MAX_CANVAS_HEIGHT:
            size.scale(QSize(MAX_CANVAS_WIDTH, MAX_CANVAS_HEIGHT), Qt.KeepAspectRatio)
        return size

    def _update_target(self):
        size = self.image.size()
        if size != self.size():
            size.scale(self.size(), Qt.KeepAspectRatio)
        self._target = QRect((self.width()-size.width())//2, (self.height()-size.height())//2,
                             size.width(), size.height())

    def resizeEvent(self, event):
        # At kiosk startup geometry settles before anyone draws. A blank image
        # can be reallocated, but a real drawing/undo history must not be
        # stretched or lost when the window rotates/resizes.
        if not self.dirty and not self.undo_stack:
            size = self._raster_size()
            if self.image.size() != size:
                self.image = QImage(size, QImage.Format_RGB32)
                self.image.fill(Qt.white)
        self._update_target()
        self.update()
        super().resizeEvent(event)

    def reset(self):
        self.end_stroke()
        self.undo_stack.clear()
        size = self._raster_size()
        if self.image.size() != size:
            self.image = QImage(size, QImage.Format_RGB32)
        self.image.fill(Qt.white)
        self._update_target()
        self.dirty = False
        self.update()

    def end_stroke(self):
        active = self.last is not None
        self.last = None
        self._previous_sample = None
        self._active_undo = None
        self._touch_id = None
        self._mouse_down = False
        if active and self.dirty:
            # Refresh the complete native raster at the gesture boundary.
            # This also repairs any stale backing-store pixels on kiosk drivers.
            self.update()

    def _capture_tiles(self, dirty):
        tiles = self._active_undo
        if tiles is None or dirty.isEmpty():
            return
        for y in range(dirty.top()//UNDO_TILE, dirty.bottom()//UNDO_TILE+1):
            for x in range(dirty.left()//UNDO_TILE, dirty.right()//UNDO_TILE+1):
                key = (x,y)
                if key not in tiles:
                    rect = QRect(x*UNDO_TILE, y*UNDO_TILE, UNDO_TILE, UNDO_TILE).intersected(self.image.rect())
                    tiles[key] = self.image.copy(rect)

    def undo(self):
        if not self.isEnabled():
            return
        self.end_stroke()
        if not self.undo_stack:
            return
        tiles, self.dirty = self.undo_stack.pop()
        p = QPainter(self.image)
        for (x,y), tile in tiles.items():
            p.drawImage(QPoint(x*UNDO_TILE, y*UNDO_TILE), tile)
        p.end()
        # Undo is deliberate and infrequent; the live ink path remains local.
        self.update()

    def image_rect(self):
        return QRectF(self._target)

    def position(self, point):
        rect = self._target
        return QPointF(max(0, min(self.image.width()-1, (point.x()-rect.x()) * self.image.width() / max(1, rect.width()))),
                       max(0, min(self.image.height()-1, (point.y()-rect.y()) * self.image.height() / max(1, rect.height()))))

    def _screen_rect(self, dirty):
        rect = self._target
        if rect.size() == self.image.size():
            return dirty.translated(rect.topLeft()).intersected(self.rect())
        # Large/rotated screens are the rare scaled case. Invalidate just the
        # corresponding area plus a one-pixel interpolation margin.
        sx = rect.width() / max(1, self.image.width())
        sy = rect.height() / max(1, self.image.height())
        return QRectF(rect.x()+dirty.x()*sx-1, rect.y()+dirty.y()*sy-1,
                      dirty.width()*sx+2, dirty.height()*sy+2).toAlignedRect().intersected(self.rect())

    def stroke(self, point, start=False):
        if not self.isEnabled():
            return
        pt = self.position(point)
        if start:
            self._active_undo = {}
            self.undo_stack.append((self._active_undo, self.dirty))
            if len(self.undo_stack) > 3:
                self.undo_stack.pop(0)
            self.last = pt
            self._previous_sample = None
        elif self.last is None or pt == self.last:
            return
        old = self.last
        path = QPainterPath(old)
        if old != pt:
            dx, dy = pt.x()-old.x(), pt.y()-old.y()
            previous = self._previous_sample
            distance = math.hypot(dx,dy)
            if previous is not None:
                vx, vy = old.x()-previous.x(), old.y()-previous.y()
                length = math.hypot(vx,vy)
                # A causal cubic ends at the newest real sample immediately.
                # Match the preceding tangent without rounding off sharp reversals.
                if length > 0 and (vx*dx+vy*dy) >= 0:
                    scale = min(distance, length * 2) / (3 * length)
                    path.cubicTo(old+QPointF(vx*scale,vy*scale),
                                 pt-QPointF(dx/3,dy/3),pt)
                else:
                    path.lineTo(pt)
            else:
                path.lineTo(pt)
        # Include the cubic's control bounds, round cap and antialias fringe.
        pad = math.ceil(self.width_px/2)+2
        bounds = path.controlPointRect() if old != pt else QRectF(pt,pt)
        dirty = bounds.adjusted(-pad,-pad,pad,pad).toAlignedRect().intersected(self.image.rect())
        self._capture_tiles(dirty)
        p = QPainter(self.image)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(self.color,self.width_px,Qt.SolidLine,Qt.RoundCap,Qt.RoundJoin))
        if old == pt:
            p.setPen(Qt.NoPen)
            p.setBrush(self.color)
            p.drawEllipse(pt,self.width_px/2,self.width_px/2)
        else:
            p.drawPath(path)
            self._previous_sample = old
        p.end()
        self.last = pt
        self.dirty = True
        self.update(self._screen_rect(dirty))

    def handle_touch(self, event, mapper):
        kind = event.type()
        if self.isEnabled():
            points = event.touchPoints()
            if kind == QEvent.TouchBegin and points:
                self.end_stroke()
                self._touch_id = points[0].id()
                self._raw_touch_point = mapper(points[0])
                self._raw_touch_until = time.monotonic()+0.25
                self.stroke(self._raw_touch_point,True)
            elif self._touch_id is not None and kind in (QEvent.TouchUpdate,QEvent.TouchEnd):
                point = next((p for p in points if p.id()==self._touch_id),None)
                if point is not None:
                    self._raw_touch_point = mapper(point)
                    self._raw_touch_until = time.monotonic()+0.25
                    self.stroke(self._raw_touch_point)
                    if point.state()==Qt.TouchPointReleased:
                        self.end_stroke()
        if kind in (QEvent.TouchEnd,QEvent.TouchCancel):
            if self._raw_touch_point is not None:
                self._raw_touch_until = time.monotonic()+0.25
            self.end_stroke()
        event.accept()
        return True

    def event(self,event):
        if event.type() in (QEvent.TouchBegin,QEvent.TouchUpdate,QEvent.TouchEnd,QEvent.TouchCancel):
            return self.handle_touch(event,lambda point:point.pos())
        return super().event(event)

    def handle_mouse(self,event,point):
        kind = event.type()
        # Qt/platforms can synthesize mouse events from the raw touch we
        # already accepted. Do not add a duplicate stroke or end the real one.
        if self._touch_id is not None or (self._raw_touch_point is not None and
                time.monotonic()<self._raw_touch_until and
                (point-self._raw_touch_point).manhattanLength()<=24):
            event.accept()
            return True
        if kind in (QEvent.MouseButtonPress,QEvent.MouseButtonDblClick) and event.button()==Qt.LeftButton:
            self.end_stroke()
            self._mouse_down = True
            self.stroke(point,True)
        elif kind == QEvent.MouseMove and self._mouse_down and event.buttons() & Qt.LeftButton:
            self.stroke(point)
        elif kind == QEvent.MouseButtonRelease and event.button()==Qt.LeftButton and self._mouse_down:
            self.stroke(point)
            self.end_stroke()
        event.accept()
        return True

    def mousePressEvent(self,event):
        self.handle_mouse(event,event.localPos())

    def mouseDoubleClickEvent(self,event):
        self.handle_mouse(event,event.localPos())

    def mouseMoveEvent(self,event):
        self.handle_mouse(event,event.localPos())

    def mouseReleaseEvent(self,event):
        self.handle_mouse(event,event.localPos())

    def hideEvent(self, event):
        self.end_stroke()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        dirty = event.rect()
        if self._target == self.rect() and self._target.size() == self.image.size():
            # A direct, clipped one-to-one raster blit; no full image fill,
            # transform, scaling, parent paint or synchronous repaint.
            p.drawImage(dirty.topLeft(), self.image, dirty)
        else:
            p.fillRect(dirty, Qt.white)
            p.drawImage(self._target, self.image)

    def encode(self):
        return encode_image(self.image)


class ImageView(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.image = QImage()
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.hide()

    def event(self, event):
        if event.type() in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd, QEvent.TouchCancel,
                            QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseMove,
                            QEvent.MouseButtonDblClick):
            event.accept()
            return True
        return super().event(event)

    def set_image(self, data):
        image = decode_image(data)
        if image.isNull():
            return False
        self.image = image
        self.update()
        return True

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.white)
        if not self.image.isNull():
            size = self.image.size()
            size.scale(self.size(), Qt.KeepAspectRatio)
            rect = QRectF((self.width()-size.width())/2, (self.height()-size.height())/2,
                          size.width(), size.height())
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(rect, self.image)


class AppSurface(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(event.rect(), QColor("#121d2d"))


class AppsController(QObject):
    completed = pyqtSignal(object)

    def __init__(self, window, page, keypad):
        super().__init__(window)
        self.window, self.page, self.keypad = window, page, keypad
        self.api = window.api
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="apps-ui")
        # Lazy, one-worker interactive lane: a LAN status probe or image fetch
        # cannot occupy both general workers and delay a game move.
        self.game_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="game-action")
        self.completed.connect(self.complete)
        self.destroyed.connect(lambda *_: self.pool.shutdown(wait=False, cancel_futures=True))
        self.destroyed.connect(lambda *_: self.game_pool.shutdown(wait=False, cancel_futures=True))
        self.busy = set()
        self.locks = None
        self.lock_callback = None
        self.auto_wake = False
        self.house_idle_paused = False
        self.pending_notice = None
        self.mode = ""
        self.dialog = None
        self.ids = []
        self.instance = ""
        self.loaded_id = ""
        self.dismissed_id = ""
        self.deadline = 0.0
        self._presentation_press = None
        self._presentation_touch_point = None
        self._dismiss_touch_point = None
        self._dismiss_mouse_until = 0.0
        self.delivery_seen = None
        self.last_sent_id = ""
        self.temporary = ImageView(window)
        self.temporary.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.surface = AppSurface(window)
        self.surface.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.surface.setStyleSheet("background:#121d2d;")
        self.surface.hide()
        self.layout = QVBoxLayout(self.surface)
        self.layout.setContentsMargins(12, 12, 12, 12)
        self.canvas = None
        self.send_button = None
        self.clear_button = None
        self.generation = 0
        self._send_return_pending = None
        self._send_return_timer = QTimer(self)
        self._send_return_timer.setSingleShot(True)
        self._send_return_timer.timeout.connect(self.finish_send_return)
        self.storage_revision = None
        self.gallery_grid = None
        self.gallery_message = None
        self.chores_board = None
        self._chores_next_poll = 0.0
        self._chores_read_revision = 0
        self._gallery_retry_at = 0.0
        self.expiry = QTimer(self)
        self.expiry.setSingleShot(True)
        self.expiry.timeout.connect(self.reconcile)
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(1000)
        self.status_timer.timeout.connect(self.tick)
        self.games = GameCenter(self)
        self.status_timer.start()
        page.opened.connect(self.open_app)
        page.held.connect(self.manage_lock)
        QTimer.singleShot(0, self.tick)

    def notify(self, msg):
        self.window.toast.show_message(msg)

    def submit(self, name, work, done, failed=None):
        if name in self.busy:
            return False
        self.busy.add(name)
        def run():
            try:
                self.completed.emit((name, done, failed, work(), None))
            except Exception as exc:
                try:
                    self.completed.emit((name, done, failed, None, str(exc)))
                except RuntimeError:
                    pass
        (self.game_pool if name == "game-command" else self.pool).submit(run)
        return True

    def complete(self, result):
        name, done, failed, value, err = result
        self.busy.discard(name)
        if err is None:
            done(value)
        elif failed:
            failed(err)

    def refresh_locks(self, callback=None):
        if callback is not None:
            self.lock_callback = callback
        def done(result):
            self.locks = result["locks"]
            self.page.set_locks(self.locks)
            pending, self.lock_callback = self.lock_callback, None
            if pending:
                pending()
        def failed(_):
            if self.lock_callback is not None:
                self.lock_callback = None
                self.notify("App lock status unavailable.")
        self.submit("locks", lambda: self.api.get("/api/apps/locks"), done, failed)

    def page_entered(self):
        self.refresh_locks()

    def open_app(self, key):
        if self.mode or self.temporary.isVisible():
            return
        def opened():
            if self.mode or self.temporary.isVisible() or self.window.current_name != "Apps" or self.window.navigation_locked:
                return
            if self.locks.get(key):
                self.notify("App locked. Hold the icon for two seconds to unlock.")
            elif key == "drawPad":
                self.open_draw()
            elif key == "games":
                self.games.open()
            elif key == "chores":
                self.open_chores()
            else:
                self.open_storage()
        self.refresh_locks(opened)

    def manage_lock(self, key):
        if self.mode or self.temporary.isVisible():
            return
        def manage():
            if self.mode or self.temporary.isVisible() or self.window.current_name != "Apps" or self.window.navigation_locked or self.dialog:
                return
            desired = not self.locks.get(key, False)
            action = "Lock" if desired else "Unlock"
            result = {}
            def verify(code):
                reply = self.api.post("/api/apps/lock", {"app": key, "locked": desired, "code": code})
                result.update(reply)
                return reply.get("valid") is True
            dlg = self.keypad(action + " " + NAMES[key], "Enter Settings Code",
                              parent=self.window, verify_callback=verify)
            self.dialog = dlg
            try:
                if dlg.exec_() == QDialog.Accepted and result.get("valid"):
                    self.locks = result["locks"]
                    self.page.set_locks(self.locks)
                    self.notify(NAMES[key] + (" locked" if desired else " unlocked"))
            finally:
                self.dialog = None
                dlg.deleteLater()
                self.refresh_locks()
        self.refresh_locks(manage)

    def clear_surface(self):
        self._send_return_pending = None
        self._send_return_timer.stop()
        self.generation += 1
        self.gallery_grid = None
        self.gallery_message = None
        self.chores_board = None
        self._chores_next_poll = 0.0
        self.canvas = None
        self.send_button = None
        self.clear_button = None
        while self.layout.count():
            item = self.layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

    def close(self):
        if self.mode == "games":
            self.games.closed()
        if self.mode == "chores" and self.dialog is not None:
            self.dialog.reject()
        self.mode = ""
        if self.canvas:
            self.canvas.reset()
        self.surface.hide()
        self.clear_surface()
        self.window.position_sleep_controls()

    def open_draw(self):
        if self.mode == "draw" and self.canvas is not None:
            return  # a late launcher activation must never clear current ink
        self.clear_surface()
        self.mode = "draw"
        content = QWidget()
        content.setStyleSheet("background:white;")
        row = QHBoxLayout(content)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.canvas = Canvas()
        row.addWidget(self.canvas, 1)
        tools = QWidget()
        tools.setFixedWidth(132)
        tools.setStyleSheet("background:#e9eef5;")
        rail = QVBoxLayout(tools)
        rail.setContentsMargins(8, 8, 8, 8)
        rail.setSpacing(6)
        pens = QButtonGroup(tools)
        for label, width in (("Thin", 4), ("Thick", 16)):
            b = button(label, "#425672", 45)
            b.setToolTip(label + " pencil")
            pen_icon = QPixmap(28, 21)
            pen_icon.fill(Qt.transparent)
            painter = QPainter(pen_icon)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor("white"), 2 if width == 4 else 6, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(5, 15, 23, 5)
            painter.end()
            b.setIcon(QIcon(pen_icon))
            b.setIconSize(QSize(28, 21))
            b.setCheckable(True)
            pens.addButton(b)
            b.setChecked(width == 4)
            b.setStyleSheet(b.styleSheet() + " QPushButton:checked {background:#1877e8;}")
            b.clicked.connect(lambda _, w=width: self.set_pen(w))
            rail.addWidget(b)
        grid = QGridLayout()
        grid.setSpacing(5)
        colors = QButtonGroup(tools)
        for i, color in enumerate(COLORS):
            b = QPushButton()
            b.setFixedSize(44, 40)
            b.setAccessibleName("Eraser (white)" if color == "#ffffff" else color)
            b.setToolTip("Eraser" if color == "#ffffff" else color)
            b.setCheckable(True)
            colors.addButton(b)
            b.setChecked(i == 0)
            b.setStyleSheet(f"QPushButton {{background:{color};border:2px solid #9baac0;border-radius:12px;}}"
                            "QPushButton:checked {border:4px solid #1a73e8;}")
            b.clicked.connect(lambda _, c=color: self.set_color(c))
            grid.addWidget(b, i//2, i%2)
        rail.addLayout(grid)
        undo = button("Undo", "#65758d", 42)
        undo.clicked.connect(self.canvas.undo)
        rail.addWidget(undo)
        rail.addStretch()
        self.clear_button = button("Clear", "#65758d", 46)
        self.clear_button.setToolTip("Clear the entire drawing")
        self.clear_button.clicked.connect(self.clear_canvas)
        rail.addWidget(self.clear_button)
        self.send_button = button("Send", "#1478eb")
        self.send_button.clicked.connect(self.send)
        rail.addWidget(self.send_button)
        close = button("Close", "#d62d46")
        close.clicked.connect(self.close)
        rail.addWidget(close)
        # Move the action cluster approximately one logical inch off the
        # bottom edge. The preferred spacer can shrink on a compact panel.
        rail.addSpacerItem(QSpacerItem(0, 88, QSizePolicy.Minimum, QSizePolicy.Preferred))
        row.addWidget(tools)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.addWidget(content)
        self.window.position_sleep_controls()

    def clear_canvas(self):
        if self.canvas is not None and self.canvas.isEnabled():
            # Blank slate: discard all unsent ink and its undo history, but
            # preserve the selected pen and color. Nothing leaves RAM.
            self.canvas.reset()

    def set_pen(self, width):
        if self.canvas:
            self.canvas.width_px = width

    def set_color(self, color):
        if self.canvas:
            self.canvas.color = QColor(color)

    def send(self):
        if not self.canvas or not self.canvas.dirty or "send" in self.busy or self._send_return_pending:
            return
        generation = self.generation
        snapshot = QImage(self.canvas.image)
        self.canvas.end_stroke()
        self.canvas.setEnabled(False)
        self.send_button.setEnabled(False)
        self.clear_button.setEnabled(False)
        def work():
            # PNG compression and base64 encoding can be substantial on a Pi.
            # The GUI thread owns widgets only, and this worker owns the snapshot.
            return self.api.post("/api/apps/send", {"image": encode_image(snapshot)}, timeout=6)
        def done(response):
            drawing_id = response.get("id") if isinstance(response, dict) else None
            if not drawing_id or response.get("ok") is not True:
                failed("Drawing send was not confirmed.")
                return
            self.last_sent_id = drawing_id
            if generation == self.generation and self.canvas:
                # Leave the disabled editor behind until the local inbox has
                # caught up, then select Thermostat beneath the presentation.
                # A slow/unavailable status endpoint must not trap the sender.
                self._send_return_pending = (generation, drawing_id)
                if drawing_id in self.ids:
                    self.finish_send_return()
                else:
                    self._send_return_timer.start(2500)
            self.tick()
        def failed(error):
            if generation == self.generation and self.send_button:
                self.canvas.setEnabled(True)
                self.send_button.setEnabled(True)
                self.clear_button.setEnabled(True)
            self.notify(error)
        if not self.submit("send", work, done, failed):
            self.canvas.setEnabled(True)
            self.send_button.setEnabled(True)
            self.clear_button.setEnabled(True)

    def finish_send_return(self):
        """Select the sender's underlying page, never interrupt a camera trigger."""
        pending, self._send_return_pending = self._send_return_pending, None
        self._send_return_timer.stop()
        if not pending or pending[0] != self.generation or self.mode != "draw" or not self.canvas:
            return
        w = self.window
        if w.camera_trigger_active():
            # CameraController.finish restores its prior page. Change only the
            # saved return target; do not navigate away from the active camera.
            if w.camera_controller.prior == "Apps":
                w.camera_controller.prior = "Thermostat"
                self.close()
        elif w.current_name == "Apps":
            # The live overlay is independent of the app editor and stays up
            # for its original receipt window, or until the user dismisses it.
            w.set_page("Thermostat", force=True)

    def section(self, title, back):
        self.clear_surface()
        self.layout.setContentsMargins(18, 18, 18, 18)
        w = QWidget()
        root = QVBoxLayout(w)
        bar = QHBoxLayout()
        label = QLabel(title)
        label.setStyleSheet("color:white;font-size:26px;font-weight:800;")
        bar.addWidget(label, 1)
        b = button("Back", "#425672", 46)
        b.clicked.connect(back)
        bar.addWidget(b)
        root.addLayout(bar)
        self.layout.addWidget(w)
        return root

    def open_chores(self):
        self.mode = "chores"
        self.clear_surface()
        self.layout.setContentsMargins(12, 12, 12, 12)
        self.chores_board = ChoresBoard(self.close, self.decide_chore)
        self.layout.addWidget(self.chores_board)
        self.window.position_sleep_controls()
        self.reconcile()
        self.refresh_chores()

    def refresh_chores(self):
        # No worker, upstream traffic or repaint when the board is closed,
        # asleep, thermally protected, or covered by a priority overlay.
        if (self.mode != "chores" or self.chores_board is None or
                not self.surface.isVisible() or "chores" in self.busy or
                "chore-decision" in self.busy or self.dialog is not None or
                getattr(self.window, "_display_sleeping", False) or
                getattr(self.window, "_thermal_protection_active", False) or
                self.window.camera_trigger_active() or
                time.monotonic() < self._chores_next_poll):
            return
        generation = self.generation
        revision = self._chores_read_revision
        self._chores_next_poll = time.monotonic() + 15.0

        def current():
            return self.generation == generation and self.mode == "chores" and self.chores_board is not None

        def done(payload):
            if not current():
                return
            if isinstance(payload, dict) and payload.get("locked"):
                self.close()
                self.refresh_locks()
                self.notify("Chores is locked.")
                return
            if (revision == self._chores_read_revision and "chore-decision" not in self.busy
                    and self.dialog is None):
                self.chores_board.apply(payload)

        def failed(_error):
            if (current() and revision == self._chores_read_revision and
                    "chore-decision" not in self.busy and self.dialog is None):
                self.chores_board.failed("Family Center unavailable. Reconnecting…")

        self.submit("chores", self.api.family_center_chores, done, failed)

    def decide_chore(self, kid_id, item, decision):
        # A shared wall panel must not let a child confirm their own request.
        # Collect the existing settings PIN; only the backend verifies it and
        # submits the authenticated parent decision. No upstream calls on cancel.
        if (self.mode != "chores" or self.chores_board is None or self.dialog is not None or
                "chore-decision" in self.busy or not self.surface.isVisible() or
                self.window.navigation_locked or self.window.camera_trigger_active() or
                getattr(self.window, "_display_sleeping", False) or
                getattr(self.window, "_thermal_protection_active", False)):
            return
        generation = self.generation
        board = self.chores_board

        def current():
            return self.mode == "chores" and self.generation == generation and self.chores_board is board

        board.set_action_busy(True)
        title = ("Send Chore Back" if decision == "reject" else
                 "Confirm N/A" if item.get("pending_kind") == "skip" else "Confirm Done")
        dlg = self.keypad(title, "Enter Settings Code", parent=self.window)
        # The existing full-size keypad is 560px tall. Fit this approval
        # prompt on the 480px panel without changing any other PIN dialog.
        if self.window.height() < 560:
            dlg.code_display.setFixedHeight(105)
            dlg.layout().setContentsMargins(16, 12, 16, 12)
            dlg.layout().setSpacing(8)
            dlg.setFixedHeight(min(470, self.window.height() - 8))
        self.dialog = dlg
        code = ""
        try:
            if dlg.exec_() == QDialog.Accepted:
                code = dlg.result_code
        finally:
            self.dialog = None
            dlg.deleteLater()
        if not current():
            return
        if (not code or not self.surface.isVisible() or self.window.navigation_locked or
                self.window.camera_trigger_active() or getattr(self.window, "_display_sleeping", False) or
                getattr(self.window, "_thermal_protection_active", False)):
            board.set_action_busy(False)
            self._chores_next_poll = 0.0
            self.refresh_chores()
            return
        # Ignore any passive poll started before this mutation, even if
        # it finishes just after the acknowledgement.
        self._chores_read_revision += 1
        payload = {"kid_id": kid_id, "assignment_id": item.get("id"), "pending_kind": item.get("pending_kind"),
                   "scheduled_date": item.get("scheduled_date"), "decision": decision, "code": code}
        def refresh_after():
            if current():
                board.set_action_busy(False)
                self._chores_next_poll = 0.0
                self.refresh_chores()

        def done(reply):
            if not current():
                return
            if isinstance(reply, dict) and reply.get("locked"):
                self.close()
                self.refresh_locks()
                self.notify(reply.get("error") or "Chores is locked.")
                return
            if (isinstance(reply, dict) and reply.get("ok") is True and
                    reply.get("assignment_id") == item.get("id") and reply.get("kid_id") == kid_id and
                    reply.get("state") in ("completed", "pending", "waived")):
                state = reply["state"]
                board.apply_decision(kid_id, item["id"], state)
                self.notify("Sent back" if state == "pending" else "N/A confirmed" if state == "waived" else "Done confirmed")
            else:
                self.notify(str((reply or {}).get("error") or "Could not confirm the chore decision.")[:180]
                            if isinstance(reply, dict) else "Could not confirm the chore decision.")
            refresh_after()

        def failed(_):
            if current():
                self.notify("Could not confirm the chore decision. Refreshing chores.")
                refresh_after()
        if not self.submit("chore-decision", lambda: self.api.family_center_chore_decision(payload), done, failed):
            refresh_after()

    def open_storage(self):
        self.mode = "storage"
        root = self.section("Storage", self.close)
        name = "Draw Pad Storage"
        tile = QPushButton()
        style_app_tile(tile, name)
        tile.setIcon(QIcon(app_icon("drawPad")))
        tile.setToolTip(name)
        tile.clicked.connect(self.open_history)
        col = QVBoxLayout()
        col.addWidget(tile, 0, Qt.AlignHCenter)
        col.addWidget(app_tile_label(name))
        row = QHBoxLayout()
        row.addStretch()
        row.addLayout(col)
        row.addStretch()
        root.addStretch(1)
        root.addLayout(row)
        root.addStretch(2)
        self.window.position_sleep_controls()

    def open_history(self):
        self.mode = "history"
        root = self.section("Draw Pad Storage", self.open_storage)
        self.storage_revision = None
        self._gallery_retry_at = 0.0
        self.gallery_message = QLabel("Loading drawings…")
        self.gallery_message.setStyleSheet("color:#bdcde0;font-size:18px;")
        root.addWidget(self.gallery_message)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea {border:0;}")
        content = QWidget()
        self.gallery_grid = QGridLayout(content)
        self.gallery_grid.setContentsMargins(0,0,0,0)
        self.gallery_grid.setSpacing(10)
        self.gallery_grid.setAlignment(Qt.AlignTop)
        scroll.setWidget(content)
        root.addWidget(scroll,1)
        self.render_history()
        self.window.position_sleep_controls()

    def clear_gallery_tiles(self):
        if self.gallery_grid is None:
            return
        while self.gallery_grid.count():
            item = self.gallery_grid.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

    def render_history(self):
        if self.mode != "history" or self.gallery_grid is None or "history" in self.busy:
            return
        revision = (self.instance,tuple(self.ids))
        if revision == self.storage_revision or time.monotonic()<self._gallery_retry_at:
            return
        self._gallery_retry_at = time.monotonic()+3
        generation = self.generation
        def load():
            # One authenticated local call replaces ten separate image requests.
            # Decode thumbnail-sized images only, away from the UI thread.
            data = self.api.get("/api/apps/gallery",timeout=6)
            if not data.get("ok"):
                raise ValueError(data.get("error") or "Gallery unavailable")
            ids = (data.get("ids") or [])[:10]
            by_id = {item.get("id"):item.get("thumbnail") for item in data.get("items",[])}
            thumbnails = []
            for drawing_id in ids:
                try:
                    image = decode_image(by_id.get(drawing_id))
                    if not image.isNull():
                        image = image.scaled(170,110,Qt.KeepAspectRatio,Qt.SmoothTransformation)
                except (ValueError,TypeError):
                    image = QImage()
                thumbnails.append((drawing_id,image))
            return (data.get("instance",""),tuple(ids)),thumbnails
        def done(result):
            if self.mode!="history" or generation!=self.generation:
                return
            self.storage_revision,items = result
            self.clear_gallery_tiles()
            self.gallery_message.setText(
                f"{len(items)} drawing{'s' if len(items)!=1 else ''} · newest first"
                if items else "No drawings received or sent since the service started.")
            columns = max(2,min(5,(self.window.width()-64)//170))
            thumb_width = min(170,max(96,(self.window.width()-80-10*(columns-1))//columns-20))
            for col in range(columns):
                self.gallery_grid.setColumnStretch(col,1)
            for n,(drawing_id,image) in enumerate(items):
                b = button("" if not image.isNull() else "Open drawing","#29394d",142)
                b.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Fixed)
                b.setAccessibleName("Newest drawing" if n==0 else f"Drawing {n+1}")
                b.setToolTip("Newest drawing" if n==0 else "Open drawing")
                if not image.isNull():
                    b.setIcon(QIcon(QPixmap.fromImage(image)))
                    b.setIconSize(QSize(thumb_width,110))
                if n==0:
                    b.setStyleSheet(b.styleSheet()+" QPushButton {border:2px solid #51acff;}")
                b.clicked.connect(lambda _,i=drawing_id:self.open_saved(i))
                self.gallery_grid.addWidget(b,n//columns,n%columns)
        def failed(error):
            if self.mode=="history" and generation==self.generation:
                self.storage_revision = None
                self._gallery_retry_at = time.monotonic()+5
                detail = str(error).lower()
                if "locked" in detail or "403" in detail or "forbidden" in detail:
                    self.clear_gallery_tiles()
                    self.gallery_message.setText("Storage is locked.")
                else:
                    self.gallery_message.setText("Could not load drawings. Retrying…")
        self.submit("history",load,done,failed)

    def open_saved(self, drawing_id):
        generation = self.generation
        def done(result):
            if generation != self.generation or self.mode != "history":
                return
            self.mode = "saved"
            self.clear_surface()
            self.layout.setContentsMargins(0, 0, 0, 0)
            w = QWidget()
            w.setStyleSheet("background:white;")
            root = QVBoxLayout(w)
            view = ImageView(w)
            view.set_image(result["image"])
            root.addWidget(view, 1)
            view.show()
            row = QHBoxLayout()
            row.addStretch()
            b = button("✕", "#d62d46")
            b.setFixedWidth(76)
            b.clicked.connect(self.open_history)
            row.addWidget(b)
            root.addLayout(row)
            self.layout.addWidget(w)
            self.window.position_sleep_controls()
        def load():
            image = decode_image(self.api.get("/api/apps/image?id="+drawing_id,timeout=5).get("image"))
            if image.isNull():
                raise ValueError("Drawing no longer available.")
            return {"image":image}
        self.submit("saved", load, done,
                    lambda _: self.notify("Drawing no longer available."))

    def tick(self):
        # RAM-only local snapshots are faster while a game is in view. Keep the
        # original one-second cadence for all other apps and sleeping panels.
        active_game = (self.mode == "games" and self.surface.isVisible()
                       and self.games.match.get("phase") in ("active", "finished")
                       and not self.window.camera_trigger_active()
                       and not getattr(self.window, "_display_sleeping", False)
                       and not getattr(self.window, "_thermal_protection_active", False))
        interval = 350 if active_game else 1000
        if self.status_timer.interval() != interval:
            self.status_timer.setInterval(interval)
        if getattr(self.window, "_thermal_protection_active", False):
            self.reconcile()
            return
        loaded_id = self.loaded_id
        instance = self.instance
        def read():
            observed = time.monotonic()
            data = self.api.get("/api/apps/status")
            data["_observed"] = observed
            ids = data.get("ids") or []
            if ids and data.get("remaining", 0) > 0 and (ids[0] != loaded_id or data.get("instance") != instance):
                try:
                    data["image"] = decode_image(self.api.get("/api/apps/image?id="+ids[0]+"&live=1").get("image"))
                except Exception:
                    pass
            return data
        self.submit("poll", read, self.apply_status)
        if self.mode == "history":
            self.render_history()
        self.reconcile()
        if self.mode == "chores":
            self.refresh_chores()

    def apply_status(self, data):
        if "gameMatch" in data:
            self.games.update(data["gameMatch"], data.get("_observed"))
        instance = data.get("instance", "")
        if instance != self.instance:
            self.loaded_id = ""
            self.dismissed_id = ""
            self.delivery_seen = None
            self.deadline = 0.0
        self.instance = instance
        self.ids = data.get("ids") or []
        if self.ids and self.ids[0] == self.dismissed_id:
            # The inbox still advertises the original 60-second receive window.
            # A local dismissal must survive ordinary and in-flight poll replies.
            self.loaded_id = self.dismissed_id
            self.deadline = 0.0
            self.expiry.stop()
        elif data.get("image") and self.ids and self.temporary.set_image(data["image"]):
            self.loaded_id = self.ids[0]
            remaining = min(60, max(0, data.get("remaining", 0)))
            self.deadline = time.monotonic() + remaining
            self.expiry.start(max(1, round(remaining * 1000) + 1))
            w = self.window
            if (w._display_sleeping and not w._manual_sleep_touch_only and
                    not w.navigation_locked and not w._thermal_protection_active):
                self.auto_wake = True
                w.wake_display_screen(source="draw-pad")
        elif not self.ids or self.ids[0] != self.loaded_id or data.get("remaining", 0) <= 0:
            self.deadline = 0.0
        delivery = data.get("delivery") or {}
        if delivery and not delivery.get("pending") and delivery.get("id") != self.delivery_seen:
            self.delivery_seen = delivery.get("id")
            if self.window.current_name == "Apps" or delivery.get("id") == self.last_sent_id:
                if not delivery.get("total"):
                    self.pending_notice = "Drawing displayed locally. No other screens found."
                elif delivery.get("delivered") != delivery.get("total"):
                    self.pending_notice = f"Drawing sent to {delivery.get('delivered', 0)} of {delivery.get('total', 0)} peers."
        self.reconcile()
        if self._send_return_pending and self._send_return_pending[1] in self.ids:
            self.finish_send_return()
        if self.mode == "history":
            self.render_history()

    def overlay_requested(self):
        w = self.window
        return (self.deadline > time.monotonic() and not w.camera_trigger_active()
                and not w.photo_frame_interrupted() and not w.assistant_overlay.is_active())

    def dismiss_presentation(self):
        """Dismiss this panel's live presentation, not its stored drawing."""
        if not self.temporary.isVisible() or not self.loaded_id or not self.overlay_requested():
            return
        self.dismissed_id = self.loaded_id
        self.deadline = 0.0
        self.expiry.stop()
        # A deliberate touch is user activity. If the announcement woke an
        # automatically sleeping screen, let its usual idle timer sleep it again.
        self.auto_wake = False
        now = time.monotonic()
        self.window._last_user_activity_at = now
        self.window._last_motion_activity_at = now
        self.reconcile()
        self.window.position_sleep_controls()

    def suppress_dismissal_mouse_copy(self, event, now):
        """Some touch drivers also generate a mouse click at the tap location."""
        kind = event.type()
        if kind == QEvent.TouchBegin:
            self._dismiss_touch_point = None
            self._dismiss_mouse_until = 0.0
            return False
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick):
            return False
        if self._dismiss_touch_point is None or now >= self._dismiss_mouse_until:
            return False
        if (event.globalPos() - self._dismiss_touch_point).manhattanLength() > 24:
            return False
        event.accept()
        return True

    def handle_presentation_input(self, event, now):
        """Consume the complete tap before uncovering the previous screen."""
        kind = event.type()
        if kind not in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd, QEvent.TouchCancel,
                        QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseMove,
                        QEvent.MouseButtonDblClick):
            return False
        event.accept()
        if not self.temporary.isVisible() or not self.overlay_requested():
            self._presentation_press = None
            self._presentation_touch_point = None
            return True
        identity = (self.instance, self.loaded_id)
        if kind == QEvent.TouchBegin:
            self._presentation_press = ("touch", identity)
            self._presentation_touch_point = self.window._touch_global_point(event)
        elif kind == QEvent.TouchUpdate and self._presentation_press == ("touch", identity):
            point = self.window._touch_global_point(event)
            if point is not None:
                self._presentation_touch_point = point
        elif kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
            if event.button() == Qt.LeftButton and (not self._presentation_press or
                    self._presentation_press[0] != "touch"):
                self._presentation_press = ("mouse", identity)
        elif kind == QEvent.TouchCancel:
            self._presentation_press = None
            self._presentation_touch_point = None
        elif kind == QEvent.TouchEnd:
            pressed = self._presentation_press
            point = self.window._touch_global_point(event)
            if point is None:
                point = self._presentation_touch_point
            self._presentation_press = None
            self._presentation_touch_point = None
            if pressed == ("touch", identity):
                if point is not None:
                    self._dismiss_touch_point = point
                    self._dismiss_mouse_until = now + 0.28
                self.dismiss_presentation()
        elif kind == QEvent.MouseButtonRelease:
            if self._presentation_press == ("mouse", identity) and event.button() == Qt.LeftButton:
                self._presentation_press = None
                self.dismiss_presentation()
        return True

    def route_canvas_input(self, obj, event):
        """Route parent-targeted/captured ink events before global button hit tests."""
        canvas = self.canvas
        if not canvas or obj is canvas or not self.editor_active():
            return False  # correctly addressed events use Canvas's native path
        if not isinstance(obj,QWidget) or (obj is not self.window and not self.window.isAncestorOf(obj)):
            return False
        kind = event.type()
        if kind in (QEvent.TouchBegin,QEvent.TouchUpdate,QEvent.TouchEnd,QEvent.TouchCancel):
            def mapper(point):
                global_pos = point.screenPos()
                origin = canvas.mapToGlobal(QPoint(0,0))
                return global_pos-QPointF(origin)
            points = event.touchPoints()
            if canvas._touch_id is not None or (kind==QEvent.TouchBegin and points and
                    canvas.rect().contains(mapper(points[0]).toPoint())):
                return canvas.handle_touch(event,mapper)
        elif kind in (QEvent.MouseButtonPress,QEvent.MouseButtonDblClick,QEvent.MouseMove,QEvent.MouseButtonRelease):
            point = QPointF(canvas.mapFromGlobal(event.globalPos()))
            if canvas._mouse_down or canvas._touch_id is not None or (
                    canvas.rect().contains(point.toPoint()) and kind != QEvent.MouseMove):
                return canvas.handle_mouse(event,point)
        return False

    def drawing_input(self, obj):
        return isinstance(obj, Canvas) or obj is self.temporary

    def owns_display(self):
        return self.temporary.isVisible() or self.surface.isVisible()

    def editor_active(self):
        return self.mode in ("draw", "games") and self.surface.isVisible() and not self.temporary.isVisible()

    def reconcile(self, *, force_layer=False):
        w = self.window
        self.games.reconcile_banner()
        bounds = w.rect()
        if self.surface.geometry() != bounds:
            self.surface.setGeometry(bounds)
        if self.temporary.geometry() != bounds:
            self.temporary.setGeometry(bounds)
        if self.mode and w.navigation_locked:
            self.close()
            return
        show_temp = self.overlay_requested()
        # Do not paint the editor underneath an incoming image. It stays in
        # RAM and comes back unchanged when the presentation finishes.
        show_surface = bool(not show_temp and self.mode and w.current_name == "Apps"
                            and not w.camera_trigger_active() and not w.photo_frame_interrupted()
                            and not w.assistant_overlay.is_active())
        was_surface = self.surface.isVisible()
        if not show_surface and self.mode == "chores" and self.dialog is not None:
            self.dialog.reject()
        if not show_surface and self.canvas is not None:
            self.canvas.end_stroke()
        if self.surface.isHidden() == show_surface:
            self.surface.setVisible(show_surface)
        fast_game = show_surface and self.mode == "games" and self.games.match.get("phase") in ("active", "finished")
        interval = 350 if fast_game else 1000
        if self.status_timer.interval() != interval:
            self.status_timer.setInterval(interval)
        if show_surface and (not was_surface or force_layer):
            self.surface.raise_()
            if not was_surface and self.mode == "chores":
                self._chores_next_poll = 0.0
        if show_temp:
            if w.current_name == "House":
                house = w.pages.get("House")
                if house is not None and house.idle.isActive():
                    house.idle.stop()
                    self.house_idle_paused = True
            if not self.temporary.isVisible():
                w.pause_photo_frame_for_interruption()
                self.temporary.show()
                self.temporary.raise_()
            elif force_layer:
                # Other overlay/chrome reconciliation may have moved a sibling.
                w.pause_photo_frame_for_interruption()
                self.temporary.raise_()
        else:
            was = self.temporary.isVisible()
            if not self.temporary.isHidden():
                self._presentation_press = None
                self._presentation_touch_point = None
                self.temporary.hide()
            if was and not w.camera_trigger_active() and not w.photo_frame_interrupted() and not w.assistant_overlay.is_active():
                if self.house_idle_paused and w.current_name == "House":
                    w.pages["House"].idle.start()
                self.house_idle_paused = False
                w.resume_photo_frame_after_interruption()
                w._last_user_activity_at = time.monotonic()
                w._last_motion_activity_at = time.monotonic()
            if self.deadline <= time.monotonic():
                if not self.temporary.image.isNull():
                    self.temporary.image = QImage()
                if w.camera_trigger_active():
                    return
                if self.pending_notice and not w.photo_frame_interrupted():
                    self.notify(self.pending_notice)
                    self.pending_notice = None
                if self.auto_wake and not w.assistant_overlay.is_active() and not w.modal_interaction_active():
                    if w._display_sleeping:
                        self.auto_wake = False
                    elif not w.photo_frame_interrupted():
                        self.auto_wake = False
                        w.enter_display_sleep()
