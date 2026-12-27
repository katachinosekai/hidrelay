"""HIDRelay user folders and the one-time copy from the Simagic Bridge folders.

Older releases (named Simagic Bridge) kept settings in ``~/.config/assetto-corsa-ffb``
and logs in ``~/.local/state/assetto-corsa-ffb`` and ``~/.local/state/simagic-bridge``.
The first start of HIDRelay copies anything missing into the new folders, then
writes a marker file into each old folder. Old folders are never deleted or
changed otherwise, so an older release can still be started.
"""

import argparse
from datetime import datetime, timezone
import errno
import logging.handlers
import os
from pathlib import Path
import stat
import sys
import tempfile


APP_ID = "hidrelay"
APP_NAME = "HIDRelay"
TRADEMARK_NOTICE = ("HIDRelay is not affiliated with or endorsed by SIMAGIC. "
                    "SIMAGIC is a trademark of its owner.")
LEGACY_APP_DIR = "assetto-corsa-ffb"
LEGACY_SETUP_DIR = "simagic-bridge"
MIGRATION_MARKER = ".migrated-to-hidrelay"
# Runtime locks stay where every release looks for them; copying them would be wrong.
SKIPPED_NAMES = {MIGRATION_MARKER, "runtime"}
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3


def _xdg_home(variable, fallback):
    home = Path(os.environ.get(variable, ""))
    return home if home.is_absolute() else Path.home() / fallback


def config_home() -> Path:
    return _xdg_home("XDG_CONFIG_HOME", ".config")


def state_home() -> Path:
    return _xdg_home("XDG_STATE_HOME", ".local/state")


def config_dir() -> Path:
    return config_home() / APP_ID


def state_dir() -> Path:
    return state_home() / APP_ID


def _tighten(path: Path, mode: int, *, dir_fd=None):
    """Drop group and other access from one entry we own. Never follows symlinks."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        descriptor = os.open(path, flags, dir_fd=dir_fd)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOENT, errno.EACCES):
            return False  # A symlink, gone, or unreadable: leave it alone.
        raise
    try:
        info = os.fstat(descriptor)
        kind = stat.S_IFMT(info.st_mode)
        if kind != stat.S_IFMT(mode) or info.st_uid != os.geteuid():
            return False
        if stat.S_IMODE(info.st_mode) & 0o077:
            os.fchmod(descriptor, stat.S_IMODE(info.st_mode) & 0o700)
        return True
    finally:
        os.close(descriptor)


def private_state_dir(*, create=True) -> Path:
    """Create the state folder as 0700 and tighten it and the files in it.

    A symlinked state folder or file is skipped, never followed for chmod.
    """
    directory = state_dir()
    if create:
        old_umask = os.umask(0o077)
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        finally:
            os.umask(old_umask)
    if not _tighten(directory, stat.S_IFDIR | 0o700):
        return directory
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        for entry in os.scandir(descriptor):
            if entry.is_file(follow_symlinks=False):
                _tighten(entry.name, stat.S_IFREG | 0o600, dir_fd=descriptor)
    finally:
        os.close(descriptor)
    return directory


def open_private_log(path: Path, mode="a"):
    """Open a log for appending as 0600, refusing a symlink at the final path."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(path, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "Log file is not a regular file", str(path))
        if stat.S_IMODE(info.st_mode) & 0o077 and info.st_uid == os.geteuid():
            os.fchmod(descriptor, stat.S_IMODE(info.st_mode) & 0o600)
        return os.fdopen(descriptor, mode, encoding="utf-8")
    except BaseException:
        os.close(descriptor)
        raise


class PrivateLogHandler(logging.handlers.RotatingFileHandler):
    """A size-capped log (5 MiB, 3 backups) kept private to the user."""

    def __init__(self, path, max_bytes=LOG_MAX_BYTES, backups=LOG_BACKUPS):
        super().__init__(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")

    def _open(self):
        return open_private_log(Path(self.baseFilename))


def legacy_pairs():
    """Return (old, new) folder pairs in the order they are copied."""
    return (
        (config_home() / LEGACY_APP_DIR, config_dir()),
        (state_home() / LEGACY_APP_DIR, state_dir()),
        (state_home() / LEGACY_SETUP_DIR, state_dir()),
    )


def _copy_file(source: Path, destination: Path):
    """Publish a complete copy without replacing anything already at the destination."""
    descriptor, pending = tempfile.mkstemp(prefix=".hidrelay-migrate-", dir=destination.parent)
    os.close(descriptor)
    pending = Path(pending)
    try:
        if source.is_symlink():
            pending.unlink()
            pending.symlink_to(source.readlink())
        else:
            with source.open("rb") as reader, pending.open("wb") as writer:
                while chunk := reader.read(1024 * 1024):
                    writer.write(chunk)
                writer.flush()
                os.fsync(writer.fileno())
            os.utime(pending, ns=(source.stat().st_atime_ns, source.stat().st_mtime_ns))
            pending.chmod(stat.S_IMODE(source.stat().st_mode))
        os.link(pending, destination, follow_symlinks=False)
    finally:
        pending.unlink(missing_ok=True)


def _copy_tree(old: Path, new: Path, actions, dry_run):
    created = set()
    for directory, subdirectories, files in os.walk(old, followlinks=False):
        source_dir = Path(directory)
        relative = source_dir.relative_to(old)
        if relative == Path("."):
            subdirectories[:] = [name for name in subdirectories if name not in SKIPPED_NAMES]
            files = [name for name in files if name not in SKIPPED_NAMES]
        target_dir = new / relative
        if not os.path.lexists(target_dir):
            actions.append(("mkdir", target_dir))
            created.add(target_dir)
            if not dry_run:
                target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                target_dir.chmod(stat.S_IMODE(source_dir.stat().st_mode))
        elif target_dir.is_symlink() or not target_dir.is_dir():
            actions.append(("skip-conflict", target_dir))
            subdirectories[:] = []
            continue
        # Symbolic links to directories appear in subdirectories; treat them as files.
        linked = [name for name in subdirectories if (source_dir / name).is_symlink()]
        subdirectories[:] = [name for name in subdirectories if name not in linked]
        for name in sorted([*files, *linked]):
            source = source_dir / name
            target = target_dir / name
            mode = source.lstat().st_mode
            if not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                actions.append(("skip-special", source))
            elif os.path.lexists(target):
                actions.append(("keep-existing", target))
            else:
                actions.append(("copy", target))
                if not dry_run:
                    try:
                        _copy_file(source, target)
                    except FileExistsError:
                        actions[-1] = ("keep-existing", target)


def migrate_legacy_dirs(*, dry_run=False):
    """Copy old Simagic Bridge folders into the HIDRelay folders once.

    Returns a list of (action, path) tuples describing what was (or, for a dry
    run, would be) done.
    """
    actions = []
    for old, new in legacy_pairs():
        if old.is_symlink() or not old.is_dir():
            continue
        marker = old / MIGRATION_MARKER
        if os.path.lexists(marker):
            actions.append(("already-migrated", old))
            continue
        _copy_tree(old, new, actions, dry_run)
        actions.append(("mark", marker))
        if not dry_run:
            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            text = (f"Copied to {new} by {APP_NAME} on {stamp}.\n"
                    f"{APP_NAME} now uses that folder. This folder was kept unchanged for older\n"
                    "Simagic Bridge releases and can be removed once you no longer need them.\n")
            descriptor, pending = tempfile.mkstemp(prefix=".hidrelay-marker-", dir=old)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as writer:
                    writer.write(text)
                os.link(pending, marker)
            except FileExistsError:
                pass
            finally:
                Path(pending).unlink(missing_ok=True)
    return actions


def migrate_quietly():
    """Run the migration at startup; report problems without blocking the app."""
    try:
        return migrate_legacy_dirs()
    except OSError as error:
        print(f"{APP_NAME}: could not copy settings from the Simagic Bridge folders: {error}",
              file=sys.stderr)
        return []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="show what would be copied")
    parser.add_argument("--quiet", action="store_true", help="print only errors")
    parser.add_argument("--private-state", action="store_true",
                        help="also create the state folder as 0700 and make its files private")
    args = parser.parse_args(argv)
    if args.quiet:
        migrate_quietly()
        if args.private_state:
            try:
                private_state_dir()
            except OSError as error:
                print(f"{APP_NAME}: could not make the state folder private: {error}", file=sys.stderr)
        return 0
    try:
        actions = migrate_legacy_dirs(dry_run=args.dry_run)
    except OSError as error:
        raise SystemExit(f"{APP_NAME}: {error}") from error
    for action, path in actions:
        print(f"{action}\t{path}")
    if args.private_state and not args.dry_run:
        try:
            private_state_dir()
        except OSError as error:
            raise SystemExit(f"{APP_NAME}: {error}") from error
    return 0


if __name__ == "__main__":
    sys.exit(main())
