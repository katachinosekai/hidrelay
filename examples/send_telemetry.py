"""Send a sweeping RPM demo to HIDRelay's custom telemetry input (docs/telemetry-input.md)."""

import argparse
import json
import math
import socket
import time

HOST = "127.0.0.1"  # HIDRelay only listens on loopback.
FLAGS = ("green", "blue", "yellow", "black", "white")


def packet(rpm, redline=None, lights=(), flag=None):
    data = {"v": 1, "rpm": round(rpm)}
    if redline is not None:
        data["redline"] = redline
    if lights:
        data["lights"] = list(lights)
    if flag is not None:
        data["flag"] = flag
    return json.dumps(data, separators=(",", ":")).encode()


def send(sock, port, rpm, redline=None, lights=(), flag=None):
    sock.sendto(packet(rpm, redline, lights, flag), (HOST, port))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=20800, choices=range(1, 65536), metavar="PORT")
    parser.add_argument("--redline", type=int, default=8000, choices=range(1, 30001), metavar="RPM")
    parser.add_argument("--hz", type=float, default=30, help="packets per second (10-60 recommended)")
    parser.add_argument("--pit", action="store_true", help="keep the Pit Limiter light on")
    parser.add_argument("--drs", action="store_true", help="keep the DRS light on")
    parser.add_argument("--flag", choices=FLAGS, help="keep this flag shown")
    args = parser.parse_args()
    if not 1 <= args.hz <= 120:
        parser.error("--hz must be between 1 and 120")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        start = time.monotonic()
        try:
            while True:
                level = (1 - math.cos(time.monotonic() - start)) / 2  # 0..1 every ~6 s
                rpm = 900 + level * (args.redline - 900)
                lights = [name for name, on in (("Traction Control", level > 0.97), ("Pit Limiter", args.pit),
                                                ("DRS", args.drs)) if on]
                send(sock, args.port, rpm, args.redline, lights, args.flag)
                time.sleep(1 / args.hz)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
