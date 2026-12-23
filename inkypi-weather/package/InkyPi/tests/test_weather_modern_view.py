import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.weather import modern_view  # noqa: E402
from plugins.weather.modern_view import build_view  # noqa: E402
from plugins.weather.weather import Weather  # noqa: E402

LA = pytz.timezone("America/Los_Angeles")
ART_DIR = Path(__file__).resolve().parents[1] / "src" / "plugins" / "weather" / "art"


def _params(now, *, rain=0.0, icon="01d", aqi_level=1, feels="9"):
    sunrise = now.replace(hour=7, minute=25)
    sunset = now.replace(hour=18, minute=18)
    hourly = []
    for index in range(24):
        moment = now.replace(minute=0) + timedelta(hours=index)
        hourly.append({"time": moment.strftime("%H:%M"), "temperature": 10 + (index % 12),
                       "precipitation": rain if index == 5 else 0.0, "rain": 0.0, "icon": f"icons/{icon}.png"})
    forecast = [{"day": day, "high": 20 + index, "low": 8 + index, "icon": "icons/04d.png",
                 "moon_phase_pct": "97", "moon_phase_icon": "icons/waxinggibbous.png"}
                for index, day in enumerate(("Sat", "Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"))]
    return {
        "title": "Fremont", "current_day_icon": f"icons/{icon}.png", "current_temperature": "11",
        "feels_like": feels, "temperature_unit": "°C", "units": "metric", "last_refresh_time": "2026-10-24 08:42",
        "astronomy": {"sunrise": sunrise.isoformat(), "sunset": sunset.isoformat()},
        "forecast": forecast, "hourly_forecast": hourly,
        "data_points": [
            {"label": "Wind", "measurement": 4.2, "unit": "m/s", "degrees": 225},
            {"label": "Humidity", "measurement": 55, "unit": "%"},
            {"label": "Pressure", "measurement": 1014, "unit": "hPa"},
            {"label": "UV Index", "measurement": 6.4, "unit": ""},
            {"label": "Visibility", "measurement": "≥10.0", "unit": "km"},
            {"label": "Air Quality", "measurement": (25, 62, 128, 172, 240, 340)[aqi_level], "unit": "Moderate",
             "level": aqi_level, "scale": "us", "pollutants": {"pm2_5": 62, "o3": 30}, "dominant": "pm2_5"},
        ],
    }


def _html(params, view, **settings):
    return Weather({"id": "weather"}).env.get_template("weather_modern.html").render(
        **params, view=view, width=800, height=480, theme={"mode": "day", "css": {}},
        plugin_settings=settings, style_sheets=[], font_faces=[])


def _words(view):
    return [(item["icon"], item["title"], item["detail"]) for item in view["advice"]]


def test_view_reads_conditions_answers_and_gauges():
    now = LA.localize(datetime(2026, 10, 24, 12, 50))
    view = build_view(_params(now), now, art_dir=str(ART_DIR))

    assert view["date"] == "10月24日 周六"
    assert view["condition"] == "晴" and view["scene"] == "clear-day"
    assert view["scene_image"].endswith("art/clear-day-2.jpg") and "\\" not in view["scene_image"]
    # What to wear, whether to carry an umbrella, and the strong sun before what the day suits.
    assert _words(view) == [("coat", "厚外套", "体感 9°"), ("umbrella-closed", "不用带伞", "24 小时无雨"),
                            ("sun-care", "注意防晒", "紫外线强")]
    assert view["wind"]["name"] == "西南风 3 级" and view["wind"]["heading"] == 45
    assert view["aqi"]["value"] == 62 and view["aqi"]["main"] == "PM2.5" and view["aqi"]["means"] == "空气中等"
    # One band per US category.
    assert len(view["aqi"]["segments"]) == 6
    assert view["uv"]["label"] == "强" and 0 < view["uv"]["share"] < 1
    assert view["humidity"] == {"value": 55, "feel": "舒适", "fill": 55.0}
    assert view["pressure"]["name"] == "气压正常" and view["visibility"]["name"] == "能见度很好"
    assert 0.4 < view["sun"]["progress"] < 0.6 and not view["sun"]["night"]
    assert view["sun"]["daylight"] == "10小时53分"


def test_rain_ahead_says_when_to_carry_an_umbrella():
    now = LA.localize(datetime(2026, 10, 24, 12, 0))
    view = build_view(_params(now, rain=0.6, icon="10d"), now)

    assert _words(view)[1] == ("umbrella", "记得带伞", "17:00 起 60%")
    assert view["scene"] == "rain"
    assert any(point["rain_height"] > 0 for point in view["hourly"]["points"])

    late = LA.localize(datetime(2026, 10, 24, 20, 0))
    assert _words(build_view(_params(late, rain=0.6), late))[1][2] == "明天 01:00 起 60%"
    snow = build_view(_params(now, rain=0.6, icon="73d"), now)
    assert _words(snow)[1][:2] == ("umbrella", "下雪带伞") and _words(snow)[2][:2] == ("snow", "小心路滑")


def test_the_sun_by_day_and_the_moon_by_night_ride_the_panels_arc():
    def sun(*moment):
        now = LA.localize(datetime(*moment))
        return build_view(_params(now), now)["sun"]

    morning, noon, evening = sun(2026, 10, 24, 7, 30), sun(2026, 10, 24, 12, 52), sun(2026, 10, 24, 18, 10)
    assert morning["x"] < noon["x"] < evening["x"]
    assert noon["y"] < morning["y"] <= modern_view.SKY_HORIZON and noon["y"] < evening["y"]
    # At night the way runs from the last sunset to the coming sunrise, across midnight.
    dusk, small_hours = sun(2026, 10, 24, 18, 40), sun(2026, 10, 25, 6, 40)
    assert dusk["night"] and small_hours["night"] and dusk["progress"] < 0.1 and small_hours["progress"] > 0.9
    assert dusk["travelled"].endswith(f"{dusk['x']},{dusk['y']}") and dusk["ahead"].startswith(f"M{dusk['x']},{dusk['y']}")
    assert modern_view._sun(None, LA.localize(datetime(2026, 10, 24))) == {"night": False}


def test_night_uses_the_night_scene_the_moon_and_night_icons():
    now = LA.localize(datetime(2026, 10, 24, 21, 0))
    params = _params(now, icon="02n")
    view = build_view(params, now, art_dir=str(ART_DIR))

    assert view["sun"]["night"] is True
    assert view["scene"] == "cloudy-night" and view["scene_image"].endswith("art/cloudy-night.jpg")
    assert view["moon"]["name"] == "盈凸月"
    points, bands = view["hourly"]["points"], view["hourly"]["night_bands"]
    assert bands and bands[0]["x"] == modern_view.CHART_LEFT
    # Night from 21:00 until the next sunrise at 07:25, then day.
    assert points[0]["night"] and not points[12]["night"]
    assert points[0]["icon"].endswith("sky/mostly-clear-night.png") and points[12]["icon"].endswith("sky/partly-cloudy.png")
    html = _html(params, view)
    assert "waxinggibbous.png" in html and "盈凸月" in html and "距日出" in html


def test_hourly_curve_and_week_bars_stay_in_their_boxes():
    now = LA.localize(datetime(2026, 10, 24, 9, 0))
    view = build_view(_params(now), now)
    hourly = view["hourly"]

    assert hourly["path"].startswith("M") and hourly["path"].count("C") == 23
    # A dry day lets the curve take the rain bars' band as well.
    assert hourly["curve_bottom"] == modern_view.DRY_CURVE_BOTTOM
    for point in hourly["points"]:
        assert modern_view.CHART_LEFT < point["x"] <= hourly["width"]
        assert modern_view.CURVE_TOP <= point["y"] <= hourly["curve_bottom"]
    assert build_view(_params(now, rain=0.5), now)["hourly"]["curve_bottom"] == modern_view.CURVE_BOTTOM
    assert [point["label"] for point in hourly["points"][:4]] == [True, False, False, True]
    # The first hour is now: it carries the reading shown large, not the forecast's.
    assert hourly["points"][0]["temperature"] == 11 and hourly["points"][0]["axis"] == "现在"
    week = view["week"]
    assert [day["name"] for day in week[:3]] == ["今天", "明天", "周一"] and len(week) == 8
    for day in week:
        assert day["bar_top"] >= 0 and day["bar_height"] >= modern_view.WEEK_MIN_BAR
        assert day["bar_top"] + day["bar_height"] <= modern_view.WEEK_BAR_SPAN + 0.1


def test_every_scene_and_icon_is_installed_with_its_record():
    import hashlib
    import json

    record = json.loads((ART_DIR / "art.source.json").read_text(encoding="utf-8"))["assets"]
    scenes = {f"{scene}-{part}" if scene in modern_view.SCENES_WITH_NIGHT else scene
              for _label, scene in modern_view.CONDITIONS.values() for part in ("day", "night")}
    skies = set(modern_view.SKY_ICONS.values()) | set(modern_view.SKY_NIGHT_ICONS.values())
    life = {icon for _limit, _words, icon in modern_view.CLOTHES}
    life |= {"umbrella", "umbrella-closed", "run", "laundry", "car", "outdoor", "home", "mask", "wind", "water", "sun-care"}
    files = {f"{name}.jpg" for name in scenes} | {f"sky/{name}.png" for name in skies} | {f"life/{name}.png" for name in life}
    files |= {f"{name}-2.jpg" for name in modern_view.PAIRED_PICTURES} | {f"{name}.jpg" for name in modern_view.DAY_PICTURES}
    files |= {f"bands/{name}-{part}.png" for name in modern_view.BANDS for part in ("day", "night")}
    assert files == set(record)
    assert set(modern_view.SKY_ICONS) == set(modern_view.CONDITIONS)
    for name in files:
        assert hashlib.sha256((ART_DIR / name).read_bytes()).hexdigest() == record[name]["sha256"], name


def test_modern_template_renders_every_section():
    now = LA.localize(datetime(2026, 10, 24, 12, 50))
    params = _params(now)
    html = _html(params, build_view(params, now, art_dir=str(ART_DIR)), displayRefreshTime="true")

    for text in ("07:25", "18:18", "距日落", "西南风 3 级", "空气中等", "紫外线强", "湿度舒适", "能见度很好", "气压正常", ">24<", ">小时<",
                 "未来<br>8 天", "厚外套", "08:42", "scale(1.0)", "art/clear-day-2.jpg", "art/life/coat.png", "art/sky/clear.png"):
        assert text in html, text
    # Microsoft YaHei Bold draws U+00B7 as a box in Chromium.
    assert "·" not in html
    assert "08:42" not in _html(params, build_view(params, now))


def test_the_page_stands_without_the_readings_a_provider_leaves_out():
    now = LA.localize(datetime(2026, 10, 24, 12, 50))
    params = {**_params(now), "data_points": [], "hourly_forecast": [], "forecast": [], "astronomy": None, "feels_like": None}
    view = build_view(params, now, art_dir=str(ART_DIR))
    html = _html(params, view)
    assert "mw-reading" not in html.split("<main", 1)[1].replace("mw-readings", "") and 'class="mw-sky"' not in html
    assert view["advice"][1]["detail"] == ""


def test_the_day_suits_what_its_ratings_say():
    now = LA.localize(datetime(2026, 10, 24, 9, 0))
    params = _params(now, feels="20")
    params["data_points"][3]["measurement"] = 2
    sunny = build_view(params, now, art_dir=str(ART_DIR))
    assert [index["name"] for index in sunny["indices"]] == ["跑步", "晾晒", "洗车", "户外"]
    assert all(1 <= index["stars"] <= 5 for index in sunny["indices"])
    assert _words(sunny)[2] == ("laundry", "适合晾晒、洗车", "出门正好")
    assert sunny["best"] and sunny["best"]["width"] > 0

    rainy = build_view(_params(now, rain=0.7, icon="10d"), now, art_dir=str(ART_DIR))
    assert next(index for index in rainy["indices"] if index["name"] == "晾晒")["stars"] == 1
    assert _words(build_view(_params(now, icon="11d"), now))[2][:2] == ("thunder", "打雷别外出")
    late = LA.localize(datetime(2026, 10, 24, 22, 30))
    night = build_view(_params(late, icon="01n", feels="3"), late, art_dir=str(ART_DIR))
    assert _words(night)[2][:2] == ("outdoor", "明天出门好") and _words(night)[2][2].endswith(night["best"]["end"])
    cold = _params(late, icon="01n", feels="3")
    cold["hourly_forecast"] = [dict(row, temperature=2) for row in cold["hourly_forecast"]]
    assert _words(build_view(cold, late))[2] == ("home", "适合待在家", "不宜跑步、晾晒")
    assert night["sun"]["countdown"].startswith("距日出 8小时")


def test_an_evening_view_names_tomorrows_hours_as_tomorrow():
    now = LA.localize(datetime(2026, 10, 24, 17, 42))
    params = _params(now)
    params["current_temperature"] = "20"
    params["data_points"][3]["measurement"] = 0.4
    view = build_view(params, now, art_dir=str(ART_DIR))

    # Tomorrow's 09:00-16:00 is the best time out, said as tomorrow's.
    assert (view["best"]["day"], view["best"]["start"], view["best"]["end"]) == ("明天 ", "09:00", "16:00")
    points = view["hourly"]["points"]
    assert points[6]["when"] == "23:00" and points[7]["when"] == "明天 00:00"
    # On the axis the first hour shown of the next day says so, once.
    assert [point["axis"] for point in points if point["label"]][:5] == ["现在", "20:00", "23:00", "明天 02:00", "05:00"]
    # 36 minutes to sunset reads in minutes; a fall to 10° overnight stands under the coat.
    assert view["sun"]["countdown"] == "距日落 36分钟"
    assert view["advice"][0]["detail"] == "夜间低至 10°"
    assert "明天 09:00–16:00 最舒服" in _html(params, view)


def test_wind_visibility_and_pressure_read_plainly():
    now = LA.localize(datetime(2026, 10, 24, 12, 50))
    view = build_view(_params(now), now)
    assert (view["wind"]["beaufort"], view["wind"]["sign"]) == ("微风", "旗帜展开")
    assert view["visibility"]["value"] == "≥10" and view["visibility"]["unit"] == "km"
    assert modern_view._visibility({"measurement": "≥32.9", "unit": "km"})["value"] == "≥33"
    near = modern_view._visibility({"measurement": 6.4, "unit": "mi"})
    assert near["value"] == 6.4 and near["name"] == "能见度很好"
    assert modern_view._visibility({"measurement": 0.4, "unit": "km"})["name"] == "能见度很差"
    assert modern_view._pressure({"measurement": 998, "unit": "hPa"})["name"] == "气压偏低"
    assert modern_view._pressure({"measurement": "N/A", "unit": "hPa"}) == {}


def test_a_place_with_its_own_wordmark_shows_it_over_the_scene():
    now = LA.localize(datetime(2026, 10, 24, 12, 50))
    params = {**_params(now), "title": "Fremont, California"}
    view = build_view(params, now, art_dir=str(ART_DIR))
    assert Path(view["place_mark"]).name == "fremont-california-night.png"
    assert '<div class="mw-place">' not in _html(params, view)
    other = {**params, "title": "Oakland, California"}
    view = build_view(other, now, art_dir=str(ART_DIR))
    assert view["place_mark"] == "" and '<div class="mw-place">Oakland, California</div>' in _html(other, view)


def test_us_aqi_categories_set_the_dial_and_advice():
    now = LA.localize(datetime(2026, 10, 24, 12, 50))
    views = [build_view(_params(now, aqi_level=level), now) for level in range(6)]
    assert [view["aqi"]["label"] for view in views] == ["良好", "中等", "对敏感人群不健康", "不健康", "非常不健康", "危险"]
    assert [view["aqi"]["level"] for view in views] == list(range(6))
    assert views[2]["aqi"]["means"] == "对敏感人群不健康" and views[3]["aqi"]["means"] == "空气不健康"
    assert [_words(view)[2][1] for view in views[1:3]] == ["注意防晒", "关好门窗"]
    # The needle moves with the value inside its band: 128 sits right of 101.
    low = dict(_params(now, aqi_level=2))
    low["data_points"] = [dict(point, measurement=101) if point["label"] == "Air Quality" else point
                          for point in low["data_points"]]
    assert build_view(low, now)["aqi"]["needle_x"] < views[2]["aqi"]["needle_x"]
    runs = [next(index["stars"] for index in view["indices"] if index["name"] == "跑步") for view in views[:3]]
    assert runs[0] > runs[1] > runs[2]


def test_nowcast_shows_only_when_rain_is_likely_within_two_hours():
    now = LA.localize(datetime(2026, 10, 24, 12, 50))
    dry = _params(now)
    dry["nowcast"] = [{"time": f"13:{minute:02d}", "precipitation": 0.0, "chance": 5} for minute in (0, 15, 30, 45)]
    assert build_view(dry, now)["nowcast"] == {}

    times = ["12:45", "13:00", "13:15", "13:30", "13:45", "14:00", "14:15", "14:30"]
    wet = _params(now)
    wet["nowcast"] = [{"time": time, "precipitation": amount, "chance": chance} for time, amount, chance in
                      zip(times, [0, 0, 0.1, 0.4, 1.2, 0.8, 0.3, 0.1], [10, 25, 45, 70, 85, 80, 60, 40])]
    view = build_view(wet, now)
    assert _words(view)[1] == ("umbrella", "13:15 起有雨", "85%")
    bars = view["advice"][1]["bars"]
    assert [bar["shade"] for bar in bars][:5] == ["light", "light", "rain", "rain", "heavy"]
    assert all(0 < bar["height"] <= modern_view.NOWCAST_BAR_HEIGHT and bar["x"] + bar["width"] <= 54 for bar in bars)

    raining = _params(now)
    raining["nowcast"] = [{"time": time, "precipitation": amount, "chance": 90 if amount else 10}
                          for time, amount in zip(times, [0.5, 0.5, 0.2, 0, 0, 0, 0, 0])]
    assert build_view(raining, now)["nowcast"]["headline"] == "13:30 雨停"
    html = _html(wet, view)
    assert "mw-nowcast" in html and "mw-nowcast" not in _html(dry, build_view(dry, now))


def test_daily_peaks_stand_with_the_uv_and_wind_readings():
    now = LA.localize(datetime(2026, 10, 24, 9, 0))
    params = _params(now)
    params["data_points"] = [dict(point, measurement=1.2) if point["label"] == "UV Index" else point
                             for point in params["data_points"]]
    params["forecast"][0].update(uv_max=4.6, gust_max=9.3)
    view = build_view(params, now)
    assert view["uv"]["peak"] == "5" and view["wind"]["gust"] == "9.3"
    assert "阵风 9.3" in _html(params, view)
    plain = build_view(_params(now), now)
    assert plain["uv"]["peak"] == "" and plain["wind"]["gust"] == ""


def test_the_tables_show_rain_wind_and_uv_by_the_hour_and_by_the_day():
    now = LA.localize(datetime(2026, 10, 24, 9, 0))
    params = _params(now, rain=0.6)
    for row in params["hourly_forecast"]:
        row.update(wind_speed=4.2, wind_degrees=225)
    for index, day in enumerate(params["forecast"]):
        day.update(rain_chance=10.0 * index, rain_amount=(0.0, 0.4, 12.3, 0.04)[index % 4], wind_speed=9.0,
                   wind_degrees=0, uv_max=float(index))
    view = build_view(params, now)
    week = view["week"]

    assert view["week_rows"] == {"chance": True, "amount": True, "wind": True, "uv": True}
    assert [day["chance"] for day in week[:3]] == ["0%", "10%", "20%"]
    # Less than a gauge shows is left out; larger falls lose the decimal.
    assert [day["amount"] for day in week[:4]] == ["", "0.4", "12", ""]
    # The arrow points where the wind blows to: south for a north wind.
    assert week[0]["wind"] == {"force": 5, "heading": 180}
    assert [day["uv"]["value"] for day in week[:2]] == ["0", "1"]
    assert view["hourly"]["windy"] and view["hourly"]["points"][0]["wind"] == {"force": 3, "heading": 45}
    html = _html(params, view)
    for text in ("雨量", "紫外线", "12<small>mm</small>", ">3级<", "5级"):
        assert text in html, text
    # The tables carry the wind and the UV index, so their dials go.
    assert html.count('class="mw-reading"') == 4 and "西南风 3 级" not in html

    # Miles an hour and inches read as the same forces and as inches.
    inches = build_view({**params, "units": "imperial"}, now)
    assert inches["week"][0]["wind"]["force"] == 3 and inches["week"][1]["amount"] == "0.40" and inches["rain_unit"] == "in"

    # Without the figures the rows go and the dials stay; a dry week has no amounts.
    plain = _params(now)
    bare = _html(plain, build_view(plain, now))
    assert bare.count('class="mw-reading"') == 6 and "雨量" not in bare and "风力" not in bare
    dry = {**params, "forecast": [dict(day, rain_amount=0.0) for day in params["forecast"]]}
    assert build_view(dry, now)["week_rows"]["amount"] is False


def test_the_picture_follows_the_weather_and_changes_with_the_day():
    def picture(now, condition_id=None, **changes):
        points = changes.pop("points", {})
        params = {**_params(now, **changes), "condition_id": condition_id}
        params["data_points"] = [dict(point, **points.get(point["label"], {})) for point in params["data_points"]]
        return Path(build_view(params, now, art_dir=str(ART_DIR))["scene_image"]).stem

    noon = LA.localize(datetime(2026, 10, 24, 12, 0))
    night = LA.localize(datetime(2026, 10, 24, 22, 0))
    next_day = noon + timedelta(days=1)
    assert {picture(noon), picture(next_day)} == {"clear-day", "clear-day-2"}
    assert {picture(noon, icon="10d"), picture(next_day, icon="10d")} == {"rain", "rain-2"}
    assert picture(noon, icon="73d") == picture(next_day, icon="73d") == "snow"
    # By day the air, then the heat, then the wind takes the picture; at night the night stays.
    gale = {"Wind": {"measurement": 13.0}}
    assert picture(noon, points=gale) == "windy"
    assert picture(noon, points=gale, feels="36") == "hot"
    assert picture(noon, points=gale, feels="36", aqi_level=3) == "smog"
    assert picture(night, points=gale, aqi_level=3).startswith("clear-night")
    assert picture(noon, points=gale, icon="11d") == "thunder"
    # Smoke comes with the fog's icon, a squall too.
    assert picture(noon, 711, icon="50d") == "smog" and picture(noon, 771, icon="50d") == "windy"
    assert picture(noon, 741, icon="50d") == "fog"


def test_each_band_of_the_right_side_lies_on_its_own_picture():
    now = LA.localize(datetime(2026, 10, 24, 12, 50))
    params = _params(now)
    view = build_view(params, now, art_dir=str(ART_DIR))
    html = _html(params, view)
    for name in ("advice", "hours", "week", "readings"):
        assert f"art/bands/{name}-day.png')" in html, name
        assert view["bands"][name]["night"].endswith(f"art/bands/{name}-night.png")
    # Without the art the bands stand on the plain page.
    assert "background-image" not in _html(params, build_view(params, now))


def test_openweather_gives_the_tables_the_same_figures():
    now = LA.localize(datetime(2026, 12, 22, 14, 0))
    data = _openweather(now, high=18, low=7, current=18)
    for day in data["daily"]:
        day.update(pop=0.45, rain=2.54, wind_speed=6.0, wind_deg=90, uvi=3.2)
    for hour in data["hourly"]:
        hour.update(wind_speed=2.0, wind_deg=180)
    plugin = Weather({"id": "weather"})
    day = build_view(plugin.parse_weather_data(data, {}, LA, "metric", "24h", 37.5), now)
    assert day["week"][0]["chance"] == "45%" and day["week"][0]["amount"] == "2.5"
    assert day["week"][0]["wind"] == {"force": 4, "heading": 270} and day["week"][0]["uv"]["value"] == "3"
    assert day["hourly"]["points"][0]["wind"] == {"force": 2, "heading": 0}
    # OpenWeather's rain is in millimetres whatever the units.
    inches = build_view(plugin.parse_weather_data(data, {}, LA, "imperial", "24h", 37.5), now)
    assert inches["week"][0]["amount"] == "0.10"


def _openweather(now, *, high, low, current, condition=None):
    stamp = int(now.timestamp())
    condition = condition or {"id": 804, "icon": "04d"}
    day = {"dt": stamp, "sunrise": stamp - 7 * 3600, "sunset": stamp + 3 * 3600, "moon_phase": 0.4,
           "temp": {"min": low, "max": high}, "weather": [{"icon": "04d"}]}
    return {"current": {"dt": stamp, "temp": current, "feels_like": current, "weather": [condition]},
            "daily": [dict(day, dt=stamp + index * 86400) for index in range(3)],
            "hourly": [{"dt": stamp + index * 3600, "temp": current - index * 0.1, "pop": 0, "weather": [{"icon": "04d"}]}
                       for index in range(24)]}


def test_every_temperature_on_the_page_is_rounded_the_same_way():
    now = LA.localize(datetime(2026, 12, 22, 14, 0))
    plugin = Weather({"id": "weather"})
    params = plugin.parse_weather_data(_openweather(now, high=18.8, low=-0.8, current=18.7), {}, LA, "metric", "24h", 37.5)
    view = build_view(params, now)

    assert params["current_temperature"] == "19"
    assert (view["high"], view["low"]) == (19, -1)
    assert (view["week"][1]["high"], view["week"][1]["low"]) == (19, -1)
    assert view["hourly"]["points"][0]["temperature"] == 19

    hours = [f"2026-12-22T{hour:02d}:00" for hour in range(24)]
    plugin._now = lambda tz: now
    hourly = plugin.parse_open_meteo_hourly({"time": hours, "temperature_2m": [18.7] * 24}, "metric", LA, "24h", [], [])
    daily = plugin.parse_open_meteo_forecast(
        {"time": ["2026-12-22"], "temperature_2m_max": [18.8], "temperature_2m_min": [-0.8]}, "metric", LA, 1, 37.5)
    assert hourly[0]["temperature"] == 19 and (daily[0]["high"], daily[0]["low"]) == (19, -1)


def test_smoke_is_called_smoke_and_bad_air_is_said_before_poor_sight():
    now = LA.localize(datetime(2026, 12, 22, 14, 0))
    smoke = Weather({"id": "weather"}).parse_weather_data(
        _openweather(now, high=18, low=7, current=18, condition={"id": 711, "icon": "50d"}), {}, LA, "metric", "24h", 37.5)

    def view(level, condition_id):
        params = dict(_params(now, icon="50d", aqi_level=level), condition_id=condition_id)
        return build_view(params, now)

    def says(level, condition_id):
        shown = view(level, condition_id)
        return shown["condition"], shown["advice"][2]["title"]

    assert smoke["condition_id"] == 711
    assert says(4, 711) == ("烟", "关好门窗") and says(4, 741)[1] == "关好门窗"
    assert says(0, 741) == ("雾", "慢点开车")
    assert says(0, 721)[0] == "霾" and says(0, 721)[1] != "慢点开车"
    assert says(0, 781)[0] == "龙卷风" and says(0, 781)[1] != "慢点开车"
    # Open-Meteo's fog comes without an id.
    assert says(0, None)[0] == "雾"


def test_a_slight_chance_of_rain_is_not_called_dry():
    now = LA.localize(datetime(2026, 12, 22, 12, 0))

    def umbrella(chance):
        return _words(build_view(_params(now, rain=chance), now))[1]

    assert umbrella(0.38) == ("umbrella-closed", "不用带伞", "降雨最高 38%")
    assert umbrella(0.2)[2] == "降雨最高 20%"
    assert umbrella(0.19)[2] == "24 小时无雨"
    assert umbrella(0.4) == ("umbrella", "记得带伞", "17:00 起 40%")
