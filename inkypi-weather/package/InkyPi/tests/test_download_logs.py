from pathlib import Path
import sys

from flask import Flask
import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import blueprints.settings as settings


class Record:
    def __init__(self, message):
        self.data = {"_HOSTNAME": "frame", "SYSLOG_IDENTIFIER": "inkypi", "_PID": "7", "MESSAGE": message}

    def get_realtime_usec(self):
        return 1_800_000_000_000_000


class Journal:
    """Stands in for cysystemd's reader, which is its own iterator."""

    def __init__(self, records=(), open_error=None):
        self.records = iter(records)
        self.open_error = open_error
        self.since = None

    def open(self, _mode):
        if self.open_error:
            raise self.open_error

    def add_filter(self, _rule):
        pass

    def seek_realtime_usec(self, usec):
        self.since = usec

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.records)


@pytest.fixture
def download(monkeypatch, tmp_path):
    app = Flask(__name__)
    app.register_blueprint(settings.settings_bp)
    monkeypatch.setattr(settings, "JOURNAL_AVAILABLE", True)
    monkeypatch.setattr(settings, "Rule", lambda *_args: None)
    monkeypatch.setattr(settings, "JOURNAL_ROOTS", (tmp_path,))

    def run(journal, query=""):
        monkeypatch.setattr(settings, "JournalReader", lambda: journal)
        return app.test_client().get("/download-logs" + query)

    return run


def test_log_is_streamed_as_an_attachment_in_bounded_chunks(download):
    pulled = []

    def records():
        for index in range(5000):
            pulled.append(index)
            yield Record(f"line {index} " + "x" * 100)

    response = download(Journal(records()))

    assert response.status_code == 200
    assert "attachment; filename=inkypi_" in response.headers["Content-Disposition"]
    assert "Content-Length" not in response.headers
    chunks = list(response.iter_encoded())
    assert len(chunks) > 10
    assert max(map(len, chunks)) < settings.LOG_CHUNK_CHARS + 1024
    lines = b"".join(chunks).decode().splitlines()
    assert len(lines) == len(pulled) == 5000
    assert "frame inkypi[7]: line 0 " in lines[0]


@pytest.mark.parametrize(("query", "hours"), [
    ("", 2), ("?hours=24", 24), ("?hours=100000", 48), ("?hours=0", 1), ("?hours=-5", 1), ("?hours=x", 2),
])
def test_hours_are_bounded(download, query, hours):
    journal = Journal([Record("only")])
    before = settings.datetime.now().timestamp()

    download(journal, query)

    assert journal.since / 1_000_000 == pytest.approx(before - hours * 3600, abs=30)


def test_unreadable_journal_is_explained(download, monkeypatch, tmp_path):
    (tmp_path / "machine").mkdir()
    (tmp_path / "machine" / "system.journal").write_bytes(b"")
    monkeypatch.setattr(settings.os, "access", lambda *_args: False)

    response = download(Journal())

    assert response.status_code == 503
    assert "not allowed to read the system journal" in response.text
    assert "journalctl -u inkypi --since '2 hours ago'" in response.text
    assert "Content-Disposition" not in response.headers


def test_readable_but_empty_period_says_so(download):
    response = download(Journal())

    assert response.status_code == 404
    assert response.text == "No InkyPi log entries in the last 2 hours.\n"


def test_open_failure_is_reported(download):
    response = download(Journal(open_error=OSError("no journal")))

    assert response.status_code == 500
    assert "no journal" in response.text


def test_failure_while_streaming_marks_the_file_incomplete(download):
    def records():
        yield Record("first")
        raise OSError("journal rotated")

    text = download(Journal(records())).text

    assert "first" in text
    assert text.endswith("[log truncated: OSError]\n")


def test_device_page_link_can_show_the_login_form_or_a_message():
    # A download attribute would save the login page or the error text as a file.
    page = (SRC / "templates" / "settings.html").read_text(encoding="utf-8")
    assert 'href="/download-logs?hours=24">' in page
