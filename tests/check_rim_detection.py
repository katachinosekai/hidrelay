"""Check rim detection and the write guard with simulated reports."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


import rim_detection as rd
from rim_detection import RimMismatch, RimTracker


def report(rim=0, *codes, size=39):
    data = bytearray(size)
    data[0] = 1
    data[28] = rim
    for code in codes:
        byte, bit = divmod(100 + code - 1, 8)
        data[byte] |= 1 << bit
    return bytes(data)


class RimTestCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "rim.json"
        self.addCleanup(rd.set_live_state, None)
        rd.set_live_state(None)


class DetectionTest(RimTestCase):
    def test_parse(self):
        frame = rd.parse_report(report(5, 1, 7, 116, size=41))
        self.assertEqual((frame.rim_code, set(frame.buttons)), (5, {1, 7, 116}))
        for bad in (b"", bytes(39), report()[:31]):
            with self.assertRaises(ValueError):
                rd.parse_report(bad)

    def test_gts_and_unknown_and_none(self):
        tracker = RimTracker("S1", self.path)
        self.assertEqual(tracker.feed(report(5)).family, "GTS")
        self.assertFalse(tracker.state.ambiguous)
        self.assertEqual(tracker.feed(report(0)).name, "No rim")
        state = tracker.feed(report(14))
        self.assertFalse(state.confirmed)
        self.assertEqual(state.name, "unrecognized SIMAGIC device (rim code 14)")
        self.assertIsNone(state.family)

    def test_high_nibble_ignored(self):
        self.assertEqual(RimTracker("S", self.path).feed(report(0x35)).family, "GTS")

    def test_rim_names_come_from_the_device_registry(self):
        import device_registry
        for rim in device_registry.RIMS:
            with self.subTest(rim=rim.name):
                state = RimTracker("S", self.path).feed(report(rim.selector))
                if rim.selector == rd.SHARED_CODE:
                    self.assertEqual((state.name, state.family), ("GT1/GT4", None))
                else:
                    self.assertEqual((state.name, state.family), (rim.name, rim.name))
        self.assertEqual(rd.RIM_BYTE, device_registry.RIM_SELECTOR_OFFSET)

    def test_shared_stays_ambiguous_until_labelled_press(self):
        tracker = RimTracker("S1", self.path)
        state = tracker.feed(report(1))
        self.assertEqual((state.name, state.ambiguous, state.family), ("GT1/GT4", True, None))
        self.assertTrue(tracker.feed(report(1, 3)).ambiguous)       # unlabelled button
        tracker.feed(report(1))
        self.assertTrue(tracker.feed(report(1, 2, 7)).ambiguous)    # two buttons
        tracker.feed(report(1))
        self.assertEqual(tracker.feed(report(1, 2)).name, "GT1")

    def test_press_held_at_attach_is_not_a_confirmation(self):
        tracker = RimTracker("S1", self.path)
        self.assertTrue(tracker.feed(report(1, 7)).ambiguous)

    def test_gt4_confirmation_persists_per_serial(self):
        first = RimTracker("S1", self.path)
        first.feed(report(1))
        self.assertEqual(first.feed(report(1, 7)).name, "GT4")
        self.assertEqual(oct(self.path.stat().st_mode & 0o777), "0o600")
        self.assertEqual(RimTracker("S1", self.path).feed(report(1)).name, "GT4")
        self.assertTrue(RimTracker("S2", self.path).feed(report(1)).ambiguous)

    def test_rim_change_resets_confirmation(self):
        tracker = RimTracker("S1", self.path)
        tracker.feed(report(1))
        tracker.feed(report(1, 2))
        tracker.feed(report(5))
        self.assertNotIn("S1", json.loads(self.path.read_text()))
        self.assertTrue(tracker.feed(report(1)).ambiguous)

    def test_unmount_resets_confirmation(self):
        tracker = RimTracker("S1", self.path)
        tracker.feed(report(1))
        tracker.feed(report(1, 7))
        tracker.feed(report(0))
        self.assertTrue(RimTracker("S1", self.path).feed(report(1)).ambiguous)

    def test_corrupt_store_is_ignored(self):
        self.path.write_text("[1,2")
        self.assertTrue(RimTracker("S1", self.path).feed(report(1)).ambiguous)


class GuardTest(RimTestCase):
    def fake_wheel(self, reports):
        r, w = os.pipe()
        for data in reports:
            os.write(w, data)
        self.addCleanup(os.close, w)
        path = Path(f"/proc/self/fd/{r}")
        self.addCleanup(os.close, r)
        return patch.object(rd, "find_wheel_input", return_value=(path, "S9"))

    def test_nothing_observed_one_shot_read_succeeds(self):
        with self.fake_wheel([report(5)]):
            rd.require_rim("GTS")
        self.assertEqual(rd.live_state().family, "GTS")

    def test_nothing_observed_one_shot_read_wrong_rim(self):
        with self.fake_wheel([report(2)]), self.assertRaises(RimMismatch):
            rd.require_rim("GTS")

    def test_nothing_observed_timeout_refuses_without_ioctl(self):
        import gts_lighting, gts_rpm
        with self.fake_wheel([]), patch.object(rd, "PROBE_TIMEOUT", 0.05), \
                patch.object(gts_lighting, "ioctl") as a, patch.object(gts_rpm, "ioctl") as b:
            for call in (lambda: gts_lighting._send_profile(3, None, bytes(241)),
                         lambda: gts_rpm._send(3, bytes(62))):
                with self.assertRaisesRegex(RimMismatch, "Couldn't detect the mounted rim"):
                    call()
        a.assert_not_called()
        b.assert_not_called()

    def test_state_from_another_hidraw_node_is_read_again(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        os.write(w, report(2))
        node = rd.node_identity(r)
        rd.set_live_state(rd.describe(5), (node[0], node[1] + 1, node[2]))
        rd.require_rim("GTS")                   # no node given: the last observation stands
        with patch.object(rd, "find_wheel_input", return_value=(Path(f"/proc/self/fd/{r}"), "S9")):
            with self.assertRaisesRegex(RimMismatch, "FX, not GTS"):
                rd.require_rim("GTS", node=node)
        self.assertEqual(rd.live_state(node).family, "FX")
        self.assertIsNone(rd.live_state((0, 0, 0)))

    def test_probe_read_error_clears_the_live_state(self):
        import errno
        rd.set_live_state(rd.describe(5), (1, 2, 3))
        with self.fake_wheel([report(5)]), \
                patch.object(rd.os, "read", side_effect=OSError(errno.EIO, "gone")):
            self.assertIsNone(rd.probe_rim())
        self.assertIsNone(rd.live_state())

    def test_no_wheel_refuses(self):
        with patch.object(rd, "find_wheel_input", side_effect=ValueError("none")), \
                self.assertRaises(RimMismatch):
            rd.require_rim("GTS")

    def test_match_and_mismatch(self):
        tracker = RimTracker("S", self.path)
        rd.require_rim("GTS", tracker.feed(report(5)))
        for code in (0, 2, 1):
            with self.assertRaises(RimMismatch):
                rd.require_rim("GTS", tracker.feed(report(code)))

    def test_confirmed_gt1_is_not_gts(self):
        tracker = RimTracker("S", self.path)
        tracker.feed(report(1))
        state = tracker.feed(report(1, 2))
        rd.require_rim("GT1", state)
        with self.assertRaises(RimMismatch):
            rd.require_rim("GTS", state)

    def test_lighting_writer_blocked(self):
        import gts_lighting
        rd.set_live_state(rd.describe(2))
        with patch.object(gts_lighting, "ioctl") as ioctl, self.assertRaises(RimMismatch):
            gts_lighting._send_profile(3, None, bytes(241))
        ioctl.assert_not_called()

    def test_rpm_writer_blocked(self):
        import gts_rpm
        rd.set_live_state(rd.describe(1))
        with patch.object(gts_rpm, "ioctl") as ioctl, self.assertRaises(RimMismatch):
            gts_rpm._send(3, bytes(62))
        ioctl.assert_not_called()



if __name__ == "__main__":
    unittest.main()
