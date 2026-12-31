"""Touchscreen Apps launcher, Draw Pad, Storage and temporary drawing layer."""
from __future__ import annotations

import base64
import time
from concurrent.futures import ThreadPoolExecutor

from PyQt5.QtCore import QByteArray, QBuffer, QEvent, QIODevice, QPointF, QRectF, QSize, Qt, QTimer, QObject, pyqtSignal
from PyQt5.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPen, QPixmap, QFont
from PyQt5.QtWidgets import (QApplication, QButtonGroup, QDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                             QScrollArea, QVBoxLayout, QWidget)

NAMES = {"drawPad": "Draw Pad", "storage": "Storage"}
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
    a, b = ("#5ac8ff", "#1461e8") if key == "drawPad" else ("#c09aff", "#7540da")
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


class AppsPage(QWidget):
    requestToast = pyqtSignal(str)
    requestAssign = pyqtSignal(str, object, str)
    configChanged = pyqtSignal()
    opened = pyqtSignal(str)
    held = pyqtSignal(str)

    def __init__(self, hold_button):
        super().__init__()
        self.tiles = {}
        row = QHBoxLayout()
        row.setSpacing(32)
        row.addStretch()
        for key, name in NAMES.items():
            tile = hold_button(name, hold_ms=2000)
            tile.setFixedSize(184, 175)
            tile.setIconSize(QSize(104, 104))
            tile.setStyleSheet("QPushButton {background:rgba(120,150,185,25);color:white;"
                               "border:1px solid rgba(180,200,230,65);border-radius:22px;"
                               "font-size:20px;font-weight:700;padding:10px;}"
                               "QPushButton:pressed {background:rgba(140,170,205,90);}")
            # A custom icon and centered label are painted in the subclass-free
            # button via its icon; use an icon-only tile with a separate label.
            tile.setText("")
            tile.setAccessibleName(name)
            tile.setToolTip(name + " — hold for two seconds to manage lock")
            tile.clicked.connect(lambda _=False, k=key: self.opened.emit(k))
            tile.held.connect(lambda k=key: self.held.emit(k))
            col = QVBoxLayout()
            col.addWidget(tile, 0, Qt.AlignHCenter)
            label = QLabel(name)
            label.setStyleSheet("color:white;font-size:21px;font-weight:700;")
            label.setAlignment(Qt.AlignCenter)
            col.addWidget(label)
            row.addLayout(col)
            self.tiles[key] = (tile, label)
        row.addStretch()
        root = QVBoxLayout(self)
        root.addStretch(1)
        root.addLayout(row)
        root.addStretch(2)
        self.set_locks({})
    
    def set_locks(self, locks):
        for key, (tile, label) in self.tiles.items():
            locked = locks.get(key) is True
            tile.setIcon(QIcon(app_icon(key, locked)))
            label.setText(NAMES[key] + (" · Locked" if locked else ""))

    def sync(self, config, thermostat):
        pass

    def poll(self):
        pass


class Canvas(QWidget):
    """Constant-size raster, single finger or mouse, bounded undo in RAM."""
    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.image = QImage(1280, 800, QImage.Format_RGB32)
        self.color = QColor(COLORS[0])
        self.width_px = 4
        self.last = None
        self.undo_stack = []
        self.dirty = False
        self.reset()

    def reset(self):
        self.last = None
        self.undo_stack.clear()
        self.image.fill(Qt.white)
        self.dirty = False
        self.update()

    def undo(self):
        if self.undo_stack:
            self.image, self.dirty = self.undo_stack.pop()
            self.last = None
            self.update()

    def image_rect(self):
        size = self.image.size()
        size.scale(self.size(), Qt.KeepAspectRatio)
        return QRectF((self.width()-size.width())/2, (self.height()-size.height())/2,
                      size.width(), size.height())

    def position(self, point):
        rect = self.image_rect()
        return QPointF(max(0, min(1279, (point.x()-rect.x()) * 1280 / max(1, rect.width()))),
                       max(0, min(799, (point.y()-rect.y()) * 800 / max(1, rect.height()))))

    def stroke(self, point, start=False):
        pt = self.position(point)
        if start:
            self.undo_stack.append((self.image.copy(), self.dirty))
            self.undo_stack = self.undo_stack[-3:]
            self.last = pt
        if self.last is None:
            return
        p = QPainter(self.image)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(self.color, self.width_px, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if self.last == pt:
            p.drawPoint(pt)
        else:
            p.drawLine(self.last, pt)
        p.end()
        self.last = pt
        self.dirty = True
        self.update()

    def event(self, event):
        kind = event.type()
        if kind in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd, QEvent.TouchCancel):
            points = event.touchPoints()
            if points and kind in (QEvent.TouchBegin, QEvent.TouchUpdate):
                self.stroke(points[0].pos(), kind == QEvent.TouchBegin)
            if kind in (QEvent.TouchEnd, QEvent.TouchCancel):
                self.last = None
            event.accept()
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.stroke(event.localPos(), True)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self.stroke(event.localPos())

    def mouseReleaseEvent(self, event):
        self.last = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.white)
        p.drawImage(self.image_rect(), self.image)

    def encode(self):
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.WriteOnly)
        if not self.image.save(buffer, "PNG"):
            raise ValueError("Could not encode drawing.")
        buffer.close()
        return base64.b64encode(bytes(data)).decode("ascii")


class ImageView(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.image = QImage()
        self.setStyleSheet("background:white;")
        self.hide()

    def event(self, event):
        if event.type() in (QEvent.TouchBegin, QEvent.TouchUpdate, QEvent.TouchEnd, QEvent.TouchCancel,
                            QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseMove,
                            QEvent.MouseButtonDblClick):
            event.accept()
            return True
        return super().event(event)

    def set_image(self, data):
        image = QImage.fromData(base64.b64decode(data), "PNG")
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


class AppsController(QObject):
    completed = pyqtSignal(object)

    def __init__(self, window, page, keypad):
        super().__init__(window)
        self.window, self.page, self.keypad = window, page, keypad
        self.api = window.api
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="apps-ui")
        self.completed.connect(self.complete)
        self.destroyed.connect(lambda *_: self.pool.shutdown(wait=False, cancel_futures=True))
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
        self.deadline = 0.0
        self.delivery_seen = None
        self.temporary = ImageView(window)
        self.temporary.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.surface = QWidget(window)
        self.surface.setStyleSheet("background:#121d2d;")
        self.surface.hide()
        self.layout = QVBoxLayout(self.surface)
        self.layout.setContentsMargins(12, 12, 12, 12)
        self.canvas = None
        self.send_button = None
        self.generation = 0
        self.storage_revision = None
        self.expiry = QTimer(self)
        self.expiry.setSingleShot(True)
        self.expiry.timeout.connect(self.reconcile)
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(1000)
        self.status_timer.timeout.connect(self.tick)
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
        self.pool.submit(run)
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
        def opened():
            if self.window.current_name != "Apps" or self.window.navigation_locked:
                return
            if self.locks.get(key):
                self.notify("App locked. Hold the icon for two seconds to unlock.")
            elif key == "drawPad":
                self.open_draw()
            else:
                self.open_storage()
        self.refresh_locks(opened)

    def manage_lock(self, key):
        def manage():
            if self.window.current_name != "Apps" or self.window.navigation_locked or self.dialog:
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
        self.generation += 1
        self.canvas = None
        self.send_button = None
        while self.layout.count():
            item = self.layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

    def close(self):
        self.mode = ""
        if self.canvas:
            self.canvas.reset()
        self.surface.hide()
        self.clear_surface()
        self.window.position_sleep_controls()

    def open_draw(self):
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
        self.send_button = button("Send", "#1478eb")
        self.send_button.clicked.connect(self.send)
        rail.addWidget(self.send_button)
        close = button("Close", "#d62d46")
        close.clicked.connect(self.close)
        rail.addWidget(close)
        row.addWidget(tools)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.addWidget(content)
        self.window.position_sleep_controls()

    def set_pen(self, width):
        if self.canvas:
            self.canvas.width_px = width

    def set_color(self, color):
        if self.canvas:
            self.canvas.color = QColor(color)

    def send(self):
        if not self.canvas or not self.canvas.dirty or "send" in self.busy:
            return
        generation = self.generation
        try:
            image = self.canvas.encode()
        except Exception as exc:
            self.notify(str(exc))
            return
        self.send_button.setEnabled(False)
        def done(response):
            if generation == self.generation and self.canvas:
                self.canvas.reset()
                self.send_button.setEnabled(True)
            self.tick()
        def failed(error):
            if generation == self.generation and self.send_button:
                self.send_button.setEnabled(True)
            self.notify(error)
        self.submit("send", lambda: self.api.post("/api/apps/send", {"image": image}, timeout=6), done, failed)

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

    def open_storage(self):
        self.mode = "storage"
        root = self.section("Storage", self.close)
        b = button("Draw Pad", "#7540da", 80)
        b.clicked.connect(self.open_history)
        root.addWidget(b)
        root.addStretch()
        self.window.position_sleep_controls()

    def open_history(self):
        self.mode = "history"
        self.storage_revision = None
        self.render_history()
        self.window.position_sleep_controls()

    def render_history(self):
        revision = (self.instance, tuple(self.ids))
        if revision == self.storage_revision or "history" in self.busy:
            return
        self.storage_revision = revision
        root = self.section("Draw Pad · Received drawings", self.open_storage)
        if not self.ids:
            label = QLabel("No drawings received yet.")
            label.setStyleSheet("color:#bdcde0;font-size:20px;")
            root.addWidget(label)
            root.addStretch()
            return
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea {border:0;}")
        content = QWidget()
        grid = QGridLayout(content)
        grid.setSpacing(10)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)
        ids = list(self.ids)
        generation = self.generation
        def load():
            return [(i, self.api.get("/api/apps/image?id="+i).get("image")) for i in ids]
        def done(items):
            if self.mode != "history" or generation != self.generation:
                return
            for n, (drawing_id, data) in enumerate(items):
                if not data:
                    continue
                pix = QPixmap()
                if not pix.loadFromData(base64.b64decode(data), "PNG"):
                    continue
                b = button("Newest" if n == 0 else "", "#29394d", 120)
                b.setIcon(QIcon(pix.scaled(200, 110, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
                b.setIconSize(QSize(200, 110))
                b.clicked.connect(lambda _, i=drawing_id: self.open_saved(i))
                grid.addWidget(b, n//3, n%3)
        def failed(_):
            if self.mode == "history" and generation == self.generation:
                self.storage_revision = None
        self.submit("history", load, done, failed)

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
        self.submit("saved", lambda: self.api.get("/api/apps/image?id="+drawing_id), done,
                    lambda _: self.notify("Drawing no longer available."))

    def tick(self):
        if getattr(self.window, "_thermal_protection_active", False):
            self.reconcile()
            return
        loaded_id = self.loaded_id
        instance = self.instance
        def read():
            data = self.api.get("/api/apps/status")
            ids = data.get("ids") or []
            if ids and data.get("remaining", 0) > 0 and (ids[0] != loaded_id or data.get("instance") != instance):
                try:
                    data["image"] = self.api.get("/api/apps/image?id="+ids[0]+"&live=1").get("image")
                except Exception:
                    pass
            return data
        self.submit("poll", read, self.apply_status)
        if self.mode == "history":
            self.render_history()
        self.reconcile()

    def apply_status(self, data):
        instance = data.get("instance", "")
        if instance != self.instance:
            self.loaded_id = ""
            self.delivery_seen = None
            self.deadline = 0.0
        self.instance = instance
        self.ids = data.get("ids") or []
        if data.get("image") and self.ids and self.temporary.set_image(data["image"]):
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
            if self.window.current_name == "Apps":
                if not delivery.get("total"):
                    self.pending_notice = "Drawing displayed locally. No other thermostats found."
                elif delivery.get("delivered") != delivery.get("total"):
                    self.pending_notice = f"Drawing sent to {delivery.get('delivered', 0)} of {delivery.get('total', 0)} peers."
        self.reconcile()

    def overlay_requested(self):
        w = self.window
        return (self.deadline > time.monotonic() and not w.camera_trigger_active()
                and not w.photo_frame_interrupted() and not w.assistant_overlay.is_active())

    def drawing_input(self, obj):
        return isinstance(obj, Canvas) or obj is self.temporary

    def owns_display(self):
        return self.temporary.isVisible() or self.surface.isVisible()

    def reconcile(self):
        w = self.window
        self.surface.setGeometry(w.rect())
        self.temporary.setGeometry(w.rect())
        if self.mode and w.navigation_locked:
            self.close()
            return
        show_surface = bool(self.mode and w.current_name == "Apps" and not w.camera_trigger_active()
                            and not w.photo_frame_interrupted() and not w.assistant_overlay.is_active())
        show_temp = self.overlay_requested()
        if not show_surface and self.canvas is not None:
            self.canvas.last = None
        self.surface.setVisible(show_surface)
        if show_surface:
            self.surface.raise_()
        if show_temp:
            if w.current_name == "House":
                house = w.pages.get("House")
                if house is not None and house.idle.isActive():
                    house.idle.stop()
                    self.house_idle_paused = True
            w.pause_photo_frame_for_interruption()
            self.temporary.show()
            self.temporary.raise_()
        else:
            was = self.temporary.isVisible()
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
