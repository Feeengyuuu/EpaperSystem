"""The 整点新闻 page: a lead band, every other story in two columns of rows, and a line of markets.

The plugin prepares plain data (lead, the columns' blocks, quotes, meta); this module only draws it.
The page is made to carry as much news as it can hold: each story is one row with its hour, its
subject, its whole headline and its one-sentence fact, and the outlet's logo beside a world story.
A column's stories stand in blocks of one subject (news_blocks). A block is filled, edge to edge, by
the photo of its first story: clear at the right, where the lines end, and pale under the type.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from utils.fonts import load_font
from utils.ledger_page import draw_line_icon

from . import news_art

WIDTH, HEIGHT = 800, 480
MARGIN = 10
RULE_Y = 34
# The header's wordmark box: left, top, (width, height).
WORDMARK_BOX = (MARGIN, 3, (132, 29))
LEAD_BOX = (RULE_Y + 1, 112)
# The lead's own picture fills the band's right end.
LEAD_PHOTO_LEFT = 560
LEAD_TITLE_SIZES = (29, 28, 26, 24, 22, 20)
LEAD_FACT_SIZE, LEAD_FACT_LINE = 13, 17
SECTION_HEIGHT = 19
MARKET_TOP = 456
# The two columns' edges; their text stands MARGIN in from them.
COLUMNS = ((0, 400), (401, WIDTH))
# The hour and the subject stand in this much of a row's left.
TIME_WIDTH = 40
# With few stories a row is no taller than this, and takes a second line of fact from this height on.
ROW_MAX, TALL_ROW = 58, 45
TITLE_SIZES, TITLE_WEIGHT = (15, 14, 13), 600
FACT_SIZES, FACT_WEIGHT = (12, 11), 400
LOGO_HEIGHT, LOGO_WIDTH = 12, 62
# Wordmarks too fine to read at a row's height are written out.
WRITTEN_OUTLETS = frozenset({"chinanews", "nyt", "al_jazeera", "rthk"})
# The stories' face (open, even strokes that read easily small on the panel).
STORY_FACE = Path(__file__).resolve().parents[2] / "static" / "fonts" / "NotoSansSC-VF.ttf"
# A block's photo: how much of it shows in the clear and under the type, how soft the change between
# them is, how much taller than its block it is laid, where its middle stands across the block, and
# which part of its spare height is kept (faces stand high).
PHOTO_CLEAR = 0.92
PHOTO_UNDER_TYPE = {"day": 0.21, "night": 0.27}
PHOTO_SOFTNESS = 4
PHOTO_TALL, PHOTO_CENTRE, PHOTO_CROP = 1.12, 0.865, 0.3
# Subject colours, as palette roles.
TAG_ACCENTS = {"冲突": "red", "外交": "red", "时政": "red", "两岸": "red", "灾害": "amber", "经济": "amber", "产业": "amber",
               "金融": "amber", "能源": "amber", "社会": "green", "公卫": "green", "环境": "green", "科技": "blue",
               "航空": "blue", "体育": "violet", "文化": "violet", "司法": "teal"}
SECTIONS = {"国内": ("red", "building-bank"), "国际": ("blue", "world")}
# Each board is coloured the way its own market quotes it: mainland boards show gains red and losses
# green, US boards gains green and losses red.
GAINS_IN_RED = {"a_share": True, "us_stock": False}
WEEKDAYS = "一二三四五六日"
# Marks kept off the start, and off the end, of a wrapped line.
CLOSING_MARKS = "，。、；：！？）】》」』”’…,.;:!?)%℃"
OPENING_MARKS = "（《“‘「『【("
_WORDS = re.compile(r"[A-Za-z0-9.+%℃]+|.", re.S)


class NewsPage:
    def __init__(self, plugin, image, palette, font_family):
        self.p = plugin
        self.img = image
        self.d = ImageDraw.Draw(image)
        self.c = palette
        self.family = font_family
        self.night = sum(tuple(palette["background"])[:3]) < 200

    # -- text ---------------------------------------------------------------
    def font(self, size, weight=500):
        return _story_font(int(size), int(weight)) or \
            self.p._font(self.family, int(size), "bold" if weight >= 600 else "normal")

    def width(self, text, size, weight=500):
        return self.p._tw(self.d, str(text), self.font(size, weight))

    def text(self, x, middle, text, size, weight=500, fill=None, align="l"):
        """``text`` on the line whose middle is ``middle``; returns its width."""
        self.d.text((x, middle), str(text), font=self.font(size, weight), fill=fill or self.c["ink"], anchor=align + "m")
        return self.width(text, size, weight)

    def clip(self, text, size, max_width, weight=500):
        return self.clip_with(text, self.font(size, weight), max_width)

    def clip_with(self, text, font, max_width):
        text = str(text or "")
        if self.p._tw(self.d, text, font) <= max_width:
            return text
        while text and self.p._tw(self.d, text + "…", font) > max_width:
            text = text[:-1]
        return text.rstrip(OPENING_MARKS + "，、：； ") + "…" if text else ""

    def fit_size(self, text, sizes, max_width, weight=500):
        return next((size for size in sizes if self.width(text, size, weight) <= max_width), sizes[-1])

    def wrap(self, text, size, max_width, max_lines, weight=FACT_WEIGHT, indent=0):
        """Lines of ``text``, the first ``indent`` px in. Numbers and Latin words stay whole, no line
        opens on a closing mark or ends on an opening one; what is left over is cut with an ellipsis."""
        lines, line, room = [], "", max_width - indent
        for part in _WORDS.findall(" ".join(str(text or "").split())):
            if line and self.width(line + part, size, weight) > room:
                carry = ""
                if len(line) > 1 and (part in CLOSING_MARKS or line[-1] in OPENING_MARKS):
                    line, carry = line[:-1], line[-1]
                lines.append(line)
                line, room = carry + part, max_width
            else:
                line += part
        if line:
            lines.append(line)
        if len(lines) > max_lines:
            room = max_width - (indent if max_lines == 1 else 0)
            lines = lines[:max_lines - 1] + [self.clip("".join(lines[max_lines - 1:]), size, room, weight)]
        return lines

    def accent(self, role):
        return self.c[role] if role else self.c["ink"]

    # -- page ---------------------------------------------------------------
    def render(self, *, title, lead, columns, quotes, meta):
        self.header(title, meta)
        self.lead(lead)
        for (left, right), (label, blocks) in zip(COLUMNS, columns):
            self.column(left, right, label, blocks, meta.get("section_notes", {}).get(label) or "")
        self.d.line((COLUMNS[0][1], LEAD_BOX[1], COLUMNS[0][1], MARKET_TOP), fill=self.c["ink"], width=1)
        self.markets(quotes)

    def header(self, title, meta):
        c, middle = self.c, RULE_Y / 2
        x, y, size = WORDMARK_BOX
        box = self.p._draw_title_wordmark(self.img, x, y, size, c["ink"])
        left = box[2] if box else MARGIN + self.text(MARGIN, middle, title, 22, 800)
        right = WIDTH - MARGIN
        right -= self.text(right, middle, meta.get("detail") or "", 13, 500, align="r") + 10
        right -= self.text(right, middle, meta.get("date_text") or "", 16, 700, align="r") + 12
        warning = meta.get("warning")
        self.text(left + 12, middle + 1, self.clip(warning or meta.get("note") or "", 13, right - left - 12), 13, 500,
                  c["red"] if warning else c["ink"])
        self.d.line((0, RULE_Y, WIDTH, RULE_Y), fill=c["ink"], width=2)

    def lead(self, lead):
        c = self.c
        top, bottom = LEAD_BOX
        self.d.line((0, bottom, WIDTH, bottom), fill=c["ink"], width=1)
        if not lead:
            self.text(MARGIN, (top + bottom) / 2, "新闻源暂无更新", 20, 700)
            return
        room = WIDTH - 2 * MARGIN
        if lead.get("photo") is not None:
            room = LEAD_PHOTO_LEFT - 2 * MARGIN
            size = (WIDTH - LEAD_PHOTO_LEFT, bottom - top)
            self.img.paste(ImageOps.fit(lead["photo"].convert("RGB"), size, Image.Resampling.LANCZOS,
                                        centering=(0.5, 0.28)), (LEAD_PHOTO_LEFT, top))
        font, size = self.headline_font(lead["title"], room)
        title = self.clip_with(lead["title"], font, room)
        self.d.text((MARGIN, top + 21), title, font=font, fill=c["ink"], anchor="lm")
        # The dek opens with the story's kicker (头条, its subject, its outlet and hour) and runs on under it.
        middle = top + 47
        x = MARGIN + self.text(MARGIN, middle, " · ".join(part for part in ("头条", lead.get("tag")) if part), 13, 700,
                               c["red"]) + 8
        outlet = self.outlet(lead, x, middle, 13)
        x += outlet + 6 if outlet else 0
        if lead.get("time"):
            x += self.text(x, middle, lead["time"], 13, 700) + 10
        for index, line in enumerate(self.wrap(lead.get("why"), LEAD_FACT_SIZE, room, 2, FACT_WEIGHT, x - MARGIN)):
            self.text(MARGIN if index else x, middle + index * (LEAD_FACT_LINE + 1), line, LEAD_FACT_SIZE, FACT_WEIGHT)

    def headline_font(self, title, max_width, sizes=LEAD_TITLE_SIZES):
        """(font, size) for the lead's headline: the serif banner face at the largest of ``sizes`` that
        fits when it sets every character, else the stories' face at its heaviest."""
        serif = self.p._headline_font(sizes[0])
        if serif is None or not serif.covers(title):
            size = self.fit_size(title, sizes, max_width, 800)
            return self.font(size, 800), size
        for size in sizes:
            font = self.p._headline_font(size)
            if self.p._tw(self.d, title, font) <= max_width:
                break
        return font, size

    def outlet(self, story, x, middle, height=LOGO_HEIGHT, draw=True):
        """The story's outlet at ``x``, its logo or (WRITTEN_OUTLETS) its name; returns its width."""
        key = story.get("source_logo")
        logo = None
        if key and key not in WRITTEN_OUTLETS:
            logo = news_art.source_logo(key, height, self.night, self.c["ink"], self.c["background"])
            if logo is not None and logo.width > LOGO_WIDTH:
                logo = news_art.source_logo(key, max(5, round(height * LOGO_WIDTH / logo.width)), self.night,
                                            self.c["ink"], self.c["background"])
        if logo is None:
            name = story.get("source_name") or ""
            if draw and name:
                self.text(x, middle, name, 11, 500)
            return self.width(name, 11, 500) if name else 0
        if draw:
            self.img.paste(logo, (round(x), round(middle - logo.height / 2)), logo)
        return logo.width

    # -- columns ------------------------------------------------------------
    def column(self, left, right, label, blocks, note):
        role, icon = SECTIONS.get(label, (None, "news"))
        top = LEAD_BOX[1]
        middle, x = top + SECTION_HEIGHT / 2 + 0.5, left + MARGIN
        draw_line_icon(self.img, icon, x, middle, 15, self.accent(role))
        x += 20
        x += self.text(x, middle, label, 13, 800, self.accent(role)) + 6
        count = sum(len(block) for block in blocks)
        self.text(x, middle, f"{count} 条" if count else "暂无更新", 11, 500)
        logo = news_art.source_logo("chinanews", 15, self.night, self.c["ink"], self.c["background"]) \
            if note == "chinanews" else None
        if logo is not None:
            self.img.paste(logo, (right - MARGIN - logo.width, round(middle - logo.height / 2)), logo)
        elif note:
            self.text(right - MARGIN, middle, "中新网" if note == "chinanews" else note, 11, 500, align="r")
        top += SECTION_HEIGHT
        self.d.line((left, top, right, top), fill=self.c["ink"], width=1)
        if not count:
            return
        height = min(ROW_MAX, (MARKET_TOP - top) / count)
        y = top
        for number, block in enumerate(blocks):
            foot = y + height * len(block)
            rows = [self.plan_row(story, left + MARGIN, right - MARGIN, height, named=note != "chinanews") for story in block]
            if block[0].get("photo") is not None:
                self.block_photo(block[0]["photo"], (left, round(y), right, round(foot)),
                                 [(row["reach"], y + index * height, y + (index + 1) * height)
                                  for index, row in enumerate(rows)])
            if number:
                self.d.line((left, round(y), right, round(y)), fill=self.c["ink"], width=1)
            for index, (story, row) in enumerate(zip(block, rows)):
                line = round(y + index * height)
                if index:
                    self.d.line((left, line, right, line), fill=self.c["rule"], width=1)
                self.row(story, row, left + MARGIN, y + index * height, height)
            y = foot

    def plan_row(self, story, left, right, height, named):
        """How a story is set in its row: sizes, its lines, and how far right its type reaches."""
        x = left + TIME_WIDTH
        room = right - x
        outlet = self.outlet(story, 0, 0, draw=False) + 8 if named else 0
        size = self.fit_size(story["title"], TITLE_SIZES, room - outlet, TITLE_WEIGHT)
        title = self.clip(story["title"], size, room - outlet, TITLE_WEIGHT)
        lines = 2 if height >= TALL_ROW else 1
        fact_size = next((step for step in FACT_SIZES
                          if len(self.wrap(story.get("why"), step, room, 9)) <= lines), FACT_SIZES[-1])
        fact = self.wrap(story.get("why"), fact_size, room, lines)
        reach = max([self.width(title, size, TITLE_WEIGHT) + outlet]
                    + [self.width(line, fact_size, FACT_WEIGHT) for line in fact])
        return {"title": title, "size": size, "fact": fact, "fact_size": fact_size, "named": named, "reach": x + reach}

    def row(self, story, row, left, top, height):
        block = 17 + 15 * max(1, len(row["fact"]))
        first = top + (height - block) / 2 + 9
        second = first + 15.5
        tag = story.get("tag") or ""
        if story.get("time"):
            self.text(left, first, story["time"], 12, 700)
        self.text(left, second if story.get("time") else first, tag, 12, 700, self.accent(TAG_ACCENTS.get(tag)))
        x = left + TIME_WIDTH
        end = x + self.text(x, first, row["title"], row["size"], TITLE_WEIGHT)
        if row["named"]:
            self.outlet(story, end + 8, first)
        for index, line in enumerate(row["fact"]):
            self.text(x, second + index * 15, line, row["fact_size"], FACT_WEIGHT)

    def block_photo(self, photo, box, rows):
        """``photo`` filling ``box`` to its edges, pale under each of ``rows`` (reach, top, bottom)."""
        left, top, right, bottom = box
        size = (right - left, bottom - top)
        mask = Image.new("L", size, round(255 * PHOTO_CLEAR))
        pale = ImageDraw.Draw(mask)
        for reach, row_top, row_bottom in rows:
            pale.rectangle((-PHOTO_SOFTNESS * 4, row_top - top - 3, reach - left + 8, row_bottom - top + 3),
                           fill=round(255 * PHOTO_UNDER_TYPE["night" if self.night else "day"]))
        self.img.paste(block_picture(photo, size), (left, top), mask.filter(ImageFilter.GaussianBlur(PHOTO_SOFTNESS)))

    # -- markets ------------------------------------------------------------
    def markets(self, quotes):
        rows = [(key, row) for key in GAINS_IN_RED for row in quotes.get(key) or []]
        self.d.line((0, MARKET_TOP, WIDTH, MARKET_TOP), fill=self.c["ink"], width=1)
        middle = (MARKET_TOP + HEIGHT) / 2 + 1
        if not rows:
            self.text(MARGIN, middle, "行情暂不可用", 12, 500)
            return
        cells = []
        for key, row in rows:
            price, change = _number(row.get("price")), _number(row.get("change_pct"))
            cells.append((str(row.get("label") or ""), "--" if price is None else f"{price:,.0f}",
                          "--" if change is None else f"{change:+.2f}%", self.change_colour(change, GAINS_IN_RED[key])))
        # Each index takes the room its own words need; what is left over goes round evenly.
        widths = [self.width(label, 12, 700) + self.width(price, 12) + self.width(change, 12, 700) + 12
                  for label, price, change, _colour in cells]
        spare = (WIDTH - 2 * MARGIN - sum(widths)) / len(cells)
        x = MARGIN
        for index, ((label, price, change, colour), width) in enumerate(zip(cells, widths)):
            if index:
                line = round(x - spare / 2)
                self.d.line((line, MARKET_TOP + 5, line, HEIGHT - 4), fill=self.c["rule"], width=1)
            after = x + self.text(x, middle, label, 12, 700) + 6
            after += self.text(after, middle, price, 12) + 6
            self.text(after, middle, change, 12, 700, colour)
            x += width + spare

    def change_colour(self, change, gains_in_red=True):
        if not change:
            return self.c["ink"]
        return self.c["red" if (change > 0) == gains_in_red else "green"]


def block_picture(photo, size):
    """``photo`` as a block's ground: a little taller than it, its middle standing where the lines end.
    What it does not reach at the left, under the type, is its own mirror image, softened."""
    width, height = size
    scale = height * PHOTO_TALL / photo.height
    art = photo.convert("RGB").resize((max(1, round(photo.width * scale)), max(height, round(height * PHOTO_TALL))),
                                      Image.Resampling.LANCZOS)
    top = round((art.height - height) * PHOTO_CROP)
    art = art.crop((0, top, art.width, top + height))
    # A narrow picture ends at the block's edge; a wide one keeps its middle in the clear.
    x = max(round(width * PHOTO_CENTRE - art.width / 2), width - art.width)
    ground = Image.new("RGB", size)
    ground.paste(art, (x, 0))
    mirror, mirrored = ImageOps.mirror(art).filter(ImageFilter.GaussianBlur(3)), True
    while x > 0:
        x -= art.width
        ground.paste(mirror if mirrored else art, (x, 0))
        mirrored = not mirrored
    return ground


def date_text(moment):
    return f"{moment.month}月{moment.day}日 周{WEEKDAYS[moment.weekday()]}"


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


@lru_cache(maxsize=24)
def _story_font(size, weight):
    """Noto Sans SC at ``size`` and ``weight`` (its variable axis), or None without the file."""
    try:
        face = load_font(str(STORY_FACE), size)
        axes = face.get_variation_axes()
        face.set_variation_by_axes([weight if axis.get("name") == b"Weight" else axis["default"] for axis in axes])
        return face
    except (OSError, ValueError, AttributeError):
        return None
