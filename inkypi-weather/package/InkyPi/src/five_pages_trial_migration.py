"""Stage the owner's five pages outside automatic rotation for hardware review."""
from collections.abc import Mapping
import hashlib

from aggregate_pages_migration import PLAYLIST, _is_owner_device, _thaw

MIGRATION_ID = "five_pages_trial_v1"
TRIAL = "FivePageReview"
# Ordered instance IDs on the owner's existing playlist at preflight.
PLAYLIST_FINGERPRINT = "c119d9189aca6527"
PAGES = (
    ("daily_trading_card", "每日收藏卡", 86400, {"collection": "featured"}),
    ("game_updates", "游戏更新快报", 7200, {}),
    ("fremont_weekend", "Fremont 周末手册", 21600, {}),
    ("tech_deals", "北美数码好价", 1800, {}),
    ("city_archives", "城市旧影", 86400, {"collection": "featured"}),
)


def _target_playlist(manager):
    playlist = manager.get_playlist(PLAYLIST)
    if playlist is None or not _is_owner_device(manager.snapshot_all_instances()):
        return None
    identity = "|".join(str(p.instance_uuid) for p in playlist.plugins)
    return playlist if hashlib.sha256(identity.encode()).hexdigest()[:16] == PLAYLIST_FINGERPRINT else None


def apply_five_pages_trial_migration(config):
    markers = config.get_config("runtime_migrations", default={})
    if not isinstance(markers, Mapping) or markers.get(MIGRATION_ID):
        return
    version, data, previous, manager = config.capture_detached_playlist_transaction()
    markers = data.get("runtime_migrations", {})
    if not isinstance(markers, Mapping) or markers.get(MIGRATION_ID) or _target_playlist(manager) is None:
        return
    existing = {item.plugin_id for item in manager.snapshot_all_instances()}
    if any(pid in existing for pid, *_ in PAGES):
        return
    # Playlist.is_active uses a half-open time range. This playlist can only
    # be addressed explicitly by the normal refresh/display commands.
    if not manager.add_playlist(TRIAL, "00:00", "00:00"):
        return
    for pid, name, seconds, settings in PAGES:
        item = {"plugin_id": pid, "name": name, "refresh": {"interval": seconds},
                "plugin_settings": {**settings, "refreshOnDisplay": False}}
        if manager.add_plugin_to_playlist_snapshot(TRIAL, item) is None:
            raise ValueError(f"Unable to stage {pid} for display")
    config.commit_detached_playlist_transaction(
        expected_config_version=version, expected_config_data=data,
        expected_playlist_config=previous, playlist_manager=manager,
        config_updates={"runtime_migrations": {**_thaw(markers), MIGRATION_ID: True}},
    )
