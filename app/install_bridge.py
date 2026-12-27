"""Set up the user-level HIDRelay launchers for a trusted, extracted bundle."""

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile

from app_updater import (
    ELF_MACHINES, LEGACY_LINKS, STABLE_LINKS, UpdateError, Updater, check_launcher, reserve_update,
)


def legacy_link_targets(updater, bin_dir):
    """Return the deprecated Simagic Bridge links that this installation takes over.

    A link is taken over only when it points into the old Simagic Bridge
    installation folder (or already at this installation). Anything else is left
    alone. The old installation folder itself is never changed.
    """
    adopted = {}
    for name, path in LEGACY_LINKS.items():
        link = bin_dir / name
        if not link.is_symlink():
            continue
        target = Path(os.path.abspath(link.parent / link.readlink()))
        if target == updater.current / path or (
                target.is_relative_to(updater.legacy_root) and not updater.legacy_root.is_symlink()):
            adopted[name] = link.readlink()
        else:
            print(f"HIDRelay: left {link} unchanged because it points to {target}.", file=sys.stderr)
    return adopted


def install_bundle(updater):
    if updater.architecture not in ELF_MACHINES:
        raise UpdateError("This Linux architecture has no supported HIDRelay package.")
    check_launcher(updater.directory, updater.architecture)
    if not all((updater.directory / path).is_file() for path in STABLE_LINKS.values()):
        raise UpdateError("The extracted bundle is missing a launcher.")
    bin_dir = updater.home / ".local/bin"
    destination = updater.versions / updater.build.version
    with reserve_update():
        if updater.root.is_symlink() or updater.versions.is_symlink():
            raise UpdateError("The managed installation folders cannot be symbolic links.")
        if os.path.lexists(updater.current) or os.path.lexists(destination):
            raise UpdateError("A managed installation already exists. Open it from ~/.local/bin/hidrelay-gui.")
        for name, path in STABLE_LINKS.items():
            link = bin_dir / name
            if os.path.lexists(link) and (not link.is_symlink() or Path(
                    os.path.abspath(link.parent / link.readlink())) != updater.current / path):
                raise UpdateError(f"An existing launcher already uses {link}.")
        legacy = {name: target for name, target in legacy_link_targets(updater, bin_dir).items()
                  if (updater.directory / LEGACY_LINKS[name]).is_file()}
        updater.versions.mkdir(parents=True, exist_ok=True)
        bin_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".install-", dir=updater.versions) as directory, \
                tempfile.TemporaryDirectory(prefix=".hidrelay-links-", dir=bin_dir) as links:
            temporary = Path(directory)
            pending = Path(links)
            bundle = temporary / "payload"
            shutil.copytree(updater.directory, bundle, ignore=shutil.ignore_patterns("__pycache__"))
            pointer = temporary / "current"
            pointer.symlink_to(Path("versions") / updater.build.version)
            targets = {**STABLE_LINKS, **{name: LEGACY_LINKS[name] for name in legacy}}
            for name, path in targets.items():
                (pending / name).symlink_to(updater.current / path)
            for name, previous in legacy.items():
                (pending / f"{name}.previous").symlink_to(previous)

            replaced = []
            installed = activated = False
            try:
                bundle.rename(destination)
                installed = True
                pointer.replace(updater.current)
                activated = True
                for name in targets:
                    (pending / name).replace(bin_dir / name)
                    replaced.append(name)
            except OSError:
                for name in reversed(replaced):
                    if name in legacy:
                        (pending / f"{name}.previous").replace(bin_dir / name)
                    else:
                        (bin_dir / name).unlink()
                if activated:
                    updater.current.unlink()
                if installed:
                    shutil.rmtree(destination)
                raise
    return sorted(legacy)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        updater = Updater(Path(__file__).resolve().parent.parent)
        adopted = install_bundle(updater)
    except (OSError, UpdateError) as error:
        raise SystemExit(f"HIDRelay: {error}") from error
    print(f"Installed HIDRelay {updater.build.version}. Open ~/.local/bin/hidrelay-gui.")
    if adopted:
        print(f"The deprecated {', '.join(adopted)} launchers now open HIDRelay "
              "for one more release. Switch Steam launch options to ~/.local/bin/hidrelay-run.")


if __name__ == "__main__":
    main()
