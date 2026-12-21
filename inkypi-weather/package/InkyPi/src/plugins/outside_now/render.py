"""800 x 480 窗外此刻 page: five blocks, each under a solid band of its own colour.

Header: the title, today's date and the page's sources. Above, 湾区之窗 (cobalt) with a live still
that runs to the block's edges and two smaller ones, beside 赛场 (crimson) with four matches, each
with its sides' crests or portraits and a line of what went before (a club's place and last five
games, a player's last match; during a club game its top scorers). Below,
电台此刻 (violet) with a station's cover and track and two more stations, 湾区吃什么 (amber) with
Eater SF's newest story, today's food trucks and an inspection worth knowing, and Tahoe 雪况 (teal)
with the avalanche danger on its official colour and by elevation, the snow forecast to fall, three
stations' depths and temperatures and the snow map round the lake.

The page is white (black by night) with neutral grey rules; small text is pure ink and colour sits
on bands, figures and the danger scale's own chip. A block with nothing to show says so quietly.
"""

from __future__ import annotations

import hashlib
import math
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageOps, ImageStat

from utils.content_fonts import content_font
from utils.fonts import load_font
from utils.local_wordmark import load_source_logo, paste_header_logo_row
from utils.page_canvas import PageCanvas

from . import sources


ASSETS = Path(__file__).resolve().parent / "assets"
ICONS = ASSETS / "icons"
LOGOS = ASSETS / "logos"
TITLE_FONT = Path(__file__).resolve().parents[2] / "static" / "fonts" / "NotoSerifSC-Black-Headline.ttf"
WEEKDAYS = "一二三四五六日"
DAY = {"paper": (255, 255, 255), "ink": (18, 26, 32), "muted": (58, 69, 77), "rule": (166, 166, 166),
       "up": (22, 150, 96), "down": (214, 62, 72), "live": (214, 62, 72)}
NIGHT = {"paper": (0, 0, 0), "ink": (237, 241, 234), "muted": (198, 208, 213), "rule": (90, 90, 90),
         "up": (74, 222, 148), "down": (255, 112, 118), "live": (255, 112, 118)}
# The blocks' colours (day, night): refined hues, brighter by night.
BLOCKS = {
    "window": ((37, 84, 199), (110, 150, 255)),
    "arena": ((200, 30, 50), (255, 96, 112)),
    "radio": ((124, 58, 237), (172, 140, 255)),
    "food": ((217, 119, 6), (255, 178, 64)),
    "snow": ((13, 148, 136), (45, 212, 191)),
}
TITLES = {"window": "湾区之窗", "arena": "赛场", "radio": "电台此刻", "food": "湾区吃什么", "snow": "Tahoe 雪况"}
# Each competition's tag in a colour of its own (day, night).
TAG_COLOURS = {"cba": ((217, 119, 6), (255, 178, 64)), "wtt": ((37, 84, 199), (110, 150, 255)),
               "bwf": ((5, 150, 105), (52, 211, 153)), "snooker": ((124, 58, 237), (172, 140, 255))}
TAGS = {key: tag for key, tag in sources.COMPETITIONS.values()}

HEADER_H = 46
TITLE_H = 34
GUTTER = 10
TOP = (52, 302)
BOTTOM = (312, 472)
WINDOW = (10, TOP[0], 462, TOP[1])
ARENA = (472, TOP[0], 790, TOP[1])
RADIO = (10, BOTTOM[0], 263, BOTTOM[1])
FOOD = (273, BOTTOM[0], 527, BOTTOM[1])
SNOW = (537, BOTTOM[0], 790, BOTTOM[1])
BAND = 5
# A block's title line under its band, and where its content starts.
HEAD = 26
ICON_H = 18
TITLE_SIZE = 17
# 湾区之窗: the two smaller stills stand in a column this wide at the block's right edge.
SIDE_W = 108
# A view whose mean brightness is under SCENE_MEAN is lifted towards it (by no more than this
# gamma); under SCENE_NIGHT it is a night view and is left as it is.
SCENE_MEAN, SCENE_NIGHT, SCENE_GAMMA = 118.0, 45.0, 0.6
SIDE_CAPTION = 16
# 赛场: four rows of three lines; each side's crest, portrait or flag stands ART px tall beside the
# lower two. A pair's two portraits are PAIR px each and overlap.
ROW_H = 54
ART = 30
PAIR = 26
PAIR_STEP = 17
FLAG = (15, 10)
SCORER = 16
# NOHRSC's map is 445 x 604; this square of it is Lake Tahoe and the crest round it.
MAP_CROP = (136, 158, 236, 258)
MAP_SIDE = 90
# The map's own colours (read off its legend) for the snow depths a winter map mostly shows, each by
# the upper edge of its step in centimetres: 5-10, 25-50 and 50-100.
MAP_KEY = ((10, (99, 205, 205)), (50, (84, 124, 196)), (100, (63, 62, 200)))
# The header's two rows of source logos (tools/build_source_logos.py): the cameras', 赛场's and the
# food block's over the stations' and the snow block's.
HEADER_LOGOS = (("alertcalifornia", "lick", "yosemite", "tencent_sports", "eater_sf", "datasf"),
                ("kexp", "kcrw", "bbc6", "nts", "somafm", "sac", "nrcs", "noaa"))
# Each logo's height in the header, so a bold wordmark and a small lockup read at one size.
HEADER_LOGO_H = {"alertcalifornia": 20, "lick": 20, "yosemite": 20, "tencent_sports": 15, "eater_sf": 11, "datasf": 16,
                 "kexp": 18, "kcrw": 15, "bbc6": 13, "nts": 15, "somafm": 13, "sac": 18, "nrcs": 15, "noaa": 18}
# Logos printed in white on their own black plate: by night the plate is the page and the lettering
# stays as printed, so they take no ink.
PLATES = frozenset({"nts", "somafm"})
# Logos printed in one dark colour, which the night page inks whole.
DARK_PRINTED = frozenset({"sac"})
# A station's logo height on its line: a mark with its letters under it needs more than a wordmark.
STATION_LOGO_H = {"kexp": 17, "kcrw": 15, "nts": 15}
ROW_ICON_H = 13
# Without the logos the header names its sources in small ink text.
CREDITS = ("ALERTCalifornia / UC San Diego · Lick Observatory · Yosemite Conservancy",
           "KEXP · KCRW · BBC · NTS · SomaFM · DataSF · Sierra Avalanche Center · NRCS")


def _palette(settings):
    theme = (settings or {}).get("_inkypi_theme") or {}
    night = theme.get("mode", (settings or {}).get("themeMode")) == "night"
    palette = dict(NIGHT if night else DAY)
    for name, (day, dark) in BLOCKS.items():
        palette[name] = dark if night else day
    for name, (day, dark) in TAG_COLOURS.items():
        palette[f"tag-{name}"] = dark if night else day
    return palette, night


@lru_cache(maxsize=16)
def _title_font(size):
    try:
        return load_font(TITLE_FONT, size)
    except (OSError, ValueError):
        return content_font(size, True)


def _figure_font(size):
    return content_font(size, True, profile="instrument")


def _local(value, now):
    moment = sources.parse_time(value)
    return moment.astimezone(now.tzinfo) if moment else None


def clock_label(moment, now):
    """"19:35" for today, "明天 03:35" for tomorrow, "12/14 19:35" for any other day."""
    days = (moment.date() - now.date()).days
    if days == 0:
        return f"{moment:%H:%M}"
    if days == 1:
        return f"明天 {moment:%H:%M}"
    if days == -1:
        return f"昨天 {moment:%H:%M}"
    return f"{moment.month}/{moment.day} {moment:%H:%M}"


def _paste(canvas, art, xy):
    canvas.image.paste(art, (round(xy[0]), round(xy[1])), art if art.mode == "RGBA" else None)


def _night_icon(icon, name):
    """A block's icon for the night page: every colour moved by as much as the block's night colour
    differs from its day colour, so the icon is as bright as its band and keeps its own shading."""
    day, dark = BLOCKS[name]
    bands = [band.point([max(0, min(255, level + dark[index] - day[index])) for level in range(256)])
             for index, band in enumerate(icon.split()[:3])]
    return Image.merge("RGBA", (*bands, icon.getchannel("A")))


def _logo(canvas, night, name, height):
    """A source's official logo ``height`` px tall for the page's mode, or None before it is built."""
    ink = canvas.color("ink") if night and name not in PLATES else None
    return load_source_logo(LOGOS / f"{name}.png", height, ink, dark_parts=name in DARK_PRINTED)


def _row_icon(canvas, night, name, x, middle):
    """A line's small picture at ``x``; the width it takes with its gap, 0 without the file."""
    icon = load_source_logo(ICONS / f"{name}.png", ROW_ICON_H, canvas.color("ink") if night else None)
    if icon is None:
        return 0
    _paste(canvas, icon, (x, middle - icon.height / 2))
    return icon.width + 4


def _head(canvas, night, box, name, detail=None, logo=None):
    """A block's band, icon and title; at the right of the title line the source's ``logo`` (its
    name), or ``detail`` in small ink text. Returns the y where the block's content starts."""
    left, top, right, _bottom = box
    canvas.draw.rectangle((left, top, right, top + BAND - 1), fill=canvas.color(name))
    middle = top + BAND + HEAD // 2
    x = left + 2
    icon = load_source_logo(ICONS / f"{name}.png", ICON_H)
    if icon is not None:
        if night:
            icon = _night_icon(icon, name)
        _paste(canvas, icon, (x, middle - icon.height / 2))
        x += icon.width + 6
    font = _title_font(TITLE_SIZE)
    canvas.draw.text((x, middle), TITLES[name], font=font, fill=canvas.color("ink"), anchor="lm")
    x += canvas.draw.textlength(TITLES[name], font=font) + 10
    mark = _logo(canvas, night, logo, 14) if logo else None
    if mark is not None and mark.width <= right - 2 - x:
        _paste(canvas, mark, (right - 2 - mark.width, middle - mark.height / 2))
    elif detail:
        canvas.text((right - 2, middle + 1), detail, 12, anchor="rm", width=right - 2 - x, bold=False)
    return top + BAND + HEAD


def _quiet(canvas, box, top, line, note):
    """A block with nothing to show: one calm line in the title face and a note under it."""
    left, _top, right, bottom = box
    middle = (top + bottom) / 2
    canvas.draw.text(((left + right) / 2, middle - 10), line, font=_title_font(16), fill=canvas.color("muted"),
                     anchor="mm")
    canvas.text(((left + right) / 2, middle + 14), note, 12, anchor="mm", bold=False, width=right - left - 16)


def _station_mark(canvas, night, station, x, middle, height=13, size=12):
    """A station's official logo, or its call letters in ink until the logo is built; its width."""
    art = _logo(canvas, night, station, STATION_LOGO_H.get(station, height))
    if art is not None:
        _paste(canvas, art, (x, middle - art.height / 2))
        return art.width
    return canvas.text((x, middle), sources.STATIONS[station], size, anchor="lm")


# --- header ----------------------------------------------------------------------------------------

def _header(canvas, night, now):
    title = load_source_logo(ASSETS / ("title-night.png" if night else "title.png"), TITLE_H)
    if title is None and night:
        title = load_source_logo(ASSETS / "title.png", TITLE_H)
    if title is not None:
        _paste(canvas, title, (GUTTER, (HEADER_H - title.height) // 2))
        x = GUTTER + title.width + 14
    else:
        font = _title_font(28)
        canvas.draw.text((GUTTER + 2, HEADER_H // 2), "窗外此刻", font=font, fill=canvas.color("ink"), anchor="lm")
        x = GUTTER + 2 + canvas.draw.textlength("窗外此刻", font=font) + 14
    date = f"{now.month}月{now.day}日 周{WEEKDAYS[now.weekday()]}  {now:%H:%M}"
    right = 790 - canvas.text((790, HEADER_H // 2), date, 18, anchor="rm") - 16
    rows = [{name: _logo(canvas, night, name, HEADER_LOGO_H[name]) for name in names} for names in HEADER_LOGOS]
    if any(logo is not None for row in rows for logo in row.values()):
        for index, row in enumerate(rows):
            paste_header_logo_row(canvas.image, row, x, right, HEADER_H // 2 - 10 + index * 21, 9)
        return
    for index, line in enumerate(CREDITS):
        canvas.text((right, HEADER_H // 2 - 7 + index * 15), line, 11, anchor="rm", bold=False, width=right - x)


# --- 湾区之窗 --------------------------------------------------------------------------------------

def scene(picture, size, *, after_dark=False):
    """A camera's view cut to ``size`` about its horizon and made ready for the panel: its tones
    stretched, a dim view (dusk, shade) lifted towards SCENE_MEAN so its dark half does not print
    as mud, its colour a little stronger. A view taken after dark is left as it is: its lights are
    the picture, and lifting it only shows the camera's noise."""
    tile = ImageOps.fit(picture.convert("RGB"), size, Image.Resampling.LANCZOS, centering=(0.5, 0.5))
    if after_dark:
        return tile
    tile = ImageOps.autocontrast(tile, cutoff=(0.5, 0.5), preserve_tone=True)
    mean = ImageStat.Stat(tile.convert("L")).mean[0]
    if SCENE_NIGHT < mean < SCENE_MEAN:
        gamma = max(SCENE_GAMMA, math.log(SCENE_MEAN / 255) / math.log(mean / 255))
        tile = tile.point([round(255 * (level / 255) ** gamma) for level in range(256)] * 3)
    return ImageEnhance.Color(tile).enhance(1.15)


def frame_caption(frame, now):
    """"16:32 拍摄" for a current view, "最近一帧 17:42" for an old one standing in."""
    taken = _local(frame.get("taken"), now)
    if taken is None:
        return ""
    return f"{clock_label(taken, now)} 拍摄" if frame.get("live") else f"最近一帧 {clock_label(taken, now)}"


def _after_dark(frame, now):
    return sources.is_night(sources.parse_time(frame.get("taken")) or now)


def _window(canvas, night, model, now):
    frames = model.get("frames") or []
    lead = frames[0] if frames else None
    detail = None
    if lead is not None:
        detail = " · ".join(part for part in (lead["view"]["name"], lead["view"]["place"], frame_caption(lead, now))
                            if part)
    top = _head(canvas, night, WINDOW, "window", detail)
    left, _top, right, bottom = WINDOW
    if lead is None:
        _quiet(canvas, WINDOW, top, "镜头此刻没有画面", "山上起雾或入夜后，镜头恢复时自动更新")
        return
    others = frames[1:3]
    hero_right = right - SIDE_W - 6 if others else right
    canvas.image.paste(scene(lead["image"], (hero_right - left, bottom - top), after_dark=_after_dark(lead, now)), (left, top))
    if not others:
        return
    x = right - SIDE_W
    height = (bottom - top - 6) // 2 - SIDE_CAPTION
    for index, frame in enumerate(others):
        y = top + index * (height + SIDE_CAPTION + 6)
        canvas.image.paste(scene(frame["image"], (SIDE_W, height), after_dark=_after_dark(frame, now)), (x, y))
        canvas.text((x, y + height + SIDE_CAPTION // 2 + 1), frame["view"]["name"], 12, anchor="lm", width=SIDE_W)


# --- 赛场 ------------------------------------------------------------------------------------------

def match_state(match, now):
    """The row's right-hand word: the period and clock of a live match, "已结束", or when it starts."""
    if match.get("cache_label"):
        return match["cache_label"]
    if match["bucket"] == "live":
        return " ".join(part for part in (match.get("period"), match.get("clock")) if part) or "进行中"
    if match["bucket"] == "result":
        return "已结束"
    start = _local(match.get("start"), now)
    return clock_label(start, now) if start else ""


@lru_cache(maxsize=8)
def _round_mask(side):
    mask = Image.new("L", (side * 4, side * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, side * 4 - 1, side * 4 - 1), radius=side * 4 // 5, fill=255)
    return mask.resize((side, side), Image.Resampling.LANCZOS)


def _masked_headshot(picture, side):
    """The BWF thumbnails are already tight headshots. Only apply a matte for these exact pixels."""
    key = hashlib.sha256(picture.tobytes()).hexdigest()
    try:
        with Image.open(ASSETS / "portrait_masks" / f"{key}.png") as matte:
            if matte.mode != "L" or matte.size != picture.size:
                return None
            with picture.copy() as art:
                art.putalpha(matte)
                return art.resize((side, side), Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None


def portrait(picture, side):
    """A person's picture cut square about the face (the upper middle of a portrait) with soft corners."""
    if picture.info.get("portrait_cutout"):
        # Automatically segmented headshots are already framed, unlike full-torso cutouts.
        return ImageOps.fit(picture, (side, side), Image.Resampling.LANCZOS, centering=(0.5, 0.2))
    if picture.mode == "RGBA" and picture.getextrema()[3][0] < 16:
        # The WTT and WPBSA cutouts include the torso. Frame the face from
        # just above the hairline, retaining transparency over the court.
        span = max(1, round(min(picture.size) * 0.72))
        left = (picture.width - span) // 2
        # Some WPBSA backgrounds carry an alpha of 1 instead of 0.
        bounds = picture.getchannel("A").point(lambda a: 255 if a >= 16 else 0).getbbox()
        top = min(picture.height - span, max(0, bounds[1] - 2)) if bounds else 0
        tile = picture.resize((side, side), Image.Resampling.LANCZOS, box=(left, top, left + span, top + span))
        tile.putalpha(ImageChops.multiply(tile.getchannel("A"), _round_mask(side)))
        return tile
    if picture.mode == "RGBA" and picture.size == (160, 160):
        head = _masked_headshot(picture, side)
        if head is not None:
            return head
    tile = ImageOps.fit(picture.convert("RGB"), (side, side), Image.Resampling.LANCZOS, centering=(0.5, 0.2))
    tile.putalpha(_round_mask(side))
    return tile


def flag(picture, box, rule):
    """A flag within ``box`` with a hairline round it: a white field (Japan's, Korea's) has no edge
    of its own on white paper."""
    art = ImageOps.contain(picture.convert("RGBA"), box, Image.Resampling.LANCZOS)
    ImageDraw.Draw(art).rectangle((0, 0, art.width - 1, art.height - 1), outline=(*rule, 255))
    return art


def side_portraits(match, side, model, images, size, max_width=None):
    """Show both partners, in name order, or neither."""
    if match["competition"] not in sources.SPORT_WORDS or not model.get("heads"):
        return []
    players = sources.side_players(match.get(side))
    heads = [images.get(model["heads"].get(player)) for player in players]
    if not heads or any(head is None for head in heads):
        return []
    face = size if len(heads) == 1 else round(size * PAIR / ART)
    if max_width is not None and len(heads) == 2:
        face = min(face, max_width * PAIR // (PAIR + PAIR_STEP))
    return [portrait(head, face) for head in heads] if face > 0 else []


def side_art(match, side, model, images, rule, *, size=ART, max_width=None):
    """Prefer a complete set of portraits, falling back to a crest or flag."""
    portraits = side_portraits(match, side, model, images, size, max_width)
    if portraits:
        return portraits, True
    badge = images.get(match.get(f"{side}_badge"))
    if badge is None:
        return [], False
    if match["competition"] in sources.SPORT_WORDS:
        return [flag(badge, (size, size), rule)], False
    return [ImageOps.contain(badge, (size, size), Image.Resampling.LANCZOS)], False


def place_art(canvas, arts, x, middle, *, right=False, centered=False):
    """``arts`` from the row's edge at ``x`` inwards (a pair overlapping); the width they take."""
    if not arts:
        return 0
    step = round(arts[0].width * PAIR_STEP / PAIR)
    width = arts[0].width + step * (len(arts) - 1)
    if centered:
        x -= width / 2
    for index, art in enumerate(arts):
        offset = index * step
        _paste(canvas, art, (x - offset - art.width if right else x + offset, middle - art.height / 2))
    return width


def side_notes(match, side, model, images, portraits, rule):
    """What stands under one side's name: [("art", picture) | ("dots", [win, ...]) | ("text",
    words, colour, bold)], pictures first (they stand at the row's edge), then the words in reading
    order. A club: its top scorer once the game is on, before it its place in the table and last
    games (the away side's mirrored). A player: the flag (when a portrait took its place) and the
    last match played."""
    notes = []
    if match["competition"] in sources.DETAILED:
        detail = (model.get("details") or {}).get(match.get("id")) or {}
        scorer = (detail.get("scorers") or {}).get(side)
        if scorer and match["bucket"] in ("live", "result"):
            icon = images.get(scorer.get("icon"))
            if icon is not None:
                notes.append(("art", portrait(icon, SCORER)))
            return [*notes, ("text", scorer["name"], "ink", False), ("text", f"{scorer['points']}分", "ink", True)]
        rank = (detail.get("ranks") or {}).get(side)
        if rank:
            notes.append(("text", f"第{rank}", "ink", True))
        form = (detail.get("form") or {}).get(side)
        if form:
            notes.append(("dots", form))
        return notes[::-1] if side == "away" else notes
    if portraits:
        badge = images.get(match.get(f"{side}_badge"))
        if badge is not None:
            notes.append(("art", flag(badge, FLAG, rule)))
    last = match.get(f"{side}_last")
    if last:
        notes += [("text", "胜" if last["won"] else "负", "up" if last["won"] else "down", True),
                  ("text", last["score"], "ink", True), ("text", last["opponent"], "ink", False)]
    return notes


def draw_notes(canvas, notes, x, y, room, *, right, center=None):
    """One side's notes on a line within ``room`` px of the row's edge at ``x``: the pictures at
    the edge, then the words as they read (on the right-hand side they end at the pictures); the
    last words give way when the line is short."""
    gap, size = 4, 11

    def width(note, words=None):
        if note[0] == "art":
            return note[1].width
        if note[0] == "dots":
            return len(note[1]) * 8 - 2
        return canvas.width(note[1] if words is None else words, size, bold=note[3])

    notes = list(notes)
    if center is not None:
        # Keep both doubles partners' names when a tighter gap or font will do.
        for gap, size in ((4, 11), (2, 11), (2, 10), (2, 9)):
            if sum(width(note) + gap for note in notes) - gap <= room:
                break
    if notes and notes[-1][0] == "text":
        fixed = sum(width(note) + gap for note in notes[:-1])
        last = notes[-1]
        notes[-1] = (last[0], canvas.fit(last[1], size, max(0, room - fixed), bold=last[3]), *last[2:])
        if not notes[-1][1]:
            notes.pop()
    while notes and sum(width(note) + gap for note in notes) - gap > room:
        notes.pop()
    if center is not None and notes:
        total = sum(width(note) + gap for note in notes) - gap
        x = min(x, center + total / 2) if right else max(x, center - total / 2)
    arts = [note for note in notes if note[0] == "art"]
    rest = [note for note in notes if note[0] != "art"]
    cursor = x
    for note in arts:
        _paste(canvas, note[1], (cursor - note[1].width if right else cursor, y - note[1].height / 2))
        cursor += -(note[1].width + gap) if right else note[1].width + gap
    if right:
        cursor -= sum(width(note) + gap for note in rest) - gap if rest else 0
    for note in rest:
        if note[0] == "dots":
            for step, won in enumerate(note[1]):
                dot = cursor + 3 + step * 8
                canvas.draw.ellipse((dot - 3, y - 3, dot + 3, y + 3), fill=canvas.color("up" if won else "down"))
        else:
            canvas.text((cursor, y), note[1], size, note[2], anchor="lm", bold=note[3])
        cursor += width(note) + gap


def _match_row(canvas, match, box, now, images, model, night=False):
    left, top, right, _bottom = box
    key = match["competition"]
    line = top + 9
    x = left + _row_icon(canvas, night, f"sport-{key}", left, line)
    x += canvas.text((x, line), TAGS.get(key, ""), 12, f"tag-{key}", anchor="lm") + 6
    state = match_state(match, now)
    live = match["bucket"] == "live" and not match.get("cache_label")
    state_w = canvas.text((right, line), state, 12, anchor="rm", bold=live or match["bucket"] in ("soon", "next"))
    if live:
        dot = right - state_w - 9
        canvas.draw.ellipse((dot - 3, line - 3, dot + 3, line + 3), fill=canvas.color("live"))
        state_w += 14
    canvas.text((x, line), match.get("desc"), 12, anchor="lm", bold=False, width=right - state_w - 8 - x)
    middle, under = top + 28, top + 44
    centre = (left + right) / 2
    font = _figure_font(20)
    home, away = match.get("home_score"), match.get("away_score")
    if match["bucket"] in ("live", "result") and home is not None and away is not None:
        colours = ("ink", "ink")
        if match["bucket"] == "result" and home != away:
            colours = ("up", "down") if home > away else ("down", "up")
        home_w = canvas.draw.textlength(str(home), font=font)
        away_w = canvas.draw.textlength(str(away), font=font)
        canvas.draw.text((centre - 7, middle), str(home), font=font, fill=canvas.color(colours[0]), anchor="rm")
        canvas.draw.text((centre + 7, middle), str(away), font=font, fill=canvas.color(colours[1]), anchor="lm")
        canvas.draw.line((centre - 3, middle, centre + 3, middle), fill=canvas.color("ink"), width=2)
        inner_left, inner_right = centre - 7 - home_w - 8, centre + 7 + away_w + 8
    else:
        canvas.text((centre, middle), "vs", 12, "muted", anchor="mm", bold=False)
        inner_left, inner_right = centre - 16, centre + 16
    # The two clubs' last meetings stand under the score, in the row's own order.
    meetings = ((model.get("details") or {}).get(match.get("id")) or {}).get("meetings")
    centre_w = 0
    if meetings and match["bucket"] not in ("live", "result"):
        centre_w = canvas.text((centre, under), f"交锋 {meetings[0]}-{meetings[1]}", 11, anchor="mm", bold=False) + 12
    # Each side: its picture at the row's edge, its name beside the score, its notes under the name.
    for side, edge, inner, is_right in (("home", left, inner_left, False), ("away", right, inner_right, True)):
        arts, portraits = side_art(match, side, model, images, canvas.color("rule"))
        art_w = place_art(canvas, arts, edge, top + 36, right=is_right)
        start = edge + (-(art_w + 6) if is_right else art_w + 6) if art_w else edge
        room = abs(inner - start)
        # A long club name goes a size down before it is cut.
        size = 14 if canvas.width(match[side], 14) <= room else 13
        canvas.text((inner, middle), canvas.fit(match[side], size, room), size, anchor="lm" if is_right else "rm")
        notes = side_notes(match, side, model, images, portraits, canvas.color("rule"))
        draw_notes(canvas, notes, start, under, abs(centre - start) - centre_w / 2 - 4, right=is_right)


def _arena(canvas, night, model, now, images):
    top = _head(canvas, night, ARENA, "arena", "腾讯体育", logo="tencent_sports")
    left, _top, right, bottom = ARENA
    rows = model.get("matches") or []
    if not rows:
        _quiet(canvas, ARENA, top, "近期没有比赛", "CBA · 乒乓 · 羽毛球 · 斯诺克")
        return
    for index, match in enumerate(rows[:sources.MATCH_ROWS]):
        y = top + index * ROW_H
        if index:
            canvas.rule((left, y, right, y))
        _match_row(canvas, match, (left + 2, y + 1, right - 2, y + ROW_H), now, images, model, night)


# --- 电台此刻 --------------------------------------------------------------------------------------

def station_line(play):
    """A station's one line: "曲名 — 艺人" while a track is on, else "节目中" and its show's name."""
    if play.get("cache_label"):
        return " · ".join(filter(None, (play["cache_label"], play.get("title") or play.get("show"))))
    if play.get("now") and play.get("kind") != "show" and play.get("title"):
        return f"{play['title']} — {play['artist']}" if play.get("artist") else play["title"]
    return f"节目中 · {play['show']}" if play.get("show") else "节目中"


def _radio(canvas, night, model, now, images):
    top = _head(canvas, night, RADIO, "radio")
    left, _top, right, bottom = RADIO
    lead, rest = sources.pick_stations(model.get("plays") or {}, now, model.get("slot") or 0,
                                       covers=set(images))
    if lead is None:
        _quiet(canvas, RADIO, top, "电台此刻静音", "KEXP · KCRW · BBC · NTS · SomaFM")
        return
    lines_top = bottom - 20 * len(rest)
    cover = images.get(lead.get("cover")) if lead.get("now") else None
    x = left
    side = min(86, lines_top - top - 6)
    if cover is not None:
        canvas.image.paste(ImageOps.fit(cover.convert("RGB"), (side, side), Image.Resampling.LANCZOS), (left, top + 1))
        x = left + side + 9
    y = top + 9
    mark_w = _station_mark(canvas, night, lead["station"], x, y, 14, 13)
    canvas.text((x + mark_w + 6, y), sources.STATION_PLACES.get(lead["station"], ""), 12, anchor="lm", bold=False,
                width=right - x - mark_w - 6)
    if lead.get("now") and lead.get("title"):
        y += 14
        for line in canvas.wrap(lead["title"], 15, right - x, 2):
            canvas.text((x, y + 9), line, 15, anchor="lm")
            y += 19
        sub = lead.get("artist") if lead.get("kind") != "show" else (lead.get("artist") or "节目中")
        for line in canvas.wrap(sub or "", 12, right - x, 2 if y + 34 <= lines_top else 1, bold=False):
            canvas.text((x, y + 9), line, 12, anchor="lm", bold=False)
            y += 16
    else:
        canvas.text((x, y + 24), station_line(lead), 14, anchor="lm", width=right - x)
    for index, play in enumerate(rest):
        y = lines_top + index * 20 + 10
        canvas.rule((left, y - 10, right, y - 10))
        mark_w = _station_mark(canvas, night, play["station"], left, y + 1, 12, 12)
        canvas.text((left + mark_w + 6, y + 1), station_line(play), 12, anchor="lm", bold=False,
                    width=right - left - mark_w - 6)


# --- 湾区吃什么 ------------------------------------------------------------------------------------

def truck_line(trucks, now):
    """Today's food trucks in one line, from the city's schedule for this minute (Pacific)."""
    local = now.astimezone(sources.PACIFIC)
    state = sources.trucks_now(trucks, local.hour * 60 + local.minute)
    if state["open"]:
        cluster = f" · {state['street']} 最多" if state["street_count"] >= 2 else ""
        return f"现在营业 {state['open']} 处{cluster}"
    if state["next"] is not None:
        return f"{state['next'] // 60}:{state['next'] % 60:02d} 起 {state['next_count']} 处开张"
    return "今天已收摊"


def inspection_line(items, status=""):
    """The newest inspection that was not a plain pass: "12/8 · Poke Life 有条件通过"."""
    if not items:
        return status
    item = items[0]
    if status:
        return f"{status} · {item['name']} {item['rating']}"
    return f"{int(item['day'][5:7])}/{int(item['day'][8:10])} · {item['name']} {item['rating']}"


def _labelled(canvas, x, y, label, text, right, icon=None, night=False):
    """A line's bold label and its words, after the line's small picture when it has one."""
    if icon:
        x += _row_icon(canvas, night, icon, x, y)
    width = canvas.text((x, y), label, 12, anchor="lm")
    canvas.text((x + width + 6, y), text, 12, anchor="lm", bold=False, width=right - x - width - 6)


def _food(canvas, night, model, now, images):
    stories = model.get("stories") or []
    trucks = model.get("trucks")
    top = _head(canvas, night, FOOD, "food", "Eater SF" if stories else None, logo="eater_sf" if stories else None)
    left, _top, right, bottom = FOOD
    if not stories and trucks is None:
        _quiet(canvas, FOOD, top, "今天还没有新鲜事", "Eater SF · 旧金山餐车排班")
        return
    lines_top = bottom - 40
    if stories:
        story = stories[0]
        photo = images.get(story.get("image"))
        x = left
        if photo is not None:
            size = (100, lines_top - top - 7)
            canvas.image.paste(ImageOps.fit(photo.convert("RGB"), size, Image.Resampling.LANCZOS), (left, top + 1))
            x = left + size[0] + 9
        y = top + 1
        for line in canvas.wrap(story["title"], 14, right - x, 3 if photo is not None else 2):
            canvas.text((x, y + 9), line, 14, anchor="lm")
            y += 18
        published = _local(story.get("published"), now)
        if published and y + 16 <= lines_top:
            canvas.text((x, y + 10), f"{published.month}/{published.day} 发布", 12, anchor="lm", bold=False)
    else:
        _quiet(canvas, (left, top, right, lines_top), top, "Eater SF 暂无新稿", "")
    canvas.rule((left, lines_top, right, lines_top))
    if trucks is not None:
        _labelled(canvas, left, lines_top + 11, "餐车", truck_line(trucks, now), right, "truck", night)
    canvas.rule((left, lines_top + 20, right, lines_top + 20))
    inspection = inspection_line(model.get("inspections"), model.get("inspection_status", ""))
    if inspection:
        _labelled(canvas, left, lines_top + 31, "检查", inspection, right, "inspection", night)
    elif len(stories) > 1:
        _labelled(canvas, left, lines_top + 31, "又讯", stories[1]["title"], right, "news", night)


# --- Tahoe 雪况 ------------------------------------------------------------------------------------

def tahoe_map(picture, side, *, night):
    """Lake Tahoe and the Sierra crest round it from NOHRSC's Sierra map, ``side`` px square."""
    scale_x, scale_y = picture.width / 445, picture.height / 604
    box = (round(MAP_CROP[0] * scale_x), round(MAP_CROP[1] * scale_y),
           round(MAP_CROP[2] * scale_x), round(MAP_CROP[3] * scale_y))
    tile = picture.convert("RGB").crop(box).resize((side, side), Image.Resampling.LANCZOS)
    return ImageEnhance.Brightness(tile).enhance(0.9) if night else tile


def _danger_chip(canvas, box, level, size=30):
    """The danger scale's own colour as a chip with the level's number: the scale's chips are the
    only filled ones here."""
    name, colour = sources.DANGER_SCALE[level]
    canvas.draw.rounded_rectangle(box, radius=max(2, (box[2] - box[0]) // 6), fill=colour,
                                  outline=canvas.color("rule") if level == 5 else None)
    ink = (255, 255, 255) if level >= 4 else (18, 26, 32)
    canvas.draw.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2 - 1), str(level), font=_figure_font(size), fill=ink,
                     anchor="mm")
    return name


BANDS = (("upper", "高山"), ("middle", "林线"), ("lower", "林下"))


def snowfall_words(snowfall):
    """"新雪约 12 cm" or "无新雪" for the days the forecast covers."""
    return f"新雪约 {snowfall['snow_cm']} cm" if snowfall["snow_cm"] > 0 else "无新雪"


def snowpack_normal(stations):
    """The stations' snow water against the median for the date, averaged: a percentage, or None."""
    values = [station["normal_pct"] for station in stations if isinstance(station.get("normal_pct"), int)]
    return round(sum(values) / len(values)) if values else None


def temperature_words(station):
    low, high = station.get("low_c"), station.get("high_c")
    if low is None or high is None:
        return ""
    return f"{low}/{high}°".replace("-", "−")


def _snow(canvas, night, model, now, images):
    danger = model.get("danger")
    stations = model.get("snow") or []
    forecast = model.get("forecast") or {}
    snowfall = model.get("snowfall")
    snow_map = images.get("snow_map")
    end = _local((danger or {}).get("end"), now)
    rated = bool(danger and danger.get("level") and not danger.get("off_season"))
    top = _head(canvas, night, SNOW, "snow", f"至 {clock_label(end, now)}" if rated and end else None)
    left, _top, right, bottom = SNOW
    if danger is None and not stations and snow_map is None:
        _quiet(canvas, SNOW, top, "雪况暂无更新", "Sierra Avalanche Center · SNOTEL")
        return
    text_right = right
    if snow_map is not None:
        canvas.image.paste(tahoe_map(snow_map, MAP_SIDE, night=night), (right - MAP_SIDE, top + 1))
        text_right = right - MAP_SIDE - 8
        # The map's key under it, right-aligned: a swatch and the depth each colour reaches.
        x, y = right, top + MAP_SIDE + 13
        for limit, colour in reversed(MAP_KEY):
            x -= canvas.text((x, y), f"{limit}", 11, anchor="rm", bold=False) + 3
            canvas.draw.rectangle((x - 8, y - 4, x, y + 4), fill=colour)
            x -= 8 + 6
        canvas.text((right, y + 15), "NOHRSC 积雪 cm", 11, anchor="rm", bold=False)
    today = forecast.get("current") if isinstance(forecast.get("current"), dict) else None
    if rated:
        chip = (left, top + 2, left + 42, top + 44)
        name = _danger_chip(canvas, chip, danger["level"])
        x = chip[2] + 8
        words_right = text_right
        if today:
            # The danger by elevation, each on the scale's own colour, at the right of the rating.
            words_right = text_right - 40
            for index, (band, label) in enumerate(BANDS):
                y = top + 9 + index * 15
                canvas.text((words_right + 4, y), label, 11, anchor="lm", bold=False)
                _danger_chip(canvas, (text_right - 12, y - 6, text_right, y + 6), today[band], 10)
        canvas.text((x, top + 8), "雪崩危险", 12, anchor="lm", bold=False, width=words_right - x)
        canvas.draw.text((x, top + 24), name, font=_title_font(19), fill=canvas.color("ink"), anchor="lm")
        tomorrow = forecast.get("tomorrow") or {}
        worst = max(tomorrow.values()) if tomorrow else danger["level"]
        if worst != danger["level"]:
            third = f"明日 {worst} {sources.DANGER_SCALE[worst][0]}"
        else:
            third = forecast.get("problem") or ("明日持平" if tomorrow else "")
        canvas.text((x, top + 40), third, 12, anchor="lm", bold=False, width=words_right - x)
    else:
        # Out of season the centre says so; in season its rating lapses in the small hours ("no
        # rating", seen 2026-12-11 05:50) until the day's forecast is published. The forecast it
        # last published is then still at hand, and is named as the one before.
        waiting = bool(danger) and not danger.get("off_season")
        canvas.draw.text((left, top + 14), "今日预报待发布" if waiting else sources.snow_season(now),
                         font=_title_font(19), fill=canvas.color("ink"), anchor="lm")
        note = "雪崩中心清晨更新" if waiting else "雪崩中心暂不发布预报"
        if waiting and today:
            worst = max(today.values())
            note = f"上一期 {worst} {sources.DANGER_SCALE[worst][0]} · 清晨更新"
        canvas.text((left, top + 36), note, 12, anchor="lm", bold=False, width=text_right - left)
    # What is to fall, and the snowpack against a usual year.
    if snowfall:
        _labelled(canvas, left, top + 57, f"未来{snowfall['hours'] // 24}天", snowfall_words(snowfall), text_right,
                  "snowfall", night)
    normal = snowpack_normal(stations)
    if normal is not None:
        _labelled(canvas, left, top + 72, "雪水当量", f"常年同期 {normal}%", text_right, "snow-water", night)
    # The ski areas' SNOTEL stations: snow depth, its change on the day before, the day's low and high.
    if not stations:
        return
    canvas.rule((left, top + 82, text_right, top + 82))
    depth_right = left + round((text_right - left) * 0.64)
    for index, station in enumerate(stations[:3]):
        y = top + 93 + index * 14
        if y + 6 > bottom:
            break
        depth_w = canvas.text((depth_right, y), f"{station['depth_cm']} cm", 12, anchor="rm")
        canvas.text((left, y), station["name"], 12, anchor="lm", bold=False, width=depth_right - depth_w - 4 - left)
        change = station.get("change_cm")
        change_w = 0
        if change:
            change_w = canvas.text((depth_right + 4, y), f"{change:+d}", 12, "up" if change > 0 else "down",
                                   anchor="lm") + 4
        canvas.text((text_right, y), temperature_words(station), 12, anchor="rm", bold=False,
                    width=text_right - depth_right - change_w - 4)


# --- page ------------------------------------------------------------------------------------------

def render_page(dimensions, model, settings, now, images):
    palette, night = _palette(settings)
    canvas = PageCanvas(palette, family=(settings or {}).get("fontFamily") or "Microsoft YaHei")
    _header(canvas, night, now)
    _window(canvas, night, model, now)
    _arena(canvas, night, model, now, images)
    _radio(canvas, night, model, now, images)
    _food(canvas, night, model, now, images)
    _snow(canvas, night, model, now, images)
    # Neutral rules between blocks that stand side by side, below their bands.
    for x, (top, bottom) in (((WINDOW[2] + ARENA[0]) // 2, TOP), ((RADIO[2] + FOOD[0]) // 2, BOTTOM),
                             ((FOOD[2] + SNOW[0]) // 2, BOTTOM)):
        canvas.rule((x, top + BAND + 4, x, bottom))
    image = canvas.image
    if tuple(dimensions) != image.size:
        image = image.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return image
