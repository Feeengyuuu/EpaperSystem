"""The marks Money Radar's panels lead their rows with: currencies, coins, companies and publishers."""

from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageOps

from plugins.base_plugin.cover_gallery import SOURCE_LOGO_DIR
from utils.local_wordmark import load_source_logo
from utils.safe_image import ImageLimits, safe_open_base64_image, safe_open_image
from utils.theme_utils import relative_luminance


ASSETS = Path(__file__).resolve().parent / "assets"
# The logos more than one page prints (the Fed's seal) live with the shared source logos.
SHARED_LOGOS = SOURCE_LOGO_DIR
_LIMITS = ImageLimits(max_bytes=256 * 1024, max_width=512, max_height=512, max_pixels=512 * 512)
# A holding's mark is the same file the stock tracker's holdings list shows
# (stocktracker/assets/logos/<symbol>.png).
HOLDING_LOGOS = Path(__file__).resolve().parents[1] / "stocktracker" / "assets" / "logos"
# Share classes whose mark is the company's (Berkshire's A and B shares however they are spelt), and
# the marks printed wholly in a deep brand ink that takes the night ink whole (Berkshire's navy).
HOLDING_LOGO_ALIASES = {"BRK.A": "brk", "BRK.B": "brk"}
NIGHT_INKED_HOLDING_LOGOS = {"brk"}
# The part of a wide logo that stands for it at icon size (left, top, right, bottom shares): BEA's
# chart mark, and the "S&P" of S&P Dow Jones Indices' wordmark.
MARK_CROPS = {"bea": (0.0, 0.0, 0.27, 0.72), "spdji": (0.0, 0.0, 0.285, 0.36)}
# A logo part this close to the paper in lightness would vanish on it: it is drawn in the ink.
LOGO_MIN_CONTRAST = 1.6
# A logo this opaque over its whole box is a tile with its own ground, and is left as it is.
LOGO_TILE_COVER = 0.9


def asset(name, height, *, width=None):
    """assets/<name>.png ``height`` px tall (and at most ``width`` wide), or None without the file."""
    path = ASSETS / f"{name}.png"
    if not path.is_file():
        return None
    with safe_open_image(path, limits=_LIMITS) as source:
        image = source.convert("RGBA")
    return ImageOps.contain(image, (round(width or height * 3), height), Image.Resampling.LANCZOS)


def flag(canvas, name, x, y, height):
    """A flag from ``x``, its middle on ``y``, in a hairline so a white field still reads as a flag."""
    art = asset(name, height)
    if art is None:
        return 0
    canvas.put(art, x, y)
    top = round(y - art.height / 2)
    canvas.draw.rectangle((round(x) - 1, top - 1, round(x) + art.width, top + art.height), outline=canvas.color("muted"))
    return art.width


def publisher(canvas, name, side):
    """The official mark of who publishes a figure, inside a ``side`` square (a wide logo cut to its mark)."""
    art = load_source_logo(ASSETS / "logos" / f"{name}.png", 64, canvas.color("ink") if canvas.night else None,
                           dark_parts=canvas.night and name == "spdji")
    if art is None:
        return None
    crop = MARK_CROPS.get(name)
    if crop:
        art = art.crop((round(art.width * crop[0]), round(art.height * crop[1]), round(art.width * crop[2]),
                        round(art.height * crop[3])))
        box = art.getchannel("A").point(lambda value: 255 if value > 16 else 0).getbbox()
        art = art.crop(box) if box else art
    return ImageOps.contain(art, (side, side), Image.Resampling.LANCZOS)


def holding_logo_name(symbol):
    """The stock tracker's logo file stem for a ticker: BRK.B, BRK-B and BRK/B all name Berkshire."""
    symbol = re.sub(r"[-/ ]", ".", str(symbol or "").strip().upper())
    return HOLDING_LOGO_ALIASES.get(symbol, symbol.lower())


def holding_logo(canvas, symbol, size, width):
    """The company's mark, at most ``size`` tall and ``width`` wide, its black parts in the night
    ink; None without one."""
    name = holding_logo_name(symbol)
    path = HOLDING_LOGOS / f"{name}.png"
    ink = canvas.color("ink") if canvas.night else None
    dark_parts = ink is not None and name in NIGHT_INKED_HOLDING_LOGOS
    logo = load_source_logo(path, size, ink, dark_parts=dark_parts)
    if logo is not None and logo.width > width:
        logo = load_source_logo(path, max(1, round(size * width / logo.width)), ink, dark_parts=dark_parts)
    return logo


def holding(canvas, symbol, x, y, size, slot):
    """A company's mark centred in ``slot`` px from ``x``; its ticker where there is no logo."""
    logo = holding_logo(canvas, symbol, size, slot)
    if logo is None:
        canvas.number(x + slot / 2, y, str(symbol), 10, slot, align="middle")
    else:
        canvas.put(logo, x + slot / 2, y, "middle")


def visible(logo, paper, ink):
    """``logo`` with the parts that would vanish on ``paper`` (a white mark by day, a black one by
    night) in ``ink``."""
    if sum(logo.getchannel("A").histogram()[128:]) >= LOGO_TILE_COVER * logo.width * logo.height:
        return logo
    ground = relative_luminance(paper)
    pixels = logo.load()
    for y in range(logo.height):
        for x in range(logo.width):
            red, green, blue, alpha = pixels[x, y]
            if alpha < 8:
                continue
            lighter, darker = sorted((relative_luminance((red, green, blue)), ground), reverse=True)
            if (lighter + 0.05) / (darker + 0.05) < LOGO_MIN_CONTRAST:
                pixels[x, y] = (*ink[:3], alpha)
    return logo


def kept_logo(canvas, encoded, width, height):
    """A logo kept with a reading (base64), fitted and made to stand on the page; None without one."""
    try:
        logo = safe_open_base64_image(encoded or "", limits=_LIMITS).convert("RGBA")
    except (OSError, ValueError, TypeError):
        return None
    logo = ImageOps.contain(logo, (width, height), Image.Resampling.LANCZOS)
    return visible(logo, tuple(canvas.color("paper")), tuple(canvas.color("ink")))


def ticker_logo(canvas, row, width, height):
    """A discussed ticker's logo: the holdings' own mark where the page has one, else the kept one."""
    return holding_logo(canvas, row["ticker"], height, width) or kept_logo(canvas, row.get("logo"), width, height)
