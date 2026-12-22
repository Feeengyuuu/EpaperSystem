"""The monitoring-centre look of Bay Traffic Cams: a video wall with no gaps to spare.

The page is a grid of four columns and three rows of monitors a hair apart. The selected camera
takes two by two of them; the four nearest home stand to its right; four more of the Bay Area, or
the selected camera's last three hours and one more, fill the row under them.

A monitor is its picture, straight-edged and full, with a tag flush in its corner (channel number,
status lamp, the time the still was taken) and a caption under it: route shield, direction plaque,
place, and how far and which way it lies from home.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from utils.fonts import load_font

from . import sources
from .render import (
    ASSETS, WEEKDAYS, _direction_plate, _lapse_age, _message_board, _paste, _shield, _source_logo, _taken, valid_message,
)
from .sign_type import fit_sign


PALETTE = {"paper": "#000000", "ink": "#f4f7f8", "muted": "#b9c4ca", "rule": "#39444b", "live": "#ff5a4f",
           "stale": "#ffb000", "shade": "#000000"}
BLACK = (0, 0, 0)
# The lamps: a current still, one that stopped updating, none at all.
# Amber also marks the selected camera; cyan is the arrow the way a camera lies from home.
CURRENT, AMBER, LOST, WAY = (60, 214, 120), (255, 176, 0), (255, 90, 79), (88, 196, 240)
DEAD_SCREEN = (10, 14, 17)
MONO = Path(__file__).resolve().parents[2] / "utils" / "assets" / "space_fonts" / "DMMono-Medium.ttf"

HEAD = 48
SEAM = 2
COLUMNS = (0, 201, 402, 602, 802)
ROWS = (HEAD, 193, 338, 482)
CAPTION, MAIN_CAPTION = 21, 26
# A still is 4:3 and its monitor wider: most of what goes is the sky, where Caltrans prints its text.
STILL_CENTRE = (0.5, 0.7)


@lru_cache(maxsize=16)
def mono(size):
    return load_font(str(MONO), size)


def monitor_box(column, row, wide=1, high=1):
    """(left, top, right, bottom) of a monitor in the grid, right and bottom exclusive."""
    return COLUMNS[column], ROWS[row], COLUMNS[column + wide] - SEAM, ROWS[row + high] - SEAM


MAIN = monitor_box(0, 0, 2, 2)
SIDE = tuple(monitor_box(2 + index % 2, index // 2) for index in range(4))
STRIP = tuple(monitor_box(index, 2) for index in range(4))


def _code(canvas, xy, text, size, colour="ink", anchor="lm"):
    canvas.draw.text(xy, text, font=mono(size), fill=canvas.color(colour), anchor=anchor)
    return canvas.draw.textlength(text, font=mono(size))


def _picture(canvas, frame, box, caption, message="NO SIGNAL"):
    left, top, right, bottom = box
    size = (right - left, bottom - top - caption)
    if frame is None:
        canvas.draw.rectangle((left, top, right - 1, top + size[1] - 1), fill=DEAD_SCREEN)
        middle = (left + size[0] / 2, top + size[1] / 2)
        if message.isascii():
            _code(canvas, middle, message, 15, "muted", "mm")
        else:
            canvas.text(middle, message, 16, "muted", anchor="mm")
        return
    source = frame["image"]
    # Caltrans' own date bar is cut off: the tag carries the time.
    view = source.crop((0, 0, source.width, source.height - round(source.height * sources.CAPTION_BAR)))
    canvas.image.paste(ImageOps.fit(view, size, method=Image.Resampling.LANCZOS, centering=STILL_CENTRE), (left, top))


def _status(frame, now):
    """(lamp, words) of a still: nothing to say of a current one, else why it is not. Its age alone
    decides, fetched now or read from cache: the tag gives the time it was taken."""
    if frame is None:
        return LOST, ""
    minutes = sources.frame_age_minutes(frame, now)
    if minutes is None:
        return AMBER, "时间未知"
    if minutes >= sources.STALE_MINUTES:
        return AMBER, f"停更{minutes}分" if minutes < 60 else f"停更{minutes // 60}小时"
    return CURRENT, ""


def _tag(canvas, frame, box, number, now, *, selected=False, large=False, past=False):
    """The channel tag, flush in the monitor's corner."""
    left, top = box[:2]
    size, height, plate = (13, 20, 25) if large else (11, 16, 20)
    middle, taken = top + height / 2 + 0.5, _taken(frame)
    lamp, words = (None, "") if past else _status(frame, now)
    stamp = "" if taken is None else f"{taken:%Y-%m-%d %H:%M:%S}" if large else f"{taken:%H:%M:%S}"
    if words and not large and taken is not None:
        stamp = f"{taken:%H:%M}"
    width = plate + 6 + (11 if lamp else 0)
    width += (canvas.draw.textlength(stamp, font=mono(size)) + 6 if stamp else 0)
    width += (canvas.width(words, size - 1) + 6 if words else 0)
    canvas.draw.rectangle((left, top, left + width - 1, top + height - 1), fill=BLACK)
    canvas.draw.rectangle((left, top, left + plate - 1, top + height - 1), fill=AMBER if selected else canvas.color("ink"))
    _code(canvas, (left + plate / 2, middle), f"{number:02d}", size, BLACK, "mm")
    x = left + plate + 6
    if lamp:
        canvas.draw.ellipse((x, middle - 3.5, x + 6, middle + 2.5), fill=lamp)
        x += 11
    if stamp:
        x += _code(canvas, (x, middle), stamp, size) + 6
    if words:
        canvas.text((x, middle), words, size - 1, "stale", anchor="lm")


@lru_cache(maxsize=64)
def _arrow(bearing, size):
    """A navigation arrow turned to a bearing (0 = north, up), as a mask."""
    scale = 8 * size
    mask = Image.new("L", (scale, scale))
    ImageDraw.Draw(mask).polygon(((scale * 0.5, 0), (scale * 0.9, scale * 0.95), (scale * 0.5, scale * 0.72),
                                  (scale * 0.1, scale * 0.95)), fill=255)
    return mask.rotate(-bearing, Image.Resampling.BICUBIC).resize((size, size), Image.Resampling.LANCZOS)


def distance_text(camera):
    distance = camera["distance_km"]
    return f"{distance:.1f}km" if distance < 10 else f"{distance:.0f}km"


def place_name(camera, *, town=False):
    place = camera["place"]
    if town and camera.get("town") and camera["town"].lower() not in place.lower():
        return f"{place} · {camera['town']}"
    return place


# How highway signs shorten the words that make a place too long for its line.
ABBREVIATIONS = (("Boulevard", "Blvd"), ("Avenue", "Ave"), ("Interchange", "IC"), ("Toll Plaza", "Toll"), ("Bridge", "Br"),
                 ("Crossing", "Xing"), ("Entrance", "Ent"), ("Junction", "Jct"), ("Tunnel", "Tnl"), ("Street", "St"),
                 ("Road", "Rd"), ("Parkway", "Pkwy"), ("Expressway", "Expwy"), ("Highway", "Hwy"), ("Plaza", "Plz"),
                 ("Metering Lights", "Meter"), (r"On Off Ramp", "Ramps"), ("Offramp", "Ramp"), (r"Pedestrian Over\w*", "Ped OC"))
# What a long name can lose: the route it repeats, a second cross street, the way the camera looks
# (Caltrans cuts its names at 31 letters, so its last word may be half one).
SPARE = (r"^[NSEW]\d+\s+", r"\s*/.*$", r"\s+(?:North|South|East|West)\s?[Vv]\w*$", r"\s+Structure$")


def short_name(place):
    for part in SPARE:
        place = re.sub(part, "", place) or place
    for word, short in ABBREVIATIONS:
        place = re.sub(rf"\b{word}\b", short, place)
    return place


def _caption(canvas, camera, box, *, large=False):
    """The line under a picture; returns the place as written. Before it is cut, a long place is lettered
    narrower and shortened as signs do, then takes the distance's room, then the arrow's."""
    left, _top, right, bottom = box
    height, shield, plaque, small = (MAIN_CAPTION, 21, 16, 12) if large else (CAPTION, 17, 15, 10)
    middle = bottom - height / 2
    x = left + 5
    x += _shield(canvas, camera["route"], (x, round(middle - shield / 2)), shield) + 4
    plaque_w = _direction_plate(canvas, camera["direction"], (x, round(middle - plaque / 2)), plaque)
    x += plaque_w + 6 if plaque_w else 2
    distance = distance_text(camera)
    distance_w = canvas.draw.textlength(distance, font=mono(small))
    wordings = list(dict.fromkeys(([place_name(camera, town=True)] if large else [])
                                  + [camera["place"], short_name(camera["place"])]))
    lettering = (("EM", 14, 13), ("D", 14, 12)) if large else (("D", 12, 11), ("C", 12, 10))
    ends = [right - 5 - distance_w - small - 9, right - small - 11, right - 5]
    if large:
        ends = ends[:1]
    chosen = None
    for end in ends:
        for place in wordings:
            for series, size, least in lettering:
                legend = fit_sign(canvas, place, size, end - x, height - 3, series=series, min_size=least)
                if chosen is None or "…" not in legend.text:
                    chosen = (legend, end)
                if "…" not in legend.text:
                    break
            if "…" not in chosen[0].text:
                break
        if "…" not in chosen[0].text:
            break
    legend, end = chosen
    legend.draw(canvas, x, middle + 1, canvas.color("ink"))
    if end == right - 5:
        return legend.text
    edge = right - 5
    if end == ends[0]:
        _code(canvas, (edge, middle + 0.5), distance, small, "muted", "rm")
        edge -= distance_w + 3
    arrow = _arrow(int(camera.get("bearing", 0)) % 360, small)
    canvas.image.paste(WAY, (round(edge - small), round(middle - small / 2)), arrow)
    return legend.text


def _head(canvas, payload, now, shown):
    """What the wall is, whose cameras they are and how many are current; the message board; the clock."""
    x = 10 + max(canvas.text((10, 17), "湾区路况", 24, anchor="lm"), 90)
    _code(canvas, (11, 38), "TRAFFIC CAMERAS", 10, "muted")
    x += 14
    logo = _source_logo(canvas, 14)
    if logo is not None:
        _paste(canvas, logo, (x, 9))
    current = sum(_status(frame, now)[0] == CURRENT for frame in shown)
    lamp = CURRENT if shown and current == len(shown) else AMBER if current else LOST
    canvas.draw.ellipse((x, 34.5, x + 6, 40.5), fill=lamp)
    online = _code(canvas, (x + 11, 38), f"{current}/{len(shown)} ONLINE", 11)
    x += max(logo.width if logo is not None else 0, 11 + online) + 12
    clock = f"{now:%H:%M}"
    left = 792 - _code(canvas, (792, 24), clock, 29, anchor="rm") - 10
    date = canvas.text((left, 16), f"{now:%m.%d}", 14, anchor="rm")
    canvas.text((left, 34), f"周{WEEKDAYS[now.weekday()]}", 12, "muted", anchor="rm")
    message = payload.get("sign") if valid_message(payload.get("sign")) else None
    if message is None:
        return None
    # Every camera has a number here, the ones in the lower row from 06 on.
    tied, near = message.get("camera"), len(payload["cameras"])
    if isinstance(tied, int) and tied >= near:
        message = {**message, "camera": tied - near + 1 + len(SIDE)}
    return _message_board(canvas, message, x, left - date - 12, len(COLUMNS) * len(ROWS), now)


def _hour_ago(canvas, frame, box, hours, now):
    """A monitor showing the selected camera ``hours`` hours ago, under that camera's number."""
    _picture(canvas, frame, box, CAPTION)
    _tag(canvas, frame, box, 1, now, selected=True, past=True)
    middle = box[3] - CAPTION / 2
    canvas.text((box[0] + 6, middle), "缩时回放", 12, anchor="lm")
    canvas.text((box[2] - 5, middle), _lapse_age(frame, hours, now), 11, "muted", anchor="rm", bold=False)


def draw_wall(canvas, payload, now):
    cameras, frames = payload["cameras"][:1 + len(SIDE)], payload["frames"]
    history = list(reversed(cameras[0].get("history") or []))[-3:] if cameras and payload.get("lapse") else []
    extras = (payload.get("extras") or [])[:len(STRIP) - len(history)]
    # Channel numbers run over the wall as it is read; a time-lapse keeps the selected camera's.
    channels = {number: (camera, frames.get(camera["image"]))
                for number, camera in [*enumerate(cameras, 1), *enumerate(extras, 2 + len(SIDE))]}
    canvas.image.info["sign_board"] = _head(canvas, payload, now, [frame for _camera, frame in channels.values()])
    for index, url in enumerate(history):
        _hour_ago(canvas, frames.get(url), STRIP[index], len(history) - index, now)
    for number, box in enumerate((MAIN, *SIDE, *STRIP[len(history):]), 1):
        camera, frame = channels.get(number, (None, None))
        main = number == 1
        _picture(canvas, frame, box, MAIN_CAPTION if main else CAPTION,
                 "附近摄像头暂不可用" if main and camera is None else "NO SIGNAL")
        if camera is not None:
            _tag(canvas, frame, box, number, now, selected=main, large=main)
            _caption(canvas, camera, box, large=main)
