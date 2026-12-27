"""Check the SIMAGIC base and rim registry, FFB tiers and opt-ins with simulated devices."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import alpha_profile
import check_alpha_profile
from check_alpha_profile import INPUT_CHANGE, OUTPUT_1, ULTIMATE_DESCRIPTOR
import device_consent as consent
import device_registry as registry
import wheel_probe


class BaseIdentityChecks(unittest.TestCase):
    def test_seven_base_families_and_eight_rim_families(self):
        self.assertEqual([base.name for base in registry.BASES],
                         ["Alpha Mini", "Alpha", "Alpha Ultimate", "EVO Sport", "EVO", "EVO Pro", "EVO Ultra"])
        self.assertEqual([rim.name for rim in registry.RIMS],
                         ["FX", "FX Pro", "GT1", "GT4", "GTC", "GTS", "GT Neo", "Neo X"])
        self.assertEqual(len({base.key for base in registry.BASES}), 7)
        self.assertEqual(len({rim.key for rim in registry.RIMS}), 8)

    def test_alpha_models_need_an_exact_product_name(self):
        for name, key in (("Alpha", "alpha"), ("SIMAGIC Alpha Mini", "alpha_mini"),
                          ("Simagic Simagic Alpha Ultimate", "alpha_ultimate")):
            with self.subTest(name=name):
                match = registry.identify_base(0x0483, 0x0522, name)
                self.assertEqual(match.family.key, key)
        for name in ("Alpha EVO", "M10", "", None, "Alpha Ultimate 2"):
            with self.subTest(name=name):
                match = registry.identify_base(0x0483, 0x0522, name)
                self.assertFalse(match.recognized)
                self.assertEqual(match.name, registry.UNRECOGNIZED)

    def test_alpha_firmware_band_cross_check(self):
        cases = ((17195, "Alpha Mini", True), (16195, "Alpha", True), (18195, "Alpha Ultimate", True),
                 (18195, "Alpha Mini", False), (16195, "Alpha Ultimate", False), (0, "Alpha", True))
        for word, name, recognized in cases:
            with self.subTest(word=word, name=name):
                match = registry.identify_base(0x0483, 0x0522, name, firmware_word=word)
                self.assertEqual(match.recognized, recognized)
        self.assertEqual(registry.alpha_family_for_firmware(7500), "alpha_mini")
        self.assertIsNone(registry.alpha_family_for_firmware(0))

    def test_evo_models_are_named_only_when_confirmed(self):
        self.assertEqual(registry.identify_base(0x3670, 0x0502).name, "EVO Ultra")
        self.assertEqual(registry.identify_base(0x3670, 0x0500, torque_code=9).name, "EVO Sport")
        self.assertEqual(registry.identify_base(0x3670, 0x0500, torque_code=12).name, "EVO")
        self.assertEqual(registry.identify_base(0x3670, 0x0501, torque_code=18).name, "EVO Pro")
        unconfirmed = registry.identify_base(0x3670, 0x0500)
        self.assertFalse(unconfirmed.recognized)
        self.assertEqual(unconfirmed.name, "EVO Sport or EVO (model not confirmed)")
        for pid, torque in ((0x0500, 0), (0x0500, 18), (0x0501, 15), (0x0501, 21)):
            with self.subTest(pid=pid, torque=torque):
                self.assertEqual(registry.identify_base(0x3670, pid, torque_code=torque).name, registry.UNRECOGNIZED)

    def test_unknown_ids_are_never_guessed(self):
        for vendor, product in ((0x3670, 0x0505), (0x3670, 0x9999), (0x0483, 0x0523), (0x1234, 0xBEAD)):
            with self.subTest(usb=(vendor, product)):
                self.assertEqual(registry.identify_base(vendor, product, "Alpha").name, registry.UNRECOGNIZED)


class RimIdentityChecks(unittest.TestCase):
    def test_selectors_map_to_one_rim_or_an_explicit_ambiguity(self):
        expected = {2: "FX", 3: "FX Pro", 4: "GTC", 5: "GTS", 6: "GT Neo", 11: "Neo X"}
        for selector, name in expected.items():
            with self.subTest(selector=selector):
                match = registry.identify_rim_selector(selector)
                self.assertTrue(match.recognized)
                self.assertEqual(match.name, name)
        shared = registry.identify_rim_selector(1)
        self.assertFalse(shared.recognized)
        self.assertEqual({rim.key for rim in shared.candidates}, {"gt1", "gt4"})
        self.assertIn("press a button", shared.name)
        self.assertFalse(registry.identify_rim_selector(0).mounted)
        for selector in (7, 8, 9, 10, 12, 13, 14, 15):
            with self.subTest(selector=selector):
                self.assertEqual(registry.identify_rim_selector(selector).name, registry.UNRECOGNIZED)
        self.assertEqual(registry.identify_rim_selector(0x45).name, "GTS")

    def test_direct_rims_use_product_names_when_the_id_is_shared(self):
        self.assertEqual(registry.identify_direct_rim(0x0483, 0x0529, "GTS Wheel").name, "GTS")
        self.assertEqual(registry.identify_direct_rim(0x0483, 0x0529, "FX Pro Wheel").name, "FX Pro")
        self.assertEqual(registry.identify_direct_rim(0x0483, 0x0524, "GT4").name, "GT4")
        self.assertEqual(registry.identify_direct_rim(0x3670, 0x0805).name, "GT Neo")
        self.assertEqual(registry.identify_direct_rim(0x3670, 0x0808).name, "Neo X")
        self.assertEqual(registry.identify_direct_rim(0x0483, 0x0529, "Other Wheel").name, registry.UNRECOGNIZED)

    def test_layouts_are_consistent(self):
        for rim in registry.RIMS:
            with self.subTest(rim=rim.name):
                layout = rim.layout
                self.assertGreater(layout.buttons, 0)
                self.assertGreaterEqual(rim.digital_inputs, layout.buttons)
        self.assertTrue(registry.RIMS_BY_KEY["fx_pro"].layout.display)
        # Rev light bars: FX Pro (21 LEDs round its screen) and GTC, as listed by the maker.
        self.assertTrue(registry.RIMS_BY_KEY["fx_pro"].layout.rpm_lights)
        self.assertTrue(registry.RIMS_BY_KEY["gtc"].layout.rpm_lights)
        self.assertFalse(registry.RIMS_BY_KEY["gtc"].layout.display)
        self.assertEqual(registry.RIMS_BY_KEY["gts"].layout.clutch_paddles, 0)


class FfbPolicyChecks(unittest.TestCase):
    def policy(self, name, *, sha="a" * 64, output=True, **identity):
        match = (registry.identify_base(0x0483, 0x0522, name) if name
                 else registry.identify_base(**identity))
        return registry.ffb_policy(match, descriptor_sha256=sha, output_matches=output)

    def test_verified_experimental_evo_and_unknown_tiers(self):
        verified = self.policy("Alpha Ultimate", sha=registry.ALPHA_ULTIMATE_DESCRIPTOR_SHA256)
        self.assertEqual((verified.tier, verified.requires_opt_in), ("verified", False))
        for name in ("Alpha", "Alpha Mini", "Alpha Ultimate"):
            with self.subTest(name=name):
                policy = self.policy(name)
                self.assertEqual(policy.tier, "experimental")
                self.assertTrue(policy.requires_opt_in)
                self.assertEqual(self.policy(name, output=False).tier, "unavailable")
        self.assertEqual(self.policy("Alpha Mini", sha=registry.ALPHA_ULTIMATE_DESCRIPTOR_SHA256).tier,
                         "experimental")
        for identity in ({"vendor": 0x3670, "product": 0x0502}, {"vendor": 0x3670, "product": 0x0500},
                         {"vendor": 0x3670, "product": 0x0501, "torque_code": 18}):
            with self.subTest(identity=identity):
                policy = self.policy(None, sha=registry.ALPHA_ULTIMATE_DESCRIPTOR_SHA256, **identity)
                self.assertEqual(policy.tier, "unavailable")
                self.assertEqual(policy.reason, registry.EVO_FFB_REASON)
        unknown = self.policy("M10")
        self.assertEqual(unknown.tier, "unavailable")
        self.assertIn("does not recognize", unknown.reason)


class UsbScanChecks(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def device(self, name, vendor, product, product_name=None, serial=None):
        path = self.root / name
        path.mkdir()
        (path / "idVendor").write_text(f"{vendor}\n")
        (path / "idProduct").write_text(f"{product}\n")
        if product_name is not None:
            (path / "product").write_text(f"{product_name}\n")
        if serial is not None:
            (path / "serial").write_text(f"{serial}\n")

    def test_scan_names_every_simagic_family_and_skips_other_hardware(self):
        self.device("1-1", "0483", "0522", "SIMAGIC Alpha Mini", "S1")
        self.device("1-2", "3670", "0502")
        self.device("1-3", "3670", "0500")
        self.device("1-4", "0483", "0529", "GTS Wheel")
        self.device("1-5", "3670", "0808")
        self.device("1-6", "3670", "0505")
        self.device("1-7", "0483", "0522", "Something Else")
        self.device("1-8", "0483", "5740", "STM32 Virtual COM")
        self.device("1-9", "046d", "c24f", "G29")
        (self.root / "1-1:1.0").mkdir()
        found = {device.path.name: device for device in registry.scan_usb(self.root)}
        self.assertEqual(sorted(found), ["1-1", "1-2", "1-3", "1-4", "1-5", "1-6", "1-7"])
        self.assertEqual((found["1-1"].kind, found["1-1"].name, found["1-1"].serial), ("base", "Alpha Mini", "S1"))
        self.assertIsNone(found["1-1"].ffb_reason)
        self.assertEqual((found["1-2"].name, found["1-2"].ffb_reason), ("EVO Ultra", registry.EVO_FFB_REASON))
        self.assertEqual(found["1-3"].kind, "base")
        self.assertIn("not confirmed", found["1-3"].name)
        self.assertEqual(found["1-3"].ffb_reason, registry.EVO_FFB_REASON)
        self.assertEqual((found["1-4"].kind, found["1-4"].name), ("rim", "GTS"))
        self.assertEqual((found["1-5"].kind, found["1-5"].name), ("rim", "Neo X"))
        for name in ("1-6", "1-7"):
            self.assertEqual((found[name].kind, found[name].name), ("unknown", registry.UNRECOGNIZED))
        public = found["1-1"].public()
        self.assertNotIn("serial", public)
        self.assertNotIn(str(self.root), json.dumps(public))

    def test_probe_report_names_evo_and_unknown_devices_without_profiles(self):
        self.device("1-2", "3670", "0501")
        self.device("1-6", "3670", "0999")
        self.device("1-1", "0483", "0522", "SIMAGIC Alpha", "S1")
        scan = lambda: registry.scan_usb(self.root)  # noqa: E731
        with (patch.object(wheel_probe, "select_wheel", side_effect=ValueError("none")),
              patch.object(wheel_probe, "scan_usb", scan), redirect_stdout(io.StringIO()) as out):
            self.assertEqual(wheel_probe.compatibility_report(None), 1)
        report = json.loads(out.getvalue())
        self.assertIn("Could not identify", report["error"])
        self.assertEqual([(d["kind"], d["usb_id"]) for d in report["recognized"]],
                         [("base", "3670:0501"), ("unknown", "3670:0999")])
        self.assertEqual(report["recognized"][0]["ffb_reason"], registry.EVO_FFB_REASON)


class ProfileTierChecks(check_alpha_profile.DiscoveryChecks):
    """Simulated sysfs Alpha bases from check_alpha_profile, viewed through the registry."""

    def test_profile_tiers_follow_descriptor_and_layout(self):
        cases = ((1, "Alpha Ultimate", ULTIMATE_DESCRIPTOR, "verified"),
                 (2, "Alpha Ultimate", INPUT_CHANGE, "experimental"),
                 (3, "Alpha", ULTIMATE_DESCRIPTOR, "experimental"),
                 (4, "Alpha Mini", INPUT_CHANGE, "experimental"),
                 (5, "Alpha Mini", ULTIMATE_DESCRIPTOR.replace(OUTPUT_1, b"", 1), "unavailable"))
        for number, model, descriptor, tier in cases:
            with self.subTest(model=model, tier=tier):
                _, _, event = self.wheel(number, model, descriptor)
                match = alpha_profile.select_wheel(event)
                report = match.diagnostics()
                self.assertEqual(report["ffb_tier"], tier)
                self.assertEqual(match.experimental, tier == "experimental")
                self.assertEqual(report["family"], {"Alpha": "alpha", "Alpha Mini": "alpha_mini",
                                                    "Alpha Ultimate": "alpha_ultimate"}[model])
                self.assertEqual(match.usb_serial, "private-USB-serial")
                self.assertNotIn("private-USB-serial", json.dumps(report))



# The inherited discovery checks already run in check_alpha_profile.
for _name in [name for name in vars(check_alpha_profile.DiscoveryChecks) if name.startswith("test_")]:
    setattr(ProfileTierChecks, _name, None)


class ConsentChecks(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.dict(os.environ, {"XDG_CONFIG_HOME": directory.name}))
        self.report = dict(model="Alpha", usb_id="0483:0522", usb_revision="0210",
                           descriptor_sha256="c" * 64, ffb_tier="experimental")

    def test_experimental_opt_in_is_bound_to_the_exact_descriptor(self):
        self.assertFalse(consent.experimental_ffb_enabled(self.report))
        consent.set_experimental_ffb(self.report, True)
        self.assertTrue(consent.experimental_ffb_enabled(self.report))
        for change in ({"descriptor_sha256": "d" * 64}, {"model": "Alpha Mini"}, {"usb_revision": "0211"},
                       {"ffb_tier": "verified"}, {"ffb_tier": "unavailable"}):
            with self.subTest(change=change):
                self.assertFalse(consent.experimental_ffb_enabled(dict(self.report, **change)))
        consent.set_experimental_ffb(self.report, False)
        self.assertFalse(consent.experimental_ffb_enabled(self.report))

    def test_opt_in_refused_outside_the_experimental_tier(self):
        for tier in ("verified", "unavailable"):
            with self.subTest(tier=tier), self.assertRaisesRegex(ValueError, "only for"):
                consent.set_experimental_ffb(dict(self.report, ffb_tier=tier), True)

    def test_consent_files_must_be_private(self):
        consent.set_experimental_ffb(self.report, True)
        directory = consent._directory()
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        directory.chmod(0o755)
        self.assertFalse(consent.experimental_ffb_enabled(self.report))
        directory.chmod(0o700)
        marker, = directory.iterdir()
        marker.chmod(0o644)
        self.assertFalse(consent.experimental_ffb_enabled(self.report))

    def test_settings_acknowledgements_need_a_serial(self):
        with self.assertRaisesRegex(ValueError, "serial"):
            consent.consent_key("untested-settings", {"family": "alpha", "serial": None})
        self.assertFalse(consent.has_consent("untested-settings", {"family": "alpha", "serial": None}))
        with self.assertRaisesRegex(ValueError, "Unknown consent"):
            consent.consent_key("firmware-flash", {"family": "alpha", "serial": "X"})

    def test_cli_choice_uses_the_selected_profile(self):
        profile = type("Profile", (), {"model": "Alpha", "diagnostics": lambda self: dict(self_report)})()
        self_report = self.report
        with patch.object(wheel_probe, "select_wheel", return_value=profile), redirect_stdout(io.StringIO()):
            wheel_probe.experimental_ffb_choice(None, True)
            self.assertTrue(consent.experimental_ffb_enabled(self.report))
            wheel_probe.experimental_ffb_choice(None, False)
        self.assertFalse(consent.experimental_ffb_enabled(self.report))
        self_report = dict(self.report, ffb_tier="verified", ffb_reason="Verified.")
        with (patch.object(wheel_probe, "select_wheel", return_value=profile),
              self.assertRaisesRegex(ValueError, "does not apply")):
            wheel_probe.experimental_ffb_choice(None, True)


if __name__ == "__main__":
    unittest.main()
