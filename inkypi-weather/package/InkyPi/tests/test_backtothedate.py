import hashlib
import json
import os
import struct
import sys
import time
import uuid
import zlib
from io import BytesIO
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.backtothedate.backtothedate import BacktotheDate
from plugins.backtothedate import backtothedate as backtothedate_module
from plugins.backtothedate import presentation_bank as presentation_bank_module
from plugins.backtothedate.presentation_bank import (
    MEDIA_BUDGET,
    MEDIA_MAX_OBJECT_BYTES,
)
from plugins.base_plugin.presentation import (
    PresentationMode,
    PresentationRequestContext,
    bind_presentation_instance_identity,
    get_presentation_instance_uuid,
)
from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance
from runtime.runtime_state import PresentationCommitReceipt
from runtime.bounded_parallel_stage import BoundedParallelStageRunner
from runtime.long_task_executor import InstanceIdentity, bind_long_task_runtime
from runtime.plugin_deferral import PluginRefreshDeferred
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
from runtime.resource_governor import RuntimeResourceGovernor
from utils.http_client import HttpClient


TEST_STATE_ROOT = Path(__file__).resolve().parents[4] / ".tmp" / "backtothedate_tests"


class DeviceConfig:
    def get_resolution(self):
        return (800, 480)

    def get_config(self, key, default=None):
        if key == "orientation":
            return "horizontal"
        return default


class FakeImageLoader:
    def __init__(self, image):
        self.images = image if isinstance(image, list) else [image]
        self.calls = []

    def from_url(self, url, dimensions, timeout_ms=40000, resize=True, headers=None):
        self.calls.append({
            "url": url,
            "dimensions": dimensions,
            "timeout_ms": timeout_ms,
            "resize": resize,
            "headers": headers,
        })
        index = min(len(self.calls) - 1, len(self.images) - 1)
        return self.images[index].copy()


def _use_image_loader(plugin, loader):
    # Bank/layout tests fake the provider download seam. Dedicated transport
    # tests below exercise the real bounded HTTP and safe decoding path.
    plugin.image_loader = loader
    plugin._load_poster_image = lambda url, dimensions: plugin.image_loader.from_url(
        url, dimensions, timeout_ms=40000, resize=False,
        headers=backtothedate_module.REQUEST_HEADERS,
    )


def make_plugin(name, base=None):
    plugin = BacktotheDate({"id": "backtothedate"})
    base = Path(base) if base is not None else TEST_STATE_ROOT / f"{name}-{uuid.uuid4().hex}"
    base.mkdir(parents=True, exist_ok=True)

    def plugin_dir(path=None):
        return str(base / path) if path else str(base)

    plugin.get_plugin_dir = plugin_dir
    return plugin


def _poster(index):
    return {
        "page_url": f"https://chineseposters.net/posters/bank-{index}",
        "image_url": f"https://chineseposters.net/sites/default/files/images/bank-{index}.jpg",
        "title": f"Bank poster {index}",
    }


@pytest.mark.parametrize("cancelled", [False, True, "at_refill_deadline"])
def test_data_refill_propagates_shared_deadline_without_search_fallback(monkeypatch, tmp_path, cancelled):
    plugin = make_plugin("expired-refill", base=tmp_path)
    settings = bind_presentation_instance_identity(
        {"sourceMode": "mao_era", "maxPage": 0, "attempts": 1},
        "deadline-instance",
    )
    now = [0.0]
    deadline = 300.0 if cancelled == "at_refill_deadline" else 10.0
    context = TaskContext.never_cancelled(deadline_monotonic=deadline, clock=lambda: now[0])
    fetches = []

    def expire_during_fetch(url, params=None):
        fetches.append(url)
        if cancelled:
            context.cancel_event.set()
            if cancelled == "at_refill_deadline":
                now[0] = backtothedate_module.REFILL_BUDGET_SECONDS
        else:
            now[0] = 10.0
        context.raise_if_cancelled()

    monkeypatch.setattr(plugin, "_fetch_text", expire_during_fetch)
    with bind_long_task_runtime(context, InstanceIdentity("deadline-instance", 1, 1)):
        expected = TaskCancelled if cancelled else TaskDeadlineExceeded
        with pytest.raises(expected) as caught:
            plugin.generate_image(settings, DeviceConfig())
    assert type(caught.value) is expected
    assert len(fetches) == 1


def test_refill_budget_saves_completed_media_and_preserves_current_pending(monkeypatch, tmp_path):
    plugin = make_plugin("partial-refill", base=tmp_path)
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    plugin.prepare_presentation(
        settings, DeviceConfig(), request=_request("d" * 32), resolved_theme_context=None,
    )
    state = _state_json(plugin)
    profile = _active_profile(state)
    current = json.loads(json.dumps(profile["current_selection"]))
    pending = json.loads(json.dumps(profile["pending_selection"]))
    protected = set(current["media_keys"]) | set(pending["media_keys"])
    profile["records"] = [item for item in profile["records"] if item["media_key"] in protected]
    plugin._write_state(state)
    count_before = len(profile["records"])
    now = [0.0]
    context = TaskContext.never_cancelled(deadline_monotonic=300.0, clock=lambda: now[0])
    calls = []

    def slow_select(_settings):
        calls.append(len(calls) + 100)
        now[0] += backtothedate_module.REFILL_BUDGET_SECONDS / 2
        return _poster(calls[-1])

    monkeypatch.setattr(plugin, "_select_random_poster", slow_select)
    with bind_long_task_runtime(context, InstanceIdentity(get_presentation_instance_uuid(settings), 1, 1)):
        with pytest.raises(PluginRefreshDeferred) as caught:
            plugin.generate_image(settings, DeviceConfig())

    assert caught.value.reason == "backtothedate_refill_budget"
    assert caught.value.minimum_seconds == 300
    after = _active_profile(_state_json(plugin))
    assert len(calls) == 2
    assert len(after["records"]) == count_before + 1
    assert after["current_selection"] == current
    assert after["pending_selection"] == pending
    assert after.get("last_provider_status") == profile.get("last_provider_status")
    assert now[0] == backtothedate_module.REFILL_BUDGET_SECONDS


def test_refill_budget_allows_observed_slow_theme_fallback_to_make_progress(monkeypatch, tmp_path):
    plugin = make_plugin("slow-theme-progress", base=tmp_path)
    settings = bind_presentation_instance_identity(
        {"sourceMode": "mao_era", "maxPage": 0}, "slow-theme-instance",
    )
    now = [0.0]
    context = TaskContext.never_cancelled(deadline_monotonic=300.0, clock=lambda: now[0])
    calls = []

    def fetch(url, params=None):
        calls.append(url)
        if "/themes/" in url:
            now[0] += 45.0 / len(backtothedate_module.MAO_ERA_THEME_URLS)
            return "<p>No candidate poster</p>"
        now[0] += 1
        if url.endswith("/posters/posters"):
            return '<a href="/posters/bank-0">Poster</a>'
        return '<h1>Poster</h1><img src="/sites/default/files/images/bank-0.jpg">'

    monkeypatch.setattr(plugin, "_fetch_text", fetch)
    _use_image_loader(plugin, FakeImageLoader(Image.new("RGB", (200, 400), "blue")))
    with bind_long_task_runtime(context, InstanceIdentity("slow-theme-instance", 1, 1)):
        with pytest.raises(PluginRefreshDeferred):
            plugin.generate_image(settings, DeviceConfig())

    profile = _active_profile(_state_json(plugin))
    assert len(profile["records"]) == 1
    assert profile["current_selection"] is None
    assert profile["pending_selection"] is None
    assert any(url.endswith("/posters/posters") for url in calls)
    assert now[0] < backtothedate_module.REFILL_BUDGET_SECONDS + 5


def test_poster_transport_shares_deadline_and_decodes_jpeg_orientation(monkeypatch, tmp_path):
    plugin = make_plugin("bounded-transport", base=tmp_path)
    stream = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (40, 20), "red").save(stream, "JPEG", exif=exif)
    requests = []
    context = TaskContext.never_cancelled(deadline_monotonic=100.0, clock=lambda: 0.0)

    class Client:
        def request_text(self, method, url, **kwargs):
            requests.append((method, url, kwargs))
            return SimpleNamespace(data="example")

        def request_bytes(self, method, url, **kwargs):
            requests.append((method, url, kwargs))
            return SimpleNamespace(data=stream.getvalue())

    monkeypatch.setattr(backtothedate_module, "get_http_client", Client)
    with bind_long_task_runtime(context, InstanceIdentity("transport-instance", 1, 1)):
        assert plugin._fetch_text(backtothedate_module.POSTERS_URL) == "example"
        image = plugin._load_poster_image(_poster(0)["image_url"], (800, 480))
    assert image.size == (20, 40)
    assert image.mode == "RGB"
    assert all(item[2]["context"] is context for item in requests)
    assert requests[0][2]["max_bytes"] == 2 * 1024 * 1024
    assert requests[1][2]["max_bytes"] == 12 * 1024 * 1024


@pytest.mark.parametrize("media", [False, True])
def test_refill_deadline_closes_real_http_stream_without_retry(monkeypatch, tmp_path, media):
    plugin = make_plugin("stream-deadline", base=tmp_path)
    now = [0.0]
    context = TaskContext.never_cancelled(deadline_monotonic=300.0, clock=lambda: now[0])
    requests = []

    class Response:
        status_code = 200
        headers = {}
        closed = False

        def iter_content(self, chunk_size):
            now[0] = backtothedate_module.REFILL_BUDGET_SECONDS
            yield b"slow provider response"

        def close(self):
            self.closed = True

    response = Response()

    class Session:
        def request(self, method, url, **kwargs):
            requests.append((method, url, kwargs))
            return response

    client = HttpClient(session=Session())
    monkeypatch.setattr(backtothedate_module, "get_http_client", lambda: client)
    settings = {"sourceMode": "mao_era", "maxPage": 0}
    if media:
        settings["posterImageUrl"] = _poster(0)["image_url"]
    settings = bind_presentation_instance_identity(settings, "stream-instance")
    with bind_long_task_runtime(context, InstanceIdentity("stream-instance", 1, 1)):
        with pytest.raises(PluginRefreshDeferred):
            plugin.generate_image(settings, DeviceConfig())

    assert response.closed
    assert len(requests) == 1
    assert requests[0][2]["stream"] is True
    assert now[0] == backtothedate_module.REFILL_BUDGET_SECONDS


def _hydrate_bank(
    plugin,
    monkeypatch,
    *,
    fit_mode="contain",
    image_size=(200, 400),
    offset=0,
    instance_uuid=None,
):
    posters = [_poster(index + offset) for index in range(30)]
    candidates = iter(posters)
    sizes = image_size if isinstance(image_size, list) else [image_size] * 30
    loader = FakeImageLoader(
        [Image.new("RGB", size, (index, 40, 80)) for index, size in enumerate(sizes)]
    )
    _use_image_loader(plugin, loader)
    monkeypatch.setattr(plugin, "_select_random_poster", lambda _settings: next(candidates))
    settings = bind_presentation_instance_identity(
        {
            "fitMode": fit_mode,
            "sourceMode": "all_archive",
            "maxPage": 0,
        },
        instance_uuid or f"test-instance-{Path(plugin.get_plugin_dir()).name}",
    )
    image = plugin.generate_image(settings, DeviceConfig())
    return settings, posters, loader, image


def _request(request_id, *, origin="origin-display"):
    return PresentationRequestContext(
        request_id=request_id,
        requested_at="2026-07-12T10:00:00+00:00",
        origin_display_commit_id=origin,
        last_receipt=None,
    )


def _preview_settings(settings):
    return {**settings, "_inkypiStatelessPreview": True}


def _receipt(request_id, *, display="prepared-display", committed_at="2026-07-12T10:01:00+00:00"):
    return PresentationCommitReceipt(
        request_id=request_id,
        committed_at=committed_at,
        display_commit_id=display,
        structural_generation=1,
        settings_revision=1,
        theme_mode=None,
    )


def _state_json(plugin):
    return json.loads(plugin._state_path().read_text(encoding="utf-8"))


def _active_profile(state):
    return state["profiles"][state["active_fingerprint"]]


def _pending(profile, request_id):
    pending = profile["pending_selection"]
    assert pending["request_id"] == request_id
    return pending


def _selection_posters(profile, selection):
    records = {record["media_key"]: record for record in profile["records"]}
    return [records[key] for key in selection["media_keys"]]


def _minimal_png(width, height):
    def chunk(kind, payload):
        checksum = zlib.crc32(kind + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", checksum)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(b""))
        + chunk(b"IEND", b"")
    )


def test_triptych_selection_falls_back_to_one_portrait_when_bank_is_partial():
    plugin = make_plugin("partial-triptych-bank")
    settings = bind_presentation_instance_identity(
        {"fitMode": "triptych", "sourceMode": "all_archive", "maxPage": 0},
        "partial-triptych-instance",
    )
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    ready = [
        {
            "media_key": f"portrait-{index}",
            "page_url": f"https://example.com/poster-{index}",
            "image_url": f"https://example.com/poster-{index}.jpg",
            "width": 200,
            "height": 400,
        }
        for index in range(2)
    ]

    selection = bank.choose_selection({}, ready, "triptych", set(), set())

    assert selection["media_keys"] in (["portrait-0"], ["portrait-1"])


def test_data_hydrates_bank_without_consuming_discard_or_last_displayed_state(monkeypatch):
    plugin = make_plugin("data-bank")
    legacy = {
        "discarded_page_urls": ["https://chineseposters.net/posters/already-seen"],
        "discarded_image_urls": [
            "https://chineseposters.net/sites/default/files/images/already-seen.jpg"
        ],
        "last_displayed_at": "2026-07-11T08:00:00+00:00",
    }
    plugin._write_state(legacy)
    before_bytes = plugin._state_path().read_bytes()

    settings, _posters, loader, image = _hydrate_bank(
        plugin,
        monkeypatch,
        fit_mode="triptych",
    )

    after_bytes = plugin._state_path().read_bytes()
    state = _state_json(plugin)
    assert before_bytes != after_bytes
    assert state["discarded_page_urls"] == legacy["discarded_page_urls"]
    assert state["discarded_image_urls"] == legacy["discarded_image_urls"]
    assert state["last_displayed_at"] == legacy["last_displayed_at"]
    profile = _active_profile(state)
    assert len(profile["records"]) == 24
    assert len(profile["current_selection"]["media_keys"]) == 3
    assert profile["pending_selection"] is None
    assert len(loader.calls) == 24
    assert image.size == DeviceConfig().get_resolution()
    assert plugin.presentation_mode(settings) is PresentationMode.PREPARED_BANK


@pytest.mark.parametrize("force_key", ["forceRefresh", "force_refresh"])
def test_force_refresh_attempts_provider_for_full_bank_without_consuming_selection(
    monkeypatch,
    force_key,
):
    plugin = make_plugin(f"forced-full-bank-{force_key}")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    before = _state_json(plugin)
    before_profile = _active_profile(before)
    current = dict(before_profile["current_selection"])
    calls = []
    forced_poster = _poster(99)
    monkeypatch.setattr(
        plugin,
        "_select_random_poster",
        lambda _settings: calls.append("provider") or forced_poster,
    )
    _use_image_loader(plugin, FakeImageLoader(Image.new("RGB", (200, 400), "purple")))

    image = plugin.generate_image({**settings, force_key: "true"}, DeviceConfig())

    after = _state_json(plugin)
    profile = _active_profile(after)
    assert calls == ["provider"]
    assert profile["last_provider_status"] == "success"
    assert datetime.fromisoformat(profile["last_provider_attempt_at"]).tzinfo is not None
    assert profile["current_selection"] == current
    assert profile["pending_selection"] is None
    assert any(record["image_url"] == forced_poster["image_url"] for record in profile["records"])
    assert read_source_provenance(image) is SourceProvenance.FRESH_CACHE


def test_force_refresh_provider_error_marks_warm_bank_stale_and_skips_cache(monkeypatch):
    plugin = make_plugin("forced-provider-error")
    monkeypatch.setattr(presentation_bank_module.random, "shuffle", lambda _items: None)
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    monkeypatch.setattr(
        plugin,
        "_select_random_poster",
        lambda _settings: (_ for _ in ()).throw(RuntimeError("provider offline")),
    )

    image = plugin.generate_image(
        {**settings, "forceRefresh": "true"},
        DeviceConfig(),
    )

    profile = _active_profile(_state_json(plugin))
    assert profile["last_provider_status"] == "error"
    assert read_source_provenance(image) is SourceProvenance.STALE_CACHE
    assert image.info["inkypi_skip_cache"] is True


def test_warm_bank_presentation_has_zero_http_and_does_not_mark_seen_before_receipt(monkeypatch):
    plugin = make_plugin("warm-presentation")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    request = _request("a" * 32)
    before_state = _state_json(plugin)
    before_profile = _active_profile(before_state)
    current = _selection_posters(before_profile, before_profile["current_selection"])

    monkeypatch.setattr(
        plugin,
        "_fetch_text",
        lambda *_args, **_kwargs: pytest.fail("warm presentation must not fetch HTML"),
    )
    monkeypatch.setattr(
        plugin.image_loader,
        "from_url",
        lambda *_args, **_kwargs: pytest.fail("warm presentation must not fetch media"),
    )
    before_bytes = plugin._state_path().read_bytes()

    preparation = plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )

    after_bytes = plugin._state_path().read_bytes()
    state = _state_json(plugin)
    profile = _active_profile(state)
    pending = _selection_posters(profile, _pending(profile, request.request_id))
    discarded_pages = set(state.get("discarded_page_urls", []))
    discarded_images = set(state.get("discarded_image_urls", []))
    assert before_bytes != after_bytes
    assert preparation.changed is True
    assert preparation.request_id == request.request_id
    assert preparation.image.size == DeviceConfig().get_resolution()
    assert all(poster["page_url"] not in discarded_pages for poster in pending)
    assert all(poster["image_url"] not in discarded_images for poster in pending)
    assert all(poster["page_url"] in discarded_pages for poster in current)
    assert profile["last_applied_origin_commit_id"] == request.origin_display_commit_id
    assert profile["last_applied_request_id"] is None


def test_prepare_empty_warm_bank_returns_no_change_without_provider(monkeypatch):
    plugin = make_plugin("empty-warm-presentation")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    state = _state_json(plugin)
    profile = _active_profile(state)
    profile["records"] = []
    profile["current_selection"] = None
    profile["pending_selection"] = None
    plugin._write_state(state)
    request = _request("ab" * 16)
    monkeypatch.setattr(
        plugin,
        "_fetch_text",
        lambda *_args, **_kwargs: pytest.fail("cold presentation must not fetch HTML"),
    )
    monkeypatch.setattr(
        "plugins.backtothedate.backtothedate.get_http_client",
        lambda: pytest.fail("cold presentation must not open an HTTP session"),
    )
    monkeypatch.setattr(
        plugin.image_loader,
        "from_url",
        lambda *_args, **_kwargs: pytest.fail("cold presentation must not fetch media"),
    )

    preparation = plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )

    assert preparation.request_id == request.request_id
    assert preparation.changed is False
    assert preparation.image is None
    assert _active_profile(_state_json(plugin))["pending_selection"] is None


def test_prepare_all_expired_warm_bank_returns_no_change_without_provider(monkeypatch):
    plugin = make_plugin("expired-warm-presentation")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    state = _state_json(plugin)
    profile = _active_profile(state)
    expired_at = (datetime.now(timezone.utc) - timedelta(hours=49)).isoformat()
    for record in profile["records"]:
        record["downloaded_at"] = expired_at
    plugin._write_state(state)
    request = _request("ac" * 16)
    monkeypatch.setattr(
        plugin,
        "_fetch_text",
        lambda *_args, **_kwargs: pytest.fail("cold presentation must not fetch HTML"),
    )
    monkeypatch.setattr(
        "plugins.backtothedate.backtothedate.get_http_client",
        lambda: pytest.fail("cold presentation must not open an HTTP session"),
    )
    monkeypatch.setattr(
        plugin.image_loader,
        "from_url",
        lambda *_args, **_kwargs: pytest.fail("cold presentation must not fetch media"),
    )

    preparation = plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )

    assert preparation.request_id == request.request_id
    assert preparation.changed is False
    assert preparation.image is None
    assert _active_profile(_state_json(plugin))["pending_selection"] is None


def test_prepare_corrupt_state_still_fails_before_provider(monkeypatch):
    plugin = make_plugin("corrupt-warm-presentation")
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain", "sourceMode": "all_archive", "maxPage": 0},
        "corrupt-warm-presentation-instance",
    )
    plugin._state_path().write_text('{"profiles": [', encoding="utf-8")
    before = plugin._state_path().read_bytes()
    _use_image_loader(plugin, FakeImageLoader(Image.new("RGB", (200, 400), "red")))
    monkeypatch.setattr(
        plugin,
        "_fetch_text",
        lambda *_args, **_kwargs: pytest.fail("corrupt state must not fetch HTML"),
    )
    monkeypatch.setattr(
        "plugins.backtothedate.backtothedate.get_http_client",
        lambda: pytest.fail("corrupt state must not open an HTTP session"),
    )
    monkeypatch.setattr(
        plugin.image_loader,
        "from_url",
        lambda *_args, **_kwargs: pytest.fail("corrupt state must not fetch media"),
    )

    with pytest.raises(RuntimeError, match="state"):
        plugin.prepare_presentation(
            settings,
            DeviceConfig(),
            request=_request("ad" * 16),
            resolved_theme_context=None,
        )

    assert plugin._state_path().read_bytes() == before


def test_matching_display_receipt_marks_exact_posters_once(monkeypatch):
    plugin = make_plugin("matching-receipt")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    request = _request("b" * 32)
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    before = _state_json(plugin)
    before_profile = _active_profile(before)
    pending = _selection_posters(
        before_profile,
        _pending(before_profile, request.request_id),
    )
    receipt = _receipt(request.request_id)

    plugin.reconcile_presentation_receipt(settings, receipt)

    after = _state_json(plugin)
    after_profile = _active_profile(after)
    assert after["last_page_urls"] == [poster["page_url"] for poster in pending]
    assert after["last_image_urls"] == [poster["image_url"] for poster in pending]
    assert after["last_displayed_at"] == receipt.committed_at
    assert after_profile["last_applied_request_id"] == request.request_id
    assert after_profile["pending_selection"] is None
    committed_bytes = plugin._state_path().read_bytes()
    plugin.reconcile_presentation_receipt(settings, receipt)
    assert plugin._state_path().read_bytes() == committed_bytes


def test_canceled_or_foreign_receipt_never_marks_posters_seen(monkeypatch):
    plugin = make_plugin("foreign-receipt")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    foreign = _receipt("f" * 32, display="foreign-display")
    before_untrusted_origin = plugin._state_path().read_bytes()
    plugin.reconcile_presentation_receipt(settings, foreign)
    assert plugin._state_path().read_bytes() == before_untrusted_origin

    canceled = _request("c" * 32, origin="origin-canceled")
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=canceled,
        resolved_theme_context=None,
    )
    before_foreign = plugin._state_path().read_bytes()

    plugin.reconcile_presentation_receipt(settings, foreign)

    assert plugin._state_path().read_bytes() == before_foreign

    replacement = _request("d" * 32, origin="origin-replacement")
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=replacement,
        resolved_theme_context=None,
    )
    replacement_profile = _active_profile(_state_json(plugin))
    assert replacement_profile["pending_selection"]["request_id"] == replacement.request_id
    before_canceled_receipt = plugin._state_path().read_bytes()

    plugin.reconcile_presentation_receipt(
        settings,
        _receipt(canceled.request_id, display="late-canceled-display"),
    )

    assert plugin._state_path().read_bytes() == before_canceled_receipt


def test_triptych_receipt_commits_all_three_only_after_display(monkeypatch):
    plugin = make_plugin("triptych-receipt")
    settings, _posters, _loader, _image = _hydrate_bank(
        plugin,
        monkeypatch,
        fit_mode="triptych",
    )
    request = _request("e" * 32)

    preparation = plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )

    prepared = _state_json(plugin)
    prepared_profile = _active_profile(prepared)
    pending = _selection_posters(
        prepared_profile,
        _pending(prepared_profile, request.request_id),
    )
    assert preparation.changed is True
    assert len(pending) == 3
    assert all(
        poster["page_url"] not in prepared.get("discarded_page_urls", [])
        for poster in pending
    )

    plugin.reconcile_presentation_receipt(settings, _receipt(request.request_id))

    committed = _state_json(plugin)
    assert committed["last_page_urls"] == [poster["page_url"] for poster in pending]
    assert committed["last_image_urls"] == [poster["image_url"] for poster in pending]


def test_restart_reuses_pending_selection_without_choosing_another(monkeypatch):
    plugin = make_plugin("restart-pending")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    bank_type = type(plugin._presentation_bank(settings, DeviceConfig().get_resolution()))
    decoded = []
    original_load = bank_type.load_media
    def counted_load(bank, record, **kwargs):
        decoded.append(record["media_key"])
        return original_load(bank, record, **kwargs)
    monkeypatch.setattr(bank_type, "load_media", counted_load)
    # A new process remembers no decoded poster: its first preparation checks the whole bank.
    presentation_bank_module._DECODED_MEDIA.clear()
    request = _request("1" * 32)
    first = plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    pending_before = _pending(
        _active_profile(_state_json(plugin)),
        request.request_id,
    )
    state_bytes_before = plugin._state_path().read_bytes()
    first_decodes = len(decoded)
    decoded.clear()
    monkeypatch.setattr(bank_type, "ready_records", lambda *_a, **_k: pytest.fail("pending retry must not decode the whole bank"))

    restarted = make_plugin("restart-pending", base=plugin.get_plugin_dir())
    _use_image_loader(restarted, FakeImageLoader(Image.new("RGB", (1, 1), "red")))
    monkeypatch.setattr(
        restarted,
        "_fetch_text",
        lambda *_args, **_kwargs: pytest.fail("restart preparation must not fetch HTML"),
    )
    monkeypatch.setattr(
        restarted.image_loader,
        "from_url",
        lambda *_args, **_kwargs: pytest.fail("restart preparation must not fetch media"),
    )

    second = restarted.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )

    assert _pending(
        _active_profile(_state_json(restarted)),
        request.request_id,
    ) == pending_before
    assert restarted._state_path().read_bytes() == state_bytes_before
    assert first.image.tobytes() == second.image.tobytes()
    assert 0 < len(decoded) <= len(pending_before["media_keys"])
    assert first_decodes > len(decoded)
    print({"backtothedate_first_decodes": first_decodes, "pending_retry_decodes": len(decoded)})


def test_triptych_landscape_receipt_commits_only_single_rendered_poster(monkeypatch):
    plugin = make_plugin("triptych-landscape-receipt")
    settings, _posters, _loader, _image = _hydrate_bank(
        plugin,
        monkeypatch,
        fit_mode="triptych",
        image_size=(500, 260),
    )
    request = _request("2" * 32)

    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    prepared = _state_json(plugin)
    profile = _active_profile(prepared)
    pending = _selection_posters(profile, _pending(profile, request.request_id))
    assert len(pending) == 1

    plugin.reconcile_presentation_receipt(settings, _receipt(request.request_id))

    committed = _state_json(plugin)
    assert committed["last_page_urls"] == [pending[0]["page_url"]]
    assert committed["last_image_urls"] == [pending[0]["image_url"]]


def test_missing_pending_media_fails_closed_without_provider_calls(monkeypatch):
    plugin = make_plugin("missing-pending-media")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    request = _request("3" * 32)
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    state = _state_json(plugin)
    profile = _active_profile(state)
    media_key = _pending(profile, request.request_id)["media_keys"][0]
    media_files = list(Path(plugin._presentation_media_dir()).glob(f"{media_key}.*"))
    assert len(media_files) == 1
    media_files[0].unlink()

    monkeypatch.setattr(
        plugin,
        "_fetch_text",
        lambda *_args, **_kwargs: pytest.fail("cold presentation must not fetch HTML"),
    )
    monkeypatch.setattr(
        "plugins.backtothedate.backtothedate.get_http_client",
        lambda: pytest.fail("cold presentation must not open an HTTP session"),
    )
    monkeypatch.setattr(
        plugin.image_loader,
        "from_url",
        lambda *_args, **_kwargs: pytest.fail("cold presentation must not fetch media"),
    )

    with pytest.raises(RuntimeError, match="media"):
        plugin.prepare_presentation(
            settings,
            DeviceConfig(),
            request=request,
            resolved_theme_context=None,
        )


def test_data_rehydrates_exact_missing_current_without_rotating_selection(monkeypatch):
    plugin = make_plugin("data-rehydrate-current")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    before = _state_json(plugin)
    profile = _active_profile(before)
    current_before = dict(profile["current_selection"])
    current_posters = _selection_posters(profile, current_before)
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    for poster in current_posters:
        bank.media.path(poster["media_key"], suffix=".png").unlink()
    loader = FakeImageLoader(Image.new("RGB", (200, 400), "blue"))
    _use_image_loader(plugin, loader)
    monkeypatch.setattr(
        plugin,
        "_select_random_poster",
        lambda _settings: pytest.fail("missing current must not select another poster"),
    )

    plugin.generate_image(settings, DeviceConfig())

    after = _state_json(plugin)
    after_profile = after["profiles"][before["active_fingerprint"]]
    assert after_profile["current_selection"] == current_before
    assert after_profile["pending_selection"] is None
    assert [call["url"] for call in loader.calls] == [
        poster["image_url"] for poster in current_posters
    ]
    assert after.get("discarded_page_urls", []) == before.get("discarded_page_urls", [])
    assert after.get("last_displayed_at") == before.get("last_displayed_at")


def test_data_pending_media_failure_preserves_receipt_metadata(monkeypatch):
    plugin = make_plugin("data-preserve-pending")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    request = _request("31" * 16)
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    before = _state_json(plugin)
    profile = _active_profile(before)
    pending_before = dict(_pending(profile, request.request_id))
    pending_posters = _selection_posters(profile, pending_before)
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    for poster in pending_posters:
        bank.media.path(poster["media_key"], suffix=".png").unlink()
    provider_calls = []

    def missing_media(url, *_args, **_kwargs):
        provider_calls.append(url)
        return None

    monkeypatch.setattr(plugin.image_loader, "from_url", missing_media)
    state_bytes_before = plugin._state_path().read_bytes()

    with pytest.raises(RuntimeError, match="current|pending|protected|media"):
        plugin.generate_image(settings, DeviceConfig())

    assert provider_calls == [poster["image_url"] for poster in pending_posters]
    assert plugin._state_path().read_bytes() == state_bytes_before

    plugin.reconcile_presentation_receipt(settings, _receipt(request.request_id))

    committed = _state_json(plugin)
    committed_profile = committed["profiles"][before["active_fingerprint"]]
    assert committed_profile["pending_selection"] is None
    assert committed["last_page_urls"] == [
        poster["page_url"] for poster in pending_posters
    ]


def test_data_renews_media_that_cannot_survive_next_cadence_without_rotating(
    monkeypatch,
):
    plugin = make_plugin("data-renew-before-next-cadence")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    request = _request("32" * 16)
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    before = _state_json(plugin)
    profile = _active_profile(before)
    current_before = dict(profile["current_selection"])
    pending_before = dict(_pending(profile, request.request_id))
    protected_keys = set(current_before["media_keys"]) | set(
        pending_before["media_keys"]
    )
    stable_record = next(
        record
        for record in profile["records"]
        if record["media_key"] not in protected_keys
    )
    observed_at = datetime.now(timezone.utc)
    due_at = (observed_at - timedelta(hours=23)).isoformat()
    stable_at = (observed_at - timedelta(hours=21)).isoformat()
    for record in profile["records"]:
        record["downloaded_at"] = (
            stable_at if record["media_key"] == stable_record["media_key"] else due_at
        )
    plugin._write_state(before)
    due_records = [
        dict(record)
        for record in profile["records"]
        if record["media_key"] != stable_record["media_key"]
    ]
    due_unprotected = [
        record
        for record in due_records
        if record["media_key"] not in protected_keys
    ]
    candidates = iter(due_unprotected)
    loader = FakeImageLoader(Image.new("RGB", (200, 400), "blue"))
    _use_image_loader(plugin, loader)
    monkeypatch.setattr(
        plugin,
        "_select_random_poster",
        lambda _settings: next(candidates),
    )

    plugin.generate_image(settings, DeviceConfig())

    after = _state_json(plugin)
    after_profile = _active_profile(after)
    assert {call["url"] for call in loader.calls} == {
        record["image_url"] for record in due_records
    }
    assert stable_record["image_url"] not in {
        call["url"] for call in loader.calls
    }
    assert after_profile["current_selection"] == current_before
    assert after_profile["pending_selection"] == pending_before
    assert after.get("discarded_page_urls", []) == before.get(
        "discarded_page_urls",
        [],
    )
    assert after.get("discarded_image_urls", []) == before.get(
        "discarded_image_urls",
        [],
    )
    assert after.get("last_displayed_at") == before.get("last_displayed_at")
    refreshed = {
        record["media_key"]: record["downloaded_at"]
        for record in after_profile["records"]
    }
    assert refreshed[stable_record["media_key"]] == stable_at
    assert all(
        refreshed[record["media_key"]] != due_at
        for record in due_records
    )


@pytest.mark.parametrize(
    ("mode", "background", "accent"),
    [
        ("day", (245, 238, 220), (160, 82, 45)),
        ("night", (9, 10, 11), (210, 120, 45)),
    ],
)
def test_prepared_presentation_applies_resolved_media_theme_chrome(
    monkeypatch,
    mode,
    background,
    accent,
):
    plugin = make_plugin("prepared-theme")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    theme = {
        "mode": mode,
        "requested_mode": "auto",
        "palette": {
            "background": background,
            "accent": accent,
        },
    }

    preparation = plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=_request("4" * 32),
        resolved_theme_context=theme,
    )

    assert preparation.image.getpixel((6, 6)) == theme["palette"]["accent"]
    assert preparation.image.getpixel((0, 0)) == theme["palette"]["background"]
    assert preparation.image.info["inkypi_theme_mode"] == mode


def test_same_settings_instances_keep_current_origin_and_pending_isolated(monkeypatch):
    plugin = make_plugin("same-settings-instance-isolation")
    settings_a, _posters, _loader, _image = _hydrate_bank(
        plugin,
        monkeypatch,
        offset=0,
        instance_uuid="playlist-instance-a",
    )
    state_a = _state_json(plugin)
    fingerprint_a = state_a["active_fingerprint"]
    profile_a = state_a["profiles"][fingerprint_a]
    actual_a_origin = _selection_posters(profile_a, profile_a["current_selection"])

    settings_b, _posters, loader_b, _image = _hydrate_bank(
        plugin,
        monkeypatch,
        offset=100,
        instance_uuid="playlist-instance-b",
    )
    state_b = _state_json(plugin)
    fingerprint_b = state_b["active_fingerprint"]
    assert fingerprint_b != fingerprint_a
    assert loader_b.calls == []
    request_b = _request("6" * 32, origin="origin-b")
    plugin.prepare_presentation(
        settings_b,
        DeviceConfig(),
        request=request_b,
        resolved_theme_context=None,
    )
    staged_b = _state_json(plugin)
    profile_b = staged_b["profiles"][fingerprint_b]
    pending_b = _selection_posters(profile_b, _pending(profile_b, request_b.request_id))
    plugin.reconcile_presentation_receipt(
        settings_b,
        _receipt(
            request_b.request_id,
            display="prepared-display-b",
            committed_at="2026-07-12T10:02:00+00:00",
        ),
    )

    request_a = _request("5" * 32, origin="origin-a")
    plugin.prepare_presentation(
        settings_a,
        DeviceConfig(),
        request=request_a,
        resolved_theme_context=None,
    )
    isolated = _state_json(plugin)
    profile_a = isolated["profiles"][fingerprint_a]
    profile_b = isolated["profiles"][fingerprint_b]
    assert all(
        poster["page_url"] in isolated["discarded_page_urls"]
        for poster in actual_a_origin
    )
    assert profile_a["last_applied_origin_commit_id"] == request_a.origin_display_commit_id
    assert profile_b["last_applied_request_id"] == request_b.request_id
    assert _pending(profile_a, request_a.request_id)["request_id"] == request_a.request_id
    assert profile_b["pending_selection"] is None
    assert isolated["last_page_urls"] == [poster["page_url"] for poster in pending_b]

    plugin.generate_image(settings_a, DeviceConfig())
    assert _state_json(plugin)["active_fingerprint"] == fingerprint_a
    plugin.generate_image(settings_b, DeviceConfig())
    assert _state_json(plugin)["active_fingerprint"] == fingerprint_b


def test_playlist_bank_paths_reject_missing_or_json_spoofed_identity():
    plugin = make_plugin("missing-trusted-identity")
    spoofed = {
        "_inkypi_presentation_instance_identity": {
            "instance_uuid": "json-controlled-instance"
        }
    }

    with pytest.raises(RuntimeError, match="trusted instance identity"):
        plugin.generate_image(spoofed, DeviceConfig())
    with pytest.raises(RuntimeError, match="trusted instance identity"):
        plugin.prepare_presentation(
            spoofed,
            DeviceConfig(),
            request=_request("51" * 16),
            resolved_theme_context=None,
        )
    with pytest.raises(RuntimeError, match="trusted instance identity"):
        plugin.reconcile_presentation_receipt(
            spoofed,
            _receipt("51" * 16),
        )
    assert not plugin._state_path().exists()


def test_oversize_managed_media_is_rejected_before_namespace_read(monkeypatch):
    plugin = make_plugin("oversize-managed-media")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    request = _request("7" * 32)
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    state = _state_json(plugin)
    profile = _active_profile(state)
    media_key = _pending(profile, request.request_id)["media_keys"][0]
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    target = bank.media.path(media_key, suffix=".png")
    target.write_bytes(b"x" * (MEDIA_MAX_OBJECT_BYTES + 1))
    original_get_bytes = bank.media.get_bytes

    def reject_oversize_read(key, **kwargs):
        if key == media_key:
            pytest.fail("oversize media must be rejected before read")
        return original_get_bytes(key, **kwargs)

    monkeypatch.setattr(
        bank.media,
        "get_bytes",
        reject_oversize_read,
    )

    with pytest.raises(RuntimeError, match="budget|large|regular"):
        plugin.prepare_presentation(
            settings,
            DeviceConfig(),
            request=request,
            resolved_theme_context=None,
        )


def test_symlink_managed_media_is_rejected_before_namespace_read(monkeypatch):
    plugin = make_plugin("symlink-managed-media")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    request = _request("8" * 32)
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    state = _state_json(plugin)
    profile = _active_profile(state)
    media_key = _pending(profile, request.request_id)["media_keys"][0]
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    target = bank.media.path(media_key, suffix=".png")
    replacement = target.parent / "symlink-source.png"
    replacement.write_bytes(target.read_bytes())
    target.unlink()
    try:
        os.symlink(replacement, target)
    except OSError as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")
    original_get_bytes = bank.media.get_bytes

    def reject_symlink_read(key, **kwargs):
        if key == media_key:
            pytest.fail("symlink media must be rejected before read")
        return original_get_bytes(key, **kwargs)

    monkeypatch.setattr(
        bank.media,
        "get_bytes",
        reject_symlink_read,
    )

    with pytest.raises(RuntimeError, match="regular|missing|cannot traverse symlinks"):
        plugin.prepare_presentation(
            settings,
            DeviceConfig(),
            request=request,
            resolved_theme_context=None,
        )


def test_compressed_oversize_dimensions_are_rejected_before_pixel_decode(monkeypatch):
    plugin = make_plugin("compressed-oversize-media")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    request = _request("81" * 16)
    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )
    state = _state_json(plugin)
    profile = _active_profile(state)
    media_key = _pending(profile, request.request_id)["media_keys"][0]
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    target = bank.media.path(media_key, suffix=".png")
    target.write_bytes(_minimal_png(6000, 6000))
    original_load = PngImagePlugin.PngImageFile.load

    def reject_oversize_decode(image, *args, **kwargs):
        if image.size == (6000, 6000):
            pytest.fail("oversize compressed pixels must be rejected before load")
        return original_load(image, *args, **kwargs)

    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", reject_oversize_decode)

    with pytest.raises(RuntimeError, match="dimensions"):
        plugin.prepare_presentation(
            settings,
            DeviceConfig(),
            request=request,
            resolved_theme_context=None,
        )


@pytest.mark.parametrize(
    ("leading_sizes", "expected_indexes"),
    [
        ([(200, 400), (500, 260), (210, 400), (220, 400)], [1]),
        ([(200, 400), (210, 400), (220, 400), (500, 260)], [0, 1, 2]),
    ],
)
def test_mixed_triptych_selection_preserves_legacy_scan_order(
    monkeypatch,
    leading_sizes,
    expected_indexes,
):
    plugin = make_plugin("mixed-triptych")
    sizes = leading_sizes + [(230, 400)] * 26
    settings, _posters, _loader, _image = _hydrate_bank(
        plugin,
        monkeypatch,
        fit_mode="triptych",
        image_size=sizes,
    )
    state = _state_json(plugin)
    profile = _active_profile(state)
    profile["current_selection"] = {
        "media_keys": [profile["records"][-1]["media_key"]],
        "request_id": None,
    }
    plugin._write_state(state)
    monkeypatch.setattr(
        "plugins.backtothedate.presentation_bank.random.shuffle",
        lambda _items: None,
    )
    request = _request("9" * 32)

    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=request,
        resolved_theme_context=None,
    )

    prepared = _state_json(plugin)
    prepared_profile = _active_profile(prepared)
    pending = _pending(prepared_profile, request.request_id)
    expected = [profile["records"][index]["media_key"] for index in expected_indexes]
    assert pending["media_keys"] == expected


@pytest.mark.parametrize("setting_name", ["previewImageUrl", "posterImageUrl"])
def test_legacy_forced_image_only_setting_remains_supported(monkeypatch, setting_name):
    plugin = make_plugin(f"legacy-forced-{setting_name}")
    source_url = "https://chineseposters.net/sites/default/files/images/legacy-preview.jpg"
    _use_image_loader(plugin, FakeImageLoader(Image.new("RGB", (500, 260), (20, 120, 220))))

    image = plugin.generate_image(
        _preview_settings({"fitMode": "landscape", setting_name: source_url}),
        DeviceConfig(),
    )

    assert image.size == DeviceConfig().get_resolution()
    assert plugin.image_loader.calls[0]["url"] == source_url
    assert not plugin._state_path().exists()


@pytest.mark.parametrize("invalid_max_page", [None, "", "not-a-number", 10001])
def test_stateless_preview_normalizes_invalid_max_page_without_state_write(
    monkeypatch,
    invalid_max_page,
):
    plugin = make_plugin("stateless-invalid-max-page")
    _use_image_loader(plugin, FakeImageLoader(Image.new("RGB", (200, 400), "red")))

    def fake_fetch(url, params=None):
        if url.endswith("/posters/posters"):
            return '<a href="?page=2">3</a><a href="/posters/preview">Preview</a>'
        return '<h1>Preview</h1><img src="/sites/default/files/images/preview.jpg">'

    monkeypatch.setattr(plugin, "_fetch_text", fake_fetch)
    monkeypatch.setattr(
        "plugins.backtothedate.backtothedate.random.randint",
        lambda _low, _high: 0,
    )
    monkeypatch.setattr(
        "plugins.backtothedate.backtothedate.random.shuffle",
        lambda _items: None,
    )

    image = plugin.generate_image(
        _preview_settings(
            {
                "fitMode": "contain",
                "sourceMode": "all_archive",
                "maxPage": invalid_max_page,
            }
        ),
        DeviceConfig(),
    )

    assert image.size == DeviceConfig().get_resolution()
    assert not plugin._state_path().exists()


def test_profile_bank_evicts_oldest_inactive_profile_at_capacity():
    plugin = make_plugin("profile-cap-inactive")
    first_fingerprint = None

    for index in range(65):
        settings = bind_presentation_instance_identity(
            {
                "fitMode": "contain",
                "sourceMode": "all_archive",
                "maxPage": 0,
                "backgroundColor": f"color-{index}",
            },
            "one-changing-instance",
        )
        bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
        document, _profile = bank.load_for_data()
        if first_fingerprint is None:
            first_fingerprint = bank.fingerprint
        bank.save(document)

    state = plugin._read_state()
    assert len(state["profiles"]) == 64
    assert first_fingerprint not in state["profiles"]
    assert state["instance_profiles"]["one-changing-instance"] == bank.fingerprint


def test_profile_bank_fails_closed_when_capacity_is_all_active():
    plugin = make_plugin("profile-cap-active")

    for index in range(64):
        settings = bind_presentation_instance_identity(
            {
                "fitMode": "contain",
                "sourceMode": "all_archive",
                "maxPage": index,
            },
            f"active-instance-{index}",
        )
        bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
        document, _profile = bank.load_for_data()
        bank.save(document)

    overflow_settings = bind_presentation_instance_identity(
        {
            "fitMode": "contain",
            "sourceMode": "all_archive",
            "maxPage": 65,
        },
        "active-instance-overflow",
    )
    overflow_bank = plugin._presentation_bank(
        overflow_settings,
        DeviceConfig().get_resolution(),
    )
    with pytest.raises(RuntimeError, match="profile capacity"):
        overflow_bank.load_for_data()

    state = plugin._read_state()
    assert len(state["profiles"]) == 64
    assert "active-instance-overflow" not in state["instance_profiles"]


def test_discarded_history_keeps_only_newest_4096_unique_urls():
    plugin = make_plugin("history-cap")
    page_urls = [f"https://chineseposters.net/posters/history-{index}" for index in range(4096)]
    image_urls = [
        f"https://chineseposters.net/sites/default/files/images/history-{index}.jpg"
        for index in range(4096)
    ]
    plugin._write_state(
        {
            "discarded_page_urls": page_urls,
            "discarded_image_urls": image_urls,
        }
    )

    plugin._remember_success(_poster(9000))

    state = plugin._read_state()
    assert len(state["discarded_page_urls"]) == 4096
    assert len(state["discarded_image_urls"]) == 4096
    assert page_urls[0] not in state["discarded_page_urls"]
    assert image_urls[0] not in state["discarded_image_urls"]
    assert _poster(9000)["page_url"] in state["discarded_page_urls"]
    assert _poster(9000)["image_url"] in state["discarded_image_urls"]


@pytest.mark.parametrize("source", ["durable", "legacy"])
def test_state_reader_rejects_oversized_state_before_json_decode(source):
    plugin = make_plugin(f"state-read-cap-{source}")
    path = plugin._state_path() if source == "durable" else plugin._legacy_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"padding":"' + (b"x" * (4 * 1024 * 1024)) + b'"}')

    with pytest.raises(RuntimeError, match="size limit"):
        plugin._read_state()


def test_plugin_state_writer_rejects_oversized_payload_before_atomic_write(monkeypatch):
    plugin = make_plugin("plugin-state-write-cap")
    monkeypatch.setattr(
        backtothedate_module,
        "atomic_write_json",
        lambda *_args, **_kwargs: pytest.fail("atomic writer must not receive oversized state"),
    )

    with pytest.raises(RuntimeError, match="size limit"):
        plugin._write_state({"padding": "x" * (4 * 1024 * 1024)})


def test_bank_state_writer_rejects_oversized_payload_before_atomic_write(monkeypatch):
    plugin = make_plugin("bank-state-write-cap")
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain", "sourceMode": "all_archive", "maxPage": 0},
        "bank-state-write-cap-instance",
    )
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    monkeypatch.setattr(
        presentation_bank_module,
        "atomic_write_json",
        lambda *_args, **_kwargs: pytest.fail("atomic writer must not receive oversized state"),
    )

    with pytest.raises(RuntimeError, match="size limit"):
        bank.save({"padding": "x" * (4 * 1024 * 1024)})


def test_prepare_reads_discard_history_once(monkeypatch):
    plugin = make_plugin("discard-history-single-read")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    original = presentation_bank_module.PosterPresentationBank._read_document
    calls = []

    def counted_read(bank):
        calls.append(bank.state_path)
        return original(bank)

    monkeypatch.setattr(
        presentation_bank_module.PosterPresentationBank,
        "_read_document",
        counted_read,
    )

    plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=_request("f" * 32, origin="single-history-read-origin"),
        resolved_theme_context=None,
    )

    assert calls == [plugin._state_path()]


def test_forced_provider_http_urls_are_canonicalized_before_image_load():
    plugin = make_plugin("forced-provider-https")
    loader = FakeImageLoader(Image.new("RGB", (200, 400), "red"))
    _use_image_loader(plugin, loader)

    plugin.generate_image(
        _preview_settings(
            {
                "fitMode": "contain",
                "posterImageUrl": (
                    "http://chineseposters.net/sites/default/files/images/provider-http.jpg"
                ),
                "posterPageUrl": "http://chineseposters.net/posters/provider-http",
            }
        ),
        DeviceConfig(),
    )

    assert loader.calls[0]["url"] == (
        "https://chineseposters.net/sites/default/files/images/provider-http.jpg"
    )


@pytest.mark.parametrize(
    "unsafe_url",
    [
        "ftp://chineseposters.net/sites/default/files/images/unsafe.jpg",
        "https://user@chineseposters.net/sites/default/files/images/unsafe.jpg",
        "https://chineseposters.net:444/sites/default/files/images/unsafe.jpg",
        "https://chineseposters.net/foo/sites/default/files/images/unsafe.jpg",
    ],
)
def test_forced_provider_rejects_non_http_credentials_and_ports(unsafe_url):
    plugin = make_plugin("forced-provider-reject")

    with pytest.raises(RuntimeError, match="provider URL"):
        plugin._forced_poster_from_settings({"posterImageUrl": unsafe_url})


def test_provider_html_links_canonicalize_http_and_ignore_unsafe_authorities():
    plugin = make_plugin("provider-link-canonicalization")
    links = plugin._extract_poster_links(
        """
        <a href="http://chineseposters.net/posters/http-ok">HTTP</a>
        <a href="ftp://chineseposters.net/posters/ftp-bad">FTP</a>
        <a href="https://user@chineseposters.net/posters/credential-bad">Credentials</a>
        <a href="https://chineseposters.net:444/posters/port-bad">Port</a>
        """
    )

    assert links == [
        {
            "url": "https://chineseposters.net/posters/http-ok",
            "title": "HTTP",
        }
    ]


def test_provider_detail_canonicalizes_http_page_and_image_urls():
    plugin = make_plugin("provider-detail-canonicalization")
    poster = plugin._extract_poster_data(
        """
        <h1>HTTP provider poster</h1>
        <img src="http://chineseposters.net/sites/default/files/images/http-ok.jpg">
        """,
        "http://chineseposters.net/posters/http-ok",
    )

    assert poster == {
        "page_url": "https://chineseposters.net/posters/http-ok",
        "image_url": (
            "https://chineseposters.net/sites/default/files/images/http-ok.jpg"
        ),
        "title": "HTTP provider poster",
        "meta": {"title_en": "HTTP provider poster"},
    }


def test_provider_detail_rejects_prefixed_uncontrolled_image_path():
    plugin = make_plugin("provider-detail-controlled-root")
    poster = plugin._extract_poster_data(
        """
        <h1>Unsafe provider path</h1>
        <img src="https://chineseposters.net/foo/sites/default/files/images/unsafe.jpg">
        """,
        "https://chineseposters.net/posters/unsafe-provider-path",
    )

    assert poster["image_url"] is None


def _write_legacy_profile_overflow(plugin, bank, *, all_active):
    document, current = bank.load_for_data()
    current["last_used_at"] = "2026-07-12T10:00:00+00:00"
    for index in range(64):
        fingerprint = f"overflow-profile-{index:02d}"
        instance_uuid = f"overflow-instance-{index:02d}"
        document["profiles"][fingerprint] = {
            **current,
            "profile_fingerprint": fingerprint,
            "instance_uuid": instance_uuid,
            "records": [],
            "current_selection": None,
            "pending_selection": None,
            "last_used_at": f"2020-01-01T00:00:{index:02d}+00:00",
        }
        if all_active:
            document["instance_profiles"][instance_uuid] = fingerprint
    path = plugin._state_path()
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_bank_writer_rejects_legacy_profile_overflow_before_atomic_write(monkeypatch):
    plugin = make_plugin("bank-profile-overflow-save")
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain", "sourceMode": "all_archive", "maxPage": 0},
        "bank-profile-overflow-save-instance",
    )
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    path = _write_legacy_profile_overflow(plugin, bank, all_active=False)
    document = json.loads(path.read_text(encoding="utf-8"))
    monkeypatch.setattr(
        presentation_bank_module,
        "atomic_write_json",
        lambda *_args, **_kwargs: pytest.fail("overflow state must not reach writer"),
    )

    with pytest.raises(RuntimeError, match="profile capacity"):
        bank.save(document)


def test_prepare_prunes_inactive_legacy_profile_overflow_and_returns_no_change():
    plugin = make_plugin("prepare-profile-overflow-prune")
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain", "sourceMode": "all_archive", "maxPage": 0},
        "prepare-profile-overflow-prune-instance",
    )
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    path = _write_legacy_profile_overflow(plugin, bank, all_active=False)

    preparation = plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=_request("e" * 32, origin="overflow-prune-origin"),
        resolved_theme_context=None,
    )

    state = json.loads(path.read_text(encoding="utf-8"))
    assert preparation.changed is False
    assert preparation.image is None
    assert len(state["profiles"]) == 64
    assert len(state["instance_profiles"]) <= 64
    assert all(
        fingerprint in state["profiles"]
        for fingerprint in state["instance_profiles"].values()
    )


def test_warm_profile_overflow_fails_closed_when_all_profiles_are_active():
    plugin = make_plugin("warm-profile-overflow-active")
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain", "sourceMode": "all_archive", "maxPage": 0},
        "warm-profile-overflow-active-instance",
    )
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    path = _write_legacy_profile_overflow(plugin, bank, all_active=True)
    before = path.read_bytes()

    with pytest.raises(RuntimeError, match="profile capacity"):
        bank.load_warm()

    assert path.read_bytes() == before


def test_reconcile_fails_closed_on_legacy_profile_overflow():
    plugin = make_plugin("reconcile-profile-overflow")
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain", "sourceMode": "all_archive", "maxPage": 0},
        "reconcile-profile-overflow-instance",
    )
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    path = _write_legacy_profile_overflow(plugin, bank, all_active=False)
    before = path.read_bytes()

    with pytest.raises(RuntimeError, match="profile capacity"):
        plugin.reconcile_presentation_receipt(settings, _receipt("d" * 32))

    assert path.read_bytes() == before


def test_out_of_order_receipts_keep_last_content_and_timestamp_consistent(monkeypatch):
    plugin = make_plugin("out-of-order-receipts")
    settings_a, _posters, _loader, _image = _hydrate_bank(
        plugin,
        monkeypatch,
        fit_mode="contain",
        offset=0,
        instance_uuid="out-of-order-instance-a",
    )
    request_a = _request("a1" * 16, origin="origin-profile-a")
    plugin.prepare_presentation(
        settings_a,
        DeviceConfig(),
        request=request_a,
        resolved_theme_context=None,
    )
    staged_a = _state_json(plugin)
    fingerprint_a = staged_a["active_fingerprint"]
    pending_a = _selection_posters(
        staged_a["profiles"][fingerprint_a],
        _pending(staged_a["profiles"][fingerprint_a], request_a.request_id),
    )

    settings_b, _posters, _loader, _image = _hydrate_bank(
        plugin,
        monkeypatch,
        fit_mode="landscape",
        offset=100,
        instance_uuid="out-of-order-instance-b",
    )
    request_b = _request("b2" * 16, origin="origin-profile-b")
    plugin.prepare_presentation(
        settings_b,
        DeviceConfig(),
        request=request_b,
        resolved_theme_context=None,
    )
    staged_b = _state_json(plugin)
    fingerprint_b = staged_b["active_fingerprint"]
    pending_b = _selection_posters(
        staged_b["profiles"][fingerprint_b],
        _pending(staged_b["profiles"][fingerprint_b], request_b.request_id),
    )

    plugin.reconcile_presentation_receipt(
        settings_b,
        _receipt(
            request_b.request_id,
            display="display-newer",
            committed_at="2026-07-12T10:02:00+00:00",
        ),
    )
    plugin.reconcile_presentation_receipt(
        settings_a,
        _receipt(
            request_a.request_id,
            display="display-older",
            committed_at="2026-07-12T10:01:00+00:00",
        ),
    )

    state = _state_json(plugin)
    assert state["last_displayed_at"] == "2026-07-12T10:02:00+00:00"
    assert state["last_page_urls"] == [poster["page_url"] for poster in pending_b]
    assert all(
        poster["page_url"] in state["discarded_page_urls"]
        for poster in pending_a + pending_b
    )


def test_bad_state_json_fails_closed_without_provider_or_history_overwrite(monkeypatch):
    plugin = make_plugin("bad-state-json")
    plugin._state_path().write_text('{"discarded_page_urls": [', encoding="utf-8")
    before = plugin._state_path().read_bytes()
    _use_image_loader(plugin, FakeImageLoader(Image.new("RGB", (200, 400), "red")))
    monkeypatch.setattr(
        plugin.image_loader,
        "from_url",
        lambda *_args, **_kwargs: pytest.fail("bad state must fail before provider media"),
    )

    with pytest.raises(RuntimeError, match="state"):
        plugin.generate_image(
            bind_presentation_instance_identity({}, "bad-state-instance"),
            DeviceConfig(),
        )

    assert plugin._state_path().read_bytes() == before


def test_both_state_writers_use_durable_atomic_json(monkeypatch):
    plugin = make_plugin("durable-state-writers")
    writes = []

    def record_write(path, payload, *, mode):
        writes.append((Path(path), payload, mode))

    monkeypatch.setattr(
        backtothedate_module,
        "atomic_write_json",
        record_write,
        raising=False,
    )
    plugin._write_state({"discarded_page_urls": ["one"]})
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain"},
        "durable-writer-instance",
    )
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    monkeypatch.setattr(
        presentation_bank_module,
        "atomic_write_json",
        record_write,
        raising=False,
    )
    bank.save({"schema_version": 1, "profiles": {}})

    assert writes == [
        (
            plugin._state_path(),
            {"discarded_page_urls": ["one"]},
            0o600,
        ),
        (
            plugin._state_path(),
            {"schema_version": 1, "profiles": {}},
            0o600,
        ),
    ]


def test_state_writer_never_follows_precreated_fixed_temp_path():
    plugin = make_plugin("state-temp-symlink")
    target = plugin._state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    fixed_temp = target.with_suffix(target.suffix + ".tmp")
    sentinel = target.parent / "sentinel.txt"
    sentinel.write_text("do-not-touch", encoding="utf-8")
    try:
        os.symlink(sentinel, fixed_temp)
    except OSError as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")

    plugin._write_state({"safe": True})

    assert json.loads(target.read_text(encoding="utf-8")) == {"safe": True}
    assert sentinel.read_text(encoding="utf-8") == "do-not-touch"
    assert fixed_temp.is_symlink()


def test_legacy_cache_state_migrates_to_durable_data_without_deleting_source(monkeypatch):
    plugin = make_plugin("legacy-state-migration")
    root = Path(plugin.get_plugin_dir())
    durable = root / "durable"
    cache = root / "cache"
    monkeypatch.setattr(
        plugin,
        "data_dir",
        lambda *args, **kwargs: durable,
    )

    def cache_dir(*_args, leaf=None, **_kwargs):
        path = cache / leaf if leaf else cache
        path.mkdir(parents=True, exist_ok=True)
        return path

    monkeypatch.setattr(plugin, "cache_dir", cache_dir)
    legacy_path = plugin._legacy_state_path()
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy = {
        "discarded_page_urls": ["https://chineseposters.net/posters/legacy"],
        "discarded_image_urls": [
            "https://chineseposters.net/sites/default/files/images/legacy.jpg"
        ],
        "last_displayed_at": "2026-07-10T08:00:00+00:00",
    }
    legacy_path.write_text(json.dumps(legacy), encoding="utf-8")
    legacy_bytes = legacy_path.read_bytes()

    _hydrate_bank(plugin, monkeypatch)

    migrated = _state_json(plugin)
    assert plugin._state_path().parent == durable
    assert migrated["discarded_page_urls"] == legacy["discarded_page_urls"]
    assert migrated["discarded_image_urls"] == legacy["discarded_image_urls"]
    assert migrated["last_displayed_at"] == legacy["last_displayed_at"]
    assert legacy_path.read_bytes() == legacy_bytes


def test_expired_media_is_pruned_by_download_age_not_recent_access(monkeypatch):
    plugin = make_plugin("expired-media")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    state = _state_json(plugin)
    profile = _active_profile(state)
    protected_keys = {
        media_key
        for selection_name in ("current_selection", "pending_selection")
        for selection in (profile.get(selection_name),)
        if isinstance(selection, dict)
        for media_key in selection.get("media_keys", [])
    }
    expired = next(
        record
        for record in profile["records"]
        if record["media_key"] not in protected_keys
    )
    expired["downloaded_at"] = (
        datetime.now(timezone.utc) - timedelta(hours=49)
    ).isoformat()
    plugin._write_state(state)
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    target = bank.media.path(expired["media_key"], suffix=".png")
    os.utime(target, None)
    monkeypatch.setattr(
        plugin.image_loader,
        "from_url",
        lambda *_args, **_kwargs: pytest.fail("23 warm records must not trigger refill"),
    )

    plugin.generate_image(settings, DeviceConfig())

    refreshed = _active_profile(_state_json(plugin))
    assert expired["media_key"] not in {
        record["media_key"] for record in refreshed["records"]
    }


def test_media_namespace_uses_prescribed_48h_64_file_96mib_budget():
    assert MEDIA_BUDGET.max_age_seconds == 48 * 60 * 60
    assert MEDIA_BUDGET.max_files == 64
    assert MEDIA_BUDGET.max_bytes == 96 * 1024 * 1024


def test_manifest_attests_provider_free_presentation_bank():
    manifest_path = Path(backtothedate_module.__file__).with_name("plugin-info.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["capabilities"]["supports_presentation_refresh"] is True
    assert (
        manifest["capabilities"]["presentation_refresh_is_provider_free"]
        is True
    )


def test_extract_poster_links_deduplicates_image_and_text_links():
    plugin = make_plugin("links")
    html = """
    <a href="/posters/d12-729"><img src="/thumb.jpg" alt=""></a>
    <a href="/posters/d12-729">An order given to the Shanghai Municipal Police</a>
    <a href="/posters/posters">Posters</a>
    <a href="https://example.com/posters/foreign">Foreign poster</a>
    <a href="/about/faqs">FAQ</a>
    """

    links = plugin._extract_poster_links(html)

    assert links == [
        {
            "url": "https://chineseposters.net/posters/d12-729",
            "title": "An order given to the Shanghai Municipal Police",
        }
    ]


def test_extract_poster_data_finds_direct_image_url_and_title():
    plugin = make_plugin("detail")
    html = """
    <h1>An order given to the Shanghai Municipal Police: Shoot to kill</h1>
    <img src="https://example.com/sites/default/files/images/foreign.jpg">
    <img src="/sites/default/files/images/d12-729.jpg" alt="Poster image">
    """

    poster = plugin._extract_poster_data(html, "https://chineseposters.net/posters/d12-729")

    assert poster == {
        "page_url": "https://chineseposters.net/posters/d12-729",
        "image_url": "https://chineseposters.net/sites/default/files/images/d12-729.jpg",
        "title": "An order given to the Shanghai Municipal Police: Shoot to kill",
        "meta": {"title_en": "An order given to the Shanghai Municipal Police: Shoot to kill"},
    }


def test_discover_max_page_from_pagination_links():
    plugin = make_plugin("pages")

    assert plugin._discover_max_page('<a href="?page=1">2</a><a href="?page=141">last</a>') == 141


def test_source_theme_urls_default_to_target_mao_era_themes():
    plugin = make_plugin("source-themes")

    urls = plugin._source_theme_urls({})

    assert "https://chineseposters.net/themes/great-leap-forward" in urls
    assert "https://chineseposters.net/themes/cultural-revolution-campaigns" in urls
    assert "https://chineseposters.net/themes/shanghai-commune" in urls
    assert "https://chineseposters.net/themes/shanghai-peoples-commune" not in urls
    assert urls


def test_select_random_poster_prefers_target_theme_sources(monkeypatch):
    plugin = make_plugin("select-theme")
    list_html = """
    <a href="/posters/seen">Seen poster</a>
    <a href="/posters/new">New Cultural Revolution poster</a>
    """
    detail_html = {
        "https://chineseposters.net/posters/seen": """
            <h1>Seen poster</h1>
            <img src="/sites/default/files/images/seen.jpg">
        """,
        "https://chineseposters.net/posters/new": """
            <h1>New Cultural Revolution poster</h1>
            <img src="/sites/default/files/images/new.jpg">
        """,
    }
    fetched_urls = []

    plugin._write_state({
        "discarded_page_urls": ["https://chineseposters.net/posters/seen"],
    })

    def fake_fetch(url, params=None):
        fetched_urls.append(url)
        if "/themes/" in url:
            return list_html
        return detail_html[url]

    monkeypatch.setattr(plugin, "_fetch_text", fake_fetch)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.shuffle", lambda items: None)

    poster = plugin._select_random_poster({})

    assert poster["page_url"] == "https://chineseposters.net/posters/new"
    assert poster["image_url"] == "https://chineseposters.net/sites/default/files/images/new.jpg"
    assert fetched_urls[0] == "https://chineseposters.net/themes/great-leap-forward"
    assert "https://chineseposters.net/posters/posters" not in fetched_urls


def test_generate_image_rotates_portrait_poster_by_default(monkeypatch):
    plugin = make_plugin("generate")
    loader = FakeImageLoader(Image.new("RGB", (200, 400), (220, 0, 0)))
    _use_image_loader(plugin, loader)
    rendered_sizes = []

    monkeypatch.setattr(
        plugin,
        "_select_random_poster",
        lambda settings: {
            "page_url": "https://chineseposters.net/posters/one",
            "image_url": "https://chineseposters.net/sites/default/files/images/one.jpg",
            "title": "One",
        },
    )
    monkeypatch.setattr(
        plugin,
        "_fit_blur_contain",
        lambda image, dimensions, settings, max_width_ratio=1.0: (
            rendered_sizes.append(image.size),
            Image.new("RGB", dimensions, "white"),
        )[1],
    )

    image = plugin.generate_image(
        _preview_settings({"fitMode": "rotate_portrait"}),
        DeviceConfig(),
    )

    assert image.size == (800, 480)
    assert image.mode == "RGB"
    assert len(loader.calls) == 1
    assert rendered_sizes == [(400, 200)]
    assert loader.calls[0]["resize"] is False


def test_generate_image_keeps_landscape_poster_orientation(monkeypatch):
    plugin = make_plugin("generate-landscape")
    source = Image.new("RGB", (500, 260), (20, 120, 220))
    loader = FakeImageLoader(source)
    _use_image_loader(plugin, loader)
    rendered_sizes = []

    monkeypatch.setattr(
        plugin,
        "_select_random_poster",
        lambda settings: {
            "page_url": "https://chineseposters.net/posters/landscape",
            "image_url": "https://chineseposters.net/sites/default/files/images/landscape.jpg",
            "title": "Landscape",
        },
    )
    monkeypatch.setattr(
        plugin,
        "_fit_plain_contain",
        lambda image, dimensions, settings: (
            rendered_sizes.append(image.size),
            Image.new("RGB", dimensions, "white"),
        )[1],
    )

    image = plugin.generate_image(
        _preview_settings({"fitMode": "landscape"}),
        DeviceConfig(),
    )

    assert image.size == (800, 480)
    assert image.mode == "RGB"
    assert len(loader.calls) == 1
    assert rendered_sizes == [(500, 260)]


def test_generate_image_triptych_loads_three_posters_without_marking_displayed(monkeypatch):
    plugin = make_plugin("generate-triptych")
    loader = FakeImageLoader([
        Image.new("RGB", (200, 400), (220, 0, 0)),
        Image.new("RGB", (210, 400), (0, 160, 0)),
        Image.new("RGB", (220, 400), (0, 0, 220)),
    ])
    _use_image_loader(plugin, loader)
    posters = iter([
        {
            "page_url": "https://chineseposters.net/posters/one",
            "image_url": "https://chineseposters.net/sites/default/files/images/one.jpg",
            "title": "One",
        },
        {
            "page_url": "https://chineseposters.net/posters/two",
            "image_url": "https://chineseposters.net/sites/default/files/images/two.jpg",
            "title": "Two",
        },
        {
            "page_url": "https://chineseposters.net/posters/three",
            "image_url": "https://chineseposters.net/sites/default/files/images/three.jpg",
            "title": "Three",
        },
    ])

    monkeypatch.setattr(plugin, "_select_random_poster", lambda settings: next(posters))

    image = plugin.generate_image(
        _preview_settings({"fitMode": "triptych", "attempts": 3}),
        DeviceConfig(),
    )
    assert image.size == (800, 480)
    assert image.mode == "RGB"
    assert len(loader.calls) == 3
    assert not plugin._state_path().exists()


def test_generate_image_triptych_displays_landscape_poster_as_single_full_image(monkeypatch):
    plugin = make_plugin("triptych-landscape-single")
    source = Image.new("RGB", (500, 260), (20, 120, 220))
    loader = FakeImageLoader(source)
    _use_image_loader(plugin, loader)
    rendered_sizes = []

    poster = {
        "page_url": "https://chineseposters.net/posters/landscape",
        "image_url": "https://chineseposters.net/sites/default/files/images/landscape.jpg",
        "title": "Landscape",
    }

    def fake_fit_landscape(_poster, image, dimensions, _theme_mode):
        rendered_sizes.append(image.size)
        return Image.new("RGB", dimensions, (12, 34, 56))

    monkeypatch.setattr(plugin, "_select_random_poster", lambda settings: poster)
    monkeypatch.setattr(plugin, "_render_single_with_details", fake_fit_landscape)

    image = plugin.generate_image(
        _preview_settings({"fitMode": "triptych", "attempts": 3}),
        DeviceConfig(),
    )
    assert image.size == (800, 480)
    assert image.getpixel((0, 0)) == (12, 34, 56)
    assert rendered_sizes == [(500, 260)]
    assert len(loader.calls) == 1
    assert not plugin._state_path().exists()


def test_generate_image_forced_landscape_preview_uses_single_full_image(monkeypatch):
    plugin = make_plugin("forced-landscape-preview")
    source = Image.new("RGB", (500, 260), (20, 120, 220))
    loader = FakeImageLoader(source)
    _use_image_loader(plugin, loader)
    rendered_sizes = []

    def fake_fit_landscape(_poster, image, dimensions, _theme_mode):
        rendered_sizes.append(image.size)
        return Image.new("RGB", dimensions, (12, 34, 56))

    monkeypatch.setattr(plugin, "_render_single_with_details", fake_fit_landscape)

    image = plugin.generate_image(
        _preview_settings({
            "fitMode": "triptych",
            "posterImageUrl": "https://chineseposters.net/sites/default/files/images/landscape.jpg",
            "posterPageUrl": "https://chineseposters.net/posters/landscape",
            "posterTitle": "Landscape",
        }),
        DeviceConfig(),
    )
    assert image.size == (800, 480)
    assert image.getpixel((0, 0)) == (12, 34, 56)
    assert rendered_sizes == [(500, 260)]
    assert len(loader.calls) == 1
    assert not plugin._state_path().exists()


def test_generate_image_triptych_does_not_use_landscape_as_fallback_column(monkeypatch):
    plugin = make_plugin("triptych-landscape-not-column")
    loader = FakeImageLoader([
        Image.new("RGB", (200, 400), (220, 0, 0)),
        Image.new("RGB", (210, 400), (0, 160, 0)),
        Image.new("RGB", (500, 260), (20, 120, 220)),
    ])
    _use_image_loader(plugin, loader)
    rendered_sizes = []
    landscape = {
        "page_url": "https://chineseposters.net/posters/landscape",
        "image_url": "https://chineseposters.net/sites/default/files/images/landscape.jpg",
        "title": "Landscape",
    }
    posters = [
        {
            "page_url": "https://chineseposters.net/posters/one",
            "image_url": "https://chineseposters.net/sites/default/files/images/one.jpg",
            "title": "One",
        },
        {
            "page_url": "https://chineseposters.net/posters/two",
            "image_url": "https://chineseposters.net/sites/default/files/images/two.jpg",
            "title": "Two",
        },
        landscape,
    ]

    def fake_select(_settings):
        if posters:
            return posters.pop(0)
        return landscape

    def fake_fit_landscape(_poster, image, dimensions, _theme_mode):
        rendered_sizes.append(image.size)
        return Image.new("RGB", dimensions, (12, 34, 56))

    def fail_triptych(_poster_images, _dimensions, _settings):
        raise AssertionError("Landscape posters must not be placed in triptych columns")

    monkeypatch.setattr(plugin, "_select_random_poster", fake_select)
    monkeypatch.setattr(plugin, "_render_single_with_details", fake_fit_landscape)
    monkeypatch.setattr(plugin, "_compose_triptych_display_image", fail_triptych)

    image = plugin.generate_image(
        _preview_settings({"fitMode": "triptych", "attempts": 1}),
        DeviceConfig(),
    )
    assert image.size == (800, 480)
    assert image.getpixel((0, 0)) == (12, 34, 56)
    assert rendered_sizes == [(500, 260)]
    assert len(loader.calls) == 3
    assert not plugin._state_path().exists()


def test_landscape_mode_uses_plain_full_image_without_blur_backdrop():
    plugin = make_plugin("landscape-plain")
    source = Image.new("RGB", (100, 50), (220, 0, 0))
    draw = ImageDraw.Draw(source)
    draw.rectangle((0, 0, 99, 49), outline=(0, 0, 0), width=2)

    image = plugin._fit_landscape(source, (800, 480), {"backgroundColor": "white"})

    assert image.size == (800, 480)
    assert image.getpixel((400, 0)) == (255, 255, 255)
    assert max(image.getpixel((400, 40))) < 16


def test_blur_contain_preserves_complete_landscape_poster():
    plugin = make_plugin("blur-contain")
    source = Image.new("RGB", (100, 50), (220, 0, 0))
    draw = ImageDraw.Draw(source)
    draw.rectangle((0, 0, 99, 49), outline=(0, 0, 0), width=2)

    image = plugin._fit_blur_contain(source, (800, 480), {"backgroundColor": "white"})

    assert image.size == (800, 480)
    # A 2:1 source fits as 800x400 on an 800x480 screen, so the black top
    # border should remain visible at the first clear-image row.
    assert max(image.getpixel((400, 40))) < 16


def test_generate_image_can_preserve_plain_full_poster(monkeypatch):
    plugin = make_plugin("generate-contain")
    source = Image.new("RGB", (200, 400), (220, 0, 0))
    loader = FakeImageLoader(source)
    _use_image_loader(plugin, loader)

    monkeypatch.setattr(
        plugin,
        "_select_random_poster",
        lambda settings: {
            "page_url": "https://chineseposters.net/posters/d12-729",
            "image_url": "https://chineseposters.net/sites/default/files/images/d12-729.jpg",
            "title": "Poster",
        },
    )

    image = plugin.generate_image(
        _preview_settings({"fitMode": "contain"}),
        DeviceConfig(),
    )

    assert image.size == (800, 480)
    assert image.mode == "RGB"
    assert image.getpixel((0, 0)) == (255, 255, 255)


def test_remember_success_adds_posters_to_discard_pools():
    plugin = make_plugin("discard-pool")
    plugin._write_state({
        "discarded_page_urls": ["https://chineseposters.net/posters/old/"],
        "discarded_image_urls": ["https://chineseposters.net/sites/default/files/images/old.jpg?download=1"],
        "last_page_url": "https://chineseposters.net/posters/legacy",
        "last_image_url": "https://chineseposters.net/sites/default/files/images/legacy.jpg",
    })

    plugin._remember_success([
        {
            "page_url": "https://chineseposters.net/posters/old",
            "image_url": "https://chineseposters.net/sites/default/files/images/old.jpg",
            "title": "Old",
        },
        {
            "page_url": "https://chineseposters.net/posters/new",
            "image_url": "https://chineseposters.net/sites/default/files/images/new.jpg",
            "title": "New",
        },
    ])

    state = plugin._read_state()
    assert state["discarded_page_urls"] == [
        "https://chineseposters.net/posters/old/",
        "https://chineseposters.net/posters/legacy",
        "https://chineseposters.net/posters/new",
    ]
    assert state["discarded_image_urls"] == [
        "https://chineseposters.net/sites/default/files/images/old.jpg?download=1",
        "https://chineseposters.net/sites/default/files/images/legacy.jpg",
        "https://chineseposters.net/sites/default/files/images/new.jpg",
    ]
    assert state["last_page_urls"] == [
        "https://chineseposters.net/posters/old",
        "https://chineseposters.net/posters/new",
    ]


def test_select_random_poster_skips_discarded_page_and_image_urls(monkeypatch):
    plugin = make_plugin("select-unseen")
    plugin._write_state({
        "discarded_page_urls": ["https://chineseposters.net/posters/seen-page"],
        "discarded_image_urls": ["https://chineseposters.net/sites/default/files/images/seen-image.jpg"],
    })

    list_html = """
    <a href="/posters/seen-page">Seen page</a>
    <a href="/posters/image-seen">Seen image</a>
    <a href="/posters/new">New poster</a>
    """
    detail_html = {
        "https://chineseposters.net/posters/image-seen": """
            <h1>Seen image</h1>
            <img src="/sites/default/files/images/seen-image.jpg">
        """,
        "https://chineseposters.net/posters/new": """
            <h1>New poster</h1>
            <img src="/sites/default/files/images/new.jpg">
        """,
    }
    fetched_urls = []

    def fake_fetch(url, params=None):
        fetched_urls.append(url)
        if url.endswith("/posters/posters"):
            return list_html
        return detail_html[url]

    monkeypatch.setattr(plugin, "_fetch_text", fake_fetch)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.randint", lambda low, high: 0)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.shuffle", lambda items: None)

    poster = plugin._select_random_poster({"maxPage": 0, "sourceMode": "all_archive"})

    assert poster["page_url"] == "https://chineseposters.net/posters/new"
    assert poster["image_url"] == "https://chineseposters.net/sites/default/files/images/new.jpg"
    assert "https://chineseposters.net/posters/seen-page" not in fetched_urls


def test_select_random_poster_can_fallback_when_only_seen_posters_exist(monkeypatch):
    plugin = make_plugin("select-seen-fallback")
    plugin._write_state({
        "discarded_page_urls": ["https://chineseposters.net/posters/seen"],
        "discarded_image_urls": ["https://chineseposters.net/sites/default/files/images/seen.jpg"],
    })

    def fake_fetch(url, params=None):
        if url.endswith("/posters/posters"):
            return '<a href="/posters/seen">Seen poster</a>'
        return '<h1>Seen poster</h1><img src="/sites/default/files/images/seen.jpg">'

    monkeypatch.setattr(plugin, "_fetch_text", fake_fetch)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.randint", lambda low, high: 0)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.shuffle", lambda items: None)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.choice", lambda items: items[0])

    poster = plugin._select_random_poster({"maxPage": 0, "sourceMode": "all_archive"})

    assert poster["page_url"] == "https://chineseposters.net/posters/seen"
    assert poster["image_url"] == "https://chineseposters.net/sites/default/files/images/seen.jpg"


def test_backtothedate_prepared_triptych_parallel_stage_is_pixel_equivalent(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin("parallel-triptych", base=tmp_path)
    settings, _posters, _loader, _image = _hydrate_bank(
        plugin,
        monkeypatch,
        fit_mode="triptych",
        image_size=(200, 400),
        instance_uuid="backtothedate-parallel-instance",
    )
    req = _request("b" * 32)
    serial = plugin.prepare_presentation(
        settings,
        DeviceConfig(),
        request=req,
        resolved_theme_context=None,
    )
    expected_hash = hashlib.sha256(serial.image.tobytes()).hexdigest()
    runner = BoundedParallelStageRunner(
        governor=RuntimeResourceGovernor(
            snapshot_provider=lambda: {
                "available_mb": 200,
                "swap_percent": 0,
                "cpu_quota_cores": 2,
            }
        )
    )
    context = TaskContext.never_cancelled(
        deadline_monotonic=time.monotonic() + 20,
    )
    identity = InstanceIdentity(
        get_presentation_instance_uuid(settings),
        1,
        1,
    )

    with bind_long_task_runtime(
        context,
        identity,
        identity_validator=lambda candidate: candidate == identity,
        parallel_image_runner=runner,
    ):
        staged = plugin.prepare_presentation(
            settings,
            DeviceConfig(),
            request=req,
            resolved_theme_context=None,
        )

    assert hashlib.sha256(staged.image.tobytes()).hexdigest() == expected_hash
    assert runner.last_run_snapshot["parallel"] is True
    assert runner.last_run_snapshot["worker_count"] == 2
    assert not list(tmp_path.glob(".parallel-image-stage-*"))


# --- 2026-10-06 live regression: provider image layout and exhausted history ---

DATED_MAIN_DETAIL_HTML = """
<h1>Braving the wind and the waves, each reveals their remarkable abilities</h1>
<img src="/sites/default/files/2020-06/pc-1958-024.jpg" alt="">
<img src="../sites/default/files/sitepics/eight-immortals.jpg">
<img src="../sites/default/files/images/pc-1958-024-detail.jpg">
<img src="https://chineseposters.net/sites/default/files/sitepics/flick.png">
"""


def test_extract_poster_data_uses_dated_upload_main_image_not_detail_crop():
    plugin = make_plugin("dated-main-image")

    poster = plugin._extract_poster_data(
        DATED_MAIN_DETAIL_HTML,
        "https://chineseposters.net/posters/pc-1958-024",
    )

    assert poster["image_url"] == (
        "https://chineseposters.net/sites/default/files/2020-06/pc-1958-024.jpg"
    )


def test_extract_poster_data_skips_detail_crop_when_it_is_the_only_controlled_image():
    plugin = make_plugin("detail-crop-only")

    poster = plugin._extract_poster_data(
        '<h1>Crop only</h1><img src="/sites/default/files/images/x-1-detail.jpg">',
        "https://chineseposters.net/posters/x-1",
    )

    assert poster["image_url"] is None


@pytest.mark.parametrize(
    "path",
    [
        "/sites/default/files/sitepics/eight-immortals.jpg",
        "/sites/default/files/2020-6/short-month.jpg",
        "/sites/default/files/2020-06/nested/escape.jpg",
        "/sites/default/files/styles/thumb/2020-06/thumb.jpg",
        "/foo/sites/default/files/2020-06/prefixed.jpg",
    ],
)
def test_provider_image_paths_stay_limited_to_poster_upload_folders(path):
    plugin = make_plugin("image-path-boundary")

    with pytest.raises(RuntimeError):
        plugin._canonical_provider_url(f"https://chineseposters.net{path}", kind="image")


def _exhausted_history_fetch(list_url_marker):
    seen = "https://chineseposters.net/posters/seen"
    unparseable = "https://chineseposters.net/posters/dated-only"

    def fake_fetch(url, params=None):
        if list_url_marker in url:
            return '<a href="/posters/dated-only">Unseen</a><a href="/posters/seen">Seen</a>'
        if url == unparseable:
            return '<h1>Unseen</h1><img src="/sites/default/files/sitepics/banner.jpg">'
        assert url == seen
        return '<h1>Seen</h1><img src="/sites/default/files/images/seen.jpg">'

    return seen, fake_fetch


def test_theme_scan_reuses_shown_poster_when_every_unseen_candidate_is_unusable(monkeypatch):
    plugin = make_plugin("theme-exhausted-history")
    seen, fake_fetch = _exhausted_history_fetch("/themes/")
    plugin._write_state({"discarded_page_urls": [seen]})
    monkeypatch.setattr(plugin, "_fetch_text", fake_fetch)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.shuffle", lambda items: None)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.choice", lambda items: items[0])

    poster = plugin._select_random_poster({"sourceMode": "custom", "themeUrls": "/themes/one"})

    assert poster["page_url"] == seen


def test_archive_scan_reuses_shown_poster_when_every_unseen_candidate_is_unusable(monkeypatch):
    plugin = make_plugin("archive-exhausted-history")
    seen, fake_fetch = _exhausted_history_fetch("/posters/posters")
    plugin._write_state({"discarded_page_urls": [seen]})
    monkeypatch.setattr(plugin, "_fetch_text", fake_fetch)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.randint", lambda low, high: 0)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.shuffle", lambda items: None)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.choice", lambda items: items[0])

    poster = plugin._select_random_poster({"maxPage": 0, "sourceMode": "all_archive"})

    assert poster["page_url"] == seen


def test_unseen_usable_poster_still_wins_over_shown_fallback(monkeypatch):
    plugin = make_plugin("unseen-still-preferred")
    plugin._write_state({"discarded_page_urls": ["https://chineseposters.net/posters/seen"]})

    def fake_fetch(url, params=None):
        if "/themes/" in url:
            return '<a href="/posters/seen">Seen</a><a href="/posters/fresh">Fresh</a>'
        if url.endswith("/fresh"):
            return '<h1>Fresh</h1><img src="/sites/default/files/2021-03/fresh.jpg">'
        return '<h1>Seen</h1><img src="/sites/default/files/images/seen.jpg">'

    monkeypatch.setattr(plugin, "_fetch_text", fake_fetch)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.shuffle", lambda items: None)

    poster = plugin._select_random_poster({"sourceMode": "custom", "themeUrls": "/themes/one"})

    assert poster["page_url"] == "https://chineseposters.net/posters/fresh"


MINI_PAGER_HTML = (
    '<nav class="pager"><ul><li class="is-active">Page 1</li>'
    '<li class="pager__item--next"><a href="/posters/posters?page=1" rel="next">Next</a></li>'
    "</ul></nav>"
)


def test_mini_pager_does_not_shrink_archive_page_range(monkeypatch):
    plugin = make_plugin("mini-pager")
    monkeypatch.setattr(plugin, "_fetch_text", lambda url, params=None: MINI_PAGER_HTML)

    assert plugin._get_max_page({}) == backtothedate_module.DEFAULT_MAX_PAGE
    assert plugin._read_state()["max_page"] == backtothedate_module.DEFAULT_MAX_PAGE


def test_cached_mini_pager_page_count_is_not_trusted(monkeypatch):
    plugin = make_plugin("cached-mini-pager")
    plugin._write_state({
        "max_page": 1,
        "max_page_checked_at": datetime.now(timezone.utc).isoformat(),
    })
    monkeypatch.setattr(plugin, "_fetch_text", lambda url, params=None: MINI_PAGER_HTML)

    assert plugin._get_max_page({}) == backtothedate_module.DEFAULT_MAX_PAGE


def test_full_pager_can_extend_archive_page_range(monkeypatch):
    plugin = make_plugin("full-pager")
    monkeypatch.setattr(
        plugin, "_fetch_text",
        lambda url, params=None: '<a href="?page=1">2</a><a href="?page=397">Last</a>',
    )

    assert plugin._get_max_page({}) == 397


def test_configured_max_page_is_still_respected(monkeypatch):
    plugin = make_plugin("configured-max-page")
    monkeypatch.setattr(plugin, "_fetch_text", lambda url, params=None: pytest.fail("no discovery"))

    assert plugin._get_max_page({"maxPage": 3}) == 3


def test_exhausted_theme_pool_reuses_fallback_without_scanning_every_source(monkeypatch):
    plugin = make_plugin("bounded-exhausted-scan")
    themes = [f"/themes/t{index}" for index in range(6)]
    plugin._write_state({"discarded_page_urls": [f"https://chineseposters.net/posters/t{i}" for i in range(6)]})
    fetched_themes = []

    def fake_fetch(url, params=None):
        if "/themes/" in url:
            fetched_themes.append(url)
            name = url.rsplit("/", 1)[1]
            return f'<a href="/posters/{name}">Shown</a>'
        return f'<h1>Shown</h1><img src="/sites/default/files/images/{url.rsplit("/", 1)[1]}.jpg">'

    monkeypatch.setattr(plugin, "_fetch_text", fake_fetch)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.shuffle", lambda items: None)
    monkeypatch.setattr("plugins.backtothedate.backtothedate.random.choice", lambda items: items[0])

    poster = plugin._select_random_poster({"sourceMode": "custom", "themeUrls": " ".join(themes)})

    assert poster["page_url"] == "https://chineseposters.net/posters/t0"
    assert len(fetched_themes) == backtothedate_module.FALLBACK_SCAN_LIMIT


def _dated_poster(index):
    return {
        "page_url": f"https://chineseposters.net/posters/e13-{index}",
        "image_url": f"https://chineseposters.net/sites/default/files/2020-06/e13-{index}.jpg",
        "title": f"Dated upload poster {index}",
    }


def test_data_refill_ingests_dated_upload_posters_into_the_bank(monkeypatch):
    # 2026-10-06 live regression: selection accepted dated uploads, but the
    # bank still rejected them, so DATA "succeeded" without adding a poster.
    plugin = make_plugin("dated-bank-ingest")
    posters = [_dated_poster(index) for index in range(30)]
    candidates = iter(posters)
    loader = FakeImageLoader([Image.new("RGB", (200, 400), (index, 40, 80)) for index in range(30)])
    _use_image_loader(plugin, loader)
    monkeypatch.setattr(plugin, "_select_random_poster", lambda _settings: next(candidates))
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain", "sourceMode": "all_archive", "maxPage": 0},
        "dated-bank-instance",
    )

    plugin.generate_image(settings, DeviceConfig())

    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    document, profile = bank.load_for_data()
    urls = {record["image_url"] for record in bank.ready_records(document, profile, prune=False)}
    assert len(urls) == backtothedate_module.READY_TARGET
    assert all("/sites/default/files/2020-06/" in url for url in urls)


@pytest.mark.parametrize(
    "path",
    [
        "/sites/default/files/sitepics/eight-immortals.jpg",
        "/sites/default/files/2020-06/nested/escape.jpg",
        "/sites/default/files/styles/thumb/2020-06/thumb.jpg",
    ],
)
def test_bank_still_rejects_media_outside_poster_folders(path):
    plugin = make_plugin("bank-media-boundary")
    settings = bind_presentation_instance_identity({"sourceMode": "all_archive"}, "bank-boundary")
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())

    with pytest.raises(RuntimeError):
        bank.normalize_poster({
            "page_url": "https://chineseposters.net/posters/x-1",
            "image_url": f"https://chineseposters.net{path}",
            "title": "Boundary",
        })


def _count_bank_decodes(monkeypatch):
    decodes = []
    original = presentation_bank_module.safe_open_image

    def counted(payload, **kwargs):
        decodes.append(len(payload))
        return original(payload, **kwargs)

    monkeypatch.setattr(presentation_bank_module, "safe_open_image", counted)
    return decodes


def test_a_display_decodes_only_the_posters_it_draws_once_the_bank_is_verified(monkeypatch):
    plugin = make_plugin("decode-once-display")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    decodes = _count_bank_decodes(monkeypatch)
    resolution = DeviceConfig().get_resolution()

    bank = plugin._presentation_bank(settings, resolution)
    document, profile = bank.load_warm()
    assert len(bank.ready_records(document, profile, prune=False)) == 24
    assert decodes == []

    plugin.prepare_presentation(
        settings, DeviceConfig(), request=_request("a1" * 16), resolved_theme_context=None,
    )
    assert len(decodes) == 1


def test_a_poster_file_that_changed_is_decoded_again_and_a_broken_one_leaves_the_bank(monkeypatch):
    plugin = make_plugin("decode-again-when-changed")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    document, profile = bank.load_warm()
    protected = set(profile["current_selection"]["media_keys"])
    rewritten, broken = [
        record for record in profile["records"] if record["media_key"] not in protected
    ][:2]
    decodes = _count_bank_decodes(monkeypatch)

    output = BytesIO()
    Image.new("RGB", (200, 400), "green").save(output, format="PNG")
    bank.media.path(rewritten["media_key"], suffix=".png").write_bytes(output.getvalue())
    bank.media.path(broken["media_key"], suffix=".png").write_bytes(b"not a picture")

    ready = bank.ready_records(document, profile, prune=False)

    assert len(decodes) == 2
    assert broken["media_key"] not in {record["media_key"] for record in ready}
    assert rewritten["media_key"] in {record["media_key"] for record in ready}
    assert len(ready) == 23
    # The rewritten file is remembered again; the broken one is tried again each time.
    bank.ready_records(document, profile, prune=False)
    assert len(decodes) == 3


def test_a_data_refresh_of_a_full_bank_decodes_only_the_poster_it_draws(monkeypatch):
    plugin = make_plugin("decode-once-data")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    decodes = _count_bank_decodes(monkeypatch)
    monkeypatch.setattr(
        plugin, "_select_random_poster", lambda _settings: pytest.fail("a full bank is not refilled"),
    )

    plugin.generate_image(settings, DeviceConfig())

    assert len(decodes) == 1


def test_posters_near_their_end_are_told_from_fresh_ones_by_age_alone():
    now = datetime.now(timezone.utc)
    records = [
        {"media_key": "fresh", "downloaded_at": (now - timedelta(hours=21)).isoformat()},
        {"media_key": "due", "downloaded_at": (now - timedelta(hours=23)).isoformat()},
        {"media_key": "undated"},
    ]
    bank_type = presentation_bank_module.PosterPresentationBank

    fresh = bank_type.records_with_remaining(records, backtothedate_module.DATA_REFRESH_HORIZON_SECONDS)

    assert [record["media_key"] for record in fresh] == ["fresh"]
    assert [record["media_key"] for record in bank_type.records_with_remaining(records, 0)] == ["fresh", "due"]


def test_a_verified_poster_counts_as_used_once_a_day_and_stays_remembered(monkeypatch):
    plugin = make_plugin("in-use-touch")
    settings, _posters, _loader, _image = _hydrate_bank(plugin, monkeypatch)
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    document, profile = bank.load_warm()
    record = profile["records"][0]
    target = bank.media.path(record["media_key"], suffix=".png")
    bank.check_media(record)
    old = time.time() - 30 * 60 * 60
    os.utime(target, (old, old))
    bank.load_media(record)
    assert target.stat().st_mtime > old + 60
    os.utime(target, (old, old))
    presentation_bank_module._DECODED_MEDIA.put(target, (target.stat().st_size, target.stat().st_mtime_ns))
    decodes = _count_bank_decodes(monkeypatch)

    bank.check_media(record)
    bank.check_media(record)

    assert target.stat().st_mtime > old + 60
    assert decodes == []


def test_a_stored_poster_keeps_every_pixel(monkeypatch):
    plugin = make_plugin("stored-pixels")
    settings = bind_presentation_instance_identity(
        {"fitMode": "contain", "sourceMode": "all_archive", "maxPage": 0}, "stored-pixels-instance",
    )
    bank = plugin._presentation_bank(settings, DeviceConfig().get_resolution())
    _document, profile = bank.load_for_data()
    source = Image.effect_noise((120, 200), 64).convert("RGB")

    record = bank.ingest(profile, _poster(1), source)

    assert bank.load_media(record).tobytes() == source.tobytes()


def test_one_refresh_fetches_each_page_once_and_the_next_fetches_it_again(monkeypatch, tmp_path):
    plugin = make_plugin("run-page-memo", base=tmp_path)
    requests = []

    class Client:
        def request_text(self, method, url, **kwargs):
            requests.append((url, kwargs.get("params")))
            return SimpleNamespace(data=f"page {len(requests)}")

    monkeypatch.setattr(backtothedate_module, "get_http_client", Client)
    theme = backtothedate_module.MAO_ERA_THEME_URLS[0]

    def run():
        token = backtothedate_module._RUN_MEMO.set(backtothedate_module._RunMemo())
        try:
            return [
                plugin._fetch_text(theme),
                plugin._fetch_text(theme, params={"page": 2}),
                plugin._fetch_text(theme),
                plugin._fetch_text(theme, params={"page": 2}),
            ]
        finally:
            backtothedate_module._RUN_MEMO.reset(token)

    assert run() == ["page 1", "page 2", "page 1", "page 2"]
    assert requests == [(theme, None), (theme, {"page": 2})]
    assert run() == ["page 3", "page 4", "page 3", "page 4"]
    # Outside a refresh nothing is kept.
    assert plugin._fetch_text(theme) == "page 5"
    assert plugin._fetch_text(theme) == "page 6"


def test_the_pages_one_refresh_keeps_are_bounded_newest_first():
    memo = backtothedate_module._RunMemo(page_characters=10)
    memo.keep_page("a", "aaaa")
    memo.keep_page("b", "bbbb")
    assert memo.page("a") == "aaaa"
    memo.keep_page("c", "cccc")
    memo.keep_page("huge", "x" * 11)

    assert memo.page("b") is None
    assert memo.page("a") == "aaaa" and memo.page("c") == "cccc"
    assert memo.page("huge") is None


def test_posters_of_one_theme_share_its_background_within_a_refresh(monkeypatch, tmp_path):
    plugin = make_plugin("run-theme-memo", base=tmp_path)
    json_calls = []
    photo_calls = []
    photo = BytesIO()
    Image.new("RGB", (400, 300), (90, 120, 150)).save(photo, format="JPEG")

    def fetch_json(url, params=None):
        json_calls.append(url)
        return {"title": "上山下乡运动", "extract": "上山下乡运动是一场政治运动。",
                "thumbnail": {"source": "https://upload.wikimedia.org/a/b/photo.jpg"}}

    def fetch_photo(url):
        photo_calls.append(url)
        if len(photo_calls) == 1:
            raise RuntimeError("photo host is down")
        return photo.getvalue()

    monkeypatch.setattr(plugin, "_fetch_json", fetch_json)
    monkeypatch.setattr(plugin, "_fetch_photo", fetch_photo)
    poster = {**_poster(1), "meta": {"themes": [{"slug": "up-to-the-mountains", "name": "Up to the mountains"}]}}

    token = backtothedate_module._RUN_MEMO.set(backtothedate_module._RunMemo())
    try:
        without_photo = plugin._enrich_poster(poster)["meta"]
        first = plugin._enrich_poster(poster)["meta"]
        second = plugin._enrich_poster({**_poster(2), "meta": dict(poster["meta"])})["meta"]
    finally:
        backtothedate_module._RUN_MEMO.reset(token)

    assert "theme_photo" not in without_photo and without_photo["theme_summary"]
    assert first["theme_photo"] and second == first
    assert len(json_calls) == 2 and len(photo_calls) == 2
