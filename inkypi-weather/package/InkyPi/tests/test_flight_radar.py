import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image, ImageDraw

import plugins.flight_radar.flight_radar as flight_radar_module
from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance
from plugins.flight_radar.flight_radar import DEFAULT_TRACK_HISTORY_POINTS, FlightRadar, SourceStatus


class FakeDeviceConfig:
    def __init__(self, resolution=(800, 480), orientation="horizontal", timezone="America/Los_Angeles"):
        self.resolution = resolution
        self.orientation = orientation
        self.timezone = timezone

    def get_resolution(self):
        return self.resolution

    def get_config(self, key=None, default=None):
        values = {"orientation": self.orientation, "timezone": self.timezone}
        if key is None:
            return values
        return values.get(key, default)

    def load_env_key(self, key):
        return None


def _plugin():
    plugin = FlightRadar({"id": "flight_radar"})
    plugin._write_radar_context = lambda *args, **kwargs: None
    return plugin


def _canonical_theme(mode):
    if mode == "night":
        palette = {
            "background": (7, 20, 24),
            "panel": (13, 38, 44),
            "ink": (239, 250, 252),
            "muted": (166, 198, 205),
            "rule": (45, 84, 94),
            "accent": (99, 200, 227),
        }
    else:
        palette = {
            "background": (237, 245, 247),
            "panel": (250, 253, 253),
            "ink": (18, 42, 48),
            "muted": (73, 103, 111),
            "rule": (158, 188, 195),
            "accent": (20, 121, 149),
        }
    return {
        "requested_mode": "auto",
        "mode": mode,
        "source": "weather",
        "reason": "sunrise/sunset",
        "date": "2026-07-12",
        "palette": palette,
        "css": {},
    }


def _sample_snapshot():
    return {
        "schema": flight_radar_module.CACHE_SCHEMA_VERSION,
        "center": {"lat": 37.6213, "lon": -122.3790, "label": "SFO"},
        "radius_nm": 160,
        "source": "adsb_lol",
        "source_label": "ADSB.lol",
        "warning": "",
        "from_cache": False,
        "statuses": [SourceStatus("adsb_lol", "ADSB.lol", "ok", 1, 10).to_dict()],
        "generated_at": "2026-07-12T12:00:00-07:00",
        "aircraft": [
            {
                "callsign": "UAL123",
                "hex": "A12345",
                "lat": 37.7,
                "lon": -122.3,
                "altitude_ft": 32000,
                "speed_kt": 442,
                "track": 178,
                "distance_nm": 7.2,
                "source": "adsb_lol",
            }
        ],
    }


def test_readsb_aircraft_normalization_keeps_position_and_distance():
    plugin = _plugin()

    aircraft = plugin._normalize_readsb_aircraft(
        {
            "hex": "a12345",
            "flight": "UAL123 ",
            "lat": 37.7,
            "lon": -122.3,
            "alt_baro": 32000,
            "gs": 442,
            "track": 178,
        },
        "adsb_lol",
        37.6213,
        -122.3790,
    )

    assert aircraft["callsign"] == "UAL123"
    assert aircraft["altitude_ft"] == 32000
    assert aircraft["speed_kt"] == 442
    assert aircraft["distance_nm"] > 0


def test_route_formatting_prefers_origin_destination():
    assert (
        FlightRadar._format_route_line(
            {"route_label": "San Francisco -> Burbank", "route": "SFO-BUR"}
        )
        == "旧金山 -> 伯班克"
    )
    assert (
        FlightRadar._format_route_line(
            {"origin_city": "San Francisco", "destination_city": "San Diego", "route": "SFO-SAN"}
        )
        == "旧金山 -> 圣迭戈"
    )
    assert FlightRadar._format_route_line({"route": "SFO-BUR"}) == "旧金山 -> 伯班克"
    assert FlightRadar._format_route_line({"route": "KSFO-KLAX"}) == "旧金山 -> 洛杉矶"
    assert FlightRadar._format_route_line({"origin": "SFO", "destination": "SAN"}) == "旧金山 -> 圣迭戈"
    assert (
        FlightRadar._format_route_line({"route_label": "Honolulu -> Oakland"})
        == "檀香山 -> 奥克兰"
    )
    assert (
        FlightRadar._format_route_line({"route_label": "旧金山 -> 东京"})
        == "旧金山 -> 东京"
    )


def test_airping_route_airports_create_city_label():
    route = FlightRadar._clean_route("SFO-BUR")
    info = FlightRadar._route_city_info(
        {
            "_airports": [
                {"iata": "SFO", "icao": "KSFO", "location": "San Francisco"},
                {"iata": "BUR", "icao": "KBUR", "location": "Burbank"},
            ]
        },
        route,
    )

    assert info["route_label"] == "San Francisco -> Burbank"
    assert info["origin_city"] == "San Francisco"
    assert info["destination_city"] == "Burbank"


def test_aircraft_flow_prefers_route_direction():
    assert FlightRadar._route_flow({"origin": "SFO", "destination": "LAX"}, "SFO") == "departure"
    assert FlightRadar._route_flow({"origin_city": "Seattle", "destination_city": "San Francisco"}, "SFO") == "arrival"
    assert (
        FlightRadar._route_flow(
            {"route_label": "San Francisco -> Chicago", "route": "SFO-ORD"},
            "SFO",
        )
        == "departure"
    )


def test_aircraft_flow_falls_back_to_radial_heading():
    assert FlightRadar._aircraft_flow({"track": 90}, "SFO", 100, 100, 120, 100, 90) == "departure"
    assert FlightRadar._aircraft_flow({"track": 270}, "SFO", 100, 100, 120, 100, 270) == "arrival"


def test_arriving_and_ground_aircraft_do_not_get_map_labels():
    assert not FlightRadar._should_label_plane(
        {"origin_city": "Seattle", "destination_city": "San Francisco", "track": 180},
        "SFO",
        100,
        100,
        100,
        80,
    )
    assert not FlightRadar._should_label_plane({"track": 270}, "SFO", 100, 100, 120, 100)
    assert not FlightRadar._should_label_plane(
        {"origin": "SFO", "destination": "LAX", "on_ground": True, "track": 90},
        "SFO",
        100,
        100,
        120,
        100,
    )
    assert FlightRadar._should_label_plane(
        {"callsign": "UAL123", "origin": "SFO", "destination": "LAX", "track": 270},
        "SFO",
        100,
        100,
        120,
        100,
    )
    assert not FlightRadar._should_label_plane({"callsign": "2B1D6", "track": 90}, "SFO", 100, 100, 120, 100)
    assert FlightRadar._should_label_plane({"callsign": "CPA873", "track": 90}, "SFO", 100, 100, 120, 100)


def test_google_static_map_url_has_distinct_day_and_night_styles():
    plugin = _plugin()
    inner = (0, 0, 320, 240)

    day_url = plugin._google_static_map_url(
        {"googleMapType": "terrain", "googleMapTheme": "day"},
        "TEST_KEY",
        37.6213,
        -122.3790,
        20,
        inner,
    )
    night_url = plugin._google_static_map_url(
        {"googleMapType": "terrain", "googleMapTheme": "night"},
        "TEST_KEY",
        37.6213,
        -122.3790,
        20,
        inner,
    )

    day_params = parse_qs(urlparse(day_url).query)
    night_params = parse_qs(urlparse(night_url).query)

    assert day_params["maptype"] == ["terrain"]
    assert night_params["maptype"] == ["terrain"]
    assert "feature:landscape|element:geometry|color:0xf4edd0" in day_params["style"]
    assert "feature:landscape|element:geometry|color:0x2f2d24" in night_params["style"]
    assert day_params["style"] != night_params["style"]


def test_theme_uses_bolder_comic_chrome():
    theme = FlightRadar._theme()

    assert sum(theme["bg"]) / 3 < 140
    assert max(theme["header_bg"]) < 30
    assert min(theme["panel"]) > 90
    assert theme["line"] == theme["ink"]
    assert theme["header_ink"] != theme["ink"]
    assert theme["panel"][2] > theme["panel"][0]
    assert theme["panel2"][2] > theme["panel2"][0]
    assert theme["plane_low"][0] > theme["plane_low"][2]
    assert theme["plane_cruise"][0] > theme["plane_cruise"][2]
    assert theme["plane_high"][0] > theme["plane_high"][2]
    assert theme["plane_low"] != theme["cyan"]
    assert theme["plane_cruise"] != theme["amber"]
    assert min(theme["plane_halo"]) > 150


def test_aircraft_list_order_places_arrivals_after_in_flight():
    snapshot = {
        "center": {"lat": 37.6213, "lon": -122.3790, "label": "SFO"},
        "aircraft": [
            {"callsign": "ARR1", "origin_city": "Seattle", "destination_city": "San Francisco", "distance_nm": 2},
            {"callsign": "DEP1", "origin": "SFO", "destination": "LAX", "distance_nm": 12},
            {"callsign": "OVER1", "route": "LAX-SEA", "distance_nm": 5},
            {"callsign": "GND1", "on_ground": True, "distance_nm": 1},
        ],
    }

    ordered = FlightRadar._ordered_aircraft_for_list(snapshot)

    assert [plane["callsign"] for plane in ordered] == ["OVER1", "DEP1", "ARR1", "GND1"]


def test_aircraft_list_order_uses_heading_when_route_is_unknown():
    snapshot = {
        "center": {"lat": 37.6213, "lon": -122.3790, "label": "SFO"},
        "aircraft": [
            {"callsign": "HDGARR", "lat": 37.75, "lon": -122.3790, "track": 180, "distance_nm": 2},
            {"callsign": "HDGDEP", "lat": 37.75, "lon": -122.3790, "track": 360, "distance_nm": 9},
        ],
    }

    ordered = FlightRadar._ordered_aircraft_for_list(snapshot)

    assert [plane["callsign"] for plane in ordered] == ["HDGDEP", "HDGARR"]


def test_plane_marker_renders_colored_aircraft_icon():
    plugin = _plugin()
    theme = plugin._theme()
    image = Image.new("RGB", (96, 48), theme["panel"])
    draw = ImageDraw.Draw(image)

    plugin._draw_plane_marker(draw, 24, 24, {"track": 45, "altitude_ft": 6000}, theme)
    plugin._draw_plane_marker(draw, 72, 24, {"track": 225, "altitude_ft": 35000}, theme)

    pixels = list(image.get_flattened_data())
    assert pixels.count(theme["plane_low"]) > 10
    assert pixels.count(theme["plane_high"]) > 10
    assert pixels.count(theme["plane_halo"]) > 10
    assert pixels.count(theme["plane_outline"]) > 10


def test_track_history_keeps_current_plus_five_previous_refreshes(tmp_path):
    plugin = _plugin()
    cache_path = tmp_path / ".flight_radar_tracks_test.json"
    original_track_history_file = FlightRadar._track_history_file
    FlightRadar._track_history_file = staticmethod(lambda: cache_path)

    try:
        aircraft = [{"hex": "A12345", "callsign": "UAL123", "lat": 37.6213, "lon": -122.3790}]
        for index in range(8):
            aircraft[0]["lon"] = -122.3790 + (index * 0.006)
            plugin._attach_track_history(aircraft, {}, 37.6213, -122.3790, 160)

        track_points = aircraft[0]["track_points"]
        assert DEFAULT_TRACK_HISTORY_POINTS == 6
        assert len(track_points) == 6
        assert round(track_points[0]["lon"], 4) == round(-122.3790 + (2 * 0.006), 4)
        assert round(track_points[-1]["lon"], 4) == round(-122.3790 + (7 * 0.006), 4)
    finally:
        FlightRadar._track_history_file = original_track_history_file


def test_trail_limit_allows_longer_history_path():
    points = [(0, 0), (24, 0), (48, 0), (72, 0), (96, 0), (120, 0)]

    limited = FlightRadar._limit_trail_points(points)

    assert limited[0] == (24, 0)
    assert limited[-1] == (120, 0)
    assert len(limited) == 5


def test_fetch_sources_tries_next_source_when_first_fails():
    plugin = _plugin()
    calls = []

    def fake_fetch_source(settings, device_config, source_key, lat, lon, radius_nm):
        calls.append(source_key)
        if source_key == "adsb_lol":
            raise RuntimeError("temporary fail")
        return [
            {
                "callsign": "TEST2",
                "lat": 37.7,
                "lon": -122.3,
                "altitude_ft": 12000,
                "speed_kt": 250,
                "track": 90,
                "distance_nm": 8,
                "source": source_key,
            }
        ]

    plugin._fetch_source = fake_fetch_source
    aircraft, source, statuses = plugin._fetch_sources(
        {},
        FakeDeviceConfig(),
        37.6213,
        -122.3790,
        160,
        90,
        ["adsb_lol", "adsb_fi"],
    )

    assert calls == ["adsb_lol", "adsb_fi"]
    assert source == "adsb_fi"
    assert aircraft[0]["callsign"] == "TEST2"
    assert [status.state for status in statuses] == ["failed", "ok"]


def test_render_sample_dashboard_size():
    plugin = _plugin()
    now = plugin._now(FakeDeviceConfig())
    sample = {
        "center": {"lat": 37.6213, "lon": -122.3790, "label": "Bay Area"},
        "radius_nm": 160,
        "source_label": "ADSB.lol",
        "warning": "",
        "from_cache": False,
        "statuses": [SourceStatus("adsb_lol", "ADSB.lol", "ok", 2, 120).to_dict()],
        "aircraft": [
            {
                "callsign": "UAL123",
                "hex": "A12345",
                "lat": 37.7,
                "lon": -122.3,
                "altitude_ft": 32000,
                "speed_kt": 442,
                "track": 178,
                "distance_nm": 7.2,
                "source": "adsb_lol",
            },
            {
                "callsign": "SWA88",
                "hex": "B12345",
                "lat": 37.2,
                "lon": -121.9,
                "altitude_ft": 8500,
                "speed_kt": 218,
                "track": 303,
                "distance_nm": 33,
                "source": "adsb_lol",
            },
        ],
    }

    image = plugin._render(sample, (800, 480), {}, now)

    assert image.size == (800, 480)


def test_flight_radar_base_font_uses_shared_resolver(monkeypatch):
    sentinel = object()
    calls = []
    monkeypatch.setattr(
        flight_radar_module,
        "get_base_ui_font",
        lambda size, bold=False: calls.append((size, bold)) or sentinel,
        raising=False,
    )

    assert FlightRadar._font(16, "bold") is sentinel
    assert FlightRadar._city_font(14, "bold") is sentinel
    assert calls == [(16, True), (14, True)]


def test_flight_auto_main_and_google_map_use_pinned_weather_theme_without_clock(monkeypatch):
    plugin = _plugin()
    snapshot = _sample_snapshot()
    now = datetime.fromisoformat(snapshot["generated_at"])
    monkeypatch.setattr(
        plugin,
        "_now",
        lambda *_args, **_kwargs: pytest.fail("map theme re-read the wall clock"),
    )
    monkeypatch.setattr(
        plugin,
        "resolve_theme",
        lambda *_args, **_kwargs: pytest.fail("pinned theme was re-resolved"),
    )

    day_settings = {"googleMapTheme": "auto", "_inkypi_theme": _canonical_theme("day")}
    night_settings = {"googleMapTheme": "auto", "_inkypi_theme": _canonical_theme("night")}
    day = plugin._render(snapshot, (800, 480), day_settings, now, FakeDeviceConfig())
    night = plugin._render(snapshot, (800, 480), night_settings, now, FakeDeviceConfig())

    assert plugin._google_map_theme(day_settings, FakeDeviceConfig()) == "day"
    assert plugin._google_map_theme(night_settings, FakeDeviceConfig()) == "night"
    assert day.getpixel((0, 100)) == day_settings["_inkypi_theme"]["palette"]["background"]
    assert night.getpixel((0, 100)) == night_settings["_inkypi_theme"]["palette"]["background"]
    assert FlightRadar._theme(day_settings["_inkypi_theme"])["panel"] == day_settings["_inkypi_theme"]["palette"]["panel"]
    assert FlightRadar._theme(night_settings["_inkypi_theme"])["panel"] == night_settings["_inkypi_theme"]["palette"]["panel"]
    assert list(day.get_flattened_data()).count(day_settings["_inkypi_theme"]["palette"]["panel"]) > 1_000
    assert list(night.get_flattened_data()).count(night_settings["_inkypi_theme"]["palette"]["panel"]) > 1_000
    assert day.tobytes() != night.tobytes()


def test_flight_theme_only_uses_matching_snapshot_and_never_writes_or_calls_provider(
    monkeypatch,
    tmp_path,
):
    plugin = _plugin()
    device = FakeDeviceConfig()
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    settings = {
        "mapMode": "google",
        "googleMapsApiKey": "TEST_KEY",
        "googleMapTheme": "auto",
        "_theme_render_only": True,
        "_inkypi_theme": _canonical_theme("night"),
    }
    source_order = plugin._source_order(settings)
    cache_key = plugin._cache_key(
        flight_radar_module.DEFAULT_LATITUDE,
        flight_radar_module.DEFAULT_LONGITUDE,
        flight_radar_module.DEFAULT_RADIUS_NM,
        flight_radar_module.DEFAULT_MAX_AIRCRAFT,
        source_order,
    )
    cache_file = plugin._cache_file(cache_key)
    plugin._write_json(
        cache_file,
        {
            "schema": flight_radar_module.CACHE_SCHEMA_VERSION,
            "fetched_at": 1.0,
            "snapshot": _sample_snapshot(),
        },
    )
    source_bytes = cache_file.read_bytes()

    monkeypatch.setattr(plugin, "_now", lambda *_args: pytest.fail("theme-only read wall clock"))
    monkeypatch.setattr(plugin, "_fetch_sources", lambda *_args: pytest.fail("theme-only called aircraft provider"))
    monkeypatch.setattr(plugin, "_attach_track_history", lambda *_args: pytest.fail("theme-only advanced track history"))
    monkeypatch.setattr(plugin, "_write_radar_context", lambda *_args: pytest.fail("theme-only advanced context"))
    monkeypatch.setattr(plugin, "_write_json", lambda *_args: pytest.fail("theme-only rewrote state"))
    monkeypatch.setattr(plugin, "_client", lambda: pytest.fail("theme-only fetched a map"))

    image = plugin.generate_image(settings, device)

    assert image.size == (800, 480)
    assert image.getpixel((0, 100)) == _canonical_theme("night")["palette"]["background"]
    assert cache_file.read_bytes() == source_bytes
    assert read_source_provenance(image) == SourceProvenance.STALE_CACHE


def test_outage_does_not_publish_old_flights_as_a_current_reading(monkeypatch, tmp_path):
    plugin = _plugin()
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(plugin, "_cache_file", lambda key: tmp_path / "flights.json")
    snapshot = _sample_snapshot()
    plugin._write_json(tmp_path / "flights.json", {
        "schema": flight_radar_module.CACHE_SCHEMA_VERSION,
        "fetched_at": 1, "snapshot": snapshot})
    for method in ("_airport_status", "_metar_status", "_taf_status"):
        monkeypatch.setattr(plugin, method, lambda *a, **k: {})

    def offline(*args):
        raise RuntimeError("offline")

    monkeypatch.setattr(plugin, "_fetch_sources", offline)
    published = []
    monkeypatch.setattr(flight_radar_module, "write_context", lambda *a, **kw: published.append(kw))
    shown = []

    def render(snapshot, size, settings, now, device_config):
        shown.append((snapshot["warning"], now.isoformat()))
        return Image.new("RGB", size)

    monkeypatch.setattr(plugin, "_render", render)
    for theme_only in (False, True):
        with plugin.generate_image({"_theme_render_only": theme_only}, FakeDeviceConfig()) as page:
            assert read_source_provenance(page) == SourceProvenance.STALE_CACHE
    assert not published
    assert shown == [("STALE CACHE", snapshot["generated_at"])] * 2


def test_flight_theme_only_cold_or_incompatible_snapshot_fails_closed_without_provider(
    monkeypatch,
    tmp_path,
):
    plugin = _plugin()
    device = FakeDeviceConfig()
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    provider_calls = []
    monkeypatch.setattr(
        plugin,
        "_fetch_sources",
        lambda *_args: provider_calls.append("provider") or ([], "none", []),
    )

    with pytest.raises(RuntimeError, match="matching FlightRadar source cache"):
        plugin.generate_image(
            {
                "_theme_render_only": True,
                "_inkypi_theme": _canonical_theme("day"),
            },
            device,
        )

    assert provider_calls == []


FAA_XML = """<AIRPORT_STATUS_INFORMATION><Update_Time>Sun Oct 25 15:36:28 2026 GMT</Update_Time>
<Delay_type><Name>Ground Delay Programs</Name><Ground_Delay_List><Ground_Delay><ARPT>SFO</ARPT>
<Reason>low ceilings</Reason><Avg>1 hour and 3 minutes</Avg><Max>2 hours</Max></Ground_Delay></Ground_Delay_List></Delay_type>
<Delay_type><Name>General Arrival/Departure Delay Info</Name><Arrival_Departure_Delay_List><Delay><ARPT>SFO</ARPT>
<Reason>wind</Reason><Arrival_Departure Type="Arrival"><Min>16 minutes</Min><Max>30 minutes</Max></Arrival_Departure>
</Delay><Delay><ARPT>SJC</ARPT><Reason>runway</Reason><Arrival_Departure Type="Departure"><Min>15 minutes</Min>
<Max>45 minutes</Max></Arrival_Departure></Delay></Arrival_Departure_Delay_List></Delay_type>
<Delay_type><Name>Airport Closures</Name><Airport_Closure_List><Airport><ARPT>OAK</ARPT>
<Reason>!OAK 10/001 OAK AD AP CLSD TO NON SKED TRANSIENT GA ACFT EXC PPR</Reason></Airport>
<Airport><ARPT>LAX</ARPT><Reason>runway work</Reason></Airport></Airport_Closure_List></Delay_type>
</AIRPORT_STATUS_INFORMATION>"""


def test_faa_status_keeps_each_bay_airports_worst_problem_and_ignores_ga_only_closures():
    airports = flight_radar_module.parse_faa_status(FAA_XML)

    assert airports == {"SFO": {"kind": "gdp", "minutes": 63, "reason": "low ceilings"},
                        "SJC": {"kind": "delay", "minutes": 45, "reason": "runway"}}
    assert flight_radar_module.faa_label(airports["SFO"]) == "地面延误63分"
    assert flight_radar_module.faa_label(airports["SJC"]) == "延误45分"
    assert flight_radar_module.faa_label({}) == "正常"
    with pytest.raises(ValueError):
        flight_radar_module.parse_faa_status("<html/>")


def test_faa_status_is_cached_reused_offline_and_dropped_when_old(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = _plugin()
    calls = []

    class Client:
        def request_text(self, *_args, **_kwargs):
            calls.append("faa")
            return type("Result", (), {"data": FAA_XML})()

    monkeypatch.setattr(plugin, "_client", lambda: Client())
    first = plugin._airport_status(1000.0, allow_network=True)
    assert first["SFO"]["kind"] == "gdp" and calls == ["faa"]
    assert plugin._airport_status(1100.0, allow_network=True) == first and calls == ["faa"]

    class Down:
        def request_text(self, *_args, **_kwargs):
            raise OSError("offline")

    monkeypatch.setattr(plugin, "_client", lambda: Down())
    assert plugin._airport_status(1000.0 + 3600, allow_network=True) == first
    assert plugin._airport_status(1000.0 + 3600, allow_network=False) == first
    assert plugin._airport_status(1000.0 + 3 * 3600, allow_network=True) is None


METAR_ROWS = [
    {"icaoId": "KSFO", "fltCat": "IFR", "wdir": 280, "wspd": 18, "wgst": 27, "visib": "3", "temp": 14.4,
     "clouds": [{"cover": "FEW", "base": 600}, {"cover": "BKN", "base": 900}, {"cover": "OVC", "base": 2000}],
     "rawOb": "METAR KSFO 251656Z 28018G27KT 3SM BKN009 OVC020 14/12 A3005"},
    {"icaoId": "KSJC", "fltCat": "VFR", "wdir": "VRB", "wspd": 3, "visib": "10+", "temp": 11, "clouds": []},
    {"icaoId": "KLAX", "fltCat": "VFR", "wdir": 250, "wspd": 8},
]


def test_metar_gives_each_bay_airport_its_category_wind_and_ceiling():
    airports = flight_radar_module.parse_metar(METAR_ROWS)

    assert set(airports) == {"SFO", "SJC"}
    sfo = airports["SFO"]
    assert (sfo["category"], sfo["wind_dir"], sfo["wind_kt"], sfo["gust_kt"], sfo["ceiling_ft"]) == ("IFR", 280, 18, 27, 900)
    assert airports["SJC"]["wind_dir"] == "VRB" and airports["SJC"]["ceiling_ft"] is None
    assert flight_radar_module.parse_metar({"error": 1}) == {}


def test_targets_take_their_aircraft_class_and_keep_climb_category_and_squawk():
    from plugins.flight_radar import pro_view

    classes = {kind: pro_view.aircraft_class({"type": kind}) for kind in
               ("B77W", "B744", "A320", "CRJ2", "DH8D", "C56X", "C172", "C17", "EC35")}
    assert classes == {"B77W": "heavy", "B744": "quad", "A320": "narrowbody", "CRJ2": "regional",
                       "DH8D": "turboprop", "C56X": "bizjet", "C172": "light", "C17": "quad", "EC35": "helicopter"}
    assert pro_view.aircraft_class({"type": "", "category": "A7"}) == "helicopter"
    assert all((pro_view.AIRCRAFT_DIR / f"{name}.png").is_file() for name in pro_view.AIRCRAFT_SCALES)
    plane = _plugin()._normalize_readsb_aircraft(
        {"hex": "abc123", "flight": "SWA2031 ", "lat": 37.5, "lon": -122.2, "alt_baro": 4400, "gs": 210,
         "track": 120, "baro_rate": 1792, "category": "A3", "squawk": "7700", "t": "B38M"},
        "adsb_lol", 37.62, -122.38)
    assert (plane["vertical_rate"], plane["category"], plane["squawk"]) == (1792, "A3", "7700")


def test_an_emergency_squawk_rings_its_target_in_red():
    plugin = _plugin()
    snapshot = _sample_snapshot()
    snapshot["aircraft"][0].update(type="B738", squawk="7700", vertical_rate=-1500, altitude_ft=6000)
    theme = plugin._theme(_canonical_theme("day"))
    now = datetime(2026, 10, 25, 9, 12, tzinfo=flight_radar_module.ZoneInfo("America/Los_Angeles"))

    alarmed = plugin._render(snapshot, (800, 480), {"_inkypi_theme": _canonical_theme("day")}, now)
    snapshot["aircraft"][0]["squawk"] = "4521"
    quiet = plugin._render(snapshot, (800, 480), {"_inkypi_theme": _canonical_theme("day")}, now)

    scope = (16, 98, 456, 468)
    assert theme["red"] in set(alarmed.crop(scope).get_flattened_data())
    assert alarmed.crop(scope).tobytes() != quiet.crop(scope).tobytes()


def test_pro_view_orders_strips_and_lays_out_the_board_scope_and_strips():
    from plugins.flight_radar import pro_view

    plugin = _plugin()
    snapshot = _sample_snapshot()
    snapshot["aircraft"] = [
        {"callsign": "JBU115", "hex": "A1", "lat": 37.6196, "lon": -122.3802, "altitude_ft": 0, "on_ground": True,
         "distance_nm": 0.1, "route": "JFK-SFO", "origin": "JFK", "destination": "SFO", "type": "A21N"},
        {"callsign": "SKW5519", "hex": "A2", "lat": 37.55, "lon": -122.30, "altitude_ft": 3500, "speed_kt": 180,
         "track": 300, "distance_nm": 4.2, "type": "E75L"},
        {"callsign": "UAL1597", "hex": "A3", "lat": 37.68, "lon": -122.25, "altitude_ft": 9000, "speed_kt": 250,
         "track": 280, "distance_nm": 6.1, "route": "CMH-SFO", "origin": "CMH", "destination": "SFO", "type": "B738",
         "registration": "N76533"},
    ]
    snapshot["metar"] = flight_radar_module.parse_metar(METAR_ROWS)
    snapshot["airports"] = {"SFO": {"kind": "gdp", "minutes": 63, "reason": "low ceilings"}}

    ordered, _center = pro_view.strip_order(plugin, snapshot)
    # Airborne with a route, then airborne without, then on the ground.
    assert [plane["callsign"] for plane in ordered] == ["UAL1597", "SKW5519", "JBU115"]
    assert pro_view._route(plugin, ordered[0]).endswith("SFO")
    # Official marks are bundled with transparent backgrounds: airlines' wordmarks and the airports' logos.
    united = pro_view.airline_logo("UAL", 64, 28)
    assert united is not None and united.mode == "RGBA" and united.getpixel((0, 0))[3] == 0
    assert pro_view.airline_logo("ZZZ", 64, 28) is None
    assert all(pro_view.airport_logo(code, 16, 64) is not None for code in flight_radar_module.FAA_AIRPORTS)

    now = datetime(2026, 10, 25, 9, 12, tzinfo=flight_radar_module.ZoneInfo("America/Los_Angeles"))
    image = plugin._render(snapshot, (800, 480), {"_inkypi_theme": _canonical_theme("day")}, now)
    theme = plugin._theme(_canonical_theme("day"))

    assert image.size == (800, 480)
    # SFO's IFR chip is red on the airport board.
    x0, y0, _x1, _y1 = pro_view.BOARD
    chip = [image.getpixel((x, y0 + 12)) for x in range(int(x0) + 62, int(x0) + 100)]
    assert theme["red"] in chip
    # The classic layout is still there when asked for.
    classic = plugin._render(snapshot, (800, 480), {"_inkypi_theme": _canonical_theme("day"), "layout": "classic"}, now)
    assert classic.tobytes() != image.tobytes()


def test_strips_and_scope_carry_airport_marks_phase_icons_and_the_chart():
    from plugins.flight_radar import pro_view

    # An airport's own logo where Wikidata has one, else its country's flag, else nothing.
    assert pro_view.route_mark("ORD", 14, 34) is not None
    assert pro_view.route_mark("MEM", 14, 34) is not None  # the United States flag
    assert pro_view.route_mark("ZZZ", 14, 34) is None
    manifest, layers, features = pro_view._chart()
    assert layers.size == tuple(manifest["image_size"])
    idents = {navaid["ident"] for navaid in features["navaids"]}
    assert {"SFO", "OAK", "SJC", "OSI"} <= idents
    assert {airport["iata"] for airport in features["airports"]} >= {"SFO", "OAK", "SJC"}

    plugin = _plugin()
    theme = plugin._theme(_canonical_theme("day"))
    image = Image.new("RGB", (60, 40), theme["panel"])
    draw = ImageDraw.Draw(image)
    pro_view._phase_icon(plugin, draw, (4, 4, 30, 30), "departure", theme)
    # A plain icon: the aircraft and runway in the phase colour, no plate behind them.
    assert image.getpixel((5, 5)) == theme["panel"]
    assert theme["red"] in [image.getpixel((x, y)) for x in range(4, 30) for y in range(4, 30)]

    snapshot = _sample_snapshot()
    now = datetime(2026, 10, 25, 9, 12, tzinfo=flight_radar_module.ZoneInfo("America/Los_Angeles"))
    charted = plugin._render(snapshot, (800, 480), {"_inkypi_theme": _canonical_theme("day")}, now)
    plain = plugin._render(snapshot, (800, 480), {"_inkypi_theme": _canonical_theme("day"), "mapMode": "none"}, now)
    # The chart paints the Bay south of the scope's centre; with no map the panel stays plain there.
    x, y = 270, 300
    assert charted.getpixel((x, y)) != plain.getpixel((x, y))


def test_scope_frames_the_three_bay_airports_on_a_terrain_chart():
    from plugins.flight_radar import pro_view

    plugin = _plugin()
    snapshot = _sample_snapshot()
    lat, lon, radius = pro_view.scope_view(plugin, snapshot, {})
    assert radius < flight_radar_module.DEFAULT_DISPLAY_RADIUS_NM
    # SFO, OAK and SJC all sit inside the ring, at least a mile and a half in from it.
    for airport in pro_view.BAY_AIRPORTS.values():
        assert plugin._distance_nm(lat, lon, *airport) < radius - 1.5
    # The settings form's defaults keep that view; the page's own centre or range replaces it.
    defaults = {"latitude": "37.6213", "longitude": "-122.3790", "displayRadiusNm": "20"}
    assert pro_view.scope_view(plugin, snapshot, defaults) == (lat, lon, radius)
    assert pro_view.scope_view(plugin, snapshot, {"displayRadiusNm": "30"}) == (lat, lon, 30)
    own = pro_view.scope_view(plugin, {**snapshot, "center": {"lat": 37.7, "lon": -122.2}}, {"latitude": "37.7",
                                                                                             "longitude": "-122.2"})
    assert own == (37.7, -122.2, flight_radar_module.DEFAULT_DISPLAY_RADIUS_NM)

    # The chart covers that view and carries 3DEP heights and the summits' spot elevations.
    manifest, layers, features = pro_view._chart()
    bounds = manifest["bounds_wgs84"]
    assert bounds["south"] < lat - radius / 60 and bounds["north"] > lat + radius / 60
    heights = layers.getchannel("B")
    assert heights.getextrema()[1] * manifest["elevation_step_ft"] > 3000
    assert any(spot["feet"] > 2000 for spot in features["spots"])
    # Contours: one line where the height crosses a band; a double line for an index contour.
    ramp = Image.linear_gradient("L").resize((20, 40))
    assert 0 < pro_view._contour_lines(ramp, 64, False).histogram()[255] < pro_view._contour_lines(ramp, 64, True).histogram()[255]
    assert pro_view._contour_lines(Image.new("L", (20, 20), 30), 10, True).getextrema() == (0, 0)


def test_strips_estimate_landing_and_take_off_times_for_bay_flights():
    from plugins.flight_radar import pro_view

    plugin = _plugin()
    now = datetime(2026, 10, 25, 9, 30, tzinfo=flight_radar_module.ZoneInfo("America/Los_Angeles"))
    # 12 NM east of SFO at 180 kt, inbound: about 6.6 minutes with the approach.
    arrival = {"lat": 37.6213, "lon": -122.1270, "speed_kt": 180, "origin": "LAX", "destination": "SFO"}
    departure = {"lat": 37.6213, "lon": -122.1270, "speed_kt": 240, "origin": "SFO", "destination": "OGG"}
    overflight = {"lat": 37.6, "lon": -122.1, "speed_kt": 400, "origin": "SEA", "destination": "LAX"}

    assert pro_view.flight_time(plugin, arrival, now) == "预计 09:36 到"
    assert pro_view.flight_time(plugin, departure, now) == "约 09:25 起飞"
    assert pro_view.flight_time(plugin, overflight, now) == ""
    assert pro_view.flight_time(plugin, {**arrival, "on_ground": True}, now) == ""


def test_strips_show_each_route_as_its_progress_between_two_big_codes():
    from plugins.flight_radar import pro_view

    # The aircraft sits by its phase: just out, passing, nearly in; on the ground at its Bay end.
    assert pro_view._strip_progress("departure", {}) < pro_view._strip_progress("overflight", {}) \
        < pro_view._strip_progress("arrival", {})
    assert pro_view._strip_progress("ground", {"origin": "SFO", "destination": "JFK"}) == 0.0
    assert pro_view._strip_progress("ground", {"origin": "JFK", "destination": "SFO"}) == 1.0

    plugin = _plugin()
    theme = plugin._theme(_canonical_theme("day"))
    plane = {"callsign": "UAL737", "origin": "SEA", "destination": "SFO", "lat": 37.71, "lon": -122.2,
             "speed_kt": 176}
    image = Image.new("RGB", (300, 40), theme["panel2"])
    pro_view._strip_route(plugin, image, ImageDraw.Draw(image), plane, "arrival", (10, 4, 290, 36), "预计 13:18 到",
                          theme)
    # Both codes in ink at the ends, the route line and the aircraft in the arrival colour between.
    assert theme["ink"] in set(image.crop((10, 4, 70, 26)).get_flattened_data())
    assert theme["ink"] in set(image.crop((230, 4, 290, 26)).get_flattened_data())
    assert theme["blue"] in set(image.crop((100, 4, 230, 26)).get_flattened_data())


@pytest.mark.parametrize("mode", ["day", "night"])
def test_cargo_airline_emblems_preserve_callsigns_routes_and_brand_colours(monkeypatch, mode):
    from plugins.flight_radar import pro_view

    plugin = _plugin()
    theme = plugin._theme(_canonical_theme(mode))
    snapshot = _sample_snapshot()
    snapshot["aircraft"] = [
        {"callsign": "CKK222", "origin": "LAX", "destination": "PVG", "distance_nm": 2,
         "lat": 37.7, "lon": -122.3, "speed_kt": 430, "type": "B77L"},
        {"callsign": "UPS5944", "origin": "SDF", "destination": "OAK", "distance_nm": 3,
         "lat": 37.75, "lon": -122.2, "speed_kt": 230, "type": "B763"},
    ]
    labels = []
    original = ImageDraw.ImageDraw.text

    def record(self, xy, text, *args, **kwargs):
        labels.append(str(text))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    image = Image.new("RGB", (800, 480), theme["bg"])
    pro_view._strips(plugin, image, snapshot, theme, datetime.fromisoformat(snapshot["generated_at"]))

    assert {"CKK222", "UPS5944", "LAX", "PVG", "SDF", "OAK"} <= set(labels)
    assert "CKK" not in labels and "UPS" not in labels
    left, top = pro_view.STRIPS[0] + 14, pro_view.STRIPS[1] + 29
    ckk = image.crop((left, top, left + 20, top + 18))
    ups = image.crop((left, top + pro_view.STRIP_H + pro_view.STRIP_GAP,
                      left + 20, top + pro_view.STRIP_H + pro_view.STRIP_GAP + 18))
    assert any(r > 150 and r > 2 * g and r > 2 * b for r, g, b in ckk.get_flattened_data())
    assert any(r > 180 and 90 < g < 230 and b < 60 for r, g, b in ups.get_flattened_data())
    assert any(30 < r < 90 and g < 15 and b < 15 for r, g, b in ups.get_flattened_data())


def _taf_period(start, end, change=None, wx=None, clouds=(), wspd=8, wgst=None, visib="6+", probability=None):
    return {"timeFrom": start, "timeTo": end, "fcstChange": change, "probability": probability, "wdir": 180,
            "wspd": wspd, "wgst": wgst, "visib": visib, "wxString": wx, "vertVis": None,
            "clouds": [{"cover": cover, "base": base} for cover, base in clouds]}


# KOAK's TAF of 2026-11-02 23:36Z (the source scout's sample), its periods from 00Z on the 3rd.
TAF_ROWS = [
    {"icaoId": "KOAK", "fcsts": [
        _taf_period(1793664000, 1793685600, clouds=[("BKN", 20000)], wspd=5),
        _taf_period(1793685600, 1793718000, "FM", clouds=[("BKN", 10000)], wspd=7),
        _taf_period(1793718000, 1793728800, "FM", "VCSH", [("OVC", 5000)], wspd=9),
        _taf_period(1793728800, 1793736000, "FM", "-RA", [("BKN", 2500), ("OVC", 5000)], wspd=12, visib=6),
        _taf_period(1793736000, 1793761200, "FM", "-SHRA", [("FEW", 2000), ("BKN", 3000)], wspd=7),
    ]},
    {"icaoId": "KSJC", "fcsts": [
        _taf_period(1793664000, 1793700000, clouds=[("FEW", 8000)]),
        _taf_period(1793710800, 1793718000, "TEMPO", "-SHRA BR", [("BKN", 2800)], wspd=None, visib="4"),
        _taf_period(1793700000, 1793750000, "FM", None, [("SCT", 6000)]),
    ]},
    {"icaoId": "KSFO", "fcsts": [_taf_period(1793664000, 1793750000, clouds=[("FEW", 8000)], wgst=None)]},
    {"icaoId": "KLAX", "fcsts": [_taf_period(1793664000, 1793750000, "FM", "TSRA")]},
]
PACIFIC_ZONE = flight_radar_module.ZoneInfo("America/Los_Angeles")
TAF_NOW = datetime(2026, 11, 2, 15, 40, tzinfo=PACIFIC_ZONE)


def test_taf_gives_each_bay_airport_its_next_significant_change():
    airports = flight_radar_module.parse_taf(TAF_ROWS)

    assert set(airports) == {"OAK", "SJC", "SFO"}
    rain = airports["OAK"][3]
    assert (rain["change"], rain["wx"], rain["ceiling_ft"], rain["wind_kt"]) == ("FM", "-RA", 2500, 12)
    # Showers only in the vicinity and a 5,000 ft deck do not count; the rain from 18Z does.
    assert flight_radar_module.taf_outlook(airports["OAK"], TAF_NOW) == "明 10 时起 小雨 · 云底 2,500ft"
    assert flight_radar_module.taf_outlook(airports["SJC"], TAF_NOW) == "明 5–7 时间有 小阵雨轻雾 · 云底 2,800ft · 能见 4SM"
    assert flight_radar_module.taf_outlook(airports["SFO"], TAF_NOW) == "预报平稳"
    # Once the rain is on, it reads as now; after the forecast ends there is nothing to say.
    during = datetime(2026, 11, 3, 10, 30, tzinfo=PACIFIC_ZONE)
    assert flight_radar_module.taf_outlook(airports["OAK"], during) == "现 小雨 · 云底 2,500ft"
    assert flight_radar_module.taf_outlook(airports["OAK"], datetime(2026, 11, 5, tzinfo=PACIFIC_ZONE)) == ""
    probable = [{"start": 1793700000, "end": 1793710000, "change": "PROB", "probability": 30, "wx": "TSRA",
                 "wind_kt": 10, "gust_kt": 30, "visibility": 3, "ceiling_ft": 1500}]
    assert flight_radar_module.taf_outlook(probable, TAF_NOW) == "明 2 时 30% 可能 雷雨 · 云底 1,500ft · 能见 3SM · 阵风 30KT"
    assert [flight_radar_module.taf_weather(wx) for wx in ("+RA", "TSRA", "VCSH", "FG", "-DZ BR", "")] == [
        "大雨", "雷雨", "", "雾", "小毛毛雨轻雾", ""]
    assert flight_radar_module.parse_taf({"error": 1}) == {}


def test_taf_is_cached_reused_offline_and_dropped_when_old(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = _plugin()
    calls = []

    class Client:
        def request_json(self, *_args, **kwargs):
            calls.append(kwargs["params"]["ids"])
            return type("Result", (), {"data": TAF_ROWS})()

    monkeypatch.setattr(plugin, "_client", lambda: Client())
    first = plugin._taf_status(1000.0, allow_network=True)
    assert set(first) == {"OAK", "SJC", "SFO"} and calls == ["KSFO,KSJC,KOAK"]
    assert plugin._taf_status(1600.0, allow_network=True) == first and len(calls) == 1

    class Down:
        def request_json(self, *_args, **_kwargs):
            raise OSError("offline")

    monkeypatch.setattr(plugin, "_client", lambda: Down())
    assert plugin._taf_status(1000.0 + 3 * 3600, allow_network=True) == first
    assert plugin._taf_status(1000.0 + 3 * 3600, allow_network=False) == first
    assert plugin._taf_status(1000.0 + 9 * 3600, allow_network=True) is None


def test_targets_keep_the_altitude_they_are_cleared_to():
    from plugins.flight_radar import pro_view

    plugin = _plugin()
    raw = {"hex": "a24493", "flight": "SWA3212 ", "lat": 37.59, "lon": -122.29, "alt_baro": 14525, "gs": 370.8,
           "track": 132.8, "baro_rate": 3456, "nav_altitude_mcp": 19008, "t": "B737"}
    climbing = plugin._normalize_readsb_aircraft(raw, "adsb_lol", 37.62, -122.38)
    assert climbing["target_altitude_ft"] == 19000
    assert pro_view.target_level(plugin, climbing) == (1, "190")
    assert pro_view._altitude_with_target(plugin, climbing) == "14,500→FL190"
    fms = plugin._normalize_readsb_aircraft({**raw, "nav_altitude_mcp": None, "nav_altitude_fms": 11000},
                                            "adsb_lol", 37.62, -122.38)
    assert fms["target_altitude_ft"] == 11000 and pro_view.target_level(plugin, fms) is None  # it climbs away
    assert plugin._normalize_readsb_aircraft({**raw, "nav_altitude_mcp": -5}, "adsb_lol", 37.62,
                                             -122.38)["target_altitude_ft"] is None
    # Level at its target, or with none: nothing to add.
    assert pro_view.target_level(plugin, {**climbing, "altitude_ft": 18900, "vertical_rate": 0}) is None
    assert pro_view.target_level(plugin, {**climbing, "target_altitude_ft": None}) is None
    descending = {**climbing, "altitude_ft": 9000, "vertical_rate": 0, "target_altitude_ft": 5000}
    assert pro_view.target_level(plugin, descending) == (-1, "050")
    assert pro_view._altitude_with_target(plugin, descending) == "9,000→5,000 ft"


def test_data_blocks_and_the_board_show_cleared_levels_and_the_forecast(monkeypatch):
    from PIL import ImageDraw as Draw

    plugin = _plugin()
    snapshot = _sample_snapshot()
    snapshot["aircraft"][0].update(altitude_ft=14525, vertical_rate=3456, target_altitude_ft=19000, type="B737")
    snapshot["metar"] = flight_radar_module.parse_metar(METAR_ROWS)
    snapshot["taf"] = flight_radar_module.parse_taf(TAF_ROWS)
    drawn = []
    original = Draw.ImageDraw.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(Draw.ImageDraw, "text", record)
    image = plugin._render(snapshot, (800, 480), {"_inkypi_theme": _canonical_theme("night")}, TAF_NOW)

    assert image.size == (800, 480)
    assert {"145", "190", "44", "TAF"} <= set(drawn)
    assert "明 10 时起 小雨 · 云底 2,500ft" in drawn and "预报平稳" in drawn
    drawn.clear()
    snapshot.pop("taf")
    plugin._render(snapshot, (800, 480), {"_inkypi_theme": _canonical_theme("day")}, TAF_NOW)
    assert "KOAK · 奥克兰" in drawn and "TAF" not in drawn


def test_nothing_from_the_scope_lands_on_the_airport_board():
    from plugins.flight_radar import pro_view

    plugin = _plugin()
    snapshot = _sample_snapshot()
    theme = plugin._theme(_canonical_theme("day"))
    image = Image.new("RGB", (800, 480), theme["bg"])
    pro_view._scope(plugin, image, snapshot, theme, {}, None)
    x0, y0, x1, y1 = pro_view.SCOPE
    outside = [image.getpixel((x, y)) for x in range(0, 800, 2) for y in range(0, y0 - 1, 2)]
    assert set(outside) == {theme["bg"]}


def _route_plugin(monkeypatch, tmp_path):
    plugin = _plugin()
    monkeypatch.setattr(plugin, "_route_cache_file", lambda: tmp_path / "routes_v2.json")
    return plugin


def _known_route(route):
    origin, destination = route.split("-")
    return {"route": route, "origin": origin, "destination": destination, "route_label": "",
            "origin_city": "", "destination_city": ""}


def test_a_failed_route_lookup_is_not_remembered_as_no_route(monkeypatch, tmp_path):
    plugin = _route_plugin(monkeypatch, tmp_path)
    asked = []
    answers = iter([RuntimeError("airping down"), None, {"UAL12": _known_route("SFO-ORD")}])

    def source(name, missing, _timeout):
        asked.append((name, [callsign for callsign, _plane in missing]))
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(plugin, "_fetch_route_source", source)

    first = [{"callsign": "UAL12"}, {"callsign": "SWA34"}]
    plugin._enrich_routes(first, {}, FakeDeviceConfig(), 37.6, -122.4)

    # Both sources failed: nothing is stored, so the next refresh asks for the same flights.
    assert "route" not in first[0]
    assert plugin._read_json(tmp_path / "routes_v2.json").get("routes") == {}

    second = [{"callsign": "UAL12"}, {"callsign": "SWA34"}]
    plugin._enrich_routes(second, {}, FakeDeviceConfig(), 37.6, -122.4)

    assert asked == [("airping", ["UAL12", "SWA34"]), ("adsb_lol", ["UAL12", "SWA34"]),
                     ("airping", ["UAL12", "SWA34"])]
    assert second[0]["route"] == "SFO-ORD"
    stored = plugin._read_json(tmp_path / "routes_v2.json")["routes"]
    # The source answered: the flight it does not know is remembered as having no route.
    assert stored["UAL12"]["route"] == "SFO-ORD" and stored["SWA34"]["route"] == ""

    monkeypatch.setattr(plugin, "_fetch_route_source", lambda *_args: pytest.fail("asked again within the cache life"))
    plugin._enrich_routes([{"callsign": "UAL12"}, {"callsign": "SWA34"}], {}, FakeDeviceConfig(), 37.6, -122.4)


def test_a_source_that_knows_none_of_the_flights_is_an_answer(monkeypatch, tmp_path):
    plugin = _route_plugin(monkeypatch, tmp_path)
    monkeypatch.setattr(plugin, "_fetch_route_source", lambda *_args: {})

    plugin._enrich_routes([{"callsign": "UAL12"}], {}, FakeDeviceConfig(), 37.6, -122.4)

    assert plugin._read_json(tmp_path / "routes_v2.json")["routes"]["UAL12"]["route"] == ""


@pytest.mark.parametrize("body, expected", [
    (b"", None),
    (b'"not json inside"', None),
    (b'{"planes": "nope"}', None),
    (b"[]", {}),
    (b'[{"callsign": "UAL12", "_airport_codes_iata": "SFO-ORD"}]', {"UAL12": "SFO-ORD"}),
])
def test_route_source_tells_an_empty_answer_from_no_answer(monkeypatch, body, expected):
    plugin = _plugin()

    class Client:
        def request_bytes(self, *_args, **_kwargs):
            return type("Response", (), {"data": body})()

    monkeypatch.setattr(plugin, "_client", lambda: Client())

    result = plugin._fetch_route_source("airping", [("UAL12", {"lat": 37.6, "lon": -122.4})], 4)

    assert (result if result is None else {key: value["route"] for key, value in result.items()}) == expected
    assert plugin._fetch_route_source("unknown", [("UAL12", {})], 4) is None


def test_cancellation_leaves_the_aircraft_route_and_map_lookups(monkeypatch, tmp_path):
    from runtime.refresh_contracts import TaskCancelled

    def cancel(*_args, **_kwargs):
        raise TaskCancelled("stop")

    plugin = _route_plugin(monkeypatch, tmp_path)
    monkeypatch.setattr(plugin, "_fetch_route_source", cancel)
    with pytest.raises(TaskCancelled):
        plugin._enrich_routes([{"callsign": "UAL12"}], {}, FakeDeviceConfig(), 37.6, -122.4)

    plugin = _plugin()
    monkeypatch.setattr(plugin, "_fetch_source", cancel)
    with pytest.raises(TaskCancelled):
        plugin._fetch_sources({}, FakeDeviceConfig(), 37.6, -122.4, 60, 40, ["adsb_lol"])

    plugin = _plugin()
    monkeypatch.setattr(plugin, "_cache_file", lambda _key: tmp_path / "snapshot.json")
    monkeypatch.setattr(plugin, "_fetch_sources", cancel)
    with pytest.raises(TaskCancelled):
        plugin._get_snapshot({}, FakeDeviceConfig(), datetime(2026, 12, 4, 12, 0))

    plugin = _plugin()
    monkeypatch.setattr(plugin, "_map_cache_file", lambda _url: tmp_path / "map.png")
    monkeypatch.setattr(plugin, "_client", lambda: type("Client", (), {"request_bytes": cancel})())
    with pytest.raises(TaskCancelled):
        plugin._load_external_map({"mapMode": "image", "mapImageUrl": "https://example.test/map.png"},
                                  FakeDeviceConfig(), 37.6, -122.4, 60, (0, 0, 100, 100))


def test_adsb_fi_is_the_second_aircraft_source_and_takes_over_a_saved_airplanes_live(monkeypatch):
    plugin = _plugin()

    assert plugin._source_order({})[:3] == ["adsb_lol", "adsb_fi", "opensky"]
    assert plugin._source_order({"sourceOrder": "adsb_lol\nairplanes_live\nopensky"}) == ["adsb_lol", "adsb_fi", "opensky"]
    assert plugin._source_order({"sourceOrder": "airplanes.live, adsb.fi, OpenSky"}) == ["adsb_fi", "opensky"]
    assert flight_radar_module.SOURCE_LABELS["adsb_fi"] == "adsb.fi"
    assert "airplanes_live" not in flight_radar_module.DEFAULT_SOURCE_ORDER
    asked = []

    class Client:
        def request_json(self, _method, url, **_kwargs):
            asked.append(url)
            return type("Result", (), {"data": {"ac": [
                {"hex": "a1b2c3", "flight": "UAL123  ", "lat": 37.7, "lon": -122.3, "alt_baro": 12000, "gs": 250,
                 "track": 90, "t": "B738", "r": "N12345", "seen": 1.2, "desc": "BOEING 737-800", "ownOp": "UNITED"},
            ], "msg": "No error", "total": 1}})()

    monkeypatch.setattr(plugin, "_client", lambda: Client())
    aircraft = plugin._fetch_source({}, FakeDeviceConfig(), "adsb_fi", 37.6213, -122.379, 160)

    # The radius is in nautical miles, and the setting is already held within adsb.fi's 250.
    assert asked == ["https://opendata.adsb.fi/api/v3/lat/37.6213/lon/-122.3790/dist/160"]
    assert plugin._int_setting({"radiusNm": 400}, "radiusNm", 160, 25, 250) == 250
    assert len(aircraft) == 1 and aircraft[0]["callsign"] == "UAL123" and aircraft[0]["source"] == "adsb_fi"
