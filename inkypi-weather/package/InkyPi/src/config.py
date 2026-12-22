import hashlib
import os
import json
import logging
import threading
import time
from collections.abc import Mapping
from pathlib import Path

from dotenv import load_dotenv
from config_store import (
    ConfigCommitUncertainError,
    ConfigConflictError,
    ConfigStore,
    ConfigStoreError,
    ConfigStoreFencedError,
)
from model import PlaylistManager, RefreshInfo
from plugins.plugin_manifest import CapabilityCache, PluginManifest
from secret_schema import SecretSchema

logger = logging.getLogger(__name__)

_MODEL_CONFIG_FIELDS = ("playlist_config", "refresh_info")
_MISSING_CONFIG_VALUE = object()
_UNSET_MODEL_BASELINE = object()
_SECRET_SCHEMA = SecretSchema.load()
_RUNTIME_MIGRATIONS_KEY = "runtime_migrations"
_SPORTS_LIVE_REFRESH_MIGRATION = "sports_live_refresh_all_disabled_v1"
# Keep the persisted migration id stable; the setting now controls background
# live-cache freshness, not a display follow-up.
_SPORTS_BACKGROUND_LIVE_REFRESH_MIGRATION = "sports_live_redisplay_default_v1"
_NEWSPAPER_HOURLY_REFILL_MIGRATION = "newspaper_hourly_refill_v1"
_DAILY_ART_GALLERY_DECOR_MIGRATION = "daily_art_gallery_decor_v1"
_VEHICLE_STATUS_THREE_HOUR_REFRESH_MIGRATION = (
    "vehicle_status_three_hour_refresh_v1"
)
_MAGAZINE_HISTORICAL_LIBRARY_MIGRATION = "magazine_historical_library_v1"
_RUNTIME_BALANCE_CADENCE_MIGRATION = "runtime_balance_cadence_v1"
_RUNTIME_BALANCE_SOFT_THRESHOLD_MIGRATION = "runtime_balance_soft_threshold_v1"
_RUNTIME_BALANCE_DEFAULT_SOFT_THRESHOLD_MIGRATION = "runtime_balance_soft_threshold_v2"
_LIVERADAR_DOUYU_CAKE_MIGRATION = "liveradar_douyu_4067868_v1"
_LIVERADAR_DOUYU_CAKE_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_DOUYU_CAKE_STRUCTURAL_GENERATION = 1
_LIVERADAR_DOUYU_CAKE_SETTINGS_REVISION = 2
_LIVERADAR_DOUYU_CAKE_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_DOUYU_CAKE_ROOM = {
    "platform": "douyu",
    "id": "4067868",
    "isFav": False,
}
# Mr.Quin's Kick channel joins the same saved instance as a favourite; the
# Douyu migration above leaves that instance at settings revision 3.
_LIVERADAR_KICK_QUIN_MIGRATION = "liveradar_kick_quin3614_v1"
_LIVERADAR_KICK_QUIN_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_KICK_QUIN_STRUCTURAL_GENERATION = 1
_LIVERADAR_KICK_QUIN_SETTINGS_REVISION = 3
_LIVERADAR_KICK_QUIN_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_KICK_QUIN_ROOM = {
    "platform": "kick",
    "id": "quin3614",
    "isFav": True,
}
# The requested Twitch channel zackrawrr follows on that instance, which the
# Kick migration leaves at settings revision 4.
_LIVERADAR_TWITCH_ZACK_MIGRATION = "liveradar_twitch_zackrawrr_v1"
_LIVERADAR_TWITCH_ZACK_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_TWITCH_ZACK_STRUCTURAL_GENERATION = 1
_LIVERADAR_TWITCH_ZACK_SETTINGS_REVISION = 4
_LIVERADAR_TWITCH_ZACK_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_TWITCH_ZACK_ROOM = {
    "platform": "twitch",
    "id": "zackrawrr",
    "isFav": False,
}
# The requested Bilibili room 545039 (机核GCORES) follows on that instance, which
# the Twitch migration leaves at settings revision 5.
_LIVERADAR_BILIBILI_GCORES_MIGRATION = "liveradar_bilibili_545039_v1"
_LIVERADAR_BILIBILI_GCORES_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_BILIBILI_GCORES_STRUCTURAL_GENERATION = 1
_LIVERADAR_BILIBILI_GCORES_SETTINGS_REVISION = 5
_LIVERADAR_BILIBILI_GCORES_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_BILIBILI_GCORES_ROOM = {
    "platform": "bilibili",
    "id": "545039",
    "isFav": False,
}
# Then the requested Douyin room 80596524973, which that migration leaves at
# settings revision 6.
_LIVERADAR_DOUYIN_ROOM_MIGRATION = "liveradar_douyin_80596524973_v1"
_LIVERADAR_DOUYIN_ROOM_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_DOUYIN_ROOM_STRUCTURAL_GENERATION = 1
_LIVERADAR_DOUYIN_ROOM_SETTINGS_REVISION = 6
_LIVERADAR_DOUYIN_ROOM_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_DOUYIN_ROOM = {
    "platform": "douyin",
    "id": "80596524973",
    "isFav": False,
}
# Then the requested Bilibili room 22230707 (峰哥亡命天涯), which the Douyin
# migration leaves at settings revision 7.
_LIVERADAR_BILIBILI_FENGGE_MIGRATION = "liveradar_bilibili_22230707_v1"
_LIVERADAR_BILIBILI_FENGGE_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_BILIBILI_FENGGE_STRUCTURAL_GENERATION = 1
_LIVERADAR_BILIBILI_FENGGE_SETTINGS_REVISION = 7
_LIVERADAR_BILIBILI_FENGGE_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_BILIBILI_FENGGE_ROOM = {
    "platform": "bilibili",
    "id": "22230707",
    "isFav": False,
}
# Then the requested YouTube channels, LiveRadar's first: IShowSpeed, which the
# Fengge migration leaves at settings revision 8 (unchanged on the device since,
# its instance hash the same in every deploy round), then Kai Cenat at 9.
_LIVERADAR_YOUTUBE_SPEED_MIGRATION = "liveradar_youtube_ishowspeed_v1"
_LIVERADAR_YOUTUBE_SPEED_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_YOUTUBE_SPEED_STRUCTURAL_GENERATION = 1
_LIVERADAR_YOUTUBE_SPEED_SETTINGS_REVISION = 8
_LIVERADAR_YOUTUBE_SPEED_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_YOUTUBE_SPEED_ROOM = {
    "platform": "youtube",
    "id": "UCWsDFcIhY2DBi3GB5uykGXA",
    "isFav": False,
}
_LIVERADAR_YOUTUBE_KAI_MIGRATION = "liveradar_youtube_kaicenat_v1"
_LIVERADAR_YOUTUBE_KAI_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_YOUTUBE_KAI_STRUCTURAL_GENERATION = 1
_LIVERADAR_YOUTUBE_KAI_SETTINGS_REVISION = 9
_LIVERADAR_YOUTUBE_KAI_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_YOUTUBE_KAI_ROOM = {
    "platform": "youtube",
    "id": "UCoEmptob-eEGKk18c2VplJg",
    "isFav": False,
}
# Then Mr.Quin's Douyin room (摸鱼奎恩, live.douyin.com/200525029536) as a
# favourite, which the Kai Cenat migration leaves at settings revision 10
# (the instance hash unchanged in every deploy round since).
_LIVERADAR_DOUYIN_QUIN_MIGRATION = "liveradar_douyin_200525029536_v1"
_LIVERADAR_DOUYIN_QUIN_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_DOUYIN_QUIN_STRUCTURAL_GENERATION = 1
_LIVERADAR_DOUYIN_QUIN_SETTINGS_REVISION = 10
_LIVERADAR_DOUYIN_QUIN_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_DOUYIN_QUIN_ROOM = {
    "platform": "douyin",
    "id": "200525029536",
    "isFav": True,
}
# Then 玩机器CSGO's Douyin room (live.douyin.com/csgo6657; the room API takes that name
# as its web_rid), which Quin's migration leaves at settings revision 11 (the
# instance hash unchanged in every deploy round since).
_LIVERADAR_DOUYIN_MACHINE_MIGRATION = "liveradar_douyin_csgo6657_v1"
_LIVERADAR_DOUYIN_MACHINE_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_DOUYIN_MACHINE_STRUCTURAL_GENERATION = 1
_LIVERADAR_DOUYIN_MACHINE_SETTINGS_REVISION = 11
_LIVERADAR_DOUYIN_MACHINE_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_DOUYIN_MACHINE_ROOM = {
    "platform": "douyin",
    "id": "csgo6657",
    "isFav": False,
}
# Then 阳光男孩Aq's Douyu room leaves the list at the owner's request. The machine
# migration leaves the instance at settings revision 12 (read from the device on 11-11).
_LIVERADAR_DROP_DOUYU_AQ_MIGRATION = "liveradar_remove_douyu_7718843_v1"
_LIVERADAR_DROP_DOUYU_AQ_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_DROP_DOUYU_AQ_STRUCTURAL_GENERATION = 1
_LIVERADAR_DROP_DOUYU_AQ_SETTINGS_REVISION = 12
_LIVERADAR_DROP_DOUYU_AQ_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_DROP_DOUYU_AQ_ROOM = {
    "platform": "douyu",
    "id": "7718843",
    "isFav": False,
}
# The four requested BLG favourites follow the Aq removal. The owned instance was
# verified at revision 13 with all four rooms absent on 2026-11-16.
_LIVERADAR_BILIBILI_BLG_UUID_SHA256_PREFIX = "14c36f0ef259f0b5"
_LIVERADAR_BILIBILI_BLG_STRUCTURAL_GENERATION = 1
_LIVERADAR_BILIBILI_BLG_SETTINGS_REVISION = 13
_LIVERADAR_BILIBILI_BLG_REFRESH_INTERVAL_SECONDS = 5 * 60
_LIVERADAR_BILIBILI_BLG_ROOMS = (
    ("liveradar_bilibili_31934797_v1", "31934797"),  # BLGKnight
    ("liveradar_bilibili_26808227_v1", "26808227"),  # BLGON
    ("liveradar_bilibili_13914640_v1", "13914640"),  # BLGBin
    ("liveradar_bilibili_26808302_v1", "26808302"),  # BLGXun
)
_NEWSPAPER_REFILL_INTERVAL_SECONDS = 60 * 60
_VEHICLE_STATUS_LEGACY_REFRESH_INTERVAL_SECONDS = 60 * 60
_VEHICLE_STATUS_REFRESH_INTERVAL_SECONDS = 3 * 60 * 60
_MAGAZINE_LEGACY_REFRESH_INTERVAL_SECONDS = 5 * 60
_MAGAZINE_DATA_REFRESH_INTERVAL_SECONDS = 60 * 60
_MAGAZINE_HISTORICAL_DEFAULTS = {
    "contentMode": "comprehensive",
    "selectionHoldHours": "3",
    "historicalPercent": "80",
    "categories": (
        "art_design,sports,news_politics,fashion_culture,science_nature,"
        "entertainment_music,adult,general_history"
    ),
    "includeAdult": "true",
    "historyStartYear": "",
    "overlayMode": "none",
    "catalogRefreshHours": "24",
    "latestRefreshHours": "6",
}
_RUNTIME_BALANCE_LEGACY_INTERVAL_SECONDS = 5 * 60
_RUNTIME_BALANCE_SOFT_THRESHOLD_KEY = "background_cache_refresh_min_available_mb"
_RUNTIME_BALANCE_LEGACY_SOFT_THRESHOLD_MB = 200
_RUNTIME_BALANCE_SOFT_THRESHOLD_MB = 175
# What the scheduler uses when nothing is saved (DEFAULT_BACKGROUND_CACHE_REFRESH_MIN_AVAILABLE_MB).
_RUNTIME_BALANCE_DEFAULT_SOFT_THRESHOLD_MB = 150
_RUNTIME_BALANCE_CADENCE_TARGETS = (
    (
        "d45cd9dc716240bea25e3eb77aef406d",
        "weather",
        "AwesomeWeather",
        1,
        1,
        15 * 60,
    ),
    (
        "c77bdce845dc451aad3e5439a1fdc21b",
        "steam_profile_dashboard",
        "SteamDaily",
        1,
        1,
        15 * 60,
    ),
    (
        "8e80501ddeaf423f8813edfa24c2fcd2",
        "daily_word_poem",
        "DailyWord",
        1,
        2,
        60 * 60,
    ),
    (
        "8e0046a5330149d9903ef4a456df827e",
        "gcd_comic_covers",
        "ComicCovers",
        1,
        1,
        60 * 60,
    ),
    (
        "462bd9102b004ca1b71ed63c959909af",
        "daily_art",
        "DailyArt",
        1,
        2,
        60 * 60,
    ),
)
_SPORTS_LIVE_REFRESH_KEYS = (
    "worldCupLiveRefreshEnabled",
    "nbaLiveRefreshEnabled",
    "offseasonHubLiveRefreshEnabled",
    "lplLiveRefreshEnabled",
    "valveEsportsLiveRefreshEnabled",
    "f1LiveRefreshEnabled",
)


def _nasapics_expectation_path():
    return (
        Path(__file__).resolve().parent.parent
        / "install"
        / ".nasapics-space-weather-v1.expectation.json"
    )


class ConfigLoadError(ConfigStoreError):
    """The facade cannot expose a trustworthy initial device configuration."""


def _detach_json(value):
    """Return legacy mutable JSON containers from a frozen store value."""

    if isinstance(value, Mapping):
        return {key: _detach_json(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_detach_json(item) for item in value]
    return value


def _config_content(value):
    """Detach a config document without the envelope fields the store assigns."""

    return {
        key: item
        for key, item in _detach_json(value).items()
        if key not in {"schema_version", "config_revision"}
    }


class Config:
    CONFIG_COMMIT_ATTEMPTS = 4
    # One immediate reload clears a momentary card error; the second waits briefly.
    CONFIG_FENCE_RELOAD_DELAYS = (0.0, 0.25)
    # Startup migrations fail the start on an uncertain commit; only a running service,
    # which nothing else would unlock, reconciles by itself.
    _fence_recovery_enabled = False

    # Base path for the project directory
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

    # File paths relative to the script's directory
    config_file = os.path.join(BASE_DIR, "config", "device.json")

    # File path for storing the current image being displayed
    current_image_file = os.path.join(BASE_DIR, "static", "images", "current_image.png")
    display_revision_file = os.path.join(BASE_DIR, "static", "display", "display_revision")

    # Directory path for storing plugin instance images
    plugin_image_dir = os.path.join(BASE_DIR, "static", "images", "plugins")

    def __init__(self, runtime_paths=None):
        self.runtime_paths = runtime_paths
        if runtime_paths is not None:
            self.config_file = runtime_paths.config_file
            self.current_image_file = runtime_paths.current_image_file
            self.display_revision_file = runtime_paths.display_revision_file
            self.plugin_image_dir = runtime_paths.plugin_image_dir
            self.data_dir = runtime_paths.data_dir
            self.cache_dir = runtime_paths.cache_dir
            self.env_file = runtime_paths.env_file
            self.display_dir = runtime_paths.display_dir
            self.flask_secret_file = runtime_paths.flask_secret_file
        self._write_lock = threading.RLock()
        self._env_file_mtimes = None
        self._config_store = ConfigStore(self.config_file)
        initial_state = self._config_store.load()
        self._require_readable_state(initial_state)
        initial_migrations = (
            {}
            if initial_state.snapshot is None
            else initial_state.snapshot.data.get(_RUNTIME_MIGRATIONS_KEY, {})
        )
        cadence_marker_preexisting = (
            isinstance(initial_migrations, Mapping)
            and initial_migrations.get(_RUNTIME_BALANCE_CADENCE_MIGRATION) is True
        )
        soft_threshold_canary_preexisting = (
            isinstance(initial_migrations, Mapping)
            and initial_migrations.get(_RUNTIME_BALANCE_SOFT_THRESHOLD_MIGRATION) is True
        )
        self.plugins_list = self.read_plugins_list()
        self.playlist_manager = self.load_playlist_manager()
        self.refresh_info = self.load_refresh_info()
        # First, so the migrations below settle a fresh install's starter pages on its first start.
        self._add_starter_rotation()
        self._apply_release_bound_nasapics_migration()
        self._migrate_liveradar_douyu_cake_room()
        self._migrate_liveradar_kick_quin_room()
        self._migrate_liveradar_twitch_zack_room()
        self._migrate_liveradar_bilibili_gcores_room()
        self._migrate_liveradar_douyin_room()
        self._migrate_liveradar_bilibili_fengge_room()
        self._migrate_liveradar_youtube_speed_room()
        self._migrate_liveradar_youtube_kai_room()
        self._migrate_liveradar_douyin_quin_room()
        self._migrate_liveradar_douyin_machine_room()
        self._migrate_liveradar_drop_douyu_aq_room()
        self._migrate_liveradar_bilibili_blg_rooms()
        self._migrate_runtime_balance_cadences()
        self._migrate_runtime_balance_soft_threshold(
            cadence_marker_preexisting=cadence_marker_preexisting,
        )
        self._migrate_runtime_balance_soft_threshold_to_default(
            canary_marker_preexisting=soft_threshold_canary_preexisting,
        )
        self._repair_legacy_sports_live_refresh_settings()
        self._migrate_missing_sports_background_live_refresh_setting()
        self._migrate_rotating_newspapers_to_hourly_refill()
        self._migrate_legacy_daily_art_gallery_decor()
        self._migrate_legacy_vehicle_status_refresh_interval()
        self._migrate_magazine_covers_historical_library()
        self._migrate_saved_apple_calendar_follow()
        self._migrate_newspaper_chinese_editions()
        self._migrate_aggregate_pages_playlist()
        self._retire_ai_ecosystem_page()
        self._merge_box_office_pages()
        self._add_pop_and_traffic_pages()
        self._add_planet_now_page()
        self._add_sky_radar_page()
        self._add_hot_and_odds_pages()
        self._add_ai_papers_page()
        self._add_daily_digest_page()
        self._add_print_inspiration_page()
        self._add_outside_now_page()
        self._add_composite_pages()
        self._retire_composite_pages()
        self._approve_five_page_trial()
        self._follow_the_current_year_on_comic_covers()
        self._fence_recovery_enabled = True

    def _follow_the_current_year_on_comic_covers(self):
        from gcd_end_year_migration import apply_gcd_end_year_migration

        apply_gcd_end_year_migration(self)

    def _approve_five_page_trial(self):
        from five_pages_trial_migration import apply_five_pages_approval

        apply_five_pages_approval(self)

    def _migrate_aggregate_pages_playlist(self):
        from aggregate_pages_migration import apply_aggregate_pages_playlist_migration

        apply_aggregate_pages_playlist_migration(self)

    def _retire_ai_ecosystem_page(self):
        from ai_ecosystem_retirement_migration import apply_ai_ecosystem_retirement_migration

        apply_ai_ecosystem_retirement_migration(self)

    def _merge_box_office_pages(self):
        from box_office_two_markets_migration import apply_box_office_two_markets_migration

        apply_box_office_two_markets_migration(self)

    def _add_pop_and_traffic_pages(self):
        from pop_and_traffic_pages_migration import apply_pop_and_traffic_pages_migration

        apply_pop_and_traffic_pages_migration(self)

    def _add_planet_now_page(self):
        from planet_now_page_migration import apply_planet_now_page_migration

        apply_planet_now_page_migration(self)

    def _add_sky_radar_page(self):
        from sky_radar_page_migration import apply_sky_radar_page_migration

        apply_sky_radar_page_migration(self)

    def _add_hot_and_odds_pages(self):
        from hot_and_odds_pages_migration import apply_hot_and_odds_pages_migration

        apply_hot_and_odds_pages_migration(self)

    def _add_ai_papers_page(self):
        from ai_papers_page_migration import apply_ai_papers_page_migration

        apply_ai_papers_page_migration(self)

    def _add_daily_digest_page(self):
        from daily_digest_page_migration import apply_daily_digest_page_migration

        apply_daily_digest_page_migration(self)

    def _add_print_inspiration_page(self):
        from print_inspiration_page_migration import apply_print_inspiration_page_migration

        apply_print_inspiration_page_migration(self)

    def _add_outside_now_page(self):
        from outside_now_page_migration import apply_outside_now_page_migration

        apply_outside_now_page_migration(self)

    def _add_composite_pages(self):
        from composite_pages_migration import apply_composite_pages_migration

        apply_composite_pages_migration(self)

    def _retire_composite_pages(self):
        from composite_pages_retirement_migration import apply_composite_pages_retirement_migration

        apply_composite_pages_retirement_migration(self)

    def _add_starter_rotation(self):
        from starter_rotation_migration import apply_starter_rotation_migration

        apply_starter_rotation_migration(self)

    def _migrate_newspaper_chinese_editions(self):
        from newspaper_source_migration import apply_newspaper_chinese_editions_migration

        apply_newspaper_chinese_editions_migration(self)

    def _migrate_saved_apple_calendar_follow(self):
        from apple_calendar_migration import apply_saved_apple_calendar_migration

        apply_saved_apple_calendar_migration(self)

    @staticmethod
    def _is_explicit_false(value):
        if value is False:
            return True
        if not isinstance(value, str):
            return False
        return value.strip().lower() in {"false", "0", "no", "off"}

    def _apply_release_bound_nasapics_migration(self):
        from nasapics_migration import apply_release_bound_nasapics_migration

        release_id = getattr(self.runtime_paths, "release_id", "unknown")
        apply_release_bound_nasapics_migration(
            self,
            expectation_path=_nasapics_expectation_path(),
            release_id=release_id,
        )

    def _migrate_liveradar_douyu_cake_room(self):
        """Append the requested Douyu room to the exact saved LiveRadar instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_DOUYU_CAKE_MIGRATION,
            uuid_prefix=_LIVERADAR_DOUYU_CAKE_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_DOUYU_CAKE_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_DOUYU_CAKE_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_DOUYU_CAKE_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_DOUYU_CAKE_ROOM,
        )

    def _migrate_liveradar_kick_quin_room(self):
        """Append Mr.Quin's Kick channel, as a favourite, to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_KICK_QUIN_MIGRATION,
            uuid_prefix=_LIVERADAR_KICK_QUIN_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_KICK_QUIN_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_KICK_QUIN_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_KICK_QUIN_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_KICK_QUIN_ROOM,
        )

    def _migrate_liveradar_twitch_zack_room(self):
        """Append the Twitch channel zackrawrr to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_TWITCH_ZACK_MIGRATION,
            uuid_prefix=_LIVERADAR_TWITCH_ZACK_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_TWITCH_ZACK_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_TWITCH_ZACK_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_TWITCH_ZACK_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_TWITCH_ZACK_ROOM,
        )

    def _migrate_liveradar_bilibili_gcores_room(self):
        """Append the Bilibili room 545039 to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_BILIBILI_GCORES_MIGRATION,
            uuid_prefix=_LIVERADAR_BILIBILI_GCORES_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_BILIBILI_GCORES_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_BILIBILI_GCORES_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_BILIBILI_GCORES_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_BILIBILI_GCORES_ROOM,
        )

    def _migrate_liveradar_douyin_room(self):
        """Append the Douyin room 80596524973 to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_DOUYIN_ROOM_MIGRATION,
            uuid_prefix=_LIVERADAR_DOUYIN_ROOM_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_DOUYIN_ROOM_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_DOUYIN_ROOM_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_DOUYIN_ROOM_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_DOUYIN_ROOM,
        )

    def _migrate_liveradar_bilibili_fengge_room(self):
        """Append the Bilibili room 22230707 to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_BILIBILI_FENGGE_MIGRATION,
            uuid_prefix=_LIVERADAR_BILIBILI_FENGGE_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_BILIBILI_FENGGE_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_BILIBILI_FENGGE_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_BILIBILI_FENGGE_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_BILIBILI_FENGGE_ROOM,
        )

    def _migrate_liveradar_youtube_speed_room(self):
        """Append IShowSpeed's YouTube channel to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_YOUTUBE_SPEED_MIGRATION,
            uuid_prefix=_LIVERADAR_YOUTUBE_SPEED_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_YOUTUBE_SPEED_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_YOUTUBE_SPEED_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_YOUTUBE_SPEED_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_YOUTUBE_SPEED_ROOM,
        )

    def _migrate_liveradar_youtube_kai_room(self):
        """Append Kai Cenat's YouTube channel to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_YOUTUBE_KAI_MIGRATION,
            uuid_prefix=_LIVERADAR_YOUTUBE_KAI_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_YOUTUBE_KAI_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_YOUTUBE_KAI_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_YOUTUBE_KAI_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_YOUTUBE_KAI_ROOM,
        )

    def _migrate_liveradar_douyin_quin_room(self):
        """Append Mr.Quin's Douyin room, as a favourite, to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_DOUYIN_QUIN_MIGRATION,
            uuid_prefix=_LIVERADAR_DOUYIN_QUIN_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_DOUYIN_QUIN_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_DOUYIN_QUIN_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_DOUYIN_QUIN_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_DOUYIN_QUIN_ROOM,
        )

    def _migrate_liveradar_douyin_machine_room(self):
        """Append 玩机器CSGO's Douyin room to the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_DOUYIN_MACHINE_MIGRATION,
            uuid_prefix=_LIVERADAR_DOUYIN_MACHINE_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_DOUYIN_MACHINE_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_DOUYIN_MACHINE_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_DOUYIN_MACHINE_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_DOUYIN_MACHINE_ROOM,
        )

    def _migrate_liveradar_drop_douyu_aq_room(self):
        """Take 阳光男孩Aq's Douyu room out of the same instance."""

        self._change_liveradar_room(
            migration=_LIVERADAR_DROP_DOUYU_AQ_MIGRATION,
            uuid_prefix=_LIVERADAR_DROP_DOUYU_AQ_UUID_SHA256_PREFIX,
            structural_generation=_LIVERADAR_DROP_DOUYU_AQ_STRUCTURAL_GENERATION,
            settings_revision=_LIVERADAR_DROP_DOUYU_AQ_SETTINGS_REVISION,
            refresh_interval=_LIVERADAR_DROP_DOUYU_AQ_REFRESH_INTERVAL_SECONDS,
            room=_LIVERADAR_DROP_DOUYU_AQ_ROOM,
            remove=True,
        )

    def _migrate_liveradar_bilibili_blg_rooms(self):
        """Append the requested BLG favourites in order, resuming completed steps."""

        for offset, (migration, room_id) in enumerate(_LIVERADAR_BILIBILI_BLG_ROOMS):
            self._change_liveradar_room(
                migration=migration,
                uuid_prefix=_LIVERADAR_BILIBILI_BLG_UUID_SHA256_PREFIX,
                structural_generation=_LIVERADAR_BILIBILI_BLG_STRUCTURAL_GENERATION,
                settings_revision=_LIVERADAR_BILIBILI_BLG_SETTINGS_REVISION + offset,
                refresh_interval=_LIVERADAR_BILIBILI_BLG_REFRESH_INTERVAL_SECONDS,
                room={"platform": "bilibili", "id": room_id, "isFav": True},
            )
            migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
            if not isinstance(migrations, Mapping) or migrations.get(migration) is not True:
                # A later step's revision must not match an unrelated owner edit
                # when the preceding step did not actually complete.
                return

    def _change_liveradar_room(
        self,
        *,
        migration,
        uuid_prefix,
        structural_generation,
        settings_revision,
        refresh_interval,
        room,
        remove=False,
    ):
        """Append one room to the exact saved LiveRadar instance, once; with ``remove``, take
        that room out of it instead."""

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(migration) is True
        ):
            return

        (
            expected_config_version,
            authoritative_config,
            authoritative_playlist,
            detached_manager,
        ) = self.capture_detached_playlist_transaction()
        migrations = authoritative_config.get(_RUNTIME_MIGRATIONS_KEY, {})
        if isinstance(migrations, Mapping) and (
            migrations.get(migration) is True
        ):
            return

        selection = detached_manager.resolve_plugin_instance_snapshot(
            "DailyDoseOfDay",
            "live_radar",
            "LiveRadar",
        )
        if selection is None:
            return
        before = selection.instance
        instance_fingerprint = hashlib.sha256(
            before.instance_uuid.encode("utf-8")
        ).hexdigest()[:16]
        if (
            instance_fingerprint != uuid_prefix
            or before.structural_generation
            != structural_generation
            or before.settings_revision
            != settings_revision
            or before.refresh.get("interval")
            != refresh_interval
        ):
            logger.info(
                "Skipped the release-specific LiveRadar room migration because "
                "the saved instance identity did not match."
            )
            return
        if not isinstance(migrations, Mapping):
            raise ConfigLoadError("runtime migration state is malformed")
        settings = _detach_json(before.settings)
        rooms_text = settings.get("roomsText")
        rooms_json = settings.get("roomsJson")
        if not isinstance(rooms_text, str) or not isinstance(rooms_json, str):
            raise ConfigLoadError("LiveRadar room settings are malformed")
        try:
            room_document = json.loads(rooms_json)
        except (TypeError, ValueError) as error:
            raise ConfigLoadError("LiveRadar roomsJson is malformed") from error
        if not isinstance(room_document, dict) or not isinstance(
            room_document.get("rooms"),
            list,
        ):
            raise ConfigLoadError("LiveRadar roomsJson is malformed")
        if any(not isinstance(room, Mapping) for room in room_document["rooms"]):
            raise ConfigLoadError("LiveRadar roomsJson is malformed")

        def is_target(platform, room_id):
            return (
                str(platform or "").strip().casefold() == room["platform"]
                and str(room_id or "").strip() == room["id"]
            )

        json_target_count = sum(
            1
            for room in room_document["rooms"]
            if is_target(room.get("platform"), room.get("id"))
        )
        def is_target_line(line):
            fields = [field.strip() for field in line.split("|")]
            return len(fields) >= 2 and is_target(fields[0], fields[1])

        text_target_count = sum(
            1 for line in rooms_text.splitlines() if is_target_line(line)
        )
        if (json_target_count, text_target_count) not in {(0, 0), (1, 1)}:
            raise ConfigLoadError("LiveRadar room lists disagree")

        settings_changed = (json_target_count == 1) if remove else (json_target_count == 0)
        if settings_changed:
            updated_document = _detach_json(room_document)
            updated_settings = dict(settings)
            if remove:
                updated_document["rooms"] = [
                    kept
                    for kept in updated_document["rooms"]
                    if not is_target(kept.get("platform"), kept.get("id"))
                ]
                kept_text = "".join(
                    line
                    for line in rooms_text.splitlines(keepends=True)
                    if not is_target_line(line)
                )
                # Taking out the last line must not leave the list ending in a line break
                # it did not have.
                if not rooms_text.endswith(("\n", "\r")):
                    kept_text = kept_text.rstrip("\r\n")
                updated_settings["roomsText"] = kept_text
            else:
                updated_document["rooms"].append(dict(room))
                separator = "" if not rooms_text or rooms_text.endswith(("\n", "\r")) else "\n"
                updated_settings["roomsText"] = (
                    rooms_text + separator + "|".join(
                        [room["platform"], room["id"]] + (["fav"] if room["isFav"] else [])
                    )
                )
            updated_settings["roomsJson"] = json.dumps(
                updated_document,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            mutation = detached_manager.update_plugin_instance_atomic(
                before.instance_uuid,
                settings=updated_settings,
                expected_generation=before.structural_generation,
                expected_settings_revision=before.settings_revision,
            )
            if mutation is None or mutation.new_snapshot is None:
                raise ConfigConflictError(
                    before.settings_revision,
                    before.settings_revision,
                )
            if (
                mutation.new_snapshot.structural_generation
                != before.structural_generation
                or mutation.new_snapshot.settings_revision
                != before.settings_revision + 1
            ):
                raise ConfigLoadError("LiveRadar room migration changed identity")

        migration_state = _detach_json(migrations)
        migration_state[migration] = True
        self.commit_detached_playlist_transaction(
            expected_config_version=expected_config_version,
            expected_config_data=authoritative_config,
            expected_playlist_config=authoritative_playlist,
            playlist_manager=detached_manager,
            config_updates={_RUNTIME_MIGRATIONS_KEY: migration_state},
        )
        logger.warning(
            "Migrated the saved LiveRadar instance to %s a room. "
            "| room: %s|%s | favourite: %s | settings_changed: %s | room_count: %s "
            "| previous_settings_revision: %s | current_settings_revision: %s",
            "drop" if remove else "include",
            room["platform"],
            room["id"],
            room["isFav"],
            settings_changed,
            len(room_document["rooms"]) + (-1 if remove else 1) * int(settings_changed),
            before.settings_revision,
            before.settings_revision + int(settings_changed),
        )

    def _migrate_runtime_balance_cadences(self):
        """Reduce offered load only for the five exact legacy 5-minute jobs."""

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(_RUNTIME_BALANCE_CADENCE_MIGRATION) is True
        ):
            return

        (
            expected_config_version,
            authoritative_config,
            authoritative_playlist,
            detached_manager,
        ) = self.capture_detached_playlist_transaction()
        migrations = authoritative_config.get(_RUNTIME_MIGRATIONS_KEY, {})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(_RUNTIME_BALANCE_CADENCE_MIGRATION) is True
        ):
            return

        snapshots_by_uuid = {
            snapshot.instance_uuid.replace("-", "").lower(): snapshot
            for snapshot in detached_manager.snapshot_all_instances()
        }
        expected_uuids = {target[0] for target in _RUNTIME_BALANCE_CADENCE_TARGETS}
        if not expected_uuids.intersection(snapshots_by_uuid):
            return
        if not expected_uuids.issubset(snapshots_by_uuid):
            raise ConfigLoadError("runtime-balance cadence target set is incomplete")

        selected = []
        for (
            instance_uuid,
            plugin_id,
            instance_name,
            expected_generation,
            expected_revision,
            target_interval,
        ) in _RUNTIME_BALANCE_CADENCE_TARGETS:
            snapshot = snapshots_by_uuid[instance_uuid]
            refresh = _detach_json(snapshot.refresh)
            if (
                snapshot.plugin_id != plugin_id
                or snapshot.name != instance_name
                or snapshot.structural_generation != expected_generation
                or snapshot.settings_revision != expected_revision
                or type(refresh.get("interval")) is not int
                or refresh["interval"] != _RUNTIME_BALANCE_LEGACY_INTERVAL_SECONDS
            ):
                raise ConfigLoadError("runtime-balance cadence target drifted")
            selected.append((snapshot, refresh, target_interval))

        migrated_instances = 0
        for snapshot, refresh, target_interval in selected:
            mutation = detached_manager.migrate_plugin_instance_refresh_interval_atomic(
                snapshot.instance_uuid,
                interval=target_interval,
                expected_generation=snapshot.structural_generation,
                expected_settings_revision=snapshot.settings_revision,
                expected_refresh=refresh,
            )
            if mutation is None or mutation.new_snapshot is None:
                raise ConfigConflictError(
                    snapshot.settings_revision,
                    snapshot.settings_revision,
                )
            if (
                mutation.new_snapshot.structural_generation
                != snapshot.structural_generation
                or mutation.new_snapshot.settings_revision
                != snapshot.settings_revision
            ):
                raise ConfigLoadError(
                    "runtime-balance cadence migration changed render identity"
                )
            migrated_instances += 1

        migration_state = (
            _detach_json(migrations) if isinstance(migrations, Mapping) else {}
        )
        migration_state[_RUNTIME_BALANCE_CADENCE_MIGRATION] = True
        self.commit_detached_playlist_transaction(
            expected_config_version=expected_config_version,
            expected_config_data=authoritative_config,
            expected_playlist_config=authoritative_playlist,
            playlist_manager=detached_manager,
            config_updates={_RUNTIME_MIGRATIONS_KEY: migration_state},
        )
        if migrated_instances:
            logger.warning(
                "Migrated exact legacy five-minute runtime-balance cadences. "
                "| instances: %s",
                migrated_instances,
            )

    def _migrate_runtime_balance_soft_threshold(self, *, cadence_marker_preexisting):
        """Apply the separately releasable 200-to-175 MiB admission canary."""

        if cadence_marker_preexisting is not True:
            return

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            not isinstance(migrations, Mapping)
            or migrations.get(_RUNTIME_BALANCE_CADENCE_MIGRATION) is not True
        ):
            return
        if (
            migrations.get(_RUNTIME_BALANCE_SOFT_THRESHOLD_MIGRATION) is True
        ):
            return
        current = self.get_config(_RUNTIME_BALANCE_SOFT_THRESHOLD_KEY, default=None)
        if (
            type(current) is not int
            or current != _RUNTIME_BALANCE_LEGACY_SOFT_THRESHOLD_MB
        ):
            return

        migration_state = (
            _detach_json(migrations) if isinstance(migrations, Mapping) else {}
        )
        migration_state[_RUNTIME_BALANCE_SOFT_THRESHOLD_MIGRATION] = True
        self.update_config(
            {
                _RUNTIME_BALANCE_SOFT_THRESHOLD_KEY: (
                    _RUNTIME_BALANCE_SOFT_THRESHOLD_MB
                ),
                _RUNTIME_MIGRATIONS_KEY: migration_state,
            }
        )
        logger.warning(
            "Migrated the background refresh soft threshold. "
            "| previous_mb: %s | current_mb: %s",
            current,
            _RUNTIME_BALANCE_SOFT_THRESHOLD_MB,
        )

    def _migrate_runtime_balance_soft_threshold_to_default(self, *, canary_marker_preexisting):
        """Finish the admission canary: the 175 MiB it left becomes the default 150.

        Below this threshold background refreshes are admitted a minute apart. On the
        device available memory sat just under 175 MiB (median 164 on 2026-11-29), so that
        spacing applied 79 % of the time and every page refreshed 7 to 9 minutes later than
        its interval, with the worker idle half the time. Only a 175 the canary itself
        recorded on an earlier start is changed; any other value is the operator's.
        """

        if canary_marker_preexisting is not True:
            return
        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            not isinstance(migrations, Mapping)
            or migrations.get(_RUNTIME_BALANCE_SOFT_THRESHOLD_MIGRATION) is not True
            or migrations.get(_RUNTIME_BALANCE_DEFAULT_SOFT_THRESHOLD_MIGRATION) is True
        ):
            return
        current = self.get_config(_RUNTIME_BALANCE_SOFT_THRESHOLD_KEY, default=None)
        if type(current) is not int or current != _RUNTIME_BALANCE_SOFT_THRESHOLD_MB:
            return

        migration_state = _detach_json(migrations)
        migration_state[_RUNTIME_BALANCE_DEFAULT_SOFT_THRESHOLD_MIGRATION] = True
        self.update_config(
            {
                _RUNTIME_BALANCE_SOFT_THRESHOLD_KEY: _RUNTIME_BALANCE_DEFAULT_SOFT_THRESHOLD_MB,
                _RUNTIME_MIGRATIONS_KEY: migration_state,
            }
        )
        logger.warning(
            "Migrated the background refresh soft threshold. "
            "| previous_mb: %s | current_mb: %s",
            current,
            _RUNTIME_BALANCE_DEFAULT_SOFT_THRESHOLD_MB,
        )

    def _repair_legacy_sports_live_refresh_settings(self):
        """Repair the old blanket-disabled SportsDashboard bundle exactly once.

        The affected live device persisted both the retired master switch and
        every per-source switch as false.  That combination disables the live
        refresh lane even while SportsDashboard is displayed.  Individual
        source opt-outs remain valid and the migration marker prevents a later
        deliberate all-off choice from being overwritten.
        """

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(_SPORTS_LIVE_REFRESH_MIGRATION) is True
        ):
            return

        repaired_instances = 0
        for snapshot in self.playlist_manager.snapshot_all_instances():
            if snapshot.plugin_id != "sports_dashboard":
                continue
            settings = _detach_json(snapshot.settings)
            if not self._is_explicit_false(settings.get("liveRefreshEnabled")):
                continue
            if not all(
                key in settings and self._is_explicit_false(settings[key])
                for key in _SPORTS_LIVE_REFRESH_KEYS
            ):
                continue

            repaired = dict(settings)
            repaired.update({key: "true" for key in _SPORTS_LIVE_REFRESH_KEYS})
            updated = self.playlist_manager.update_plugin_instance(
                snapshot.instance_uuid,
                settings=repaired,
                expected_generation=snapshot.structural_generation,
                expected_settings_revision=snapshot.settings_revision,
            )
            if updated is None:
                raise ConfigConflictError(
                    snapshot.settings_revision,
                    snapshot.settings_revision + 1,
                )
            repaired_instances += 1

        if not repaired_instances:
            return

        migration_state = (
            _detach_json(migrations) if isinstance(migrations, Mapping) else {}
        )
        migration_state[_SPORTS_LIVE_REFRESH_MIGRATION] = True
        self.update_config({_RUNTIME_MIGRATIONS_KEY: migration_state})
        logger.warning(
            "Repaired legacy all-disabled SportsDashboard live refresh settings. "
            "| instances: %s",
            repaired_instances,
        )

    def _migrate_missing_sports_background_live_refresh_setting(self):
        """Enable background live-cache refresh for legacy SportsDashboard instances."""

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(_SPORTS_BACKGROUND_LIVE_REFRESH_MIGRATION) is True
        ):
            return

        eligible_instances = 0
        migrated_instances = 0
        for snapshot in self.playlist_manager.snapshot_all_instances():
            if snapshot.plugin_id != "sports_dashboard":
                continue
            eligible_instances += 1
            settings = _detach_json(snapshot.settings)
            if "backgroundCacheRefreshEnabled" in settings:
                continue

            repaired = dict(settings)
            repaired["backgroundCacheRefreshEnabled"] = "true"
            updated = self.playlist_manager.update_plugin_instance(
                snapshot.instance_uuid,
                settings=repaired,
                expected_generation=snapshot.structural_generation,
                expected_settings_revision=snapshot.settings_revision,
            )
            if updated is None:
                raise ConfigConflictError(
                    snapshot.settings_revision,
                    snapshot.settings_revision + 1,
                )
            migrated_instances += 1

        if not eligible_instances:
            return

        migration_state = (
            _detach_json(migrations) if isinstance(migrations, Mapping) else {}
        )
        migration_state[_SPORTS_BACKGROUND_LIVE_REFRESH_MIGRATION] = True
        self.update_config({_RUNTIME_MIGRATIONS_KEY: migration_state})
        if migrated_instances:
            logger.warning(
                "Enabled background live-cache refresh for legacy SportsDashboard "
                "instances. "
                "| instances: %s",
                migrated_instances,
            )

    def _migrate_rotating_newspapers_to_hourly_refill(self):
        """Give rotating newspaper banks enough passes to refresh every source."""

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(_NEWSPAPER_HOURLY_REFILL_MIGRATION) is True
        ):
            return

        eligible_instances = 0
        migrated_instances = 0
        for snapshot in self.playlist_manager.snapshot_all_instances():
            if snapshot.plugin_id != "newspaper":
                continue
            settings = _detach_json(snapshot.settings)
            if str(settings.get("mediaRotationMode") or "rotate").strip().lower() == "single":
                continue
            eligible_instances += 1
            refresh = _detach_json(snapshot.refresh)
            try:
                interval = int(refresh.get("interval"))
            except (TypeError, ValueError):
                interval = None
            if interval is not None and 0 < interval <= _NEWSPAPER_REFILL_INTERVAL_SECONDS:
                continue

            updated = self.playlist_manager.update_plugin_instance(
                snapshot.instance_uuid,
                refresh={"interval": _NEWSPAPER_REFILL_INTERVAL_SECONDS},
                expected_generation=snapshot.structural_generation,
                expected_settings_revision=snapshot.settings_revision,
            )
            if updated is None:
                raise ConfigConflictError(
                    snapshot.settings_revision,
                    snapshot.settings_revision + 1,
                )
            migrated_instances += 1

        if not eligible_instances:
            return

        migration_state = (
            _detach_json(migrations) if isinstance(migrations, Mapping) else {}
        )
        migration_state[_NEWSPAPER_HOURLY_REFILL_MIGRATION] = True
        self.update_config({_RUNTIME_MIGRATIONS_KEY: migration_state})
        if migrated_instances:
            logger.warning(
                "Migrated rotating Newspaper instances to hourly background refill. "
                "| instances: %s",
                migrated_instances,
            )

    def _migrate_legacy_daily_art_gallery_decor(self):
        """Move the exact legacy DailyArt visual defaults to the new default once.

        A saved plugin instance does not inherit a later HTML default.  Match the
        complete legacy visual bundle so an explicit custom backdrop is never
        reinterpreted, then persist the migration marker even when a DailyArt
        instance chose a different visual configuration.
        """

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(_DAILY_ART_GALLERY_DECOR_MIGRATION) is True
        ):
            return

        eligible_instances = 0
        migrated_instances = 0
        for snapshot in self.playlist_manager.snapshot_all_instances():
            if snapshot.plugin_id != "daily_art":
                continue
            eligible_instances += 1
            settings = _detach_json(snapshot.settings)
            is_legacy_default = (
                settings.get("layoutMode") == "auto_gallery"
                and settings.get("galleryCount") == "3"
                and settings.get("fitMode") == "contain"
                and settings.get("backgroundStyle") == "blur"
                and settings.get("backgroundColor") == "warm"
                and settings.get("showCaption") == "false"
            )
            if not is_legacy_default:
                continue

            updated_settings = dict(settings)
            updated_settings["backgroundStyle"] = "gallery_decor"
            updated = self.playlist_manager.update_plugin_instance(
                snapshot.instance_uuid,
                settings=updated_settings,
                expected_generation=snapshot.structural_generation,
                expected_settings_revision=snapshot.settings_revision,
            )
            if updated is None:
                raise ConfigConflictError(
                    snapshot.settings_revision,
                    snapshot.settings_revision + 1,
                )
            migrated_instances += 1

        if not eligible_instances:
            return

        migration_state = (
            _detach_json(migrations) if isinstance(migrations, Mapping) else {}
        )
        migration_state[_DAILY_ART_GALLERY_DECOR_MIGRATION] = True
        self.update_config({_RUNTIME_MIGRATIONS_KEY: migration_state})
        if migrated_instances:
            logger.warning(
                "Migrated legacy DailyArt gallery defaults to curated decor. "
                "| instances: %s",
                migrated_instances,
            )

    def _migrate_legacy_vehicle_status_refresh_interval(self):
        """Move only the exact legacy Vehicle Status interval to three hours."""

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(_VEHICLE_STATUS_THREE_HOUR_REFRESH_MIGRATION) is True
        ):
            return

        eligible_instances = 0
        migrated_instances = 0
        for snapshot in self.playlist_manager.snapshot_all_instances():
            if snapshot.plugin_id != "vehicle_status":
                continue
            eligible_instances += 1
            refresh = _detach_json(snapshot.refresh)
            if refresh != {
                "interval": _VEHICLE_STATUS_LEGACY_REFRESH_INTERVAL_SECONDS,
            }:
                continue

            updated = self.playlist_manager.update_plugin_instance(
                snapshot.instance_uuid,
                refresh={"interval": _VEHICLE_STATUS_REFRESH_INTERVAL_SECONDS},
                expected_generation=snapshot.structural_generation,
                expected_settings_revision=snapshot.settings_revision,
            )
            if updated is None:
                raise ConfigConflictError(
                    snapshot.settings_revision,
                    snapshot.settings_revision + 1,
                )
            migrated_instances += 1

        if not eligible_instances:
            return

        migration_state = (
            _detach_json(migrations) if isinstance(migrations, Mapping) else {}
        )
        migration_state[_VEHICLE_STATUS_THREE_HOUR_REFRESH_MIGRATION] = True
        self.update_config({_RUNTIME_MIGRATIONS_KEY: migration_state})
        if migrated_instances:
            logger.warning(
                "Migrated legacy Vehicle Status refresh interval to three hours. "
                "| instances: %s",
                migrated_instances,
            )

    def _migrate_magazine_covers_historical_library(self):
        """Upgrade the live MagazineCovers instance to comprehensive mode once."""

        migrations = self.get_config(_RUNTIME_MIGRATIONS_KEY, default={})
        if (
            isinstance(migrations, Mapping)
            and migrations.get(_MAGAZINE_HISTORICAL_LIBRARY_MIGRATION) is True
        ):
            return

        eligible_instances = 0
        migrated_instances = 0
        for snapshot in self.playlist_manager.snapshot_all_instances():
            if (
                snapshot.plugin_id != "magazine_covers"
                or snapshot.name != "MagazineCovers"
            ):
                continue
            eligible_instances += 1

            settings = _detach_json(snapshot.settings)
            updated_settings = dict(settings)
            for key, value in _MAGAZINE_HISTORICAL_DEFAULTS.items():
                updated_settings.setdefault(key, value)
            settings_changed = updated_settings != settings

            refresh = _detach_json(snapshot.refresh)
            refresh_changed = (
                refresh.get("interval")
                == _MAGAZINE_LEGACY_REFRESH_INTERVAL_SECONDS
            )
            updated_refresh = dict(refresh)
            if refresh_changed:
                updated_refresh["interval"] = _MAGAZINE_DATA_REFRESH_INTERVAL_SECONDS

            if not settings_changed and not refresh_changed:
                continue

            updated = self.playlist_manager.update_plugin_instance(
                snapshot.instance_uuid,
                settings=updated_settings if settings_changed else None,
                refresh=updated_refresh if refresh_changed else None,
                expected_generation=snapshot.structural_generation,
                expected_settings_revision=snapshot.settings_revision,
            )
            if updated is None:
                raise ConfigConflictError(
                    snapshot.settings_revision,
                    snapshot.settings_revision + 1,
                )
            migrated_instances += 1

        if not eligible_instances:
            return

        migration_state = (
            _detach_json(migrations) if isinstance(migrations, Mapping) else {}
        )
        migration_state[_MAGAZINE_HISTORICAL_LIBRARY_MIGRATION] = True
        self.update_config({_RUNTIME_MIGRATIONS_KEY: migration_state})
        if migrated_instances:
            logger.warning(
                "Migrated MagazineCovers to the comprehensive historical library. "
                "| instances: %s",
                migrated_instances,
            )

    def read_config(self):
        """Reload and return a detached device config, or report invalid state."""
        logger.debug(f"Reading device config from {self.config_file}")
        store = getattr(self, "_config_store", None)
        if store is None or str(store.config_path) != os.path.abspath(self.config_file):
            store = ConfigStore(self.config_file)
            self._config_store = store
        state = store.load()
        self._require_readable_state(state)
        config = {} if state.snapshot is None else _detach_json(state.snapshot.data)

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("Loaded config:\n%s", json.dumps(config, indent=3))
        return config

    def _require_readable_state(self, state):
        if state.snapshot is not None or state.status.source == "missing":
            return
        reason = state.status.degraded_reason or state.status.source
        raise ConfigLoadError(
            f"device config is invalid or unavailable ({reason}): {self.config_file}"
        )

    def read_plugins_list(self):
        """Reads the plugin-info.json config JSON from each plugin folder. Excludes the base plugin."""
        # Iterate over all plugin folders
        plugins_list = []
        capability_cache = getattr(self, "_plugin_capability_cache", None)
        if capability_cache is None:
            capability_cache = CapabilityCache()
            self._plugin_capability_cache = capability_cache
        for plugin in sorted(os.listdir(os.path.join(self.BASE_DIR, "plugins"))):
            plugin_path = os.path.join(self.BASE_DIR, "plugins", plugin)
            if os.path.isdir(plugin_path) and plugin != "__pycache__":
                # Check if the plugin-info.json file exists
                plugin_info_file = os.path.join(plugin_path, "plugin-info.json")
                if os.path.isfile(plugin_info_file):
                    logger.debug(f"Reading plugin info from {plugin_info_file}")
                    try:
                        manifest = PluginManifest.from_path(
                            plugin_info_file,
                            capability_cache=capability_cache,
                        )
                    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                        logger.exception("Skipping unreadable plugin info: %s", plugin_info_file)
                        continue
                    plugin_info = dict(manifest.raw)
                    plugin_info["_manifest"] = manifest
                    plugins_list.append(plugin_info)

        return plugins_list

    def write_config(self):
        """Persist one detached model snapshot through a bounded CAS commit."""
        with self._get_write_lock():
            logger.debug(f"Writing device config to {self.config_file}")
            model_values = self._capture_model_values()
            self._commit_updates({}, model_values=model_values)

    def _get_write_lock(self):
        if not hasattr(self, "_write_lock"):
            self._write_lock = threading.RLock()
        return self._write_lock

    def get_config(self, key=None, default=None):
        """Read the current immutable snapshot through legacy mutable values."""
        store = getattr(self, "_config_store", None)
        if store is None:
            data = getattr(self, "_compat_config", {})
        else:
            state = store.current()
            self._require_readable_state(state)
            data = {} if state.snapshot is None else state.snapshot.data
        if key is not None:
            if key not in data:
                return default
            return _detach_json(data[key])
        return _detach_json(data)

    @property
    def config(self):
        """Detached compatibility view; the ConfigStore remains authoritative."""

        return self.get_config()

    @config.setter
    def config(self, value):
        """Keep legacy assignment safe, including lightweight ``__new__`` users."""

        replacement = dict(value)
        if not hasattr(self, "_config_store"):
            self._compat_config = _detach_json(replacement)
            return
        with self._get_write_lock():
            model_values = (
                self._capture_model_values()
                if hasattr(self, "playlist_manager") and hasattr(self, "refresh_info")
                else None
            )
            self._commit_updates(
                replacement,
                model_values=model_values,
                replace=True,
            )

    def get_plugins(self):
        """Return JSON-safe plugin configurations in the configured order."""

        return [
            {key: value for key, value in plugin.items() if key != "_manifest"}
            for plugin in self._ordered_plugins()
        ]

    def get_runtime_plugins(self):
        """Return ordered plugin configurations with internal manifest metadata."""

        return self._ordered_plugins()

    def _ordered_plugins(self):
        """Return the internal plugin configurations in the configured order."""

        plugin_order = self.get_config('plugin_order', [])

        if not plugin_order:
            return list(self.plugins_list)

        # Create a dict for quick lookup
        plugins_dict = {p['id']: p for p in self.plugins_list}

        # Build ordered list
        ordered = []
        for plugin_id in plugin_order:
            if plugin_id in plugins_dict:
                ordered.append(plugins_dict.pop(plugin_id))

        # Append any remaining plugins not in the order (new plugins)
        ordered.extend(plugins_dict.values())

        return ordered

    def set_plugin_order(self, order):
        """Sets the custom plugin display order."""
        self.update_value('plugin_order', order, write=True)

    def get_plugin(self, plugin_id):
        """Finds and returns a plugin config by its ID."""
        return next((plugin for plugin in self.plugins_list if plugin['id'] == plugin_id), None)

    def get_resolution(self):
        """Returns the display resolution as a tuple (width, height) from the configuration."""
        resolution = self.get_config("resolution")
        width, height = resolution
        return (int(width), int(height))

    def update_config(self, config):
        """Merge settings and the current models into one transactional commit."""
        updates = dict(config)
        with self._get_write_lock():
            model_values = self._capture_model_values()
            self._commit_updates(updates, model_values=model_values)

    def update_value(self, key, value, write=False):
        """Transactionally update one key while retaining the legacy signature."""
        with self._get_write_lock():
            # A full model snapshot also upgrades legacy playlist instances before
            # ConfigStore applies its strict post-migration validation.  ``write``
            # remains accepted for callers compiled against the former deferred API;
            # every mutation is durable now.
            model_values = self._capture_model_values()
            self._commit_updates({key: value}, model_values=model_values)

    def _capture_model_values(self):
        # PlaylistManager.to_dict() owns its lock and returns a detached point-in-time
        # value.  It has returned before ConfigStore.commit() can acquire its lock.
        playlist_config = self.playlist_manager.to_dict()
        playlist_names = {
            playlist.get("name")
            for playlist in playlist_config.get("playlists", [])
            if isinstance(playlist, dict)
        }
        if playlist_config.get("active_playlist") not in playlist_names:
            playlist_config["active_playlist"] = None
        return {
            "playlist_config": playlist_config,
            "refresh_info": self.refresh_info.to_dict(),
        }

    def commit_detached_playlist_transaction(
        self,
        *,
        expected_config_version,
        expected_config_data,
        expected_playlist_config,
        playlist_manager,
        config_updates,
    ):
        """Persist a detached playlist and config updates in one fail-closed CAS."""

        updates = _detach_json(dict(config_updates))
        if any(field in updates for field in _MODEL_CONFIG_FIELDS):
            raise ValueError("model fields must be supplied through the detached model")
        with self._get_write_lock():
            state = self._config_store.current()
            self._require_readable_state(state)
            snapshot = state.snapshot
            actual_version = snapshot.version if snapshot is not None else 0
            if actual_version != expected_config_version:
                self._reload_authoritative_models()
                raise ConfigConflictError(expected_config_version, actual_version)
            snapshot_data = {} if snapshot is None else snapshot.data
            if _detach_json(snapshot_data) != _detach_json(expected_config_data):
                self._reload_authoritative_models()
                raise ConfigConflictError(
                    expected_config_version,
                    actual_version,
                )
            current_playlist = _detach_json(
                snapshot_data.get(
                    "playlist_config",
                    {"playlists": [], "active_playlist": None},
                )
            )
            if current_playlist != _detach_json(expected_playlist_config):
                self._reload_authoritative_models()
                raise ConfigConflictError(
                    expected_config_version,
                    actual_version,
                )
            candidate = _detach_json(snapshot_data)
            candidate.update(updates)
            candidate["playlist_config"] = playlist_manager.to_dict()
            try:
                self._commit_candidate(expected_config_version, snapshot_data, candidate)
            except ConfigConflictError:
                self._reload_authoritative_models()
                raise
            authoritative = self.get_config(
                "playlist_config",
                default={"playlists": [], "active_playlist": None},
            )
            self.playlist_manager = PlaylistManager.from_dict(authoritative)
            self.refresh_info = self.load_refresh_info()

    def capture_detached_playlist_transaction(self):
        """Capture one authoritative config version and detached playlist model."""

        with self._get_write_lock():
            state = self._config_store.current()
            self._require_readable_state(state)
            snapshot = state.snapshot
            version = snapshot.version if snapshot is not None else 0
            snapshot_data = {} if snapshot is None else snapshot.data
            playlist_config = _detach_json(
                snapshot_data.get(
                    "playlist_config",
                    {"playlists": [], "active_playlist": None},
                )
            )
            config_data = _detach_json(snapshot_data)
            detached_payload = _detach_json(playlist_config)
            detached_manager = PlaylistManager.from_dict(detached_payload)
            return version, config_data, playlist_config, detached_manager

    def _reload_authoritative_models(self):
        state = self._config_store.load()
        self._require_readable_state(state)
        self.playlist_manager = self.load_playlist_manager()
        self.refresh_info = self.load_refresh_info()

    def _commit_candidate(self, expected_version, expected_data, candidate):
        """Commit through the store, reconciling a fenced one a bounded number of times.

        One unreadable backup or one failed directory sync fences the store until
        ``load()`` runs. A reload may only repeat the commit while the disk still holds
        the exact revision and content the candidate was built from; anything else is
        reported as the ordinary version conflict.
        """

        store = self._config_store
        try:
            return store.commit(expected_version, candidate)
        except (ConfigStoreFencedError, ConfigCommitUncertainError) as error:
            if not self._fence_recovery_enabled:
                raise
            fence = error
        for delay in self.CONFIG_FENCE_RELOAD_DELAYS:
            if delay > 0:
                time.sleep(delay)
            state = store.load()
            snapshot = state.snapshot
            if snapshot is None or not state.status.writable:
                continue
            loaded = _config_content(snapshot.data)
            if (
                isinstance(fence, ConfigCommitUncertainError)
                and snapshot.version > expected_version
                and loaded == _config_content(candidate)
            ):
                # The replace itself had landed; only its directory sync was in doubt.
                logger.warning(
                    "Config store recovered after an uncertain commit. | version: %d",
                    snapshot.version,
                )
                return snapshot
            if snapshot.version != expected_version or loaded != _config_content(expected_data):
                raise ConfigConflictError(expected_version, snapshot.version) from fence
            try:
                committed = store.commit(expected_version, candidate)
            except (ConfigStoreFencedError, ConfigCommitUncertainError) as error:
                fence = error
                continue
            logger.warning(
                "Config store recovered from a storage fence. | version: %d",
                committed.version,
            )
            return committed
        raise fence

    def _commit_updates(self, updates, *, model_values=None, replace=False):
        last_conflict = None
        model_baseline = _UNSET_MODEL_BASELINE
        for _attempt in range(self.CONFIG_COMMIT_ATTEMPTS):
            state = self._config_store.current()
            self._require_readable_state(state)
            snapshot = state.snapshot
            expected_version = snapshot.version if snapshot is not None else 0
            snapshot_data = {} if snapshot is None else snapshot.data
            current_model_values = tuple(
                _detach_json(snapshot_data[field])
                if field in snapshot_data
                else _MISSING_CONFIG_VALUE
                for field in _MODEL_CONFIG_FIELDS
            )
            if model_baseline is _UNSET_MODEL_BASELINE:
                model_baseline = current_model_values
            elif replace or (
                model_values is not None and current_model_values != model_baseline
            ):
                # A stale model snapshot or whole-config replacement cannot be
                # safely rebased.  Preserve the concurrent revision and make the
                # caller resolve the reported CAS conflict explicitly.
                raise last_conflict
            candidate = (
                {}
                if replace or snapshot is None
                else _detach_json(snapshot_data)
            )
            candidate.update(_detach_json(updates))
            if model_values is not None:
                candidate.update(_detach_json(model_values))
            try:
                self._commit_candidate(expected_version, snapshot_data, candidate)
            except ConfigConflictError as error:
                last_conflict = error
                continue
            return
        raise last_conflict

    def load_env_key(self, key):
        """Loads an environment variable from stable InkyPi .env locations."""
        self._reload_env_if_changed()
        for candidate in self._env_key_candidates(key):
            value = os.getenv(candidate)
            if value:
                return value
        return ""

    def _reload_env_if_changed(self):
        """Re-parses the .env candidate files only when one is new or its mtime changed."""
        cached_mtimes = getattr(self, "_env_file_mtimes", None)
        current_mtimes = {}
        for env_file in self._env_file_candidates():
            if (
                env_file
                and os.path.isfile(env_file)
                and os.access(env_file, os.R_OK)
            ):
                try:
                    current_mtimes[env_file] = os.path.getmtime(env_file)
                except OSError:
                    current_mtimes[env_file] = None
        if cached_mtimes is not None and current_mtimes == cached_mtimes:
            return
        loaded_mtimes = {}
        for env_file, mtime in current_mtimes.items():
            try:
                load_dotenv(env_file, override=True)
            except OSError:
                continue
            loaded_mtimes[env_file] = mtime
        if getattr(self, "runtime_paths", None) is None:
            load_dotenv(override=True)
        self._env_file_mtimes = loaded_mtimes

    def _env_key_candidates(self, key):
        """Returns accepted names for a logical environment key."""
        try:
            return _SECRET_SCHEMA.resolve_names(key)
        except KeyError:
            return (key,)

    def _env_file_candidates(self):
        runtime_paths = getattr(self, "runtime_paths", None)
        if runtime_paths is not None:
            yield str(runtime_paths.env_file)
            return

        candidates = []
        explicit_file = os.getenv("INKYPI_ENV_FILE")
        if explicit_file:
            candidates.append(explicit_file)

        project_dir = os.getenv("PROJECT_DIR")
        if project_dir:
            candidates.append(os.path.join(project_dir, ".env"))

        candidates.extend([
            os.path.join(os.getcwd(), ".env"),
            os.path.join(self.BASE_DIR, ".env"),
            os.path.join(os.path.dirname(self.BASE_DIR), ".env"),
            os.path.join(os.path.realpath(self.BASE_DIR), ".env"),
            os.path.join(os.path.dirname(os.path.realpath(self.BASE_DIR)), ".env"),
        ])

        seen = set()
        for path in candidates:
            normalized = os.path.abspath(path)
            if normalized not in seen:
                seen.add(normalized)
                yield normalized

    def load_playlist_manager(self):
        """Loads the playlist manager object from the config."""
        playlist_manager = PlaylistManager.from_dict(self.get_config("playlist_config", default={}))
        if not playlist_manager.playlists:
            playlist_manager.add_default_playlist()
        playlist_snapshot = playlist_manager.to_dict()
        if self._rename_duplicate_legacy_instances(playlist_snapshot):
            playlist_manager = PlaylistManager.from_dict(playlist_snapshot)
        return playlist_manager

    @staticmethod
    def _rename_duplicate_legacy_instances(playlist_config):
        """Migrate ambiguous legacy names without dropping either instance."""

        playlists = playlist_config.get("playlists", [])
        reserved = {
            (instance.get("plugin_id"), instance.get("name"))
            for playlist in playlists
            for instance in playlist.get("plugins", [])
        }
        used = set()
        renamed = False
        for playlist in playlists:
            for instance in playlist.get("plugins", []):
                plugin_id = instance.get("plugin_id")
                original_name = instance.get("name")
                identity = (plugin_id, original_name)
                if identity not in used:
                    used.add(identity)
                    continue

                uuid_suffix = str(instance.get("instance_uuid", "instance"))
                uuid_suffix = uuid_suffix.replace("-", "")[:8] or "instance"
                migrated_name = f"{original_name} ({uuid_suffix})"
                sequence = 2
                candidate_identity = (plugin_id, migrated_name)
                while candidate_identity in reserved or candidate_identity in used:
                    migrated_name = f"{original_name} ({uuid_suffix}-{sequence})"
                    candidate_identity = (plugin_id, migrated_name)
                    sequence += 1
                instance["name"] = migrated_name
                used.add(candidate_identity)
                renamed = True
                logger.warning(
                    "Migrated duplicate legacy plugin identity '%s/%s' in playlist "
                    "'%s' to '%s'; instance UUID and settings were preserved.",
                    plugin_id,
                    original_name,
                    playlist.get("name"),
                    migrated_name,
                )
        return renamed

    def load_refresh_info(self):
        """Loads the refresh information from the config."""
        return RefreshInfo.from_dict(self.get_config("refresh_info", default={}))

    def get_playlist_manager(self):
        """Returns the playlist manager."""
        return self.playlist_manager

    def get_refresh_info(self):
        """Returns the refresh information."""
        return self.refresh_info
