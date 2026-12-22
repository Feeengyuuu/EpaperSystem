"""Red marker marks on the month, drawn by code one pen stroke at a time: a cross over each day
gone by and a ring round today.

Modelled on photographs of wall calendars people really mark. One hand made every cross, so
they look alike and only drift a little from day to day. Its two strokes are not a pair: the
first, down to the right, is short, flat and wavy and kicks up as the pen turns back; the second,
down to the left, is the long, steep, nearly straight slash. The ring is one stroke too: from the
upper right, anticlockwise, wide and a little tilted, its end missing its start and running on. A felt tip's line keeps its width
and ends blunt; its ink is thinner where the pen moves fast, and denser where it lands, stops or
crosses ink already there. Everything random comes from the date, so a day keeps its marks on
every refresh, as ink on paper would.
"""

import math
import random
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw

# Strokes are drawn this many times larger and scaled down, for clean edges.
SUPERSAMPLE = 4
# The pen: its line as a share of the cell's shorter side, its ink where it runs thin and where
# it lies thick, and how much of a struck-off number it hides.
PEN_WIDTH = 0.106
INK_THIN = (222, 20, 30)
INK_THICK = (150, 2, 16)
PEN_OPACITY = 0.9
# Room around the cell for strokes that run out of it, as a share of the cell.
MARGIN = 0.4
# Today's ring: how many times round the pen goes, and its line against a cross's.
RING_LAPS = 1.14
RING_WEIGHT = 1.12
# How much of the round's opening out falls inside its radii: the start stays clear of the number.
RING_INSIDE = 0.25


@dataclass(frozen=True)
class Habit:
    """How the hand makes one of the two strokes. Lengths are shares of the cell (``across``,
    ``down``, the middle's ``x`` and ``y``) or of the stroke itself (``bow`` its belly, ``wave``
    its S, ``dip`` the hook it lands with, ``kick`` the turn it leaves with)."""

    across: float
    down: float
    x: float
    y: float
    bow: float
    wave: float
    dip: float
    kick: float
    weight: float


FIRST = Habit(across=0.76, down=0.66, x=0.0, y=-0.02, bow=0.028, wave=0.018, dip=0.022, kick=-0.040, weight=0.92)
SECOND = Habit(across=-0.56, down=0.98, x=0.02, y=0.0, bow=0.026, wave=0.0, dip=0.0, kick=0.0, weight=1.06)


def _near(rng, value, spread):
    """``value`` as it comes out today: usually close to the habit, now and then well off it."""
    return value + spread * max(-2.2, min(2.2, rng.gauss(0, 1)))


def _stroke(rng, habit, cell, pen):
    """One pass of the pen centred on (0, 0): its dabs as (x, y, width, ink), ink 0-1."""
    across = cell[0] * _near(rng, habit.across, 0.055)
    down = cell[1] * _near(rng, habit.down, 0.065)
    middle = cell[0] * _near(rng, habit.x, 0.025), cell[1] * _near(rng, habit.y, 0.035)
    length = math.hypot(across, down)
    normal = (-down / length, across / length)
    bow, wave = _near(rng, habit.bow, 0.02), _near(rng, habit.wave, 0.008)
    dip, kick = _near(rng, habit.dip, 0.012), _near(rng, habit.kick, 0.014)
    width = pen * _near(rng, habit.weight, 0.035)
    phases = [rng.uniform(0, math.tau) for _ in range(4)]
    steps = max(12, round(length / max(1.0, pen * 0.1)))
    dabs = []
    for index in range(steps + 1):
        t = index / steps
        aside = length * (bow * math.sin(math.pi * t) + wave * math.sin(math.tau * t)
                          + dip * max(0.0, 1 - t / 0.14) ** 2 + kick * max(0.0, (t - 0.8) / 0.2) ** 2)
        # The arm's own tremor: felt more than seen, for the stroke is made in one go.
        aside += pen * (0.05 * math.sin(math.tau * 1.4 * t + phases[0]) + 0.02 * math.sin(math.tau * 4.1 * t + phases[1]))
        speed = math.sin(math.pi * t) ** 0.6
        # The tip lifts as the stroke ends, so its last bit narrows without coming to a point.
        line = width * (1.06 - 0.1 * speed + 0.025 * math.sin(math.tau * 2.7 * t + phases[2])
                        - 0.26 * max(0.0, (t - 0.86) / 0.14))
        ink = 0.55 - 0.42 * speed + 0.07 * math.sin(math.tau * 4.3 * t + phases[3])
        dabs.append((middle[0] + across * (t - 0.5) + normal[0] * aside,
                     middle[1] + down * (t - 0.5) + normal[1] * aside, line, max(0.0, ink)))
    return dabs


def _paint(size, strokes, *, joined=False):
    """The ``strokes`` (dabs in supersampled pixels) in marker ink, as an RGBA image of ``size``;
    ``joined`` ones are lengths of a single stroke, each running on from the one before."""
    big = (size[0] * SUPERSAMPLE, size[1] * SUPERSAMPLE)
    covered, dry, thick = (Image.new("L", big, 0) for _ in range(3))
    for dabs in strokes:
        line, ink = Image.new("L", big, 0), Image.new("L", big, 0)
        draw_line, draw_ink = ImageDraw.Draw(line), ImageDraw.Draw(ink)
        for x, y, dab, density in dabs:
            around = (x - dab / 2, y - dab / 2, x + dab / 2, y + dab / 2)
            draw_line.ellipse(around, fill=255)
            draw_ink.ellipse(around, fill=round(255 * density))
        # Where this stroke runs over an earlier one (not where it is joined on) there is twice the ink.
        twice = ImageChops.multiply(dry if joined else covered, line).point(lambda value: round(value * 0.5))
        thick = ImageChops.add(ImageChops.lighter(thick, ink), twice)
        covered, dry = ImageChops.lighter(covered, line), covered
    mark = Image.composite(Image.new("RGB", size, INK_THICK), Image.new("RGB", size, INK_THIN),
                           thick.resize(size, Image.LANCZOS)).convert("RGBA")
    mark.putalpha(covered.resize(size, Image.LANCZOS).point(lambda value: round(value * PEN_OPACITY)))
    return mark


def _pen(cell):
    return max(1.6, min(cell) * PEN_WIDTH) * SUPERSAMPLE


def draw_cross(day, cell):
    """The cross that strikes off ``day`` in a ``cell`` (width, height), as an RGBA image to be
    pasted with its centre on the cell's (a little off it, where the hand happened to land)."""
    rng = random.Random(day.toordinal() * 7919)
    size = tuple(max(8, round(side * (1 + 2 * MARGIN))) for side in cell)
    # In a long or a tall cell the cross keeps a cross's shape instead of filling it.
    reach = _near(rng, 1.0, 0.045)
    box = (min(cell[0], cell[1] * 1.55) * SUPERSAMPLE * reach, min(cell[1], cell[0] * 1.05) * SUPERSAMPLE * reach)
    centre = (size[0] * SUPERSAMPLE / 2 + box[0] * _near(rng, 0, 0.03),
              size[1] * SUPERSAMPLE / 2 + box[1] * _near(rng, 0, 0.035))
    strokes = [_stroke(rng, habit, box, _pen(cell)) for habit in (FIRST, SECOND)]
    return _paint(size, [[(centre[0] + x, centre[1] + y, dab, ink) for x, y, dab, ink in dabs] for dabs in strokes])


def draw_ring(day, radii, cell):
    """The ring round ``day``, about ``radii`` (across, down) from its middle, drawn with the pen
    of a ``cell``'s crosses; an RGBA image to be pasted with its centre on the ring's."""
    rng = random.Random(day.toordinal() * 6151)
    size = tuple(max(8, round(radius * 2 * (1 + 2 * MARGIN))) for radius in radii)
    pen = _pen(cell) * RING_WEIGHT
    start, sweep = math.radians(_near(rng, 26, 8)), math.tau * _near(rng, RING_LAPS, 0.03)
    tilt = math.radians(_near(rng, 8, 3))
    egg, lean = _near(rng, 0.04, 0.01), rng.uniform(0, math.tau)
    flat = rng.uniform(0, math.tau)
    opening, tail = _near(rng, 0.13, 0.02), _near(rng, 0.20, 0.05)
    phase, density = rng.uniform(0, math.tau), rng.uniform(0, math.tau)
    steps = round(sweep * max(radii) * SUPERSAMPLE / max(1.0, pen * 0.1))
    dabs = []
    for index in range(steps + 1):
        t = index / steps
        angle = start + sweep * t
        # The round opens out as it goes and leaves on a tangent, so its ends never meet.
        reach = (1 - opening * RING_INSIDE + opening * t + egg * math.cos(2 * angle + lean)
                 + 0.022 * math.cos(3 * angle + flat) + 0.012 * math.sin(math.tau * 2.6 * t + phase)
                 + tail * max(0.0, (t - 0.9) / 0.1) ** 2)
        x, y = radii[0] * reach * math.cos(angle), -radii[1] * reach * math.sin(angle)
        speed = math.sin(math.pi * t) ** 0.4
        width = pen * (1.05 - 0.08 * speed + 0.03 * math.sin(math.tau * 3.1 * t + density)
                       - 0.3 * max(0.0, (t - 0.93) / 0.07))
        ink = max(0.0, 0.5 - 0.38 * speed + 0.06 * math.sin(math.tau * 4.7 * t + density))
        dabs.append((SUPERSAMPLE * (size[0] / 2 + x * math.cos(tilt) + y * math.sin(tilt)),
                     SUPERSAMPLE * (size[1] / 2 - x * math.sin(tilt) + y * math.cos(tilt)), width, ink))
    # In thirds, so the stroke's end darkens where it crosses its own start.
    third = len(dabs) // 3
    return _paint(size, (dabs[:third], dabs[third:-third], dabs[-third:]), joined=True)
