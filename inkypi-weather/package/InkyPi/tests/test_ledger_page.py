"""The ledger drawing surface of the money, odds and digest pages (utils.ledger_page)."""

import ast
import json
from pathlib import Path

import pytest

from utils.ledger_page import DAY, ICONS, NIGHT, PLAIN, LedgerCanvas, is_night

PLUGINS = Path(__file__).resolve().parents[1] / "src" / "plugins"


def _drawn_colours(canvas, box):
    return set(canvas.image.crop(box).convert("RGB").get_flattened_data())


@pytest.mark.parametrize("settings, night", [
    ({"_inkypi_theme": {"mode": "night"}}, True), ({"_inkypi_theme": {"mode": "day"}, "themeMode": "night"}, False),
    ({"themeMode": "night"}, True), ({}, False), (None, False)])
def test_the_theme_decides_before_the_plain_setting(settings, night):
    assert is_night(settings) is night


def test_both_palettes_name_the_same_colours_on_pure_paper():
    assert DAY.keys() == NIGHT.keys()
    assert LedgerCanvas(False).image.getpixel((0, 0)) == (255, 255, 255)
    assert LedgerCanvas(True).image.getpixel((0, 0)) == (0, 0, 0)


def test_text_is_shortened_wrapped_and_stepped_down_to_its_width():
    canvas = LedgerCanvas(False)
    title = "US x Iran effective ceasefire continues through December 31, 2026?"
    lines = canvas.lines(title, 12, 240, 2)
    assert len(lines) == 2 and " ".join(lines) == title
    assert all(canvas.measure(line, 12) <= 240 for line in lines)
    cut = canvas.lines(title, 12, 110, 2)
    assert len(cut) == 2 and cut[-1].endswith("…") and canvas.measure(cut[-1], 12) <= 110
    # A closing mark never starts a line.
    assert all(line[0] not in "，。）" for line in canvas.lines("金价连跌三月，（现货）白银却创新高。", 13, 60, 5))
    assert canvas.lines("", 12, 100, 2) == []
    # A figure keeps all its digits.
    assert canvas.number(0, 20, "$1,234,567.89", 30, 60) <= 60


def test_a_change_wears_its_direction_and_a_missing_or_zero_one_is_grey():
    canvas = LedgerCanvas(False)
    for index, (change, tone) in enumerate(((1, "up"), (-1, "down"), (0, "muted"), (None, "muted"))):
        canvas.change(10, 20 + index * 30, change, "1.0%")
        colours = _drawn_colours(canvas, (0, 5 + index * 30, 120, 35 + index * 30))
        assert canvas.color(tone) in colours
        assert not {canvas.color(other) for other in ("up", "down", "muted")} - {canvas.color(tone)} & colours


def test_a_line_spans_its_box_and_a_flat_or_single_reading_is_safe():
    canvas = LedgerCanvas(False)
    points = canvas.line((10, 10, 110, 50), [1, 3, 2], "blue")
    assert points[0] == (10, 50) and points[1] == (60, 10) and points[-1][0] == 110
    assert canvas.line((10, 10, 110, 50), [2], "blue") == []
    assert all(y == 30 for _x, y in canvas.line((10, 10, 110, 50), [2, 2, 2], "blue"))


def test_another_font_setting_is_used_for_words_and_figures():
    plain, chosen = LedgerCanvas(False), LedgerCanvas(False, family="Noto Sans SC")
    assert plain.measure("Index 106.1", 14, PLAIN) != chosen.measure("Index 106.1", 14, PLAIN)


def test_every_icon_the_pages_name_is_shipped_with_its_source():
    record = json.loads((ICONS / "icons.source.json").read_text(encoding="utf-8"))
    shipped = {path.stem for path in ICONS.glob("*.png")}
    assert shipped and all(name in json.dumps(record) for name in shipped)
    assert (ICONS / "TABLER-LICENSE.txt").is_file()
    used = set()
    for page in ("money_radar", "world_odds", "daily_digest"):
        for path in (PLUGINS / page).glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("icon", "section"):
                    position = 0 if node.func.attr == "icon" else 3
                    if len(node.args) > position and isinstance(node.args[position], ast.Constant):
                        used.add(node.args[position].value)
    from plugins.money_radar import extra_panels, holdings_panel
    used |= {icon for icon, _colour in extra_panels.HOUSEHOLD_ICONS.values()}
    used |= {"news", *(icon for _word, icon in holdings_panel.TOPICS), *holdings_panel.HOUR_ICONS.values()}
    assert used <= shipped
