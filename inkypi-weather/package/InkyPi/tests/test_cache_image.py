import os

import pytest
from PIL import Image

from runtime import cache_image
from runtime.cache_image import StagedCacheImage, save_image_atomic

OLD = 1_600_000_000


def _image(color="red"):
    return Image.new("RGB", (12, 8), color)


@pytest.fixture
def writes(monkeypatch):
    recorded = []
    real = cache_image._write_atomic
    monkeypatch.setattr(
        cache_image, "_write_atomic",
        lambda payload, path: recorded.append(os.path.basename(path)) or real(payload, path),
    )
    return recorded


def _published(tmp_path, color="red"):
    canonical = tmp_path / "cache" / "page.png"
    save_image_atomic(_image(color), str(canonical))
    os.utime(canonical, (OLD, OLD))
    return canonical


def test_unchanged_pixels_only_renew_the_modification_time(tmp_path, writes):
    canonical = _published(tmp_path)
    before = canonical.read_bytes()
    writes.clear()

    save_image_atomic(_image(), str(canonical))
    assert canonical.stat().st_mtime > OLD
    os.utime(canonical, (OLD, OLD))
    with StagedCacheImage(_image(), str(tmp_path / "stage" / "page.png"), str(canonical)) as staged:
        assert staged.unchanged
        assert canonical.stat().st_mtime == OLD
        staged.promote()

    assert writes == []
    assert canonical.read_bytes() == before
    assert canonical.stat().st_mtime > OLD


def test_changed_pixels_are_staged_then_published(tmp_path, writes):
    canonical = _published(tmp_path)
    stage = tmp_path / "stage" / "page.png"
    writes.clear()

    with StagedCacheImage(_image("blue"), str(stage), str(canonical)) as staged:
        assert stage.is_file()
        with Image.open(canonical) as current:
            assert current.getpixel((0, 0)) == (255, 0, 0)
        staged.promote()

    assert writes == ["page.png"]
    assert not stage.exists()
    with Image.open(canonical) as current:
        assert current.getpixel((0, 0)) == (0, 0, 255)


@pytest.mark.parametrize("color", ["red", "blue"])
def test_a_rejected_selection_leaves_the_published_image_untouched(tmp_path, color):
    canonical = _published(tmp_path)
    before = canonical.read_bytes()
    stage = tmp_path / "stage" / "page.png"

    with pytest.raises(RuntimeError, match="stale"):
        with StagedCacheImage(_image(color), str(stage), str(canonical)):
            raise RuntimeError("stale")

    assert not stage.exists()
    assert canonical.read_bytes() == before
    assert canonical.stat().st_mtime == OLD


def test_an_image_removed_after_the_comparison_is_written_again(tmp_path):
    canonical = _published(tmp_path)
    before = canonical.read_bytes()

    with StagedCacheImage(_image(), str(tmp_path / "stage" / "page.png"), str(canonical)) as staged:
        canonical.unlink()
        staged.promote()

    assert canonical.read_bytes() == before


def test_same_size_but_damaged_file_is_replaced(tmp_path):
    canonical = _published(tmp_path)
    before = canonical.read_bytes()
    canonical.write_bytes(b"\0" * len(before))

    save_image_atomic(_image(), str(canonical))

    assert canonical.read_bytes() == before
