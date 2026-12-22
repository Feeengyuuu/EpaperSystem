from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageChops, ImageDraw, ImageOps
from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.cover_gallery import SOURCE_LOGO_DIR
from plugins.base_plugin.presentation import PresentationMode
from plugins.base_plugin.render_provenance import (
    SourceProvenance,
    attach_source_provenance,
)
from runtime.refresh_contracts import TaskCancelled
from utils.decoded_art import decoded_art_cache
from utils.doodle_backdrop import paint_doodles
from utils.local_wordmark import load_source_logo
from utils.picture_grounds import cut_flat_ground
from utils.space_typography import MixedDraw, space_font, space_type_scope, scoped_space_font
from utils.cache_manager import CacheBudget
from utils.http_client import HttpStatusError, get_http_session
from utils.safe_image import safe_open_image
from utils.app_utils import (
    bounded_int,
    coerce_bool,
    get_available_font_names,
    get_base_ui_font,
    get_font,
)

from . import launch_photo
from .launch_sites import MARK_GAP, site_mark
from .market_style import BRAND_FADE_HEIGHT, market_background_color, market_header_palette, market_palette
from .sources import (
    LAUNCH_GRACE, _parse_time, _upload_url, _utc, coarse_date_label, fetch_launches, fetch_market_events, fetch_previous_launches, fetch_space_events,
    fetch_space_news,
)
from .source_footer import draw_footer


logger = logging.getLogger(__name__)

PLUGIN_ID = "orbital_signal"
DEFAULT_FONT = "Microsoft YaHei"
WORDMARK_ASSET_PATH = Path(__file__).with_name("assets") / "orbital-signal-wordmark.png"
# Polymarket's logo (Wikimedia Commons, public domain) heading the market columns.
POLYMARKET_LOGO_PATH = Path(__file__).with_name("assets") / "polymarket-logo.png"
POLYMARKET_LOGO_HEIGHT = 26
CACHE_SCHEMA = "orbital-signal-v1"
# Sources for which an empty list is a real answer (no spaceflight event dated to the day ahead).
SOURCES_EMPTY_OK = frozenset({"events"})
SOURCE_STATES = {"live", "fresh_cache", "stale_cache", "fixture"}
LAUNCH_PHOTO_CACHE_BUDGET = CacheBudget(
    30 * 24 * 60 * 60,
    24,
    48 * 1024 * 1024,
)
# Team logos, league icons and event art for the market columns (each at most 128 px).
MARKET_MARK_CACHE_BUDGET = CacheBudget(30 * 24 * 60 * 60, 96, 8 * 1024 * 1024)
# A matchup's two logos (px tall at most), the league icon in its chip and the leader's logo by
# its name. The matchup stands mid-art, MATCHUP_PAD round each logo.
MATCHUP_LOGO, LEAGUE_ICON, LEADER_LOGO = 38, 14, 14
LEAGUE_ICON_PAPER = (255, 252, 244)
# A market without a league takes its subject's own mark on its tag, with the subject's short
# name where a game has its league's: (the words in the market's title, mark, name). The marks
# are the Federal Reserve's seal and Bitcoin's logo (the shared source logos, which the odds
# page prints too), Ethereum's, and a party's for a market that names it (assets/topics,
# tools/build_source_logos.py). A title that names two of them takes none.
TOPIC_MARK_DIR = Path(__file__).with_name("assets") / "topics"
SHARED_TOPIC_MARKS = frozenset({"fed", "bitcoin"})
TOPIC_MARKS = (
    (re.compile(r"\bfed\b|\bfomc\b|\bfederal reserve\b", re.IGNORECASE), "fed", "FED"),
    (re.compile(r"\bbitcoin\b|\bbtc\b", re.IGNORECASE), "bitcoin", "BTC"),
    (re.compile(r"\bethereum\b|\beth\b", re.IGNORECASE), "ethereum", "ETH"),
    (re.compile(r"\brepublicans?\b|\bgop\b", re.IGNORECASE), "gop", "GOP"),
    (re.compile(r"\bdemocrat(?:ic|s)?\b", re.IGNORECASE), "democratic_party", "DEM"),
)
MATCHUP_PAD = 4
# Under the art a matchup reads like a scoreboard in the question's band: one row per team (its
# colour bar, crest and name, the names flush left as a centred block), a hairline between them
# carrying a small VS. Rows are MATCHUP_ROW px tall, the divider MATCHUP_DIVIDER.
MATCHUP_ROW, MATCHUP_DIVIDER, MATCHUP_CREST, MATCHUP_BAR = 17, 11, 15, 3
# A team name too long for its row first drops a generic word ("Bilibili Gaming" -> "BILIBILI").
TEAM_NAME_GENERIC_WORDS = frozenset({"GAMING", "ESPORTS", "E-SPORTS", "TEAM", "CLUB", "FC", "CF", "SC"})
# Each market column is themed by its event's art: kept at EVENT_ART_SIDE px, laid ART_H px tall
# across the column's top without its own ground, its lowest ART_FADE share fading into the paper;
# the question is printed over the fade, haloed in the paper colour. The leading option shows its picture (Polymarket's own,
# its team's logo, or for a person their Wikipedia portrait) in a LEADER_AVATAR px disc by its name.
EVENT_ART_SIDE, ART_H, ART_FADE = 220, 120, 0.55
# Art whose edge is at least ART_GROUND_SHARE one colour stands on a flat ground, which is cut away
# (the figure then keeps ART_FIGURE_PAD px clear of the column's sides); a photograph instead fills
# its column from side to side, cut straight at both.
ART_GROUND_SHARE, ART_FIGURE_PAD = 0.8, 5
LEADER_AVATAR = 26
WIKI_SUMMARY_URL = "https://en.wikipedia.org/api/rest_v1/page/summary/{title}"
WIKI_USER_AGENT = "InkyPi OrbitalSignal/1.0 (https://github.com/Feeengyuuu/EpaperSystem)"
PORTRAIT_STATE = "leader_portraits.json"
PORTRAIT_DAYS, PORTRAIT_MISS_DAYS = 30, 7
# A Wikipedia summary counts as a person's portrait only with one of these in its description.
PERSON_HINT = re.compile(r"\(born \d{4}\)|footballer|player|politician|president|minister|singer|rapper|actor|actress|"
                         r"businessman|businesswoman|coach|driver|boxer|athlete|candidate|leader", re.IGNORECASE)

# Mission-control layout: the launch side with a photo, flip-clock countdown,
# fact grid and launch timeline; the market side with three gauge columns.
LAUNCH_SPLIT_X = 462
# The launch photo runs from the panel's left edge and the header's rule down to the fact grid's
# hairline, and over its last PHOTO_FADE px melts into the paper, where the text column begins.
PHOTO_BOX = (0, 58, 146, 284)
PHOTO_FADE = 42
# The launch panel's rows in px below its top: the NEXT LAUNCH tag, the countdown, the rocket,
# the mission, the local time (the site 20 px under it), the fact grid's two rows and the timeline.
TAG_ROW, CLOCK_ROW, ROCKET_ROW, MISSION_ROW, WHEN_ROW = 10, 40, 114, 150, 178
FACT_ROWS, TIMELINE_ROW = (234, 266), 298
# The fact grid's four columns as shares of its width; every cell is a label over its value.
FACT_COLUMNS = (0.28, 0.25, 0.21, 0.26)
FACT_GUTTER = 10
# Quiet launch doodles (rockets, gantries, fairings, trajectories) in the page's blue under the
# launch panel, and each coming launch's provider logo under its stop, this tall at most.
LAUNCH_DOODLES = Path(__file__).with_name("assets") / "doodles" / "launch.png"
# The markets panel has its own (ballot boxes, charts, coins, dice, gauges) in Polymarket blue; the
# three markets stand straight on them, set apart by hairlines from the art's top to the facts' foot.
MARKET_DOODLES = Path(__file__).with_name("assets") / "doodles" / "markets.png"
# A wordmark stands TIMELINE_LOGO_HEIGHT tall; a badge (narrower than 3.5:1) TIMELINE_BADGE_HEIGHT,
# with the provider's short name after it, since a badge says little alone at this size.
TIMELINE_LOGO_HEIGHT, TIMELINE_BADGE_HEIGHT = 11, 13
# Launch Library 2 allows 15 anonymous requests an hour: the coming events are asked every four
# hours and the latest results every two, beside the launches' own hourly refresh.
EVENTS_TTL_MINUTES, PREVIOUS_TTL_MINUTES = 240, 120
# Where an event happens, in the few letters a timeline stop has room for.
EVENT_PLACES = {"international space station": "ISS", "tiangong space station": "TIANGONG"}
RESULT_COLORS = {"success": "green", "failure": "red", "partial": "orange"}
FLIP_CARD = (34, 58)
# A market column from top to bottom, in px below the market panel's top: the event art, the
# question (QUESTION_LINES lines at most), the league tag, the dial's centre, the leader, the
# probability and the facts table, whose rows end at MARKET_COLUMNS_HEIGHT.
ART_TOP, QUESTION_TOP, TAG_TOP, GAUGE_Y, LEADER_Y, PERCENT_Y, FACTS_TOP = 44, 141, 188, 250, 262, 288, 330
QUESTION_LINES, QUESTION_LINE = 3, 15
MARKET_COLUMNS_HEIGHT = 380
# The market facts' icons (volume, heat, end) and table rows in px.
MARKET_FACT_ICON, MARKET_FACT_ROW = 13, 15
# The heat dials (radius in px), drawn this many times larger and then scaled down.
GAUGE_RADIUS, GAUGE_SCALE = 31, 4
# A league name too long for its market's tag gives way to its usual short form.
LEAGUE_SHORT_NAMES = {
    "COLLEGE FOOTBALL": "NCAAF", "NCAA FOOTBALL": "NCAAF", "COLLEGE BASKETBALL": "NCAAB",
    "NCAA BASKETBALL": "NCAAB", "PREMIER LEAGUE": "EPL", "ENGLISH PREMIER LEAGUE": "EPL",
    "CHAMPIONS LEAGUE": "UCL", "UEFA CHAMPIONS LEAGUE": "UCL", "EUROPA LEAGUE": "UEL",
    "UEFA EUROPA LEAGUE": "UEL", "MAJOR LEAGUE BASEBALL": "MLB", "MAJOR LEAGUE SOCCER": "MLS",
    "FORMULA 1": "F1", "FORMULA ONE": "F1", "NATIONAL HOCKEY LEAGUE": "NHL",
    "NATIONAL FOOTBALL LEAGUE": "NFL", "NATIONAL BASKETBALL ASSOCIATION": "NBA",
    "DOTA 2": "DOTA", "COUNTER-STRIKE": "CS2", "VALORANT": "VAL", "LEAGUE OF LEGENDS": "LOL",
}
# A market that closes further off than this says the year of its end instead of the day: a day and
# month alone read as the next such date.
MARKET_END_DAYS = 330
CATEGORY_COLORS = {"ECONOMY": "blue", "SPORT": "orange", "MATCH": "orange", "POLITICS": "red",
                   "CRYPTO": "orange", "TECH": "green"}
# Fact-grid art: two-tone icons (black shapes take the ink, orange accents the page orange),
# launch providers' official logos by Launch Library agency id, and pad country flags.
# Logos whose own colours vanish on one paper show there as a one-ink silhouette, as a brand's
# reversed artwork would: dark wordmarks by night, white-lettered ones by day (Launch Library ids).
PROVIDER_LOGO_SILHOUETTE = {
    "night": frozenset({17, 37, 96, 98, 115, 121, 124, 141, 257, 259, 265, 272, 1040}),
    "day": frozenset({147, 1021}),
}
ICON_DIR = Path(__file__).with_name("assets") / "icons"
PROVIDER_LOGO_DIR = Path(__file__).with_name("assets") / "providers"
FLAG_DIR = Path(__file__).with_name("assets") / "flags"
ROCKET_LOGO_DIR = Path(__file__).with_name("assets") / "rockets"
# Official rocket and mission marks (assets/rockets, tools/build_orbital_rocket_logos.py):
# (the words in the name, logo key, the height from which the logo's own lettering reads).
# Drawn at least that tall, a mark stands in for those words and only the rest is printed
# (F9 + "BLOCK 5", amazon leo + "(LV-01)"). An emblem that spells nothing (None), or a compact
# mark drawn smaller than that, goes before the whole name (V + "VULCAN VC4S"). A launch
# without a mark keeps its name as text. The same marks serve the headline rows, the header's
# latest results and the timeline.
ROCKET_MARKS = (
    (re.compile(r"\bfalcon heavy\b", re.IGNORECASE), "falcon_heavy", 24),
    (re.compile(r"\bfalcon 9\b", re.IGNORECASE), "falcon9", 24),
    (re.compile(r"\belectron\b", re.IGNORECASE), "electron", 9),
    (re.compile(r"\bneutron\b", re.IGNORECASE), "neutron", 9),
    (re.compile(r"\bvulcan\b", re.IGNORECASE), "vulcan", None),
    (re.compile(r"\batlas v\b", re.IGNORECASE), "atlas", None),
    (re.compile(r"\b(?:sls|space launch system)\b", re.IGNORECASE), "sls", 8),
    (re.compile(r"\bh3\b", re.IGNORECASE), "h3", None),
)
MISSION_MARKS = (
    (re.compile(r"\bstarlink\b", re.IGNORECASE), "starlink", None),
    # Amazon's constellation under its present name and its former one.
    (re.compile(r"\b(?:amazon leo|(?:project )?kuiper)\b", re.IGNORECASE), "amazon_leo", 11),
    (re.compile(r"\bussf\b", re.IGNORECASE), "ussf", None),
    (re.compile(r"\bnrol\b", re.IGNORECASE), "nro", None),
    (re.compile(r"\brivada\b", re.IGNORECASE), "rivada", 8),
    (re.compile(r"\bartemis\b", re.IGNORECASE), "artemis", None),
    (re.compile(r"\bstarliner\b", re.IGNORECASE), "starliner", 9),
)
# A mark wider than this many times its height is a wordmark: too small to read, it is left out
# and the name stays text. A narrower one can still stand before the name as an emblem.
EMBLEM_ASPECT = 1.6
# Emblems drawn on their own ground keep their colours by night (the others' dark parts take the ink).
NIGHT_OWN_COLOURS = frozenset({"h3", "nro", "ussf", "artemis"})
# The share of its row a mark stands, where the row's whole height would set its lettering
# against the words beside it: a wordmark of capitals alone stands lower, so its letters match
# theirs; Amazon Leo's lower-case letters (a smile under them) stand taller.
MARK_ROW_SHARE = {"sls": 0.72, "rivada": 0.7, "starliner": 0.85, "amazon_leo": 1.2}
# Line boxes for the rocket and mission rows, and the widest a wordmark may grow on them.
ROCKET_LINE, MISSION_LINE = 34, 20
WORDMARK_MAX_WIDTH = 220
# On the small rows a mark stands this tall: beside the header's latest results, then on the
# timeline's rocket and mission rows. CAPTION_MARK_GAP separates it from the words.
RESULT_MARK, TIMELINE_MARKS, CAPTION_MARK_GAP = 15, (11, 11), 3
# Below this brightness a logo's dark parts would vanish on the night paper; they take the ink.
NIGHT_LOGO_INK_BELOW = 90
FACT_ICON = 22
# The rocket-launch badge that carries the launch date beside the countdown.
LAUNCH_DAY_ICON = 50
FACT_ICONS = {"WINDOW": "clock", "PAD": "tower", "ORBIT": "orbit", "WORLD": "world", "WEATHER": "weather"}
MISSION_ICONS = {
    "communications": "comms", "earth science": "earth", "government/top secret": "classified",
    "human exploration": "human", "tourism": "human", "resupply": "resupply", "test flight": "test",
    "technology": "test", "navigation": "navigation", "astrophysics": "science", "heliophysics": "science",
    "space science": "science", "planetary science": "planetary", "robotic exploration": "planetary",
    "dedicated rideshare": "rideshare",
}
# Mission types too long for a fact cell, in the words a launch broadcast would use.
MISSION_SHORT = {"government/top secret": "CLASSIFIED", "human exploration": "CREWED", "dedicated rideshare": "RIDESHARE",
                 "planetary science": "PLANETARY", "robotic exploration": "ROBOTIC", "communications": "COMMS"}

DAY_PALETTE = {
    "paper": (247, 244, 236),
    "panel": (255, 252, 244),
    "ink": (8, 30, 61),
    "muted": (63, 76, 91),
    "rule": (8, 30, 61),
    "orange": (236, 78, 17),
    "orange_tint": (250, 224, 199),
    "red": (224, 35, 43),
    "blue": (25, 83, 177),
    "green": (18, 123, 67),
    "white": (255, 252, 244),
}

NIGHT_PALETTE = {
    "paper": (12, 23, 40),
    "panel": (23, 37, 58),
    "ink": (247, 241, 221),
    "muted": (202, 210, 219),
    "rule": (214, 220, 226),
    "orange": (255, 133, 50),
    "orange_tint": (92, 50, 32),
    "red": (255, 86, 82),
    "blue": (93, 148, 244),
    "green": (85, 188, 120),
    "white": (26, 42, 64),
}


@lru_cache(maxsize=64)
def _two_tone_icon(name, size, ink, accent):
    """The icon at ``size``: black shapes in ``ink``, orange accents in ``accent`` (orange share = red - blue)."""
    try:
        with safe_open_image(ICON_DIR / f"{name}.png") as source:
            icon = source.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None
    red, _green, blue, alpha = icon.split()
    tinted = Image.composite(Image.new("RGB", icon.size, accent), Image.new("RGB", icon.size, ink),
                             ImageChops.subtract(red, blue))
    tinted.putalpha(alpha)
    return tinted


@decoded_art_cache(maxsize=32)
def _provider_logo(provider_id):
    """The provider's official logo in its own colours, straight on the page."""
    if type(provider_id) is not int:
        return None
    path = PROVIDER_LOGO_DIR / f"{provider_id}.png"
    if not path.is_file():
        return None
    try:
        with safe_open_image(path) as source:
            return source.convert("RGBA")
    except (OSError, ValueError):
        return None


@decoded_art_cache(maxsize=32)
def _rocket_logo(key):
    """An official rocket or mission logo by key, in its own colours."""
    try:
        with safe_open_image(ROCKET_LOGO_DIR / f"{key}.png") as source:
            return source.convert("RGBA")
    except (OSError, ValueError):
        return None


def _name_mark(name, marks, height=None):
    """(logo key, text still to print) for a name whose mark is drawn ``height`` px tall (None:
    tall enough for its lettering to read), or (None, name) when no official mark fits."""
    for pattern, key, spells_from in marks:
        if pattern.search(name):
            spells = spells_from is not None and (height is None or height >= spells_from)
            rest = " ".join(pattern.sub(" ", name).replace("|", " ").split()).strip(" -/") if spells else name
            return key, rest
    return None, name


def _topic_mark(title, size):
    """(official mark contained in ``size`` px, short name) of the one subject a market's title
    names; (None, None) for a title that names none or several, or whose mark is not at hand."""
    found = [(key, name) for pattern, key, name in TOPIC_MARKS if pattern.search(str(title or ""))]
    if len(found) != 1:
        return None, None
    key, name = found[0]
    mark = load_source_logo((SOURCE_LOGO_DIR if key in SHARED_TOPIC_MARKS else TOPIC_MARK_DIR) / f"{key}.png", 64)
    if mark is None:
        return None, None
    return ImageOps.contain(mark, (size, size), method=Image.Resampling.LANCZOS), name


def _short_rocket(name):
    """A rocket's name without its block number (every Falcon 9 flying is a Block 5): the small
    rows name the family, the headline keeps the whole name."""
    return re.sub(r"\s+Block\s+\d+.*$", "", str(name or ""), flags=re.I).strip()


@lru_cache(maxsize=32)
def _flag(country_code):
    code = str(country_code or "").strip().lower()
    if len(code) != 2 or not code.isalpha() or not (FLAG_DIR / f"{code}.png").is_file():
        return None
    try:
        with safe_open_image(FLAG_DIR / f"{code}.png") as source:
            return source.convert("RGB")
    except (OSError, ValueError):
        return None


def _hex_color(value):
    """A team's '#RRGGBB' colour as an RGB tuple, or None when it is missing or malformed."""
    match = re.fullmatch(r"#?([0-9A-Fa-f]{6})", str(value or "").strip())
    return tuple(int(match[1][i:i + 2], 16) for i in (0, 2, 4)) if match else None


class OrbitalSignal(BasePlugin):
    CACHE_SCHEMA = CACHE_SCHEMA

    @staticmethod
    @decoded_art_cache(maxsize=1)
    def _cached_wordmark_source():
        with safe_open_image(WORDMARK_ASSET_PATH) as source:
            wordmark = source.convert("RGBA")
        bounds = wordmark.getchannel("A").getbbox()
        if bounds is None:
            raise ValueError("Orbital Signal wordmark has no visible pixels")
        return wordmark.crop(bounds)

    @staticmethod
    @lru_cache(maxsize=1)
    def _cached_polymarket_logo():
        with safe_open_image(POLYMARKET_LOGO_PATH) as source:
            return source.convert("RGBA")

    def _polymarket_logo(self, height, palette):
        """Polymarket's logo ``height`` px tall in the page's ink (it is a one-colour mark), or None."""
        try:
            logo = self._cached_polymarket_logo()
        except (OSError, ValueError):
            return None
        logo = logo.resize((max(1, round(logo.width * height / logo.height)), int(height)), Image.Resampling.LANCZOS)
        inked = Image.new("RGBA", logo.size, (*palette["ink"][:3], 255))
        inked.putalpha(logo.getchannel("A"))
        return inked

    def _prepare_header_wordmark(self, max_size, palette):
        wordmark = self._cached_wordmark_source().copy()
        wordmark.thumbnail(
            (max(1, int(max_size[0])), max(1, int(max_size[1]))),
            Image.Resampling.LANCZOS,
        )
        recolored = []
        for red, green, blue, alpha in wordmark.get_flattened_data():
            if alpha == 0:
                recolored.append((0, 0, 0, 0))
            elif red > 120 and red > green * 1.2 and red > blue * 1.5:
                recolored.append((*palette["orange"], alpha))
            else:
                recolored.append((*palette["ink"], alpha))
        wordmark.putdata(recolored)
        return wordmark

    def presentation_mode(self, settings):
        return PresentationMode.NO_CHANGE

    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    @staticmethod
    def _panel_boxes(width, height):
        if (width, height) == (800, 480):
            return {
                "header": (0, 0, 800, 58),
                "launch": (0, 58, LAUNCH_SPLIT_X, 448),
                "markets": (LAUNCH_SPLIT_X, 58, 800, 448),
                "footer": (0, 448, 800, 480),
            }
        scale_x = width / 800
        scale_y = height / 480
        return {
            name: tuple(
                round(value * (scale_x if index % 2 == 0 else scale_y))
                for index, value in enumerate(box)
            )
            for name, box in OrbitalSignal._panel_boxes(800, 480).items()
        }

    @staticmethod
    def _palette(settings):
        mode = str((settings or {}).get("themeMode") or "day").casefold()
        resolved = (settings or {}).get("_inkypi_theme") or {}
        mode = str(resolved.get("mode") or mode).casefold()
        return NIGHT_PALETTE if mode == "night" else DAY_PALETTE

    def _font(self, size, bold=False, family=None):
        preferred = scoped_space_font(size, bold)
        if preferred is not None:
            return preferred
        selected = str(family or "").strip() or DEFAULT_FONT
        weight = "bold" if bold else "normal"
        try:
            font = get_font(selected, int(size), weight)
        except (KeyError, OSError, TypeError, ValueError):
            font = None
        if font is None and selected != DEFAULT_FONT:
            try:
                font = get_font(DEFAULT_FONT, int(size), weight)
            except (KeyError, OSError, TypeError, ValueError):
                font = None
        return font or get_base_ui_font(int(size), bold=bold)

    @staticmethod
    def _fit_text(draw, text, font, max_width):
        value = str(text or "").strip()
        if draw.textbbox((0, 0), value, font=font)[2] <= max_width:
            return value
        ellipsis = "..."
        while value and draw.textbbox((0, 0), value + ellipsis, font=font)[2] > max_width:
            value = value[:-1]
        return value.rstrip() + ellipsis if value else ellipsis

    def _fit_font(self, draw, text, max_width, max_size, min_size, family, bold=True):
        value = str(text or "").strip()
        for size in range(int(max_size), int(min_size) - 1, -1):
            font = self._font(size, bold=bold, family=family)
            box = draw.textbbox((0, 0), value, font=font)
            if box[2] - box[0] <= max_width:
                return font
        return self._font(min_size, bold=bold, family=family)

    def _cache_dir(self, create=True):
        return self.cache_dir(
            env_var="ORBITAL_SIGNAL_CACHE_DIR",
            leaf="cache",
            create=create,
            strip=True,
        )

    def _photo_namespace(self):
        return self.managed_cache_namespace(
            self._cache_dir() / "launch_photos",
            LAUNCH_PHOTO_CACHE_BUDGET,
        )

    def _mark_namespace(self):
        return self.managed_cache_namespace(self._cache_dir() / "market_marks", MARKET_MARK_CACHE_BUDGET)

    def _stored_marks(self):
        return launch_photo.CachedArtwork(self._cache_dir(create=False) / "market_marks",
                                          MARKET_MARK_CACHE_BUDGET.max_age_seconds)

    def _hydrate_market_marks(self, market):
        """The market's official marks fetched into the cache: each side's team logo, the league's
        icon and, without a matchup, the event's art. Their cache keys ride along in the row, so a
        theme redraw needs no network."""
        row = dict(market or {})
        namespace = self._mark_namespace()

        def mark(url):
            try:
                return launch_photo.cache_mark(_upload_url(url), namespace, allow_network=True)
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.warning("Orbital Signal market mark unavailable: %s", type(exc).__name__)
                return ""

        teams = [dict(team, mark=mark(team.get("logo")) or mark(team.get("fallback_logo")))
                 for team in row.get("teams") or [] if isinstance(team, dict)]
        row["teams"] = teams
        row["league_mark"] = mark(row.get("league_icon"))
        if not (len(teams) == 2 and all(team["mark"] for team in teams)):
            row["event_mark"] = mark(row.get("event_icon"))
        try:
            row["event_art"] = launch_photo.cache_mark(_upload_url(row.get("event_image") or row.get("event_icon")), namespace,
                                                       allow_network=True, side=EVENT_ART_SIDE)
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("Orbital Signal event art unavailable: %s", type(exc).__name__)
        leader = str(row.get("leader") or "")
        is_team = any(leader.casefold() in {str(team.get(key) or "").casefold() for key in ("name", "alias")}
                      for team in teams)
        portrait = row.get("leader_image") or ("" if is_team else self._leader_portrait_url(leader))
        row["leader_mark"] = mark(portrait) if portrait else ""
        return row

    def _leader_portrait_url(self, name):
        """A person's portrait from their English Wikipedia summary ("" for anything that is not a
        person's page), remembered for PORTRAIT_DAYS (a miss for PORTRAIT_MISS_DAYS)."""
        name = " ".join(str(name or "").split())
        if len(name.split()) < 2 or len(name) > 60:
            return ""
        path = self._cache_dir() / PORTRAIT_STATE
        state = self._read_json(path, {})
        now = time.time()
        known = state.get(name) or {}
        if now - float(known.get("ts") or 0) < (PORTRAIT_DAYS if known.get("url") else PORTRAIT_MISS_DAYS) * 86400:
            return known.get("url") or ""
        url = ""
        try:
            response = get_http_session().get(WIKI_SUMMARY_URL.format(title=quote(name.replace(" ", "_"), safe="")),
                                              headers={"User-Agent": WIKI_USER_AGENT, "Accept": "application/json"},
                                              timeout=(4, 12))
            if response.status_code not in (200, 404):
                # A rate limit or a server error says nothing about the page: ask again next time.
                logger.warning("Orbital Signal portrait lookup returned HTTP %s", response.status_code)
                return ""
            summary = response.json() if response.status_code == 200 else {}
            if (summary.get("type") == "standard" and PERSON_HINT.search(str(summary.get("description") or ""))):
                url = str((summary.get("thumbnail") or {}).get("source") or "")
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("Orbital Signal portrait lookup failed: %s", type(exc).__name__)
            return ""
        state[name] = {"url": url, "ts": now}
        self._write_json(path, {key: value for key, value in state.items()
                                if now - float((value or {}).get("ts") or 0) < PORTRAIT_DAYS * 86400})
        return url

    # The marks decoded for the market column being drawn, by cache key (a team's mark is drawn
    # two or three times in one column); None while no column is being drawn.
    _column_marks = None

    def _decoded_mark(self, key):
        """A cached mark as RGBA or None, decoded once for the column being drawn."""
        memo = self._column_marks
        if memo is None:
            return launch_photo.load_cached_mark(self._stored_marks(), key)
        if key not in memo:
            memo[key] = launch_photo.load_cached_mark(self._stored_marks(), key)
        return memo[key]

    def _market_mark(self, key, size, *, rounded=False):
        """A cached mark contained in ``size`` px (event art cover-cropped to a rounded square)."""
        mark = self._decoded_mark(key) if key else None
        if mark is None:
            return None
        if not rounded:
            box = mark.getchannel("A").getbbox()
            mark = mark.crop(box) if box else mark
            return ImageOps.contain(mark, (size, size), method=Image.Resampling.LANCZOS)
        art = ImageOps.fit(mark.convert("RGB"), (size, size), method=Image.Resampling.LANCZOS).convert("RGBA")
        corner = Image.new("L", (size, size), 0)
        ImageDraw.Draw(corner).rounded_rectangle((0, 0, size - 1, size - 1), radius=max(3, size // 5), fill=255)
        art.putalpha(corner)
        return art

    def _hydrate_primary_launch_photo(self, launch):
        row = dict(launch or {})
        try:
            cached = launch_photo.load_or_acquire_photo(
                row,
                self._photo_namespace(),
                allow_network=True,
            )
            if cached is None:
                return row
            row.update(
                {
                    "photo_cache_key": cached.cache_key,
                    "photo_credit": cached.credit,
                    "photo_license": cached.license,
                    "photo_source": cached.source,
                }
            )
            if cached.image is not None:
                cached.image.close()
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning(
                "Orbital Signal primary launch photo unavailable: %s",
                type(exc).__name__,
            )
        return row

    @staticmethod
    def _read_json(path, default):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return default

    @staticmethod
    def _write_json(path, payload):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)

    @staticmethod
    def _cache_fresh(payload, now, ttl_minutes):
        if not isinstance(payload, dict):
            return False
        fetched = _parse_time(payload.get("fetched_at"))
        if fetched is None:
            return False
        age = (_utc(now) - fetched).total_seconds()
        return 0 <= age <= int(ttl_minutes) * 60

    @staticmethod
    def _valid_launch(row):
        return (
            isinstance(row, dict)
            and bool(str(row.get("id") or "").strip())
            and bool(str(row.get("name") or "").strip())
            and _parse_time(row.get("net")) is not None
        )

    @staticmethod
    def _valid_market(row):
        if not isinstance(row, dict):
            return False
        try:
            probability = float(row.get("probability"))
            change = float(row.get("change_24h"))
            heat = int(row.get("heat"))
        except (TypeError, ValueError, OverflowError):
            return False
        return (
            bool(str(row.get("id") or "").strip())
            and bool(str(row.get("title") or "").strip())
            and bool(str(row.get("leader") or "").strip())
            and 0 <= probability <= 1
            and -1 <= change <= 1
            and 0 <= heat <= 100
        )

    @staticmethod
    def _valid_news(row):
        return (isinstance(row, dict) and bool(str(row.get("title") or "").strip())
                and bool(str(row.get("site") or "").strip()) and _parse_time(row.get("published_at")) is not None)

    @staticmethod
    def _valid_event(row):
        return (isinstance(row, dict) and bool(str(row.get("name") or "").strip())
                and bool(str(row.get("label") or "").strip()) and _parse_time(row.get("date")) is not None)

    @staticmethod
    def _valid_result(row):
        return (isinstance(row, dict) and bool(str(row.get("rocket") or "").strip())
                and row.get("result") in RESULT_COLORS and _parse_time(row.get("net")) is not None)

    @classmethod
    def _valid_items(cls, name, items):
        validator = {"launches": cls._valid_launch, "news": cls._valid_news, "events": cls._valid_event,
                     "previous": cls._valid_result}.get(name, cls._valid_market)
        if not isinstance(items, list):
            return []
        return [dict(row) for row in items if validator(row)]

    def _resolve_source(self, name, now, force, fetcher, fixture, ttl_minutes, source_times=None):
        # Weeks can pass with no spaceflight event dated to the day: no events is an answer.
        empty_ok = name in SOURCES_EMPTY_OK
        cache_file = self._cache_dir() / f"{name}.json"
        cached = self._read_json(cache_file, {})
        cached_items = cached.get("items") if isinstance(cached, dict) else None
        valid_cached = self._valid_items(name, cached_items)
        cache_valid = (
            isinstance(cached, dict)
            and cached.get("schema") == CACHE_SCHEMA
            and isinstance(cached_items, list)
            and (bool(valid_cached) or empty_ok)
            and len(valid_cached) == len(cached_items)
        )
        if cache_valid and source_times is not None:
            source_times[name] = cached.get("fetched_at")
        if not force and cache_valid and self._cache_fresh(cached, now, ttl_minutes):
            return valid_cached, "fresh_cache", ""

        try:
            fetched = fetcher()
            live_items = self._valid_items(name, fetched)
            if not live_items and not (empty_ok and fetched == []):
                raise ValueError("source returned no usable rows")
            self._write_json(
                cache_file,
                {
                    "schema": CACHE_SCHEMA,
                    "fetched_at": _utc(now).isoformat(),
                    "items": live_items,
                },
            )
            if source_times is not None:
                source_times[name] = _utc(now).isoformat()
            return live_items, "live", ""
        except TaskCancelled:
            raise
        except Exception as exc:
            reason = f"HTTP {exc.status}" if isinstance(exc, HttpStatusError) else type(exc).__name__
            logger.warning("Orbital Signal %s source unavailable: %s", name, reason)
            if cache_valid:
                return valid_cached, "stale_cache", type(exc).__name__
            return list(fixture), "fixture", type(exc).__name__

    @staticmethod
    def _fixture_payload(now):
        now_utc = _utc(now)
        launches = [
            {
                "id": "fixture-vikram",
                "name": "Vikram-I | Demo Flight",
                "net": (now_utc + timedelta(hours=8, minutes=40)).isoformat(),
                "status": "GO",
                "provider": "Skyroot Aerospace",
                "rocket": "Vikram-I",
                "mission": "Demo Flight",
                "orbit": "LEO",
                "pad": "First Launch Pad",
                "location": "Satish Dhawan Space Centre, India",
                "webcast_live": False,
            },
            {
                "id": "fixture-falcon",
                "name": "Falcon 9 | Starlink 17-39",
                "net": (now_utc + timedelta(days=2, hours=16, minutes=40)).isoformat(),
                "status": "GO",
                "provider": "SpaceX",
                "rocket": "Falcon 9",
                "mission": "Starlink 17-39",
                "orbit": "LEO",
                "pad": "SLC-4E",
                "location": "Vandenberg SFB, USA",
                "webcast_live": False,
            },
            {
                "id": "fixture-starship",
                "name": "Starship | Flight 13",
                "net": (now_utc + timedelta(days=3, hours=1, minutes=25)).isoformat(),
                "status": "GO",
                "provider": "SpaceX",
                "rocket": "Starship",
                "mission": "Flight 13",
                "orbit": "SUB",
                "pad": "Orbital Launch Pad 2",
                "location": "Starbase, TX, USA",
                "webcast_live": False,
            },
        ]
        markets = [
            {
                "id": "fixture-world-cup",
                "title": "WORLD CUP WINNER",
                "category": "SPORT",
                "leader": "SPAIN",
                "probability": 0.59,
                "change_24h": 0.008,
                "volume_24h": 4_610_850,
                "liquidity": 18_218_089,
                "heat": 82,
                "heat_label": "HOT",
                "end_date": (now_utc + timedelta(days=3)).isoformat(),
                "question": "Will Spain win the World Cup?",
            },
            {
                "id": "fixture-france-england",
                "title": "FRANCE vs ENGLAND",
                "category": "MATCH",
                "leader": "FRANCE",
                "probability": 0.52,
                "change_24h": 0.02,
                "volume_24h": 1_191_752,
                "liquidity": 2_052_124,
                "heat": 91,
                "heat_label": "HOT",
                "end_date": (now_utc + timedelta(days=1)).isoformat(),
                "question": "Will France win?",
            },
            {
                "id": "fixture-prime-minister",
                "title": "NEXT PRIME MINISTER",
                "category": "POLITICS",
                "leader": "LEADING PICK",
                "probability": 0.41,
                "change_24h": -0.012,
                "volume_24h": 875_000,
                "liquidity": 193_000,
                "heat": 58,
                "heat_label": "WARM",
                "end_date": (now_utc + timedelta(days=15)).isoformat(),
                "question": "Who will be the next prime minister?",
            },
        ]
        return {
            "schema": CACHE_SCHEMA,
            "launches": launches,
            "markets": markets,
            "status": {
                "aggregate": "fixture",
                "sources": {"launches": "fixture", "markets": "fixture"},
                "errors": {"launches": "", "markets": ""},
                "updated_at": now_utc.isoformat(),
            },
            "_source_provenance": SourceProvenance.LOCAL_FALLBACK.value,
        }

    @classmethod
    def _valid_aggregate_payload(cls, payload):
        if not isinstance(payload, dict) or payload.get("schema") != CACHE_SCHEMA:
            return False
        if not cls._valid_items("launches", payload.get("launches")):
            return False
        if not cls._valid_items("markets", payload.get("markets")):
            return False
        status = payload.get("status")
        sources = status.get("sources") if isinstance(status, dict) else None
        return (
            isinstance(sources, dict)
            and set(sources) == {"launches", "markets"}
            and all(isinstance(value, str) and value in SOURCE_STATES for value in sources.values())
        )

    @staticmethod
    def _aggregate_status(states):
        values = set(states.values())
        if "fixture" in values:
            return "partial"
        if "stale_cache" in values:
            return "stale"
        if values == {"fresh_cache"}:
            return "cached"
        return "live"

    @staticmethod
    def _provenance(states):
        values = set(states.values())
        if "fixture" in values:
            return SourceProvenance.LOCAL_FALLBACK.value
        if "stale_cache" in values:
            return SourceProvenance.STALE_CACHE.value
        if values == {"fresh_cache"}:
            return SourceProvenance.FRESH_CACHE.value
        return SourceProvenance.LIVE.value

    def _redraw_payload(self, cached, now, ttl_minutes):
        status = cached["status"]
        states = dict(status["sources"])
        if set(states.values()) == {"fixture"}:
            return cached
        stamps = status.get("source_times")
        for name, saved in states.items():
            if saved not in ("live", "fresh_cache"):
                continue
            # Older aggregates only knew their build time. It dates a live fetch,
            # but cannot vouch for the age of a row already taken from cache.
            stamp = stamps.get(name) if isinstance(stamps, dict) else None
            if not stamp and saved == "live":
                stamp = status.get("updated_at")
            fresh = self._cache_fresh({"fetched_at": stamp}, now, ttl_minutes)
            states[name] = "fresh_cache" if fresh else "stale_cache"
        return {**cached, "status": {**status, "sources": states, "aggregate": self._aggregate_status(states)},
                "_source_provenance": self._provenance(states)}

    def _payload(self, settings, device_config, now):
        aggregate_file = self._cache_dir(create=False) / "aggregate.json"
        ttl_minutes = bounded_int((settings or {}).get("refreshMinutes"), 60, 15, 720)
        if any(coerce_bool((settings or {}).get(key), default=False)
               for key in ("_theme_render_only", "_cached_render_only", "cached_render_only")):
            cached = self._read_json(aggregate_file, {})
            if self._valid_aggregate_payload(cached):
                return self._redraw_payload(cached, now, ttl_minutes)
            return self._fixture_payload(now)

        fixture = self._fixture_payload(now)
        force = coerce_bool((settings or {}).get("forceRefresh"), default=False)
        source_times = {}
        launches, launch_state, launch_error = self._resolve_source(
            "launches",
            now,
            force,
            lambda: fetch_launches(now=now),
            fixture["launches"],
            ttl_minutes,
            source_times,
        )
        markets, market_state, market_error = self._resolve_source(
            "markets",
            now,
            force,
            lambda: fetch_market_events(now=now),
            fixture["markets"],
            ttl_minutes,
            source_times,
        )
        # The footer's headline is a garnish: it never counts toward the page's data state.
        news, _news_state, _news_error = self._resolve_source(
            "news", now, force, lambda: fetch_space_news(now=now), [], ttl_minutes)
        # Spacewalks, dockings and flybys, and how the latest launches went: garnish too, each on
        # its own slower schedule, hidden when Launch Library has none or is out of requests.
        events, _events_state, _events_error = self._resolve_source(
            "events", now, force, lambda: fetch_space_events(now=now), [], max(ttl_minutes, EVENTS_TTL_MINUTES))
        previous, _previous_state, _previous_error = self._resolve_source(
            "previous", now, force, lambda: fetch_previous_launches(now=now), [],
            max(ttl_minutes, PREVIOUS_TTL_MINUTES))
        launches = [dict(row) for row in launches[:4]]
        if launches:
            launches[0] = self._hydrate_primary_launch_photo(launches[0])
        states = {"launches": launch_state, "markets": market_state}
        payload = {
            "schema": CACHE_SCHEMA,
            "launches": launches,
            "markets": [self._hydrate_market_marks(row) for row in markets[:3]],
            "news": [dict(row) for row in news[:3]],
            "events": [dict(row) for row in events[:3]],
            "previous": [dict(row) for row in previous[:3]],
            "status": {
                "aggregate": self._aggregate_status(states),
                "sources": states,
                "source_times": source_times,
                "errors": {"launches": launch_error, "markets": market_error},
                "updated_at": _utc(now).isoformat(),
            },
            "_source_provenance": self._provenance(states),
        }
        self._write_json(aggregate_file, payload)
        return payload

    @staticmethod
    def _format_countdown(now, launch_time):
        seconds = max(0, int((_utc(launch_time) - _utc(now)).total_seconds()))
        total_minutes = seconds // 60
        days, remainder = divmod(total_minutes, 24 * 60)
        hours, minutes = divmod(remainder, 60)
        if days:
            return f"T- {days:02d}D {hours:02d}H"
        return f"T- {hours:02d}H {minutes:02d}M"

    def _now_for_device(self, device_config):
        timezone_name = "America/Los_Angeles"
        try:
            timezone_name = device_config.get_config("timezone") or timezone_name
        except Exception:
            pass
        for candidate in (timezone_name, "America/Los_Angeles", "UTC"):
            try:
                return datetime.now(ZoneInfo(candidate))
            except (KeyError, TypeError, ZoneInfoNotFoundError):
                continue
        return datetime.now(timezone.utc)

    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image({**(settings or {}), "_cached_render_only": True}, device_config,
                                        theme_render_only=True, resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        settings = dict(settings or {})
        settings["_inkypi_theme"] = settings.get("_inkypi_theme") or self.resolve_theme(
            settings, device_config
        )
        dimensions = self.get_dimensions(device_config)
        now = self._now_for_device(device_config)
        payload = self._payload(settings, device_config, now)
        if settings.get("_cached_render_only") is True:
            # Rotation may start without an aggregate. Never display sample flights
            # or prices in place of missing feeds, including a partially live page.
            states = payload["status"]["sources"]
            for name, state in states.items():
                payload[name] = [] if state == "fixture" else self._valid_items(name, payload.get(name))
            if all(state == "fixture" for state in states.values()):
                payload["status"] = {**payload["status"], "aggregate": "offline"}
        image = self._render_page(dimensions, payload, settings, now)
        return attach_source_provenance(
            image,
            payload.get("_source_provenance", SourceProvenance.LOCAL_FALLBACK.value),
            detail=PLUGIN_ID,
        )

    def _render_page(self, dimensions, payload, settings, now):
        if tuple(dimensions) != (800, 480):
            base = self._render_page((800, 480), payload, settings, now)
            return base.resize(tuple(dimensions), Image.Resampling.LANCZOS)

        palette = self._palette(settings)
        family = str((settings or {}).get("fontFamily") or "").strip() or DEFAULT_FONT
        self._events = self._valid_items("events", payload.get("events"))
        self._results = self._valid_items("previous", payload.get("previous"))
        image = Image.new("RGB", (800, 480), palette["paper"])
        draw = ImageDraw.Draw(image)
        boxes = self._panel_boxes(800, 480)
        self._draw_header(image, draw, boxes["header"], payload, now, palette, family)
        launches = payload.get("launches") or []
        launch_state = ((payload.get("status") or {}).get("sources") or {}).get("launches")
        if launch_state in ("stale_cache", "fresh_cache"):
            # Recheck at display time, including offline theme redraws. A saved
            # live flag cannot confirm an ongoing webcast after a failed refresh.
            earliest = _utc(now) - LAUNCH_GRACE
            launches = [dict(row, webcast_live=False) if launch_state == "stale_cache" else row for row in launches
                        if self._valid_launch(row) and _parse_time(row["net"]) >= earliest]
        self._draw_launch(
            image,
            draw,
            boxes["launch"],
            launches,
            now,
            palette,
            family,
        )
        self._draw_markets(draw, boxes["markets"], payload.get("markets") or [], palette, family, image=image, now=now)
        self._draw_footer(image, boxes["footer"], palette, family, payload.get("news") or [])
        return image

    def _draw_header(self, image, draw, box, payload, now, palette, family):
        left, top, right, bottom = box
        draw.rectangle(box, fill=palette["paper"])
        draw.line((left, bottom - 2, right, bottom - 2), fill=palette["rule"], width=3)
        subtitle_font = self._font(12, bold=True, family=family)
        meta_font = self._font(11, bold=True, family=family)
        try:
            wordmark = self._prepare_header_wordmark((247, 34), palette)
            wordmark_y = top + max(0, ((bottom - top) - wordmark.height) // 2 - 1)
            image.paste(wordmark, (left + 16, wordmark_y), wordmark)
        except (OSError, ValueError):
            title_font = self._font(29, bold=True, family=family)
            draw.text((16, 10), "ORBITAL SIGNAL", font=title_font, fill=palette["ink"])
        results = getattr(self, "_results", ())
        if not (results and self._draw_results(draw, results, now, 279, 528, 21, palette, family, image=image)):
            draw.text((279, 22), "GLOBAL LAUNCHES / CROWD ODDS", font=subtitle_font, fill=palette["ink"])

        aggregate = str((payload.get("status") or {}).get("aggregate") or "fixture").upper()
        chip_text = "LIVE DATA" if aggregate == "LIVE" else "CACHED" if aggregate == "CACHED" else aggregate
        chip_width = 82 if chip_text == "LIVE DATA" else 70
        chip_left = 620 - chip_width
        draw.rounded_rectangle(
            (chip_left, 12, 620, 45),
            radius=4,
            fill=palette["orange"] if aggregate == "LIVE" else palette["blue"],
        )
        chip_font = self._font(13, bold=True, family=family)
        text_box = draw.textbbox((0, 0), chip_text, font=chip_font)
        draw.text(
            (chip_left + (chip_width - (text_box[2] - text_box[0])) / 2, 20),
            chip_text,
            font=chip_font,
            fill=palette["white"],
        )
        updated = _parse_time((payload.get("status") or {}).get("updated_at")) or _utc(now)
        draw.text((638, 21), updated.strftime("%d %b / %H:%M UTC").upper(), font=meta_font, fill=palette["ink"])

    def _draw_rocket_icon(self, draw, center_x, top, height, color, palette):
        """A flat rocket ``height`` px tall: nose, body, fins and a flame."""
        width = max(4, height // 4)
        left, right = center_x - width // 2, center_x + width // 2
        body_top, body_bottom = top + height // 4, top + height * 3 // 4
        draw.polygon([(center_x, top), (right, body_top), (left, body_top)], fill=color)
        draw.rectangle((left, body_top, right, body_bottom), fill=color)
        fin = max(2, width // 2)
        draw.polygon([(left, body_bottom - fin * 2), (left - fin, body_bottom + 1), (left, body_bottom)], fill=color)
        draw.polygon([(right, body_bottom - fin * 2), (right + fin, body_bottom + 1), (right, body_bottom)], fill=color)
        draw.polygon([(left + 1, body_bottom + 1), (center_x, top + height), (right - 1, body_bottom + 1)],
                     fill=palette["orange"] if color != palette["orange"] else palette["red"])

    def _load_cached_launch_photo(self, launch):
        return launch_photo.load_cached_photo(
            launch_photo.CachedArtwork(self._cache_dir(create=False) / "launch_photos",
                                        LAUNCH_PHOTO_CACHE_BUDGET.max_age_seconds),
            (launch or {}).get("photo_cache_key"),
        )

    def _draw_launch_photo(self, image, draw, primary, palette, family):
        """The next launch's photo bleeding off the panel's left edge and fading into the paper
        on its right, or a drawn rocket on an orbit arc straight on the paper."""
        left, top, right, bottom = PHOTO_BOX
        solid = right - PHOTO_FADE
        photo = self._load_cached_launch_photo(primary)
        fitted = None
        if photo is not None:
            try:
                fitted = launch_photo.rocket_preserving_crop(photo, (right - left, bottom - top))
            except Exception as exc:
                logger.warning("Orbital Signal launch photo crop failed: %s", type(exc).__name__)
            finally:
                photo.close()
        if fitted is None:
            draw.arc((left + 6, top + 84, solid + 34, bottom + 70), 196, 330, fill=palette["orange"], width=3)
            self._draw_rocket_icon(draw, (left + solid) // 2 + 8, top + 44, 132, palette["ink"], palette)
            return
        credit = str(primary.get("photo_credit") or "").strip()
        if credit:
            # The credit's strip belongs to the photo and fades with it.
            ImageDraw.Draw(fitted).rectangle((0, fitted.height - 15, fitted.width, fitted.height),
                                             fill=palette["ink"])
        # Opaque up to the fade, then eased out so no edge shows where the text column starts.
        ramp = [255] * (solid - left) + [round(255 * (1 - (step + 1) / PHOTO_FADE) ** 2)
                                         for step in range(PHOTO_FADE)]
        mask = Image.new("L", (right - left, 1))
        mask.putdata(ramp)
        image.paste(fitted, (left, top), mask.resize(fitted.size))
        fitted.close()
        if credit:
            credit_font = self._font(8, bold=True, family=family)
            label = self._fit_text(draw, f"PHOTO: {credit.upper()}", credit_font, solid - left - 8)
            draw.text((left + 4, bottom - 13), label, font=credit_font, fill=palette["paper"])

    @staticmethod
    def _countdown_units(now, launch_time, precision=""):
        """(('00', 'H'), ('53', 'M')) inside a day, (('02', 'D'), ('08', 'H')) beyond it. A launch
        known only to the day counts whole days and leaves the hours blank; one known less finely
        has no count at all."""
        if coarse_date_label(launch_time, precision):
            days = max(0, (_utc(launch_time).date() - _utc(now).date()).days)
            return (f"{min(days, 99):02d}" if precision == "day" else "--", "D"), ("--", "H")
        minutes = max(0, int((_utc(launch_time) - _utc(now)).total_seconds())) // 60
        days, remainder = divmod(minutes, 24 * 60)
        hours, mins = divmod(remainder, 60)
        if days:
            return (f"{min(days, 99):02d}", "D"), (f"{hours:02d}", "H")
        return (f"{hours:02d}", "H"), (f"{mins:02d}", "M")

    def _draw_flip_countdown(self, draw, x, y, units, palette, family):
        """'T-' then two flip-card pairs split by a colon, each pair's unit below it."""
        card_w, card_h = FLIP_CARD
        prefix_font = space_font("mono", 34)
        draw.text((x, y + 8), "T-", font=prefix_font, fill=palette["ink"])
        x += draw.textbbox((0, 0), "T-", font=prefix_font)[2] + 8
        digit_font = space_font("mono", 44)
        unit_font = space_font("mono", 10)
        middle = y + card_h // 2
        for index, (digits, unit) in enumerate(units):
            if index:
                for dot_y in (middle - 12, middle + 6):
                    draw.rectangle((x + 2, dot_y, x + 7, dot_y + 5), fill=palette["ink"])
                x += 12
            pair_left = x
            for digit in digits:
                draw.rounded_rectangle((x, y, x + card_w, y + card_h), radius=4, fill=palette["ink"])
                bounds = draw.textbbox((0, 0), digit, font=digit_font)
                draw.text((x + (card_w - (bounds[2] - bounds[0])) / 2 - bounds[0],
                           y + (card_h - (bounds[3] - bounds[1])) / 2 - bounds[1]),
                          digit, font=digit_font, fill=palette["paper"])
                # Hinge notches on both sides, as on a split-flap card.
                draw.rectangle((x, middle, x + 2, middle + 1), fill=palette["paper"])
                draw.rectangle((x + card_w - 2, middle, x + card_w, middle + 1), fill=palette["paper"])
                x += card_w + 3
            unit_w = draw.textbbox((0, 0), unit, font=unit_font)[2]
            draw.text((pair_left + (x - 3 - pair_left - unit_w) / 2, y + card_h + 2), unit, font=unit_font,
                      fill=palette["ink"])
        return x

    @staticmethod
    def _short_pad(name):
        """'Rocket Lab Launch Complex 1B' → 'LC-1B', 'Space Launch Complex 4E' → 'SLC-4E'."""
        name = str(name or "").strip()
        for long_form, short_form in (("Space Launch Complex ", "SLC-"), ("Launch Complex ", "LC-"),
                                      ("Launch Pad ", "LP-")):
            if long_form.casefold() in name.casefold():
                return short_form + name[name.casefold().index(long_form.casefold()) + len(long_form):].strip()
        return name

    @staticmethod
    def _launch_site(launch):
        """The place of a pad location: 'Mahia Peninsula', 'Taiyuan', 'Vandenberg SFB'."""
        parts = [part.strip() for part in str(launch.get("location") or "").split(",") if part.strip()]
        place = next((part for part in parts if "launch complex" not in part.casefold()), parts[0] if parts else "")
        for suffix in (" Satellite Launch Center", " Space Launch Center", " Space Launch Site", " Launch Center",
                       " Space Center"):
            if place.casefold().endswith(suffix.casefold()):
                return place[: -len(suffix)].strip()
        return place

    @staticmethod
    def _launch_facts(launch):
        """Label/value pairs for the fact grid under the next launch."""
        start, end = _parse_time(launch.get("window_start")), _parse_time(launch.get("window_end"))
        if start and end and end > start:
            window = f"{start:%H:%M}-{end:%H:%M} UTC"
        elif start:
            window = f"{start:%H:%M} UTC INSTANT"
        else:
            window = "TBD"
        country = str(launch.get("country_code") or "").strip()
        pad = " / ".join(part for part in (OrbitalSignal._short_pad(launch.get("pad")), country) if part) or "TBD"
        provider = str(launch.get("provider") or "").strip()
        if len(provider) > 14 or not provider:
            provider = str(launch.get("provider_abbrev") or provider or "TBD").strip()
        count = launch.get("provider_launches_year")
        if isinstance(count, int) and count > 0:
            provider = f"{provider} / #{count} YTD"
        weather = launch.get("weather_go")
        world = launch.get("orbital_launches_year")
        if isinstance(weather, int):
            last = ("WEATHER", f"{weather}% GO")
        elif isinstance(world, int) and world > 0:
            last = ("WORLD", f"ORBITAL #{world} YTD")
        else:
            last = ("WEATHER", "NO FORECAST")
        mission_type = str(launch.get("mission_type") or "").strip()
        return [
            ("WINDOW", window),
            ("PAD", pad),
            ("ORBIT", str(launch.get("orbit") or "TBD")),
            ("PROVIDER", provider),
            ("MISSION", MISSION_SHORT.get(mission_type.casefold(), mission_type)
             if mission_type and mission_type.casefold() != "unknown" else "TBD"),
            last,
        ]

    @staticmethod
    def _fact_icon(label, launch):
        """The icon for a fact cell; a mission's icon follows its type (none for an unknown type)."""
        if label == "MISSION":
            return MISSION_ICONS.get(str(launch.get("mission_type") or "").strip().casefold())
        return FACT_ICONS.get(label)

    @staticmethod
    def _paste_icon(image, name, x, y, size, palette):
        icon = _two_tone_icon(name, size, tuple(palette["ink"]), tuple(palette["orange"]))
        if icon is not None:
            image.paste(icon, (int(x), int(y)), icon)

    @staticmethod
    def _paste_flag(image, draw, flag, x, y, palette, size=(18, 12)):
        x, y = int(x), int(y)
        image.paste(flag.resize(size, Image.Resampling.LANCZOS), (x, y))
        draw.rectangle((x - 1, y - 1, x + size[0], y + size[1]), outline=palette["rule"], width=1)

    def _draw_provider_cell(self, image, draw, launch, cell, label_font, palette, family):
        """The provider as its official logo, this year's launch count in the label; False without a logo.

        The logo sits straight on the page in its own colours, or as an ink silhouette on the
        paper where those colours would vanish (PROVIDER_LOGO_SILHOUETTE).
        """
        provider_id = launch.get("provider_id")
        logo = _provider_logo(provider_id)
        if logo is None:
            return False
        x, y, width = cell
        count = launch.get("provider_launches_year")
        label = f"PROVIDER  #{count} YTD" if isinstance(count, int) and count > 0 else "PROVIDER"
        draw.text((x, y), label, font=label_font, fill=palette["ink"])
        fitted = logo.copy()
        fitted.thumbnail((int(width), 16), Image.Resampling.LANCZOS)
        paper = "night" if sum(palette["paper"]) < 300 else "day"
        if provider_id in PROVIDER_LOGO_SILHOUETTE[paper]:
            silhouette = Image.new("RGBA", fitted.size, (*palette["ink"], 0))
            silhouette.putalpha(fitted.getchannel("A"))
            fitted = silhouette
        left, top = int(x), int(y + 12)
        image.paste(fitted, (left, top + 1), fitted)
        right = left + fitted.width
        if fitted.width < fitted.height * 2.5:
            # A badge says little alone: the provider's short name follows it.
            name = str(launch.get("provider_abbrev") or launch.get("provider") or "").strip().upper()
            name_font = self._font(12, True, family)
            room = x + width - right - 5
            if name and room > 12:
                draw.text((right + 5, y + 13), self._fit_text(draw, name, name_font, room), font=name_font,
                          fill=palette["ink"])
        return True

    def _draw_launch_day(self, image, draw, launch, launch_time, now, left, right, top, palette, family):
        """A rocket lifting off beside the launch's local date; a dot in the launch status colour."""
        local = launch_time.astimezone(now.tzinfo) if now.tzinfo else launch_time
        size = LAUNCH_DAY_ICON
        x = max(left + 8, right - size - 44)
        self._paste_icon(image, "launch", x, top + 2, size, palette)
        status = str(launch.get("status") or "TBD").upper()
        dot = palette["green"] if status in {"GO", "SUCCESS"} else palette["orange"]
        draw.ellipse((x + size - 9, top + 2, x + size - 1, top + 10), fill=dot, outline=palette["paper"])
        text_x = x + size + 4
        precision = str(launch.get("precision") or "")
        if coarse_date_label(launch_time, precision):
            # No exact time: the date as given, and nothing finer than is known.
            given = _utc(launch_time)
            if precision == "day":
                lines = (f"{given:%b}".upper(), f"{given.day:02d}", f"{given:%a}".upper())
            elif precision == "month":
                lines = (f"{given:%Y}", f"{given:%b}".upper(), "NET")
            else:
                lines = ("NET", coarse_date_label(given, precision).split()[0], f"{given:%Y}" if precision != "year" else "")
            big = self._fit_font(draw, lines[1], max(20, right - text_x), 24, 12, family)
            draw.text((text_x, top + 4), lines[0], font=self._font(11, True, family), fill=palette["orange"])
            draw.text((text_x, top + 16), lines[1], font=big, fill=palette["ink"])
            draw.text((text_x, top + 44), lines[2], font=self._font(10, True, family), fill=palette["muted"])
            return
        draw.text((text_x, top + 4), f"{local:%b}".upper(), font=self._font(11, True, family), fill=palette["orange"])
        draw.text((text_x, top + 16), f"{local.day:02d}", font=self._font(24, True, family), fill=palette["ink"])
        draw.text((text_x, top + 44), f"{local:%a}".upper(), font=self._font(10, True, family), fill=palette["muted"])

    def _draw_marked_name(self, image, draw, name, marks, left, right, top, line, max_size, min_size,
                          palette, family):
        """A name on a ``line`` px row: its official mark if it has one, then whatever text is left.

        The mark and the text share the row's centre line; without a mark the name is plain text,
        and beside a small mark that spells it all the full name still fills the row.
        """
        logo, rest = self._row_mark(name, marks, line, min(WORDMARK_MAX_WIDTH, right - left), palette)
        if logo is None:
            font = self._fit_font(draw, name, right - left, max_size, min_size, family)
            draw.text((left, top + 2), self._fit_text(draw, name, font, right - left), font=font,
                      fill=palette["ink"])
            return
        middle = top + line / 2
        # A mark taller than its row hangs below it: it never rises into the row above.
        image.paste(logo, (int(left), max(int(top), round(middle - logo.height / 2))), logo)
        if not rest and logo.width < (right - left) / 2:
            # A small mark that spells the whole name (FH) would leave the row empty: name it.
            rest = name
        text_x = left + logo.width + 10
        if not rest or text_x >= right - 20:
            return
        font = self._fit_font(draw, rest, right - text_x, max_size, min_size, family)
        shown = self._fit_text(draw, rest, font, right - text_x)
        glyph_top, glyph_bottom = draw.textbbox((0, 0), shown, font=font)[1::2]
        draw.text((text_x, round(middle - (glyph_top + glyph_bottom) / 2)), shown, font=font, fill=palette["ink"])

    def _row_mark(self, name, marks, height, max_width, palette):
        """(logo, words still to print) for a name on a row ``height`` px tall: its official mark
        fitted to the row, and the name without the words the mark spells at that size. (None,
        name) for a name without a mark, or whose wordmark would be too small to read there."""
        key, _rest = _name_mark(name, marks)
        logo = self._fitted_logo(key, height, max_width, palette)
        if logo is None:
            return None, name
        _key, rest = _name_mark(name, marks, logo.height)
        if rest == name and logo.width > logo.height * EMBLEM_ASPECT:
            return None, name
        return logo, rest

    def _fitted_logo(self, key, height, max_width, palette):
        """The logo ``key`` at ``height`` px (narrower wordmarks shrink to ``max_width``), or None."""
        logo = _rocket_logo(key) if key else None
        if logo is None or max_width < 1:
            return None
        height = max(1, round(height * MARK_ROW_SHARE.get(key, 1)))
        width = max(1, round(logo.width * height / logo.height))
        if width > max_width:
            width, height = int(max_width), max(1, round(logo.height * max_width / logo.width))
        fitted = logo.resize((width, height), Image.Resampling.LANCZOS)
        if sum(palette["paper"]) < 300 and key not in NIGHT_OWN_COLOURS:
            # Night paper: the logo's black parts take the ink so they do not vanish.
            ink = Image.new("RGBA", fitted.size, (*palette["ink"], 255))
            dark = fitted.convert("L").point(lambda value: 255 if value < NIGHT_LOGO_INK_BELOW else 0)
            ink.putalpha(ImageChops.multiply(dark, fitted.getchannel("A")))
            fitted.alpha_composite(ink)
        return fitted

    def _draw_when_and_where(self, image, draw, launch, launch_time, now, left, right, top, palette, family):
        """Local/UTC time, then the site's verified mark, readable name and country flag."""
        local = launch_time.astimezone(now.tzinfo) if now.tzinfo else launch_time
        days = (local.date() - (now.astimezone(now.tzinfo) if now.tzinfo else now).date()).days
        day = "TODAY" if days == 0 else "TOMORROW" if days == 1 else f"{local:%a %d %b}".upper()
        lead = f"{day} {local:%H:%M} {local.tzname() or 'LOCAL'}".upper()
        # A launch known only to the day (or month) has its date and no clock time.
        coarse = coarse_date_label(launch_time, launch.get("precision"))
        lead = coarse or lead
        lead_font = self._font(14, True, family)
        self._paste_icon(image, "clock", left, top, 15, palette)
        draw.text((left + 20, top - 2), lead, font=lead_font, fill=palette["ink"])
        if coarse or local.utcoffset():
            utc_left = left + 20 + draw.textbbox((0, 0), lead, font=lead_font)[2] + 8
            utc = "TIME TBD" if coarse else f"{launch_time:%H:%M} UTC"
            utc_font = self._font(11, True, family)
            if utc_left + draw.textbbox((0, 0), utc, font=utc_font)[2] <= right:
                draw.text((utc_left, top + 1), utc, font=utc_font, fill=palette["muted"])

        site = (self._launch_site(launch) or str(launch.get("location") or "")).strip().upper()
        if not site:
            return
        place_top = top + 20
        flag = _flag(launch.get("country_code"))
        mark = site_mark(launch, palette)
        text_left = left + (mark.width + MARK_GAP if mark is not None else 20)
        room = right - text_left - (26 if flag is not None else 0)
        site_font = self._fit_font(draw, site, room, 13, 10, family)
        shown = self._fit_text(draw, site, site_font, room)
        if mark is not None:
            image.paste(mark, (round(left), round(place_top + 8 - mark.height / 2)), mark)
        else:
            self._paste_icon(image, "pin", left, place_top, 15, palette)
        draw.text((text_left, place_top - 1), shown, font=site_font, fill=palette["ink"])
        if flag is not None:
            self._paste_flag(image, draw, flag, text_left + draw.textbbox((0, 0), shown, font=site_font)[2] + 8,
                             place_top + 2, palette)

    def _draw_launch(self, image, draw, box, launches, now, palette, family):
        with space_type_scope():
            return self._draw_launch_content(image, MixedDraw(draw, numbers=True), box, launches, now, palette, family)

    def _draw_launch_content(self, image, draw, box, launches, now, palette, family):
        left, top, right, bottom = box
        draw.rectangle(box, fill=palette["paper"])
        doodles = (left + 2, top + 2, right - 6, bottom - 2)
        paint_doodles(image, doodles, LAUNCH_DOODLES, palette["blue"], offset=doodles[:2])
        draw.line((right - 2, top, right - 2, bottom), fill=palette["rule"], width=3)
        if not launches:
            draw.text((22, top + 24), "NO LAUNCH DATA", font=self._font(24, True, family), fill=palette["ink"])
            return

        primary = launches[0]
        launch_time = _parse_time(primary.get("net")) or _utc(now)
        self._draw_launch_photo(image, draw, primary, palette, family)
        # One text column from the photo's fading edge to the panel's margin.
        text_left, text_right = PHOTO_BOX[2] - 4, right - 16

        tab_font = self._font(12, bold=True, family=family)
        tab_top = top + TAG_ROW
        tab_w = draw.textbbox((0, 0), "NEXT LAUNCH", font=tab_font)[2] + 18
        draw.rectangle((text_left, tab_top, text_left + tab_w, tab_top + 21), fill=palette["orange"])
        draw.text((text_left + 9, tab_top + 3), "NEXT LAUNCH", font=tab_font, fill=palette["white"])
        if primary.get("webcast_live"):
            live_left = text_left + tab_w + 8
            live_w = draw.textbbox((0, 0), "WEBCAST LIVE", font=tab_font)[2] + 24
            draw.rectangle((live_left, tab_top, live_left + live_w, tab_top + 21), outline=palette["red"], width=2)
            draw.ellipse((live_left + 7, tab_top + 7, live_left + 14, tab_top + 14), fill=palette["red"])
            draw.text((live_left + 18, tab_top + 3), "WEBCAST LIVE", font=tab_font, fill=palette["red"])

        clock_top = top + CLOCK_ROW
        clock_right = self._draw_flip_countdown(
            draw, text_left, clock_top, self._countdown_units(now, launch_time, primary.get("precision")),
            palette, family
        )
        self._draw_launch_day(image, draw, primary, launch_time, now, clock_right, text_right, clock_top,
                              palette, family)

        rocket = str(primary.get("rocket") or "UPCOMING").strip().upper()
        self._draw_marked_name(image, draw, rocket, ROCKET_MARKS, text_left, text_right,
                               top + ROCKET_ROW, ROCKET_LINE, 30, 14, palette, family)
        mission = str(primary.get("mission") or "MISSION").strip().upper()
        self._draw_marked_name(image, draw, mission, MISSION_MARKS, text_left, text_right,
                               top + MISSION_ROW, MISSION_LINE, 16, 12, palette, family)
        self._draw_when_and_where(image, draw, primary, launch_time, now, text_left, text_right,
                                  top + WHEN_ROW, palette, family)

        # The photo stands on the fact grid's hairline.
        draw.line((16, PHOTO_BOX[3], right - 18, PHOTO_BOX[3]), fill=palette["rule"], width=1)
        self._draw_fact_grid(image, draw, primary, 16, right - 18, top, palette, family)
        self._draw_timeline(draw, (16, top + TIMELINE_ROW, right - 18, bottom - 6), launches, now, palette, family,
                            image=image, events=getattr(self, "_events", ()))

    def _draw_fact_grid(self, image, draw, launch, left, right, panel_top, palette, family):
        """The launch's facts as label-over-value cells on four shared columns and two rows: WINDOW,
        PAD, ORBIT and PROVIDER, then MISSION with Launch Library's description beside it and the
        forecast in the last column. Without a description the forecast (or the world's launch
        count) follows the mission."""
        label_font = self._font(9, True, family)
        edges = [left]
        for share in FACT_COLUMNS:
            edges.append(edges[-1] + (right - left) * share)

        def cell(row, column, span=1):
            x = edges[column] + (FACT_GUTTER if column else 0)
            return x, panel_top + FACT_ROWS[row], edges[column + span] - x

        facts = self._launch_facts(launch)
        for column, (label, value) in enumerate(facts[:4]):
            if label == "PROVIDER" and self._draw_provider_cell(image, draw, launch, cell(0, column), label_font,
                                                                palette, family):
                continue
            self._draw_fact_cell(image, draw, launch, label, value, cell(0, column), label_font, palette, family)
        (mission_label, mission), (last_label, last) = facts[4], facts[5]
        self._draw_fact_cell(image, draw, launch, mission_label, mission, cell(1, 0), label_font, palette, family)
        description = str(launch.get("description") or "").strip()
        forecast = last_label == "WEATHER" and last != "NO FORECAST"
        if description:
            x, y, width = cell(1, 1, 2 if forecast else 3)
            font = self._font(10, True, family)
            for row, line in enumerate(self._wrap_lines(draw, description, font, width)):
                draw.text((x, y + 1 + row * 12), line, font=font, fill=palette["ink"])
        if forecast or not description:
            self._draw_fact_cell(image, draw, launch, last_label, last, cell(1, 3 if description else 1),
                                 label_font, palette, family)

    def _draw_fact_cell(self, image, draw, launch, label, value, cell, label_font, palette, family):
        """One fact: its icon, then the label over the value; a fact without an icon keeps the
        icon's room, so every cell's text starts on its column's line. A pad's country reads from
        its flag beside the label, which leaves the pad's name the cell's whole width."""
        x, y, width = cell
        icon = self._fact_icon(label, launch)
        text_x = x + FACT_ICON + 5
        text_w = x + width - text_x
        if icon:
            self._paste_icon(image, icon, x, y + 2, FACT_ICON, palette)
        draw.text((text_x, y), label, font=label_font, fill=palette["ink"])
        value = str(value).upper()
        flag = _flag(launch.get("country_code")) if label == "PAD" else None
        if flag is not None:
            value = self._short_pad(launch.get("pad")).upper() or "TBD"
            self._paste_flag(image, draw, flag, text_x + draw.textbbox((0, 0), label, font=label_font)[2] + 6,
                             y + 1, palette, size=(15, 10))
        value_font = self._fit_font(draw, value, text_w, 12, 9, family)
        draw.text((text_x, y + 12), self._fit_text(draw, value, value_font, text_w), font=value_font,
                  fill=palette["ink"])

    @staticmethod
    def _gap_label(earlier, later):
        """'+3H 15M', '+2D 4H' or '+45M' between two launch times."""
        minutes = max(0, int((later - earlier).total_seconds() // 60))
        days, remainder = divmod(minutes, 24 * 60)
        hours, mins = divmod(remainder, 60)
        if days:
            return f"+{days}D {hours}H"
        if hours:
            return f"+{hours}H {mins:02d}M"
        return f"+{mins}M"

    @staticmethod
    def _event_stop(event):
        """An event as a timeline stop: its label (SPACEWALK) and name where a launch has rocket and
        mission, the place in a few letters where a launch has its provider's logo."""
        place = str(event.get("location") or "").strip()
        return {"event": True, "rocket": event.get("label"), "mission": event.get("name"),
                "place": EVENT_PLACES.get(place.casefold(), place), "precision": event.get("precision")}

    def _draw_results(self, draw, results, now, left, right, y, palette, family, image=None):
        """The latest launch results in the header, in the subtitle's place: LAST, then for each a dot
        in its result's colour (green success, red failure, orange partial) before the rocket (its
        official mark leading or spelling its name, on ``image``) and how long ago. False when none
        fits."""
        font, label_font = self._font(12, True, family), self._font(10, True, family)
        label_w = draw.textbbox((0, 0), "LAST", font=label_font)[2] + 6
        plain, marked = [], []
        for result in results[:3]:
            when = _parse_time(result.get("net"))
            rocket = _short_rocket(result.get("rocket")).upper()
            if when is None or not rocket:
                continue
            hours = max(0, int((_utc(now) - when).total_seconds() // 3600))
            age, color = f"{hours}H" if hours < 48 else f"{hours // 24}D", RESULT_COLORS[result["result"]]
            logo, words = (self._row_mark(rocket, ROCKET_MARKS, RESULT_MARK, RESULT_MARK * 6, palette)
                           if image is not None else (None, rocket))
            plain.append((None, f"{rocket} {age}", color))
            marked.append((logo, " ".join(filter(None, (words, age))), color))

        def fitted(parts):
            """The leading parts that fit the strip, and their widths."""
            parts = list(parts)
            while parts:
                widths = [draw.textbbox((0, 0), words, font=font)[2] + 13
                          + (logo.width + CAPTION_MARK_GAP + 1 if logo is not None else 0) for logo, words, _c in parts]
                if right - left >= label_w + sum(widths) + 6 * (len(parts) - 1):
                    return parts, widths
                parts.pop()
            return [], []

        # The marks are drawn where they cost no result its place on the strip.
        parts, widths = fitted(marked)
        if len(parts) < len(fitted(plain)[0]):
            parts, widths = fitted(plain)
        if not parts:
            return False
        x = left
        draw.text((x, y + 3), "LAST", font=label_font, fill=palette["muted"])
        x += label_w
        for (logo, words, color), width in zip(parts, widths):
            draw.ellipse((x, y + 4, x + 9, y + 13), fill=palette[color], outline=palette["ink"])
            text_x = x + 13
            if logo is not None:
                # The mark stands on the dot's centre line, the words after it.
                image.paste(logo, (text_x, round(y + 8.5 - logo.height / 2)), logo)
                text_x += logo.width + CAPTION_MARK_GAP + 1
            draw.text((text_x, y), words, font=font, fill=palette["ink"])
            x += width + 6
        return True

    def _draw_timeline(self, draw, box, launches, now, palette, family, image=None, events=()):
        """The coming launches as evenly spaced stops on a line, so close and
        far launches read alike: each stop's local time above it, rocket and
        mission below, the provider's official logo under those (on ``image``),
        the time to the next stop on the line between. The next spaceflight
        event (a spacewalk, docking or flyby) joins them as a diamond."""
        left, top, right, bottom = box
        draw.line((left, top, right, top), fill=palette["rule"], width=1)
        title_font = self._font(10, True, family)
        stops = [(launch, when) for launch in launches[:4] if (when := _parse_time(launch.get("net"))) is not None]
        event = next(((self._event_stop(row), when) for row in events
                      if (when := _parse_time(row.get("date"))) is not None and when >= _utc(now)), None)
        if event is not None and stops:
            stops = sorted([*stops[:3], event], key=lambda stop: stop[1])
        # The event's diamond and label say what it is; the title keeps its width.
        title = "NEXT LAUNCHES"
        draw.text((left + 2, top + 5), title, font=title_font, fill=palette["ink"])
        title_right = left + 10 + draw.textbbox((0, 0), title, font=title_font)[2]
        zone = f"LOCAL TIME {now.tzname() or 'UTC'}".upper()
        draw.text((title_right, top + 6), zone, font=self._font(9, True, family), fill=palette["muted"])
        if not stops:
            return
        line_y, inset = top + 38, 50
        if len(stops) > 1:
            xs = [left + inset + (right - left - 2 * inset) * index / (len(stops) - 1) for index in range(len(stops))]
        else:
            xs = [(left + right) / 2]
        draw.line((xs[0], line_y, xs[-1], line_y), fill=palette["ink"], width=2)
        slot = min(150, (right - left) / len(stops) - 6)
        gap_font = self._font(8, True, family)
        for index in range(len(stops) - 1):
            if any(coarse_date_label(stop[1], stop[0].get("precision")) for stop in stops[index:index + 2]):
                continue  # a stop dated only to the day has no exact gap to its neighbours
            gap = self._gap_label(stops[index][1], stops[index + 1][1])
            gap_w = draw.textbbox((0, 0), gap, font=gap_font)[2]
            middle = (xs[index] + xs[index + 1]) / 2
            draw.rectangle((middle - gap_w / 2 - 3, line_y - 6, middle + gap_w / 2 + 3, line_y + 6), fill=palette["paper"])
            draw.text((middle - gap_w / 2, line_y - 6), gap, font=gap_font, fill=palette["muted"])

        def centered(text, x, y, font, fill):
            text_w = draw.textbbox((0, 0), text, font=font)[2]
            draw.text((min(max(left, x - text_w / 2), right - text_w), y), text, font=font, fill=fill)

        for index, ((launch, when), x) in enumerate(zip(stops, xs)):
            status = str(launch.get("status") or "").upper()
            color = palette["orange"] if index == 0 else palette["green"] if status == "GO" else palette["blue"]
            local = when.astimezone(now.tzinfo) if now.tzinfo else when
            stamp = f"{local:%H:%M}" if local.date() == now.date() else f"{local:%a %H:%M}".upper()
            if launch.get("event"):
                color = palette["blue"]
                if launch.get("precision") == "day":  # dated to the day: no clock time to give
                    stamp = "TODAY" if local.date() == now.date() else f"{local:%a}".upper()
                centered(stamp, x, line_y - 22, self._font(11, True, family), color)
                draw.polygon(((x, line_y - 7), (x + 7, line_y), (x, line_y + 7), (x - 7, line_y)), fill=color,
                             outline=palette["ink"])
                for row, (text, size) in enumerate(((launch.get("rocket"), 10), (launch.get("mission"), 9))):
                    text = str(text or "").strip().upper()
                    if text:
                        font = self._fit_font(draw, text, slot, size, 8, family)
                        centered(self._fit_text(draw, text, font, slot), x, line_y + 9 + row * 13, font,
                                 color if row == 0 else palette["muted"])
                place = str(launch.get("place") or "").strip().upper()
                if place and bottom - (line_y + 35) >= TIMELINE_BADGE_HEIGHT:
                    font = self._font(9, True, family)
                    centered(self._fit_text(draw, place, font, slot - 10), x, line_y + 36, font, palette["ink"])
                continue
            stamp = coarse_date_label(when, launch.get("precision")) or stamp
            centered(stamp, x, line_y - 22, self._font(11, True, family), color)
            draw.ellipse((x - 6, line_y - 6, x + 6, line_y + 6), fill=color, outline=palette["ink"], width=1)
            for row, (text, size, marks) in enumerate(((_short_rocket(launch.get("rocket")), 10, ROCKET_MARKS),
                                                       (launch.get("mission"), 9, MISSION_MARKS))):
                text = str(text or "").strip().upper()
                if text:
                    self._draw_caption_name(image, draw, text, marks, x, line_y + 9 + row * 13, slot, size,
                                            TIMELINE_MARKS[row], (left, right),
                                            palette["ink"] if row == 0 else palette["muted"], palette, family)
            if image is not None and bottom - (line_y + 35) >= TIMELINE_BADGE_HEIGHT:
                self._paste_timeline_logo(image, draw, launch, x, line_y + 35, slot - 10, palette, family)

    def _draw_caption_name(self, image, draw, name, marks, x, y, width, size, mark_height, bounds, fill,
                           palette, family):
        """A timeline stop's rocket or mission centred on ``x``: its official mark with the words it
        leaves, when they fit the stop's ``width`` whole and no smaller than the plain name would be
        printed; else the plain name (a mark never costs a name its size or its last letters)."""
        left, right = bounds
        plain = self._fit_font(draw, name, width, size, 8, family)
        logo, rest = self._row_mark(name, marks, mark_height, width, palette) if image is not None else (None, name)
        font = plain
        if logo is not None and rest:
            room = width - logo.width - CAPTION_MARK_GAP
            font = self._fit_font(draw, rest, room, size, 8, family)
            if font.size < plain.size or draw.textbbox((0, 0), rest, font=font)[2] > room:
                logo = None
        if logo is None:
            shown = self._fit_text(draw, name, plain, width)
            text_w = draw.textbbox((0, 0), shown, font=plain)[2]
            draw.text((min(max(left, x - text_w / 2), right - text_w), y), shown, font=plain, fill=fill)
            return
        text_w = draw.textbbox((0, 0), rest, font=font)[2] if rest else 0
        total = logo.width + (CAPTION_MARK_GAP + text_w if rest else 0)
        start = round(min(max(left, x - total / 2), right - total))
        # The mark stands on the centre line of the row's capitals.
        capitals = draw.textbbox((0, 0), "H", font=plain)
        image.paste(logo, (start, round(y + (capitals[1] + capitals[3]) / 2 - logo.height / 2)), logo)
        if rest:
            draw.text((start + logo.width + CAPTION_MARK_GAP, y), rest, font=font, fill=fill)

    def _paste_timeline_logo(self, image, draw, launch, x, top, width, palette, family):
        """The launch's provider logo centred on ``x`` under its stop, as the provider cell shows it."""
        provider_id = launch.get("provider_id")
        logo = _provider_logo(provider_id)
        if logo is None:
            return
        badge = logo.width < logo.height * 3.5
        height = TIMELINE_BADGE_HEIGHT if badge else TIMELINE_LOGO_HEIGHT
        name = str(launch.get("provider_abbrev") or "").strip().upper() if badge else ""
        font = self._font(9, True, family)
        name_box = draw.textbbox((0, 0), name, font=font) if name else (0, 0, 0, 0)
        name_w = name_box[2] + 4 if name else 0
        fitted = logo.copy()
        fitted.thumbnail((max(1, int(width) - name_w), height), Image.Resampling.LANCZOS)
        paper = "night" if sum(palette["paper"]) < 300 else "day"
        if provider_id in PROVIDER_LOGO_SILHOUETTE[paper]:
            silhouette = Image.new("RGBA", fitted.size, (*palette["ink"], 0))
            silhouette.putalpha(fitted.getchannel("A"))
            fitted = silhouette
        left = int(x - (fitted.width + name_w) / 2)
        image.paste(fitted, (left, int(top + (height - fitted.height) / 2)), fitted)
        if name:
            name_top = top + (height - (name_box[3] - name_box[1])) / 2 - name_box[1]
            draw.text((left + fitted.width + 4, name_top), name, font=font, fill=palette["ink"])

    def _heat_color(self, heat, palette):
        if heat >= 80:
            return palette["red"]
        if heat >= 60:
            return palette["orange"]
        return palette["blue"]

    def _draw_thermometer(self, draw, origin, palette):
        x, y = origin
        draw.rounded_rectangle((x, y, x + 12, y + 28), radius=6, outline=palette["ink"], width=2)
        draw.ellipse((x - 3, y + 22, x + 15, y + 40), fill=palette["white"], outline=palette["ink"], width=2)
        draw.rectangle((x + 4, y + 10, x + 8, y + 30), fill=palette["red"])
        draw.ellipse((x + 1, y + 26, x + 11, y + 36), fill=palette["red"])

    @staticmethod
    def _money(value):
        amount = max(0.0, float(value or 0.0))
        for divisor, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
            if amount >= divisor:
                return f"${amount / divisor:.1f}{suffix}"
        return f"${amount:.0f}"

    def _wrap_lines(self, draw, text, font, width, max_lines=2):
        """Greedy word wrap into at most ``max_lines``, the last one ellipsised."""
        words, lines, current = str(text or "").split(), [], ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if draw.textbbox((0, 0), candidate, font=font)[2] <= width or not current:
                current = candidate
                continue
            lines.append(current)
            current = word
            if len(lines) == max_lines:
                break
        if current and len(lines) < max_lines:
            lines.append(current)
        consumed = sum(len(line.split()) for line in lines)
        if lines and consumed < len(words):
            lines[-1] = self._fit_text(draw, lines[-1] + " ...", font, width)
        return [self._fit_text(draw, line, font, width) for line in lines]

    def _draw_gauge(self, draw, center, radius, probability, color, palette, image=None):
        """A dial filled to ``probability`` in the market's heat colour: a ticked bezel, a track
        tinted in that colour, the value arc with rounded ends and a tapered needle on a hub. The
        three heat colours make a matching set. Drawn GAUGE_SCALE times larger and scaled down
        onto ``image``; without one, the plain dial straight onto ``draw``."""
        cx, cy = center
        end = 180 + 180 * probability
        if image is None:
            bounds = (cx - radius, cy - radius, cx + radius, cy + radius)
            draw.arc(bounds, 180, 360, fill=palette["muted"], width=3)
            draw.arc(bounds, 180, end, fill=color, width=9)
            tip = (cx + (radius - 9) * math.cos(math.radians(end)), cy + (radius - 9) * math.sin(math.radians(end)))
            draw.line((cx, cy, *tip), fill=palette["ink"], width=3)
            draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=palette["ink"])
            return
        k = GAUGE_SCALE
        half_w, height = radius + 8, radius + 10
        layer = Image.new("RGBA", (2 * half_w * k, height * k), (0, 0, 0, 0))
        pen = ImageDraw.Draw(layer)
        ox, oy = half_w * k, (radius + 6) * k

        def at(angle, length):
            return ox + length * math.cos(math.radians(angle)), oy + length * math.sin(math.radians(angle))

        bezel = (radius + 4) * k
        pen.arc((ox - bezel, oy - bezel, ox + bezel, oy + bezel), 180, 360, fill=(*palette["muted"], 150), width=k)
        for step in range(21):
            angle = 180 + 9 * step
            major = step % 5 == 0
            pen.line((*at(angle, bezel - (5 if major else 3) * k), *at(angle, bezel)),
                     fill=(*palette["ink" if major else "muted"], 255 if major else 170), width=(2 if major else 1) * k)
        track_w = max(5, round(radius * 0.22)) * k
        track_r = radius * k - track_w / 2
        track = (ox - track_r - track_w / 2, oy - track_r - track_w / 2, ox + track_r + track_w / 2, oy + track_r + track_w / 2)
        tint = self._mix(color, palette["paper"], 0.22)
        pen.arc(track, 180, 360, fill=(*tint, 255), width=track_w)
        for angle, fill in ((360, tint), (180, color)):
            x, y = at(angle, track_r)
            pen.ellipse((x - track_w / 2, y - track_w / 2, x + track_w / 2, y + track_w / 2), fill=(*fill, 255))
        if probability > 0:
            pen.arc(track, 180, end, fill=(*color, 255), width=track_w)
            x, y = at(end, track_r)
            pen.ellipse((x - track_w / 2, y - track_w / 2, x + track_w / 2, y + track_w / 2), fill=(*color, 255))
        tip = at(end, radius * k - track_w - 2 * k)
        left, right = at(end - 90, 2.8 * k), at(end + 90, 2.8 * k)
        tail = at(end + 180, 4 * k)
        pen.polygon((tip, left, tail, right), fill=(*palette["ink"], 255))
        hub = 5 * k
        pen.ellipse((ox - hub, oy - hub, ox + hub, oy + hub), fill=(*palette["ink"], 255))
        dot = 2 * k
        pen.ellipse((ox - dot, oy - dot, ox + dot, oy + dot), fill=(*color, 255))
        small = layer.resize((2 * half_w, height), Image.Resampling.LANCZOS)
        image.paste(small, (round(cx - half_w), round(cy - radius - 6)), small)

    @staticmethod
    def _mix(color, paper, amount):
        """``amount`` of ``color`` over ``paper``."""
        return tuple(round(paper[index] + (color[index] - paper[index]) * amount) for index in range(3))

    def _draw_markets(self, draw, box, markets, palette, family, image=None, now=None):
        """MARKET HEAT: three gauge columns reaching down the whole panel."""
        left, top, right, bottom = box
        palette = market_palette(palette)
        heading = market_header_palette(palette)
        # The brand treatment is confined to the markets; launch/header/footer keep their palette.
        draw.rectangle((left, top, right - 1, bottom - 1), fill=palette["paper"])
        # Keep the brand color behind the information: no hard edge under the logo band.
        for offset in range(min(BRAND_FADE_HEIGHT, bottom - top)):
            draw.line((left, top + offset, right - 1, top + offset),
                      fill=market_background_color(palette, offset))
        if image is not None:
            doodles = (left + 2, top + ART_TOP, right - 3, bottom - 2)
            paint_doodles(image, doodles, MARKET_DOODLES, palette["blue"], offset=doodles[:2])
        draw.line((left, top, left, bottom - 1), fill=palette["rule"])
        # Polymarket's own logo heads the markets; the lettered title is the fallback.
        logo = self._polymarket_logo(POLYMARKET_LOGO_HEIGHT, heading) if image is not None else None
        if logo is not None:
            image.paste(logo, (left + 15, top + 12), logo)
            title_right = left + 15 + logo.width
        else:
            title_font = self._font(23, True, family)
            draw.text((left + 15, top + 11), "MARKET HEAT", font=title_font, fill=heading["ink"])
            title_right = draw.textbbox((left + 15, top + 11), "MARKET HEAT", font=title_font)[2]
            # The bulb starts 3 px left of its origin; keep an 8 px optical gap after the title.
            self._draw_thermometer(draw, (title_right + 11, top + 8), heading)
        note_font, note = self._font(9, True, family), "TOP 3 / 24H VOL"
        note_w = draw.textbbox((0, 0), note, font=note_font)[2]
        if right - 12 - note_w > title_right + 32:
            draw.text((right - 12 - note_w, top + 22), note, font=note_font, fill=heading["ink"])

        if not markets:
            draw.text((left + 18, top + 72), "NO MARKET DATA", font=self._font(22, True, family), fill=palette["ink"])
            return

        columns = markets[:3]
        column_w = (right - left - 24) / 3
        columns_bottom = top + MARKET_COLUMNS_HEIGHT
        # The event art spans the panel from its rule to its right edge, the three pictures a pixel apart.
        art_w = (right - left - 1) / 3
        for index, market in enumerate(columns):
            col_left = left + 12 + index * column_w
            art_span = (round(left + 1 + index * art_w) + (1 if index else 0), round(left + 1 + (index + 1) * art_w))
            self._column_marks = {}
            try:
                self._draw_market_column(draw, market, col_left, column_w, top, palette, family, image, art_span, now)
            finally:
                self._column_marks = None
        # A hairline between neighbours, in the pixel the two pictures leave between them.
        for index in range(1, len(columns)):
            x = round(left + 1 + index * art_w)
            draw.line((x, top + ART_TOP, x, columns_bottom + 4), fill=palette["rule"], width=1)

    def _draw_market_column(self, draw, market, col_left, column_w, top, palette, family, image=None, art_span=None,
                            now=None):
        """One market: its event's art across the top fading into the paper (the matchup's two logos
        on it), the question under it, the league tag and the day's move, the gauge, the leading
        option with its picture, its probability, then a facts table of volume, heat and end."""
        cx = col_left + column_w / 2
        width = column_w - 8
        art_left, art_right = art_span or (round(col_left) + 1, round(col_left + column_w) - 1)
        art_box = (art_left, top + ART_TOP, art_right, top + ART_TOP + ART_H)
        if image is not None:
            self._paste_event_art(image, market.get("event_art") or market.get("event_mark"), art_box, palette)
        teams = [team for team in market.get("teams") or [] if isinstance(team, dict)]
        logos = [self._market_mark(team.get("mark"), MATCHUP_LOGO) for team in teams[:2]] if image is not None else []
        title = str(market.get("title") or "MARKET").upper()
        if len(teams) >= 2 and len(logos) == 2 and all(logos):
            # The matchup sits in the middle of the art, above the question.
            middle = art_box[1] + (QUESTION_TOP - ART_TOP) // 2
            vs_font = self._font(13, True, family)
            vs_box = draw.textbbox((0, 0), "VS", font=vs_font)
            # Each logo fits its half of the art beside the VS (a wordmark runs wide, a crest tall),
            # set straight on the art.
            slot_w = (art_box[2] - art_box[0] - 8 - vs_box[2] - 4 * MATCHUP_PAD) / 2
            for logo, side in zip(logos, (-1, 1)):
                logo = logo.copy()
                logo.thumbnail((max(1, int(slot_w)), MATCHUP_LOGO), Image.Resampling.LANCZOS)
                slot = cx + side * (vs_box[2] / 2 + MATCHUP_PAD + slot_w / 2)
                image.paste(logo, (round(slot - logo.width / 2), round(middle - logo.height / 2)), logo)
            draw.text((cx - vs_box[2] / 2, middle - (vs_box[1] + vs_box[3]) / 2), "VS", font=vs_font,
                      fill=palette["ink"], stroke_width=2, stroke_fill=palette["paper"])
        if len(teams) >= 2 and image is not None:
            # Two teams read as the matchup's two rows whether or not both logos are at hand (one
            # refused or still to come leaves its row with the team's colour bar and name).
            self._draw_matchup(draw, image, teams[:2], cx, width, top + QUESTION_TOP, palette, family)
        else:
            self._draw_question(draw, title, cx, width, top + QUESTION_TOP, palette, family)
        self._draw_league_tag(draw, market, cx, width, top + TAG_TOP, palette, family, image)

        probability = max(0.0, min(1.0, float(market.get("probability") or 0.0)))
        heat = int(market.get("heat") or 0)
        heat_color = self._heat_color(heat, palette)
        self._draw_gauge(draw, (round(cx), top + GAUGE_Y), GAUGE_RADIUS, probability, heat_color, palette, image)
        self._draw_leader(draw, market, teams, cx, width, top + LEADER_Y, heat_color, palette, family, image)
        percent = f"{probability * 100:.0f}%"
        percent_font = self._font(32, True, family)
        percent_w = draw.textbbox((0, 0), percent, font=percent_font)[2]
        draw.text((cx - percent_w / 2, top + PERCENT_Y), percent, font=percent_font, fill=palette["ink"])

        ends = _parse_time(market.get("end_date"))
        facts = [("volume", "VOL", self._money(market.get("volume_24h"))), ("heat", "HEAT", f"{heat:02d}")]
        if market.get("final"):
            facts.append(("final", "RESULT", "FINAL"))
        elif ends is not None:
            now = now or datetime.now(timezone.utc)
            ends = ends.astimezone(now.tzinfo) if now.tzinfo else ends
            far = (ends.date() - now.date()).days > MARKET_END_DAYS
            facts.append(("ends", "ENDS", f"{ends:%b %Y}".upper() if far else f"{ends:%d %b}".upper()))
        self._draw_market_facts(draw, facts, col_left + 6, col_left + column_w - 6, top + FACTS_TOP, palette, family,
                                image)

    def _draw_matchup(self, draw, image, teams, cx, width, y, palette, family):
        """The two teams as scoreboard rows in the question's band: each row a bar in the team's
        colour, its crest and its short name (a long one steps down a size, then ends in "..."), the
        names flush left in a block centred on the column, a hairline with VS between the rows."""
        # Crests go on as they are, without a ring or plate, in both themes.
        crests = [self._market_mark(team.get("mark"), MATCHUP_CREST) for team in teams]
        full = [str(team.get("alias") or team.get("name") or "").upper() for team in teams]
        short = [" ".join(word for word in name.split() if word not in TEAM_NAME_GENERIC_WORDS) or name
                 for name in full]
        lead = MATCHUP_BAR + 3 + MATCHUP_CREST + 4
        room = max(1, width - lead)

        def fits(name, font):
            return draw.textbbox((0, 0), name, font=font)[2] <= room

        # The rows share one size: the largest at which every name fits, whole or without its
        # generic word; failing that the smallest size, each name cut short.
        for size in (12, 11, 10, 9):
            font = self._font(size, True, family)
            names = [name if fits(name, font) else brief for name, brief in zip(full, short)]
            if all(fits(name, font) for name in names):
                break
        names = [self._fit_text(draw, name, font, room) for name in names]
        block_w = lead + max(draw.textbbox((0, 0), name, font=font)[2] for name in names)
        left = round(cx - block_w / 2)
        band_h = QUESTION_LINES * QUESTION_LINE
        top = round(y + (band_h - (2 * MATCHUP_ROW + MATCHUP_DIVIDER)) / 2)
        rows = (top, top + MATCHUP_ROW + MATCHUP_DIVIDER)
        for team, crest, name, row_top in zip(teams, crests, names, rows):
            draw.rectangle((left, row_top + 1, left + MATCHUP_BAR - 1, row_top + MATCHUP_ROW - 2),
                           fill=_hex_color(team.get("color")) or palette["ink"])
            crest_x = left + MATCHUP_BAR + 3
            if crest is not None:
                image.paste(crest, (crest_x + (MATCHUP_CREST - crest.width) // 2,
                                    row_top + (MATCHUP_ROW - crest.height) // 2), crest)
            box = draw.textbbox((0, 0), name, font=font)
            draw.text((left + lead, row_top + MATCHUP_ROW / 2 - (box[1] + box[3]) / 2), name, font=font,
                      fill=palette["ink"], stroke_width=2, stroke_fill=palette["paper"])
        middle = top + MATCHUP_ROW + MATCHUP_DIVIDER // 2
        vs_font = self._font(8, True, family)
        vs_box = draw.textbbox((0, 0), "VS", font=vs_font)
        vs_w = vs_box[2] - vs_box[0]
        draw.line((left, middle, round(cx - vs_w / 2 - 4), middle), fill=palette["rule"], width=1)
        draw.line((round(cx + vs_w / 2 + 4), middle, left + block_w, middle), fill=palette["rule"], width=1)
        draw.text((cx - vs_w / 2 - vs_box[0], middle - (vs_box[1] + vs_box[3]) / 2), "VS", font=vs_font,
                  fill=palette["ink"])

    def _draw_question(self, draw, title, cx, width, y, palette, family):
        """The market's question centred in its QUESTION_LINES-line band, every word kept: the type
        steps down a size or two before the last line is cut short (a matchup takes two lines)."""
        max_lines = 2 if title.count(" VS ") else QUESTION_LINES
        for size in (12, 11, 10):
            font = self._font(size, True, family)
            lines = self._wrap_lines(draw, title, font, width, max_lines=max_lines)
            if not any(line.endswith("...") for line in lines):
                break
        y += (QUESTION_LINES - len(lines)) * QUESTION_LINE / 2
        for line in lines:
            line_w = draw.textbbox((0, 0), line, font=font)[2]
            draw.text((cx - line_w / 2, y), line, font=font, fill=palette["ink"], stroke_width=2,
                      stroke_fill=palette["paper"])
            y += QUESTION_LINE

    def _draw_market_facts(self, draw, facts, left, right, top, palette, family, image):
        """Volume, heat and end as a table under a hairline: each row's icon and label on the left,
        its value on the right, all in the ink. A label gives way when its row runs out of room."""
        label_font, value_font = self._font(9, True, family), self._font(11, True, family)
        draw.line((left, top, right, top), fill=palette["rule"], width=1)
        y = top + 4
        for icon, label, value in facts:
            value_w = draw.textbbox((0, 0), value, font=value_font)[2]
            draw.text((right - value_w, y), value, font=value_font, fill=palette["ink"])
            x = left
            if image is not None:
                self._paste_icon(image, icon, x, y + 1, MARKET_FACT_ICON, palette)
                x += MARKET_FACT_ICON + 3
            if x + draw.textbbox((0, 0), label, font=label_font)[2] + 4 <= right - value_w:
                draw.text((x, y + 2), label, font=label_font, fill=palette["ink"])
            y += MARKET_FACT_ROW

    def _paste_event_art(self, image, key, box, palette):
        """The event's art across the top of ``box`` with nothing of its own ground left on the
        page. Art on a flat ground (a logo, a studio portrait) loses that ground and stands whole
        and centred on the paper; a photograph is cover-cropped to the box and reaches both of its
        sides at full strength. Either way its foot fades into the paper over its lowest ART_FADE,
        so the question below starts on clean paper."""
        mark = launch_photo.load_cached_mark(self._stored_marks(), key) if key else None
        if mark is None:
            return
        x0, y0, x1, y1 = box
        width, height = x1 - x0, y1 - y0
        fade = max(1, round(height * ART_FADE))
        solid = height - fade
        # An eased ramp: the art holds its strength into the fade, then thins out to the paper.
        ramp = [255] * solid + [round(255 * (1 - (step / fade)) ** 1.6) for step in range(1, fade + 1)]
        foot = Image.new("L", (1, height))
        foot.putdata(ramp)
        foot = foot.resize((width, height))
        figure = cut_flat_ground(mark, EVENT_ART_SIDE, share=ART_GROUND_SHARE)
        if figure is not None:
            figure = ImageOps.contain(figure, (width - 2 * ART_FIGURE_PAD, height), method=Image.Resampling.LANCZOS)
            layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            layer.paste(figure, ((width - figure.width) // 2, 0))
            image.paste(layer.convert("RGB"), (x0, y0), ImageChops.multiply(layer.getchannel("A"), foot))
            return
        flat = Image.new("RGBA", mark.size, (*palette["paper"], 255))
        flat.alpha_composite(mark)
        art = ImageOps.fit(flat.convert("RGB"), (width, height), method=Image.Resampling.LANCZOS, centering=(0.5, 0.4))
        image.paste(art, (x0, y0), foot)

    def _draw_league_tag(self, draw, market, cx, width, tag_top, palette, family, image):
        """The league (its icon on a paper square, its name on the category colour) and the day's move.
        A market without a league is led by its subject's official mark and short name where it
        has one (the Fed's seal and FED), else by its category alone."""
        category = str(market.get("category") or "MARKET").upper()
        tag_color = palette[CATEGORY_COLORS.get(category, "blue")]
        label = str(market.get("league") or "").upper() or category
        league_icon = self._market_mark(market.get("league_mark"), LEAGUE_ICON) if image is not None else None
        if league_icon is None and image is not None and not market.get("league"):
            league_icon, topic = _topic_mark(market.get("title"), LEAGUE_ICON)
            label = topic or label
        change = float(market.get("change_24h") or 0.0) * 100
        change_text = f"{change:+.1f}%"
        icon_w = 18 if league_icon is not None else 0
        # The tag keeps to its column: a long league name steps down a size or gives way to its
        # short form; failing that the row tightens (a smaller move, slimmer padding), and at
        # last the league's icon stands for it alone (without one the name ends in "...").
        candidates = tuple(dict.fromkeys((label, LEAGUE_SHORT_NAMES.get(label, label))))
        fitted = None
        for change_size, pad, gap in ((13, 7, 6), (11, 5, 4)):
            change_font = self._font(change_size, True, family)
            change_w = draw.textbbox((0, 0), change_text, font=change_font)[2]
            label_room = max(0, width - icon_w - gap - change_w - 2 * pad)
            for candidate in candidates:
                label_font = self._fit_font(draw, candidate, label_room, 10, 8, family)
                if draw.textbbox((0, 0), candidate, font=label_font)[2] <= label_room:
                    fitted = candidate
                    break
            if fitted:
                break
        if fitted or league_icon is None:
            label = fitted or self._fit_text(draw, candidates[0], label_font, label_room)
            label_w = draw.textbbox((0, 0), label, font=label_font)[2] + 2 * pad
        else:
            label, label_w = "", 0
        x = round(cx - (icon_w + label_w + gap + change_w) / 2)
        if league_icon is not None:
            # Original coloured provider marks need a light backing in both themes.
            draw.rectangle((x, tag_top, x + 18, tag_top + 18), fill=LEAGUE_ICON_PAPER, outline=tag_color)
            image.paste(league_icon, (x + 9 - league_icon.width // 2, tag_top + 9 - league_icon.height // 2), league_icon)
            x += icon_w
        if label:
            draw.rectangle((x, tag_top, x + label_w, tag_top + 18), fill=tag_color)
            label_h = draw.textbbox((0, 0), label, font=label_font)
            draw.text((x + pad, tag_top + 9 - (label_h[1] + label_h[3]) / 2), label, font=label_font,
                      fill=palette["white"])
        change_h = draw.textbbox((0, 0), change_text, font=change_font)
        draw.text((x + label_w + gap, tag_top + 9 - (change_h[1] + change_h[3]) / 2), change_text, font=change_font,
                  fill=palette["green"] if change >= 0 else palette["red"])

    def _draw_leader(self, draw, market, teams, cx, width, y, ring, palette, family, image):
        """The leading option's name, led by its picture: a portrait or mark in a disc ringed in the
        heat colour, or its team's logo as it is."""
        leader = str(market.get("leader") or "TBD")
        avatar = None
        if image is not None:
            portrait = launch_photo.load_cached_mark(self._stored_marks(), market.get("leader_mark"))
            if portrait is not None:
                avatar = self._avatar_disc(portrait, LEADER_AVATAR, ring)
            else:
                team = next((team for team in teams if leader.casefold() in
                             {str(team.get(key) or "").casefold() for key in ("name", "alias")}), None)
                avatar = self._market_mark(team.get("mark"), LEADER_AVATAR - 4) if team is not None else None
                # A team goes by its short name beside its crest.
                leader = str(team.get("alias") or leader) if team is not None else leader
        room = width - (LEADER_AVATAR + 4 if avatar is not None else 0)
        # A name steps down a size or two before it is cut short.
        for size in (12, 11, 10, 9):
            leader_font = self._font(size, True, family)
            lines = self._wrap_lines(draw, leader.upper(), leader_font, room)
            if not any(line.endswith("...") for line in lines):
                break
        text_w = max((draw.textbbox((0, 0), line, font=leader_font)[2] for line in lines), default=0)
        start_x = round(cx - ((LEADER_AVATAR + 4 if avatar is not None else 0) + text_w) / 2)
        # The name sits in the avatar's band whether or not a picture leads it, level across columns.
        text_y = y + (LEADER_AVATAR - 14 * len(lines)) / 2
        if avatar is not None:
            image.paste(avatar, (start_x + (LEADER_AVATAR - avatar.width) // 2, y + (LEADER_AVATAR - avatar.height) // 2),
                        avatar)
            start_x += LEADER_AVATAR + 4
        for line in lines:
            draw.text((start_x if avatar is not None else cx - draw.textbbox((0, 0), line, font=leader_font)[2] / 2,
                       text_y), line, font=leader_font, fill=palette["ink"])
            text_y += 14

    @staticmethod
    def _avatar_disc(picture, size, ring):
        """``picture`` cover-cropped into a ``size`` px disc (faces sit high) with a 2 px ring."""
        flat = Image.new("RGBA", picture.size, (255, 255, 255, 255))
        flat.alpha_composite(picture.convert("RGBA"))
        scale = 3
        big = size * scale
        art = ImageOps.fit(flat.convert("RGB"), (big, big), method=Image.Resampling.LANCZOS, centering=(0.5, 0.3))
        disc = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        mask = Image.new("L", (big, big), 0)
        ImageDraw.Draw(mask).ellipse((2 * scale, 2 * scale, big - 2 * scale - 1, big - 2 * scale - 1), fill=255)
        ring_layer = ImageDraw.Draw(disc)
        ring_layer.ellipse((0, 0, big - 1, big - 1), fill=(*ring[:3], 255))
        disc.paste(art, (0, 0), mask)
        return disc.resize((size, size), Image.Resampling.LANCZOS)

    def _draw_footer(self, image, box, palette, family, news=()):
        draw_footer(image, box, palette, self._font(10, True, family), self._font(9, True, family),
                    news=[row for row in news if self._valid_news(row)])
