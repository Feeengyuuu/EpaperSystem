"""A shop's product shot as the page shows it: the product alone, or the whole picture without margins.

Most shots stand on white, and many products are white too, so colour alone cannot tell them apart.
The silhouette comes first: ground is the *very* white that reaches the picture's edge through gaps
wider than a few pixels, which a lit white body (always a little grey) does not have. Only then is
the outline cleaned, where JPEG noise flickers beside a dark edge. White enclosed by the product (the
opening of a headband) goes too when it is as flat as paper.
"""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter

# How far from the ground's colour a pixel may be and still be ground, and the lightest a ground is.
WHITE, PAPER = 4, 244
# A shot stands on a ground when this share of its edge is (nearly) the ground's colour.
EDGE_SHARE, EDGE_TOLERANCE = 0.75, 12
# Room added round the shot, so the ground runs round a product the frame cuts off.
ROOM = 8
# An enclosed gap is ground between these sizes (px; share of the product) when this share of it is flat.
GAP_LEAST, GAP_MOST, GAP_FLAT = 40, 0.3, 0.7
FRINGE = 6
# A loose bit under this many pixels is noise, not part of the product.
SPECK = 24
# On a dark page a product's darks are raised to this, so it stands off the page without an outline.
NIGHT_FLOOR = 54


def _rank(values, size, kind, outside=0):
    room = size // 2 + 1
    padded = np.pad(values.astype(np.uint8), room, constant_values=outside)
    return np.asarray(Image.fromarray(padded).filter(kind(size)))[room:-room, room:-room]


def _grow(mask, by):
    return _rank(mask * np.uint8(255), 2 * by + 1, ImageFilter.MaxFilter) > 127


def _shrink(mask, by, outside=0):
    return _rank(mask * np.uint8(255), 2 * by + 1, ImageFilter.MinFilter, outside) > 127


def _labels(mask):
    """Each pixel of ``mask`` numbered by the connected area it lies in, -1 off it."""
    none = mask.size
    labels = np.where(mask, np.arange(none).reshape(mask.shape), none)
    before = None
    while before is None or not np.array_equal(before, labels):
        before = labels
        for _axis in range(2):
            # The lowest number of each unbroken run along a line, given to the whole run.
            run = labels.T
            inside = run < none
            starts = inside.copy()
            starts[:, 1:] &= ~inside[:, :-1]
            first = np.flatnonzero(starts)
            if len(first):
                lowest = np.minimum.reduceat(run.ravel(), first)
                run = np.where(inside, lowest[np.maximum(np.cumsum(starts) - 1, 0)].reshape(run.shape), none)
            labels = run
    return np.where(labels < none, labels, -1)


def _ground(pixels):
    edge = np.concatenate([pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]])
    return np.median(edge, axis=0), edge


def cut_product(picture):
    """The product alone (RGBA, cropped to it), or None when it does not stand on a white ground."""
    pixels = np.asarray(picture.convert("RGB"), dtype=np.float32)
    ground, edge = _ground(pixels)
    if ground.min() < PAPER or (np.abs(edge - ground).max(axis=1) <= EDGE_TOLERANCE).mean() < EDGE_SHARE:
        return None
    framed = np.empty((pixels.shape[0] + 2 * ROOM, pixels.shape[1] + 2 * ROOM, 3), dtype=np.float32)
    framed[:] = ground
    framed[ROOM:-ROOM, ROOM:-ROOM] = pixels
    distance = np.abs(framed - ground).max(axis=2)

    near = distance <= WHITE
    areas = _labels(_shrink(near, 2, 255))
    out = _grow(areas == areas[0, 0], 2) & near
    seeds = _labels(_shrink(near & ~out, 2))
    body = np.count_nonzero(~out)
    names, sizes = np.unique(seeds[seeds >= 0], return_counts=True)
    for name in names[np.argsort(-sizes)][:8]:
        seed = seeds == name
        gap = _grow(seed, 2) & near
        if GAP_LEAST < np.count_nonzero(gap) < body * GAP_MOST and (distance[seed] <= 1).mean() > GAP_FLAT:
            out |= gap

    peak = _rank(distance, 11, ImageFilter.MaxFilter).astype(np.float32)
    noise = (_rank(distance, 3, ImageFilter.MinFilter) <= 2) & (distance <= np.clip(peak * 0.3, WHITE, 60))
    for _step in range(FRINGE):
        out |= _grow(out, 1) & noise
    solid = ~out
    # Specks the noise left go; a thin strap or cable, being connected, stays.
    parts, sizes = np.unique(_labels(solid), return_counts=True)
    solid = np.isin(_labels(solid), parts[(parts >= 0) & (sizes >= SPECK)])
    if not solid.any():
        return None
    # The outline fades by how much of the product's own tone each of its pixels has, the ground taken out.
    rim = solid & _grow(~solid, 1)
    tone = np.maximum(_rank(distance, 5, ImageFilter.MaxFilter) * 0.85, 6)
    alpha = np.where(rim, np.clip(distance / tone, 0.2, 1), solid)[..., None]
    colour = np.clip((framed - ground * (1 - alpha)) / np.maximum(alpha, 0.08), 0, 255)
    cut = Image.fromarray(np.dstack([colour, alpha * 255]).astype(np.uint8), "RGBA")
    return cut.crop(cut.getchannel("A").getbbox())


def without_margins(picture):
    """``picture`` without the white margins a square copy gave it (a game's cover, a scene)."""
    pixels = np.asarray(picture.convert("RGB"), dtype=np.int16)
    drawn = np.abs(pixels - 255).max(axis=2) > EDGE_TOLERANCE
    rows, columns = np.flatnonzero(drawn.mean(axis=1) > 0.3), np.flatnonzero(drawn.mean(axis=0) > 0.3)
    if not len(rows) or not len(columns):
        return picture.convert("RGB")
    return picture.convert("RGB").crop((int(columns[0]), int(rows[0]), int(columns[-1]) + 1, int(rows[-1]) + 1))


def raised_darks(art):
    """A dark product with its darks raised to NIGHT_FLOOR; a light one as it is."""
    pixels = np.asarray(art, dtype=np.float32).copy()
    shown = pixels[..., 3] > 200
    if not shown.any():
        return art
    lift = NIGHT_FLOOR - float(np.percentile(pixels[..., :3].mean(axis=2)[shown], 25))
    if lift <= 0:
        return art
    pixels[..., :3] = lift + pixels[..., :3] * (255 - lift) / 255
    return Image.fromarray(pixels.astype(np.uint8), "RGBA")
