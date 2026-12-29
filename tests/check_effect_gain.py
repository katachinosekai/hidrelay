"""Per-effect gain, negative coefficients and rounding against the documented SimPro driver.

Wine's winebus (evdev and SDL backends) folds a DirectInput effect's dwGain into
the Linux FF constant level and periodic magnitude before the upload reaches
uinput (level * gain_percent / 100); ff_effect has no gain field of its own, and
conditions arrive without it. These checks feed Motor such folded effects.
"""

import struct
import unittest

from evdev import ecodes as e, ff

from check_ffb_effects import condition, periodic
from check_motor import SimulatedHid
from motor import (
    LIVE_DAMPER_LIMIT, LIVE_STEERING_LIMIT, NATIVE_LIMIT, PULSE_MS, STALE_SECONDS,
    STEERING_ONLY_LIMIT, Motor, gain_byte, gain_report, pack_sine, signed_scale,
)


def c_div(a, b):
    quotient = abs(a) // abs(b)
    return quotient if (a < 0) == (b < 0) else -quotient


def wine_level(di_value, gain=10000):
    """A DirectInput value (+-10000) and dwGain as the Linux level Wine uploads."""
    di_value = max(-10000, min(di_value, 10000))
    percent = gain * 100 // 10000
    return c_div(c_div(di_value * 0x7fff, 10000) * percent, 100)


def constant(effect_id, level):
    values = ff.EffectType(ff_constant_effect=ff.Constant(level, ff.Envelope()))
    return ff.Effect(e.FF_CONSTANT, effect_id, 0x4000, ff.Trigger(), ff.Replay(), values)


GAINS = (0, 2500, 5000, 10000)
MODES = {
    "native": (dict(native=True, sine=True), NATIVE_LIMIT, NATIVE_LIMIT),
    "bounded": (dict(sine=True), LIVE_STEERING_LIMIT, LIVE_DAMPER_LIMIT),
    "steering_only": (dict(steering_only=True), STEERING_ONLY_LIMIT, 0),
}


class Harness(unittest.TestCase):
    def setUp(self):
        self.time = 3.0

    def motor(self, **options):
        hid = SimulatedHid()
        motor = Motor(hid, lambda: self.time, **options)
        if not motor.native:
            motor.set_gain(65535)
        return motor, hid

    def parameters(self, hid, command):
        return [p for p in hid.reports if p[1] == command]


class EffectGain(Harness):
    def constant_output(self, options, level):
        motor, hid = self.motor(**options)
        motor.upload(constant(0, level))
        motor.play(0, 1)
        motor.pump()
        return struct.unpack_from("<h", self.parameters(hid, 0x05)[0], 3)[0]

    def sine_output(self, options, level, offset=0):
        motor, hid = self.motor(**options)
        motor.upload(periodic(1, level, offset=offset))
        motor.play(1, 1)
        motor.pump()
        return struct.unpack_from("<Hh", self.parameters(hid, 0x04)[0], 3)

    def test_constant_gain_scales_output_and_never_raises_it(self):
        for mode, (options, steering_cap, _) in MODES.items():
            for di in (10000, 4000, -4000, 600, 150):
                full = self.constant_output(options, wine_level(di))
                for gain in GAINS:
                    with self.subTest(mode=mode, di=di, gain=gain):
                        out = self.constant_output(options, wine_level(di, gain))
                        self.assertLessEqual(abs(out), abs(full))
                        self.assertLessEqual(abs(out), steering_cap)
                        if mode == "native":
                            self.assertEqual(out, c_div(di * (gain * 100 // 10000), 100))

    def test_half_gain_constant_is_half_of_full(self):
        self.assertEqual(self.constant_output(MODES["native"][0], wine_level(4000)), 4000)
        self.assertEqual(self.constant_output(MODES["native"][0], wine_level(4000, 5000)), 2000)
        bounded = MODES["bounded"][0]
        self.assertEqual(self.constant_output(bounded, wine_level(150)), 150)
        self.assertEqual(self.constant_output(bounded, wine_level(150, 5000)), 75)
        self.assertEqual(self.constant_output(bounded, wine_level(150, 0)), 0)

    def test_periodic_gain_scales_magnitude_within_the_steering_budget(self):
        for mode in ("native", "bounded"):
            options, cap, _ = MODES[mode]
            for di in (10000, 3000, 200):
                full, _ = self.sine_output(options, wine_level(di), offset=wine_level(-1000))
                for gain in GAINS:
                    with self.subTest(mode=mode, di=di, gain=gain):
                        magnitude, offset = self.sine_output(options, wine_level(di, gain),
                                                             offset=wine_level(-1000))
                        self.assertLessEqual(magnitude, full)
                        self.assertLessEqual(magnitude + abs(offset), cap)
        self.assertEqual(self.sine_output(MODES["native"][0], wine_level(3000, 5000))[0], 1500)

    def test_condition_gain_scales_down_and_keeps_the_condition_cap(self):
        # Per-effect gain does not reach conditions on the evdev path; the game's
        # FF_GAIN does, and only lowers bounded output.
        for kind in (e.FF_DAMPER, e.FF_SPRING, e.FF_FRICTION, e.FF_INERTIA):
            outputs = []
            for gain in (65535, 49151, 32767, 16383, 0):
                motor, hid = self.motor()
                motor.set_gain(gain)
                motor.upload(condition(kind, 2, right=wine_level(50), left=wine_level(10000)))
                motor.play(2, 1)
                motor.pump()
                params = struct.unpack_from("<6h", self.parameters(hid, 0x03)[0], 4)
                self.assertTrue(all(abs(v) <= LIVE_DAMPER_LIMIT for v in params[1:5]), params)
                self.assertLessEqual(params[1], 50)
                outputs.append(params[1])
            with self.subTest(kind=e.FF[kind]):
                self.assertEqual(outputs, sorted(outputs, reverse=True))
                self.assertEqual((outputs[0], outputs[2], outputs[-1]), (50, 25, 0))

    def test_effect_report_gain_byte_and_pulse_are_unchanged(self):
        motor, hid = self.motor(native=True)
        motor.upload(constant(0, wine_level(4000, 5000)))
        motor.play(0, 1)
        motor.pump()
        self.assertEqual(self.parameters(hid, 0x01)[0][1:14], bytes.fromhex("01 01 01 32 00 00 00 00 00 ff ff 04 3f"))
        self.assertEqual(PULSE_MS, 0x32)


class NegativeCoefficients(Harness):
    def test_spring_friction_inertia_send_absolute_values(self):
        for kind, block in ((e.FF_SPRING, 6), (e.FF_FRICTION, 7), (e.FF_INERTIA, 9)):
            with self.subTest(kind=e.FF[kind]):
                motor, hid = self.motor(native=True)
                motor.upload(condition(kind, 0, right=wine_level(-2000), left=wine_level(12000)))
                motor.play(0, 1)
                motor.pump()
                packet = self.parameters(hid, 0x03)[0]
                self.assertEqual(packet[2], block)
                self.assertEqual(struct.unpack_from("<2h", packet, 6), (2000, 10000))
                self.assertEqual(motor.negative_coefficients, 1)

    def test_most_negative_coefficient_is_capped(self):
        motor, hid = self.motor(native=True)
        motor.upload(condition(e.FF_SPRING, 0, right=-32768, left=-32768))
        motor.play(0, 1)
        motor.pump()
        self.assertEqual(struct.unpack_from("<2h", self.parameters(hid, 0x03)[0], 6),
                         (NATIVE_LIMIT, NATIVE_LIMIT))

    def test_bounded_mode_keeps_the_condition_cap(self):
        motor, hid = self.motor()
        motor.upload(condition(e.FF_SPRING, 0, right=-32768, left=-32768))
        motor.play(0, 1)
        motor.pump()
        params = struct.unpack_from("<6h", self.parameters(hid, 0x03)[0], 4)
        self.assertEqual(params[1:5], (LIVE_DAMPER_LIMIT,) * 4)

    def test_damper_keeps_its_signed_coefficients(self):
        motor, hid = self.motor(native=True)
        motor.upload(condition(e.FF_DAMPER, 0, right=-32768, left=32767))
        motor.play(0, 1)
        motor.pump()
        self.assertEqual(struct.unpack_from("<2h", self.parameters(hid, 0x03)[0], 6),
                         (-NATIVE_LIMIT, NATIVE_LIMIT))
        self.assertEqual(motor.negative_coefficients, 0)


class Rounding(Harness):
    def test_directinput_values_survive_the_linux_scale(self):
        for di in range(-10000, 10001):
            self.assertEqual(signed_scale(wine_level(di), 1, NATIVE_LIMIT), di)

    def test_documented_cases(self):
        self.assertEqual(signed_scale(wine_level(2500), 1, NATIVE_LIMIT), 2500)
        self.assertEqual(signed_scale(wine_level(1), 1, NATIVE_LIMIT), 1)
        self.assertEqual(signed_scale(-32768, 1, NATIVE_LIMIT), -NATIVE_LIMIT)
        self.assertEqual(gain_report(5000 * 0xffff // 10000)[1:3], b"\x40\x80")

    def test_gain_byte_matches_directinput_divided_by_39(self):
        for di in range(0, 10001):
            self.assertEqual(gain_byte(di * 0xffff // 10000), min(di // 39, 255))
        self.assertEqual((gain_byte(0), gain_byte(13107), gain_byte(65535)), (0, 0x33, 0xff))

    def test_sine_phase_survives_the_linux_scale(self):
        for hundredths in range(0, 36000):
            linux = hundredths * 0x10000 // 36000 & 0xffff
            self.assertEqual(struct.unpack_from("<H", pack_sine((0, 0, linux, 100)), 7)[0], hundredths)

    def test_bounded_rounding_never_exceeds_caps(self):
        for level in range(-32768, 32768, 7):
            for gain in (1, 0.5, 0.2):
                self.assertLessEqual(abs(signed_scale(level, gain, LIVE_STEERING_LIMIT)), LIVE_STEERING_LIMIT)


class Watchdog(Harness):
    def test_stale_stop_is_unchanged(self):
        self.assertEqual((STALE_SECONDS, PULSE_MS), (0.130, 50))
        motor, hid = self.motor()
        motor.upload(constant(0, wine_level(4000, 5000)))
        motor.play(0, 1)
        motor.pump()
        self.time += 0.125
        motor.pump()
        self.assertNotEqual(hid.reports[-1][1:5], b"\x0a\x01\x03\x00")
        self.time += 0.010
        motor.pump()
        self.assertEqual(hid.reports[-1][1:5], b"\x0a\x01\x03\x00")


if __name__ == "__main__":
    unittest.main()
