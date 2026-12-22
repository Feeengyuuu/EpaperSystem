from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import requests

from plugins.sports_dashboard import f1, f1_digest
from plugins.sports_dashboard.sports_dashboard import SportsDashboard

START = datetime(2026, 10, 31, 20, 0, tzinfo=timezone.utc)
LATER = START + timedelta(hours=3)
DRIVERS = [{"driver_number": 12, "name_acronym": "ANT", "team_name": "Mercedes"},
           {"driver_number": 1, "name_acronym": "VER", "team_name": "Red Bull Racing"}]


def _session(key, kind, start, minutes=60, name=None):
    return {"session_key": key, "session_type": kind, "session_name": name or kind,
            "date_start": start.isoformat(), "date_end": (start + timedelta(minutes=minutes)).isoformat()}


def test_a_practice_or_qualifying_keeps_each_drivers_best_lap():
    assert f1_digest.best_lap(77.565) == 77.565
    # Qualifying: Q1-Q3, the last part a driver reached.
    assert f1_digest.best_lap([76.9, 76.5, None]) == 76.5
    assert f1_digest.best_lap([None, None, None]) is None
    assert f1_digest.lap_label(76.402) == "1:16.402"
    assert f1_digest.lap_label(59.87) == "59.870"


def test_a_race_keeps_its_tyres_and_how_often_the_safety_car_came_out():
    session = _session(9, "Race", START, name="Race")
    stints = [{"driver_number": 12, "stint_number": 2, "compound": "HARD"},
              {"driver_number": 12, "stint_number": 1, "compound": "MEDIUM"},
              {"driver_number": 1, "stint_number": 1, "compound": "SOFT"},
              {"driver_number": 1, "stint_number": 2, "compound": "UNKNOWN"}]
    control = [{"category": "SafetyCar", "message": "SAFETY CAR DEPLOYED"},
               {"category": "SafetyCar", "message": "SAFETY CAR IN THIS LAP"},
               {"category": "SafetyCar", "message": "VIRTUAL SAFETY CAR DEPLOYED"},
               {"category": "Flag", "flag": "RED", "message": "RED FLAG"},
               {"category": "Flag", "flag": "YELLOW", "message": "YELLOW IN TRACK SECTOR 4"}]
    results = [{"position": 2, "driver_number": 1, "duration": 5800.1}, {"position": 1, "driver_number": 12, "duration": 5790.0}]

    digest = f1_digest.session_digest(session, results, DRIVERS, stints, control)

    assert [row["code"] for row in digest["top"]] == ["ANT", "VER"]
    assert digest["race"] and digest["top"][0]["best"] is None
    assert digest["tyres"] == {"ANT": ["M", "H"], "VER": ["S"]}
    assert digest["control"] == {"SC": 1, "VSC": 1, "RED": 1}


def test_calendar_sessions_match_openf1s_by_start_and_open_half_an_hour_after_the_end():
    sessions = [_session(1, "Practice", START), _session(2, "Qualifying", START + timedelta(hours=4))]
    assert f1_digest.match_session(sessions, START + timedelta(minutes=10))["session_key"] == 1
    assert f1_digest.match_session(sessions, START + timedelta(hours=2)) is None
    assert not f1_digest.historical(sessions[0], START + timedelta(minutes=80))
    assert f1_digest.historical(sessions[0], START + timedelta(minutes=95))


class _Plugin(SportsDashboard):
    def __init__(self, tmp_path, answers):
        super().__init__({"id": "sports_dashboard"})
        self.tmp_path, self.answers, self.calls = tmp_path, answers, []

    def _f1_digest_cache_path(self):
        return self.tmp_path / "digests.json"

    def _f1_openf1_state_path(self):
        return self.tmp_path / "state.json"

    def _f1_openf1_get(self, settings, endpoint, params):
        self.calls.append(endpoint)
        return self.answers(endpoint, params)


def test_finished_sessions_are_fetched_once_between_sessions_and_kept(tmp_path):
    sessions = [_session(1, "Practice", START, name="Practice 1"), _session(2, "Race", START + timedelta(days=1))]
    rows = {"sessions": sessions, "session_result": [{"position": 1, "driver_number": 12, "duration": 76.4}],
            "drivers": DRIVERS}
    plugin = _Plugin(tmp_path, lambda endpoint, _params: rows[endpoint])
    selected = {"weekend_sessions": [{"label": "FP1", "start": START}, {"label": "RACE", "start": START + timedelta(days=1)}]}

    plugin._attach_f1_session_digests(selected, {}, LATER)
    assert plugin.calls == ["sessions", "session_result", "drivers"]
    assert selected["weekend_sessions"][0]["digest"]["top"][0] == {
        "position": 1, "code": "ANT", "team": "Mercedes", "best": 76.4, "laps": None}
    assert "digest" not in selected["weekend_sessions"][1]

    again = {"weekend_sessions": [{"label": "FP1", "start": START}]}
    plugin._attach_f1_session_digests(again, {}, LATER)
    assert plugin.calls == ["sessions", "session_result", "drivers"]
    assert again["weekend_sessions"][0]["digest"]["top"][0]["code"] == "ANT"


def test_while_a_session_runs_it_waits_and_serves_what_it_has(tmp_path):
    plugin = _Plugin(tmp_path, lambda _endpoint, _params: None)
    selected = {"weekend_sessions": [{"label": "FP1", "start": START}]}

    plugin._attach_f1_session_digests(selected, {}, LATER)
    plugin._attach_f1_session_digests(selected, {}, LATER)
    assert plugin.calls == ["sessions"]
    assert "digest" not in selected["weekend_sessions"][0]



class _Http:
    """OpenF1 as it answers: a session named in ``statuses`` (or a whole endpoint) with that status."""

    def __init__(self, sessions, statuses):
        self.sessions, self.statuses, self.asked = sessions, statuses, []

    def get(self, url, params=None, **_kwargs):
        endpoint = url.rsplit("/", 1)[-1]
        key = (params or {}).get("session_key")
        self.asked.append((endpoint, key))
        status = self.statuses.get((endpoint, key), 200)
        rows = {"sessions": self.sessions, "drivers": DRIVERS,
                "session_result": [{"position": 1, "driver_number": 12, "duration": 76.4}]}[endpoint]

        def raise_for_status():
            if status >= 400:
                raise requests.HTTPError(f"{status} Client Error")

        return SimpleNamespace(status_code=status, raise_for_status=raise_for_status,
                               json=lambda: rows if status == 200 else {"detail": "No results found."})


def _weekend(tmp_path, monkeypatch, statuses):
    kinds = ("Practice 1", "Practice 2", "Qualifying")
    http = _Http([_session(index, name, START + timedelta(hours=4 * index), name=name) for index, name in enumerate(kinds, 1)],
                 statuses)
    monkeypatch.setattr(f1, "get_http_session", lambda: http)
    plugin = SportsDashboard({"id": "sports_dashboard"})
    monkeypatch.setattr(plugin, "_f1_digest_cache_path", lambda: tmp_path / "digests.json")
    monkeypatch.setattr(plugin, "_f1_openf1_state_path", lambda: tmp_path / "state.json")

    def render(minutes, settings=None):
        selected = {"weekend_sessions": [{"label": name, "start": START + timedelta(hours=4 * index)}
                                         for index, name in enumerate(kinds, 1)]}
        plugin._attach_f1_session_digests(selected, settings or {}, START + timedelta(hours=15, minutes=minutes))
        return [session["label"] for session in selected["weekend_sessions"] if session.get("digest")]

    return http, render


def test_a_session_without_results_does_not_hold_back_the_others(tmp_path, monkeypatch):
    # OpenF1 answers an empty result with 404 (Las Vegas practice 1 of 2026 never got one).
    http, render = _weekend(tmp_path, monkeypatch, {("session_result", 1): 404})

    shown = [render(minutes) for minutes in (0, 5, 10, 15)]
    assert shown == [[], ["Practice 2"], ["Practice 2", "Qualifying"], ["Practice 2", "Qualifying"]]
    # Asked once, its drivers not at all, and the season's sessions once.
    assert http.asked == [("sessions", None), ("session_result", 1), ("session_result", 2), ("drivers", 2),
                          ("session_result", 3), ("drivers", 3)]
    # Results that come late are still taken, after a while.
    http.statuses.clear()
    assert render(65) == ["Practice 1", "Practice 2", "Qualifying"]


def test_a_summary_without_its_drivers_is_not_kept(tmp_path, monkeypatch):
    http, render = _weekend(tmp_path, monkeypatch, {("drivers", 1): 404})
    assert render(0) == [] and render(5) == ["Practice 2"]
    http.statuses.clear()
    render(65)
    assert render(70) == ["Practice 1", "Practice 2", "Qualifying"]


def test_an_openf1_failure_keeps_the_summaries_it_has(tmp_path, monkeypatch):
    http, render = _weekend(tmp_path, monkeypatch, {})
    assert render(0) == ["Practice 1"]
    http.statuses[("session_result", 2)] = 500
    assert render(5) == ["Practice 1"]
    assert render(10) == ["Practice 1", "Qualifying"]
    # The list of sessions is due again and cannot be had: the summaries stay up.
    http.statuses[("sessions", None)] = 500
    assert render(7 * 60) == ["Practice 1", "Qualifying"]
    # A theme-only redraw asks nothing.
    asked = len(http.asked)
    assert render(8 * 60, {"_theme_render_only": True}) == ["Practice 1", "Qualifying"]
    assert len(http.asked) == asked
