"""即将上映 · 最受期待: Maoyan's most-expected films for the two-market page's mainland column.

One small list (under 1 KB) read with the chart's own request budget and headers, at most once in
UPCOMING_FRESH; the films with the most 想看 are kept with the cached chart, their posters in the
plugin's retained poster store. The page shows them in turn with the chart's last two rows.
"""

from __future__ import annotations

from datetime import timedelta
import logging
from pathlib import Path
import re

from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded

logger = logging.getLogger(__name__)

MAOYAN_EXPECTED_URL = "https://m.maoyan.com/ajax/mostExpected"
MAOYAN_EXPECTED_PARAMS = {"ci": 1, "limit": 10, "offset": 0, "token": ""}
CACHE_KEY = "upcoming"
# The strip shows UPCOMING_SHOWN films; a few more are kept so a film that opens leaves no gap.
UPCOMING_SHOWN = 3
UPCOMING_KEPT = 5
# The list moves over days: it is asked for again after UPCOMING_FRESH (also after a failed read,
# so a refusal is not repeated on every refresh) and shown for UPCOMING_USABLE.
UPCOMING_FRESH = timedelta(hours=6)
UPCOMING_USABLE = timedelta(days=4)
# The strip and the chart's last rows take turns, this long each.
TURN_SECONDS = 10 * 60
_POSTER_HOST = re.compile(r"^https://[^/]*\.pipi\.cn/")


def wish_text(count):
    """1412509 -> "141.3万", 2236 -> "2236"; "" without a count."""
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        return ""
    return f"{count / 10000:.1f}万" if count >= 10000 else str(count)


def release_text(value):
    """Maoyan's release line ("12月16日 周三", "2027年2月6日 周六", "2027年 待定"), tidied."""
    return " ".join(str(value or "").split())[:20]


def release_label(value, year):
    """The release day as the strip's narrow line prints it in ``year`` (Beijing's): "12月16日";
    next year's "明年2月6日"; a later year's "2028年2月"; no day yet "明年待定"; "待定" without any."""
    text = release_text(value)
    dated = re.match(r"(?:(\d{4})年)?\s*(?:(\d{1,2})月(?:(\d{1,2})日)?)?", text)
    stated, month, day = dated.groups() if dated else (None, None, None)
    when = int(stated) if stated else year
    prefix = "" if when == year else "明年" if when == year + 1 else f"{when}年"
    if not month:
        return f"{prefix}待定" if stated else (text or "待定")
    if prefix and prefix != "明年":
        return f"{prefix}{int(month)}月"
    return f"{prefix}{int(month)}月" + (f"{int(day)}日" if day else "")


def normalize(payload, poster_url):
    """The most-expected films, most 想看 first: [{"id", "title", "poster_url", "wish", "release"}].
    ``poster_url`` sizes Maoyan's picture link; a picture off Maoyan's own host is left out."""
    rows = payload.get("coming") if isinstance(payload, dict) else None
    films = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        title = " ".join(str(row.get("nm") or "").split())[:40]
        wish = row.get("wish")
        if not title or not isinstance(wish, int) or isinstance(wish, bool) or wish <= 0:
            continue
        picture = poster_url(row.get("img")) or ""
        films.append({"id": str(row.get("id") or ""), "title": title, "wish": wish,
                      "poster_url": picture if _POSTER_HOST.match(picture) else "",
                      "release": release_text(row.get("comingTitle"))})
    films.sort(key=lambda film: film["wish"], reverse=True)
    return films[:UPCOMING_KEPT]


def kept(cache, now, parse_datetime):
    """The kept reading ({"films", "fetched_at", "asked_at"}) when it is still usable, else {}."""
    reading = cache.get(CACHE_KEY) if isinstance(cache, dict) else None
    if not isinstance(reading, dict) or not isinstance(reading.get("films"), list):
        return {}
    fetched = parse_datetime(reading.get("fetched_at"))
    if fetched is None or not timedelta(0) <= now - fetched <= UPCOMING_USABLE:
        return {}
    return reading


def due(cache, now, parse_datetime):
    """Whether the list should be asked for now: never asked, or last asked UPCOMING_FRESH ago."""
    reading = cache.get(CACHE_KEY) if isinstance(cache, dict) else None
    asked = parse_datetime((reading or {}).get("asked_at")) if isinstance(reading, dict) else None
    return asked is None or not timedelta(0) <= now - asked < UPCOMING_FRESH


def refresh(plugin, budget, cache, now, chart_titles=()):
    """The reading to keep with the chart being saved: Maoyan's list when it is due and the budget
    has time for it, else the kept one. Optional: a failed read keeps the old films and records
    that it asked, so the next refreshes leave Maoyan alone until the list is due again."""
    from plugins.box_office_top_movies.box_office_top_movies import MAOYAN_MOVIE_HEADERS, BoxOfficeMovie

    previous = cache.get(CACHE_KEY) if isinstance(cache, dict) else None
    previous = previous if isinstance(previous, dict) else {}
    if not due(cache, now, plugin._parse_datetime) or budget.remaining_seconds() <= 2:
        return previous
    reading = {**previous, "asked_at": now.isoformat()}
    try:
        response = budget.get(MAOYAN_EXPECTED_URL, params=MAOYAN_EXPECTED_PARAMS, headers=MAOYAN_MOVIE_HEADERS,
                              timeout=8)
        response.raise_for_status()
        films = normalize(response.json(), plugin._maoyan_poster_url)
        if not films:
            raise ValueError("Maoyan listed no expected films")
        movies = [BoxOfficeMovie(rank=index, title=film["title"], poster_url=film["poster_url"],
                                 extra={"source": "maoyan_expected", "maoyan_movie_id": film["id"],
                                        "maoyan_wish": film["wish"], "release_text": film["release"]})
                  for index, film in enumerate(films, start=1)]
        plugin._upcoming_films = movies
        if budget.remaining_seconds() > 2:
            plugin._download_posters(shown(movies, chart_titles), session=budget)
        reading = {"asked_at": now.isoformat(), "fetched_at": now.isoformat(),
                   "films": [movie.to_dict() for movie in movies]}
    except TaskDeadlineExceeded:
        pass  # the chart's budget is spent; the kept films stand
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - optional: the chart's rows fill the strip's place.
        logger.info("Maoyan most-expected list unavailable: %s", type(exc).__name__)
    return reading


def films_for_page(plugin, cache, now, *, touch):
    """The kept films as movies for the page, each with its poster file when it is at hand
    (``touch`` marks the files as in use; a cached redraw only looks)."""
    from plugins.box_office_top_movies.box_office_top_movies import BoxOfficeMovie

    reading = kept(cache, now, plugin._parse_datetime)
    movies = []
    for row in (reading.get("films") or [])[:UPCOMING_KEPT]:
        try:
            movie = BoxOfficeMovie.from_dict(row)
        except (TypeError, ValueError):
            continue
        if movie.title:
            movies.append(movie)
    plugin._upcoming_films = movies
    for movie in movies:
        if touch and movie.poster_url:
            plugin._restore_local_poster(movie)
        elif not (movie.poster_path and Path(movie.poster_path).is_file()):
            movie.poster_path = ""
    return movies


def shown(films, chart_titles):
    """The films the strip shows: the kept ones not on the chart already, UPCOMING_SHOWN at most."""
    on_chart = {str(title or "").strip() for title in chart_titles}
    return [film for film in films if film.title not in on_chart][:UPCOMING_SHOWN]


def strip_turn(now):
    """Whether this moment is the strip's turn (the chart's last rows have the other)."""
    return int(now.timestamp()) // TURN_SECONDS % 2 == 1
