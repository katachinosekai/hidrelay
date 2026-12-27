"""Mask one selected physical Alpha wheel's device nodes for a game command.

Bubblewrap mounts are fixed once the game starts, and a bind mount over a
device node disappears when the kernel removes that node. A plain
``--dev-bind /dev /dev`` would therefore show the game the fresh hidraw and
USB nodes of a wheel that reconnects mid-session, letting it write raw HID
reports past the bridge's force caps. The game instead gets a new /dev in
which the raw-access trees (``hidraw*``, ``bus/usb`` and ``usb/hiddev*``) are
frozen at launch: only nodes that existed then, minus the wheel's, are bound
in, so nodes created later never appear. Every other /dev entry stays a live
bind of the host entry, so GPU, audio, shared memory and input hot-plug work
as before. A reconnected wheel's input nodes are visible again, but the
bridge re-grabs them after it verifies the wheel.
"""

import os
from pathlib import Path
import re
import stat

from alpha_profile import WheelProfile


BUBBLEWRAP = Path("/usr/bin/bwrap")
DEVICES = Path("/dev")
DEVICE_NODE = re.compile(
    r"(?:input/(?:event|js)[0-9]+|hidraw[0-9]+|bus/usb/[0-9]{3}/[0-9]{3}|usb/hiddev[0-9]+)")
# /dev trees that give raw write access to USB HID devices. They are copied
# node by node at launch so devices that appear later stay out of the game.
FROZEN_TREES = ("bus", "usb")
FROZEN_NODE = re.compile(r"hidraw[0-9]+")
# Entries that ``bwrap --dev`` creates itself.
SANDBOX_DEV = frozenset({"null", "zero", "full", "random", "urandom", "tty",
                         "fd", "stdin", "stdout", "stderr", "core", "ptmx", "pts"})


def _raise_walk_error(error: OSError) -> None:
    raise error


def _wheel_nodes(wheel: Path) -> list[Path]:
    nodes = set()
    for directory, directories, files in os.walk(wheel, onerror=_raise_walk_error):
        sysfs = Path(directory)
        if sysfs != wheel and "idVendor" in files and "idProduct" in files:
            directories.clear()
            continue
        if "uevent" not in files:
            continue
        lines = (sysfs / "uevent").read_text().splitlines()
        fields = dict(line.split("=", 1) for line in lines if "=" in line)
        name = fields.get("DEVNAME", "")
        if not DEVICE_NODE.fullmatch(name):
            continue
        node = DEVICES / name
        try:
            expected = (int(fields["MAJOR"]), int(fields["MINOR"]))
            info = node.stat()
        except (KeyError, OSError, ValueError) as error:
            raise ValueError(f"Cannot verify Alpha device node {node}") from error
        actual = (os.major(info.st_rdev), os.minor(info.st_rdev))
        if not stat.S_ISCHR(info.st_mode) or actual != expected:
            raise ValueError(f"Alpha device node changed during discovery: {node}")
        nodes.add(name)

    for prefix in ("input/event", "hidraw", "bus/usb/"):
        if not any(name.startswith(prefix) for name in nodes):
            raise ValueError(f"Cannot hide the wheel: missing Alpha {prefix} device node")
    return [DEVICES / name for name in sorted(nodes)]


def hidden_game_command(command: list[str], profile: WheelProfile) -> list[str]:
    """Wrap the command so physical wheel aliases resolve to masked device nodes."""
    if not os.access(BUBBLEWRAP, os.X_OK):
        raise ValueError(f"Hiding the wheel requires Bubblewrap at {BUBBLEWRAP}")

    try:
        wheel = profile.usb_path
        if wheel.stat().st_ino != profile.usb_inode:
            raise ValueError("The selected Alpha wheel changed during device discovery")
        nodes = _wheel_nodes(wheel)
        if wheel.stat().st_ino != profile.usb_inode:
            raise ValueError("The selected Alpha wheel changed during device discovery")
        if profile.event_path not in nodes or (
                profile.raw_path is not None and profile.raw_path not in nodes):
            raise ValueError("The selected Alpha device nodes changed during device discovery")
    except OSError as error:
        raise ValueError(f"Cannot discover the selected Alpha device nodes: {error}") from error

    try:
        sandbox = [str(BUBBLEWRAP), "--bind", "/", "/", *_device_mounts(set(nodes))]
    except OSError as error:
        raise ValueError(f"Cannot list device nodes for the game: {error}") from error
    return [*sandbox, "--", *command]


def _entry_mount(path: Path, entry: os.DirEntry) -> tuple[str, ...]:
    if entry.is_symlink():
        return ("--symlink", os.readlink(path), str(path))
    return ("--dev-bind-try", str(path), str(path))


def _frozen_tree(root: Path, hidden: set[Path]) -> list[str]:
    """Copy a /dev tree as it is now, without the hidden nodes."""
    mounts = ["--dir", str(root)]
    for directory, directories, files in os.walk(root, onerror=_raise_walk_error):
        directory = Path(directory)
        with os.scandir(directory) as entries:
            for entry in sorted(entries, key=lambda item: item.name):
                path = directory / entry.name
                if entry.is_dir(follow_symlinks=False):
                    mounts.extend(("--dir", str(path)))
                elif path not in hidden:
                    mounts.extend(_entry_mount(path, entry))
        directories.sort()
    return mounts


def _device_mounts(hidden: set[Path]) -> list[str]:
    """Build a /dev that masks the wheel now and keeps new raw nodes out later."""
    mounts = ["--dev", str(DEVICES)]
    masks = []
    with os.scandir(DEVICES) as entries:
        listing = sorted(entries, key=lambda item: item.name)
    for entry in listing:
        path = DEVICES / entry.name
        if entry.name in SANDBOX_DEV:
            continue
        if entry.name in FROZEN_TREES:
            if entry.is_dir(follow_symlinks=False):
                mounts.extend(_frozen_tree(path, hidden))
        elif FROZEN_NODE.fullmatch(entry.name):
            if path not in hidden and not entry.is_symlink():
                mounts.extend(_entry_mount(path, entry))
        else:
            mounts.extend(_entry_mount(path, entry))
    for node in sorted(hidden):
        parts = node.relative_to(DEVICES).parts
        if parts[0] not in FROZEN_TREES and not FROZEN_NODE.fullmatch(parts[0]):
            # Live trees such as input/ keep a /dev/null mask at launch.
            masks.extend(("--ro-bind", "/dev/null", str(node)))
    return [*mounts, *masks]


def masking_intact(profile: WheelProfile) -> bool:
    """False once the masked wheel is gone or replaced.

    Bubblewrap masks only the device nodes that exist at launch. After a reconnect the wheel
    gets new nodes the sandbox cannot mask, so the session must end rather than continue.
    """
    try:
        return profile.usb_path.stat().st_ino == profile.usb_inode
    except OSError:
        return False
