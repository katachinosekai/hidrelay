"""The shared force budget: stacked effects never exceed the v0.2.19 combined caps."""

import random
import struct
import unittest

from evdev import ecodes as e, ff

from check_ffb_effects import condition, periodic
from check_motor import SimulatedHid
from motor import (
    LIVE_DAMPER_LIMIT, LIVE_STEERING_LIMIT, NATIVE_LIMIT, STALE_SECONDS, STEERING_ONLY_LIMIT, Motor,
    share_budget,
)


# Every force mode the bridge can run, as Motor options, with its group caps.
MODES = {
    "balanced": (dict(), LIVE_STEERING_LIMIT, LIVE_DAMPER_LIMIT),
    "alpha-trial": (dict(alpha_trial=True), LIVE_STEERING_LIMIT, LIVE_DAMPER_LIMIT),
    "steering-only": (dict(steering_only=True), STEERING_ONLY_LIMIT, 0),
    "native": (dict(native=True), NATIVE_LIMIT, NATIVE_LIMIT),
    "dkms-trial": (dict(native=True, trial=True), NATIVE_LIMIT, NATIVE_LIMIT),
    # The saved local-gain setting runs the motor in native mode.
    "alpha-local": (dict(native=True), NATIVE_LIMIT, NATIVE_LIMIT),
}
V0219_COMBINED = 300
CONDITIONS = (e.FF_DAMPER, e.FF_SPRING, e.FF_FRICTION, e.FF_INERTIA)
STEERING_BLOCKS = {0x01, 0x02}


def constant(effect_id, level):
    return ff.Effect(e.FF_CONSTANT, effect_id, 0x4000, ff.Trigger(), ff.Replay(),
                     ff.EffectType(ff_constant_effect=ff.Constant(level, ff.Envelope())))


class ForceLedger:
    """Replays USB reports and tracks what each block may add, like the firmware would."""

    def __init__(self, native):
        self.native = native
        self.force = {}
        self.peak_steering = self.peak_condition = self.peak_total = 0

    def feed(self, packet):
        command, block = packet[1], packet[2]
        if command == 0x05:
            self.force[block] = abs(struct.unpack_from("<h", packet, 3)[0])
        elif command == 0x04:
            magnitude, offset = struct.unpack_from("<Hh", packet, 3)
            self.force[block] = magnitude + abs(offset)
        elif command == 0x03:
            _, right, left, right_sat, left_sat, _ = struct.unpack_from(
                "<3h3H" if self.native else "<6h", packet, 4)
            coefficient = max(abs(right), abs(left))
            self.force[block] = max(coefficient, right_sat, left_sat) if coefficient else 0
        elif command == 0x0a and packet[3] == 0x03:
            self.force.pop(block, None)
        elif command in (0x0b, 0x45):
            self.force.clear()
        steering = sum(v for k, v in self.force.items() if k in STEERING_BLOCKS)
        condition_total = sum(v for k, v in self.force.items() if k not in STEERING_BLOCKS)
        self.peak_steering = max(self.peak_steering, steering)
        self.peak_condition = max(self.peak_condition, condition_total)
        self.peak_total = max(self.peak_total, steering + condition_total)


class LedgerHid(SimulatedHid):
    def __init__(self, ledger):
        super().__init__()
        self.ledger = ledger

    def write(self, packet):
        super().write(packet)
        self.ledger.feed(packet)


class SharedBudget(unittest.TestCase):
    def run_mode(self, options, scenario):
        self.time = 5.0
        ledger = ForceLedger(options.get("native", False))
        motor = Motor(LedgerHid(ledger), lambda: self.time, sine=True, **options)
        motor.prepare()
        motor.set_gain(65535)
        scenario(motor)
        return motor, ledger

    def pump(self, motor, count=1, step=0.004):
        for _ in range(count):
            motor.pump()
            self.time += step

    def check(self, name, ledger, steering_cap, condition_cap):
        self.assertLessEqual(ledger.peak_steering, steering_cap, name)
        self.assertLessEqual(ledger.peak_condition, condition_cap, name)
        if not name.startswith(("native", "dkms", "alpha-local")):
            self.assertLessEqual(ledger.peak_total, V0219_COMBINED, name)

    def stack_everything(self, motor):
        motor.upload(constant(0, 32767))
        motor.upload(periodic(1, 0, offset=32767))
        for effect_id, kind in enumerate(CONDITIONS, 2):
            motor.upload(condition(kind, effect_id, right=32767, left=32767))
        for effect_id in range(6):
            motor.play(effect_id, 1)

    def test_stacked_effects_stay_within_each_mode_cap(self):
        def scenario(motor):
            self.stack_everything(motor)
            self.pump(motor, 20)

        for name, (options, steering_cap, condition_cap) in MODES.items():
            with self.subTest(mode=name):
                _, ledger = self.run_mode(options, scenario)
                self.check(name, ledger, steering_cap, condition_cap)
                # The budget is shared, not merely capped per block: it is used in full.
                self.assertEqual(ledger.peak_steering, steering_cap, name)
                if condition_cap:
                    self.assertGreater(ledger.peak_condition, 0)

    def test_sine_offset_on_top_of_full_constant_lowers_constant_first(self):
        def scenario(motor):
            motor.upload(constant(0, 32767))
            motor.play(0, 1)
            self.pump(motor, 5)
            motor.upload(periodic(1, 0, offset=32767))
            motor.play(1, 1)
            self.pump(motor, 5)
            for _ in range(5):
                motor.upload(constant(0, 32767))
                motor.upload(periodic(1, 0, offset=32767))
                self.pump(motor)

        for name, (options, steering_cap, condition_cap) in MODES.items():
            with self.subTest(mode=name):
                motor, ledger = self.run_mode(options, scenario)
                self.check(name, ledger, steering_cap, condition_cap)
                if not options.get("steering_only"):
                    # Constant and sine split the steering cap in half.
                    self.assertEqual(sorted(motor.sent_force.values()), [steering_cap // 2] * 2)

    def test_conditions_rise_back_when_one_goes_stale(self):
        def scenario(motor):
            self.stack_everything(motor)
            self.pump(motor, 5)
            # Only the damper and the constant force stay fresh.
            for _ in range(int(STALE_SECONDS / 0.004) + 5):
                motor.upload(condition(e.FF_DAMPER, 2, right=32767, left=32767))
                motor.upload(constant(0, 32767))
                self.pump(motor)

        for name, (options, steering_cap, condition_cap) in MODES.items():
            with self.subTest(mode=name):
                motor, ledger = self.run_mode(options, scenario)
                self.check(name, ledger, steering_cap, condition_cap)
                if not options.get("steering_only"):
                    self.assertEqual(motor.sent_force.get(e.FF_DAMPER), condition_cap)
                    self.assertEqual(motor.sent_force.get(e.FF_CONSTANT), steering_cap)

    def test_random_effect_traffic_never_exceeds_the_caps(self):
        def scenario(motor):
            rng = random.Random(0xb0d6e7)
            self.stack_everything(motor)
            for _ in range(400):
                choice = rng.randrange(8)
                if choice == 0:
                    motor.upload(constant(0, rng.randint(-32768, 32767)))
                elif choice == 1:
                    motor.upload(periodic(1, rng.randint(-32768, 32767), offset=rng.randint(-32768, 32767),
                                          period=rng.randint(1, 500)))
                elif choice == 2:
                    effect_id = rng.randrange(2, 6)
                    motor.upload(condition(CONDITIONS[effect_id - 2], effect_id,
                                           right=rng.randint(-32768, 32767), left=rng.randint(-32768, 32767),
                                           right_sat=rng.randint(0, 65535), left_sat=rng.randint(0, 65535)))
                elif choice == 3:
                    motor.play(rng.randrange(6), rng.randrange(2))
                elif choice == 4:
                    motor.set_gain(rng.randint(0, 65535))
                self.pump(motor, step=rng.choice((0.001, 0.004, 0.03)))

        for name, (options, steering_cap, condition_cap) in MODES.items():
            with self.subTest(mode=name):
                _, ledger = self.run_mode(options, scenario)
                self.check(name, ledger, steering_cap, condition_cap)

    def test_share_budget_is_proportional_and_deterministic(self):
        requested = {e.FF_CONSTANT: (-240,), e.FF_PERIODIC: (120, -120, 0, 100)}
        shared = share_budget(requested, 240)
        self.assertEqual(shared, {e.FF_CONSTANT: (-120,), e.FF_PERIODIC: (60, -60, 0, 100)})
        self.assertEqual(shared, share_budget(requested, 240))
        self.assertEqual(share_budget({e.FF_CONSTANT: (100,)}, 240), {e.FF_CONSTANT: (100,)})


if __name__ == "__main__":
    unittest.main()
