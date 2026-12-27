# How HIDRelay works

The bridge sits between your physical SIMAGIC wheel and the racing game.
Think of it as a translator for steering, buttons, and force feedback.

1. **You steer or press a button.** Linux sends the wheel's input events
   to the bridge through its standard input interface, called `evdev`.
2. **The game sees a steering wheel.** The bridge uses `/dev/uinput` to
   create a virtual wheel and forwards your inputs to it. The game reads
   that wheel like an ordinary controller.
3. **The game sends force feedback back.** The bridge receives the game's
   effects through the virtual wheel and sends matching commands to the
   physical wheelbase using Linux's raw USB HID interface, `hidraw`.

**Userspace** means the bridge runs as an ordinary program under your
account. It uses input interfaces that Linux already provides. That lets
it run on kernels that restrict locally built drivers, including Nobara's
EAC kernel.

## Wheelbase settings and lighting

The app reads settings over the wheelbase's USB connection. If you confirm
an edit, it saves a local backup, sends the settings change, and reads the
wheelbase again to check the result. Wheelbase settings were tested on the Alpha Ultimate
with firmware v195. Lighting was tested on a GTS Leather wheel. Before a lighting change the app
checks the rim code and the structure of the wheel's lighting profile, changes
only the fields it decodes, keeps a raw backup, and restores it if the wheel
does not confirm the change.

## System services and changes

**When you run the app.** The bridge runs as a regular process in your
desktop session. Steam can start it in the background and stops the bridge
it started when the game closes. Steam can also use a bridge you already
started from the app. The default Steam launch command uses Bubblewrap to
hide the physical wheel from that game's view so the game sees the virtual
wheel. The game's raw HID and USB device list is fixed when it starts, so a
wheel that is unplugged and reconnected during the game stays hidden from
the game's raw device access. Other controllers connected after launch work
as normal game controllers but are not available for raw HID access until
the game is restarted.

**When you install it for your account.** The optional installer stores the
app under `~/.local/share/hidrelay/` and creates the
`hidrelay-gui` and `hidrelay-run` launchers in `~/.local/bin/`.
Existing `simagic-ffb-gui` and `simagic-ffb-run` launchers from Simagic Bridge
are pointed at HIDRelay for one more release.
Presets, backups and the per-wheel lighting record are stored in your user configuration directory.
Logs are kept in your user state directory, normally `~/.local/state/`.

**When you approve package setup.** On Fedora and Nobara, the app can ask
your system's existing polkit authentication service to authorize DNF to
install missing packages. These are `python3-pyside6`, `python3-evdev`,
and `bubblewrap`.

**When you approve device access.** On Linux desktops with udev and Polkit,
the app shows which rules it needs before requesting administrator approval.
It can install them under `/etc/udev/rules.d/` and ask the existing udev
service to reload them. The rules give only the active desktop session
access to matching Alpha wheel devices and `/dev/uinput`; other local
accounts get none. An exact rule from an earlier version, which also let
every local account use the wheel's hidraw device, is offered for update. Fedora and
Nobara can also use a permissions RPM when one is available and signed with
a key the system trusts.
Follow the prompt to reconnect the wheel or restart if needed.

[Setup and device permissions](../COMMUNITY.md#set-up-requirements)
