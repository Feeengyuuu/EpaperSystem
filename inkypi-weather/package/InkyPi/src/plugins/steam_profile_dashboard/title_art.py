"""A game's title logo set on its library hero art, as Steam's own library shows a game.

Steam publishes the two apart and says nothing here about where the title goes, so the part of the
hero to show and the title's place on it are chosen together: as much of the subject as possible in
view and as little of it as possible under the title. The art fills the picture to its edges and the
title stands on it without a plate or an outline; where the two are too alike in lightness, the
whole picture is dimmed (or lightened, under a dark title) until the title reads.
Local arithmetic only: no model, no network.
"""

from PIL import Image, ImageChops, ImageFilter, ImageStat

# The title's share of the picture's area, and its most of the width and of the height.
TITLE_AREA, TITLE_WIDTH, TITLE_HEIGHT = 0.17, 0.52, 0.60
MARGIN = 0.045
# A title over the subject costs this many times what the same detail out of view does; the title
# counts as this many pixels larger all round, so it keeps clear of a figure's edge too.
COVERED_COST, CLEARANCE = 4.0, 5
# An edge counts no more than this (0-1): a figure's outline weighs more than one bright spark.
EDGE_MOST = 0.35
# Where a title would hide the subject it may be smaller; each step down costs this much of the score.
SMALLER, SMALLER_COST = (1.0, 0.8, 0.65), 0.15
# A title's pixel reads when the art behind it is this much lighter or darker (0-255) or differs this
# much in red or green (never blue alone: yellow on white), or when the title has this much contrast
# of its own right there (an outline, a plate). The title reads when this share of it does.
LEGIBLE_STEP, LEGIBLE_COLOUR, LEGIBLE_OWN, LEGIBLE_SHARE = 58, 110, 90, 0.75
# The art keeps at least this much of itself: it is never dimmed to a black field.
DIMMED = (0.85, 0.7, 0.58)
LIGHTENED = (0.2, 0.35, 0.5)
_MAP_WIDTH = 160


def trimmed(logo):
    """``logo`` (RGBA) without its clear margins, or None when it is not a cut-out title."""
    alpha = logo.getchannel("A")
    box = alpha.point(lambda value: 255 if value >= 24 else 0).getbbox()
    if box is None or alpha.getextrema()[0] > 24:
        return None
    return logo.crop(box)


def _sized(logo, size, share=1.0):
    scale = share * min((size[0] * size[1] * TITLE_AREA / (logo.width * logo.height)) ** 0.5,
                size[0] * TITLE_WIDTH / logo.width, size[1] * TITLE_HEIGHT / logo.height)
    wanted = max(1, round(logo.width * scale)), max(1, round(logo.height * scale))
    # Averaged with its alpha, so an edge does not darken.
    return logo.convert("RGBa").resize(wanted, Image.Resampling.LANCZOS).convert("RGBA")


def _detail_sums(hero, scale):
    """A summed table of the hero's edge detail, one cell per map pixel; its width and height."""
    small = hero.convert("L").resize((max(8, round(hero.width * scale)), max(8, round(hero.height * scale))),
                                     Image.Resampling.LANCZOS)
    edges = small.filter(ImageFilter.GaussianBlur(0.8)).filter(ImageFilter.FIND_EDGES)
    width, height = edges.size
    # The filter leaves the picture's own border as a false edge.
    border = Image.new("L", edges.size)
    border.paste(edges.crop((1, 1, width - 1, height - 1)), (1, 1))
    pixels = border.tobytes()
    table = [[0.0] * (width + 1)]
    for y in range(height):
        row, total, above = [0.0], 0.0, table[-1]
        for x in range(width):
            total += min(EDGE_MOST, pixels[y * width + x] / 255) ** 2
            row.append(above[x + 1] + total)
        table.append(row)
    return table, width, height


def _within(table, left, top, right, bottom):
    return table[bottom][right] - table[top][right] - table[bottom][left] + table[top][left]


def _places(size, title):
    """The title's candidate corners, Steam's usual ones (left, then the middle and right) first."""
    margin = round(size[0] * MARGIN)
    across = (margin, (size[0] - title[0]) // 2, size[0] - title[0] - margin)
    down = (size[1] - title[1] - margin, (size[1] - title[1]) // 2, margin)
    return [(max(0, x), max(0, y), 0.05 * column + 0.02 * row)
            for column, x in enumerate(across) for row, y in enumerate(down)]


def _arrange(hero, size, titles):
    """(the hero's box to show, the title's corner, which of ``titles`` (sizes, the largest first)) that
    keep the most of the subject in sight."""
    scale = max(size[0] / hero.width, size[1] / hero.height)
    view = min(hero.width, size[0] / scale), min(hero.height, size[1] / scale)
    small = _MAP_WIDTH / hero.width
    table, width, height = _detail_sums(hero, small)
    whole = _within(table, 0, 0, width, height) or 1.0
    span = min(width, round(view[0] * small)), min(height, round(view[1] * small))
    cell = scale / small
    best = None
    steps = 16 if width > span[0] else 0
    for step in range(steps + 1):
        left, top = (width - span[0]) * step / max(1, steps), (height - span[1]) / 2
        seen = _within(table, int(left), int(top), int(left) + span[0], int(top) + span[1])
        for index, title in enumerate(titles):
            for x, y, aside in _places(size, title):
                box = [max(0, int(left + (x - CLEARANCE) / cell)), max(0, int(top + (y - CLEARANCE) / cell)),
                       min(width, round(left + (x + title[0] + CLEARANCE) / cell)),
                       min(height, round(top + (y + title[1] + CLEARANCE) / cell))]
                covered = _within(table, *box) if box[2] > box[0] and box[3] > box[1] else 0.0
                score = (seen - COVERED_COST * covered) / whole - aside - SMALLER_COST * index
                if best is None or score > best[0] + 1e-9:
                    best = score, step, (x, y), index
    _score, step, corner, index = best
    left, top = (hero.width - view[0]) * step / max(1, steps), (hero.height - view[1]) / 2
    return (left, top, left + view[0], top + view[1]), corner, index


def _legible(art, logo, corner):
    """The share of the title that stands clear of the art behind it, or of its own outline or plate."""
    def over(image, least):
        return image.point(lambda value: 255 if value >= least else 0)

    solid = over(logo.getchannel("A"), 160)
    count = solid.histogram()[255]
    if not count:
        return 1.0
    behind = art.crop((*corner, corner[0] + logo.width, corner[1] + logo.height))
    light = logo.convert("L")
    red, green, _blue = ImageChops.difference(logo.convert("RGB"), behind).split()
    reads = ImageChops.lighter(over(ImageChops.difference(light, behind.convert("L")), LEGIBLE_STEP),
                               over(ImageChops.lighter(red, green), LEGIBLE_COLOUR))
    most = Image.composite(light, Image.new("L", light.size, 0), solid).filter(ImageFilter.MaxFilter(5))
    least = Image.composite(light, Image.new("L", light.size, 255), solid).filter(ImageFilter.MinFilter(5))
    reads = ImageChops.lighter(reads, over(ImageChops.subtract(most, least), LEGIBLE_OWN))
    return ImageChops.multiply(reads, solid).histogram()[255] / count


def _toned(art, logo, corner):
    """``art`` as it is where the title reads, else dimmed or lightened just enough."""
    if _legible(art, logo, corner) >= LEGIBLE_SHARE:
        return art
    mask = logo.getchannel("A").point(lambda value: 255 if value >= 160 else 0)
    light = ImageStat.Stat(logo.convert("L"), mask=mask).mean[0]
    black, white = Image.new("RGB", art.size), Image.new("RGB", art.size, (255, 255, 255))
    choices = [Image.blend(black, art, strength) for strength in DIMMED]
    if light < 96:
        choices = [Image.blend(art, white, strength) for strength in LIGHTENED] + choices
    shares = []
    for choice in choices:
        shares.append(_legible(choice, logo, corner))
        if shares[-1] >= LEGIBLE_SHARE:
            return choice
    return choices[max(range(len(choices)), key=shares.__getitem__)]


def title_art(hero, logo, size):
    """``size`` of the hero's art, filled to its edges, with the title set where it hides least, and
    the same picture without the title."""
    titles = [_sized(logo, size, share) for share in SMALLER]
    box, corner, index = _arrange(hero, size, [title.size for title in titles])
    logo = titles[index]
    art = hero.convert("RGB").resize(size, Image.Resampling.LANCZOS, box=box)
    bare = _toned(art, logo, corner)
    art = bare.copy()
    art.paste(logo, corner, logo)
    return art, bare
