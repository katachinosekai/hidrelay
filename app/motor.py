"""Force-feedback output for the verified SIMAGIC Alpha command format."""

import logging
import os
import stat
import struct
import time
from collections import Counter
from dataclasses import dataclass
from fcntl import ioctl

from evdev import ecodes as e

from alpha_profile import select_wheel
from device_consent import ffb_tier_allowed
from local_gain import local_gain_enabled


# The tested hidraw effect transport uses report ID 1 with a 20-byte payload.
# The descriptor also advertises a separate, longer report with ID 2.
REPORT_ID = 1
REPORT_BYTES = 21
PULSE_MS = 50
RENEW_SECONDS = 0.025
STALE_SECONDS = 0.130
STALE_LOG_SECONDS = 5
REJECT_LOG_SECONDS = 5
WRITE_SECONDS = 0.008
LIMIT = 150                 # Default bench amplitude, in the 10,000-unit scale.
BENCH_LEVELS = (LIMIT, 300)
# Shared budgets: constant plus sine, and the sum of all condition blocks.
LIVE_STEERING_LIMIT = 240
LIVE_DAMPER_LIMIT = 60
STEERING_ONLY_LIMIT = LIVE_STEERING_LIMIT + LIVE_DAMPER_LIMIT
NATIVE_LIMIT = 10000
TRIAL_GAIN = 13107
# Blocks that every arm and shutdown stops, even if this session never used them.
BLOCKS = {e.FF_CONSTANT: 0x01, e.FF_DAMPER: 0x05}
# Condition blocks share the damper's 0x03 parameter layout (checked against simagic-ff).
CONDITION_BLOCKS = {e.FF_SPRING: 0x06, e.FF_FRICTION: 0x07, e.FF_INERTIA: 0x09}
# The sine block and its 0x04 parameter encoding come from protocol analysis (they
# are not in simagic-ff); verified on the Alpha Ultimate and on by default there
# (--no-sine-effects).
SINE_BLOCK = 0x02
SINE_MIN_PERIOD_MS = 20
# Teardown reports come from protocol analysis (not in simagic-ff); verified on the
# Alpha Ultimate and on by default there (--no-teardown-commands).
CONTROL_REPORT = 0x0b
CONTROL_STOP_ALL = 0x03
DESTROY_REPORT = 0x45
HID_USB_ALPHA = (0x03, 0x0483, 0x0522)
HIDIOCGRAWINFO = 0x80084803  # _IOR('H', 0x03, struct hidraw_devinfo) on this PC.
HIDIOCGFEATURE_64 = 0xC0404807


def report(*payload):
    value = bytes((REPORT_ID, *payload))
    if len(value) > REPORT_BYTES:
        raise ValueError("Payload exceeds the Alpha Ultimate output report")
    return value.ljust(REPORT_BYTES, b"\0")


def effect_report(block):
    return report(0x01, block, 0x01, PULSE_MS, 0, 0, 0, 0, 0, 0xff, 0xff, 0x04, 0x3f)


def operation_report(block, playing):
    return report(0x0a, block, 0x01 if playing else 0x03, 1 if playing else 0)


def round_half_away(value):
    """Nearest integer, halves away from zero, so both signs round alike."""
    rounded = int(abs(value) + 0.5)
    return rounded if value >= 0 else -rounded


def gain_byte(gain):
    """Firmware gain byte for a 0..65535 FF_GAIN value.

    Matches the documented SimPro driver: the DirectInput gain (0..10000,
    recovered by rounding) divided by 39 and capped at 255, so 5000 gives 0x80.
    """
    return min(round_half_away(gain * 10000 / 65535) // 39, 255)


def gain_report(gain):
    return report(0x40, gain_byte(gain))


def signed_scale(value, gain, limit=LIMIT):
    # Linux FF levels come from DirectInput as v * 0x7fff / 10000 for both signs;
    # rounding recovers the original value (8191 gives 2500, not 2499).
    value = round_half_away(value * 10000 / 32767 * gain)
    return max(-limit, min(value, limit))


def unsigned_scale(value, gain=1, limit=NATIVE_LIMIT):
    """A 0..65535 saturation or dead band in the 10,000-unit scale, rounded."""
    return min(round_half_away(value * 10000 / 65535 * gain), limit)


def constant_report(value, gain, limit=LIMIT):
    return pack_constant(signed_scale(value, gain, limit))


def pack_constant(magnitude):
    return report(0x05, BLOCKS[e.FF_CONSTANT], *struct.pack("<h", magnitude))


def condition_units(values, gain, *, native=False):
    """Condition parameters in device units, each capped on its own."""
    center, right, left, right_sat, left_sat, deadband = values
    if native:
        return (
            signed_scale(center, 1, NATIVE_LIMIT),
            signed_scale(right, 1, NATIVE_LIMIT),
            signed_scale(left, 1, NATIVE_LIMIT),
            unsigned_scale(right_sat),
            unsigned_scale(left_sat),
            unsigned_scale(deadband),
        )
    return (
        signed_scale(center, 1, 10000),
        signed_scale(right, gain, LIVE_DAMPER_LIMIT),
        signed_scale(left, gain, LIVE_DAMPER_LIMIT),
        unsigned_scale(right_sat, gain, LIVE_DAMPER_LIMIT),
        unsigned_scale(left_sat, gain, LIVE_DAMPER_LIMIT),
        unsigned_scale(deadband),
    )


def pack_condition(block, params, *, native=False):
    return report(0x03, block, 0, *struct.pack("<3h3H" if native else "<6h", *params))


def condition_report(block, values, gain, *, native=False):
    return pack_condition(block, condition_units(values, gain, native=native), native=native)


def damper_report(values, gain, *, native=False):
    return condition_report(BLOCKS[e.FF_DAMPER], values, gain, native=native)


def sine_units(values, gain, limit):
    """Sine magnitude, offset, phase and period, with magnitude plus |offset| <= limit."""
    magnitude, offset, phase, period = values
    magnitude = signed_scale(magnitude, gain, limit)
    offset = signed_scale(offset, gain, limit - magnitude)
    return magnitude, offset, phase, period


def pack_sine(params):
    # Linux phase is hundredths of a degree * 0x10000 / 36000, truncated; rounding
    # up recovers the original hundredths exactly.
    magnitude, offset, phase, period = params
    return report(0x04, SINE_BLOCK, *struct.pack("<HhHI", magnitude, offset,
                                                 -(-phase * 36000 // 65536) % 36000, period))


def sine_report(values, gain, limit):
    """Sine parameters: magnitude, signed offset, phase (1/100 degree), period (ms)."""
    return pack_sine(sine_units(values, gain, limit))


# Every block in a group draws from one shared force budget.
STEERING_KINDS = (e.FF_CONSTANT, e.FF_PERIODIC)
CONDITION_KINDS = (e.FF_DAMPER, *CONDITION_BLOCKS)


def force_contribution(kind, params):
    """Largest force, in device units, that a block's parameters can add."""
    if kind == e.FF_CONSTANT:
        return abs(params[0])
    if kind == e.FF_PERIODIC:
        return params[0] + abs(params[1])
    coefficient = max(abs(params[1]), abs(params[2]))
    # Zero coefficients add no force. Otherwise count the larger of the
    # coefficient and the saturation, since either may bound the force.
    return max(coefficient, params[3], params[4]) if coefficient else 0


def _scaled(value, cap, total):
    # Truncates toward zero, so the scaled contributions never sum above cap.
    return value * cap // total if value >= 0 else -(-value * cap // total)


def scale_params(kind, params, cap, total):
    if kind == e.FF_CONSTANT:
        return (_scaled(params[0], cap, total),)
    if kind == e.FF_PERIODIC:
        magnitude, offset, phase, period = params
        return _scaled(magnitude, cap, total), _scaled(offset, cap, total), phase, period
    center, right, left, right_sat, left_sat, deadband = params
    return (center, _scaled(right, cap, total), _scaled(left, cap, total),
            _scaled(right_sat, cap, total), _scaled(left_sat, cap, total), deadband)


def share_budget(requested, cap):
    """Scale every contributor down by cap/total when their total exceeds cap.

    requested maps kind to its individually capped parameters. The rule is
    proportional and deterministic: the same inputs always give the same output.
    """
    total = sum(force_contribution(kind, params) for kind, params in requested.items())
    if total <= cap:
        return dict(requested)
    return {kind: scale_params(kind, params, cap, total) for kind, params in requested.items()}


def control_report(action):
    return report(CONTROL_REPORT, action)


def destroy_report(block):
    return report(DESTROY_REPORT, block)


def output_profile(event_path, *, alpha_trial, local_gain=False, native=False):
    profile = select_wheel(event_path)
    # Every force mode has the same eligibility on every Alpha-series base: the validated
    # output layout and raw node, plus the experimental opt-in on bases not physically tested.
    eligible = profile.trial_allowed
    if local_gain:
        eligible = eligible and local_gain_enabled(profile.diagnostics())
    if eligible and not ffb_tier_allowed(profile):
        raise ValueError(f"{profile.ffb.reason} Enable experimental force feedback for this wheelbase first.")
    if not eligible or profile.raw_path is None:
        raise ValueError("This Alpha wheel profile is ineligible for motor output in this mode. "
                         "Run the compatibility check for details.")
    return profile


class HidOutput:
    def __init__(self, event_path, *, expected_usb, alpha_trial=False, local_gain=False, native=False):
        profile = output_profile(event_path, alpha_trial=alpha_trial, local_gain=local_gain, native=native)
        if (str(profile.usb_path), profile.usb_inode) != expected_usb:
            raise ValueError("The selected USB wheel changed before opening motor output")
        path = profile.raw_path
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            identity = struct.unpack("=Ihh", ioctl(self.fd, HIDIOCGRAWINFO, bytes(8)))
            current = output_profile(event_path, alpha_trial=alpha_trial, local_gain=local_gain, native=native)
            node = os.fstat(self.fd)
            if (identity != HID_USB_ALPHA or current != profile or not stat.S_ISCHR(node.st_mode)
                    or node.st_rdev != path.stat().st_rdev):
                raise ValueError("Raw HID device no longer matches the selected Alpha wheel")
        except BaseException:
            os.close(self.fd)
            raise

    def write(self, data):
        if os.write(self.fd, data) != len(data):
            raise OSError("Incomplete Alpha Ultimate USB output report")

    def base_strength(self):
        status = bytearray(64)
        status[0] = 0x81
        if ioctl(self.fd, HIDIOCGFEATURE_64, status, True) != len(status) or status[0] != 0x81:
            raise OSError("Unexpected Alpha Ultimate strength status report")
        strength = struct.unpack_from("<h", status, 4)[0]
        if not -100 <= strength <= 100:
            raise ValueError("Alpha Ultimate reports an invalid configured force strength")
        return strength

    def close(self):
        os.close(self.fd)


class LogLimiter:
    """At most one log line per key per interval; counts the lines it skips."""

    def __init__(self, interval=REJECT_LOG_SECONDS, clock=time.monotonic):
        self.interval = interval
        self.clock = clock
        self.last = {}
        self.suppressed = Counter()

    def allow(self, key):
        """Return None to skip the line, else the number of lines skipped since the last one."""
        now = self.clock()
        if now - self.last.get(key, float("-inf")) < self.interval:
            self.suppressed[key] += 1
            return None
        self.last[key] = now
        return self.suppressed.pop(key, 0)


@dataclass
class Effect:
    kind: int
    values: tuple
    last_input: float
    dirty: bool = True
    renewed: float | None = None
    written: float = 0
    last_parameters: bytes | None = None


class Motor:
    """Bounded output with a finite firmware pulse and a stale-input stop."""

    def __init__(self, output, clock=time.monotonic, *, steering_only=False, native=False, trial=False,
                 alpha_trial=False, sine=False, teardown=False):
        if alpha_trial and (native or trial or steering_only):
            raise ValueError("The Alpha compatibility trial requires bounded software force")
        self.output = output
        self.clock = clock
        self.steering_only = steering_only
        self.native = native
        self.alpha_trial = alpha_trial
        self.teardown = teardown
        self.blocks = {**BLOCKS, **CONDITION_BLOCKS}
        if sine:
            self.blocks[e.FF_PERIODIC] = SINE_BLOCK
        self.started_kinds = set()
        # Force each block may currently add, from its last written parameters.
        self.sent_force = {}
        self.rejected_uploads = 0
        self.reject_log = LogLimiter(clock=clock)
        self.negative_coefficients = 0
        self.gain_limit = TRIAL_GAIN if trial else 65535
        self.gain_sent = None
        self.native_gain = 65535
        self.effects = {}
        self.playing = {}
        self.gain = 1.0
        self.ended = False
        self.packets_sent = 0
        self.peak_constant = 0
        self.uploads = Counter()
        self.pulses = Counter()
        self.stale_stops = 0
        self.stale_stops_by_kind = Counter()
        self.last_stale_log = {}
        self.unsupported_directions = 0
        self.started = time.perf_counter()
        self.cpu_started = time.process_time()
        self.longest_write = 0

    @property
    def attached(self):
        return self.output is not None

    def write(self, data):
        if self.output is None:
            # Detached: the wheel is gone, so effect changes only update state.
            return
        start = time.perf_counter()
        self.output.write(data)
        self.longest_write = max(self.longest_write, time.perf_counter() - start)
        self.packets_sent += 1
        if data[1] == 0x05:
            magnitude = abs(struct.unpack_from("<h", data, 3)[0])
            self.peak_constant = max(self.peak_constant, magnitude)

    def send_native_gain(self, gain):
        bounded = min(gain, self.gain_limit)
        if gain_byte(bounded) != self.gain_sent:
            # A failed report leaves the firmware's gain uncertain.
            self.gain_sent = None
            self.write(gain_report(bounded))
            self.gain_sent = gain_byte(bounded)

    def prepare(self):
        if self.native:
            self.send_native_gain(0)
        self.stop_all(required=True)
        # Clear any firmware effect state left by an earlier session before re-arming.
        self.send_teardown()
        if not self.alpha_trial:
            self.send_native_gain(65535)

    def stop(self, kind):
        effect_id = self.playing.pop(kind, None)
        if effect_id in self.effects:
            self.effects[effect_id].renewed = None
        self.sent_force.pop(kind, None)
        self.write(operation_report(self.blocks[kind], False))

    def stopping_kinds(self):
        return [*BLOCKS, *(kind for kind in self.blocks
                           if kind not in BLOCKS and kind in self.started_kinds)]

    def stop_all(self, *, required=False):
        # Attempt each stop independently, even if the first write fails.
        failed = None
        for kind in self.stopping_kinds():
            try:
                self.stop(kind)
            except OSError as error:
                failed = error
                logging.error("Could not send USB stop for block %#x: %s", self.blocks[kind], error)
        if required and failed is not None:
            raise failed

    def send_teardown(self):
        """Best-effort firmware stop-all and effect release, after the per-block stops."""
        if not self.teardown:
            return False
        try:
            self.write(control_report(CONTROL_STOP_ALL))
            for kind in self.stopping_kinds():
                self.write(destroy_report(self.blocks[kind]))
        except OSError as error:
            # A failed report usually means the wheel is gone; skip the rest.
            logging.error("Could not send USB teardown reports: %s", error)
            return False
        return True

    def detach(self):
        """Stop motor output after a disconnect and keep effect state for a re-attach."""
        output = self.output
        if output is None:
            return
        try:
            # Stop every block this motor can drive, including condition and sine blocks.
            for block in self.blocks.values():
                try:
                    # Best effort: a removed device rejects the write.
                    output.write(operation_report(block, False))
                except OSError:
                    pass
        finally:
            self.output = None
            self.gain_sent = None
            self.sent_force.clear()
            for effect in self.effects.values():
                effect.renewed = None
                effect.last_parameters = None
                effect.dirty = True
            output.close()

    def attach(self, output):
        """Resume on a verified wheel; playing effects restart on the next pump."""
        if self.output is not None or self.ended:
            raise ValueError("Motor output is already attached")
        self.output = output
        playing = dict(self.playing)
        try:
            self.prepare()
            self.playing.update(playing)
        except BaseException:
            self.output = None
            output.close()
            raise

    def close(self):
        if self.ended:
            return
        self.ended = True
        try:
            if self.output is None:
                pass
            elif not self.native:
                self.stop_all()
                self.send_teardown()
            else:
                self.stop_native()
        finally:
            if self.output is not None:
                self.output.close()
            logging.info("USB output closed: packets_sent=%d peak_constant=%d/%d",
                         self.packets_sent, self.peak_constant, 10000)
            logging.info("Effect totals: constant_uploads=%d damper_uploads=%d constant_pulses=%d "
                         "damper_pulses=%d stale_stops=%d unsupported_directions=%d "
                         "constant_stale_stops=%d damper_stale_stops=%d",
                         self.uploads[e.FF_CONSTANT], self.uploads[e.FF_DAMPER],
                         self.pulses[e.FF_CONSTANT], self.pulses[e.FF_DAMPER],
                         self.stale_stops, self.unsupported_directions,
                         self.stale_stops_by_kind[e.FF_CONSTANT], self.stale_stops_by_kind[e.FF_DAMPER])
            logging.info("Bridge timing: elapsed_s=%.2f cpu_s=%.2f longest_usb_write_ms=%.2f",
                         time.perf_counter() - self.started,
                         time.process_time() - self.cpu_started, self.longest_write * 1000)
            extra = {kind: self.uploads[kind] for kind in self.blocks if kind not in BLOCKS}
            if any(extra.values()) or self.rejected_uploads:
                logging.info("Extra effects: %s rejected_uploads=%d negative_coefficients=%d",
                             " ".join(f"{e.FF[kind].lower()}_uploads={count}"
                                      for kind, count in extra.items()),
                             self.rejected_uploads, self.negative_coefficients)

    def stop_native(self):
        muted = False
        try:
            self.send_native_gain(0)
            muted = True
        except OSError as error:
            logging.error("Could not send USB zero gain: %s", error)
        try:
            self.stop_all(required=True)
        except OSError:
            self.send_teardown()
            return
        if muted:
            # Give the last finite pulse time to expire before restoring the
            # default firmware gain for another application.
            time.sleep(PULSE_MS / 1000)
        self.send_teardown()
        if muted:
            try:
                self.write(gain_report(65535))
            except OSError as error:
                logging.error("Could not reset default USB gain after STOP: %s", error)

    def upload(self, effect):
        """Record an effect. Return False when the bridge cannot play it."""
        if effect.type not in self.blocks:
            self.rejected_uploads += 1
            return False
        if effect.type == e.FF_PERIODIC:
            periodic = effect.u.ff_periodic_effect
            if periodic.waveform != e.FF_SINE or periodic.period == 0:
                self.rejected_uploads += 1
                name = e.FF.get(periodic.waveform, str(periodic.waveform))
                name = name[0] if isinstance(name, tuple) else name
                skipped = self.reject_log.allow(str(name))
                if skipped is not None:
                    logging.info("Rejected periodic effect id=%d waveform=%s period_ms=%d suppressed=%d",
                                 effect.id, name, periodic.period, skipped)
                return False
        self.uploads[effect.type] += 1
        if self.steering_only and effect.type != e.FF_CONSTANT:
            return True
        previous = self.effects.get(effect.id)
        if previous is not None and previous.kind != effect.type:
            self.erase(effect.id)
            previous = None
        if effect.type == e.FF_CONSTANT:
            magnitude = effect.u.ff_constant_effect.level
            if effect.direction == 0xc000:
                magnitude = -magnitude
            elif effect.direction != 0x4000:
                magnitude = 0  # Only the one-axis directions seen by the bridge.
                self.unsupported_directions += 1
            values = (magnitude,)
        elif effect.type == e.FF_PERIODIC:
            # The firmware magnitude is unsigned, so a negative magnitude becomes
            # a half-cycle phase shift.
            phase = periodic.phase
            if periodic.magnitude < 0:
                phase = (phase + 0x8000) & 0xffff
            values = (min(abs(periodic.magnitude), 32767), periodic.offset, phase,
                      max(periodic.period, SINE_MIN_PERIOD_MS))
        else:
            d = effect.u.ff_condition_effect[0]
            right, left = d.right_coeff, d.left_coeff
            if effect.type in CONDITION_BLOCKS and min(right, left) < 0:
                # A negative spring, friction or inertia coefficient would push the
                # wheel away from rest. Like the SimPro driver, send its magnitude;
                # every cap still applies. The damper keeps its tested signed form.
                self.negative_coefficients += 1
                right, left = min(abs(right), 32767), min(abs(left), 32767)
            values = (d.center, right, left, d.right_saturation, d.left_saturation, d.deadband)
        if previous is None:
            self.effects[effect.id] = Effect(effect.type, values, self.clock())
        else:
            previous.dirty |= previous.values != values
            previous.last_input = self.clock()
            previous.values = values
        return True

    def erase(self, effect_id):
        effect = self.effects.pop(effect_id, None)
        if effect is not None and self.playing.get(effect.kind) == effect_id:
            self.stop(effect.kind)

    def play(self, effect_id, count):
        effect = self.effects.get(effect_id)
        if effect is None:
            return
        if count <= 0:
            if self.playing.get(effect.kind) == effect_id:
                self.stop(effect.kind)
            return
        active_id = self.playing.get(effect.kind)
        if active_id is not None and active_id != effect_id:
            self.stop(effect.kind)
        # An explicit play gives a preloaded effect a fresh watchdog window.
        effect.last_input = self.clock()
        effect.dirty = True
        self.playing[effect.kind] = effect_id

    def set_gain(self, value):
        value = min(65535, max(value, 0))
        if self.native:
            if self.native_gain != value:
                self.native_gain = value
                logging.info("Game requested firmware gain %.1f%%", value * 100 / 65535)
            return
        gain = value / 65535
        if gain == self.gain:
            return
        self.gain = gain
        logging.info("Game requested hardware gain %.1f%%", gain * 100)
        for effect in self.effects.values():
            effect.dirty = True

    def pump(self, *, check_active=None):
        if self.output is None:
            return
        if check_active is not None:
            check_active()
        playing = tuple(self.playing.items())
        if self.native and gain_byte(min(self.native_gain, self.gain_limit)) != self.gain_sent:
            # Stop expired effects before a gain change can amplify their last pulse.
            for kind, effect_id in playing:
                self._stop_if_stale(kind, effect_id, self.effects[effect_id], self.clock())
            if check_active is not None:
                check_active()
            self.send_native_gain(self.native_gain)
        allocation = self.allocation(self.clock())
        for kind, effect_id in playing:
            effect = self.effects[effect_id]
            if kind in allocation and self.parameters(effect, allocation[kind]) != effect.last_parameters:
                # A change elsewhere in the shared budget changes this block's share.
                effect.dirty = True
        # Lower forces go out before higher ones, so the sum stays within budget.
        playing = sorted(playing, key=lambda item: self._raises_force(item[0], allocation))
        for kind, effect_id in playing:
            effect = self.effects[effect_id]
            now = self.clock()
            if self._stop_if_stale(kind, effect_id, effect, now):
                continue

            starting = effect.renewed is None
            write_parameters = starting or (effect.dirty and (not self.gain or now - effect.written >= WRITE_SECONDS))
            if write_parameters:
                params = allocation.get(kind) or self.requested(effect)
                parameters = self.parameters(effect, params)
                write_parameters = starting or parameters != effect.last_parameters
                if write_parameters and not self._fits_budget(kind, params):
                    # Another block still holds the share; retry on the next pump.
                    if starting:
                        continue
                    write_parameters = False
                elif not write_parameters:
                    effect.dirty = False
            if starting:
                self.started_kinds.add(kind)
                self.write(effect_report(self.blocks[kind]))
            if write_parameters:
                if check_active is not None:
                    check_active()
                if self._stop_if_stale(kind, effect_id, effect, self.clock()):
                    continue
                self.write(parameters)
                self.sent_force[kind] = force_contribution(kind, params)
                effect.last_parameters = parameters
                effect.written = self.clock()
                effect.dirty = False
            now = self.clock()
            if self._stop_if_stale(kind, effect_id, effect, now):
                continue
            if starting or now - effect.renewed >= RENEW_SECONDS:
                if check_active is not None:
                    check_active()
                # A slow USB report can consume the rest of the watchdog window.
                if self._stop_if_stale(kind, effect_id, effect, self.clock()):
                    continue
                self.write(operation_report(self.blocks[kind], True))
                self.pulses[kind] += 1
                effect.renewed = self.clock()

    def _stop_if_stale(self, kind, effect_id, effect, now):
        age = now - effect.last_input
        if age < STALE_SECONDS:
            return False
        self.sent_force.pop(kind, None)
        if effect.renewed is not None:
            self.write(operation_report(self.blocks[kind], False))
            effect.renewed = None
            self._record_stale_stop(kind, effect_id, age, now)
        return True

    def _record_stale_stop(self, kind, effect_id, age, now):
        self.stale_stops += 1
        self.stale_stops_by_kind[kind] += 1
        if now - self.last_stale_log.get(kind, float("-inf")) < STALE_LOG_SECONDS:
            return
        self.last_stale_log[kind] = now
        steering = self.effects.get(self.playing.get(e.FF_CONSTANT))
        steering_age = "inactive" if steering is None else f"{(now - steering.last_input) * 1000:.0f}"
        logging.info("Watchdog stopped %s effect_id=%d input_age_ms=%.0f constant_input_age_ms=%s",
                     e.FF[kind], effect_id, age * 1000, steering_age)

    def group_cap(self, kind):
        if self.native:
            return NATIVE_LIMIT
        if kind in STEERING_KINDS:
            return STEERING_ONLY_LIMIT if self.steering_only else LIVE_STEERING_LIMIT
        return LIVE_DAMPER_LIMIT

    def requested(self, effect):
        """One block's parameters in device units, capped on its own."""
        gain = 1 if self.native else self.gain
        if effect.kind == e.FF_CONSTANT:
            return (signed_scale(effect.values[0], gain, self.group_cap(e.FF_CONSTANT)),)
        if effect.kind == e.FF_PERIODIC:
            return sine_units(effect.values, gain, self.group_cap(e.FF_PERIODIC))
        return condition_units(effect.values, self.gain, native=self.native)

    def allocation(self, now):
        """Shared-budget parameters for every fresh playing block.

        Constant and sine share the steering cap; damper, spring, friction and
        inertia share the condition cap. A group over its cap scales every
        member down by the same cap/total ratio.
        """
        groups = ({}, {})
        for kind, effect_id in self.playing.items():
            effect = self.effects.get(effect_id)
            if effect is None or now - effect.last_input >= STALE_SECONDS:
                continue
            groups[kind in CONDITION_KINDS][kind] = self.requested(effect)
        allocation = {}
        for kinds, group in zip((STEERING_KINDS, CONDITION_KINDS), groups):
            allocation.update(share_budget(group, self.group_cap(kinds[0])))
        return allocation

    def _raises_force(self, kind, allocation):
        params = allocation.get(kind)
        planned = 0 if params is None else force_contribution(kind, params)
        return planned > self.sent_force.get(kind, 0)

    def _fits_budget(self, kind, params):
        group = CONDITION_KINDS if kind in CONDITION_KINDS else STEERING_KINDS
        others = sum(force for other, force in self.sent_force.items() if other in group and other != kind)
        return others + force_contribution(kind, params) <= self.group_cap(kind)

    def parameters(self, effect, params=None):
        if params is None:
            params = self.requested(effect)
        if effect.kind == e.FF_CONSTANT:
            return pack_constant(*params)
        if effect.kind == e.FF_PERIODIC:
            return pack_sine(params)
        return pack_condition(self.blocks[effect.kind], params, native=self.native)


def bench_pulse(motor, level=LIMIT):
    """One finite pulse without a refresh or an early USB stop."""
    if level not in BENCH_LEVELS:
        raise ValueError("Unsupported diagnostic pulse level")
    block = BLOCKS[e.FF_CONSTANT]
    motor.write(effect_report(block))
    motor.write(report(0x05, block, *struct.pack("<h", level)))
    motor.write(operation_report(block, True))
