"""One sport across the dashboard's upper left: feature on the left, same-sport fixtures on the right."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from plugins.outside_now import render, sources
from utils.local_wordmark import load_source_logo, paste_local_wordmark
from utils.page_canvas import PageCanvas

from .card_backdrops import card_backdrop_box, paint_card_backdrop, paint_list_backdrop
from .common import COLORS, LOCAL_DECOR_DIR, LOCAL_TEAM_LOGO_DIR
from .scorebug_kit import _kit_result_ink

NAMES = {**render.TAGS, "wtt": "乒乓球"}
LOGO_DIR = Path(LOCAL_TEAM_LOGO_DIR)
ARENA_ART_DIR = Path(LOCAL_DECOR_DIR) / "arena"
MARKS = {"cba": "cba", "wtt": "wtt", "bwf": "bwf", "snooker": "wst"}
WIDE_MARKS = {"wtt", "bwf"}
STATUS = {"live": "LIVE", "pending": "CURRENT", "soon": "NEXT", "next": "NEXT", "result": "RECENT"}
BACKDROPS = {"cba": "basketball", "wtt": "table_tennis", "bwf": "badminton", "snooker": "snooker"}


def _logo(canvas, path, x, y, height, night):
    art = load_source_logo(path, height, canvas.color("ink") if night else None)
    if art is None:
        return 0
    with art:
        canvas.image.paste(art, (x, round(y - art.height / 2)), art)
        return art.width


def _competition_title(canvas, key, height, fetched, night):
    """Draw the mark and attribution and return the rightmost occupied position."""
    wide = key in WIDE_MARKS
    mark = MARKS[key] + ("_white" if night and wide else "")
    # The BWF white wordmark is 21 px high. Keep the lettering at native resolution.
    mark_h = min(21 if key == "bwf" else 26, height - 17) if wide else height - 5
    mid = (height - 14) // 2 if wide else height // 2
    width = _logo(canvas, LOGO_DIR / f"{mark}.png", 13, mid, mark_h, night)
    if not width:
        width = canvas.text((13, mid), NAMES[key], min(23, height - 17), "accent", anchor="lm")

    # Keep the feed attribution separate from the competition identity.
    x = 13 if wide else 13 + width + 10
    y = height - 8 if wide else height // 2 - 7
    source_w = _logo(canvas, render.LOGOS / "tencent_sports.png", x, y, 12 if wide else 14, night)
    if not source_w:
        source_w = canvas.text((x, y), "腾讯体育", 11, anchor="lm")
    if wide:
        clock_w = canvas.text((x + source_w + 5, y), f"{fetched:%H:%M}", 10, "muted", anchor="lm")
        return x + max(width, source_w + 5 + clock_w)
    clock_w = canvas.text((x + source_w // 2, y + 15), f"{fetched:%H:%M}", 12, "muted", anchor="mm")
    return x + max(source_w, (source_w + clock_w) / 2)


def _court(draw, key, cx, cy):
    """A small court or table in the header, in the space used for the football silhouettes."""
    white = (255, 252, 228)
    left, top, right, bottom = cx - 32, cy - 16, cx + 32, cy + 16
    fill = {"wtt": (26, 88, 171), "cba": (231, 147, 57), "bwf": (15, 143, 101), "snooker": (17, 116, 80)}[key]
    draw.rectangle((left, top, right, bottom), fill=fill, outline=COLORS["border"])
    if key == "snooker":
        draw.rectangle((left + 1, top + 1, right - 1, bottom - 1), outline=(128, 72, 39), width=2)
        for x in (left + 2, cx, right - 2):
            for y in (top + 2, bottom - 2):
                draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=(10, 12, 13))
        draw.line((left + 15, top + 3, left + 15, bottom - 3), fill=white)
        draw.arc((left + 9, cy - 6, left + 21, cy + 6), 90, 270, fill=white)
        for i in range(5):
            for j in range(i + 1):
                x, y = cx + 9 + 3 * i, cy - 2 * i + 4 * j
                draw.ellipse((x - 1, y - 1, x + 1, y + 1), fill=(249, 46, 42))
        for dx, dy, color in ((-22, -3, white), (-17, 6, COLORS["amber"]), (0, 0, (34, 96, 254)),
                              (5, 0, (255, 149, 186)), (25, 0, (0, 0, 0))):
            draw.ellipse((cx + dx - 1, cy + dy - 1, cx + dx + 1, cy + dy + 1), fill=color)
        return
    draw.rectangle((left + 2, top + 2, right - 2, bottom - 2), outline=white)
    if key == "cba":
        draw.line((cx, top + 2, cx, bottom - 2), fill=white)
        draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), outline=white)
        for x, direction in ((left + 2, 1), (right - 2, -1)):
            x1, x2 = sorted((x, x + 12 * direction))
            draw.rectangle((x1, cy - 5, x2, cy + 5), fill=(202, 66, 34), outline=white)
            draw.arc((x - 18, cy - 14, x + 18, cy + 14), -90 if direction == 1 else 90,
                     90 if direction == 1 else 270, fill=white)
    else:
        draw.line((left + 2, cy, right - 2, cy), fill=white)
        if key == "bwf":
            draw.rectangle((left + 6, top + 5, right - 6, bottom - 5), outline=white)
            draw.rectangle((cx - 9, top + 2, cx + 9, bottom - 2), fill=fill, outline=white)
            for y in (top + 5, bottom - 5):
                draw.line((left + 2, y, right - 2, y), fill=white)
        draw.line((cx, top - 1, cx, bottom + 1), fill=(10, 26, 44), width=3)
        draw.line((cx, top - 1, cx, bottom + 1), fill=white)
        if key == "wtt":
            draw.ellipse((cx + 12, cy - 10, cx + 16, cy - 6), fill=(255, 193, 32))


def _header(plugin, canvas, match, height, now, fetched, night):
    key = match["competition"]
    width = canvas.image.width
    mid = height // 2
    title_end = _competition_title(canvas, key, height, fetched.astimezone(now.tzinfo), night)
    date_start = width - 88
    if width >= 450:
        date = f"{now.month}/{now.day} 周{render.WEEKDAYS[now.weekday()]}"
        date_start = width - 101 - canvas.text((width - 101, mid), date, 13, anchor="rm")
    # Centre the sport between the actual painted labels, including on panels without a date.
    left, right = round(title_end) + 8, round(date_start) - 8
    middle = (left + right) // 2
    box = (max(left, middle - 256), 2, min(right, middle + 256), height - 2)
    if right - left >= 65 and height >= 33:
        if not paste_local_wordmark(canvas.image, ARENA_ART_DIR / f"{key}.png", box) and height >= 36:
            _court(canvas.draw, key, middle, mid)
    plugin._draw_status_pill(canvas.draw, width - 88, mid - 12, STATUS[match["bucket"]], match["bucket"] == "live")
    canvas.rule((12, height, width - 14, height), "ink")


def _ink(match, side):
    home, away = match.get("home_score"), match.get("away_score")
    if match["bucket"] not in ("live", "result") or home is None or away is None or home == away:
        return "ink"
    return "up" if (home > away) == (side == "home") else "down"


def _fit(canvas, text, size, room, minimum=10):
    while size > minimum and canvas.width(text, size) > room:
        size -= 1
    return size


def _match_clock(match, now):
    start = sources.parse_time(match["start"]).astimezone(now.tzinfo)
    if match["bucket"] == "live":
        return render.match_state(match, now)
    return render.clock_label(start, now)


def _quarters(detail, match, room):
    # A cached box score might lag a live result. Show only a matching breakdown.
    quarters = detail.get("quarters")
    if (not isinstance(quarters, list) or len(quarters) != 2
            or not all(isinstance(row, list) and 1 <= len(row) <= 8
                       and all(isinstance(n, int) and 0 <= n <= 99 for n in row) for row in quarters)
            or len(quarters[0]) != len(quarters[1]) or len(quarters[0]) * 42 > room
            or [sum(row) for row in quarters] != [match.get("home_score"), match.get("away_score")]):
        return None
    return quarters


def _feature_score(canvas, match, now, center, y, room, compact):
    home, away = match.get("home_score"), match.get("away_score")
    if match["bucket"] in ("soon", "next", "pending"):
        start = sources.parse_time(match["start"]).astimezone(now.tzinfo)
        label = f"{start:%H:%M}"
        size = _fit(canvas, label, 19 if compact else 25, room)
        canvas.text((center, y), label, size, anchor="mm")
    elif home is None or away is None:
        canvas.text((center, y), "VS", 20, anchor="mm")
    else:
        size = min(_fit(canvas, str(score), 24 if compact else 34, room // 2 - 8) for score in (home, away))
        canvas.text((center - 7, y), str(home), size, _ink(match, "home"), anchor="rm")
        canvas.text((center + 7, y), str(away), size, _ink(match, "away"), anchor="lm")
        canvas.rule((center - 4, y, center + 4, y), "ink", width=3)


def _quarter_strip(canvas, quarters, left, right, y):
    count = len(quarters[0])
    for index, (home, away) in enumerate(zip(*quarters)):
        x = round(left + (index + 0.5) * (right - left) / count)
        label = f"Q{index + 1}" if index < 4 else f"OT{index - 3}"
        text = f"{label} {home}-{away}"
        size = _fit(canvas, text, 11, (right - left) // count - 3, minimum=8)
        canvas.text((x, y), text, size, anchor="mm")


def _faceoff(canvas, box, match, model, images, now):
    x1, y1, x2, y2 = box
    detail = model["details"].get(match.get("id")) or {}
    live = match["bucket"] == "live"
    scheduled = match["bucket"] in ("soon", "next", "pending")
    compact = y2 - y1 < 120
    left, right = x1 + 15, x2 - 7
    width = right - left
    center = (left + right) // 2
    title_y = y1 + (13 if compact else 16)
    state = _match_clock(match, now)
    if match["bucket"] == "pending":
        state = "待确认"
    elif scheduled:
        state = state.rsplit(" ", 1)[0] if " " in state else "今天"
    clock_room = width * 3 // 5
    clock_w = canvas.text((right, title_y), state, _fit(canvas, state, 11 if compact else 12, clock_room),
                          "down" if live else "ink", width=clock_room, anchor="rm")
    title = match.get("desc") or NAMES[match["competition"]]
    title_w = width - clock_w - 6
    canvas.text((left, title_y), title, _fit(canvas, title, 13, title_w), width=title_w, anchor="lm")

    quarters = None if scheduled or compact else _quarters(detail, match, width)
    meeting = detail.get("meetings") if scheduled and not compact else None
    if quarters:
        _quarter_strip(canvas, quarters, left, right, y2 - 21)
    elif meeting:
        canvas.text((center, y2 - 21), f"近{sum(meeting)}次交锋   {meeting[0]} - {meeting[1]}",
                    11, anchor="mm", width=width)

    # Logos, flags or portraits face one another across the score. Each name and
    # its own form or scoring leader sit directly underneath that side's picture.
    top = title_y + 10
    bottom = y2 - (34 if quarters or meeting else (y2 - y1) // 5)
    has_notes = (match.get("home_last") or match.get("away_last") or detail.get("scorers")
                 or detail.get("form") or detail.get("ranks")
                 or any(name in model.get("heads", {}) for name in sources.head_requests([match])))
    notes_h = 18 if has_notes and bottom - top >= 64 else 0
    name_y = bottom - notes_h - 10
    art_h = name_y - 12 - top
    art_y = top + art_h // 2
    side_w = round(width * 0.41)
    # Reserve enough of the centre for a clock or two three-digit basketball scores.
    art_room = width - side_w - (80 if match["competition"] == "cba" else 66)
    art_size = min(64 if width > 350 or art_h > 80 else 49, art_h - 2, side_w * 2 // 3, art_room)
    sides = []
    for side, cx in (("home", left + side_w // 2), ("away", right - side_w // 2)):
        arts, portraits = render.side_art(match, side, model, images, canvas.color("rule"),
                                          size=art_size, max_width=art_room)
        art_w = render.place_art(canvas, arts, cx, art_y, centered=True)
        sides.append((side, cx, art_w, portraits))
    score_room = width - side_w - max(item[2] for item in sides) - 8
    _feature_score(canvas, match, now, center, art_y, score_room, compact)
    room = width // 2 - 4
    for side, cx, _, portraits in sides:
        # A long doubles pairing can use the space below the score up to the centre line.
        size = _fit(canvas, match[side], 14 if compact else 16, room, minimum=9)
        half = min(room, canvas.width(match[side], size)) / 2
        name_x = max(cx, left + half) if side == "home" else min(cx, right - half)
        canvas.text((name_x, name_y), match[side], size, width=room, anchor="mm")
        if notes_h:
            notes = render.side_notes(match, side, model, images, portraits, canvas.color("rule"))
            if notes:
                x = left if side == "home" else right
                render.draw_notes(canvas, notes, x, name_y + 18, room, right=side == "away", center=name_x)


@dataclass(frozen=True)
class Section:
    title: str
    rows: list
    top: int
    header_h: int
    row_h: int


@dataclass(frozen=True)
class PanelLayout:
    main: dict
    header: int
    top: int
    bottom: int
    split: int
    sections: tuple[Section, ...]


def panel_layout(dimensions, matches):
    """Follow the football column: next fixtures above recent results. Give
    every populated section a row before allocating extra space in order."""
    width, height = dimensions
    header = max(33, min(48, height // 5 + 7))
    top, bottom = header + (9 if height >= 190 else 6), height - 9
    split = max(226, width // 2)
    main, *others = matches
    if width < 440 or not others:
        return PanelLayout(main, header, top, bottom, split, ())

    current = [row for row in others if row["bucket"] in ("live", "pending")]
    upcoming = [row for row in others if row["bucket"] in ("soon", "next")]
    recent = [row for row in others if row["bucket"] == "result"]
    groups = []
    if current:
        title = "CURRENT" if any(row["bucket"] == "pending" for row in current) else "LIVE"
        groups.append((title, current))
    if upcoming or not current:
        groups.append(("UPCOMING", upcoming))
    if recent or not current:
        groups.append(("RECENT", recent))

    # At 556 x 208 this is the existing two 33px fixtures plus one result.
    # A missing schedule gets a short message and gives its rows to the other section.
    room = bottom - top + 1
    header_h = min(20, max(13, room // len(groups) - 25))
    empty_h = 17
    populated = sum(bool(rows) for _, rows in groups)
    fixed = len(groups) * (header_h + 1) + (len(groups) - populated) * empty_h
    available = room - fixed - (len(groups) - 1) * 2
    slots = min(len(others), sources.MATCH_ROWS, max(populated, available // 27))
    counts = [0] * len(groups)
    for _ in range(slots):
        # Fill one row per section, then repeat in display order.
        index = min((i for i, (_, rows) in enumerate(groups) if counts[i] < len(rows)), key=counts.__getitem__)
        counts[index] += 1
    row_h = min(40, available // slots)
    gap = (room - fixed - slots * row_h) // max(1, len(groups) - 1)
    sections = []
    y = top
    for (title, rows), count in zip(groups, counts):
        sections.append(Section(title, rows[:count], y, header_h, row_h))
        y += header_h + 1 + (count * row_h if count else empty_h) + gap
    return PanelLayout(main, header, top, bottom, split, tuple(sections))


def _lineup(canvas, match, left, right, y, model, images, height, portrait_box, *, time_label=None):
    center = (left + right) // 2
    home, away = match.get("home_score"), match.get("away_score")
    if match["bucket"] in ("live", "result") and home is not None and away is not None:
        size = min(16, height - 2)
        half = 5 + max(canvas.width(str(value), size) for value in (home, away))
        canvas.text((center - 4, y), str(home), size, _ink(match, "home"), anchor="rm")
        canvas.text((center + 4, y), str(away), size, _ink(match, "away"), anchor="lm")
        canvas.rule((center - 2, y, center + 2, y), "ink", width=2)
    else:
        label = time_label or "VS"
        half = 2 + canvas.text((center, y), label, 10, "muted", anchor="mm") / 2
    top, bottom = portrait_box
    margins = []
    for side, edge, direction in (("home", left, 1), ("away", right, -1)):
        inner = center - direction * (half + 2)
        room = abs(inner - edge)
        # Photos use both lines of the row. Keep the score on its original
        # centre even if only one side has pictures or a pair needs more room.
        available = int(room - canvas.width(match[side], 9) - 3)
        size = min(28, bottom - top - 3, available)
        arts = render.side_portraits(match, side, model, images, size, available) if size >= 12 else []
        portraits = bool(arts)
        if portraits:
            if direction < 0:
                arts.reverse()  # The right edge is drawn first, but names read left to right.
        else:
            size = min(19, height - 2, int(room - canvas.width(match[side], 10) - 3))
            if size >= 12 and match.get(side + "_badge") in images:
                arts, _ = render.side_art(match, side, {}, images, canvas.color("rule"), size=size)
        middle = (top + bottom) // 2 if portraits else y
        used = render.place_art(canvas, arts, edge, middle, right=direction < 0) + 3 if arts else 0
        margins.append(edge + direction * used if portraits else edge)
        room -= used
        size = _fit(canvas, match[side], 12, room, minimum=9)
        canvas.text((inner, y), match[side], size, width=room, anchor="rm" if direction > 0 else "lm")
    return margins


def _scoring_leaders(canvas, match, model, images, left, right, middle, caption):
    """A CBA result can keep the date and round between the two scoring leaders."""
    scorers = (model.get("details", {}).get(match.get("id")) or {}).get("scorers") or {}
    if not scorers:
        return False
    leaders = [scorers.get(side) or {} for side in ("home", "away")]
    photos = [images.get(player.get("icon")) for player in leaders]
    if any(photo is None for photo in photos):
        return False
    labels = [f"{player['name']} {player['points']}分" for player in leaders]
    # A long name must never run into the stage or truncate the score.
    room = (right - left - canvas.width(caption, 8, bold=False)) // 2
    side = 13
    size = min(_fit(canvas, label, 9, room - side - 6, minimum=8) for label in labels)
    if max(canvas.width(label, size) for label in labels) + side + 6 > room:
        return False
    for i, (edge, direction) in enumerate(((left, 1), (right, -1))):
        with render.portrait(photos[i], side) as picture:
            render.place_art(canvas, [picture], edge, middle, right=direction < 0)
        canvas.text((edge + direction * (side + 2), middle), labels[i], size, anchor="lm" if i == 0 else "rm")
    return True


def _fixture(canvas, match, box, model, images, now):
    left, top, right, bottom = box
    height = bottom - top + 1
    status = match["bucket"]
    start = sources.parse_time(match["start"]).astimezone(now.tzinfo)
    when = f"{start:%H:%M}"
    if status == "live":
        when = render.match_state(match, now)
    elif status == "pending":
        when = "待确认"
    color = {"live": "down", "result": "up"}.get(status, "accent")
    canvas.draw.rounded_rectangle(box, radius=4, fill=COLORS["panel"], outline=COLORS["border"])
    canvas.draw.rectangle((left + 1, top + 2, left + 5, bottom - 2), fill=canvas.color(color))
    left, right = left + 9, right - 7
    if height < 25:
        _lineup(canvas, match, left, right, (top + bottom) // 2, model, images, height, (top, bottom), time_label=when)
        return
    meta_h = 12 if height >= 32 else 10
    meta_size = meta_h - 2
    stage = match.get("desc") or ""
    if status == "result":
        caption = f"{start:%m/%d %H:%M}   {stage}"
        if match["competition"] == "cba" and height >= 30:
            placed = _scoring_leaders(canvas, match, model, images, left, right, bottom - 7, caption)
            if placed:
                meta_h, meta_size = 14, 8
    y = top + (height - meta_h) // 2 + (0 if status == "result" else meta_h - 1)
    left, right = _lineup(canvas, match, left, right, y, model, images, height - meta_h, (top, bottom))
    if status == "result":
        # Like the original result card, the score comes first and the date sits below it.
        canvas.text(((left + right) // 2, bottom - meta_h // 2), caption, meta_size, "muted",
                    width=right - left, anchor="mm", bold=False)
    else:
        line = top + meta_h // 2 + 1
        date_w = canvas.text((left, line), f"{start:%m/%d}", meta_size, "muted", anchor="lm")
        time_w = canvas.text((right, line), when, meta_size, "down" if status == "live" else "ink",
                             anchor="rm", width=(right - left) // 2)
        canvas.text((left + date_w + 6, line), stage, meta_size, "muted",
                    width=right - left - date_w - time_w - 12, anchor="lm", bold=False)


def _schedule(plugin, canvas, layout, model, images, now):
    left, right = layout.split + 4, canvas.image.width - 13
    plugin._draw_vertical_split(canvas.draw, layout.split, layout.top - 5, layout.bottom)
    for section in layout.sections:
        color = "down" if section.title == "LIVE" else "accent"
        plugin._draw_worldcup_mini_section_header(
            canvas.image, canvas.draw, left, right, section.top, section.title,
            accent=canvas.color(color), height=section.header_h,
        )
        y = section.top + section.header_h + 1
        if not section.rows:
            text = "暂无后续赛程" if section.title == "UPCOMING" else "暂无近期赛果"
            canvas.text((left + 10, y + 8), text, 10, "muted", anchor="lm")
        for row in section.rows:
            _fixture(canvas, row, (left, y, right, y + section.row_h - 1), model, images, now)
            y += section.row_h
    paint_list_backdrop(canvas.image, (left, layout.top - 4, right, layout.bottom),
                        BACKDROPS[layout.main["competition"]], COLORS["panel"], (COLORS["panel"],))


def render_panel(plugin, dimensions, model, now, images, fetched, *, layout=None):
    width, height = dimensions
    layout = layout or panel_layout(dimensions, model["matches"])
    match = layout.main
    night = sum(COLORS["panel"]) < sum(COLORS["text"])
    accent = render.TAG_COLOURS[match["competition"]][int(night)]
    palette = {**COLORS, "paper": COLORS["panel"], "ink": COLORS["text"], "rule": COLORS["line"],
               "up": _kit_result_ink("win"), "down": _kit_result_ink("loss"), "accent": accent}
    canvas = PageCanvas(palette, size=dimensions)
    plugin._draw_halftone(canvas.draw, (1, 1, width - 1, height - 1), accent, COLORS["panel"], 20, 1)
    _header(plugin, canvas, match, layout.header, now, fetched, night)
    box = (12, layout.top, layout.split - 10 if layout.sections else width - 15, layout.bottom)
    plugin._draw_hub_card_shell(canvas.draw, *box, canvas.color("down" if match["bucket"] == "live" else "accent"))
    paint_card_backdrop(canvas.image, card_backdrop_box(*box), BACKDROPS[match["competition"]], COLORS["panel"],
                        faceoff=True)
    _faceoff(canvas, box, match, model, images, now)
    if layout.sections:
        _schedule(plugin, canvas, layout, model, images, now)
    return canvas.image
