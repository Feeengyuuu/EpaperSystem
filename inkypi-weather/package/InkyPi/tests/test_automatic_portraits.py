"""The arena's portrait pipeline, with deterministic transport and segmentation."""

import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.outside_now import outside_now, player_photos, portrait_model, render, sources  # noqa: E402
from runtime.refresh_contracts import TaskCancelled, TaskContext  # noqa: E402
from utils import remote_thumbnails  # noqa: E402


BWF = player_photos.PLAYERS["bwf"]["冯彦哲"][1]
WIKI = sources.HEAD_PREFIX + "a/ab/Test.jpg/160px-Test.jpg"
CBA = "https://sports3.gtimg.com/tidesMatchPic/scorer.png/0"
LOGO = "https://sports3.gtimg.com/tidesMatchPic/team.png/0"


def _photo(color):
    stream = BytesIO()
    Image.new("RGBA", (160, 160), color).save(stream, "PNG")
    return stream.getvalue()


@pytest.fixture
def arena(tmp_path, monkeypatch):
    clock = [100.]
    fetched, inferred, photos = [], [], {}
    client = SimpleNamespace()

    def download(method, url, **kwargs):
        fetched.append(url)
        if photos.get(url, True) is None:
            raise OSError("offline")
        return SimpleNamespace(data=photos.get(url, _photo("navy")))

    def segment(picture, checkpoint):
        checkpoint()
        inferred.append(picture.getpixel((0, 0)))
        prob = np.zeros((256, 256), np.float32)
        prob[40:255, 60:200] = 1
        return prob

    client.request_bytes = download
    monkeypatch.setattr(outside_now, "get_http_client", lambda: client)
    monkeypatch.setattr(remote_thumbnails, "time", lambda: clock[0])
    monkeypatch.setattr(portrait_model, "probabilities", segment)
    monkeypatch.setenv("OUTSIDE_NOW_CACHE_DIR", str(tmp_path))
    source = outside_now.OutsideNow({"id": "outside_now"})

    def draw(*urls, online=True, context=None, cba=False, reserve=0):
        model = {"matches": [], "heads": dict(enumerate(urls))}
        if cba:
            model.update(matches=[{"home_badge": LOGO}], details={"a": {"scorers": {"home": {"icon": CBA}}}})
        context = context or TaskContext.never_cancelled(deadline_monotonic=30, clock=lambda: 0)
        return source.arena_images(model, allow_network=online, context=context, reserve_seconds=reserve)

    return SimpleNamespace(draw=draw, photos=photos, fetched=fetched, inferred=inferred, clock=clock,
                           folder=tmp_path / "portrait_masks")


def test_new_photo_same_address_and_read_only_replay(arena):
    first = arena.draw(BWF)[BWF]
    assert first.getextrema()[3] == (0, 255)
    assert render.portrait(first, 72).getpixel((36, 0))[3] == 0  # preserve the headroom
    mask = next(arena.folder.glob("*.png"))
    stamp = mask.stat().st_mtime_ns
    arena.photos[BWF] = _photo("red")
    arena.clock[0] += 86399
    assert arena.draw(BWF, online=False)[BWF].tobytes() == first.tobytes()
    assert mask.stat().st_mtime_ns == stamp
    assert arena.draw(BWF)[BWF].tobytes() == first.tobytes()
    assert arena.fetched == [BWF] and len(arena.inferred) == 1
    arena.clock[0] += 2
    new = arena.draw(BWF)[BWF]
    assert new.getpixel((80, 80)) == (255, 0, 0, 255)
    assert new.getpixel((0, 0))[3] == 0 and len(arena.inferred) == 2
    assert len(list(arena.folder.glob("*.png"))) == 2
    arena.clock[0] += 86400
    arena.photos[BWF] = None
    assert arena.draw(BWF)[BWF].tobytes() == new.tobytes()
    assert arena.draw(BWF)[BWF].tobytes() == new.tobytes()
    assert arena.fetched == [BWF] * 3 and len(arena.inferred) == 2


def test_pixels_not_url_choose_the_mask_and_badges_are_excluded(arena):
    pictures = arena.draw(BWF, WIKI, cba=True)
    assert all(pictures[url].getextrema()[3] == (0, 255) for url in (BWF, WIKI, CBA))
    assert pictures[LOGO].getextrema()[3] == (255, 255)
    assert len(arena.inferred) == 2  # identical headshots, plus the smaller scorer icon
    arena.clock[0] += 86400
    arena.draw(BWF, WIKI, cba=True)
    assert len(arena.inferred) == 2
    assert arena.fetched.count(LOGO) == 1 and arena.fetched.count(CBA) == arena.fetched.count(WIKI) == 2


def test_corrupted_mask_is_replaced_only_during_refresh(arena):
    expected = arena.draw(BWF)[BWF].tobytes()
    mask = next(arena.folder.glob("*.png"))
    mask.write_bytes(b"bad")
    assert arena.draw(BWF, online=False)[BWF].getextrema()[3] == (255, 255)
    assert mask.read_bytes() == b"bad"
    assert arena.draw(BWF)[BWF].tobytes() == expected
    assert len(arena.inferred) == 2 and arena.fetched == [BWF]


def test_native_alpha_skips_inference_and_blank_mask_is_remembered(arena, monkeypatch):
    arena.photos[BWF] = _photo((4, 5, 6, 0))
    wiki_png = WIKI.replace(".jpg", ".png")
    arena.photos[wiki_png] = arena.photos[BWF]
    images = arena.draw(BWF, wiki_png)
    assert all(images[url].getextrema()[3] == (0, 0) for url in (BWF, wiki_png))
    assert not arena.inferred

    def blank(picture, checkpoint):
        arena.inferred.append("rejected")
        return np.zeros((256, 256), np.float32)

    monkeypatch.setattr(portrait_model, "probabilities", blank)
    for _ in range(2):
        assert arena.draw(WIKI)[WIKI].convert("RGBA").getextrema()[3] == (255, 255)
    assert arena.inferred == ["rejected"]


def test_flat_background_spill_at_shoulder_is_removed_without_erasing_dark_details(arena, monkeypatch):
    stream = BytesIO()
    photo = Image.new("RGB", (160, 160), "black")
    photo.paste("white", (40, 20, 120, 160))
    photo.paste("black", (72, 120, 82, 156))
    photo.save(stream, "PNG")
    arena.photos[BWF] = stream.getvalue()

    def uncertain_shoulders(picture, checkpoint):
        prob = np.zeros((256, 256), np.float32)
        prob[175:] = 0.65
        prob[32:, 64:192] = 1
        return prob

    monkeypatch.setattr(portrait_model, "probabilities", uncertain_shoulders)
    result = arena.draw(BWF)[BWF]
    assert all(result.getpixel((x, 130))[3] == 0 for x in (15, 145))
    assert result.getpixel((76, 130)) == (0, 0, 0, 255)


def test_deferred_work_retries_on_cached_photo_and_respects_cancellation(arena, monkeypatch):
    assert not arena.draw(BWF, online=False) and not arena.folder.exists()
    segment = portrait_model.probabilities

    def unavailable(*args):
        raise OSError("model unavailable")

    monkeypatch.setattr(portrait_model, "probabilities", unavailable)
    assert arena.draw(BWF)[BWF].getextrema()[3] == (255, 255)
    monkeypatch.setattr(portrait_model, "probabilities", segment)
    context = TaskContext.never_cancelled(deadline_monotonic=1, clock=lambda: 0)
    assert arena.draw(BWF, context=context, reserve=1)[BWF].getextrema()[3] == (255, 255)
    assert not arena.inferred

    def stop(picture, checkpoint):
        context.cancel_event.set()
        checkpoint()

    monkeypatch.setattr(portrait_model, "probabilities", stop)
    with pytest.raises(TaskCancelled):
        arena.draw(BWF, context=context)
    monkeypatch.setattr(portrait_model, "probabilities", segment)
    assert arena.draw(BWF)[BWF].getextrema()[3] == (0, 255)
    assert arena.fetched == [BWF] and len(arena.inferred) == 1


def test_new_players_are_processed_in_bounded_batches(arena):
    urls = [WIKI.replace("Test", str(index)) for index in range(6)]
    arena.photos.update({url: _photo((i, 0, 0)) for i, url in enumerate(urls)})
    first = arena.draw(*urls)
    assert len(arena.inferred) == 4 and len(first) == 6
    second = arena.draw(*urls)
    assert len(arena.inferred) == 6 and len(arena.fetched) == 6
    assert all(photo.getextrema()[3] == (0, 255) for photo in second.values())
