from utils.resource_cache import cached_resource_image, prune_resource_images
import hashlib
from plugins.base_plugin import steam_studios
from plugins.base_plugin.base_plugin import BasePlugin
from plugins.context_cache import write_context
from plugins.steam_charts import store_data
from plugins.steam_charts.overview_page import LiveOverviewMixin
from plugins.steam_charts.overview_titles import STRIP_CENTRING, STRIP_SIZE
from runtime.refresh_contracts import TaskCancelled
from utils.app_utils import (
    font_file_uri,
    resolve_base_ui_font_path,
)
from utils.content_fonts import CJK_PATH, LATIN_PATHS, content_font
from utils.steam_font import private_path as steam_private_path
from utils.atomic_file import atomic_write_json
from utils.http_client import HttpStatusError, get_http_client
from utils.draw_utils import fit_text as fit_text_to_width
from utils.image_badges import draw_image_badge
from utils.safe_image import ImageLimits, safe_open_base64_image, safe_open_image
from utils.theme_utils import get_theme_context, get_theme_palette, rgb_to_hex
import base64
import concurrent.futures
from contextvars import ContextVar
from io import BytesIO
from functools import lru_cache
from bs4 import BeautifulSoup
from urllib.parse import urlsplit
from pathlib import Path
from PIL import Image, ImageDraw, ImageOps
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import logging
import html
import json
import os
import re
import subprocess
import threading
import time
import zlib
from utils.cache_manager import touch_in_use

logger = logging.getLogger(__name__)

MAX_PROVIDER_IO_WORKERS = 4
# The boards' last two orders, for each row's move since the order last changed.
RANK_STATE_FILE = "board_ranks.json"


SPARKLINE_INK = (6, 78, 59)
LINE_SPARKLINE_AMPLIFICATION = 1.55
LINE_SPARKLINE_EDGE_PADDING = 2.0
STEAM_CAPSULE_IMAGE_LIMITS = ImageLimits(max_bytes=4 * 1024 * 1024)
STEAM_LOCAL_ASSET_IMAGE_LIMITS = ImageLimits(
    max_bytes=2 * 1024 * 1024,
    max_width=1024,
    max_height=1024,
    max_pixels=1024 * 1024,
)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
BOLD_SAFE_MIDDLE_DOT = "\u2027"
TRUE_SETTING_VALUES = {"1", "true", "yes", "on"}
FALSE_SETTING_VALUES = {"0", "false", "no", "off"}
MIDDLE_DOT_DISPLAY_TRANSLATION = str.maketrans({
    "\u00b7": BOLD_SAFE_MIDDLE_DOT,
    "\u2219": BOLD_SAFE_MIDDLE_DOT,
    "\u0387": BOLD_SAFE_MIDDLE_DOT,
})

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.dirname(os.path.dirname(PLUGIN_DIR))
STATIC_FONT_DIR = os.path.join(SRC_DIR, "static", "fonts")
STATIC_YAHEI_FONT_PATH = os.path.join(STATIC_FONT_DIR, "msyh.ttc")
STATIC_YAHEI_BOLD_FONT_PATH = os.path.join(STATIC_FONT_DIR, "msyhbd.ttc")
STATIC_NOTO_SANS_SC_PATH = os.path.join(STATIC_FONT_DIR, "NotoSansSC-VF.ttf")
STEAM_LOGO_PATH = os.path.join(PLUGIN_DIR, "assets", "steam_logo.png")
STEAM_TITLE_WORDMARK_PATH = os.path.join(PLUGIN_DIR, "assets", "steam_charts_title_wordmark.png")
STEAM_PIXEL_KAIJU_PATH = os.path.join(PLUGIN_DIR, "assets", "steam_charts_pixel_kaiju.png")
STEAMCHARTS_HOME_URL = "https://steamcharts.com"
STEAMCHARTS_CHART_URL = "https://steamcharts.com/app/{appid}/chart-data.json"
STEAM_STORE_APPDETAILS = "https://store.steampowered.com/api/appdetails"
STEAM_USER_STATS_URL = "https://store.steampowered.com/stats/userdata.json"
STEAM_CAPSULE_URL = "https://cdn.akamai.steamstatic.com/steam/apps/{appid}/capsule_sm_120.jpg"
# A game the store hides from this country (appdetails fails, its page errors) still has its
# 460x215 header on the image CDN, where newer apps have no small capsule.
STEAM_HEADER_URL = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
STEAM_CAPSULE_TIMEOUT = 15
STEAM_CAPSULE_CACHE_SIZE = 128
# The store is asked as this device's own country sees it; a game it refuses there is asked for as
# these countries see it (2315040 is sold in China, 3564400 only in Japan).
STEAM_OTHER_COUNTRIES = ("cn", "jp")
# Studio marks: a studio's official logo (Wikidata, store_data.official_logo) or, without one, the
# avatar of its Steam creator clan (plugins.base_plugin.steam_studios). Each is kept a month in the
# media cache's state file, at most this many new ones of each a refresh; the newest MAX_STUDIOS.
STUDIO_STATE_FILE = "studios.json"
STUDIO_LOGO_TTL = 30 * 24 * 3600
# A lookup that found no creator page or no avatar is asked again this soon: Steam answering a
# busy page once must not leave a studio without its logo for a month.
STUDIO_EMPTY_TTL = 24 * 3600
MAX_NEW_STUDIO_LOGOS, MAX_NEW_WORDMARKS, MAX_STUDIOS = 2, 3, 200
STUDIO_LOGO_SIZE = 96
STUDIO_PAGE_BYTES = 512 * 1024
STEAM_STORE_TIMEOUT = 20
STEAM_STORE_METADATA_TTL = 6 * 3600
STEAM_MISSING_COVER_TTL = 3600
STEAM_PRIMARY_GAME_LANGUAGE = "schinese"
STEAM_SECONDARY_GAME_LANGUAGE = "english"
STEAMCHARTS_REQUESTS_PER_SECOND = 2
# Each game's figures worked out from its chart (the download is its whole history, up to 8 MB)
# are kept this long in the media cache, under the app and the window they were worked out for.
CHART_STATS_FILE = "chart_stats.json"
CHART_STATS_TTL = 45 * 60
# Figures past their use are dropped from the file after a day; it holds the newest of them.
CHART_STATS_KEEP, CHART_STATS_MAX, CHART_STATS_BYTES = 24 * 3600, 64, 256 * 1024
# The figures' layout: a new number bumps it, so figures kept without that number are worked out again.
CHART_STATS_LAYOUT = 2
# A mover's gain is its players now over its average in the WEEK_BASE_DAYS days before the last
# 24 hours; with fewer hourly counts than this in those days (a new release) there is no such average.
WEEK_BASE_DAYS, WEEK_BASE_MIN_POINTS = 7, 120
SANS_FONT_FAMILIES = (
    "Microsoft YaHei",
    "\u5fae\u8f6f\u96c5\u9ed1",
    "Noto Sans SC",
    "Noto Sans CJK SC",
    "WenQuanYi Micro Hei",
    "Source Han Sans SC",
)
ACCEPTED_SANS_FONT_MATCHES = (
    "microsoft yahei",
    "noto sans sc",
    "noto sans cjk",
    "source han sans",
    "wenquanyi micro hei",
    "dengxian",
    "simhei",
)
SANS_FONT_PATHS = {
    "normal": (
        STATIC_YAHEI_FONT_PATH,
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyh.ttf",
        r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
        r"C:\Windows\Fonts\Deng.ttf",
        STATIC_NOTO_SANS_SC_PATH,
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttf",
    ),
    "bold": (
        STATIC_YAHEI_BOLD_FONT_PATH,
        STATIC_YAHEI_FONT_PATH,
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyhbd.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
        r"C:\Windows\Fonts\Dengb.ttf",
        STATIC_NOTO_SANS_SC_PATH,
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttf",
    ),
}

LEGACY_MODE_ALIASES = {
    "top_sellers": "most_played",
}

CHART_MODES = {
    "new_trending": {
        "label": "Trending",
        "source": "steamcharts_trending",
        "table_variant": "trending",
    },
    "most_played": {
        "label": "Most Played",
        "source": "steamcharts_top_games",
        "table_variant": "top_games",
    },
    "top_records": {
        "label": "Top Records",
        "source": "steamcharts_top_records",
        "table_variant": "top_records",
    },
    "live_overview": {
        "label": "Live Overview",
        "source": "combined_live_overview",
        "table_variant": "combined",
    },
}

COMBINED_CHART_GROUPS = (
    {
        "key": "trending",
        "title": "Trending Top 5",
        "subtitle": "24h movers",
        "source": "steamcharts_trending",
        "table_variant": "trending",
    },
    {
        "key": "player_count",
        "title": "Player Count Top 5",
        "subtitle": "live now",
        "source": "steamcharts_top_games",
        "table_variant": "top_games",
    },
)

MAX_ITEMS = 5
# The combined page shows the week's best sellers, which change once a week and are asked for four
# times a day.
SELLER_ITEMS, SELLERS_TTL = 6, 6 * 3600
# The most played board has room for more games than the movers' (SteamCharts names five).
PLAYED_ITEMS = 7


class _RateLimiter:
    def __init__(self, requests_per_second):
        self._interval = 1 / requests_per_second
        self._lock = threading.Lock()
        self._next_request_at = 0.0

    def wait(self):
        with self._lock:
            now = time.monotonic()
            if now < self._next_request_at:
                time.sleep(self._next_request_at - now)
                now = self._next_request_at
            self._next_request_at = now + self._interval


class _MissingStoreCover(ValueError):
    """Steam returned the page without any verified cover for the requested app."""


# An explicit rejection in every region is distinct from a transient empty result.
_STORE_REJECTED = {}
# Language None denotes an app with neither localized listing nor usable cover.
_STORE_DETAILS = {}
_STORE_DETAILS_LOCK = threading.Lock()
steamcharts_rate_limiter = _RateLimiter(STEAMCHARTS_REQUESTS_PER_SECOND)
# While the combined page gathers its boards: a list that takes the homepage once it is downloaded.
_SHARED_HOMEPAGE = ContextVar("steamcharts_shared_homepage", default=None)


class SteamCharts(LiveOverviewMixin, BasePlugin):
    def generate_settings_template(self):
        template_params = super().generate_settings_template()
        template_params["chart_modes"] = CHART_MODES
        return template_params

    def generate_image(self, settings, device_config):
        mode = settings.get("mode", "new_trending")
        mode = LEGACY_MODE_ALIASES.get(mode, mode)
        raw_items_count = settings.get("itemsCount", MAX_ITEMS)
        try:
            items_count = int(raw_items_count)
        except (TypeError, ValueError):
            items_count = MAX_ITEMS
        items_count = max(1, min(items_count, MAX_ITEMS))
        show_images = str(settings.get("showImages", "true")).lower() == "true"

        mode_config = CHART_MODES.get(mode)
        if not mode_config:
            raise RuntimeError(f"Unknown chart mode: {mode}")
        if mode_config.get("table_variant") == "combined":
            items_count = MAX_ITEMS

        theme_context = self._resolve_theme_context(settings, device_config)
        theme_colors = self._theme_colors(theme_context)
        updated_at_text = self._format_updated_at(device_config)
        dimensions = self.get_dimensions(device_config)
        table_variant = mode_config["table_variant"]
        games = []
        chart_groups = []

        if table_variant == "combined":
            chart_groups = self._fetch_combined_chart_groups(items_count, show_images)
            self._write_combined_context(mode_config, chart_groups, updated_at_text)
            # The live overview is drawn natively: Steam-wide totals, store facts and peaks
            # need more room than the HTML table had, and it spares the Pi a browser.
            return self._render_live_overview(dimensions, chart_groups, self._steam_totals(), theme_context,
                                              updated_at_text, now=self._device_local_datetime(device_config))
        else:
            games = self._fetch_games(mode_config["source"], items_count)
            self._apply_store_metadata(games, include_images=show_images)
            games = self._prepare_table_games(table_variant, games)
            self._write_charts_context(mode_config, games, updated_at_text)

        template_params = {
            "title": "STEAM CHARTS",
            "subtitle": mode_config["label"],
            "layout_variant": "combined" if table_variant == "combined" else "single",
            "table_variant": table_variant,
            "games": games,
            "chart_groups": chart_groups,
            "show_images": show_images,
            "theme_mode": theme_context.get("mode", "day"),
            "theme_ink": rgb_to_hex(theme_colors["ink"]),
            "theme_paper": rgb_to_hex(theme_colors["paper"]),
            "theme_chart_ink": rgb_to_hex(SPARKLINE_INK),
            "steam_logo_uri": self._steam_logo_data_uri(theme_colors),
            "title_wordmark_uri": self._title_wordmark_data_uri(theme_colors),
            "pixel_kaiju_uri": self._pixel_kaiju_data_uri(),
            "yahei_font_uri": self._font_file_uri("normal"),
            "yahei_bold_font_uri": self._font_file_uri("bold"),
            **self._content_font_uris(),
            "updated_at_text": updated_at_text,
            "plugin_settings": settings,
        }

        render_settings = dict(settings)
        render_settings["backgroundOption"] = "color"
        render_settings["backgroundColor"] = rgb_to_hex(theme_colors["paper"])
        render_settings["textColor"] = rgb_to_hex(theme_colors["ink"])
        render_settings["selectedFrame"] = "None"
        for margin_key in ("margin", "topMargin", "bottomMargin", "leftMargin", "rightMargin"):
            render_settings[margin_key] = 0
        template_params["plugin_settings"] = render_settings

        image = None
        html_render_failed = False
        prefer_pil_first = self._prefer_pil_fallback_first(settings)
        if not prefer_pil_first:
            image = self.render_image(
                dimensions, "steam_charts.html", "steam_charts.css", template_params
            )
            if image is not None:
                return image

            html_render_failed = True
            logger.warning("Steam Charts HTML render failed; using PIL fallback renderer.")
        else:
            logger.info("Steam Charts using PIL fallback renderer first on constrained display runtime.")

        fallback_image = self._render_fallback_image(
            dimensions,
            mode_config["label"],
            table_variant,
            games,
            show_images,
            theme_context,
            updated_at_text,
        )

        fallback_image.info["inkypi_visual_fallback"] = "steam_charts_pillow"
        if html_render_failed:
            fallback_image.info["inkypi_skip_cache"] = True
        return fallback_image

    def _fetch_combined_chart_groups(self, items_count, show_images=True):
        groups = []
        shared_homepage = _SHARED_HOMEPAGE.set([])
        try:
            # Steam's own chart decides the most played: SteamCharts lacks some games altogether.
            played = self._most_played()
            fetched = [self._official_top_games(played[:PLAYED_ITEMS])
                       if played and group_config["table_variant"] == "top_games"
                       else self._fetch_games(group_config["source"], PLAYED_ITEMS if group_config["table_variant"] == "top_games"
                                             else items_count)
                       for group_config in COMBINED_CHART_GROUPS]
        finally:
            _SHARED_HOMEPAGE.reset(shared_homepage)
        # Both boards use the same store region, language pair and capsule size.
        # Enrich them together while keeping every board's original row objects.
        # Only the movers' rows show who made the game.
        movers = next(games for config, games in zip(COMBINED_CHART_GROUPS, fetched) if config["table_variant"] == "trending")
        self._apply_store_metadata([game for games in fetched for game in games], include_images=show_images, studios_of=movers)
        for group_config, games in zip(COMBINED_CHART_GROUPS, fetched):
            # Ranked by the figure the row shows, so the board reads in order: the players now, or
            # a mover's gain (a row without one keeps its place after those that have it).
            if group_config["table_variant"] == "top_games":
                games.sort(key=lambda game: -(game.get("current_players") or 0))
            else:
                gains = {id(game): self._overview_change(game) for game in games}
                games.sort(key=lambda game: -gains[id(game)] if isinstance(gains[id(game)], (int, float))
                           else float("inf"))
            for rank, game in enumerate(games, start=1):
                game["rank"] = rank
            groups.append({
                "key": group_config["key"],
                "title": group_config["title"],
                "subtitle": group_config["subtitle"],
                "source": group_config["source"],
                "table_variant": group_config["table_variant"],
                "games": self._prepare_compact_games(group_config["table_variant"], games, len(games)),
            })
        SteamCharts._align_compact_metric_font_scales(groups)
        self._mark_rank_moves(groups)
        groups[-1]["sellers"] = self._seller_rows(show_images)
        return groups

    @staticmethod
    def _most_played():
        """Steam's 100 most played games right now; [] when its chart does not answer."""
        try:
            return store_data.most_played(get_http_client())
        except TaskCancelled:
            raise
        except Exception as error:
            logger.warning("Steam's most played chart unavailable: %s", type(error).__name__)
            return []

    def _official_top_games(self, rows):
        """The most played board's games from Steam's own chart. Its bars need only the day's peak, so
        SteamCharts' history (megabytes a game) is asked for no more than the games without one."""
        peakless = [int(row["appid"]) for row in rows if not row["peak"]]
        stats = self._fetch_chart_data_batch(peakless, sparkline_hours=30 * 24, sparkline_style="bars") if peakless else {}
        games = []
        for rank, row in enumerate(rows, start=1):
            app_id = int(row["appid"])
            history = dict(stats.get(app_id) or {})
            peak = row["peak"] or history.get("peak_24h")
            games.append({**history, "rank": rank, "app_id": app_id, "name": "",
                          "image": STEAM_CAPSULE_URL.format(appid=app_id), "current_players": row["players"],
                          "current_players_fmt": self._format_count(row["players"]), "peak_24h": peak,
                          "peak_players_fmt": self._format_count(peak) if peak else "--"})
        return games

    @staticmethod
    def _weekly_sellers():
        try:
            return SteamCharts._weekly_sellers_cached(int(time.time() // SELLERS_TTL))
        except TaskCancelled:
            raise
        except Exception as error:
            logger.warning("Steam's weekly top sellers unavailable: %s", type(error).__name__)
            return []

    @staticmethod
    @lru_cache(maxsize=1)
    def _weekly_sellers_cached(epoch):
        return store_data.weekly_sellers(get_http_client(), SELLER_ITEMS)

    def _seller_rows(self, show_images):
        """The week's best sellers, each with its small store capsule."""
        rows = [dict(row) for row in self._weekly_sellers()] if show_images else []
        items = self._store_items([row["appid"] for row in rows])
        for row in rows:
            row["image"] = self._item_art(items.get(row["appid"]), "small_capsule")
        return rows

    @staticmethod
    def _store_items(appids):
        """{app id: store item} (store_data.store_items); {} when the store does not answer."""
        if not appids:
            return {}
        try:
            return store_data.store_items(get_http_client(), appids)
        except TaskCancelled:
            raise
        except Exception as error:
            logger.warning("Steam store items unavailable: %s", type(error).__name__)
            return {}

    def _mark_rank_moves(self, groups):
        """Each row's move since its board's previous, different order: places up or down, or new.

        The last two orders are kept in the cache, so repeated refreshes of the same order keep
        showing how it last changed.
        """
        path = self.cache_dir(leaf="media") / RANK_STATE_FILE
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        state = state if isinstance(state, dict) else {}
        changed = False
        for group in groups:
            games = group.get("games") or []
            ranks = {str(game["app_id"]): int(game.get("rank") or index)
                     for index, game in enumerate(games, start=1) if game.get("app_id") is not None}
            entry = state.get(str(group.get("key"))) or {}
            if ranks and ranks != entry.get("current"):
                entry = {"previous": entry.get("current"), "current": ranks, "updated": int(time.time())}
                state[str(group.get("key"))] = entry
                changed = True
            previous = entry.get("previous")
            if not isinstance(previous, dict) or not previous:
                continue
            for game in games:
                app_id = str(game.get("app_id"))
                if app_id not in previous:
                    # A board that has grown since holds games it only had no room for before.
                    if int(game.get("rank") or 0) <= len(previous):
                        game["rank_move"] = "new"
                elif app_id in ranks:
                    game["rank_move"] = int(previous[app_id]) - ranks[app_id]
        if changed:
            try:
                atomic_write_json(path, state)
            except OSError as error:
                logger.warning("Steam Charts rank history not saved: %s", error)

    @staticmethod
    def _align_compact_metric_font_scales(groups):
        metric_scales = []
        for group in groups:
            for game in group.get("games") or []:
                metric_scales.append(
                    SteamCharts._coerce_font_scale(game.get("metric_font_scale"), 1.0)
                )
        if not metric_scales:
            return groups

        shared_scale = SteamCharts._css_scale(min(metric_scales))
        for group in groups:
            for game in group.get("games") or []:
                game["metric_font_scale"] = shared_scale
        return groups

    @staticmethod
    def _prepare_compact_games(table_variant, games, limit=MAX_ITEMS):
        compact_games = []
        for index, game in enumerate(games[:limit], start=1):
            compact = dict(game)
            compact["rank"] = game.get("rank") or index
            compact["primary_metric"] = SteamCharts._primary_metric(table_variant, game)
            compact["secondary_metric"] = SteamCharts._secondary_text(table_variant, game)
            SteamCharts._apply_display_names(compact)
            SteamCharts._apply_layout_font_scales(compact)
            compact_games.append(compact)
        return compact_games

    @staticmethod
    def _prepare_table_games(table_variant, games):
        prepared = []
        for game in games:
            row = dict(game)
            row["primary_metric"] = SteamCharts._primary_metric(table_variant, game)
            row["secondary_metric"] = SteamCharts._secondary_text(table_variant, game)
            SteamCharts._apply_display_names(row)
            SteamCharts._apply_layout_font_scales(row)
            prepared.append(row)
        return prepared

    @staticmethod
    def _apply_display_names(game):
        game["display_name"] = SteamCharts._display_safe_name(game.get("name", ""))
        game["display_secondary_name"] = SteamCharts._display_safe_name(game.get("secondary_name", ""))
        game["english_only_name"] = SteamCharts._is_english_only_name(
            game.get("name", ""),
            game.get("secondary_name", ""),
        )
        game["center_title_block"] = game["english_only_name"] or bool(
            str(game.get("secondary_name") or "").strip()
        )
        return game

    @staticmethod
    def _display_safe_name(value):
        return str(value or "").translate(MIDDLE_DOT_DISPLAY_TRANSLATION)

    @staticmethod
    def _is_english_only_name(name, secondary_name=""):
        name = str(name or "").strip()
        if not name or str(secondary_name or "").strip():
            return False

        has_ascii_letter = any(char.isascii() and char.isalpha() for char in name)
        has_cjk = any(
            "\u3040" <= char <= "\u30ff"
            or "\u3400" <= char <= "\u4dbf"
            or "\u4e00" <= char <= "\u9fff"
            or "\uac00" <= char <= "\ud7af"
            or "\uf900" <= char <= "\ufaff"
            for char in name
        )
        return has_ascii_letter and not has_cjk

    @staticmethod
    def _apply_layout_font_scales(game):
        game["name_font_scale"] = SteamCharts._css_scale(
            SteamCharts._name_font_scale(
                game.get("name", ""),
                game.get("secondary_name", ""),
            )
        )
        game["metric_font_scale"] = SteamCharts._css_scale(
            SteamCharts._metric_font_scale(
                game.get("primary_metric", "")
            )
        )
        return game

    @staticmethod
    def _name_font_scale(name, secondary_name=""):
        primary_units = SteamCharts._text_visual_units(name)
        secondary_units = SteamCharts._text_visual_units(secondary_name) * 0.65
        units = max(primary_units, secondary_units)
        return SteamCharts._linear_font_scale(
            units,
            full_size_units=7.0,
            min_size_units=34.0,
            floor=0.62,
            ceiling=1.08,
        )

    @staticmethod
    def _metric_font_scale(metric):
        units = SteamCharts._text_visual_units(metric)
        return SteamCharts._linear_font_scale(
            units,
            full_size_units=3.5,
            min_size_units=13.0,
            floor=0.78,
            ceiling=1.08,
        )

    @staticmethod
    def _linear_font_scale(units, full_size_units, min_size_units, floor, ceiling):
        if units <= full_size_units:
            return ceiling
        if units >= min_size_units:
            return floor
        progress = (units - full_size_units) / (min_size_units - full_size_units)
        return ceiling - progress * (ceiling - floor)

    @staticmethod
    def _text_visual_units(value):
        units = 0.0
        for char in str(value or ""):
            codepoint = ord(char)
            if char.isspace():
                units += 0.35
            elif char.isdigit():
                units += 0.55
            elif codepoint < 128:
                units += 0.65 if char.isupper() else 0.58
            elif 0x4E00 <= codepoint <= 0x9FFF:
                units += 1.0
            else:
                units += 0.8
        return units

    @staticmethod
    def _css_scale(value):
        return f"{value:.3f}"

    @staticmethod
    def _source_diagnostics(games):
        return {
            "items": len(games),
            "metadata_missing": sum(game.get("_metadata_missing", 0) for game in games),
            "metadata_checked": sum(game.get("_metadata_checked", 0) for game in games),
            "covers_requested": sum(bool(game.get("_cover_requested")) for game in games),
            "covers_available": sum(bool(game.get("image")) for game in games),
        }

    def _write_combined_context(self, mode_config, chart_groups, updated_at_text):
        label = str(mode_config.get("label") or "Steam Charts").strip()
        context_groups = []
        leaders = []
        for group in chart_groups:
            items = []
            for index, game in enumerate(group.get("games", [])[:MAX_ITEMS], start=1):
                name = game.get("name")
                if len(leaders) < 4 and name:
                    leaders.append(str(name))
                items.append({
                    "rank": game.get("rank") or index,
                    "name": name,
                    "secondary_name": game.get("secondary_name"),
                    "appid": game.get("app_id"),
                    "current_players": game.get("current_players_fmt"),
                    "peak_players": game.get("peak_players_fmt"),
                    "change_24h": game.get("change_24h_fmt"),
                    "primary_metric": game.get("primary_metric"),
                    "secondary_metric": game.get("secondary_metric"),
                })
            context_groups.append({
                "key": group.get("key"),
                "title": group.get("title"),
                "source": group.get("source"),
                "table_variant": group.get("table_variant"),
                "items": items,
            })

        summary = f"Steam Charts {label}"
        if leaders:
            summary += f": {', '.join(leaders)}"

        write_context(
            "steam_charts",
            {
                "kind": "game_chart_overview",
                "source": "Steam Charts",
                "summary": summary[:180],
                "facts": [
                    {"label": "mode", "value": label},
                    {"label": "updated", "value": updated_at_text},
                ],
                "groups": context_groups,
                "diagnostics": self._source_diagnostics([
                    game for group in chart_groups for game in group.get("games", [])[:MAX_ITEMS]
                ]),
                "table_variant": "combined",
            },
            generated_at=datetime.now(timezone.utc),
            ttl_seconds=2 * 60 * 60,
        )

    def _write_charts_context(self, mode_config, games, updated_at_text):
        label = str(mode_config.get("label") or "Steam Charts").strip()
        table_variant = str(mode_config.get("table_variant") or "").strip()
        items = []
        for index, game in enumerate(games[:MAX_ITEMS], start=1):
            items.append({
                "rank": game.get("rank") or index,
                "name": game.get("name"),
                "secondary_name": game.get("secondary_name"),
                "appid": game.get("app_id"),
                "current_players": game.get("current_players_fmt"),
                "peak_players": game.get("peak_players_fmt"),
                "change_24h": game.get("change_24h_fmt"),
                "peak_time": game.get("peak_time_fmt"),
            })

        leaders = ", ".join(str(item.get("name") or "") for item in items[:3] if item.get("name"))
        summary = f"Steam Charts {label}"
        if leaders:
            summary += f": {leaders}"

        write_context(
            "steam_charts",
            {
                "kind": "game_chart",
                "source": "Steam Charts",
                "summary": summary[:180],
                "facts": [
                    {"label": "mode", "value": label},
                    {"label": "updated", "value": updated_at_text},
                ],
                "items": items,
                "diagnostics": self._source_diagnostics(games[:MAX_ITEMS]),
                "table_variant": table_variant,
            },
            generated_at=datetime.now(timezone.utc),
            ttl_seconds=2 * 60 * 60,
        )

    def _render_fallback_image(self, dimensions, subtitle, table_variant, games, show_images=True, theme_context=None, updated_at_text=""):
        width, height = dimensions
        theme_colors = self._theme_colors(theme_context)
        ink = theme_colors["ink"]
        paper = theme_colors["paper"]
        image = Image.new("RGB", dimensions, paper)
        draw = ImageDraw.Draw(image)

        margin = max(14, int(width * 0.028))
        title_font = self._font(max(28, int(height * 0.092)), "bold")
        subtitle_font = self._font(max(15, int(height * 0.04)), "normal")
        meta_font = self._font(max(12, int(height * 0.032)), "normal")
        rank_font = self._font(max(18, int(height * 0.048)), "bold")
        name_font_size = max(19, int(height * 0.046))
        english_font_size = max(11, int(height * 0.027))
        metric_font_size = max(15, int(height * 0.036))
        small_font_size = max(9, int(height * 0.024))

        title_y = margin
        logo_size = max(44, int(height * 0.1131))
        logo_y = title_y + max(1, int(height * 0.006))
        header_text_x = margin + logo_size + max(8, int(width * 0.012))
        subtitle_y = title_y + int(height * 0.09)
        header_art_width = max(76, int(width * 0.115))



        logo_slot_x = margin + int(width * 0.008)
        wordmark_x = margin + logo_size + max(8, int(width * 0.012))

        wordmark_y = max(0, title_y - int(height * 0.006))
        wordmark_size = (max(220, int(width * 0.39)), max(48, int(height * 0.12)))
        title_wordmark_drawn = self._paste_title_wordmark(
            image,
            wordmark_x,
            wordmark_y,
            wordmark_size,
            theme_colors,
        )
        if title_wordmark_drawn:
            self._paste_steam_logo(
                image,
                logo_slot_x,
                self._centered_logo_y(wordmark_y, wordmark_size, logo_size),
                logo_size,
                theme_colors,
            )
        else:
            self._paste_steam_logo(image, margin, logo_y, logo_size, theme_colors)
            draw.text((header_text_x, title_y), "STEAM CHARTS", fill=ink, font=title_font)
            draw.text((header_text_x, subtitle_y), subtitle.upper(), fill=ink, font=subtitle_font)

        if updated_at_text:
            updated_bbox = draw.textbbox((0, 0), updated_at_text, font=meta_font)
            updated_width = updated_bbox[2] - updated_bbox[0]
            updated_height = updated_bbox[3] - updated_bbox[1]
            updated_pad_x = max(4, int(width * 0.006))
            updated_pad_y = max(2, int(height * 0.004))
            updated_gap = max(8, int(width * 0.012))
            art_left = width - margin - header_art_width
            updated_x = art_left - updated_gap - updated_width - updated_pad_x * 2
            updated_x = max(header_text_x, int(updated_x))
            updated_y = subtitle_y
            draw.rectangle(
                (
                    updated_x,
                    updated_y - updated_pad_y,
                    updated_x + updated_width + updated_pad_x * 2,
                    updated_y + updated_height + updated_pad_y,
                ),
                fill=paper,
            )
            draw.text(
                (updated_x + updated_pad_x, updated_y),
                updated_at_text,
                fill=ink,
                font=meta_font,
            )

        top = subtitle_y + max(22, int(height * 0.066))
        row_gap = max(7, int(height * 0.016))
        row_height = max(44, int((height - top - margin) / max(1, len(games))))
        rank_x = margin
        name_x = margin if show_images else margin + int(width * 0.052)
        metric_x = width - margin
        cover_width = int(width * 0.1885) if show_images else 0
        cover_height = max(28, int(cover_width * 3 / 8)) if show_images else 0
        cover_gap = max(40, int(width * 0.056)) if show_images else 0
        title_x = name_x + cover_width + cover_gap
        metric_max_width = max(78, int(width * 0.25))
        name_max_width = max(120, width - title_x - metric_max_width - int(width * 0.035))
        separator_width = max(70, int(width * 0.14))
        separator_line_width = max(1, int(height * 0.0035))

        for index, game in enumerate(games):
            y = top + index * row_height

            rank = str(game.get("rank", index + 1))
            if not show_images:
                draw.text((rank_x, y + row_height * 0.24), rank, fill=ink, font=rank_font)

            if show_images:
                cover = self._decode_data_image(game.get("image"))
                cover_x = name_x
                cover_y = y + max(3, int((row_height - row_gap - cover_height) / 2))
                if cover:
                    cover = ImageOps.fit(cover.convert("RGB"), (cover_width, cover_height), method=Image.Resampling.LANCZOS)
                    image.paste(cover, (cover_x, cover_y))
                    draw_image_badge(image, draw, (cover_x + 3, cover_y + 3), rank,
                                     font=self._font(max(9, round(height * 0.019)), "bold"))
                else:
                    draw.text((rank_x, y + row_height * 0.24), rank, fill=ink, font=rank_font)

            name_scale = self._coerce_font_scale(game.get("name_font_scale", 1))
            metric_scale = self._coerce_font_scale(game.get("metric_font_scale", 1))
            name_text = str(game.get("name", "Unknown"))
            row_name_font = self._font_to_fit(
                draw,
                name_text,
                name_max_width,
                self._scaled_font_size(name_font_size, name_scale, 13),
                13,
                "bold",
            )
            name = self._fit_text(draw, name_text, row_name_font, name_max_width)
            draw.text((title_x, y + row_height * 0.08), name, fill=ink, font=row_name_font)

            english_text = str(game.get("secondary_name", ""))
            row_english_font = self._font_to_fit(
                draw,
                english_text,
                name_max_width,
                self._scaled_font_size(english_font_size, name_scale, 8),
                8,
                "normal",
            )
            english_name = self._fit_text(draw, english_text, row_english_font, name_max_width)
            if english_name:
                draw.text((title_x, y + row_height * 0.43), english_name, fill=ink, font=row_english_font)

            metric = self._primary_metric(table_variant, game)
            row_metric_font = self._font_to_fit(
                draw,
                metric,
                metric_max_width,
                self._scaled_font_size(metric_font_size, metric_scale, 8),
                8,
                "bold",
            )
            metric_width = draw.textlength(metric, font=row_metric_font)
            draw.text((metric_x - metric_width, y + row_height * 0.18), metric, fill=ink, font=row_metric_font)
            secondary = self._secondary_text(table_variant, game)
            if secondary:
                row_small_font = self._font_to_fit(
                    draw,
                    secondary,
                    metric_max_width,
                    self._scaled_font_size(small_font_size, metric_scale, 7),
                    7,
                    "normal",
                )
                secondary_width = draw.textlength(secondary, font=row_small_font)
                draw.text((metric_x - secondary_width, y + row_height * 0.56), secondary, fill=ink, font=row_small_font)

            if index < len(games) - 1:
                separator_y = int(y + row_height - max(4, row_gap * 0.55))
                separator_start_x = name_x
                separator_end_x = min(
                    title_x + separator_width,
                    metric_x - int(width * 0.2),
                )
                draw.line(
                    (
                        separator_start_x,
                        separator_y,
                        separator_end_x,
                        separator_y,
                    ),
                    fill=ink,
                    width=separator_line_width,
                )

        return image

    @staticmethod
    def _format_updated_at(device_config, now=None):
        current = SteamCharts._device_local_datetime(device_config, now)
        return f"\u5237\u65b0\u65f6\u95f4 {current.strftime('%m/%d %H:%M')}"

    @staticmethod
    def _centered_logo_y(wordmark_y, wordmark_size, logo_size):
        wordmark_height = max(1, int(wordmark_size[1]))
        return max(0, int(round(wordmark_y + (wordmark_height - int(logo_size)) / 2)))

    @staticmethod
    def _prefer_pil_fallback_first(settings):
        settings = settings or {}
        for key in ("preferPilFallback", "preferNativeRenderer"):
            value = str(settings.get(key) or "").strip().lower()
            if value in TRUE_SETTING_VALUES:
                return True
            if value in FALSE_SETTING_VALUES:
                return False

        value = str(os.environ.get("INKYPI_STEAM_CHARTS_PIL_FIRST") or "").strip().lower()
        if value in TRUE_SETTING_VALUES:
            return True
        if value in FALSE_SETTING_VALUES:
            return False

        # The original HTML/CSS presentation is the primary Steam Charts UI.
        # Low memory alone must not silently replace that approved layout; the
        # Pillow renderer remains the fallback after a real HTML render failure.
        return False

    @staticmethod
    def _device_local_datetime(device_config, now=None):
        tz = None
        tz_name = None
        if device_config is not None and hasattr(device_config, "get_config"):
            try:
                tz_name = device_config.get_config("timezone", default=None)
            except TypeError:
                tz_name = device_config.get_config("timezone")
        if tz_name:
            try:
                tz = ZoneInfo(str(tz_name))
            except Exception:
                tz = None

        if now is None:
            return datetime.now(tz) if tz else datetime.now().astimezone()
        if now.tzinfo is None:
            return now.replace(tzinfo=tz) if tz else now
        return now.astimezone(tz) if tz else now.astimezone()

    @staticmethod
    def _paste_steam_logo(target, x, y, size, theme_colors):
        icon = SteamCharts._theme_steam_logo(size, theme_colors)
        if icon is None:
            draw = ImageDraw.Draw(target)
            draw.ellipse((x, y, x + size, y + size), fill=theme_colors["ink"])
            return
        target.paste(icon, (x, y), icon)

    @staticmethod
    def _steam_logo_data_uri(theme_colors, size=96):
        icon = SteamCharts._theme_steam_logo(size, theme_colors)
        if icon is None:
            return ""
        buffer = BytesIO()
        icon.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded}"

    @staticmethod
    def _title_wordmark_data_uri(theme_colors):
        wordmark = SteamCharts._theme_title_wordmark(theme_colors)
        if wordmark is None:
            return ""
        buffer = BytesIO()
        wordmark.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded}"

    @staticmethod
    def _pixel_kaiju_data_uri():
        try:
            with open(STEAM_PIXEL_KAIJU_PATH, "rb") as fh:
                encoded = base64.b64encode(fh.read()).decode("ascii")
            return f"data:image/png;base64,{encoded}"
        except OSError:
            return ""

    @staticmethod
    def _theme_steam_logo(size, theme_colors):
        source = SteamCharts._load_steam_logo_source()
        if source is None:
            return None

        icon = ImageOps.fit(source, (size, size), method=Image.Resampling.LANCZOS)
        themed = Image.new("RGBA", icon.size, (0, 0, 0, 0))
        ink = theme_colors["ink"]
        paper = theme_colors["paper"]
        source_pixels = icon.load()
        target_pixels = themed.load()
        for y in range(size):
            for x in range(size):
                r, g, b, a = source_pixels[x, y]
                if a <= 3:
                    continue
                luma = 0.299 * r + 0.587 * g + 0.114 * b
                color = paper if luma >= 170 else ink
                target_pixels[x, y] = (color[0], color[1], color[2], a)
        return themed

    @staticmethod
    def _paste_title_wordmark(target, x, y, max_size, theme_colors):
        source = SteamCharts._theme_title_wordmark(theme_colors)
        if source is None:
            return False
        wordmark = ImageOps.contain(
            source,
            (max(1, int(max_size[0])), max(1, int(max_size[1]))),
            method=Image.Resampling.LANCZOS,
        )
        target.paste(wordmark, (int(x), int(y)), wordmark)
        return True

    @staticmethod
    def _theme_title_wordmark(theme_colors):
        source = SteamCharts._load_title_wordmark_source()
        if source is None:
            return None

        wordmark = source.copy()
        ink = theme_colors["ink"]
        paper = theme_colors["paper"]
        if sum(ink) <= sum(paper):
            return wordmark

        pixels = wordmark.load()
        width, height = wordmark.size
        for y in range(height):
            for x in range(width):
                r, g, b, a = pixels[x, y]
                if a <= 0:
                    continue
                luma = 0.299 * r + 0.587 * g + 0.114 * b
                saturation = max(r, g, b) - min(r, g, b)
                if luma < 150 or saturation < 24:
                    pixels[x, y] = (ink[0], ink[1], ink[2], a)
                elif luma < 190:
                    pixels[x, y] = (
                        min(255, int(r * 1.25)),
                        min(255, int(g * 1.25)),
                        min(255, int(b * 1.25)),
                        a,
                    )
        return wordmark

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_steam_logo_source():
        if not os.path.exists(STEAM_LOGO_PATH):
            return None
        try:
            with safe_open_image(
                STEAM_LOGO_PATH,
                limits=STEAM_LOCAL_ASSET_IMAGE_LIMITS,
            ) as logo:
                return logo.convert("RGBA")
        except Exception:
            logger.warning("Could not load Steam logo asset: %s", STEAM_LOGO_PATH)
            return None

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_title_wordmark_source():
        if not os.path.exists(STEAM_TITLE_WORDMARK_PATH):
            return None
        try:
            with safe_open_image(
                STEAM_TITLE_WORDMARK_PATH,
                limits=STEAM_LOCAL_ASSET_IMAGE_LIMITS,
            ) as wordmark:
                return wordmark.convert("RGBA")
        except Exception:
            logger.warning("Could not load Steam title wordmark asset: %s", STEAM_TITLE_WORDMARK_PATH)
            return None

    @staticmethod
    def _font_file_uri(weight="normal"):
        try:
            shared_path = resolve_base_ui_font_path(bold=weight == "bold")
            return font_file_uri(shared_path)
        except (OSError, ValueError):
            pass
        for font_path in SteamCharts._preferred_sans_font_paths(weight):
            if not SteamCharts._is_yahei_font_path(font_path):
                continue
            try:
                return Path(font_path).resolve().as_uri()
            except (OSError, ValueError):
                return ""
        return ""

    @staticmethod
    def _is_yahei_font_path(font_path):
        name = os.path.basename(str(font_path or "")).lower()
        return name.startswith("msyh") or "yahei" in name

    @staticmethod
    def _content_font_uris():
        def uri(path):
            return font_file_uri(path) if path and Path(path).is_file() else ""

        regular, bold = steam_private_path(False), steam_private_path(True)
        return {
            "content_cjk_uri": uri(CJK_PATH),
            "content_latin_uri": uri(LATIN_PATHS["news"][0]),
            "content_latin_bold_uri": uri(LATIN_PATHS["news"][1]),
            "content_steam_uri": uri(regular[0] if regular else None),
            "content_steam_bold_uri": uri(bold[0] if bold else None),
        }

    @staticmethod
    def _font(size, weight="normal"):
        return content_font(int(size), bold=weight == "bold", profile="steam")

    @staticmethod
    @lru_cache(maxsize=4)
    def _preferred_sans_font_paths(weight="normal"):
        paths = []
        requested_weight = "bold" if weight == "bold" else "normal"
        for path in SANS_FONT_PATHS[requested_weight]:
            if os.path.exists(path):
                paths.append(path)

        try:
            for family in SANS_FONT_FAMILIES:
                output = subprocess.check_output(
                    ["fc-match", "-f", "%{file}\t%{family}", family],
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                ).decode("utf-8", errors="ignore").strip()
                if not output:
                    continue
                font_path, _, matched_family = output.partition("\t")
                if (
                    font_path
                    and os.path.exists(font_path)
                    and font_path not in paths
                    and SteamCharts._is_accepted_sans_match(family, matched_family)
                ):
                    paths.append(font_path)
        except Exception:
            pass

        return tuple(paths)

    @staticmethod
    def _is_accepted_sans_match(requested_family, matched_family):
        requested = str(requested_family or "").lower()
        matched = str(matched_family or "").lower()
        if requested and requested in matched:
            return True
        return any(name in matched for name in ACCEPTED_SANS_FONT_MATCHES)

    @staticmethod
    def _resolve_theme_context(settings, device_config):
        requested = str((settings or {}).get("themeMode") or "auto").strip().lower()
        if requested in {"day", "light", "white"}:
            return {"mode": "day", "palette": get_theme_palette("day")}
        if requested in {"night", "dark", "midnight"}:
            return {"mode": "night", "palette": get_theme_palette("night")}
        return get_theme_context(device_config)

    @staticmethod
    def _theme_colors(theme_context):
        mode = "night" if isinstance(theme_context, dict) and theme_context.get("mode") == "night" else "day"
        if mode == "night":
            return {
                "ink": (255, 255, 255),
                "paper": (0, 0, 0),
            }
        return {
            "ink": (0, 0, 0),
            "paper": (255, 255, 255),
        }

    @staticmethod
    def _decode_data_image(data_uri):
        if not data_uri or not str(data_uri).startswith("data:image/"):
            return None
        try:
            return safe_open_base64_image(
                str(data_uri),
                limits=STEAM_CAPSULE_IMAGE_LIMITS,
            )
        except Exception:
            return None

    @staticmethod
    def _coerce_font_scale(value, default=1.0):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _scaled_font_size(base_size, scale, floor):
        return max(floor, int(base_size * scale))

    @staticmethod
    def _font_to_fit(draw, text, max_width, start_size, min_size, weight="normal"):
        text = str(text or "")
        size = max(int(min_size), int(start_size))
        min_size = max(1, int(min_size))
        while size > min_size:
            font = SteamCharts._font(size, weight)
            if draw.textlength(text, font=font) <= max_width:
                return font
            size -= 1
        return SteamCharts._font(min_size, weight)

    @staticmethod
    def _fit_complete_lines(
        draw,
        text,
        *,
        max_width,
        start_size,
        min_size,
        max_lines=2,
        weight="normal",
    ):
        """Fit all title text into measured lines without adding ellipses."""
        normalized = " ".join(str(text or "").split())
        start_size = max(1, int(start_size))
        min_size = max(1, min(start_size, int(min_size)))
        max_lines = max(1, int(max_lines))
        max_width = max(1, int(max_width))

        if not normalized:
            return SteamCharts._font(start_size, weight), []

        last_font = SteamCharts._font(min_size, weight)
        last_lines = [normalized]
        for size in range(start_size, min_size - 1, -1):
            font = SteamCharts._font(size, weight)
            lines = SteamCharts._wrap_complete_text(draw, normalized, font, max_width)
            last_font, last_lines = font, lines
            if len(lines) <= max_lines:
                return font, lines
        return last_font, last_lines

    @staticmethod
    def _wrap_complete_text(draw, text, font, max_width):
        remaining = str(text or "").strip()
        if not remaining:
            return []

        lines = []
        while remaining:
            if draw.textlength(remaining, font=font) <= max_width:
                lines.append(remaining)
                break

            fit_end = 1
            for end in range(2, len(remaining) + 1):
                if draw.textlength(remaining[:end], font=font) > max_width:
                    break
                fit_end = end

            candidate = remaining[:fit_end]
            preferred_break = 0
            for index, character in enumerate(candidate, start=1):
                if character.isspace() or character in "/-:|·":
                    preferred_break = index
            if preferred_break >= max(2, fit_end // 2):
                fit_end = preferred_break

            line = remaining[:fit_end].rstrip()
            if not line:
                line = remaining[:1]
                fit_end = 1
            lines.append(line)
            remaining = remaining[fit_end:].lstrip()
        return lines

    @staticmethod
    def _fit_text(draw, text, font, max_width):
        return fit_text_to_width(draw, text, font, max_width)

    @staticmethod
    def _draw_sparkline_svg(draw, sparkline_svg, box, ink, line_width=1):
        svg = str(sparkline_svg or "")
        if not svg:
            return False

        left, top, right, bottom = [int(v) for v in box]
        chart_width = max(1, right - left)
        chart_height = max(1, bottom - top)

        rects = re.findall(
            r'<rect[^>]*\sx="([^"]+)"[^>]*\sy="([^"]+)"[^>]*\swidth="([^"]+)"[^>]*\sheight="([^"]+)"[^>]*/?>',
            svg,
        )
        if rects:
            for x, y, width, height in rects:
                try:
                    x1 = left + (float(x) / 120) * chart_width
                    y1 = top + (float(y) / 30) * chart_height
                    x2 = x1 + max(1, (float(width) / 120) * chart_width)
                    y2 = y1 + max(1, (float(height) / 30) * chart_height)
                except ValueError:
                    continue
                draw.rectangle((int(x1), int(y1), int(x2), int(y2)), fill=ink)
            return True

        match = re.search(r'points="([^"]+)"', svg)
        if not match:
            return False

        points = []
        for pair in match.group(1).split():
            try:
                raw_x, raw_y = pair.split(",", 1)
                x = left + (float(raw_x) / 120) * chart_width
                y = top + (float(raw_y) / 30) * chart_height
            except ValueError:
                continue
            points.append((int(x), int(y)))

        if len(points) < 2:
            return False
        draw.line(points, fill=ink, width=max(1, int(line_width)))
        return True

    @staticmethod
    def _primary_metric(table_variant, game):
        if table_variant == "top_records":
            return str(game.get("peak_players_fmt", "--"))
        return str(game.get("current_players_fmt", game.get("peak_players_fmt", "--")))

    @staticmethod
    def _secondary_text(table_variant, game):
        if table_variant == "trending":
            return f"24h {game.get('change_24h_fmt', '--')}"
        if table_variant == "top_games":
            return f"Peak {game.get('peak_players_fmt', '--')}"
        if table_variant == "top_records":
            return str(game.get("peak_time_fmt", "--"))
        return ""

    def _fetch_games(self, source, count):
        """Fetch a homepage section and enrich it with chart data when needed."""
        if source == "steamcharts_trending":
            games = self._scrape_steamcharts_trending(count)
            chart_data = self._fetch_chart_data_batch(
                [g["app_id"] for g in games], sparkline_hours=48, include_change=True
            )
        elif source == "steamcharts_top_games":
            games = self._scrape_steamcharts_top_games(count)
            chart_data = self._fetch_chart_data_batch(
                [g["app_id"] for g in games],
                sparkline_hours=30 * 24,
                sparkline_style="bars",
            )
        elif source == "steamcharts_top_records":
            games = self._scrape_steamcharts_top_records(count)
            chart_data = self._fetch_chart_data_batch(
                [g["app_id"] for g in games], sparkline_hours=48
            )
        else:
            raise RuntimeError(f"Unknown chart source: {source}")

        for game in games:
            app_id = game["app_id"]
            stats = chart_data.get(app_id, {})
            game["sparkline_svg"] = stats.get("sparkline_svg")
            for key in ("current_players", "change_24h", "peak_24h", "peak_all", "peak_all_ts", "avg_30d",
                        "avg_week", "spark"):
                game.setdefault(key, stats.get(key))
            if source == "steamcharts_trending" and "change_24h_fmt" not in game:
                game["change_24h_fmt"] = self._format_change(stats.get("change_24h"))
            if source in {"steamcharts_trending", "steamcharts_top_games"} and "current_players_fmt" not in game:
                game["current_players_fmt"] = self._format_count(
                    stats.get("current_players")
                )

        return games

    def _apply_store_metadata(self, games, include_images=True, studios_of=None):
        """Each game's names, store facts and pictures, with a studio mark for ``studios_of`` (all)."""
        details, covers, strips = {}, {}, {}
        items = self._store_items([str(game["app_id"]) for game in games if game.get("app_id") is not None])
        for game in games:
            app_id = game.get("app_id")
            if app_id is None:
                continue

            key = str(app_id).strip()
            if key not in details:
                if self._cached_store_details((key, None)) is not None:
                    details[key] = ({}, {})
                else:
                    details[key] = (self._fetch_store_appdetails(app_id, STEAM_PRIMARY_GAME_LANGUAGE),
                                    self._fetch_store_appdetails(app_id, STEAM_SECONDARY_GAME_LANGUAGE))
            primary, secondary = details[key]
            game["_metadata_checked"] = 2
            game["_metadata_missing"] = int(not primary) + int(not secondary)
            game["_cover_requested"] = include_images

            localized_name = self._clean_game_name(primary.get("name"))
            english_name = self._clean_game_name(secondary.get("name"))
            fallback_name = self._clean_game_name(game.get("name"))
            display_name = localized_name or english_name or fallback_name or f"应用 {app_id}"
            game["name"] = display_name
            if english_name and english_name != display_name:
                game["secondary_name"] = english_name
            elif fallback_name and fallback_name != display_name:
                game["secondary_name"] = fallback_name
            else:
                game["secondary_name"] = ""
            item = items.get(key) or {}
            game["store"] = {**self._store_facts(primary or secondary), **store_data.item_facts(item)}

            if not include_images:
                continue

            if key not in covers:
                covers[key] = self._resolve_cover_image(app_id, primary, secondary) or self._item_art(item, "header")
                strips[key] = self._item_art(item, "library_hero", STRIP_SIZE)
            game["image"], game["strip"] = covers[key], strips[key]
        if include_images:
            self._attach_studio_logos(games if studios_of is None else studios_of, items)

    def _item_art(self, item, kind, strip=None):
        """One of a store item's pictures, or a ``strip`` of that size cut from it, as a data URI, or ""."""
        url = store_data.art_url(item, kind)
        if not url:
            return ""
        try:
            return self._image_url_to_data_uri(url, strip) if strip else self._image_url_to_data_uri(url)
        except TaskCancelled:
            raise
        except Exception as error:
            logger.debug("Steam %s failed: %s", kind, error)
            return ""

    def _attach_studio_logos(self, games, items):
        """Each game's studio mark: its official logo (store["studio_wordmark"], a data URI) or,
        for a studio without one, its Steam creator clan's avatar (store["studio_logo"]). Each is
        kept a month, a few new ones a refresh (Steam's community pages rate-limit)."""
        try:
            state_path = self.cache_dir(leaf="media") / STUDIO_STATE_FILE
            state = self._read_studio_state(state_path)
            clans = self._developer_clans(games, items, state)
            avatars, wordmarks = MAX_NEW_STUDIO_LOGOS, MAX_NEW_WORDMARKS
            marks = {}
            for game in games:
                store = game.get("store")
                if not isinstance(store, dict):
                    continue
                name = str(store.get("studio") or store.get("developer") or "")
                clan = clans.get(str(game.get("app_id")), "")
                if (name, clan) not in marks:
                    wordmark, wordmarks = self._studio_wordmark(name, state, wordmarks)
                    avatar = ""
                    if clan and not wordmark:
                        avatar, avatars = self._studio_logo(clan, state, avatars)
                    marks[name, clan] = {"studio_wordmark": wordmark, "studio_logo": avatar}
                store.update({key: mark for key, mark in marks[name, clan].items() if mark})
            atomic_write_json(state_path, state)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("Steam studio logos unavailable: %s", type(exc).__name__)

    @staticmethod
    def _read_studio_state(path):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        state = state if isinstance(state, dict) else {}
        return {key: dict(state.get(key) or {}) for key in ("clans", "logos", "wordmarks")}

    @staticmethod
    def _developer_clans(games, items, state):
        """{app id: creator clan}: as the store items name them now, else as they last did."""
        known, now = state["clans"], time.time()
        for appid, clan in steam_studios.developer_clans(items.values()).items():
            known[appid] = {"clan": clan, "at": now}
        state["clans"] = SteamCharts._newest_studios(known)
        appids = {str(game.get("app_id")) for game in games}
        return {appid: entry["clan"] for appid, entry in state["clans"].items() if appid in appids and entry.get("clan")}

    @staticmethod
    def _newest_studios(entries):
        return dict(sorted(entries.items(), key=lambda pair: float(pair[1].get("at") or 0))[-MAX_STUDIOS:])

    def _studio_wordmark(self, name, state, budget):
        """(The studio's official logo as a data URI or "", the new-lookup budget left). What a
        lookup found, or that it found nothing, is kept a month; a failed one is asked again."""
        key = steam_studios.name_key(name)
        if not key:
            return "", budget
        path = self.cache_dir(leaf="media") / f"wordmark_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}.png"
        entry = state["wordmarks"].get(key) or {}
        current = bool(entry) and time.time() - float(entry.get("at") or 0) < STUDIO_LOGO_TTL and (
            not entry.get("found") or path.is_file())
        if not current and budget > 0:
            budget -= 1
            try:
                logo = store_data.official_logo(get_http_client(), name)
                if logo is not None:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    logo.save(path)
                entry = {"at": time.time(), "found": logo is not None}
                state["wordmarks"][key] = entry
                state["wordmarks"] = self._newest_studios(state["wordmarks"])
            except TaskCancelled:
                raise
            except Exception as error:
                logger.warning("Studio logo lookup on Wikidata failed: %s", type(error).__name__)
                budget = 0
        return (self._png_data_uri(path) if entry.get("found") and path.is_file() else ""), budget

    def _studio_logo(self, clan, state, budget):
        """(The studio's logo as a data URI or "", the new-fetch budget left). A logo is kept a month;
        a failed fetch keeps whatever was kept and stops this refresh's fetching."""
        path = self.cache_dir(leaf="media") / f"studio_{clan}.png"
        entry = state["logos"].get(clan) or {}
        life = STUDIO_LOGO_TTL if entry.get("url") else STUDIO_EMPTY_TTL
        # A kept logo whose file the cache has since removed is fetched again, not waited a month for.
        current = bool(entry) and time.time() - float(entry.get("at") or 0) < life and (
            not entry.get("url") or path.is_file())
        if current or budget <= 0:
            return (self._png_data_uri(path) if (entry.get("url") or not entry) and path.is_file() else ""), budget
        try:
            page = get_http_client().request_bytes(
                "GET", steam_studios.clan_page_url(clan), timeout=STEAM_STORE_TIMEOUT, max_bytes=STUDIO_PAGE_BYTES,
            ).data.decode("utf-8", "replace")
            url = steam_studios.avatar_url(page)
            if url:
                payload = get_http_client().request_bytes(
                    "GET", url, timeout=STEAM_CAPSULE_TIMEOUT, max_bytes=STEAM_CAPSULE_IMAGE_LIMITS.max_bytes,
                ).data
                logo = safe_open_image(payload, limits=STEAM_CAPSULE_IMAGE_LIMITS).convert("RGB")
                logo.resize((STUDIO_LOGO_SIZE, STUDIO_LOGO_SIZE), Image.Resampling.LANCZOS).save(path)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("Steam studio logo lookup failed: %s", type(exc).__name__)
            return (self._png_data_uri(path) if path.is_file() else ""), 0
        state["logos"][clan] = {"at": time.time(), "url": url}
        state["logos"] = self._newest_studios(state["logos"])
        return (self._png_data_uri(path) if url else ""), budget - 1

    @staticmethod
    def _png_data_uri(path):
        try:
            touch_in_use(path)
            return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError:
            return ""

    @staticmethod
    def _store_facts(details):
        """Genres, developer, price, release date, review count, Metacritic score and achievement
        count from a store appdetails entry (0 where the store has none)."""
        details = details if isinstance(details, dict) else {}
        price = details.get("price_overview") or {}

        def whole(value, high):
            return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= high else 0

        if details.get("is_free"):
            price_text = "免费"
        else:
            price_text = str(price.get("final_formatted") or "")
            # Yen and yuan share a sign; a price from the Japanese store says which it is.
            if price.get("currency") == "JPY":
                price_text = "JP" + price_text
        return {
            "genres": [str(item.get("description")) for item in details.get("genres") or []
                       if isinstance(item, dict) and item.get("description")][:2],
            "developer": str((details.get("developers") or [""])[0] or ""),
            "price": price_text,
            "discount": int(price.get("discount_percent") or 0),
            "release": str((details.get("release_date") or {}).get("date") or ""),
            "recommendations": (details.get("recommendations") or {}).get("total"),
            "metacritic": whole((details.get("metacritic") or {}).get("score"), 100),
            "achievements": whole((details.get("achievements") or {}).get("total"), 100_000),
        }

    def _steam_totals(self):
        """Steam-wide users logged in and in game over the last 48 hours (store stats page data)."""
        try:
            payload = get_http_client().request_json("GET", STEAM_USER_STATS_URL, timeout=STEAM_STORE_TIMEOUT,
                                                     max_bytes=512 * 1024).data
        except TaskCancelled:
            raise
        except Exception as error:
            logger.warning("Steam user totals unavailable: %s", error)
            return {}
        totals = {}
        for series in payload if isinstance(payload, list) else []:
            label = str((series or {}).get("label") or "").lower()
            points = [point for point in (series or {}).get("data") or []
                      if isinstance(point, list) and len(point) == 2 and isinstance(point[1], (int, float))]
            if not points:
                continue
            key = "ingame" if "game" in label else "online"
            totals[key] = int(points[-1][1])
            totals[f"{key}_peak"] = int(max(point[1] for point in points))
            if key == "online":
                totals["hours"] = self._hourly_counts(points)
                totals["day_ago"] = self._day_ago(points)
        return totals

    @staticmethod
    def _day_ago(points):
        """The count 24 hours before the last of (milliseconds, value) points, or None when none was
        taken within half an hour of then."""
        then = points[-1][0] - 24 * 3_600_000
        stamp, value = min(points, key=lambda point: abs(point[0] - then))
        return value if abs(stamp - then) <= 1_800_000 else None

    @staticmethod
    def _hourly_counts(points, count=48):
        """The last ``count`` clock hours of (milliseconds, value) points, as [hour's start in seconds,
        average, highest, lowest], oldest first; an hour without points is left out."""
        hours = {}
        for stamp, value in points:
            if isinstance(stamp, (int, float)):
                hours.setdefault(int(stamp // 3_600_000), []).append(value)
        return [[hour * 3600, sum(values) / len(values), max(values), min(values)] for hour, values in sorted(hours.items())[-count:]]

    def _resolve_cover_image(self, app_id, primary, secondary):
        """Try real store assets before the legacy CDN path, which newer apps lack."""
        attempted = set()

        def try_images(urls):
            for url in urls:
                if not url or url in attempted:
                    continue
                attempted.add(url)
                try:
                    image = self._image_url_to_data_uri(url)
                    # The disk cache also signals download/negative-cache misses
                    # with an empty string, not just exceptions.
                    if image:
                        return image
                except TaskCancelled:
                    raise
                except Exception as error:
                    logger.debug("Steam cover candidate failed for app %s: %s", app_id, error)
            return ""

        # The 460x215 header art stays sharp at row size; the small capsule is a fallback.
        image = try_images((
            primary.get("header_image"), secondary.get("header_image"),
            primary.get("capsule_image"), secondary.get("capsule_image"),
        ))
        if image:
            return image
        legacy = (STEAM_HEADER_URL.format(appid=app_id), STEAM_CAPSULE_URL.format(appid=app_id))
        missing_key = (str(app_id).strip(), None)
        if not primary and not secondary and self._cached_store_details(missing_key) is not None:
            # The CDN has its own negative cache: transient download failures
            # may recover sooner than the missing store listing.
            return try_images(legacy)
        page_missing = False
        try:
            urls = self._fetch_store_page_images(
                str(app_id), int(time.monotonic() // STEAM_STORE_METADATA_TTL)
            )
        except TaskCancelled:
            raise
        except Exception as error:
            logger.debug("Steam store page unavailable for app %s: %s", app_id, error)
            urls = ()
            page_missing = isinstance(error, _MissingStoreCover) or (
                isinstance(error, HttpStatusError) and error.status in (404, 410)
            )
        image = try_images(urls) or try_images(legacy)
        if not image:
            logger.warning("No usable Steam cover found for app %s", app_id)
            # Hidden games can still have valid CDN art. Only cool down after
            # both languages, both regions, the storefront and legacy art fail.
            if page_missing and primary is _STORE_REJECTED and secondary is _STORE_REJECTED:
                self._remember_store_details(missing_key, {}, STEAM_MISSING_COVER_TTL)
        return image

    @staticmethod
    @lru_cache(maxsize=STEAM_CAPSULE_CACHE_SIZE)
    def _fetch_store_page_images(appid, cache_epoch):
        """Cache only successful, AppID-verified official storefront image URLs."""
        if not appid.isdigit():
            raise ValueError("Invalid Steam app ID for cover lookup")
        page = get_http_client().request_text(
            "GET", f"https://store.steampowered.com/app/{appid}/",
            params={"l": STEAM_PRIMARY_GAME_LANGUAGE}, timeout=STEAM_STORE_TIMEOUT,
            max_bytes=4 * 1024 * 1024,
        ).data
        soup = BeautifulSoup(page, "html.parser")
        urls = []
        for selector, attribute in (("img.game_header_image_full", "src"), ("meta[property='og:image']", "content")):
            for node in soup.select(selector):
                url = str(node.get(attribute) or "").strip()
                parsed = urlsplit(url)
                host = (parsed.hostname or "").lower()
                if (parsed.scheme == "https" and host.endswith(".steamstatic.com")
                        and f"/steam/apps/{appid}/" in parsed.path and url not in urls):
                    urls.append(url)
        if not urls:
            raise _MissingStoreCover(f"Steam page has no verified cover for app {appid}")
        return tuple(urls)

    @staticmethod
    def _cached_store_details(key):
        with _STORE_DETAILS_LOCK:
            kept = _STORE_DETAILS.get(key)
        return kept[1] if kept and time.monotonic() < kept[0] else None

    @staticmethod
    def _remember_store_details(key, data, ttl):
        with _STORE_DETAILS_LOCK:
            _STORE_DETAILS.pop(key, None)
            _STORE_DETAILS[key] = (time.monotonic() + ttl, data)
            while len(_STORE_DETAILS) > STEAM_CAPSULE_CACHE_SIZE:
                _STORE_DETAILS.pop(next(iter(_STORE_DETAILS)))

    @staticmethod
    def _fetch_store_appdetails(app_id, language):
        appid = str(app_id or "").strip()
        if not appid.isdigit():
            return {}
        key = (appid, language)
        kept = SteamCharts._cached_store_details(key)
        if kept is not None:
            return kept
        try:
            data = SteamCharts._request_store_appdetails(appid, language)
        except TaskCancelled:
            raise
        except Exception as e:
            logger.warning(f"Steam store appdetails unavailable for {appid} ({language}): {e}")
            return {}
        if data:
            SteamCharts._remember_store_details(key, data, SteamCharts._store_details_life(appid, language))
        return data

    @staticmethod
    def _store_details_life(appid, language):
        """Seconds one game's store details are kept: between half and one and a half times
        STEAM_STORE_METADATA_TTL, fixed by the game and language, so the details of the games on
        a page come due a few at a time and not all in one refresh."""
        share = zlib.crc32(f"{appid}:{language}".encode("ascii", "replace")) / 0xFFFFFFFF
        return STEAM_STORE_METADATA_TTL * (0.5 + share)

    @staticmethod
    def _request_store_appdetails(appid, language):
        # Transient or mismatched responses must not pin missing metadata.
        payload = get_http_client().request_json(
            "GET", STEAM_STORE_APPDETAILS,
            params={"appids": appid, "l": language}, timeout=STEAM_STORE_TIMEOUT,
        ).data
        entry = payload.get(appid) if isinstance(payload, dict) else None
        # Language does not select the store country. Some valid chart entries
        # (e.g. 2315040) are unavailable in the default store but visible in CN.
        # Retry only an explicit business rejection, not malformed responses,
        # transport failures or a different app's data.
        # A game sold in one country only (3564400, in Japan) is rejected by every other.
        regional_fallback = ""
        for country in STEAM_OTHER_COUNTRIES:
            if not (isinstance(entry, dict) and entry.get("success") is False):
                break
            regional_fallback = country
            payload = get_http_client().request_json(
                "GET", STEAM_STORE_APPDETAILS,
                params={"appids": appid, "l": language, "cc": country}, timeout=STEAM_STORE_TIMEOUT,
            ).data
            entry = payload.get(appid) if isinstance(payload, dict) else None
        if isinstance(entry, dict) and entry.get("success") is False:
            return _STORE_REJECTED
        data = entry.get("data") if isinstance(entry, dict) and entry.get("success") else None
        if not isinstance(data, dict) or not data:
            raise ValueError(f"Steam response has no successful data for app {appid}")
        if str(data.get("steam_appid", appid)) != appid:
            raise ValueError(f"Steam response app ID does not match {appid}")
        if regional_fallback:
            logger.info("Steam store metadata resolved using country fallback. | app_id: %s | language: %s | country: %s",
                        appid, language, regional_fallback)
        return data

    def _fetch_homepage(self, failure_message):
        """Return SteamCharts homepage HTML or raise a descriptive runtime error."""
        # The combined page's boards are sections of one page: the second board reads the copy
        # the first one downloaded.
        shared = _SHARED_HOMEPAGE.get()
        if shared:
            return shared[0]
        try:
            steamcharts_rate_limiter.wait()
            page = get_http_client().request_text(
                "GET",
                STEAMCHARTS_HOME_URL,
                timeout=15,
                max_bytes=4 * 1024 * 1024,
                errors="replace",
            ).data
        except TaskCancelled:
            raise
        except Exception as e:
            logger.error(f"Failed to fetch SteamCharts homepage: {e}")
            raise RuntimeError(f"{failure_message}: {e}") from e
        if shared is not None:
            shared.append(page)
        return page

    @staticmethod
    def _extract_table_rows(page_html, table_id, missing_message):
        """Extract table rows from a specific homepage table id."""
        table_match = re.search(
            rf'<table[^>]*id="{re.escape(table_id)}"[^>]*>.*?</table>',
            page_html,
            re.DOTALL,
        )
        if not table_match:
            raise RuntimeError(missing_message)
        return re.findall(r"<tr[^>]*>.*?</tr>", table_match.group(0), re.DOTALL)

    @staticmethod
    def _extract_app_id(row):
        appid_match = re.search(r"/app/(\d+)", row)
        if not appid_match:
            return None
        return int(appid_match.group(1))

    @staticmethod
    def _clean_cells(row):
        tds = re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
        return [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", td)).strip()
            for td in tds
        ]

    def _scrape_steamcharts_trending(self, count):
        """Scrape the Trending section from steamcharts.com homepage."""
        homepage_html = self._fetch_homepage(
            "Unable to fetch Steam trending data. Please try again later."
        )
        rows = self._extract_table_rows(
            homepage_html,
            "trending-recent",
            "Trending section not found on steamcharts.com.",
        )

        games = []
        for row in rows:
            app_id = self._extract_app_id(row)
            if app_id is None:
                continue
            tds_clean = self._clean_cells(row)
            if len(tds_clean) < 4:
                continue

            name = html.unescape(tds_clean[0])
            change_fmt = html.unescape(tds_clean[1])
            players_raw = tds_clean[3]

            try:
                players_int = int(players_raw.replace(",", ""))
                players_fmt = self._format_count(players_int)
            except ValueError:
                players_fmt = "--"

            games.append({
                "rank": len(games) + 1,
                "app_id": app_id,
                "name": name,
                "image": STEAM_CAPSULE_URL.format(appid=app_id),
                "change_24h_fmt": change_fmt,
                "current_players_fmt": players_fmt,
            })
            if players_fmt != "--":
                games[-1]["current_players"] = players_int
            if len(games) >= count:
                break

        if not games:
            raise RuntimeError("No trending games found on steamcharts.com.")

        return games

    def _scrape_steamcharts_top_games(self, count):
        """Scrape the Top Games By Current Players section from the homepage."""
        homepage_html = self._fetch_homepage(
            "Unable to fetch Steam top games data. Please try again later."
        )
        rows = self._extract_table_rows(
            homepage_html,
            "top-games",
            "Top games section not found on steamcharts.com.",
        )

        games = []
        for row in rows:
            app_id = self._extract_app_id(row)
            if app_id is None:
                continue
            tds_clean = self._clean_cells(row)
            if len(tds_clean) < 6:
                continue

            name = html.unescape(tds_clean[1])
            try:
                players_int = int(tds_clean[2].replace(",", ""))
                players_fmt = self._format_count(players_int)
            except ValueError:
                players_fmt = "--"

            try:
                peak_players_int = int(tds_clean[4].replace(",", ""))
                peak_players_fmt = self._format_count(peak_players_int)
            except ValueError:
                peak_players_fmt = "--"

            games.append({
                "rank": len(games) + 1,
                "app_id": app_id,
                "name": name,
                "image": STEAM_CAPSULE_URL.format(appid=app_id),
                "current_players_fmt": players_fmt,
                "peak_players_fmt": peak_players_fmt,
            })
            # The homepage's own count, the one it ranks by (a chart's last point can lag it).
            if players_fmt != "--":
                games[-1]["current_players"] = players_int
            if len(games) >= count:
                break

        if not games:
            raise RuntimeError("No top games found on steamcharts.com.")

        return games

    def _scrape_steamcharts_top_records(self, count):
        """Scrape the Top Records section from the homepage."""
        homepage_html = self._fetch_homepage(
            "Unable to fetch Steam top records data. Please try again later."
        )
        rows = self._extract_table_rows(
            homepage_html,
            "toppeaks",
            "Top records section not found on steamcharts.com.",
        )

        games = []
        for row in rows:
            app_id = self._extract_app_id(row)
            if app_id is None:
                continue
            tds_clean = self._clean_cells(row)
            if len(tds_clean) < 4:
                continue

            name = html.unescape(tds_clean[0])
            try:
                peak_players_int = int(tds_clean[1].replace(",", ""))
                peak_players_fmt = self._format_count(peak_players_int)
            except ValueError:
                peak_players_fmt = "--"

            games.append({
                "rank": len(games) + 1,
                "app_id": app_id,
                "name": name,
                "image": STEAM_CAPSULE_URL.format(appid=app_id),
                "peak_players_fmt": peak_players_fmt,
                "peak_time_fmt": self._format_peak_time(tds_clean[2]),
            })
            if len(games) >= count:
                break

        if not games:
            raise RuntimeError("No top records found on steamcharts.com.")

        return games

    def _fetch_chart_data_batch(self, app_ids, sparkline_hours=48, include_change=False, sparkline_style="line"):
        """Chart figures for several games with a mode-specific window: those worked out within
        CHART_STATS_TTL come from the kept file, the rest are downloaded in parallel."""
        results = {}
        path = self.cache_dir(leaf="media") / CHART_STATS_FILE
        kept = self._read_chart_stats(path)
        now = time.time()
        wanted = []
        for app_id in app_ids:
            entry = kept.get(self._chart_stats_key(app_id, sparkline_hours, include_change, sparkline_style))
            if entry and 0 <= now - entry["at"] < CHART_STATS_TTL:
                results[app_id] = entry["stats"]
            else:
                wanted.append(app_id)
        if not wanted:
            touch_in_use(path)
            return results

        def fetch_one(app_id):
            return app_id, self._fetch_chart_stats(app_id, sparkline_hours, include_change, sparkline_style)

        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_PROVIDER_IO_WORKERS) as executor:
            futures = {executor.submit(fetch_one, aid): aid for aid in wanted}
            for future in concurrent.futures.as_completed(futures):
                try:
                    aid, stats = future.result()
                    results[aid] = stats
                except TaskCancelled:
                    raise
                except Exception as e:
                    aid = futures[future]
                    logger.warning(f"Chart data fetch failed for app {aid}: {e}")
                    results[aid] = {}

        fresh = {self._chart_stats_key(aid, sparkline_hours, include_change, sparkline_style):
                 {"at": now, "stats": results[aid]} for aid in wanted if results.get(aid)}
        if fresh:
            # Read again: the other board's figures were written since this one started.
            kept = {key: entry for key, entry in self._read_chart_stats(path).items()
                    if 0 <= now - entry["at"] < CHART_STATS_KEEP}
            kept.update(fresh)
            newest = sorted(kept.items(), key=lambda pair: pair[1]["at"])[-CHART_STATS_MAX:]
            try:
                atomic_write_json(path, dict(newest))
            except OSError as error:
                logger.warning("Steam chart figures not kept: %s", type(error).__name__)
        return results

    @staticmethod
    def _chart_stats_key(app_id, sparkline_hours, include_change, sparkline_style):
        return f"{app_id}:{sparkline_hours}:{int(bool(include_change))}:{sparkline_style}:{CHART_STATS_LAYOUT}"

    @staticmethod
    def _read_chart_stats(path):
        """{key: {"at": seconds, "stats": figures}} from the kept file; {} when absent or unreadable."""
        try:
            if path.stat().st_size > CHART_STATS_BYTES:
                return {}
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(state, dict):
            return {}
        return {key: entry for key, entry in state.items()
                if isinstance(entry, dict) and isinstance(entry.get("stats"), dict) and entry["stats"]
                and isinstance(entry.get("at"), (int, float)) and not isinstance(entry.get("at"), bool)}

    def _image_url_to_data_uri(self, image_url, strip=None):
        """The picture as a data URI, no larger than the page or, with ``strip``, only a strip of
        that size cut from it (key art is 1920x620: kept whole it would weigh megabytes a refresh)."""
        if not image_url:
            return ""
        key = image_url + (f"#strip{strip[0]}x{strip[1]}" if strip else "")
        path = self.cache_dir(leaf="media") / ("capsule_" + hashlib.sha256(key.encode("utf-8")).hexdigest() + ".png")

        def fetch():
            payload = get_http_client().request_bytes(
                "GET", image_url, timeout=STEAM_CAPSULE_TIMEOUT,
                max_bytes=STEAM_CAPSULE_IMAGE_LIMITS.max_bytes,
            ).data
            image = safe_open_image(payload, limits=STEAM_CAPSULE_IMAGE_LIMITS)
            if strip:
                image = ImageOps.fit(image.convert("RGB"), strip, method=Image.Resampling.LANCZOS, centering=STRIP_CENTRING)
            else:
                image.thumbnail((800, 480), Image.Resampling.LANCZOS)
            image.info["resource_downloaded_bytes"] = len(payload)
            return image

        image = cached_resource_image(path, fetch, ttl=7 * 24 * 3600, label="steam_capsules")
        prune_resource_images(path.parent, prefixes=("capsule_",), max_files=256,
                              max_bytes=32 * 1024 * 1024, max_age=30 * 24 * 3600,
                              label="steam_capsules", protected=(path,))
        if image is None:
            return ""
        try:
            # The picture was just opened and checked from this file, which the cache keeps as
            # PNG: its bytes go out as they are. Only a picture the cache could not keep is encoded.
            try:
                payload = path.read_bytes()
            except OSError:
                payload = b""
            if not payload.startswith(PNG_SIGNATURE) or len(payload) > STEAM_CAPSULE_IMAGE_LIMITS.max_bytes:
                output = BytesIO()
                image.save(output, format="PNG")
                payload = output.getvalue()
            return "data:image/png;base64," + base64.b64encode(payload).decode("ascii")
        finally:
            image.close()

    @staticmethod
    def _clean_game_name(name):
        return " ".join(str(name or "").split())

    def _fetch_chart_stats(self, app_id, sparkline_hours=48, include_change=True, sparkline_style="line"):
        """Fetch chart data and compute a sparkline window plus optional 24h change."""
        try:
            url = STEAMCHARTS_CHART_URL.format(appid=app_id)
            steamcharts_rate_limiter.wait()
            data = get_http_client().request_json(
                "GET",
                url,
                timeout=30,
                max_bytes=8 * 1024 * 1024,
            ).data
        except TaskCancelled:
            raise
        except Exception as e:
            logger.warning(f"Failed chart data for app {app_id}: {e}")
            return {}

        if not data:
            return {}

        # Anchor calculations to the newest datapoint timestamp instead of wall-clock
        # time. SteamCharts data timestamps can lag behind wall-clock time which
        # would skew the sparkline window and 24h comparison.
        latest_ts = data[-1][0]
        cutoff_window_ms = latest_ts - sparkline_hours * 3600 * 1000
        cutoff_24h_ms = latest_ts - 24 * 3600 * 1000
        cutoff_month_ms = latest_ts - 30 * 24 * 3600 * 1000
        cutoff_week_ms = cutoff_24h_ms - WEEK_BASE_DAYS * 24 * 3600 * 1000

        # The whole history comes with every chart (years of points), so one pass over it gathers
        # the sparkline window, the point nearest 24 hours back, the day's and all-time peaks, the
        # 30-day sum and the sum of the week before the last 24 hours (a count of 0 there is a gap
        # in the record, not an empty game). Ties keep the earliest point.
        recent_window = []
        target_24h = peak_all = None
        target_gap = day_peak = None
        month_sum = month_count = 0
        week_sum = week_count = 0
        for point in data:
            timestamp, count = point[0], point[1]
            if timestamp >= cutoff_window_ms:
                recent_window.append(point)
            gap = abs(timestamp - cutoff_24h_ms)
            if target_gap is None or gap < target_gap:
                target_gap, target_24h = gap, point
            if peak_all is None or count > peak_all[1]:
                peak_all = point
            if timestamp >= cutoff_month_ms:
                month_sum += count
                month_count += 1
                if timestamp >= cutoff_24h_ms and (day_peak is None or count > day_peak):
                    day_peak = count
                if cutoff_week_ms <= timestamp < cutoff_24h_ms and count > 0:
                    week_sum += count
                    week_count += 1

        current_players = recent_window[-1][1] if recent_window else data[-1][1]

        change_24h = None
        day_ago = None
        if include_change and len(data) >= 2:
            day_ago = target_24h[1]
            if target_24h[1] > 0:
                change_24h = ((current_players - target_24h[1]) / target_24h[1]) * 100

        sparkline_svg = self._generate_sparkline_svg(recent_window, chart_style=sparkline_style)

        return {
            "current_players": current_players,
            "change_24h": change_24h,
            "sparkline_svg": sparkline_svg,
            "peak_24h": current_players if day_peak is None else day_peak,
            "peak_all": peak_all[1],
            "peak_all_ts": peak_all[0],
            "avg_30d": round(month_sum / month_count) if month_count else None,
            # What the game drew before its last day: the base a mover's gain is measured from.
            "avg_week": round(week_sum / week_count) if week_count >= WEEK_BASE_MIN_POINTS else None,
            "spark": self._spark_values(recent_window, daily=sparkline_style == "bars"),
            # The count 24 hours before the newest point: the trend line's dashed baseline.
            "spark_base": day_ago,
        }

    @staticmethod
    def _spark_values(points, daily=False):
        """The trend line's values: a 48-hour line as is, a 30-day window as each day's peak.

        The days are whole 24 hours counted back from the newest point, so the last one is the
        past day rather than the few hours the UTC day has run (which read as a collapse).
        """
        if not daily:
            return [p[1] for p in SteamCharts._downsample_chart_points(points, target_points=40)]
        if not points:
            return []
        latest = points[-1][0]
        days = {}
        for timestamp, count in points:
            back = int((latest - timestamp) // 86_400_000)
            if back < 30:
                days[back] = max(days.get(back, 0), count)
        return [days[back] for back in sorted(days, reverse=True)]

    @staticmethod
    def _generate_sparkline_svg(data_points, width=120, height=30, chart_style="line"):
        """
        Generate inline SVG content from [[timestamp_ms, count]] pairs.
        `line` is used for 48-hour movement; `bars` mirrors SteamCharts' 30-day volume strips.
        """
        if not data_points or len(data_points) < 2:
            return None

        if chart_style == "bars":
            return SteamCharts._generate_bar_sparkline_svg(data_points, width, height)

        data_points = SteamCharts._downsample_chart_points(data_points, target_points=24)
        counts = [p[1] for p in data_points]

        if len(counts) > 5:
            smoothed = []
            for i in range(len(counts)):
                window = counts[max(0, i - 2):min(len(counts), i + 3)]
                smoothed.append(sum(window) / len(window))
            counts = smoothed

        min_c, max_c = min(counts), max(counts)
        if max_c == min_c or (max_c - min_c) < (max_c * 0.001):
            y = height / 2
            return f'<polyline points="0,{y} {width},{y}" />'

        range_c = max_c - min_c
        margin = range_c * 0.15
        plot_min = min_c - margin
        plot_max = max_c + margin
        plot_range = plot_max - plot_min

        points = []
        for i, c in enumerate(counts):
            x = (i / (len(counts) - 1)) * width
            y = (height - 2) - ((c - plot_min) / plot_range) * (height - 4) + 1
            y = SteamCharts._amplify_sparkline_y(y, height)
            points.append(f"{x:.1f},{y:.1f}")

        return '<polyline points="{}" />'.format(" ".join(points))

    @staticmethod
    def _amplify_sparkline_y(y, height):
        center = height / 2
        amplified = center + (y - center) * LINE_SPARKLINE_AMPLIFICATION
        lower = LINE_SPARKLINE_EDGE_PADDING
        upper = height - LINE_SPARKLINE_EDGE_PADDING
        return min(upper, max(lower, amplified))

    @staticmethod
    def _generate_bar_sparkline_svg(data_points, width=120, height=30):
        data_points = SteamCharts._downsample_chart_points(data_points, target_points=30)
        counts = [p[1] for p in data_points]
        if not counts:
            return None

        min_c, max_c = min(counts), max(counts)
        usable_height = max(1, height - 2)
        step = width / len(counts)
        bar_width = max(1.0, step * 0.72)
        rects = []

        for i, count in enumerate(counts):
            if max_c == min_c or (max_c - min_c) < (max_c * 0.001):
                ratio = 0.58
            else:
                ratio = (count - min_c) / (max_c - min_c)
                ratio = 0.18 + ratio * 0.82
            bar_height = max(1.0, ratio * usable_height)
            x = i * step + (step - bar_width) / 2
            y = height - 1 - bar_height
            rects.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width:.1f}" height="{bar_height:.1f}" />'
            )

        return "".join(rects)

    @staticmethod
    def _downsample_chart_points(data_points, target_points):
        if len(data_points) <= target_points:
            return data_points
        indices = [
            int(i * (len(data_points) - 1) / (target_points - 1))
            for i in range(target_points)
        ]
        return [data_points[i] for i in indices]

    @staticmethod
    def _format_count(count):
        """Format player count with thousands separator."""
        if count is None:
            return "--"
        return f"{count:,}"

    @staticmethod
    def _format_change(change):
        """Format 24h change as signed percentage."""
        if change is None:
            return "--"
        sign = "+" if change >= 0 else ""
        return f"{sign}{change:.1f}%"

    @staticmethod
    def _format_peak_time(raw_value):
        """Format SteamCharts Top Records timestamps like 'Aug 2024'."""
        if not raw_value:
            return "--"
        try:
            return datetime.strptime(raw_value, "%Y-%m-%dT%H:%M:%SZ").strftime("%b %Y")
        except ValueError:
            return raw_value
