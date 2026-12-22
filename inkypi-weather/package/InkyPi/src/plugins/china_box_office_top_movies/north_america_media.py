"""Identity-bound North America poster reuse and bounded media repair."""
from __future__ import annotations

from contextlib import closing
from datetime import timedelta
from html.parser import HTMLParser
import logging
import re
import unicodedata
from urllib.parse import unquote, urljoin, urlsplit

from plugins.box_office_top_movies.box_office_top_movies import (
    BoxOfficeMovie, IMAGE_HEADERS, REQUEST_HEADERS, TMDB_MOVIE_URL, TMDB_SEARCH_URL,
)
from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded
from utils.safe_image import ImageLimits, read_limited_response_bytes, safe_open_image

logger = logging.getLogger(__name__)
# The publisher's full-size posters reach 1350x2000 PNGs of about 3 MB (foreign releases).
POSTER_LIMITS = ImageLimits(max_bytes=4 * 1024 * 1024, max_width=1600,
                           max_height=2400, max_pixels=3_000_000)
# Its JPEGs come far larger (2764x4096, or 4.7 MB); they are decoded at the reduced scale nearest
# above what the poster store keeps, so their size costs no memory.
JPEG_POSTER_LIMITS = ImageLimits(max_bytes=6 * 1024 * 1024, max_width=5000, max_height=5000,
                                 max_pixels=12_000_000, allowed_formats=frozenset({"JPEG"}))
SAVED_POSTER_SIZE = (600, 900)
# A foreign release's slug names its country after the year: Godzilla-Minus-Zero-(2026-Japan).
_SLUG_IDENTITY = re.compile(r"(.+)-\(((?:19|20)\d{2})(?:-[A-Za-z][A-Za-z-]*)?\)")
# Its heading and poster alt text add the original-language title in parentheses.
_ORIGINAL_TITLE = re.compile(r"\s*\([^()]*[^\x00-\x7f][^()]*\)")
# A film on the chart without a Simplified Chinese title is asked about again at TMDB, because
# TMDB's translators often add the title days after the film opens. The time of the next
# question is kept in the film's ``extra`` (saved with the cached chart and carried to the next
# chart): three hours after an answer without a title, so a new title reaches the page within
# hours while a film that never gets one costs at most eight small lookups a day; half an hour
# after a request that failed or that the poster lookup has just made.
LOCALIZED_TITLE_CHECK = "localized_title_check"
LOCALIZED_TITLE_RECHECK = timedelta(hours=3)
LOCALIZED_TITLE_RETRY = timedelta(minutes=30)
# At most this many films are asked about in one pass (two or three requests each); the others
# stay due and are taken by the next passes.
LOCALIZED_TITLES_PER_PASS = 2


def canonical_movie_url(value):
    """Accept a single official movie identity; fragments are presentation only."""
    try:
        parsed = urlsplit(str(value or ""))
        path = unquote(parsed.path).rstrip("/")
        if (parsed.scheme != "https" or parsed.hostname not in {"www.the-numbers.com", "the-numbers.com"}
                or parsed.username or parsed.password or parsed.port not in {None, 443} or parsed.query
                or not re.fullmatch(r"/movie/[A-Za-z0-9_.,'!()\-]+", path)
                or ".." in path):
            return None
        return "https://www.the-numbers.com" + path
    except (TypeError, ValueError):
        return None


def movie_identity(value):
    canonical = canonical_movie_url(value)
    if not canonical:
        return None
    slug = canonical.rsplit("/", 1)[-1]
    match = _SLUG_IDENTITY.fullmatch(slug)
    if not match:
        return None
    title = match[1].replace("-", " ")
    return canonical, title, match[2]


def film_identity(movie):
    """(key, title, year) of a North America chart film, or None for any other film: The Numbers'
    page address with what its slug says, or Trakt's ids with the title and year it gives."""
    identity = movie_identity(movie.chart_url)
    if identity or (movie.extra or {}).get("source") != "trakt":
        return identity
    trakt_id = movie.extra.get("trakt_id")
    key = f"trakt:{trakt_id}" if trakt_id else f"tmdb:{movie.tmdb_id}" if movie.tmdb_id else ""
    return (key, movie.title, str(movie.release_year or "")) if key else None


def _from_the_numbers(movie):
    return movie_identity(movie.chart_url) is not None


_ARTICLES = frozenset({"a", "an", "the"})


def _title_words(value):
    value = unicodedata.normalize("NFKD", str(value or "")).casefold()
    # A slug drops the apostrophe a title is written with: Disneys-Hexed for "Disney’s Hexed".
    return re.findall(r"[a-z0-9]+", re.sub("[’ʼ'`]", "", value))


def title_key(value):
    words = _title_words(value)
    # The Numbers puts a leading article at the end of some URL slugs.
    if words and words[-1] in _ARTICLES:
        words = [words[-1], *words[:-1]]
    return " ".join(words)


def slug_title_keys(title):
    """Every title the words of a slug can stand for, as ``title_key`` writes a title.

    The Numbers files a film under its title without the leading article and puts the article
    after it: at the end of the slug (Cat-in-the-Hat-The), or before the subtitle when the title
    has one (Hunger-Games-The-Sunrise-on-the-Reaping). A slug does not mark where a subtitle
    starts and its last word may be the title's own (Plan-A), so the words as written and each
    later article moved to the front are all accepted."""
    words = _title_words(title)
    keys = {" ".join(words)}
    for index in range(1, len(words)):
        if words[index] in _ARTICLES:
            keys.add(" ".join([words[index], *words[:index], *words[index + 1:]]))
    keys.discard("")
    return keys


def matches_tmdb(movie, item):
    identity = film_identity(movie)
    if not identity or not identity[2] or str(item.get("release_date") or "")[:4] != identity[2]:
        return False
    titles = _title_keys(movie)
    return bool(titles & {
        title_key(item.get("title")), title_key(item.get("original_title")),
    })


# The Numbers opens some titles with the film's presenter in the possessive ("Disney’s Hexed",
# "Tyler Perry’s Duplicity", "Dr. Seuss’ The Grinch") where TMDB lists the film without it: at
# most three words, the last one in the possessive, before the film's own title.
_PRESENTED_TITLE = re.compile(r"((?:[^\s’']+\s+){0,2}[^\s’']+?)(?:[’']s|(?<=s)[’'])\s+(\S.*)")


def presented_title(title):
    """(the presenter, the film's own title) of a title that opens with its presenter in the
    possessive; ("", "") for any other title."""
    match = _PRESENTED_TITLE.fullmatch(" ".join(str(title or "").split()))
    # What is left must read as a title: "Ocean’s 8" keeps its whole name.
    if not match or not re.search(r"[^\W\d_]{3}", match[2]):
        return "", ""
    return match[1], match[2]


def _names(words, wanted):
    return any(words[index:index + len(wanted)] == wanted for index in range(len(words) - len(wanted) + 1))


def _search(plugin, session, auth, query, language, region):
    results = plugin._tmdb_get_json(session, TMDB_SEARCH_URL, auth, {
        "query": query, "include_adult": "false", "language": language, "region": region,
    }).get("results") or []
    return [item for item in results if isinstance(item, dict)]


def find_tmdb_film(plugin, movie, session, auth, language, region):
    """TMDB's entry for a film of the chart, None when no entry is surely that film.

    A film Trakt gives with its TMDB id is read by that id and never searched for.

    A search for the chart's title is answered first by the year-and-title rule of
    ``matches_tmdb``. A film the chart titles with its presenter ("Disney’s Hexed") is "Hexed"
    at TMDB, which that rule refuses. The shorter title alone could be another film of the year
    ("A Dog’s Purpose" is not "Purpose"), so such an entry counts only when one of its production
    companies carries the presenter's name (Walt Disney Animation Studios, Tyler Perry Studios).
    TMDB's search usually answers the chart's title with that entry already; when it does not,
    the film's own title is searched for once. At most two entries are asked for their companies."""
    if not _from_the_numbers(movie) and movie.tmdb_id:
        detail = plugin._tmdb_get_json(session, TMDB_MOVIE_URL.format(movie_id=movie.tmdb_id), auth,
                                       {"language": language})
        return detail if isinstance(detail, dict) and detail.get("id") == movie.tmdb_id else None
    results = _search(plugin, session, auth, movie.title, language, region)
    item = next((item for item in results if matches_tmdb(movie, item)), None)
    identity = movie_identity(movie.chart_url)
    presenter, title = presented_title(movie.title)
    wanted = _title_words(presenter)
    # Trakt names films as TMDB does, so the presenter rule is only for The Numbers' titles.
    if item or not identity or not wanted or title_key(movie.title) not in slug_title_keys(identity[1]):
        return item

    def named(found):
        return [item for item in found
                if item.get("id") and str(item.get("release_date") or "")[:4] == identity[2]
                and title_key(title) in {title_key(item.get("title")), title_key(item.get("original_title"))}]

    for item in (named(results) or named(_search(plugin, session, auth, title, language, region)))[:2]:
        detail = plugin._tmdb_get_json(session, TMDB_MOVIE_URL.format(movie_id=item["id"]), auth,
                                       {"language": "en-US"})
        companies = detail.get("production_companies") if isinstance(detail, dict) else None
        if any(_names(_title_words(company.get("name")), wanted)
               for company in companies or [] if isinstance(company, dict)):
            return item
    return None


def official_poster_url(value, canonical):
    """Only the actual same-film poster path on the publisher's media host."""
    try:
        parsed = urlsplit(str(value or ""))
        path = unquote(parsed.path)
        expected = canonical.rsplit("/", 1)[-1]
        return bool(parsed.scheme == "https" and parsed.hostname == "media.the-numbers.com"
                    and not parsed.username and not parsed.password and parsed.port in {None, 443}
                    and not parsed.query and not parsed.fragment
                    and re.fullmatch(re.escape("/images/movie-posters/" + expected)
                                     + r"\.(?:jpg|jpeg|png|webp)", path, re.I))
    except (TypeError, ValueError):
        return False


def valid_media_url(value, canonical):
    if official_poster_url(value, canonical):
        return True
    try:
        parsed = urlsplit(str(value or ""))
        return bool(parsed.scheme == "https" and parsed.hostname == "image.tmdb.org"
                    and not parsed.username and not parsed.password and parsed.port in {None, 443}
                    and not parsed.query and not parsed.fragment
                    and re.fullmatch(r"/t/p/(?:w\d+|original)/[A-Za-z0-9_-]+\.(?:jpg|png|webp)", parsed.path))
    except (TypeError, ValueError):
        return False


class _MoviePage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.canonicals = []
        self.og_urls = []
        self.headings = []
        self.images = []
        self._heading = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and "canonical" in attrs.get("rel", "").lower().split():
            self.canonicals.append(attrs.get("href", ""))
        if tag == "meta" and attrs.get("property", "").lower() == "og:url":
            self.og_urls.append(attrs.get("content", ""))
        if tag == "h1":
            self._heading = []
        if tag == "img":
            self.images.append((attrs.get("src", ""), attrs.get("alt", "")))

    def handle_data(self, data):
        if self._heading is not None:
            self._heading.append(data)

    def handle_endtag(self, tag):
        if tag == "h1" and self._heading is not None:
            self.headings.append(" ".join(" ".join(self._heading).split()))
            self._heading = None


def page_poster(html_text, requested_url, response_url):
    """Bind response identity, page title and image identity before returning a URL."""
    identity = movie_identity(requested_url)
    if not identity or canonical_movie_url(response_url) != identity[0]:
        return None
    parser = _MoviePage()
    parser.feed(html_text)
    if any(canonical_movie_url(urljoin(identity[0], url)) != identity[0] for url in parser.canonicals):
        return None
    for url in parser.og_urls:
        # Real movie pages carry the site's default homepage og:url. It is not
        # a movie identity; explicit canonical and movie-level OG remain strict.
        if url.rstrip("/") in {"https://www.the-numbers.com", "https://the-numbers.com"}:
            continue
        if canonical_movie_url(urljoin(identity[0], url)) != identity[0]:
            return None
    titles = slug_title_keys(identity[1])
    headings = {f"{title} {identity[2]}" for title in titles}
    if not parser.headings or title_key(_ORIGINAL_TITLE.sub("", parser.headings[0])) not in headings:
        return None
    for source, alt in parser.images:
        source = urljoin(identity[0], source)
        # The publisher's alt text reads "<title> poster".
        alt_key = re.sub(r" poster$", "", title_key(_ORIGINAL_TITLE.sub("", alt)))
        if official_poster_url(source, identity[0]) and alt_key in titles | headings:
            return source
    return None


def reuse_posters(plugin, movies, previous):
    """Keep verified media only, never previous ranks, receipts or chart dates.

    A film is the same one when its source's identity is, or when both charts carry one TMDB id
    (the first chart from Trakt after one saved from The Numbers)."""
    candidates = {}
    for row in previous:
        old = BoxOfficeMovie.from_dict(row)
        identity = film_identity(old)
        if identity:
            for key in {identity[0], f"tmdb:{old.tmdb_id}" if old.tmdb_id else identity[0]}:
                candidates.setdefault(key, []).append(old)
    for movie in movies:
        identity = film_identity(movie)
        if not identity:
            continue
        matches = candidates.get(identity[0]) or candidates.get(f"tmdb:{movie.tmdb_id}") or []
        if len(matches) != 1:
            continue
        old = matches[0]
        same_id = movie.tmdb_id and old.tmdb_id == movie.tmdb_id
        if ((old.release_year and old.release_year != identity[2] and not same_id)
                or not valid_media_url(old.poster_url, identity[0])
                or not plugin._restore_local_poster(old)):
            continue
        for name in ("poster_url", "poster_path", "tmdb_id", "release_year",
                     "localized_title", "localized_language"):
            if not getattr(movie, name):
                setattr(movie, name, getattr(old, name))
        movie.extra = dict(movie.extra or {})
        for name in ("poster_source", "poster_market", "poster_language", LOCALIZED_TITLE_CHECK):
            if name in (old.extra or {}):
                movie.extra[name] = old.extra[name]


def _title_keys(movie):
    identity = film_identity(movie)
    if not identity:
        return set()
    return (slug_title_keys(identity[1]) if _from_the_numbers(movie) else {title_key(identity[1])}) - {""}


def keep_weekend_facts(movies, previous):
    """Carry last week's place, the change on it and the days in release from the saved chart of the
    same weekend to a film whose new chart does not say them: the first chart from Trakt after one
    saved from The Numbers, and later readings of it."""
    saved = [BoxOfficeMovie.from_dict(row) for row in previous if isinstance(row, dict)]
    for movie in movies:
        weekend = (movie.extra or {}).get("chart_weekend")
        same = [old for old in saved if weekend and (old.extra or {}).get("chart_weekend") == weekend and (
            old.tmdb_id == movie.tmdb_id if old.tmdb_id and movie.tmdb_id else _title_keys(old) & _title_keys(movie))]
        if len(same) != 1:
            continue
        old = same[0]
        if not isinstance(movie.extra.get("previous_rank"), int) and old.extra.get("previous_rank"):
            movie.extra["previous_rank"] = old.extra["previous_rank"]
        if not movie.extra.get("weekly_change") and old.extra.get("weekly_change"):
            movie.extra["weekly_change"] = old.extra["weekly_change"]
        movie.weeks = movie.weeks or old.weeks


def _official_fallback(plugin, movie, budget):
    identity = movie_identity(movie.chart_url)
    if not identity:
        return
    with closing(budget.get(identity[0], headers=REQUEST_HEADERS, allow_redirects=False)) as response:
        response.raise_for_status()
        poster = page_poster(response.text, identity[0], response.url)
    if not poster or budget.remaining_seconds() <= 0:
        return
    _download_official_poster(plugin, movie, budget, identity, poster)


def _download_official_poster(plugin, movie, budget, identity, poster):
    # There is deliberately no guessed poster URL and no cross-host redirect.
    response = budget.get(poster, headers=IMAGE_HEADERS, stream=True, allow_redirects=False)
    with closing(response):
        if response.status_code != 200 or not official_poster_url(response.url, identity[0]):
            return
        data = read_limited_response_bytes(response, max_bytes=JPEG_POSTER_LIMITS.max_bytes)
        limits = JPEG_POSTER_LIMITS if data.startswith(b"\xff\xd8") else POSTER_LIMITS
        with safe_open_image(data, limits=limits, draft_size=SAVED_POSTER_SIZE) as image:
            width, height = image.size
            if width < 120 or height < 180 or not 0.45 <= width / height <= 0.85:
                return
            path = plugin._poster_store().save(poster, image, protected_urls=plugin._protected_poster_urls())
    movie.poster_url, movie.poster_path = poster, str(path)
    movie.release_year = identity[2]
    movie.extra.update(poster_source="the_numbers", poster_market="US", poster_language="en")


def complete_posters(plugin, movies, settings, device_config, budget):
    """Fair missing-only repair under the caller's deadline; no chart requests."""
    plugin._poster_movies = movies
    missing = []
    for movie in movies:
        movie.extra = dict(movie.extra or {})
        identity = film_identity(movie)
        if not identity:
            continue
        if movie.poster_url and not valid_media_url(movie.poster_url, identity[0]):
            movie.poster_url = ""
        if not plugin._restore_local_poster(movie):
            missing.append(movie)

    def attempt(movie):
        value = movie.extra.get("poster_attempt", 0)
        return value if type(value) is int and value >= 0 else 0

    sequence = max((attempt(movie) for movie in movies), default=0)
    searched = []
    for movie in sorted(missing, key=lambda item: (attempt(item), item.rank)):
        if budget.remaining_seconds() <= 0:
            break
        sequence += 1
        movie.extra["poster_attempt"] = sequence
        try:
            identity = film_identity(movie)
            if official_poster_url(movie.poster_url, identity[0]):
                _download_official_poster(plugin, movie, budget, identity, movie.poster_url)
            elif movie.poster_url:
                plugin._download_posters([movie], session=budget)
            elif not movie.tmdb_id or not _from_the_numbers(movie):
                # Prefer a correctly identified TMDb poster, then the chart publisher.
                searched.append(movie)
                plugin._enrich_with_tmdb([movie], settings, device_config, session=budget)
                plugin._download_posters([movie], session=budget)
            if not movie.poster_path and budget.remaining_seconds() > 0:
                _official_fallback(plugin, movie, budget)
        except TaskDeadlineExceeded:
            break
        except TaskCancelled:
            raise
        except Exception as error:
            logger.warning("North America poster repair deferred. | rank=%s error=%s", movie.rank, type(error).__name__)
    refresh_localized_titles(plugin, movies, settings, device_config, budget, just_searched=searched)


def _awaiting_localized_title(plugin, movies, settings, device_config):
    """The chart films that would show a Chinese title and have none; none without a TMDB key."""
    if (not plugin._truthy(settings.get("showLocalizedTitles"), True)
            or not plugin._tmdb_auth(settings, device_config)):
        return []
    return [movie for movie in movies
            if film_identity(movie)
            and not plugin._usable_localized_title(movie.localized_title, movie.title)]


def _title_check_time(movie):
    """The recorded time of the film's next title question as text, "" when there is none."""
    mark = (movie.extra or {}).get(LOCALIZED_TITLE_CHECK)
    return str(mark.get("retry_at") or "") if isinstance(mark, dict) else ""


def _next_title_check(plugin, movie, now):
    """When this film may be asked about again, or None when it is due now."""
    retry_at = plugin._parse_datetime(_title_check_time(movie))
    # A time further ahead than one interval (the clock moved back) is not trusted.
    return retry_at if retry_at and now < retry_at <= now + LOCALIZED_TITLE_RECHECK else None


def localized_title_followup(plugin, movies, settings, device_config):
    """The earliest time a film without a Chinese title is due to be asked about again (now for a
    film that is already due), or None when no film waits for one."""
    now = plugin._source_now()
    return min((_next_title_check(plugin, movie, now) or now
                for movie in _awaiting_localized_title(plugin, movies, settings, device_config)), default=None)


def _lookup_localized_title(plugin, movie, budget, auth, language):
    """TMDB's title for the film in ``language``, "" when it has none. A film TMDB has not
    identified yet (its poster came from the chart publisher) is first searched for and matched
    by the same year-and-title rule as the poster lookup."""
    if not movie.tmdb_id:
        item = plugin._search_tmdb_movie(budget, auth, movie, "en-US", "US")
        if not item or not item.get("id"):
            return ""
        movie.tmdb_id = item["id"]
    detail = plugin._tmdb_get_json(budget, TMDB_MOVIE_URL.format(movie_id=movie.tmdb_id), auth,
                                   {"language": language})
    return (plugin._usable_localized_title(detail.get("title"), movie.title)
            or plugin._localized_title_from_alternatives(movie, budget, auth, language))


def refresh_localized_titles(plugin, movies, settings, device_config, budget, *, just_searched=()):
    """Ask TMDB again for the Chinese title of films that still have none, after the posters and
    within what is left of the caller's budget. Each film is asked about at most once per
    interval and at most ``LOCALIZED_TITLES_PER_PASS`` films per pass, the longest-waiting first;
    a film with a title costs nothing. ``just_searched`` are the films the poster lookup asked
    TMDB about in this pass: their title was part of that lookup, so they wait for a later pass.
    Optional: a failed request leaves the film as it was, to be asked about again later."""
    waiting = _awaiting_localized_title(plugin, movies, settings, device_config)
    if not waiting:
        return
    auth = plugin._tmdb_auth(settings, device_config)
    language = str(settings.get("localizedLanguage") or "zh-CN").strip() or "zh-CN"
    now = plugin._source_now()

    def wait(movie, interval):
        movie.extra = {**(movie.extra or {}), LOCALIZED_TITLE_CHECK: {"retry_at": (now + interval).isoformat()}}

    due = []
    for movie in waiting:
        if any(movie is other for other in just_searched):
            if movie.tmdb_id:
                wait(movie, LOCALIZED_TITLE_RETRY)
        elif _next_title_check(plugin, movie, now) is None:
            due.append(movie)
    # A film never asked about comes first, then the one whose last question is oldest.
    due.sort(key=lambda movie: (_title_check_time(movie), movie.rank))
    for movie in due[:LOCALIZED_TITLES_PER_PASS]:
        if budget.remaining_seconds() <= 0:
            break
        # Recorded before asking: whatever the request does, the film is not asked about again
        # until the short retry interval has passed.
        wait(movie, LOCALIZED_TITLE_RETRY)
        try:
            title = _lookup_localized_title(plugin, movie, budget, auth, language)
        except TaskDeadlineExceeded:
            break
        except TaskCancelled:
            raise
        except Exception as error:
            logger.warning("North America Chinese title lookup deferred. | rank=%s error=%s",
                           movie.rank, type(error).__name__)
            continue
        if title:
            movie.localized_title, movie.localized_language = title, language
            movie.extra.pop(LOCALIZED_TITLE_CHECK, None)
            logger.info("North America Chinese title found. | rank=%s", movie.rank)
        else:
            wait(movie, LOCALIZED_TITLE_RECHECK)
