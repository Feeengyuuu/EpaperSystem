"""The grounds of the live overview's titles.

A section's is a ribbon of the section's own colour, slanted at its end, with the title in white on
it and, where there is room, a figure of what the section lists. A game's is a strip of its own key
art, dimmed under white lettering."""

from __future__ import annotations

from PIL import Image, ImageChops, ImageDraw, ImageOps

from utils.theme_utils import contrast_ratio

WHITE = (255, 255, 255)
# Deep enough for white lettering by day and by night.
RIBBONS = {"played": (18, 84, 148), "movers": (4, 120, 87), "sellers": (178, 24, 56)}
# The ribbon's slant, then the two strokes that carry it on (offset and width).
SLANT, STROKES = 10, ((5, 6), (15, 3))
# The figures' share of white over the ribbon.
FIGURE_TONE = 0.3
SCALE = 4
# A game's name lies on a strip of its art cut this wide and tall (enough for either board's band),
# from a little above the art's middle, where the faces and the horizon are.
STRIP_SIZE, STRIP_CENTRING = (336, 33), (0.5, 0.38)
# How much black the strip is dimmed with: the first share under which all but its brightest
# pixels give white this contrast.
DIMS, NAME_CONTRAST, BRIGHT_SHARE = (0.42, 0.48, 0.54, 0.6, 0.66), 4.5, 0.15


def _tone(colour, amount):
    return tuple(round(255 * amount + part * (1 - amount)) for part in colour)


def _players(draw, left, top, right, bottom, fill):
    """Bars of rising and falling heights: players online."""
    heights = (0.3, 0.45, 0.38, 0.6, 0.78, 0.66, 0.92, 0.7, 0.5)
    step = (right - left) / len(heights)
    for index, height in enumerate(heights):
        x = left + index * step
        draw.rectangle((x, bottom - (bottom - top) * height, x + step * 0.62, bottom), fill=fill)


def _rising(draw, left, top, right, bottom, fill):
    """Three arrowheads climbing to the right."""
    width, height = (right - left) / 3, bottom - top
    half, thick = width * 0.42, height * 0.24
    drop = half * 0.8
    climb = (height * 0.9 - drop - thick) / 2
    for index in range(3):
        x, y = left + index * width, top + (2 - index) * climb
        draw.polygon(((x, y + drop), (x + half, y), (x + 2 * half, y + drop), (x + 2 * half, y + drop + thick),
                      (x + half, y + thick), (x, y + drop + thick)), fill=fill)


# What is drawn before the slant, and how wide; the best sellers' title leaves no room for one.
FIGURES = {"played": (_players, 76), "movers": (_rising, 54)}


def white_glyph(badge):
    """The white drawing of a round badge without its disc, cropped to itself."""
    red, green, blue, alpha = badge.convert("RGBA").split()
    light = ImageChops.darker(ImageChops.darker(red, green), blue).point(lambda value: max(0, min(255, (value - 130) * 3)))
    # The disc's own edge may be light too: only its inner part is the drawing.
    inside = Image.new("L", badge.size, 0)
    margin = round(badge.width * 0.1)
    ImageDraw.Draw(inside).ellipse((margin, margin, badge.width - margin, badge.height - margin), fill=255)
    mask = ImageChops.darker(ImageChops.darker(light, alpha), inside)
    glyph = Image.new("RGBA", badge.size, (*WHITE, 0))
    glyph.putalpha(mask)
    box = mask.point(lambda value: 255 if value > 60 else 0).getbbox()
    return glyph.crop(box) if box else None


def draw_ribbon(image, box, section):
    """The ribbon over ``box`` (its slant and strokes included), its figure before the slant."""
    left, top, right, bottom = box
    width, height = (right - left) * SCALE, (bottom - top) * SCALE
    colour = RIBBONS[section]
    layer = Image.new("RGBA", (width, height), (*colour, 0))
    draw = ImageDraw.Draw(layer)
    slant = SLANT * SCALE
    end = width - (STROKES[-1][0] + STROKES[-1][1]) * SCALE
    draw.polygon(((0, 0), (end, 0), (end - slant, height), (0, height)), fill=(*colour, 255))
    for offset, stroke in STROKES:
        x = end + offset * SCALE
        draw.polygon(((x, 0), (x + stroke * SCALE, 0), (x + stroke * SCALE - slant, height), (x - slant, height)),
                     fill=(*colour, 255))
    if section in FIGURES:
        figure, figure_w = FIGURES[section]
        figure_right = end - slant - 6 * SCALE
        figure(draw, figure_right - figure_w * SCALE, 4 * SCALE, figure_right, height, (*_tone(colour, FIGURE_TONE), 255))
    layer = layer.resize((right - left, bottom - top), Image.Resampling.LANCZOS)
    image.paste(layer, (left, top), layer)


def draw_name_band(image, box, art):
    """The ground of a game's name: a strip of its art across the box, dim enough for WHITE."""
    left, top, right, bottom = box
    strip = ImageOps.fit(art.convert("RGB"), (right - left, bottom - top), method=Image.Resampling.LANCZOS,
                         centering=STRIP_CENTRING)
    by_light = sorted(strip.get_flattened_data(), key=lambda pixel: contrast_ratio(WHITE, pixel))
    bright = by_light[int(len(by_light) * BRIGHT_SHARE)]
    dim = next((share for share in DIMS if contrast_ratio(WHITE, tuple(round(part * (1 - share)) for part in bright))
                >= NAME_CONTRAST), DIMS[-1])
    image.paste(Image.blend(strip, Image.new("RGB", strip.size), dim), (left, top))
