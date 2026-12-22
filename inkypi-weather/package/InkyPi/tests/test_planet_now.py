"""环球此刻 (Planet Now): its feeds' parsers, the satellite crop, the rain check and the page."""

import io
import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.planet_now import render, sources  # noqa: E402
from utils.local_wordmark import paste_source_logos  # noqa: E402

HEADER_TOP = render.HEADER + 6

FUEL = """Time,Solar,Wind,Geothermal,Biomass,Biogas,Small hydro,Coal,Nuclear,Natural Gas,Large Hydro,Batteries,Imports,Other
00:00,-61,1114,777,190,120,147,-7,1099,8924,1452,3688,3726,0
00:05,-60,1100,777,190,120,147,-7,1099,8900,1450,3600,3700,0
00:15,0,1000,777,190,120,147,0,1100,9000,1400,3000,3600,0
12:00,15000,2000,780,200,120,150,0,1100,1500,1500,-2500,1000,0
"""
DEMAND = """Time,Day ahead forecast,Hour ahead forecast,Current demand,Demand response
00:00,21904,21308,21255,
00:15,21500,21200,21100,
12:00,22000,21800,,
18:45,26000,25500,,
"""
TRENDS = """<?xml version="1.0" encoding="UTF-8"?>
<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel><title>Daily Search Trends</title>
<item><title>world series</title><ht:approx_traffic>200,000+</ht:approx_traffic>
<ht:picture>https://encrypted-tbn0.gstatic.com/images?q=a</ht:picture>
<ht:news_item><ht:news_item_title>Game 1 &amp; more</ht:news_item_title></ht:news_item></item>
<item><title>tank dell</title><ht:approx_traffic>500+</ht:approx_traffic></item>
<item><title>epl</title><ht:approx_traffic>500,000+</ht:approx_traffic>
<ht:news_item><ht:news_item_title>Spurs win at Chelsea</ht:news_item_title><ht:news_item_source>ESPN</ht:news_item_source>
</ht:news_item></item>
</channel></rss>"""
PEOPLE = {"number": 4, "iss_expedition": 75, "people": [
    {"name": "Zhang Zhiyuan", "flag_code": "cn", "position": "Pilot", "spacecraft": "Shenzhou 23",
     "launched": 1779628116, "iss": False, "image": "https://upload.wikimedia.org/wikipedia/commons/6/68/Zhang_(2026).jpg"},
    {"name": "Zhu Yangzhu", "flag_code": "cn", "position": "Commander", "spacecraft": "Shenzhou 23",
     "launched": 1779628116, "iss": False, "image": "https://upload.wikimedia.org/wikipedia/commons/9/97/Zhu.jpg"},
    {"name": "Jessica Watkins", "flag_code": "us", "position": "Flight Engineer", "spacecraft": "Crew-13 Dragon",
     "launched": 1790867406, "iss": True, "image": "https://example.com/watkins.jpg"},
    {"name": "Pyotr Dubrov", "flag_code": "ru", "position": "Commander", "spacecraft": "Soyuz MS-29",
     "launched": 1784040463, "iss": True, "image": ""},
]}


def test_the_grid_parser_steps_the_day_and_counts_renewables():
    grid = sources.parse_grid(FUEL, DEMAND)

    # 15-minute steps plus the newest reading; batteries count only while discharging.
    assert [point["time"] for point in grid["series"]] == ["00:00", "00:15", "12:00"]
    assert grid["now"]["solar"] == 15000 and grid["now"]["batteries"] == 0 and grid["now"]["hydro"] == 1650
    renewables = 15000 + 2000 + 780 + 200 + 120 + 150
    assert grid["renewable_share"] == pytest.approx(renewables / grid["supply_mw"])
    assert grid["demand"][-1] == {"time": "00:15", "mw": 21100}
    assert grid["peak"] == {"time": "18:45", "mw": 26000}
    assert sources.parse_grid("Time,Solar\n", DEMAND) == {}


def test_goes_crops_the_validated_sector_before_making_an_independent_image(monkeypatch):
    from types import SimpleNamespace

    payload = io.BytesIO()
    with Image.new("RGB", (2400, 2400), "#305580") as image:
        ImageDraw.Draw(image).rectangle((540, 1100, 716, 1180), fill="#ffbb22")
        image.save(payload, "JPEG")
    body = payload.getvalue()
    with Image.open(io.BytesIO(body)) as image:
        crop, home = sources.cut_goes(image)
    with crop:
        expected = sources.encode_jpeg(crop)

    def fetch(method, url, *, max_bytes, **kwargs):
        assert method == "GET" and url == sources.GOES_URL and len(body) <= max_bytes
        assert kwargs["timeout"] == (3, 6) and not kwargs["allow_redirects"]
        return SimpleNamespace(data=body, headers={"Last-Modified": "Sun, 06 Sep 2026 12:15:00 GMT"})

    copy = Image.Image.copy

    def checked_copy(self):
        assert self.size != (2400, 2400), "duplicated the entire GOES sector"
        return copy(self)

    from runtime.refresh_contracts import TaskContext
    context = TaskContext.never_cancelled(deadline_monotonic=15, clock=lambda: 0)
    client = SimpleNamespace(request_bytes=fetch)
    monkeypatch.setattr(sources, "create_single_attempt_http_client", lambda: nullcontext(client))
    monkeypatch.setattr(Image.Image, "copy", checked_copy)
    assert sources.fetch_goes(context, now=datetime(2026, 9, 6, 12, 23, tzinfo=timezone.utc)) == {
        "image": expected, "home": list(home), "taken_at": "2026-09-06T12:15:00+00:00",
    }


@pytest.mark.parametrize("mode", ["day", "night"])
@pytest.mark.parametrize("stale", ["goes", "grid", "trends"])
def test_each_stale_planet_feed_labels_only_its_own_card(monkeypatch, mode, stale):
    now = datetime(2026, 10, 25, 8, 5, tzinfo=sources.PACIFIC)
    payload = _payload()
    details = {}
    original = render._card

    def capture(canvas, key, title, detail="", source=None):
        details[key] = (detail, source)
        return original(canvas, key, title, detail, source)

    monkeypatch.setattr(render, "_card", capture)
    for feed in ("goes", "grid", "trends"):
        payload[feed].update(state="fresh_cache", fetched_at="2026-10-25T14:35:00+00:00")
    settings = {"_inkypi_theme": {"mode": mode}}
    with render.render_page((800, 480), payload, settings, now, {}):
        live = details.copy()
    payload[stale]["state"] = "stale_cache"
    with render.render_page((800, 480), payload, settings, now, {}):
        key = "earth" if stale == "goes" else stale
        assert [k for k, detail in details.items() if live[k] != detail] == [key]
        detail, logo = details[key]
        assert "缓存" in detail
        if stale == "goes":
            assert logo == "noaa" and "GOES-West" in detail
        if stale == "grid":
            assert payload["grid"]["data"]["now"]["time"] in detail and "预测" in detail
        if stale == "trends":
            assert logo == "google_trends" and "10/25 07:35" in detail


def test_the_satellite_crop_is_centred_on_home():
    image = Image.new("RGB", (2400, 2400), (0, 0, 0))
    ImageDraw.Draw(image).rectangle((sources.GOES_HOME[0] - 3, sources.GOES_HOME[1] - 3,
                                     sources.GOES_HOME[0] + 3, sources.GOES_HOME[1] + 3), fill=(255, 0, 0))

    crop, home = sources.cut_goes(image)

    assert crop.size == sources.GOES_SIZE
    assert home == (sources.GOES_SIZE[0] // 2, sources.GOES_SIZE[1] // 2)
    assert crop.getpixel(tuple(home))[0] > 150
    assert sources.decode_image(sources.encode_jpeg(crop)).size == sources.GOES_SIZE
    # The Mercator grid puts San Francisco up and left of home, San Jose down and right, and the
    # rain check's 30 km ring about 47 pixels round home.
    sf, san_jose = sources.sky_position(37.7793, -122.4193), sources.sky_position(37.3382, -121.8863)
    assert sf[0] < home[0] - 50 and sf[1] < home[1] - 30
    assert san_jose[0] > home[0] and san_jose[1] > home[1] + 25
    assert 40 < sources.sky_pixels(30) < 55


def test_the_rain_check_measures_echoes_round_home():
    x, y, px, py = sources.tile_position(sources.HOME[0], sources.HOME[1], 7)
    assert (x, y) == (20, 49) and 0 <= px < 256 and 0 <= py < 256
    tile = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    assert sources.rain_coverage(tile, (px, py), 10) == 0
    ImageDraw.Draw(tile).rectangle((0, 0, 255, py), fill=(0, 120, 255, 255))
    assert 0.4 < sources.rain_coverage(tile, (px, py), 10) < 0.7


def test_feeds_pick_what_the_page_shows():
    views = [{"image": f"e{lon}", "date": "2026-10-23 00:00:00", "centroid_coordinates": {"lon": lon}}
             for lon in (162, 54, -108, -162)]
    assert sources.pick_epic(views)["image"] == "e-108"

    # The most searched first, each with its headline and outlet.
    trends = sources.parse_trends(TRENDS)
    assert [item["title"] for item in trends] == ["epl", "world series", "tank dell"]
    assert trends[0]["news"] == "Spurs win at Chelsea" and trends[0]["source"] == "ESPN"
    assert trends[1] == {"title": "world series", "traffic": 200000, "source": "",
                         "picture": "https://encrypted-tbn0.gstatic.com/images?q=a", "news": "Game 1 & more",
                         "source_url": ""}
    assert trends[2]["traffic"] == 500 and trends[2]["picture"] == ""

    feed = {"mostread": {"date": "2026-10-23Z", "articles": [
        {"title": "Main_Page", "normalizedtitle": "Main Page", "views": 9},
        {"title": "Special:Search", "normalizedtitle": "Special:Search", "views": 8},
        {"title": "Deaths_in_2026", "normalizedtitle": "Deaths in 2026", "views": 7},
        {"title": "Tom_Skerritt", "normalizedtitle": "Tom Skerritt", "views": 406636, "description": "Actor",
         "thumbnail": {"source": "https://upload.wikimedia.org/a.jpg"}}]}}
    assert sources.parse_most_read(feed) == {"date": "2026-10-23", "articles": [
        {"title": "Tom Skerritt", "views": 406636, "description": "Actor",
         "thumbnail": "https://upload.wikimedia.org/a.jpg"}]}

    def raw(sol, instrument, sample="Full"):
        return {"sol": sol, "sample_type": sample, "camera": {"instrument": instrument},
                "date_taken_utc": "2026-10-25T07:00:00", "image_files": {"medium": f"https://mars.nasa.gov/{instrument}.jpg"}}

    mars = sources.pick_mars({"images": [raw(2019, "SHERLOC_WATSON"), raw(2019, "NAVCAM_LEFT"),
                                         raw(2019, "MCZ_LEFT", "Thumbnail"), raw(2010, "MCZ_LEFT")]})
    # The best camera of the last few sols; a thumbnail is never shown.
    assert (mars["sol"], mars["camera"]) == (2019, "导航相机")
    assert sources.ocean_name(-8.8, 108.0) == "印度洋" and sources.ocean_name(30, -150) == "太平洋"
    assert sources.safe_image_url("https://mars.nasa.gov/x.jpg") and not sources.safe_image_url("http://mars.nasa.gov/x")


def test_the_crews_in_orbit_group_by_station_with_commanders_first():
    people = sources.parse_people(PEOPLE)

    assert people["total"] == 4
    tiangong, iss = people["stations"]
    assert tiangong["station"] == "tiangong" and tiangong["launched"] == 1779628116
    assert [person["name"] for person in tiangong["crew"]] == ["Zhu Yangzhu", "Zhang Zhiyuan"]
    # Commons portraits come as small thumbnails; other links are kept as they are.
    assert tiangong["crew"][0]["image"] == (
        "https://upload.wikimedia.org/wikipedia/commons/thumb/9/97/Zhu.jpg/120px-Zhu.jpg")
    assert iss["station"] == "iss" and iss["expedition"] == 75 and iss["launched"] == 1784040463
    assert [person["commander"] for person in iss["crew"]] == [True, False]
    assert iss["crew"][1]["image"] == "https://example.com/watkins.jpg"
    assert sources.parse_people({}) == {"total": 0, "stations": []} and not sources.valid_people({"stations": []})
    zhu = tiangong["crew"][0]
    assert (zhu["role"], zhu["craft"], zhu["country"]) == ("指令长", "神舟二十三号", "cn")
    assert iss["crew"][0]["craft"] == "联盟 MS-29" and iss["crew"][1]["craft"] == "龙飞船 Crew-13"


def test_crew_names_come_from_chinese_wikipedia_and_fall_back_to_surnames(monkeypatch):
    assert sources.chinese_number(23) == "二十三" and sources.chinese_number(10) == "十"
    assert sources.chinese_number(7) == "七" and sources.chinese_number(31) == "三十一"
    assert sources.wiki_title("https://en.wikipedia.org/wiki/Luke_Delaney_(astronaut)") == "Luke Delaney (astronaut)"
    assert sources.wiki_title("https://example.com/wiki/X") == ""
    assert sources.short_chinese_name("张志远 (航天员)") == "张志远"
    assert sources.short_chinese_name("安娜·基金娜") == "基金娜"

    people = {"stations": [{"station": "tiangong", "crew": [
        {"name": "Zhang Zhiyuan", "wiki": "Zhang Zhiyuan (astronaut)"},
        {"name": "Pyotr Dubrov", "wiki": "Pyotr Dubrov"}]}]}
    answers = {
        "en": {"query": {"pages": [{"title": "Zhang Zhiyuan (astronaut)", "langlinks": [{"title": "張志遠 (太空人)"}]},
                                   {"title": "Pyotr Dubrov"}]}},
        "zh": {"query": {"pages": [{"title": "張志遠 (太空人)", "varianttitles": {"zh-cn": "张志远 (航天员)"}}]}},
    }
    monkeypatch.setattr(sources, "_json", lambda url, _ctx, **_kw: answers["zh" if "zh." in url else "en"])

    crew = sources.add_chinese_names(people, None)["stations"][0]["crew"]

    assert crew[0]["zh_name"] == "张志远" and "zh_name" not in crew[1]
    assert render._crew_name(crew[0]) == "张志远" and render._crew_name(crew[1]) == "Dubrov"


def _payload():
    picture = Image.new("RGB", sources.GOES_SIZE, (40, 60, 120))
    return {
        "goes": {"data": {"image": sources.encode_jpeg(picture), "home": [109, 102],
                          "taken_at": "2026-10-25T14:55:45+00:00"}},
        "rain": {"data": {"coverage": 0.25}},
        "epic": {"data": {"image": sources.encode_jpeg(Image.new("RGB", (120, 120), (20, 90, 160))),
                          "date": "2026-10-23"}},
        "grid": {"data": sources.parse_grid(FUEL, DEMAND)},
        "trends": {"data": {"items": sources.parse_trends(TRENDS)}},
        "wiki": {"data": {"articles": [{"title": "Tom Skerritt", "views": 406636, "description": "Actor",
                                        "thumbnail": ""}]}},
        "apple": {"data": {"songs": [{"name": "Housewife", "artist": "Tate McRae", "artwork": ""}]}},
        "mars": {"data": {"sol": 2019, "camera": "导航相机", "image": "https://mars.nasa.gov/a.jpg"}},
        "iss": {"data": {"lat": -8.8, "lon": 108.0, "country": "ID", "altitude": 417, "velocity": 27589,
                         "daylight": False, "track": [[-20, 90], [0, 120]]}},
        "people": {"data": sources.parse_people(PEOPLE)},
    }


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_page_draws_four_cards_in_their_own_colours(mode):
    mars = Image.new("RGB", (400, 300), (190, 120, 80))
    now = datetime(2026, 10, 25, 8, 5, tzinfo=sources.PACIFIC)

    image = render.render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": mode}}, now,
                               {"https://mars.nasa.gov/a.jpg": mars})

    palette = render._palette({"_inkypi_theme": {"mode": mode}})
    assert image.size == (800, 480)
    for key, (left, top, right, _bottom) in render.CARDS.items():
        assert image.getpixel(((left + right) // 2, top + 2)) == palette[key]
    # The satellite picture fills the sky card and the Mars photo the space card.
    left, top, _right, _bottom = render.CARDS["earth"]
    assert image.getpixel((left + 60, top + 150)) != palette["paper"]
    left, top, right, _bottom = render.CARDS["space"]
    assert image.getpixel((left + 90, top + 110)) == (190, 120, 80)
    # The commander's portrait is ringed in gold in the crew column.
    crew_left = right - 176
    ring = [image.getpixel((x, top + HEADER_TOP + 40)) for x in range(crew_left, crew_left + 42)]
    assert palette["gold"] in ring


@pytest.mark.parametrize("mode", ["day", "night"])
@pytest.mark.parametrize("names,expected", [
    (["CNN", "ESPN", "Goal.com", "The New York...", "CNN Sports"], ["cnn", "espn", "goal"]),
    (["RTP", "KTLA", "BBC", "RTE", "Local paper"], ["rtp", "ktla", "bbc", "rte"]),
    (["RTP Notícias", "KTLA 5 News", "BBC Sport", "RTÉ.ie", "RTÉ News"], ["rtp", "ktla", "bbc", "rte", "rte"]),
    (["Yahoo Sports", "HBCU Sports", "LoL Esports", "Unknown publisher", "Another source"],
     ["yahoo_sports", "hbcu_sports", "lol_esports"]),
])
def test_news_outlets_use_exact_official_marks_and_unknown_names_stay_text(monkeypatch, mode, names, expected):
    payload = _payload()
    payload["trends"]["data"]["items"] = [
        {"title": f"Search {index}", "source": name, "news": "Latest report", "traffic": 1000}
        for index, name in enumerate(names)]
    canvas = render.PageCanvas(render._palette({"themeMode": mode}))
    marks, texts = [], []
    original_logo, original_text = render.load_source_logo, canvas.text

    def logo(path, *args, **kwargs):
        if path.stem in (set(render.NEWS_OUTLET_LOGOS.values())
                         | set(render.publisher_icons.LOCAL_ICONS.values()) | {"rtp_night", "yahoo_sports_night"}):
            art = original_logo(path, *args, **kwargs)
            assert art is not None and art.height == 11
            marks.append(path.stem)
            return art
        return original_logo(path, *args, **kwargs)

    monkeypatch.setattr(render, "load_source_logo", logo)
    monkeypatch.setattr(canvas, "text", lambda xy, text, *a, **k: (
        texts.append(str(text)), original_text(xy, text, *a, **k))[1])
    render._trends(canvas, payload, {})
    assert marks == [name + "_night" if name in ("rtp", "yahoo_sports") and mode == "night" else name
                     for name in expected]
    assert not {name for name in names if name.casefold() in
                (render.NEWS_OUTLET_LOGOS | render.publisher_icons.LOCAL_ICONS)} & set(texts)
    for name in names:
        if name.casefold() not in (render.NEWS_OUTLET_LOGOS | render.publisher_icons.LOCAL_ICONS):
            assert canvas.fit(name, 9, 72) in texts
    # A missing local file still names the outlet and keeps the headline.
    monkeypatch.setattr(render, "load_source_logo", lambda path, *a, **k: None)
    texts.clear()
    render._trends(canvas, payload, {})
    assert all(canvas.fit(name, 9, 72) in texts for name in names) and "Latest report" in texts


def test_the_grid_table_fills_its_column_to_the_card_foot(monkeypatch):
    canvas = render.PageCanvas(render._palette({}))
    labels = []
    original = canvas.text
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs: (
        labels.append((xy, text, args[0] if args else kwargs.get("size"))), original(xy, text, *args, **kwargs))[1])

    render._grid(canvas, _payload())

    left, top, _right, bottom = render.CARDS["grid"]
    rows = [(xy, size) for xy, text, size in labels if text in render.FUEL_LABELS.values()]
    share = next(size for _xy, text, size in labels if text.endswith("%") and size > 20)
    assert share >= 36 and len(rows) >= 5
    # The source rows share the column down to the card's foot, at a legible size.
    assert bottom - 16 <= rows[-1][0][1] <= bottom - 6
    assert all(size >= 11 for _xy, size in rows)


def test_the_whole_earth_is_cut_from_the_black_of_space():
    shot = Image.new("RGB", (200, 200), (0, 0, 0))
    ImageDraw.Draw(shot).ellipse((40, 30, 160, 150), fill=(30, 90, 170))

    disc = render._earth_disc(shot, 62)

    assert disc.size == (62, 62)
    # No black ring: the corners are clear and the disc reaches close to the edge.
    assert disc.getpixel((0, 0))[3] == 0 and disc.getpixel((61, 61))[3] == 0
    assert disc.getpixel((31, 31)) == (30, 90, 170, 255)
    assert disc.getpixel((4, 31))[3] == 255 and disc.getpixel((4, 31))[:3] != (0, 0, 0)
    assert render._earth_disc(None, 62) is None


@pytest.mark.parametrize("failed", ["timeout", "stall", "cancel", "short", "overrun"])
def test_goes_saves_time_for_infrared_but_cannot_outlive_the_parent(monkeypatch, failed):
    from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
    from utils.http_client import HttpClientError

    clock = [0.0]
    duration = 7 if failed == "short" else 15
    parent = TaskContext.never_cancelled(deadline_monotonic=duration, clock=lambda: clock[0])
    spans = []

    def primary(context, now):
        assert context.cancel_event is parent.cancel_event
        spans.append(("primary", context.deadline_monotonic))
        if failed == "cancel":
            parent.cancel_event.set()
        if failed == "overrun":
            clock[0] = duration
        elif failed in {"stall", "short"}:
            clock[0] = context.deadline_monotonic
        context.raise_if_cancelled()
        raise HttpClientError("timed out")

    def alternate(context, now):
        assert context is parent
        spans.append(("fallback", context.remaining_seconds()))
        return {"product": "infrared"}

    monkeypatch.setattr(sources, "_goes_geocolor", primary)
    monkeypatch.setattr(sources, "_goes_infrared", alternate)
    if failed in {"timeout", "stall"}:
        assert sources.fetch_goes(parent)["product"] == "infrared"
        assert spans == [("primary", 10), ("fallback", 5 if failed == "stall" else 15)]
    else:
        with pytest.raises(TaskCancelled if failed == "cancel" else TaskDeadlineExceeded):
            sources.fetch_goes(parent)
        assert spans == [("primary", 7 if failed == "short" else 10)]


@pytest.mark.parametrize("feed", ["primary", "fallback"])
@pytest.mark.parametrize("outcome", ["cancelled", "expired"])
def test_goes_cannot_publish_when_the_parent_stops_during_decoding(monkeypatch, feed, outcome):
    from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded

    clock = [0.0]
    parent = TaskContext.never_cancelled(deadline_monotonic=15, clock=lambda: clock[0])

    def decoded(context, now):
        if outcome == "cancelled":
            context.cancel_event.set()
        else:
            clock[0] = 15
        return {"image": "already decoded"}

    def down(*_args):
        raise ValueError("missing image")

    monkeypatch.setattr(sources, "_goes_geocolor", decoded if feed == "primary" else down)
    monkeypatch.setattr(sources, "_goes_infrared", decoded)
    with pytest.raises(TaskCancelled if outcome == "cancelled" else TaskDeadlineExceeded):
        sources.fetch_goes(parent)


def _infrared_fixture(monkeypatch, *, time="2026-12-16T15:13:00Z", problem=None, budget=15):
    from types import SimpleNamespace
    from runtime.refresh_contracts import TaskContext
    from utils.http_client import HttpStatusError

    calls = []
    context = TaskContext.never_cancelled(deadline_monotonic=budget, clock=lambda: 0)
    now = datetime(2026, 12, 16, 15, 16, tzinfo=timezone.utc)
    metadata = f"""<WMT_MS_Capabilities><Capability><Layer>
      <Layer><Name>other</Name><Extent name="time" default="2026-12-16T15:15:00Z"/></Layer>
      <Layer><Name>goes_longwave_imagery</Name>
      <Extent name="time" default="{time}">2026-12-16T14:00:00Z,{time}</Extent></Layer>
      </Layer></Capability></WMT_MS_Capabilities>""".encode()
    picture = io.BytesIO()
    with Image.new("RGBA", (500, 300) if problem != "size" else (320, 300), "#333333") as tile:
        if problem != "blank":
            # Reference points at San Francisco and San Jose in the fixed Web Mercator region.
            for x, y in [(222, 102), (282, 164)]:
                tile.paste("white", (x - 4, y - 4, x + 4, y + 4))
        if problem == "alpha":
            tile.putalpha(0)
        tile.save(picture, format="PNG")

    def request(method, url, **kwargs):
        assert method == "GET" and kwargs["context"].cancel_event is context.cancel_event
        if url == sources.GOES_URL:
            assert kwargs["context"].deadline_monotonic == (budget - 5 if budget >= 10 else budget)
            calls.append("GeoColor")
            if problem == "stale":
                return SimpleNamespace(data=b"", headers={"Last-Modified": "Wed, 16 Dec 2026 10:00:00 GMT"})
            if problem == "cancel":
                context.cancel_event.set()
            raise HttpStatusError("GET", url, 502)
        assert url == "https://nowcoast.noaa.gov/geoserver/satellite/ows"
        assert kwargs["context"] is context
        params = kwargs["params"]
        assert not kwargs["allow_redirects"]
        calls.append(params["REQUEST"])
        if params["REQUEST"] == "GetCapabilities":
            assert len(metadata) <= kwargs["max_bytes"] <= 256 * 1024
            return SimpleNamespace(data=metadata)
        assert params["REQUEST"] == "GetMap" and params["TIME"] == time
        assert params["SRS"] == "EPSG:3857" and params["LAYERS"] == "goes_longwave_imagery"
        assert params["BBOX"] == "-13850000,4350000,-13350000,4650000"
        assert kwargs["max_bytes"] <= 1024 * 1024
        return SimpleNamespace(data=picture.getvalue())

    client = SimpleNamespace(request_bytes=request)
    monkeypatch.setattr(sources, "get_http_client", lambda: client)
    monkeypatch.setattr(sources, "create_single_attempt_http_client", lambda: nullcontext(client))
    return context, now, calls


@pytest.mark.parametrize("problem", ["502", "stale"])
def test_goes_switches_to_time_pinned_noaa_infrared_for_the_same_sky(monkeypatch, problem):
    context, now, calls = _infrared_fixture(monkeypatch, problem=problem)
    data = sources.fetch_goes(context, now=now)
    assert calls == ["GeoColor", "GetCapabilities", "GetMap"]
    assert data["product"] == "infrared" and data["taken_at"] == "2026-12-16T15:13:00+00:00"
    assert data["home"] == [183, 83]
    with sources.decode_image(data["image"]) as image:
        assert image.size == sources.GOES_SIZE
        assert image.getpixel((124, 43))[0] > 210 and image.getpixel((197, 120))[0] > 210
        assert image.getpixel((183, 83))[0] < 40


@pytest.mark.parametrize("stamp", ["2026-12-16T14:00:00Z", "2026-12-16T15:30:00Z", "2026-12-16T15:13:00", "?"])
def test_goes_refuses_old_future_or_undated_infrared_before_requesting_a_tile(monkeypatch, stamp):
    context, now, calls = _infrared_fixture(monkeypatch, time=stamp)
    with pytest.raises(ValueError):
        sources.fetch_goes(context, now=now)
    assert calls == ["GeoColor", "GetCapabilities"]


@pytest.mark.parametrize("problem", ["blank", "alpha", "size"])
def test_goes_refuses_empty_or_misaligned_noaa_tiles(monkeypatch, problem):
    context, now, _ = _infrared_fixture(monkeypatch, problem=problem)
    with pytest.raises(ValueError):
        sources.fetch_goes(context, now=now)


def test_goes_does_not_start_another_request_after_cancellation_or_at_the_deadline(monkeypatch):
    from runtime.refresh_contracts import TaskCancelled
    from utils.http_client import HttpStatusError

    context, now, calls = _infrared_fixture(monkeypatch, problem="cancel")
    with pytest.raises(TaskCancelled):
        sources.fetch_goes(context, now=now)
    assert calls == ["GeoColor"]
    context, now, calls = _infrared_fixture(monkeypatch, budget=2)
    with pytest.raises(HttpStatusError):
        sources.fetch_goes(context, now=now)
    assert calls == ["GeoColor"]


@pytest.mark.parametrize("state", ["live", "fresh_cache", "stale_cache"])
def test_infrared_card_labels_the_product_and_observation_even_after_reopening(monkeypatch, state):
    data = _payload()
    data["goes"]["state"] = state
    data["goes"]["data"]["product"] = "infrared"
    canvas = render.PageCanvas(render._palette({"_inkypi_theme": {"mode": "day"}}))
    words = []
    draw = canvas.text

    def capture(xy, text, *args, **kwargs):
        words.append(str(text))
        return draw(xy, text, *args, **kwargs)

    monkeypatch.setattr(canvas, "text", capture)
    render._earth(canvas, data)
    assert any("红外云图" in text for text in words)
    assert any(text == "GOES · 07:55" for text in words)
    assert not any("GOES-18" in text for text in words)
    assert any("缓存" in text for text in words) is (state == "stale_cache")


def test_himawari_is_asked_for_its_newest_whole_disc(monkeypatch):
    from types import SimpleNamespace

    from runtime.refresh_contracts import TaskContext

    asked = []
    shot = io.BytesIO()
    Image.new("RGB", (550, 550), (20, 60, 120)).save(shot, format="PNG")

    def request_json(_method, url, **kwargs):
        asked.append((url, kwargs["max_bytes"]))
        return SimpleNamespace(data={"date": "2026-12-11 00:10:00", "file": "PI_H09_20261211_0010_TRC_FLDK_R10_PGPFD.png"})

    def request_bytes(_method, url, **kwargs):
        asked.append((url, kwargs["max_bytes"]))
        return SimpleNamespace(data=shot.getvalue(), headers={})

    monkeypatch.setattr(sources, "get_http_client", lambda: SimpleNamespace(request_json=request_json,
                                                                           request_bytes=request_bytes))
    data = sources.fetch_himawari(TaskContext.never_cancelled(deadline_monotonic=10 ** 9))

    assert asked == [(sources.HIMAWARI_LATEST_URL, 4096),
                     ("https://himawari8-dl.nict.go.jp/himawari8/img/D531106/1d/550/2026/12/11/001000_0_0.png", 1024 * 1024)]
    assert data["taken_at"] == "2026-12-11T00:10:00+00:00" and sources.valid_himawari(data)
    assert sources.decode_image(data["image"]).size == (140, 140)
    assert not sources.valid_himawari({"image": data["image"]})


def test_himawaris_disc_is_shown_only_in_asias_daylight_and_while_recent():
    noon, midnight = datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc), datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    # Local noon under the satellite lights nearly the whole disc (the December Sun stands south);
    # its midnight nearly none; the terminator crosses the middle about six hours either side.
    assert sources.himawari_lit(noon) > 0.9 > sources.HIMAWARI_MIN_LIT > 0.1 > sources.himawari_lit(midnight)
    assert 0.4 < sources.himawari_lit(datetime(2026, 12, 10, 21, 0, tzinfo=timezone.utc)) < 0.6
    kept = {"image": "x", "taken_at": noon.isoformat()}
    assert sources.himawari_shown(kept, noon.replace(minute=40))
    assert not sources.himawari_shown(kept, noon.replace(hour=6))  # older than two hours
    assert not sources.himawari_shown({"image": "x", "taken_at": midnight.isoformat()}, midnight)
    assert not sources.himawari_shown({}, noon) and not sources.himawari_shown({"image": "x", "taken_at": "?"}, noon)
    assert not sources.himawari_shown({"taken_at": noon.isoformat()}, noon)


def test_the_whole_earth_takes_turns_between_asia_and_the_americas(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from plugins.planet_now import planet_now
    from runtime.refresh_contracts import TaskContext

    disc = sources.encode_jpeg(Image.new("RGB", (140, 140), (20, 60, 120)))
    kept, asked = {"epic": {"image": disc, "date": "2026-12-08"}}, {}

    def book_load(source, *_args, **_kwargs):
        asked[source.name] = source
        return {"data": kept.get(source.name, {})}

    plugin = planet_now.PlanetNow({"id": "planet_now"})
    monkeypatch.setattr(plugin, "_book", lambda: SimpleNamespace(load=book_load))
    monkeypatch.setattr(plugin, "cache_dir", lambda **_kwargs: tmp_path)
    monkeypatch.setattr(planet_now, "combined_provenance", lambda _: {})
    monkeypatch.setattr(planet_now, "load_thumbnails", lambda *_args, **_kwargs: {})
    context = TaskContext.never_cancelled(deadline_monotonic=10 ** 9)

    def turn(now):
        return plugin._refresh({}, now, allow_network=True, context=context)[0]["earth_disc"]

    noon = datetime(2026, 12, 11, 3, 0, tzinfo=timezone.utc)
    assert turn(noon) == "epic" and asked["himawari"].fetch is sources.fetch_himawari
    assert (asked["himawari"].fresh_seconds, asked["himawari"].usable_seconds) == (1800, 7200)
    kept["himawari"] = {"image": disc, "taken_at": noon.isoformat()}
    turns = {turn(noon.replace(minute=minute)) for minute in (0, 23, 46)}
    assert turns == {"himawari", "epic"}
    del kept["epic"]
    assert {turn(noon.replace(minute=minute)) for minute in (0, 23, 46)} == {"himawari"}
    # By night in Asia the visible-light feed is not asked at all, and a kept dark disc is not drawn.
    midnight = datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)
    kept["himawari"] = {"image": disc, "taken_at": midnight.isoformat()}
    assert turn(midnight) == "epic" and asked["himawari"].fetch is None
    assert "himawari" not in planet_now.CORE_FEEDS


@pytest.mark.parametrize("mode", ["day", "night"])
def test_each_whole_earth_is_cut_round_and_labelled_with_its_side_and_source(monkeypatch, mode):
    shot = Image.new("RGB", (140, 140), (0, 0, 0))
    ImageDraw.Draw(shot).rectangle((70, 0, 139, 139), fill=(40, 110, 200))  # the western half in the dark
    payload = _payload()
    payload["himawari"] = {"data": {"image": sources.encode_jpeg(shot), "taken_at": "2026-12-11T00:10:00+00:00"}}
    settings = {"_inkypi_theme": {"mode": mode}}
    now = datetime(2026, 12, 10, 16, 36, tzinfo=sources.PACIFIC)
    chips, original = [], render._chip
    monkeypatch.setattr(render, "_chip", lambda canvas, xy, text, **kwargs: chips.append(text) or original(
        canvas, xy, text, **kwargs))

    americas = render.render_page((800, 480), payload, settings, now, {})
    payload["earth_disc"] = "himawari"
    asia = render.render_page((800, 480), payload, settings, now, {})

    # The capture time is the reader's own (16:10 Pacific for 00:10 UTC); NICT and EPIC are credited.
    assert "美洲 10/23 · EPIC" in chips and "亚太 16:10 · NICT" in chips
    left, top, right, bottom = render.CARDS["earth"]
    corner = (right - 8 - 8 - 62, bottom - 6 - 18 - 62)
    assert americas.crop((*corner, corner[0] + 62, corner[1] + 62)).tobytes() != asia.crop(
        (*corner, corner[0] + 62, corner[1] + 62)).tobytes()
    # The dark half stays part of the round disc: no box round it, the map shows at its corners.
    disc = render._earth_disc(shot, 62, whole=True)
    assert disc.size == (62, 62) and disc.getpixel((0, 0))[3] == 0 and disc.getpixel((61, 61))[3] == 0
    assert disc.getpixel((6, 31))[3] == 255 and max(disc.getpixel((6, 31))[:3]) < 30
    assert disc.getpixel((55, 31))[3] == 255 and disc.getpixel((55, 31))[2] > 150
    # A turn given to Himawari without its picture falls back to the Americas.
    payload["himawari"] = {"data": {}}
    assert render.render_page((800, 480), payload, settings, now, {}).tobytes() == americas.tobytes()


@pytest.mark.parametrize("night", [False, True])
def test_each_source_is_named_by_its_official_logo_at_its_header_height(night):
    for name, (height, _words) in render.SOURCE_LOGOS.items():
        logo = render._logo(name, night)
        assert logo is not None and logo.height == height and logo.mode == "RGBA"
    # California ISO's own white-lettered version by night; NASA has one version.
    assert render._logo("caiso", True).tobytes() != render._logo("caiso", False).tobytes()
    assert render._logo("nasa", True).tobytes() == render._logo("nasa", False).tobytes()


def test_a_missing_logo_falls_back_to_the_source_in_words(monkeypatch):
    drawn = []
    canvas = render.PageCanvas(render._palette({}))
    monkeypatch.setattr(render, "_logo", lambda name, night: None)
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs: drawn.append(text) or 10)

    render._card(canvas, "space", "太空近况", "· CelesTrak", source="nasa")

    assert drawn == ["太空近况", "NASA · CelesTrak"]


ITUNES = {"feed": {"entry": [
    {"im:name": {"label": "All I Want for Christmas Is You"}, "im:artist": {"label": "Mariah Carey"},
     "im:image": [{"label": "https://is1-ssl.mzstatic.com/a/55x55bb.png"},
                  {"label": "https://is1-ssl.mzstatic.com/a/170x170bb.png"}]},
    {"im:name": {"label": ""}}, {"im:name": {"label": "Last Christmas"}, "im:artist": {"label": "Wham!"}}]}}


def test_the_itunes_store_chart_stands_in_when_apples_feed_fails(monkeypatch):
    from types import SimpleNamespace

    from runtime.refresh_contracts import TaskCancelled, TaskContext

    asked = []
    apple = {"feed": {"results": [{"name": "Housewife", "artistName": "Tate McRae", "artworkUrl100": "u"}]}}

    def client(answer):
        def request_json(_method, url, **kwargs):
            asked.append((url, kwargs["timeout"]))
            reply = answer if url == sources.APPLE_SONGS_URL else ITUNES
            if isinstance(reply, BaseException):
                raise reply
            return SimpleNamespace(data=reply)
        return lambda: SimpleNamespace(request_json=request_json)

    context = TaskContext.never_cancelled(deadline_monotonic=10 ** 9)
    monkeypatch.setattr(sources, "get_http_client", client(apple))
    data = sources.fetch_apple(context)
    # Apple's own feed is given a short wait (it hangs for 20 s on its bad days).
    assert data["chart"] == "apple_music" and data["songs"][0]["name"] == "Housewife"
    assert asked == [(sources.APPLE_SONGS_URL, (3, 4))]
    for failure in (RuntimeError("timed out"), {"feed": {"results": []}}):
        asked.clear()
        monkeypatch.setattr(sources, "get_http_client", client(failure))
        data = sources.fetch_apple(context)
        assert [url for url, _ in asked] == [sources.APPLE_SONGS_URL, sources.ITUNES_SONGS_URL]
        assert data == {"chart": "itunes", "songs": [
            {"name": "All I Want for Christmas Is You", "artist": "Mariah Carey",
             "artwork": "https://is1-ssl.mzstatic.com/a/170x170bb.png"},
            {"name": "Last Christmas", "artist": "Wham!", "artwork": ""}]}
        assert sources.valid_apple(data)
    monkeypatch.setattr(sources, "get_http_client", client(TaskCancelled("stop")))
    with pytest.raises(TaskCancelled):
        sources.fetch_apple(context)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_stand_in_chart_is_named_by_the_itunes_logo_and_called_sales(monkeypatch, mode):
    payload = _payload()
    settings = {"_inkypi_theme": {"mode": mode}}
    now = datetime(2026, 11, 10, 11, 12, tzinfo=sources.PACIFIC)
    cards, original = [], render._card
    monkeypatch.setattr(render, "_card", lambda canvas, key, title, detail="", source=None: cards.append(
        (key, detail, source)) or original(canvas, key, title, detail, source))

    apple_page = render.render_page((800, 480), payload, settings, now, {})
    payload["apple"] = {"data": {**payload["apple"]["data"], "chart": "itunes"}}
    itunes_page = render.render_page((800, 480), payload, settings, now, {})

    trends = [card for card in cards if card[0] == "trends"]
    assert trends == [("trends", "热歌 · Housewife", "apple_music"), ("trends", "热销 · Housewife", "itunes")]
    # A kept reading from before the chart was named is Apple Music's; the header row follows the chart.
    night = mode == "night"
    assert render._logo("itunes", night) is not None and render._header_logo("itunes", night).height == 24
    left, right = itunes_page.info["header_sources"]
    assert 230 < left < right < 640
    assert apple_page.crop((230, 4, 640, 50)).tobytes() != itunes_page.crop((230, 4, 640, 50)).tobytes()


def test_the_page_says_what_is_missing_without_failing():
    image = render.render_page((800, 480), {}, {}, datetime(2026, 10, 25, 8, 5, tzinfo=sources.PACIFIC), {})

    assert image.size == (800, 480)


def test_mars_prefers_a_colour_mosaic_frame_at_the_skyline():
    def frame(sol, instrument, sequence, azimuth, elevation, product="EBY", width=1648):
        return {"sol": sol, "sample_type": "Full", "camera": {"instrument": instrument},
                "imageid": f"ZL0_{sol}_0846179643_598{product}_N0920000{sequence}_1100LMJ",
                "extended": {"mastAz": str(azimuth), "mastEl": str(elevation), "dimension": f"({width},1200)"},
                "date_taken_utc": "2026-10-25T06:19:25", "image_files": {
                    "medium": f"https://mars.nasa.gov/{sequence}-{azimuth}-{product}-m.jpg",
                    "large": f"https://mars.nasa.gov/{sequence}-{azimuth}-{product}-l.jpg"}}

    images = [frame(2019, "MCZ_LEFT", "ZCAM05133", -20, -1.3) for _ in range(6)]  # a close-up held on one target
    images += [frame(2019, "MCZ_LEFT", "ZCAM10050", azimuth, elevation, product)
               for azimuth, elevation in ((-25, -2.9), (0, -1.2), (15, -1.9), (-20, -6.8)) for product in ("EBY", "ECM")]
    images += [frame(2019, "MCZ_LEFT", "ZCAM05072", 5, -1.0, width=288), frame(2019, "SHERLOC_WATSON", "SRLC0001", 0, 0)]

    picked = sources.pick_mars({"images": images})

    # The panorama's colour frame nearest the skyline, at its large size.
    assert picked["image"] == "https://mars.nasa.gov/ZCAM10050-15-EBY-l.jpg"
    assert sources.scenic_rank(images[-1]) is None and sources.scenic_rank(images[-2]) is None


def test_mars_distance_the_sun_and_the_iss_orbit():
    from datetime import timezone

    # Mars at its 2027 opposition and its 2026 conjunction.
    assert 0.98e8 < sources.mars_distance_km(datetime(2027, 2, 19, tzinfo=timezone.utc)) < 1.05e8
    assert 3.5e8 < sources.mars_distance_km(datetime(2026, 1, 9, tzinfo=timezone.utc)) < 3.7e8
    # The Sun stands over the Tropic of Cancer at the June solstice, near Greenwich at noon UTC.
    lat, lon = sources.subsolar_point(datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc))
    assert abs(lat - 23.4) < 0.3 and abs(lon) < 2.5
    assert sources.sun_elevation(lat, lon, (lat, lon)) > 89.9

    track = sources.iss_ground_track(10.0, -80.0, True, [0, 23.2, 46.4])
    assert abs(track[0][1] - 10.0) < 1e-6 and abs(track[0][2] + 80.0) < 1e-6
    assert max(point[1] for point in track) <= sources.ISS_INCLINATION + 1e-6
    assert track[1][1] > 45  # a quarter orbit after an ascending pass it nears the top of its track

    iss = {"lat": 0.0, "lon": -150.0, "altitude": 420, "ascending": True}
    switch = sources.iss_next_switch(iss, datetime(2026, 6, 21, 12, 0, tzinfo=timezone.utc))
    assert switch is not None and 1 <= switch[0] <= 60


def test_each_grid_source_has_an_icon_in_its_colour_and_each_station_its_mark():
    for name in (*render.FUEL_ORDER, "renewables", *render.MARS_ICONS.values()):
        icon = render._fuel_icon(name, (37, 99, 235), 13)
        assert icon is not None and icon.height == 13, name
        opaque = [pixel for pixel in icon.get_flattened_data() if pixel[3] > 200]
        assert opaque and all(pixel[:3] == (37, 99, 235) for pixel in opaque), name
    # A source colour too close to the page is moved toward the ink until it reads.
    assert render._legible((203, 213, 225), (255, 255, 255), (20, 28, 34)) != (203, 213, 225)
    assert render._legible((37, 99, 235), (255, 255, 255), (20, 28, 34)) == (37, 99, 235)
    for station in render.STATIONS:
        logo = render._station_logo(station)
        assert logo is not None and logo.height == render.STATION_LOGO_HEIGHT
    assert render._station_logo("mir") is None


def test_the_mars_feed_is_asked_again_every_two_hours():
    from plugins.planet_now import planet_now

    assert planet_now.MARS_REFRESH == 2 * planet_now.HOUR
    # Both the regular load and the single-photo cache upgrade use it; the photos stay usable 4 days.
    text = Path(planet_now.__file__).read_text(encoding="utf-8")
    assert text.count("MARS_REFRESH, 4 * DAY") == 1 and text.count("load_mars(") == 3


def test_the_slow_mars_feed_waits_longer_than_the_rest_and_is_asked_last(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from plugins.planet_now import planet_now
    from runtime.refresh_contracts import TaskContext

    asked = []

    def json_request(_method, url, **kwargs):
        asked.append((url, kwargs["timeout"], kwargs["params"]["category"]))
        return SimpleNamespace(data={"images": []})

    monkeypatch.setattr(sources, "get_http_client", lambda: SimpleNamespace(request_json=json_request))
    with pytest.raises(ValueError):
        sources.fetch_mars(TaskContext.never_cancelled(deadline_monotonic=10 ** 9))
    # A cold answer takes 14 to 18 s: the read may wait 30 s, the other feeds keep their 15.
    assert asked == [(sources.MARS_URL, (4, 30), "mars2020")] and sources.REQUEST_TIMEOUT == (4, 15)

    order = []
    clock = [0.0]

    def book_load(source, *_args, **_kwargs):
        order.append((source.name, source.timeout_seconds, source.min_remaining_seconds))
        return {"data": {}}

    plugin = planet_now.PlanetNow({"id": "planet_now"})
    monkeypatch.setattr(plugin, "_book", lambda: SimpleNamespace(load=book_load))
    monkeypatch.setattr(plugin, "cache_dir", lambda **_kwargs: tmp_path)
    monkeypatch.setattr(planet_now, "combined_provenance", lambda _: {})
    monkeypatch.setattr(planet_now, "load_thumbnails", lambda *_args, **_kwargs: {})
    now = datetime.fromtimestamp(1796406423, timezone.utc)
    context = TaskContext.never_cancelled(deadline_monotonic=50.0, clock=lambda: clock[0])
    plugin._refresh({}, now, allow_network=True, context=context)
    # Every other feed has had its turn before Mars may wait its 32 s, pictures keeping 8 s.
    assert order[-1] == ("mars", 32, 12.0) and [name for name, *_ in order].count("mars") == 1
    order.clear()
    clock[0] = 20.0
    plugin._refresh({}, now, allow_network=True, context=context)
    assert order[-1] == ("mars", 22.0, 12.0)


def test_the_iss_lines_always_fill_the_column_to_the_cards_foot():
    assert render.ISS_LINE_SIZES[1] >= 16 and min(render.ISS_LINE_SIZES) >= 11


def test_wikipedias_most_read_line_is_marked_by_its_globe_on_fire_not_a_text_tag(monkeypatch):
    drawn = []
    original = render._chip
    monkeypatch.setattr(render, "_chip", lambda canvas, xy, text, **kwargs: drawn.append(text) or original(canvas, xy, text,
                                                                                                         **kwargs))
    hot = render._hot_wiki()
    assert hot is not None and hot.height == render.HOT_WIKI_HEIGHT
    # The flames are the art's own colours: red and orange pixels around the grey globe.
    assert any(r > 200 and g < 140 and b < 80 and a > 200 for r, g, b, a in hot.get_flattened_data())
    for night in (False, True):
        assert render._logo("wikipedia", night) is not None

    render.render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": "day"}},
                       datetime(2026, 10, 25, 8, 5, tzinfo=sources.PACIFIC), {})

    assert "维基热读" not in drawn


def test_the_iss_place_is_led_by_the_countrys_flag_or_the_oceans_emblem():
    from plugins.planet_now import render as page

    names = {"CN", "US", "ID", "BR", "AR", "ZA", "GL", "MN"}
    assert all(page._asset(f"flags/{code.lower()}", page.PLACE_MARK_HEIGHT) is not None for code in names)
    for ocean in page.OCEAN_EMBLEMS.values():
        assert page._asset(f"oceans/{ocean}", page.PLACE_MARK_HEIGHT + 4) is not None
    assert page._coordinates(18.4, -163.2) == "北纬 18° 西经 163°"
    assert page._coordinates(-8.8, 108.0) == "南纬 9° 东经 108°"
    # Mean solar time: 15° of longitude is an hour from Greenwich.
    assert page._solar_time(datetime(2026, 10, 30, 4, 0, tzinfo=page.timezone.utc), -165) == "17:00"


def test_jpl_fireballs_read_their_place_time_and_energy():
    payload = {"fields": ["date", "energy", "impact-e", "lat", "lat-dir", "lon", "lon-dir", "alt", "vel"],
               "data": [["2026-10-04 03:14:45", "5.4", "0.18", "41.8", "S", "173.1", "W", "26.9", "13.8"],
                        ["2026-09-15 11:26:13", "2.2", None, "37.6", "N", "161.6", "E", "37.0", None],
                        ["2026-09-11 10:18:03", "6.1", "0.2", None, None, None, None, None, None]]}

    rows = sources.normalize_fireballs(payload)["fireballs"]

    assert [(row["lat"], row["lon"], row["impact_kt"]) for row in rows] == [(-41.8, -173.1, 0.18), (37.6, 161.6, None)]
    assert rows[0]["time"] == "2026-10-04T03:14:45+00:00"
    assert sources.valid_fireballs({"fireballs": []}) and not sources.valid_fireballs({})


def test_the_newest_recent_fireball_marks_the_iss_map():
    now = datetime(2026, 10, 29, 21, 57, tzinfo=sources.PACIFIC)
    payload = _payload()
    payload["fireballs"] = {"data": {"fireballs": [{"time": "2026-10-04T03:14:45+00:00", "lat": -41.8, "lon": 60.0,
                                                    "impact_kt": 0.18}]}}

    assert render.latest_fireball(payload, now)["impact_kt"] == 0.18
    assert render.latest_fireball(payload, datetime(2026, 12, 30, tzinfo=sources.PACIFIC)) is None
    page = render.render_page((800, 480), payload, {}, now, {}).convert("RGB")
    assert render.FIREBALL_COLOURS[0] in set(page.crop((300, 270, 790, 470)).get_flattened_data())


CAISO_STATS = {
    "gridstatus": ["Normal"], "renewablesPercent": 19, "currentCo2intensity": 0.2034909229999784,
    "currentCo2": 5417, "currentBatteries": 7553, "slotDate": "11/02/2026 16:35",
}


def test_caisos_summary_gives_status_share_intensity_and_batteries():
    stats = sources.parse_grid_stats(CAISO_STATS)

    assert stats == {"status": "Normal", "status_zh": "电网正常", "severity": "ok", "renewables_percent": 19.0,
                     "co2_intensity": 0.203, "co2_tph": 5417.0, "batteries_mw": 7553.0, "time": "16:35"}
    assert sources.valid_grid_stats(stats)
    alert = sources.parse_grid_stats({**CAISO_STATS, "gridstatus": ["EEA 1"], "currentBatteries": -4800})
    assert (alert["status_zh"], alert["severity"], alert["batteries_mw"]) == ("一级能源紧急", "alert", -4800.0)
    unknown = sources.parse_grid_stats({**CAISO_STATS, "gridstatus": ["Something New"]})
    assert (unknown["status_zh"], unknown["severity"]) == ("Something New", "alert")
    assert sources.parse_grid_stats({"gridstatus": [], "currentCo2intensity": "n/a"}) == {}
    assert not sources.valid_grid_stats({})


def _grid_labels(monkeypatch, payload):
    canvas = render.PageCanvas(render._palette({}))
    labels = []
    original_text, original_pill = canvas.text, canvas.pill
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs: (
        labels.append(str(text)), original_text(xy, text, *args, **kwargs))[1])
    monkeypatch.setattr(canvas, "pill", lambda xy, text, *args, **kwargs: (
        labels.append(f"pill:{text}"), original_pill(xy, text, *args, **kwargs))[1])
    render._grid(canvas, payload)
    return labels


def test_the_grid_card_shows_caisos_status_intensity_and_charging_batteries(monkeypatch):
    payload = _payload()
    payload["grid_stats"] = {"data": sources.parse_grid_stats({**CAISO_STATS, "renewablesPercent": 41,
                                                               "currentBatteries": -5200})}
    labels = _grid_labels(monkeypatch, payload)

    assert "pill:电网正常" in labels and "41%" in labels and "0.20" in labels and "t/MWh" in labels
    # The fixture's noon batteries charge (-2500 in the mix CSV): their row reads CAISO's load.
    assert "-5.2" in labels and "充电" in labels

    # Without the summary the card keeps its own share and the GW line.
    plain = _grid_labels(monkeypatch, _payload())
    assert not any(label.startswith("pill:") for label in plain) and "充电" not in plain
    assert any(label.endswith(" GW") and "/" in label for label in plain)


def test_the_grid_summary_is_its_own_optional_feed():
    from plugins.planet_now import planet_now

    text = Path(planet_now.__file__).read_text(encoding="utf-8")
    assert '"grid_stats": load("grid_stats", sources.fetch_grid_stats' in text
    assert "grid_stats" not in planet_now.CORE_FEEDS


@pytest.mark.parametrize("mode", ["day", "night"])
def test_grid_status_keeps_the_full_label_in_the_public_font_header(monkeypatch, mode):
    from utils.fonts import load_font

    canvas = render.PageCanvas(render._palette({"_inkypi_theme": {"mode": mode}}))
    font_path = Path(__file__).resolve().parents[1] / "src/static/fonts/NotoSansSC-VF.ttf"
    monkeypatch.setattr(canvas, "font", lambda size, bold=True: load_font(font_path, size))
    drawn = []
    original = canvas.pill

    def pill(xy, text, size, **options):
        width = original(xy, text, size, **options)
        drawn.append((xy, text, size, width, options))
        return width

    monkeypatch.setattr(canvas, "pill", pill)
    # The original public-font header leaves 51 px after its 6 px logo gap.
    render._grid_status(canvas, sources.parse_grid_stats(CAISO_STATS), (508, 565), 58)

    assert len(drawn) == 1
    xy, text, size, width, options = drawn[0]
    assert text == "电网正常" and size == 10
    assert xy == (508, 67) and xy[0] + width <= 565 - 6
    assert options == {"fill": "grid", "color": "paper", "pad": 5, "height": 16}


@pytest.mark.parametrize("mode", ["day", "night"])
def test_grid_status_keeps_the_original_pixels_when_standard_padding_fits(mode):
    palette = render._palette({"_inkypi_theme": {"mode": mode}})
    actual, reference = render.PageCanvas(palette), render.PageCanvas(palette)
    stats = sources.parse_grid_stats(CAISO_STATS)
    span = (508, 508 + actual.width(stats["status_zh"], 10) + 12 + 6)

    render._grid_status(actual, stats, span, 58)
    reference.pill((508, 67), "电网正常", 10, fill="grid", color="paper", pad=6, height=16)

    assert actual.image.tobytes() == reference.image.tobytes()


def test_nasas_exoplanet_archive_gives_the_confirmed_planet_count():
    assert sources.parse_exoplanets([{"count(*)": 6464}]) == {"count": 6464}
    assert sources.valid_exoplanets({"count": 6464})
    # An empty answer or a count no one could believe is not a reading.
    for payload in ([], [{}], [{"count(*)": "n/a"}], [{"count(*)": 12}], {"count(*)": 6464}):
        assert sources.parse_exoplanets(payload) == {}
    assert not sources.valid_exoplanets({})


def test_the_space_card_header_counts_the_known_exoplanets(monkeypatch):
    drawn = []
    original = render._chip
    monkeypatch.setattr(render, "_chip", lambda canvas, xy, text, **kwargs: drawn.append(text) or original(canvas, xy, text,
                                                                                                         **kwargs))
    payload = _payload()
    payload["exoplanets"] = {"data": {"count": 6464}}
    now = datetime(2026, 10, 25, 8, 5, tzinfo=sources.PACIFIC)
    render.render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, now, {})
    assert "系外行星 6,464" in drawn

    drawn.clear()
    render.render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": "day"}}, now, {})
    assert not any(text.startswith("系外行星") for text in drawn)


def test_the_exoplanet_count_is_a_weekly_optional_feed():
    from plugins.planet_now import planet_now

    text = Path(planet_now.__file__).read_text(encoding="utf-8")
    assert '"exoplanets": load("exoplanets", sources.fetch_exoplanets, 7 * DAY' in text
    assert "exoplanets" not in planet_now.CORE_FEEDS


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_header_names_the_sources_by_their_logos_between_the_title_and_the_date(monkeypatch, mode):
    drawn = []
    original = render.PageCanvas.text
    monkeypatch.setattr(render.PageCanvas, "text", lambda self, xy, text, *args, **kwargs: drawn.append(str(text)) or original(
        self, xy, text, *args, **kwargs))
    now = datetime(2026, 11, 10, 11, 12, tzinfo=sources.PACIFIC)

    image = render.render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": mode}}, now, {})

    # No subtitle in words, no decorative art: a row of official logos, clear of the title and the date.
    assert "卫星 · 电网 · 热度 · 太空" not in drawn
    left, right = image.info["header_sources"]
    assert 230 < left < right < 640
    paper = image.getpixel((5, 5))
    row = image.crop((left, 8, right + 1, 48))
    assert sum(pixel != paper for pixel in row.get_flattened_data()) > 2000
    # The space sources stay when the row is tight: the spare ones go first.
    def fresh():
        return render.PageCanvas(render._palette({"_inkypi_theme": {"mode": mode}}))

    def expected(names, left, right):
        page = fresh()
        logos = [render._header_logo(name, mode == "night") for name in names]
        width = sum(logo.width for logo in logos) + render.HEADER_LOGO_GAP * (len(logos) - 1)
        end = paste_source_logos(page.image, logos, round((left + right - width) / 2), 28, render.HEADER_LOGO_GAP)
        return page.image.tobytes(), end - width, width

    canvas = fresh()
    pixels, start, width = expected(render.HEADER_LOGOS, 0, 2000)
    assert render._header_sources(canvas, 0, 2000) == (start, start + width) and canvas.image.tobytes() == pixels
    canvas = fresh()
    kept = [name for name in render.HEADER_LOGOS if name != render.HEADER_LOGO_SPARE[0]]
    pixels, start, tight = expected(kept, 0, width - 1)
    assert render._header_sources(canvas, 0, width - 1) == (start, start + tight) and canvas.image.tobytes() == pixels
    assert tight < width and kept[-1] == render.HEADER_LOGOS[-1]
    assert render._header_sources(canvas, 0, 5) is None


# celestrak.org/NORAD/elements/gp.php?CATNR=25544&FORMAT=json on 2026-12-04.
ISS_ELEMENTS = [{"OBJECT_NAME": "ISS (ZARYA)", "OBJECT_ID": "1998-067A", "EPOCH": "2026-12-04T00:54:11.497248",
                 "MEAN_MOTION": 15.49706978, "ECCENTRICITY": 0.00073496, "INCLINATION": 51.6304,
                 "RA_OF_ASC_NODE": 179.5108, "ARG_OF_PERICENTER": 93.6267, "MEAN_ANOMALY": 266.5563,
                 "EPHEMERIS_TYPE": 0, "CLASSIFICATION_TYPE": "U", "NORAD_CAT_ID": 25544, "ELEMENT_SET_NO": 999,
                 "REV_AT_EPOCH": 59808, "BSTAR": 0.00012989635, "MEAN_MOTION_DOT": 6.892e-5, "MEAN_MOTION_DDOT": 0}]


def test_the_station_is_placed_from_its_orbital_elements():
    elements = sources.parse_iss_elements(ISS_ELEMENTS)
    assert sources.valid_iss_elements(elements) and elements["epoch"] == "2026-12-04T00:54:11.497248+00:00"

    # wheretheiss.at's own reading seventeen hours after the set's epoch (timestamp 1796406423):
    # latitude -25.614, longitude 173.533, 428.0 km up at 27,551 km/h, in daylight.
    iss = sources.iss_position(elements, datetime.fromtimestamp(1796406423, timezone.utc))

    assert abs(iss["lat"] - -25.614) < 0.3 and abs(iss["lon"] - 173.533) < 0.3
    assert abs(iss["altitude"] - 428.0) < 8 and abs(iss["velocity"] - 27551) < 40
    assert iss["daylight"] is True and iss["ascending"] is True
    assert iss["time"] == "2026-12-04T17:47:03+00:00"
    # Half an orbit on it is heading south on the other side of the world.
    later = sources.iss_position(elements, datetime.fromtimestamp(1796406423 + 46 * 60, timezone.utc))
    assert later["ascending"] is False and later["lat"] > 0
    # Anything that is not the station's own plausible set is refused, and so never kept.
    for broken in ([], {}, [{**ISS_ELEMENTS[0], "NORAD_CAT_ID": 20580}], [{**ISS_ELEMENTS[0], "INCLINATION": 97.4}],
                   [{**ISS_ELEMENTS[0], "MEAN_MOTION": "15.5"}], [{**ISS_ELEMENTS[0], "EPOCH": "soon"}]):
        with pytest.raises(ValueError):
            sources.parse_iss_elements(broken)
    assert not sources.valid_iss_elements({"lat": 1.0, "lon": 2.0}) and not sources.valid_iss_elements(None)


def test_the_land_under_the_station_is_named_from_the_pages_own_map():
    places = {(37.55, -121.99): "US", (39.9, 116.4): "CN", (48.85, 2.35): "FR", (-29.6, 28.3): "LS",
              (-80.0, 0.0): "AQ", (0.0, -150.0): "", (-55.0, 100.0): ""}
    assert {point: render.country_at(*point) for point in places} == places
    index, codes = render._countries()
    # Every country on the map has a Chinese name and a flag to go with it.
    assert set(codes) <= set(render.COUNTRY_NAMES)
    assert all((render.ASSETS / "flags" / f"{code.lower()}.png").is_file() for code in codes)
    assert index.size == (720, 360) and max(index.getextrema()) == len(codes)


def test_the_station_card_names_the_country_without_a_position_service(monkeypatch):
    drawn = []
    original = render.SpaceCanvas.text
    monkeypatch.setattr(render.SpaceCanvas, "text",
                        lambda self, xy, text, *args, **kwargs: drawn.append(text) or original(self, xy, text, *args, **kwargs))
    payload = _payload()
    payload["iss"] = {"data": {"lat": 35.0, "lon": 105.0, "altitude": 420.0, "velocity": 27560.0, "daylight": True,
                               "ascending": True, "time": "2026-10-25T08:05:00-07:00"}}

    render.render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}},
                       datetime(2026, 10, 25, 8, 5, tzinfo=sources.PACIFIC), {})

    assert "中国上空" in drawn and "国际空间站 · 日照中" in drawn
    drawn.clear()
    payload["iss"]["data"].update(lat=0.0, lon=-150.0)
    render.render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}},
                       datetime(2026, 10, 25, 8, 5, tzinfo=sources.PACIFIC), {})
    assert "太平洋上空" in drawn


def test_wikipedia_portraits_stand_in_for_a_listed_picture_that_is_gone(monkeypatch):
    listed = "https://upload.wikimedia.org/wikipedia/commons/thumb/5/53/Tang.png/120px-Tang.png"
    english = "https://thumb.wikimedia.org/wikipedia/commons/thumb/d/d6/Tang_2023.jpg/120px-Tang_2023.jpg?utm_source=x"
    chinese = "https://thumb.wikimedia.org/wikipedia/commons/thumb/a/a1/Wu.jpg/120px-Wu.jpg"
    people = {"stations": [{"station": "tiangong", "crew": [
        {"name": "Tang Hongbo", "wiki": "Tang Hongbo", "image": listed},
        {"name": "Wu Yi", "wiki": "Wu Yi (taikonaut)", "image": ""},
        {"name": "Zhu Yangzhu", "wiki": "Zhu Yangzhu", "image": listed}]}]}
    asked = []
    answers = {
        "en": {"query": {"pages": [
            {"title": "Tang Hongbo", "langlinks": [{"title": "汤洪波"}], "thumbnail": {"source": english}},
            {"title": "Wu Yi (taikonaut)", "langlinks": [{"title": "武毅"}]},
            {"title": "Zhu Yangzhu", "thumbnail": {"source": "https://example.com/elsewhere.jpg"}}]}},
        "zh": {"query": {"pages": [{"title": "汤洪波", "thumbnail": {"source": "https://thumb.wikimedia.org/x.jpg"}},
                                   {"title": "武毅", "thumbnail": {"source": chinese}}]}},
    }

    def answer(url, _context, **kwargs):
        asked.append(kwargs["params"])
        return answers["zh" if "zh." in url else "en"]

    monkeypatch.setattr(sources, "_json", answer)

    crew = sources.add_chinese_names(people, None)["stations"][0]["crew"]

    # The English article's picture, else the Chinese one's; never one from a host the page does not allow.
    assert [person.get("portrait") for person in crew] == [english, chinese, None]
    assert all("pageimages" in params["prop"] and params["pithumbsize"] == 120 for params in asked)


def test_a_refresh_asks_for_the_spare_portrait_only_where_the_listed_one_did_not_come(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from plugins.planet_now import planet_now
    from runtime.refresh_contracts import TaskContext

    here, gone, spare = (f"https://upload.wikimedia.org/{name}.jpg" for name in ("here", "gone", "spare"))
    crew = [{"name": "A", "image": here, "portrait": "https://upload.wikimedia.org/unused.jpg"},
            {"name": "B", "image": gone, "portrait": spare}, {"name": "C", "image": ""}]
    kept = {"people": {"stations": [{"station": "tiangong", "crew": crew}]},
            "iss_elements": sources.parse_iss_elements(ISS_ELEMENTS)}
    asked = []

    def thumbnails(urls, *_args, **_kwargs):
        asked.append([url for url in urls if url])
        return {url: Image.new("RGB", (8, 8)) for url in urls if url in (here, spare)}

    plugin = planet_now.PlanetNow({"id": "planet_now"})
    monkeypatch.setattr(plugin, "_book", lambda: SimpleNamespace(
        load=lambda source, *_args, **_kwargs: {"data": kept.get(source.name, {})}))
    monkeypatch.setattr(plugin, "cache_dir", lambda **_kwargs: tmp_path)
    monkeypatch.setattr(planet_now, "combined_provenance", lambda _: {})
    monkeypatch.setattr(planet_now, "load_thumbnails", thumbnails)
    now = datetime.fromtimestamp(1796406423, timezone.utc)

    payload, images = plugin._refresh({}, now, allow_network=True,
                                      context=TaskContext.never_cancelled(deadline_monotonic=10 ** 9))

    # The photographs first (none here), then the small pictures, then the spare portrait.
    assert asked == [[], [here, gone], [spare]] and set(images) == {here, spare}
    # The station's place is worked out for the moment of the drawing from the kept elements.
    assert abs(payload["iss"]["data"]["lat"] - -25.614) < 0.3 and payload["iss"]["data"]["time"] == now.isoformat()


@pytest.mark.parametrize("mode", ["day", "night"])
def test_a_crew_member_without_any_portrait_is_a_grey_figure_and_the_spare_one_is_drawn(mode):
    theme = {"_inkypi_theme": {"mode": mode}}
    now = datetime(2026, 10, 25, 8, 5, tzinfo=sources.PACIFIC)
    payload = _payload()
    first = payload["people"]["data"]["stations"][0]["crew"][0]
    first["image"], first["portrait"] = "https://upload.wikimedia.org/gone.png", "https://thumb.wikimedia.org/spare.jpg"
    palette = render._palette(theme)

    def colours(images):
        page = render.render_page((800, 480), payload, theme, now, images)
        left, top, right, bottom = render.CARDS["space"]
        wall = page.crop((right - 176, top, right, bottom))
        return {colour: count for count, colour in wall.getcolors(wall.width * wall.height)}

    bare = colours({})
    # Head and shoulders in the rule's grey on the panel's disc, for each of the four.
    assert bare.get(palette["rule"], 0) > 4 * 60 and bare.get(palette["panel"], 0) > 4 * 60
    with_spare = colours({"https://thumb.wikimedia.org/spare.jpg": Image.new("RGB", (120, 160), (200, 30, 200))})
    assert with_spare.get((200, 30, 200), 0) > 200 and (200, 30, 200) not in bare


@pytest.mark.parametrize("now_at, supply, peak_at", [("07:45", 27555, "18:15"), ("16:55", 29600, "18:00"),
                                                     ("17:55", 24000, "18:15")])
def test_the_evening_peaks_tag_never_covers_the_reading_for_now(monkeypatch, now_at, supply, peak_at):
    original, boxes = render._chart_tag, []

    def tag(canvas, xy, text, fill, color, box, anchor="mm"):
        width = canvas.width(text, 9) + 8
        left = min(max(xy[0] - width / 2, box[0]), box[2] - width)
        boxes.append((left, xy[1] - 7, left + width, xy[1] + 7))
        return original(canvas, xy, text, fill, color, box, anchor)

    monkeypatch.setattr(render, "_chart_tag", tag)
    grid = {"series": [{"time": "00:00", "gas": 20000}, {"time": now_at, "gas": supply}], "demand": [{"mw": supply}],
            "forecast": [{"time": time, "mw": mw} for time, mw in ((now_at, supply), (peak_at, 29621), ("23:55", 22000))],
            "peak": {"time": peak_at, "mw": 29621}}
    canvas = render.PageCanvas(render._palette({}))
    render._supply_chart(canvas, grid, (610, 96, 778, 242))

    now, peak = boxes
    assert now[1] >= 96 and peak[1] >= now[3]


def test_search_titles_take_their_capitals_past_commas_hyphens_and_apostrophes():
    assert [render._search_title(text) for text in (
        "william, prince of wales", "jerry o'connell", "aikman espn crew exchange", "spider-man", "women's world cup",
        "nfl, nba scores", "iPhone 17", "49ers vs rams", "49ers vs. rams", "nba's u.s. open, j.d. vance",
        "at&t outage")] == [
        "William, Prince of Wales", "Jerry O'Connell", "Aikman ESPN Crew Exchange", "Spider-Man", "Women's World Cup",
        "NFL, NBA Scores", "iPhone 17", "49ers vs Rams", "49ers vs. Rams", "NBA's U.S. Open, J.D. Vance",
        "AT&T Outage"]
