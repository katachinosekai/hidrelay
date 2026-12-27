# HIDRelay

HIDRelay lets you use a SIMAGIC Alpha wheelbase
with force feedback in Linux racing games. It reads steering and button inputs from the physical
wheel, presents them to the game as a virtual wheel, and sends the game's
force-feedback commands back to the wheelbase.

The bridge uses Linux's built-in input interfaces from userspace. This
provides a workaround on kernels that restrict locally built drivers,
including [Nobara's Easy Anti-Cheat (EAC) kernel](https://wiki.nobaraproject.org/en/secureboot#the-eac-kernel).

**[Download for Linux x86-64](https://github.com/katachinosekai/hidrelay/releases/latest/download/hidrelay-linux-x86_64.tar.gz)**
· [Setup guide](COMMUNITY.md)
· [Release notes](https://github.com/katachinosekai/hidrelay/releases/latest)

## Wheelbase support

- **Alpha series** — Force feedback, wheelbase settings and lighting were
  physically tested on the Alpha Ultimate. The Alpha and Alpha Mini work
  the same way after you accept a "not physically tested" warning.
- **EVO series** (EVO Sport, EVO, EVO Pro, EVO Ultra) — Recognized, with no
  force feedback; their protocol is not validated.

## Wheel support

- **GTS** — Buttons, live diagram and lighting tested on a real GTS.
- **GTC, FX Pro, FX** — Button diagrams. Lighting is editable behind the
  untested warning; FX logo lighting needs a capture.
- **GT Neo, Neo X** — Button diagrams. Lighting needs a
  [rim capture](COMMUNITY.md#sharing-a-rim-capture).
- **GT1, GT4** — Button diagrams. Lighting is set on the rim itself.

## Games tested

- **Assetto Corsa** — Steering force feedback and damping tested in a live
  Practice session on Nobara's EAC kernel.
- **DiRT Rally 2.0** — Steam launch and steering force feedback verified
  during a driven stage.

## Quick start

1. Connect your wheel, extract the download, and open **HIDRelay**.
   Keep the `app/` folder beside it.
2. Follow the [setup prompts](COMMUNITY.md#set-up-requirements) and click
   **Check wheel**. With udev and Polkit, HIDRelay can set up device access
   after you approve. Fedora and Nobara can also install missing runtime
   packages from their system repositories.
3. Choose your options, click **Copy**, and paste the command into the
   game's **Properties → Launch Options** in Steam.

## Explore the app

<table>
  <tr>
    <td colspan="2" align="center">
      <img src="https://katachinosekai.github.io/hidrelay/images/bridge-window.png" width="720" alt="Bridge tab with Full force feedback selected and Steam launch options visible"><br>Bridge
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="https://katachinosekai.github.io/hidrelay/images/wheelbase-settings.png" width="360" alt="Wheelbase Settings tab showing example steering and force feedback settings"><br>Wheelbase Settings<br>Example only<br><a href="docs/wheelbase-profile.md">My wheelbase profile</a>
    </td>
    <td align="center">
      <img src="https://katachinosekai.github.io/hidrelay/images/lighting.png" width="360" alt="Lighting tab with the GTS rim drawing, button colors, RPM light preview and brightness controls"><br>Lighting
    </td>
  </tr>
</table>

[App preview on GitHub Pages](https://katachinosekai.github.io/hidrelay/)

[Wheelbase settings](COMMUNITY.md#wheelbase-settings)
· [Lighting](COMMUNITY.md#lighting)
· [Custom telemetry input](docs/telemetry-input.md)
· [Development and diagnostics](docs/development.md)

## Trademarks

HIDRelay is not affiliated with or endorsed by SIMAGIC. SIMAGIC is a
trademark of its owner. Device and product names are used only to describe
compatibility.

## AI contribution

**ChatGPT and Codex (OpenAI)** helped write and debug the code, develop
automated tests, and draft the documentation. I directed the project and
tested the bridge on a real SIMAGIC wheel.

## Why I built this

> Sorry, I was desperate to drift. I wanted to keep EAC enabled and stay on
> the same kernel, so naturally I built an entire force-feedback bridge.
>
> Maybe `simagic-ff` gets signed for the EAC kernel and I get to retire this
> thing. Maybe I stop updating it first. Or maybe I ask AI to rewrite it in C,
> because apparently “What language are we using?” is a question I ask
> *after* shipping v0.2.11.

## Acknowledgments

- [linux-hori](https://github.com/alphanu1/linux-hori) demonstrated a Linux
  userspace force-feedback bridge for a HORI wheel and informed this
  project's architecture.
- [simagic-ff](https://github.com/JacKeTUs/simagic-ff) documents the SIMAGIC
  HID force-feedback commands and wheelbase settings used as references
  during development.
- [HID Center](https://github.com/mdias/hid-center) provided a reference for
  comparing Alpha Evo wheelbase settings and GTC lighting protocols.
- [moza-rev](https://github.com/francisdb/moza-rev) provided a reference for
  cross-checking the Assetto Corsa UDP telemetry packet layout.
- [Kunos Simulazioni's Assetto Corsa telemetry specification](https://docs.google.com/document/d/1KfkZiIluXZ6mMhLWfDX1qAGbvhGRC3ZUzjVIt5FQpp4/pub)
  documents the driver-assist flags used for the ABS and traction control LEDs.

## License

HIDRelay is available under the [PolyForm Noncommercial License 1.0.0](LICENSE).
You may use, modify and share it for any noncommercial purpose, including
personal use, hobby projects, research, education and nonprofit organizations.
Commercial use, such as selling HIDRelay or including it in a paid product or
service, needs permission from the maintainer; open an issue to ask.
