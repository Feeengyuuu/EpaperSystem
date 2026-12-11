"""800 x 480 窗外此刻 page: five blocks, each under a solid band of its own colour.

Header: the title, today's date and the page's sources. Above, 湾区之窗 (cobalt) with a live still
that runs to the block's edges and two smaller ones, beside 赛场 (crimson) with five matches. Below,
电台此刻 (violet) with a station's cover and track and two more stations, 湾区吃什么 (amber) with
Eater SF's newest story, today's food trucks and an inspection worth knowing, and Tahoe 雪况 (teal)
with the avalanche danger on its official colour, snow depths and the snow map round the lake.

The page is white (black by night) with neutral grey rules; small text is pure ink and colour sits
on bands, figures and the danger scale's own chip. A block with nothing to show says so quietly.
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageEnhance, ImageOps, ImageStat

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
# 赛场: five rows.
ROW_H = 43
CREST = (24, 18)
# NOHRSC's map is 445 x 604; this square of it is Lake Tahoe and the crest round it.
MAP_CROP = (136, 158, 236, 258)
MAP_SIDE = 90
# The map's own colours (read off its legend) for the snow depths a winter map mostly shows, each by
# the upper edge of its step in centimetres: 5-10, 25-50 and 50-100.
MAP_KEY = ((10, (99, 205, 205)), (50, (84, 124, 196)), (100, (63, 62, 200)))
# Logos the header's source row shows once tools/build_source_logos.py has built them.
HEADER_LOGOS = ("alertcalifornia", "lick", "yosemite", "tencent_sports", "kexp", "kcrw", "bbc6", "nts", "somafm",
                "eater_sf", "datasf", "sac", "nrcs", "noaa")
# Until then the header names them in small ink text (赛场 and 湾区吃什么 name theirs on their own lines).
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


def _head(canvas, night, box, name, detail=None):
    """A block's band, icon and title; ``detail`` is small ink text at the right of the title line.
    Returns the y where the block's content starts."""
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
    if detail:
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
    art = load_source_logo(LOGOS / f"{station}.png", height, canvas.color("ink") if night else None)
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
    ink = canvas.color("ink") if night else None
    logos = {name: load_source_logo(LOGOS / f"{name}.png", 18, ink) for name in HEADER_LOGOS}
    if any(logo is not None for logo in logos.values()):
        paste_header_logo_row(canvas.image, logos, x, right, HEADER_H // 2, 10)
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
    if match["bucket"] == "live":
        return " ".join(part for part in (match.get("period"), match.get("clock")) if part) or "进行中"
    if match["bucket"] == "result":
        return "已结束"
    start = _local(match.get("start"), now)
    return clock_label(start, now) if start else ""


def _crest(canvas, images, url, x, middle, *, right=False):
    """A crest or flag at ``x`` (its right edge with ``right``), straight on the page; its width."""
    art = images.get(url) if url else None
    if art is None:
        return 0
    art = ImageOps.contain(art, CREST, Image.Resampling.LANCZOS)
    _paste(canvas, art, (x - art.width if right else x, middle - art.height / 2))
    return art.width


def _match_row(canvas, match, box, now, images):
    left, top, right, _bottom = box
    key = match["competition"]
    line = top + 10
    x = left + canvas.text((left, line), TAGS.get(key, ""), 12, f"tag-{key}", anchor="lm") + 6
    state = match_state(match, now)
    live = match["bucket"] == "live"
    state_w = canvas.text((right, line), state, 12, anchor="rm", bold=live or match["bucket"] in ("soon", "next"))
    if live:
        dot = right - state_w - 9
        canvas.draw.ellipse((dot - 3, line - 3, dot + 3, line + 3), fill=canvas.color("live"))
        state_w += 14
    canvas.text((x, line), match.get("desc"), 12, anchor="lm", bold=False, width=right - state_w - 8 - x)
    middle = top + 30
    centre = (left + right) / 2
    font = _figure_font(19)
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
    # Each side: its name beside the score, its crest or flag outside the name.
    name_room = inner_left - left - CREST[0] - 5
    name = canvas.fit(match["home"], 14, name_room)
    name_w = canvas.text((inner_left, middle), name, 14, anchor="rm")
    _crest(canvas, images, match.get("home_badge"), inner_left - name_w - 5, middle, right=True)
    name = canvas.fit(match["away"], 14, right - inner_right - CREST[0] - 5)
    name_w = canvas.text((inner_right, middle), name, 14, anchor="lm")
    _crest(canvas, images, match.get("away_badge"), inner_right + name_w + 5, middle)


def _arena(canvas, night, model, now, images):
    top = _head(canvas, night, ARENA, "arena", "腾讯体育")
    left, _top, right, bottom = ARENA
    rows = model.get("matches") or []
    if not rows:
        _quiet(canvas, ARENA, top, "近期没有比赛", "CBA · 乒乓 · 羽毛球 · 斯诺克")
        return
    for index, match in enumerate(rows[:sources.MATCH_ROWS]):
        y = top + index * ROW_H
        if index:
            canvas.rule((left, y, right, y))
        _match_row(canvas, match, (left + 2, y, right - 2, y + ROW_H), now, images)


# --- 电台此刻 --------------------------------------------------------------------------------------

def station_line(play):
    """A station's one line: "曲名 — 艺人" while a track is on, else "节目中" and its show's name."""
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


def inspection_line(items):
    """The newest inspection that was not a plain pass: "12/8 · Poke Life 有条件通过"."""
    if not items:
        return ""
    item = items[0]
    return f"{int(item['day'][5:7])}/{int(item['day'][8:10])} · {item['name']} {item['rating']}"


def _labelled(canvas, x, y, label, text, right):
    width = canvas.text((x, y), label, 12, anchor="lm")
    canvas.text((x + width + 6, y), text, 12, anchor="lm", bold=False, width=right - x - width - 6)


def _food(canvas, night, model, now, images):
    stories = model.get("stories") or []
    trucks = model.get("trucks")
    top = _head(canvas, night, FOOD, "food", "Eater SF" if stories else None)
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
        _labelled(canvas, left, lines_top + 11, "今日餐车", truck_line(trucks, now), right)
    canvas.rule((left, lines_top + 20, right, lines_top + 20))
    inspection = inspection_line(model.get("inspections"))
    if inspection:
        _labelled(canvas, left, lines_top + 31, "卫生检查", inspection, right)
    elif len(stories) > 1:
        _labelled(canvas, left, lines_top + 31, "又讯", stories[1]["title"], right)


# --- Tahoe 雪况 ------------------------------------------------------------------------------------

def tahoe_map(picture, side, *, night):
    """Lake Tahoe and the Sierra crest round it from NOHRSC's Sierra map, ``side`` px square."""
    scale_x, scale_y = picture.width / 445, picture.height / 604
    box = (round(MAP_CROP[0] * scale_x), round(MAP_CROP[1] * scale_y),
           round(MAP_CROP[2] * scale_x), round(MAP_CROP[3] * scale_y))
    tile = picture.convert("RGB").crop(box).resize((side, side), Image.Resampling.LANCZOS)
    return ImageEnhance.Brightness(tile).enhance(0.9) if night else tile


def _danger_chip(canvas, box, level):
    """The danger scale's own colour as a chip with the level's number: the one filled chip here."""
    name, colour = sources.DANGER_SCALE[level]
    canvas.draw.rounded_rectangle(box, radius=7, fill=colour,
                                  outline=canvas.color("rule") if level == 5 else None)
    ink = (255, 255, 255) if level >= 4 else (18, 26, 32)
    canvas.draw.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2 - 1), str(level), font=_figure_font(34), fill=ink,
                     anchor="mm")
    return name


def _snow(canvas, night, model, now, images):
    danger = model.get("danger")
    stations = model.get("snow") or []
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
        x -= canvas.text((x, y), "cm", 11, anchor="rm", bold=False) + 3
        for limit, colour in reversed(MAP_KEY):
            x -= canvas.text((x, y), f"{limit}", 11, anchor="rm", bold=False) + 3
            canvas.draw.rectangle((x - 8, y - 4, x, y + 4), fill=colour)
            x -= 8 + 6
        canvas.text((right, y + 15), "NOHRSC 积雪深度", 11, anchor="rm", bold=False)
        figures_right = x
    else:
        figures_right = right
    chip = (left, top + 2, left + 46, top + 48)
    if rated:
        name = _danger_chip(canvas, chip, danger["level"])
        x = chip[2] + 9
        canvas.text((x, top + 9), "雪崩危险", 12, anchor="lm", bold=False, width=text_right - x)
        canvas.draw.text((x, top + 27), name, font=_title_font(19), fill=canvas.color("ink"), anchor="lm")
        tomorrow = ((model.get("forecast") or {}).get("tomorrow") or {})
        if tomorrow:
            worst = max(tomorrow.values())
            canvas.text((x, top + 45), f"明日 {worst} {sources.DANGER_SCALE[worst][0]}", 12, anchor="lm", bold=False,
                        width=text_right - x)
    else:
        # Out of season the centre says so; in season its rating lapses in the small hours ("no
        # rating", seen 2026-12-11 05:50) until the day's forecast is published.
        waiting = bool(danger) and not danger.get("off_season")
        canvas.draw.text((left, top + 18), "今日预报待发布" if waiting else sources.snow_season(now),
                         font=_title_font(19), fill=canvas.color("ink"), anchor="lm")
        canvas.text((left, top + 42), "雪崩中心清晨更新" if waiting else "雪崩中心暂不发布预报", 12, anchor="lm",
                    bold=False, width=text_right - left)
    # Snow depths at the ski areas' SNOTEL stations: the day's figure, and its change on the day before.
    shown = stations[:3 if snow_map is None else 2]
    if not shown:
        return
    column = (figures_right - left) / len(shown)
    base = bottom - 36
    for index, station in enumerate(shown):
        x = left + index * column
        width = canvas.draw.textlength(str(station["depth_cm"]), font=_figure_font(24))
        canvas.draw.text((x, base + 10), str(station["depth_cm"]), font=_figure_font(24), fill=canvas.color("ink"),
                         anchor="lm")
        canvas.text((x + width + 3, base + 14), "cm", 11, anchor="lm", bold=False)
        name_w = canvas.text((x, base + 29), station["name"], 12, anchor="lm", bold=False, width=column - 4)
        change = station.get("change_cm")
        if change and name_w + 26 <= column:
            canvas.text((x + name_w + 4, base + 29), f"{change:+d}", 12, "up" if change > 0 else "down", anchor="lm")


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
