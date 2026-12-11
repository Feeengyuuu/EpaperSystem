"""Announced multi-day gaming seasons: Steam's seasonal sales and the Games Done Quick marathons.

Both come from their organiser's own public pages and need no key: Steamworks' "upcoming events"
documentation names each seasonal sale with its first and last day, and the GDQ donation tracker
lists its events and each event's runs, whose first start and last end are the marathon's span.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from plugins.simple_calendar.game_event_sources import MONTHS, Announcement, SourceBatch, _error_detail
from runtime.refresh_contracts import TaskCancelled

STEAM_SALE = "steam_sale"
GDQ = "gdq"
SERIES = {STEAM_SALE: "Steam 特卖", GDQ: "Games Done Quick"}
SOURCE_FAMILIES = {"steam": (STEAM_SALE,), "gdq": (GDQ,)}
DEFAULT_TIMEZONES = {STEAM_SALE: "America/Los_Angeles", GDQ: "America/New_York"}
STEAM_EVENTS_URL = "https://partner.steamgames.com/doc/marketing/upcoming_events"
GDQ_EVENTS_URL = "https://tracker.gamesdonequick.com/tracker/api/v2/events/"
GDQ_RUNS_URL = "https://tracker.gamesdonequick.com/tracker/api/v2/events/{id}/runs/"
ALLOWED_HOSTS = frozenset({"partner.steamgames.com", "tracker.gamesdonequick.com"})
# The calendar labels each entry with its organiser (STEAM, GDQ), so the titles do not repeat it.
SEASONS = {"winter": "冬季", "spring": "春季", "summer": "夏季", "autumn": "秋季"}
_MONTH = "(?:" + "|".join(MONTHS) + ")"
_DAY = _MONTH + r"\s+\d{1,2},\s+20\d{2}"
# "Winter Sale 2026 | December 17, 2026 - January 4, 2027"; a sale still "TBD" has no dates to read.
SALE_RE = re.compile(r"\b(Winter|Spring|Summer|Autumn)\s+Sale\s+(20\d{2})\s*\|\s*(" + _DAY + r")\s*[-–]\s*(" + _DAY + ")")
SALE_NAME_RE = re.compile(r"\b(?:Winter|Spring|Summer|Autumn)\s+Sale\s+20\d{2}\b")
# The two yearly marathons; the tracker also lists charity side events under other names.
MARATHON_RE = re.compile(r"(Awesome|Summer) Games Done Quick (20\d{2})")
MAX_SALE_DAYS = 31
MAX_MARATHON_DAYS = 10
MAX_MARATHONS = 2
# A marathon stays listed for this long after its start, so its last days keep their marks.
MARATHON_KEPT_DAYS = 12


@dataclass(frozen=True)
class SpanAnnouncement(Announcement):
    """An announcement of something that runs for days: its last day, or the moment it closes."""

    end_date: date | None = None
    ends_at: datetime | None = None


def valid_source_url(url):
    """Only the two organisers' public HTTPS origins, redirects included."""
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "https" and parsed.hostname in ALLOWED_HOSTS and not parsed.username
                and not parsed.password and parsed.port in (None, 443))
    except ValueError:
        return False


def _long_date(text):
    month, day, year = re.fullmatch(r"(\w+)\s+(\d{1,2}),\s+(20\d{2})", text.strip()).groups()
    return date(int(year), MONTHS.index(month) + 1, int(day))


def parse_steam_sales(html, url=STEAM_EVENTS_URL):
    """Each dated seasonal sale on Steamworks' upcoming-events page, with its first and last day."""
    text = " ".join(BeautifulSoup(html, "html.parser").get_text(" ", strip=True).split())
    if not SALE_NAME_RE.search(text):
        raise ValueError("Steam sale schedule structure unavailable")
    sales = []
    for season, year, first, last in SALE_RE.findall(text):
        try:
            start, end = _long_date(first), _long_date(last)
        except ValueError:
            continue
        if not start <= end <= start + timedelta(days=MAX_SALE_DAYS):
            continue
        sales.append(SpanAnnouncement(
            STEAM_SALE, f"{SEASONS[season.lower()]}特卖", start, None, "steam", url,
            authority=3, external_id=f"steam-{season.lower()}-sale-{year}",
            event_timezone=DEFAULT_TIMEZONES[STEAM_SALE], end_date=end))
    return sales


def _aware(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _rows(text):
    payload = json.loads(text)
    rows = payload.get("results") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise ValueError("GDQ tracker list structure unavailable")
    return [row for row in rows if isinstance(row, dict)]


def upcoming_marathons(text, now):
    """The tracker's coming (or running) AGDQ / SGDQ events, soonest first: (id, short title, start)."""
    found = []
    for row in _rows(text):
        match = MARATHON_RE.fullmatch(str(row.get("name") or "").strip())
        start = _aware(row.get("datetime"))
        if not match or start is None or type(row.get("id")) is not int or row.get("draft"):
            continue
        if start < now - timedelta(days=MARATHON_KEPT_DAYS):
            continue
        found.append((row["id"], f"{match[1][0]}GDQ {match[2]}", start))
    return sorted(found, key=lambda item: item[2])[:MAX_MARATHONS]


def marathon_span(text, announced):
    """(first start, last end) of an event's runs, when they bear out its announced start."""
    starts = [stamp for stamp in (_aware(row.get("starttime")) for row in _rows(text)) if stamp]
    ends = [stamp for stamp in (_aware(row.get("endtime")) for row in _rows(text)) if stamp]
    if not starts or not ends:
        raise ValueError("GDQ schedule has no timed runs")
    start, end = min(starts), max(ends)
    if abs(start - announced) > timedelta(days=1) or not start < end <= start + timedelta(days=MAX_MARATHON_DAYS):
        raise ValueError("GDQ schedule does not match its event")
    return start, end


def _marathon(event_id, title, start, end, url):
    zone = ZoneInfo(DEFAULT_TIMEZONES[GDQ])
    return SpanAnnouncement(
        GDQ, title, start.astimezone(zone).date(), start, "gdq", url, authority=3,
        external_id=f"gdq-event-{event_id}", event_timezone=DEFAULT_TIMEZONES[GDQ], ends_at=end)


def fetch_source(source_id, fetch_text, known_urls, now):
    """Read one organiser's schedule; a page that cannot be read is an error, never an empty year."""
    events, errors, details = [], [], []

    def failed(url, exc):
        errors.append(f"{urlsplit(url).hostname}: {type(exc).__name__}")
        details.append(_error_detail(url, exc))

    if source_id == "steam":
        try:
            events = parse_steam_sales(fetch_text(STEAM_EVENTS_URL))
        except TaskCancelled:
            raise
        except Exception as exc:
            failed(STEAM_EVENTS_URL, exc)
        return SourceBatch(events, errors, details)
    try:
        marathons = upcoming_marathons(fetch_text(GDQ_EVENTS_URL), now)
    except TaskCancelled:
        raise
    except Exception as exc:
        failed(GDQ_EVENTS_URL, exc)
        return SourceBatch(events, errors, details)
    for event_id, title, start in marathons:
        url = GDQ_RUNS_URL.format(id=event_id)
        try:
            first, last = marathon_span(fetch_text(url), start)
        except TaskCancelled:
            raise
        except Exception as exc:
            # An event announced before its schedule (the runs answer 404 until then) or one whose
            # schedule cannot be read is not listed with a guessed length; one already on the
            # calendar keeps its record and turns pending.
            if now <= start + timedelta(days=MARATHON_KEPT_DAYS) and url in known_urls:
                failed(url, exc)
            continue
        events.append(_marathon(event_id, title, first, last, url))
    return SourceBatch(events, errors, details)
