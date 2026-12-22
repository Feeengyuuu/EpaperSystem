"""Money Radar: FX, crypto, Treasury yields and macro with what prediction markets expect of them, plus
news, earnings and filings for holdings; extras.py feeds the panels that take turns and the slow figures."""

from __future__ import annotations

import logging
import os
import re

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import (
    FRESH_CACHE, LIVE, STALE_CACHE, UNAVAILABLE, Source, SourceBook, combined_provenance,
)
from plugins.context_cache import read_contexts
from runtime.long_task_executor import (
    current_instance_identity, current_instance_identity_validator, task_context_or_default,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext
from utils.app_utils import coerce_bool, get_available_font_names
from utils.cache_manager import CacheBudget

from . import extras, sources


logger = logging.getLogger(__name__)
PLUGIN_ID = "money_radar"
CACHE_SCHEMA = 1
# Room for the feeds, a week of Nasdaq calendar days (each kept to the holdings' rows) and the
# optional feeds with their note of failed tries.
CACHE_BUDGET = CacheBudget(30 * 86400, 60, 4 * 1024 * 1024)
# The quotes' cache file is still named by the symbols it first held: the S&P 500 joined them later, and
# a new name would leave the page without quotes until its next refresh.
MARKETS_IDENTITY = {"symbols": ["^IRX", "^FVX", "^TNX", "^TYX", "DX-Y.NYB", "GC=F"]}
DEFAULT_FONT = "Microsoft YaHei"
TASK_SECONDS = 45
# Allow a slow connection and a response inside the same quote deadline.
# Keep the original 8 s floor, leaving the remaining feeds and rendering
# their share when markets or the other quote has already taken a while.
QUOTE_MIN_SECONDS = 8
QUOTE_MAX_SECONDS = 15
AFTER_QUOTE_SECONDS = 18
PORTFOLIO_CONTEXT_MAX_AGE = 30 * 86400
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")


def _checkpoint(context):
    context.raise_if_cancelled()
    identity = current_instance_identity()
    validator = current_instance_identity_validator()
    if identity is not None and validator is not None and not validator(identity):
        raise TaskCancelled("Money Radar instance changed during refresh")


class MoneyRadar(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    def _book(self):
        directory = self.cache_dir(env_var="MONEY_RADAR_CACHE_DIR", leaf="sources", create=True, strip=True)
        return SourceBook(directory, CACHE_BUDGET, schema=CACHE_SCHEMA, max_bytes=512 * 1024,
                          checkpoint=_checkpoint, reserve_seconds=4)

    @staticmethod
    def _env_key(device_config, key):
        value = ""
        if device_config is not None and hasattr(device_config, "load_env_key"):
            try:
                value = device_config.load_env_key(key) or ""
            except Exception as exc:
                logger.warning("Could not load %s for Money Radar: %s", key, exc.__class__.__name__)
        return str(value or os.getenv(key, "") or "").strip()

    @staticmethod
    def _portfolio_symbols():
        try:
            entries = read_contexts(["stocktracker"], max_age_seconds=PORTFOLIO_CONTEXT_MAX_AGE, include_stale=True)
        except Exception as exc:
            logger.debug("Could not read Stock Tracker holdings context: %s", exc)
            return ()
        for entry in entries:
            symbols = (entry.get("payload") or {}).get("symbols")
            if isinstance(symbols, list):
                return tuple(str(symbol) for symbol in symbols)
        return ()

    def _symbols(self, settings):
        raw = str(settings.get("symbols") or "").strip()
        if raw and raw.lower() != "auto":
            return sources.symbols_setting(raw), False
        portfolio = self._portfolio_symbols()
        if portfolio:
            try:
                return sources.symbols_setting(None, portfolio), True
            except ValueError:
                pass
        return sources.symbols_setting(None), False

    def _payload(self, settings, device_config, now, *, allow_network, context):
        symbols, from_portfolio = self._symbols(settings)
        coins = sources.coins_setting(settings.get("coins"))
        fred_key = self._env_key(device_config, "FRED_API_KEY")
        finnhub_key = self._env_key(device_config, "FINNHUB_API_KEY")
        contact = str(settings.get("secContact") or "").strip()
        contact = contact if EMAIL.fullmatch(contact) else ""
        force = allow_network and coerce_bool(settings.get("forceRefresh"), default=False)
        book = self._book()

        def load(spec):
            return book.load(spec, now, allow_network=allow_network, context=context, force=force)

        def quote_seconds(reserved=0):
            spare = context.remaining_seconds() - AFTER_QUOTE_SECONDS - reserved
            return min(QUOTE_MAX_SECONDS, max(QUOTE_MIN_SECONDS, spare))

        results = {
            "markets": load(Source("markets", MARKETS_IDENTITY, sources.fetch_markets,
                                   fresh_seconds=1800, usable_seconds=2 * 86400, validate=sources.valid_markets,
                                   timeout_seconds=12)),
            "fx": load(Source("fx", {"base": "USD", "to": list(sources.FX_CURRENCIES)},
                              lambda ctx: sources.fetch_fx(now, ctx), fresh_seconds=6 * 3600,
                              usable_seconds=5 * 86400, validate=sources.valid_fx,
                              timeout_seconds=quote_seconds(QUOTE_MIN_SECONDS), retry_read_once=True)),
            "crypto": load(Source("crypto", {"coins": list(coins)}, lambda ctx: sources.fetch_crypto(coins, ctx),
                                  fresh_seconds=1200, usable_seconds=86400, validate=sources.valid_crypto,
                                  timeout_seconds=quote_seconds(), retry_read_once=True)),
            "news": load(Source("news", {"symbols": list(symbols)}, lambda ctx: sources.fetch_news(symbols, ctx),
                                fresh_seconds=1800, usable_seconds=86400, validate=sources.valid_news,
                                timeout_seconds=12)),
            # CPI and unemployment come out once a month: a reading stays current for days, so a
            # BLS outage (503 "website is busy" on 2026-10-24) no longer turns the page stale.
            "macro": load(Source("macro", {"fred": bool(fred_key)},
                                 lambda ctx: sources.fetch_macro(fred_key, ctx), fresh_seconds=3 * 86400,
                                 usable_seconds=30 * 86400, validate=sources.valid_macro, timeout_seconds=10)),
        }
        # CNN's index is computed after each close; an hour-old reading is current.
        results["fear_greed"] = load(Source("fear_greed", {"index": "cnn"}, sources.fetch_fear_greed,
                                            fresh_seconds=3600, usable_seconds=4 * 86400,
                                            validate=sources.valid_fear_greed, timeout_seconds=10))
        ciks = load(Source("sec_ciks", {"symbols": list(symbols)},
                           (lambda ctx: sources.fetch_ciks(symbols, contact, ctx)) if contact else None,
                           fresh_seconds=7 * 86400, usable_seconds=30 * 86400, validate=sources.valid_ciks,
                           timeout_seconds=10))
        cik_map = ciks["data"].get("map") or {}
        results["filings"] = load(Source(
            "filings", {"symbols": list(symbols)},
            (lambda ctx: sources.fetch_filings(symbols, cik_map, contact, now, ctx)) if contact and cik_map else None,
            fresh_seconds=4 * 3600, usable_seconds=3 * 86400, validate=sources.valid_filings, timeout_seconds=15))
        if contact and not cik_map:
            results["filings"] = {**results["filings"], "state": ciks["state"], "error": ciks["error"]}
        if finnhub_key:
            results["earnings"] = load(Source(
                "earnings", {"symbols": list(symbols)},
                lambda ctx: sources.fetch_earnings(symbols, finnhub_key, now, ctx),
                fresh_seconds=12 * 3600, usable_seconds=3 * 86400, validate=sources.valid_earnings,
                timeout_seconds=12))
        else:
            results["earnings"] = self._week_earnings(load, symbols, now)
        core_failure = book.transient_network_failure
        # CoinGecko's most searched coins of the day with their logos: an extra along the coin
        # tiles that never makes the page stale.
        trending = load(Source("trending", {"skip": list(coins)}, lambda ctx: sources.fetch_trending(coins, ctx),
                               fresh_seconds=2 * 3600, usable_seconds=2 * 86400, validate=sources.valid_trending,
                               timeout_seconds=12))
        # Respect a block from the same CoinGecko host. Rotating feeds have
        # their own failure cooldown and cannot override a core read failure.
        retry_core = not force and core_failure and book.transient_network_failure
        # The optional feeds (extras.py): the panels that take turns, Kalshi's expectations and the slow public
        # figures. A refresh fetches one or two, and like the trending coins they stay outside the page's provenance.
        optional = extras.load(book, now, allow_network=allow_network, context=context, force=force, coins=coins)
        book.log_summary(PLUGIN_ID, context)
        return {**results, "trending": trending, "extras": optional, "symbols": list(symbols),
                "transient_network_failure": retry_core,
                "symbols_from_portfolio": from_portfolio, "provenance": combined_provenance(results.values())}

    @staticmethod
    def _week_earnings(load, symbols, now):
        """The coming week's reports for the holdings from Nasdaq's keyless calendar, one cached
        day at a time (only the matching rows are kept), merged into one earnings result."""
        days = [load(Source("earnings_day", {"date": day, "symbols": list(symbols)},
                            lambda ctx, day=day: sources.fetch_nasdaq_earnings(day, symbols, ctx),
                            fresh_seconds=12 * 3600, usable_seconds=3 * 86400, validate=sources.valid_earnings,
                            timeout_seconds=8))
                for day in sources.earnings_days(now)]
        states = [result["state"] for result in days]
        if all(state == UNAVAILABLE for state in states):
            state = UNAVAILABLE
        elif any(state in (UNAVAILABLE, STALE_CACHE) for state in states):
            state = STALE_CACHE
        else:
            state = LIVE if LIVE in states else FRESH_CACHE
        items = sorted((item for result in days for item in result["data"].get("items") or []),
                       key=lambda item: item["date"])
        error = next((result["error"] for result in days if result.get("error")), "")
        # With a day unread, an empty list is no sign that nobody reports.
        data = {"items": items, "source": "nasdaq", "days": len(days)} if items or UNAVAILABLE not in states else {}
        return {"data": data, "source": "nasdaq", "state": state, "error": error, "fetched_at": None}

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
        payload = self._payload(settings, device_config, now, allow_network=not cache_only, context=context)
        image = render_page(self.get_dimensions(device_config), payload, settings, now)
        _checkpoint(context)
        return attach_source_provenance(image, payload["provenance"], detail=PLUGIN_ID,
                                        transient_network_failure=payload["transient_network_failure"])
