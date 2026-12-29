"""Simulate wheel removal and arrival without touching a physical wheel."""

import errno
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from evdev import AbsInfo, ecodes as e, events, ff

import hotplug
from hotplug import IdentityMismatch, Reconnector, WheelIdentity
from check_motor import SimulatedHid
from motor import BLOCKS, Motor
import wheel_probe


PROBE = Path(__file__).resolve().parents[1] / "app" / "wheel_probe.py"
KEY = ("/sys/devices/usb1/1-2", 100)
OTHER_KEY = ("/sys/devices/usb1/1-2", 101)


def constant(level, effect_id=0):
    values = ff.EffectType(ff_constant_effect=ff.Constant(level, ff.Envelope()))
    return ff.Effect(e.FF_CONSTANT, effect_id, 0x4000, ff.Trigger(), ff.Replay(), values)


def identity(**changes):
    fields = dict(model="Alpha Ultimate", descriptor_sha256="a" * 64, usb_revision="0210",
                  output_matches=True, serial="SN1", version=0x111,
                  capabilities=(((e.ABS_X, -32768, 32767, 0),), (e.BTN_TRIGGER,)))
    fields.update(changes)
    return WheelIdentity(**fields)


def commands(hid):
    return [packet[1] for packet in hid.reports]


def constant_levels(hid):
    return [int.from_bytes(packet[3:5], "little", signed=True)
            for packet in hid.reports if packet[1] == 0x05]


class Clock:
    def __init__(self):
        self.now = 10.0

    def __call__(self):
        return self.now


class IdentityTest(unittest.TestCase):
    def test_same_wheel_is_accepted_even_without_a_serial(self):
        identity().require_same(identity())
        identity(serial=None).require_same(identity(serial="ANY"))

    def test_any_changed_property_is_rejected_with_a_reason(self):
        cases = {
            "SIMAGIC Alpha Mini": dict(model="Alpha Mini"),
            "HID report descriptor": dict(descriptor_sha256="b" * 64),
            "USB revision": dict(usb_revision="0300"),
            "output layout": dict(output_matches=False),
            "input version": dict(version=0x112),
            "steering axes": dict(capabilities=(((e.ABS_X, 0, 65535, 0),), (e.BTN_TRIGGER,))),
            "USB serial": dict(serial="SN2"),
        }
        for reason, change in cases.items():
            with self.subTest(reason=reason), self.assertRaisesRegex(IdentityMismatch, reason):
                identity().require_same(identity(**change))
        with self.assertRaisesRegex(IdentityMismatch, "serial"):
            identity().require_same(identity(serial=None))

    def test_serial_and_capabilities_are_read_without_live_values(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIsNone(hotplug.usb_serial(Path(directory)))
            (Path(directory) / "serial").write_text("SN1\n", encoding="ascii")
            self.assertEqual(hotplug.usb_serial(Path(directory)), "SN1")
        first = {e.EV_ABS: [(e.ABS_X, AbsInfo(5, -10, 10, 0, 0, 0))], e.EV_KEY: [2, 1]}
        moved = {e.EV_ABS: [(e.ABS_X, AbsInfo(-7, -10, 10, 3, 4, 0))], e.EV_KEY: [1, 2]}
        self.assertEqual(hotplug.capability_fingerprint(first), hotplug.capability_fingerprint(moved))


class ReconnectorTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.connected = set()
        self.attach = Mock(return_value="source")
        self.reconnector = Reconnector(self.attach, lambda: self.connected, timeout=30,
                                       retry=0.5, settle=2, clock=self.clock)
        with self.assertLogs(level="WARNING") as logs:
            self.reconnector.disconnect("The physical wheel disconnected")
        self.assertIn(hotplug.DISCONNECTED, logs.output[0])

    def advance(self, seconds=0.5):
        self.clock.now += seconds
        return self.reconnector.poll()

    def test_waits_between_attempts_and_never_opens_an_absent_wheel(self):
        self.assertEqual(self.reconnector.wait(), 0.5)
        self.assertIsNone(self.reconnector.poll())
        for _ in range(5):
            self.assertIsNone(self.advance())
            self.assertEqual(self.reconnector.wait(), 0.5)
        self.attach.assert_not_called()

    def test_same_wheel_replug_reattaches(self):
        self.assertIsNone(self.advance())
        self.connected = {KEY}
        with self.assertLogs(level="INFO") as logs:
            self.assertEqual(self.advance(), "source")
        self.assertIn(hotplug.RECONNECTED, logs.output[0])
        self.assertFalse(self.reconnector.detached)

    def test_different_wheel_stays_detached_until_its_connection_changes(self):
        self.connected = {KEY}
        self.attach.side_effect = IdentityMismatch("Connected wheel has a different USB serial number")
        with self.assertLogs(level="ERROR") as logs:
            self.assertIsNone(self.advance())
        self.assertIn(hotplug.REJECTED, logs.output[0])
        self.assertIn("different USB serial", logs.output[0])
        for _ in range(4):
            self.assertIsNone(self.advance())
        self.assertEqual(self.attach.call_count, 1)
        # The original wheel is plugged back in on a new USB connection.
        self.connected = {OTHER_KEY}
        self.attach.side_effect = None
        self.assertEqual(self.advance(), "source")

    def test_unverifiable_wheel_is_retried_while_settling_then_rejected(self):
        self.connected = {KEY}
        self.attach.side_effect = ValueError("Cannot read the SIMAGIC Alpha USB wheel")
        self.assertIsNone(self.advance())
        with self.assertNoLogs(level="ERROR"):
            for _ in range(3):
                self.assertIsNone(self.advance())
        with self.assertLogs(level="ERROR") as logs:
            self.assertIsNone(self.advance())
        self.assertIn("Could not verify", logs.output[0])
        calls = self.attach.call_count
        self.assertIsNone(self.advance())
        self.assertEqual(self.attach.call_count, calls)

    def test_settling_wheel_attaches_once_udev_finishes(self):
        self.connected = {KEY}
        self.attach.side_effect = [PermissionError(errno.EACCES, "denied"), "source"]
        self.assertIsNone(self.advance())
        self.assertEqual(self.advance(), "source")

    def test_two_connected_wheels_are_ambiguous(self):
        self.connected = {KEY, OTHER_KEY}
        self.assertIsNone(self.advance())
        self.attach.assert_not_called()

    def test_reconnect_timeout_ends_the_session(self):
        self.assertIsNone(self.advance(29.9))
        self.assertAlmostEqual(self.reconnector.wait(), 0.1)
        with self.assertRaises(OSError) as error:
            self.advance(0.1)
        self.assertEqual(error.exception.errno, errno.ENODEV)
        self.assertIn("did not reconnect within 30 s", str(error.exception))

    def test_invalid_timing_is_rejected(self):
        with self.assertRaises(ValueError):
            Reconnector(self.attach, set, timeout=0)


class MotorDetachTest(unittest.TestCase):
    def test_detach_stops_output_and_attach_resumes_current_effect_state(self):
        time = [1.0]
        first = SimulatedHid()
        motor = Motor(first, lambda: time[0], native=True)
        motor.upload(constant(8000))
        motor.play(0, 1)
        motor.pump()
        self.assertEqual(commands(first)[-3:], [0x01, 0x05, 0x0a])
        motor.detach()
        self.assertTrue(first.closed)
        # Detach stops every block the motor drives: base, condition (and sine if enabled).
        stops = [bytes((1, 0x0a, block, 3, 0)).ljust(21, b"\0") for block in motor.blocks.values()]
        self.assertEqual(first.reports[-len(stops):], stops)
        self.assertTrue(set(BLOCKS.values()) <= set(motor.blocks.values()))
        # The game keeps updating its effect while the wheel is away.
        motor.upload(constant(16000))
        motor.set_gain(30000)
        motor.play(0, 1)
        motor.pump()
        self.assertFalse(motor.attached)

        second = SimulatedHid()
        motor.attach(second)
        motor.pump()
        self.assertEqual(constant_levels(second), [round(16000 * 10000 / 32767)])
        self.assertEqual(commands(second)[-3:], [0x01, 0x05, 0x0a])
        self.assertIn(bytes((1, 0x40, 30000 >> 8)).ljust(21, b"\0"), second.reports)
        motor.close()
        self.assertTrue(second.closed)

    def test_detach_survives_a_vanished_device_and_close_skips_output(self):
        hid = SimulatedHid()
        motor = Motor(hid)
        hid.write = Mock(side_effect=OSError(errno.ENODEV, "No such device"))
        motor.detach()
        self.assertTrue(hid.closed)
        motor.close()

    def test_failed_attach_closes_the_new_output_and_stays_detached(self):
        motor = Motor(SimulatedHid())
        motor.detach()
        failing = SimulatedHid()
        failing.write = Mock(side_effect=OSError(errno.EIO, "I/O error"))
        with self.assertRaises(OSError):
            motor.attach(failing)
        self.assertTrue(failing.closed)
        self.assertFalse(motor.attached)


class FakeSource:
    """A read-only wheel whose removal closes the far end of its pipe."""

    def __init__(self):
        self.fd, self.unplug_fd = os.pipe()
        self.closed = False

    def unplug(self):
        if self.unplug_fd is not None:
            os.close(self.unplug_fd)
            self.unplug_fd = None

    def read(self):
        raise OSError(errno.ENODEV, "No such device")

    def copy_state(self, target, capabilities):
        target.copied += 1

    def close(self):
        self.unplug()
        os.close(self.fd)
        self.closed = True


class FakeVirtual:
    """The virtual wheel's uinput side with queued force-feedback requests."""

    def __init__(self):
        self.fd, self.notify_fd = os.pipe()
        self.queue = []
        self.writes = []
        self.copied = 0
        self.closed = False

    def send_upload(self, effect):
        self.queue.append((events.InputEvent(0, 0, e.EV_UINPUT, e.UI_FF_UPLOAD, len(self.queue)), effect))
        os.write(self.notify_fd, b"x")

    def read(self):
        os.read(self.fd, 64)
        queued, self.queue = self.queue, []
        self.pending = [effect for _, effect in queued]
        return [event for event, _ in queued]

    def begin_upload(self, _value):
        return SimpleNamespace(effect=self.pending.pop(0), retval=None)

    def end_upload(self, request):
        assert request.retval == 0

    def write(self, *event):
        self.writes.append(event)

    def syn(self):
        pass

    def close(self):
        os.close(self.fd)
        os.close(self.notify_fd)


class RelayHotplugTest(unittest.TestCase):
    caps = {e.EV_ABS: [], e.EV_KEY: [e.BTN_TRIGGER, e.BTN_THUMB]}

    def setUp(self):
        self.lifetime, self.lifetime_end = os.pipe()
        self.addCleanup(self.close_lifetime)
        self.virtual = FakeVirtual()
        self.addCleanup(self.virtual.close)
        self.sources = [FakeSource(), FakeSource()]
        self.addCleanup(lambda: [source.close() for source in self.sources if not source.closed])
        self.first, self.second = SimulatedHid(), SimulatedHid()
        self.motor = Motor(self.first, native=True)
        self.addCleanup(self.motor.close)
        self.motor.upload(constant(8000))
        self.motor.play(0, 1)

    def close_lifetime(self):
        for fd in (self.lifetime, self.lifetime_end):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self.lifetime_end = None

    def end_session(self):
        if self.lifetime_end is not None:
            os.close(self.lifetime_end)
            self.lifetime_end = None

    def run_relay(self, reconnector):
        return wheel_probe.relay(self.sources[0], self.virtual, self.caps, 5, self.motor,
                                 on_ready=Mock(), lifetime_fd=self.lifetime, reconnector=reconnector)

    def unplug_after_first_play(self, *, usb_write_fails):
        write = self.first.write

        def first_write(packet):
            if self.first.reports and self.first.reports[-1][1] == 0x0a and usb_write_fails:
                raise OSError(errno.ENODEV, "No such device")
            write(packet)
            if packet[1] == 0x0a and packet[3] == 1 and not usb_write_fails:
                # Removed mid-effect: the input node hangs up with the USB device.
                self.sources[0].unplug()

        self.first.write = first_write

    def test_input_removal_mid_effect_then_same_wheel_replug_resumes_the_latest_effect(self):
        self.check_replug_resumes(usb_write_fails=False)

    def test_usb_write_failure_mid_effect_then_same_wheel_replug_resumes_the_latest_effect(self):
        self.check_replug_resumes(usb_write_fails=True)

    def check_replug_resumes(self, *, usb_write_fails):
        self.unplug_after_first_play(usb_write_fails=usb_write_fails)
        polls = []

        def connections():
            polls.append(self.first.closed)
            if len(polls) == 1:
                # A game update arrives while the wheel is away.
                self.virtual.send_upload(constant(16000))
                return set()
            return {KEY}

        def attach():
            self.motor.attach(self.second)
            return self.sources[1]

        second_write = self.second.write

        def resumed(packet):
            second_write(packet)
            if packet[1] == 0x0a and packet[3] == 1:
                self.end_session()

        self.second.write = resumed
        reconnector = Reconnector(attach, connections, timeout=5, retry=0.01, settle=1)
        with self.assertLogs(level="INFO") as logs:
            self.run_relay(reconnector)
        output = "\n".join(logs.output)
        self.assertIn(hotplug.DISCONNECTED, output)
        self.assertIn(hotplug.RECONNECTED, output)
        self.assertTrue(polls[0], "Motor output must stop before looking for the wheel")
        self.assertTrue(self.first.closed)
        self.assertTrue(self.sources[0].closed)
        # Only STOP operations follow the last pulse on the removed wheel.
        after_play = self.first.reports[self.first.reports.index(
            next(p for p in self.first.reports if p[1] == 0x0a)) + 1:]
        self.assertTrue(all(p[1] == 0x0a and p[3] == 3 for p in after_play), after_play)
        self.assertIn((e.EV_KEY, e.BTN_TRIGGER, 0), self.virtual.writes)
        self.assertIn((e.EV_KEY, e.BTN_THUMB, 0), self.virtual.writes)
        self.assertEqual(self.virtual.copied, 2)
        self.assertEqual(constant_levels(self.second), [round(16000 * 10000 / 32767)])
        self.assertEqual(commands(self.second)[-3:], [0x01, 0x05, 0x0a])
        self.assertFalse(self.virtual.closed)

    def test_changed_wheel_replug_stays_detached_without_motor_output(self):
        self.unplug_after_first_play(usb_write_fails=False)
        polls = []

        def connections():
            polls.append(None)
            if len(polls) == 4:
                self.end_session()
            return {OTHER_KEY}

        attach = Mock(side_effect=IdentityMismatch(
            "Connected wheel is a SIMAGIC Alpha Mini, not the SIMAGIC Alpha Ultimate that started this session"))
        reconnector = Reconnector(attach, connections, timeout=5, retry=0.01, settle=1)
        with self.assertLogs(level="INFO") as logs:
            self.run_relay(reconnector)
        output = "\n".join(logs.output)
        self.assertEqual(output.count(hotplug.REJECTED), 1)
        self.assertIn("Alpha Mini", output)
        self.assertEqual(attach.call_count, 1)
        self.assertFalse(self.motor.attached)
        self.assertEqual(self.second.reports, [])
        self.assertNotIn(hotplug.RECONNECTED, output)

    def test_wheel_that_never_returns_ends_the_session_after_the_timeout(self):
        self.unplug_after_first_play(usb_write_fails=False)
        reconnector = Reconnector(Mock(), set, timeout=0.05, retry=0.01)
        with self.assertLogs(level="INFO"), self.assertRaises(OSError) as error:
            self.run_relay(reconnector)
        self.assertIn("did not reconnect", str(error.exception))
        self.assertFalse(self.motor.attached)

    def test_detached_bridge_sleeps_between_checks(self):
        self.unplug_after_first_play(usb_write_fails=False)
        polls = []

        def connections():
            polls.append(None)
            return set()

        reconnector = Reconnector(Mock(), connections, timeout=5, retry=0.05)
        with patch.object(Reconnector, "poll", autospec=True, side_effect=Reconnector.poll) as poll:
            timer = threading.Timer(0.3, self.end_session)
            timer.start()
            try:
                with self.assertLogs(level="INFO"):
                    self.run_relay(reconnector)
            finally:
                timer.cancel()
        # About six checks in 0.3 s, not a spin loop.
        self.assertLess(poll.call_count, 20)
        self.assertLessEqual(len(polls), 8)

    def test_without_a_reconnector_a_disconnect_still_ends_the_session(self):
        self.unplug_after_first_play(usb_write_fails=False)
        with self.assertRaises(OSError) as error:
            self.run_relay(None)
        self.assertEqual(error.exception.errno, errno.ENODEV)


class ReattachWheelTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.event = self.root / "event7"
        self.event.write_bytes(b"")
        self.usb = self.root / "usb"
        self.usb.mkdir()
        (self.usb / "serial").write_text("SN1\n", encoding="ascii")
        self.profile = SimpleNamespace(model="Alpha Ultimate", descriptor_sha256="a" * 64,
                                       usb_revision="0210", output_matches=True,
                                       usb_path=self.usb, usb_inode=55, event_path=self.event)
        self.opened = []
        test = self

        class Source:
            def __init__(self, path, *, model=None):
                self.fd = os.open(path, os.O_RDONLY)
                self.model = model
                self.grabbed = False
                self.closed = False
                test.opened.append(self)

            def capabilities(self):
                return {e.EV_ABS: [(e.ABS_X, AbsInfo(0, -32768, 32767, 0, 0, 0))],
                        e.EV_KEY: [e.BTN_TRIGGER]}

            def native_identity(self):
                return {"version": 0x111}

            def grab(self):
                self.grabbed = True

            def close(self):
                os.close(self.fd)
                self.closed = True

        self.addCleanup(lambda: [os.close(s.fd) for s in self.opened if not s.closed])
        patches = [patch.object(wheel_probe, "select_wheel", return_value=self.profile),
                   patch.object(wheel_probe, "WheelSource", Source)]
        for active in patches:
            active.start()
            self.addCleanup(active.stop)

    def test_verified_wheel_is_grabbed_and_reattached(self):
        motor = Mock()
        on_attached = Mock()
        with patch.object(wheel_probe, "HidOutput", return_value="hid") as hid:
            source = wheel_probe.reattach_wheel(identity(), grab=True, motor=motor,
                                                output_options={"native": True}, on_attached=on_attached)
        self.assertTrue(source.grabbed)
        self.assertEqual(source.model, "Alpha Ultimate")
        hid.assert_called_once_with(self.event, expected_usb=(str(self.usb), 55), native=True)
        motor.attach.assert_called_once_with("hid")
        on_attached.assert_called_once_with(self.profile)

    def test_changed_serial_is_rejected_before_grab_or_motor_output(self):
        (self.usb / "serial").write_text("SN2\n", encoding="ascii")
        motor = Mock()
        with patch.object(wheel_probe, "HidOutput") as hid, self.assertRaises(IdentityMismatch):
            wheel_probe.reattach_wheel(identity(), grab=True, motor=motor)
        hid.assert_not_called()
        motor.attach.assert_not_called()
        self.assertFalse(self.opened[0].grabbed)
        self.assertTrue(self.opened[0].closed)

    def test_failed_motor_attach_closes_the_input(self):
        motor = Mock()
        motor.attach.side_effect = OSError(errno.EIO, "I/O error")
        with patch.object(wheel_probe, "HidOutput"), self.assertRaises(OSError):
            wheel_probe.reattach_wheel(identity(), grab=True, motor=motor)
        self.assertTrue(self.opened[0].closed)


class ExperimentalReattachTest(ReattachWheelTest):
    """A replugged untested base gets motor output back only with its saved opt-in."""

    def setUp(self):
        super().setUp()
        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        env = patch.dict(os.environ, {"XDG_CONFIG_HOME": config.name})
        env.start()
        self.addCleanup(env.stop)
        self.report = dict(model="Alpha Mini", usb_id="0483:0522", usb_revision="0210",
                           descriptor_sha256="a" * 64, ffb_tier="experimental")
        self.profile.model = "Alpha Mini"
        self.profile.update = None
        self.output = SimpleNamespace(
            verified=False, trial_allowed=True, output_matches=True, experimental=True,
            raw_path=self.root / "hidraw7", usb_path=self.usb, usb_inode=55,
            ffb=SimpleNamespace(tier="experimental", reason="Untested descriptor."),
            diagnostics=lambda: self.report)

    def reattach(self):
        motor = Mock()
        real_open = os.open
        raw_opens = []

        def open_raw_guard(path, *args, **kwargs):
            if Path(path) == self.output.raw_path:
                raw_opens.append(path)
                raise OSError(errno.EACCES, "stop before opening")
            return real_open(path, *args, **kwargs)

        open_raw = SimpleNamespace(assert_not_called=lambda: self.assertEqual(raw_opens, []),
                                   assert_called_once=lambda: self.assertEqual(len(raw_opens), 1))
        with (patch("motor.select_wheel", return_value=self.output),
              patch("motor.os.open", side_effect=open_raw_guard)):
            try:
                wheel_probe.reattach_wheel(identity(model="Alpha Mini"), grab=True, motor=motor,
                                           output_options={"native": True})
            except (OSError, ValueError) as error:
                return motor, open_raw, error
        return motor, open_raw, None

    def test_reattach_without_saved_opt_in_never_opens_output(self):
        motor, open_raw, error = self.reattach()
        self.assertIsInstance(error, ValueError)
        self.assertIn("experimental", str(error))
        open_raw.assert_not_called()
        motor.attach.assert_not_called()
        self.assertTrue(self.opened[-1].closed)

    def test_reattach_with_saved_opt_in_reaches_output(self):
        from device_consent import set_experimental_ffb
        set_experimental_ffb(self.report, True)
        motor, open_raw, error = self.reattach()
        open_raw.assert_called_once()
        self.assertIsInstance(error, OSError)
        motor.attach.assert_not_called()

    # The inherited verified-wheel checks run in ReattachWheelTest.
    test_verified_wheel_is_grabbed_and_reattached = None
    test_changed_serial_is_rejected_before_grab_or_motor_output = None
    test_failed_motor_attach_closes_the_input = None


class CommandLineTest(unittest.TestCase):
    def test_negative_reconnect_timeout_is_rejected(self):
        proc = subprocess.run([sys.executable, str(PROBE), "--synthetic", "--reconnect-timeout", "-1"],
                              capture_output=True, text=True, timeout=5)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--reconnect-timeout", proc.stderr)


if __name__ == "__main__":
    unittest.main()
