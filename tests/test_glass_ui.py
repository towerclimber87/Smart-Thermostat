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
                    "blinds": rooms("blinds", [{"haEntityId": f"cover.{i}", "position": i*50} for i in range(3)]),
                    "lights": rooms("lights", [{"haEntityId": f"light.{i}", "on": bool(i), "brightness": i*20} for i in range(6)]),
                    "roomControl": rooms("controls", [{"haEntityId": f"switch.{i}", "on": bool(i%2)} for i in range(12)]),
                }
                window.s.thermostat = {"currentTemp":70, "targetTemp":72, "mode":"cool", "fan":"auto"}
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
                window.set_navigation_locked(True, secure=True)
                QTest.mouseClick(window.header.nav.buttons["Room"], Qt.LeftButton)
                self.assertEqual(window.current_name, "Thermostat")
                self.assertTrue(window.security_lock_active)
                window.set_navigation_locked(False)
                QTest.mouseClick(window.header.nav.buttons["Room"], Qt.LeftButton)
                self.assertEqual(window.current_name, "Room")
            finally:
                # Drain navigation single-shots while the no-I/O test stubs
                # are still installed, then close the independent window.
                QTest.qWait(220)
                self.app.removeEventFilter(window)
                window.close()
                self.app.processEvents()
                window._status_executor.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    unittest.main()
