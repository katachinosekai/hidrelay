# Custom telemetry input

HIDRelay can drive the GTS RPM lights and the ABS, Traction Control, Pit
Limiter, DRS and Flag button effects from your own program. Use this for games HIDRelay has no
reader for: write a small helper that reads the game's telemetry and sends
HIDRelay one short UDP packet per update. This is the **custom** source.

For the GTS checks that apply to all RPM lighting, see
[RPM lights in games](../COMMUNITY.md#rpm-lights-in-games).

## Turn it on

- **App:** in **RPM lights**, choose **Custom telemetry (port 20800)**, set
  **Fallback redline** if your helper does not send one, and copy the Steam
  launch command.
- **Command line:** `hidrelay-run --gts-rpm custom [--gts-port PORT] [--gts-max-rpm RPM] -- COMMAND`

**Automatic (detect game)** never picks the custom source; choose it by hand.

## Port and address

HIDRelay listens on UDP port **20800** by default (`--gts-port` changes it).
It binds to `127.0.0.1` only, so the helper must run on the same computer
and send to `127.0.0.1`. HIDRelay never replies.

## Packet format (version 1)

Each UDP datagram carries exactly one UTF-8 JSON object, at most 512 bytes.

```json
{"v": 1, "rpm": 6500, "redline": 8000, "lights": ["ABS"]}
{"v": 1, "rpm": 4200, "lights": ["Pit Limiter"], "flag": "yellow"}
```

| Key | Type | Required | Meaning |
| --- | --- | --- | --- |
| `v` | integer | yes | Format version; must be `1` |
| `rpm` | number | yes | Current engine RPM, 0 to 30000 |
| `redline` | number | no | RPM that counts as 100%, 1 to 30000. Without it, the fallback redline (`--gts-max-rpm`) applies. |
| `lights` | list of strings | no | Lights that are on now: `"ABS"`, `"Traction Control"` (driver aids intervening), `"Pit Limiter"`, `"DRS"`. Names are case-sensitive. Leave a name out to turn its effect off. |
| `flag` | string or `null` | no | Flag shown now: `"green"`, `"blue"`, `"yellow"`, `"black"` or `"white"`. `null` or leaving it out means no flag. Send one flag; if several apply, pick the first of that order. |

HIDRelay drops a packet, without stopping, when it is larger than 512 bytes,
is not valid UTF-8 JSON, is not an object, has a `v` other than `1`, or has
a missing, out-of-range or wrongly typed value, including a `flag` that is
not one of the five names (lowercase) or `null`. `NaN`, `Infinity`, and
`true`/`false` in place of a number are wrong types. Unknown keys and
unknown light names are ignored, so a helper can add its own fields.
Numbers are rounded to whole RPM.

`flag` and the `"Pit Limiter"` and `"DRS"` lights were added to version 1
as optional values; packets without them mean the same as before, so `v`
stays `1`. A future incompatible format will use a new `v`; version 1
packets keep working as described here.

## Which buttons light up

A light or flag only shows on buttons whose saved effect in the Lighting
tab is **ABS**, **Traction Control**, **Pit Limiter**, **DRS** or **Flag**
to match. Pit Limiter, DRS and Flag are based on protocol notes and are
not yet verified on a physical GTS; ABS and Traction Control are.

Your helper decides what `"DRS"` means. For the built-in F1 reader, DRS
lights while the DRS flap is open by default; choose **DRS allowed** next
to **RPM lights** (`hidrelay-run --gts-drs allowed`) to light it whenever
DRS may be used instead.

## Rate

Send 10 to 60 packets per second; 30 is a good default. HIDRelay clears the
rev bar when packets stop, so keep sending while the car is driving.

## Example

[`examples/send_telemetry.py`](../examples/send_telemetry.py) uses only
the Python standard library and sweeps the rev bar up and down:

```sh
python3 examples/send_telemetry.py --redline 8000 --hz 30
python3 examples/send_telemetry.py --pit --drs --flag yellow
```

`--pit`, `--drs` and `--flag NAME` keep those lights on while it sweeps.

Start the game with `--gts-rpm custom` first, then run the example in a
terminal. Press Ctrl+C to stop it.

## OutGauge also works

A helper can send OutGauge packets instead and use `--gts-rpm outgauge`
(port 4444): 92 bytes (96 with an ID), RPM as a little-endian float32 at
byte 16, and ShowLights as a little-endian uint32 at byte 44 (bit 3 is
Pit Limiter, bit 4 is Traction Control, bit 10 is ABS). OutGauge has no
DRS or flag field. OutGauge carries no redline, so set
**Fallback redline**.

## Limits

This input drives only the GTS RPM lights and the ABS, Traction Control,
Pit Limiter, DRS and Flag button effects. It does not carry force feedback, steering, or any other
wheel setting, and HIDRelay reads nothing else from it.
