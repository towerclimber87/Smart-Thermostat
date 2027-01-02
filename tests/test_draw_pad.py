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
from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QTimer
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

    def test_gallery_snapshot_ten_cached_thumbnails_and_permissions(self):
        inbox = draw_pad.Inbox()
        for i in range(12):
            self.assertTrue(inbox.accept(f"{i:032x}",png(640,400)))
        gallery = inbox.gallery()
        self.assertEqual(gallery["ids"],[f"{i:032x}" for i in range(11,1,-1)])
        self.assertEqual([item["id"] for item in gallery["items"]],gallery["ids"])
        for item in gallery["items"]:
            with Image.open(io.BytesIO(base64.b64decode(item["thumbnail"]))) as image:
                self.assertLessEqual(image.width,256)
                self.assertLessEqual(image.height,160)
        with patch("PIL.Image.open",side_effect=AssertionError("uncached thumbnail read")):
            self.assertEqual(inbox.gallery(),gallery)
        with patch.object(server,"_DRAW_INBOX",inbox), patch.object(server,"_draw_locks",return_value={"drawPad":False,"storage":False}), patch.object(server,"_screen_lock_status_payload",return_value={"locked":False}):
            local = handler(client="127.0.0.1")
            server._draw_get(local,"/api/apps/gallery",{})
            local.send_response.assert_called_once_with(200)
            self.assertEqual(json.loads(local.wfile.getvalue()),gallery)
            remote=handler()
            server._draw_get(remote,"/api/apps/gallery",{})
            remote.send_response.assert_called_once_with(403)
        with patch.object(server,"_DRAW_INBOX",inbox), patch.object(server,"_draw_locks",return_value={"drawPad":False,"storage":True}):
            local=handler(client="127.0.0.1")
            server._draw_get(local,"/api/apps/gallery",{})
            local.send_response.assert_called_once_with(403)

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
            self.assertEqual(server._draw_locks(), {"drawPad":True,"storage":False,"games":False,"chores":False})
            stale = {"security":{"settingsCode":"1234"},"appLocks":{"drawPad":False,"storage":False}}
            server._write_panel_config_record(stale)
            self.assertTrue(server._draw_locks()["drawPad"])
            self.assertTrue(server._draw_change_lock({"app":"storage","locked":True,"code":"1234"})["valid"])
            self.assertTrue(server._draw_change_lock({"app":"drawPad","locked":False,"code":"1234"})["valid"])
            self.assertEqual(server._draw_locks(), {"drawPad":False,"storage":True,"games":False,"chores":False})
            self.assertFalse(server._draw_change_lock({"app":"chores","locked":True,"code":"0000"})["valid"])
            self.assertTrue(server._draw_change_lock({"app":"chores","locked":True,"code":"1234"})["valid"])
            self.assertTrue(server._draw_locks()["chores"])
            server._write_panel_config_record(stale)
            self.assertTrue(server._draw_locks()["chores"])
            self.assertTrue(server._draw_change_lock({"app":"chores","locked":False,"code":"1234"})["valid"])
            self.assertFalse(server._draw_locks()["chores"])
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

    def test_apps_two_rows_storage_position_and_touch(self):
        page = apps_ui.AppsPage(main.HoldRoundButton)
        page.resize(800, 378); page.show()
        try:
            for locks in ({}, {name:True for name in page.tiles}):
                page.set_locks(locks)
                self.app.processEvents()
                draw, games, chores, storage = (page.tiles[key][0] for key in
                                                  ("drawPad", "games", "chores", "storage"))
                self.assertEqual(draw.y(), games.y())
                self.assertEqual(draw.y(), chores.y())
                self.assertLess(draw.x(), games.x())
                self.assertLess(games.x(), chores.x())
                self.assertEqual(draw.x(), storage.x())
                self.assertGreater(storage.y(), page.tiles["drawPad"][1].geometry().bottom())
                self.assertEqual(page.height(), 378)
                for tile, caption in page.tiles.values():
                    self.assertTrue(page.rect().contains(tile.geometry()))
                    self.assertTrue(page.rect().contains(caption.geometry()))
                    self.assertLessEqual(caption.heightForWidth(caption.width()), caption.height())
            held, opened = [], []
            page.held.connect(held.append); page.opened.connect(opened.append)
            QTest.mouseClick(storage, Qt.LeftButton)
            self.assertEqual(opened, ["storage"])
            QTest.mousePress(storage, Qt.LeftButton)
            QTest.qWait(2100)
            QTest.mouseRelease(storage, Qt.LeftButton)
            self.assertEqual(held, ["storage"])
            self.assertEqual(opened, ["storage"])
        finally:
            page.close()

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
        self.assertEqual(canvas.image.size(), canvas.size())
        self.assertNotEqual(canvas.image.pixelColor(400,250).name(),"#ffffff")
        self.assertTrue(draw_pad.validate_image(canvas.encode()))
        canvas.reset()
        self.assertFalse(canvas.dirty)
        self.assertEqual(canvas.image.pixelColor(400,250).name(),"#ffffff")
        page.close();canvas.close()

    def test_canvas_dirty_region_tile_undo_and_terminal_touch(self):
        class Measured(apps_ui.Canvas):
            def __init__(self):
                self.paint_regions = []
                super().__init__()
            def paintEvent(self, event):
                self.paint_regions.append(event.rect())
                super().paintEvent(event)
        canvas = Measured()
        canvas.resize(868,620); canvas.show(); self.app.processEvents()
        try:
            self.assertEqual(canvas.image.size(),canvas.size())
            self.assertTrue(canvas.testAttribute(Qt.WA_OpaquePaintEvent))
            canvas.paint_regions.clear()
            canvas.stroke(QPointF(100,110),True)
            self.app.processEvents()
            canvas.stroke(QPointF(106,114))
            self.app.processEvents()
            self.assertTrue(canvas.paint_regions)
            self.assertTrue(all(r.width()*r.height()<2000 for r in canvas.paint_regions),
                            canvas.paint_regions)
            self.assertLessEqual(len(canvas.undo_stack[0][0]),4)
            self.assertNotEqual(canvas.image.pixelColor(100,110).name(),"#ffffff")
            canvas.end_stroke()
            canvas.width_px = 16
            canvas.stroke(QPointF(110,110),True)
            canvas.stroke(QPointF(135,110))
            canvas.end_stroke()
            self.assertNotEqual(canvas.image.pixelColor(130,110).name(),"#ffffff")
            canvas.undo()
            self.assertEqual(canvas.image.pixelColor(130,110).name(),"#ffffff")
            self.assertNotEqual(canvas.image.pixelColor(100,110).name(),"#ffffff")
            canvas.undo()
            self.assertFalse(canvas.dirty)
            self.assertEqual(canvas.image.pixelColor(100,110).name(),"#ffffff")

            # Synthetic raw touchscreen sequence: final release point is inked,
            # a second finger does not redirect the current stroke.
            def point(ident,x,y,state):
                value=Mock()
                value.id.return_value=ident;value.pos.return_value=QPointF(x,y)
                value.state.return_value=state
                return value
            def touch(event_type,*points):
                event=Mock()
                event.type.return_value=event_type
                event.touchPoints.return_value=list(points)
                canvas.event(event)
                event.accept.assert_called_once()
            touch(QEvent.TouchBegin,point(7,40,50,Qt.TouchPointPressed))
            touch(QEvent.TouchUpdate,point(8,500,500,Qt.TouchPointPressed),point(7,70,50,Qt.TouchPointMoved))
            touch(QEvent.TouchEnd,point(7,90,50,Qt.TouchPointReleased))
            self.assertNotEqual(canvas.image.pixelColor(90,50).name(),"#ffffff")
            self.assertEqual(canvas.image.pixelColor(500,500).name(),"#ffffff")
            self.assertIsNone(canvas.last)
            # Bound larger displays and preserve an existing drawing through resize.
            image_before=canvas.image.copy()
            canvas.resize(1600,1000);self.app.processEvents()
            self.assertEqual(canvas.image,image_before)
            canvas.reset()
            self.assertLessEqual(canvas.image.width(),1280)
            self.assertLessEqual(canvas.image.height(),800)
            self.assertTrue(draw_pad.validate_image(canvas.encode()))
        finally:
            canvas.close();canvas.deleteLater()
            self.app.processEvents()

    def test_completed_ink_survives_parent_touch_and_late_launcher(self):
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
                for timer in window.findChildren(QTimer):timer.stop()
                window.resize(1000,620);window.show();self.app.processEvents()
                window.set_page("Apps");ui=window.apps_controller
                ui.open_draw();self.app.processEvents()
                canvas=ui.canvas
                def raw(kind,x,y,ident=1):
                    point=Mock()
                    point.id.return_value=ident
                    point.screenPos.return_value=QPointF(canvas.mapToGlobal(QPoint(x,y)))
                    point.state.return_value={QEvent.TouchBegin:Qt.TouchPointPressed,
                                              QEvent.TouchUpdate:Qt.TouchPointMoved,
                                              QEvent.TouchEnd:Qt.TouchPointReleased}[kind]
                    event=Mock()
                    event.type.return_value=kind
                    event.touchPoints.return_value=[point]
                    self.assertTrue(window.eventFilter(window,event))
                    event.accept.assert_called()
                def line(x1,y1,x2,y2):
                    raw(QEvent.TouchBegin,x1,y1)
                    raw(QEvent.TouchUpdate,(x1+x2)//2,(y1+y2)//2)
                    raw(QEvent.TouchEnd,x2,y2)
                    self.app.processEvents()
                # Three strokes form H, then a new stroke directly above the
                # obscured Draw Pad launcher. Neither may reset existing ink.
                line(180,180,180,380);line(300,180,300,380);line(180,280,300,280)
                before=canvas.image.copy()
                tile=ui.page.tiles["drawPad"][0]
                where=canvas.mapFromGlobal(tile.mapToGlobal(tile.rect().center()))
                self.assertIsNone(window._button_at_touch_point(tile.mapToGlobal(tile.rect().center())))
                ui.open_app("drawPad")
                ui.open_draw()
                self.assertIs(ui.canvas,canvas)
                self.assertEqual(canvas.image,before)
                line(where.x(),170,where.x(),390)
                self.assertIs(ui.canvas,canvas)
                self.assertNotEqual(canvas.image.pixelColor(where.x(),250).name(),"#ffffff")
                for x,y in ((180,200),(300,240),(230,280)):
                    self.assertEqual(canvas.image.pixelColor(x,y),before.pixelColor(x,y))
                    self.assertNotEqual(canvas.image.pixelColor(x,y).name(),"#ffffff")
                # A queued full repaint must show both letters, not just the newest stroke.
                canvas.update();self.app.processEvents()
                displayed=canvas.grab().toImage()
                self.assertNotEqual(displayed.pixelColor(180,200).name(),"#ffffff")
                self.assertNotEqual(displayed.pixelColor(where.x(),250).name(),"#ffffff")
                canvas.undo()
                self.assertEqual(canvas.image,before)
            finally:
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()

    def test_dismiss_live_drawing_without_tapping_underlying_page(self):
        with ExitStack() as stack:
            for name in ("boot", "report_screen_lock_state", "apply_alexa_lockout_state",
                         "poll_visible_page_now", "refresh_alarm_state", "update_sync_button_state",
                         "_ui_stall_watchdog", "run_async"):
                stack.enter_context(patch.object(main.MainWindow, name, lambda *a, **k: None))
            stack.enter_context(patch.object(main.MainWindow, "read_screen_brightness_percent", return_value=100))
            stack.enter_context(patch.object(main.Page, "run_async", lambda *a, **k: None))
            stack.enter_context(patch.object(CameraController, "tick", lambda *a: None))
            stack.enter_context(patch.object(CameraScreen, "poll", lambda *a: None))
            stack.enter_context(patch.object(apps_ui.AppsController, "submit", lambda *a, **k: None))
            window = main.MainWindow()
            try:
                for timer in window.findChildren(QTimer):
                    timer.stop()
                window.resize(1000, 620)
                window.show()
                self.app.processEvents()
                window.s.config["camera"] = {**config(), "triggerCameras": [entry(50)]}
                window.refresh_camera_feature()
                window.set_page("Apps")
                ui = window.apps_controller
                ui.open_draw()
                self.app.processEvents()
                canvas = ui.canvas
                QTest.mouseClick(canvas, Qt.LeftButton, pos=QPoint(180, 180))
                before = canvas.image.copy()
                first, second, third = "a"*32, "b"*32, "c"*32
                def status(ids, instance="test", remaining=60, image=True):
                    data = {"instance": instance, "ids": ids, "remaining": remaining}
                    if image:
                        data["image"] = png()
                    ui.apply_status(data)
                status([first])
                self.assertTrue(ui.temporary.isVisible())
                self.assertFalse(ui.surface.isVisible())
                # Dismiss on release, not the press: the latter must never
                # uncover a button or drawing canvas under a still-held finger.
                at = QPoint(350, 200)
                QTest.mousePress(ui.temporary, Qt.LeftButton, pos=at)
                self.assertTrue(ui.temporary.isVisible())
                QTest.mouseRelease(ui.temporary, Qt.LeftButton, pos=at)
                self.assertFalse(ui.temporary.isVisible())
                self.assertTrue(ui.surface.isVisible())
                self.assertEqual(ui.deadline, 0)
                self.assertFalse(ui.expiry.isActive())
                self.assertEqual(ui.ids, [first])
                self.assertIs(ui.canvas, canvas)
                self.assertEqual(canvas.image, before)
                # The same inbox record (including a duplicate image-bearing
                # response) cannot reappear; a genuinely new drawing can.
                status([first], image=False, remaining=59)
                status([first], remaining=58)
                self.assertFalse(ui.temporary.isVisible())
                status([second, first])
                self.assertTrue(ui.temporary.isVisible())
                # Use the touch event filter path directly for raw touch and
                # emulate a duplicate touchscreen-generated mouse click.
                point = Mock()
                point.screenPos.return_value = QPointF(ui.temporary.mapToGlobal(at))
                def touch(kind, target=None, points=None):
                    ev = Mock()
                    ev.type.return_value = kind
                    ev.touchPoints.return_value = [point] if points is None else points
                    self.assertTrue(window.eventFilter(target if target is not None else ui.temporary, ev))
                    ev.accept.assert_called()
                touch(QEvent.TouchBegin)
                touch(QEvent.TouchCancel)
                self.assertTrue(ui.temporary.isVisible())
                touch(QEvent.TouchBegin)
                self.assertTrue(ui.temporary.isVisible())
                # A tap is intentional wake activity, even if the incoming
                # announcement temporarily woke an automatically slept panel.
                ui.auto_wake = True
                with patch.object(window, "enter_display_sleep") as sleep:
                    touch(QEvent.TouchEnd, target=window, points=[])
                    sleep.assert_not_called()
                self.assertFalse(ui.auto_wake)
                self.assertEqual(ui.dismissed_id, second)
                self.assertFalse(ui.temporary.isVisible())
                self.assertEqual(ui.ids, [second, first])
                self.assertEqual(canvas.image, before)
                QTest.mouseClick(canvas, Qt.LeftButton,
                                 pos=canvas.mapFromGlobal(ui.temporary.mapToGlobal(at)))
                self.assertEqual(canvas.image, before)
                # A new intentional click elsewhere is not blocked.
                QTest.mouseClick(canvas, Qt.LeftButton, pos=QPoint(500, 300))
                self.assertNotEqual(canvas.image, before)
                status([third, second, first])
                self.assertTrue(ui.temporary.isVisible())
                window.camera_controller.show_trigger()
                self.app.processEvents()
                self.assertFalse(ui.temporary.isVisible())
                self.assertEqual(window.current_name, "Camera")
                window.camera_controller.finish()
                self.app.processEvents()
                self.assertTrue(ui.temporary.isVisible())
                QTest.mouseClick(ui.temporary, Qt.LeftButton, pos=QPoint(560, 300))
                self.assertFalse(ui.temporary.isVisible())
                self.assertTrue(ui.surface.isVisible())
                self.assertEqual(ui.ids, [third, second, first])
                # New backend instance is independent of previous dismissals.
                status([third], instance="new")
                self.assertTrue(ui.temporary.isVisible())
                ui.deadline = time.monotonic() - 1
                ui.reconcile()
                self.assertFalse(ui.temporary.isVisible())
                self.assertTrue(ui.surface.isVisible())
            finally:
                self.app.removeEventFilter(window)
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                self.app.processEvents()

    def test_sender_return_while_camera_active_tap_and_poll_fallback(self):
        with ExitStack() as stack:
            for name in ("boot", "report_screen_lock_state", "apply_alexa_lockout_state",
                         "poll_visible_page_now", "refresh_alarm_state", "update_sync_button_state",
                         "_ui_stall_watchdog", "run_async"):
                stack.enter_context(patch.object(main.MainWindow, name, lambda *a, **k: None))
            stack.enter_context(patch.object(main.MainWindow, "read_screen_brightness_percent", return_value=100))
            stack.enter_context(patch.object(main.Page, "run_async", lambda *a, **k: None))
            stack.enter_context(patch.object(CameraController, "tick", lambda *a: None))
            stack.enter_context(patch.object(CameraScreen, "poll", lambda *a: None))
            stack.enter_context(patch.object(apps_ui.AppsController, "submit", lambda *a, **k: None))
            window = main.MainWindow()
            try:
                for timer in window.findChildren(QTimer):
                    timer.stop()
                window.resize(1000,620);window.show();self.app.processEvents()
                window.s.config["camera"]={**config(),"triggerCameras":[entry(50)]}
                window.refresh_camera_feature()
                ui=window.apps_controller
                fake=Mock()
                fake.get.return_value={"locks":{"drawPad":False,"storage":False}}
                ui.api=fake
                def immediate(name,work,done,failed=None):
                    if name=="poll":
                        return False
                    done(work())
                    return True
                def send(drawing_id):
                    window.set_page("Apps")
                    ui.open_draw()
                    self.app.processEvents()
                    QTest.mouseClick(ui.canvas,Qt.LeftButton,pos=QPoint(250,250))
                    fake.post.return_value={"ok":True,"id":drawing_id}
                    ui.send()
                    self.assertTrue(ui._send_return_timer.isActive())
                def status(drawing_id):
                    ui.apply_status({"instance":"test","ids":[drawing_id],"remaining":60,"image":png()})
                with patch.object(ui,"submit",side_effect=immediate):
                    first, second, third, fourth = "a"*32,"b"*32,"c"*32,"d"*32
                    send(first)
                    window.camera_controller.show_trigger()
                    self.app.processEvents()
                    self.assertEqual(window.current_name,"Camera")
                    status(first)
                    self.assertEqual(window.camera_controller.prior,"Thermostat")
                    self.assertEqual(window.current_name,"Camera")
                    self.assertFalse(ui.temporary.isVisible())
                    self.assertIsNone(ui.canvas)
                    window.camera_controller.finish()
                    self.app.processEvents()
                    self.assertEqual(window.current_name,"Thermostat")
                    self.assertTrue(ui.temporary.isVisible())
                    QTest.mouseClick(ui.temporary,Qt.LeftButton,pos=QPoint(400,300))
                    self.assertFalse(ui.temporary.isVisible())
                    self.assertEqual(window.current_name,"Thermostat")

                    send(second)
                    status(second)
                    self.assertEqual(window.current_name,"Thermostat")
                    self.assertTrue(ui.temporary.isVisible())
                    window.camera_controller.show_trigger()
                    self.assertEqual(window.current_name,"Camera")
                    ui.deadline=time.monotonic()-1
                    ui.reconcile()
                    self.assertEqual(window.current_name,"Camera")
                    window.camera_controller.finish()
                    self.app.processEvents()
                    self.assertEqual(window.current_name,"Thermostat")
                    self.assertFalse(ui.temporary.isVisible())

                    send(third)
                    # A missing status response must not leave the editor disabled
                    # indefinitely; the bounded fallback selects Thermostat.
                    ui.finish_send_return()
                    self.assertFalse(ui._send_return_timer.isActive())
                    self.assertIsNone(ui.canvas)
                    self.assertEqual(window.current_name,"Thermostat")
                    status(third)
                    self.assertTrue(ui.temporary.isVisible())
                    QTest.mouseClick(ui.temporary,Qt.LeftButton,pos=QPoint(400,300))
                    self.assertEqual(window.current_name,"Thermostat")
                    self.assertFalse(ui.temporary.isVisible())

                    # Normal incoming drawings never change the receiving page.
                    window.set_page("Lights")
                    status(fourth)
                    self.assertTrue(ui.temporary.isVisible())
                    QTest.mouseClick(ui.temporary,Qt.LeftButton,pos=QPoint(400,300))
                    self.assertFalse(ui.temporary.isVisible())
                    self.assertEqual(window.current_name,"Lights")
            finally:
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()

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
                self.assertTrue(ui.editor_active())
                self.assertTrue(window.camera_controller.allowed())
                with patch.object(window._photo_scan_pool,"submit") as scan:
                    window.poll_photo_frame()
                    scan.assert_not_called()
                with patch.object(ui.surface,"raise_", wraps=ui.surface.raise_) as raised:
                    ui.reconcile()
                    ui.reconcile()
                    raised.assert_not_called()
                canvas=ui.canvas
                from PyQt5.QtWidgets import QPushButton
                close_button=next(b for b in ui.surface.findChildren(QPushButton) if b.text()=="Close")
                clear_y=ui.clear_button.mapTo(ui.surface,QPoint(0,0)).y()
                send_y=ui.send_button.mapTo(ui.surface,QPoint(0,0)).y()
                close_y=close_button.mapTo(ui.surface,QPoint(0,0)).y()
                self.assertLess(clear_y,send_y)
                self.assertLess(send_y,close_y)
                bottom_gap=ui.surface.height()-close_y-close_button.height()
                self.assertGreaterEqual(bottom_gap,80)
                self.assertLessEqual(bottom_gap,110)
                QTest.mouseClick(canvas,Qt.LeftButton,pos=QPoint(200,200))
                self.assertTrue(canvas.dirty)
                ui.set_pen(16)
                ui.set_color("#e53935")
                QTest.mouseClick(canvas,Qt.LeftButton,pos=QPoint(300,220))
                self.assertTrue(canvas.undo_stack)
                ui.ids=["f"*32]
                with patch.object(ui,"submit") as submit:
                    QTest.mouseClick(ui.clear_button,Qt.LeftButton)
                    self.assertIs(ui.canvas,canvas)
                    self.assertFalse(canvas.dirty)
                    self.assertFalse(canvas.undo_stack)
                    self.assertEqual(canvas.image.pixelColor(200,200).name(),"#ffffff")
                    self.assertEqual(canvas.image.pixelColor(300,220).name(),"#ffffff")
                    self.assertEqual(canvas.width_px,16)
                    self.assertEqual(canvas.color.name(),"#e53935")
                    self.assertEqual(ui.ids,["f"*32])
                    self.assertTrue(ui.surface.isVisible())
                    ui.send()
                    submit.assert_not_called()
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
                gallery_inbox=draw_pad.Inbox()
                for i in range(10):
                    gallery_inbox.accept(f"{i:032x}",png(640,400))
                fake.get.side_effect=lambda path,**kw: gallery_inbox.gallery() if path=="/api/apps/gallery" else {"ok":True,"image":png(),"locks":{"drawPad":False,"storage":False}}
                ui.api = fake
                def immediate(name, work, done, failed=None):
                    if name == "poll":
                        return False
                    done(work())
                    return True
                jobs = []
                def deferred(name, work, done, failed=None):
                    jobs.append((name,work,done,failed))
                    return True
                with patch.object(ui,"submit",side_effect=deferred), patch.object(apps_ui,"encode_image",wraps=apps_ui.encode_image) as encode:
                    ui.send()
                    encode.assert_not_called()
                    self.assertFalse(ui.canvas.isEnabled())
                    self.assertFalse(ui.clear_button.isEnabled())
                    ui.clear_canvas()
                    self.assertTrue(ui.canvas.dirty)
                    jobs[-1][3]("simulated network failure")
                    self.assertTrue(ui.canvas.isEnabled())
                    self.assertTrue(ui.clear_button.isEnabled())
                    self.assertTrue(ui.canvas.dirty)
                with patch.object(ui,"submit",side_effect=immediate):
                    ui.send()
                    self.assertFalse(ui.canvas.isEnabled())
                    self.assertEqual(fake.post.call_args.args[0],"/api/apps/send")
                    ui.apply_status({"instance":"test","ids":["b"*32,"a"*32],"remaining":60,"image":png()})
                    self.assertTrue(ui.temporary.isVisible())
                    self.assertGreater(ui.deadline-time.monotonic(),58)
                    self.assertEqual(window.current_name,"Thermostat")
                    self.assertIsNone(ui.canvas)
                    self.assertFalse(ui.surface.isVisible())
                    ui.deadline=time.monotonic()-1
                    ui.reconcile()
                    self.assertFalse(ui.temporary.isVisible())
                    self.assertEqual(window.current_name,"Thermostat")
                    window.set_page("Apps")
                    ui.open_storage()
                    self.assertEqual(ui.mode,"storage")
                    self.app.processEvents()
                    from PyQt5.QtWidgets import QPushButton, QLabel
                    tile = next(b for b in ui.surface.findChildren(QPushButton)
                                if b.isVisible() and b.accessibleName()=="Draw Pad Storage")
                    launcher = ui.page.tiles["drawPad"][0]
                    # The submenu keeps the original full-size tile; the
                    # two-row launcher uses compact tiles with the same artwork.
                    self.assertEqual((tile.width(), tile.height()), (158,155))
                    self.assertEqual((tile.iconSize().width(), tile.iconSize().height()), (100,100))
                    self.assertEqual(tile.icon().pixmap(launcher.iconSize()).toImage(),
                                     launcher.icon().pixmap(launcher.iconSize()).toImage())
                    self.assertTrue(any(l.isVisible() and l.text()=="Draw Pad Storage"
                                        for l in ui.surface.findChildren(QLabel)))
                    QTest.mouseClick(tile,Qt.LeftButton)
                    self.assertEqual(ui.mode,"history")
                    self.app.processEvents()
                    thumbnails = [b for b in ui.surface.findChildren(QPushButton) if not b.icon().isNull() and b.isVisible()]
                    self.assertEqual(len(thumbnails),10)
                    self.assertEqual(ui.gallery_grid.itemAtPosition(0,0).widget().accessibleName(),"Newest drawing")
                    self.assertIsNotNone(ui.gallery_grid.itemAtPosition(1,4))
                    self.assertEqual(ui.gallery_message.text(),"10 drawings · newest first")
                    self.assertEqual(sum(call.args[0]=="/api/apps/gallery" for call in fake.get.call_args_list),1)
                    # A failed refresh must not silently blank an already loaded
                    # gallery, except when the server revokes access.
                    def fail_refresh(name,work,done,failed=None):
                        if name=="history":
                            failed("temporary timeout")
                        return True
                    ui.storage_revision=None
                    ui._gallery_retry_at=0
                    with patch.object(ui,"submit",side_effect=fail_refresh):
                        ui.render_history()
                    self.assertEqual(ui.gallery_grid.count(),10)
                    self.assertIn("Retrying",ui.gallery_message.text())
                    ui._gallery_retry_at=0
                    with patch.object(ui,"submit",side_effect=lambda name,work,done,failed=None:failed("HTTP Error 403: Forbidden")):
                        ui.render_history()
                    self.assertEqual(ui.gallery_grid.count(),0)
                    self.assertEqual(ui.gallery_message.text(),"Storage is locked.")
                    ui._gallery_retry_at=0
                    ui.render_history()
                    self.assertEqual(ui.gallery_grid.count(),10)
                    QTest.mouseClick(ui.gallery_grid.itemAtPosition(0,0).widget(),Qt.LeftButton)
                    self.assertEqual(fake.get.call_args.args[0],"/api/apps/image?id="+f"{9:032x}")
                    self.app.processEvents()
                    self.assertEqual(ui.mode,"saved")
                    saved = next(v for v in ui.surface.findChildren(apps_ui.ImageView) if v.isVisible())
                    QTest.mouseClick(saved, Qt.LeftButton, pos=QPoint(60,60))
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
