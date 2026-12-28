"""Headless checks of the native Comfort Setup navigation and save contract."""
import copy
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
try:
    from PyQt5.QtCore import QTimer, Qt, QCoreApplication, QEvent
    from PyQt5.QtTest import QTest
    from PyQt5.QtGui import QFont
    from PyQt5.QtWidgets import QApplication, QDialog, QLabel, QPushButton
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt5 is required")
class ComfortSetupNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import main
        import server
        import settings_help
        cls.native = main
        cls.server = server
        cls.catalog = settings_help
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setFont(main.font(10, QFont.Bold))

    def setUp(self):
        native = self.native
        self.api = Mock()
        self.state = native.AppState(self.api)
        self.state.config = {
            "display": {"theme": "original", "brightnessNormalPercent": 72, "unknownDisplayKey": "preserve"},
            "security": {"settingsCode": "0123"},
            "alarm": {"disarmCode": "9876"},
            "integrations": {"homeAssistant": {"otherIntegrationKey": {"keep": True}}},
            "custom": {"unrelated": {"value": [1, 2, 3]}},
        }
        self.state.thermostat = self.server._merge_thermostat_state({
            "awayHeat": 58, "awayCool": 80, "manualChangeoverLockoutMinutes": 15,
            "autoChangeoverLockoutMinutes": 180, "temperatureDifferential": 2,
            "heatMinimumRuntimeMinutes": 4, "coolMinimumRuntimeMinutes": 5,
            "limits": {"heat": {"min": 61, "max": 78}, "cool": {"min": 66, "max": 81}},
        })
        self.patches = [
            patch.object(native.SettingsDialog, "refresh_source_temp_sensors", lambda *_args, **_kw: None),
            patch.object(native, "fit_dialog_to_available_screen", lambda dialog, margin=0: dialog.resize(1280 - margin*2, 800 - margin*2)),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.dialog = native.SettingsDialog(self.state)
        self.dialog.resize(1280, 800)
        self.dialog.show()
        self.app.processEvents()
        QTest.qWait(150)  # consume initial deferred callbacks before restoring mocks
        self.addCleanup(self.cleanup_dialog)
        self.errors = []

    def cleanup_dialog(self):
        self.dialog.source_temp_refresh_timer.stop()
        self.dialog._settings_save_timer.stop()
        self.dialog.hide()
        self.dialog.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.processEvents()

    def button(self, parent, name):
        candidates = [b for b in parent.findChildren(QPushButton, name) if b.isVisible()]
        self.assertEqual(len(candidates), 1, name)
        return candidates[0]

    def schedule(self, func):
        # Qt signal callbacks must not raise out of the Qt event loop.
        def safe():
            try:
                func()
            except BaseException as exc:
                self.errors.append(exc)
                for w in reversed(self.app.topLevelWidgets()):
                    if isinstance(w, QDialog) and w is not self.dialog:
                        w.reject()
        QTimer.singleShot(30, safe)

    def check_errors(self):
        if self.errors:
            raise self.errors[0]

    def test_menu_has_six_entries_and_every_original_section_is_reachable(self):
        visible = {b.accessibleName() for b in self.dialog.findChildren(QPushButton)
                   if b.isVisible() and b.objectName().startswith("settings-section:")}
        self.assertEqual(visible, {"Thermostat Settings", "Screen Settings", "Home Assistant", "Features", "Sync", "Audio Settings"})
        entries = [entry["title"] for entry in self.dialog._section_entries]
        grouped = [entry for _, _, section_ids in self.catalog.GROUPS.values() for entry in section_ids]
        flattened = grouped + ["Sync", "Audio Settings"]
        self.assertEqual(len(flattened), len(set(flattened)))
        self.assertCountEqual(entries, flattened)
        for entry in entries:
            self.assertTrue(self.catalog.help_content(entry)[1])

    def test_camera_save_button_is_fixed_above_scroll_in_features(self):
        from PyQt5.QtWidgets import QScrollArea
        owner = self.dialog
        editor = owner.camera_settings_editor
        self.api.get_config_record.return_value = {"ok": True, "exists": True, "config": {"camera": {}}}
        panel = next(e["panel"] for e in owner._section_entries if e["title"] == "Camera")

        def detail():
            leaf = owner._active_section_dialog
            self.assertEqual(leaf.objectName(), "settings-detail:Camera")
            self.assertIs(editor.top_bar.parent(), leaf)
            scroll = leaf.findChild(QScrollArea)
            self.assertLess(editor.top_bar.geometry().bottom(), scroll.geometry().top())
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            self.assertTrue(editor.save.isVisible())
            leaf.accept()

        self.schedule(detail)
        owner.open_section_dialog("Camera", panel)
        self.check_errors()
        self.assertIs(editor.top_bar.parent(), editor)

    def test_camera_tab_matches_features_camera_layout_and_dark_background(self):
        from PyQt5.QtCore import QPoint
        from PyQt5.QtWidgets import QScrollArea, QComboBox, QFrame
        from camera_settings import CameraSettingsDialog
        from test_camera import config

        owner = self.dialog
        self.api.get_config_record.return_value = {
            "ok": True, "exists": True, "config": {"camera": config(7)}}
        feature_panel = next(e["panel"] for e in owner._section_entries if e["title"] == "Camera")
        captured = {}

        def view(dialog, editor, scroll):
            for _ in range(60):
                QTest.qWait(10)
                if editor.loaded:
                    break
            self.assertTrue(editor.loaded)
            self.app.processEvents()
            self.assertEqual(dialog.windowTitle(), "Camera")
            self.assertTrue(dialog.findChild(QPushButton, "settings-info:Camera").isVisible())
            self.assertIsInstance(scroll.widget(), QFrame)
            self.assertTrue(editor.enabled.isVisible())
            self.assertTrue(editor.choose_cameras.isVisible())
            self.assertEqual(len(editor.camera_order.findChildren(QComboBox)), 7)
            self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
            self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
            self.assertTrue(dialog.rect().contains(scroll.geometry()))
            # Read an unoccupied pixel beside the camera list's text from the
            # rendered dialog, not just the stylesheet. A white palette leak
            # makes the light camera names unreadable here.
            location = editor.camera_list.mapTo(
                dialog, QPoint(editor.camera_list.width() - 8, editor.camera_list.height() // 2))
            self.assertTrue(scroll.geometry().contains(location))
            pixel = dialog.grab().toImage().pixelColor(location)
            self.assertLess(max(pixel.red(), pixel.green(), pixel.blue()), 90)
            return (dialog.size(), dialog.styleSheet(), scroll.geometry(),
                    scroll.widget().styleSheet(), editor.enabled.geometry(),
                    editor.camera_list.geometry())

        def feature():
            leaf = owner._active_section_dialog
            captured["features"] = view(leaf, owner.camera_settings_editor,
                                        leaf.findChild(QScrollArea))
            leaf.accept()

        self.schedule(feature)
        owner.open_section_dialog("Camera", feature_panel)
        self.check_errors()

        direct = CameraSettingsDialog(self.state, owner)
        try:
            direct.show()
            self.assertEqual(view(direct, direct.editor, direct.scroll), captured["features"])
            self.assertTrue(direct.editor.save.isVisible())
            direct.scroll.verticalScrollBar().setValue(direct.scroll.verticalScrollBar().maximum())
            self.assertTrue(direct.editor.save.isVisible())
        finally:
            direct.close()
            direct.deleteLater()

    def test_nested_back_and_help_keep_widget_values_and_do_not_write(self):
        owner = self.dialog
        control = owner.value_control_widgets["manualChangeoverLockoutMinutes"]
        original = copy.deepcopy(owner.build_settings_changes())
        baseline_config = copy.deepcopy(self.state.config)
        original_panel = next(e["panel"] for e in owner._section_entries if e["title"] == "Changeover / Fan")

        def category():
            cat = owner._active_section_dialog
            self.assertEqual(cat.objectName(), "settings-category:thermostat")
            self.assertTrue(cat.isVisible())

            def detail():
                leaf = owner._active_section_dialog
                self.assertEqual(leaf.objectName(), "settings-detail:Changeover / Fan")
                self.assertIs(leaf.parent(), cat)
                self.assertTrue(original_panel.isVisible())

                def help_popup():
                    help_dlg = self.app.activeModalWidget()
                    self.assertEqual(help_dlg.objectName(), "settings-info-dialog")
                    self.assertIn("Manual changeover delay", help_dlg.windowTitle())
                    self.assertTrue(any("protection time" in lab.text() for lab in help_dlg.findChildren(QLabel)))
                    help_dlg.accept()

                self.schedule(help_popup)
                self.button(leaf, "settings-info:manualChangeoverLockoutMinutes").click()
                self.check_errors()
                self.assertEqual(owner.build_settings_changes(), original)
                self.assertEqual(self.state.config, baseline_config)
                control["plus"].click()
                self.assertEqual(owner.val_number("manualChangeoverLockoutMinutes"), 16)
                leaf.reject()

            self.schedule(detail)
            self.button(cat, "settings-section:Changeover / Fan").click()
            self.check_errors()
            self.assertIs(owner._active_section_dialog, cat)
            self.assertTrue(cat.isVisible())
            self.assertIs(original_panel.parent(), owner._section_storage)
            self.assertFalse(original_panel.isVisible())

            def reopen():
                leaf = owner._active_section_dialog
                self.assertEqual(owner.val_number("manualChangeoverLockoutMinutes"), 16)
                self.assertTrue(original_panel.isVisible())
                leaf.accept()

            self.schedule(reopen)
            self.button(cat, "settings-section:Changeover / Fan").click()
            self.check_errors()
            cat.reject()

        self.schedule(category)
        self.button(owner, "settings-section:category:thermostat").click()
        self.check_errors()
        self.assertIsNone(owner._active_section_dialog)
        changed = owner.build_settings_changes()
        expected = copy.deepcopy(original)
        expected["manualChangeoverLockoutMinutes"] = 16
        self.assertEqual(changed, expected)
        self.assertEqual(self.state.config, baseline_config)
        self.assertEqual(self.api.mock_calls, [])

    def test_screen_category_preserves_name_codes_display_and_existing_json_keys(self):
        owner = self.dialog
        before = copy.deepcopy(self.state.config)

        def category():
            cat = owner._active_section_dialog
            self.assertEqual(cat.objectName(), "settings-category:screen")
            for section in ("Screen Settings", "Security Codes", "Thermostat Unit"):
                def leaf(section=section):
                    detail = owner._active_section_dialog
                    self.assertEqual(detail.objectName(), "settings-detail:" + section)
                    if section == "Security Codes":
                        self.assertTrue(owner.security_code_field.isVisible())
                        self.assertTrue(owner.settings_code_field.isVisible())
                        self.assertNotIn("9876", owner.security_code_field.text())
                        self.assertNotIn("0123", owner.settings_code_field.text())
                    elif section == "Thermostat Unit":
                        self.assertTrue(owner.thermostat_name_label.isVisible())
                    else:
                        self.assertTrue(owner.screen_theme_combo.isVisible())
                        self.assertEqual(owner.screen_theme_combo.currentText(), "Original")
                    detail.accept()
                self.schedule(leaf)
                self.button(cat, "settings-section:" + section).click()
                self.check_errors()
                self.assertIs(owner._active_section_dialog, cat)
            cat.reject()

        self.schedule(category)
        self.button(owner, "settings-section:category:screen").click()
        self.check_errors()
        self.assertEqual(self.state.config, before)
        self.assertEqual(self.api.mock_calls, [])
        payload = owner.build_settings_changes()
        self.assertEqual(payload["awayHeat"], 58)
        self.assertEqual(payload["autoChangeoverLockoutMinutes"], 180)
        self.assertEqual(payload["temperatureDifferential"], 2)
        self.assertEqual(payload["heatMinimumRuntimeMinutes"], 4)
        self.assertEqual(payload["coolMinimumRuntimeMinutes"], 5)
        self.assertEqual(payload["limits"]["heat"], {"min": 61, "max": 78})
        self.assertEqual(payload["limits"]["cool"], {"min": 66, "max": 81})
        self.assertEqual(self.state.config["custom"]["unrelated"]["value"], [1, 2, 3])


if __name__ == "__main__":
    unittest.main()
