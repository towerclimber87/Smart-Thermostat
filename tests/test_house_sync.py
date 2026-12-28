"""House Sync layout verification with destination-local Room PIN policies."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import camera_config
import server


def entry(slot, entity, name, **policy):
    return {"id": slot, "haEntityId": entity, "name": name,
            "domain": entity.split(".", 1)[0] if entity else "switch", **policy}


def room(label, controls):
    return {"label": label, "controls": controls}


def sections(controls, *, label="Living Room"):
    result = {key: {"room": "living", "rooms": {"living": {"label": label, item_key: []}}}
              for key, item_key in server.HOUSE_SYNC_SECTION_SPECS.items()}
    result["roomControl"]["rooms"]["living"]["controls"] = controls
    return result


def code(pin, revision=7, states=None):
    return {"accessCode": pin, "codeRequiredStates": {"unlock": True} if states is None else states,
            "codePolicyRevision": revision}


class HouseSyncRoomTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.primary = Path(temp.name) / "panel.json"
        self.backup = Path(temp.name) / "backup.json"
        mocks = patch.multiple(
            server, PANEL_CONFIG_FILE=self.primary, PANEL_CONFIG_BACKUP_FILE=self.backup,
            _read_thermostat_record=lambda: {"thermostat": {}},
            _stable_panel_serial=lambda: "destination",
        )
        mocks.start()
        self.addCleanup(mocks.stop)

    def save(self, layout):
        return server._write_panel_config_record({
            **layout,
            "security": {"settingsCode": "0429"},
            "alarm": {"disarmCode": "0821"},
            "integrations": {"homeAssistant": {"token": "local-only"}},
        })

    def sync(self, layout):
        profile = {"ok": True, "schemaVersion": 1, "source": {"serial": "source", "name": "Source"},
                   "sections": layout}
        with patch.object(server, "_fetch_house_sync_profile", return_value=("http://peer", profile)):
            return server._apply_house_sync_payload({"panelUrl": "http://peer"})

    def test_reproduced_failure_now_copies_layout_and_keeps_destination_pin(self):
        local = sections([entry("living-control-1", "lock.front_door", "Old label", **code("0421"))])
        before = self.save(local)
        source = sections([entry("living-control-1", "lock.front_door", "New label", **code("8765", 99))],
                          label="Main Floor")
        source["blinds"]["rooms"]["living"]["blinds"] = [{"id": "blind1", "haEntityId": "cover.kitchen"}]
        source["lights"]["rooms"]["living"]["lights"] = [{"id": "light1", "haEntityId": "light.kitchen"}]
        source["camera"] = camera_config.validate({"enabled": True, "cameras": [
            {"entityId": "camera.driveway", "name": "Driveway"}], "pageSize": 4,
            "triggerEnabled": False, "triggers": [], "triggerCameras": [], "timeoutSeconds": 30})
        original_source = copy.deepcopy(source)
        result = self.sync(source)
        self.assertTrue(result["ok"], result)
        saved = server._panel_config_record_from_path(self.primary)
        self.assertEqual(result["config"], saved["config"])
        control = saved["config"]["roomControl"]["rooms"]["living"]["controls"][0]
        self.assertEqual(control["name"], "New label")
        self.assertEqual({k: control[k] for k in server.ROOM_CODE_POLICY_FIELDS}, code("0421"))
        for section_name in server.HOUSE_SYNC_SECTION_SPECS:
            self.assertEqual(server._validate_house_sync_section(section_name, saved["config"][section_name]),
                             server._validate_house_sync_section(section_name, source[section_name]))
        self.assertEqual(saved["config"]["camera"], source["camera"])
        self.assertEqual(saved["config"]["security"], before["config"]["security"])
        self.assertEqual(saved["config"]["alarm"], before["config"]["alarm"])
        self.assertEqual(saved["config"]["integrations"], before["config"]["integrations"])
        self.assertEqual(server._panel_config_record_from_path(self.backup), before)
        self.assertEqual(source, original_source)
        # Source export never transfers a destination's saved Room PIN.
        exported = server._house_sync_profile_payload()["sections"]["roomControl"]
        self.assertFalse(any(k in exported["rooms"]["living"]["controls"][0] for k in server.ROOM_CODE_POLICY_FIELDS))
        # An identical second sync is a no-op for disk writes.
        with patch.object(server, "_atomic_write_json", wraps=server._atomic_write_json) as write:
            repeated = self.sync(source)
            self.assertTrue(repeated["ok"], repeated)
            write.assert_not_called()

    def test_reordered_and_moved_controls_keep_pin_on_original_entity(self):
        local = sections([
            entry("living-control-1", "lock.front_door", "Door", **code("0123")),
            entry("living-control-2", "switch.lamp", "Lamp"),
            entry("living-control-3", "lock.back_door", "Back", **code("", 15, {})),
        ])
        self.save(local)
        source = sections([
            entry("living-control-1", "switch.lamp", "Lamp"),
            entry("living-control-2", "lock.back_door", "Back", **code("9876")),
            entry("living-control-3", "lock.new_door", "New", **code("5555")),
        ])
        source["roomControl"]["rooms"]["hall"] = room("Hall", [
            entry("hall-control-1", "lock.front_door", "Front Door", **code("6666"))])
        result = self.sync(source)
        self.assertTrue(result["ok"], result)
        saved = result["config"]["roomControl"]["rooms"]
        controls = saved["living"]["controls"]
        for control in (controls[0], controls[2]):
            self.assertFalse(any(k in control for k in server.ROOM_CODE_POLICY_FIELDS))
        self.assertEqual({k: controls[1][k] for k in server.ROOM_CODE_POLICY_FIELDS}, code("", 15, {}))
        self.assertEqual({k: saved["hall"]["controls"][0][k] for k in server.ROOM_CODE_POLICY_FIELDS}, code("0123"))

    def test_duplicate_local_protections_conflicting_are_not_silently_dropped(self):
        local = sections([entry("living-control-1", "lock.front_door", "Door", **code("1234"))])
        local["roomControl"]["rooms"]["hall"] = room("Hall", [
            entry("hall-control-1", "lock.front_door", "Door", **code("5678"))])
        before = self.save(local)
        source = sections([])
        source["roomControl"]["rooms"]["office"] = room("Office", [
            entry("office-control-1", "lock.front_door", "Door")])
        primary_bytes, backup_bytes = self.primary.read_bytes(), self.backup.read_bytes()
        with patch.object(server, "_atomic_write_json", wraps=server._atomic_write_json) as write:
            result = self.sync(source)
            self.assertFalse(result["ok"])
            self.assertIn("Conflicting local PIN policies", result["error"])
            self.assertNotIn("1234", result["error"])
            self.assertNotIn("5678", result["error"])
            write.assert_not_called()
        self.assertEqual(self.primary.read_bytes(), primary_bytes)
        self.assertEqual(self.backup.read_bytes(), backup_bytes)
        self.assertEqual(server._read_panel_config_record(), before)

    def test_duplicate_equivalent_policies_match_newest_revision(self):
        local = sections([entry("living-control-1", "lock.front_door", "Door", **code("1234", 9))])
        local["roomControl"]["rooms"]["hall"] = room("Hall", [
            entry("hall-control-1", "lock.front_door", "Door", **code("1234", 17))])
        self.save(local)
        source = sections([])
        source["roomControl"]["rooms"]["office"] = room("Office", [
            entry("office-control-1", "lock.front_door", "Door")])
        result = self.sync(source)
        self.assertTrue(result["ok"], result)
        saved = result["config"]["roomControl"]["rooms"]["office"]["controls"][0]
        self.assertEqual({k: saved[k] for k in server.ROOM_CODE_POLICY_FIELDS}, code("1234", 17))

    def test_unassigned_slots_match_only_unassigned_slots(self):
        self.save(sections([
            entry("living-control-1", "", "Unassigned", **code("0123")),
            entry("living-control-2", "switch.test", "Switch", **code("0429")),
        ]))
        result = self.sync(sections([
            entry("living-control-1", "", "Unassigned renamed"),
            entry("living-control-2", "", "Empty"),
        ]))
        self.assertTrue(result["ok"], result)
        first, second = result["config"]["roomControl"]["rooms"]["living"]["controls"]
        self.assertEqual(first["accessCode"], "0123")
        self.assertNotIn("accessCode", second)

    def test_ordinary_stale_config_save_still_preserves_local_pin(self):
        self.save(sections([entry("living-control-1", "lock.front_door", "Door", **code("0421", 17))]))
        stale = sections([entry("living-control-1", "lock.front_door", "Door", **code("9999", 2))])
        server._write_panel_config_record(stale)
        saved = server._read_panel_config_record()["config"]["roomControl"]["rooms"]["living"]["controls"][0]
        self.assertEqual({k: saved[k] for k in server.ROOM_CODE_POLICY_FIELDS}, code("0421", 17))

    def test_disk_verification_and_exact_rollback_if_destination_policy_is_lost(self):
        before = self.save(sections([entry("living-control-1", "lock.front_door", "Door", **code("0421"))]))
        source = sections([entry("living-control-1", "lock.front_door", "New Label")])
        real_write = server._atomic_write_json
        modified = False

        def corrupt(path, record):
            nonlocal modified
            if path == self.primary and not modified:
                modified = True
                record = copy.deepcopy(record)
                record["config"]["roomControl"]["rooms"]["living"]["controls"][0].pop("accessCode")
            real_write(path, record)

        # The writer's returned object remains correct but the on-disk
        # candidate lacks the local PIN. It must not be accepted.
        with patch.object(server, "_atomic_write_json", side_effect=corrupt):
            result = self.sync(source)
        self.assertTrue(modified)
        self.assertFalse(result["ok"], result)
        self.assertIn("original configuration was restored", result["error"])
        self.assertEqual(server._panel_config_record_from_path(self.primary), before)
        self.assertEqual(server._panel_config_record_from_path(self.backup), before)

    def test_disk_verification_still_rejects_actual_layout_difference(self):
        before = self.save(sections([entry("living-control-1", "lock.front_door", "Door", **code("0421"))]))
        source = sections([entry("living-control-1", "lock.front_door", "New Label")])
        real_write = server._atomic_write_json
        modified = False

        def corrupt(path, record):
            nonlocal modified
            if path == self.primary and not modified:
                modified = True
                record = copy.deepcopy(record)
                record["config"]["roomControl"]["rooms"]["living"]["controls"][0]["name"] = "Incorrect"
            real_write(path, record)

        with patch.object(server, "_atomic_write_json", side_effect=corrupt):
            result = self.sync(source)
        self.assertFalse(result["ok"], result)
        self.assertIn("original configuration was restored", result["error"])
        self.assertEqual(server._panel_config_record_from_path(self.primary), before)
        self.assertEqual(server._panel_config_record_from_path(self.backup), before)


if __name__ == "__main__":
    unittest.main()
