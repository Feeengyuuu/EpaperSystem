"""Image-first archive plates for landscape, portrait and paired photographs."""
from pathlib import Path

from PIL import Image, ImageOps

from utils.app_utils import get_font
from utils.local_wordmark import load_source_logo
from utils.page_canvas import PageCanvas

from .catalog import CITIES, COMPARISONS

LOGO = Path(__file__).resolve().parents[1] / "base_plugin" / "assets" / "source_logos" / "loc.png"
# A scan so pale that its greys span a sixth of the scale: stretched, or it prints as an empty plate.
FAINT = {"2018704895"}
DAY = {"paper": "#fff6de", "ink": "#211e18", "red": "#a43223", "green": "#135354", "rule": "#a08967"}
NIGHT = {"paper": "#101b1c", "ink": "#fff3d8", "red": "#ff9278", "green": "#8ddfd4", "rule": "#867451"}


def _title(c, pos, label, size):
    c.draw.text(pos, label, font=get_font("LXGW WenKai", size, "bold"), fill=c.color("ink"),
                anchor="lm")


def _credit(c, right, y):
    # Keep the Library's orange wordmark and let the paper show through.
    mark = load_source_logo(LOGO, 24, (255, 243, 216) if c.palette is NIGHT else None)
    if mark is None:
        c.text((right, y), "美国国会图书馆", 13, "green", anchor="rm")
    else:
        with mark:
            c.image.paste(mark, (right-mark.width, y-mark.height//2), mark)


def _signature(c, x, y):
    _title(c, (x, y), "城市旧影", 20)
    c.draw.rectangle((x+87, y-9, x+105, y+9), fill=c.color("red"))
    c.text((x+96, y), "藏", 14, "paper", anchor="mm")


def _wide(c, item, photo):
    # A single thin caption under the entire, uncropped scan. A panorama
    # may have enough spare height for the original English title as well.
    with ImageOps.contain(photo, (800, 444), Image.Resampling.LANCZOS) as plate:
        x = (800 - plate.width)//2
        extra = 444 - plate.height
        y = extra//2 if extra >= 50 else 0
        bottom = y+plate.height
        c.image.paste(plate, (x, y))
    if x >= 12:
        for i in (x//2, 799-x//2):
            c.rule((i, 10, i, bottom-11))
            c.rule((i-3, 10, i+3, 10), "red", 2)
            c.rule((i-3, bottom-11, i+3, bottom-11), "red", 2)
    if y:
        c.text((10, y/2), CITIES[item.location], 13, "green", anchor="lm")
        c.text((790, y/2), item.caption, 13, anchor="rm", width=565)
        if extra >= 78:
            c.text((400, bottom+y/2), item.note, 12, "green", anchor="mm", width=780)
    mid = 462 if y else (bottom+480)//2
    _signature(c, 9, mid)
    c.rule((126, mid-10, 126, mid+10))
    c.text((137, mid), item.location, 16, "green", anchor="lm")
    c.text((196, mid), item.period, 16, "red", anchor="lm", width=108)
    c.text((400, mid), item.title, 17, anchor="mm", width=186)
    c.text((680, mid), item.byline, 13, "green", anchor="rm", width=176)
    _credit(c, 792, mid)


def _portrait_detail(c, x, item, photo):
    # Use only the space left beside a full-height portrait. A small crop of
    # the same print is labelled explicitly, never presented as a second date.
    centers = {"90713569": (.55, .565), "2017770824": (.50, .32), "2018704895": (.55, .55),
               "2003663583": (.62, .55), "2018705128": (.43, .55), "2011631173": (.59, .51)}
    cx, cy = centers.get(item.record, (.5, .5))
    w, h = 790-x, 208
    span = min(.72 * photo.width, .46 * photo.height * w/h)
    left = max(0, min(cx*photo.width-span/2, photo.width-span))
    top = max(0, min(cy*photo.height-span*h/w/2, photo.height-span*h/w))
    with photo.resize((w, h), Image.Resampling.LANCZOS, (left, top, left+span, top+span*h/w)) as detail:
        c.image.paste(detail, (x, 114))
    c.text((x, 337), "原片局部", 13, "red", anchor="lm")
    c.text((790, 337), item.byline, 13, "green", anchor="rm", width=w-70)
    for i, line in enumerate(c.wrap(item.note, 14, w, 3)):
        c.text((x, 359+i*18), line, 14, anchor="lm")


def _vertical(c, item, photo, date, number, total):
    # Shorter and portrait prints use the full 480 px height. All type is
    # outside the image, in space the original aspect ratio leaves free.
    with ImageOps.contain(photo, (660, 480), Image.Resampling.LANCZOS) as plate:
        c.image.paste(plate, (0, (480-plate.height)//2))
        x = plate.width+10
    width = 790-x
    _signature(c, x, 21)
    c.rule((x, 41, 789, 41), "ink", 2)
    c.text((x, 66), item.location, 20, "green", anchor="lm")
    if width >= 300:
        c.text((790, 21), CITIES[item.location], 14, "green", anchor="rm")
        _title(c, (x+74, 66), item.title, 22)
        c.text((x, 94), item.period, 16, "red", anchor="lm")
        c.text((790, 94), f"{number:02} / {total:02}", 13, "green", anchor="rm")
        _portrait_detail(c, x, item, photo)
    else:
        c.text((x, 91), CITIES[item.location], 13, "green", anchor="lm", width=width)
        c.text((x, 130), item.period, min(25, width//6), "red", anchor="lm")
        c.text((x, 164), item.title, min(20, width//len(item.title)), anchor="lm")
        c.rule((x, 188, 789, 188))
        size = 15 if width >= 190 else 13
        for i, line in enumerate(c.wrap(item.note, size, width, 9)):
            c.text((x, 205+i*19), line, size, anchor="lm")
        c.text((x, 389), item.byline, 13 if c.width(item.byline, 13) <= width else 12, "green",
               anchor="lm", width=width)
    c.rule((x, 406, 789, 406))
    c.text((x, 422), f"馆藏 {item.record}", 12, anchor="lm", width=width)
    _credit(c, 790, 456)
    if width > 194:
        c.text((x, 456), f"{date:%Y.%m.%d}", 13, "green", anchor="lm")


def _paired(c, item, photo, modern, pair):
    # Show the single left-eye exposure next to the modern view. Crop each
    # within its own reviewed bounds; never stretch the bridge to align it.
    _signature(c, 9, 17)
    c.rule((126, 7, 126, 27))
    c.text((140, 17), "纽约 · 布鲁克林桥", 18, "green", anchor="lm")
    c.text((400, 17), "BROOKLYN BRIDGE", 14, anchor="mm")
    c.text((676, 17), "今昔对照", 16, "red", anchor="rm")
    _credit(c, 792, 17)
    for x, image, bounds in ((0, photo, pair.stereo_box), (401, modern, pair.modern_box)):
        box = tuple(round(f*v) for f, v in zip(bounds, image.size*2))
        with image.crop(box) as raw, ImageOps.fit(raw, (399, 414), method=Image.Resampling.LANCZOS) as panel:
            c.image.paste(panel, (x, 34))
    c.text((10, 464), item.period, 18, "red", anchor="lm")
    c.text((390, 464), item.byline, 14, anchor="rm")
    c.rule((399, 453, 399, 475))
    c.text((411, 464), pair.date, 17, "green", anchor="lm")
    c.text((790, 464), pair.credit, 13, anchor="rm")


def render(item, photo, date, number, total, night=False, dimensions=(800, 480), *, modern=None):
    c = PageCanvas(NIGHT if night else DAY)
    if item.record in FAINT:
        photo = ImageOps.autocontrast(photo, cutoff=1)
    comparison = COMPARISONS.get(item.record)
    if comparison and modern is not None:
        _paired(c, item, photo, modern, comparison)
    elif photo.width / photo.height >= 1.5:
        _wide(c, item, photo)
    else:
        _vertical(c, item, photo, date, number, total)
    return c.image if tuple(dimensions) == c.image.size else c.image.resize(tuple(dimensions), Image.Resampling.LANCZOS)
