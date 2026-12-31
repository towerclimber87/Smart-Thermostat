"""Draw Pad RAM retention, authenticated delivery, lock policies and UI priority."""
import base64
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

from PIL import Image
import draw_pad
import photo_sync
import server
from test_web_mirror import handler
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, Qt, QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
import apps_ui
import main
from camera_view import CameraController, CameraScreen
from test_camera import config, entry


def png(width=80, height=50):
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "blue").save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


class DrawBackendTests(unittest.TestCase):
    def test_retain_newest_ten_and_expire_without_removing_history(self):
        now = [100.]
        inbox = draw_pad.Inbox(lambda: now[0])
        for i in range(12):
            self.assertTrue(inbox.accept(f"{i:032x}", png()))
        self.assertFalse(inbox.accept(f"{11:032x}", png()))
        status = inbox.status()
        self.assertEqual(status["remaining"], 60)
        self.assertEqual(status["ids"], [f"{i:032x}" for i in range(11, 1, -1)])
        self.assertIsNone(inbox.image(f"{1:032x}"))
        now[0] += 61
        self.assertEqual(inbox.status()["remaining"], 0)
        self.assertEqual(len(inbox.status()["ids"]), 10)
        self.assertEqual(draw_pad.Inbox().status()["ids"], [])

    def test_image_validation_and_sender_history(self):
        for invalid in ("not base64", png(1281), png(20, 801), "A" * (draw_pad.MAX_BODY + 1)):
            with self.assertRaises(ValueError):
                draw_pad.validate_image(invalid)
        inbox = draw_pad.Inbox()
        drawing_id = inbox.begin_send(png())
        self.assertEqual(inbox.status()["ids"], [drawing_id])
        self.assertTrue(inbox.status()["delivery"]["pending"])
        with self.assertRaises(ValueError):
            inbox.begin_send(png())
        inbox.finish_send(drawing_id, 1, 2)
        self.assertEqual(inbox.status()["delivery"]["delivered"], 1)

    def test_pin_lock_persistence_and_stale_save_cannot_unlock(self):
        with tempfile.TemporaryDirectory() as root, patch.multiple(
            server, PANEL_CONFIG_FILE=Path(root)/"panel.json",
            PANEL_CONFIG_BACKUP_FILE=Path(root)/"backup.json"
        ), patch.object(server, "_read_thermostat_record", return_value={"thermostat":{}}):
            server._write_panel_config_record({"security":{"settingsCode":"1234"}})
            self.assertFalse(server._draw_change_lock({"app":"drawPad","locked":True,"code":"0000"})["valid"])
            self.assertTrue(server._draw_change_lock({"app":"drawPad","locked":True,"code":"1234"})["valid"])
            self.assertEqual(server._draw_locks(), {"drawPad":True,"storage":False})
            stale = {"security":{"settingsCode":"1234"},"appLocks":{"drawPad":False,"storage":False}}
            server._write_panel_config_record(stale)
            self.assertTrue(server._draw_locks()["drawPad"])
            self.assertTrue(server._draw_change_lock({"app":"storage","locked":True,"code":"1234"})["valid"])
            self.assertTrue(server._draw_change_lock({"app":"drawPad","locked":False,"code":"1234"})["valid"])
            self.assertEqual(server._draw_locks(), {"drawPad":False,"storage":True})
            original = server.PANEL_CONFIG_FILE.read_bytes()
            server._draw_change_lock({"app":"storage","locked":True,"code":"1234"})
            self.assertEqual(server.PANEL_CONFIG_FILE.read_bytes(), original)

    def test_api_local_only_and_storage_lock(self):
        with patch.object(server, "_DRAW_INBOX", draw_pad.Inbox()),              patch.object(server, "_draw_locks", return_value={"drawPad":True,"storage":True}):
            server._DRAW_INBOX.accept("a"*32, png())
            remote = handler(payload={"image":png()})
            server._draw_post(remote, "/api/apps/send")
            remote.send_response.assert_called_once_with(403)
            local = handler(client="127.0.0.1",payload={"image":png()})
            server._draw_post(local, "/api/apps/send")
            local.send_response.assert_called_once_with(403)
            local = handler(client="127.0.0.1")
            server._draw_get(local, "/api/apps/image", {"id":["a"*32]})
            local.send_response.assert_called_once_with(403)
            # Locking Storage doesn't suppress the incoming announcement.
            live = handler(client="127.0.0.1")
            server._draw_get(live, "/api/apps/image", {"id":["a"*32],"live":["1"]})
            live.send_response.assert_called_once_with(200)

    def test_real_encrypted_http_peer_and_isolated_single_use_session(self):
        # Loopback simulates a separate peer; production accepts RFC1918 only.
        with patch.object(server, "_DRAW_INBOX", draw_pad.Inbox()),              patch.object(server, "_photo_sync_pin", return_value="4321"),              patch.object(photo_sync, "lan_ip", return_value=True):
            http = ThreadingHTTPServer(("127.0.0.1",0), server.SmartThermostatHandler)
            t = threading.Thread(target=http.serve_forever, daemon=True); t.start()
            try:
                peer = {"host":"127.0.0.1", "port":http.server_address[1], "id":server._HOUSE_ID}
                self.assertTrue(draw_pad.deliver(peer, "4321", "a"*32, png()))
                self.assertEqual(server._DRAW_INBOX.status()["ids"], ["a"*32])
                with self.assertRaises(Exception):
                    draw_pad.deliver(peer, "1234", "b"*32, png())
                self.assertEqual(server._DRAW_INBOX.status()["ids"], ["a"*32])
            finally:
                http.shutdown(); http.server_close(); t.join(2)
        ip = "192.168.98.73"
        private = photo_sync._new_private()
        public = photo_sync._public(private)
        payload = {"publicKey":public.hex()}
        photo = photo_sync.issue_session(payload, ip, "c"*32, "4321")
        draw = photo_sync.issue_session(payload, ip, "c"*32, "4321", draw=True)
        self.assertEqual(len(photo_sync.session_key(photo["session"], ip, "4321")), 32)
        self.assertEqual(len(photo_sync.session_key(draw["session"], ip, "4321", draw=True)), 32)
        with self.assertRaises(ValueError):
            photo_sync.session_key(draw["session"], ip, "4321", draw=True)
        self.assertEqual(len(photo_sync.session_key(photo["session"], ip, "4321")), 32)

    def test_broadcast_deduplicates_and_reports_delivery(self):
        inbox = draw_pad.Inbox()
        drawing_id = inbox.begin_send(png())
        peers = [{"host":"192.168.9.1","port":8080},{"host":"192.168.9.2","port":8080}]
        with patch.object(photo_sync,"mdns_peers",return_value=[peers[0]]),              patch.object(draw_pad,"deliver",side_effect=[True,False]) as send:
            draw_pad.broadcast(inbox,drawing_id,png(),"4321",lambda:peers)
            self.assertEqual(send.call_count,2)
            self.assertEqual(inbox.status()["delivery"],{"id":drawing_id,"pending":False,"delivered":1,"total":2})


class DrawUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_long_press_and_canvas_discard(self):
        page = apps_ui.AppsPage(main.HoldRoundButton)
        page.resize(1000,620);page.show()
        self.app.processEvents()
        held, opened = [], []
        page.held.connect(held.append); page.opened.connect(opened.append)
        tile = page.tiles["drawPad"][0]
        QTest.mouseClick(tile,Qt.LeftButton)
        self.assertEqual(opened, ["drawPad"])
        QTest.mousePress(tile,Qt.LeftButton)
        QTest.qWait(2100)
        QTest.mouseRelease(tile,Qt.LeftButton)
        self.assertEqual(held, ["drawPad"])
        self.assertEqual(opened, ["drawPad"])
        page.set_locks({"drawPad":True})
        self.assertIn("Locked",page.tiles["drawPad"][1].text())
        canvas = apps_ui.Canvas()
        canvas.resize(800,500);canvas.show()
        QTest.mouseClick(canvas,Qt.LeftButton,pos=QPoint(400,250))
        self.assertTrue(canvas.dirty)
        self.assertNotEqual(canvas.image.pixelColor(640,400).name(),"#ffffff")
        self.assertTrue(draw_pad.validate_image(canvas.encode()))
        canvas.reset()
        self.assertFalse(canvas.dirty)
        self.assertEqual(canvas.image.pixelColor(640,400).name(),"#ffffff")
        page.close();canvas.close()

    def test_camera_preempts_drawing_then_restores_editor_and_expiry(self):
        with ExitStack() as stack:
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state","poll_visible_page_now",
                         "refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async"):
                stack.enter_context(patch.object(main.MainWindow,name,lambda *a,**k:None))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            stack.enter_context(patch.object(CameraController,"tick",lambda *a:None))
            stack.enter_context(patch.object(CameraScreen,"poll",lambda *a:None))
            stack.enter_context(patch.object(apps_ui.AppsController,"submit",lambda *a,**k:None))
            window=main.MainWindow()
            try:
                for timer in window.findChildren(QTimer): timer.stop()
                window.resize(1000,620);window.show();self.app.processEvents()
                self.assertEqual(list(window.header.nav.buttons),
                    ["House","Blinds","Audio","Thermostat","Lights","Room","Apps","Camera"])
                window.s.config["camera"]={**config(),"triggerCameras":[entry(50)]}
                window.refresh_camera_feature()
                window.set_page("Apps")
                ui=window.apps_controller
                ui.open_draw()
                self.app.processEvents()
                self.assertTrue(ui.surface.isVisible())
                canvas=ui.canvas
                QTest.mouseClick(canvas,Qt.LeftButton,pos=QPoint(200,200))
                self.assertTrue(canvas.dirty)
                ui.apply_status({"instance":"test","ids":["a"*32],"remaining":60,"image":png()})
                self.assertTrue(ui.temporary.isVisible())
                self.assertGreater(ui.deadline-time.monotonic(),58)
                window.camera_controller.show_trigger()
                self.app.processEvents()
                self.assertEqual(window.current_name,"Camera")
                self.assertFalse(ui.temporary.isVisible())
                self.assertFalse(ui.surface.isVisible())
                window.camera_controller.finish()
                self.app.processEvents()
                self.assertEqual(window.current_name,"Apps")
                self.assertTrue(ui.temporary.isVisible())
                self.assertIs(ui.canvas,canvas)
                ui.deadline=time.monotonic()-1
                ui.reconcile()
                self.assertFalse(ui.temporary.isVisible())
                self.assertTrue(ui.surface.isVisible())
                self.assertTrue(ui.canvas.dirty)
                ui.close()
                self.assertIsNone(ui.canvas)
                self.assertFalse(ui.surface.isVisible())
                ui.open_draw()
                self.assertFalse(ui.canvas.dirty)
                QTest.mouseClick(ui.canvas,Qt.LeftButton,pos=QPoint(200,200))
                self.assertTrue(ui.canvas.dirty)
                # Exercise send success, including clearing the current editor.
                fake = Mock()
                fake.post.return_value = {"ok":True,"id":"b"*32}
                fake.get.return_value = {"ok":True,"image":png()}
                ui.api = fake
                def immediate(name, work, done, failed=None):
                    if name == "poll":
                        return False
                    done(work())
                    return True
                with patch.object(ui,"submit",side_effect=immediate):
                    ui.send()
                    self.assertFalse(ui.canvas.dirty)
                    self.assertEqual(fake.post.call_args.args[0],"/api/apps/send")
                    ui.close()
                    ui.instance = "test"
                    ui.ids = ["b"*32, "a"*32]
                    ui.open_storage()
                    self.assertEqual(ui.mode,"storage")
                    ui.open_history()
                    self.app.processEvents()
                    from PyQt5.QtWidgets import QPushButton
                    thumbnails = [b for b in ui.surface.findChildren(QPushButton) if not b.icon().isNull() and b.isVisible()]
                    self.assertEqual(len(thumbnails),2)
                    QTest.mouseClick(thumbnails[0],Qt.LeftButton)
                    self.app.processEvents()
                    self.assertEqual(ui.mode,"saved")
                    close = next(b for b in ui.surface.findChildren(QPushButton) if b.text()=="✕" and b.isVisible())
                    QTest.mouseClick(close,Qt.LeftButton)
                    self.assertEqual(ui.mode,"history")
                    ui.close()
            finally:
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()
