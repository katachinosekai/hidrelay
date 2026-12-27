"""Exercise manual GitHub updates without a network or the real user installation."""

from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
from struct import pack
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from PySide6.QtWidgets import QApplication, QMessageBox

from app_updater import (
    EXECUTABLES, GitHubRedirects, LAUNCHER, LEGACY_LINKS, RELEASE_KEY, REQUIRED_FILES, STABLE_LINKS, Build,
    Release, UpdateError, Updater, asset_url, canonical_repository, reserve_update,
)
from install_bridge import install_bundle
from update_widget import UpdateWidget


REPOSITORY = "example/bridge"
BUILD = Build("1.2.3", REPOSITORY)
TARGET = "1.10.0"
ARCHITECTURE = "x86_64"
ELF = pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01", 3, 62, 1, 0, 64, 0, 0,
           64, 56, 1, 0, 0, 0) + bytes(56)
VERSION_URL = asset_url(REPOSITORY, TARGET, ARCHITECTURE)


def manifest(version, repository=REPOSITORY):
    return json.dumps({"version": version, "github_repo": repository}).encode()


def create_archive(extra=None, payload_version=TARGET, launcher=ELF, exclude=(), repository=REPOSITORY,
                   files=None):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for name in (".", "./app"):
            directory = tarfile.TarInfo(name)
            directory.type = tarfile.DIRTYPE
            archive.addfile(directory)
        for name in sorted(REQUIRED_FILES.difference(exclude)):
            info = tarfile.TarInfo(f"./{name}")
            content = {
                LAUNCHER: launcher, "app/release.json": manifest(payload_version, repository),
            }.get(name, b"mock packaged file\n")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        for name, content in (files or {}).items():
            info = tarfile.TarInfo(f"./{name}")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        if extra is not None:
            archive.addfile(extra, io.BytesIO())
    return data.getvalue()


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        (self.home / "runtime").mkdir(mode=0o700)
        environment = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.home / "runtime")})
        environment.start()
        self.addCleanup(environment.stop)
        self.root = self.home / ".local/share/hidrelay"
        self.versions = self.root / "versions"
        self.baseline = self.versions / BUILD.version
        self.baseline.mkdir(parents=True)
        for name in EXECUTABLES:
            entry = self.baseline / name
            entry.parent.mkdir(exist_ok=True)
            entry.write_bytes(b"installed baseline")
        (self.baseline / "app/release.json").write_bytes(manifest(BUILD.version))
        (self.root / "current").symlink_to(f"versions/{BUILD.version}")
        self.bin = self.home / ".local/bin"
        self.bin.mkdir()
        for name, target in STABLE_LINKS.items():
            (self.bin / name).symlink_to(self.root / "current" / target)

        self.signature = None
        self.set_archive(create_archive())
        self.calls = []
        self.updater = Updater(self.baseline, home=self.home, architecture=ARCHITECTURE,
                               transport=self.transport)

    def set_archive(self, archive):
        self.archive = archive
        digest = hashlib.sha256(archive).hexdigest()
        self.release = Release(TARGET, VERSION_URL, len(archive), digest)
        self.metadata = {
            "tag_name": f"v{TARGET}", "draft": False, "prerelease": False,
            "assets": [{"name": VERSION_URL.rsplit("/", 1)[1], "size": len(archive),
                        "state": "uploaded", "browser_download_url": VERSION_URL,
                        "digest": f"sha256:{digest}"}],
        }

    @contextmanager
    def transport(self, url, *, asset):
        self.calls.append((url, asset))
        if url.endswith(".sig"):
            if self.signature is None:
                raise UpdateError("GitHub returned HTTP 404.")
            with io.BytesIO(self.signature) as response:
                yield response
            return
        with io.BytesIO(self.archive if asset else json.dumps(self.metadata).encode()) as response:
            yield response

    def assert_baseline_active(self):
        self.assertEqual((self.root / "current").readlink(), Path(f"versions/{BUILD.version}"))
        self.assertEqual((self.bin / "hidrelay-run").read_bytes(), b"installed baseline")
        self.assertFalse((self.versions / TARGET).exists())
        self.assertEqual(list(self.versions.iterdir()), [self.baseline])

    def test_check_is_metadata_only_and_install_switches_both_links(self):
        self.assertEqual(self.calls, [])
        self.assertEqual(self.updater.check(), self.release)
        self.assertEqual(self.calls, [(f"https://api.github.com/repos/{REPOSITORY}/releases/latest", False)])
        self.assert_baseline_active()
        self.updater.install(self.release)
        self.assertEqual(self.calls[-1], (VERSION_URL, True))
        self.assertFalse(self.updater.managed())
        self.assertEqual((self.baseline / LAUNCHER).read_bytes(), b"installed baseline")
        for name, target in STABLE_LINKS.items():
            self.assertEqual((self.bin / name).resolve(), self.versions / TARGET / target)
            self.assertTrue(os.access(self.bin / name, os.X_OK))

    def test_optional_first_install_script_is_executable(self):
        self.set_archive(create_archive(extra=tarfile.TarInfo("install.sh")))
        self.updater.install(self.release)
        self.assertTrue(os.access(self.versions / TARGET / "install.sh", os.X_OK))

    def test_same_and_older_release_do_not_use_assets(self):
        self.metadata["assets"] = []
        for version in (BUILD.version, "1.0.9"):
            self.metadata["tag_name"] = f"v{version}"
            self.assertIsNone(self.updater.check())

    def test_bad_release_metadata(self):
        for field, value in (
            ("size", True), ("size", 1 << 40), ("browser_download_url", "https://elsewhere.test/update"),
            ("digest", None), ("digest", "sha256:bad"), ("name", "wrong-architecture.tar.gz"),
        ):
            with self.subTest(field=field, value=value):
                self.set_archive(create_archive())
                self.metadata["assets"][0][field] = value
                with self.assertRaises(UpdateError):
                    self.updater.check()
        self.metadata["tag_name"] = "v1.2.4-rc1"
        with self.assertRaisesRegex(UpdateError, "MAJOR.MINOR.PATCH"):
            self.updater.check()

    def test_disabled_or_unmanaged_cannot_install(self):
        (self.bin / "hidrelay-run").unlink()
        with self.assertRaisesRegex(UpdateError, "managed installation"):
            self.updater.install(self.release)
        self.assertEqual(self.calls, [])
        (self.baseline / "app/release.json").write_bytes(manifest(BUILD.version, ""))
        disabled = Updater(self.baseline, home=self.home, transport=self.transport)
        with self.assertRaisesRegex(UpdateError, "configured"):
            disabled.check()
        self.assertEqual(self.calls, [])

    def test_invalid_archive_does_not_activate(self):
        linked = tarfile.TarInfo("app/redirect.py")
        linked.type = tarfile.SYMTYPE
        linked.linkname = "/home/other-user/file"
        hardlink = tarfile.TarInfo("app/hardlinked.py")
        hardlink.type = tarfile.LNKTYPE
        hardlink.linkname = "app/release.json"
        repeated_directory = tarfile.TarInfo("app")
        repeated_directory.type = tarfile.DIRTYPE
        for archive in (
            create_archive(extra=tarfile.TarInfo("../outside")),
            create_archive(extra=tarfile.TarInfo("/app/bad.py")),
            create_archive(extra=tarfile.TarInfo("app/release.json")),
            create_archive(extra=linked), create_archive(extra=hardlink),
            create_archive(extra=repeated_directory),
            create_archive(payload_version="2.0.0"), create_archive(launcher=b"not the launcher"),
            create_archive(launcher=ELF[:64]),
            create_archive(exclude={"app/hidrelay-run"}),
            gzip.compress(gzip.decompress(create_archive()) + b"trailing content"),
        ):
            self.set_archive(archive)
            with self.assertRaises(UpdateError):
                self.updater.install(self.release)
            self.assert_baseline_active()

    def test_invalid_release_descriptor_is_rejected_before_download(self):
        for release in (replace(self.release, size=True), replace(self.release, sha256="invalid")):
            with self.subTest(release=release), self.assertRaises(UpdateError):
                self.updater.install(release)
        self.assertFalse(self.calls)

    def test_checksum_mismatch_does_not_activate(self):
        self.archive = bytes(len(self.archive))
        with self.assertRaisesRegex(UpdateError, "SHA-256"):
            self.updater.install(self.release)
        self.assert_baseline_active()

    def test_install_rechecks_bridge_lock_after_download(self):
        @contextmanager
        def busy_bridge_during_activation(url, *, asset):
            with self.transport(url, asset=asset) as response:
                yield response
            lock = reserve_update()
            lock.__enter__()
            self.addCleanup(lock.__exit__, None, None, None)

        self.updater.transport = busy_bridge_during_activation
        with self.assertRaisesRegex(UpdateError, "Stop the running bridge"):
            self.updater.install(self.release)
        self.assert_baseline_active()

    def test_install_rejects_unverifiable_runtime_before_download(self):
        with (
            patch("app_updater.reserve_bridge_lock", side_effect=OSError("runtime verification failed")),
            self.assertRaisesRegex(UpdateError, "runtime lock could not be verified"),
        ):
            self.updater.install(self.release)
        self.assertFalse(self.calls)
        self.assert_baseline_active()

    def test_failed_switch_rolls_back_new_release(self):
        with patch.object(Path, "replace", side_effect=PermissionError("simulated failure")):
            with self.assertRaisesRegex(UpdateError, "previous version is still active"):
                self.updater.install(self.release)
        self.assert_baseline_active()
        self.updater.install(self.release)
        self.assertEqual((self.root / "current").readlink(), Path(f"versions/{TARGET}"))

    def test_redirect_only_to_https_asset_origin(self):
        redirect = GitHubRedirects(asset=True)
        request = Request(VERSION_URL)
        for url in (
            "http://release-assets.githubusercontent.com/update",
            "https://release-assets.githubusercontent.com.example.com/update",
            "https://other-host@release-assets.githubusercontent.com/update",
            "https://api.github.com/repos/other/repository",
            "https://github.com/example/bridge/releases/download/v1.10.0/hidrelay-linux-x86_64.tar.gz.asc",
        ):
            with self.subTest(url=url), self.assertRaises(UpdateError):
                redirect.redirect_request(request, None, 302, "Found", {}, url)
        known = "https://release-assets.githubusercontent.com/update?signature=test"
        self.assertEqual(redirect.redirect_request(request, None, 302, "Found", {}, known).full_url, known)

        signature = GitHubRedirects(asset=True, repositories={REPOSITORY})
        moved = VERSION_URL.replace(REPOSITORY, REPOSITORY.upper()) + ".sig"
        self.assertEqual(signature.redirect_request(Request(VERSION_URL + ".sig"), None, 301, "Moved", {},
                                                    moved).full_url, moved)


@unittest.skipUnless(shutil.which("ssh-keygen", path="/usr/bin:/bin"), "ssh-keygen is not installed")
class SignedReleaseTest(unittest.TestCase):
    """Bundles that pin app/release_key.pub only install correctly signed archives."""

    def setUp(self):
        self.harness = UpdaterTest("test_check_is_metadata_only_and_install_switches_both_links")
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        keys = TemporaryDirectory()
        self.addCleanup(keys.cleanup)
        self.keys = Path(keys.name)
        self.key = self.generate("release")
        self.public = (self.keys / "release.pub").read_bytes()
        (self.harness.baseline / RELEASE_KEY).write_bytes(self.public)
        self.publish(create_archive(files={RELEASE_KEY: self.public}))

    def generate(self, name):
        key = self.keys / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(key)],
                       check=True, stdin=subprocess.DEVNULL)
        return key

    def sign(self, archive, key=None, namespace="hidrelay-release"):
        path = self.keys / "release.tar.gz"
        path.write_bytes(archive)
        Path(f"{path}.sig").unlink(missing_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(key or self.key), "-n", namespace, str(path)],
                       check=True, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return Path(f"{path}.sig").read_bytes()

    def publish(self, archive, **signing):
        self.harness.set_archive(archive)
        self.harness.signature = self.sign(archive, **signing)

    def assert_refused(self, message):
        with self.assertRaisesRegex(UpdateError, message):
            self.harness.updater.install(self.harness.release)
        self.harness.assert_baseline_active()

    def test_good_signature_installs(self):
        self.harness.updater.install(self.harness.release)
        self.assertEqual(self.harness.calls[-1], (VERSION_URL + ".sig", True))
        self.assertEqual((self.harness.versions / TARGET / RELEASE_KEY).read_bytes(), self.public)
        self.assertEqual((self.harness.root / "current").readlink(), Path(f"versions/{TARGET}"))

    def test_missing_signature_refuses(self):
        self.harness.signature = None
        self.assert_refused("release signature")

    def test_oversized_or_garbage_signature_refuses(self):
        for signature in (b"x" * (17 * 1024), b"not a signature\n"):
            with self.subTest(size=len(signature)):
                self.harness.signature = signature
                self.assert_refused("signature")

    def test_tampered_archive_refuses(self):
        signature = self.harness.signature
        self.harness.set_archive(create_archive(files={RELEASE_KEY: self.public, "app/extra.py": b"evil\n"}))
        self.harness.signature = signature
        self.assert_refused("does not match the HIDRelay release key")

    def test_wrong_key_refuses(self):
        self.publish(self.harness.archive, key=self.generate("other"))
        self.assert_refused("does not match the HIDRelay release key")

    def test_wrong_namespace_refuses(self):
        self.publish(self.harness.archive, namespace="file")
        self.assert_refused("does not match the HIDRelay release key")

    def test_signed_release_must_keep_a_pinned_key(self):
        self.publish(create_archive())
        self.assert_refused("does not pin a release key")

    def test_missing_ssh_keygen_refuses_before_download(self):
        with patch("app_updater.shutil.which", return_value=None):
            self.assert_refused("ssh-keygen was not found")
        self.assertEqual(self.harness.calls, [])

    def test_invalid_pinned_key_refuses(self):
        (self.harness.baseline / RELEASE_KEY).write_bytes(b"ssh-rsa AAAA test\n")
        self.assert_refused("ssh-ed25519")
        self.assertEqual(self.harness.calls, [])

    def test_unpinned_build_keeps_digest_only_updates(self):
        (self.harness.baseline / RELEASE_KEY).unlink()
        self.harness.signature = None
        self.harness.updater.install(self.harness.release)
        self.assertNotIn((VERSION_URL + ".sig", True), self.harness.calls)
        self.assertEqual((self.harness.root / "current").readlink(), Path(f"versions/{TARGET}"))


class RenamedRepositoryTest(unittest.TestCase):
    """Builds that name katachinosekai/simagic-bridge keep updating after the rename."""

    OLD = "katachinosekai/simagic-bridge"
    NEW = "katachinosekai/hidrelay"

    def setUp(self):
        self.harness = UpdaterTest("test_check_is_metadata_only_and_install_switches_both_links")
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)
        (self.harness.baseline / "app/release.json").write_bytes(manifest(BUILD.version, self.OLD))
        self.updater = Updater(self.harness.baseline, home=self.harness.home, architecture=ARCHITECTURE,
                               transport=self.harness.transport)

    def publish(self, repository, prefix, manifest_repository):
        archive = create_archive(repository=manifest_repository)
        url = asset_url(repository, TARGET, ARCHITECTURE, prefix)
        self.harness.set_archive(archive)
        self.harness.metadata["assets"][0].update(name=url.rsplit("/", 1)[1], browser_download_url=url)
        return url

    def test_canonical_repository(self):
        self.assertEqual(canonical_repository(self.OLD), self.NEW)
        self.assertEqual(canonical_repository("KataChinoSekai/Simagic-Bridge"), self.NEW)
        self.assertEqual(canonical_repository(self.NEW), self.NEW)
        self.assertEqual(canonical_repository("example/bridge"), "example/bridge")

    def test_old_slug_checks_new_repository_and_installs_either_asset_name(self):
        for repository, prefix, manifest_repository in (
            (self.NEW, "hidrelay", self.NEW),
            (self.NEW, "simagic-bridge", self.OLD),
            (self.OLD, "simagic-bridge", self.OLD),
            (self.OLD, "hidrelay", self.NEW),
        ):
            with self.subTest(repository=repository, prefix=prefix):
                url = self.publish(repository, prefix, manifest_repository)
                release = self.updater.check()
                self.assertEqual(release.url, url)
                self.assertEqual(self.harness.calls[-1],
                                 (f"https://api.github.com/repos/{self.NEW}/releases/latest", False))
        self.updater.install(release)
        self.assertEqual(self.harness.calls[-1], (url, True))
        self.assertEqual((self.harness.root / "current").readlink(), Path(f"versions/{TARGET}"))

    def test_new_asset_name_is_preferred(self):
        url = self.publish(self.NEW, "hidrelay", self.NEW)
        legacy = asset_url(self.NEW, TARGET, ARCHITECTURE, "simagic-bridge")
        self.harness.metadata["assets"].append(dict(self.harness.metadata["assets"][0], name=legacy.rsplit("/", 1)[1],
                                                    browser_download_url=legacy))
        self.assertEqual(self.updater.check().url, url)

    def test_unrelated_repository_or_manifest_is_rejected(self):
        self.publish("someone/hidrelay", "hidrelay", self.NEW)
        with self.assertRaises(UpdateError):
            self.updater.check()
        self.publish(self.NEW, "hidrelay", "someone/hidrelay")
        release = self.updater.check()
        with self.assertRaisesRegex(UpdateError, "manifest does not match"):
            self.updater.install(release)
        with self.assertRaisesRegex(UpdateError, "cannot update"):
            self.updater.install(replace(release, url=asset_url("someone/hidrelay", TARGET, ARCHITECTURE)))

    def test_rename_redirects(self):
        api = GitHubRedirects(asset=False)
        request = Request(f"https://api.github.com/repos/{self.OLD}/releases/latest")
        moved = "https://api.github.com/repositories/123456/releases/latest"
        self.assertEqual(api.redirect_request(request, None, 301, "Moved", {}, moved).full_url, moved)
        for url in ("https://api.github.com/repositories/123456/releases", "https://example.com/repositories/1/releases/latest",
                    "http://api.github.com/repositories/123456/releases/latest"):
            with self.subTest(url=url), self.assertRaises(UpdateError):
                api.redirect_request(request, None, 301, "Moved", {}, url)
        asset = GitHubRedirects(asset=True, repositories={self.OLD, self.NEW})
        moved = asset_url(self.NEW, TARGET, ARCHITECTURE, "simagic-bridge")
        request = Request(asset_url(self.OLD, TARGET, ARCHITECTURE, "simagic-bridge"))
        self.assertEqual(asset.redirect_request(request, None, 301, "Moved", {}, moved).full_url, moved)
        with self.assertRaises(UpdateError):
            asset.redirect_request(request, None, 301, "Moved", {},
                                   asset_url("someone/else", TARGET, ARCHITECTURE))


class InstallBundleTest(unittest.TestCase):
    """install.sh moves an existing Simagic Bridge install without touching its folder."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        (self.home / "runtime").mkdir(mode=0o700)
        environment = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.home / "runtime")})
        environment.start()
        self.addCleanup(environment.stop)
        self.bundle = self.home / "Downloads/hidrelay"
        for name in REQUIRED_FILES:
            entry = self.bundle / name
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_bytes({LAUNCHER: ELF, "app/release.json": manifest(TARGET)}.get(name, b"bundle\n"))
        self.legacy = self.home / ".local/share/assetto-corsa-ffb"
        for name in ("Simagic Bridge", "app/simagic-ffb-run", "app/assetto-corsa-ffb"):
            entry = self.legacy / "versions/0.2.19" / name
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_bytes(b"legacy\n")
        (self.legacy / "current").symlink_to("versions/0.2.19")
        self.bin = self.home / ".local/bin"
        self.bin.mkdir(parents=True)
        (self.bin / "simagic-ffb-gui").symlink_to(self.legacy / "current/Simagic Bridge")
        (self.bin / "simagic-ffb-run").symlink_to(self.legacy / "current/app/simagic-ffb-run")
        (self.bin / "simagic-ffb").symlink_to(self.legacy / "versions/0.2.19/app/assetto-corsa-ffb")

    def tree(self, root):
        return sorted((str(path.relative_to(root)), os.readlink(path) if path.is_symlink() else None)
                      for path in root.rglob("*"))

    def test_existing_launchers_follow_new_install_and_legacy_folder_is_kept(self):
        before = self.tree(self.legacy)
        updater = Updater(self.bundle, home=self.home, architecture=ARCHITECTURE)
        self.assertEqual(install_bundle(updater), ["simagic-ffb-gui", "simagic-ffb-run"])
        installed = Updater(self.home / ".local/share/hidrelay/versions" / TARGET, home=self.home,
                            architecture=ARCHITECTURE)
        self.assertTrue(installed.managed())
        current = self.home / ".local/share/hidrelay/current"
        for name, target in {**STABLE_LINKS, **LEGACY_LINKS}.items():
            self.assertEqual((self.bin / name).readlink(), current / target)
            self.assertTrue((self.bin / name).is_file())
        self.assertEqual((self.bin / "simagic-ffb").readlink(),
                         self.legacy / "versions/0.2.19/app/assetto-corsa-ffb")
        self.assertEqual(self.tree(self.legacy), before)

    def test_unrelated_legacy_link_is_left_alone(self):
        (self.bin / "simagic-ffb-run").unlink()
        (self.bin / "simagic-ffb-run").symlink_to("/opt/elsewhere/simagic-ffb-run")
        updater = Updater(self.bundle, home=self.home, architecture=ARCHITECTURE)
        with redirect_stderr(io.StringIO()) as output:
            self.assertEqual(install_bundle(updater), ["simagic-ffb-gui"])
        self.assertIn("left", output.getvalue())
        self.assertEqual((self.bin / "simagic-ffb-run").readlink(), Path("/opt/elsewhere/simagic-ffb-run"))

    def test_fresh_install_creates_only_new_launchers(self):
        for name in ("simagic-ffb-gui", "simagic-ffb-run"):
            (self.bin / name).unlink()
        updater = Updater(self.bundle, home=self.home, architecture=ARCHITECTURE)
        self.assertEqual(install_bundle(updater), [])
        self.assertTrue((self.bin / "hidrelay-run").is_file())
        self.assertFalse(os.path.lexists(self.bin / "simagic-ffb-run"))


class UpdateWidgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def finish_operation(self, widget):
        deadline = time.monotonic() + 3
        while widget.busy and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertFalse(widget.busy)

    def test_check_and_confirmation_are_required(self):
        with patch("update_widget.Updater") as updater:
            api = updater.return_value
            api.managed.return_value = True
            api.build = BUILD
            api.check.return_value = Release(TARGET, VERSION_URL, 100, "0" * 64)
            widget = UpdateWidget()
            widget.show()
            changes = []
            widget.busy_changed.connect(changes.append)
            self.assertFalse(widget.update_button.isEnabled())
            api.check.assert_not_called()
            api.install.assert_not_called()

            widget.check_button.click()
            self.finish_operation(widget)
            api.check.assert_called_once()
            self.assertTrue(widget.update_button.isEnabled())
            api.install.assert_not_called()

            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
                widget.update_button.click()
            api.install.assert_not_called()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                widget.update_button.click()
            self.finish_operation(widget)
            api.install.assert_called_once_with(api.check.return_value)
            self.assertIn("Restart HIDRelay", widget.status_label.text())
            self.assertEqual(changes, [True, False, True, False])
            widget.close()


if __name__ == "__main__":
    unittest.main()
