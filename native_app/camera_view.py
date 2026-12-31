"""Lightweight paged HA snapshot view. All I/O and image decoding off Qt's UI thread."""
from concurrent.futures import ThreadPoolExecutor
import time
import json
import threading
from urllib.parse import quote
from urllib.request import Request, urlopen

from PyQt5.QtCore import QObject, QTimer, Qt, QRectF, QSize, QBuffer, QByteArray, QIODevice, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QImage, QImageReader, QPainter, QPen, QFontMetrics
from PyQt5.QtWidgets import QWidget, QHBoxLayout, QVBoxLayout, QGridLayout, QLabel, QSizePolicy, QAbstractButton
from widgets import RoundButton, IconCircle
from theme import font
import camera_config as cc
from camera_backend import MAX_IMAGE_BYTES, MAX_INFLIGHT


def download_frame(base_url, eid, size):
    # The native backend alone holds the HA credentials.
    req = Request(base_url.rstrip("/") + "/api/ha/camera-image?entity_id=" + quote(eid, safe=""),
                  headers={"Accept": "image/*", "Cache-Control": "no-cache"})
    with urlopen(req, timeout=6) as response:
        raw = response.read(MAX_IMAGE_BYTES + 1)
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        return QImage()
    buf = QBuffer()
    buf.setData(QByteArray(raw))
    buf.open(QIODevice.ReadOnly)
    reader = QImageReader(buf)
    source = reader.size()
    if not source.isValid() or source.width() * source.height() > 16_000_000:
        return QImage()
    # Decode to the actual tile size (JPEG scaled decoding avoids full-size
    # frame allocation). Only a tile-sized QImage reaches the GUI thread.
    target = source.scaled(QSize(max(1, min(1280, size[0])), max(1, min(800, size[1]))),
                           Qt.KeepAspectRatio)
    if target.width() < source.width() or target.height() < source.height():
        reader.setScaledSize(target)
    return reader.read()


class CameraTile(QAbstractButton):
    def __init__(self, entry, parent=None, *, full_screen=False):
        super().__init__(parent)
        self.entry = entry
        self.full_screen = full_screen
        self.image = QImage()
        self.message = "Waiting for image…"
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.setMinimumSize(0, 0)
        self.setAccessibleName(entry["name"])
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Tap to return" if full_screen else "Tap to expand")

    def clear_frame(self, message="Waiting for image…"):
        self.image = QImage()
        self.message = message
        self.update()

    def set_frame(self, image):
        if image is None or image.isNull():
            self.clear_frame("Unavailable · retrying")
        else:
            self.image = image
            self.message = ""
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.full_screen:
            p.fillRect(self.rect(), QColor("#000000"))
            image_area = QRectF(self.rect())
        else:
            p.setPen(QPen(QColor(169, 225, 221, 100), 1))
            p.setBrush(QColor("#0b151c"))
            p.drawRoundedRect(r, 12, 12)
            image_area = r.adjusted(6, 6, -6, -30)
        if not self.image.isNull() and image_area.width() > 0 and image_area.height() > 0:
            size = self.image.size().scaled(image_area.size().toSize(), Qt.KeepAspectRatio)
            target = QRectF(image_area.center().x()-size.width()/2, image_area.center().y()-size.height()/2,
                            size.width(), size.height())
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(target, self.image)
        else:
            p.setPen(QColor("#9fbac5"))
            p.setFont(font(9))
            p.drawText(image_area, Qt.AlignCenter | Qt.TextWordWrap, self.message)
        if self.full_screen:
            return
        p.setPen(QColor("#edf8fb"))
        p.setFont(font(10))
        name = QFontMetrics(p.font()).elidedText(self.entry["name"], Qt.ElideRight, max(0, int(r.width()-18)))
        p.drawText(QRectF(r.x()+9, r.bottom()-27, r.width()-18, 24), Qt.AlignCenter, name)


class CameraScreen(QWidget):
    requestToast = pyqtSignal(str)
    requestAssign = pyqtSignal(str, object, str)
    configChanged = pyqtSignal()
    frameCompleted = pyqtSignal(object)
    namesCompleted = pyqtSignal(object)
    dismissRequested = pyqtSignal()
    viewChanged = pyqtSignal()
    requestConfigure = pyqtSignal()

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.s = state
        self.settings = cc.get({})
        self.page_index = 0
        self.temporary = False
        self._manual_focus = None
        self._trigger_focus = None
        self.tiles = {}
        self._generation = 0
        self._due = {}
        self._busy = {}
        self._serial = 0
        self._active = False
        self.guard = lambda: True
        self._pool = None
        self.frameCompleted.connect(self._apply_frame)
        self.namesCompleted.connect(self._apply_names)
        self._names = {}
        self._names_due = 0.0
        self._names_busy = False
        self._names_epoch = 0
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.poll)
        outer = self.outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 8, 18, 8)
        outer.setSpacing(6)
        row = self.camera_row = QHBoxLayout()
        row.setSpacing(8)
        self.previous = RoundButton("‹", min_h=66)
        self.next = RoundButton("›", min_h=66)
        for button, label, step in ((self.previous, "Previous camera page", -1), (self.next, "Next camera page", 1)):
            button.setFixedWidth(48)
            button.setFont(font(28, QFont.Black))
            button.setAccessibleName(label)
            button.setToolTip(label)
            policy = button.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            button.setSizePolicy(policy)
            button.clicked.connect(lambda _=False, d=step: self.navigate(d))
        row.addWidget(self.previous, 0, Qt.AlignVCenter)
        self.grid_host = QWidget()
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(8)
        row.addWidget(self.grid_host, 1)
        row.addWidget(self.next, 0, Qt.AlignVCenter)
        outer.addLayout(row, 1)
        self.footer = QLabel()
        self.footer.setAlignment(Qt.AlignCenter)
        self.footer.setStyleSheet("color:#d7e9ed; font-weight:700; font-size:14px; background:transparent;")
        self.footer.setFixedHeight(54)  # keep the global sleep button clear
        outer.addWidget(self.footer)
        self.full_config = IconCircle("", "page-config", 48, parent=self)
        self.full_config.setToolTip("Configure Camera")
        self.full_config.setAccessibleName("Configure Camera")
        self.full_config.clicked.connect(self.requestConfigure.emit)
        self.full_config.hide()
        self._rebuild()

    def _position_full_config(self):
        self.full_config.move(max(0, self.width()-self.full_config.width()-14), 14)
        self.full_config.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_full_config()

    def sync(self, config, thermostat=None):
        settings = cc.get(config)
        if settings == self.settings:
            return
        self.settings = settings
        self._manual_focus = None
        self._trigger_focus = None
        self._names = {}
        self._names_due = 0.0
        self._names_epoch += 1
        self.page_index = min(self.page_index, cc.page_count(len(settings["cameras"]), settings["pageSize"])-1)
        if not settings["enabled"] or not settings["triggerEnabled"]:
            self.temporary = False
        self._rebuild()

    def _base_entries(self):
        if self.temporary:
            return self.settings["triggerCameras"]
        return cc.page_entries(self.settings["cameras"], self.settings["pageSize"], self.page_index)

    def _focus(self):
        return self._trigger_focus if self.temporary else self._manual_focus

    def _set_focus(self, eid):
        if self.temporary:
            self._trigger_focus = eid
        else:
            self._manual_focus = eid

    def _entries(self):
        entries = self._base_entries()
        focused = self._focus()
        return [row for row in entries if row["entityId"] == focused] if focused else entries

    def full_screen_active(self):
        entries = self.settings["triggerCameras"] if self.temporary else self.settings["cameras"]
        return bool(self.settings["enabled"] and (len(entries) == 1 or self._focus()))

    def single_trigger_full_screen(self):
        return bool(self.temporary and self.settings["enabled"] and len(self.settings["triggerCameras"]) == 1)

    def tap_camera(self, eid):
        if not self.settings["enabled"] or not self.isVisible() or eid not in self.tiles:
            return
        if self.full_screen_active():
            if self._focus():
                self._set_focus(None)
                self._rebuild(preserve_frames=True)
            else:
                # There is no multi-camera grid for a single selected camera.
                # The same tap exits to the screen from which it was opened.
                self.dismissRequested.emit()
        elif self.guard():
            self._set_focus(eid)
            self._rebuild(preserve_frames=True)

    def reset_manual_focus(self):
        if self._manual_focus is not None:
            self._manual_focus = None
            if not self.temporary:
                self._rebuild()

    def navigate(self, delta):
        if self.temporary or self.full_screen_active():
            return
        page = min(max(0, self.page_index+delta), cc.page_count(len(self.settings["cameras"]), self.settings["pageSize"])-1)
        if page != self.page_index:
            self.page_index = page
            self._rebuild()

    def set_temporary(self, active):
        if self.temporary != bool(active):
            self.temporary = bool(active)
            self._trigger_focus = None
            self._rebuild()

    def _invalidate(self):
        self._generation += 1
        self._due.clear()
        for tile in self.tiles.values():
            tile.clear_frame()

    def _rebuild(self, *, preserve_frames=False):
        frames = {eid: tile.image for eid, tile in self.tiles.items() if not tile.image.isNull()} if preserve_frames else {}
        self._invalidate()
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().setParent(None)
                item.widget().deleteLater()
        for i in range(5):
            self.grid.setColumnStretch(i, 0)
        for i in range(3):
            self.grid.setRowStretch(i, 0)
        self.tiles.clear()
        entries = self._entries() if self.settings["enabled"] else []
        full = self.full_screen_active()
        self.outer.setContentsMargins(0, 0, 0, 0) if full else self.outer.setContentsMargins(18, 8, 18, 8)
        self.outer.setSpacing(0 if full else 6)
        self.camera_row.setSpacing(0 if full else 8)
        for button in (self.previous, self.next):
            policy = button.sizePolicy()
            policy.setRetainSizeWhenHidden(not full)
            button.setSizePolicy(policy)
        self.footer.setVisible(not full)
        rows, cols = cc.grid_shape(len(entries))
        for i in range(cols):
            self.grid.setColumnStretch(i, 1)
        for i in range(rows):
            self.grid.setRowStretch(i, 1)
        for index, entry in enumerate(entries):
            name = self._names.get(entry["entityId"], entry["name"])
            tile = CameraTile({**entry, "name": name}, self.grid_host, full_screen=full)
            self.tiles[entry["entityId"]] = tile
            tile.clicked.connect(lambda _checked=False, eid=entry["entityId"]: self.tap_camera(eid))
            if entry["entityId"] in frames:
                tile.set_frame(frames[entry["entityId"]])
            row, col = divmod(index, cols)
            # Center a short final row when possible (e.g. 10 = 4+4+2).
            if row == rows-1:
                remaining = len(entries)-row*cols
                col += (cols-remaining)//2
            self.grid.addWidget(tile, row, col)
        total = cc.page_count(len(self.settings["cameras"]), self.settings["pageSize"])
        self.previous.setVisible(not full and not self.temporary and self.page_index > 0)
        self.next.setVisible(not full and not self.temporary and self.page_index < total-1)
        self.footer.setText("Triggered camera view" if self.temporary else
                            f"Page {self.page_index+1} of {total}" if entries else "No cameras configured")
        self.full_config.setVisible(full and not self.temporary)
        self._position_full_config()
        self.viewChanged.emit()
        self.reconcile()

    def showEvent(self, event):
        super().showEvent(event)
        self.reconcile()

    def hideEvent(self, event):
        self.stop()
        super().hideEvent(event)

    def stop(self):
        if self._active or self.timer.isActive():
            self._active = False
            self.timer.stop()
            self._invalidate()
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def reconcile(self):
        active = bool(self.settings["enabled"] and self.tiles and self.isVisible() and self.guard())
        if not active:
            self.stop()
            return
        if not self._active or not self.timer.isActive():
            self._active = True
            self.timer.start()
            self.poll()

    def poll(self):
        if not (self._active and self.isVisible() and self.guard()):
            self.stop()
            return
        now = time.monotonic()
        if self._pool is None:
            self._pool = ThreadPoolExecutor(max_workers=MAX_INFLIGHT, thread_name_prefix="camera")
        # Name metadata is independent of the 1 Hz image refresh. Make one
        # small request on first viewing (and at most every five minutes).
        if now >= self._names_due and not self._names_busy and len(self._busy) < MAX_INFLIGHT:
            self._names_due = now + 300
            self._names_busy = True
            epoch = self._names_epoch
            base = self.s.api.base_url
            def load_names():
                names = None
                try:
                    req = Request(base.rstrip("/") + "/api/ha/camera-names", headers={"Accept":"application/json"})
                    with urlopen(req, timeout=5) as response:
                        data = json.loads(response.read(32768))
                    if isinstance(data.get("names"), dict):
                        names = data["names"]
                except Exception:
                    pass
                try:
                    self.namesCompleted.emit((epoch, names))
                except RuntimeError:
                    pass
            task = self._pool.submit(load_names)
            def cancelled(future):
                if future.cancelled():
                    try:
                        self.namesCompleted.emit((epoch, None))
                    except RuntimeError:
                        pass
            task.add_done_callback(cancelled)
        # Schedule oldest due first. Never enqueue behind the worker limit;
        # the next tick tries again. Busy old-page requests occupy the same
        # global slots until they finish.
        for eid in sorted(self.tiles, key=lambda e: self._due.get(e, 0)):
            if len(self._busy) + int(self._names_busy) >= MAX_INFLIGHT:
                break
            if eid in self._busy or now < self._due.get(eid, 0):
                continue
            tile = self.tiles[eid]
            size = (max(1, tile.width()), max(1, tile.height())) if tile.full_screen else (max(1, tile.width()-12), max(1, tile.height()-36))
            self._due[eid] = now + 1
            self._serial += 1
            serial, generation = self._serial, self._generation
            self._busy[eid] = serial
            base = self.s.api.base_url
            def work(entity=eid, token=serial, epoch=generation, target=size, url=base):
                image = None
                try:
                    image = download_frame(url, entity, target)
                except Exception:
                    pass
                try:
                    self.frameCompleted.emit((entity, token, epoch, image))
                except RuntimeError:
                    pass
            self._pool.submit(work)

    def _apply_names(self, result):
        epoch, names = result
        self._names_busy = False
        if epoch != self._names_epoch:
            return
        if names is None:
            self._names_due = time.monotonic() + 60
            return
        allowed = cc.allowed_ids(self.settings)
        self._names = {eid: cc.display_name(eid, name) for eid, name in names.items()
                       if eid in allowed and isinstance(name, str) and name.strip()}
        for eid, tile in self.tiles.items():
            if eid in self._names:
                tile.entry["name"] = self._names[eid]
                tile.setAccessibleName(self._names[eid])
                tile.update()

    def _apply_frame(self, result):
        eid, serial, generation, image = result
        if self._busy.get(eid) != serial:
            return
        self._busy.pop(eid, None)
        if generation == self._generation and self._active and self.isVisible() and self.guard() and eid in self.tiles:
            self.tiles[eid].set_frame(image)


class CameraController(QObject):
    """Optional one-second state monitor and a single temporary-view timeout."""
    completed = pyqtSignal(object)

    def __init__(self, window, page):
        super().__init__(window)
        self.window = window
        self.page = page
        self.settings = cc.get({})
        self.connection = None
        self.edges = cc.TriggerEdges()
        self.monitor = QTimer(self)
        self.monitor.setInterval(1000)
        self.monitor.timeout.connect(self.tick)
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.finish)
        self.completed.connect(self.apply_states)
        self._generation = 0
        self._busy = False
        self._monitor_allowed = False
        self.pending_until = 0.0
        self.prior = None
        self.page.guard = window.camera_view_allowed
        self.page.dismissRequested.connect(self.dismiss_view)
        self.page.viewChanged.connect(window.update_camera_chrome)

    def configure(self, config):
        settings = cc.get(config)
        ha = ((config or {}).get("integrations") or {}).get("homeAssistant") or {}
        connection = (ha.get("url"), ha.get("token"))
        if connection != self.connection:
            self.connection = connection
            self.reset_edges()
            self.page._invalidate()
        if settings != self.settings:
            self.settings = settings
            self.reset_edges()
            if self.prior is not None:
                self.finish()
            self.page.sync(config)
        self.reconcile()

    def reset_edges(self):
        self.edges.reset()
        self.pending_until = 0.0
        self._generation += 1

    def allowed(self):
        return (self.settings["enabled"] and self.settings["triggerEnabled"] and self.window.isVisible()
                and self.window.camera_view_allowed(for_trigger=True) and not self.window.s.ha_actions_paused)

    def reconcile(self):
        if self.allowed():
            self._monitor_allowed = True
            if not self.monitor.isActive():
                self.monitor.start()
                self.tick()
        else:
            if self.monitor.isActive():
                self.monitor.stop()
            if self._monitor_allowed:
                self._monitor_allowed = False
                self.reset_edges()
            if self.prior is not None and not self.window.camera_view_allowed():
                self.finish()
        self.page.reconcile()

    def tick(self):
        if not self.allowed():
            self.reconcile()
            return
        if self.pending_until:
            if time.monotonic() > self.pending_until:
                self.pending_until = 0.0
            elif not self.window.background_interaction_busy():
                self.pending_until = 0.0
                self.show_trigger()
        if self._busy:
            return
        self._busy = True
        epoch = self._generation
        def work():
            values = None
            try:
                data = self.window.s.api.get("/api/ha/camera-trigger-states", timeout=5)
                values = data.get("states") if isinstance(data, dict) else None
            except Exception:
                pass
            try:
                self.completed.emit((epoch, values))
            except RuntimeError:
                pass
        threading.Thread(target=work, name="camera-trigger", daemon=True).start()

    def apply_states(self, result):
        epoch, values = result
        self._busy = False
        if epoch != self._generation or not self.allowed():
            return
        if not isinstance(values, dict):
            self.edges.reset()
            return
        fired = self.edges.update(self.settings["triggers"], values)
        if fired:
            interrupt = getattr(self.window, "interrupt_apps_lock_dialog", None)
            if callable(interrupt):
                interrupt()
            if self.window.background_interaction_busy() and getattr(self.window, "current_name", "") != "Apps":
                # Do not move a control under a pressed finger. Deliver a
                # fresh event shortly after release, rather than losing it.
                self.pending_until = time.monotonic() + 3
            else:
                self.pending_until = 0.0
                self.show_trigger()

    def show_trigger(self):
        if not self.allowed():
            return
        if self.prior is None:
            self.prior = self.window.current_name
            self.window.suppress_assistant_for_camera()
            self.window.pause_photo_frame_for_interruption()
            self.page.set_temporary(True)
            self.window.set_page("Camera", force=True, camera_internal=True)
        self.timeout.start(self.settings["timeoutSeconds"] * 1000)

    def dismiss_view(self):
        if self.prior is not None:
            self.finish()
        else:
            self.window.leave_single_camera()

    def cancel(self):
        self.prior = None
        self.pending_until = 0.0
        self.timeout.stop()
        self.page.set_temporary(False)
        self.window.update_camera_chrome()

    def finish(self):
        prior = self.prior
        if prior is None:
            return
        self.cancel()
        if self.window.current_name == "Camera":
            if prior == "Camera" and not self.settings["enabled"]:
                prior = "Thermostat"
            if self.window.navigation_locked or getattr(self.window, "_thermal_protection_active", False):
                prior = "Thermostat"
            if prior == "House" and self.window.header.nav.buttons["House"].isHidden():
                prior = "Thermostat"
            if prior != "Camera":
                # Preserve the return long enough for the standard auto-nav
                # policy to resume normally instead of bouncing immediately.
                self.window._last_auto_nav_at = time.monotonic()
                self.window.set_page(prior, force=True, camera_internal=True)
        self.window.position_sleep_controls()
