"""A picture's reflection in dark water, for the words that stand under it.

The picture is turned over at its foot, so the two meet without a step. Ripples pull its rows
sideways, tighter near the edge and wider below, and it blurs and darkens on its way down.
Local arithmetic only.
"""

import math

from PIL import Image, ImageFilter, ImageOps, ImageStat

# Blur at the water's edge and at the foot, in pixels.
BLUR = (0.5, 2.2)
# How far a ripple pulls a row at the edge and at the foot, and how many ripples there are.
SWAY, RIPPLES = (1.0, 8.0), 7.5
# The reflection is at most this strong at the edge and at the foot, and never lighter on
# average (0-255) than this there: white words stand on it.
STRENGTH = (0.66, 0.34)
LIGHT = (54, 32)


def _down(size, first, last, power=1.0):
    """A mask from ``first`` at the top to ``last`` (0-1) at the foot."""
    width, height = size
    column = Image.new("L", (1, height))
    column.putdata([round(255 * (first + (last - first) * (y / max(1, height - 1)) ** power)) for y in range(height)])
    return column.resize(size)


def _turned_over(art, height):
    """``art`` upside down, and on from there the other way up again where it is too short."""
    out, part, y = Image.new("RGB", (art.width, height)), ImageOps.flip(art), 0
    while y < height:
        out.paste(part, (0, y))
        part, y = ImageOps.flip(part), y + part.height
    return out


def _rippled(image):
    width, height = image.size
    margin = math.ceil(sum(SWAY)) + 1
    # A row pulled aside shows the picture turned back at its side, never a gap.
    wide, side = Image.new("RGB", (width + 2 * margin, height)), ImageOps.mirror(image)
    wide.paste(side, (margin - width, 0))
    wide.paste(side, (margin + width, 0))
    wide.paste(image, (margin, 0))
    out = Image.new("RGB", image.size)
    for y in range(height):
        depth = y / height
        phase = 2 * math.pi * RIPPLES * math.log1p(3 * depth) / math.log(4)
        # Still at the very edge, so the picture and its reflection meet.
        sway = min(1.0, y / 6) * (SWAY[0] + (SWAY[1] - SWAY[0]) * depth) * math.sin(phase)
        row = min(height - 1, max(0, round(y + 4 * depth * math.cos(phase))))
        left = margin + round(sway)
        out.paste(wide.crop((left, row, left + width, row + 1)), (0, y))
    return out


def reflection(art, height, page):
    """``art`` reflected below itself in ``height`` rows of water on a page of the colour ``page``."""
    image = _turned_over(art.convert("RGB"), height)
    size = image.size
    near, far = (image.filter(ImageFilter.GaussianBlur(radius)) for radius in BLUR)
    image = _rippled(Image.composite(far, near, _down(size, 0, 1, 0.8)))
    half = max(1, height // 2)
    strengths = []
    for box, most, light in zip(((0, 0, size[0], half), (0, height - half, size[0], height)), STRENGTH, LIGHT):
        mean = ImageStat.Stat(image.crop(box).convert("L")).mean[0]
        strengths.append(min(most, light / mean) if mean else most)
    return Image.composite(image, Image.new("RGB", size, page), _down(size, *strengths))
