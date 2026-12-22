import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytz
import requests
from PIL import Image

from plugins.weather import weather as weather_module
from plugins.weather.weather import Weather
from runtime.refresh_contracts import TaskCancelled
from runtime.resource_deferral import ResourcePressureDeferred
from plugins.base_plugin.render_provenance import (  # noqa: E402
    SourceProvenance,
    read_source_provenance,
)
from utils import theme_utils
from utils.theme_utils import EFFECTIVE_THEME_CONTEXT_INFO_KEY


WEATHER_PLUGIN_ROOT = Path(__file__).resolve().parents[1] / "src" / "plugins" / "weather"


def test_weather_background_uses_native_solid_epaper_colors():
    manifest = json.loads(
        (WEATHER_PLUGIN_ROOT / "plugin-info.json").read_text(encoding="utf-8")
    )
    css = (WEATHER_PLUGIN_ROOT / "render" / "weather.css").read_text(
        encoding="utf-8"
    )

    assert manifest["theme"]["day"]["background"] == "#ffffff"
    assert manifest["theme"]["night"]["background"] == "#000000"
    assert "background-image: none" in css


def test_weather_forecast_card_borders_follow_visible_theme_ink():
    html = (WEATHER_PLUGIN_ROOT / "render" / "weather.html").read_text(
        encoding="utf-8"
    )

    assert "--theme-rule: {{ theme.css.ink|default('#000000') }}" in html


class FakeDeviceConfig:
    def __init__(self, config=None):
        self.config = {
            "timezone": "America/Los_Angeles",
            "time_format": "24h",
            "theme_mode": "auto",
            **(config or {}),
        }

    def get_config(self, key=None, default=None):
        if key is None:
            return self.config
        return self.config.get(key, default)

    def get_resolution(self):
        return (64, 32)

    def load_env_key(self, key):
        assert key == "OPEN_WEATHER_MAP_SECRET"
        return "test-key"


def _plugin():
    plugin = Weather.__new__(Weather)
    plugin.config = {"id": "weather"}
    return plugin


def _settings(provider="OpenWeatherMap", **overrides):
    return {
        "latitude": "37.5485",
        "longitude": "-121.9886",
        "units": "metric",
        "weatherProvider": provider,
        "titleSelection": "custom",
        "customTitle": "Fremont, California",
        "weatherTimeZone": "locationTimeZone",
        "themeMode": "auto",
        **overrides,
    }


def _openweather_payload(
    *,
    timezone_name="America/Los_Angeles",
    current_sun=True,
    daily_sun=True,
):
    tz = pytz.timezone(timezone_name)
    noon = tz.localize(datetime(2026, 7, 12, 12, 0))
    sunrise = tz.localize(datetime(2026, 7, 12, 5, 56))
    sunset = tz.localize(datetime(2026, 7, 12, 20, 31))
    daily = {
        "dt": int(noon.timestamp()),
        "weather": [{"icon": "02d"}],
        "temp": {"max": 31, "min": 17},
        "moon_phase": 0.25,
    }
    if daily_sun:
        daily.update(
            {"sunrise": int(sunrise.timestamp()), "sunset": int(sunset.timestamp())}
        )
    current = {
        "dt": int(noon.timestamp()),
        "weather": [{"icon": "02d"}],
        "temp": 25,
        "feels_like": 24,
        "wind_deg": 90,
        "wind_speed": 3,
        "humidity": 40,
        "pressure": 1012,
        "uvi": 4,
        "visibility": 10000,
    }
    if current_sun:
        current.update(
            {"sunrise": int(sunrise.timestamp()), "sunset": int(sunset.timestamp())}
        )
    return {
        "timezone": timezone_name,
        "current": current,
        "daily": [daily],
        "hourly": [],
    }


def _openmeteo_payload(
    *,
    timezone_name="Asia/Tokyo",
    date="2026-07-12",
    sunrise="2026-07-12T04:35",
    sunset="2026-07-12T18:58",
):
    return {
        "timezone": timezone_name,
        "current": {
            "time": f"{date}T12:00",
            "temperature": 27,
            "apparent_temperature": 28,
            "weather_code": 2,
            "is_day": 1,
            "windspeed": 2,
            "winddirection": 180,
        },
        "daily": {
            "time": [date],
            "weathercode": [2],
            "temperature_2m_max": [31],
            "temperature_2m_min": [20],
            "sunrise": [] if sunrise is None else [sunrise],
            "sunset": [] if sunset is None else [sunset],
        },
        "hourly": {
            "time": [f"{date}T12:00"],
            "temperature_2m": [27],
            "precipitation": [0],
            "precipitation_probability": [0],
            "relative_humidity_2m": [55],
            "surface_pressure": [1010],
            "visibility": [10000],
            "weather_code": [2],
        },
    }


def _air_quality_openweather():
    return {"list": [{"main": {"aqi": 1}}]}


def _air_quality_openmeteo(date="2026-07-12"):
    return {
        "hourly": {
            "time": [f"{date}T12:00"],
            "us_aqi": [44],
            "uv_index": [4],
        }
    }


def _fixed_now(plugin, value):
    plugin._now = lambda tz: value.astimezone(tz)


def _capture_render(plugin):
    captured = {}

    def render(dimensions, html_file, css_file, template_params, **kwargs):
        captured.update(template_params)
        captured["_render_args"] = (dimensions, html_file, css_file)
        captured["_render_kwargs"] = kwargs
        return Image.new("RGB", dimensions, "black")

    plugin.render_image = render
    return captured


def _install_openweather(plugin, payload=None):
    payload = payload or _openweather_payload()
    plugin.get_weather_data = lambda *_args: payload
    plugin.get_air_quality = lambda *_args: _air_quality_openweather()
    plugin.get_location = lambda *_args: "Fremont, California"
    plugin.parse_forecast = lambda *_args: []
    plugin.parse_hourly = lambda *_args: []


def _install_openmeteo(plugin, payload=None):
    payload = payload or _openmeteo_payload()
    plugin.get_open_meteo_data = lambda *_args, **_kwargs: payload
    plugin.get_open_meteo_air_quality = (
        lambda *_args, **_kwargs: _air_quality_openmeteo(payload["daily"]["time"][0])
    )
    plugin.parse_open_meteo_forecast = lambda *_args: []
    plugin.parse_open_meteo_hourly = lambda *_args: []


def _sun_points(template_params):
    return {
        point["label"]: (point["measurement"], point["unit"])
        for point in template_params["data_points"]
        if point["label"] in {"Sunrise", "Sunset"}
    }


def test_weather_success_publishes_astronomy_before_resolve_and_render(
    monkeypatch,
):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    calls = []

    def write_context(*_args, **_kwargs):
        calls.append("write_context")
        return True

    def resolve_theme(*_args, **kwargs):
        calls.append("resolve_theme")
        assert kwargs["astronomy"]["timezone"] == "America/Los_Angeles"
        return {
            "requested_mode": "auto",
            "mode": "day",
            "source": "weather",
            "reason": "sunrise/sunset",
            **kwargs["astronomy"],
            "palette": {},
            "css": {},
        }

    def render(*_args, **_kwargs):
        calls.append("render_image")
        return Image.new("RGB", (64, 32), "white")

    monkeypatch.setattr(weather_module, "write_context", write_context)
    plugin.resolve_theme = resolve_theme
    plugin.render_image = render

    image = plugin.generate_image(_settings(), FakeDeviceConfig())

    assert calls == ["write_context", "resolve_theme", "render_image"]
    assert image.info[EFFECTIVE_THEME_CONTEXT_INFO_KEY]["mode"] == "day"


def test_weather_does_not_replace_original_ui_when_browser_is_down(
    monkeypatch,
    tmp_path,
):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)
    plugin.resolve_theme = lambda *_a, **_k: {
        "requested_mode": "auto",
        "mode": "day",
        "source": "weather",
        "reason": "sunrise/sunset",
        "palette": {},
        "css": {},
    }
    plugin.render_image = lambda *_a, **_k: None

    with pytest.raises(RuntimeError, match="original HTML weather layout"):
        plugin.generate_image(_settings(), FakeDeviceConfig())


def test_weather_propagates_browser_resource_deferral_without_wrapping(monkeypatch):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)
    plugin.resolve_theme = lambda *_a, **_k: {
        "requested_mode": "auto",
        "mode": "day",
        "source": "weather",
        "reason": "sunrise/sunset",
        "palette": {},
        "css": {},
    }
    deferred = ResourcePressureDeferred(
        reason="browser_resource_pressure",
        phase="in_flight",
        available_mb=60,
        swap_percent=80,
    )

    def render(*_args, **_kwargs):
        raise deferred

    plugin.render_image = render

    with pytest.raises(ResourcePressureDeferred) as caught:
        plugin.generate_image(_settings(), FakeDeviceConfig())

    assert caught.value is deferred
    assert isinstance(caught.value, TaskCancelled)
    assert caught.value.reason == "browser_resource_pressure"
    assert caught.value.phase == "in_flight"


def test_weather_keeps_original_html_renderer_on_constrained_runtime(monkeypatch):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)
    monkeypatch.setenv("INKYPI_NATIVE_RENDER_FIRST", "1")
    monkeypatch.setenv("INKYPI_WEATHER_PIL_FIRST", "1")
    plugin.resolve_theme = lambda *_a, **_k: {
        "requested_mode": "auto",
        "mode": "day",
        "source": "weather",
        "reason": "sunrise/sunset",
        "palette": {},
        "css": {},
    }
    calls = []
    plugin.render_image = lambda *_a, **_k: calls.append("html") or Image.new(
        "RGB", (64, 32), "white"
    )

    image = plugin.generate_image(_settings(), FakeDeviceConfig())

    assert calls == ["html"]
    assert image.size == (64, 32)
    assert read_source_provenance(image) is SourceProvenance.LIVE


def test_weather_retries_only_the_local_html_render_after_a_transient_timeout(
    monkeypatch,
):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)
    plugin.resolve_theme = lambda *_a, **_k: {
        "requested_mode": "auto",
        "mode": "day",
        "source": "weather",
        "reason": "sunrise/sunset",
        "palette": {},
        "css": {},
    }

    fetches = {"weather": 0, "air": 0, "location": 0}
    original_weather = plugin.get_weather_data
    original_air = plugin.get_air_quality
    original_location = plugin.get_location

    def weather(*args, **kwargs):
        fetches["weather"] += 1
        return original_weather(*args, **kwargs)

    def air(*args, **kwargs):
        fetches["air"] += 1
        return original_air(*args, **kwargs)

    def location(*args, **kwargs):
        fetches["location"] += 1
        return original_location(*args, **kwargs)

    plugin.get_weather_data = weather
    plugin.get_air_quality = air
    plugin.get_location = location
    renders = []

    def render(*_args, **kwargs):
        renders.append(kwargs)
        return Image.new("RGB", (64, 32), "white")

    plugin.render_image = render

    image = plugin.generate_image(
        _settings(titleSelection="location"),
        FakeDeviceConfig(),
    )

    assert image.size == (64, 32)
    assert renders == [
        {
            "retry_once": True,
            "abort_on_hard_pressure": True,
        }
    ]
    assert fetches == {"weather": 1, "air": 1, "location": 1}
    assert read_source_provenance(image) is SourceProvenance.LIVE


def test_weather_html_failure_ignores_legacy_internal_screenshot_cache(
    monkeypatch,
    tmp_path,
):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)
    plugin.resolve_theme = lambda *_a, **_k: {
        "requested_mode": "auto",
        "mode": "day",
        "source": "weather",
        "reason": "sunrise/sunset",
        "palette": {},
        "css": {},
    }
    legacy_cache = tmp_path / "original-html-64x32-day.png"
    Image.new("RGB", (64, 32), (17, 34, 51)).save(legacy_cache)
    plugin.render_image = lambda *_a, **_k: None

    with pytest.raises(RuntimeError, match="original HTML weather layout"):
        plugin.generate_image(_settings(), FakeDeviceConfig())

    assert legacy_cache.is_file()


def test_weather_success_does_not_write_an_internal_screenshot_cache(
    monkeypatch,
    tmp_path,
):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)
    plugin.resolve_theme = lambda *_a, **_k: {
        "requested_mode": "auto",
        "mode": "day",
        "source": "weather",
        "reason": "sunrise/sunset",
        "palette": {},
        "css": {},
    }
    plugin.render_image = lambda *_a, **_k: Image.new("RGB", (64, 32), "white")

    plugin.generate_image(_settings(), FakeDeviceConfig())

    assert list(tmp_path.glob("original-html-*.png")) == []


def test_weather_context_write_failure_aborts_before_render(monkeypatch):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: False)
    plugin.resolve_theme = lambda *_a, **_k: pytest.fail("resolved after failed write")
    plugin.render_image = lambda *_a, **_k: pytest.fail("rendered after failed write")

    with pytest.raises(RuntimeError, match="context"):
        plugin.generate_image(_settings(), FakeDeviceConfig())


@pytest.mark.parametrize("current_sun", [True, False], ids=["current", "daily-fallback"])
def test_openweather_astronomy_and_visible_metrics_are_identical(
    monkeypatch,
    current_sun,
):
    plugin = _plugin()
    _install_openweather(
        plugin,
        _openweather_payload(current_sun=current_sun, daily_sun=True),
    )
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    rendered = _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module,
        "write_context",
        lambda _plugin_id, payload, **_kwargs: published.update(payload) or True,
    )

    plugin.generate_image(_settings(), FakeDeviceConfig())

    astronomy = published["astronomy"]
    assert astronomy == rendered["astronomy"]
    assert astronomy == {
        "source": "weather",
        "date": "2026-07-12",
        "timezone": "America/Los_Angeles",
        "sunrise": "2026-07-12T05:56:00-07:00",
        "sunset": "2026-07-12T20:31:00-07:00",
    }
    assert _sun_points(rendered) == {
        "Sunrise": ("05:56", ""),
        "Sunset": ("20:31", ""),
    }


@pytest.mark.parametrize("provider", ["OpenWeatherMap", "OpenMeteo"])
def test_the_shared_context_names_the_coming_days_sunrise_and_sunset(monkeypatch, provider):
    from plugins.weather.isolated_refresh import _context_handoff

    plugin = _plugin()
    if provider == "OpenMeteo":
        payload = _openmeteo_payload()
        payload["daily"]["sunrise"] += [f"2026-07-{day}T04:36" for day in range(13, 19)]
        payload["daily"]["sunset"] += [f"2026-07-{day}T18:57" for day in range(13, 19)]
        _install_openmeteo(plugin, payload)
        noon, expected = datetime(2026, 7, 12, 3, 0, tzinfo=timezone.utc), "2026-07-13T04:36:00+09:00"
    else:
        payload = _openweather_payload()
        first = payload["daily"][0]
        # A polar day in between has neither.
        payload["daily"] += [
            {**first, **{key: first[key] + 86400 * offset for key in ("dt", "sunrise", "sunset")}}
            if offset != 2 else {key: value for key, value in first.items() if key not in ("sunrise", "sunset")}
            for offset in range(1, 7)]
        _install_openweather(plugin, payload)
        noon, expected = datetime(2026, 7, 12, 19, 0, tzinfo=timezone.utc), "2026-07-13T05:56:00-07:00"
    _fixed_now(plugin, noon)
    _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module, "write_context", lambda _plugin_id, context, **_kwargs: published.update(context) or True)

    plugin.generate_image(_settings(provider), FakeDeviceConfig())

    days = published["astronomy_next"]
    assert days[0]["sunrise"] == expected and days[0]["date"] == "2026-07-13"
    assert len(days) == (3 if provider == "OpenMeteo" else 2)
    # The isolated worker's hand-off lets them through.
    assert _context_handoff(published) == published


def test_openweather_stale_cache_keeps_original_age_and_omits_astronomy(
    monkeypatch,
    tmp_path,
):
    plugin = _plugin()
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    url = "https://example.test/weather"
    path = plugin._cache_path_for_url(str(tmp_path), "onecall", url)
    original_fetched_at = "2026-07-10T12:00:00+00:00"
    payload = _openweather_payload()
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(
            {
                "fetched_at": original_fetched_at,
                "stale": False,
                "data": payload,
            },
            handle,
        )
    monkeypatch.setattr(
        weather_module,
        "get_http_session",
        lambda: SimpleNamespace(
            get=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                requests.ConnectionError("offline")
            )
        ),
    )

    assert plugin._request_openweather_json(url, "onecall", 0) == payload
    saved = json.loads(open(path, encoding="utf-8").read())
    assert saved["fetched_at"] == original_fetched_at
    assert saved["stale"] is True
    assert plugin._openweather_request_metadata["onecall"] == {
        "fetched_at": original_fetched_at,
        "stale": True,
    }

    def stale_weather(*_args):
        plugin._openweather_request_metadata["onecall"] = {
            "fetched_at": original_fetched_at,
            "stale": True,
        }
        return payload

    plugin.get_weather_data = stale_weather
    plugin.get_air_quality = lambda *_args: _air_quality_openweather()
    plugin.parse_forecast = lambda *_args: []
    plugin.parse_hourly = lambda *_args: []
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    rendered = _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module,
        "write_context",
        lambda _plugin_id, context, **_kwargs: published.update(context) or True,
    )

    image = plugin.generate_image(_settings(), FakeDeviceConfig())

    assert published == {}
    assert "astronomy" not in published
    assert _sun_points(rendered) == {}
    assert rendered["theme"]["source"] == "fallback"
    assert read_source_provenance(image) is SourceProvenance.STALE_CACHE
    assert image.info["inkypi_skip_cache"] is True

    # With the day's sun times in the shared context the page has the theme of every other page.
    from plugins.context_cache import write_context

    monkeypatch.setenv("INKYPI_CONTEXT_CACHE_DIR", str(tmp_path / "context"))
    write_context("weather", {"astronomy": {
        "source": "weather", "date": "2026-07-12", "timezone": "America/Los_Angeles",
        "sunrise": "2026-07-12T12:30:00-07:00", "sunset": "2026-07-12T20:30:00-07:00"}},
        generated_at="2026-07-12T01:00:00-07:00", ttl_seconds=7200)
    plugin.generate_image(_settings(), FakeDeviceConfig())
    assert (rendered["theme"]["source"], rendered["theme"]["mode"]) == ("weather", "night")
    assert _sun_points(rendered) == {}


def test_openmeteo_location_mode_uses_response_iana_timezone(monkeypatch):
    plugin = _plugin()
    payload = _openmeteo_payload(timezone_name="Asia/Tokyo")
    requested = []
    plugin.get_open_meteo_data = (
        lambda *_args, **kwargs: requested.append(("forecast", kwargs)) or payload
    )
    plugin.get_open_meteo_air_quality = (
        lambda *_args, **kwargs: requested.append(("air", kwargs))
        or _air_quality_openmeteo()
    )
    plugin.parse_open_meteo_forecast = lambda *_args: []
    plugin.parse_open_meteo_hourly = lambda *_args: []
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=9))),
    )
    rendered = _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module,
        "write_context",
        lambda _plugin_id, context, **_kwargs: published.update(context) or True,
    )

    plugin.generate_image(
        _settings("OpenMeteo", weatherTimeZone="locationTimeZone"),
        FakeDeviceConfig({"timezone": "America/Los_Angeles"}),
    )

    assert requested == [
        ("forecast", {"timezone_name": "auto"}),
        ("air", {"timezone_name": "auto"}),
    ]
    assert published["astronomy"]["timezone"] == "Asia/Tokyo"
    assert published["astronomy"] == rendered["astronomy"]
    assert published["astronomy"]["sunrise"].endswith("+09:00")


def test_openmeteo_configured_mode_requests_and_uses_device_iana_timezone(
    monkeypatch,
):
    plugin = _plugin()
    payload = _openmeteo_payload(
        timezone_name="America/New_York",
        sunrise="2026-07-12T05:36",
        sunset="2026-07-12T20:27",
    )
    requested = []
    plugin.get_open_meteo_data = (
        lambda *_args, **kwargs: requested.append(("forecast", kwargs)) or payload
    )
    plugin.get_open_meteo_air_quality = (
        lambda *_args, **kwargs: requested.append(("air", kwargs))
        or _air_quality_openmeteo()
    )
    plugin.parse_open_meteo_forecast = lambda *_args: []
    plugin.parse_open_meteo_hourly = lambda *_args: []
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-4))),
    )
    rendered = _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module,
        "write_context",
        lambda _plugin_id, context, **_kwargs: published.update(context) or True,
    )

    plugin.generate_image(
        _settings("OpenMeteo", weatherTimeZone="configuredTimeZone"),
        FakeDeviceConfig({"timezone": "America/New_York"}),
    )

    assert requested == [
        ("forecast", {"timezone_name": "America/New_York"}),
        ("air", {"timezone_name": "America/New_York"}),
    ]
    assert published["astronomy"] == rendered["astronomy"]
    assert published["astronomy"]["timezone"] == "America/New_York"
    assert published["astronomy"]["sunrise"].endswith("-04:00")
    assert _sun_points(rendered)["Sunrise"] == ("05:36", "")


def test_openmeteo_naive_times_are_localized_not_assumed_system_timezone():
    plugin = _plugin()
    astronomy = plugin.parse_open_meteo_astronomy(
        {
            "sunrise": ["2026-11-01T06:25"],
            "sunset": ["2026-11-01T16:52"],
        },
        pytz.timezone("America/New_York"),
    )

    assert astronomy["sunrise"] == "2026-11-01T06:25:00-05:00"
    assert astronomy["sunset"] == "2026-11-01T16:52:00-05:00"


def test_polar_weather_omits_both_sun_metrics_and_uses_fallback_theme(
    monkeypatch,
):
    plugin = _plugin()
    payload = _openmeteo_payload(
        timezone_name="Arctic/Longyearbyen",
        sunrise=None,
        sunset=None,
    )
    _install_openmeteo(plugin, payload)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=2))),
    )
    rendered = _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module,
        "write_context",
        lambda _plugin_id, context, **_kwargs: published.update(context) or True,
    )

    image = plugin.generate_image(
        _settings("OpenMeteo"),
        FakeDeviceConfig({"timezone": "Europe/Oslo"}),
    )

    assert "astronomy" not in published
    assert _sun_points(rendered) == {}
    assert rendered["theme"]["source"] == "fallback"
    assert rendered["theme"]["sunrise"] is None
    assert rendered["theme"]["sunset"] is None
    assert image.info[EFFECTIVE_THEME_CONTEXT_INFO_KEY]["source"] == "fallback"


def test_openweather_malformed_current_sun_keeps_weather_refresh_healthy(
    monkeypatch,
):
    plugin = _plugin()
    payload = _openweather_payload()
    payload["current"]["sunrise"] = "not-an-epoch"
    plugin.get_weather_data = lambda *_args: payload
    plugin.get_air_quality = lambda *_args: _air_quality_openweather()
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    rendered = _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module,
        "write_context",
        lambda _plugin_id, context, **_kwargs: published.update(context) or True,
    )

    image = plugin.generate_image(_settings(), FakeDeviceConfig())

    assert "current 25°C" in published["summary"]
    assert "astronomy" not in published
    assert _sun_points(rendered) == {}
    assert {fact["label"] for fact in published["facts"]}.isdisjoint(
        {"Sunrise", "Sunset"}
    )
    assert rendered["theme"]["source"] == "fallback"
    assert image.info[EFFECTIVE_THEME_CONTEXT_INFO_KEY]["source"] == "fallback"


def test_openmeteo_malformed_daily_sun_keeps_weather_refresh_healthy(
    monkeypatch,
):
    plugin = _plugin()
    payload = _openmeteo_payload(sunrise="not-a-local-time")
    plugin.get_open_meteo_data = lambda *_args, **_kwargs: payload
    plugin.get_open_meteo_air_quality = (
        lambda *_args, **_kwargs: _air_quality_openmeteo()
    )
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=9))),
    )
    rendered = _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module,
        "write_context",
        lambda _plugin_id, context, **_kwargs: published.update(context) or True,
    )

    image = plugin.generate_image(
        _settings("OpenMeteo"),
        FakeDeviceConfig({"timezone": "Asia/Tokyo"}),
    )

    assert "current 27°C" in published["summary"]
    assert "astronomy" not in published
    assert _sun_points(rendered) == {}
    assert {fact["label"] for fact in published["facts"]}.isdisjoint(
        {"Sunrise", "Sunset"}
    )
    assert rendered["theme"]["source"] == "fallback"
    assert image.info[EFFECTIVE_THEME_CONTEXT_INFO_KEY]["source"] == "fallback"


def test_openweather_polar_payload_keeps_hourly_and_weather_refresh_healthy(
    monkeypatch,
):
    plugin = _plugin()
    payload = _openweather_payload(current_sun=False, daily_sun=False)
    payload["hourly"] = [
        {
            "dt": payload["current"]["dt"],
            "temp": 25,
            "pop": 0,
            "weather": [{"icon": "01d"}],
        }
    ]
    plugin.get_weather_data = lambda *_args: payload
    plugin.get_air_quality = lambda *_args: _air_quality_openweather()
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    rendered = _capture_render(plugin)
    published = {}
    monkeypatch.setattr(
        weather_module,
        "write_context",
        lambda _plugin_id, context, **_kwargs: published.update(context) or True,
    )

    image = plugin.generate_image(_settings(), FakeDeviceConfig())

    assert "current 25°C" in published["summary"]
    assert "astronomy" not in published
    assert _sun_points(rendered) == {}
    assert rendered["hourly_forecast"][0]["icon"].endswith("01n.png")
    assert rendered["theme"]["source"] == "fallback"
    assert image.info[EFFECTIVE_THEME_CONTEXT_INFO_KEY]["source"] == "fallback"


def test_weather_render_replaces_queued_pin_with_fresh_effective_context(
    monkeypatch,
):
    plugin = _plugin()
    _install_openweather(plugin)
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 21, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)
    observed = {}

    def render(dimensions, _html_file, _css_file, template_params, **_kwargs):
        observed["template"] = template_params["theme"]
        observed["nested"] = theme_utils.get_theme_context(FakeDeviceConfig())
        return Image.new("RGB", dimensions, "black")

    plugin.render_image = render
    queued_day = {
        "requested_mode": "auto",
        "mode": "day",
        "source": "fallback",
        "reason": "queued before fresh weather",
        "palette": {},
        "css": {},
    }

    image = plugin.render_themed_image(
        _settings(),
        FakeDeviceConfig(),
        resolved_theme_context=queued_day,
    )

    assert observed["template"]["mode"] == "night"
    assert observed["nested"]["mode"] == "night"
    assert image.info["inkypi_theme_mode"] == "night"
    assert theme_utils.get_theme_context(
        FakeDeviceConfig({"theme_mode": "day"})
    )["mode"] == "day"
    assert theme_utils.get_theme_context(
        FakeDeviceConfig({"theme_mode": "night"})
    )["mode"] == "night"


def test_weather_success_fetches_each_endpoint_once(monkeypatch):
    plugin = _plugin()
    payload = _openweather_payload()
    calls = {"weather": 0, "air": 0, "location": 0}

    def weather(*_args):
        calls["weather"] += 1
        return payload

    def air(*_args):
        calls["air"] += 1
        return _air_quality_openweather()

    def location(*_args):
        calls["location"] += 1
        return "Fremont, California"

    plugin.get_weather_data = weather
    plugin.get_air_quality = air
    plugin.get_location = location
    plugin.parse_forecast = lambda *_args: []
    plugin.parse_hourly = lambda *_args: []
    _fixed_now(
        plugin,
        datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))),
    )
    _capture_render(plugin)
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)

    plugin.generate_image(
        _settings(titleSelection="location"),
        FakeDeviceConfig(),
    )

    assert calls == {"weather": 1, "air": 1, "location": 1}


def test_force_refresh_aliases_bypass_fresh_openweather_source_cache(
    monkeypatch,
    tmp_path,
):
    plugin = _plugin()
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    settings = _settings(titleSelection="location")
    api_key = "test-key"
    lat = float(settings["latitude"])
    long = float(settings["longitude"])
    urls = {
        "onecall": weather_module.WEATHER_URL.format(
            lat=lat,
            long=long,
            units=settings["units"],
            api_key=api_key,
        ),
        "air_quality": weather_module.AIR_QUALITY_URL.format(
            lat=lat,
            long=long,
            api_key=api_key,
        ),
        "geocoding": weather_module.GEOCODING_URL.format(
            lat=lat,
            long=long,
            api_key=api_key,
        ),
    }
    payloads = {
        "onecall": _openweather_payload(),
        "air_quality": _air_quality_openweather(),
        "geocoding": [{"name": "Fremont", "state": "California"}],
    }
    fetched_at = datetime.now(timezone.utc).isoformat()
    for namespace, url in urls.items():
        plugin._write_json_file(
            plugin._cache_path_for_url(str(tmp_path), namespace, url),
            {"fetched_at": fetched_at, "stale": False, "data": payloads[namespace]},
        )

    calls = []

    class Response:
        status_code = 200

        def __init__(self, data):
            self._data = data

        def json(self):
            return self._data

    def get(url):
        namespace = next(name for name, candidate in urls.items() if candidate == url)
        calls.append(namespace)
        return Response(payloads[namespace])

    monkeypatch.setattr(
        weather_module,
        "get_http_session",
        lambda: SimpleNamespace(get=get),
    )
    plugin.parse_forecast = lambda *_args: []
    plugin.parse_hourly = lambda *_args: []
    _capture_render(plugin)
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)

    for force_key in ("forceRefresh", "force_refresh"):
        image = plugin.generate_image(
            {**settings, force_key: "true"},
            FakeDeviceConfig(),
        )
        assert read_source_provenance(image) is SourceProvenance.LIVE

    assert sorted(calls) == sorted(["onecall", "air_quality", "geocoding"] * 2)

    # Display-triggered refresh fetches changing facts while reusing the place
    # name. It still reports LIVE even when that stable metadata was cached.
    calls.clear()
    image = plugin.generate_image(
        {**settings, "forceRefresh": True, "_inkypiFreshDisplay": True}, FakeDeviceConfig(),
    )
    assert calls == ["onecall", "air_quality"]
    assert read_source_provenance(image) is SourceProvenance.LIVE


def test_force_refresh_bypasses_openweather_daily_safety_limit(
    monkeypatch,
    tmp_path,
):
    plugin = _plugin()
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    payload = _openweather_payload()
    url = "https://example.test/onecall"
    cache_path = plugin._cache_path_for_url(str(tmp_path), "onecall", url)
    plugin._write_json_file(
        cache_path,
        {
            "fetched_at": "2026-07-10T12:00:00+00:00",
            "stale": False,
            "data": payload,
        },
    )
    plugin._write_json_file(
        str(tmp_path / "onecall_usage.json"),
        {
            "date": datetime.now(timezone.utc).date().isoformat(),
            "onecall_requests": 1,
        },
    )
    calls = []

    class Response:
        status_code = 200

        def json(self):
            return payload

    monkeypatch.setattr(
        weather_module,
        "get_http_session",
        lambda: SimpleNamespace(get=lambda *_a, **_k: calls.append(True) or Response()),
    )
    plugin._openweather_force_refresh = True

    assert plugin._request_openweather_json(
        url,
        "onecall",
        min_seconds=3600,
        daily_limit=1,
    ) == payload
    assert calls == [True]
    assert plugin._openweather_request_metadata["onecall"]["stale"] is False
    assert plugin._read_json_file(str(tmp_path / "onecall_usage.json"), {})[
        "onecall_requests"
    ] == 2

    # Automatic display never overrides the quota as an administrator would.
    calls.clear()
    plugin._openweather_force_refresh = False
    plugin._openweather_display_refresh = True
    plugin._request_openweather_json(url, "onecall", 3600, daily_limit=1)
    assert calls == []
    assert plugin._openweather_request_metadata["onecall"]["stale"] is True


def test_openweather_stale_auxiliary_cache_marks_whole_render_stale(monkeypatch):
    plugin = _plugin()
    payload = _openweather_payload()

    def weather(*_args):
        plugin._openweather_request_metadata["onecall"] = {
            "fetched_at": "2026-07-13T12:00:00+00:00",
            "stale": False,
        }
        return payload

    def stale_air(*_args):
        plugin._openweather_request_metadata["air_quality"] = {
            "fetched_at": "2026-07-10T12:00:00+00:00",
            "stale": True,
        }
        return _air_quality_openweather()

    plugin.get_weather_data = weather
    plugin.get_air_quality = stale_air
    plugin.parse_forecast = lambda *_args: []
    plugin.parse_hourly = lambda *_args: []
    _capture_render(plugin)
    monkeypatch.setattr(weather_module, "write_context", lambda *_a, **_k: True)

    image = plugin.generate_image(_settings(), FakeDeviceConfig())

    assert read_source_provenance(image) is SourceProvenance.STALE_CACHE
    assert image.info["inkypi_skip_cache"] is True


def test_a_cancelled_weather_fetch_is_not_reported_as_a_provider_failure():
    plugin = _plugin()

    def cancelled(*_args):
        raise TaskCancelled("stop")

    plugin.get_weather_data = cancelled
    with pytest.raises(TaskCancelled):
        plugin.generate_image(_settings(), FakeDeviceConfig())


def test_openweather_without_visibility_shows_it_as_unknown():
    plugin = _plugin()
    _fixed_now(plugin, datetime(2026, 7, 12, 12, 0, tzinfo=timezone(timedelta(hours=-7))))
    current = {"wind_speed": 2, "wind_deg": 90, "humidity": 50, "pressure": 1015, "uvi": 1}

    def visibility(units, **extra):
        points = plugin.parse_data_points({"current": {**current, **extra}}, {}, pytz.timezone("America/Los_Angeles"),
                                          units, "24h")
        return next(point for point in points if point["label"] == "Visibility")["measurement"]

    assert visibility("metric") == visibility("imperial") == visibility("metric", visibility=None) == "N/A"
    assert visibility("metric", visibility=4200) == "4.2"
    assert visibility("imperial", visibility=16090) == "≥10.0"


@pytest.mark.parametrize("namespace,invalid", [
    ("onecall", {}),
    ("onecall", {**_openweather_payload(), "current": {"dt": "yesterday"}}),
    ("onecall", {**_openweather_payload(), "current": {**_openweather_payload()["current"], "temp": float("nan")}}),
    ("onecall", {**_openweather_payload(), "daily": [{"temp": 10}]}),
    ("onecall", {**_openweather_payload(), "hourly": [None]}),
    ("onecall", {**_openweather_payload(), "timezone": "Not/AZone"}),
    ("air_quality", {"list": []}),
    ("air_quality", {"list": [7]}),
    ("geocoding", []),
    ("geocoding", [{}]),
])
def test_bad_success_response_keeps_the_last_usable_openweather_reading(monkeypatch, tmp_path, namespace, invalid):
    plugin = _plugin()
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    url = "https://example.test/data"
    path = plugin._cache_path_for_url(str(tmp_path), namespace, url)
    original = {"onecall": _openweather_payload(current_sun=False, daily_sun=False),
                "air_quality": _air_quality_openweather(), "geocoding": [{"name": "Example", "country": "US"}]}[namespace]
    stamp = "2026-07-10T12:00:00+00:00"
    plugin._write_json_file(path, {"fetched_at": stamp, "stale": False, "data": original})
    responses = iter([invalid, original])
    monkeypatch.setattr(weather_module, "get_http_session", lambda: SimpleNamespace(
        get=lambda *_: SimpleNamespace(status_code=200, json=lambda: next(responses))))
    assert plugin._request_openweather_json(url, namespace, 0) == original
    assert plugin._read_json_file(path, {}) == {"fetched_at": stamp, "stale": True, "data": original}
    assert plugin._openweather_request_metadata[namespace] == {"fetched_at": stamp, "stale": True}
    assert plugin._request_openweather_json(url, namespace, 3600) == original
    assert plugin._read_json_file(path, {})["stale"] is False


def test_bad_cached_openweather_record_cannot_be_used_as_fresh_or_stale(monkeypatch, tmp_path):
    plugin = _plugin()
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    url = "https://example.test/forecast"
    path = plugin._cache_path_for_url(str(tmp_path), "onecall", url)
    plugin._write_json_file(path, {"fetched_at": datetime.now(timezone.utc).isoformat(), "data": {}})
    responses = iter([{}, _openweather_payload()])
    monkeypatch.setattr(weather_module, "get_http_session", lambda: SimpleNamespace(
        get=lambda *_: SimpleNamespace(status_code=200, json=lambda: next(responses))))
    with pytest.raises(RuntimeError, match="onecall"):
        plugin._request_openweather_json(url, "onecall", 3600)
    assert plugin._request_openweather_json(url, "onecall", 3600) == _openweather_payload()


def test_a_stale_openweather_entry_is_not_rewritten_at_each_failed_refresh(monkeypatch, tmp_path):
    plugin = _plugin()
    monkeypatch.setenv("OPENWEATHER_CACHE_DIR", str(tmp_path))
    url = "https://example.test/weather"
    path = plugin._cache_path_for_url(str(tmp_path), "onecall", url)
    payload = _openweather_payload()
    plugin._write_json_file(path, {"fetched_at": "2026-07-10T12:00:00+00:00", "stale": False, "data": payload})
    monkeypatch.setattr(
        weather_module,
        "get_http_session",
        lambda: SimpleNamespace(get=lambda *_a, **_k: (_ for _ in ()).throw(requests.ConnectionError("offline"))),
    )
    writes = []
    write = plugin._write_json_file
    plugin._write_json_file = lambda target, data: writes.append(target) or write(target, data)

    for _attempt in range(3):
        assert plugin._request_openweather_json(url, "onecall", 0) == payload
        assert plugin._openweather_request_metadata["onecall"]["stale"] is True

    # The first failure marks the entry stale on disk; the later ones find it so.
    assert writes == [path]
    assert json.loads(Path(path).read_text(encoding="utf-8"))["stale"] is True
