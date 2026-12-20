"""Rendering Weather may discard decoded package art, never saved provider data."""

import gc
import weakref

from PIL import Image

from plugins.live_radar.live_radar import LiveRadar
from runtime.refresh_contracts import JobStatus
from runtime.refresh_policy import ResourceSample
from tests.test_weather_display_schedule import weather_runtime
from tests.test_weather_rotation_resource_deferral import _WeatherProvider
from utils.decoded_art import decoded_art_cache, release_decoded_art
from utils.local_wordmark import _load_source_logo, _sized_source_logo, load_source_logo


def test_weather_releases_only_rebuildable_masters_before_admission(tmp_path, monkeypatch):
    task, _, _, now = weather_runtime(tmp_path, monkeypatch, cached=True)
    command = task._select_cached_display_command(now)
    path = tmp_path / "mark.png"
    Image.new("RGBA", (512, 128), "navy").save(path)
    original = path.read_bytes()
    scaled = load_source_logo(path, 16)
    info = path.stat()
    master = weakref.ref(_load_source_logo(str(path), info.st_mtime_ns, info.st_size))
    scene = LiveRadar._load_live_backdrop("steady")
    pixels = scene.tobytes()
    task._run_memory_maintenance("refresh-command-finally", force=True)
    assert master() is not None
    assert LiveRadar._load_live_backdrop("steady") is scene
    sizes = _sized_source_logo.cache_info()

    observed = []

    def sample():
        observed.append(master() is None)
        return ResourceSample(available_mb=110, swap_percent=15)

    monkeypatch.setattr(task, "_resource_sample", sample)
    task.refresh_queue.submit(command)
    task._execute_queue_entry(task.refresh_queue.take(timeout=0))
    job = task.refresh_queue.get_entry(command.id).job
    assert job.status is JobStatus.CANCELED and job.error_code == "weather_browser_start_margin"
    assert observed[0] and master() is None
    assert path.read_bytes() == original
    assert load_source_logo(path, 16).tobytes() == scaled.tobytes()
    assert _sized_source_logo.cache_info().hits == sizes.hits + 1
    # A consumer that still holds the picture must be able to finish drawing.
    assert scene.tobytes() == pixels
    reloaded = LiveRadar._load_live_backdrop("steady")
    assert reloaded is not scene and reloaded.tobytes() == pixels


def test_reclamation_does_not_pin_a_discarded_loader():
    @decoded_art_cache(maxsize=1)
    def decode():
        return Image.new("RGB", (12, 12))

    reference = weakref.ref(decode())
    del decode
    gc.collect()
    assert reference() is None
    release_decoded_art()


def test_recovered_margin_admits_weather_in_the_same_turn(tmp_path, monkeypatch):
    task, _, instance, now = weather_runtime(tmp_path, monkeypatch, cached=True)
    command = task._select_cached_display_command(now)
    master = weakref.ref(LiveRadar._load_live_backdrop("quiet"))
    assert master() is not None
    monkeypatch.setattr(task, "_resource_sample", lambda: ResourceSample(
        available_mb=144 if master() is not None else 156, swap_percent=15,
    ))
    monkeypatch.setattr("refresh_task.get_plugin_instance", lambda _: _WeatherProvider())
    task.refresh_queue.submit(command)
    task._execute_queue_entry(task.refresh_queue.take(timeout=0))
    assert task.refresh_queue.get_entry(command.id).job.status is JobStatus.SUCCEEDED
    assert task.runtime_state.snapshot().displayed_instance_uuid == instance.instance_uuid
