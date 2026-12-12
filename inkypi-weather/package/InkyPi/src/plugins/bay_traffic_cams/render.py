"""800 x 480 Bay Traffic Cams page, laid out like a traffic operations centre: the main camera
large on the left with its last three hourly stills beneath (a time-lapse up to now), four
cameras on other roads on the right.

Every camera is labelled the way the road signs it: its official route shield, the cardinal
direction plaque posted with it (NORTH, SOUTH, EAST, WEST) and a green guide sign with the place, then a navigation arrow the way it lies from
home and how long ago the still was taken; one that stopped updating is marked 画面停更.
Each still carries a CCTV-style camera tag.

When one of Caltrans' changeable message signs reports something that matters (a crash, blocked
lanes, a closure, chain control), the header's note gives its place to a message board with the
sign's own lines, what they report and where the sign stands.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from utils.local_wordmark import paste_local_wordmark
from utils.page_canvas import PageCanvas

from . import crt, sources
from .sign_type import fit_sign


ASSETS = Path(__file__).resolve().parent / "assets"
DAY = {"paper": "#ffffff", "ink": "#121a20", "muted": "#3a454d", "rule": "#a6a6a6", "live": "#d42020",
       "stale": "#8a5a00", "shade": "#121a20"}
NIGHT = {"paper": "#000000", "ink": "#edf1ea", "muted": "#c6d0d5", "rule": "#5a5a5a", "live": "#ff6b6b",
         "stale": "#f0b44a", "shade": "#000000"}
# Used only when a route has no shield file: Interstate blue, state route green, US route black.
ROUTE_COLOURS = {"I": (0x00, 0x3F, 0x87), "SR": (0x1E, 0x7B, 0x46), "US": (0x24, 0x24, 0x24)}
# Guide signs are MUTCD green with white legend and border.
GUIDE_GREEN = (0x00, 0x6B, 0x3F)
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
MAIN = (12, 58, 452, 372)
STRIP = (12, 380, 452, 470)
# The patrol strip's cameras are named on guide signs this tall under their stills.
PATROL_SIGN_HEIGHT = 17
SIDE = (464, 58, 788, 470)
# A still older than this is marked as not updating.
STALE_MINUTES = 30
WEEKDAYS = "一二三四五六日"
# Caltrans' logo in the header's note, this tall.
CALTRANS_LOGO_HEIGHT = 15


def _rgb(value):
    if isinstance(value, str) and value.startswith("#") and len(value) == 7:
        return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))
    return value


def _palette(settings):
    if crt_style(settings):
        return {key: _rgb(value) for key, value in crt.PALETTE.items()}
    theme = (settings or {}).get("_inkypi_theme") or {}
    palette = NIGHT if theme.get("mode", (settings or {}).get("themeMode")) == "night" else DAY
    return {key: _rgb(value) for key, value in palette.items()}


def route_colour(route):
    prefix = str(route or "").split("-", 1)[0].upper()
    return ROUTE_COLOURS.get(prefix, ROUTE_COLOURS["SR"])


def age_label(frame, now):
    """(label, stale) for a still: "2分钟前", or its age once it stops updating."""
    stamp = (frame or {}).get("taken") or (frame or {}).get("fetched")
    try:
        taken = datetime.fromisoformat(str(stamp))
        minutes = max(0, int((now - taken).total_seconds() // 60))
    except (TypeError, ValueError):
        return ("时间未知", True) if frame else ("", False)
    text = "刚刚" if minutes < 1 else f"{minutes}分钟前" if minutes < 60 else f"{minutes // 60}小时前"
    return text, minutes >= STALE_MINUTES


@lru_cache(maxsize=64)
def _art(folder, name, height):
    path = ASSETS / folder / f"{name}.png"
    if not path.is_file():
        return None
    with Image.open(path) as source:
        art = source.convert("RGBA")
    return art.resize((max(1, round(art.width * height / art.height)), height), Image.Resampling.LANCZOS)


@lru_cache(maxsize=64)
def _nav_arrow(bearing, size):
    """The navigation arrow turned to a bearing (0 = north, up), in a size x size square."""
    art = _art("icons", "nav_arrow", 64)
    if art is None:
        return None
    side = max(art.size)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.alpha_composite(art, ((side - art.width) // 2, (side - art.height) // 2))
    turned = square.rotate(-bearing, resample=Image.Resampling.BICUBIC, expand=True)
    return ImageOps.contain(turned, (size, size), method=Image.Resampling.LANCZOS)


def _paste(canvas, art, xy):
    canvas.image.paste(art, (round(xy[0]), round(xy[1])), art)


def _source_logo(canvas, height):
    """Caltrans' logo (assets/logos) ``height`` tall: its blue-green mark as printed, its black
    lettering in the page's ink where the page is dark; None without the file."""
    logo = _art("logos", "caltrans", height)
    if logo is None:
        return None
    paper, ink = canvas.color("paper"), canvas.color("ink")
    if sum(paper) < sum(ink):
        pixels = logo.load()
        for y in range(logo.height):
            for x in range(logo.width):
                red, green, blue, alpha = pixels[x, y]
                if alpha and max(red, green, blue) < 110 and max(red, green, blue) - min(red, green, blue) < 40:
                    pixels[x, y] = (*ink, alpha)
    return logo


def crt_style(settings):
    """The control-room look is the default; "modern" keeps the plain cards."""
    return str((settings or {}).get("frameStyle") or "crt").strip().lower() != "modern"


def _view(frame, size):
    source = frame["image"]
    width, height = source.size
    # Caltrans' own date bar is cut off: each still carries its age on the page instead.
    view = source.crop((0, 0, width, height - round(height * sources.CAPTION_BAR)))
    return ImageOps.fit(view, size, method=Image.Resampling.LANCZOS)


def _still(canvas, frame, box, radius=6, bezel=(6, 10)):
    """Paste a still into ``box`` and return the box the picture fills: the whole box, or in the
    control-room style the screen of the CRT monitor drawn around it."""
    x0, y0, x1, y1 = [int(value) for value in box]
    if getattr(canvas, "crt", False):
        sx0, sy0, sx1, sy1 = crt.screen_box((x0, y0, x1, y1), *bezel)
        size = (max(1, sx1 - sx0), max(1, sy1 - sy0))
        tile = _view(frame, size) if frame is not None else None
        screen = crt.monitor(canvas.image, (x0, y0, x1, y1), tile, bezel=bezel[0], chin=bezel[1], radius=radius + 4)
        if frame is None:
            crt.osd_text(canvas.draw, ((sx0 + sx1) / 2, (sy0 + sy1) / 2), "NO SIGNAL", 16, crt.OSD, anchor="mm")
        return screen
    size = (max(1, x1 - x0), max(1, y1 - y0))
    if frame is None:
        canvas.draw.rounded_rectangle(box, radius=radius, fill=canvas.color("rule"))
        canvas.text(((x0 + x1) / 2, (y0 + y1) / 2), "暂无画面", 12, "paper", anchor="mm")
        return x0, y0, x1, y1
    tile = _view(frame, size)
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    canvas.image.paste(tile, (x0, y0), mask)
    return x0, y0, x1, y1


def _taken(frame):
    try:
        return sources.local_now(datetime.fromisoformat(str((frame or {}).get("taken"))))
    except (TypeError, ValueError):
        return None


def _crt_osd(canvas, screen, number, camera, frame, now, *, size):
    """A recorder's on-screen text: the camera and its id at the top left (PATROL for the roving
    main view), a red REC at the top right (or the still's age in amber once it stops updating),
    the time it was taken at the bottom right."""
    sx0, sy0, sx1, sy1 = screen
    pad = 6 if size >= 13 else 4
    label = ("PATROL" if camera.get("patrol") else f"CAM-{number:02d}") + (
        f"  {camera['id']}" if camera.get("id") and size >= 13 else "")
    crt.osd_text(canvas.draw, (sx0 + pad, sy0 + pad), label, size)
    if frame is None:
        return
    age, stale = age_label(frame, now)
    if stale or frame.get("live") is False:
        status = "画面停更" if stale else "缓存"
        canvas.text((sx1 - pad, sy0 + pad + size / 2), f"{status} {age}", max(9, size - 4), crt.PALETTE["stale"],
                    anchor="rm", stroke=(0, 0, 0))
    else:
        rec_w = crt.osd_text(canvas.draw, (sx1 - pad, sy0 + pad), "REC", size, crt.REC, anchor="ra")
        dot = size * 0.26
        cx, cy = sx1 - pad - rec_w - dot - 4, sy0 + pad + size * 0.5
        canvas.draw.ellipse((cx - dot, cy - dot, cx + dot, cy + dot), fill=crt.REC, outline=(0, 0, 0))
    taken = _taken(frame)
    if taken is not None:
        stamp = f"{taken:%m-%d-%y  %H:%M}" if size >= 13 else f"{taken:%H:%M}"
        crt.osd_text(canvas.draw, (sx1 - pad, sy1 - pad), stamp, size, anchor="rd")


def _badge(canvas, xy, text, fill, size=11, *, right=False):
    x, y = xy
    width = canvas.width(text, size) + 12
    left = x - width if right else x
    canvas.draw.rounded_rectangle((left, y, left + width, y + size + 8), radius=(size + 8) // 2, fill=fill)
    canvas.text((left + width / 2, y + (size + 8) / 2), text, size, WHITE, anchor="mm")
    return width


def _cam_tag(canvas, xy, number, camera):
    """A CCTV-style tag on the still: "CAM 01 · TVB11", white on a dark plate."""
    text = f"CAM {number:02d}" + (f" · {camera['id']}" if camera.get("id") else "")
    width = canvas.width(text, 9) + 10
    x, y = xy
    canvas.draw.rectangle((x, y, x + width, y + 15), fill=(18, 18, 18))
    canvas.text((x + 5, y + 7.5), text, 9, WHITE, anchor="lm")


def _shield(canvas, route, xy, height):
    """The route's official shield (or a coloured tab when there is none); returns its width."""
    x, y = xy
    art = _art("shields", route, height)
    if art is not None:
        _paste(canvas, art, (x, y))
        return art.width
    width = canvas.width(route, height - 9) + 10
    canvas.draw.rounded_rectangle((x, y, x + width, y + height), radius=4, fill=route_colour(route))
    canvas.text((x + width / 2, y + height / 2), route, height - 9, WHITE, anchor="mm")
    return width


def _direction_plate(canvas, direction, xy, height):
    """The cardinal direction plaque posted with a shield, as the MUTCD draws it: a black legend
    ("NORTH") inside a black border on white, about twice as wide as it is tall. Returns its
    width (0 without a direction)."""
    label = sources.direction_label(direction)
    if not label:
        return 0
    x, y = xy
    size = height - 7
    legend = fit_sign(canvas, label, size, 60, height - 5, series="C")
    width = max(round(height * 2.1), legend.width + 10)
    canvas.draw.rounded_rectangle((x, y, x + width, y + height), radius=2, fill=WHITE)
    canvas.draw.rounded_rectangle((x + 1, y + 1, x + width - 1, y + height - 1), radius=2, outline=BLACK, width=2)
    legend.draw(canvas, x + (width - legend.width) / 2, y + height / 2 + 0.5, BLACK)
    return width


def _sign_legend(canvas, text, height, max_width, series):
    size = height - 7
    return fit_sign(canvas, text, size, max_width - 10, height - 5, series=series, min_size=max(11, size - 2))


def _sign_width(canvas, text, height, max_width, *, series="D"):
    """How wide _guide_sign draws ``text``: to centre a sign before drawing it."""
    legend = _sign_legend(canvas, text, height, max_width, series) if max_width >= 24 else None
    return min(max_width, max(24, legend.width + 10)) if legend is not None and legend.runs else 0


def _guide_sign(canvas, text, xy, height, max_width, *, series="EM"):
    """A green guide sign with a white border and legend, as wide as its text allows."""
    x, y = xy
    if max_width < 24:
        return 0
    legend = _sign_legend(canvas, text, height, max_width, series)
    if not legend.runs:
        return 0
    width = min(max_width, max(24, legend.width + 10))
    canvas.draw.rounded_rectangle((x, y, x + width, y + height), radius=3, fill=GUIDE_GREEN)
    canvas.draw.rounded_rectangle((x + 1.5, y + 1.5, x + width - 1.5, y + height - 1.5), radius=2, outline=WHITE,
                                  width=1)
    legend.draw(canvas, x + 5, y + height / 2 + 1, WHITE)
    return width


def _where(canvas, camera, right, middle, size, *, compass=True):
    """The navigation arrow the way the camera lies from home, then "西南 2.4 公里", ending at
    ``right``; returns where it starts."""
    text = f"{camera['distance_km']:.1f} 公里"
    if compass:
        text = f"{sources.compass_label(camera.get('bearing', 0))} {text}"
    left = right - canvas.width(text, size, bold=False)
    canvas.text((right, middle), text, size, "muted", anchor="rm", bold=False)
    arrow = _nav_arrow(int(camera.get("bearing", 0)) % 360, size + 8)
    if arrow is not None:
        left -= arrow.width + 3
        _paste(canvas, arrow, (left, middle - arrow.height / 2))
    return left


def _main(canvas, payload, now):
    cameras = payload["cameras"]
    frames = payload["frames"]
    x0, y0, x1, y1 = MAIN
    if not cameras:
        canvas.draw.rounded_rectangle(MAIN, radius=8, outline=canvas.color("rule"))
        canvas.text(((x0 + x1) / 2, (y0 + y1) / 2), "附近摄像头暂不可用", 16, "muted", anchor="mm")
        return
    camera = cameras[0]
    frame = frames.get(camera["image"])
    still_bottom = y1 - 30
    screen = _still(canvas, frame, (x0, y0, x1, still_bottom), radius=8, bezel=(9, 15))
    age, stale = age_label(frame, now)
    if getattr(canvas, "crt", False):
        _crt_osd(canvas, screen, 1, camera, frame, now, size=13)
    elif frame is not None and not stale:
        cached = frame.get("live") is False
        _badge(canvas, (x0 + 10, y0 + 10), "缓存" if cached else "● LIVE",
               canvas.color("stale" if cached else "live"), 11)
    if getattr(canvas, "crt", False):
        pass
    elif stale:
        _badge(canvas, (x1 - 10, y0 + 10), f"画面停更 · {age}", canvas.color("stale"), 11, right=True)
    elif age:
        _badge(canvas, (x1 - 10, y0 + 10), age, canvas.color("shade"), 11, right=True)
    if frame is not None and not getattr(canvas, "crt", False):
        _cam_tag(canvas, (x0 + 8, still_bottom - 23), 1, camera)
    top = y1 - 25
    x = x0 + _shield(canvas, camera["route"], (x0, top), 25) + 5
    x += _direction_plate(canvas, camera["direction"], (x, top + 3), 19)
    where_left = _where(canvas, camera, x1, top + 12.5, 12)
    # The roving view names its town too: it can be anywhere in the Bay Area.
    place = camera["place"]
    if camera.get("patrol") and camera.get("town") and camera["town"].lower() not in place.lower():
        place = f"{place} · {camera['town']}"
    _guide_sign(canvas, place, (x + 6, top + 2), 21, where_left - x - 14)


# A reference still taken this far from the hour it stands for is an old one Caltrans kept.
LAPSE_SLACK = timedelta(minutes=90)


def _lapse_label(frame, hours, now):
    """ "1小时前 · 09:45" from when the still was taken, or just the hour it stands for; a still
    Caltrans did not renew (taken far from that hour) shows its own date and time instead."""
    stamp = (frame or {}).get("taken")
    try:
        taken = sources.local_now(datetime.fromisoformat(str(stamp)))
    except (TypeError, ValueError):
        return f"{hours}小时前"
    if abs(now - timedelta(hours=hours) - taken) > LAPSE_SLACK:
        return f"{taken:%m-%d %H:%M}"
    return f"{hours}小时前 · {taken:%H:%M}"


def _more_patrol(canvas, payload, now):
    """Three more of the Bay Area's cameras, live, each named by its place and town."""
    x0, y0, x1, y1 = STRIP
    icon = _art("icons", "cctv", 34)
    if icon is not None:
        _paste(canvas, icon, (x0 + 30 - icon.width / 2, y0 + 6))
    canvas.text((x0 + 30, y0 + 54), "湾区巡视", 11, anchor="mm")
    canvas.text((x0 + 30, y0 + 70), f"另 {len(payload['extras'])} 个镜头", 9, "muted", anchor="mm", bold=False)
    left, gap = x0 + 66, 8
    count = len(payload["extras"])
    width = (x1 - left - gap * (count - 1)) / count
    for index, camera in enumerate(payload["extras"]):
        cell_x = left + index * (width + gap)
        frame = payload["frames"].get(camera["image"])
        screen = _still(canvas, frame, (cell_x, y0, cell_x + width, y1 - PATROL_SIGN_HEIGHT - 3), radius=5, bezel=(4, 7))
        taken = _taken(frame)
        if getattr(canvas, "crt", False) and taken is not None:
            crt.osd_text(canvas.draw, (screen[2] - 4, screen[3] - 4), f"{taken:%H:%M}", 9, anchor="rd")
        # Named on a green guide sign as the cameras beside it are, centred under its still: its
        # place and town when both fit whole, else the place alone.
        place = camera["place"]
        town = f"{place} · {camera['town']}" if camera.get("town") and camera["town"].lower() not in place.lower() else ""
        if town and "…" not in _sign_legend(canvas, town, PATROL_SIGN_HEIGHT, width, "D").text:
            place = town
        sign_top = y1 - PATROL_SIGN_HEIGHT
        sign_w = _sign_width(canvas, place, PATROL_SIGN_HEIGHT, width)
        _guide_sign(canvas, place, (round(cell_x + (width - sign_w) / 2), sign_top), PATROL_SIGN_HEIGHT, width,
                    series="D")


def _timelapse(canvas, payload, now):
    """The main camera's hourly stills, oldest first, leading up to the live view above; when
    those stills are not real ones, more of the patrol instead."""
    if payload.get("extras"):
        _more_patrol(canvas, payload, now)
        return
    cameras = payload["cameras"]
    x0, y0, x1, y1 = STRIP
    history = list(reversed(cameras[0].get("history") or [])) if cameras else []
    icon = _art("icons", "timelapse", 40)
    if icon is not None:
        _paste(canvas, icon, (x0 + 30 - icon.width / 2, y0 + 2))
    canvas.text((x0 + 30, y0 + 54), "缩时回放", 11, anchor="mm")
    canvas.text((x0 + 30, y0 + 70), f"过去 {len(history)} 小时", 9, "muted", anchor="mm", bold=False)
    if not history:
        return
    left = x0 + 66
    gap = 8
    width = (x1 - left - gap * (len(history) - 1)) / len(history)
    for index, url in enumerate(history):
        cell_x = left + index * (width + gap)
        frame = payload["frames"].get(url)
        _still(canvas, frame, (cell_x, y0, cell_x + width, y1 - 16), radius=5, bezel=(4, 7))
        label = _lapse_label(frame, len(history) - index, now)
        canvas.text((cell_x + width / 2, y1 - 7), label, 10, "muted", anchor="mm", bold=False, width=width)


def _side(canvas, payload, now):
    cameras = payload["cameras"][1:5]
    x0, y0, x1, y1 = SIDE
    cell_w = (x1 - x0 - 10) / 2
    cell_h = (y1 - y0 - 10) / 2
    for index, camera in enumerate(cameras):
        column, row = index % 2, index // 2
        cx = x0 + column * (cell_w + 10)
        cy = y0 + row * (cell_h + 10)
        frame = payload["frames"].get(camera["image"])
        screen = _still(canvas, frame, (cx, cy, cx + cell_w, cy + cell_h - 48), radius=6, bezel=(5, 10))
        if getattr(canvas, "crt", False):
            _crt_osd(canvas, screen, index + 2, camera, frame, now, size=10)
        elif frame is not None:
            _cam_tag(canvas, (cx + 5, cy + 5), index + 2, camera)
        # The still's age sits on it, as on the main view, so the guide sign gets the whole width.
        age, stale = age_label(frame, now)
        if getattr(canvas, "crt", False):
            pass
        elif stale:
            _badge(canvas, (cx + cell_w - 5, cy + cell_h - 70), "画面停更", canvas.color("stale"), 9, right=True)
        elif age and frame is not None:
            _badge(canvas, (cx + cell_w - 5, cy + cell_h - 70), age, canvas.color("shade"), 9, right=True)
        top = cy + cell_h - 45
        x = cx + _shield(canvas, camera["route"], (cx, top), 21) + 4
        _direction_plate(canvas, camera["direction"], (x, top + 2), 17)
        _where(canvas, camera, cx + cell_w, top + 10.5, 10)
        _guide_sign(canvas, camera["place"], (cx, top + 25), 19, cell_w, series="D")


# The header's message board: the face of one of Caltrans' changeable message signs with the
# lines the sign shows, in the header between its top and the rule; then what the message
# reports and where the sign stands.
BOARD_TOP, BOARD_BOTTOM = 4, 48
BOARD_FACE = (6, 7, 8)
# The sign's lines are highway lettering (Roadgeek series D) in the signs' LED amber (the owner's
# choice), a yellow the six-colour panel prints almost pure; the housing's beacons are amber.
BOARD_INK = (255, 214, 10)
BOARD_BEACON = (255, 176, 0)
BOARD_TEXT = 13
BOARD_LINE = 13
BOARD_MAX_LINE = 190
# Kinds that are happening now take the page's red; a notice or the weather its amber.
BOARD_URGENT = ("crash", "alert", "blocked")


def valid_message(message):
    """Whether a payload's sign message has the shape the board draws."""
    return (isinstance(message, dict) and isinstance(message.get("lines"), list) and 1 <= len(message["lines"]) <= 3
            and all(isinstance(line, str) and line for line in message["lines"])
            and all(isinstance(message.get(key), str) for key in ("label", "route", "kind")))


def board_notes(message, wall=5):
    """The note beside the board, fullest wording first: when the sign put the message up, the
    camera on screen that looks at its road (the main view, a numbered one of the ``wall``
    cameras, or one of the patrol strip's after them) and how many more messages wait. A narrow
    header takes the first wording that fits, so the camera outlasts the hour and the count."""
    try:
        posted = f"{datetime.fromisoformat(str(message.get('posted'))):%H:%M}"
    except (TypeError, ValueError):
        posted = ""
    tied = message.get("camera")
    camera = "" if not isinstance(tied, int) or tied < 0 else (
        "主画面同路" if tied == 0 else f"CAM-{tied + 1:02d} 同路" if tied < wall else "巡视镜头同路")
    more = f"另 {message['more']} 条" if isinstance(message.get("more"), int) and message["more"] > 0 else ""
    wordings = [(posted and f"{posted} 发布", camera, more), (posted, camera, more), (posted, camera), (camera, more),
                (camera,), (posted and f"{posted} 发布", more), (posted and f"{posted} 发布",), (posted,)]
    notes = [" · ".join(part for part in wording if part) for wording in wordings]
    return list(dict.fromkeys(note for note in notes if note))


def _message_board(canvas, message, left, right, wall=5):
    """Draw the message board from ``left`` in the header and return its face's box; None (and
    nothing drawn) when the face does not fit before ``right``.

    The face is the sign's: a black panel in a grey housing, an amber beacon in each upper
    corner, with the sign's own lines centred as the sign centres them. Beside it, as far as there
    is room: a pill with what the message reports (red when it is happening now, amber for a
    notice or the weather) and a note, then the sign's place the way the cameras are named, by
    route shield, direction plaque and guide sign."""
    legends = [fit_sign(canvas, line, BOARD_TEXT, BOARD_MAX_LINE, BOARD_LINE + 3, series="D") for line in message["lines"]]
    face_w = round(max(legend.width for legend in legends)) + 30
    if left + face_w > right:
        return None
    face = (round(left), BOARD_TOP, round(left) + face_w, BOARD_BOTTOM)
    canvas.draw.rounded_rectangle(face, radius=4, fill=BOARD_FACE, outline=crt.BEZEL_LIGHT, width=1)
    for x in (face[0] + 7, face[2] - 7):
        canvas.draw.ellipse((x - 3, BOARD_TOP + 4, x + 3, BOARD_TOP + 10), fill=BOARD_BEACON)
    middle = (BOARD_TOP + BOARD_BOTTOM) / 2
    for index, legend in enumerate(legends):
        y = middle + (index - (len(legends) - 1) / 2) * BOARD_LINE
        legend.draw(canvas, (face[0] + face[2] - legend.width) / 2, y + 0.5, BOARD_INK)
    x = face[2] + 10
    urgent = message["kind"] in BOARD_URGENT
    fill = canvas.color("live" if urgent else "stale")
    label_w = canvas.width(message["label"], 11) + 14
    if x + label_w <= right:
        canvas.draw.rounded_rectangle((x, 7, x + label_w, 25), radius=9, fill=fill)
        # Dark lettering on a light pill (the console's amber), white on a dark one.
        light = 0.299 * fill[0] + 0.587 * fill[1] + 0.114 * fill[2] > 160
        canvas.text((x + label_w / 2, 16), message["label"], 11, BLACK if light else WHITE, anchor="mm")
        room = right - x - label_w - 6
        note = next((note for note in board_notes(message, wall) if canvas.width(note, 10, bold=False) <= room), "")
        if note:
            canvas.text((x + label_w + 6, 16), note, 10, "ink", anchor="lm", bold=False)
    if x + 24 <= right:
        where = x + _shield(canvas, message["route"], (x, 29), 19) + 4
        where += _direction_plate(canvas, message.get("direction"), (where, 31), 15)
        place = str(message.get("place") or "")
        count = f"等 {message['signs']} 处" if isinstance(message.get("signs"), int) and message["signs"] > 1 else ""
        count_w = canvas.width(count, 10, bold=False) + 5 if count else 0
        if place:
            where += 4
            where += _guide_sign(canvas, place, (where, 30), 17, right - where - count_w, series="D")
        if count and where + count_w <= right:
            canvas.text((where + 5, 38.5), count, 10, "ink", anchor="lm", bold=False)
    return face


def render_page(dimensions, payload, settings, now):
    canvas = PageCanvas(_palette(settings), family=(settings or {}).get("fontFamily") or "Microsoft YaHei")
    canvas.crt = crt_style(settings)
    placed = paste_local_wordmark(canvas.image, ASSETS / "title_wordmark.png", (10, 2, 250, 50), align="left")
    title_right = placed[2] if placed else 14 + canvas.text((14, 26), "湾区路况", 28, anchor="lm")
    date_left = 788 - canvas.text((788, 26), f"{now:%m.%d} 周{WEEKDAYS[now.weekday()]} {now:%H:%M}", 16, anchor="rm")
    x = title_right + 16
    cameras = payload["cameras"]
    roving = bool(cameras and cameras[0].get("patrol"))
    near = len(cameras) - (1 if roving else 0)
    # The cameras' owner by its own logo (its black lettering in the page's ink on a dark page).
    caltrans = _source_logo(canvas, CALTRANS_LOGO_HEIGHT)
    if caltrans is not None:
        _paste(canvas, caltrans, (x, 26 - caltrans.height / 2))
        x += caltrans.width + 12
    # A message one of Caltrans' signs shows that matters takes the note's place, as a board.
    message = payload.get("sign") if valid_message(payload.get("sign")) else None
    board = _message_board(canvas, message, x, date_left - 12, len(cameras)) if message else None
    if board is None:
        note = "实时监控" if caltrans is not None else "Caltrans 实时监控"
        if roving:
            note += " · 湾区随机巡视"
        if near:
            note += f" · 离家最近 {near} 个镜头"
        canvas.text((x, 26), note, 13, "ink", anchor="lm", bold=False, width=date_left - x - 12)
    canvas.image.info["sign_board"] = board
    canvas.rule((12, 52, 788, 52), "ink", 2)
    _main(canvas, payload, now)
    _timelapse(canvas, payload, now)
    _side(canvas, payload, now)
    result = canvas.image
    if tuple(dimensions) != (800, 480):
        result = result.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return result
