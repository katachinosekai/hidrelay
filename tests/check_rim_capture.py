"""Rim capture: payload, scrubber, consent memory, sending to a fake local relay, and the offscreen dialog."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

import device_registry as registry
import rim_capture as rc
import rim_capture_dialog
from rim_capture_dialog import CaptureDialog
import rim_diagram_widget
from rim_diagram_widget import RimWidget

APP = QApplication.instance() or QApplication([])
PROFILE = bytes((0x90,)) + bytes(range(240))
IDLE = bytes((1,)) + bytes(38)
RAW = {"base_model": "Alpha Ultimate", "usb_revision": "0x0522", "firmware_number": 8123,
       "rim_model": "GT Neo", "rim_code": 6, "detection_rule": "selector",
       "profile_hex": PROFILE.hex(), "idle_input_hex": IDLE.hex(),
       "decoded": {"rpm_stage_colors": [4, 4, 3], "logo_mode": "Static", "brightness": 80, "enabled": True}}


def payload(note="", **changes):
    return rc.build_payload({**RAW, **changes}, note, version="0.2.11", os_label="Fedora Linux 44")


class FakeRelay:
    """A loopback HTTP server that records posts and answers with scripted statuses."""

    def __init__(self, *statuses):
        self.statuses, self.posts, self.headers = list(statuses), [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.posts.append((self.headers["Content-Type"], body.decode()))
                outer.headers.append(self.headers)
                status = outer.statuses.pop(0) if outer.statuses else 200
                self.send_response(status)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PayloadTest(unittest.TestCase):
    def test_schema_fields_and_size(self):
        data = payload(note="Buttons feel fine.")
        self.assertEqual(data["schema"], "hidrelay-rim-capture/1")
        self.assertEqual(len(data["report_90"]), 482)
        self.assertEqual(data["base"]["firmware_number"], 8123)
        self.assertEqual(data["rim"], {"model": "GT Neo", "code": 6, "detection_rule": "selector"})
        self.assertLessEqual(len(rc.payload_json(data).encode()), rc.MAX_BYTES)
        self.assertEqual(json.loads(rc.payload_json(data)), data)

    def test_size_limit(self):
        big = {f"field_{i}": [1000000] * 80 for i in range(40)}
        with self.assertRaisesRegex(rc.CaptureError, "limit"):
            payload(decoded=big)

    def test_note_limit_and_unknown_fields_dropped(self):
        with self.assertRaisesRegex(rc.CaptureError, "500"):
            payload(note="x" * 501)
        self.assertNotIn("extra", payload(extra="secret"))
        self.assertNotIn("secret", rc.payload_json(payload(extra="secret")))

    def test_report_ids_allow_list(self):
        for field, bad in (("profile_hex", bytes((0x91,)) + PROFILE[1:]), ("idle_input_hex", bytes((0xF0,)) + IDLE[1:])):
            with self.assertRaisesRegex(rc.CaptureError, "report ID|must be"):
                payload(**{field: bad.hex()})
        with self.assertRaises(rc.CaptureError):
            payload(profile_hex=PROFILE[:-1].hex())
        with self.assertRaises(rc.CaptureError):
            payload(profile_hex="zz" * 241)


class ScrubberTest(unittest.TestCase):
    def test_note_is_scrubbed(self):
        note = ("serial: SN123456789 at /home/alice/.config/x, mail bob@example.com, host 192.168.1.20, "
                "usb 1-2.3, fe80::1:2:3:4")
        data = payload(note=note)
        for secret in ("SN123456789", "alice", "example.com", "192.168", "1-2.3", "fe80"):
            self.assertNotIn(secret, data["note"])
        self.assertEqual(rc.find_personal(json.dumps(data["note"])), [])

    def test_known_private_strings_removed_and_refused(self):
        data = rc.build_payload({**RAW}, note="my pc is Battlestation", extra_private=("Battlestation",))
        self.assertNotIn("Battlestation", data["note"])
        data["note"] = "my pc is Battlestation"
        with self.assertRaises(rc.PersonalDataError):
            rc.verify_payload(data, ("Battlestation",))

    def test_planted_values_in_structured_fields_refused(self):
        for field, value in (("rim_model", "GT Neo SN1234567890"), ("base_model", "me@example.com"),
                             ("detection_rule", "/dev/hidraw3"), ("usb_revision", "10.0.0.5")):
            with self.assertRaises(rc.CaptureError, msg=field):
                payload(**{field: value})
        with self.assertRaises(rc.CaptureError):
            payload(rim_model="GT Neo me@example.com")

    def test_planted_after_build_is_refused(self):
        for planted in ("SN1234567890", "/home/alice/x", "alice@example.com", "10.1.2.3", "1-2.3", "serial: 5"):
            data = payload()
            data["decoded"]["note_text"] = planted
            with self.assertRaises(rc.PersonalDataError, msg=planted):
                rc.verify_payload(data)

    def test_username_and_hostname_refused(self):
        with patch.object(rc, "private_strings", return_value=["alice", "Battlestation"]):
            data = payload()
            data["note"] = "ran as Alice"
            with self.assertRaises(rc.PersonalDataError):
                rc.verify_payload(data)

    def test_refused_capture_is_not_sent(self):
        relay = FakeRelay()
        try:
            data = payload()
            data["note"] = "alice@example.com"
            with self.assertRaises(rc.PersonalDataError):
                rc.send_capture(data, url=relay.url)
            self.assertEqual(relay.posts, [])
        finally:
            relay.close()

    def test_digit_serials_machine_names_and_steam_ids(self):
        planted = {"12345678": "an all-digit serial number", "20240917003511": "an all-digit serial number",
                   "DESKTOP-ABCDEFG": "a machine name", "laptop-4f2k9qz": "a machine name",
                   "WIN-Q1W2E3R4": "a machine name", "76561197960287930": "a Steam ID"}
        for value, label in planted.items():
            with self.subTest(value=value):
                note = payload(note=f"seen on {value} today")["note"]
                self.assertNotIn(value, note)
                self.assertIn("[removed]", note)
                data = payload()
                data["decoded"]["note_text"] = value
                with self.assertRaisesRegex(rc.PersonalDataError, label):
                    rc.verify_payload(data)
                with self.assertRaises(rc.CaptureError):
                    payload(rim_model=f"GT Neo {value}")
        # Short numbers, versions and plain hyphenated words stay.
        for kept in ("1234567", "0.3.0", "8123", "Fedora Linux 44", "Win-Win", "DESKTOP-PC"):
            self.assertEqual(rc.find_personal(json.dumps({"x": kept})), [], kept)

    def test_base_serial_passed_as_private_is_refused(self):
        rc.build_payload({**RAW, "rim_model": "GT Neo AB12"}, version="1.0", os_label="Linux")
        with self.assertRaises(rc.CaptureError):
            rc.build_payload({**RAW, "rim_model": "GT Neo AB12"}, version="1.0", os_label="Linux",
                             extra_private=("AB12",))
        data = rc.build_payload({**RAW}, note="base AB12", version="1.0", os_label="Linux", extra_private=("AB12",))
        self.assertNotIn("AB12", data["note"])

    def test_clean_payload_has_no_findings(self):
        self.assertEqual(rc.find_personal(rc.payload_json({k: v for k, v in payload().items()
                                                           if k not in ("report_90", "idle_input_01")})), [])


class SendTest(unittest.TestCase):
    def test_send_success_format(self):
        relay = FakeRelay(200)
        try:
            rc.send_capture(payload(), url=relay.url, timeout=5)
            self.assertEqual(len(relay.posts), 1)
            content_type, body = relay.posts[0]
            self.assertTrue(content_type.startswith("multipart/form-data"))
            for text in ('name="app"\r\n\r\nhidrelay', 'name="type"\r\n\r\nrim-capture', 'name="version"',
                         'name="payload"', rc.SCHEMA):
                self.assertIn(text, body)
        finally:
            relay.close()

    def test_client_header_is_sent(self):
        relay = FakeRelay(200)
        try:
            rc.send_capture(payload(), url=relay.url, timeout=5)
            self.assertEqual(relay.headers[0]["X-Report-Client"], "hidrelay")
            self.assertLessEqual(int(relay.headers[0]["Content-Length"]), rc.MAX_REQUEST_BYTES)
        finally:
            relay.close()

    def test_forbidden_and_too_large_are_not_retried(self):
        for status in (403, 413):
            relay = FakeRelay(status, 200)
            try:
                with self.assertRaisesRegex(rc.CaptureError, str(status)):
                    rc.send_capture(payload(), url=relay.url, timeout=5)
                self.assertEqual(len(relay.posts), 1)
            finally:
                relay.close()

    def test_oversized_request_is_never_sent(self):
        relay = FakeRelay(200)
        try:
            with patch.object(rc, "MAX_REQUEST_BYTES", 1024), \
                    self.assertRaisesRegex(rc.CaptureError, "too large to send"):
                rc.send_capture(payload(), url=relay.url, timeout=5)
            self.assertEqual(relay.posts, [])
        finally:
            relay.close()

    def test_one_retry_on_server_error(self):
        relay = FakeRelay(500, 200)
        try:
            rc.send_capture(payload(), url=relay.url, timeout=5)
            self.assertEqual(len(relay.posts), 2)
        finally:
            relay.close()

    def test_failure_after_retry_and_no_retry_on_rejection(self):
        relay = FakeRelay(503, 503)
        try:
            with self.assertRaisesRegex(rc.CaptureError, "503"):
                rc.send_capture(payload(), url=relay.url, timeout=5)
            self.assertEqual(len(relay.posts), 2)
        finally:
            relay.close()
        relay = FakeRelay(400, 200)
        try:
            with self.assertRaisesRegex(rc.CaptureError, "400"):
                rc.send_capture(payload(), url=relay.url, timeout=5)
            self.assertEqual(len(relay.posts), 1)
        finally:
            relay.close()

    def test_unreachable_relay(self):
        relay = FakeRelay()
        url = relay.url
        relay.close()
        with self.assertRaisesRegex(rc.CaptureError, "Could not reach"):
            rc.send_capture(payload(), url=url, timeout=1)

    def test_default_url_is_fixed(self):
        self.assertEqual(rc.RELAY_URL, "https://pzlauncher-report-relay.katachinosekai.workers.dev")

    def test_save_writes_the_same_json(self):
        with tempfile.TemporaryDirectory() as folder:
            data = payload()
            path = rc.save_to_file(data, Path(folder) / "capture.json")
            self.assertEqual(path.read_text(encoding="utf-8"), rc.payload_json(data))


class ConsentTest(unittest.TestCase):
    def test_persistence_and_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state" / "consent.json"
            store = rc.ConsentStore(path)
            self.assertTrue(store.should_ask("gt_neo"))
            store.set("gt_neo", rc.NEVER)
            store.set("neo_x", rc.SENT)
            again = rc.ConsentStore(path)
            self.assertEqual((again.get("gt_neo"), again.get("neo_x")), (rc.NEVER, rc.SENT))
            self.assertFalse(again.should_ask("gt_neo"))
            self.assertTrue(again.should_ask("gt4"))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_text("garbage")
            self.assertTrue(rc.ConsentStore(path).should_ask("gt_neo"))

    def test_tiers(self):
        # The FX is tier A for buttons and encoders, but its logo lighting still needs a capture.
        for key in ("gt_neo", "neo_x", "gt1", "gt4", "fx", "unrecognized-9"):
            self.assertTrue(rc.should_offer(key), key)
        for key in ("gts", "gtc", "fx_pro"):
            self.assertFalse(rc.should_offer(key), key)
        self.assertEqual(rc.model_key(None, 9), "unrecognized-9")
        self.assertEqual(rc.capture_purpose("fx"), "FX logo lighting")
        self.assertEqual(rc.capture_purpose("gt_neo"), "GT Neo lighting")
        self.assertIsNone(rc.capture_purpose("gts"))

    def test_tiers_come_from_the_lighting_tables(self):
        import rim_lighting
        self.assertEqual(rc.RIM_TIERS, {key: rim.tier for key, rim in rim_lighting.RIMS.items()})
        self.assertEqual(set(rc.RIM_TIERS), {rim.key for rim in registry.RIMS})


class DialogTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, rim_capture_dialog.CaptureDialog, "sender", CaptureDialog.sender)

    def wait(self, dialog, until):
        for _ in range(400):
            APP.processEvents()
            if until():
                return
            threading.Event().wait(0.01)
        self.fail("timed out")

    def test_preview_is_exact_and_read_only(self):
        data = payload()
        dialog = CaptureDialog(data)
        self.assertEqual(dialog.preview.toPlainText(), rc.payload_json(data))
        self.assertTrue(dialog.preview.isReadOnly())
        self.assertEqual([b.text() for b in (dialog.send_button, dialog.save_button, dialog.not_now_button,
                                             dialog.never_button)], ["Send", "Save to file…", "Not now", "Never"])

    def test_send_success_closes_as_sent(self):
        relay = FakeRelay(200)
        try:
            dialog = CaptureDialog(payload())
            CaptureDialog.sender = staticmethod(lambda data: rc.send_capture(data, url=relay.url, timeout=5))
            dialog.send_button.click()
            self.wait(dialog, lambda: dialog.outcome)
            self.assertEqual(dialog.outcome, "sent")
            self.assertEqual(len(relay.posts), 1)
        finally:
            relay.close()

    def test_send_failure_falls_back_to_save(self):
        relay = FakeRelay(500, 500)
        with tempfile.TemporaryDirectory() as folder:
            try:
                data = payload()
                dialog = CaptureDialog(data)
                CaptureDialog.sender = staticmethod(lambda d: rc.send_capture(d, url=relay.url, timeout=5))
                target = str(Path(folder) / "out.json")
                CaptureDialog.choose_file = staticmethod(lambda parent, name: target)
                dialog.send_button.click()
                self.wait(dialog, lambda: "Nothing was sent" in dialog.status.text())
                self.assertIsNone(dialog.outcome)
                self.assertTrue(dialog.send_button.isEnabled())
                dialog.save_button.click()
                self.assertEqual(dialog.outcome, "saved")
                self.assertEqual(Path(target).read_text(encoding="utf-8"), rc.payload_json(data))
            finally:
                relay.close()

    def test_forbidden_relay_falls_back_to_save_without_retry(self):
        relay = FakeRelay(403, 200)
        try:
            dialog = CaptureDialog(payload())
            CaptureDialog.sender = staticmethod(lambda d: rc.send_capture(d, url=relay.url, timeout=5))
            dialog.send_button.click()
            self.wait(dialog, lambda: "Nothing was sent" in dialog.status.text())
            self.assertIn("403", dialog.status.text())
            self.assertIn("Save to file", dialog.status.text())
            self.assertIsNone(dialog.outcome)
            self.assertEqual(len(relay.posts), 1)
            self.assertEqual(relay.headers[0]["X-Report-Client"], "hidrelay")
        finally:
            relay.close()

    def test_not_now_and_never(self):
        for button, outcome in (("not_now_button", "not_now"), ("never_button", "never")):
            dialog = CaptureDialog(payload())
            getattr(dialog, button).click()
            self.assertEqual(dialog.outcome, outcome)


class WidgetTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(rc.set_collector, None)
        self.widget = RimWidget(Path(self.folder.name) / "confirmations.json")
        self.widget.capture_consent = rc.ConsentStore(Path(self.folder.name) / "consent.json")
        self.widget.capture_offers = True
        rc.set_collector(lambda rim: {**{k: v for k, v in RAW.items() if k not in ("rim_model", "rim_code")}})

    def report(self, rim):
        data = bytearray(39)
        data[0], data[28] = 1, rim
        return bytes(data)

    def run_dialog(self, outcome):
        shown = []

        def fake_exec(dialog):
            shown.append(dialog)
            dialog.outcome = outcome
        return shown, patch.object(CaptureDialog, "exec", fake_exec)

    def test_offer_once_for_tier_b_rim_and_never_remembered(self):
        shown, patcher = self.run_dialog("never")
        with patcher:
            self.widget.feed_report(self.report(6))        # GT Neo, tier B
            APP.processEvents()
            self.assertEqual(len(shown), 1)
            self.assertEqual(shown[0].payload["rim"]["model"], "GT Neo")
            self.assertEqual(self.widget.capture_consent.get("gt_neo"), rc.NEVER)
            self.widget.feed_report(self.report(0))
            self.widget.feed_report(self.report(6))
            APP.processEvents()
            self.assertEqual(len(shown), 1)

    def test_capture_refuses_the_base_serial(self):
        self.widget.set_serial("QX7Z")
        rc.set_collector(lambda rim: {**{k: v for k, v in RAW.items() if k not in ("rim_model", "rim_code")},
                                      "detection_rule": "selector QX7Z"})
        shown, patcher = self.run_dialog("not_now")
        with patcher:
            self.widget.feed_report(self.report(6))
            APP.processEvents()
            self.assertEqual(shown, [])         # refused before any preview, so it can never be sent
            self.widget.set_serial("OTHER-BASE")
            self.widget.share_capture()
        self.assertEqual(len(shown), 1)
        self.assertIn("QX7Z", shown[0].payload["rim"]["detection_rule"])

    def test_not_now_is_asked_once_per_session_only(self):
        shown, patcher = self.run_dialog("not_now")
        with patcher:
            self.widget.feed_report(self.report(11))        # Neo X
            self.widget.feed_report(self.report(0))
            self.widget.feed_report(self.report(11))
            APP.processEvents()
            self.assertEqual(len(shown), 1)
            self.assertTrue(self.widget.capture_consent.should_ask("neo_x"))

    def test_sent_is_remembered_and_unrecognized_offered(self):
        shown, patcher = self.run_dialog("sent")
        with patcher:
            self.widget.feed_report(self.report(9))         # unrecognized code
            APP.processEvents()
            self.assertEqual(len(shown), 1)
            self.assertEqual(self.widget.capture_consent.get("unrecognized-9"), rc.SENT)

    def test_fx_is_offered_once_for_its_logo_lighting(self):
        shown, patcher = self.run_dialog("not_now")
        with patcher:
            self.widget.feed_report(self.report(2))         # FX: tier A buttons, tier B logo
            APP.processEvents()
            self.assertEqual(len(shown), 1)
            self.assertEqual(shown[0].payload["rim"]["model"], "FX")
            self.assertIn("helps confirm FX logo lighting", shown[0].intro.text())
            self.widget.feed_report(self.report(0))
            self.widget.feed_report(self.report(2))
            APP.processEvents()
            self.assertEqual(len(shown), 1)                 # once per rim model and session
            self.widget.feed_report(self.report(4))         # GTC: nothing pending, no offer
            APP.processEvents()
            self.assertEqual(len(shown), 1)

    def test_fx_never_is_remembered_and_gt_neo_names_its_purpose(self):
        shown, patcher = self.run_dialog("never")
        with patcher:
            self.widget.feed_report(self.report(2))
            APP.processEvents()
            self.assertEqual(self.widget.capture_consent.get("fx"), rc.NEVER)
            self.widget.feed_report(self.report(6))
            APP.processEvents()
            self.assertEqual(len(shown), 2)
            self.assertIn("helps confirm GT Neo lighting", shown[1].intro.text())

    def test_read_only_profile_capture_opens_the_share_dialog(self):
        self.widget.feed_report(self.report(4))             # GTC
        shown, patcher = self.run_dialog("not_now")
        import gts_lighting_widget
        with patcher, patch.object(gts_lighting_widget.QFileDialog, "getSaveFileName") as save:
            self.widget.lighting._capture = {"rim": "gtc"}
            self.widget.lighting.capture_button.click()
            self.assertEqual(len(shown), 1)
            save.assert_not_called()

    def test_no_offer_for_tier_a_ambiguous_or_when_off(self):
        shown, patcher = self.run_dialog("never")
        with patcher:
            self.widget.feed_report(self.report(5))         # GTS, tier A
            self.widget.feed_report(self.report(4))         # GTC, tier A with nothing pending
            self.widget.feed_report(self.report(3))         # FX Pro, tier A with nothing pending
            self.widget.feed_report(self.report(1))         # GT1/GT4 not yet confirmed
            self.widget.capture_offers = False
            self.widget.feed_report(self.report(6))
            APP.processEvents()
            self.assertEqual(shown, [])

    def test_manual_button_works_for_any_rim_and_reports_unavailable(self):
        self.assertFalse(self.widget.capture_button.isEnabled())
        self.widget.feed_report(self.report(5))
        self.assertTrue(self.widget.capture_button.isEnabled())
        shown, patcher = self.run_dialog("not_now")
        with patcher:
            self.widget.capture_button.click()
            self.assertEqual(len(shown), 1)
        rc.set_collector(None)
        with patch.object(QMessageBox, "information") as info:
            self.widget.capture_button.click()
            self.assertIn("not available", info.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
