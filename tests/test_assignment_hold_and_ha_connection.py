"""Verify two-second assignment gestures and credential-preserving connection saves."""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
import server
import main
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QSignalSpy, QTest
from PyQt5.QtWidgets import QApplication, QDialog


class AssignmentHoldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.state = main.AppState(Mock())
        self.state.config = {}
        self.state.thermostat = server._merge_thermostat_state({})
        self.widgets = []

    def show(self, widget, width=300, height=500):
        self.widgets.append(widget)
        widget.resize(width, height)
        widget.show()
        self.app.processEvents()
        return widget

    def tearDown(self):
        for w in reversed(self.widgets):
            w.close()
            w.deleteLater()
        self.app.processEvents()

    def test_two_seconds_live_before_release_and_no_duplicate_click(self):
        room = self.show(main.RoomControlCard({"haEntityId": "switch.sample"}))
        blind = self.show(main.BlindCard({"haEntityId": "cover.sample"}))
        light = self.show(main.LightCard({"haEntityId": "switch.sample", "brightnessSupported": False}))
        label = self.show(main.HoldLabel("Outside"), 250, 80)
        primary = self.show(main.HoldRoundButton("Speaker"), 250, 80)
        widgets = [(room, room.held, QPoint(20, 20)), (blind, blind.assignRequested, QPoint(20, 20)),
                   (light, light.held, QPoint(12, 12)), (label, label.held, QPoint(20, 20)),
                   (primary, primary.held, QPoint(20, 20))]
        spies = [QSignalSpy(signal) for _, signal, _ in widgets]
        for w, _, pos in widgets:
            timer = getattr(w, "_timer", None) or w._hold_timer
            self.assertEqual(timer.interval(), 2000)
            QTest.mouseClick(w, Qt.LeftButton, pos=pos)
        self.assertEqual([len(spy) for spy in spies], [0]*5)
        for w, _, pos in widgets:
            QTest.mousePress(w, Qt.LeftButton, pos=pos)
        QTest.qWait(1750)
        self.assertEqual([len(spy) for spy in spies], [0]*5)
        QTest.qWait(400)
        self.assertEqual([len(spy) for spy in spies], [1]*5)
        for w, _, pos in widgets:
            QTest.mouseRelease(w, Qt.LeftButton, pos=pos)
        self.assertEqual([len(spy) for spy in spies], [1]*5)

    def test_unassigned_operational_taps_do_not_open_pickers(self):
        for page, invoke in (
            (main.RoomScreen(self.state), lambda p: p.toggle_control({})),
            (main.LightsScreen(self.state), lambda p: p.toggle_light({})),
            (main.BlindsScreen(self.state), lambda p: p.blind_action({}, "open")),
        ):
            self.widgets.append(page)
            spy = QSignalSpy(page.requestAssign)
            invoke(page)
            self.assertEqual(len(spy), 0)

    def test_thermostat_and_audio_timer_contract(self):
        thermostat = self.show(main.ThermostatScreen(self.state), 1280, 800)
        thermostat.fx_timer.stop()
        self.assertEqual(thermostat.door_card._timer.interval(), 2000)
        self.assertEqual(thermostat.alarm_card._timer.interval(), 2000)
        self.assertEqual(thermostat.outdoor._hold_timer.interval(), 2000)
        # Alarm keeps its existing PIN verification and release guard.
        self.assertTrue(thermostat.alarm_card.hold_on_release)
        audio = self.show(main.AudioScreen(self.state), 1280, 800)
        audio.volume_lock_timer.stop()
        audio.apply_audio_control_state()
        self.assertEqual(audio.room_title._hold_timer.interval(), 2000)
        for card in audio.eq_cards.values():
            self.assertEqual(card._timer.interval(), 2000)
        for button in audio.switch_buttons.values():
            self.assertEqual(button._hold_timer.interval(), 2000)
        self.assertEqual(audio._audio_reassign_hold_ms("bass"), 2000)

    def test_weather_picker_uses_search_and_preserves_cancelled_config(self):
        page = self.show(main.ThermostatScreen(self.state), 1280, 800)
        page.fx_timer.stop()
        self.state.config = {"integrations":{"homeAssistant":{"weatherEntity":{"entityId":"weather.old"}}},"custom":{"keep":True}}
        before = copy.deepcopy(self.state.config)
        observed = []
        def load(_name, domains, success, failure):
            self.assertEqual(domains, ["sensor", "weather"])
            success([{"entityId":"weather.new","name":"New weather","domain":"weather"}])
        def opened(picker):
            picker.search.setText("new")
            observed.append(picker.list.count())
            return QDialog.Rejected
        with patch.object(main.EntityPickerDialog, "exec_", opened):
            main.open_outdoor_temperature_picker(page, load, Mock(), Mock())
        self.assertEqual(observed, [1])
        self.assertEqual(self.state.config, before)

    def test_person_search_does_not_clear_existing_selection(self):
        people = [{"entityId":"person.one","name":"One"},{"entityId":"person.two","name":"Two"}]
        with patch.object(main.PeopleSelectionDialog, "load_people", lambda *_: None):
            dialog = self.show(main.PeopleSelectionDialog(self.state, people))
            dialog.search.setText("two")
            self.assertEqual(set(dialog.buttons), {"person.two"})
            self.assertEqual(dialog.selected_ids(), {"person.one", "person.two"})


class ConnectionPersistenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        patcher = patch.multiple(server, PANEL_CONFIG_FILE=path/"panel.json", PANEL_CONFIG_BACKUP_FILE=path/"backup.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        thermostat = patch.object(server, "_read_thermostat_record", return_value={"thermostat": {}})
        thermostat.start()
        self.addCleanup(thermostat.stop)
        server._write_panel_config_record({"security":{"settingsCode":"1234"}, "integrations":{"homeAssistant":{"url":"http://old", "token":"old-test-token","weatherEntity":{"entityId":"weather.test"}}},"custom":{"keep":True}})

    def current(self):
        return server._read_panel_config_record()["config"]

    def test_connection_test_only_success_and_failure_never_write(self):
        before = copy.deepcopy(self.current())
        with patch.object(server, "_ha_json_request", return_value={"message":"API running."}):
            result = server._ha_connection_settings_save({"url":"http://new", "token":"new-test-token","testOnly":True})
            self.assertTrue(result["ok"])
        self.assertEqual(self.current(), before)
        with patch.object(server, "_ha_json_request", side_effect=RuntimeError("offline")):
            with self.assertRaises(RuntimeError):
                server._ha_connection_settings_save({"url":"http://new","token":"new-test-token"})
        self.assertEqual(self.current(), before)

    def test_connection_save_changes_only_existing_credential_keys(self):
        expected = copy.deepcopy(self.current())
        expected["integrations"]["homeAssistant"].update(url="http://new",token="new-test-token")
        with patch.object(server, "_ha_json_request", return_value={"message":"API running."}):
            result = server._ha_connection_settings_save({"url":"http://new","token":"new-test-token"})
        self.assertEqual(self.current(), expected)
        self.assertNotIn("new-test-token", str(result))
        self.assertTrue(result["connection"]["tokenConfigured"])


if __name__ == "__main__":
    unittest.main()
