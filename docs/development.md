# Development and diagnostics

For installation and regular use, see the [setup guide](../COMMUNITY.md).

## Build and test from source

From the source checkout, run `sh build-gui.sh /path/to/empty-output-directory`
with a C compiler installed. Runtime files live in `app/`, and development
checks live in `tests/`.

```sh
QT_QPA_PLATFORM=offscreen PYTHONPATH=app python3 -m unittest discover -s tests -p 'check_*.py'
PYTHONPATH=app python3 tests/check_probe.py
```

After changing `app/setup_admin.py`, set `SETUP_ADMIN_SHA256` in
`app/setup_bootstrap.py` to its new `sha256sum`; `check_setup_bootstrap`
fails until they match. List that hash in the release notes so an
administrator can compare it with the device access approval prompt.

## Installed Assetto Corsa launcher

1. For troubleshooting or a game launched separately, run
   `./app/hidrelay-bridge` from the extracted bundle in a terminal at the wheel.
2. Open Content Manager and select the **Assetto Corsa Virtual FFB** controls
   preset. Then start Assetto Corsa normally.
3. After leaving the race, press Ctrl+C in the bridge terminal. For normal
   physical steering, switch back to your regular controls preset.

The launcher defaults to DKMS-style effect encoding and game-controlled
firmware gain on Alpha wheelbases with the matching output layout. Pass
`--trial` for the temporary 20% firmware gain limit. Use
`--timeout SECONDS` to override the
30-minute timeout. Logs go to
`~/.local/state/hidrelay/bridge.log` by default. The state folder is kept at
mode 0700 and its logs at 0600; each start tightens looser existing modes and
skips symlinks. Bridge logs rotate at 5 MiB with three backups, and a repeated
rejected-effect message is logged at most once every 5 seconds per effect type.

If the wheel disconnects during a session, the bridge stops motor output at
once, keeps the virtual wheel open and logs `WHEEL DISCONNECTED`. When a wheel
reappears, the bridge re-attaches it only if its model, HID descriptor, USB
revision, input capabilities and USB serial number (when reported) match, then
resumes the game's current effects and logs `WHEEL RECONNECTED`. A different or
unverifiable wheel stays detached with a `WHEEL REJECTED` message. Use
`--reconnect-timeout SECONDS` to change the 5-minute wait, or `0` to end the
session on disconnect.

## Supported models and experimental tiers

`app/device_registry.py` lists the seven wheelbase families (Alpha Mini,
Alpha, Alpha Ultimate, EVO Sport, EVO, EVO Pro, EVO Ultra) and the eight rim
families (FX, FX Pro, GT1, GT4, GTC, GTS, GT Neo, Neo X) by USB ID, product
name, rim selector and control counts. Anything that does not match is shown
as an unrecognized SIMAGIC device.

- **Force feedback.** The Alpha Ultimate with its tested descriptor is the
  verified tier. Other Alpha-series descriptors whose output reports match the
  validated layout are experimental and need an explicit opt-in, saved per
  descriptor: the GUI checkbox, or
  `python3 app/wheel_probe.py --experimental-ffb on` (`off` withdraws it).
  After the opt-in, every force mode, including the default, works as on the
  Alpha Ultimate, with the same force budget, caps, watchdog, pulses and
  identity checks. Only sine effects and teardown reports stay off by default
  (see below). `--trial` and `--alpha-trial` remain explicit options.
  EVO-series bases never receive force feedback.
- **Settings.** Untested Alpha-series models show only the fields whose
  encoding is known for every Alpha base. After a one-time "not physically
  tested" warning, saved per USB serial, feel settings can be written. Every
  change to steering angle, lock, lock strength, a reversed or negative force
  feedback strength, torque or the RF channel asks for a second confirmation
  at the time of the change. That confirmation is never saved. Each write is
  range-clamped, backed up first, read back, and restored automatically if the
  wheelbase does not confirm it. `UNTESTED_WRITE_POLICY` in
  `app/settings_gate.py` holds this choice (`feel_two_step`).
  `HIDRELAY_UNTESTED_SETTINGS=disabled` turns untested writes off. EVO-series
  and unrecognized devices stay read-only, and the verified Alpha Ultimate
  keeps its tested flow.

## Logging-only probe

The probe presents a virtual wheel to Proton, reads input from the SIMAGIC
Alpha Ultimate, and logs force-feedback effects. The physical device is
opened read-only and the probe sends no torque commands.

From a terminal, start the probe with:

```sh
python3 app/wheel_probe.py --grab 2>&1 |
  tee hidrelay-probe.log
```

`--grab` directs the physical wheel's evdev input to the probe until it exits.
The virtual wheel remains available to other apps. Press Ctrl+C to stop, or
wait for the 10-minute timeout. The probe releases the physical wheel and
removes the virtual wheel when it exits.

1. In Content Manager, save your current controls as a preset.
2. Under **Settings → Assetto Corsa → Controls**, rebind only **Steering**.
   Turn the wheel to bind **Assetto Corsa FFB Probe Wheel**. Keep the pedal
   and shifter bindings.
3. Start a short offline Practice session. Look for
   `FF_UPLOAD effect=FF_CONSTANT` and `FF_PLAY effect=FF_CONSTANT`.
4. After the session, reload the saved controls preset and stop the probe.

The synthetic check uses the system SDL3 and evdev. Run it with:

```sh
PYTHONPATH=app python3 tests/check_probe.py
```

The optional `--physical` check reads the actual wheel and briefly grabs its
input while it sends synthetic force effects to the virtual wheel.

## Supervised motor tests

The bench mode uses the verified Alpha Ultimate report layout. Running
`--bench` sends a single low-output, 50 ms constant-force pulse immediately
after checking that the wheel is centered. Be at the wheel with the base
power switch within reach, and keep hands clear while the pulse runs.

```sh
PYTHONPATH=app python3 tests/check_motor.py
python3 app/wheel_probe.py --position
python3 app/wheel_probe.py --bench
```

The bench mode waits one second after starting the pulse before sending an
explicit stop. Confirm that the pulse ends on its own before trying live
output. If it doesn't end or the result is unclear, switch the base off and
pause the motor test. The terminal reports raw steering movement, when the
last movement occurred, and when it sent the explicit stop. Excessive travel
ends the bench test early. The bench test refuses to pulse when the encoder reads
outside 40–60% of its range. In `--position` mode, turn the unarmed wheel
until the reading approaches 50%, then press Ctrl+C before starting the
bench test.

For a supervised steering-only comparison, add `--steering-only` to the
live command. The single physical effect then has a 300-unit steering cap
and the bridge sends no damper effects to the base. The pulse stays 50 ms.

If the 150-unit pulse produced zero measured movement, the supervised
diagnostic retry is `--bench --bench-level 300`. It uses the same 50 ms
duration. The in-game output limit stays at 150 units per effect.

After confirming the bench result, the supervised game test uses:

```sh
python3 app/wheel_probe.py --live --grab --timeout 300 \
  --log-file live-practice.log
```

The `--live` flag enables motor output for the session. Effects share two
force budgets, in the wheel's 10,000 command units. The constant and sine
blocks share a steering budget of 240. The damper, spring, friction and inertia
blocks share a condition budget of 60. The combined force therefore stays at
the v0.2.19 limit of 300. A sine block counts its magnitude plus its absolute
offset. A condition block counts the larger of its coefficients and
saturations, or nothing when both coefficients are zero. When a group's total
exceeds its budget, every block in the group is scaled down by the same
budget/total ratio. Reductions go out before increases, so the total never
exceeds the budget between reports. `--steering-only` uses a single 300-unit
steering budget. Native modes (`--dkms-force`, the saved local gain) keep the
10,000-unit limits under firmware gain, still shared per group.
It uses finite 50 ms pulses and sends only the newest effect parameters
at up to 125 updates per second per effect.
An explicit play request starts an uploaded effect. The bridge renews its
pulses while the game keeps the effect fresh, and logs watchdog stops
separately for steering and damping. On stale effects, exit, or Ctrl+C, it
sends explicit stop commands. USB disconnection
can prevent delivery of a stop command, so firmware pulse expiry must be
verified on the physical wheel before the game test.

The report format follows the
[SIMAGIC Linux driver](https://github.com/JacKeTUs/simagic-ff/blob/6fa8c4bc6e9ad09e3913630978f742785fdf6428/hid-simagic.c)
and the Alpha Ultimate's USB descriptor.

### Condition, sine and teardown effects

Spring, friction and inertia use the damper's condition report on their own
blocks (6, 7 and 9) and share the damper's condition budget, 50 ms pulses
and watchdog.
Negative spring, friction and inertia coefficients are sent as their absolute
value, as the SimPro driver does, and still pass every cap.

Sine effects and firmware teardown are verified on the Alpha Ultimate
(native trial mode: sine frequency tracked periods of 500, 200 and 100 ms;
stop-all and release were accepted without errors). They are on by default only
for verified wheelbases. Experimental-tier Alpha models need the experimental
FFB opt-in for any output, and even then sine and teardown stay off unless the
launch adds `--sine-effects` or `--teardown-commands`. The opt-in alone does not
enable them, because it is already required for every experimental launch.
Opt out on any wheelbase with `--no-sine-effects` or `--no-teardown-commands`.

- Sine effects advertise and relay `FF_PERIODIC` sine on block 2. Magnitude
  plus offset shares the steering budget with the constant force. The bridge
  uses periods of at least 20 ms. The virtual wheel rejects other waveforms.
- Teardown sends a firmware stop-all and releases each used effect block.
  These reports go out after the per-block stops when the bridge arms and
  exits. In native mode they also go out after the pulse expiry wait, while
  firmware gain is still zero.

## Building a release bundle

Set `HIDRELAY_RELEASE_VERSION` to a three-part version and
`HIDRELAY_GITHUB_REPO` to the GitHub `OWNER/REPO` that owns the release.
The older `SIMAGIC_RELEASE_VERSION` and `SIMAGIC_GITHUB_REPO` names are still
read when the new ones are unset.
The local build defaults to `0.3.2` with update checks unavailable until a
release repository is configured. Build and archive the output directory's
contents at the archive root:

```sh
HIDRELAY_RELEASE_VERSION=0.2.0 HIDRELAY_GITHUB_REPO=OWNER/REPO sh build-gui.sh dist
tar -C dist -czf hidrelay-linux-x86_64.tar.gz .
```

The updater expects a stable `v0.2.0` tag for that example and the GitHub
SHA-256 digest on the architecture-specific archive.

### Release signing

When `app/release_key.pub` exists, `build-gui.sh` copies it into the bundle.
A bundle that pins this key only installs updates whose archive comes with a
matching `hidrelay-linux-<arch>.tar.gz.sig` release asset. The updater
downloads the signature (at most 16 KiB, same GitHub hosts as the archive) and
checks it with `/usr/bin/ssh-keygen -Y verify`, principal and namespace
`hidrelay-release`, before it extracts anything. A missing or bad signature,
a missing `ssh-keygen`, or a signed release that no longer pins a key stops
the update. Bundles built without the key (local builds) keep relying on the
GitHub SHA-256 digest only. Sign and self-check each archive with the private
key kept off the repository:

```sh
HIDRELAY_SIGNING_KEY=~/.ssh/hidrelay-release sh sign-release.sh hidrelay-linux-x86_64.tar.gz
```

Upload the resulting `.tar.gz.sig` next to the archive. If the key is lost,
build with a new pinned key; existing installs then refuse the update and must
be reinstalled from the new bundle: remove `~/.local/share/hidrelay/current`, then
run `./install.sh`.

The wheelbase settings
packet format is documented by [simagic-ff's settings implementation](https://github.com/JacKeTUs/simagic-ff/blob/6fa8c4bc6e9ad09e3913630978f742785fdf6428/hid-simagic-settings.c).

## Native-range gain trial

With the game closed and the wheel centered, use a pair of the same small
50 ms pulses to compare zero firmware gain with normal firmware gain:

```sh
python3 app/wheel_probe.py --bench --dkms-force --bench-level 300
```

The bench reports the encoder movement for each gain setting. It leaves
the saved SimPro profile alone. Once gain behavior is confirmed, try the
native-range effect encoding in offline Practice with a temporary 20%
firmware gain limit:

```sh
python3 app/wheel_probe.py --live --grab --dkms-force --trial --timeout 300
```

Keep the emergency switch within reach. The trial uses signed native-range
steering and damper packets. Firmware gain, rather than software scaling of
the packets, controls strength. Stop handling still uses finite 50 ms
pulses, stale-input STOP, and an explicit mute on shutdown. The bridge
resets firmware gain to its default only after the STOP reports succeed
and the last pulse has had time to expire.
