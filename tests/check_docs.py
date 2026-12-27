"""Check the support sections and relative links in the public guides."""

from pathlib import Path
import re
import unittest

from device_registry import BASES, RIMS


ROOT = Path(__file__).resolve().parents[1]
GUIDES = (ROOT / "README.md", ROOT / "COMMUNITY.md")
LINK = re.compile(r"\]\(([^)\s]+)\)")


def anchor(heading):
    """GitHub's heading anchor: lowercase, punctuation dropped, spaces to hyphens."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def anchors(path):
    return {anchor(line.lstrip("#")) for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("#")}


def section(path, title):
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1) if match else None


class SupportDocsTest(unittest.TestCase):
    def test_guides_have_wheelbase_and_wheel_support_sections(self):
        alpha = [base.name for base in BASES if base.protocol == "alpha"]
        evo = [base.name for base in BASES if base.protocol == "evo"]
        for guide in GUIDES:
            with self.subTest(guide=guide.name):
                bases = section(guide, "Wheelbase support")
                rims = section(guide, "Wheel support")
                self.assertIsNotNone(bases)
                self.assertIsNotNone(rims)
                self.assertIn("**Alpha series**", bases)
                self.assertIn("physically tested on the Alpha Ultimate", bases)
                self.assertIn('"not physically tested" warning', bases)
                for name in alpha + evo:
                    self.assertIn(name, bases)
                self.assertRegex(bases, r"no\s+force feedback")
                for rim in RIMS:
                    self.assertRegex(rims, rf"\*\*[^*]*\b{re.escape(rim.name)}\b[^*]*\*\*")
                self.assertIn("tested on a real GTS", rims)
                self.assertIn("FX logo lighting needs a capture", rims)
                self.assertIn("set on the rim itself", rims)
                for word in ("SimPro", "Simagic Bridge", "tier"):
                    self.assertNotIn(word, bases + rims)

    def test_relative_links_and_anchors_resolve(self):
        for guide in GUIDES + (ROOT / "docs/telemetry-input.md",):
            for target in LINK.findall(guide.read_text(encoding="utf-8")):
                if re.match(r"[a-z]+:", target):
                    continue
                with self.subTest(guide=guide.name, target=target):
                    path, _, fragment = target.partition("#")
                    linked = (guide.parent / path).resolve() if path else guide
                    self.assertTrue(linked.exists(), target)
                    if fragment and linked.suffix == ".md":
                        self.assertIn(fragment, anchors(linked))

    def test_custom_telemetry_guide_is_linked_and_documents_the_packet(self):
        for guide in GUIDES:
            self.assertIn("](docs/telemetry-input.md)", guide.read_text(encoding="utf-8"))
        text = (ROOT / "docs/telemetry-input.md").read_text(encoding="utf-8")
        for needle in ("20800", "127.0.0.1", "512 bytes", '"v": 1', "--gts-rpm custom", "byte 16", "byte 44"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
