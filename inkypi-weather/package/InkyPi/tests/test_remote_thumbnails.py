"""Remote thumbnails: a picture still on the page outlives newcomers in its bounded cache."""

import io
import itertools
import sys
import time
from pathlib import Path

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runtime.refresh_contracts import TaskCancelled, TaskContext  # noqa: E402
from utils import remote_thumbnails  # noqa: E402
from utils.cache_manager import CacheBudget, cache_namespace_for_directory  # noqa: E402
from utils.remote_thumbnails import _key, load_thumbnails  # noqa: E402


def _png(colour):
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), colour).save(buffer, format="PNG")
    return buffer.getvalue()


class _Http:
    def __init__(self):
        self.asked = []

    def request_bytes(self, _method, url, **_kwargs):
        self.asked.append(url)
        return type("Response", (), {"data": _png((len(self.asked) * 40 % 256, 90, 120))})()


def test_a_picture_asked_for_again_is_kept_over_one_no_longer_shown(tmp_path):
    """MakerWorld's lead stayed on the page for hours while new cards came and went: its cover,
    stored first, was the cache's oldest file and the first a new card's cover pushed out, so the
    next cache-only redraw showed its placeholder."""
    budget = CacheBudget(max_age_seconds=86400, max_files=2, max_bytes=1024 * 1024)
    clock = itertools.count(1_000_000)
    namespace = cache_namespace_for_directory(tmp_path, budget)
    namespace.manager._clock = lambda: float(next(clock))
    http = _Http()
    common = {"http": http, "context": TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30),
              "safe_url": lambda url: url, "user_agent": "test", "budget": budget}
    lead, old_card, new_card = (f"https://example.test/{name}.png" for name in ("lead", "old", "new"))

    assert set(load_thumbnails([lead, old_card], tmp_path, cached_only=False, **common)) == {lead, old_card}
    # The next refresh shows the lead again beside a new card: the card no longer shown makes room.
    assert set(load_thumbnails([lead, new_card], tmp_path, cached_only=False, **common)) == {lead, new_card}
    assert http.asked == [lead, old_card, new_card]
    assert {path.name for path in tmp_path.iterdir()} == {_key(lead), _key(new_card)}
    # A later redraw from the cache alone still has both pictures on the page.
    assert set(load_thumbnails([lead, new_card], tmp_path, cached_only=True, **common)) == {lead, new_card}


def test_a_cache_only_read_touches_nothing(tmp_path):
    budget = CacheBudget(max_age_seconds=86400, max_files=4, max_bytes=1024 * 1024)
    http = _Http()
    common = {"http": http, "context": TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30),
              "safe_url": lambda url: url, "user_agent": "test", "budget": budget}
    url = "https://example.test/cover.png"
    load_thumbnails([url], tmp_path, cached_only=False, **common)
    path = tmp_path / _key(url)
    before = path.stat().st_mtime_ns
    assert set(load_thumbnails([url, "https://example.test/missing.png"], tmp_path, cached_only=True, **common)) == {url}
    assert path.stat().st_mtime_ns == before and http.asked == [url]


SVG_URL = "https://example.test/icons/Mark.svg"
SVG_MARK = (b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="20">'
            b'<rect x="2" y="4" width="6" height="12" fill="#102030"/></svg>')


class _Pages:
    """Answers each address with the bytes given for it."""

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def request_bytes(self, _method, url, **_kwargs):
        self.asked.append(url)
        return type("Response", (), {"data": self.pages[url]})()


def _asking(http, **extra):
    return {"http": http, "context": TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30),
            "safe_url": lambda url: url, "user_agent": "test", "cached_only": False, "keep_alpha": True, **extra}


def test_same_url_rechecks_by_fetch_time_even_if_the_cache_keeps_touching_it(tmp_path, monkeypatch):
    url = "https://example.test/player.png"
    clock = [1_000_000]
    monkeypatch.setattr(remote_thumbnails, "time", lambda: clock[0])
    http = _Pages({url: _png("red")})
    args = _asking(http, revalidate_seconds=3600)
    namespace = cache_namespace_for_directory(tmp_path, remote_thumbnails.BUDGET)
    namespace.manager._clock = lambda: clock[0]
    namespace.manager.access_touch_interval_seconds = 0
    with load_thumbnails([url], tmp_path, **args)[url] as first:
        assert first.getpixel((0, 0)) == (255, 0, 0, 255)
    path = tmp_path / _key(url, True)
    http.pages[url] = _png("blue")
    clock[0] += 3599
    with load_thumbnails([url], tmp_path, **args)[url] as still_fresh:
        assert still_fresh.getpixel((0, 0)) == (255, 0, 0, 255)
    assert path.stat().st_mtime == clock[0]
    clock[0] += 1
    with load_thumbnails([url, url], tmp_path, **args)[url] as changed:
        assert changed.getpixel((0, 0)) == (0, 0, 255, 255)
    clock[0] += 7200
    with load_thumbnails([url], tmp_path, **_asking(http))[url] as indefinite:
        assert indefinite.getpixel((0, 0)) == (0, 0, 255, 255)
    assert http.asked == [url, url] and list(tmp_path.iterdir()) == [path]


def test_legacy_thumbnail_rechecks_only_when_online_and_time_permits(tmp_path):
    url = "https://example.test/player.png"
    path = tmp_path / _key(url, True)
    path.write_bytes(_png("red"))
    http = _Pages({url: _png("blue")})
    args = _asking(http, revalidate_seconds=86400)
    short = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 2)
    for changes in ({"cached_only": True}, {"context": short}):
        with load_thumbnails([url], tmp_path, **{**args, **changes})[url] as kept:
            assert kept.getpixel((0, 0)) == (255, 0, 0, 255)
        assert not http.asked
    with load_thumbnails([url], tmp_path, **args)[url] as refreshed:
        assert refreshed.getpixel((0, 0)) == (0, 0, 255, 255)
    assert http.asked == [url]


def test_failed_recheck_keeps_usable_pixels_and_backs_off_before_retry(tmp_path, monkeypatch):
    url = "https://example.test/player.png"
    clock = [1_000_000]
    monkeypatch.setattr(remote_thumbnails, "time", lambda: clock[0])
    http = _Pages({url: _png("red")})
    args = _asking(http, revalidate_seconds=86400)
    load_thumbnails([url], tmp_path, **args)[url].close()
    clock[0] += 86400
    http.pages[url] = b"provider error"
    for _ in range(2):
        with load_thumbnails([url], tmp_path, **args)[url] as fallback:
            assert fallback.getpixel((0, 0)) == (255, 0, 0, 255)
        clock[0] += 900
    assert http.asked == [url, url]
    http.pages[url] = _png("blue")
    with load_thumbnails([url], tmp_path, **args)[url] as updated:
        assert updated.getpixel((0, 0)) == (0, 0, 255, 255)
    assert http.asked == [url, url, url]


def test_revalidation_never_replaces_a_good_copy_after_failed_publish_or_cancellation(tmp_path, monkeypatch):
    url = "https://example.test/player.png"
    path = tmp_path / _key(url, True)
    previous = _png("red")
    path.write_bytes(previous)
    args = _asking(_Pages({url: _png("blue")}), revalidate_seconds=86400)
    namespace = cache_namespace_for_directory(tmp_path, remote_thumbnails.BUDGET)

    def read_only(*args, **kwargs):
        raise OSError("read-only volume")

    monkeypatch.setattr(namespace, "put_bytes", read_only)
    with load_thumbnails([url], tmp_path, **args)[url] as fallback:
        assert fallback.getpixel((0, 0)) == (255, 0, 0, 255)
    args["context"].cancel_event.set()
    with pytest.raises(TaskCancelled):
        load_thumbnails([url], tmp_path, **args)
    assert path.read_bytes() == previous and args["http"].asked == [url]


def test_recheck_repairs_a_broken_cache_entry_only_during_data_refresh(tmp_path):
    url = "https://example.test/player.png"
    path = tmp_path / _key(url, True)
    path.write_bytes(b"incomplete")
    http = _Pages({url: _png("blue")})
    options = _asking(http, revalidate_seconds=86400)
    assert not load_thumbnails([url], tmp_path, **{**options, "cached_only": True})
    assert not http.asked and path.read_bytes() == b"incomplete"
    with load_thumbnails([url], tmp_path, **options)[url] as repaired:
        assert repaired.getpixel((0, 0)) == (0, 0, 255, 255)


@pytest.mark.parametrize("reply", [_png("blue"), b"upstream failure"], ids=["ok", "failure"])
def test_slow_recheck_does_not_overwrite_a_newer_publication(tmp_path, reply):
    url = "https://example.test/player.png"
    path = tmp_path / _key(url, True)
    path.write_bytes(_png("red"))
    latest = _png("white")

    class Concurrent(_Pages):
        def request_bytes(self, method, url, **options):
            assert options["allow_redirects"] is False
            cache_namespace_for_directory(tmp_path, remote_thumbnails.BUDGET).put_bytes(path.name, latest)
            return super().request_bytes(method, url, **options)

    http = Concurrent({url: reply})
    load_thumbnails([url], tmp_path, **_asking(http, revalidate_seconds=86400))[url].close()
    assert http.asked == [url] and path.read_bytes() == latest


@pytest.mark.parametrize("orientation", [1, 6])
def test_large_download_is_reduced_without_a_full_size_copy_and_reopens_from_cache(tmp_path, monkeypatch, orientation):
    url = "https://example.test/large.jpg"
    payload = io.BytesIO()
    with Image.new("RGB", (1800, 1200), "#a13045") as image:
        image.paste("#2c8ed0", (0, 0, 900, 200))
        tags = image.getexif()
        tags[274] = orientation
        image.save(payload, "JPEG", exif=tags)

    from PIL import ImageOps

    with Image.open(io.BytesIO(payload.getvalue())) as source:
        reference = ImageOps.exif_transpose(source)
        reference.thumbnail((200, 200), Image.Resampling.LANCZOS)
        expected = reference.convert("RGBA").tobytes()
    original_copy = Image.Image.copy

    def copy(self):
        assert self.width * self.height < 1800 * 1200
        return original_copy(self)

    monkeypatch.setattr(Image.Image, "copy", copy)
    http = _Pages({url: payload.getvalue()})
    for cached in (False, True):
        args = {**_asking(http), "cached_only": cached}
        with load_thumbnails([url], tmp_path, size=(200, 200), **args)[url] as thumb:
            assert thumb.size == ((133, 200) if orientation == 6 else (200, 133))
            assert thumb.tobytes() == expected
    assert http.asked == [url]


def test_sixteen_bit_grayscale_downloads_keep_midtones_in_small_thumbnails(tmp_path):
    url = "https://example.test/sensor.png"
    encoded = io.BytesIO()
    row = b"".join(v.to_bytes(2, "little") * 200 for v in (0, 16384, 32768, 65535))
    with Image.frombytes("I;16", (800, 240), row * 240) as image:
        image.save(encoded, "PNG")
    http = _Pages({url: encoded.getvalue()})
    for cached in (False, True):
        args = {**_asking(http), "cached_only": cached}
        with load_thumbnails([url], tmp_path, size=(100, 30), **args)[url] as thumb:
            assert thumb.size == (100, 30)
            assert [thumb.getpixel((x, 15)) for x in (12, 37, 62, 87)] == [
                (v, v, v, 255) for v in (0, 64, 128, 255)
            ]
    assert http.asked == [url]


def test_deadline_on_a_later_picture_keeps_the_lead_and_the_render_reserve(tmp_path):
    clock = [0.0]
    task = TaskContext.never_cancelled(deadline_monotonic=12, clock=lambda: clock[0])
    lead, slow, last = ("https://example.test/" + name for name in ("lead", "slow", "last"))

    class Slow(_Http):
        def request_bytes(self, method, url, *, context, **kwargs):
            if url == slow:
                self.asked.append(url)
                clock[0] = context.deadline_monotonic
                context.raise_if_cancelled()
            return super().request_bytes(method, url, **kwargs)

    http = Slow()
    images = load_thumbnails([lead, slow, last], tmp_path, **_asking(http, context=task, render_reserve_seconds=4))
    assert http.asked == [lead, slow] and task.remaining_seconds() == 4
    assert list(images) == [lead]
    with images[lead] as kept:
        assert kept.getpixel((0, 0)) == (40, 90, 120, 255)


def test_an_svg_logo_is_drawn_and_kept_as_a_picture_when_the_caller_asks(tmp_path):
    http = _Pages({SVG_URL: SVG_MARK})

    images = load_thumbnails([SVG_URL], tmp_path, size=(64, 64), svg_side=64, **_asking(http))

    mark = images[SVG_URL]
    # Drawn 64 px on its longer side with its own transparency: 32 x 64, clear around the bar.
    assert mark.mode == "RGBA" and mark.size == (32, 64)
    assert mark.getpixel((16, 32)) == (16, 32, 48, 255) and mark.getpixel((1, 1))[3] == 0
    # It is kept as a PNG: a redraw reads it without asking again, and without the SVG.
    with Image.open(tmp_path / _key(SVG_URL, True)) as kept:
        assert kept.format == "PNG" and kept.size == (32, 64)
    again = load_thumbnails([SVG_URL], tmp_path, size=(64, 64), **{**_asking(http), "cached_only": True})
    assert again[SVG_URL].getpixel((16, 32)) == (16, 32, 48, 255) and http.asked == [SVG_URL]


def test_a_drawn_svg_is_made_to_fit_the_thumbnails_size(tmp_path):
    images = load_thumbnails([SVG_URL], tmp_path, size=(24, 24), svg_side=96, **_asking(_Pages({SVG_URL: SVG_MARK})))

    assert images[SVG_URL].size == (12, 24)


def test_an_svg_address_is_left_alone_unless_the_caller_asks_for_it(tmp_path):
    assert load_thumbnails([SVG_URL], tmp_path, **_asking(_Pages({SVG_URL: SVG_MARK}))) == {}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("body", [
    b"<!doctype html><html><body>Not found</body></html>",
    b"",
    b"\x89PNG\r\n\x1a\n not an svg",
    b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><path d="M0 0L10',
])
def test_an_svg_address_that_serves_nothing_drawable_gives_no_picture(tmp_path, body):
    assert load_thumbnails([SVG_URL], tmp_path, svg_side=64, **_asking(_Pages({SVG_URL: body}))) == {}
    assert list(tmp_path.iterdir()) == []


def test_a_picture_address_is_still_read_as_a_picture_when_svgs_are_drawn(tmp_path):
    url = "https://example.test/icons/Mark.png"

    images = load_thumbnails([url], tmp_path, size=(64, 64), svg_side=64, **_asking(_Pages({url: _png((9, 8, 7))})))

    assert images[url].getpixel((5, 5)) == (9, 8, 7, 255)


def test_a_thumbnail_is_stored_at_the_default_png_effort_and_reads_back_the_same(tmp_path, monkeypatch):
    saved = []
    real_save = Image.Image.save

    def recording_save(image, target, *args, **kwargs):
        saved.append(kwargs)
        return real_save(image, target, *args, **kwargs)

    budget = CacheBudget(max_age_seconds=86400, max_files=4, max_bytes=1024 * 1024)
    common = {"http": _Http(), "context": TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30),
              "safe_url": lambda url: url, "user_agent": "test", "budget": budget}
    url = "https://example.test/one.png"
    monkeypatch.setattr(Image.Image, "save", recording_save)

    fetched = load_thumbnails([url], tmp_path, cached_only=False, **common)[url]
    monkeypatch.undo()
    cached = load_thumbnails([url], tmp_path, cached_only=True, **common)[url]

    # The fake server draws its own picture first; the stored thumbnail is the last save.
    assert saved == [{"format": "PNG"}, {"format": "PNG", "compress_level": 6}]
    assert (cached.mode, cached.size, cached.tobytes()) == (fetched.mode, fetched.size, fetched.tobytes())


@pytest.mark.parametrize("damaged", [b"", b"not a picture", None])
def test_a_cached_picture_that_no_longer_opens_is_downloaded_again(tmp_path, damaged):
    """A file lost to a worn card stayed a placeholder for as long as its page listed it."""
    url = "https://example.test/cover.png"
    path = tmp_path / _key(url, True)
    path.write_bytes(_png("red")[:60] if damaged is None else damaged)
    http = _Pages({url: _png("blue")})
    args = _asking(http)
    # A redraw from the cache leaves the file alone and shows the placeholder.
    before = path.read_bytes()
    assert load_thumbnails([url], tmp_path, **{**args, "cached_only": True}) == {}
    assert path.read_bytes() == before and http.asked == []
    with load_thumbnails([url], tmp_path, **args)[url] as again:
        assert again.getpixel((0, 0)) == (0, 0, 255, 255)
    with load_thumbnails([url], tmp_path, **{**args, "cached_only": True})[url] as kept:
        assert kept.getpixel((0, 0)) == (0, 0, 255, 255)
    assert http.asked == [url]
