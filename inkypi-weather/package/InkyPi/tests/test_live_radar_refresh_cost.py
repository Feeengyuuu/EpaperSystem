"""What one LiveRadar refresh asks the network for, and how it ends when it is cancelled."""

import json
import sys
from io import BytesIO
from pathlib import Path

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import plugins.live_radar.live_radar as live_radar_module  # noqa: E402
from plugins.live_radar.live_radar import LiveRadar  # noqa: E402
from runtime.long_task_executor import InstanceIdentity, bind_long_task_runtime  # noqa: E402
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded  # noqa: E402


class FakeDeviceConfig:
    def get_resolution(self):
        return (800, 480)

    def get_config(self, key=None, default=None):
        values = {"orientation": "horizontal", "theme": "night"}
        return values if key is None else values.get(key, default)


class JsonResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def _plugin(tmp_path):
    plugin = LiveRadar({"id": "live_radar"})
    plugin._write_context = lambda *args, **kwargs: None
    plugin._write_source_health = lambda *args, **kwargs: None
    plugin._cache_dir = lambda: tmp_path
    return plugin


def _cover_session(monkeypatch, calls):
    buffer = BytesIO()
    Image.new("RGB", (32, 18), (24, 180, 240)).save(buffer, "JPEG")

    class FakeResponse:
        headers = {}

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            yield buffer.getvalue()

        def close(self):
            return None

    class FakeSession:
        trust_env = False

        def get(self, url, timeout, headers, stream=False):
            calls.append(url)
            return FakeResponse()

    monkeypatch.setattr(live_radar_module, "get_http_session", lambda: FakeSession())


@pytest.mark.parametrize("failure", ["retry", "stream", "cancel", "cancel_read", "cancel_get"])
def test_media_budget_also_covers_provider_backoff_and_response_chunks(monkeypatch, tmp_path, failure):
    import requests
    from utils.http_client import DeadlineRetry, TimeoutSession

    plugin = _plugin(tmp_path)
    plugin._fetch_statuses = lambda *_: [
        {"ok": True, "platform": "twitch", "id": "test", "status": {"isLive": True}}]
    waits, chunks, closed = [], [], []
    clock = [0.0]
    plugin._status_refresh_clock = lambda: clock[0]
    context = TaskContext.never_cancelled(deadline_monotonic=180, clock=lambda: clock[0])

    def wait(delay):
        waits.append(delay)
        clock[0] += delay
        return False

    monkeypatch.setattr(context.cancel_event, "wait", wait)

    class SlowImage:
        headers = {}

        def iter_content(self, chunk_size):
            for index in range(15):
                clock[0] += 2
                chunks.append(index)
                if failure in {"cancel", "cancel_read"} and index == 1:
                    context.cancel_event.set()
                    if failure == "cancel_read":
                        raise requests.Timeout("read stopped")
                yield b"payload"

        def close(self):
            closed.append(True)

    def request(*_args, **_kwargs):
        if failure == "cancel_get":
            context.cancel_event.set()
            raise requests.ConnectionError("request stopped")
        if failure == "retry":
            response = requests.Response()
            response.status_code = 503
            response.headers["Retry-After"] = "90"
            DeadlineRetry(total=1).sleep(response)
            raise requests.Timeout("fixture")
        return SlowImage()

    def draw(*_):
        plugin._load_cover_source("https://example.test/slow.jpg", 60)
        return Image.new("RGB", (800, 480))

    monkeypatch.setattr(requests.Session, "request", request)
    plugin._render_dashboard = draw
    settings = {"roomsText": "twitch|test|Test"}
    with TimeoutSession() as session, bind_long_task_runtime(context, InstanceIdentity("radar", 1, 1)):
        monkeypatch.setattr(live_radar_module, "get_http_session", lambda: session)
        if failure.startswith("cancel"):
            with pytest.raises(TaskCancelled):
                plugin.generate_image(settings, FakeDeviceConfig())
            assert len(chunks) == (0 if failure == "cancel_get" else 2)
            assert not list(tmp_path.glob("*.retry.json"))
        else:
            plugin.generate_image(settings, FakeDeviceConfig()).close()
    assert not waits
    assert clock[0] <= 20
    if failure not in {"retry", "cancel_get"}:
        assert closed == [True]


def test_retry_wait_guard_is_local_and_restored_after_optional_media(monkeypatch):
    import requests
    from utils.http_client import DeadlineRetry

    response = requests.Response()
    response.status_code = 503
    response.headers["Retry-After"] = "17"
    waits = []
    monkeypatch.setattr("utils.http_client.time.sleep", waits.append)

    def expired(delay):
        raise TimeoutError("optional media budget exhausted")

    with DeadlineRetry.for_context(None):
        with pytest.raises(TimeoutError, match="optional media budget exhausted"):
            with DeadlineRetry.guard_retries(expired):
                DeadlineRetry(total=1).sleep(response)
        DeadlineRetry(total=1).sleep(response)
    assert waits == [17]


@pytest.mark.parametrize(("rooms", "limit", "stored"), [
    (1, 3, (960, 540)), (2, 3, (800, 450)), (3, 3, (534, 300)), (4, 1, (960, 540)),
])
def test_shared_cover_cache_keeps_enough_detail_for_the_largest_slot(monkeypatch, tmp_path, rooms, limit, stored):
    plugin = _plugin(tmp_path)
    plugin._fetch_statuses = lambda entries, *_: [
        {"ok": True, "platform": entry["platform"], "id": entry["id"], "status": {"isLive": True}}
        for entry in entries
    ]
    buffer = BytesIO()
    # Encoded portrait, displayed landscape. Draft decoding precedes EXIF rotation.
    with Image.new("RGB", (1800, 3200), (1, 100, 50)) as source:
        exif = source.getexif()
        exif[274] = 6
        source.save(buffer, "JPEG", exif=exif)

    calls = []

    class Session:
        headers = {}

        def get(self, url, **kwargs):
            calls.append(url)
            return self

        def iter_content(self, chunk_size):
            yield buffer.getvalue()

        def close(self):
            pass

    cover_url = "https://example.test/cover.jpg"
    avatar_url = "https://example.test/avatar.jpg"
    monkeypatch.setattr(live_radar_module, "get_http_session", Session)

    sizes = []

    def draw(*_):
        with plugin._load_cover_source(cover_url, 60) as cover:
            sizes.append(cover.size)
        with plugin._load_avatar_source(avatar_url) as avatar:
            sizes.append(avatar.size)
        return Image.new("RGB", (800, 480))

    plugin._render_dashboard = draw
    settings = {"roomsText": "\n".join(f"twitch|user{i}|Test {i}" for i in range(rooms)), "maxLiveCards": limit}
    plugin.generate_image(settings, FakeDeviceConfig()).close()
    assert sizes == [stored, (256, 144)]
    with Image.open(plugin._cover_cache_path(cover_url)) as cached:
        assert cached.size == stored
    with plugin._load_cover_source(cover_url, 60) as hit:
        assert hit.size == stored
    assert calls == [cover_url, avatar_url]
    # A later caller outside this render should get the original upper bound.
    with plugin._load_cover_source("https://example.test/other.jpg", 60) as standalone:
        assert standalone.size == (960, 540)


@pytest.mark.parametrize(("source_size", "expected"), [
    ((2000, 400), (960, 192)), ((900, 1600), (304, 540)), ((320, 180), (320, 180)),
])
def test_cropped_covers_preserve_short_side_detail_without_upscaling(source_size, expected):
    policy = live_radar_module._MediaPolicy(cover_width=534)
    with Image.new("RGB", source_size) as source:
        source.thumbnail(policy.thumbnail_bounds(source, live_radar_module.COVER_MAX_SIZE))
        assert source.size == expected


def test_slow_snapshots_leave_time_for_the_dashboard_and_do_not_poison_other_media(monkeypatch, tmp_path):
    plugin = _plugin(tmp_path)
    plugin._fetch_statuses = lambda *_args: [
        {"ok": True, "platform": "twitch", "id": "xqc", "error": "", "status": {"isLive": True}}]
    clock = [0.0]
    plugin._status_refresh_clock = lambda: clock[0]
    calls = []
    last = "https://example.test/later.png"

    class Slow:
        def get(self, url, timeout, **kwargs):
            calls.append(url)
            clock[0] += timeout
            raise TimeoutError("slow image")

    def draw(*args):
        for index in range(13):
            plugin._load_cover_source(f"https://example.test/{index}.jpg", 60)
        assert plugin._load_avatar_source(last) is None
        return Image.new("RGB", (800, 480))

    monkeypatch.setattr(live_radar_module, "get_http_session", Slow)
    plugin._render_dashboard = draw
    with plugin.generate_image({"roomsText": "twitch|xqc|xQc"}, FakeDeviceConfig()) as image:
        assert image.size == (800, 480)
    assert 0 < clock[0] <= 20
    assert last not in calls
    assert not plugin._avatar_cache_path(last).with_suffix(".retry.json").exists()
    # A later render has its own allowance. Skipped media are eligible immediately.
    _cover_session(monkeypatch, calls)
    with plugin._load_avatar_source(last) as avatar:
        assert avatar.size == (32, 18)
    assert calls[-1] == last


def test_dashboard_reserves_the_last_five_seconds_of_an_existing_task(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path)
    plugin._fetch_statuses = lambda *_args: [
        {"ok": True, "platform": "twitch", "id": "xqc", "error": "", "status": {"isLive": True}}]
    calls = []
    _cover_session(monkeypatch, calls)
    context = TaskContext.never_cancelled(deadline_monotonic=100, clock=lambda: 96)

    def draw(*args):
        assert plugin._load_cover_source("https://example.test/stream.jpg", 60) is None
        return Image.new("RGB", (800, 480))

    plugin._render_dashboard = draw
    with bind_long_task_runtime(context, InstanceIdentity("radar", 1, 1)):
        plugin.generate_image({"roomsText": "twitch|xqc|xQc"}, FakeDeviceConfig()).close()
    assert not calls
    assert not list(tmp_path.glob("*.retry.json"))


def test_a_cover_is_reused_for_hours_unless_its_card_is_live():
    seconds = LiveRadar._cover_cache_seconds
    assert seconds({"status": "live"}, 60) == 60
    for status in ("offline", "replay", "error"):
        assert seconds({"status": status}, 60) == live_radar_module.IDLE_COVER_CACHE_SECONDS


def test_refreshes_five_minutes_apart_download_only_the_live_cover_again(monkeypatch, tmp_path):
    plugin = _plugin(tmp_path)
    calls = []
    _cover_session(monkeypatch, calls)
    now = [1_000_000.0]
    monkeypatch.setattr(live_radar_module.time, "time", lambda: now[0])
    monkeypatch.setattr("utils.resource_cache.time.time", lambda: now[0])
    cards = [
        {"status": "live", "cover": "https://example.test/live.jpg"},
        {"status": "offline", "cover": "https://example.test/offline.jpg"},
        {"status": "replay", "cover": "https://example.test/replay.jpg"},
    ]

    def refresh():
        for card in cards:
            cover = plugin._load_cover_source(card["cover"], plugin._cover_cache_seconds(card, 60))
            assert cover is not None
            cover.close()

    refresh()
    assert len(calls) == 3
    for _ in range(12):
        now[0] += 300
        refresh()
    assert calls.count("https://example.test/live.jpg") == 13
    assert calls.count("https://example.test/offline.jpg") == 1
    assert calls.count("https://example.test/replay.jpg") == 1
    now[0] += live_radar_module.IDLE_COVER_CACHE_SECONDS
    refresh()
    assert calls.count("https://example.test/offline.jpg") == 2


def test_a_long_kept_cover_outlives_a_failed_fetch_by_ten_minutes(monkeypatch, tmp_path):
    plugin = _plugin(tmp_path)
    calls = []
    _cover_session(monkeypatch, calls)
    now = [1_000_000.0]
    monkeypatch.setattr("utils.resource_cache.time.time", lambda: now[0])
    url = "https://example.test/offline.jpg"
    idle = live_radar_module.IDLE_COVER_CACHE_SECONDS
    plugin._load_cover_source(url, idle).close()

    class Offline:
        def get(self, *args, **kwargs):
            raise OSError("offline")

    monkeypatch.setattr(live_radar_module, "get_http_session", lambda: Offline())
    now[0] += idle + 60
    stale = plugin._load_cover_source(url, idle)
    assert stale is not None and stale.info["resource_cache_state"] == "stale"
    stale.close()
    now[0] += live_radar_module.COVER_STALE_SECONDS
    assert plugin._load_cover_source(url, idle) is None


def _twitch_session(calls, users_error=None):
    class FakeSession:
        def post(self, url, params, timeout, headers):
            return JsonResponse({"access_token": "token", "expires_in": 3600})

        def get(self, url, params, timeout, headers):
            calls.append(url)
            if url == live_radar_module.TWITCH_USERS_URL:
                if users_error and users_error[0]:
                    raise users_error[0]
                return JsonResponse({"data": [
                    {"login": "one", "display_name": "One Profile", "profile_image_url": "https://x.test/one.png"},
                ]})
            return JsonResponse({"data": []})

    return FakeSession()


def _twitch(plugin, session, logins=("one", "gone")):
    rooms = [{"platform": "twitch", "id": login, "label": "", "isFav": False} for login in logins]
    return plugin._fetch_twitch_statuses_direct(session, rooms, 9, True, "id", "secret")


def test_twitch_profiles_are_asked_for_once_a_day_and_streams_every_time(tmp_path):
    plugin = _plugin(tmp_path)
    now = [1_000_000.0]
    plugin._bilibili_room_map_clock = lambda: now[0]
    calls = []
    session = _twitch_session(calls)

    first = _twitch(plugin, session)
    now[0] += 300
    second = _twitch(plugin, session)

    assert calls.count(live_radar_module.TWITCH_STREAMS_URL) == 2
    assert calls.count(live_radar_module.TWITCH_USERS_URL) == 1
    assert first == second
    assert second[0]["status"]["owner"] == "One Profile"
    assert second[0]["status"]["avatar"] == "https://x.test/one.png"
    assert second[1]["status"]["avatar"] == ""

    _twitch(plugin, session, logins=("one", "gone", "new"))
    assert calls.count(live_radar_module.TWITCH_USERS_URL) == 2
    now[0] += live_radar_module.TWITCH_USERS_TTL_SECONDS
    _twitch(plugin, session, logins=("one", "gone", "new"))
    assert calls.count(live_radar_module.TWITCH_USERS_URL) == 3


def test_kept_twitch_profiles_stand_in_when_the_profile_request_fails(tmp_path):
    plugin = _plugin(tmp_path)
    now = [1_000_000.0]
    plugin._bilibili_room_map_clock = lambda: now[0]
    calls = []
    error = [None]
    session = _twitch_session(calls, error)
    _twitch(plugin, session)
    now[0] += live_radar_module.TWITCH_USERS_TTL_SECONDS + 1
    error[0] = RuntimeError("profiles down")

    results = _twitch(plugin, session)

    assert calls.count(live_radar_module.TWITCH_USERS_URL) == 2
    assert results[0]["status"]["owner"] == "One Profile"


def test_reading_kept_twitch_profiles_marks_the_file_in_use(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path)
    _twitch(plugin, _twitch_session([]))
    marked = []
    monkeypatch.setattr(live_radar_module, "touch_in_use", marked.append)

    plugin._read_twitch_users(["one"])

    assert marked == [tmp_path / "twitch_users.json"]


def test_cancelling_the_twitch_profile_request_ends_the_refresh(tmp_path):
    plugin = _plugin(tmp_path)
    with pytest.raises(TaskCancelled):
        _twitch(plugin, _twitch_session([], [TaskCancelled("stop")]))


def _bilibili_session(calls, cancel_on=None):
    class FakeSession:
        def get(self, url, params, timeout, headers):
            calls.append(url)
            if cancel_on and cancel_on in url:
                raise TaskDeadlineExceeded("deadline")
            if "get_info" in url:
                room_id = params["room_id"]
                return JsonResponse({"code": 0, "data": {"uid": int(room_id) + 1000, "room_id": int(room_id)}})
            return JsonResponse({"code": 0, "data": {
                uid: {"uid": int(uid), "live_status": 0, "uname": f"Streamer {uid}"}
                for key, uid in params if key == "uids[]"
            }})

    return FakeSession()


def test_bilibili_room_entries_written_together_come_due_a_few_at_a_time(tmp_path):
    plugin = _plugin(tmp_path)
    now = [1_000_000.0]
    plugin._bilibili_room_map_clock = lambda: now[0]
    rooms = [{"platform": "bilibili", "id": str(1000 + index * 37), "isFav": False} for index in range(35)]
    calls = []
    session = _bilibili_session(calls)

    plugin._fetch_bilibili_statuses_direct(session, rooms, 9, True)
    assert sum("get_info" in url for url in calls) == 35

    now[0] += live_radar_module.BILIBILI_ROOM_MAP_TTL_SECONDS - 1
    del calls[:]
    plugin._fetch_bilibili_statuses_direct(session, rooms, 9, True)
    assert sum("get_info" in url for url in calls) == 0

    per_refresh = []
    for _ in range(live_radar_module.BILIBILI_ROOM_MAP_SPREAD_SECONDS // 300 + 1):
        now[0] += 300
        del calls[:]
        plugin._fetch_bilibili_statuses_direct(session, rooms, 9, True)
        per_refresh.append(sum("get_info" in url for url in calls))
    assert sum(per_refresh) == 35
    assert max(per_refresh) <= 3


def test_a_bilibili_room_map_without_spread_is_still_read_and_marked_in_use(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path)
    plugin._bilibili_room_map_clock = lambda: 2_000_000.0
    path = tmp_path / "bilibili_room_map.json"
    path.write_text(json.dumps({"version": 1, "rooms": {"101": {
        "missing": False, "updated_at": 2_000_000.0 - 3600, "uid": "1101", "room_info": {"uid": 1101},
    }}}), encoding="utf-8")
    marked = []
    monkeypatch.setattr(live_radar_module, "touch_in_use", marked.append)
    calls = []

    results = plugin._fetch_bilibili_statuses_direct(
        _bilibili_session(calls), [{"platform": "bilibili", "id": "101", "isFav": False}], 9, True)

    assert not any("get_info" in url for url in calls)
    assert results[0]["ok"] is True
    assert marked == [path]


@pytest.mark.parametrize("stage", ["get_info", "get_status_info_by_uids"])
def test_a_deadline_in_a_bilibili_request_ends_the_refresh(tmp_path, monkeypatch, stage):
    plugin = _plugin(tmp_path)
    assert stage in live_radar_module.BILIBILI_ROOM_INFO_URL + live_radar_module.BILIBILI_UID_STATUS_URL
    room = {"platform": "bilibili", "id": "101", "isFav": False}
    monkeypatch.setattr(live_radar_module, "get_http_session", lambda: _bilibili_session([], cancel_on=stage))
    with pytest.raises(TaskDeadlineExceeded):
        plugin._fetch_statuses([room], "https://example.test/batch", 9, True)


def _aggregator_rooms():
    return [
        {"platform": "douyu", "id": "1", "label": "One", "isFav": False},
        {"platform": "douyu", "id": "2", "label": "Two", "isFav": False},
    ]


def test_douyu_splits_large_failed_batches_until_full_batch_can_be_tried_again(tmp_path):
    plugin = _plugin(tmp_path)
    now = [0.0]
    plugin._batch_clock = lambda: now[0]
    rooms = [{"platform": "douyu", "id": str(i)} for i in range(22)]
    sizes = []

    class Session:
        def post(self, url, json, timeout, headers):
            chunk = json["rooms"]
            sizes.append(len(chunk))
            if len(chunk) > 5 and now[0] == 0:
                raise RuntimeError("large batch failed")
            return JsonResponse({"results": [
                {**room, "ok": True, "status": {"isLive": False}} for room in reversed(chunk)
            ]})

    for when, expected in [(0, [10, 5, 5, 5, 5, 2]), (60, [5, 5, 5, 5, 2]), (301, [10, 10, 2])]:
        sizes.clear()
        now[0] = when
        results = plugin._fetch_aggregator_platform(Session(), rooms, "https://example.test/b", 9, False, "douyu")
        assert sizes == expected
        assert [r["id"] for r in results if r["ok"]] == [r["id"] for r in rooms]


@pytest.mark.parametrize("limited", [True, False])
def test_douyu_outage_stops_after_two_failed_probes_or_immediately_on_rate_limit(tmp_path, limited):
    from requests import HTTPError, Response

    plugin = _plugin(tmp_path)
    sizes = []
    rooms = [{"platform": "douyu", "id": str(i)} for i in range(22)]

    class Session:
        def post(self, url, json, timeout, headers):
            sizes.append(len(json["rooms"]))
            response = Response()
            response.status_code = 429 if limited else 502
            raise HTTPError(response=response)

    results = plugin._fetch_aggregator_platform(Session(), rooms, "https://example.test/b", 9, False, "douyu")
    assert sizes == ([10] if limited else [10, 5, 5])
    assert [r["id"] for r in results if not r["ok"]] == [r["id"] for r in rooms]
    assert not plugin._batch_circuit_is_open("kick")


def test_a_cancelled_batch_request_ends_the_refresh_and_leaves_batching_on(tmp_path):
    plugin = _plugin(tmp_path)
    calls = []

    class FakeSession:
        def post(self, url, json, timeout, headers):
            calls.append(len(json["rooms"]))
            raise TaskCancelled("stop")

    with pytest.raises(TaskCancelled):
        plugin._fetch_aggregator_platform(FakeSession(), _aggregator_rooms(), "https://example.test/b", 20, False, "douyu")

    assert calls == [2]
    assert not plugin._batch_circuit_is_open("douyu")


def test_running_out_of_refresh_time_leaves_batching_on(tmp_path):
    plugin = _plugin(tmp_path)
    now = [0.0]
    plugin._status_refresh_clock = lambda: now[0]
    plugin._batch_clock = lambda: now[0]
    plugin._status_refresh_deadline = 15.0

    class FakeSession:
        def post(self, url, json, timeout, headers):
            pytest.fail("no time is left for a request")

    now[0] = 16.0
    results = plugin._fetch_aggregator_platform(
        FakeSession(), _aggregator_rooms(), "https://example.test/b", 20, False, "douyu")

    assert all(result["ok"] is False for result in results)
    assert not plugin._batch_circuit_is_open("douyu")


def test_a_failed_batch_request_with_time_left_still_turns_batching_off(tmp_path):
    plugin = _plugin(tmp_path)
    now = [0.0]
    plugin._status_refresh_clock = lambda: now[0]
    plugin._batch_clock = lambda: now[0]
    plugin._status_refresh_deadline = 55.0
    calls = []

    class FakeSession:
        def post(self, url, json, timeout, headers):
            calls.append(len(json["rooms"]))
            if len(json["rooms"]) > 1:
                raise RuntimeError("HTTP 500")
            room = json["rooms"][0]
            return JsonResponse({"results": [{"ok": True, "platform": room["platform"], "id": room["id"],
                                              "status": {"isLive": False}}]})

    plugin._fetch_aggregator_platform(FakeSession(), _aggregator_rooms(), "https://example.test/b", 20, False, "douyu")

    assert calls == [2, 1, 1]
    assert plugin._batch_circuit_is_open("douyu")


@pytest.mark.parametrize("error", [TaskCancelled("stop"), TaskDeadlineExceeded("late")])
def test_a_cancelled_status_fetch_is_not_drawn_from_the_old_cache(tmp_path, error):
    plugin = _plugin(tmp_path)
    plugin._read_cache = lambda key: {"fetched_at": 0, "results": [
        {"ok": True, "platform": "twitch", "id": "xqc", "error": "", "status": {"isLive": True}}]}

    def cancelled(*_args, **_kwargs):
        raise error

    plugin._fetch_statuses = cancelled
    plugin._render_dashboard = lambda *_args, **_kwargs: pytest.fail("a cancelled refresh drew a page")

    with pytest.raises(type(error)):
        plugin.generate_image({"roomsText": "twitch|xqc|xQc"}, FakeDeviceConfig())


def test_a_cancelled_render_does_not_become_the_failure_page(tmp_path):
    plugin = _plugin(tmp_path)
    plugin._fetch_statuses = lambda *_args, **_kwargs: [
        {"ok": True, "platform": "twitch", "id": "xqc", "error": "", "status": {"isLive": True}}]

    def cancelled(*_args, **_kwargs):
        raise TaskCancelled("stop")

    plugin._render_dashboard = cancelled
    plugin._render_failure_dashboard = lambda *_args, **_kwargs: pytest.fail("drew the failure page")

    with pytest.raises(TaskCancelled):
        plugin.generate_image({"roomsText": "twitch|xqc|xQc"}, FakeDeviceConfig())


def test_the_status_cache_is_written_on_one_line_and_an_indented_one_is_still_read(tmp_path):
    plugin = _plugin(tmp_path)
    data = {"fetched_at": 12.5, "results": [{"id": "直播", "status": {"isLive": True}}]}

    plugin._write_cache("key", data)

    text = (tmp_path / "key.json").read_text(encoding="utf-8")
    assert "\n" not in text and ": " not in text and "直播" in text
    assert plugin._read_cache("key") == data
    (tmp_path / "old.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    assert plugin._read_cache("old") == data
