"""Exercise House over loopback with in-memory thermostat storage."""
import copy
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import server

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
try:
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtTest import QTest
    import main
except ImportError:
    QApplication = None


class HouseTests(unittest.TestCase):
    def setUp(self):
        self.state = server._merge_thermostat_state(dict(name="Bedroom", mode="cool",
            currentTemp=70, targetTemp=74, lastComfortTarget=74))
        self.schedule_sync = server._schedule_armed_thermostat_sync
        self.sync = Mock()
        self.outputs = Mock()
        mocks = patch.multiple(server,
            _read_thermostat_record=lambda: {"thermostat": copy.deepcopy(self.state)},
            _write_thermostat_record=self.write,
            _schedule_thermostat_outputs_apply=self.outputs,
            _schedule_armed_thermostat_sync=self.sync,
            _screen_lock_status_payload=lambda: {"locked": False},
            _thermal_protection_status=lambda: {"active": False},
            _apply_comfort_auto_switch_logic=lambda t, **k: t,
            _clear_auto_away_pending=lambda *a, **k: None)
        mocks.start()
        self.addCleanup(mocks.stop)

    def write(self, state, **kwargs):
        self.state = server._merge_thermostat_state(state)
        return {"thermostat": copy.deepcopy(self.state)}

    def test_guardrails(self):
        command = dict(id=server._HOUSE_ID, action="target", value=72)
        for override in (dict(id="stale"), dict(action="config"), dict(value=190)):
            with self.assertRaises(ValueError):
                server._house_panel({**command, **override})
        with patch.object(server, "_screen_lock_status_payload", return_value={"locked": True}):
            self.assertTrue(server._house_panel(command)["locked"])
        with patch.object(server, "_thermal_protection_status", return_value={"active": True}):
            self.assertTrue(server._house_panel(command)["locked"])
        self.outputs.assert_not_called()
        self.assertEqual(self.state["targetTemp"], 74)

    @unittest.skipUnless(QApplication, "Needs PyQt5")
    def test_remote_touch_and_readback(self):
        self.app = QApplication.instance() or QApplication([])
        self.state["kidMode"] = True
        http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.SmartThermostatHandler)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        peer = dict(host="127.0.0.1", port=http.server_port, id=server._HOUSE_ID, name="Bedroom")
        local = main.AppState(Mock())
        local.api.get.return_value = {"peers": [peer]}
        local.thermostat = {"targetTemp": 66}
        page = main.HouseScreen(local)
        self.addCleanup(page.close)
        page.resize(1280, 698)
        page.show()

        def wait():
            for _ in range(100):
                QTest.qWait(15)
                if not page.busy and not page.tile_active:
                    break
            self.assertFalse(page.busy)

        wait()
        tile = page.rows.itemAt(0).widget()
        self.assertEqual(tile.readings, (70, 74))
        with patch.object(main, "house_request") as fetch:
            page.refresh()
            wait()
            fetch.assert_not_called()
        tile.click()
        wait()
        self.assertEqual(page.dial.target, 74)
        self.assertTrue(page.dial.isVisible())
        self.assertEqual(page.idle.interval(), 30000)
        for _ in range(3):
            page.minus.click()
        wait()
        self.assertEqual(self.state["targetTemp"], 71)
        self.assertEqual(page.dial.target, 71)
        page.rail.buttons["heat"].click()
        wait()
        self.assertEqual(self.state["mode"], "heat")
        page.fans["on"].click()
        wait()
        self.assertEqual(self.state["fan"], "on")
        self.assertTrue(self.state["kidMode"])
        self.assertEqual(local.thermostat, {"targetTemp": 66})
        self.outputs.assert_called()
        self.sync.assert_not_called()
        page.show_list()
        wait()
        self.assertEqual(tile.readings[1], 71)
        expired = Mock()
        page.home.connect(expired)
        page.idle.start(20)
        QTest.qWait(60)
        expired.assert_called_once()

    @unittest.skipUnless(QApplication, "Needs PyQt5")
    def test_navigation_timeout_and_lock(self):
        from contextlib import ExitStack
        self.app = QApplication.instance() or QApplication([])
        with ExitStack() as stack:
            for name in ("boot", "report_screen_lock_state", "apply_alexa_lockout_state",
                         "poll_visible_page_now", "refresh_alarm_state", "update_sync_button_state",
                         "_ui_stall_watchdog", "run_async"):
                stack.enter_context(patch.object(main.MainWindow, name, lambda *a, **k: None))
            stack.enter_context(patch.object(main.MainWindow, "read_screen_brightness_percent", return_value=100))
            stack.enter_context(patch.object(main.Page, "run_async", lambda *a, **k: None))
            window = main.MainWindow()
            try:
                window.resize(1280, 800)
                window.show()
                self.app.processEvents()
                house = window.pages["House"]
                button = window.header.nav.buttons["House"]
                self.assertTrue(button.isHidden())
                window.house_scan_result({"peers": []})
                self.assertTrue(button.isHidden())
                peers = [dict(name="Bedroom Nest", host="192.168.1.116")]
                window.house_scan_result({"peers": peers})
                self.app.processEvents()
                self.assertTrue(button.isVisible())
                window.house_scan_result({"peers": []})
                self.assertTrue(button.isVisible())
                window.house_scan_result({"peers": []})
                self.assertTrue(button.isHidden())
                self.assertTrue(window.header.nav.buttons["Room"].isVisible())
                window.house_scan_result({"peers": peers})
                self.app.processEvents()
                QTest.mouseClick(button, main.Qt.LeftButton)
                self.app.processEvents()
                self.assertTrue(house.isVisible())
                self.assertTrue(house.idle.isActive())
                self.assertEqual(window.width(), 1280)
                house.idle.start(100)
                QTest.qWait(65)
                QTest.mouseClick(house.summary, main.Qt.LeftButton)
                QTest.qWait(55)
                self.assertEqual(window.current_name, "House")
                QTest.qWait(80)
                self.assertEqual(window.current_name, "Thermostat")
                self.assertFalse(house.poll_timer.isActive())
                # Discovery still records peers in Kid Mode but can never
                # resurrect the House tab or let an indirect navigation open it.
                window.house_scan_result({"peers": peers})
                window.set_page("House")
                self.assertEqual(window.current_name, "House")
                window.s.thermostat["kidMode"] = True
                window.refresh_house_visibility()
                self.assertEqual(window.current_name, "Thermostat")
                self.assertTrue(button.isHidden())
                window.house_scan_result({"peers": peers})
                window.set_page("House", force=True)
                self.assertEqual(window.current_name, "Thermostat")
                self.assertTrue(button.isHidden())
                window.s.thermostat["kidMode"] = False
                window.refresh_house_visibility()
                self.assertFalse(button.isHidden())
                window.set_navigation_locked(True)
                self.assertFalse(button.isEnabled())
            finally:
                window.close()
                window.deleteLater()
                self.app.processEvents()

    @unittest.skipUnless(QApplication, "Needs PyQt5")
    def test_tile_fetch_only_while_list_open(self):
        self.app = QApplication.instance() or QApplication([])
        page = main.HouseScreen(main.AppState(Mock()))
        self.addCleanup(page.close)
        peers = [dict(host=f"192.168.1.{i}", port=8080, id=str(i), name="Room") for i in range(1, 5)]
        jobs = []
        page.run_async = lambda *args: jobs.append(args)
        page.populate(peers)
        self.assertFalse(jobs)
        page.show()
        self.app.processEvents()
        jobs.pop()[2]({"peers": peers})
        self.assertEqual(len(jobs), 2)
        jobs.pop(0)[3]("timeout")
        self.assertEqual(page.rows.itemAt(0).widget().readings, (None, None))
        self.assertEqual(len(jobs), 2)
        page.hide()
        for job in list(jobs):
            job[2]({"state": {"currentTemp": 69, "targetTemp": 73}})
        self.assertEqual(len(jobs), 2)
        self.assertEqual(page.tile_active, 0)
        self.assertIsNone(page.rows.itemAt(1).widget().readings)
        self.assertFalse(page.tile_queue)

    def test_kid_mode_does_not_override_separate_locks_or_send_sync(self):
        self.state["kidMode"] = True
        for secure, label in ((True, "Security Lock active"), (False, "Guest Lock active")):
            with patch.object(server, "_screen_lock_status_payload",
                              return_value={"locked": True, "securityLocked": secure}):
                result = server._house_panel(dict(id=server._HOUSE_ID, action="target", value=70))
                self.assertEqual(result["locked"], label)
        self.outputs.assert_not_called()
        with patch.object(server, "_sync_status_payload", return_value={"active": True}):
            result = self.schedule_sync({"targetTemp": 72})
            self.assertFalse(result["queued"])
            self.assertEqual(result["reason"], "kid-mode")
        result = server._call_ha_sync_thermostat_services("", "", ["climate.office"], mode="cool")
        self.assertEqual(result["count"], 0)
        self.assertIn("Kid Mode", result["error"])

    @unittest.skipUnless(QApplication, "Needs PyQt5")
    def test_kid_source_house_is_read_only(self):
        self.app = QApplication.instance() or QApplication([])
        local = main.AppState(Mock())
        local.thermostat = {"kidMode": True}
        page = main.HouseScreen(local)
        self.addCleanup(page.close)
        jobs = []
        page.run_async = lambda *args: jobs.append(args)
        page.show()
        self.app.processEvents()
        jobs.clear()
        page.select(dict(id="remote", name="Office", host="192.168.1.101", port=8080))
        jobs.pop()[2](server._house_panel({"id": server._HOUSE_ID}))
        self.assertFalse(page.rail.isEnabled())
        self.assertFalse(page.plus.isEnabled())
        self.assertFalse(page.fans["on"].isEnabled())
        for action, value in (("target", 72), ("fan", "on"), ("mode", "heat"), ("preset", "away")):
            page.send(action, value)
        self.assertEqual(jobs, [])
