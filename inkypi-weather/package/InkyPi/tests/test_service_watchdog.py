import threading
from types import SimpleNamespace

import pytest

from runtime import service_watchdog
from runtime.service_watchdog import (
    BEAT_INTERVAL_SECONDS,
    FAILED_BEAT_RETRY_SECONDS,
    WATCHDOG_TIMEOUT_SECONDS,
    ServiceWatchdog,
)

ARM = f"WATCHDOG=1\nWATCHDOG_USEC={int(WATCHDOG_TIMEOUT_SECONDS) * 1_000_000}".encode()


def _watchdog(error=None):
    sent, clock, failure = [], [0.0], [error]

    def send(payload):
        if failure[0] is not None:
            raise failure[0]
        sent.append(payload)

    return ServiceWatchdog("/run/systemd/notify", send=send, clock=lambda: clock[0]), sent, clock, failure


def test_first_beat_arms_and_later_beats_are_spaced():
    watchdog, sent, clock, _failure = _watchdog()
    watchdog.beat()
    clock[0] = BEAT_INTERVAL_SECONDS - 1
    watchdog.beat()
    clock[0] = BEAT_INTERVAL_SECONDS
    watchdog.beat()
    assert sent == [ARM, b"WATCHDOG=1"]
    assert WATCHDOG_TIMEOUT_SECONDS >= 10 * BEAT_INTERVAL_SECONDS

    watchdog.disarm()
    clock[0] = 10_000
    watchdog.beat()
    assert sent[2:] == [b"WATCHDOG_USEC=0"]


def test_a_lost_beat_is_repeated_soon_without_a_warning_at_every_poll(caplog):
    watchdog, sent, clock, failure = _watchdog()
    watchdog.beat()
    failure[0] = TimeoutError()
    clock[0] = BEAT_INTERVAL_SECONDS
    for _poll in range(4):
        watchdog.beat()
        clock[0] += 0.25
    assert sum("not sent" in record.getMessage() for record in caplog.records) == 1
    failure[0] = None
    clock[0] = BEAT_INTERVAL_SECONDS + FAILED_BEAT_RETRY_SECONDS
    watchdog.beat()
    assert sent == [ARM, b"WATCHDOG=1"]


def test_nothing_is_armed_or_sent_without_a_usable_socket():
    watchdog, sent, clock, _failure = _watchdog(ConnectionRefusedError())
    watchdog.beat()
    clock[0] = 1000
    watchdog.beat()
    watchdog.disarm()
    assert sent == [] and not watchdog.armed

    absent = ServiceWatchdog.from_environment({})
    absent.beat()
    absent.disarm()
    assert not absent.armed


def test_socket_is_taken_out_of_the_environment(monkeypatch):
    monkeypatch.setattr(service_watchdog.socket, "AF_UNIX", 1, raising=False)
    environ = {"NOTIFY_SOCKET": "@notify", "OTHER": "kept"}
    assert ServiceWatchdog.from_environment(environ)._address == "@notify"
    assert environ == {"OTHER": "kept"}
    assert ServiceWatchdog.from_environment({"NOTIFY_SOCKET": "vsock:2:1"})._address is None


@pytest.fixture
def monitored(monkeypatch):
    import inkypi

    watchdog, sent, clock, _failure = _watchdog()
    monkeypatch.setattr(inkypi, "RESTART_REQUEST_POLL_SECONDS", 0.001)
    monkeypatch.setattr(ServiceWatchdog, "from_environment", classmethod(lambda _cls: watchdog))
    return inkypi, sent, clock


def test_monitor_beats_until_an_ordinary_stop_and_then_disarms(monitored, monkeypatch, caplog):
    inkypi, sent, clock = monitored
    beaten = threading.Event()

    def broken_check(_guard, _task):
        clock[0] += BEAT_INTERVAL_SECONDS
        if len(sent) >= 4:
            beaten.set()
        raise RuntimeError("check is broken")

    monkeypatch.setattr("runtime.worker_liveness.stage_unavailable_worker", broken_check)
    stop = threading.Event()
    thread = threading.Thread(
        target=inkypi._monitor_restart_request, args=(SimpleNamespace(restart_request=None), stop),
    )
    thread.start()
    assert beaten.wait(5.0)
    stop.set()
    thread.join(5.0)

    assert not thread.is_alive()
    assert sent[0] == ARM and sent[-1] == b"WATCHDOG_USEC=0"
    assert set(sent[1:-1]) == {b"WATCHDOG=1"}
    assert sum("check failed" in record.getMessage() for record in caplog.records) == 1


def test_monitor_leaves_the_watchdog_armed_behind_a_requested_restart(monitored, monkeypatch):
    inkypi, sent, _clock = monitored
    interrupted = threading.Event()
    monkeypatch.setattr(inkypi, "_interrupt_waitress_for_restart", interrupted.set)

    inkypi._monitor_restart_request(
        SimpleNamespace(restart_request={"reason": "memory_pressure"}), threading.Event(),
    )

    assert interrupted.is_set()
    assert sent == [ARM]
