"""Readability and portrait regressions for the lower-left ATP/WTA panel."""

from contextlib import nullcontext
from pathlib import Path
import sys
import time

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.sports_dashboard import tennis, tennis_photos as photos  # noqa: E402
from plugins.sports_dashboard.common import DAY_COLORS, DEEP_NIGHT_COLORS  # noqa: E402
from plugins.sports_dashboard.sports_dashboard import SportsDashboard  # noqa: E402
from tests import test_sports_extra_feeds as feeds  # noqa: E402
from tests.test_sports_extra_panels import _render  # noqa: E402

PHOTO = "https://media.prod.tennis.com/v1/tcf/images/headshots/ab18-91c2.png"


@pytest.mark.parametrize("title,url,found", [
    ("Martín Landaluce", PHOTO, True),
    ("Martín Landaluce", PHOTO.replace("headshots", "players/ab12"), True),
    ("Other Landaluce", PHOTO, False),
    ("Martín Landaluce", PHOTO.replace("media.prod.tennis.com", "unrelated.example"), False),
    ("Martín Landaluce", "https://media.prod.tennis.com/v1/tcom/social-share-screen.png", False),
])
def test_only_an_identified_player_portrait_is_used(title, url, found):
    class Profile:
        def request_text(self, method, link, **kwargs):
            assert link == "https://www.tennis.com/players-rankings/martin-landaluce"
            return feeds._Response(f'<meta property="og:title" content="{title}"/>'
                                   f'<meta property="og:image" content="{url}?w=1200&amp;fm=webp"/>')

    result = photos._portrait(Profile(), "Martin Landaluce", time.monotonic() + 10)
    assert result == (url + "?w=192&fm=png&q=84" if found else "")


def test_a_cached_missing_photo_is_retried_without_changing_cache_only_redraws(monkeypatch, tmp_path):
    plugin = feeds._Plugin(tmp_path)
    path = tmp_path / photos.CACHE_FILE
    plugin._write_json_file(path, {"version": 3, "photos": {"ATP:jan kumstat": {"at": feeds.NOW.isoformat(), "url": ""}}})
    people = [{"name": "Jan Kumstat", "tour": "ATP", "id": "10640"}]
    calls = []
    monkeypatch.setattr(photos.extra_feeds, "create_single_attempt_http_client", lambda: nullcontext(None))
    monkeypatch.setattr(photos, "_portrait", lambda client, name, deadline: calls.append(name) or PHOTO)
    photos.official_photos(plugin, {"_theme_render_only": True}, people, feeds.NOW)
    assert not calls
    for _ in range(2):
        assert photos.official_photos(plugin, {}, people, feeds.NOW) == {"ATP:jan kumstat": PHOTO}
    assert calls == ["Jan Kumstat"]


def test_unavailable_photos_have_legible_distinct_initials(monkeypatch):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    text = []
    original = plugin._draw_centered_in_box
    monkeypatch.setattr(plugin, "_draw_centered_in_box", lambda pen, box, s, *a, **k: text.append(s) or
                        original(pen, box, s, *a, **k))
    image = Image.new("RGB", (270, 80), DAY_COLORS["panel"])
    match = {"round_zh": "半决赛", "state": "pre", "date": "", "players": [{"name": "Joanna Garland"}, {"name": "Jenny Lim"}]}
    plugin._draw_tennis_match(image, ImageDraw.Draw(image), (0, 0, 269, 79), match, feeds.NOW, DAY_COLORS["blue"], tour="WTA")
    assert {"JG", "JL"} <= set(text) and "TBD" not in text


def test_limoges_is_not_given_a_250_badge():
    event = {"tour": "WTA", "name": "Open BLS de Limoges"}
    assert tennis.tournament_category(event) == "125"
    assert tennis.tournament_mark(event) == "wta"


@pytest.mark.parametrize("colours", [DAY_COLORS, DEEP_NIGHT_COLORS])
def test_prices_and_photos_remain_aligned_on_the_full_panel(monkeypatch, colours):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    week = tennis.parse_scoreboard({"events": [feeds._angers()]}, "WTA")
    card = tennis.build_card({"WTA": week, "ATP": tennis.parse_scoreboard(feeds.ATP, "ATP")}, feeds.NOW)
    live, scheduled, _done = card["columns"][1]["shown"]
    live["prices"] = {"kalshi": [78, 22], "poly": [75, 25], "as_of": feeds.NOW.isoformat()}
    scheduled["prices"] = {"poly": [87, 13], "as_of": feeds.NOW.isoformat(),
                           "handicap": {"unit": "局", "line": -5.5, "prices": [56, 44]},
                           "total": {"unit": "盘", "line": 2.5, "prices": [24, 76]}}
    drawn, boxes = [], []
    paste = plugin._paste_tennis_row_face

    def portrait(image, box, player):
        boxes.append(box)
        return paste(image, box, player)

    monkeypatch.setattr(plugin, "_paste_tennis_row_face", portrait)
    image = _render(plugin, "_draw_tennis_panel", card, feeds.NOW, colours, monkeypatch, drawn)
    assert image.size == (556, 268)
    assert len(boxes) == 12 and all(y2 - y1 >= 21 and 0 <= x1 < x2 < 556 and 0 <= y1 < y2 < 268
                                    for x1, y1, x2, y2 in boxes)
    printed = " ".join(drawn)
    for label in ("Kalshi", "Polymarket", "美分", "78", "22", "75", "25", "-5.5", "+5.5", "让局", "总盘", "2.5", "大", "小"):
        assert label in printed
    assert "TBD" not in printed


def test_three_five_set_matches_with_full_prices_keep_rows_readable(monkeypatch):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    matches = []
    for number in range(1, 4):
        people = [{"name": name, "sets": [[6, None], [4, None], [7, 8], [5, None], [number, None]]}
                  for name in ("Alexandre Muller", "Alejandro Davidovich Fokina")]
        prices = {"kalshi": [73.5, 26.5], "poly": [71, 29], "as_of": feeds.NOW.isoformat(),
                  "handicap": {"unit": "局", "line": -2.5, "prices": [51, 49]},
                  "total": {"unit": "局", "line": 46.5, "prices": [54, 46]}}
        matches.append({"state": "in", "players": people, "round": f"Round {number}", "prices": prices})
    column = {"tour": "ATP", "tournament": {"tour": "ATP", "name": "US Open"}, "shown": matches}
    drawn, boxes = [], []
    monkeypatch.setattr(plugin, "_paste_tennis_row_face", lambda image, box, player: boxes.append(box) or False)
    _render(plugin, "_draw_tennis_panel", {"columns": [column]}, feeds.NOW, DAY_COLORS, monkeypatch, drawn)
    assert "Round 1" in drawn and "Round 2" in drawn and "Round 3" not in drawn
    assert len(boxes) == 4 and all(y2 - y1 >= 21 for _, y1, _, y2 in boxes)
    assert all(label in " ".join(drawn) for label in ("73.5", "26.5", "-2.5", "+2.5", "46.5"))
