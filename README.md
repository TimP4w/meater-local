# MEATER Local

Home Assistant integration for MEATER wireless meat thermometers. Works
entirely on the local network, no MEATER Cloud account needed.

Data comes in two ways:

- **Bluetooth**: Home Assistant connects to the probe or to its booster
  (MEATER+, MEATER 2 Plus, MEATER Pro) directly or through an ESPHome
  Bluetooth proxy.
- **MEATER Link**: Home Assistant listens for the MEATER app or a MEATER Block
  on the LAN (UDP port 7878). This is the only source for cook data such as
  target temperature and time remaining, since the app computes those.

Tested with a MEATER 2 Plus over Bluetooth. Other models are implemented from
the protocol but not verified on hardware; reports are welcome.

## Install

Via HACS: add `https://github.com/TimP4w/meater-local` as a custom repository
(type Integration), download it, restart Home Assistant.

Manually: copy `custom_components/meater_local` into your `custom_components`
folder and restart.

Needs Home Assistant 2026.10 or newer. For MEATER Link, HA must receive UDP
broadcasts on port 7878 (default on HA OS; Docker needs `network_mode: host`).

## Setup

A nearby MEATER shows up under Settings → Devices & services → Discovered, or
add it with "Add integration → MEATER Local". One entry covers all probes; new
ones are added automatically.

## Good to know

- A probe or booster accepts a single Bluetooth connection. While Home Assistant
  holds it, the app can't connect. Turn off the **Bluetooth connection** switch
  to hand it back; HA then gets its data from the app via MEATER Link.
- If MEATER Link already has fresh data for a probe, HA won't take it over
  Bluetooth.
- A docked probe stops reporting, and the booster stops advertising shortly
  after. Temperature sensors go unavailable until the probe is taken out.

## Development

```sh
python -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
pytest
```

With direnv and nix-direnv, `direnv allow` does the same from `shell.nix`.

### With Nix flakes

The flake uses Home Assistant and its test harness from nixpkgs (no pip, no
venv), so versions follow nixpkgs rather than `requirements_test.txt`.

```sh
nix develop -c pytest    # full test suite (pytest-homeassistant-custom-component)
nix flake check          # sandboxed, offline: pytest suite, ruff (pyflakes),
                         # manifest.json / hacs.json checks, release zip
nix build                # ./result/meater_local.zip, the integration's files at the
                         # zip root (HACS `zip_release` layout)
nix build .#component    # custom_components/meater_local for NixOS
                         # services.home-assistant.customComponents
```

## Legal

GPL-3.0, see [LICENSE](LICENSE).

MEATER and MEATER Link are trademarks of Apption Labs. This project is not
affiliated with or endorsed by Apption Labs.
