"""Per-feed diagnostics for the status panel. Never include route, station or response data."""

from __future__ import annotations

from .sources import parse_time


HEALTH_FILE = "source-health.json"
_REASONS = {"source_deadline", "source_timestamp_stale", "source_unchanged", "source_timestamp_missing",
            "source_timestamp_future", "source_regressed", "no_cache", "cache_expired"}


def _entry(name, source, now):
    fetched = parse_time(source.get("fetched_at") or source.get("last_fetched_at"))
    # BART's "time" is assigned locally and NOAA provides a prediction date, not a publication time.
    recorded = (parse_time(source["data"].get("source_updated_at") or source.get("last_source_updated_at"))
                if name == "roads" else None)
    retry = parse_time(source.get("next_retry_at"))
    reason = source.get("error") or ""
    if reason and reason not in _REASONS:
        reason = "invalid_data" if reason == "ValueError" else "refresh_failed"
    if not reason and source["state"] in {"stale_cache", "unavailable"}:
        reason = "cache_expired" if fetched else "no_cache"

    def age(stamp):
        return max(0, int((now - stamp).total_seconds())) if stamp else None

    return {"state": source["state"], "reason": reason,
            "fetched_at": fetched.isoformat() if fetched else None,
            "source_updated_at": recorded.isoformat() if recorded else None,
            "age_seconds": age(recorded or fetched), "fetch_age_seconds": age(fetched),
            "next_retry_at": retry.isoformat() if retry and retry > now else None}


def report(instance, now, *, roads, tides, bart):
    return {"schema": 1, "checked_at": now.isoformat(),
            "instance_uuid": instance.instance_uuid if instance else None,
            "structural_generation": getattr(instance, "structural_generation", None),
            "settings_revision": getattr(instance, "settings_revision", None),
            "sources": {name: _entry(name, source, now) for name, source in
                        (("roads", roads), ("tides", tides), ("bart", bart))}}
