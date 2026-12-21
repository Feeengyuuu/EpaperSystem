"""窗外此刻 (Outside, Right Now): one page of five things happening outside the house at this moment.

湾区之窗 shows a live still of the Bay Area (and two smaller ones), 赛场 the matches a Chinese
household follows (CBA, table tennis, badminton, snooker), 电台此刻 what five stations are playing,
湾区吃什么 Eater SF's newest story and today's food trucks, and Tahoe 雪况 the avalanche danger, snow
depths and the snow map.

Each feed keeps its own cache and freshness (sources.py): one that fails or runs late only quiets
its own block, and the rest of the page draws from what is at hand.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import ExitStack, closing
from datetime import timezone
from io import BytesIO
from urllib.parse import urlsplit

from PIL import Image

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import FRESH_CACHE, LIVE, STALE_CACHE, UNAVAILABLE, Source, SourceBook
from plugins.base_plugin.source_book import combined_provenance
from runtime.long_task_executor import (
    current_instance_identity, current_instance_identity_validator, task_context_or_default,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext
from utils.app_utils import coerce_bool, get_available_font_names
from utils.atomic_file import atomic_write_json
from utils.cache_manager import CacheBudget, CacheError, cache_namespace_for_directory
from utils.http_client import HttpClientError, get_http_client
from utils.remote_thumbnails import collect_thumbnails, load_thumbnails
from utils.safe_image import ImageLimits, safe_open_image

from . import portrait_cutouts, render, sources


logger = logging.getLogger(__name__)
PLUGIN_ID = "outside_now"
CACHE_SCHEMA = 2
CACHE_BUDGET = CacheBudget(21 * 86400, 40, 2 * 1024 * 1024)
DEFAULT_FONT = "Microsoft YaHei"
TASK_SECONDS = 50
MINUTE, HOUR, DAY = 60, 3600, 86400
# The page turns every ten minutes: the lead still, the lead station and the fetches go by this slot.
SLOT_SECONDS = 10 * MINUTE
# (fresh, usable) seconds per feed: how long a reading stands, and how long it may stand in when
# its provider fails. Scores and songs are only worth showing while they are current.
FRESHNESS = {
    "matches": (4 * MINUTE, 6 * HOUR),
    "details": (10 * MINUTE, 6 * HOUR),
    "heads": (DAY, 7 * DAY),
    "radio": (3 * MINUTE, 30 * MINUTE),
    "eater": (HOUR, 3 * DAY),
    "trucks": (12 * HOUR, 8 * DAY),
    "inspections": (6 * HOUR, 2 * DAY),
    "danger": (HOUR, DAY),
    "forecast": (2 * HOUR, DAY),
    "snotel": (3 * HOUR, 2 * DAY),
    "snowfall": (3 * HOUR, DAY),
}
# A camera frame as it arrives (up to 2688 x 1520, 430 KB) and as it is kept: its view without the
# burned-in bars, small enough to open quickly at every redraw.
FRAME_LIMITS = ImageLimits(max_bytes=768 * 1024, max_width=2880, max_height=1620, max_pixels=2880 * 1620)
KEPT_LIMITS = ImageLimits(max_bytes=512 * 1024, max_width=1024, max_height=640, max_pixels=1024 * 640)
FRAME_PIXELS = (960, 540)
FRAME_BUDGET = CacheBudget(3 * DAY, 24, 4 * 1024 * 1024)
FRAMES_SHOWN = 3
# A refresh asks at most this many cameras (three good views need no more; fog and night cost extra).
FRAME_FETCHES = 6
MIN_SECONDS_PER_FRAME = 6.0
BADGE_PIXELS = (64, 64)
HEAD_PIXELS = (160, 200)
COVER_PIXELS = (192, 192)
PHOTO_PIXELS = (330, 240)
MAP_PIXELS = (445, 604)
ART_BUDGET = CacheBudget(3 * DAY, 96, 4 * 1024 * 1024)
MAP_BUDGET = CacheBudget(5 * DAY, 4, 1024 * 1024)
STATE_RANK = {LIVE: 0, FRESH_CACHE: 1, STALE_CACHE: 2}


def healthiest_result(results):
    """The healthiest of feeds that share a block (live before a fresh cache before a stale one),
    so one slow member alone does not mark the page stale."""
    return min(results, key=lambda result: STATE_RANK.get(result.get("state"), len(STATE_RANK)))


def _checkpoint(context):
    context.raise_if_cancelled()
    identity = current_instance_identity()
    validator = current_instance_identity_validator()
    if identity is not None and validator is not None and not validator(identity):
        raise TaskCancelled("窗外此刻 instance changed during refresh")


class OutsideNow(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    def _cache_root(self):
        return self.cache_dir(env_var="OUTSIDE_NOW_CACHE_DIR", leaf="cache", create=True, strip=True)

    def _cache_subdir(self, name):
        """One directory per cache budget: feeds, frames and pictures never share one."""
        path = self._cache_root() / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _zone(device_config):
        get = getattr(device_config, "get_config", None)
        return sources.device_zone(get("timezone") if get else None)

    # --- feeds -------------------------------------------------------------------------------------

    def _loader(self, settings, now, *, allow_network, context, reserve_seconds=0):
        """load(name, kind, identity, fetch, validate, timeout): one feed through its own cache."""
        force = allow_network and coerce_bool(settings.get("forceRefresh"), default=False)
        book = SourceBook(self._cache_subdir("sources"), CACHE_BUDGET, schema=CACHE_SCHEMA, max_bytes=128 * 1024,
                          checkpoint=_checkpoint, reserve_seconds=reserve_seconds)

        def load(name, kind, identity, fetch, validate, timeout=6):
            fresh, usable = FRESHNESS[kind]
            return book.load(Source(name, identity, fetch, fresh_seconds=fresh, usable_seconds=usable,
                                    validate=validate, timeout_seconds=timeout, min_remaining_seconds=3),
                             now, allow_network=allow_network, context=context, force=force, group=kind)

        return load, book

    @staticmethod
    def _match_feed(load, now, column, key, timeout=8):
        return load(f"matches-{key}", "matches", {"column": column},
                    lambda ctx: sources.fetch_matches(column, now, ctx), sources.valid_matches, timeout=timeout)

    def competition_panel(self, settings, now, candidates, *, allow_network, context, consumer, select_rows):
        """Share 赛场's feeds, then enrich only the fixtures the dashboard can display."""
        from . import player_photos

        load, book = self._loader(settings, now, allow_network=allow_network, context=context, reserve_seconds=1)
        columns = {key: column for column, (key, _tag) in sources.COMPETITIONS.items()}
        try:
            for key in candidates:
                _checkpoint(context)
                feed = self._match_feed(load, now, columns[key], key, timeout=4)
                if feed["state"] not in (LIVE, FRESH_CACHE):
                    continue
                rows = sources.competition_matches(key, feed["data"]["matches"], now)
                if rows:
                    rows = select_rows(rows)
                    model = {"matches": rows, "details": {}, "heads": player_photos.for_matches(rows)}
                    # Listed CBA results can show scoring leaders. Upcoming
                    # games need rankings only when featured. Keep the shared
                    # detail cap and one portrait lookup per individual sport.
                    extras = rows
                    if key in sources.DETAILED:
                        extras = [rows[0], *(row for row in rows[1:] if row["bucket"] == "result")]
                    self._fill_match_extras(load, model, extras, roster=player_photos.PLAYERS.get(key, {}))
                    return model, feed
            return None, None
        finally:
            book.log_summary(consumer, context)

    def _payload(self, settings, now, *, allow_network, context):
        load, book = self._loader(settings, now, allow_network=allow_network, context=context)
        pacific = now.astimezone(sources.PACIFIC)
        today = pacific.date()
        payload = {
            "matches": {key: self._match_feed(load, now, column, key)
                        for column, (key, _tag) in sources.COMPETITIONS.items()},
            "radio": {station: load(f"radio-{station}", "radio", {"station": station},
                                    lambda ctx, station=station: sources.fetch_station(station, now, ctx),
                                    sources.valid_play)
                      for station in sources.STATIONS},
            "eater": load("eater", "eater", {"feed": "sf"}, sources.fetch_eater, sources.valid_items, timeout=8),
            # The schedule is one weekday's: each weekday keeps its own reading.
            "trucks": load("trucks", "trucks", {"weekday": today.weekday()},
                           lambda ctx: sources.fetch_trucks(today.weekday(), ctx), sources.valid_trucks, timeout=8),
            "inspections": load("inspections", "inspections", {"days": sources.INSPECTION_DAYS},
                                lambda ctx: sources.fetch_inspections(today, ctx), sources.valid_inspections),
            "danger": load("danger", "danger", {"zone": sources.AVALANCHE_ZONE}, sources.fetch_danger,
                           sources.valid_danger),
            "forecast": load("forecast", "forecast", {"zone": sources.AVALANCHE_ZONE}, sources.fetch_forecast,
                             sources.valid_forecast),
            "snotel": load("snotel", "snotel", {"stations": sorted(sources.SNOTEL_STATIONS)},
                           lambda ctx: sources.fetch_snotel(today, ctx), sources.valid_snotel, timeout=8),
            "snowfall": load("snowfall", "snowfall", {"grid": sources.SNOWFALL},
                             lambda ctx: sources.fetch_snowfall(now, ctx), sources.valid_snowfall, timeout=8),
        }
        # Feeds that share a block count as their healthiest member; the food trucks, inspections,
        # forecast, snow depths and snowfall are extras beside their block's lead and never mark the page.
        payload["results"] = [healthiest_result(list(payload["matches"].values())),
                              healthiest_result(list(payload["radio"].values())),
                              payload["eater"], payload["danger"]]
        book.log_summary(PLUGIN_ID, context)
        return payload

    def _match_extras(self, settings, model, now, *, allow_network, context):
        load, book = self._loader(settings, now, allow_network=allow_network, context=context)
        self._fill_match_extras(load, model, model["matches"])
        book.log_summary(PLUGIN_ID, context)

    @staticmethod
    def _fill_match_extras(load, model, matches, *, roster=()):
        """What the picked rows of 赛场 can be filled in with, asked only for those rows: the club
        games' records and scorers, and the players' portraits. Either failing leaves the rows plain."""
        asked = sources.detail_requests(matches)
        if asked:
            result = load("match-details", "details", {"matches": asked},
                          lambda ctx: sources.fetch_match_details(asked, ctx), sources.valid_details, timeout=12)
            model["details"] = (result.get("data") or {}).get("details") or {}
        # Never let a name-only lookup undo a conflicting flag in the verified roster.
        wanted = {name: sport for name, sport in sources.head_requests(matches).items() if name not in roster}
        if wanted:
            result = load("match-heads", "heads", {"players": sorted(wanted.items())},
                          lambda ctx: sources.fetch_heads(wanted, ctx), sources.valid_heads)
            model["heads"].update({player: url for player, url in ((result.get("data") or {}).get("heads") or {}).items()
                                   if player in wanted and sources.safe_head(url)})

    # --- 湾区之窗's frames --------------------------------------------------------------------------

    @staticmethod
    def _read_index(directory):
        try:
            data = json.loads((directory / "frames.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        data = data if isinstance(data, dict) else {}
        frames = data.get("frames") if isinstance(data.get("frames"), dict) else {}
        shown = data.get("shown") if isinstance(data.get("shown"), list) else []
        return {"frames": {str(key): value for key, value in frames.items() if isinstance(value, dict)},
                "shown": [str(item) for item in shown]}

    def _fetch_frame(self, view, directory, index, now, slot, *, http, context):
        """Ask ``view``'s camera for its still. A usable view replaces the kept one; an unusable
        one (dark, fog, a notice card) only records why, and the last good view stays on disk."""
        entry = dict(index["frames"].get(view["id"]) or {})
        entry.update({"slot": slot, "fault": "unreachable"})
        try:
            request = {"timeout": 7, "max_bytes": FRAME_LIMITS.max_bytes, "context": context,
                       "headers": {"User-Agent": sources.USER_AGENT}, "allow_redirects": False}
            if view["kind"] == "alert":
                # The camera's latest-frame address answers 302 to its dated JPEG: one hop, same host.
                request.update(allow_redirects=True,
                               hooks={"response": sources.same_host_redirects(sources.ALERT_HOST)})
            response = http.request_bytes("GET", view["url"], **request)
            if view["kind"] == "alert" and urlsplit(str(response.url)).hostname != sources.ALERT_HOST:
                raise ValueError("camera frame came from another host")
            with safe_open_image(response.data, limits=FRAME_LIMITS) as source, closing(source.convert("RGB")) as rgb:
                window = sources.view_window(rgb, view)
            with closing(window):
                window.thumbnail(FRAME_PIXELS, Image.Resampling.LANCZOS)
                taken = sources.frame_taken(view, response.url, response.headers)
                age = (now - taken).total_seconds() if taken else 0
                entry["fault"] = "old" if age > sources.FRAME_FRESH_SECONDS else sources.frame_fault(window)
                if not entry["fault"]:
                    output = BytesIO()
                    window.save(output, format="JPEG", quality=88)
                    context.raise_if_cancelled()
                    cache_namespace_for_directory(directory, FRAME_BUDGET).put_bytes(f"{view['id']}.jpg", output.getvalue())
                    entry["taken"] = (taken or now).astimezone(timezone.utc).isoformat()
        except TaskCancelled:
            raise
        except (HttpClientError, OSError, ValueError, RuntimeError) as exc:
            logger.warning("窗外此刻 camera %s unavailable (%s)", view["id"], type(exc).__name__)
        index["frames"][view["id"]] = entry
        return entry

    @staticmethod
    def _open_frame(view, directory, entry):
        """The kept view of ``view`` as a picture, counted as in use; None without a readable file."""
        path = directory / f"{view['id']}.jpg"
        try:
            if not entry.get("taken") or path.is_symlink() or not path.is_file():
                return None
            with safe_open_image(path, limits=KEPT_LIMITS) as source:
                image = source.convert("RGB")
        except (OSError, ValueError):
            return None
        try:
            cache_namespace_for_directory(directory, FRAME_BUDGET).get_path(path.name)
        except (OSError, ValueError, CacheError):
            pass  # the picture is in hand; only its place in the queue was not moved
        return image

    def _frames(self, now, slot, *, allow_network, context):
        """Up to three views for 湾区之窗, the lead first: [{"view", "image", "taken", "live"}].

        With the network each view in this slot's order is asked until three are usable (or the
        refresh has asked enough cameras); without it the views shown last are drawn again. With
        nothing usable now, the newest good view on disk stands in, marked not live.
        """
        directory = self._cache_subdir("frames")
        index = self._read_index(directory)
        views = sources.load_views()
        by_id = {view["id"]: view for view in views}
        if allow_network:
            order = sources.view_order(views, slot, sources.is_night(now))
        else:
            order = [by_id[name] for name in index["shown"] if name in by_id]
        http = get_http_client()
        frames, asked, changed = [], 0, False
        with ExitStack() as cleanup:
            for view in order:
                if len(frames) >= FRAMES_SHOWN:
                    break
                entry = index["frames"].get(view["id"]) or {}
                if (allow_network and entry.get("slot") != slot and asked < FRAME_FETCHES
                        and context.remaining_seconds() >= MIN_SECONDS_PER_FRAME):
                    asked += 1
                    entry = self._fetch_frame(view, directory, index, now, slot, http=http, context=context)
                    changed = True
                if allow_network and (entry.get("slot") != slot or entry.get("fault")):
                    continue
                image = self._open_frame(view, directory, entry)
                if image is not None:
                    cleanup.callback(image.close)
                    frames.append({"view": view, "image": image, "taken": entry.get("taken")})
            if not frames:
                # Nothing to show from now: the newest good view kept, with the time it was taken.
                kept = sorted(((entry.get("taken") or "", name) for name, entry in index["frames"].items()
                               if name in by_id and entry.get("taken")), reverse=True)
                for _taken, name in kept:
                    image = self._open_frame(by_id[name], directory, index["frames"][name])
                    if image is not None:
                        cleanup.callback(image.close)
                        frames.append({"view": by_id[name], "image": image, "taken": index["frames"][name]["taken"]})
                        break
            for frame in frames:
                taken = sources.parse_time(frame["taken"])
                frame["live"] = taken is not None and (now - taken).total_seconds() <= sources.FRAME_FRESH_SECONDS
            shown = [frame["view"]["id"] for frame in frames]
            if allow_network and (changed or shown != index["shown"]):
                index["shown"] = shown
                index["frames"] = {name: entry for name, entry in index["frames"].items() if name in by_id}
                try:
                    atomic_write_json(directory / "frames.json", index)
                except OSError as exc:
                    logger.warning("窗外此刻 frame index not saved: %s", exc)
            cleanup.pop_all()
        return frames

    # --- pictures ------------------------------------------------------------------------------------

    def arena_images(self, model, *, allow_network, context, reserve_seconds=0):
        """Only the chosen matches' badges and portraits. The caller owns the returned pictures."""
        options = {"http": get_http_client(), "context": context, "user_agent": sources.USER_AGENT,
                   "cached_only": not allow_network, "render_reserve_seconds": reserve_seconds}
        art = self._cache_subdir("art")
        badges = [match.get(side) for match in model["matches"] for side in ("home_badge", "away_badge")]
        with collect_thumbnails() as images:
            images.update(load_thumbnails([url for url in badges if url], art, size=BADGE_PIXELS, budget=ART_BUDGET,
                                          keep_alpha=True, safe_url=sources.safe_match_image, max_bytes=256 * 1024, **options))
            scorers = [url for detail in model.get("details", {}).values()
                       for scorer in (detail.get("scorers") or {}).values()
                       if (url := sources.safe_match_image(scorer.get("icon"))) and url not in badges]
            images.update(load_thumbnails(scorers, art, size=BADGE_PIXELS, budget=ART_BUDGET,
                                          keep_alpha=True, safe_url=sources.safe_match_image, max_bytes=256 * 1024,
                                          revalidate_seconds=DAY, **options))
            heads = list(dict.fromkeys((model.get("heads") or {}).values()))
            if heads:
                from . import player_photos

                def safe_portrait(url):
                    return player_photos.safe_photo(url) or sources.safe_head(url)

                # Preserve native PNG cutouts. Keep Wikimedia JPEGs in their existing RGB cache.
                transparent = {url for url in heads if player_photos.safe_photo(url) or
                               (sources.safe_head(url) and urlsplit(url).path.lower().endswith(".png"))}
                for alpha in (True, False):
                    urls = [url for url in heads if (url in transparent) == alpha]
                    if urls:
                        images.update(load_thumbnails(urls, art, size=HEAD_PIXELS, budget=ART_BUDGET,
                                                      safe_url=safe_portrait,
                                                      keep_alpha=alpha, max_bytes=256 * 1024,
                                                      revalidate_seconds=DAY, **options))
            portrait_cutouts.apply_cutouts(images, [url for url in heads + scorers if url not in badges],
                                           art.parent / "portrait_masks", allow_network=allow_network,
                                           context=context, reserve_seconds=reserve_seconds)
        return images

    def _images(self, model, now, *, allow_network, context):
        """{address: picture} for the crests, covers, the story's photo and the snow map the page
        is about to draw. One that does not load only leaves its place without a picture."""
        options = {"http": get_http_client(), "context": context, "user_agent": sources.USER_AGENT,
                   "cached_only": not allow_network}
        art = self._cache_subdir("art")
        with collect_thumbnails() as images:
            images.update(self.arena_images(model, allow_network=allow_network, context=context, reserve_seconds=1))
            covers = [play.get("cover") for play in model["plays"].values() if sources.on_air(play, now)]
            images.update(load_thumbnails([url for url in covers if url], art, size=COVER_PIXELS, budget=ART_BUDGET,
                                          safe_url=sources.safe_cover, max_bytes=768 * 1024, **options))
            photo = model["stories"][0].get("image") if model["stories"] else None
            if photo:
                images.update(load_thumbnails([photo], art, size=PHOTO_PIXELS, budget=ART_BUDGET,
                                              safe_url=sources.safe_eater_image, max_bytes=512 * 1024, **options))
            # The newest snow map that exists: today's is published some hours into the (UTC) day.
            for url in sources.snow_map_urls(now):
                found = load_thumbnails([url], self._cache_subdir("map"), size=MAP_PIXELS, budget=MAP_BUDGET,
                                        safe_url=sources.safe_snow_map, max_bytes=256 * 1024, **options)
                if found:
                    images["snow_map"] = found[url]
                    break
        return images

    @staticmethod
    def _model(payload, now):
        """What the feeds at hand say, before any picture is fetched."""
        def data(result):
            return result.get("data") or {}

        def cache_label(result):
            if result.get("state") != STALE_CACHE:
                return ""
            taken = sources.parse_time(result.get("fetched_at"))
            return "缓存 " + render.clock_label(taken.astimezone(now.tzinfo), now) if taken else "缓存"

        matches = sources.pick_matches({key: data(result).get("matches") or []
                                        for key, result in payload["matches"].items()}, now)
        for match in matches:
            match["cache_label"] = cache_label(payload["matches"][match["competition"]])
        plays = {station: {**data(result), "cache_label": cache_label(result)} for station, result in payload["radio"].items()
                 if sources.valid_play(data(result))}
        inspections = payload["inspections"]
        return {"matches": matches, "plays": plays, "stories": data(payload["eater"]).get("items") or [],
                "trucks": data(payload["trucks"]) if payload["trucks"].get("state") != UNAVAILABLE else None,
                "inspections": data(inspections).get("items") or [],
                "inspection_status": "暂无数据" if inspections.get("state") == UNAVAILABLE else cache_label(inspections),
                "danger": data(payload["danger"]) if payload["danger"].get("state") != UNAVAILABLE else None,
                "forecast": data(payload["forecast"]), "snow": data(payload["snotel"]).get("stations") or [],
                "snowfall": data(payload["snowfall"]) if sources.valid_snowfall(data(payload["snowfall"])) else None,
                "details": {}, "heads": {}}

    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        settings = dict(settings or {})
        settings["_inkypi_theme"] = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        cache_only = any(coerce_bool(settings.get(key), default=False)
                         for key in ("_theme_render_only", "_cached_render_only", "cached_render_only"))
        parent = task_context_or_default(timeout_seconds=TASK_SECONDS)
        context = TaskContext(parent.cancel_event, min(parent.deadline_monotonic, parent.clock() + TASK_SECONDS),
                              parent.clock)
        now = sources.local_now(zone=self._zone(device_config))
        slot = int(time.time() // SLOT_SECONDS)
        _checkpoint(context)
        payload = self._payload(settings, now, allow_network=not cache_only, context=context)
        model = self._model(payload, now)
        _checkpoint(context)
        self._match_extras(settings, model, now, allow_network=not cache_only, context=context)
        _checkpoint(context)
        frames = self._frames(now, slot, allow_network=not cache_only, context=context)
        images = {}
        try:
            images = self._images(model, now, allow_network=not cache_only, context=context)
            _checkpoint(context)
            model["frames"] = frames
            model["slot"] = slot
            image = render.render_page(self.get_dimensions(device_config), model, settings, now, images)
        finally:
            for picture in [*images.values(), *(frame["image"] for frame in frames)]:
                picture.close()
        _checkpoint(context)
        # 湾区之窗 counts as live with a current view on it, as stale with only an old one.
        current = FRESH_CACHE if cache_only else LIVE
        window = {"state": current if frames and frames[0]["live"] else STALE_CACHE if frames else UNAVAILABLE}
        return attach_source_provenance(image, combined_provenance([*payload["results"], window]), detail=PLUGIN_ID)
