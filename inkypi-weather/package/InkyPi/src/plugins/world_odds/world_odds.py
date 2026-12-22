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
THUMB_PIXELS = (320, 320)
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
        return {"polymarket": polymarket, "lead": lead, "tiles": tiles, "movers": movers, "histories": histories,
                "provenance": combined_provenance([polymarket])}

    def _images(self, payload, *, allow_network, context):
        """The questions' pictures, and the lead's outcomes' own (a portrait, a party's or company's mark)."""
        urls = [event.get("image") for event in [payload["lead"], *payload["tiles"]] if event]
        urls += [outcome.get("image") for outcome in ((payload["lead"] or {}).get("outcomes") or [])]
        urls += [mover.get("image") for mover in payload["movers"]]
        return load_thumbnails([url for url in urls if url], self._cache_subdir("pictures"),
                               cached_only=not allow_network, size=THUMB_PIXELS, http=get_http_client(),
                               context=context, safe_url=sources.safe_image_url, user_agent=sources.USER_AGENT,
                               keep_alpha=True)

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
