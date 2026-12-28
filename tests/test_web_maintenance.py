"""Maintenance mode is enforced at both the native action and HA dispatch layers."""
import copy
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import server
from test_web_mirror import handler

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QSignalSpy
import main


class BackendMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.patcher = patch.multiple(server,
            _CONFIG_WEB_PORTAL_ENABLED_UNTIL=0.0,
            _CONFIG_WEB_PORTAL_STARTED_AT=0.0,
            _CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT=0.0,
            _CONFIG_WEB_PORTAL_TOKEN="",
            _CONFIG_WEB_PORTAL_REVISION=1,
            _SYNC_ARMED_UNTIL=0.0,
            _SYNC_ARM_SOURCE="",
            _SYNC_LAST_REQUEST_SIGNATURE="",
            _SYNC_LAST_REQUEST_AT=0.0,
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def post(self, path, payload=None):
        h = handler(client="127.0.0.1", host="127.0.0.1:8080", payload=payload or {})
        h.path = path
        server.SmartThermostatHandler.do_POST(h)
        return h.send_response.call_args.args[0], json.loads(h.wfile.getvalue())

    def test_portal_activation_timeout_and_close(self):
        self.assertFalse(server._web_maintenance_state()["active"])
        before = server._web_maintenance_state()["revision"]
        start = server._config_web_portal_activate()
        self.assertTrue(start["haActionsPaused"])
        self.assertGreater(start["revision"], before)
        deadline = server._CONFIG_WEB_PORTAL_ENABLED_UNTIL
        for _ in range(3):
            with self.assertRaisesRegex(server.WebMaintenanceError, "Shut Down Web UI"):
                server._require_ha_actions_available()
            self.assertTrue(server._web_maintenance_state()["active"])
        self.assertEqual(server._CONFIG_WEB_PORTAL_ENABLED_UNTIL, deadline)
        with patch.object(server.web_mirror, "native_request", return_value=({"ok": True}, b"")):
            stopped = server._config_web_portal_stop_payload()
        self.assertFalse(stopped["haActionsPaused"])
        self.assertGreater(stopped["revision"], start["revision"])
        server._require_ha_actions_available()
        new = server._config_web_portal_activate()
        server._CONFIG_WEB_PORTAL_ENABLED_UNTIL = time.monotonic() - 1
        state = server._web_maintenance_state()
        self.assertFalse(state["active"])
        self.assertGreater(state["revision"], new["revision"])
        server._require_ha_actions_available()

    def test_every_action_endpoint_is_rejected_including_claimed_hvac_bypass(self):
        server._config_web_portal_activate()
        with patch.object(server.request, "urlopen") as network:
            for path in sorted(server._WEB_MAINTENANCE_ACTION_PATHS):
                with self.subTest(path=path):
                    status, detail = self.post(path, {"entityId": "switch.hvac",
                        "action": "on", "authoritative_hvac": True, "authoritativeHvac": True})
                    self.assertEqual(status, 409)
                    self.assertTrue(detail["haActionsPaused"])
                    self.assertIn("Shut Down Web UI", detail["error"])
            network.assert_not_called()

    def test_thermostat_and_read_only_assignment_endpoints_remain_available(self):
        server._config_web_portal_activate()
        with patch.object(server, "_handle_thermostat_update", return_value={"ok": True}) as update, \
             patch.object(server, "_fetch_ha_entities", return_value=[{"entityId": "light.den"}]) as entities:
            status, result = self.post("/api/thermostat/control", {"thermostat": {"targetTemp": 72}})
            self.assertEqual(status, 200)
            update.assert_called_once_with({"thermostat": {"targetTemp": 72}})
            status, result = self.post("/api/ha/entities", {"domains": ["light"]})
            self.assertEqual(status, 200)
            self.assertEqual(result["entities"][0]["entityId"], "light.den")
            entities.assert_called_once()
        with patch.object(server, "_verify_settings_pin", return_value={"valid": True, "ok": True}):
            self.assertEqual(self.post("/api/security/settings/verify", {"code": "1234"})[0], 200)

    def test_central_ha_guard_blocks_services_and_conversation_preserves_reads(self):
        server._config_web_portal_activate()
        def urlopen(req, **kwargs):
            return io.BytesIO(b'{"entity_id":"switch.hvac","state":"on","attributes":{}}')
        with patch.object(server.request, "urlopen", side_effect=urlopen) as network:
            for path in ("/api/services/switch/turn_on", "/api/services/cover/open_cover",
                         "/api/conversation/process", "/api/services/tts/speak",
                         "/api/services/climate/set_temperature", "/api/services/automation/trigger"):
                with self.assertRaises(server.WebMaintenanceError):
                    server._ha_json_request("http://ha.local", "fake-token", "POST", path, {})
            network.assert_not_called()
            for method, path in (("GET", "/api/states/switch.hvac"), ("POST", "/api/template"),
                                 ("POST", "/api/services/weather/get_forecasts?return_response"),
                                 ("POST", "/api/services/iha/get_jarvis_profile?return_response")):
                server._ha_json_request("http://ha.local", "fake-token", method, path, {})
            self.assertEqual(network.call_count, 4)

    def test_internal_authoritative_hvac_can_turn_on_and_off_but_user_cannot(self):
        server._config_web_portal_activate()
        calls = []
        def urlopen(req, **kwargs):
            calls.append((req.get_method(), req.full_url))
            return io.BytesIO(b'{"entity_id":"switch.hvac","state":"off","attributes":{}}')
        with patch.object(server.request, "urlopen", side_effect=urlopen):
            with self.assertRaises(server.WebMaintenanceError):
                server._call_room_control_service("http://ha.local", "fake-token", "switch.hvac", "off")
            for action in ("on", "off"):
                server._call_room_control_service("http://ha.local", "fake-token", "switch.hvac", action,
                                                 authoritative_hvac=True)
        self.assertEqual([path.rsplit("/", 1)[-1] for method, path in calls if method == "POST"],
                         ["turn_on", "turn_off"])

    def test_check_again_at_network_dispatch_if_portal_opens_while_waiting(self):
        sem = Mock()
        def acquire(**kwargs):
            server._config_web_portal_activate()
            return True
        sem.acquire.side_effect = acquire
        with patch.object(server, "_HA_REQUEST_SEMAPHORE", sem), patch.object(server.request, "urlopen") as network:
            with self.assertRaises(server.WebMaintenanceError):
                server._ha_json_request("http://ha.local", "fake-token", "POST", "/api/services/light/turn_on", {})
            network.assert_not_called()
            sem.release.assert_called_once()

    def test_sync_is_disarmed_no_peer_commands_queued_and_no_voice_execution(self):
        server._SYNC_ARMED_UNTIL = time.monotonic() + 100
        server._SYNC_ARM_SOURCE = "touchscreen"
        server._config_web_portal_activate()
        self.assertEqual(server._SYNC_ARMED_UNTIL, 0.0)
        self.assertEqual(server._SYNC_ARM_SOURCE, "")
        with patch.object(server.request, "urlopen") as network, patch.object(server.threading, "Thread") as thread:
            result = server._schedule_armed_thermostat_sync({"targetTemp": 70})
            self.assertFalse(result["queued"])
            self.assertTrue(result["haActionsPaused"])
            with self.assertRaises(server.WebMaintenanceError):
                server._call_direct_iha_peer("http://192.168.1.3:8080", target_temp=70)
            self.assertTrue(server._assistant_process_payload({"text": "Turn on the lights", "force": True})["haActionsPaused"])
            network.assert_not_called()
            thread.assert_not_called()

    def test_action_allowed_again_after_portal_stop(self):
        server._config_web_portal_activate()
        with patch.object(server, "_call_cover_service", return_value={"state": "open"}) as action, \
             patch.object(server.web_mirror, "native_request", return_value=({"ok": True}, b"")):
            self.assertEqual(self.post("/api/ha/cover/action", {"action": "open"})[0], 409)
            action.assert_not_called()
            server._config_web_portal_stop_payload()
            self.assertEqual(self.post("/api/ha/cover/action", {"action": "open"})[0], 200)
            action.assert_called_once()


class NativeMaintenanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_page_actions_do_not_mutate_or_dispatch_while_paused(self):
        state = main.AppState(Mock())
        state.ha_actions_paused = True
        state.config = {"blinds": {"room": "living", "rooms": {"living": {"blinds": [{"id": "b", "haEntityId": "cover.b", "position": 50}]}}},
                        "lights": {"room": "living", "rooms": {"living": {"lights": [{"id": "l", "haEntityId": "light.l", "brightness": 30, "on": True}]}}},
                        "roomControl": {"room": "living", "rooms": {"living": {"controls": [{"id": "c", "haEntityId": "switch.c", "on": False, "state": "off"}]}}}}
        blinds = main.BlindsScreen(state)
        lights = main.LightsScreen(state)
        room = main.RoomScreen(state)
        for page in (blinds, lights, room):
            self.addCleanup(page.close)
            page.sync(state.config, {})
            page.run_async = Mock()
        blind = state.config["blinds"]["rooms"]["living"]["blinds"][0]
        light = state.config["lights"]["rooms"]["living"]["lights"][0]
        control = state.config["roomControl"]["rooms"]["living"]["controls"][0]
        snapshots = [copy.deepcopy(i) for i in (blind, light, control)]
        notices = QSignalSpy(blinds.requestToast)
        blinds.blind_action(blind, "close")
        lights.toggle_light(light)
        lights.set_brightness(light, 90)
        room.toggle_control(control)
        self.assertEqual([blind, light, control], snapshots)
        for page in (blinds, lights, room):
            page.run_async.assert_not_called()
        self.assertIn("Shut Down Web UI", notices[0][0])
        state.api.post.assert_not_called()
        state.ha_actions_paused = False
        blinds.blind_action(blind, "close")
        blinds.run_async.assert_called_once()

    def test_state_transition_discards_pending_and_ignores_stale_status(self):
        state = main.AppState(Mock())
        lights = SimpleNamespace(_light_pending={"l": {}}, _light_color_pending={"l": {}},
                                 _light_power_pending={"l": {}}, _light_settle_until={"l": 1},
                                 _light_send_timers={"l": Mock()}, _light_color_timers={"l": Mock()})
        w = SimpleNamespace(s=state, header=Mock(), pages={"Lights": lights},
                            _web_portal_was_active=False, _web_maintenance_revision=-1,
                            _sync_pending_changes={"targetTemp": 78}, _sync_active_until=10,
                            peer_sync_timer=Mock(), sync_button=Mock(), toast=Mock(), refresh_status=Mock())
        main.MainWindow.apply_web_maintenance_state(w, {"active": True, "revision": 20})
        self.assertTrue(state.ha_actions_paused)
        self.assertFalse(lights._light_pending)
        self.assertFalse(lights._light_power_pending)
        self.assertFalse(w._sync_pending_changes)
        lights._light_send_timers["l"].stop.assert_called_once()
        main.MainWindow.apply_web_maintenance_state(w, {"active": False, "revision": 19})
        self.assertTrue(state.ha_actions_paused)
        main.MainWindow.apply_web_maintenance_state(w, {"active": False, "revision": 21})
        self.assertFalse(state.ha_actions_paused)
        self.assertTrue(w._web_portal_reload_pending)

    def test_header_notice_and_web_banner(self):
        header = main.Header()
        self.addCleanup(header.close)
        header.resize(1280, 102)
        header.show()
        header.set_web_maintenance_active(True)
        self.assertFalse(header.maintenance_notice.isHidden())
        self.assertEqual(header.maintenance_notice.height(), 15)
        self.assertEqual(header.height(), 102)
        header.set_web_maintenance_active(False)
        self.assertTrue(header.maintenance_notice.isHidden())
        html = (Path(server.ROOT) / "web_ui" / "panel.html").read_text()
        self.assertIn("Home Assistant device actions are paused", html)
        self.assertIn('id="fullscreen-maintenance"', html)
        self.assertIn("Temperature control and configuration remain available", html)


if __name__ == "__main__":
    unittest.main()
