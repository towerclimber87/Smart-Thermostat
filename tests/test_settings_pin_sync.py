"""Explicit Settings PIN change and one-shot LAN propagation (no hardware)."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import settings_pin_sync as sync
import server
from test_web_mirror import handler


class PinSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.primary = Path(tmp.name) / "panel.json"
        self.backup = Path(tmp.name) / "backup.json"
        patches = patch.multiple(server, PANEL_CONFIG_FILE=self.primary, PANEL_CONFIG_BACKUP_FILE=self.backup,
                                 _read_thermostat_record=lambda: {"thermostat": {}})
        patches.start()
        self.addCleanup(patches.stop)
        self.initial = server._write_panel_config_record({
            "security": {"settingsCode": "0123", "anotherSecuritySetting": True},
            "alarm": {"disarmCode": "9765"},
            "roomControl": {"rooms": {"living": {"controls": [
                {"id": "a", "haEntityId": "lock.front", "accessCode": "4321", "codeRequiredStates": {"unlock": True}}]}}},
            "custom": {"keep": True},
        })
        for attr in ("_CHALLENGES", "_RECENT"):
            p = patch.object(sync, attr, {})
            p.start()
            self.addCleanup(p.stop)

    def test_local_change_calls_discovery_once_preserves_other_fields_and_stale_saves(self):
        peer = {"id": "a"*32, "host": "192.168.1.5", "port": 8080, "name": "Office"}
        with patch.object(server, "_house_discover", return_value=[peer]) as discover, \
             patch.object(sync, "broadcast", return_value=[{"ok": True, "name": "Office"}]) as send:
            out = server._change_settings_pin({"previousPin": "0123", "newPin": "0099"})
            self.assertTrue(out["ok"])
            self.assertTrue(out["changed"])
            self.assertEqual(out["config"]["security"]["settingsCode"], "0099")
            discover.assert_called_once_with()
            send.assert_called_once_with([peer], "0123", "0099")
            self.assertTrue(server._verify_settings_pin({"code": "0099"})["valid"])
            self.assertFalse(server._verify_settings_pin({"code": "0123"})["valid"])
            self.assertEqual(out["config"]["alarm"], self.initial["config"]["alarm"])
            self.assertEqual(out["config"]["roomControl"], self.initial["config"]["roomControl"])
            self.assertEqual(out["config"]["custom"], self.initial["config"]["custom"])
            # A stale editable page/ordinary full-config save cannot revert the
            # synchronized PIN, even when it carries a valid older value.
            server._write_panel_config_record(copy.deepcopy(self.initial["config"]))
            self.assertTrue(server._verify_settings_pin({"code": "0099"})["valid"])
            with self.assertRaises(ValueError):
                server._change_settings_pin({"previousPin": "0123", "newPin": "0022"})
            same = server._change_settings_pin({"previousPin": "0099", "newPin": "0099"})
            self.assertFalse(same["changed"])
            self.assertEqual(send.call_count, 1)

    def test_web_explicit_pin_change_propagates_and_stale_form_does_not(self):
        state = server._merge_thermostat_state({})
        with patch.multiple(server,
                _config_web_portal_active=lambda **kw: True,
                _read_thermostat_record=lambda: {"thermostat": state},
                _settings_entity_catalog=lambda: ({}, {}, []),
                _reset_local_temperature_runtime_state=lambda: None,
                _handle_thermostat_update=lambda changes: {"thermostat": state}), \
             patch.object(server, "_house_discover", return_value=[]) as discover:
            result = server._config_settings_save({"settings": {"settingsCode": "9933",
                "settingsCodeChanged": True, "previousSettingsCode": "0123"}})
            self.assertTrue(result["ok"], result)
            self.assertTrue(server._verify_settings_pin({"code": "9933"})["valid"])
            self.assertEqual(discover.call_count, 1)
            result = server._config_settings_save({"settings": {"settingsCode": "0123",
                "settingsCodeChanged": False, "previousSettingsCode": "0123"}})
            self.assertTrue(result["ok"], result)
            self.assertTrue(server._verify_settings_pin({"code": "9933"})["valid"])
            self.assertEqual(discover.call_count, 1)

    def test_failed_discovery_keeps_local_change_and_reports(self):
        with patch.object(server, "_house_discover", side_effect=OSError):
            result = server._change_settings_pin({"previousPin": "0123", "newPin": "6655"})
        self.assertTrue(result["discoveryFailed"])
        self.assertTrue(server._verify_settings_pin({"code": "6655"})["valid"])

    def test_real_encrypted_peer_exchange_changes_receiver_only_no_feedback(self):
        peer = {"id": server._HOUSE_ID, "host": "192.168.1.5", "port": 8080, "name": "Peer"}
        requests = []
        def post(target, path, body):
            requests.append((path, copy.deepcopy(body)))
            h = handler(client="192.168.1.50", payload=body)
            h.path = path
            server.SmartThermostatHandler.do_POST(h)
            self.assertEqual(h.send_response.call_args.args[0], 200)
            return json.loads(h.wfile.getvalue())
        with patch.object(sync, "_post", side_effect=post), patch.object(sync, "broadcast") as broadcast:
            sync._send_one(peer, "0123", "0042")
            broadcast.assert_not_called()
        self.assertEqual([x[0] for x in requests], [sync.CHALLENGE_PATH, sync.APPLY_PATH])
        self.assertEqual(set(requests[1][1]), {"houseId", "challenge", "publicKey", "nonce", "sealed"})
        self.assertTrue(server._verify_settings_pin({"code": "0042"})["valid"])
        self.assertEqual(server._read_panel_config_record()["config"]["alarm"], self.initial["config"]["alarm"])
        # Captured requests cannot undo the PIN or be replayed.
        h = handler(client="192.168.1.50", payload=requests[1][1])
        h.path = sync.APPLY_PATH
        server.SmartThermostatHandler.do_POST(h)
        h.send_response.assert_called_once_with(400)

    def test_wrong_previous_pin_cannot_change_peer(self):
        peer = {"id": server._HOUSE_ID, "host": "192.168.1.5", "port": 8080, "name": "Peer"}
        def post(target,path,body):
            if path == sync.CHALLENGE_PATH:
                return sync.issue_challenge(body, "192.168.1.50", server._HOUSE_ID)
            return server._receive_settings_pin(body, "192.168.1.50")
        before = self.primary.read_bytes()
        with patch.object(sync, "_post", side_effect=post):
            with self.assertRaises(ValueError):
                sync._send_one(peer, "9999", "0042")
        self.assertEqual(self.primary.read_bytes(), before)
        self.assertTrue(server._verify_settings_pin({"code": "0123"})["valid"])

    def test_remote_local_endpoint_and_external_peer_routes_are_denied(self):
        for path, address, body in [
            (sync.LOCAL_PATH, "192.168.1.50", {"previousPin": "0123", "newPin": "0001"}),
            (sync.CHALLENGE_PATH, "8.8.8.8", {"houseId": server._HOUSE_ID}),
            (sync.APPLY_PATH, "8.8.8.8", {"houseId": server._HOUSE_ID}),
        ]:
            h = handler(client=address, payload=body)
            h.path = path
            server.SmartThermostatHandler.do_POST(h)
            h.send_response.assert_called_once_with(403)
        self.assertTrue(server._verify_settings_pin({"code": "0123"})["valid"])

    def test_challenges_bounded_and_bound_to_instance_and_client(self):
        for _ in range(sync._MAX_PER_ADDRESS):
            reply = sync.issue_challenge({"houseId": server._HOUSE_ID}, "192.168.1.50", server._HOUSE_ID)
        with self.assertRaises(ValueError):
            sync.issue_challenge({"houseId": server._HOUSE_ID}, "192.168.1.50", server._HOUSE_ID)
        with self.assertRaises(ValueError):
            sync.issue_challenge({"houseId": "bad"}, "192.168.1.51", server._HOUSE_ID)
        with self.assertRaises(ValueError):
            sync.receive_change({"challenge": reply["challenge"], "houseId": server._HOUSE_ID},
                                "192.168.1.51", server._HOUSE_ID, "0123", Mock())

    def test_fanout_deduplicates_and_peer_failure_does_not_stop_other_peers(self):
        one = {"id": "b"*32, "host": "192.168.1.5", "port": 8080, "name": "One"}
        two = {"id": "c"*32, "host": "192.168.1.6", "port": 8080, "name": "Two"}
        def send(peer, *_):
            if peer["id"] == one["id"]:
                raise OSError("offline")
        with patch.object(sync, "_send_one", side_effect=send) as send_mock:
            result = sync.broadcast([one, one, two], "0123", "0011")
        self.assertEqual(result, [{"name": "One", "ok": False}, {"name": "Two", "ok": True}])
        self.assertEqual(send_mock.call_count, 2)
