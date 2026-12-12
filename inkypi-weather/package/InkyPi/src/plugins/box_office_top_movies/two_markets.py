"""The two-market page: the China mainland realtime chart beside the North America weekly chart.

Each column keeps its own source, cache and poster repair (the North America one is the
``china_box_office_top_movies`` plugin's); this module only chooses that column's settings,
combines the two freshness verdicts and draws the page.
"""

from __future__ import annotations

from functools import lru_cache
import logging
import math
from pathlib import Path
import re

from PIL import Image, ImageDraw

from plugins.base_plugin.render_provenance import SourceProvenance
from plugins.box_office_top_movies import upcoming
from utils.doodle_backdrop import paint_doodles
from utils.image_badges import draw_image_badge
from utils.local_wordmark import load_source_logo, paste_local_wordmark

logger = logging.getLogger(__name__)

NORTH_AMERICA_PLUGIN_ID = "china_box_office_top_movies"
NORTH_AMERICA_CACHE_HOURS = "6"
# Settings the North America column takes from the page; the rest are its own defaults.
NORTH_AMERICA_SHARED_KEYS = (
    "itemsCount", "chartUrl", "localizedLanguage", "showLocalizedTitles",
    "tmdbApiKeyEnv", "tmdbBearerTokenEnv", "tmdbApiKey", "tmdbBearerToken", "themeMode",
    "_inkypi_theme", "_theme_render_only", "_movie_media_only", "forceRefresh", "force_refresh",
)
ICON_DIR = Path(__file__).resolve().parent / "assets" / "two_markets"
# Quiet cinema doodles in each market's colour under its column: lanterns and the Temple of
# Heaven for the mainland, the Statue of Liberty and palms for North America.
DOODLES = {"china": ICON_DIR / "doodles" / "cinema_cn.png", "america": ICON_DIR / "doodles" / "cinema_us.png"}
BASE_SIZE = (800, 480)
# The footer names its sources by their logos (assets/logos, tools/build_source_logos.py):
# source label -> (logo, its height, text kept beside it), each as tall as its lettering reads
# (Maoyan's name in small CJK type stands tallest). The official chart's mark is its site's icon,
# so its name stays beside it; a label without a logo stays in type.
LOGO_DIR = Path(__file__).resolve().parent / "assets" / "logos"
SOURCE_LOGOS = {"中国电影票房": ("zgdypw", 13, "中国电影票房"), "猫眼专业版": ("maoyan", 15, ""),
                "猫眼": ("maoyan", 15, ""), "The Numbers": ("the_numbers", 11, ""), "TMDb": ("tmdb", 10, "")}
SOURCE_LOGO_GAP = "  "

# Worst first: the page is as fresh as its staler column.
_PROVENANCE_ORDER = (
    SourceProvenance.LOCAL_FALLBACK,
    SourceProvenance.STALE_CACHE,
    SourceProvenance.FRESH_CACHE,
    SourceProvenance.LIVE,
)

# Small type is pure ink (white by night): on the panel a tinted line of 10-13 px dithers to dots,
# so the column colours stay on banners, bars, icons and the large figures. By day the English
# subtitles keep their colour, which still reads on paper.
PALETTES = {
    "night": {
        "page": (11, 13, 15), "panel": (13, 15, 18), "text": (255, 255, 255), "subtitle": None,
        "rule": (66, 70, 78), "track": (56, 60, 68), "chip": (16, 18, 22), "chip_line": (62, 66, 74),
        "gold": (247, 184, 38), "gold_text": (12, 12, 12), "camera": (104, 108, 116),
        "up": (60, 200, 130), "down": (255, 99, 110),
        "china": {"accent": (240, 52, 66), "banner": (196, 26, 42), "tile": (142, 16, 30)},
        "america": {"accent": (58, 128, 255), "banner": (30, 92, 232), "tile": (18, 58, 168)},
    },
    "day": {
        "page": (248, 245, 238), "panel": (255, 255, 255), "text": (20, 22, 24), "subtitle": "accent",
        "rule": (196, 188, 174), "track": (222, 214, 200), "chip": (244, 239, 229), "chip_line": (200, 192, 178),
        "gold": (214, 150, 16), "gold_text": (20, 18, 12), "camera": (150, 144, 132),
        "up": (22, 150, 96), "down": (214, 62, 72),
        "china": {"accent": (196, 24, 40), "banner": (192, 26, 42), "tile": (140, 16, 30)},
        "america": {"accent": (26, 84, 214), "banner": (28, 88, 222), "tile": (18, 56, 160)},
    },
}
BANNER_TEXT = (255, 255, 255)
# Maoyan's audience score sits on each mainland poster as a solid pill in Maoyan's red.
MAOYAN_RED = (200, 30, 50)


def north_america_settings(settings):
    """The North America column's settings for a page drawn from ``settings``."""
    picked = {key: settings[key] for key in NORTH_AMERICA_SHARED_KEYS if key in (settings or {})}
    return {**picked, "sourceMode": "the_numbers", "cacheHours": NORTH_AMERICA_CACHE_HOURS, "tmdbLanguage": "zh-CN"}


def cache_only(settings):
    """``settings`` that draw a column from its saved chart without fetching."""
    return {**settings, "_movie_media_only": False, "_theme_render_only": True}


def combined_provenance(china, america):
    """The page's provenance: the staler column's, and stale while North America is missing."""
    verdicts = [market.provenance if market is not None else SourceProvenance.STALE_CACHE
                for market in (china, america)]
    return min(verdicts, key=_PROVENANCE_ORDER.index)


def share_value(text):
    match = re.search(r"\d+(?:\.\d+)?", str(text or ""))
    return float(match.group(0)) if match else None


def money_value(text):
    match = re.search(r"\$\s*([\d,]+(?:\.\d+)?)\s*([KMB]?)", str(text or ""), re.IGNORECASE)
    if not match:
        return None
    scale = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[match.group(2).upper()]
    return float(match.group(1).replace(",", "")) * scale


def compact_money(text):
    """$30,775,377 as $30.8M; text that is not a dollar figure stays as it is."""
    value = money_value(text)
    if value is None:
        return str(text or "")
    for scale, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= scale:
            return f"${value / scale:.1f}{suffix}"
    return f"${value:,.0f}"


def thousands(text):
    digits = re.sub(r"\D", "", str(text or ""))
    return f"{int(digits):,}" if digits else ""


def china_chips(movie):
    extra = movie.extra or {}
    days = str(movie.weeks or "").strip()
    return (("bars", "累计", movie.total_gross or "—"),
            ("reel", "排片", extra.get("show_count_rate") or "—"),
            ("calendar", "上映", f"{days}天" if days else "—"))


def america_chips(movie):
    # The Numbers' last column is days in release, kept in ``weeks`` like the China chart's.
    days = str(movie.weeks or "").strip()
    return (("bars", "累计", compact_money(movie.total_gross) or "—"),
            ("seats", "影院", thousands(movie.theaters) or "—"),
            ("calendar", "上映", f"{days}天" if days else "—"))


def china_today_gross(movie):
    """The official feed's amount is in ten-thousand yuan, not a percentage."""
    raw = str((movie.extra or {}).get("today_box_wan") or "").replace(",", "").strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return None
    value = float(raw)
    if not math.isfinite(value):
        return None
    return f"{value / 10000:.2f}亿" if value >= 10000 else f"{value:,.2f}万"


def theater_average(movie):
    """Use a source-verified cinema count; old heuristic caches remain readable."""
    extra = movie.extra or {}
    if not extra.get("theaters_verified"):
        return None
    count = str(movie.theaters or "").replace(",", "").strip()
    gross = money_value(movie.weekend_gross)
    if not count.isdigit() or int(count) <= 0 or gross is None or not math.isfinite(gross):
        return None
    reported = money_value(extra.get("theater_average"))
    value = reported if reported is not None and math.isfinite(reported) else gross / int(count)
    return f"${value:,.0f}"


def hero_details(market, movie, runner_up=None):
    facts = list(china_chips(movie) if market == "china" else america_chips(movie))
    if market == "china":
        # The official chart's seat occupancy and online share of today's tickets.
        extra = movie.extra or {}
        facts += [("seats", "上座", rate_text(extra.get("seat_rate"))),
                  ("ticket", "网售", rate_text(extra.get("online_rate")))]
    if market == "china" and runner_up is not None:
        first, second = share_value(movie.weekend_gross), share_value(runner_up.weekend_gross)
        if first is not None and second is not None and 0 <= second < first <= 100:
            facts.append(("bars", "领先#2", f"+{first - second:.2f}pp"))
    elif market == "america":
        average = theater_average(movie)
        if average:
            facts.append(("bars", "单馆", average))
        # Where it stood last week on The Numbers' chart and how its gross moved since.
        previous = (movie.extra or {}).get("previous_rank")
        if previous == "new":
            facts.append(("reel", "上周", "新上映"))
        elif isinstance(previous, int):
            facts.append(("reel", "上周", f"#{previous}"))
        change = weekly_change(movie)
        if change:
            facts.append(("bars", "环比", change))
    return [fact for fact in facts if fact[2] not in ("", "—")]


def rate_text(value):
    """A source percentage such as "1.48%", or "" when it is not one."""
    text = str(value or "").strip()
    return text if re.fullmatch(r"\d+(?:\.\d+)?%", text) and float(text[:-1]) <= 100 else ""


def china_national_sales(snapshot):
    """Today's national total from the official chart ("123.66万"), or ""."""
    movies = snapshot.movies if snapshot is not None else []
    metadata = (movies[0].extra or {}).get("source_metadata") if movies else None
    return str((metadata or {}).get("national_sales") or "") if isinstance(metadata, dict) else ""


def maoyan_badge(movie, *, short=False):
    """The poster pill's text: Maoyan's score, else its want-to-see count; "" without either."""
    extra = movie.extra or {}
    score = extra.get("maoyan_score")
    if isinstance(score, (int, float)) and 0 < score <= 10:
        return f"{score:.1f}" if short else f"猫眼 {score:.1f}"
    wish = extra.get("maoyan_wish")
    if not short and isinstance(wish, int) and wish > 0:
        return f"想看 {wish / 10000:.1f}万" if wish >= 10000 else f"想看 {wish}"
    return ""


def maoyan_caption(movie):
    """The headliner's genre, runtime and director from Maoyan, most telling first."""
    extra = movie.extra or {}
    runtime = extra.get("runtime")
    parts = [str(extra.get("genres") or ""), f"{runtime}分钟" if isinstance(runtime, int) else "",
             f"导演 {extra['director']}" if extra.get("director") else ""]
    return [part for part in parts if part]


def weekly_change(movie):
    """The Numbers' change on last week's gross ("-39%"), or ""."""
    change = str((movie.extra or {}).get("weekly_change") or "").strip()
    return change if re.fullmatch(r"[+-][\d,]+(?:\.\d+)?%", change) else ""


def rank_move(movie):
    """("up" | "down" | "new", places) from last week's rank to this week's; None when unchanged
    or unknown."""
    previous = (movie.extra or {}).get("previous_rank")
    if previous == "new":
        return "new", 0
    if isinstance(previous, int) and not isinstance(previous, bool) and previous != movie.rank:
        return ("up" if previous > movie.rank else "down"), abs(previous - movie.rank)
    return None


def china_total(movies):
    shares = [share_value(movie.weekend_gross) for movie in movies]
    return f"TOP{len(movies)} 合计占比 {sum(value for value in shares if value):.1f}%" if any(shares) else ""


def america_total(movies):
    grosses = [money_value(movie.weekend_gross) for movie in movies]
    if not any(grosses):
        return ""
    return f"TOP{len(movies)} 合计 {compact_money('$' + str(sum(value for value in grosses if value)))}"


@lru_cache(maxsize=64)
def _icon_mask(name, height):
    """The alpha of a generated silhouette scaled to ``height``, or None when it is missing."""
    try:
        with Image.open(ICON_DIR / f"{name}.png") as source:
            alpha = source.convert("RGBA").getchannel("A")
    except (OSError, ValueError):
        return None
    width = max(1, round(alpha.width * height / alpha.height))
    return alpha.resize((width, height), Image.Resampling.LANCZOS)


def paste_icon(canvas, name, x, y, height, color, *, max_width=None, anchor="left"):
    """Tint and paste an icon whose left edge, centre or right edge (``anchor``) is ``x``;
    the width it took (0 when missing)."""
    mask = _icon_mask(name, height)
    if mask is None:
        return 0
    if max_width and mask.width > max_width:
        mask = mask.resize((max_width, max(1, round(mask.height * max_width / mask.width))),
                           Image.Resampling.LANCZOS)
    left = x - mask.width / 2 if anchor == "center" else x - mask.width if anchor == "right" else x
    canvas.paste(Image.new("RGB", mask.size, color), (round(left), int(y + (height - mask.height) // 2)), mask)
    return mask.width


class _Page:
    """Coordinates on the 800x480 design, scaled to the panel."""

    def __init__(self, plugin, dimensions, settings):
        self.plugin = plugin
        self.width, self.height = dimensions
        self.sx, self.sy = self.width / BASE_SIZE[0], self.height / BASE_SIZE[1]
        theme = settings.get("_inkypi_theme") or {}
        self.colors = PALETTES["night" if theme.get("mode") == "night" else "day"]
        self.canvas = Image.new("RGB", dimensions, self.colors["page"])
        self.draw = ImageDraw.Draw(self.canvas)

    def x(self, value):
        return round(value * self.sx)

    def y(self, value):
        return round(value * self.sy)

    def font(self, size, bold=True):
        return self.plugin._font(max(9, round(size * min(self.sx, self.sy))), bold=bold, cjk=True)

    def text(self, xy, text, size, fill, *, bold=True, max_width=None, sizes=None):
        """Draw ``text`` at design coordinates, stepping through ``sizes`` before shortening it."""
        font = self.font(size, bold)
        if max_width is not None:
            limit = self.x(max_width)
            for step in sizes or ():
                if self.draw.textlength(text, font=font) <= limit:
                    break
                font = self.font(step, bold)
            text = self.plugin._fit_text(self.draw, text, font, limit)
        self.draw.text((self.x(xy[0]), self.y(xy[1])), text, font=font, fill=fill)
        return self.draw.textlength(text, font=font) / self.sx

    def text_right(self, right, y, text, size, fill, *, bold=True):
        font = self.font(size, bold)
        width = self.draw.textlength(text, font=font)
        self.draw.text((self.x(right) - width, self.y(y)), text, font=font, fill=fill)
        return width / self.sx

    def poster(self, movie, x, y, w, h):
        self.plugin._paste_poster(self.canvas, movie, (self.x(x), self.y(y), self.x(w), self.y(h)),
                                  {"outline": self.colors["rule"], "paper": self.colors["text"]})


def render_two_markets(plugin, dimensions, china, america, settings):
    page = _Page(plugin, dimensions, settings)
    _draw_header(page, china, america)
    expected = expected_films(china, plugin._source_now()) if china is not None else ()
    _draw_column(page, 8, 394, "china", china, expected=expected)
    _draw_column(page, 406, 792, "america", america)
    page.draw.line((page.x(400), page.y(50), page.x(400), page.y(456)), fill=page.colors["rule"], width=1)
    _draw_footer(page, china, america)
    return page.canvas


def _draw_header(page, china, america):
    colors = page.colors
    # The page's title is its wordmark (white or ink lettering for the theme), else set in type.
    theme = "night" if colors is PALETTES["night"] else "day"
    title = paste_local_wordmark(page.canvas, ICON_DIR / f"title_wordmark_{theme}.png",
                                 (page.x(12), page.y(3), page.x(320), page.y(37)), align="left")
    if title:
        title_end = title[2] / page.sx
    else:
        red = colors["china"]["banner"]
        page.draw.rounded_rectangle((page.x(12), page.y(7), page.x(46), page.y(37)), radius=page.x(5), fill=red)
        paste_icon(page.canvas, "ticket", page.x(16), page.y(13), page.y(18), BANNER_TEXT, max_width=page.x(26))
        used = page.text((54, 2), "全球票房", 28, colors["text"])
        used += page.text((54 + used + 8, 2), "双城榜", 28, colors["china"]["accent"]) + 8
        title_end = 54 + used
    paste_icon(page.canvas, "camera", page.x(770), page.y(6), page.y(30), colors["camera"], max_width=page.x(26))
    page.text_right(762, 13, _header_meta(page.plugin, china, america), 11, colors["text"])
    page.draw.line((page.x(title_end + 16), page.y(34), page.x(762), page.y(34)), fill=colors["rule"], width=1)


def _china_time(plugin, china):
    from plugins.box_office_top_movies.china_source import SHANGHAI

    metadata = (china.movies[0].extra or {}).get("source_metadata") if china.movies else None
    source_time = plugin._parse_datetime((metadata or {}).get("source_updated_at"))
    return (source_time or china.generated_at).astimezone(SHANGHAI)


def _header_meta(plugin, china, america):
    parts = []
    if china is not None:
        china_when = f"北京时间 {_china_time(plugin, china):%m/%d %H:%M}"
        parts.append(f"{'旧数据 ' if china.stale else ''}内地 {china_when}")
    if america is not None:
        parts.append(f"{'旧数据 ' if america.stale else ''}北美 {america.source_label} {america.generated_at:%m/%d}")
    return " · ".join(parts)


def expected_films(snapshot, now):
    """The most-expected films the mainland column shows now in place of its last two rows: on
    the strip's turn, or whenever the chart is too short to fill those rows."""
    films = upcoming.shown(getattr(snapshot, "upcoming", None) or [],
                           [(movie.extra or {}).get("official_chinese_title") or movie.title for movie in snapshot.movies])
    if films and (len(snapshot.movies) <= 3 or upcoming.strip_turn(now)):
        return films
    return []


def _draw_column(page, left, right, market, snapshot, expected=()):
    colors = page.colors
    roles = colors[market]
    page.draw.rounded_rectangle((page.x(left), page.y(48), page.x(right), page.y(456)), radius=page.x(8),
                                fill=colors["panel"], outline=roles["accent"], width=1)
    _draw_banner(page, left, right, market, snapshot)
    box = (page.x(left) + 2, page.y(81), page.x(right) - 2, page.y(456) - 2)
    paint_doodles(page.canvas, box, DOODLES[market], roles["accent"], radius=page.x(6), offset=box[:2])
    if snapshot is None or not snapshot.movies:
        name = "内地" if market == "china" else "北美"
        page.text((left + 24, 240), f"{name}数据暂不可用，稍后自动重试", 14, colors["text"])
        return
    movies = snapshot.movies
    _draw_hero(page, left, right, market, movies[0], movies[1] if len(movies) > 1 else None, stale=snapshot.stale)
    leader = _metric_value(market, movies[0]) or 0
    for index, movie in enumerate(movies[1:3 if expected else 5]):
        _draw_row(page, left, right, market, movie, 240 + index * 54, leader, first=index == 0)
    if expected:
        _draw_expected(page, left, right, market, expected)


# 即将上映 · 最受期待, in the place of the column's last two rows (y 345-456): a heading line, then
# the films side by side, each poster with its title, release day and 想看 count beside it.
EXPECTED_TOP = 348
EXPECTED_POSTER = (50, 73)


def _wrap_title(page, text, font, width, lines=2):
    """``text`` broken by characters into at most ``lines`` lines of ``width`` (design px), the
    last one shortened with an ellipsis."""
    limit, rows, rest = page.x(width), [], str(text or "")
    while rest and len(rows) < lines:
        if len(rows) == lines - 1 or page.draw.textlength(rest, font=font) <= limit:
            rows.append(page.plugin._fit_text(page.draw, rest, font, limit))
            break
        count = next((size for size in range(len(rest), 0, -1)
                      if page.draw.textlength(rest[:size], font=font) <= limit), 1)
        rows.append(rest[:count])
        rest = rest[count:].lstrip()
    return rows


def _draw_expected(page, left, right, market, films):
    colors = page.colors
    accent = colors[market]["accent"]
    top = EXPECTED_TOP
    page.draw.line((page.x(left + 8), page.y(top - 3), page.x(right - 8), page.y(top - 3)), fill=colors["rule"], width=1)
    icon = paste_icon(page.canvas, "calendar", page.x(left + 10), page.y(top + 3), page.y(13), accent,
                      max_width=page.x(14)) / page.sx
    used = page.text((left + 10 + icon + 5, top), "最受期待", 14, colors["text"])
    page.text((left + 10 + icon + 5 + used + 6, top + 3), "即将上映", 11, colors["text"], bold=False)
    # Whose count it is: Maoyan's logo closes the heading (its name in type without the file).
    ink = colors["text"] if colors is PALETTES["night"] else None
    logo = load_source_logo(LOGO_DIR / "maoyan.png", page.y(14), ink)
    label_right = right - 10
    if logo is not None:
        page.canvas.paste(logo, (page.x(right - 10) - logo.width, round(page.y(top + 9) - logo.height / 2)), logo)
        label_right -= logo.width / page.sx + 5
    page.text_right(label_right, top + 3, "想看人数" if logo is not None else "猫眼想看人数", 11, colors["text"], bold=False)
    poster_w, poster_h = EXPECTED_POSTER
    from plugins.box_office_top_movies.china_source import SHANGHAI

    year = page.plugin._source_now().astimezone(SHANGHAI).year
    cell = (right - left - 16) / upcoming.UPCOMING_SHOWN
    poster_top = top + 24
    for index, film in enumerate(films[:upcoming.UPCOMING_SHOWN]):
        x = left + 8 + index * cell
        page.poster(film, x, poster_top, poster_w, poster_h)
        text_x = x + poster_w + 6
        width = cell - poster_w - 10
        # The title whole on one line at the largest size that holds it, else on two lines.
        font = next((font for font in map(page.font, (13, 12, 11))
                     if page.draw.textlength(film.title, font=font) <= page.x(width)), None)
        lines = [film.title] if font is not None else _wrap_title(page, film.title, page.font(12), width)
        font = font or page.font(12)
        y = poster_top - 2
        for line in lines:
            page.draw.text((page.x(text_x), page.y(y)), line, font=font, fill=colors["text"])
            y += 16
        extra = film.extra or {}
        page.text((text_x, y + 1), upcoming.release_label(extra.get("release_text"), year), 10, colors["text"],
                  bold=False, max_width=width)
        wish = upcoming.wish_text(extra.get("maoyan_wish"))
        if wish:
            page.text((text_x, poster_top + 47), "想看", 10, colors["text"], bold=False)
            page.text((text_x, poster_top + 58), wish, 15, accent, max_width=width, sizes=(14, 13, 12))


def _draw_banner(page, left, right, market, snapshot=None):
    roles = page.colors[market]
    page.draw.rounded_rectangle((page.x(left), page.y(48), page.x(right), page.y(80)), radius=page.x(8),
                                fill=roles["banner"])
    page.draw.rounded_rectangle((page.x(left), page.y(48), page.x(left + 44), page.y(80)), radius=page.x(8),
                                fill=roles["tile"])
    # The tile's icon sits on the tile's centre line, whatever its proportions.
    tile_centre = page.x(left + 22)
    if market == "china":
        paste_icon(page.canvas, "pagoda", tile_centre, page.y(52), page.y(25), BANNER_TEXT, max_width=page.x(34),
                   anchor="center")
        title = "中国内地"
        if snapshot is not None:
            title += f" · {_china_time(page.plugin, snapshot):%m/%d}" if snapshot.stale else " · 实时"
        title_end = left + 54 + page.text((left + 54, 51), title, 18, BANNER_TEXT)
        national = china_national_sales(snapshot)
        if national:
            # Today's national total in the English caption's place.
            value_width = page.text_right(right - 12, 52, national, 17, BANNER_TEXT)
            page.text_right(right - 12 - value_width - 5, 58, "当日大盘" if snapshot.stale else "今日大盘", 10, BANNER_TEXT)
            return
        _banner_caption(page, title_end + 14, right - 12, "CHINA BOX OFFICE")
        return
    paste_icon(page.canvas, "liberty", tile_centre, page.y(51), page.y(27), BANNER_TEXT, max_width=page.x(24),
               anchor="center")
    title_end = left + 54 + page.text((left + 54, 51), "北美 · 本期", 18, BANNER_TEXT)
    # The skyline ends at the banner's right margin and the caption stops short of it.
    skyline = paste_icon(page.canvas, "skyline", page.x(right - 10), page.y(54), page.y(24), BANNER_TEXT,
                         max_width=page.x(54), anchor="right")
    _banner_caption(page, title_end + 14, right - 10 - (skyline / page.sx + 8 if skyline else 2),
                    "NORTH AMERICA BOX OFFICE")


def _banner_caption(page, start, end, caption):
    """The banner's English name, letter-spaced when it has room, right-aligned to ``end``."""
    font = page.font(9)
    for text in (" ".join(caption), caption):
        if page.draw.textlength(text, font=font) / page.sx <= end - start:
            page.text_right(end, 59, text, 9, BANNER_TEXT)
            return


def _draw_hero(page, left, right, market, movie, runner_up=None, *, stale=False):
    colors = page.colors
    accent = colors[market]["accent"]
    page.poster(movie, left + 8, 88, 102, 146)
    draw_image_badge(page.canvas, page.draw, (page.x(left + 11), page.y(91)), "1", font=page.font(11),
                     padding=(max(1, page.x(3)), max(1, page.y(2))), radius=max(1, page.x(2)))
    if market == "china":
        # The score with how many rated it when that fits across the poster, else the score alone.
        badge, votes = maoyan_badge(movie), (movie.extra or {}).get("maoyan_votes")
        full = f"{badge} · {votes / 10000:.1f}万评" if badge.startswith("猫眼") and isinstance(votes, int) \
            and votes >= 10000 else badge
        fits = page.draw.textlength(full, font=page.font(11)) / page.sx + 8 <= 94
        _poster_pill(page, left + 12, 229, full if fits else badge, 11)
    x = left + 120
    width = right - 10 - x
    primary, secondary = page.plugin._display_titles(movie)
    page.text((x, 82), primary, 26, colors["text"], max_width=width, sizes=(24, 22, 20))
    caption = maoyan_caption(movie) if market == "china" else []
    used = 0
    if secondary:
        used = page.text((x, 114), secondary, 12, _subtitle_color(colors, accent), max_width=width)
    _draw_caption(page, x + used, 114, width - used, caption, lead=" · " if used else "")
    day = "当日" if stale else "今日"
    label = day + "占比" if market == "china" else "本期票房"
    today = china_today_gross(movie) if market == "china" else None
    metric_width = 140 if today else width
    page.text((x, 133), label, 11, colors["text"])
    page.text((x, 146), movie.weekend_gross or "—", 30, accent, max_width=metric_width,
              sizes=(28, 26, 24, 22, 20, 18))
    if today:
        amount_x = x + 148
        page.text((amount_x, 133), day + "票房", 11, colors["text"])
        page.text((amount_x, 150), today, 21, colors["text"], max_width=width - 148, sizes=(19, 17, 15))
    _draw_hero_details(page, x, width, hero_details(market, movie, runner_up), accent)


def _draw_hero_details(page, x, width, facts, accent):
    """Two aligned columns use the card's full width without tiny nested boxes: two roomy rows,
    or three tighter ones when the source gives five or six facts."""
    colors = page.colors
    page.draw.line((page.x(x), page.y(183), page.x(x + width), page.y(183)), fill=colors["rule"], width=1)
    cell_width = (width - 12) / 2
    compact = len(facts) > 4
    first, pitch, icon_size = (187, 16, 12) if compact else (188, 25, 13)
    for index, (icon, label, value) in enumerate(facts[:6 if compact else 4]):
        left = x + (index % 2) * (cell_width + 12)
        top = first + (index // 2) * pitch
        paste_icon(page.canvas, icon, page.x(left), page.y(top + 1), page.y(icon_size), accent, max_width=page.x(14))
        label_width = page.text((left + 18, top), label, 10, colors["text"], bold=False)
        value_width = cell_width - 18 - label_width - 5
        font = page.font(13)
        for size in (12, 11):
            if page.draw.textlength(value, font=font) <= page.x(value_width):
                break
            font = page.font(size)
        value = page.plugin._fit_text(page.draw, value, font, page.x(value_width))
        page.draw.text((page.x(left + cell_width) - page.draw.textlength(value, font=font), page.y(top - 1)),
                       value, font=font, fill=colors["text"])


def _poster_pill(page, left, bottom, text, size):
    """A solid Maoyan-red pill with ``text`` in white whose bottom-left corner is (left, bottom)."""
    if not text:
        return
    font = page.font(size)
    width = page.draw.textlength(text, font=font) / page.sx + 8
    height = size + 5
    page.draw.rounded_rectangle((page.x(left), page.y(bottom - height), page.x(left + width), page.y(bottom)),
                                radius=page.y(height / 2), fill=MAOYAN_RED)
    page.draw.text((page.x(left + width / 2), page.y(bottom - height / 2)), text, font=font, fill=BANNER_TEXT,
                   anchor="mm")


def _draw_rank_move(page, x, middle, movie):
    """Under a row's rank: a solid green or red triangle and how many places it moved, or a
    gold NEW pill for a film new this week; nothing when it held its place."""
    move = rank_move(movie)
    if move is None:
        return
    direction, places = move
    colors = page.colors
    if direction == "new":
        font = page.font(9)
        width = page.draw.textlength("NEW", font=font) / page.sx + 8
        page.draw.rounded_rectangle((page.x(x), page.y(middle - 6), page.x(x + width), page.y(middle + 6)),
                                    radius=page.y(6), fill=colors["gold"])
        page.draw.text((page.x(x + width / 2), page.y(middle)), "NEW", font=font, fill=colors["gold_text"],
                       anchor="mm")
        return
    tip, base = (middle - 4, middle + 3) if direction == "up" else (middle + 4, middle - 3)
    page.draw.polygon(((page.x(x), page.y(base)), (page.x(x + 8), page.y(base)), (page.x(x + 4), page.y(tip))),
                      fill=colors[direction])
    page.draw.text((page.x(x + 11), page.y(middle)), str(places), font=page.font(10), fill=colors["text"],
                   anchor="lm")


def _draw_caption(page, x, y, width, parts, *, lead=""):
    """As many of ``parts`` as fit in ``width``, joined by " · " in the page's ink."""
    font = page.font(12, bold=False)
    while parts:
        text = lead + " · ".join(parts)
        if page.draw.textlength(text, font=font) / page.sx <= width:
            page.text((x, y), text, 12, page.colors["text"], bold=False)
            return
        parts = parts[:-1]


def _subtitle_color(colors, accent):
    return accent if colors["subtitle"] == "accent" else colors["text"]


def _metric_value(market, movie):
    return share_value(movie.weekend_gross) if market == "china" else money_value(movie.weekend_gross)


def _draw_row(page, left, right, market, movie, top, leader, *, first):
    colors = page.colors
    accent = colors[market]["accent"]
    if not first:
        page.draw.line((page.x(left + 8), page.y(top - 3), page.x(right - 8), page.y(top - 3)),
                       fill=colors["rule"], width=1)
    page.poster(movie, left + 8, top + 1, 34, 48)
    draw_image_badge(page.canvas, page.draw, (page.x(left + 10), page.y(top + 3)), str(movie.rank),
                     font=page.font(9), padding=(max(1, page.x(2)), max(1, page.y(1))), radius=max(1, page.x(2)))
    badge = maoyan_badge(movie, short=True) if market == "china" else ""
    if badge:
        pill_width = page.draw.textlength(badge, font=page.font(9)) / page.sx + 8
        _poster_pill(page, left + 8 + (34 - pill_width) / 2, top + 47, badge, 9)
    primary, secondary = page.plugin._display_titles(movie)
    # The Chinese title reads at 18 (1.2x the old 15) and takes a little of the figures' room.
    page.text((left + 50, top + 2), primary, 18, colors["text"], max_width=178, sizes=(17, 16, 15))
    if secondary:
        page.text((left + 50, top + 29), secondary, 10, _subtitle_color(colors, accent), max_width=140)
    if market == "america":
        _draw_rank_move(page, left + 194, top + 36, movie)
    metric_x = left + 232
    page.text((metric_x, top + 5), movie.weekend_gross or "—", 13, colors["text"], max_width=86)
    value = _metric_value(market, movie)
    share = max(0.0, min(1.0, value / leader)) if value and leader else 0.0
    bar = (page.x(metric_x), page.y(top + 28), page.x(metric_x + 84), page.y(top + 34))
    page.draw.rounded_rectangle(bar, radius=page.y(3), fill=colors["track"])
    if share > 0:
        filled = bar[0] + max(page.y(6), round((bar[2] - bar[0]) * share))
        page.draw.rounded_rectangle((bar[0], bar[1], filled, bar[3]), radius=page.y(3), fill=accent)
    total = movie.total_gross if market == "china" else compact_money(movie.total_gross)
    seat = rate_text((movie.extra or {}).get("seat_rate")) if market == "china" else ""
    change = weekly_change(movie) if market == "america" else ""
    below = f"上座 {seat}" if seat else f"环比 {change}" if change else ""
    if total:
        page.text_right(right - 10, top + (8 if below else 17), f"累计 {total}", 10, colors["text"], bold=False)
    if below:
        page.text_right(right - 10, top + 25, below, 10, colors["text"], bold=False)


def _draw_footer(page, china, america):
    colors = page.colors
    runs = []
    markets = [market for market in (china, america) if market is not None]
    totals = [china_total(china.movies) if china else "", america_total(america.movies) if america else ""]
    for total in (total for total in totals if total):
        runs += [total, " · "]
    sources = [market.source_label for market in markets]
    runs += ["数据 "] + _source_runs(page, dict.fromkeys(label for label in sources if label)) + [" · "]
    posters = _poster_sources([movie for market in markets for movie in market.movies])
    runs += ["海报 "] + _source_runs(page, posters) if posters else ["海报待补"]
    font = page.font(11, bold=False)
    widths = [page.draw.textlength(run, font=font) / page.sx if isinstance(run, str) else run.width / page.sx
              for run in runs]
    start = (BASE_SIZE[0] - sum(widths)) / 2
    middle = page.y(469)
    x = start
    for run, width in zip(runs, widths):
        if isinstance(run, str):
            page.text((x, 461), run, 11, colors["text"], bold=False)
        else:
            page.canvas.paste(run, (page.x(x), round(middle - run.height / 2)), run)
        x += width
    for reel_x, line in ((10, (34, start - 10)), (772, (x + 10, 766))):
        paste_icon(page.canvas, "reel", page.x(reel_x), page.y(460), page.y(18), colors["camera"])
        if line[1] > line[0]:
            page.draw.line((page.x(line[0]), middle, page.x(line[1]), middle), fill=colors["rule"], width=1)


def _source_runs(page, labels):
    """The sources as runs of the footer: each one's logo (the official chart's mark keeps its
    name beside it), else its name; a little space between logos, " / " beside a name."""
    ink = page.colors["text"] if page.colors is PALETTES["night"] else None
    runs = []
    for label in labels:
        key, height, beside = SOURCE_LOGOS.get(label, (None, 0, ""))
        logo = load_source_logo(LOGO_DIR / f"{key}.png", page.y(height), ink) if key else None
        if runs:
            runs.append(SOURCE_LOGO_GAP if logo is not None and isinstance(runs[-1], Image.Image) else " / ")
        runs += [logo, " " + beside] if logo is not None and beside else [logo if logo is not None else label]
    return runs


def _poster_sources(movies):
    names = {"tmdb": "TMDb", "maoyan": "猫眼", "the_numbers": "The Numbers"}
    sources = []
    for movie in movies:
        if not (movie.poster_url and movie.poster_path):
            continue
        source = str((movie.extra or {}).get("poster_source") or "").strip().lower()
        if not source:
            source = "maoyan" if "pipi.cn" in movie.poster_url else "tmdb"
        sources.append(names.get(source, "TMDb"))
    return list(dict.fromkeys(sources))
