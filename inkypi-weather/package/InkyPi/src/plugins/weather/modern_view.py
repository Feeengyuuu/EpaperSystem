"""What the modern Weather page shows, computed from the template parameters.

Everything the page draws as a gauge or chart is worked out here in page pixels, so
the browser only lays out text and inline SVG: the sun's place on today's arc, the
wind's compass bearing and Beaufort force, the US air-quality and UV scales, the
next two hours' rain in 15-minute steps, the 24-hour curve with rain bars and night
bands, and the week's temperature ranges.
Labels are Chinese; values keep the provider's units.
"""

from __future__ import annotations

import hashlib
import math
import os
import random
import re
from datetime import datetime, timedelta

CONDITIONS = {
    "01": ("晴", "clear"), "02": ("少云", "cloudy"), "022": ("晴间多云", "cloudy"), "03": ("多云", "cloudy"),
    "04": ("阴", "cloudy"), "09": ("阵雨", "rain"), "10": ("雨", "rain"), "11": ("雷阵雨", "thunder"),
    "13": ("雪", "snow"), "48": ("雾", "fog"), "50": ("雾", "fog"), "51": ("毛毛雨", "rain"),
    "53": ("小雨", "rain"), "56": ("冻毛毛雨", "rain"), "57": ("冻雨", "rain"), "71": ("小雪", "snow"),
    "73": ("中雪", "snow"), "77": ("雪粒", "snow"),
}
# OpenWeather's smoke, haze, dust, ash, squalls and tornado, which come with the fog's icon.
MURKY_AIR = {711: "烟", 721: "霾", 731: "沙尘", 751: "沙尘", 761: "沙尘", 762: "火山灰", 771: "飑", 781: "龙卷风"}
# Scenes that differ by day and night; the others read the same at any hour.
SCENES_WITH_NIGHT = {"clear", "cloudy"}
# The hero's illustration for each condition (art/hero/, generated as one set): "<name>-day"
# or "<name>" by day, HERO_NIGHT's drawing at night; strong wind over a calm sky and a hot
# clear day have their own.
HERO_ART = {
    "01": "clear", "02": "mostly-clear", "022": "mostly-clear", "03": "partly-cloudy", "04": "overcast",
    "09": "heavy-rain", "10": "sun-shower", "11": "thunder", "13": "heavy-snow", "48": "fog", "50": "fog",
    "51": "drizzle", "53": "rain", "56": "freezing-rain", "57": "freezing-rain", "71": "light-snow",
    "73": "heavy-snow", "77": "light-snow",
}
HERO_NIGHT = {
    "clear": "clear-night", "mostly-clear": "mostly-clear-night", "partly-cloudy": "partly-cloudy-night",
    "overcast": "overcast-night", "windy": "windy-night", "fog": "fog-night", "thunder": "thunder-night",
    "sun-shower": "rain-night", "drizzle": "rain-night", "rain": "rain-night", "heavy-rain": "rain-night",
    "freezing-rain": "rain-night", "light-snow": "snow-night", "heavy-snow": "snow-night",
}
CALM_SKIES = {"clear", "mostly-clear", "partly-cloudy", "overcast"}
WINDY_FORCE, HOT_CELSIUS = 6, 32
WEEKDAYS = {"Mon": "周一", "Tue": "周二", "Wed": "周三", "Thu": "周四", "Fri": "周五", "Sat": "周六", "Sun": "周日"}
WEEKDAY_NAMES = "一二三四五六日"
WIND_DIRECTIONS = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")
# Upper bounds of Beaufort forces 0-11 in m/s; 12 above the last.
BEAUFORT_MS = (0.3, 1.6, 3.4, 5.5, 8.0, 10.8, 13.9, 17.2, 20.8, 24.5, 28.5, 32.7)
# Each force's Chinese name and what it does on land.
BEAUFORT_NAMES = ("无风", "软风", "轻风", "微风", "和风", "清风", "强风", "疾风", "大风", "烈风", "狂风", "暴风", "飓风")
BEAUFORT_SIGNS = ("烟直上", "烟示风向", "树叶微响", "旗帜展开", "尘土飞扬", "小树摇摆", "电线有声", "步行困难",
                  "折断树枝", "屋瓦吹落", "拔起树木", "损毁严重", "摧毁极大")
# The US EPA categories and their colours (green, yellow, orange, red, purple, maroon, refined).
AQI_LABELS = ("良好", "中等", "对敏感人群不健康", "不健康", "非常不健康", "危险")
AQI_COLOURS = ("#2e9e5b", "#f2b705", "#e8701a", "#c62828", "#7b1fa2", "#7e0023")
# Each category's AQI span, so the needle sits where the value falls within its band.
AQI_BOUNDS = (0, 50, 100, 150, 200, 300, 500)
POLLUTANTS = {"pm2_5": "PM2.5", "pm10": "PM10", "o3": "臭氧", "no2": "NO2", "so2": "SO2", "co": "CO"}
# A 15-minute step counts as wet from this chance or this much rain (mm; inches x 25.4).
NOWCAST_WET_CHANCE, NOWCAST_WET_MM = 40, 0.1
NOWCAST_SHOW_CHANCE = 20
NOWCAST_BAR_HEIGHT = 20
UV_BANDS = ((3, "弱", "无需防晒"), (6, "中等", "注意防晒"), (8, "强", "需要防晒"), (11, "很强", "避免暴晒"),
            (math.inf, "极强", "避免外出"))
MOON_NAMES = {"newmoon": "新月", "waxingcrescent": "蛾眉月", "firstquarter": "上弦月", "waxinggibbous": "盈凸月",
              "fullmoon": "满月", "waninggibbous": "亏凸月", "lastquarter": "下弦月", "waningcrescent": "残月"}
# The 24-hour chart's drawing box (page pixels) and the curve's band within it.
CHART_SIZE = (500, 128)
CHART_PAD_X = 16
CURVE_TOP, CURVE_BOTTOM = 26, 70
RAIN_BASE, RAIN_HEIGHT = 96, 22
# With no rain in the 24 hours the curve takes the rain bars' band too.
DRY_CURVE_BOTTOM = 86
LABEL_STEP = 3
# From this chance in any hour the heading no longer says the 24 hours are dry.
SLIGHT_RAIN_CHANCE = 20
# A drop this large (in Celsius) over the next 12 hours is worth a tip of its own.
COOLING_TIP_C = 6
# The umbrella and sun-cream tips as their pills show them: the icon (render/weather_glyphs.html)
# says what it is about, the words what to do.
TIP_MARKS = {"记得带伞": ("umbrella", "带伞"), "不用带伞": ("umbrella-off", "不用伞"),
             "注意防晒": ("shield", "防晒"), "无需防晒": ("shield", "无需防晒")}


# Each card's generated icon heading its title (with the card's own colour in the CSS).
TILE_ICONS = ("sun", "wind", "air", "uv", "humidity", "life", "hourly", "week")
# Each card's own line drawing behind its readings (art/doodles/<card>.png, white ink on
# transparent): the page masks the card's colour with it, tiled at DOODLE_TILE page pixels.
CARD_DOODLES = ("sun", "moon", "wind", "air", "uv", "humidity", "life", "hourly", "week")
DOODLE_TILE = 260
# The night sky the 24-hour chart shows through its night bands (art/night-sky.jpg), its sides
# dissolving into the card over this many chart pixels (at most NIGHT_SKY_MAX_FADE of a narrow band).
NIGHT_SKY = "night-sky.jpg"
NIGHT_SKY_FEATHER, NIGHT_SKY_MAX_FADE = 44, 0.34
# The fade's ease (smoothstep): (share of the fade, opacity) from the band's edge inwards, so the
# sky dissolves without a visible rim.
NIGHT_SKY_EASE = ((0.0, 0.0), (0.25, 0.1), (0.5, 0.5), (0.75, 0.9), (1.0, 1.0))


def build_view(params, now, *, art_dir=None):
    """The page's view model; ``params`` are the Weather template parameters."""
    params = params or {}
    points = {str(point.get("label")): point for point in params.get("data_points") or []}
    sun = _sun(params.get("astronomy"), now)
    code = _icon_code(params.get("current_day_icon"))
    condition, scene = CONDITIONS.get(code, ("", "cloudy"))
    if scene == "fog":
        condition = MURKY_AIR.get(params.get("condition_id"), condition)
    if scene in SCENES_WITH_NIGHT:
        scene = f"{scene}-{'night' if sun.get('night') else 'day'}"
    hourly = _hourly(params.get("hourly_forecast") or [], now, params.get("astronomy"))
    feels = _number(params.get("feels_like"))
    units = str(params.get("units") or "metric")
    forecast = list(params.get("forecast") or [])
    today = forecast[0] if forecast else {}
    view = {
        "date": f"{now.month}月{now.day}日 周{WEEKDAY_NAMES[now.weekday()]}",
        "updated": str(params.get("last_refresh_time") or "")[-5:],
        "condition": condition,
        "scene": scene,
        "scene_image": _scene_path(art_dir, scene),
        "high": today.get("high"),
        "low": today.get("low"),
        "summary": _summary(hourly),
        "tips": _tips(feels, units, hourly, points.get("UV Index"), _number(params.get("current_temperature")),
                      bool(sun.get("night"))),
        "sun": sun,
        "moon": _moon(today),
        "wind": _wind(points.get("Wind"), units, today),
        "aqi": _aqi(points.get("Air Quality")),
        "uv": _uv(points.get("UV Index"), today),
        "nowcast": _nowcast(params.get("nowcast"), units),
        "humidity": _humidity(points.get("Humidity")),
        "pressure": _plain(points.get("Pressure")),
        "visibility": _visibility(points.get("Visibility")),
        "hourly": hourly,
        "week": _week(forecast[1:8]),
    }
    celsius = _celsius(feels, units)
    view["week_rain"] = any(day["rain_hours"] for day in view["week"])
    view["tip_marks"] = _tip_marks(view["tips"])
    view["best"] = _best_window(hourly, units)
    view["indices"] = _life_indices(view, scene, celsius, forecast[1:3])
    view["mascot"] = _mascot(view, scene, art_dir, celsius)
    view["hero_art"] = _hero_art(art_dir, code, bool(sun.get("night")), (view.get("wind") or {}).get("force") or 0,
                                 _celsius(_number(params.get("current_temperature")), units))
    view["effect"] = _page_effect(scene, now)
    view["icons"] = _tile_icons(art_dir)
    view["doodles"] = _card_doodles(art_dir)
    view["doodle_tile"] = DOODLE_TILE
    view["night_sky"] = _night_sky(art_dir)
    view["place_mark"] = _place_mark(art_dir, params.get("title"))
    return view


# Current conditions ----------------------------------------------------------------

def _icon_code(path):
    name = os.path.basename(str(path or "")).split(".")[0]
    return re.sub(r"[dn]$", "", name)


def _place_mark(art_dir, title):
    """The place's own wordmark (art/place/<place>.png, "Fremont, California" ->
    fremont-california) by day and its light-lettered version by night; None to set the
    title in type."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-")
    if not art_dir or not slug:
        return None
    day = os.path.join(art_dir, "place", f"{slug}.png")
    if not os.path.isfile(day):
        return None
    night = os.path.join(art_dir, "place", f"{slug}-night.png")
    return {"day": day, "night": night if os.path.isfile(night) else day}


def _tile_icons(art_dir):
    """{card: its generated icon (art/icon-<card>.png)} for the cards whose icon is present."""
    if not art_dir:
        return {}
    paths = {name: os.path.join(art_dir, f"icon-{name}.png") for name in TILE_ICONS}
    return {name: path for name, path in paths.items() if os.path.isfile(path)}


def _card_doodles(art_dir):
    """{card: its line drawing (art/doodles/<card>.png)} for the cards whose drawing is present,
    with forward slashes for the svg image reference."""
    if not art_dir:
        return {}
    paths = {name: os.path.join(art_dir, "doodles", f"{name}.png") for name in CARD_DOODLES}
    return {name: path.replace("\\", "/") for name, path in paths.items() if os.path.isfile(path)}


def _night_sky(art_dir):
    """The 24-hour chart's night-sky picture with forward slashes for the svg image reference,
    or "" without it (the night bands are then a flat tint)."""
    path = os.path.join(art_dir, NIGHT_SKY) if art_dir else ""
    return path.replace("\\", "/") if path and os.path.isfile(path) else ""


def _hero_art(art_dir, code, night, force, celsius):
    """The hero's own illustration (art/hero/<name>.png) for the weather now, or "" for the icon.

    The condition picks the drawing; a calm sky turns to wind from WINDY_FORCE, a clear day to
    heat from HOT_CELSIUS, and the night has its own moonlit drawings (a day one stands in
    where it has none).
    """
    base = HERO_ART.get(code)
    if not art_dir or base is None:
        return ""
    if base in CALM_SKIES and force >= WINDY_FORCE:
        base = "windy"
    names = []
    if night:
        names.append(HERO_NIGHT.get(base, base))
    elif base == "clear" and celsius is not None and celsius >= HOT_CELSIUS:
        names.append("hot-day")
    names += [f"{base}-day", base]
    for name in names:
        path = os.path.join(art_dir, "hero", f"{name}.png")
        if os.path.isfile(path):
            return path
    return ""


def _scene_path(art_dir, scene):
    if not art_dir:
        return ""
    path = os.path.join(art_dir, f"{scene}.jpg")
    return path if os.path.isfile(path) else ""


def _number(value):
    try:
        return float(str(value).replace("≥", "").strip())
    except (TypeError, ValueError):
        return None


def _celsius(value, units):
    if value is None:
        return None
    if units == "imperial":
        return (value - 32) * 5 / 9
    if units == "standard":
        return value - 273.15
    return value


def _summary(hourly):
    """The next 24 hours in short parts beside the chart's heading, each led by its icon (the page
    dots them apart): when rain may start (else its highest chance, or that none is due) and when it
    is warmest, in time order, "明天" said once ([rain] "明天 02:00 起 63%", [warm] "13:00 18°")."""
    points = hourly.get("points") or []
    if not points:
        return []
    warmest = max(points, key=lambda point: point["temperature"])
    events = [(points.index(warmest), warmest, "warm", f"{warmest['temperature']}°")]
    wet = next((point for point in points if point["rain_chance"] >= 40), None)
    if wet:
        events.append((points.index(wet), wet, "rain", f"起 {wet['rain_chance']}%"))
    parts, tomorrow = [], False
    for _index, point, icon, text in sorted(events, key=lambda event: event[0]):
        parts.append({"icon": icon, "text": f"{point['time'] if tomorrow else point['when']} {text}"})
        tomorrow = tomorrow or point["when"] != point["time"]
    if not wet:
        chance = max(point["rain_chance"] for point in points)
        parts.append({"icon": "rain", "text": f"最高 {chance}%"} if chance >= SLIGHT_RAIN_CHANCE
                     else {"icon": "umbrella-off", "text": "24 小时无雨"})
    return parts


def _tips(feels, units, hourly, uv_point, current, night):
    tips = []
    celsius = _celsius(feels, units)
    if celsius is not None:
        for limit, tip in ((5, "羽绒服"), (10, "厚外套"), (16, "夹克卫衣"), (22, "薄外套"), (28, "T 恤")):
            if celsius < limit:
                tips.append(tip)
                break
        else:
            tips.append("短袖")
    chances = [point["rain_chance"] for point in hourly.get("points") or []]
    tips.append("记得带伞" if chances and max(chances) >= 40 else "不用带伞")
    uv = _number((uv_point or {}).get("measurement"))
    cooling = _cooling(hourly, current, units)
    if uv is not None and uv >= 3 and not night:
        tips.append("注意防晒")
    elif cooling:
        tips.append(cooling)
    elif uv is not None:
        tips.append("无需防晒")
    return tips


def _tip_marks(tips):
    """Each tip as its pill shows it: an icon and the few words it still needs ("带伞" beside the
    umbrella, "夜间 8°" beside the cold thermometer)."""
    marks = []
    for tip in tips:
        if tip in TIP_MARKS:
            icon, label = TIP_MARKS[tip]
        elif tip.endswith("°"):
            icon, label = "chill", tip.replace("低至", "").replace("降至", "")
        else:
            icon, label = ("tee" if tip in ("T 恤", "短袖") else "coat"), tip
        marks.append({"icon": icon, "label": label})
    return marks


def _cooling(hourly, current, units):
    """"夜间低至 8°" when the next 12 hours fall COOLING_TIP_C or more below now, else "".

    The lead names the part of the day in four characters, so the tip fits its pill.
    """
    points = (hourly.get("points") or [])[1:13]
    if current is None or not points:
        return ""
    coldest = min(points, key=lambda point: point["temperature"])
    if _celsius(current, units) - _celsius(coldest["temperature"], units) < COOLING_TIP_C:
        return ""
    hour = int(coldest["time"][:2]) if coldest["time"][:2].isdigit() else 0
    lead = "夜间低至" if coldest["night"] else "早晨低至" if hour < 11 else "稍后降至"
    return f"{lead} {coldest['temperature']}°"


# Gauges -------------------------------------------------------------------------------

def _sun(astronomy, now):
    """Today's sunrise and sunset, daylight length, and the sun's place on a 0-1 arc."""
    astronomy = astronomy or {}
    try:
        sunrise = datetime.fromisoformat(str(astronomy.get("sunrise")))
        sunset = datetime.fromisoformat(str(astronomy.get("sunset")))
    except (TypeError, ValueError):
        return {"night": False}
    local_now = now.astimezone(sunrise.tzinfo) if now.tzinfo else now
    span = max(1.0, (sunset - sunrise).total_seconds())
    progress = (local_now - sunrise).total_seconds() / span
    night = not 0 <= progress <= 1
    minutes = int(span // 60)
    sun = {
        "rise": sunrise.strftime("%H:%M"),
        "set": sunset.strftime("%H:%M"),
        "daylight": f"{minutes // 60}小时{minutes % 60:02d}分",
        "daylight_short": f"{minutes // 60}:{minutes % 60:02d}",
        "night": night,
        "progress": max(0.0, min(1.0, progress)),
    }
    # The arc's own box: centre (60, 58), radius 46 in a 120 x 66 svg.
    angle = math.pi * (1 - sun["progress"])
    sun["x"] = round(60 + 46 * math.cos(angle), 1)
    sun["y"] = round(58 - 46 * math.sin(angle), 1)
    # A countdown to whichever comes next: today's sunset, or the next sunrise.
    if not night:
        target, label = sunset, "距日落"
    else:
        target = sunrise if local_now < sunrise else sunrise + timedelta(days=1)
        label = "距日出"
    left = max(0, int((target - local_now).total_seconds() // 60))
    sun["countdown"] = f"{label} {left // 60}小时{left % 60:02d}分" if left >= 60 else f"{label} {left}分钟"
    return sun


def _moon(today):
    icon = os.path.basename(str((today or {}).get("moon_phase_icon") or "")).split(".")[0]
    name = MOON_NAMES.get(icon, "")
    return {"name": name, "icon": (today or {}).get("moon_phase_icon") or "",
            "percent": (today or {}).get("moon_phase_pct")} if name else {}


def _speed_text(speed):
    return f"{speed:.1f}".rstrip("0").rstrip(".") if speed < 10 else f"{speed:.0f}"


def _wind(point, units, today=None):
    point = point or {}
    speed = _number(point.get("measurement"))
    if speed is None:
        return {}
    degrees = _number(point.get("degrees")) or 0.0
    metres = speed * 0.44704 if units == "imperial" else speed
    force = next((index for index, limit in enumerate(BEAUFORT_MS) if metres < limit), 12)
    direction = WIND_DIRECTIONS[int(((degrees % 360) + 22.5) // 45) % 8]
    gust = _number((today or {}).get("gust_max"))
    return {
        "speed": _speed_text(speed),
        # Today's strongest gust, in the same unit as the wind.
        "gust": _speed_text(gust) if gust is not None and gust > 0 else "",
        "unit": point.get("unit") or "",
        # The arrow points where the wind blows to.
        "heading": round((degrees + 180) % 360),
        "name": "无风" if force == 0 else f"{direction}风 {force} 级",
        "force": force,
        "beaufort": BEAUFORT_NAMES[force],
        "sign": BEAUFORT_SIGNS[force],
    }


def _aqi(point):
    """The US AQI on a six-band half dial (one band per EPA category), its Chinese category and
    the pollutant behind it ("PM2.5", "臭氧") when the provider says."""
    point = point or {}
    level = point.get("level")
    value = _number(point.get("measurement"))
    if level is None or value is None:
        return {}
    bands = len(AQI_LABELS)
    level = max(0, min(bands - 1, int(level)))
    low, high = AQI_BOUNDS[level], AQI_BOUNDS[level + 1]
    within = max(0.0, min(1.0, (value - low) / (high - low)))
    angle = math.pi * (1 - (level + within) / bands)
    pollutants = point.get("pollutants") or {}
    dominant = point.get("dominant") if len(pollutants) > 1 or level >= 1 else ""
    return {
        "value": int(value),
        "level": level,
        "label": AQI_LABELS[level],
        "colour": AQI_COLOURS[level],
        # Black on the light bands (good, moderate, sensitive groups), white on the dark ones.
        "ink": "#111418" if level <= 2 else "#ffffff",
        "long": len(AQI_LABELS[level]) > 3,
        "main": POLLUTANTS.get(dominant, ""),
        "needle_x": round(50 + 30 * math.cos(angle), 1),
        "needle_y": round(46 - 30 * math.sin(angle), 1),
        "segments": [_arc_segment(50, 46, 38, index / bands, (index + 1) / bands, AQI_COLOURS[index])
                     for index in range(bands)],
    }


def _arc_segment(cx, cy, radius, start, end, colour):
    """An svg path for part of an upper half circle, ``start``/``end`` running 0-1 left to right."""
    a0, a1 = math.pi * (1 - start), math.pi * (1 - end)
    x0, y0 = cx + radius * math.cos(a0), cy - radius * math.sin(a0)
    x1, y1 = cx + radius * math.cos(a1), cy - radius * math.sin(a1)
    return {"d": f"M{x0:.1f},{y0:.1f} A{radius},{radius} 0 0,1 {x1:.1f},{y1:.1f}", "colour": colour}


def _uv(point, today=None):
    value = _number((point or {}).get("measurement"))
    if value is None:
        return {}
    label, advice = next((label, advice) for limit, label, advice in UV_BANDS if value < limit)
    peak = _number((today or {}).get("uv_max"))
    return {"value": f"{value:.0f}" if value >= 1 or value == 0 else f"{value:.1f}", "label": label,
            "advice": advice, "marker": round(min(1.0, value / 11) * 100, 1),
            # Today's peak as a tick on the same bar, shown once it is above the reading now.
            "peak": f"{peak:.0f}" if peak is not None and peak >= value + 0.5 else "",
            "peak_marker": round(min(1.0, (peak or 0) / 11) * 100, 1)}


def _nowcast(steps, units):
    """The next two hours of rain in 15-minute bars, or {} when none is likely.

    Each bar's height is the chance and its shade the amount; the words say when rain starts
    or stops ("16:45 起有雨", "17:30 前后雨停") and the two hours' top chance and total.
    """
    scale = 25.4 if units == "imperial" else 1.0
    rows = []
    for step in steps or []:
        amount = _number((step or {}).get("precipitation"))
        if amount is None:
            continue
        chance = _number(step.get("chance"))
        rows.append({"time": str(step.get("time") or ""), "mm": amount * scale,
                     "chance": int(chance) if chance is not None else (100 if amount > 0 else 0)})
    if len(rows) < 2:
        return {}
    top = max(row["chance"] for row in rows)
    total = sum(row["mm"] for row in rows)
    if top < NOWCAST_SHOW_CHANCE and total < NOWCAST_WET_MM:
        return {}
    wet = [row["chance"] >= NOWCAST_WET_CHANCE or row["mm"] >= NOWCAST_WET_MM for row in rows]
    if wet[0]:
        stop = next((row["time"] for row, is_wet in zip(rows, wet) if not is_wet), "")
        headline = f"{stop} 前后雨停" if stop else "2 小时内持续有雨"
    elif any(wet):
        headline = f"{rows[wet.index(True)]['time']} 起有雨"
    else:
        headline = "2 小时内或有小雨"
    amount = f"{total / 25.4:.2f} in" if units == "imperial" else f"{total:.1f} mm"
    width, gap = 6, 3
    bars = []
    for index, row in enumerate(rows[:8]):
        height = max(2.0, row["chance"] / 100 * NOWCAST_BAR_HEIGHT)
        shade = "heavy" if row["mm"] >= 1.0 else "rain" if row["mm"] >= NOWCAST_WET_MM else "light"
        bars.append({"x": index * (width + gap), "y": round(NOWCAST_BAR_HEIGHT - height, 1), "width": width,
                     "height": round(height, 1), "shade": shade})
    return {"headline": headline, "chance": f"{top}%", "amount": amount, "bars": bars,
            "width": len(bars) * (width + gap) - gap, "height": NOWCAST_BAR_HEIGHT}


def _humidity(point):
    value = _number((point or {}).get("measurement"))
    if value is None:
        return {}
    feel = "干燥" if value < 30 else "舒适" if value <= 65 else "潮湿"
    return {"value": int(round(value)), "feel": feel, "fill": round(max(0.0, min(100.0, value)), 1)}


def _visibility(point):
    """Visibility in whole kilometres or miles from 10 up ("≥32.9" reads "≥33")."""
    plain = _plain(point)
    number = _number(plain.get("value"))
    if number is not None and number >= 10:
        plain["value"] = ("≥" if str(plain["value"]).startswith("≥") else "") + f"{number:.0f}"
    return plain


def _plain(point):
    point = point or {}
    value = point.get("measurement")
    if value in (None, "N/A"):
        return {}
    return {"value": value, "unit": point.get("unit") or ""}


# 24 hours -----------------------------------------------------------------------------

def _hourly(rows, now, astronomy):
    rows = [row for row in rows if _number(row.get("temperature")) is not None][:24]
    if len(rows) < 2:
        return {}
    width, height = CHART_SIZE
    temps = [_number(row.get("temperature")) for row in rows]
    chances = [int(round(max(0.0, min(1.0, _number(row.get("precipitation")) or 0.0)) * 100)) for row in rows]
    low, high = min(temps), max(temps)
    span = max(1.0, high - low)
    bottom = CURVE_BOTTOM if any(chances) else DRY_CURVE_BOTTOM
    step = (width - 2 * CHART_PAD_X) / (len(rows) - 1)
    sunrise, sunset = _sun_times(astronomy)
    start = now.replace(minute=0, second=0, microsecond=0)
    points, midnight = [], None
    for index, (row, temp, chance, day) in enumerate(zip(rows, temps, chances, _day_offsets(rows, start))):
        x = CHART_PAD_X + index * step
        y = bottom - (temp - low) / span * (bottom - CURVE_TOP)
        moment = start + timedelta(hours=index)
        time = str(row.get("time") or "")
        night = _is_night(moment, sunrise, sunset)
        if index and day and midnight is None:
            midnight = {"x": round(x, 1), "label": "明天", "anchor": "end" if x > width - 40 else "start",
                        "night": night}
        points.append({
            "x": round(x, 1), "y": round(y, 1), "temperature": int(round(temp)),
            "time": time, "when": f"明天 {time}" if day == 1 else time,
            "icon": str(row.get("icon") or "").replace("\\", "/"),
            "rain_chance": chance, "rain_height": round(chance / 100 * RAIN_HEIGHT, 1),
            "night": night, "label": index % LABEL_STEP == 0,
            "extreme": "hi" if temp == high else "lo" if temp == low else "",
        })
    path = _smooth_path([(point["x"], point["y"]) for point in points])
    floor = bottom + 2 if bottom == DRY_CURVE_BOTTOM else RAIN_BASE - RAIN_HEIGHT - 2
    area = f"{path} L{points[-1]['x']},{floor} L{points[0]['x']},{floor} Z"
    return {
        "width": width, "height": height, "path": path, "area": area, "points": points,
        "night_bands": _night_bands(points, step, width), "bar_width": round(max(2.0, step * 0.62), 1),
        "rain_base": RAIN_BASE, "high": int(round(high)), "low": int(round(low)), "curve_bottom": bottom,
        "midnight": midnight, "any_rain": any(point["rain_chance"] >= 10 for point in points),
    }


def _day_offsets(rows, start):
    """Each row's day counted from today (0): an "HH:MM" running back past midnight starts the
    next day; a row without a readable time counts by the hour from ``start``."""
    offsets, day, previous = [], 0, None
    for index, row in enumerate(rows):
        match = re.match(r"(\d{1,2}):\d{2}", str(row.get("time") or ""))
        if match is None:
            offsets.append(((start + timedelta(hours=index)).date() - start.date()).days)
            continue
        hour = int(match.group(1))
        if previous is not None and hour < previous:
            day += 1
        previous = hour
        offsets.append(day)
    return offsets


def _sun_times(astronomy):
    try:
        return (datetime.fromisoformat(str((astronomy or {}).get("sunrise"))),
                datetime.fromisoformat(str((astronomy or {}).get("sunset"))))
    except (TypeError, ValueError):
        return None, None


def _is_night(moment, sunrise, sunset):
    if sunrise is None or sunset is None:
        return moment.hour < 6 or moment.hour >= 18
    local = moment.astimezone(sunrise.tzinfo) if moment.tzinfo else moment.replace(tzinfo=sunrise.tzinfo)
    day = local.date() - sunrise.date()
    rise, set_ = sunrise + day, sunset + day
    return not rise <= local < set_


def _night_bands(points, step, width):
    """Shaded spans over the night hours; a night at either end reaches the chart's edge. Each
    carries the share of its width over which the sky fades in at its left and out at its right."""
    bands, start, end = [], None, 0.0
    last = len(points) - 1
    for index, point in enumerate(points + [None]):
        if point is not None and point["night"]:
            if start is None:
                start = 0.0 if index == 0 else point["x"] - step / 2
            end = float(width) if index == last else point["x"] + step / 2
        elif start is not None:
            span = end - start
            fade = round(min(NIGHT_SKY_MAX_FADE, NIGHT_SKY_FEATHER / max(1.0, span)), 3)
            rise = [(round(fade * share, 3), opacity) for share, opacity in NIGHT_SKY_EASE]
            stops = rise + [(round(1 - offset, 3), opacity) for offset, opacity in reversed(rise)]
            bands.append({"x": round(start, 1), "width": round(span, 1), "fade": fade, "fade_end": round(1 - fade, 3),
                          "stops": stops})
            start = None
    return bands


def _smooth_path(points):
    """A Catmull-Rom curve through ``points`` as cubic Bezier segments."""
    if not points:
        return ""
    parts = [f"M{points[0][0]:.1f},{points[0][1]:.1f}"]
    for index in range(len(points) - 1):
        p0 = points[max(0, index - 1)]
        p1, p2 = points[index], points[index + 1]
        p3 = points[min(len(points) - 1, index + 2)]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        parts.append(f"C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} {p2[0]:.1f},{p2[1]:.1f}")
    return " ".join(parts)


# Week ---------------------------------------------------------------------------------

def _week(days):
    days = [day for day in days if _number(day.get("high")) is not None and _number(day.get("low")) is not None]
    if not days:
        return []
    low = min(_number(day["low"]) for day in days)
    high = max(_number(day["high"]) for day in days)
    span = max(1.0, high - low)
    week = []
    for index, day in enumerate(days):
        start = (_number(day["low"]) - low) / span * 100
        end = (_number(day["high"]) - low) / span * 100
        hours = _number(day.get("rain_hours"))
        week.append({
            "name": "明天" if index == 0 else WEEKDAYS.get(str(day.get("day")), str(day.get("day") or "")),
            "icon": day.get("icon") or "", "high": day.get("high"), "low": day.get("low"),
            "bar_left": round(start, 1), "bar_width": round(max(4.0, end - start), 1),
            # Hours of rain that day (Open-Meteo), "" for a dry day or without the figure.
            "rain_hours": f"{hours:.0f}h" if hours is not None and hours >= 1 else "",
        })
    return week


# Fun: the mascot's line, life indices, the best hours out and the page's weather effect ----

MASCOTS = {"clear-day": "sunny", "clear-night": "night", "cloudy-night": "night", "cloudy-day": "cloudy",
           "rain": "rain", "thunder": "thunder", "fog": "fog", "snow": "snow"}
RAINY_ICON_CODES = {"09", "10", "11", "13", "51", "53", "56", "57", "71", "73", "77"}
# Comfortable hours out: daylight, a feels-like between these, and little chance of rain.
BEST_TEMP_C = (14, 27)
BEST_MAX_RAIN = 20


def _best_window(hourly, units):
    """The longest run of comfortable daylight hours in the next 24, with its chart span."""
    points = hourly.get("points") or []
    if len(points) < 2:
        return {}
    step = points[1]["x"] - points[0]["x"]
    best, run = [], []
    for point in points + [None]:
        celsius = _celsius(point["temperature"], units) if point else None
        good = (point is not None and not point["night"] and point["rain_chance"] < BEST_MAX_RAIN
                and BEST_TEMP_C[0] <= celsius <= BEST_TEMP_C[1])
        if good:
            run.append(point)
            continue
        if len(run) > len(best):
            best = run
        run = []
    if len(best) < 2:
        return {}
    return {"start": best[0]["time"], "end": best[-1]["time"],
            "day": "明天 " if best[0]["when"] != best[0]["time"] else "",
            "x": round(best[0]["x"] - step / 2, 1), "width": round(best[-1]["x"] - best[0]["x"] + step, 1)}


def _life_indices(view, scene, celsius, next_days):
    """Four everyday ratings, one to five stars, from the same readings the page shows."""
    points = (view.get("hourly") or {}).get("points") or []
    rain6 = max([point["rain_chance"] for point in points[:6]] or [0])
    rain24 = max([point["rain_chance"] for point in points] or [0])
    aqi_level = (view.get("aqi") or {}).get("level") or 0
    force = (view.get("wind") or {}).get("force") or 0
    uv = _number((view.get("uv") or {}).get("value")) or 0
    night = bool((view.get("sun") or {}).get("night"))
    humidity = (view.get("humidity") or {}).get("value") or 0
    base = scene.split("-")[0]

    def comfort_penalty():
        if celsius is None:
            return 0
        return 2 if celsius < 5 or celsius > 30 else 1 if celsius < 10 or celsius > 25 else 0

    # US AQI: moderate costs a run a star, sensitive-groups and worse two.
    run = 5 - (3 if rain6 >= 50 else 1 if rain6 >= 20 else 0) - comfort_penalty() \
        - (2 if aqi_level >= 2 else 1 if aqi_level == 1 else 0) - (1 if force >= 6 else 0)
    dry = {"clear": 5, "cloudy": 3, "fog": 2}.get(base, 1) - (1 if humidity > 80 else 0)
    if rain24 >= 40:
        dry = 1
    if night:
        dry = min(dry, 2)
    rainy_days = any(_icon_code(day.get("icon")) in RAINY_ICON_CODES for day in next_days or [])
    wash = (1 if rain24 >= 40 else 2 if rainy_days else 5) - (1 if aqi_level >= 2 else 0)
    outdoor = 5 - (3 if rain6 >= 50 else 1 if rain6 >= 20 else 0) - comfort_penalty() \
        - (1 if uv >= 8 else 0) - (1 if aqi_level >= 2 else 0) - (1 if force >= 6 else 0) - (1 if night else 0)
    return [{"name": name, "icon": icon, "stars": max(1, min(5, value))}
            for name, icon, value in (("跑步", "run", run), ("晾晒", "laundry", dry), ("洗车", "car", wash),
                                      ("户外", "outdoor", outdoor))]


def _mascot(view, scene, art_dir, celsius):
    key = MASCOTS.get(scene, "cloudy")
    path = os.path.join(art_dir, f"mascot-{key}.png") if art_dir else ""
    return {"key": key, "image": path if path and os.path.isfile(path) else "", "line": _mascot_line(view, scene, celsius)}


def _mascot_line(view, scene, celsius):
    """What the mascot says: the most useful thing about the next few hours, first match wins."""
    points = (view.get("hourly") or {}).get("points") or []
    soon = next((point for point in points[1:7] if point["rain_chance"] >= 50), None)
    sun = view.get("sun") or {}
    best = view.get("best") or {}
    uv = _number((view.get("uv") or {}).get("value")) or 0
    aqi_level = (view.get("aqi") or {}).get("level") or 0
    force = (view.get("wind") or {}).get("force") or 0
    if scene == "thunder":
        return "打雷啦！待在室内吧"
    if scene == "rain":
        return "下雨了，路上慢点哦"
    if soon:
        return f"{soon['when']} 要下雨，带伞哦"
    if scene == "snow":
        return "下雪啦！小心路滑"
    if aqi_level >= 2:
        return "空气不好，少开窗"
    if scene == "fog" and view.get("condition") not in MURKY_AIR.values():
        return "雾大，开车慢一点"
    if uv >= 6 and not sun.get("night"):
        return "紫外线强，记得防晒"
    if force >= 5:
        return "风大，帽子抓紧啦"
    if celsius is not None and celsius <= 6:
        return "好冷！多穿一件"
    if celsius is not None and celsius >= 30:
        return "好热！多喝点水"
    if sun.get("night"):
        return f"晚安～明早 {sun.get('rise', '')} 日出"
    if best:
        return f"{best['day']}{best['start']} 后出门正好！"
    return "今天也要开心呀！"


def _page_effect(scene, now):
    """Weather marks across the header band, placed the same way all day."""
    seed = int(hashlib.sha256(f"{scene}{now:%Y%m%d}".encode()).hexdigest()[:8], 16)
    rng = random.Random(seed)
    kind = {"clear-day": "rays", "clear-night": "stars", "cloudy-night": "stars", "cloudy-day": "clouds",
            "rain": "rain", "thunder": "rain", "snow": "snow", "fog": "fog"}.get(scene, "clouds")
    marks = []
    if kind == "rays":
        for index in range(7):
            angle = math.radians(188 + index * 9)
            marks.append({"shape": "ray", "points": f"800,0 {800 + 520 * math.cos(angle - 0.03):.0f},{-520 * math.sin(angle - 0.03):.0f} "
                                                     f"{800 + 520 * math.cos(angle + 0.03):.0f},{-520 * math.sin(angle + 0.03):.0f}"})
    elif kind == "stars":
        for _ in range(34):
            marks.append({"shape": "star", "x": rng.randint(300, 790), "y": rng.randint(4, 38), "r": rng.choice((1, 1, 1.5, 2))})
    elif kind == "clouds":
        for index in range(4):
            marks.append({"shape": "cloud", "x": 330 + index * 120 + rng.randint(-20, 20), "y": rng.randint(12, 26)})
    elif kind == "rain":
        for _ in range(46):
            x, y = rng.randint(300, 800), rng.randint(-4, 34)
            marks.append({"shape": "drop", "x1": x, "y1": y, "x2": x - 5, "y2": y + 11})
        if scene == "thunder":
            marks.append({"shape": "bolt", "points": "742,2 732,20 741,20 730,40 754,15 744,15 752,2"})
    elif kind == "snow":
        for _ in range(26):
            marks.append({"shape": "flake", "x": rng.randint(300, 790), "y": rng.randint(5, 37), "r": rng.choice((2, 3, 3.5))})
    elif kind == "fog":
        for index in range(3):
            y = 10 + index * 11
            marks.append({"shape": "wave", "d": " ".join(
                f"{'M' if step == 0 else 'L'}{300 + step * 20},{y + 3 * math.sin(step * 0.9 + index):.1f}"
                for step in range(26))})
    return {"kind": kind, "marks": marks}
