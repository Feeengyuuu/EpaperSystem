# Model Y Cloud Reader

Production reader: <https://e.superxfy.workers.dev/> (Worker name `e`)

Layout in this repository:

- `src/` — the Worker and its publication-ledger Durable Object; `static/` holds
  the reader stylesheet and script the Worker bundles as text.
- `tools/` — the Raspberry Pi publisher sidecar (`sync_device_portal.py`,
  `push_portal.py`, `watch_device_portal.sh`) and its unit tests.

The sidecar reads the device's own `/playlist` page. When that page changes
(as with the 2026-10 Now Playing redesign), update `_PlaylistParser` so it
reads both layouts, test it against a saved copy of the live page, and only
then switch the device's `current` publisher release. A parser mismatch never
damages the cloud edition, but every publication stops with `capture_invalid`
until the sidecar is fixed.

This Cloudflare Worker serves the original 800×480 plugin PNG files from one
private, immutable release. Browser reads are authenticated and can only read
the current catalog and its content-addressed assets. They cannot call an
InkyPi provider, renderer, refresh queue, admin route, or physical display.

Successful login creates a host-only, `HttpOnly`, `Secure`, `SameSite=Strict`
session with Chromium's 400-day maximum lifetime. Every authenticated visit to
the reader root renews that lifetime, so a regularly used vehicle browser stays
signed in. Clearing site data, using a different browser profile, or going more
than 400 days without opening the reader still requires one new login.

Release schema v2 carries only the active playlist's sanitized shortest
positive plugin refresh interval. The reader derives its catalog check cadence
as one quarter of that interval, bounded to 15–60 seconds; the current 120-second
LiveRadar interval therefore produces a 30-second browser check. Hidden pages
still pause checks and check immediately when visible again. Legacy v1 releases
remain readable and use the same 30-second fallback.

When a new edition arrives, the reader resumes the same instance and pause
state, including the remaining time before its next slide. Reordering a
playlist therefore does not restart playback, and frequent updates cannot
starve its later items. A missing lazy-loaded image triggers an immediate
catalog check so an open page can recover after old assets are retired. The
empty reader also polls until its first complete edition is published.

New editions are swapped into the open page instead of reloading it: the
player fetches `/` again, parses it and replaces only the slides (and the
progress segments when the item count changes). Fullscreen, the rotation and
the screen wake lock therefore survive the roughly five-minute publication
cadence. The page still reloads when the playlist changes, the catalog becomes
empty, the response is not a 2xx page, the markup no longer matches, or a new
Worker deployment changed `portal.css`/`portal.js` (pages reference both as
`?v=<FNV-1a of their content>` and carry the same `data-asset-version`). A
401 or the login form goes to `/login`; a network failure keeps the current
picture and retries on the next check.

For long-running displays the dock has two toggles next to fullscreen:

- **旋转全屏** enters system fullscreen and locks landscape where the browser
  allows it (Android Chrome). Without a lock (iPhone Safari has neither API)
  the whole player turns 90° clockwise on a portrait screen; the stylesheet
  applies that only while the viewport is portrait, so a device really turned
  to landscape is never rotated twice. Swipes are mapped into the picture's
  own direction. The choice is remembered (`epaper-portal-rotation`) and the
  CSS rotation returns after a reload; system fullscreen needs a new tap.
- **不息屏** holds a Screen Wake Lock (`epaper-portal-keep-awake`). It is asked
  for again when the page becomes visible or on the next tap or key after a
  refusal, never in a loop. Browsers without the API show it disabled.

`Permissions-Policy` allows only `fullscreen=(self)` and
`screen-wake-lock=(self)`; camera, geolocation and microphone stay blocked.

Web publication currently excludes the `pixiv_r18_ranking` plugin before any
thumbnail is fetched. All other active items keep their physical-playlist
order, and the browser check cadence is derived only from those published
items. This is a publisher-only exclusion: the InkyPi playlist, scheduler,
cache, and physical display are unchanged. To re-enable Pixiv on the web,
remove its ID from `_EXCLUDED_WEB_PLUGIN_IDS` in `sync_device_portal.py` and run
the publisher tests before releasing the sidecar.

For protocol upgrades, deploy and verify the v1/v2-compatible Worker first,
then atomically switch the device publisher. Rollback uses the reverse order:
publisher first, Worker second. Reversing the upgrade order does not damage the
last-good edition, but the old Worker will reject v2 and pause new publication.

The SQLite Durable Object switches `current` only after every declared asset
has been accepted. A failed upload therefore leaves the last-good release
visible. Old release data is removed after the atomic switch to keep Free-plan
storage bounded. Replay nonces are retained only beyond the valid signature
window and indexed by timestamp so routine cleanup does not scan the full
ledger on every publication request.

## Panel heartbeat and alerts

An e-paper panel keeps its last picture without power, so a dead frame looks
normal. The Worker therefore watches how long ago the panel took a page.

- **Signal.** Every display commit (about every 5 minutes) wakes the watcher,
  which runs the sidecar. After the publication attempt the sidecar reads the
  display manifest's commit time (`Last-Modified` of a loopback
  `HEAD /api/current_image`) and sends a signed `PUT /api/v1/heartbeat` with
  `{"schemaVersion":1,"panelCommittedAt":"...Z","portalCurrent":true}`. It is
  sent for an unchanged playlist and after a refused publication as well
  (`portalCurrent` is then `false`). A commit happens only after the panel
  accepted the page, or when the panel already shows exactly those pixels.
- **Older publisher.** Without a heartbeat in the last 10 minutes an accepted
  edition counts as progress. That is less exact: an unchanged playlist
  publishes nothing, so update the sidecar as well.
- **Alert.** A cron trigger runs every 5 minutes. With no progress for 20
  minutes it sends one message, and one more after the panel is back. A cron
  run therefore reports an outage 20-25 minutes after the last page. State is
  kept in the Durable Object, so restarts and deployments do not repeat a
  message. A refused or timed-out send is tried at most 5 times, 5 minutes
  apart (a timeout after the service already accepted the message can deliver
  it twice). The texts are short Chinese sentences with a duration only, never
  page names or contents.
- **Reader.** The dock shows "最后更新 N 分钟前", and after 20 minutes a notice
  over the picture says that it is old. The time is the older of the panel's
  last page and the last confirmed publication.

### Setting up a channel (owner)

Alerts are off until a channel is set; without one the Worker logs that once
and sends nothing. Set either channel or both. Values are Worker secrets: type
them at the prompt, never on the command line, in a file or in a chat.

Telegram:

1. In Telegram open `@BotFather`, send `/newbot` and keep the token it gives.
2. Open the new bot's chat and send it any message (a bot cannot write first).
3. Find your numeric chat id: open
   `https://api.telegram.org/bot<token>/getUpdates` in a private browser window
   and read `message.chat.id`.
4. From this folder:

   ```powershell
   npx wrangler secret put TELEGRAM_BOT_TOKEN
   npx wrangler secret put TELEGRAM_CHAT_ID
   ```

ntfy (phone app, no account):

1. Install the ntfy app and subscribe to a long random topic name. Anyone who
   knows the name can read and write that topic.
2. From this folder run `npx wrangler secret put NTFY_TOPIC_URL` and enter
   `https://ntfy.sh/<topic>`. Only `ntfy.sh` is accepted. Anonymous ntfy.sh use
   is rate limited per IP address and Workers share theirs, so prefer Telegram
   if messages go missing.

Then publish the Worker (`npx wrangler deploy`) **before** switching the
device's `current` publisher release. An older Worker answers a heartbeat with
404, which the new sidecar only notes on stderr. `npx wrangler secret list`
shows which names are set; `npx wrangler secret delete <NAME>` turns a channel
off. To test the whole path, stop `inkypi.service` for 25 minutes and start it
again: one alert and one recovery message should arrive.

## Validation

```powershell
npm test
npm run typecheck
npm run deploy:dry
py -3.11 -m unittest discover -s tools -p "test_*.py"
py -3.14 -m unittest discover -s tools -p "test_*.py"
```

`npm test` runs the Worker integration tests and executes the shipped
`static/portal.js` under a deterministic browser adapter, covering publication
changes during playback, image failures, session state, and first publication.

`push_portal.py` accepts only an exact `manifest.json + assets/<sha256>.png`
bundle and reads its signing key from `EPAPER_PUBLISH_KEY`. The key is not a
CLI argument and must never be committed or logged.

`sync_device_portal.py` is the Raspberry Pi sidecar. It accepts only the
loopback `/playlist` page, same-origin `/plugin_instance_image/...` GET routes
and a `HEAD /api/current_image` for the heartbeat, validates a complete active playlist, reserves a monotonic generation,
and publishes only after all PNG files pass the full 800×480 validation.

## Installed device layout

- Code: `~/.local/lib/epaper-publisher/releases/<release-id>`
- Active code: `~/.local/lib/epaper-publisher/current`
- Private key: `~/.config/epaper-publisher/publish.key` (`0600`)
- State: `~/.local/state/epaper-publisher/state.json` (`0600`)
- Display signal: `/run/inkypi/display_revision` (atomic 32-hex commit marker)
- Trigger: `inotifywait` wakes `watch_device_portal.sh` after each successful
  Epaper display commit; Python exists only for the bounded publication run
- Supervision: the tagged `EPAPER_PUBLISHER` user crontab block starts the
  watcher at boot and replaces it within one minute if it exits

The display transaction only writes a tiny local marker and never calls the
network. The watcher and cloud upload remain independent of
`inkypi.service`: cloud failure cannot fail or delay a physical display
commit. The pre-install crontab is saved at
`~/.local/state/epaper-publisher/crontab.before`. To disable the publisher,
restore that file with `crontab` and leave the current cloud edition in place.
Code rollback is an atomic `current` symlink switch to a verified prior
publisher release.
