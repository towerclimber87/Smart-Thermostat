"""Headless, hardware-free smoke tests for the native glass presentation.

Run on a machine with PyQt5: QT_QPA_PLATFORM=offscreen python3 -m unittest
discover -s tests -p test_glass_ui.py -v
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
try:
    from PyQt5.QtCore import QPoint, Qt, QTimer
    from PyQt5.QtGui import QFont
    from PyQt5.QtTest import QSignalSpy, QTest
    from PyQt5.QtWidgets import QApplication
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt5 is required for native UI tests")
class GlassUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import main as native
        import widgets
        cls.native, cls.widgets = native, widgets
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setFont(native.font(10, QFont.Bold))

    def show(self, widget, width, height):
        widget.resize(width, height)
        widget.show()
        self.app.processEvents()
        self.addCleanup(widget.close)
        return widget

    def test_navigation_clicks_and_lock(self):
        header = self.show(self.native.Header(), 1280, 102)
        header.clock.stop()
        spy = QSignalSpy(header.navChanged)
        for index, name in enumerate(("Blinds", "Audio", "Thermostat", "Lights", "Room")):
            button = header.nav.buttons[name]
            self.assertGreaterEqual(button.height(), 55)
            self.assertGreaterEqual(button.width(), 100)
            QTest.mouseClick(button, Qt.LeftButton)
            self.assertEqual(header.nav.active, name)
            self.assertEqual(spy[index][0], name)
            self.assertFalse(header.grab().isNull())
        header.set_page("Thermostat")
        header.set_locked(True, True)
        self.assertFalse(header.nav.buttons["Audio"].isEnabled())
        self.assertTrue(header.lock_button.isEnabled())
        QTest.mouseClick(header.nav.buttons["Audio"], Qt.LeftButton)
        self.assertEqual(len(spy), 5)
        self.assertEqual(header.nav.active, "Thermostat")
        header.set_locked(False)
        QTest.mouseClick(header.nav.buttons["Audio"], Qt.LeftButton)
        self.assertEqual(len(spy), 6)

    def test_update_icon_has_same_footprint_and_opens_existing_info_action(self):
        header = self.show(self.native.Header(), 1280, 102)
        header.clock.stop()
        spy = QSignalSpy(header.infoClicked)
        self.assertEqual((header.info.width(), header.info.height()), (44, 44))
        self.assertIn("firmware update", header.info.accessibleName())
        for original in (True, False):
            with patch.object(self.widgets, "original_theme", return_value=original):
                self.assertFalse(header.info.grab().isNull())
        QTest.mouseClick(header.info, Qt.LeftButton)
        self.assertEqual(len(spy), 1)

    def test_mode_arch_tracks_confirmed_state_and_preserves_touch(self):
        rail = self.widgets.GlassModeRail()
        buttons = [rail.add_mode(name.lower(), name, 94 if name == "Arriving" else 76)
                   for name in ("Off", "Cool", "Heat", "Away", "Arriving")]
        self.show(rail, 436, 44)
        # Active contour is drawn behind the real touch buttons, including the
        # first and last segments. The rail does not select a mode on its own.
        for button in buttons:
            before = rail.grab().toImage()
            button.setActive(True)
            self.app.processEvents()
            self.assertIs(rail.active_button(), button)
            self.assertNotEqual(rail.grab().toImage(), before)
            self.assertTrue(button.property("quietSelected"))
            button.setActive(False)
            self.app.processEvents()
        self.assertIsNone(rail.active_button())
        buttons[1].setActive(True)
        click = QSignalSpy(buttons[-1].clicked)
        QTest.mouseClick(buttons[-1], Qt.LeftButton)
        self.assertEqual(len(click), 1)
        self.assertIs(rail.active_button(), buttons[1])
        QTest.mousePress(buttons[-1], Qt.LeftButton, pos=QPoint(91, 18))
        QTest.mouseRelease(buttons[-1], Qt.LeftButton, pos=QPoint(97, 18))
        self.assertEqual(len(click), 2)
        buttons[-1].setEnabled(False)
        QTest.mouseClick(buttons[-1], Qt.LeftButton)
        self.assertEqual(len(click), 2)
        enabled_render = rail.grab().toImage()
        buttons[1].setEnabled(False)
        self.app.processEvents()
        self.assertNotEqual(rail.grab().toImage(), enabled_render)
        buttons[1].hide()
        self.app.processEvents()
        self.assertIsNone(rail.active_button())

    def test_glossy_dial_mode_colors_and_drag(self):
        dial = self.show(self.widgets.ThermostatDial(), 420, 420)
        limits = {"cool": {"min": 60, "max": 80}, "heat": {"min": 55, "max": 75}}
        dial.setData(68, 72, "cool", "cool", limits)
        cool = dial.grab().toImage().pixelColor(211, 142)
        dial.setData(68, 72, "heat", "heat", limits)
        heat = dial.grab().toImage().pixelColor(211, 142)
        self.assertGreater(cool.blue(), cool.red())
        self.assertGreater(heat.red(), heat.blue())
        # The glass lens must be a saturated red/crimson, not orange/brown.
        self.assertTrue(heat.hsvHue() >= 345 or heat.hsvHue() <= 8, heat.getRgb())
        self.assertGreaterEqual(heat.hsvSaturation(), 150)
        shade = dial.grab().toImage().pixelColor(255, 242)
        self.assertTrue(shade.hsvHue() >= 345 or shade.hsvHue() <= 8, shade.getRgb())
        self.assertGreaterEqual(shade.hsvSaturation(), 180)
        self.assertEqual((dial.min_temp, dial.max_temp), (55, 75))
        spy = QSignalSpy(dial.targetChanged)
        QTest.mousePress(dial, Qt.LeftButton, pos=QPoint(210, 30))
        self.assertTrue(dial.dragging)
        QTest.mouseMove(dial, QPoint(390, 210))
        QTest.mouseRelease(dial, Qt.LeftButton, pos=QPoint(390, 210))
        self.assertFalse(dial.dragging)
        self.assertEqual(len(spy), 1)
        self.assertEqual(spy[0][0], dial._temp_for_pos(QPoint(390, 210)))

    def test_dial_keeps_dead_zone_and_off_mode(self):
        dial = self.show(self.widgets.ThermostatDial(), 420, 420)
        dial.setData(70, 72, "cool", "cool", {"cool": {"min": 60, "max": 80}})
        spy = QSignalSpy(dial.targetChanged)
        QTest.mouseClick(dial, Qt.LeftButton, pos=QPoint(210, 30))
        self.assertEqual(len(spy), 1)
        self.assertEqual(spy[0][0], 70)
        QTest.mouseClick(dial, Qt.LeftButton, pos=QPoint(210, 390))
        self.assertEqual(len(spy), 1)
        dial.setData(70, 72, "off", "off")
        QTest.mouseClick(dial, Qt.LeftButton, pos=QPoint(210, 30))
        self.assertEqual(len(spy), 1)
        self.assertFalse(dial.grab().isNull())

    def test_blind_drag_and_commands(self):
        card = self.show(self.native.BlindCard({"haEntityId": "cover.demo", "position": 50}), 350, 500)
        opened, closed, moved = QSignalSpy(card.openClicked), QSignalSpy(card.closeClicked), QSignalSpy(card.positionRequested)
        QTest.mouseClick(card.open_btn, Qt.LeftButton)
        QTest.mouseClick(card.close_btn, Qt.LeftButton)
        self.assertEqual((len(opened), len(closed)), (1, 1))
        QTest.mouseClick(card.preview, Qt.LeftButton, pos=QPoint(card.preview.width()//2, 24))
        self.assertEqual(moved[-1][1], 100)
        QTest.mouseClick(card.preview, Qt.LeftButton, pos=QPoint(card.preview.width()//2, card.preview.height()-18))
        self.assertEqual(moved[-1][1], 0)

    def test_light_tap_hold_slider_and_power_only(self):
        card = self.show(self.widgets.LightCard({"haEntityId": "light.demo", "on": True, "brightness": 40, "brightnessSupported": True, "colorSupported": True}), 180, 480)
        power, color, brightness = (QSignalSpy(card.powerClicked), QSignalSpy(card.colorRequested), QSignalSpy(card.brightnessChanged))
        point = card._power_rect().center().toPoint()
        QTest.mouseClick(card, Qt.LeftButton, pos=point)
        self.assertEqual(len(power), 1)
        QTest.mousePress(card, Qt.LeftButton, pos=point)
        QTest.qWait(340)
        QTest.mouseRelease(card, Qt.LeftButton, pos=point)
        self.assertEqual(len(color), 1)
        self.assertEqual(len(power), 1)
        QTest.mouseClick(card.slider, Qt.LeftButton, pos=QPoint(card.slider.width()//2, 1))
        self.assertGreaterEqual(brightness[-1][1], 98)
        count = len(brightness)
        card.setLight({"haEntityId": "light.demo", "on": True, "brightness": 22, "brightnessSupported": True})
        self.assertEqual(len(brightness), count)
        card.setLight({"haEntityId": "switch.demo", "on": True, "brightnessSupported": False})
        self.assertFalse(card.slider.isVisible())

    def test_room_tap_and_assignment_hold(self):
        card = self.show(self.widgets.RoomControlCard({"haEntityId": "switch.demo", "on": True}), 180, 170)
        tapped, held = QSignalSpy(card.clicked), QSignalSpy(card.held)
        QTest.mouseClick(card, Qt.LeftButton)
        self.assertEqual(len(tapped), 1)
        QTest.mousePress(card, Qt.LeftButton)
        QTest.qWait(card._timer.interval() + 100)
        QTest.mouseRelease(card, Qt.LeftButton)
        self.assertEqual(len(held), 1)
        self.assertEqual(len(tapped), 1)

    def test_audio_transport_and_slider(self):
        transport = self.show(self.widgets.IconCircle("▶", "play_pause", 82, True), 82, 82)
        spy = QSignalSpy(transport.clickedValue)
        QTest.mouseClick(transport, Qt.LeftButton)
        self.assertEqual(spy[0][0], "play_pause")
        transport.text = "Ⅱ"
        self.assertFalse(transport.grab().isNull())
        slider = self.show(self.native.TouchFriendlySlider(Qt.Horizontal), 400, 58)
        slider.setRange(0, 100)
        slider.setStyleSheet(self.native.slider_style("horizontal", 18, 46, 14))
        QTest.mouseClick(slider, Qt.LeftButton, pos=QPoint(300, 28))
        self.assertIn(slider.value(), (75, 76))

    def test_intimacy_settings_checkbox_loads_and_serializes(self):
        import server
        native = self.native
        state = native.AppState(None)
        state.config = {}
        state.thermostat = server._merge_thermostat_state({"intimacyHoldEnabled": False})
        with patch.object(native.SettingsDialog, "run_settings_async", lambda *a, **k: None):
            dialog = native.SettingsDialog(state)
            try:
                checkbox = dialog.intimacy_enabled_checkbox
                self.assertFalse(checkbox.isChecked())
                self.assertFalse(dialog.build_settings_changes()["intimacyHoldEnabled"])
                checkbox.click()
                self.assertTrue(dialog._settings_dirty)
                self.assertTrue(dialog.build_settings_changes()["intimacyHoldEnabled"])
                self.assertEqual(dialog.build_settings_changes()["intimacyHoldTargetTemp"], 66)
                checkbox.click()
                self.assertFalse(dialog.build_settings_changes()["intimacyHoldEnabled"])
            finally:
                dialog.close()
                dialog.deleteLater()
                self.app.processEvents()

    def test_all_pages_render_with_instantiated_native_widgets(self):
        native = self.native
        # Disable only hardware/API side effects in this test. Construct the
        # actual MainWindow and go through its real navigation and lock paths.
        from contextlib import ExitStack
        with ExitStack() as stack:
            for name in ("boot", "report_screen_lock_state", "apply_alexa_lockout_state",
                         "poll_visible_page_now", "refresh_alarm_state", "update_sync_button_state", "_ui_stall_watchdog"):
                stack.enter_context(patch.object(native.MainWindow, name, lambda *a, **k: None))
            stack.enter_context(patch.object(native.MainWindow, "read_screen_brightness_percent", lambda *a: 100))
            stack.enter_context(patch.object(native.MainWindow, "run_async", lambda *a, **k: None))
            stack.enter_context(patch.object(native.Page, "run_async", lambda *a, **k: None))
            window = native.MainWindow()
            try:
                for owner in (window, *window.pages.values()):
                    for value in vars(owner).values():
                        if isinstance(value, QTimer):
                            value.stop()
                window.header.clock.stop()

                def rooms(key, items):
                    return {"room": "living", "rooms": {"living": {"label": "Living Room", key: items}}}

                window.s.config = {
                    "integrations": {"homeAssistant": {"syncThermostatEntities": [{"entityId": "climate.demo"}]}},
                    "blinds": rooms("blinds", [{"haEntityId": f"cover.{i}", "position": i*50} for i in range(3)]),
                    "lights": rooms("lights", [{"haEntityId": f"light.{i}", "on": bool(i), "brightness": i*20} for i in range(6)]),
                    "roomControl": rooms("controls", [{"haEntityId": f"switch.{i}", "on": bool(i%2)} for i in range(12)]),
                }
                window.s.thermostat = {"currentTemp":70, "targetTemp":72, "mode":"cool", "fan":"auto",
                                       "schedules": [{"name":"Morning","heatSetpoint":69,"coolSetpoint":72},
                                                     {"name":"Night","heatSetpoint":65,"coolSetpoint":68}]}
                window.resize(1280, 800)
                window.show()
                self.app.processEvents()
                for name in ("Blinds", "Audio", "Lights", "Room", "Thermostat"):
                    QTest.mouseClick(window.header.nav.buttons[name], Qt.LeftButton)
                    window.sync_visible_page(name)
                    self.app.processEvents()
                    self.assertEqual(window.current_name, name)
                    self.assertEqual(window.stack.currentWidget(), window.pages[name])
                    self.assertEqual((window.width(), window.height()), (1280, 800))
                    self.assertFalse(window.grab().isNull())
                    if name == "Blinds":
                        for card in window.pages[name].cards:
                            close_bottom = card.close_btn.mapTo(window, card.close_btn.rect().bottomLeft()).y()
                            self.assertLess(close_bottom, window.sleep_button.y())
                page = window.pages["Thermostat"]
                window.position_sleep_controls()
                self.app.processEvents()
                self.assertTrue(window.sync_button.isVisible())
                self.assertTrue(window.intimacy_button.isVisible())
                def left(button):
                    return button.mapTo(window, QPoint(0, 0)).x()
                def right(button):
                    return left(button) + button.width()
                def center_y(button):
                    return button.mapTo(window, button.rect().center()).y()
                self.assertLessEqual(right(page.schedule_button), left(window.sync_button))
                self.assertLess(right(page.fan_status_button), left(window.intimacy_button))
                self.assertLess(right(window.intimacy_button), left(window.sleep_button))
                self.assertLessEqual(abs(center_y(window.intimacy_button) - center_y(window.sleep_button)), 5)
                # The real button immediately displays and submits two hours.
                prior = dict(window.s.thermostat)
                with patch.object(window,"run_async") as submit:
                    window.intimacy_button.click()
                    hold = window.s.thermostat["intimacyHold"]
                    self.assertEqual(hold["expiresAt"] - hold["startedAt"], 7200000)
                    self.assertEqual(window.intimacy_button._remaining, 7200)
                    self.assertIn("2 hours", window.intimacy_button.toolTip())
                    self.assertEqual(submit.call_args.args[0], "intimacy-hold-on")
                    with patch.object(window.s.api,"thermostat_update") as send:
                        submit.call_args.args[1]()
                        self.assertEqual(send.call_args.args[0]["intimacyHoldDurationSeconds"], 7200)
                window._intimacy_toggle_running = False
                window._intimacy_optimistic_until = 0
                window.s.thermostat = prior
                window.sync_visible_page("Thermostat")
                self.assertTrue(page.mode_buttons["cool"].property("quietSelected"))
                self.assertIs(page.mode_rail.active_button(), page.mode_buttons["cool"])
                # Confirm that real backend snapshots drive the arch, including
                # timed presets and the normally-hidden Babysitter segment.
                import time
                base_thermostat = dict(window.s.thermostat)
                for selected, patch_state in (
                    ("off", {"mode": "off"}),
                    ("heat", {"mode": "heat"}),
                    ("away", {"away": True, "awaySource": "manual"}),
                    ("arriving", {"presenceHomeOverride": {"active": True, "reason": "arriving", "expiresAt": int(time.time()*1000)+60000}}),
                    ("babysitter", {"presenceHomeOverride": {"active": True, "reason": "babysitter", "expiresAt": int(time.time()*1000)+60000}}),
                    ("cool", {}),
                ):
                    window.s.thermostat = dict(base_thermostat, **patch_state)
                    window.sync_visible_page("Thermostat")
                    self.app.processEvents()
                    self.assertIs(page.mode_rail.active_button(), page.mode_buttons[selected])
                    self.assertTrue(page.mode_buttons[selected].isVisible())
                    self.assertTrue(page.mode_rail.rect().contains(page.mode_buttons[selected].geometry()))
                    self.assertLessEqual(abs(page.mode_rail.geometry().center().x() - page.dial.geometry().center().x()), 2)
                    self.assertFalse(page.mode_rail.grab().isNull())
                window.s.thermostat = base_thermostat
                window.sync_visible_page("Thermostat")
                self.app.processEvents()
                with patch.object(page, "set_mode") as set_mode:
                    QTest.mouseClick(page.mode_buttons["heat"], Qt.LeftButton)
                    set_mode.assert_called_once_with("heat")
                with patch.object(page, "apply_schedule_now") as run:
                    QTest.mouseClick(page.schedule_shortcuts_lay.itemAt(0).widget(), Qt.LeftButton)
                    self.assertEqual(run.call_args[0][0]["name"], "Morning")

                # Overflowing routines remain reachable without widening the grid.
                short_schedules = window.s.thermostat["schedules"]
                window.s.thermostat["schedules"] = [
                    {"name": f"Routine {i}", "heatSetpoint": 69, "coolSetpoint": 72}
                    for i in range(20)
                ]
                window.sync_visible_page("Thermostat")
                self.app.processEvents()
                scrollbar = page.schedule_shortcuts.horizontalScrollBar()
                self.assertGreater(scrollbar.maximum(), 0)
                scrollbar.setValue(scrollbar.maximum())
                self.app.processEvents()
                last = page.schedule_shortcuts_lay.itemAt(19).widget()
                self.assertTrue(page.schedule_shortcuts.viewport().rect().contains(
                    last.mapTo(page.schedule_shortcuts.viewport(), last.rect().center())))
                window.s.thermostat["schedules"] = short_schedules
                window.sync_visible_page("Thermostat")
                self.app.processEvents()
                window.s.thermostat["intimacyHoldEnabled"] = False
                window.sync_runtime_only()
                self.app.processEvents()
                self.assertFalse(window.intimacy_button.isVisible())
                self.assertTrue(window.sync_button.isVisible())
                window.s.thermostat["intimacyHoldEnabled"] = True
                window.sync_runtime_only()
                self.app.processEvents()
                self.assertTrue(window.intimacy_button.isVisible())
                window.s.thermostat["kidMode"] = True
                window.sync_runtime_only()
                window.position_sleep_controls()
                self.app.processEvents()
                self.assertFalse(window.intimacy_button.isVisible())
                self.assertFalse(window.sync_button.isVisible())
                self.assertFalse(page.mode_buttons["arriving"].isVisible())
                self.assertFalse(page.mode_buttons["babysitter"].isVisible())
                self.assertIs(page.mode_rail.active_button(), page.mode_buttons["cool"])
                self.assertLessEqual(abs(page.mode_rail.geometry().center().x() - page.dial.geometry().center().x()), 2)
                window.s.thermostat["kidMode"] = False
                window.sync_runtime_only()
                window.position_sleep_controls()
                self.app.processEvents()
                self.assertTrue(window.intimacy_button.isVisible())
                window._display_sleeping = True
                window.position_sleep_controls()
                self.assertFalse(window.intimacy_button.isVisible())
                self.assertFalse(window.sync_button.isVisible())
                window._display_sleeping = False
                window.position_sleep_controls()
                window.set_navigation_locked(True, secure=True)
                QTest.mouseClick(window.header.nav.buttons["Room"], Qt.LeftButton)
                self.assertEqual(window.current_name, "Thermostat")
                self.assertTrue(window.security_lock_active)
                self.assertFalse(page.mode_buttons["cool"].isEnabled())
                self.assertIs(page.mode_rail.active_button(), page.mode_buttons["cool"])
                window.set_navigation_locked(False)
                QTest.mouseClick(window.header.nav.buttons["Room"], Qt.LeftButton)
                self.assertEqual(window.current_name, "Room")
                self.assertFalse(window.sync_button.isVisible())
                self.assertFalse(window.intimacy_button.isVisible())

                # Live-switch the actual instantiated controls in both directions.
                original_dial = page.dial
                original_buttons = dict(window.header.nav.buttons)
                original_pages = dict(window.pages)
                for selected_theme in ("original", "glassy"):
                    window.s.config["display"] = {"theme": selected_theme}
                    window.apply_display_theme()
                    self.app.processEvents()
                    self.assertEqual(native.current_theme(), selected_theme)
                    self.assertEqual(window.pages, original_pages)
                    self.assertEqual(window.header.nav.buttons, original_buttons)
                    self.assertIs(page.dial, original_dial)
                    for name in ("Blinds", "Audio", "Lights", "Room", "Thermostat"):
                        QTest.mouseClick(window.header.nav.buttons[name], Qt.LeftButton)
                        window.sync_visible_page(name)
                        self.app.processEvents()
                        self.assertEqual(window.current_name, name)
                        self.assertFalse(window.grab().isNull())
                        self.assertEqual((window.width(), window.height()), (1280, 800))
                    self.assertIs(page.mode_rail.active_button(), page.mode_buttons["cool"])
                    self.assertLessEqual(abs(page.mode_rail.geometry().center().x() - page.dial.geometry().center().x()), 2)
                    with patch.object(page, "set_mode") as set_mode:
                        QTest.mouseClick(page.mode_buttons["heat"], Qt.LeftButton)
                        set_mode.assert_called_once_with("heat")
            finally:
                native.set_ui_theme("glassy")
                # Drain navigation single-shots while the no-I/O test stubs
                # are still installed, then close the independent window.
                QTest.qWait(220)
                self.app.removeEventFilter(window)
                window.close()
                self.app.processEvents()
                window._status_executor.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    unittest.main()
