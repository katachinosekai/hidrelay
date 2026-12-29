"""Packet-level checks for condition, sine and teardown reports with simulated USB output."""

import errno
import random
import struct
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from evdev import ecodes as e, ff

from check_motor import SimulatedHid
from motor import (
    LIVE_DAMPER_LIMIT, LIVE_STEERING_LIMIT, NATIVE_LIMIT, PULSE_MS, SINE_MIN_PERIOD_MS, Motor,
    condition_report,
)
from wheel_probe import build_parser, ff_capabilities, log_feedback, resolve_firmware_extras


PROBE = Path(__file__).resolve().parents[1] / "app" / "wheel_probe.py"


def hexbytes(text):
    return bytes.fromhex(text).ljust(21, b"\0")


def condition(kind, effect_id, center=0, right=0, left=0, right_sat=0xffff, left_sat=0xffff, deadband=0):
    axes = (ff.Condition * 2)()
    axes[0] = ff.Condition(right_sat, left_sat, right, left, deadband, center)
    return ff.Effect(kind, effect_id, 0, ff.Trigger(), ff.Replay(),
                     ff.EffectType(ff_condition_effect=axes))


def periodic(effect_id, magnitude, *, waveform=e.FF_SINE, offset=0, phase=0, period=100):
    wave = ff.Periodic(waveform, period, magnitude, offset, phase, ff.Envelope())
    return ff.Effect(e.FF_PERIODIC, effect_id, 0x4000, ff.Trigger(), ff.Replay(),
                     ff.EffectType(ff_periodic_effect=wave))


def c_div(a, b):
    """C integer division, truncating toward zero."""
    quotient = abs(a) // abs(b)
    return quotient if (a < 0) == (b < 0) else -quotient


def simagic_ff_signed_10k(value):
    # simagic-ff sm_rescale_signed_to_10k: i * 10000 / 0x7fff or i * -10000 / -0x8000.
    if value == 0:
        return 0
    return c_div(value * 10000, 0x7fff) if value > 0 else c_div(value * -10000, -0x8000)


def simagic_ff_condition(block, center, right, left, right_sat, left_sat, deadband):
    """Independent model of the bytes simagic-ff writes for one condition axis."""
    fields = (
        simagic_ff_signed_10k(center),
        simagic_ff_signed_10k(right),
        simagic_ff_signed_10k(left),
        c_div(right_sat * 20000, 0xffff) - 10000,
        c_div(left_sat * 20000, 0xffff) - 10000,
        c_div(deadband * 10000, 0xffff),
    )
    payload = b"".join((value & 0xffff).to_bytes(2, "little") for value in fields)
    return (bytes((1, 0x03, block, 0)) + payload).ljust(21, b"\0")


def assert_within_one_unit(case, packet, reference):
    """HIDRelay rounds to the nearest unit where simagic-ff truncates."""
    case.assertEqual(packet[:4], reference[:4])
    ours, theirs = struct.unpack_from("<6h", packet, 4), struct.unpack_from("<6h", reference, 4)
    for value, expected in zip(ours, theirs):
        case.assertLessEqual(abs(value - expected), 1, (ours, theirs))


class Harness(unittest.TestCase):
    def setUp(self):
        self.hid = SimulatedHid()
        self.time = 5.0

    def motor(self, hid=None, **options):
        hid = self.hid if hid is None else hid
        motor = Motor(hid, lambda: self.time, **options)
        if motor.native:
            # Settle the initial firmware gain so packet indexes start at the effect.
            motor.send_native_gain(65535)
            hid.reports.clear()
        return motor

    def commands(self, start=0):
        return [bytes(packet[1:4]) for packet in self.hid.reports[start:]]


class ConditionEffects(Harness):
    def test_native_condition_vectors_match_simagic_ff_bytes(self):
        vectors = (
            (e.FF_SPRING, dict(right=16384, left=16384),
             "01 03 06 00 0000 8813 8813 1027 1027 0000"),
            (e.FF_FRICTION, dict(center=-8192, right=32767, left=3277, deadband=655),
             "01 03 07 00 3cf6 1027 e803 1027 1027 6400"),
            (e.FF_INERTIA, dict(right=6553, left=6553),
             "01 03 09 00 0000 d007 d007 1027 1027 0000"),
        )
        for kind, fields, expected in vectors:
            with self.subTest(effect=e.FF[kind]):
                self.hid.reports.clear()
                motor = self.motor(native=True)
                self.assertTrue(motor.upload(condition(kind, 3, **fields)))
                motor.play(3, 1)
                motor.pump()
                block = bytes.fromhex(expected)[2]
                self.assertEqual(self.hid.reports[0],
                                 hexbytes(f"01 01 {block:02x} 01 {PULSE_MS:02x} 00 00 00 00 00 ff ff 04 3f"))
                self.assertEqual(self.hid.reports[1], hexbytes(expected))
                assert_within_one_unit(self, self.hid.reports[1], simagic_ff_condition(
                    block, *(fields.get(name, default) for name, default in (
                        ("center", 0), ("right", 0), ("left", 0), ("right_sat", 0xffff),
                        ("left_sat", 0xffff), ("deadband", 0)))))
                self.assertEqual(self.hid.reports[2], hexbytes(f"01 0a {block:02x} 01 01"))

    def test_random_full_saturation_conditions_match_simagic_ff(self):
        rng = random.Random(0x5eed)
        for _ in range(500):
            block = rng.choice((0x06, 0x07, 0x09))
            center = rng.randint(-32768, 32767)
            right, left = rng.randint(0, 32767), rng.randint(0, 32767)
            deadband = rng.randint(0, 0xffff)
            values = (center, right, left, 0xffff, 0xffff, deadband)
            assert_within_one_unit(self, condition_report(block, values, 1, native=True),
                                   simagic_ff_condition(block, *values[:3], 0xffff, 0xffff, deadband))

    def test_partial_saturation_keeps_hidrelay_unsigned_encoding(self):
        # simagic-ff maps saturation 0..0xffff onto -10000..10000, so half
        # saturation becomes -1. HIDRelay keeps its tested damper encoding and
        # the vendor model's unsigned 0..10000 range.
        packet = condition_report(0x06, (0, 0, 0, 32767, 0, 0), 1, native=True)
        self.assertEqual(packet[10:14], struct.pack("<2H", 5000, 0))
        self.assertEqual(simagic_ff_condition(0x06, 0, 0, 0, 32767, 0, 0)[10:14],
                         struct.pack("<2h", -1, -10000))

    def test_balanced_mode_caps_conditions_like_the_damper(self):
        motor = self.motor()
        motor.set_gain(65535)
        motor.upload(condition(e.FF_SPRING, 4, center=3277, right=32767, left=32767, deadband=6553))
        motor.play(4, 1)
        motor.pump()
        self.assertEqual(self.hid.reports[1], hexbytes(
            "01 03 06 00 e803 3c00 3c00 3c00 3c00 e803"))
        self.assertEqual(LIVE_DAMPER_LIMIT, 0x3c)

    def test_negative_coefficients_are_relayed_as_absolute_values(self):
        motor = self.motor(native=True)
        motor.upload(condition(e.FF_SPRING, 0, right=-32768, left=-100))
        motor.upload(condition(e.FF_FRICTION, 1, right=500, left=-1))
        motor.play(0, 1)
        motor.play(1, 1)
        motor.pump()
        params = [struct.unpack_from("<2h", p, 6) for p in self.hid.reports if p[1] == 0x03]
        # Like the SimPro driver: |coeff|. The shared budget then scales both blocks.
        self.assertEqual(params, [(5000, 15), (76, 0)])
        self.assertEqual(motor.negative_coefficients, 2)

    def test_damper_still_relays_negative_coefficients_unchanged(self):
        motor = self.motor(native=True)
        motor.upload(condition(e.FF_DAMPER, 0, right=-32768, left=32767))
        motor.play(0, 1)
        motor.pump()
        self.assertEqual(struct.unpack_from("<2h", self.hid.reports[1], 6), (-NATIVE_LIMIT, NATIVE_LIMIT))

    def test_condition_watchdog_and_shutdown_stop_used_blocks(self):
        motor = self.motor()
        motor.upload(condition(e.FF_INERTIA, 2, right=1000, left=1000))
        motor.play(2, 1)
        motor.pump()
        self.time += 0.140
        with self.assertLogs(level="INFO") as logs:
            motor.pump()
        self.assertEqual(self.hid.reports[-1], hexbytes("01 0a 09 03 00"))
        self.assertIn("FF_INERTIA effect_id=2", logs.output[0])
        start = len(self.hid.reports)
        with self.assertLogs(level="INFO") as logs:
            motor.close()
        self.assertEqual(self.commands(start), [b"\x0a\x01\x03", b"\x0a\x05\x03", b"\x0a\x09\x03"])
        self.assertIn("ff_inertia_uploads=1", logs.output[-1])

    def test_steering_only_accepts_but_drops_conditions(self):
        motor = self.motor(steering_only=True)
        self.assertTrue(motor.upload(condition(e.FF_SPRING, 0, right=32767, left=32767)))
        motor.play(0, 1)
        motor.pump()
        self.assertEqual(self.hid.reports, [])


class SineEffects(Harness):
    def test_sine_is_rejected_unless_enabled(self):
        motor = self.motor(native=True)
        self.assertFalse(motor.upload(periodic(0, 16384)))
        motor.play(0, 1)
        motor.pump()
        self.assertEqual(self.hid.reports, [])
        self.assertEqual(motor.rejected_uploads, 1)

    def test_native_sine_vector(self):
        motor = self.motor(native=True, sine=True)
        self.assertTrue(motor.upload(periodic(7, 16384, offset=-3277, phase=16384, period=100)))
        motor.play(7, 1)
        motor.pump()
        self.assertEqual(self.hid.reports[0], hexbytes(f"01 01 02 01 {PULSE_MS:02x} 00 00 00 00 00 ff ff 04 3f"))
        expected = hexbytes("01 04 02 8813 18fc 2823 64000000")
        self.assertEqual(self.hid.reports[1], expected)
        self.assertEqual(self.hid.reports[2], hexbytes("01 0a 02 01 01"))
        # simagic-ff writes the same magnitude and offset bytes but rescales the
        # phase and period words, so only bytes 3-6 are shared.
        simagic_ff = hexbytes("01 04 02 8813 18fc 8813 1e00")
        self.assertEqual(expected[3:7], simagic_ff[3:7])
        self.assertNotEqual(expected[7:11], simagic_ff[7:11])

    def test_sine_caps_magnitude_and_offset_to_the_torque_budget(self):
        motor = self.motor(sine=True)
        motor.set_gain(65535)
        motor.upload(periodic(1, -32768, offset=32767, phase=0, period=40))
        motor.play(1, 1)
        motor.pump()
        magnitude, offset, phase, period = struct.unpack_from("<HhHI", self.hid.reports[1], 3)
        self.assertEqual((magnitude, offset, phase, period), (LIVE_STEERING_LIMIT, 0, 18000, 40))
        self.time += 0.010
        motor.upload(periodic(1, 393, offset=-32768, period=40))
        motor.pump()
        magnitude, offset = struct.unpack_from("<Hh", self.hid.reports[-1], 3)
        self.assertEqual((magnitude, offset), (120, -(LIVE_STEERING_LIMIT - 120)))

        native = self.motor(SimulatedHid(), native=True, sine=True)
        native.upload(periodic(1, 24575, offset=-32768))
        native.play(1, 1)
        native.pump()
        magnitude, offset = struct.unpack_from("<Hh", native.output.reports[1], 3)
        self.assertEqual((magnitude, offset), (7500, -(NATIVE_LIMIT - 7500)))

    def test_sine_period_floor_and_unsupported_waveforms(self):
        motor = self.motor(native=True, sine=True)
        motor.upload(periodic(0, 1000, period=1))
        motor.play(0, 1)
        motor.pump()
        self.assertEqual(struct.unpack_from("<I", self.hid.reports[1], 9)[0], SINE_MIN_PERIOD_MS)
        for waveform in (e.FF_SQUARE, e.FF_TRIANGLE, e.FF_SAW_UP, e.FF_SAW_DOWN, e.FF_CUSTOM):
            with self.subTest(waveform=waveform), self.assertLogs(level="INFO"):
                self.assertFalse(motor.upload(periodic(1, 1000, waveform=waveform)))
        with self.assertLogs(level="INFO"):
            self.assertFalse(motor.upload(periodic(1, 1000, period=0)))
        self.assertNotIn(1, motor.effects)

    def test_sine_watchdog_stops_its_block(self):
        motor = self.motor(native=True, sine=True)
        motor.upload(periodic(0, 1000))
        motor.play(0, 1)
        motor.pump()
        self.time += 0.140
        with self.assertLogs(level="INFO"):
            motor.pump()
        self.assertEqual(self.hid.reports[-1], hexbytes("01 0a 02 03 00"))


class Teardown(Harness):
    def test_disabled_by_default(self):
        motor = self.motor(native=True)
        motor.prepare()
        motor.upload(condition(e.FF_SPRING, 0, right=100, left=100))
        motor.play(0, 1)
        motor.pump()
        with patch("motor.time.sleep"):
            motor.close()
        self.assertFalse(any(p[1] in (0x0b, 0x45) for p in self.hid.reports))

    def test_arm_sends_stop_all_and_release_after_block_stops(self):
        motor = self.motor(teardown=True)
        motor.prepare()
        self.assertEqual(self.hid.reports, [
            hexbytes("01 0a 01 03 00"), hexbytes("01 0a 05 03 00"),
            hexbytes("01 0b 03"), hexbytes("01 45 01"), hexbytes("01 45 05"),
            hexbytes("01 40 ff"),
        ])

    def test_native_shutdown_orders_mute_stop_expiry_teardown_then_gain(self):
        motor = self.motor(native=True, teardown=True, sine=True)
        motor.prepare()
        motor.upload(periodic(0, 1000))
        motor.upload(condition(e.FF_FRICTION, 1, right=100, left=100))
        motor.play(0, 1)
        motor.play(1, 1)
        motor.pump()
        start = len(self.hid.reports)
        order = []
        with patch("motor.time.sleep", side_effect=lambda s: order.append(("sleep", s))):
            write = self.hid.write
            with patch.object(self.hid, "write", side_effect=lambda p: (order.append(bytes(p[1:3])), write(p))):
                motor.close()
        self.assertEqual(order, [
            b"\x40\x00", b"\x0a\x01", b"\x0a\x05", b"\x0a\x07", b"\x0a\x02",
            ("sleep", PULSE_MS / 1000),
            b"\x0b\x03", b"\x45\x01", b"\x45\x05", b"\x45\x07", b"\x45\x02",
            b"\x40\xff",
        ])
        self.assertEqual(len(self.hid.reports) - start, 11)
        self.assertTrue(self.hid.closed)

    def test_lost_wheel_skips_remaining_teardown_and_still_closes(self):
        motor = self.motor(teardown=True)
        write = self.hid.write

        def unplugged(packet):
            if packet[1] == 0x0b:
                raise OSError(errno.ENODEV, "No such device")
            write(packet)

        with patch.object(self.hid, "write", side_effect=unplugged), self.assertLogs(level="ERROR") as logs:
            motor.close()
        self.assertIn("teardown", logs.output[0])
        self.assertEqual(self.commands(), [b"\x0a\x01\x03", b"\x0a\x05\x03"])
        self.assertTrue(self.hid.closed)

    def test_failed_block_stop_still_tries_stop_all_but_keeps_gain_muted(self):
        motor = self.motor(native=True, teardown=True)
        self.hid.fail_command = 0x01
        with self.assertLogs(level="ERROR"):
            motor.close()
        # The constant stop and the block-1 release both fail (simulated); the
        # firmware stop-all still goes out and the gain stays muted.
        self.assertEqual(self.commands(), [b"\x40\x00\x00", b"\x0a\x05\x03", b"\x0b\x03\x00"])
        self.assertTrue(self.hid.closed)


class VirtualWheelRequests(unittest.TestCase):
    def upload_through_uinput(self, effect, motor):
        target = Mock()
        request = SimpleNamespace(effect=effect, retval=None)
        target.begin_upload.return_value = request
        uploaded = {}
        event = SimpleNamespace(type=e.EV_UINPUT, code=e.UI_FF_UPLOAD, value=1)
        log_feedback(target, event, uploaded, motor)
        target.end_upload.assert_called_once_with(request)
        return request.retval, uploaded

    def test_unsupported_waveform_returns_einval_to_the_game(self):
        motor = Motor(SimulatedHid(), sine=True)
        with self.assertLogs(level="INFO"):
            retval, uploaded = self.upload_through_uinput(periodic(3, 1000, waveform=e.FF_SQUARE), motor)
        self.assertEqual((retval, uploaded), (-errno.EINVAL, {}))
        retval, uploaded = self.upload_through_uinput(periodic(4, 1000), motor)
        self.assertEqual((retval, uploaded), (0, {4: "FF_PERIODIC"}))

    def test_advertised_effects_follow_the_sine_flag(self):
        base = ff_capabilities()
        self.assertTrue({e.FF_CONSTANT, e.FF_DAMPER, e.FF_SPRING, e.FF_FRICTION, e.FF_INERTIA} <= set(base))
        self.assertFalse({e.FF_PERIODIC, e.FF_SINE} & set(base))
        self.assertTrue({e.FF_PERIODIC, e.FF_SINE} <= set(ff_capabilities(sine=True)))
        self.assertFalse({e.FF_SQUARE, e.FF_TRIANGLE, e.FF_RAMP} & set(ff_capabilities(sine=True)))

    def run_probe(self, *args):
        return subprocess.run([sys.executable, str(PROBE), *args], capture_output=True, text=True, timeout=30)

    def test_sine_and_teardown_default_on_only_for_verified_bases(self):
        parser = build_parser()
        verified = SimpleNamespace(verified=True, model="Alpha Ultimate")
        experimental = SimpleNamespace(verified=False, model="Alpha Mini")
        alpha = SimpleNamespace(verified=False, model="Alpha")
        for profile, expected in ((verified, True), (None, True), (experimental, False), (alpha, False)):
            with self.subTest(profile=profile):
                args = parser.parse_args([])
                self.assertIsNone(args.sine_effects)
                self.assertIsNone(args.teardown_commands)
                resolve_firmware_extras(args, profile)
                self.assertIs(args.sine_effects, expected)
                self.assertIs(args.teardown_commands, expected)
        for profile in (verified, experimental):
            with self.subTest(opt_out=profile.model):
                args = parser.parse_args(["--no-sine-effects", "--no-teardown-commands"])
                resolve_firmware_extras(args, profile)
                self.assertFalse(args.sine_effects or args.teardown_commands)
        args = parser.parse_args(["--sine-effects", "--teardown-commands"])
        resolve_firmware_extras(args, experimental)
        self.assertTrue(args.sine_effects and args.teardown_commands)
        args = parser.parse_args(["--sine-effects"])
        resolve_firmware_extras(args, experimental)
        self.assertEqual((args.sine_effects, args.teardown_commands), (True, False))
        result = self.run_probe("--help")
        for flag in ("--sine-effects", "--no-sine-effects", "--teardown-commands", "--no-teardown-commands"):
            self.assertIn(flag, result.stdout)
        self.assertIn("verified like the Alpha Ultimate", " ".join(result.stdout.split()))

    def test_opt_in_and_opt_out_flags_conflict(self):
        for flag in ("sine-effects", "teardown-commands"):
            with self.subTest(flag=flag):
                result = self.run_probe(f"--{flag}", f"--no-{flag}", "--position", "--device", "/nonexistent")
                self.assertIn("not allowed with", result.stderr)
                result = self.run_probe(f"--{flag}", "--position", "--device", "/nonexistent")
                self.assertNotIn("unrecognized", result.stderr)

if __name__ == "__main__":
    unittest.main()
