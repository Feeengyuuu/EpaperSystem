"""800 x 480 Tech & Play page, laid out as outlined cards with coloured accent bars.

Left: service status tiles and numbered arXiv papers. Right: Epic giveaways, upcoming
releases beside Steam's most wishlisted games, and per-game speedrun runs with box art, trophies,
runner flags and a WR tag on a world record.
"""

from __future__ import annotations

import math
import re
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from utils.flat_icons import draw_icon
from utils.image_badges import draw_image_badge
from utils.local_wordmark import paste_header_logo_row, paste_local_wordmark
from utils.page_canvas import PageCanvas
from utils.picture_grounds import (
    blend_drawing, cut_flat_ground, drawn_on_white, light_on_dark, readable_on, trim_white, white_share,
)
from utils.safe_image import ImageLimits, safe_open_image
from utils.theme_utils import contrast_ratio, relative_luminance

from .sources import epic_at, epic_end_label, flag_url, local_now, parse_time, run_time


ASSETS = Path(__file__).resolve().parent / "assets"
_LIMITS = ImageLimits(max_bytes=256 * 1024, max_width=512, max_height=512, max_pixels=512 * 512)
# Pure white or black paper and neutral grey rules: an off-white or tinted ground, or a tinted
# grey, dithers into scattered yellow, blue or green dots on the panel. Accents are refined
# crimson, cobalt, emerald and gold rather than the panel's pure inks (owner's choice).
DAY = {
    "paper": "#ffffff", "panel": "#ebe8de", "ink": "#121a20", "muted": "#222c34", "rule": "#999999",
    "ok": "#059669", "minor": "#e8a90c", "major": "#c81e32", "maintenance": "#2554c7", "unknown": "#8a949b",
    "accent": "#2554c7", "gold": "#e8a90c", "badge_ink": "#ffffff", "band": "#121a20",
    "status_bar": "#059669", "papers_bar": "#c81e32", "epic_bar": "#121a20", "upcoming_bar": "#2554c7",
    "speed_bar": "#e8a90c",
    # Platform frames: the console makers' own colours (PlayStation blue, Xbox green, Nintendo red);
    # PC has none of its own and takes the page's ink.
    "platform_pc": "#121a20", "platform_ps": "#0070d1", "platform_xbox": "#107c10", "platform_switch": "#e60012",
}
NIGHT = {
    "paper": "#000000", "panel": "#1c2a35", "ink": "#edf1ea", "muted": "#c6d0d5", "rule": "#5a5a5a",
    "ok": "#34d399", "minor": "#fbbf24", "major": "#ff6b78", "maintenance": "#7aa2ff", "unknown": "#7d8b94",
    "accent": "#7aa2ff", "gold": "#fbbf24", "badge_ink": "#000000", "band": "#05090c",
    "status_bar": "#34d399", "papers_bar": "#ff6b78", "epic_bar": "#edf1ea", "upcoming_bar": "#7aa2ff",
    "speed_bar": "#fbbf24",
    "platform_pc": "#edf1ea", "platform_ps": "#0070d1", "platform_xbox": "#107c10", "platform_switch": "#e60012",
}
STATUS_TEXT = {"none": "正常", "minor": "轻微", "major": "故障", "critical": "严重", "maintenance": "维护",
               "unknown": "未知"}
STATUS_ICON = {"none": "ok", "minor": "alert", "major": "outage", "critical": "outage",
               "maintenance": "maintenance", "unknown": "info"}
WEEKDAYS = "一二三四五六日"
LEFT_CARD = (12, 58, 268, 244)
# The wire from a service's name to its state keeps this gap at both ends and needs this room (px).
LINK_GAP, LINK_MIN = 8, 34
PAPER_CARD = (12, 250, 268, 468)
# A paper's figure stands at the left of its row, this big; a diagram is cut to its box's shape only
# so far (at least this share stays). Its organisation's logo is this tall.
PAPER_FIGURE = (64, 52)
PAPER_DIAGRAM_KEPT = 0.5
# A figure on white is a diagram when at least this share of it is white; less, and it is photos
# with white gaps, shown as a photo (by night a diagram turns light-on-dark, which would invert them).
DIAGRAM_WHITE_SHARE = 0.35
PAPER_MARK = 13
# By night a logo drawn in a colour no channel of which reaches this (a navy) turns light.
DARK_MARK_VALUE = 160
# A logo at least this much wider than tall is a wordmark.
WORDMARK_RATIO = 2.2
EPIC_CARD = (280, 58, 788, 196)
UPCOMING_CARD = (280, 202, 788, 314)
SPEED_CARD = (280, 320, 788, 468)
HEADER = 28
CARD_BAND = 5
# Each card's generated icon, by its colour key.
SECTION_ART = {"status_bar": "section-status", "papers_bar": "section-papers", "epic_bar": "section-free",
               "upcoming_bar": "section-upcoming", "speed_bar": "section-speed"}
# A minimal generated strip in the header room between a card's title and its detail, on its theme.
SECTION_STRIPS = {"epic_bar": "strip-free", "upcoming_bar": "strip-upcoming", "speed_bar": "strip-speed"}
STRIP_H = 20
# A coming game's picture is framed this thick in its platforms' colours, side by side in this order
# (their legend replaces the card's detail). Phones, VR headsets and the like are left out.
PLATFORM_FRAME = 2
PLATFORMS = ("PC", "PS", "Xbox", "Switch")
# The legend's platform marks stand this tall (odd, so the gap between Windows' panes falls on a
# pixel of its own), this far apart; each game's own, after its date, smaller and closer.
LEGEND_MARK, LEGEND_GAP = 13, 9
ROW_MARK, ROW_GAP = 11, 3
# Steam's most wishlisted coming games stand in a column at the card's right, this wide, beside three
# coming games (four without the list).
WISHLIST_W = 150
WISHLIST_ROWS = 4
# Each listed game's small Steam icon before its name, this many px square.
WISHLIST_ICON = 15


def _rgb(value):
    if isinstance(value, str) and value.startswith("#") and len(value) == 7:
        return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))
    return value


def _palette(settings):
    theme = settings.get("_inkypi_theme") or {}
    palette = NIGHT if theme.get("mode", settings.get("themeMode")) == "night" else DAY
    return {key: _rgb(value) for key, value in palette.items()}


# The header names the page's sources by their official logos, in the cards' order (the watched
# services, arXiv, Epic, IGDB, Steam, speedrun.com), this tall with this gap, between the title
# and the date; a row too wide gives up HEADER_LOGO_SPARE first, then its last logos.
HEADER_LOGOS = ("claude", "github", "openai", "cloudflare", "discord", "arxiv", "epic", "igdb", "steam", "speedrun")
HEADER_LOGO_HEIGHT, HEADER_LOGO_GAP = 26, 12
# Wordmarks are wide: they sit lower than the square marks so the row reads as one weight.
HEADER_LOGO_HEIGHTS = {"arxiv": 22, "igdb": 14, "cloudflare": 18}
HEADER_LOGO_SPARE = ("steam", "discord", "cloudflare", "github")


def _header_sources(canvas, left, right):
    """The sources' logos in one centred row between ``left`` and ``right``, a dark mark made
    readable on the night page; the row's (left, right), or None when nothing was drawn."""
    paper, ink = tuple(canvas.color("paper")[:3]), tuple(canvas.color("ink")[:3])
    row = {name: _header_logo(name, HEADER_LOGO_HEIGHTS.get(name, HEADER_LOGO_HEIGHT), paper, ink)
           for name in HEADER_LOGOS}
    return paste_header_logo_row(canvas.image, row, left, right, 28, HEADER_LOGO_GAP, HEADER_LOGO_SPARE)


@lru_cache(maxsize=32)
def _header_logo(name, height, paper, ink):
    """A source's logo for the header row on a ``paper`` page, its parts too close to the paper
    in ``ink``; None without the file. Kept per page colours, so a redraw does not walk its pixels."""
    logo = _logo(name, height, max_width=height * 5)
    return None if logo is None else readable_on(logo, paper, ink)


@lru_cache(maxsize=32)
def _logo(name, height, max_width=None):
    """A source's official logo from assets/ within ``height`` (and ``max_width``, three times
    the height unless given), or None without the file. Shared between draws: copy before changing."""
    path = ASSETS / f"logo-{name}.png"
    if not path.is_file():
        return None
    with safe_open_image(path, limits=_LIMITS) as source:
        image = source.convert("RGBA")
    return ImageOps.contain(image, (max_width or height * 3, height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=32)
def _asset_icon(name, height):
    """A generated icon from assets/ (``name`` without .png) ``height`` px tall, or None."""
    path = ASSETS / f"{name}.png"
    if not path.is_file():
        return None
    with safe_open_image(path, limits=_LIMITS) as source:
        image = source.convert("RGBA")
    return image.resize((max(1, round(image.width * height / image.height)), int(height)), Image.Resampling.LANCZOS)


def _paste(canvas, image, xy):
    if image is None:
        return 0
    if image.mode == "RGBA":
        canvas.image.paste(image, (round(xy[0]), round(xy[1])), image)
    else:
        canvas.image.paste(image, (round(xy[0]), round(xy[1])))
    return image.width


def days_until(stamp, now):
    """'今天', '明天' or 'N 天后' for a date ahead (by calendar day); "" once it has passed."""
    days = (stamp.astimezone(now.tzinfo).date() - now.date()).days
    return "" if days < 0 else "今天" if days == 0 else "明天" if days == 1 else f"{days} 天后"


def starts_when(stamp, now):
    """When the next giveaway starts: '下周' for a day of the next calendar week, days_until otherwise."""
    day, today = stamp.astimezone(now.tzinfo).date(), now.date()
    monday = today - timedelta(days=today.weekday())
    if (day - today).days > 1 and 7 <= (day - monday).days < 14:
        return "下周"
    return days_until(stamp, now)


def time_left(stamp, now):
    """'剩 N 天' (or hours on the last day) until a deadline; "" once it has passed."""
    seconds = (stamp - now).total_seconds()
    if seconds <= 0:
        return ""
    return f"剩 {int(seconds // 86400)} 天" if seconds >= 86400 else f"剩 {max(1, int(seconds // 3600))} 小时"


def _corner_chip(canvas, right, top, text, fill, color="badge_ink"):
    """A solid tag on a picture's top right corner, the counterpart of the 免费领 tag on its left."""
    width = canvas.width(text, 12) + 12
    canvas.draw.rectangle((right - width, top, right, top + 18), fill=canvas.color(fill))
    canvas.text((right - width / 2, top + 9), text, 12, color, anchor="mm")
    return width


def ago(stamp, now):
    seconds = max(0, (now - stamp).total_seconds())
    if seconds < 3600:
        return f"{max(1, int(seconds // 60))} 分钟前"
    if seconds < 86400:
        return f"{int(seconds // 3600)} 小时前"
    return f"{int(seconds // 86400)} 天前"


@lru_cache(maxsize=8)
def _section_art(name, height):
    """A card's generated section icon (assets/section-<card>.png)."""
    path = ASSETS / f"{name}.png"
    if not path.is_file():
        return None
    with safe_open_image(path, limits=_LIMITS) as source:
        image = source.convert("RGBA")
    return ImageOps.contain(image, (height * 2, height), Image.Resampling.LANCZOS)


def _strip_art(name, max_width, height):
    """A card's header strip (assets/<name>.png) fitted to ``max_width`` x ``height``; None when there
    is no strip or too little room for it to read."""
    art = _asset_icon(name, height) if name and max_width >= 60 else None
    if art is None:
        return None
    return art if art.width <= max_width else ImageOps.contain(art, (int(max_width), height), Image.Resampling.LANCZOS)


def _card(canvas, box, bar, title, *, logo=None, icon=None, detail="", chip=None, legend=()):
    """A card in its own colour: a solid band across the top, a frame and header rule in that
    colour, the source's official logo (or a generated icon on the band where there is none),
    the title and a detail (or, in its place, a ``legend`` of (platform, colour) marks)."""
    left, top, right, bottom = box
    colour = canvas.color(bar)
    canvas.draw.rounded_rectangle(box, radius=7, outline=colour, width=2)
    canvas.draw.rounded_rectangle((left, top, right, top + CARD_BAND), radius=7, fill=colour,
                                  corners=(True, True, False, False))
    cursor = left + 8
    # A card with its source's official logo shows only that; the generated icon stands in for one.
    art = _section_art(SECTION_ART.get(bar, ""), 26) if logo is None else None
    if art is not None:
        cursor += _paste(canvas, art, (cursor, top + 2)) + 5
    elif icon:
        draw_icon(canvas.draw, icon, (cursor, top + 7), 16, canvas.color("ink"), canvas.color("paper"))
        cursor += 22
    if logo is not None:
        cursor += _paste(canvas, logo, (cursor, top + 16 - logo.height / 2)) + 6
    cursor += canvas.text((cursor, top + 16), title, 15, anchor="lm") + 8
    if chip:
        width = canvas.width(chip, 11) + 12
        canvas.draw.rounded_rectangle((cursor, top + 8, cursor + width, top + 24), radius=8,
                                      outline=canvas.color("ink"), width=1)
        canvas.text((cursor + width / 2, top + 16), chip, 11, anchor="mm")
        cursor += width + 8
    detail_w = 0
    if legend:
        detail_w = _legend(canvas, right - 8, top + 16, legend)
    elif detail:
        detail_w = canvas.text((right - 8, top + 16), detail, 11, "muted", anchor="rm",
                               width=right - 8 - cursor)
    strip = _strip_art(SECTION_STRIPS.get(bar, ""), right - 8 - detail_w - 14 - cursor, STRIP_H)
    if strip is not None:
        room_left, room_right = cursor, right - 8 - detail_w - 14
        _paste(canvas, strip, (room_left + (room_right - room_left - strip.width) / 2, top + 17 - strip.height / 2))
    canvas.rule((left + 8, top + HEADER, right - 8, top + HEADER), colour)


def _platform_mark(canvas, family, height):
    """A platform family's official mark (assets/platforms) ``height`` px tall in the colour that
    frames its games, or None."""
    mark = _asset_icon(f"platforms/{family.lower()}", height)
    return _inked(mark, canvas.color(f"platform_{family.lower()}")) if mark is not None else None


def _legend(canvas, right, y, entries):
    """Each (platform, colour) as the platform's official mark in that colour (assets/platforms; a
    swatch and its name without one), ending at ``right``; returns the width they take."""
    x = right
    for index, (family, colour) in enumerate(reversed(entries)):
        if index:
            x -= LEGEND_GAP
        mark = _platform_mark(canvas, family, LEGEND_MARK)
        if mark is not None:
            x -= mark.width
            _paste(canvas, mark, (x, y - mark.height / 2))
            continue
        x -= canvas.text((x, y), family, 11, "muted", anchor="rm") + 3
        canvas.draw.rounded_rectangle((x - 9, y - 4.5, x, y + 4.5), radius=2, fill=canvas.color(colour))
        x -= 9
    return right - x


# --- Left column -----------------------------------------------------------------------------------

def _status(canvas, payload):
    source = payload["status"]
    services = source["data"].get("services", [])
    healthy = sum(1 for service in services if service.get("indicator") == "none")
    detail = f"{healthy}/{len(services)} 正常" if services else "暂不可用"
    if source["state"] == "stale_cache":
        detail = "缓存 · " + detail
    _card(canvas, LEFT_CARD, "status_bar", "服务状态", icon="pulse", detail=detail)
    left, right = LEFT_CARD[0] + 8, LEFT_CARD[2] - 8
    if not services:
        canvas.text((left, 120), "状态页暂不可用", 14, "muted", anchor="lm")
        return
    for index, service in enumerate(services[:5]):
        top = LEFT_CARD[1] + HEADER + 4 + index * 31
        indicator = service.get("indicator") or "unknown"
        tone = "major" if indicator == "critical" else indicator if indicator in STATUS_TEXT else "unknown"
        tone = "ok" if tone == "none" else tone
        canvas.draw.rounded_rectangle((left, top, left + 4, top + 26), radius=2, fill=canvas.color(tone))
        logo = _logo(service["id"], 18, max_width=22)
        if logo is not None:
            _paste(canvas, logo, (left + 19 - logo.width / 2, top + 13 - logo.height / 2))
        label = STATUS_TEXT.get(indicator, "未知")
        label_width = canvas.text((right, top + 9), label, 12, anchor="rm")
        draw_icon(canvas.draw, STATUS_ICON.get(indicator, "info"), (right - label_width - 17, top + 2), 14,
                  canvas.color(tone), canvas.color("paper"))
        status_left = right - label_width - 17
        name_width = status_left - LINK_MIN - (left + 34)
        incident = service.get("incident")
        name_y = top + (8 if incident else 13)
        drawn = canvas.text((left + 34, name_y), service["name"], 13, anchor="lm", width=name_width)
        if incident:
            canvas.text((left + 34, top + 21), incident, 11, "muted", anchor="lm",
                        width=right - left - 34)
        # A wire from the name to its state: live current when it is up, a break when it is down.
        _status_link(canvas, left + 34 + drawn + LINK_GAP, status_left - LINK_GAP, name_y, indicator, tone)
        if index < len(services[:5]) - 1:
            canvas.rule((left + 34, top + 29, right, top + 29))


def _status_link(canvas, x0, x1, y, indicator, tone):
    """The service's link to its state, drawn as a wire in the state's colour.

    Up: one continuous wire between two plugged nodes with current chevrons running along it.
    Degraded or in maintenance: the wire runs through a resistor zigzag. Down: the wire is cut in
    the middle, its two ends bent apart with sparks, its nodes left open. Unknown: a faint dotted
    line."""
    if x1 - x0 < LINK_MIN:
        return
    draw, colour = canvas.draw, canvas.color(tone)
    mid = (x0 + x1) / 2
    r = 3

    def node(x, filled=True):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=colour if filled else canvas.color("paper"), outline=colour,
                     width=2)

    if indicator == "none":
        draw.line((x0 + r, y, x1 - r, y), fill=colour, width=2)
        for x in (x0 + (x1 - x0) * share for share in (0.36, 0.64)):
            draw.line(((x - 3, y - 4), (x + 1, y), (x - 3, y + 4)), fill=colour, width=2)
        node(x0)
        node(x1)
    elif indicator in {"minor", "maintenance"}:
        zig = min(18, (x1 - x0) / 3)
        draw.line((x0 + r, y, mid - zig / 2, y), fill=colour, width=2)
        draw.line((mid + zig / 2, y, x1 - r, y), fill=colour, width=2)
        steps = 6
        points = [(mid - zig / 2 + zig * index / steps, y + (0 if index in (0, steps) else (-4 if index % 2 else 4)))
                  for index in range(steps + 1)]
        draw.line(points, fill=colour, width=2)
        node(x0)
        node(x1)
    elif indicator in {"major", "critical"}:
        gap = 7
        draw.line((x0 + r, y, mid - gap - 4, y), fill=colour, width=2)
        draw.line(((mid - gap - 4, y), (mid - gap, y + 4)), fill=colour, width=2)
        draw.line((mid + gap + 4, y, x1 - r, y), fill=colour, width=2)
        draw.line(((mid + gap + 4, y), (mid + gap, y - 4)), fill=colour, width=2)
        for dx, dy in ((-3, -6), (0, -7), (3, -6)):
            draw.line((mid + dx * 0.5, y - 2, mid + dx, y + dy), fill=colour, width=1)
        node(x0, filled=False)
        node(x1, filled=False)
    else:
        for x in range(round(x0), round(x1), 4):
            draw.point((x, y), fill=colour)


def _night(canvas):
    return sum(canvas.color("paper")) < 200


def _dark_mark(art):
    """Whether ``art`` (RGBA) is drawn in a dark colour (a navy, not a bright brand blue): the colour
    a quarter of the way up its drawn pixels by lightness, its white fills and soft rims aside."""
    drawn = sorted(((red, green, blue) for red, green, blue, alpha in art.get_flattened_data()
                    if alpha >= 128 and contrast_ratio((red, green, blue), (255, 255, 255)) >= 1.5),
                   key=relative_luminance)
    return bool(drawn) and max(drawn[len(drawn) // 4]) < DARK_MARK_VALUE


def institution_mark(canvas, picture, height, max_width):
    """An organisation's logo ``height`` px tall (at most ``max_width`` wide): off its flat ground,
    its parts too close to the page in ink; by night a dark logo turns light, its hues kept."""
    art = cut_flat_ground(picture, max(height, max_width), corners=2)
    if art is None:
        art = picture.convert("RGBA")
    art = ImageOps.contain(art, (max_width, height), Image.Resampling.LANCZOS)
    if _night(canvas) and _dark_mark(art):
        return Image.merge("RGBA", (*light_on_dark(art.convert("RGB")).split(), art.getchannel("A")))
    return readable_on(art, canvas.color("paper"), canvas.color("ink"))


def _shown(picture, size, kept):
    """``picture`` as large as it goes in ``size``: cut to the box's shape, but keeping at least
    ``kept`` of its width (or height), then fitted whole."""
    width, height = picture.size
    shape = size[0] / size[1]
    if width / height > shape:
        side = max(width * kept, height * shape)
        crop = ((width - side) / 2, 0, (width + side) / 2, height)
    else:
        side = max(height * kept, width / shape)
        crop = (0, (height - side) / 2, width, (height + side) / 2)
    return ImageOps.contain(picture.crop(tuple(round(value) for value in crop)), size, Image.Resampling.LANCZOS)


def figure_misfit(picture, rank):
    """How badly ``picture``, a paper's ``rank``-th figure, fills a row's figure box: its shape (a
    diagram's without its white margins) against the box's, a later figure a little worse."""
    shape = trim_white(picture) if drawn_on_white(picture) else picture
    return abs(math.log(shape.width / shape.height * PAPER_FIGURE[1] / PAPER_FIGURE[0])) + 0.15 * rank


def _paper_figure(canvas, figure, mark, box):
    """A paper's figure filling ``box``: a photo (or a grid of them on white) cropped to it, a
    diagram (its white margins gone) blended into the page with no ground of its own; without one,
    its organisation's logo, else the card's own generated paper icon."""
    left, top, right, bottom = box
    size = (right - left, bottom - top)
    drawing = figure is not None and drawn_on_white(figure)
    if drawing:
        figure = trim_white(figure)
        drawing = white_share(figure) >= DIAGRAM_WHITE_SHARE
    if figure is not None and not drawing:
        tile = ImageOps.fit(figure.convert("RGB"), size, Image.Resampling.LANCZOS).convert("RGBA")
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=4, fill=255)
        canvas.image.paste(tile, (left, top), mask)
        return
    if figure is not None:
        shown = _shown(figure, size, PAPER_DIAGRAM_KEPT)
        at = (round(left + (size[0] - shown.width) / 2), round(top + (size[1] - shown.height) / 2))
        blend_drawing(canvas.image, shown, at, night=_night(canvas))
        return
    art = institution_mark(canvas, mark, round(size[1] * 0.6), size[0]) if mark is not None else None
    art = art or _section_art("section-papers", round(size[1] * 0.8))
    if art is not None:
        _paste(canvas, art, (left + (size[0] - art.width) / 2, top + (size[1] - art.height) / 2))


def _papers(canvas, payload, now, images):
    source = payload["arxiv"]
    papers = source["data"].get("papers", [])
    _card(canvas, PAPER_CARD, "papers_bar", "新论文", logo=_logo("arxiv", 18), chip=payload["arxiv_category"],
          detail=f"最新 {len(papers)} 篇" if papers else "")
    left, right = PAPER_CARD[0] + 8, PAPER_CARD[2] - 8
    if not papers:
        canvas.text((left, 300), "论文列表暂不可用", 14, "muted", anchor="lm")
        return
    for index, paper in enumerate(papers[:3]):
        top = PAPER_CARD[1] + HEADER + 6 + index * 61
        institution = paper.get("institution") or {}
        mark = images.get(institution.get("logo") or "")
        figure = images.get(paper.get("figure") or "")
        # Each row: the figure with a small corner rank (its organisation's logo stands in
        # for a paper without one), then its title (two lines) over the organisation behind it, or
        # its authors when the logo already fills the figure's place, and when it came out.
        figure_left = left
        _paper_figure(canvas, figure, mark, (figure_left, top, figure_left + PAPER_FIGURE[0], top + PAPER_FIGURE[1]))
        if figure is None:
            mark, institution = None, {}
        draw_image_badge(canvas.image, canvas.draw, (figure_left + 3, top + 3), index + 1,
                         font=canvas.font(10, True))
        x = figure_left + PAPER_FIGURE[0] + 7
        for line_index, line in enumerate(canvas.wrap(paper["title"], 13, right - x, 2)):
            canvas.text((x, top + line_index * 16), line, 13, anchor="la")
        middle = top + 44
        stamp = parse_time(paper.get("time"))
        when = ago(stamp, now) if stamp else ""
        name_right = right - (canvas.text((right, middle), when, 11, "muted", anchor="rm") + 6
                              if when else 0)
        authors = paper.get("authors") or []
        who = institution.get("name") or (
            authors[0] + (" 等" if paper.get("author_count", 1) > 1 else "") if authors else "")
        if mark is not None:
            art = institution_mark(canvas, mark, PAPER_MARK, PAPER_MARK * 4)
            _paste(canvas, art, (x, middle - art.height / 2))
            x += art.width + 5
            # A wordmark spells a Latin name already; a Chinese name still reads beside it.
            if art.width >= WORDMARK_RATIO * art.height and not re.search(r"[一-鿿]", who):
                who = ""
        if who and x < name_right:
            canvas.text((x, middle), who, 11, "muted", anchor="lm", width=name_right - x)
        if index < 2:
            for dash in range(left, right, 6):
                canvas.draw.line((dash, top + 57, dash + 2, top + 57), fill=canvas.color("rule"), width=1)


# --- Right column ----------------------------------------------------------------------------------

def _inked(logo, ink):
    """A one-colour dark mark recoloured to ``ink``, its coloured parts kept."""
    logo = logo.copy()
    pixels = logo.load()
    for y in range(logo.height):
        for x in range(logo.width):
            r, g, b, a = pixels[x, y]
            if a and max(r, g, b) < 110 and max(r, g, b) - min(r, g, b) < 40:
                pixels[x, y] = (*ink[:3], a)
    return logo


def _game_icon(canvas, payload, images, name, xy, size):
    """The game's small Steam icon at ``xy`` with rounded corners; returns the room it takes."""
    url = ((payload.get("icons") or {}).get("data") or {}).get("icons", {}).get(name)
    icon = images.get(url) if url else None
    if icon is None:
        return 0
    icon = ImageOps.fit(icon.convert("RGB"), (size, size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=max(2, size // 5), fill=255)
    canvas.image.paste(icon, (round(xy[0]), round(xy[1])), mask)
    return size + 4


def _round_corners(canvas, box, radius):
    """An image's corners rounded off into the card's paper, so it sits in the page rather than
    boxed in by a hard line."""
    x0, y0, x1, y1 = (round(value) for value in box)
    region = canvas.image.crop((x0, y0, x1 + 1, y1 + 1))
    mask = Image.new("L", region.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, region.width - 1, region.height - 1), radius=radius, fill=255)
    paper = Image.new(region.mode, region.size, canvas.color("paper"))
    canvas.image.paste(Image.composite(region, paper, mask), (x0, y0))


def _cover(image, size):
    return ImageOps.fit(image, size, Image.Resampling.LANCZOS, centering=(0.5, 0.4))


def _epic(canvas, payload, images, now):
    data = epic_at(payload["epic"]["data"], now)
    current, upcoming = data.get("current", []), data.get("upcoming", [])
    # Weekly on a Thursday, but daily over the holidays: the label says which it is.
    when = [starts_when(parse_time(item["start"]), now) for item in upcoming]
    later = "、".join(item["title"] for item, label in zip(upcoming[:2], when) if label == when[0])
    _card(canvas, EPIC_CARD, "epic_bar", "本周免费", logo=_logo("epic", 20),
          detail=f"{when[0]}：{later}" if later else "")
    cards = [(item, "") for item in current[:2]] + list(zip(upcoming, when))[:2 - len(current[:2])]
    left, right = EPIC_CARD[0] + 8, EPIC_CARD[2] - 8
    if not cards:
        canvas.text((left, 140), "本周暂无免费游戏" if payload["epic"]["state"] != "unavailable"
                    else "Epic 数据暂不可用", 15, "muted", anchor="lm")
        return
    top, bottom = EPIC_CARD[1] + HEADER + 4, EPIC_CARD[3] - 8
    width = (right - left - 10) // 2
    for index, (item, next_label) in enumerate(cards):
        x = left + index * (width + 10)
        image = images.get(item.get("image"))
        if image is not None:
            canvas.image.paste(_cover(image, (width, bottom - top)), (x, top))
        else:
            canvas.draw.rectangle((x, top, x + width, bottom), fill=canvas.color("panel"))
            draw_icon(canvas.draw, "gift", (x + width / 2 - 18, top + 18), 36, canvas.color("ink"),
                      canvas.color("panel"))
        canvas.draw.rectangle((x, bottom - 22, x + width, bottom), fill=canvas.color("band"))
        end, start = parse_time(item.get("end")), parse_time(item.get("start"))
        meta = (f"{start.astimezone(now.tzinfo):%m/%d} 开始" if next_label and start else
                epic_end_label(end, now) if end else "")
        # The deadline is what matters here: bold on the band, and the days left on the cover's corner
        # (crimson on the last day).
        meta_width = canvas.text((x + width - 6, bottom - 11), meta, 12, (255, 255, 255), anchor="rm")
        left_text = time_left(end, now) if end and not next_label else ""
        if left_text:
            last_day = "小时" in left_text
            _corner_chip(canvas, x + width, top, left_text, "major" if last_day else "gold",
                         "badge_ink" if last_day else (20, 20, 20))
        title_x = x + 6 + _game_icon(canvas, payload, images, item["title"], (x + 6, bottom - 19), 16)
        canvas.text((title_x, bottom - 11), item["title"], 13, (255, 255, 255), anchor="lm",
                    width=x + width - meta_width - 10 - title_x)
        tag = next_label or "免费领"
        tag_width = canvas.width(tag, 12) + 12
        canvas.draw.rectangle((x, top, x + tag_width, top + 18),
                              fill=canvas.color("maintenance" if next_label else "major"))
        canvas.text((x + tag_width / 2, top + 9), tag, 12, "badge_ink", anchor="mm")
        _round_corners(canvas, (x, top, x + width, bottom), 8)


def platform_families(platforms):
    """The families of IGDB's platform abbreviations ('PS5', 'Series X|S', 'Switch 2', 'Mac'...) in
    ``PLATFORMS`` order; platforms outside them are left out."""
    found = set()
    for name in platforms or ():
        key = str(name).strip().lower()
        if key in ("pc", "mac", "linux", "windows", "steamos"):
            found.add("PC")
        elif key.startswith("ps"):
            found.add("PS")
        elif key.startswith(("series x", "xbox", "xone", "x360", "xsx")):
            found.add("Xbox")
        elif key.startswith(("switch", "ns", "wii", "3ds")):
            found.add("Switch")
    return [family for family in PLATFORMS if family in found]


def _platform_frame(canvas, box, families, radius):
    """A thin frame round a game's picture in its platforms' colours, split side by side from left to
    right (one platform frames it whole)."""
    x0, y0, x1, y1 = (round(value) for value in box)
    size = (x1 - x0 + 1, y1 - y0 + 1)
    ring = Image.new("L", size, 0)
    ImageDraw.Draw(ring).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, outline=255,
                                           width=PLATFORM_FRAME)
    colours = Image.new("RGB", size)
    draw = ImageDraw.Draw(colours)
    for index, family in enumerate(families):
        draw.rectangle((round(size[0] * index / len(families)), 0, size[0], size[1]),
                       fill=canvas.color(f"platform_{family.lower()}"))
    canvas.image.paste(colours, (x0, y0), ring)


def _upcoming(canvas, payload, images, now):
    data = payload["upcoming"]["data"]
    items = data.get("items", [])
    source_name = data.get("source") or ""
    logo = _logo("igdb" if source_name == "IGDB" else "steam", 18)
    if source_name == "IGDB" and logo is not None:
        # IGDB's logo is black lettering: it takes the page's ink, so it stays bright at night.
        logo = _inked(logo, canvas.color("ink"))
    detail = "IGDB 期待度排行" if source_name == "IGDB" else "Steam 热门即将推出" if source_name else ""
    wished = ((payload.get("wishlist") or {}).get("data") or {}).get("items") or []
    count, gap = (3 if wished else 4), 8
    families = [platform_families(item.get("platforms")) for item in items[:count]]
    # The frames' colours, named in the header in place of the detail.
    legend = [(family, f"platform_{family.lower()}") for family in PLATFORMS
              if any(family in shown for shown in families)]
    _card(canvas, UPCOMING_CARD, "upcoming_bar", "即将发售", logo=logo, detail=detail, legend=legend)
    left, right = UPCOMING_CARD[0] + 8, UPCOMING_CARD[2] - 8
    top = UPCOMING_CARD[1] + HEADER + 4
    if wished:
        _wishlist(canvas, payload, images, (right - WISHLIST_W, top, right, UPCOMING_CARD[3] - 8),
                  wished[:WISHLIST_ROWS])
        right -= WISHLIST_W + 12
    if not items:
        canvas.text((left, 260), "新作列表暂不可用", 14, "muted", anchor="lm")
        return
    width = (right - left - gap * (count - 1)) // count
    for index, item in enumerate(items[:count]):
        x = left + index * (width + gap)
        box = (x, top, x + width, top + 46)
        image = images.get(item.get("image"))
        if image is not None:
            canvas.image.paste(_cover(image, (width, 46)), (x, top))
        else:
            canvas.draw.rectangle(box, fill=canvas.color("panel"))
            draw_icon(canvas.draw, "rocket", (x + width / 2 - 12, top + 11), 24, canvas.color("ink"),
                      canvas.color("panel"))
        # How soon it comes out, on the cover's corner: crimson for today or tomorrow.
        stamp = parse_time(item.get("date"))
        soon = days_until(stamp, now) if stamp else ""
        if soon:
            _corner_chip(canvas, x + width, top, soon, "major" if soon in ("今天", "明天") else "upcoming_bar")
        _round_corners(canvas, box, 6)
        if families[index]:
            _platform_frame(canvas, box, families[index], 6)
        name_x = x + _game_icon(canvas, payload, images, item["name"], (x, top + 49), 14)
        canvas.text((name_x, top + 56), item["name"], 12, anchor="lm", width=x + width - name_x)
        when = (f"{stamp.astimezone(now.tzinfo):%m/%d} 周{WEEKDAYS[stamp.astimezone(now.tzinfo).weekday()]}"
                if stamp else (item.get("date_text") or "日期待定"))
        calendar_mark = _asset_icon("icon-calendar", 13)
        if calendar_mark is not None:
            _paste(canvas, calendar_mark, (x, top + 63))
        else:
            draw_icon(canvas.draw, "calendar", (x, top + 64), 11, canvas.color("ink"), canvas.color("paper"))
        # The release date in bold ink, then the game's platforms by their marks at the row's right
        # end; when they leave too little room, the date goes without its weekday.
        marks = [mark for mark in (_platform_mark(canvas, family, ROW_MARK) for family in families[index]) if mark]
        marks_width = sum(mark.width for mark in marks) + ROW_GAP * max(0, len(marks) - 1)
        room = width - 15 - (marks_width + 5 if marks else 0)
        if stamp and canvas.width(when, 12) > room:
            when = f"{stamp.astimezone(now.tzinfo):%m/%d}"
        canvas.text((x + 15, top + 70), when, 12, anchor="lm", width=room)
        mark_x = x + width - marks_width
        for mark in marks:
            _paste(canvas, mark, (mark_x, top + 70 - mark.height / 2))
            mark_x += mark.width + ROW_GAP


def _wishlist(canvas, payload, images, box, items):
    """Steam's most wishlisted coming games down a column: a heading, then each game's rank in the
    card's cobalt, its small Steam icon (when it has one) and its name in ink."""
    left, top, right, bottom = box
    canvas.rule((left - 6, top + 2, left - 6, bottom - 2))
    draw_icon(canvas.draw, "heart", (left, top + 2), 11, canvas.color("upcoming_bar"), canvas.color("paper"))
    canvas.text((left + 15, top + 8), "愿望单最多", 12, anchor="lm")
    row_h = (bottom - top - 18) / max(1, WISHLIST_ROWS)
    for index, item in enumerate(items):
        middle = top + 18 + row_h * (index + 0.5)
        canvas.text((left + 5, middle), str(index + 1), 12, "upcoming_bar", anchor="mm")
        name = item.get("name") or ""
        name_x = left + 15 + _game_icon(canvas, payload, images, name, (left + 15, middle - WISHLIST_ICON / 2),
                                        WISHLIST_ICON)
        # A long name steps down a size before it is cut short.
        size = 11 if canvas.width(name, 11) <= right - name_x else 10
        canvas.text((name_x, middle), name, size, anchor="lm", width=right - name_x)


def _initials(name):
    """'DOP 4: Draw One Part' -> 'DOP4'; 'Super Mario 64' -> 'SM64'."""
    words = re.findall(r"[A-Za-z0-9]+", str(name or "").split(":")[0])
    if len(words) == 1:
        return words[0][:4].upper()
    return "".join(word if word.isdigit() or word.isupper() else word[0] for word in words)[:4].upper() or "?"


def coverage_label(data, now):
    """'本周' once a full week of runs is counted, otherwise the honest '近 N 小时/天'."""
    since = parse_time(data.get("since"))
    if since is None:
        return ""
    span = (now - since).total_seconds()
    if span >= 7 * 86400 - 3600:
        return "本周"
    if span >= 2 * 86400:
        return f"近 {int(span // 86400)} 天"
    return f"近 {max(1, int(span // 3600))} 小时"


def _record_chip(canvas, right, middle):
    """A gold WR tag ending at ``right``; its width."""
    width = canvas.width("WR", 10) + 8
    canvas.draw.rounded_rectangle((right - width, middle - 7, right, middle + 7), radius=3, fill=canvas.color("gold"))
    canvas.text((right - width / 2, middle), "WR", 10, (20, 20, 20), anchor="mm")
    return width


def _speedruns(canvas, payload, images, now):
    data = payload["speedrun"]["data"]
    games = data.get("top", [])
    window = coverage_label(data, now)
    detail = f"speedrun.com · {window}新验证 {data.get('total', 0):,} 次" if games else "speedrun.com"
    _card(canvas, SPEED_CARD, "speed_bar", "速通周榜", logo=_logo("speedrun", 18), detail=detail)
    left, right = SPEED_CARD[0] + 8, SPEED_CARD[2] - 8
    if not games:
        canvas.text((left, 400), "正在统计 speedrun.com 新验证的成绩", 13, "muted", anchor="lm")
        return
    gap = 10
    width = (right - left - gap * 2) // 3
    top = SPEED_CARD[1] + HEADER + 4
    for index, game in enumerate(games[:3]):
        x = left + index * (width + gap)
        if index:
            canvas.rule((x - gap / 2, top, x - gap / 2, SPEED_CARD[3] - 8))
        cover = images.get(game.get("cover"))
        cover_left = x
        box = (cover_left, top, cover_left + 36, top + 48)
        if cover is not None:
            canvas.image.paste(_cover(cover, (36, 48)), (cover_left, top))
        else:
            # No box art anywhere (mobile-only games): a lettered tile in the cover slot.
            canvas.draw.rectangle(box, fill=canvas.color("band"))
            canvas.text((cover_left + 18, top + 20), _initials(game.get("name")), 11, (255, 255, 255), anchor="mm")
            draw_icon(canvas.draw, "trophy", (cover_left + 12, top + 30), 12, canvas.color("gold"), canvas.color("band"))
        _round_corners(canvas, box, 6)
        draw_image_badge(canvas.image, canvas.draw, (cover_left + 3, top + 3), index + 1,
                         font=canvas.font(9, True), padding=(2, 1))
        text_left = cover_left + 44
        for line_index, line in enumerate(canvas.wrap(game.get("name") or "", 12, width - 44, 2)):
            canvas.text((text_left, top + 1 + line_index * 15), line, 12, anchor="la")
        meta = " · ".join(part for part in (f"{game.get('week_runs', 0)} 次验证", str(game.get("released") or ""))
                          if part)
        canvas.text((text_left, top + 40), meta, 11, "muted", anchor="lm", width=width - 44)
        for run_index, run in enumerate(game.get("runs", [])[:2]):
            y = top + 58 + run_index * 30
            canvas.draw.ellipse((x, y + 3, x + 8, y + 11), fill=canvas.color("speed_bar"), outline=canvas.color("ink"))
            time_text = run_time(run["seconds"])
            time_width = canvas.text((x + width, y + 7), time_text, 12, anchor="rm")
            if run.get("record"):
                # A world record: a gold WR tag before its time.
                time_width += _record_chip(canvas, x + width - time_width - 4, y + 7) + 4
            canvas.text((x + 13, y + 7), run.get("category") or "", 11, anchor="lm", width=width - time_width - 19)
            flag = images.get(flag_url(run.get("country")))
            runner_x = x + 13
            if flag is not None:
                small = ImageOps.contain(flag, (16, 11), Image.Resampling.LANCZOS)
                canvas.image.paste(small, (runner_x, y + 15))
                runner_x += small.width + 4
            verified = parse_time(run.get("verified"))
            when = ago(verified, now) if verified else ""
            when_width = canvas.text((x + width, y + 20), when, 10, "muted", anchor="rm")
            canvas.text((runner_x, y + 20), run.get("runner") or "", 11, "muted", anchor="lm",
                        width=x + width - when_width - 6 - runner_x)


def render_page(dimensions, payload, settings, now, images):
    now = local_now(now)
    canvas = PageCanvas(_palette(settings), family=settings.get("fontFamily") or "Microsoft YaHei")
    pasted = paste_local_wordmark(canvas.image, ASSETS / "title_wordmark.png", (12, 6, 212, 50), align="left")
    if pasted:
        title_right = pasted[2]
    else:
        title_right = 16 + canvas.text((16, 27), "科技与游戏", 30, anchor="lm")
    date_left = 788 - canvas.text((788, 27), f"{now:%m.%d} 周{WEEKDAYS[now.weekday()]} {now:%H:%M}", 16, anchor="rm")
    # Between the title and the date: where the page's data comes from, by the sources' own logos.
    canvas.image.info["header_sources"] = _header_sources(canvas, title_right + 16, date_left - 16)
    canvas.rule((12, 52, 788, 52), "ink", 2)
    _status(canvas, payload)
    _papers(canvas, payload, now, images)
    _epic(canvas, payload, images, now)
    _upcoming(canvas, payload, images, now)
    _speedruns(canvas, payload, images, now)
    result = canvas.image
    if tuple(dimensions) != (800, 480):
        result = result.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return result
