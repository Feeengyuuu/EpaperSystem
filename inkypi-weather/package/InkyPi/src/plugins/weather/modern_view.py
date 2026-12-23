"""What the modern Weather page shows, computed from the template parameters.

The page is a tall scene of the bay under today's sky at the left, with the temperature and the
sun's (or the moon's) place over it, and the day's answers, hours, week and readings at the right.
Everything drawn as a gauge or chart is worked out here in page pixels, so the browser only lays
out text and inline SVG. Labels are Chinese; values keep the provider's units.
"""

from __future__ import annotations

import math
import os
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
# The left panel's pictures (art/<name>.jpg): three friends of the bay living through each scene.
# Those most often seen have a second picture for every other day, and by day a heatwave, a strong
# wind and bad air have their own.
PAIRED_PICTURES = {"clear-day", "clear-night", "cloudy-day", "rain"}
DAY_PICTURES = {"smog", "hot", "windy"}
# The right side's bands from the top, each on its own quiet picture (art/bands/<name>-<day|night>.png).
BANDS = ("advice", "hours", "week", "readings")
# Each condition's icon (art/sky/<name>.png, one generated set), and the ones drawn for the night.
SKY_ICONS = {
    "01": "clear", "02": "partly-cloudy", "022": "mostly-clear", "03": "partly-cloudy", "04": "overcast",
    "09": "heavy-rain", "10": "shower", "11": "thunder", "13": "heavy-snow", "48": "fog", "50": "fog",
    "51": "drizzle", "53": "rain", "56": "freezing-rain", "57": "freezing-rain", "71": "snow",
    "73": "heavy-snow", "77": "snow",
}
SKY_NIGHT_ICONS = {"clear": "clear-night", "mostly-clear": "mostly-clear-night", "partly-cloudy": "mostly-clear-night",
                   "shower": "shower-night"}
WINDY_FORCE, HOT_CELSIUS = 6, 32
SNOW_CODES = {"13", "71", "73", "77"}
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
NOWCAST_BAR_HEIGHT = 14
UV_BANDS = ((3, "弱", "#2e9e5b"), (6, "中等", "#f2b705"), (8, "强", "#e8701a"), (11, "很强", "#c62828"),
            (math.inf, "极强", "#7b1fa2"))
MOON_NAMES = {"newmoon": "新月", "waxingcrescent": "蛾眉月", "firstquarter": "上弦月", "waxinggibbous": "盈凸月",
              "fullmoon": "满月", "waninggibbous": "亏凸月", "lastquarter": "下弦月", "waningcrescent": "残月"}
# The 24-hour chart's drawing box (page pixels), the curve's band within it and the rows below.
# The row names stand left of CHART_LEFT; the first hour's column is centred on FIRST_HOUR_X.
CHART_WIDTH, CHART_LEFT, FIRST_HOUR_X, CHART_PAD_RIGHT = 480, 44, 70, 4
CURVE_TOP, CURVE_BOTTOM = 21, 50
RAIN_BASE, RAIN_HEIGHT = 72, 18
# With no rain in the 24 hours the curve takes the rain bars' band too.
DRY_CURVE_BOTTOM = 68
LABEL_STEP = 3
# The days' columns: a day's range bar moves within this many pixels, never shorter than MIN_BAR.
WEEK_BAR_SPAN, WEEK_MIN_BAR = 20, 7
# Today and the days after it, under the hours' columns.
WEEK_DAYS = 8
# From this chance in any hour the page no longer says the 24 hours are dry.
SLIGHT_RAIN_CHANCE, WET_CHANCE = 20, 40
# A lower chance draws no bar: it would be a hairline.
MIN_BAR_CHANCE = 5
# A drop this large (in Celsius) over the next 12 hours is worth saying.
COOLING_TIP_C = 6
# The left panel's sky (page pixels): the sun and the moon ride this half ellipse above the horizon.
SKY_CENTRE, SKY_HORIZON, SKY_RADIUS = 148, 304, (118, 48)
# What to wear by the feel in Celsius: below the limit, its words and icon (art/life/).
CLOTHES = ((5, "羽绒服", "puffer"), (10, "厚外套", "coat"), (16, "夹克卫衣", "hoodie"), (22, "薄外套", "shirt"),
           (math.inf, "短袖", "tee"))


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
    current = _number(params.get("current_temperature"))
    units = str(params.get("units") or "metric")
    hourly = _hourly(params.get("hourly_forecast") or [], now, params.get("astronomy"), current, units)
    feels = _number(params.get("feels_like"))
    forecast = list(params.get("forecast") or [])
    today = forecast[0] if forecast else {}
    view = {
        "date": f"{now.month}月{now.day}日 周{WEEKDAY_NAMES[now.weekday()]}",
        "updated": str(params.get("last_refresh_time") or "")[-5:],
        "condition": condition,
        "scene": scene,
        "high": today.get("high"),
        "low": today.get("low"),
        "sun": sun,
        "moon": _moon(today),
        "wind": _wind(points.get("Wind"), units, today),
        "aqi": _aqi(points.get("Air Quality")),
        "uv": _uv(points.get("UV Index"), today),
        "nowcast": _nowcast(params.get("nowcast"), units),
        "humidity": _humidity(points.get("Humidity")),
        "pressure": _pressure(points.get("Pressure")),
        "visibility": _visibility(points.get("Visibility")),
        "hourly": hourly,
        "week": _week(forecast[:WEEK_DAYS], units),
    }
    celsius = _celsius(feels, units)
    # The table's rows: only those the provider gives, and the amounts only when rain is due.
    view["week_rows"] = {row: any(day[row] for day in view["week"]) for row in ("chance", "amount", "wind", "uv")}
    view["rain_unit"] = "in" if units == "imperial" else "mm"
    view["best"] = _best_window(hourly, units)
    view["scene_image"] = _art_path(art_dir, f"{_picture(view, scene, celsius, params.get('condition_id'), now)}.jpg")
    view["indices"] = _life_indices(view, scene, celsius, forecast[1:3])
    view["advice"] = [_wear(params.get("feels_like"), celsius, units, hourly, current),
                      _carry(view["nowcast"], hourly, code),
                      _plans(view, scene, celsius)]
    for advice in view["advice"]:
        advice["image"] = (_art_path(art_dir, "life", f"{advice['icon']}.png")
                           or _art_path(art_dir, "sky", f"{advice['icon']}.png"))
    for point in hourly.get("points") or []:
        point["icon"] = _sky_icon(art_dir, point["icon"], point["night"])
    for day in view["week"]:
        day["icon"] = _sky_icon(art_dir, day["icon"], False)
    view["bands"] = {name: {part: _art_path(art_dir, "bands", f"{name}-{part}.png") for part in ("day", "night")}
                     for name in BANDS}
    view["place_mark"] = _place_mark(art_dir, params.get("title"))
    return view


# Current conditions ----------------------------------------------------------------

def _icon_code(path):
    name = os.path.basename(str(path or "")).split(".")[0]
    return re.sub(r"[dn]$", "", name)


def _picture(view, scene, celsius, condition_id, now):
    """The panel's picture for the scene: the air, the heat or the wind when it is what the day is about."""
    if scene == "fog" and condition_id in MURKY_AIR:
        return "windy" if condition_id in (771, 781) else "smog"
    if scene in ("clear-day", "cloudy-day"):
        if ((view.get("aqi") or {}).get("level") or 0) >= 2:
            return "smog"
        if celsius is not None and celsius >= HOT_CELSIUS:
            return "hot"
        if ((view.get("wind") or {}).get("force") or 0) >= WINDY_FORCE:
            return "windy"
    return f"{scene}-2" if scene in PAIRED_PICTURES and now.toordinal() % 2 else scene


def _art_path(art_dir, *parts):
    """The art file with forward slashes (as an svg image reference needs them), or ""."""
    path = os.path.join(art_dir, *parts) if art_dir else ""
    return path.replace("\\", "/") if path and os.path.isfile(path) else ""


def _place_mark(art_dir, title):
    """The place's own wordmark in light lettering, for the scene behind it
    (art/place/<place>-night.png, "Fremont, California" -> fremont-california); "" to set the
    title in type."""
    slug = re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-")
    return _art_path(art_dir, "place", f"{slug}-night.png") if slug else ""


def _sky_icon(art_dir, provider_icon, night):
    """The page's own icon for a provider icon's condition, or that icon where it has none."""
    name = SKY_ICONS.get(_icon_code(provider_icon), "")
    if night:
        name = SKY_NIGHT_ICONS.get(name, name)
    return (_art_path(art_dir, "sky", f"{name}.png") if name else "") or str(provider_icon or "").replace("\\", "/")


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


# The day's answers -----------------------------------------------------------------
# Three things to know before going out, each an icon, a few large words and a small line.

def _wear(feels_like, celsius, units, hourly, current):
    """What to wear for the feel now, and how cold it gets when it falls a lot."""
    _limit, words, icon = next((row for row in CLOTHES if celsius is not None and celsius < row[0]), CLOTHES[-1])
    if celsius is None:
        words = "看体感穿衣"
    feel = f"体感 {feels_like}" + ("" if units == "standard" else "°") if celsius is not None else ""
    return {"icon": icon, "title": words, "detail": _cooling(hourly, current, units) or feel}


def _carry(nowcast, hourly, code):
    """Whether to take an umbrella: the next two hours' rain in 15-minute bars when some is due,
    else when it may start in the next 24 hours, its highest chance, or that none is due."""
    points = hourly.get("points") or []
    if nowcast:
        return {"icon": "umbrella", "title": nowcast["headline"], "detail": nowcast["chance"], "bars": nowcast["bars"]}
    wet = next((point for point in points if point["rain_chance"] >= WET_CHANCE), None)
    if wet:
        sky = "雪" if _icon_code(wet["icon"]) in SNOW_CODES else "雨"
        when = f"现在有{sky}" if wet is points[0] else f"{wet['when']} 起"
        return {"icon": "umbrella", "title": "下雪带伞" if sky == "雪" else "记得带伞", "detail": f"{when} {wet['rain_chance']}%"}
    chance = max([point["rain_chance"] for point in points] or [0])
    if CONDITIONS.get(code, ("", ""))[1] in ("rain", "thunder", "snow"):
        return {"icon": "umbrella", "title": "记得带伞", "detail": "现在还在下"}
    if chance >= SLIGHT_RAIN_CHANCE:
        return {"icon": "umbrella-closed", "title": "不用带伞", "detail": f"降雨最高 {chance}%"}
    return {"icon": "umbrella-closed", "title": "不用带伞", "detail": "24 小时无雨" if points else ""}


def _plans(view, scene, celsius):
    """What the day suits; a hazard now (storm, bad air, fog, strong sun or wind, heat) comes first,
    and at night the coming day's best hours take the place of what is over."""
    good = sorted((index for index in view["indices"] if index["stars"] >= 4), key=lambda index: -index["stars"])
    poor = [index["name"] for index in view["indices"] if index["stars"] <= 2]
    avoid = "不宜" + "、".join(poor[:2]) if poor else ""
    hazard = _hazard(view, scene, celsius)
    if hazard:
        icon, title, detail = hazard
        return {"icon": icon, "title": title, "detail": avoid or detail}
    if (view.get("sun") or {}).get("night"):
        best = view.get("best") or {}
        if best:
            return {"icon": "outdoor", "title": "明天出门好" if best["day"] else "白天出门好",
                    "detail": f"{best['start']}–{best['end']}"}
        return {"icon": "home", "title": "适合待在家", "detail": avoid}
    if good:
        return {"icon": good[0]["icon"], "title": "适合" + "、".join(index["name"] for index in good[:2]),
                "detail": avoid or "出门正好"}
    return {"icon": "home", "title": "适合待在家", "detail": avoid}


def _hazard(view, scene, celsius):
    """(icon, words, small line) of the first thing to watch out for now, or None."""
    night = bool((view.get("sun") or {}).get("night"))
    uv = _number((view.get("uv") or {}).get("value")) or 0
    aqi = view.get("aqi") or {}
    force = (view.get("wind") or {}).get("force") or 0
    if scene == "thunder":
        return "thunder", "打雷别外出", "待在室内"
    if (aqi.get("level") or 0) >= 2:
        return "mask", "关好门窗", f"AQI {aqi['value']}"
    if scene == "snow":
        return "snow", "小心路滑", "地面有雪"
    if scene == "fog" and view.get("condition") not in MURKY_AIR.values():
        return "fog", "慢点开车", "雾大看不远"
    if uv >= 6 and not night:
        return "sun-care", "注意防晒", "紫外线强"
    if force >= WINDY_FORCE:
        return "wind", "风大小心", (view.get("wind") or {}).get("sign", "")
    if celsius is not None and celsius >= HOT_CELSIUS:
        return "water", "多喝水避暑", "天气很热"
    return None


def _cooling(hourly, current, units):
    """"夜间低至 8°" when the next 12 hours fall COOLING_TIP_C or more below now, else "".

    The lead names the part of the day in four characters, so it fits under the coat.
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
    """Today's sunrise and sunset, daylight length, and the sun's (at night the moon's) place
    on the panel's arc."""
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
    # What comes next: today's sunset, or the next sunrise. At night the moon rides the arc
    # from the last sunset to that sunrise.
    if not night:
        target, label = sunset, "距日落"
    else:
        target = sunrise if local_now < sunrise else sunrise + timedelta(days=1)
        label = "距日出"
        dusk = sunset if local_now >= sunrise else sunset - timedelta(days=1)
        progress = (local_now - dusk).total_seconds() / max(1.0, (target - dusk).total_seconds())
    progress = max(0.0, min(1.0, progress))
    minutes, left = int(span // 60), max(0, int((target - local_now).total_seconds() // 60))
    angle, (rx, ry) = math.pi * (1 - progress), SKY_RADIUS
    x, y = round(SKY_CENTRE + rx * math.cos(angle), 1), round(SKY_HORIZON - ry * math.sin(angle), 1)
    start, end = SKY_CENTRE - rx, SKY_CENTRE + rx
    return {
        "rise": sunrise.strftime("%H:%M"), "set": sunset.strftime("%H:%M"),
        "daylight": f"{minutes // 60}小时{minutes % 60:02d}分",
        "night": night, "progress": progress, "x": x, "y": y,
        # The way travelled and the way to come, meeting at the disc.
        "travelled": f"M{start},{SKY_HORIZON} A{rx},{ry} 0 0,1 {x},{y}",
        "ahead": f"M{x},{y} A{rx},{ry} 0 0,1 {end},{SKY_HORIZON}",
        "countdown": f"{label} {left // 60}小时{left % 60:02d}分" if left >= 60 else f"{label} {left}分钟",
    }


def _moon(today):
    icon = os.path.basename(str((today or {}).get("moon_phase_icon") or "")).split(".")[0]
    name = MOON_NAMES.get(icon, "")
    return {"name": name, "icon": (today or {}).get("moon_phase_icon") or "",
            "percent": (today or {}).get("moon_phase_pct")} if name else {}


def _speed_text(speed):
    return f"{speed:.1f}".rstrip("0").rstrip(".") if speed < 10 else f"{speed:.0f}"


def _breeze(speed, degrees, units):
    """A wind as its Beaufort force and the way its arrow points: where it blows to. {} without a speed."""
    speed = _number(speed)
    if speed is None:
        return {}
    metres = speed * 0.44704 if units == "imperial" else speed
    force = next((index for index, limit in enumerate(BEAUFORT_MS) if metres < limit), 12)
    return {"force": force, "heading": round(((_number(degrees) or 0.0) + 180) % 360)}


def _wind(point, units, today=None):
    point = point or {}
    speed = _number(point.get("measurement"))
    if speed is None:
        return {}
    degrees = _number(point.get("degrees")) or 0.0
    breeze = _breeze(speed, degrees, units)
    force = breeze["force"]
    direction = WIND_DIRECTIONS[int(((degrees % 360) + 22.5) // 45) % 8]
    gust = _number((today or {}).get("gust_max"))
    return {
        "speed": _speed_text(speed),
        # Today's strongest gust, in the same unit as the wind.
        "gust": _speed_text(gust) if gust is not None and gust > 0 else "",
        "unit": point.get("unit") or "",
        "heading": breeze["heading"],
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
        "means": AQI_LABELS[level] if len(AQI_LABELS[level]) > 5 else f"空气{AQI_LABELS[level]}",
        "colour": AQI_COLOURS[level],
        "main": POLLUTANTS.get(dominant, ""),
        "needle_x": round(20 + 11 * math.cos(angle), 1),
        "needle_y": round(27 - 11 * math.sin(angle), 1),
        "segments": [_arc_segment(20, 27, 16, index / bands, (index + 1) / bands, AQI_COLOURS[index])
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
    label, colour = next((label, colour) for limit, label, colour in UV_BANDS if value < limit)
    peak = _number((today or {}).get("uv_max"))
    return {"value": f"{value:.0f}" if value >= 1 or value == 0 else f"{value:.1f}", "label": label,
            "colour": colour, "share": round(min(1.0, value / 11), 3),
            # Today's peak, said once it is above the reading now.
            "peak": f"{peak:.0f}" if peak is not None and peak >= value + 0.5 else ""}


def _nowcast(steps, units):
    """The next two hours of rain in 15-minute bars, or {} when none is likely.

    Each bar's height is the chance and its shade the amount; the words say when rain starts
    or stops ("16:45 起有雨", "17:30 雨停") and the two hours' top chance.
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
        headline = f"{stop} 雨停" if stop else "雨下个不停"
    elif any(wet):
        headline = f"{rows[wet.index(True)]['time']} 起有雨"
    else:
        headline = "或有小雨"
    width, gap = 5, 2
    bars = []
    for index, row in enumerate(rows[:8]):
        height = max(2.0, row["chance"] / 100 * NOWCAST_BAR_HEIGHT)
        shade = "heavy" if row["mm"] >= 1.0 else "rain" if row["mm"] >= NOWCAST_WET_MM else "light"
        bars.append({"x": index * (width + gap), "y": round(NOWCAST_BAR_HEIGHT - height, 1), "width": width,
                     "height": round(height, 1), "shade": shade})
    return {"headline": headline, "chance": f"{top}%", "bars": bars}


def _humidity(point):
    value = _number((point or {}).get("measurement"))
    if value is None:
        return {}
    feel = "干燥" if value < 30 else "舒适" if value <= 65 else "潮湿"
    return {"value": int(round(value)), "feel": feel, "fill": round(max(0.0, min(100.0, value)), 1)}


def _visibility(point):
    """Visibility in whole kilometres or miles from 10 up ("≥32.9" reads "≥33"), and how far that is."""
    plain = _plain(point)
    number = _number(plain.get("value"))
    if number is None:
        return {}
    if number >= 10:
        plain["value"] = ("≥" if str(plain["value"]).startswith("≥") else "") + f"{number:.0f}"
    metres = number * {"km": 1000, "mi": 1609.34, "m": 1}.get(str(plain["unit"]).lower(), 1000)
    plain["name"] = "能见度" + ("很差" if metres < 1000 else "较差" if metres < 4000 else "一般" if metres < 9000 else "很好")
    return plain


def _pressure(point):
    plain = _plain(point)
    number = _number(plain.get("value"))
    if number is None:
        return {}
    known = str(plain["unit"]).lower() == "hpa"
    plain["name"] = "气压" + (("偏低" if number < 1005 else "偏高" if number > 1022 else "正常") if known else "")
    # Its hand on a dial from 980 to 1050 hPa, straight up in the middle.
    plain["turn"] = round(max(-120.0, min(120.0, (number - 1015) / 35 * 120))) if known else 0
    return plain


def _plain(point):
    point = point or {}
    value = point.get("measurement")
    if value in (None, "N/A"):
        return {}
    return {"value": value, "unit": point.get("unit") or ""}


# 24 hours -----------------------------------------------------------------------------

def _hourly(rows, now, astronomy, current=None, units="metric"):
    """The next 24 hours as chart points; the first is now, so it takes the reading shown large."""
    rows = [row for row in rows if _number(row.get("temperature")) is not None][:24]
    if len(rows) < 2:
        return {}
    temps = [_number(row.get("temperature")) for row in rows]
    if current is not None:
        temps[0] = current
    chances = [int(round(max(0.0, min(1.0, _number(row.get("precipitation")) or 0.0)) * 100)) for row in rows]
    low, high = min(temps), max(temps)
    span = max(1.0, high - low)
    bottom = CURVE_BOTTOM if max(chances) >= MIN_BAR_CHANCE else DRY_CURVE_BOTTOM
    step = (CHART_WIDTH - CHART_PAD_RIGHT - FIRST_HOUR_X) / (len(rows) - 1)
    sunrise, sunset = _sun_times(astronomy)
    start = now.replace(minute=0, second=0, microsecond=0)
    points, tomorrow = [], False
    for index, (row, temp, chance, day) in enumerate(zip(rows, temps, chances, _day_offsets(rows, start))):
        x = FIRST_HOUR_X + index * step
        y = bottom - (temp - low) / span * (bottom - CURVE_TOP)
        moment = start + timedelta(hours=index)
        time = str(row.get("time") or "")
        night = _is_night(moment, sunrise, sunset)
        label = index % LABEL_STEP == 0
        axis = "现在" if index == 0 else time
        if label and index and day and not tomorrow:  # the first hour shown of the next day says so
            axis, tomorrow = f"明天 {time}", True
        points.append({
            "x": round(x, 1), "y": round(y, 1), "temperature": int(round(temp)),
            "time": time, "when": f"明天 {time}" if day == 1 else time,
            "icon": str(row.get("icon") or ""),
            "rain_chance": chance, "rain_height": round(chance / 100 * RAIN_HEIGHT, 1) if chance >= MIN_BAR_CHANCE else 0,
            "night": night, "label": label, "axis": axis,
            "wind": _breeze(row.get("wind_speed"), row.get("wind_degrees"), units),
        })
    path = _smooth_path([(point["x"], point["y"]) for point in points])
    return {
        "width": CHART_WIDTH, "left": CHART_LEFT, "path": path, "points": points,
        "windy": any(point["wind"] for point in points),
        "night_bands": _night_bands(points, step, CHART_WIDTH), "bar_width": round(max(2.0, step * 0.62), 1),
        "rain_base": RAIN_BASE, "curve_top": CURVE_TOP, "curve_bottom": bottom,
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
    """The night hours' spans on the chart's daylight strip; a night at either end reaches its edge."""
    bands, start, end = [], None, float(CHART_LEFT)
    last = len(points) - 1
    for index, point in enumerate(points + [None]):
        if point is not None and point["night"]:
            if start is None:
                start = float(CHART_LEFT) if index == 0 else point["x"] - step / 2
            end = float(width) if index == last else point["x"] + step / 2
        elif start is not None:
            bands.append({"x": round(start, 1), "width": round(end - start, 1)})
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

def _week(days, units):
    """Today and the days after it as the table's columns."""
    days = [day for day in days if _number(day.get("high")) is not None and _number(day.get("low")) is not None]
    if not days:
        return []
    low = min(_number(day["low"]) for day in days)
    high = max(_number(day["high"]) for day in days)
    span = max(1.0, high - low)
    week = []
    for index, day in enumerate(days):
        # Pixels from the span's top to the day's high, and the bar down to its low.
        top = (high - _number(day["high"])) / span * WEEK_BAR_SPAN
        bar = max(WEEK_MIN_BAR, (_number(day["high"]) - _number(day["low"])) / span * WEEK_BAR_SPAN)
        chance, amount, uv = (_number(day.get(key)) for key in ("rain_chance", "rain_amount", "uv_max"))
        week.append({
            "name": ("今天", "明天")[index] if index < 2 else WEEKDAYS.get(str(day.get("day")), str(day.get("day") or "")),
            "icon": day.get("icon") or "", "high": day.get("high"), "low": day.get("low"),
            "bar_top": round(min(top, WEEK_BAR_SPAN - bar), 1), "bar_height": round(bar, 1),
            "chance": f"{chance:.0f}%" if chance is not None else "",
            "amount": _amount_text(amount, units),
            "wind": _breeze(day.get("wind_speed"), day.get("wind_degrees"), units),
            "uv": _uv({"measurement": uv}),
        })
    return week


def _amount_text(amount, units):
    """A day's rain ("0.4", "12"), "" for less than a gauge shows."""
    if amount is None or amount < (0.01 if units == "imperial" else 0.1):
        return ""
    return f"{amount:.2f}" if units == "imperial" else f"{amount:.0f}" if amount >= 10 else f"{amount:.1f}"


# What the day suits: activity ratings and the best hours out ------------------------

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
    start, end = max(CHART_LEFT, best[0]["x"] - step / 2), min(CHART_WIDTH, best[-1]["x"] + step / 2)
    return {"start": best[0]["time"], "end": best[-1]["time"],
            "day": "明天 " if best[0]["when"] != best[0]["time"] else "",
            "x": round(start, 1), "width": round(end - start, 1)}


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
