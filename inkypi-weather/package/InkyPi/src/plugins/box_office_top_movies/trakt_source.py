"""North America's weekend box office from Trakt's API.

``GET /movies/boxoffice`` returns "the top 10 grossing movies in the U.S. box office last weekend",
"updated every Monday morning": the films in rank order, each with its weekend gross. The answer
names no weekend, no running total and no cinema count. What the page adds is worked out here, and
only where it can be supported: the weekend's date from the day the chart was read and the last one
kept, days in release from the film's release date, last week's rank and the change on last week's
gross from the previous weekend's chart, which is kept on the frame for that.

Documentation: https://developer.trakt.tv (a free application's Client ID is the key).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import logging
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from runtime.long_task_executor import task_context_or_default
from runtime.refresh_contracts import TaskContext, TaskDeadlineExceeded
from utils.atomic_file import atomic_write_json
from utils.http_client import HttpStatusError, create_single_attempt_http_client

logger = logging.getLogger(__name__)

SOURCE_LABEL = "Trakt"
# The North America charts a page can hold: Trakt's, and one saved from The Numbers before it
# closed its charts to programs in 2026-12.
NORTH_AMERICA_LABELS = (SOURCE_LABEL, "The Numbers")
CLIENT_ID_KEY = "TRAKT_CLIENT_ID"
CHART_URL = "https://api.trakt.tv/movies/boxoffice"
USER_AGENT = "InkyPi BoxOfficeTopMovies/1.0 (+https://github.com/fatihak/InkyPi/)"
FETCH_SECONDS = 20
MAX_RESPONSE_BYTES = 1024 * 1024
# How long a refused request (HTTP 429) keeps the next one away when Trakt does not say, and the
# longest wait taken from its Retry-After.
DEFAULT_WAIT = timedelta(hours=1)
LONGEST_WAIT = timedelta(hours=24)
# Trakt's weekends are the U.S. ones, Friday to Sunday.
EASTERN = ZoneInfo("America/New_York")
WEEK = timedelta(days=7)
KEPT_WEEKENDS = 8
MAX_HISTORY_BYTES = 256 * 1024
# A chart is the kept one again, at most with its estimates corrected, when nearly all its films
# are the same and none of their grosses moved further than this.
SAME_CHART_FILMS = 0.8
SAME_CHART_GROSS = 0.1
# A release this many days before the weekend's Friday (a Wednesday opening) still opened with it.
OPENING_LEAD_DAYS = 2
LONGEST_RUN_DAYS = 366
MIN_VOTES = 20
CERTIFICATIONS = frozenset({"G", "PG", "PG-13", "R", "NC-17"})
GENRES = {
    "action": "动作", "adventure": "冒险", "animation": "动画", "anime": "动漫", "biography": "传记",
    "children": "儿童", "comedy": "喜剧", "crime": "犯罪", "documentary": "纪录片", "drama": "剧情",
    "family": "家庭", "fantasy": "奇幻", "history": "历史", "holiday": "节日", "horror": "恐怖",
    "music": "音乐", "musical": "歌舞", "mystery": "悬疑", "romance": "爱情", "science-fiction": "科幻",
    "superhero": "超级英雄", "suspense": "悬念", "thriller": "惊悚", "war": "战争", "western": "西部",
}


class TraktError(RuntimeError):
    """Trakt gave no usable chart. The message never carries the key."""


class TraktClientIdMissing(TraktError):
    """No Client ID is stored on the frame, so there is no source to ask."""

    def __init__(self):
        super().__init__(f"North America's box office needs a Trakt Client ID ({CLIENT_ID_KEY} on the API Keys page); "
                         "the saved chart stays")


class TraktClientIdRefused(TraktError):
    """Trakt does not accept the stored Client ID; asking again with the same one cannot help."""


class TraktRateLimited(TraktError):
    def __init__(self, wait):
        super().__init__("Trakt asked to wait before the next request")
        self.wait = wait


def fetch_chart(client_id, now):
    """The chart as Trakt sends it (a list). One request, bounded in time and size; the key goes in
    its header only, and a redirect is not followed so it reaches no other host."""
    if not re.fullmatch(r"[\x21-\x7e]{1,200}", str(client_id or "")):
        raise TraktClientIdRefused(f"the stored {CLIENT_ID_KEY} is not a Client ID")
    parent = task_context_or_default(FETCH_SECONDS)
    context = TaskContext(parent.cancel_event, min(parent.deadline_monotonic, parent.clock() + FETCH_SECONDS),
                          parent.clock)
    retry_after = []

    def note_headers(response, **_kwargs):
        retry_after.append(response.headers.get("Retry-After"))

    try:
        with create_single_attempt_http_client() as client:
            return client.request_json(
                "GET", CHART_URL, context=context, max_bytes=MAX_RESPONSE_BYTES, timeout=(5, 12),
                params={"extended": "full"}, allow_redirects=False, hooks={"response": note_headers},
                headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT,
                         "trakt-api-version": "2", "trakt-api-key": client_id},
            ).data
    except TaskDeadlineExceeded as error:
        parent.raise_if_cancelled()
        raise TraktError("Trakt did not answer in time") from error
    except HttpStatusError as error:
        if error.status == 429:
            raise TraktRateLimited(retry_wait(retry_after[-1] if retry_after else None, now)) from error
        if error.status in (401, 403):
            raise TraktClientIdRefused(f"Trakt refused the stored {CLIENT_ID_KEY} (HTTP {error.status})") from error
        raise TraktError(f"Trakt answered HTTP {error.status}") from error


def retry_wait(value, now):
    """The wait a Retry-After header asks for (seconds or a date), within LONGEST_WAIT."""
    text = str(value or "").strip()
    try:
        wait = timedelta(seconds=int(text)) if text.isdigit() else parsedate_to_datetime(text) - now
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_WAIT
    return min(max(wait, timedelta(0)), LONGEST_WAIT)


def _whole(value, least=1, most=None):
    """``value`` when it is a whole number in range, else None (Trakt sends 0 or null for unknown)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    value = int(value)
    return value if value >= least and (most is None or value <= most) else None


def _released(value):
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def read_films(payload):
    """The chart's films as plain facts, in its order. A row without a title or without any id is
    left out and the others keep their places; without a leader and its gross there is no chart."""
    films, seen = [], set()
    for rank, row in enumerate(payload if isinstance(payload, list) else [], start=1):
        movie = row.get("movie") if isinstance(row, dict) else None
        title = " ".join(str(movie.get("title") or "").split()) if isinstance(movie, dict) else ""
        if not title:
            continue
        ids = movie.get("ids") if isinstance(movie.get("ids"), dict) else {}
        trakt, tmdb = _whole(ids.get("trakt")), _whole(ids.get("tmdb"))
        if trakt is None and tmdb is None or (trakt, tmdb) in seen:
            continue
        seen.add((trakt, tmdb))
        slug = str(ids.get("slug") or "")
        rating, votes = movie.get("rating"), _whole(movie.get("votes"), MIN_VOTES)
        rated = votes and isinstance(rating, (int, float)) and not isinstance(rating, bool) and 0 < rating <= 10
        genres = movie.get("genres") if isinstance(movie.get("genres"), list) else []
        certification = str(movie.get("certification") or "").strip().upper()
        films.append({
            "rank": rank, "title": title, "gross": _whole(row.get("revenue")), "trakt": trakt, "tmdb": tmdb,
            "country": str(movie.get("country") or "").strip().lower(),
            "slug": slug if re.fullmatch(r"[a-z0-9-]{1,200}", slug) else "",
            "year": _whole(movie.get("year"), 1880, 2200), "released": _released(movie.get("released")),
            "runtime": _whole(movie.get("runtime"), 30, 400),
            "genres": [GENRES[name] for name in genres if isinstance(name, str) and name in GENRES][:3],
            "certification": certification if certification in CERTIFICATIONS else "",
            "rating": f"{rating:.1f}" if rated else "",
        })
    if not films or films[0]["rank"] != 1 or not films[0]["gross"]:
        raise TraktError("Trakt's answer held no leading film with its weekend gross")
    return films


def last_finished_weekend(now):
    """The Friday of the last weekend that is over in the U.S."""
    today = now.astimezone(EASTERN).date()
    return today - timedelta(days=today.weekday() + 3)


def _same_film(film, kept):
    if film["trakt"] is not None and kept.get("trakt") is not None:
        return film["trakt"] == kept["trakt"]
    return film["tmdb"] is not None and film["tmdb"] == kept.get("tmdb")


def _kept_film(film, films):
    return next((kept for kept in films if _same_film(film, kept)), None)


def _same_chart(films, kept):
    pairs = [(film, _kept_film(film, kept)) for film in films]
    pairs = [(film, old) for film, old in pairs if old is not None]
    return bool(pairs) and len(pairs) >= SAME_CHART_FILMS * max(len(films), len(kept)) and all(
        abs((film["gross"] or 0) - (_whole(old.get("gross")) or 0)) <= SAME_CHART_GROSS * (_whole(old.get("gross")) or 0)
        for film, old in pairs)


def chart_weekend(films, history, now):
    """The Friday of the weekend this chart is for, or None when that cannot be told.

    Trakt replaces the chart around Monday morning, at an hour it does not name. A chart that is
    still the kept one is for the kept weekend. A different chart is for the last finished weekend,
    except on a Sunday (it may already be for the weekend that is ending) and on a Monday without
    the weekend before it at hand (it may still be last week's)."""
    latest = last_finished_weekend(now)
    kept, kept_films = history.newest()
    if kept is not None and _same_chart(films, kept_films):
        return kept
    weekday = now.astimezone(EASTERN).weekday()
    if weekday == 6 or weekday == 0 and (kept is None or kept < latest - WEEK):
        return None
    return latest


class WeekendHistory:
    """The last weekends' charts in one small JSON file, with the time Trakt may be asked again."""

    def __init__(self, path, now):
        self.path = Path(path)
        self.now = now.astimezone(timezone.utc)
        self.weekends = {}
        self.retry_at = None
        try:
            if self.path.is_symlink() or self.path.stat().st_size > MAX_HISTORY_BYTES:
                return
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        try:
            retry_at = datetime.fromisoformat(str(data.get("retry_at")))
        except ValueError:
            retry_at = None
        # A time further ahead than one wait can set comes from a wrong clock: it is dropped.
        if retry_at is not None and retry_at.tzinfo and self.now < retry_at <= self.now + LONGEST_WAIT:
            self.retry_at = retry_at
        latest = last_finished_weekend(self.now)
        for entry in data.get("weekends") if isinstance(data.get("weekends"), list) else []:
            friday = _released(entry.get("weekend")) if isinstance(entry, dict) else None
            films = entry.get("films") if friday and friday.weekday() == 4 and friday <= latest else None
            if isinstance(films, list) and films and all(isinstance(film, dict) for film in films):
                self.weekends[friday] = films

    def newest(self):
        friday = max(self.weekends, default=None)
        return friday, self.weekends.get(friday, [])

    def raise_if_waiting(self):
        if self.retry_at is not None:
            raise TraktRateLimited(self.retry_at - self.now)

    def wait(self, wait):
        self.retry_at = self.now + wait
        self._save()

    def keep(self, friday, films):
        self.weekends[friday] = [{key: film[key] for key in ("rank", "title", "trakt", "tmdb", "gross")}
                                 for film in films]
        for old in sorted(self.weekends)[:-KEPT_WEEKENDS]:
            del self.weekends[old]
        self._save()

    def _save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.path, {
                "version": 1, "retry_at": self.retry_at.isoformat() if self.retry_at else None,
                "weekends": [{"weekend": friday.isoformat(), "films": self.weekends[friday]}
                             for friday in sorted(self.weekends)]})
        except (OSError, ValueError) as error:
            logger.warning("The weekend chart could not be kept for next week (%s)", type(error).__name__)


def _opened_with(film, friday):
    """Whether the film's release falls on this weekend's own opening."""
    return film["released"] is not None and -OPENING_LEAD_DAYS <= (film["released"] - friday).days <= 2


def _movement(film, friday, history):
    """Last week's rank and the change on last week's gross, from the chart of the weekend just
    before; "new" for a film whose own release date falls on this weekend."""
    before = _kept_film(film, history.weekends.get(friday - WEEK, []))
    if before is not None:
        movement = {"previous_rank": before["rank"]} if _whole(before.get("rank")) else {}
        if film["gross"] and _whole(before.get("gross")):
            movement["weekly_change"] = f"{round((film['gross'] / before['gross'] - 1) * 100):+,d}%"
        return movement
    return {"previous_rank": "new"} if _opened_with(film, friday) else {}


def chart_facts(films, history, now):
    """Each film's fields for the page (``BoxOfficeMovie`` arguments), the weekend's chart kept."""
    friday = chart_weekend(films, history, now)
    if friday is not None:
        history.keep(friday, films)
    grosses = [film["gross"] for film in films]
    top = sum(grosses) if len(films) == 10 and all(grosses) else 0
    rows = []
    for film in films:
        extra = {"source": "trakt", "trakt_id": film["trakt"]}
        for key in ("runtime", "certification", "rating"):
            if film[key]:
                extra[key] = film[key]
        if film["genres"]:
            extra["genres"] = "/".join(film["genres"])
        if film["released"]:
            extra["released"] = film["released"].isoformat()
        if top:
            extra["top10_share"] = f"{film['gross'] / top * 100:.1f}%"
        days = ""
        if friday is not None:
            extra["chart_weekend"] = friday.isoformat()
            extra.update(_movement(film, friday, history))
            # ``released`` is the date in the film's own country: a foreign film's run in the U.S. is
            # known only when it opened there on the same weekend, and then counts from its Friday.
            opened = film["released"]
            if opened and film["country"] != "us":
                opened = max(opened, friday) if _opened_with(film, friday) else None
            if opened:
                run = (friday + timedelta(days=3) - opened).days
                days = str(run) if 1 <= run <= LONGEST_RUN_DAYS else ""
        rows.append({
            "rank": film["rank"], "title": film["title"], "weeks": days, "tmdb_id": film["tmdb"],
            "weekend_gross": f"${film['gross']:,}" if film["gross"] else "",
            "release_year": str(film["year"] or ""),
            "chart_url": f"https://trakt.tv/movies/{film['slug']}" if film["slug"] else "", "extra": extra,
        })
    return rows
