"""The normal playlist must not reuse yesterday's countdown or live webcast label."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.orbital_signal import orbital_signal as orbital
from plugins.plugin_manifest import PluginManifest
from runtime.refresh_contracts import CommandSource, JobStatus, RefreshIntent
from runtime.refresh_policy import ResourceSample
from refresh_task import RefreshTask
import refresh_task
from tests.test_refresh_task import (
    PresentationTransactionDisplayManager, RuntimeClock, RuntimeDeviceConfig,
    _queue_and_process, _runtime_playlist, _runtime_plugin_data, _write_runtime_theme_cache,
)


@pytest.mark.parametrize("source", ["recent", "expired", "missing", "partial"])
def test_rotation_redraws_the_local_orbital_snapshot_without_refresh_or_fixture_rows(tmp_path, monkeypatch, source):
    now = datetime(2026, 12, 10, 22, 0, tzinfo=timezone.utc)
    clock = RuntimeClock(wall=now.timestamp())
    manifest = PluginManifest.from_path(Path(orbital.__file__).with_name("plugin-info.json"))
    config = {"id": orbital.PLUGIN_ID, "_manifest": manifest}
    data = _runtime_plugin_data(orbital.PLUGIN_ID, "Orbital", latest_refresh_time=None)
    data["plugin_settings"].update({"themeMode": "day", "forceRefresh": True})
    playlist = _runtime_playlist(data)
    device = RuntimeDeviceConfig(tmp_path / "display", [playlist])
    device.config.update(theme_mode="day", active_theme="day")
    device.get_resolution = lambda: (800, 480)
    device.get_plugin = lambda _key: config
    display = PresentationTransactionDisplayManager()
    task = RefreshTask(device, display, clock=clock.monotonic, wall_clock=clock.wall_time)
    monkeypatch.setattr(task, "_get_current_datetime", lambda: now)
    monkeypatch.setattr(task, "_resource_sample", lambda: ResourceSample(available_mb=512, swap_percent=0))
    instance = playlist.plugins[0].snapshot()
    formal = _write_runtime_theme_cache(task, instance, "day", Image.new("RGB", (800, 480), "magenta"))
    plugin = orbital.OrbitalSignal(config)
    root = tmp_path / "source"
    monkeypatch.setenv("ORBITAL_SIGNAL_CACHE_DIR", str(root))
    monkeypatch.setattr(plugin, "_now_for_device", lambda _config: now)
    monkeypatch.setattr(refresh_task, "get_plugin_instance", lambda _config: plugin)
    saved = now - (timedelta(days=2) if source == "expired" else timedelta(minutes=10))
    snapshot = plugin._fixture_payload(saved)
    snapshot["status"].update(aggregate="live", sources={"launches": "live", "markets": "live"})
    snapshot["launches"] = [dict(snapshot["launches"][0], webcast_live=True)]
    if source == "partial":
        snapshot["status"]["sources"]["launches"] = "fixture"
    if source != "missing":
        plugin._write_json(plugin._cache_dir() / "aggregate.json", snapshot)

    def forbidden(*_a, **_kw):
        pytest.fail("a local redraw must not fetch, publish caches or run eviction")

    device.load_env_key = forbidden
    for method in ("_resolve_source", "_write_json", "managed_cache_namespace"):
        monkeypatch.setattr(plugin, method, forbidden)
    captions = []
    text = ImageDraw.ImageDraw.text

    def record(draw, xy, value, *args, **kwargs):
        captions.append(value)
        return text(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)

    def on_disk():
        return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in [formal, *root.rglob("*")]}

    before = on_disk()
    command = task._playlist_command(
        playlist.name, instance, source=CommandSource.SCHEDULER, intent=RefreshIntent.DISPLAY_CACHE,
        force=False, display_cached_only=True, cache_theme_mode="day", current_dt=now,
    )
    assert _queue_and_process(task, command).job.status is JobStatus.SUCCEEDED
    assert len(display.calls) == 1
    assert display.calls[0]["image"].getpixel((0, 0)) != (255, 0, 255)
    assert ("NEXT LAUNCH" in captions) == (source == "recent")
    assert ("NO LAUNCH DATA" in captions) == (source != "recent")
    assert ("NO MARKET DATA" in captions) == (source == "missing")
    assert "LIVE DATA" not in captions
    assert on_disk() == before
    assert root.exists() == (source != "missing")


def test_read_only_artwork_obeys_expiry_and_never_leaves_its_directory(tmp_path, monkeypatch):
    directory = tmp_path / "photos"
    directory.mkdir()
    artwork = orbital.launch_photo.CachedArtwork(directory, 7200)
    path = directory / "photo.png"
    (tmp_path / "secret.png").write_bytes(b"private")
    path.write_bytes(b"current")
    assert artwork.get_bytes("../secret", suffix=".png") is None
    assert artwork.get_bytes("photo", suffix=".png") == b"current"
    future = max(path.stat().st_mtime, path.stat().st_atime) + 7201
    monkeypatch.setattr(orbital.launch_photo.time, "time", lambda: future)
    assert artwork.get_bytes("photo", suffix=".png") is None
    assert path.read_bytes() == b"current"
