"""Games called off, times not set, playoff rounds and failed feeds on the sports page's panels.

The statuses, headlines and seasons are ESPN's own (January, June and December 2026)."""

import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from PIL import Image, ImageDraw

from plugins.sports_dashboard import csl, event_ranking, hockey, nba_calendar, offseason_hub
from plugins.sports_dashboard.espn_status import called_off
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from runtime.refresh_contracts import TaskCancelled

LA = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=LA)
POSTPONED = {"name": "STATUS_POSTPONED", "state": "post", "completed": False, "description": "Postponed",
             "detail": "Postponed", "shortDetail": "Postponed"}
CANCELED = {"name": "STATUS_CANCELED", "state": "post", "completed": False, "description": "Canceled", "shortDetail": "Canceled"}
SCHEDULED = {"name": "STATUS_SCHEDULED", "state": "pre", "completed": False, "description": "Scheduled"}


def final(detail="Final", name="STATUS_FINAL"):
    return {"name": name, "state": "post", "completed": True, "description": "Final", "detail": detail, "shortDetail": detail}


def game(event_id, kind, date="2026-12-24T01:15Z", *, season=2, week=None, headline="", period=0, clock="0:00",
         scores=("0", "0"), codes=("HOU", "PHI"), **competition):
    event = {"id": event_id, "date": date, "season": {"year": 2026, "type": season}, "competitions": [{
        "date": date,
        "status": {"type": kind, "period": period, "displayClock": clock},
        "notes": [{"headline": headline}] if headline else [],
        "competitors": [
            {"homeAway": side, "score": score, "team": {"id": f"{event_id}{side}", "abbreviation": code, "displayName": code}}
            for side, score, code in zip(("away", "home"), scores, codes)],
        **competition,
    }]}
    if week is not None:
        event["week"] = {"number": week}
    return event


def football(event, sport="NFL"):
    return SportsDashboard._parse_football_event(event, LA, sport)


def panel_words(sport, board, now):
    """Every text a league's panel sets for this board."""
    plugin, words = SportsDashboard({"id": "sports_dashboard"}), []
    for name in ("_fit_text", "_draw_text_in_box", "_draw_centered_in_box"):
        def recorded(*args, _draw=getattr(plugin, name), **kwargs):
            words.extend(value for value in args if isinstance(value, str))
            return _draw(*args, **kwargs)

        setattr(plugin, name, recorded)
    tiles = plugin._draw_kit_tiles
    plugin._draw_kit_tiles = lambda draw, box, items, *args, **kwargs: (
        words.extend(value for _label, value in items), tiles(draw, box, items, *args, **kwargs))[1]
    image = Image.new("RGB", (552, 268), "white")
    draw, box = ImageDraw.Draw(image), (0, 0, 551, 267)
    if sport == "NBA":
        events = SportsDashboard._parse_nba_espn_events(board, LA)
        plugin._draw_nba_compact_panel(image, draw, box, SportsDashboard._select_nba_events(events, now), "ESPN LIVE", now)
        return words
    parsed = (hockey.parse_scoreboard(SportsDashboard, board, LA) if sport == "NHL"
              else SportsDashboard._parse_football_scoreboard(board, LA, sport))
    card = SportsDashboard._offseason_hub_card(sport, parsed, now)
    getattr(plugin, f"_draw_{sport.lower()}_standalone_panel")(image, draw, box, card, "HUB LIVE", now)
    return words


# Games called off ----------------------------------------------------------------


@pytest.mark.parametrize("kind", [POSTPONED, CANCELED, {**POSTPONED, "name": "STATUS_ABANDONED", "description": "Abandoned"}])
def test_a_game_called_off_is_never_a_finished_goalless_game(kind):
    board = {"events": [game("1", kind), game("2", final(), scores=("3", "1"), period=4)]}

    assert called_off({"type": kind}) and not called_off({"type": final()}) and not called_off({"type": SCHEDULED})
    assert [event["event_id"] for event in SportsDashboard._parse_nba_espn_events(board, LA)] == ["2"]
    assert [event["event_id"] for event in SportsDashboard._parse_wnba_scoreboard(board, LA)["events"]] == ["2"]
    assert [event["event_id"] for event in hockey.parse_scoreboard(SportsDashboard, board, LA)["events"]] == ["2"]
    assert [event["event_id"] for event in SportsDashboard._parse_football_scoreboard(board, LA, "NFL")["events"]] == ["2"]
    assert [event["event_id"] for event in SportsDashboard._parse_worldcup_espn_events(board, LA)] == ["2"]
    assert [event["event_id"] for event in csl.CSLMixin._parse_csl_espn_events(board, LA)] == ["2"]
    assert [event["provider_event_id"] for event in SportsDashboard._parse_club_espn_events("PL", board, LA)] == ["2"]
    status = {"type": {**kind, "completed": False}}
    assert csl.CSLMixin._csl_espn_event_state(status) == SportsDashboard._worldcup_espn_event_state({"status": status}, {}) == "POSTPONED"


def test_a_postponed_playoff_game_takes_no_place_in_the_series():
    def played(event_id, kind, scores):
        return {"id": event_id, "date": "2026-10-20T00:00Z", "statusType": kind,
                "competitors": [{"team": {"abbreviation": code}, "score": score} for code, score in zip(("GS", "ATL"), scores)]}

    series = SportsDashboard._compact_wnba_series({"seasonseries": [{"type": "playoff", "events": [
        played("1", final(), ("80", "70")), played("2", POSTPONED, ("0", "0")), played("3", SCHEDULED, ("0", "0"))]}]}, "3")

    assert [item["id"] for item in series["games"]] == ["1", "3"]

    # All seven games keep their place beside one that was called off.
    events = [played("0", POSTPONED, ("0", "0")), *(played(str(number), final(), ("80", "70")) for number in range(1, 8))]
    series = SportsDashboard._compact_wnba_series({"seasonseries": [{"type": "playoff", "events": events}]}, "7")
    assert [item["id"] for item in series["games"]] == ["1", "2", "3", "4", "5", "6", "7"]


def test_the_schedule_provider_leaves_out_its_postponed_matches_too():
    match = {"id": 1, "utcDate": "2026-12-26T15:00:00Z", "homeTeam": {"name": "Arsenal FC"}, "awayTeam": {"name": "Chelsea FC"}}
    matches = [{**match, "id": number, "status": status}
               for number, status in enumerate(("TIMED", "POSTPONED", "CANCELLED", "FINISHED"), start=1)]

    parsed = SportsDashboard._parse_club_football_data_events("PL", matches, LA)

    assert [event["provider_event_id"] for event in parsed] == ["1", "4"]


def test_a_postponed_match_yields_to_its_new_date_under_the_same_id():
    old = {"events": [game("7", POSTPONED, "2026-12-15T19:45Z")]}
    new = {"events": [game("7", SCHEDULED, "2026-12-23T19:45Z")]}

    merged = SportsDashboard._merge_club_espn_payloads(old, new)

    assert [event["date"] for event in merged["events"]] == ["2026-12-23T19:45Z"]


# Weeks, rounds and times ----------------------------------------------------------


def test_the_card_shows_the_games_own_week_not_the_boards_first_day():
    board = {"week": {"number": 15}, "events": [game("1", final(), "2026-12-22T01:15Z", week=15),
                                                game("2", SCHEDULED, "2026-12-25T01:15Z", week=16)]}
    card = SportsDashboard._offseason_hub_card("NFL", SportsDashboard._parse_football_scoreboard(board, LA, "NFL"), NOW)

    assert card["main"]["event_id"] == "2" and card["week_label"] == "WEEK 15"
    assert SportsDashboard._football_header_week_label(card, card["main"]) == "WEEK 16"


@pytest.mark.parametrize("sport, season, week, headline, label", [
    ("NFL", 3, 1, "NFC Wild Card Playoffs", "WILD CARD"),
    ("NFL", 3, 2, "AFC Divisional Playoffs", "DIVISIONAL"),
    ("NFL", 3, 3, "NFC Championship", "NFC CHAMPIONSHIP"),
    ("NFL", 3, 4, "Pro Bowl Games", "PRO BOWL"),
    ("NFL", 3, 5, "Super Bowl LX", "SUPER BOWL"),
    ("NFL", 3, 1, "", "PLAYOFFS"),
    ("NFL", 1, 2, "", "PRESEASON"),
    ("NFL", 2, 16, "NFL London Games", "WEEK 16"),
    ("NCAA", 3, 1, "College Football Playoff Quarterfinal at the Allstate Sugar Bowl", "PLAYOFF"),
    ("NCAA", 3, 1, "College Football Playoff National Championship Presented by AT&T", "NATIONAL CHAMPIONSHIP"),
    ("NCAA", 3, 1, "FCS Championship - Semifinals", "FCS POSTSEASON"),
    ("NCAA", 3, 1, "Myrtle Beach Bowl", "BOWL SEASON"),
    ("NCAA", 3, 1, "The Very Long Name of a Sponsoring Company Bowl", "BOWL SEASON"),
])
def test_playoff_games_are_named_by_their_round_not_a_week_that_starts_again_at_one(sport, season, week, headline, label):
    event = football(game("1", SCHEDULED, season=season, week=week, headline=headline), sport)

    assert SportsDashboard._football_header_week_label({"week_label": f"WEEK {week}"}, event) == label


def test_a_game_without_a_set_time_shows_its_eastern_day_and_no_time():
    now = datetime(2027, 1, 12, 9, 0, tzinfo=LA)
    raw = game("1", SCHEDULED, "2027-01-16T05:00Z", season=3, week=1, timeValid=False)
    event = football(raw)

    assert event["time_tbd"] is True and event["start"].date().isoformat() == "2027-01-16"
    assert event["status_text"] == "TBD"
    assert SportsDashboard._nfl_status_pill_label(event, now) == "SAT TBD"
    assert SportsDashboard._kit_countdown_label(event["start"], now, event["time_tbd"]) == "TBD"
    assert SportsDashboard._kit_day_slot(event, now) == ("SAT", "TBD")
    assert SportsDashboard._nfl_scoreboard_state_labels(event, now)[:2] == ("SAT", "TBD")
    assert SportsDashboard._nfl_scoreboard_state_labels(event, now + timedelta(days=4))[0] == "TBD"
    spec = SportsDashboard({"id": "sports_dashboard"})._football_spec("NFL")
    assert SportsDashboard._kit_ticker_clock(event, now + timedelta(days=4), spec)[0] == "TBD"
    basketball = SportsDashboard._parse_nba_espn_events({"events": [raw]}, LA)[0]
    assert SportsDashboard._basketball_pill_label(basketball, now) == "SAT TBD"

    timed = football(game("2", SCHEDULED, "2027-01-16T05:00Z", timeValid=True))
    assert timed["time_tbd"] is False
    assert SportsDashboard._nfl_status_pill_label(timed, now) == "FRI 9:00 PM"


@pytest.mark.parametrize("sport", ["NFL", "NCAA", "NBA", "NHL"])
def test_no_panel_draws_a_time_for_games_that_have_none(sport):
    board = {"events": [game(str(number), SCHEDULED, "2027-01-16T05:00Z", season=3, week=1, timeValid=False, codes=codes)
                        for number, codes in enumerate((("BOS", "NYI"), ("DAL", "PHI"), ("CHI", "BUF")), start=1)]}
    words = panel_words(sport, board, datetime(2027, 1, 14, 9, 0, tzinfo=LA))

    assert "SAT TBD" in words
    assert [word for word in words if re.search(r"\d:\d\d|IN \d", word)] == []


def test_the_offseason_opener_without_a_set_time_shows_its_day_only():
    board = {"events": [game("1", final(), "2026-06-14T00:30Z", season=3, scores=("94", "90")),
                        game("2", SCHEDULED, "2026-10-20T04:00Z", timeValid=False)]}
    words = panel_words("NBA", board, datetime(2026, 7, 20, 9, 0, tzinfo=LA))

    assert "10/20 TBD" in words


def test_the_kept_nba_schedule_still_knows_a_game_has_no_set_time():
    raw = game("1", SCHEDULED, "2027-01-16T05:00Z", timeValid=False)
    kept = json.loads(json.dumps(nba_calendar._compact(raw)))

    assert SportsDashboard._parse_nba_espn_events({"events": [kept]}, LA)[0]["time_tbd"] is True


def test_a_series_game_without_a_set_time_shows_none_in_its_slot(monkeypatch):
    raw = {"id": "2", "date": "2026-10-23T04:00Z", "timeValid": False, "statusType": SCHEDULED,
           "competitors": [{"team": {"abbreviation": code}, "score": "0"} for code in ("GS", "ATL")]}
    series = SportsDashboard._compact_wnba_series({"seasonseries": [{"type": "playoff", "events": [raw]}]}, "2")
    kept = SportsDashboard._parse_wnba_series(series, LA)[0]
    assert kept["time_tbd"] is True and kept["start"].date().isoformat() == "2026-10-23"

    board = {"events": [game("2", SCHEDULED, "2026-10-23T04:00Z", headline="WNBA Finals - Game 2", codes=("GS", "ATL"),
                             timeValid=False)]}
    event = SportsDashboard._parse_wnba_scoreboard(board, LA)["events"][0]
    plugin, drawn = SportsDashboard({"id": "sports_dashboard"}), []
    monkeypatch.setattr(plugin, "_draw_centered_in_box", lambda _draw, _box, text, *_args: drawn.append(text))
    image = Image.new("RGB", (400, 80), "white")
    for history in ({}, {2: kept}):
        drawn.clear()
        plugin._draw_basketball_series_slots(image, ImageDraw.Draw(image), (0, 0, 399, 60), event, [event], 3,
                                             plugin._basketball_spec("WNBA"), history=history, now=NOW)
        assert "TBD" in drawn and "11:59" not in drawn and "10/23" in drawn


def test_other_games_are_tonight_only_when_one_is():
    tomorrow = {"state": "unstarted", "start": NOW + timedelta(days=1)}
    today = {"state": "unstarted", "start": NOW + timedelta(hours=8)}
    live = {"state": "inprogress", "start": NOW - timedelta(hours=10)}
    over = {"state": "completed", "start": NOW - timedelta(hours=14)}
    title = SportsDashboard._kit_ticker_title

    assert title([tomorrow, over], NOW) == "UP NEXT"
    assert title([today, tomorrow], NOW) == title([live, tomorrow], NOW) == "TONIGHT"
    assert title([over], NOW) == "RESULTS"


# Hockey ---------------------------------------------------------------------------


def hockey_game(kind, period, clock="12:33", season=2, headline=""):
    board = {"events": [game("1", kind, period=period, clock=clock, season=season, headline=headline, codes=("BOS", "NYI"))]}
    return hockey.parse_scoreboard(SportsDashboard, board, LA)["events"][0]


@pytest.mark.parametrize("period, season, detail, label", [
    (2, 2, "12:33 - 2nd", "P2 12:33"),
    (4, 2, "12:33 - OT", "OT 12:33"),
    (5, 2, "0:00 - SO", "SO"),
    (5, 3, "12:33 - 2OT", "2OT 12:33"),
    (1, 2, "End of 1st", "END P1"),
])
def test_hockeys_live_clock_counts_periods_not_quarters(period, season, detail, label):
    kind = {"name": "STATUS_IN_PROGRESS", "state": "in", "completed": False, "description": "In Progress",
            "detail": detail, "shortDetail": detail}
    event = hockey_game(kind, period, season=season)

    assert SportsDashboard._basketball_pill_label(event, NOW) == label
    assert " ".join(SportsDashboard._basketball_state_labels(event, NOW)[:2]).strip() == label


def test_basketballs_live_clock_keeps_its_quarters():
    kind = {"name": "STATUS_IN_PROGRESS", "state": "in", "completed": False, "shortDetail": "2:31 - 4th"}
    events = SportsDashboard._parse_nba_espn_events({"events": [
        game("1", kind, period=4, clock="2:31"), game("2", kind, period=5, clock="2:31")]}, LA)

    assert [SportsDashboard._basketball_pill_label(event, NOW) for event in events] == ["Q4 2:31", "OT 2:31"]


def test_a_shootout_final_says_so_and_a_double_overtime_final_does_not():
    shootout = hockey_game(final("Final/SO"), 5)
    double_overtime = hockey_game(final("Final/2OT"), 5, season=3, headline="Stanley Cup Final - Game 3")
    spec = SportsDashboard({"id": "sports_dashboard"})._basketball_spec("NHL")

    assert SportsDashboard._basketball_pill_label(shootout, NOW) == "FINAL/SO"
    assert SportsDashboard._kit_ticker_clock(shootout, NOW, spec)[0] == "FINAL/SO"
    assert SportsDashboard._basketball_pill_label(double_overtime, NOW) == "FINAL/OT"
    assert SportsDashboard._basketball_period_label(shootout, 5) == "SO"
    assert SportsDashboard._basketball_period_label(double_overtime, 5) == "2OT"

    board = {"events": [game("1", final("Final/SO"), "2026-12-22T01:00Z", period=5, scores=("3", "2"), codes=("BOS", "NYI"))]}
    for competitor in board["events"][0]["competitions"][0]["competitors"]:
        competitor["linescores"] = [{"value": 1.0}, {"value": 0.0}, {"value": 1.0}, {"value": 0.0}, {"value": 0.0}]
    words = panel_words("NHL", board, NOW)
    assert "SO" in words and "2OT" not in words


@pytest.mark.parametrize("season, headline, tier", [
    (3, "Stanley Cup Final - Game 4", "S"), (3, "East Final - Game 3", "A"), (3, "West 1st Round - Game 4", "A"),
    (3, "", "A"), (2, "", "C"), (2, "Winter Classic", "C"),
])
def test_the_stanley_cup_outranks_a_regular_season_game(season, headline, tier):
    assert event_ranking.team_sport_tier("NHL", hockey_game(SCHEDULED, 0, season=season, headline=headline)) == tier


def test_the_college_title_game_ranks_as_a_final_though_its_headline_is_cut_short():
    headline = "College Football Playoff National Championship Presented by AT&T"
    assert event_ranking.team_sport_tier("NCAA", football(game("1", SCHEDULED, season=3, week=1, headline=headline), "NCAA")) == "S"


# Club football cache --------------------------------------------------------------


@pytest.mark.parametrize("minutes, seconds", [(-16, 900), (-10, 60), (2, 60), (60, 60), (119, 60), (121, 900)])
def test_a_match_is_asked_for_every_minute_from_before_kick_off_until_its_time_has_passed(minutes, seconds):
    start = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)

    assert SportsDashboard._club_espn_cache_seconds(
        [{"status": "SCHEDULED", "start_utc": start}], start + timedelta(minutes=minutes)) == seconds


# Failed feeds ---------------------------------------------------------------------


@pytest.fixture
def hub(monkeypatch, tmp_path):
    """The hub with its clock and its feeds in hand: ``down`` names the sources that fail."""
    plugin = SportsDashboard({"id": "sports_dashboard"})
    plugin.down, plugin.asked = set(), []

    class Clock(datetime):
        current = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    def fetch(_session, url, params):
        key = next((name for part, name in (("/nfl/", "nfl"), ("college", "ncaa"), ("/nhl/", "nhl"), ("/wnba/", "wnba"),
                                            ("golf", "pga")) if part in url), "mlb")
        plugin.asked.append(key)
        if key in plugin.down or f"{key}:{params.get('dates')}" in plugin.down:
            raise OSError(f"{key} down")
        if key == "nhl":
            return {"events": [game(f"nhl{params['dates']}", SCHEDULED, "2026-12-24T01:00Z")]}
        return {"events": [game(key, SCHEDULED, "2026-12-25T01:15Z", week=16)]} if key in ("nfl", "ncaa") else {}

    monkeypatch.setattr(offseason_hub, "datetime", Clock)
    monkeypatch.setattr(offseason_hub, "fetch_scoreboard", fetch)
    monkeypatch.setattr(offseason_hub, "get_http_session", lambda: None)
    monkeypatch.setattr(plugin, "_sports_dashboard_cache_dir", lambda: tmp_path)

    def load(minutes, down=(), settings=None):
        Clock.current = NOW + timedelta(minutes=minutes)
        plugin.down = set(down)
        plugin.asked.clear()
        payload, state, _ = plugin._load_offseason_hub_payload(settings or {}, LA, Clock.current)
        return [key for key in ("nfl", "ncaa", "nhl") if payload["payloads"][key].get("events")], state, bool(plugin.asked)

    plugin.load = load
    return plugin


@pytest.mark.parametrize("settings", [{}, {"_inkypi_sports_low_memory": True}])
def test_a_failed_league_keeps_its_last_answer_and_is_asked_again_within_minutes(hub, caplog, settings):
    everything = ["nfl", "ncaa", "nhl"]
    assert hub.load(0, settings=settings) == (everything, "HUB LIVE", True)
    assert hub.load(61, down=("nfl", "ncaa"), settings=settings) == (everything, "HUB LIVE", True)
    assert "source: nfl | error: nfl down" in caplog.text

    assert hub.load(70, settings=settings) == (everything, "HUB CACHE", False)
    assert hub.load(77, settings=settings) == (everything, "HUB LIVE", True)
    # Whole again, the cache lives its ordinary hour.
    assert hub.load(130, settings=settings) == (everything, "HUB CACHE", False)


def test_a_league_failing_for_hours_goes_and_waits_for_the_ordinary_refresh(hub):
    hub.load(0)
    for minutes in range(61, 61 + 180, 20):
        assert "nfl" in hub.load(minutes, down=("nfl",))[0]
    assert hub.load(221 + 61, down=("nfl",)) == (["ncaa", "nhl"], "HUB LIVE", True)
    assert hub.load(221 + 61 + 40, down=("nfl",)) == (["ncaa", "nhl"], "HUB CACHE", False)


def test_when_every_source_fails_the_old_board_stays_as_a_stale_one(hub):
    hub.load(0)
    down = ("nfl", "ncaa", "nhl", "wnba", "pga", "mlb")
    assert hub.load(61, down=down) == (["nfl", "ncaa", "nhl"], "HUB STALE", True)
    assert json.loads(hub._offseason_hub_cache_path().read_text(encoding="utf-8"))["errors"] == {}
    # A live game's page redraws every minute: without a network it asks no more than the others do.
    assert hub.load(62) == (["nfl", "ncaa", "nhl"], "HUB STALE", False)
    assert hub.load(63, settings={"forceRefresh": True}, down=down) == (["nfl", "ncaa", "nhl"], "HUB STALE", True)
    assert json.loads(hub._offseason_hub_state_path().read_text(encoding="utf-8"))["count"] == 3
    # Then it asks again, instead of keeping a made-up board for an hour.
    assert hub.load(79) == (["nfl", "ncaa", "nhl"], "HUB LIVE", True)


def test_a_missing_hockey_day_is_filled_from_the_board_before(hub):
    hub.load(0)
    hub.load(61, down=("nhl:20261223",))
    payload = json.loads(hub._offseason_hub_cache_path().read_text(encoding="utf-8"))["payloads"]["nhl"]

    assert sorted(event["id"] for event in payload["events"]) == ["nhl20261221", "nhl20261222", "nhl20261223", "nhl20261224"]


def test_a_cancelled_refresh_is_not_a_failed_source(hub, monkeypatch):
    hub.load(0)

    def cancelled(*_args):
        raise TaskCancelled("cancelled")

    monkeypatch.setattr(offseason_hub, "fetch_scoreboard", cancelled)
    with pytest.raises(TaskCancelled):
        hub.load(61)
    with pytest.raises(TaskCancelled):
        hub._load_offseason_hub({}, LA, NOW + timedelta(minutes=61))
