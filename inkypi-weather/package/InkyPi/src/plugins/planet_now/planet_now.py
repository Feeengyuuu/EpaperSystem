"""环球此刻 (Planet Now): the sky over the Bay, California's grid, America's searches and space."""

from __future__ import annotations

import logging

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import FRESH_CACHE, LIVE, STALE_CACHE, UNAVAILABLE, Source, SourceBook
from plugins.base_plugin.source_book import combined_provenance, parse_utc
from runtime.long_task_executor import (
    current_instance_identity, current_instance_identity_validator, task_context_or_default,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
from utils.app_utils import coerce_bool, get_available_font_names
from utils.cache_manager import CacheBudget, CacheError
from utils.http_client import get_http_client
from utils.remote_thumbnails import load_thumbnails

from . import publisher_icons, sources


logger = logging.getLogger(__name__)
PLUGIN_ID = "planet_now"
CACHE_SCHEMA = 1
CACHE_BUDGET = CacheBudget(30 * 86400, 24, 2 * 1024 * 1024)
DEFAULT_FONT = "Microsoft YaHei"
TASK_SECONDS = 50
MINUTE, HOUR, DAY = 60, 3600, 86400
# Perseverance's raw-image feed is asked again this often, so photos downlinked during the day
# (once or twice a sol) reach the page within a couple of hours.
MARS_REFRESH = 2 * HOUR
# That feed is slow when NASA's CDN holds no copy (14 to 18 s): it is asked last, after every other
# feed has had its turn, and may take this long as long as the page's pictures keep their reserve.
MARS_SECONDS, MARS_PICTURE_RESERVE = 32, 8
# The crew wall has room for this many portraits.
CREW_PORTRAITS = 12
# The search pictures, the Wikipedia thumbnail and the crew portraits are drawn 22 to 24 px
# square: they are kept about three times that on the shorter side instead of at the photo size.
SMALL_PICTURE = (128, 96)
# The page counts as live from its three main feeds; the rest (rain, Earth, Wikipedia, Apple,
# Mars, the ISS, the crews in orbit) only fill in, so one of them lagging does not mark the page stale.
CORE_FEEDS = ("grid", "goes", "trends")
# NASA Earth Observatory's image is optional; leave time for the page's pictures.
EARTH_PHOTO_SECONDS, EARTH_PHOTO_RESERVE = 8, 12
EARTH_THUMBNAIL_SECONDS, RENDER_RESERVE_SECONDS = 7, 4


def _checkpoint(context):
    context.raise_if_cancelled()
    identity = current_instance_identity()
    validator = current_instance_identity_validator()
    if identity is not None and validator is not None and not validator(identity):
        raise TaskCancelled("Planet Now instance changed during refresh")


def _record_photo_health(book, payload, now, context):
    """Only provider attempts affect the streak. Redraws, skipped fetches and thumbnail hits do not."""
    attempts = {name: payload[name] for name in ("earth_photo", "mars")
                if payload[name].get("state") in (LIVE, STALE_CACHE, UNAVAILABLE)
                and payload[name].get("error") not in ("deadline_budget", "no_cache", "backoff")}
    if not attempts:
        return
    spec = Source("photo_health", {"v": 1}, None, fresh_seconds=0, usable_seconds=30 * DAY)
    status = (book.read(spec) or {}).get("data") or {}
    for name, result in attempts.items():
        old = status.get(name)
        old = old if isinstance(old, dict) else {}
        count = old.get("consecutive_failures")
        count = count if type(count) is int and count >= 0 else 0
        last = result.get("fetched_at") or old.get("last_success_at")
        success = result["state"] == LIVE
        status[name] = {"consecutive_failures": 0 if success else count + 1,
                        "last_success_at": last if parse_utc(last) else None,
                        "last_error": "" if success else result.get("error") or "unknown"}
        logger.info("Planet Now feed=%s consecutive_failures=%d last_success_at=%s last_error=%s",
                    name, status[name]["consecutive_failures"], status[name]["last_success_at"],
                    status[name]["last_error"] or "-")
    _checkpoint(context)
    try:
        book.write(spec, {"schema": book.schema, "identity": dict(spec.identity),
                          "fetched_at": now.isoformat(), "data": status})
    except (OSError, ValueError, CacheError) as exc:
        logger.warning("Planet Now photo status unavailable (%s)", type(exc).__name__)


def _earth_thumbnail(url, directory, *, allow_network, context):
    def load(cached_only, task):
        return load_thumbnails([url], directory, http=get_http_client(), context=task, cached_only=cached_only,
                               safe_url=sources.safe_image_url, user_agent=sources.USER_AGENT)

    if not allow_network:
        return load(True, context)
    _checkpoint(context)
    if context.remaining_seconds() < EARTH_THUMBNAIL_SECONDS + RENDER_RESERVE_SECONDS:
        return load(True, context)
    child = TaskContext(context.cancel_event,
                        min(context.deadline_monotonic - RENDER_RESERVE_SECONDS,
                            context.clock() + EARTH_THUMBNAIL_SECONDS), context.clock)
    try:
        return load(False, child)
    except TaskDeadlineExceeded:
        # A short image request (including Retry-After) may expire while the page still has time.
        # True parent cancellation/expiry must still propagate; otherwise keep any cached picture.
        _checkpoint(context)
        logger.warning("Planet Now Earth thumbnail exceeded its request budget")
        return load(True, context)


class PlanetNow(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    def _book(self):
        directory = self.cache_dir(env_var="PLANET_NOW_CACHE_DIR", leaf="sources", create=True, strip=True)
        return SourceBook(directory, CACHE_BUDGET, schema=CACHE_SCHEMA, max_bytes=256 * 1024, checkpoint=_checkpoint)

    @staticmethod
    def _load_wiki(book, now, *, allow_network, context, force):
        """Wikipedia's most-read list, which changes once a day: a reading from today's feed is
        kept until the date changes. Before that the feed is asked again every six hours, and only
        for the days after the reading already kept."""
        def spec(fresh, kept=None):
            return Source("wiki", {"v": 1}, lambda ctx: sources.fetch_wiki(now, ctx, kept), fresh_seconds=fresh,
                          usable_seconds=4 * DAY, validate=sources.valid_wiki, timeout_seconds=12)

        kept = None
        if allow_network and not force:
            reading = book.load(spec(DAY), now, allow_network=False, context=context)
            kept = reading.get("data") or None
            if reading.get("state") == FRESH_CACHE and sources.wiki_is_todays(kept, now):
                return reading
        return book.load(spec(6 * HOUR, kept), now, allow_network=allow_network, context=context, force=force)

    def _refresh(self, settings, now, *, allow_network, context):
        force = allow_network and coerce_bool(settings.get("forceRefresh"), default=False)
        book = self._book()

        def load(name, fetch, fresh, usable, validate, timeout=12, *, upgrade=False, reserve=4.0, version=1):
            return book.load(Source(name, {"v": version}, fetch, fresh_seconds=fresh, usable_seconds=usable,
                                    validate=validate, timeout_seconds=timeout, min_remaining_seconds=reserve),
                             now, allow_network=allow_network, context=context, force=force or upgrade)

        payload = {
            "grid": load("grid", sources.fetch_grid, 10 * MINUTE, 6 * HOUR, sources.valid_grid),
            # CAISO's summary only adds to the grid card: status, CO2 intensity, batteries.
            "grid_stats": load("grid_stats", sources.fetch_grid_stats, 10 * MINUTE, 3 * HOUR,
                               sources.valid_grid_stats, timeout=8),
            "goes": load("goes", sources.fetch_goes, 20 * MINUTE, 6 * HOUR, sources.valid_goes, timeout=15),
            "rain": load("rain", sources.fetch_rain, 10 * MINUTE, 3 * HOUR, sources.valid_rain),
            "epic": load("epic", sources.fetch_epic, 6 * HOUR, 4 * DAY, sources.valid_epic),
            # The other side of the planet, only while it is in daylight there (visible light): by
            # night in Asia the feed is not asked and NASA's whole Earth keeps the place.
            "himawari": load("himawari", sources.fetch_himawari if sources.himawari_lit(now) >= sources.HIMAWARI_MIN_LIT
                             else None, 30 * MINUTE, 2 * HOUR, sources.valid_himawari, timeout=10),
            "trends": load("trends", sources.fetch_trends, HOUR, DAY, sources.valid_trends),
            "wiki": self._load_wiki(book, now, allow_network=allow_network, context=context, force=force),
            "apple": load("apple", sources.fetch_apple, 12 * HOUR, 4 * DAY, sources.valid_apple),
            # The ISS's orbit, not its position: CelesTrak renews the elements a few times a day and
            # asks that they be fetched no more often than that; a week-old set still places the
            # station within a few degrees.
            "iss": load("iss_elements", sources.fetch_iss_elements, 6 * HOUR, 7 * DAY, sources.valid_iss_elements,
                        timeout=8),
            # Version 2 of the kept list carries each person's Wikipedia portrait.
            "people": load("people", sources.fetch_people, 6 * HOUR, 7 * DAY, sources.valid_people, version=2),
            "fireballs": load("fireballs", sources.fetch_fireballs, 6 * HOUR, 7 * DAY, sources.valid_fireballs),
            "exoplanets": load("exoplanets", sources.fetch_exoplanets, 7 * DAY, 60 * DAY,
                               sources.valid_exoplanets),
            "earth_photo": load("earth_photo", sources.fetch_earth_photo, 6 * HOUR, 4 * DAY,
                                sources.valid_earth_photo, timeout=EARTH_PHOTO_SECONDS, reserve=EARTH_PHOTO_RESERVE),
        }

        def load_mars(upgrade=False):
            # The feeds are asked one after another, each inside its own slice of the page's time:
            # the slow one goes last so its wait is never taken from another feed's turn.
            seconds = MARS_SECONDS
            if allow_network:
                seconds = max(1.0, min(seconds, context.remaining_seconds() - MARS_PICTURE_RESERVE))
            return load("mars", sources.fetch_mars, MARS_REFRESH, 4 * DAY, sources.valid_mars, timeout=seconds,
                        upgrade=upgrade, reserve=MARS_PICTURE_RESERVE + 4.0)

        payload["mars"] = load_mars()
        elements = payload["iss"]["data"]
        # Where the station is at this drawing, live or from the cache alike.
        payload["iss"] = {**payload["iss"], "data": sources.iss_position(elements, now) if elements else {}}
        old_mars = payload["mars"]["data"] or {}
        if (allow_network and payload["mars"].get("state") == FRESH_CACHE
                and old_mars.get("image") and not isinstance(old_mars.get("photos"), list)):
            # Upgrade an existing single-photo cache on the next real refresh,
            # keeping SourceBook's old-photo fallback if NASA is unavailable.
            payload["mars"] = load_mars(upgrade=True)
        if allow_network:
            _record_photo_health(book, payload, now, context)
        trends = (payload["trends"]["data"] or {}).get("items") or []
        wiki = (payload["wiki"]["data"] or {}).get("articles") or []
        small = [item.get("picture") for item in trends[:5]]
        small += [wiki[0].get("thumbnail")] if wiki else []
        mars = payload["mars"]["data"] or {}
        photos = mars.get("photos")
        photos = photos if isinstance(photos, list) and photos else [mars]
        urls = [photo.get("image") for photo in photos[:3] if isinstance(photo, dict)]
        crew = [person for station in (payload["people"]["data"] or {}).get("stations") or []
                for person in station.get("crew") or []][:CREW_PORTRAITS]
        small += [person.get("image") for person in crew]
        earth_photo = (payload["earth_photo"]["data"] or {}).get("image")
        directory = self.cache_dir(env_var="PLANET_NOW_CACHE_DIR", leaf="pictures", create=True, strip=True)
        images = load_thumbnails(urls, directory, http=get_http_client(), context=context, cached_only=not allow_network,
                                 safe_url=sources.safe_image_url, user_agent=sources.USER_AGENT)

        def add_small(wanted):
            try:
                images.update(load_thumbnails(wanted, directory, http=get_http_client(), context=context,
                                              cached_only=not allow_network, safe_url=sources.safe_image_url,
                                              user_agent=sources.USER_AGENT, size=SMALL_PICTURE))
            except TaskCancelled:
                for picture in images.values():
                    picture.close()
                raise

        if any(small):
            add_small(small)
        # A crew member whose listed picture did not come (a deleted Commons file) is shown by their
        # Wikipedia article's.
        spare = [person["portrait"] for person in crew
                 if person.get("portrait") and sources.safe_image_url(person.get("image")) not in images]
        if spare:
            add_small(spare)
        if earth_photo and earth_photo not in images:
            try:
                # Keep this optional request separate so its timeout cannot close the main pictures.
                images.update(_earth_thumbnail(earth_photo, directory, allow_network=allow_network, context=context))
            except TaskCancelled:
                for picture in images.values():
                    picture.close()
                raise
        try:
            images.update(publisher_icons.load(
                trends, self.cache_dir(env_var="PLANET_NOW_CACHE_DIR", create=False, strip=True) / "publisher-icons",
                http=get_http_client(), context=context, allow_network=allow_network, now=now))
        except TaskCancelled:
            for picture in images.values():
                picture.close()
            raise
        # The whole-Earth disc on the sky card takes turns: Asia and the Pacific from Himawari, the
        # Americas from EPIC. Twenty-three minutes a turn does not fall in step with an hourly redraw.
        himawari = sources.himawari_shown(payload["himawari"].get("data"), now)
        epic = bool((payload["epic"].get("data") or {}).get("image"))
        payload["earth_disc"] = ("himawari" if himawari and (not epic or int(now.timestamp() // (23 * MINUTE)) % 2 == 0)
                                 else "epic")
        payload["provenance"] = combined_provenance([payload[name] for name in CORE_FEEDS])
        available = [photo for photo in photos[:3] if isinstance(photo, dict) and photo.get("image") in images]
        if allow_network:
            logger.info("Planet Now pictures available earth=%s mars=%d", earth_photo in images, len(available))
        # The Earth image of the day shares the photo slot with Mars, one turn in the rotation, once
        # its picture is at hand.
        turns = len(available) + (1 if earth_photo in images else 0)
        turn = int(now.timestamp() // (13 * MINUTE)) % turns if turns else 0
        payload["photo_slot"] = "earth" if turns and turn == len(available) else "mars"
        if available:
            # A normal refresh can change the photograph without adding panel writes
            # or depending on a new NASA feed response every time.
            # Thirteen minutes avoids an hourly scheduler repeatedly choosing the
            # same member of a three-photo pool (60 / 10 would alias exactly).
            selected = available[turn % len(available)]
            payload["mars"] = {**payload["mars"], "data": {**selected, "photos": available}}
        return payload, images

    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        from .render import render_page

        settings = dict(settings or {})
        settings["_inkypi_theme"] = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        cache_only = any(coerce_bool(settings.get(key), default=False)
                         for key in ("_theme_render_only", "_cached_render_only", "cached_render_only"))
        parent = task_context_or_default(timeout_seconds=TASK_SECONDS)
        context = TaskContext(parent.cancel_event, min(parent.deadline_monotonic, parent.clock() + TASK_SECONDS),
                              parent.clock)
        now = sources.local_now()
        _checkpoint(context)
        payload, images = self._refresh(settings, now, allow_network=not cache_only, context=context)
        try:
            image = render_page(self.get_dimensions(device_config), payload, settings, now, images)
            if not cache_only and payload.get("photo_slot") != "earth":
                # The web page's Mars slide show is laid over the Mars photo, not over the Earth's.
                from .mars_motion import publish_motion

                try:
                    publish_motion(self.cache_dir(leaf="mars-motion", create=True), image, payload, settings, now, images)
                except (TaskCancelled, TaskDeadlineExceeded):
                    raise
                except (OSError, ValueError, RuntimeError):
                    logger.warning("Planet Now web motion unavailable; retaining the static render", exc_info=True)
        finally:
            for picture in images.values():
                picture.close()
        _checkpoint(context)
        return attach_source_provenance(image, payload["provenance"], detail=PLUGIN_ID)
