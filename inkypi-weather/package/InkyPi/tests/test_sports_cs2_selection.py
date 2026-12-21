"""Fresh live/upcoming fixtures outrank results without a local-date gate."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
import requests

from plugins.sports_dashboard.cs2_cards import parse_cs2_card
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from tests.test_sports_cs2_follow import bo3_offline, cs_match, loader  # noqa: F401 (bo3_offline: autouse)

SETTINGS = {"pandaScoreCs2HltvLogos": "false"}
TZ = ZoneInfo("America/Los_Angeles")


def select(plugin, card, source, now, lol_cards=()):
    card["source_state"] = source
    valve = plugin._select_valve_esports([card], now)
    return plugin._select_right_esports_sidebar(lol_cards, valve, source, now)


def lol_card(now, hours=1, league="LPL", live=False):
    event = {"start": now + timedelta(hours=hours), "state": "inProgress" if live else "unstarted"}
    return {
        "league_key": league,
        "selected": {"main": event, "live": [event] if live else [], "upcoming": [] if live else [event]},
        "source_state": "LIVE DATA",
        "priority": 0 if league == "LPL" else 1,
    }


def open_match(now, *, match_id=601, status="running", offset=-1):
    match = cs_match(
        now, match_id=match_id, status=status, offset=offset, event="Winter Cup", team_a="Alpha", team_b="Bravo"
    )
    match["serie"]["id"] = 1002
    match["tournament"]["tier"] = "c"
    return match


def test_default_discovery_finds_live_match_outside_list_and_keeps_its_own_schedule(monkeypatch, tmp_path):
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    other = cs_match(now)
    live = open_match(now)
    next_match = open_match(now, match_id=602, status="not_started", offset=4)
    plugin, device, session = loader(monkeypatch, tmp_path, {
        "running": [live], "upcoming": [other], "series:1002": [other, next_match],
    })
    card, _ = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert card["status"] == "LIVE" and card["window_active"]
    assert card["main"]["match_id"] == "601" and not card["main"]["followed_team"]
    assert [row["match_id"] for row in card["upcoming"]] == ["602"]
    assert session.calls[-1][0] == "series:1002"
    session.feeds["running"] = [live, cs_match(now, match_id=503, status="running", offset=-2)]
    refreshed, _ = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now + timedelta(minutes=4))
    assert refreshed["main"]["match_id"] == "503"
    assert session.calls[-1][0] == "series:1001"


def test_idle_discovery_rechecks_only_running_every_five_minutes(monkeypatch, tmp_path):
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    plugin, device, session = loader(monkeypatch, tmp_path, {})
    card, _ = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert card is None
    assert [feed for feed, _ in session.calls] == ["running", "upcoming", "past"]
    session.feeds["running"] = [open_match(now)]
    card, _ = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now + timedelta(seconds=299))
    assert card is None and len(session.calls) == 3
    card, _ = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now + timedelta(minutes=5))
    assert card["status"] == "LIVE" and card["main"]["match_id"] == "601"
    assert [feed for feed, _ in session.calls[3:]] == ["running", "series:1002"]


def test_custom_team_loader_keeps_its_filter_and_idle_schedule_ttl(monkeypatch, tmp_path):
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    settings = {**SETTINGS, "pandaScoreCs2FollowedTeams": "MOUZ"}
    plugin, device, session = loader(monkeypatch, tmp_path, {
        "running": [open_match(now)], "upcoming": [cs_match(now, offset=72)],
    })
    for minutes in (0, 5):
        card, _ = plugin._load_pandascore_cs2_card(settings, device, TZ, now + timedelta(minutes=minutes))
        assert card["status"] == "NEXT" and card["main"]["match_id"] == "501"
    assert [feed for feed, _ in session.calls] == ["running", "upcoming", "past", "series:1001"]


@pytest.mark.parametrize(
    "offset,other_hours,expected", [(2, 72, "601"), (24, 72, "601"), (25, 72, "501"), (2, 2, "501")]
)
def test_open_fixture_only_beats_later_followed_match_within_one_day(offset, other_hours, expected):
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    near = open_match(now, status="not_started", offset=offset)
    rows = [near, cs_match(now, offset=other_hours)]
    card = parse_cs2_card(rows, TZ, now, allow_open_matches=True)
    assert card["main"]["match_id"] == expected
    assert parse_cs2_card([near], TZ, now, allow_open_matches=True)["main"]["match_id"] == "601"


def test_open_discovery_never_overrides_explicit_teams_or_leaks_to_other_parsers():
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    live = open_match(now)
    assert parse_cs2_card([live], TZ, now) is None
    assert parse_cs2_card([live], TZ, now, {"pandaScoreCs2FollowedTeams": "G2"}, allow_open_matches=True) is None
    near = open_match(now, match_id=602, status="not_started", offset=1)
    card = parse_cs2_card(
        [live, near, cs_match(now)], TZ, now, {"pandaScoreCs2FollowedTeams": "MOUZ"}, allow_open_matches=True
    )
    assert card["main"]["match_id"] == "501"


def test_open_discovery_drops_invalid_live_rows_even_from_same_series():
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    stale = {**open_match(now, match_id=602), "_cs2_feed_fresh": False}
    old = cs_match(now, status="running", offset=-4)
    old["serie"]["id"] = 1002
    future = open_match(now, match_id=603, offset=0.25)
    finished = {**open_match(now, match_id=604), "end_at": now.isoformat()}
    unknown = open_match(now, match_id=605)
    unknown["opponents"][0]["opponent"]["name"] = "TBD"
    scheduled = {**open_match(now, match_id=606), "_cs2_feed": "upcoming"}
    won = {**open_match(now, match_id=607), "winner_id": 1}
    rows = [old, stale, future, finished, unknown, scheduled, won]
    assert parse_cs2_card(rows, TZ, now, allow_open_matches=True) is None
    card = parse_cs2_card([*rows, open_match(now)], TZ, now, allow_open_matches=True)
    assert [row["match_id"] for row in card["live"]] == ["601"]


@pytest.mark.parametrize("hours,wins,eligible", [(4, 0, False), (4, 1, True), (4, 2, False), (7, 1, False)])
def test_open_live_match_requires_progress_after_three_hours(hours, wins, eligible):
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    match = open_match(now, offset=-hours)
    match["results"] = [{"team_id": 1, "score": wins}, {"team_id": 2, "score": 0}]
    card = parse_cs2_card([match], TZ, now, allow_open_matches=True)
    assert bool(card) is eligible


def test_open_discovery_prefers_higher_tier_and_then_more_recent_live_match():
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    earlier = open_match(now, match_id=602, offset=-2)
    later = open_match(now, match_id=603, offset=-1)
    earlier["tournament"]["tier"] = later["tournament"]["tier"] = "s"
    rows = [earlier, open_match(now, offset=-0.1), later]
    card = parse_cs2_card(rows, TZ, now, allow_open_matches=True)
    assert card["main"]["match_id"] == "603"


def test_default_recent_result_needs_complete_fresh_scores_and_never_opens_a_live_window():
    now = datetime(2026, 12, 21, 13, tzinfo=timezone.utc)
    result = open_match(now, status="finished", offset=-25)
    result["end_at"] = (now - timedelta(hours=23)).isoformat()
    result["results"] = [{"team_id": 1, "score": 2}, {"team_id": 2, "score": 1}]
    card = parse_cs2_card([result], TZ, now, allow_open_matches=True)
    assert card["status"] == "RECENT" and not card["window_active"]
    assert card["main"]["end"] == now - timedelta(hours=23)
    assert parse_cs2_card([result, cs_match(now)], TZ, now, allow_open_matches=True)["status"] == "NEXT"
    far = cs_match(now, offset=72)
    assert parse_cs2_card([far, result], TZ, now, allow_open_matches=True)["main"]["match_id"] == "601"
    for updates in (
        {"_cs2_feed_fresh": False}, {"end_at": None}, {"results": []},
        {"results": [{"team_id": 1, "score": 1}, {"team_id": 2, "score": 0}]},
    ):
        assert parse_cs2_card([{**result, **updates}], TZ, now, allow_open_matches=True) is None


def test_future_discovery_is_cached_and_replaces_empty_or_finished_sidebar(monkeypatch, tmp_path):
    now = datetime(2026, 9, 6, 20, tzinfo=TZ)
    main = cs_match(now, offset=11)
    own_next = cs_match(now, match_id=502, offset=5, team_a="Small A", team_b="Small B")
    plugin, device, session = loader(monkeypatch, tmp_path, {"upcoming": [main], "series:1001": [own_next]})
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert card["main"]["match_id"] == "501"
    assert card["upcoming"][0]["match_id"] == "502"
    assert (tmp_path / "pandascore_cs2_follow.json").exists()
    choice = select(plugin, card, source, now)
    assert choice["kind"] == "valve"
    count = len(session.calls)
    cached, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now + timedelta(seconds=30))
    assert len(session.calls) == count
    assert cached["window_active"]


@pytest.mark.parametrize("minutes", [0, 2])
def test_cached_discovery_stays_eligible_across_local_midnight(monkeypatch, tmp_path, minutes):
    now = datetime(2026, 9, 6, 23, 59, tzinfo=TZ)
    plugin, device, session = loader(monkeypatch, tmp_path, {"upcoming": [cs_match(now)]})
    plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    count = len(session.calls)
    current = now + timedelta(minutes=minutes)
    card, source = plugin._load_pandascore_cs2_card(
        {**SETTINGS, "_inkypi_ewc_cache_only": True}, device, TZ, current
    )
    assert len(session.calls) == count
    assert select(plugin, card, source, current)["kind"] == "valve"


def test_own_schedule_can_make_today_active_before_followed_match(monkeypatch, tmp_path):
    now = datetime(2026, 9, 6, 12, tzinfo=TZ)
    main = cs_match(now, offset=24)
    local = cs_match(now, match_id=502, offset=1, team_a="Small A", team_b="Small B")
    plugin, device, _ = loader(monkeypatch, tmp_path, {"upcoming": [main], "series:1001": [local]})
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert select(plugin, card, source, now)["kind"] == "valve"
    # An expired event schedule cannot reopen today's slot from an old row.
    cached, source = plugin._load_pandascore_cs2_card(
        {**SETTINGS, "_inkypi_ewc_cache_only": True}, device, TZ, now + timedelta(minutes=16)
    )
    assert not cached["window_active"]


def test_live_match_keeps_slot_across_midnight_but_yields_to_live_lpl(monkeypatch, tmp_path):
    now = datetime(2026, 9, 7, 0, 30, tzinfo=TZ)
    plugin, device, _ = loader(monkeypatch, tmp_path, {"running": [cs_match(now, status="running", offset=-2)]})
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert select(plugin, card, source, now)["kind"] == "valve"
    choice = select(plugin, card, source, now, [lol_card(now, live=True)])
    assert choice["kind"] == "lol" and choice["choice"]["league_key"] == "LPL"


@pytest.mark.parametrize("main_hours,next_hours,expected", [(1, 3, "valve"), (3, 1, "valve"), (3, 4, "lol")])
def test_cross_module_next_time_includes_main_and_event_schedule(monkeypatch, tmp_path, main_hours, next_hours, expected):
    now = datetime(2026, 9, 6, 12, tzinfo=timezone.utc)
    main = cs_match(now, offset=main_hours)
    own_next = cs_match(now, match_id=502, offset=next_hours)
    plugin, device, _ = loader(monkeypatch, tmp_path, {"upcoming": [main], "series:1001": [own_next]})
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, timezone.utc, now)
    assert select(plugin, card, source, now, [lol_card(now, hours=2)])["kind"] == expected


def test_sidebar_uses_earlier_confirmed_series_match_for_ranking_and_display(monkeypatch, tmp_path):
    now = datetime(2026, 9, 6, 12, tzinfo=timezone.utc)
    main = cs_match(now, offset=26)
    local = cs_match(now, match_id=502, offset=0.25, team_a="Team A", team_b="Team B")
    plugin, device, _ = loader(monkeypatch, tmp_path, {"upcoming": [main], "series:1001": [local]})
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, timezone.utc, now)
    choice = select(plugin, card, source, now, [lol_card(now, hours=2)])
    primary = choice["selected"]["primary"]
    assert primary["main"]["match_id"] == "502"
    assert [row["match_id"] for row in primary["upcoming"]] == ["501"]
    assert card["main"]["match_id"] == "501"


def test_finished_event_yields_to_tomorrows_next_event(monkeypatch, tmp_path):
    now = datetime(2026, 9, 6, 20, tzinfo=TZ)
    future = cs_match(now, match_id=502, offset=11)
    future["serie"]["id"] = 1002
    plugin, device, _ = loader(monkeypatch, tmp_path, {
        "past": [cs_match(now, status="finished", offset=-2)], "upcoming": [future]
    })
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert card["event_id"] == "series:1002"
    assert select(plugin, card, source, now)["kind"] == "valve"


def test_overdue_pending_match_cannot_hide_a_different_tournament(monkeypatch, tmp_path):
    now = datetime(2026, 12, 20, 12, tzinfo=TZ)
    pending = cs_match(now, offset=-2)
    future = cs_match(now, match_id=502, offset=1, event="Other Cup")
    future["serie"]["id"] = 1002
    plugin, device, session = loader(monkeypatch, tmp_path, {"upcoming": [pending, future]})
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert card["event_id"] == "series:1002" and card["window_active"]
    assert session.calls[-1][0] == "series:1002"
    assert select(plugin, card, source, now)["kind"] == "valve"


def test_overdue_series_row_does_not_displace_next_match_or_live_lol(monkeypatch, tmp_path):
    now = datetime(2026, 12, 20, 12, tzinfo=TZ)
    live = cs_match(now, status="running", offset=-1)
    pending = cs_match(now, match_id=502, offset=-2)
    future = cs_match(now, match_id=503, offset=2)
    plugin, device, _ = loader(monkeypatch, tmp_path, {
        "running": [live], "series:1001": [pending, future],
    })
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert [row["match_id"] for row in card["upcoming"]] == ["503"]
    assert select(plugin, card, source, now, [lol_card(now, live=True)])["kind"] == "lol"


def test_full_first_page_cannot_hide_next_tournament_or_its_results(monkeypatch, tmp_path):
    now = datetime(2026, 12, 20, 12, tzinfo=TZ)
    pending = cs_match(now, offset=-2)
    old = cs_match(now, match_id=502, status="finished", offset=-1)
    future = cs_match(now, match_id=503, offset=1, event="Other Cup")
    result = cs_match(now, match_id=504, status="finished", offset=-3, event="Other Cup")
    future["serie"]["id"] = result["serie"]["id"] = 1002
    plugin, device, session = loader(monkeypatch, tmp_path, {
        "upcoming": lambda params: [pending] * 100 if params["page[number]"] == 1 else [future],
        "past": lambda params: [old] * 100 if params["page[number]"] == 1 else [result],
    })
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    for feed in ("upcoming", "past"):
        assert [p["page[number]"] for name, p in session.calls if name == feed] == [1, 2]
    assert card["main"]["match_id"] == "503"
    assert [row["match_id"] for row in card["recent"]] == ["504"]
    assert select(plugin, card, source, now)["kind"] == "valve"


def test_stale_own_schedule_cannot_beat_earlier_trusted_lpl(monkeypatch, tmp_path):
    now = datetime(2026, 9, 6, 12, tzinfo=TZ)
    plugin, device, session = loader(monkeypatch, tmp_path, {
        "upcoming": [cs_match(now, offset=4)],
        "series:1001": [cs_match(now, match_id=502, offset=1)],
    })
    plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    session.feeds["series:1001"] = requests.Timeout("offline")
    current = now + timedelta(minutes=16)
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, current)
    assert card["window_active"] and card["schedule_state"] == "stale"
    assert card["main"]["feed_fresh"] and "PARTIAL" in source
    assert select(plugin, card, source, current, [lol_card(now, hours=2)])["kind"] == "lol"


def test_successful_empty_schedule_keeps_independently_fresh_future_main(monkeypatch, tmp_path):
    now = datetime(2026, 9, 6, 12, tzinfo=TZ)
    plugin, device, session = loader(monkeypatch, tmp_path, {
        "upcoming": [cs_match(now, offset=24)],
        "series:1001": [cs_match(now, match_id=502, offset=1)],
    })
    card, _ = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert card["window_active"]
    session.feeds["series:1001"] = []
    current = now + timedelta(minutes=16)
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, current)
    assert card["main"]["match_id"] == "501" and card["upcoming"] == []
    assert select(plugin, card, source, current)["kind"] == "valve"


@pytest.mark.parametrize("status,offset", [("not_started", -2), ("finished", -0.25)])
def test_yesterdays_pending_or_finished_match_does_not_hold_slot(monkeypatch, tmp_path, status, offset):
    now = datetime(2026, 9, 7, 0, 30, tzinfo=TZ)
    feed = "upcoming" if status == "not_started" else "past"
    plugin, device, _ = loader(monkeypatch, tmp_path, {feed: [cs_match(now, status=status, offset=offset)]})
    card, source = plugin._load_pandascore_cs2_card(SETTINGS, device, TZ, now)
    assert select(plugin, card, source, now)["kind"] == "lol"
