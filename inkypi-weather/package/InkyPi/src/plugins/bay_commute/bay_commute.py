"""Bay Area closure and tide page; independent providers, local-only rotation. The offshore buoy
(NDBC 46026) adds the sea state beside the tide title when it reports."""

from __future__ import annotations

import hashlib
import json
import logging
import math
from datetime import timedelta, timezone

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import SourceProvenance, attach_source_provenance
from runtime.long_task_executor import (
    current_instance_identity, current_instance_identity_validator, task_context_or_default,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
from utils.app_utils import bounded_int, coerce_bool, get_available_font_names
from utils.cache_manager import CacheBudget, CacheError, touch_in_use

from . import sierra, source_health, sources


logger = logging.getLogger(__name__)
PLUGIN_ID = "bay_commute"
CACHE_SCHEMA = 2
MAX_CACHE_BYTES = 512 * 1024
ROAD_FRESH_SECONDS = 3600
ROAD_KEEP_SECONDS = 48 * 3600
# The extras that never decide whether the page counts as live: (fresh, usable) seconds. BART's
# advisories change within the hour, the signs' travel times every few minutes (a 220 KB reading,
# so ten minutes apart at most), NOAA's observed level every six minutes.
EXTRA_FRESH = {"bart_status": (600, 2 * 3600), "signs": (600, 45 * 60), "water": (360, 3600),
               # Bay Wheels' docks change rarely (a week), their bikes by the minute.
               "bike_stations": (7 * 86400, 30 * 86400), "bike_status": (600, 3600),
               # The Sierra's three readings: fresh for their shortest rest (the page lets one be
               # read per refresh, see _sierra), shown for as long as sierra.KEEP allows.
               **{name: (rests[0], sierra.KEEP[name]) for name, rests in sierra.REST.items()}}
CACHE_BUDGET = CacheBudget(max(window[1] for window in EXTRA_FRESH.values()), 16, 3 * 1024 * 1024)
DEFAULT_FONT = "Microsoft YaHei"
# The cache entry that keeps when each Sierra source was last tried without success.
SIERRA_ATTEMPTS = {"sierra": "attempts"}


class _RoadTimestampError(ValueError):
    """A known reason code, never provider text."""


def _road_timing(data, cached, now):
    """Bound retries by the normal hourly refresh. A new version never inherits an old rest."""
    stamp = sources.parse_time(data.get("source_updated_at"))
    if not stamp:
        raise _RoadTimestampError("source_timestamp_missing")
    age = (now - stamp).total_seconds()
    if age < -300:
        raise _RoadTimestampError("source_timestamp_future")
    previous = sources.parse_time(cached["data"].get("source_updated_at")) if cached else None
    if previous and stamp < previous and (now - previous).total_seconds() >= -300:
        raise _RoadTimestampError("source_regressed")
    if age <= ROAD_FRESH_SECONDS:
        return {}
    repeated = previous == stamp and bool(cached.get("road_reason"))
    delay = ROAD_FRESH_SECONDS if repeated else 15 * 60
    retry = now.astimezone(timezone.utc) + timedelta(seconds=delay)
    return {"road_reason": "source_unchanged" if repeated else "source_timestamp_stale",
            "next_retry_at": retry.astimezone(sources.PACIFIC).isoformat()}


def _road_display(source, now):
    """Never renew a closure's lifetime by downloading an unchanged file."""
    stamp = sources.parse_time(source["data"].get("source_updated_at"))
    if source["state"] == "unavailable" or (stamp and -300 <= (now - stamp).total_seconds() <= ROAD_KEEP_SECONDS):
        return source
    return {**source, "data": {"items": [], "source_updated_at": stamp.isoformat() if stamp else None},
            "state": "stale_cache", "rows_expired": True}


def _checkpoint(context):
    context.raise_if_cancelled()
    identity = current_instance_identity()
    validator = current_instance_identity_validator()
    if identity is not None and validator is not None and not validator(identity):
        raise TaskCancelled("Bay Commute instance changed during refresh")


class BayCommute(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    def _cache_dir(self, create=False):
        return self.cache_dir(env_var="BAY_COMMUTE_CACHE_DIR", leaf="cache", create=create, strip=True)

    @staticmethod
    def _cache_key(name, identity):
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]
        return f"{name}-{key}.json"

    def _read_cache(self, name, identity):
        path = self._cache_dir(create=False) / self._cache_key(name, identity)
        try:
            if path.is_symlink() or path.stat().st_size > MAX_CACHE_BYTES:
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(payload, dict) or payload.get("schema") != CACHE_SCHEMA
                    or payload.get("identity") != identity or not sources.parse_time(payload.get("fetched_at"))
                    or not self._valid_data(name, payload.get("data"))):
                return None
            # A reading kept for days (the bike docks, the Sierra rests) is read far more often
            # than written: reading it counts as using it when the cache makes room.
            touch_in_use(path)
            return payload
        except (OSError, ValueError, TypeError):
            return None

    @staticmethod
    def _valid_data(name, data):
        if not isinstance(data, dict):
            return False
        if name == "buoy":
            return sources.valid_buoy(data)
        if name == "bart":
            return sources.valid_bart_network(data)
        if name == "bart_status":
            return sources.valid_bart_status(data)
        if name == "signs":
            return sources.valid_signs(data)
        if name == "bike_stations":
            return sources.valid_bike_stations(data)
        if name == "bike_status":
            return sources.valid_bike_status(data)
        if name == "water":
            return sources.valid_water_level(data)
        if name == "sierra_roads":
            return sierra.valid_roads(data)
        if name == "sierra_chains":
            return sierra.valid_chains(data)
        if name == "sierra_resort":
            return sierra.valid_resort(data)
        if name == "sierra_attempts":
            return all(source in sierra.REST and sources.parse_time(when) for source, when in data.items())
        if name == "roads":
            rows = data.get("items")
            return (isinstance(rows, list) and len(rows) <= sources.MAX_CACHED_ROADS
                    and all(isinstance(row, dict) and row.get("route") and row.get("id")
                            and sources.parse_time(row.get("start"))
                            and (sources.parse_time(row.get("end")) or row.get("indefinite") is True)
                            and all((row.get(prefix + "_lat") is None and row.get(prefix + "_lon") is None)
                                    or sources.valid_coordinates(row.get(prefix + "_lat"), row.get(prefix + "_lon"))
                                    for prefix in ("begin", "end"))
                            for row in rows))
        if not data.get("prediction_date") or not data.get("end_date"):
            return False
        for key in ("extremes", "curve"):
            rows = data.get(key)
            if not isinstance(rows, list) or not 1 <= len(rows) <= 600:
                return False
            for row in rows:
                if (not isinstance(row, dict) or not sources.parse_time(row.get("time"))
                        or type(row.get("height")) not in (int, float)
                        or not math.isfinite(row["height"])):
                    return False
                if key == "extremes" and row.get("type") not in {"H", "L"}:
                    return False
        return True

    def _write_cache(self, name, identity, payload):
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(encoded) > MAX_CACHE_BYTES:
            raise ValueError("Bay Commute cache is too large")
        namespace = self.managed_cache_namespace(self._cache_dir(create=True), CACHE_BUDGET)
        namespace.put_bytes(self._cache_key(name, identity), encoded)

    def _write_health(self, now, *, roads, tides, bart):
        try:
            report = source_health.report(current_instance_identity(), now, roads=roads, tides=tides, bart=bart)
            encoded = json.dumps(report, allow_nan=False).encode("utf-8")
            if len(encoded) < 4096:
                namespace = self.managed_cache_namespace(self._cache_dir(create=True), CACHE_BUDGET)
                namespace.put_bytes(source_health.HEALTH_FILE, encoded)
        except (CacheError, OSError, ValueError, TypeError) as exc:
            logger.warning("Bay Commute could not record source health (%s)", type(exc).__name__)

    @staticmethod
    def _fresh(name, cache, now):
        fetched = sources.parse_time(cache.get("fetched_at"))
        if fetched is None or (now - fetched).total_seconds() < -300:
            return False
        if name == "buoy":
            return -300 <= (now - fetched).total_seconds() < 1800
        if name == "bart":
            return -60 <= (now - fetched).total_seconds() < 120
        if name in EXTRA_FRESH:
            return -300 <= (now - fetched).total_seconds() < EXTRA_FRESH[name][0]
        if name == "roads":
            source = sources.parse_time(cache["data"].get("source_updated_at"))
            return (source is not None and 0 <= (now - fetched).total_seconds() < ROAD_FRESH_SECONDS
                    and -300 <= (now - source).total_seconds() <= ROAD_FRESH_SECONDS)
        return (cache["data"].get("prediction_date") == now.date().isoformat()
                and -300 <= (now - fetched).total_seconds() < 27 * 3600)

    @staticmethod
    def _usable(name, cache, now):
        fetched = sources.parse_time(cache.get("fetched_at"))
        if name in EXTRA_FRESH:
            return fetched is not None and -300 <= (now - fetched).total_seconds() <= EXTRA_FRESH[name][1]
        if not fetched or not -300 <= (now - fetched).total_seconds() <= 48 * 3600:
            return False
        if name == "tides":
            return cache["data"].get("end_date", "") >= now.date().isoformat()
        if name == "buoy":
            return (now - fetched).total_seconds() <= 6 * 3600
        if name == "bart":
            return (now - fetched).total_seconds() <= 2 * 3600
        return True

    def _source(self, name, identity, now, *, allow_network, force, context, fetcher):
        cached = self._read_cache(name, identity)
        if cached and not force and self._fresh(name, cached, now):
            return {**cached, "state": "fresh_cache", "error": ""}
        if name == "roads" and cached and not force:
            retry = sources.parse_time(cached.get("next_retry_at"))
            fetched = sources.parse_time(cached["fetched_at"])
            if retry and fetched <= now < retry and (retry - fetched).total_seconds() <= ROAD_FRESH_SECONDS:
                return {**cached, "state": "stale_cache", "retry_deferred": True,
                        "error": cached.get("road_reason") or "source_timestamp_stale"}
        error = ""
        if allow_network:
            try:
                _checkpoint(context)
                data = fetcher()
                if not self._valid_data(name, data):
                    raise ValueError("Provider data is invalid")
                _checkpoint(context)
                payload = {"schema": CACHE_SCHEMA, "identity": identity,
                           "fetched_at": now.isoformat(), "data": data}
                if name == "roads":
                    payload.update(_road_timing(data, cached, now))
                self._write_cache(name, identity, payload)
                fresh = self._fresh(name, payload, now)
                return {**payload, "state": "live" if fresh else "stale_cache",
                        "error": "" if fresh else payload.get("road_reason", "source_timestamp_stale")}
            except _RoadTimestampError as exc:
                error = str(exc)
            except sources.MissingRoadTimestamp:
                error = "source_timestamp_missing"
            except TaskDeadlineExceeded:
                if name != "roads" and name not in sierra.REST:
                    raise
                context.raise_if_cancelled()
                error = "source_deadline"
            except TaskCancelled:
                raise
            except Exception as exc:
                error = type(exc).__name__
                logger.warning("Bay Commute %s refresh failed (%s)", name, error)
        if cached and self._usable(name, cached, now):
            return {**cached, "state": "stale_cache", "error": error}
        if cached and name in {"roads", "tides", "bart"}:
            # Keep the age available for diagnostics even after the rows are too old for display.
            return {"data": {}, "fetched_at": None, "state": "unavailable", "error": error or "cache_expired",
                    "last_fetched_at": cached["fetched_at"],
                    "last_source_updated_at": cached["data"].get("source_updated_at")}
        return {"data": {}, "fetched_at": None, "state": "unavailable", "error": error or "no_cache"}

    def _sierra(self, now, *, allow_network, context):
        """The drive to Tahoe and Yosemite (road conditions, chain controls, the resort): extras
        like the buoy, and of the three at most one is read per refresh, the one furthest past
        its rest."""
        # Give the optional request its own slice, so a long Retry-After cannot spend the
        # primary page's refresh budget. _source still checks the parent before falling back.
        child = TaskContext(context.cancel_event,
                            min(context.deadline_monotonic, context.clock() + max(sierra.REQUEST_TIMEOUT)),
                            context.clock)
        readers = {"sierra_roads": ({"routes": list(sierra.ROUTES)}, lambda: sierra.fetch_road_conditions(child)),
                   "sierra_chains": ({"feed": "cc"}, lambda: sierra.fetch_chain_controls(child)),
                   "sierra_resort": ({"resort": sierra.RESORT_ID}, lambda: sierra.fetch_resort(now, child))}
        turn, tried = None, {}
        if allow_network:
            kept = {name: self._read_cache(name, identity) for name, (identity, _fetch) in readers.items()}
            # A read that failed rests like one that succeeded. Aged by its last good reading
            # alone, a source that keeps failing is always the furthest past its rest and takes
            # every turn: the chain controls did for a day from 2026-11-18, and the roads' last
            # reading aged out unread while I-80 was shut.
            tried = (self._read_cache("sierra_attempts", SIERRA_ATTEMPTS) or {}).get("data") or {}
            ages = {}
            for name, cache in kept.items():
                moments = [moment for moment in (sources.parse_time((cache or {}).get("fetched_at")),
                                                 sources.parse_time(tried.get(name))) if moment is not None]
                ages[name] = (now - max(moments)).total_seconds() if moments else None
            turn = sierra.due_source(ages, now, sierra.watching(
                *((kept[name] or {}).get("data") for name in ("sierra_roads", "sierra_chains"))))
        read = {name: self._source(name, identity, now, allow_network=name == turn, force=False, context=context,
                                   fetcher=fetch)
                for name, (identity, fetch) in readers.items()}
        if turn and read[turn].get("fetched_at") != now.isoformat():
            try:
                self._write_cache("sierra_attempts", SIERRA_ATTEMPTS, {
                    "schema": CACHE_SCHEMA, "identity": SIERRA_ATTEMPTS, "fetched_at": now.isoformat(),
                    "data": {**tried, turn: now.isoformat()}})
            except (OSError, ValueError) as exc:
                logger.warning("Bay Commute could not note a failed %s read (%s)", turn, type(exc).__name__)
        return sierra.summary(read["sierra_roads"], read["sierra_chains"], read["sierra_resort"], now)

    def _payload(self, settings, now, *, allow_network, context):
        routes = sources.routes_setting(settings.get("routes"))
        station = sources.station_setting(settings.get("tideStation"))
        window_days = bounded_int(settings.get("windowDays"), 7, 1, 7)
        force = allow_network and coerce_bool(settings.get("forceRefresh"), default=False)
        # Reserve the rest of the page budget for independent sources even on a long Retry-After.
        child = TaskContext(context.cancel_event,
                            min(context.deadline_monotonic, context.clock() + sum(sources.REQUEST_TIMEOUT)),
                            context.clock)
        roads = self._source("roads", {"routes": list(routes), "window_days": window_days}, now,
                             allow_network=allow_network, force=force, context=context,
                             fetcher=lambda: sources.fetch_roads(routes, now, child, window_days=window_days))
        roads = _road_display(roads, now)
        road_network = allow_network and not roads.get("retry_deferred")
        # Force refresh deliberately keeps a valid same-day NOAA prediction cache.
        tides = self._source("tides", {"station": station}, now,
                             allow_network=allow_network, force=False, context=context,
                             fetcher=lambda: sources.fetch_tides(station, now, context))
        # The buoy only adds to the tides: it never decides whether the page counts as live.
        buoy = self._source("buoy", {"station": sources.BUOY_STATION}, now,
                            allow_network=allow_network, force=force, context=context,
                            fetcher=lambda: sources.fetch_buoy(context))
        # BART's departures, like the buoy, add to the page without deciding whether it counts as live:
        # one reading of the whole network, and from it a station drawn at random each time the page
        # is made (or the one chosen in the settings).
        network = self._source("bart", {"network": "ALL"}, now,
                               allow_network=allow_network, force=force, context=context,
                               fetcher=lambda: sources.fetch_bart_network(now, context))
        fixed = str(settings.get("bartMode") or "random").strip().lower() == "fixed"
        stop = sources.pick_bart_station(network.get("data"),
                                         sources.bart_station_setting(settings.get("bartStation")) if fixed else None)
        bart = {**network, "data": stop or {}}
        # BART's advisories, elevators and trains in service; the travel-time signs on the page's
        # routes (one drawn at random each time, like the station); the station's observed water
        # level. All are extras like the buoy.
        bart_status = self._source("bart_status", {"network": "ALL"}, now,
                                   allow_network=allow_network, force=force, context=context,
                                   fetcher=lambda: sources.fetch_bart_status(now, context))
        signs = self._source("signs", {"routes": list(routes)}, now,
                             allow_network=road_network, force=force, context=context,
                             fetcher=lambda: sources.fetch_signs(routes, context))
        water = self._source("water", {"station": station}, now,
                             allow_network=allow_network, force=force, context=context,
                             fetcher=lambda: sources.fetch_water_level(station, context))
        # Bay Wheels' bikes at the docks beside the chosen station, an extra like the buoy.
        docks = self._source("bike_stations", {"system": "baywheels"}, now,
                             allow_network=allow_network, force=False, context=context,
                             fetcher=lambda: sources.fetch_bike_stations(context))
        ids = sorted(row["id"] for row in (docks.get("data") or {}).get("stations") or [])
        bike_status = self._source("bike_status", {"docks": ids}, now,
                                   allow_network=allow_network and bool(ids), force=force, context=context,
                                   fetcher=lambda: sources.fetch_bike_status(ids, context)) if ids else {}
        bikes = sources.bikes_at(docks.get("data"), bike_status.get("data"), (stop or {}).get("station"))
        states = {roads["state"], tides["state"]}
        provenance = (SourceProvenance.LOCAL_FALLBACK if "unavailable" in states
                      else SourceProvenance.STALE_CACHE if "stale_cache" in states
                      else SourceProvenance.LIVE if "live" in states else SourceProvenance.FRESH_CACHE)
        if allow_network:
            _checkpoint(context)
            self._write_health(now, roads=roads, tides=tides, bart=network)
        return {"roads": roads, "tides": tides, "buoy": buoy, "bart": bart, "bart_status": bart_status,
                "sign": sources.pick_sign(signs.get("data"), now), "signs_state": signs["state"],
                "water": sources.water_versus_prediction(water.get("data"), tides.get("data"), now),
                "bikes": bikes, "routes": list(routes), "station": station, "window_days": window_days,
                "sierra": self._sierra(now, allow_network=road_network, context=context),
                "provenance": provenance}

    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        from .render import render_page
        from .nearby_cameras import load_nearby

        settings = dict(settings or {})
        settings["_inkypi_theme"] = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        cache_only = any(coerce_bool(settings.get(key), default=False)
                         for key in ("_theme_render_only", "_cached_render_only", "cached_render_only"))
        parent = task_context_or_default(timeout_seconds=35)
        context = TaskContext(parent.cancel_event, min(parent.deadline_monotonic, parent.clock()+35), parent.clock)
        now = sources.local_now()
        _checkpoint(context)
        payload = self._payload(settings, now, allow_network=not cache_only, context=context)
        payload["nearby_cameras"] = load_nearby(
            self, payload, now, context=context, allow_network=not cache_only and not payload["roads"].get("retry_deferred")
        )
        try:
            image = render_page(self.get_dimensions(device_config), payload, settings, now)
        finally:
            for frame in payload["nearby_cameras"].values():
                if frame.get("image") is not None:
                    frame["image"].close()
        _checkpoint(context)
        return attach_source_provenance(image, payload["provenance"], detail=PLUGIN_ID)
