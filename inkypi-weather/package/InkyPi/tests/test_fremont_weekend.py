import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import ImageColor

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.fremont_weekend import render, sources  # noqa: E402
from plugins.fremont_weekend.fremont_weekend import FremontWeekend  # noqa: E402
from plugins.base_plugin.render_provenance import read_source_provenance, SourceProvenance  # noqa: E402

NOW = datetime(2026, 12, 21, 13, 20, tzinfo=sources.PACIFIC)


@pytest.mark.parametrize("mode,palette", [("day", render.DAY), ("night", render.NIGHT)])
def test_venue_marks_share_row_colors_and_all_four_addresses_have_pins(mode, palette, monkeypatch):
    data = {"weather": {}, "agenda": [], "alerts": {}, "library": {"address": "2400 Stevenson Blvd"},
            "market": {"address": "4039 Bay St."}, "mission": {"address": "43600 Mission Blvd."},
            "hills": {"address": "8000 Patterson Ranch Road"}}
    addresses = {data[key]["address"] for key in ("library", "market", "mission", "hills")}
    positions = {}
    draw_text = render.PageCanvas.text

    def record(c, xy, text, size=14, *args, **kwargs):
        width = draw_text(c, xy, text, size, *args, **kwargs)
        if text in addresses:
            assert width == c.width(text, size)  # Every address still fits in full.
            x, y = xy
            positions[text] = (x - round(width) if kwargs.get("anchor") == "rm" else x, y)
        return width

    monkeypatch.setattr(render.PageCanvas, "text", record)
    colors = {key: ImageColor.getrgb(value) for key, value in palette.items()}
    with render.render_page((800, 480), {"_inkypi_theme": {"mode": mode}}, data, NOW, {},
                            {"weather": {"state": "live"}}) as image:
        assert positions.keys() == addresses
        for name, box, backdrop, ink, pin in (
            ("library", (15, 127, 54, 154), "blue", "paper", "paper"),
            ("market", (718, 127, 786, 158), "warm", "ink", "red"),
            ("mission", (724, 236, 786, 267), "tint", "green", "green"),
            ("hills", (724, 345, 786, 376), "tint", "green", "green"),
        ):
            with image.crop(box) as mark:
                pixels = {rgb: count for count, rgb in mark.getcolors(mark.width * mark.height)}
                assert pixels[colors[backdrop]] > mark.width * mark.height // 8
                assert colors[ink] in pixels
            left, y = positions[data[name]["address"]]
            x = left - (10 if name == "library" else 11)
            assert image.getpixel((x, y-2)) == colors[backdrop]  # Pin cut-out
            assert image.getpixel((x, y+5)) == colors[pin]  # Tip


def library(*definitions):
    events = {str(i): {"definition": {"start": "2026-12-26T10:00", "end": "2026-12-26T11:00",
                                      "branchLocationId": "FRM", "title": "Workshop", **d}}
              for i, d in enumerate(definitions)}
    return '<script type="application/json">' + json.dumps({"entities": {"events": events}}) + "</script>"


def test_fremont_only_cancellations_and_later_sessions():
    data = sources.library(library({}, {"title": "Cancelled", "isCancelled": True},
                                   {"title": "Elsewhere", "branchLocationId": "NWK"},
                                   {"title": "Later", "start": "2027-01-02T11:00", "end": "2027-01-02T12:00"}))
    assert [r["title"] for r in data["events"]] == ["Workshop", "Later"]
    assert [r["title"] for r in sources.agenda(data, NOW)] == ["Workshop", "Later"]
    during = datetime(2026, 12, 26, 10, 30, tzinfo=sources.PACIFIC)
    assert len(sources.agenda(data, during)) == 2
    assert sources.agenda(data, during + timedelta(hours=1))[0]["title"] == "Later"
    assert sources.friday(NOW).isoformat() == "2026-12-25"
    assert sources.friday(NOW + timedelta(days=6)) == sources.friday(NOW)
    assert sources.friday(NOW + timedelta(days=7)).isoformat() == "2027-01-01"


@pytest.mark.parametrize("url", ["https://www.ebparks.org.example.org/a.jpg", "http://www.ebparks.org/a",
                                "https://example.org@www.ebparks.org/sites/default/a.jpg", "//localhost/"])
def test_covers_reject_non_provider_urls(url):
    assert not sources.safe_image(url)


def test_seasonal_gate_hours_and_daylight_saving():
    rows = ["January-February: 7am-6pm", "March: 7am-7pm", "April-September: 8am-8pm",
            "October: 8am-7pm", "Nov. 1-27: 8am-6pm", "Nov. 28-Dec. 31: 7am-6pm"]
    assert sources.gate_hours(rows, NOW.date()) == "07:00–18:00"
    assert sources.gate_hours(rows, NOW.replace(month=11, day=27).date()) == "08:00–18:00"
    assert sources.gate_hours(rows, NOW.replace(month=3, day=8).date()) == "07:00–19:00"
    assert sources.gate_hours(["Hours unknown"], NOW.date()) == ""


def test_alerts_filtered_and_empty_does_not_imply_open():
    raw = """<table><tr><td>Trail Closure Posted</td><td>Tilden</td><td>Other</td></tr>
    <tr><td>Area Closure Posted</td><td>Mission Peak</td><td>Flooding</td></tr></table>"""
    assert sources.alerts(raw)["notices"] == ["Mission Peak · 区域关闭 · Flooding"]
    with pytest.raises(ValueError):
        sources.alerts("<html>temporarily unavailable</html>")


def test_display_is_offline_and_supports_repainting(tmp_path, monkeypatch):
    monkeypatch.setenv("FREMONT_WEEKEND_CACHE_DIR", str(tmp_path))
    client = SimpleNamespace()
    calls = []

    def read(method, url, **kw):
        calls.append(url)
        assert kw["max_bytes"] and kw["timeout"]
        if url == sources.LIBRARY:
            return SimpleNamespace(data=library({"title": "画画周末" * 80}))
        raise ValueError

    monkeypatch.setattr(client, "request_text", read, raising=False)
    monkeypatch.setattr(sources, "get_http_client", lambda: client)
    plugin = FremontWeekend({"id": "fremont_weekend"})
    monkeypatch.setattr(sources, "local_now", lambda: NOW)
    cfg = SimpleNamespace(get_resolution=lambda: (800, 480), get_config=lambda key: "horizontal")
    settings = {"_inkypi_theme": {"mode": "day"}}
    with plugin.generate_image(settings, cfg) as day:
        assert day.size == (800, 480)
        assert read_source_provenance(day) == SourceProvenance.STALE_CACHE
        assert sources.LIBRARY in calls
        calls.clear()
        with plugin.generate_image({"_cached_render_only": True, "_inkypi_theme": {"mode": "night"}}, cfg) as night:
            assert not calls
            assert day.tobytes() != night.tobytes()
            assert read_source_provenance(night) == SourceProvenance.STALE_CACHE


def test_library_holiday_overrides_regular_hours():
    page = json.loads(library({}).split(">", 1)[1].split("<")[0])
    data = page["entities"]
    data["locations"] = {"FRM": {"hours": [
        {"timeRef": "friday", "openTime": "T10:00", "closeTime": "T17:00"},
        {"timeRef": "saturday", "openTime": "T10:00", "closeTime": "T17:00"}],
        "specialHoursIds": ["day", "eve"]}}
    data["specialHours"] = {"day": {"startDate": "2026-12-25", "endDate": "2026-12-25"},
                            "eve": {"startDate": "2026-12-26", "endDate": "2026-12-26", "closeTime": "T15:00"}}
    result = sources.library('<script type="application/json">' + json.dumps(page) + '</script>')
    assert sources.library_hours(result, sources.friday(NOW)) == "闭馆"
    assert sources.library_hours(result, sources.friday(NOW) + timedelta(days=1)) == "10:00–15:00"


def test_market_gate_and_fees_are_not_confused():
    page = """<div class="market__top__right"><span id="address">Bay St., Fremont</span>
      <div class="paragraph--type--market-days">Sundays
        <div class="field--name-field-open-time">9:00 am - 2:00 pm</div>
      </div></div>"""
    assert sources.market(page)["hours"] == "09:00–14:00"
    assert sources.market(page)["address"] == "Bay St."
    with pytest.raises(ValueError):
        sources.market(page.replace("Sundays", "Fridays"))
    park = """<div class="field--hours"><p>Ohlone College Entrance</p><p>Daily, year-round, 6am-10pm</p>
      <p>Stanford Avenue Entrance</p><p>Apr 1 - Dec 22, 6:30am - 9pm</p></div>
      <p>The college charges a $4 parking fee.</p>"""
    assert sources.park(park, "mission")["schedule"] == ["06:00–22:00"]
    assert sources.park(park, "mission")["parking"] == "$4"


def test_bad_daily_forecast_is_skipped_not_shifted():
    payload = {"time": ["2026-12-25", "2026-12-26"], "temperature_2m_min": [None, 8.4],
               "temperature_2m_max": [11, 15.9], "weather_code": [1, 3], "precipitation_probability_max": [5, 34],
               "sunset": ["2026-12-25T16:55", "2026-12-26T16:56"]}
    assert sources.weather(json.dumps({"daily": payload})) == {"days": {
        "2026-12-26": {"lo": 8, "hi": 16, "code": 3, "rain": 34, "sunset": "16:56"}}}


def test_cache_only_without_any_sources_renders_honest_placeholders(tmp_path, monkeypatch):
    monkeypatch.setenv("FREMONT_WEEKEND_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "fetch", lambda *args: pytest.fail("network requested"))
    cfg = SimpleNamespace(get_resolution=lambda: (640, 384), get_config=lambda key: "horizontal")
    plugin = FremontWeekend({"id": "fremont_weekend"})
    with plugin.generate_image({"_inkypi_theme": {"mode": "day"}, "_theme_render_only": True}, cfg) as image:
        assert image.size == (640, 384)
        assert read_source_provenance(image) == SourceProvenance.LOCAL_FALLBACK
