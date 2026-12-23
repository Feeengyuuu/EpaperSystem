"""世界赔率榜: what the prediction markets make of people and events. Polymarket's busiest question of the
day leads with its outcomes' whole race, each subject's busiest beneath it, and the questions whose odds
moved most in a month stand on the right. The odds of money itself are on 资金雷达.
"""

from __future__ import annotations

import logging

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import Source, SourceBook, combined_provenance
from runtime.long_task_executor import (
    current_instance_identity, current_instance_identity_validator, task_context_or_default,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext
from utils.app_utils import coerce_bool, get_available_font_names
from utils.cache_manager import CacheBudget
from utils.http_client import get_http_client
from utils.remote_thumbnails import load_thumbnails

from . import sources


logger = logging.getLogger(__name__)
PLUGIN_ID = "world_odds"
CACHE_SCHEMA = 1
# The events, the movers and their dozen histories, with room for yesterday's tokens.
CACHE_BUDGET = CacheBudget(7 * 86400, 40, 3 * 1024 * 1024)
# The events' cache file keeps the name of the tags it first held: a new one would leave the page without
# odds until its next refresh.
EVENTS_IDENTITY = {"tags": ["politics", "geopolitics", "economy", "tech", "crypto"]}
DEFAULT_FONT = "Microsoft YaHei"
TASK_SECONDS = 50
# Prices move through the day; a reading still shows the shape of the odds for two.
FRESH_SECONDS = 30 * 60
USABLE_SECONDS = 2 * 86400
# The daily histories gain one point a day.
HISTORY_FRESH_SECONDS = 3 * 3600
MOVERS_FRESH_SECONDS = 3600
COVERS_FRESH_SECONDS = 7 * 86400
# The pictures fill the questions' boxes, the lead's 510 px wide; a page holds about two dozen.
PICTURE_PIXELS = (512, 512)
PICTURE_BUDGET = CacheBudget(max_bytes=12 * 1024 * 1024, max_files=72, max_age_seconds=14 * 86400)
# The lead's likeliest outcomes, whose whole race the page charts, and the movers it lists.
CHARTED_OUTCOMES = 4
SHOWN_MOVERS = 5


def _checkpoint(context):
    context.raise_if_cancelled()
    identity = current_instance_identity()
    validator = current_instance_identity_validator()
    if identity is not None and validator is not None and not validator(identity):
        raise TaskCancelled("世界赔率榜 instance changed during refresh")


class WorldOdds(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    def _cache_root(self):
        return self.cache_dir(env_var="WORLD_ODDS_CACHE_DIR", leaf="cache", create=True, strip=True)

    def _cache_subdir(self, name):
        path = self._cache_root() / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _payload(self, settings, now, *, allow_network, context):
        force = allow_network and coerce_bool(settings.get("forceRefresh"), default=False)
        book = SourceBook(self._cache_subdir("sources"), CACHE_BUDGET, schema=CACHE_SCHEMA, max_bytes=512 * 1024,
                          checkpoint=_checkpoint)

        def load(name, identity, fetch, fresh_seconds, validate, timeout_seconds):
            return book.load(Source(name, identity, fetch, fresh_seconds=fresh_seconds, usable_seconds=USABLE_SECONDS,
                                    validate=validate, timeout_seconds=timeout_seconds),
                             now, allow_network=allow_network, context=context, force=force)

        polymarket = load("polymarket", EVENTS_IDENTITY, sources.fetch_polymarket, FRESH_SECONDS,
                          sources.valid_polymarket, 30)
        lead, tiles = sources.lead_and_categories(sources.quoted_events(polymarket.get("data")))
        # The movers and the histories are extras: without one its line or column is left out, and none
        # of them makes the page stale.
        listed = load("movers", {"order": "month"}, sources.fetch_movers, MOVERS_FRESH_SECONDS, sources.valid_movers, 15)
        shown = {event["id"] for event in [lead, *tiles] if event}
        movers = [mover for mover in sources.readable_movers(listed.get("data"))
                  if mover.get("event") not in shown][:SHOWN_MOVERS]
        wanted = [(outcome.get("token"), "max") for outcome in ((lead or {}).get("outcomes") or [])[:CHARTED_OUTCOMES]]
        wanted += [(subject.get("token"), "1m") for subject in [*(tile["outcomes"][0] for tile in tiles), *movers]]
        histories = {}
        for token, span in dict.fromkeys(pair for pair in wanted if pair[0]):
            result = load("history", {"token": token, "span": span},
                          lambda ctx, token=token, span=span: sources.fetch_history(token, span, ctx),
                          HISTORY_FRESH_SECONDS, sources.valid_history, 8)
            points = (result.get("data") or {}).get("points")
            if points:
                histories[token] = points
        works = sources.works_named([lead, *tiles], 2)
        if works:
            found = load("covers", {"names": works}, lambda ctx: sources.fetch_covers(works, ctx), COVERS_FRESH_SECONDS,
                         sources.valid_covers, 8)
            covers = (found.get("data") or {}).get("covers") or {}
            for event in [lead, *tiles]:
                for outcome in (event or {}).get("outcomes") or []:
                    if not outcome.get("image") and outcome["name"] in covers:
                        outcome.update(image=covers[outcome["name"]], poster=True)
        return {"polymarket": polymarket, "lead": lead, "tiles": tiles, "movers": movers, "histories": histories,
                "provenance": combined_provenance([polymarket])}

    def _images(self, payload, *, allow_network, context):
        """{url: picture} of the questions and of the outcomes the page names (a portrait, a party's or
        company's mark). An original too large to read is fetched in the site's own 600 px copy."""
        lead, tiles = payload["lead"], payload["tiles"]
        urls = [event.get("image") for event in [lead, *tiles, *payload["movers"]] if event]
        urls += [outcome.get("image") for event, count in [(lead, CHARTED_OUTCOMES), *((tile, 2) for tile in tiles)]
                 if event for outcome in event["outcomes"][:count]]
        urls = list(dict.fromkeys(url for url in map(sources.safe_image_url, urls) if url))

        def load(addresses, safe_url, cached_only):
            return load_thumbnails(addresses, self._cache_subdir("pictures"), cached_only=cached_only, size=PICTURE_PIXELS,
                                   http=get_http_client(), context=context, safe_url=safe_url, budget=PICTURE_BUDGET,
                                   user_agent=sources.USER_AGENT, keep_alpha=True)

        copies = {url: copy for url in urls if (copy := sources.small_copy_url(url))}
        # An original once found too large is not asked for again while its copy is kept.
        small = load(copies.values(), sources.safe_copy_url, True)
        images = {}
        try:
            images = load([url for url in urls if copies.get(url) not in small], sources.safe_image_url, not allow_network)
            left = [url for url in urls if url not in images]
            if allow_network and left:
                for picture in small.values():
                    picture.close()
                small = {}
                small = load([copies[url] for url in left if url in copies], sources.safe_copy_url, False)
        except BaseException:
            for picture in [*images.values(), *small.values()]:
                picture.close()
            raise
        return {**images, **{url: small[copies[url]] for url in urls if url not in images and copies.get(url) in small}}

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
        payload = self._payload(settings, now, allow_network=not cache_only, context=context)
        images = self._images(payload, allow_network=not cache_only, context=context)
        try:
            image = render_page(self.get_dimensions(device_config), payload, settings, now, images)
        finally:
            for picture in images.values():
                picture.close()
        _checkpoint(context)
        return attach_source_provenance(image, payload["provenance"], detail=PLUGIN_ID)
