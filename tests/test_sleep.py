import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

from kcromecast.sleep import SleepTimer
from kcromecast.storage import write_json


class SleepTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "sleep.json"
        self.state = {"connected": True, "state": "PLAYING", "volume": 60}
        self.commands = []
        self.changed = Mock()
        self.timer = self.make_timer()

    def make_timer(self):
        def command(device, action, value):
            self.commands.append((device, action, value))
            if action == "volume":
                self.state["volume"] = value
            elif action == "pause":
                self.state["state"] = "PAUSED"
        timer = SleepTimer(self.path, lambda device: self.state, command, self.changed)
        self.addCleanup(timer.stop)
        return timer

    def step(self):
        with self.timer.condition:
            return self.timer._step()

    def test_custom_minutes_and_deadline_survive_restart(self):
        self.timer.set("group", 37, 45)
        restored = self.make_timer()
        self.assertEqual(restored.snapshot()["minutes"], 37)
        self.assertEqual(restored.snapshot()["fade_seconds"], 45)
        self.assertEqual(restored.snapshot()["deadline"], self.timer.snapshot()["deadline"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_inactive_timer_has_no_periodic_wakeup(self):
        self.assertIsNone(self.step())
        self.assertFalse(self.commands)

    def test_saved_numeric_strings_are_normalized(self):
        write_json(self.path, {"device": "group", "deadline": str(time.time() + 600), "minutes": "10", "fade_seconds": "30"})
        restored = self.make_timer()
        self.assertGreater(restored.snapshot()["remaining"], 590)
        self.assertEqual(restored.snapshot()["fade_seconds"], 30)

    def test_incomplete_saved_fade_is_ignored(self):
        write_json(self.path, {"device": "group", "deadline": time.time() + 600, "minutes": 10, "fade_seconds": 30, "original_volume": 50})
        self.assertEqual(self.make_timer().snapshot()["device"], "")

    def test_receiver_wakeup_does_not_wait_for_a_command(self):
        entered, release = threading.Event(), threading.Event()
        def slow_command():
            with self.timer.condition:
                entered.set()
                release.wait(2)
        worker = threading.Thread(target=slow_command)
        worker.start()
        self.assertTrue(entered.wait(1))
        try:
            start = time.monotonic()
            self.timer.wake()
            self.assertLess(time.monotonic() - start, .1)
        finally:
            release.set()
            worker.join()

    def test_ui_snapshot_does_not_wait_for_a_slow_timer_command(self):
        entered, release = threading.Event(), threading.Event()
        def slow_action():
            with self.timer.condition:
                entered.set()
                release.wait(2)
        worker = threading.Thread(target=slow_action)
        worker.start()
        self.assertTrue(entered.wait(1))
        try:
            start = time.monotonic()
            self.timer.snapshot()
            self.assertLess(time.monotonic() - start, .1)
        finally:
            release.set()
            worker.join()

    def test_fade_pauses_once_then_restores_original_volume(self):
        self.timer.set("group", 1, 30)
        self.timer.data["deadline"] = time.time() + 15
        self.step()
        self.assertAlmostEqual(self.state["volume"], 30, delta=1)
        self.timer.data["deadline"] = time.time() - 1
        self.step()
        self.step()
        self.assertEqual(self.commands[-2:], [("group", "pause", None), ("group", "volume", 60)])
        self.assertEqual(self.timer.snapshot()["device"], "")
        self.assertEqual(json.loads(self.path.read_text()), {})

    def test_cancel_during_fade_restores_volume_and_prevents_late_pause(self):
        self.timer.set("group", 1, 30)
        self.timer.data["deadline"] = time.time() + 15
        self.step()
        self.timer.cancel()
        self.step()
        self.assertEqual(self.state["volume"], 60)
        self.assertFalse(any(action == "pause" for _, action, _ in self.commands))

    def test_external_volume_change_is_not_overwritten(self):
        self.timer.set("group", 1, 30)
        self.timer.data["deadline"] = time.time() + 15
        self.step()
        self.state["volume"] = 44
        self.step()
        self.assertEqual(self.state["volume"], 44)
        self.assertEqual(self.timer.snapshot()["device"], "")

    def test_expired_restored_timer_waits_for_reconnection(self):
        write_json(self.path, {"device": "group", "deadline": time.time() - 5, "minutes": 12, "fade_seconds": 0})
        self.timer = self.make_timer()
        self.state["connected"] = False
        self.assertEqual(self.step(), 3)
        self.assertFalse(self.commands)
        self.state["connected"] = True
        self.step()
        self.assertEqual(self.commands, [("group", "pause", None)])

    def test_very_old_deadline_does_not_pause_a_later_session(self):
        self.timer.data = {"device": "group", "deadline": time.time() - 1000, "minutes": 1, "fade_seconds": 0}
        self.state["connected"] = False
        self.step()
        self.assertEqual(self.timer.snapshot()["device"], "")
        self.assertFalse(self.commands)

    def test_very_old_deadline_does_not_pause_a_reconnected_receiver(self):
        self.timer.data = {"device": "group", "deadline": time.time() - 1000, "minutes": 1, "fade_seconds": 0}
        self.step()
        self.assertFalse(self.commands)
        self.assertEqual(self.timer.snapshot()["device"], "")

    def test_invalid_and_nonfinite_values_do_not_set_timer(self):
        for value in [-1, 1441, float("nan"), float("inf"), "invalid"]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.timer.set("group", value)
        with self.assertRaises(ValueError):
            self.timer.set("group", 5, mode="unknown")

    def test_end_of_track_survives_restart_and_exposes_mode(self):
        self.state.update(title="Track A", artist="Artist", duration=200, position=120)
        key = "Track A\x00Artist\x00200"
        snap = self.timer.set("group", mode="end_of_track", fade_seconds=20, track_key=key)
        self.assertEqual(snap["mode"], "end_of_track")
        self.assertEqual(snap["device"], "group")
        restored = self.make_timer()
        self.assertEqual(restored.snapshot()["mode"], "end_of_track")
        self.assertEqual(restored.snapshot()["fade_seconds"], 20)
        self.assertEqual(restored.data["track_key"], key)

    def test_end_of_track_pauses_on_track_change_via_notify_media(self):
        self.state.update(title="Track A", artist="Artist", duration=200, position=180)
        self.timer.set("group", mode="end_of_track", track_key="Track A\x00Artist\x00200")
        self.state.update(title="Track B", artist="Artist", duration=180, position=1)
        self.timer.notify_media("group", "PLAYING", "Track B\x00Artist\x00180", 1, 180)
        self.step()
        self.assertEqual(self.commands, [("group", "pause", None)])
        self.assertEqual(self.timer.snapshot()["device"], "")
        self.assertEqual(json.loads(self.path.read_text()), {})

    def test_end_of_track_fades_and_restores_volume_before_pause(self):
        self.state.update(title="Track A", artist="Artist", duration=200, position=190)
        self.timer.set("group", mode="end_of_track", fade_seconds=20, track_key="Track A\x00Artist\x00200")
        self.step()
        self.assertAlmostEqual(self.state["volume"], 30, delta=2)
        self.state["position"] = 199.5
        self.step()
        self.assertEqual(self.commands[-2:], [("group", "pause", None), ("group", "volume", 60)])
        self.assertEqual(self.timer.snapshot()["device"], "")

    def test_end_of_track_external_volume_change_cancels_fade(self):
        self.state.update(title="Track A", artist="Artist", duration=200, position=190)
        self.timer.set("group", mode="end_of_track", fade_seconds=20, track_key="Track A\x00Artist\x00200")
        self.step()
        self.state["volume"] = 45
        self.step()
        self.assertEqual(self.state["volume"], 45)
        self.assertEqual(self.timer.snapshot()["device"], "")

    def test_notify_media_does_not_block_on_slow_timer_command(self):
        self.timer.set("group", mode="end_of_track", track_key="Track A")
        entered, release = threading.Event(), threading.Event()
        def slow_command():
            with self.timer.condition:
                entered.set()
                release.wait(2)
        worker = threading.Thread(target=slow_command)
        worker.start()
        self.assertTrue(entered.wait(1))
        try:
            start = time.monotonic()
            self.timer.notify_media("group", "PLAYING", "Track B", 1, 180)
            self.assertLess(time.monotonic() - start, .1)
        finally:
            release.set()
            worker.join()

