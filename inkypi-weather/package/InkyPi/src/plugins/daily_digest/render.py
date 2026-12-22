"""800 x 480 万象速览 page: the world and the day off, set like a ledger with thin rules.

Header: the art-type title, a line of classical poetry (一言) with its work and poet, today's date.

- The newest headlines of DW 中文, 纽约时报中文网 and 少数派, each outlet beside a bar of its brand
  colour (DW Blue, the Times' black, 少数派 red): its latest story leads, the next ones follow. The
  latest story's own picture fills the outlet's block behind them, edge to edge between the rules, and
  is pale only under the lines of type.
- The sky at the right: the month's Webb or Hubble picture, filling the column to its edges, and the live sun
  (SDO's 193 Å picture), its corona fading into the page. Beside the sun today's xkcd and yesterday's
  Wordle answer take turns by the hour.
- The foot: a music chart's top three with their covers (NetEase's soaring, new, original and hot
  songs and Billboard's Hot 100 take turns by the hour), and the first three of Douban's films now
  showing and of its American series, as posters with their ratings.

Every part names its source by the official logo; one with nothing at hand gives its room to the
others. The odds and the money are on 世界赔率榜 and 资金雷达.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from utils.flat_icons import draw_icon
from utils.image_badges import draw_image_badge
from utils.ledger_page import draw_line_icon
from utils.local_wordmark import load_source_logo
from utils.content_fonts import ContentCanvas as PageCanvas
from utils.picture_grounds import light_on_dark
from utils.theme_utils import contrast_ratio


ASSETS = Path(__file__).resolve().parent / "assets"
LOGOS = ASSETS / "logos"
TITLE = ASSETS / "title_wordmark.png"
WEEKDAYS = "一二三四五六日"
DAY = {"paper": (255, 255, 255), "ink": (18, 26, 32), "muted": (58, 69, 77), "rule": (166, 166, 166),
       "track": (226, 229, 233), "up": (22, 150, 96), "down": (214, 62, 72), "flat": (120, 128, 136)}
NIGHT = {"paper": (0, 0, 0), "ink": (237, 241, 234), "muted": (198, 208, 213), "rule": (90, 90, 90),
         "track": (44, 48, 54), "up": (74, 222, 148), "down": (255, 112, 118), "flat": (150, 158, 166)}
# The amber of a rating's star and the crimson of a new song's tag (day, night).
ACCENTS = {"star": ((217, 119, 6), (255, 178, 64)), "new": ((200, 30, 50), (255, 96, 112))}
# NYT Games' own tile colours (Wordle's green), as its icon prints them.
WORDLE_GREEN = (0x6A, 0xAA, 0x64)
# A logo whose dark lettering would vanish on the night page: "ink" turns its near-black parts to the
# night ink (the default), "invert" lightens its dark colours keeping their hues (a navy wordmark).
NIGHT_LOGOS = {"dw": "invert"}

HEADER_RULE = 56
BODY_TOP = 62
GRID_BOTTOM = 314
# The headlines end here; the sky and the game stand beyond the rule between them.
NEWS_RIGHT, DIVIDER, SKY_LEFT = 520, 532, 544
LEFT, RIGHT = 10, 790
# The foot is tall enough for album covers and posters people can make out on the panel.
MEDIA = (10, 324, 790, 476)
# The month's picture, and the sun and the comic beneath it.
SPACE_HEIGHT = 104
SUN_SIZE = 92
# SDO's disk reaches this share of its picture's half-width; past it the corona fades out, and past
# SUN_CROP nothing is kept (the caption SDO prints along the bottom-left corner starts at 0.93).
SUN_DISK = 0.78
SUN_CROP = 0.9
# By day the corona's colours are lifted this much (the disk keeps its own).
CORONA_LIFT = 1.9
# The foot's pictures: where they start below each panel's heading, the room between them, their
# corners and the small rank labels on them.
ART_TOP = 24
ART_GAP = 10
ART_RADIUS = 5
# A poster's rating sits on the picture itself: white figures this size in a thin halo of this ink.
RATING_SIZE = 13
RATING_HALO = 2
RATING_HALO_INK = (18, 26, 32)
# A song's move on its cover, the same way: its arrow green for places gained, red for places lost.
MOVE_SIZE = 12
MOVE_INKS = {"up": (22, 163, 74), "down": (220, 38, 38)}
# A single's release day reads as a day within this many days, else as its year.
RECENT_DAYS = 60
NETEASE_ORDER = (19723756, 3779629, 2884035, 3778678)
# The charts in turn: NetEase's four, then Billboard's Hot 100.
MUSIC_ORDER = (*NETEASE_ORDER, "billboard")
# An outlet's rows: its logo's, its latest headline's (a size up) and each further one's.
NEWS_HEAD, NEWS_LEAD, NEWS_LINE = 23, 22, 19
NEWS_GAP = 3
LEAD_SIZES, HEADLINE_SIZES = (16, 15, 14), (13, 12)
# How much of a story's picture is left under a line of type, and how softly that begins.
PICTURE_UNDER_TYPE, PICTURE_SOFTNESS = 0.1, 7
MEDIA_ROWS = 3


def _palette(settings):
    theme = (settings or {}).get("_inkypi_theme") or {}
    night = theme.get("mode", (settings or {}).get("themeMode")) == "night"
    palette = dict(NIGHT if night else DAY)
    for name, (day, dark) in ACCENTS.items():
        palette[name] = dark if night else day
    return palette, night


# --- shared pieces -------------------------------------------------------------------------------

def logo(name, height, night, ink):
    """A source's official logo ``height`` px tall in its own colours; by night its dark lettering
    turns light (NIGHT_LOGOS)."""
    art = load_source_logo(LOGOS / f"{name}.png", height, ink if night and NIGHT_LOGOS.get(name) != "invert" else None)
    if art is not None and night and NIGHT_LOGOS.get(name) == "invert":
        art = Image.merge("RGBA", (*light_on_dark(art.convert("RGB")).split(), art.getchannel("A")))
    return art


def _paste_logo(canvas, night, name, x, middle, height, *, right=False):
    art = logo(name, height, night, canvas.color("ink"))
    if art is None:
        return 0
    left = x - art.width if right else x
    canvas.image.paste(art, (round(left), round(middle - art.height / 2)), art)
    return art.width


def short_date(value):
    """"2026-10-29" -> "10.29"."""
    text = str(value or "")
    return f"{text[5:7]}.{text[8:10]}" if len(text) >= 10 else ""


# --- header ----------------------------------------------------------------------------------------

def poem_credit(poem):
    work = f"《{poem['work']}》" if poem.get("work") else ""
    who = poem.get("author") or ""
    return f"—— {who}{work}" if who or work else ""


def _header(canvas, night, payload, now):
    title = load_source_logo(TITLE, 42, canvas.color("ink") if night else None)
    if title is not None:
        canvas.image.paste(title, (10, 7), title)
        x = 10 + title.width + 18
    else:
        x = 14 + canvas.text((14, 28), "万象速览", 30, anchor="lm") + 18
    # The date at the right; the line of verse has the rest of the header.
    date_w = canvas.text((790, 27), f"{now:%m.%d} 周{WEEKDAYS[now.weekday()]}  {now:%H:%M}", 17, anchor="rm")
    right = 790 - date_w - 16
    poem = (payload.get("poem") or {}).get("data") or {}
    if poem.get("text"):
        x += _paste_logo(canvas, night, "hitokoto", x, 21, 20) + 8
        canvas.text((x, 21), poem["text"], 17, anchor="lm", width=right - x)
        credit = poem_credit(poem)
        if credit:
            canvas.text((x, 44), credit, 11, "muted", anchor="lm", width=right - x, bold=False)
    canvas.rule((10, HEADER_RULE, 790, HEADER_RULE), "ink", 2)


# --- the month's picture and the sun ----------------------------------------------------

def sun_disc(picture, size, *, night=False):
    """SDO's sun ``size`` px across on a clear ground: the disk whole (its dark coronal holes too),
    the corona fading out with its own light, and nothing past SUN_CROP (the corner caption). On
    the white day page the corona is lifted to a warm glow: its dim brown would read as a smudge."""
    art = ImageOps.fit(picture.convert("RGB"), (size, size), Image.Resampling.LANCZOS)
    centre, half = (size - 1) / 2, size / 2
    radial = Image.new("L", (size, size), 0)
    pixels = radial.load()
    for y in range(size):
        for x in range(size):
            distance = math.hypot(x - centre, y - centre) / half
            if distance <= SUN_DISK:
                pixels[x, y] = 255
            elif distance < SUN_CROP:
                pixels[x, y] = round(255 * (SUN_CROP - distance) / (SUN_CROP - SUN_DISK))
    glow = art.convert("L").point(lambda value: min(255, value * 3))
    disk = radial.point(lambda value: 255 if value == 255 else 0)
    alpha = ImageChops.lighter(ImageChops.multiply(glow, radial), disk)
    if not night:
        art = Image.composite(art, art.point(lambda value: min(255, round(value * CORONA_LIFT))),
                              disk.filter(ImageFilter.GaussianBlur(size / 80)))
    art.putalpha(alpha)
    return art


def _filling(picture, box):
    left, top, right, bottom = box
    return ImageOps.fit(picture.convert("RGB"), (right - left, bottom - top), Image.Resampling.LANCZOS, centering=(0.5, 0.4))


def _space(canvas, night, box, space, picture):
    """The month's picture over its telescope's logo, its day and its title."""
    left, top, right, bottom = box
    room = (DIVIDER + 1, HEADER_RULE + 2, right + 1, bottom - 40)
    canvas.image.paste(_filling(picture, room), room[:2])
    middle = bottom - 28
    webb = space.get("name") == "webb"
    x = left + _paste_logo(canvas, night, "esa_webb" if webb else "esa_hubble", left, middle, 19) + 6
    canvas.text((x, middle), "韦布本月图" if webb else "哈勃本月图", 13, anchor="lm")
    canvas.text((right, middle), short_date(space.get("time")), 11, "muted", anchor="rm", bold=False)
    canvas.text((left, bottom - 11), space.get("title"), 12, anchor="lm", width=right - left, bold=False)


def _sun(canvas, night, left, top, size, picture, taken):
    """The live sun over its observatory's logo; the disc's clear margin hangs out of the column."""
    disc = sun_disc(picture, size, night=night)
    canvas.image.paste(disc, (left - 6, top), disc)
    middle = top + size + 5
    x = left + _paste_logo(canvas, night, "sdo", left, middle, 18) + 4
    canvas.text((x, middle), f"太阳 {taken}" if taken else "太阳此刻", 12, anchor="lm")


def _sky(canvas, night, box, payload, images):
    """The column at the right: the month's picture, then the sun and the game side by side. Without the
    picture the sun and the game stand one over the other."""
    left, top, right, bottom = box
    space = payload.get("space") or {}
    picture = images.get("space") if space else None
    sun, game = images.get("sun"), _game(payload)
    slot = payload.get("sun_slot")
    taken = (datetime.fromtimestamp(slot, timezone.utc).astimezone(payload.get("_zone")).strftime("%H:%M")
             if slot else "")
    split = top + SPACE_HEIGHT + 40
    if picture is not None and sun is None and game is None:
        _space(canvas, night, box, space, picture)
        return
    if picture is not None:
        _space(canvas, night, (left, top, right, split), space, picture)
        canvas.rule((left, split, right, split), "rule")
        if sun is not None:
            _sun(canvas, night, left, split + 6, SUN_SIZE, sun, taken)
        if game is not None:
            game(canvas, night, (left + SUN_SIZE + 4 if sun is not None else left, split + 2, right, bottom))
        return
    middle = bottom - 116 if sun is not None else top
    if sun is not None:
        size = middle - top - 22 if game is not None else min(right - left, bottom - top - 24)
        _sun(canvas, night, round((left + right - size) / 2), top, size, sun, taken)
    if game is not None:
        if sun is not None:
            canvas.rule((left, middle - 4, right, middle - 4), "rule")
        game(canvas, night, (left, middle, right, bottom))


# --- headlines ----------------------------------------------------------------------------------------

NEWS_SOURCES = (("dw", "德国之声"), ("nyt", "中文网"), ("sspai", "少数派"))
# Each source's logo height in its heading: the NYT's wide masthead a little lower.
NEWS_LOGO_HEIGHTS = {"dw": 17, "nyt": 16, "sspai": 17}
# The bar beside each outlet's stories: DW Blue #002D5A (dw.com's own interface; its 2012 symbol is
# #012D5B), the Times' black (its nameplate), and 少数派 red #D71A1B (sspai.com's --sspai-red, the same in
# its light and dark themes).
NEWS_BRANDS = {"dw": (0x00, 0x2D, 0x5A), "nyt": (0x00, 0x00, 0x00), "sspai": (0xD7, 0x1A, 0x1B)}
# A brand colour this close to the page (DW's navy and the Times' black by night) is lightened for the
# bar, its hue kept, the way its logo is.
NEWS_EDGE_CONTRAST = 3.0


def brand_edge(colour, paper):
    """An outlet's brand colour as the bar beside its stories: itself where it shows on ``paper``, else
    its lightness inverted with its hue kept (navy to a pale blue, black to white)."""
    colour = tuple(colour[:3])
    if contrast_ratio(colour, paper) >= NEWS_EDGE_CONTRAST:
        return colour
    return light_on_dark(Image.new("RGB", (1, 1), colour)).getpixel((0, 0))


def news_shares(counts, height):
    """How many headlines each outlet shows in ``height``: one each, then one more at a time in turn."""
    shares = [min(1, count) for count in counts]
    used = len(counts) * (NEWS_HEAD + NEWS_LEAD) + (len(counts) - 1) * NEWS_GAP
    while used + NEWS_LINE <= height:
        index = min((index for index, count in enumerate(counts) if shares[index] < count),
                    key=lambda index: (shares[index], index), default=None)
        if index is None:
            break
        shares[index] += 1
        used += NEWS_LINE
    return shares


def _fitted(canvas, text, sizes, width):
    return next((size for size in sizes if canvas.width(text, size) <= width), sizes[-1])


def _story_picture(canvas, box, picture, lines):
    """The latest story's picture filling its outlet's block, pale under each of ``lines`` (the boxes of
    the type to be written over it)."""
    left, top, right, bottom = box
    art = _filling(picture, box)
    mask = Image.new("L", art.size, 255)
    pale = ImageDraw.Draw(mask)
    for x_left, y_top, x_right, y_bottom in lines:
        pale.rectangle((x_left - left - 20, y_top - top - 6, x_right - left + 14, y_bottom - top + 6),
                       fill=round(255 * PICTURE_UNDER_TYPE))
    canvas.image.paste(art, (left, top), mask.filter(ImageFilter.GaussianBlur(PICTURE_SOFTNESS)))


def _news(canvas, night, box, payload, images):
    """Each outlet's logo and how fresh it is, its latest headline a size up, the next ones beneath."""
    left, top, right, bottom = box
    feeds = [(name, label, items) for name, label in NEWS_SOURCES
             if (items := (((payload.get("news") or {}).get(name) or {}).get("data") or {}).get("items"))]
    if not feeds:
        canvas.text(((left + right) / 2, (top + bottom) / 2), "新闻暂不可用", 14, "muted", anchor="mm", bold=False)
        return
    shares = news_shares([len(items) for _name, _label, items in feeds], bottom - top)
    used = sum(NEWS_HEAD + NEWS_LEAD + (share - 1) * NEWS_LINE for share in shares)
    gap = min(14, (bottom - top - used) / max(1, len(feeds) - 1)) if len(feeds) > 1 else 0
    x, y = left + 12, top
    edge_right, block_top = (DIVIDER if right < DIVIDER else right + 1), HEADER_RULE + 2
    for index, ((name, label, items), share) in enumerate(zip(feeds, shares)):
        height = NEWS_HEAD + NEWS_LEAD + (share - 1) * NEWS_LINE
        last = index == len(feeds) - 1
        block_bottom = min(bottom + 8, round(y + height + 6)) if last else round(y + height + gap / 2 - 1)
        canvas.draw.rectangle((left, block_top, left + 3, block_bottom - 1),
                              fill=brand_edge(NEWS_BRANDS[name], canvas.color("paper")))
        lines = []
        for row, item in enumerate(items[:share]):
            line_y = y + NEWS_HEAD + (NEWS_LEAD / 2 if row == 0 else NEWS_LEAD + (row - 0.5) * NEWS_LINE)
            size = _fitted(canvas, item["title"], LEAD_SIZES if row == 0 else HEADLINE_SIZES, right - x)
            lines.append((line_y, item["title"], size, min(right - x, canvas.width(item["title"], size))))
        middle, mark = y + NEWS_HEAD / 2, logo(name, NEWS_LOGO_HEIGHTS.get(name, 16), night, canvas.color("ink"))
        # The time stands beside the name, so the picture has its corner to itself.
        age = ago(items[0].get("time"), payload.get("_now"))
        label_x = x + (mark.width if mark is not None else 0) + 7
        clock_x = label_x + canvas.width(label, 13) + 12
        picture = images.get(f"news-{name}")
        if picture is not None:
            head_right = clock_x + 17 + canvas.width(age, 11, bold=False) if age else clock_x - 12
            _story_picture(canvas, (left + 4, block_top, edge_right, block_bottom), picture, [
                (x, middle - 8, head_right, middle + 8),
                *((x, line_y - size * 0.6, x + width, line_y + size * 0.6) for line_y, _title, size, width in lines)])
        _paste_logo(canvas, night, name, x, middle, NEWS_LOGO_HEIGHTS.get(name, 16))
        canvas.text((label_x, middle), label, 13, anchor="lm")
        if age:
            draw_line_icon(canvas.image, "clock", clock_x, middle, 13, canvas.color("muted"))
            canvas.text((clock_x + 17, middle), age, 11, "muted", anchor="lm", bold=False)
        for line_y, title, size, _width in lines:
            canvas.text((x, line_y), title, size, anchor="lm", width=right - x)
        if not last:
            canvas.rule((left, block_bottom, edge_right, block_bottom), "rule")
        y, block_top = y + height + gap, block_bottom + 1


def ago(stamp, now):
    """How long ago an ISO time was, briefly: 刚刚 / 25 分钟前 / 3 小时前 / 2 天前."""
    try:
        then = datetime.fromisoformat(str(stamp))
    except ValueError:
        return ""
    now = now or datetime.now(timezone.utc)
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    minutes = max(0, int((now - then).total_seconds() // 60))
    if minutes < 2:
        return "刚刚"
    if minutes < 60:
        return f"{minutes} 分钟前"
    if minutes < 48 * 60:
        return f"{minutes // 60} 小时前"
    return f"{minutes // 1440} 天前"


# --- the game: yesterday's Wordle and today's xkcd by turns ---------------------------------------------

def _wordle_tile(canvas, night, box, wordle):
    left, top, right, bottom = box
    middle = top + 11
    x = left + _paste_logo(canvas, night, "wordle", left, middle, 17) + 6
    canvas.text((x, middle), "Wordle 昨日", 12, anchor="lm", width=right - x)
    gap = 3
    side = min(27, (right - left - gap * 4) // 5)
    x, y = left + (right - left - (side * 5 + gap * 4)) / 2, (top + bottom - side) / 2 - 1
    font = canvas.font(round(side * 0.62), True)
    for letter in wordle["solution"]:
        canvas.draw.rectangle((x, y, x + side, y + side), fill=WORDLE_GREEN)
        canvas.draw.text((x + side / 2, y + side / 2 + 1), letter, font=font, fill=(255, 255, 255), anchor="mm")
        x += side + gap
    number = f"第 {wordle['number']} 题 · " if wordle.get("number") else ""
    canvas.text(((left + right) / 2, y + side + 13), f"{number}{short_date(wordle.get('day'))}", 11, anchor="mm",
                bold=False)
    canvas.text(((left + right) / 2, bottom - 9), "今天的题不剧透", 11, "muted", anchor="mm", bold=False)


COMIC_BODY_TOP = 22
COMIC_WIDE = 2.2


def comic_view(picture, size):
    """The comic fitted whole into ``size``; a strip much wider than the room shows its first panel
    (its left end, as wide as the room's shape) instead of shrinking to a ribbon."""
    picture = picture.convert("RGB")
    if picture.width / picture.height > COMIC_WIDE:
        picture = picture.crop((0, 0, round(picture.height * size[0] / size[1]), picture.height))
    return ImageOps.contain(picture, size, method=Image.Resampling.LANCZOS)


def _xkcd_tile(canvas, night, box, comic, picture):
    """Today's xkcd: its official site logo and number, the comic, then its title."""
    left, top, right, bottom = box
    canvas.image.info["daily_digest_xkcd"] = {"box": list(box)}
    middle = top + 11
    if not _paste_logo(canvas, night, "xkcd", left, middle, 17):
        canvas.text((left, middle), "xkcd", 12, anchor="lm")
    canvas.text((right, middle), f"今日漫画 #{comic['num']}", 11, "muted", anchor="rm", bold=False)
    room = (left, top + COMIC_BODY_TOP, right, bottom - 18)
    view = comic_view(picture, (room[2] - room[0], room[3] - room[1]))
    if night:
        view = light_on_dark(view)
    canvas.image.paste(view, (round((room[0] + room[2] - view.width) / 2), round((room[1] + room[3] - view.height) / 2)))
    canvas.text(((left + right) / 2, bottom - 8), comic["title"], 12, anchor="mm", width=right - left)


def _xkcd_ready(payload):
    """Whether the tile can draw today's xkcd: its reading and its picture are both at hand."""
    comic = (payload.get("xkcd") or {}).get("data") or {}
    return comic.get("kind") == "xkcd" and bool(comic.get("num")) and payload.get("_xkcd_image") is not None


def _game(payload):
    """What draws the game now, or None: xkcd on odd hours and Wordle on even ones, either alone always."""
    wordle = (payload.get("wordle") or {}).get("data") or {}
    if _xkcd_ready(payload) and (not wordle.get("solution") or payload["_now"].hour % 2 == 1):
        return lambda canvas, night, box: _xkcd_tile(canvas, night, box, payload["xkcd"]["data"], payload["_xkcd_image"])
    if wordle.get("solution"):
        return lambda canvas, night, box: _wordle_tile(canvas, night, box, wordle)
    return None


# --- the foot: songs, films, series -------------------------------------------------------------------

def music_charts(music):
    """The charts at hand (each one's data), in the page's order."""
    music = music or {}
    return [((music.get(chart_id) or {}).get("data") or {}) for chart_id in MUSIC_ORDER
            if ((music.get(chart_id) or {}).get("data") or {}).get("tracks")]


def music_chart(music, now):
    """The NetEase chart the page shows this hour: the soaring, new, original and hot charts take
    turns hour by hour, so each is up a few times a day; one that failed gives its hours to the rest."""
    charts = music_charts(music)
    return charts[now.hour % len(charts)] if charts else None


def _artwork(canvas, picture, box):
    """A cover or poster filling ``box`` with softly rounded corners and no frame; without its picture
    the slot keeps a quiet tile, so the title below still reads as one of the row."""
    left, top, right, bottom = (round(value) for value in box)
    size = (right - left, bottom - top)
    if picture is None:
        canvas.draw.rounded_rectangle((left, top, right - 1, bottom - 1), radius=ART_RADIUS, fill=canvas.color("track"))
        return
    tile = ImageOps.fit(picture.convert("RGB"), size, Image.Resampling.LANCZOS)
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=ART_RADIUS, fill=255)
    canvas.image.paste(tile, (left, top), mask)


def _rank(canvas, x, y, rank):
    """The item's place, inside the artwork's top-left corner and clear of its footnotes."""
    draw_image_badge(canvas.image, canvas.draw, (x, y), str(rank), font=canvas.font(9, True))


def _rating_mark(canvas, right, bottom, rating):
    """A rating straight on the poster's foot, no plate: the amber star and the score in white, each
    edged in a thin dark halo so they read on a bright poster as on a dark one."""
    text = f"{rating:.1f}"
    font = canvas.font(RATING_SIZE, True)
    width = canvas.draw.textlength(text, font=font)
    middle = bottom - RATING_SIZE / 2 - 2
    canvas.draw.text((right - 2, middle), text, font=font, fill=(255, 255, 255), anchor="rm",
                     stroke_width=RATING_HALO, stroke_fill=RATING_HALO_INK)
    star = right - 2 - width - 15
    halo = RATING_HALO
    draw_icon(canvas.draw, "star", (star - halo, middle - 7 - halo), 13 + 2 * halo, RATING_HALO_INK, RATING_HALO_INK)
    draw_icon(canvas.draw, "star", (star, middle - 7), 13, canvas.color("star"), canvas.color("star"))


def _panel_head(canvas, night, box, mark, height, title, note=""):
    left, top, right, _bottom = box
    middle = top + 11
    x = left + _paste_logo(canvas, night, mark, left, middle, height) + 6
    note_w = canvas.text((right, middle), note, 10, "muted", anchor="rm", bold=False) + 6 if note else 0
    canvas.text((x, middle), title, 13, anchor="lm", width=right - x - note_w)


def _slots(box):
    left, _top, right, _bottom = box
    width = (right - left) / MEDIA_ROWS
    return [(left + index * width, left + (index + 1) * width) for index in range(MEDIA_ROWS)]


def song_move(track, rank):
    """A song's move since the chart's last edition: ("up", "446%") for how far its plays rose on the
    soaring chart, ("up", "3") / ("down", "2") for places gained or lost, ("new", "NEW") for a song
    new to the chart; None when it held its place or the chart keeps no record of the last edition."""
    if "last_rank" not in track:
        return None
    if track.get("reentry"):
        return "new", "RE"
    if track.get("soaring"):
        return "up", f"{track['soaring']}%"
    last = track.get("last_rank")
    if last is None:
        return "new", "NEW"
    if last == rank:
        return None
    return ("up" if last > rank else "down"), str(abs(last - rank))


def song_note(track, now, rank=None):
    """The line under a song's artist: its album when that is not the song itself (a single), else
    when it came out (the day within RECENT_DAYS, else the year), then its length: '《未完成》· 5:20'.
    The parts are joined by " · "; the length is the part a narrow slot drops (_music_panel).
    A Billboard song instead says how long it has been on the chart and, below its peak, the peak."""
    weeks = track.get("weeks")
    if isinstance(weeks, int):
        note = "首周上榜" if weeks == 1 else f"上榜 {weeks} 周"
        peak = track.get("peak")
        return f"{note} · 最高第 {peak}" if isinstance(peak, int) and rank and peak < rank else note
    parts = []
    album, title = str(track.get("album") or "").strip(), str(track.get("title") or "").strip()
    published = str(track.get("published") or "")
    if album and album.casefold() != title.casefold():
        parts.append(f"《{album}》")
    elif len(published) >= 10:
        try:
            day = datetime.fromisoformat(published[:10]).date()
        except ValueError:
            day = None
        if day is not None:
            recent = 0 <= (now.date() - day).days <= RECENT_DAYS if now else False
            parts.append(f"{day:%m.%d} 发行" if recent else f"{day.year} 发行")
    seconds = track.get("seconds")
    if isinstance(seconds, int) and seconds > 0:
        parts.append(f"{seconds // 60}:{seconds % 60:02d}")
    return " · ".join(parts)


def _move_mark(canvas, right, bottom, move):
    """A song's move on its cover's foot, as a poster's rating sits on its poster: the arrow in the
    move's colour and the figure in white, each edged in the thin dark halo; a newcomer gets a small
    solid tag."""
    kind, text = move
    middle = bottom - MOVE_SIZE / 2 - 2
    font = canvas.font(MOVE_SIZE, True)
    width = canvas.draw.textlength(text, font=font)
    if kind == "new":
        tag = (right - width - 10, middle - 7, right, middle + 7)
        canvas.draw.rounded_rectangle(tag, radius=4, fill=canvas.color("new"), outline=(255, 255, 255), width=1)
        canvas.draw.text(((tag[0] + tag[2]) / 2, middle + 0.5), text, font=canvas.font(MOVE_SIZE - 2, True),
                         fill=(255, 255, 255), anchor="mm")
        return
    canvas.draw.text((right - 2, middle), text, font=font, fill=(255, 255, 255), anchor="rm",
                     stroke_width=RATING_HALO, stroke_fill=RATING_HALO_INK)
    arrow = right - 2 - width - 13
    halo = RATING_HALO
    draw_icon(canvas.draw, kind, (arrow - halo, middle - 6 - halo), 11 + 2 * halo, RATING_HALO_INK, RATING_HALO_INK)
    draw_icon(canvas.draw, kind, (arrow, middle - 6), 11, MOVE_INKS[kind], MOVE_INKS[kind])


def _music_panel(canvas, night, box, chart, images, zone, now=None):
    left, top, right, bottom = box
    updated = ""
    billboard = chart.get("id") == "billboard"
    if chart.get("updated"):
        try:
            updated = (f"{date.fromisoformat(chart['updated'][:10]):%m.%d} 榜单" if billboard else
                       f"{datetime.fromisoformat(chart['updated']).astimezone(zone):%m.%d} 更新")
        except ValueError:
            updated = ""
    if billboard:
        _panel_head(canvas, night, box, "billboard", 14, chart["name"], updated)
    else:
        _panel_head(canvas, night, box, "netease_music", 18, f"网易云{chart['name']}", updated)
    art_top = top + ART_TOP
    # Three lines stand under a cover: its title, its artist and, on the panel's foot, its note.
    side = min(bottom - art_top - 45, round((right - left) / MEDIA_ROWS) - ART_GAP)
    for index, ((slot_left, slot_right), track) in enumerate(zip(_slots(box), chart["tracks"][:MEDIA_ROWS])):
        centre = (slot_left + slot_right) / 2
        cover = (centre - side / 2, art_top, centre + side / 2, art_top + side)
        _artwork(canvas, images.get(track.get("cover") or ""), cover)
        _rank(canvas, cover[0] + 3, cover[1] + 3, index + 1)
        move = song_move(track, index + 1)
        if move:
            _move_mark(canvas, cover[2] - 2, cover[3] - 2, move)
        width = slot_right - slot_left - 2
        # Title and artist a size up from the posters' captions, a long title stepping down before it
        # is cut short; the note's line meets the captions' line.
        size = 13
        while size > 11 and canvas.width(track["title"], size) > width:
            size -= 1
        canvas.text((centre, art_top + side + 11), track["title"], size, anchor="mm", width=width)
        canvas.text((centre, art_top + side + 26), track["artist"], 11, "muted", anchor="mm", width=width,
                    bold=False)
        note = song_note(track, now, index + 1)
        if " · " in note and canvas.width(note, 10, bold=False) > width:
            note = note.rsplit(" · ", 1)[0]
        if note:
            canvas.text((centre, bottom - 7), note, 10, "muted", anchor="mm", width=width, bold=False)


def _douban_panel(canvas, night, box, items, title, images):
    left, top, right, bottom = box
    _panel_head(canvas, night, box, "douban", 15, title)
    art_top = top + ART_TOP
    height = bottom - art_top - 17
    width = min(round(height * 2 / 3), round((right - left) / MEDIA_ROWS) - ART_GAP)
    for index, ((slot_left, slot_right), item) in enumerate(zip(_slots(box), items[:MEDIA_ROWS])):
        centre = (slot_left + slot_right) / 2
        poster = (centre - width / 2, art_top, centre + width / 2, art_top + height)
        _artwork(canvas, images.get(item.get("poster") or ""), poster)
        _rank(canvas, poster[0] + 3, poster[1] + 3, index + 1)
        if item.get("rating"):
            _rating_mark(canvas, poster[2] - 2, poster[3] - 2, item["rating"])
        else:
            canvas.draw.text((centre, poster[3] - 9), "暂无评分", font=canvas.font(10, True), fill=(255, 255, 255), anchor="mm",
                             stroke_width=RATING_HALO, stroke_fill=RATING_HALO_INK)
        canvas.text((centre, bottom - 7), item["title"], 12, anchor="mm", width=slot_right - slot_left - 4)


def _media(canvas, night, box, payload, images):
    left, top, right, bottom = box
    panels = []
    chart = music_chart(payload.get("music"), payload["_now"])
    if chart:
        panels.append(lambda inner: _music_panel(canvas, night, inner, chart, images, payload.get("_zone"),
                                                 payload.get("_now")))
    for key, title in (("showing", "正在热映"), ("us_tv", "热门美剧")):
        items = ((payload.get(key) or {}).get("data") or {}).get("items")
        if items:
            panels.append(lambda inner, items=items, title=title: _douban_panel(canvas, night, inner, items, title,
                                                                                images))
    canvas.rule((left, top - 6, right, top - 6), "ink")
    width = (right - left) / len(panels)
    for index, panel in enumerate(panels):
        x0 = left + index * width
        if index:
            canvas.rule((round(x0), top + 2, round(x0), bottom - 4), "rule")
        panel((round(x0 + (12 if index else 2)), top + 1, round(x0 + width - (12 if index < len(panels) - 1 else 2)), bottom - 2))


# --- page --------------------------------------------------------------------------------------------

def render_page(dimensions, payload, settings, now, images):
    palette, night = _palette(settings)
    canvas = PageCanvas(palette, family=(settings or {}).get("fontFamily") or "Microsoft YaHei")
    payload = {**payload, "_now": now, "_zone": now.tzinfo, "_xkcd_image": images.get("xkcd")}
    _header(canvas, night, payload, now)
    has_sky = images.get("sun") is not None or (images.get("space") is not None and bool(payload.get("space"))) \
        or _game(payload) is not None
    has_news = any((((payload.get("news") or {}).get(name) or {}).get("data") or {}).get("items") for name, _label in NEWS_SOURCES)
    has_media = bool(music_charts(payload.get("music"))) or any(
        ((payload.get(key) or {}).get("data") or {}).get("items") for key in ("showing", "us_tv"))
    bottom = GRID_BOTTOM - 4 if has_media else MEDIA[3]
    if has_sky:
        _sky(canvas, night, (SKY_LEFT, BODY_TOP, RIGHT, GRID_BOTTOM), payload, images)
    if has_news or has_sky or has_media:
        _news(canvas, night, (LEFT, BODY_TOP + 1, NEWS_RIGHT if has_sky else RIGHT, bottom), payload, images)
    if has_sky:
        canvas.rule((DIVIDER, HEADER_RULE + 2, DIVIDER, MEDIA[1] - 7), "rule")
    if has_media:
        _media(canvas, night, MEDIA, payload, images)
    if not (has_sky or has_news or has_media):
        canvas.text((400, 260), "暂时取不到今日速览", 18, "muted", anchor="mm")
    result = canvas.image
    if tuple(dimensions) != (800, 480):
        result = result.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return result
