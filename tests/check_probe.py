"""Check kernel and SDL force-feedback discovery without starting a game."""

import ctypes
import errno
from contextlib import closing
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from evdev import InputDevice, ecodes as e, ff


# SDL3 haptic feature bits.
SDL_HAPTIC = dict(constant=1 << 0, sine=1 << 1, square=1 << 2, spring=1 << 7, damper=1 << 8,
                  inertia=1 << 9, friction=1 << 10)


def check_sdl(required=("constant",), absent=()):
    sdl = ctypes.CDLL("libSDL3.so.0")

    def bind(name, result, *args):
        function = getattr(sdl, name)
        function.restype = result
        function.argtypes = args
        return function

    address = ctypes.c_void_p
    number = ctypes.c_uint32
    init = bind("SDL_Init", ctypes.c_bool, number)
    get_joysticks = bind("SDL_GetJoysticks", ctypes.POINTER(number), ctypes.POINTER(ctypes.c_int))
    name = bind("SDL_GetJoystickNameForID", ctypes.c_char_p, number)
    open_joystick = bind("SDL_OpenJoystick", address, number)
    open_haptic = bind("SDL_OpenHapticFromJoystick", address, address)
    features = bind("SDL_GetHapticFeatures", number, address)
    close_haptic = bind("SDL_CloseHaptic", None, address)
    close_joystick = bind("SDL_CloseJoystick", None, address)
    free = bind("SDL_free", None, address)
    error = bind("SDL_GetError", ctypes.c_char_p)
    assert init(0x200 | 0x1000), error()
    try:
        count = ctypes.c_int()
        devices = get_joysticks(ctypes.byref(count))
        try:
            ids = [devices[index] for index in range(count.value)
                   if b"Assetto Corsa FFB Probe Wheel" in (name(devices[index]) or b"")]
        finally:
            free(devices)
        assert len(ids) == 1, ("Expected one matching SDL joystick", ids)
        joystick = open_joystick(ids[0])
        assert joystick, error()
        try:
            haptic = open_haptic(joystick)
            assert haptic, error()
            try:
                supported = features(haptic)
                for effect in required:
                    assert supported & SDL_HAPTIC[effect], f"SDL does not expose {effect}"
                for effect in absent:
                    assert not supported & SDL_HAPTIC[effect], f"SDL unexpectedly exposes {effect}"
            finally:
                close_haptic(haptic)
        finally:
            close_joystick(joystick)
    finally:
        sdl.SDL_Quit()


def condition_effect(kind, coefficient):
    axes = (ff.Condition * 2)()
    axes[0] = ff.Condition(0xffff, 0xffff, coefficient, coefficient, 0, 0)
    return ff.Effect(kind, -1, 0, ff.Trigger(0, 0), ff.Replay(250, 0),
                     ff.EffectType(ff_condition_effect=axes))


def periodic_effect(waveform):
    wave = ff.Periodic(waveform, 100, 1000, 0, 0, ff.Envelope())
    return ff.Effect(e.FF_PERIODIC, -1, 0x4000, ff.Trigger(0, 0), ff.Replay(250, 0),
                     ff.EffectType(ff_periodic_effect=wave))


def check_extra_effects(device, sine):
    """Upload the condition effects, then check the sine flag gates periodic uploads."""
    for kind in (e.FF_SPRING, e.FF_FRICTION, e.FF_INERTIA):
        assert kind in device.capabilities()[e.EV_FF]
        effect_id = device.upload_effect(condition_effect(kind, 1000))
        device.write(e.EV_FF, effect_id, 1)
        device.write(e.EV_FF, effect_id, 0)
        device.erase_effect(effect_id)
    waveforms = [e.FF_SQUARE] + ([] if sine else [e.FF_SINE])
    for waveform in waveforms:
        try:
            device.upload_effect(periodic_effect(waveform))
        except OSError as error:
            assert error.errno == errno.EINVAL, error
        else:
            raise AssertionError(f"Virtual wheel accepted unsupported waveform {waveform}")
    if sine:
        device.erase_effect(device.upload_effect(periodic_effect(e.FF_SINE)))


def check_probe(physical, sine=True):
    probe = Path(__file__).resolve().parents[1] / "app" / "wheel_probe.py"
    with tempfile.TemporaryFile(mode="w+t") as log:
        options = ["--grab"] if physical else ["--synthetic"]
        if not sine:
            options.append("--no-sine-effects")
        proc = subprocess.Popen([sys.executable, str(probe), "--timeout", "15", *options],
                                stderr=log)
        try:
            until = time.monotonic() + 5
            match = None
            while time.monotonic() < until:
                log.seek(0)
                match = re.search(r"READY .* device=(/dev/input/event\d+)", log.read())
                if match or proc.poll() is not None:
                    break
                time.sleep(0.05)
            assert match, "Virtual wheel was not created"
            path = match[1]
            subprocess.run(["udevadm", "settle", "--timeout=3"], check=True)
            properties = subprocess.check_output(
                ["udevadm", "info", "-q", "property", "-n", path], text=True
            )
            assert "ID_INPUT_JOYSTICK=1" in properties, properties
            check_sdl(("constant", "spring", "damper", "inertia", "friction", *(("sine",) if sine else ())),
                      absent=("square",) if sine else ("sine", "square"))
            with closing(InputDevice(path)) as device:
                assert e.FF_CONSTANT in device.capabilities()[e.EV_FF]
                effect = ff.Effect(e.FF_CONSTANT, -1, 0x4000, ff.Trigger(0, 0),
                                   ff.Replay(250, 0),
                                   ff.EffectType(ff_constant_effect=ff.Constant(2500, ff.Envelope())))
                effect_id = device.upload_effect(effect)
                device.write(e.EV_FF, effect_id, 1)
                device.write(e.EV_FF, effect_id, 0)
                device.erase_effect(effect_id)
                check_extra_effects(device, sine)
            until = time.monotonic() + 3
            while time.monotonic() < until:
                log.seek(0)
                body = log.read()
                if "FF_ERASE effect=FF_INERTIA" in body and (not sine or "FF_ERASE effect=FF_PERIODIC" in body):
                    break
                time.sleep(0.05)
            for marker in ("FF_UPLOAD effect=FF_CONSTANT", "level=2500", "count=1",
                           "count=0", "FF_ERASE effect=FF_CONSTANT", "FF_UPLOAD effect=FF_SPRING",
                           "FF_UPLOAD effect=FF_FRICTION", "FF_UPLOAD effect=FF_INERTIA",
                           *(("FF_UPLOAD effect=FF_PERIODIC",) if sine else ())):
                assert marker in body, body
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=3)
            log.seek(0)
            print(log.read().strip())
        assert proc.returncode == 0
        assert not Path(path).exists(), f"{path} remained after shutdown"
        print("PASS: joystick detection, SDL constant and condition effects%s, upload/play/stop/erase, "
              "unsupported waveform rejection, device cleanup" % (" and sine" if sine else ""))


if __name__ == "__main__":
    physical = "--physical" in sys.argv
    check_probe(physical)
    if not physical:
        check_probe(physical, sine=False)
