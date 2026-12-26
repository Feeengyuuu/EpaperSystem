"""Bounded provider-free presentation bank for Magazine Covers."""

from __future__ import annotations

import json
import ipaddress
import os
import random
import secrets
import shutil
import stat
import tempfile
import zipfile
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from PIL import Image, ImageOps

from plugins.daily_art.presentation_bank import (
    _atomic_write_bounded_json,
    _is_link_like,
    _path_exists_no_follow,
    _validate_fallback_directory_chain,
    read_bounded_json_object,
)
from utils.atomic_file import atomic_write_bytes, fsync_directory
from utils.cache_manager import touch_in_use
from utils.safe_image import ImageLimitError, ImageLimits, safe_open_image
from plugins.base_plugin import presentation_bank_kit as kit
from plugins.magazine_covers.issue_dates import issue_dating, temporal_class
from plugins.magazine_covers.text_page import looks_like_text_page


SCHEMA_VERSION = 1
READY_TARGET = 36
REFILL_THRESHOLD = 12
UNSEEN_REFILL_THRESHOLD = 12
MAX_PROFILES = 64
MAX_RECORDS_PER_PROFILE = READY_TARGET
MAX_SEEN_SOURCES = 5000
MAX_DATE_BUCKETS = 366
MAX_STATE_BYTES = 4 * 1024 * 1024
MEDIA_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
MEDIA_MAX_FILES = 48
MEDIA_MAX_BYTES = 128 * 1024 * 1024
GLOBAL_MEDIA_ROOT_MAX_BYTES = 512 * 1024 * 1024
MEDIA_MAX_OBJECT_BYTES = 16 * 1024 * 1024
MEDIA_MAX_DIMENSION = 8192
MEDIA_MAX_PIXELS = 32_000_000
MEDIA_IMAGE_LIMITS = ImageLimits(
    max_bytes=MEDIA_MAX_OBJECT_BYTES,
    max_width=MEDIA_MAX_DIMENSION,
    max_height=MEDIA_MAX_DIMENSION,
    max_pixels=MEDIA_MAX_PIXELS,
    allowed_formats=frozenset({"PNG"}),
)
COVER_FRESH_SECONDS = 20 * 60 * 60
HISTORICAL_FRESH_SECONDS = 30 * 24 * 60 * 60
SELECTION_TIME_BAG_SIZE = 15
EPOCH_RECENT_GUARD_SIZE = 12
# Unseen covers without a featured one among them join the next round when fewer than this are
# left; more than that are shown first, or a rare featured cover would keep starting new rounds.
EPOCH_TAIL_SIZE = 6
PERCEPTUAL_HASH_HAMMING_THRESHOLD = 6
MAGAZINE_CATEGORIES = (
    "art_design",
    "sports",
    "news_politics",
    "fashion_culture",
    "science_nature",
    "entertainment_music",
    "adult",
    "general_history",
)
_MAGAZINE_CATEGORY_SET = frozenset(MAGAZINE_CATEGORIES)
# Sources whose scan turned out to be a page of type, kept beside the profiles (the verdict is
# about the picture, so every instance shares it): {source id: when it was found}. A source
# listed here is not downloaded again until its entry is this old, the time an archive cover
# stays in the bank before it is fetched afresh; the oldest entries give way past the limit.
TEXT_PAGE_SOURCES_KEY = "text_page_sources"
TEXT_PAGE_SOURCE_LIMIT = 64
TEXT_PAGE_SOURCE_SECONDS = HISTORICAL_FRESH_SECONDS
TEXT_PAGE_SOURCE_ID_MAX_CHARS = 1000
_HEX = frozenset("0123456789abcdef")
# Stored covers this process has verified (payload hash, decode, dimensions), shared by every bank
# built here; room for the files of several media folders.
_DECODED_MEDIA = kit.DecodedMediaMemo(4 * MEDIA_MAX_FILES)
_LEGACY_COVER_ID_PREFIX = "__inkypi_legacy_record_key__:"
_PROFILE_KEYS = {
    "profile_fingerprint",
    "settings_fingerprint",
    "settings_key",
    "instance_uuid",
    "date_key",
    "date_buckets",
    "records",
    "current_selection",
    "pending_selection",
    "last_applied_origin_commit_id",
    "last_applied_request_id",
    "refill_in_progress",
    "hydration_cursor",
    "library_refreshed_at",
    "library_last_attempt_at",
    "last_provider_status",
    "library_pool_key",
    "library_scan_source_ids",
    "library_scan_started_at",
    "category_bags",
    "selection_time_bag",
    "selection_time_bag_cursor",
    "selection_time_bag_historical_percent",
    "selection_epoch",
    "epoch_seen_cover_ids",
    "epoch_guard_cover_ids",
    "recent_cover_ids",
    "current_selection_committed_at",
    "committed_selection_record_keys",
    "last_used_at",
}


class ProtectedMediaStore:
    """Bounded media namespace whose protected objects are never LRU victims."""

    def __init__(self, root, *, protected_keys_provider, global_root):
        self.root = Path(os.path.abspath(os.fspath(root)))
        self.global_root = Path(os.path.abspath(os.fspath(global_root)))
        self._protected_keys_provider = protected_keys_provider

    def path(self, key, *, suffix=".png"):
        self._validate_identity(key, suffix)
        return self.root / f"{key}{suffix}"

    def get_bytes(self, key, *, suffix=".png"):
        target = self.path(key, suffix=suffix)
        try:
            _validate_fallback_directory_chain(self.root, create=False)
            info = target.lstat()
        except FileNotFoundError:
            return None
        except (OSError, RuntimeError) as exc:
            raise RuntimeError("Magazine media path could not be inspected safely") from exc
        if _is_link_like(info) or not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Magazine media path is unsafe")
        if info.st_size <= 0 or info.st_size > MEDIA_MAX_OBJECT_BYTES:
            raise RuntimeError("Magazine media exceeds its object budget")
        try:
            payload = target.read_bytes()
        except OSError as exc:
            raise RuntimeError("Magazine media could not be read safely") from exc
        if len(payload) != info.st_size or not payload:
            raise RuntimeError("Magazine media changed during read")
        return payload

    def put_bytes(self, key, payload, *, suffix=".png"):
        target = self.path(key, suffix=suffix)
        if not isinstance(payload, bytes) or not payload:
            raise RuntimeError("Magazine media payload is empty")
        if len(payload) > MEDIA_MAX_OBJECT_BYTES:
            raise RuntimeError("Magazine media exceeds its object budget")
        try:
            _validate_fallback_directory_chain(self.root, create=True)
            _validate_fallback_directory_chain(self.global_root, create=False)
            existing = self._namespace_entries()
            target_entry = next((entry for entry in existing if entry["path"] == target), None)
            old_size = target_entry["size"] if target_entry is not None else 0
            victims = self._admission_victims(existing, key, old_size, len(payload))
            self._transactional_publish(target, payload, victims, target_entry)
        except RuntimeError:
            raise
        except OSError as exc:
            raise RuntimeError("Magazine media could not be admitted safely") from exc
        return target

    def _admission_victims(self, entries, target_key, old_size, incoming_size):
        protected = set(self._protected_keys_provider() or ())
        candidates = sorted(
            (
                entry
                for entry in entries
                if entry["media_key"] not in protected and entry["media_key"] != target_key
            ),
            key=lambda entry: (entry["mtime"], entry["path"].name),
        )
        namespace_count = len(entries) + (0 if old_size else 1)
        namespace_bytes = sum(entry["size"] for entry in entries) - old_size + incoming_size
        global_bytes = self._global_regular_file_bytes() - old_size + incoming_size
        now = datetime.now(timezone.utc).timestamp()
        victims = []

        for entry in candidates:
            expired = now - entry["mtime"] > MEDIA_MAX_AGE_SECONDS
            over_budget = (
                namespace_count > MEDIA_MAX_FILES
                or namespace_bytes > MEDIA_MAX_BYTES
                or global_bytes > GLOBAL_MEDIA_ROOT_MAX_BYTES
            )
            if not expired and not over_budget:
                continue
            victims.append(entry)
            namespace_count -= 1
            namespace_bytes -= entry["size"]
            global_bytes -= entry["size"]

        if (
            namespace_count > MEDIA_MAX_FILES
            or namespace_bytes > MEDIA_MAX_BYTES
            or global_bytes > GLOBAL_MEDIA_ROOT_MAX_BYTES
        ):
            raise RuntimeError("Magazine protected media leaves no bounded admission capacity")
        return victims

    def _transactional_publish(self, target, payload, victims, target_entry):
        quarantine = self.global_root / f".magazine-admission-{secrets.token_hex(12)}"
        stage = quarantine / "incoming.bin"
        archive = quarantine / "rollback.zip"
        deleted = []
        published = False
        try:
            quarantine.mkdir(mode=0o700)
            atomic_write_bytes(stage, payload, mode=0o600)
            self._write_rollback_archive(archive, victims, target_entry)
            for entry in victims:
                self._require_unchanged_regular(entry)
                entry["path"].unlink()
                deleted.append(entry)
            os.replace(stage, target)
            published = True
            fsync_directory(self.root)
            archive.unlink()
        except Exception as exc:
            rollback_errors = []
            if published:
                try:
                    if target_entry is None:
                        target.unlink(missing_ok=True)
                    else:
                        self._restore_archive_entry(archive, "target", target_entry)
                except Exception as rollback_error:
                    rollback_errors.append(rollback_error)
            for index, entry in enumerate(victims):
                if entry in deleted:
                    try:
                        self._restore_archive_entry(archive, f"victim-{index}", entry)
                    except Exception as rollback_error:
                        rollback_errors.append(rollback_error)
            self._cleanup_quarantine(quarantine, rollback_errors)
            failure = RuntimeError("Magazine media admission could not complete atomically")
            for rollback_error in rollback_errors:
                failure.add_note(f"rollback failed: {type(rollback_error).__name__}")
            raise failure from exc
        self._cleanup_quarantine(quarantine, [])

    def _write_rollback_archive(self, archive, victims, target_entry):
        with zipfile.ZipFile(archive, mode="x", compression=zipfile.ZIP_STORED) as bundle:
            for index, entry in enumerate(victims):
                self._require_unchanged_regular(entry)
                bundle.write(entry["path"], arcname=f"victim-{index}")
            if target_entry is not None:
                self._require_unchanged_regular(target_entry)
                bundle.write(target_entry["path"], arcname="target")
        with archive.open("ab") as stream:
            os.fsync(stream.fileno())

    def _restore_archive_entry(self, archive, archive_name, entry):
        temp_path = None
        with zipfile.ZipFile(archive, mode="r") as bundle:
            with bundle.open(archive_name, mode="r") as source:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    delete=False,
                    dir=self.root,
                    prefix=".magazine-restore-",
                    suffix=".tmp",
                ) as destination:
                    temp_path = Path(destination.name)
                    shutil.copyfileobj(source, destination, length=64 * 1024)
                    destination.flush()
                    os.fsync(destination.fileno())
        try:
            os.chmod(temp_path, entry["mode"])
            os.replace(temp_path, entry["path"])
            temp_path = None
            os.utime(
                entry["path"],
                ns=(entry["atime_ns"], entry["mtime_ns"]),
            )
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def _require_unchanged_regular(self, entry):
        try:
            current = entry["path"].lstat()
        except OSError as exc:
            raise RuntimeError("Magazine media victim disappeared before admission") from exc
        if (
            _is_link_like(current)
            or not stat.S_ISREG(current.st_mode)
            or current.st_dev != entry["dev"]
            or current.st_ino != entry["ino"]
            or current.st_size != entry["size"]
            or current.st_mtime_ns != entry["mtime_ns"]
        ):
            raise RuntimeError("Magazine media victim changed before admission")

    @staticmethod
    def _cleanup_quarantine(quarantine, errors):
        try:
            shutil.rmtree(quarantine)
        except FileNotFoundError:
            return
        except OSError as exc:
            errors.append(exc)

    def _namespace_entries(self):
        entries = []
        try:
            children = list(self.root.iterdir())
        except OSError as exc:
            raise RuntimeError("Magazine media namespace could not be enumerated") from exc
        for child in children:
            try:
                info = child.lstat()
            except FileNotFoundError:
                continue
            if _is_link_like(info):
                raise RuntimeError("Magazine media namespace contains an unsafe link")
            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError("Magazine media namespace contains a special entry")
            key = child.stem if child.suffix == ".png" and _valid_hash(child.stem) else None
            entries.append(
                {
                    "media_key": key,
                    "path": child,
                    "size": info.st_size,
                    "mtime": info.st_mtime,
                    "mtime_ns": info.st_mtime_ns,
                    "atime_ns": info.st_atime_ns,
                    "mode": stat.S_IMODE(info.st_mode),
                    "dev": info.st_dev,
                    "ino": info.st_ino,
                }
            )
        return entries

    def _global_regular_file_bytes(self):
        total = 0
        pending = [self.global_root]
        while pending:
            directory = pending.pop()
            try:
                children = list(directory.iterdir())
            except OSError as exc:
                raise RuntimeError("Magazine global media root could not be enumerated") from exc
            for child in children:
                try:
                    info = child.lstat()
                except FileNotFoundError:
                    continue
                if _is_link_like(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    pending.append(child)
                elif stat.S_ISREG(info.st_mode):
                    total += info.st_size
                    if total > GLOBAL_MEDIA_ROOT_MAX_BYTES + MEDIA_MAX_OBJECT_BYTES:
                        return total
        return total

    @staticmethod
    def _validate_identity(key, suffix):
        if not _valid_hash(key) or suffix != ".png":
            raise RuntimeError("Magazine media identity is invalid")


def settings_key(settings, sources):
    settings = settings or {}
    content_mode = str(settings.get("contentMode") or "comprehensive").strip().lower()
    if content_mode not in {"comprehensive", "latest"}:
        content_mode = "comprehensive"
    include_adult_value = settings.get("includeAdult")
    include_adult = (
        True
        if include_adult_value is None or str(include_adult_value).strip() == ""
        else _enabled(include_adult_value, default=True)
    )
    payload = {
        "sources": [
            {
                "name": str(source.get("name") or "").strip(),
                "url": _normalize_public_url(source.get("url")),
            }
            for source in sources
        ],
        "rotation_mode": str(settings.get("rotationMode") or "random").strip().lower(),
        "fit_mode": str(settings.get("fitMode") or "triptych").strip().lower(),
        "background_color": str(settings.get("backgroundColor") or "white").strip().lower(),
        "background_style": str(settings.get("backgroundStyle") or "blur").strip().lower(),
        "show_source_label": _enabled(settings.get("showSourceLabel"), default=True),
        "daily_library_mode": _enabled(settings.get("dailyLibraryMode"), default=True),
        "library_refresh_hours": _library_refresh_hours(settings.get("libraryRefreshHours")),
        "content_mode": content_mode,
        "categories": _settings_categories(settings.get("categories")),
        "include_adult": include_adult,
        "history_start_year": _settings_history_start_year(
            settings.get("historyStartYear")
        ),
        "historical_percent": _historical_percent(
            settings.get("historicalPercent")
        ),
        "overlay_mode": _settings_overlay_mode(settings.get("overlayMode")),
    }
    return _json_hash(payload)


def settings_fingerprint(settings, sources, dimensions, date_key):
    # The date is presentation metadata, not a pixel-affecting setting. Keeping
    # it out of the profile identity lets a warm shuffle round survive midnight
    # and process restarts while freshness is still enforced per record.
    del date_key
    return _json_hash(
        {
            "settings_key": settings_key(settings, sources),
            "dimensions": [int(dimensions[0]), int(dimensions[1])],
        }
    )


instance_profile_fingerprint = kit.instance_profile_fingerprint


_json_hash = kit.json_hash


def _record_content_id(record):
    content_hash = record.get("content_hash")
    if _valid_hash(content_hash):
        return f"content:{content_hash}"
    record_key = record.get("record_key")
    if _valid_hash(record_key):
        return f"record:{record_key}"
    raise RuntimeError("Magazine cover has no stable display identity")


def _record_key_for_cover_id(cover_id):
    normalized = str(cover_id or "").strip()
    if not normalized:
        raise RuntimeError("Magazine cover identity is missing")
    if normalized.startswith(_LEGACY_COVER_ID_PREFIX):
        legacy_record_key = normalized.removeprefix(_LEGACY_COVER_ID_PREFIX)
        if _valid_hash(legacy_record_key):
            return legacy_record_key
    return sha256(
        b"magazine-cover-record-v2\0" + normalized.encode("utf-8")
    ).hexdigest()


def _unique_content_records(records):
    unique = []
    content_ids = set()
    cover_ids = set()
    perceptual_hashes = []
    for record in records:
        content_id = _record_content_id(record)
        cover_id = str(record.get("cover_id") or "")
        perceptual_hash = _normalize_perceptual_hash(record.get("perceptual_hash"))
        if (
            content_id in content_ids
            or (cover_id and cover_id in cover_ids)
            or (
                perceptual_hash
                and any(
                    _perceptual_hash_distance(perceptual_hash, existing)
                    <= PERCEPTUAL_HASH_HAMMING_THRESHOLD
                    for existing in perceptual_hashes
                )
            )
        ):
            continue
        content_ids.add(content_id)
        if cover_id:
            cover_ids.add(cover_id)
        if perceptual_hash:
            perceptual_hashes.append(perceptual_hash)
        unique.append(record)
    return unique


class MagazinePresentationBank(kit.SelectionBookkeeping):
    """Own normalized covers and media partitioned by trusted instance."""

    def __init__(
        self,
        state_path,
        media_dir,
        *,
        fingerprint,
        base_fingerprint,
        profile_settings_key,
        instance_uuid,
        date_key,
    ):
        self.state_path = Path(state_path)
        self.media_dir = Path(media_dir)
        self.fingerprint = fingerprint
        self.base_fingerprint = base_fingerprint
        self.profile_settings_key = profile_settings_key
        self.instance_uuid = instance_uuid
        self.date_key = date_key
        self._loaded_document = None
        self.media = ProtectedMediaStore(
            self.media_dir,
            protected_keys_provider=self._protected_media_keys,
            global_root=self.media_dir.parent,
        )

    @classmethod
    def from_profile(cls, state_path, media_dir, fingerprint, profile):
        return cls(
            state_path,
            media_dir,
            fingerprint=fingerprint,
            base_fingerprint=profile.get("settings_fingerprint"),
            profile_settings_key=profile.get("settings_key"),
            instance_uuid=profile.get("instance_uuid"),
            date_key=profile.get("date_key"),
        )

    def load_for_data(self):
        document = self._migrate_document(self._read_document())
        self._loaded_document = deepcopy(document)
        profiles = document["profiles"]
        profile = profiles.get(self.fingerprint)
        if not isinstance(profile, dict):
            profile = self._adopt_compatible_instance_profile(document)
            if profile is None:
                self._make_profile_room(document, required_slots=1)
                profile = self._empty_profile(document.get("date_buckets"))
                profiles[self.fingerprint] = profile
        else:
            profile = self._normalize_profile(profile, document.get("date_buckets"))
            profiles[self.fingerprint] = profile
            self._make_profile_room(document, required_slots=0)
        document["instance_profiles"][self.instance_uuid] = self.fingerprint
        document["active_fingerprint"] = self.fingerprint
        profile["last_used_at"] = _utc_now()
        self._loaded_document = deepcopy(document)
        return document, profile

    def load_warm(self):
        document = self._migrate_document(self._read_document())
        self._loaded_document = deepcopy(document)
        migrated_profile = None
        if self.fingerprint not in document["profiles"]:
            migrated_profile = self._adopt_compatible_instance_profile(document)
        fingerprint = document["instance_profiles"].get(self.instance_uuid)
        if fingerprint != self.fingerprint:
            raise RuntimeError("Magazine presentation bank is cold for this plugin instance")
        profile = document["profiles"].get(fingerprint)
        if not isinstance(profile, dict):
            raise RuntimeError("Magazine presentation bank is cold for these settings")
        source_profile = deepcopy(profile)
        profile = self._normalize_profile(profile, document.get("date_buckets"))
        profile_changed = profile != source_profile
        if profile["profile_fingerprint"] != self.fingerprint:
            raise RuntimeError("Magazine presentation bank fingerprint does not match")
        profile["last_used_at"] = _utc_now()
        document["profiles"][self.fingerprint] = profile
        self._make_profile_room(document, required_slots=0)
        if migrated_profile is not None or profile_changed:
            self.save(document)
        else:
            self._loaded_document = deepcopy(document)
        return document, profile

    def load_receipt_profile(self, request_id):
        document = self._migrate_document(self._read_document())
        self._loaded_document = deepcopy(document)
        profile = document["profiles"].get(self.fingerprint)
        if not isinstance(profile, dict):
            raise RuntimeError("Magazine receipt profile is unavailable")
        profile = self._normalize_profile(profile, document.get("date_buckets"))
        pending = profile.get("pending_selection")
        if not isinstance(pending, dict) or pending.get("request_id") != request_id:
            raise RuntimeError("Magazine receipt no longer matches a pending selection")
        document["profiles"][self.fingerprint] = profile
        self._loaded_document = deepcopy(document)
        return document, profile

    def save(self, document):
        document["presentation_schema_version"] = SCHEMA_VERSION
        validate_state_payload_size(document)
        _atomic_write_bounded_json(self.state_path, document)
        self._loaded_document = deepcopy(document)

    def ready_records(self, profile, *, prune, now=None):
        ready = []
        survivors = []
        protected = self._protected_record_keys(profile)
        now = _coerce_datetime(now) or datetime.now(timezone.utc)
        for record in profile["records"]:
            try:
                self.check_media(record, now=now)
            except RuntimeError:
                if record["record_key"] in protected:
                    survivors.append(record)
                continue
            survivors.append(record)
            if self.record_provenance(record, now=now) != "stale_cache":
                ready.append(record)
        if prune and len(survivors) != len(profile["records"]):
            profile["records"] = survivors[-MAX_RECORDS_PER_PROFILE:]
        return ready

    def protected_records(self, profile):
        records = {record["record_key"]: record for record in profile["records"]}
        protected = []
        seen = set()
        for name in ("current_selection", "pending_selection"):
            selection = profile.get(name)
            if not isinstance(selection, dict):
                continue
            for record_key in selection.get("record_keys", []):
                record = records.get(record_key)
                if record is None:
                    raise RuntimeError("Magazine protected cover metadata is missing")
                if record_key not in seen:
                    seen.add(record_key)
                    protected.append(record)
        return protected

    def ingest(self, profile, source, cover, image, *, fetched_at=None):
        normalized = self.normalize_cover(source, cover)
        normalized_image = self._normalize_media_image(image)
        normalized["perceptual_hash"] = _perceptual_hash(normalized_image)
        if isinstance(cover.get("text_page"), bool):
            # The fetch already judged this picture; the bank need not decode it again to ask.
            normalized["text_page"] = cover["text_page"]
        output = BytesIO()
        normalized_image.save(output, format="PNG", compress_level=6)
        payload = output.getvalue()
        if not payload or len(payload) > MEDIA_MAX_OBJECT_BYTES:
            raise RuntimeError("Magazine cover media exceeds its object budget")
        content_hash = sha256(payload).hexdigest()
        records = list(profile["records"])
        cover_match_index = next(
            (
                index
                for index, candidate in enumerate(records)
                if candidate.get("cover_id") == normalized["cover_id"]
            ),
            None,
        )
        if cover_match_index is not None:
            candidate = records[cover_match_index]
            if candidate.get("content_hash") == content_hash:
                refreshed = {
                    **candidate,
                    **normalized,
                    "record_key": candidate["record_key"],
                    "media_key": candidate["media_key"],
                    "content_hash": content_hash,
                    "width": normalized_image.width,
                    "height": normalized_image.height,
                    "fetched_at": _iso_datetime(fetched_at),
                    "date_key": self.date_key,
                }
                cover_updated = False
            else:
                media_key = content_hash
                self.media.put_bytes(media_key, payload, suffix=".png")
                refreshed = {
                    **candidate,
                    **normalized,
                    "record_key": candidate["record_key"],
                    "media_key": media_key,
                    "content_hash": content_hash,
                    "width": normalized_image.width,
                    "height": normalized_image.height,
                    "fetched_at": _iso_datetime(fetched_at),
                    "date_key": self.date_key,
                }
                if "text_page" not in normalized:
                    # The verdict was about the picture this one replaces.
                    refreshed.pop("text_page", None)
                cover_updated = True
            records[cover_match_index] = refreshed
            profile["records"] = records
            return {
                **refreshed,
                "_content_duplicate": False,
                "_cover_duplicate": not cover_updated,
                "_cover_updated": cover_updated,
                "_perceptual_duplicate": False,
            }
        for index, candidate in enumerate(records):
            duplicate_kind = None
            if candidate.get("content_hash") == content_hash:
                duplicate_kind = "content"
            elif (
                normalized["perceptual_hash"]
                and _perceptual_hash_distance(
                    candidate.get("perceptual_hash"),
                    normalized["perceptual_hash"],
                )
                <= PERCEPTUAL_HASH_HAMMING_THRESHOLD
            ):
                duplicate_kind = "perceptual"
            if duplicate_kind is not None:
                refreshed = {
                    **candidate,
                    "fetched_at": _iso_datetime(fetched_at),
                    "date_key": self.date_key,
                }
                records[index] = refreshed
                profile["records"] = records
                return {
                    **refreshed,
                    "_content_duplicate": duplicate_kind == "content",
                    "_cover_duplicate": False,
                    "_cover_updated": False,
                    "_perceptual_duplicate": duplicate_kind == "perceptual",
                }
        media_key = content_hash
        self.media.put_bytes(media_key, payload, suffix=".png")
        record_key = _record_key_for_cover_id(normalized["cover_id"])
        record = {
            **normalized,
            "record_key": record_key,
            "media_key": media_key,
            "content_hash": content_hash,
            "width": normalized_image.width,
            "height": normalized_image.height,
            "fetched_at": _iso_datetime(fetched_at),
            "date_key": self.date_key,
        }
        protected = self._protected_record_keys(profile)
        for index, candidate in enumerate(records):
            if candidate.get("record_key") == record_key:
                records[index] = record
                break
        else:
            records.append(record)
        while len(records) > MAX_RECORDS_PER_PROFILE:
            victim = next(
                (
                    index
                    for index, candidate in enumerate(records)
                    if candidate.get("record_key") not in protected
                    and candidate.get("record_key") != record_key
                ),
                None,
            )
            if victim is None:
                raise RuntimeError("Magazine protected cover metadata fills the record budget")
            records.pop(victim)
        profile["records"] = records
        return record

    def recover_media(self, profile, record, image, *, recovered_at=None):
        self.normalize_cover(record, record)
        normalized_image = self._normalize_media_image(image)
        output = BytesIO()
        normalized_image.save(output, format="PNG", compress_level=6)
        payload = output.getvalue()
        if not payload or len(payload) > MEDIA_MAX_OBJECT_BYTES:
            raise RuntimeError("Magazine recovered media exceeds its object budget")
        content_hash = sha256(payload).hexdigest()
        media_key = content_hash
        self.media.put_bytes(media_key, payload, suffix=".png")
        updated = {
            **record,
            "media_key": media_key,
            "content_hash": content_hash,
            "perceptual_hash": _perceptual_hash(normalized_image),
            "width": normalized_image.width,
            "height": normalized_image.height,
            "media_recovered_at": _iso_datetime(recovered_at),
        }
        # A verdict belongs to the picture it was read from; the restored one is judged anew.
        updated.pop("text_page", None)
        for index, candidate in enumerate(profile["records"]):
            if candidate.get("record_key") == record.get("record_key"):
                profile["records"][index] = updated
                return updated
        raise RuntimeError("Magazine protected cover metadata disappeared during recovery")

    def judge_text_pages(self, profile, *, providers, now=None):
        """Record, for each cover not yet judged, whether it is a page of type; how many were judged.

        Only covers from ``providers`` are judged. The verdict is kept on the record as
        ``text_page`` (absent: not judged yet, as in a bank written before the check existed),
        so each stored picture is decoded for this once. A picture that cannot be read stays
        unjudged.
        """
        judged = 0
        for record in profile["records"]:
            if isinstance(record.get("text_page"), bool) or record.get("provider") not in providers:
                continue
            try:
                image = self.load_media(record, now=now)
            except RuntimeError:
                continue
            record["text_page"] = looks_like_text_page(image)
            judged += 1
        return judged

    def drop_text_pages(self, profile):
        """Take the pages of type out of the bank; the records removed.

        A page on screen or about to be (the current or pending selection) stays.
        """
        protected = self._protected_record_keys(profile)
        dropped = [
            record
            for record in profile["records"]
            if record.get("text_page") is True and record["record_key"] not in protected
        ]
        if dropped:
            dropped_keys = {record["record_key"] for record in dropped}
            profile["records"] = [
                record for record in profile["records"] if record["record_key"] not in dropped_keys
            ]
        return dropped

    def text_page_sources(self, document, *, now=None):
        """The ids of the sources known to give a page of type; entries past their time are forgotten."""
        entries = _bounded_text_page_sources(document.get(TEXT_PAGE_SOURCES_KEY), now=now)
        if entries or TEXT_PAGE_SOURCES_KEY in document:
            document[TEXT_PAGE_SOURCES_KEY] = entries
        return set(entries)

    def remember_text_page_source(self, document, source_id, *, now=None):
        """Note that ``source_id`` gave a page of type, so that it is not downloaded again for a while."""
        if not isinstance(source_id, str) or not 0 < len(source_id) <= TEXT_PAGE_SOURCE_ID_MAX_CHARS:
            return
        entries = document.get(TEXT_PAGE_SOURCES_KEY)
        entries = dict(entries) if isinstance(entries, dict) else {}
        entries[source_id] = _iso_datetime(now)
        document[TEXT_PAGE_SOURCES_KEY] = _bounded_text_page_sources(entries, now=now)

    def normalize_cover(self, source, cover):
        if not isinstance(source, dict) or not isinstance(cover, dict):
            raise RuntimeError("Magazine cover metadata is invalid")
        source_name = str(source.get("name") or cover.get("source_name") or "").strip()[:200]
        source_url = _normalize_public_url(source.get("url") or cover.get("source_url"))
        image_url = _normalize_public_url(cover.get("image_url") or cover.get("cover_url"))
        page_url = _normalize_public_url(
            cover.get("page_url") or cover.get("record_url") or source_url
        )
        if not source_name or not source_url or not image_url:
            raise RuntimeError("Magazine cover source metadata is incomplete")
        supplied_source_id = _normalize_optional_text(
            source.get("source_id") or cover.get("source_id"),
            field_name="source_id",
            max_chars=800,
        )
        source_id = supplied_source_id or f"{source_name}|{source_url}"
        publication = str(cover.get("publication") or source.get("publication") or source_name).strip()[:200]
        supplied_cover_id = _normalize_optional_text(
            cover.get("cover_id") or cover.get("issue_id"),
            field_name="cover_id",
            max_chars=300,
        )
        cover_id = supplied_cover_id or sha256(
            f"{source_id}\0{image_url}".encode("utf-8")
        ).hexdigest()
        category = _normalize_category(cover.get("category") or source.get("category"))
        adult = _normalize_optional_bool(
            cover.get("adult", source.get("adult")),
            field_name="adult",
            default=False,
        ) or category == "adult"
        provider = _normalize_optional_text(
            cover.get("provider") or source.get("provider"),
            field_name="provider",
            max_chars=64,
        ).lower()
        title = str(cover.get("title") or cover.get("issue_title") or source_name).strip()[:600]
        kept_year = _normalize_optional_year(cover.get("year", source.get("year")))
        # A record kept by an earlier release can hold an upload time as its issue date.
        issue_date, year = issue_dating(
            provider,
            _normalize_optional_text(
                cover.get("issue_date") or source.get("issue_date"),
                field_name="issue_date",
                max_chars=128,
            ),
            kept_year,
            title,
        )
        shelf = _normalize_temporal_class(
            cover.get("temporal_class") or source.get("temporal_class")
        )
        return {
            "source_id": source_id,
            "source_name": source_name,
            "source_url": source_url,
            "image_url": image_url,
            "page_url": page_url,
            "title": title,
            "publication": publication or source_name,
            "cover_id": cover_id,
            "category": category,
            "temporal_class": shelf if year == kept_year else temporal_class(year),
            "curation_tier": _normalize_curation_tier(
                cover.get("curation_tier") or source.get("curation_tier")
            ),
            "perceptual_hash": _normalize_perceptual_hash(cover.get("perceptual_hash")),
            "provider": provider,
            "provider_record_id": _normalize_optional_text(
                cover.get("provider_record_id")
                or cover.get("source_record_id")
                or source.get("provider_record_id")
                or source.get("source_record_id"),
                field_name="provider_record_id",
                max_chars=512,
            ),
            "issue": _normalize_optional_text(
                cover.get("issue") or source.get("issue"),
                field_name="issue",
                max_chars=512,
            ),
            "issue_date": issue_date,
            "year": year,
            "price": _normalize_optional_text(cover.get("price"), field_name="price", max_chars=16),
            "adult": adult,
            "rights": _normalize_optional_text(
                cover.get("rights") or source.get("rights"),
                field_name="rights",
                max_chars=4096,
            ),
            "rights_uri": _normalize_public_url(
                cover.get("rights_uri") or source.get("rights_uri")
            ),
            "attribution": _normalize_optional_text(
                cover.get("attribution") or source.get("attribution"),
                field_name="attribution",
                max_chars=4096,
            ),
            "personal_use_only": _normalize_optional_bool(
                cover.get("personal_use_only", source.get("personal_use_only")),
                field_name="personal_use_only",
                default=False,
            ),
        }

    def choose_selection(
        self,
        profile,
        ready,
        fit_mode,
        rotation_mode="random",
        *,
        selection_hold_hours=None,
        hold_hours=None,
        historical_percent=80,
        now=None,
    ):
        if not ready:
            raise RuntimeError("Magazine presentation bank has no fresh cover records")
        hold_seconds = _selection_hold_seconds(
            selection_hold_hours
            if selection_hold_hours is not None
            else hold_hours
        )
        now_value = _coerce_datetime(now) or datetime.now(timezone.utc)
        current = profile.get("current_selection")
        ready_keys = {record.get("record_key") for record in ready}
        if self._selection_hold_active(
            profile,
            current,
            ready_keys,
            hold_seconds=hold_seconds,
            now=now_value,
        ):
            return deepcopy(current)

        slot_percent = _historical_percent(historical_percent)
        count = 3 if str(fit_mode).lower() in {"triptych", "three_covers", "gallery"} else 1
        comprehensive_triptych = count == 3 and hold_seconds > 0
        if comprehensive_triptych and len(ready) < 3:
            count = 1
        strict_editorial = comprehensive_triptych and len(ready) >= 3
        working = deepcopy(profile)
        candidates = self._unseen_ready_records(
            profile,
            ready,
            block_pending=False,
        )
        reset_seen = False
        epoch_bridge = None
        tail_candidates = list(candidates)
        tail_has_editorial_group = bool(
            _assemble_available_editorial_groups(
                tail_candidates,
                max_groups=1,
            )
        )
        needs_new_epoch = not candidates or (
            strict_editorial
            and not tail_has_editorial_group
            and len(tail_candidates) < EPOCH_TAIL_SIZE
        )
        if needs_new_epoch:
            candidates = self._new_epoch_candidates(profile, ready, fit_mode=fit_mode)
            reset_seen = True
            working["selection_time_bag"] = []
            working["selection_time_bag_cursor"] = 0
            working["selection_time_bag_historical_percent"] = None
            working["category_bags"] = {
                category: [] for category in MAGAZINE_CATEGORIES
            }
            if strict_editorial and tail_candidates:
                epoch_bridge = _assemble_epoch_bridge_editorial_group(
                    tail_candidates,
                    candidates,
                )
        if epoch_bridge:
            chosen = epoch_bridge
            working["selection_time_bag"] = [
                record["cover_id"] for record in chosen
            ]
            working["selection_time_bag_cursor"] = len(chosen)
            working["selection_time_bag_historical_percent"] = slot_percent
        else:
            try:
                chosen = self._take_from_selection_time_bag(
                    working,
                    candidates,
                    ready=ready,
                    count=count,
                    rotation_mode=rotation_mode,
                    historical_percent=slot_percent,
                    strict_editorial=strict_editorial,
                )
            except RuntimeError:
                if not strict_editorial:
                    raise
                chosen = []
        if strict_editorial and not _triptych_group_is_compliant(chosen):
            # One featured cover beside two discoveries is the mix the page prefers, not a
            # condition for changing it: without a featured cover to spare, any three do.
            working, chosen, reset_seen = self._any_triptych(
                profile,
                ready,
                tail_candidates,
                rotation_mode=rotation_mode,
                historical_percent=slot_percent,
            )
            if not chosen:
                held = self._committed_current(profile, ready)
                if held is not None:
                    return held
        if not chosen:
            raise RuntimeError("Magazine presentation bank could not choose a cover")
        return {
            "record_keys": [record["record_key"] for record in chosen],
            "request_id": None,
            "date_key": self.date_key,
            "layout": "triptych" if len(chosen) > 1 else "single",
            "reset_seen": reset_seen,
            "rotation_state": self._rotation_state(working),
        }

    def _any_triptych(
        self,
        profile,
        ready,
        unseen,
        *,
        rotation_mode,
        historical_percent,
    ):
        """Three covers whatever their tier: unseen ones, else ones not shown lately, else any
        not on screen. Returns the rotation state after them, the covers (none when the bank
        holds fewer than three others) and whether a new round of the bank begins."""
        working = deepcopy(profile)
        candidates = unseen
        reset_seen = len(candidates) < 3
        if reset_seen:
            candidates = self._new_epoch_candidates(profile, ready, fit_mode="triptych")
            if len(candidates) < 3:
                current_keys = set((profile.get("current_selection") or {}).get("record_keys", []))
                candidates = [
                    record
                    for record in _unique_content_records(ready)
                    if record.get("record_key") not in current_keys
                ]
            if len(candidates) < 3:
                return working, [], False
            working["selection_time_bag"] = []
            working["selection_time_bag_cursor"] = 0
            working["selection_time_bag_historical_percent"] = None
            working["category_bags"] = {category: [] for category in MAGAZINE_CATEGORIES}
        chosen = self._take_from_selection_time_bag(
            working,
            candidates,
            ready=ready,
            count=3,
            rotation_mode=rotation_mode,
            historical_percent=historical_percent,
            strict_editorial=False,
        )
        return working, chosen, reset_seen

    def _committed_current(self, profile, ready):
        """The group last shown, if all its covers are still ready."""
        current = profile.get("current_selection")
        if not self._selection_matches_committed_group(profile, current):
            return None
        ready_keys = {record.get("record_key") for record in ready}
        if not set(current.get("record_keys") or []) <= ready_keys:
            return None
        return deepcopy(current)

    def _selection_hold_active(
        self,
        profile,
        selection,
        ready_keys,
        *,
        hold_seconds,
        now,
    ):
        if hold_seconds <= 0 or not isinstance(selection, dict):
            return False
        record_keys = selection.get("record_keys")
        if not isinstance(record_keys, list) or not record_keys:
            return False
        if not set(record_keys).issubset(ready_keys):
            return False
        committed_keys = profile.get("committed_selection_record_keys") or []
        if list(record_keys) != list(committed_keys):
            return False
        committed_at = _coerce_datetime(profile.get("current_selection_committed_at"))
        if committed_at is None:
            return False
        return (now - committed_at).total_seconds() < hold_seconds

    def unseen_ready_count(self, profile, ready):
        return len(self._unseen_ready_records(profile, ready))

    def unseen_featured_count(self, profile, ready):
        return sum(
            record.get("curation_tier") == "featured"
            for record in self._unseen_ready_records(profile, ready)
        )

    def needs_unseen_refill(
        self,
        profile,
        ready,
        *,
        threshold=UNSEEN_REFILL_THRESHOLD,
    ):
        try:
            minimum = max(0, int(threshold))
        except (TypeError, ValueError):
            minimum = UNSEEN_REFILL_THRESHOLD
        return self.unseen_ready_count(profile, ready) < minimum

    def _unseen_ready_records(self, profile, ready, *, block_pending=True):
        current_keys = set((profile.get("current_selection") or {}).get("record_keys", []))
        pending_keys = (
            set((profile.get("pending_selection") or {}).get("record_keys", []))
            if block_pending
            else set()
        )
        blocked_keys = current_keys | pending_keys
        blocked_content_ids = {
            _record_content_id(record)
            for record in profile.get("records", [])
            if record.get("record_key") in blocked_keys
        }
        seen_content_ids = {
            str(value)
            for bucket in profile.get("date_buckets", {}).values()
            if isinstance(bucket, dict)
            for value in bucket.get("seen_content_ids", [])
        }
        epoch_seen_cover_ids = set(profile.get("epoch_seen_cover_ids") or [])
        epoch_guard_cover_ids = set(profile.get("epoch_guard_cover_ids") or [])
        return _unique_content_records(
            record
            for record in ready
            if record.get("record_key") not in blocked_keys
            and _record_content_id(record) not in blocked_content_ids
            and _record_content_id(record) not in seen_content_ids
            and record.get("cover_id") not in epoch_seen_cover_ids
            and record.get("cover_id") not in epoch_guard_cover_ids
        )

    def _new_epoch_candidates(self, profile, ready, *, fit_mode):
        del fit_mode
        current_keys = set((profile.get("current_selection") or {}).get("record_keys", []))
        unique_ready = _unique_content_records(ready)
        recent = list(profile.get("recent_cover_ids") or [])[-EPOCH_RECENT_GUARD_SIZE:]
        guard = set(recent)
        return [
            record
            for record in unique_ready
            if record.get("record_key") not in current_keys
            and record.get("cover_id") not in guard
        ]

    def _take_from_selection_time_bag(
        self,
        profile,
        candidates,
        *,
        ready,
        count,
        rotation_mode,
        historical_percent,
        strict_editorial,
    ):
        candidate_by_cover_id = {
            record["cover_id"]: record
            for record in candidates
            if record.get("cover_id")
        }
        ready_by_cover_id = {
            record["cover_id"]: record
            for record in ready
            if record.get("cover_id")
        }
        bag = [
            cover_id
            for cover_id in profile.get("selection_time_bag", [])
            if cover_id in ready_by_cover_id
        ]
        try:
            cursor = max(0, int(profile.get("selection_time_bag_cursor") or 0))
        except (TypeError, ValueError):
            cursor = 0
        selected_ids = bag[cursor : cursor + count]
        bag_is_reusable = (
            bag == profile.get("selection_time_bag")
            and profile.get("selection_time_bag_historical_percent") == historical_percent
            and len(selected_ids) == min(count, len(candidate_by_cover_id))
            and all(cover_id in candidate_by_cover_id for cover_id in selected_ids)
            and (
                not strict_editorial
                or _triptych_bag_is_compliant(bag, ready_by_cover_id)
            )
        )
        if not bag_is_reusable:
            bag = self._build_selection_time_bag(
                profile,
                candidates,
                rotation_mode=rotation_mode,
                historical_percent=historical_percent,
                strict_editorial=strict_editorial,
            )
            cursor = 0
        selected_ids = bag[cursor : cursor + count]
        profile["selection_time_bag"] = list(bag)
        profile["selection_time_bag_cursor"] = cursor + len(selected_ids)
        profile["selection_time_bag_historical_percent"] = historical_percent
        return [ready_by_cover_id[cover_id] for cover_id in selected_ids]

    def _build_selection_time_bag(
        self,
        profile,
        candidates,
        *,
        rotation_mode,
        historical_percent,
        strict_editorial,
    ):
        ordered = self._category_bag_order(profile, candidates, rotation_mode=rotation_mode)
        bag_size = min(SELECTION_TIME_BAG_SIZE, len(ordered))
        if strict_editorial:
            bag_size -= bag_size % 3
            if bag_size < 3:
                raise RuntimeError(
                    "Magazine presentation bank lacks a compliant editorial triptych"
                )
            if bag_size < SELECTION_TIME_BAG_SIZE:
                assembled = _assemble_available_editorial_groups(
                    ordered,
                    max_groups=bag_size // 3,
                )
                if not assembled:
                    raise RuntimeError(
                        "Magazine presentation bank lacks a compliant editorial triptych"
                    )
                bag = [record["cover_id"] for record in assembled]
                selected_cover_ids = set(bag)
                for category in MAGAZINE_CATEGORIES:
                    profile["category_bags"][category] = [
                        cover_id
                        for cover_id in profile["category_bags"].get(category, [])
                        if cover_id not in selected_cover_ids
                    ]
                return bag
        selected = []
        selected_ids = set()

        def take(temporal_class, curation_tier, target):
            matches = [
                record
                for record in ordered
                if record["cover_id"] not in selected_ids
                and record.get("temporal_class") == temporal_class
                and record.get("curation_tier") == curation_tier
            ]
            for record in matches[:target]:
                selected.append(record)
                selected_ids.add(record["cover_id"])

        historical_target = _slot_target(bag_size, historical_percent)
        latest_target = bag_size - historical_target
        group_count = bag_size // 3
        exact_allocation = _exact_editorial_temporal_allocation(
            ordered,
            historical_target=historical_target,
            latest_target=latest_target,
            group_count=group_count,
            historical_percent=historical_percent,
        )
        if exact_allocation is None:
            historical_featured = min(
                historical_target,
                _slot_target(group_count, historical_percent),
            )
            latest_featured = min(
                latest_target,
                group_count - historical_featured,
            )
        else:
            historical_featured, latest_featured = exact_allocation
        take("historical", "featured", historical_featured)
        take("historical", "discovery", historical_target - historical_featured)
        take("latest", "featured", latest_featured)
        take("latest", "discovery", latest_target - latest_featured)

        for temporal_class, target in (
            ("historical", historical_target),
            ("latest", latest_target),
        ):
            current = sum(record.get("temporal_class") == temporal_class for record in selected)
            for record in ordered:
                if current >= target:
                    break
                if record["cover_id"] in selected_ids or record.get("temporal_class") != temporal_class:
                    continue
                selected.append(record)
                selected_ids.add(record["cover_id"])
                current += 1
        for record in ordered:
            if len(selected) >= bag_size:
                break
            if record["cover_id"] not in selected_ids:
                selected.append(record)
                selected_ids.add(record["cover_id"])

        selected = selected[:bag_size]
        assembled = _assemble_editorial_groups(selected)
        if strict_editorial and not _triptych_bag_is_compliant(
            [record["cover_id"] for record in assembled],
            {record["cover_id"]: record for record in assembled},
        ):
            assembled = _assemble_available_editorial_groups(
                ordered,
                max_groups=bag_size // 3,
            )
            if not assembled:
                raise RuntimeError(
                    "Magazine presentation bank lacks compliant editorial triptychs"
                )
        bag = [record["cover_id"] for record in assembled]
        selected_cover_ids = set(bag)
        for category in MAGAZINE_CATEGORIES:
            profile["category_bags"][category] = [
                cover_id
                for cover_id in profile["category_bags"].get(category, [])
                if cover_id not in selected_cover_ids
            ]
        return bag

    @staticmethod
    def _rotation_state(profile):
        return {
            "category_bags": deepcopy(profile.get("category_bags") or {}),
            "selection_time_bag": list(profile.get("selection_time_bag") or []),
            "selection_time_bag_cursor": int(
                profile.get("selection_time_bag_cursor") or 0
            ),
            "selection_time_bag_historical_percent": profile.get(
                "selection_time_bag_historical_percent"
            ),
        }

    def _category_bag_order(self, profile, candidates, *, rotation_mode):
        candidate_by_cover_id = {record["cover_id"]: record for record in candidates}
        random_mode = str(rotation_mode).strip().lower() not in {
            "rotate",
            "sequential",
            "single",
        }
        bags = {}
        for category in MAGAZINE_CATEGORIES:
            existing = [
                cover_id
                for cover_id in profile.get("category_bags", {}).get(category, [])
                if cover_id in candidate_by_cover_id
                and candidate_by_cover_id[cover_id].get("category") == category
            ]
            newcomers = [
                record["cover_id"]
                for record in candidates
                if record.get("category") == category
                and record["cover_id"] not in set(existing)
            ]
            if random_mode:
                random.shuffle(newcomers)
            bags[category] = existing + newcomers
        profile["category_bags"] = bags

        queues = {category: list(values) for category, values in bags.items()}
        ordered = []
        while any(queues.values()):
            for category in MAGAZINE_CATEGORIES:
                if queues[category]:
                    ordered.append(candidate_by_cover_id[queues[category].pop(0)])
        return ordered

    def ensure_current(
        self,
        document,
        profile,
        ready,
        fit_mode,
        rotation_mode="random",
        *,
        selection_hold_hours=None,
        hold_hours=None,
        historical_percent=80,
        now=None,
    ):
        records_by_key = {
            record["record_key"]: record for record in profile["records"]
        }
        valid_keys = set(records_by_key)
        current = profile.get("current_selection")
        replace_uncommitted_current = False
        if self._selection_is_valid(current, valid_keys):
            current_records = [
                records_by_key[record_key]
                for record_key in current["record_keys"]
            ]
            if all(
                self.record_provenance(record, now=now) != "stale_cache"
                for record in current_records
            ):
                hold_seconds = _selection_hold_seconds(
                    selection_hold_hours
                    if selection_hold_hours is not None
                    else hold_hours
                )
                triptych_requested = str(fit_mode).lower() in {
                    "triptych",
                    "three_covers",
                    "gallery",
                }
                current_is_editorial = (
                    current.get("layout") == "triptych"
                    and _triptych_group_is_compliant(current_records)
                )
                ready_has_editorial_group = bool(
                    _assemble_available_editorial_groups(
                        _unique_content_records(ready),
                        max_groups=1,
                    )
                )
                replace_uncommitted_current = (
                    triptych_requested
                    and hold_seconds > 0
                    and not self._selection_matches_committed_group(profile, current)
                    and not isinstance(profile.get("pending_selection"), dict)
                    and not current_is_editorial
                    and ready_has_editorial_group
                )
                if not replace_uncommitted_current:
                    return current
        selection_profile = profile
        if replace_uncommitted_current:
            selection_profile = deepcopy(profile)
            selection_profile["current_selection"] = None
        current = self.choose_selection(
            selection_profile,
            ready,
            fit_mode,
            rotation_mode,
            selection_hold_hours=selection_hold_hours,
            hold_hours=hold_hours,
            historical_percent=historical_percent,
            now=now,
        )
        profile["current_selection"] = current
        profile["current_selection_committed_at"] = None
        profile["committed_selection_record_keys"] = []
        self.save(document)
        return current

    def selection_records(self, profile, selection, *, load_media, now=None):
        if not isinstance(selection, dict):
            raise RuntimeError("Magazine bank selection is missing")
        records = {record["record_key"]: record for record in profile["records"]}
        selected = []
        for record_key in selection.get("record_keys", []):
            record = records.get(record_key)
            if record is None:
                raise RuntimeError("Magazine selected cover metadata is missing")
            self._ensure_record_retained(record, now=now)
            image = self.load_media(record, now=now) if load_media else None
            selected.append((record, image))
        if not selected:
            raise RuntimeError("Magazine bank selection is empty")
        return selected

    def apply_trusted_origin(self, document, profile, request):
        del document, profile, request
        return None

    def set_pending(self, document, profile, request, selection):
        pending = {
            "request_id": request.request_id,
            "origin_display_commit_id": request.origin_display_commit_id,
            "requested_at": request.requested_at,
            "record_keys": list(selection["record_keys"]),
            "date_key": selection["date_key"],
            "layout": selection["layout"],
            "reset_seen": bool(selection.get("reset_seen")),
            "rotation_state": deepcopy(selection.get("rotation_state")),
        }
        profile["pending_selection"] = pending
        self.save(document)
        return pending

    def reconcile_receipt(self, document, profile, receipt):
        pending = profile.get("pending_selection")
        if not isinstance(pending, dict) or pending.get("request_id") != receipt.request_id:
            return None
        if pending.get("origin_display_commit_id") == receipt.display_commit_id:
            return None
        if profile.get("last_applied_request_id") == receipt.request_id:
            return None
        selected = self.selection_records(
            profile,
            pending,
            # The receipt confirms a completed display. DATA may need to restore
            # media evicted since that display before it can be rendered again.
            load_media=False,
            now=receipt.committed_at,
        )
        records = [record for record, _image in selected]
        committed = None
        matches_committed = self._selection_matches_committed_group(profile, pending)
        if not matches_committed:
            self._apply_rotation_state(profile, pending)
            _commit_records(profile, records, pending, receipt.committed_at)
            self._set_committed_group(
                profile,
                pending,
                receipt.committed_at,
            )
            committed = records
        profile["current_selection"] = _committed_selection(
            pending,
            request_id=receipt.request_id,
        )
        profile["pending_selection"] = None
        profile["last_applied_request_id"] = receipt.request_id
        self.save(document)
        return committed

    @staticmethod
    def _selection_matches_committed_group(profile, selection):
        if not isinstance(selection, dict):
            return False
        committed_at = _coerce_datetime(profile.get("current_selection_committed_at"))
        return committed_at is not None and list(selection.get("record_keys") or []) == list(
            profile.get("committed_selection_record_keys") or []
        )

    @staticmethod
    def _apply_rotation_state(profile, selection):
        if not isinstance(selection, dict):
            return
        state = selection.get("rotation_state")
        if not _rotation_state_is_valid(state):
            return
        profile["category_bags"] = deepcopy(state["category_bags"])
        profile["selection_time_bag"] = list(state["selection_time_bag"])
        profile["selection_time_bag_cursor"] = state["selection_time_bag_cursor"]
        profile["selection_time_bag_historical_percent"] = state[
            "selection_time_bag_historical_percent"
        ]

    @staticmethod
    def _set_committed_group(profile, selection, committed_at):
        if not isinstance(selection, dict):
            return
        timestamp = _coerce_datetime(committed_at)
        if timestamp is None:
            raise RuntimeError("Magazine display receipt timestamp is invalid")
        profile["current_selection_committed_at"] = timestamp.isoformat()
        profile["committed_selection_record_keys"] = list(
            selection.get("record_keys") or []
        )

    def record_provenance(self, record, *, now=None):
        now = _coerce_datetime(now) or datetime.now(timezone.utc)
        fetched_at = _coerce_datetime(record.get("fetched_at"))
        if fetched_at is None or (
            now - fetched_at
        ).total_seconds() > _record_fresh_seconds(record):
            return "stale_cache"
        return "fresh_cache"

    def check_media(self, record, *, now=None):
        """Raise RuntimeError unless the record is retained and its stored cover verifies. A file
        this process already verified for the same hash and dimensions is read and decoded again
        only when its size or write time has changed."""
        self._ensure_record_retained(record, now=now)
        media_key = record.get("media_key")
        if _valid_hash(media_key):
            target = self.media.path(media_key, suffix=".png")
            verified = _DECODED_MEDIA.get(target)
            if verified is not None and verified == self._media_snapshot(target, record):
                self._mark_media_in_use(target, record)
                return
        self.load_media(record, now=now)

    @staticmethod
    def _media_snapshot(target, record, info=None):
        """The size and write time of the media file with the hash and dimensions its record
        expects, or None when it is not a regular file."""
        try:
            info = info or target.lstat()
        except OSError:
            return None
        if _is_link_like(info) or not stat.S_ISREG(info.st_mode):
            return None
        return (
            info.st_size,
            info.st_mtime_ns,
            record.get("content_hash"),
            record.get("width"),
            record.get("height"),
        )

    def _mark_media_in_use(self, target, record):
        """Count the verified file as just used, so that the cache keeps it over files nothing
        reads, and remember the write time that gives it."""
        verified = _DECODED_MEDIA.get(target)
        touch_in_use(target)
        current = self._media_snapshot(target, record)
        if verified is None or current is None or current == verified:
            return
        if current[0] == verified[0] and current[2:] == verified[2:]:
            _DECODED_MEDIA.put(target, current)

    def load_media(self, record, *, now=None):
        self._ensure_record_retained(record, now=now)
        media_key = record.get("media_key")
        if not _valid_hash(media_key):
            raise RuntimeError("Magazine cover media key is invalid")
        target = self.media.path(media_key, suffix=".png")
        _DECODED_MEDIA.drop(target)
        try:
            info = target.lstat()
        except OSError as exc:
            raise RuntimeError("Magazine cover media is missing") from exc
        if target.is_symlink() or not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Magazine cover media is not a regular file")
        if info.st_size <= 0 or info.st_size > MEDIA_MAX_OBJECT_BYTES:
            raise RuntimeError("Magazine cover media exceeds its object budget")
        payload = self.media.get_bytes(media_key, suffix=".png")
        if payload is None or not payload or len(payload) > MEDIA_MAX_OBJECT_BYTES:
            raise RuntimeError("Magazine cover media is unavailable")
        content_hash = record.get("content_hash")
        if not _valid_hash(content_hash):
            raise RuntimeError("Magazine cover media content hash is missing")
        if sha256(payload).hexdigest() != content_hash:
            raise RuntimeError("Magazine cover media payload hash failed integrity validation")
        try:
            source = safe_open_image(payload, limits=MEDIA_IMAGE_LIMITS)
            self._validate_media_dimensions(source.size)
            normalized = self._normalize_media_image(source)
            if normalized.size != (record.get("width"), record.get("height")):
                raise RuntimeError("Magazine cover media dimensions do not match metadata")
            before = self._media_snapshot(target, record, info)
            if before is not None and before == self._media_snapshot(target, record):
                _DECODED_MEDIA.put(target, before)
                self._mark_media_in_use(target, record)
            return normalized
        except ImageLimitError as exc:
            raise RuntimeError(
                "Magazine cover media dimensions or safety limits were exceeded"
            ) from exc
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError("Magazine cover media could not be decoded") from exc

    def _read_document(self):
        if not _path_exists_no_follow(self.state_path):
            return {}
        return read_bounded_json_object(self.state_path)

    def _migrate_document(self, source):
        document = dict(source)
        document["presentation_schema_version"] = SCHEMA_VERSION
        profiles = document.get("profiles")
        document["profiles"] = dict(profiles) if isinstance(profiles, dict) else {}
        for fingerprint, candidate in list(document["profiles"].items()):
            if not isinstance(fingerprint, str) or not isinstance(candidate, dict):
                document["profiles"].pop(fingerprint, None)
                continue
            if _coerce_datetime(candidate.get("last_used_at")) is None:
                candidate = dict(candidate)
                candidate["last_used_at"] = "1970-01-01T00:00:00+00:00"
                document["profiles"][fingerprint] = candidate
        mappings = document.get("instance_profiles")
        document["instance_profiles"] = dict(mappings) if isinstance(mappings, dict) else {}
        document["instance_profiles"] = {
            key: value
            for key, value in document["instance_profiles"].items()
            if isinstance(key, str)
            and isinstance(value, str)
            and value in document["profiles"]
            and document["profiles"][value].get("instance_uuid") == key
        }
        document.setdefault("active_fingerprint", None)
        if TEXT_PAGE_SOURCES_KEY in document:
            document[TEXT_PAGE_SOURCES_KEY] = _bounded_text_page_sources(
                document[TEXT_PAGE_SOURCES_KEY]
            )
        document["date_buckets"] = _bounded_date_buckets(document.get("date_buckets"))
        return document

    def _empty_profile(self, legacy_date_buckets=None):
        return {
            "profile_fingerprint": self.fingerprint,
            "settings_fingerprint": self.base_fingerprint,
            "settings_key": self.profile_settings_key,
            "instance_uuid": self.instance_uuid,
            "date_key": self.date_key,
            "date_buckets": deepcopy(_bounded_date_buckets(legacy_date_buckets)),
            "records": [],
            "current_selection": None,
            "pending_selection": None,
            "last_applied_origin_commit_id": None,
            "last_applied_request_id": None,
            "refill_in_progress": True,
            "hydration_cursor": 0,
            "library_refreshed_at": None,
            "library_last_attempt_at": None,
            "last_provider_status": None,
            "library_pool_key": None,
            "library_scan_source_ids": [],
            "library_scan_started_at": None,
            "category_bags": {category: [] for category in MAGAZINE_CATEGORIES},
            "selection_time_bag": [],
            "selection_time_bag_cursor": 0,
            "selection_time_bag_historical_percent": None,
            "selection_epoch": 0,
            "epoch_seen_cover_ids": [],
            "epoch_guard_cover_ids": [],
            "recent_cover_ids": [],
            "current_selection_committed_at": None,
            "committed_selection_record_keys": [],
            "last_used_at": _utc_now(),
        }

    def _normalize_profile(self, source, legacy_date_buckets=None):
        profile = self._empty_profile(legacy_date_buckets)
        for key in _PROFILE_KEYS:
            if key in source:
                profile[key] = source[key]
        profile["profile_fingerprint"] = self.fingerprint
        profile["settings_fingerprint"] = self.base_fingerprint
        profile["settings_key"] = self.profile_settings_key
        profile["instance_uuid"] = self.instance_uuid
        profile["date_key"] = str(self.date_key)
        profile["date_buckets"] = deepcopy(_bounded_date_buckets(source.get("date_buckets")))
        attempted_at = _coerce_datetime(profile.get("library_last_attempt_at"))
        profile["library_last_attempt_at"] = (
            attempted_at.isoformat() if attempted_at is not None else None
        )
        status = str(profile.get("last_provider_status") or "").strip().lower()
        profile["last_provider_status"] = status if status in {"success", "empty", "error"} else None
        normalized_records = []
        normalized_record_indexes = {}
        record_key_aliases = {}
        identity_to_cover_id = {}
        for record in profile.get("records") or []:
            if self._valid_record(record):
                normalized = {**record, **self.normalize_cover(record, record)}
                if not isinstance(normalized.get("text_page"), bool):
                    normalized.pop("text_page", None)
                old_record_key = record["record_key"]
                if not str(record.get("cover_id") or "").strip():
                    normalized["cover_id"] = (
                        f"{_LEGACY_COVER_ID_PREFIX}{old_record_key}"
                    )
                stable_record_key = _record_key_for_cover_id(normalized["cover_id"])
                normalized["record_key"] = stable_record_key
                record_key_aliases[old_record_key] = stable_record_key
                record_key_aliases[stable_record_key] = stable_record_key
                identity_to_cover_id[old_record_key] = normalized["cover_id"]
                identity_to_cover_id[stable_record_key] = normalized["cover_id"]
                payload = None
                content_hash = normalized.get("content_hash")
                if (
                    not _valid_hash(content_hash)
                    or not _normalize_perceptual_hash(
                        normalized.get("perceptual_hash")
                    )
                ):
                    try:
                        payload = self.media.get_bytes(normalized["media_key"], suffix=".png")
                    except RuntimeError:
                        payload = None
                if payload:
                    actual_hash = sha256(payload).hexdigest()
                    expected_hash = (
                        content_hash if _valid_hash(content_hash) else actual_hash
                    )
                    try:
                        media_image = safe_open_image(payload, limits=MEDIA_IMAGE_LIMITS)
                        normalized_image = self._normalize_media_image(media_image)
                    except Exception:
                        normalized_image = None
                    if actual_hash == expected_hash and normalized_image is not None:
                        normalized["content_hash"] = actual_hash
                        normalized["width"] = normalized_image.width
                        normalized["height"] = normalized_image.height
                        if not _normalize_perceptual_hash(
                            normalized.get("perceptual_hash")
                        ):
                            normalized["perceptual_hash"] = _perceptual_hash(
                                normalized_image
                            )
                existing_index = normalized_record_indexes.get(stable_record_key)
                if existing_index is None:
                    normalized_record_indexes[stable_record_key] = len(
                        normalized_records
                    )
                    normalized_records.append(normalized)
                else:
                    existing = normalized_records[existing_index]
                    existing_at = _coerce_datetime(existing.get("fetched_at"))
                    incoming_at = _coerce_datetime(normalized.get("fetched_at"))
                    if existing_at is None or (
                        incoming_at is not None and incoming_at >= existing_at
                    ):
                        normalized_records[existing_index] = normalized
        profile["records"] = normalized_records[-MAX_RECORDS_PER_PROFILE:]
        for name in ("current_selection", "pending_selection"):
            profile[name] = _migrate_selection_identity(
                profile.get(name),
                record_key_aliases,
                identity_to_cover_id,
            )
        profile["date_buckets"] = _migrate_seen_content_history(
            profile["date_buckets"],
            profile["records"],
            record_key_aliases=record_key_aliases,
        )
        profile["refill_in_progress"] = profile.get("refill_in_progress") is True
        try:
            profile["hydration_cursor"] = max(0, int(profile.get("hydration_cursor") or 0))
        except (TypeError, ValueError):
            profile["hydration_cursor"] = 0
        scan_source_ids = profile.get("library_scan_source_ids")
        if not isinstance(scan_source_ids, list):
            scan_source_ids = []
        profile["library_scan_source_ids"] = [
            value[:1000]
            for value in scan_source_ids[:MAX_SEEN_SOURCES]
            if isinstance(value, str) and value
        ]
        if _coerce_datetime(profile.get("library_scan_started_at")) is None:
            profile["library_scan_started_at"] = None
        raw_category_bags = profile.get("category_bags")
        if not isinstance(raw_category_bags, dict):
            raw_category_bags = {}
        profile["category_bags"] = {
            category: _bounded_unique_text_list(
                _migrate_bag_identities(
                    raw_category_bags.get(category),
                    identity_to_cover_id,
                ),
                limit=MAX_RECORDS_PER_PROFILE,
                text_limit=300,
            )
            for category in MAGAZINE_CATEGORIES
        }
        profile["selection_time_bag"] = _bounded_unique_text_list(
            _migrate_bag_identities(
                profile.get("selection_time_bag"),
                identity_to_cover_id,
            ),
            limit=SELECTION_TIME_BAG_SIZE,
            text_limit=300,
        )
        try:
            bag_cursor = int(profile.get("selection_time_bag_cursor") or 0)
        except (TypeError, ValueError):
            bag_cursor = 0
        profile["selection_time_bag_cursor"] = min(
            max(0, bag_cursor),
            len(profile["selection_time_bag"]),
        )
        bag_percent = profile.get("selection_time_bag_historical_percent")
        if bag_percent is None:
            profile["selection_time_bag_historical_percent"] = None
        else:
            profile["selection_time_bag_historical_percent"] = _historical_percent(
                bag_percent
            )
        try:
            profile["selection_epoch"] = max(0, int(profile.get("selection_epoch") or 0))
        except (TypeError, ValueError):
            profile["selection_epoch"] = 0
        for key, limit in (
            ("epoch_seen_cover_ids", MAX_SEEN_SOURCES),
            ("epoch_guard_cover_ids", EPOCH_RECENT_GUARD_SIZE),
            ("recent_cover_ids", EPOCH_RECENT_GUARD_SIZE),
        ):
            profile[key] = _bounded_unique_text_list(
                profile.get(key),
                limit=limit,
                text_limit=300,
            )
        committed_at = _coerce_datetime(profile.get("current_selection_committed_at"))
        profile["current_selection_committed_at"] = (
            committed_at.isoformat() if committed_at is not None else None
        )
        committed_keys = [
            record_key_aliases.get(value, value)
            for value in _bounded_unique_text_list(
                profile.get("committed_selection_record_keys"),
                limit=3,
                text_limit=64,
            )
            if _valid_hash(value)
        ]
        profile["committed_selection_record_keys"] = [
            value
            for value in dict.fromkeys(committed_keys)
            if _valid_hash(value)
        ]
        valid_keys = {record["record_key"] for record in profile["records"]}
        for name in ("current_selection", "pending_selection"):
            selection = profile.get(name)
            if selection is not None and not self._selection_is_valid(selection, valid_keys):
                raise RuntimeError("Magazine protected selection metadata is invalid")
        if committed_at is not None and not profile["committed_selection_record_keys"]:
            current = profile.get("current_selection")
            if isinstance(current, dict):
                profile["committed_selection_record_keys"] = list(
                    current.get("record_keys") or []
                )
        return profile

    def _adopt_compatible_instance_profile(self, document):
        """Move a legacy date-scoped profile onto the stable instance key."""
        profiles = document["profiles"]
        mappings = document["instance_profiles"]
        previous_fingerprint = mappings.get(self.instance_uuid)
        if previous_fingerprint == self.fingerprint:
            return profiles.get(self.fingerprint)
        previous = profiles.get(previous_fingerprint)
        if not (
            isinstance(previous, dict)
            and previous.get("instance_uuid") == self.instance_uuid
            and self.fingerprint not in profiles
        ):
            return None
        profile = self._normalize_profile(previous, document.get("date_buckets"))
        profiles.pop(previous_fingerprint, None)
        profiles[self.fingerprint] = profile
        mappings[self.instance_uuid] = self.fingerprint
        if document.get("active_fingerprint") == previous_fingerprint:
            document["active_fingerprint"] = self.fingerprint
        return profile

    def _valid_record(self, record):
        if not isinstance(record, dict):
            return False
        structure = (
            _valid_hash(record.get("record_key"))
            and _valid_hash(record.get("media_key"))
            and isinstance(record.get("source_id"), str)
            and bool(record["source_id"])
            and isinstance(record.get("date_key"), str)
            and _coerce_datetime(record.get("fetched_at")) is not None
            and isinstance(record.get("width"), int)
            and isinstance(record.get("height"), int)
        )
        if not structure:
            return False
        try:
            self.normalize_cover(record, record)
            self._validate_media_dimensions((record["width"], record["height"]))
        except RuntimeError:
            return False
        content_hash = record.get("content_hash")
        if content_hash is not None and not _valid_hash(content_hash):
            return False
        return True

    def _selection_is_valid(self, selection, valid_keys):
        if not isinstance(selection, dict):
            return False
        keys = selection.get("record_keys")
        if not (
            isinstance(keys, list)
            and bool(keys)
            and len(keys) <= 3
            and all(isinstance(key, str) and key in valid_keys for key in keys)
        ):
            return False
        request_id = selection.get("request_id")
        if request_id is not None and not _valid_request_id(request_id):
            return False
        rotation_state = selection.get("rotation_state")
        if rotation_state is not None and not _rotation_state_is_valid(rotation_state):
            return False
        return isinstance(selection.get("date_key"), str) and selection.get("layout") in {"single", "triptych"}

    def _make_profile_room(self, document, *, required_slots):
        profiles = document["profiles"]
        mappings = document["instance_profiles"]
        while len(profiles) + required_slots > MAX_PROFILES:
            protected = set(mappings.values())
            protected.add(self.fingerprint)
            protected.update(
                fingerprint
                for fingerprint, profile in profiles.items()
                if isinstance(profile, dict) and isinstance(profile.get("pending_selection"), dict)
            )
            candidates = [
                (str(profile.get("last_used_at") or ""), fingerprint)
                for fingerprint, profile in profiles.items()
                if fingerprint not in protected and isinstance(profile, dict)
            ]
            if not candidates:
                raise RuntimeError("Magazine presentation profile capacity is fully active")
            _last_used_at, victim = min(candidates)
            profiles.pop(victim, None)
            for instance_uuid, fingerprint in list(mappings.items()):
                if fingerprint == victim:
                    mappings.pop(instance_uuid, None)

    def _protected_media_keys(self):
        protected = set()
        document = self._loaded_document or {}
        for profile in (document.get("profiles") or {}).values():
            if not isinstance(profile, dict):
                continue
            record_by_key = {
                record.get("record_key"): record
                for record in profile.get("records") or []
                if isinstance(record, dict)
            }
            for name in ("current_selection", "pending_selection"):
                selection = profile.get(name)
                if not isinstance(selection, dict):
                    continue
                for record_key in selection.get("record_keys", []):
                    media_key = (record_by_key.get(record_key) or {}).get("media_key")
                    if _valid_hash(media_key):
                        protected.add(media_key)
        return protected

    def _ensure_record_retained(self, record, *, now=None):
        now = _coerce_datetime(now) or datetime.now(timezone.utc)
        fetched_at = _coerce_datetime(record.get("fetched_at"))
        if fetched_at is None or (now - fetched_at).total_seconds() > MEDIA_MAX_AGE_SECONDS:
            raise RuntimeError("Magazine cover record is expired")

    def _commit_selection(self, profile, selection, committed_at):
        if not isinstance(selection, dict):
            return None
        selected = self.selection_records(
            profile,
            selection,
            load_media=True,
            now=committed_at,
        )
        records = [record for record, _image in selected]
        _commit_records(profile, records, selection, committed_at)
        return records

    def _normalize_media_image(self, image):
        return kit.normalize_media_image(image, validate_dimensions=self._validate_media_dimensions,
                                         label="Magazine cover media")

    def _validate_media_dimensions(self, size):
        kit.validate_media_dimensions(size, max_dimension=MEDIA_MAX_DIMENSION, max_pixels=MEDIA_MAX_PIXELS,
                                      label="Magazine cover media")


def _commit_records(profile, records, selection, committed_at):
    incoming_at = _coerce_datetime(committed_at)
    if incoming_at is None:
        raise RuntimeError("Magazine display receipt timestamp is invalid")
    date_key = selection.get("date_key")
    if not isinstance(date_key, str) or not date_key:
        raise RuntimeError("Magazine display receipt date bucket is invalid")
    buckets = profile.setdefault("date_buckets", {})
    bucket = buckets.setdefault(date_key, {})
    if selection.get("reset_seen"):
        for candidate in buckets.values():
            if isinstance(candidate, dict):
                candidate["seen_source_ids"] = []
                candidate["seen_content_ids"] = []
        try:
            profile["selection_epoch"] = max(
                0,
                int(profile.get("selection_epoch") or 0),
            ) + 1
        except (TypeError, ValueError):
            profile["selection_epoch"] = 1
        profile["epoch_guard_cover_ids"] = list(
            profile.get("recent_cover_ids") or []
        )[-EPOCH_RECENT_GUARD_SIZE:]
        profile["epoch_seen_cover_ids"] = []
    seen = [str(value) for value in bucket.get("seen_source_ids", []) if value]
    seen_content = [
        str(value)
        for value in bucket.get("seen_content_ids", [])
        if _valid_content_id(value)
    ]
    for record in records:
        source_id = record["source_id"]
        if source_id not in seen:
            seen.append(source_id)
        content_id = _record_content_id(record)
        if content_id not in seen_content:
            seen_content.append(content_id)
    epoch_seen = list(profile.get("epoch_seen_cover_ids") or [])
    recent = list(profile.get("recent_cover_ids") or [])
    for record in records:
        cover_id = str(record.get("cover_id") or "").strip()
        if not cover_id:
            continue
        if cover_id not in epoch_seen:
            epoch_seen.append(cover_id)
        if cover_id in recent:
            recent.remove(cover_id)
        recent.append(cover_id)
    profile["epoch_seen_cover_ids"] = epoch_seen[-MAX_SEEN_SOURCES:]
    profile["recent_cover_ids"] = recent[-EPOCH_RECENT_GUARD_SIZE:]
    bucket["seen_source_ids"] = seen[-MAX_SEEN_SOURCES:]
    bucket["seen_content_ids"] = seen_content[-MAX_SEEN_SOURCES:]
    existing_at = _coerce_datetime(bucket.get("committed_at"))
    if existing_at is None or incoming_at >= existing_at:
        bucket["last_source_id"] = records[-1]["source_id"]
        bucket["committed_at"] = incoming_at.isoformat()
    profile["date_buckets"] = _bounded_date_buckets(buckets)


def validate_state_payload_size(payload):
    return kit.validate_state_payload_size(payload, validate_shape=validate_state_shape,
                                           max_bytes=MAX_STATE_BYTES, label="Magazine state")


def validate_state_shape(payload):
    if not isinstance(payload, dict):
        raise RuntimeError("Magazine state must be an object")
    profiles = payload.get("profiles")
    if profiles is not None and not isinstance(profiles, dict):
        raise RuntimeError("Magazine profiles must be an object")
    if isinstance(profiles, dict):
        if len(profiles) > MAX_PROFILES:
            raise RuntimeError("Magazine profile capacity exceeds the limit")
        for profile in profiles.values():
            if not isinstance(profile, dict):
                raise RuntimeError("Magazine profile must be an object")
            records = profile.get("records", [])
            if not isinstance(records, list) or len(records) > MAX_RECORDS_PER_PROFILE:
                raise RuntimeError("Magazine record capacity exceeds the limit")
            if len(profile) > len(_PROFILE_KEYS):
                raise RuntimeError("Magazine profile metadata exceeds the field limit")
            if not all(isinstance(record, dict) and len(record) <= 36 for record in records):
                raise RuntimeError("Magazine record metadata exceeds the field limit")
            for name in ("current_selection", "pending_selection"):
                selection = profile.get(name)
                if selection is None:
                    continue
                if not isinstance(selection, dict) or len(selection) > 9:
                    raise RuntimeError("Magazine selection metadata exceeds the field limit")
                keys = selection.get("record_keys")
                if not (
                    isinstance(keys, list)
                    and 0 < len(keys) <= 3
                    and all(_valid_hash(key) for key in keys)
                ):
                    raise RuntimeError("Magazine selection capacity exceeds the limit")
                rotation_state = selection.get("rotation_state")
                if rotation_state is not None and not _rotation_state_is_valid(
                    rotation_state
                ):
                    raise RuntimeError("Magazine selection rotation state is invalid")
            _validate_date_buckets(profile.get("date_buckets"))
    mappings = payload.get("instance_profiles")
    if mappings is not None and not isinstance(mappings, dict):
        raise RuntimeError("Magazine instance profiles must be an object")
    if isinstance(mappings, dict):
        if len(mappings) > MAX_PROFILES:
            raise RuntimeError("Magazine instance profile capacity exceeds the limit")
        surviving = profiles if isinstance(profiles, dict) else {}
        if any(
            not isinstance(instance_uuid, str)
            or not isinstance(fingerprint, str)
            or fingerprint not in surviving
            for instance_uuid, fingerprint in mappings.items()
        ):
            raise RuntimeError("Magazine instance profile references missing profile")
    _validate_date_buckets(payload.get("date_buckets"))
    text_page_sources = payload.get(TEXT_PAGE_SOURCES_KEY)
    if text_page_sources is not None and text_page_sources != _bounded_text_page_sources(
        text_page_sources
    ):
        raise RuntimeError("Magazine text page sources are invalid or exceed the limit")


def _bounded_text_page_sources(value, *, now=None):
    """``value`` as a valid {source id: ISO time} map within its limit, newest entries kept.

    With ``now``, entries older than ``TEXT_PAGE_SOURCE_SECONDS`` are left out as well.
    """
    if not isinstance(value, dict):
        return {}
    now = _coerce_datetime(now)
    dated = []
    for source_id, found_at in value.items():
        found = _coerce_datetime(found_at) if isinstance(found_at, str) else None
        if (
            not isinstance(source_id, str)
            or not 0 < len(source_id) <= TEXT_PAGE_SOURCE_ID_MAX_CHARS
            or found is None
        ):
            continue
        if now is not None and (now - found).total_seconds() > TEXT_PAGE_SOURCE_SECONDS:
            continue
        dated.append((found, source_id, found_at))
    dated.sort(key=lambda entry: entry[:2])
    return {source_id: found_at for _found, source_id, found_at in dated[-TEXT_PAGE_SOURCE_LIMIT:]}


def _validate_date_buckets(buckets):
    if buckets is not None and not isinstance(buckets, dict):
        raise RuntimeError("Magazine date buckets must be an object")
    if not isinstance(buckets, dict):
        return
    if len(buckets) > MAX_DATE_BUCKETS:
        raise RuntimeError("Magazine date bucket capacity exceeds the limit")
    for bucket in buckets.values():
        if not isinstance(bucket, dict):
            raise RuntimeError("Magazine date bucket must be an object")
        seen = bucket.get("seen_source_ids", [])
        if not isinstance(seen, list) or len(seen) > MAX_SEEN_SOURCES:
            raise RuntimeError("Magazine seen history exceeds the limit")
        if any(not isinstance(value, str) or len(value) > 800 for value in seen):
            raise RuntimeError("Magazine seen source metadata exceeds the limit")
        seen_content = bucket.get("seen_content_ids", [])
        if not isinstance(seen_content, list) or len(seen_content) > MAX_SEEN_SOURCES:
            raise RuntimeError("Magazine seen content history exceeds the limit")
        if any(not _valid_content_id(value) for value in seen_content):
            raise RuntimeError("Magazine seen content metadata is invalid")


def _valid_content_id(value):
    if not isinstance(value, str):
        return False
    prefix, separator, digest = value.partition(":")
    return separator == ":" and prefix in {"content", "record"} and _valid_hash(digest)


def _migrate_bag_identities(values, identity_to_cover_id):
    if not isinstance(values, list):
        return values
    migrated = []
    for value in values:
        replacement = (
            identity_to_cover_id.get(value, value)
            if isinstance(value, str)
            else value
        )
        if replacement not in migrated:
            migrated.append(replacement)
    return migrated


def _migrate_selection_identity(
    selection,
    record_key_aliases,
    identity_to_cover_id,
):
    if not isinstance(selection, dict):
        return selection
    migrated = deepcopy(selection)
    record_keys = migrated.get("record_keys")
    if isinstance(record_keys, list):
        migrated_keys = []
        for value in record_keys:
            replacement = (
                record_key_aliases.get(value, value)
                if isinstance(value, str)
                else value
            )
            if replacement not in migrated_keys:
                migrated_keys.append(replacement)
        migrated["record_keys"] = migrated_keys
    rotation_state = migrated.get("rotation_state")
    if isinstance(rotation_state, dict):
        rotation_state = deepcopy(rotation_state)
        category_bags = rotation_state.get("category_bags")
        if isinstance(category_bags, dict):
            rotation_state["category_bags"] = {
                category: _migrate_bag_identities(values, identity_to_cover_id)
                for category, values in category_bags.items()
            }
        rotation_state["selection_time_bag"] = _migrate_bag_identities(
            rotation_state.get("selection_time_bag"),
            identity_to_cover_id,
        )
        migrated["rotation_state"] = rotation_state
    return migrated


def _migrate_seen_content_history(
    buckets,
    records,
    *,
    record_key_aliases=None,
):
    migrated = deepcopy(_bounded_date_buckets(buckets))
    records_by_key = {
        record["record_key"]: record
        for record in records
        if _valid_hash(record.get("record_key"))
    }
    upgraded_record_ids = {
        f"record:{record['record_key']}": _record_content_id(record)
        for record in records
        if _valid_hash(record.get("record_key"))
        and _valid_hash(record.get("content_hash"))
    }
    for old_key, stable_key in (record_key_aliases or {}).items():
        record = records_by_key.get(stable_key)
        if record is not None and _valid_hash(record.get("content_hash")):
            upgraded_record_ids[f"record:{old_key}"] = _record_content_id(record)
    for date_key, bucket in migrated.items():
        if "seen_content_ids" in bucket:
            values = bucket.get("seen_content_ids")
            bucket["seen_content_ids"] = list(
                dict.fromkeys(
                    upgraded_record_ids.get(value, value)
                    for value in (values if isinstance(values, list) else [])
                    if _valid_content_id(value)
                )
            )[-MAX_SEEN_SOURCES:]
            continue
        seen_sources = {
            str(value)
            for value in bucket.get("seen_source_ids", [])
            if isinstance(value, str) and value
        }
        content_ids = []
        for source_id in seen_sources:
            matching = [
                record
                for record in records
                if record.get("source_id") == source_id
                and record.get("date_key") == date_key
            ]
            if not matching:
                matching = [
                    record
                    for record in records
                    if record.get("source_id") == source_id
                ]
            for record in matching:
                content_id = _record_content_id(record)
                if content_id not in content_ids:
                    content_ids.append(content_id)
        bucket["seen_content_ids"] = content_ids[-MAX_SEEN_SOURCES:]
    return migrated


def _bounded_date_buckets(value):
    return kit.bounded_date_buckets(value, limit=MAX_DATE_BUCKETS, stamp="committed_at", parse=_coerce_datetime)


def _normalize_category(value):
    normalized = str(value or "").strip().lower()
    return normalized if normalized in _MAGAZINE_CATEGORY_SET else "general_history"


def _normalize_optional_text(value, *, field_name, max_chars):
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise RuntimeError(f"Magazine {field_name} metadata must be text")
    normalized = " ".join(value.split())
    if len(normalized) > max_chars:
        raise RuntimeError(f"Magazine {field_name} metadata exceeds its length limit")
    return normalized


def _normalize_optional_bool(value, *, field_name, default):
    if value is None or value == "":
        return bool(default)
    if type(value) is not bool:
        raise RuntimeError(f"Magazine {field_name} metadata must be a boolean")
    return value


def _normalize_optional_year(value):
    if value is None or value == "":
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if type(value) is not int or not 1000 <= value <= 3000:
        raise RuntimeError("Magazine year metadata is invalid")
    return value


def _bounded_unique_text_list(value, *, limit, text_limit):
    if not isinstance(value, list):
        return []
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, str):
            continue
        normalized = item.strip()[:text_limit]
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(normalized)
        if len(result) >= limit:
            break
    return result


def _assemble_available_editorial_groups(records, *, max_groups):
    featured = [
        record for record in records if record.get("curation_tier") == "featured"
    ]
    discovery = [
        record for record in records if record.get("curation_tier") == "discovery"
    ]
    groups = []
    for featured_record in featured:
        choices = []
        for first_index, first in enumerate(discovery):
            for second_index in range(first_index + 1, len(discovery)):
                second = discovery[second_index]
                if _triptych_group_is_compliant(
                    [featured_record, first, second]
                ):
                    choices.append((first_index, second_index))
        if not choices:
            continue
        usage = [0] * len(discovery)
        for first_index, second_index in choices:
            usage[first_index] += 1
            usage[second_index] += 1
        first_index, second_index = max(
            choices,
            key=lambda pair: (
                len(
                    {
                        featured_record.get("category"),
                        discovery[pair[0]].get("category"),
                        discovery[pair[1]].get("category"),
                    }
                ),
                len(
                    {
                        featured_record.get("publication"),
                        discovery[pair[0]].get("publication"),
                        discovery[pair[1]].get("publication"),
                    }
                ),
                usage[pair[0]] + usage[pair[1]],
                -pair[0],
                -pair[1],
            ),
        )
        first = discovery[first_index]
        second = discovery[second_index]
        groups.extend((featured_record, first, second))
        for index in sorted((first_index, second_index), reverse=True):
            discovery.pop(index)
        if len(groups) // 3 >= max_groups:
            break
    return groups


def _assemble_epoch_bridge_editorial_group(tail_records, epoch_candidates):
    preferred_cover_ids = {
        record.get("cover_id")
        for record in tail_records
        if isinstance(record, dict) and record.get("cover_id")
    }
    candidates = _unique_content_records(epoch_candidates)
    featured = [
        record for record in candidates if record.get("curation_tier") == "featured"
    ]
    discovery = [
        record for record in candidates if record.get("curation_tier") == "discovery"
    ]
    choices = []
    for featured_index, featured_record in enumerate(featured):
        for first_index, first in enumerate(discovery):
            for second_index in range(first_index + 1, len(discovery)):
                second = discovery[second_index]
                group = [featured_record, first, second]
                if not _triptych_group_is_compliant(group):
                    continue
                choices.append(
                    (
                        sum(
                            record.get("cover_id") in preferred_cover_ids
                            for record in group
                        ),
                        len({record.get("category") for record in group}),
                        len({record.get("publication") for record in group}),
                        -featured_index,
                        -first_index,
                        -second_index,
                        group,
                    )
                )
    if not choices:
        return []
    return max(choices, key=lambda choice: choice[:-1])[-1]


def _assemble_editorial_groups(records):
    featured = [record for record in records if record.get("curation_tier") == "featured"]
    discovery = [record for record in records if record.get("curation_tier") != "featured"]
    groups = []
    group_count = min(5, len(featured))
    for featured_record in featured[:group_count]:
        group = [featured_record]
        for _index in range(2):
            if not discovery:
                break
            used_categories = {record.get("category") for record in group}
            used_publications = {record.get("publication") for record in group}
            best_index = min(
                range(len(discovery)),
                key=lambda index: (
                    discovery[index].get("category") in used_categories,
                    discovery[index].get("publication") in used_publications,
                    index,
                ),
            )
            group.append(discovery.pop(best_index))
        groups.extend(group)
    remaining = featured[group_count:] + discovery
    groups.extend(remaining)
    return groups[: len(records)]


def _triptych_group_is_compliant(records):
    if len(records) != 3 or any(not isinstance(record, dict) for record in records):
        return False
    tiers = [record.get("curation_tier") for record in records]
    return (
        tiers.count("featured") == 1
        and tiers.count("discovery") == 2
        and len({record.get("cover_id") for record in records}) == 3
    )


def _triptych_bag_is_compliant(bag, record_by_cover_id):
    if (
        not isinstance(bag, list)
        or not 3 <= len(bag) <= SELECTION_TIME_BAG_SIZE
        or len(bag) % 3
    ):
        return False
    records = [record_by_cover_id.get(cover_id) for cover_id in bag]
    if any(record is None for record in records):
        return False
    return all(
        _triptych_group_is_compliant(records[offset : offset + 3])
        for offset in range(0, len(records), 3)
    )


def _normalize_temporal_class(value):
    normalized = str(value or "").strip().lower()
    if normalized in {"historical", "history", "archive", "archival"}:
        return "historical"
    return "latest"


def _normalize_curation_tier(value):
    normalized = str(value or "").strip().lower()
    if normalized in {"featured", "iconic", "important", "famous", "artistic", "curated"}:
        return "featured"
    return "discovery"


def _normalize_perceptual_hash(value):
    normalized = str(value or "").strip().lower()
    if len(normalized) == 16 and all(character in _HEX for character in normalized):
        return normalized
    return ""


def _perceptual_hash(image):
    grayscale = ImageOps.fit(image.convert("L"), (9, 8), method=Image.Resampling.LANCZOS)
    red, green, blue = ImageOps.fit(
        image.convert("RGB"),
        (1, 1),
        method=Image.Resampling.BOX,
    ).getpixel((0, 0))
    low, high = grayscale.getextrema()
    if high - low <= 4:
        color_bucket = bytes((red >> 3, green >> 3, blue >> 3))
        color_mask = int.from_bytes(
            sha256(b"magazine-cover-color\0" + color_bucket).digest()[:8],
            "big",
        )
        return f"{color_mask:016x}"
    bits = 0
    for y in range(8):
        for x in range(8):
            bits = (bits << 1) | int(grayscale.getpixel((x, y)) > grayscale.getpixel((x + 1, y)))
    return f"{bits:016x}"


def _perceptual_hash_distance(first, second):
    left = _normalize_perceptual_hash(first)
    right = _normalize_perceptual_hash(second)
    if not left or not right:
        return 65
    return (int(left, 16) ^ int(right, 16)).bit_count()


def _historical_percent(value):
    try:
        percent = int(float(value))
    except (TypeError, ValueError, OverflowError):
        percent = 80
    return min(100, max(0, percent))


def _settings_categories(value):
    if isinstance(value, str):
        configured = {part.strip().lower() for part in value.split(",")}
    elif isinstance(value, (list, tuple, set, frozenset)):
        configured = {str(part).strip().lower() for part in value}
    else:
        configured = set()
    selected = [
        category for category in MAGAZINE_CATEGORIES if category in configured
    ]
    return selected or list(MAGAZINE_CATEGORIES)


def _settings_history_start_year(value):
    if value is None or str(value).strip() == "":
        return None
    try:
        year = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return min(2100, max(1, year))


def _settings_overlay_mode(value):
    normalized = str(value or "none").strip().lower()
    return normalized if normalized in {"none", "source"} else "none"


def _slot_target(total, historical_percent):
    return min(total, max(0, (total * historical_percent + 50) // 100))


def _exact_editorial_temporal_allocation(
    records,
    *,
    historical_target,
    latest_target,
    group_count,
    historical_percent,
):
    supply = {
        (temporal_class, curation_tier): sum(
            record.get("temporal_class") == temporal_class
            and record.get("curation_tier") == curation_tier
            for record in records
        )
        for temporal_class in ("historical", "latest")
        for curation_tier in ("featured", "discovery")
    }
    feasible = []
    for historical_featured in range(group_count + 1):
        latest_featured = group_count - historical_featured
        historical_discovery = historical_target - historical_featured
        latest_discovery = latest_target - latest_featured
        if historical_discovery < 0 or latest_discovery < 0:
            continue
        if (
            historical_featured <= supply[("historical", "featured")]
            and latest_featured <= supply[("latest", "featured")]
            and historical_discovery <= supply[("historical", "discovery")]
            and latest_discovery <= supply[("latest", "discovery")]
        ):
            feasible.append((historical_featured, latest_featured))
    if not feasible:
        return None
    ideal_historical_featured = _slot_target(group_count, historical_percent)
    return min(
        feasible,
        key=lambda allocation: (
            abs(allocation[0] - ideal_historical_featured),
            -allocation[0],
        ),
    )


def _selection_hold_seconds(value):
    try:
        hours = float(value or 0)
    except (TypeError, ValueError, OverflowError):
        hours = 0
    if hours <= 0:
        return 0.0
    return min(hours, 168.0) * 60 * 60


def _record_fresh_seconds(record):
    if _normalize_temporal_class(record.get("temporal_class")) == "historical":
        return HISTORICAL_FRESH_SECONDS
    return COVER_FRESH_SECONDS


def _rotation_state_is_valid(state):
    if not isinstance(state, dict) or set(state) != {
        "category_bags",
        "selection_time_bag",
        "selection_time_bag_cursor",
        "selection_time_bag_historical_percent",
    }:
        return False
    category_bags = state.get("category_bags")
    if not isinstance(category_bags, dict) or set(category_bags) != set(
        MAGAZINE_CATEGORIES
    ):
        return False
    for values in category_bags.values():
        if not isinstance(values, list) or len(values) > MAX_RECORDS_PER_PROFILE:
            return False
        if len(values) != len(set(values)) or any(
            not isinstance(value, str) or not value or len(value) > 300
            for value in values
        ):
            return False
    bag = state.get("selection_time_bag")
    if not isinstance(bag, list) or not 0 < len(bag) <= SELECTION_TIME_BAG_SIZE:
        return False
    if len(bag) != len(set(bag)) or any(
        not isinstance(value, str) or not value or len(value) > 300 for value in bag
    ):
        return False
    cursor = state.get("selection_time_bag_cursor")
    if type(cursor) is not int or not 0 <= cursor <= len(bag):
        return False
    percent = state.get("selection_time_bag_historical_percent")
    return percent is None or (type(percent) is int and 0 <= percent <= 100)


def _committed_selection(selection, *, request_id=None):
    if not isinstance(selection, dict):
        return None
    return {
        "record_keys": list(selection.get("record_keys") or []),
        "request_id": request_id if request_id is not None else selection.get("request_id"),
        "date_key": selection.get("date_key"),
        "layout": selection.get("layout"),
        "reset_seen": False,
    }


def _normalize_public_url(value):
    if not isinstance(value, str) or not value.strip():
        return ""
    parsed = urlparse(value.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError("Magazine URL authority is invalid") from exc
    try:
        literal_address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal_address = None
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or host == "localhost"
        or host.endswith(".localhost")
        or host.endswith(".local")
        or (literal_address is not None and not literal_address.is_global)
    ):
        raise RuntimeError("Magazine URL is outside approved network authorities")
    return urlunparse(("https", host, parsed.path or "/", "", parsed.query, ""))


def _library_refresh_hours(value):
    try:
        hours = float(value or 0)
    except (TypeError, ValueError):
        hours = 0
    if hours <= 0 or hours == 12:
        return 6.0
    return max(1.0, hours)


def _enabled(value, *, default):
    if value is None:
        return bool(default)
    return str(value).strip().lower() in {"1", "true", "yes", "on", "show"}


def _coerce_datetime(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso_datetime(value=None):
    return (_coerce_datetime(value) or datetime.now(timezone.utc)).isoformat()


_utc_now = kit.utc_now


_valid_hash = kit.valid_hash


_valid_request_id = kit.valid_request_id
