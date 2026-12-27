"""Tests for feature migration compatibility, persisted settings and lockout safety."""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
import main
import server
import device_lockout as dl
from PyQt5.QtWidgets import QApplication

ALEXA = {"entityId": "switch.office_alexa", "name": "Office Alexa", "serialNumber": "legacy-serial"}
LIGHT = {"entityId": "light.office", "name": "Office Light", "lockedState": "off"}
BOOL = {"entityId": "input_boolean.test", "name": "Test", "lockedState": "on"}
SWITCH = {"entityId": "switch.test", "name": "Test Switch", "lockedState": "off"}


class ConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        self.patcher = patch.multiple(server, PANEL_CONFIG_FILE=path/"panel.json", PANEL_CONFIG_BACKUP_FILE=path/"backup.json")
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.th = patch.object(server, "_read_thermostat_record", return_value={"thermostat": {}})
        self.th.start()
        self.addCleanup(self.th.stop)
        server._write_panel_config_record({
            "integrations": {"homeAssistant": {
                "url": "http://test", "token": "test", dl.ALEXA_KEY: [ALEXA],
                "alexaLockoutSchemaVersion": 2,
                "deviceInternetSwitchEntitiesV1": [{"entityId": "switch.old"}],
                "weatherEntity": {"entityId": "weather.test"},
            }},
            "audio": {"volumeLock": {"active": True, "autoEnabled": True, "maxVolume": 40, "future": "keep"}},
            "security": {"settingsCode": "1234"}, "custom": {"keep": True}
        })

    def current(self):
        return server._read_panel_config_record()["config"]

    def test_legacy_alexa_default_and_generic_persistence(self):
        before = copy.deepcopy(self.current())
        existing = dl.records(before["integrations"]["homeAssistant"])
        self.assertEqual(existing[0]["lockedState"], "off")
        self.assertTrue(existing[0]["alexa"])
        server._save_panel_feature_config({"deviceLockout": existing + [LIGHT, SWITCH, BOOL]})
        now = self.current()
        ha = now["integrations"]["homeAssistant"]
        self.assertEqual(ha[dl.ALEXA_KEY][0]["serialNumber"], "legacy-serial")
        self.assertEqual({x["entityId"]:x["lockedState"] for x in ha[dl.DEVICE_KEY]},
                         {"light.office":"off", "switch.test":"off", "input_boolean.test":"on"})
        self.assertEqual(ha["deviceInternetSwitchEntitiesV1"], before["integrations"]["homeAssistant"]["deviceInternetSwitchEntitiesV1"])
        self.assertEqual(ha["weatherEntity"], before["integrations"]["homeAssistant"]["weatherEntity"])
        self.assertEqual(now["security"], before["security"])
        self.assertEqual(now["custom"], before["custom"])
        # A stale unrelated full config must not remove saved rules.
        server._write_panel_config_record(before)
        self.assertEqual(len(dl.records(self.current()["integrations"]["homeAssistant"])), 4)

    def test_empty_selection_is_persistent_and_invalid_domains_rejected(self):
        before = copy.deepcopy(self.current())
        with self.assertRaises(ValueError):
            server._save_panel_feature_config({"deviceLockout": [{"entityId":"climate.office","lockedState":"off"}]})
        self.assertEqual(self.current(), before)
        server._save_panel_feature_config({"deviceLockout": []})
        self.assertEqual(dl.records(self.current()["integrations"]["homeAssistant"]), [])
        server._write_panel_config_record(before)
        self.assertEqual(dl.records(self.current()["integrations"]["homeAssistant"]), [])

    def test_volume_feature_disable_keeps_limits_and_survives_stale_save(self):
        before = copy.deepcopy(self.current())
        server._save_panel_feature_config({"audio": {"volumeLockFeatureEnabled": False}})
        after = self.current()
        self.assertEqual(after["audio"]["volumeLock"], before["audio"]["volumeLock"])
        self.assertFalse(main.audio_volume_lock_config(after)["active"])
        self.assertFalse(main.audio_volume_lock_config(after)["autoEnabled"])
        self.assertTrue(main.volume_lock_edit_settings(after)["autoEnabled"])
        server._write_panel_config_record(before)
        self.assertFalse(self.current()["audio"]["volumeLockFeatureEnabled"])
        server._save_panel_feature_config({"audio":{"volumeLockFeatureEnabled":True}})
        self.assertTrue(main.audio_volume_lock_config(self.current())["active"])
        self.assertEqual(self.current()["audio"]["volumeLock"]["maxVolume"],40)

    def test_backend_correction_only_for_selected_mismatches(self):
        server._save_panel_feature_config({"deviceLockout":[LIGHT, BOOL]})
        with patch.object(server, "_fetch_ha_entity_state", return_value={"state":"on"}) as get, \
             patch.object(server, "_call_room_control_service", return_value={"state":"off"}) as call:
            server._device_lockout_action({"entityId":"light.office","action":"off"})
            call.assert_called_once_with("http://test","test","light.office","off")
            call.reset_mock()
            get.return_value = {"state":"off"}
            server._device_lockout_action({"entityId":"light.office","action":"off"})
            call.assert_not_called()
            get.return_value = {"state":"unavailable"}
            server._device_lockout_action({"entityId":"light.office","action":"off"})
            call.assert_not_called()
            with self.assertRaises(ValueError):
                server._device_lockout_action({"entityId":"light.other","action":"off"})
            with self.assertRaises(ValueError):
                server._device_lockout_action({"entityId":"light.office","action":"on"})

    def test_hvac_owner_not_touched_in_either_direction(self):
        server._save_panel_feature_config({"deviceLockout":[BOOL, SWITCH]})
        with patch.object(server, "_external_air_entity_for_kind", side_effect=lambda t, k: {"entityId":"input_boolean.test"} if k=="heat" else {"entityId":"switch.test"} if k=="cool" else None), \
             patch.object(server, "_fetch_ha_entity_state") as read, patch.object(server,"_call_room_control_service") as call:
            for eid, action in (("input_boolean.test","on"),("switch.test","off")):
                self.assertTrue(server._device_lockout_action({"entityId":eid,"action":action})["blockedByThermostat"])
            read.assert_not_called()
            call.assert_not_called()


class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_picker_search_and_each_state_persists(self):
        state = main.AppState(Mock())
        with patch.object(main.DeviceLockoutSelectionDialog,"load_entities",lambda *_:None):
            dialog = main.DeviceLockoutSelectionDialog(state, dl.records({dl.ALEXA_KEY:[ALEXA]}))
            try:
                dialog._handle_loaded({"entities":[ALEXA,LIGHT,BOOL,SWITCH,{"entityId":"sensor.temp","name":"Sensor"}]})
                self.assertNotIn("sensor.temp",dialog.buttons)
                dialog.search.setText("Office Light")
                dialog.buttons["light.office"].click()
                dialog.state_buttons[("light.office","on")].click()
                dialog.search.setText("input_boolean")
                dialog.buttons["input_boolean.test"].click()
                dialog.state_buttons[("input_boolean.test","off")].click()
                dialog.search.clear()
                self.assertEqual({x["entityId"]:x["lockedState"] for x in dialog.selected_entities},
                                 {"switch.office_alexa":"off","light.office":"on","input_boolean.test":"off"})
                dialog._handle_loaded({"entities":[LIGHT, BOOL]})
                self.assertEqual(len(dialog.selected_entities),3)
            finally:
                dialog.close()
                dialog.deleteLater()
                self.app.processEvents()

    def test_disabled_volume_lock_button_hidden_and_no_enforcement(self):
        state = main.AppState(Mock())
        state.config = {"audio":{"volumeLockFeatureEnabled":False,"volumeLock":{"active":True,"autoEnabled":True}}}
        state.thermostat = server._merge_thermostat_state({})
        audio=main.AudioScreen(state)
        try:
            audio.volume_lock_timer.stop()
            audio.update_volume_lock_button()
            self.assertTrue(audio.volume_lock_button.isHidden())
            with patch.object(audio,"refresh_volume_lock_shared") as refresh, patch.object(audio,"run_async") as run:
                audio.volume_lock_tick()
                audio.toggle_volume_lock()
                refresh.assert_not_called()
                run.assert_not_called()
            self.assertTrue(state.config["audio"]["volumeLock"]["active"])
            state.config["audio"]["volumeLockFeatureEnabled"]=True
            audio.update_volume_lock_button()
            self.assertFalse(audio.volume_lock_button.isHidden())
        finally:
            audio.close()
            audio.deleteLater()
            self.app.processEvents()

    def test_correct_every_pass_and_release_ordinary_devices_on_unlock(self):
        class Harness:
            selected_device_lockout_entities=main.MainWindow.selected_device_lockout_entities
            apply_alexa_lockout_state=main.MainWindow.apply_alexa_lockout_state
            _start_device_lockout_pass=main.MainWindow._start_device_lockout_pass
            check_device_lockout=main.MainWindow.check_device_lockout
            def run_async(self,name,worker,done,failed):
                done(worker())
        owner=Harness()
        owner.s=main.AppState(Mock())
        owner.s.config={"integrations":{"homeAssistant":{dl.ALEXA_KEY:[ALEXA],dl.DEVICE_KEY:[LIGHT,BOOL,SWITCH]}}}
        owner.navigation_locked=True
        states={"switch.office_alexa":"on","light.office":"on","input_boolean.test":"off","switch.test":"unavailable"}
        actions=[]
        def post(path,payload,**kwargs):
            eid=payload["entityId"]
            if path.endswith("/state"):
                return {"entity":{"state":states[eid]}}
            actions.append((eid,payload["action"]))
            states[eid]=payload["action"]
            return {"control":{"state":states[eid]}}
        owner.s.api.post.side_effect=post
        owner.apply_alexa_lockout_state(True)
        self.assertCountEqual(actions,[("switch.office_alexa","off"),("light.office","off"),("input_boolean.test","on")])
        actions.clear()
        owner.check_device_lockout()
        self.assertFalse(actions)
        states["light.office"]="on"
        owner.check_device_lockout()
        self.assertEqual(actions,[("light.office","off")])
        actions.clear()
        owner.navigation_locked=False
        owner.apply_alexa_lockout_state(False)
        self.assertEqual(actions,[("switch.office_alexa","on")])
        states["light.office"]="on"
        actions.clear()
        owner.check_device_lockout()
        self.assertFalse(actions)

    def test_timer_interval_is_thirty_seconds(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state","poll_visible_page_now",
                         "refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async"):
                stack.enter_context(patch.object(main.MainWindow,name,lambda *a,**k:None))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            w=main.MainWindow()
            try:
                self.assertEqual(w.device_lockout_timer.interval(),30000)
                self.assertFalse(hasattr(w,"device_internet_button"))
            finally:
                from PyQt5.QtCore import QTimer
                for timer in w.findChildren(QTimer):
                    timer.stop()
                w.close()
                w.deleteLater()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
