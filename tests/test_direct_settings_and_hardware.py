"""Regression coverage for immediate list navigation and hardware status."""
import copy
import os
import sys
import time
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
import main as m
import server
from device_lockout import ALEXA_KEY, DEVICE_KEY, save_records
from hardware_info import HardwareInformationDialog
from PyQt5.QtCore import QTimer, QEvent, QCoreApplication
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QPushButton, QLabel


class DirectNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.api = Mock()
        self.state = m.AppState(self.api)
        self.state.config = {"custom":{"untouched":True},"integrations":{"homeAssistant":{
            ALEXA_KEY:[{"entityId":"switch.office_alexa","name":"Office Alexa"}],
            DEVICE_KEY:[{"entityId":"light.office","name":"Office Light","lockedState":"off"}],
            "alexaLockoutSchemaVersion":2,
        }}}
        self.state.thermostat = server._merge_thermostat_state({
            "people":[{"entityId":"person.david","name":"David"}],
            "autoAwayPeople":[{"entityId":"person.someone","name":"Someone"}],
        })
        self.patches = [
            patch.object(m.SettingsDialog,"refresh_source_temp_sensors",lambda *a,**k:None),
            patch.object(m,"fit_dialog_to_available_screen",lambda dlg,margin=0:dlg.resize(1280,800)),
            patch.object(m.DeviceLockoutSelectionDialog,"load_entities",lambda *_:None),
            patch.object(m.PeopleSelectionDialog,"load_people",lambda *_:None),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.dialog = m.SettingsDialog(self.state)
        self.dialog.resize(1280,800)
        self.dialog.show()
        self.app.processEvents()
        self.errors = []
        self.addCleanup(self.cleanup_dialog)

    def cleanup_dialog(self):
        self.dialog.source_temp_refresh_timer.stop()
        self.dialog._settings_save_timer.stop()
        self.dialog.hide()
        self.dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
        self.app.processEvents()

    def visible_button(self, parent, name):
        buttons = [b for b in parent.findChildren(QPushButton) if b.isVisible() and b.window() is parent and
                   (b.objectName() == name or b.text() == name)]
        self.assertEqual(len(buttons),1,name)
        return buttons[0]

    def run_category(self, group, callback):
        def invoke():
            try:
                category=self.dialog._active_section_dialog
                self.assertEqual(category.objectName(),"settings-category:"+group)
                callback(category)
                category.reject()
            except BaseException as exc:
                self.errors.append(exc)
                for d in self.app.topLevelWidgets():
                    if isinstance(d,QDialog) and d is not self.dialog:
                        d.reject()
        QTimer.singleShot(20,invoke)
        self.visible_button(self.dialog,"settings-section:category:"+group).click()
        if self.errors:
            raise self.errors[0]

    def test_equal_widths_all_categories_and_main(self):
        def equal(parent):
            self.app.processEvents()
            buttons=[b for b in parent.findChildren(QPushButton) if b.isVisible() and b.window() is parent and b.objectName().startswith("settings-section:")]
            self.assertGreaterEqual(len(buttons),3)
            widths=[b.width() for b in buttons]
            self.assertLessEqual(max(widths)-min(widths),1,widths)
            self.assertEqual(len({b.height() for b in buttons}),1)
        equal(self.dialog)
        for group in m.SETTINGS_GROUPS:
            self.run_category(group,equal)

    def test_photo_gallery_settings_row_and_selector(self):
        from PyQt5.QtCore import QPoint
        panel=next(e["panel"] for e in self.dialog._section_entries if e["title"]=="Photo Frame")
        errors=[]
        def inspect():
            try:
                dialog=self.dialog._active_section_dialog
                checks=[self.dialog.photo_frame_enabled,self.dialog.photo_frame_auto_sleep,
                        self.dialog.photo_frame_shuffle,self.dialog.photo_frame_sync]
                points=[w.mapToGlobal(QPoint(0,0)) for w in checks]
                self.assertEqual(len({p.y() for p in points}),1)
                self.assertEqual(sorted(p.x() for p in points),[p.x() for p in points])
                for a,b in zip(checks,checks[1:]):
                    self.assertLess(a.mapToGlobal(QPoint(a.width()-1,0)).x(),b.mapToGlobal(QPoint(0,0)).x())
                self.assertTrue(self.dialog.photo_frame_network_share.isVisible())
                self.dialog.photo_frame_gallery.setValue(1)
                self.assertEqual(self.dialog.photo_frame_gallery.value(),1)
                dialog.accept()
            except BaseException as e:
                errors.append(e)
                self.dialog._active_section_dialog.reject()
        with patch.object(self.dialog,"refresh_photo_frame_status"):
            QTimer.singleShot(30,inspect)
            self.dialog.open_section_dialog("Photo Frame",panel)
        if errors:
            raise errors[0]

    def test_direct_cancel_returns_to_category_and_writes_nothing(self):
        before=copy.deepcopy(self.state.config)
        for title, cls in (("Device Lockout",m.DeviceLockoutSelectionDialog),("Person Tracking",m.PeopleSelectionDialog)):
            def category(cat):
                self.visible_button(cat,"settings-section:"+title).click()
                picker=self.dialog._active_section_dialog
                self.assertIsInstance(picker,cls)
                self.assertIs(picker.parent(),cat)
                self.assertTrue(picker.isVisible())
                self.assertTrue(picker.buttons)
                self.assertFalse(any(b.text() in {"Choose Devices","Choose Tracking"} and b.isVisible()
                                     for b in picker.findChildren(QPushButton)))
                started=time.monotonic()
                self.visible_button(picker,"Cancel").click()
                self.assertLess(time.monotonic()-started,0.4)
                self.assertIs(self.dialog._active_section_dialog,cat)
                self.assertTrue(cat.isVisible())
            self.run_category("home_assistant",category)
        self.assertEqual(self.state.config,before)
        self.assertEqual(self.api.mock_calls,[])

    def test_save_returns_immediately_and_commits_after_confirmation(self):
        entered=threading.Event()
        allow=threading.Event()
        original=copy.deepcopy(self.state.config)
        def post(path,payload,**kwargs):
            self.assertEqual(path,"/api/settings/feature-config")
            entered.set()
            if not allow.wait(2):
                raise RuntimeError("test timed out")
            actual=copy.deepcopy(original)
            save_records(actual["integrations"]["homeAssistant"],payload["deviceLockout"])
            return {"ok":True,"config":actual}
        self.api.post.side_effect=post
        def category(cat):
            self.visible_button(cat,"settings-section:Device Lockout").click()
            picker=self.dialog._active_section_dialog
            picker.state_buttons[("light.office","on")].click()
            started=time.monotonic()
            self.visible_button(picker,"Save Selected").click()
            self.assertLess(time.monotonic()-started,0.4)
            self.assertIs(self.dialog._active_section_dialog,cat)
            self.assertTrue(entered.wait(0.4))
            self.assertEqual(self.state.config,original)
            self.assertFalse(self.visible_button(cat,"settings-section:Device Lockout").isEnabled())
            self.assertIn("Saving",cat.findChild(QLabel,"settings-selection-status").text())
            allow.set()
            for _ in range(50):
                QTest.qWait(10)
                if self.dialog._settings_write_jobs==0:
                    break
            self.assertEqual(self.dialog._settings_write_jobs,0)
            self.assertEqual(self.state.ha()[DEVICE_KEY][0]["lockedState"],"on")
            self.assertTrue(self.state.config["custom"]["untouched"])
            self.assertIn("saved",cat.findChild(QLabel,"settings-selection-status").text())
        self.run_category("home_assistant",category)

    def test_person_tracking_only_updates_display_people(self):
        before=copy.deepcopy(self.state.thermostat)
        def response(changes):
            self.assertEqual(set(changes),{"people"})
            record=copy.deepcopy(before)
            record.update(changes)
            return {"thermostat":record}
        self.api.thermostat_update.side_effect=response
        def category(cat):
            self.visible_button(cat,"settings-section:Person Tracking").click()
            picker=self.dialog._active_section_dialog
            picker._handle_people_loaded({"entities":[{"entityId":"person.other","name":"Other"}]})
            picker.buttons["person.other"].click()
            self.visible_button(picker,"Save Selected").click()
            self.assertIs(self.dialog._active_section_dialog,cat)
            for _ in range(40):
                QTest.qWait(10)
                if self.dialog._settings_write_jobs==0:
                    break
            self.assertCountEqual([p["entityId"] for p in self.state.thermostat["people"]],["person.david","person.other"])
            self.assertEqual(self.state.thermostat["autoAwayPeople"],before["autoAwayPeople"])
            self.api.thermostat_update.assert_called_once()
        self.run_category("home_assistant",category)

    def test_large_device_catalog_is_bounded_and_searches_all_records(self):
        dlg=m.DeviceLockoutSelectionDialog(self.state,[])
        try:
            dlg.show()
            devices=[{"entityId":f"light.item_{i:04}","name":f"Item {i:04}"} for i in range(1200)]
            dlg._handle_loaded({"entities":devices})
            self.assertEqual(len(dlg.buttons),m.PICKER_PAGE_SIZE)
            dlg._page_next.click()
            self.assertNotIn("light.item_0000",dlg.buttons)
            dlg.search.setText("1199")
            self.assertEqual(set(dlg.buttons),{"light.item_1199"})
            dlg.buttons["light.item_1199"].click()
            dlg.search.clear()
            self.assertIn("light.item_1199",dlg.selected_ids())
            self.assertEqual(len(dlg.buttons),m.PICKER_PAGE_SIZE)
            dlg.reject()
            dlg._handle_loaded({"error":"offline","entities":[]})
            self.assertTrue(dlg._picker_closed)
        finally:
            dlg.deleteLater()
            self.app.processEvents()

    def test_hardware_immediate_open_back_and_partial_failure(self):
        self.api.get.side_effect=lambda route,**k: {"ok":True,"version":"17.28","thermostatName":"Office","address":"192.168.1.10"} if route.endswith("/info") else {"ok":True,"gpio":{"available":True},"relays":{"heat":{"on":True,"gpio":22}}}
        self.assertFalse(any(b.text()=="History" for b in self.dialog.findChildren(QPushButton)))
        self.dialog.show_hardware()
        dlg=self.dialog._active_section_dialog
        self.assertIsInstance(dlg,HardwareInformationDialog)
        self.assertTrue(dlg.isVisible())
        for _ in range(40):
            QTest.qWait(10)
            if not dlg.loading:
                break
        self.assertEqual(dlg.value_labels["version"].text(),"17.28")
        self.assertEqual(dlg.value_labels["heat"].text(),"ON")
        self.assertEqual(dlg.value_labels["cool"].text(),"Unavailable")
        dlg.set_result({"info":{"version":"17.28"},"hardwareError":"offline"})
        self.assertIn("stale",dlg.status.text())
        self.visible_button(dlg,"Back").click()
        self.assertIsNone(self.dialog._active_section_dialog)


if __name__=="__main__":
    unittest.main()
