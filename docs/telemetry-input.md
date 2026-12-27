# Custom telemetry input

HIDRelay can drive the GTS RPM lights and the ABS and Traction Control
button effects from your own program. Use this for games HIDRelay has no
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
```

| Key | Type | Required | Meaning |
| --- | --- | --- | --- |
| `v` | integer | yes | Format version; must be `1` |
| `rpm` | number | yes | Current engine RPM, 0 to 30000 |
| `redline` | number | no | RPM that counts as 100%, 1 to 30000. Without it, the fallback redline (`--gts-max-rpm`) applies. |
| `lights` | list of strings | no | Driver aids that are intervening now: `"ABS"`, `"Traction Control"`. Leave a name out to turn its effect off. |

HIDRelay drops a packet, without stopping, when it is larger than 512 bytes,
is not valid UTF-8 JSON, is not an object, has a `v` other than `1`, or has
a missing, out-of-range or wrongly typed value. `NaN`, `Infinity`, and
`true`/`false` in place of a number are wrong types. Unknown keys and
unknown light names are ignored, so a helper can add its own fields.
Numbers are rounded to whole RPM.

A future format will use a new `v`; version 1 packets keep working as
described here.

## Rate

Send 10 to 60 packets per second; 30 is a good default. HIDRelay clears the
rev bar when packets stop, so keep sending while the car is driving.

## Example

[`examples/send_telemetry.py`](../examples/send_telemetry.py) uses only
the Python standard library and sweeps the rev bar up and down:

```sh
python3 examples/send_telemetry.py --redline 8000 --hz 30
```

Start the game with `--gts-rpm custom` first, then run the example in a
terminal. Press Ctrl+C to stop it.

## OutGauge also works

A helper can send OutGauge packets instead and use `--gts-rpm outgauge`
(port 4444): 92 bytes (96 with an ID), RPM as a little-endian float32 at
byte 16, and ShowLights as a little-endian uint32 at byte 44 (bit 4 is
Traction Control, bit 10 is ABS). OutGauge carries no redline, so set
**Fallback redline**.

## Limits

This input drives only the GTS RPM lights and the ABS and Traction Control
button effects. It does not carry force feedback, steering, or any other
wheel setting, and HIDRelay reads nothing else from it.
