"""The grounds of the live overview's titles.

A section's is a ribbon of the section's own colour, slanted at its end, with the title in white on
it and, where there is room, a figure of what the section lists. A game's is a band in the colour of
its art."""

from __future__ import annotations

import colorsys

from PIL import Image, ImageChops, ImageDraw

from utils.theme_utils import contrast_ratio

WHITE, BLACK = (255, 255, 255), (0, 0, 0)
# Deep enough for white lettering by day and by night.
RIBBONS = {"played": (18, 84, 148), "movers": (4, 120, 87), "sellers": (178, 24, 56)}
# The ribbon's slant, then the two strokes that carry it on (offset and width).
SLANT, STROKES = 10, ((5, 6), (15, 3))
# The figures' share of white over the ribbon.
FIGURE_TONE = 0.3
SCALE = 4
# The least contrast of a game's name with its ground.
NAME_CONTRAST = 5.5
# How much a vivid tone outweighs a larger dull one, and the saturation below which art is grey.
VIVID, GREY = 3, 0.3
# Orange to yellow (hues in turns) turns brown when deepened: those grounds stay bright under black.
WARM, WARM_VALUE = (0.065, 0.2), 0.95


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


def art_colour(art):
    """The colour a game's art is remembered by: its most vivid large tone, with the ink that
    reads on it: white on a deepened colour, black on a bright orange or yellow."""
    small = art.convert("RGB").resize((92, 43), Image.Resampling.LANCZOS)
    weights = {}
    for pixel in small.get_flattened_data():
        hue, saturation, value = colorsys.rgb_to_hsv(*(part / 255 for part in pixel))
        bucket = weights.setdefault(int(hue * 12) % 12, [0.0, 0.0, 0.0, 0.0])
        weight = saturation ** VIVID * value + 0.0005
        for index, part in enumerate(pixel):
            bucket[index] += part * weight
        bucket[3] += weight
    red, green, blue, weight = max(weights.values(), key=lambda bucket: bucket[3])
    hue, saturation, _value = colorsys.rgb_to_hsv(red / weight / 255, green / weight / 255, blue / weight / 255)
    if saturation > GREY:
        saturation = min(0.88, max(saturation * 1.15, 0.6))
    if saturation > GREY and WARM[0] <= hue <= WARM[1]:
        return tuple(round(part * 255) for part in colorsys.hsv_to_rgb(hue, saturation, WARM_VALUE)), BLACK
    for step in range(75, 15, -3):
        colour = tuple(round(part * 255) for part in colorsys.hsv_to_rgb(hue, saturation, step / 100))
        if contrast_ratio(WHITE, colour) >= NAME_CONTRAST:
            break
    return colour, WHITE


def draw_name_band(image, box, art):
    """The ground of a game's name, beside its art and in its colour; returns the name's ink."""
    colour, ink = art_colour(art)
    image.paste(colour, box)
    return ink
