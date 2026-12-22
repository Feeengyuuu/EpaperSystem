"""The lit stage behind the featured offer: light falling from above on a floor that mirrors the product."""

from __future__ import annotations

from functools import lru_cache

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

# The product stands with its middle here, on a floor this high, this far in from the floor's back edge.
CENTRE, FLOOR, STEP = 86, 22, 8
# (left, width) of each beam where it meets the floor; it leans to the right going up, as the header's stripes do.
BEAMS = ((-10, 26), (60, 60), (150, 22), (196, 10))
MIRRORED, MIRROR_STRENGTH = 0.5, 0.34
# Wall far from the light and in it, floor likewise, the beams' colour and strength. On white the
# lit wall is the deeper one: a white product stands off it.
NIGHT = ((7, 20, 38), (28, 104, 176), (12, 40, 72), (60, 146, 220), (120, 190, 255), 46)
DAY = ((232, 243, 254), (146, 190, 232), (206, 226, 245), (240, 248, 255), (255, 255, 255), 84)


def _blend(size, far, lit, share):
    y, x = np.mgrid[0:size[1], 0:size[0]].astype(np.float32)
    amount = share(x, y)[..., None]
    return Image.fromarray((np.array(far) * (1 - amount) + np.array(lit) * amount).astype(np.uint8), "RGB")


@lru_cache(maxsize=2)
def _ground(width, height, night):
    wall, lit_wall, floor, lit_floor, beam, strength = NIGHT if night else DAY
    line = height - FLOOR
    ground = _blend((width, height), wall, lit_wall,
                    lambda x, y: np.exp(-(((x - CENTRE) / 150) ** 2 + ((y - 50) / 72) ** 2)))
    light = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(light)
    for left, wide in BEAMS:
        draw.polygon(((left + 46, 0), (left + 46 + wide // 2, 0), (left + wide - 18, line), (left - 18, line)), fill=strength)
    ground.paste(beam, (0, 0), light.filter(ImageFilter.GaussianBlur(2)))
    ground.paste(_blend((width, FLOOR), floor, lit_floor, lambda x, y: np.exp(-((x - CENTRE) / 110) ** 2)), (0, line))
    return ground


def draw_stage(image, top, bottom, night):
    """The stage across ``image`` from ``top`` to ``bottom``; returns where a product's foot stands."""
    image.paste(_ground(image.width, bottom - top, bool(night)), (0, top))
    return bottom - FLOOR + STEP


def stand(image, art, box):
    """``art`` (RGBA) as large as ``box`` allows, its foot on the box's bottom, mirrored in the floor."""
    left, top, right, foot = box
    with ImageOps.contain(art, (right - left, foot - top), Image.Resampling.LANCZOS) as tile:
        x, height = left + (right - left - tile.width) // 2, max(1, round(tile.height * MIRRORED))
        with ImageOps.flip(tile) as turned, turned.crop((0, 0, tile.width, min(height, FLOOR - STEP - 1))) as mirror:
            fade = ImageOps.flip(Image.linear_gradient("L").resize((tile.width, height))).crop((0, 0, *mirror.size))
            mirror.putalpha(ImageChops.multiply(mirror.getchannel("A"), fade.point(lambda value: round(value * MIRROR_STRENGTH))))
            image.paste(mirror, (x, foot + 1), mirror)
        image.paste(tile, (x, foot - tile.height), tile)
