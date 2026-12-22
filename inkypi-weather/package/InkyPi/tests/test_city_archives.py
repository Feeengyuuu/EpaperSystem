from datetime import date
from io import BytesIO
from pathlib import Path
from random import Random
import sys
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.render_provenance import read_source_provenance  # noqa: E402
from plugins.city_archives import city_archives as archive  # noqa: E402
from plugins.city_archives.catalog import COMPARISONS, PRINTS, SF  # noqa: E402
from plugins.city_archives.render import render  # noqa: E402


def test_collection_unique_official_catalogue_ids_and_sf_selection():
    assert len(PRINTS) == len({p.record for p in PRINTS}) == len({p.url for p in PRINTS})
    assert all(p.url.startswith("https://tile.loc.gov/storage-services/service/pnp/") for p in PRINTS)
    assert all(p.record.isdigit() and p.note and p.caption and p.byline for p in PRINTS)
    assert archive.sequence("featured") == PRINTS
    assert all(p.location == SF for p in archive.sequence("classic"))
    assert set(COMPARISONS) == {p.record for p in PRINTS if "Brooklyn Bridge" in p.caption}
    assert all(p.url.startswith("https://thumb.wikimedia.org/wikipedia/commons/thumb/") for p in COMPARISONS.values())


@pytest.mark.parametrize("shape", [(640, 394), (231, 420), (640, 266)])
def test_preserves_full_scan_and_shows_day_night_chrome(shape):
    with Image.new("RGB", shape, "lime") as picture:
        args = (PRINTS[3], picture, date(2026, 12, 21), 4, len(PRINTS))
        with render(*args) as day, render(*args, night=True) as night:
            assert day.size == night.size == (800, 480)
            assert day.getpixel((799, 479)) != night.getpixel((799, 479))
            assert day.getpixel((171, 220)) == night.getpixel((171, 220)) == (0, 255, 0)
            # Retain the original aspect and show at least 90% of the largest
            # uncropped reproduction that could fit on an empty screen.
            bounds = ImageChops.subtract(day.getchannel("G"), day.getchannel("R")).point(
                lambda g: 255 if g == 255 else 0).getbbox()
            x0, y0, x1, y1 = bounds
            scale = min(800 / shape[0], 480 / shape[1])
            assert x1 - x0 >= shape[0] * scale * .90
            assert y1 - y0 >= shape[1] * scale * .90


@pytest.mark.parametrize("night", [False, True])
def test_market_street_full_print_and_transparent_library_mark(night):
    with Image.new("RGB", (1024, 630), "lime") as picture:
        with render(PRINTS[3], picture, date(2026, 12, 21), 4, 24, night) as page:
            assert page.getchannel("G").histogram()[255] > 315000
            assert page.getpixel((795, 476)) == page.getpixel((701, 476))
            assert page.getpixel((795, 476)) != (255, 253, 244)


@pytest.mark.parametrize("index", [4, 16])
def test_stereo_with_verified_pair_and_missing_modern_photo(tmp_path, monkeypatch, index):
    monkeypatch.setenv("CITY_ARCHIVES_CACHE_DIR", str(tmp_path))
    plugin = archive.CityArchives({"id": "city_archives"})
    monkeypatch.setattr(plugin, "get_dimensions", lambda _: (800, 480))
    today = archive.datetime(2026, 12, 21, 12)
    today += archive.timedelta(days=(index-today.date().toordinal()) % len(PRINTS))
    monkeypatch.setattr(archive, "datetime", SimpleNamespace(now=lambda _: today))
    entry = PRINTS[index]
    modern = COMPARISONS[entry.record].url
    calls = []

    def get(method, url, **kwargs):
        calls.append(url)
        if url == modern and calls.count(modern) == 1:
            raise OSError("unavailable")
        out = BytesIO()
        if url == modern:
            # A full-resolution noisy 960x720 RGB frame exceeds the cache
            # reader's 1 MiB limit unless the plugin sizes it before storage.
            picture = Image.frombytes("RGB", (960, 720), Random(17).randbytes(960 * 720 * 3))
            picture.paste("blue", (400, 290, 630, 460))
        else:
            picture = Image.new("RGB", (640, 334), "lime")
        with picture:
            picture.save(out, "JPEG" if url == modern else "PNG")
        return SimpleNamespace(data=out.getvalue())

    monkeypatch.setattr(archive, "get_http_client", lambda: SimpleNamespace(request_bytes=get))
    settings = {"_inkypi_theme": {"mode": "day"}}
    with plugin.generate_image(settings, None) as unpaired:
        assert unpaired.getpixel((600, 240)) == (0, 255, 0)
    with plugin.generate_image(dict(settings, _theme_render_only=True), None) as offline:
        assert offline.getpixel((600, 240)) == (0, 255, 0)
    following = PRINTS[(index + 1) % len(PRINTS)].url  # tomorrow's print, kept beforehand
    assert calls == [entry.url, modern, following]
    with plugin.generate_image(settings, None) as paired:
        assert paired.getpixel((200, 240)) == (0, 255, 0)
        assert paired.getpixel((600, 240))[2] >= 250
        pixels = paired.tobytes()
    with plugin.generate_image(dict(settings, _cached_render_only=True), None) as cached:
        assert cached.tobytes() == pixels
    assert calls == [entry.url, modern, following, modern]


def test_missing_large_scan_uses_same_record_small_scan_and_offline_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("CITY_ARCHIVES_CACHE_DIR", str(tmp_path))
    plugin = archive.CityArchives({"id": "city_archives"})
    monkeypatch.setattr(plugin, "get_dimensions", lambda _: (800, 480))
    today = archive.datetime(2026, 12, 21, 12)
    monkeypatch.setattr(archive, "datetime", SimpleNamespace(now=lambda _: today))
    entry = PRINTS[today.date().toordinal() % len(PRINTS)]
    calls = []

    def get(method, url, **kwargs):
        calls.append(url)
        if url == entry.url:
            raise OSError("missing v.jpg")
        out = BytesIO()
        with Image.new("RGB", (640, 394), "lime") as picture:
            picture.save(out, "PNG")
        return SimpleNamespace(data=out.getvalue())

    monkeypatch.setattr(archive, "get_http_client", lambda: SimpleNamespace(request_bytes=get))
    settings = {"_inkypi_theme": {"mode": "day"}}
    with plugin.generate_image(settings, None) as page:
        assert read_source_provenance(page) == "live"
        pixels = page.tobytes()
    with plugin.generate_image(dict(settings, _cached_render_only=True), None) as cached:
        assert cached.tobytes() == pixels
    assert entry.url.endswith("v.jpg") and entry.small_url.endswith("r.jpg")
    assert calls[:2] == [entry.url, entry.small_url] and calls.count(entry.url) == 1


def test_the_print_changes_at_midnight_without_waiting_for_the_next_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("CITY_ARCHIVES_CACHE_DIR", str(tmp_path))
    plugin = archive.CityArchives({"id": "city_archives"})
    monkeypatch.setattr(plugin, "get_dimensions", lambda _: (800, 480))
    calls = []

    def get(method, url, **kwargs):
        calls.append(url)
        out = BytesIO()
        Image.new("RGB", (240, 180), "#638838").save(out, "PNG")
        return SimpleNamespace(data=out.getvalue())

    settings = {"_inkypi_theme": {"mode": "day"}}
    monkeypatch.setattr(archive, "get_http_client", lambda: SimpleNamespace(request_bytes=get))
    start = archive.datetime(2026, 12, 25, 12)
    monkeypatch.setattr(archive, "datetime", SimpleNamespace(now=lambda _: start))
    with pytest.raises(RuntimeError, match="馆藏"):
        plugin.generate_image(dict(settings, _theme_render_only=True), None)
    assert not calls
    with plugin.generate_image(settings, None) as live:
        assert read_source_provenance(live) == "live"
        expected = live.tobytes()
    with plugin.generate_image(dict(settings, _theme_render_only=True), None) as cached:
        assert read_source_provenance(cached) == "fresh_cache"
    first = start.date().toordinal()
    kept = [PRINTS[day % len(PRINTS)].url for day in (first, first + 1)]
    assert calls == kept
    monkeypatch.setattr(archive, "datetime", SimpleNamespace(now=lambda _: start + archive.timedelta(hours=13)))
    with plugin.generate_image(dict(settings, _cached_render_only=True), None) as following:
        assert read_source_provenance(following) == "fresh_cache"
        assert following.tobytes() != expected
        newest = following.tobytes()
    # Two days on without a refresh: the last print that was kept, marked as an old one.
    monkeypatch.setattr(archive, "datetime", SimpleNamespace(now=lambda _: start + archive.timedelta(days=2)))
    with plugin.generate_image(dict(settings, _cached_render_only=True), None) as previous:
        assert read_source_provenance(previous) == "stale_cache"
        assert previous.tobytes() == newest
    assert calls == kept


def test_tomorrows_pair_is_kept_with_its_modern_view(tmp_path, monkeypatch):
    monkeypatch.setenv("CITY_ARCHIVES_CACHE_DIR", str(tmp_path))
    plugin = archive.CityArchives({"id": "city_archives"})
    monkeypatch.setattr(plugin, "get_dimensions", lambda _: (800, 480))
    pair = next(index for index, entry in enumerate(PRINTS) if entry.record in COMPARISONS)
    now = archive.datetime(2026, 12, 21, 12)
    now += archive.timedelta(days=(pair - 1 - now.date().toordinal()) % len(PRINTS))
    monkeypatch.setattr(archive, "datetime", SimpleNamespace(now=lambda _: now))

    def get(method, url, **kwargs):
        if url == PRINTS[pair].url:
            raise OSError("missing v.jpg")
        out = BytesIO()
        Image.new("RGB", (640, 334), "blue" if url == COMPARISONS[PRINTS[pair].record].url else "lime").save(out, "PNG")
        return SimpleNamespace(data=out.getvalue())

    monkeypatch.setattr(archive, "get_http_client", lambda: SimpleNamespace(request_bytes=get))
    settings = {"_inkypi_theme": {"mode": "day"}}
    plugin.generate_image(settings, None).close()
    now += archive.timedelta(hours=13)
    with plugin.generate_image(dict(settings, _theme_render_only=True), None) as page:
        assert read_source_provenance(page) == "fresh_cache"
        assert page.getpixel((200, 240)) == (0, 255, 0) and page.getpixel((600, 240)) == (0, 0, 255)


def test_the_palest_scan_is_stretched_over_the_whole_scale():
    faint = next(entry for entry in PRINTS if entry.record == "2018704895")
    other = next(entry for entry in PRINTS if entry.record == "2018705128")
    scan = Image.linear_gradient("L").resize((231, 420)).point(lambda level: 161 + level * 39 // 255).convert("RGB")
    with scan:
        def greys(entry):
            with render(entry, scan, date(2026, 12, 29), 12, 24) as page:
                return page.crop((20, 0, 240, 480)).convert("L").getextrema()

        assert greys(faint)[0] < 20 and greys(faint)[1] > 235
        assert greys(other)[0] >= 160 and greys(other)[1] <= 201
