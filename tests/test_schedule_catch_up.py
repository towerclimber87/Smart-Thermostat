"""Hardware-free tests of timed, presence-conditioned schedule decisions."""
import copy
from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

import server


class ScheduleCatchUpTests(unittest.TestCase):
    due = datetime(2027, 1, 2, 20, 0)  # Saturday, local panel time.

    def setUp(self):
        self.presence = {"person.one": "not_home", "person.two": "not_home"}
        self.lookup = patch.object(server, "_person_states_for_schedule",
                                   side_effect=lambda *args, **kwargs: dict(self.presence))
        self.mock_lookup = self.lookup.start()
        self.addCleanup(self.lookup.stop)

    def schedule(self, **kw):
        return dict(id="evening", name="Evening", time="20:00", days=["sat"],
                    heatSetpoint=71, coolSetpoint=68,
                    personEntityIds=["person.one", "person.two"], **{}) | kw

    def state(self, schedules=None, **kw):
        return server._merge_thermostat_state(dict(mode="heat", targetTemp=65,
            lastComfortTarget=65, schedules=schedules if schedules is not None else [self.schedule()]) | kw)

    def check(self, state, mins=0, seconds=0):
        return server._apply_thermostat_schedules(state, now=self.due + timedelta(minutes=mins, seconds=seconds))

    def status(self, state, idx=0):
        return state["schedules"][idx]["lastOutcome"].get("status")

    def test_or_on_time_and_single_execution(self):
        self.presence["person.two"] = "home"
        initial = self.state()
        result = self.check(initial)
        self.assertEqual(result["targetTemp"], 71)
        self.assertEqual(self.status(result), "applied")
        self.assertEqual(result["schedules"][0]["lastTriggeredDate"], "2027-01-02")
        changed = server._merge_thermostat_state(result, {"targetTemp": 67})
        self.assertEqual(self.check(changed, 90), changed)

    def test_late_arrival_at_90_minutes(self):
        waiting = self.check(self.state())
        self.assertEqual(self.status(waiting), "waiting_presence")
        self.assertEqual(self.check(waiting, 30), waiting)
        self.presence["person.one"] = "home"
        result = self.check(waiting, 90)
        self.assertEqual(result["targetTemp"], 71)
        self.assertIn("catch-up", result["schedules"][0]["lastOutcome"]["reason"])

    def test_exact_limit_and_just_past_limit(self):
        self.presence["person.two"] = "home"
        self.assertEqual(self.check(self.state(), 120)["targetTemp"], 71)
        result = self.check(self.state(), 120, 1)
        self.assertEqual(result["targetTemp"], 65)
        self.assertEqual(self.status(result), "expired")

    def test_unknown_presence_never_satisfies_but_other_home_does(self):
        self.presence = {"person.one": "unknown", "person.two": "unavailable"}
        result = self.check(self.state(), 60)
        self.assertEqual(result["targetTemp"], 65)
        self.assertEqual(self.status(result), "waiting_presence")
        self.presence["person.two"] = "home"
        self.assertEqual(self.check(result, 61)["targetTemp"], 71)
        self.assertTrue(self.mock_lookup.call_args.kwargs["require_live"])

    def test_live_lookup_does_not_fall_back_to_persisted_home(self):
        # Exercise the real lookup under a simulated HA failure separately.
        self.lookup.stop()
        try:
            t = self.state(people=[{"entityId":"person.one","state":"home"}])
            with patch.object(server, "_ha_credentials_from_panel_config", return_value=("http://ha", "token")), patch.object(server, "_ha_all_states_cached", side_effect=OSError("offline")):
                self.assertEqual(server._person_states_for_schedule(["person.one"], t, require_live=True), {})
                self.assertFalse(server._schedule_people_are_home(t["schedules"][0], t))
        finally:
            self.mock_lookup = self.lookup.start()

    def test_newest_eligible_wins_and_previous_cannot_replay(self):
        self.presence = {"person.one":"not_home","person.two":"home"}
        older = self.schedule(id="older", personEntityIds=["person.one"], heatSetpoint=72)
        newer = self.schedule(id="newer", time="21:00", personEntityIds=["person.two"], heatSetpoint=69)
        result = self.check(self.state([newer, older]), 70)
        self.assertEqual(result["targetTemp"], 69)
        self.assertEqual(self.status(result, 0), "applied")
        self.assertEqual(self.status(result, 1), "superseded")
        self.presence = {"person.one":"home","person.two":"not_home"}
        self.assertEqual(self.check(result, 90), result)

    def test_newer_not_eligible_does_not_block_older(self):
        self.presence["person.one"] = "home"
        older = self.schedule(id="older", personEntityIds=["person.one"], heatSetpoint=72)
        newer = self.schedule(id="newer", time="21:00", personEntityIds=["person.two"], heatSetpoint=69)
        result = self.check(self.state([older, newer]), 70)
        self.assertEqual(result["targetTemp"], 72)
        self.assertEqual(self.status(result, 1), "waiting_presence")
        self.presence["person.two"] = "home"
        self.assertEqual(self.check(result, 80)["targetTemp"], 69)

    def test_no_history_is_invented_before_first_due_time(self):
        result = self.check(self.state(), -10)
        self.assertEqual(result["schedules"][0]["lastOutcome"], {})
        self.mock_lookup.assert_not_called()

    def test_presence_refresh_cannot_overwrite_new_schedule_target(self):
        initial = self.state(people=[{"entityId":"person.one","state":"not_home"}])
        self.presence["person.one"] = "home"
        applied = self.check(initial)
        written = []
        with patch.object(server, "_read_thermostat_record", return_value={"thermostat":copy.deepcopy(applied)}), patch.object(server, "_write_thermostat_record", side_effect=lambda t, **kw:written.append(copy.deepcopy(t))):
            result = server._refresh_person_tracking_states(initial)
        self.assertEqual(result["targetTemp"], 71)
        self.assertEqual(written[0]["schedules"], applied["schedules"])
        self.assertEqual(result["people"][0]["state"], "home")

    def test_manual_command_persists_override_marker(self):
        state = self.state()
        command_time = self.due + timedelta(minutes=10)
        def write(t, **kw):
            return {"thermostat":copy.deepcopy(t)}
        with patch.multiple(server, _read_thermostat_record=lambda:{"thermostat":copy.deepcopy(state)},
                            _write_thermostat_record=write, _schedule_thermostat_outputs_apply=lambda *a, **k:None,
                            _apply_comfort_auto_switch_logic=lambda t, **k:t), patch.object(server.time, "time", return_value=command_time.timestamp()):
            updated, accepted, _ = server._handle_thermostat_update_locked({"targetTemp":67,"targetChangeSource":"panel"})
        self.assertTrue(accepted["accepted"])
        self.assertEqual(updated["lastScheduleOverrideAt"], int(command_time.timestamp()*1000))
        self.presence["person.one"] = "home"
        restored = server._merge_thermostat_state(server._thermostat_persist_payload(updated))
        result = self.check(restored, 60)
        self.assertEqual(result["targetTemp"], 67)
        self.assertEqual(self.status(result), "manual_override")

    def test_midnight_keeps_original_weekday_and_trigger_date(self):
        self.presence["person.one"] = "home"
        state = self.state([self.schedule(time="23:30")])
        result = server._apply_thermostat_schedules(state, now=datetime(2027,1,3,0,45))
        self.assertEqual(result["targetTemp"], 71)
        self.assertEqual(result["schedules"][0]["lastTriggeredDate"], "2027-01-02")
        self.assertEqual(server._apply_thermostat_schedules(result, now=datetime(2027,1,3,1,0)), result)

    def test_disabled_and_unconditional(self):
        disabled = self.schedule(enabled=False, personEntityIds=[])
        enabled = self.schedule(id="other", personEntityIds=[], heatSetpoint=70)
        result = self.check(self.state([disabled, enabled]))
        self.assertEqual(result["targetTemp"], 70)
        self.assertEqual(self.status(result, 0), None)
        self.mock_lookup.assert_not_called()

    def test_manual_after_due_is_terminal_and_next_schedule_is_allowed(self):
        ms = int((self.due + timedelta(minutes=20)).timestamp() * 1000)
        self.presence["person.one"] = "home"
        old = self.schedule()
        new = self.schedule(id="new", time="21:00", heatSetpoint=69)
        result = self.check(self.state([old, new], lastScheduleOverrideAt=ms), 50)
        self.assertEqual(self.status(result, 0), "manual_override")
        self.assertEqual(result["targetTemp"], 65)
        result = self.check(result, 65)
        self.assertEqual(result["targetTemp"], 69)

    def test_away_waits_until_home_without_losing_pre_away_target(self):
        self.presence["person.one"] = "home"
        initial = self.state(away=True, awaySource="presence", preAwayTargetTemp=65, targetTemp=55)
        waiting = self.check(initial, 30)
        self.assertEqual(self.status(waiting), "waiting_away")
        self.assertEqual(waiting["targetTemp"], 55)
        restored = server._apply_away_setpoint_logic(
            server._merge_thermostat_state(waiting, {"away":False}), was_away=True, finalize_restore=True)
        self.assertEqual(self.check(restored, 90)["targetTemp"], 71)

    def test_actual_runtime_away_to_home_no_second_restore(self):
        self.presence["person.one"] = "home"
        state = self.state(away=True, awaySource="presence", targetTemp=55, preAwayTargetTemp=65,
                           autoAwayPeople=[{"entityId":"person.one","state":"not_home"}])
        actual_scheduler = server._apply_thermostat_schedules
        with patch.multiple(server, _virtual_temp_override_active=lambda t: True,
                            _apply_selected_ha_outdoor_temperature_sensor_if_needed=lambda t, **k: t,
                            _apply_door_pause_logic=lambda t:t,
                            _apply_comfort_auto_switch_logic=lambda t, **k:t,
                            _apply_thermostat_schedules=lambda t:actual_scheduler(t, now=self.due + timedelta(minutes=90))):
            result, persist = server._calculate_runtime_thermostat_logic({"thermostat":state})
        self.assertFalse(result["away"])
        self.assertIsNone(result["preAwayTargetTemp"])
        self.assertEqual(result["targetTemp"], 71)
        self.assertEqual(self.status(result), "applied")
        self.assertTrue(persist)

    def test_hold_and_door_pause_protected(self):
        self.presence["person.one"] = "home"
        initial = self.state(targetTemp=66)
        with patch.object(server, "_intimacy_hold_is_active", return_value=True):
            result = self.check(initial, 1)
        self.assertEqual(result["targetTemp"], 66)
        self.assertEqual(self.status(result), "waiting_hold")
        paused = self.state(targetTemp=55, pauseFunction={"active":True,"previousTargetTemp":65,"previousLastComfortTarget":65, "entries":[{"entityId":"binary_sensor.door","state":"on"}]})
        result = self.check(paused, 1)
        self.assertEqual(result["targetTemp"], 55)
        self.assertEqual(result["pauseFunction"]["previousTargetTemp"], 71)

    def test_persistence_roundtrip_and_stale_edit(self):
        self.presence["person.one"] = "home"
        initial = self.state()
        applied = self.check(initial)
        disk = server._thermostat_persist_payload(applied)
        restored = server._merge_thermostat_state(disk)
        self.assertEqual(self.check(restored, 20), restored)
        reconciled = server._reconcile_schedule_edit(applied["schedules"], initial["schedules"])
        self.assertEqual(reconciled, applied["schedules"])


if __name__ == "__main__":
    unittest.main()
