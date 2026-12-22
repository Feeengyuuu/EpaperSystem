# InkyPi Development Quick Start

## Development Without Hardware

The `--dev` flag enables complete development without requiring:

- Raspberry Pi hardware
- Physical e-ink displays (Inky pHAT/wHAT or Waveshare)
- Root privileges or GPIO access
- Linux-specific features (systemd)

Works on **macOS**, **Linux**, and **Windows** - no hardware needed!

## Setup
<table>
<tr>
<td>
Traditional setup method

```bash
# 1. Clone and setup
git clone https://github.com/fatihak/InkyPi.git
cd InkyPi

# 2. Create virtual environment
python3 -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 3. Install Python dependencies and run
pip install -r install/requirements-dev.txt
bash install/update_vendors.sh
python src/inkypi.py --dev
```

</td>
<td>
Alternative method using devbox - works on macOS / any Linux distro / WSL2

```bash
setopt INTERACTIVE_COMMENTS # enable interactive comments in zsh

# 1. Install devbox and direnv (direnv is optional but recommended)
command -v devbox >/dev/null || curl -fsSL https://get.jetify.com/devbox | bash
command -v direnv >/dev/null || nix profile install "nixpkgs#direnv" \
  && eval "$(direnv hook ${SHELL##*/})" >> ~/.${SHELL##*/}rc \
  && source ~/.${SHELL##*/}rc # If not already present: install direnv, add hooks to shell rc and activate

# 2. Clone and setup
git clone https://github.com/fatihak/InkyPi.git
cd InkyPi # direnv reads .envrc -> runs devbox shell -> installs deps & activates venv

# 3. Run InkyPi in developer mode via devbox
devbox run dev # alternatively run `devbox shell` and then run `python src/inkypi.py --dev`
```

</td>
</tr>
</table>

**That's it!** Open http://localhost:8080 and start developing.

## What You Can Do

- **Develop plugins** - Create new plugins without hardware (no Raspberry Pi, nor physical displays)
- **Test UI changes** - Instant feedback on web interface modifications  
- **Debug issues** - Full error messages in terminal
- **Verify rendering** - Check output in `mock_display_output/latest.png`
- **Cross-platform development** - Works on macOS, Linux, Windows

## Essential Commands

<table>
<tr>
<td>

Traditional activation method

```bash
source venv/bin/activate             # Activate virtual environment
python src/inkypi.py --dev           # Start development server
deactivate                           # Exit virtual environment
```

</td>
<td>
devbox / direnv method

```bash
devbox run dev # run InkyPi in dev mode, terminating deactivates `devbox shell`

# direnv will activate / deactivate `devbox shell` automatically when entering
# and leaving the project directory (provided `direnv allow` has run once)... 
# Otherwise to manually activate / deactivate:
devbox shell                         # Installs deps, and activates Python virtual environment
python src/inkypi.py --dev           # Start development server
exit                                 # Exit devbox shell and deactivates Python virtual environment
```

</td>
</tr>
</table>

## Development Tips

1. **Check rendered output**: Images are saved to `mock_display_output/`
2. **Plugin development**: Copy an existing plugin as template (e.g., `clock/`)
3. **Configuration**: Edit `src/config/device_dev.json` for display settings
4. **Hot reload**: Restart server to see code changes

## Testing Your Changes

1. Configure a plugin through the web UI
2. Click "Display" button
3. Check `mock_display_output/latest.png` for result
4. Iterate quickly without deployment

## Updating a Device: Full and Delta Releases

A device keeps its releases under `/opt/inkypi/releases`, with one `current`
and one `previous` release for rollback. `inkypi-update` installs a new release
from one of two artifact formats:

- **full**: a ZIP of the whole package. Any updater accepts it, and it is the
  only choice when the device's active release is not the one a delta was built
  against.
- **delta_v1**: only the added or changed package files, plus a manifest of the
  whole target package (hashes, modes and removed paths). The device builds the
  candidate release from hard links into the active one, writes the changed
  files as new files and verifies the hash and mode of every file before any
  other step runs, so the previous release stays intact. A delta whose base is
  not the active release, or whose verification fails, is refused before the
  release switch.

Ask a device which formats its updater supports:

```bash
inkypi-update --print-capabilities
```

It prints one JSON line such as
`{"artifact_formats":["full","delta_v1"],"capabilities":["delta_v1","device_state_export_v1","timing_v1"],...}`
and never changes anything, so it does not need root. An updater too old to know
the option fails instead; treat that as full-only.

`device_state_export_v1` means `sudo inkypi-update --export-device-state` can stream
a tar of the device's settings, keys, history and private fonts to stdout. The list
is fixed in `install/lib/device_state_export.py`, no path can be passed in, and the
output contains secrets, so it refuses to print to a terminal. The release toolkit's
`device-backup` receives and encrypts it.

During an update the device prints `timing: <phase> <seconds>s` lines
(for example `delta-verify`, `venv-clone`, `preflight`, `switch`,
`wait-ready` and `total`), which show where the install time goes.

An update always runs the updater already installed on the device
(`/usr/local/sbin/inkypi-update` and its library in
`/usr/local/lib/inkypi-update`). A release that changes the updater installs
the new one as part of its own update, so its changes take effect from the next
update onward.

When the runtime lock (`install/requirements.txt`) is unchanged, the updater
reuses the active release's virtual environment: it hashes that environment's
installed files once, clones it as hard links and, after relocating the clone,
rehashes only the files the relocation rewrote. A changed lock builds a fresh
environment from the new lock instead.

The release toolkit in the repository's `tools/release` builds both artifacts
and picks the delta automatically when the device reports `delta_v1`; pass
`--full` to force a full release.

## Other Requirements

InkyPi relies on system packages for some features, which are normally installed via the `install.sh` script. **(Skip if using devbox method)**

### Linux
**(Skip this section if using devbox method)**

The required packages can be found in this file: 

https://github.com/fatihak/InkyPi/blob/main/install/debian-requirements.txt

Use your favourite package manager (such as `apt`) to install them.

### Chromium or Google Chrome browser

InkyPi uses `--headless` mode to rendering HTML templates to PNG images using a Chrome-like browser.  

Different platforms have different available browser packages, refer to the recommended packages in the table below: 

| Platform | Recommended Package | Notes |
| --- | --- | --- |
| Raspbian / Debian | chromium-headless-shell | chromium or google-chrome will also work if in PATH  |
| All other Linux | chromium | devbox method installs chromium on Linux, as `chromium-headless-shell` is usually not packaged |
| macOS | Google Chrome | chromium on macOS / aarch64 is not considered stable,<br>For devbox method, Google Chrome must be installed at its default location: <br>`/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`|
| Windows | Chromium or Google Chrome | devbox method installs chromium on WSL2,<br>if using native Windows (not devbox via WSL2), chromium or google-chrome should also work if in PATH | 

InkyPi will search for a Chrome-like browser in the project's PATH (if using devbox method) and your system's PATH in that order. 
