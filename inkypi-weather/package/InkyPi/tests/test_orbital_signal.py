import hashlib
import inspect
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import requests
from PIL import Image, ImageChops, ImageDraw


try:
    import psutil  # noqa: F401
except ModuleNotFoundError:
    sys.modules.setdefault(
        "psutil",
        SimpleNamespace(
            virtual_memory=lambda: SimpleNamespace(total=2 * 1024**3),
            swap_memory=lambda: SimpleNamespace(percent=0.0),
        ),
    )
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.presentation import PresentationMode  # noqa: E402
from plugins.base_plugin.render_provenance import (  # noqa: E402
    SourceProvenance,
    read_source_provenance,
)
import plugins.orbital_signal.launch_photo as launch_photo_module  # noqa: E402
from plugins.orbital_signal import sources  # noqa: E402
from utils.http_client import HttpClientError, HttpStatusError, ResponseTooLarge  # noqa: E402
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded  # noqa: E402
from plugins.orbital_signal.orbital_signal import (  # noqa: E402
    ART_FADE,
    ART_H,
    ART_TOP,
    DAY_PALETTE,
    DEFAULT_FONT,
    FACTS_TOP,
    LAUNCH_SPLIT_X,
    LEADER_Y,
    MISSION_MARKS,
    NIGHT_PALETTE,
    PERCENT_Y,
    PHOTO_BOX,
    PHOTO_FADE,
    PLUGIN_ID,
    QUESTION_TOP,
    ROCKET_MARKS,
    TAG_TOP,
    OrbitalSignal,
    _name_mark,
)
from plugins.orbital_signal.launch_photo import (  # noqa: E402
    load_or_acquire_photo,
    photo_cache_key,
    photo_candidates,
)
from plugins.orbital_signal.sources import (  # noqa: E402
    LAUNCHES_URL,
    MARKETS_URL,
    fetch_launches,
    fetch_market_events,
    heat_score,
    normalize_launches,
    normalize_market_events,
)


NOW = datetime(2026, 7, 17, 21, 20, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_launch_library_garnish(monkeypatch):
    """Launch Library allows 15 anonymous requests an hour: no test reaches it for the events or
    the latest results unless it hands in its own fetcher."""
    monkeypatch.setattr("plugins.orbital_signal.orbital_signal.fetch_space_events", lambda now=None: [])
    monkeypatch.setattr("plugins.orbital_signal.orbital_signal.fetch_previous_launches", lambda now=None: [])


class FakeDeviceConfig:
    def __init__(self, resolution=(800, 480), timezone_name="America/Los_Angeles"):
        self.resolution = resolution
        self.timezone_name = timezone_name

    def get_resolution(self):
        return self.resolution

    def get_config(self, key=None, default=None):
        values = {
            "timezone": self.timezone_name,
            "orientation": "horizontal",
            "theme_mode": "day",
        }
        return values if key is None else values.get(key, default)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class RecordingSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.payload)

    def request(self, method, url, **kwargs):
        assert method == "GET" and kwargs["stream"] is True
        self.calls.append((url, kwargs))
        return MarketResponse(url, self.payload)


class MemoryPhotoNamespace:
    def __init__(self):
        self.values = {}
        self.get_calls = []
        self.path_calls = []
        self.put_calls = []
        self.files = tempfile.TemporaryDirectory()

    def get_bytes(self, key, *, suffix=""):
        self.get_calls.append((key, suffix))
        return self.values.get((key, suffix))

    def get_path(self, key, *, suffix=""):
        self.path_calls.append((key, suffix))
        if (key, suffix) not in self.values:
            return None
        path = Path(self.files.name) / f"{key}{suffix}"
        path.write_bytes(self.values[(key, suffix)])
        return path

    def put_bytes(self, key, data, *, suffix=""):
        self.put_calls.append((key, suffix))
        self.values[(key, suffix)] = bytes(data)
        return Path(f"{key}{suffix}")


class FakeApprovedTarget:
    def __init__(self, url):
        self.normalized_url = url


class PermissivePhotoPolicy:
    def resolve_and_validate(self, url):
        return FakeApprovedTarget(url)


class StreamingPhotoResponse:
    def __init__(self, url, payload=b"", *, status=200, headers=None):
        self.url = url
        self.payload = payload
        self.status_code = status
        self.headers = dict(headers or {})
        self.closed = False

    def raise_for_status(self):
        if not 200 <= self.status_code < 300:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size):
        for offset in range(0, len(self.payload), chunk_size):
            yield self.payload[offset : offset + chunk_size]

    def close(self):
        self.closed = True


class StreamingPhotoSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)


def _png_bytes(color=(30, 120, 220), size=(64, 128)):
    output = BytesIO()
    Image.new("RGB", size, color).save(output, format="PNG")
    return output.getvalue()


class RecordingDraw:
    def __init__(self, size=(800, 480)):
        self.image = Image.new("RGB", size, "white")
        self.delegate = ImageDraw.Draw(self.image)
        self.text_calls = []
        self.ellipse_calls = []

    def text(self, xy, text, font=None, fill=None, **kwargs):
        # A text's halo (stroke_fill) colours its outline; only its width changes the box.
        bbox = self.delegate.textbbox(xy, text, font=font,
                                      **{key: value for key, value in kwargs.items() if key != "stroke_fill"})
        self.text_calls.append({"xy": xy, "text": text, "bbox": bbox, "fill": fill})
        return self.delegate.text(xy, text, font=font, fill=fill, **kwargs)

    def ellipse(self, xy, **kwargs):
        self.ellipse_calls.append(tuple(xy))
        return self.delegate.ellipse(xy, **kwargs)

    def __getattr__(self, name):
        return getattr(self.delegate, name)


def launch_payload():
    return {
        "results": [
            {
                "id": "vikram-demo",
                "name": "Vikram-I | Demo Flight",
                "net": "2026-07-18T06:00:00Z",
                "status": {"abbrev": "Go", "name": "Go for Launch"},
                "launch_service_provider": {"name": "Skyroot Aerospace"},
                "rocket": {"configuration": {"full_name": "Vikram-I"}},
                "mission": {
                    "name": "Demo Flight",
                    "orbit": {"abbrev": "LEO"},
                },
                "pad": {
                    "name": "First Launch Pad",
                    "location": {"name": "Satish Dhawan Space Centre, India"},
                },
                "webcast_live": False,
            },
            {
                "id": "falcon-starlink",
                "name": "Falcon 9 Block 5 | Starlink Group 17-39",
                "net": "2026-07-20T14:00:00Z",
                "status": {"abbrev": "Go"},
                "launch_service_provider": {"name": "SpaceX"},
                "rocket": {"configuration": {"full_name": "Falcon 9 Block 5"}},
                "mission": {"name": "Starlink Group 17-39", "orbit": {"abbrev": "LEO"}},
                "pad": {"name": "SLC-4E", "location": {"name": "Vandenberg SFB, USA"}},
            },
            {"id": "bad-no-time", "name": "Missing NET"},
        ]
    }


def market_payload():
    return [
        {
            "id": "world-cup",
            "title": "World Cup Winner",
            "endDate": "2026-07-20T00:00:00Z",
            "volume24hr": 4_610_850,
            "liquidity": 18_218_089,
            "tags": [{"label": "Sports"}, {"label": "Soccer"}],
            "markets": [
                {
                    "question": "Will Argentina win the 2026 FIFA World Cup?",
                    "groupItemTitle": "Argentina",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.4045", "0.5955"]',
                    "oneDayPriceChange": -0.006,
                    "active": True,
                    "closed": False,
                },
                {
                    "question": "Will Spain win the 2026 FIFA World Cup?",
                    "groupItemTitle": "Spain",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.5915", "0.4085"]',
                    "oneDayPriceChange": 0.008,
                    "active": True,
                    "closed": False,
                },
            ],
        },
        {
            "id": "france-england",
            "title": "France vs. England: Team to Win",
            "endDate": "2026-07-18T21:00:00Z",
            "volume24hr": 1_191_752,
            "liquidity": 2_052_124,
            "tags": [{"label": "Sports"}],
            "markets": [
                {
                    "question": "France vs. England: Team to Win",
                    "outcomes": '["France", "England"]',
                    "outcomePrices": '["0.665", "0.335"]',
                    "oneDayPriceChange": 0.03,
                    "active": True,
                    "closed": False,
                }
            ],
        },
        {
            "id": "expired",
            "title": "Already resolved",
            "endDate": "2026-07-10T00:00:00Z",
            "volume24hr": 99_000_000,
            "markets": [
                {
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.99", "0.01"]',
                }
            ],
        },
    ]


def test_manifest_and_settings_match_static_data_plugin_contract():
    plugin_dir = Path(__file__).resolve().parents[1] / "src" / "plugins" / PLUGIN_ID
    info = json.loads((plugin_dir / "plugin-info.json").read_text(encoding="utf-8"))
    settings = (plugin_dir / "settings.html").read_text(encoding="utf-8")

    assert info["id"] == "orbital_signal"
    assert info["class"] == "OrbitalSignal"
    assert info["display_name"] == "Orbital Signal"
    assert info["capabilities"]["supports_live_refresh"] is False
    assert info["capabilities"]["supports_presentation_refresh"] is False
    assert info["capabilities"]["supports_day_night_theme"] is True
    assert info["refresh_on_display"] is True
    assert 'name="refreshOnDisplay"' in settings
    assert 'value="true"' in settings
    assert 'name="refreshMinutes"' in settings
    assert 'value="60"' in settings
    assert 'name="forceRefresh"' in settings
    assert 'name="fontFamily"' in settings
    assert DEFAULT_FONT == "Microsoft YaHei"


def test_normalize_launches_keeps_displayable_global_fields_and_order():
    rows = normalize_launches(launch_payload(), now=NOW, limit=4)

    assert [row["id"] for row in rows] == ["vikram-demo", "falcon-starlink"]
    assert rows[0] == {
        "id": "vikram-demo",
        "name": "Vikram-I | Demo Flight",
        "net": "2026-07-18T06:00:00+00:00",
        "precision": "",
        "status": "GO",
        "provider": "Skyroot Aerospace",
        "rocket": "Vikram-I",
        "mission": "Demo Flight",
        "description": "",
        "orbit": "LEO",
        "pad": "First Launch Pad",
        "location": "Satish Dhawan Space Centre, India",
        "webcast_live": False,
        "image_url": "",
        "thumbnail_url": "",
        "image_credit": "",
        "image_license": "",
        "image_source": "",
        "fallback_image_url": "",
        "fallback_thumbnail_url": "",
        "fallback_image_credit": "",
        "fallback_image_license": "",
        "fallback_image_source": "",
        "provider_abbrev": "",
        "provider_id": None,
        "mission_type": "",
        "country_code": "",
        "window_start": "",
        "window_end": "",
        "weather_go": None,
        "provider_launches_year": None,
        "orbital_launches_year": None,
    }


def test_normalize_launches_reads_window_weather_and_yearly_counts():
    payload = launch_payload()
    payload["results"][0].update({
        "window_start": "2026-07-18T06:00:00Z",
        "window_end": "2026-07-18T07:30:00Z",
        "probability": 90,
        "agency_launch_attempt_count_year": 3,
        "orbital_launch_attempt_count_year": 181,
    })
    payload["results"][0]["launch_service_provider"]["abbrev"] = "SKY"
    payload["results"][0]["mission"]["type"] = "Test Flight"
    payload["results"][0]["pad"]["country"] = {"alpha_2_code": "IN"}

    row = normalize_launches(payload, now=NOW)[0]

    assert row["window_start"] == "2026-07-18T06:00:00+00:00"
    assert row["window_end"] == "2026-07-18T07:30:00+00:00"
    assert (row["weather_go"], row["provider_launches_year"], row["orbital_launches_year"]) == (90, 3, 181)
    assert (row["provider_abbrev"], row["mission_type"], row["country_code"]) == ("SKY", "Test Flight", "IN")
    facts = dict(OrbitalSignal._launch_facts({**row, "pad": "Space Launch Complex 4E"}))
    assert facts["WINDOW"] == "06:00-07:30 UTC"
    assert facts["PAD"] == "SLC-4E / IN"
    # Names past 14 characters give way to the provider's abbreviation.
    assert facts["PROVIDER"] == "SKY / #3 YTD"
    assert facts["MISSION"] == "Test Flight"
    assert facts["WEATHER"] == "90% GO"


def test_launch_facts_fall_back_to_the_world_count_without_a_forecast():
    facts = dict(OrbitalSignal._launch_facts({"orbital_launches_year": 247, "provider": "China Aerospace Science "
                                              "and Technology Corporation", "provider_abbrev": "CASC"}))
    assert facts["WORLD"] == "ORBITAL #247 YTD"
    assert facts["PROVIDER"] == "CASC"
    assert OrbitalSignal._short_pad("Rocket Lab Launch Complex 1B") == "LC-1B"
    assert OrbitalSignal._launch_site({"location": "Taiyuan Satellite Launch Center, People's Republic of China"}) == "Taiyuan"


def test_normalize_launches_prefers_launch_image_and_keeps_launcher_fallback():
    payload = launch_payload()
    payload["results"][0]["image"] = {
        "image_url": "https://images.example/launch.jpg",
        "thumbnail_url": "https://images.example/launch-thumb.jpg",
        "credit": "Skyroot",
        "license": {"name": "CC BY 4.0"},
    }
    payload["results"][0]["rocket"]["configuration"]["image"] = {
        "image_url": "https://images.example/vikram.jpg",
        "thumbnail_url": "https://images.example/vikram-thumb.jpg",
        "credit": "Manufacturer",
        "license": "Unknown",
    }

    row = normalize_launches(payload, now=NOW)[0]

    assert row["image_url"] == "https://images.example/launch.jpg"
    assert row["thumbnail_url"] == "https://images.example/launch-thumb.jpg"
    assert row["image_credit"] == "Skyroot"
    assert row["image_license"] == "CC BY 4.0"
    assert row["image_source"] == "launch"
    assert row["fallback_image_url"] == "https://images.example/vikram.jpg"
    assert row["fallback_thumbnail_url"] == "https://images.example/vikram-thumb.jpg"
    assert row["fallback_image_credit"] == "Manufacturer"
    assert row["fallback_image_license"] == "Unknown"
    assert row["fallback_image_source"] == "launcher_configuration"


def test_normalize_launches_uses_launcher_image_then_stable_empty_fields():
    payload = launch_payload()
    payload["results"][0]["rocket"]["configuration"]["image"] = {
        "image_url": "https://images.example/vikram.jpg",
        "credit": "Manufacturer",
    }

    rows = normalize_launches(payload, now=NOW)

    assert rows[0]["image_url"] == "https://images.example/vikram.jpg"
    assert rows[0]["thumbnail_url"] == ""
    assert rows[0]["image_source"] == "launcher_configuration"
    assert rows[0]["fallback_image_url"] == ""
    assert rows[1]["image_url"] == ""
    assert rows[1]["thumbnail_url"] == ""
    assert rows[1]["image_credit"] == ""
    assert rows[1]["image_license"] == ""
    assert rows[1]["image_source"] == ""
    assert rows[1]["fallback_image_url"] == ""


def test_photo_candidates_keep_required_source_order_and_remove_duplicates():
    launch = {
        "image_url": "https://images.example/launch.jpg",
        "thumbnail_url": "https://images.example/launch-thumb.jpg",
        "image_credit": "Launch credit",
        "image_license": "CC BY",
        "image_source": "launch",
        "fallback_image_url": "https://images.example/rocket.jpg",
        "fallback_thumbnail_url": "https://images.example/launch-thumb.jpg",
        "fallback_image_credit": "Rocket credit",
        "fallback_image_license": "Unknown",
        "fallback_image_source": "launcher_configuration",
    }

    candidates = photo_candidates(launch)

    assert [item.url for item in candidates] == [
        "https://images.example/launch.jpg",
        "https://images.example/launch-thumb.jpg",
        "https://images.example/rocket.jpg",
    ]
    assert candidates[0].credit == "Launch credit"
    assert candidates[-1].source == "launcher_configuration"


def test_launch_photo_cache_hit_never_creates_an_http_session():
    launch = {
        "image_url": "https://images.example/launch.jpg",
        "image_credit": "Skyroot",
        "image_license": "CC BY 4.0",
        "image_source": "launch",
    }
    namespace = MemoryPhotoNamespace()
    key = photo_cache_key(launch["image_url"])
    namespace.values[(key, ".png")] = _png_bytes()

    cached = load_or_acquire_photo(
        launch,
        namespace,
        allow_network=False,
        session=lambda: (_ for _ in ()).throw(AssertionError("HTTP session used")),
    )

    assert cached is not None
    assert cached.cache_key == key
    # A photo already in the cache is found by its file, without reading or decoding it.
    assert cached.image is None and namespace.get_calls == []
    assert cached.credit == "Skyroot"
    assert namespace.put_calls == []


def test_launch_photo_corrupt_cache_and_empty_candidates_fail_closed():
    launch = {"image_url": "https://images.example/broken.jpg"}
    namespace = MemoryPhotoNamespace()
    namespace.values[(photo_cache_key(launch["image_url"]), ".png")] = b"not an image"

    assert load_or_acquire_photo(launch, namespace, allow_network=False) is None
    assert load_or_acquire_photo({}, namespace, allow_network=False) is None


def test_launch_photo_rejects_oversized_primary_then_caches_thumbnail(monkeypatch):
    launch = {
        "image_url": "https://images.example/launch.jpg",
        "thumbnail_url": "https://images.example/launch-thumb.jpg",
        "image_credit": "SpaceX",
        "image_license": "CC BY-NC 2.0",
        "image_source": "launch",
    }
    oversized = StreamingPhotoResponse(
        launch["image_url"],
        headers={"Content-Length": str(8 * 1024 * 1024 + 1)},
    )
    thumbnail = StreamingPhotoResponse(launch["thumbnail_url"], _png_bytes())
    session = StreamingPhotoSession([oversized, thumbnail])
    namespace = MemoryPhotoNamespace()
    monkeypatch.setattr(
        launch_photo_module,
        "get_ssrf_policy",
        lambda: PermissivePhotoPolicy(),
    )

    acquired = load_or_acquire_photo(
        launch,
        namespace,
        allow_network=True,
        session=session,
    )

    assert acquired is not None
    assert acquired.cache_key == photo_cache_key(launch["thumbnail_url"])
    assert acquired.credit == "SpaceX"
    assert acquired.image.getpixel((0, 0)) == (30, 120, 220)
    assert len(session.calls) == 2
    assert all(call[2]["allow_redirects"] is False for call in session.calls)
    assert oversized.closed is True
    assert thumbnail.closed is True
    assert namespace.put_calls == [(acquired.cache_key, ".png")]


def _rocket_scene(size):
    """A sky with a tall rocket near the right edge and a dark block at the top left."""
    scale = size[0] / 360
    source = Image.new("RGB", size, (176, 205, 225))
    draw = ImageDraw.Draw(source)
    for box, fill in (((302, 18, 324, 229), (242, 242, 235)), ((307, 18, 319, 229), (35, 38, 44)),
                      ((15, 15, 55, 45), (20, 20, 20))):
        draw.rectangle(tuple(round(value * scale) for value in box), fill=fill)
    return source


def test_a_downloaded_launch_photo_is_stored_small_and_draws_the_same_crop(monkeypatch):
    launch = {"image_url": "https://images.example/launch.png"}
    source = _rocket_scene((2160, 1440))
    payload = BytesIO()
    source.save(payload, format="PNG")
    namespace = MemoryPhotoNamespace()
    monkeypatch.setattr(launch_photo_module, "get_ssrf_policy", lambda: PermissivePhotoPolicy())

    acquired = load_or_acquire_photo(
        launch, namespace, allow_network=True,
        session=StreamingPhotoSession([StreamingPhotoResponse(launch["image_url"], payload.getvalue())]))

    stored = launch_photo_module.load_cached_photo(namespace, acquired.cache_key)
    # The whole picture at its own proportions, just covering twice the box it is drawn in.
    assert stored.size == acquired.image.size == (678, 452)
    box = (146, 226)
    small, full = (launch_photo_module.rocket_preserving_crop(image, box) for image in (stored, source))
    assert small.size == full.size == box
    difference = ImageChops.difference(small, full).convert("L")
    # The same part of the picture: only single pixels along edges resample a little differently.
    assert sum(difference.histogram()[64:]) < box[0] * box[1] * 0.01

    # A photo no larger than that is stored as it came.
    assert launch_photo_module._shrunk_to_cover(stored, launch_photo_module.STORED_PHOTO_COVER) is stored


def test_a_cancelled_refresh_is_not_taken_for_a_failed_photo_or_source(tmp_path, monkeypatch):
    def cancelled(*_args, **_kwargs):
        raise TaskCancelled("stop")

    monkeypatch.setattr(launch_photo_module, "_download_candidate", cancelled)
    with pytest.raises(TaskCancelled):
        load_or_acquire_photo({"image_url": "https://images.example/launch.jpg"}, MemoryPhotoNamespace(),
                              allow_network=True, session=object())

    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    monkeypatch.setattr(launch_photo_module, "load_or_acquire_photo", cancelled)
    with pytest.raises(TaskCancelled):
        plugin._hydrate_primary_launch_photo({"id": "launch"})
    with pytest.raises(TaskCancelled):
        plugin._resolve_source("launches", NOW, force=True, fetcher=cancelled, fixture=[], ttl_minutes=60)
    assert not (tmp_path / "cache" / "launches.json").exists()


def test_a_cached_market_mark_is_found_without_reading_it():
    namespace = MemoryPhotoNamespace()
    url = "https://example.test/mark.png"
    key = photo_cache_key(url)
    namespace.values[(key, ".png")] = _png_bytes()

    assert launch_photo_module.cache_mark(url, namespace, allow_network=False) == key
    assert namespace.path_calls == [(key, ".png")] and namespace.get_calls == []
    assert launch_photo_module.cache_mark("https://example.test/other.png", namespace, allow_network=False) == ""


def test_a_team_mark_is_decoded_once_for_its_column(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    loads = []
    mark = Image.new("RGBA", (60, 60), (200, 30, 60, 255))

    def load(_namespace, key):
        loads.append(key)
        return mark

    monkeypatch.setattr(launch_photo_module, "load_cached_mark", load)
    # Outside a column every call reads the cache.
    plugin._market_mark("home", 20)
    plugin._market_mark("home", 30)
    assert loads == ["home", "home"]
    del loads[:]
    plugin._column_marks = {}
    assert plugin._market_mark("home", 20).size == (20, 20)
    assert plugin._market_mark("home", 30).size == (30, 30)
    assert loads == ["home"] and mark.size == (60, 60)


def test_rocket_preserving_crop_is_exact_and_selects_tall_subject():
    source = Image.new("RGB", (360, 240), (176, 205, 225))
    draw = ImageDraw.Draw(source)
    draw.rectangle((302, 18, 324, 229), fill=(242, 242, 235))
    draw.rectangle((307, 18, 319, 229), fill=(35, 38, 44))
    draw.rectangle((15, 15, 55, 45), fill=(20, 20, 20))

    crop = launch_photo_module.rocket_preserving_crop(source, (113, 247))

    assert crop.size == (113, 247)
    assert crop.mode == "RGB"
    assert sum(1 for red, green, blue in crop.get_flattened_data() if max(red, green, blue) < 80) > 500


def test_normalize_market_events_selects_leading_outcome_and_drops_expired():
    rows = normalize_market_events(market_payload(), now=NOW, limit=4)

    assert [row["id"] for row in rows] == ["world-cup", "france-england"]
    assert rows[0]["title"] == "World Cup Winner"
    assert rows[0]["leader"] == "Spain"
    assert rows[0]["probability"] == pytest.approx(0.5915)
    assert rows[0]["change_24h"] == pytest.approx(0.008)
    assert rows[0]["category"] == "SPORT"
    assert rows[1]["leader"] == "France"
    assert rows[1]["probability"] == pytest.approx(0.665)
    assert rows[1]["change_24h"] == pytest.approx(0.03)


def test_market_normalizer_rejects_malformed_prices_instead_of_inventing_probability():
    payload = market_payload()
    payload[0]["markets"][0]["outcomePrices"] = "not-json"
    payload[0]["markets"][1]["outcomePrices"] = '["NaN", "0.4"]'

    rows = normalize_market_events(payload, now=NOW, limit=4)

    assert [row["id"] for row in rows] == ["france-england"]


def test_market_category_uses_event_subject_before_broad_political_tag():
    payload = [
        {
            "id": "fed-july",
            "title": "Fed Decision in July?",
            "endDate": "2026-07-30T00:00:00Z",
            "volume24hr": 3_200_000,
            "liquidity": 900_000,
            "tags": [{"label": "Politics"}, {"label": "Economy"}],
            "markets": [
                {
                    "question": "Will the Fed make no change?",
                    "groupItemTitle": "No change",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.94", "0.06"]',
                    "oneDayPriceChange": -0.014,
                }
            ],
        }
    ]

    rows = normalize_market_events(payload, now=NOW)

    assert rows[0]["category"] == "ECONOMY"


def test_heat_score_is_bounded_and_increases_with_volume_or_movement():
    quiet = heat_score(10_000, 0.001)
    liquid = heat_score(1_000_000, 0.001)
    moving = heat_score(1_000_000, 0.08)

    assert 0 <= quiet < liquid < moving <= 100
    assert heat_score(-1, -99) == 100


def test_fetchers_use_public_official_endpoints_and_bounded_requests():
    launch_session = RecordingSession(launch_payload())

    fetch_launches(session=launch_session, now=NOW)

    launch_url, launch_kwargs = launch_session.calls[0]
    assert launch_url == LAUNCHES_URL
    assert launch_kwargs["params"] == {
        "limit": 4,
        "mode": "normal",
        "ordering": "net",
        "hide_recent_previous": "true",
    }
    assert "User-Agent" in launch_kwargs["headers"]


class MarketResponse:
    def __init__(self, url, payload, status=200):
        self.url, self.status_code, self.headers = url, status, {}
        self.body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")

    def iter_content(self, chunk_size=65536):
        for start in range(0, len(self.body), chunk_size):
            yield self.body[start:start + chunk_size]

    def close(self):
        return None


class LaunchSession:
    def __init__(self, *attempts):
        self.attempts = iter(attempts)
        self.timeouts = []

    def request(self, method, url, **kwargs):
        assert method == "GET" and url == LAUNCHES_URL
        self.timeouts.append(kwargs["timeout"])
        outcome = next(self.attempts)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.mark.parametrize("stream", [False, True])
def test_launches_retry_a_transient_read_once_within_the_same_budget(monkeypatch, caplog, stream):
    clock = [0.0]
    task = TaskContext.never_cancelled(deadline_monotonic=90, clock=lambda: clock[0])
    monkeypatch.setattr(sources, "current_task_context", lambda: task)
    caplog.set_level("INFO", logger=sources.__name__)

    class FailedBody(MarketResponse):
        closed = False

        def iter_content(self, **kwargs):
            clock[0] += 9
            raise requests.ConnectionError("private-provider-detail")

        def close(self):
            self.closed = True

    failed = FailedBody(LAUNCHES_URL, b"")
    session = LaunchSession(failed if stream else requests.ReadTimeout("private-provider-detail"),
                            MarketResponse(LAUNCHES_URL, launch_payload()))
    assert fetch_launches(session=session, now=NOW) == normalize_launches(launch_payload(), now=NOW)
    assert len(session.timeouts) == 2
    assert sum(session.timeouts[1]) <= 18 - clock[0]
    assert not stream or failed.closed
    assert "private-provider-detail" not in caplog.text
    assert "retry" in caplog.text.lower()


@pytest.mark.parametrize("failure,error", [
    (MarketResponse(LAUNCHES_URL, {}, status=429), HttpStatusError),
    (MarketResponse(LAUNCHES_URL, {}, status=403), HttpStatusError),
    (MarketResponse(LAUNCHES_URL, b"not json"), HttpClientError),
    (MarketResponse(LAUNCHES_URL, b"x" * (2 * 1024 * 1024 + 1)), ResponseTooLarge),
    (requests.exceptions.SSLError("untrusted"), HttpClientError),
])
def test_launches_do_not_repeat_permanent_errors(failure, error):
    session = LaunchSession(failure)
    with pytest.raises(error):
        fetch_launches(session=session, now=NOW)
    assert len(session.timeouts) == 1


@pytest.mark.parametrize("remaining,expected", [(1, HttpClientError), (0, TaskDeadlineExceeded), (None, TaskCancelled)])
def test_launches_respect_the_parent_task_before_retrying(monkeypatch, remaining, expected):
    clock = [0.0]
    task = TaskContext.never_cancelled(deadline_monotonic=6, clock=lambda: clock[0])
    monkeypatch.setattr(sources, "current_task_context", lambda: task)

    class Interrupted(LaunchSession):
        def request(self, *args, **kwargs):
            if remaining is None:
                task.cancel_event.set()
            else:
                clock[0] = 6 - remaining
            return super().request(*args, **kwargs)

    session = Interrupted(requests.ConnectionError())
    with pytest.raises(expected):
        fetch_launches(session=session, now=NOW)
    assert len(session.timeouts) == 1 and sum(session.timeouts[0]) <= 6


def test_slow_launch_body_exhausts_only_the_launch_budget(monkeypatch):
    clock = [0.0]
    task = TaskContext.never_cancelled(deadline_monotonic=90, clock=lambda: clock[0])
    monkeypatch.setattr(sources, "current_task_context", lambda: task)

    class LateBody(MarketResponse):
        def iter_content(self, **kwargs):
            clock[0] += 19
            yield self.body

    session = LaunchSession(LateBody(LAUNCHES_URL, launch_payload()))
    with pytest.raises(TimeoutError):
        fetch_launches(session=session, now=NOW)
    assert len(session.timeouts) == 1
    task.raise_if_cancelled()


def test_launch_failure_preserves_last_good_cache_and_stale_display_ages_out(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path
    launches = normalize_launches(launch_payload(), now=NOW)
    launches[0]["webcast_live"] = True
    plugin._resolve_source("launches", NOW, False, lambda: launches, [], 60)
    good = (tmp_path / "launches.json").read_bytes()
    session = LaunchSession(requests.ConnectionError(), requests.ReadTimeout())
    later = NOW + timedelta(hours=2)
    cached, state, _ = plugin._resolve_source("launches", later, False, lambda: fetch_launches(session, later), [], 60)
    assert state == "stale_cache" and len(session.timeouts) == 2
    assert (tmp_path / "launches.json").read_bytes() == good
    payload = plugin._fixture_payload(later)
    payload["launches"] = cached
    payload["status"]["sources"]["launches"] = state
    shown = []
    monkeypatch.setattr(plugin, "_draw_launch", lambda image, draw, box, rows, *args: shown.append(rows))
    for moment in (later, NOW + timedelta(days=1), NOW + timedelta(days=10)):
        plugin._render_page((800, 480), payload, {}, moment)
    assert shown[0][0]["id"] == launches[0]["id"] and not shown[0][0]["webcast_live"]
    assert shown[1][0]["id"] == launches[1]["id"]
    assert shown[2] == []
    assert cached[0]["webcast_live"] is True


class MarketSession:
    """Polymarket as the page asks it: the listing without markets, a game's match market by slug,
    any other event whole."""

    def __init__(self, events, *, oversized=()):
        self.events, self.oversized, self.calls = events, set(oversized), []

    def request(self, method, url, **kwargs):
        params = kwargs.get("params") or {}
        self.calls.append((url, params, kwargs))
        assert method == "GET" and kwargs["stream"] is True and "User-Agent" in kwargs["headers"]
        if url == MARKETS_URL:
            return MarketResponse(url, [{key: value for key, value in event.items() if key != "markets"}
                                        for event in self.events])
        if url == sources.MARKET_DETAIL_URL:
            closed = params.get("closed") == "true"
            return MarketResponse(url, [market for event in self.events if event.get("slug") == params["slug"]
                                        for market in event["markets"]
                                        if market.get("sportsMarketType") == "moneyline"
                                        and bool(market.get("closed")) == closed])
        event = next(event for event in self.events if url == f"{MARKETS_URL}/{event['id']}")
        if event["id"] in self.oversized:
            return MarketResponse(url, b" " * (sources.MARKET_EVENT_MAX_BYTES + 1))
        return MarketResponse(url, event)


def _listed_markets():
    game = {"id": "31", "slug": "nba-cle-mia-2026-12-10", "title": "Cavaliers vs. Heat", "volume24hr": 900_000,
            "endDate": "2026-07-19T00:30:00Z", "sport": {"name": "nba"},
            "teams": [{"name": "Cavaliers", "abbreviation": "cle", "league": "nba"},
                      {"name": "Heat", "abbreviation": "mia", "league": "nba"}],
            "markets": [{"sportsMarketType": "moneyline", "question": "Cavaliers vs. Heat",
                         "outcomes": '["Cavaliers", "Heat"]', "outcomePrices": '["0.61", "0.39"]'},
                        {"sportsMarketType": "totals", "question": "O/U 220.5", "outcomes": '["Over", "Under"]',
                         "outcomePrices": '["0.93", "0.07"]'}]}
    over = {**game, "id": "32", "slug": "dota2-navi-liquid-2026-12-10", "title": "Natus Vincere vs Team Liquid",
            "volume24hr": 800_000, "sport": {"name": "dota 2"},
            "teams": [{"name": "Natus Vincere"}, {"name": "Team Liquid"}],
            "markets": [{"sportsMarketType": "moneyline", "closed": True, "question": "Natus Vincere vs Team Liquid",
                         "outcomes": '["Natus Vincere", "Team Liquid"]', "outcomePrices": '["0", "1"]'}]}
    fed, field, spare = ({"id": str(number), "slug": f"event-{number}", "title": title, "volume24hr": volume,
                          "endDate": "2026-07-30T00:00:00Z", "tags": [{"label": "Economy"}],
                          "markets": [{"question": title, "groupItemTitle": leader, "outcomes": '["Yes", "No"]',
                                       "outcomePrices": '["0.64", "0.36"]', "oneDayPriceChange": -0.02}]}
                         for number, title, volume, leader in ((33, "Fed Decision in July?", 700_000, "No change"),
                                                               (34, "Election field", 600_000, "Candidate"),
                                                               (35, "Largest company", 500_000, "Apple")))
    return [game, over, fed, field, spare]


def test_markets_are_listed_without_their_markets_and_each_shown_event_read_small():
    session = MarketSession(_listed_markets())

    rows = fetch_market_events(session=session, now=NOW)

    assert [(row["title"], row["leader"], row["probability"], row["final"]) for row in rows] == [
        ("Cavaliers vs. Heat", "Cavaliers", 0.61, False), ("Natus Vincere vs Team Liquid", "Team Liquid", 1.0, True),
        ("Fed Decision in July?", "No change", 0.64, False)]
    assert session.calls[0][:2] == (MARKETS_URL, {
        "active": "true", "closed": "false", "order": "volume24hr", "ascending": "false",
        "limit": sources.MARKET_LIST_EVENTS, "include_markets": "false"})
    # The game is read through its match market alone, the settled one asked for again as closed.
    assert [(url, params) for url, params, _kwargs in session.calls[1:]] == [
        (sources.MARKET_DETAIL_URL, {"slug": "nba-cle-mia-2026-12-10"}),
        (sources.MARKET_DETAIL_URL, {"slug": "dota2-navi-liquid-2026-12-10"}),
        (sources.MARKET_DETAIL_URL, {"slug": "dota2-navi-liquid-2026-12-10", "closed": "true"}),
        (f"{MARKETS_URL}/33", {})]


def test_a_market_event_over_its_byte_cap_gives_its_place_to_the_next():
    session = MarketSession(_listed_markets()[2:], oversized={"33"})

    rows = fetch_market_events(session=session, now=NOW)

    assert [row["title"] for row in rows] == ["Election field", "Largest company"]


def test_an_oversized_market_listing_fails_the_source_instead_of_being_read():
    class Huge(MarketSession):
        def request(self, method, url, **kwargs):
            return MarketResponse(url, b"[" + b" " * sources.MARKET_LIST_MAX_BYTES + b"]")

    with pytest.raises(ResponseTooLarge):
        fetch_market_events(session=Huge([]), now=NOW)


def test_presentation_mode_never_requests_internal_refresh():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    assert plugin.presentation_mode({}) is PresentationMode.NO_CHANGE


def test_fresh_cache_avoids_network_and_stale_cache_survives_failure(tmp_path):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    cache_file = plugin._cache_dir() / "launches.json"
    plugin._write_json(
        cache_file,
        {
            "schema": plugin.CACHE_SCHEMA,
            "fetched_at": NOW.isoformat(),
            "items": normalize_launches(launch_payload(), now=NOW),
        },
    )

    rows, state, error = plugin._resolve_source(
        "launches",
        NOW,
        force=False,
        fetcher=lambda: (_ for _ in ()).throw(AssertionError("network called")),
        fixture=[],
        ttl_minutes=60,
    )
    assert rows[0]["id"] == "vikram-demo"
    assert state == "fresh_cache"
    assert error == ""

    stale_record = plugin._read_json(cache_file, {})
    stale_record["fetched_at"] = (NOW - timedelta(hours=2)).isoformat()
    plugin._write_json(cache_file, stale_record)
    rows, state, error = plugin._resolve_source(
        "launches",
        NOW,
        force=False,
        fetcher=lambda: (_ for _ in ()).throw(RuntimeError("offline")),
        fixture=[],
        ttl_minutes=60,
    )
    assert rows[0]["id"] == "vikram-demo"
    assert state == "stale_cache"
    assert error == "RuntimeError"


def test_no_coming_events_is_an_answer_not_a_failure(tmp_path):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    fixture = [{"name": "Fixture walk", "label": "EVA", "date": NOW.isoformat()}]

    # No event dated to the day within the horizon: the timeline shows none (never the fixture's
    # made-up ones), and the empty answer is cached like any other.
    rows, state, error = plugin._resolve_source("events", NOW, force=False, fetcher=lambda: [], fixture=fixture,
                                                ttl_minutes=60)
    assert (rows, state, error) == ([], "live", "")
    rows, state, _error = plugin._resolve_source(
        "events", NOW + timedelta(minutes=10), force=False,
        fetcher=lambda: (_ for _ in ()).throw(AssertionError("network called")), fixture=fixture, ttl_minutes=60)
    assert (rows, state) == ([], "fresh_cache")
    # Launches still treat an empty answer as a failed source.
    rows, state, _error = plugin._resolve_source("launches", NOW, force=False, fetcher=lambda: [], fixture=[],
                                                 ttl_minutes=60)
    assert state == "fixture"


def test_payload_keeps_one_live_panel_when_the_other_source_fails(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    launches = normalize_launches(launch_payload(), now=NOW)
    markets = normalize_market_events(market_payload(), now=NOW)
    monkeypatch.setattr(
        "plugins.orbital_signal.orbital_signal.fetch_launches",
        lambda now=None: (_ for _ in ()).throw(RuntimeError("launch source down")),
    )
    monkeypatch.setattr(
        "plugins.orbital_signal.orbital_signal.fetch_market_events",
        lambda now=None: markets,
    )

    payload = plugin._payload({}, FakeDeviceConfig(), NOW)

    assert payload["launches"]
    # The rows carry the keys of their cached marks besides what the source gave.
    assert [{key: row[key] for key in market} for row, market in zip(payload["markets"], markets[:3])] == markets[:3]
    assert payload["status"]["sources"] == {"launches": "fixture", "markets": "live"}
    assert payload["_source_provenance"] == SourceProvenance.LOCAL_FALLBACK.value
    assert launches[0]["id"] == "vikram-demo"


def test_theme_only_render_uses_aggregate_without_network(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    fixture = plugin._fixture_payload(NOW)
    plugin._write_json(plugin._cache_dir() / "aggregate.json", fixture)
    monkeypatch.setattr(
        "plugins.orbital_signal.orbital_signal.fetch_launches",
        lambda now=None: (_ for _ in ()).throw(AssertionError("network called")),
    )
    monkeypatch.setattr(
        "plugins.orbital_signal.orbital_signal.fetch_market_events",
        lambda now=None: (_ for _ in ()).throw(AssertionError("network called")),
    )

    payload = plugin._payload({"_theme_render_only": True}, FakeDeviceConfig(), NOW)

    assert payload == fixture


def test_primary_launch_photo_hydrates_on_data_path_and_theme_only_stays_local(
    tmp_path,
    monkeypatch,
):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    raw_launches = launch_payload()
    raw_launches["results"][0]["image"] = {
        "image_url": "https://images.example/vikram-launch.jpg",
        "credit": "Skyroot Aerospace",
        "license": {"name": "CC BY 4.0"},
    }
    launches = normalize_launches(raw_launches, now=NOW)
    markets = normalize_market_events(market_payload(), now=NOW)
    calls = []

    def acquire(launch, namespace, *, allow_network, session=None):
        calls.append((launch["id"], allow_network, namespace))
        return launch_photo_module.CachedLaunchPhoto(
            Image.new("RGB", (64, 128), (30, 120, 220)),
            "primary-cache-key",
            "Skyroot Aerospace",
            "CC BY 4.0",
            "launch",
        )

    monkeypatch.setattr(launch_photo_module, "load_or_acquire_photo", acquire)
    monkeypatch.setattr(
        "plugins.orbital_signal.orbital_signal.fetch_launches",
        lambda now=None: launches,
    )
    monkeypatch.setattr(
        "plugins.orbital_signal.orbital_signal.fetch_market_events",
        lambda now=None: markets,
    )

    payload = plugin._payload({"forceRefresh": True}, FakeDeviceConfig(), NOW)

    assert [(launch_id, allow_network) for launch_id, allow_network, _ in calls] == [
        ("vikram-demo", True)
    ]
    assert payload["launches"][0]["photo_cache_key"] == "primary-cache-key"
    assert payload["launches"][0]["photo_credit"] == "Skyroot Aerospace"
    assert payload["launches"][0]["photo_license"] == "CC BY 4.0"
    assert payload["launches"][0]["photo_source"] == "launch"
    assert "photo_cache_key" not in payload["launches"][1]

    monkeypatch.setattr(
        launch_photo_module,
        "load_or_acquire_photo",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network called")),
    )
    theme_payload = plugin._payload(
        {"_theme_render_only": True},
        FakeDeviceConfig(),
        NOW + timedelta(minutes=5),
    )

    assert theme_payload["launches"] == payload["launches"]
    assert theme_payload["markets"] == payload["markets"]
    assert theme_payload["status"]["sources"] == {"launches": "fresh_cache", "markets": "fresh_cache"}
    assert theme_payload["status"]["updated_at"] == payload["status"]["updated_at"]
    assert theme_payload["_source_provenance"] == SourceProvenance.FRESH_CACHE.value


def test_rebuilding_the_aggregate_does_not_renew_older_sources(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path
    fixture = plugin._fixture_payload(NOW)
    for key, age in (("launches", 50), ("markets", 5)):
        plugin._write_json(tmp_path / f"{key}.json", {
            "schema": fixture["schema"], "fetched_at": (NOW - timedelta(minutes=age)).isoformat(),
            "items": fixture[key]})
    monkeypatch.setattr(plugin, "_hydrate_primary_launch_photo", lambda row: row)
    monkeypatch.setattr(plugin, "_hydrate_market_marks", lambda row: row)
    for name in ("fetch_space_events", "fetch_previous_launches", "fetch_space_news"):
        monkeypatch.setattr(f"plugins.orbital_signal.orbital_signal.{name}", lambda now: [])
    loaded = plugin._payload({"refreshMinutes": 60}, FakeDeviceConfig(), NOW)
    assert loaded["status"]["aggregate"] == "cached"
    settings = {"_theme_render_only": True, "refreshMinutes": 60}
    recent = plugin._payload(settings, FakeDeviceConfig(), NOW + timedelta(minutes=2))
    assert recent["status"]["aggregate"] == "cached"
    later = plugin._payload(settings, FakeDeviceConfig(), NOW + timedelta(minutes=15))
    assert later["status"]["sources"] == {"launches": "stale_cache", "markets": "fresh_cache"}
    assert later["_source_provenance"] == SourceProvenance.STALE_CACHE.value


def test_old_live_aggregate_cannot_restart_a_webcast_on_theme_change(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path
    fixture = plugin._fixture_payload(NOW)
    fixture["launches"] = [dict(fixture["launches"][0], net=(NOW + timedelta(minutes=15)).isoformat(),
                                webcast_live=True)]
    fixture["status"].update(aggregate="live", sources={"launches": "live", "markets": "live"})
    fixture["_source_provenance"] = "live"
    cache = tmp_path / "aggregate.json"
    plugin._write_json(cache, fixture)
    before = cache.read_bytes()
    captions = []
    original = ImageDraw.ImageDraw.text

    def record(draw, xy, text, *args, **kwargs):
        captions.append(text)
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    settings = {"_theme_render_only": True, "refreshMinutes": 60, "_inkypi_theme": {"mode": "night"}}
    for age, upcoming in [(61, True), (48 * 60, False)]:
        captions.clear()
        plugin._now_for_device = lambda *_: NOW + timedelta(minutes=age)
        with plugin.generate_image(settings, FakeDeviceConfig()) as page:
            assert read_source_provenance(page) == SourceProvenance.STALE_CACHE
        assert "STALE" in captions
        assert "LIVE DATA" not in captions and "WEBCAST LIVE" not in captions
        assert ("NEXT LAUNCH" in captions) == upcoming
        assert ("NO LAUNCH DATA" in captions) != upcoming
    assert cache.read_bytes() == before


def test_countdown_and_fixed_800x480_panel_geometry_match_mockup():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    launch_time = NOW + timedelta(hours=8, minutes=40)

    assert plugin._format_countdown(NOW, launch_time) == "T- 08H 40M"
    assert plugin._panel_boxes(800, 480) == {
        "header": (0, 0, 800, 58),
        "launch": (0, 58, 462, 448),
        "markets": (462, 58, 800, 448),
        "footer": (0, 448, 800, 480),
    }


def test_cached_launch_photo_renders_in_color_for_day_and_night(tmp_path):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    photo_key = "render-photo"
    plugin._photo_namespace().put_bytes(
        photo_key,
        _png_bytes(color=(20, 170, 230), size=(180, 320)),
        suffix=".png",
    )
    payload = plugin._fixture_payload(NOW)
    payload["launches"][0].update(
        {
            "photo_cache_key": photo_key,
            "photo_credit": "Skyroot Aerospace",
            "photo_license": "CC BY 4.0",
            "photo_source": "launch",
        }
    )

    day = plugin._render_page((800, 480), payload, {}, NOW)
    night = plugin._render_page((800, 480), payload, {"themeMode": "night"}, NOW)

    left, top, right, bottom = PHOTO_BOX
    assert (left, top) == (0, 58)
    for page, palette in ((day, DAY_PALETTE), (night, NIGHT_PALETTE)):
        # The photo bleeds off the panel's left edge from the header's rule down, without a frame.
        for point in ((0, top), (60, 130), (right - PHOTO_FADE - 1, bottom - 20)):
            assert page.getpixel(point) == (20, 170, 230)
        # Over its last PHOTO_FADE px it melts into the paper: ever closer to it, the paper at the end.
        row = [page.getpixel((x, 62)) for x in range(right - PHOTO_FADE, right)]
        distance = [sum(abs(a - b) for a, b in zip(pixel, palette["paper"])) for pixel in row]
        assert distance == sorted(distance, reverse=True) and distance[0] > 100 and distance[-1] == 0


def test_launch_photo_credit_is_one_line_and_empty_credit_draws_no_label(tmp_path):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    photo_key = "credit-photo"
    plugin._photo_namespace().put_bytes(
        photo_key,
        _png_bytes(size=(180, 320)),
        suffix=".png",
    )
    launches = _representative_launches()
    launches[0].update(
        {
            "photo_cache_key": photo_key,
            "photo_credit": "A very long rocket image credit that must fit",
        }
    )
    draw = RecordingDraw()

    plugin._draw_launch(
        draw.image,
        draw,
        (0, 58, 440, 448),
        launches,
        NOW,
        DAY_PALETTE,
        None,
    )

    labels = [call for call in draw.text_calls if call["text"].startswith("PHOTO:")]
    assert len(labels) == 1
    # The credit stays on the photo's opaque part, clear of its fading edge.
    assert labels[0]["bbox"][2] <= PHOTO_BOX[2] - PHOTO_FADE

    launches[0]["photo_credit"] = ""
    no_credit_draw = RecordingDraw()
    plugin._draw_launch(
        no_credit_draw.image,
        no_credit_draw,
        (0, 58, 440, 448),
        launches,
        NOW,
        DAY_PALETTE,
        None,
    )
    assert not any(call["text"].startswith("PHOTO:") for call in no_credit_draw.text_calls)


def test_missing_launch_photo_cache_keeps_vector_and_all_launch_text(tmp_path):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    launches = _representative_launches()
    launches[0]["photo_cache_key"] = "missing-photo"
    draw = RecordingDraw()

    plugin._draw_launch(
        draw.image,
        draw,
        (0, 58, 440, 448),
        launches,
        NOW,
        DAY_PALETTE,
        None,
    )

    rendered = {call["text"] for call in draw.text_calls}
    assert "NEXT LAUNCH" in rendered
    assert "VIKRAM-I" in rendered
    assert "DEMO FLIGHT" in rendered
    assert draw.ellipse_calls


def test_img2_orbital_wordmark_is_wide_transparent_and_chroma_free():
    asset_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "plugins"
        / "orbital_signal"
        / "assets"
        / "orbital-signal-wordmark.png"
    )

    with Image.open(asset_path) as source:
        wordmark = source.convert("RGBA")

    alpha = wordmark.getchannel("A")
    visible_colors = {
        (red, green, blue)
        for red, green, blue, opacity in wordmark.get_flattened_data()
        if opacity > 16
    }
    corners = (
        (0, 0),
        (wordmark.width - 1, 0),
        (0, wordmark.height - 1),
        (wordmark.width - 1, wordmark.height - 1),
    )

    assert wordmark.width / wordmark.height > 6.5
    assert alpha.getextrema() == (0, 255)
    assert all(alpha.getpixel(point) == 0 for point in corners)
    assert visible_colors == {(11, 29, 58), (244, 81, 30)}


def test_header_wordmark_has_fitted_day_and_night_variants():
    plugin = OrbitalSignal({"id": PLUGIN_ID})

    day = plugin._prepare_header_wordmark((247, 34), DAY_PALETTE)
    night = plugin._prepare_header_wordmark((247, 34), NIGHT_PALETTE)

    assert day.mode == "RGBA"
    assert 0 < day.width <= 247
    assert 0 < day.height <= 34
    assert night.size == day.size
    assert any(
        red > 220 and green < 140 and blue < 90 and alpha > 128
        for red, green, blue, alpha in day.get_flattened_data()
    )
    assert any(
        red > 220 and green > 220 and blue > 190 and alpha > 128
        for red, green, blue, alpha in night.get_flattened_data()
    )


def test_rendered_header_uses_img2_wordmark_accent():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    payload = plugin._fixture_payload(NOW)

    page = plugin._render_page((800, 480), payload, {}, NOW)
    title = page.crop((16, 8, 264, 48))

    assert any(
        red > 220 and green < 140 and blue < 90
        for red, green, blue in title.get_flattened_data()
    )


def test_market_header_keeps_an_optical_gap_before_thermometer():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    draw = RecordingDraw()

    plugin._draw_markets(draw, (440, 58, 800, 448), [], DAY_PALETTE, None)

    title_box = next(call["bbox"] for call in draw.text_calls if call["text"] == "MARKET HEAT")
    thermometer_left = min(box[0] for box in draw.ellipse_calls)
    assert thermometer_left - title_box[2] >= 8


def test_market_card_keeps_representative_title_and_leader_complete():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    draw = RecordingDraw()
    title = "SPAIN VS. ARGENTINA - EXACT SCORE?"
    leader = "SPAIN 1 - 1 ARGENTINA"
    market = {
        "title": title,
        "leader": leader,
        "category": "SPORT",
        "probability": 0.16,
        "change_24h": 0,
        "heat": 64,
    }

    plugin._draw_markets(draw, (440, 58, 800, 448), [market], DAY_PALETTE, None)

    # Question and leader wrap onto lines of their own, every word kept.
    lines = [call["text"] for call in draw.text_calls]
    title_lines = [call["text"] for call in draw.text_calls if 58 + QUESTION_TOP <= call["xy"][1] < 58 + TAG_TOP]
    leader_lines = [call["text"] for call in draw.text_calls if 58 + LEADER_Y - 2 <= call["xy"][1] < 58 + PERCENT_Y]
    assert " ".join(title_lines) == title
    assert " ".join(leader_lines) == leader
    assert not any(line.endswith("...") for line in lines)


def _representative_launches():
    return [
        {
            "net": (NOW + timedelta(hours=8)).isoformat(),
            "rocket": "VIKRAM-I",
            "mission": "DEMO FLIGHT",
            "status": "GO",
            "location": "SATISH DHAWAN SPACE CENTRE",
            "provider": "SKYROOT AEROSPACE",
            "orbit": "LEO",
        },
        {
            "net": (NOW + timedelta(days=2)).isoformat(),
            "rocket": "FALCON 9 BLOCK 5",
            "mission": "STARLINK GROUP 17-10",
        },
        {
            "net": (NOW + timedelta(days=3)).isoformat(),
            "rocket": "STARSHIP V3",
            "mission": "FLIGHT 13",
        },
    ]


def test_up_next_rows_keep_representative_names_complete():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    draw = RecordingDraw()

    plugin._draw_launch(
        draw.image,
        draw,
        (0, 58, 440, 448),
        _representative_launches(),
        NOW,
        DAY_PALETTE,
        None,
    )

    rendered = "".join(call["text"] for call in draw.text_calls)
    # The timeline names a rocket by its family (the headline keeps the block number).
    assert "FALCON 9" in rendered and "BLOCK 5" not in rendered
    assert "STARLINK GROUP 17-10" in rendered
    assert "STARSHIP V3" in rendered
    assert "FLIGHT 13" in rendered


def test_a_rocket_launch_badge_carries_the_date_and_official_marks_stand_in_for_names():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    launches = _representative_launches()
    launches[0].update(rocket="Falcon 9 Block 5", mission="Starlink Group 15-16")
    draw = RecordingDraw()

    plugin._draw_launch(draw.image, draw, (0, 58, 440, 448), launches, NOW, DAY_PALETTE, None)

    texts = [call["text"] for call in draw.text_calls]
    launch_day = datetime.fromisoformat(launches[0]["net"].replace("Z", "+00:00"))
    assert "GO" not in texts
    assert f"{launch_day.day:02d}" in texts and f"{launch_day:%b}".upper() in texts
    # The F9 mark spells "Falcon 9", so the headline prints only the variant after it; the
    # Starlink emblem does not spell its name, so the whole mission name stays beside it.
    headline = [call["text"] for call in draw.text_calls if call["bbox"][3] - call["bbox"][1] >= 16]
    assert "BLOCK 5" in headline and not any("FALCON 9" in text for text in headline)
    assert "STARLINK GROUP 15-16" in texts

    plain_draw = RecordingDraw()
    launches[0].update(rocket="Long March 2C", mission="Yaogan 45")
    plugin._draw_launch(plain_draw.image, plain_draw, (0, 58, 440, 448), launches, NOW, DAY_PALETTE, None)
    plain = [call["text"] for call in plain_draw.text_calls]
    # Without an official mark the name is plain text.
    assert "LONG MARCH 2C" in plain and "YAOGAN 45" in plain


def test_a_small_mark_that_spells_the_whole_name_still_names_it():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    launches = _representative_launches()
    launches[0].update(rocket="Falcon Heavy", mission="USSF-52")
    draw = RecordingDraw()
    plugin._draw_launch(draw.image, draw, (0, 58, 440, 448), launches, NOW, DAY_PALETTE, None)
    headline = [call for call in draw.text_calls if call["text"] == "FALCON HEAVY"]
    assert headline and headline[0]["xy"][0] > 160


@pytest.mark.parametrize(("name", "marks", "expected"), [
    ("FALCON 9 BLOCK 5", "rocket", ("falcon9", "BLOCK 5")),
    ("FALCON HEAVY", "rocket", ("falcon_heavy", "")),
    ("ELECTRON", "rocket", ("electron", "")),
    ("NEUTRON", "rocket", ("neutron", "")),
    ("SLS BLOCK 1", "rocket", ("sls", "BLOCK 1")),
    ("VULCAN VC4S", "rocket", ("vulcan", "VULCAN VC4S")),
    ("ATLAS V N22", "rocket", ("atlas", "ATLAS V N22")),
    ("H3-22", "rocket", ("h3", "H3-22")),
    ("LONG MARCH 6A", "rocket", (None, "LONG MARCH 6A")),
    ("STARSHIP V3", "rocket", (None, "STARSHIP V3")),
    ("AMAZON LEO (LV-01)", "mission", ("amazon_leo", "(LV-01)")),
    # The constellation's former name takes its present logo.
    ("PROJECT KUIPER (KA-03)", "mission", ("amazon_leo", "(KA-03)")),
    ("STARLINK GROUP 15-21", "mission", ("starlink", "STARLINK GROUP 15-21")),
    ("USSF-317", "mission", ("ussf", "USSF-317")),
    ("SILENTBARKER 2/NROL-118", "mission", ("nro", "SILENTBARKER 2/NROL-118")),
    ("RIVADA 1", "mission", ("rivada", "1")),
    ("STARLINER-1", "mission", ("starliner", "1")),
    ("ARTEMIS II", "mission", ("artemis", "ARTEMIS II")),
    # The Space Development Agency's mark does not hold at these sizes: its missions stay text.
    ("SDA TRANCHE 2 TRANSPORT LAYER D", "mission", (None, "SDA TRANCHE 2 TRANSPORT LAYER D")),
])
def test_marks_replace_only_the_words_they_spell(name, marks, expected):
    table = ROCKET_MARKS if marks == "rocket" else MISSION_MARKS
    assert _name_mark(name, table) == expected


def test_a_mark_spells_its_words_only_where_its_lettering_reads():
    # The F9 mark's own "F9" reads at the headline's height, not on the small rows: there it
    # leads the whole name.
    assert _name_mark("FALCON 9", ROCKET_MARKS, 34) == ("falcon9", "")
    assert _name_mark("FALCON 9", ROCKET_MARKS, 11) == ("falcon9", "FALCON 9")
    assert _name_mark("AMAZON LEO (LV-01)", MISSION_MARKS, 13) == ("amazon_leo", "(LV-01)")
    assert _name_mark("AMAZON LEO (LV-01)", MISSION_MARKS, 8) == ("amazon_leo", "AMAZON LEO (LV-01)")

    plugin = OrbitalSignal({"id": PLUGIN_ID})
    # A compact mark too small to spell still stands before the name; a wordmark too small to
    # read is left out, and the name stays text.
    logo, words = plugin._row_mark("FALCON 9", ROCKET_MARKS, 11, 100, DAY_PALETTE)
    assert logo is not None and logo.height == 11 and words == "FALCON 9"
    assert plugin._row_mark("ELECTRON", ROCKET_MARKS, 11, 100, DAY_PALETTE) == (None, "ELECTRON")
    logo, words = plugin._row_mark("ELECTRON", ROCKET_MARKS, 34, 220, DAY_PALETTE)
    assert logo is not None and logo.width == 220 and words == ""
    assert plugin._row_mark("LONG MARCH 2D", ROCKET_MARKS, 34, 220, DAY_PALETTE) == (None, "LONG MARCH 2D")


def test_every_mark_has_its_logo_and_its_record_and_no_retired_logo_is_left():
    from plugins.orbital_signal import orbital_signal as module

    keys = {key for _pattern, key, _spells_from in (*ROCKET_MARKS, *MISSION_MARKS)}
    record = json.loads((module.ROCKET_LOGO_DIR / "rockets.source.json").read_text(encoding="utf-8"))["logos"]
    files = {path.stem for path in module.ROCKET_LOGO_DIR.glob("*.png")}
    assert keys == files == set(record)
    assert all(module._rocket_logo(key) is not None for key in keys)
    # Each file is the one its record describes, with where it came from and why it may be shown.
    for key, entry in record.items():
        data = (module.ROCKET_LOGO_DIR / f"{key}.png").read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], key
        assert entry["page"].startswith("https://") and entry["licence"], key
    assert set(module.MARK_ROW_SHARE) <= keys and module.NIGHT_OWN_COLOURS <= keys


def test_the_headline_names_amazon_leo_by_its_logo():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    launches = _representative_launches()
    launches[0].update(rocket="Vulcan VC6L", mission="Amazon Leo (LV-01)")
    fitted = []
    original = plugin._fitted_logo
    plugin._fitted_logo = lambda key, *args: fitted.append((key, original(key, *args))) or fitted[-1][1]
    draw = RecordingDraw()

    plugin._draw_launch(draw.image, draw, (0, 58, 440, 448), launches, NOW, DAY_PALETTE, None)

    headline = [call["text"] for call in draw.text_calls if call["bbox"][3] - call["bbox"][1] >= 12]
    # The logo stands for the words "AMAZON LEO"; the launch's number is printed after it.
    assert "(LV-01)" in headline and not any("AMAZON" in text for text in headline)
    leo = next(logo for key, logo in fitted if key == "amazon_leo")
    # It stands taller than the mission row's line so its lower-case letters match the number's.
    assert leo is not None and leo.height == 24
    assert any(key == "vulcan" and logo is not None for key, logo in fitted)


def _caption(plugin, name, marks, width, monkeypatch):
    """A timeline name drawn into ``width``: (the texts printed, the logos pasted)."""
    draw = RecordingDraw()
    pasted = []
    original = Image.Image.paste

    def paste(target, im, box=None, mask=None):
        if target is draw.image and mask is not None:
            pasted.append(im)
        return original(target, im, box, mask)

    monkeypatch.setattr(Image.Image, "paste", paste)
    plugin._draw_caption_name(draw.image, draw, name, marks, 200, 100, width, 9, 11, (0, 400),
                              DAY_PALETTE["ink"], DAY_PALETTE, None)
    monkeypatch.setattr(Image.Image, "paste", original)
    return [call["text"] for call in draw.text_calls], pasted


def test_a_timeline_mark_never_costs_a_name_its_size_or_its_last_letters(monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    need = RecordingDraw().textbbox((0, 0), "STARLINK GROUP 15-21", font=plugin._font(9, True))[2]
    # Room for the emblem and the whole name: both are drawn.
    texts, pasted = _caption(plugin, "STARLINK GROUP 15-21", MISSION_MARKS, need + 30, monkeypatch)
    assert texts == ["STARLINK GROUP 15-21"] and len(pasted) == 1
    # Room for the name alone: it is printed whole at its size, without the emblem.
    texts, pasted = _caption(plugin, "STARLINK GROUP 15-21", MISSION_MARKS, need + 5, monkeypatch)
    assert texts == ["STARLINK GROUP 15-21"] and not pasted
    # A name already cut short is not cut shorter for a mark.
    texts, pasted = _caption(plugin, "STARLINK GROUP 31-2 (STARSHIP FLIGHT 15)", MISSION_MARKS, 100, monkeypatch)
    assert texts[0].endswith("...") and not pasted
    # A logo that spells the name's words leaves the rest more room.
    texts, pasted = _caption(plugin, "AMAZON LEO (LV-01)", MISSION_MARKS, 100, monkeypatch)
    assert texts == ["(LV-01)"] and len(pasted) == 1
    # A name without a mark is drawn as before.
    texts, pasted = _caption(plugin, "MKA KINOSPUTNIK", MISSION_MARKS, 100, monkeypatch)
    assert texts == ["MKA KINOSPUTNIK"] and not pasted


def test_the_timeline_leads_each_rocket_family_with_its_mark(monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    launches = [{"net": (NOW + timedelta(hours=8 * index)).isoformat(), "rocket": rocket, "mission": mission}
                for index, (rocket, mission) in enumerate([
                    ("Falcon 9 Block 5", "Starlink Group 15-21"), ("Vulcan VC6L", "Amazon Leo (LV-01)"),
                    ("Soyuz 2.1b Fregat-M", "Glonass-K2 No. 3"), ("Falcon Heavy", "USSF-70")], start=1)]
    draw = RecordingDraw()
    pasted = []
    original = Image.Image.paste
    monkeypatch.setattr(Image.Image, "paste", lambda target, im, box=None, mask=None: (
        pasted.append(im) if target is draw.image and mask is not None else None, original(target, im, box, mask))[1])

    plugin._draw_timeline(draw, (16, 356, 444, 442), launches, NOW, DAY_PALETTE, None, image=draw.image)

    texts = [call["text"] for call in draw.text_calls]
    # Falcon 9 and Falcon Heavy by their marks and family names, Vulcan by its emblem; Amazon Leo's
    # logo spells its name; the Space Force's delta leads its mission; Soyuz has no mark.
    assert {"FALCON 9", "VULCAN VC6L", "FALCON HEAVY", "(LV-01)", "USSF-70", "SOYUZ 2.1B FREGAT-M"} <= set(texts)
    assert not any("BLOCK 5" in text or "AMAZON" in text for text in texts)
    assert len(pasted) == 5


def test_latest_results_take_their_marks_only_where_no_result_loses_its_place():
    plugin = OrbitalSignal({"id": PLUGIN_ID})

    def strip(results):
        draw = RecordingDraw()
        assert plugin._draw_results(draw, results, NOW, 279, 528, 21, DAY_PALETTE, None, image=draw.image)
        texts = [call["text"] for call in draw.text_calls]
        colours = {colour for _count, colour in draw.image.crop((279, 12, 528, 46)).getcolors(100_000)}
        return texts, colours

    def result(rocket, hours):
        return {"rocket": rocket, "result": "success", "net": (NOW - timedelta(hours=hours)).isoformat()}

    # One result: the Falcon Heavy mark leads its name (its red is on the strip).
    texts, colours = strip([result("Falcon Heavy", 12)])
    assert texts == ["LAST", "FALCON HEAVY 12H"] and any(red > 150 and green < 80 for red, green, _blue in colours)
    # Two results that only fit as text stay text: the mark does not cost the second its place.
    texts, colours = strip([result("Falcon 9 Block 5", 5), result("Electron", 31)])
    assert texts == ["LAST", "FALCON 9 5H", "ELECTRON 31H"]
    assert not any(red > 150 and green < 80 for red, green, _blue in colours)


def test_emblems_on_their_own_ground_keep_their_colours_by_night():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    for key in ("h3", "nro", "ussf", "artemis"):
        day, night = (plugin._fitted_logo(key, 34, 200, palette) for palette in (DAY_PALETTE, NIGHT_PALETTE))
        assert ImageChops.difference(day, night).getbbox() is None, key
    # A black wordmark takes the night ink instead of vanishing into the paper.
    day, night = (plugin._fitted_logo("amazon_leo", 20, 200, palette) for palette in (DAY_PALETTE, NIGHT_PALETTE))
    solid = [night.getpixel((x, y)) for x in range(night.width) for y in range(night.height)
             if night.getpixel((x, y))[3] == 255]
    assert solid and all(sum(pixel[:3]) > 600 for pixel in solid)
    assert any(day.getpixel((x, y))[3] == 255 and sum(day.getpixel((x, y))[:3]) < 90
               for x in range(day.width) for y in range(day.height))


def test_primary_launch_keeps_full_rocket_name_inside_panel():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    launches = _representative_launches()
    full_name = "LONG MARCH 2C / YUANZHENG-1S"
    launches[0]["rocket"] = full_name
    draw = RecordingDraw()

    plugin._draw_launch(
        draw.image,
        draw,
        (0, 58, 440, 448),
        launches,
        NOW,
        DAY_PALETTE,
        None,
    )

    rocket_call = next(
        call for call in draw.text_calls if call["text"] == full_name
    )
    assert "..." not in rocket_call["text"]
    assert rocket_call["bbox"][2] <= 422


def test_up_next_rows_keep_six_pixel_footer_safety_zone():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    draw = RecordingDraw()

    plugin._draw_launch(
        draw.image,
        draw,
        (0, 58, 440, 448),
        _representative_launches(),
        NOW,
        DAY_PALETTE,
        None,
    )

    row_text = [call for call in draw.text_calls if call["xy"][1] >= 400]
    assert row_text
    assert max(call["bbox"][3] for call in row_text) <= 442


def test_ui_copy_avoids_glyphs_that_render_as_boxes_on_the_device_font():
    source = inspect.getsource(OrbitalSignal)

    for unsupported in ("·", "—", "…", "−"):
        assert unsupported not in source


def test_rendered_day_and_night_pages_are_full_color_and_display_sized():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    payload = plugin._fixture_payload(NOW)

    day = plugin._render_page((800, 480), payload, {}, NOW)
    night = plugin._render_page((800, 480), payload, {"themeMode": "night"}, NOW)

    assert day.size == (800, 480)
    assert night.size == (800, 480)
    assert day.mode == "RGB"
    assert night.mode == "RGB"
    assert day.getpixel((5, 80)) == DAY_PALETTE["paper"]
    assert night.getpixel((5, 80)) == NIGHT_PALETTE["paper"]
    assert len(day.getcolors(maxcolors=1_000_000)) >= 6
    assert any(red != green or green != blue for count, (red, green, blue) in night.getcolors(1_000_000))


def test_generate_image_attaches_local_fallback_provenance(monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    payload = plugin._fixture_payload(NOW)
    monkeypatch.setattr(plugin, "_now_for_device", lambda _config: NOW)
    monkeypatch.setattr(plugin, "_payload", lambda settings, config, now: payload)

    image = plugin.generate_image({}, FakeDeviceConfig())

    assert isinstance(image, Image.Image)
    assert image.size == (800, 480)
    assert read_source_provenance(image) is SourceProvenance.LOCAL_FALLBACK


def test_timeline_spaces_launches_evenly_and_labels_the_real_gaps():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    draw = RecordingDraw()
    launches = _representative_launches()

    plugin._draw_timeline(draw, (16, 356, 444, 442), launches, NOW, DAY_PALETTE, None)

    rendered = [call["text"] for call in draw.text_calls]
    assert "+1D 16H" in rendered and "+1D 0H" in rendered
    assert OrbitalSignal._gap_label(NOW, NOW + timedelta(hours=3, minutes=5)) == "+3H 05M"
    assert OrbitalSignal._gap_label(NOW, NOW + timedelta(minutes=45)) == "+45M"
    names = [call for call in draw.text_calls if call["text"] in {"VIKRAM-I", "FALCON 9", "STARSHIP V3"}]
    assert len(names) == 3
    centres = sorted((call["bbox"][0] + call["bbox"][2]) / 2 for call in names)
    assert abs((centres[1] - centres[0]) - (centres[2] - centres[1])) <= 2


@pytest.mark.parametrize("palette", [DAY_PALETTE, NIGHT_PALETTE], ids=["day", "night"])
def test_market_columns_fill_the_panel_without_the_console_strip(palette):
    from plugins.orbital_signal import orbital_signal as module
    from plugins.orbital_signal.market_style import market_palette

    plugin = OrbitalSignal({"id": PLUGIN_ID})
    draw = RecordingDraw()
    markets = plugin._fixture_payload(NOW)["markets"]

    pacific_now = NOW.astimezone(ZoneInfo("America/Los_Angeles"))
    plugin._draw_markets(draw, (LAUNCH_SPLIT_X, 58, 800, 448), markets, palette, None, now=pacific_now)

    # The generated console strip is gone; the columns themselves reach down to the footer.
    assert not hasattr(module, "MARKET_ART_PATH")
    assert not (Path(module.__file__).with_name("assets") / "market-console.png").exists()
    # The question is printed over the event art's fade (haloed in the paper colour), never over
    # the art's solid part.
    questions = [call for call in draw.text_calls if call["text"] in {"WORLD CUP", "WINNER", "NEXT PRIME", "MINISTER"}]
    assert len(questions) == 4
    assert min(call["bbox"][1] for call in questions) >= 58 + ART_TOP + ART_H * (1 - ART_FADE)
    # Volume, heat and end read as a labelled table at each column's foot, all in the local market ink,
    # clear of the footer's rule.
    facts = [call for call in draw.text_calls if call["xy"][1] >= 58 + FACTS_TOP]
    assert [call["text"] for call in facts if call["text"] in {"VOL", "HEAT", "ENDS"}].count("VOL") == 3
    first_end = datetime.fromisoformat(markets[0]["end_date"].replace("Z", "+00:00")).astimezone(pacific_now.tzinfo)
    assert {call["text"] for call in facts} >= {"VOL", "HEAT", "ENDS", "$4.6M", f"{first_end:%d %b}".upper()}
    assert all(call["fill"] == market_palette(palette)["ink"] for call in facts)
    assert 58 + 360 < max(call["bbox"][3] for call in facts) <= 446


def test_fact_cells_get_icons_and_mission_types_read_short():
    from plugins.orbital_signal import orbital_signal as module

    assert OrbitalSignal._fact_icon("WINDOW", {}) == "clock"
    assert OrbitalSignal._fact_icon("MISSION", {"mission_type": "Government/Top Secret"}) == "classified"
    assert OrbitalSignal._fact_icon("MISSION", {"mission_type": "Unknown"}) is None
    facts = dict(OrbitalSignal._launch_facts({"mission_type": "Government/Top Secret"}))
    assert facts["MISSION"] == "CLASSIFIED"
    assert OrbitalSignal._launch_site({"location": "Wenchang Space Launch Site, China"}) == "Wenchang"
    # Every mapped icon exists.
    for name in {*module.FACT_ICONS.values(), *module.MISSION_ICONS.values(), "pin"}:
        assert (module.ICON_DIR / f"{name}.png").is_file(), name


def _fact_grid(palette=DAY_PALETTE, **fields):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    draw = RecordingDraw()
    launch = {**_representative_launches()[0], "window_start": "2026-07-18T06:00:00Z",
              "window_end": "2026-07-18T08:00:00Z", "pad": "Space Launch Complex 4E", "country_code": "US",
              "orbit": "LEO", "provider_id": 121, "provider_launches_year": 122,
              "mission_type": "Communications", **fields}
    plugin._draw_fact_grid(draw.image, draw, launch, 16, 444, 58, palette, None)
    return draw, {call["text"]: call for call in draw.text_calls}


def test_the_facts_are_label_over_value_cells_on_shared_lines_in_ink():
    from plugins.orbital_signal import orbital_signal as module

    draw, calls = _fact_grid()
    labels = ["WINDOW", "PAD", "ORBIT", "PROVIDER  #122 YTD", "MISSION", "WEATHER"]
    assert all(label in calls for label in labels)
    first_row, second_row = (58 + row for row in module.FACT_ROWS)
    # One line for the first row's labels, one for the second's, each value 12 px under its label.
    assert {calls[label]["xy"][1] for label in labels[:4]} == {first_row}
    assert {calls[label]["xy"][1] for label in labels[4:]} == {second_row}
    for label, value in (("WINDOW", "06:00-08:00 UTC"), ("PAD", "SLC-4E"), ("ORBIT", "LEO"), ("MISSION", "COMMS"),
                         ("WEATHER", "NO FORECAST")):
        assert calls[value]["xy"] == (calls[label]["xy"][0], calls[label]["xy"][1] + 12)
    # Columns run left to right inside the grid, and the second row starts on the first's columns.
    lefts = [calls[label]["xy"][0] for label in labels[:4]]
    assert lefts == sorted(lefts) and 16 <= lefts[0] and calls["PROVIDER  #122 YTD"]["bbox"][2] <= 444
    assert calls["MISSION"]["xy"][0] == calls["WINDOW"]["xy"][0]
    assert calls["WEATHER"]["xy"][0] == calls["PAD"]["xy"][0]
    # Small type is pure ink; the colour is in the icons.
    assert {call["fill"] for call in draw.text_calls} == {DAY_PALETTE["ink"]}
    # The pad's country is its flag beside the label, so the pad's name has the cell's width.
    flag = draw.image.crop((calls["PAD"]["bbox"][2] + 5, first_row, calls["PAD"]["bbox"][2] + 22, first_row + 12))
    assert len(flag.getcolors(maxcolors=4096) or []) > 8


def test_a_mission_without_an_icon_keeps_its_text_on_the_columns_line():
    _draw, calls = _fact_grid(mission_type="Unknown")
    assert calls["TBD"]["xy"][0] == calls["MISSION"]["xy"][0] == calls["WINDOW"]["xy"][0]


def test_the_description_stands_beside_the_mission_and_leaves_a_forecast_its_column():
    words = "Sixty broadband satellites for the constellation's polar shell, flown from the west coast."
    _draw, calls = _fact_grid(description=words)
    lines = [call for text, call in calls.items() if text.startswith("Sixty") or text.endswith("...")
             or text.endswith("coast.")]
    assert lines and all(call["xy"][0] == lines[0]["xy"][0] for call in lines)
    assert lines[0]["xy"][0] > calls["COMMS"]["bbox"][2]
    assert max(call["bbox"][2] for call in lines) <= 444
    # Without a forecast the description has the rest of the row; the world's count stays out.
    assert "WEATHER" not in calls and "WORLD" not in calls

    _draw, calls = _fact_grid(description=words, weather_go=80)
    lines = [call for text, call in calls.items() if text.startswith("Sixty") or text.endswith("...")]
    assert calls["80% GO"]["xy"][0] == calls["WEATHER"]["xy"][0] > max(call["bbox"][2] for call in lines)
    # The forecast's icon starts on the provider's column.
    assert calls["WEATHER"]["xy"][0] > calls["PROVIDER  #122 YTD"]["xy"][0]


def test_two_tone_icons_take_the_page_ink_and_orange():
    from plugins.orbital_signal.orbital_signal import NIGHT_PALETTE, _two_tone_icon

    icon = _two_tone_icon("pin", 48, NIGHT_PALETTE["ink"], NIGHT_PALETTE["orange"])
    solid = [pixel[:3] for pixel in getattr(icon, "get_flattened_data", icon.getdata)() if pixel[3] == 255]
    assert NIGHT_PALETTE["orange"] in solid and NIGHT_PALETTE["ink"] in solid


def _provider_cell(palette, provider_id):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    image = Image.new("RGB", (160, 40), palette["paper"])
    draw = RecordingDraw((160, 40))
    draw.image = image
    draw.delegate = ImageDraw.Draw(image)
    drawn = plugin._draw_provider_cell(image, draw, {"provider_id": provider_id, "provider_launches_year": 122},
                                       (4, 2, 140), plugin._font(9, True, None), palette, None)
    return drawn, image, draw


def test_provider_logo_sits_straight_on_the_page_and_reverses_where_it_would_vanish():
    from plugins.orbital_signal.orbital_signal import NIGHT_PALETTE

    drawn, day, draw = _provider_cell(DAY_PALETTE, 121)
    assert drawn and [call["text"] for call in draw.text_calls] == ["PROVIDER  #122 YTD"]
    # No plate behind the logo: the paper shows between its letters.
    logo_area = [day.getpixel((x, y)) for x in range(4, 144) for y in range(14, 32)]
    assert logo_area.count(DAY_PALETTE["paper"]) > len(logo_area) * 0.3
    _drawn, night, _draw = _provider_cell(NIGHT_PALETTE, 121)
    logo_pixels = {night.getpixel((x, y)) for x in range(4, 140) for y in range(14, 32)}
    assert NIGHT_PALETTE["ink"] in logo_pixels  # SpaceX's dark wordmark turns light by night
    assert _provider_cell(DAY_PALETTE, 999_999)[0] is False


def test_when_line_says_today_and_the_site_carries_its_flag():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    draw = RecordingDraw()
    launch = {"location": "Vandenberg SFB, CA, USA", "country_code": "US"}
    launch_time = NOW + timedelta(hours=1)

    plugin._draw_when_and_where(draw.image, draw, launch, launch_time, NOW, 130, 440, 230, DAY_PALETTE, None)

    texts = [call["text"] for call in draw.text_calls]
    assert texts[0].startswith("TODAY ") and texts[-1] == "VANDENBERG SFB"
    # Right after the site's name comes its flag: a small block of many colours.
    after_name = draw.text_calls[-1]["bbox"][2]
    flag_area = draw.image.crop((after_name + 2, 250, after_name + 32, 268))
    assert len(flag_area.getcolors(maxcolors=4096) or []) > 12
    draw = RecordingDraw()
    plugin._draw_when_and_where(draw.image, draw, launch, NOW + timedelta(days=1), NOW, 130, 440, 230,
                                DAY_PALETTE, None)
    assert draw.text_calls[0]["text"].startswith("TOMORROW ")


def _game_event(*, moneyline_closed=False):
    """An NBA game as Polymarket lists it: the two teams, a match-winner market and a player prop."""
    end = (NOW + timedelta(hours=3)).isoformat().replace("+00:00", "Z")
    teams = [{"name": "Heat", "alias": "Heat", "league": "nba", "abbreviation": "mia",
              "logo": "https://example.test/MIA.png", "color": "#C02060"},
             {"name": "Wizards", "alias": "Wizards", "league": "nba", "abbreviation": "was",
              "logo": "https://example.test/WAS.png", "color": "#002B5C"}]
    moneyline = {"question": "Heat vs. Wizards", "outcomes": json.dumps(["Heat", "Wizards"]),
                 "outcomePrices": json.dumps(["0", "1"] if moneyline_closed else ["0.62", "0.38"]),
                 "sportsMarketType": "moneyline", "closed": moneyline_closed, "active": True,
                 "oneDayPriceChange": 0.02, "endDate": end}
    prop = {"question": "Bam Adebayo: Assists O/U 3.5", "groupItemTitle": "Bam Adebayo: Assists O/U 3.5",
            "outcomes": json.dumps(["Yes", "No"]), "outcomePrices": json.dumps(["0.87", "0.13"]),
            "closed": False, "active": True, "endDate": end}
    return {"id": "game", "title": "Heat vs. Wizards", "endDate": end, "volume24hr": 4_800_000,
            "liquidity": 100_000, "tags": [{"label": "Sports"}, {"label": "NBA"}], "teams": teams,
            "sport": {"name": "NBA", "image": "https://example.test/nba.png"},
            "icon": "https://example.test/basketball.png", "markets": [moneyline, prop]}


def test_a_game_market_leads_with_its_match_winner_and_its_teams_marks():
    row = normalize_market_events([_game_event()], now=NOW)[0]

    assert (row["leader"], row["probability"], row["final"]) == ("Heat", 0.62, False)
    assert (row["league"], row["league_icon"]) == ("NBA", "https://example.test/nba.png")
    # NBA sides take the team's own ESPN logo (ESPN's code for Washington is wsh); Polymarket's stays as fallback.
    heat, wizards = row["teams"]
    assert heat["logo"].endswith("/nba/500/mia.png") and heat["fallback_logo"] == "https://example.test/MIA.png"
    assert wizards["logo"].endswith("/nba/500/wsh.png")


def test_a_finished_game_shows_its_winner_not_a_player_prop():
    row = normalize_market_events([_game_event(moneyline_closed=True)], now=NOW)[0]

    assert (row["leader"], row["probability"], row["final"]) == ("Wizards", 1.0, True)


def test_the_market_columns_draw_cached_team_marks_and_polymarket_logo(tmp_path):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    namespace = plugin._mark_namespace()
    keys = []
    for colour in ((200, 30, 60), (0, 40, 90)):
        logo = Image.new("RGBA", (60, 60), (0, 0, 0, 0))
        ImageDraw.Draw(logo).ellipse((5, 5, 55, 55), fill=(*colour, 255))
        buffer = BytesIO()
        logo.save(buffer, format="PNG")
        key = launch_photo_module.photo_cache_key(f"https://example.test/{colour}.png")
        namespace.put_bytes(key, buffer.getvalue(), suffix=".png")
        keys.append(key)
    row = normalize_market_events([_game_event()], now=NOW)[0]
    row["teams"] = [dict(team, mark=key) for team, key in zip(row["teams"], keys)]
    image = Image.new("RGB", (800, 480), DAY_PALETTE["paper"])
    draw = ImageDraw.Draw(image)

    plugin._draw_markets(draw, (462, 58, 800, 448), [row], DAY_PALETTE, None, image=image)

    # The Heat's red logo stands left of VS, the Wizards' navy one right of it.
    def colours(box):
        return {colour for _count, colour in image.crop(box).getcolors(1 << 20)}

    assert (200, 30, 60) in colours((462, 100, 560, 140))
    assert (0, 40, 90) in colours((560, 100, 640, 140))
    # The monochrome wordmark stays foreground ink over a quiet brand-blue wash.
    assert (14, 34, 71) in colours((477, 68, 640, 98))


@pytest.mark.parametrize("palette", [DAY_PALETTE, NIGHT_PALETTE], ids=["day", "night"])
@pytest.mark.parametrize("change", [0.205, 1.0, -1.0])
def test_league_badge_and_daily_move_stay_inside_their_market_column(monkeypatch, palette, change):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    mark = Image.new("RGBA", (14, 14), (0, 40, 90, 255))
    monkeypatch.setattr(plugin, "_market_mark", lambda *_args: mark)
    image = Image.new("RGB", (800, 480), palette["paper"])
    draw = ImageDraw.Draw(image)
    column_width = (800 - LAUNCH_SPLIT_X - 24) / 3
    center = LAUNCH_SPLIT_X + 12 + column_width * 2.5
    content_width = column_width - 8

    plugin._draw_league_tag(
        draw, {"category": "SPORT", "league": "NFL", "league_mark": "nfl", "change_24h": change},
        center, content_width, 246, palette, DEFAULT_FONT, image,
    )

    # The source mark, league name and move all keep their margin from the separator/page edge.
    bounds = ImageChops.difference(image, Image.new("RGB", image.size, palette["paper"])).getbbox()
    assert bounds[0] >= round(center - content_width / 2)
    assert bounds[2] <= round(center + content_width / 2) + 1


@pytest.mark.parametrize("palette", [DAY_PALETTE, NIGHT_PALETTE], ids=["day", "night"])
def test_dark_source_league_mark_keeps_its_colour_on_a_light_backplate(monkeypatch, palette):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    source_colour = (0, 40, 90)
    mark = Image.new("RGBA", (14, 14), (*source_colour, 255))
    monkeypatch.setattr(plugin, "_market_mark", lambda *_args: mark)
    image = Image.new("RGB", (200, 60), palette["paper"])
    draw = ImageDraw.Draw(image)

    plugin._draw_league_tag(
        draw, {"category": "SPORT", "league": "NFL", "league_mark": "nfl", "change_24h": 0.205},
        100, 97, 20, palette, DEFAULT_FONT, image,
    )

    left = next(x for x in range(image.width) if image.getpixel((x, 20)) == palette["orange"])
    # A coloured provider icon stays readable in both themes, without tinting its original ink.
    assert min(image.getpixel((left + 1, 21))) >= 230
    assert image.getpixel((left + 9, 29)) == source_colour


@pytest.mark.parametrize(("title", "name"), [
    ("Fed Decision in December?", "FED"),
    ("Who will Trump nominate as Fed Chair?", "FED"),
    ("FOMC cuts rates in January?", "FED"),
    ("What price will Bitcoin hit in November?", "BTC"),
    ("What price will Ethereum hit in November?", "ETH"),
    ("Republican Presidential Nominee 2028", "GOP"),
    ("Democratic Presidential Nominee 2028", "DEM"),
    # A word that only starts like a subject's name is not it.
    ("FedEx beats earnings?", None),
    # A title that names two subjects, or none, takes no mark.
    ("Will Democrats or Republicans win the House?", None),
    ("Presidential Election Winner 2028", None),
    ("", None),
])
def test_a_market_takes_the_mark_of_the_one_subject_its_title_names(title, name):
    from plugins.orbital_signal import orbital_signal as module

    mark, found = module._topic_mark(title, 14)
    assert found == name and (mark is None) == (name is None)
    if mark is not None:
        assert max(mark.size) == 14 and mark.getchannel("A").getextrema()[1] == 255


def test_every_topic_mark_is_at_hand_with_its_record():
    from plugins.orbital_signal import orbital_signal as module

    own = json.loads((module.TOPIC_MARK_DIR / "topics.source.json").read_text(encoding="utf-8"))["logos"]
    shared = json.loads((module.SOURCE_LOGO_DIR / "source_logos.source.json").read_text(encoding="utf-8"))["logos"]
    keys = {key for _pattern, key, _name in module.TOPIC_MARKS}
    assert module.SHARED_TOPIC_MARKS <= keys
    for key in keys:
        folder, record = ((module.SOURCE_LOGO_DIR, shared) if key in module.SHARED_TOPIC_MARKS
                          else (module.TOPIC_MARK_DIR, own))
        data = (folder / f"{key}.png").read_bytes()
        assert hashlib.sha256(data).hexdigest() == record[key]["sha256"], key
    # The page's own folder holds only the marks its table names.
    assert {path.stem for path in module.TOPIC_MARK_DIR.glob("*.png")} == keys - module.SHARED_TOPIC_MARKS == set(own)


@pytest.mark.parametrize("palette", [DAY_PALETTE, NIGHT_PALETTE], ids=["day", "night"])
def test_a_market_without_a_league_is_tagged_by_its_subjects_mark_and_short_name(palette):
    from plugins.orbital_signal.market_style import market_palette

    plugin = OrbitalSignal({"id": PLUGIN_ID})
    palette = market_palette(palette)
    column = (800 - LAUNCH_SPLIT_X - 24) / 3

    def tag(market):
        draw = RecordingDraw()
        draw.image.paste(palette["paper"], (0, 0, 800, 480))
        plugin._draw_league_tag(draw, market, 400, column - 8, 246, palette, DEFAULT_FONT, draw.image)
        bounds = ImageChops.difference(draw.image, Image.new("RGB", draw.image.size, palette["paper"])).getbbox()
        return [call["text"] for call in draw.text_calls], bounds, draw.image

    # The Fed's seal leads the tag and names it FED, as a league's icon and name would.
    texts, bounds, image = tag({"title": "Fed Decision in December?", "category": "ECONOMY", "change_24h": 0.03})
    assert texts == ["FED", "+3.0%"]
    assert bounds[0] >= round(400 - (column - 8) / 2) and bounds[2] <= round(400 + (column - 8) / 2) + 1
    # The seal sits on the light square every tag icon gets, in its own greys.
    assert image.getpixel((bounds[0] + 1, 247)) == (255, 252, 244)
    # A market that names no subject keeps its category alone, in full.
    texts, plain_bounds, _image = tag({"title": "Presidential Election Winner 2028", "category": "POLITICS",
                                       "change_24h": 0.0})
    assert texts == ["POLITICS", "+0.0%"]
    # A game keeps its league's name even when its icon is not at hand: no subject mark stands in.
    texts, _bounds, _image = tag({"title": "Republican Open: Final", "category": "SPORT", "league": "ATP",
                                  "league_mark": "missing", "change_24h": 0.1})
    assert texts == ["ATP", "+10.0%"]


def _matchup_texts(monkeypatch, teams, palette):
    from plugins.orbital_signal.market_style import market_palette

    plugin = OrbitalSignal({"id": PLUGIN_ID})
    monkeypatch.setattr(plugin, "_market_mark", lambda *_args: Image.new("RGBA", (15, 15), (0, 40, 90, 255)))
    palette = market_palette(palette)
    image = Image.new("RGB", (120, 60), palette["paper"])
    draw = ImageDraw.Draw(image)
    texts, draw_text = [], draw.text

    def record(xy, text, *args, **kwargs):
        texts.append(text)
        return draw_text(xy, text, *args, **kwargs)

    monkeypatch.setattr(draw, "text", record)
    plugin._draw_matchup(draw, image, teams, 60, 97, 5, palette, DEFAULT_FONT)
    return texts, image


def test_matchup_reads_as_two_crested_rows_with_a_vs_between(monkeypatch):
    texts, image = _matchup_texts(monkeypatch, [{"alias": "Giants", "color": "#2244AC"},
                                                {"alias": "Eagles", "color": "#008282"}], DAY_PALETTE)

    assert texts == ["GIANTS", "EAGLES", "VS"]
    colours = {colour for _count, colour in image.getcolors(1 << 16)}
    assert {(0x22, 0x44, 0xAC), (0x00, 0x82, 0x82), (0, 40, 90)} <= colours  # both team bars and crests


def test_a_matchup_whose_logo_is_missing_still_reads_as_the_two_teams(monkeypatch):
    # Polymarket's Türkiye logo is a 5000 px picture the device refuses: the column used to fall
    # back to the bare question and lose the two rows.
    from plugins.orbital_signal.market_style import market_palette

    plugin = OrbitalSignal({"id": PLUGIN_ID})
    crest = Image.new("RGBA", (15, 15), (0, 40, 90, 255))
    monkeypatch.setattr(plugin, "_market_mark", lambda key, *_args, **_kwargs: crest if key else None)
    monkeypatch.setattr(plugin, "_paste_event_art", lambda *_args: None)
    palette = market_palette(DAY_PALETTE)
    image = Image.new("RGB", (140, 420), palette["paper"])
    draw = ImageDraw.Draw(image)
    texts, draw_text = [], draw.text
    monkeypatch.setattr(draw, "text", lambda xy, text, *args, **kwargs: texts.append(text) or draw_text(xy, text, *args, **kwargs))
    market = {"title": "Türkiye vs. Belgium", "category": "SPORT", "league": "UEFA NATIONS LEAGUE", "leader": "Belgium",
              "probability": 0.8, "heat": 100, "volume_24h": 1400000,
              "teams": [{"name": "Türkiye", "alias": "Türkiye", "color": "#e30a17", "mark": ""},
                        {"name": "Belgium", "alias": "Belgium", "color": "#ef3340", "mark": "belgium"}]}

    plugin._draw_market_column(draw, market, 10, 110, 0, palette, DEFAULT_FONT, image)

    assert "TÜRKIYE" in texts and "BELGIUM" in texts and texts.count("VS") == 1
    assert not any("TÜRKIYE VS" in text for text in texts)
    colours = {colour for _count, colour in image.getcolors(1 << 16)}
    # Both rows carry their team's colour bar; the one crest at hand is shown.
    assert {(0xE3, 0x0A, 0x17), (0xEF, 0x33, 0x40), (0, 40, 90)} <= colours


def test_a_long_team_name_drops_its_generic_word_before_it_is_cut(monkeypatch):
    texts, _image = _matchup_texts(monkeypatch, [{"alias": "Bilibili Gaming", "color": "#20bfdf"},
                                                 {"alias": "T1", "color": "#c41c35"}], DAY_PALETTE)

    assert texts[:2] == ["BILIBILI", "T1"]


def test_night_matchup_crests_go_on_as_they_are_without_a_ring(monkeypatch):
    from plugins.orbital_signal.market_style import market_palette

    _texts, image = _matchup_texts(monkeypatch, [{"alias": "Giants", "color": "#2244AC"},
                                                 {"alias": "Eagles", "color": "#008282"}], NIGHT_PALETTE)

    night = market_palette(NIGHT_PALETTE)
    crest = [(x, y) for x in range(image.width) for y in range(image.height)
             if image.getpixel((x, y)) == (0, 40, 90)]
    left = min(x for x, _y in crest)
    row = next(y for x, y in crest if x == left)
    # Straight from the crest to the night paper: no light contour in the pixel beside it.
    assert image.getpixel((left - 1, row)) != tuple(night["ink"][:3])


def _event_art(tmp_path, art):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    buffer = BytesIO()
    art.save(buffer, format="PNG")
    key = launch_photo_module.photo_cache_key("https://example.test/event.png")
    plugin._mark_namespace().put_bytes(key, buffer.getvalue(), suffix=".png")
    return plugin, key


def test_event_art_on_a_flat_ground_stands_on_the_page_without_it(tmp_path):
    # A logo or a studio portrait on one colour: the ground goes, so no light block sits on the
    # night page; what stands on it keeps its colours.
    art = Image.new("RGBA", (220, 220), (255, 255, 255, 255))
    ImageDraw.Draw(art).ellipse((50, 20, 170, 140), fill=(200, 30, 40, 255))
    plugin, key = _event_art(tmp_path, art)
    night = (12, 18, 30)
    image = Image.new("RGB", (200, 200), night)
    box = (10, 20, 110, 20 + ART_H)

    plugin._paste_event_art(image, key, box, {**DAY_PALETTE, "paper": night})

    colours = set(image.crop(box).get_flattened_data())
    assert (200, 30, 40) in colours and (255, 255, 255) not in colours
    # Nothing as light as the old ground is left anywhere in the box, and its corners are the page.
    assert max(sum(colour) for colour in colours) < 600
    assert image.getpixel((11, 21)) == night and image.getpixel((109, 21)) == night
    # The figure is contained whole and centred, not cover-cropped: it clears both sides.
    reds = [x for x in range(box[0], box[2]) if image.getpixel((x, 50)) == (200, 30, 40)]
    assert reds and box[0] + 4 <= min(reds) and max(reds) <= box[2] - 4
    assert abs((min(reds) + max(reds)) / 2 - (box[0] + box[2]) / 2) <= 2


def test_event_art_that_is_a_photograph_fills_its_column_from_side_to_side(tmp_path):
    # A photo's edge is not one colour: it keeps its frame and is cut straight at both sides, its
    # first and last pixel columns as strong as its middle; only its foot thins out.
    art = Image.new("RGBA", (220, 220))
    art.putdata([(40 + x * 60 // 219, 30, 90, 255) for _y in range(220) for x in range(220)])
    plugin, key = _event_art(tmp_path, art)
    paper = DAY_PALETTE["paper"]
    image = Image.new("RGB", (200, 200), paper)
    box = (10, 20, 110, 20 + ART_H)

    plugin._paste_event_art(image, key, box, DAY_PALETTE)

    # Above the foot's fade every pixel of the row is the photo's own, edge pixels included.
    for y in (20, 30, 20 + round(ART_H * (1 - ART_FADE)) - 1):
        row = [image.getpixel((x, y)) for x in range(box[0], box[2])]
        assert all(green == 30 and blue == 90 for _red, green, blue in row)
        assert row[0][0] <= 50 and row[-1][0] >= 90
    # Nothing is painted outside the box.
    assert image.getpixel((9, 30)) == paper and image.getpixel((110, 30)) == paper


def test_event_art_fades_into_the_paper_at_its_foot(tmp_path):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    art = Image.new("RGBA", (220, 220), (30, 120, 200, 255))
    buffer = BytesIO()
    art.save(buffer, format="PNG")
    key = launch_photo_module.photo_cache_key("https://example.test/event.png")
    plugin._mark_namespace().put_bytes(key, buffer.getvalue(), suffix=".png")
    image = Image.new("RGB", (200, 200), DAY_PALETTE["paper"])

    plugin._paste_event_art(image, key, (10, 20, 110, 20 + ART_H), DAY_PALETTE)

    # The art keeps its own colour above its fade, thins out through it and ends on the paper.
    assert image.getpixel((60, 22)) == (30, 120, 200)
    middle = image.getpixel((60, 20 + round(ART_H * (1 - ART_FADE / 2))))
    assert middle not in {(30, 120, 200), DAY_PALETTE["paper"]}
    assert image.getpixel((60, 20 + ART_H - 1)) == DAY_PALETTE["paper"]


def test_a_market_keeps_its_leaders_own_picture_and_encodes_upload_urls():
    event = {
        "id": "e1", "title": "Serbia Parliamentary Election Winner", "volume24hr": 900000,
        "endDate": (NOW + timedelta(days=3)).isoformat(),
        "image": "https://polymarket-upload.s3.amazonaws.com/serbia flag.png",
        "icon": "https://polymarket-upload.s3.amazonaws.com/serbia flag.png",
        "markets": [
            {"groupItemTitle": "Student List", "outcomes": '["Yes", "No"]', "outcomePrices": '["0.6", "0.4"]',
             "image": "https://polymarket-upload.s3.amazonaws.com/students list.png"},
            {"groupItemTitle": "SNS", "outcomes": '["Yes", "No"]', "outcomePrices": '["0.3", "0.7"]',
             "image": "https://polymarket-upload.s3.amazonaws.com/serbia flag.png"},
        ],
    }

    [row] = normalize_market_events([event], now=NOW)

    assert row["leader"] == "Student List"
    assert row["leader_image"] == "https://polymarket-upload.s3.amazonaws.com/students%20list.png"
    assert row["event_image"] == "https://polymarket-upload.s3.amazonaws.com/serbia%20flag.png"
    # An option showing only the event's own art has no picture of its own.
    event["markets"][0]["image"] = event["image"]
    assert normalize_market_events([event], now=NOW)[0]["leader_image"] == ""


def test_a_leader_portrait_comes_from_a_persons_wikipedia_page_only(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    monkeypatch.setattr(plugin, "_cache_dir", lambda create=True: tmp_path)
    summaries = {
        "Harry_Kane": {"type": "standard", "description": "English footballer (born 1993)",
                       "thumbnail": {"source": "https://upload.wikimedia.org/kane.jpg"}},
        "Texas_Longhorns": {"type": "standard", "description": "Athletic teams of the University of Texas",
                            "thumbnail": {"source": "https://upload.wikimedia.org/longhorn.png"}},
    }
    calls = []

    class Session:
        def get(self, url, headers=None, timeout=None):
            calls.append(url)
            key = url.rsplit("/", 1)[-1]
            body = summaries.get(key)
            return SimpleNamespace(status_code=200 if body else 404, json=lambda: body or {})

    monkeypatch.setattr("plugins.orbital_signal.orbital_signal.get_http_session", lambda: Session())

    assert plugin._leader_portrait_url("Harry Kane") == "https://upload.wikimedia.org/kane.jpg"
    assert plugin._leader_portrait_url("Texas Longhorns") == ""
    assert plugin._leader_portrait_url("Nobody Here") == ""
    assert plugin._leader_portrait_url("Yes") == ""  # one word: never looked up
    calls.clear()
    # Answers, misses included, are remembered.
    assert plugin._leader_portrait_url("Harry Kane") == "https://upload.wikimedia.org/kane.jpg"
    assert plugin._leader_portrait_url("Nobody Here") == "" and calls == []


def test_a_refused_portrait_lookup_is_asked_again(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    monkeypatch.setattr(plugin, "_cache_dir", lambda create=True: tmp_path)
    statuses = [429, 503, 200]
    body = {"type": "standard", "description": "English footballer (born 1993)",
            "thumbnail": {"source": "https://upload.wikimedia.org/kane.jpg"}}

    class Session:
        def get(self, url, headers=None, timeout=None):
            return SimpleNamespace(status_code=statuses.pop(0), json=lambda: body)

    monkeypatch.setattr("plugins.orbital_signal.orbital_signal.get_http_session", lambda: Session())

    # A rate limit or a server error is not an answer: nothing is remembered.
    assert plugin._leader_portrait_url("Harry Kane") == ""
    assert plugin._leader_portrait_url("Harry Kane") == ""
    assert plugin._leader_portrait_url("Harry Kane") == "https://upload.wikimedia.org/kane.jpg"
    assert statuses == []


def test_the_heat_dial_fills_to_the_probability_in_its_heat_colour():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    image = Image.new("RGB", (200, 120), DAY_PALETTE["paper"])
    color = DAY_PALETTE["red"]

    plugin._draw_gauge(ImageDraw.Draw(image), (100, 80), 40, 0.25, color, DAY_PALETTE, image)

    # The value arc starts at the left end (lit) and the far right of the track stays a pale tint.
    left = image.getpixel((100 - 36, 80))
    right = image.getpixel((100 + 36, 78))
    assert sum(abs(a - b) for a, b in zip(left, color)) < 60
    assert right != color and sum(right) > sum(color)


def test_the_market_art_spans_the_panel_edge_to_edge(monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    boxes = []
    monkeypatch.setattr(plugin, "_paste_event_art", lambda image, key, box, palette: boxes.append(box))
    image = Image.new("RGB", (800, 480), DAY_PALETTE["paper"])
    markets = plugin._fixture_payload(NOW)["markets"][:3]
    plugin._draw_markets(ImageDraw.Draw(image), (462, 58, 800, 448), markets, DAY_PALETTE, None, image=image)

    assert len(boxes) == 3
    # The pictures start just inside the panel's rule and end on its right edge, a pixel apart.
    assert boxes[0][0] == 463 and boxes[-1][2] == 800
    assert all(right + 1 == following[0] for (_l, _t, right, _b), following in zip(boxes, boxes[1:]))
    assert len({box[2] - box[0] for box in boxes}) <= 2


def test_space_news_skips_apod_and_stale_stories_newest_first():
    from plugins.orbital_signal.sources import normalize_news

    now = datetime(2026, 10, 30, 6, 0, tzinfo=timezone.utc)
    payload = {"results": [
        {"title": "APOD: 2026 October 30 - Haunting the Cepheus Flare", "news_site": "NASA",
         "published_at": "2026-10-30T04:05:00Z"},
        {"title": "Older story", "news_site": "SpaceNews", "published_at": "2026-10-20T04:05:00Z"},
        {"title": "As it happened:  spacewalkers install new solar array", "news_site": "Spaceflight Now",
         "published_at": "2026-10-29T23:45:33Z"},
        {"title": "Vega Island Frozen in Fright", "news_site": "NASA", "published_at": "2026-10-30T04:01:00Z"},
        {"title": "", "news_site": "ESA", "published_at": "2026-10-30T04:01:00Z"}]}

    rows = normalize_news(payload, now=now)

    assert [(row["site"], row["title"]) for row in rows] == [
        ("NASA", "Vega Island Frozen in Fright"),
        ("Spaceflight Now", "As it happened: spacewalkers install new solar array")]
    assert OrbitalSignal._valid_news(rows[0]) and not OrbitalSignal._valid_news({"title": "x"})


@pytest.fixture(autouse=True)
def _no_space_news(monkeypatch):
    """The footer headline's feed stays offline unless a test gives it stories."""
    monkeypatch.setattr("plugins.orbital_signal.orbital_signal.fetch_space_news", lambda now=None: [])


def test_the_headline_rides_along_without_touching_the_page_state(tmp_path, monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    story = {"title": "Spacewalkers install new solar array", "site": "Spaceflight Now",
             "published_at": (NOW - timedelta(hours=2)).isoformat()}
    monkeypatch.setattr("plugins.orbital_signal.orbital_signal.fetch_launches",
                        lambda now=None: normalize_launches(launch_payload(), now=NOW))
    monkeypatch.setattr("plugins.orbital_signal.orbital_signal.fetch_market_events",
                        lambda now=None: normalize_market_events(market_payload(), now=NOW))
    monkeypatch.setattr("plugins.orbital_signal.orbital_signal.fetch_space_news", lambda now=None: [story])

    payload = plugin._payload({}, FakeDeviceConfig(), NOW)

    assert payload["news"] == [story]
    assert set(payload["status"]["sources"]) == {"launches", "markets"}
    assert plugin._valid_aggregate_payload(payload)


def test_the_markets_lie_on_their_own_doodles_split_by_hairlines(monkeypatch):
    import hashlib

    from plugins.orbital_signal import orbital_signal as module

    record = json.loads((module.MARKET_DOODLES.parent / "doodles.source.json").read_text(encoding="utf-8"))
    assert record["assets"]["markets.png"]["sha256"] == hashlib.sha256(module.MARKET_DOODLES.read_bytes()).hexdigest()
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    payload = plugin._fixture_payload(NOW)
    left, top, right, bottom = plugin._panel_boxes(800, 480)["markets"]
    page = plugin._render_page((800, 480), payload, {}, NOW)
    monkeypatch.setattr(module, "MARKET_DOODLES", module.MARKET_DOODLES.with_name("missing.png"))
    plain = plugin._render_page((800, 480), payload, {}, NOW)

    panel = (left, top + module.ART_TOP, right, bottom)
    assert page.crop(panel).tobytes() != plain.crop(panel).tobytes()
    # No card under a market: a hairline in the panel's rule runs between neighbours from the art's
    # top to the facts' foot, and the paper beside it is the panel's own.
    palette = module.market_palette(DAY_PALETTE)
    art_w = (right - left - 1) / 3
    for index in (1, 2):
        x = round(left + 1 + index * art_w)
        for y in (top + module.ART_TOP + 2, top + module.QUESTION_TOP + 60, top + module.MARKET_COLUMNS_HEIGHT):
            assert plain.getpixel((x, y)) == palette["rule"]
    assert plain.getpixel((round(left + 12) + 3, top + module.QUESTION_TOP + 60)) == palette["paper"]


def _ll2_events():
    return {"results": [
        {"id": 1567, "name": "US EVA-101", "type": {"id": 3, "name": "EVA"}, "date": "2026-07-19T12:00:00Z",
         "date_precision": {"name": "Day"}, "location": "International Space Station", "webcast_live": False},
        {"id": 1, "name": "Mission briefing", "type": {"name": "Press Event"}, "date": "2026-07-18T12:00:00Z",
         "date_precision": {"name": "Hour"}, "location": "Houston"},
        {"id": 2, "name": "BepiColombo Mercury Orbit Insertion", "type": {"name": "Orbital Insertion"},
         "date": "2026-07-30T00:00:00Z", "date_precision": {"name": "Month"}, "location": "Mercury"},
        {"id": 3, "name": "Crew Dragon Docking", "type": {"name": "Docking"}, "date": "2026-07-18T08:30:00Z",
         "date_precision": {"name": "Minute"}, "location": "International Space Station"},
        {"id": 4, "name": "Far flyby", "type": {"name": "Flyby"}, "date": "2026-09-30T00:00:00Z",
         "date_precision": {"name": "Day"}, "location": "Venus"},
    ]}


def _ll2_previous():
    return {"results": [
        {"id": "a", "name": "Kinetica 2 | SpaceSail", "status": {"id": 1, "abbrev": "Go"}, "net": "2026-07-17T21:00:00Z"},
        {"id": "b", "name": "Electron | iQPS Launch 9", "status": {"id": 3, "abbrev": "Success"},
         "net": "2026-07-17T09:20:00Z"},
        {"id": "c", "name": "Falcon 9 Block 5 | Starlink Group 15-18", "status": {"id": 4, "abbrev": "Failure"},
         "net": "2026-07-14T04:04:34Z"},
    ]}


SPACEWALK = {"id": "1", "name": "US EVA-101", "label": "SPACEWALK", "date": "2026-07-19T12:00:00+00:00",
             "precision": "day", "location": "International Space Station"}
RESULTS = [
    {"id": "b", "rocket": "Electron", "mission": "iQPS", "net": "2026-07-17T09:20:00+00:00", "result": "success"},
    {"id": "c", "rocket": "Falcon 9 Block 5", "mission": "Starlink", "net": "2026-07-14T04:04:34+00:00",
     "result": "failure"},
]


def test_events_keep_dated_spaceflight_events_and_drop_briefings():
    from plugins.orbital_signal.sources import normalize_events

    rows = normalize_events(_ll2_events(), now=NOW)

    assert [(row["name"], row["label"], row["precision"]) for row in rows] == [
        ("Crew Dragon Docking", "DOCKING", "minute"), ("US EVA-101", "SPACEWALK", "day")]
    assert rows[1]["location"] == "International Space Station"


def test_latest_results_keep_final_states_newest_first():
    from plugins.orbital_signal.sources import normalize_previous

    rows = normalize_previous(_ll2_previous(), now=NOW)

    assert [(row["rocket"], row["mission"], row["result"]) for row in rows] == [
        ("Electron", "iQPS Launch 9", "success"), ("Falcon 9 Block 5", "Starlink Group 15-18", "failure")]


def test_launches_carry_the_mission_description():
    payload = launch_payload()
    payload["results"][0]["mission"]["description"] = "  First orbital flight of\n Skyroot Aerospace's   Vikram-I.  "

    rows = normalize_launches(payload, now=NOW)

    assert rows[0]["description"] == "First orbital flight of Skyroot Aerospace's Vikram-I."
    assert rows[1]["description"] == ""


def test_events_and_results_are_fetched_on_slower_schedules(tmp_path, monkeypatch):
    from plugins.orbital_signal import orbital_signal as module
    from plugins.orbital_signal.sources import EVENTS_URL, PREVIOUS_URL, fetch_previous_launches, fetch_space_events

    events_session, previous_session = RecordingSession(_ll2_events()), RecordingSession(_ll2_previous())
    assert fetch_space_events(session=events_session, now=NOW)[0]["label"] == "DOCKING"
    assert fetch_previous_launches(session=previous_session, now=NOW)[0]["rocket"] == "Electron"
    assert events_session.calls[0][0] == EVENTS_URL and events_session.calls[0][1]["params"]["mode"] == "list"
    assert previous_session.calls[0][0] == PREVIOUS_URL and previous_session.calls[0][1]["params"]["limit"] == 4

    plugin = OrbitalSignal({"id": PLUGIN_ID})
    plugin._cache_dir = lambda create=True: tmp_path / "cache"
    calls = []
    monkeypatch.setattr(module, "fetch_launches", lambda now=None: normalize_launches(launch_payload(), now=NOW))
    monkeypatch.setattr(module, "fetch_market_events",
                        lambda now=None: normalize_market_events(market_payload(), now=NOW))
    monkeypatch.setattr(module, "fetch_space_news", lambda now=None: [])
    monkeypatch.setattr(module, "fetch_space_events", lambda now=None: calls.append("events") or [SPACEWALK])
    monkeypatch.setattr(module, "fetch_previous_launches", lambda now=None: calls.append("previous") or RESULTS[:1])

    payload = plugin._payload({}, FakeDeviceConfig(), NOW)
    assert payload["events"][0]["label"] == "SPACEWALK" and payload["previous"][0]["result"] == "success"
    # An hour later the launches refresh, but the events (4 h) and results (2 h) stay cached.
    plugin._payload({}, FakeDeviceConfig(), NOW + timedelta(minutes=61))
    assert calls == ["events", "previous"]
    plugin._payload({}, FakeDeviceConfig(), NOW + timedelta(minutes=125))
    assert calls == ["events", "previous", "previous"]
    # The garnish never changes the page's data state.
    assert set(payload["status"]["sources"]) == {"launches", "markets"}


def test_page_shows_the_description_event_stop_and_latest_results(monkeypatch):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    launches = normalize_launches(launch_payload(), now=NOW)
    launches[0]["description"] = "First orbital flight of the Vikram-I small launcher from Sriharikota."
    payload = {**plugin._fixture_payload(NOW), "launches": launches, "events": [SPACEWALK], "previous": RESULTS}
    drawn = []
    original = ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    image = plugin._render_page((800, 480), payload, {"themeMode": "night"}, NOW)

    assert image.size == (800, 480)
    text = " ".join(drawn)
    # The launch panel sets its digits in their own face, so "US EVA-101" is drawn in two runs.
    for expected in ("SPACEWALK", "US EVA-", "ISS", "LAST", "ELECTRON 12H", "FALCON 9 3D", "First orbital"):
        assert expected in text, expected
    assert "GLOBAL LAUNCHES / CROWD ODDS" not in drawn

    plain = {**payload, "events": [], "previous": [], "launches": [dict(row, description="") for row in launches]}
    drawn.clear()
    plugin._render_page((800, 480), plain, {"themeMode": "day"}, NOW)
    assert "GLOBAL LAUNCHES / CROWD ODDS" in drawn and "SPACEWALK" not in drawn


def test_a_launch_keeps_how_finely_its_time_is_known():
    payload = launch_payload()
    payload["results"][0]["net_precision"] = {"id": 5, "name": "Day", "abbrev": "DAY"}
    payload["results"][1]["net_precision"] = {"id": 1, "name": "Minute"}

    rows = normalize_launches(payload, now=NOW)

    assert [row["precision"] for row in rows[:2]] == ["day", ""]
    assert [sources.net_precision({"name": name}) for name in ("Hour", "Month", "Quarter 1", "Half 2", "Year", "Fiscal Year")] == [
        "", "month", "q1", "h2", "year", "year"]
    assert sources.net_precision(None) == ""


def test_a_launch_known_only_to_the_day_is_dated_without_a_clock_time():
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    # 06:00 UTC on the 19th is the evening of the 18th in Pacific time: the date stays the one given.
    net = datetime(2026, 7, 19, 6, 0, tzinfo=timezone.utc)
    pacific_now = NOW.astimezone(timezone(timedelta(hours=-7), "PDT"))
    launch = {"location": "Plesetsk Cosmodrome, Russia", "country_code": "RU", "precision": "day"}

    draw = RecordingDraw()
    plugin._draw_when_and_where(draw.image, draw, launch, net, pacific_now, 130, 440, 230, DAY_PALETTE, None)
    texts = [call["text"] for call in draw.text_calls]
    assert texts[:2] == ["SUN 19 JUL", "TIME TBD"] and not any(":" in text for text in texts)

    assert plugin._countdown_units(NOW, net, "day") == (("02", "D"), ("--", "H"))
    assert plugin._countdown_units(NOW, net, "month") == (("--", "D"), ("--", "H"))
    assert plugin._countdown_units(NOW, net, "") == (("01", "D"), ("08", "H"))
    assert [sources.coarse_date_label(net, precision) for precision in ("day", "month", "q3", "year", "", "minute")] == [
        "SUN 19 JUL", "JUL 2026", "Q3 2026", "2026", "", ""]

    exact = {"id": "a", "name": "Falcon 9 | A", "net": (NOW + timedelta(hours=2)).isoformat(), "rocket": "Falcon 9",
             "mission": "A", "status": "GO"}
    dated = {"id": "b", "name": "Angara 1.2 | B", "net": net.isoformat(), "rocket": "Angara 1.2", "mission": "B",
             "status": "GO", "precision": "day"}
    month = {"id": "c", "name": "Vega C | C", "net": (net + timedelta(days=9)).isoformat(), "rocket": "Vega C",
             "mission": "C", "status": "TBD", "precision": "month"}
    draw = RecordingDraw()
    plugin._draw_timeline(draw, (16, 356, 444, 442), [exact, dated, month], pacific_now, DAY_PALETTE, None)
    texts = [call["text"] for call in draw.text_calls]
    assert "SUN 19 JUL" in texts and "JUL 2026" in texts
    # No gap is printed to or from a launch without an exact time.
    assert not any(text.startswith("+") for text in texts)


@pytest.mark.parametrize("end, shown", [
    ("2028-01-31T04:59:00Z", "JAN 2028"), ("2027-01-01T05:00:00Z", "31 DEC"), ("2026-12-25T18:00:00Z", "25 DEC")])
def test_a_market_ends_on_the_pages_own_day_and_a_far_one_says_its_year(end, shown):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    market = {**plugin._fixture_payload(NOW)["markets"][0], "end_date": end, "final": False}
    draw = RecordingDraw()

    plugin._draw_markets(draw, (LAUNCH_SPLIT_X, 58, 800, 448), [market], DAY_PALETTE, None,
                         now=datetime(2026, 12, 22, 8, 33, tzinfo=ZoneInfo("America/Los_Angeles")))

    # The row's value is drawn before its label.
    texts = [call["text"] for call in draw.text_calls]
    assert texts[texts.index("ENDS") - 1] == shown


@pytest.mark.parametrize("league, name", [("DOTA 2", "DOTA"), ("COUNTER-STRIKE", "CS2"), ("VALORANT", "VAL"),
                                          ("LEAGUE OF LEGENDS", "LOL")])
def test_esports_leagues_go_by_their_short_names_or_their_icon_alone(monkeypatch, league, name):
    plugin = OrbitalSignal({"id": PLUGIN_ID})
    monkeypatch.setattr(plugin, "_market_mark", lambda *_args: Image.new("RGBA", (14, 14), (0, 40, 90, 255)))
    width = (800 - LAUNCH_SPLIT_X - 24) / 3 - 8
    for change in (0.0, 0.041, -0.345, 0.125, -1.0):
        draw = RecordingDraw()
        plugin._draw_league_tag(draw, {"category": "SPORT", "league": league, "league_mark": "m", "change_24h": change},
                                600, width, 246, DAY_PALETTE, None, draw.image)
        *label, move = [call["text"] for call in draw.text_calls]
        assert label in ([name], []) and move == f"{change * 100:+.1f}%"
        assert label or change not in (0.0, 0.041)
