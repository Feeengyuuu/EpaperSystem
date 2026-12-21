"""Full-width CBA scorecards, using the same match fields as Tencent's arena panel."""

from datetime import datetime, timezone

from PIL import Image
import pytest

from plugins.outside_now import sources
from plugins.sports_dashboard import arena_render
from plugins.sports_dashboard.common import DAY_COLORS, DEEP_NIGHT_COLORS, _ACTIVE_COLORS
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from utils.page_canvas import PageCanvas


@pytest.fixture(params=[DAY_COLORS, DEEP_NIGHT_COLORS], ids=["day", "night"])
def panel(request, tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path))
    plugin = SportsDashboard({"id": "sports_dashboard"})
    now = datetime(2026, 12, 21, 10, tzinfo=timezone.utc)
    words = []
    text = PageCanvas.text

    def record(canvas, xy, value, size=14, color="ink", **options):
        words.append((value, color))
        return text(canvas, xy, value, size, color, **options)

    def draw(bucket, scores, details, size=(556, 208)):
        match = {"id": "100008:1", "competition": "cba", "bucket": bucket, "start": now.isoformat(),
                 "home": "北京控股", "away": "浙江稠州金租", "home_score": scores[0], "away_score": scores[1],
                 "home_badge": "home", "away_badge": "away"}
        model = {"details": {match["id"]: details}, "matches": [match]}
        words.clear()
        with Image.new("RGB", (36, 36), "red") as red, Image.new("RGB", (36, 36), "blue") as blue:
            pictures = {"home": red, "away": blue, "player": red}
            with arena_render.render_panel(plugin, size, model, now, pictures, now) as image:
                assert (255, 0, 0) in image.get_flattened_data() and (0, 0, 255) in image.get_flattened_data()
        return list(words)

    monkeypatch.setattr(PageCanvas, "text", record)
    token = _ACTIVE_COLORS.set(request.param)
    try:
        yield draw
    finally:
        _ACTIVE_COLORS.reset(token)


def test_pregame_shows_rank_recent_form_and_meetings_without_a_fake_score(panel):
    words = panel("next", (0, 0), {"ranks": {"home": 3}, "form": {"away": [False, True, True]},
                                  "meetings": [1, 4], "quarters": [[0], [0]]})
    assert ("10:00", "ink") in words and ("排名第3", "ink") in words
    assert ("近3场 2胜1负", "ink") in words
    assert ("近5次交锋", "accent") in words and ("1", "down") in words and ("4", "up") in words
    assert not any(label in ("0", "Q1") for label, _ in words)


def test_live_score_omits_future_periods_and_rejects_lagging_breakdowns(panel):
    detail = {"quarters": [[16, 23, 19, 0], [21, 25, 19, 0]]}
    words = panel("live", (58, 65), detail)
    assert ("58", "down") in words and ("65", "up") in words and ("分差 7 分", "ink") in words
    assert ("16", "down") in words and ("21", "up") in words and words.count(("19", "ink")) == 2
    assert ("Q3", "accent") in words and ("Q4", "accent") not in words
    assert not any(label.startswith("Q") for label, _ in panel("live", (60, 65), detail))


def test_team_stats_remain_attached_to_their_score(panel):
    detail = sources.normalize_match_stat({"data": {
        "teamInfo": {"leftName": "新疆", "rightName": "广州"},
        "teamStats": [{"text": "得分", "leftVal": "83", "rightVal": "87"},
                      {"text": "篮板", "leftVal": "42", "rightVal": "41"},
                      {"text": "助攻", "leftVal": "", "rightVal": "19"}],
    }})
    words = panel("result", (83, 87), detail)
    assert ("篮板", "accent") in words and ("42", "up") in words and ("41", "down") in words
    assert ("助攻", "accent") not in words
    assert ("篮板", "accent") not in panel("live", (83, 89), detail)


def test_overtime_and_points_survive_a_long_scorer_name_on_the_short_panel(panel):
    detail = {"quarters": [[20, 24, 31, 22, 14], [32, 20, 24, 21, 7]],
              "scorers": {"away": {"name": "亚历克斯·汉密尔顿", "points": 26, "icon": "player"}}}
    words = panel("result", (111, 104), detail, (430, 190))
    assert ("OT1", "accent") in words and ("14", "up") in words and ("7", "down") in words
    assert any(label.endswith("26分") for label, _ in words)
