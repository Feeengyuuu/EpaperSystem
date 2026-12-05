import os
from pathlib import Path
from types import SimpleNamespace
import sys
import time

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils import cache_manager as cache_manager_module
from utils.cache_manager import (
    CacheBudget,
    CacheManager,
    CacheObjectTooLarge,
    CachePathError,
    DEFAULT_GLOBAL_CACHE_MAX_BYTES,
    ImageLRUCache,
    _ImageCachePool,
)


class Clock:
    def __init__(self, value=1_000_000.0):
        self.value = float(value)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += float(seconds)


class Publisher:
    def __init__(self):
        self.components = []

    def publish_component(self, name, value):
        self.components.append((name, value))


def test_default_global_cache_budget_is_bounded_for_small_storage(tmp_path):
    manager = CacheManager(tmp_path / "managed")

    assert DEFAULT_GLOBAL_CACHE_MAX_BYTES == 256 * 1024 * 1024
    assert manager.global_max_bytes == DEFAULT_GLOBAL_CACHE_MAX_BYTES


@pytest.mark.parametrize(
    "value",
    [
        -1,
        float("-inf"),
        float("inf"),
        float("nan"),
        True,
        None,
        "invalid",
    ],
)
def test_access_touch_interval_must_be_finite_and_non_negative(tmp_path, value):
    with pytest.raises(
        ValueError,
        match="access_touch_interval_seconds must be finite and non-negative",
    ):
        CacheManager(
            tmp_path / "managed",
            access_touch_interval_seconds=value,
        )


def test_namespace_prunes_lru_before_write_and_stays_under_budget(tmp_path):
    manager = CacheManager(tmp_path / "managed")
    namespace = manager.namespace("ticketmaster", CacheBudget(3600, 2, 10))

    namespace.put_bytes("one", b"12345", suffix=".jpg")
    namespace.put_bytes("two", b"12345", suffix=".jpg")
    namespace.put_bytes("three", b"12345", suffix=".jpg")

    status = namespace.status()
    assert status.files <= 2
    assert status.bytes <= 10
    assert not namespace.path("one", ".jpg").exists()
    assert namespace.path("two", ".jpg").exists()
    assert namespace.path("three", ".jpg").exists()


def test_read_updates_lru_so_recent_object_survives_next_write(tmp_path):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "previews",
        CacheBudget(3600, 2, 10),
    )
    first_path = namespace.put_bytes("one", b"11111")
    first_disk_timestamp = first_path.stat().st_mtime
    clock.advance(1)
    namespace.put_bytes("two", b"22222")
    clock.advance(1)

    assert namespace.get_bytes("one") == b"11111"
    assert first_path.stat().st_mtime == first_disk_timestamp
    clock.advance(1)
    namespace.put_bytes("three", b"33333")

    assert namespace.path("one").exists()
    assert not namespace.path("two").exists()
    assert namespace.path("three").exists()


def test_repeated_reads_within_one_day_do_not_touch_disk(tmp_path, monkeypatch):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "logos",
        CacheBudget(7 * 24 * 60 * 60, 10, 1000),
    )
    path = namespace.put_bytes("team", b"logo")
    disk_timestamp = path.stat().st_mtime
    touch_calls = []
    real_utime = os.utime

    def record_utime(*args, **kwargs):
        touch_calls.append((args, kwargs))
        return real_utime(*args, **kwargs)

    monkeypatch.setattr(os, "utime", record_utime)

    clock.advance(60 * 60)
    assert namespace.get_bytes("team") == b"logo"
    clock.advance(60 * 60)
    assert namespace.get_bytes("team") == b"logo"

    assert path.stat().st_mtime == disk_timestamp
    assert touch_calls == []


def test_read_touches_disk_after_access_interval(tmp_path):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "logos",
        CacheBudget(7 * 24 * 60 * 60, 10, 1000),
    )
    path = namespace.put_bytes("team", b"logo")
    clock.advance(24 * 60 * 60)

    assert namespace.get_bytes("team") == b"logo"

    assert path.stat().st_mtime == pytest.approx(clock(), abs=0.001)


def test_path_hit_touches_lru_without_reading_payload(tmp_path, monkeypatch):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "media",
        CacheBudget(7 * 24 * 60 * 60, 10, 1000),
    )
    path = namespace.put_bytes("photo", b"payload", suffix=".jpg")
    clock.advance(24 * 60 * 60)

    def fail_read(_path):
        raise AssertionError("path cache hits must not read the payload")

    monkeypatch.setattr(Path, "read_bytes", fail_read)

    assert namespace.get_path("photo", suffix=".jpg") == path
    assert path.stat().st_mtime == pytest.approx(clock(), abs=0.001)


def test_path_hit_rejects_and_removes_expired_payload(tmp_path):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "media",
        CacheBudget(10, 10, 1000),
    )
    path = namespace.put_bytes("photo", b"payload", suffix=".jpg")
    clock.advance(11)

    assert namespace.get_path("photo", suffix=".jpg") is None
    assert not path.exists()
    assert namespace.status().files == 0


def test_short_ttl_reads_touch_at_half_ttl_and_keep_object_alive(tmp_path):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "scores",
        CacheBudget(10, 10, 1000),
    )
    path = namespace.put_bytes("latest", b"score")
    original_timestamp = path.stat().st_mtime

    clock.advance(4)
    assert namespace.get_bytes("latest") == b"score"
    assert path.stat().st_mtime == original_timestamp

    # Keep the disk clock deterministic on filesystems that update atime on reads.
    os.utime(path, (original_timestamp, original_timestamp))
    clock.advance(4)
    assert namespace.get_bytes("latest") == b"score"
    assert path.stat().st_mtime == pytest.approx(clock(), abs=0.001)

    clock.advance(4)
    assert namespace.get_bytes("latest") == b"score"


def test_zero_access_touch_interval_touches_every_hit(tmp_path):
    clock = Clock()
    namespace = CacheManager(
        tmp_path / "managed",
        access_touch_interval_seconds=0,
        clock=clock,
    ).namespace(
        "logos",
        CacheBudget(3600, 10, 1000),
    )
    path = namespace.put_bytes("team", b"logo")
    clock.advance(1)

    assert namespace.get_bytes("team") == b"logo"

    assert path.stat().st_mtime == pytest.approx(clock(), abs=0.001)


def test_namespace_rejects_traversal_absolute_paths_and_unsafe_suffixes(tmp_path):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "sports",
        CacheBudget(3600, 10, 1000),
    )

    for key, suffix in [
        ("../secret", ".png"),
        (str(tmp_path / "absolute"), ".png"),
        ("safe", "/escape.png"),
        ("safe", "../escape"),
    ]:
        with pytest.raises(CachePathError):
            namespace.path(key, suffix)

    with pytest.raises(CachePathError):
        CacheManager(tmp_path / "managed").namespace(
            "../outside",
            CacheBudget(3600, 10, 1000),
        )


def test_namespace_rejects_symlink_escape(tmp_path):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "sports",
        CacheBudget(3600, 10, 1000),
    )
    escape = namespace.root / "escape"
    try:
        os.symlink(tmp_path.parent, escape, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")

    with pytest.raises(CachePathError):
        namespace.path("escape/secret", ".png")
    with pytest.raises(CachePathError):
        namespace.put_bytes("escape/secret", b"blocked", suffix=".png")


def test_namespace_rejects_detected_symlink_component_without_os_privileges(
    tmp_path,
    monkeypatch,
):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "sports",
        CacheBudget(3600, 10, 1000),
    )
    escape = namespace.root / "escape"
    escape.mkdir()
    original = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: path == escape or original(path),
    )

    with pytest.raises(CachePathError):
        namespace.path("escape/secret", ".png")


def test_oversize_object_is_rejected_without_removing_existing_value(tmp_path):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "sports",
        CacheBudget(3600, 10, 5),
    )
    namespace.put_bytes("logo", b"old")

    with pytest.raises(CacheObjectTooLarge):
        namespace.put_bytes("logo", b"123456")

    assert namespace.get_bytes("logo") == b"old"
    assert list(namespace.root.rglob("*.tmp")) == []


def test_failed_atomic_replace_keeps_old_value_and_removes_temp(tmp_path, monkeypatch):
    from utils import cache_manager as module

    namespace = CacheManager(tmp_path / "managed").namespace(
        "atomic",
        CacheBudget(3600, 10, 100),
    )
    namespace.put_bytes("state", b"old")

    monkeypatch.setattr(
        module.os,
        "replace",
        lambda *_args: (_ for _ in ()).throw(OSError("replace failed")),
    )

    with pytest.raises(OSError, match="replace failed"):
        namespace.put_bytes("state", b"new")

    assert namespace.get_bytes("state") == b"old"
    assert list(namespace.root.rglob("*.tmp")) == []


def test_publish_file_atomically_moves_staged_payload_without_reading(
    tmp_path,
    monkeypatch,
):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "media",
        CacheBudget(3600, 10, 100),
    )
    staged = namespace.root / ".download.tmp"
    staged.write_bytes(b"streamed media")

    def fail_read(_path):
        raise AssertionError("file publication must not read the whole payload")

    monkeypatch.setattr(Path, "read_bytes", fail_read)

    target = namespace.publish_file("photo", staged, suffix=".img")

    assert target == namespace.path("photo", ".img")
    assert target.stat().st_size == len(b"streamed media")
    assert not staged.exists()
    assert namespace.status().bytes == len(b"streamed media")


def test_publish_file_rejects_oversize_without_replacing_or_consuming(
    tmp_path,
):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "media",
        CacheBudget(3600, 10, 5),
    )
    target = namespace.put_bytes("photo", b"old", suffix=".img")
    staged = namespace.root / ".oversize.tmp"
    staged.write_bytes(b"123456")

    with pytest.raises(CacheObjectTooLarge):
        namespace.publish_file("photo", staged, suffix=".img")

    assert target.read_bytes() == b"old"
    assert staged.read_bytes() == b"123456"


def test_publish_file_replace_failure_preserves_target_and_staged(
    tmp_path,
    monkeypatch,
):
    from utils import cache_manager as module

    namespace = CacheManager(tmp_path / "managed").namespace(
        "media",
        CacheBudget(3600, 10, 100),
    )
    target = namespace.put_bytes("photo", b"old", suffix=".img")
    staged = namespace.root / ".replacement.tmp"
    staged.write_bytes(b"new")
    monkeypatch.setattr(
        module.os,
        "replace",
        lambda *_args: (_ for _ in ()).throw(OSError("replace failed")),
    )

    with pytest.raises(OSError, match="replace failed"):
        namespace.publish_file("photo", staged, suffix=".img")

    assert target.read_bytes() == b"old"
    assert staged.read_bytes() == b"new"


def test_publish_file_rejects_non_regular_staging_path(tmp_path):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "media",
        CacheBudget(3600, 10, 100),
    )
    staged = namespace.root / ".directory.tmp"
    staged.mkdir()

    with pytest.raises(CachePathError, match="regular file"):
        namespace.publish_file("photo", staged, suffix=".img")

    assert staged.is_dir()
    assert not namespace.path("photo", ".img").exists()


def test_publish_file_rejects_staging_path_outside_namespace(tmp_path):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "media",
        CacheBudget(3600, 10, 100),
    )
    staged = tmp_path / ".outside.tmp"
    staged.write_bytes(b"outside")

    with pytest.raises(CachePathError, match="escaped"):
        namespace.publish_file("photo", staged, suffix=".img")

    assert staged.read_bytes() == b"outside"
    assert not namespace.path("photo", ".img").exists()


def test_startup_and_daily_maintenance_remove_only_old_managed_temp_files(tmp_path):
    clock = Clock()
    manager = CacheManager(tmp_path / "managed", clock=clock)
    namespace = manager.namespace("temp", CacheBudget(10_000, 10, 1000))
    old = namespace.root / "abandoned.tmp"
    fresh = namespace.root / "active.tmp"
    outside = tmp_path / "outside.tmp"
    for path in (old, fresh, outside):
        path.write_bytes(b"x")
    os.utime(old, (clock() - 3601, clock() - 3601))
    os.utime(fresh, (clock(), clock()))
    os.utime(outside, (clock() - 7200, clock() - 7200))

    manager.maintenance(force=True)

    assert not old.exists()
    assert fresh.exists()
    assert outside.exists()


def test_age_budget_removes_expired_objects(tmp_path):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "aged",
        CacheBudget(10, 10, 1000),
    )
    namespace.put_bytes("old", b"value")
    clock.advance(11)

    namespace.maintenance()

    assert namespace.get_bytes("old") is None
    assert namespace.status().files == 0


def test_global_budget_evicts_oldest_across_namespaces(tmp_path):
    clock = Clock()
    manager = CacheManager(
        tmp_path / "managed",
        global_max_bytes=10,
        clock=clock,
    )
    first = manager.namespace("first", CacheBudget(3600, 10, 100))
    second = manager.namespace("second", CacheBudget(3600, 10, 100))
    first.put_bytes("one", b"111111")
    clock.advance(1)

    second.put_bytes("two", b"222222")

    assert first.get_bytes("one") is None
    assert second.get_bytes("two") == b"222222"
    assert manager.status().bytes <= 10


def _rewrite_on_disk(path, payload, when):
    """A plugin's own atomic rewrite, which the manager is not told about."""
    staged = path.with_name(path.name + ".tmp")
    staged.write_bytes(payload)
    os.replace(staged, path)
    os.utime(path, (when, when))


def test_a_file_rewritten_outside_the_manager_is_evicted_by_its_own_time(tmp_path):
    """Some plugins rewrite a state file straight on disk. The index kept the time of its last
    scan (start-up, or the daily rebuild), so a snapshot rewritten every day looked a day older
    than it was and went first when the cache filled: on 2026-11-25 the stock page lost its
    snapshot that way and stayed off screen for eleven hours."""
    clock = Clock()
    root = tmp_path / "managed"
    snapshot = root / "stocktracker" / "source" / "snapshot.json"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(b"old!")
    os.utime(snapshot, (clock(), clock()))
    manager = CacheManager(root, global_max_bytes=12, clock=clock)
    images = manager.namespace("images", CacheBudget(3600, 10, 100))
    clock.advance(60)
    images.put_bytes("first", b"1111")
    clock.advance(600)
    _rewrite_on_disk(snapshot, b"new!", clock())
    clock.advance(60)

    images.put_bytes("second", b"22222222")

    assert snapshot.read_bytes() == b"new!"
    assert images.get_bytes("first") is None
    assert images.get_bytes("second") == b"22222222"
    assert manager.status().bytes <= 12


def test_a_rewritten_file_that_grew_is_counted_at_its_new_size(tmp_path):
    clock = Clock()
    root = tmp_path / "managed"
    snapshot = root / "stocktracker" / "source" / "snapshot.json"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(b"old!")
    os.utime(snapshot, (clock(), clock()))
    manager = CacheManager(root, global_max_bytes=16, clock=clock)
    images = manager.namespace("images", CacheBudget(3600, 10, 100))
    clock.advance(60)
    images.put_bytes("first", b"1111")
    clock.advance(60)
    images.put_bytes("second", b"2222")
    clock.advance(600)
    _rewrite_on_disk(snapshot, b"new!new!", clock())
    clock.advance(60)

    images.put_bytes("third", b"333333")

    assert snapshot.read_bytes() == b"new!new!"
    assert images.get_bytes("first") is None
    assert images.get_bytes("second") is None
    assert images.get_bytes("third") == b"333333"
    assert manager.status().bytes == 14


def test_namespace_limits_go_by_a_rewritten_files_own_time(tmp_path):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "state",
        CacheBudget(3600, 2, 100),
    )
    namespace.put_bytes("status", b"old!")
    clock.advance(60)
    namespace.put_bytes("first", b"1111")
    clock.advance(600)
    _rewrite_on_disk(namespace.path("status"), b"new!", clock())
    clock.advance(60)

    namespace.put_bytes("second", b"2222")

    assert namespace.path("status").read_bytes() == b"new!"
    assert namespace.get_bytes("first") is None
    assert namespace.status().files == 2


def test_age_budget_keeps_a_file_rewritten_outside_the_manager(tmp_path):
    clock = Clock()
    namespace = CacheManager(tmp_path / "managed", clock=clock).namespace(
        "aged",
        CacheBudget(10, 10, 1000),
    )
    namespace.put_bytes("status", b"old!")
    namespace.put_bytes("stale", b"gone")
    clock.advance(9)
    _rewrite_on_disk(namespace.path("status"), b"new!", clock())
    clock.advance(2)

    namespace.maintenance()

    assert namespace.path("status").read_bytes() == b"new!"
    assert not namespace.path("stale").exists()
    assert namespace.status().files == 1


def test_runtime_paths_root_and_health_publisher_are_supported(tmp_path):
    publisher = Publisher()
    runtime_paths = SimpleNamespace(cache_dir=tmp_path / "runtime-cache")
    manager = CacheManager(runtime_paths, health_publisher=publisher)
    namespace = manager.namespace("plugin/images", CacheBudget(3600, 10, 100))

    namespace.put_bytes("one", b"123")

    assert namespace.root == tmp_path / "runtime-cache" / "plugins" / "plugin" / "images"
    assert publisher.components
    name, value = publisher.components[-1]
    assert name == "cache"
    assert value["bytes"] == 3
    assert value["global_max_bytes"] > value["bytes"]


def test_image_lru_cache_enforces_entry_and_byte_limits():
    pool = _ImageCachePool(max_bytes=1000)
    cache = ImageLRUCache(max_entries=2, max_bytes=24, pool=pool)
    first = Image.new("RGB", (2, 2), "red")
    second = Image.new("RGB", (2, 2), "green")
    third = Image.new("RGB", (2, 2), "blue")

    cache["first"] = first
    cache["second"] = second
    assert cache["first"] is first
    cache["third"] = third

    assert "first" in cache
    assert "second" not in cache
    assert "third" in cache
    assert len(cache) == 2
    assert cache.bytes <= 24


def test_image_lru_cache_global_pool_evicts_across_individual_caches():
    pool = _ImageCachePool(max_bytes=18)
    first = ImageLRUCache(max_entries=10, max_bytes=100, pool=pool)
    second = ImageLRUCache(max_entries=10, max_bytes=100, pool=pool)
    first["old"] = Image.new("RGB", (2, 2), "red")
    second["new"] = Image.new("RGB", (2, 2), "blue")

    assert "old" not in first
    assert "new" in second
    assert pool.bytes <= 18


def test_image_lru_negative_cache_stays_bounded_after_one_thousand_keys():
    cache = ImageLRUCache(
        max_entries=128,
        max_bytes=20 * 1024 * 1024,
        pool=_ImageCachePool(max_bytes=32 * 1024 * 1024),
    )

    for index in range(1000):
        cache[f"missing-{index}"] = None

    assert len(cache) == 128
    assert cache.bytes == 0
    cache.clear()
    assert len(cache) == 0


def test_disk_namespace_stays_bounded_after_one_thousand_keys(tmp_path):
    namespace = CacheManager(tmp_path / "managed").namespace(
        "stress",
        CacheBudget(3600, 256, 1024),
    )

    for index in range(1000):
        namespace.put_bytes(f"item-{index:04d}", b"x")

    status = namespace.status()
    assert status.files == 256
    assert status.bytes == 256


def test_a_file_read_straight_from_disk_is_counted_as_used_once_a_day(tmp_path):
    import os
    import time

    from utils.cache_manager import touch_in_use

    old, recent = tmp_path / "old.png", tmp_path / "recent.png"
    for path in (old, recent):
        path.write_bytes(b"x")
    week_ago, hour_ago = time.time() - 7 * 86400, time.time() - 3600
    os.utime(old, (week_ago, week_ago))
    os.utime(recent, (hour_ago, hour_ago))

    touch_in_use(old, recent, tmp_path / "missing.png", None)

    assert time.time() - old.stat().st_mtime < 60
    assert abs(recent.stat().st_mtime - hour_ago) < 2


def test_a_write_looks_for_abandoned_temp_files_once_per_interval(tmp_path, monkeypatch):
    clock = Clock()
    manager = CacheManager(tmp_path / "managed", clock=clock)
    namespace = manager.namespace("temp", CacheBudget(100_000, 10, 1000))
    walked = []
    real_temporary_files = cache_manager_module._temporary_files

    def recording_temporary_files(root):
        walked.append(root)
        return real_temporary_files(root)

    monkeypatch.setattr(cache_manager_module, "_temporary_files", recording_temporary_files)
    abandoned = namespace.root / "abandoned.tmp"
    abandoned.write_bytes(b"x")
    os.utime(abandoned, (clock() - 3601, clock() - 3601))

    namespace.put_bytes("one", b"1")
    clock.advance(cache_manager_module.TEMP_CLEANUP_INTERVAL_SECONDS - 1)
    namespace.put_bytes("two", b"2")

    assert walked == []
    assert abandoned.exists()

    clock.advance(1)
    namespace.put_bytes("three", b"3")
    namespace.put_bytes("four", b"4")

    assert walked == [namespace.root]
    assert not abandoned.exists()
    assert {path.name for path in namespace.root.iterdir()} == {"one", "two", "three", "four"}


def test_explicit_namespace_maintenance_always_removes_old_temp_files(tmp_path):
    clock = Clock()
    manager = CacheManager(tmp_path / "managed", clock=clock)
    namespace = manager.namespace("temp", CacheBudget(100_000, 10, 1000))
    namespace.put_bytes("one", b"1")
    abandoned = namespace.root / "abandoned.tmp"
    abandoned.write_bytes(b"x")
    os.utime(abandoned, (clock() - 3601, clock() - 3601))

    namespace.maintenance()

    assert not abandoned.exists()
    assert namespace.get_bytes("one") == b"1"


def test_a_clock_set_back_does_not_put_off_the_temp_file_check(tmp_path):
    clock = Clock()
    manager = CacheManager(tmp_path / "managed", clock=clock)
    namespace = manager.namespace("temp", CacheBudget(100_000, 10, 1000))
    clock.advance(-10_000)
    abandoned = namespace.root / "abandoned.tmp"
    abandoned.write_bytes(b"x")
    os.utime(abandoned, (clock() - 3601, clock() - 3601))

    namespace.put_bytes("one", b"1")

    assert not abandoned.exists()


def _records_by_plain_containment(manager):
    return {
        name: {
            path
            for path in manager._records
            if path.absolute().is_relative_to(namespace.root.absolute())
        }
        for name, namespace in manager._namespaces.items()
    }


@pytest.mark.parametrize("relative_root", [False, True])
def test_a_file_is_counted_in_every_namespace_that_contains_it(
    tmp_path,
    monkeypatch,
    relative_root,
):
    monkeypatch.chdir(tmp_path)
    clock = Clock()
    publisher = Publisher()
    manager = CacheManager(
        Path("managed") if relative_root else tmp_path / "managed",
        health_publisher=publisher,
        clock=clock,
    )
    budget = CacheBudget(100_000, 50, 10_000)
    outer = manager.namespace("plugin", budget)
    inner = manager.namespace("plugin/images", budget)
    lookalike = manager.namespace("plugin-images", budget)
    late = None

    inner.put_bytes("a", b"12")
    outer.put_bytes("images/b", b"345")
    outer.put_bytes("c", b"6")
    lookalike.put_bytes("d", b"7890")
    assert inner.get_path("b") is not None
    assert outer.get_bytes("images/a") == b"12"
    late = manager.namespace("plugin/images/deep", budget)
    inner.put_bytes("deep/e", b"z")
    staged = outer.root / ".f.tmp"
    staged.write_bytes(b"ff")
    outer.publish_file("images/deep/f", staged)

    assert (outer.status().files, outer.status().bytes) == (5, 9)
    assert (inner.status().files, inner.status().bytes) == (4, 8)
    assert (late.status().files, late.status().bytes) == (2, 3)
    assert (lookalike.status().files, lookalike.status().bytes) == (1, 4)
    assert (manager.status().files, manager.status().bytes) == (6, 13)
    assert {
        name: set(namespace._records) for name, namespace in manager._namespaces.items()
    } == _records_by_plain_containment(manager)

    name, value = publisher.components[-1]
    assert name == "cache"
    assert value == {
        "files": 6,
        "bytes": 13,
        "global_max_bytes": manager.global_max_bytes,
        "evicted_total": 0,
        "rejected_total": 0,
        "namespaces": {
            "plugin": {"files": 5, "bytes": 9, "max_files": 50, "max_bytes": 10_000},
            "plugin/images": {"files": 4, "bytes": 8, "max_files": 50, "max_bytes": 10_000},
            "plugin-images": {"files": 1, "bytes": 4, "max_files": 50, "max_bytes": 10_000},
            "plugin/images/deep": {"files": 2, "bytes": 3, "max_files": 50, "max_bytes": 10_000},
        },
    }

    assert outer.remove("images/a")
    assert (inner.status().files, outer.status().files, manager.status().files) == (3, 4, 5)


def test_the_directory_namespace_counts_files_written_through_it(tmp_path):
    namespace = cache_manager_module.cache_namespace_for_directory(
        tmp_path / "owned",
        CacheBudget(100_000, 2, 1000),
    )

    for key in ("one", "two", "three"):
        namespace.put_bytes(key, key.encode())

    assert namespace.status().files == 2
    assert namespace.manager.status().files == 2
    assert len(list(namespace.root.iterdir())) == 2
