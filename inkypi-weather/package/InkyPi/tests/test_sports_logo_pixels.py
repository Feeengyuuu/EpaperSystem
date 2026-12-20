"""Exercise the public loaders with deterministic pixels and no live requests."""

import random
from contextlib import closing
from io import BytesIO

import pytest
from PIL import Image, ImageOps

from plugins.sports_dashboard import common
from plugins.sports_dashboard.sports_dashboard import SportsDashboard


def _png(image):
    with BytesIO() as stream:
        image.save(stream, format="PNG")
        return stream.getvalue()


def _reference(image, size):
    with closing(image.crop(image.getbbox())) as visible:
        light = SportsDashboard._team_logo_is_light_on_transparent(visible)
        with closing(ImageOps.contain(visible, (size, size), Image.LANCZOS)) as result:
            return result.size, result.tobytes(), light


@pytest.mark.parametrize("width,height,edge,side", [
    (839, 443, 7, 37), (512, 512, 0, 128), (414, 781, 1, 62),
    (300, 600, 7, 40), (300, 601, 7, 40), (300, 601, 7, 101), (210, 1041, 5, 52),
    (390, 390, 0, 300), (88, 40, 0, 44), (300, 290, 100, 122),
])
def test_remote_team_logo_matches_contain_and_probe(width, height, edge, side):
    # Include both pass orders, a rounded size that changes the pass order,
    # odd crop offsets, translucent strokes and a small reduction.
    raw = random.Random(741).randbytes(width * height * 4)
    with closing(Image.frombytes("RGBA", (width, height), raw)) as pixels:
        with closing(Image.new("RGBA", (width + 2 * edge, height + 2 * edge))) as image:
            image.paste(pixels, (edge, edge))
            reference = _reference(image, side)
            data = _png(image)
    with closing(SportsDashboard._team_logo_from_bytes(data, side)) as fitted:
        assert (fitted.size, fitted.tobytes(), fitted.info[common.TEAM_LOGO_LIGHT_INFO_KEY]) == reference


@pytest.mark.parametrize("kind", ["team", "brand", "validation"])
@pytest.mark.parametrize("size,team_fit,brand_fit", [
    ((844, 421), (60, 30), (60, 30)),
    ((421, 522), (48, 60), (24, 30)),
    ((421, 844), (30, 60), (15, 30)),
])
def test_large_rgba_logo_has_no_second_full_size_pixel_buffer(kind, size, team_fit, brand_fit, monkeypatch, tmp_path):
    with closing(Image.new("RGBA", size, (246, 246, 246, 171))) as original:
        original.putpixel((200, 104), (71, 129, 211, 255))
        data = _png(original)
    path = tmp_path / "sample.png"
    path.write_bytes(data)
    allocations = []
    copy = Image.Image.copy
    convert = Image.Image.convert
    crop = Image.Image.crop

    def track(fn):
        def call(image, *args, **kwargs):
            result = fn(image, *args, **kwargs)
            if result is not image and result.size == size:
                allocations.append((fn.__name__, result.mode))
            return result
        return call

    monkeypatch.setattr(Image.Image, "copy", track(copy))
    monkeypatch.setattr(Image.Image, "convert", track(convert))
    monkeypatch.setattr(Image.Image, "crop", track(crop))
    monkeypatch.setattr(Image.Image, "getchannel", track(Image.Image.getchannel))
    if kind == "validation":
        assert SportsDashboard._team_logo_data_is_safe_to_decode(data)
    elif kind == "team":
        with closing(SportsDashboard._team_logo_from_bytes(data, 60)) as fitted:
            assert fitted.info[common.TEAM_LOGO_LIGHT_INFO_KEY] is True
            assert fitted.size == team_fit
    else:
        common.TEAM_LOGO_CACHE.clear()
        try:
            fitted = SportsDashboard._load_local_logo(str(path), (60, 30), alpha_threshold=8)
            assert fitted.size == brand_fit
        finally:
            common.TEAM_LOGO_CACHE.clear()
    assert allocations == []


@pytest.mark.parametrize("ground,clear", [
    ((142, 134, 124), True), ((142, 134, 123), False), ((255, 255, 255), True),
])
def test_clear_background_is_inclusive_per_channel_and_preserves_source(ground, clear):
    with closing(Image.new("RGBA", (800, 121), (*ground, 255))) as image:
        for channel in range(3):
            for delta in (28, 29):
                color = list(ground)
                color[channel] -= delta
                image.putpixel((delta, 40 * channel + 1), (*color, 255))
        before = image.tobytes()
        with closing(SportsDashboard._logo_with_transparent_background(image)) as result:
            for channel in range(3):
                y = 40 * channel + 1
                assert result.getpixel((28, y))[:3] == image.getpixel((28, y))[:3]
                assert result.getpixel((28, y))[3] == (0 if clear else 255)
                assert result.getpixel((29, y)) == image.getpixel((29, y))
            assert image.tobytes() == before


def test_existing_transparency_disables_ground_removal():
    with closing(Image.new("RGBA", (530, 410), "white")) as image:
        image.putpixel((529, 409), (255, 255, 255, 254))
        with closing(SportsDashboard._logo_with_transparent_background(image)) as result:
            assert result.tobytes() == image.tobytes()


def test_remote_logo_rejects_truncated_payload_and_oversized_header():
    with closing(Image.new("RGB", (common.TEAM_LOGO_IMAGE_LIMITS.max_width + 1, 1))) as oversized:
        invalid = _png(oversized)
    with closing(Image.new("RGB", (800, 600))) as valid:
        truncated = _png(valid)[:90]
    for data in (truncated, invalid):
        assert not SportsDashboard._team_logo_data_is_safe_to_decode(data)
        assert SportsDashboard._team_logo_from_bytes(data, 40) is None
