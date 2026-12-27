"""Page-isolated Excel configuration, validation and protected Room codes."""
import base64
import copy
import io
import json
import unittest
from unittest.mock import patch

import excel_config as excel
import server

try:
    import openpyxl
except ImportError:
    openpyxl = None


def fixture():
    return {
        "security": {"settingsCode": "9876"},
        "integrations": {"homeAssistant": {"url": "http://ha.local", "token": "private-token"}},
        "blinds": {"room": "living", "extra": True, "rooms": {
            "living": {"label": "Living", "blinds": [
                {"id": "blind-a", "name": "East", "haEntityId": "cover.east", "position": 54, "custom": 1},
                {"id": "blind-b", "name": "West", "haEntityId": "cover.west", "position": 25}]},
            "office": {"label": "Office", "blinds": []}}},
        "lights": {"room": "living", "rooms": {"living": {"label": "Living", "lights": [
            {"id": "light-a", "name": "Lamp", "haEntityId": "light.lamp", "brightness": 20}]}}},
        "roomControl": {"room": "living", "rooms": {"living": {"label": "Living", "controls": [
            {"id": "control-a", "name": "Door", "haEntityId": "lock.door", "domain": "lock",
             "accessCode": "0429", "codeRequiredStates": {"lock": False, "unlock": True}, "codePolicyRevision": 7},
            {"id": "control-b", "name": "Fan", "haEntityId": "switch.fan", "domain": "switch"}]}}},
        "thermostat": {"target": 70},
    }


def lookup(eid):
    return {"entityId": eid, "name": eid, "state": "off"} if eid in {
        "cover.den", "light.den", "lock.den", "switch.fan"} else None


@unittest.skipIf(openpyxl is None, "python3-openpyxl not installed")
class ExcelTests(unittest.TestCase):
    def setUp(self):
        self.config = fixture()
        self.serial = "panel-a"

    def book(self, page):
        return openpyxl.load_workbook(io.BytesIO(excel.export_workbook(self.config, page, self.serial)))

    def save(self, wb):
        stream = io.BytesIO()
        wb.save(stream)
        wb.close()
        return stream.getvalue()

    def plan(self, page, wb, config=None):
        base, rows = excel.parse_workbook(self.save(wb), page, self.serial)
        return excel.plan_import(config or self.config, page, base, rows, lookup)

    def test_roundtrip_all_pages_preserves_every_existing_field(self):
        for page, (key, *_rest) in excel.PROFILES.items():
            with self.subTest(page=page):
                book = self.book(page)
                self.assertEqual(book["_IHA"].sheet_state, "veryHidden")
                self.assertEqual(book[page]["B7"].alignment.indent, 1)
                section, preview = self.plan(page, book)
                self.assertEqual(section, self.config[key])
                self.assertFalse(preview["changed"])

    def test_room_workbook_does_not_expose_credentials_and_has_dropdowns(self):
        wb = self.book("Room")
        data = [c.value for ws in wb for row in ws for c in row if c.value is not None]
        self.assertNotIn("0429", data)
        self.assertNotIn("9876", data)
        self.assertNotIn("private-token", data)
        self.assertEqual(wb["Room"]["F7"].value, "Configured")
        self.assertEqual(wb["Room"]["G7"].value, "Keep")
        self.assertEqual(wb["Room"]["I7"].value, "Unlock")
        self.assertTrue(any("G6:G705" in str(dv.sqref) for dv in wb["Room"].data_validations.dataValidation))
        wb.close()

    def test_blinds_add_delete_rooms_and_entries(self):
        wb = self.book("Blinds"); ws = wb["Blinds"]
        ws.delete_rows(8, 2)  # West and empty Office
        ws.append(["Den"])
        ws.append([None, "Den Blind", "cover.den"])
        section, preview = self.plan("Blinds", wb)
        self.assertEqual(set(section["rooms"]), {"living", "den"})
        self.assertEqual(section["rooms"]["living"]["blinds"][0], self.config["blinds"]["rooms"]["living"]["blinds"][0])
        self.assertEqual(section["rooms"]["den"]["blinds"][0]["haEntityId"], "cover.den")
        self.assertTrue(section["extra"])
        self.assertEqual(preview["counts"]["entriesRemoved"], 1)
        self.assertEqual(preview["counts"]["roomsRemoved"], 1)

    def test_lights_add_room_and_switch(self):
        wb = self.book("Lights"); ws = wb["Lights"]
        ws.append(["Den"]); ws.append([None, "Fan", "switch.fan"])
        section, preview = self.plan("Lights", wb)
        self.assertFalse(section["rooms"]["den"]["lights"][0]["brightnessSupported"])
        self.assertEqual(preview["counts"]["roomsAdded"], 1)

    def test_room_set_new_code_preserve_leading_zero_and_clear_old(self):
        wb = self.book("Room"); ws = wb["Room"]
        ws["G7"] = "Clear"; ws["I7"] = None
        ws.append(["Den"]); ws.append([None, "Den Door", "lock.den", None, None, None, "Set", "0012", "Unlock"])
        section, preview = self.plan("Room", wb)
        self.assertEqual(section["rooms"]["living"]["controls"][0]["accessCode"], "")
        den = section["rooms"]["den"]["controls"][0]
        self.assertEqual(den["accessCode"], "0012")
        self.assertTrue(den["codeRequiredStates"]["unlock"])
        self.assertGreater(den["codePolicyRevision"], 7)
        self.assertNotIn("0012", json.dumps(preview))
        self.assertEqual(preview["counts"]["codePoliciesChanged"], 2)

    def test_wrong_panel_page_stale_and_malformed_metadata(self):
        raw = self.save(self.book("Blinds"))
        for page, serial in [("Room", self.serial), ("Blinds", "other-panel")]:
            with self.assertRaises(excel.WorkbookError):
                excel.parse_workbook(raw, page, serial)
        latest = copy.deepcopy(self.config)
        latest["blinds"]["rooms"]["living"]["label"] = "Changed elsewhere"
        base, rows = excel.parse_workbook(raw, "Blinds", self.serial)
        with self.assertRaisesRegex(excel.WorkbookError, "changed after download"):
            excel.plan_import(latest, "Blinds", base, rows, lookup)
        latest = copy.deepcopy(self.config)
        latest["blinds"]["rooms"]["living"]["blinds"][0]["position"] = 99
        section, preview = excel.plan_import(latest, "Blinds", base, rows, lookup)
        self.assertFalse(preview["changed"])
        self.assertEqual(section["rooms"]["living"]["blinds"][0]["position"], 99)

    def test_invalid_entities_refs_and_formula(self):
        for cell, value, msg in [
            ("C7", "light.den", "unsupported"), ("C7", "cover.missing", "not found"),
            ("E8", "R1-E1", "duplicate"), ("B7", "=1+1", "formulas"),
            ("A9", "Living", "duplicate room"), ("B7", "<b>New</b>", "plain text")
        ]:
            with self.subTest(cell=cell, value=value):
                wb = self.book("Blinds"); wb["Blinds"][cell] = value
                with self.assertRaisesRegex(excel.WorkbookError, msg):
                    self.plan("Blinds", wb)

    def test_malformed_code_and_invalid_action(self):
        for code, action, msg in [("abc", "Unlock", "four digits"), ("1234", "On", "not supported"),
                                  ("1234", None, "at least one")]:
            wb = self.book("Room"); ws = wb["Room"]
            ws["G7"]="Set"; ws["H7"]=code; ws["I7"]=action
            with self.assertRaisesRegex(excel.WorkbookError, msg):
                self.plan("Room", wb)

    def test_cannot_reassign_protected_room_entry_with_keep(self):
        wb=self.book("Room");wb["Room"]["C7"]="lock.den"
        with self.assertRaisesRegex(excel.WorkbookError, "choose Set or Clear"):
            self.plan("Room",wb)

    def test_deleting_only_room_heading_leaves_orphan_and_is_rejected(self):
        wb=self.book("Blinds");wb["Blinds"].delete_rows(6)
        with self.assertRaisesRegex(excel.WorkbookError, "beneath a room"):
            self.plan("Blinds",wb)

    def test_upload_preview_then_apply_and_malformed_never_writes(self):
        from test_web_mirror import handler
        wb=self.book("Blinds");wb["Blinds"]["B7"]="Renamed"
        raw=self.save(wb)
        payload={"section":"Blinds","code":"9876","workbook":base64.b64encode(raw).decode()}
        with patch.object(server,"_mirror_authorized",return_value=True), \
             patch.object(server,"_stable_panel_serial",return_value=self.serial), \
             patch.object(server,"_verify_settings_pin",side_effect=lambda p:{"valid":p.get("code")=="9876"}), \
             patch.object(server,"_read_panel_config_record",return_value={"config":self.config}), \
             patch.object(server,"_write_panel_config_record") as write, \
             patch.object(server.web_mirror,"native_request",return_value=({"ok":True,"excelSection":"Blinds"},b"")) as bridge:
            h=handler("token",payload=payload)
            server._web_mirror_post(h,"/api/web-mirror/excel/preview")
            response=json.loads(h.wfile.getvalue())
            self.assertTrue(response["ok"],response)
            write.assert_not_called()
            h=handler("token",payload=payload)
            server._web_mirror_post(h,"/api/web-mirror/excel/apply")
            self.assertFalse(json.loads(h.wfile.getvalue())["ok"])
            write.assert_not_called()
            h=handler("token",payload={**payload,"previewToken":response["previewToken"]})
            server._web_mirror_post(h,"/api/web-mirror/excel/apply")
            result=json.loads(h.wfile.getvalue())
            self.assertTrue(result["ok"],result)
            self.assertTrue(result["panelReloadRequested"])
            candidate=write.call_args.args[0]
            for key in self.config:
                if key!="blinds":
                    self.assertEqual(candidate[key],self.config[key])
            self.assertEqual(candidate["blinds"]["rooms"]["living"]["blinds"][0]["name"],"Renamed")
            self.assertEqual([c.args[0]["op"] for c in bridge.call_args_list][-2:],["restore-begin","restore-finish"])
            write.reset_mock()
            for changes in ({"workbook":"invalid base64!"},{"code":"0000"},{"section":"Room"}):
                h=handler("token",payload={**payload,**changes})
                server._web_mirror_post(h,"/api/web-mirror/excel/preview")
                self.assertFalse(json.loads(h.wfile.getvalue())["ok"])
            write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
