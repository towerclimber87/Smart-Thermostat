"""Page-aware header, fullscreen configure action, and shared Camera editor."""
import copy
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest, QSignalSpy
from PyQt5.QtWidgets import QApplication, QWidget, QDialog, QScrollArea
import main
import camera_config as cc
from camera_settings import CameraSettingsDialog
from camera_view import CameraScreen
from test_camera import config, entry


class PageConfigurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_header_shows_update_only_on_thermostat_and_switches_icon(self):
        header = main.Header()
        self.addCleanup(header.close)
        header.resize(1280, 102)
        header.show()
        header.clock.stop()
        for page in ("Thermostat", "Blinds", "Audio", "Lights", "Room", "House", "Camera", "Thermostat"):
            header.set_page(page)
            self.app.processEvents()
            self.assertEqual(header.info.isHidden(), page != "Thermostat")
            self.assertEqual(header.gear.value, "settings" if page == "Thermostat" else "page-config")
            self.assertIn(page, header.gear.accessibleName())
            self.assertFalse(header.gear.grab().isNull())
        header.set_locked(True)
        self.assertFalse(header.gear.isEnabled())

    def test_fullscreen_manual_camera_has_config_control_but_trigger_does_not(self):
        page = CameraScreen(main.AppState(Mock()))
        self.addCleanup(page.close)
        page.guard = lambda: False  # no HA snapshot traffic
        page.resize(1280, 800)
        page.show()
        page.sync({"camera": config(1)})
        self.app.processEvents()
        self.assertTrue(page.full_screen_active())
        self.assertTrue(page.full_config.isVisible())
        self.assertTrue(page.rect().contains(page.full_config.geometry()))
        spy = QSignalSpy(page.requestConfigure)
        QTest.mouseClick(page.full_config, Qt.LeftButton)
        self.assertEqual(len(spy), 1)
        page.set_temporary(True)
        self.assertTrue(page.full_config.isHidden())
        page.set_temporary(False)
        self.assertTrue(page.full_config.isVisible())
        page.sync({"camera": config(3)})
        self.assertTrue(page.full_config.isHidden())

    def test_direct_camera_dialog_loads_saves_and_keeps_button_top(self):
        class API:
            def __init__(self):
                self.saved = config(7)
            def get_config_record(self, **kwargs):
                return {"ok": True, "exists": True, "config": {"camera": copy.deepcopy(self.saved)}}
            def post(self, path, payload, **kw):
                self.saved = copy.deepcopy(payload["camera"])
                return {"ok": True}
        state = main.AppState(API())
        dlg = CameraSettingsDialog(state)
        dlg.show()
        self.addCleanup(dlg.close)
        for _ in range(60):
            QTest.qWait(10)
            if dlg.editor.loaded:
                break
        self.assertTrue(dlg.editor.loaded)
        self.assertIs(dlg.editor.top_bar.parent(), dlg)
        self.assertLess(dlg.editor.top_bar.geometry().bottom(), dlg.scroll.geometry().top())
        dlg.scroll.verticalScrollBar().setValue(dlg.scroll.verticalScrollBar().maximum())
        self.assertTrue(dlg.editor.save.isVisible())
        dlg.editor.move_camera("cameras", entry(0)["entityId"], 5)
        dlg.editor.save.click()
        for _ in range(60):
            QTest.qWait(10)
            if not dlg.editor.saving:
                break
        self.assertIn("saved and verified", dlg.editor.status.text())
        self.assertEqual(state.config["camera"], state.api.saved)
        self.assertEqual(state.api.saved["cameras"][5]["entityId"], entry(0)["entityId"])

    def test_thermal_protection_can_dismiss_camera_dialog_during_save(self):
        parent = QWidget()
        self.addCleanup(parent.close)
        parent._thermal_protection_active = False
        dlg = CameraSettingsDialog(main.AppState(Mock()), parent)
        self.addCleanup(dlg.deleteLater)
        dlg.show()
        dlg._settings_write_jobs = 1
        dlg.reject()
        self.assertTrue(dlg.isVisible())
        parent._thermal_protection_active = True
        dlg.close()
        self.assertFalse(dlg.isVisible())

    def test_camera_gear_routes_to_camera_dialog_not_global_settings(self):
        win = SimpleNamespace(navigation_locked=False, current_name="Camera", s=Mock(),
                              prompt_settings_code=Mock(return_value=True), reload_all=Mock(),
                              flush_deferred_interaction_sync=lambda: None)
        # A real QDialog class is needed by the isinstance checks. Patch its
        # initializer/exec instead of opening a modal inside the test.
        with patch.object(main.CameraSettingsDialog, "__init__", lambda obj, state, parent: QDialog.__init__(obj)), \
             patch.object(main.CameraSettingsDialog, "exec_", return_value=QDialog.Rejected) as opened, \
             patch.object(main.SettingsDialog, "__init__", side_effect=AssertionError("global settings opened")):
            main.MainWindow.show_settings(win)
        win.prompt_settings_code.assert_called_once()
        opened.assert_called_once()
        win.reload_all.assert_called_once()

    def test_native_settings_pin_edit_uses_explicit_change_endpoint(self):
        # No whole-panel snapshot, and the alarm code is not sent.
        state = SimpleNamespace(config={"security": {"settingsCode": "0123"}, "alarm": {"disarmCode": "4321"}}, api=Mock())
        state.api.post.return_value = {"ok": True, "changed": True, "config": {"security": {"settingsCode": "4567"},
                                      "alarm": {"disarmCode": "4321"}}, "peers": []}
        dlg = SimpleNamespace(s=state, _settings_write_jobs=0, saved=Mock())
        dlg.run_settings_write = lambda name, worker, done, failed: done(worker())
        with patch.object(main.CodeKeypadDialog, "get_code", side_effect=["4567", "4567"]), \
             patch.object(main.QMessageBox, "information"):
            main.SettingsDialog.edit_settings_code(dlg)
        state.api.post.assert_called_once_with(main.settings_pin_sync.LOCAL_PATH, {"previousPin": "0123", "newPin": "4567"}, timeout=55.0)
        self.assertEqual(state.config["alarm"]["disarmCode"], "4321")
        dlg.saved.emit.assert_called_once()
