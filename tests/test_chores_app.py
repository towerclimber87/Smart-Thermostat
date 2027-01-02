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
from PyQt5.QtWidgets import QApplication,QLabel,QPushButton,QFrame,QDialog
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


class ChoreDecisionBackendTests(unittest.TestCase):
    def setUp(self):
        stack=ExitStack(); self.addCleanup(stack.close)
        self.cfg=stack.enter_context(patch.object(server,"_family_center_config",return_value=dict(CFG)))
        self.lock=stack.enter_context(patch.object(server,"_draw_locks",return_value={"chores":False}))
        self.screen=stack.enter_context(patch.object(server,"_screen_lock_status_payload",return_value={"locked":False}))
        self.thermal=stack.enter_context(patch.object(server,"_thermal_protection_status",return_value={"active":False}))
        self.pin=stack.enter_context(patch.object(server,"_verify_settings_pin",return_value={"valid":True}))
        self.http_implementation=server._family_center_http_json
        self.fetch=stack.enter_context(patch.object(server,"_family_center_http_json"))
        self.body={"kid_id":1,"assignment_id":3,"scheduled_date":"2026-12-31",
                   "pending_kind":"skip","decision":"approve","code":"1234"}
        self.board=copy.deepcopy(PAYLOAD)
        self.state={"ok":True,"generated_at":"2026-12-31T16:05:00-06:00","kids":[
            {"id":1,"pending_chore_approvals":[
                {"id":45,"kid_id":1,"assignment_id":3,"scheduled_date":"2026-12-31","request_kind":"skip"}
            ]}
        ]}
        self.response={"ok":True,"request_id":45,"kid_id":1,"assignment_id":3,
                       "decision":"approve","request_kind":"skip"}

    def action(self, **changes):
        self.fetch.reset_mock()
        self.fetch.side_effect=[self.board,self.state,self.response]
        local=handler(client="127.0.0.1",payload={**self.body,**changes})
        server._draw_post(local,"/api/apps/chores/decision")
        return json.loads(local.wfile.getvalue())

    def test_approve_skip_done_and_send_back_use_existing_kids_api(self):
        for kind,decision,expected in (("skip","approve","waived"),("done","approve","completed"),
                                       ("done","reject","pending"),("skip","reject","pending")):
            with self.subTest(kind=kind,decision=decision):
                self.board["kids"][0]["assignments"][2]["pending_kind"]=kind
                self.state["kids"][0]["pending_chore_approvals"][0]["request_kind"]=kind
                self.response.update(decision=decision,request_kind=kind)
                reply=self.action(pending_kind=kind,decision=decision)
                self.assertEqual(reply,{"ok":True,"assignment_id":3,"kid_id":1,"state":expected})
                self.assertEqual(self.fetch.call_count,3)
                self.fetch.assert_called_with(CFG["url"],CFG["apiKey"],"/api/v1/home-assistant/chores/45",
                                              payload={"decision":decision})

    def test_local_only_pin_lock_thermal_and_input_guards(self):
        remote=handler(payload=self.body)
        server._draw_post(remote,"/api/apps/chores/decision")
        remote.send_response.assert_called_once_with(403)
        self.fetch.assert_not_called()
        self.pin.return_value={"valid":False}
        self.assertIn("Incorrect Settings PIN",self.action()["error"])
        self.fetch.assert_not_called()
        self.pin.return_value={"valid":True}
        for mock,value in ((self.lock,{"chores":True}),(self.screen,{"locked":True}),
                           (self.thermal,{"active":True})):
            previous=mock.return_value
            mock.return_value=value
            self.assertTrue(self.action()["locked"])
            self.fetch.assert_not_called()
            mock.return_value=previous
        self.assertFalse(self.action(assignment_id=True)["ok"])
        self.fetch.assert_not_called()
        self.assertFalse(self.action(decision="done")["ok"])
        self.fetch.assert_not_called()
        self.pin.side_effect=[{"valid":True},{"valid":False}]
        self.assertIn("PIN changed",self.action()["error"])
        self.assertEqual(self.fetch.call_count,2)

    def test_stale_missing_delegated_and_other_child_never_post(self):
        self.board["enabled"]=False
        self.assertFalse(self.action()["ok"])
        self.assertEqual(self.fetch.call_count,1)
        self.board["enabled"]=True
        self.board["date"]="2027-01-02"
        self.assertFalse(self.action()["ok"])
        self.assertEqual(self.fetch.call_count,1)
        self.board["date"]="2026-12-31"
        item=self.board["kids"][0]["assignments"][2]
        item["state"]="completed"
        self.assertFalse(self.action()["ok"])
        self.assertEqual(self.fetch.call_count,1)
        item["state"]="awaiting_approval"
        pending=self.state["kids"][0]["pending_chore_approvals"][0]
        pending["kid_id"]=2
        self.assertFalse(self.action()["ok"])
        self.assertEqual(self.fetch.call_count,2)
        pending["kid_id"]=1
        self.state["kids"][0]["pending_chore_approvals"]=[]
        self.assertIn("delegated",self.action()["error"])
        self.assertEqual(self.fetch.call_count,2)

    def test_http_write_transport_uses_bearer_and_json(self):
        # Exercise the actual transport separately from the decision fixtures.
        # setUp's mock replaces the module symbol; restore the implementation
        # for this test via the original recorded by patch.object.
        with patch.object(server,"_family_center_http_json",self.http_implementation):
            response=Mock(); response.__enter__=Mock(return_value=response); response.__exit__=Mock(return_value=False)
            response.read.return_value=b'{"ok":true}'
            with patch.object(server.request,"urlopen",return_value=response) as open_url:
                self.assertTrue(server._family_center_http_json(CFG["url"],CFG["apiKey"],
                    "/api/v1/home-assistant/chores/45",payload={"decision":"approve"})["ok"])
                req=open_url.call_args.args[0]
                self.assertEqual(req.get_method(),"POST")
                self.assertEqual(req.get_header("Authorization"),"Bearer "+CFG["apiKey"])
                self.assertEqual(req.get_header("Content-type"),"application/json")
                self.assertEqual(json.loads(req.data),{"decision":"approve"})
                self.assertEqual(req.full_url,CFG["url"]+"/api/v1/home-assistant/chores/45")

    def test_read_only_key_concurrent_action_and_changed_config(self):
        denied=ValueError("denied")
        denied.__cause__=HTTPError("http://family.test",403,"",{},None)
        self.response=denied
        self.assertIn("Read/Write",self.action()["error"])
        self.assertEqual(self.fetch.call_count,3)
        self.response={"ok":True,"already_handled":True}
        self.assertIn("already handled",self.action()["error"])
        with server._FAMILY_CENTER_CHORE_DECISION_LOCK:
            self.assertIn("already being saved",self.action()["error"])
            self.fetch.assert_not_called()
        self.cfg.side_effect=[CFG,{"url":"http://different.test","apiKey":"fcapi_new"}]
        self.assertIn("configuration changed",self.action()["error"])
        self.assertEqual(self.fetch.call_count,2)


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

    def test_blue_pending_rows_have_inline_buttons_and_keep_height(self):
        calls=[]
        board=ChoresBoard(lambda:None, lambda *args:calls.append(args))
        board.resize(800,480);board.show()
        try:
            payload=copy.deepcopy(PAYLOAD)
            payload["configured"]=True
            items=payload["kids"][0]["assignments"]
            items[1].update(state="awaiting_approval",pending_kind="done",name="Make bed")
            board.apply(payload);self.app.processEvents()
            rows=[r for r in board.findChildren(QFrame,"choreStatus") if r.isVisible()]
            self.assertEqual(len(rows),4)
            self.assertIn("#183c2c",rows[0].styleSheet())
            self.assertIn("#233f68",rows[1].styleSheet())
            self.assertIn("#233f68",rows[2].styleSheet())
            self.assertIn("#303e50",rows[3].styleSheet())
            buttons=[b for b in rows[1].findChildren(QPushButton) if b.isVisible()]
            self.assertEqual([b.accessibleName() for b in buttons],["Confirm Done","Send Back"])
            self.assertEqual([b.accessibleName() for b in rows[2].findChildren(QPushButton)],
                             ["Confirm N/A","Send Back"])
            self.assertLessEqual(rows[1].height(), rows[0].height()+2)
            self.assertLessEqual(rows[2].height(), rows[0].height()+2)
            for b in buttons:
                self.assertTrue(rows[1].rect().contains(b.geometry()))
            QTest.mouseClick(buttons[0],Qt.LeftButton)
            self.assertEqual(calls,[(1,items[1],"approve")])
            QTest.mouseClick(buttons[1],Qt.LeftButton)
            self.assertEqual(calls[-1],(1,items[1],"reject"))
            board.set_action_busy(True)
            self.assertTrue(all(not b.isEnabled() for b in buttons))
            board.set_action_busy(False)
            board.failed("Network down")
            self.assertTrue(all(not b.isEnabled() for b in buttons))
            board.apply(payload)
            self.assertTrue(all(b.isEnabled() for b in buttons))
            board.apply_decision(1,2,"completed")
            self.app.processEvents()
            self.assertFalse(any(b.isVisible() and b.accessibleName()=="Confirm Done"
                                 for b in board.findChildren(QPushButton)))
            rows=[r for r in board.findChildren(QFrame,"choreStatus") if r.isVisible()]
            self.assertEqual(sum("#183c2c" in r.styleSheet() for r in rows),2)
            board.apply_decision(1,3,"pending")
            self.app.processEvents()
            self.assertFalse(any(b.isVisible() and b.accessibleName()=="Confirm N/A"
                                 for b in board.findChildren(QPushButton)))
            self.assertTrue(any("#482a32" in r.styleSheet() for r in board.findChildren(QFrame,"choreStatus") if r.isVisible()))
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
                    # A dismissed PIN prompt must not write; a submitted PIN
                    # invokes the parent API and refreshes the real board.
                    action=next(b for b in c.chores_board.findChildren(QPushButton)
                                if b.accessibleName()=="Confirm N/A")
                    with patch.object(c,"keypad") as keypad:
                        keypad.return_value.exec_.return_value=QDialog.Rejected
                        QTest.mouseClick(action,Qt.LeftButton)
                        fake.family_center_chore_decision.assert_not_called()
                        keypad.return_value.exec_.return_value=QDialog.Accepted
                        keypad.return_value.result_code="1234"
                        updated=copy.deepcopy(PAYLOAD);updated["configured"]=True
                        updated["kids"][0]["assignments"][2].update(state="waived",pending_kind="")
                        fake.family_center_chores.return_value=updated
                        fake.family_center_chore_decision.return_value={"ok":True,"kid_id":1,"assignment_id":3,"state":"waived"}
                        QTest.mouseClick(action,Qt.LeftButton)
                        fake.family_center_chore_decision.assert_called_once_with(
                            {"kid_id":1,"assignment_id":3,"scheduled_date":"2026-12-31",
                             "pending_kind":"skip","decision":"approve","code":"1234"})
                        self.assertFalse(any(b.isVisible() and b.accessibleName()=="Confirm N/A"
                                             for b in c.chores_board.findChildren(QPushButton)))
                    fake.family_center_chores.reset_mock()
                    fake.family_center_chores.return_value={**PAYLOAD,"configured":True}
                    c._chores_next_poll=0;c.refresh_chores()
                    fake.family_center_chores.assert_called_once()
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
