"""Check the Assetto Corsa telemetry wire layout and local UDP transport."""

import importlib.util
import json
import os
from pathlib import Path
import socket
import struct
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import gts_rpm
import rpm_telemetry as telemetry


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "send_telemetry.py"


def load_example():
    spec = importlib.util.spec_from_file_location("send_telemetry_example", EXAMPLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def custom_packet(**fields):
    return json.dumps({"v": 1, **fields}).encode()


def ac_handshake(car, pad="%"):
    return car.ljust(50, pad).encode("utf-16-le") + bytes(308)


def ac_frame(rpm, flags=bytes(6)):
    packet = bytearray(328)
    packet[0] = ord("a")
    struct.pack_into("<I", packet, 4, len(packet))
    packet[20:26] = flags
    struct.pack_into("<f", packet, 68, rpm)
    return bytes(packet)


class TelemetryPacketTest(unittest.TestCase):
    def test_ac_handshake_padding_and_safe_car_id(self):
        self.assertEqual(telemetry._ac_car_id(ac_handshake("example_car")), "example_car")
        self.assertEqual(telemetry._ac_car_id(ac_handshake("example_car", "\0")), "example_car")
        for packet in (ac_handshake("../foo"), ac_handshake(""), ac_handshake("foo/bar"),
                       ac_handshake("example_car")[:-1], b"\x00\xd8" + bytes(406)):
            self.assertIsNone(telemetry._ac_car_id(packet))

    def test_ac_stream_checks_size_identifier_and_rpm(self):
        self.assertEqual(telemetry._ac_rpm(ac_frame(6748.7)), 6749)
        self.assertEqual(telemetry._ac_rpm(ac_frame(0)), 0)
        broken_size = bytearray(ac_frame(4000))
        struct.pack_into("<I", broken_size, 4, 324)
        for packet in (ac_frame(float("nan")), ac_frame(float("inf")), ac_frame(-1),
                       ac_frame(30001), ac_frame(4000)[:-1], ac_frame(4000) + b"\0",
                       b"b" + ac_frame(4000)[1:], broken_size):
            self.assertIsNone(telemetry._ac_rpm(packet))


class AssettoCorsaLimiterTest(unittest.TestCase):
    def test_car_data_reader_requires_a_regular_file(self):
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(OSError, "not a regular file"):
                with telemetry._open_car_data(Path(directory)):
                    self.fail("A directory was accepted as engine data")

    def test_unpacked_engine_data_limiter(self):
        with TemporaryDirectory() as directory:
            cars = Path(directory)
            engine = cars / "example_car" / "data" / "engine.ini"
            engine.parent.mkdir(parents=True)
            engine.write_text("[ENGINE_DATA]\nLIMITER=7900.0;comment\n", encoding="utf-8-sig")
            self.assertEqual(telemetry._ac_redline(cars, "example_car"), 7900)
            engine.write_text("[OTHER]\nLIMITER=8200\n[ENGINE_DATA]\nLIMITER=nan\n")
            self.assertIsNone(telemetry._ac_redline(cars, "example_car"))
            self.assertIsNone(telemetry._ac_redline(cars, "other_car"))


class TelemetrySocketTest(unittest.TestCase):
    def setUp(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.server.close)
        self.server.bind(("127.0.0.1", 0))
        self.server.settimeout(0.5)
        self.port = self.server.getsockname()[1]
        self.stop = Event()

    def expect_ac_operation(self, number):
        data, client = self.server.recvfrom(4096)
        self.assertEqual(struct.unpack("<iii", data), (1, 1, number))
        return client

    def test_ac_handshake_sample_reconnect_and_close(self):
        with TemporaryDirectory() as install, patch.dict(os.environ, {"STEAM_COMPAT_INSTALL_PATH": install}):
            engine = Path(install) / "content" / "cars" / "known_car" / "data" / "engine.ini"
            engine.parent.mkdir(parents=True)
            engine.write_text("[ENGINE_DATA]\nLIMITER=9000\n")
            with patch.object(telemetry, "_AC_STREAM_TIMEOUT", 0.2):
                stream = telemetry.rpm_samples("ac", self.stop, max_rpm=8000, port=self.port)
                self.addCleanup(stream.close)
                self.assertIsNone(next(stream))
                client = self.expect_ac_operation(0)
                self.server.sendto(ac_handshake("unknown_car"), client)
                self.server.sendto(ac_frame(7200), client)
                self.assertEqual(next(stream), (7200, 8000))
                self.assertEqual(self.expect_ac_operation(1), client)
                for _ in range(3):
                    self.assertIsNone(next(stream))
                self.assertEqual(self.expect_ac_operation(3), client)
                client = self.expect_ac_operation(0)
                self.server.sendto(ac_handshake("known_car"), client)
                self.server.sendto(ac_frame(7900), client)
                self.assertEqual(next(stream), (7900, 9000))
                self.assertEqual(self.expect_ac_operation(1), client)
                self.stop.set()
                self.assertEqual(list(stream), [])
                self.assertEqual(self.expect_ac_operation(3), client)

    def test_ac_manual_limit_does_not_carry_into_another_car(self):
        with TemporaryDirectory() as install, patch.dict(os.environ, {"STEAM_COMPAT_INSTALL_PATH": install}):
            with patch.object(telemetry, "_AC_STREAM_TIMEOUT", 0.2):
                stream = telemetry.rpm_samples("ac", self.stop.is_set, max_rpm=8000, port=self.port)
                self.addCleanup(stream.close)
                self.assertIsNone(next(stream))
                client = self.expect_ac_operation(0)
                self.server.sendto(ac_handshake("first_car"), client)
                self.server.sendto(ac_frame(7200), client)
                self.assertEqual(next(stream), (7200, 8000))
                self.expect_ac_operation(1)
                for _ in range(3):
                    self.assertIsNone(next(stream))
                self.expect_ac_operation(3)
                client = self.expect_ac_operation(0)
                self.server.sendto(ac_handshake("second_car"), client)
                self.server.sendto(ac_frame(7800), client)
                self.assertIsNone(next(stream))
                self.expect_ac_operation(1)
                stream.close()
                self.assertEqual(self.expect_ac_operation(3), client)

    def test_ac_button_samples_without_redline(self):
        with TemporaryDirectory() as install, patch.dict(os.environ, {"STEAM_COMPAT_INSTALL_PATH": install}):
            stream = telemetry.rpm_samples("ac", self.stop, port=self.port, include_buttons=True)
            self.addCleanup(stream.close)
            self.assertIsNone(next(stream))
            client = self.expect_ac_operation(0)
            self.server.sendto(ac_handshake("unknown_car"), client)
            # ABS and TC enabled, plus pit and engine limiter signals.
            inactive_flags = bytes((1, 0, 0, 1, 1, 1))
            self.server.sendto(ac_frame(5000, inactive_flags), client)
            self.assertEqual(next(stream), (5000, None, frozenset(), None))
            self.assertEqual(self.expect_ac_operation(1), client)

            for flags, labels in (
                (bytes((1, 1, 0, 1, 0, 0)), ("ABS",)),
                (bytes((1, 0, 1, 1, 0, 0)), ("Traction Control",)),
                (bytes((1, 1, 1, 1, 0, 0)), ("ABS", "Traction Control")),
                (bytes((1, 2, 255, 1, 0, 0)), ()),
                (inactive_flags, ()),
            ):
                with self.subTest(flags=flags):
                    self.server.sendto(ac_frame(5000, flags), client)
                    self.assertEqual(next(stream), (5000, None, frozenset(labels), None))

            self.server.sendto(ac_frame(5000)[:-1], client)
            self.assertIsNone(next(stream))
            stream.close()
            self.assertEqual(self.expect_ac_operation(3), client)


def f1_header(fmt, packet_id, player=3):
    if fmt == 2022:
        return struct.pack("<HBBBBQfIBB", fmt, 1, 15, 1, packet_id, 1, 0.0, 1, player, 255)
    return struct.pack("<HBBBBBQfIIBB", fmt, fmt - 2000, 1, 0, 1, packet_id, 1, 0.0, 1, 1, player, 255)


def f1_telemetry(fmt=2024, rpm=11000, player=3, drs=0):
    header = f1_header(fmt, 6, player)
    cars = bytearray(22 * 60)
    struct.pack_into("<HB", cars, min(player, 21) * 60 + 16, rpm, drs)
    return header + bytes(cars) + bytes(3)


def f1_status(fmt=2024, max_rpm=13000, player=3, pit_limiter=0, fia_flag=0, drs_allowed=0):
    header = f1_header(fmt, 7, player)
    entry = 47 if fmt == 2022 else 55
    cars = bytearray(22 * entry)
    struct.pack_into("<H", cars, player * entry + 17, max_rpm)
    cars[player * entry + 4] = pit_limiter
    cars[player * entry + 22] = drs_allowed
    struct.pack_into("<b", cars, player * entry + 28, fia_flag)
    return header + bytes(cars)


def forza_packet(size=311, race_on=1, rpm=7000.0, max_rpm=9000.0):
    packet = bytearray(size)
    struct.pack_into("<iIfff", packet, 0, race_on, 1, max_rpm, 900.0, rpm)
    return bytes(packet)


def dirt_packet(rpm=650.0, max_rpm=800.0, size=264):
    packet = bytearray(size)
    struct.pack_into("<f", packet, 148, rpm)
    struct.pack_into("<f", packet, 252, max_rpm)
    return bytes(packet)


def wrc_packet(rpm=6000.0, max_rpm=8500.0, size=237):
    packet = bytearray(size)
    struct.pack_into("<fff", packet, 173, max_rpm, 900.0, rpm)
    return bytes(packet)


def outgauge_packet(rpm=5000.0, lights=0, size=92):
    packet = bytearray(size)
    struct.pack_into("<f", packet, 16, rpm)
    struct.pack_into("<I", packet, 44, lights)
    return bytes(packet)


class PassiveParserTest(unittest.TestCase):
    def test_f1_needs_status_for_redline_and_checks_sizes(self):
        for fmt in (2022, 2023, 2024, 2025):
            with self.subTest(fmt=fmt):
                parse = telemetry._F1Parser()
                self.assertEqual(parse(f1_telemetry(fmt)), (11000, None, frozenset(), None))
                self.assertIsNone(parse(f1_status(fmt)))
                self.assertEqual(parse(f1_telemetry(fmt, 12000)), (12000, 13000, frozenset(), None))
                self.assertIsNone(parse(f1_telemetry(fmt)[:-1]))
                self.assertIsNone(parse(f1_telemetry(fmt) + b"\0"))
        parse = telemetry._F1Parser()
        self.assertIsNone(parse(f1_telemetry(2021)))
        self.assertIsNone(parse(f1_telemetry(player=22)))
        self.assertIsNone(parse(b""))
        self.assertIsNone(parse(f1_header(2024, 2) + bytes(1352 - 29)))
        self.assertIsNone(parse(f1_telemetry(rpm=65535)))

    def test_f1_drs_light_follows_open_or_allowed_mode(self):
        for fmt in (2022, 2023, 2024, 2025):
            with self.subTest(fmt=fmt):
                for parse in (telemetry._F1Parser(), telemetry._F1Parser("open")):
                    parse(f1_status(fmt, drs_allowed=1))
                    self.assertEqual(parse(f1_telemetry(fmt))[2], frozenset())
                    self.assertEqual(parse(f1_telemetry(fmt, drs=1))[2], frozenset({"DRS"}))
                parse = telemetry._F1Parser("allowed")
                self.assertEqual(parse(f1_telemetry(fmt, drs=1))[2], frozenset())
                parse(f1_status(fmt, drs_allowed=1, pit_limiter=1))
                self.assertEqual(parse(f1_telemetry(fmt))[2], frozenset({"Pit Limiter", "DRS"}))
                parse(f1_status(fmt, drs_allowed=2))
                self.assertEqual(parse(f1_telemetry(fmt, drs=1))[2], frozenset())
                parse(f1_status(fmt, drs_allowed=0))
                self.assertEqual(parse(f1_telemetry(fmt, drs=1))[2], frozenset())
        self.assertEqual(telemetry.DRS_MODES, ("open", "allowed"))
        with self.assertRaises(ValueError):
            telemetry._F1Parser("closed")
        with self.assertRaises(ValueError):
            next(telemetry.rpm_samples("f1", lambda: True, drs="closed"))

    def test_f1_pit_limiter_drs_and_fia_flag(self):
        for fmt in (2022, 2023, 2024, 2025):
            with self.subTest(fmt=fmt):
                parse = telemetry._F1Parser()
                self.assertEqual(parse(f1_telemetry(fmt, drs=1)), (11000, None, frozenset({"DRS"}), None))
                self.assertIsNone(parse(f1_status(fmt, pit_limiter=1, fia_flag=3)))
                self.assertEqual(parse(f1_telemetry(fmt)), (11000, 13000, frozenset({"Pit Limiter"}), "yellow"))
                self.assertEqual(parse(f1_telemetry(fmt, drs=1))[2], frozenset({"Pit Limiter", "DRS"}))
                for flag, name in ((1, "green"), (2, "blue"), (3, "yellow"), (4, None), (-1, None), (0, None)):
                    parse(f1_status(fmt, fia_flag=flag))
                    self.assertEqual(parse(f1_telemetry(fmt))[2:], (frozenset(), name))
                # Only exact "on" values count; another car's data is ignored.
                parse(f1_status(fmt, pit_limiter=2))
                self.assertEqual(parse(f1_telemetry(fmt, drs=2))[2], frozenset())
                other = bytearray(f1_status(fmt, player=4, pit_limiter=1, fia_flag=1))
                other[22 if fmt == 2022 else 27] = 3
                parse(bytes(other))
                self.assertEqual(parse(f1_telemetry(fmt))[2:], (frozenset(), None))

    def test_forza_sizes_and_race_state(self):
        for size in (232, 311, 324, 331):
            self.assertEqual(telemetry._forza(forza_packet(size)), (7000, 9000, frozenset(), None))
        for packet in (forza_packet(race_on=0), forza_packet(300), forza_packet(rpm=-1.0),
                       forza_packet(rpm=float("nan")), forza_packet(max_rpm=0.0)[:231]):
            result = telemetry._forza(packet)
            self.assertTrue(result is None or result[1] is None, packet[:20])
        self.assertIsNone(telemetry._forza(forza_packet(rpm=-1.0)))
        self.assertIsNone(telemetry._forza(forza_packet(rpm=float("inf"))))

    def test_dirt_rally_2(self):
        self.assertEqual(telemetry._dirt_rally_2(dirt_packet()), (6500, 8000, frozenset(), None))
        self.assertEqual(telemetry._dirt_rally_2(dirt_packet(size=256)), (6500, 8000, frozenset(), None))
        for packet in (dirt_packet()[:-12], dirt_packet() + bytes(4), dirt_packet(rpm=float("nan")),
                       dirt_packet(rpm=-1.0), dirt_packet(rpm=5000.0)):
            self.assertIsNone(telemetry._dirt_rally_2(packet))

    def test_ea_wrc(self):
        self.assertEqual(telemetry._ea_wrc(wrc_packet()), (6000, 8500, frozenset(), None))
        self.assertEqual(telemetry._ea_wrc(wrc_packet(size=300)), (6000, 8500, frozenset(), None))
        for packet in (wrc_packet()[:184], wrc_packet(size=600), wrc_packet(rpm=float("nan")), wrc_packet(rpm=-5.0),
                       wrc_packet(rpm=20000.0)):
            self.assertIsNone(telemetry._ea_wrc(packet))

    def test_outgauge_lights_and_sizes(self):
        self.assertEqual(telemetry._outgauge(outgauge_packet()), (5000, None, frozenset(), None))
        self.assertEqual(telemetry._outgauge(outgauge_packet(lights=16 | 1024 | 2, size=96)),
                         (5000, None, frozenset({"ABS", "Traction Control"}), None))
        self.assertEqual(telemetry._outgauge(outgauge_packet(lights=1024))[2], frozenset({"ABS"}))
        self.assertEqual(telemetry._outgauge(outgauge_packet(lights=8)),
                         (5000, None, frozenset({"Pit Limiter"}), None))
        self.assertEqual(telemetry._outgauge(outgauge_packet(lights=0xFFFFFFFF))[2],
                         frozenset({"ABS", "Traction Control", "Pit Limiter"}))
        for packet in (outgauge_packet(size=91), outgauge_packet(size=94), outgauge_packet(rpm=float("nan")),
                       outgauge_packet(rpm=99999.0)):
            self.assertIsNone(telemetry._outgauge(packet))


class CustomTelemetryTest(unittest.TestCase):
    def test_valid_packets(self):
        parse = telemetry._custom
        self.assertEqual(parse(custom_packet(rpm=6500, redline=8000, lights=["ABS"])),
                         (6500, 8000, frozenset({"ABS"}), None))
        self.assertEqual(parse(custom_packet(rpm=6499.6)), (6500, None, frozenset(), None))
        self.assertEqual(parse(custom_packet(rpm=0, lights=[])), (0, None, frozenset(), None))
        self.assertEqual(parse(custom_packet(rpm=30000, redline=30000.0)), (30000, 30000, frozenset(), None))
        self.assertEqual(parse(" {\"rpm\": 5000, \"v\": 1} ".encode()), (5000, None, frozenset(), None))

    def test_unknown_keys_and_light_names_are_ignored(self):
        packet = custom_packet(rpm=4000, gear=3, extra={"a": [1]},
                               lights=["Traction Control", "abs", "ABS", "pit limiter", "Flag", "drs"])
        self.assertEqual(telemetry._custom(packet), (4000, None, frozenset({"ABS", "Traction Control"}), None))

    def test_pit_limiter_drs_and_flag(self):
        parse = telemetry._custom
        self.assertEqual(parse(custom_packet(rpm=4000, lights=["Pit Limiter", "DRS", "DRS"])),
                         (4000, None, frozenset({"Pit Limiter", "DRS"}), None))
        for flag in telemetry.FLAGS:
            with self.subTest(flag=flag):
                self.assertEqual(parse(custom_packet(rpm=4000, flag=flag)), (4000, None, frozenset(), flag))
        self.assertEqual(parse(custom_packet(rpm=4000, flag=None)), (4000, None, frozenset(), None))
        self.assertEqual(telemetry.FLAGS, gts_rpm.FLAGS)
        for flag in ("Yellow", "red", "", "none", 3, 0, True, False, ["green"], {"green": 1}):
            with self.subTest(flag=flag):
                self.assertIsNone(parse(custom_packet(rpm=4000, flag=flag)))

    def test_light_names_match_the_gts_output(self):
        self.assertEqual(telemetry.CUSTOM_LIGHTS, frozenset(gts_rpm._BUTTON_BITS))

    def test_size_limit(self):
        base = custom_packet(rpm=4000, pad="")
        exact = custom_packet(rpm=4000, pad="x" * (512 - len(base)))
        self.assertEqual(len(exact), 512)
        self.assertEqual(telemetry._custom(exact), (4000, None, frozenset(), None))
        self.assertIsNone(telemetry._custom(custom_packet(rpm=4000, pad="x" * (513 - len(base)))))

    def test_malformed_packets_are_dropped(self):
        bad = [
            b"", b"junk", b"{", b"\xff\xfe", "{\"v\":1,\"rpm\":1}".encode("utf-16"),
            b"[1, 2]", b"1", b"null", b'"rpm"', b"[" * 400 + b"]" * 100,
            b'{"rpm": 4000}', b'{"v": 2, "rpm": 4000}', b'{"v": "1", "rpm": 4000}',
            b'{"v": 1.0, "rpm": 4000}', b'{"v": true, "rpm": 4000}',
            b'{"v": 1}', b'{"v": 1, "rpm": null}', b'{"v": 1, "rpm": "4000"}', b'{"v": 1, "rpm": [4000]}',
            b'{"v": 1, "rpm": -1}', b'{"v": 1, "rpm": 30001}', b'{"v": 1, "rpm": 1e400}',
            b'{"v": 1, "rpm": NaN}', b'{"v": 1, "rpm": Infinity}', b'{"v": 1, "rpm": -Infinity}',
            b'{"v": 1, "rpm": true}', b'{"v": 1, "rpm": false}',
            b'{"v": 1, "rpm": 4000, "redline": 0}', b'{"v": 1, "rpm": 4000, "redline": 30001}',
            b'{"v": 1, "rpm": 4000, "redline": null}', b'{"v": 1, "rpm": 4000, "redline": true}',
            b'{"v": 1, "rpm": 4000, "redline": NaN}', b'{"v": 1, "rpm": 4000, "redline": "8000"}',
            b'{"v": 1, "rpm": 4000, "lights": "ABS"}', b'{"v": 1, "rpm": 4000, "lights": ["ABS", 1]}',
            b'{"v": 1, "rpm": 4000, "lights": {"ABS": true}}', b'{"v": 1, "rpm": 4000, "lights": null}',
        ]
        for packet in bad:
            with self.subTest(packet=packet[:40]):
                self.assertIsNone(telemetry._custom(packet))

    def test_source_validation(self):
        self.assertEqual(telemetry.DEFAULT_PORTS["custom"], 20800)
        self.assertIn("custom", telemetry.PASSIVE_SOURCES)
        others = {port for source, port in telemetry.DEFAULT_PORTS.items() if source != "custom"}
        self.assertNotIn(telemetry.CUSTOM_PORT, others | {telemetry.AC_PORT})
        stop = Event()
        stop.set()
        calls = []
        with patch.object(telemetry, "_passive_samples", lambda *args: iter(calls.append(args[1:4]) or ())):
            for kwargs in ({}, {"port": 1, "max_rpm": 1}, {"port": 65535, "max_rpm": 30000}):
                self.assertEqual(list(telemetry.rpm_samples("custom", stop, **kwargs)), [])
        self.assertEqual(calls, [("custom", 20800, None), ("custom", 1, 1), ("custom", 65535, 30000)])
        for kwargs in ({"port": 0}, {"port": 65536}, {"port": "20800"}, {"max_rpm": 0},
                       {"max_rpm": 30001}, {"max_rpm": 8000.0}, {"max_rpm": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                list(telemetry.rpm_samples("custom", stop, **kwargs))

    def test_example_packets_parse(self):
        example = load_example()
        self.assertEqual(example.HOST, "127.0.0.1")
        self.assertEqual(telemetry._custom(example.packet(7000.4, 8000, ["ABS"])), (7000, 8000, frozenset({"ABS"}), None))
        self.assertEqual(telemetry._custom(example.packet(900)), (900, None, frozenset(), None))
        self.assertEqual(telemetry._custom(example.packet(900, None, ["Pit Limiter", "DRS"], "white")),
                         (900, None, frozenset({"Pit Limiter", "DRS"}), "white"))
        self.assertEqual(example.FLAGS, telemetry.FLAGS)


class PassiveSocketTest(unittest.TestCase):
    def free_port(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    def send(self, port, *packets):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            for packet in packets:
                sender.sendto(packet, ("127.0.0.1", port))

    def test_outgauge_stream_uses_manual_redline_and_ignores_garbage(self):
        port, stop = self.free_port(), Event()
        stream = telemetry.rpm_samples("outgauge", stop, port=port, max_rpm=8000, include_buttons=True)
        self.addCleanup(stream.close)
        self.assertIsNone(next(stream))  # bound, idle
        self.send(port, b"junk", outgauge_packet(4000, 1024))
        samples = [next(stream) for _ in range(2)]
        self.assertIn((4000, 8000, frozenset({"ABS"}), None), samples)
        stop.set()
        self.assertEqual(list(stream), [])

    def test_stream_without_redline_yields_nothing_usable(self):
        port, stop = self.free_port(), Event()
        stream = telemetry.rpm_samples("outgauge", stop, port=port)
        self.addCleanup(stream.close)
        next(stream)
        self.send(port, outgauge_packet(4000))
        self.assertIsNone(next(stream))
        stop.set()

    def test_custom_stream_from_example_sender(self):
        example = load_example()
        port, stop = self.free_port(), Event()
        stream = telemetry.rpm_samples("custom", stop, port=port, max_rpm=7000, include_buttons=True)
        self.addCleanup(stream.close)
        self.assertIsNone(next(stream))  # bound, idle
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            sender.sendto(b'{"v": 1, "rpm": NaN}', ("127.0.0.1", port))
            example.send(sender, port, 5000, 8000, ["Traction Control"])
            example.send(sender, port, 3000)
            example.send(sender, port, 2000, None, ["Pit Limiter"], "blue")
            sender.sendto(custom_packet(rpm=2000, flag="red"), ("127.0.0.1", port))
        samples = [next(stream) for _ in range(5)]
        self.assertIn((5000, 8000, frozenset({"Traction Control"}), None), samples)
        self.assertIn((3000, 7000, frozenset(), None), samples)
        self.assertIn((2000, 7000, frozenset({"Pit Limiter"}), "blue"), samples)
        self.assertEqual(samples.count(None), 2)
        stop.set()
        self.assertEqual(list(stream), [])

    def test_custom_stream_without_buttons_needs_a_redline(self):
        example = load_example()
        port, stop = self.free_port(), Event()
        stream = telemetry.rpm_samples("custom", stop, port=port)
        self.addCleanup(stream.close)
        next(stream)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            example.send(sender, port, 3000)
            example.send(sender, port, 6000, 8000)
        self.assertEqual([next(stream) for _ in range(2)], [None, (6000, 8000)])
        stop.set()

    def test_forza_stream_and_manual_limit_validation(self):
        port, stop = self.free_port(), Event()
        stream = telemetry.rpm_samples("forza", stop, port=port)
        self.addCleanup(stream.close)
        next(stream)
        self.send(port, forza_packet())
        self.assertEqual(next(stream), (7000, 9000))
        with self.assertRaises(ValueError):
            list(telemetry.rpm_samples("forza", stop, max_rpm=0))
        with self.assertRaises(ValueError):
            list(telemetry.rpm_samples("nope", stop))


if __name__ == "__main__":
    unittest.main()
