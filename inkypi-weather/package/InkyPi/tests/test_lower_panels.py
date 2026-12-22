"""Lower-left panels: per-sport layouts, their data, and which league is shown."""

import ast
import hashlib
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw
import pytest

from plugins.sports_dashboard.baseball_icons import BASEBALL_ICON_FILLS, BASEBALL_ICON_SIZE, BASEBALL_ICONS, baseball_icon
from plugins.sports_dashboard import scorebug_kit as scorebug_kit_module
from plugins.sports_dashboard.common import (
    _ACTIVE_COLORS,
    COLORS,
    DAY_COLORS,
    DEEP_NIGHT_COLORS,
    LOCAL_CLUB_HEADER_CUTOUT_PATHS,
    LOCAL_MLB_BALLPARK_STRIP_PATH,
    LOCAL_SPARE_FILLER_PATHS,
    LOCAL_TV_LOGO_DIR,
    LOCAL_VENUE_LOGO_DIR,
    LOCAL_WALL_SLOT_FILLER_PATHS,
    VENUE_LOGO_KEYS,
)
from plugins.sports_dashboard.event_marks import EVENT_MARK_DIR
from plugins.sports_dashboard.tv_networks import TV_NETWORK_ALIASES, tv_network_parts
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from tests.test_sports_dashboard import (
    _plugin,
    _sample_f1_jolpica_bundle,
    _sample_mlb_scoreboard_payload,
    _sample_nba_scoreboard_payload,
    _sample_ncaa_scoreboard_payload,
    _sample_openf1_snapshot,
    _sample_pga_scoreboard_payload,
    _sample_wnba_scoreboard_payload,
)

LA = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 10, 18, 12, 0, tzinfo=LA)
PLUGIN_DIR = Path(__file__).resolve().parents[1] / "src" / "plugins" / "sports_dashboard"


# Guard ----------------------------------------------------------------------


def test_no_method_is_defined_by_two_mixins():
    """A later mixin silently loses to an earlier one with the same name."""
    owners = defaultdict(list)
    for path in sorted(PLUGIN_DIR.glob("*.py")):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.ClassDef) and node.name.endswith("Mixin"):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef):
                        owners[item.name].append(f"{path.name}:{node.name}")
    assert {name: where for name, where in owners.items() if len(where) > 1} == {}


# Which league owns the panel --------------------------------------------------


def _game(sport, state="pre", start=None, **fields):
    return {"sport": sport, "event_id": f"{sport}-{state}", "state": state,
            "start": start or NOW + timedelta(days=2), **fields}


def _card(sport, status, *events):
    events = list(events) or [_game(sport, "in" if status == "LIVE" else "pre",
                                    NOW - timedelta(hours=1) if status == "LIVE" else None)]
    live = [event for event in events if event["state"] == "in"]
    upcoming = [event for event in events if event["state"] == "pre"]
    recent = [event for event in events if event["state"] == "post"]
    return {"sport": sport, "status": status, "main": (live or upcoming or recent)[0],
            "live": live, "upcoming": upcoming, "recent": recent, "events": events}


def _hub(*statuses, source="HUB LIVE"):
    cards = [item if isinstance(item, dict) else _card(*item) for item in statuses]
    return {"cards": cards, "primary": cards[0] if cards else None,
            "rotation_pool": [card["sport"] for card in cards]}, source


def _nba(*events, offseason=False):
    return {"offseason": offseason,
            "live": [event for event in events if event["state"] == "in"],
            "upcoming": [event for event in events if event["state"] == "pre"],
            "recent": [event for event in events if event["state"] == "post"]}


def _choose(nba=None, hub=(None, ""), f1=None, settings=None, now=NOW, shown=()):
    return SportsDashboard._choose_lower_panel(settings or {}, nba or _nba(), hub[0], hub[1], f1, now,
                                               recent_shown=shown)


def _shown(choice):
    return choice["kind"] if choice["kind"] in {"f1", "nba", "wall"} else choice["card"]["sport"]


def test_an_f1_race_in_progress_outranks_regular_season_live_games():
    nba = _nba(_game("NBA", "in", NOW - timedelta(hours=1)))
    choice = _choose(nba=nba, hub=_hub(("NFL", "LIVE")), f1={"status": "LIVE", "live_session": {"title": "RACE"}})
    assert choice["kind"] == "f1"


def test_a_practice_session_does_not_hide_a_board_of_live_games():
    nba = _nba(_game("NBA", "in", NOW - timedelta(hours=1)))
    choice = _choose(nba=nba, hub=_hub(("NFL", "LIVE")), f1={"status": "LIVE", "live_session": {"title": "FP1"}})
    assert choice["kind"] == "wall"


def test_several_live_games_share_a_score_wall_biggest_first():
    world_series = _game("MLB", "in", NOW - timedelta(hours=2), series_game="World Series Game 1")
    nba = _nba(_game("NBA", "in", NOW - timedelta(minutes=30)))
    choice = _choose(nba=nba, hub=_hub(("NFL", "LIVE"), _card("MLB", "LIVE", world_series), ("NCAA", "NEXT")))

    assert choice["kind"] == "wall"
    assert [game["sport"] for game in choice["games"]] == ["MLB", "NFL", "NBA"]
    assert choice["games"][0]["tier"] == "S"


def test_a_single_live_game_keeps_its_league_panel():
    choice = _choose(hub=_hub(("NFL", "LIVE")))
    assert (choice["kind"], choice["card"]["sport"]) == ("hub", "NFL")


def test_a_big_game_on_its_day_outranks_a_sooner_regular_season_game():
    nba = _nba(_game("NBA", "pre", NOW + timedelta(hours=4)))
    world_series = _game("MLB", "pre", NOW + timedelta(hours=20), series_game="World Series Game 1")
    assert _shown(_choose(nba=nba, hub=_hub(_card("MLB", "NEXT", world_series)))) == "MLB"
    # Two days out it is not yet its day, so the game tonight stays ahead.
    later = _game("MLB", "pre", NOW + timedelta(hours=48), series_game="World Series Game 1")
    assert _shown(_choose(nba=nba, hub=_hub(_card("MLB", "NEXT", later)))) == "nba"
    # Without a big game the nearer regular-season game stays ahead.
    regular = _game("MLB", "pre", NOW + timedelta(hours=20))
    assert _shown(_choose(nba=nba, hub=_hub(_card("MLB", "NEXT", regular)))) == "nba"


def test_golf_counts_as_live_only_while_someone_is_on_the_course():
    overnight = _game("PGA", "in", NOW - timedelta(hours=10), leaderboard=[{"name": "A", "thru": ""}])
    playing = _game("PGA", "in", NOW - timedelta(hours=10), leaderboard=[{"name": "A", "thru": "7"}])
    nba = _nba(_game("NBA", "in", NOW - timedelta(minutes=30)))

    assert _choose(nba=nba, hub=_hub(_card("PGA", "LIVE", overnight)))["kind"] == "nba"
    assert _choose(nba=nba, hub=_hub(_card("PGA", "LIVE", playing)))["kind"] == "wall"


def test_f1_race_weekend_comes_before_a_distant_game_when_nothing_is_live():
    assert _choose(hub=_hub(("NFL", "NEXT")), f1={"status": "NEXT", "weekend": True})["kind"] == "f1"
    # Outside a weekend, with no session times, F1 has nothing to show.
    assert _shown(_choose(hub=_hub(("NFL", "NEXT")), f1={"status": "NEXT", "weekend": False})) == "NFL"


def test_placeholder_hub_data_never_preempts_the_nba():
    assert _choose(hub=_hub(("MLB", "LIVE"), source="HUB FALLBACK"))["kind"] == "nba"


def test_a_league_shown_at_the_last_display_gives_way_to_a_close_runner_up():
    hub = _hub(("NFL", "NEXT"), ("MLB", "NEXT"))
    f1 = {"status": "NEXT", "next_race": {"race_start": NOW + timedelta(days=2)}}
    offseason = _nba(offseason=True)

    first = _choose(nba=offseason, hub=hub, f1=f1)
    second = _choose(nba=offseason, hub=hub, f1=f1, shown=[(first["key"],)])
    third = _choose(nba=offseason, hub=hub, f1=f1, shown=[(second["key"],), (first["key"],)])

    # F1 leads; once it has been shown NFL gets the next display, then MLB.
    assert [_shown(choice) for choice in (first, second, third)] == ["f1", "NFL", "MLB"]
    # The wall clock alone never changes the choice.
    assert {_shown(_choose(nba=offseason, hub=hub, f1=f1, now=NOW + timedelta(minutes=30 * slot)))
            for slot in range(6)} == {"f1"}


def test_panel_modes_pin_a_league():
    assert _choose(hub=_hub(("NFL", "LIVE")), settings={"nbaOffseasonPanelMode": "nba"})["kind"] == "nba"
    assert _choose(f1={"status": "NEXT", "weekend": False}, settings={"f1PanelMode": "always"})["kind"] == "f1"
    assert _choose(f1={"status": "LIVE", "weekend": True}, settings={"f1PanelMode": "off"})["kind"] == "nba"


def test_hub_polls_at_the_live_cadence_once_a_game_should_have_started():
    started = {"cards": [{"sport": "NFL", "events": [{"state": "pre", "start": NOW - timedelta(minutes=5)}]}]}
    later = {"cards": [{"sport": "NFL", "events": [{"state": "pre", "start": NOW + timedelta(hours=2)}]}]}
    golf = {"cards": [{"sport": "PGA", "events": [{"state": "pre", "start": NOW - timedelta(minutes=5)}]}]}
    assert SportsDashboard._offseason_hub_has_started_game(started, NOW) is True
    assert SportsDashboard._offseason_hub_has_started_game(later, NOW) is False
    assert SportsDashboard._offseason_hub_has_started_game(golf, NOW) is False


# Data ---------------------------------------------------------------------------


def test_espn_rank_99_means_unranked():
    assert SportsDashboard._football_rank({"curatedRank": {"current": 99}}) is None
    assert SportsDashboard._football_rank({"curatedRank": {"current": 12}}) == 12


def _mlb_game(**overrides):
    game = _sample_mlb_scoreboard_payload()["dates"][0]["games"][0]
    game = {**game, **overrides}
    return game


def test_mlb_parse_carries_innings_series_decisions_and_national_tv():
    game = _mlb_game(
        description="ALCS Game 5, Makeup of 10/16",
        seriesStatus={"result": "Series tied 2-2", "shortDescription": "ALCS Game 5"},
        decisions={"winner": {"fullName": "Nick Martinez"}, "loser": {"fullName": "Daniel Espino"}},
        broadcasts=[
            {"type": "TV", "isNational": True, "name": "TBS/HBO MAX"},
            {"type": "TV", "isNational": True, "name": "Univision/ TUDN"},
            {"type": "TV", "isNational": False, "name": "SNLA"},
        ],
    )
    game["linescore"] = {**game["linescore"], "innings": [{"away": {"runs": 0}, "home": {"runs": 1}}, {"away": {"runs": 2}, "home": {}}]}
    event = SportsDashboard._parse_mlb_game(game, LA)

    assert event["innings"] == [(0, 1), (2, None)]
    assert event["series_summary"] == "Series tied 2-2"
    assert event["series_game"] == "ALCS Game 5"
    assert event["decisions"] == [{"label": "W", "name": "N. Martinez"}, {"label": "L", "name": "D. Espino"}]
    assert event["broadcast"] == "TBS"
    assert event["team_a_color"] and event["team_b_color"]


def test_mlb_parse_skips_postponed_games():
    game = _mlb_game(status={"abstractGameState": "Final", "detailedState": "Postponed", "codedGameState": "D"})
    assert SportsDashboard._parse_mlb_game(game, LA) is None


def test_mlb_labels():
    live = {"state": "live", "inning": 7, "inning_state": "Top", "outs": 1}
    assert SportsDashboard._mlb_inning_label(live) == "TOP 7"
    assert SportsDashboard._mlb_pill_label(live, NOW) == "TOP 7 · 1 OUT"
    assert SportsDashboard._mlb_batting_side(live) == "a"
    assert SportsDashboard._mlb_batting_side({**live, "inning_state": "Middle"}) == ""
    extra = {"state": "final", "innings": [(0, 0)] * 10, "scheduled_innings": 9}
    assert SportsDashboard._mlb_pill_label(extra, NOW) == "FINAL/10"
    assert SportsDashboard._mlb_series_label({"series_summary": "Series tied 2-2"}) == "2-2 平"


def test_mlb_series_and_probables_name_teams_in_chinese():
    event = {"team_a_code": "TB", "team_b_code": "MIL", "probable_a": "N. Martinez", "probable_b": "J. Misiorowski"}
    assert SportsDashboard._mlb_series_label({**event, "series_summary": "TB leads 2-1"}, True) == "坦帕湾光芒 2-1 领先"
    assert SportsDashboard._mlb_series_label({**event, "series_summary": "MIL wins 4-0"}) == "酿酒人 4-0 胜出"
    # A team outside this game still reads in Chinese; an unknown code keeps statsapi's text.
    assert SportsDashboard._mlb_series_label({"series_summary": "CLE leads 2-1"}) == "守护者 2-1 领先"
    assert SportsDashboard._mlb_series_label({"series_summary": "XYZ leads 1-0"}) == "XYZ LEADS 1-0"
    assert SportsDashboard._mlb_probables_label(event, True) == "N. Martinez (坦帕湾光芒)  vs  J. Misiorowski (密尔沃基酿酒人)"
    assert SportsDashboard._mlb_probables_label(event) == "N. Martinez (光芒)  vs  J. Misiorowski (酿酒人)"


def _pitcher_game(pk, when, state, away_id, home_id):
    return {"gamePk": pk, "gameDate": when, "status": {"abstractGameState": state},
            "teams": {"away": {"probablePitcher": {"id": away_id, "fullName": "A B"}},
                      "home": {"probablePitcher": {"id": home_id, "fullName": "C D"} if home_id else None}}}


def test_mlb_probable_starters_records_come_from_one_people_request():
    payload = {"dates": [{"games": [
        _pitcher_game(3, "2026-10-30T00:00:00Z", "Preview", 30, 31),
        _pitcher_game(1, "2026-10-27T00:00:00Z", "Final", 10, 11),
        _pitcher_game(2, "2026-10-29T00:00:00Z", "Preview", 20, None),
    ]}, {"games": [_pitcher_game(4, "2026-10-31T00:00:00Z", "Preview", 20, 41),
                   _pitcher_game(5, "2026-11-01T00:00:00Z", "Preview", 50, 51)]}]}
    # The next three unplayed games, in order, each starter once; a finished game's are not asked.
    assert SportsDashboard._mlb_probable_ids(payload) == ["20", "30", "31", "41"]
    people = {"people": [
        {"id": 20, "pitchHand": {"code": "R"}, "stats": [{"splits": [
            {"gameType": "P", "stat": {"wins": 1, "losses": 0, "era": "2.70", "strikeOuts": 14}},
            {"gameType": "R", "stat": {"wins": 16, "losses": 5, "era": "1.80", "strikeOuts": 252}}]}]},
        {"id": 31, "pitchHand": {"code": "L"}, "stats": []},
        {"fullName": "No id"},
    ]}
    compact = SportsDashboard._compact_mlb_pitchers(people)
    assert compact == {"20": {"hand": "R", "post": {"w": 1, "l": 0, "era": "2.70", "k": 14},
                              "season": {"w": 16, "l": 5, "era": "1.80", "k": 252}},
                       "31": {"hand": "L"}}
    game = _mlb_game(gamesInSeries=7)
    game["teams"]["away"]["probablePitcher"] = {"id": 20, "fullName": "Jacob Misiorowski"}
    event = SportsDashboard._parse_mlb_game(game, LA)
    assert event["probable_a_id"] == "20" and event["series_length"] == 7
    parsed = SportsDashboard._attach_mlb_pitchers({"events": [event]}, compact)
    assert parsed["events"][0]["probable_a_stats"] == compact["20"]
    assert "probable_b_stats" not in parsed["events"][0]
    assert SportsDashboard._attach_mlb_pitchers({"events": [{"probable_a_id": "20"}]}, None)["events"] == [
        {"probable_a_id": "20"}]


def test_mlb_pitcher_lines_prefer_the_postseason_and_give_up_the_hand_first():
    post = {"hand": "R", "post": {"w": 1, "l": 0, "era": "2.70"}, "season": {"w": 16, "l": 5, "era": "1.80"}}
    assert SportsDashboard._mlb_pitcher_lines(post) == ["右投 · 季后赛 1-0 · ERA 2.70", "季后赛 1-0 · ERA 2.70",
                                                        "1-0 · ERA 2.70"]
    season = {"hand": "L", "season": {"w": 16, "l": 5, "era": "1.80"}}
    assert SportsDashboard._mlb_pitcher_lines(season) == ["左投 · 16-5 · ERA 1.80", "16-5 · ERA 1.80"]
    assert SportsDashboard._mlb_pitcher_lines({"hand": "R"}) == ["右投"]
    assert SportsDashboard._mlb_pitcher_lines(None) == []


@pytest.mark.parametrize(("summary", "game", "length", "expected"), [
    ("MIL leads 3-1", "World Series Game 5", 7, (4, [("b", 3, "再胜 1 场夺冠"), ("a", 1, "再输 1 场出局")])),
    ("TB leads 2-1", "ALDS Game 4", 5, (3, [("a", 2, "再胜 1 场晋级"), ("b", 1, "再输 1 场出局")])),
    ("TB leads 2-0", "ALCS Game 3", 7, (4, [("a", 2, "还差 2 胜"), ("b", 0, "还差 4 胜")])),
    ("Series tied 2-2", "World Series Game 5", 7, (4, [("a", 2, "还差 2 胜"), ("b", 2, "还差 2 胜")])),
    ("MIL wins 4-1", "World Series Game 5", 7, (4, [("b", 4, "世界大赛冠军"), ("a", 1, "出局")])),
])
def test_mlb_series_race_says_what_each_team_still_needs(summary, game, length, expected):
    event = {"team_a_code": "TB", "team_b_code": "MIL", "series_summary": summary, "series_game": game,
             "series_length": length}
    race = SportsDashboard._mlb_series_race(event)
    assert (race["need"], race["rows"]) == expected
    assert SportsDashboard._mlb_series_race({**event, "series_length": 0}) is None
    assert SportsDashboard._mlb_series_race({**event, "series_summary": "Something else"}) is None


def test_mlb_probable_starters_face_each_other_between_their_team_logos(boxes):
    event = {"team_a_code": "MIL", "team_b_code": "TB", "team_a_logo": "mil.png", "team_b_logo": "tb.png",
             "probable_a": "J. Misiorowski", "probable_b": "",
             "probable_a_stats": {"hand": "R", "post": {"w": 1, "l": 0, "era": "2.70"}}}
    logos = []
    plugin = _plugin()
    plugin._draw_team_logo = lambda _image, _draw, url, x, y, size, *_args: logos.append((url, x, size))
    image = Image.new("RGB", (556, 268), COLORS["paper"])
    draw = ImageDraw.Draw(image)
    plugin._draw_mlb_probables(image, draw, (28, 150, 342, 180), event, plugin._mlb_spec())

    _assert_fits(draw, boxes)
    texts = {text: box for box, text, _font in boxes}
    assert {"SP", "VS", "J. Misiorowski", "待定"} <= set(texts)
    line = next(text for text in texts if "ERA 2.70" in text)
    assert texts[line][0] == texts["J. Misiorowski"][0] and texts[line][1] > texts["J. Misiorowski"][1]
    # Each team's logo at its own end; the unannounced starter's name is centred on its side.
    assert [(url, size) for url, _x, size in logos] == [("mil.png", 22), ("tb.png", 22)]
    assert logos[0][1] < texts["J. Misiorowski"][0] and logos[1][1] >= texts["待定"][2]
    assert texts["待定"][1] == 150 and texts["待定"][3] == 180


def test_mlb_series_race_takes_the_ticker_place_with_no_other_games(boxes):
    sample_now = datetime(2026, 10, 28, 12, 0, tzinfo=LA)
    games = []
    for number, (day, summary) in enumerate(((23, ""), (24, "MIL leads 1-0"), (26, "MIL leads 2-0"), (27, "MIL leads 3-0"),
                                             (28, "MIL leads 3-1")), start=1):
        game = _mlb_game(gamePk=900 + number, gameDate=f"2026-10-{day}T{'00' if day < 28 else '23'}:08:00Z",
                         description=f"World Series Game {number}", gamesInSeries=7,
                         seriesStatus={"result": summary, "shortDescription": f"World Series Game {number}"},
                         status={"abstractGameState": "Final" if day < 28 else "Preview",
                                 "detailedState": "Final" if day < 28 else "Scheduled",
                                 "codedGameState": "F" if day < 28 else "S"})
        game["teams"] = {"away": {**game["teams"]["away"], "team": {"name": "Milwaukee Brewers"}},
                         "home": {**game["teams"]["home"], "team": {"name": "Tampa Bay Rays"}}}
        games.append(game)
    parsed = SportsDashboard._parse_mlb_scoreboard({"dates": [{"games": games}]}, LA)
    card = _hub_card("MLB", parsed, sample_now)
    assert card["main"]["series_game"] == "World Series Game 5"
    _render(lambda plugin, image, draw: plugin._draw_mlb_standalone_panel(
        image, draw, (0, 0, 555, 267), card, "HUB LIVE", sample_now))
    texts = [text for _box, text, _font in boxes]
    assert "再胜 1 场夺冠" in texts and "再输 1 场出局" in texts
    assert "AROUND MLB" not in texts and not any("No other" in text for text in texts)


@pytest.mark.parametrize(("innings", "names"), [
    (9, ("坦帕湾光芒", "密尔沃基酿酒人")),
    (12, ("光芒", "酿酒人")),
])
@pytest.mark.parametrize("state", ["in", "post"])
def test_mlb_line_table_names_both_teams_in_full_chinese_while_the_innings_fit(innings, names, state, boxes):
    event = {"state": state, "team_a_code": "TB", "team_b_code": "MIL", "scheduled_innings": 9, "inning": innings,
             "inning_state": "Top", "innings": [(0, 1)] * innings, "wins_a": innings, "wins_b": innings}
    image, draw = _render(lambda plugin, image, draw: plugin._draw_mlb_line_table(
        image, draw, (28, 41, 342), event, "live" if state == "in" else "final", plugin._mlb_spec()))

    _assert_fits(draw, boxes)
    assert [text for _box, text, _font in boxes if not text.isascii()] == list(names)
    assert not {"TB", "MIL"} & {text for _box, text, _font in boxes}


@pytest.mark.parametrize(("event", "draw_row", "expected"), [
    ({"state": "post", "wins_a": 3, "wins_b": 4, "decisions": [
        {"label": "W", "name": "T. Megill"}, {"label": "L", "name": "P. Fairbanks"}, {"label": "S", "name": "D. Williams"}]},
     "_draw_mlb_decisions", [("W", "T. Megill", "mil.png"), ("L", "P. Fairbanks", "tb.png"), ("S", "D. Williams", "mil.png")]),
    ({"state": "in", "inning_state": "Top", "current_pitcher": "J. Misiorowski", "current_batter": "J. Caminero"},
     "_draw_mlb_matchup", [("P", "J. Misiorowski", "mil.png"), ("AB", "J. Caminero", "tb.png")]),
    ({"state": "in", "inning_state": "Middle", "current_pitcher": "J. Misiorowski", "current_batter": "J. Caminero"},
     "_draw_mlb_matchup", [("P", "J. Misiorowski", None), ("AB", "J. Caminero", None)]),
])
def test_mlb_people_rows_put_an_icon_before_each_name_and_the_team_logo_after(event, draw_row, expected, boxes):
    event = {"team_a_code": "TB", "team_b_code": "MIL", "team_a_logo": "tb.png", "team_b_logo": "mil.png", **event}
    logos = []
    plugin = _plugin()
    plugin._draw_team_logo = lambda _image, _draw, url, x, *_args: logos.append((x, url))
    image = Image.new("RGB", (556, 268), COLORS["paper"])
    draw = ImageDraw.Draw(image)
    getattr(plugin, draw_row)(image, draw, (28, 150, 342, 166), event, plugin._mlb_spec())

    _assert_fits(draw, boxes)
    assert not {label for label, _name, _url in expected} & {text for _box, text, _font in boxes}
    names = [(box, text, font) for box, text, font in boxes if text in {name for _label, name, _url in expected}]
    assert [text for _box, text, _font in names] == [name for _label, name, _url in expected]
    signature = {"W": "G", "L": "R", "S": "O", "P": "R", "AB": "T"}
    for (box, _text, _font), (label, _name, _url) in zip(names, expected):
        icon = set(image.crop((box[0] - BASEBALL_ICON_SIZE - 4, 150, box[0] - 4, 166)).get_flattened_data())
        assert BASEBALL_ICON_FILLS[signature[label]] in icon, label
    assert [url for _x, url in logos] == [url for _label, _name, url in expected if url]
    for (x, _url), (box, text, font) in zip(logos, names):
        assert x >= box[0] + SportsDashboard._text_width(draw, text, font)


def test_baseball_icons_are_whole_16px_tiles_with_a_theme_outline():
    for name, rows in BASEBALL_ICONS.items():
        assert len(rows) == BASEBALL_ICON_SIZE and {len(row) for row in rows} == {BASEBALL_ICON_SIZE}, name
        assert set("".join(rows)) <= {".", "K", *BASEBALL_ICON_FILLS}, name
        night = baseball_icon(name, DEEP_NIGHT_COLORS["border"])
        assert night.size == (BASEBALL_ICON_SIZE, BASEBALL_ICON_SIZE)
        assert (*DEEP_NIGHT_COLORS["border"], 255) in set(night.get_flattened_data()), name


def test_mlb_series_side_names_the_team_in_statsapis_result():
    event = {"team_a_code": "TB", "team_b_code": "MIL"}
    assert SportsDashboard._mlb_series_side({**event, "series_summary": "MIL wins 4-0"}) == "b"
    assert SportsDashboard._mlb_series_side({**event, "series_summary": "TB leads 2-1"}) == "a"
    assert SportsDashboard._mlb_series_side({**event, "series_summary": "Series tied 2-2"}) == ""
    assert SportsDashboard._mlb_series_side({**event, "series_summary": "CLE leads 2-1"}) == ""


def test_mlb_live_and_final_cards_fill_the_spare_band_with_the_ballpark():
    assert Path(LOCAL_MLB_BALLPARK_STRIP_PATH).is_file()
    event = {"state": "post", "team_a_code": "TB", "team_b_code": "MIL", "wins_a": 3, "wins_b": 4,
             "innings": [(0, 1)] * 9, "scheduled_innings": 9, "decisions": [{"label": "W", "name": "T. Megill"}]}
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_mlb_scoreboard_card(
        image, draw, (12, 57, 352, 260), event, NOW, plugin._mlb_spec()))

    band = image.crop((28, 185, 342, 236))
    assert sum(1 for pixel in band.get_flattened_data() if pixel != COLORS["panel"]) > 2000


def test_mlb_footer_bills_the_game_in_official_marks_else_the_text_line(boxes):
    def footer(**fields):
        boxes.clear()
        game = _game("MLB", **{"series_game": "World Series Game 6", **fields})
        image, _draw = _render(lambda plugin, image, draw: plugin._draw_mlb_footer(image, draw, (28, 220, 342, 248), game, "scheduled"))
        return image.crop((28, 220, 342, 248)), [text for _box, text, _font in boxes]

    ballpark, texts = footer(venue="American Family Field")
    # Series mark, game number and the ballpark's logo, its yellow roofline as printed.
    assert texts == ["GAME 6"]
    assert any(red > 200 and 150 < green < 220 and blue < 110 for red, green, blue in ballpark.get_flattened_data())
    _named, texts = footer(venue="Rice Park")
    assert texts == ["GAME 6", "Rice Park"]
    park, texts = footer(venue="Oracle Park", series_game="")
    assert texts == [] and park.getchannel("R").getextrema()[1] > 150
    _line, texts = footer(venue="Rice Park", series_game="")
    assert texts == ["Rice Park"]


def test_mlb_series_rows_lead_with_the_game_date_and_keep_played_results(boxes):
    spec = _plugin()._mlb_spec()
    ahead = _game("MLB", start=NOW.replace(hour=17) + timedelta(days=3), series_game="World Series Game 6", broadcast="FOX")
    played = _game("MLB", "post", NOW - timedelta(days=1), series_game="World Series Game 2", team_a_code="TB",
                   team_b_code="MIL", wins_a=3, wins_b=4)

    def rows(height):
        _render(lambda plugin, image, draw: [plugin._draw_mlb_series_game_row(image, draw, (370, y, 545, y + height), event, NOW, spec)
                                             for y, event in ((20, ahead), (44, played))])
        return {text: font for _box, text, font in boxes}

    texts = rows(20)
    assert {"G6", "10/21", "周三 5:00 PM", "G2", "10/17"} <= set(texts)
    assert texts["10/21"].size == 13
    assert any(text.endswith("4-3") for text in texts)
    boxes.clear()
    assert rows(15)["10/21"].size == 10


def test_mlb_series_list_uses_roomy_rows_only_when_the_whole_series_fits(boxes):
    spec = _plugin()._mlb_spec()
    series = [_game("MLB", start=NOW + timedelta(days=number), series_game=f"World Series Game {number}") for number in range(1, 8)]
    main = {**series[0], "series_summary": "Series tied 0-0"}

    def date_sizes(games):
        boxes.clear()
        _render(lambda plugin, image, draw: plugin._draw_mlb_series_list(image, draw, (370, 55, 545, 260), main, games, NOW, spec))
        return {font.size for _box, text, font in boxes if re.fullmatch(r"\d\d/\d\d", text)}

    assert date_sizes(series[2:]) == {13}
    assert date_sizes(series) == {10}


@pytest.mark.parametrize("code", ["PL", "PD", "BL1", "SA", "FL1", "MLS"])
def test_club_header_cutouts_are_white_alpha_art(code):
    path = SportsDashboard._sport_header_cutout_path(f"CLUB_{code}")
    assert path == LOCAL_CLUB_HEADER_CUTOUT_PATHS[code]
    with Image.open(path) as source:
        cutout = source.convert("RGBA")
    assert cutout.height >= 38 and cutout.width > 3 * cutout.height
    opaque = {pixel[:3] for pixel in cutout.get_flattened_data() if pixel[3] > 0}
    assert opaque == {(255, 255, 255)}


def test_tv_network_parts_read_each_feeds_shorthand():
    assert tv_network_parts("ESPN/ABC/Disney+") == [("ESPN", "espn"), ("ABC", "abc"), ("Disney+", "disney_plus")]
    assert tv_network_parts("TBS / HBO MAX") == [("TBS", "tbs"), ("HBO MAX", "hbo_max")]
    assert [key for _name, key in tv_network_parts("NFL Net")] == ["nfl_network"]
    assert [key for _name, key in tv_network_parts("ESPN+")] == ["espn_plus"]
    assert [key for _name, key in tv_network_parts("Golf Chnl")] == ["golf_channel"]
    assert tv_network_parts("KJZZ-TV") == [("KJZZ-TV", None)]
    assert tv_network_parts("") == []


def test_tv_network_aliases_point_at_bundled_logos():
    assert set(TV_NETWORK_ALIASES) == {path.stem for path in Path(LOCAL_TV_LOGO_DIR).glob("*.png")}


def test_tv_tile_shows_network_logos_and_names_a_network_without_one(monkeypatch, tmp_path, boxes):
    logo = Image.new("RGBA", (40, 20), (0, 0, 0, 0))
    logo.paste((200, 30, 30, 255), (4, 4, 36, 16))
    logo.save(tmp_path / "nfl_network.png")
    monkeypatch.setattr(scorebug_kit_module, "LOCAL_TV_LOGO_DIR", str(tmp_path))
    spec = _plugin()._football_spec("NFL")
    image, draw = _render(lambda plugin, image, draw: plugin._draw_kit_tiles(
        draw, (20, 20, 320, 60), [("KICKOFF", "IN 2D"), ("TV", "NFL Net/Peacock")], spec, image=image))

    texts = [text for _box, text, _font in boxes]
    assert "NFL Net" not in texts and "Peacock" in texts
    assert (200, 30, 30) in set(image.crop((170, 34, 320, 56)).get_flattened_data())


def test_tv_tile_keeps_the_text_when_no_network_has_a_logo(monkeypatch, tmp_path, boxes):
    monkeypatch.setattr(scorebug_kit_module, "LOCAL_TV_LOGO_DIR", str(tmp_path))
    spec = _plugin()._football_spec("NFL")
    _render(lambda plugin, image, draw: plugin._draw_kit_tiles(draw, (20, 20, 320, 60), [("TV", "KJZZ-TV")], spec, image=image))

    assert "KJZZ-TV" in [text for _box, text, _font in boxes]


def test_venue_line_shows_the_arenas_own_logo_else_its_name():
    assert {path.stem for path in Path(LOCAL_VENUE_LOGO_DIR).glob("*.png")} == set(VENUE_LOGO_KEYS.values())
    chase, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_venue(image, draw, (20, 20, 260, 34), "Chase Center"))
    # Chase's blue octagon sits between the two words.
    assert any(blue > 150 and red < 60 for red, _green, blue in chase.crop((20, 20, 260, 34)).get_flattened_data())
    other, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_venue(image, draw, (20, 20, 260, 34), "Accor Arena"))
    assert not any(blue > 150 and red < 60 for red, _green, blue in other.crop((20, 20, 260, 34)).get_flattened_data())
    assert len(set(other.crop((20, 20, 260, 34)).get_flattened_data())) > 2


def test_wnba_series_rows_lead_with_the_game_date_and_keep_the_networks_small(boxes):
    spec = _plugin()._basketball_spec("WNBA")
    game = _game("WNBA", start=NOW.replace(hour=17) + timedelta(days=3), headline="WNBA Finals - Game 6",
                 broadcast="USA Net / CNBC")
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_wnba_series_game_row(
        image, draw, (20, 20, 300, 40), game, NOW, spec))

    texts = [text for _box, text, _font in boxes]
    assert "10/21" in texts and "周三 5:00 PM" in texts
    assert "6" in texts and "G6" not in texts
    date_font = next(font for _box, text, font in boxes if text == "10/21")
    assert date_font.size == 13
    # The networks' logos stay within a compact row's height, centred on the row.
    logos = image.crop((154, 20, 300, 40)).convert("L").point(lambda value: 255 if value < 200 else 0).getbbox()
    assert logos and logos[3] - logos[1] <= 12


def _summary_game(event_id, date, state, *teams):
    return {"id": event_id, "date": date, "statusType": {"state": state},
            "competitors": [{"team": {"abbreviation": code, "displayName": name}, "score": score, "winner": winner}
                            for code, name, score, winner in teams]}


def test_a_playoff_series_history_comes_compact_from_one_game_summary():
    board = {"events": [
        {"id": "9", "date": "2026-10-24T17:00Z", "competitions": [{"series": {"type": "playoff"},
                                                                   "status": {"type": {"state": "post"}}}]},
        {"id": "12", "date": "2026-10-30T00:00Z", "competitions": [{"series": {"type": "playoff"},
                                                                    "status": {"type": {"state": "pre"}}}]},
        {"id": "11", "date": "2026-10-27T00:00Z", "competitions": [{"series": {"type": "playoff"},
                                                                    "status": {"type": {"state": "pre"}}}]},
    ]}
    assert SportsDashboard._wnba_series_event_id(board) == "11"
    assert SportsDashboard._wnba_series_event_id({"events": [board["events"][0]]}) == "9"
    assert SportsDashboard._wnba_series_event_id({"events": [{"id": "5", "competitions": [{}]}]}) == ""
    summary = {"boxscore": {"huge": "x" * 1000}, "seasonseries": [
        {"type": "season", "events": [_summary_game("1", "2026-06-25T02:00:00Z", "post",
                                                    ("GS", "Golden State Valkyries", "77", True),
                                                    ("ATL", "Atlanta Dream", "66", False))]},
        {"type": "playoff", "title": "Playoff Series", "summary": "Series tied 1-1", "events": [
            _summary_game("10", "2026-10-17T19:30:00Z", "post", ("GS", "Golden State Valkyries", "68", True),
                          ("ATL", "Atlanta Dream", "64", False)),
            _summary_game("11", "2026-10-20T00:00:00Z", "post", ("GS", "Golden State Valkyries", "65", False),
                          ("ATL", "Atlanta Dream", "79", True)),
            _summary_game("12", "2026-10-27T00:00:00Z", "pre", ("GS", "Golden State Valkyries", "0", None),
                          ("ATL", "Atlanta Dream", "0", None)),
        ]},
    ]}

    series = SportsDashboard._compact_wnba_series(summary, "11")
    assert "boxscore" not in json.dumps(series) and len(series["games"]) == 3
    assert SportsDashboard._compact_wnba_series(summary, "99") == {}
    games = SportsDashboard._parse_wnba_series(series, LA)
    assert [game["number"] for game in games] == [1, 2, 3]
    assert [game["state"] for game in games] == ["final", "final", "scheduled"]
    assert games[1]["winner"] == "ATL" and games[1]["scores"] == {"GS": 65, "ATL": 79}
    assert games[2]["scores"] == {} and games[2]["start"].tzinfo is not None


def test_the_hub_fetch_adds_the_playoff_series_from_one_game_summary(monkeypatch):
    import plugins.sports_dashboard.offseason_hub as offseason_hub_module

    calls = []
    board = {"events": [{"id": "11", "date": "2026-10-27T00:00Z",
                         "competitions": [{"series": {"type": "playoff"}, "status": {"type": {"state": "pre"}}}]}]}
    summary = {"seasonseries": [{"type": "playoff", "events": [
        _summary_game("11", "2026-10-27T00:00:00Z", "pre", ("GS", "Golden State Valkyries", "0", None),
                      ("ATL", "Atlanta Dream", "0", None))]}]}

    def fetch(_session, url, params):
        calls.append((url, params))
        return summary if url.endswith("/wnba/summary") else (board if "/wnba/" in url else {})

    monkeypatch.setattr(offseason_hub_module, "fetch_scoreboard", fetch)
    monkeypatch.setattr(offseason_hub_module, "get_http_session", lambda: None)
    plugin = _plugin()
    monkeypatch.setattr(plugin, "_record_offseason_hub_call", lambda *_args: None)
    payload = plugin._fetch_offseason_hub_payload({}, LA, "key", datetime(2026, 10, 26, 18, tzinfo=timezone.utc))

    assert [params for url, params in calls if url.endswith("/summary")] == [{"event": "11"}]
    assert payload["payloads"]["wnba_series"]["games"][0]["id"] == "11"
    assert "wnba_series" not in payload["errors"]


@pytest.mark.parametrize("fails", [False, True])
def test_the_hub_fetch_adds_the_probable_starters_records_from_one_people_request(monkeypatch, fails):
    import plugins.sports_dashboard.offseason_hub as offseason_hub_module

    calls = []
    board = {"dates": [{"games": [_pitcher_game(5, "2026-10-28T23:08:00Z", "Preview", 694819, 656876)]}]}
    people = {"people": [{"id": 694819, "pitchHand": {"code": "R"}, "stats": []}]}

    def fetch(_session, url, params):
        calls.append((url, params))
        if url.endswith("/people"):
            if fails:
                raise RuntimeError("people down")
            return people
        return board if "statsapi.mlb.com" in url else {}

    monkeypatch.setattr(offseason_hub_module, "fetch_scoreboard", fetch)
    monkeypatch.setattr(offseason_hub_module, "get_http_session", lambda: None)
    plugin = _plugin()
    monkeypatch.setattr(plugin, "_record_offseason_hub_call", lambda *_args: None)
    payload = plugin._fetch_offseason_hub_payload({}, LA, "key", datetime(2026, 10, 28, 18, tzinfo=timezone.utc))

    asked = [(url, params) for url, params in calls if url.endswith("/people")]
    assert asked == [("https://statsapi.mlb.com/api/v1/people",
                      {"personIds": "694819,656876", "hydrate": offseason_hub_module.MLB_PITCHER_HYDRATE})]
    if fails:
        assert "mlb_pitchers" not in payload["payloads"] and "people down" in payload["errors"]["mlb_pitchers"]
    else:
        assert payload["payloads"]["mlb_pitchers"] == {"694819": {"hand": "R"}}
        parsed = SportsDashboard._parse_offseason_hub_payload(payload, LA, datetime(2026, 10, 28, 11, tzinfo=LA))
        assert parsed["mlb"]["events"][0]["probable_a_stats"] == {"hand": "R"}


def test_series_tracker_slots_show_each_played_games_winner_score_and_date(boxes):
    spec = _plugin()._basketball_spec("WNBA")
    main = {"team_a_code": "ATL", "team_b_code": "GS", "team_a_color": "#C8102E", "team_b_color": "#4B2E83",
            "headline": "WNBA Finals - Game 3", "start": NOW.replace(hour=17)}
    history = SportsDashboard._wnba_series_slots([
        {"number": 1, "start": NOW - timedelta(days=4), "state": "final", "codes": ["GS", "ATL"],
         "scores": {"GS": 68, "ATL": 64}, "winner": "GS"},
        {"number": 2, "start": NOW - timedelta(days=2), "state": "final", "codes": ["GS", "ATL"],
         "scores": {"GS": 65, "ATL": 79}, "winner": "ATL"},
        {"number": 3, "start": NOW.replace(hour=17), "state": "scheduled", "codes": ["ATL", "GS"], "scores": {},
         "winner": ""},
        {"number": 4, "start": NOW.replace(hour=17) + timedelta(days=3), "state": "scheduled", "codes": ["ATL", "GS"],
         "scores": {}, "winner": ""},
    ], main)
    _render(lambda plugin, image, draw: plugin._draw_basketball_series_slots(
        image, draw, (20, 20, 300, 60), main, [], 7, spec, history, NOW))

    texts = [text for _box, text, _font in boxes]
    # Each game is a numbered tank top, not a "G1" caption.
    assert {"68-64", "79-65", "1", "2", "3", "7"} <= set(texts)
    assert not any(text.startswith("G") and text[1:].isdigit() for text in texts)
    assert {"10/14", "10/16", "10/18", "10/21"} <= set(texts)
    assert "今天" in texts and "5:00" in texts and "周三" in texts
    # Another series' history (other teams) is ignored.
    assert SportsDashboard._wnba_series_slots([{"number": 1, "codes": ["MIN", "NY"]}], main) == {}


def test_scoreboard_groups_later_games_under_one_day_tab_and_each_kickoff_once(boxes):
    sunday = (NOW + timedelta(days=7)).replace(hour=10, minute=0)
    games = [_ticker_game("SF", "ATL", 0, start=sunday), _ticker_game("CLE", "TEN", 0, start=sunday),
             _ticker_game("TB", "CAR", 0, start=sunday.replace(hour=13, minute=5)),
             _ticker_game("NYG", "HOU", 0, start=sunday + timedelta(days=1, hours=7, minutes=15))]
    assert SportsDashboard._kit_day_slot(games[0], NOW) == ("SUN", "10:00")
    assert SportsDashboard._kit_day_slot(_ticker_game("A", "B", 2), NOW) is None
    spec = _plugin()._football_spec("NFL")
    _render(lambda plugin, image, draw: plugin._draw_kit_scoreboard_column(image, draw, (300, 20, 540, 200), games, NOW, spec))

    texts = [text for _box, text, _font in boxes]
    _assert_fits(ImageDraw.Draw(Image.new("RGB", (1, 1))), boxes)
    assert texts.count("SUN") == 1 and texts.count("10:00") == 1
    assert "13:05" in texts and "MON" in texts and "17:15" in texts


def test_a_scoreboard_row_shows_todays_networks_as_their_logos(boxes):
    spec = _plugin()._football_spec("NFL")

    def column(broadcasts):
        games = [_ticker_game(code, "CIN", 2, broadcast=broadcast) for code, broadcast in zip(("TEN", "IND"), broadcasts)]
        boxes.clear()
        image, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_scoreboard_column(
            image, draw, (300, 20, 540, 200), games, NOW, spec))
        return image, [text for _box, text, _font in boxes]

    shown, texts = column(["CBS", "Local"])
    # CBS has a bundled logo and stands as it under the kickoff; a network without one stays in text.
    assert "CBS" not in texts and "Local" in texts
    plain, _texts = column(["", "Local"])
    assert shown.tobytes() != plain.tobytes()


def test_a_game_yet_to_start_shows_its_stadiums_logo_where_its_scores_will_go(boxes):
    spec = _plugin()._football_spec("NFL")
    games = [_ticker_game("MIN", "DET", 2, venue="Ford Field"), _ticker_game("KC", "DEN", 2, venue="Nowhere Park")]
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_scoreboard_column(
        image, draw, (300, 20, 540, 200), games, NOW, spec))
    texts = [text for _box, text, _font in boxes]
    boxes.clear()
    plain, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_scoreboard_column(
        image, draw, (300, 20, 540, 200), [{**game, "venue": ""} for game in games], NOW, spec))

    # Ford Field's logo stands at the right of its row; the names are drawn as without it.
    assert image.crop((470, 20, 540, 200)).tobytes() != plain.crop((470, 20, 540, 200)).tobytes()
    assert texts == [text for _box, text, _font in boxes]
    assert SportsDashboard._kit_venue_logo(_plugin(), "GEHA Field at Arrowhead Stadium", (60, 20)) is not None


@pytest.mark.parametrize("sport", ["MLB", "NBA", "WNBA", "NFL", "NCAA"])
def test_every_ticker_sport_has_mascot_filler_art(sport):
    with Image.open(LOCAL_SPARE_FILLER_PATHS[sport]) as source:
        art = source.convert("RGBA")
    assert art.height >= 130 and art.getchannel("A").getextrema() == (0, 255)


@pytest.mark.parametrize("count", [0, 1, 3])
def test_short_ticker_fills_the_room_below_its_rows_with_mascot_art(count):
    games = [_ticker_game("TB", "MIL", 4 + index) for index in range(count)]
    spec = _plugin()._mlb_spec()
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_ticker(image, draw, (300, 20, 480, 260), games, NOW, spec))

    below = image.crop((300, 43 + max(1, count) * 17 + 8, 480, 260))
    assert sum(1 for pixel in below.get_flattened_data() if pixel != COLORS["paper"]) > 3000


def test_countdown_and_total_tiles_draw_cards_and_units(boxes):
    assert SportsDashboard._kit_countdown_parts("IN 2D 8H") == [("2", "D"), ("8", "H")]
    assert SportsDashboard._kit_countdown_parts("IN 45M") == [("45", "M")]
    assert SportsDashboard._kit_countdown_parts("SOON") == []
    spec = _plugin()._football_spec("NFL")
    image, draw = _render(lambda plugin, image, draw: plugin._draw_kit_tiles(
        draw, (20, 20, 320, 56), [("KICKOFF", "IN 1H 40M"), ("O/U", "51.5"), ("SPREAD", "SOON")], spec))

    _assert_fits(draw, boxes)
    texts = [text for _box, text, _font in boxes]
    assert ["1", "H", "40", "M"] == [text for text in texts if text in {"1", "H", "40", "M"}]
    assert "IN 1H 40M" not in texts and "51.5" in texts and "PTS" in texts and "SOON" in texts


def test_basketball_leaders_per_team_and_for_the_game():
    def competitor(points, name):
        return {"leaders": [{"name": "points", "leaders": [{"value": points, "displayValue": str(points), "athlete": {"shortName": name}}]}]}

    away, home = competitor(21, "H. Gonzalez"), competitor(27, "J. Embiid")
    assert SportsDashboard._basketball_team_leaders(away) == [{"label": "PTS", "name": "H. Gonzalez", "value": "21"}]
    assert SportsDashboard._basketball_game_leaders(away, home) == [{"label": "PTS", "name": "J. Embiid", "value": "27", "side": "b"}]


def test_basketball_series_helpers():
    main = {"team_a_code": "ATL", "team_b_code": "GS", "headline": "WNBA Finals - Game 2", "series_summary": "GS leads series 1-0", "series_length": 7, "state": "pre"}
    game_one = {"team_a_code": "ATL", "team_b_code": "GS", "headline": "WNBA Finals - Game 1", "state": "post", "wins_a": 64, "wins_b": 68, "start": NOW - timedelta(days=1)}
    other = {"team_a_code": "LV", "team_b_code": "SEA", "headline": "Regular Season", "state": "post", "start": NOW}
    series = SportsDashboard._basketball_series_games([main, game_one, other], main)

    assert series == [game_one, main] or series == [main, game_one]
    assert SportsDashboard._basketball_game_number(main) == 2
    assert SportsDashboard._basketball_series_title(main) == "WNBA FINALS"
    assert SportsDashboard._basketball_series_wins(main, series) == {"a": 0, "b": 1}
    assert SportsDashboard._basketball_series_label(main) == "GS LEADS 1-0"


def test_basketball_clutch_flag_and_ticker_clock():
    assert SportsDashboard._basketball_is_clutch({"period": 4, "wins_a": 100, "wins_b": 104}) is True
    assert SportsDashboard._basketball_is_clutch({"period": 3, "wins_a": 100, "wins_b": 101}) is False
    spec = _plugin()._basketball_spec("NBA")
    later = {"state": "pre", "start": NOW + timedelta(days=1, hours=6, minutes=30)}
    assert SportsDashboard._kit_ticker_clock(later, NOW, spec)[0] == "MON 18:30"


def test_pga_parse_rounds_dates_and_calendar():
    parsed = SportsDashboard._parse_pga_scoreboard(_sample_pga_scoreboard_payload(), LA, NOW)
    row = parsed["events"][0]["leaderboard"][0]
    assert isinstance(row["rounds"], list)
    event = {"start": datetime(2026, 10, 8, 4, 0, tzinfo=timezone.utc).astimezone(LA), "end": datetime(2026, 10, 11, 4, 0, tzinfo=timezone.utc).astimezone(LA)}
    assert SportsDashboard._pga_dates_label(event) == "10/08–10/11"
    assert SportsDashboard._pga_pill_label(event, "scheduled", NOW) == "THU 10/08"
    assert SportsDashboard._pga_row_rounds_label({"rounds": ["-3", "-4"]}, "final") == "R1 -3  R2 -4"
    assert SportsDashboard._pga_row_rounds_label({"thru": "14", "today": "-2"}, "live") == "THRU 14  TODAY -2"


def test_f1_labels_and_team_inks():
    assert SportsDashboard._f1_grand_prix_zh("United States Grand Prix") == "美国大奖赛"
    assert SportsDashboard._f1_grand_prix_zh("Made Up Grand Prix") == "Made Up Grand Prix"
    assert SportsDashboard._f1_team_ink_key("McLaren") == "amber"
    assert SportsDashboard._f1_team_ink_key("Scuderia Ferrari") == "red"
    assert SportsDashboard._f1_team_ink_key("") == "text"
    assert SportsDashboard._f1_gap_label({"gap": "7.335"}, 2, False) == "+7.335"
    assert SportsDashboard._f1_gap_label({"gap": "1:42:00.785"}, 1, False) == "1:42:00.785"
    assert SportsDashboard._f1_gap_label({"gap": "0.1"}, 1, True) == "LEADER"


def test_f1_knows_portugal_and_turkey_of_the_2027_calendar(boxes):
    from plugins.sports_dashboard.f1_render import F1_CIRCUITS, _circuit_shape

    for race_name, zh, circuit, locality, country, flag in (
        ("Portuguese Grand Prix", "葡萄牙大奖赛", "portimao", "Portimão", "Portugal", "pt.png"),
        ("Turkish Grand Prix", "土耳其大奖赛", "istanbul", "Istanbul", "Turkey", "tr.png"),
    ):
        race = {"season": "2027", "round": "10", "race_name": race_name, "circuit_id": circuit, "circuit_name": circuit,
                "locality": locality, "country": country, "sessions": []}
        assert SportsDashboard._f1_country_flag_path(race).endswith(flag)
        assert _circuit_shape(circuit)
        boxes.clear()
        _render(lambda plugin, image, draw: plugin._draw_f1_compact_panel(
            image, draw, (0, 0, 555, 267), {"status": "NEXT", "main_race": race, "weekend_sessions": []}, "JOLPICA LIVE", NOW))
        assert {zh, F1_CIRCUITS[circuit][0], F1_CIRCUITS[circuit][1]} <= {text for _box, text, _font in boxes}


class _Jolpica:
    """Jolpica's "current" season: ``answers`` by the path's last word, 404 without one."""

    def __init__(self, answers):
        self.answers = answers

    def get(self, url, **_kwargs):
        data = self.answers.get(url.rsplit("/", 1)[-1])

        def raise_for_status():
            if data is None:
                raise RuntimeError("404 Client Error")

        return SimpleNamespace(status_code=404 if data is None else 200, json=lambda: data, raise_for_status=raise_for_status)


def test_f1_between_seasons_keeps_the_last_one_until_the_new_one_has_its_own(monkeypatch, tmp_path, boxes, caplog):
    from plugins.sports_dashboard import f1

    plugin = _plugin()
    monkeypatch.setattr(plugin, "_f1_jolpica_cache_path", lambda: tmp_path / "jolpica.json")
    monkeypatch.setattr(plugin, "_f1_jolpica_state_path", lambda: tmp_path / "state.json")
    last = _sample_f1_jolpica_bundle()
    last["driver_standings"]["MRData"]["StandingsTable"]["StandingsLists"][0].update(season="2026", round="22")

    def expire():
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        kept = {**last, "cache_key": plugin._f1_jolpica_cache_key({}, LA), "fetched_at": yesterday}
        (tmp_path / "jolpica.json").write_text(json.dumps(kept), encoding="utf-8")

    empty_table = {"MRData": {"StandingsTable": {"season": "2027", "StandingsLists": []}}}
    # As it answers for 2027 on 1 January: no races, no standings, and 404 for the last result.
    answers = {"current.json": {"MRData": {"RaceTable": {"season": "2027", "Races": []}}},
               "driverstandings.json": empty_table, "constructorstandings.json": empty_table}
    monkeypatch.setattr(f1, "get_http_session", lambda: _Jolpica(answers))
    sections = ("schedule", "results", "driver_standings", "constructor_standings")

    expire()
    payload, state, _fetched = plugin._load_f1_jolpica_bundle({}, LA)
    assert state == "JOLPICA LIVE" and all(payload[key] == last[key] for key in sections)
    # That was a good reading: the next render asks nothing.
    assert plugin._load_f1_jolpica_bundle({}, LA)[1] == "JOLPICA CACHE"

    # The new calendar shows at once, months before its first result, beside the last standings.
    calendar = json.loads(json.dumps(last["schedule"]).replace("2026", "2027"))
    answers["current.json"] = calendar
    expire()
    payload, state, _fetched = plugin._load_f1_jolpica_bundle({}, LA)
    assert state == "JOLPICA LIVE" and payload["schedule"] == calendar
    assert all(payload[key] == last[key] for key in sections[1:])
    january = datetime(2027, 1, 20, 12, 0, tzinfo=LA)
    selected = SportsDashboard._select_f1_events(SportsDashboard._parse_f1_jolpica_bundle(payload, LA), january)
    assert selected["main_race"]["season"] == "2027"
    _render(lambda plugin, image, draw: plugin._draw_f1_compact_panel(image, draw, (0, 0, 555, 267), selected, state, january))
    assert "DRIVERS 2026" in [text for _box, text, _font in boxes]

    # A device without a kept reading shows the new calendar, not the built-in one.
    (tmp_path / "jolpica.json").unlink()
    parsed, state = plugin._load_f1_events({}, LA)
    assert state == "JOLPICA LIVE" and parsed["races"][0]["season"] == "2027" and parsed["last_result"] is None

    # Any other failure keeps the last reading and says so in the log.
    del answers["driverstandings.json"]
    expire()
    caplog.clear()
    assert plugin._load_f1_jolpica_bundle({}, LA)[1] == "JOLPICA STALE"
    assert "F1 Jolpica refresh failed" in caplog.text


def test_f1_selection_marks_the_race_weekend():
    data = SportsDashboard._parse_f1_jolpica_bundle(_sample_f1_jolpica_bundle(), LA)
    race_start = data["races"][0]["race_start"]
    assert SportsDashboard._select_f1_events(data, race_start - timedelta(days=1))["weekend"] is True
    assert SportsDashboard._select_f1_events(data, race_start - timedelta(days=30))["weekend"] is False


# Rendering ----------------------------------------------------------------------


@pytest.fixture
def boxes(monkeypatch):
    recorded = []
    original = SportsDashboard._draw_text_in_box

    def capture(draw, box, text, font, color, align="left"):
        recorded.append((tuple(box), str(text), font))
        return original(draw, box, text, font, color, align=align)

    monkeypatch.setattr(SportsDashboard, "_draw_text_in_box", staticmethod(capture))
    return recorded


def _render(draw_panel, colors=DAY_COLORS):
    plugin = _plugin()
    plugin._draw_team_logo = lambda *_args, **_kwargs: None
    token = _ACTIVE_COLORS.set(colors)
    try:
        image = Image.new("RGB", (556, 268), COLORS["paper"])
        draw = ImageDraw.Draw(image)
        draw_panel(plugin, image, draw)
    finally:
        _ACTIVE_COLORS.reset(token)
    return image, draw


def _assert_fits(draw, recorded):
    assert recorded
    for box, text, font in recorded:
        assert SportsDashboard._text_width(draw, text, font) <= box[2] - box[0] + 1, (text, box)


def _hub_card(sport, parsed, now):
    return SportsDashboard._offseason_hub_card(sport, parsed, now)


def _panels():
    sample_now = datetime(2026, 6, 14, 13, 30, tzinfo=LA)
    mlb = _hub_card("MLB", SportsDashboard._parse_mlb_scoreboard(_sample_mlb_scoreboard_payload(), LA), sample_now)
    wnba = _hub_card("WNBA", SportsDashboard._parse_wnba_scoreboard(_sample_wnba_scoreboard_payload(), LA), sample_now)
    pga = _hub_card("PGA", SportsDashboard._parse_pga_scoreboard(_sample_pga_scoreboard_payload(), LA, sample_now), sample_now)
    ncaa = _hub_card("NCAA", SportsDashboard._parse_football_scoreboard(_sample_ncaa_scoreboard_payload(), LA, "NCAA"), sample_now)
    nba_events = SportsDashboard._parse_nba_espn_events(_sample_nba_scoreboard_payload(), LA)
    nba = SportsDashboard._select_nba_events(nba_events, nba_events[0]["start"] + timedelta(minutes=30))
    nba["offseason"] = False
    f1_data = SportsDashboard._parse_f1_jolpica_bundle(_sample_f1_jolpica_bundle(), LA)
    f1_now = datetime(2026, 6, 14, 6, 45, tzinfo=LA)
    f1 = SportsDashboard._select_f1_events(f1_data, f1_now)
    f1["leaderboard"] = SportsDashboard._parse_f1_openf1_snapshot(_sample_openf1_snapshot())["leaderboard"]
    return {
        "mlb": lambda plugin, image, draw: plugin._draw_mlb_standalone_panel(image, draw, (0, 0, 555, 267), mlb, "HUB LIVE", sample_now),
        "wnba": lambda plugin, image, draw: plugin._draw_wnba_standalone_panel(image, draw, (0, 0, 555, 267), wnba, "HUB LIVE", sample_now),
        "pga": lambda plugin, image, draw: plugin._draw_pga_standalone_panel(image, draw, (0, 0, 555, 267), pga, "HUB LIVE", sample_now),
        "ncaa": lambda plugin, image, draw: plugin._draw_ncaa_standalone_panel(image, draw, (0, 0, 555, 267), ncaa, "HUB LIVE", sample_now),
        "nba": lambda plugin, image, draw: plugin._draw_nba_compact_panel(image, draw, (0, 0, 555, 267), nba, "ESPN LIVE", nba_events[0]["start"] + timedelta(minutes=30)),
        "f1": lambda plugin, image, draw: plugin._draw_f1_compact_panel(image, draw, (0, 0, 555, 267), f1, "JOLPICA LIVE", f1_now),
    }


@pytest.mark.parametrize("panel", ["mlb", "wnba", "pga", "ncaa", "nba", "f1"])
@pytest.mark.parametrize("colors", [DAY_COLORS, DEEP_NIGHT_COLORS], ids=["day", "night"])
def test_each_panel_renders_with_every_text_inside_its_box(panel, colors, boxes):
    image, draw = _render(_panels()[panel], colors)

    _assert_fits(draw, boxes)
    content = set(image.crop((12, 57, 543, 260)).get_flattened_data())
    assert tuple(colors["text"]) in content


def _wall_games(count):
    sample_now = datetime(2026, 6, 14, 13, 30, tzinfo=LA)
    mlb = SportsDashboard._parse_mlb_scoreboard(_sample_mlb_scoreboard_payload(), LA)["events"]
    wnba = SportsDashboard._parse_wnba_scoreboard(_sample_wnba_scoreboard_payload(), LA)["events"]
    ncaa = SportsDashboard._parse_football_scoreboard(_sample_ncaa_scoreboard_payload(), LA, "NCAA")["events"]
    nba = SportsDashboard._parse_nba_espn_events(_sample_nba_scoreboard_payload(), LA)
    pool = [("MLB", event) for event in mlb] + [("WNBA", event) for event in wnba] + \
        [("NCAA", event) for event in ncaa] + [("NBA", event) for event in nba]
    pool = (pool * (1 + count // max(1, len(pool))))[:count]
    in_play = {"MLB": {"inning": 7, "inning_state": "top", "outs": 2},
               "NCAA": {"period": 3, "clock": "4:12"}}
    games = [{"sport": sport,
              "event": {**event, "state": "in", "wins_a": 3 + index, "wins_b": 2,
                        **in_play.get(sport, {"period": 4, "clock": "2:31"})},
              "tier": "S" if index == 0 else "C", "score": 160.0 if index == 0 else 100.0}
             for index, (sport, event) in enumerate(pool)]
    return games, sample_now


@pytest.mark.parametrize("count", [2, 3, 5, 9, 16])
@pytest.mark.parametrize("colors", [DAY_COLORS, DEEP_NIGHT_COLORS], ids=["day", "night"])
def test_live_wall_fits_every_game_label_in_its_box(count, colors, boxes):
    games, now = _wall_games(count)
    image, draw = _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), games, now), colors)

    _assert_fits(draw, boxes)
    assert any(f"{count} 场进行中" in text for _box, text, _font in boxes)
    assert tuple(colors["text"]) in set(image.crop((12, 57, 543, 260)).get_flattened_data())


def test_live_wall_decorates_empty_slots_with_league_art(monkeypatch):
    games, now = _wall_games(6)
    placeholders = []
    original = SportsDashboard._draw_wall_placeholder

    def spy(self, image, draw, box, sport):
        placeholders.append(sport)
        return original(self, image, draw, box, sport)

    monkeypatch.setattr(SportsDashboard, "_draw_wall_placeholder", spy)
    _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), games, now))

    # A featured game plus five cards leave one of six card slots empty.
    assert len(placeholders) == 1
    assert set(placeholders) <= {game["sport"] for game in games}


def test_four_small_wall_cards_fill_a_two_by_two_grid(monkeypatch):
    games, now = _wall_games(4)
    games = [{**game, "tier": "C"} for game in games]
    tiles, placeholders = [], []
    original = SportsDashboard._draw_wall_tile
    monkeypatch.setattr(SportsDashboard, "_draw_wall_tile",
                        lambda self, image, draw, box, game, now: (tiles.append(box), original(self, image, draw, box, game, now))[1])
    monkeypatch.setattr(SportsDashboard, "_draw_wall_placeholder", lambda *args, **_kwargs: placeholders.append(args))
    _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), games, now))

    assert len(tiles) == 4 and not placeholders
    assert len({box[0] for box in tiles}) == 2 and len({box[1] for box in tiles}) == 2


def test_a_narrow_wall_card_keeps_two_digit_scores_large_and_names_whole(boxes):
    games, now = _wall_games(5)
    games = [{**game, "tier": "C", "event": {**game["event"], "wins_a": 24, "wins_b": 31}} for game in games]
    _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), games, now))

    scores = [font for _box, text, font in boxes if text in {"24", "31"}]
    assert len(scores) == 10 and min(getattr(font, "size", 0) for font in scores) >= 18
    assert not any("…" in text for _box, text, _font in boxes)
    _assert_fits(ImageDraw.Draw(Image.new("RGB", (8, 8))), boxes)


def test_the_featured_wall_game_stands_in_its_sports_ground(monkeypatch):
    from plugins.sports_dashboard import lower_wall_render

    games, now = _wall_games(5)
    painted = []
    original = lower_wall_render.paint_card_backdrop

    def spy(image, box, kind, panel, *args, **kwargs):
        painted.append((box, kind))
        return original(image, box, kind, panel, *args, **kwargs)

    monkeypatch.setattr(lower_wall_render, "paint_card_backdrop", spy)
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), games, now))

    # The MLB game on top of the board takes the ballpark, inside its card's outline and stripe.
    # (the four smaller cards under it stand in their own sports' grounds).
    assert games[0]["sport"] == "MLB" and painted[0][1] == "baseball" and len(painted) == 5
    x1, y1, x2, y2 = painted[0][0]
    assert 12 + 9 <= x1 and x2 <= 543 and lower_wall_render.WALL_HEADER_HEIGHT <= y1
    assert y2 <= lower_wall_render.WALL_HEADER_HEIGHT + lower_wall_render.WALL_FEATURE_HEIGHT
    assert len(set(image.crop((x1, y1, x2, y2)).get_flattened_data())) > 40


def test_wall_cards_name_the_series_or_score_leader_and_show_network_logos(monkeypatch):
    games, now = _wall_games(9)
    mlb = next(game for game in games if game["sport"] == "MLB")
    ncaa = next(game for game in games if game["sport"] == "NCAA")
    code = str(mlb["event"].get("team_a_code") or "").upper()
    mlb = {**mlb, "event": {**mlb["event"], "series_summary": f"{code} leads 3-0", "broadcast": "FOX"}}
    ncaa = {**ncaa, "event": {**ncaa["event"], "wins_a": 3, "wins_b": 17, "broadcast": "ESPN2",
                              "record_a": "1-6", "record_b": "2-5"}, "tier": "C"}
    notes, networks = [], []
    original_note = SportsDashboard._draw_wall_team_note

    def note(self, image, draw, box, event, spec, side, tail):
        notes.append((event.get(f"team_{side}"), tail))
        return original_note(self, image, draw, box, event, spec, side, tail)

    monkeypatch.setattr(SportsDashboard, "_draw_wall_team_note", note)
    monkeypatch.setattr(SportsDashboard, "_draw_kit_broadcast_logos",
                        lambda self, image, draw, box, label, height: networks.append((label, height)))
    _image, draw = _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267),
                                                                                     [mlb, ncaa], now))

    # The series names its leader; the other game says who is ahead by how much, not the records.
    assert notes == [(mlb["event"]["team_a"], " 3-0 领先"), (ncaa["event"]["team_b"], " 领先 14 分")]
    assert networks == [("FOX", 14), ("ESPN2", 14)]
    assert SportsDashboard._wall_margin_label({"wins_a": 3, "wins_b": 3}) == "比分持平"
    assert SportsDashboard._wall_margin_label({"wins_a": None, "wins_b": 3}) == ""


def test_wall_slot_scenes_exist_for_every_wall_league():
    for sport, path in LOCAL_WALL_SLOT_FILLER_PATHS.items():
        with Image.open(path) as scene:
            assert scene.mode == "RGBA" and scene.height == 160, sport
            assert 2 <= scene.width / scene.height <= 3.2, sport
            assert scene.getchannel("A").getextrema()[0] == 0, sport


def test_wall_cards_carry_each_teams_colour(boxes):
    plugin = _plugin()
    event = {"team_a_color": "#c8102e", "team_b_color": "1d428a"}

    assert plugin._wall_team_colour(event, "a", (0, 0, 0)) == (200, 16, 46)
    assert plugin._wall_team_colour(event, "b", (0, 0, 0)) == (29, 66, 138)
    assert plugin._wall_team_colour({"team_a_color": "zzz"}, "a", (1, 2, 3)) == (1, 2, 3)
    # A near-white colour is darkened so the band still reads on paper.
    assert max(plugin._wall_team_colour({"team_a_color": "f4f4f4"}, "a", (0, 0, 0))) < 205

    image = Image.new("RGB", (200, 90), (255, 255, 255))
    plugin._draw_wall_colour_band(ImageDraw.Draw(image), (0, 0, 199, 89), event, (0, 0, 0), 20)
    assert image.getpixel((20, 8)) == (200, 16, 46)   # band, away side
    assert image.getpixel((180, 8)) == (29, 66, 138)  # band, home side
    # The band ends at its foot: the card below it is left alone.
    assert image.getpixel((20, 40)) == (255, 255, 255) and image.getpixel((180, 40)) == (255, 255, 255)


def test_wall_names_the_side_ahead(boxes):
    assert SportsDashboard._wall_leader({"wins_a": "61", "wins_b": 53}) == "a"
    assert SportsDashboard._wall_leader({"wins_a": 2, "wins_b": 3}) == "b"
    assert SportsDashboard._wall_leader({"wins_a": 67, "wins_b": 67}) is None
    assert SportsDashboard._wall_leader({"wins_a": None, "wins_b": 0}) is None


def _ticker_game(code_a, code_b, hours, **overrides):
    return {
        "event_id": f"{code_a}-{code_b}", "state": "pre", "start": NOW + timedelta(hours=hours),
        "team_a": code_a, "team_b": code_b, "team_a_code": code_a, "team_b_code": code_b,
        "team_a_logo": f"https://logos.test/{code_a}.png", "team_b_logo": f"https://logos.test/{code_b}.png",
        **overrides,
    }


def test_ticker_rows_put_each_team_logo_beside_its_name(boxes):
    games = [_ticker_game("ATL", "ORL", 4), _ticker_game("DEN", "UTA", 4), _ticker_game("MIN", "MIA", 5)]
    logos = []
    spec = _plugin()._basketball_spec("NBA")
    names_by_code = {
        game[f"team_{side}_code"]: (side, spec.hook("team_name", game, side, True), spec.hook("team_name", game, side, False))
        for game in games for side in ("a", "b")
    }

    def draw(plugin, image, draw):
        plugin._draw_team_logo = lambda _image, _draw, url, x, y, size, fallback: logos.append((url, x, y, size, fallback))
        plugin._draw_kit_ticker(image, draw, (300, 120, 520, 220), games, NOW, plugin._basketball_spec("NBA"))

    _image, image_draw = _render(draw)

    _assert_fits(image_draw, boxes)
    assert [url for url, *_rest in logos] == [
        f"https://logos.test/{code}.png" for game in games for code in (game["team_a_code"], game["team_b_code"])
    ]
    names = {text: (box, font) for box, text, font in boxes}
    # Full names (亚特兰大老鹰) where they fit the row, short ones (老鹰) otherwise.
    assert any(full in names for _side, full, _short in names_by_code.values())
    for url, x, y, size, _fallback in logos:
        side, full, short = names_by_code[url.rsplit("/", 1)[1][:3]]
        name = full if full in names else short
        (left, top, right, bottom), font = names[name]
        name_w = SportsDashboard._text_width(image_draw, name, font)
        assert size >= 11 and top <= y and y + size <= bottom + 2
        if side == "a":
            assert x + size <= right - name_w - 1
        else:
            assert x >= left + name_w + 1
        assert 300 <= x and x + size <= 520


def _leaderless_live_game(**overrides):
    return {
        "event_id": "OKC-SA", "state": "in", "period": 1, "clock": "7:20", "wins_a": 9, "wins_b": 8,
        "team_a": "OKC", "team_b": "SA", "team_a_code": "OKC", "team_b_code": "SA",
        "team_a_color": "007AC1", "team_b_color": "C4CED4", "start": NOW,
        **overrides,
    }


def test_leaderless_game_fills_the_leader_area_with_team_jerseys(boxes):
    def draw(plugin, image, draw):
        plugin._draw_basketball_leader_duel(draw, (12, 140, 328, 228), _leaderless_live_game(), plugin._basketball_spec("NBA"))

    image, _draw = _render(draw)

    texts = [text for _box, text, _font in boxes]
    assert "球员数据稍后更新" in texts
    art = set(image.crop((14, 160, 326, 226)).get_flattened_data())
    blue = tuple(DAY_COLORS["blue"])
    assert blue in art and tuple(DAY_COLORS["amber"]) in art


def test_leader_categories_read_as_their_own_sports_icons():
    path = scorebug_kit_module.stat_icon_path
    folders = {(sport, label): Path(path(sport, label)).parent.name
               for sport, label in (("WNBA", "PTS"), ("NBA", "AST"), ("NHL", "PTS"), ("NFL", "PASS"))}

    assert folders == {("WNBA", "PTS"): "basketball_stat_icons", ("NBA", "AST"): "basketball_stat_icons",
                       ("NHL", "PTS"): "nhl_stat_icons", ("NFL", "PASS"): "nfl_stat_icons"}
    assert path("NBA", "STL") is None and path("NHL", "REB") is None
    for name in ("points", "rebounds", "assists"):
        assert (Path(path("NBA", "PTS")).parent / f"{name}.png").is_file()


def test_large_basketball_leader_rows_put_the_value_with_its_unit(boxes, monkeypatch):
    leaders = [{"label": "PTS", "name": "R. Howard", "value": "19", "side": "b"},
               {"label": "REB", "name": "A. Reese", "value": "11", "side": "b"}]
    seen = {"lines": []}
    original = SportsDashboard._draw_kit_stat_line

    def stat_line(self, image, draw, right, middle, parts, sport, sizes, max_width):
        seen["lines"].append((parts, sizes))
        return original(self, image, draw, right, middle, parts, sport, sizes, max_width)

    monkeypatch.setattr(SportsDashboard, "_draw_kit_stat_line", stat_line)

    def draw(plugin, image, draw):
        seen["end"] = plugin._draw_kit_leader_rows(image, draw, 20, 100, 240, 170, {}, leaders,
                                                   plugin._basketball_spec("WNBA"), max_rows=2, large=True)

    image, _draw = _render(draw)

    assert seen["end"] == 100 + 2 * 28
    # The unit and the name are boxed text; the value is a large stat figure before its unit.
    assert [text for _box, text, _font in boxes] == ["分", "R. Howard", "篮板", "A. Reese"]
    assert [parts for parts, _sizes in seen["lines"]] == [[("19", "")], [("11", "")]]
    assert all(sizes[0][0] >= 15 for _parts, sizes in seen["lines"])
    # The categories are icons, not tags: the rows' left edge holds the basket and the hands.
    assert len(set(image.crop((20, 100, 50, 156)).get_flattened_data())) > 8


def test_pending_art_stays_below_the_leader_header_and_inks_silver_teams_black():
    seen = {}

    def draw(plugin, image, draw):
        plugin._draw_basketball_leader_duel(draw, (12, 140, 328, 228), _leaderless_live_game(), plugin._basketball_spec("NBA"))
        seen["before"] = image.copy()

    image, _draw = _render(draw)

    header_band = set(image.crop((60, 141, 280, 156)).get_flattened_data())
    assert tuple(DAY_COLORS["amber"]) not in header_band
    right_half = set(image.crop((200, 160, 326, 226)).get_flattened_data())
    assert tuple(DAY_COLORS["text"]) in right_half and tuple(DAY_COLORS["amber"]) not in set(image.crop((290, 160, 326, 226)).get_flattened_data())
    assert SportsDashboard._kit_jersey_ink_key("C4CED4", "nba_accent") == "text"
    assert SportsDashboard._kit_jersey_ink_key("007AC1", "nba_accent") == "blue"


def test_leader_rows_leave_no_room_for_the_pending_art(boxes):
    leaders = {
        "team_leaders_a": [{"label": "PTS", "name": "S. Gilgeous-Alexander", "value": "6"}],
        "team_leaders_b": [{"label": "PTS", "name": "V. Wembanyama", "value": "4"}],
    }

    def draw(plugin, image, draw):
        plugin._draw_basketball_leader_duel(draw, (12, 140, 328, 228), _leaderless_live_game(**leaders), plugin._basketball_spec("NBA"))

    _render(draw)

    assert "球员数据稍后更新" not in [text for _box, text, _font in boxes]


def test_mlb_live_panel_lights_the_situation(boxes):
    _image, _draw = _render(_panels()["mlb"])
    texts = [text for _box, text, _font in boxes]
    assert "ON FIELD" in texts
    assert {"B", "S", "O"} <= set(texts)
    assert {BASEBALL_ICON_FILLS["R"], BASEBALL_ICON_FILLS["T"]} <= set(_image.crop((12, 150, 360, 185)).get_flattened_data())


def test_f1_live_panel_shows_the_session_order(boxes):
    _image, _draw = _render(_panels()["f1"])
    texts = [text for _box, text, _font in boxes]
    assert "LIVE NOW" in texts
    assert "DRIVERS" in texts
    assert any(text.startswith("LIVE · ") for text in texts)


def test_f1_band_shows_the_circuits_own_logo_in_place_of_its_official_name(boxes):
    from plugins.sports_dashboard.f1_render import F1_CIRCUIT_LOGO_HEIGHT, F1_CIRCUITS

    plugin = _plugin()
    facts = F1_CIRCUITS["rodriguez"]
    image = Image.new("RGB", (420, 30), DAY_COLORS["panel"])
    race = {"circuit_id": "rodriguez", "circuit_name": "Autódromo Hermanos Rodríguez"}
    end = plugin._draw_f1_circuit_facts(image, ImageDraw.Draw(image), (0, 0, 420, 30), race, facts, None)

    texts = [text for _box, text, _font in boxes]
    assert facts[0] in texts
    assert not any("Rodr" in text for text in texts)
    logo = plugin._kit_venue_logo("Autodromo Hermanos Rodriguez", (420, F1_CIRCUIT_LOGO_HEIGHT))
    assert logo is not None and logo.height == F1_CIRCUIT_LOGO_HEIGHT
    # The logo stands right of the Chinese name, and the band's words end with it.
    name_end = 14 + plugin._text_width(ImageDraw.Draw(image), facts[0], plugin._font(10, True))
    assert end >= name_end + 6 + logo.width - 1
    drawn = image.crop((name_end + 6, 0, name_end + 6 + logo.width, F1_CIRCUIT_LOGO_HEIGHT)).get_flattened_data()
    assert sum(pixel != DAY_COLORS["panel"] for pixel in drawn) > 50

    # A street circuit without a logo of its own shows its Grand Prix's lettered name instead.
    boxes.clear()
    race = {"circuit_id": "albert_park", "circuit_name": "Albert Park Grand Prix Circuit"}
    plugin._draw_f1_circuit_facts(image, ImageDraw.Draw(image), (0, 0, 420, 30), race, F1_CIRCUITS["albert_park"], None)
    assert "Albert Park Grand Prix Circuit" not in [text for _box, text, _font in boxes]
    assert SportsDashboard._f1_grand_prix_mark_path(race).endswith("albert_park.png")
    # With neither, the official name stays.
    boxes.clear()
    race = {"circuit_id": "bahrain", "circuit_name": "Bahrain International Circuit"}
    plugin._draw_f1_circuit_facts(image, ImageDraw.Draw(image), (0, 0, 420, 30), race, F1_CIRCUITS["bahrain"], None)
    assert "Bahrain International Circuit" in [text for _box, text, _font in boxes]


def test_f1_finished_sessions_show_their_winners_and_the_last_race_its_tyres_and_safety_cars(boxes):
    from plugins.sports_dashboard.f1_render import F1_TYRE_COLOURS

    start = datetime(2026, 10, 30, 18, 30, tzinfo=timezone.utc)
    sessions = [
        {"label": "FP1", "start": start, "digest": {"race": False, "top": [{"code": "VER", "team": "Red Bull Racing", "best": 77.912}]}},
        {"label": "Q", "start": start + timedelta(days=1)},
        {"label": "RACE", "start": start + timedelta(days=2)},
    ]
    digest = {"race": True, "top": [{"code": "ANT", "team": "Mercedes"}], "tyres": {"ANT": ["M", "H"]},
              "control": {"SC": 1, "VSC": 2, "RED": 0}}
    last = {"race_name": "United States Grand Prix", "circuit_id": "americas", "country": "USA", "digest": digest,
            "start": datetime(2026, 10, 25, 19, 0, tzinfo=timezone.utc),
            "top": [{"position": 1, "driver_code": "ANT", "constructor": "Mercedes", "gap": "1:35:16.650", "grid": 1}]}
    selected = {"status": "NEXT", "main_race": {"race_name": "Mexico City Grand Prix", "circuit_id": "rodriguez",
                                                "sessions": sessions},
                "weekend_sessions": sessions, "next_session": sessions[1], "last_result": last, "driver_standings": []}
    plugin = _plugin()
    image = Image.new("RGB", (555, 267), DAY_COLORS["panel"])
    plugin._draw_f1_compact_panel(image, ImageDraw.Draw(image), (0, 0, 555, 267), selected, "JOLPICA CACHE",
                                  start + timedelta(hours=20))

    texts = [text for _box, text, _font in boxes]
    # A session's winner goes by the Chinese name the standings use.
    assert {"维斯塔潘", "1:17.912", "SC", "VSC", "×2"} <= set(texts)
    assert "VER" not in texts
    assert not any(text.startswith("FRI") for text in texts)
    row = image.crop((285, 185, 548, 205)).get_flattened_data()
    assert F1_TYRE_COLOURS["M"] in row and F1_TYRE_COLOURS["H"] in row


def test_f1_session_winner_falls_back_to_the_code_in_a_narrow_slot(boxes):
    plugin = _plugin()
    image = Image.new("RGB", (200, 40), DAY_COLORS["panel"])
    digest = {"race": False, "top": [{"code": "ANT", "team": "", "best": 70.763}]}
    draw = ImageDraw.Draw(image)

    assert plugin._draw_f1_session_top(image, draw, (0, 0, 160, 13), 80, digest)
    assert "安东内利" in [text for _box, text, _font in boxes]
    boxes.clear()
    # Too narrow for the name and the lap: the code keeps the lap beside it.
    assert plugin._draw_f1_session_top(image, draw, (0, 0, 66, 13), 33, digest)
    assert "ANT" in [text for _box, text, _font in boxes]


def test_f1_flags_keep_their_white_fields():
    plugin = _plugin()
    image = Image.new("RGB", (80, 50), (20, 24, 32))
    path = SportsDashboard._f1_country_flag_path({"country": "Japan"})
    drawn = plugin._draw_event_mark(image, path, (0, 0, 48, 34), keep_ground=True)
    # The whole 3:2 flag, its white field included, not the red disc alone.
    assert drawn is not None and abs((drawn[2] - drawn[0]) / (drawn[3] - drawn[1]) - 1.5) < 0.1
    assert min(image.getpixel((drawn[0] + 2, drawn[1] + 2))) > 230


def _f1_order_cars(width, rows):
    plugin = _plugin()
    races = []
    original = plugin._draw_f1_racing_cars

    def record(image, cars, nose_x2):
        noses = original(image, cars, nose_x2)
        races.append((cars, nose_x2, noses))
        return noses

    plugin._draw_f1_racing_cars = record
    image = Image.new("RGB", (width, 90), DAY_COLORS["panel"])
    spec = scorebug_kit_module.ScorebugSpec("F1", "f1_accent", "f1_live", "f1_tag", "panel_blue")
    plugin._draw_f1_order(image, ImageDraw.Draw(image), (0, 0, width, 90), "LIVE · RACE", rows, spec, live=True)
    return image, races[0]


def _f1_rows(*gaps, teams=("Mercedes", "Ferrari", "Red Bull Racing", "Nowhere Racing")):
    codes = ("ANT", "LEC", "VER", "HAM")
    return [
        {"position": index + 1, "driver_code": code, "constructor": team, "gap": gap}
        for index, (code, team, gap) in enumerate(zip(codes, teams, gaps))
    ]


def test_f1_order_sets_each_car_back_by_its_gap_so_the_leader_is_in_front():
    image, (cars, nose_x2, noses) = _f1_order_cars(245, _f1_rows("", "13.078", "17.485", "18.515"))

    assert noses[0] == nose_x2
    assert noses[0] > noses[1] > noses[2] > noses[3]
    assert abs((nose_x2 - noses[1]) / (nose_x2 - noses[3]) - 13.078 / 18.515) < 0.06
    plugin = _plugin()
    assert nose_x2 < 245 - plugin._text_width(ImageDraw.Draw(image), "+18.515", plugin._font(9, False))
    # Every car clears the longest name; the team without art keeps its place but shows no car.
    assert noses[-1] - plugin._f1_side_car("Mercedes").width >= max(end for _team, _y, end, _gap in cars) + 6
    assert plugin._f1_side_car("Nowhere Racing") is None
    # The Ferrari's red reaches the panel.
    assert any(r > 180 and g < 80 and b < 80 for r, g, b in image.crop((100, 34, 245, 50)).get_flattened_data())


def test_f1_order_keeps_tiny_gaps_and_a_lapped_car_in_order():
    _image, (_cars, nose_x2, noses) = _f1_order_cars(245, _f1_rows("", "0.001", "0.002", "+1 Lap",
                                                                   teams=("Mercedes", "Ferrari", "McLaren", "Haas")))

    assert noses[0] == nose_x2
    assert noses[0] > noses[1] > noses[2] > noses[3]


def test_f1_gap_seconds_reads_the_gap_forms():
    seconds = SportsDashboard._f1_gap_seconds
    assert seconds({"gap": "1:32:10.1"}, 1) == 0
    assert seconds({"gap": "+13.078"}, 2) == 13.078
    assert seconds({"gap": "1:02.5"}, 2) == 62.5
    assert seconds({"gap": "+5.2s"}, 3) == 5.2
    assert seconds({"gap": "+1 Lap"}, 4) == float("inf")
    assert seconds({"gap": ""}, 4) is None


def test_f1_order_leaves_out_the_cars_without_room():
    _image, (_cars, _nose_x2, noses) = _f1_order_cars(130, _f1_rows(""))

    assert noses == []


def _jolpica_race(round_number, rows, key="Results"):
    return {"round": str(round_number), key: [
        {"position": str(place), "points": str(points), "Driver": {"driverId": driver}} for driver, place, points in rows
    ]}


def test_f1_season_form_reads_each_drivers_rounds_across_pages_and_sprints():
    from plugins.sports_dashboard import f1_domain

    race_pages = [
        _jolpica_race(1, [("antonelli", 1, 25), ("russell", 2, 18)]),
        _jolpica_race(2, [("russell", 1, 25)]),
        _jolpica_race(2, [("antonelli", 11, 0)]),  # the same round continued on the next page
    ]
    sprint_pages = [_jolpica_race(2, [("antonelli", 1, 8)], key="SprintResults")]

    form, last = f1_domain.season_form(race_pages, sprint_pages)

    assert last == 2
    assert form["antonelli"] == [[1, 25.0, 1], [2, 8.0, 11]]
    assert form["russell"] == [[1, 18.0, 2], [2, 25.0, 1]]
    standings = {"MRData": {"StandingsTable": {"StandingsLists": [{"season": "2026", "round": "18"}]}}}
    assert f1_domain.standings_through(standings) == "2026/18"
    assert f1_domain.standings_through({}) == ""


def test_f1_points_bar_tells_the_season_race_by_race():
    plugin = _plugin()
    image = Image.new("RGB", (120, 10), DAY_COLORS["panel"])
    form = [[1, 25.0, 1], [2, 0.0, 12], [3, 18.0, 2], [4, 6.0, 7]]

    plugin._draw_f1_points_bar(ImageDraw.Draw(image), (0, 2, 98, 8), form, "green")

    row = [image.getpixel((x, 5)) for x in range(1, 98)]
    team = tuple(DAY_COLORS["green"])
    gold = tuple(DAY_COLORS["amber"])
    tint = next(pixel for pixel in reversed(row) if pixel not in {team, gold, tuple(DAY_COLORS["panel"])})
    # In calendar order: the win in gold, then the podium in the team colour, then a tint of it.
    assert row.index(gold) < row.index(team) < row.index(tint)
    assert row.count(gold) > row.count(tint)
    # A panel hairline separates the rounds.
    assert tuple(DAY_COLORS["panel"]) in row

    plain = Image.new("RGB", (120, 10), DAY_COLORS["panel"])
    plugin._draw_f1_points_bar(ImageDraw.Draw(plain), (0, 2, 98, 8), None, "green")
    assert {plain.getpixel((x, 5)) for x in range(1, 98)} == {team}


def test_f1_season_form_comes_one_page_per_render_and_is_kept_on_failure(monkeypatch, tmp_path):
    plugin = _plugin()
    monkeypatch.setattr(plugin, "_f1_season_form_cache_path", lambda: tmp_path / "form.json")
    monkeypatch.setattr(plugin, "_f1_jolpica_state_path", lambda: tmp_path / "state.json")
    fetches = []
    pages = {
        ("2026/results.json", 0): (150, [_jolpica_race(17, [("antonelli", 2, 18)])]),
        ("2026/results.json", 100): (150, [_jolpica_race(18, [("antonelli", 1, 25)])]),
        ("2026/sprint.json", 0): (1, [_jolpica_race(18, [("antonelli", 1, 8)], key="SprintResults")]),
    }

    def fetch(_settings, suffix, offset):
        fetches.append((suffix, offset))
        return pages[(suffix, offset)]

    monkeypatch.setattr(plugin, "_fetch_f1_season_page", fetch)

    def attach(through, settings=None):
        parsed = {"driver_standings": [{"driver_id": "antonelli"}, {"driver_id": "nobody"}]}
        plugin._attach_f1_season_form(parsed, settings or {}, through)
        return parsed["driver_standings"]

    # One page per render; the bars wait for the whole season.
    assert "form" not in attach("2026/18")[0]
    assert "form" not in attach("2026/18")[0]
    rows = attach("2026/18")
    assert rows[0]["form"] == [[17, 18.0, 2], [18, 33.0, 1]]
    assert "form" not in rows[1]
    assert fetches == [("2026/results.json", 0), ("2026/results.json", 100), ("2026/sprint.json", 0)]
    attach("2026/18")
    assert len(fetches) == 3

    # A newer round the provider fails on keeps the last season and waits before asking again.
    def fail(_settings, suffix, offset):
        fetches.append((suffix, offset))
        raise RuntimeError("down")

    monkeypatch.setattr(plugin, "_fetch_f1_season_page", fail)
    assert attach("2026/19")[0]["form"] == [[17, 18.0, 2], [18, 33.0, 1]]
    assert attach("2026/19")[0]["form"] == [[17, 18.0, 2], [18, 33.0, 1]]
    assert len(fetches) == 4

    # A theme-only redraw never asks.
    (tmp_path / "form.json").unlink()
    attach("2026/19", {"_theme_render_only": True})
    assert len(fetches) == 4


def test_f1_season_form_is_of_the_standings_season_after_new_year(monkeypatch, tmp_path):
    from plugins.sports_dashboard import f1

    # Jolpica on 1 January: "current" is 2027, without a race; the last standings are still shown.
    rows = {"2026/results.json": [_jolpica_race(23, [("antonelli", 1, 25)])],
            "2026/sprint.json": [_jolpica_race(23, [("antonelli", 1, 8)], key="SprintResults")]}

    def get(url, **_kwargs):
        races = rows.get("/".join(url.split("/")[-2:]), [])
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                               json=lambda: {"MRData": {"total": str(len(races)), "RaceTable": {"Races": races}}})

    plugin = _plugin()
    monkeypatch.setattr(plugin, "_f1_season_form_cache_path", lambda: tmp_path / "form.json")
    monkeypatch.setattr(plugin, "_f1_jolpica_state_path", lambda: tmp_path / "state.json")
    monkeypatch.setattr(f1, "get_http_session", lambda: SimpleNamespace(get=get))
    # Last year's reading was half in when the year turned.
    pending = {"through": "2026/23", "offsets": {"current/results.json": 100}, "totals": {"current/results.json": 1},
               "pages": {"current/results.json": rows["2026/results.json"]}}
    (tmp_path / "form.json").write_text(json.dumps({"version": f1.F1_FORM_STATE_VERSION, "pending": pending}), encoding="utf-8")
    assert plugin._load_f1_season_form({}, "2026/23") == {"antonelli": [[23, 33.0, 1]]}
    # Nothing kept at all: both of its pages again.
    (tmp_path / "form.json").unlink()
    plugin._load_f1_season_form({}, "2026/23")
    assert plugin._load_f1_season_form({}, "2026/23") == {"antonelli": [[23, 33.0, 1]]}


def test_f1_side_cars_cover_every_team_and_match_their_sources():
    from plugins.sports_dashboard.f1_render import F1_SIDE_DIR, F1_TEAM_KEYS

    side = Path(F1_SIDE_DIR)
    manifest = json.loads((side / "f1_side.source.json").read_text(encoding="utf-8"))
    teams = {key for _name, key in F1_TEAM_KEYS}
    assert set(manifest["teams"]) == teams
    assert {path.stem for path in side.glob("*.png")} == teams
    for key, url in manifest["teams"].items():
        assert url.startswith("https://media.formula1.com/") and url.endswith("carright.webp"), key
        with Image.open(side / f"{key}.png") as car:
            assert car.mode == "RGBA" and car.height == 26 and 100 <= car.width <= 130, key
            assert car.getchannel("A").getextrema()[0] == 0, key


# Competition marks ------------------------------------------------------------


def test_event_marks_match_their_manifest():
    manifest = json.loads((Path(EVENT_MARK_DIR) / "events_manifest.json").read_text(encoding="utf-8"))
    on_disk = {path.relative_to(EVENT_MARK_DIR).as_posix() for path in Path(EVENT_MARK_DIR).rglob("*.png")}
    assert on_disk == set(manifest["assets"])
    for relative, entry in manifest["assets"].items():
        path = Path(EVENT_MARK_DIR) / relative
        assert hashlib.sha256(path.read_bytes()).hexdigest() == entry["runtime_sha256"], relative
        with Image.open(path) as mark:
            assert mark.mode == "RGBA" and list(mark.size) == entry["runtime_dimensions"], relative
            assert max(mark.size) <= 300, relative
        assert entry["source_url"].startswith("https://"), relative


def _at(year, month=10, day=18):
    return datetime(year, month, day, 18, 0, tzinfo=timezone.utc)


def test_event_marks_are_looked_up_by_edition():
    assert SportsDashboard._mlb_series_mark_path({"series_game": "ALCS Game 5", "start": _at(2026)}).endswith("2026_alcs.png")
    assert SportsDashboard._mlb_series_mark_path({"series_game": "World Series Game 1", "start": _at(2026)}).endswith("2026_world_series.png")
    assert SportsDashboard._mlb_series_mark_path({"series_game": "ALCS Game 5", "start": _at(2027)}) is None
    assert SportsDashboard._mlb_series_mark_path({"series_game": "", "start": _at(2026)}) is None
    assert SportsDashboard._wnba_series_mark_path({"headline": "WNBA Finals - Game 2", "start": _at(2026)}).endswith("2026_finals.png")
    assert SportsDashboard._wnba_series_mark_path({"headline": "Semifinals - Game 2", "start": _at(2026)}) is None
    assert SportsDashboard._nba_event_mark_path({"headline": "Emirates NBA Cup - Group Play"}).endswith("nba_cup.png")
    assert SportsDashboard._nba_event_mark_path({"headline": ""}) is None
    assert SportsDashboard._pga_event_mark_path({"name_en": "Butterfield Bermuda Championship", "start": _at(2026)}).endswith("2026_bermuda.png")
    assert SportsDashboard._pga_event_mark_path({"name_en": "Mexico Open at VidantaWorld", "start": _at(2026)}).endswith("2026_mexico_open.png")
    assert SportsDashboard._pga_event_mark_path({"name_en": "Butterfield Bermuda Championship", "start": _at(2027)}) is None
    assert SportsDashboard._f1_circuit_mark_path({"circuit_id": "americas"}).endswith("americas.png")
    assert SportsDashboard._f1_circuit_mark_path({"circuit_id": "../americas"}).endswith("americas.png")
    assert SportsDashboard._f1_circuit_mark_path({"circuit_id": "nowhere"}) is None
    assert SportsDashboard._f1_country_flag_path({"country": "USA"}).endswith("us.png")
    assert SportsDashboard._f1_country_flag_path({"country": "UAE"}).endswith("ae.png")


def test_a_leagues_stage_is_named_by_its_official_logo():
    stage = SportsDashboard._sport_stage_mark_path
    assert stage("WNBA", {"headline": "WNBA Finals - Game 7", "start": _at(2026)}).endswith("2026_finals.png")
    assert stage("MLB", {"series_game": "World Series Game 5", "start": _at(2026)}).endswith("2026_world_series.png")
    assert stage("MLB", {"series_game": "AL Wild Card Game 2", "start": _at(2026, 9, 30)}).endswith("2026_postseason.png")
    assert stage("NFL", {"headline": "Super Bowl LXI", "start": _at(2027, 2, 14)}).endswith("2027_super_bowl.png")
    assert stage("NCAA", {"headline": "College Football Playoff Semifinal at the Rose Bowl", "start": _at(2027, 1, 1)}).endswith("cfp.png")
    assert stage("PGA", {"name_en": "Mexico Open at VidantaWorld", "start": _at(2026)}).endswith("2026_mexico_open.png")
    # A regular-season game, or a stage with no logo, leaves the header as it is.
    assert stage("NFL", {"headline": "", "start": _at(2026)}) is None
    assert stage("NHL", {"headline": "NHL Winter Classic", "start": _at(2027, 1, 1)}) is None
    assert stage("WNBA", None) is None


def test_a_league_header_shows_its_stage_before_the_status(monkeypatch):
    plugin = _plugin()
    drawn = []
    original = plugin._draw_event_mark

    def record(image, path, box, *args, **kwargs):
        drawn.append((Path(path).name if path else None, box))
        return original(image, path, box, *args, **kwargs)

    monkeypatch.setattr(plugin, "_draw_event_mark", record)
    image = Image.new("RGB", (556, 268), DAY_COLORS["panel"])
    card = {"status": "NEXT", "main": {"headline": "WNBA Finals - Game 7", "start": _at(2026)}}
    plugin._draw_standalone_sport_header(image, ImageDraw.Draw(image), 0, 0, 555, "WNBA", card, "HUB LIVE")

    name, box = drawn[0]
    assert name == "2026_finals.png" and box[2] <= 555 - 98 and box[3] - box[1] >= 36
    assert SportsDashboard._f1_country_flag_path({"country": "Atlantis"}) is None


def test_a_games_note_is_named_by_its_official_logo_and_its_stage():
    note = SportsDashboard._sport_note_mark
    path, stage = note("NBA", {"headline": "NBA Cup - Group Play", "start": _at(2026, 11, 6)})
    assert path.endswith("nba_cup.png") and stage == "小组赛"
    assert note("NBA", {"headline": "Emirates NBA Cup - Quarterfinals", "start": _at(2026, 12, 9)})[1] == "1/4决赛"
    assert note("NBA", {"headline": "Emirates NBA Cup - Championship", "start": _at(2026, 12, 16)})[1] == "决赛"
    assert note("NBA", {"headline": "NBA Mexico City Game", "start": _at(2026, 11, 7)}) == (
        note("NBA", {"headline": "NBA Mexico City Game", "start": _at(2026, 11, 7)})[0], "")
    assert note("NBA", {"headline": "NBA Mexico City Game", "start": _at(2026, 11, 7)})[0].endswith(
        "2026_mexico_city_game.png")
    assert note("NHL", {"headline": "NHL Global Series", "start": _at(2026, 11, 12)})[0].endswith(
        "2026_global_series.png")
    for city, slug in (("Munich", "munich"), ("Madrid", "madrid"), ("London", "london"), ("Paris", "paris"),
                       ("Melbourne", "melbourne"), ("Rio", "rio"), ("Mexico City", "mexico_city")):
        path, stage = note("NFL", {"headline": f"NFL {city} Game", "start": _at(2026, 11, 15)})
        assert path.endswith(f"2026_{slug}_game.png") and stage == "", city
    # Another edition's game, a note with no logo, or no note keeps its words.
    assert note("NFL", {"headline": "NFL Munich Game", "start": _at(2028, 11, 12)}) is None
    assert note("NBA", {"headline": "Christmas Day", "start": _at(2026, 12, 25)}) is None
    assert note("NBA", {"headline": "", "start": _at(2026)}) is None
    assert note("NBA", None) is None


def test_a_scheduled_games_note_reads_as_its_logo_before_the_arena(boxes):
    plugin = _plugin()
    spec = plugin._basketball_spec("NBA")
    game = _game("NBA", headline="NBA Cup - Group Play", venue="State Farm Arena", city="Atlanta",
                 start=_at(2026, 11, 6))
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_basketball_period_strip(
        draw, (20, 200, 520, 216), game, "scheduled", spec, image=image))
    texts = [text for _box, text, _font in boxes]
    assert "小组赛" in texts and not any("NBA Cup" in text for text in texts)
    # The cup's logo leads the line, before its stage's words.
    stage_left = next(box for box, text, _font in boxes if text == "小组赛")[0]
    lead = image.crop((20, 200, stage_left, 216))
    assert len(set(lead.get_flattened_data())) > 12


def test_a_football_games_note_reads_as_its_logo(boxes):
    game = _game("NFL", headline="NFL Munich Game", venue="Chase Center", city="Munich", start=_at(2026, 11, 15))
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_football_footer(
        image, draw, (20, 200, 320, 214), game, "NFL", include_tv=False))
    texts = [text for _box, text, _font in boxes]
    assert not any("Munich Game" in text for text in texts) and "Munich" in texts
    # The game's shield (its navy and its colours) leads the centred line.
    strip = image.crop((20, 200, 320, 214))
    paper = strip.getpixel((0, 0))
    first = next(x for x in range(strip.width) if any(strip.getpixel((x, y)) != paper for y in range(strip.height)))
    lead = strip.crop((first, 0, first + 12, strip.height)).get_flattened_data()
    assert any(blue > 90 and red < 70 for red, _green, blue in lead)


def test_a_live_wall_cards_context_is_its_notes_logo(boxes):
    game = {"sport": "NHL", "event": _game("NHL", "in", _at(2026, 11, 12), headline="NHL Global Series",
                                            team_a_code="CAR", team_b_code="SEA")}
    _render(lambda plugin, image, draw: plugin._draw_wall_card(image, draw, (0, 0, 270, 130), game, NOW))
    assert not any("GLOBAL SERIES" in text.upper() for _box, text, _font in boxes)
    boxes.clear()
    cup = {"sport": "NBA", "event": _game("NBA", "in", _at(2026, 11, 6), headline="NBA Cup - Group Play",
                                          team_a_code="WSH", team_b_code="ATL")}
    for draw_game in ("_draw_wall_card", "_draw_wall_feature"):
        _render(lambda plugin, image, draw: getattr(plugin, draw_game)(image, draw, (0, 0, 270, 130), cup, NOW))
    texts = [text for _box, text, _font in boxes]
    assert texts.count("小组赛") == 2 and not any("NBA CUP" in text.upper() for text in texts)


@pytest.mark.parametrize("colors", [DAY_COLORS, DEEP_NIGHT_COLORS], ids=["day", "night"])
def test_circuit_outline_is_reinked_in_the_theme_colours(colors):
    plugin = _plugin()
    token = _ACTIVE_COLORS.set(colors)
    try:
        image = Image.new("RGB", (120, 60), colors["paper"])
        drawn = plugin._draw_event_mark(image, SportsDashboard._f1_circuit_mark_path({"circuit_id": "americas"}), (0, 0, 120, 60), line_art=True)
    finally:
        _ACTIVE_COLORS.reset(token)
    assert drawn is not None
    pixels = set(image.get_flattened_data())
    assert pixels <= {tuple(colors["paper"]), tuple(colors["text"]), tuple(colors["panel"])}
    assert tuple(colors["text"]) in pixels


def test_colour_marks_get_a_light_contour_not_a_plate_at_night():
    plugin = _plugin()
    path = str(Path(EVENT_MARK_DIR) / "wnba" / "2026_finals.png")
    token = _ACTIVE_COLORS.set(DEEP_NIGHT_COLORS)
    try:
        image = Image.new("RGB", (140, 80), DEEP_NIGHT_COLORS["panel"])
        drawn = plugin._draw_event_mark(image, path, (10, 10, 130, 70))
    finally:
        _ACTIVE_COLORS.reset(token)
    light, panel = tuple(DEEP_NIGHT_COLORS["text"]), tuple(DEEP_NIGHT_COLORS["panel"])
    # The logo's transparent corners stay the panel colour: no box behind it.
    assert image.getpixel((drawn[0], drawn[1])) == panel
    assert image.getpixel((drawn[0] - 2, drawn[1] - 2)) == panel
    # Its silhouette is ringed in light ink just outside the dark outline.
    middle = (drawn[1] + drawn[3]) // 2
    row = [image.getpixel((x, middle)) for x in range(drawn[0] - 3, drawn[2] + 3)]
    assert light in row
    assert row[0] == panel


def test_layouts_draw_their_competition_marks(monkeypatch):
    drawn = []
    original = SportsDashboard._draw_event_mark

    def capture(self, image, path, box, align="center", line_art=False, **kwargs):
        drawn.append(Path(path).name if path else None)
        return original(self, image, path, box, align=align, line_art=line_art, **kwargs)

    monkeypatch.setattr(SportsDashboard, "_draw_event_mark", capture)
    plugin = _plugin()
    plugin._draw_team_logo = lambda *_args, **_kwargs: None
    image = Image.new("RGB", (556, 268), COLORS["paper"])
    draw = ImageDraw.Draw(image)

    pga_event = {
        "sport": "PGA", "state": "pre", "name": "Bermuda", "name_en": "Butterfield Bermuda Championship",
        "start": _at(2026, 10, 22), "end": _at(2026, 10, 25), "leaderboard": [],
    }
    plugin._draw_pga_standalone_panel(image, draw, (0, 0, 555, 267), {"sport": "PGA", "status": "NEXT", "main": pga_event, "events": [pga_event]}, "HUB LIVE", NOW)
    race = {"round": "18", "season": "2026", "race_name": "United States Grand Prix", "circuit_id": "americas", "country": "USA", "sessions": []}
    plugin._draw_f1_compact_panel(image, draw, (0, 0, 555, 267), {"status": "NEXT", "main_race": race, "weekend_sessions": []}, "JOLPICA LIVE", NOW)

    assert "2026_bermuda.png" in drawn
    # A circuit with a traced line draws it rather than a picture mark; the host flag stays.
    assert "americas.png" not in drawn
    assert "us.png" in drawn  # the host flag replaces the round badge


# Theme-only redraws ---------------------------------------------------------


@pytest.mark.parametrize("flag", ["_theme_render_only", "_inkypi_ewc_cache_only"])
def test_cache_only_lower_panel_sources_never_open_a_provider_session(monkeypatch, tmp_path, flag):
    import plugins.sports_dashboard.sports_dashboard as sports_dashboard_module

    def no_provider():
        raise AssertionError("a theme-only redraw must not open a provider session")

    monkeypatch.setattr(sports_dashboard_module, "get_http_session", no_provider)
    plugin = _plugin()
    monkeypatch.setattr(plugin, "_offseason_hub_cache_path", lambda: tmp_path / "hub.json")
    monkeypatch.setattr(plugin, "_f1_jolpica_cache_path", lambda: tmp_path / "jolpica.json")
    monkeypatch.setattr(plugin, "_f1_openf1_cache_path", lambda: tmp_path / "openf1.json")
    settings = {flag: True, "forceRefresh": True}
    now_utc = datetime.now(timezone.utc)

    assert plugin._load_offseason_hub_payload(settings, LA, NOW)[1] == "HUB NO DATA"
    assert plugin._load_f1_jolpica_bundle(settings, LA)[1] == "JOLPICA NO DATA"
    assert plugin._load_f1_openf1_snapshot(settings)[1] == "OPENF1 NO DATA"

    # An expired cache is shown as stale instead of being refreshed.
    expired = (now_utc - timedelta(days=3)).isoformat()
    hub = {"cache_key": plugin._offseason_hub_cache_key(settings, LA, now_utc), "payloads": {}, "fetched_at": expired}
    jolpica = {**_sample_f1_jolpica_bundle(), "cache_key": plugin._f1_jolpica_cache_key(settings, LA), "fetched_at": expired}
    openf1 = {"cache_key": plugin._f1_openf1_cache_key(settings), "snapshot": _sample_openf1_snapshot(), "fetched_at": expired}
    (tmp_path / "hub.json").write_text(json.dumps(hub), encoding="utf-8")
    (tmp_path / "jolpica.json").write_text(json.dumps(jolpica), encoding="utf-8")
    (tmp_path / "openf1.json").write_text(json.dumps(openf1), encoding="utf-8")

    assert plugin._load_offseason_hub_payload(settings, LA, NOW)[1] == "HUB STALE"
    assert plugin._load_f1_jolpica_bundle(settings, LA)[1] == "JOLPICA STALE"
    assert plugin._load_f1_openf1_snapshot(settings)[1] == "OPENF1 STALE"


def test_live_wall_header_carries_the_wordmark_the_control_room_and_league_counts(monkeypatch, boxes):
    games, now = _wall_games(2)
    pasted = []
    original = SportsDashboard._paste_wall_art

    def spy(self, image, path, box, align="left", min_width=0):
        right = original(self, image, path, box, align, min_width)
        pasted.append((Path(path).name, right))
        return right

    monkeypatch.setattr(SportsDashboard, "_paste_wall_art", spy)
    _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), games, now))

    assert [name for name, right in pasted if right] == ["live_now_wordmark.png", "live_wall_control_room.png"]
    texts = [text for _box, text, _font in boxes]
    # The summary names each league by its logo and count instead of its name.
    assert "2 场进行中" in texts
    for sport in {game["sport"] for game in games}:
        assert str(sum(1 for game in games if game["sport"] == sport)) in texts

    # With several leagues' logos in the header there is no room left: the strip is left out.
    pasted.clear()
    crowded, now = _wall_games(16)
    _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), crowded, now))
    assert [name for name, right in pasted if right] == ["live_now_wordmark.png"]


def test_series_games_are_tank_tops_in_the_winners_colour():
    spec = _plugin()._basketball_spec("WNBA")
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_game_jersey(
        image, draw, (20, 20), (18, 17), 6, COLORS["red"], COLORS["paper_text"], spec))
    jersey = image.crop((20, 20, 38, 37))
    colours = jersey.get_flattened_data()
    red = tuple(COLORS["red"])
    assert sum(all(abs(a - b) < 40 for a, b in zip(colour, red)) for colour in colours) > 40
    assert tuple(COLORS["paper_text"]) in colours
    # The straps leave the top corners and the neck's middle open.
    paper = tuple(COLORS["paper"])
    assert jersey.getpixel((0, 0)) == paper and jersey.getpixel((17, 0)) == paper and jersey.getpixel((9, 1)) == paper


def test_a_venue_line_puts_the_grounds_logo_between_its_words_else_draws_nothing(boxes):
    drawn = []

    def line(venue, **kwargs):
        boxes.clear()
        image, _draw = _render(lambda plugin, image, draw: drawn.append(
            plugin._draw_kit_venue_line(image, draw, (20, 20, 300, 34), venue, **kwargs)))
        return image.crop((20, 20, 300, 34)), [text for _box, text, _font in boxes]

    chase, texts = line("Chase Center", before="Game 3", after="San Francisco")
    assert drawn.pop() and texts == ["Game 3", "·", "·", "San Francisco"]
    assert any(blue > 150 and red < 60 for red, _green, blue in chase.get_flattened_data())
    blank, texts = line("Accor Arena", before="Game 3")
    assert drawn.pop() is False and texts == [] and len(set(blank.get_flattened_data())) == 1
    assert SportsDashboard._stage_without_venue("第9轮 | ESPN+ | Chase Center", "Chase Center") == "第9轮 | ESPN+"


def test_a_glass_tile_lets_the_card_art_show_through_frosted():
    def glass(plugin, image, draw):
        for x in range(0, 60, 4):
            draw.line((x, 0, x, 39), fill=(255, 255, 255), width=2)
        plugin._draw_kit_glass(image, (8, 8, 42, 32), (200, 40, 40))

    image, _draw = _render(lambda plugin, image, draw: (draw.rectangle((0, 0, 60, 40), fill=(0, 0, 0)), glass(plugin, image, draw)))
    inside = image.crop((12, 12, 38, 28)).get_flattened_data()
    reds = [red for red, _green, _blue in inside]
    # The art shows through the fill (not the fill alone), its black-and-white stripes blurred to an
    # even tone rather than dithering behind the type.
    assert all(pixel != (200, 40, 40) for pixel in inside)
    assert max(reds) - min(reds) < 40


def test_a_ground_without_a_logo_reads_as_its_sports_venue_icon_then_its_name(boxes):
    game = _game("NCAA", venue="InfoCision Stadium", city="Akron, OH")
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_football_footer(
        image, draw, (20, 200, 320, 212), game, "NCAA", include_tv=False))
    name = next(box for box, text, _font in boxes if text == "InfoCision Stadium")
    # The football stadium icon stands just left of the name: its green field.
    icon = image.crop((name[0] - 2 - round(13 * 1.6), 200, name[0], 213)).get_flattened_data()
    assert any(green > 120 and red < 90 and blue < 90 for red, green, blue in icon)
    assert any(text == "Akron, OH" for _box, text, _font in boxes)
    boxes.clear()
    arena, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_venue(
        image, draw, (20, 20, 260, 34), "Accor Arena", kind="arena"))
    name = next(box for box, text, _font in boxes if text == "Accor Arena")
    assert len(set(arena.crop((name[0] - 22, 20, name[0] - 2, 34)).get_flattened_data())) > 3
    # Without a kind the line still leaves the text to its caller.
    drawn = []
    _render(lambda plugin, image, draw: drawn.append(
        plugin._draw_kit_venue_line(image, draw, (20, 20, 300, 34), "Accor Arena")))
    assert drawn == [False]


def test_club_cards_and_football_footers_show_the_ground_as_its_logo(boxes):
    club = {"start": NOW, "block": "第9轮 | Chase Center", "venue": "Chase Center", "broadcast": ""}
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_club_card_header(
        image, draw, 0, 0, 300, club, "NEXT MATCH", False, False))
    texts = [text for _box, text, _font in boxes]
    assert "第9轮" in texts and not any("Chase Center" in text for text in texts)
    assert any(blue > 150 and red < 60 for red, _green, blue in image.crop((16, 26, 290, 40)).get_flattened_data())
    boxes.clear()
    game = _game("NFL", venue="Chase Center", city="San Francisco")
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_football_footer(
        image, draw, (20, 200, 320, 212), game, "NFL", include_tv=False))
    texts = [text for _box, text, _font in boxes]
    assert "San Francisco" in texts and not any("Chase Center" in text for text in texts)
    boxes.clear()
    _render(lambda plugin, image, draw: plugin._draw_football_footer(
        image, draw, (20, 200, 320, 212), {**game, "venue": "Accor Arena"}, "NFL", include_tv=False))
    assert any("Accor Arena" in text for _box, text, _font in boxes)


def test_every_league_home_venue_has_its_logo():
    # The World Series parks, a renamed one and an alias the feeds use resolve to their own files.
    for venue, key in (("Tropicana Field", "tropicana_field"), ("Daikin Park", "daikin_park"),
                       ("Toyota Center", "toyota_center"), ("crypto.com Arena", "crypto_com_arena"),
                       ("Michelob ULTRA Arena", "michelob_ultra_arena"),
                       # ESPN's NFL name for the Allianz Arena, and grounds with an accented name.
                       ("FC Bayern Munich Stadium", "allianz_arena"), ("Estadio de la Cerámica", "estadio_de_la_ceramica"),
                       ("Stade Océane", "stade_oceane"), ("Spotify Camp Nou", "spotify_camp_nou")):
        assert VENUE_LOGO_KEYS[re.sub(r"[^a-z0-9]", "", venue.lower())] == key
        assert (Path(LOCAL_VENUE_LOGO_DIR) / f"{key}.png").is_file()
    assert len(set(VENUE_LOGO_KEYS.values())) >= 68


def test_worlds_matches_are_billed_by_their_stages_venue_logo():
    from plugins.sports_dashboard import esports_render

    def at(day):
        return {"start": datetime.fromisoformat(f"{day}T13:00:00").replace(tzinfo=LA)}

    venue = SportsDashboard._worlds_venue
    assert venue(at("2026-10-16")) == "Riot Games Arena"
    assert venue(at("2026-10-29")) == venue(at("2026-11-08")) == "Credit Union of Texas Event Center"
    assert venue(at("2026-11-14")) == "Barclays Center"
    assert venue(at("2026-11-10")) is None and venue({}) is None
    # The Swiss stage's ground is drawn by its logo (its red frame and blue box); the Play-In's has none.
    image, _draw = _render(lambda plugin, image, draw: image.info.update(
        texas=plugin._draw_worlds_venue(image, (20, 20, 140, 44), at("2026-10-29")),
        riot=plugin._draw_worlds_venue(image, (20, 60, 140, 84), at("2026-10-16"))))
    assert image.info["texas"] is not None and image.info["riot"] is None
    pixels = image.crop(image.info["texas"]).get_flattened_data()
    assert any(red > 180 and green < 80 and blue < 80 for red, green, blue in pixels)
    assert set(esports_render.WORLDS_VENUES) == {2026}


def test_a_baseball_wall_band_is_the_long_game_strip_with_no_frame():
    from plugins.sports_dashboard.common import LOCAL_WALL_BAND_STRIP_PATHS

    assert Path(LOCAL_WALL_BAND_STRIP_PATHS["MLB"]).is_file()
    with Image.open(LOCAL_WALL_BAND_STRIP_PATHS["MLB"]) as strip:
        assert strip.mode == "RGBA" and strip.width / strip.height >= 15
        assert strip.getchannel("A").getextrema()[0] == 0
    # The live wall's band (531 x 33 on 2026-10-28): the strip spans it, drawn on the page itself.
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_wall_band(image, draw, (12, 200, 543, 233), "MLB"))
    band = image.crop((12, 200, 544, 234))
    filled = band.getchannel("R").point(lambda value: 255 if value != COLORS["paper"][0] else 0).getbbox()
    assert filled is not None and filled[2] - filled[0] >= 0.8 * 531
    # No frame: the band's corners stay the page's colour.
    assert band.getpixel((0, 0)) == band.getpixel((531, 33)) == tuple(COLORS["paper"])


def test_a_live_wall_card_carries_its_venue_logo_straight_on_its_top_band():
    games, now = _wall_games(8)
    nba = next(game for game in games if game["sport"] == "NBA")
    placed = []
    original = SportsDashboard._draw_wall_venue_chip

    def record(self, image, draw, box, event, align="left"):
        result = original(self, image, draw, box, event, align)
        placed.append((align, result, tuple(box)))
        return result

    pair = [{**nba, "event": {**nba["event"], "venue": "Intuit Dome"}},
            {**nba, "event": {**nba["event"], "venue": "Accor Arena", "series_game": "Finals Game 3"}}]
    original_draw = SportsDashboard._draw_wall_venue_chip
    SportsDashboard._draw_wall_venue_chip = record
    try:
        _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), pair, now))
    finally:
        SportsDashboard._draw_wall_venue_chip = original_draw
    (align_a, logo_a, box_a), (align_b, logo_b, _box_b) = placed
    # No context label: at the band's right end; a venue without a logo draws nothing.
    assert align_a == "right" and logo_a is not None and abs(logo_a[2] - (box_a[2] + 4)) <= 1
    assert align_b == "left" and logo_b is None


def test_dark_league_wordmarks_take_the_ink_by_night_and_keep_their_brand_colours():
    plugin = _plugin()
    wordmark = Image.new("RGBA", (20, 6), (20, 20, 20, 255))
    wordmark.putpixel((19, 5), (230, 90, 20, 255))
    assert plugin._kit_title_wordmark(wordmark) is wordmark  # by day it stands as drawn
    token = _ACTIVE_COLORS.set(DEEP_NIGHT_COLORS)
    try:
        night = plugin._kit_title_wordmark(wordmark)
        assert night.getpixel((0, 0))[:3] == tuple(DEEP_NIGHT_COLORS["text"][:3])
        assert night.getpixel((19, 5))[:3] == (230, 90, 20)
        # The real WNBA title: its lettering reads on the night panel.
        image = Image.new("RGB", (200, 40), DEEP_NIGHT_COLORS["panel"])
        assert plugin._draw_wnba_title_wordmark(image, 0, 0, 154, 24)
        lit = [pixel for pixel in image.get_flattened_data() if sum(pixel) > 500]
        assert len(lit) > 100
    finally:
        _ACTIVE_COLORS.reset(token)


WIN_INK, LOSS_INK = (scorebug_kit_module.KIT_RESULT_INKS[outcome][0] for outcome in ("win", "loss"))


def _ink_columns(image, ink, box):
    x1, y1, x2, y2 = box
    return [x for x in range(x1, x2) if any(image.getpixel((x, y)) == ink for y in range(y1, y2))]


def test_a_final_score_reads_the_winners_number_in_emerald_and_the_losers_in_crimson():
    def score(text, winner=None):
        image, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_result_score(
            draw, (0, 0, 80, 24), text, plugin._font(18, True), winner=winner))
        return _ink_columns(image, WIN_INK, (0, 0, 81, 25)), _ink_columns(image, LOSS_INK, (0, 0, 81, 25))

    # The home side's 17 wins on the right; the away side's 3 on the left.
    (win, loss), (away_win, away_loss) = score("14-17"), score("3-0")
    assert win and loss and min(win) > max(loss) and away_win and away_loss and max(away_win) < min(away_loss)
    # A draw, a game still on (no winner given) and "vs" stay in ink.
    for plain in (score("1-1"), score("14-7", winner=""), score("vs")):
        assert plain == ([], [])


def test_a_final_on_the_scoreboard_reads_its_winner_in_emerald_and_its_loser_in_crimson():
    spec = _plugin()._football_spec("NFL")
    final = _ticker_game("SEA", "DEN", -3, state="post", wins_a=14, wins_b=17)
    image, _draw = _render(lambda plugin, image, draw: plugin._draw_kit_scoreboard_column(
        image, draw, (300, 20, 540, 200), [final], NOW, spec))

    def rows(ink):
        return [y for y in range(43, 70) if any(image.getpixel((x, y)) == ink for x in range(480, 541))]

    # The row's lines run from y 44 (SEA, 14) and 56 (DEN, 17); no box is drawn behind either.
    assert rows(LOSS_INK) and max(rows(LOSS_INK)) < 56 and rows(WIN_INK) and min(rows(WIN_INK)) >= 56
    assert not rows(DAY_COLORS["green"])


def _venue_row_games():
    games, now = _wall_games(16)
    venues = ["Chase Center", "Madison Square Garden", "Nowhere Field", "", "Crypto.com Arena", "TD Garden"]
    return [{**game, "event": {**game["event"], "venue": venues[index % len(venues)]}}
            for index, game in enumerate(games)], now


@pytest.mark.parametrize("colors", [DAY_COLORS, DEEP_NIGHT_COLORS], ids=["day", "night"])
def test_wall_rows_set_each_venue_between_the_names_and_the_scores(monkeypatch, colors):
    games, now = _venue_row_games()
    placed, names = [], {}
    original = SportsDashboard._draw_kit_row_live_venue

    def spy(self, draw, image, box, event, spec, leader, offense):
        result = original(self, draw, image, box, event, spec, leader, offense)
        placed.append((event.get("venue"), result, box))
        return result

    monkeypatch.setattr(SportsDashboard, "_draw_kit_row_live_venue", spy)

    def render(venue_on):
        recorded = []
        original_row = SportsDashboard._draw_kit_scoreboard_row

        def row(self, image, draw, box, event, now_arg, spec, last=False, slot=None, venue=False):
            return original_row(self, image, draw, box, event, now_arg, spec, last=last, slot=slot, venue=venue and venue_on)

        monkeypatch.setattr(SportsDashboard, "_draw_kit_scoreboard_row", row)
        plugin = _plugin()
        plugin._draw_team_logo = lambda *_args, **_kwargs: None
        original_text = plugin._draw_text_in_box
        plugin._draw_text_in_box = lambda draw, box, text, *args, **kwargs: (recorded.append(str(text)),
                                                                            original_text(draw, box, text, *args, **kwargs))
        token = _ACTIVE_COLORS.set(colors)
        try:
            image = Image.new("RGB", (556, 268), COLORS["paper"])
            plugin._draw_lower_live_wall(image, ImageDraw.Draw(image), (0, 0, 555, 267), games, now)
        finally:
            _ACTIVE_COLORS.reset(token)
        return recorded

    names["with"] = render(True)
    names["without"] = render(False)
    # The logos take only the room the names leave: every name reads as it did without them.
    assert names["with"] == names["without"]
    drawn = [(venue, result) for venue, result, _box in placed if result]
    assert {"Chase Center", "Madison Square Garden"} <= {venue for venue, _result in drawn}
    assert "" not in {venue for venue, _result in drawn}
    # A ground without a logo reads as the sport's venue icon.
    assert "Nowhere Field" in {venue for venue, _result in drawn}
    for venue, (x, width), box in ((venue, result, box) for venue, result, box in placed if result):
        assert box[0] < x and x + width <= box[2]


def test_a_row_too_full_for_its_venue_keeps_the_names(monkeypatch):
    plugin = _plugin()
    spec = plugin._wall_spec("NBA")
    event = {"state": "in", "venue": "Chase Center", "team_a": "Golden State Warriors", "team_b": "Phoenix Suns",
             "team_a_code": "GS", "team_b_code": "PHX", "wins_a": 101, "wins_b": 99, "period": 4, "clock": "2:31"}
    image = Image.new("RGB", (200, 26), (255, 255, 255))
    assert plugin._draw_kit_row_live_venue(ImageDraw.Draw(image), image, (20, 0, 90, 25), event, spec, "a", "") is None
    wide = Image.new("RGB", (400, 26), (255, 255, 255))
    assert plugin._draw_kit_row_live_venue(ImageDraw.Draw(wide), wide, (20, 0, 380, 25), event, spec, "a", "") is not None


@pytest.mark.parametrize("count, least", [(1, 80), (2, 60), (3, 36)])
def test_a_wall_of_few_games_faces_the_teams_off_with_large_logos(count, least):
    games, now = _wall_games(count)
    plugin = _plugin()
    logos = []
    plugin._draw_team_logo = lambda _image, _draw, _url, x, y, size, _fallback: logos.append((x, y, size))
    token = _ACTIVE_COLORS.set(DAY_COLORS)
    try:
        image = Image.new("RGB", (556, 268), COLORS["paper"])
        plugin._draw_lower_live_wall(image, ImageDraw.Draw(image), (0, 0, 555, 267), games, now)
    finally:
        _ACTIVE_COLORS.reset(token)

    faces = [logo for logo in logos if logo[2] >= least]
    assert len(faces) == 2 * count
    for away, home in zip(faces[0::2], faces[1::2]):
        # The two logos share a line, the away one on the left, with the score between them.
        assert away[1] == home[1] and home[0] - (away[0] + away[2]) >= 60


def test_a_wall_card_stands_in_its_sports_ground(monkeypatch):
    import plugins.sports_dashboard.lower_wall_render as wall

    painted = []
    monkeypatch.setattr(wall, "paint_card_backdrop",
                        lambda _image, box, kind, _panel, **_kwargs: painted.append((box, kind)))
    games, now = _wall_games(3)
    _render(lambda plugin, image, draw: plugin._draw_lower_live_wall(image, draw, (0, 0, 555, 267), games, now))

    assert [kind for _box, kind in painted] == [wall.SPORT_BACKDROP_KINDS[game["sport"]] for game in games]
    # Each scene starts under its card's colour band and stays inside the card.
    assert all(box[1] > wall.WALL_HEADER_HEIGHT + 28 for box, _kind in painted)


@pytest.mark.parametrize("note, logo", [
    ("ACC Championship", "conf_acc.png"), ("MAC Championship", "conf_mac.png"), ("SEC Championship", "conf_sec.png"),
    ("Big Ten Championship Game", "conf_big_ten.png"), ("Big 12 Championship", "conf_big_12.png"),
    ("Mountain West Championship", "conf_mountain_west.png"), ("Sun Belt Championship", "conf_sun_belt.png"),
    ("American Championship", "conf_american.png"), ("Conference USA Championship", "conf_conference_usa.png"),
])
def test_a_conference_championship_note_is_the_conferences_logo(note, logo):
    path, stage = SportsDashboard._sport_note_mark("NCAA", {"headline": note})

    assert path.endswith(logo) and stage == "决赛"
    assert SportsDashboard._sport_note_mark("NCAA", {"headline": "Week 14"}) is None
    assert SportsDashboard._sport_note_mark("NFL", {"headline": note}) is None


def test_a_wall_cards_scores_read_emerald_ahead_and_crimson_behind(boxes):
    from plugins.sports_dashboard.scorebug_kit import KIT_RESULT_INKS

    games, now = _wall_games(2)
    games[0]["event"].update(wins_a=10, wins_b=7)
    games[1]["event"].update(wins_a=7, wins_b=7)
    plugin = _plugin()
    plugin._draw_team_logo = lambda *_args, **_kwargs: None
    inked = []
    real = plugin._draw_text_in_box

    def recording(draw, box, text, font, fill, *args, **kwargs):
        inked.append((str(text), tuple(fill[:3])))
        return real(draw, box, text, font, fill, *args, **kwargs)

    plugin._draw_text_in_box = recording
    token = _ACTIVE_COLORS.set(DAY_COLORS)
    try:
        image = Image.new("RGB", (556, 268), COLORS["paper"])
        plugin._draw_lower_live_wall(image, ImageDraw.Draw(image), (0, 0, 555, 267), games, now)
        ink = tuple(COLORS["text"][:3])
    finally:
        _ACTIVE_COLORS.reset(token)

    assert ("10", KIT_RESULT_INKS["win"][0]) in inked and ("7", KIT_RESULT_INKS["loss"][0]) in inked
    # The level game's two sevens stay in ink.
    assert inked.count(("7", ink)) == 2
