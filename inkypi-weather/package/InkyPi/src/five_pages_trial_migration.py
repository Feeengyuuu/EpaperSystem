"""Promote the five owner-reviewed device instances, retaining their caches and identities.

The one-off trial release created the inactive list. This release only accepts
that exact reviewed batch. It cannot stage new instances on any other install.
"""
from collections.abc import Mapping
import hashlib
import json

from aggregate_pages_migration import PLAYLIST, _is_owner_device, _thaw

TRIAL_ID = "five_pages_trial_v1"
MIGRATION_ID = "five_pages_approved_v1"
TRIAL = "FivePageReview"
PLAYLIST_FINGERPRINT = "c119d9189aca6527"
REVIEWED_FINGERPRINT = "c5e0d4429c5f5bed00391e235d2d2f55ebf3bb5192a5266ea6f96d0389fc0252"
PAGES = ("daily_trading_card", "game_updates", "fremont_weekend", "tech_deals", "city_archives")


def _reviewed_identity(playlist):
    # Only the last-refresh timestamp is allowed to advance after inspection.
    items = [p.to_dict() for p in playlist.plugins]
    for item in items:
        item.pop("latest_refresh_time", None)
    payload = json.dumps(items, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _pending(markers):
    return isinstance(markers, Mapping) and markers.get(TRIAL_ID) is True and not markers.get(MIGRATION_ID)


def apply_five_pages_approval(config):
    if not _pending(config.get_config("runtime_migrations", default={})):
        return
    version, data, previous, manager = config.capture_detached_playlist_transaction()
    markers = data.get("runtime_migrations", {})
    if not _pending(markers) or not _is_owner_device(manager.snapshot_all_instances()):
        return
    target = manager.get_playlist(PLAYLIST)
    trial = manager.get_playlist(TRIAL)
    if target is None or trial is None or trial.start_time != "00:00" or trial.end_time != "00:00":
        return
    identity = "|".join(str(p.instance_uuid) for p in target.plugins)
    if hashlib.sha256(identity.encode()).hexdigest()[:16] != PLAYLIST_FINGERPRINT:
        return
    if tuple(p.plugin_id for p in trial.plugins) != PAGES or _reviewed_identity(trial) != REVIEWED_FINGERPRINT:
        return
    if any(p.plugin_id in PAGES for p in target.plugins):
        return
    # Move the reviewed objects in the detached transaction. The existing
    # scheduler reconciles the new members without resetting its current bag.
    target.plugins.extend(trial.plugins)
    manager.delete_playlist(TRIAL)
    config.commit_detached_playlist_transaction(
        expected_config_version=version, expected_config_data=data,
        expected_playlist_config=previous, playlist_manager=manager,
        config_updates={"runtime_migrations": {**_thaw(markers), MIGRATION_ID: True}},
    )
