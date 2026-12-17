from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

from runtime.runtime_status import RuntimeStatusObserver
from tests.test_refresh_progress import instance

NOW = datetime(2026, 12, 17, 18, tzinfo=timezone.utc)


def test_bay_sources_match_instance_and_revisions_and_do_not_echo_provider_fields(tmp_path):
    item = replace(instance(), plugin_id="bay_commute")
    folder = tmp_path / "plugins/bay_commute/cache"
    folder.mkdir(parents=True)
    report = {
        "schema": 1, "instance_uuid": item.instance_uuid,
        "structural_generation": item.structural_generation, "settings_revision": item.settings_revision,
        "checked_at": NOW.isoformat(), "sources": {
            "roads": {"source_updated_at": (NOW - timedelta(hours=21)).isoformat(),
                      "state": "stale_cache", "fetched_at": NOW.isoformat(), "age_seconds": 0,
                      "reason": "source_unchanged", "location": "sensitive"},
            "bart": {"state": "live", "reason": "sensitive", "fetched_at": NOW.isoformat()},
            "sensitive": {"state": "live"},
        },
    }
    (folder / "source-health.json").write_text(json.dumps(report))
    ob = RuntimeStatusObserver(cache_dir=tmp_path)
    ob.observe([item], {}, {}, now=NOW + timedelta(seconds=60))
    row = ob.snapshot()["instances"][0]
    assert "sensitive" not in json.dumps(row)
    roads = row["feeds"]["roads"]
    assert roads["age_seconds"] == 21 * 3600 + 60 and roads["reason"] == "source_unchanged"
    assert roads["fetched_at"] == NOW.isoformat()
    assert row["feeds"]["bart"]["age_seconds"] is None
    assert row["issue"] is None
    ob.observe([replace(item, settings_revision=item.settings_revision + 1)], {}, {}, now=NOW)
    assert not ob.snapshot()["instances"][0]["feeds"]


def test_group_health_and_writes_are_separate_from_data_failures():
    from runtime.source_diagnostics import record_groups, record_panel

    item = replace(instance(), plugin_id="daily_digest", instance_uuid="unique-1")
    ob = RuntimeStatusObserver()
    record_groups(item, {"news-nyt": {"stale_cache": 1, "oldest_s": 64, "token": "sensitive"},
                         "sensitive": {"live": 2}}, NOW)
    record_groups(item, {"music": {"live": 1, "unavailable": 1}}, NOW)
    record_panel(item, SimpleNamespace(hardware_written=True, committed_at=NOW.isoformat()))
    record_panel(item, SimpleNamespace(hardware_written=False, committed_at=(NOW + timedelta(seconds=5)).isoformat()))
    ob.observe([item], {}, {}, now=NOW + timedelta(minutes=1))
    row = ob.snapshot()["instances"][0]
    assert row["last_hardware_write_at"] == NOW.isoformat() and row["issue"] is None
    assert row["feeds"]["news-nyt"]["state"] == "stale_cache"
    assert row["feeds"]["music"]["total"] == 2 and row["feeds"]["music"]["failed"] == 1
    assert row["feeds"]["news-nyt"]["fetch_age_seconds"] == 124
    assert "sensitive" not in json.dumps(row)
    ob.observe([replace(item, structural_generation=99)], {}, {}, now=NOW)
    row = ob.snapshot()["instances"][0]
    assert not row["feeds"] and not row["last_hardware_write_at"]


def test_vehicle_footer_uses_actual_capture_and_preserves_no_wake():
    from plugins.vehicle_status.vehicle_status import _snapshot_label
    row = {"captured_at": NOW.isoformat(), "age_seconds": 4210, "freshness": "stale_cache"}
    zh = _snapshot_label(row, "zh-CN")
    assert "观测" in zh and "12/17" in zh and "1小时10分" in zh and "过期缓存" in zh
    assert _snapshot_label(row, "en").isascii()
    assert "10:00" in _snapshot_label(row, "zh-CN", timezone(timedelta(hours=-8)))
    row.update(captured_at=None, age_seconds=None)
    assert "未知" in _snapshot_label(row, "zh-CN")


def test_source_failure_does_not_relabel_a_previous_success_as_live():
    from runtime.source_diagnostics import record_presence
    item = replace(instance(), plugin_id="steam_profile_dashboard", instance_uuid="presence-2")
    ob = RuntimeStatusObserver()
    timestamp = NOW.timestamp() - 900
    record_presence(item, timestamp)
    record_presence(item, timestamp, "stale_cache")
    ob.observe([item], {}, {}, now=NOW)
    feed = ob.snapshot()["instances"][0]["feeds"]["steam_presence"]
    assert feed["state"] == "stale_cache" and feed["fetch_age_seconds"] == 900
