"""JPL's sky watch on the APOD page, OpenRouter's models on Tech Pulse and the NHL on the sports page."""
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src"), str(Path(__file__).resolve().parents[1])]

from plugins.apod import apod_page, sky_watch, weather_column  # noqa: E402
from plugins.sports_dashboard import hockey  # noqa: E402
from plugins.tech_pulse import openrouter  # noqa: E402

NOW = datetime(2026, 10, 29, 4, 0, tzinfo=timezone.utc)


def test_neos_are_nearest_first_with_lunar_distances_and_sizes():
    payload = {"fields": ["des", "orbit_id", "jd", "cd", "dist", "dist_min", "dist_max", "v_rel", "v_inf", "t_sigma_f",
                          "h", "diameter", "diameter_sigma"],
               "data": [["2025 UK9", "1", "", "2026-Oct-31 02:35", "0.0021", "", "", "7.83", "", "", "29.83", None, None],
                        ["2026 UE2", "1", "", "2026-Oct-29 01:26", "0.000827", "", "", "7.67", "", "", "29.47", None, None]]}
    neos = sky_watch.normalize_neos(payload)

    assert [neo["name"] for neo in neos["objects"]] == ["2026 UE2", "2025 UK9"]
    assert round(neos["objects"][0]["lunar"], 2) == 0.32
    assert 3 < neos["objects"][0]["size_m"] < 7
    name, detail = weather_column.asteroid_copy(neos["objects"][0], weather_column.local(NOW))
    assert name == "小行星 2026 UE2" and detail.startswith("0.3 倍月球距离  今天 18:26  约 ")


def test_tonights_planet_is_its_highest_dark_hour():
    result = ("$$SOE\n"
              " 2026-Oct-29 03:00 *m   120.0  40.000   -2.0  5.0\n"
              " 2026-Oct-29 08:00  m   150.0  55.000   -2.0  5.0\n"
              " 2026-Oct-29 09:00 Nm   170.0  30.000   -2.0  5.0\n"
              " 2026-Oct-29 10:00      190.0   5.000   -2.0  5.0\n"
              "$$EOE\n")
    planet = sky_watch.parse_planet(result, "木星")

    assert (planet["elevation"], planet["direction"]) == (55.0, "东南")
    assert sky_watch.parse_planet("$$SOE\n 2026-Oct-29 08:00 *m   150.0  55.000  -2.0  5.0\n$$EOE", "木星") is None
    start, stop = sky_watch.tonight(datetime(2026, 10, 28, 21, 30, tzinfo=sky_watch.PACIFIC))
    assert (start.hour, stop.hour) == (1, 13)


def test_apod_page_draws_the_sky_watch_and_tonights_planets():
    from tests import test_apod

    sky = {"neos": {"count": 2, "objects": [{"name": "2026 UE2", "when": "2026-10-29T01:26:00+00:00", "lunar": 0.32,
                                              "speed": 7.7, "size_m": 5}, {"name": "2025 UK9", "lunar": 0.82,
                                                                          "when": "2026-10-31T02:35:00+00:00"}]},
           "planets": {"planets": [{"name": "木星", "when": "2026-10-29T13:00:00+00:00", "direction": "东南"}]}}
    weather = replace(test_apod._page_weather(), alert=None, donki_event=None, alert_state="confirmed_empty")
    record = test_apod._page_record(title_en="Noctilucent Clouds", title_zh="夜光云")
    args = dict(apod=record, title_zh=record.title_zh, translation_unavailable=False, weather=weather,
                source_image=Image.new("RGB", (1200, 900), (20, 30, 60)), rendered_at_utc=test_apod.NOW_UTC)
    with_sky = apod_page.render_apod_page(**args, sky=sky)
    without = apod_page.render_apod_page(**args)

    assert with_sky.size == (800, 480)
    region = (weather_column.LEFT, 330, 800, 460)
    assert with_sky.crop(region).tobytes() != without.crop(region).tobytes()
    assert weather_column.tonight_planets(sky) == [("木星", "东南 6时")]


def test_openrouter_keeps_the_newest_distinct_models_and_counts_the_week():
    week_ago = NOW.timestamp() - 3 * 86400
    rows = [{"id": "openai/gpt-6.1-terra-pro", "name": "OpenAI: GPT-6.1 Terra Pro", "created": week_ago + 10,
             "context_length": 1_100_000, "pricing": {"prompt": "0.000001", "completion": "0.000005"},
             "architecture": {"input_modalities": ["text", "image"]}},
            {"id": "openai/gpt-6.1-terra", "name": "OpenAI: GPT-6.1 Terra", "created": week_ago + 5},
            {"id": "openai/gpt-6.1-terra-pro:batch", "created": week_ago + 1},
            {"id": "moonshotai/kimi-k3.1-pro", "name": "MoonshotAI: Kimi K3.1 Pro", "created": week_ago,
             "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "old/model", "created": NOW.timestamp() - 30 * 86400}]
    data = openrouter.normalize_models({"data": rows}, NOW)

    assert [model["id"] for model in data["models"]] == ["openai/gpt-6.1-terra-pro", "moonshotai/kimi-k3.1-pro", "old/model"]
    assert data["week"] == 3
    first = data["models"][0]
    assert (first["name"], first["vision"], openrouter.context_text(first["context"])) == ("GPT-6.1 Terra Pro", True, "1.1M")
    assert openrouter.price_text(first) == "$1/$5"
    assert openrouter.price_text(data["models"][1]) == "免费"


def test_nhl_games_take_chinese_names_hockey_leaders_and_periods():
    from plugins.sports_dashboard.sports_dashboard import SportsDashboard

    def competitor(code, side, score, goals):
        return {"homeAway": side, "score": str(score), "winner": side == "home",
                "team": {"abbreviation": code, "displayName": code, "shortDisplayName": code, "color": "d71830"},
                "linescores": [{"value": 1, "displayValue": "1", "period": 1}, {"value": 2, "displayValue": "2", "period": 2}],
                "records": [{"name": "YTD", "summary": "7-4-0"}],
                "leaders": [{"name": "goals", "leaders": [{"displayValue": str(goals), "athlete": {"shortName": "A. Tuch"}}]},
                            {"name": "points", "leaders": [{"displayValue": "3", "athlete": {"shortName": "D. Strome"}}]}]}
    payload = hockey.merge_scoreboards([
        {"events": [{"id": "1", "date": "2026-10-28T23:00Z", "competitions": [{
            "date": "2026-10-28T23:00Z", "status": {"period": 3, "type": {"state": "post", "completed": True,
                                                                          "shortDetail": "Final"}},
            "venue": {"fullName": "SAP Center at San Jose"},
            "competitors": [competitor("VAN", "away", 2, 1), competitor("SJ", "home", 5, 2)]}]}]},
        {"events": [{"id": "1"}]},
    ])
    events = hockey.parse_scoreboard(SportsDashboard, payload, timezone.utc)["events"]

    assert len(events) == 1
    game = events[0]
    assert (game["sport"], game["team_a"], game["team_b"]) == ("NHL", "加人", "鲨鱼")
    assert hockey.display_team(game, "b", full=True) == "圣何塞鲨鱼"
    assert [leader["label"] for leader in game["team_leaders_b"]] == ["G", "PTS"]
    assert [hockey.period_label(n) for n in (1, 3, 4, 5)] == ["P1", "P3", "OT", "2OT"]
    assert hockey.scoreboard_days(datetime(2026, 10, 28).date()) == ["20261027", "20261028", "20261029", "20261030"]


def _nhl_pregame(odds, probables=True):
    """WSH @ SEA before face-off, as ESPN's scoreboard carried it on 2026-12-10 (trimmed)."""
    def competitor(code, side, goalie, status):
        row = {"homeAway": side, "score": "0", "team": {"abbreviation": code, "displayName": code, "color": "001628"},
               "records": [{"name": "YTD", "summary": "15-13-0"}]}
        if probables:
            row["probables"] = [{"name": "probableStartingGoalie", "abbreviation": "SG",
                                 "athlete": {"fullName": goalie, "shortName": goalie[0] + ". " + goalie.split()[-1],
                                             "headshot": "https://a.espncdn.com/i/headshots/nhl/players/full/1.png"},
                                 "status": {"name": status.title(), "type": status}, "statistics": [], "record": ""}]
        return row
    return {"events": [{"id": "9", "date": "2026-12-11T03:00Z", "competitions": [{
        "date": "2026-12-11T03:00Z", "status": {"period": 0, "type": {"state": "pre", "completed": False}},
        "competitors": [competitor("WSH", "away", "Logan Thompson", "expected"),
                        competitor("SEA", "home", "Joey Daccord", "confirmed")],
        "odds": [odds]}]}]}


def test_an_nhl_pregame_line_gives_each_side_its_own_moneyline_not_a_mirrored_spread():
    from plugins.sports_dashboard.sports_dashboard import SportsDashboard

    feed = {"details": "WSH -192", "overUnder": 6.5, "spread": 1.5,
            "moneyline": {"home": {"close": {"odds": "+160"}}, "away": {"close": {"odds": "-192"}}}}
    game = hockey.parse_scoreboard(SportsDashboard, _nhl_pregame(feed), timezone.utc)["events"][0]
    spec = SportsDashboard({"id": "sports_dashboard"})._basketball_spec("NHL")

    assert (game["moneyline_a"], game["moneyline_b"], game["over_under"]) == ("-192", "+160", "O/U 6.5")
    # The home side reads +160 as the feed has it: the old card mirrored the favourite's price to +192.
    assert [spec.hook("pregame_value", game, side, default="") for side in "ab"] == ["-192", "+160"]
    assert SportsDashboard._kit_spread_for_side(game, "b") == ""
    # Only the line's short form: the side it names keeps its price, the other shows none.
    short = hockey.parse_scoreboard(SportsDashboard, _nhl_pregame({"details": "WSH -192"}), timezone.utc)["events"][0]
    assert [spec.hook("pregame_value", short, side, default="") for side in "ab"] == ["-192", ""]
    none = hockey.parse_scoreboard(SportsDashboard, _nhl_pregame({}), timezone.utc)["events"][0]
    assert [spec.hook("pregame_value", none, side, default="") for side in "ab"] == ["", ""]
    # The NBA keeps its mirrored point spread.
    nba = SportsDashboard({"id": "sports_dashboard"})._basketball_spec("NBA")
    assert nba.hook("pregame_value", {"spread": "BOS -6.5", "team_a_code": "LAL", "team_b_code": "BOS"}, "a", default="") == "+6.5"


def test_an_nhl_pregame_card_names_the_probable_goalies_the_scoreboard_carries(monkeypatch):
    from PIL import Image, ImageDraw

    from plugins.sports_dashboard.common import _ACTIVE_COLORS, DAY_COLORS
    from plugins.sports_dashboard.sports_dashboard import SportsDashboard

    game = hockey.parse_scoreboard(SportsDashboard, _nhl_pregame({}), timezone.utc)["events"][0]
    assert game["goalie_a"] == {"name": "L. Thompson", "status": "expected"}
    assert game["goalie_b"] == {"name": "J. Daccord", "status": "confirmed"}
    bare = hockey.parse_scoreboard(SportsDashboard, _nhl_pregame({}, probables=False), timezone.utc)["events"][0]
    assert bare["goalie_a"] is None and bare["goalie_b"] is None

    plugin = SportsDashboard({"id": "sports_dashboard"})
    monkeypatch.setattr(plugin, "_load_team_logo_for_render", lambda url, size: None)
    monkeypatch.setattr(plugin, "_load_local_team_logo", lambda name, size: None)
    written = []
    original = plugin._draw_text_in_box
    monkeypatch.setattr(plugin, "_draw_text_in_box", lambda draw, box, text, *args, **kwargs: written.append(
        (text, tuple(int(value) for value in box))) or original(draw, box, text, *args, **kwargs))
    now = datetime(2026, 12, 11, 0, 30, tzinfo=timezone.utc)

    def draw(event):
        written.clear()
        token = _ACTIVE_COLORS.set(DAY_COLORS)
        try:
            image = Image.new("RGB", (556, 268), DAY_COLORS["paper"])
            plugin._draw_nhl_standalone_panel(image, ImageDraw.Draw(image), (0, 0, 555, 267),
                                              {"main": event, "events": [event]}, "ESPN LIVE", now)
        finally:
            _ACTIVE_COLORS.reset(token)
        return {text: box for text, box in written}

    shown = draw(game)
    # One line under the tiles, left of the ticker's split: the label, then each side's goalie and status.
    row = [shown[text] for text in ("\u9996\u53d1\u95e8\u5c06", "Thompson", "\u9884\u8ba1", "Daccord", "\u786e\u8ba4")]
    assert len({(box[1], box[3]) for box in row}) == 1 and row[0][3] <= 260
    assert [box[0] for box in row] == sorted(box[0] for box in row) and row[-1][2] <= 12 + 316
    assert "\u9996\u53d1\u95e8\u5c06" not in draw(bare)
