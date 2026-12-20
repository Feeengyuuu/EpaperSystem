from __future__ import annotations

import hashlib
import html
import json
import logging
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from PIL import Image, ImageDraw, ImageOps
from utils.fonts import load_font

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import (
    SourceProvenance,
    attach_source_provenance,
)
from plugins.context_cache import write_context
from plugins.box_office_top_movies.china_source import (
    ACTIVE_BUDGET, ChinaFetchBudget, SHANGHAI, official_metadata, timed_stage, validate_comprehensive_metrics,
)
from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded
from utils.app_utils import bounded_int, get_base_ui_font
from utils.glyph_text import glyph_safe_text
from utils.http_client import get_http_session
from utils.safe_image import safe_open_image_response
from plugins.box_office_top_movies.poster_store import PosterStore
from plugins.box_office_top_movies import two_markets

logger = logging.getLogger(__name__)

DEFAULT_CHART_URL = "https://www.the-numbers.com/weekend-box-office-chart"
MAOYAN_DASHBOARD_URL = "https://piaofang.maoyan.com/dashboard-ajax"
MAOYAN_MOVIE_DETAIL_URL = "https://m.maoyan.com/ajax/detailmovie"
# Maoyan's now-showing list (about 10 KB): each film's id, audience score and want-to-see count,
# matched to the official chart by title; the headliner's detail page (about 6 KB) adds its rating
# count, genre, runtime and director, the last three kept with the film should a later read fail.
MAOYAN_ON_SHOW_URL = "https://m.maoyan.com/ajax/movieOnInfoList"
MAOYAN_FILM_FACTS = ("maoyan_movie_id", "genres", "runtime", "director")
# A film Maoyan's list had no usable poster for is not asked about again on the same source day
# until this long has passed: the list changes when a film opens, not between repair passes.
MAOYAN_POSTER_RECHECK = timedelta(hours=6)
MAOYAN_POSTER_MISS = "maoyan_poster_miss"
MAOYAN_SOURCE_LABEL = "\u732b\u773c\u4e13\u4e1a\u7248"
ZGDYPW_REALTIME_URL = "https://zgdypf.zgdypw.cn/box"
ZGDYPW_SOURCE_LABEL = "\u4e2d\u56fd\u7535\u5f71\u7968\u623f"
CHINA_SOURCE_MODES = {"official_china", "maoyan", "maoyan_china", "china", "china_mainland", "mainland_china"}
MAINLAND_MOVIE_SOURCES = {"maoyan", "zgdypw_realtime"}
TMDB_SEARCH_URL = "https://api.themoviedb.org/3/search/movie"
TMDB_MOVIE_URL = "https://api.themoviedb.org/3/movie/{movie_id}"
TMDB_ALT_TITLES_URL = "https://api.themoviedb.org/3/movie/{movie_id}/alternative_titles"
TMDB_MOVIE_IMAGES_URL = "https://api.themoviedb.org/3/movie/{movie_id}/images"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w342"
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; InkyPi BoxOfficeTopMovies/1.0; "
        "+https://github.com/fatihak/InkyPi/)"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
IMAGE_HEADERS = {
    "User-Agent": REQUEST_HEADERS["User-Agent"],
    "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8,*/*;q=0.5",
}
MAOYAN_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://piaofang.maoyan.com/dashboard",
}
MAOYAN_MOVIE_HEADERS = {
    "User-Agent": MAOYAN_HEADERS["User-Agent"],
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://m.maoyan.com/",
}
STATE_VERSION = "box-office-top-movies-v7"
MAX_ITEMS = 5
PLUGIN_DIR = Path(__file__).resolve().parent
PLUGIN_FONT_DIR = PLUGIN_DIR / "fonts"
SRC_DIR = PLUGIN_DIR.parent.parent
STATIC_FONT_DIR = SRC_DIR / "static" / "fonts"
CINEMA_PLACEHOLDER_FILE = "boxoffice_cinema_placeholder.png"
POSTER_PLACEHOLDER_FILE = "poster_placeholder.png"
CINEMA_PLACEHOLDER_SIZE = (300, 90)
CHINA_TITLE_WORDMARK_FILE = "boxoffice_china_title_wordmark.png"
CHINA_TITLE_WORDMARK_SIZE = (384, 86)
CHINA_TITLE_WORDMARK_DISPLAY_SIZE = (269, 60)
NORTH_AMERICA_TITLE_WORDMARK_FILE = "boxoffice_na_bauhaus_title_wordmark.png"
NORTH_AMERICA_TITLE_WORDMARK_SIZE = (384, 86)
NORTH_AMERICA_TITLE_WORDMARK_DISPLAY_SIZE = (323, 72)
CJK_FONT_SAMPLE = "\u6d4b\u8bd5\u7535\u5f71\u63ed\u79d8\u65e5"


@dataclass
class MarketSnapshot:
    """One chart's movies with the freshness the page and the scheduler see."""

    movies: list
    source_label: str
    generated_at: datetime
    stale: bool
    provenance: SourceProvenance
    media_ready: int


@dataclass
class BoxOfficeMovie:
    rank: int
    title: str
    weekend_gross: str = ""
    total_gross: str = ""
    theaters: str = ""
    weeks: str = ""
    distributor: str = ""
    chart_url: str = ""
    tmdb_id: int | None = None
    poster_url: str = ""
    poster_path: str = ""
    release_year: str = ""
    overview: str = ""
    localized_title: str = ""
    localized_language: str = ""
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        return {
            "rank": self.rank,
            "title": self.title,
            "weekend_gross": self.weekend_gross,
            "total_gross": self.total_gross,
            "theaters": self.theaters,
            "weeks": self.weeks,
            "distributor": self.distributor,
            "chart_url": self.chart_url,
            "tmdb_id": self.tmdb_id,
            "poster_url": self.poster_url,
            "poster_path": self.poster_path,
            "release_year": self.release_year,
            "overview": self.overview,
            "localized_title": self.localized_title,
            "localized_language": self.localized_language,
            "extra": dict(self.extra or {}),
        }

    @classmethod
    def from_dict(cls, data):
        payload = dict(data or {})
        payload["rank"] = int(payload.get("rank") or 0)
        return cls(**{key: payload.get(key) for key in cls.__dataclass_fields__})


class _TableParser(HTMLParser):
    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.rows = []
        self._row = None
        self._cell = None
        self._cell_link = ""

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = dict(attrs)
        if tag == "tr":
            self._row = []
            return
        if self._row is not None and tag in {"td", "th"}:
            self._cell = []
            self._cell_link = ""
            return
        if self._cell is not None and tag == "a":
            href = attrs.get("href") or ""
            if href and not self._cell_link:
                self._cell_link = urljoin(self.base_url, href)

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"td", "th"} and self._row is not None and self._cell is not None:
            self._row.append({
                "text": _clean_text(" ".join(self._cell)),
                "link": self._cell_link,
            })
            self._cell = None
            self._cell_link = ""
            return
        if tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


class BoxOfficeTopMovies(BasePlugin):
    def _supports_movie_media_repair(self, settings):
        return str((settings or {}).get("sourceMode") or "").strip().lower() == "official_china"

    def _movie_media_source_is_current(self, cache, settings, current_dt):
        return (cache.get("source_metadata") or {}).get("statistic_date") == current_dt.astimezone(SHANGHAI).date().isoformat()

    def _complete_movie_posters(self, movies, settings, device_config, budget):
        self._complete_official_posters(movies, settings, device_config, budget)

    def _poster_repair_possible(self, movies, settings, device_config):
        return bool(self._tmdb_auth(settings, device_config) or any(movie.poster_url for movie in movies))

    def _media_followup_at(self, movies, settings, device_config):
        """When a chart with every poster in place wants its next media pass, or None for never.

        This chart's media is complete once its posters are.
        """
        return None

    def get_live_refresh_state(self, settings, current_dt):
        """Offer a bounded media repair only while matching source data is fresh.

        The two-market page repairs whichever column still misses posters.
        """
        state = self._media_repair_state(settings, current_dt)
        if state is None and self._shows_two_markets(settings or {}):
            state = self._north_america_market().get_live_refresh_state(
                two_markets.north_america_settings(settings), current_dt,
            )
        return state

    def _media_repair_state(self, settings, current_dt):
        if not self._supports_movie_media_repair(settings):
            return None
        cache = self._read_cache(quiet=True)
        media = cache.get("poster_status")
        if not isinstance(media, dict):
            return None
        if media.get("settings_key") != self._poster_repair_key(settings):
            return None
        if not media.get("retry_at") or not media.get("repair_possible"):
            return None
        retry_at = self._parse_datetime(media["retry_at"])
        generated = self._parse_datetime(cache.get("generated_at"))
        hours = self._bounded_int(settings.get("cacheHours"), 6, 1, 48)
        if not retry_at or not generated or current_dt < retry_at:
            return None
        if current_dt - generated >= timedelta(hours=hours):
            return None
        if not self._movie_media_source_is_current(cache, settings, current_dt):
            return None
        return {"active": True, "interval_seconds": 300}

    def wants_background_live_refresh(self, settings, current_dt):
        """Complete posters offscreen through the existing governed live lane."""
        return self.get_live_refresh_state(settings, current_dt) is not None

    @staticmethod
    def _poster_repair_key(settings):
        fields = ("sourceMode", "itemsCount", "cacheHours", "chartUrl", "mainlandRealtimeUrl",
                  "tmdbLanguage", "tmdbRegion", "localizedLanguage", "showLocalizedTitles")
        payload = {key: settings.get(key) for key in fields}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    def _poster_store(self):
        root = (self.data_dir(leaf="posters", create=False) if os.getenv("INKYPI_DATA_DIR", "").strip()
                else self._cache_dir() / "retained-posters")
        return PosterStore(root)

    def _legacy_poster_cache_path(self, movie):
        key = hashlib.sha256((movie.poster_url or movie.title).encode("utf-8")).hexdigest()[:18]
        return self._cache_dir() / "posters" / f"{key}.jpg"

    def _protected_poster_urls(self):
        return [movie.poster_url for movie in getattr(self, "_poster_movies", []) if movie.poster_url]

    def _record_poster_status(self, movies, settings, device_config):
        cache = self._read_cache()
        ready = sum(bool(movie.poster_path) for movie in movies)
        previous = cache.get("poster_status")
        previous = previous if isinstance(previous, dict) else {}
        attempts = min(self._bounded_int(previous.get("attempts"), 0, 0, 4) + 1, 4) if ready < len(movies) else 0
        if attempts:
            retry = self._source_now() + timedelta(seconds=min(1800, 300 * 2 ** max(0, attempts - 1)))
        else:
            # Every poster is in place: the next media pass, if any, is for other media details.
            retry = self._media_followup_at(movies, settings, device_config)
        status = {"ready": ready, "total": len(movies), "attempts": attempts,
                  "settings_key": self._poster_repair_key(settings),
                  "repair_possible": self._poster_repair_possible(movies, settings, device_config),
                  "retry_at": retry.isoformat() if retry else None}
        if cache.get("movies"):
            self._write_cache({**cache, "movies": [movie.to_dict() for movie in movies], "poster_status": status})
        try:
            self._poster_store().cleanup(protected_urls=self._protected_poster_urls())
        except (OSError, ValueError) as error:
            logger.warning("Retained poster cleanup deferred. | error=%s", type(error).__name__)
        logger.info("Movie poster completeness. | ready=%s total=%s next_repair_at=%s", ready, len(movies), status["retry_at"])
        return ready

    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = False
        return params

    def generate_image(self, settings, device_config):
        settings = dict(settings or {})
        settings["_inkypi_theme"] = settings.get(
            "_inkypi_theme"
        ) or self.resolve_theme(settings, device_config)
        dimensions = self._display_dimensions(device_config)
        if self._shows_two_markets(settings):
            return self._generate_two_markets(settings, device_config, dimensions)
        market = self._market_snapshot(settings, device_config, dimensions)
        if market is None:
            return self._no_chart_image(dimensions)
        image = self._render_chart(
            dimensions,
            market.movies,
            settings,
            market.source_label,
            market.generated_at,
            market.stale,
        )
        return self._finish_image(image, market.provenance, market.media_ready, len(market.movies))

    def _shows_two_markets(self, settings):
        """The official China chart shares its page with North America unless switched off."""
        mode = str(settings.get("sourceMode") or "").strip().lower()
        return mode == "official_china" and self._truthy(settings.get("northAmericaColumn"), True)

    def _north_america_market(self):
        """The North America weekly chart, with that plugin's own cache, posters and repair."""
        market = getattr(self, "_north_america", None)
        if market is None:
            from plugins.china_box_office_top_movies.china_box_office_top_movies import ChinaBoxOfficeTopMovies

            market = self._north_america = ChinaBoxOfficeTopMovies({"id": two_markets.NORTH_AMERICA_PLUGIN_ID})
        return market

    def _generate_two_markets(self, settings, device_config, dimensions):
        north_america = self._north_america_market()
        china_settings = settings
        america_settings = two_markets.north_america_settings(settings)
        if settings.get("_movie_media_only"):
            china_repair = self._media_repair_ready(settings, device_config, dimensions)
            america_repair = north_america._media_repair_ready(america_settings, device_config, dimensions)
            if not (china_repair or america_repair):
                raise TaskCancelled("Movie media repair source expired or changed; await DATA refresh")
            # The column that has nothing to repair is drawn from its cache, without fetching.
            china_settings = settings if china_repair else two_markets.cache_only(settings)
            america_settings = america_settings if america_repair else two_markets.cache_only(america_settings)
        try:
            china = self._market_snapshot(china_settings, device_config, dimensions)
        except RuntimeError as exc:
            if china_settings is settings or isinstance(exc, TaskCancelled):
                raise
            raise TaskCancelled("China chart cache changed; await DATA refresh") from exc
        america = self._companion_snapshot(north_america, america_settings, device_config, dimensions)
        available = [market for market in (china, america) if market is not None]
        if not available:
            return self._no_chart_image(dimensions)
        image = two_markets.render_two_markets(self, dimensions, china, america, settings)
        provenance = two_markets.combined_provenance(china, america)
        ready = sum(market.media_ready for market in available)
        total = sum(len(market.movies) for market in available)
        return self._finish_image(image, provenance, ready, total)

    @staticmethod
    def _companion_snapshot(market, settings, device_config, dimensions):
        """The second column's data, or None so the page still shows the first one."""
        try:
            return market._market_snapshot(settings, device_config, dimensions)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("North America column unavailable: %s", type(exc).__name__)
            return None

    def _no_chart_image(self, dimensions):
        image = self._fallback_image(dimensions, "Box Office", "No chart data")
        image.info["inkypi_skip_cache"] = True
        return attach_source_provenance(image, SourceProvenance.LOCAL_FALLBACK)

    @staticmethod
    def _finish_image(image, provenance, media_ready, media_total):
        image.info["inkypi_media_ready"] = media_ready
        image.info["inkypi_media_total"] = media_total
        if provenance in {
            SourceProvenance.STALE_CACHE,
            SourceProvenance.LOCAL_FALLBACK,
        }:
            image.info["inkypi_skip_cache"] = True
        return attach_source_provenance(image, provenance)

    def _cache_state(self, settings, dimensions, items_count, device_config):
        """The saved chart, its key, whether it matches these settings and whether it is fresh."""
        cache_hours = self._bounded_int(settings.get("cacheHours"), 6, 1, 48)
        cache = self._read_cache()
        cache_key = self._cache_key(settings, dimensions, items_count, device_config)
        source_cache_ready = (
            cache.get("version") == self._cache_state_version()
            and cache.get("cache_key") == cache_key
            and bool(cache.get("movies"))
        )
        cache_is_fresh = self._cache_is_fresh(cache, cache_key, cache_hours)
        if str(settings.get("sourceMode") or "").strip().lower() == "official_china":
            cached_source_date = (cache.get("source_metadata") or {}).get("statistic_date")
            cache_is_fresh = cache_is_fresh and cached_source_date == self._source_now().astimezone(SHANGHAI).date().isoformat()
        return cache, cache_key, source_cache_ready, cache_is_fresh

    def _media_repair_ready(self, settings, device_config, dimensions):
        """Whether a media-only refresh may complete this chart's posters from its fresh cache."""
        items_count = self._bounded_int(settings.get("itemsCount"), 5, 1, MAX_ITEMS)
        cache, _key, source_cache_ready, cache_is_fresh = self._cache_state(
            settings, dimensions, items_count, device_config,
        )
        return bool(source_cache_ready and cache_is_fresh
                    and self._supports_movie_media_repair(settings)
                    and self._movie_media_source_is_current(cache, settings, self._source_now()))

    def _market_snapshot(self, settings, device_config, dimensions):
        """This chart's movies from cache or source, or None when there is nothing to show."""
        items_count = self._bounded_int(settings.get("itemsCount"), 5, 1, MAX_ITEMS)
        cache, cache_key, source_cache_ready, cache_is_fresh = self._cache_state(
            settings, dimensions, items_count, device_config,
        )
        movies = []
        source_label = "The Numbers"
        generated_at = self._now_for_device(device_config)
        stale = False
        theme_render_only = bool(settings.get("_theme_render_only"))
        force_refresh = self._force_refresh_requested(settings)
        # A saved weekend may contain only the numbered leader. Retry a short chart
        # on the next data pass, keeping it for offline, theme and poster-only use.
        if (cache_is_fresh and cache.get("source_label") == "The Numbers"
                and len(cache["movies"]) < items_count
                and (cache["movies"][0].get("extra") or {}).get("chart_weekend")):
            force_refresh = True
        if settings.get("_movie_media_only"):
            if not self._media_repair_ready(settings, device_config, dimensions):
                raise TaskCancelled("Movie media repair source expired or changed; await DATA refresh")
            force_refresh = False
        provenance = SourceProvenance.LOCAL_FALLBACK

        if theme_render_only and not source_cache_ready:
            raise RuntimeError(
                "Box office theme-only render requires matching cached source data."
            )

        if theme_render_only or (cache_is_fresh and not force_refresh):
            movies = [BoxOfficeMovie.from_dict(item) for item in cache.get("movies", [])]
            source_label = cache.get("source_label") or source_label
            generated_at = self._parse_datetime(cache.get("generated_at")) or generated_at
            if source_label == "Demo Fallback":
                provenance = SourceProvenance.LOCAL_FALLBACK
            elif cache_is_fresh:
                provenance = SourceProvenance.FRESH_CACHE
            else:
                provenance = SourceProvenance.STALE_CACHE
                stale = True
            if not theme_render_only and self._supports_movie_media_repair(settings):
                # Media repair does not fetch a chart or advance its freshness.
                with ChinaFetchBudget() as budget, timed_stage("poster_repair"):
                    self._complete_movie_posters(movies, settings, device_config, budget)
                repaired = [movie.to_dict() for movie in movies]
                if repaired != cache.get("movies"):
                    self._write_cache({**cache, "movies": repaired})
        else:
            try:
                movies, source_label = self._load_and_enrich_movies(settings, items_count, device_config)
                generated_at = self._now_for_device(device_config)
                provenance = (
                    SourceProvenance.LOCAL_FALLBACK
                    if source_label == "Demo Fallback"
                    else SourceProvenance.LIVE
                )
                if provenance is SourceProvenance.LIVE:
                    self._write_cache({
                        "version": STATE_VERSION,
                        "cache_key": cache_key,
                        "generated_at": generated_at.astimezone(timezone.utc).isoformat(),
                        "source_label": source_label,
                        "source_metadata": (movies[0].extra or {}).get("source_metadata") if movies else None,
                        "movies": [movie.to_dict() for movie in movies],
                    })
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("Box office refresh failed. | reason=%s", type(exc).__name__)
                if source_cache_ready or self._legacy_mainland_fallback_ready(cache, settings, dimensions, items_count, device_config):
                    movies = [BoxOfficeMovie.from_dict(item) for item in cache.get("movies", [])]
                    source_label = cache.get("source_label") or source_label
                    generated_at = self._parse_datetime(cache.get("generated_at")) or generated_at
                    stale = True
                    provenance = (
                        SourceProvenance.LOCAL_FALLBACK
                        if source_label == "Demo Fallback"
                        else SourceProvenance.STALE_CACHE
                    )

        if not movies:
            return None

        movies = movies[:items_count]
        self._poster_movies = movies
        if not theme_render_only and provenance in {SourceProvenance.LIVE, SourceProvenance.FRESH_CACHE}:
            for movie in movies:
                if movie.poster_url:
                    self._restore_local_poster(movie)
            media_ready = self._record_poster_status(movies, settings, device_config)
        else:
            media_ready = sum(bool(movie.poster_path and Path(movie.poster_path).is_file()) for movie in movies)
        if provenance is not SourceProvenance.LOCAL_FALLBACK:
            self._write_box_office_context(movies, source_label, generated_at, stale)
        return MarketSnapshot(movies, source_label, generated_at, stale, provenance, media_ready)

    def _legacy_mainland_fallback_ready(self, cache, settings, dimensions, items_count, device_config):
        """After a source-only migration, retain old mainland data as STALE only."""
        if str(settings.get("sourceMode") or "").strip().lower() != "official_china":
            return False
        expected_source = {MAOYAN_SOURCE_LABEL: "maoyan", ZGDYPW_SOURCE_LABEL: "zgdypw_realtime"}.get(cache.get("source_label"))
        movies = cache.get("movies")
        if (cache.get("version") != self._cache_state_version() or not expected_source
                or not self._parse_datetime(cache.get("generated_at"))
                or not isinstance(movies, list) or not movies):
            return False
        if any(not isinstance(movie, dict) or not isinstance(movie.get("extra"), dict)
               or movie["extra"].get("source") != expected_source for movie in movies):
            return False
        return any(
            cache.get("cache_key") == self._cache_key({**settings, "sourceMode": mode}, dimensions, items_count, device_config)
            for mode in CHINA_SOURCE_MODES - {"official_china"}
        )

    def _load_and_enrich_movies(self, settings, items_count, device_config):
        if str(settings.get("sourceMode") or "").strip().lower() == "official_china":
            with ChinaFetchBudget() as budget:
                movies, label = self._load_movies(settings, items_count)
                self._poster_movies = movies
                cache = self._read_cache()
                if (cache.get("version") == STATE_VERSION
                        and cache.get("cache_key") == self._cache_key(settings, None, items_count, device_config)):
                    self._reuse_official_media(movies, cache.get("movies") or [])
                with timed_stage("posters"):
                    self._complete_official_posters(movies, settings, device_config, budget)
                with timed_stage("maoyan"):
                    self._enrich_official_with_maoyan(movies, budget)
                return movies, label
        movies, label = self._load_movies(settings, items_count)
        self._poster_movies = movies
        self._enrich_with_tmdb(movies, settings, device_config)
        self._download_posters(movies)
        return movies, label

    @staticmethod
    def _official_media_identity(movie):
        extra = movie.extra or {}
        code = str(extra.get("zgdypw_movie_code") or "").strip()
        title = _normalize_title(extra.get("official_chinese_title") or movie.title)
        if extra.get("source") == "zgdypw_realtime" and code and title:
            return code, title
        return None

    def _reuse_official_media(self, movies, cached):
        previous = {}
        for row in cached:
            old = BoxOfficeMovie.from_dict(row)
            identity = self._official_media_identity(old)
            if identity:
                previous[identity] = old
        for movie in movies:
            old = previous.get(self._official_media_identity(movie))
            if old is None or (movie.release_year and old.release_year and movie.release_year != old.release_year):
                continue
            # Never copy rank, gross, source dates or other chart facts.
            for name in ("tmdb_id", "poster_url", "release_year", "overview"):
                if not getattr(movie, name):
                    setattr(movie, name, getattr(old, name))
            for name in ("poster_source", "poster_language", "poster_market", "english_title", "poster_attempt",
                         MAOYAN_POSTER_MISS, *MAOYAN_FILM_FACTS):
                if name in old.extra:
                    movie.extra[name] = old.extra[name]

    def _maoyan_listing(self, budget, reserve_seconds=1):
        """Maoyan's now-showing list by normalised title, read at most once per budget: the poster
        step and the score step of one refresh share the answer. None when the read failed (the
        failure is remembered too, so the other step does not spend the budget on it again) or
        when no more than ``reserve_seconds`` of the budget is left (nothing was asked)."""
        memo = getattr(self, "_maoyan_listing_memo", None)
        if memo is not None and memo[0] is budget:
            return memo[1]
        if budget.remaining_seconds() <= reserve_seconds:
            return None
        # Remembered as failed before asking: whatever the request raises, it is not repeated.
        self._maoyan_listing_memo = (budget, None)
        response = budget.get(MAOYAN_ON_SHOW_URL, headers=MAOYAN_MOVIE_HEADERS, timeout=8)
        response.raise_for_status()
        listing = {}
        for row in (response.json() or {}).get("movieList") or []:
            if isinstance(row, dict) and _clean_text(row.get("nm")):
                listing.setdefault(_normalize_title(row.get("nm")), row)
        self._maoyan_listing_memo = (budget, listing)
        return listing

    def _maoyan_listing_in_hand(self, budget):
        """Whether this budget's refresh already holds Maoyan's list (using it costs nothing)."""
        memo = getattr(self, "_maoyan_listing_memo", None)
        return memo is not None and memo[0] is budget and memo[1] is not None

    def _enrich_official_with_maoyan(self, movies, budget):
        """Maoyan's audience score and want-to-see count for each official-chart film it lists, and
        the headliner's genre, runtime and director. Optional: any failure leaves them off."""
        try:
            listing = self._maoyan_listing(budget)
            if listing is None:
                return
            for movie in movies:
                row = listing.get(_normalize_title(movie.extra.get("official_chinese_title") or movie.title))
                if row is not None:
                    self._apply_maoyan_scores(movie, row)
            hero = movies[0] if movies else None
            if hero is not None and hero.extra.get("maoyan_movie_id") and budget.remaining_seconds() > 1:
                response = budget.get(MAOYAN_MOVIE_DETAIL_URL, params={"movieId": hero.extra["maoyan_movie_id"]},
                                      headers=MAOYAN_MOVIE_HEADERS, timeout=8)
                response.raise_for_status()
                detail = (response.json() or {}).get("detailMovie") or {}
                if (str(detail.get("id") or "") == str(hero.extra["maoyan_movie_id"])
                        and _normalize_title(detail.get("nm")) == _normalize_title(
                            hero.extra.get("official_chinese_title") or hero.title)):
                    self._apply_maoyan_scores(hero, detail)
                    self._apply_maoyan_facts(hero, detail)
        except TaskDeadlineExceeded:
            return  # the chart's budget is spent; the scores wait for the next refresh
        except TaskCancelled:
            raise
        except Exception as exc:  # optional enrichment: the chart stands without it
            logger.info("Maoyan scores unavailable for the official chart: %s", type(exc).__name__)

    def _maoyan_poster_miss_stands(self, movie, now):
        """Whether Maoyan was already asked about this film on the current source day, had no
        usable poster for it, and the interval before asking again has not passed."""
        miss = movie.extra.get(MAOYAN_POSTER_MISS)
        if not isinstance(miss, dict) or miss.get("day") != now.astimezone(SHANGHAI).date().isoformat():
            return False
        retry_at = self._parse_datetime(miss.get("retry_at"))
        # A record further ahead than one interval (the clock moved back) is not trusted.
        return bool(retry_at and now < retry_at <= now + MAOYAN_POSTER_RECHECK)

    def _maoyan_posters_for_missing(self, movies, budget):
        """Maoyan's own poster for each film the TMDB lookup left without one (a new mainland
        release TMDB does not know yet), from its now-showing list. A film with a poster, or with
        a poster address still to be fetched, keeps what it has. A film the list has no usable
        poster for is marked in its ``extra`` (saved with the cached chart); the list is not
        requested for marked films alone until the source day changes or the recheck interval
        passes. A failed read marks nothing. Optional: any failure leaves the films as they were."""
        missing = [movie for movie in movies if not movie.poster_path and not movie.poster_url]
        try:
            if not missing:
                return
            now = self._source_now()
            if (all(self._maoyan_poster_miss_stands(movie, now) for movie in missing)
                    and not self._maoyan_listing_in_hand(budget)):
                return
            listing = self._maoyan_listing(budget, reserve_seconds=2)
            if listing is None:
                return
            for movie in missing:
                row = listing.get(_normalize_title(movie.extra.get("official_chinese_title") or movie.title)) or {}
                poster_url = self._maoyan_poster_url(row.get("img"))
                # Only Maoyan's own picture host, over https.
                if not re.match(r"^https://[^/]*\.pipi\.cn/", poster_url or ""):
                    if not self._maoyan_poster_miss_stands(movie, now):
                        movie.extra[MAOYAN_POSTER_MISS] = {
                            "day": now.astimezone(SHANGHAI).date().isoformat(),
                            "retry_at": (now + MAOYAN_POSTER_RECHECK).isoformat(),
                        }
                    continue
                movie.extra.pop(MAOYAN_POSTER_MISS, None)
                movie.poster_url = poster_url
                movie.extra["poster_source"] = "maoyan"
                if budget.remaining_seconds() > 1:
                    self._download_posters([movie], session=budget)
        except TaskDeadlineExceeded:
            return  # the budget is spent; the next refresh tries again
        except TaskCancelled:
            raise
        except Exception as exc:  # optional: the placeholder stands until a poster is found
            logger.info("Maoyan posters unavailable for the official chart: %s", type(exc).__name__)

    @staticmethod
    def _apply_maoyan_scores(movie, row):
        movie_id = str(row.get("id") or "").strip()
        if movie_id.isdigit():
            movie.extra["maoyan_movie_id"] = movie_id
        for key, field_name in (("maoyan_score", "sc"), ("maoyan_wish", "wish"), ("maoyan_votes", "snum")):
            value = row.get(field_name)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
                movie.extra[key] = round(float(value), 1) if key == "maoyan_score" else int(value)

    @staticmethod
    def _apply_maoyan_facts(movie, detail):
        genres = "/".join(part for part in re.split(r"[,，/\s]+", _clean_text(detail.get("cat"))) if part)[:16]
        runtime = detail.get("dur")
        director = re.split(r"[,，]", _clean_text(detail.get("dir")))[0].strip()[:12]
        if genres:
            movie.extra["genres"] = genres
        if isinstance(runtime, int) and not isinstance(runtime, bool) and 30 <= runtime <= 400:
            movie.extra["runtime"] = runtime
        if director:
            movie.extra["director"] = director

    def _restore_local_poster(self, movie):
        """Attach only a decodable file belonging to the current poster URL."""
        movie.poster_path = ""
        if not movie.poster_url:
            return False
        path = self._poster_store().resolve(movie.poster_url, legacy=self._legacy_poster_cache_path(movie),
                                            protected_urls=self._protected_poster_urls())
        if path is None:
            return False
        movie.poster_path = str(path)
        return True

    def _complete_official_posters(self, movies, settings, device_config, budget):
        self._poster_movies = movies
        # Reattach local files even when the chart has used the network budget.
        missing = [movie for movie in movies if not self._restore_local_poster(movie)]
        auth = self._tmdb_auth(settings, device_config)
        language = str(settings.get("tmdbLanguage") or "zh-CN").strip() or "zh-CN"
        region = str(settings.get("tmdbRegion") or "CN").strip().upper()[:2] or "CN"

        def attempt(movie):
            value = movie.extra.get("poster_attempt", 0)
            return value if type(value) is int and value >= 0 else 0

        sequence = max((attempt(movie) for movie in movies), default=0)
        deferred_images = []
        # A slow/missing title cannot monopolize every later repair opportunity.
        for movie in sorted(missing, key=lambda item: (attempt(item), item.rank)):
            if budget.remaining_seconds() <= 0:
                break
            if not movie.poster_url and not auth:
                continue
            sequence += 1
            movie.extra["poster_attempt"] = sequence
            try:
                if movie.tmdb_id and not movie.poster_url:
                    # Previously identified covers share the same fair queue as
                    # searches, so a slow unmatched title cannot starve them.
                    self._fetch_official_poster_images(movie, budget, auth, language, region)
                    continue
                if not movie.poster_url and not movie.tmdb_id:
                    item = self._search_tmdb_movie(budget, auth, movie, language, region)
                    if not item:
                        continue
                    movie.tmdb_id = item.get("id")
                    movie.release_year = movie.release_year or str(item.get("release_date") or "")[:4]
                    movie.overview = movie.overview or item.get("overview") or ""
                    english = self._usable_english_title(item.get("original_title"), movie.title)
                    if english:
                        movie.extra["english_title"] = english
                    poster = item.get("poster_path")
                    if poster:
                        movie.poster_url = TMDB_IMAGE_BASE + poster
                        movie.extra.update(poster_source="tmdb", poster_market=region)
                    elif movie.tmdb_id:
                        deferred_images.append(movie)
                if movie.poster_url and budget.remaining_seconds() > 0:
                    self._download_posters([movie], session=budget)
            except TaskDeadlineExceeded:
                break
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("Official chart poster lookup failed for %s: %s", movie.title, type(exc).__name__)

        # A verified search may have no poster_path while its images endpoint
        # has a cover. Try this after the other movies' basic poster opportunities.
        if auth:
            for movie in deferred_images:
                if budget.remaining_seconds() <= 0:
                    break
                sequence += 1
                movie.extra["poster_attempt"] = sequence
                try:
                    self._fetch_official_poster_images(movie, budget, auth, language, region)
                except TaskDeadlineExceeded:
                    break
                except TaskCancelled:
                    raise
                except Exception as exc:
                    logger.warning("Official chart poster images failed for %s: %s", movie.title, type(exc).__name__)

        # What TMDB could not give, Maoyan may: its poster for a film still without one.
        self._maoyan_posters_for_missing(movies, budget)

        # Optional names come after every available basic poster. Search results
        # already supply an English original title for many international films.
        if auth and all(movie.poster_path for movie in movies):
            for movie in movies:
                if budget.remaining_seconds() <= 0:
                    break
                if not movie.tmdb_id or movie.extra.get("english_title"):
                    continue
                try:
                    detail = self._tmdb_get_json(budget, TMDB_MOVIE_URL.format(movie_id=movie.tmdb_id), auth, {"language": "en-US"})
                    english = self._usable_english_title(detail.get("title"), movie.title)
                    if english:
                        movie.extra["english_title"] = english
                except TaskDeadlineExceeded:
                    break
                except TaskCancelled:
                    raise
                except Exception as exc:
                    logger.warning("Official chart title lookup failed for %s: %s", movie.title, type(exc).__name__)
        logger.info("Official chart posters ready. | ready=%s total=%s budget_remaining_seconds=%.3f",
                    sum(bool(movie.poster_path) for movie in movies), len(movies), budget.remaining_seconds())

    def _fetch_official_poster_images(self, movie, budget, auth, language, region):
        poster_language = self._tmdb_poster_language(language)
        data = self._tmdb_get_json(budget, TMDB_MOVIE_IMAGES_URL.format(movie_id=movie.tmdb_id), auth,
                                  {"include_image_language": f"{poster_language},null"})
        poster, selected_language = self._select_tmdb_poster(data.get("posters") or [], poster_language)
        if poster:
            movie.poster_url = TMDB_IMAGE_BASE + poster
            movie.extra.update(poster_source="tmdb", poster_market=region, poster_language=selected_language)
            self._download_posters([movie], session=budget)

    @staticmethod
    def _source_now():
        return datetime.now(timezone.utc)

    def _load_movies(self, settings, items_count):
        source_mode = (settings.get("sourceMode") or "the_numbers").strip().lower()
        chart_url = settings.get("chartUrl") or DEFAULT_CHART_URL

        if source_mode == "official_china":
            if ACTIVE_BUDGET.get() is None:
                with ChinaFetchBudget():
                    return self._load_movies(settings, items_count)
            url = settings.get("mainlandRealtimeUrl") or ZGDYPW_REALTIME_URL
            with timed_stage("mainland_fetch"):
                html_text = self._fetch_text(url)
            with timed_stage("mainland_parse"):
                metadata = official_metadata(html_text, self._source_now())
                movies = self._parse_zgdypw_realtime(html_text, url)[:items_count]
                if not movies:
                    raise RuntimeError("Official China chart did not produce movies")
                for movie in movies:
                    validate_comprehensive_metrics(movie.extra.get("today_box_wan"), movie.extra.get("box_rate"))
                    movie.extra["source_metadata"] = dict(metadata)
            # Maoyan's available schema has no verified source time/service-fee
            # contract. Legacy mode remains available; do not mix its data here.
            return movies, ZGDYPW_SOURCE_LABEL

        if source_mode in CHINA_SOURCE_MODES:
            errors = []
            try:
                data = self._fetch_json(
                    settings.get("maoyanUrl") or MAOYAN_DASHBOARD_URL,
                    MAOYAN_HEADERS,
                )
                movies = self._parse_maoyan_dashboard(data)
                if movies:
                    return movies[:items_count], MAOYAN_SOURCE_LABEL
                errors.append("Maoyan mainland China chart did not produce movies.")
            except TaskCancelled:
                raise
            except Exception as exc:
                errors.append(f"Maoyan realtime chart: {exc}")
                if _http_status(exc) == 403:
                    # Since 2026-11 Maoyan's dashboard answers scripts with 403: an expected
                    # refusal, so the official chart below takes over without a warning.
                    logger.info("Maoyan dashboard refused the request (403); using the official China chart")
                else:
                    logger.warning(
                        "Maoyan realtime chart failed; trying official China box office: %s",
                        exc,
                    )

            try:
                mainland_realtime_url = (
                    settings.get("mainlandRealtimeUrl") or ZGDYPW_REALTIME_URL
                )
                html_text = self._fetch_text(mainland_realtime_url)
                movies = self._parse_zgdypw_realtime(
                    html_text,
                    mainland_realtime_url,
                )
                if movies:
                    return movies[:items_count], ZGDYPW_SOURCE_LABEL
                errors.append("Official China realtime chart did not produce movies.")
            except Exception as exc:
                errors.append(f"official China realtime chart: {exc}")
                logger.warning("Official China realtime chart failed: %s", exc)

            raise RuntimeError("; ".join(errors))

        if source_mode in {"the_numbers", "auto"}:
            html_text = self._fetch_text(chart_url)
            movies = self._parse_the_numbers_chart(html_text, chart_url)
            if movies:
                return movies[:items_count], "The Numbers"

        if source_mode == "auto":
            try:
                data = self._fetch_json(settings.get("maoyanUrl") or MAOYAN_DASHBOARD_URL, MAOYAN_HEADERS)
            except TaskCancelled:
                raise
            except Exception as exc:
                if _http_status(exc) != 403:
                    raise
                data = None  # Maoyan refuses scripts (403): the chart is simply unavailable
            movies = self._parse_maoyan_dashboard(data) if data else []
            if movies:
                return movies[:items_count], MAOYAN_SOURCE_LABEL

        raise RuntimeError("No box office chart source produced movies.")

    def _fetch_text(self, url):
        response = (ACTIVE_BUDGET.get() or get_http_session()).get(url, timeout=20, headers=REQUEST_HEADERS)
        response.raise_for_status()
        if not response.encoding:
            response.encoding = "utf-8"
        return response.text

    def _fetch_json(self, url, headers=None):
        response = get_http_session().get(url, timeout=16, headers=headers or REQUEST_HEADERS)
        response.raise_for_status()
        if not response.encoding:
            response.encoding = "utf-8"
        return response.json()

    def _parse_maoyan_dashboard(self, data):
        if isinstance(data, str):
            data = json.loads(data)
        rows = (((data or {}).get("movieList") or {}).get("data") or {}).get("list") or []
        movies = []
        seen_titles = set()

        for row in rows:
            info = (row or {}).get("movieInfo") or {}
            title = _clean_text(info.get("movieName"))
            if not title:
                continue
            normalized_title = _normalize_title(title)
            if normalized_title in seen_titles:
                continue
            seen_titles.add(normalized_title)

            release_info = _clean_text(info.get("releaseInfo"))
            box_rate = _clean_text(row.get("boxRate"))
            total_box = _clean_text(row.get("sumBoxDesc"))
            show_count = str(row.get("showCount") or "")
            show_count_rate = _clean_text(row.get("showCountRate"))

            movies.append(BoxOfficeMovie(
                rank=len(movies) + 1,
                title=title,
                weekend_gross=box_rate,
                total_gross=total_box,
                theaters=show_count,
                weeks=self._days_from_release_info(release_info),
                chart_url=MAOYAN_DASHBOARD_URL,
                localized_language="zh-CN",
                extra={
                    "source": "maoyan",
                    "maoyan_movie_id": str(info.get("movieId") or "").strip(),
                    "official_chinese_title": title,
                    "release_info": release_info,
                    "box_rate": box_rate,
                    "show_count_rate": show_count_rate,
                },
            ))

        return movies

    def _parse_zgdypw_realtime(
        self,
        html_text,
        chart_url=ZGDYPW_REALTIME_URL,
    ):
        match = re.search(
            r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*;</script>",
            html_text or "",
            flags=re.DOTALL,
        )
        if not match:
            return []
        try:
            state = json.loads(match.group(1))
        except (TypeError, ValueError):
            return []

        rows = ((state or {}).get("boxData") or {}).get("list") or []
        movies = []
        seen_titles = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = _clean_text(row.get("name"))
            if not title:
                continue
            normalized_title = _normalize_title(title)
            if normalized_title in seen_titles:
                continue
            seen_titles.add(normalized_title)

            release_days = row.get("releaseDays")
            weeks = str(release_days) if isinstance(release_days, int) and release_days > 0 else ""
            movies.append(BoxOfficeMovie(
                rank=len(movies) + 1,
                title=title,
                weekend_gross=_clean_text(row.get("salesRateDesc")),
                total_gross=_clean_text(row.get("sumSalesDesc")),
                weeks=weeks,
                chart_url=chart_url,
                localized_language="zh-CN",
                extra={
                    "source": "zgdypw_realtime",
                    "zgdypw_movie_code": str(row.get("code") or "").strip(),
                    "official_chinese_title": title,
                    "today_box_wan": _clean_text(row.get("salesInWanDesc")),
                    "box_rate": _clean_text(row.get("salesRateDesc")),
                    "show_count_rate": _clean_text(row.get("sessionRateDesc")),
                    "seat_rate": _clean_text(row.get("seatRateDesc")),
                    "online_rate": _clean_text(row.get("onlineSalesRateDesc")),
                },
            ))
        return movies

    def _days_from_release_info(self, value):
        match = re.search(r"\d+", str(value or ""))
        return match.group(0) if match else ""

    def _parse_the_numbers_chart(self, html_text, chart_url=DEFAULT_CHART_URL):
        parser = _TableParser(chart_url)
        parser.feed(html_text or "")
        movies = []
        seen_titles = set()
        unranked = {}
        chart_columns = {}
        chart_width = 0
        weekend = self._the_numbers_weekend(html_text)

        for row in parser.rows:
            cells = [cell.get("text", "") for cell in row]
            headings = [re.sub(r"[^a-z]", "", cell.lower()) for cell in cells]
            if "theaters" in headings or "theatres" in headings:
                chart_columns = {heading: index for index, heading in enumerate(headings)}
                chart_width = len(cells)
                continue
            if len(cells) < 3:
                continue
            rank = self._rank_from_cell(cells[0])
            if not rank and (len(cells) != chart_width or cells[0] not in {"-", "–", "—"}):
                continue

            title, title_link = self._movie_title_from_row(row)
            if not title:
                continue
            normalized_title = _normalize_title(title)
            if normalized_title in seen_titles:
                continue
            money_values = [value for value in (self._money_text(cell) for cell in cells) if value]
            weekend_gross = money_values[0] if money_values else ""
            if not rank:
                weekend_gross = self._unranked_weekend_gross(row, chart_columns, title_link)
                if not weekend_gross:
                    continue
            total_gross = money_values[-1] if len(money_values) > 1 else ""
            theaters = self._theater_count_from_cells(cells)
            weeks = self._last_small_int(cells)
            extra = {"chart_weekend": weekend} if weekend else {}
            theater_column = chart_columns.get("theaters", chart_columns.get("theatres"))
            if theater_column is not None and len(cells) == chart_width:
                # Rank and release days are integers too. Derived figures must use
                # the actual Theaters column, not the legacy integer heuristic.
                count = cells[theater_column].replace(",", "").strip()
                theaters = str(int(count)) if count.isdigit() and int(count) > 0 else ""
                extra["theaters_verified"] = bool(theaters)
                average_column = chart_columns.get("theateraverage", chart_columns.get("theatreaverage"))
                if theaters and average_column is not None:
                    extra["theater_average"] = self._money_text(cells[average_column])
                extra.update(self._the_numbers_movement(cells, chart_columns))

            movie = BoxOfficeMovie(
                rank=rank or 0,
                title=title,
                weekend_gross=weekend_gross,
                total_gross=total_gross,
                theaters=theaters,
                weeks=weeks,
                chart_url=title_link or chart_url,
                extra=extra,
            )
            if rank:
                movies.append(movie)
                seen_titles.add(normalized_title)
            else:
                unranked.setdefault(normalized_title, movie)

        pending = [movie for title, movie in unranked.items() if title not in seen_titles]
        if pending:
            self._fill_provisional_ranks(movies, pending)
        movies.sort(key=lambda movie: movie.rank)
        return movies

    @staticmethod
    def _unranked_weekend_gross(row, columns, title_link):
        """Require a linked film and its Gross, never a theater average or running total."""
        gross = columns.get("gross")
        title = columns.get("title", columns.get("movie"))
        if (columns.get("rank") != 0 or gross is None or title is None
                or "/movie/" not in title_link or row[title]["link"] != title_link):
            return ""
        value = row[gross]["text"]
        if not re.fullmatch(r"\$(?:\d{1,3}(?:,\d{3})+|\d+)", value) or not two_markets.money_value(value):
            return ""
        return value

    @staticmethod
    def _fill_provisional_ranks(movies, pending):
        """The Numbers can report grosses before assigning ranks. Keep its numbered places."""
        published = {movie.rank: two_markets.money_value(movie.weekend_gross) or 0 for movie in movies}
        pending.sort(key=lambda movie: two_markets.money_value(movie.weekend_gross), reverse=True)
        for rank in range(1, MAX_ITEMS + 1):
            if not pending:
                break
            gross = two_markets.money_value(pending[0].weekend_gross)
            # A missing report can leave a hole above a higher-grossing, numbered film.
            if rank in published or any(place > rank and amount > gross for place, amount in published.items()):
                continue
            movie = pending.pop(0)
            movie.rank = rank
            movie.extra["provisional_rank"] = True
            movies.append(movie)

    @staticmethod
    def _the_numbers_weekend(html_text):
        """The Friday the chart's weekend opens on ("2026-12-11"), read from the page's own heading
        ("Weekend Domestic Box Office ... December 11, 2026"); "" when the page does not say."""
        match = re.search(r"Weekend\s+Domestic\s+(?:Box\s+Office\s+)?(?:Chart\s+)?(?:for\s+)?"
                          r"([A-Z][a-z]+)\s+(\d{1,2}),\s+(\d{4})", html_text or "")
        if not match:
            return ""
        try:
            return datetime.strptime(" ".join(match.groups()), "%B %d %Y").date().isoformat()
        except ValueError:
            return ""

    @staticmethod
    def _the_numbers_movement(cells, columns):
        """Last week's rank ("(2)" -> 2, "(new)" -> "new"; a re-release's "(-)" is left out) and the
        change on last week's gross ("-39%", "+1,255%") from The Numbers' Prev and Weekly Change."""
        movement = {}
        prev_column, change_column = columns.get("prev"), columns.get("weeklychange")
        if prev_column is not None:
            previous = cells[prev_column].strip().strip("()").strip().lower()
            if previous.isdigit() and 0 < int(previous) < 1000:
                movement["previous_rank"] = int(previous)
            elif previous == "new":
                movement["previous_rank"] = "new"
        if change_column is not None:
            change = cells[change_column].strip()
            if re.fullmatch(r"[+-]\d{1,3}(?:,\d{3})*(?:\.\d+)?%", change):
                movement["weekly_change"] = change
        return movement

    def _movie_title_from_row(self, row):
        for cell in row[1:5]:
            text = cell.get("text", "")
            lower_link = (cell.get("link") or "").lower()
            if "/movie/" in lower_link and self._looks_like_title(text):
                return self._clean_movie_title(text), cell.get("link") or ""

        for cell in row[1:6]:
            text = cell.get("text", "")
            if self._looks_like_title(text):
                return self._clean_movie_title(text), cell.get("link") or ""
        return "", ""

    def _looks_like_title(self, text):
        value = _clean_text(text)
        if len(value) < 2 or "$" in value or "%" in value:
            return False
        if value.lower() in {"movie", "distributor", "gross", "theaters", "total"}:
            return False
        if re.fullmatch(r"[\d,.-]+", value):
            return False
        return any(char.isalpha() for char in value)

    def _clean_movie_title(self, text):
        text = _clean_text(text)
        text = re.sub(r"\s*\(\d{4}\)\s*$", "", text)
        return text.strip()

    def _rank_from_cell(self, value):
        match = re.search(r"\d+", str(value or ""))
        if not match:
            return None
        rank = int(match.group(0))
        return rank if 1 <= rank <= 200 else None

    def _money_text(self, value):
        match = re.search(r"\$[\d,]+(?:\.\d+)?\s*[KMB]?", str(value or ""), re.IGNORECASE)
        if not match:
            return ""
        return match.group(0).replace(" ", "")

    def _theater_count_from_cells(self, cells):
        candidates = []
        for cell in cells:
            raw = str(cell or "").replace(",", "").strip()
            if not raw.isdigit():
                continue
            value = int(raw)
            if 10 <= value <= 10000:
                candidates.append(str(value))
        return candidates[0] if candidates else ""

    def _last_small_int(self, cells):
        last = ""
        for cell in cells:
            raw = str(cell or "").strip()
            if re.fullmatch(r"\d{1,2}", raw):
                last = raw
        return last

    def _enrich_with_tmdb(self, movies, settings, device_config=None, *, session=None):
        session = session or get_http_session()
        for movie in movies:
            if isinstance(session, ChinaFetchBudget) and session.remaining_seconds() <= 0:
                break
            if not self._is_maoyan_movie(movie):
                continue
            try:
                self._enrich_with_maoyan_detail(movie, session)
            except Exception as exc:
                logger.warning("Maoyan detail lookup failed for %s: %s", movie.title, exc)

        auth = self._tmdb_auth(settings, device_config)
        if not auth:
            logger.info("TMDb credentials not configured; using Maoyan posters or placeholders.")
            return

        has_china_movies = any(self._is_mainland_movie(movie) for movie in movies)
        default_language = "zh-CN" if has_china_movies else "en-US"
        default_region = "CN" if has_china_movies else "US"
        language = (settings.get("tmdbLanguage") or default_language).strip() or default_language
        localized_language = (settings.get("localizedLanguage") or "zh-CN").strip() or "zh-CN"
        show_localized = self._truthy(settings.get("showLocalizedTitles"), True)
        region = (settings.get("tmdbRegion") or default_region).strip().upper()[:2] or default_region
        for movie in movies:
            if isinstance(session, ChinaFetchBudget) and session.remaining_seconds() <= 0:
                break
            if (
                self._is_maoyan_movie(movie)
                and movie.poster_url
                and movie.extra.get("poster_source") == "maoyan"
                and movie.extra.get("english_title")
            ):
                continue
            try:
                item = self._search_tmdb_movie(session, auth, movie, language, region)
                if not item:
                    continue
                movie.tmdb_id = item.get("id")
                poster_path, poster_language = self._best_tmdb_poster(item, session, auth, language)
                if poster_path and not movie.poster_url:
                    movie.poster_path = poster_path
                    movie.poster_url = TMDB_IMAGE_BASE + poster_path
                    movie.extra["poster_source"] = "tmdb"
                    if poster_language:
                        movie.extra["poster_language"] = poster_language
                    movie.extra["poster_market"] = region
                if not movie.release_year:
                    movie.release_year = str(item.get("release_date") or "")[:4]
                if not movie.overview:
                    movie.overview = item.get("overview") or ""
                if self._is_mainland_movie(movie):
                    if not movie.extra.get("english_title"):
                        english_title = self._tmdb_english_title(movie, item, session, auth)
                        if english_title:
                            movie.extra["english_title"] = english_title
                    movie.localized_title = ""
                elif show_localized and movie.tmdb_id:
                    self._enrich_localized_title(movie, session, auth, localized_language)
            except Exception as exc:
                logger.warning("TMDb lookup failed for %s: %s", movie.title, exc)

    def _enrich_with_maoyan_detail(self, movie, session):
        movie_id = str((movie.extra or {}).get("maoyan_movie_id") or "").strip()
        if not movie_id:
            return False

        response = session.get(
            MAOYAN_MOVIE_DETAIL_URL,
            params={"movieId": movie_id},
            headers=MAOYAN_MOVIE_HEADERS,
            timeout=12,
        )
        response.raise_for_status()
        detail = (response.json() or {}).get("detailMovie") or {}
        official_title = str(
            (movie.extra or {}).get("official_chinese_title") or movie.title or ""
        ).strip()
        if (
            str(detail.get("id") or "").strip() != movie_id
            or _normalize_title(detail.get("nm")) != _normalize_title(official_title)
        ):
            return False

        poster_url = self._maoyan_poster_url(detail.get("img"))
        if poster_url:
            movie.poster_url = poster_url
            movie.poster_path = ""
            movie.extra["poster_source"] = "maoyan"

        english_title = self._usable_english_title(detail.get("enm"), movie.title)
        if english_title:
            movie.extra["english_title"] = english_title

        release_date = _clean_text(detail.get("rt") or detail.get("pubDate"))
        if release_date:
            movie.release_year = release_date[:4]
            movie.extra["release_date"] = release_date

        overview = _clean_text(detail.get("dra"))
        if overview:
            movie.overview = overview
        return bool(poster_url or english_title)

    def _maoyan_poster_url(self, value):
        poster_url = _clean_text(value)
        if not poster_url or not re.match(r"^https?://[^/]*\.pipi\.cn/", poster_url):
            return poster_url
        base_url = poster_url.split("?", 1)[0]
        return f"{base_url}?imageView2/2/w/684/q/80"

    def _search_tmdb_movie(self, session, auth, movie, language, region):
        """TMDB's entry for the film from a search for its title; None when no result is accepted."""
        results = self._tmdb_get_json(session, TMDB_SEARCH_URL, auth, {
            "query": movie.title, "include_adult": "false", "language": language, "region": region,
        }).get("results") or []
        return self._select_tmdb_search_result(movie, results)

    def _select_tmdb_search_result(self, movie, results):
        if not results:
            return None
        if not self._is_mainland_movie(movie):
            return results[0]

        official_title = str(
            (movie.extra or {}).get("official_chinese_title") or movie.title or ""
        ).strip()
        normalized_official = _normalize_title(official_title)
        expected_year = str(movie.release_year or "")[:4]
        for item in results:
            candidate_titles = (
                item.get("title"),
                item.get("original_title"),
                item.get("name"),
                item.get("original_name"),
            )
            if normalized_official not in {
                _normalize_title(candidate) for candidate in candidate_titles if candidate
            }:
                continue
            candidate_year = str(item.get("release_date") or "")[:4]
            if expected_year and candidate_year and candidate_year != expected_year:
                continue
            return item
        return None

    def _best_tmdb_poster(self, item, session, auth, language):
        fallback_path = item.get("poster_path") or ""
        movie_id = item.get("id")
        poster_language = self._tmdb_poster_language(language)
        if not movie_id or not poster_language:
            return fallback_path, ""
        try:
            data = self._tmdb_get_json(
                session,
                TMDB_MOVIE_IMAGES_URL.format(movie_id=movie_id),
                auth,
                {"include_image_language": f"{poster_language},null"},
            )
            selected_path, selected_language = self._select_tmdb_poster(data.get("posters") or [], poster_language)
            if selected_path:
                return selected_path, selected_language
        except Exception as exc:
            title = item.get("title") or item.get("name") or movie_id
            logger.warning("TMDb poster image lookup failed for %s: %s", title, exc)
        return fallback_path, ""

    def _tmdb_poster_language(self, language):
        raw = str(language or "en-US").strip().lower()
        if not raw:
            return "en"
        return raw.replace("_", "-").split("-", 1)[0] or "en"

    def _select_tmdb_poster(self, posters, poster_language):
        desired = str(poster_language or "").lower()
        candidates = []
        for poster in posters:
            path = poster.get("file_path") or ""
            if not path:
                continue
            language = str(poster.get("iso_639_1") or "").lower()
            if language == desired:
                language_rank = 0
                selected_language = language
            elif not language:
                language_rank = 1
                selected_language = "und"
            else:
                language_rank = 2
                selected_language = language
            try:
                aspect_delta = abs(float(poster.get("aspect_ratio") or 0) - (2 / 3))
            except (TypeError, ValueError):
                aspect_delta = 9
            try:
                vote_average = float(poster.get("vote_average") or 0)
            except (TypeError, ValueError):
                vote_average = 0
            try:
                vote_count = int(poster.get("vote_count") or 0)
            except (TypeError, ValueError):
                vote_count = 0
            try:
                width = int(poster.get("width") or 0)
            except (TypeError, ValueError):
                width = 0
            candidates.append((language_rank, aspect_delta, -vote_average, -vote_count, -width, path, selected_language))
        if not candidates:
            return "", ""
        candidates.sort()
        return candidates[0][5], candidates[0][6]

    def _tmdb_english_title(self, movie, item, session, auth):
        candidates = []
        try:
            detail = self._tmdb_get_json(
                session,
                TMDB_MOVIE_URL.format(movie_id=movie.tmdb_id),
                auth,
                {"language": "en-US"},
            )
            candidates.extend([detail.get("title"), detail.get("original_title")])
        except Exception as exc:
            logger.warning("TMDb English title lookup failed for %s: %s", movie.title, exc)
        candidates.extend([item.get("title"), item.get("original_title"), item.get("name"), item.get("original_name")])
        for candidate in candidates:
            english = self._usable_english_title(candidate, movie.title)
            if english:
                return english
        return self._english_title_from_alternatives(movie, session, auth)

    def _english_title_from_alternatives(self, movie, session, auth):
        for country in ("US", "GB", "CA", "AU", "WW"):
            try:
                data = self._tmdb_get_json(
                    session,
                    TMDB_ALT_TITLES_URL.format(movie_id=movie.tmdb_id),
                    auth,
                    {"country": country},
                )
            except Exception as exc:
                logger.warning("TMDb English alternative title lookup failed for %s/%s: %s", movie.title, country, exc)
                continue
            for item in data.get("titles") or []:
                english = self._usable_english_title(item.get("title"), movie.title)
                if english:
                    return english
        return ""

    def _usable_english_title(self, value, chinese_title):
        title = _clean_text(value)
        if not title or _contains_cjk(title):
            return ""
        if title.casefold() == str(chinese_title or "").strip().casefold():
            return ""
        return title

    def _enrich_localized_title(self, movie, session, auth, language):
        try:
            detail = self._tmdb_get_json(
                session,
                TMDB_MOVIE_URL.format(movie_id=movie.tmdb_id),
                auth,
                {"language": language},
            )
            localized = self._usable_localized_title(detail.get("title"), movie.title)
            if not localized:
                localized = self._localized_title_from_alternatives(movie, session, auth, language)
            if localized:
                movie.localized_title = localized
                movie.localized_language = language
        except Exception as exc:
            logger.warning("TMDb localized title lookup failed for %s: %s", movie.title, exc)

    def _localized_title_from_alternatives(self, movie, session, auth, language):
        region = (language.split("-")[-1] if "-" in language else "CN").upper()
        data = self._tmdb_get_json(
            session,
            TMDB_ALT_TITLES_URL.format(movie_id=movie.tmdb_id),
            auth,
            {"country": region},
        )
        for item in data.get("titles") or []:
            if str(item.get("iso_3166_1") or "").upper() != region:
                continue
            localized = self._usable_localized_title(item.get("title"), movie.title)
            if localized:
                return localized
        return ""

    def _tmdb_get_json(self, session, url, auth, params=None):
        request_params = dict(params or {})
        headers = {}
        if auth["type"] == "bearer":
            headers["Authorization"] = f"Bearer {auth['value']}"
        else:
            request_params["api_key"] = auth["value"]

        response = session.get(url, params=request_params, headers=headers, timeout=12)
        response.raise_for_status()
        return response.json()

    def _usable_localized_title(self, value, english_title):
        title = _clean_text(value)
        if not title or not _contains_cjk(title):
            return ""
        if title.casefold() == str(english_title or "").strip().casefold():
            return ""
        return title

    def _tmdb_auth(self, settings, device_config=None):
        bearer = (
            self._setting_secret(settings, "tmdbBearerToken")
            or self._env_secret(settings.get("tmdbBearerTokenEnv"), [
                "TMDB_BEARER_TOKEN",
                "TMDB_READ_ACCESS_TOKEN",
                "TMDB_ACCESS_TOKEN",
                "TMDB_Access_Token",
                "THEMOVIEDB_BEARER_TOKEN",
            ], device_config)
        )
        if bearer:
            return {"type": "bearer", "value": bearer}

        api_key = (
            self._setting_secret(settings, "tmdbApiKey")
            or self._env_secret(settings.get("tmdbApiKeyEnv"), [
                "TMDB_API_KEY",
                "THEMOVIEDB_API_KEY",
            ], device_config)
        )
        if api_key:
            return {"type": "api_key", "value": api_key}
        return None

    def _truthy(self, value, default=False):
        if value is None:
            return bool(default)
        return str(value).strip().lower() not in {"0", "false", "off", "no", "none"}

    def _force_refresh_requested(self, settings):
        truthy = {"1", "true", "yes", "on"}
        for key in ("forceRefresh", "force_refresh"):
            value = (settings or {}).get(key)
            if isinstance(value, bool):
                if value:
                    return True
            elif str(value or "").strip().lower() in truthy:
                return True
        return False

    def _setting_secret(self, settings, key):
        value = str(settings.get(key) or "").strip()
        return value or ""

    def _env_secret(self, preferred_name, fallback_names, device_config=None):
        names = []
        preferred = str(preferred_name or "").strip()
        if preferred:
            names.append(preferred)
        names.extend(name for name in fallback_names if name not in names)
        for name in names:
            value = str(os.getenv(name) or "").strip()
            if value:
                return value
            if device_config and hasattr(device_config, "load_env_key"):
                try:
                    value = str(device_config.load_env_key(name) or "").strip()
                except Exception:
                    value = ""
                if value:
                    return value
        return ""

    def _download_posters(self, movies, *, session=None):
        for movie in movies:
            if not movie.poster_url:
                continue
            try:
                if self._restore_local_poster(movie):
                    continue
                if isinstance(session, ChinaFetchBudget) and session.remaining_seconds() <= 0:
                    break
                response = (session or get_http_session()).get(
                    movie.poster_url,
                    timeout=18,
                    headers=IMAGE_HEADERS,
                    stream=True,
                )
                with safe_open_image_response(response) as decoded, decoded.convert("RGB") as image:
                    path = self._poster_store().save(movie.poster_url, image, protected_urls=self._protected_poster_urls())
                movie.poster_path = str(path)
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("Poster download failed for %s: %s", movie.title, exc)

    def _render_chart(self, dimensions, movies, settings, source_label, generated_at, stale=False):
        width, height = dimensions
        colors = self._palette(settings)
        image = Image.new("RGB", dimensions, colors["paper"])
        draw = ImageDraw.Draw(image)

        self._draw_cinema_background(image, colors)
        margin = max(14, width // 44)
        header_h = max(54, height // 8)
        footer_h = max(24, height // 20)
        accent = colors["accent"]

        title_font = self._font(max(24, height // 14), bold=True)
        subtitle_font = self._font(max(12, height // 34))
        rank_font = self._font(max(22, height // 12), bold=True)
        movie_font = self._font(max(18, height // 23), bold=True)
        primary_cjk_font = self._font(max(22, height // 20), bold=True, cjk=True)
        secondary_latin_font = self._font(max(14, height // 32), bold=True)
        row_primary_cjk_font = self._font(max(19, height // 24), bold=True, cjk=True)
        row_secondary_latin_font = self._font(max(12, height // 38), bold=True)
        small_font = self._font(max(11, height // 42))
        metric_font = self._font(max(16, height // 27), bold=True)
        copy = self._chart_copy(settings, source_label, len(movies))
        if stale and self._is_china_chart(settings, source_label):
            copy.update(subtitle=f"历史榜 TOP {len(movies)}", primary_metric_label="当日占比")

        title_drawn = False
        if self._is_china_chart(settings, source_label):
            title_drawn = self._draw_china_title_wordmark(
                image,
                self._china_title_wordmark_box(width, height, margin),
            )
        else:
            title_drawn = self._draw_north_america_title_wordmark(
                image,
                self._north_america_title_wordmark_box(width, height, margin),
            )
        if not title_drawn:
            draw.text((margin, margin - 2), copy["title"], fill=colors["ink"], font=title_font)
            draw.text((margin, margin + int(header_h * 0.58)), copy["subtitle"], fill=accent, font=subtitle_font)

        metadata = (movies[0].extra or {}).get("source_metadata") if movies else None
        meta = self._updated_text(generated_at, source_label, stale, movies)
        if self._is_china_chart(settings, source_label):
            source_time = self._parse_datetime((metadata or {}).get("source_updated_at"))
            when = source_time.astimezone(SHANGHAI).strftime("%m/%d %H:%M") if source_time else "时间未知"
            scope = " 综合票房·含服务费" if metadata else ""
            meta = f"{'旧数据 ' if stale else ''}{source_label} 北京时间 {when}{scope}"
        meta_w = draw.textlength(meta, font=small_font)
        draw.text((width - margin - meta_w, margin + int(header_h * 0.62)), meta, fill=colors["muted"], font=small_font)

        top = margin + header_h
        bottom = height - margin - footer_h
        hero = movies[0]
        poster_w = max(156, int(width * 0.255))
        poster_h = min(bottom - top, int(poster_w * 1.48))
        poster_x = margin
        poster_y = top + max(0, (bottom - top - poster_h) // 2)
        self._paste_poster(image, hero, (poster_x, poster_y, poster_w, poster_h), colors)

        badge_size = max(42, height // 9)
        draw.rounded_rectangle(
            (poster_x - 1, poster_y - 1, poster_x + badge_size + 10, poster_y + badge_size),
            radius=4,
            fill=accent,
        )
        draw.text((poster_x + 9, poster_y + 4), "#1", fill=colors["paper"], font=rank_font)

        list_x = poster_x + poster_w + max(18, width // 38)
        list_w = width - list_x - margin
        hero_primary, hero_secondary = self._display_titles(hero)
        hero_primary_font = primary_cjk_font if hero.localized_title else movie_font
        hero_title = self._fit_text(draw, hero_primary, hero_primary_font, list_w)
        draw.text((list_x, top + 4), hero_title, fill=colors["ink"], font=hero_primary_font)
        metric_y = top + 31
        if hero_secondary:
            hero_secondary = self._fit_text(draw, hero_secondary, secondary_latin_font, list_w)
            draw.text((list_x, top + 35), hero_secondary, fill=colors["localized"], font=secondary_latin_font)
            metric_y = top + 62
        metric_label = copy["primary_metric_label"]
        metric_label_w = int(draw.textlength(metric_label, font=small_font))
        draw.text((list_x, metric_y + 5), metric_label, fill=colors["muted"], font=small_font)
        draw.text((list_x + metric_label_w + 16, metric_y), hero.weekend_gross or "--", fill=accent, font=metric_font)
        if hero.total_gross:
            draw.text((list_x, metric_y + 33), f"{copy['total_prefix']} {hero.total_gross}", fill=colors["muted"], font=small_font)

        row_top = top + max(112, height // 4)
        self._draw_cinema_placeholder(
            image,
            self._cinema_placeholder_box(width, height, margin, top, row_top),
        )
        remaining = movies[1:]
        row_count = max(1, len(remaining))
        row_h = max(58, int((bottom - row_top) / row_count))
        mini_w = max(36, int(row_h * 0.46))
        mini_h = max(50, min(row_h - 10, int(mini_w * 1.48)))

        for index, movie in enumerate(remaining):
            y = row_top + index * row_h
            if index:
                draw.line((list_x, y - 5, width - margin, y - 5), fill=colors["line"], width=1)
            self._paste_poster(image, movie, (list_x, y, mini_w, mini_h), colors)
            rank = f"#{movie.rank}"
            draw.text((list_x + mini_w + 10, y + 2), rank, fill=accent, font=metric_font)
            title_x = list_x + mini_w + 58
            primary_title, secondary_title = self._display_titles(movie)
            primary_font = row_primary_cjk_font if movie.localized_title else movie_font
            title = self._fit_text(draw, primary_title, primary_font, width - margin - title_x)
            draw.text((title_x, y + 2), title, fill=colors["ink"], font=primary_font)
            detail_y = y + 31
            if secondary_title:
                secondary_title = self._fit_text(draw, secondary_title, row_secondary_latin_font, width - margin - title_x)
                draw.text((title_x, y + 25), secondary_title, fill=colors["localized"], font=row_secondary_latin_font)
                detail_y = y + 43
            draw.text((title_x, detail_y), movie.weekend_gross or "--", fill=colors["muted"], font=small_font)
            if movie.total_gross:
                total = f"{copy['total_prefix']} {movie.total_gross}"
                total_w = draw.textlength(total, font=small_font)
                draw.text((width - margin - total_w, detail_y), total, fill=colors["muted"], font=small_font)

        footer = self._poster_footer(copy, movies)
        draw.text((margin, height - margin - footer_h + 8), footer, fill=colors["muted"], font=small_font)
        return image

    def _paste_poster(self, target, movie, box, colors):
        x, y, w, h = box
        poster = self._load_poster(movie, (w, h))
        if poster is None:
            poster = self._placeholder_poster(movie, (w, h), colors)
        poster = ImageOps.fit(poster.convert("RGB"), (w, h), method=Image.Resampling.LANCZOS)
        target.paste(poster, (x, y))
        draw = ImageDraw.Draw(target)
        draw.rectangle((x, y, x + w - 1, y + h - 1), outline=colors["outline"], width=1)

    def _load_poster(self, movie, size):
        path = movie.poster_path or ""
        if not path or not Path(path).is_file():
            return None
        try:
            with Image.open(path) as image:
                return image.convert("RGB")
        except Exception:
            return None

    def _placeholder_poster(self, movie, size, colors):
        w, h = size
        key = hashlib.sha256(movie.title.encode("utf-8")).digest()
        base = (55 + key[0] // 3, 38 + key[1] // 4, 48 + key[2] // 5)
        image = Image.new("RGB", size, base)
        draw = ImageDraw.Draw(image)
        for i in range(0, h, max(8, h // 10)):
            color = tuple(max(0, min(255, channel + ((i // 8) % 5) * 10)) for channel in base)
            draw.rectangle((0, i, w, min(h, i + max(5, h // 18))), fill=color)
        # A small poster is just the clapperboard art; a large one also names the film below it.
        titled = w >= 80
        art = self._load_poster_placeholder_art()
        art_bottom = int(h * 0.62) if titled else h
        if art is not None:
            fitted = ImageOps.contain(art, (int(w * 0.78), int(art_bottom * 0.82)), method=Image.Resampling.LANCZOS)
            ink = Image.new("RGB", fitted.size, colors["paper"])
            image.paste(ink, ((w - fitted.width) // 2, (art_bottom - fitted.height) // 2 + h // 40),
                        fitted.getchannel("A"))
        if not titled and art is not None:
            return image
        font = self._font(max(12, w // 7), bold=True)
        title = glyph_safe_text(movie.title, font)
        words = title.upper().split() if " " in title else list(title)
        lines = self._wrap_words(draw, words, font, w - 14, max_lines=3)
        if " " not in title:
            lines = [line.replace(" ", "") for line in lines]
        total_h = len(lines) * (font.size + 2)
        start_y = art_bottom + max(4, (h - art_bottom - total_h) // 2) if art is not None else max(8, (h - total_h) // 2)
        for line in lines:
            line_w = draw.textlength(line, font=font)
            draw.text(((w - line_w) / 2, start_y), line, fill=colors["paper"], font=font)
            start_y += font.size + 2
        return image

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_poster_placeholder_art():
        """The generated clapperboard silhouette (alpha only matters), or None when it is missing."""
        try:
            with Image.open(PLUGIN_DIR / "assets" / POSTER_PLACEHOLDER_FILE) as source:
                return source.convert("RGBA")
        except (OSError, ValueError):
            return None

    def _draw_cinema_background(self, image, colors):
        image.paste(colors["paper"], (0, 0, image.width, image.height))

    def _cinema_placeholder_box(self, width, height, margin, top, row_top):
        target_w, target_h = CINEMA_PLACEHOLDER_SIZE
        draw_w = min(target_w, max(180, int(width * 0.375)))
        draw_h = min(target_h, max(58, int(height * 0.1875)))
        x = width - margin - draw_w
        y = max(top + 24, row_top - draw_h)
        return (int(x), int(y), int(draw_w), int(draw_h))

    def _draw_cinema_placeholder(self, image, box):
        asset = self._load_cinema_placeholder_asset()
        if asset is None:
            return
        x, y, w, h = [int(value) for value in box]
        if w <= 0 or h <= 0:
            return
        try:
            fitted = ImageOps.contain(asset, (w, h), method=Image.Resampling.LANCZOS)
            paste_x = x + (w - fitted.width) // 2
            paste_y = y + (h - fitted.height) // 2
            image.paste(fitted.convert("RGB"), (paste_x, paste_y), fitted.getchannel("A"))
        except Exception as exc:
            logger.warning("Cinema placeholder asset unavailable: %s", exc)

    def _china_title_wordmark_box(self, width, height, margin):
        target_w, target_h = CHINA_TITLE_WORDMARK_DISPLAY_SIZE
        draw_w = min(target_w, max(196, round(width * 0.336)))
        draw_h = min(target_h, max(43, round(height * 0.126)))
        x = max(0, margin - 3)
        y = max(0, margin - max(8, height // 70))
        return (int(x), int(y), int(draw_w), int(draw_h))

    def _north_america_title_wordmark_box(self, width, height, margin):
        target_w, target_h = NORTH_AMERICA_TITLE_WORDMARK_DISPLAY_SIZE
        draw_w = min(target_w, max(236, round(width * 0.404)))
        draw_h = min(target_h, max(52, round(height * 0.151)))
        x = margin
        y = max(0, margin - max(8, height // 70))
        return (int(x), int(y), int(draw_w), int(draw_h))

    def _draw_north_america_title_wordmark(self, image, box):
        asset = self._load_north_america_title_wordmark_asset()
        if asset is None:
            return False
        x, y, w, h = [int(value) for value in box]
        if w <= 0 or h <= 0:
            return False
        try:
            fitted = ImageOps.contain(asset, (w, h), method=Image.Resampling.LANCZOS)
            visible_bbox = fitted.getchannel("A").getbbox()
            visible_left = visible_bbox[0] if visible_bbox else 0
            paste_x = x - visible_left - 2
            paste_y = y + (h - fitted.height) // 2
            image.paste(fitted.convert("RGB"), (paste_x, paste_y), fitted.getchannel("A"))
            return True
        except Exception as exc:
            logger.warning("North America title wordmark asset unavailable: %s", exc)
            return False

    def _draw_china_title_wordmark(self, image, box):
        asset = self._load_china_title_wordmark_asset()
        if asset is None:
            return False
        x, y, w, h = [int(value) for value in box]
        if w <= 0 or h <= 0:
            return False
        try:
            fitted = ImageOps.contain(asset, (w, h), method=Image.Resampling.LANCZOS)
            paste_x = x
            paste_y = y + (h - fitted.height) // 2
            image.paste(fitted.convert("RGB"), (paste_x, paste_y), fitted.getchannel("A"))
            return True
        except Exception as exc:
            logger.warning("China title wordmark asset unavailable: %s", exc)
            return False

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_china_title_wordmark_asset():
        path = PLUGIN_DIR / CHINA_TITLE_WORDMARK_FILE
        if not path.is_file():
            return None
        try:
            with Image.open(path) as image:
                image.load()
                return ImageOps.exif_transpose(image).convert("RGBA")
        except Exception as exc:
            logger.warning("Could not load China title wordmark asset %s: %s", path, exc)
            return None

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_north_america_title_wordmark_asset():
        path = PLUGIN_DIR / NORTH_AMERICA_TITLE_WORDMARK_FILE
        if not path.is_file():
            return None
        try:
            with Image.open(path) as image:
                image.load()
                return ImageOps.exif_transpose(image).convert("RGBA")
        except Exception as exc:
            logger.warning("Could not load North America title wordmark asset %s: %s", path, exc)
            return None
    @staticmethod
    @lru_cache(maxsize=1)
    def _load_cinema_placeholder_asset():
        path = PLUGIN_DIR / CINEMA_PLACEHOLDER_FILE
        if not path.is_file():
            return None
        try:
            with Image.open(path) as image:
                image.load()
                return ImageOps.exif_transpose(image).convert("RGBA")
        except Exception as exc:
            logger.warning("Could not load cinema placeholder asset %s: %s", path, exc)
            return None

    def _chart_copy(self, settings, source_label, count):
        if self._is_china_chart(settings, source_label):
            return {
                "title": "\u4e2d\u56fd\u5927\u9646\u7535\u5f71\u7968\u623f",
                "subtitle": f"\u5b9e\u65f6\u699c TOP {count}",
                "primary_metric_label": "\u4eca\u65e5\u5360\u6bd4",
                "total_prefix": "\u7d2f\u8ba1",
                "footer_maoyan": "\u6d77\u62a5: \u732b\u773c\u7535\u5f71",
                "footer_mixed": "\u6d77\u62a5: \u732b\u773c\u7535\u5f71 / TMDb",
                "footer_tmdb": "\u6d77\u62a5: TMDb",
                "footer_placeholder": "\u6d77\u62a5: \u672c\u5730\u5360\u4f4d\u56fe / TMDb \u672a\u914d\u7f6e",
            }
        return {
            "title": "NORTH AMERICA BOX OFFICE",
            "subtitle": f"WEEKEND TOP {count}",
            "primary_metric_label": "WEEKEND",
            "total_prefix": "Total",
            "footer_tmdb": "Posters: TMDb",
            "footer_placeholder": "Posters: local placeholders until TMDb is configured",
        }

    def _poster_footer(self, copy, movies):
        sources = set()
        for movie in movies:
            if not movie.poster_url:
                continue
            source = str((movie.extra or {}).get("poster_source") or "").strip().lower()
            if not source:
                source = "maoyan" if "pipi.cn" in movie.poster_url else "tmdb"
            sources.add(source)

        if not sources:
            return copy["footer_placeholder"]
        if "maoyan" in sources and "tmdb" in sources:
            return copy.get("footer_mixed", copy["footer_tmdb"])
        if "maoyan" in sources:
            return copy.get("footer_maoyan", copy["footer_tmdb"])
        return copy["footer_tmdb"]

    def _is_china_chart(self, settings, source_label):
        source_mode = str((settings or {}).get("sourceMode") or "").strip().lower()
        return source_mode in CHINA_SOURCE_MODES or str(source_label or "") in {
            MAOYAN_SOURCE_LABEL,
            ZGDYPW_SOURCE_LABEL,
        }

    def _palette(self, settings):
        theme = settings.get("_inkypi_theme") or self.resolve_theme(settings, None)
        if theme.get("mode") != "night":
            return {
                "mode": "paper",
                "paper": (239, 233, 215),
                "ink": (32, 35, 36),
                "muted": (91, 85, 74),
                "accent": (176, 41, 45),
                "localized": (115, 72, 58),
                "line": (208, 198, 178),
                "outline": (40, 40, 38),
                "shadow": (224, 216, 196),
            }
        palette = theme["palette"]
        return {
            "mode": "cinema" if theme["mode"] == "night" else "paper",
            "paper": tuple(palette["background"]),
            "ink": tuple(palette["ink"]),
            "muted": tuple(palette["muted"]),
            "accent": tuple(palette["accent"]),
            "localized": tuple(palette["accent"]),
            "line": tuple(palette["rule"]),
            "outline": tuple(palette["ink"]),
            "shadow": tuple(palette["panel"]),
        }

    def _write_box_office_context(self, movies, source_label, generated_at, stale):
        write_context(
            "box_office_top_movies",
            {
                "kind": "box_office_chart",
                "source": source_label,
                "summary": self._context_summary(source_label, movies),
                "facts": [
                    {"label": "source", "value": source_label},
                    {"label": "stale", "value": str(bool(stale)).lower()},
                ],
                "items": [movie.to_dict() for movie in movies],
            },
            generated_at=generated_at,
            ttl_seconds=8 * 60 * 60,
        )

    def _display_dimensions(self, device_config):
        return self.get_dimensions(device_config)

    def _cache_key(self, settings, _dimensions, items_count, device_config=None):
        raw = "|".join([
            STATE_VERSION,
            str(items_count),
            settings.get("sourceMode") or "the_numbers",
            settings.get("chartUrl") or DEFAULT_CHART_URL,
            settings.get("maoyanUrl") or MAOYAN_DASHBOARD_URL,
            settings.get("mainlandRealtimeUrl") or ZGDYPW_REALTIME_URL,
            settings.get("tmdbLanguage") or "en-US",
            settings.get("tmdbRegion") or "US",
            settings.get("localizedLanguage") or "zh-CN",
            str(self._truthy(settings.get("showLocalizedTitles"), True)),
            "tmdb-configured" if self._tmdb_auth(settings, device_config) else "tmdb-missing",
        ])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _cache_state_version(self):
        return STATE_VERSION

    def _read_cache(self, *, quiet=False):
        path = self._cache_path()
        try:
            if path.is_file():
                return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            if not quiet:
                logger.warning("Could not read box office cache: %s", exc)
        return {}

    def _write_cache(self, payload):
        path = self._cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.replace(tmp, path)
        except PermissionError:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    def _cache_is_fresh(self, cache, cache_key, cache_hours):
        if cache.get("version") != STATE_VERSION or cache.get("cache_key") != cache_key:
            return False
        generated = self._parse_datetime(cache.get("generated_at"))
        if not generated:
            return False
        if not cache.get("movies"):
            return False
        return datetime.now(timezone.utc) - generated.astimezone(timezone.utc) < timedelta(hours=cache_hours)

    def _cache_path(self):
        return self._cache_dir() / "box_office_cache.json"

    def _cache_dir(self):
        return self.cache_dir(env_var="INKYPI_BOX_OFFICE_CACHE", leaf=".box_office_top_movies_cache", create=False)

    def _poster_cache_path(self, movie):
        return self._poster_store().path(movie.poster_url or movie.title)

    def _updated_text(self, generated_at, source_label, stale, movies=()):
        when = generated_at.strftime("%m/%d %H:%M") if isinstance(generated_at, datetime) else ""
        prefix = "\u65e7\u6570\u636e " if stale and self._is_china_chart({}, source_label) else ("STALE " if stale else "")
        provisional = "Provisional · " if two_markets.has_provisional_ranks(movies) else ""
        return f"{prefix}{provisional}{source_label} {when}".strip()

    def _context_summary(self, source_label, movies):
        prefix = "\u4e2d\u56fd\u5927\u9646\u7535\u5f71\u7968\u623f: " if self._is_china_chart({}, source_label) else "North America box office: "
        return prefix + ", ".join(self._context_movie_name(movie) for movie in movies[:3])

    def _parse_datetime(self, value):
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(str(value))
        except Exception:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed

    def _now_for_device(self, device_config):
        try:
            import pytz
            timezone_name = device_config.get_config("timezone", default="UTC")
            return datetime.now(pytz.timezone(timezone_name))
        except Exception:
            return datetime.now(timezone.utc)

    def _fallback_image(self, dimensions, title, subtitle):
        image = Image.new("RGB", dimensions, (239, 233, 215))
        draw = ImageDraw.Draw(image)
        width, height = dimensions
        title_font = self._font(max(30, width // 12), bold=True)
        subtitle_font = self._font(max(18, width // 28))
        self._draw_centered(draw, title, width // 2, height // 2 - 26, title_font, (32, 35, 36))
        self._draw_centered(draw, subtitle, width // 2, height // 2 + 28, subtitle_font, (91, 85, 74))
        return image

    def _draw_centered(self, draw, text, x, y, font, fill):
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text((x - (bbox[2] - bbox[0]) // 2, y - (bbox[3] - bbox[1]) // 2), text, font=font, fill=fill)

    def _fit_text(self, draw, text, font, max_width):
        # Titles such as "小猪佩奇·完美假期" carry punctuation some device fonts lack.
        original = glyph_safe_text(str(text or "").strip(), font)
        value = original
        if draw.textlength(value, font=font) <= max_width:
            return value
        suffix = "..."
        while value and draw.textlength(value + suffix, font=font) > max_width:
            value = value[:-1].rstrip()
        return value + suffix if value else original[:1]

    def _wrap_words(self, draw, words, font, max_width, max_lines=4):
        lines = []
        line = ""
        for word in words:
            candidate = f"{line} {word}".strip()
            if line and draw.textlength(candidate, font=font) > max_width:
                lines.append(line)
                line = word
                if len(lines) >= max_lines - 1:
                    break
            else:
                line = candidate
        if line and len(lines) < max_lines:
            lines.append(self._fit_text(draw, line, font, max_width))
        return lines or [""]

    def _font(self, size, bold=False, cjk=False):
        font = get_base_ui_font(int(size), bold=bool(bold))
        if not cjk or self._font_has_cjk_glyphs(font):
            return font

        cjk_paths = [
            PLUGIN_FONT_DIR / "NotoSansSC-VF.ttf",
            STATIC_FONT_DIR / "NotoSansSC-VF.ttf",
            STATIC_FONT_DIR / "LXGWWenKai-Regular.ttf",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" if bold else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf" if bold else "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
            "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc" if bold else "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        ]
        for path in cjk_paths:
            candidate = self._font_from_path(path, size, bold)
            if candidate is not None and self._font_has_cjk_glyphs(candidate):
                return candidate
        logger.warning(
            "Shared base font lacks CJK glyphs for BoxOfficeTopMovies; "
            "using the shared fallback."
        )
        return font

    def _default_yahei_font(self, size, bold=False):
        return get_base_ui_font(int(size), bold=bool(bold))

    def _font_from_path(self, path, size, bold=False):
        try:
            path = Path(path)
            if path.is_file():
                return self._load_font(str(path), size, bold)
        except Exception:
            return None
        return None

    def _load_font(self, path, size, bold=False):
        font = load_font(path, size)
        if bold and hasattr(font, "get_variation_axes") and hasattr(font, "set_variation_by_axes"):
            try:
                values = []
                changed = False
                for axis in font.get_variation_axes():
                    axis_name = axis.get("name", b"")
                    if isinstance(axis_name, bytes):
                        axis_name = axis_name.decode("utf-8", errors="ignore")
                    default = axis.get("default")
                    if "weight" in str(axis_name).lower():
                        values.append(700)
                        changed = True
                    else:
                        values.append(default)
                if changed:
                    font.set_variation_by_axes(values)
            except Exception:
                pass
        return font

    @staticmethod
    def _font_has_cjk_glyphs(font):
        signatures = set()
        for char in CJK_FONT_SAMPLE:
            try:
                bbox = font.getbbox(char)
            except Exception:
                return False
            if not bbox:
                return False
            width = max(1, bbox[2] - bbox[0] + 8)
            height = max(1, bbox[3] - bbox[1] + 8)
            glyph = Image.new("L", (width, height), 0)
            glyph_draw = ImageDraw.Draw(glyph)
            glyph_draw.text((4 - bbox[0], 4 - bbox[1]), char, font=font, fill=255)
            if glyph.getbbox() is None:
                return False
            signatures.add(hashlib.sha1(glyph.tobytes()).hexdigest())
        return len(signatures) >= min(3, len(CJK_FONT_SAMPLE))

    def _bounded_int(self, value, default, minimum, maximum):
        return bounded_int(value, default, minimum, maximum)

    def _context_movie_name(self, movie):
        if self._is_mainland_movie(movie):
            chinese_title = movie.extra.get("official_chinese_title") or movie.title
            english_title = movie.extra.get("english_title") or ""
            return f"{chinese_title} ({english_title})" if english_title else chinese_title
        if movie.localized_title:
            return f"{movie.localized_title} ({movie.title})"
        return movie.title

    def _display_titles(self, movie):
        if self._is_mainland_movie(movie):
            return movie.extra.get("official_chinese_title") or movie.title, movie.extra.get("english_title") or ""
        if movie.localized_title:
            return movie.localized_title, movie.title
        return movie.title, ""

    def _is_maoyan_movie(self, movie):
        return str((movie.extra or {}).get("source") or "").lower() == "maoyan"

    def _is_mainland_movie(self, movie):
        return str((movie.extra or {}).get("source") or "").lower() in MAINLAND_MOVIE_SOURCES


def _clean_text(value):
    value = html.unescape(str(value or ""))
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _normalize_title(value):
    return "".join(char.casefold() for char in str(value or "") if char.isalnum())


def _http_status(error):
    """The HTTP status of a requests or http_client error, or None."""
    status = getattr(error, "status", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _contains_cjk(value):
    return any("\u4e00" <= char <= "\u9fff" for char in str(value or ""))
