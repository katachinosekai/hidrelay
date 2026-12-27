#!/usr/bin/env python3
"""Relay wheel input and log force-feedback effects using a virtual device."""

import argparse
import errno
import json
import logging
import os
from pathlib import Path
import selectors
import signal
import stat
import time
from contextlib import ExitStack
from fcntl import F_GETFL, fcntl
from select import POLLIN, poll

from evdev import AbsInfo, UInput, _input, ecodes as e, events

import alpha_profile
from app_dirs import PrivateLogHandler, private_state_dir, state_dir
from alpha_profile import canonical_model, select_wheel
import hotplug
from bridge_state import ForceMode, VIRTUAL_NAME, reserve_bridge, reserve_wheel_access
from device_consent import set_experimental_ffb
from device_registry import BASES_BY_KEY, scan_usb
from local_gain import local_gain_enabled
from motor import BENCH_LEVELS, LIMIT, PULSE_MS, HidOutput, LogLimiter, Motor, WRITE_SECONDS, bench_pulse


def ff_capabilities(sine=False):
    """Force-feedback codes the virtual wheel advertises; ff-core rejects anything else."""
    periodic = [e.FF_PERIODIC, e.FF_SINE] if sine else []
    return [e.FF_CONSTANT, e.FF_DAMPER, e.FF_SPRING, e.FF_FRICTION, e.FF_INERTIA, *periodic,
            e.FF_GAIN, e.FF_AUTOCENTER]


EFFECTS = ff_capabilities()
INPUT_TYPES = (e.EV_ABS, e.EV_KEY)
GLOBAL_EFFECTS = {e.FF_GAIN: "FF_GAIN", e.FF_AUTOCENTER: "FF_AUTOCENTER"}


class WheelSource:
    """Read physical events through a read-only file descriptor."""

    def __init__(self, path, *, model=None):
        self.model = model
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)

    def close(self):
        os.close(self.fd)

    def grab(self):
        _input.ioctl_EVIOCGRAB(self.fd, 1)

    def capabilities(self):
        self.check_identity()
        raw = _input.ioctl_capabilities(self.fd)
        axes = [(axis, self.axis_info(axis)) for axis, _ in raw.get(e.EV_ABS, [])]
        keys = raw.get(e.EV_KEY, [])
        if not any(axis == e.ABS_X for axis, _ in axes):
            raise ValueError("The physical event device has no steering axis")
        return {e.EV_ABS: axes, e.EV_KEY: keys, e.EV_FF: EFFECTS}

    def check_identity(self):
        info = _input.ioctl_devinfo(self.fd)
        model = canonical_model(info[4])
        if (info[:3] != (0x03, 0x0483, 0x0522) or model is None
                or (self.model is not None and model != self.model)):
            raise ValueError("The steering device no longer matches the selected SIMAGIC Alpha wheel")
        return info

    def native_identity(self):
        bus, vendor, product, version, name, physical_path, _ = self.check_identity()
        return dict(bustype=bus, vendor=vendor, product=product, version=version,
                    name=name, phys=physical_path)

    def axis_info(self, axis):
        reading = AbsInfo(*_input.ioctl_EVIOCGABS(self.fd, axis))
        if axis == e.ABS_X:
            return reading._replace(fuzz=0, flat=0)
        return reading

    def read(self):
        return (events.InputEvent(*event) for event in _input.device_read_many(self.fd))

    def copy_state(self, target, capabilities):
        for axis, _ in capabilities[e.EV_ABS]:
            target.write(e.EV_ABS, axis, self.axis_info(axis).value)
        pressed = set(_input.ioctl_EVIOCG_bits(self.fd, e.EV_KEY))
        for button in capabilities[e.EV_KEY]:
            target.write(e.EV_KEY, button, int(button in pressed))
        target.syn()


def compatibility_report(event_path):
    try:
        profile = select_wheel(event_path)
    except (OSError, ValueError):
        report = {"error": "Could not identify a single original SIMAGIC Alpha-series "
                           "wheelbase. Check normal USB mode and device read access."}
        # Name EVO-series, rim-only or unrecognized SIMAGIC devices read-only.
        recognized = [device.public() for device in scan_usb()
                      if device.kind != "base" or device.family_key is None
                      or BASES_BY_KEY[device.family_key].protocol != "alpha"]
        if recognized:
            report["recognized"] = recognized
        print(json.dumps(report, sort_keys=True))
        return 1
    print(json.dumps(profile.diagnostics(), sort_keys=True))
    return 0


def experimental_ffb_choice(event_path, enabled):
    profile = select_wheel(event_path)
    report = profile.diagnostics()
    if enabled and report["ffb_tier"] != "experimental":
        raise ValueError(f"{profile.model}: experimental force feedback does not apply. {report['ffb_reason']}")
    set_experimental_ffb(report, enabled)
    state = "allowed" if enabled else "disabled"
    print(f"Experimental force feedback {state} for this {profile.model} descriptor.")
    return 0


# A game can retry a rejected upload without limit; keep the log bounded.
REJECTED_LOG = LogLimiter()


def log_feedback(target, event, uploaded, motor):
    if event.type == e.EV_UINPUT and event.code == e.UI_FF_UPLOAD:
        request = target.begin_upload(event.value)
        effect = request.effect
        effect_type = e.FF.get(effect.type, str(effect.type))
        accepted = motor is None or motor.upload(effect)
        request.retval = 0 if accepted else -errno.EINVAL
        target.end_upload(request)
        if not accepted:
            skipped = REJECTED_LOG.allow(str(effect_type))
            if skipped is not None:
                logging.info("FF_UPLOAD rejected effect=%s id=%d suppressed=%d", effect_type, effect.id, skipped)
            return
        uploaded[effect.id] = effect_type
        if motor is not None:
            return
        if effect.type == e.FF_CONSTANT:
            logging.info("FF_UPLOAD effect=%s id=%d level=%d direction=%d length_ms=%d",
                         effect_type, effect.id, effect.u.ff_constant_effect.level,
                         effect.direction, effect.ff_replay.length)
        else:
            logging.info("FF_UPLOAD effect=%s id=%d", effect_type, effect.id)
    elif event.type == e.EV_UINPUT and event.code == e.UI_FF_ERASE:
        request = target.begin_erase(event.value)
        request.retval = 0
        target.end_erase(request)
        effect_type = uploaded.pop(request.effect_id, "unknown")
        if motor is not None:
            motor.erase(request.effect_id)
            return
        logging.info("FF_ERASE effect=%s id=%d", effect_type, request.effect_id)
    elif event.type == e.EV_FF:
        if motor is not None:
            if event.code == e.FF_GAIN:
                motor.set_gain(event.value)
            elif event.code != e.FF_AUTOCENTER:
                motor.play(event.code, event.value)
            return
        if event.code in GLOBAL_EFFECTS:
            logging.info("%s value=%d", GLOBAL_EFFECTS[event.code], event.value)
        else:
            logging.info("FF_PLAY effect=%s id=%d count=%d",
                         uploaded.get(event.code, "unknown"), event.code, event.value)


def release_buttons(target, capabilities):
    """Release every virtual button so a vanished wheel leaves none held."""
    for button in capabilities[e.EV_KEY]:
        target.write(e.EV_KEY, button, 0)
    target.syn()


def relay(source, virtual, caps, timeout, motor=None, *, on_ready, lifetime_fd=None, reconnector=None):
    """Relay input and effects until the timeout or the supervisor ends the session.

    With a reconnector, a wheel disconnect detaches the motor and input source
    and keeps the virtual wheel open until the verified wheel returns.
    """
    uploaded = {}
    deadline = time.monotonic() + timeout if timeout else None
    dropped = False
    safety = poll()
    if lifetime_fd is not None:
        safety.register(lifetime_fd, POLLIN)
    if source is not None:
        # poll reports errors and disconnects even with no requested events.
        safety.register(source.fd, 0)

    def check_active():
        if deadline is not None and time.monotonic() >= deadline:
            raise KeyboardInterrupt
        for fd, _ in safety.poll(0):
            if fd == lifetime_fd:
                raise KeyboardInterrupt
            raise OSError(errno.ENODEV, "The physical wheel disconnected")

    with selectors.DefaultSelector() as selector:
        selector.register(virtual.fd, selectors.EVENT_READ, virtual)
        if lifetime_fd is not None:
            selector.register(lifetime_fd, selectors.EVENT_READ)
            if any(key.data is None for key, _ in selector.select(0)):
                return
        if source is not None:
            selector.register(source.fd, selectors.EVENT_READ, source)
            source.copy_state(virtual, caps)

        def detach(error):
            nonlocal source, dropped
            if reconnector is None or source is None or not hotplug.is_disconnect(error):
                raise error
            # Stop torque first; everything else can wait.
            if motor is not None:
                motor.detach()
            selector.unregister(source.fd)
            safety.unregister(source.fd)
            try:
                source.close()
            except OSError:
                pass
            source = None
            dropped = False
            release_buttons(virtual, caps)
            reconnector.disconnect(error.strerror or str(error))

        on_ready()
        while True:
            wait = None if deadline is None else deadline - time.monotonic()
            if wait is not None and wait <= 0:
                return
            if motor is not None and source is not None and (wait is None or wait > WRITE_SECONDS):
                wait = WRITE_SECONDS
            if source is None and reconnector is not None:
                wait = reconnector.wait() if wait is None else min(wait, reconnector.wait())
            available = selector.select(wait)
            if any(key.data is None for key, _ in available):
                # Only the supervisor owns the other end of this pipe.
                return
            for key, _ in available:
                if key.data is not virtual and key.data is not source:
                    continue  # The source detached earlier in this batch.
                try:
                    batch = list(key.data.read())
                except BlockingIOError:
                    continue
                except OSError as error:
                    if key.data is virtual:
                        raise
                    detach(error)
                    continue
                for event in batch:
                    if key.data is virtual:
                        try:
                            log_feedback(virtual, event, uploaded, motor)
                        except OSError as error:
                            detach(error)
                    elif event.type == e.EV_SYN and event.code == e.SYN_DROPPED:
                        dropped = True
                    elif event.type == e.EV_SYN and event.code == e.SYN_REPORT:
                        if dropped:
                            source.copy_state(virtual, caps)
                            dropped = False
                        else:
                            virtual.syn()
                    elif not dropped and event.type in INPUT_TYPES:
                        virtual.write_event(event)
            if source is None and reconnector is not None:
                check_active()
                returned = reconnector.poll()
                if returned is not None:
                    source = returned
                    selector.register(source.fd, selectors.EVENT_READ, source)
                    safety.register(source.fd, 0)
                    try:
                        source.copy_state(virtual, caps)
                    except OSError as error:
                        detach(error)
            if motor is not None and source is not None:
                try:
                    motor.pump(check_active=check_active)
                except OSError as error:
                    detach(error)


def connected_wheels():
    """Return the USB connection keys of the supported wheels present now."""
    return {(str(path), inode) for path, (_, inode) in alpha_profile._usb_candidates().items()}


def reattach_wheel(identity, *, grab, motor=None, output_options=None, on_attached=None):
    """Open a returning wheel, verify it is the original one and resume output."""
    profile = select_wheel()
    source = WheelSource(profile.event_path)
    try:
        if os.fstat(source.fd).st_rdev != profile.event_path.stat().st_rdev:
            raise ValueError("The steering device changed during reconnect")
        current = hotplug.WheelIdentity.read(profile, source, source.capabilities())
        identity.require_same(current)
        source.model = identity.model
        if grab:
            source.grab()
        if motor is not None:
            expected_usb = str(profile.usb_path), profile.usb_inode
            # HidOutput re-checks the output eligibility for this force mode.
            motor.attach(HidOutput(profile.event_path, expected_usb=expected_usb, **(output_options or {})))
    except BaseException:
        source.close()
        raise
    if on_attached is not None:
        on_attached(profile)
    return source


def steering_position(source):
    axis = source.axis_info(e.ABS_X)
    span = axis.max - axis.min
    if span <= 0:
        raise ValueError("The wheel reports an invalid steering range")
    return axis.value, (axis.value - axis.min) / span


def bench_center(source):
    value, position = steering_position(source)
    if not 0.4 <= position <= 0.6:
        raise ValueError(f"Steering reads {position:.0%} of its range. Center the wheel before arming.")
    return value


def show_position(source, timeout):
    interactive = os.isatty(1)
    deadline = time.monotonic() + timeout
    try:
        while True:
            _, position = steering_position(source)
            status = "inside bench range" if 0.4 <= position <= 0.6 else "outside bench range"
            print(f"\rSteering {position:6.1%} | Target 50% | {status:19}",
                  end="" if interactive else "\n", flush=True)
            if not interactive or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
    finally:
        if interactive:
            print()


def run_bench(source, baseline, motor, level=LIMIT):
    logging.info("Sending one %d ms bench pulse at %d/10000. Initial steering reading: %d",
                 PULSE_MS, level, baseline)
    bench_pulse(motor, level)
    start = time.monotonic()
    low = high = last_position = baseline
    last_motion = None
    while (elapsed := time.monotonic() - start) < 1:
        sample = source.axis_info(e.ABS_X).value
        low = min(low, sample)
        high = max(high, sample)
        if abs(sample - last_position) >= 2:
            last_position = sample
            last_motion = elapsed
        if abs(sample - baseline) >= 512:
            logging.warning("Encoder travelled at least 512 counts. Stopping early.")
            break
        time.sleep(0.01)
    logging.info("Bench pulse complete; sending explicit STOP at %d ms.", round(elapsed * 1000))
    motor.stop_all(required=True)
    logging.info("Measured steering change: %d to %+d raw counts from the starting position",
                 low - baseline, high - baseline)
    if last_motion is None:
        logging.info("No encoder movement of at least two counts before STOP.")
    else:
        logging.info("Last encoder movement before STOP: %d ms after pulse start.",
                     round(last_motion * 1000))
    return max(baseline - low, high - baseline)


def run_gain_bench(source, motor, level):
    motor.send_native_gain(0)
    logging.info("Firmware gain bench: zero gain")
    zero_motion = run_bench(source, bench_center(source), motor, level)
    if zero_motion > 2:
        raise ValueError("Wheel moved during zero-gain pulse; stopping the comparison")
    motor.send_native_gain(65535)
    logging.info("Firmware gain bench: normal gain")
    full_motion = run_bench(source, bench_center(source), motor, level)
    logging.info("Firmware gain comparison: zero_motion=%d normal_motion=%d counts",
                 zero_motion, full_motion)


def resolve_firmware_extras(args, profile):
    """Sine and teardown reports are verified on the Alpha Ultimate only.

    They default on for verified wheelbases (and the synthetic wheel, which has
    no motor) and off for experimental-tier ones, unless set explicitly.
    """
    verified = profile is None or profile.verified
    if not verified and None in (args.sine_effects, args.teardown_commands):
        logging.info("Sine effects and teardown reports default off for the experimental-tier %s; "
                     "--sine-effects and --teardown-commands enable them.", profile.model)
    if args.sine_effects is None:
        args.sine_effects = verified
    if args.teardown_commands is None:
        args.teardown_commands = verified


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--device", type=Path, help="Physical SIMAGIC Alpha-series event device")
    options.add_argument("--synthetic", action="store_true", help="Create a stationary test wheel")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--position", action="store_true", help="Show steering position without arming")
    output.add_argument("--bench", action="store_true", help="Run a supervised one-pulse motor test")
    output.add_argument("--live", action="store_true", help="Enable supervised low-force motor output")
    output.add_argument("--compatibility-report", action="store_true",
                        help="Report detected Alpha wheel compatibility without sending torque")
    output.add_argument("--experimental-ffb", choices=("on", "off"),
                        help="Allow or disable experimental force feedback for this untested Alpha model")
    force_mode = parser.add_mutually_exclusive_group()
    force_mode.add_argument("--steering-only", action="store_true",
                            help="In live mode, allow more steering force and suppress physical damping")
    force_mode.add_argument("--dkms-force", action="store_true",
                            help="Use native-range commands and hardware gain in bench or live mode")
    force_mode.add_argument("--alpha-trial", action="store_true",
                            help="Use bounded test output without changing wheelbase gain")
    force_mode.add_argument("--alpha-local", action="store_true",
                            help="Use the saved gain setting for the connected compatible Alpha wheel")
    parser.add_argument("--trial", action="store_true",
                        help="Limit firmware gain to 20%% for a DKMS live trial")
    sine = parser.add_mutually_exclusive_group()
    sine.add_argument("--sine-effects", dest="sine_effects", action="store_true", default=None,
                      help="Advertise and relay FF_PERIODIC sine effects on an experimental-tier wheelbase")
    sine.add_argument("--no-sine-effects", dest="sine_effects", action="store_false",
                      help="Do not advertise or relay FF_PERIODIC sine effects "
                           "(on by default only for wheelbases verified like the Alpha Ultimate)")
    teardown = parser.add_mutually_exclusive_group()
    teardown.add_argument("--teardown-commands", dest="teardown_commands", action="store_true", default=None,
                          help="Send the firmware stop-all and effect release on an experimental-tier wheelbase")
    teardown.add_argument("--no-teardown-commands", dest="teardown_commands", action="store_false",
                          help="Do not send the firmware stop-all and effect release on arm and exit "
                               "(on by default only for wheelbases verified like the Alpha Ultimate)")
    parser.add_argument("--bench-level", type=int, choices=BENCH_LEVELS,
                        help="Single-pulse diagnostic level in device units (default 150)")
    parser.add_argument("--grab", action="store_true",
                        help="Temporarily route physical evdev input only to the probe")
    parser.add_argument("--log-file", type=Path, help="Append a copy of terminal logs to this file")
    parser.add_argument("--timeout", type=int, default=600, help="Lifetime in seconds (default 600)")
    parser.add_argument("--reconnect-timeout", type=int, default=hotplug.DEFAULT_RECONNECT_SECONDS,
                        help="Seconds to keep the virtual wheel and wait for the same physical wheel "
                             "after a disconnect; 0 ends the session instead (default %(default)s)")
    parser.add_argument("--ready-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--lifetime-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--gui-session", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--native-identity", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--expected-usb", nargs=2, help=argparse.SUPPRESS)
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    managed = args.ready_fd is not None or args.lifetime_fd is not None
    if args.compatibility_report:
        return compatibility_report(args.device)
    if args.experimental_ffb is not None:
        try:
            return experimental_ffb_choice(args.device, args.experimental_ffb == "on")
        except (OSError, ValueError) as error:
            parser.exit(1, f"{error}\n")
    expected_usb = None
    if args.expected_usb is not None:
        try:
            expected_usb = args.expected_usb[0], int(args.expected_usb[1])
        except ValueError:
            parser.error("Invalid expected USB connection identity")
        if not managed or args.synthetic:
            parser.error("The expected USB connection is for a managed physical launch")
    if args.timeout < 0 or (not args.timeout and not (managed or args.gui_session)):
        parser.error("--timeout must be positive outside a managed launch")
    if args.native_identity and not ((managed or args.gui_session) and args.live and args.grab):
        parser.error("A native wheel identity requires a supervised live launch with --grab")
    lifetime_fd = args.lifetime_fd
    if args.gui_session:
        if managed:
            parser.error("--gui-session uses stdin in place of --ready-fd and --lifetime-fd")
        if not (args.synthetic or (args.live and args.grab)):
            parser.error("--gui-session requires --live and --grab, or --synthetic")
        try:
            if (not stat.S_ISFIFO(os.fstat(0).st_mode)
                    or (fcntl(0, F_GETFL) & os.O_ACCMODE) != os.O_RDONLY):
                parser.error("--gui-session requires a readable stdin pipe")
        except OSError as error:
            parser.error(f"Cannot open the GUI session pipe: {error}")
        lifetime_fd = 0
    if managed:
        fds = (args.ready_fd, args.lifetime_fd)
        if any(fd is None or fd < 3 for fd in fds) or fds[0] == fds[1]:
            parser.error("A managed launch requires two distinct pipe descriptors")
        try:
            if not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in fds):
                parser.error("Managed launch descriptors must be pipes")
            access = tuple(fcntl(fd, F_GETFL) & os.O_ACCMODE for fd in fds)
            if access != (os.O_WRONLY, os.O_RDONLY):
                parser.error("Managed launch requires a writable readiness pipe and a readable lifetime pipe")
        except OSError as error:
            parser.error(str(error))
        if args.bench or args.position:
            parser.error("A managed launch requires a virtual wheel mode")
    if args.reconnect_timeout < 0:
        parser.error("--reconnect-timeout must not be negative")
    if args.bench_level is not None and not args.bench:
        parser.error("--bench-level requires --bench")
    if args.steering_only and not args.live:
        parser.error("--steering-only requires --live")
    if args.dkms_force and not (args.bench or args.live):
        parser.error("--dkms-force requires --bench or --live")
    if args.trial and not (args.dkms_force and args.live):
        parser.error("--trial requires --live and --dkms-force")
    if (args.alpha_trial or args.alpha_local) and not (args.live and args.grab
                                                      and (managed or args.gui_session)):
        parser.error("Alpha compatibility mode requires a supervised live launch with --grab")
    if args.synthetic and (args.grab or args.position or args.bench or args.live):
        parser.error("--grab, --position, --bench and --live require a physical input device")
    if (args.position or args.bench) and args.grab:
        parser.error("--position and --bench do not grab steering input")
    handlers = [logging.StreamHandler()]
    if args.log_file is not None:
        try:
            if args.log_file.parent.resolve() == state_dir().resolve():
                private_state_dir()
            handlers.insert(0, PrivateLogHandler(args.log_file))
        except OSError as error:
            parser.error(str(error))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    try:
        with ExitStack() as stack:
            source = None
            profile = None
            physical_usb = None
            alpha_trial = args.alpha_trial
            motor = None
            output_options = None
            force_mode = ForceMode.BALANCED
            ready = None
            publish = stack.enter_context(reserve_bridge()) if args.live and args.grab else None
            if publish is None and (args.live or args.bench):
                stack.enter_context(reserve_wheel_access())
            if managed:
                ready = stack.enter_context(os.fdopen(args.ready_fd, "wb", buffering=0))
                stack.callback(os.close, args.lifetime_fd)
            if lifetime_fd is not None:
                supervisor = poll()
                supervisor.register(lifetime_fd, POLLIN)
                if supervisor.poll(0):
                    raise KeyboardInterrupt
            if args.synthetic:
                resolve_firmware_extras(args, None)
                caps = {
                    e.EV_ABS: [(e.ABS_X, AbsInfo(0, -32768, 32767, 0, 0, 0))],
                    e.EV_KEY: [e.BTN_TRIGGER, e.BTN_THUMB],
                    e.EV_FF: ff_capabilities(args.sine_effects),
                }
            else:
                profile = select_wheel(args.device)
                resolve_firmware_extras(args, profile)
                path = profile.event_path
                physical_usb = str(profile.usb_path), profile.usb_inode
                if expected_usb is not None and expected_usb != physical_usb:
                    raise ValueError("The selected USB wheel changed before bridge startup")
                source = WheelSource(path, model=profile.model)
                stack.callback(source.close)
                if os.fstat(source.fd).st_rdev != path.stat().st_rdev:
                    raise ValueError("The selected steering device changed before bridge startup")
                caps = source.capabilities()
                identity = hotplug.WheelIdentity.read(profile, source, caps)
            if args.position:
                show_position(source, args.timeout)
                return 0
            if args.grab:
                source.grab()
            if args.bench or args.live:
                if args.bench:
                    baseline = bench_center(source)
                local_gain = args.alpha_local and local_gain_enabled(profile.diagnostics())
                if args.alpha_local and not local_gain:
                    # Without the saved local gain setting, use the normal default mode,
                    # not the bounded trial.
                    logging.info("Local gain is not enabled for this wheelbase; using normal force feedback.")
                    args.dkms_force = True
                if lifetime_fd is not None and supervisor.poll(0):
                    raise KeyboardInterrupt
                output_options = dict(alpha_trial=alpha_trial, local_gain=local_gain,
                                      native=args.dkms_force and args.live)
                physical = HidOutput(path, expected_usb=physical_usb, **output_options)
                try:
                    if args.dkms_force:
                        logging.info("Configured SimPro force strength: %d%%", physical.base_strength())
                except BaseException:
                    physical.close()
                    raise
                motor = Motor(physical, steering_only=args.steering_only,
                              native=args.dkms_force or local_gain, trial=args.trial,
                              alpha_trial=alpha_trial, sine=args.sine_effects,
                              teardown=args.teardown_commands)
                stack.callback(motor.close)
                motor.prepare()
                if args.bench:
                    level = LIMIT if args.bench_level is None else args.bench_level
                    if args.dkms_force:
                        run_gain_bench(source, motor, level)
                    else:
                        run_bench(source, baseline, motor, level)
                    return 0
                logging.info("Live motor output enabled.%s",
                             "" if args.gui_session else " Ctrl+C sends STOP.")
                caps[e.EV_FF] = ff_capabilities(args.sine_effects)
                if args.sine_effects:
                    logging.info("Sine effects enabled.")
                if args.teardown_commands:
                    logging.info("Firmware teardown reports enabled.")
                if args.steering_only:
                    force_mode = ForceMode.STEERING_ONLY
                    logging.info("Steering-only diagnostic enabled; physical damper output disabled.")
                elif args.dkms_force:
                    force_mode = ForceMode.DKMS_TRIAL if args.trial else ForceMode.NATIVE
                    logging.info("DKMS-style output enabled%s.",
                                 " with a 20% firmware gain limit" if args.trial else "")
                elif local_gain:
                    force_mode = ForceMode.ALPHA_LOCAL
                    logging.info("Game-controlled gain enabled by the local Alpha wheel setting.")
                elif alpha_trial:
                    force_mode = ForceMode.ALPHA_TRIAL
                    logging.info("Alpha compatibility trial uses bounded output at the wheel's current gain.")
            virtual_identity = source.native_identity() if args.native_identity else dict(name=VIRTUAL_NAME)
            virtual = stack.enter_context(UInput(caps, max_effects=32, **virtual_identity))
            if not virtual.device:
                raise OSError("Cannot open the new virtual wheel")

            def publish_status():
                if publish is not None:
                    publish(virtual.device.path, managed, gui_session=args.gui_session,
                            native_identity=args.native_identity, physical_usb=physical_usb,
                            physical_model=profile.model, force_mode=force_mode)

            def announce_ready():
                publish_status()
                logging.info("READY name=%s device=%s mode=%s grab=%s", virtual_identity["name"],
                             virtual.device.path,
                             "synthetic" if source is None else "physical-read-only", args.grab)
                if ready is not None:
                    ready.write(b"READY\n")
                    ready.close()

            def reattached(new_profile):
                nonlocal physical_usb
                # Steam reuse checks the published connection of the wheel.
                physical_usb = str(new_profile.usb_path), new_profile.usb_inode
                try:
                    publish_status()
                except (OSError, ValueError) as error:
                    logging.warning("Could not update the bridge status after reconnect: %s", error)

            reconnector = None
            if source is not None and args.reconnect_timeout:
                reconnector = hotplug.Reconnector(
                    lambda: reattach_wheel(identity, grab=args.grab, motor=motor,
                                           output_options=output_options, on_attached=reattached),
                    connected_wheels, timeout=args.reconnect_timeout,
                )
            relay(source, virtual, caps, args.timeout, motor, on_ready=announce_ready,
                  lifetime_fd=lifetime_fd, reconnector=reconnector)
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as error:
        logging.error("%s", error)
        return 1
    logging.info("STOP")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
