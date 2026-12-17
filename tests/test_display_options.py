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
        # Exercise the real sleep/wake paths and rule dispatcher. Only the
        # hardware command, Qt single-shots and unrelated UI are replaced.
        timer = Mock()
        def enter(**kwargs):
            with patch.object(main, "QTimer", SimpleNamespace(singleShot=timer)):
                main.MainWindow.enter_display_sleep(panel, **kwargs)
        def wake(**kwargs):
            with patch.object(main, "QTimer", SimpleNamespace(singleShot=timer)):
                main.MainWindow.wake_display_screen(panel, **kwargs)
        panel = SimpleNamespace(
            current_screen_display_settings=lambda: main.screen_display_settings({"display": {"brightnessEntityRules": rules}}),
            _screen_sleep_rule_latches=set(), _screen_sleep_rule_owners=set(),
            _screen_brightness_rule_states={}, _display_sleep_source="",
            _screen_brightness_pct=100, _display_sleeping=False, _manual_sleep_touch_only=False,
            _display_sleep_generation=0, _display_wake_block_until=0.0,
            background_interaction_busy=Mock(return_value=False), assistant_overlay=SimpleNamespace(is_active=Mock(return_value=False)),
            enter_display_sleep=Mock(side_effect=enter), wake_display_screen=Mock(side_effect=wake),
            set_screen_brightness_percent=Mock(), _update_screen_motion_poll_interval=Mock(),
            position_sleep_controls=Mock(), sleep_overlay=Mock(), _run_display_power_command=Mock(),
            configured_alarm_entity_id=lambda: "", pages={}, finish_display_wake=Mock(),
            timer=timer, s=SimpleNamespace(ha=lambda: {"url": "http://ha", "token": "demo"}))
        panel.evaluate_screen_brightness_automation = lambda **kwargs: main.MainWindow.evaluate_screen_brightness_automation(panel, **kwargs)
        return panel

    def update(self, panel, state):
        self.update_states(panel, {RULE["entityId"]: state})

    def update_states(self, panel, states):
        # The HA poll interval is longer than the post-wake input guard.
        panel._display_wake_block_until = 0.0
        main.MainWindow.handle_screen_brightness_rule_states_completed(panel, {"result": {
            "ok": True, "controls": [{"entityId": entity, "state": state} for entity, state in states.items()]}})

    def test_sleep_once_per_real_state_transition(self):
        panel = self.make_panel([SLEEP])
        panel._screen_brightness_rule_states = {RULE["entityId"]: "on"}
        panel.evaluate_screen_brightness_automation()
        panel.enter_display_sleep.assert_not_called()  # cached result not enough
        self.update(panel, "on")
        panel.enter_display_sleep.assert_called_once_with(ha_rule=True)
        panel.set_screen_brightness_percent.assert_not_called()
        panel.wake_display_screen(source="touch")
        self.assertFalse(panel._display_sleeping)
        self.update(panel, "on")
        self.update(panel, "unavailable")
        main.MainWindow.handle_screen_brightness_rule_states_completed(panel, {"error": "offline"})
        self.update(panel, "on")
        self.assertEqual(panel.enter_display_sleep.call_count, 1)
        self.update(panel, "off")
        self.assertEqual(panel.wake_display_screen.call_count, 1)  # already awake
        self.update(panel, "on")
        self.assertEqual(panel.enter_display_sleep.call_count, 2)

    def test_ha_sleep_wakes_when_sensor_reverses_in_both_directions(self):
        for trigger, opposite in (("on", "off"), ("off", "on")):
            with self.subTest(trigger=trigger):
                panel = self.make_panel([dict(SLEEP, state=trigger)])
                self.update(panel, trigger)
                self.assertTrue(panel._display_sleeping)
                self.assertEqual(panel._display_sleep_source, "ha_rule")
                self.assertEqual(panel._screen_sleep_rule_owners, {(RULE["entityId"], trigger)})
                self.update(panel, opposite)
                self.assertFalse(panel._display_sleeping)
                self.assertFalse(panel._manual_sleep_touch_only)
                self.assertEqual(panel._display_sleep_source, "")
                self.assertFalse(panel._screen_sleep_rule_owners)
                panel.wake_display_screen.assert_called_once_with(source="ha_sleep_rule")
                panel._run_display_power_command.assert_called_once_with(main.SCREEN_SLEEP_ON_COMMAND)
                panel.sleep_overlay.hide.assert_called_once()
                self.update(panel, opposite)
                self.assertEqual(panel.wake_display_screen.call_count, 1)
                self.update(panel, trigger)
                self.assertTrue(panel._display_sleeping)

    def test_unavailable_missing_stale_and_failed_states_do_not_wake(self):
        panel = self.make_panel([SLEEP])
        self.update(panel, "on")
        self.update(panel, "unavailable")
        self.update(panel, "unknown")
        self.update_states(panel, {})
        main.MainWindow.handle_screen_brightness_rule_states_completed(panel, {"error": "offline"})
        main.MainWindow.handle_screen_brightness_rule_states_completed(panel, {"result": {
            "ok": False, "controls": [{"entityId": RULE["entityId"], "state": "off"}]}})
        main.MainWindow.handle_screen_brightness_rule_states_completed(panel, {
            "context": (("http://old-ha", "old"), frozenset([RULE["entityId"]])),
            "result": {"controls": [{"entityId": RULE["entityId"], "state": "off"}]}})
        self.assertTrue(panel._display_sleeping)
        panel.wake_display_screen.assert_not_called()
        self.update(panel, "off")
        self.assertFalse(panel._display_sleeping)

    def test_manual_moon_sleep_not_taken_over_or_woken_by_rule(self):
        panel = self.make_panel([SLEEP])
        panel.enter_display_sleep(manual=True)
        self.assertEqual(panel._display_sleep_source, "manual")
        self.update(panel, "on")
        self.update(panel, "off")
        self.assertTrue(panel._display_sleeping)
        self.assertFalse(panel._screen_sleep_rule_owners)
        panel.wake_display_screen.assert_not_called()
        panel.wake_display_screen(source="ha_sleep_rule")
        panel.wake_display_screen(source="motion")
        self.assertTrue(panel._display_sleeping)
        panel.wake_display_screen(source="touch")
        self.assertFalse(panel._display_sleeping)

    def test_auto_sleep_can_be_taken_over_by_ha_rule(self):
        panel = self.make_panel([SLEEP])
        panel.enter_display_sleep()
        self.assertEqual(panel._display_sleep_source, "auto")
        self.update(panel, "on")
        self.assertEqual(panel._display_sleep_source, "ha_rule")
        self.update(panel, "off")
        self.assertFalse(panel._display_sleeping)

    def test_multiple_active_rules_and_handoff_wait_until_all_clear(self):
        second = dict(SLEEP, entityId="switch.second")
        panel = self.make_panel([SLEEP, second])
        first = RULE["entityId"]
        other = second["entityId"]
        self.update_states(panel, {first: "on", other: "off"})
        self.assertTrue(panel._display_sleeping)
        # One rule clears and another matches in a single poll.
        self.update_states(panel, {first: "off", other: "on"})
        self.assertTrue(panel._display_sleeping)
        panel.wake_display_screen.assert_not_called()
        self.update_states(panel, {first: "on", other: "on"})
        self.update_states(panel, {first: "off", other: "unavailable"})
        self.assertTrue(panel._display_sleeping)
        self.update_states(panel, {first: "off", other: "off"})
        self.assertFalse(panel._display_sleeping)
        panel.wake_display_screen.assert_called_once_with(source="ha_sleep_rule")

    def test_removing_last_sleep_rule_releases_its_sleep(self):
        rules = [SLEEP]
        panel = self.make_panel(rules)
        self.update(panel, "on")
        rules.clear()
        panel.evaluate_screen_brightness_automation()
        self.assertFalse(panel._display_sleeping)
        panel.wake_display_screen.assert_called_once_with(source="ha_sleep_rule")

    def test_sleep_priority_and_interaction_deferral(self):
        dim = dict(RULE, entityId="switch.dim", brightnessPercent=20)
        panel = self.make_panel([SLEEP, dim])
        panel.background_interaction_busy.return_value = True
        self.update(panel, "on")
        panel.enter_display_sleep.assert_not_called()
        panel.background_interaction_busy.return_value = False
        self.update_states(panel, {RULE["entityId"]: "on", dim["entityId"]: "on"})
        panel.enter_display_sleep.assert_called_once_with(ha_rule=True)
        panel.set_screen_brightness_percent.assert_not_called()
        self.assertEqual(panel._screen_brightness_automation_target, 20)
        self.update_states(panel, {RULE["entityId"]: "off", dim["entityId"]: "on"})
        self.assertFalse(panel._display_sleeping)
        panel.set_screen_brightness_percent.assert_called_once_with(20, show_feedback=False)

    def test_existing_brightness_rule_stays_numeric(self):
        panel = self.make_panel([RULE])
        self.update(panel, "on")
        panel.enter_display_sleep.assert_not_called()
        panel.set_screen_brightness_percent.assert_called_once_with(35, show_feedback=False)

    def test_sleep_action_ignores_motion_and_assistant_wake(self):
        panel = self.make_panel([SLEEP])
        self.update(panel, "on")
        self.assertTrue(panel._manual_sleep_touch_only)
        for source in ("motion", "assistant", "programmatic", "ha_sleep_rule"):
            panel.wake_display_screen(source=source)
            self.assertTrue(panel._display_sleeping)
        panel._run_display_power_command.assert_not_called()

    def test_out_of_order_power_workers_cannot_apply_obsolete_off_command(self):
        import threading
        panel = SimpleNamespace(_display_power_command_sequence=0,
                                _display_power_command_lock=threading.Lock())
        pending = []
        def thread_factory(*, target, **kwargs):
            return SimpleNamespace(start=lambda: pending.append(target))
        # Replace only main's threading binding, not the stdlib module globally.
        with patch.object(main, "threading", SimpleNamespace(Thread=thread_factory)), patch.object(main.subprocess, "run") as run:
            main.MainWindow._run_display_power_command(panel, "off")
            main.MainWindow._run_display_power_command(panel, "on")
            pending[1]()
            pending[0]()
            run.assert_called_once_with("on", shell=True, check=False, timeout=2)

    def test_delayed_off_callback_cannot_turn_screen_off_after_rule_wake(self):
        panel = self.make_panel([SLEEP])
        self.update(panel, "on")
        delayed_off = panel.timer.call_args_list[0].args[1]
        self.update(panel, "off")
        delayed_off()  # old queued off command must be ignored
        panel._run_display_power_command.assert_called_once_with(main.SCREEN_SLEEP_ON_COMMAND)
        self.assertFalse(panel._display_sleeping)

if __name__ == "__main__":
    unittest.main()
