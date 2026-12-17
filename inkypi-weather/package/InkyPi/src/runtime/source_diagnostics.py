"""Process-local, bounded observations. Never retain payloads, URLs or exception messages."""
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from threading import Lock


_GROUPS = frozenset("""
    markets fx crypto news macro fear_greed sec_ciks filings earnings trending earnings_day
    news-dw news-nyt news-sspai music douban gas space debt poem world wordle
    recent species groups stats birds taxon papers repos figure models designs
    snow forecast snotel snowfall details steam_presence
""".split())
_LOCK = Lock()
_LATEST = OrderedDict()


def _key(item):
    return (getattr(item, "instance_uuid", None), getattr(item, "structural_generation", None),
            getattr(item, "settings_revision", None))


def _record(item, **updates):
    key = _key(item)
    if not key[0]:
        return
    with _LOCK:
        values = _LATEST.pop(key, {})
        if "feeds" in updates and values.get("batch") == updates.get("batch"):
            updates["feeds"] = {**values.get("feeds", {}), **updates["feeds"]}
        values.update(updates)
        _LATEST[key] = values
        if len(_LATEST) > 256:
            _LATEST.popitem(last=False)


def record_groups(item, groups, checked_at):
    """Only report fixed names. The oldest fetch is not an upstream observation."""
    feeds = {}
    for name, group in groups.items():
        if name not in _GROUPS:
            continue
        state = next((state for state in ("unavailable", "stale_cache", "live", "fresh_cache")
                      if group.get(state)), None)
        if state:
            age = group.get("oldest_s")
            fetched = (checked_at - timedelta(seconds=age)
                       if type(age) is int and 0 <= age <= 366 * 86400 else None)
            total = sum(group.get(key, 0) for key in ("unavailable", "stale_cache", "live", "fresh_cache"))
            failed = group.get("unavailable", 0) + group.get("stale_cache", 0)
            feeds[name] = {"state": state, "checked_at": checked_at.isoformat(), "total": total, "failed": failed,
                           "fetched_at": fetched.isoformat() if fetched else None}
    if feeds:
        _record(item, batch=checked_at, feeds=feeds)


def record_panel(item, commit):
    if getattr(commit, "hardware_written", None) is True:
        _record(item, last_hardware_write_at=getattr(commit, "committed_at", None))


def record_presence(item, sampled_at, state="live"):
    try:
        fetched = datetime.fromtimestamp(sampled_at, timezone.utc).isoformat()
    except (ValueError, TypeError, OSError, OverflowError):
        fetched = None
    _record(item, feeds={"steam_presence": {"state": state, "checked_at": datetime.now(timezone.utc).isoformat(),
                                           "fetched_at": fetched}})


def recent_measurements(item):
    # Records and their nested values are replaced, never mutated after publication.
    with _LOCK:
        return dict(_LATEST.get(_key(item), {}))
