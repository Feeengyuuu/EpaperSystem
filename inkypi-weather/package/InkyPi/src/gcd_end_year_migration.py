"""Let saved comic cover pages follow the current year instead of stopping at 2026, once.

The settings form used to store the current year as the newest one, so a page saved in 2026 would
never look at a 2027 comic. A saved 2026 becomes "auto"; any other year was the owner's choice.
"""
from collections.abc import Mapping
import logging

from config_store import ConfigConflictError

logger = logging.getLogger(__name__)
MIGRATION_ID = "gcd_comic_covers_end_year_auto_v1"
PINNED_YEAR = "2026"


def _thaw(value):
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_thaw(item) for item in value]
    return value


def apply_gcd_end_year_migration(config):
    markers = config.get_config("runtime_migrations", default={})
    if isinstance(markers, Mapping) and markers.get(MIGRATION_ID) is True:
        return
    version, authoritative, playlist, manager = config.capture_detached_playlist_transaction()
    markers = authoritative.get("runtime_migrations", {})
    if not isinstance(markers, Mapping):
        raise ValueError("Comic covers end year migration state is malformed")
    if markers.get(MIGRATION_ID) is True:
        return
    pages = [item for item in manager.snapshot_all_instances() if item.plugin_id == "gcd_comic_covers"]
    if not pages:
        return
    migrated = 0
    for before in pages:
        if str(before.settings.get("endYear", "")).strip() != PINNED_YEAR:
            continue
        mutation = manager.update_plugin_instance_atomic(
            before.instance_uuid,
            settings={**_thaw(before.settings), "endYear": "auto"},
            expected_generation=before.structural_generation,
            expected_settings_revision=before.settings_revision,
        )
        if mutation is None or mutation.new_snapshot is None:
            raise ConfigConflictError(before.settings_revision, before.settings_revision)
        migrated += 1
    # Marked even when nothing was pinned: a 2026 saved after this is a year the owner typed.
    config.commit_detached_playlist_transaction(
        expected_config_version=version,
        expected_config_data=authoritative,
        expected_playlist_config=playlist,
        playlist_manager=manager,
        config_updates={"runtime_migrations": {**_thaw(markers), MIGRATION_ID: True}},
    )
    if migrated:
        logger.info("Comic covers now follow the current year. | instances: %s", migrated)
