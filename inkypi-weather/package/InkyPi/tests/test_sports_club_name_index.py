"""Club names matched with the localized clubs, as the schedule merge does for a whole season."""

from datetime import datetime, timedelta, timezone

import pytest

import plugins.sports_dashboard.club_football as club_football
from plugins.sports_dashboard.club_football_localization import CLUB_FOOTBALL_TEAM_LOCALIZATIONS
from plugins.sports_dashboard.common import _normalize_country_alias
from plugins.sports_dashboard.sports_dashboard import SportsDashboard

NOW = datetime(2026, 12, 19, 14, 0, tzinfo=timezone.utc)


def _plain_match_key(name):
    key = _normalize_country_alias(name)
    for suffix in ("footballclub", "calcio", "fc", "cf"):
        if key.endswith(suffix) and len(key) > len(suffix) + 2:
            return key[:-len(suffix)]
    return key


@pytest.mark.parametrize("league", sorted(CLUB_FOOTBALL_TEAM_LOCALIZATIONS))
def test_indexed_club_names_answer_as_a_search_through_the_whole_league_does(league):
    entries = CLUB_FOOTBALL_TEAM_LOCALIZATIONS[league]
    names = [name for _id, name, _zh in entries]
    names += [f"{name} FC" for name in names] + ["", None, "FC", "TBD", "Some New Club", "巴黎圣日耳曼"]
    for name in names:
        key = _plain_match_key(name)
        wanted = {key, *(f"local:{league}:{entry_id}" for entry_id, english, _zh in entries
                         if _plain_match_key(english) == key)} if key else set()
        assert SportsDashboard._club_team_identity_keys(league.lower(), name) == wanted
        chinese = next((zh for _id, english, zh in entries if key and _plain_match_key(english) == key), None)
        if chinese:
            assert SportsDashboard._club_team_zh_name(league, "Unlisted", aliases=(name,)) == chinese
            assert SportsDashboard._club_team_zh_name(league, name) == chinese


def test_merging_a_season_normalizes_each_club_name_once(monkeypatch):
    calls = []
    plain = club_football._normalize_country_alias
    monkeypatch.setattr(club_football, "_normalize_country_alias", lambda value: calls.append(value) or plain(value))
    club_football._team_match_key.cache_clear()
    club_football._localized_clubs.cache_clear()
    clubs = [name for _id, name, _zh in CLUB_FOOTBALL_TEAM_LOCALIZATIONS["PL"] if not name.endswith("FC")][:10]

    def fixtures(provider, suffix):
        return [
            SportsDashboard._club_base_event("PL", NOW + timedelta(days=day), "SCHEDULED",
                                             clubs[slot] + suffix, clubs[(slot + 1 + day) % 10] + suffix,
                                             provider=provider)
            for day in range(18) for slot in range(0, 10, 2) if (slot + 1 + day) % 10 != slot
        ]

    schedule, scores = fixtures("football-data.org", " FC"), fixtures("ESPN", "")
    merged = SportsDashboard._merge_club_football_events(schedule, scores)

    assert len(merged) == len(schedule)
    assert {event["provider"] for event in merged} == {"football-data.org+ESPN"}
    assert len(calls) == len(set(calls))
