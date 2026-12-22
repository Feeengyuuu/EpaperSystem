"""世界赔率榜: what the prediction markets are pricing. Polymarket's busiest event of the day
leads with its outcomes, each category's busiest beneath it; Kalshi's US-economy markets (the
Fed's next decision, recession, CPI, GDP, jobs, gas and the S&P's year end) fill the right side.
"""

from __future__ import annotations

import logging

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import FRESH_CACHE, LIVE, STALE_CACHE, Source, SourceBook, combined_provenance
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
# Polymarket, Kalshi, two week charts and two month sparklines, with room for yesterday's tokens.
CACHE_BUDGET = CacheBudget(7 * 86400, 12, 2 * 1024 * 1024)
DEFAULT_FONT = "Microsoft YaHei"
TASK_SECONDS = 50
# Prices move through the day; a reading still shows the shape of the odds for two.
FRESH_SECONDS = 30 * 60
USABLE_SECONDS = 2 * 86400
# A month of daily closes gains one point a day.
SPARK_FRESH_SECONDS = 3 * 3600
THUMB_PIXELS = (320, 320)
# The lead's likeliest outcomes whose week of prices the page charts.
CHARTED_OUTCOMES = 2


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

        def fetch_kalshi(ctx):
            return sources.carry_failed_series(sources.fetch_kalshi(ctx), kept, now, USABLE_SECONDS)

        kalshi = Source("kalshi", {"series": [row[0] for row in sources.KALSHI_SERIES]}, fetch_kalshi,
                        fresh_seconds=FRESH_SECONDS, usable_seconds=USABLE_SECONDS,
                        validate=sources.valid_kalshi, timeout_seconds=30)
        kept = book.read(kalshi)
        results = {
            "polymarket": book.load(Source("polymarket", {"tags": list(sources.CATEGORIES)}, sources.fetch_polymarket,
                                           fresh_seconds=FRESH_SECONDS, usable_seconds=USABLE_SECONDS,
                                           validate=sources.valid_polymarket, timeout_seconds=30),
                                    now, allow_network=allow_network, context=context, force=force),
            "kalshi": book.load(kalshi, now, allow_network=allow_network, context=context, force=force, kept=kept),
        }
        lead, tiles = sources.lead_and_categories(sources.quoted_events(results["polymarket"].get("data")))
        histories = {}
        history_delayed = False
        for outcome in ((lead or {}).get("outcomes") or [])[:CHARTED_OUTCOMES]:
            token = outcome.get("token")
            if not token:
                continue
            result = book.load(Source("history", {"token": token}, lambda ctx, token=token: sources.fetch_history(token, ctx),
                                      fresh_seconds=FRESH_SECONDS, usable_seconds=USABLE_SECONDS,
                                      validate=sources.valid_history, timeout_seconds=10),
                               now, allow_network=allow_network, context=context, force=force)
            if (result.get("data") or {}).get("points"):
                histories[token] = result["data"]["points"]
                history_delayed |= result["state"] == STALE_CACHE
        data = results["kalshi"].get("data") or {}
        board = {series: row for series, row in sources.quoted_board(data).items()
                 if sources.row_usable(row, now, USABLE_SECONDS)}
        if board:
            dropped = data["board"].keys() - board.keys()
            failed = data.get("failed_series")
            if isinstance(failed, list):
                dropped.update(key for key in failed if isinstance(key, str))
            results["kalshi"]["data"] = {**data, "board": board, "failed_series": sorted(dropped)}
            if dropped and results["kalshi"]["state"] in (LIVE, FRESH_CACHE):
                # A board with an old or missing row is not a live one.
                results["kalshi"]["state"] = STALE_CACHE
        return {**results, "lead": lead, "tiles": tiles, "histories": histories, "board": board,
                "history_delayed": history_delayed,
                "sparks": self._sparks(book, board, now, allow_network=allow_network, context=context, force=force),
                "provenance": combined_provenance(results.values())}

    @staticmethod
    def _sparks(book, board, now, *, allow_network, context, force):
        """A month of daily odds for the board's headline markets (the Fed's likeliest decision,
        CPI's pivot threshold): {series: {"points", "ticker", ...}}; a series without them is left out."""
        sparks = {}
        for series in sources.SPARK_SERIES:
            market = sources.spark_market(series, board.get(series))
            if market is None:
                continue
            result = book.load(Source("candles", {"series": series, "ticker": market["ticker"]},
                                      lambda ctx, series=series, ticker=market["ticker"]: sources.fetch_candles(
                                          series, ticker, ctx, now),
                                      fresh_seconds=SPARK_FRESH_SECONDS, usable_seconds=USABLE_SECONDS,
                                      validate=sources.valid_history, timeout_seconds=10),
                               now, allow_network=allow_network, context=context, force=force)
            points = (result.get("data") or {}).get("points")
            if points:
                sparks[series] = {**market, "points": points}
        return sparks

    def _images(self, payload, *, allow_network, context):
        """The events' pictures, and their shown outcomes' own (a portrait, a party's or company's mark)."""
        urls = [event.get("image") for event in [payload["lead"], *payload["tiles"]] if event]
        urls += [outcome.get("image") for outcome in ((payload["lead"] or {}).get("outcomes") or [])]
        urls += [outcome.get("image") for tile in payload["tiles"] for outcome in tile["outcomes"][:2]]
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
