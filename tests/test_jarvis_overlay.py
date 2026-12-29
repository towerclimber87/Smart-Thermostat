"""Regression tests for the 17.35 native JARVIS presentation and timing."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
from PyQt5.QtWidgets import QApplication, QWidget
from jarvis_overlay import AssistantOverlay, SpeechEnvelope


class SpeechEnvelopeTests(unittest.TestCase):
    def test_deterministic_syllables_pauses_and_end(self):
        message = "Good evening, sir. I am ready whenever you need me."
        a = SpeechEnvelope(message, 42)
        b = SpeechEnvelope(message, 42)
        self.assertGreater(a.duration, 2.0)
        self.assertLess(a.duration, 12.0)
        values = [a.level_at(i * 0.02) for i in range(int(a.duration / 0.02))]
        self.assertEqual(values, [b.level_at(i * 0.02) for i in range(len(values))])
        self.assertGreater(max(values), 0.8)
        self.assertEqual(min(values), 0.0)
        self.assertEqual(a.level_at(a.duration + 1), 0.0)
        self.assertEqual(a.level_at(-1), 0.0)
        # Natural punctuation breaks are not filled with peaks.
        self.assertTrue(any(v == 0 and all(x == 0 for x in values[i:i+5])
                            for i,v in enumerate(values[:-5])))

    def test_legacy_no_text_and_multilingual_inputs_are_bounded(self):
        a = SpeechEnvelope("", 123)
        self.assertGreater(a.duration, 0)
        self.assertGreater(max(a.level_at(i * 0.02) for i in range(600)), 0.6)
        for message in ("你好世界。", "12345", "…", "a" * 9000):
            e = SpeechEnvelope(message, 9)
            self.assertGreater(e.duration, 0)
            self.assertTrue(0 <= e.level_at(0.1) <= 1)


class JarvisOverlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.parent.resize(1280, 800)
        self.overlay = AssistantOverlay(self.parent)
        self.overlay.setGeometry(self.parent.rect())
        self.parent.show()
        self.addCleanup(self.parent.close)

    def status(self, stage, **extra):
        data = {"stage": stage, "active": stage != "idle", "requestId": 42, **extra}
        changed = self.overlay.set_status({"assistant": data})
        # Deterministic manual update for offscreen tests.
        self.overlay.animation.stop()
        return changed

    def tick(self, count=1, dt=0.06):
        for _ in range(count):
            self.overlay._advance_motion(dt)

    def test_actual_playback_flag_gates_motion_and_hides_spoken_text(self):
        o = self.overlay
        self.status("processing", speechPlayed=False, speechDelegated=True)
        self.tick(3)
        self.assertEqual(o._energy, 0.0)
        message = "Good evening, sir. How may I assist you?"
        self.status("speaking", spokenResponse=message, response="",
                    speechPlayed=False, speechDelegated=True)
        self.tick(10)
        self.assertEqual(o._energy, 0.0)
        self.assertEqual(o.response, "")
        self.assertTrue(o.is_active())

        self.status("speaking", spokenResponse=message, response="",
                    speechPlayed=True, speechDelegated=True)
        levels = []
        for _ in range(18):
            self.tick()
            levels.append(o._energy)
        self.assertGreater(max(levels), 0.6)
        self.assertNotEqual(o._delayed_energy, [o._energy] * 10)
        self.assertEqual(o.response, "")
        self.assertEqual(o.spoken_response, message)

    def test_poll_repeats_do_not_restart_speech_and_new_request_does(self):
        o = self.overlay
        data = {"stage":"speaking","active":True,"requestId":12,
                "spokenResponse":"A useful answer.","response":"A useful answer.",
                "speechPlayed":True,"speechDelegated":True}
        self.assertTrue(o.set_status(data))
        o.animation.stop()
        self.tick(12)
        before = o._speech_elapsed
        envelope = o._speech_envelope
        self.assertFalse(o.set_status({**data, "updatedAt":1}))
        self.assertIs(o._speech_envelope,envelope)
        self.assertEqual(o._speech_elapsed,before)
        self.assertTrue(o.set_status({**data, "response":""}))
        self.assertIs(o._speech_envelope,envelope)
        self.assertEqual(o._speech_elapsed,before)
        self.assertTrue(o.set_status({**data, "requestId":13}))
        self.assertIsNot(o._speech_envelope,envelope)
        self.assertLess(o._speech_elapsed,before)

    def test_pause_travel_and_completion(self):
        o = self.overlay
        self.status("speaking", spokenResponse="One, two. Three four.", speechPlayed=True)
        self.tick(2)
        self.assertGreater(o._energy, 0)
        self.assertEqual(o._delayed_energy[9], 0)
        self.tick(6)
        self.assertTrue(any(x > 0 for x in o._delayed_energy[5:]))
        self.status("complete", response="One, two. Three four.", speechPlayed=True)
        self.assertFalse(o._speech_active)
        self.tick(25)
        self.assertLess(o._energy, 0.001)
        self.assertLess(max(o._delayed_energy), 0.001)
        self.status("idle", active=False)
        self.assertFalse(o.is_active())
        self.assertFalse(o.animation.isActive())
        self.assertFalse(o.isVisible())

    def test_stage_only_legacy_support_and_no_speech_result(self):
        o = self.overlay
        self.status("speaking", response="Yes, sir.")
        self.tick(3)
        self.assertGreater(o._energy, 0)
        self.status("speaking", response="Answer without audio.", speechPlayed=False,
                    speechDelegated=False)
        self.tick(25)
        self.assertLess(o._energy, 0.001)
        self.assertFalse(o._speech_active)
        self.assertEqual(o.response, "Answer without audio.")

    def test_widget_stops_when_hidden_and_recovers_on_show(self):
        o = self.overlay
        o.set_status({"stage":"speaking", "active":True,
                      "response":"Hello.", "speechPlayed":True})
        self.assertTrue(o.isVisible())
        self.assertTrue(o.animation.isActive())
        o.hide()
        self.assertFalse(o.animation.isActive())
        self.assertEqual(o._energy,0.0)
        o.show()
        self.assertTrue(o.animation.isActive())
        self.assertTrue(o.is_active())
        o.set_status({"stage":"idle","active":False})
        self.assertFalse(o.animation.isActive())

    def test_poll_delay_compensation_and_long_render_stall(self):
        o = self.overlay
        with patch("jarvis_overlay.time.time", return_value=1000.0):
            self.status("speaking", spokenResponse="Hello, good evening sir.",
                        speechPlayed=True, updatedAt=999600)
        self.assertAlmostEqual(o._speech_elapsed, 0.4, places=3)
        self.tick(dt=3.0)
        self.assertAlmostEqual(o._speech_elapsed, 3.4, places=3)
        self.assertLess(o.phase, 1.0)  # do not replay every frame of a stall

    def test_offscreen_render_changes_and_layout_sizes(self):
        o = self.overlay
        self.status("speaking", response="", spokenResponse="Good morning, sir.",
                    speechPlayed=True)
        a = o.grab().toImage()
        self.tick(15)
        b = o.grab().toImage()
        self.assertFalse(a.isNull())
        self.assertNotEqual(a,b)
        for w,h in ((1280,800),(800,1280),(640,400)):
            o.resize(w,h)
            self.status("error",error="Playback failed. "*40,response="Ready")
            self.assertFalse(o.grab().isNull())

    def test_detail_budget_preserves_plume_mix(self):
        from PyQt5.QtCore import Qt
        o = self.overlay
        self.assertEqual(o.animation.interval(),33)
        self.assertEqual(o.animation.timerType(),Qt.PreciseTimer)
        self.assertEqual(len(o._visible_particles),o.PARTICLES)
        for _ in range(3):
            o._record_render_duration(0.025)
        self.assertEqual(len(o._visible_particles),o.PARTICLES)
        for _ in range(9):
            o._record_render_duration(0.025)
        self.assertEqual(len(o._visible_particles),1500)
        for _ in range(20):
            o._record_render_duration(0.08)
        self.assertEqual(len(o._visible_particles),1500)
        self.assertEqual({particle[5] for particle in o._visible_particles},{0,1,2})

    def test_interpolated_motion_and_cached_background(self):
        o = self.overlay
        self.status("speaking", spokenResponse="Hello, sir.", speechPlayed=True)
        self.tick(dt=o.MOTION_STEP)
        phase1 = o._visual_motion()[0]
        self.tick(dt=o.MOTION_STEP/2)
        phase2 = o._visual_motion()[0]
        self.assertGreater(phase2,phase1)
        self.assertLess(phase2,o.phase)
        o.grab()
        key=o._background.cacheKey()
        self.tick()
        o.grab()
        self.assertEqual(o._background.cacheKey(),key)
        o.resize(640,400)
        o.grab()
        self.assertNotEqual(o._background.cacheKey(),key)
        o.hide()
        self.assertTrue(o._background.isNull())

    def test_main_exports_same_widget(self):
        import main
        self.assertIs(main.AssistantOverlay, AssistantOverlay)


if __name__ == "__main__":
    unittest.main()
