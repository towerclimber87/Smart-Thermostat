"""Hardware-free regression tests for display theme and HA sleep-rule actions."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
import server

try:
    from PyQt5.QtWidgets import QApplication, QCheckBox
    from PyQt5.QtCore import QCoreApplication, QEvent
    import main
except ImportError:
    QApplication = None

RULE = {"entityId": "input_boolean.bedtime", "state": "on", "brightnessPercent": 35}
SLEEP = dict(RULE, sleepScreen=True)

class DisplayConfigTests(unittest.TestCase):
    def test_server_defaults_and_legacy_payload(self):
        current = server._settings_display_current({"display": {"brightnessEntityRules": [RULE]}})
        self.assertEqual(current["theme"], "glassy")
        self.assertFalse(current["brightnessEntityRules"][0]["sleepScreen"])
        updated = server._settings_display_from_payload({"theme": "original", "brightnessEntityRules": [SLEEP]}, current)
        self.assertEqual(updated["theme"], "original")
        self.assertTrue(updated["brightnessEntityRules"][0]["sleepScreen"])
        self.assertEqual(updated["brightnessEntityRules"][0]["brightnessPercent"], 35)
        older_client = server._settings_display_from_payload({"brightnessEntityRules": [RULE]}, updated)
        self.assertEqual(older_client["theme"], "original")
        self.assertTrue(older_client["brightnessEntityRules"][0]["sleepScreen"])
        cleared = server._settings_display_from_payload({"theme": "glassy", "brightnessEntityRules": [dict(SLEEP, sleepScreen=False)]}, older_client)
        self.assertFalse(cleared["brightnessEntityRules"][0]["sleepScreen"])
        self.assertEqual(cleared["theme"], "glassy")
        self.assertEqual(server._settings_display_current({"display": cleared}), cleared)

    def test_native_partial_write_legacy_preserves_new_fields(self):
        older = {"display": {"brightnessEntityRules": [dict(RULE)]}}
        current = {"display": {"theme": "original", "brightnessEntityRules": [dict(SLEEP)]}}
        server._preserve_panel_settings(older, current)
        self.assertEqual(older["display"]["theme"], "original")
        self.assertTrue(older["display"]["brightnessEntityRules"][0]["sleepScreen"])

@unittest.skipIf(QApplication is None, "PyQt5 required")
class NativeDisplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_native_settings_controls_keep_brightness(self):
        state = main.AppState(None)
        state.config = {"display": {"theme": "original", "brightnessEntityRules": [RULE]}}
        state.thermostat = server._merge_thermostat_state({})
        with patch.object(main.SettingsDialog, "load_device_internet_shared_config", lambda *a: None), patch.object(main.SettingsDialog, "run_settings_async", lambda *a, **k: None):
            dialog = main.SettingsDialog(state)
            try:
                self.assertEqual(dialog.screen_theme_combo.currentText(), "Original")
                dialog.screen_theme_combo.setCurrentIndex(dialog.screen_theme_combo.findData("glassy"))
                self.assertEqual(state.config["display"]["theme"], "glassy")
                row = dialog.screen_brightness_rules_layout.itemAt(0).widget()
                checkbox = row.findChild(QCheckBox)
                self.assertFalse(checkbox.isChecked())
                checkbox.click()
                self.assertTrue(state.config["display"]["brightnessEntityRules"][0]["sleepScreen"])
                dialog.adjust_brightness_rule_percent(0, 1)
                self.assertEqual(state.config["display"]["brightnessEntityRules"][0]["brightnessPercent"], 35)
                row = dialog.screen_brightness_rules_layout.itemAt(0).widget()
                row.findChild(QCheckBox).click()
                self.assertFalse(state.config["display"]["brightnessEntityRules"][0]["sleepScreen"])
                self.assertEqual(state.config["display"]["brightnessEntityRules"][0]["brightnessPercent"], 35)
            finally:
                dialog.device_internet_shared_refresh_timer.stop()
                dialog.close()
                dialog.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                self.app.processEvents()

    def make_panel(self, rules):
        def sleep(**kwargs):
            panel._display_sleeping = True
            panel._manual_sleep_touch_only = kwargs.get("touch_only", False)
        panel = SimpleNamespace(
            current_screen_display_settings=lambda: main.screen_display_settings({"display": {"brightnessEntityRules": rules}}),
            _screen_sleep_rule_latches=set(), _screen_brightness_rule_states={},
            _screen_brightness_pct=100, _display_sleeping=False, _manual_sleep_touch_only=False,
            background_interaction_busy=Mock(return_value=False), assistant_overlay=SimpleNamespace(is_active=Mock(return_value=False)),
            enter_display_sleep=Mock(side_effect=sleep), set_screen_brightness_percent=Mock(),
            s=SimpleNamespace(ha=lambda: {"url": "http://ha", "token": "demo"}))
        panel.evaluate_screen_brightness_automation = lambda **kwargs: main.MainWindow.evaluate_screen_brightness_automation(panel, **kwargs)
        return panel

    def update(self, panel, state):
        main.MainWindow.handle_screen_brightness_rule_states_completed(panel, {"result": {"controls": [{"entityId": RULE["entityId"], "state": state}]}})

    def test_sleep_once_per_real_state_transition(self):
        panel = self.make_panel([SLEEP])
        panel._screen_brightness_rule_states = {RULE["entityId"]: "on"}
        panel.evaluate_screen_brightness_automation()
        panel.enter_display_sleep.assert_not_called()  # cached result not enough
        self.update(panel, "on")
        panel.enter_display_sleep.assert_called_once_with(touch_only=True)
        panel.set_screen_brightness_percent.assert_not_called()
        panel._display_sleeping = False  # simulate a touch wake
        panel._manual_sleep_touch_only = False
        self.update(panel, "on")
        self.update(panel, "unavailable")
        main.MainWindow.handle_screen_brightness_rule_states_completed(panel, {"error": "offline"})
        self.update(panel, "on")
        self.assertEqual(panel.enter_display_sleep.call_count, 1)
        self.update(panel, "off")
        self.update(panel, "on")
        self.assertEqual(panel.enter_display_sleep.call_count, 2)

    def test_sleep_priority_and_interaction_deferral(self):
        dim = dict(RULE, entityId="switch.dim", brightnessPercent=20)
        panel = self.make_panel([SLEEP, dim])
        panel.background_interaction_busy.return_value = True
        self.update(panel, "on")
        panel.enter_display_sleep.assert_not_called()
        panel.background_interaction_busy.return_value = False
        main.MainWindow.handle_screen_brightness_rule_states_completed(panel, {"result": {"controls": [
            {"entityId": RULE["entityId"], "state": "on"}, {"entityId": dim["entityId"], "state": "on"}]}})
        panel.enter_display_sleep.assert_called_once_with(touch_only=True)
        panel.set_screen_brightness_percent.assert_not_called()
        self.assertEqual(panel._screen_brightness_automation_target, 20)

    def test_existing_brightness_rule_stays_numeric(self):
        panel = self.make_panel([RULE])
        self.update(panel, "on")
        panel.enter_display_sleep.assert_not_called()
        panel.set_screen_brightness_percent.assert_called_once_with(35, show_feedback=False)

    def test_sleep_action_ignores_motion_wake(self):
        panel = SimpleNamespace(_display_sleeping=False, _display_sleep_generation=0, _manual_sleep_touch_only=False,
                                navigation_locked=True, _update_screen_motion_poll_interval=Mock(),
                                position_sleep_controls=Mock(), sleep_overlay=Mock(), _run_display_power_command=Mock())
        with patch.object(main, "QTimer", SimpleNamespace(singleShot=Mock())):
            main.MainWindow.enter_display_sleep(panel, touch_only=True)
            self.assertTrue(panel._display_sleeping)
            self.assertTrue(panel._manual_sleep_touch_only)
            main.MainWindow.wake_display_screen(panel, source="motion")
            self.assertTrue(panel._display_sleeping)
            panel._run_display_power_command.assert_not_called()

if __name__ == "__main__":
    unittest.main()
