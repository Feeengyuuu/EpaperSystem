"""The football region's journal lines: one for each step it has finished."""

import logging
import re
from datetime import datetime, timezone

from PIL import Image

import plugins.sports_dashboard.arena as arena
from plugins.sports_dashboard.region_steps import step_finished
from plugins.sports_dashboard.sports_dashboard import SportsDashboard

NOW = datetime(2026, 12, 19, 14, 0, tzinfo=timezone.utc)
STEP = re.compile(r"Sports football region step finished\. \| step: (\S+) \| elapsed_ms: \d+ \| peak_rss_mb: \S+")


def _plugin(monkeypatch):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    monkeypatch.setattr(arena, "try_panel", lambda *_args: None)
    monkeypatch.setattr(plugin, "_worldcup_schedule_summary", lambda *_args: None)
    monkeypatch.setattr(plugin, "_load_csl_route_summary", lambda *_args: {})
    monkeypatch.setattr(plugin, "_select_football_panel_kind", lambda *_args: "club")
    monkeypatch.setattr(plugin, "_render_club_football_slot",
                        lambda *_args: (Image.new("RGB", (555, 210)), None, "CLUB CACHE"))
    monkeypatch.setattr(plugin, "_club_football_enabled_leagues", lambda _settings: ("PL", "MLS"))
    monkeypatch.setattr(plugin, "_football_data_key", lambda *_args: "key")
    monkeypatch.setattr(plugin, "_load_club_espn_league_payload", lambda *_args: ({}, "ESPN CACHE", None))
    monkeypatch.setattr(plugin, "_load_club_football_data_league_payload",
                        lambda *_args: ({}, "FOOTBALL LIVE", None))
    monkeypatch.setattr(plugin, "_load_club_standings_league_payload", lambda *_args: ({}, "STANDINGS CACHE", None))
    return plugin


def test_the_football_region_names_each_finished_step_and_where_each_league_came_from(monkeypatch, caplog):
    plugin = _plugin(monkeypatch)

    with caplog.at_level(logging.INFO):
        plugin._render_selected_football_panel({"footballPanelMode": "auto"}, None, (555, 210), timezone.utc, 3, NOW)

    assert STEP.findall(caplog.text) == [
        "worldcup", "arena:none", "csl", "club:PL/ESPN-CACHE/FOOTBALL-LIVE", "club:MLS/ESPN-CACHE/none",
        "chosen:club", "drawn:club"]


def test_an_arena_panel_ends_the_football_steps(monkeypatch, caplog):
    plugin = _plugin(monkeypatch)
    drawn = (Image.new("RGB", (555, 210)), None, "TENCENT CBA LIVE", None)
    monkeypatch.setattr(arena, "try_panel", lambda *_args: drawn)

    with caplog.at_level(logging.INFO):
        result = plugin._render_selected_football_panel(
            {"footballPanelMode": "auto"}, None, (555, 210), timezone.utc, 3, NOW)

    assert result is drawn
    assert STEP.findall(caplog.text) == ["worldcup", "arena:drawn"]


def test_club_loads_outside_the_region_write_no_step(caplog):
    with caplog.at_level(logging.INFO):
        step_finished("club:PL")
    assert not caplog.records
