"""Live Web UI regression coverage; no Raspberry Pi, X server or HA required.

The real X11 socket and XTest driver are integration points to validate on the
appliance. Here mock pointer transport but exercise the actual bridge state
machine, capture encoding, HTTP authorization and restore coordination.
"""
import io
import json
import os
import sys
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
from PyQt5.QtCore import QPoint, QRect, pyqtSignal, Qt
from PyQt5.QtGui import QPixmap, QColor
from PyQt5.QtWidgets import QApplication, QWidget, QLineEdit
from PyQt5.QtTest import QTest
from widgets import MiniTextKeyboardDialog
from panel_mirror import NativePanelMirror, PRESS_LEASE
import server
import web_mirror


class FakeWindow(QWidget):
    reloadAllCompleted = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self.toast = Mock()
        self.reload_all = Mock()
        self.wake_display_screen = Mock()
        self.background_interaction_busy = Mock(return_value=False)
        self.navigation_locked = False


class NativeMirrorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = FakeWindow()
        self.pointer = Mock()
        self.now = 100.
        self.bridge = NativePanelMirror(self.window, pointer=self.pointer, clock=lambda: self.now)
        self.screen = Mock()
        self.bridge._geometry = Mock(return_value=(self.screen, QRect(0, 0, 1280, 800)))
        self.addCleanup(self.bridge.close)
        self.addCleanup(self.window.close)

    def pointer_event(self, action, owner="browser-A", gesture=1, **extra):
        request = {"op":"pointer","owner":owner,"gesture":gesture,
                   "action":action,"x":640,"y":400,"width":1280,"height":800,**extra}
        return self.bridge.handle(request)[0]

    def test_tap_and_drag_coordinates(self):
        self.pointer_event("down")
        self.pointer_event("move",x=1200,y=799)
        self.pointer_event("up",x=1279,y=0)
        self.assertEqual([call.args for call in self.pointer.move.call_args_list], [(640,400),(1200,799),(1279,0)])
        self.assertEqual([call.args for call in self.pointer.button.call_args_list], [(1,True),(1,False)])
        self.assertIsNone(self.bridge.owner)

    def test_other_browser_cannot_complete_or_steal_hold(self):
        self.pointer_event("down")
        for action in ("down","move","keep","up"):
            with self.assertRaises(ValueError):
                self.pointer_event(action,owner="browser-B")
        self.pointer_event("cancel",owner="browser-B")
        self.assertEqual(self.bridge.owner,"browser-A")
        self.pointer_event("up")

    def test_keepalive_supports_long_press_and_lease_releases(self):
        self.pointer_event("down")
        for _ in range(5):
            self.now += .5
            self.pointer_event("keep")
        self.assertEqual(self.pointer.button.call_count,1)
        self.now += PRESS_LEASE + .1
        self.bridge._watchdog()
        self.pointer.button.assert_called_with(1,False)
        self.assertIsNone(self.bridge.owner)
        with self.assertRaises(ValueError):
            self.pointer_event("move")

    def test_cancel_and_shutdown_release(self):
        self.pointer_event("down")
        self.pointer_event("cancel")
        self.pointer.button.assert_called_with(1,False)
        self.pointer_event("down",gesture=2)
        self.bridge.handle({"op":"cancel-all"})
        self.pointer.button.assert_called_with(1,False)
        self.assertIsNone(self.bridge.owner)

    def test_sleep_first_click_only_wakes(self):
        self.window._display_sleeping=True
        self.pointer_event("down")
        self.window.wake_display_screen.assert_called_once_with(source="touch")
        self.window._display_sleeping=False
        self.pointer_event("move",x=1)
        self.pointer_event("up")
        self.pointer.button.assert_not_called()
        self.pointer.move.assert_not_called()

    def test_rotation_or_invalid_dimensions_fail_closed(self):
        for changes in ({"width":800,"height":1280},{"x":1280},{"x":-1},{"x":True},{"x":1.5}):
            with self.assertRaises(ValueError):
                self.pointer_event("down",**changes)
        self.pointer.button.assert_not_called()
        self.pointer_event("down")
        with self.assertRaises(ValueError):
            self.pointer_event("up",width=800)
        self.pointer.button.assert_called_with(1,False)

    def test_thermal_or_physical_touch_blocks_new_pointer(self):
        self.window._thermal_protection_active=True
        with self.assertRaises(ValueError): self.pointer_event("down")
        self.window._thermal_protection_active=False
        self.window._touch_input_active=True
        with self.assertRaises(ValueError): self.pointer_event("down")
        self.pointer.button.assert_not_called()

    def test_wheel_uses_native_pointer_buttons_and_is_bounded(self):
        self.pointer_event("wheel",steps=-2)
        self.assertEqual([c.args for c in self.pointer.button.call_args_list],[(4,True),(4,False)]*2)
        with self.assertRaises(ValueError): self.pointer_event("wheel",steps=99)

    def test_keyboard_edits_focused_text_and_rejects_stale_focus(self):
        dlg = MiniTextKeyboardDialog("Search", "Front", self.window)
        self.addCleanup(dlg.close)
        self.window.show()
        dlg.show()
        dlg.activateWindow()
        dlg.display.setFocus()
        self.app.processEvents()
        self.assertIs(self.bridge._text_field(), dlg.display)
        dlg.display.setCursorPosition(len(dlg.display.text()))
        focus = self.bridge._focus_token
        def edit(action, **extra):
            return self.bridge.handle({"op":"text","focus":focus,"action":action,**extra})
        edit("insert", text=" Door")
        self.assertEqual(dlg.result_text, "Front Door")
        edit("select-all")
        self.assertEqual(edit("copy")[1], b"Front Door")
        edit("insert", text="Garage")
        dlg.add_char(" ")
        QTest.keyClicks(dlg.display, "Cam")
        self.assertEqual(dlg.result_text, "Garage Cam")
        edit("left", select=True)
        edit("backspace")
        self.assertEqual(dlg.result_text, "Garage Ca")
        edit("undo")
        self.assertEqual(dlg.result_text, "Garage Cam")
        self.window._thermal_protection_active = True
        with self.assertRaises(ValueError):
            edit("insert", text="x")
        self.window._thermal_protection_active = False
        edit("enter")
        self.assertEqual(dlg.result(), dlg.Accepted)
        self.app.processEvents()
        with self.assertRaises(ValueError):
            edit("insert", text="stale")
        dlg.close()

    def test_pin_dialog_native_window_has_rounded_corners(self):
        from main import CodeKeypadDialog, AlarmControlDialog, AppState
        self.window.resize(1280,800)
        self.window.show()
        settings=CodeKeypadDialog("Settings",parent=self.window)
        alarm=AlarmControlDialog(AppState(Mock()),{"state":"armed_home"},self.window)
        try:
            for dlg in (settings,alarm):
                dlg.show()
                self.app.processEvents()
                shape=dlg.mask()
                self.assertFalse(shape.isEmpty())
                self.assertTrue(dlg.windowFlags() & Qt.FramelessWindowHint)
                self.assertTrue(dlg.isModal())
                w,h=dlg.width(),dlg.height()
                for pt in ((0,0),(w-1,0),(0,h-1),(w-1,h-1)):
                    self.assertFalse(shape.contains(QPoint(*pt)))
                for pt in ((w//2,1),(1,h//2),(w//2,h//2),(w//2,h-2),(w-2,h//2)):
                    self.assertTrue(shape.contains(QPoint(*pt)))
                self.assertTrue(shape.contains(dlg.code_display.geometry().center()))
                dlg.hide()
            # Alarm window reflows between states; its native mask must follow.
            alarm.resize(700,650)
            alarm.show()
            self.app.processEvents()
            self.assertEqual(alarm.mask().boundingRect(),alarm.rect())
        finally:
            settings.close()
            alarm.close()

    def test_four_digit_pin_with_physical_and_mirrored_keys(self):
        from main import CodeKeypadDialog
        dlg = CodeKeypadDialog("Settings Locked", "Enter Settings Code", "0123", self.window)
        self.addCleanup(dlg.close)
        self.window.show()
        dlg.show()
        dlg.activateWindow()
        dlg.code_display.setFocus()
        self.app.processEvents()
        self.assertIs(self.bridge._text_field(),dlg.code_display)
        QTest.keyClicks(dlg.code_display,"0a9")
        self.assertEqual(dlg.code_buffer,"09")
        focus=self.bridge._focus_token
        def edit(action, **extra):
            return self.bridge.handle({"op":"text","focus":focus,"action":action,**extra})
        edit("backspace")
        edit("insert",text="12")
        self.assertEqual(dlg.code_buffer,"012")
        with self.assertRaises(ValueError):
            edit("copy")
        dlg.add_code_digit("3")
        edit("enter")
        self.assertEqual(dlg.result(),dlg.Accepted)
        self.assertEqual(dlg.result_code,"0123")

    def test_alarm_pin_keyboard_requires_explicit_disarm(self):
        from main import AlarmControlDialog, AppState
        state=AppState(Mock())
        state.config={"alarm":{"disarmCode":"1234"}}
        dlg=AlarmControlDialog(state,{"state":"armed_home"},self.window)
        self.addCleanup(dlg.close)
        self.window.show()
        dlg.show()
        dlg.activateWindow()
        dlg.code_display.setFocus()
        self.app.processEvents()
        dlg._keypad_accept_after=0
        dlg.send_action=Mock()
        QTest.keyClicks(dlg.code_display,"1234")
        self.assertEqual(dlg.code_buffer,"1234")
        self.assertTrue(dlg._disarm_button.isEnabled())
        QTest.keyClick(dlg.code_display,Qt.Key_Return)
        dlg.send_action.assert_not_called()
        self.assertIsNotNone(self.bridge._text_field())
        dlg._disarm_button.click()
        dlg.send_action.assert_called_once()
        self.assertEqual(dlg.send_action.call_args.args,("disarm","1234"))
        self.assertTrue(dlg.send_action.call_args.kwargs["confirmation"]["explicitSubmit"])

    def test_secret_field_cannot_copy_and_other_windows_cannot_receive(self):
        self.window.show()
        field = QLineEdit(self.window)
        field.setEchoMode(QLineEdit.Password)
        field.show()
        self.window.activateWindow()
        field.setFocus()
        self.app.processEvents()
        self.assertIs(self.bridge._text_field(), field)
        focus = self.bridge._focus_token
        request = {"op":"text","focus":focus}
        self.bridge.handle({**request,"action":"insert","text":"secret-token"})
        self.assertEqual(field.text(), "secret-token")
        self.bridge.handle({**request,"action":"select-all"})
        with self.assertRaises(ValueError):
            self.bridge.handle({**request,"action":"copy"})
        self.window._touch_input_active=True
        with self.assertRaises(ValueError):
            self.bridge.handle({**request,"action":"insert","text":"x"})
        self.window._touch_input_active=False
        other = QLineEdit()
        other.show(); other.activateWindow(); other.setFocus()
        self.app.processEvents()
        with self.assertRaises(ValueError):
            self.bridge.handle({**request,"action":"insert","text":"x"})
        other.close()

    def test_frame_uses_root_capture_and_cache_no_disk(self):
        pix=QPixmap(1280,800);pix.fill(QColor("#254345"))
        self.screen.grabWindow.return_value=pix
        meta, body=self.bridge.handle({"op":"frame"})
        self.assertEqual((meta["width"],meta["height"]),(1280,800))
        self.assertTrue(body.startswith(b"\xff\xd8"))
        self.screen.grabWindow.assert_called_once_with(0)
        self.now+=.1
        self.assertEqual(body,self.bridge.handle({"op":"frame"})[1])
        self.screen.grabWindow.assert_called_once()
        self.now+=.3
        self.bridge.handle({"op":"frame"})
        self.assertEqual(self.screen.grabWindow.call_count,2)

    def test_restore_guards_and_native_reload(self):
        self.window.navigation_locked=True
        with self.assertRaises(ValueError): self.bridge.handle({"op":"restore-begin","restoreId":"abc"})
        self.window.navigation_locked=False
        self.window.background_interaction_busy.return_value=True
        with self.assertRaises(ValueError): self.bridge.handle({"op":"restore-begin","restoreId":"abc"})
        self.window.background_interaction_busy.return_value=False
        self.bridge.handle({"op":"restore-begin","restoreId":"abc"})
        self.assertTrue(self.window._web_restore_in_progress)
        with self.assertRaises(ValueError): self.pointer_event("down")
        self.bridge.handle({"op":"restore-finish","restoreId":"abc"})
        self.window.reload_all.assert_called_once()
        self.assertTrue(self.window._web_restore_in_progress)
        self.window.reloadAllCompleted.emit({"config":{},"thermostat":{}})
        self.assertFalse(self.window._web_restore_in_progress)

    def test_excel_section_matches_visible_page_and_respects_guards(self):
        self.window.current_name = "Thermostat"
        self.assertEqual(self.bridge.handle({"op": "excel-context"})[0]["excelSection"], "")
        for name in ("Blinds", "Lights", "Room"):
            self.window.current_name = name
            self.assertEqual(self.bridge.handle({"op": "excel-context"})[0]["excelSection"], name)
        for flag in ("navigation_locked", "_display_sleeping", "_settings_dialog_open", "_thermal_protection_active"):
            setattr(self.window, flag, True)
            self.assertEqual(self.bridge.handle({"op": "excel-context"})[0]["excelSection"], "")
            setattr(self.window, flag, False)
        with self.assertRaises(ValueError):
            self.bridge.handle({"op": "restore-begin", "restoreId": "excel", "section": "Blinds"})
        self.bridge.handle({"op": "restore-begin", "restoreId": "excel", "section": "Room"})
        self.assertEqual(self.bridge.handle({"op": "excel-context"})[0]["excelSection"], "")
        self.bridge.handle({"op": "restore-finish", "restoreId": "excel"})
        self.window.reloadAllCompleted.emit({"config": {}, "thermostat": {}})
        self.assertEqual(self.bridge.handle({"op": "excel-context"})[0]["excelSection"], "Room")

    def test_abandoned_restore_reloads_then_unblocks(self):
        self.bridge.handle({"op":"restore-begin","restoreId":"abc"})
        self.now+=121
        self.bridge._watchdog()
        self.window.reload_all.assert_called_once()
        self.now+=31
        self.bridge._watchdog()
        self.assertFalse(self.window._web_restore_in_progress)


def handler(token="", *, client="192.168.1.50", host="192.168.1.105:8080", origin=None, payload=None):
    h=Mock()
    h.command="POST" if payload is not None else "GET"
    h.client_address=(client,12345)
    h.server=SimpleNamespace(server_address=("0.0.0.0",8080))
    h.headers=Message()
    h.headers["Host"]=host
    h.headers["X-Thermostat-Portal"]=token
    h.headers["X-Panel-Client"]="example-client-123456"
    if origin: h.headers["Origin"]=origin
    raw=json.dumps(payload or {}).encode()
    h.headers["Content-Length"]=str(len(raw))
    h.headers["Content-Type"]="application/json"
    h.rfile=io.BytesIO(raw)
    h.wfile=io.BytesIO()
    return h


class PortalTests(unittest.TestCase):
    def setUp(self):
        attrs={"_CONFIG_WEB_PORTAL_ENABLED_UNTIL":0.0,"_CONFIG_WEB_PORTAL_STARTED_AT":0.0,
               "_CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT":0.0,"_CONFIG_WEB_PORTAL_TOKEN":""}
        self.patch=patch.multiple(server,**attrs)
        self.patch.start();self.addCleanup(self.patch.stop)
        server._config_web_portal_activate()
        self.token=server._CONFIG_WEB_PORTAL_TOKEN

    def test_session_token_and_lan_only(self):
        self.assertTrue(server._mirror_authorized(handler(self.token)))
        self.assertFalse(server._mirror_authorized(handler("wrong")))
        self.assertFalse(server._mirror_authorized(handler(self.token,client="8.8.8.8")))
        self.assertFalse(server._mirror_authorized(handler(self.token,host="evil.example:8080")))
        self.assertFalse(server._mirror_authorized(handler(self.token,origin="http://evil.example")))
        self.assertTrue(server._mirror_authorized(handler(self.token,origin="http://192.168.1.105:8080")))

    def test_passive_frame_and_status_do_not_keep_portal_alive(self):
        deadline=server._CONFIG_WEB_PORTAL_ENABLED_UNTIL
        with patch.object(web_mirror,"native_request",return_value=({"ok":True,"width":1280,"height":800,"interactive":True},b"JPEG")):
            h=handler(self.token)
            server._web_mirror_get(h,"/api/web-mirror/frame")
            h.send_response.assert_called_once_with(200)
            self.assertEqual(h.wfile.getvalue(),b"JPEG")
        with patch.object(server,"_mirror_summary",return_value={"version":"17.29"}):
            server._web_mirror_get(handler(self.token),"/api/web-mirror/status")
        self.assertEqual(server._CONFIG_WEB_PORTAL_ENABLED_UNTIL,deadline)

    def test_valid_pointer_activity_extends_portal(self):
        server._CONFIG_WEB_PORTAL_ENABLED_UNTIL-=30
        before=server._CONFIG_WEB_PORTAL_ENABLED_UNTIL
        h=handler(self.token,payload={"action":"down","gesture":1,"op":"restore-begin","owner":"forged","width":1280,"height":800,"x":1,"y":2})
        with patch.object(web_mirror,"native_request",return_value=({"ok":True},b"")) as bridge:
            server._web_mirror_post(h,"/api/web-mirror/pointer")
            h.send_response.assert_called_once_with(200)
            command=bridge.call_args.args[0]
            self.assertEqual(command["op"],"pointer")
            self.assertEqual(command["owner"],h.headers["X-Panel-Client"])
        self.assertGreater(server._CONFIG_WEB_PORTAL_ENABLED_UNTIL,before)

    def test_text_route_requires_session_and_whitelists_native_commands(self):
        focus="a"*24
        data={"action":"insert","focus":focus,"text":"Front Door","op":"restore-begin"}
        with patch.object(web_mirror,"native_request",return_value=({"ok":True},b"")) as bridge:
            denied=handler("wrong",payload=data)
            server._web_mirror_post(denied,"/api/web-mirror/text")
            denied.send_response.assert_called_once_with(403)
            bridge.assert_not_called()
            h=handler(self.token,payload=data)
            server._web_mirror_post(h,"/api/web-mirror/text")
            h.send_response.assert_called_once_with(200)
            bridge.assert_called_once_with({"op":"text","focus":focus,"action":"insert","text":"Front Door"},timeout=1.5)
            denied=handler(self.token,payload={**data,"action":"shell"})
            server._web_mirror_post(denied,"/api/web-mirror/text")
            denied.send_response.assert_called_once_with(400)

    def test_expired_and_shutdown_session_cannot_reuse_token(self):
        with patch.object(web_mirror,"native_request",return_value=({"ok":True},b"")) as native:
            server._config_web_portal_stop_payload()
            native.assert_called_with({"op":"cancel-all"},timeout=.35)
        self.assertFalse(server._mirror_authorized(handler(self.token)))
        server._config_web_portal_activate()
        self.assertNotEqual(server._CONFIG_WEB_PORTAL_TOKEN,self.token)
        server._CONFIG_WEB_PORTAL_ENABLED_UNTIL=0
        self.assertFalse(server._mirror_authorized(handler(server._CONFIG_WEB_PORTAL_TOKEN)))

    def test_native_unavailable_returns_actionable_error(self):
        h=handler(self.token)
        with patch.object(web_mirror,"native_request",side_effect=RuntimeError("Live touchscreen unavailable")):
            server._web_mirror_get(h,"/api/web-mirror/frame")
        h.send_response.assert_called_with(503)
        self.assertIn(b"unavailable",h.wfile.getvalue())

    def test_restore_reuses_existing_transaction_and_requests_reload(self):
        h=handler(self.token,payload={"config":{"some":"value"}})
        with patch.object(web_mirror,"native_request",return_value=({"ok":True},b"")) as bridge, patch.object(server,"_config_import_payload",return_value={"ok":True,"config":{"secret":"do not expose"}}) as restore:
            server._web_mirror_post(h,"/api/web-mirror/restore")
            self.assertEqual([call.args[0]["op"] for call in bridge.call_args_list],["restore-begin","restore-finish"])
            restore.assert_called_once_with({"config":{"some":"value"}})
        result=json.loads(h.wfile.getvalue())
        self.assertTrue(result["panelReloadRequested"])
        self.assertNotIn("config",result)

    def test_restore_busy_does_not_write(self):
        h=handler(self.token,payload={"config":{"some":"value"}})
        with patch.object(web_mirror,"native_request",return_value=({"ok":False,"error":"Busy"},b"")), patch.object(server,"_config_import_payload") as restore:
            server._web_mirror_post(h,"/api/web-mirror/restore")
            restore.assert_not_called()
        h.send_response.assert_called_with(409)

    def test_restore_failure_not_reported_success_and_releases_panel(self):
        h=handler(self.token,payload={"bad":"file"})
        with patch.object(web_mirror,"native_request",return_value=({"ok":True},b"")) as bridge, patch.object(server,"_config_import_payload",return_value={"ok":False,"error":"Invalid backup"}):
            server._web_mirror_post(h,"/api/web-mirror/restore")
            self.assertEqual(bridge.call_count,2)
        self.assertFalse(json.loads(h.wfile.getvalue())["ok"])

    def test_render_escapes_bootstrap_and_has_backup_before_shutdown(self):
        template=Path(server.ROOT)/"web_ui/panel.html"
        page=web_mirror.render({"summary":{"name":"</script><script>bad()</script>"}},template)
        self.assertNotIn("</script><script>bad()",page)
        self.assertIn(r"\u003c/script",page)
        self.assertLess(page.index('id="fullscreen"'),page.index('id="backup-restore"'))
        self.assertLess(page.index('id="backup-restore"'),page.index('id="shutdown-web-ui"'))
        self.assertIn('id="exit-fullscreen"',page)
        self.assertIn('id="download-excel"',page)
        self.assertIn('id="upload-excel"',page)
        self.assertIn('id="panel-image"',page)
        self.assertNotIn("__PANEL_BOOTSTRAP__",page)
