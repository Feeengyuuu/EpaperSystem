# Game Deals

Displays up to ten US Steam offers with USD prices from CheapShark. The featured
deal fills the left column. Up to nine other deals appear in source order on the
right. Prices and availability can change before the next scheduled fetch.

- Source: `https://www.cheapshark.com/api/1.0/deals` with `storeID=1`, `onSale=1`,
  `pageSize=20`, `sortBy=Deal Rating`.
- Official API documentation: <https://apidocs.cheapshark.com/>.
- User agent identifies EpaperSystem and its repository. Shared HTTP transport
  applies bounded retries; final HTTP 429 failures additionally impose an hour
  of local backoff. No store redirect is followed by the device.
- Official destination URLs use CheapShark's required `/redirect?dealID=...`
  form, retained in the data cache. There is no QR dependency on the display.
- The featured offer shows its review and price history marks below the price.
  Each ranked row shows them beneath its title as space permits. Metacritic's
  score and Steam's positive review share come from the `/deals` row. A red
  badge indicates 史低 at or below the low or 近史低 within 10% of it. A graphite
  badge shows the historical price or 曾免费 for a past giveaway. The low is
  `cheapestPriceEver` across every store CheapShark tracks, from one keyless
  `/games?ids=` request per offer refresh (about 1.2 KB per offer). Store names
  come from `/stores` (about 6 KB, kept 30 days in `stores.json`, retried after
  six hours on failure), so `store_name` is never "商店 N" for a known store.
  Missing data only hides the affected marks.
- Titles use Steam's Simplified Chinese store name when one exists. After each
  successful offer fetch, one keyless `IStoreBrowseService/GetItems` request
  (`language=schinese`, `country_code=US`) looks up the offers' `steamAppID`s.
  A name counts only if it contains Chinese characters; untranslated names,
  unlisted apps and offers without an app ID keep the English CheapShark title.
  Trademark signs are dropped. Found and absent names are cached for 30 days in
  `names-schinese.json` (at most 200 apps); a failed lookup only skips the
  overlay and never fails the offer refresh. Titles shrink to fit one line,
  then use an ellipsis. Changing the title leaves prices and badges in place.

Register the playlist instance with `refresh.interval=7200`,
`settings.storeScope="steam"`, `settings.themeMode="auto"`, and
`settings.refreshOnDisplay=false`. The manifest recommends the same interval;
the repository also enforces a 7200-second successful-data TTL.

Runtime state is under `INKYPI_CACHE_DIR/plugins/game_deals/data/`:
`deals-steam.json` stores the original successful `fetched_at`, currency and up
to ten normalised offers with `steam_app_id` and `title_zh` (older six-offer caches remain valid until the next fetch;
a cache without the `names` marker is refetched on the next DATA refresh instead of waiting two hours). Failure adds `error` and `retry_at` without renewing source
time. Genuine empty responses clear old offers. Data older than two hours is
visibly stale; offers older than 24 hours are hidden.

The manifest opts into provider-free cached-display redraw so expiry labels and
day/night themes are accurate when the page is shown. Cached display and theme
redraw neither fetch providers nor write data/cover caches. Failed DATA renders
carry stale/local-fallback provenance and cannot replace the last-good image or
claim a successful provider refresh.

Covers use approved HTTPS Steam/CheapShark hosts, no redirects, a 512 KiB byte
limit and at most 1024 by 1024 decoded pixels. The featured deal uses the Steam
header (up to 460 by 215), falling back to its thumbnail. The art spans 389 by
217 pixels from the left edge through the column divider. Wide banners keep both
ends, with the bottom colours extended into a dark fade under the white title.
The horizontal rule remains above the ranked list and the vertical rule resumes
below the art. Ranked thumbnails (cached at up to 320 by 180) fit within 84 by 32
pixels without cropping or enlargement. The media namespace retains at most
4 MiB or 48 files for 14 days.
Rendering is Pillow-only at the installed screen's 800 by 480 resolution.
