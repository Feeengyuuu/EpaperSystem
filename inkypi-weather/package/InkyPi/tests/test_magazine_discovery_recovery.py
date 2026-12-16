"""A slow optional metadata request must not discard a verified catalogue page."""

import threading
from types import SimpleNamespace

import pytest
import requests

from plugins.magazine_covers.historical_catalog import (
    GallicaProvider,
    InternetArchiveProvider,
    MagazineHistoricalCatalog,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
from utils.http_client import HttpClientError, HttpStatusError


class DiscoveryClient:
    def __init__(self, failure):
        self.failure = failure
        self.calls = []

    def request_json(self, method, url, **kwargs):
        if "/metadata/" in url:
            self.calls.append("metadata")
            return self.failure(kwargs["context"])
        self.calls.append("query")
        data = {"response": {"numFound": 3, "docs": [
            {"identifier": "valid-one", "title": "Magazine One, March"},
            {"identifier": "valid-two", "title": "Magazine Two, March"},
            {"identifier": "restricted", "title": "Restricted", "access-restricted-item": True},
        ]}}
        return SimpleNamespace(status=200, data=data, url=url, headers={})


def context_with_clock(now):
    return TaskContext(threading.Event(), 50.0, lambda: now[0])


@pytest.mark.parametrize("failure", ["child", "transport", "body"])
def test_optional_lookup_failure_keeps_valid_search_results_and_counts_once_per_round(tmp_path, failure):
    now = [0.0]

    def fail(context):
        if failure == "child":
            now[0] = context.deadline_monotonic
            context.raise_if_cancelled()
        if failure == "body":
            raise requests.ConnectionError("interrupted")
        raise HttpClientError("reader stalled") from requests.ReadTimeout("header")

    client = DiscoveryClient(fail)
    provider = InternetArchiveProvider(http_client=client)
    catalog = MagazineHistoricalCatalog(tmp_path / "catalog.json", providers=[provider])
    for _ in range(2):
        client.calls.clear()
        result = catalog.refresh(
            categories=["art_design", "sports"], context=context_with_clock(now),
        )
        assert client.calls == ["query", "metadata", "query"]
        assert result.request_count == 3
        assert not result.deadline_exhausted
        assert tuple(result.errors) == ("internet_archive:art_design:metadata",)
        assert {c.source_record_id for c in result.candidates} == {"valid-one", "valid-two"}
        assert result.candidates == catalog.load()


@pytest.mark.parametrize("cancel", [True, False])
def test_metadata_transport_cannot_swallow_parent_cancel_or_deadline(cancel):
    now = [0.0]
    parent = context_with_clock(now)

    def fail(_context):
        if cancel:
            parent.cancel_event.set()
        else:
            now[0] = parent.deadline_monotonic
        raise HttpClientError("request ended")

    client = DiscoveryClient(fail)
    provider = InternetArchiveProvider(http_client=client)
    with pytest.raises(TaskCancelled if cancel else TaskDeadlineExceeded):
        provider.discover("sports", context=parent)
    assert client.calls == ["query", "metadata"]


def test_metadata_failure_does_not_restore_an_issue_already_marked_restricted():
    calls = []

    def metadata(_context):
        calls.append(1)
        if len(calls) == 1:
            return SimpleNamespace(
                status=200, headers={}, url="https://archive.org/metadata/valid-one",
                data={"metadata": {"identifier": "valid-one", "is_dark": True}, "files": []},
            )
        raise requests.ReadTimeout("second")

    page = InternetArchiveProvider(http_client=DiscoveryClient(metadata)).discover("sports")
    assert page.request_count == 3
    assert [item.source_record_id for item in page.candidates] == ["valid-two"]


@pytest.mark.parametrize("signal", ["rate", "deadline"])
def test_interrupted_discovery_counts_lookups_even_without_a_completed_page(tmp_path, signal):
    now = [0.0]
    context = context_with_clock(now)

    def interrupt(_context):
        if client.calls.count("metadata") == 1:
            return SimpleNamespace(
                status=200, headers={}, url="https://archive.org/metadata/valid-one", data={},
            )
        if signal == "rate":
            raise HttpStatusError("GET", "https://archive.org/metadata/valid-two", 429)
        now[0] = context.deadline_monotonic
        context.raise_if_cancelled()

    client = DiscoveryClient(interrupt)
    provider = InternetArchiveProvider(http_client=client)
    catalog = MagazineHistoricalCatalog(tmp_path / "catalog.json", providers=[provider])
    result = catalog.refresh(categories=["sports", "art_design"], context=context)
    assert client.calls == ["query", "metadata", "metadata"]
    assert result.request_count == 3
    assert result.deadline_exhausted == (signal == "deadline")
    assert not result.candidates
    assert "internet_archive:sports" in result.errors


@pytest.mark.parametrize("forbidden", [False, True])
def test_paused_metadata_keeps_earlier_rejections_out_of_later_categories(forbidden):
    def refuse(_context):
        if forbidden:
            raise HttpStatusError("GET", "https://archive.org/metadata/valid-one", 403)
        if client.calls.count("metadata") == 1:
            return SimpleNamespace(
                status=200, headers={}, url="https://archive.org/metadata/valid-one",
                data={"metadata": {"identifier": "valid-one", "is_dark": True}, "files": []},
            )
        raise requests.ConnectionError("disconnected")

    client = DiscoveryClient(refuse)
    provider = InternetArchiveProvider(http_client=client)
    for category in ("sports", "news_politics"):
        page = provider.discover(category)
        assert [item.source_record_id for item in page.candidates] == ["valid-two"]
    assert client.calls.count("metadata") == (1 if forbidden else 2)
    provider.begin_refresh()
    client.failure = lambda _context: SimpleNamespace(
        status=200, headers={}, url="https://archive.org/metadata/valid-one", data={},
    )
    assert len(provider.discover("sports").candidates) == 2


def test_connection_loss_preserves_another_provider_and_old_issues(tmp_path):
    class Unavailable:
        def request_text(self, *args, **kwargs):
            raise HttpClientError("unavailable") from requests.Timeout()

    class Available:
        def request_json(self, method, url, **kwargs):
            return SimpleNamespace(
                status=200, headers={}, url=url, data={"response": {"numFound": 1, "docs": [
                    {"identifier": "issue-one", "title": "Magazine One, March"},
                ]}},
            )

    archive = InternetArchiveProvider(http_client=Available(), metadata_enrichment_limit=0)
    catalog = MagazineHistoricalCatalog(
        tmp_path / "catalog.json", providers=[archive, GallicaProvider(http_client=Unavailable())],
    )
    archive_only = catalog.refresh(categories=["sports"])
    assert [c.source_record_id for c in archive_only.candidates] == ["issue-one"]
    limited = MagazineHistoricalCatalog(tmp_path / "catalog.json", providers=[GallicaProvider(http_client=Unavailable())])
    failed = limited.refresh(categories=["sports", "art_design"])
    assert failed.candidates == archive_only.candidates
    assert failed.request_count == 1
    assert list(failed.errors) == ["gallica:sports"]


@pytest.mark.parametrize("failure", ["refused", "returned", "transport", "body", "invalid"])
@pytest.mark.parametrize("provider_type", [GallicaProvider, InternetArchiveProvider])
def test_access_or_transport_failure_pauses_only_that_provider_for_this_round(
    tmp_path, failure, provider_type,
):
    calls = []

    class Client:
        def request_json(self, method, url, **kwargs):
            calls.append(url)
            if failure == "refused":
                raise HttpStatusError(method, url, 403)
            if failure == "returned":
                return SimpleNamespace(status=401, headers={}, url=url)
            if failure == "transport":
                raise HttpClientError("transport failed") from requests.ConnectionError()
            if failure == "body":
                raise requests.ReadTimeout("body")
            return SimpleNamespace(status=200, data="invalid", headers={}, url=url)

        request_text = request_json

    provider = provider_type(http_client=Client())
    catalog = MagazineHistoricalCatalog(tmp_path / "catalog.json", providers=[provider])
    for _ in range(2):
        calls.clear()
        result = catalog.refresh(categories=["art_design", "sports", "science_nature"])
        expected = 3 if failure == "invalid" else 1
        assert len(calls) == result.request_count == expected
        assert len(result.errors) == expected
        assert not result.deadline_exhausted
