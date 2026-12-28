"""On-demand live display bridge for the dedicated X11 thermostat kiosk.

Only a same-user Unix socket is exposed. No network listener, no disk frames,
and no alternate HVAC or settings implementation. All pointer events go
through X11/Qt just like the wall panel's mouse/touch controls.
"""
from __future__ import annotations

import ctypes
import json
import os
import stat
import secrets
import time
from pathlib import Path

from PyQt5.QtCore import QByteArray, QBuffer, QIODevice, QObject, QTimer
from PyQt5.QtNetwork import QLocalServer, QLocalSocket
from PyQt5.QtWidgets import QApplication, QLineEdit


MAX_REQUEST = 32 * 1024
MAX_TEXT = 4096
PRESS_LEASE = 1.4


class X11Pointer:
    """Limited XTEST pointer injection; deliberately no arbitrary keys/commands."""

    def __init__(self):
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xtst = ctypes.CDLL("libXtst.so.6")
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        self.x11.XDefaultScreen.restype = ctypes.c_int
        self.x11.XFlush.argtypes = [ctypes.c_void_p]
        self.xtst.XTestQueryExtension.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_int)] * 4
        self.xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.display = self.x11.XOpenDisplay(None)
        if not self.display:
            raise RuntimeError("X11 display unavailable")
        data = [ctypes.c_int() for _ in range(4)]
        if not self.xtst.XTestQueryExtension(self.display, *[ctypes.byref(v) for v in data]):
            self.close()
            raise RuntimeError("X11 XTEST extension unavailable")
        self.screen = self.x11.XDefaultScreen(self.display)

    def move(self, x, y):
        if not self.xtst.XTestFakeMotionEvent(self.display, self.screen, x, y, 0):
            raise RuntimeError("X11 pointer motion failed")
        self.x11.XFlush(self.display)

    def button(self, button, pressed):
        if not self.xtst.XTestFakeButtonEvent(self.display, button, int(pressed), 0):
            raise RuntimeError("X11 pointer button failed")
        self.x11.XFlush(self.display)

    def close(self):
        if self.display:
            self.x11.XCloseDisplay(self.display)
            self.display = None


def socket_path():
    runtime = Path(os.environ.get("SMART_THERMOSTAT_RUNTIME_DIR", "/dev/shm/smart-thermostat-native"))
    return Path(os.environ.get("SMART_THERMOSTAT_MIRROR_SOCKET", str(runtime / "web-mirror.sock")))


class NativePanelMirror(QObject):
    def __init__(self, window, *, pointer=None, clock=time.monotonic):
        super().__init__(window)
        self.window = window
        self.clock = clock
        self.pointer = pointer
        self.owner = None
        self.gesture = None
        self.press_deadline = 0.0
        self.wake_only = False
        self.frame = None
        self.frame_at = -100.0
        self.restore_id = None
        self.restore_deadline = 0.0
        self.awaiting_reload = False
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self._accept)
        self.watchdog = QTimer(self)
        self.watchdog.setInterval(250)
        self.watchdog.timeout.connect(self._watchdog)
        self.window.reloadAllCompleted.connect(self._reload_completed)
        self.path = None
        self._focus_token = ""
        QApplication.instance().focusChanged.connect(self._focus_changed)

    def start(self):
        if QApplication.platformName() != "xcb":
            raise RuntimeError("Live mirror requires the dedicated X11 kiosk")
        if self.pointer is None:
            self.pointer = X11Pointer()
        path = socket_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = path.parent.stat()
        if directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise RuntimeError("Mirror runtime directory must be private to the panel user")
        if path.exists():
            probe = QLocalSocket()
            probe.connectToServer(str(path))
            if probe.waitForConnected(150):
                probe.abort()
                raise RuntimeError("Another live mirror is already running")
            info = path.lstat()
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                raise RuntimeError("Unsafe mirror socket path")
            QLocalServer.removeServer(str(path))
        if not self.server.listen(str(path)):
            raise RuntimeError(self.server.errorString())
        self.path = path
        self.watchdog.start()

    def close(self):
        self._release()
        try:
            QApplication.instance().focusChanged.disconnect(self._focus_changed)
        except (TypeError, RuntimeError):
            pass
        self.watchdog.stop()
        self.server.close()
        if self.pointer is not None:
            self.pointer.close()

    def _accept(self):
        while self.server.hasPendingConnections():
            connection = self.server.nextPendingConnection()
            connection.setReadBufferSize(MAX_REQUEST + 1)
            connection.readyRead.connect(lambda c=connection: self._read(c))
            connection.disconnected.connect(connection.deleteLater)
            # Bound incomplete or abandoned local requests.
            timer = QTimer(connection)
            timer.setSingleShot(True)
            timer.timeout.connect(connection.abort)
            timer.start(5000)
            if connection.bytesAvailable():
                self._read(connection)

    def _read(self, connection):
        if connection.property("handled"):
            return
        if not connection.canReadLine() and connection.bytesAvailable() <= MAX_REQUEST:
            return
        connection.setProperty("handled", True)
        try:
            raw = bytes(connection.readLine(MAX_REQUEST + 1))
            if len(raw) > MAX_REQUEST or not raw.endswith(b"\n"):
                raise ValueError("Invalid mirror request")
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise ValueError("Invalid mirror request")
            if connection.bytesAvailable():
                raise ValueError("Only one request per connection")
            result, body = self.handle(message)
        except (ValueError, TypeError, RuntimeError, OSError) as exc:
            result, body = {"ok": False, "error": str(exc)}, b""
        except Exception:
            result, body = {"ok": False, "error": "Native display is unavailable"}, b""
        result["length"] = len(body)
        connection.write(json.dumps(result, separators=(",", ":")).encode("utf-8") + b"\n")
        if body:
            connection.write(body)
        connection.disconnectFromServer()

    def _geometry(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            raise RuntimeError("No panel display is available")
        geo = screen.geometry()
        # Never capture a desktop / other apps in development windowed mode.
        if self.window.geometry() != geo or not self.window.isFullScreen():
            raise RuntimeError("The touchscreen is not in kiosk fullscreen mode")
        return screen, geo

    def _excel_section(self):
        w = self.window
        page = getattr(w, "current_name", "")
        if (page not in {"Blinds", "Lights", "Room"} or self.restore_id
                or any(getattr(w, flag, False) for flag in (
                    "navigation_locked", "_display_sleeping", "_thermal_protection_active",
                    "_settings_dialog_open", "_info_dialog_open", "_web_restore_in_progress"))
                or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return ""
        return page

    def _focus_changed(self, _old, _new):
        # A queued keystroke must never land in a subsequently opened field.
        self._focus_token = secrets.token_hex(12)
        self.frame_at = -100.0

    def _text_field(self):
        w = self.window
        if (self.pointer is None or self.restore_id or self.owner
                or any(getattr(w, flag, False) for flag in (
                    "_display_sleeping", "_thermal_protection_active", "_touch_input_active",
                    "_web_restore_in_progress"))):
            return None
        field = QApplication.focusWidget()
        if (not isinstance(field, QLineEdit) or field.isReadOnly()
                or not field.isEnabled() or not field.isVisible()):
            return None
        modal = QApplication.activeModalWidget()
        if QApplication.activePopupWidget() is not None:
            return None
        if modal is not None and field.window() is not modal:
            return None
        # Only a panel-owned field, never any other Qt window or desktop app.
        parent = field
        while parent is not None and parent is not w:
            parent = parent.parentWidget()
        if parent is not w:
            return None
        if not self._focus_token:
            self._focus_changed(None, field)
        return field

    def _edit_text(self, message):
        self._geometry()
        field = self._text_field()
        if field is None or message.get("focus") != self._focus_token:
            raise ValueError("Click the text field and wait for keyboard input to become ready.")
        action = message.get("action")
        if action == "insert":
            value = message.get("text")
            if not isinstance(value, str) or not 0 < len(value) <= MAX_TEXT:
                raise ValueError("Text must contain 1–4096 characters.")
            # Single-line controls only; never pass control keys or newlines.
            value = value.replace("\r\n", " ").replace("\r", " ").replace("\n", " ").replace("\t", " ")
            if any(ord(c) < 32 or 127 <= ord(c) < 160 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
                raise ValueError("Unsupported text characters.")
            field.insert(value)
        elif action == "copy":
            if field.echoMode() != QLineEdit.Normal:
                raise ValueError("Copy is disabled for secret fields.")
            return {"ok": True}, field.selectedText()[:MAX_TEXT].encode("utf-8")
        elif action == "select-all":
            field.selectAll()
        elif action == "backspace":
            field.backspace()
        elif action == "delete":
            field.del_()
        elif action in {"left", "right", "home", "end"}:
            mark = message.get("select") is True
            if action == "left":
                field.cursorBackward(mark)
            elif action == "right":
                field.cursorForward(mark)
            elif action == "home":
                field.home(mark)
            else:
                field.end(mark)
        elif action == "undo":
            field.undo()
        elif action == "redo":
            field.redo()
        elif action == "enter" and field.property("mirrorTextDone") is True:
            if field.hasAcceptableInput():
                field.returnPressed.emit()
        else:
            raise ValueError("Unsupported text editing action.")
        self.frame_at = -100.0
        return {"ok": True}, b""

    def _capture(self):
        screen, geo = self._geometry()
        now = self.clock()
        thermal = bool(getattr(self.window, "_thermal_protection_active", False))
        interval = 2.0 if thermal else 0.25
        if self.frame and self.frame[0:2] == (geo.width(), geo.height()) and now - self.frame_at < interval:
            width, height, body = self.frame
        else:
            # Window ID 0 is the X11 root: includes native dialogs, popups,
            # settings, overlays and the actual theme without recreating any UI.
            shot = screen.grabWindow(0)
            if shot.isNull():
                raise RuntimeError("The touchscreen image is unavailable")
            image = shot.toImage()
            width, height = image.width(), image.height()
            if (width, height) != (geo.width(), geo.height()):
                raise RuntimeError("Display scale changed; waiting for panel geometry")
            data = QByteArray()
            buffer = QBuffer(data)
            buffer.open(QIODevice.WriteOnly)
            if not image.save(buffer, "JPEG", 92):
                raise RuntimeError("Could not encode the touchscreen image")
            body = bytes(data)
            self.frame = (width, height, body)
            self.frame_at = now
        field = self._text_field()
        return {
            "ok": True, "width": width, "height": height,
            "textFocus": self._focus_token if field is not None else "",
            "textCopy": field is not None and field.echoMode() == QLineEdit.Normal,
            "textEnter": field is not None and field.property("mirrorTextDone") is True,
            "interactive": self.pointer is not None and not thermal and not self.restore_id,
            "excelSection": self._excel_section(),
        }, body

    def _release(self):
        had_press = self.owner is not None and not self.wake_only
        self.owner = self.gesture = None
        self.press_deadline = 0.0
        self.wake_only = False
        if had_press and self.pointer is not None:
            try:
                self.pointer.button(1, False)
            except Exception:
                pass

    def _watchdog(self):
        now = self.clock()
        if self.owner is not None and (now >= self.press_deadline
                or getattr(self.window, "_thermal_protection_active", False)
                or getattr(self.window, "_touch_input_active", False)):
            self._release()
        if self.restore_id and now >= self.restore_deadline:
            # An interrupted backend request must not leave the wall panel locked.
            if not self.awaiting_reload:
                self._finish_restore(self.restore_id)
            else:
                self._clear_restore()
                self.window.toast.show_message("Configuration reload timed out; reopen settings or restart the UI.", 6500)

    def _clear_restore(self):
        self.restore_id = None
        self.awaiting_reload = False
        self.restore_deadline = 0.0
        self.window._web_restore_in_progress = False
        self.frame_at = -100.0

    def _reload_completed(self, result):
        if self.awaiting_reload:
            self._clear_restore()
            if not isinstance(result, dict) or not isinstance(result.get("config"), dict) or not isinstance(result.get("thermostat"), dict):
                self.window.toast.show_message("Configuration reload was incomplete; restart the UI before editing settings.", 6500)

    def _begin_restore(self, restore_id, section=None):
        if not isinstance(restore_id, str) or not 1 <= len(restore_id) <= 100:
            raise ValueError("Invalid restore request")
        w = self.window
        if section is not None and self._excel_section() != section:
            raise ValueError("Return the touchscreen to the matching main page before applying Excel changes.")
        lights = getattr(w, "pages", {}).get("Lights")
        if any(getattr(lights, name, None) for name in (
                "_light_pending", "_light_color_pending", "_light_power_pending",
                "_light_inflight", "_light_color_inflight")):
            raise ValueError("Wait for the pending light adjustments to complete.")
        # Avoid racing an already-dispatched native save or device action.
        pending_page = any(getattr(page, "_async_jobs", {}) for page in getattr(w, "pages", {}).values())
        pending_main = any(not key.startswith(("screen-lock-command-", "screen-lock-state-"))
                           for key in getattr(w, "_main_async_jobs", {}))
        if (self.restore_id or self.owner or w.background_interaction_busy()
                or pending_page or pending_main
                or getattr(w, "_reload_all_running", False)
                or getattr(w, "_settings_dialog_open", False)
                or getattr(w, "_info_dialog_open", False)
                or getattr(w, "_thermal_protection_active", False)
                or getattr(w, "_display_sleeping", False)
                or getattr(w, "navigation_locked", False)):
            raise ValueError("Return the unlocked, awake touchscreen to its normal page before restoring.")
        self.restore_id = restore_id
        self.restore_deadline = self.clock() + 120.0
        w._web_restore_in_progress = True
        w.toast.show_message("Restoring configuration…", 8000)
        self.frame_at = -100.0

    def _finish_restore(self, restore_id):
        if not self.restore_id or restore_id != self.restore_id:
            raise ValueError("Restore session no longer matches")
        self.awaiting_reload = True
        self.restore_deadline = self.clock() + 30.0
        self.window.reload_all()

    def _position(self, message):
        screen, geo = self._geometry()
        width, height = message.get("width"), message.get("height")
        x, y = message.get("x"), message.get("y")
        if any(type(v) is not int for v in (width, height, x, y)):
            raise ValueError("Invalid pointer coordinates")
        if (width, height) != (geo.width(), geo.height()) or not (0 <= x < width and 0 <= y < height):
            raise ValueError("Display geometry changed; wait for the live image")
        return x + geo.x(), y + geo.y()

    def handle(self, message):
        op = message.get("op")
        self._watchdog()
        if op == "frame":
            return self._capture()
        if op == "text":
            return self._edit_text(message)
        if op == "cancel-all":
            self._release()
            return {"ok": True}, b""
        if op == "excel-context":
            return {"ok": True, "excelSection": self._excel_section()}, b""
        if op == "restore-begin":
            self._begin_restore(message.get("restoreId"), message.get("section"))
            return {"ok": True}, b""
        if op == "restore-finish":
            self._finish_restore(message.get("restoreId"))
            return {"ok": True}, b""
        if op != "pointer":
            raise ValueError("Unsupported mirror operation")

        action, owner, gesture = (message.get(k) for k in ("action", "owner", "gesture"))
        if not isinstance(owner, str) or not 1 <= len(owner) <= 100 or type(gesture) is not int:
            raise ValueError("Invalid pointer session")
        if action not in {"down", "move", "up", "cancel", "keep", "wheel"}:
            raise ValueError("Unsupported pointer action")
        matches = (owner, gesture) == (self.owner, self.gesture)
        if action == "cancel":
            if matches:
                self._release()
            return {"ok": True}, b""
        # Release an outstanding pointer even if a modal, rotation or thermal
        # overlay appeared during a held gesture.
        if action == "up" and matches:
            try:
                if not self.wake_only and not getattr(self.window, "_thermal_protection_active", False):
                    self.pointer.move(*self._position(message))
            finally:
                self._release()
            return {"ok": True}, b""
        if self.pointer is None or self.restore_id or getattr(self.window, "_thermal_protection_active", False):
            raise ValueError("The touchscreen is temporarily not accepting input")
        if action == "down":
            if self.owner is not None or getattr(self.window, "_touch_input_active", False):
                raise ValueError("Another pointer gesture is active")
            position = self._position(message)
            self.owner, self.gesture = owner, gesture
            self.press_deadline = self.clock() + PRESS_LEASE
            try:
                if getattr(self.window, "_display_sleeping", False):
                    # One wake touch, never an accidental action under the sleep shield.
                    self.wake_only = True
                    self.window.wake_display_screen(source="touch")
                else:
                    self.pointer.move(*position)
                    self.pointer.button(1, True)
            except Exception:
                self._release()
                raise
        elif action == "wheel":
            if self.owner is not None or getattr(self.window, "_display_sleeping", False) or getattr(self.window, "_touch_input_active", False):
                raise ValueError("Finish the current gesture or wake the touchscreen first")
            steps = message.get("steps")
            if type(steps) is not int or not 1 <= abs(steps) <= 3:
                raise ValueError("Invalid scroll request")
            self.pointer.move(*self._position(message))
            for _ in range(abs(steps)):
                button = 5 if steps > 0 else 4
                self.pointer.button(button, True)
                self.pointer.button(button, False)
        elif action in {"move", "keep"}:
            if not matches:
                raise ValueError("Pointer gesture expired")
            self.press_deadline = self.clock() + PRESS_LEASE
            if action == "move" and not self.wake_only:
                self.pointer.move(*self._position(message))
        else:
            raise ValueError("Pointer gesture expired")
        return {"ok": True}, b""
