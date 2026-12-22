"""The drawing surface 资金雷达, 世界赔率榜 and 万象速览 share: a page set like a ledger.

Pure white or black paper, thin neutral rules instead of card frames, a line icon and a coloured
rule over each section, figures in Inter and words in Public Sans beside the Chinese UI face. Small
type is ink; colour is on icons, lines, dots and the direction of a change.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from PIL import Image

from utils.app_utils import get_base_ui_font
from utils.flat_icons import draw_icon
from utils.page_canvas import PageCanvas
from utils.space_typography import space_font


ICONS = Path(__file__).resolve().parent / "assets" / "line_icons"
DEFAULT_FAMILY = "Microsoft YaHei"
# One hue a kind of figure, the same on all three pages; the night steps are lighter.
DAY = {
    "paper": (255, 255, 255), "ink": (14, 18, 24), "muted": (70, 78, 88), "rule": (190, 190, 190),
    "past": (140, 146, 152), "track": (240, 240, 240), "up": (6, 140, 84), "down": (206, 36, 52),
    "teal": (10, 128, 148), "orange": (240, 130, 0), "blue": (37, 84, 199), "red": (196, 62, 28),
    "gold": (196, 146, 0), "violet": (108, 62, 190), "badge_ink": (255, 255, 255),
}
NIGHT = {
    "paper": (0, 0, 0), "ink": (240, 243, 240), "muted": (196, 204, 210), "rule": (84, 84, 84),
    "past": (130, 140, 148), "track": (38, 42, 46), "up": (84, 214, 140), "down": (255, 104, 112),
    "teal": (64, 196, 214), "orange": (255, 156, 40), "blue": (118, 160, 255), "red": (255, 122, 84),
    "gold": (242, 192, 40), "violet": (178, 142, 255), "badge_ink": (14, 23, 31),
}
# Weights: figures, words, and quiet words.
FIGURE, BOLD, PLAIN = "figure", "bold", "plain"
_ROLES = {FIGURE: "inter", BOLD: "public_semibold", PLAIN: "public"}
_RUNS = re.compile(r"[\u2e80-\uffff]+|[^\u2e80-\uffff]+")
_CJK = re.compile(r"[\u2e80-\uffff]")


def is_night(settings):
    theme = (settings or {}).get("_inkypi_theme") or {}
    return theme.get("mode", (settings or {}).get("themeMode")) == "night"


@lru_cache(maxsize=48)
def _icon_mask(name, size):
    path = ICONS / f"{name}.png"
    if not path.is_file():
        return None
    with Image.open(path) as source:
        mask = source.convert("RGBA").getchannel("A").resize((size, size), Image.Resampling.LANCZOS)
    # The thin strokes scale down pale; lift them back to a solid line.
    return mask.point(lambda value: min(255, int(value * 1.35)))


def draw_line_icon(image, name, x, y, size, colour):
    """A line icon on ``image`` from ``x``, its middle on ``y``; returns the room it takes."""
    mask = _icon_mask(name, size)
    if mask is not None:
        image.paste(Image.new("RGB", mask.size, tuple(colour[:3])), (round(x), round(y - size / 2)), mask)
    return size


class LedgerCanvas(PageCanvas):
    """A PageCanvas whose text is placed by the middle of its capitals, whatever scripts it mixes."""

    def __init__(self, night, *, family=None, palette=None):
        super().__init__({**(NIGHT if night else DAY), **(palette or {})}, family=family or DEFAULT_FAMILY)
        self.night = bool(night)

    def _face(self, part, size, weight):
        if self.family != DEFAULT_FAMILY:
            return self.font(size, weight != PLAIN)
        if _CJK.search(part):
            return get_base_ui_font(size, bold=weight != PLAIN)
        return space_font(_ROLES[weight], size)

    def _parts(self, text, size, weight):
        return [(part, self._face(part, size, weight)) for part in _RUNS.findall(str(text))]

    def measure(self, text, size, weight=BOLD):
        return sum(self.draw.textlength(part, font=font) for part, font in self._parts(text, size, weight))

    def shorten(self, text, size, width, weight=BOLD):
        """``text`` cut with an ellipsis to ``width``, never inside a trailing space or dash."""
        text = " ".join(str(text).split())
        if self.measure(text, size, weight) <= width:
            return text
        while text and self.measure(text + "…", size, weight) > width:
            text = text[:-1]
        return text.rstrip(" ,，.·-:") + "…"

    def write(self, x, y, text, size=13, weight=BOLD, color="ink", align="left", width=None):
        """``text`` with its capitals centred on ``y``; returns the width it took."""
        text = str(text) if width is None else self.shorten(text, size, width, weight)
        parts = self._parts(text, size, weight)
        advance = sum(self.draw.textlength(part, font=font) for part, font in parts)
        x -= advance if align == "right" else advance / 2 if align == "middle" else 0
        baseline = round(y + size * 0.36)
        for part, font in parts:
            self.draw.text((x, baseline), part, font=font, fill=self.color(color), anchor="ls")
            x += self.draw.textlength(part, font=font)
        return advance

    def number(self, x, y, text, size, width, color="ink", align="left"):
        """A figure kept whole: its type steps down until it fits ``width``."""
        while size > 8 and self.measure(text, size, FIGURE) > width:
            size -= 1
        return self.write(x, y, text, size, FIGURE, color, align)

    def lines(self, text, size, width, count, weight=BOLD):
        """English or Chinese ``text`` broken into at most ``count`` lines, the last one shortened."""
        tokens = re.findall(r"\s*[\u2e80-\uffff]|\s*[^\s\u2e80-\uffff]+", " ".join(str(text).split()))
        out, current = [], ""
        for index, token in enumerate(tokens):
            joined = current + token if current else token.lstrip()
            closing = token.strip()[:1] in "，。、；：！？）」』】》”’"
            if not current or closing or self.measure(joined, size, weight) <= width:
                current = joined
                continue
            if len(out) == count - 1:
                return [*out, self.shorten(current + "".join(tokens[index:]), size, width, weight)]
            out.append(current)
            current = token.lstrip()
        return [*out, self.shorten(current, size, width, weight)] if current else out

    def icon(self, name, x, y, size, color="ink"):
        """A line icon from ``x``, its middle on ``y``; returns the room it takes."""
        return draw_line_icon(self.image, name, x, y, size, self.color(color))

    def put(self, art, x, y, align="left"):
        """A picture or logo, its middle on ``y``; returns its width (0 without one)."""
        if art is None:
            return 0
        x -= art.width if align == "right" else art.width / 2 if align == "middle" else 0
        self.image.paste(art, (round(x), round(y - art.height / 2)), art if art.mode == "RGBA" else None)
        return art.width

    def across(self, left, right, y, color="rule", width=1):
        self.draw.line((left, y, right, y), fill=self.color(color), width=width)

    def down(self, x, top, bottom, color="rule"):
        self.draw.line((x, top, x, bottom), fill=self.color(color), width=1)

    def dashes(self, left, right, y, color="past"):
        for x in range(int(left), int(right), 6):
            self.draw.line((x, y, min(right, x + 3), y), fill=self.color(color), width=1)

    def change(self, x, y, change, figure, size=13, align="left", figure_color=None):
        """A change: an arrow and its figure in its direction's colour (a flat bar in grey), or the figure
        in ``figure_color``."""
        tone = "muted" if change is None or abs(change) < 1e-9 else "up" if change > 0 else "down"
        arrow = round(size * 0.72)
        width = arrow + 4 + self.measure(figure, size, FIGURE)
        if align == "right":
            x -= width
        kind = "flat" if tone == "muted" else tone
        draw_icon(self.draw, kind, (x, y - arrow / 2), arrow, self.color(tone), self.color("paper"))
        self.write(x + arrow + 4, y, figure, size, FIGURE, figure_color or tone)
        return width

    def section(self, left, right, y, icon, title, color, *, note="", size=14):
        """A block's heading: its line icon and a rule in its colour, its name in ink."""
        self.icon(icon, left, y, size + 4, color)
        end = left + size + 10
        end += self.write(end, y, title, size)
        if note:
            self.write(right, y, note, 11, PLAIN, "muted", "right", width=right - end - 8)
        self.across(left, right, y + round(size * 0.5) + 7, color, 2)
        return end

    def line(self, box, values, color, *, width=2, dot=3, low=None, high=None):
        """``values`` as a line across ``box`` with a dot at the last; returns its points, or []."""
        left, top, right, bottom = box
        if len(values) < 2:
            return []
        low = min(values) if low is None else low
        high = max(values) if high is None else high
        if high - low < 1e-9:
            low, high = low - 1, high + 1
        points = [(left + (right - left) * index / (len(values) - 1),
                   bottom - (bottom - top) * (value - low) / (high - low)) for index, value in enumerate(values)]
        self.draw.line(points, fill=self.color(color), width=width, joint="curve")
        if dot:
            x, y = points[-1]
            self.draw.ellipse((x - dot, y - dot, x + dot, y + dot), fill=self.color(color))
        return points

    def ring(self, x, y, color="ink", radius=3):
        self.draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=self.color("paper"),
                          outline=self.color(color), width=2)
