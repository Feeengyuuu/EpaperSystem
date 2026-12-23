import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.bay_alerts import sources  # noqa: E402
from plugins.bay_alerts.bay_alerts import BayAlerts  # noqa: E402
from plugins.bay_alerts import render  # noqa: E402
from plugins.bay_alerts.render import attention_items, listed_quakes, plan_column, render_page  # noqa: E402
from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance  # noqa: E402

NOW = datetime(2026, 10, 21, 13, 0, tzinfo=sources.PACIFIC)
HOME = sources.DEFAULT_HOME


AFD_TEXT = """
000
FXUS66 KMTR 022239
AFDMTR

Area Forecast Discussion
National Weather Service San Francisco CA
239 PM PST Mon Nov 2 2026

.KEY MESSAGES...
Updated at 228 PM PST Mon Nov 2 2026

 - Hazardous beach conditions through Tuesday evening and again
   Thursday through Saturday

 - Light to moderate rain across North Bay tonight through
   Tuesday; light rain across rest of Bay Area

 - Seasonal to slightly below normal temps through midweek;
   warming trend and above normal temps late week into weekend

&&

.SHORT TERM...
Issued at 228 PM PST Mon Nov 2 2026
 - Not a key message
&&
"""
AIR_RSS = """<?xml version="1.0" encoding="utf-8" ?>
<rss version="2.0"><channel><title>Air Alerts for the San Francisco Bay Area</title>
<item><title>Spare the Air Status for Wednesday, October 21, 2026</title>
<date>Wednesday, October 21, 2026</date><description>{today}</description></item>
<item><title>Spare the Air Status for Thursday, October 22, 2026</title>
<date>Thursday, October 22, 2026</date><description>{tomorrow}</description></item>
</channel></rss>"""


# California's weekly readings as the Epidata snapshot lists them: one CSV row per week, named by
# the Saturday it ends on (weeks 2026-41, 43 and 42 here).
FLU = "reference_time,report_time,value" + chr(10) + "".join(
    f"{saturday},2026-11-06T16:18:57Z,{round(100 * ili / patients, 5)}" + chr(10)
    for saturday, ili, patients in (("2026-10-17", 8880, 272225), ("2026-10-31", 11459, 272493),
                                    ("2026-10-24", 10662, 274951)))


@pytest.fixture(autouse=True)
def quiet_extras(monkeypatch):
    """No test reaches the NWS discussion or the Air District: they read the samples above."""
    monkeypatch.setattr(sources, "fetch_key_messages",
                        lambda _ctx: {**sources.parse_key_messages(AFD_TEXT), "issued": NOW.isoformat(),
                                      "office": "KMTR"})
    monkeypatch.setattr(sources, "fetch_spare_the_air",
                        lambda _ctx: sources.parse_spare_the_air(AIR_RSS.format(today="No Alert", tomorrow="No Alert")))
    monkeypatch.setattr(sources, "fetch_flu", lambda now, _ctx: sources.normalize_flu(FLU))

    def offline(*_args):
        raise OSError("offline in tests")

    # The outages and the sea are left out here (tests/test_bay_alerts_outages_surf.py has them).
    for name in ("fetch_outages", "fetch_outage_points", "fetch_surf", "fetch_marine"):
        monkeypatch.setattr(sources, name, offline)


class Device:
    def get_resolution(self):
        return (800, 480)

    def get_config(self, key=None, default=None):
        values = {"orientation": "horizontal", "timezone": "America/Los_Angeles"}
        return values if key is None else values.get(key, default)

    def load_env_key(self, _key):
        return None


def _quake(id_, mag, hours_ago, lat=37.70, lon=-121.90, kind="earthquake", place="5 km NW of San Ramon, CA"):
    stamp = (NOW - timedelta(hours=hours_ago)).astimezone(timezone.utc)
    return {"id": id_, "properties": {"mag": mag, "time": stamp.timestamp() * 1000, "place": place, "type": kind},
            "geometry": {"type": "Point", "coordinates": [lon, lat, 8.2]}}


def test_quakes_drop_blasts_measure_distance_and_translate_places():
    data = sources.normalize_quakes({"features": [
        _quake("a", 2.4, 2), _quake("b", 1.9, 30), _quake("c", 2.0, 1, kind="quarry blast"),
    ]}, HOME, NOW)

    assert [item["id"] for item in data["items"]] == ["a", "b"]
    assert data["items"][0]["place"] == "San Ramon 西北 5 公里"
    assert 15 < data["items"][0]["distance_km"] < 25
    assert sources.valid_quakes(data)


def _alert(event, same, severity="Moderate", ends_in_hours=6, message="Alert"):
    return {"properties": {
        "id": event, "status": "Actual", "messageType": message, "event": event, "severity": severity,
        "geocode": {"SAME": same}, "headline": event,
        "onset": NOW.isoformat(), "ends": (NOW + timedelta(hours=ends_in_hours)).isoformat()},
        "geometry": None}


def test_alerts_keep_bay_counties_sorted_by_severity_and_translated():
    data = sources.normalize_alerts({"features": [
        _alert("Wind Advisory", ["006001"]),
        _alert("Red Flag Warning", ["006085", "006019"], severity="Severe"),
        _alert("Flood Watch", ["006037"]),
        _alert("Heat Advisory", ["006075"], ends_in_hours=-1),
        _alert("Dense Fog Advisory", ["006081"], message="Cancel"),
    ]}, sources.counties_setting(), NOW)

    assert [item["event"] for item in data["items"]] == ["Red Flag Warning", "Wind Advisory"]
    assert data["items"][0]["name"] == "红旗火险警告"
    assert data["items"][0]["kind"] == "fire"
    assert data["items"][0]["counties"] == ["Santa Clara"]


def test_eonet_events_are_cleaned_and_bounded_to_california():
    data = sources.normalize_events({"events": [
        {"id": "E1", "title": "Wildfire COOLEY, Mendocino, California", "categories": [{"id": "wildfires"}],
         "geometry": [{"type": "Point", "date": "2026-10-16T00:00:00Z", "coordinates": [-123.4, 39.5],
                       "magnitudeValue": 1365, "magnitudeUnit": "acres"}]},
        {"id": "E2", "title": "Wildfire - Far Away", "categories": [{"id": "wildfires"}],
         "geometry": [{"type": "Point", "date": "2026-10-16T00:00:00Z", "coordinates": [-100.0, 30.0]}]},
        # Inside the box around California, but in the next state.
        {"id": "E3", "title": "Wildfire Marsh 2, Yuma, Arizona", "categories": [{"id": "wildfires"}],
         "geometry": [{"type": "Point", "date": "2026-10-16T00:00:00Z", "coordinates": [-114.4, 32.7]}]},
    ]}, NOW)

    assert [item["title"] for item in data["items"]] == ["COOLEY, Mendocino"]
    assert data["items"][0]["kind"] == "fire" and data["items"][0]["magnitude"] == 1365


def test_settings_validate_home_and_counties():
    assert sources.home_setting() == HOME
    assert sources.home_setting("37.4", "-122.1") == (37.4, -122.1)
    with pytest.raises(ValueError):
        sources.home_setting("40.7", "-74.0")
    assert sources.counties_setting("006075,006001,999999") == ("006075", "006001")
    with pytest.raises(ValueError):
        sources.counties_setting("999999")


def _payload(alerts=(), quakes=None, events=()):
    quakes = quakes if quakes is not None else sources.normalize_quakes(
        {"features": [_quake("a", 3.8, 2), _quake("b", 2.1, 40)]}, HOME, NOW)["items"]
    return {
        "quakes": {"state": "live", "data": {"items": quakes, "radius_km": 150}},
        "alerts": {"state": "live", "data": {"items": list(alerts), "counties": list(sources.BAY_COUNTIES)}},
        "events": {"state": "fresh_cache", "data": {"items": list(events)}},
        "home": list(HOME), "home_label": "家", "radius_km": 150, "counties": list(sources.BAY_COUNTIES),
    }


def test_attention_counts_alerts_and_strong_recent_quakes():
    alert = sources.normalize_alerts({"features": [_alert("Wind Advisory", ["006001"])]},
                                     sources.counties_setting(), NOW)["items"]

    assert attention_items(_payload(), NOW) == 1  # the M3.8 two hours ago
    assert attention_items(_payload(alerts=alert, quakes=[]), NOW) == 1
    assert attention_items(_payload(quakes=[]), NOW) == 0


@pytest.mark.parametrize("condition, headline", [
    ("all_down", "数据暂不可用"),
    ("fires_down", "数据不完整"),
    ("old", "数据不完整"),
    ("fresh", "一切正常"),
])
def test_all_clear_requires_fresh_core_feeds(monkeypatch, condition, headline):
    payload = _payload(quakes=[])
    payload["fires"] = {"state": "live", "data": {"items": []}}
    if condition == "all_down":
        for key in ("alerts", "events", "fires", "quakes"):
            payload[key] = {"state": "unavailable", "data": {}}
    elif condition == "fires_down":
        payload["fires"]["state"] = "unavailable"
    elif condition == "old":
        payload["alerts"].update(state="stale_cache", fetched_at=(NOW - timedelta(hours=2)).isoformat())
    drawn = []
    original = render.PageCanvas.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append(text)
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(render.PageCanvas, "text", record)
    render_page((800, 480), payload, {}, NOW).close()
    assert headline in drawn
    assert ("一切正常" in drawn) == (condition == "fresh")
    if condition == "old":
        assert not any("实时数据" in word or "暂无生效预警" in word for word in drawn)
        assert any("2 小时前" in word for word in drawn)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_page_renders_map_markers_offline(mode):
    image = render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": mode}}, NOW)

    assert image.size == (800, 480)
    assert [marker["visible"] for marker in image.info["map_markers"]] == [True, True]


@pytest.mark.parametrize(
    "counts",
    [
        {"alerts": 0, "quakes": 27, "events": 8},
        {"alerts": 2, "quakes": 27, "events": 8},
        {"alerts": 5, "quakes": 27, "events": 8},
        {"alerts": 30, "quakes": 300, "events": 40},
        {"alerts": 0, "quakes": 0, "events": 0},
        {"alerts": 1, "quakes": 1, "events": 1},
    ],
)
def test_column_cards_always_fill_the_column_and_never_list_more_than_they_have(counts):
    rows, heights = plan_column(counts)

    assert sum(heights.values()) == render.COLUMN_SPACE
    assert rows.pop("event_map") in (0, 1)
    for name, shown in rows.items():
        assert 0 <= shown <= counts.get(name, 0)


def test_an_all_clear_alert_card_shrinks_so_quakes_and_events_show_more():
    rows, heights = plan_column({"alerts": 0, "quakes": 27, "events": 8})

    assert heights["alerts"] == 80
    # The fixed layout listed two quakes and two events.
    assert rows["quakes"] > 2 and rows["events"] > 2


def test_alerts_take_the_space_first_and_the_cards_below_shrink():
    quiet, _ = plan_column({"alerts": 0, "quakes": 27, "events": 8})
    two, _ = plan_column({"alerts": 2, "quakes": 27, "events": 8})
    busy, heights = plan_column({"alerts": 5, "quakes": 27, "events": 8})

    assert two["alerts"] == 2
    assert two["quakes"] + two["events"] < quiet["quakes"] + quiet["events"]
    # A busy warning day: the cards below keep only their smallest useful size.
    assert (busy["quakes"], busy["events"], busy["event_map"]) == (1, 1, 0)
    # Five alerts all show: the events give up their minimap for them.
    assert busy["alerts"] == 5 and heights["alerts"] > heights["quakes"]
    assert two["event_map"] == quiet["event_map"] == 1


def test_listed_quakes_prefer_m2_but_fill_with_smaller_ones_newest_first():
    items = [{"id": "a", "mag": 1.2}, {"id": "b", "mag": 2.5}, {"id": "c", "mag": 1.8}, {"id": "d", "mag": 3.1}]

    assert [item["id"] for item in listed_quakes(items, 1)] == ["b"]
    assert [item["id"] for item in listed_quakes(items, 3)] == ["a", "b", "d"]
    assert [item["id"] for item in listed_quakes(items, 9)] == ["a", "b", "c", "d"]


def test_page_lays_the_cards_out_top_to_bottom_without_overlap():
    alerts = sources.normalize_alerts({"features": [_alert("Wind Advisory", ["006001"])]},
                                      sources.counties_setting(), NOW)["items"]

    image = render_page((800, 480), _payload(alerts=alerts), {"_inkypi_theme": {"mode": "day"}}, NOW)

    cards = image.info["column_cards"]
    boxes = [cards[name]["box"] for name in ("alerts", "quakes", "events")]
    assert boxes[0][1] == render.COLUMN_TOP and boxes[-1][3] == render.COLUMN_BOTTOM
    assert all(upper[3] + render.CARD_GAP == lower[1] for upper, lower in zip(boxes, boxes[1:]))
    assert cards["alerts"]["rows"] == 1


def test_zoomed_map_asset_matches_its_manifest_and_frames_the_inner_bay():
    import hashlib

    from plugins.bay_alerts import map_view

    manifest = map_view.read_manifest(map_view.BAY_MAP)
    asset = map_view.ASSETS / f"{map_view.BAY_MAP}.png"
    assert hashlib.sha256(asset.read_bytes()).hexdigest() == manifest["asset_sha256"]
    size = tuple(manifest["image_size"])
    for name in ("康科德", "旧金山", "圣何塞", "半月湾", "利弗莫尔"):
        lat, lon = next((lat, lon) for city, lat, lon, _size in map_view.CITIES if city == name)
        assert map_view.project(lat, lon, manifest, size) is not None, name
    # Napa and Santa Cruz are outside the zoomed frame now.
    assert map_view.project(38.2975, -122.2869, manifest, size) is None
    assert map_view.project(36.9741, -122.0308, manifest, size) is None
    assert map_view.project(36.9741, -122.0308, manifest, size, clip=False)[1] > size[1]


def test_the_page_shows_the_inner_bay_with_its_towns_bridges_and_faults():
    from plugins.bay_alerts import map_view

    manifest, water = map_view.bay_view()
    size = map_view.MAP_SIZE
    assert water.size == size and tuple(manifest["image_size"]) == size
    full = map_view.read_manifest(map_view.BAY_MAP)
    for name, lat, lon, _size in map_view.CITIES:
        x, y = map_view.project(lat, lon, manifest, size)
        full_x, full_y = map_view.project(lat, lon, full, tuple(full["image_size"]))
        # The same scale as the whole raster, MAP_TOP rows further up.
        assert abs(x - full_x) < 0.01 and abs(y - (full_y - map_view.MAP_TOP)) < 0.01, name
    for name, points in map_view.BRIDGES:
        pixels = [map_view.project(lat, lon, manifest, size) for lat, lon in points]
        assert None not in pixels, name
        middle = [((x0 + x1) / 2, (y0 + y1) / 2) for (x0, y0), (x1, y1) in zip(pixels, pixels[1:])]
        assert any(water.getpixel((round(x), round(y))) for x, y in middle), name
    palette = render._palette({})
    from PIL import Image, ImageDraw
    image = Image.new("RGB", size, palette["paper"])
    assert map_view._draw_faults(ImageDraw.Draw(image), palette, manifest, size) == len(map_view.MAP_FAULTS)
    assert palette["fault"] in set(image.get_flattened_data())


def _bay_map(quakes=(), alerts=(), **options):
    from plugins.bay_alerts import map_view
    from utils.page_canvas import PageCanvas

    palette = render._palette({"_inkypi_theme": {"mode": "day"}})
    canvas = PageCanvas(palette)
    return map_view.render_bay_map(palette, canvas.font, quakes=list(quakes), alerts=list(alerts),
                                   home=list(HOME), home_label="家", now=NOW, **options)


def test_only_strong_recent_quakes_beyond_the_map_and_the_headline_one_get_an_edge_arrow():
    quakes = sources.normalize_quakes({"features": [
        _quake("gilroy", 3.1, 3, lat=36.95, lon=-121.55),
        _quake("small", 2.4, 3, lat=38.45, lon=-122.60),
        _quake("old", 3.4, 120, lat=36.80, lon=-120.90),
        _quake("near", 2.2, 2),
    ]}, HOME, NOW)["items"]

    image = _bay_map(quakes)

    markers = {marker["id"]: marker for marker in image.info["map_markers"]}
    assert markers["near"]["visible"] and not markers["near"]["edge"]
    assert not markers["gilroy"]["visible"] and markers["gilroy"]["edge"]
    assert not markers["small"]["edge"] and not markers["old"]["visible"] and not markers["old"]["edge"]
    # The week's strongest keeps its arrow however old it is.
    headline = _bay_map(quakes, focus=render.focus_quake(quakes, NOW))
    assert {marker["id"]: marker for marker in headline.info["map_markers"]}["old"]["edge"]


def test_quakes_beyond_the_map_in_one_direction_share_an_arrow():
    quakes = sources.normalize_quakes({"features": [
        _quake("a", 2.4, 3, lat=36.95, lon=-121.55), _quake("b", 2.0, 4, lat=36.94, lon=-121.56),
        _quake("north", 2.1, 5, lat=38.45, lon=-122.60),
    ]}, HOME, NOW)["items"]

    from plugins.bay_alerts import map_view
    manifest = map_view.read_manifest(map_view.BAY_MAP)
    groups = map_view._edge_groups(quakes, manifest, (440, 408), lambda quake: (0, -quake["mag"]))

    assert [[quake["id"] for quake in group["quakes"]] for group in groups] == [["a", "b"], ["north"]]
    assert groups[0]["side"] == "bottom" and groups[1]["side"] == "top"


def test_alert_zone_codes_are_kept_for_the_map():
    data = sources.normalize_alerts({"features": [
        {**_alert("Coastal Flood Advisory", ["006075"]),
         "properties": {**_alert("Coastal Flood Advisory", ["006075"])["properties"],
                        "geocode": {"SAME": ["006075"], "UGC": ["CAZ006", "CAZ508", "bad"]}}},
        {**_alert("Wind Advisory", ["006001"]),
         "properties": {**_alert("Wind Advisory", ["006001"])["properties"],
                        "affectedZones": ["https://api.weather.gov/zones/forecast/CAZ510"]}},
    ]}, sources.counties_setting(), NOW)

    assert {item["event"]: item["zones"] for item in data["items"]} == {
        "Coastal Flood Advisory": ["CAZ006", "CAZ508"], "Wind Advisory": ["CAZ510"]}


def _zoned_alert(event, zones, severity="Minor", counties=("San Francisco",)):
    return {"event": event, "name": sources.event_name(event), "kind": sources.hazard_kind(event),
            "severity": severity, "counties": list(counties), "zones": list(zones), "polygon": None}


def test_a_spot_on_the_map_belongs_to_the_most_severe_alert_that_covers_it():
    from PIL import ImageChops, ImageFilter

    from plugins.bay_alerts import map_view

    manifest, water = map_view.bay_view()
    size = map_view.MAP_SIZE
    warning = {"event": "Coastal Flood Warning", "tone": "alert", "zones": ["CAZ508"], "counties": []}
    beach = {"event": "Beach Hazards Statement", "tone": "moderate", "zones": ["CAZ508", "CAZ509"], "counties": []}
    again = {"event": "Coastal Flood Advisory", "tone": "minor", "zones": ["CAZ508"], "counties": []}
    wind = {"event": "Wind Advisory", "tone": "moderate", "zones": [], "counties": ["Santa Clara"]}
    cold = {"event": "Cold Weather Advisory", "tone": "minor", "counties": [],
            "parts": [{"zones": ["CAC085"]}, {"zones": [], "counties": ["Alameda"]}]}

    areas = map_view.alert_areas([warning, beach, wind, cold, again], water, manifest, size)

    # The advisory on the warning's own shore has nothing left to mark.
    assert [alert["event"] for alert, _mask, _coastal in areas] == [
        "Coastal Flood Warning", "Beach Hazards Statement", "Wind Advisory", "Cold Weather Advisory"]
    assert [coastal for _alert, _mask, coastal in areas] == [True, True, False, False]
    masks = [mask for _alert, mask, _coastal in areas]
    assert ImageChops.multiply(masks[0], masks[1]).getbbox() is None
    assert ImageChops.multiply(masks[2], masks[3]).getbbox() is None
    near_water = water.filter(ImageFilter.MaxFilter(map_view.SHORE_BAND * 2 + 1))
    beyond = ImageChops.lighter(ImageChops.invert(near_water), water)
    assert all(ImageChops.multiply(mask, beyond).getbbox() is None for mask in masks[:2])
    assert all(ImageChops.multiply(mask, water).getbbox() is None for mask in masks)


def test_expired_cached_alert_leaves_count_card_and_map_at_the_same_instant():
    alerts = sources.normalize_alerts({"features": [
        _alert("Heat Advisory", ["006085"], ends_in_hours=1),
    ]}, sources.counties_setting(), NOW)["items"]
    payload = _payload(alerts=alerts, quakes=[])
    payload["alerts"]["state"] = "fresh_cache"
    for seconds, active in [(3599, 1), (3600, 0), (3601, 0)]:
        clock = NOW + timedelta(seconds=seconds)
        assert attention_items(payload, clock) == active
        with render_page((800, 480), payload, {}, clock) as page:
            assert len(page.info["alert_tags"]) == active
            assert page.info["column_cards"]["alerts"]["rows"] == active
    assert len(payload["alerts"]["data"]["items"]) == 1


def test_alert_tags_number_the_card_rows_and_sit_on_the_map():
    alerts = sources.normalize_alerts({"features": [
        {**_alert("Coastal Flood Advisory", ["006075"], severity="Minor"),
         "properties": {**_alert("Coastal Flood Advisory", ["006075"], severity="Minor")["properties"],
                        "geocode": {"SAME": ["006075"], "UGC": ["CAZ508"]}}},
        # No zone named: the alert's whole county is its area.
        _alert("Heat Advisory", ["006085"]),
    ]}, sources.counties_setting(), NOW)["items"]

    image = render_page((800, 480), _payload(alerts=alerts), {"_inkypi_theme": {"mode": "day"}}, NOW)

    tags = image.info["alert_tags"]
    assert sorted(tag["number"] for tag in tags) == [1, 2]
    for tag in tags:
        left, top, right, bottom = tag["box"]
        assert 0 <= left and right <= 440 and 0 <= top and bottom <= 362
    boxes = [tag["box"] for tag in tags] + [image.info["map_callout"]]
    from plugins.bay_alerts.map_view import _overlaps
    assert not any(_overlaps(first, second) for index, first in enumerate(boxes) for second in boxes[index + 1:])


def test_nearest_fault_names_the_known_fault_and_gives_up_far_from_any():
    from plugins.bay_alerts.map_view import nearest_fault

    name, km = nearest_fault(37.665, -122.08)
    assert name == "海沃德断层" and km < 1.5
    assert nearest_fault(37.775, -121.983)[0] == "卡拉韦拉斯断层"
    assert nearest_fault(37.0, -123.4) is None
    assert nearest_fault(None, -122.0) is None


def test_the_callout_explains_the_weeks_strongest_quake():
    quakes = sources.normalize_quakes({"features": [
        _quake("small", 2.1, 1), _quake("big", 4.1, 5, lat=37.665, lon=-122.08, place="2 km N of Hayward, CA"),
    ]}, HOME, NOW)["items"]

    focus = render.focus_quake(quakes, NOW)

    assert focus["id"] == "big" and focus["tone"] == "alert" and focus["title"] == "7 天最大"
    # Where it struck (USGS's place, in Chinese), when, the nearest fault.
    assert focus["lines"] == [quakes[0]["place"] if quakes[0]["id"] == "big" else quakes[1]["place"],
                              "5 小时前", "海沃德断层旁"]
    assert "Hayward" in focus["lines"][0]
    assert render.focus_quake([], NOW) is None
    image = render_page((800, 480), _payload(quakes=quakes), {"_inkypi_theme": {"mode": "day"}}, NOW)
    markers = {marker["id"]: marker for marker in image.info["map_markers"]}
    assert markers["big"]["visible"] and markers["big"]["chip"]
    left, top, right, bottom = image.info["map_callout"]
    assert 0 <= left and right <= 440 and 0 <= top and bottom <= 362
    # A quake 15 km from home: the dashed line carries its distance in a small label.
    from plugins.bay_alerts import map_view
    drawn = []
    real = map_view._draw_distance
    map_view._draw_distance = lambda *args: drawn.append(args[5].get("distance_km")) or real(*args)
    try:
        render_page((800, 480), _payload(quakes=quakes), {"_inkypi_theme": {"mode": "day"}}, NOW)
    finally:
        map_view._draw_distance = real
    assert drawn and round(drawn[0]) == 15


def test_the_strip_counts_the_quakes_near_home():
    quakes = sources.normalize_quakes({"features": [
        _quake("a", 2.4, 2), _quake("b", 1.6, 30), _quake("far", 3.0, 3, lat=36.95, lon=-121.55),
    ]}, HOME, NOW)["items"]

    assert render.near_home_summary(quakes, NOW) == {"title": "50 km 内地震", "value": "1 次", "after": "7 天 2 次"}
    assert render.near_home_summary([], NOW) == {"title": "50 km 内地震", "value": "0 次", "after": "7 天 0 次"}
    image = render_page((800, 480), _payload(quakes=quakes), {"_inkypi_theme": {"mode": "day"}}, NOW)
    assert image.info["strip"] == ["home"]


def test_a_swarm_is_counted_by_the_callout_instead_of_a_chip_for_each_quake():
    swarm = [_quake(f"s{index}", 3.1 if index == 0 else 1.8, 4 + index) for index in range(6)]
    quakes = sources.normalize_quakes({"features": [
        _quake("big", 3.7, 3), *swarm, _quake("apart", 3.2, 5, lat=37.95, lon=-122.05)]}, HOME, NOW)["items"]

    focus = render.focus_quake(quakes, NOW)
    markers = {marker["id"]: marker for marker in _bay_map(quakes, focus=focus).info["map_markers"]}

    assert focus["lines"][-1] == "周边 24 小时另有 6 次"
    assert markers["big"]["chip"] and markers["apart"]["chip"] and not markers["s0"]["chip"]


def test_overlay_assets_are_bounded_and_cover_the_bay():
    from plugins.bay_alerts import map_view

    zones = map_view.read_overlay(map_view.ZONES)["zones"]
    faults = map_view.read_overlay(map_view.FAULTS)["faults"]
    for name in (map_view.ZONES, map_view.FAULTS):
        assert (map_view.ASSETS / f"{name}.json").stat().st_size <= map_view._OVERLAY_BYTES
    assert {"CAZ006", "CAZ508", "CAZ509", "CAZ510", "CAZ515"} <= set(zones)
    assert set(map_view.COUNTY_ZONES.values()) <= set(zones)
    assert {"圣安德烈亚斯断层", "海沃德断层", "卡拉韦拉斯断层"} <= {fault["name"] for fault in faults}


def _events(count):
    return sources.normalize_events({"events": [
        {"id": f"E{index}", "title": f"Wildfire F{index}, Placer, California", "categories": [{"id": "wildfires"}],
         "geometry": [{"type": "Point", "date": "2026-10-16T00:00:00Z", "coordinates": [-121.0, 38.9 - index * 0.3]}]}
        for index in range(count)
    ]}, NOW)["items"]


def test_event_minimap_grows_with_its_card_and_stays_centred():
    alerts = sources.normalize_alerts({"features": [
        _alert(f"Wind Advisory {index}", ["006001"]) for index in range(3)
    ]}, sources.counties_setting(), NOW)["items"]
    settings = {"_inkypi_theme": {"mode": "day"}}

    roomy = render_page((800, 480), _payload(events=_events(6)), settings, NOW)
    tight = render_page((800, 480), _payload(alerts=alerts, events=_events(6)), settings, NOW)

    for image in (roomy, tight):
        left, top, width, height = image.info["event_map_box"]
        card = image.info["column_cards"]["events"]["box"]
        content_top, content_bottom = card[1] + 32, card[3] - 4
        assert content_top <= top and top + height <= content_bottom
        assert abs((top - content_top) - (content_bottom - top - height)) <= 1
    assert roomy.info["event_map_box"][2] == render.EVENT_MAP_MAX_WIDTH
    assert tight.info["event_map_box"][3] < roomy.info["event_map_box"][3]


def test_generate_image_cache_only_redraw_uses_seeded_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = BayAlerts({"id": "bay_alerts"})
    monkeypatch.setattr(sources, "fetch_quakes", lambda *_args: _payload()["quakes"]["data"])
    monkeypatch.setattr(sources, "fetch_alerts", lambda *_args: {"items": [], "counties": ["006001"]})
    monkeypatch.setattr(sources, "fetch_events", lambda *_args: {"items": []})
    monkeypatch.setattr(sources, "fetch_fires", lambda *_args: {"items": []})
    settings = {"_inkypi_theme": {"mode": "day"}}

    live = plugin.generate_image(settings, Device())
    for name in ("fetch_quakes", "fetch_alerts", "fetch_events", "fetch_fires"):
        monkeypatch.setattr(sources, name, lambda *_args: pytest.fail("cache-only redraw fetched"))
    cached = plugin.generate_image({**settings, "_theme_render_only": True}, Device())

    assert read_source_provenance(live) is SourceProvenance.LIVE
    assert read_source_provenance(cached) is SourceProvenance.FRESH_CACHE


def test_alerts_transport_timeout_attests_retry_unless_forced_or_mixed_with_invalid_data(monkeypatch, tmp_path):
    from requests import ReadTimeout
    from plugins.base_plugin.render_provenance import has_transient_network_failure
    from utils.http_client import HttpClient

    class Offline:
        def request(self, method, url, **kwargs):
            assert method == "GET" and url == sources.NWS_URL
            raise ReadTimeout("timeout")

    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(sources, "get_http_client", lambda: HttpClient(session=Offline()))
    monkeypatch.setattr(sources, "local_now", lambda: NOW)
    monkeypatch.setattr(sources, "fetch_quakes", lambda *_args: _payload()["quakes"]["data"])
    for name in ("fetch_events", "fetch_fires", "fetch_outage_points"):
        monkeypatch.setattr(sources, name, lambda *_args: {"items": []})
    monkeypatch.setattr(sources, "fetch_outages", lambda *_args: {
        "counties": [], "customers": 0, "outages": 0, "planned": 0})
    monkeypatch.setattr(sources, "fetch_surf", lambda *_args: {
        "issued": NOW.isoformat(), "zones": {"CAZ505": {"days": [], "headlines": []}}})
    monkeypatch.setattr(sources, "fetch_marine", lambda *_args: {"issued": NOW.isoformat(), "headlines": []})
    plugin = BayAlerts({"id": "bay_alerts"})
    settings = {"_inkypi_theme": {"mode": "day"}}
    image = plugin.generate_image(settings, Device())
    assert read_source_provenance(image) is SourceProvenance.STALE_CACHE
    assert has_transient_network_failure(image)
    assert not has_transient_network_failure(plugin.generate_image({**settings, "forceRefresh": True}, Device()))

    monkeypatch.setattr(sources, "fetch_quakes", lambda *_args: {"invalid": True})
    monkeypatch.setattr(sources, "local_now", lambda: NOW + timedelta(days=1))
    assert not has_transient_network_failure(plugin.generate_image(settings, Device()))


CALFIRE_ROWS = [
    {"Name": "Cooley Fire", "Final": False, "Started": "2026-10-17T00:05:39Z", "County": "Mendocino",
     "AcresBurned": 1365.0, "PercentContained": 90.0, "Longitude": -123.205859, "Latitude": 38.833351,
     "UniqueId": "0c342fc2", "IsActive": True},
    {"Name": "Mission Fire", "Final": False, "Started": "2026-10-21T10:00:00Z", "County": "Alameda",
     "AcresBurned": 40.0, "PercentContained": 10.0, "Longitude": -121.93, "Latitude": 37.53,
     "UniqueId": "m1", "IsActive": True},
    {"Name": "Old Fire", "Final": True, "Started": "2026-09-01T00:00:00Z", "Longitude": -121.9, "Latitude": 37.5,
     "IsActive": False},
    {"Name": "Reno Fire", "Started": "2026-10-20T00:00:00Z", "Longitude": -110.0, "Latitude": 39.5, "IsActive": True},
]


def test_calfire_incidents_become_events_with_acres_and_containment():
    fires = sources.normalize_fires(CALFIRE_ROWS, HOME)["items"]

    assert [fire["title"] for fire in fires] == ["Mission 山火", "Cooley 山火"]
    mission = fires[0]
    assert (mission["kind"], mission["magnitude"], mission["unit"], mission["contained"]) == ("fire", 40.0, "acres", 10)
    assert mission["distance_km"] < 10 and sources.valid_fires({"items": fires})
    with pytest.raises(ValueError):
        sources.normalize_fires({"error": "x"}, HOME)


def test_firms_hotspots_drop_low_confidence_and_hide_the_key_on_failure(monkeypatch):
    table = ("latitude,longitude,bright_ti4,acq_date,acq_time,confidence,frp\n"
             "37.61,-121.85,330.1,2026-10-21,0942,n,4.2\n"
             "37.70,-122.10,301.0,2026-10-21,0942,l,0.8\n")
    spots = sources.normalize_hotspots(table, NOW)["items"]
    assert spots == [{"lat": 37.61, "lon": -121.85, "time": "2026-10-21T09:42:00+00:00", "frp": 4.2}]

    class Failing:
        def request_text(self, method, url, **_kwargs):
            raise OSError(f"could not reach {url}")

    monkeypatch.setattr(sources, "get_http_client", lambda: Failing())

    class Context:
        def raise_if_cancelled(self):
            pass

    with pytest.raises(RuntimeError) as failure:
        sources.fetch_hotspots("secret-map-key", NOW, Context())
    assert "secret-map-key" not in str(failure.value) and failure.value.__cause__ is None


def test_calfire_replaces_eonets_copy_of_the_same_fire_and_marks_the_map():
    eonet = [{"id": "EONET_1", "title": "Mission", "kind": "fire", "date": "2026-10-21T11:00:00+00:00",
              "lat": 37.54, "lon": -121.94, "magnitude": None, "unit": ""},
             {"id": "EONET_2", "title": "Storm", "kind": "storm", "date": "2026-10-20T11:00:00+00:00",
              "lat": 36.5, "lon": -121.5, "magnitude": None, "unit": ""}]
    payload = _payload(events=eonet, quakes=[])
    payload["fires"] = {"state": "live", "data": sources.normalize_fires(CALFIRE_ROWS, HOME)}
    payload["hotspots"] = {"state": "live", "data": {"items": [
        {"lat": 37.61, "lon": -121.85, "time": "2026-10-21T09:42:00+00:00", "frp": 4.2},
        {"lat": 40.0, "lon": -120.0, "time": "2026-10-21T09:42:00+00:00", "frp": 1.0}]}}

    merged = render.with_fires(payload)["events"]["data"]["items"]
    image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW)

    assert [event["id"] for event in merged] == ["calfire-m1", "EONET_2", "calfire-0c342fc2"]
    # Only the incident and the hotspot inside the Bay map are drawn on it.
    assert image.info["fire_marks"] == {"hotspots": 1, "incidents": 1}
    # The nearby fire counts towards the header's attention pill.
    assert attention_items(render.with_fires(payload), NOW) == 1
    assert render.with_fires(_payload(events=eonet)) == _payload(events=eonet)


def test_hotspots_load_only_with_a_firms_key(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(sources, "fetch_quakes", lambda *_args: _payload()["quakes"]["data"])
    monkeypatch.setattr(sources, "fetch_alerts", lambda *_args: {"items": [], "counties": ["006001"]})
    monkeypatch.setattr(sources, "fetch_events", lambda *_args: {"items": []})
    monkeypatch.setattr(sources, "fetch_fires", lambda *_args: {"items": []})
    keys = []
    monkeypatch.setattr(sources, "fetch_hotspots", lambda key, _now, _ctx: keys.append(key) or {"items": []})

    class KeyedDevice(Device):
        def load_env_key(self, key):
            return "firms-test-key" if key == "FIRMS_MAP_KEY" else None

    plugin = BayAlerts({"id": "bay_alerts"})
    plugin.generate_image({"_inkypi_theme": {"mode": "day"}}, Device())
    assert keys == []
    plugin.generate_image({"_inkypi_theme": {"mode": "day"}, "forceRefresh": True}, KeyedDevice())
    assert keys == ["firms-test-key"]


@pytest.mark.parametrize("mode", ["day", "night"])
def test_each_card_names_its_sources_by_their_logos(mode):
    from utils.page_canvas import PageCanvas

    canvas = PageCanvas(render._palette({"_inkypi_theme": {"mode": mode}}))
    drawn = []
    original = canvas.text

    def record(xy, text, *args, **kwargs):
        drawn.append(text)
        return original(xy, text, *args, **kwargs)

    canvas.text = record
    render._card(canvas, (470, 60, 788, 160), "alert", "alert", "气象预警", "2 条", {"state": "live"}, ("NWS", ("nws",)))
    render._card(canvas, (470, 170, 788, 270), "moderate", "fire", "加州自然事件", "共 9 起", {"state": "live"},
                 ("CAL FIRE · EONET", ("calfire", "nasa")))
    render._card(canvas, (470, 280, 788, 380), "home", "quake", "地震", "半径 150 km", {"state": "live"},
                 ("USGS", ("missing",)))

    # A logo stands for the name; a source without its logo file keeps its name in the detail.
    assert {"2 条", "共 9 起", "USGS · 半径 150 km"} <= set(drawn)
    assert not any("NWS" in text or "CAL FIRE" in text for text in drawn)
    header = [canvas.image.getpixel((x, y)) for x in range(640, 760) for y in range(68, 86)]
    assert any(abs(red - blue) > 60 for red, _green, blue in header)  # NWS' blue and red


def _felt(id_, mag, hours_ago, felt, cdi=None, **extra):
    quake = _quake(id_, mag, hours_ago, place="2 km NE of Pacifica, CA")
    quake["properties"].update({"felt": felt, "cdi": cdi, "sig": 313, **extra})
    return quake


def test_quakes_keep_how_they_were_felt():
    items = sources.normalize_quakes({"features": [
        _felt("p", 2.7, 30, 522, 3.8, mmi=None, alert="yellow", tsunami=1),
        _felt("q", 2.1, 2, None, None, alert="purple", tsunami=0)]}, HOME, NOW)["items"]
    felt, quiet = sorted(items, key=lambda item: item["id"])

    assert (felt["felt"], felt["cdi"], felt["alert"], felt["tsunami"], felt["sig"]) == (522, 3.8, "yellow", True, 313)
    assert (quiet["felt"], quiet["cdi"], quiet["alert"], quiet["tsunami"]) == (None, None, None, False)
    assert render.quake_warning(felt) == "PAGER 黄色 · 海啸信息"
    # Shaking is named from intensity V up; what people felt is the count beside the quake.
    assert render.quake_warning({**felt, "cdi": 5.2}) == "烈度 V · PAGER 黄色 · 海啸信息"
    assert render.quake_warning(quiet) == ""
    assert [sources.intensity_roman(value) for value in (3.4, 3.5, 1.0, 12.7, None, 0)] == [
        "III", "IV", "I", "XII", "", ""]


def test_the_callout_and_the_list_carry_the_felt_reports():
    quakes = sources.normalize_quakes({"features": [
        _felt("big", 4.1, 5, 1200, 5.2), _quake("new", 2.2, 1), _quake("newer", 2.3, 0.5),
        _felt("felt", 2.7, 30, 522, 3.8)]}, HOME, NOW)["items"]

    assert render.focus_quake(quakes, NOW)["lines"][-2:] == ["5 小时前 · 1,200 人有感", "烈度 V"]
    # The week's most widely felt quake is listed even when newer ones would fill the rows.
    by_id = {item["id"]: item for item in quakes}
    big_gone = [item for item in quakes if item["id"] != "big"]
    assert [item["id"] for item in listed_quakes(big_gone, 2)] == ["newer", "felt"]
    assert [item["id"] for item in listed_quakes([by_id["new"], by_id["newer"]], 2)] == ["new", "newer"]
    drawn = []
    original = render.PageCanvas.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append(text)
        return original(self, xy, text, *args, **kwargs)

    render.PageCanvas.text = record
    try:
        render_page((800, 480), _payload(quakes=big_gone), {"_inkypi_theme": {"mode": "day"}}, NOW)
    finally:
        render.PageCanvas.text = original
    assert "522人" in drawn


def test_key_messages_come_from_the_discussions_key_block():
    data = sources.parse_key_messages(AFD_TEXT)

    assert data["updated"] == "228 PM PST"
    assert data["messages"] == [
        "Hazardous beach conditions through Tuesday evening and again Thursday through Saturday",
        "Light to moderate rain across North Bay tonight through Tuesday; light rain across rest of Bay Area",
        "Seasonal to slightly below normal temps through midweek; warming trend and above normal temps late week "
        "into weekend"]
    assert sources.compact_message(data["messages"][0]) == (
        "Hazardous beach conditions thru Tue evening and again Thu thru Sat")
    assert render.key_clock(data, NOW) == "14:28"
    assert render.key_clock({"issued": "2026-11-03T00:23:00+00:00"}, NOW) == "16:23"
    assert sources.valid_key_messages(data) and not sources.valid_key_messages({"messages": []})
    for text in ("", AFD_TEXT.replace(".KEY MESSAGES...", ".SYNOPSIS..."), ".KEY MESSAGES...\n\n&&\n"):
        with pytest.raises(ValueError):
            sources.parse_key_messages(text)


def test_key_messages_take_room_once_quakes_have_two_rows_and_split_it_fairly():
    rows, heights = plan_column({"alerts": 1, "quakes": 27, "events": 8, "key_lines": 6})

    assert sum(heights.values()) == render.COLUMN_SPACE
    assert rows["quakes"] >= 2 and render.KEY_LINES_MIN <= rows["key_lines"] <= 6
    assert heights["alerts"] == 36 + render.ALERT_ROW + render.key_height(rows["key_lines"])
    # A busy warning day leaves the messages out rather than squeezing them in.
    busy, _ = plan_column({"alerts": 5, "quakes": 27, "events": 8, "key_lines": 6})
    assert busy["key_lines"] == 0
    # Without messages (or with too few lines to show) the plan is the one the page always had.
    assert plan_column({"alerts": 1, "quakes": 27, "events": 8}) == plan_column(
        {"alerts": 1, "quakes": 27, "events": 8, "key_lines": 1})
    # One line each first, then the rest in order.
    assert render.allot_key_lines([["a", "b"], ["c", "d"], ["e"]], 4) == [2, 1, 1]
    assert render.allot_key_lines([["a", "b"], ["c", "d"], ["e"]], 2) == [1, 1, 0]


def test_spare_the_air_reads_today_and_tomorrow():
    quiet = sources.parse_spare_the_air(AIR_RSS.format(today="No Alert", tomorrow="No Alert"))
    alert = sources.parse_spare_the_air(AIR_RSS.format(today="No Alert",
                                                       tomorrow="Winter Spare the Air Alert in Effect"))

    assert quiet["days"][0] == {"date": "2026-10-21", "status": "No Alert", "alert": False, "winter": False}
    assert sources.air_today(quiet, NOW) == {**quiet["days"][0], "tomorrow_alert": False}
    assert sources.air_today(alert, NOW)["tomorrow_alert"] is True and alert["days"][1]["winter"] is True
    assert sources.air_today(quiet, NOW + timedelta(days=3)) is None
    for text in ("not xml", "<rss><channel></channel></rss>"):
        with pytest.raises(ValueError):
            sources.parse_spare_the_air(text)


def _extras(air_today="No Alert"):
    return {"key_messages": {"state": "live", "data": {**sources.parse_key_messages(AFD_TEXT),
                                                       "issued": NOW.isoformat()}},
            "air": {"state": "live", "data": sources.parse_spare_the_air(
                AIR_RSS.format(today=air_today, tomorrow="No Alert"))}}


def test_the_header_gives_spare_the_air_and_the_weather_card_the_key_messages():
    drawn = []
    original = render.PageCanvas.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append(text)
        return original(self, xy, text, *args, **kwargs)

    render.PageCanvas.text = record
    try:
        image = render_page((800, 480), {**_payload(), **_extras()}, {"_inkypi_theme": {"mode": "day"}}, NOW)
        # Spare the Air's own blue mark names the programme; the chip says the status.
        assert "今日无警报" in drawn and "预报员要点" in drawn
        assert not any("Spare the Air" in str(text) for text in drawn)
        header = set(image.crop((210, 8, 520, 46)).get_flattened_data())
        assert any(abs(r - 0) < 30 and abs(g - 163) < 30 and abs(b - 214) < 30 for r, g, b in header)
        assert any(str(text).startswith("Hazardous beach conditions thru Tue") for text in drawn)
        assert image.info["column_cards"]["quakes"]["rows"] >= 2
        drawn.clear()
        render_page((800, 480), {**_payload(), **_extras("Spare the Air Alert in Effect")},
                    {"_inkypi_theme": {"mode": "night"}}, NOW)
        assert "警报 · 今日空气不佳" in drawn
        drawn.clear()
        render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": "day"}}, NOW)
        assert "地震 · 气象预警 · 自然事件" in drawn and "预报员要点" not in drawn
    finally:
        render.PageCanvas.text = original
    assert attention_items({**_payload(quakes=[]), **_extras("Spare the Air Alert in Effect")}, NOW) == 1
    assert attention_items({**_payload(quakes=[]), **_extras()}, NOW) == 0


def test_the_extras_load_beside_the_feeds_and_never_decide_provenance(monkeypatch, tmp_path):
    import time

    from runtime.refresh_contracts import TaskContext

    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(sources, "fetch_quakes", lambda *_args: _payload()["quakes"]["data"])
    monkeypatch.setattr(sources, "fetch_alerts", lambda *_args: {"items": [], "counties": ["006001"]})
    monkeypatch.setattr(sources, "fetch_events", lambda *_args: {"items": []})
    monkeypatch.setattr(sources, "fetch_fires", lambda *_args: {"items": []})
    plugin = BayAlerts({"id": "bay_alerts"})
    task = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30)
    payload = plugin._payload({}, NOW, allow_network=True, context=task)
    assert payload["key_messages"]["state"] == "live" and payload["air"]["state"] == "live"

    def offline(_ctx):
        raise OSError("offline")

    monkeypatch.setattr(sources, "fetch_key_messages", offline)
    monkeypatch.setattr(sources, "fetch_spare_the_air", offline)
    later = plugin._payload({"forceRefresh": True}, NOW + timedelta(days=1), allow_network=True, context=task)
    assert later["key_messages"]["state"] == "unavailable" and later["air"]["state"] == "unavailable"
    assert later["provenance"] is SourceProvenance.LIVE
    image = render_page((800, 480), later, {"_inkypi_theme": {"mode": "day"}}, NOW + timedelta(days=1))
    assert image.info["column_cards"]["alerts"]["rows"] == 0


def test_spare_the_airs_marks_follow_its_seasons_and_keep_their_colours_at_night(monkeypatch):
    from plugins.bay_alerts import map_view

    quiet = {"alert": False, "winter": False}
    assert render.air_mark(quiet, NOW) == "spare_the_air"
    assert render.air_mark(quiet, NOW.replace(month=11, day=2)) == "spare_the_air_winter"
    assert render.air_mark({"alert": True, "winter": True}, NOW) == "spare_the_air_winter"
    for name in ("spare_the_air", "spare_the_air_winter"):
        day, night = map_view.source_logo(name, 26), map_view.source_logo(name, 26, (238, 242, 234))
        assert day is not None and day.mode == "RGBA" and day.getpixel((0, 0))[3] == 0
        # A badge in its own colours with white lettering: nothing in it is near-black, so the night ink leaves it.
        assert day.tobytes() == night.tobytes()
    # Without the mark the chip names the programme itself.
    monkeypatch.setattr(render, "source_logo", lambda *_args, **_kwargs: None)
    drawn = []
    original = render.PageCanvas.text
    monkeypatch.setattr(render.PageCanvas, "text",
                        lambda self, xy, text, *a, **k: drawn.append(text) or original(self, xy, text, *a, **k))
    render_page((800, 480), {**_payload(), **_extras()}, {"_inkypi_theme": {"mode": "day"}}, NOW)
    assert "Spare the Air · 今日无警报" in drawn


def test_mmwr_weeks_start_on_the_sunday_of_the_first_four_day_week():
    from datetime import date

    assert sources.mmwr_week(date(2026, 11, 6)) == 202644
    assert sources.mmwr_week(date(2026, 1, 3)) == 202553  # 2026 starts on a Thursday: week 1 begins Jan 4
    assert sources.mmwr_week(date(2026, 1, 4)) == 202601
    assert sources.mmwr_week(date(2027, 1, 2)) == 202652


def test_californias_flu_activity_is_the_latest_weeks_share_of_visits():
    flu = sources.normalize_flu(FLU)

    assert flu == {"week": 202643, "ili": 4.2, "previous": 3.9, "series": [3.3, 3.9, 4.2], "released": "2026-11-06"}
    assert sources.valid_flu(flu) and not sources.valid_flu({})
    assert sources.normalize_flu("reference_time,report_time,value" + chr(10)) == {}
    assert sources.normalize_flu("reference_time,report_time,value" + chr(10) + "2026-10-31,,n/a" + chr(10)) == {}
    assert sources.normalize_flu({"result": -3, "epidata": []}) == {}


def test_the_flu_reading_is_asked_of_the_endpoint_that_still_publishes_it(monkeypatch):
    """The FluView endpoint the page first read answers "no longer provides data with time values
    after 2026-09-22" for any range past that date, which is every range this page asks for: from
    2026-11-22 each refresh failed. Its successor serves the same ILINet readings."""
    import time

    from runtime.refresh_contracts import TaskContext

    calls = []

    class Client:
        def request_text(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return type("Response", (), {"data": FLU})()

    monkeypatch.undo()
    monkeypatch.setattr(sources, "get_http_client", lambda: Client())
    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30)

    flu = sources.fetch_flu(datetime(2026, 11, 26, 14, 0, tzinfo=sources.PACIFIC), context)

    ((method, url, call),) = calls
    assert (method, url) == ("GET", "https://delphi.cmu.edu/epidata/v5/snapshot/")
    assert call["params"] == {"source": "fluview_ilinet", "signal": "ili", "geo_type": "state", "geo_value": "ca",
                              "reference_times": "2026-10-01:", "columns": "reference_time,report_time,value"}
    assert call["max_bytes"] <= 64 * 1024
    assert flu["week"] == 202643 and flu["ili"] == 4.2 and flu["released"] == "2026-11-06"


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_header_names_californias_flu_activity_and_its_direction(monkeypatch, mode):
    drawn, icons = [], []
    original = render.PageCanvas.text
    monkeypatch.setattr(render.PageCanvas, "text", lambda self, xy, text, *args, **kwargs: drawn.append(text) or original(
        self, xy, text, *args, **kwargs))
    original_icon = render.draw_icon
    monkeypatch.setattr(render, "draw_icon", lambda draw, name, *args, **kwargs: icons.append(name) or original_icon(
        draw, name, *args, **kwargs))
    payload = {**_payload(), **_extras(), "flu": {"state": "live", "data": sources.normalize_flu(FLU)}}

    render_page((800, 480), payload, {"_inkypi_theme": {"mode": mode}}, NOW)

    assert "流感样病例 4.2%" in drawn and "今日无警报" in drawn
    assert "pulse" in icons and "up" in icons

    drawn.clear()
    render_page((800, 480), {**_payload(), **_extras()}, {"_inkypi_theme": {"mode": mode}}, NOW)
    assert not any(str(text).startswith("流感样病例") for text in drawn)


def test_packaged_map_files_are_parsed_once_and_drawing_leaves_them_unchanged(monkeypatch):
    import copy

    from plugins.bay_alerts import map_view

    map_view.read_overlay.cache_clear()
    map_view.read_manifest.cache_clear()
    parses = []
    loads = map_view.json.loads
    monkeypatch.setattr(map_view.json, "loads", lambda text: parses.append(1) or loads(text))

    zones = map_view.read_overlay(map_view.ZONES)
    faults = map_view.read_overlay(map_view.FAULTS)
    manifest = map_view.read_manifest(map_view.BAY_MAP)
    before = copy.deepcopy((zones, faults, manifest))
    assert len(parses) == 3

    assert map_view.nearest_fault(37.56, -122.40) is not None
    assert map_view.nearest_fault(37.78, -122.17) is not None
    assert map_view.read_overlay(map_view.ZONES) is zones and map_view.read_manifest(map_view.BAY_MAP) is manifest
    assert len(parses) == 3
    assert (zones, faults, manifest) == before
    # A missing or invalid file is not remembered as an answer.
    with pytest.raises(OSError):
        map_view.read_overlay("no-such-overlay")
    with pytest.raises(OSError):
        map_view.read_overlay("no-such-overlay")


@pytest.mark.parametrize("event, name, kind", [
    ("Cold Weather Advisory", "寒冷天气提示", "snow"), ("Extreme Cold Warning", "极端严寒警告", "snow"),
    ("Extreme Cold Watch", "极端严寒监视", "snow"), ("Blizzard Warning", "暴风雪警告", "snow"),
    ("Snow Squall Warning", "雪飑警告", "snow"), ("Coastal Flood Watch", "沿海洪水监视", "flood"),
    ("High Surf Watch", "大浪监视", "flood"), ("Freezing Fog Advisory", "冻雾提示", "haze")])
def test_winter_products_have_their_chinese_name_and_their_hazards_icon(event, name, kind):
    assert (sources.event_name(event), sources.hazard_kind(event)) == (name, kind)
