"""Hardware-free regression tests for the persistent Intimacy Hold option."""
import copy
import unittest
from unittest.mock import patch
import server


class IntimacyFeatureTests(unittest.TestCase):
    def setUp(self):
        self.state = server._merge_thermostat_state({
            "mode": "cool", "currentTemp": 70, "targetTemp": 74,
            "lastComfortTarget": 74, "intimacyHoldTargetTemp": 66,
        })
        # Run the real command transaction and state normalization. Replace only
        # persistence and I/O-dependent autonomous control/output dispatch.
        p = patch.multiple(server,
            _read_thermostat_record=lambda: {"thermostat": copy.deepcopy(self.state)},
            _write_thermostat_record=self.write,
            _schedule_thermostat_outputs_apply=lambda *a, **k: None,
            _apply_comfort_auto_switch_logic=lambda t, **k: t,
            _clear_auto_away_pending=lambda *a, **k: None)
        p.start()
        self.addCleanup(p.stop)

    def write(self, state, **kwargs):
        self.state = server._merge_thermostat_state(state)
        return {"thermostat": copy.deepcopy(self.state)}

    def command(self, **kwargs):
        merged, result, _ = server._handle_thermostat_update_locked(kwargs)
        self.assertEqual(merged, self.state)
        return result

    def test_legacy_enabled_and_disabled_setting_persists(self):
        self.assertIs(self.state["intimacyHoldEnabled"], True)
        self.command(intimacyHoldEnabled=False)
        persisted = server._thermostat_persist_payload(self.state)
        self.assertIs(persisted["intimacyHoldEnabled"], False)
        self.assertIs(server._merge_thermostat_state(persisted)["intimacyHoldEnabled"], False)
        self.command(fan="auto")
        self.assertIs(self.state["intimacyHoldEnabled"], False)
        with patch.object(server, "_read_panel_config_record", return_value={"config": {}}):
            self.assertIs(server._config_settings_current()["intimacyHoldEnabled"], False)

    def test_new_hold_is_two_hours_and_expires_normally(self):
        start = 1_800_000_000
        with patch.object(server.time, "time", return_value=start):
            result = self.command(intimacyHoldAction="on")
        self.assertTrue(result["accepted"])
        self.assertIn("two hours", result["reason"])
        self.assertEqual(self.state["intimacyHold"]["expiresAt"] -
                         self.state["intimacyHold"]["startedAt"], 7_200_000)
        with patch.object(server.time, "time", return_value=start + 7199):
            self.assertTrue(server._apply_intimacy_hold_runtime(self.state)[1])
        with patch.object(server.time, "time", return_value=start + 7200):
            restored, active, changed = server._apply_intimacy_hold_runtime(self.state)
        self.assertFalse(active)
        self.assertTrue(changed)
        self.assertEqual(restored["targetTemp"], 74)
        self.assertFalse(restored["intimacyHold"]["active"])

    def test_old_client_cannot_request_six_hour_hold(self):
        self.assertTrue(self.command(intimacyHoldAction="on", intimacyHoldDurationSeconds=21600)["accepted"])
        hold = self.state["intimacyHold"]
        self.assertEqual(hold["expiresAt"] - hold["startedAt"], 7_200_000)
        # Existing clients may still request a shorter custom hold.
        self.assertTrue(self.command(intimacyHoldAction="on", intimacyHoldDurationSeconds=900)["accepted"])
        hold = self.state["intimacyHold"]
        self.assertEqual(hold["expiresAt"] - hold["startedAt"], 900_000)

    def test_disabling_active_hold_restores_comfort_and_allows_setpoint(self):
        self.assertTrue(self.command(intimacyHoldAction="on")["accepted"])
        self.assertTrue(server._intimacy_hold_is_active(self.state))
        self.assertEqual(self.state["targetTemp"], 66)
        self.assertFalse(self.command(targetTemp=75)["accepted"])
        revision = self.state["targetRevision"]
        self.assertTrue(self.command(intimacyHoldEnabled=False)["accepted"])
        self.assertFalse(self.state["intimacyHold"]["active"])
        self.assertEqual(self.state["targetTemp"], 74)
        self.assertEqual(self.state["lastComfortTarget"], 74)
        self.assertGreater(self.state["targetRevision"], revision)
        self.assertTrue(self.command(targetTemp=75)["accepted"])
        self.assertEqual(self.state["targetTemp"], 75)

    def test_disabled_start_rejected_then_reenable(self):
        self.command(intimacyHoldEnabled=False)
        result = self.command(intimacyHoldAction="on")
        self.assertFalse(result["accepted"])
        self.assertFalse(self.state["intimacyHold"]["active"])
        self.assertEqual(self.state["targetTemp"], 74)
        self.assertFalse(self.command(intimacyHoldAction="start", intimacyHoldEnabled=False)["accepted"])
        stale = server._start_intimacy_hold(server._merge_thermostat_state({"targetTemp": 74}))
        self.command(intimacyHold=stale["intimacyHold"])
        self.assertFalse(self.state["intimacyHold"]["active"])
        self.command(intimacyHoldEnabled=True)
        self.assertTrue(self.command(intimacyHoldAction="on")["accepted"])
        self.assertEqual(self.state["targetTemp"], 66)
        self.assertTrue(self.state["intimacyHold"]["active"])

    def test_web_settings_save_and_legacy_payload(self):
        from unittest.mock import Mock
        # Test the actual web settings adapter without real config or I/O.
        update = Mock(side_effect=lambda changes: {"thermostat": self.write(
            server._merge_thermostat_state(self.state, changes))["thermostat"]})
        with patch.multiple(server,
            _config_web_portal_active=lambda **k: True,
            _read_panel_config_record=lambda: {"config": {}},
            _settings_entity_catalog=lambda: ({}, {}, []),
            _write_panel_config_record=lambda *a, **k: {},
            _reset_local_temperature_runtime_state=lambda: None,
            _handle_thermostat_update=update):
            self.assertTrue(server._config_settings_save({"settings": {"intimacyHoldEnabled": False}})["ok"])
            self.assertIs(update.call_args[0][0]["intimacyHoldEnabled"], False)
            self.assertTrue(server._config_settings_save({"settings": {"name": "Living Room"}})["ok"])
            self.assertIs(update.call_args[0][0]["intimacyHoldEnabled"], False)
            self.assertTrue(server._config_settings_save({"settings": {"intimacyHoldEnabled": True}})["ok"])
            self.assertIs(update.call_args[0][0]["intimacyHoldEnabled"], True)

    def test_runtime_releases_inconsistent_saved_disabled_hold(self):
        held = server._start_intimacy_hold(self.state)
        held["intimacyHoldEnabled"] = False
        restored, active, changed = server._apply_intimacy_hold_runtime(held)
        self.assertFalse(active)
        self.assertTrue(changed)
        self.assertFalse(restored["intimacyHold"]["active"])
        self.assertEqual(restored["targetTemp"], 74)


if __name__ == "__main__":
    unittest.main()
