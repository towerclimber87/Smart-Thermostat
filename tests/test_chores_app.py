"""Backend and native offscreen Chores integration tests."""
from __future__ import annotations
import copy
import json
import os
import subprocess
import sys
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT / "native_app"))
import server
from test_web_mirror import handler
from PyQt5.QtCore import QCoreApplication,QEvent,QTimer,Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication,QLabel,QPushButton
import main
import apps_ui
from chores_ui import ChoresBoard,group_assignments
from camera_view import CameraController
from camera_view import CameraScreen

PAYLOAD = {
    "ok":True,"date":"2026-12-31","enabled":True,"kids":[
        {"id":1,"display_name":"Alpha","nickname":"Al","assignments":[
            {"id":1,"name":"Brush teeth","start_time":"07:00","scheduled_date":"2026-12-31","state":"completed"},
            {"id":2,"name":"Make bed","start_time":"07:00","scheduled_date":"2026-12-30","state":"pending","overdue":True,"carried_over":True},
            {"id":3,"name":"Laundry","start_time":"16:00","scheduled_date":"2026-12-31","state":"awaiting_approval","pending_kind":"skip"},
            {"id":4,"name":"Trash","start_time":"","scheduled_date":"2026-12-31","state":"waived"},
        ]},
        {"id":2,"display_name":"Beta","nickname":"","assignments":[]},
    ]
}
CFG = {"url":"http://family.test","apiKey":"fcapi_test_key"}


class BackendTests(unittest.TestCase):
    def setUp(self):
        stack=ExitStack(); self.addCleanup(stack.close)
        self.cfg=stack.enter_context(patch.object(server,"_family_center_config",return_value=dict(CFG)))
        self.lock=stack.enter_context(patch.object(server,"_draw_locks",return_value={"chores":False}))
        self.screen=stack.enter_context(patch.object(server,"_screen_lock_status_payload",return_value={"locked":False}))
        self.fetch=stack.enter_context(patch.object(server,"_family_center_http_json",return_value=copy.deepcopy(PAYLOAD)))

    def test_loopback_and_existing_credentials_only(self):
        remote=handler()
        server._draw_get(remote,"/api/apps/chores",{})
        remote.send_response.assert_called_once_with(403)
        self.fetch.assert_not_called()
        local=handler(client="127.0.0.1")
        server._draw_get(local,"/api/apps/chores",{})
        local.send_response.assert_called_once_with(200)
        payload=json.loads(local.wfile.getvalue())
        self.assertTrue(payload["configured"])
        self.assertEqual(payload["kids"][0]["assignments"][0]["state"],"completed")
        self.assertNotIn("apiKey",payload)
        self.fetch.assert_called_once_with(CFG["url"], CFG["apiKey"], "/api/v1/chores/today")

    def test_only_today_and_yesterday_show_using_family_center_date(self):
        # The API date is authoritative, including across a year boundary.
        payload = copy.deepcopy(PAYLOAD)
        payload["date"] = "2027-01-02"
        items = []
        states = ("pending", "completed", "waived", "awaiting_approval")
        for day in ("2027-01-02", "2027-01-01", "2026-12-31", "2026-12-29", "2027-01-03", ""):
            for state in states:
                items.append({"id": len(items) + 1, "name": "Chore", "scheduled_date": day,
                              "state": state, "pending_kind": "skip" if state == "awaiting_approval" else "",
                              "carried_over": day < payload["date"], "overdue": day < payload["date"]})
        payload["kids"][0]["assignments"] = items
        payload["kids"][1]["assignments"] = [items[12]]  # Old-only child remains on board.
        self.fetch.return_value = payload
        local = handler(client="127.0.0.1")
        server._draw_get(local, "/api/apps/chores", {})
        result = json.loads(local.wfile.getvalue())
        self.assertTrue(result["ok"])
        self.assertEqual(result["date"], "2027-01-02")
        self.assertEqual([a["id"] for a in result["kids"][0]["assignments"]], list(range(1,9)))
        self.assertEqual([a["state"] for a in result["kids"][0]["assignments"]], list(states)*2)
        self.assertEqual(result["kids"][0]["assignments"][7]["pending_kind"], "skip")
        self.assertEqual(result["kids"][1]["assignments"], [])
        self.assertEqual(len(payload["kids"][0]["assignments"]), 24)  # Read-only.
        # An open board refresh after midnight naturally drops yesterday's
        # carryover and can show the newly current occurrence.
        payload["date"] = "2027-01-03"
        result = server._family_center_chores_payload()
        self.assertEqual([a["id"] for a in result["kids"][0]["assignments"]], [1,2,3,4,17,18,19,20])

    def test_invalid_family_center_date_fails_without_using_panel_clock(self):
        for invalid in ("", "2027-02-30", "20270102", "2027-W01-1"):
            with self.subTest(invalid=invalid):
                payload = copy.deepcopy(PAYLOAD)
                payload["date"] = invalid
                self.fetch.return_value = payload
                result = server._family_center_chores_payload()
                self.assertFalse(result["ok"])
                self.assertIn("Invalid chores date", result["error"])

    def test_locks_and_unconfigured(self):
        self.lock.return_value={"chores":True}
        self.assertTrue(server._family_center_chores_payload()["locked"])
        self.lock.return_value={"chores":False}
        self.screen.return_value={"locked":True}
        self.assertTrue(server._family_center_chores_payload()["locked"])
        self.screen.return_value={"locked":False}
        self.cfg.return_value={"url":"","apiKey":""}
        self.assertFalse(server._family_center_chores_payload()["configured"])
        self.fetch.assert_not_called()

    def test_late_lock_and_changed_configuration(self):
        self.lock.side_effect=[{"chores":False},{"chores":True}]
        self.assertTrue(server._family_center_chores_payload()["locked"])
        self.lock.side_effect=None
        self.cfg.side_effect=[CFG,{"url":"http://different.test","apiKey":"fcapi_new"}]
        self.assertFalse(server._family_center_chores_payload()["ok"])

    def test_old_server_invalid_payload_and_single_flight(self):
        def old(*args):
            raise ValueError("missing") from HTTPError("http://family.test",404,"",{},None)
        self.fetch.side_effect=old
        self.assertIn("Update the Kids",server._family_center_chores_payload()["error"])
        self.fetch.side_effect=None
        self.fetch.return_value={"ok":True,"kids":[]}
        self.assertFalse(server._family_center_chores_payload()["ok"])
        with server._FAMILY_CENTER_CHORES_FETCH_LOCK:
            self.assertIn("already in progress",server._family_center_chores_payload()["error"])


@unittest.skipUnless(os.environ.get("SMART_THERMOSTAT_CHORES_UI_TEST_CHILD") == "1",
                     "Qt checks run in their own application process")
class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_board_renders_four_states_and_dynamic_columns(self):
        board=ChoresBoard(lambda:None)
        board.resize(800,480); board.show()
        try:
            payload=copy.deepcopy(PAYLOAD); payload["configured"]=True
            board.apply(payload); self.app.processEvents()
            self.assertEqual(board.columns.count(),2)
            texts=[x.text() for x in board.findChildren(QLabel)]
            for expected in ("7:00 AM","4:00 PM","Anytime","Al","Beta","Done","N/A","No chores today","N/A awaiting approval"):
                self.assertIn(expected,texts)
            self.assertTrue(any("Overdue from" in x for x in texts))
            widgets=[board.columns.itemAt(i).widget() for i in range(2)]
            board.apply(copy.deepcopy(payload)); self.app.processEvents()
            self.assertEqual(widgets,[board.columns.itemAt(i).widget() for i in range(2)])
            board.failed("Network down")
            self.assertIn("Offline", board.message.text())
            board.apply(payload)
            self.assertEqual(board.message.text(),"")
            payload["kids"] += [{"id":i,"display_name":f"Kid {i}","assignments":[]} for i in (3,4)]
            board.apply(payload); self.app.processEvents()
            self.assertEqual(board.columns.count(),4)
            self.assertGreater(board.scroll.horizontalScrollBar().maximum(),0)
            self.assertEqual([k[0][1] for k in group_assignments(payload["kids"][0]["assignments"])],["7:00 AM","4:00 PM","Anytime"])
        finally:
            board.close();board.deleteLater()
            QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_real_launcher_polling_lock_camera_and_close(self):
        with ExitStack() as stack:
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state","poll_visible_page_now",
                         "refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async"):
                stack.enter_context(patch.object(main.MainWindow,name,lambda *a,**k:None))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            stack.enter_context(patch.object(CameraController,"tick",lambda *a:None))
            stack.enter_context(patch.object(CameraScreen,"poll",lambda *a:None))
            stack.enter_context(patch.object(apps_ui.AppsController,"submit",lambda *a,**k:False))
            w=main.MainWindow()
            try:
                for timer in w.findChildren(QTimer):timer.stop()
                w.resize(800,480);w.show();self.app.processEvents()
                w.set_page("Apps")
                c=w.apps_controller
                self.assertEqual(set(c.page.tiles),{"drawPad","storage","games","chores"})
                self.assertLessEqual(c.page.minimumSizeHint().width(),800)
                fake=Mock();fake.get.return_value={"locks":{"chores":True}}
                fake.family_center_chores.return_value={**PAYLOAD,"configured":True}
                c.api=fake
                def immediate(name,work,done,failed=None):
                    if name=="poll":return False
                    done(work());return True
                with patch.object(c,"submit",side_effect=immediate):
                    c.open_app("chores")
                    self.assertEqual(c.mode,"")
                    fake.family_center_chores.assert_not_called()
                    fake.get.return_value={"locks":{"chores":False}}
                    c.open_app("chores");self.app.processEvents()
                    self.assertEqual(c.mode,"chores")
                    self.assertTrue(c.surface.isVisible())
                    self.assertEqual(c.chores_board.columns.count(),2)
                    fake.family_center_chores.assert_called_once()
                    c.tick();fake.family_center_chores.assert_called_once()
                    c._chores_next_poll=0
                    with patch.object(w,"camera_trigger_active",return_value=True):
                        c.reconcile();c.refresh_chores()
                        self.assertFalse(c.surface.isVisible())
                        fake.family_center_chores.assert_called_once()
                    c.reconcile();c.refresh_chores()
                    self.assertTrue(c.surface.isVisible())
                    self.assertEqual(fake.family_center_chores.call_count,2)
                    # A new API lock takes effect even while the board is open.
                    fake.family_center_chores.return_value={"ok":False,"locked":True}
                    c._chores_next_poll=0;c.refresh_chores()
                    self.assertEqual(c.mode,"")
                    fake.family_center_chores.return_value={**PAYLOAD,"configured":True}
                    c.open_app("chores");self.app.processEvents()
                    button=next(b for b in c.surface.findChildren(QPushButton) if b.accessibleName()=="Close Chores")
                    top=button.mapTo(c.surface,button.rect().topLeft())
                    self.assertLess(top.y(),70)
                    self.assertGreater(top.x(),c.surface.width()-120)
                    QTest.mouseClick(button,Qt.LeftButton)
                    self.assertEqual(c.mode,"")
                    self.assertIsNone(c.chores_board)
                    before=fake.family_center_chores.call_count
                    c.tick();self.assertEqual(fake.family_center_chores.call_count,before)
            finally:
                self.app.removeEventFilter(w);w.close();w.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete);self.app.processEvents()


class IsolatedUiTests(unittest.TestCase):
    def test_native_qt_checks(self):
        # Keep the QScroller gesture and MainWindow event-filter lifecycle out
        # of the other native UI suites' shared QApplication.
        env = dict(os.environ, SMART_THERMOSTAT_CHORES_UI_TEST_CHILD="1")
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "UiTests"],
                                cwd=ROOT, env=env, capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
