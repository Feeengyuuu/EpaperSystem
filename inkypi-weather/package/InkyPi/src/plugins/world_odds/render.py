"""800 x 480 世界赔率榜 page, set like a ledger.

Left: the busiest question of the day with its outcomes' whole race since trading opened, each outcome's
odds now and against a week and a year (or month) ago; beneath it the busiest question of politics,
geopolitics, tech and culture with its month. Right: the questions whose odds moved most in a month. Each
question stands on its own picture (backdrops), which fills its box to the edges; the type on it is ink. Every
question and every outcome has its own mark beside it (marks).
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone

from PIL import Image

from plugins.base_plugin.source_book import parse_utc
from utils.ledger_page import FIGURE, PLAIN, LedgerCanvas, is_night
from utils.local_wordmark import load_source_logo, paste_local_wordmark

from . import backdrops, marks, sources, subjects


# Each subject's line icon and colour.
KINDS = {"政治": ("building-bank", "blue"), "地缘": ("world", "red"), "科技": ("cpu", "teal"), "文娱": ("star", "orange"),
         "健康": ("heart-rate-monitor", "violet"), "航天": ("rocket", "violet")}
# By day an orange deep enough for figures on a pale picture. At night the figures are white, and icons,
# lines and arrows keep to hues the panel's white, yellow, green and red inks make: a blue or a violet
# is mostly its dark blue ink, and is lost on a dark picture.
ON_PICTURES = {
    False: {"orange": (216, 92, 0)},
    True: {"ink": (255, 255, 255), "muted": (255, 255, 255), "past": (100, 104, 108), "up": (0, 255, 0), "down": (255, 0, 0),
           "blue": (190, 225, 255), "orange": (255, 190, 0), "teal": (90, 255, 150), "violet": (255, 130, 130),
           "red": (255, 80, 40)},
}
RACE = ("blue", "orange", "teal", "violet")
LEFT, LEAD_RIGHT = 12, 500
# The boxes the pictures fill: the lead's, the tiles' columns and rows, and the movers' rows.
LEAD_GROUND = (0, 54, 510, 290)
TILE_COLUMNS, TILE_ROWS = ((0, 255), (256, 510)), ((291, 384), (385, 480))
MOVERS_LEFT, MOVER_TOP = 511, 92
# The race in the header stands on its rule, clear of the words on either side.
RACE_HEIGHT, RACE_FOOT, RACE_GAP = 50, 52, 12
PLOT = (14, 146, 318, 268)
FACTS_Y = 124
TABLE_LEFT = 330
TILE_TOP, TILE_PITCH, TILE_WIDTH = 302, 88, 238
MOVERS_BOX = (520, 62, 788)
MOVER_PITCH = 76
# A question's mark, and the room it takes from the words beside it: in a tile, in a mover's row.
TILE_MARK, TILE_INDENT = (32, 32), 40
MOVER_MARK, MOVER_INDENT = (38, 46), 47
DAY = 86400
LATE = timedelta(hours=6)
# How far back each table column may look: (heading, days, the history needed).
PASTS = (("比去年", 365, 340), ("比上月", 30, 28))
WEEKDAYS = "一二三四五六日"
# A deadline's month, cut to three letters where its year has to fit beside it.
LONG_MONTH = re.compile(r"^(Jan|Feb|Aug|Sep|Oct|Nov|Dec)[a-z]+ (?=\d{1,2}, \d{4}$)")


def money_text(value):
    """5148981 -> "$5.1M", 177642 -> "$178K"."""
    value = float(value or 0)
    for unit, letter, form in ((1e9, "B", ".1f"), (1e6, "M", ".1f"), (1e3, "K", ".0f")):
        if value >= unit:
            return f"${value / unit:{form}}{letter}"
    return f"${value:.0f}"


def chance_text(chance):
    """0.455 -> "46%", 0.004 -> "<1%", 0.996 -> ">99%"."""
    if not sources.valid_chance(chance):
        return "—"
    percent = chance * 100
    if percent < 1:
        return "<1%"
    return ">99%" if percent > 99 else f"{percent:.0f}%"


def points_between(before, after):
    """The move in whole points between two chances as they are printed."""
    return round(after * 100) - round(before * 100)


def _utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc)


def _move(canvas, x, y, before, after, size=12, align="left"):
    points = points_between(before, after)
    return canvas.change(x, y, points, str(abs(points)), size, align, "ink" if canvas.night else None)


def _figure(canvas, colour):
    """A chance's colour: its line's or its subject's by day, white at night."""
    return "ink" if canvas.night else colour


def _art(images, url):
    return images.get(sources.safe_image_url(url)) if url else None


def _kind(category):
    return KINDS.get(category, ("news", "blue"))


def _backdrop(canvas, box, category, pictures):
    """A question's own pictures over the whole of ``box``, or its subject's ground without one."""
    left, top, right, bottom = box
    size = (right - left, bottom - top)
    icon, colour = _kind(category)
    accent = canvas.color(colour)
    art = backdrops.backdrop(pictures, size, accent, canvas.night) if pictures \
        else backdrops.subject_ground(icon, size, accent, canvas.night)
    canvas.image.paste(art, (left, top))


def _pictures(images, event, count):
    """What stands behind an event: the ``count`` people it chooses between, else its own picture, else
    its likeliest outcome's."""
    shown = event["outcomes"][:count]
    people = [picture for outcome in shown if (picture := _art(images, outcome.get("image"))) is not None
              and backdrops.flat_ground(backdrops.on_white(picture)) is None]
    if len(people) > 1:
        return people
    own = _art(images, event.get("image"))
    if own is None:
        own = next((picture for outcome in shown if (picture := _art(images, outcome.get("image"))) is not None), None)
    return [own] if own is not None else []


def _fitted(canvas, text, sizes, width, weight="bold"):
    """The first of ``sizes`` whose text fits ``width``, else the smallest."""
    return next((size for size in sizes if canvas.measure(text, size, weight) <= width), sizes[-1])


# --- The lead ------------------------------------------------------------------------------------------

def _lead(canvas, payload, images, now):
    event = payload.get("lead")
    if not event:
        canvas.write((LEFT + LEAD_RIGHT) / 2, 170, "Polymarket 数据暂不可用", 15, color="muted", align="middle")
        return
    outcomes = event["outcomes"][:len(RACE)]
    icon, colour = _kind(event["category"])
    _backdrop(canvas, LEAD_GROUND, event["category"], _pictures(images, event, len(RACE)))
    canvas.icon("flame", LEFT, 71, 17, "orange")
    x = LEFT + 21
    x += canvas.write(x, 71, "今日最热", 13) + 13
    canvas.icon(icon, x, 71, 16, colour)
    canvas.write(x + 20, 71, event["category"], 13)
    canvas.write(LEAD_RIGHT, 71, f"24 小时成交 {money_text(event['volume_24h'])}", 12, align="right")
    room = LEAD_RIGHT - LEFT
    size = _fitted(canvas, event["title"], (23, 21, 19, 17, 15), room)
    lines = canvas.lines(event["title"], size, room, 2)
    for y, line in zip((96,) if len(lines) == 1 else (89, 106), lines):
        canvas.write(LEFT, y, line, size)
    _facts(canvas, event, now)
    histories = payload.get("histories") or {}
    lines = [_seasoned(histories.get(outcome.get("token"))) for outcome in outcomes]
    # Yes and No mirror each other: one line tells both.
    if len(outcomes) == 2 and {outcome["name"].lower() for outcome in outcomes} == {"yes", "no"}:
        lines[1] = []
    opening = min((points[0][0] for points in lines if points), default=0)
    lines = [points if not points or points[0][0] <= opening + 30 * DAY else points[7:] for points in lines]
    if any(len(points) > 1 for points in lines):
        _race(canvas, lines)
    else:
        canvas.write((PLOT[0] + PLOT[2]) / 2, (PLOT[1] + PLOT[3]) / 2, "走势待下次更新", 13, align="middle")
    _table(canvas, outcomes, [histories.get(outcome.get("token")) or [] for outcome in outcomes], images)


def _seasoned(points):
    return points if points and len(points) > 1 else []


def _facts(canvas, event, now):
    """The money behind the question, how much it is talked about and when it settles."""
    facts = [("coins", f"累计 {money_text(event['volume'])}")] if event.get("volume") else []
    if event.get("open_interest"):
        facts.append(("wallet", f"持仓 {money_text(event['open_interest'])}"))
    if event.get("comments"):
        facts.append(("message-2", f"{event['comments']:,} 条评论"))
    try:
        left = (datetime.strptime(event.get("ends") or "", "%Y-%m-%d").date() - now.date()).days
        facts.append(("clock", f"{left} 天后揭晓" if left > 0 else "即将揭晓"))
    except ValueError:
        pass
    x = LEFT
    for icon, text in facts:
        if x + 19 + canvas.measure(text, 12) > LEAD_RIGHT:
            break
        canvas.icon(icon, x, FACTS_Y, 15)
        x += 33 + canvas.write(x + 19, FACTS_Y, text, 12)


def _race(canvas, lines):
    """Every outcome's odds since the first one opened, the leader's highest day ringed and dated."""
    left, top, right, bottom = PLOT
    start = min(points[0][0] for points in lines if points)
    end = max(points[-1][0] for points in lines if points)
    most = max(chance for points in lines for _stamp, chance in points)
    high = min(1.0, math.ceil(most * 10 + 0.4) / 10)
    step = 0.2 if high > 0.5 else 0.1

    def x_of(stamp):
        return left + (right - left) * (stamp - start) / max(1, end - start)

    def y_of(chance):
        return bottom - (bottom - top) * chance / high

    for index in range(int(high / step + 1e-6) + 1):
        y = y_of(index * step)
        canvas.across(left, right, y, "past")
        if index:
            canvas.write(left, y - 7, f"{index * step * 100:.0f}%", 10)
    for stamp, label in _dates(start, end):
        x = x_of(stamp)
        canvas.down(x, bottom, bottom + 4, "ink")
        canvas.write(x, bottom + 13, label, 11, align="middle")
    for points, colour in reversed(list(zip(lines, RACE))):
        if len(points) > 1:
            canvas.draw.line([(x_of(stamp), y_of(chance)) for stamp, chance in points], fill=canvas.color(colour), width=2,
                             joint="curve")
    leader = next((index for index, points in enumerate(lines) if points), 0)
    stamp, chance = max(lines[leader], key=lambda point: point[1])
    x, y, day = x_of(stamp), y_of(chance), _utc(stamp)
    canvas.ring(x, y, RACE[leader])
    when = f"{day.year}年{day.month}月" if end - start > 300 * DAY else f"{day.month}/{day.day}"
    label = f"最高 {chance_text(chance)} · {when}"
    room = canvas.measure(label, 11)
    x = x + 7 if x + 7 + room <= right else x - 7 - room
    canvas.write(max(x, left + 28), max(y - 9, top - 9), label, 11)


def _dates(start, end):
    """(moment, label) along the axis: quarters for a long race, months for a season's, days for a young one."""
    span, first, last = (end - start) / DAY, _utc(start), _utc(end)
    edge = 0.07 * (end - start)
    if span > 75:
        months = (1, 4, 7, 10) if span > 200 else range(1, 13)
        if span > 1100:
            months = (1,)
        found = [datetime(year, month, 1, tzinfo=timezone.utc) for year in range(first.year, last.year + 1) for month in months]
        named = [(day, f"{day.year}年1月" if day.month == 1 else f"{day.month}月") for day in found]
    else:
        step = max(1, math.ceil(span / 5))
        days = [first.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=index * step)
                for index in range(1, int(span / step) + 2)]
        named = [(day, f"{day.month}/{day.day}") for day in days]
    return [(day.timestamp(), label) for day, label in named if start + edge < day.timestamp() < end - edge]


def _past(points, days, needed):
    """An outcome's chance ``days`` before its last reading, when its history reaches back ``needed`` days."""
    if not points or points[-1][0] - points[0][0] < needed * DAY:
        return None
    return next(chance for stamp, chance in points if stamp >= points[-1][0] - days * DAY)


def _table(canvas, outcomes, histories, images):
    """Each outcome with its line's colour, its picture, its odds now and its moves."""
    heading, days, needed = next((column for column in PASTS if any(
        _past(points, column[1], column[2]) is not None for points in histories)), (None, 0, 0))
    canvas.write(462, 145, "比上周", 11, align="right")
    if heading:
        canvas.write(LEAD_RIGHT, 145, heading, 11, align="right")
    for index, (outcome, points, colour) in enumerate(zip(outcomes, histories, RACE)):
        y = 168 + index * 29
        canvas.draw.rectangle((TABLE_LEFT, y - 11, TABLE_LEFT + 2, y + 11), fill=canvas.color(colour))
        marks.outcome_mark(canvas, outcome["name"], _art(images, outcome.get("image")), TABLE_LEFT + 7, y, 24,
                           canvas.color(colour))
        x = TABLE_LEFT + 36
        canvas.write(x, y - 7, outcome["name"], 12, width=LEAD_RIGHT - x)
        canvas.write(x, y + 8, chance_text(outcome["chance"]), 14, FIGURE, _figure(canvas, colour))
        if outcome.get("week") is not None:
            _move(canvas, 462, y + 8, outcome["chance"] - outcome["week"], outcome["chance"], 12, "right")
        before = _past(points, days, needed) if heading else None
        if before is not None:
            _move(canvas, LEAD_RIGHT, y + 8, before, outcome["chance"], 12, "right")
        elif heading and points:
            canvas.write(LEAD_RIGHT, y + 8, "新", 12, align="right")


# --- Each subject's busiest ----------------------------------------------------------------------------

def _tiles(canvas, payload, images):
    histories = payload.get("histories") or {}
    for index, event in enumerate((payload.get("tiles") or [])[:4]):
        x, y = LEFT + (index % 2) * 250, TILE_TOP + (index // 2) * TILE_PITCH
        (left, right), (top, bottom) = TILE_COLUMNS[index % 2], TILE_ROWS[index // 2]
        _backdrop(canvas, (left, top, right, bottom), event["category"], _pictures(images, event, 2))
        _tile(canvas, event, histories.get(event["outcomes"][0].get("token")) or [], images, x, y)


def _tile(canvas, event, points, images, x, y):
    right = x + TILE_WIDTH
    _icon, colour = _kind(event["category"])
    marks.question_mark(canvas, event, _art(images, event.get("image")), x, y + 17, *TILE_MARK,
                        subjects.CATEGORY_TOPICS.get(event["category"], "vote"))
    for size in (14, 13, 12):
        lines = canvas.lines(event["title"], size, right - x - TILE_INDENT, 2)
        if not lines[-1].endswith("…"):
            break
    for number, line in enumerate(lines):
        canvas.write(x + TILE_INDENT, y + (17 if len(lines) == 1 else 8 + number * 18), line, size)
    shown = event["outcomes"][:2]
    names = [LONG_MONTH.sub(r"\1 ", outcome["name"]) for outcome in shown]
    size = min(_fitted(canvas, name, (12, 11, 10), 105) for name in names)
    for number, (outcome, name) in enumerate(zip(shown, names)):
        line_y = y + 48 + number * 19
        art = _art(images, outcome.get("image"))
        if art is not None and outcome.get("poster"):
            marks.poster_mark(canvas, art, x, line_y, 18)
        else:
            marks.outcome_mark(canvas, outcome["name"], art, x, line_y, 17, canvas.color(colour))
        canvas.write(x + 22, line_y, name, size, width=105)
        canvas.write(x + 162, line_y, chance_text(outcome["chance"]), 16 if number == 0 else 13, FIGURE,
                     _figure(canvas, colour) if number == 0 else "ink", "right")
        change = outcome.get("change")
        if number == 0 and change is not None and points_between(outcome["chance"] - change, outcome["chance"]):
            _move(canvas, x + 166, line_y, outcome["chance"] - change, outcome["chance"], 12)
    if len(points) > 1:
        chances = [chance for _stamp, chance in points]
        canvas.line((x + 200, y + 42, right - 5, y + 57), chances, colour)
        days = max(1, round((points[-1][0] - points[0][0]) / DAY))
        canvas.write(right, y + 68, f"{days}天 {min(chances) * 100:.0f}–{max(chances) * 100:.0f}%", 11, align="right")


# --- What a month changed ------------------------------------------------------------------------------

def _movers(canvas, payload, images):
    left, top, right = MOVERS_BOX
    canvas.section(left, right, top + 10, "trending-up", "一个月来变化最大", "violet", note="百分点", size=16)
    movers = payload.get("movers") or []
    if not movers:
        canvas.write((left + right) / 2, 250, "变化榜待下次更新", 13, PLAIN, "muted", "middle")
        return
    histories = payload.get("histories") or {}
    for index, mover in enumerate(movers):
        y, row = 97 + index * MOVER_PITCH, MOVER_TOP + index * MOVER_PITCH
        art = _art(images, mover.get("image"))
        _backdrop(canvas, (MOVERS_LEFT, row, 800, 480 if index == len(movers) - 1 == 4 else row + MOVER_PITCH - 1), mover["category"],
                  [art] if art is not None else [])
        _icon, colour = _kind(mover["category"])
        marks.question_mark(canvas, mover, art, left, row + (MOVER_PITCH - 1) / 2, *MOVER_MARK,
                            subjects.CATEGORY_TOPICS.get(mover["category"], "vote"))
        x = left + MOVER_INDENT
        for size in (13, 12, 11, 10):
            lines = canvas.lines(mover["title"], size, right - x, 2)
            if not lines[-1].endswith("…"):
                break
        for number, line in enumerate(lines):
            canvas.write(x, y + 8 + number * 17, line, size)
        line_y, before = y + 54, mover["chance"] - mover["month"]
        canvas.write(x, line_y, chance_text(before), 14)
        chances = [chance for _stamp, chance in histories.get(mover.get("token")) or []]
        canvas.line((x + 40, line_y - 10, x + 108, line_y + 10), chances, colour, dot=4, low=0, high=1)
        canvas.write(x + 120, line_y, chance_text(mover["chance"]), 20, FIGURE, _figure(canvas, colour))
        _move(canvas, right, line_y, before, mover["chance"], 15, "right")


def _reading_note(payload, now):
    """What the figures are, or since when they stand once they are hours old."""
    fetched = parse_utc((payload.get("polymarket") or {}).get("fetched_at"))
    if fetched is not None and now - fetched > LATE:
        return f"赔率更新延迟，截至 {fetched.astimezone(now.tzinfo):%m.%d %H:%M}"
    return "概率 = 预测市场的成交价"


def _header_race(canvas, left, right):
    """The world's runners racing to the fortune teller, midway between ``left`` and ``right``."""
    race = subjects.art("header", "world_odds/assets/header_race")
    if race is None:
        return
    race = subjects.contained(race, right - left - 2 * RACE_GAP, RACE_HEIGHT)
    canvas.image.paste(race, (round((left + right - race.width) / 2), RACE_FOOT - race.height), race)


def render_page(dimensions, payload, settings, now, images):
    now = sources.local_now(now)
    canvas = LedgerCanvas(is_night(settings), family=(settings or {}).get("fontFamily"),
                          palette=ON_PICTURES[is_night(settings)])
    placed = paste_local_wordmark(canvas.image, marks.ASSETS / "title_wordmark.png", (12, 4, 236, 50), align="left")
    x = placed[2] if placed else 14 + canvas.write(14, 26, "世界赔率榜", 28)
    x += 18 + canvas.put(load_source_logo(marks.ASSETS / "logos" / "polymarket.png", 18, canvas.color("ink") if canvas.night else None),
                         x + 18, 27)
    words = max(canvas.write(788, 19, f"{now:%m.%d} 周{WEEKDAYS[now.weekday()]} {now:%H:%M}", 16, FIGURE, align="right"),
                canvas.write(788, 40, _reading_note(payload, now), 11, PLAIN, "muted", "right"))
    _header_race(canvas, x, 788 - words)
    canvas.across(12, 788, 52, "ink", 2)
    _lead(canvas, payload, images, now)
    _tiles(canvas, payload, images)
    _movers(canvas, payload, images)
    result = canvas.image
    if tuple(dimensions) != (800, 480):
        result = result.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return result
