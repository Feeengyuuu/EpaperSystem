"""The picture behind each question of 世界赔率榜: its own, over the whole of its box to the edges.

A photo covers the box. A subject on a plain backdrop (a studio portrait) is shown down to the
shoulders and its backdrop runs on to the sides; a mark on one flat colour is shown whole on a tint of
that colour; the people a question chooses between stand side by side. A question without a picture has
its subject's icon on its subject's tint. Every picture is evenly pale (dark at night) so that small type
reads on it: its shade is pressed harder than its hues, which keeps it a picture.
"""

from __future__ import annotations

from PIL import Image, ImageChops, ImageOps, ImageStat

from utils.ledger_page import draw_line_icon


# How much of a picture's shade and hue is left at most, and the shade it may have on average.
SHADE, HUE = {False: 0.24, True: 0.24}, {False: 0.46, True: 0.4}
MEAN_SHADE = {False: 0.11, True: 0.08}
# A flat ground's colour as a tint of the paper.
TINT = {False: 0.15, True: 0.14}
# A box this many times wider than a picture is not simply covered with it.
WIDER = 1.25
FOCUS = 0.32
# A subject on a plain backdrop: its picture's width in box heights, the head room cut, and how far
# across its middle stands. A backdrop is plain when the pixels down its sides differ this little.
REACH, HEAD_ROOM, PLACE = 1.7, 0.04, 0.7
PLAIN_STEP = 5.0
# A mark: the share of a picture's edge that is one colour, within this distance, and its size in a box.
FLAT_SHARE, FLAT_TOLERANCE = 0.8, 36
# A round seal touches the edge, but leaves the corners clear.
SEAL_SHARE, CORNER = 0.5, 3
MARK_HEIGHT, MARK_WIDTH, MARK_PLACE = 0.88, 0.46, 0.84
# A small mark is drawn stronger than a photo; in the lead's box it is large, with a table over it.
MARK_SHADE, LARGE_MARK_SHADE, SMALL_BOX = {False: 0.38, True: 0.22}, {False: 0.24, True: 0.15}, 120
PROBE = 64
# Less than this between a colour's channels is a grey.
GREY = 24


def on_white(picture):
    """``picture`` as RGB, its transparent parts white."""
    if "A" not in picture.getbands():
        return picture.convert("RGB")
    ground = Image.new("RGBA", picture.size, (255, 255, 255, 255))
    ground.alpha_composite(picture.convert("RGBA"))
    return ground.convert("RGB")


def flat_ground(picture):
    """The one colour ``picture`` (RGB) stands on, as a logo does; None for a photo."""
    probe = picture.resize((PROBE, PROBE), Image.Resampling.BOX)
    pixels, last = probe.load(), PROBE - 1
    edge = [pixels[at] for step in range(PROBE) for at in ((step, 0), (step, last), (0, step), (last, step))]
    ground = tuple(sorted(channel)[len(channel) // 2] for channel in zip(*edge))

    def near(colour):
        return max(abs(a - b) for a, b in zip(colour, ground)) <= FLAT_TOLERANCE

    share = sum(map(near, edge)) / len(edge)
    clear = all(near(pixels[at]) for at in ((x, y) for x in (CORNER, last - CORNER) for y in (CORNER, last - CORNER)))
    return ground if share >= FLAT_SHARE or (share >= SEAL_SHARE and clear) else None


def backdrop(pictures, size, accent, night):
    """``pictures`` (one, or the people a question chooses between) as the ground of a box of ``size``."""
    pictures = [on_white(picture) for picture in pictures]
    if len(pictures) > 1:
        return _pale(_abreast(pictures, size), night)
    ground = flat_ground(pictures[0])
    if ground is not None:
        return _mark(pictures[0], ground, size, accent, night)
    return _pale(_filled(pictures[0], size), night)


def subject_ground(icon, size, accent, night):
    """The ground of a question without a picture: its subject's icon, large, on its subject's tint."""
    width, height = size
    art = Image.new("RGB", size, _tint(accent, night))
    side = round(min(height * 0.8, width * MARK_WIDTH))
    draw_line_icon(art, icon, width * PLACE - side / 2, height / 2, side, _tint(accent, night, 2.2))
    return art


def _filled(picture, size):
    width, height = size
    aspect = picture.width / picture.height
    if width / height > WIDER * aspect:
        tall = height * max(1.0, min(REACH, REACH / aspect))
        art = picture.resize((max(3, round(tall * aspect)), round(tall)), Image.Resampling.LANCZOS)
        top = min(art.height - height, round(art.height * HEAD_ROOM))
        art = art.crop((0, top, art.width, top + height))
        if max(_roughness(art, 1), _roughness(art, art.width - 2)) <= PLAIN_STEP:
            return _run_on(art, size)
    return ImageOps.fit(picture, size, Image.Resampling.LANCZOS, centering=(0.5, FOCUS))


def _roughness(art, x):
    column = art.crop((x, 0, x + 1, art.height)).convert("L").tobytes()
    return sum(abs(a - b) for a, b in zip(column, column[1:])) / max(1, len(column) - 1)


def _run_on(art, size):
    """``art`` (as tall as the box) with the colours of its sides carried on to the box's edges."""
    width, height = size
    left = min(width - art.width, round(width * PLACE - art.width / 2))
    ground = Image.new("RGB", size)
    for x, start, end in ((1, 0, left), (art.width - 2, left + art.width, width)):
        if end > start:
            ground.paste(art.crop((x, 0, x + 1, height)).resize((end - start, height)), (start, 0))
    ground.paste(art, (left, 0))
    return ground


def _abreast(pictures, size):
    """``pictures`` in equal shares of the box, cut below the heads."""
    width, height = size
    ground = Image.new("RGB", size)
    for index, picture in enumerate(pictures):
        left, right = (round(width * step / len(pictures)) for step in (index, index + 1))
        ground.paste(ImageOps.fit(picture, (right - left, height), Image.Resampling.LANCZOS,
                                  centering=(0.5, 2 * HEAD_ROOM)), (left, 0))
    return ground


def _mark(picture, ground, size, accent, night):
    """What stands on ``picture``'s one flat colour, whole, on a tint of that colour (of the mark's own,
    else of ``accent``, where the ground is grey)."""
    width, height = size
    red, green, blue = ImageChops.difference(picture, Image.new("RGB", picture.size, ground)).split()
    distance = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    mask = distance.point(lambda value: max(0, min(255, (value - 12) * 6)))
    box = mask.point(lambda value: 255 if value > 128 else 0).getbbox()
    if box is None:
        return Image.new("RGB", size, _tint(ground if _coloured(ground) else accent, night))
    room = (round(width * MARK_WIDTH), round(height * MARK_HEIGHT))
    art, mask = (ImageOps.contain(part.crop(box), room, Image.Resampling.LANCZOS) for part in (picture, mask))
    own = tuple(round(value) for value in ImageStat.Stat(art, mask).mean)
    page = Image.new("RGB", size, _tint(next((colour for colour in (ground, own) if _coloured(colour)), accent), night))
    at = (min(width - art.width - 4, round(width * MARK_PLACE - art.width / 2)), (height - art.height) // 2)
    page.paste(_pressed(art, (MARK_SHADE if height < SMALL_BOX else LARGE_MARK_SHADE)[night], night), at, mask)
    return page


def _coloured(colour):
    return max(colour) - min(colour) >= GREY


def _tint(colour, night, strength=1.0):
    """``colour``'s hue at its fullest, as a tint of the paper."""
    low, high = min(colour[:3]), max(colour[:3])
    full = [255 * (value - low) / max(1, high - low) for value in colour[:3]]
    paper, share = (0 if night else 255), min(1.0, TINT[night] * strength)
    return tuple(round(paper + (value - paper) * share) for value in full)


def _pale(art, night):
    """A photo pressed towards the paper, a dark one by day (a light one at night) further."""
    grey = ImageOps.autocontrast(art.convert("L"), cutoff=1)
    mean = ImageStat.Stat(grey).mean[0] / 255
    return _pressed(art, min(SHADE[night], MEAN_SHADE[night] / max(0.05, mean if night else 1 - mean)), night, stretch=True)


def _pressed(art, shade, night, stretch=False):
    luma, blue, red = art.convert("YCbCr").split()
    if stretch:
        luma = ImageOps.autocontrast(luma, cutoff=1)
    luma = luma.point(lambda value: round(value * shade if night else 255 - (255 - value) * shade))
    hue = HUE[night] * min(1.4, 0.5 + 0.5 * shade / SHADE[night])
    blue, red = (band.point(lambda value: round(128 + (value - 128) * hue)) for band in (blue, red))
    return Image.merge("YCbCr", (luma, blue, red)).convert("RGB")
