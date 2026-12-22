"""Framing a game's wide art on its subject, by a bounded local estimate."""

from PIL import Image, ImageDraw
import pytest

from plugins.steam_profile_dashboard.focal_crop import subject_cover_fit


def hero(*subjects):
    """A calm 960 x 310 picture with a busy figure in each (left, right) range."""
    source = Image.linear_gradient("L").resize((960, 310)).point(lambda value: 30 + value // 8).convert("RGB")
    pen = ImageDraw.Draw(source)
    for left, right in subjects:
        for x in range(left, right, 24):
            pen.rectangle((x, 60, x + 11, 280), fill=(230, 220, 200))
    return source


@pytest.mark.parametrize("left, right", [(20, 260), (360, 600), (700, 940)])
def test_the_subject_is_kept_wherever_it_stands(left, right):
    source = hero((left, right))
    before = source.tobytes()
    fitted, crop = subject_cover_fit(source, (306, 200))
    start, top, end, bottom = crop["source_box"]
    assert start <= left + 12 and end >= right - 12
    assert (top, bottom) == (0, 310)
    assert fitted.size == (306, 200) and source.tobytes() == before


def test_a_picture_shown_whole_is_only_resized():
    source = hero((360, 600))
    fitted, crop = subject_cover_fit(source, (480, 155))
    assert crop["source_box"] == [0, 0, 960, 310]
    assert fitted.tobytes() == source.resize((480, 155), Image.Resampling.LANCZOS, box=(0, 0, 960, 310)).tobytes()


def test_a_zoom_moves_in_on_the_subject_both_ways():
    source = Image.new("RGB", (960, 310), (30, 34, 40))
    pen = ImageDraw.Draw(source)
    for x in range(700, 860, 16):
        pen.rectangle((x, 200, x + 7, 300), fill=(230, 220, 200))
    left, top, right, bottom = subject_cover_fit(source, (306, 200), zoom=1.25)[1]["source_box"]
    assert bottom - top == pytest.approx(310 / 1.25, abs=0.2) and right - left == pytest.approx(474.3 / 1.25, abs=0.2)
    assert left <= 700 and right >= 860 and top <= 200 and bottom >= 300


def test_a_title_near_the_foot_of_a_header_wins_over_soft_art_in_the_middle():
    source = Image.new("RGB", (460, 215), (40, 30, 30))
    pen = ImageDraw.Draw(source)
    for x in range(0, 460, 46):
        pen.ellipse((x, 70, x + 40, 130), fill=(150, 90, 60))
    for x in range(120, 340, 14):
        pen.rectangle((x, 182, x + 6, 200), fill="white")
    _left, top, _right, bottom = subject_cover_fit(source, (184, 36))[1]["source_box"]
    assert top < 182 and bottom > 200


@pytest.mark.parametrize("size", [(460, 215), (3, 3), (40, 2)])
def test_uniform_or_tiny_sources_keep_their_middle(size):
    source = Image.new("RGB", size, (30, 40, 50))
    fitted, crop = subject_cover_fit(source, (595, 28))
    left, top, right, bottom = crop["source_box"]
    assert fitted.size == (595, 28) and fitted.getpixel((297, 14)) == (30, 40, 50)
    assert (top + bottom) / 2 == pytest.approx(size[1] / 2, abs=0.1)
    assert (left + right) / 2 == pytest.approx(size[0] / 2, abs=0.1)
