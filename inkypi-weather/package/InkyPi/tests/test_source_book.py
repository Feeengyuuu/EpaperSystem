import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.render_provenance import SourceProvenance  # noqa: E402
from plugins.base_plugin.source_book import (  # noqa: E402
    DISABLED, FRESH_CACHE, LIVE, STALE_CACHE, UNAVAILABLE, Source, SourceBook, combined_provenance,
)
from plugins.base_plugin import source_book  # noqa: E402
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded  # noqa: E402
from utils import cache_manager  # noqa: E402
from utils.cache_manager import CacheBudget  # noqa: E402
from utils.flat_icons import ICONS, draw_icon  # noqa: E402
from utils.page_canvas import PageCanvas  # noqa: E402

NOW = datetime(2026, 10, 21, 20, 0, tzinfo=timezone.utc)


def _context(seconds=30):
    return TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + seconds)


def _book(tmp_path):
    return SourceBook(tmp_path / "sources", CacheBudget(86400, 8, 1024 * 1024), schema=1)


def _source(fetch, **kwargs):
    return Source("feed", {"key": "value"}, fetch, fresh_seconds=600, usable_seconds=3600, **kwargs)


def test_live_fetch_is_cached_then_served_fresh(tmp_path):
    book = _book(tmp_path)
    calls = []

    def fetch(_context):
        calls.append(1)
        return {"value": 1}

    first = book.load(_source(fetch), NOW, allow_network=True, context=_context())
    second = book.load(_source(fetch), NOW + timedelta(minutes=5), allow_network=True, context=_context())

    assert (first["state"], second["state"]) == (LIVE, FRESH_CACHE)
    assert second["data"] == {"value": 1}
    assert len(calls) == 1


@pytest.mark.parametrize("has_cache", [False, True])
def test_storage_error_keeps_valid_measurement_without_renewing_disk_cache(tmp_path, monkeypatch, caplog, has_cache):
    book = _book(tmp_path)
    if has_cache:
        book.load(_source(lambda ctx: {"value": 1}), NOW, allow_network=True, context=_context())

    def no_space(*_args, **_kwargs):
        raise OSError("private path should stay out of logs")

    monkeypatch.setattr(cache_manager.CacheNamespace, "put_bytes", no_space)
    moment = NOW + timedelta(minutes=15)
    source = _source(lambda ctx: {"value": 2})
    reading = book.load(source, moment, allow_network=True, context=_context())
    assert (reading["state"], reading["data"]) == (LIVE, {"value": 2})
    assert reading["persisted"] is False and reading["error"] == "cache_write"
    assert reading["fetched_at"] == moment.isoformat()
    assert "feed cache write failed" in caplog.text and "private path" not in caplog.text
    after_restart = _book(tmp_path).load(source, moment, allow_network=False, context=_context())
    assert after_restart["state"] == (STALE_CACHE if has_cache else UNAVAILABLE)
    assert after_restart["data"] == ({"value": 1} if has_cache else {})
    assert after_restart["fetched_at"] == (NOW.isoformat() if has_cache else None)


def test_invalid_or_oversized_payload_still_fails_closed(tmp_path):
    book = _book(tmp_path)
    for bad in ({"value": float("nan")}, {"value": "x" * (book.max_bytes + 1)}, []):
        result = book.load(_source(lambda ctx: bad), NOW, allow_network=True, context=_context())
        assert result["state"] == UNAVAILABLE


def test_load_takes_the_file_its_caller_just_read_instead_of_reading_it_again(tmp_path, monkeypatch):
    book = _book(tmp_path)
    spec = _source(lambda _ctx: {"value": 2})
    book.load(_source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())
    kept = book.read(spec)
    monkeypatch.setattr(book, "read", lambda _spec: pytest.fail("the kept file was read again"))
    later = NOW + timedelta(minutes=5)

    fresh = book.load(spec, later, allow_network=True, context=_context(), kept=kept)
    assert (fresh["state"], fresh["data"], fresh["fetched_at"]) == (FRESH_CACHE, {"value": 1}, kept["fetched_at"])
    # A caller that found no usable file says so, and the source is fetched or reported missing.
    assert book.load(spec, later, allow_network=False, context=_context(), kept=None)["state"] == UNAVAILABLE
    assert book.load(spec, later, allow_network=True, context=_context(), kept=None)["state"] == LIVE
    forced = book.load(spec, later, allow_network=True, context=_context(), force=True, kept=kept)
    assert (forced["state"], forced["data"]) == (LIVE, {"value": 2})


def test_provider_failure_falls_back_to_usable_cache_then_unavailable(tmp_path):
    book = _book(tmp_path)
    book.load(_source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())

    def broken(_context):
        raise RuntimeError("provider down")

    stale = book.load(_source(broken), NOW + timedelta(minutes=20), allow_network=True, context=_context())
    expired = book.load(_source(broken), NOW + timedelta(hours=2), allow_network=True, context=_context())

    assert (stale["state"], stale["error"], stale["data"]) == (STALE_CACHE, "RuntimeError", {"value": 1})
    assert (expired["state"], expired["data"]) == (UNAVAILABLE, {})


def test_source_failure_reports_http_status_without_the_request(tmp_path, caplog):
    from utils.http_client import HttpStatusError

    def retired(_context):
        raise HttpStatusError("GET", "https://example.org/private-path?key=private-value", 410)

    result = _book(tmp_path).load(_source(retired), NOW, allow_network=True, context=_context())
    assert (result["state"], result["error"]) == (UNAVAILABLE, "HttpStatusError")
    assert "HTTP 410" in caplog.text
    assert "private" not in caplog.text and "example.org" not in caplog.text


def test_cache_only_reads_never_fetch(tmp_path):
    book = _book(tmp_path)
    book.load(_source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())

    def forbidden(_context):
        pytest.fail("cache-only load fetched")

    result = book.load(_source(forbidden), NOW + timedelta(minutes=30), allow_network=False, context=_context())

    assert (result["state"], result["data"]) == (STALE_CACHE, {"value": 1})


def test_a_release_that_raises_the_schema_still_shows_the_last_readings_until_it_fetches_again(tmp_path):
    """A page first drawn after an update, before its next refresh, has only the readings the
    previous release kept: it shows them instead of going blank, and fetches anew at its refresh."""
    directory, budget = tmp_path / "sources", CacheBudget(86400, 8, 1024 * 1024)
    SourceBook(directory, budget, schema=1).load(
        _source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())
    later = NOW + timedelta(minutes=5)

    strict = SourceBook(directory, budget, schema=2)
    assert strict.load(_source(lambda _ctx: {}), later, allow_network=False, context=_context())["state"] == UNAVAILABLE

    book = SourceBook(directory, budget, schema=2, also_reads=(1,))
    shown = book.load(_source(lambda _ctx: pytest.fail("cache-only load fetched")), later, allow_network=False,
                      context=_context())
    assert (shown["state"], shown["data"]) == (STALE_CACHE, {"value": 1})
    # Still inside its fresh time, but written by the previous release: the refresh fetches it anew.
    fetched = book.load(_source(lambda _ctx: {"value": 2}), later, allow_network=True, context=_context())
    assert (fetched["state"], fetched["data"]) == (LIVE, {"value": 2})
    again = book.load(_source(lambda _ctx: pytest.fail("a fresh reading was fetched again")), later,
                      allow_network=True, context=_context())
    assert (again["state"], again["data"]) == (FRESH_CACHE, {"value": 2})


def _slow_and_daily(tmp_path, monkeypatch):
    """A book of four files under a cache manager whose clock runs ten years ahead of this disk's:
    whatever access time a read leaves on a file is older than the manager's own record of it, so
    a read leaves no trace on disk, as on the device's card, which is mounted noatime."""
    clock = {"now": NOW + timedelta(days=3650)}
    manager = cache_manager.CacheManager(tmp_path / "cache", clock=lambda: clock["now"].timestamp())
    monkeypatch.setattr(cache_manager, "_GLOBAL_MANAGER", manager)
    book = SourceBook(tmp_path / "cache" / "page" / "sources", CacheBudget(30 * 86400, 4, 1024 * 1024), schema=1)
    slow = Source("macro", {"feed": "macro"}, lambda _ctx: {"value": 1}, fresh_seconds=3 * 86400,
                  usable_seconds=30 * 86400)

    def daily(index):
        return Source("day", {"date": index}, lambda _ctx: {"value": index}, fresh_seconds=3600,
                      usable_seconds=30 * 86400)

    return clock, book, slow, daily


def test_a_reading_still_read_outlives_the_ones_nobody_asks_for_any_more(tmp_path, monkeypatch):
    # 2026-12-01, Money Radar: CPI and unemployment are fetched every three days and read at every
    # refresh, while a new day-keyed file arrives each day. The cache removes its least recently
    # used file to make room; with reads leaving no trace that was the slow reading, and the redraw
    # for the panel four minutes after a good refresh had lost both tiles.
    clock, book, slow, daily = _slow_and_daily(tmp_path, monkeypatch)
    book.load(slow, clock["now"], allow_network=True, context=_context())

    for index in range(8):
        clock["now"] += timedelta(hours=6)
        kept = book.load(slow, clock["now"], allow_network=False, context=_context())
        assert (index, kept["state"], kept["data"]) == (index, FRESH_CACHE, {"value": 1})
        book.load(daily(index), clock["now"], allow_network=True, context=_context())

    # Room was made by the files no refresh reads any more, oldest first.
    assert book.read(daily(0)) is None and book.read(daily(4)) is None
    assert book.read(daily(7))["data"] == {"value": 7}
    assert len(list(book.directory.glob("*.json"))) == 4


def test_a_reading_is_returned_even_when_its_use_cannot_be_recorded(tmp_path, monkeypatch):
    book = _book(tmp_path)
    book.load(_source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())

    def refused(*_args, **_kwargs):
        raise cache_manager.CacheError("managed directory is unavailable")

    monkeypatch.setattr(source_book, "cache_namespace_for_directory", refused)

    assert book.read(_source(None))["data"] == {"value": 1}


def test_unconfigured_source_is_disabled_and_ignored_by_provenance(tmp_path):
    result = _book(tmp_path).load(_source(None), NOW, allow_network=True, context=_context())

    assert result["state"] == DISABLED
    assert combined_provenance([result, {"state": LIVE}]) is SourceProvenance.LIVE


def test_slow_source_fails_alone_on_its_child_deadline(tmp_path):
    book = _book(tmp_path)

    def slow(child):
        assert child.deadline_monotonic < time.monotonic() + 5
        raise TaskDeadlineExceeded("child deadline")

    result = book.load(_source(slow, timeout_seconds=2), NOW, allow_network=True, context=_context())

    assert (result["state"], result["error"]) == (UNAVAILABLE, "source_deadline")


@pytest.mark.parametrize("fault, expected_calls", [
    ("dns", 2), ("dns_expired", 1), ("slow", 1), ("rate_limit", 1), ("tls_then_dns", 2), ("proxy_then_dns", 2),
])
def test_child_deadline_only_gets_early_retry_after_connection_failure(tmp_path, monkeypatch, fault, expected_calls):
    from io import BytesIO
    from socket import gaierror

    from requests.adapters import HTTPAdapter
    from urllib3.connectionpool import HTTPConnectionPool
    from urllib3.exceptions import NameResolutionError, ProxyError, SSLError
    from urllib3.response import HTTPResponse
    from utils import http_client

    clock, calls = [0.0], []

    def exchange(_pool, connection, method, url, **kwargs):
        calls.append(method)
        if fault == "tls_then_dns" and len(calls) == 1:
            raise SSLError("certificate failure")
        if fault == "proxy_then_dns" and len(calls) == 1:
            raise ProxyError("proxy failure", OSError())
        if (fault.startswith("dns") and len(calls) == 1) or fault.endswith("_then_dns"):
            clock[0] = 9 if fault == "dns_expired" else 5
            raise NameResolutionError("example.test", connection, gaierror("temporary failure"))
        if fault == "rate_limit":
            return HTTPResponse(body=BytesIO(b""), status=429, headers={"Retry-After": "60"}, preload_content=False)
        clock[0] = 10
        return HTTPResponse(body=BytesIO(b"{}"), status=200, preload_content=False)

    monkeypatch.setattr(HTTPConnectionPool, "_make_request", exchange)
    parent = TaskContext.never_cancelled(deadline_monotonic=30, clock=lambda: clock[0])
    book = _book(tmp_path)
    with http_client.TimeoutSession() as session:
        session.trust_env = False
        session.mount("https://", HTTPAdapter(max_retries=http_client._retry_policy()))
        session._inkypi_adapter_retries = True
        client = http_client.HttpClient(session=session)

        def fetch(child):
            return client.request_json("GET", "https://example.test/feed", context=child).data

        result = book.load(_source(fetch, timeout_seconds=8), NOW, allow_network=True, context=parent)
    assert result["error"] == ("HttpClientError" if fault.endswith("_then_dns") else "source_deadline")
    assert book.transient_network_failure is fault.startswith("dns")
    assert calls == ["GET"] * expected_calls
    assert parent.remaining_seconds() >= 20


@pytest.mark.parametrize("method, fault, eligible", [
    ("GET", "ConnectionError", True), ("HEAD", "ReadTimeout", True),
    ("POST", "ConnectionError", False), ("GET", "SSLError", False), ("GET", "ProxyError", False),
])
def test_only_transient_read_failures_allow_early_retry(tmp_path, method, fault, eligible):
    from requests import exceptions
    from utils.http_client import HttpClient, HttpStatusError

    calls = []

    class BrokenSession:
        def request(self, verb, *_args, **_kwargs):
            calls.append(verb)
            raise getattr(exceptions, fault)("provider details")

    def fetch(child):
        return HttpClient(session=BrokenSession()).request_json(method, "https://example.test", context=child).data

    book = _book(tmp_path)
    book.load(_source(fetch), NOW, allow_network=True, context=_context())
    assert calls == [method]
    assert book.transient_network_failure is eligible

    def throttled(child):
        raise HttpStatusError("GET", "https://example.test", 429)

    book.load(_source(throttled), NOW, allow_network=True, context=_context())
    book.load(_source(fetch), NOW, allow_network=True, context=_context())
    assert not book.transient_network_failure


def test_parent_cancellation_still_propagates(tmp_path):
    book = _book(tmp_path)
    context = _context()

    def cancelled(_child):
        context.cancel_event.set()
        raise TaskCancelled("cancelled")

    with pytest.raises(TaskCancelled):
        book.load(_source(cancelled), NOW, allow_network=True, context=context)


@pytest.mark.parametrize("fault, expected", [
    ("fresh_budget", 2), ("little_budget", 1), ("status", 1), ("tls", 1), ("proxy", 1), ("cancel", 1),
])
def test_opt_in_read_retry_respects_deadline_and_transport_evidence(tmp_path, fault, expected):
    import requests
    from utils.http_client import HttpClient, HttpStatusError

    clock, deadlines = [0.0], []
    parent = TaskContext.never_cancelled(deadline_monotonic=45, clock=lambda: clock[0])

    class Offline:
        def request(self, method, url, **kwargs):
            clock[0] += 6.5 if fault == "little_budget" else 1.0
            if fault == "status":
                raise HttpStatusError(method, url, 429)
            if fault == "cancel":
                parent.cancel_event.set()
            if fault == "tls":
                raise requests.exceptions.SSLError()
            if fault == "proxy":
                raise requests.exceptions.ProxyError()
            raise requests.ReadTimeout()

    def fetch(child):
        deadlines.append(child.deadline_monotonic)
        return HttpClient(session=Offline()).request_json("GET", "https://example.test", context=child).data

    book = _book(tmp_path)
    spec = _source(fetch, timeout_seconds=10, retry_read_once=True)
    if fault == "cancel":
        with pytest.raises(TaskCancelled):
            book.load(spec, NOW, allow_network=True, context=parent)
    else:
        result = book.load(spec, NOW, allow_network=True, context=parent)
        assert result["state"] == UNAVAILABLE
        assert book.transient_network_failure is (fault in {"fresh_budget", "little_budget"})
    assert deadlines == [10] * expected


def test_source_budget_reserves_page_time_and_reports_group_age_without_identity(tmp_path, caplog):
    clock = [0.0]
    parent = TaskContext.never_cancelled(deadline_monotonic=10, clock=lambda: clock[0])
    book = SourceBook(tmp_path, CacheBudget(86400, 8, 1024 * 1024), schema=1, reserve_seconds=4)
    book.load(_source(lambda _: {"valid": True}), NOW, allow_network=True, context=parent)

    def slow(child):
        clock[0] = child.deadline_monotonic
        child.raise_if_cancelled()

    later = NOW + timedelta(minutes=20)
    result = book.load(_source(slow), later, allow_network=True, context=parent)
    assert result["state"] == STALE_CACHE and result["error"] == "source_deadline"
    assert parent.remaining_seconds() == 4
    skipped = book.load(_source(lambda _: pytest.fail("used the page reserve")), later,
                        allow_network=True, context=parent)
    assert skipped["error"] == "deadline_budget"
    caplog.set_level("INFO")
    book.log_summary("example", parent)
    assert "feed" in caplog.text and "oldest_s=1200" in caplog.text and "elapsed_ms=6000" in caplog.text
    assert "value" not in caplog.text


def test_sources_are_skipped_when_too_little_time_remains(tmp_path):
    result = _book(tmp_path).load(
        _source(lambda _ctx: pytest.fail("fetched without budget"), min_remaining_seconds=20),
        NOW, allow_network=True, context=_context(5),
    )

    assert (result["state"], result["error"]) == (UNAVAILABLE, "deadline_budget")


def test_invalid_or_foreign_cache_files_are_ignored(tmp_path):
    book = _book(tmp_path)
    spec = _source(lambda _ctx: {"value": 1}, validate=lambda data: data.get("value") == 1)
    book.load(spec, NOW, allow_network=True, context=_context())
    path = next((tmp_path / "sources").glob("feed-*.json"))
    payload = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**payload, "data": {"value": 2}}), encoding="utf-8")

    assert book.read(spec) is None


@pytest.mark.parametrize("schema", [[], {}])
@pytest.mark.parametrize("also_reads", [(), (1,)])
def test_a_malformed_schema_is_ignored_and_replaced_on_refresh(tmp_path, schema, also_reads):
    book = SourceBook(tmp_path / "sources", CacheBudget(86400, 8, 1024 * 1024), schema=2, also_reads=also_reads)
    spec = _source(lambda _ctx: {"value": 2})
    book.write(spec, {"schema": schema, "identity": spec.identity, "fetched_at": NOW.isoformat(),
                      "data": {"value": 1}})

    assert book.load(spec, NOW, allow_network=False, context=_context())["state"] == UNAVAILABLE
    assert book.load(spec, NOW, allow_network=True, context=_context())["state"] == LIVE
    recovered = book.load(spec, NOW, allow_network=False, context=_context())
    assert (recovered["state"], recovered["data"]) == (FRESH_CACHE, {"value": 2})


def test_combined_provenance_marks_any_degraded_source():
    assert combined_provenance([{"state": FRESH_CACHE}, {"state": FRESH_CACHE}]) is SourceProvenance.FRESH_CACHE
    assert combined_provenance([{"state": LIVE}, {"state": STALE_CACHE}]) is SourceProvenance.STALE_CACHE
    assert combined_provenance([{"state": LIVE}, {"state": UNAVAILABLE}]) is SourceProvenance.STALE_CACHE
    assert combined_provenance([{"state": UNAVAILABLE}]) is SourceProvenance.LOCAL_FALLBACK
    assert combined_provenance([{"state": DISABLED}]) is SourceProvenance.LOCAL_FALLBACK


def test_every_flat_icon_stays_inside_its_square():
    from PIL import Image, ImageDraw

    for kind in ICONS:
        canvas = Image.new("RGB", (60, 60), "white")
        draw_icon(ImageDraw.Draw(canvas), kind, (10, 10), 40, (0, 0, 0))
        box = canvas.convert("L").point(lambda value: 255 if value < 128 else 0).getbbox()
        assert box is not None, kind
        assert box[0] >= 8 and box[1] >= 8 and box[2] <= 52 and box[3] <= 52, (kind, box)


def test_page_canvas_wraps_words_and_characters_with_an_ellipsis():
    canvas = PageCanvas({"paper": (255, 255, 255), "ink": (0, 0, 0)})
    latin = canvas.wrap("Joints, Camera, Action! Co-Generating 3D Motion and Video for Arbitrary Scenes", 13, 160, 2)
    chinese = canvas.wrap("湾区暂无生效预警覆盖十个县天气局实时数据", 13, 80, 2)

    assert len(latin) == 2 and latin[-1].endswith("…")
    assert latin[0].startswith("Joints, Camera") and not latin[0].endswith(" ")
    assert all(canvas.width(line, 13) <= 160 for line in latin)
    assert len(chinese) == 2 and chinese[-1].endswith("…")
    assert canvas.wrap("short", 13, 160, 2) == ["short"]


def _failing(calls, error=RuntimeError):
    def fetch(_context):
        calls.append(1)
        raise error("provider down")
    return fetch


def _twice_daily(fetch, **kwargs):
    return Source("flu", {"region": "ca"}, fetch, fresh_seconds=12 * 3600, usable_seconds=14 * 86400, **kwargs)


def test_a_source_that_keeps_failing_is_asked_less_often_and_logged_once(tmp_path, caplog):
    """2026-12-19: Bay Alerts asked an unreachable flu server every half hour, 91 times in two days,
    each time waiting for its connection and logging the same two warnings."""
    caplog.set_level("INFO")
    _book(tmp_path).load(_twice_daily(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())
    calls, start = [], NOW + timedelta(hours=12)
    asked = []
    for step in range(96):  # two days of refreshes, each from a new process
        result = _book(tmp_path).load(_twice_daily(_failing(calls)), start + timedelta(minutes=30 * step),
                                      allow_network=True, context=_context())
        assert (result["state"], result["data"], "failure" in result) == (STALE_CACHE, {"value": 1}, False)
        assert result["fetched_at"] == NOW.isoformat()
        assert result["error"] == ("RuntimeError" if len(calls) > len(asked) else "backoff")
        if len(calls) > len(asked):
            asked.append(step / 2)
    # At once, then after 30 min, an hour, and never more than a quarter of its twelve hours apart.
    assert asked[:6] == [0, 0.5, 1, 2, 5, 8] and len(calls) < 20
    assert [record.levelname for record in caplog.records if "flu refresh failed" in record.message] == ["WARNING"]

    back = _book(tmp_path).load(_twice_daily(lambda _ctx: {"value": 2}), start + timedelta(days=3),
                                allow_network=True, context=_context())
    assert (back["state"], back["data"]) == (LIVE, {"value": 2})
    assert f"flu recovered after {len(calls)} failed refreshes" in caplog.text
    # The next outage starts from the beginning, and is news again.
    later = start + timedelta(days=4)
    for minutes in (0, 1):
        _book(tmp_path).load(_twice_daily(_failing(calls)), later + timedelta(minutes=minutes),
                             allow_network=True, context=_context())
    assert len(calls) == len(asked) + 2
    assert sum("flu refresh failed" in record.message for record in caplog.records) == 2


def test_a_new_reason_for_failing_is_logged_even_during_an_outage(tmp_path, caplog):
    book = _book(tmp_path)
    book.load(_source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())
    for minutes, error in ((15, RuntimeError), (45, OSError), (75, RuntimeError), (105, OSError)):
        book.load(_source(_failing([], error)), NOW + timedelta(minutes=minutes), allow_network=True, context=_context())
    assert [record.args[1] for record in caplog.records if record.levelname == "WARNING"] == ["RuntimeError", "OSError"]


def test_a_source_with_a_short_fresh_time_is_never_held_back_for_a_whole_refresh(tmp_path):
    book, calls = _book(tmp_path), []
    source = Source("feed", {"key": "value"}, _failing(calls), fresh_seconds=1800, usable_seconds=86400)
    book.load(_source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())
    for step in range(1, 11):
        book.load(source, NOW + timedelta(minutes=30 * step), allow_network=True, context=_context())
    assert len(calls) == 10


def test_a_person_asking_is_never_told_to_wait(tmp_path):
    from types import SimpleNamespace
    from runtime.refresh_contracts import CommandSource
    from runtime.source_refresh_scope import source_refresh_scope

    book, calls, late = _book(tmp_path), [], NOW + timedelta(hours=13)
    book.load(_twice_daily(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())

    def ask(source=CommandSource.BACKGROUND, **options):
        with source_refresh_scope(SimpleNamespace(source=source, instance_uuid=None)):
            return book.load(_twice_daily(_failing(calls)), late, allow_network=True, context=_context(), **options)

    for expected in (1, 2, 2):
        ask()
        assert len(calls) == expected
    ask(force=True)
    ask(CommandSource.MANUAL)
    assert len(calls) == 4
    assert ask()["error"] == "backoff" and len(calls) == 4


def test_only_a_kept_reading_of_this_release_lets_a_source_rest(tmp_path):
    calls = []
    for _ in range(4):  # nothing to show: every refresh tries
        result = _book(tmp_path).load(_twice_daily(_failing(calls)), NOW, allow_network=True, context=_context())
        assert (result["state"], result["error"]) == (UNAVAILABLE, "RuntimeError")
    assert len(calls) == 4 and not list(tmp_path.rglob("flu-*.json"))

    _book(tmp_path).load(_twice_daily(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())
    later = NOW + timedelta(hours=13)
    for _ in range(3):
        _book(tmp_path).load(_twice_daily(_failing(calls)), later, allow_network=True, context=_context())
    assert len(calls) == 6
    updated = SourceBook(tmp_path / "sources", CacheBudget(86400, 8, 1024 * 1024), schema=2, also_reads=(1,))
    assert updated.load(_twice_daily(lambda _ctx: {"value": 2}), later, allow_network=True,
                        context=_context())["state"] == LIVE


def test_a_source_whose_kept_reading_can_no_longer_be_shown_does_not_rest(tmp_path):
    """An expired reading leaves an empty place on the page: waiting then only keeps it empty longer."""
    def daily(fetch):
        return Source("flu", {}, fetch, fresh_seconds=12 * 3600, usable_seconds=86400)

    book, calls = _book(tmp_path), []
    book.load(daily(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())
    for hours in (21.5, 22.5, 23.5):  # the third failure in a row asks for an hour's rest
        book.load(daily(_failing(calls)), NOW + timedelta(hours=hours), allow_network=True, context=_context())
    assert book.load(daily(_failing(calls)), NOW + timedelta(hours=23.75), allow_network=True,
                     context=_context())["error"] == "backoff"
    gone = book.load(daily(_failing(calls)), NOW + timedelta(hours=24.25), allow_network=True, context=_context())
    assert (gone["state"], gone["error"], len(calls)) == (UNAVAILABLE, "RuntimeError", 4)
    back = book.load(daily(lambda _ctx: {"value": 2}), NOW + timedelta(hours=25), allow_network=True,
                     context=_context())
    assert (back["state"], back["data"]) == (LIVE, {"value": 2})


def test_a_failure_that_cannot_be_noted_changes_nothing_else(tmp_path, monkeypatch):
    book = _book(tmp_path)
    book.load(_source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())

    def refused(*_args, **_kwargs):
        raise OSError("read-only card")

    monkeypatch.setattr(cache_manager.CacheNamespace, "put_bytes", refused)
    result = book.load(_source(_failing([])), NOW + timedelta(minutes=15), allow_network=True, context=_context())
    assert (result["state"], result["error"], result["data"]) == (STALE_CACHE, "RuntimeError", {"value": 1})


@pytest.mark.parametrize("failure", [None, 3, {}, {"count": "2", "reasons": []}, {"count": 9, "reasons": []},
                                     {"count": 9, "reasons": [], "at": "nonsense"}, {"count": 2, "reasons": None}])
def test_a_damaged_failure_note_never_stops_a_source(tmp_path, failure):
    book, calls = _book(tmp_path), []
    spec = _twice_daily(_failing(calls))
    book.write(spec, {"schema": 1, "identity": dict(spec.identity), "fetched_at": NOW.isoformat(),
                      "data": {"value": 1}, "failure": failure})
    book.load(spec, NOW + timedelta(hours=13), allow_network=True, context=_context())
    assert len(calls) == 1


def _before_display(monkeypatch, wait, *, shown="page", refreshed="page", source=None):
    """The scope of a refresh of ``refreshed`` while the rotation shows ``shown`` in ``wait`` seconds."""
    from types import SimpleNamespace
    from runtime import source_refresh_scope as scope
    from runtime.refresh_contracts import CommandSource

    monkeypatch.setattr(scope, "_next_display", None)
    if shown is not None:
        scope.note_next_display(SimpleNamespace(instance=SimpleNamespace(instance_uuid=shown)), wait)
    return scope.source_refresh_scope(SimpleNamespace(source=source or CommandSource.BACKGROUND, instance_uuid=refreshed))


def test_a_source_about_to_expire_is_fetched_for_the_pages_coming_turn(tmp_path, monkeypatch):
    """2026-12-21, Tech Deals: a refresh at 16:22 reused feeds 1,723 s old with a fresh time of
    1,800 s, and the page went on the panel at 16:27 as a stale one."""
    book, calls = _book(tmp_path), []

    def fetch(_context):
        calls.append(1)
        return {"value": len(calls)}

    deals = Source("deals", {}, fetch, fresh_seconds=1800, usable_seconds=86400)
    slow = Source("slow", {}, fetch, fresh_seconds=86400, usable_seconds=7 * 86400)
    for source in (deals, slow):
        book.load(source, NOW, allow_network=True, context=_context())
    refresh = NOW + timedelta(seconds=1723)
    # Another page is next, nothing is, the turn is far off, or it has passed: the reading stands.
    for options in ({"shown": "other"}, {"shown": None}, {"wait": 3600}, {"wait": -900}, {"refreshed": None}):
        with _before_display(monkeypatch, **{"wait": 280, **options}):
            assert book.load(deals, refresh, allow_network=True, context=_context())["state"] == FRESH_CACHE
    with _before_display(monkeypatch, 280):
        assert book.load(deals, refresh, allow_network=False, context=_context())["state"] == FRESH_CACHE
        assert book.load(slow, refresh, allow_network=True, context=_context())["state"] == FRESH_CACHE
        assert len(calls) == 2
        assert book.load(deals, refresh, allow_network=True, context=_context())["state"] == LIVE
        # A second refresh in the same step does not ask again, however short the fresh time.
        signs = Source("signs", {}, fetch, fresh_seconds=300, usable_seconds=3600)
        for seconds, state in ((0, LIVE), (60, FRESH_CACHE), (130, LIVE)):
            moment = refresh + timedelta(seconds=seconds)
            assert book.load(signs, moment, allow_network=True, context=_context())["state"] == state
    shown = book.load(deals, refresh + timedelta(seconds=285), allow_network=False, context=_context())
    assert shown["state"] == FRESH_CACHE


def test_an_early_fetch_that_fails_leaves_the_reading_fresh(tmp_path, monkeypatch):
    from requests import exceptions
    from utils.http_client import HttpClient

    class Broken:
        def request(self, *_args, **_kwargs):
            raise exceptions.ConnectionError("provider details")

    book = _book(tmp_path)
    book.load(_source(lambda _ctx: {"value": 1}), NOW, allow_network=True, context=_context())
    fetch = lambda ctx: HttpClient(session=Broken()).request_json("GET", "https://example.test", context=ctx).data  # noqa: E731
    with _before_display(monkeypatch, 200):
        early = book.load(_source(fetch), NOW + timedelta(seconds=400), allow_network=True, context=_context())
    assert (early["state"], early["data"], early["error"]) == (FRESH_CACHE, {"value": 1}, "HttpClientError")
    assert not book.transient_network_failure


def test_a_manual_refresh_does_not_fetch_ahead(tmp_path, monkeypatch):
    from runtime.refresh_contracts import CommandSource
    from runtime.source_refresh_scope import manual_refresh, needed_seconds

    with _before_display(monkeypatch, 200, source=CommandSource.MANUAL):
        assert manual_refresh() and needed_seconds() is None
    with _before_display(monkeypatch, 200):
        assert not manual_refresh() and 280 < needed_seconds() <= 290
    assert not manual_refresh() and needed_seconds() is None
