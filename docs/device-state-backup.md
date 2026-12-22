# Device-state backup and restore

Git holds the code; `.backups/previous` holds the previous release's source. Neither
holds what exists only on the frame's SD card. `device-backup` copies that to one
encrypted archive on this PC. It is read-only on the device, needs no task folder and
does not touch `.backups/previous`.

```powershell
& $Py tools\release\epaper_release.py device-backup [--passphrase]
& $Py tools\release\epaper_release.py device-backup --verify [--passphrase]
& $Py tools\release\epaper_release.py device-backup --extract .retained-work\device-state-restore [--passphrase]
```

The Python environment needs the locked `cryptography` package as well as `requests`
and Pillow. The device must already run a release whose updater reports
`device_state_export_v1`; an older one is refused before anything is read.

## What it contains

`inkypi-update --export-device-state` streams a tar of the fixed list in
`install/lib/device_state_export.py`. It takes no arguments, follows no symlinks and
writes nothing but its lock file on the card:

- `/var/lib/inkypi/config/device.json` (unredacted), `flask_secret`, `/etc/inkypi/inkypi.env`
  and `/var/lib/inkypi/secrets`;
- `/var/lib/inkypi/data`: runtime state, plugin history, the Telegram session, private
  fonts and uploads, without cache folders and downloadable pictures;
- `/boot/firmware/config.txt` and `cmdline.txt`, the journald drop-ins, the crontabs, and
  the NetworkManager and netplan profiles.

A file is limited to 8 MiB (32 MiB for fonts) and the export to 128 MiB. The command's
output lists everything it skipped, and names files that changed while being read.

Not included: `/var/cache/inkypi`, the previous release, the logs, and anything in the
login user's home. The e-reader publisher lives there: reinstall it from
`cloudflare/brief-reader` and set a new publish key on both sides.

## How it is kept

`.backups/device-state` (git-ignored) holds exactly one `device-state-<UTC>.enc` and
`manifest.json`, which has names, sizes and hashes only. A new archive is written beside
the old one, decrypted again from disk and compared; only then is the old one deleted.
If the device suddenly holds far less than the retained archive, as after a reinstall,
the command stops and keeps the old one unless `--accept-smaller` is given.

The content is encrypted with AES-256-GCM under a random key. That key is stored in the
archive, wrapped by Windows DPAPI for the current user.

**Limitation:** a DPAPI-only archive dies with the Windows profile. Reinstalling Windows,
losing the account or copying the file to another PC makes it unreadable. Add
`--passphrase` to every backup to wrap the key a second time (scrypt, then AES-256-GCM);
the passphrase alone then opens it anywhere. It is asked for in the terminal, at least 12
characters, and is stored nowhere, so keep it in a password manager. The archive is also
on one PC only: copy a passphrase-protected one elsewhere to survive a disk failure.

## Restore onto a new card

1. Install the current release on the new card (see the installation guide), with the same
   user and host name, and check that the panel shows a page.
2. On the PC run `--verify`, then `--extract` into a new empty folder under `.retained-work`.
   The folder gets `device-state.tar` (original owners and modes) and readable copies in
   `files/`. **Both are plain text with every key.**
3. Copy `device-state.tar` to the frame, for example with `scp`, then on the frame:

   ```bash
   chmod 600 ~/device-state.tar
   sudo systemctl stop inkypi
   sudo tar -xpf ~/device-state.tar -C / var/lib/inkypi etc/inkypi/inkypi.env
   sudo systemctl start inkypi
   ```

   GNU tar maps owners by name, so a different numeric id for `inkypi` is fine.
4. Restore system settings by hand from `files/`: compare `config.txt` and `cmdline.txt` with
   the new card's instead of overwriting them (`cmdline.txt` names the old card's partition);
   copy the journald drop-in; load the crontab with `crontab <file>`; copy a Wi-Fi profile
   as `root:root` mode `0600`, then run `sudo nmcli connection reload`.
5. Check the page list and a few pages that need keys. Then delete `~/device-state.tar` on the
   frame and the extracted folder on the PC.

Practise steps 2 and 3 once on a spare card: until then the restore itself is untested.
