"""Paired records for the individual sports on the arena panel."""

from datetime import datetime
import hashlib

from PIL import Image
import pytest

from plugins.outside_now import render, sources
from plugins.sports_dashboard import arena_render
from plugins.sports_dashboard.common import DAY_COLORS, DEEP_NIGHT_COLORS, _ACTIVE_COLORS
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from utils.page_canvas import PageCanvas


NOW = datetime(2026, 12, 21, 9, 49, tzinfo=sources.PACIFIC)  # Already the 22nd in Beijing.


def _game(mid, day, stage, left, right, score, *, event="苏格兰公开赛", state=2):
    return {"mid": f"100607:{mid}", "matchDesc": f"斯诺克{event}{stage}", "matchPeriod": state,
            "startTime": f"2026-12-{day} 03:20:00", "leftName": left, "rightName": right,
            "leftGoal": score[0], "rightGoal": score[1]}


def _final(monkeypatch, extra=()):
    games = [
        _game(1, 15, "第2轮", "袁思俊", "吴宜泽", (1, 4)),
        _game(2, 17, "第3轮", "福特", "周跃龙", (3, 4)),
        _game(3, 18, "第3轮", "张安达", "吴宜泽", (0, 4)),
        _game(4, 18, "1/4决赛", "周跃龙", "凯伦·威尔逊", (6, 4)),
        _game(5, 19, "1/4决赛", "吕昊天", "吴宜泽", (3, 6)),
        _game(6, 19, "半决赛", "周跃龙", "庞俊旭", (6, 4)),
        _game(7, 20, "半决赛", "希金斯", "吴宜泽", (5, 6)),
        _game(8, 21, "决赛", "周跃龙", "吴宜泽", (3, 9)),
        *extra,
    ]

    def fetch(url, context, *, params, **_options):
        assert params["columnId"] == "100607"
        return {"data": {"games": [g for g in reversed(games) if g["startTime"] >= params["startTime"]]}}

    monkeypatch.setattr(sources, "_get", fetch)
    matches = sources.fetch_matches("100607", NOW, None)["matches"]
    return sources.competition_matches("snooker", matches, NOW)


def test_path_pairs_previous_rounds_without_reintroducing_old_matches(monkeypatch):
    final, = _final(monkeypatch, [
        _game(9, 20, "半决赛", "周跃龙", "其他选手", (6, 2), event="英格兰公开赛"),
        _game(10, 20, "半决赛", "周跃龙", "其他选手", (0, 0)),
        _game(11, 14, "第1轮", "周跃龙", "过时直播", (1, 0), state=1),
    ])
    assert final["home_last"] == {"won": True, "opponent": "庞俊旭", "score": "6-4"}
    assert [(row["round"], row["home"]["opponent"], row["away"]["score"]) for row in final["rounds"]] == [
        ("第3轮", "福特", "4-0"), ("1/4决赛", "凯伦·威尔逊", "6-3"), ("半决赛", "庞俊旭", "6-5"),
    ]


@pytest.mark.parametrize("palette", [DAY_COLORS, DEEP_NIGHT_COLORS])
def test_feature_renders_result_and_path_without_reversing_the_away_score(monkeypatch, palette):
    model = {"matches": _final(monkeypatch), "details": {}, "heads": {}}
    positions = {}
    text = PageCanvas.text

    def observe(self, xy, value, *args, **kwargs):
        positions[value] = xy
        return text(self, xy, value, *args, **kwargs)

    monkeypatch.setattr(PageCanvas, "text", observe)
    token = _ACTIVE_COLORS.set(palette)
    try:
        plugin = SportsDashboard({"id": "sports_dashboard"})
        with arena_render.render_panel(plugin, (556, 208), model, NOW, {}, NOW):
            assert positions["亚军"][0] < positions["共 12 局"][0] < positions["冠军"][0]
            row = [positions[label] for label in ("庞俊旭", "6-4", "半决赛", "6-5", "希金斯")]
            assert row == sorted(row) and len({y for _, y in row}) == 1
            assert positions["周跃龙"][1] < positions["第3轮"][1] < positions["半决赛"][1] < 196
    finally:
        _ACTIVE_COLORS.reset(token)


def test_badminton_groups_keep_distinct_matches_and_do_not_mix_events_or_pair_ids():
    team = "冯彦哲/黄东萍"

    def fixture(day, opp, stage="混双小组赛", player_id="101", event="总决赛"):
        row = _game(day, day, stage, team, opp, (2, 1), event=event)
        return {**row, "matchDesc": "BWF" + event + stage, "leftId": player_id}

    fixtures = [fixture(16, "甲/乙"), fixture(17, "丙/丁"), fixture(18, "戊/己", "混双半决赛"),
                fixture(19, "异站", event="公开赛"), fixture(19, "同名", player_id="201"),
                fixture(19, "异项", stage="女双半决赛"), fixture(21, "吉凯尔/德尔吕", "混双决赛")]
    data = sources.normalize_matches({"data": {"games": fixtures}}, NOW, individual=True)
    assert sources.valid_matches(data)
    final, = data["matches"]
    assert final["round_label"] == "决赛"
    assert [(r["round"], r["home"]["opponent"]) for r in final["rounds"]] == [
        ("小组赛", "甲/乙"), ("小组赛", "丙/丁"), ("半决赛", "戊/己")]
    assert all("away" not in row for row in final["rounds"])
    final["rounds"][0]["home"] = None
    assert not sources.valid_matches(data)


@pytest.mark.parametrize("bucket,score", [("live", (3, 1)), ("result", (3, 3)), ("next", (0, 0))])
def test_only_an_actual_winner_gets_a_title_in_either_layout(monkeypatch, bucket, score):
    match, = _final(monkeypatch)
    match.update(competition="wtt", bucket=bucket, home_score=score[0], away_score=score[1])
    words = []
    text = PageCanvas.text

    def track(self, xy, value, *args, **kwargs):
        words.append(value)
        return text(self, xy, value, *args, **kwargs)

    monkeypatch.setattr(PageCanvas, "text", track)
    for count in (1, 2):
        words.clear()
        model = {"matches": [match] * count, "details": {}, "heads": {}}
        with arena_render.render_panel(SportsDashboard({"id": "sports_dashboard"}), (556, 208),
                                       model, NOW, {}, NOW):
            assert "冠军" not in words and "亚军" not in words
            assert "庞俊旭" in words and "希金斯" in words
            if bucket == "next":
                assert not any("局" in word for word in words)


def test_only_the_matching_portrait_uses_a_local_silhouette(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "ASSETS", tmp_path)
    folder = tmp_path / "portrait_masks"
    folder.mkdir()
    with Image.new("RGBA", (160, 160), "blue") as photo, Image.new("L", photo.size, 0) as mask:
        key = hashlib.sha256(photo.tobytes()).hexdigest()
        mask.paste(255, (50, 10, 110, 160))
        mask.save(folder / f"{key}.png")
        with render.portrait(photo, 40) as cutout:
            assert cutout.getpixel((4, 20))[3] == 0
            assert cutout.getpixel((20, 20))[3] == 255
        assert photo.getpixel((4, 20))[3] == 255
        photo.putpixel((0, 0), (30, 50, 20, 255))
        with render.portrait(photo, 40) as changed:
            assert changed.getpixel((4, 20))[3] == 255
