"""Source fetches that run side by side inside one refresh command."""

import threading

import pytest

import plugins.live_radar.live_radar as live_radar_module
from plugins.live_radar.live_radar import LiveRadar
from runtime.long_task_executor import InstanceIdentity, bind_long_task_runtime, current_task_context
from runtime.provider_lanes import run_provider_lanes
from runtime.refresh_contracts import TaskCancelled, TaskContext

WAIT = 10


def _lane_threads():
    return [thread for thread in threading.enumerate() if thread.name.startswith("inkypi-provider-lane")]


def test_lanes_overlap_within_the_worker_limit_and_answer_in_order():
    both_running = threading.Barrier(2, timeout=WAIT)
    lock, running, peak = threading.Lock(), [0], [0]

    def lane(name, meet):
        def run():
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            if meet:
                both_running.wait()
            with lock:
                running[0] -= 1
            return name
        return run

    names = ["a", "b", "c", "d"]
    assert run_provider_lanes([lane(name, name in "ab") for name in names], 2) == names
    assert peak[0] == 2
    assert not _lane_threads()


def test_a_single_lane_stays_on_the_calling_thread():
    assert run_provider_lanes([threading.get_ident], 2) == [threading.get_ident()]


def test_every_lane_sees_the_command_context_and_cancellation_wins_after_all_have_finished():
    context = TaskContext.never_cancelled(deadline_monotonic=float("inf"))
    started = threading.Event()
    seen, finished = [], []

    def failing():
        assert started.wait(WAIT)
        context.cancel_event.set()
        raise ValueError("source broke")

    def requesting():
        seen.append(current_task_context())
        started.set()
        assert context.cancel_event.wait(WAIT)
        finished.append(True)
        current_task_context().raise_if_cancelled()

    def never_started():
        raise AssertionError("a queued lane must not start after the cancellation")

    with bind_long_task_runtime(context, InstanceIdentity("radar", 1, 1)):
        with pytest.raises(TaskCancelled):
            run_provider_lanes([failing, requesting, never_started], 2)
    assert seen == [context] and finished == [True]
    assert not _lane_threads()


def test_the_first_lanes_error_is_raised_when_nothing_was_cancelled():
    def broken(error):
        def run():
            raise error
        return run

    with pytest.raises(KeyError):
        run_provider_lanes([lambda: 1, broken(KeyError("x")), broken(ValueError("y"))], 2)


def _radar(monkeypatch):
    plugin = LiveRadar({"id": "live_radar"})
    plugin._written = []
    plugin._write_source_health = plugin._written.append
    monkeypatch.setattr(live_radar_module, "get_http_session", lambda: object())
    return plugin


def _answers(rooms):
    return [{"ok": True, "platform": room["platform"], "id": room["id"], "status": {"isLive": False}} for room in rooms]


ROOMS = [{"platform": platform, "id": f"{platform}-{index}", "label": "", "isFav": False}
         for index in range(2) for platform in ("twitch", "douyu", "bilibili", "youtube", "douyin", "kick")]


def test_live_radar_asks_two_platforms_at_a_time_and_keeps_the_room_and_health_order(monkeypatch):
    plugin = _radar(monkeypatch)
    douyu_started, others_done = threading.Event(), threading.Event()

    def relayed(_session, rooms, _url, _timeout, _avatars, platform):
        if platform == "douyu":
            douyu_started.set()
            assert others_done.wait(WAIT), "the other platforms waited for Douyu"
        return _answers(rooms)

    def twitch(_session, rooms, *_args):
        assert douyu_started.wait(WAIT)
        others_done.set()
        return _answers(rooms)

    plugin._fetch_aggregator_platform = relayed
    plugin._fetch_twitch_statuses_direct = twitch
    for name in ("bilibili", "douyin", "youtube"):
        setattr(plugin, f"_fetch_{name}_statuses_direct", lambda _session, rooms, *_args: _answers(rooms))

    results = plugin._fetch_statuses(ROOMS, "https://example.test/batch", 9, False)

    assert [result["id"] for result in results] == [room["id"] for room in ROOMS]
    health, = plugin._written
    assert list(health) == ["twitch", "bilibili", "douyin", "youtube", "douyu", "kick"]
    assert {entry["success"] for entry in health.values()} == {2}
    assert not _lane_threads()


def test_live_radar_cancelled_in_one_platform_leaves_no_thread_and_writes_nothing(monkeypatch):
    plugin = _radar(monkeypatch)
    context = TaskContext.never_cancelled(deadline_monotonic=float("inf"))

    def cancelled(*_args):
        context.cancel_event.set()
        context.raise_if_cancelled()

    plugin._fetch_aggregator_platform = lambda _session, rooms, *_args: _answers(rooms)
    plugin._fetch_twitch_statuses_direct = plugin._fetch_bilibili_statuses_direct = cancelled
    plugin._fetch_douyin_statuses_direct = plugin._fetch_youtube_statuses_direct = cancelled

    with bind_long_task_runtime(context, InstanceIdentity("radar", 1, 1)):
        with pytest.raises(TaskCancelled):
            plugin._fetch_statuses(ROOMS, "https://example.test/batch", 9, False)
    assert plugin._written == []
    assert not _lane_threads()


def test_live_radar_failure_of_one_platform_keeps_the_others(monkeypatch):
    plugin = _radar(monkeypatch)

    def broken(*_args):
        raise OSError("down")

    plugin._fetch_aggregator_platform = lambda _session, rooms, *_args: _answers(rooms)
    plugin._fetch_douyin_statuses_direct = broken
    for name in ("twitch", "bilibili", "youtube"):
        setattr(plugin, f"_fetch_{name}_statuses_direct", lambda _session, rooms, *_args: _answers(rooms))

    results = plugin._fetch_statuses(ROOMS, "https://example.test/batch", 9, False)

    assert [r["platform"] for r in results if not r["ok"]] == ["douyin", "douyin"]
    assert plugin._written[0]["douyin"]["last_error"] == "OSError"
