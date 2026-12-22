"""The month grid's marks: a red marker ring round today, crosses over the days gone by."""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.simple_calendar import marker_pen  # noqa: E402
from plugins.simple_calendar.simple_calendar import SimpleCalendar  # noqa: E402


def test_today_is_ringed_and_its_number_left_clear():
    for offset in range(60):
        image = Image.new("RGB", (200, 200), (255, 255, 255))
        SimpleCalendar._ring_day(image, date(2026, 12, 22) + timedelta(days=offset), (100, 100), (66, 41), 19)
        inked = {(x, y) for x in range(200) for y in range(200) if image.getpixel((x, y))[1] < 120}

        # Bare paper where the number and its event dots go, and ink on every side of them.
        assert not any(84 <= x <= 116 and 90 <= y <= 111 or 92 <= x <= 108 and y == 119 for x, y in inked)
        assert any(y == 100 and x < 84 for x, y in inked) and any(y == 100 and x > 116 for x, y in inked)
        assert any(x == 100 and y < 90 for x, y in inked) and any(x == 100 and y > 119 for x, y in inked)


@pytest.mark.parametrize("radii,cell", [((30, 23), (66, 41)), ((31, 34), (66, 69)), ((12, 14), (26, 20))])
def test_a_ring_is_its_days_own_and_never_cut_off(radii, cell):
    days = [date(2026, 1, 1) + timedelta(days=offset) for offset in range(120)]
    rings = [marker_pen.draw_ring(day, radii, cell) for day in days]

    assert rings[0].tobytes() == marker_pen.draw_ring(days[0], radii, cell).tobytes()
    assert len({ring.tobytes() for ring in rings}) == len(days)
    for ring in rings:
        left, top, right, bottom = ring.getchannel("A").point(lambda value: 255 if value > 24 else 0).getbbox()
        assert left > 0 and top > 0 and right < ring.width and bottom < ring.height


def _struck(day, cell=(60, 40), size=(160, 120)):
    image = Image.new("RGB", size, (0, 0, 0))
    SimpleCalendar._cross_off_day(image, day, (size[0] // 2, size[1] // 2), cell)
    return image


def test_a_cross_covers_its_day_and_lets_the_number_show_through():
    image = _struck(date(2026, 10, 3))

    inked = [(x, y) for x in range(160) for y in range(120) if image.getpixel((x, y))[0] > 60]
    assert max(x for x, _ in inked) - min(x for x, _ in inked) >= 30
    assert max(y for _, y in inked) - min(y for _, y in inked) >= 20
    # Red ink only, and most of the cell stays bare, so the struck-off number can be read.
    assert all(red > 3 * max(green, blue) for red, green, blue in (image.getpixel(at) for at in inked))
    assert len(inked) < 60 * 40 * 0.4


def test_a_day_keeps_its_cross_and_shares_it_with_no_other():
    year = [date(2026, 1, 1) + timedelta(days=offset) for offset in range(365)]

    crosses = [marker_pen.draw_cross(day, (60, 40)).tobytes() for day in year]

    assert crosses[0] == marker_pen.draw_cross(year[0], (60, 40)).tobytes()
    assert len(set(crosses)) == len(year)


@pytest.mark.parametrize("cell", [(62, 39), (62, 69), (24.5, 14.2), (110, 60)])
def test_strokes_run_out_of_the_cell_but_are_never_cut_off(cell):
    for offset in range(120):
        alpha = marker_pen.draw_cross(date(2026, 1, 1) + timedelta(days=offset), cell).getchannel("A")
        left, top, right, bottom = alpha.point(lambda value: 255 if value > 24 else 0).getbbox()
        assert left > 0 and top > 0 and right < alpha.width and bottom < alpha.height
