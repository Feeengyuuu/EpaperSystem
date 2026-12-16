import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from runtime import cache_catalog as cache_catalog_module
from runtime.cache_catalog import (
    CachePathIdentity,
    CacheCatalog,
    DisplayCacheCandidate,
    authoritative_cache_path,
    cache_identity_prefix,
    parse_authoritative_cache_filename,
)
from runtime.runtime_state import InstanceRuntimeState, LastGoodCacheState


def _instance(*, generation=2, revision=5):
    return SimpleNamespace(
        instance_uuid="instance-one",
        structural_generation=generation,
        settings_revision=revision,
    )


def _write_png(path, color="white"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8), color).save(path, format="PNG")


def _last_good(*, mode, generation=2, revision=5):
    return LastGoodCacheState(
        theme_mode=mode,
        structural_generation=generation,
        settings_revision=revision,
        promoted_at="2026-07-09T10:00:00+00:00",
    )


@pytest.mark.parametrize("theme_mode", [None, "day", "night"])
def test_parse_authoritative_filename_roundtrips_none_day_night(
    tmp_path,
    theme_mode,
):
    path = Path(
        authoritative_cache_path(
            tmp_path,
            "instance-one",
            2,
            5,
            theme_mode,
        )
    )

    assert parse_authoritative_cache_filename(path.name) == CachePathIdentity(
        uuid_hash_prefix=cache_identity_prefix("instance-one"),
        structural_generation=2,
        settings_revision=5,
        theme_mode=theme_mode,
    )


@pytest.mark.parametrize(
    "filename",
    [
        "weather_Home.png",
        "instance-one-2-5.png",
        "0" * 31 + "-2-5.png",
        "A" * 32 + "-2-5.png",
        "0" * 32 + "-0-5.png",
        "0" * 32 + "-2-0.png",
        "0" * 32 + "-2-5-dusk.png",
        "0" * 32 + "-2-5-night.png.tmp",
        "." + "0" * 32 + "-2-5.png.token.tmp",
        "../" + "0" * 32 + "-2-5.png",
        "nested/" + "0" * 32 + "-2-5.png",
    ],
)
def test_parse_authoritative_filename_rejects_alias_temp_and_malformed_shape(
    filename,
):
    assert parse_authoritative_cache_filename(filename) is None


def test_scheduler_reuse_expires_on_invalidation_and_never_authorizes_a_display(tmp_path):
    catalog = CacheCatalog(tmp_path)
    instance = _instance()
    path = Path(authoritative_cache_path(tmp_path, instance.instance_uuid, 2, 5, "day"))
    state = InstanceRuntimeState()
    with CacheCatalog.scheduler_scan():
        assert catalog.resolve_for_schedule(instance, "day", state) is None
        _write_png(path)
        candidate = catalog.resolve_for_schedule(instance, "day", state)
        assert candidate is not None
        assert catalog.resolve_for_schedule(instance, "day", state, exact_theme_only=True) is candidate
        path.write_bytes(b"broken")
        # The planner has metadata only. File use still has its own checks.
        assert catalog.resolve_exact(instance, "day", state) is None
        assert catalog.load_image(candidate) is None
        catalog.invalidate(candidate)
        assert catalog.resolve_for_schedule(instance, "day", state) is None
        _write_png(path)
        assert catalog.resolve_for_schedule(instance, "day", state)
    path.write_bytes(b"changed on the next turn")
    with CacheCatalog.scheduler_scan():
        assert catalog.resolve_for_schedule(instance, "day", state) is None


def test_scheduler_does_not_share_fallback_with_exact_theme_or_changed_instance(tmp_path):
    catalog = CacheCatalog(tmp_path)
    inst = _instance()
    path = authoritative_cache_path(tmp_path, inst.instance_uuid, 2, 5, "night")
    _write_png(path)
    state = InstanceRuntimeState(last_good_cache=_last_good(mode="night"))
    with CacheCatalog.scheduler_scan():
        assert catalog.resolve_for_schedule(inst, "day", state).theme_mode == "night"
        assert catalog.resolve_for_schedule(inst, "day", state, exact_theme_only=True) is None
        assert catalog.resolve_for_schedule(inst, "night", state, exact_theme_only=True)
        assert catalog.resolve_for_schedule(_instance(revision=6), "night", state) is None
        assert catalog.resolve_for_schedule(_instance(generation=3), "night", state) is None
        assert CacheCatalog(tmp_path / "other").resolve_for_schedule(inst, "night", state) is None
        newer = InstanceRuntimeState(last_good_cache=LastGoodCacheState(
            theme_mode="night", structural_generation=2, settings_revision=5,
            promoted_at="2099-01-01T00:00:00+00:00",
        ))
        assert catalog.resolve_for_schedule(inst, "night", newer) is None


def test_scheduler_scan_is_local_and_does_not_outlive_errors(tmp_path):
    catalog = CacheCatalog(tmp_path)
    inst = _instance()
    state = InstanceRuntimeState()
    path = Path(authoritative_cache_path(tmp_path, inst.instance_uuid, 2, 5, "day"))
    _write_png(path)
    with pytest.raises(RuntimeError, match="stop"), CacheCatalog.scheduler_scan():
        assert catalog.resolve_for_schedule(inst, "day", state)
        path.write_bytes(b"changed externally")
        with CacheCatalog.scheduler_scan():
            assert catalog.resolve_for_schedule(inst, "day", state) is None
        raise RuntimeError("stop")
    assert catalog.resolve_for_schedule(inst, "day", state) is None


def test_public_identity_prefix_matches_authoritative_path(tmp_path):
    prefix = cache_identity_prefix("instance-one")
    path = Path(authoritative_cache_path(tmp_path, "instance-one", 7, 9, "day"))

    assert len(prefix) == 32
    assert path.name == f"{prefix}-7-9-day.png"
    assert parse_authoritative_cache_filename(path.name).uuid_hash_prefix == prefix


def test_current_theme_exact_revision_wins_over_last_good(tmp_path):
    root = tmp_path / ".refresh-cache"
    instance = _instance()
    current = authoritative_cache_path(root, "instance-one", 2, 5, "night")
    previous = authoritative_cache_path(root, "instance-one", 2, 5, "day")
    _write_png(current, "black")
    _write_png(previous, "white")
    state = InstanceRuntimeState(last_good_cache=_last_good(mode="day"))

    candidate = CacheCatalog(root).resolve(instance, "night", state)

    assert candidate is not None
    assert candidate.theme_mode == "night"
    assert candidate.cache_path == current


def test_exact_theme_older_than_last_good_promotion_is_ineligible(tmp_path):
    root = tmp_path / ".refresh-cache"
    instance = _instance()
    current = authoritative_cache_path(root, "instance-one", 2, 5, "night")
    previous = authoritative_cache_path(root, "instance-one", 2, 5, "day")
    _write_png(current, "black")
    _write_png(previous, "white")
    stale_time = datetime.fromisoformat("2026-07-08T10:00:00+00:00").timestamp()
    os.utime(current, (stale_time, stale_time))
    state = InstanceRuntimeState(last_good_cache=_last_good(mode="day"))
    catalog = CacheCatalog(root)

    assert catalog.resolve_exact(instance, "night", state) is None
    candidate = catalog.resolve(instance, "night", state)
    assert candidate is not None
    assert candidate.theme_mode == "day"
    assert candidate.cache_path == previous


def test_same_theme_cache_must_match_its_recorded_promotion_time(tmp_path):
    root = tmp_path / ".refresh-cache"
    instance = _instance()
    current = authoritative_cache_path(root, "instance-one", 2, 5, "night")
    _write_png(current, "black")
    stale_time = datetime.fromisoformat("2026-07-08T10:00:00+00:00").timestamp()
    os.utime(current, (stale_time, stale_time))
    state = InstanceRuntimeState(last_good_cache=_last_good(mode="night"))

    assert CacheCatalog(root).resolve_exact(instance, "night", state) is None


def test_last_good_same_revision_is_used_when_current_theme_cache_is_missing(
    tmp_path,
):
    root = tmp_path / ".refresh-cache"
    instance = _instance()
    previous = authoritative_cache_path(root, "instance-one", 2, 5, "day")
    _write_png(previous)
    state = InstanceRuntimeState(last_good_cache=_last_good(mode="day"))

    candidate = CacheCatalog(root).resolve(instance, "night", state)

    assert candidate is not None
    assert candidate.theme_mode == "day"
    assert candidate.promoted_at == "2026-07-09T10:00:00+00:00"
    assert candidate.cache_path == previous


def test_exact_theme_resolution_rejects_opposite_last_good_rollback(tmp_path):
    root = tmp_path / ".refresh-cache"
    instance = _instance()
    previous = authoritative_cache_path(root, "instance-one", 2, 5, "day")
    _write_png(previous)
    state = InstanceRuntimeState(last_good_cache=_last_good(mode="day"))
    catalog = CacheCatalog(root)

    assert catalog.resolve(instance, "night", state).theme_mode == "day"
    assert catalog.resolve_exact(instance, "night", state) is None


def test_exact_theme_resolution_rejects_unsuffixed_migration_rollback(tmp_path):
    root = tmp_path / ".refresh-cache"
    instance = _instance()
    migration = authoritative_cache_path(root, "instance-one", 2, 5, None)
    _write_png(migration)
    catalog = CacheCatalog(root)

    assert catalog.resolve(
        instance,
        "night",
        InstanceRuntimeState(),
    ).theme_mode is None
    assert catalog.resolve_exact(
        instance,
        "night",
        InstanceRuntimeState(),
    ) is None


def test_exact_theme_resolution_returns_only_current_exact_revision(tmp_path):
    root = tmp_path / ".refresh-cache"
    instance = _instance()
    current = authoritative_cache_path(root, "instance-one", 2, 5, "night")
    _write_png(current)
    state = InstanceRuntimeState(last_good_cache=_last_good(mode="night"))

    candidate = CacheCatalog(root).resolve_exact(instance, "night", state)

    assert candidate is not None
    assert candidate.theme_mode == "night"
    assert candidate.cache_path == current
    assert candidate.promoted_at == "2026-07-09T10:00:00+00:00"


def test_old_settings_revision_and_name_alias_are_never_displayable(tmp_path):
    root = tmp_path / ".refresh-cache"
    instance = _instance(revision=5)
    old = authoritative_cache_path(root, "instance-one", 2, 4, "night")
    alias = tmp_path / "weather_My_Weather.png"
    _write_png(old)
    _write_png(alias)
    catalog = CacheCatalog(root)

    assert catalog.resolve(instance, "night", InstanceRuntimeState()) is None
    assert catalog.validate(
        DisplayCacheCandidate(
            instance_uuid="instance-one",
            structural_generation=2,
            settings_revision=5,
            theme_mode="night",
            cache_path=str(alias),
            promoted_at=None,
        )
    ) is False


def test_corrupt_png_is_ineligible_and_validation_cache_invalidates_on_stat_change(
    tmp_path,
):
    root = tmp_path / ".refresh-cache"
    path = authoritative_cache_path(root, "instance-one", 2, 5, None)
    _write_png(path)
    candidate = DisplayCacheCandidate(
        instance_uuid="instance-one",
        structural_generation=2,
        settings_revision=5,
        theme_mode=None,
        cache_path=path,
        promoted_at=None,
    )
    catalog = CacheCatalog(root)

    assert catalog.validate(candidate) is True
    Path(path).write_bytes(b"not-a-png-and-a-different-size")
    os.utime(path, None)
    assert catalog.validate(candidate) is False


def test_non_theme_unsuffixed_authoritative_cache_is_displayable(tmp_path):
    root = tmp_path / ".refresh-cache"
    instance = _instance()
    path = authoritative_cache_path(root, "instance-one", 2, 5)
    _write_png(path)

    candidate = CacheCatalog(root).resolve(
        instance,
        None,
        InstanceRuntimeState(),
    )

    assert candidate is not None
    assert candidate.theme_mode is None
    assert candidate.cache_path == path


def test_candidate_path_cannot_escape_refresh_cache_root(tmp_path):
    root = tmp_path / ".refresh-cache"
    root.mkdir()
    outside = tmp_path / "outside.png"
    _write_png(outside)
    candidate = DisplayCacheCandidate(
        instance_uuid="instance-one",
        structural_generation=2,
        settings_revision=5,
        theme_mode=None,
        cache_path=str(root / ".." / outside.name),
        promoted_at=None,
    )
    catalog = CacheCatalog(root)

    assert catalog.validate(candidate) is False

    symlink_path = Path(
        authoritative_cache_path(root, "instance-one", 2, 5, None)
    )
    try:
        symlink_path.symlink_to(outside)
    except (OSError, NotImplementedError):
        return
    linked = DisplayCacheCandidate(
        instance_uuid="instance-one",
        structural_generation=2,
        settings_revision=5,
        theme_mode=None,
        cache_path=str(symlink_path),
        promoted_at=None,
    )
    assert catalog.validate(linked) is False


def test_validation_rejects_symlink_swap_before_pillow_decode(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / ".refresh-cache"
    inside = Path(
        authoritative_cache_path(root, "instance-one", 2, 5, None)
    )
    outside = tmp_path / "outside.png"
    _write_png(inside, "white")
    outside.write_bytes(inside.read_bytes())
    inside_stat = inside.stat()
    os.utime(
        outside,
        ns=(inside_stat.st_atime_ns, inside_stat.st_mtime_ns),
    )
    candidate = DisplayCacheCandidate(
        instance_uuid="instance-one",
        structural_generation=2,
        settings_revision=5,
        theme_mode=None,
        cache_path=str(inside),
        promoted_at=None,
    )
    real_open = cache_catalog_module.Image.open
    swapped = False

    probe = inside.parent / "symlink-probe"
    try:
        probe.symlink_to(Path("..") / outside.name)
    except OSError as exc:
        pytest.skip(f"file symlinks are unavailable on this platform: {exc}")
    else:
        probe.unlink()

    def swap_before_decode(target, *args, **kwargs):
        nonlocal swapped
        if not swapped:
            inside.unlink()
            inside.symlink_to(Path("..") / outside.name)
            swapped = True
            assert inside.is_symlink()
        return real_open(target, *args, **kwargs)

    monkeypatch.setattr(cache_catalog_module.Image, "open", swap_before_decode)

    assert CacheCatalog(root).validate(candidate) is False
    assert swapped is True


def test_validation_binds_decode_to_opened_file_descriptor(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / ".refresh-cache"
    inside = Path(
        authoritative_cache_path(root, "instance-one", 2, 5, None)
    )
    replacement = tmp_path / "replacement.png"
    _write_png(inside, "white")
    replacement.write_bytes(inside.read_bytes())
    inside_stat = inside.stat()
    os.utime(
        replacement,
        ns=(inside_stat.st_atime_ns, inside_stat.st_mtime_ns),
    )
    candidate = DisplayCacheCandidate(
        instance_uuid="instance-one",
        structural_generation=2,
        settings_revision=5,
        theme_mode=None,
        cache_path=str(inside),
        promoted_at=None,
    )
    real_image_open = cache_catalog_module.Image.open
    real_os_open = cache_catalog_module.os.open
    real_fstat = cache_catalog_module.os.fstat
    open_calls = []
    fstat_calls = []
    swapped = False

    def observed_os_open(*args, **kwargs):
        open_calls.append((args, kwargs))
        return real_os_open(*args, **kwargs)

    def observed_fstat(fd):
        fstat_calls.append(fd)
        return real_fstat(fd)

    def replace_before_decode(target, *args, **kwargs):
        nonlocal swapped
        if not swapped:
            os.replace(replacement, inside)
            swapped = True
        return real_image_open(target, *args, **kwargs)

    monkeypatch.setattr(cache_catalog_module.os, "open", observed_os_open)
    monkeypatch.setattr(cache_catalog_module.os, "fstat", observed_fstat)
    monkeypatch.setattr(
        cache_catalog_module.Image,
        "open",
        replace_before_decode,
    )

    result = CacheCatalog(root).validate(candidate)

    assert result is False
    assert open_calls
    assert len(fstat_calls) >= 2
    if os.name != "nt":
        assert swapped is True


def test_load_image_returns_a_copy_from_the_validated_bound_descriptor(tmp_path):
    root = tmp_path / ".refresh-cache"
    path = authoritative_cache_path(root, "instance-one", 2, 5, None)
    _write_png(path, "red")
    candidate = DisplayCacheCandidate(
        instance_uuid="instance-one",
        structural_generation=2,
        settings_revision=5,
        theme_mode=None,
        cache_path=path,
        promoted_at=None,
    )

    loader = getattr(CacheCatalog(root), "load_image", None)

    assert callable(loader)
    image = loader(candidate)
    assert image is not None
    try:
        assert image.getpixel((0, 0)) == (255, 0, 0)
    finally:
        image.close()
