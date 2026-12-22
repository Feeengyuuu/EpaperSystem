"""North America's weekend chart from Trakt. The answers are made from the documented schema of
GET /movies/boxoffice?extended=full; no request leaves the test."""
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import json
import logging
from types import SimpleNamespace

from PIL import Image
import pytest
import requests

from plugins.base_plugin.render_provenance import SourceProvenance
from plugins.box_office_top_movies import trakt_source, two_markets
from plugins.box_office_top_movies.box_office_top_movies import BoxOfficeMovie, BoxOfficeTopMovies
from plugins.box_office_top_movies.china_source import ChinaFetchBudget
import plugins.china_box_office_top_movies.china_box_office_top_movies as america_module
from plugins.china_box_office_top_movies.north_america_media import film_identity, matches_tmdb, reuse_posters
from runtime.long_task_executor import InstanceIdentity, bind_long_task_runtime
from runtime.refresh_contracts import TaskCancelled, TaskContext
from tests.test_box_office_top_movies import EnvDeviceConfig, canonical_theme
from tests.test_box_office_two_markets import SETTINGS, _drawn_texts, china_movies, snapshot
from tests import test_http_client
from utils.http_client import HttpClient

CLIENT_ID = "0123456789abcdef" * 4  # made up
KEYED = {"TRAKT_CLIENT_ID": CLIENT_ID}


def reply(payload=b"", *, status=200, headers=None):
    return test_http_client.FakeResponse(status, payload, headers=headers)


FRIDAY = date(2026, 12, 18)
TUESDAY = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)
WEEK = timedelta(days=7)
# (title, TMDB id, weekend gross, U.S. release, last week's gross)
FILMS = [("Avengers: Doomsday", 1003596, 260_000_000, "2026-12-18", None),
         ("Dune: Part Three", 1170608, 91_000_000, "2026-12-18", None),
         ("The Hunger Games: Sunrise on the Reaping", 1300968, 6_015_000, "2026-11-20", 13_365_048),
         ("Zero A.D.", 1254807, 5_052_000, "2026-12-11", 14_436_128),
         ("Focker In-Law", 1151334, 3_300_000, "2026-11-25", 6_001_670),
         ("Hexed", 1305717, 2_900_000, "2026-11-25", 4_508_897),
         ("Ebenezer", 1401, 1_500_000, "2026-11-13", 3_620_491),
         ("Wicked Return", 1402, 1_200_000, "2026-10-30", 1_900_000),
         ("Drummer Boy", 1403, 900_000, "2026-10-16", 1_400_000),
         ("Whalefall", 1404, 700_000, "2026-10-16", 1_000_000)]


def item(title, tmdb, revenue, released, **movie):
    return {"revenue": revenue, "movie": {
        "title": title, "year": int(released[:4]) if released else None, "released": released, "runtime": 128,
        "ids": {"trakt": tmdb + 5, "slug": f"film-{tmdb}", "imdb": f"tt{tmdb}", "tmdb": tmdb}, "country": "us",
        "status": "released", "rating": 7.84, "votes": 512, "genres": ["science-fiction", "action", "none"],
        "certification": "PG-13", "overview": "x", "images": {"poster": ["media.trakt.tv/x.webp"]}, **movie}}


def this_week():
    return [item(title, tmdb, gross, released) for title, tmdb, gross, released, _ in FILMS]


def last_week():
    older = sorted((film for film in FILMS if film[4]), key=lambda film: -film[4])
    older += [("Clayface", 1501, 800_000, "2026-09-11", 800_000), ("Other Mommy", 1502, 600_000, "2026-10-09", 600_000)]
    return [item(title, tmdb, before, released) for title, tmdb, _gross, released, before in older]


class Trakt:
    """Trakt's side of the transport: what it answers next, and the requests it got."""

    def __init__(self):
        self.requests = []
        self.answer = lambda: reply(json.dumps(this_week()).encode())

    def client(self):
        def request(method, url, **kwargs):
            self.requests.append((method, url, kwargs))
            response = self.answer()
            if isinstance(response, Exception):
                raise response
            kwargs["hooks"]["response"](response)
            return response
        return HttpClient(session=SimpleNamespace(request=request, close=lambda: None), max_attempts=1)

    def send(self, payload):
        self.answer = lambda: reply(json.dumps(payload).encode())


@pytest.fixture
def frame(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("INKYPI_CHINA_BOX_OFFICE_CACHE", str(tmp_path / "america"))
    monkeypatch.delenv("TRAKT_CLIENT_ID", raising=False)
    trakt = Trakt()
    monkeypatch.setattr(trakt_source, "create_single_attempt_http_client", trakt.client)

    def no_other_request(*_args, **_kwargs):
        raise AssertionError("only Trakt may be asked for the chart")

    page = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    market = page._north_america_market()
    clock = [TUESDAY]
    monkeypatch.setattr(market, "_fetch_text", no_other_request)
    monkeypatch.setattr(market, "_source_now", lambda: clock[0])
    monkeypatch.setattr(market, "_now_for_device", lambda _device: clock[0])
    monkeypatch.setattr(market, "_write_box_office_context", lambda *_: None)
    monkeypatch.setattr(market, "_cache_is_fresh", lambda cache, key, hours: bool(
        cache.get("movies") and cache.get("cache_key") == key
        and clock[0] - datetime.fromisoformat(cache["generated_at"]) < timedelta(hours=hours)))
    settings = two_markets.north_america_settings({**SETTINGS, "_inkypi_theme": canonical_theme("day")})

    def read(device=KEYED, **flags):
        return market._market_snapshot({**settings, **flags}, EnvDeviceConfig(device), (800, 480))

    def save_the_numbers(hours=72):
        """The chart the frame saved from The Numbers before it closed."""
        movie = BoxOfficeMovie(rank=1, title="Zero A.D.", weekend_gross="$14,436,128", total_gross="$14,436,128",
                               theaters="3355", weeks="3", localized_title="公元元年", tmdb_id=1254807,
                               chart_url="https://www.the-numbers.com/movie/Zero-AD-(2026)",
                               extra={"chart_weekend": "2026-12-11", "theaters_verified": True})
        market._write_cache({"cache_key": market._cache_key(settings, None, 5, EnvDeviceConfig({})),
                             "generated_at": (clock[0] - timedelta(hours=hours)).isoformat(),
                             "source_label": "The Numbers", "movies": [movie.to_dict()]})

    return SimpleNamespace(page=page, market=market, trakt=trakt, clock=clock, read=read, settings=settings,
                           save_the_numbers=save_the_numbers, history=market._weekend_history_path())


def rows(market_snapshot):
    return [(movie.rank, movie.title, movie.weekend_gross, movie.weeks) for movie in market_snapshot.movies]


# --- the request -----------------------------------------------------------------------------

def test_the_chart_is_read_with_the_key_in_its_header_only(frame, caplog):
    caplog.set_level(logging.DEBUG)
    america = frame.read()

    (method, url, kwargs), = frame.trakt.requests
    assert (method, url, kwargs["params"]) == ("GET", "https://api.trakt.tv/movies/boxoffice", {"extended": "full"})
    assert kwargs["headers"]["trakt-api-key"] == CLIENT_ID and kwargs["headers"]["trakt-api-version"] == "2"
    assert kwargs["headers"]["Content-Type"] == "application/json" and "InkyPi" in kwargs["headers"]["User-Agent"]
    assert kwargs["allow_redirects"] is False  # the key follows no redirect to another host
    assert CLIENT_ID not in caplog.text
    assert CLIENT_ID not in frame.market._cache_path().read_text(encoding="utf-8") + frame.history.read_text(encoding="utf-8")
    assert america.source_label == "Trakt" and america.provenance is SourceProvenance.LIVE
    assert two_markets.chart_weekend(america) == "12/18–20"
    assert rows(america)[:3] == [(1, "Avengers: Doomsday", "$260,000,000", "3"), (2, "Dune: Part Three", "$91,000,000", "3"),
                                 (3, "The Hunger Games: Sunrise on the Reaping", "$6,015,000", "31")]
    assert all(not movie.total_gross and not movie.theaters for movie in america.movies)
    assert [movie.tmdb_id for movie in america.movies] == [film[1] for film in FILMS[:5]]
    assert frame.read().provenance is SourceProvenance.FRESH_CACHE and len(frame.trakt.requests) == 1


@pytest.mark.parametrize("header, minutes", [("600", 10), (None, 60), ("soon", 60), ("9999999", 24 * 60),
                                             ("Tue, 22 Dec 2026 20:30:00 GMT", 30)])
def test_a_429_keeps_the_next_request_away_as_long_as_trakt_asks(frame, header, minutes):
    frame.save_the_numbers()
    frame.trakt.answer = lambda: reply(b"", status=429, headers={"Retry-After": header} if header else {})

    assert frame.read().stale and len(frame.trakt.requests) == 1
    frame.trakt.send(this_week())
    frame.clock[0] = TUESDAY + timedelta(minutes=minutes, seconds=-1)
    assert frame.read().source_label == "The Numbers" and len(frame.trakt.requests) == 1
    frame.clock[0] = TUESDAY + timedelta(minutes=minutes, seconds=1)
    assert frame.read().source_label == "Trakt" and len(frame.trakt.requests) == 2


@pytest.mark.parametrize("answer", [
    lambda: reply(b"", status=403), lambda: reply(b"", status=503), lambda: reply(b"<html>"),
    lambda: reply(b"[]"), lambda: reply(b'{"error": "x"}'), lambda: requests.ConnectionError("down"),
    lambda: reply(b" " * (trakt_source.MAX_RESPONSE_BYTES + 1)),
    lambda: reply(json.dumps([item("No gross", 1, 0, "2026-12-18"), item("None", 2, None, None)]).encode()),
])
def test_an_unusable_answer_keeps_the_saved_chart_and_names_no_key(frame, answer, caplog):
    caplog.set_level(logging.DEBUG)
    frame.save_the_numbers()
    frame.trakt.answer = answer

    kept = frame.read()

    assert kept.stale and kept.source_label == "The Numbers" and kept.movies[0].weekend_gross == "$14,436,128"
    assert CLIENT_ID not in caplog.text and not frame.history.exists()


def test_a_key_that_cannot_be_a_header_is_refused_without_a_request(frame, caplog):
    caplog.set_level(logging.DEBUG)
    frame.save_the_numbers()
    assert frame.read({"TRAKT_CLIENT_ID": "two words"}).source_label == "The Numbers"
    assert not frame.trakt.requests and "two words" not in caplog.text


def test_cancelling_the_refresh_stops_it_and_leaves_the_saved_chart(frame):
    frame.save_the_numbers()
    before = frame.market._cache_path().read_bytes()
    context = TaskContext.never_cancelled(deadline_monotonic=10_000, clock=lambda: 0.0)
    context.cancel_event.set()
    with bind_long_task_runtime(context, InstanceIdentity(None, None, None)), pytest.raises(TaskCancelled):
        frame.read()
    assert not frame.trakt.requests and frame.market._cache_path().read_bytes() == before


def test_a_refused_key_is_named_on_the_page_until_another_one_works(frame, monkeypatch):
    frame.save_the_numbers()
    frame.trakt.answer = lambda: reply(b"", status=403)
    kept, device = frame.read(), EnvDeviceConfig(KEYED)
    assert frame.market._trakt_key_problem(device) == "refused"
    drawn = _drawn_texts(monkeypatch)
    two_markets.render_two_markets(frame.page, (800, 480), snapshot(china_movies(), "中国电影票房"), kept, {},
                                   america_key="refused")
    assert any(str(text).endswith("旧数据 北美 The Numbers 周末 12/11–13 · Trakt Client ID 未通过") for _xy, text in drawn)
    # Another key is not the refused one, and the same one is cleared as soon as Trakt accepts it.
    assert frame.market._trakt_key_problem(EnvDeviceConfig({"TRAKT_CLIENT_ID": "other"})) == ""
    assert frame.market._trakt_key_problem(EnvDeviceConfig({})) == "missing"
    frame.trakt.send(this_week())
    assert frame.read().source_label == "Trakt" and frame.market._trakt_key_problem(device) == ""


# --- no key ----------------------------------------------------------------------------------

def test_without_a_key_the_numbers_chart_stays_with_its_weekend_and_nobody_is_asked(frame, caplog):
    caplog.set_level(logging.INFO)
    frame.save_the_numbers()
    before = frame.market._cache_path().read_bytes()

    kept = frame.read({})

    assert (kept.source_label, kept.stale, two_markets.chart_weekend(kept)) == ("The Numbers", True, "12/11–13")
    assert kept.movies[0].total_gross == "$14,436,128" and kept.movies[0].localized_title == "公元元年"
    assert not frame.trakt.requests and frame.market._cache_path().read_bytes() == before
    said = [record for record in caplog.records if "Trakt" in record.getMessage() or "box office" in record.getMessage().lower()]
    assert len(said) == 1 and "TRAKT_CLIENT_ID" in said[0].getMessage() and said[0].levelno == logging.INFO
    assert frame.read({}, _theme_render_only=True).movies[0].title == "Zero A.D."


def test_storing_the_key_replaces_even_a_fresh_the_numbers_chart(frame):
    frame.save_the_numbers(hours=1)
    assert frame.read({}).provenance is SourceProvenance.FRESH_CACHE
    assert frame.read().source_label == "Trakt"


def test_removing_the_key_keeps_the_last_trakt_chart(frame):
    frame.read()
    frame.clock[0] += timedelta(days=9)
    kept = frame.read({})
    assert (kept.source_label, kept.stale, two_markets.chart_weekend(kept)) == ("Trakt", True, "12/18–20")


def test_a_frame_with_neither_key_nor_chart_says_what_is_missing(frame, monkeypatch):
    assert frame.read({}) is None
    drawn = _drawn_texts(monkeypatch)
    for problem, text in (("missing", "北美票房需要 Trakt Client ID"), ("refused", "Trakt 没有接受已保存的 Client ID"),
                          ("", "北美数据暂不可用，稍后自动重试")):
        drawn.clear()
        two_markets.render_two_markets(frame.page, (800, 480), snapshot(china_movies(), "中国电影票房"), None,
                                       {}, america_key=problem)
        assert text in [value for _xy, value in drawn]


def test_the_auto_mode_passes_over_a_missing_key(monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    monkeypatch.delenv("TRAKT_CLIENT_ID", raising=False)
    monkeypatch.setattr(plugin, "_fetch_json", lambda *_: {"data": 1})
    monkeypatch.setattr(plugin, "_parse_maoyan_dashboard", lambda _data: [BoxOfficeMovie(rank=1, title="影片")])
    assert plugin._load_movies({"sourceMode": "auto"}, 5)[0][0].title == "影片"
    with pytest.raises(trakt_source.TraktClientIdMissing):
        plugin._load_movies({"sourceMode": "the_numbers"}, 5)


# --- the weekend a chart is for, and last week's figures --------------------------------------

@pytest.mark.parametrize("now, friday", [
    (datetime(2026, 12, 21, 4, 59, tzinfo=timezone.utc), date(2026, 12, 11)),  # Sunday night in New York
    (datetime(2026, 12, 21, 5, 1, tzinfo=timezone.utc), FRIDAY),               # Monday there
    (datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc), FRIDAY),
    (datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc), FRIDAY),
    (datetime(2027, 1, 4, 18, 0, tzinfo=timezone.utc), date(2027, 1, 1)),
])
def test_the_last_finished_weekend_goes_by_the_us_calendar(now, friday):
    assert trakt_source.last_finished_weekend(now) == friday


def test_the_second_week_shows_last_weeks_places_and_changes(frame):
    frame.clock[0] = TUESDAY - WEEK
    frame.trakt.send(last_week())
    first = frame.read()
    assert two_markets.chart_weekend(first) == "12/11–13"
    # Only a film's own release date speaks in the first week: no place and no change is known.
    assert [movie.extra.get("previous_rank") for movie in first.movies] == ["new", None, None, None, None]
    assert not any("weekly_change" in movie.extra for movie in first.movies)

    frame.clock[0] = TUESDAY
    frame.trakt.send(this_week())
    second = frame.read()
    assert [(movie.extra.get("previous_rank"), movie.extra.get("weekly_change")) for movie in second.movies] == [
        ("new", None), ("new", None), (2, "-55%"), (1, "-65%"), (3, "-45%")]


def test_monday_keeps_last_weeks_date_until_the_chart_changes(frame):
    monday = datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)
    frame.clock[0] = TUESDAY - WEEK
    frame.trakt.send(last_week())
    frame.read()
    frame.clock[0] = monday
    corrected = [{**row, "revenue": round(row["revenue"] * 1.02)} for row in last_week()]
    frame.trakt.send(corrected)
    assert two_markets.chart_weekend(frame.read()) == "12/11–13"
    frame.clock[0] = monday + timedelta(hours=7)
    frame.trakt.send(this_week())
    updated = frame.read()
    assert two_markets.chart_weekend(updated) == "12/18–20"
    # The change is measured against last weekend's corrected figure.
    assert updated.movies[2].extra["weekly_change"] == "-56%"
    kept = json.loads(frame.history.read_text(encoding="utf-8"))["weekends"]
    assert [entry["weekend"] for entry in kept] == ["2026-12-11", "2026-12-18"]


@pytest.mark.parametrize("changed", [datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc),
                                     datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc),
                                     datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)])
def test_a_chart_that_changes_on_sunday_already_is_dated_by_its_own_weekend(frame, changed):
    """Read every six hours, as the frame does, over the change and the one a week later."""
    seen = {}
    now = datetime(2026, 12, 15, 14, 30, tzinfo=timezone.utc)
    while now < changed + timedelta(days=9):
        frame.clock[0] = now
        following = [{**row, "revenue": row["revenue"] // 2} for row in this_week()]
        frame.trakt.send(last_week() if now < changed else this_week() if now < changed + WEEK else following)
        chart = frame.read()
        seen[now] = (two_markets.chart_weekend(chart), chart.movies[2].extra.get("weekly_change"))
        now += timedelta(hours=6)
    settled = {moment: value for moment, value in seen.items() if moment.astimezone(trakt_source.EASTERN).weekday() != 6}
    assert set(value for moment, value in settled.items() if moment < changed) <= {("12/11–13", None)}
    assert set(value for moment, value in settled.items() if changed <= moment < changed + timedelta(days=5)) == {
        ("12/18–20", "-55%")}
    assert set(value for moment, value in settled.items() if moment >= changed + WEEK) == {("12/25–27", "-50%")}
    # On the Sunday itself the changed chart claims no weekend.
    assert set(value for moment, value in seen.items() if moment not in settled) <= {
        ("12/11–13", None), ("12/18–20", "-55%"), ("", None)}


def test_a_late_update_keeps_the_earlier_date_all_week(frame):
    frame.clock[0] = TUESDAY - WEEK
    frame.trakt.send(last_week())
    frame.read()
    frame.clock[0] = TUESDAY + timedelta(days=1)
    assert two_markets.chart_weekend(frame.read()) == "12/11–13"


def test_a_first_monday_claims_no_date(frame):
    frame.clock[0] = datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)
    undated = frame.read()
    assert two_markets.chart_weekend(undated) == "" and not frame.history.exists()
    assert all(not movie.weeks and "previous_rank" not in movie.extra for movie in undated.movies)
    frame.clock[0] = TUESDAY
    assert two_markets.chart_weekend(frame.read()) == "12/18–20"


def test_nothing_is_compared_across_a_missed_weekend(frame):
    frame.clock[0] = TUESDAY - 2 * WEEK
    frame.trakt.send(last_week())
    frame.read()
    frame.clock[0] = TUESDAY
    frame.trakt.send(this_week())
    after = frame.read()
    assert two_markets.chart_weekend(after) == "12/18–20"
    assert [movie.extra.get("previous_rank") for movie in after.movies] == ["new", "new", None, None, None]
    assert not any("weekly_change" in movie.extra for movie in after.movies)


@pytest.mark.parametrize("content", ["", "[]", "{", '{"weekends": 3, "retry_at": "x"}',
                                     '{"weekends": [{"weekend": "2026-12-11", "films": "x"}, 3, {"weekend": "2027-01-01", '
                                     '"films": [{"rank": 1}]}, {"weekend": "2026-12-12", "films": [{"rank": 1}]}]}',
                                     '{"retry_at": "2027-06-01T00:00:00+00:00"}',
                                     '{"weekends": [{"weekend": "2026-12-11", "films": [{"trakt": 1300973, "rank": "x", "gross": "y"}]}]}'])
def test_a_damaged_history_counts_as_none(frame, content):
    frame.history.parent.mkdir(parents=True, exist_ok=True)
    frame.history.write_text(content, encoding="utf-8")
    chart = frame.read()
    assert two_markets.chart_weekend(chart) == "12/18–20" and "weekly_change" not in chart.movies[2].extra


def test_the_history_keeps_a_bounded_number_of_weekends(tmp_path):
    path = tmp_path / "north_america.json"
    films = trakt_source.read_films(this_week())
    for week in range(12):
        now = TUESDAY + week * WEEK
        trakt_source.WeekendHistory(path, now).keep(FRIDAY + week * WEEK, films)
    kept = trakt_source.WeekendHistory(path, TUESDAY + 11 * WEEK).weekends
    assert len(kept) == trakt_source.KEPT_WEEKENDS and max(kept) == FRIDAY + 11 * WEEK


# --- what a film may lack ---------------------------------------------------------------------

def test_absent_null_and_zero_fields_are_left_out(tmp_path):
    bare = {"revenue": 1_000, "movie": {"title": "Bare", "ids": {"trakt": 7, "slug": "bare"}}}
    empty = item("Empty", 8, 0, "", year=0, runtime=0, rating=0, votes=0, genres=None, certification=None,
                 ids={"trakt": 9, "slug": None, "tmdb": None, "imdb": ""})
    unusable = [None, {"revenue": 5}, {"revenue": 5, "movie": {"title": "No ids"}}, {"revenue": 5, "movie": {"title": ""}}]
    films = trakt_source.read_films([bare, *unusable, empty])
    assert [(film["rank"], film["title"], film["gross"]) for film in films] == [(1, "Bare", 1_000), (6, "Empty", None)]
    facts = trakt_source.chart_facts(films, trakt_source.WeekendHistory(tmp_path / "h.json", TUESDAY), TUESDAY)
    movies = [BoxOfficeMovie(**row) for row in facts]
    assert [(m.weekend_gross, m.weeks, m.release_year, m.tmdb_id) for m in movies] == [("$1,000", "", "", None), ("", "", "", None)]
    assert set(movies[1].extra) == {"source", "trakt_id", "chart_weekend"}
    assert two_markets.hero_details("america", movies[1]) == []


def test_a_film_without_a_gross_leaves_no_row_and_the_others_keep_their_places(frame):
    payload = this_week()
    payload[2]["revenue"] = None
    frame.trakt.send(payload)
    chart = frame.read()
    assert [movie.rank for movie in chart.movies] == [1, 2, 4, 5, 6] and all(movie.weekend_gross for movie in chart.movies)
    assert not any("top10_share" in movie.extra for movie in chart.movies)
    assert len(json.loads(frame.history.read_text(encoding="utf-8"))["weekends"][0]["films"]) == 10


@pytest.mark.parametrize("leader", [{"revenue": None}, {"movie": {"title": "No ids"}}, {"movie": None}])
def test_a_chart_without_its_leader_keeps_the_saved_one(frame, leader):
    frame.save_the_numbers()
    frame.trakt.send([{**this_week()[0], **leader}, *this_week()[1:]])
    assert frame.read().source_label == "The Numbers"


@pytest.mark.parametrize("country, released, days, new", [
    ("jp", "2026-11-13", "", False), ("gb", "2026-10-30", "", False), (None, "2026-11-13", "", False),
    ("jp", "2026-12-18", "3", True), ("us", "2026-11-13", "38", False),
    ("fr", "2026-12-16", "3", True), ("us", "2026-12-16", "5", True)])
def test_a_foreign_films_home_release_is_not_taken_for_its_us_run(frame, monkeypatch, country, released, days, new):
    payload = this_week()
    payload[1]["movie"].update(country=country, released=released)
    america, texts = _america_page(frame, monkeypatch, [(TUESDAY, payload)])
    assert america.movies[1].weeks == days and (america.movies[1].extra.get("previous_rank") == "new") is new
    if not days:
        assert f"首映 {int(released[5:7])}/{int(released[8:])}" in texts


@pytest.mark.parametrize("released, days", [("2026-12-20", "1"), ("2026-12-18", "3"), ("2026-12-21", ""), ("1995-11-22", ""),
                                            ("2026-12-18T00:00:00.000Z", "3"), ("soon", ""), (None, "")])
def test_days_in_release_count_to_the_weekends_sunday(tmp_path, released, days):
    row = item("Film", 1, 10, None)
    row["movie"]["released"] = released
    films = trakt_source.read_films([row])
    history = trakt_source.WeekendHistory(tmp_path / "h.json", TUESDAY)
    assert trakt_source.chart_facts(films, history, TUESDAY)[0]["weeks"] == days


# --- posters and Chinese titles ----------------------------------------------------------------

def film(**fields):
    return BoxOfficeMovie(**{"rank": 1, "title": "Dune: Part Three", "release_year": "2026", "tmdb_id": 1170608,
                             "chart_url": "https://trakt.tv/movies/dune", "extra": {"source": "trakt", "trakt_id": 5}, **fields})


def test_a_film_is_matched_by_its_tmdb_id_and_never_searched_for(frame, monkeypatch):
    asked = []

    def tmdb(_session, url, _auth, params=None):
        asked.append(url.removeprefix("https://api.themoviedb.org/3/"))
        assert "search" not in url
        if url.endswith("/images"):
            return {"posters": []}
        chinese = (params or {}).get("language") == "zh-CN"
        return {"id": int(url.rsplit("/", 1)[-1]), "title": "沙丘3" if chinese else "Dune: Part Three", "poster_path": "/p.jpg",
                "release_date": "2026-12-16"}

    picture = BytesIO()
    Image.new("RGB", (150, 225), (75, 135, 195)).save(picture, format="JPEG")

    class Client:
        def request_bytes(self, _method, url, **_kwargs):
            assert url.startswith("https://image.tmdb.org/")
            return SimpleNamespace(status=200, url=url, data=picture.getvalue(), headers={"Content-Type": "image/jpeg"})

        def close(self):
            pass

    monkeypatch.setattr(frame.market, "_tmdb_get_json", tmdb)
    parent = TaskContext.never_cancelled(deadline_monotonic=1000, clock=lambda: 0.0)
    monkeypatch.setattr(america_module, "ChinaFetchBudget", lambda: ChinaFetchBudget(client=Client(), parent=parent))
    frame.trakt.send([item("Dune: Part Three", 1170608, 91_000_000, "2026-12-18")])

    chart = frame.read({**KEYED, "TMDB_API_KEY": "test-key"})

    assert chart.media_ready == 1 and chart.movies[0].localized_title == "沙丘3"
    assert chart.movies[0].extra["poster_source"] == "tmdb" and set(asked) == {"movie/1170608", "movie/1170608/images"}
    cache = frame.market._read_cache()
    assert frame.market._movie_media_source_is_current(cache, frame.settings, TUESDAY)
    assert cache["poster_status"]["repair_possible"] is True


def test_a_film_without_a_tmdb_id_needs_its_title_and_year():
    movie = film(tmdb_id=None)
    match = {"id": 1, "title": "Dune: Part Three", "release_date": "2026-12-16"}
    assert film_identity(movie) == ("trakt:5", "Dune: Part Three", "2026") and matches_tmdb(movie, match)
    assert not matches_tmdb(movie, {**match, "release_date": "2025-01-01"})
    assert not matches_tmdb(movie, {**match, "title": "Dune"})
    assert not matches_tmdb(film(tmdb_id=None, release_year=""), {**match, "release_date": ""})
    assert film_identity(BoxOfficeMovie(rank=1, title="影片", extra={"source": "zgdypw_realtime"})) is None


def test_trakts_first_chart_takes_over_the_posters_of_the_numbers_films_with_the_same_tmdb_id(frame):
    url = "https://image.tmdb.org/t/p/w342/dune.jpg"
    frame.market._poster_store().save(url, Image.new("RGB", (150, 225)))
    old = BoxOfficeMovie(rank=4, title="Dune: Part Three", tmdb_id=1170608, poster_url=url, localized_title="沙丘3",
                         chart_url="https://www.the-numbers.com/movie/Dune-Part-Three-(2026)", release_year="2026",
                         extra={"poster_source": "tmdb", "previous_rank": 2})
    new, other = film(), film(tmdb_id=99, extra={"source": "trakt", "trakt_id": 6})
    reuse_posters(frame.market, [new, other], [old.to_dict()])
    assert new.poster_path and new.localized_title == "沙丘3" and new.rank == 1 and "previous_rank" not in new.extra
    assert not other.poster_path and not other.localized_title


def test_trakts_first_chart_keeps_the_places_and_changes_the_numbers_gave_for_the_same_weekend(frame):
    def numbers(title, tmdb, slug, weekend="2026-12-18", **extra):
        return BoxOfficeMovie(rank=3, title=title, tmdb_id=tmdb, weeks="31", release_year="2026",
                              chart_url=f"https://www.the-numbers.com/movie/{slug}-(2026)",
                              extra={"chart_weekend": weekend, **extra}).to_dict()

    def save(weekend):
        frame.save_the_numbers()
        frame.market._write_cache({**frame.market._read_cache(), "movies": [
            numbers("The Hunger Games: Sunrise on the Reaping", 1300968, "Hunger-Games-The-Sunrise-on-the-Reaping", weekend,
                    previous_rank=2, weekly_change="-55%"),
            numbers("Focker In-Law", None, "Focker-In-Law", weekend, previous_rank=3, weekly_change="-45%"),
            numbers("Dune: Part Three", 1, "Dune-Part-Three", weekend, previous_rank=7, weekly_change="+9%")]})

    save("2026-12-11")
    assert [movie.extra.get("weekly_change") for movie in frame.read().movies] == [None] * 5
    frame.history.unlink()
    save("2026-12-18")
    for _reading in range(2):
        chart = frame.read(forceRefresh=True)
        assert chart.source_label == "Trakt"
        assert [(movie.extra.get("previous_rank"), movie.extra.get("weekly_change")) for movie in chart.movies] == [
            ("new", None), ("new", None), (2, "-55%"), (None, None), (3, "-45%")]


# --- the page ----------------------------------------------------------------------------------

def _america_page(frame, monkeypatch, weeks, mode="day"):
    for week, payload in weeks:
        frame.clock[0] = week
        frame.trakt.send(payload)
        america = frame.read()
    drawn = _drawn_texts(monkeypatch)
    two_markets.render_two_markets(frame.page, (800, 480), snapshot(china_movies(), "中国电影票房"), america,
                                   {"_inkypi_theme": {"mode": mode}})
    return america, [str(text) for (x, _y), text in drawn if x > 400]


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_column_shows_what_trakt_gives_and_leaves_no_dash_for_what_it_does_not(frame, monkeypatch, mode):
    america, texts = _america_page(frame, monkeypatch, [(TUESDAY - WEEK, last_week()), (TUESDAY, this_week())], mode)
    assert {"北美 · 12/18–20 周末", "$260,000,000", "NEW", "上映", "3天", "占前十", "69.8%", "分级", "PG-13", "评分", "7.8",
            "上映 31天", "环比 -55%", "环比 -65%"} <= set(texts)
    assert any(text.endswith("北美 Trakt 周末 12/18–20") for text in texts)
    assert not any("—" == text or "累计" in text or "影院" in text or "单馆" in text for text in texts)
    hero = two_markets.hero_details("america", america.movies[0])
    assert [label for _icon, label, _value in hero] == ["上映", "上周", "占前十", "分级", "评分", "片长"]
    settled = two_markets.hero_details("america", america.movies[2])
    assert [label for _icon, label, _value in settled] == ["上映", "上周", "环比", "占前十", "分级", "评分"]


def test_a_row_without_a_date_or_days_shows_the_films_release(frame, monkeypatch):
    _chart, texts = _america_page(frame, monkeypatch, [(datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc), this_week())])
    assert {"首映 12/18", "首映 11/20", "首映 12/11", "首映 11/25"} <= set(texts)
    bare = film(extra={"source": "trakt", "rating": "7.1", "certification": "R"})
    assert two_markets._trakt_row_fact(bare) == "评分 7.1"
    bare.extra = {"source": "trakt"}
    assert two_markets._trakt_row_fact(bare) == ""


@pytest.mark.parametrize("before, shown", [(91_000_000 / 10.9, "环比 +990%"), (91_000_000 / 13.55, "环比 ×14"),
                                           (91_000_000 / 142.58, "环比 ×143")])
def test_a_huge_weekly_change_stays_clear_of_the_bar(frame, monkeypatch, before, shown):
    older = [*last_week()[:9], item("Dune: Part Three", 1170608, round(before), "2026-12-01")]
    _chart, texts = _america_page(frame, monkeypatch, [(TUESDAY - WEEK, older), (TUESDAY, this_week())])
    assert shown in texts
    page = two_markets._Page(frame.page, (800, 480), {})
    assert page.draw.textlength(shown, font=page.font(10, bold=False)) <= 57


def test_the_facts_fill_whole_rows_when_a_film_lacks_some():
    movie = film(weeks="3", extra={"source": "trakt", "certification": "R", "rating": "7.1"})
    assert [value for _icon, _label, value in two_markets.hero_details("america", movie)] == ["3天", "R"]
    movie.extra = {"source": "trakt"}
    assert len(two_markets.hero_details("america", movie)) == 1


def test_the_footer_credits_trakt_by_its_own_logo():
    page = two_markets._Page(BoxOfficeTopMovies({"id": "box_office_top_movies"}), (800, 480), {})
    logo, = two_markets._source_runs(page, ["Trakt"])
    assert isinstance(logo, Image.Image) and logo.height == 11
    record = json.loads((two_markets.LOGO_DIR / "logos.source.json").read_text(encoding="utf-8"))["logos"]["trakt"]
    assert record["page"] == "https://trakt.tv/branding"
