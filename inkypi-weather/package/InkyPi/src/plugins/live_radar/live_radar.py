from __future__ import annotations
from utils.resource_cache import cached_resource_image, measured_image_response, prune_resource_images

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from functools import lru_cache, partial
from urllib.parse import quote, urlsplit
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import unicodedata

from PIL import Image, ImageChops, ImageDraw, ImageOps
import requests
from urllib3.exceptions import MaxRetryError, ReadTimeoutError

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.presentation import PresentationMode
from plugins.base_plugin.render_provenance import (
    SourceProvenance,
    attach_source_provenance,
)
from plugins.context_cache import write_context
from utils.plugin_cache import unix_sample_time
from plugins.live_radar import comic_art, placeholder_art, stage_lights
from plugins.live_radar.readable_fonts import readable_font
from plugins.sports_dashboard.render_fonts import render_font_scope
from utils.decoded_art import decoded_art_cache
from utils.doodle_backdrop import paint_doodles
from runtime.long_task_executor import current_task_context
from runtime.provider_lanes import run_provider_lanes
from runtime.refresh_contracts import TaskCancelled
from utils.cache_manager import touch_in_use
from utils.http_client import DeadlineRetry, get_http_session
from utils.image_badges import draw_image_badge
from utils.picture_grounds import readable_on
from utils.safe_image import ImageLimits

logger = logging.getLogger(__name__)

MEDIA_DOWNLOAD_SECONDS = 20
MEDIA_RENDER_RESERVE_SECONDS = 5
# Platforms whose statuses are asked for at the same time.
STATUS_FETCH_WORKERS = 2
_BATCH_CIRCUIT_LOCK = threading.Lock()

DEFAULT_API_URL = "https://liveradar.pages.dev/api/status/batch"
DEFAULT_ROOMS_TEXT = "\n".join(
    [
        "bilibili|545318|fav",
        "douyu|6979222|fav",
        "twitch|xqc",
        "douyu|60937|fav",
        "twitch|shroud",
        "bilibili|22747736|fav",
        "douyu|12306|fav",
        "twitch|hasanabi",
        "douyu|1126960",
        "douyu|52",
        "douyu|2561707",
        "douyu|57321|fav",
        "douyu|522387",
        "bilibili|7720242",
        "bilibili|1992214",
        "bilibili|6655",
        "bilibili|931522",
        "bilibili|13140424",
        "bilibili|956152",
        "bilibili|473",
        "bilibili|22915949",
        "bilibili|5017134",
        "bilibili|866360",
        "bilibili|11623469",
        "bilibili|23447617",
        "bilibili|139",
        "bilibili|7586498",
        "bilibili|5229|fav",
        "bilibili|25018616",
        "bilibili|21198073",
        "douyu|24422",
        "bilibili|2366002",
        "twitch|ishowspeed",
        "twitch|j_blow",
        "twitch|asmongold",
        "twitch|pokimane",
        "twitch|jinnytty|fav",
        "bilibili|17526",
        "bilibili|5460313",
        "douyu|3935426",
        "douyu|93589",
        "douyu|10639765|fav",
        "douyu|252140",
        "bilibili|24065",
        "bilibili|4417875",
        "douyu|3507497|fav",
        "douyu|110",
        "bilibili|682048",
        "twitch|lululuvely",
        "twitch|emiru",
        "twitch|berticuss",
        "douyu|71415",
        "douyu|48699",
        "douyu|9999",
        "douyu|456302",
        "bilibili|733|fav",
        "bilibili|6",
        "bilibili|20984",
        "bilibili|23668205",
        "douyu|8682569",
        "bilibili|382436",
        "bilibili|173551",
        "twitch|jie_220",
        "twitch|ludwig",
        "douyu|4067868",
    ]
)
CACHE_SCHEMA_VERSION = "live-radar-card-wall-v1"
BATCH_LIMIT = 10
BATCH_FAILURE_COOLDOWN_SECONDS = 5 * 60
COVER_MAX_BYTES = 5 * 1024 * 1024
COVER_MAX_SIZE = (960, 540)
COVER_RETRY_SECONDS = 60
# A live stream's snapshot follows the snapshot setting; the picture of a room that is
# not live (its last frame, its static cover, a replay) is kept this long.
IDLE_COVER_CACHE_SECONDS = 6 * 3600
COVER_STALE_SECONDS = 10 * 60
AVATAR_MAX_BYTES = 2 * 1024 * 1024
AVATAR_MAX_SIZE = (256, 256)
AVATAR_CACHE_SECONDS = 24 * 3600
# A room whose request failed keeps its last answer this long.
KEPT_STATUS_SECONDS = 15 * 60
COVER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Referer": "https://liveradar.pages.dev/",
}
BILIBILI_ROOM_INFO_URL = "https://api.live.bilibili.com/room/v1/Room/get_info"
BILIBILI_UID_STATUS_URL = "https://api.live.bilibili.com/room/v1/Room/get_status_info_by_uids"
BILIBILI_DIRECT_BATCH_LIMIT = 50
BILIBILI_ROOM_MAP_TTL_SECONDS = 7 * 24 * 3600
# Each room's entry lives a little longer than the last by an amount fixed by its id,
# so entries written together come due a few per refresh instead of all in one.
BILIBILI_ROOM_MAP_SPREAD_SECONDS = 2 * 24 * 3600
BILIBILI_ROOM_MAP_NEGATIVE_TTL_SECONDS = 6 * 3600
BILIBILI_PROFILE_KEYS = ("uname", "face")
TWITCH_TOKEN_URL = "https://id.twitch.tv/oauth2/token"
TWITCH_STREAMS_URL = "https://api.twitch.tv/helix/streams"
TWITCH_USERS_URL = "https://api.twitch.tv/helix/users"
# The aggregator's Kick snapshot path is denied by Kick's CDN; Kick's own public
# livestream endpoint names the current thumbnail in several widths.
KICK_LIVESTREAM_URL = "https://kick.com/api/v2/channels/{slug}/livestream"
KICK_THUMBNAIL_MIN_WIDTH = 640
BILIBILI_API_HEADERS = {
    "User-Agent": COVER_HEADERS["User-Agent"],
    "Accept": "application/json",
    "Referer": "https://live.bilibili.com/",
}
# The aggregator has no Douyin source. Douyin's own web room API answers once the
# request carries the anonymous ttwid cookie that the live site sets on its first
# response; only that response's headers are read, and the cookie is kept a day.
DOUYIN_HOME_URL = "https://live.douyin.com/"
DOUYIN_ENTER_URL = "https://live.douyin.com/webcast/room/web/enter/"
DOUYIN_ENTER_PARAMS = {
    "aid": "6383",
    "app_name": "douyin_web",
    "live_id": "1",
    "device_platform": "web",
    "language": "zh-CN",
    "enter_from": "web_live",
    "cookie_enabled": "true",
    "screen_width": "1920",
    "screen_height": "1080",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Chrome",
    "browser_version": "124.0",
}
DOUYIN_API_HEADERS = {
    "User-Agent": COVER_HEADERS["User-Agent"],
    "Accept": "application/json",
    "Referer": DOUYIN_HOME_URL,
}
DOUYIN_COOKIE_TTL_SECONDS = 24 * 3600
TWITCH_USERS_TTL_SECONDS = 24 * 3600
DOUYIN_LIVE_STATUS = 2
# YouTube, read straight from a channel's /live page with no key (the aggregator has no YouTube):
# a live channel's page carries the stream's player response (its title, video and channel), the
# viewers watching now and its owner's avatar; an offline one is the channel's own page (its name
# and avatar in the og: tags). A room is a channel id (UC...) or an @handle.
YOUTUBE_LIVE_URL = "https://www.youtube.com/{path}/live"
YOUTUBE_CHANNEL_ID = re.compile(r"UC[\w-]{22}")
YOUTUBE_HANDLE = re.compile(r"@?[\w.-]{3,40}")
YOUTUBE_VIDEO_ID = re.compile(r"[\w-]{11}")
YOUTUBE_PAGE_MAX_BYTES = 4 * 1024 * 1024
YOUTUBE_HEADERS = {"User-Agent": COVER_HEADERS["User-Agent"], "Accept-Language": "en-US,en;q=0.8"}
# A live stream's frame (YouTube refreshes it while the stream runs), as the card's snapshot.
YOUTUBE_LIVE_FRAME_URL = "https://i.ytimg.com/vi/{video}/maxresdefault_live.jpg"
YOUTUBE_STARTED = re.compile(r"Started streaming (\d+) (second|minute|hour)s? ago")
YOUTUBE_STARTED_UNITS = {"second": 1, "minute": 60, "hour": 3600}

PLATFORMS = {
    "douyu": {"label": "DOUYU", "short": "DY"},
    "bilibili": {"label": "BILIBILI", "short": "B"},
    "douyin": {"label": "DOUYIN", "short": "DYN"},
    "youtube": {"label": "YOUTUBE", "short": "YT"},
    "twitch": {"label": "TWITCH", "short": "TW"},
    "kick": {"label": "KICK", "short": "K"},
    "picarto": {"label": "PICARTO", "short": "PA"},
    "soop": {"label": "SOOP", "short": "SO"},
}
# Main brand colours for card borders and the LIVE TOO name lines; other
# platforms keep the theme colours.
PLATFORM_BRAND_COLORS = {
    "bilibili": (0, 174, 236),
    "douyin": (254, 44, 85),
    "youtube": (255, 0, 0),
    "twitch": (145, 70, 255),
    "douyu": (255, 119, 0),
    "kick": (83, 252, 24),
}
LIVE_STATUS_DOT = (0, 170, 80)
STATUS_TOTAL_FILLS = {
    "live": LIVE_STATUS_DOT,
    "replay": (255, 196, 32),
    "offline": (196, 196, 196),
    "error": (220, 55, 48),
}

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
PLATFORM_ICON_FILES = {
    platform: os.path.join(PLUGIN_DIR, "platform_icons", f"{platform}.png")
    for platform in ("douyu", "bilibili", "douyin", "twitch", "kick", "youtube")
}
# Quiet doodles of each platform's world in its brand colour, under a live card's text panel
# and an offline row, so the white room there says where the stream is.
PLATFORM_DOODLE_FILES = {
    platform: os.path.join(PLUGIN_DIR, "platform_doodles", f"{platform}.png")
    for platform in ("douyu", "bilibili", "douyin", "twitch", "kick", "youtube")
}
PLATFORM_DOODLE_STRENGTH = 0.28
# The footer names every platform LiveRadar follows by its official logo, transparent and in its own
# colours (tools/build_source_logos.py; platform_logos.source.json), this tall and at most this far apart.
FOOTER_PLATFORMS = ("bilibili", "douyu", "douyin", "youtube", "twitch", "kick", "soop", "picarto")
PLATFORM_LOGO_FILES = {
    platform: os.path.join(PLUGIN_DIR, "platform_logos", f"{platform}.png") for platform in FOOTER_PLATFORMS
}
FOOTER_LOGO_HEIGHT = 15
FOOTER_LOGO_GAP = (10, 26)
STATUS_ICON_FILES = {
    kind: os.path.join(PLUGIN_DIR, "status_icons", f"{kind}.png")
    for kind in ("live", "fav", "superfav")
}
TITLE_LOGO_FILE = "liveradar_logo.png"
TITLE_WORDMARK_FILE = "liveradar_wordmark.png"
HEADER_ART_FILE = "liveradar_header_art.png"
SECTION_TITLE_WORDMARK_FILES = {
    "LIVE NOW": "liveradar_section_live_now.png",
    "LIVE TOO": "liveradar_section_live_too.png",
    "OFFLINE": "liveradar_section_offline.png",
    "REPLAY": "liveradar_section_replay.png",
}
# The comic page lies on a scene that follows the room: a buzzing broadcast district once
# this many streamers are live, an afternoon skyline with a sweeping radar dish from the
# next count, and a sleeping city under the moon below that.
LIVE_BACKDROP_FILES = (
    ("prime", 10, "liveradar_backdrop_prime.jpg"),
    ("steady", 3, "liveradar_backdrop_steady.jpg"),
    ("quiet", 0, "liveradar_backdrop_quiet.jpg"),
)
# How far the scene is laid over the page: a light tint by day, a little more by night.
LIVE_BACKDROP_SHARE = {"light": 0.2, "dark": 0.28}
# Largest offline doodle drawn in a compact card's free space.
COMPACT_PLACEHOLDER_SIZE = (150, 24)
HEADER_ART_SIZE = (270, 64)
TITLE_WORDMARK_SIZE = (226, 58)
SECTION_TITLE_WORDMARK_SIZE = (78, 22)
# Each title is as wide as its own lettering, so the ink tab hugs it.
SECTION_TITLE_WORDMARK_SIZES = {
    "LIVE NOW": (98, 22),
    "LIVE TOO": (93, 22),
    "OFFLINE": (87, 22),
    "REPLAY": (84, 22),
}
# The wordmark image carries a transparent margin on its left; pasting it this far left of
# the page margin starts its letters on the margin.
TITLE_WORDMARK_OFFSET_X = -24
TITLE_LOGO_SCALE = 1.4
CARD_DETAIL_FONT_SIZE_NUDGE = 2
CARD_DETAIL_Y_NUDGE = 2
CARD_META_Y_NUDGE = 2
LIVE_CARD_SNAPSHOT_TITLE_MAX_SIZE = 10 + CARD_DETAIL_FONT_SIZE_NUDGE
LIVE_CARD_TITLE_MAX_SIZE = 14 + CARD_DETAIL_FONT_SIZE_NUDGE
COMPACT_CARD_DETAIL_MAX_SIZE = 8 + CARD_DETAIL_FONT_SIZE_NUDGE
# LIVE TOO is one framed cover wall sized to the extra live streams. In landscape
# up to LIVE_QUEUE_ONE_ROW_MAX share one row while every tile stays at least
# LIVE_QUEUE_ROW_TILE_MIN_W wide (OFFLINE shrinks to its slim minimum for that),
# tiles growing up to the large width; more fill the height as two rows of 3-6
# columns. OFFLINE takes the rest of the row: full cards when wide enough, else a
# slim list. Portrait keeps two halves and adds rows. Each tile is a full-bleed
# snapshot, never taller than a 16:9 cover, over a name strip whose top edge is a
# 3 px platform-colour line; free cells of the last row merge into one live-count
# tile.
LIVE_QUEUE_TILE_MIN_W = 90
LIVE_QUEUE_MIN_COLUMNS = 2
LIVE_QUEUE_MAX_COLUMNS = 6
LIVE_QUEUE_MAX_ITEMS = 12
LIVE_QUEUE_TILE_W = 94
LIVE_QUEUE_LARGE_TILE_W = 158
LIVE_QUEUE_ROW_TILE_MIN_W = 96
LIVE_QUEUE_ONE_ROW_MAX = 5
LIVE_WALL_OFFLINE_MIN_W = 176
OFFLINE_LIST_MIN_ROW_H = 24
OFFLINE_CARDS_MIN_W = 300
# Replays get a wall of their own beside a slim OFFLINE list once the right
# column has room for both; the wall keeps the LIVE TOO tiles in a replay frame.
# Replays are quiet-hour filler: once LIVE TOO cannot show every live stream
# beside them, the wall is dropped and LIVE TOO takes the width back.
OFFLINE_SLIM_MIN_W = 150
REPLAY_SECTION_MIN_W = 190
REPLAY_SECTION_SHARE = 0.55
REPLAY_FRAME_WIDTH = 3
LIVE_QUEUE_MIN_TILE_H = 40
LIVE_QUEUE_NAME_STRIP_H = 15
LIVE_QUEUE_BRAND_LINE_H = 3
# The streamer's avatar sits at the start of the name strip and peeks into the snapshot.
LIVE_QUEUE_AVATAR_SIZE = 18
# The room title uses whatever space remains after the name and a compact divider.
LIVE_QUEUE_TITLE_SIZE = 8
LIVE_QUEUE_TITLE_GAP = 2
LIVE_QUEUE_RADIUS = 8
STATUS_RANK = {
    "live": 0,
    "replay": 1,
    "offline": 2,
    "error": 3,
}

# The favourite star at the right of a live card's text panel.
CARD_BODY_FAV_SIZE = 26
# A live streamer's avatar wears its platform, as the apps mark a profile picture: the 1 px edge
# takes the brand colour and the official icon rides the lower right corner, this large on a
# LIVE NOW card and on a LIVE TOO tile.
CARD_AVATAR_PLATFORM_MARK_SIZE = 16
LIVE_QUEUE_AVATAR_PLATFORM_MARK_SIZE = 11
# Mr.Quin is the favourite of favourites. Each of his rooms counts as a favourite whatever the
# saved list marks, and whichever of them is live opens LIVE NOW ahead of every other stream,
# favourites included (several at once keep this order).
TOP_FAVORITE_ROOMS = (
    ("bilibili", "545318"),  # Mr.Quin
    ("kick", "quin3614"),
    ("douyin", "200525029536"),  # 摸鱼奎恩
)
# His avatar's 1 px edge is drawn in the favourite star's gold instead of ink, wherever it is drawn,
# and his rooms wear the super-favourite star (status_icons/superfav.png) where others wear fav.png.
TOP_FAVORITE_RING_GOLD = (254, 182, 1)
# The super-favourite star sits inside a burst of rays; drawn this much larger than a plain star's
# slot, its own star comes out the same size as the plain one beside it.
SUPERFAV_BADGE_SCALE = 1.4
FAVORITE_PRIORITY = {
    **{room: rank for rank, room in enumerate(TOP_FAVORITE_ROOMS)},
    ("douyu", "60937"): 3,
    ("douyu", "6979222"): 4,
    ("douyu", "12306"): 5,
    ("douyu", "57321"): 6,
    ("bilibili", "5229"): 7,
    ("twitch", "jinnytty"): 8,
    ("douyu", "10639765"): 9,
    ("douyu", "3507497"): 10,
    ("bilibili", "733"): 11,
    ("bilibili", "22747736"): 12,  # 不死鸟总监
}


@dataclass(frozen=True)
class _MediaPolicy:
    read_only: bool = False
    deadline: float | None = None
    cover_width: int = COVER_MAX_SIZE[0]

    def thumbnail_bounds(self, source, size):
        if size != COVER_MAX_SIZE or self.cover_width >= size[0]:
            return size
        # The largest cover is 133 px tall. Keep room for the centered crop
        # in either orientation, including panoramic live video.
        scale = max(self.cover_width / source.width, 300 / source.height)
        return (
            min(size[0], math.ceil(source.width * scale)),
            min(size[1], math.ceil(source.height * scale)),
        )


_MEDIA_POLICY = ContextVar("live_radar_media_policy", default=_MediaPolicy())


class LiveRadar(BasePlugin):
    def presentation_mode(self, settings):
        del settings
        return PresentationMode.NO_CHANGE

    def get_live_refresh_state(self, settings, current_dt):
        del current_dt
        settings = settings or {}
        if not isinstance(settings, dict) or not (
            {"roomsJson", "roomsText"} & settings.keys()
        ):
            return None

        rooms = self._parse_rooms(settings, use_default_text=False)
        if not rooms:
            return None
        api_url = str(settings.get("apiUrl") or DEFAULT_API_URL).strip() or DEFAULT_API_URL
        fetch_avatars = self._bool_setting(settings.get("fetchAvatars"), True)
        cache_key = self._cache_key(rooms, api_url, fetch_avatars)
        cache_entry = self._read_cache_read_only(cache_key)
        results = cache_entry.get("results") if isinstance(cache_entry, dict) else None
        has_live = isinstance(results, list) and any(
            isinstance(result, dict)
            and result.get("ok", True) is not False
            and not result.get("error")
            and isinstance(result.get("status"), dict)
            and result["status"].get("isLive") is True
            and not result["status"].get("isError")
            for result in results
        )
        if not has_live:
            return None

        status_seconds = self._int_setting(settings, "cacheSeconds", 60, 20, 3600)
        snapshot_seconds = self._int_setting(settings, "snapshotCacheSeconds", 60, 30, 1800)
        return {
            "active": True,
            "interval_seconds": min(status_seconds, snapshot_seconds),
        }

    def generate_settings_template(self):
        template_params = super().generate_settings_template()
        template_params["style_settings"] = False
        return template_params

    def generate_image(self, settings, device_config):
        settings = settings or {}
        dimensions = self.get_dimensions(device_config)

        rooms = self._parse_rooms(settings)
        if not rooms:
            rooms = self._parse_rooms({"roomsText": DEFAULT_ROOMS_TEXT})
        if not rooms:
            raise RuntimeError("LiveRadar needs at least one streamer card.")

        api_url = str(settings.get("apiUrl") or DEFAULT_API_URL).strip() or DEFAULT_API_URL
        cache_seconds = self._int_setting(settings, "cacheSeconds", 60, 20, 3600)
        timeout = self._int_setting(settings, "timeoutSeconds", 20, 5, 45)
        fetch_avatars = self._bool_setting(settings.get("fetchAvatars"), True)
        self._twitch_credentials = self._load_twitch_credentials(device_config)
        theme_render_only = self._bool_setting(settings.get("_theme_render_only"), False)
        force_refresh = self._bool_setting(settings.get("forceRefresh"), False) and not theme_render_only
        show_snapshots = self._bool_setting(settings.get("showSnapshots"), True)
        snapshot_cache_seconds = self._int_setting(settings, "snapshotCacheSeconds", 60, 30, 1800)
        avatar_cache_seconds = self._int_setting(
            settings, "avatarCacheSeconds", AVATAR_CACHE_SECONDS, 300, 7 * 24 * 3600
        )

        cache_key = self._cache_key(rooms, api_url, fetch_avatars)
        cache_entry = self._read_cache(cache_key)
        now_ts = time.time()
        warning = ""
        from_cache = False
        provenance = SourceProvenance.LOCAL_FALLBACK

        cached_results = cache_entry.get("results") if isinstance(cache_entry, dict) else None
        fetched = unix_sample_time(cache_entry.get("fetched_at"), now_ts) if isinstance(cache_entry, dict) else None
        cache_is_fresh = fetched is not None and now_ts - fetched < cache_seconds
        cache_has_success = self._results_have_success(cached_results)
        if isinstance(cached_results, list) and (
            theme_render_only or (cache_has_success and not force_refresh and cache_is_fresh)
        ):
            results = cache_entry["results"]
            from_cache = True
            provenance = (
                SourceProvenance.FRESH_CACHE
                if cache_has_success and cache_is_fresh
                else SourceProvenance.STALE_CACHE
                if cache_has_success
                else SourceProvenance.LOCAL_FALLBACK
            )
        elif theme_render_only:
            raise RuntimeError("Theme-only redraw requires a warm LiveRadar status cache.")
        else:
            try:
                previous_deadline = getattr(self, "_status_refresh_deadline", None)
                self._status_refresh_deadline = (
                    self._status_refresh_now() + max(1.0, float(cache_seconds) - 5.0)
                )
                try:
                    fetched_results = self._fetch_statuses(rooms, api_url, timeout, fetch_avatars)
                finally:
                    self._status_refresh_deadline = previous_deadline
                if self._results_have_success(fetched_results):
                    results = self._keep_recent_answers(rooms, fetched_results, cached_results, fetched, now_ts)
                    self._write_cache(cache_key, {"fetched_at": now_ts, "results": results})
                    provenance = SourceProvenance.LIVE
                elif cache_has_success:
                    results = cached_results
                    from_cache = True
                    warning = "STALE CACHE"
                    provenance = SourceProvenance.STALE_CACHE
                else:
                    results = fetched_results
                    warning = "FETCH ERROR"
                    provenance = SourceProvenance.LOCAL_FALLBACK
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar status fetch failed: %s", exc)
                if cache_has_success:
                    results = cached_results
                    from_cache = True
                    warning = "STALE CACHE"
                    provenance = SourceProvenance.STALE_CACHE
                else:
                    results = [
                        {
                            "ok": False,
                            "platform": room["platform"],
                            "id": room["id"],
                            "error": str(exc),
                            "status": self._default_status(room, is_error=True),
                        }
                        for room in rooms
                    ]
                    warning = "FETCH ERROR"
                    provenance = SourceProvenance.LOCAL_FALLBACK

        generated_at = datetime.now(timezone.utc)
        measured = fetched if from_cache else now_ts
        observed_at = datetime.fromtimestamp(measured, timezone.utc) if measured is not None else None
        if from_cache and provenance != SourceProvenance.FRESH_CACHE:
            warning = "STALE CACHE" if cache_has_success else "FETCH ERROR"
        try:
            cards = self._merge_results(rooms, results)
            if not theme_render_only and provenance in (SourceProvenance.LIVE, SourceProvenance.FRESH_CACHE):
                self._write_context(cards, observed_at, cache_seconds, from_cache, warning)
            theme = self._theme(settings, device_config)
            layout = {
                "observed_at": observed_at,
                "max_live_cards": self._int_setting(settings, "maxLiveCards", 3, 1, 3),
                "max_offline_cards": self._int_setting(settings, "maxOfflineCards", 3, 1, 5),
                "show_snapshots": show_snapshots,
                "snapshot_cache_seconds": snapshot_cache_seconds,
                "avatar_cache_seconds": avatar_cache_seconds,
            }
            slots = min(layout["max_live_cards"], sum(card["status"] == "live" for card in cards))
            # A URL is shared between the main row and small tiles. Size it
            # for twice the largest slot, capped at the existing cache limit.
            cover_width = max(480, 2 * math.ceil(dimensions[0] / slots)) if slots > 1 else COVER_MAX_SIZE[0]
            media_token = _MEDIA_POLICY.set(_MediaPolicy(
                read_only=theme_render_only,
                deadline=self._status_refresh_now() + MEDIA_DOWNLOAD_SECONDS,
                cover_width=min(COVER_MAX_SIZE[0], cover_width),
            ))
            try:
                image = self._render_dashboard(
                    cards,
                    dimensions,
                    theme,
                    generated_at,
                    from_cache,
                    warning,
                    layout,
                )
                if not theme_render_only:
                    self._maintain_resource_images(cards)
                return attach_source_provenance(image, provenance)
            finally:
                _MEDIA_POLICY.reset(media_token)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.exception("LiveRadar dashboard render failed: %s", exc)
            try:
                theme = self._theme(settings, device_config)
            except Exception:
                theme = self._fallback_theme()
            image = self._render_failure_dashboard(dimensions, theme, generated_at, exc)
            return attach_source_provenance(image, SourceProvenance.LOCAL_FALLBACK)

    @staticmethod
    def _results_have_success(results):
        return isinstance(results, list) and any(
            isinstance(result, dict)
            and result.get("ok", True) is not False
            and not result.get("error")
            and isinstance(result.get("status"), dict)
            for result in results
        )

    def _keep_recent_answers(self, rooms, results, cached_results, fetched, now_ts):
        """A failed room keeps its last answer, dated by when it was given so it cannot outlive its time."""
        def has_answer(result):
            # A provider may also report its failure inside a result it calls ok.
            return self._results_have_success([result]) and not result["status"].get("isError")

        kept_by_key = self._results_by_key(cached_results if isinstance(cached_results, list) else [])
        answers = []
        for room, result in zip(rooms, results):
            previous = kept_by_key.get(self._room_key(room))
            if (
                not has_answer(result)
                and not str(result.get("error") or "").endswith("_not_found")
                and has_answer(previous)
            ):
                answered = unix_sample_time(previous.get("answered_at", fetched), now_ts)
                if answered is not None and now_ts - answered < KEPT_STATUS_SECONDS:
                    result = {**previous, "answered_at": answered}
            answers.append(result)
        return answers

    @staticmethod
    def _load_twitch_credentials(device_config):
        values = []
        for key in ("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET"):
            value = ""
            if device_config is not None and hasattr(device_config, "load_env_key"):
                try:
                    value = device_config.load_env_key(key) or ""
                except Exception as exc:
                    logger.warning("Could not load %s for LiveRadar: %s", key, exc.__class__.__name__)
            values.append(str(value or os.getenv(key, "") or "").strip())
        return tuple(values)

    def _fetch_statuses(self, rooms, api_url, timeout, fetch_avatars):
        session = get_http_session()
        rooms_by_platform = {}
        for room in rooms:
            platform = str(room.get("platform") or "").lower()
            rooms_by_platform.setdefault(platform, []).append(room)

        direct = {
            "twitch": self._fetch_twitch_platform,
            "bilibili": self._fetch_bilibili_platform,
            "douyin": self._fetch_douyin_platform,
            "youtube": self._fetch_youtube_platform,
        }
        # The aggregator's Douyu batch takes about as long as all other platforms together,
        # so it starts first and has one of the two workers to itself.
        relayed = [platform for platform in rooms_by_platform if platform not in direct]
        started = relayed + [platform for platform in ("douyin", "youtube", "bilibili", "twitch")
                             if platform in rooms_by_platform]

        def lane(platform):
            fetch = direct.get(platform) or partial(self._fetch_relayed_platform, platform)
            return partial(fetch, session, rooms_by_platform[platform], api_url, timeout, fetch_avatars)

        outcomes = dict(zip(started, run_provider_lanes(
            [lane(platform) for platform in started], STATUS_FETCH_WORKERS)))

        fetched_results = []
        source_health = {}
        for platform in [name for name in direct if name in outcomes] + relayed:
            platform_results, source_health[platform] = outcomes[platform]
            fetched_results.extend(platform_results)
        results_by_key = self._results_by_key(fetched_results)
        ordered_results = [
            results_by_key.get(self._room_key(room), self._missing_source_result(room))
            for room in rooms
        ]
        self._write_source_health(source_health)
        return ordered_results

    # One platform's whole fetch, fallback included: (results, source health entry). Two of
    # these run at a time, so any state shared between platforms needs a lock.
    def _fetch_twitch_platform(self, session, rooms, api_url, timeout, fetch_avatars):
        started = self._source_health_elapsed_now()
        source_name = "twitch_helix"
        source_error = None
        client_id, client_secret = getattr(self, "_twitch_credentials", ("", ""))
        client_id = str(client_id or os.getenv("TWITCH_CLIENT_ID", "") or "").strip()
        client_secret = str(client_secret or os.getenv("TWITCH_CLIENT_SECRET", "") or "").strip()
        try:
            results = self._fetch_twitch_statuses_direct(
                session,
                rooms,
                timeout,
                fetch_avatars,
                client_id,
                client_secret,
            )
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("LiveRadar Twitch Helix unavailable; using platform fallback: %s", exc.__class__.__name__)
            source_name = "twitch_helix+aggregator_fallback"
            source_error = exc
            results = self._fetch_aggregator_platform(session, rooms, api_url, timeout, fetch_avatars, "twitch")
        return results, self._source_health_entry(source_name, started, rooms, results, source_error)

    def _fetch_bilibili_platform(self, session, rooms, api_url, timeout, fetch_avatars):
        started = self._source_health_elapsed_now()
        source_name = "bilibili_direct"
        source_error = None
        try:
            direct_results = self._fetch_bilibili_statuses_direct(session, rooms, timeout, fetch_avatars)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("LiveRadar direct Bilibili source unavailable: %s", exc.__class__.__name__)
            source_error = exc
            direct_results = []
        direct_by_key = self._results_by_key(direct_results)
        fallback_rooms = [
            room
            for room in rooms
            if (
                direct_by_key.get(self._room_key(room), {}).get("error")
                != "bilibili_room_not_found"
                and self._needs_bilibili_direct_fallback(
                    room,
                    direct_by_key.get(self._room_key(room), {}),
                )
            )
        ]
        if fallback_rooms:
            source_name = "bilibili_direct+aggregator_fallback"
            fallback_results = self._fetch_aggregator_platform(
                session,
                fallback_rooms,
                api_url,
                timeout,
                fetch_avatars,
                "bilibili",
            )
            for key, result in self._results_by_key(fallback_results).items():
                # A direct failure knows the streamer's name; a failed fallback does not.
                if result.get("ok") is not False or key not in direct_by_key:
                    direct_by_key[key] = result
        results = [
            direct_by_key.get(self._room_key(room), self._missing_source_result(room))
            for room in rooms
        ]
        return results, self._source_health_entry(source_name, started, rooms, results, source_error)

    def _fetch_douyin_platform(self, session, rooms, _api_url, timeout, fetch_avatars):
        started = self._source_health_elapsed_now()
        source_error = None
        try:
            results = self._fetch_douyin_statuses_direct(session, rooms, timeout, fetch_avatars)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("LiveRadar direct Douyin source unavailable: %s", exc.__class__.__name__)
            source_error = exc
            results = [self._missing_source_result(room) for room in rooms]
        return results, self._source_health_entry("douyin_direct", started, rooms, results, source_error)

    def _fetch_youtube_platform(self, session, rooms, _api_url, timeout, fetch_avatars):
        started = self._source_health_elapsed_now()
        source_error = None
        try:
            results = self._fetch_youtube_statuses_direct(session, rooms, timeout, fetch_avatars)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("LiveRadar direct YouTube source unavailable: %s", exc.__class__.__name__)
            source_error = exc
            results = [self._missing_source_result(room) for room in rooms]
        return results, self._source_health_entry("youtube_direct", started, rooms, results, source_error)

    def _fetch_relayed_platform(self, platform, session, rooms, api_url, timeout, fetch_avatars):
        started = self._source_health_elapsed_now()
        results = self._fetch_aggregator_platform(session, rooms, api_url, timeout, fetch_avatars, platform)
        if platform == "kick":
            results = self._attach_kick_thumbnails(session, results, timeout)
        return results, self._source_health_entry("aggregator", started, rooms, results)

    def _source_health_elapsed_now(self):
        clock = getattr(self, "_source_health_elapsed_clock", time.monotonic)
        return float(clock())

    def _source_health_wall_now(self):
        clock = getattr(self, "_source_health_wall_clock", time.time)
        return float(clock())

    def _source_health_entry(self, source, started, rooms, results, error=None):
        success = sum(
            1
            for result in results or []
            if isinstance(result, dict)
            and result.get("ok", True) is not False
            and isinstance(result.get("status"), dict)
            and not result["status"].get("isError")
        )
        requested = len(rooms)
        return {
            "source": str(source or "unknown"),
            "duration_ms": max(0, int(round((self._source_health_elapsed_now() - started) * 1000))),
            "requested": requested,
            "success": min(requested, success),
            "error": max(0, requested - success),
            "last_error": error.__class__.__name__ if error is not None else "",
        }

    def _write_source_health(self, platforms):
        payload = {
            "updated_at": self._source_health_wall_now(),
            "platforms": platforms,
        }
        try:
            path = self._cache_dir() / "source_health.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                encoding="utf-8",
            )
            temporary.replace(path)
        except Exception as exc:
            logger.warning("Could not write LiveRadar source health: %s", exc.__class__.__name__)
            return
        for platform, entry in platforms.items():
            logger.info(
                "LiveRadar source health platform=%s source=%s duration_ms=%s success=%s error=%s",
                platform,
                entry.get("source"),
                entry.get("duration_ms"),
                entry.get("success"),
                entry.get("error"),
            )

    def _fetch_aggregator_platform(
        self,
        session,
        rooms,
        api_url,
        timeout,
        fetch_avatars,
        platform,
    ):
        all_results = []
        for start in range(0, len(rooms), BATCH_LIMIT):
            if self._status_budget_is_spent():
                break
            chunk = rooms[start : start + BATCH_LIMIT]
            if len(chunk) == 1 or not self._batch_circuit_is_open(platform):
                try:
                    all_results.extend(self._post_status_chunk(session, chunk, api_url, timeout, fetch_avatars))
                    if len(chunk) > 1:
                        self._set_batch_circuit(platform, 0.0)
                    continue
                except TaskCancelled:
                    raise
                except Exception as exc:
                    logger.warning("LiveRadar %s batch fetch failed: %s", platform, type(exc).__name__)
                    # A spent local budget is not evidence that batching is broken.
                    if self._status_budget_is_spent():
                        break
                    if len(chunk) > 1:
                        self._set_batch_circuit(platform, self._batch_clock_now() + BATCH_FAILURE_COOLDOWN_SECONDS)
                    if platform == "douyu" and (len(chunk) == 1 or self._rate_limited(exc)):
                        break
            if platform == "douyu":
                all_results.extend(self._fetch_douyu_small_batches(session, rooms[start:], api_url, timeout, fetch_avatars))
                break
            all_results.extend(self._fetch_statuses_individually(session, chunk, api_url, timeout, fetch_avatars))
        results_by_key = self._results_by_key(all_results)
        return [
            results_by_key.get(self._room_key(room), self._missing_source_result(room))
            for room in rooms
        ]

    @staticmethod
    def _rate_limited(error):
        return getattr(getattr(error, "response", None), "status_code", None) == 429

    def _fetch_douyu_small_batches(self, session, rooms, api_url, timeout, fetch_avatars):
        """Keep polling during a large-batch outage without a request per room."""
        size = max(1, min(BATCH_LIMIT, len(rooms)) // 2)
        results = []
        failures = 0
        for start in range(0, len(rooms), size):
            if self._status_budget_is_spent():
                break
            try:
                chunk = rooms[start : start + size]
                results.extend(self._post_status_chunk(session, chunk, api_url, timeout, fetch_avatars))
                failures = 0
            except TaskCancelled:
                raise
            except Exception as exc:
                failures += 1
                logger.warning("LiveRadar douyu small batch failed: %s", type(exc).__name__)
                if failures >= 2 or self._rate_limited(exc):
                    break
        return results

    def _attach_kick_thumbnails(self, session, results, timeout):
        """Replace live Kick snapshots with the thumbnail Kick itself publishes."""
        updated = []
        for result in results:
            status = result.get("status") if isinstance(result, dict) else None
            if not (isinstance(status, dict) and result.get("ok") and status.get("isLive")):
                updated.append(result)
                continue
            try:
                thumbnail = self._kick_live_thumbnail(session, result.get("id"), timeout)
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar Kick thumbnail lookup failed for %s: %s", result.get("id"), exc.__class__.__name__)
                thumbnail = ""
            updated.append({**result, "status": {**status, "cover": thumbnail}} if thumbnail else result)
        return updated

    def _kick_live_thumbnail(self, session, slug, timeout):
        response = session.get(
            KICK_LIVESTREAM_URL.format(slug=quote(str(slug or "").strip().lower(), safe="")),
            timeout=self._bounded_status_timeout(timeout),
            headers={"User-Agent": COVER_HEADERS["User-Agent"], "Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        thumbnail = data.get("thumbnail") if isinstance(data, dict) else None
        if not isinstance(thumbnail, dict):
            return ""
        widths = []
        for entry in str(thumbnail.get("srcset") or "").split(","):
            parts = entry.split()
            if len(parts) == 2 and parts[1].endswith("w") and parts[1][:-1].isdigit():
                widths.append((int(parts[1][:-1]), parts[0]))
        # The smallest rendition that still covers a large card keeps downloads light.
        wide_enough = sorted(item for item in widths if item[0] >= KICK_THUMBNAIL_MIN_WIDTH)
        return self._http_media_url(wide_enough[0][1] if wide_enough else thumbnail.get("src"))

    def _batch_clock_now(self):
        clock = getattr(self, "_batch_clock", time.monotonic)
        return float(clock())

    def _batch_circuit_is_open(self, platform="aggregator"):
        circuits = getattr(self, "_batch_circuit_until_by_platform", {})
        return float(circuits.get(str(platform or "aggregator"), 0.0) or 0.0) > self._batch_clock_now()

    def _set_batch_circuit(self, platform, until):
        with _BATCH_CIRCUIT_LOCK:
            circuits = dict(getattr(self, "_batch_circuit_until_by_platform", {}))
            circuits[str(platform or "aggregator")] = float(until or 0.0)
            self._batch_circuit_until_by_platform = circuits

    @staticmethod
    def _room_key(room):
        return (
            str(room.get("platform") or "").lower(),
            str(room.get("id") or "").lower(),
        )

    def _results_by_key(self, results):
        keyed = {}
        for result in results or []:
            if not isinstance(result, dict):
                continue
            status = result.get("status") if isinstance(result.get("status"), dict) else {}
            platform = result.get("platform") or status.get("platform")
            room_id = result.get("id") or status.get("id")
            key = self._room_key({"platform": platform, "id": room_id})
            if all(key):
                keyed[key] = result
        return keyed

    def _missing_source_result(self, room):
        return {
            "ok": False,
            "platform": room.get("platform"),
            "id": str(room.get("id") or ""),
            "error": "source_returned_no_result",
            "status": self._default_status(room, is_error=True),
        }

    def _fetch_statuses_individually(self, session, rooms, api_url, timeout, fetch_avatars):
        results = []
        for room in rooms:
            try:
                results.extend(self._post_status_chunk(session, [room], api_url, timeout, fetch_avatars))
            except TaskCancelled:
                raise
            except Exception as room_exc:
                logger.warning("LiveRadar room fetch failed for %s/%s: %s", room["platform"], room["id"], room_exc)
                results.append(
                    {
                        "ok": False,
                        "platform": room["platform"],
                        "id": room["id"],
                        "error": str(room_exc),
                        "status": self._default_status(room, is_error=True),
                    }
                )
        return results

    def _post_status_chunk(self, session, rooms, api_url, timeout, fetch_avatars):
        payload = {
            "rooms": [
                {
                    "platform": room["platform"],
                    "id": room["id"],
                    "fetchAvatar": bool(fetch_avatars),
                }
                for room in rooms
            ]
        }
        response = session.post(
            api_url,
            json=payload,
            timeout=self._bounded_status_timeout(timeout),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        response.raise_for_status()
        data = response.json()
        if isinstance(data.get("results"), list):
            return data["results"]
        if data.get("status"):
            return [data]
        raise RuntimeError("LiveRadar API returned no status results.")

    def _fetch_twitch_statuses_direct(
        self,
        session,
        rooms,
        timeout,
        fetch_avatars,
        client_id,
        client_secret,
    ):
        client_id = str(client_id or "").strip()
        client_secret = str(client_secret or "").strip()
        if not client_id or not client_secret:
            raise RuntimeError("Twitch credentials are not configured.")

        token = self._twitch_app_access_token(
            session,
            timeout=timeout,
            client_id=client_id,
            client_secret=client_secret,
        )
        request_headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "Client-Id": client_id,
        }
        params = [("user_login", str(room.get("id") or "")) for room in rooms]
        response = session.get(
            TWITCH_STREAMS_URL,
            params=params,
            timeout=self._bounded_status_timeout(timeout),
            headers=request_headers,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise RuntimeError("Twitch streams API returned invalid JSON.")
        live_by_login = {
            str(stream.get("user_login") or "").lower(): stream
            for stream in payload["data"]
            if isinstance(stream, dict) and stream.get("user_login")
        }

        users_by_login = {}
        if fetch_avatars:
            logins = sorted({str(room.get("id") or "").lower() for room in rooms} - {""})
            kept_users, kept_is_fresh = self._read_twitch_users(logins)
            users_by_login = kept_users
            if not kept_is_fresh:
                try:
                    users_response = session.get(
                        TWITCH_USERS_URL,
                        params=[("login", str(room.get("id") or "")) for room in rooms],
                        timeout=self._bounded_status_timeout(timeout),
                        headers=request_headers,
                    )
                    users_response.raise_for_status()
                    users_payload = users_response.json()
                    if not isinstance(users_payload, dict) or not isinstance(users_payload.get("data"), list):
                        raise RuntimeError("Twitch users API returned invalid JSON.")
                    users_by_login = {
                        str(user.get("login") or "").lower(): {
                            key: str(user.get(key) or "") for key in ("display_name", "profile_image_url")
                        }
                        for user in users_payload["data"]
                        if isinstance(user, dict) and user.get("login")
                    }
                    self._write_twitch_users(logins, users_by_login)
                except TaskCancelled:
                    raise
                except Exception as exc:
                    logger.warning(
                        "LiveRadar Twitch profile avatars unavailable: %s",
                        exc.__class__.__name__,
                    )

        results = []
        for room in rooms:
            room_id = str(room.get("id") or "")
            stream = live_by_login.get(room_id.lower())
            user = users_by_login.get(room_id.lower(), {})
            status = self._default_status(room)
            status.update(
                {
                    "owner": user.get("display_name") or status["owner"],
                    "avatar": user.get("profile_image_url") or "",
                }
            )
            if stream:
                thumbnail = str(stream.get("thumbnail_url") or "")
                status.update(
                    {
                        "isLive": True,
                        "title": stream.get("title") or "",
                        "owner": stream.get("user_name") or room.get("label") or room_id,
                        "cover": thumbnail.replace("{width}", "640").replace("{height}", "360"),
                        "heatValue": self._safe_int(stream.get("viewer_count"), 0),
                        "startTime": self._iso_timestamp_ms(stream.get("started_at")),
                    }
                )
            results.append(
                {
                    "ok": True,
                    "platform": "twitch",
                    "id": room_id,
                    "status": status,
                    "cache": "TWITCH_HELIX",
                    "error": None,
                }
            )
        return results

    def _twitch_users_path(self):
        return self._cache_dir() / "twitch_users.json"

    def _read_twitch_users(self, logins):
        """The kept names and avatars, and whether they answer for ``logins`` today.

        Kept profiles that are too old, or that were asked for other channels, are still
        returned: they stand in when the profile request fails."""
        try:
            path = self._twitch_users_path()
            if not path.exists():
                return {}, False
            saved = json.loads(path.read_text(encoding="utf-8"))
            users = saved.get("users") if isinstance(saved, dict) else None
            if not isinstance(users, dict):
                return {}, False
            touch_in_use(path)
            users = {str(login): user for login, user in users.items() if isinstance(user, dict)}
            age = self._bilibili_room_map_now() - float(saved.get("fetched_at") or 0)
            fresh = 0 <= age < TWITCH_USERS_TTL_SECONDS and set(logins) <= set(saved.get("logins") or [])
            return users, fresh
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Could not read LiveRadar Twitch profiles: %s", exc.__class__.__name__)
            return {}, False

    def _write_twitch_users(self, logins, users):
        try:
            path = self._twitch_users_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            temporary.write_text(
                json.dumps(
                    {"fetched_at": self._bilibili_room_map_now(), "logins": list(logins), "users": users},
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            temporary.replace(path)
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("Could not write LiveRadar Twitch profiles: %s", exc.__class__.__name__)

    def _twitch_app_access_token(self, session, timeout, client_id, client_secret):
        now = self._batch_clock_now()
        cached = getattr(self, "_twitch_token_cache", None)
        if (
            isinstance(cached, dict)
            and cached.get("client_id") == client_id
            and cached.get("token")
            and float(cached.get("expires_at") or 0) > now
        ):
            return cached["token"]

        response = session.post(
            TWITCH_TOKEN_URL,
            params={
                "client_id": client_id,
                "client_secret": client_secret,
                "grant_type": "client_credentials",
            },
            timeout=self._bounded_status_timeout(timeout),
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
        token = str(payload.get("access_token") or "") if isinstance(payload, dict) else ""
        if not token:
            raise RuntimeError("Twitch token endpoint returned no access token.")
        expires_in = self._safe_int(payload.get("expires_in"), 0)
        self._twitch_token_cache = {
            "client_id": client_id,
            "token": token,
            "expires_at": now + max(60, expires_in - 60),
        }
        return token

    @staticmethod
    def _iso_timestamp_ms(value):
        value = str(value or "").strip()
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return int(parsed.timestamp() * 1000)
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _needs_bilibili_direct_fallback(room, result):
        if str(room.get("platform") or "").lower() != "bilibili":
            return False
        if not isinstance(result, dict) or not result:
            return True
        status = result.get("status") if isinstance(result.get("status"), dict) else {}
        return result.get("ok") is False or bool(status.get("isError")) or not status

    def _fetch_bilibili_statuses_direct(self, session, rooms, timeout, fetch_avatars):
        mapping = self._read_bilibili_room_map()
        mapping_rooms = mapping.setdefault("rooms", {})
        mapping_now = self._bilibili_room_map_now()
        mapping_changed = False
        room_info_by_id = {}
        asked_now = set()
        missing_room_ids = set()
        uids = []
        for room in rooms:
            room_id = str(room.get("id") or "")
            cached_entry = mapping_rooms.get(room_id)
            if self._bilibili_room_map_entry_is_fresh(cached_entry, mapping_now, room_id):
                if cached_entry.get("missing"):
                    missing_room_ids.add(room_id)
                    continue
                cached_info = cached_entry.get("room_info")
                if isinstance(cached_info, dict) and cached_info.get("uid"):
                    room_info_by_id[room_id] = cached_info
                    uids.append(str(cached_info["uid"]))
                    continue
            try:
                payload = self._bilibili_get_json(
                    session,
                    BILIBILI_ROOM_INFO_URL,
                    timeout,
                    params={"room_id": room_id},
                )
                data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                if not data:
                    missing_room_ids.add(room_id)
                    mapping_rooms[room_id] = {
                        "missing": True,
                        "updated_at": mapping_now,
                    }
                    mapping_changed = True
                    continue
                cached_info = self._bilibili_room_info_for_cache(data)
                room_info_by_id[room_id] = cached_info
                asked_now.add(room_id)
                uid = str(cached_info.get("uid") or "")
                mapping_rooms[room_id] = {
                    "missing": False,
                    "updated_at": mapping_now,
                    "uid": uid,
                    "room_info": cached_info,
                    **self._bilibili_cached_profile(cached_entry, uid),
                }
                mapping_changed = True
                if uid:
                    uids.append(uid)
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning(
                    "LiveRadar direct Bilibili room info failed for %s: %s",
                    room_id,
                    exc.__class__.__name__,
                )

        status_by_uid = {}
        unique_uids = list(dict.fromkeys(uids))
        for start in range(0, len(unique_uids), BILIBILI_DIRECT_BATCH_LIMIT):
            chunk = unique_uids[start : start + BILIBILI_DIRECT_BATCH_LIMIT]
            try:
                payload = self._bilibili_get_json(
                    session,
                    BILIBILI_UID_STATUS_URL,
                    timeout,
                    params=[("uids[]", uid) for uid in chunk],
                )
                data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                status_by_uid.update({str(uid): status for uid, status in data.items() if isinstance(status, dict)})
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar direct Bilibili UID status failed: %s", exc)

        results = []
        for room in rooms:
            room_id = str(room.get("id") or "")
            room_info = room_info_by_id.get(room_id)
            if not room_info:
                results.append(
                    {
                        "ok": False,
                        "platform": "bilibili",
                        "id": room_id,
                        "error": (
                            "bilibili_room_not_found"
                            if room_id in missing_room_ids
                            else "bilibili_direct_room_info_failed"
                        ),
                        "status": self._default_status(room, is_error=True),
                    }
                )
                continue
            uid = str(room_info.get("uid") or "")
            uid_status = status_by_uid.get(uid)
            entry = mapping_rooms.get(room_id)
            if not isinstance(uid_status, dict) and room_id not in asked_now:
                # The room map is days old: it names the streamer but cannot say who is live.
                profile = self._bilibili_cached_profile(entry, uid)
                status = self._default_status(room, is_error=True)
                results.append(
                    {
                        "ok": False,
                        "platform": "bilibili",
                        "id": room_id,
                        "error": "bilibili_direct_status_failed",
                        "status": {
                            **status,
                            "owner": profile.get("uname") or status["owner"],
                            "avatar": (profile.get("face") or "") if fetch_avatars else "",
                        },
                    }
                )
                continue
            if self._remember_bilibili_profile(entry, uid_status):
                mapping_changed = True
            status = self._bilibili_status_from_payload(
                room,
                room_info,
                uid_status,
                fetch_avatars,
                self._bilibili_cached_profile(entry, uid),
            )
            results.append(
                {
                    "ok": True,
                    "platform": "bilibili",
                    "id": room_id,
                    "status": status,
                    "cache": "BILIBILI_DIRECT",
                    "error": None,
                }
            )

        if mapping_changed:
            self._write_bilibili_room_map(mapping)
        return results

    def _fetch_douyin_statuses_direct(self, session, rooms, timeout, fetch_avatars):
        cookie = self._douyin_cookie(session, timeout)
        renewed = False
        results = []
        for room in rooms:
            room_id = str(room.get("id") or "")
            try:
                payload = self._douyin_enter(session, room_id, cookie, timeout)
                if payload is None and not renewed:
                    # An empty reply means the cookie was refused; take a fresh one once.
                    cookie, renewed = self._douyin_cookie(session, timeout, renew=True), True
                    payload = self._douyin_enter(session, room_id, cookie, timeout)
                if payload is None:
                    raise RuntimeError("Douyin room API returned an empty reply.")
                status = self._douyin_status_from_payload(room, payload, fetch_avatars)
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar direct Douyin room failed for %s: %s", room_id, exc.__class__.__name__)
                results.append(
                    {
                        "ok": False,
                        "platform": "douyin",
                        "id": room_id,
                        "error": "douyin_direct_room_failed",
                        "status": self._default_status(room, is_error=True),
                    }
                )
                continue
            if status is None:
                results.append(
                    {
                        "ok": False,
                        "platform": "douyin",
                        "id": room_id,
                        "error": "douyin_room_not_found",
                        "status": self._default_status(room, is_error=True),
                    }
                )
                continue
            results.append(
                {
                    "ok": True,
                    "platform": "douyin",
                    "id": room_id,
                    "status": status,
                    "cache": "DOUYIN_DIRECT",
                    "error": None,
                }
            )
        return results

    def _fetch_youtube_statuses_direct(self, session, rooms, timeout, fetch_avatars):
        results = []
        for room in rooms:
            room_id = str(room.get("id") or "")
            try:
                page = self._youtube_live_page(session, room_id, timeout)
                status = self._youtube_status_from_page(room, page, fetch_avatars)
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar direct YouTube channel failed for %s: %s", room_id, exc.__class__.__name__)
                results.append(
                    {
                        "ok": False,
                        "platform": "youtube",
                        "id": room_id,
                        "error": "youtube_direct_channel_failed",
                        "status": self._default_status(room, is_error=True),
                    }
                )
                continue
            if status is None:
                results.append(
                    {
                        "ok": False,
                        "platform": "youtube",
                        "id": room_id,
                        "error": "youtube_channel_not_found",
                        "status": self._default_status(room, is_error=True),
                    }
                )
                continue
            results.append(
                {"ok": True, "platform": "youtube", "id": room_id, "status": status, "cache": "YOUTUBE_DIRECT",
                 "error": None}
            )
        return results

    def _youtube_live_page(self, session, room_id, timeout):
        """The channel's /live page: the live stream's watch page, or the channel's own when offline."""
        if YOUTUBE_CHANNEL_ID.fullmatch(room_id):
            path = f"channel/{room_id}"
        elif YOUTUBE_HANDLE.fullmatch(room_id):
            path = room_id if room_id.startswith("@") else f"@{room_id}"
        else:
            raise ValueError("not a YouTube channel id or handle")
        response = session.get(
            YOUTUBE_LIVE_URL.format(path=path),
            timeout=self._bounded_status_timeout(timeout),
            headers=YOUTUBE_HEADERS,
        )
        response.raise_for_status()
        if len(response.content) > YOUTUBE_PAGE_MAX_BYTES:
            raise RuntimeError("YouTube page too large")
        return response.content.decode("utf-8", "replace")

    @staticmethod
    def _youtube_player_response(page):
        """The page's ytInitialPlayerResponse, or {} (an offline channel's page has none)."""
        start = page.find("ytInitialPlayerResponse = {")
        if start < 0:
            return {}
        try:
            value, _end = json.JSONDecoder().raw_decode(page, start + len("ytInitialPlayerResponse = "))
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def _youtube_status_from_page(self, room, page, fetch_avatars):
        """The card status from a channel's /live page, or None when it names no channel."""
        room_id = str(room.get("id") or "")
        details = self._youtube_player_response(page).get("videoDetails")
        details = details if isinstance(details, dict) else {}
        same_channel = not YOUTUBE_CHANNEL_ID.fullmatch(room_id) or details.get("channelId") == room_id
        live = details.get("isLive") is True and same_channel
        video_id = str(details.get("videoId") or "")

        def meta(name):
            match = re.search(rf'<meta property="og:{name}" content="([^"]*)"', page)
            return unescape(match.group(1)) if match else ""

        if live:
            owner = str(details.get("author") or "")
            avatar = re.search(r'"videoOwnerRenderer":\{"thumbnail":\{"thumbnails":\[\{"url":"([^"]+)"', page)
            # The owner's avatar comes 48 px; the same image 176 px is a size the card can shrink.
            avatar = avatar.group(1).replace("=s48-", "=s176-") if avatar else ""
            viewers = re.search(r'"originalViewCount":"(\d+)"', page)
            started = YOUTUBE_STARTED.search(page)
        elif details:
            # Another channel's stream: not this one's, and its tags name that stream, not this channel.
            owner, avatar, viewers, started = "", "", None, None
        else:
            owner, avatar, viewers, started = meta("title"), meta("image"), None, None
        if not live and not owner and not details:
            return None
        start_ms = None
        if started:
            seconds = int(started.group(1)) * YOUTUBE_STARTED_UNITS[started.group(2)]
            start_ms = int((time.time() - seconds) * 1000)
        return {
            "isLive": live,
            "isReplay": False,
            "title": str(details.get("title") or "") if live else "",
            "owner": owner or room.get("label") or room_id,
            "cover": YOUTUBE_LIVE_FRAME_URL.format(video=video_id) if live and YOUTUBE_VIDEO_ID.fullmatch(video_id) else "",
            "avatar": avatar if fetch_avatars else "",
            "heatValue": int(viewers.group(1)) if viewers else 0,
            "isError": False,
            # The page says when the stream started only as "N minutes/hours ago" (older: a date).
            "startTime": start_ms,
            "platform": "youtube",
            "id": room_id,
        }

    def _douyin_cookie_path(self):
        return self._cache_dir() / "douyin_cookie.json"

    def _douyin_cookie(self, session, timeout, renew=False):
        now = self._bilibili_room_map_now()
        path = self._douyin_cookie_path()
        if not renew:
            try:
                saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                if (
                    isinstance(saved, dict)
                    and saved.get("ttwid")
                    and 0 <= now - float(saved.get("fetched_at") or 0) < DOUYIN_COOKIE_TTL_SECONDS
                ):
                    return str(saved["ttwid"])
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("Could not read LiveRadar Douyin cookie: %s", exc.__class__.__name__)
        with session.get(
            DOUYIN_HOME_URL,
            timeout=self._bounded_status_timeout(timeout),
            headers={"User-Agent": COVER_HEADERS["User-Agent"]},
            stream=True,
        ) as response:
            response.raise_for_status()
            ttwid = response.cookies.get("ttwid")
        if not ttwid:
            raise RuntimeError("Douyin set no ttwid cookie.")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            temporary.write_text(json.dumps({"ttwid": ttwid, "fetched_at": now}), encoding="utf-8")
            temporary.replace(path)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("Could not write LiveRadar Douyin cookie: %s", exc.__class__.__name__)
        return ttwid

    def _douyin_room_request(self, session, room_id, cookie, timeout):
        """Retry a stalled header once within this room's original time allowance."""
        context = current_task_context()
        deadline = self._status_refresh_now() + self._bounded_status_timeout(timeout)

        def remaining():
            seconds = deadline - self._status_refresh_now()
            if context is not None:
                context.raise_if_cancelled()
                seconds = min(seconds, context.remaining_seconds())
            if seconds <= 0:
                raise TimeoutError("LiveRadar room allowance exhausted.")
            return seconds

        retried = False

        def request(limit):
            def check_retry(delay):
                nonlocal retried
                left = remaining()
                allowance = sum(limit) if isinstance(limit, tuple) else limit
                if retried or delay + allowance > left:
                    raise TimeoutError("LiveRadar room retry exceeds its allowance.")
                retried = True

            with DeadlineRetry.guard_retries(check_retry):
                response = session.get(
                    DOUYIN_ENTER_URL,
                    params={**DOUYIN_ENTER_PARAMS, "web_rid": room_id},
                    timeout=limit,
                    headers=DOUYIN_API_HEADERS,
                    cookies={"ttwid": cookie},
                )
            remaining()
            return response

        budget = remaining()
        # Leave short requests alone. With 12s or more, spend at most 3s
        # connecting and 6s reading each time, reserving half for a second try.
        if budget < 12:
            return request(budget)
        window = min(9.0, budget / 2)
        try:
            return request((window / 3, 2 * window / 3))
        except (requests.ConnectionError, requests.ReadTimeout) as exc:
            # The shared adapter wraps a pre-header timeout in MaxRetryError.
            # A partial body, generic connection failure or refusal stays final.
            cause = exc.args[0] if exc.args else None
            if not (isinstance(exc, requests.ReadTimeout)
                    or (isinstance(cause, MaxRetryError) and isinstance(cause.reason, ReadTimeoutError))):
                raise
            window = min(9.0, remaining())
            if retried or window < 3:
                raise
            retried = True
            logger.info("LiveRadar Douyin room timed out before headers, retrying once")
            return request((window / 3, 2 * window / 3))

    def _douyin_enter(self, session, room_id, cookie, timeout):
        """The room API's JSON for ``room_id``, or None when it replies with nothing."""
        response = self._douyin_room_request(session, room_id, cookie, timeout)
        response.raise_for_status()
        if not response.content:
            return None
        payload = json.loads(response.content.decode("utf-8"))
        if not isinstance(payload, dict):
            raise RuntimeError("Douyin room API returned invalid JSON.")
        if payload.get("status_code") not in (0, "0", None):
            raise RuntimeError(f"Douyin room API returned status {payload.get('status_code')}")
        return payload

    def _douyin_status_from_payload(self, room, payload, fetch_avatars):
        """The card status from a room API reply, or None when it names no room."""
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        rooms = data.get("data") if isinstance(data.get("data"), list) else []
        info = rooms[0] if rooms and isinstance(rooms[0], dict) else {}
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        user = user or (info.get("owner") if isinstance(info.get("owner"), dict) else {})
        if not info and not user:
            return None

        def first_url(value):
            urls = value.get("url_list") if isinstance(value, dict) else None
            return str(urls[0]) if isinstance(urls, list) and urls and urls[0] else ""

        live = self._safe_int(info.get("status"), 0) == DOUYIN_LIVE_STATUS
        viewers = info.get("room_view_stats") if isinstance(info.get("room_view_stats"), dict) else {}
        return {
            "isLive": live,
            "isReplay": False,
            "title": info.get("title") or "",
            "owner": user.get("nickname") or room.get("label") or room.get("id") or "",
            "cover": first_url(info.get("cover")),
            "avatar": first_url(user.get("avatar_thumb")) if fetch_avatars else "",
            "heatValue": (
                self._safe_int(viewers.get("display_value"), self._safe_int(info.get("user_count_str"), 0))
                if live
                else 0
            ),
            "isError": False,
            # The room API carries no start time.
            "startTime": None,
            "platform": "douyin",
            "id": str(room.get("id") or ""),
        }

    def _bilibili_room_map_now(self):
        clock = getattr(self, "_bilibili_room_map_clock", time.time)
        return float(clock())

    def _bilibili_room_map_path(self):
        return self._cache_dir() / "bilibili_room_map.json"

    def _read_bilibili_room_map(self):
        try:
            path = self._bilibili_room_map_path()
            payload = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if isinstance(payload, dict) and isinstance(payload.get("rooms"), dict):
                touch_in_use(path)
                return payload
        except Exception as exc:
            logger.warning("Could not read LiveRadar Bilibili room map: %s", exc.__class__.__name__)
        return {"version": 1, "rooms": {}}

    def _write_bilibili_room_map(self, payload):
        try:
            path = self._bilibili_room_map_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                encoding="utf-8",
            )
            temporary.replace(path)
        except Exception as exc:
            logger.warning("Could not write LiveRadar Bilibili room map: %s", exc.__class__.__name__)

    @staticmethod
    def _bilibili_room_map_spread(room_id):
        digest = hashlib.sha256(str(room_id).encode("utf-8")).digest()
        return int.from_bytes(digest[:4], "big") % BILIBILI_ROOM_MAP_SPREAD_SECONDS

    @staticmethod
    def _bilibili_room_map_entry_is_fresh(entry, now, room_id=None):
        if not isinstance(entry, dict):
            return False
        try:
            age = max(0.0, float(now) - float(entry.get("updated_at") or 0.0))
        except (TypeError, ValueError):
            return False
        ttl = (
            BILIBILI_ROOM_MAP_NEGATIVE_TTL_SECONDS
            if entry.get("missing")
            else BILIBILI_ROOM_MAP_TTL_SECONDS
            + (LiveRadar._bilibili_room_map_spread(room_id) if room_id else 0)
        )
        return age < ttl

    @staticmethod
    def _bilibili_room_info_for_cache(data):
        safe_keys = (
            "uid",
            "room_id",
            "short_id",
            "live_status",
            "title",
            "online",
            "keyframe",
            "user_cover",
            "live_time",
        )
        return {key: data.get(key) for key in safe_keys if data.get(key) not in (None, "")}

    # The last successful UID status name and avatar outlive a failed batch
    # call, so an intermittent outage does not redraw streamers as room IDs.
    @staticmethod
    def _bilibili_cached_profile(entry, uid):
        if not isinstance(entry, dict) or not uid or str(entry.get("uid") or "") != uid:
            return {}
        return {
            key: entry[key]
            for key in BILIBILI_PROFILE_KEYS
            if isinstance(entry.get(key), str) and entry[key]
        }

    @staticmethod
    def _remember_bilibili_profile(entry, uid_status):
        if not isinstance(entry, dict) or not isinstance(uid_status, dict):
            return False
        changed = False
        for key in BILIBILI_PROFILE_KEYS:
            value = str(uid_status.get(key) or "").strip()
            if value and entry.get(key) != value:
                entry[key] = value
                changed = True
        return changed

    def _bilibili_get_json(self, session, url, timeout, params=None):
        response = session.get(
            url,
            params=params,
            timeout=self._bounded_status_timeout(timeout),
            headers=BILIBILI_API_HEADERS,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise RuntimeError("Bilibili API returned invalid JSON.")
        if payload.get("code") not in (0, "0"):
            raise RuntimeError(f"Bilibili API returned code {payload.get('code')}: {payload.get('message') or payload.get('msg')}")
        return payload

    def _status_refresh_now(self):
        clock = getattr(self, "_status_refresh_clock", time.monotonic)
        return float(clock())

    def _bounded_status_timeout(self, requested_timeout):
        deadline = getattr(self, "_status_refresh_deadline", None)
        requested = max(0.1, float(requested_timeout))
        if deadline is None:
            return requested_timeout
        remaining = float(deadline) - self._status_refresh_now()
        if remaining <= 0:
            raise TimeoutError("LiveRadar status refresh budget exhausted.")
        return min(requested, remaining)

    def _status_budget_is_spent(self):
        deadline = getattr(self, "_status_refresh_deadline", None)
        return deadline is not None and float(deadline) - self._status_refresh_now() <= 0

    def _bilibili_status_from_payload(self, room, room_info, uid_status, fetch_avatars, cached_profile=None):
        uid_status = uid_status if isinstance(uid_status, dict) else {}
        cached_profile = cached_profile if isinstance(cached_profile, dict) else {}
        live_status = self._safe_int(uid_status.get("live_status", room_info.get("live_status")), 0)
        cover = (
            uid_status.get("keyframe")
            or uid_status.get("cover_from_user")
            or room_info.get("keyframe")
            or room_info.get("user_cover")
            or ""
        )
        return {
            "isLive": live_status == 1,
            "isReplay": live_status == 2,
            "title": uid_status.get("title") or room_info.get("title") or "",
            "owner": (
                uid_status.get("uname")
                or cached_profile.get("uname")
                or room.get("label")
                or room.get("id")
                or ""
            ),
            "cover": cover,
            "avatar": (uid_status.get("face") or cached_profile.get("face") or "") if fetch_avatars else "",
            "heatValue": self._safe_int(uid_status.get("online", room_info.get("online")), 0),
            "isError": False,
            "startTime": self._bilibili_start_time(uid_status.get("live_time") or room_info.get("live_time")),
            "platform": "bilibili",
            "id": str(room.get("id") or ""),
        }

    @staticmethod
    def _bilibili_start_time(value):
        if value in (None, "", 0, "0", "0000-00-00 00:00:00"):
            return None
        try:
            return int(float(value)) * 1000
        except (TypeError, ValueError):
            return None

    def _merge_results(self, rooms, results):
        cards = []
        for index, room in enumerate(rooms):
            result = results[index] if index < len(results) and isinstance(results[index], dict) else {}
            status = result.get("status") if isinstance(result.get("status"), dict) else {}
            if not result.get("ok", True):
                status = {**self._default_status(room, is_error=True), **status}
            else:
                status = {**self._default_status(room), **status}

            status["platform"] = str(status.get("platform") or room["platform"]).lower()
            status["id"] = str(status.get("id") or room["id"])
            owner = self._clean_text(status.get("owner") or room.get("label") or room["id"])
            title = self._clean_text(status.get("title") or "")

            card = {
                "platform": room["platform"],
                "id": room["id"],
                "label": self._clean_text(room.get("label") or owner or room["id"]),
                "is_fav": bool(room.get("isFav")),
                "owner": owner or self._clean_text(room.get("label") or room["id"]),
                "title": title,
                "heat": self._safe_int(status.get("heatValue"), 0),
                "start_time": status.get("startTime"),
                "cover": status.get("cover") or "",
                "avatar": self._http_media_url(status.get("avatar")),
                "is_error": bool(status.get("isError")),
                "status": self._status_kind(status),
                "favorite_rank": self._favorite_priority(room["platform"], room["id"]),
                "raw": status,
            }
            cards.append(card)
        return cards

    @render_font_scope()
    def _render_dashboard(self, cards, dimensions, theme, generated_at, from_cache, warning, layout=None):
        width, height = dimensions
        image = Image.new("RGB", dimensions, theme["bg"])
        draw = ImageDraw.Draw(image)
        layout = layout or {}

        margin = max(14, int(width * 0.02))
        title_font = self._font(max(30, int(height * 0.073)), "bold")
        sub_font = self._font(max(12, int(height * 0.031)), "bold")
        stat_font = self._font(max(14, int(height * 0.035)), "bold")
        small_font = self._font(max(11, int(height * 0.026)), "bold")

        live_cards = self._sort_cards([card for card in cards if card["status"] == "live"])
        replay_cards = self._sort_cards([card for card in cards if card["status"] == "replay"])
        offline_cards = self._sort_cards([card for card in cards if card["status"] == "offline"])
        error_cards = self._sort_cards([card for card in cards if card["status"] == "error"])
        if theme.get("comic"):
            backdrop = self._paint_live_backdrop(image, len(live_cards), theme)
            if backdrop is not None:
                theme = {**theme, "backdrop": backdrop}
        # The bare page, before the masthead: stage light falls only where it still shows.
        bare_page = image.copy() if live_cards else None

        logo_size, logo_y = self._title_logo_layout(height)
        # The name leads the masthead and the radar mark follows it.
        title_x = margin
        wordmark_box = self._paste_title_wordmark(image, title_x + TITLE_WORDMARK_OFFSET_X, 8, TITLE_WORDMARK_SIZE, theme)
        if wordmark_box is None:
            draw.text((title_x, 13), "LiveRadar", fill=theme["ink"], font=title_font)
            draw.text((title_x + 3, 51), "STREAM CARD WALL", fill=theme["muted"], font=sub_font)
            name_right = max(title_x + draw.textlength("LiveRadar", font=title_font),
                             title_x + 3 + draw.textlength("STREAM CARD WALL", font=sub_font))
        else:
            name_right = wordmark_box[2]
        logo_x = int(name_right) + 8
        logo_shown = self._paste_title_logo(image, logo_x, logo_y, logo_size, theme)
        status_left = self._draw_status_totals(
            draw,
            width - margin,
            16,
            [
                ("LIVE", len(live_cards), "live"),
                ("REPLAY", len(replay_cards), "replay"),
                ("OFF", len(offline_cards), "offline"),
            ],
            stat_font,
            theme,
        )
        header_rule_y = max(73, logo_y + logo_size + 6)
        if theme.get("comic") and live_cards:
            # The page's one line of voice, pointing up at the LIVE counter.
            comic = comic_art.roles(theme)
            comic_art.speech_bubble(draw, width - margin, 49, comic_art.BUBBLE_TEXT, self._font(10, "bold"),
                                    status_left + 26, ink=comic["ink"], fill=comic["bubble"], shadow=comic["shadow"])
        title_right = logo_x + logo_size if logo_shown else name_right
        art_left_bound = int(title_right) + 10
        art_right_bound = int(status_left) - 4
        art_bottom_bound = header_rule_y + 1
        art_top_bound = art_bottom_bound - HEADER_ART_SIZE[1]
        art_available_w = max(0, art_right_bound - art_left_bound)
        art_available_h = max(0, art_bottom_bound - art_top_bound)
        art_w = min(HEADER_ART_SIZE[0], art_available_w)
        art_h = min(HEADER_ART_SIZE[1], art_available_h)
        art_x = art_left_bound + max(0, int((art_available_w - art_w) / 2))
        art_y = art_top_bound + max(0, int((art_available_h - art_h) / 2))

        max_live = max(1, min(3, int(layout.get("max_live_cards") or 3)))
        max_offline = max(1, min(5, int(layout.get("max_offline_cards") or 3)))
        show_snapshots = bool(layout.get("show_snapshots", True))
        snapshot_cache_seconds = max(30, int(layout.get("snapshot_cache_seconds") or 90))
        avatar_cache_seconds = max(300, int(layout.get("avatar_cache_seconds") or AVATAR_CACHE_SECONDS))

        live_limit = min(max_live, max(1, len(live_cards))) if live_cards else 0
        top_label_y = header_rule_y + 11
        top_y = header_rule_y + 35
        top_h = 196 if show_snapshots else 158
        live_visible = live_cards[:live_limit]
        live_gap = max(8, int(width * 0.012))
        card_w = int((width - 2 * margin - live_gap * (len(live_visible) - 1)) / len(live_visible)) if live_visible else 0
        live_boxes = [(margin + i * (card_w + live_gap), top_y, margin + i * (card_w + live_gap) + card_w, top_y + top_h)
                      for i in range(len(live_visible))]
        # With streams live, the masthead's free span holds a spotlight per LIVE NOW card.
        lamps = stage_lights.plan(
            (art_left_bound, art_right_bound),
            [(box, self._brand_line(card, theme["line"]), card.get("heat")) for box, card in zip(live_boxes, live_visible)],
            theme,
            stage_lights.slot_index(generated_at),
        )
        if lamps:
            try:
                stage_lights.hang(image, lamps, theme, stage_lights.untouched(image, bare_page))
            except Exception as exc:
                logger.warning("LiveRadar stage lights unavailable: %s", exc)
                lamps = []
        else:
            self._draw_header_art(
                image,
                (art_x, art_y, art_x + art_w, art_y + art_h),
            )
        draw.line((margin, header_rule_y, width - margin, header_rule_y), fill=theme["line"], width=2)
        bottom_y = top_y + (208 if show_snapshots else 184)
        footer_y = height - 27
        col_gap = max(12, int(width * 0.018))
        queued_live_cards = live_cards[live_limit:]
        bottom_h = footer_y - bottom_y - 8
        row_w = width - 2 * margin - col_gap
        landscape_wall = bool(queued_live_cards) and width > height
        show_replays = bool(replay_cards)
        if landscape_wall:
            wall_count = min(len(queued_live_cards), LIVE_QUEUE_MAX_ITEMS)
            wall_rows = min(2, max(1, int((bottom_h - 24) // LIVE_QUEUE_MIN_TILE_H)))
            live_w = self._live_wall_width(row_w, LIVE_WALL_OFFLINE_MIN_W, wall_count, wall_rows)
            if show_replays:
                # Replays only fill quiet hours: they need room for a slim OFFLINE and their
                # own wall, and get it only while LIVE TOO still shows every live stream.
                replay_right = OFFLINE_SLIM_MIN_W + col_gap + REPLAY_SECTION_MIN_W
                replay_live_w = self._live_wall_width(row_w, replay_right, wall_count, wall_rows)
                shown = self._live_queue_visible_count(
                    (margin, bottom_y, replay_live_w, bottom_h), len(queued_live_cards), LIVE_QUEUE_MAX_ITEMS
                )
                show_replays = shown >= len(queued_live_cards)
                if show_replays:
                    live_w = replay_live_w
            offline_w = row_w - live_w
        else:
            live_w = offline_w = int(row_w / 2)
        live_queue_box = (margin, bottom_y, live_w, bottom_h)
        offline_box = (margin + live_w + col_gap, bottom_y, offline_w, bottom_h)
        replay_box = None
        if show_replays and offline_w >= OFFLINE_SLIM_MIN_W + col_gap + REPLAY_SECTION_MIN_W:
            replay_w = max(REPLAY_SECTION_MIN_W, int((offline_w - col_gap) * REPLAY_SECTION_SHARE))
            replay_w = min(replay_w, offline_w - col_gap - OFFLINE_SLIM_MIN_W)
            offline_list_w = offline_w - col_gap - replay_w
            replay_box = (offline_box[0] + offline_list_w + col_gap, bottom_y, replay_w, bottom_h)
            offline_box = (offline_box[0], bottom_y, offline_list_w, bottom_h)
        live_queue_max = LIVE_QUEUE_MAX_ITEMS

        if live_cards:
            self._draw_section_title(image, draw, margin, top_label_y, "LIVE NOW", len(live_cards), theme, sub_font)
            if theme.get("comic"):
                stops = [(margin + i * (card_w + live_gap) + card_w / 2, self._brand_line(card, (150, 150, 150)))
                         for i, card in enumerate(live_visible)]
                comic_art.halftone_band(image, (0, top_y - 6, width, top_y + top_h + 12), stops, theme["bg"])
            for i, card in enumerate(live_visible):
                x = margin + i * (card_w + live_gap)
                self._draw_card(
                    image,
                    draw,
                    (x, top_y, card_w, top_h),
                    card,
                    theme,
                    large=True,
                    show_snapshot=show_snapshots,
                    snapshot_cache_seconds=snapshot_cache_seconds,
                    avatar_cache_seconds=avatar_cache_seconds,
                )
                if theme.get("comic"):
                    shadow = comic_art.card_shadow(theme, self._brand_line(card, theme["line"]))
                    comic_art.ink_shadow(image, (x, top_y, x + card_w, top_y + top_h), 8, shadow)
                if i < len(lamps):
                    stage_lights.pool(image, lamps[i], theme)
        else:
            self._draw_quiet_panel(draw, (margin, top_y, width - 2 * margin, top_h), len(cards), theme)

        if queued_live_cards:
            self._draw_live_queue_section(
                image,
                draw,
                live_queue_box,
                "LIVE TOO",
                queued_live_cards,
                theme,
                max_items=live_queue_max,
                avatar_cache_seconds=avatar_cache_seconds,
                show_snapshot=show_snapshots,
                snapshot_cache_seconds=snapshot_cache_seconds,
                live_total=len(live_cards),
            )
        else:
            self._draw_snapshot_mini_section(
                image,
                draw,
                live_queue_box,
                "SNAPSHOT MINI",
                self._snapshot_mini_candidates(
                    (offline_cards + error_cards) if replay_box else (replay_cards + offline_cards + error_cards),
                    live_cards[:live_limit],
                    max_items=4,
                ),
                theme,
                max_items=4,
                snapshot_cache_seconds=snapshot_cache_seconds,
                avatar_cache_seconds=avatar_cache_seconds,
                caption="quiet slots",
                live_count=len(live_cards),
            )
        if replay_box:
            self._draw_live_queue_section(
                image,
                draw,
                replay_box,
                "REPLAY",
                replay_cards,
                theme,
                max_items=LIVE_QUEUE_MAX_ITEMS,
                avatar_cache_seconds=avatar_cache_seconds,
                show_snapshot=show_snapshots,
                snapshot_cache_seconds=snapshot_cache_seconds,
                replay=True,
            )
        if replay_box or (landscape_wall and offline_w < OFFLINE_CARDS_MIN_W):
            self._draw_offline_list_section(
                image,
                draw,
                offline_box,
                "OFFLINE",
                offline_cards + error_cards,
                theme,
                max_items=max_offline,
                avatar_cache_seconds=avatar_cache_seconds,
            )
        else:
            self._draw_compact_section(
                image,
                draw,
                offline_box,
                "OFFLINE",
                offline_cards + error_cards,
                theme,
                max_items=max_offline,
                show_snapshot=False,
                snapshot_cache_seconds=snapshot_cache_seconds,
                avatar_cache_seconds=avatar_cache_seconds,
            )

        observed_at = layout.get("observed_at", generated_at)
        fmt = "%m/%d %H:%M" if warning == "STALE CACHE" else "%H:%M"
        footer_parts = [observed_at.astimezone().strftime(fmt) if observed_at else "--:--"]
        if from_cache and not warning:
            footer_parts.append("cache")
        if warning:
            footer_parts.append(warning.lower())
        footer = " / ".join(footer_parts)
        draw.line((margin, footer_y - 5, width - margin, footer_y - 5), fill=theme["line"], width=1)
        if theme.get("comic"):
            footer_box = draw.textbbox((margin, footer_y), "FOR LEARNING & RESEARCH ONLY", font=small_font)
            comic_art.highlighter(draw, footer_box[0], footer_box[2], footer_box[3], comic_art.roles(theme)["marker"])
        draw.text((margin, footer_y), "FOR LEARNING & RESEARCH ONLY", fill=theme["muted"], font=small_font)
        self._draw_text_right(draw, footer, width - margin, footer_y, small_font, theme["muted"])
        notice = draw.textbbox((margin, footer_y), "FOR LEARNING & RESEARCH ONLY", font=small_font)
        clock_left = width - margin - draw.textlength(footer, font=small_font)
        self._draw_footer_platforms(image, notice[2], clock_left, (notice[1] + notice[3]) / 2, theme)
        return image

    @staticmethod
    @lru_cache(maxsize=16)
    def _load_platform_logo_asset(platform_key):
        path = PLATFORM_LOGO_FILES.get(platform_key)
        if not path or not os.path.isfile(path):
            return None
        try:
            with Image.open(path) as source:
                return source.convert("RGBA").copy()
        except OSError as exc:
            logger.warning("LiveRadar platform logo unavailable for %s: %s", platform_key, exc)
            return None

    def _draw_footer_platforms(self, image, left, right, middle, theme):
        """The platforms LiveRadar follows, by their official logos, centred between the footer's notice
        and its clock: each in its own colours, a part too close to the page in the page's ink (a black
        wordmark by night); smaller when they would not fit."""
        logos = []
        for platform in FOOTER_PLATFORMS:
            logo = self._load_platform_logo_asset(platform)
            if logo is not None:
                scale = FOOTER_LOGO_HEIGHT / logo.height
                logos.append(logo.resize((max(1, round(logo.width * scale)), FOOTER_LOGO_HEIGHT), Image.Resampling.LANCZOS))
        if not logos:
            return
        room = right - left - 2 * FOOTER_LOGO_GAP[0]
        total = sum(logo.width for logo in logos)
        gap = min(FOOTER_LOGO_GAP[1], (room - total) / (len(logos) + 1))
        if gap < FOOTER_LOGO_GAP[0]:
            shrink = max(0.4, (room - FOOTER_LOGO_GAP[0] * (len(logos) + 1)) / total)
            logos = [logo.resize((max(1, round(logo.width * shrink)), max(1, round(logo.height * shrink))),
                                 Image.Resampling.LANCZOS) for logo in logos]
            total, gap = sum(logo.width for logo in logos), FOOTER_LOGO_GAP[0]
        x = left + FOOTER_LOGO_GAP[0] + (room - total - gap * (len(logos) - 1)) / 2
        for logo in logos:
            logo = readable_on(logo, theme["bg"], theme["ink"])
            image.paste(logo, (round(x), round(middle - logo.height / 2)), logo)
            x += logo.width + gap

    @render_font_scope()
    def _render_failure_dashboard(self, dimensions, theme, generated_at, exc):
        width, height = dimensions
        image = Image.new("RGB", dimensions, theme["bg"])
        draw = ImageDraw.Draw(image)
        margin = max(16, int(width * 0.035))
        title_font = self._font(max(28, int(height * 0.07)), "bold")
        label_font = self._font(max(16, int(height * 0.04)), "bold")
        body_font = self._font(max(12, int(height * 0.03)))
        small_font = self._font(max(10, int(height * 0.024)), "bold")

        draw.text((margin, margin), "LiveRadar", fill=theme["ink"], font=title_font)
        draw.line((margin, margin + 54, width - margin, margin + 54), fill=theme["line"], width=2)
        draw.text((margin, margin + 84), "RENDER ERROR", fill=theme["ink"], font=label_font)
        message = self._fit_text(draw, str(exc) or exc.__class__.__name__, body_font, width - 2 * margin)
        draw.text((margin, margin + 122), message, fill=theme["muted"], font=body_font)
        footer = generated_at.astimezone().strftime("%H:%M")
        draw.line((margin, height - 34, width - margin, height - 34), fill=theme["line"], width=1)
        draw.text((margin, height - 26), "PLUGIN DID NOT CRASH", fill=theme["muted"], font=small_font)
        self._draw_text_right(draw, footer, width - margin, height - 26, small_font, theme["muted"])
        return image

    @staticmethod
    def _fallback_theme():
        return {
            "mode": "dark",
            "bg": (0, 0, 0),
            "ink": (255, 255, 255),
            "muted": (255, 255, 255),
            "line": (255, 255, 255),
        }

    def _draw_card(
        self,
        image,
        draw,
        box,
        card,
        theme,
        large,
        show_snapshot=True,
        snapshot_cache_seconds=90,
        avatar_cache_seconds=AVATAR_CACHE_SECONDS,
    ):
        x, y, w, h = box
        status = card["status"]
        fill, ink, muted, line = self._card_palette(status, theme)
        self._rounded_rectangle(draw, (x, y, x + w, y + h), radius=8, fill=fill, outline=self._brand_line(card, line), width=2)

        accent_w = 2 if large else 1
        accent_x = x + max(1, accent_w)
        draw.line((accent_x, y + 8, accent_x, y + h - 8), fill=ink, width=accent_w)
        snapshot_h = 0
        if show_snapshot and large and status == "live":
            snapshot_h = self._draw_snapshot_header(
                image,
                draw,
                (x + accent_w + 1, y + 2, w - accent_w - 3, h),
                card,
                theme,
                large,
                snapshot_cache_seconds,
            )
        if large:
            panel_top = y + snapshot_h + 1 if snapshot_h else y + 4
            self._draw_platform_doodles(image, (x + accent_w + 3, panel_top, x + w - 4, y + h - 4), card, radius=6)

        pill_font = self._font(10 if large else 9, "bold")
        body_font = self._font(20 if large else 14, "bold")
        title_font = self._font(13 + CARD_DETAIL_FONT_SIZE_NUDGE if large else 10 + CARD_DETAIL_FONT_SIZE_NUDGE, "bold")
        meta_font = self._font(10 if large else 9, "bold")

        pad = 14 if large else 10
        if not large:
            platform_w = 24
            pill_y = y + (5 if snapshot_h else 8)
            self._draw_platform_badge(
                image,
                draw,
                (x + pad, pill_y, x + pad + platform_w, pill_y + 19),
                card["platform"],
                fill=ink,
                ink=fill,
                outline=ink,
            )
            status_label = self._status_label(status)
            status_w = 39 if status != "replay" else 52
            self._draw_pill(
                draw,
                (x + w - pad - status_w, pill_y, x + w - pad, pill_y + 19),
                status_label,
                pill_font,
                fill=fill,
                ink=ink,
                outline=ink,
            )
            fav_box = None
            if card.get("is_fav"):
                star = 11
                grow = round(star * (SUPERFAV_BADGE_SCALE - 1) / 2) if self._fav_icon_kind(card) == "superfav" else 0
                star_right = x + w - pad - status_w - 3 - grow
                star_top = pill_y + (19 - star) // 2
                fav_box = (star_right - star, star_top, star_right, star_top + star)
            if snapshot_h:
                text_x = x + pad
                text_w = max(20, w - 2 * pad)
                text_y = y + snapshot_h + 6
            else:
                text_x = x + pad + platform_w + 7
                text_w = max(20, w - (text_x - x) - status_w - pad - 8)
                text_y = y + 7
            if fav_box:
                text_w = max(0, fav_box[0] - grow - 4 - text_x)
            owner_text = self._card_display_name(card)
            body_font = self._fit_font(draw, owner_text, text_w, 13 if snapshot_h else 14, 9, "bold")
            owner = self._fit_text(draw, owner_text, body_font, text_w)
            draw.text((text_x, text_y), owner, fill=ink, font=body_font)
            detail_y = text_y + self._line_height(body_font) + 1 + CARD_DETAIL_Y_NUDGE
            if detail_y + self._line_height(title_font) <= y + h - 3:
                detail_w = max(0, fav_box[0] - grow - 4 - x - pad) if fav_box else w - 2 * pad
                detail = self._fit_text(draw, card["title"] or self._meta_text(card), title_font, detail_w)
                draw.text((x + pad, detail_y), detail, fill=muted, font=title_font)
            if fav_box:
                self._draw_icon_badge(image, draw, fav_box, self._fav_icon_kind(card), fill=fill, ink=ink, outline=muted)
            return

        pill_y = y + 10
        platform_w = 28
        self._draw_platform_badge(
            image,
            draw,
            (x + pad, pill_y, x + pad + platform_w, pill_y + 23),
            card["platform"],
            fill=ink,
            ink=fill,
            outline=ink,
        )
        icon_right = x + w - pad
        icon_y = pill_y - 1
        if status == "live":
            icon_right = self._draw_icon_badge(
                image,
                draw,
                (icon_right - 23, icon_y, icon_right, icon_y + 23),
                "live",
                fill=fill,
                ink=ink,
                outline=ink,
            ) - 6
        # With a snapshot the favourite star sits at the right of the text panel below it, balancing
        # the avatar on its left; without one it stays beside the live badge.
        fav_in_body = bool(card.get("is_fav")) and bool(snapshot_h)
        if card.get("is_fav") and not fav_in_body:
            self._draw_icon_badge(
                image,
                draw,
                (icon_right - 23, icon_y, icon_right, icon_y + 23),
                self._fav_icon_kind(card),
                fill=fill,
                ink=ink,
                outline=muted,
            )

        text_top = y + (snapshot_h + 7 if snapshot_h else 42)
        text_bottom = y + h - pad
        text_x = x + pad
        text_w = max(20, w - 2 * pad)
        if status == "live" and snapshot_h:
            platform = PLATFORMS.get(card["platform"], {"short": card["platform"][:2].upper()})
            avatar_size = max(28, min(42, int(text_bottom - text_top)))
            avatar_x = x + pad
            avatar_y = text_bottom - avatar_size
            brand = self._avatar_platform_colour(card)
            self._draw_avatar(
                image,
                draw,
                (avatar_x, avatar_y, avatar_size),
                card,
                platform,
                fill,
                ink,
                ink,
                avatar_cache_seconds,
                show_fav_badge=False,
                ring=brand,
            )
            text_x = avatar_x + avatar_size + 9
            if brand:
                # The platform icon hangs a little over the avatar's lower right corner, so the
                # text starts further right.
                mark = CARD_AVATAR_PLATFORM_MARK_SIZE
                mark_x, mark_y = avatar_x + avatar_size - mark + 5, avatar_y + avatar_size - mark + 2
                self._draw_platform_badge(
                    image,
                    draw,
                    (mark_x, mark_y, mark_x + mark, mark_y + mark),
                    card["platform"],
                    fill=ink,
                    ink=fill,
                    outline=ink,
                )
                text_x += 4
            text_w = max(20, x + w - pad - text_x)
        if fav_in_body:
            star = CARD_BODY_FAV_SIZE
            star_right = x + w - pad
            star_top = int((text_top + text_bottom - star) / 2)
            self._draw_icon_badge(
                image,
                draw,
                (star_right - star, star_top, star_right, star_top + star),
                self._fav_icon_kind(card),
                fill=fill,
                ink=ink,
                outline=muted,
            )
            text_w = max(20, star_right - star - 8 - text_x)
        owner_text = self._card_display_name(card)
        body_font = self._fit_font(draw, owner_text, text_w, 18 if snapshot_h else 22, 10, "bold")
        owner = self._fit_text(draw, owner_text, body_font, text_w)
        # Grow into the panel's upper breathing room, keeping the title and uptime readable below.
        owner_y = text_top - max(0, body_font.size - 16) if snapshot_h else text_top
        draw.text((text_x, owner_y), owner, fill=ink, font=body_font)

        meta_text = self._meta_text(card)
        meta_font = self._fit_font(draw, meta_text, text_w, 10 if snapshot_h else 12, 8, "bold")
        meta_h = self._line_height(meta_font)
        meta_y = max(text_top + self._line_height(body_font) + 2, text_bottom - meta_h)
        meta_y = min(y + h - meta_h - 6, meta_y + CARD_META_Y_NUDGE)
        meta = self._fit_text(draw, meta_text, meta_font, text_w)

        title = card["title"] or self._offline_title(card)
        title_y = owner_y + self._line_height(body_font) + (2 if snapshot_h else 5) + CARD_DETAIL_Y_NUDGE
        title_space = max(0, meta_y - title_y - 2)
        max_lines = 1 if snapshot_h else 2
        title_font, title_lines = self._fit_wrapped_text(
            draw,
            title,
            text_w,
            title_space,
            max_lines,
            LIVE_CARD_SNAPSHOT_TITLE_MAX_SIZE if snapshot_h else LIVE_CARD_TITLE_MAX_SIZE,
            7,
            "bold",
        )
        line_h = self._line_height(title_font) + 1
        for line in title_lines:
            draw.text((text_x, title_y), line, fill=muted, font=title_font)
            title_y += line_h

        draw.text((text_x, meta_y), meta, fill=ink, font=meta_font)

    @staticmethod
    def _draw_platform_doodles(image, box, card, radius=0):
        """Lay the card's platform doodles in its brand colour under what is drawn next."""
        platform = card.get("platform")
        if platform in PLATFORM_DOODLE_FILES and platform in PLATFORM_BRAND_COLORS:
            paint_doodles(image, box, PLATFORM_DOODLE_FILES[platform], PLATFORM_BRAND_COLORS[platform],
                          strength=PLATFORM_DOODLE_STRENGTH, radius=radius, offset=(box[0], box[1]))

    def _prepare_snapshot_image(self, snapshot, size, status):
        fitted = ImageOps.fit(
            snapshot if snapshot.mode == "RGB" else snapshot.convert("RGB"),
            size,
            method=self._resampling_filter(),
        )
        if status == "replay":
            return ImageOps.grayscale(fitted).convert("RGB")
        return fitted

    def _draw_snapshot_header(self, image, draw, area, card, theme, large, cache_seconds):
        x, y, w, h = area
        if w <= 8 or h <= 36:
            return 0

        if large:
            snapshot_h = min(max(104, int(h * 0.68)), max(1, h - 58))
        else:
            snapshot_h = min(max(20, int(h * 0.38)), max(1, h - 28))
        if snapshot_h <= 0:
            return 0

        left = int(x)
        top = int(y)
        right = int(x + w)
        bottom = int(y + snapshot_h)
        if right <= left or bottom <= top:
            return 0

        size = (right - left, bottom - top)
        fill, _ink, _muted, _line = self._card_palette(card["status"], theme)
        snapshot = self._load_cover_source(card.get("cover"), self._cover_cache_seconds(card, cache_seconds))
        if snapshot:
            try:
                draw.rectangle((left, top, right, bottom), fill=fill)
                snapshot = self._prepare_snapshot_image(snapshot, size, card["status"])
                image.paste(snapshot, (left, top))
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar cover render failed for %s/%s: %s", card.get("platform"), card.get("id"), exc)
                self._draw_snapshot_placeholder(image, draw, (left, top, right, bottom), card, theme, large)
        else:
            self._draw_snapshot_placeholder(image, draw, (left, top, right, bottom), card, theme, large)

        draw.line((left, bottom, right, bottom), fill=theme["line"], width=1)
        return snapshot_h

    def _draw_snapshot_placeholder(self, image, draw, box, card, theme, large):
        """A missing snapshot: TV colour bars with the platform logo on a plate."""
        geometry = placeholder_art.draw_colour_bars(draw, box, large=large)
        left, top, right, bottom = geometry["plate"]
        inset = 3 if right - left >= 20 else 2
        self._draw_platform_badge(
            image,
            draw,
            (left + inset, top + inset, right - inset + 1, bottom - inset + 1),
            card["platform"],
            fill=placeholder_art.WHITE,
            ink=placeholder_art.BLACK,
            outline=placeholder_art.WHITE,
        )
        if large:
            band_left, band_top, band_right, band_bottom = geometry["band"]
            font = self._font(14, "bold")
            label = "NO SIGNAL"
            label_w = draw.textlength(label, font=font)
            draw.text(
                (
                    band_left + (band_right - band_left + 1 - label_w) / 2,
                    band_top + (band_bottom - band_top + 1 - self._line_height(font)) / 2 - 1,
                ),
                label,
                fill=placeholder_art.WHITE,
                font=font,
            )

    def _draw_compact_section(
        self,
        image,
        draw,
        box,
        title,
        cards,
        theme,
        max_items,
        show_snapshot=True,
        snapshot_cache_seconds=90,
        avatar_cache_seconds=AVATAR_CACHE_SECONDS,
    ):
        x, y, w, h = box
        sub_font = self._font(13, "bold")
        self._draw_section_title(image, draw, x, y, title, len(cards), theme, sub_font)
        content_y = y + 24
        if not cards:
            self._rounded_rectangle(
                draw,
                (x, content_y, x + w, y + h),
                radius=8,
                fill=theme["panel"],
                outline=theme["line"],
                width=1,
            )
            muted_font = self._font(14, "bold")
            msg = "No cards"
            msg_w = draw.textlength(msg, font=muted_font)
            draw.text((x + (w - msg_w) / 2, content_y + 42), msg, fill=theme["muted"], font=muted_font)
            return

        gap = 6
        available = max(1, h - 22)
        base_row_h = 48 if show_snapshot else 44
        capacity = max(1, int((available + gap) / (base_row_h + gap)))
        visible = cards[: min(max_items, capacity)]
        row_h = max(48 if show_snapshot else 42, int((h - 22 - gap * (len(visible) - 1)) / len(visible)))
        for index, card in enumerate(visible):
            row_y = content_y + index * (row_h + gap)
            if show_snapshot:
                self._draw_card(
                    image,
                    draw,
                    (x, row_y, w, row_h),
                    card,
                    theme,
                    large=False,
                    show_snapshot=show_snapshot,
                    snapshot_cache_seconds=snapshot_cache_seconds,
                )
            else:
                self._draw_compact_card(image, draw, (x, row_y, w, row_h), card, theme, avatar_cache_seconds)
        if len(cards) > len(visible):
            more = f"+{len(cards) - len(visible)}"
            self._draw_text_right(draw, more, x + w, y, sub_font, theme["muted"])

    def _draw_offline_list_section(
        self,
        image,
        draw,
        box,
        title,
        cards,
        theme,
        max_items,
        avatar_cache_seconds=AVATAR_CACHE_SECONDS,
    ):
        """Slim OFFLINE beside a wide cover wall: one frame, a row per streamer."""
        x, y, w, h = box
        sub_font = self._font(13, "bold")
        self._draw_section_title(image, draw, x, y, title, len(cards), theme, sub_font)
        left, top, right, bottom = int(x), int(y + 24), int(x + w), int(y + h)
        if not cards:
            self._rounded_rectangle(draw, (left, top, right, bottom), radius=LIVE_QUEUE_RADIUS,
                                    fill=theme["panel"], outline=theme["line"], width=1)
            font = self._font(12, "bold")
            message = "No cards"
            draw.text((left + (right - left - draw.textlength(message, font=font)) / 2, top + 30),
                      message, fill=theme["muted"], font=font)
            return 0
        slots = max(1, min(int(max_items), int((bottom - top) // OFFLINE_LIST_MIN_ROW_H)))
        visible = cards[:slots]
        row_edges = [round(top + (bottom - top) * index / slots) for index in range(len(visible) + 1)]
        frame = (left, top, right, row_edges[-1])
        self._rounded_rectangle(draw, frame, radius=LIVE_QUEUE_RADIUS, fill=theme["panel"])
        for index, card in enumerate(visible):
            self._draw_offline_list_row(
                image,
                draw,
                (left, row_edges[index], right - left, row_edges[index + 1] - row_edges[index]),
                card,
                theme,
                avatar_cache_seconds,
            )
        for edge in row_edges[1:-1]:
            draw.line((left + 8, edge, right - 8, edge), fill=theme["line"], width=1)
        self._clip_outside_round(image, frame, LIVE_QUEUE_RADIUS, theme.get("backdrop") or theme["bg"])
        self._rounded_rectangle(draw, frame, radius=LIVE_QUEUE_RADIUS, outline=theme["line"], width=1)
        if theme.get("comic"):
            comic_art.ink_shadow(image, frame, LIVE_QUEUE_RADIUS, comic_art.roles(theme)["shadow"])
        if len(cards) > len(visible):
            self._draw_text_right(draw, f"+{len(cards) - len(visible)}", x + w, y, sub_font, theme["muted"])
        return len(visible)

    def _draw_offline_list_row(self, image, draw, box, card, theme, avatar_cache_seconds=AVATAR_CACHE_SECONDS):
        x, y, w, h = [int(value) for value in box]
        ink, panel = theme["ink"], theme["panel"]
        self._draw_platform_doodles(image, (x + 4, y + 1, x + w - 2, y + h - 1), card)
        draw.rectangle((x + 1, y, x + 3, y + h - 1), fill=self._brand_line(card, theme["line"]))
        platform = PLATFORMS.get(card["platform"], {"short": card["platform"][:2].upper()})
        avatar = max(14, min(24, h - 8))
        avatar_x, avatar_y = x + 9, y + (h - avatar) // 2
        self._draw_avatar(image, draw, (avatar_x, avatar_y, avatar), card, platform, panel, ink, theme["line"],
                          avatar_cache_seconds, show_fav_badge=False)
        right = x + w - 6
        logo = 12
        logo_top = y + (h - logo) // 2
        self._draw_platform_badge(image, draw, (right - logo, logo_top, right, logo_top + logo), card["platform"],
                                  fill=panel, ink=ink, outline=ink)
        right -= logo + 3
        if card.get("is_fav"):
            star = 11
            star_top = y + (h - star) // 2
            self._draw_icon_badge(image, draw, (right - star, star_top, right, star_top + star),
                                  self._fav_icon_kind(card), fill=panel, ink=ink, outline=ink)
            right -= star + 3
        text_x = avatar_x + avatar + 6
        text_w = max(12, right - 2 - text_x)
        name = self._card_display_name(card)
        name_font = self._fit_font(draw, name, text_w, 11, 8, "bold")
        detail = str(card.get("title") or "").strip() or self._meta_text(card)
        detail_font = self._fit_font(draw, detail, text_w, 9, 7, "bold") if detail else None
        name_top, name_bottom = self._glyph_extent(name_font)
        detail_top, detail_bottom = self._glyph_extent(detail_font) if detail_font else (0, 0)
        gap = 2
        block = name_bottom - name_top
        show_detail = detail_font is not None and block + gap + detail_bottom - detail_top <= h - 4
        if show_detail:
            block += gap + detail_bottom - detail_top
        block_top = y + (h - block) // 2
        draw.text((text_x, block_top - name_top), self._fit_text(draw, name, name_font, text_w), fill=ink, font=name_font)
        if show_detail:
            detail_y = block_top + name_bottom - name_top + gap - detail_top
            draw.text((text_x, detail_y), self._fit_text(draw, detail, detail_font, text_w),
                      fill=theme["muted"], font=detail_font)

    def _draw_live_queue_section(
        self,
        image,
        draw,
        box,
        title,
        cards,
        theme,
        max_items,
        avatar_cache_seconds=AVATAR_CACHE_SECONDS,
        show_snapshot=True,
        snapshot_cache_seconds=90,
        live_total=None,
        replay=False,
    ):
        """A wall of cover tiles. ``replay`` frames it in the replay amber and
        leaves spare cells empty instead of the who-is-live tile."""
        x, y, w, h = box
        sub_font = self._font(13, "bold")
        self._draw_section_title(image, draw, x, y, title, len(cards), theme, sub_font)
        content_y = y + 24
        content_h = max(1, h - 24)
        if not cards:
            self._rounded_rectangle(
                draw,
                (x, content_y, x + w, y + h),
                radius=8,
                fill=theme["panel"],
                outline=theme["line"],
                width=1,
            )
            muted_font = self._font(13, "bold")
            msg = "No extra live"
            msg_w = draw.textlength(msg, font=muted_font)
            draw.text((x + (w - msg_w) / 2, content_y + max(14, int((content_h - self._line_height(muted_font)) / 2))), msg, fill=theme["muted"], font=muted_font)
            return 0

        layout = self._live_queue_layout(box, len(cards), max_items)
        columns = layout["columns"]
        rows = layout["rows"]
        visible = cards[: layout["visible_count"]]
        wall = (int(x), int(content_y), int(x + w), int(round(content_y + rows * layout["tile_h"])))
        left, top, right, bottom = wall
        self._rounded_rectangle(draw, wall, radius=LIVE_QUEUE_RADIUS, fill=theme["panel"])
        col_edges = [round(left + (right - left) * column / columns) for column in range(columns + 1)]
        row_edges = [round(top + (bottom - top) * row / rows) for row in range(rows + 1)]
        for slot, card in enumerate(visible):
            column, row = slot % columns, slot // columns
            cell = (
                col_edges[column],
                row_edges[row],
                col_edges[column + 1] - col_edges[column],
                row_edges[row + 1] - row_edges[row],
            )
            self._draw_live_queue_tile(
                image,
                draw,
                cell,
                card,
                theme,
                show_snapshot=show_snapshot,
                snapshot_cache_seconds=snapshot_cache_seconds,
                avatar_cache_seconds=avatar_cache_seconds,
            )
        last = len(visible) % columns
        if last and not replay:
            # Free cells only ever sit at the end of the last row: one tile says who is live.
            status = (
                col_edges[last],
                row_edges[-2],
                right - col_edges[last],
                row_edges[-1] - row_edges[-2],
            )
            self._draw_live_status_tile(
                image, draw, status, theme, len(cards) if live_total is None else live_total,
            )
        for edge in col_edges[1:-1]:
            # The status tile spans its cells, so no divider runs through it.
            lower = row_edges[-2] if last and not replay and edge > col_edges[last] else bottom
            draw.line((edge, top, edge, lower), fill=theme["line"], width=1)
        for edge in row_edges[1:-1]:
            draw.line((left, edge, right, edge), fill=theme["line"], width=1)
        self._clip_outside_round(image, wall, LIVE_QUEUE_RADIUS, theme.get("backdrop") or theme["bg"])
        if replay:
            self._rounded_rectangle(draw, wall, radius=LIVE_QUEUE_RADIUS, outline=STATUS_TOTAL_FILLS["replay"],
                                    width=REPLAY_FRAME_WIDTH)
        else:
            self._rounded_rectangle(draw, wall, radius=LIVE_QUEUE_RADIUS, outline=theme["line"], width=1)
        if theme.get("comic"):
            comic_art.ink_shadow(image, wall, LIVE_QUEUE_RADIUS, comic_art.roles(theme)["shadow"])

        if len(cards) > len(visible):
            # Who else is live, by name, beside the wall's own title: the streams that did not fit it.
            title_right = (x + self._section_title_visual_width(title, draw, sub_font)
                           + draw.textlength(str(len(cards)), font=sub_font) + 36)
            more = self._live_overflow_text(cards[len(visible):], draw, sub_font, max(60, x + w - title_right))
            self._draw_text_right(draw, more, x + w, y, sub_font, theme["muted"])
        return len(visible)

    def _snapshot_mini_candidates(self, cards, excluded_cards=None, max_items=4):
        excluded = {
            (card.get("platform"), card.get("id"))
            for card in (excluded_cards or [])
        }
        candidates = []
        for card in cards:
            key = (card.get("platform"), card.get("id"))
            if key in excluded:
                continue
            candidates.append(card)

        def sort_key(card):
            has_cover = 0 if card.get("cover") else 1
            return (
                has_cover,
                STATUS_RANK.get(card.get("status"), 99),
                0 if card.get("is_fav") else 1,
                -self._safe_int(card.get("heat"), 0),
                self._card_display_name(card).lower(),
            )

        return sorted(candidates, key=sort_key)[: max(0, int(max_items))]

    def _draw_snapshot_mini_section(
        self,
        image,
        draw,
        box,
        title,
        cards,
        theme,
        max_items=4,
        snapshot_cache_seconds=90,
        avatar_cache_seconds=AVATAR_CACHE_SECONDS,
        caption=None,
        live_count=None,
    ):
        x, y, w, h = box
        sub_font = self._font(13, "bold")
        if any(
            card.get("status") == "replay"
            for card in list(cards or [])[: max(1, int(max_items))]
        ):
            title = "REPLAY"
        self._draw_section_title(image, draw, x, y, title, len(cards), theme, sub_font)
        if cards and caption:
            self._draw_text_right(draw, caption, x + w, y, self._font(9, "bold"), theme["muted"])

        content_y = y + 24
        content_h = max(1, h - 24)
        if not cards:
            self._rounded_rectangle(
                draw,
                (x, content_y, x + w, y + h),
                radius=8,
                fill=theme["panel"],
                outline=theme["line"],
                width=1,
            )
            muted_font = self._font(13, "bold")
            msg = "No snapshots"
            msg_w = draw.textlength(msg, font=muted_font)
            draw.text((x + (w - msg_w) / 2, content_y + max(14, int((content_h - self._line_height(muted_font)) / 2))), msg, fill=theme["muted"], font=muted_font)
            return 0

        visible = cards[: max(1, int(max_items))]
        gap = 6
        col_gap = 8
        columns = 2 if w >= 300 and len(visible) > 1 else 1
        rows = max(1, int(math.ceil(len(visible) / columns)))
        card_w = int((w - col_gap * (columns - 1)) / columns)
        row_h = max(34, int((content_h - gap * (rows - 1)) / rows))
        if rows == 1 and columns == 2 and len(visible) == 2:
            row_h = min(row_h, max(56, int(content_h * 0.72)))

        for index, card in enumerate(visible):
            column = index % columns
            row = index // columns
            card_x = x + column * (card_w + col_gap)
            card_y = content_y + row * (row_h + gap)
            self._draw_snapshot_mini_card(
                image,
                draw,
                (card_x, card_y, card_w, row_h),
                card,
                theme,
                snapshot_cache_seconds,
                avatar_cache_seconds,
            )
        if columns == 2 and len(visible) < max_items and len(visible) % columns == 1:
            placeholder_index = len(visible)
            column = placeholder_index % columns
            row = placeholder_index // columns
            card_x = x + column * (card_w + col_gap)
            card_y = content_y + row * (row_h + gap)
            self._draw_snapshot_mini_placeholder(
                image, draw, (card_x, card_y, card_w, row_h), theme, live_count=live_count,
            )
        return len(visible)

    def _draw_snapshot_mini_placeholder(self, image, draw, box, theme, framed=True, live_count=None):
        """An empty slot says how many streams are live instead of staying blank."""
        self._draw_live_status_tile(image, draw, box, theme, live_count, framed=framed)

    def _draw_live_status_tile(self, image, draw, box, theme, live_count, framed=False):
        """A quiet tile for free slots: a live dot, the live count and that all are shown."""
        x, y, w, h = [int(value) for value in box]
        if framed:
            self._rounded_rectangle(draw, (x, y, x + w, y + h), radius=5, fill=theme["panel"], outline=theme["line"], width=1)
        else:
            draw.rectangle((x, y, x + w - 1, y + h - 1), fill=theme["panel"])
        if not live_count:
            lines = [("暂无直播", self._font(10, "bold"), theme["ink"])]
        else:
            lines = [
                (f"{int(live_count)} 位在线", self._font(11, "bold"), theme["ink"]),
                ("全部已显示", self._font(9, "bold"), theme["muted"]),
            ]
        dot = 7
        gap = 3
        extents = [self._glyph_extent(font) for _text, font, _fill in lines]
        block_h = sum(bottom - top for top, bottom in extents) + gap * (len(lines) - 1)
        line_top = y + (h - block_h) // 2
        for index, ((text, font, fill), (glyph_top, glyph_bottom)) in enumerate(zip(lines, extents)):
            text_w = draw.textlength(text, font=font)
            lead = dot + 4 if index == 0 and live_count else 0
            left = x + (w - text_w - lead) / 2
            if lead:
                dot_top = line_top + (glyph_bottom - glyph_top - dot) // 2
                draw.ellipse((int(left), dot_top, int(left) + dot - 1, dot_top + dot - 1),
                             fill=placeholder_art.GREEN, outline=theme["ink"])
            draw.text((left + lead, line_top - glyph_top), text, fill=fill, font=font)
            line_top += glyph_bottom - glyph_top + gap

    def _draw_snapshot_mini_card(self, image, draw, box, card, theme, snapshot_cache_seconds=90, avatar_cache_seconds=AVATAR_CACHE_SECONDS):
        x, y, w, h = [int(value) for value in box]
        fill, ink, muted, line = self._card_palette(card["status"], theme)
        self._rounded_rectangle(draw, (x, y, x + w, y + h), radius=5, fill=fill, outline=self._brand_line(card, line), width=1)

        pad = 5
        thumb_h_max = max(18, h - 2 * pad)
        available_w = max(1, w - 2 * pad)
        min_text_w = max(62, min(92, int(w * 0.34)))
        thumb_w = min(max(42, available_w - min_text_w - 8), max(42, int(thumb_h_max * 16 / 9)))
        thumb_h = max(18, min(thumb_h_max, int(thumb_w * 9 / 16)))
        thumb_y = y + max(pad, int((h - thumb_h) / 2))
        thumb_box = (x + pad, thumb_y, x + pad + thumb_w, thumb_y + thumb_h)
        snapshot = self._load_cover_source(
            card.get("cover"), self._cover_cache_seconds(card, snapshot_cache_seconds))
        if snapshot:
            try:
                size = (max(1, thumb_box[2] - thumb_box[0]), max(1, thumb_box[3] - thumb_box[1]))
                fitted = self._prepare_snapshot_image(snapshot, size, card["status"])
                image.paste(fitted, (thumb_box[0], thumb_box[1]))
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar mini cover render failed for %s/%s: %s", card.get("platform"), card.get("id"), exc)
                self._draw_snapshot_placeholder(image, draw, thumb_box, card, theme, False)
        else:
            self._draw_snapshot_placeholder(image, draw, thumb_box, card, theme, False)
        draw.rectangle(thumb_box, outline=ink, width=1)
        platform = PLATFORMS.get(card["platform"], {"short": card["platform"][:2].upper()})

        text_x = thumb_box[2] + 8
        text_w = max(20, x + w - pad - text_x)
        avatar_size = max(12, min(16, h - 24, int(h * 0.36)))
        owner_text = self._card_display_name(card)
        room_title = str(card.get("title") or "").strip()
        name_x = text_x + avatar_size + 6
        name_w = max(12, text_w - avatar_size - 6)
        star = 11 if card.get("is_fav") else 0
        grow = round(star * (SUPERFAV_BADGE_SCALE - 1) / 2) if self._fav_icon_kind(card) == "superfav" else 0
        if star:
            # Reserve the whole favourite, including the super-favourite's rays, before fitting text.
            name_w = max(0, name_w - star - 2 * grow - 4)
        name_font = self._fit_font(draw, owner_text, name_w, 11, 8, "bold")
        name_h = self._line_height(name_font)
        icon_h = max(9, min(11, h - avatar_size - 8))
        room_title_font = (
            self._fit_font(draw, room_title, text_w, 9, 7, "bold")
            if room_title
            else None
        )
        room_title_h = self._line_height(room_title_font) if room_title_font else 0
        first_row_h = max(avatar_size, name_h, star + 2 * grow)
        block_h = first_row_h + 3 + icon_h
        if room_title_font:
            block_h += 2 + room_title_h
        block_y = y + max(4, int((h - block_h) / 2))
        avatar_y = block_y + max(0, int((first_row_h - avatar_size) / 2))
        self._draw_avatar(
            image,
            draw,
            (text_x, avatar_y, avatar_size),
            card,
            platform,
            fill,
            ink,
            line,
            avatar_cache_seconds,
            show_fav_badge=False,
        )

        name_y = block_y + max(0, int((first_row_h - name_h) / 2)) - 1
        draw.text((name_x, name_y), self._fit_text(draw, owner_text, name_font, name_w), fill=ink, font=name_font)

        meta_y = block_y + first_row_h + 3
        if meta_y + icon_h <= y + h - 2:
            platform_label = platform["short"]
            uptime_text = self._format_uptime(card.get("start_time")) if card["status"] == "live" else ""
            platform_font = self._fit_font(draw, platform_label, max(12, name_w), 8, 7, "bold")
            platform_text = self._fit_text(draw, platform_label, platform_font, max(12, name_w))
            platform_y = meta_y + max(0, int((icon_h - self._line_height(platform_font)) / 2)) - 1
            draw.text((name_x, platform_y), platform_text, fill=muted, font=platform_font)
            if uptime_text:
                uptime_x = name_x + int(draw.textlength(platform_text, font=platform_font)) + 5
                uptime_w = max(0, x + w - pad - uptime_x)
                if uptime_w >= 10:
                    uptime_font = self._fit_font(draw, uptime_text, uptime_w, 8, 7, "bold")
                    uptime_y = meta_y + max(0, int((icon_h - self._line_height(uptime_font)) / 2)) - 1
                    draw.text(
                        (uptime_x, uptime_y),
                        self._fit_text(draw, uptime_text, uptime_font, uptime_w),
                        fill=LIVE_STATUS_DOT,
                        font=uptime_font,
                    )
        if room_title_font:
            room_title_y = meta_y + icon_h + 2
            if room_title_y + room_title_h <= y + h - 2:
                draw.text(
                    (text_x, room_title_y),
                    self._fit_text(draw, room_title, room_title_font, text_w),
                    fill=ink,
                    font=room_title_font,
                )
        if star:
            star_right = x + w - pad - grow
            star_top = block_y + (first_row_h - star) // 2
            self._draw_icon_badge(
                image, draw, (star_right - star, star_top, star_right, star_top + star),
                self._fav_icon_kind(card), fill=fill, ink=ink, outline=muted,
            )

    def _live_queue_visible_count(self, box, card_count, max_items):
        return self._live_queue_layout(box, card_count, max_items)["visible_count"]

    @staticmethod
    def _live_wall_width(row_w, right_min, wall_count, wall_rows):
        """LIVE TOO's width when the sections to its right need at least right_min."""
        widest_wall = row_w - right_min
        if wall_count <= LIVE_QUEUE_ONE_ROW_MAX and wall_count * LIVE_QUEUE_ROW_TILE_MIN_W <= widest_wall:
            wall_w = wall_count * LIVE_QUEUE_LARGE_TILE_W
        else:
            wall_w = int(math.ceil(wall_count / wall_rows)) * LIVE_QUEUE_TILE_W
        return min(wall_w, widest_wall)

    @staticmethod
    def _live_queue_layout(box, card_count, max_items):
        _x, _y, w, h = box
        content_h = max(1, h - 24)
        max_columns = max(LIVE_QUEUE_MIN_COLUMNS, min(LIVE_QUEUE_MAX_COLUMNS, int(w // LIVE_QUEUE_TILE_MIN_W)))
        max_rows = max(1, int(content_h // LIVE_QUEUE_MIN_TILE_H))
        count = max(0, min(card_count, max_items, max_columns * max_rows))
        rows = max(1, min(max_rows, int(math.ceil(max(1, count) / max_columns))))
        columns = max(1, int(math.ceil(max(1, count) / rows)))
        widest_cover_h = round(w / columns * 9 / 16) + LIVE_QUEUE_NAME_STRIP_H
        return {
            "visible_count": count,
            "columns": columns,
            "rows": rows,
            "tile_h": min(content_h / rows, widest_cover_h),
        }

    def _draw_live_queue_tile(
        self,
        image,
        draw,
        box,
        card,
        theme,
        show_snapshot=True,
        snapshot_cache_seconds=90,
        avatar_cache_seconds=AVATAR_CACHE_SECONDS,
    ):
        """One wall tile: full-bleed snapshot with the platform logo, then avatar and name."""
        x, y, w, h = [int(value) for value in box]
        strip_top = y + h - LIVE_QUEUE_NAME_STRIP_H
        cover_size = (max(1, w), max(1, strip_top - y))
        snapshot = self._load_cover_source(
            card.get("cover"), self._cover_cache_seconds(card, snapshot_cache_seconds)
        ) if show_snapshot else None
        if snapshot:
            try:
                image.paste(self._prepare_snapshot_image(snapshot, cover_size, card["status"]), (x, y))
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar queue cover render failed for %s/%s: %s", card.get("platform"), card.get("id"), exc)
                snapshot = None
        if not snapshot:
            self._draw_snapshot_placeholder(image, draw, (x, y, x + w - 1, strip_top - 1), card, theme, False)
        else:
            # The official logo goes straight onto the cover, no plate behind it.
            self._draw_platform_badge(
                image,
                draw,
                (x + 3, y + 3, x + 17, y + 17),
                card["platform"],
                fill=theme["panel"],
                ink=theme["ink"],
                outline=theme["panel"],
            )
        if card["status"] == "live":
            self._draw_uptime_chip(image, draw, x + w - 4, strip_top - 4, card)
        elif card["status"] == "replay":
            self._draw_replay_chip(draw, x + w - 5, y + 5)

        draw.rectangle((x, strip_top, x + w - 1, y + h - 1), fill=theme["panel"])
        body_top = strip_top + LIVE_QUEUE_BRAND_LINE_H
        body_h = y + h - body_top
        right = x + w - 4
        if card.get("is_fav"):
            star = 10
            star_top = body_top + max(0, (body_h - star) // 2)
            self._draw_icon_badge(
                image,
                draw,
                (right - star, star_top, right, star_top + star),
                self._fav_icon_kind(card),
                fill=theme["panel"],
                ink=theme["ink"],
                outline=theme["ink"],
            )
            right -= star + 2
        avatar = LIVE_QUEUE_AVATAR_SIZE
        avatar_x, avatar_y = x + 3, y + h - 2 - avatar
        brand = self._avatar_platform_colour(card)
        # The name starts clear of the platform icon on the avatar's corner.
        name_left = avatar_x + avatar + (9 if brand else 4)
        name_w = max(8, right - name_left)
        name = self._card_display_name(card)
        font = self._fit_font(draw, name, name_w, 10, 8, "bold")
        glyph_top, glyph_bottom = self._glyph_extent(font)
        name_y = body_top + max(0, (body_h - (glyph_bottom - glyph_top)) // 2) - glyph_top
        shown_name = self._fit_text(draw, name, font, name_w)
        draw.text((name_left, name_y), shown_name, fill=theme["ink"], font=font)
        # Whatever width the name leaves goes to the room title, bottom-aligned in a smaller
        # size after a one-pixel ink rule.
        title = self._clean_text(card.get("title") or "")
        rule_x = name_left + int(math.ceil(draw.textlength(shown_name, font=font))) + LIVE_QUEUE_TITLE_GAP
        title_left = rule_x + 1 + LIVE_QUEUE_TITLE_GAP
        title_w = right - title_left
        if title and title_w > 0:
            title_font = self._font(LIVE_QUEUE_TITLE_SIZE, "bold")
            title_top, title_bottom = self._glyph_extent(title_font)
            title_y = name_y + glyph_bottom - title_bottom
            shown_title = self._fit_text(draw, title, title_font, title_w)
            # If only opening decoration fits, spend the narrow gap on the title's first word.
            if not any(character.isalnum() for character in shown_title):
                content_start = next((index for index, character in enumerate(title) if character.isalnum()), len(title))
                shown_title = self._fit_text(draw, title[content_start:], title_font, title_w)
            if any(character.isalnum() for character in shown_title):
                draw.line((rule_x, title_y + title_top, rule_x, title_y + title_bottom - 1), fill=theme["ink"])
                draw.text((title_left, title_y), shown_title, fill=theme["ink"], font=title_font)
        # The platform line goes on last so it stays a clean 3 px edge above the name.
        draw.rectangle(
            (x, strip_top, x + w - 1, body_top - 1),
            fill=self._brand_line(card, theme["line"]),
        )
        draw.ellipse((avatar_x - 1, avatar_y - 1, avatar_x + avatar, avatar_y + avatar), fill=theme["panel"])
        platform = PLATFORMS.get(card["platform"], {"short": card["platform"][:2].upper()})
        self._draw_avatar(image, draw, (avatar_x, avatar_y, avatar), card, platform, theme["panel"], theme["ink"],
                          theme["line"], avatar_cache_seconds, show_fav_badge=False, ring=brand)
        if brand:
            mark = LIVE_QUEUE_AVATAR_PLATFORM_MARK_SIZE
            mark_x, mark_y = avatar_x + avatar - mark + 6, y + h - 1 - mark
            self._draw_platform_badge(image, draw, (mark_x, mark_y, mark_x + mark, mark_y + mark),
                                      card["platform"], fill=theme["panel"], ink=theme["ink"], outline=theme["panel"])

    def _draw_uptime_chip(self, image, draw, right, bottom, card):
        text = self._format_uptime(card.get("start_time")).replace(" ", "")
        if not text:
            return
        font = self._font(8, "bold")
        # Fit the visible glyphs, including the font's bearing, rather than its line height.
        left, top, text_right, text_bottom = draw.textbbox((0, 0), text, font=font)
        pad_x, pad_y = 2, 1
        chip_w, chip_h = text_right - left + pad_x * 2, text_bottom - top + pad_y * 2
        chip_x, chip_y = right - chip_w + 1, bottom - chip_h + 1
        draw_image_badge(
            image, draw, (chip_x, chip_y), text, font=font, padding=(pad_x, pad_y),
        )

    def _draw_replay_chip(self, draw, right, top):
        """The word 'REPLAY' straight on a replay tile's cover: amber letters with an ink edge, no tag behind."""
        font = self._font(8, "bold")
        text_w = int(draw.textlength("REPLAY", font=font))
        draw.text((right - text_w - 4, top), "REPLAY", fill=STATUS_TOTAL_FILLS["replay"], font=font,
                  stroke_width=1, stroke_fill=placeholder_art.BLACK)

    @staticmethod
    def _clip_outside_round(image, box, radius, colour):
        """Repaint what lies inside ``box`` but outside its rounded corners (a colour, or the page backdrop)."""
        left, top, right, bottom = box
        region = image.crop((left, top, right + 1, bottom + 1))
        mask = Image.new("L", region.size, 255)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, region.width - 1, region.height - 1), radius=radius, fill=0)
        if isinstance(colour, Image.Image):
            fill = colour.crop((left, top, right + 1, bottom + 1))
        else:
            fill = Image.new("RGB", region.size, colour)
        region.paste(fill, (0, 0), mask)
        image.paste(region, (left, top))

    def _draw_compact_card(self, image, draw, box, card, theme, avatar_cache_seconds=AVATAR_CACHE_SECONDS):
        x, y, w, h = box
        status = card["status"]
        fill, ink, muted, line = self._card_palette(status, theme)
        self._rounded_rectangle(draw, (x, y, x + w, y + h), radius=6, fill=fill, outline=self._brand_line(card, line), width=1)
        if theme.get("comic"):
            comic_art.ink_shadow(image, (x, y, x + w, y + h), 6, comic_art.roles(theme)["shadow"], offset=2)
        draw.line((x + 5, y + 7, x + 5, y + h - 7), fill=ink, width=1)

        platform = PLATFORMS.get(card["platform"], {"short": card["platform"][:2].upper()})
        pad = 10
        avatar_size = min(32, max(24, h - 14))
        avatar_x = x + pad
        avatar_y = y + max(4, int((h - avatar_size) / 2))
        self._draw_avatar(image, draw, (avatar_x, avatar_y, avatar_size), card, platform, fill, ink, line, avatar_cache_seconds)

        badge_right = x + w - pad
        platform_w = 18
        platform_h = 16
        platform_y = y + max(6, int((h - platform_h) / 2))
        self._draw_platform_badge(
            image,
            draw,
            (badge_right - platform_w, platform_y, badge_right, platform_y + platform_h),
            card["platform"],
            fill=fill,
            ink=ink,
            outline=ink,
        )
        badge_right -= platform_w + 4
        if card.get("is_fav"):
            icon_size = 17
            self._draw_icon_badge(
                image,
                draw,
                (badge_right - icon_size, platform_y, badge_right, platform_y + icon_size),
                self._fav_icon_kind(card),
                fill=fill,
                ink=ink,
                outline=muted,
            )
            badge_right -= icon_size + 4

        text_x = avatar_x + avatar_size + 10
        text_right = badge_right - 4
        text_w = max(24, text_right - text_x)
        owner_text = self._card_display_name(card)
        name_font = self._fit_font(draw, owner_text, text_w, 12, 9, "bold")
        detail_text = card["title"] or self._meta_text(card)
        detail_font = self._fit_font(draw, detail_text, text_w, COMPACT_CARD_DETAIL_MAX_SIZE, 7, "bold")

        name_y = y + max(5, int((h - self._line_height(name_font) - self._line_height(detail_font) - 2) / 2))
        detail_y = name_y + self._line_height(name_font) + 2 + CARD_DETAIL_Y_NUDGE
        owner = self._fit_text(draw, owner_text, name_font, text_w)
        detail = self._fit_text(draw, detail_text, detail_font, text_w)
        draw.text((text_x, name_y), owner, fill=ink, font=name_font)
        visible_text_w = draw.textlength(owner, font=name_font)
        if detail_y + self._line_height(detail_font) <= y + h - 4:
            draw.text((text_x, detail_y), detail, fill=muted, font=detail_font)
            visible_text_w = max(visible_text_w, draw.textlength(detail, font=detail_font))
        self._draw_compact_internal_placeholder(
            image,
            draw,
            text_x + visible_text_w,
            text_right,
            y,
            h,
            theme,
            card,
        )

    def _draw_compact_internal_placeholder(self, image, draw, text_end_x, right_x, y, h, theme, card):
        target_w, target_h = COMPACT_PLACEHOLDER_SIZE
        available_left = int(text_end_x + 12)
        available_right = int(right_x - 8)
        available_w = available_right - available_left
        if available_w < 44:
            return None
        draw_w = min(target_w, available_w)
        draw_h = min(target_h, max(10, int(h - 14)))
        x = available_left + max(0, int((available_w - draw_w) / 2))
        y0 = int(y + (h - draw_h) / 2)
        self._draw_offline_doodle(image, draw, (x, y0, draw_w, draw_h), theme, card)
        return (x, y0, draw_w, draw_h)

    def _draw_offline_doodle(self, image, draw, box, theme, card):
        """A small doodle fixed per streamer: sleeping TV, moon, flatline, coffee or radar."""
        x, y, w, h = [int(value) for value in box]
        if w <= 0 or h <= 0:
            return
        layer = placeholder_art.render_offline_doodle((w, h), theme, placeholder_art.doodle_kind(card))
        image.paste(layer.convert("RGB"), (x, y), layer.getchannel("A"))

    def _draw_avatar(self, image, draw, avatar_box, card, platform, fill, ink, line, cache_seconds, show_fav_badge=True,
                     ring=None):
        avatar_x, avatar_y, avatar_size = avatar_box
        bounds = (avatar_x, avatar_y, avatar_x + avatar_size, avatar_y + avatar_size)
        avatar = self._load_avatar_source(card.get("avatar"), cache_seconds)
        if avatar:
            try:
                fitted = ImageOps.fit(avatar, (avatar_size, avatar_size), method=self._resampling_filter())
                fitted = fitted.convert("RGB")
                mask = Image.new("L", (avatar_size, avatar_size), 0)
                ImageDraw.Draw(mask).ellipse((0, 0, avatar_size - 1, avatar_size - 1), fill=255)
                image.paste(fitted, (avatar_x, avatar_y), mask)
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("LiveRadar avatar render failed for %s/%s: %s", card.get("platform"), card.get("id"), exc)
                avatar = None

        if not avatar:
            draw.ellipse(bounds, fill=fill, outline=line, width=1)
            short = platform.get("short", str(card.get("platform") or "")[:2].upper())
            label_font = self._fit_font(draw, short, avatar_size - 6, 9, 6, "bold")
            label_w = draw.textlength(short, font=label_font)
            label_h = self._line_height(label_font)
            draw.text(
                (avatar_x + (avatar_size - label_w) / 2, avatar_y + (avatar_size - label_h) / 2 - 1),
                short,
                fill=ink,
                font=label_font,
            )

        # The 1 px edge: Mr.Quin's gold first, then the colour the caller asks for, else ink.
        edge = TOP_FAVORITE_RING_GOLD if self._is_top_favorite(card.get("platform"), card.get("id")) else ring or ink
        draw.ellipse(bounds, outline=edge, width=1)
        if show_fav_badge and card.get("is_fav"):
            badge_size = max(10, int(avatar_size * 0.38))
            badge = (avatar_x + avatar_size - badge_size, avatar_y + avatar_size - badge_size, avatar_x + avatar_size + 1, avatar_y + avatar_size + 1)
            self._draw_icon_badge(image, draw, badge, self._fav_icon_kind(card), fill=ink, ink=fill, outline=ink)

    def _draw_quiet_panel(self, draw, box, tracked_count, theme):
        x, y, w, h = box
        self._rounded_rectangle(draw, (x, y, x + w, y + h), radius=8, fill=theme["panel"], outline=theme["line"], width=2)
        title_font = self._font(34, "bold")
        sub_font = self._font(17, "bold")
        title = "NO LIVE SIGNAL"
        subtitle = f"{tracked_count} streamer cards tracked"
        draw.text((x + 22, y + 36), title, fill=theme["ink"], font=title_font)
        draw.text((x + 24, y + 86), subtitle, fill=theme["muted"], font=sub_font)
        draw.line((x + 24, y + h - 34, x + w - 24, y + h - 34), fill=theme["line"], width=2)
        draw.text((x + 24, y + h - 27), "Waiting for the next broadcast window", fill=theme["muted"], font=self._font(13))

    def _draw_section_title(self, image, draw, x, y, title, count, theme, font):
        if theme.get("comic"):
            return self._draw_comic_section_title(image, draw, x, y, title, count, theme, font)
        title_w = self._paste_section_title_wordmark(image, x, y, title, theme)
        if title_w is None:
            draw.text((x, y), title, fill=theme["ink"], font=font)
            title_w = draw.textlength(title, font=font)
        count_text = str(count)
        count_w = draw.textlength(count_text, font=font)
        pill_left = x + title_w + 8
        self._draw_pill(
            draw,
            (pill_left, y - 1, pill_left + 14 + count_w, y + 18),
            count_text,
            font,
            fill=theme["ink"],
            ink=theme["bg"],
            outline=theme["ink"],
        )

    def _draw_comic_section_title(self, image, draw, x, y, title, count, theme, font):
        """The title and its count printed twice straight on the page, comic fashion: the
        section's colour a step down and right under the page's ink, nothing behind them."""
        normalized = str(title or "").upper()
        target_w, _target_h = SECTION_TITLE_WORDMARK_SIZES.get(normalized, SECTION_TITLE_WORDMARK_SIZE)
        has_wordmark = self._load_section_title_wordmark(normalized) is not None
        title_w = target_w if has_wordmark else draw.textlength(title, font=font)
        count_text = str(count)
        # The count keeps the room and the centre its disc had, so what follows it stays put.
        radius = max(10, int(draw.textlength(count_text, font=font) / 2) + 5)
        centre_x, centre_y = x + title_w + 5 + radius, y + 8
        colour = comic_art.section_colour(theme, normalized, STATUS_TOTAL_FILLS["live"])
        for step, ink in ((comic_art.PRINT_OFFSET, colour), (0, comic_art.roles(theme)["ink"])):
            if self._paste_section_title_wordmark(image, x + step, y + step, title, {"mode": "dark", "ink": ink}) is None:
                draw.text((x + step, y + step), title, fill=ink, font=font)
            comic_art.count_figure(draw, (centre_x + step, centre_y + step), count_text, font, ink)

    def _paste_section_title_wordmark(self, image, x, y, title, theme):
        normalized = str(title or "").upper()
        source = self._load_section_title_wordmark(normalized)
        if source is None:
            return None
        try:
            target_w, target_h = SECTION_TITLE_WORDMARK_SIZES.get(normalized, SECTION_TITLE_WORDMARK_SIZE)
            wordmark = ImageOps.contain(source.copy(), (target_w, target_h), method=self._resampling_filter())
            layer = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
            paste_x = int((target_w - wordmark.width) / 2)
            paste_y = int((target_h - wordmark.height) / 2)
            wordmark, _mask = self._prepare_title_wordmark(wordmark, theme)
            layer.alpha_composite(wordmark, (paste_x, paste_y))
            top = int(y) - 2
            image.paste(layer.convert("RGB"), (int(x), top), layer.getchannel("A"))
            bbox = layer.getchannel("A").getbbox()
            if not bbox:
                return None
            return bbox[2]
        except Exception as exc:
            logger.warning("LiveRadar section title wordmark unavailable for %s: %s", title, exc)
            return None

    def _section_title_visual_width(self, title, draw, font):
        normalized = str(title or "").upper()
        if normalized in SECTION_TITLE_WORDMARK_SIZES and self._load_section_title_wordmark(normalized) is not None:
            return SECTION_TITLE_WORDMARK_SIZES[normalized][0]
        return draw.textlength(title, font=font)

    def _draw_status_totals(self, draw, right_x, y, stats, font, theme):
        x = right_x
        left_edge = right_x
        for label, count, kind in reversed(stats):
            text = f"{label} {count}"
            text_w = draw.textlength(text, font=font)
            w = text_w + 18
            x -= w
            left_edge = min(left_edge, x)
            fill, ink, line = self._status_total_palette(kind, theme)
            if theme.get("comic"):
                # Ticket stubs: a rim in the page's ink and a hard shadow.
                comic = comic_art.roles(theme)
                self._rounded_rectangle(draw, (x + 2, y + 2, x + w + 2, y + 27), radius=6, fill=comic["shadow"])
                self._rounded_rectangle(draw, (x, y, x + w, y + 25), radius=6, fill=fill, outline=comic["ink"], width=2)
                self._draw_pill(draw, (x + 1, y + 1, x + w - 1, y + 24), text, font, fill=fill, ink=ink, outline=fill)
            else:
                self._draw_pill(draw, (x, y, x + w, y + 25), text, font, fill=fill, ink=ink, outline=line)
            x -= 7
        return left_edge

    def _live_overflow_text(self, cards, draw, font, max_width):
        names = [self._overflow_live_name(card) for card in cards]
        names = [name for name in names if name]
        if not names:
            return f"+{len(cards)} more live"

        for count in range(len(names), 0, -1):
            shown = names[:count]
            hidden = len(names) - count
            middle = ", ".join(shown)
            if hidden:
                middle = f"{middle}, +{hidden}"
            text = f"...{middle} are live too"
            if draw.textlength(text, font=font) <= max_width:
                return text

        return self._fit_text(draw, f"...{names[0]} are live too", font, max_width)

    def _overflow_live_name(self, card):
        return self._card_display_name(card)

    def _card_display_name(self, card):
        for key in ("owner", "label", "id"):
            value = self._clean_text(card.get(key) or "")
            if value:
                return value
        return ""

    def _paste_title_logo(self, image, x, y, size, theme):
        source = self._load_title_logo()
        if source is None:
            return False
        try:
            logo = ImageOps.contain(source.copy(), (size, size), method=self._resampling_filter())
            logo, mask = self._prepare_title_logo(logo, theme)
            paste_x = int(x + (size - logo.width) / 2)
            paste_y = int(y + (size - logo.height) / 2)
            image.paste(logo.convert("RGB"), (paste_x, paste_y), mask)
            return True
        except Exception as exc:
            logger.warning("LiveRadar title logo unavailable: %s", exc)
            return False

    def _paste_title_wordmark(self, image, x, y, size, theme):
        source = self._load_title_wordmark()
        if source is None:
            return None
        try:
            target_w, target_h = [int(value) for value in size]
            wordmark = ImageOps.contain(source.copy(), (target_w, target_h), method=self._resampling_filter())
            layer = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
            paste_x = int((target_w - wordmark.width) / 2)
            paste_y = int((target_h - wordmark.height) / 2)
            wordmark, mask = self._prepare_title_wordmark(wordmark, theme)
            layer.alpha_composite(wordmark, (paste_x, paste_y))
            image.paste(layer.convert("RGB"), (int(x), int(y)), layer.getchannel("A"))
            bbox = layer.getchannel("A").getbbox()
            if not bbox:
                return None
            return (int(x) + bbox[0], int(y) + bbox[1], int(x) + bbox[2], int(y) + bbox[3])
        except Exception as exc:
            logger.warning("LiveRadar title wordmark unavailable: %s", exc)
            return None

    def _draw_header_art(self, image, box):
        left, top, right, bottom = [int(round(value)) for value in box]
        target_w = max(0, right - left)
        target_h = max(0, bottom - top)
        if target_w < 80 or target_h < 24:
            return False

        source = self._load_header_art()
        if source is None:
            return False

        try:
            art = ImageOps.contain(source.copy(), (target_w, target_h), method=self._resampling_filter())
            layer = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
            paste_x = int((target_w - art.width) / 2)
            paste_y = int((target_h - art.height) / 2)
            layer.alpha_composite(art, (paste_x, paste_y))
            image.paste(layer.convert("RGB"), (left, top), layer.getchannel("A"))
            return True
        except Exception as exc:
            logger.warning("LiveRadar header art unavailable: %s", exc)
            return False

    @staticmethod
    def _title_logo_layout(height):
        base_size = max(34, int(height * 0.09))
        size = max(34, int(round(base_size * TITLE_LOGO_SCALE)))
        y = max(6, 16 - int((size - base_size) / 2))
        return size, y

    @staticmethod
    def _prepare_title_wordmark(source, theme):
        wordmark = source.convert("RGBA")
        alpha = wordmark.getchannel("A")
        if theme.get("mode") == "dark":
            ink = tuple(theme.get("ink", (245, 245, 245)))[:3]
            recolored = Image.new("RGBA", wordmark.size, ink + (0,))
            recolored.putalpha(alpha)
            return recolored, alpha
        return wordmark, alpha

    @staticmethod
    def _prepare_title_logo(source, theme):
        logo = source.convert("RGBA")
        alpha = logo.getchannel("A")
        luma = ImageOps.grayscale(logo)
        if theme.get("mode") == "light":
            foreground = luma.point(lambda value: 255 if value > 34 else 0)
            mask = ImageChops.multiply(alpha, foreground)
            dark = ImageOps.invert(ImageOps.autocontrast(luma))
            logo = Image.merge("RGBA", (dark, dark, dark, mask))
            return logo, mask

        # By night the source's dark ground fades out too, so no square shows behind the mark.
        bright = ImageOps.autocontrast(luma)
        mask = ImageChops.multiply(alpha, bright.point(lambda value: 0 if value < 24 else min(255, (value - 24) * 4)))
        logo = bright.convert("RGBA")
        logo.putalpha(mask)
        return logo, mask

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_title_logo():
        path = os.path.join(PLUGIN_DIR, TITLE_LOGO_FILE)
        if not os.path.isfile(path):
            return None
        try:
            return Image.open(path).convert("RGBA")
        except Exception as exc:
            logger.warning("Could not load LiveRadar title logo %s: %s", path, exc)
            return None

    @staticmethod
    def _live_backdrop_name(live_count):
        return next(name for name, least, _filename in LIVE_BACKDROP_FILES if live_count >= least)

    @staticmethod
    @decoded_art_cache(maxsize=len(LIVE_BACKDROP_FILES))
    def _load_live_backdrop(name):
        filename = next(filename for key, _least, filename in LIVE_BACKDROP_FILES if key == name)
        path = os.path.join(PLUGIN_DIR, filename)
        if not os.path.isfile(path):
            return None
        try:
            with Image.open(path) as source:
                return source.convert("RGB")
        except Exception as exc:
            logger.warning("Could not load LiveRadar backdrop %s: %s", path, exc)
            return None

    def _paint_live_backdrop(self, image, live_count, theme):
        """Tint the page with the scene for how busy the room is; returns the painted page, or None."""
        art = self._load_live_backdrop(self._live_backdrop_name(live_count))
        if art is None:
            return None
        share = LIVE_BACKDROP_SHARE["dark" if theme.get("mode") == "dark" else "light"]
        scene = art if art.size == image.size else ImageOps.fit(art, image.size, method=self._resampling_filter())
        backdrop = Image.blend(Image.new("RGB", image.size, theme["bg"]), scene, share)
        image.paste(backdrop)
        return backdrop

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_title_wordmark():
        path = os.path.join(PLUGIN_DIR, TITLE_WORDMARK_FILE)
        if not os.path.isfile(path):
            return None
        try:
            return Image.open(path).convert("RGBA")
        except Exception as exc:
            logger.warning("Could not load LiveRadar title wordmark %s: %s", path, exc)
            return None

    @staticmethod
    @lru_cache(maxsize=len(SECTION_TITLE_WORDMARK_FILES))
    def _load_section_title_wordmark(title):
        filename = SECTION_TITLE_WORDMARK_FILES.get(str(title or "").upper())
        if not filename:
            return None
        path = os.path.join(PLUGIN_DIR, filename)
        if not os.path.isfile(path):
            return None
        try:
            return Image.open(path).convert("RGBA")
        except Exception as exc:
            logger.warning("Could not load LiveRadar section title wordmark %s: %s", path, exc)
            return None

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_header_art():
        path = os.path.join(PLUGIN_DIR, HEADER_ART_FILE)
        if not os.path.isfile(path):
            return None
        try:
            return Image.open(path).convert("RGBA")
        except Exception as exc:
            logger.warning("Could not load LiveRadar header art %s: %s", path, exc)
            return None

    def _draw_pill(self, draw, box, text, font, fill, ink, outline):
        self._rounded_rectangle(draw, box, radius=6, fill=fill, outline=outline, width=1)
        left, top, right, bottom = box
        text_w = draw.textlength(text, font=font)
        text_h = self._line_height(font)
        draw.text(
            (left + (right - left - text_w) / 2, top + (bottom - top - text_h) / 2 - 1),
            text,
            fill=ink,
            font=font,
        )

    @staticmethod
    @lru_cache(maxsize=16)
    def _load_platform_icon_asset(platform_key):
        path = PLATFORM_ICON_FILES.get(str(platform_key or "").strip().lower())
        if not path or not os.path.isfile(path):
            return None
        try:
            with Image.open(path) as source:
                return source.convert("RGBA").copy()
        except Exception as exc:
            logger.warning("LiveRadar platform icon unavailable for %s: %s", platform_key, exc)
            return None

    @staticmethod
    @lru_cache(maxsize=8)
    def _load_status_icon_asset(kind):
        path = STATUS_ICON_FILES.get(str(kind or "").strip().lower())
        if not path or not os.path.isfile(path):
            return None
        try:
            with Image.open(path) as source:
                return source.convert("RGBA").copy()
        except Exception as exc:
            logger.warning("LiveRadar status icon unavailable for %s: %s", kind, exc)
            return None

    def _draw_platform_badge(self, image, draw, box, platform_key, fill, ink, outline):
        left, top, right, bottom = [int(v) for v in box]
        width = max(1, right - left)
        height = max(1, bottom - top)
        key = str(platform_key or "").strip().lower()
        asset = self._load_platform_icon_asset(key)
        if asset is not None:
            fitted = ImageOps.contain(
                asset.copy(),
                (width, height),
                method=self._resampling_filter(),
            )
            paste_x = left + (width - fitted.width) // 2
            paste_y = top + (height - fitted.height) // 2
            image.paste(fitted, (paste_x, paste_y), fitted)
            return left
        self._rounded_rectangle(
            draw,
            (left, top, right, bottom),
            radius=max(4, min(width, height) // 3),
            fill=fill,
            outline=outline,
            width=1,
        )
        icon_box = (
            left + max(3, width // 6),
            top + max(3, height // 5),
            right - max(3, width // 6),
            bottom - max(3, height // 5),
        )
        if key == "bilibili":
            self._draw_bilibili_mark(draw, icon_box, ink)
        elif key == "douyu":
            self._draw_douyu_mark(draw, icon_box, ink)
        elif key == "twitch":
            self._draw_twitch_mark(draw, icon_box, ink)
        else:
            self._draw_platform_initials(draw, (left, top, right, bottom), key, ink)
        return left

    def _draw_bilibili_mark(self, draw, box, ink):
        left, top, right, bottom = [int(v) for v in box]
        width = max(1, right - left)
        height = max(1, bottom - top)
        line_w = max(1, min(width, height) // 7)
        body_top = top + max(2, height // 5)
        radius = max(1, min(width, height) // 5)
        self._rounded_rectangle(draw, (left, body_top, right, bottom), radius=radius, fill=None, outline=ink, width=line_w)
        draw.line((left + width * 0.28, body_top, left + width * 0.12, top), fill=ink, width=line_w)
        draw.line((right - width * 0.28, body_top, right - width * 0.12, top), fill=ink, width=line_w)
        eye_r = max(1, min(width, height) // 10)
        cy = body_top + (bottom - body_top) * 0.53
        for cx in (left + width * 0.36, right - width * 0.36):
            draw.ellipse((cx - eye_r, cy - eye_r, cx + eye_r, cy + eye_r), fill=ink)

    def _draw_douyu_mark(self, draw, box, ink):
        left, top, right, bottom = [int(v) for v in box]
        width = max(1, right - left)
        height = max(1, bottom - top)
        line_w = max(1, min(width, height) // 7)
        cy = top + height * 0.5
        tail_w = max(3, int(width * 0.24))
        body = (left + tail_w, top + height * 0.18, right, bottom - height * 0.18)
        draw.polygon(
            [
                (left, cy),
                (left + tail_w + 1, top + height * 0.22),
                (left + tail_w + 1, bottom - height * 0.22),
            ],
            fill=ink,
        )
        draw.ellipse(body, outline=ink, width=line_w)
        eye_r = max(1, min(width, height) // 10)
        eye_x = right - width * 0.22
        eye_y = cy - height * 0.08
        draw.ellipse((eye_x - eye_r, eye_y - eye_r, eye_x + eye_r, eye_y + eye_r), fill=ink)

    def _draw_twitch_mark(self, draw, box, ink):
        left, top, right, bottom = [int(v) for v in box]
        width = max(1, right - left)
        height = max(1, bottom - top)
        line_w = max(1, min(width, height) // 7)
        notch = max(2, width // 5)
        bubble = [
            (left, top),
            (right, top),
            (right, bottom - notch),
            (left + width * 0.58, bottom - notch),
            (left + width * 0.42, bottom),
            (left + width * 0.42, bottom - notch),
            (left, bottom - notch),
            (left, top),
        ]
        draw.line(bubble, fill=ink, width=line_w, joint="curve")
        eye_top = top + height * 0.34
        eye_bottom = top + height * 0.68
        for cx in (left + width * 0.42, left + width * 0.62):
            draw.line((cx, eye_top, cx, eye_bottom), fill=ink, width=line_w)

    def _draw_platform_initials(self, draw, box, platform_key, ink):
        left, top, right, bottom = [int(v) for v in box]
        short = PLATFORMS.get(platform_key, {}).get("short") or str(platform_key or "")[:2].upper()
        font = self._fit_font(draw, short, max(8, right - left - 6), 8, 6, "bold")
        text_w = draw.textlength(short, font=font)
        text_h = self._line_height(font)
        draw.text((left + (right - left - text_w) / 2, top + (bottom - top - text_h) / 2 - 1), short, fill=ink, font=font)

    def _draw_icon_badge(self, image, draw, box, kind, fill, ink, outline):
        left, top, right, bottom = [int(v) for v in box]
        if kind == "superfav":
            # Its rays ring the star, so it is drawn larger: its star matches the plain one in the
            # same slot and the rays reach a little past it.
            grow_x = round((right - left) * (SUPERFAV_BADGE_SCALE - 1) / 2)
            grow_y = round((bottom - top) * (SUPERFAV_BADGE_SCALE - 1) / 2)
            left, top, right, bottom = left - grow_x, top - grow_y, right + grow_x, bottom + grow_y
        size = max(1, min(right - left, bottom - top))
        asset = self._load_status_icon_asset(kind)
        if asset is not None:
            fitted = ImageOps.contain(
                asset.copy(),
                (
                    max(1, right - left),
                    max(1, bottom - top),
                ),
                method=self._resampling_filter(),
            )
            paste_x = left + (right - left - fitted.width) // 2
            paste_y = top + (bottom - top - fitted.height) // 2
            image.paste(fitted, (paste_x, paste_y), fitted)
            return left
        self._rounded_rectangle(
            draw,
            (left, top, right, bottom),
            radius=max(4, size // 4),
            fill=fill,
            outline=outline,
            width=1,
        )
        cx = left + (right - left) / 2
        cy = top + (bottom - top) / 2
        if kind == "live":
            dot_r = max(2, size // 7)
            draw.ellipse((cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r), fill=ink)
            arc_pad = max(3, size // 4)
            arc_box = (left + arc_pad, top + arc_pad - 1, right - arc_pad, bottom - arc_pad + 1)
            draw.arc(arc_box, start=290, end=70, fill=ink, width=max(1, size // 14))
        elif kind in ("fav", "superfav"):
            draw.polygon(self._star_points(cx, cy, size * 0.33, size * 0.15), fill=ink)
        return left

    @staticmethod
    def _star_points(cx, cy, outer_radius, inner_radius):
        points = []
        for index in range(10):
            radius = outer_radius if index % 2 == 0 else inner_radius
            angle = -math.pi / 2 + index * math.pi / 5
            points.append((cx + math.cos(angle) * radius, cy + math.sin(angle) * radius))
        return points

    @staticmethod
    def _brand_line(card, default):
        """Card border colour: the platform's main brand colour, else the theme line."""
        return PLATFORM_BRAND_COLORS.get(card.get("platform"), default)

    def _avatar_platform_colour(self, card):
        """The brand colour a live streamer's avatar wears with its platform icon; none for a card
        that is not live or a platform without a brand colour or an official icon."""
        platform = card.get("platform")
        if card.get("status") != "live" or self._load_platform_icon_asset(platform) is None:
            return None
        return PLATFORM_BRAND_COLORS.get(platform)

    def _card_palette(self, status, theme):
        if status == "live":
            return theme["live_fill"], theme["live_ink"], theme["live_muted"], theme["live_line"]
        if status == "replay":
            return theme["replay_fill"], theme["ink"], theme["muted"], theme["line"]
        if status == "error":
            return theme["panel"], theme["ink"], theme["muted"], theme["ink"]
        return theme["panel"], theme["ink"], theme["muted"], theme["line"]

    def _status_total_palette(self, status, theme):
        fill = STATUS_TOTAL_FILLS.get(status, theme["panel"])
        section = {"live": "LIVE NOW", "replay": "REPLAY", "offline": "OFFLINE"}.get(status)
        needs_light_ink = status == "error"
        if section:
            # The header key uses exactly the same colour as its section title,
            # including the night palette; black/white type keeps that fill readable.
            fill = comic_art.section_colour(theme, section, fill)
            channels = [channel / 255 for channel in fill]
            luminance = sum((value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4) * weight
                            for value, weight in zip(channels, (0.2126, 0.7152, 0.0722)))
            needs_light_ink = luminance < 0.179
        ink = (255, 255, 255) if needs_light_ink else (0, 0, 0)
        return fill, ink, theme["ink"]

    def _theme(self, settings, device_config):
        settings = settings or {}
        context = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        if context.get("mode") != "night":
            return {
                "mode": "light",
                # The light page is printed comic: cream paper under white cards.
                "comic": True,
                "bg": comic_art.PAPER,
                "ink": (0, 0, 0),
                "muted": (0, 0, 0),
                "line": (0, 0, 0),
                "panel": (255, 255, 255),
                "accent": (0, 0, 0),
                "live_fill": (255, 255, 255),
                "live_ink": (0, 0, 0),
                "live_muted": (0, 0, 0),
                "live_line": (0, 0, 0),
                "replay_fill": (255, 255, 255),
            }
        palette = context["palette"]
        # Immutable scheduler payloads thaw tuples into mutable lists. Pillow's
        # RGB constructors require tuples, so normalize only at this renderer
        # boundary without changing the shared theme-context contract.
        palette = {
            role: tuple(color) if isinstance(color, (list, tuple)) else color
            for role, color in palette.items()
        }
        mode = "dark" if context.get("mode") == "night" else "light"
        panel = palette["panel"]
        accent = palette["accent"]
        replay_fill = tuple(round((surface * 7 + highlight) / 8) for surface, highlight in zip(panel, accent))
        return {
            "mode": mode,
            "comic": True,
            "bg": palette["background"],
            "ink": palette["ink"],
            "muted": palette["muted"],
            "line": palette["rule"],
            "panel": panel,
            "accent": accent,
            "live_fill": panel,
            "live_ink": palette["ink"],
            "live_muted": palette["ink"] if mode == "light" else palette["muted"],
            "live_line": palette["ink"] if mode == "light" else accent,
            "replay_fill": replay_fill,
        }

    def _parse_rooms(self, settings, use_default_text=True):
        json_rooms = self._parse_rooms_json(settings.get("roomsJson"))
        raw_text = settings.get("roomsText")
        text_rooms = (
            self._parse_rooms_text(raw_text)
            if use_default_text or (raw_text is not None and str(raw_text).strip())
            else []
        )
        rooms = json_rooms or text_rooms
        seen = set()
        unique = []
        for room in rooms:
            platform = str(room.get("platform") or "").strip().lower()
            room_id = str(room.get("id") or room.get("roomId") or room.get("channel") or "").strip()
            if platform not in PLATFORMS or not room_id:
                continue
            key = (platform, room_id)
            if key in seen:
                continue
            seen.add(key)
            unique.append(
                {
                    "platform": platform,
                    "id": room_id,
                    "label": str(room.get("label") or room.get("name") or room.get("owner") or "").strip(),
                    "isFav": self._bool_setting(room.get("isFav") or room.get("favorite") or room.get("fav"), False)
                    or self._favorite_priority(platform, room_id) is not None,
                }
            )
        return unique

    def _parse_rooms_json(self, raw):
        if not raw or not str(raw).strip():
            return []
        try:
            data = json.loads(str(raw))
        except json.JSONDecodeError:
            return []
        if isinstance(data, list):
            return data
        if not isinstance(data, dict):
            return []
        for key in ("rooms", "streamers", "pro_monitored_rooms", "monitoredRooms"):
            value = data.get(key)
            if isinstance(value, list):
                return value
        return []

    def _parse_rooms_text(self, raw):
        text = str(raw or DEFAULT_ROOMS_TEXT)
        rooms = []
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = self._split_room_line(line)
            if len(parts) < 2:
                continue
            platform = parts[0].strip().lower()
            room_id = parts[1].strip()
            label = ""
            fav_parts = parts[2:]
            if len(parts) >= 3 and not self._is_fav_marker(parts[2]):
                label = parts[2].strip()
                fav_parts = parts[3:]
            fav = any(self._is_fav_marker(part) for part in fav_parts)
            rooms.append({"platform": platform, "id": room_id, "label": label, "isFav": fav})
        return rooms

    @staticmethod
    def _split_room_line(line):
        if "|" in line:
            return [part.strip() for part in line.split("|")]
        if "\t" in line:
            return [part.strip() for part in line.split("\t")]
        if "," in line:
            return [part.strip() for part in line.split(",")]
        if ":" in line:
            first, rest = line.split(":", 1)
            return [first.strip(), rest.strip()]
        return line.split()

    def _write_context(self, cards, generated_at, cache_seconds, from_cache, warning):
        live = [card for card in cards if card["status"] == "live"]
        replay = [card for card in cards if card["status"] == "replay"]
        offline = [card for card in cards if card["status"] == "offline"]
        live_names = [card["owner"] for card in live[:5]]
        summary = (
            f"{len(live)} live: {', '.join(live_names)}"
            if live
            else f"No live streamers; {len(offline)} offline and {len(replay)} replay."
        )
        write_context(
            "live_radar",
            {
                "kind": "stream_status",
                "source": "LiveRadar",
                "summary": summary,
                "live": [self._context_card(card) for card in live],
                "replay": [self._context_card(card) for card in replay],
                "offline_count": len(offline),
                "from_cache": bool(from_cache),
                "warning": warning,
            },
            generated_at=generated_at,
            ttl_seconds=max(120, int(cache_seconds) * 3),
        )

    @staticmethod
    def _context_card(card):
        return {
            "platform": card["platform"],
            "id": card["id"],
            "owner": card["owner"],
            "title": card["title"],
            "heat": card["heat"],
            "is_fav": card["is_fav"],
        }

    def _cache_key(self, rooms, api_url, fetch_avatars):
        raw = json.dumps(
            {
                "schema": CACHE_SCHEMA_VERSION,
                "rooms": rooms,
                "api_url": api_url,
                "fetch_avatars": bool(fetch_avatars),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def _cache_dir(self):
        return self.cache_dir(leaf="cache", create=True)

    def _cache_path(self, cache_key):
        return self._cache_dir() / f"{cache_key}.json"

    def _cover_cache_path(self, url):
        digest = hashlib.sha256(str(url).encode("utf-8")).hexdigest()[:24]
        # Kept as JPEG: a dozen snapshots are rewritten on every refresh.
        return self._cache_dir() / f"cover_{digest}.jpg"

    def _avatar_cache_path(self, url):
        digest = hashlib.sha256(str(url).encode("utf-8")).hexdigest()[:24]
        return self._cache_dir() / f"avatar_{digest}.png"

    @staticmethod
    def _cover_cache_seconds(card, snapshot_cache_seconds):
        """How long this card's cover is reused: the snapshot setting while it is live."""
        seconds = max(30, int(snapshot_cache_seconds or 90))
        if card.get("status") == "live":
            return seconds
        return max(seconds, IDLE_COVER_CACHE_SECONDS)

    def _media_fetcher(self, url, max_bytes, size):
        """Share one allowance across optional snapshots and avatars for this page."""
        context = current_task_context()
        policy = _MEDIA_POLICY.get()
        deadline = policy.deadline

        def remaining():
            if context is not None:
                context.raise_if_cancelled()
            if deadline is None:
                return math.inf
            seconds = deadline - self._status_refresh_now()
            if context is not None:
                seconds = min(seconds, context.remaining_seconds() - MEDIA_RENDER_RESERVE_SECONDS)
            return seconds

        def checkpoint(delay=0):
            seconds = remaining()
            if delay >= seconds:
                raise TimeoutError("LiveRadar media allowance exhausted")
            return seconds

        if remaining() < 1:
            return None

        def fetch():
            # A socket timeout alone bounds neither provider backoff nor a stream
            # that keeps delivering small chunks before each read timeout.
            seconds = checkpoint()
            timeout = 12 if deadline is None else min(4.0, seconds / 2)
            try:
                with DeadlineRetry.guard_retries(checkpoint):
                    response = get_http_session().get(url, timeout=timeout, headers=self._cover_headers(url), stream=True)
                # The JPEG decoder selects its draft scale before EXIF rotation.
                with measured_image_response(
                    response, limits=ImageLimits(max_bytes=max_bytes), draft_size=(min(size),) * 2,
                    checkpoint=checkpoint,
                ) as source:
                    checkpoint()
                    source.thumbnail(policy.thumbnail_bounds(source, size), self._resampling_filter())
                    checkpoint()
                    return source.convert("RGB")
            except Exception:
                # A network error racing with cancellation must not create a negative cache entry.
                if context is not None:
                    context.raise_if_cancelled()
                raise

        return fetch

    def _load_cover_source(self, url, cache_seconds):
        url = str(url or "").strip()
        if not url:
            return None

        # Kick keeps a channel's snapshot at one fixed address, which answers 404 until
        # the stream that just started has produced a picture. A missing snapshot is
        # therefore asked for again as soon as any other failed one.
        # A cover that could not be fetched again is shown for ten more minutes: counted
        # from its download for a live snapshot, from its expiry for a long-kept one.
        ttl = max(30, int(cache_seconds or 90))
        max_stale = COVER_STALE_SECONDS + (ttl if ttl >= IDLE_COVER_CACHE_SECONDS else 0)
        return cached_resource_image(
            self._cover_cache_path(url), self._media_fetcher(url, COVER_MAX_BYTES, COVER_MAX_SIZE),
            ttl=ttl, label="live_snapshots",
            read_only=_MEDIA_POLICY.get().read_only, max_stale=max_stale,
            retry_seconds=COVER_RETRY_SECONDS, missing_retry_seconds=COVER_RETRY_SECONDS,
        )

    def _load_avatar_source(self, url, cache_seconds=AVATAR_CACHE_SECONDS):
        url = str(url or "").strip()
        if not url:
            return None

        return cached_resource_image(
            self._avatar_cache_path(url), self._media_fetcher(url, AVATAR_MAX_BYTES, AVATAR_MAX_SIZE),
            ttl=max(300, int(cache_seconds or AVATAR_CACHE_SECONDS)), label="live_avatars",
            read_only=_MEDIA_POLICY.get().read_only,
        )

    def _maintain_resource_images(self, cards):
        cover_paths = [self._cover_cache_path(card["cover"]) for card in cards if card.get("cover")]
        avatar_paths = [self._avatar_cache_path(card["avatar"]) for card in cards if card.get("avatar")]
        prune_resource_images(self._cache_dir(), prefixes=("cover_",),
                              max_files=96, max_bytes=48 * 1024 * 1024,
                              max_age=IDLE_COVER_CACHE_SECONDS, label="live_snapshots", protected=cover_paths)
        prune_resource_images(self._cache_dir(), prefixes=("avatar_",),
                              max_files=256, max_bytes=24 * 1024 * 1024,
                              max_age=90 * 24 * 3600, label="live_avatars", protected=avatar_paths)

    @staticmethod
    def _cover_headers(url):
        headers = dict(COVER_HEADERS)
        lower = str(url or "").lower()
        if "hdslb.com" in lower or "bilibili" in lower:
            headers["Referer"] = "https://live.bilibili.com/"
        elif "douyucdn" in lower or "douyu" in lower:
            headers["Referer"] = "https://www.douyu.com/"
        elif "ttvnw.net" in lower or "jtvnw.net" in lower or "twitch" in lower:
            headers["Referer"] = "https://www.twitch.tv/"
        elif "kick.com" in lower:
            headers["Referer"] = "https://kick.com/"
        return headers

    def _read_cache(self, cache_key):
        try:
            path = self._cache_path(cache_key)
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not read LiveRadar cache: %s", exc)
        return {}

    def _read_cache_read_only(self, cache_key):
        try:
            path = self.cache_dir(leaf="cache", create=False) / f"{cache_key}.json"
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning(
                "Could not inspect LiveRadar cache for live refresh: %s",
                exc.__class__.__name__,
            )
        return {}

    def _write_cache(self, cache_key, data):
        path = self._cache_path(cache_key)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _sort_cards(cards):
        return sorted(
            cards,
            key=lambda card: (
                STATUS_RANK.get(card["status"], 9),
                0 if LiveRadar._is_top_favorite(card.get("platform"), card.get("id")) else 1,
                0 if card.get("is_fav") else 1,
                card.get("favorite_rank") if card.get("favorite_rank") is not None else 9999,
                -int(card.get("heat") or 0),
                str(card.get("owner") or "").lower(),
            ),
        )

    @staticmethod
    def _favorite_priority(platform, room_id):
        return FAVORITE_PRIORITY.get((str(platform or "").lower(), str(room_id or "")))

    @staticmethod
    def _is_top_favorite(platform, room_id):
        return (str(platform or "").lower(), str(room_id or "")) in TOP_FAVORITE_ROOMS

    @staticmethod
    def _fav_icon_kind(card):
        """Mr.Quin's rooms wear the super-favourite star; every other favourite the plain one."""
        return "superfav" if LiveRadar._is_top_favorite(card.get("platform"), card.get("id")) else "fav"

    @staticmethod
    def _status_kind(status):
        if status.get("isError"):
            return "error"
        if status.get("isLive"):
            return "live"
        if status.get("isReplay"):
            return "replay"
        return "offline"

    @staticmethod
    def _status_label(status):
        return {
            "live": "LIVE",
            "replay": "REPLAY",
            "offline": "OFF",
            "error": "ERR",
        }.get(status, "OFF")

    def _default_status(self, room, is_error=False):
        return {
            "isLive": False,
            "isReplay": False,
            "title": "",
            "owner": room.get("label") or room.get("id") or "",
            "cover": "",
            "avatar": "",
            "heatValue": 0,
            "isError": bool(is_error),
            "startTime": None,
            "platform": room.get("platform"),
            "id": room.get("id"),
        }

    def _offline_title(self, card):
        if card["status"] == "error":
            return "Status temporarily unavailable"
        if card["status"] == "replay":
            return "Replay or loop signal detected"
        return "Offline, waiting for signal"

    def _meta_text(self, card):
        parts = []
        if card["heat"]:
            parts.append(self._format_heat(card["heat"]))
        uptime = self._format_uptime(card.get("start_time"))
        if uptime and card["status"] == "live":
            parts.append(uptime)
        if not parts:
            parts.append(card["id"])
        return "  |  ".join(parts)

    @staticmethod
    def _format_heat(value):
        value = int(value or 0)
        if value >= 1_000_000:
            return f"{value / 1_000_000:.1f}M viewers"
        if value >= 10_000:
            return f"{value / 1000:.0f}K viewers"
        if value >= 1000:
            return f"{value / 1000:.1f}K viewers"
        return f"{value} viewers"

    @staticmethod
    def _format_uptime(start_time):
        try:
            raw = float(start_time)
        except (TypeError, ValueError):
            return ""
        if raw <= 0:
            return ""
        if raw < 946684800000:
            raw *= 1000
        seconds = max(0, int(time.time() - raw / 1000))
        if seconds > 72 * 3600:
            return ""
        hours = seconds // 3600
        minutes = (seconds % 3600) // 60
        if hours:
            return f"{hours}h {minutes:02d}m"
        return f"{minutes}m"

    @staticmethod
    def _safe_int(value, default=0):
        try:
            if value is None or (isinstance(value, float) and math.isnan(value)):
                return default
            return max(0, int(float(value)))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _http_media_url(value):
        value = str(value or "").strip()
        if not value:
            return ""
        try:
            parsed = urlsplit(value)
        except ValueError:
            return ""
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            return ""
        return value

    @staticmethod
    def _bool_setting(value, default=False):
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "yes", "on", "fav", "favorite"}

    @staticmethod
    def _is_fav_marker(value):
        return str(value or "").strip().lower() in {"1", "true", "yes", "on", "fav", "favorite", "star"}

    @staticmethod
    def _int_setting(settings, key, default, minimum, maximum):
        try:
            value = int(settings.get(key, default))
        except (TypeError, ValueError):
            value = default
        return max(minimum, min(maximum, value))

    @staticmethod
    def _font(size, weight="normal"):
        return readable_font(size, weight)

    @staticmethod
    def _line_height(font):
        bbox = font.getbbox("Ag") if hasattr(font, "getbbox") else (0, 0, 8, 12)
        return max(1, bbox[3] - bbox[1])

    @staticmethod
    def _glyph_extent(font):
        """Top and bottom of a mixed Latin/CJK line's ink, relative to its draw origin."""
        bbox = font.getbbox("Ag中") if hasattr(font, "getbbox") else (0, 0, 8, 12)
        return bbox[1], bbox[3]

    def _fit_font(self, draw, text, max_width, start_size, min_size, weight="normal"):
        size = int(start_size)
        min_size = int(min_size)
        while size > min_size:
            font = self._font(size, weight)
            if draw.textlength(str(text or ""), font=font) <= max_width:
                return font
            size -= 1
        return self._font(min_size, weight)

    @staticmethod
    def _resampling_filter():
        return getattr(Image, "Resampling", Image).LANCZOS

    @staticmethod
    def _clean_text(value):
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        cleaned = []
        for ch in text:
            category = unicodedata.category(ch)
            if category.startswith("C"):
                continue
            if ord(ch) > 0xFFFF:
                if cleaned and cleaned[-1] != " ":
                    cleaned.append(" ")
                continue
            if category.startswith("S") and ch not in {"$", "%", "#", "+", "-", "*"}:
                if cleaned and cleaned[-1] != " ":
                    cleaned.append(" ")
                continue
            cleaned.append(ch)
        return re.sub(r"\s+", " ", "".join(cleaned)).strip()

    def _wrap_text(self, draw, text, font, max_width, max_lines):
        text = self._clean_text(text)
        if not text:
            return []
        tokens = text.split(" ") if " " in text else list(text)
        lines = []
        current = ""
        separator = " " if " " in text else ""
        for token in tokens:
            candidate = token if not current else current + separator + token
            if draw.textlength(candidate, font=font) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = token
            else:
                lines.append(self._fit_text(draw, token, font, max_width))
                current = ""
            if len(lines) >= max_lines:
                return lines[:max_lines]
        if current and len(lines) < max_lines:
            lines.append(self._fit_text(draw, current, font, max_width))
        return lines[:max_lines]

    def _fit_wrapped_text(self, draw, text, max_width, max_height, max_lines, start_size, min_size, weight="normal"):
        text = self._clean_text(text)
        if not text or max_width <= 0 or max_height <= 0:
            return self._font(min_size, weight), []
        for size in range(int(start_size), int(min_size) - 1, -1):
            font = self._font(size, weight)
            lines = self._wrap_text(draw, text, font, max_width, max_lines)
            if not lines:
                continue
            line_h = self._line_height(font) + 1
            if line_h * len(lines) - 1 <= max_height:
                return font, lines
        font = self._font(min_size, weight)
        if self._line_height(font) <= max_height:
            return font, self._wrap_text(draw, text, font, max_width, 1)
        return font, []

    @staticmethod
    def _fit_text(draw, text, font, max_width):
        text = str(text or "")
        if draw.textlength(text, font=font) <= max_width:
            return text
        output = ""
        for ch in text:
            if draw.textlength(output + ch, font=font) > max_width:
                break
            output += ch
        return output.rstrip()

    @staticmethod
    def _draw_text_right(draw, text, right_x, y, font, fill):
        text_w = draw.textlength(text, font=font)
        draw.text((right_x - text_w, y), text, fill=fill, font=font)

    @staticmethod
    def _rounded_rectangle(draw, box, radius=8, fill=None, outline=None, width=1):
        try:
            draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)
        except AttributeError:
            draw.rectangle(box, fill=fill, outline=outline, width=width)
