"""North America poster recovery preserves chart identity and source age."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from plugins.box_office_top_movies.box_office_top_movies import BoxOfficeMovie
from plugins.box_office_top_movies.china_source import ChinaFetchBudget
import plugins.china_box_office_top_movies.china_box_office_top_movies as plugin_module
from plugins.china_box_office_top_movies.china_box_office_top_movies import ChinaBoxOfficeTopMovies
from plugins.china_box_office_top_movies.north_america_media import (
    POSTER_LIMITS, _download_official_poster, canonical_movie_url, find_tmdb_film, matches_tmdb, movie_identity, page_poster,
    presented_title, reuse_posters,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext
from utils.safe_image import ImageLimitError
from tests.test_china_box_office_top_movies import DummyDeviceConfig, canonical_theme


MOVIE = "https://www.the-numbers.com/movie/Avengers-Endgame-(2019)"
POSTER = "https://media.the-numbers.com/images/movie-posters/Avengers-Endgame-(2019).jpg"
PAGE = f"""<meta property="og:url" content="https://www.the-numbers.com/">
<h1>Avengers: Endgame (2019)</h1>
<img src='{POSTER}' alt='Avengers: Endgame'>
<h1>Cast and crew</h1><img src='https://advertiser.test/ad.jpg' alt='Advertisement'>"""


def test_official_detail_uses_first_movie_heading_and_actual_matching_poster():
    assert page_poster(PAGE, MOVIE + "#tab=summary", MOVIE) == POSTER
    assert canonical_movie_url(MOVIE.replace("(2019)", "%282019%29")) == MOVIE


def test_publisher_alt_text_naming_the_poster_still_matches_the_film():
    page = PAGE.replace("alt='Avengers: Endgame'", "alt='Avengers: Endgame poster'")

    assert page_poster(page, MOVIE, MOVIE) == POSTER
    assert page_poster(page.replace("Avengers: Endgame poster", "Another Movie poster"), MOVIE, MOVIE) is None


FOREIGN_MOVIE = "https://www.the-numbers.com/movie/Godzilla-Minus-Zero-(2026-Japan)"
FOREIGN_POSTER = "https://media.the-numbers.com/images/movie-posters/Godzilla-Minus-Zero-(2026-Japan).png"
# As the publisher lists a foreign release: the country in the slug, the original title in the heading.
FOREIGN_PAGE = f"""<meta property="og:url" content="https://www.the-numbers.com/">
<h1>Godzilla Minus Zero (ゴジラ-0.0) (2026)</h1>
<img src='{FOREIGN_POSTER}' alt='Godzilla Minus Zero (ゴジラ-0.0) poster'>"""


@pytest.mark.parametrize("slug, title", [
    ("Godzilla-Minus-Zero-(2026-Japan)", "Godzilla Minus Zero"),
    ("Ramayana-Part-1-(2026-India)", "Ramayana Part 1"),
    ("Wild-Horse-Nine-(2026-United-Kingdom)", "Wild Horse Nine"),
])
def test_foreign_release_slug_keeps_its_film_identity(slug, title):
    url = "https://www.the-numbers.com/movie/" + slug
    assert movie_identity(url) == (url, title, "2026")


def test_official_poster_matches_a_heading_that_carries_the_original_title():
    assert page_poster(FOREIGN_PAGE, FOREIGN_MOVIE, FOREIGN_MOVIE) == FOREIGN_POSTER
    assert page_poster(FOREIGN_PAGE.replace("Godzilla Minus Zero (", "Another Monster ("),
                       FOREIGN_MOVIE, FOREIGN_MOVIE) is None


# The publisher files a film under its title without the leading article and puts the article
# after it: before the subtitle when the title has one, otherwise at the end of the slug.
ARTICLE_SLUGS = [
    ("Hunger-Games-The-Sunrise-on-the-Reaping-(2026)", "The Hunger Games: Sunrise on the Reaping"),
    ("Cat-in-the-Hat-The-(2026)", "The Cat in the Hat"),
    ("Plan-A-(2026)", "Plan A"),
]


@pytest.mark.parametrize("slug, title", ARTICLE_SLUGS)
def test_official_poster_matches_a_slug_whose_article_follows_the_title(slug, title):
    url = "https://www.the-numbers.com/movie/" + slug
    poster = f"https://media.the-numbers.com/images/movie-posters/{slug}.jpg"
    page = f"""<meta property="og:url" content="https://www.the-numbers.com/">
<h1>{title} (2026)</h1>
<img src='{poster}' alt='{title} poster'>"""

    assert page_poster(page, url, url) == poster
    assert page_poster(page.replace(f"<h1>{title}", "<h1>Another Movie"), url, url) is None
    assert page_poster(page.replace(f"alt='{title}", "alt='Another Movie"), url, url) is None


@pytest.mark.parametrize("slug, title", ARTICLE_SLUGS)
def test_tmdb_match_reads_a_slug_whose_article_follows_the_title(slug, title):
    movie = SimpleNamespace(chart_url="https://www.the-numbers.com/movie/" + slug)
    film = {"id": 1, "title": title, "original_title": title, "release_date": "2026-11-20"}

    assert matches_tmdb(movie, film)
    assert not matches_tmdb(movie, {**film, "release_date": "2025-11-20"})
    for other in ("The Hunger Games", "Sunrise on the Reaping", "The Cat in a Hat", "Plan B", ""):
        assert not matches_tmdb(movie, {**film, "title": other, "original_title": other})


@pytest.mark.parametrize("slug, title", [
    ("Disneys-Hexed-(2026)", "Disney’s Hexed"),
    ("Bridget-Joness-Baby-(2026)", "Bridget Jones's Baby"),
    ("Five-Nights-at-Freddys-3-(2026)", "Five Nights at Freddy’s 3"),
])
def test_a_title_with_an_apostrophe_matches_the_slug_that_drops_it(slug, title):
    url = "https://www.the-numbers.com/movie/" + slug
    poster = f"https://media.the-numbers.com/images/movie-posters/{slug}.jpg"
    page = f"<h1>{title} (2026)</h1><img src='{poster}' alt=\"{title} poster\">"

    assert matches_tmdb(SimpleNamespace(chart_url=url), {"title": title, "release_date": "2026-11-25"})
    assert page_poster(page, url, url) == poster


@pytest.mark.parametrize("title, parts", [
    ("Disney’s Hexed", ("Disney", "Hexed")),
    ("Tyler Perry's Joe’s College Road Trip", ("Tyler Perry", "Joe’s College Road Trip")),
    ("Dr. Seuss’ The Grinch", ("Dr. Seuss", "The Grinch")),
    ("Guillermo del Toro’s Frankenstein", ("Guillermo del Toro", "Frankenstein")),
    ("Five Nights at Freddy’s 3", ("", "")),
    ("Ocean’s 8", ("", "")),
    ("Hexed", ("", "")),
    ("", ("", "")),
])
def test_a_title_that_opens_with_its_presenter_is_told_from_its_own_name(title, parts):
    assert presented_title(title) == parts


class PresenterTmdb:
    """TMDB's search by query and each film's production companies."""

    def __init__(self, search, companies):
        self.search, self.companies, self.calls = search, companies, []

    def _tmdb_get_json(self, _session, url, _auth, params=None):
        if url.endswith("/search/movie"):
            self.calls.append("search:" + params["query"])
            return {"results": self.search.get(params["query"], [])}
        movie_id = int(url.rsplit("/", 1)[-1])
        self.calls.append(f"details:{movie_id}")
        return {"id": movie_id, "production_companies": [{"name": name} for name in self.companies.get(movie_id, [])]}


HEXED = SimpleNamespace(title="Disney’s Hexed", chart_url="https://www.the-numbers.com/movie/Disneys-Hexed-(2026)")


FILM = {"id": 8, "title": "Hexed", "original_title": "Hexed", "release_date": "2026-11-25"}


def test_a_presented_film_is_taken_from_the_search_for_the_charts_title():
    # As TMDB answers: the chart's title finds the film under its own, shorter title.
    tmdb = PresenterTmdb({HEXED.title: [FILM]}, {8: ["Walt Disney Pictures", "Walt Disney Animation Studios"]})

    assert find_tmdb_film(tmdb, HEXED, None, None, "en-US", "US") == FILM
    assert tmdb.calls == ["search:Disney’s Hexed", "details:8"]


def test_a_presented_film_the_first_search_misses_is_searched_for_by_its_own_title():
    short = {**FILM, "id": 7, "release_date": "2026-03-01"}
    tmdb = PresenterTmdb({"Hexed": [{"id": 6, "title": "Hexed", "release_date": "1993-01-22"},
                                    {"id": 5, "title": "Hexed Again", "release_date": "2026-05-01"}, short, FILM]},
                         {7: ["Some Studio"], 8: ["Walt Disney Animation Studios"]})

    assert find_tmdb_film(tmdb, HEXED, None, None, "en-US", "US") == FILM
    assert tmdb.calls == ["search:Disney’s Hexed", "search:Hexed", "details:7", "details:8"]


def test_a_film_listed_under_the_charts_title_needs_no_second_question():
    listed = {**FILM, "id": 3, "title": "Disney's Hexed"}
    tmdb = PresenterTmdb({HEXED.title: [FILM, listed]}, {})

    assert find_tmdb_film(tmdb, HEXED, None, None, "en-US", "US") == listed
    assert tmdb.calls == ["search:Disney’s Hexed"]


def test_a_shorter_title_alone_does_not_name_the_film():
    # "A Dog’s Purpose" is not "Purpose": no production company of that film is called "A Dog".
    movie = SimpleNamespace(title="A Dog’s Purpose",
                            chart_url="https://www.the-numbers.com/movie/Dogs-Purpose-A-(2026)")
    other = {"id": 9, "title": "Purpose", "original_title": "Purpose", "release_date": "2026-02-02"}
    tmdb = PresenterTmdb({"Purpose": [other]}, {9: ["Amblin Entertainment", "Dog Star Films"]})

    assert find_tmdb_film(tmdb, movie, None, None, "en-US", "US") is None
    assert tmdb.calls == ["search:A Dog’s Purpose", "search:Purpose", "details:9"]
    # A title without a presenter, or one that is not the chart's own, asks once and no more.
    for title in ("Hexed", "Marvel’s Hexed"):
        quiet = PresenterTmdb({}, {})
        assert find_tmdb_film(quiet, SimpleNamespace(title=title, chart_url=HEXED.chart_url),
                              None, None, "en-US", "US") is None
        assert quiet.calls == ["search:" + title]


def test_the_chart_page_asks_tmdb_through_the_presenter_rule(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_CHINA_BOX_OFFICE_CACHE", str(tmp_path))
    plugin = ChinaBoxOfficeTopMovies({"id": "china_box_office_top_movies"})
    tmdb = PresenterTmdb({HEXED.title: [FILM]}, {8: ["Walt Disney Animation Studios"]})
    monkeypatch.setattr(plugin, "_tmdb_get_json", tmdb._tmdb_get_json)

    assert plugin._search_tmdb_movie(None, None, HEXED, "en-US", "US") == FILM
    assert tmdb.calls == ["search:Disney’s Hexed", "details:8"]


def test_the_publishers_largest_jpeg_posters_are_kept_and_large_pngs_refused(tmp_path):
    saved, film = [], BoxOfficeMovie(rank=1, title="Avengers: Endgame", chart_url=MOVIE)
    store = SimpleNamespace(save=lambda _url, image, **_kw: saved.append(image.size) or tmp_path / "poster.jpg")
    plugin = SimpleNamespace(_poster_store=lambda: store, _protected_poster_urls=lambda: ())

    def download(kind):
        encoded = BytesIO()
        with Image.new("RGB", (2764, 4096), (75, 135, 195)) as image:
            image.save(encoded, format=kind)
        response = SimpleNamespace(status_code=200, url=POSTER, headers={}, close=lambda: None,
                                   iter_content=lambda chunk_size: iter([encoded.getvalue()]))
        budget = SimpleNamespace(get=lambda *_args, **_kw: response)
        _download_official_poster(plugin, film, budget, movie_identity(MOVIE), POSTER)

    download("JPEG")
    # Decoded at a reduced scale that still covers what the store keeps.
    assert saved == [(691, 1024)] and film.poster_url == POSTER
    with pytest.raises(ImageLimitError):
        download("PNG")


def test_publishers_full_size_poster_files_fit_the_download_limit():
    # The publisher's 1350x2000 PNG for a foreign release is 2.8 MB.
    assert POSTER_LIMITS.max_bytes >= 3 * 1024 * 1024
    assert POSTER_LIMITS.max_pixels >= 1350 * 2000


@pytest.mark.parametrize("page, response_url", [
    (PAGE, MOVIE.replace("2019", "2026")),
    (PAGE.replace("Avengers: Endgame (2019)", "Another Movie (2019)"), MOVIE),
    (f'<link rel="canonical" href="{MOVIE.replace("2019", "2026")}">' + PAGE, MOVIE),
    (PAGE.replace('content="https://www.the-numbers.com/"', f'content="{MOVIE.replace("2019", "2026")}"'), MOVIE),
    ('<link rel="canonical" href="https://www.the-numbers.com/">' + PAGE, MOVIE),
    (PAGE.replace("media.the-numbers.com", "media.the-numbers.com.evil.test"), MOVIE),
    (PAGE.replace("/movie-posters/", "/advertisements/"), MOVIE),
    (PAGE.replace("(2019).jpg", "-placeholder.jpg"), MOVIE),
    (PAGE.replace("alt='Avengers: Endgame'", "alt='Another Movie'"), MOVIE),
    (PAGE.replace("(2019).jpg", "(2019).jpg?redirect=elsewhere"), MOVIE),
])
def test_rejects_other_movie_redirects_ads_placeholders_and_ambiguous_identity(page, response_url):
    assert page_poster(page, MOVIE, response_url) is None


@pytest.fixture
def chart(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("INKYPI_CHINA_BOX_OFFICE_CACHE", str(tmp_path / "cache"))
    plugin = ChinaBoxOfficeTopMovies({"id": "china_box_office_top_movies"})
    now = datetime.now(timezone.utc)
    settings = {"sourceMode": "tmdb_cn_now_playing", "cacheHours": 6, "itemsCount": 5,
                "tmdbLanguage": "zh-CN", "_inkypi_theme": canonical_theme("day")}
    monkeypatch.setattr(plugin, "_source_now", lambda: now)
    monkeypatch.setattr(plugin, "_now_for_device", lambda _: now)
    monkeypatch.setattr(plugin, "_write_box_office_context", lambda *_: None)
    monkeypatch.setattr(plugin, "_render_chart", lambda *_: Image.new("RGB", (800, 480)))
    device = DummyDeviceConfig()
    movies = [BoxOfficeMovie(rank=1, title="Avengers Endgame: Encore", chart_url=MOVIE,
                             tmdb_id=1785181, weekend_gross="$26,000,000")]
    with Image.new("RGB", (150, 225), (75, 135, 195)) as image:
        encoded = BytesIO()
        image.save(encoded, format="JPEG")
        for number in range(2, 6):
            url = f"https://image.tmdb.org/t/p/w342/{number}.jpg"
            path = plugin._poster_store().save(url, image)
            movies.append(BoxOfficeMovie(rank=number, title=f"Film {number}",
                                         chart_url=f"https://www.the-numbers.com/movie/Film-{number}-(2026)",
                                         poster_url=url, poster_path=str(path), release_year="2026"))
    initial = {"version": plugin_module.STATE_VERSION,
               "cache_key": plugin._cache_key(settings, None, 5, device),
               "generated_at": (now - timedelta(hours=1)).isoformat(),
               "source_label": "The Numbers", "source_metadata": None,
               "movies": [movie.to_dict() for movie in movies],
               "poster_status": {"ready": 4, "total": 5, "attempts": 1,
                                 "settings_key": plugin._poster_repair_key(settings),
                                 "repair_possible": True, "retry_at": (now - timedelta(minutes=5)).isoformat()}}
    plugin._write_cache(initial)
    elapsed = [0.0]
    calls = []
    duration = [1.0]
    cancel = [False]
    parent = TaskContext.never_cancelled(deadline_monotonic=1000, clock=lambda: elapsed[0])

    class Client:
        def request_bytes(self, method, url, *, context, **kwargs):
            assert context.deadline_monotonic <= elapsed[0] + 20
            assert kwargs["allow_redirects"] is False
            calls.append(url)
            elapsed[0] += duration[0]
            if cancel[0]:
                parent.cancel_event.set()
            context.raise_if_cancelled()
            assert url in {MOVIE, POSTER}, "Repair must not fetch a chart or re-search the matched TMDb item"
            return SimpleNamespace(status=200, url=url, data=PAGE.encode() if url == MOVIE else encoded.getvalue(),
                                   headers={"Content-Type": "text/html" if url == MOVIE else "image/jpeg"})

        def close(self):
            pass

    monkeypatch.setattr(plugin_module, "ChinaFetchBudget", lambda: ChinaFetchBudget(client=Client(), parent=parent))
    # Cached repair budgets are created by the base class.
    monkeypatch.setattr("plugins.box_office_top_movies.box_office_top_movies.ChinaFetchBudget",
                        lambda: ChinaFetchBudget(client=Client(), parent=parent))
    return SimpleNamespace(plugin=plugin, settings=settings, device=device, now=now, initial=initial,
                           movies=movies, calls=calls, duration=duration, elapsed=elapsed, cancel=cancel)


def test_live_repair_fills_only_missing_poster_without_advancing_chart_age(chart):
    assert chart.plugin.get_live_refresh_state(chart.settings, chart.now)
    original_files = {Path(m.poster_path): Path(m.poster_path).read_bytes() for m in chart.movies[1:]}
    image = chart.plugin.generate_image({**chart.settings, "_movie_media_only": True}, chart.device)
    after = chart.plugin._read_cache()
    assert chart.calls == [MOVIE, POSTER]
    assert image.info["inkypi_media_ready"] == image.info["inkypi_media_total"] == 5
    assert after["generated_at"] == chart.initial["generated_at"]
    assert after["source_metadata"] == chart.initial["source_metadata"]
    assert [m["weekend_gross"] for m in after["movies"]] == [m["weekend_gross"] for m in chart.initial["movies"]]
    assert after["movies"][0]["poster_url"] == POSTER
    assert after["movies"][0]["extra"]["poster_source"] == "the_numbers"
    assert after["poster_status"]["retry_at"] is None
    assert not chart.plugin.get_live_refresh_state(chart.settings, chart.now + timedelta(minutes=30))
    assert all(path.read_bytes() == original for path, original in original_files.items())
    before_reuse = len(chart.calls)
    chart.plugin.generate_image(chart.settings, chart.device)
    assert len(chart.calls) == before_reuse


def test_same_canonical_film_reuses_verified_poster_despite_rerelease_alias(chart):
    old = chart.movies[1]
    new = BoxOfficeMovie(rank=1, title="Film 2: Encore", chart_url=old.chart_url, weekend_gross="$99")
    reuse_posters(chart.plugin, [new], [old.to_dict()])
    assert new.poster_path == old.poster_path
    assert new.rank == 1 and new.title == "Film 2: Encore" and new.weekend_gross == "$99"
    assert not chart.calls


def test_new_chart_refresh_reuses_poster_without_a_tmdb_request(chart, monkeypatch):
    old = chart.movies[1]
    movie = BoxOfficeMovie(rank=1, title="Film 2: Encore", chart_url=old.chart_url, weekend_gross="$99")
    monkeypatch.setattr(chart.plugin, "_load_movies", lambda *_: ([movie], "The Numbers"))

    def unavailable(*_args, **_kwargs):
        raise AssertionError("A verified same-film poster must not depend on another media request")

    monkeypatch.setattr(chart.plugin, "_enrich_with_tmdb", unavailable)
    monkeypatch.setattr(chart.plugin, "_download_posters", unavailable)
    image = chart.plugin.generate_image({**chart.settings, "forceRefresh": True}, chart.device)
    after = chart.plugin._read_cache()
    assert image.info["inkypi_media_ready"] == 1
    assert not chart.calls
    assert after["movies"][0]["poster_path"] == old.poster_path
    assert after["movies"][0]["weekend_gross"] == "$99"
    assert after["movies"][0]["title"] == "Film 2: Encore"
    assert after["generated_at"] != chart.initial["generated_at"]


@pytest.mark.parametrize("change", ["canonical", "year", "corrupt"])
def test_poster_reuse_rejects_other_identity_and_corrupt_files(chart, change):
    old = chart.movies[1]
    new = BoxOfficeMovie(rank=1, title=old.title, chart_url=old.chart_url)
    if change == "canonical":
        new.chart_url = new.chart_url.replace("Film-2", "Film-3")
    elif change == "year":
        old.release_year = "2025"
    else:
        Path(old.poster_path).write_bytes(b"invalid image")
    reuse_posters(chart.plugin, [new], [old.to_dict()])
    assert not new.poster_path


def test_repair_budget_exhaustion_retries_later_without_changing_source_time(chart):
    chart.duration[0] = 20
    image = chart.plugin.generate_image({**chart.settings, "_movie_media_only": True}, chart.device)
    after = chart.plugin._read_cache()
    assert chart.elapsed[0] == 20 and chart.calls == [MOVIE]
    assert image.info["inkypi_media_ready"] == 4
    assert after["generated_at"] == chart.initial["generated_at"]
    assert after["poster_status"]["attempts"] == 2
    assert after["poster_status"]["retry_at"] is not None


def test_parent_cancellation_does_not_persist_partial_repair(chart):
    before = chart.plugin._cache_path().read_bytes()
    chart.cancel[0] = True
    with pytest.raises(TaskCancelled):
        chart.plugin.generate_image({**chart.settings, "_movie_media_only": True}, chart.device)
    assert chart.plugin._cache_path().read_bytes() == before


def test_expired_or_legacy_chart_cannot_enter_north_america_repair(chart):
    assert chart.plugin.get_live_refresh_state(chart.settings, chart.now + timedelta(hours=7)) is None
    assert not chart.plugin._supports_movie_media_repair({"sourceMode": "legacy_tmdb_cn_now_playing"})
    for field, value in (("source_label", "TMDb Mainland Popular"), ("version", "old")):
        cache = {**chart.initial, field: value}
        assert not chart.plugin._movie_media_source_is_current(cache, chart.settings, chart.now)


def test_a_foreign_release_on_the_chart_keeps_live_poster_repair_open(chart):
    movies = [dict(row) for row in chart.initial["movies"]]
    movies[2] = {**movies[2], "chart_url": FOREIGN_MOVIE}
    cache = {**chart.initial, "movies": movies}

    assert chart.plugin._movie_media_source_is_current(cache, chart.settings, chart.now)


def test_tmdb_clip_without_year_cannot_displace_canonical_original_movie(chart):
    clip = {"id": 1785181, "title": "Avengers Endgame: Encore", "release_date": "", "poster_path": None}
    original = {"id": 299534, "title": "Avengers: Endgame", "release_date": "2019-04-24"}
    assert chart.plugin._select_tmdb_search_result(chart.movies[0], [clip, original]) == original
    assert chart.plugin._select_tmdb_search_result(chart.movies[0], [clip]) is None


def test_theme_only_does_not_fetch_or_rewrite_source_for_missing_cover(chart):
    before = chart.plugin._cache_path().read_bytes()
    chart.plugin.generate_image({**chart.settings, "_theme_render_only": True}, chart.device)
    assert not chart.calls
    assert chart.plugin._cache_path().read_bytes() == before


def test_footer_names_both_actual_poster_providers(chart):
    chart.movies[0].poster_url = POSTER
    chart.movies[0].poster_path = "/verified/poster.jpg"
    chart.movies[0].extra["poster_source"] = "the_numbers"
    assert chart.plugin._footer_for_source("The Numbers", chart.movies) == "Data: The Numbers | Posters: TMDb / The Numbers"
