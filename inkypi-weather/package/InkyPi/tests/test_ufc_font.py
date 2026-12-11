"""Private UFC typography keeps Chinese readable and stays local to its fight card."""

import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from plugins.sports_dashboard.common import _ACTIVE_COLORS, DAY_COLORS
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from utils.app_utils import get_base_ui_font
from utils.ufc_font import ufc_font


# Brand font bytes never enter the repository; an OFL face exercises the same loader.
STAND_IN = Path(__file__).resolve().parents[1] / "src/plugins/sports_dashboard/assets/fonts/BarlowSemiCondensed-Bold.ttf"
BOLD_NAME = "ufc-sans-condensed-bold.woff2"


def _install(tmp_path, monkeypatch):
    fonts = tmp_path / "fonts"
    fonts.mkdir()
    target = fonts / BOLD_NAME
    shutil.copyfile(STAND_IN, target)
    monkeypatch.setenv("INKYPI_DATA_DIR", str(tmp_path))
    return target


@pytest.mark.parametrize("payload", [None, b"", b"invalid font bytes"])
def test_missing_empty_or_corrupt_ufc_font_preserves_the_readable_fallback(tmp_path, monkeypatch, payload):
    monkeypatch.setenv("INKYPI_DATA_DIR", str(tmp_path))
    if payload is not None:
        fonts = tmp_path / "fonts"
        fonts.mkdir()
        (fonts / BOLD_NAME).write_bytes(payload)
    fallback = get_base_ui_font(17, bold=True)

    assert ufc_font(17, True, fallback) is fallback


def test_ufc_letters_and_digits_use_the_private_face_while_chinese_remains_readable(tmp_path, monkeypatch):
    target = _install(tmp_path, monkeypatch)
    fallback = get_base_ui_font(17, bold=True)
    font = ufc_font(17, True, fallback)

    assert Path(font.path) == target
    assert font.covers("Uroš Medić 重量级 R5 4:59 14-2-0")
    assert font.getlength("Jon Jones 14-2-0") == font.primary.getlength("Jon Jones 14-2-0")
    assert font.getlength("重量级") == fallback.getlength("重量级")
    mask = font.getmask("Jon Jones 重量级 14-2-0")
    assert mask.size[0] > 0 and mask.size[1] > 0 and any(bytes(mask))
    # The other weight has its own file and must not silently borrow the bold face.
    assert ufc_font(17, False, fallback) is fallback


def test_the_ufc_faceoff_uses_its_font_without_changing_other_sports(tmp_path, monkeypatch):
    target = _install(tmp_path, monkeypatch)
    plugin = SportsDashboard({"id": "sports_dashboard"})
    original_font = plugin._font(17, True)
    original_tennis_font = plugin._tennis_font("ATP", 17, True)
    monkeypatch.setattr(plugin, "_load_icon_flag", lambda url, size: None)
    drawn = {}
    original_draw = plugin._draw_text_in_box
    original_centered = plugin._draw_centered_in_box

    def capture(draw, box, text, font, *args, **kwargs):
        drawn[str(text)] = font
        return original_draw(draw, box, text, font, *args, **kwargs)

    def capture_centered(draw, box, text, font, *args, **kwargs):
        drawn[str(text)] = font
        return original_centered(draw, box, text, font, *args, **kwargs)

    monkeypatch.setattr(plugin, "_draw_text_in_box", capture)
    monkeypatch.setattr(plugin, "_draw_centered_in_box", capture_centered)
    fight = {"state": "pre", "weight_zh": "重量级", "rounds": 5,
             "fighters": [{"name": "Jon Jones", "record": "28-1-0", "country": "USA"},
                          {"name": "Tom Aspinall", "record": "15-3-0", "country": "England"}]}
    token = _ACTIVE_COLORS.set(DAY_COLORS)
    try:
        image = Image.new("RGB", (556, 100), DAY_COLORS["paper"])
        plugin._draw_ufc_face_off(image, ImageDraw.Draw(image), (12, 3, 543, 95), fight, DAY_COLORS["red"])
    finally:
        _ACTIVE_COLORS.reset(token)

    assert {"Jon Jones", "28-1-0", "15-3-0", "VS", "重量级"} <= drawn.keys()
    assert all(Path(drawn[text].path) == target for text in ("Jon Jones", "28-1-0", "15-3-0", "VS"))
    assert drawn["重量级"].covers("重量级")
    assert plugin._font(17, True).path == original_font.path
    assert plugin._tennis_font("ATP", 17, True).path == original_tennis_font.path


def test_a_finished_card_shows_how_each_bout_ended_inside_its_card_and_rows(monkeypatch):
    from datetime import datetime, timezone

    plugin = SportsDashboard({"id": "sports_dashboard"})
    monkeypatch.setattr(plugin, "_load_icon_flag", lambda url, size: None)
    monkeypatch.setattr(plugin, "_load_team_logo_for_render", lambda url, size: None)
    boxes = {}
    for name in ("_draw_text_in_box", "_draw_centered_in_box"):
        original = getattr(plugin, name)
        monkeypatch.setattr(plugin, name, lambda draw, box, text, *args, _original=original, **kwargs: boxes.update(
            {str(text): tuple(int(value) for value in box)}) or _original(draw, box, text, *args, **kwargs))

    def fight(period, clock, method, cards=((), ()), names=("Ian Machado Garry", "Yaroslav Amosov")):
        return {"state": "post", "weight_zh": "\u6b21\u4e2d\u91cf\u7ea7", "rounds": 5, "period": period, "clock": clock,
                "method": method, "decision": method == "decision", "date": "2026-12-05T18:00Z",
                "fighters": [{"name": names[0], "record": "18-2-0", "country": "Ireland", "cards": list(cards[0])},
                             {"name": names[1], "record": "30-2-0", "country": "Ukraine", "winner": True,
                              "cards": list(cards[1])}]}
    card = {"status": "RECENT", "main": {"label": "UFC Fight Night", "headline": "Adesanya vs Kopylov",
                                         "start": "2026-12-05T15:00Z", "main_start": "2026-12-05T18:00Z",
                                         "fights": [fight(5, "5:00", "decision", ((47, 47, 46), (48, 48, 49))),
                                                    fight(2, "3:41", "ko"), fight(4, "3:48", "sub"),
                                                    fight(3, "5:00", "decision", ((28, 28, 29), (29, 29, 28)))]}}
    token = _ACTIVE_COLORS.set(DAY_COLORS)
    try:
        image = Image.new("RGB", (556, 268), DAY_COLORS["paper"])
        plugin._draw_ufc_panel(image, ImageDraw.Draw(image), (0, 0, 555, 267), card, "ESPN UFC CACHE",
                               datetime(2026, 12, 6, 8, tzinfo=timezone.utc))
    finally:
        _ACTIVE_COLORS.reset(token)

    # The main bout: the tally where VS stood, the judges' cards (the winner's first) on the line below, both
    # between the two fighters' columns.
    tally, cards = boxes["\u5224\u5b9a 3-0"], boxes["48-47 48-47 49-46"]
    assert tally[0] == cards[0] and tally[2] == cards[2] and tally[2] - tally[0] == 84 and tally[3] <= cards[1] + 8
    # The rows share one result column wide enough for the longest ending, and no name runs into it.
    results = [boxes[text] for text in ("KO/TKO R2 3:41", "\u964d\u670d R4 3:48", "\u5224\u5b9a 2-1")]
    assert len({(box[0], box[2]) for box in results}) == 1 and results[0][2] == 543 - 6
    draw = ImageDraw.Draw(image)
    assert plugin._text_width(draw, "KO/TKO R2 3:41", plugin._ufc_font(10, True)) <= results[0][2] - results[0][0]
    names = [box for text, box in boxes.items() if text.startswith("Yaroslav Amosov (")]
    assert names and all(box[2] < results[0][0] for box in names)
