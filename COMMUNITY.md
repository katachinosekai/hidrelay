# HIDRelay community guide

This guide covers [HIDRelay 0.3.0](https://github.com/katachinosekai/hidrelay/releases/tag/v0.3.0)
(formerly Simagic Bridge) for Linux x86-64. The bridge detects original
SIMAGIC Alpha, Alpha Mini, and Alpha Ultimate wheelbases in normal USB mode.
Force feedback was verified on the Alpha Ultimate. A matching USB output
layout is required for full force feedback.

## Set up requirements

Connect your wheelbase, extract the Linux archive, and open **HIDRelay**
from a bundle you trust. Keep the `app/` folder beside the executable. You
can run the extracted app directly. For stable launcher paths and in-app
installation of future updates, run `./install.sh` from the extracted
folder, then open `~/.local/bin/hidrelay-gui`.

On launch, HIDRelay checks for PySide6, Python evdev, Bubblewrap, and device
access. On Fedora and Nobara, **Install requirements** lists the missing
packages and asks for administrator approval to install them through DNF
from the distribution's configured repositories. On other distributions,
install missing runtime dependencies using your distribution's package
manager. HIDRelay shows the path to its setup log after an installation
attempt.

### Allow device access

**HIDRelay installs missing udev rules after administrator approval.** It
checks wheel access and virtual input access separately. **Set up device
access** lists the rules you need before requesting authorization through
Polkit. If both are missing, it installs both.

- `72-simagic-bridge-alpha.rules` gives the user of the active local desktop
  session access to the input and `hidraw` devices of supported Alpha
  wheelbases through udev `uaccess`. Other local accounts, services, and
  containers get no access.
- `72-simagic-bridge-uinput.rules` does the same for `/dev/uinput`, which
  is used to create the virtual wheel.

The portable installer puts the rules in `/etc/udev/rules.d/`, preserves
existing custom rules, and reloads udev. It works on Linux desktops with
udev and Polkit, including Debian, Ubuntu, Linux Mint, Arch, CachyOS,
Manjaro, and openSUSE. On Bazzite, run HIDRelay on the host desktop so it
can configure the host's udev. On Fedora or Nobara, **Install device
permissions** installs both rules under `/usr/lib/udev/rules.d/` through
DNF with signature checks on, so the RPM is accepted only when signed with
a key the system already trusts.

Versions before 0.3.0 also let every local account use the wheel's
`hidraw` device (`MODE="0666"`). When HIDRelay finds that exact older rule,
setup offers to replace it with the session-only rule. A rule you edited
yourself is left alone.

Reconnect the wheel after installing its rule. Restart the computer if the
`/dev/uinput` rule was added. Reopen HIDRelay to recheck access. The app and
Steam wrapper run under your account.

To remove locally installed rules, remove the `72-simagic-bridge-*.rules`
files from `/etc/udev/rules.d/` and reload udev. To remove the RPM-installed
rules, use `sudo dnf remove simagic-bridge-device-permissions`. Reconnect the
wheel or restart to refresh permissions.

Without the root-owned helper described below or the RPM, the approval
prompt runs a short check, shown in full on the command line, that runs the
bundled `app/setup_admin.py` only if its SHA-256 matches the value built into
this release. The prompt shows that value. The app folder belongs to your
account, so on a shared computer an administrator should compare the value
with `sha256sum app/setup_admin.py` from a trusted copy of the release, or
install the helper instead.

### Manual device access setup

Use the setup helper if the desktop approval prompt is unavailable.
An administrator can copy `app/setup_admin.py` from the verified release
into an administrator-controlled directory. Run these commands there as root.

~~~sh
install -d -o root -g root -m 0755 /usr/local/libexec
install -o root -g root -m 0644 app/setup_admin.py /usr/local/libexec/simagic-bridge-setup.py
/usr/bin/python3 -I -S /usr/local/libexec/simagic-bridge-setup.py permissions wheel uinput
~~~

Pass only `wheel` or `uinput` if you need one rule. App updates leave this
helper in place. Follow the output to apply the permissions.

### Systems without logind

The rules rely on systemd-logind or elogind to grant access to the active
desktop session. Without it, an administrator can use a dedicated group
instead. Create the group and add your account:

```sh
groupadd --system hidrelay
usermod -aG hidrelay "$USER"
```

Then write your own rules in `/etc/udev/rules.d/72-simagic-bridge-alpha.rules`
and `72-simagic-bridge-uinput.rules`, replacing `TAG+="uaccess"` on each line
of HIDRelay's rules with `GROUP="hidrelay", MODE="0660"`. Reload udev, log
in again, and reconnect the wheel. Every member of the group can send raw
reports to the wheel, so add only accounts you trust.

## Share your wheelbase info

1. Open **HIDRelay** with the wheelbase connected. HIDRelay checks the
   model, USB layout, and device access at startup and when you reconnect.
   **Check wheel** repeats the check without sending motor commands.
2. Use **Copy compatibility report** and paste the result into a
   [GitHub issue](https://github.com/katachinosekai/hidrelay/issues/new).
   The report includes the model, USB revision, and descriptor hash.

## Steam launch options

**Run from the GUI** starts and stops the bridge in the app.
**Steam launch options** generates a command that runs the bridge in the
background when Steam launches the game. Click **Copy** and paste it into
the game's **Properties → Launch Options**. HIDRelay uses the wrapper from
the extracted folder or the stable launcher from a managed install.

**Steam Helpers** can add MangoHud, GameMode, and OBS Game Capture. Install
the helpers you choose on your system. **Proton Options** are unchecked by
default. They can enable a Proton log, select the WineD3D OpenGL fallback,
disable Fsync or NTSync, or disable Xalia's controller navigation in
Windows dialogs.

For a managed install, the default Steam command looks like this.

~~~text
"$HOME/.local/bin/hidrelay-run" -- %command%
~~~

Put launch helper commands after `--` and keep a single `%command%`.

~~~text
MANGOHUD=1 "$HOME/.local/bin/hidrelay-run" -- gamemoderun obs-gamecapture %command%
~~~

The wrapper waits for the virtual wheel before starting the game. Under
**Native wheel identity**, it gives the virtual wheel the selected Alpha
base's input name and model IDs. Bubblewrap hides the physical wheel's
device nodes from the game. In Content Manager, start with the controls
preset for your actual Alpha model.

Steam can reuse an eligible bridge already running from the GUI or terminal.
Use a controls preset that matches the identity presented by that bridge.
If your Steam command specifies a force mapping, the running bridge must
match it to be reused. If Steam reports a mismatch, stop the running bridge
before retrying.

Steam stops bridges it starts when the game closes. The default
`~/.local/state/hidrelay/steam.log` also reports bridge loss during play.
If the bridge is lost or the wheel disconnects, relaunch the game to
reconnect the virtual controller.

### Wheel identity options

Add one option before `--`.

| Option | Virtual wheel identity | Physical wheel in Steam |
| --- | --- | --- |
| `--native-identity` (default) | Selected Alpha wheelbase | Hidden |
| `--hide-physical` | Legacy virtual identity | Hidden |
| `--virtual-identity` | Legacy virtual identity | Visible |

For the legacy identity, select **Assetto Corsa Virtual FFB** in Content
Manager or **Assetto Corsa FFB Probe Wheel** in another game's controls.

## Wheelbase settings

**Wheelbase Settings** was verified on Alpha Ultimate firmware v195
(USB revision 0210). Stop the game and bridge, then select **Refresh**
to read the wheelbase. After editing, select **Apply changes** and review
the confirmation. HIDRelay backs up the current settings and reads the
wheelbase again to verify the change. The base's FFB strength and the
game's gain are separate settings.

You can tune steering range and end stops, Max Torque (shown as a
percentage and its nominal N·m), Smoothness, Feedback Frequency, and
individual mechanical and game effects. **Save as…** keeps the displayed
values as a preset on this PC; **Load** stages a preset for review before
**Apply changes** writes it. See an
[example wheelbase profile](docs/wheelbase-profile.md).

Use **Restore from backup…** to review and apply a compatible backup; the
restore also creates a fresh backup. Other firmware versions can use the
editor when the same USB layout and revision pass the settings checks.
HIDRelay flags them as unverified and shows the notice again before applying
changes. It disables editing when it cannot read a compatible settings
report. Power-cycle persistence of device settings has yet to be tested.

## Lighting

Open **Lighting** to see the mounted rim drawn from the driver's seat. The
header names the rim, and controls light up on the drawing as you press,
turn or pull them. Every rim in the device registry has a drawing; an
unrecognized rim shows numbered inputs instead. Swap or remove the rim and
the tab follows straight away. GT1 and GT4 share a rim code: both drawings
show until you press N (button 2) on a GT1 or button 7 on a GT4.
**Forget rim confirmation** clears that choice. Showing inputs never writes
to the wheel.

Lighting was tested on a GTS Leather connected to an Alpha Ultimate on
firmware v195 (USB revision 0210). GTC, FX Pro and FX rims can edit
lighting too, behind an untested warning. No enrollment or SimPro capture
is needed.

1. Close SimPro and stop the game and bridge. Open **Lighting** with the
   rim mounted to read the profile. The first time, HIDRelay checks the
   profile, saves a backup, and shows what it read; editing turns on after
   you confirm.
2. Under **Whole rim**, adjust brightness with the slider or percentage
   field. Select a button on the drawing or in the dropdown to change its
   color and effect. Button effect playback depends on the telemetry sender.
3. Use the RPM sliders or percentage fields to set each threshold. Keep the
   existing order and ties. Move **RPM preview** to see which lights would
   be lit; the preview sends nothing to the wheel. Set the redline at or
   above the highest normal threshold.
4. Select **Apply lighting** and review the confirmation.

HIDRelay remembers the wheel by a hash of the wheelbase serial and rim code
(the serial itself is not stored) and tells you when the lighting changed
since it last saw it, for example after SimPro. That note never blocks a
change. Controls stay hidden for parts a rim doesn't have. A color the
wheel's profile doesn't show (an LED that only lights in the redline, or
redline colors while the redline is off) stays disabled. The redline on/off
switch needs every LED's color and row length; it turns on once HIDRelay has
seen them.

Before every write HIDRelay reads the wheel again, checks the rim code and
the profile, and changes only the fields it decodes; every other byte is
copied from that fresh read. It saves the complete report in
`~/.config/hidrelay/gts-lighting-backups/`, sends the change, and reads it
back. If the readback fails, HIDRelay restores the backup and checks it. If
the profile check fails, lighting stays read-only, the message names the
field and value, and **Save profile capture** saves the raw profile and what
HIDRelay decoded (no serial numbers) so support can be added.

### Sharing a rim capture

For rims whose lighting is not yet fully supported, the Lighting tab can
offer to share a rim capture. It first shows the exact JSON that would be
sent: the rim's lighting profile and button state, the base model, USB
revision and firmware number, the HIDRelay version and the distribution
name, with no serial numbers or file paths. Nothing is sent unless you press
**Send**; **Save to file…** keeps the capture on your computer instead, and
**Never** stops the offer for that rim model. The report service sees your
IP address like any web request. Reports are kept privately by the HIDRelay
maintainer.

### RPM lights in games

For a GTS rim whose lighting profile passes the checks above, on the
verified Alpha Ultimate, leave **RPM lights** on **Automatic (detect game)**
and copy the generated command into the game's Steam launch options. Steam
tells the launcher which game it started (`SteamAppId`), and HIDRelay picks
the matching telemetry reader. Choose a game by hand to override detection,
or **Off** (`--no-gts-rpm`) to keep the lights off. Games it does not know
leave the lights off, and the launch log says
`RPM lights: not detected; set --gts-rpm to choose a game`.

| Game | Steam app ID | Reader | Switch on in the game |
| --- | --- | --- | --- |
| Assetto Corsa | 244210 | `ac` | nothing |
| F1 22, 23, 24, 25 | 1692250, 2108330, 2488620, 3059520 | `f1` | UDP Telemetry (2022-2025 format, port 20777) |
| Forza Motorsport (2023) | 2440510 | `forza` | Data Out (port 5300) |
| Forza Horizon 4, 5 | 1293830, 1551360 | `forza` | Data Out (port 5300) |
| DiRT Rally 2.0 | 690790 | `dirt-rally-2` | UDP telemetry (extradata 3, port 20777) |
| EA SPORTS WRC | 1849250 | `ea-wrc` | UDP telemetry (port 20777), experimental |
| BeamNG.drive | 284160 | `outgauge` | OutGauge (port 4444) |

Live for Speed is not on Steam, so choose **OutGauge** by hand for it.
Keep SimPro closed during the game.

The bridge uses the GTS's saved thresholds and clears the rev bar when
telemetry stops. In Assetto Corsa, it also triggers saved ABS and Traction
Control button effects while those systems are intervening. Pit Limiter,
DRS, and Flag can be saved for other compatible telemetry senders.

For Assetto Corsa, the bridge reads the car's redline from a plain-text `data/engine.ini` when
available. If the car uses packed data and the rev bar stays off, enter the
car's redline in **Fallback redline** before you copy the Steam command.
That fallback applies to the first car in the session that needs it.
Without a known redline, ABS and Traction Control effects can still work.
Live RPM lighting is experimental.

## App updates

Open **Updates** and select **Check for updates**. With a managed install,
choose **Update** when a release is available and confirm. HIDRelay keeps
the previous build and uses the new one the next time you restart the app.
Existing managed Steam commands keep the same launcher path.

Updates are checked against the SHA-256 checksum GitHub reports for the
release download. HIDRelay can also verify signed releases, but 0.3.0 isn't
signed, so this check is off. GitHub release builds can check for updates from the extracted
folder. To install updates from inside the app, first run `./install.sh`
and use the managed launcher under `~/.local/bin/`. The installer runs under
your account.

## Coming from Simagic Bridge

HIDRelay was previously named Simagic Bridge. Simagic Bridge 0.2.x cannot
install this release from its Updates tab: download the archive, extract it,
and run `./install.sh` once. Later updates work from the Updates tab again.
The installer uses `~/.local/share/hidrelay/`, creates
`~/.local/bin/hidrelay-gui` and `~/.local/bin/hidrelay-run`, and points the
old `simagic-ffb-gui` and `simagic-ffb-run` launchers at HIDRelay. The old
`~/.local/share/assetto-corsa-ffb/` folder is left unchanged.

- Steam launch options that use `$HOME/.local/bin/simagic-ffb-run` keep
  working for one more release and print a deprecation note in the game's
  log. Replace `simagic-ffb-run` with `hidrelay-run` when convenient.
- On first start, HIDRelay copies presets, backups, and lighting data from
  `~/.config/assetto-corsa-ffb/` to `~/.config/hidrelay/`, and logs from
  `~/.local/state/assetto-corsa-ffb/` and `~/.local/state/simagic-bridge/`
  to `~/.local/state/hidrelay/`. Existing files are never overwritten. Each
  old folder is kept and receives a `.migrated-to-hidrelay` note. To preview
  the copy, run `python3 app/app_dirs.py --dry-run` from the bundle.
- The device permissions package and udev rule files keep their
  `simagic-bridge` names, so existing device access keeps working. Setup
  offers to replace the older rule that let every local account use the
  wheel, as described in [Allow device access](#allow-device-access).

## Runtime requirements

- Linux x86-64 with system Python 3, PySide6, and Python evdev.
- Bubblewrap at `/usr/bin/bwrap` for Steam device masking.
- Access to the wheel's input and `hidraw` device nodes and to `/dev/uinput`.
- For guided device setup, use a desktop with udev and a Polkit
  authentication agent. HIDRelay can show its setup prompt with Zenity,
  KDialog, or PySide6.
