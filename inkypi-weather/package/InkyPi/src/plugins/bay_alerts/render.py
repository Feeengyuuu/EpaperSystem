"""800 x 480 Bay Alerts page: hazard map on the left, alerts / quakes / state events on the right.

The state events are NASA EONET's with CAL FIRE's active incidents in place of EONET's copies of
the same fires, so a fire carries its acres and containment; FIRMS hotspots, when configured,
mark the Bay map. A strip of figures under the map gives the quakes near home, the ocean beaches'
breaker heights, the power outages and the Bay waters' advisory, so none of them covers the map.
Alerts of one name and severity are one row, and one area on the map."""

from __future__ import annotations

import math
import re
from datetime import datetime, time, timedelta
from pathlib import Path

from PIL import Image

from utils.doodle_backdrop import paint_doodles
from utils.flat_icons import draw_icon
from utils.local_wordmark import paste_local_wordmark
from utils.page_canvas import PageCanvas

from .map_view import (
    MAP_SIZE, SWARM_KM, WHITE, alert_tag_size, california_map_size, draw_alert_tag, draw_bolt, nearest_fault, paste_logos,
    quake_age_class, quake_chip_colors, render_bay_map, render_california_map, rgb, source_logo, tone_fill, tone_ink,
)
from .sources import (
    PACIFIC, PAGER_LEVELS, air_today, compact_message, distance_km, intensity_roman, local_now, marine_notice,
    parse_time, surf_outlook, valid_marine, valid_outage_points, valid_outages, valid_surf,
)


# Pure white or black paper and neutral grey rules: an off-white or tinted ground, or a tinted
# grey, dithers into scattered yellow, blue or green dots on the panel.
DAY = {
    "paper": "#ffffff", "panel": "#efede4", "ink": "#141c22", "muted": "#232d35", "rule": "#a0a0a0",
    "water": "#d6e4fa", "water_line": "#2554c7", "fault": "#6b7280",
    "alert": "#c81e32", "alert_fill": "#c81e32", "minor_fill": "#2554c7", "quake_day": "#c81e32", "quake_recent": "#e8a90c",
    # Refined crimson, cobalt, emerald and gold rather than the panel's pure inks (owner's choice);
    # home is a metallic gold (the owner's choice) with a dark house on it.
    "home": "#d4a017", "home_ink": "#1f1600", "ok": "#059669", "minor": "#2554c7", "moderate": "#e8a90c",
    "moderate_dot": "#f0d820",
    "badge_ink": "#ffffff",
}
NIGHT = {
    "paper": "#000000", "panel": "#182730", "ink": "#eef2ea", "muted": "#c3cdd2", "rule": "#5a5a5a",
    "water": "#12325c", "water_line": "#7aa2ff", "fault": "#9aa4ad",
    # Marks take a clear red the panel shows without pink specks; labels stand on the same deep
    # crimson as by day.
    "alert": "#f2384a", "alert_fill": "#c81e32", "minor_fill": "#2148ad", "quake_day": "#f2384a", "quake_recent": "#fbbf24",
    "home": "#ffd24a", "home_ink": "#1f1600", "ok": "#34d399", "minor": "#7aa2ff", "moderate": "#fbbf24",
    "moderate_dot": "#f5d020",
    "badge_ink": "#000000",
}
TITLE_WORDMARK = Path(__file__).resolve().parent / "assets" / "title_wordmark.png"
# Quiet technical doodles in each card's colour under its rows, by the card's icon: weather-map
# fronts and isobars, seismograph traces, field-map contours with pines and flames.
DOODLES = {icon: Path(__file__).resolve().parent / "assets" / "doodles" / f"{name}.png"
           for icon, name in (("alert", "alerts"), ("quake", "seismic"), ("fire", "wildfire"))}
SEVERITY = {"Extreme": ("极端", "alert"), "Severe": ("严重", "alert"), "Moderate": ("中等", "moderate"),
            "Minor": ("轻微", "minor")}
WEEKDAYS = "一二三四五六日"
COLUMN = 466
RIGHT = 788
NOTABLE_QUAKE = 3.5
NEARBY_EVENT_KM = 120
NEAR_HOME_KM = 50
# A quake this many people reported feeling is listed even when newer ones would fill the rows.
FELT_NOTABLE = 100
# From this many quakes around the headline one within a day, its callout counts its swarm.
SWARM_COUNT = 5
# Spare the Air's mark beside its status chip, this tall; its winter mark in these months.
AIR_LOGO_HEIGHT = 32
WINTER_SEASON = (11, 12, 1, 2)
# The cards' source logos, this tall before each header's detail.
CARD_LOGO_HEIGHT = 18
SAME_FIRE_KM = 15
# Power outages: a figure under the map. From this many customers without power (planned work
# apart) it turns red, names the worst county and counts in the header; an outage this near home
# is named first.
OUTAGE_SIGNIFICANT = 2000
NEAR_OUTAGE_KM = 10


def _palette(settings):
    theme = settings.get("_inkypi_theme") or {}
    palette = NIGHT if theme.get("mode", settings.get("themeMode")) == "night" else DAY
    return {key: _rgb(value) for key, value in palette.items()}


def _rgb(value):
    if isinstance(value, str) and value.startswith("#") and len(value) == 7:
        return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))
    return value


def ago(stamp, now):
    seconds = max(0, (now - stamp).total_seconds())
    if seconds < 3600:
        return f"{max(1, int(seconds // 60))} 分钟前"
    if seconds < 86400:
        return f"{int(seconds // 3600)} 小时前"
    return f"{int(seconds // 86400)} 天前"


def until(stamp, now):
    local = stamp.astimezone(PACIFIC)
    days = (local.date() - now.date()).days
    # Within the week the weekday alone names the day; further out it takes its date too.
    weekday = f"周{WEEKDAYS[local.weekday()]}"
    day = "今天" if days == 0 else "明天" if days == 1 else weekday if 1 < days < 7 else f"{local:%m/%d} {weekday}"
    return f"至 {day} {local:%H:%M}"


def with_fires(payload):
    """The payload with CAL FIRE's incidents merged into the state events: an EONET fire within
    SAME_FIRE_KM of an incident is that incident, and the card lists the incident."""
    fires_source = payload.get("fires") or {"state": "unavailable", "data": {}}
    fires = fires_source["data"].get("items", []) if fires_source.get("state") != "unavailable" else []
    events_source = payload["events"]
    if not fires:
        return payload
    events = events_source["data"].get("items", []) if events_source["state"] != "unavailable" else []
    kept = [event for event in events if event.get("kind") != "fire" or all(
        distance_km(event["lat"], event["lon"], fire["lat"], fire["lon"]) > SAME_FIRE_KM for fire in fires)]
    merged = sorted(fires + kept, key=lambda item: item.get("date") or "", reverse=True)
    state = events_source["state"] if events_source["state"] != "unavailable" else fires_source["state"]
    return {**payload, "events": {**events_source, "state": state, "calfire": True,
                                  "data": {**events_source["data"], "items": merged}}}


def _current_alerts(source, now):
    # NWS can announce a future hazard. Keep that notice and its start time until the end.
    if source["state"] == "unavailable":
        return []
    return [item for item in source["data"].get("items", [])
            if (ends := parse_time(item.get("ends"))) is None or ends > now]


def alert_groups(items):
    """The alerts as the page lists them: notices of one name and severity (one per zone or stretch
    of days) are one alert, in the order the first of each came. A group covers all their counties,
    from the first onset to the last end (None when one has no end), and keeps them as "parts"."""
    groups = {}
    for item in items:
        groups.setdefault((item.get("name") or item.get("event"), item.get("severity")), []).append(item)
    merged = []
    for parts in groups.values():
        onsets = [part.get("onset") for part in parts]
        ends = [part.get("ends") for part in parts]
        merged.append({
            **parts[0], "parts": parts,
            "counties": list(dict.fromkeys(name for part in parts for name in part.get("counties") or [])),
            "onset": min(onsets, key=_stamp) if all(onsets) else None,
            "ends": max(ends, key=_stamp) if all(ends) else None,
        })
    return merged


def _stamp(value):
    parsed = parse_time(value)
    return parsed.timestamp() if parsed else 0.0


def attention_items(payload, now):
    return _attention_count(payload, now, alert_groups(_current_alerts(payload["alerts"], now)))


def _attention_count(payload, now, alerts):
    quakes = payload["quakes"]["data"].get("items", [])
    events = payload["events"]["data"].get("items", [])
    home = payload["home"]
    strong = [quake for quake in quakes if quake.get("mag", 0) >= NOTABLE_QUAKE
              and quake_age_class(quake, now) == "day"]
    nearby_fires = [event for event in events if event.get("kind") == "fire"
                    and distance_km(home[0], home[1], event["lat"], event["lon"]) <= NEARBY_EVENT_KM]
    air = spare_the_air(payload, now)
    outages = outage_summary(payload, now)
    return (len(alerts) + len(strong) + len(nearby_fires) + (1 if air and air["alert"] else 0)
            + (1 if outages and outages["significant"] else 0))


def _extra(payload, name, valid):
    """An optional feed's data, or None when it is missing, unavailable or not what its validator
    expects."""
    source = payload.get(name) or {}
    if source.get("state") in (None, "unavailable", "disabled"):
        return None
    try:
        return source.get("data") if valid(source.get("data")) else None
    except (TypeError, ValueError, KeyError, AttributeError):
        return None


def outage_summary(payload, now):
    """The power outages: {"value", "title", "significant", "points"}. The value is how many
    customers are without power in the page's counties (Cal OES), the title who has them: those
    within NEAR_OUTAGE_KM of home, else in a significant outage the worst county. ``points`` are
    PG&E's outage points for the map. None without either feed."""
    stats = _extra(payload, "outages", valid_outages)
    points = (_extra(payload, "outage_points", valid_outage_points) or {}).get("items") or []
    if stats is None and not points:
        return None
    significant, title = False, "停电"
    if stats is None:
        value = f"{len(points)} 处"
    elif not stats["customers"]:
        value = "无"
    else:
        total = stats["customers"]
        value = f"{total / 10000:.1f} 万户" if total >= 10000 else f"{total:,} 户"
        significant = total - stats["planned"] >= OUTAGE_SIGNIFICANT
        worst = next((row for row in stats["counties"] if row["customers"]), None)
        if significant and worst:
            title = f"停电 · {worst['county']} 最多"
    near = sum(point["customers"] for point in points
               if point.get("distance_km", NEAR_OUTAGE_KM + 1) <= NEAR_OUTAGE_KM)
    if near:
        title = f"停电 · 家附近 {near:,}"
    return {"value": value, "title": title, "points": points, "significant": significant}


def _hours(start, end, joined=False):
    """A headline's hours in a few characters: both ends when ``joined``, else when it starts
    (one still ahead) or when it ends."""
    if joined and start and end:
        return f"{start}–{end}"
    return f"{start} 起" if start else f"至 {end}" if end else ""


def surf_summary(payload, now, shown=()):
    """The breakers for the strip: {"title", "value", "after", "alert"}: the nearest ocean beaches'
    breaker height in feet today and then tomorrow (NWS's surf zone forecast); ``alert`` is the
    coast's high-surf warning or advisory unless the alert card already lists it (``shown``, the
    events of its rows). None without the forecast."""
    data = _extra(payload, "surf", valid_surf)
    outlook = surf_outlook(data, now) if data else None
    if outlook is None or not outlook["days"]:
        return None
    days = [(day["label"], f"{day['low']}–{day['high']}" if day["high"] > day["low"] else f"{day['high']}")
            for day in outlook["days"]]
    alert = outlook["alert"]
    if alert and alert["event"] in shown:
        alert = None
    return {"title": f"{days[0][0]}浪高 · 英尺", "value": days[0][1],
            "after": f"{days[1][0]} {days[1][1]}" if len(days) > 1 else "",
            "alert": alert and {**alert, "when": _hours(alert["start"], alert["end"])}}


def bay_notice(payload, now):
    """The Bay waters' advisory for the map ({"name", "tone", "when"}), from NWS's coastal waters
    forecast; None without one."""
    data = _extra(payload, "marine", valid_marine)
    notice = marine_notice(data, now) if data else None
    return notice and {**notice, "when": _hours(notice["start"], notice["end"], joined=True)}


def spare_the_air(payload, now):
    source = payload.get("air") or {}
    if source.get("state") in (None, "unavailable", "disabled"):
        return None
    return air_today(source.get("data"), now)


def air_mark(air, now):
    """Which of Spare the Air's own marks names the status: the orange winter one through its
    wood-burning season (November to February) or on a winter alert, else the blue one."""
    return "spare_the_air_winter" if air.get("winter") or now.month in WINTER_SEASON else "spare_the_air"


def _air_chip(canvas, air, left, right, now):
    """The Air District's Spare the Air status for today from ``left``: the programme's own round
    mark (its colours as printed, straight on the paper), then a chip with the status, an emerald
    outline and ink text on a day without an alert, solid crimson on an alert day (a winter one
    bans burning wood), with tomorrow's alert named when one is called. The mark's absence puts
    the programme's name in the chip. Returns the chip's right end, or None when it did not fit."""
    logo = source_logo(air_mark(air, now), AIR_LOGO_HEIGHT)
    name = "" if logo is not None else "Spare the Air · "
    if air["alert"]:
        text = name + "警报 · " + ("今日禁止烧柴" if air.get("winter") else "今日空气不佳")
    else:
        text = name + "今日无警报" + (" · 明日警报" if air.get("tomorrow_alert") else "")
    mark_w = logo.width + 6 if logo is not None else 0
    width = min(right - left - mark_w, canvas.width(text, 12) + (20 if logo is not None else 36))
    if width < 80:
        return None
    if logo is not None:
        canvas.image.paste(logo, (round(left), round(27 - logo.height / 2)), logo)
        logo.close()
    chip_left = left + mark_w
    box = (chip_left, 15, chip_left + width, 39)
    text_left = chip_left + (10 if not name else 28)
    if air["alert"]:
        canvas.draw.rounded_rectangle(box, radius=12, fill=canvas.color("alert_fill"))
        if name:
            draw_icon(canvas.draw, "haze", (chip_left + 8, 19), 16, WHITE, canvas.color("alert_fill"))
        canvas.text((text_left, 27), text, 12, WHITE, anchor="lm", width=chip_left + width - 6 - text_left)
    else:
        canvas.draw.rounded_rectangle(box, radius=12, fill=canvas.color("paper"), outline=canvas.color("ok"), width=2)
        if name:
            draw_icon(canvas.draw, "haze", (chip_left + 8, 19), 16, canvas.color("ok"), canvas.color("paper"))
        canvas.text((text_left, 27), text, 12, anchor="lm", width=chip_left + width - 6 - text_left)
    return chip_left + width


FLU_LOGO_HEIGHT = 22
FLU_TRENDS = {"up": "alert", "down": "ok", "flat": "muted"}


def flu_trend(flu):
    """Whether the week's share of flu-like visits rose, fell or held (within 0.1 point)."""
    previous = flu.get("previous")
    if not isinstance(previous, (int, float)) or abs(flu["ili"] - previous) < 0.05:
        return "flat"
    return "up" if flu["ili"] > previous else "down"


def _flu_chip(canvas, payload, left, right):
    """California's flu activity from ``left``: the CDC's mark, then an outlined chip with a pulse
    icon, the latest week's share of outpatient visits for influenza-like illness and an arrow for
    its week-on-week direction (crimson rising, emerald falling). The mark goes first, then the
    long label, when the room is short. Returns whether it was drawn."""
    source = payload.get("flu") or {}
    flu = source.get("data") if source.get("state") not in (None, "unavailable", "disabled") else None
    if not isinstance(flu, dict) or not isinstance(flu.get("ili"), (int, float)):
        return False
    trend = flu_trend(flu)
    for label, with_logo in (("流感样病例", True), ("流感样病例", False), ("流感", False)):
        text = f"{label} {flu['ili']:.1f}%"
        width = 30 + canvas.width(text, 12) + 22
        logo = source_logo("cdc", FLU_LOGO_HEIGHT) if with_logo else None
        if left + width + (logo.width + 6 if logo is not None else 0) <= right:
            break
    else:
        return False
    x = left
    if logo is not None:
        canvas.image.paste(logo, (round(x), round(27 - logo.height / 2)), logo)
        x += logo.width + 6
    paper = canvas.color("paper")
    canvas.draw.rounded_rectangle((x, 15, x + width, 39), radius=12, fill=paper, outline=canvas.color("rule"), width=2)
    draw_icon(canvas.draw, "pulse", (x + 9, 19), 16, canvas.color("alert"), paper)
    canvas.text((x + 30, 27), text, 12, anchor="lm")
    draw_icon(canvas.draw, trend, (x + width - 19, 21), 12, canvas.color(FLU_TRENDS[trend]), paper)
    return True


def _coverage_warning(payload):
    # Check both incident feeds before with_fires combines them into a single card.
    states = [(payload.get(key) or {}).get("state", "unavailable")
              for key in ("quakes", "alerts", "events", "fires")]
    if all(state == "unavailable" for state in states):
        return "数据暂不可用"
    if any(state not in ("live", "fresh_cache") for state in states):
        return "数据不完整"
    return ""


def _header(canvas, payload, now, warning):
    pasted = paste_local_wordmark(canvas.image, TITLE_WORDMARK, (12, 6, 212, 50), align="left")
    if pasted:
        title_right = pasted[2]
    else:
        title_right = 16 + canvas.text((16, 27), "湾区要紧事", 30, anchor="lm")
    stamp = f"{now:%m.%d} 周{WEEKDAYS[now.weekday()]} {now:%H:%M}"
    date_width = canvas.text((RIGHT, 27), stamp, 16, anchor="rm")
    count = _attention_count(payload, now, payload["alerts"]["data"]["items"])
    text = f"{count} 项需留意" if count else warning or "一切正常"
    fill = "alert" if count else "moderate" if warning else "ok"
    pill_width = canvas.width(text, 15) + 44
    left = RIGHT - date_width - 16 - pill_width
    if count == 0:
        # All clear stays quiet: an outlined pill with ink text.
        canvas.draw.rounded_rectangle((left, 13, left + pill_width, 41), radius=14, fill=canvas.color("paper"),
                                      outline=canvas.color(fill), width=2)
        draw_icon(canvas.draw, "alert" if warning else "ok", (left + 9, 18), 18,
                  canvas.color(fill), canvas.color("paper"))
        canvas.text((left + 33, 27), text, 15, "ink", anchor="lm")
    else:
        ground = canvas.color("alert_fill")
        canvas.draw.rounded_rectangle((left, 13, left + pill_width, 41), radius=14, fill=ground)
        draw_icon(canvas.draw, "alert", (left + 9, 18), 18, WHITE, ground)
        canvas.text((left + 33, 27), text, 15, WHITE, anchor="lm")
    # Between the title and the pill: the Air District's Spare the Air status for today, or the
    # page's subject when the feed has nothing for today.
    air = spare_the_air(payload, now)
    end = _air_chip(canvas, air, title_right + 14, left - 12, now) if air else None
    if end is None:
        end = title_right + 14 + canvas.text((title_right + 14, 30), "地震 · 气象预警 · 自然事件", 14, "muted",
                                             anchor="lm", bold=False)
    # Then California's flu activity, where it fits before the pill.
    _flu_chip(canvas, payload, end + 10, left - 12)
    canvas.rule((12, 52, RIGHT, 52), "ink", 2)


# The right column's three cards share COLUMN_TOP..COLUMN_BOTTOM; their heights follow
# what each has to show (plan_column). Every card has a 32 px title row, then rows.
COLUMN_TOP = 60
COLUMN_BOTTOM = 467
MAP_LEFT = 12
CARD_GAP = 6
COLUMN_SPACE = COLUMN_BOTTOM - COLUMN_TOP - 2 * CARD_GAP
ALERT_ROW = 39
# Each alert's span on a small track from now to ALERT_SPAN_HOURS ahead, a notch at each midnight.
ALERT_SPAN_HOURS = 72
ALERT_SPAN_WIDTH = 40
QUAKE_ROW = 21
# The quake card's week: counts on the left, then a time axis with a stick per quake.
QUAKE_WEEK_DAYS = 7
QUAKE_WEEK_TOP, QUAKE_WEEK_BASE, QUAKE_WEEK_STICK = 36, 62, 22
QUAKE_COUNTS_WIDTH = 74
QUAKE_LIST_TOP = 87
EVENT_ROW = 38
# Without room for the minimap each event is one line.
EVENT_LINE = 24
# The event card's California minimap grows with the card up to this width, which
# still leaves room for a line like "12 天前 · 距家 625 km · 13,260 英亩".
EVENT_MAP_MAX_WIDTH = 88
MORE_LINE = 14
MAX_ROWS = {"alerts": 6, "quakes": 10, "events": 6}
CARD_ORDER = ("alerts", "quakes", "events")
# The forecasters' key messages under the alerts, in the weather card: a label row, then each
# message's lines (wrapped, at most KEY_MESSAGE_WRAP each), shown only with KEY_LINES_MIN lines
# to spare once the quakes have two rows.
KEY_HEAD, KEY_LINE = 24, 13
KEY_LINES_MIN, KEY_LINES_MAX, KEY_MESSAGE_WRAP = 2, 6, 2
KEY_TEXT_SIZE = 11


def key_height(lines):
    return KEY_HEAD + KEY_LINE * lines + 2 if lines else 0


def _card_height(name, rows, total, event_map=False):
    """Height of a card showing `rows` of its `total` items."""
    if name == "alerts":
        # No alert (or no data) is one compact line.
        return 36 + ALERT_ROW * rows + (MORE_LINE if total > rows else 0) if rows else 80
    if name == "quakes":
        # The week's counts and time axis, then one line per quake (or a "none" line).
        return QUAKE_LIST_TOP - 5 + QUAKE_ROW * max(rows, 1)
    if not event_map:
        # A line per event (or a "none" line).
        return 34 + EVENT_LINE * max(rows, 1)
    # The California minimap sets the smallest height; two events fit beside it.
    return max(111, 70 + EVENT_ROW * (rows - 1))


def plan_column(counts, space=COLUMN_SPACE):
    """Rows and heights for the alert, quake and event cards.

    Every card starts at its smallest useful size: the events' is a line per event. Alerts come
    first: each gets a row while the cards below keep their smallest size. Then the events take
    their California minimap when it fits. With key messages to show (``counts["key_lines"]``, the
    lines they wrap to), the quakes get a second row and the messages as many lines as fit (none
    below KEY_LINES_MIN), drawn in the alerts card. The space left goes to quakes and events one
    row at a time, in turn, and whatever is still left pads those two.
    """
    caps = {name: min(counts.get(name, 0), MAX_ROWS[name]) for name in CARD_ORDER}
    caps["key_lines"] = min(counts.get("key_lines", 0), KEY_LINES_MAX)
    caps["event_map"] = 1
    rows = {"alerts": min(caps["alerts"], 1), "quakes": min(caps["quakes"], 1), "events": min(caps["events"], 1),
            "key_lines": 0, "event_map": 0}

    def heights():
        planned = {name: _card_height(name, rows[name], counts.get(name, 0), rows["event_map"]) for name in CARD_ORDER}
        planned["alerts"] += key_height(rows["key_lines"])
        return planned

    def grow(name, step=1):
        if rows[name] + step > caps[name]:
            return False
        rows[name] += step
        if sum(heights().values()) <= space:
            return True
        rows[name] -= step
        return False

    while grow("alerts"):
        pass
    if grow("event_map"):
        grow("events")
    if caps["key_lines"] >= KEY_LINES_MIN:
        grow("quakes")
        if grow("key_lines", KEY_LINES_MIN):
            while grow("key_lines"):
                pass
    growing = ["quakes", "events"]
    while growing:
        growing = [name for name in growing if grow(name)]
    planned = heights()
    spare = max(0, space - sum(planned.values()))
    planned["quakes"] += spare // 2
    planned["events"] += spare - spare // 2
    return rows, planned


def _column_boxes(payload, key_lines=0):
    """Card boxes and row counts for this payload's right column."""
    counts = {
        name: 0 if payload[name]["state"] == "unavailable" else len(payload[name]["data"].get("items", []))
        for name in CARD_ORDER
    }
    counts["key_lines"] = key_lines
    rows, heights = plan_column(counts)
    boxes, top = {}, COLUMN_TOP
    for name in CARD_ORDER:
        boxes[name] = (COLUMN, top, RIGHT, top + heights[name])
        top += heights[name] + CARD_GAP
    return boxes, rows


def _card(canvas, box, bar, icon, title, detail, source, logos=(), doodles=True):
    """A card in its own colour: a frame, a solid band along the top and the header rule in it,
    then the section icon, title and a right-aligned detail, the sources' ``logos`` before it
    (their names in the detail when a logo is missing). A card full of rows goes without its
    ``doodles``: on the panel their specks fall into the small type."""
    left, top, right, bottom = box
    colour = canvas.color(bar)
    canvas.draw.rounded_rectangle(box, radius=7, outline=colour, width=2)
    canvas.draw.rounded_rectangle((left, top, right, top + 5), radius=7, fill=colour, corners=(True, True, False, False))
    if doodles and icon in DOODLES:
        ground = (left + 2, top + 30, right - 2, bottom - 2)
        paint_doodles(canvas.image, ground, DOODLES[icon], colour, radius=5, offset=ground[:2])
    draw_icon(canvas.draw, icon, (left + 10, top + 7), 18, colour, canvas.color("paper"))
    width = canvas.text((left + 34, top + 16), title, 16, anchor="lm")
    if source.get("state") == "stale_cache":
        detail = "缓存 · " + detail
    elif source.get("state") == "unavailable":
        detail = "暂不可用"
    detail_right = right - 8
    if logos:
        names, logos = logos
        text_width = canvas.width(detail, 11, bold=False) if detail else 0
        paper, ink = rgb(canvas.palette["paper"]), rgb(canvas.palette["ink"])
        placed = paste_logos(canvas.image, logos, right - 8 - text_width - (6 if detail else 0), top + 16,
                             CARD_LOGO_HEIGHT, ink if sum(paper) < sum(ink) else None)
        if placed is None:
            detail = " · ".join(part for part in (names, detail) if part)
    canvas.text((detail_right, top + 16), detail, 11, "muted", anchor="rm", bold=False, width=right - left - width - 60)
    canvas.rule((left + 8, top + 28, right - 8, top + 28), colour)


def _alerts_card(canvas, payload, now, box, rows, key_lines=0):
    source = payload["alerts"]
    items = source["data"].get("items", [])
    counties = source["data"].get("counties") or payload["counties"]
    _card(canvas, box, "alert", "alert", "气象预警", f"{len(items)} 项" if items else "", source, ("NWS", ("nws",)),
          doodles=rows < 2 and not key_lines)
    _key_messages(canvas, payload, box, key_lines, now)
    top = box[1]
    left, right = box[0] + 10, box[2] - 10
    if source["state"] == "unavailable":
        canvas.text((left, top + 52), "天气局数据暂不可用", 16, "muted", anchor="lm")
        return
    if not items and source["state"] == "stale_cache":
        fetched = parse_time(source.get("fetched_at"))
        age = ago(fetched, now) if fetched else "时间未知"
        canvas.text((left, top + 46), "当前预警待确认", 16, anchor="lm")
        canvas.text((left, top + 66), f"天气局数据 · {age}", 11, "muted", anchor="lm", bold=False)
        return
    if not items:
        # All clear takes one compact line, leaving the space to the cards below.
        draw_icon(canvas.draw, "ok", (left + 2, top + 37), 32, canvas.color("ok"), canvas.color("paper"))
        canvas.text((left + 44, top + 46), "湾区暂无生效预警", 16, anchor="lm")
        stamp = parse_time(source.get("fetched_at"))
        label = f"天气局 {ago(stamp, now)}" if stamp else "天气局数据"
        canvas.text((left + 44, top + 66), f"覆盖 {len(counties)} 个县 · {label}", 11, "muted",
                    anchor="lm", bold=False)
        return
    tag_width = alert_tag_size(canvas.font(13))[0]
    text_left = left + tag_width + 8
    y = top + 34
    for index, alert in enumerate(items[:rows]):
        label, tone = SEVERITY.get(alert.get("severity"), ("提示", "minor"))
        # The same tag marks the alert's area on the map.
        draw_alert_tag(canvas.draw, canvas.palette, canvas.font(13), (left, y), index + 1, alert.get("kind"), tone)
        pill_width = canvas.width(label, 12) + 14
        canvas.draw.rounded_rectangle((right - pill_width, y + 1, right, y + 19), radius=9,
                                      fill=tone_fill(tone, canvas.palette))
        canvas.text((right - pill_width / 2, y + 10), label, 12, tone_ink(tone, canvas.palette), anchor="mm")
        canvas.text((text_left, y + 10), alert.get("name") or alert.get("event"), 16, anchor="lm",
                    width=right - text_left - 10 - pill_width)
        detail_y, detail_right = y + 28, right
        ends = parse_time(alert.get("ends"))
        # A bar for each stretch the alert's notices run.
        spans = [span for part in alert.get("parts") or (alert,) if (span := alert_span(part, now))]
        if spans:
            _alert_span(canvas, (right - ALERT_SPAN_WIDTH, detail_y), spans, tone, now)
            detail_right = right - ALERT_SPAN_WIDTH - 6
        detail = until(ends, now) + " · " if ends else ""
        detail += county_text(canvas, alert.get("counties", []), detail_right - text_left - canvas.width(detail, 12, False))
        canvas.text((text_left, detail_y), detail, 12, anchor="lm", bold=False, width=detail_right - text_left)
        y += ALERT_ROW
    if len(items) > rows:
        canvas.text((right, box[3] - 4 - key_height(key_lines)), f"另有 {len(items) - rows} 项", 11, "muted",
                    anchor="rb", bold=False)


def county_text(canvas, counties, width):
    """An alert's counties in ``width``: all of them, else as many whole names as fit and how many
    there are ("Marin、Sonoma 等5县"), so a name is never cut in the middle."""
    full = "、".join(counties)
    if canvas.width(full, 12, False) <= width:
        return full
    for shown in range(len(counties) - 1, 0, -1):
        text = "、".join(counties[:shown]) + f" 等{len(counties)}县"
        if canvas.width(text, 12, False) <= width:
            return text
    return f"{len(counties)} 县"


def alert_span(alert, now):
    """Where an alert starts and ends on the track from now to ALERT_SPAN_HOURS ahead, as
    fractions of it, and whether it runs on beyond the track; None for an alert without an end."""
    ends = parse_time(alert.get("ends"))
    if ends is None:
        return None
    window = ALERT_SPAN_HOURS * 3600
    onset = parse_time(alert.get("onset"))
    start = max(0.0, (onset - now).total_seconds() / window) if onset else 0.0
    end = (ends - now).total_seconds() / window
    if end <= start or start >= 1.0:
        return None
    return min(start, 1.0), min(end, 1.0), end > 1.0


def _alert_span(canvas, origin, spans, tone, now):
    """An alert's spans on its track: a thin grey line for the hours ahead with a notch at each
    midnight, and the alert's hours on it as bars in its severity colour, pointed at the end
    when it runs on beyond the track."""
    x, y = origin
    width = ALERT_SPAN_WIDTH
    rule, colour = canvas.color("rule"), canvas.color(tone)
    canvas.draw.line((x, y, x + width, y), fill=rule, width=1)
    midnight = datetime.combine(now.date() + timedelta(days=1), time(), tzinfo=now.tzinfo)
    while (midnight - now).total_seconds() < ALERT_SPAN_HOURS * 3600:
        notch = x + width * (midnight - now).total_seconds() / (ALERT_SPAN_HOURS * 3600)
        canvas.draw.line((notch, y - 4, notch, y + 4), fill=canvas.color("ink"), width=1)
        midnight += timedelta(days=1)
    for start, end, beyond in spans:
        left, right = x + width * start, max(x + width * start + 3, x + width * end)
        if beyond:
            # The tip is 5 px long; an alert starting nearer the end than that is the tip alone,
            # from its own start.
            tip = max(left, right - 5)
            if tip > left:
                canvas.draw.rectangle((left, y - 2, tip, y + 2), fill=colour)
            canvas.draw.polygon([(tip, y - 5), (right, y), (tip, y + 5)], fill=colour)
        else:
            canvas.draw.rectangle((left, y - 2, right, y + 2), fill=colour)


def key_message_wraps(canvas, payload):
    """Each of the forecasters' key messages, shortened and wrapped to the card's width (at most
    KEY_MESSAGE_WRAP lines each); [] without them."""
    source = payload.get("key_messages") or {}
    if source.get("state") in (None, "unavailable", "disabled"):
        return []
    width = RIGHT - 10 - (COLUMN + 10) - 10
    return [canvas.wrap(compact_message(message), KEY_TEXT_SIZE, width, KEY_MESSAGE_WRAP, bold=False)
            for message in (source.get("data") or {}).get("messages") or []]


def allot_key_lines(wraps, lines):
    """How many lines each message gets of ``lines``: one each in order while they last, then the
    rest in order up to each message's own length."""
    allot, left = [0] * len(wraps), lines
    for index in range(len(wraps)):
        if left <= 0:
            break
        allot[index], left = 1, left - 1
    for index, wrapped in enumerate(wraps):
        extra = max(0, min(len(wrapped) - allot[index], left)) if allot[index] else 0
        allot[index], left = allot[index] + extra, left - extra
    return allot


def key_clock(data, now):
    """When the key messages were last updated, as a local clock ("14:28"), from their "Updated at
    228 PM PST" line, else the discussion's issue time."""
    match = re.fullmatch(r"(\d{1,2})(\d{2})\s+([AP])M\s+\w+", str(data.get("updated") or ""))
    if match:
        hour = int(match.group(1)) % 12 + (12 if match.group(3) == "P" else 0)
        return f"{hour:02d}:{match.group(2)}"
    issued = parse_time(data.get("issued"))
    return issued.astimezone(PACIFIC).strftime("%H:%M") if issued else ""


def _key_messages(canvas, payload, box, lines, now):
    """The forecasters' key messages at the foot of the weather card: a label row with the office
    and when they were updated (they are the forecasters' own English), then a bullet per message."""
    if not lines:
        return
    data = (payload.get("key_messages") or {}).get("data") or {}
    left, right = box[0] + 10, box[2] - 10
    top = box[3] - key_height(lines)
    for x in range(left, right, 4):
        canvas.draw.point((x, top + 2), fill=canvas.color("rule"))
    draw_icon(canvas.draw, "comment", (left, top + 7), 14, canvas.color("alert"), canvas.color("paper"))
    canvas.text((left + 19, top + 14), "预报员要点", 12, anchor="lm")
    clock = key_clock(data, now)
    canvas.text((right, top + 14), " · ".join(part for part in ("旧金山湾区预报台", clock and clock + " 更新", "英文原文")
                                              if part), 10, "muted", anchor="rm", bold=False, width=200)
    width = right - left - 10
    y = top + KEY_HEAD
    for message, count in zip(data.get("messages") or [], allot_key_lines(key_message_wraps(canvas, payload), lines)):
        if not count:
            continue
        canvas.draw.ellipse((left + 1, y + 4, left + 5, y + 8), fill=canvas.color("alert"))
        for line in canvas.wrap(compact_message(message), KEY_TEXT_SIZE, width, count, bold=False):
            canvas.text((left + 10, y + 6), line, KEY_TEXT_SIZE, anchor="lm", bold=False)
            y += KEY_LINE


def quake_tone(magnitude):
    """The colour a quake's size earns: red from M3.5, yellow from M2.5, none below."""
    return "alert" if magnitude >= NOTABLE_QUAKE else "moderate" if magnitude >= 2.5 else None


def focus_quake(items, now):
    """The map callout for the week's strongest quake: where, when and how it was felt, then its
    swarm or its fault. (Its distance from home stands on the map's line.)"""
    strongest = max(items, key=lambda item: item.get("mag", 0), default=None)
    if strongest is None:
        return None
    lines = [str(strongest["place"])] if strongest.get("place") else []
    felt = f" · {strongest['felt']:,} 人有感" if strongest.get("felt") else ""
    lines.append(ago(parse_time(strongest["time"]), now) + felt)
    swarm = sum(1 for item in items if item is not strongest and quake_age_class(item, now) == "day"
                and distance_km(item["lat"], item["lon"], strongest["lat"], strongest["lon"]) <= SWARM_KM)
    fault = nearest_fault(strongest.get("lat"), strongest.get("lon"))
    warning = quake_warning(strongest)
    if warning:
        lines.append(warning)
    elif swarm >= SWARM_COUNT:
        lines.append(f"周边 24 小时另有 {swarm} 次")
    elif fault:
        name, km = fault
        lines.append(f"{name}旁" if km < 1.5 else f"距{name} {km:.0f} km")
    return {"id": strongest.get("id"), "title": "7 天最大", "lines": lines,
            "tone": quake_tone(strongest.get("mag", 0))}


def quake_warning(quake):
    """What USGS says of a damaging quake: its shaking from intensity V up, its PAGER alert and a
    tsunami flag; "" for the ordinary ones."""
    parts = []
    intensity = quake.get("cdi") or quake.get("mmi")
    if intensity and float(intensity) >= 4.5:
        parts.append(f"烈度 {intensity_roman(intensity)}")
    if quake.get("alert") in PAGER_LEVELS:
        parts.append(f"PAGER {PAGER_LEVELS[quake['alert']]}")
    if quake.get("tsunami"):
        parts.append("海啸信息")
    return " · ".join(parts)


def near_home_summary(items, now):
    """The strip's quakes near home: how many within NEAR_HOME_KM today, and over the week."""
    near = [item for item in items if item.get("distance_km", NEAR_HOME_KM + 1) <= NEAR_HOME_KM]
    day = sum(1 for item in near if quake_age_class(item, now) == "day")
    return {"title": f"{NEAR_HOME_KM} km 内地震", "value": f"{day} 次", "after": f"7 天 {len(near)} 次"}


def listed_quakes(items, rows):
    """The quakes to list, newest first: M2.0 and up before smaller ones fill the rest, and the
    week's most widely felt quake (FELT_NOTABLE reports or more) always among them."""
    notable = [item for item in items if item.get("mag", 0) >= 2.0][:rows]
    chosen = notable + [item for item in items if item.get("mag", 0) < 2.0][:rows - len(notable)]
    felt = max(items, key=lambda item: item.get("felt") or 0, default=None)
    if rows and felt and (felt.get("felt") or 0) >= FELT_NOTABLE and not any(felt is pick for pick in chosen):
        chosen = chosen[:rows - 1] + [felt]
    return [item for item in items if any(item is pick for pick in chosen)]


def _quakes_card(canvas, payload, now, box, rows):
    source = payload["quakes"]
    data = source["data"]
    items = data.get("items", [])
    radius = data.get("radius_km") or payload["radius_km"]
    _card(canvas, box, "home", "quake", "地震", f"半径 {radius} km", source, ("USGS", ("usgs",)), doodles=not items)
    top = box[1]
    left, right = box[0] + 10, box[2] - 10
    if source["state"] == "unavailable":
        canvas.text((left, top + 58), "地震数据暂不可用", 16, "muted", anchor="lm")
        return
    day_count = sum(1 for item in items if quake_age_class(item, now) == "day")
    strongest = max(items, key=lambda item: item.get("mag", 0), default=None)
    # The week at a glance: how many, then when and how strong, each quake a stick on a time axis.
    canvas.text((left, top + 44), f"{len(items)} 次", 18, anchor="lm")
    canvas.text((left + canvas.width(f"{len(items)} 次", 18) + 4, top + 46), "7 天", 10, "muted", anchor="lm", bold=False)
    canvas.text((left, top + 63), f"24 小时 {day_count} 次", 11, anchor="lm", bold=bool(day_count))
    _quake_week(canvas, (left + QUAKE_COUNTS_WIDTH, right), top, items, strongest, now)
    if not items:
        canvas.text((left, top + QUAKE_LIST_TOP), f"过去 7 天半径 {radius} km 内没有地震", 12, "muted", anchor="lm",
                    bold=False)
        return
    listed = listed_quakes(items, rows)
    # When and how far, in two columns of their own down the right.
    ages = [ago(parse_time(quake["time"]), now) for quake in listed]
    distances = [f"{quake.get('distance_km', 0):.0f} km" for quake in listed]
    distance_width = max(canvas.width(value, 11, bold=False) for value in distances)
    age_width = max(canvas.width(value, 11, bold=False) for value in ages)
    for index, quake in enumerate(listed):
        y = top + QUAKE_LIST_TOP + index * QUAKE_ROW
        # The same chip marks the quake on the map.
        fill, label_color = quake_chip_colors(quake_age_class(quake, now), canvas.palette)
        canvas.draw.rounded_rectangle((left, y - 8, left + 40, y + 8), radius=3, fill=fill)
        canvas.text((left + 20, y), f"M{quake['mag']:.1f}", 12, label_color, anchor="mm")
        canvas.text((right, y), distances[index], 11, "muted", anchor="rm", bold=False)
        canvas.text((right - distance_width - 10, y), ages[index], 11, "muted", anchor="rm", bold=False)
        place_left, place_right = left + 48, right - distance_width - 10 - age_width - 8
        if quake.get("felt"):
            # People who felt it, as USGS's "Did You Feel It?" counts them: a small people icon
            # and the count.
            draw_icon(canvas.draw, "users", (place_left, y - 6), 12, canvas.color("ink"), canvas.color("paper"))
            place_left += 14 + canvas.text((place_left + 14, y), f"{quake['felt']:,}人", 11, anchor="lm") + 6
        _quake_place(canvas, quake.get("place"), place_left, place_right, y)


BEARINGS = {name: index * 22.5 for index, name in enumerate((
    "北", "北偏东", "东北", "东偏北", "东", "东偏南", "东南", "南偏东", "南", "南偏西", "西南", "西偏南", "西", "西偏北",
    "西北", "北偏西"))}
PLACE = re.compile(r"(.+) (" + "|".join(sorted(BEARINGS, key=len, reverse=True)) + r") (\d+(?:\.\d+)?) 公里")


def place_parts(place):
    """("San Ramon", 315.0, "5") from USGS's place as the page words it ("San Ramon 西北 5 公里"):
    the town, the compass bearing from it to the quake and the kilometres; None for any other wording."""
    match = PLACE.fullmatch(str(place or ""))
    return (match.group(1), BEARINGS[match.group(2)], match.group(3)) if match else None


def _quake_place(canvas, place, left, right, y):
    """Where a quake struck, in the room between ``left`` and ``right``: the town in full first,
    then a small arrow for the way from the town to the quake and the kilometres, so a narrow
    row drops the offset before it cuts the name."""
    parts = place_parts(place)
    if parts is None:
        canvas.text((left, y), place, 12, anchor="lm", width=right - left)
        return
    town, bearing, km = parts
    offset = f"{km} km"
    tail = 14 + canvas.width(offset, 11, bold=False)
    if canvas.width(town, 12) + 4 + tail > right - left:
        canvas.text((left, y), town, 12, anchor="lm", width=right - left)
        return
    x = left + canvas.text((left, y), town, 12, anchor="lm") + 4
    _bearing_arrow(canvas.draw, (x + 5, y), bearing, canvas.color("ink"))
    canvas.text((x + 14, y), offset, 11, "muted", anchor="lm", bold=False)


def _bearing_arrow(draw, centre, bearing, colour, reach=5):
    """A small solid arrow about ``centre`` pointing along a compass bearing (0 is up, 90 right)."""
    angle = math.radians(bearing)
    ux, uy = math.sin(angle), -math.cos(angle)
    x, y = centre
    tip, tail = (x + ux * reach, y + uy * reach), (x - ux * reach, y - uy * reach)
    draw.line((tail[0], tail[1], x, y), fill=colour, width=2)
    draw.polygon([tip, (x - uy * 3.5, y + ux * 3.5), (x + uy * 3.5, y - ux * 3.5)], fill=colour)


def quake_stick(magnitude):
    """How tall a quake stands on the week's axis: 5 px at M1, the full height from M4."""
    return round(5 + (QUAKE_WEEK_STICK - 5) * min(1.0, max(0.0, (float(magnitude) - 1.0) / 3.0)))


def _quake_week(canvas, span, top, items, strongest, now):
    """The last seven days as a time axis from ``span[0]`` to ``span[1]`` (now at the right end): a
    notch and the weekday at each midnight, and each quake a stick as tall as its size, coloured by
    its age like its dot on the map (older than three days in ink), the strongest one named."""
    left, right = span
    base = top + QUAKE_WEEK_BASE
    seconds = QUAKE_WEEK_DAYS * 86400
    ink = canvas.color("ink")

    def at(stamp):
        return right - (now - stamp).total_seconds() / seconds * (right - left)

    canvas.draw.line((left, base, right, base), fill=ink, width=1)
    midnight = datetime.combine(now.date(), time(), tzinfo=now.tzinfo)
    for _day in range(QUAKE_WEEK_DAYS + 1):
        x = at(midnight)
        if x >= left:
            canvas.draw.line((x, base, x, base + 3), fill=ink, width=1)
        # Each day's name under the middle of its stretch of the axis, where the stretch has room.
        day_left, day_right = max(left, x), min(right, at(midnight + timedelta(days=1)))
        name = "今天" if midnight.date() == now.date() else f"周{WEEKDAYS[midnight.weekday()]}"
        if day_right - day_left >= canvas.width(name, 10, bold=False) + 4:
            canvas.text(((day_left + day_right) / 2, base + 9), name, 10, "muted", anchor="mm", bold=False)
        midnight -= timedelta(days=1)
    sticks = {}
    for quake in sorted(items, key=lambda item: item.get("mag", 0)):
        stamp = parse_time(quake.get("time"))
        if stamp is None or not 0 <= (now - stamp).total_seconds() <= seconds:
            continue
        x, height = round(at(stamp)), quake_stick(quake.get("mag", 0))
        age = quake_age_class(quake, now)
        colour = canvas.color("quake_day") if age == "day" else canvas.color("quake_recent") if age == "recent" else ink
        canvas.draw.rectangle((x - 1, base - height, x + 1, base - 1), fill=colour)
        sticks[id(quake)] = (x, base - height)
    if strongest is not None and id(strongest) in sticks:
        x, stick_top = sticks[id(strongest)]
        label = f"M{strongest['mag']:.1f}"
        half = canvas.width(label, 11) / 2
        canvas.text((min(max(x, left + half), right - half), stick_top - 2), label, 11, anchor="mb", stroke="paper")
    canvas.image.info["quake_week"] = {"box": (left, top + QUAKE_WEEK_TOP, right, base), "sticks": len(sticks)}


def _events_card(canvas, payload, now, box, rows, with_map=True):
    source = payload["events"]
    items = source["data"].get("items", [])
    # CAL FIRE's incidents and NASA's EONET events, by their logos.
    names, logos = ("CAL FIRE · EONET", ("calfire", "nasa")) if source.get("calfire") else ("NASA EONET", ("nasa",))
    _card(canvas, box, "moderate", "fire", "加州自然事件", f"共 {len(items)} 起" if items else "", source, (names, logos),
          doodles=with_map)
    if not with_map:
        _event_lines(canvas, payload, now, box, rows)
        return
    top = box[1] + 32
    # The minimap fills the card's height as far as its width allows, centred in it.
    space = box[3] - 4 - top
    size = california_map_size(EVENT_MAP_MAX_WIDTH, space)
    mini = render_california_map(size, canvas.palette, items)
    canvas.image.paste(mini, (box[0] + 10, top + (space - size[1]) // 2))
    canvas.image.info["event_map_box"] = (box[0] + 10, top + (space - size[1]) // 2, *size)
    left, right = box[0] + 10 + size[0] + 10, box[2] - 10
    if source["state"] == "unavailable":
        canvas.text((left, top + 30), "事件数据暂不可用", 13, "muted", anchor="lm")
        return
    if not items:
        canvas.text((left, top + 24), "暂无进行中的野火或风暴", 13, anchor="lm")
        canvas.text((left, top + 44), "过去 30 天 · 每 3 小时更新", 11, "muted", anchor="lm", bold=False)
        return
    home = payload["home"]
    for index, event in enumerate(items[:rows]):
        y = top + 10 + index * EVENT_ROW
        draw_icon(canvas.draw, event.get("kind"), (left, y - 7), 15, canvas.color("alert"), canvas.color("paper"))
        chip = 0
        if event.get("contained") is not None:
            # CAL FIRE's containment as a pill: green once mostly held, gold midway, red early.
            percent = event["contained"]
            tone = "ok" if percent >= 75 else "moderate" if percent >= 25 else "alert"
            label = f"控制 {percent}%"
            chip = canvas.width(label, 10) + 10
            canvas.draw.rounded_rectangle((right - chip, y - 8, right, y + 8), radius=8, fill=tone_fill(tone, canvas.palette))
            canvas.text((right - chip / 2, y), label, 10, tone_ink(tone, canvas.palette), anchor="mm")
            chip += 4
        canvas.text((left + 21, y), event.get("title"), 13, anchor="lm", width=right - left - 21 - chip)
        meta = f"{ago(parse_time(event['date']), now)} · 距家 " \
               f"{distance_km(home[0], home[1], event['lat'], event['lon']):.0f} km"
        if event.get("magnitude") and event.get("unit") == "acres":
            meta += f" · {event['magnitude']:,.0f} 英亩"
        canvas.text((left + 21, y + 16), meta, 11, "muted", anchor="lm", bold=False, width=right - left - 21)


def _event_lines(canvas, payload, now, box, rows):
    """The compact card of a busy warning day: a line per event, its name and its distance."""
    source, home = payload["events"], payload["home"]
    items = source["data"].get("items", [])
    left, right = box[0] + 10, box[2] - 10
    y = box[1] + 32 + (box[3] - 4 - box[1] - 32) / 2 - EVENT_LINE * (max(rows, 1) - 1) / 2
    if source["state"] == "unavailable" or not items:
        text = "事件数据暂不可用" if source["state"] == "unavailable" else "暂无进行中的野火或风暴"
        canvas.text((left, y), text, 13, "muted" if source["state"] == "unavailable" else "ink", anchor="lm")
        return
    for event in items[:rows]:
        meta = f"距家 {distance_km(home[0], home[1], event['lat'], event['lon']):.0f} km"
        if event.get("contained") is not None:
            meta = f"控制 {event['contained']}% · {meta}"
        meta_width = canvas.text((right, y), meta, 12, anchor="rm", bold=False)
        draw_icon(canvas.draw, event.get("kind"), (left, y - 8), 16, canvas.color("alert"), canvas.color("paper"))
        canvas.text((left + 22, y), event.get("title"), 13, anchor="lm", width=right - left - 22 - meta_width - 10)
        y += EVENT_LINE


def strip_cells(payload, now, quakes, listed_events=()):
    """The figures under the map, in order: {"icon", "value", "tone", "forms"}. A form is a (title,
    after) pair, ``after`` being the words beside the value or a (name, tone) pill; a cell short of
    room takes a later, shorter form. The quakes near home come first; the breakers, the outages
    and the Bay's advisory when known."""
    cells = []
    if payload["quakes"]["state"] != "unavailable":
        near = near_home_summary(quakes, now)
        cells.append({"icon": "home", "value": near["value"], "forms": [(near["title"], near["after"]), (near["title"], "")]})
    surf = surf_summary(payload, now, listed_events)
    if surf:
        forms, alert = [(surf["title"], surf["after"]), ("浪高 · 英尺", "")], surf["alert"]
        if alert:
            pill = (alert["name"], alert["tone"])
            forms = [(f"浪高 · {alert['when']}" if alert["when"] else surf["title"], pill), ("浪高 · 英尺", pill),
                     (alert["name"], "")]
        cells.append({"icon": "flood", "value": surf["value"], "forms": forms, "tone": alert and alert["tone"]})
    outages = outage_summary(payload, now)
    if outages:
        cells.append({"icon": "bolt", "value": outages["value"], "forms": [(outages["title"], ""), ("停电", "")],
                      "tone": "alert" if outages["significant"] else None})
    marine = bay_notice(payload, now)
    if marine:
        cells.append({"icon": "wind", "value": marine["name"], "tone": marine["tone"],
                      "forms": [(f"湾内 {marine['when']}".strip(), ""), (marine["when"] or "湾内", ""), ("湾内", "")]})
    return cells


STRIP_ICONS = {"home": "home", "flood": "water_line", "wind": "ink"}
STRIP_PAD = 9


def _strip_width(canvas, cell, form):
    title, after = cell["forms"][form]
    if isinstance(after, tuple):
        beside = 7 + canvas.width(after[0], 11) + 12
    else:
        beside = 7 + canvas.width(after, 11, bold=False) if after else 0
    return 2 * STRIP_PAD + max(17 + canvas.width(title, 11, bold=False), canvas.width(cell["value"], 17) + beside)


def strip_layout(canvas, cells, room):
    """[(form, width)] for the cells side by side in ``room``: every cell's fullest form, the widest
    cells shortened first when they do not fit, and the room left shared out evenly."""
    forms = [0] * len(cells)
    while True:
        widths = [_strip_width(canvas, cell, form) for cell, form in zip(cells, forms)]
        spare = room - sum(widths)
        longer = [index for index, cell in enumerate(cells) if forms[index] + 1 < len(cell["forms"])]
        if spare >= 0 or not longer:
            return [(form, width + spare / len(cells)) for form, width in zip(forms, widths)]
        forms[max(longer, key=lambda index: widths[index])] += 1


def _strip(canvas, box, cells):
    """The strip under the map: each figure large under its small title, thin rules between."""
    left, top, right, bottom = box
    canvas.rule((left, top, right, top), "ink")
    if not cells:
        canvas.text(((left + right) / 2, (top + bottom) / 2), "地震数据暂不可用", 13, "muted", anchor="mm")
        return
    paper, x = canvas.color("paper"), left
    for index, (cell, (form, width)) in enumerate(zip(cells, strip_layout(canvas, cells, right - left))):
        if index:
            canvas.rule((x, top + 7, x, bottom - 7))
        title, after = cell["forms"][form]
        tone = canvas.color(cell["tone"]) if cell.get("tone") else None
        inner, room = x + STRIP_PAD, width - 2 * STRIP_PAD
        if cell["icon"] == "bolt":
            draw_bolt(canvas.draw, (inner + 6, top + 12), (8, 13), tone or canvas.color("ink"), paper)
        else:
            draw_icon(canvas.draw, cell["icon"], (inner, top + 6), 13, tone or canvas.color(STRIP_ICONS[cell["icon"]]), paper)
        canvas.text((inner + 17, top + 13), title, 11, anchor="lm", bold=False, width=max(1, room - 16))
        beside = inner + canvas.text((inner, top + 32), cell["value"], 17, anchor="lm", width=max(1, room + 1)) + 7
        if isinstance(after, tuple):
            name, pill_tone = after
            pill = canvas.width(name, 11) + 12
            canvas.draw.rounded_rectangle((beside, top + 24, beside + pill, top + 41), radius=8,
                                          fill=tone_fill(pill_tone, canvas.palette))
            canvas.text((beside + pill / 2, top + 32.5), name, 11, tone_ink(pill_tone, canvas.palette), anchor="mm")
        elif after:
            canvas.text((beside, top + 33), after, 11, anchor="lm", bold=False)
        x += width


def render_page(dimensions, payload, settings, now):
    now = local_now(now)
    warning = _coverage_warning(payload)
    payload = with_fires(payload)
    nws = payload["alerts"]
    data = {**nws["data"], "items": alert_groups(_current_alerts(nws, now))}
    payload = {**payload, "alerts": {**nws, "data": data}}
    canvas = PageCanvas(_palette(settings), family=settings.get("fontFamily") or "Microsoft YaHei")
    _header(canvas, payload, now, warning)
    boxes, rows = _column_boxes(payload, sum(len(lines) for lines in key_message_wraps(canvas, payload)))
    quakes = payload["quakes"]["data"].get("items", []) if payload["quakes"]["state"] != "unavailable" else []
    alerts = []
    for index, alert in enumerate(payload["alerts"]["data"].get("items", [])):
        tone = SEVERITY.get(alert.get("severity"), ("提示", "minor"))[1]
        alerts.append({**alert, "tone": tone, "number": index + 1 if index < rows["alerts"] else None})
    listed_events = [alert.get("event") for alert in alerts if alert["number"]]
    outages = outage_summary(payload, now)
    map_image = render_bay_map(
        canvas.palette, canvas.font, quakes=quakes, alerts=alerts, home=payload["home"],
        home_label=payload["home_label"], now=now, focus=focus_quake(quakes, now),
        fires=[event for event in payload["events"]["data"].get("items", []) if event.get("kind") == "fire"],
        hotspots=((payload.get("hotspots") or {}).get("data") or {}).get("items", []),
        outages=outages["points"] if outages else (),
    )
    canvas.image.paste(map_image, (MAP_LEFT, COLUMN_TOP))
    for key in ("map_markers", "alert_tags", "map_callout", "fire_marks", "outage_marks"):
        canvas.image.info[key] = map_image.info.get(key)
    cells = strip_cells(payload, now, quakes, listed_events)
    map_right = MAP_LEFT + MAP_SIZE[0] - 1
    _strip(canvas, (MAP_LEFT, COLUMN_TOP + MAP_SIZE[1], map_right, COLUMN_BOTTOM), cells)
    canvas.image.info["strip"] = [cell["icon"] for cell in cells]
    canvas.draw.rectangle((MAP_LEFT, COLUMN_TOP, map_right, COLUMN_BOTTOM), outline=canvas.color("ink"), width=1)
    _alerts_card(canvas, payload, now, boxes["alerts"], rows["alerts"], rows["key_lines"])
    _quakes_card(canvas, payload, now, boxes["quakes"], rows["quakes"])
    _events_card(canvas, payload, now, boxes["events"], rows["events"], rows["event_map"])
    canvas.image.info["column_cards"] = {name: {"box": boxes[name], "rows": rows[name]} for name in CARD_ORDER}
    result = canvas.image
    if tuple(dimensions) != (800, 480):
        result = result.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return result
