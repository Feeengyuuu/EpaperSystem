from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import requests

from runtime.long_task_executor import current_task_context
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
from utils.http_client import HttpClient, HttpClientError, create_single_attempt_http_client, get_http_client, get_http_session


logger = logging.getLogger(__name__)
LAUNCHES_URL = "https://ll.thespacedevs.com/2.3.0/launches/upcoming/"
# Launch Library 2's coming spaceflight events (spacewalks, dockings, flybys) and the latest launch
# results. Its anonymous limit is 15 requests an hour, so these two are fetched every few hours.
EVENTS_URL = "https://ll.thespacedevs.com/2.3.0/events/upcoming/"
PREVIOUS_URL = "https://ll.thespacedevs.com/2.3.0/launches/previous/"
EVENT_LABELS = {
    "eva": "SPACEWALK", "docking": "DOCKING", "undocking": "UNDOCKING", "berthing": "BERTHING",
    "unberthing": "UNBERTHING", "flyby": "FLYBY", "orbital insertion": "ORBIT INSERTION",
    "spacecraft landing": "LANDING", "moon landing": "MOON LANDING", "spacecraft capture": "CAPTURE",
    "spacecraft release": "RELEASE", "static fire": "STATIC FIRE", "celestial event": "SKY EVENT",
}
# Events dated only to the month or year cannot stand at a time on the timeline.
EVENT_PRECISIONS = {"second", "minute", "hour", "day"}
EVENT_HORIZON = timedelta(days=21)
# Launch Library's final launch states and how the page marks them.
LAUNCH_RESULTS = {3: "success", 4: "failure", 7: "partial"}
MARKETS_URL = "https://gamma-api.polymarket.com/events"
MARKET_DETAIL_URL = "https://gamma-api.polymarket.com/markets"
# The busiest events are listed without their markets (about 5 KB an event; with them the same
# listing ran to 20 MB when the night's NBA games each carried 500 prop markets). Only the events
# the page shows are then read: a game through its match-winner market, which shares the event's
# slug (about 7 KB), anything else whole (30 KB for a Fed decision, 500 KB for an election field).
MARKET_LIST_EVENTS = 12
MARKET_LIST_MAX_BYTES = 256 * 1024
GAME_MARKET_MAX_BYTES = 64 * 1024
MARKET_EVENT_MAX_BYTES = 768 * 1024
MARKET_SLUG = re.compile(r"[a-z0-9][a-z0-9\-]{1,119}")
MARKET_EVENT_ID = re.compile(r"\d{1,12}")
# The Spaceflight News API: recent spaceflight stories from NASA, ESA, SpaceNews, NASASpaceflight and
# others. NASA's daily APOD posts are pictures, not news, and a story older than NEWS_MAX_AGE is stale.
NEWS_URL = "https://api.spaceflightnewsapi.net/v4/articles/"
NEWS_MAX_AGE = timedelta(days=3)
REQUEST_TIMEOUT = (4, 18)
LAUNCH_GRACE = timedelta(hours=6)
LAUNCH_FETCH_SECONDS = 18
LAUNCH_MAX_BYTES = 1024 * 1024
USER_AGENT = "InkyPi OrbitalSignal/1.0"
# Team logos for the leagues whose Polymarket logos are lettered tiles, with ESPN's codes
# where they differ from Polymarket's abbreviations.
ESPN_TEAM_LOGO = "https://a.espncdn.com/i/teamlogos/{league}/500/{code}.png"
ESPN_LOGO_LEAGUES = {"nba", "nfl"}
ESPN_CODES = {
    "nba": {"was": "wsh", "nop": "no", "sas": "sa", "gsw": "gs", "nyk": "ny", "uta": "utah"},
    "nfl": {"was": "wsh"},
}


def _utc(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return _utc(parsed)


def _text(value, default=""):
    return value.strip() if isinstance(value, str) and value.strip() else default


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _upload_url(value):
    """A Polymarket upload's URL with bare characters (team names carry spaces) percent-encoded."""
    return quote(_text(value), safe=":/?#[]@!$&'()*+,;=%~")


def _http_image_url(value):
    text = _text(value)
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError:
        return ""
    if (
        parsed.scheme.casefold() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port is not None and not 1 <= port <= 65535
    ):
        return ""
    return text


def _license_name(value):
    if isinstance(value, dict):
        return _text(value.get("name"), _text(value.get("spdx_id")))
    return _text(value)


def _image_metadata(value, source):
    image = _mapping(value)
    image_url = _http_image_url(image.get("image_url"))
    thumbnail_url = _http_image_url(image.get("thumbnail_url"))
    if not image_url and not thumbnail_url:
        return None
    return {
        "image_url": image_url,
        "thumbnail_url": thumbnail_url,
        "image_credit": _text(image.get("credit")),
        "image_license": _license_name(image.get("license")),
        "image_source": source,
    }


def _number(value, default=None):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _json_list(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return []
    return list(value) if isinstance(value, list) else []


def _count(value):
    number = _number(value)
    return int(number) if number is not None and number >= 0 else None


def net_precision(value):
    """How finely Launch Library knows a launch's time: "" to the hour or better, else "day",
    "month", "q1".."q4", "h1"/"h2" or "year". A launch known only to the day still carries a
    clock time in ``net`` (a placeholder, often the window's start), which is not a time to print."""
    name = _text(_mapping(value).get("name")).casefold()
    if name in {"", "second", "minute", "hour"}:
        return ""
    if name in {"day", "month"}:
        return name
    part = re.fullmatch(r"(quarter|half) ([1-4])", name)
    return f"{part.group(1)[0]}{part.group(2)}" if part else "year"


def coarse_date_label(when, precision):
    """The date of a launch whose time is not known, as the page prints it: "FRI 11 DEC" to the
    day, "DEC 2026" to the month, "Q1 2027", "H2 2027" or "2027" beyond; "" for an exact time.
    The date is the one given (UTC): shifting a placeholder time to local time can move the day."""
    precision = str(precision or "").casefold()
    if precision in {"", "second", "minute", "hour"}:
        return ""
    when = _utc(when)
    if precision == "day":
        return f"{when:%a %d %b}".upper()
    if precision == "month":
        return f"{when:%b %Y}".upper()
    if re.fullmatch(r"[qh][1-4]", precision):
        return f"{precision.upper()} {when:%Y}"
    return f"{when:%Y}"


def normalize_launches(payload, now=None, limit=4):
    now_utc = _utc(now or datetime.now(timezone.utc))
    results = payload.get("results") if isinstance(payload, dict) else None
    rows = []
    for raw in results if isinstance(results, list) else []:
        if not isinstance(raw, dict):
            continue
        launch_id = _text(raw.get("id"))
        name = _text(raw.get("name"))
        net = _parse_time(raw.get("net"))
        if not launch_id or not name or net is None:
            continue
        if net < now_utc - LAUNCH_GRACE:
            continue

        status = _mapping(raw.get("status"))
        provider = _mapping(raw.get("launch_service_provider"))
        rocket = _mapping(raw.get("rocket"))
        configuration = _mapping(rocket.get("configuration"))
        mission = _mapping(raw.get("mission"))
        orbit = _mapping(mission.get("orbit"))
        pad = _mapping(raw.get("pad"))
        location = _mapping(pad.get("location"))
        mission_name = _text(mission.get("name"))
        if not mission_name and "|" in name:
            mission_name = name.split("|", 1)[1].strip()
        country = _mapping(pad.get("country")) or _mapping(location.get("country"))
        window_start = _parse_time(raw.get("window_start"))
        window_end = _parse_time(raw.get("window_end"))
        launch_image = _image_metadata(raw.get("image"), "launch")
        launcher_image = _image_metadata(
            configuration.get("image"),
            "launcher_configuration",
        )
        primary_image = launch_image or launcher_image or {}
        fallback_image = launcher_image if launch_image and launcher_image else {}

        rows.append(
            {
                "id": launch_id,
                "name": name,
                "net": net.isoformat(),
                "precision": net_precision(raw.get("net_precision")),
                "status": _text(status.get("abbrev"), "TBD").upper(),
                "provider": _text(provider.get("name"), "Unknown provider"),
                "rocket": _text(
                    configuration.get("full_name"),
                    _text(configuration.get("name"), name.split("|", 1)[0].strip()),
                ),
                "mission": mission_name or name,
                "description": " ".join(_text(mission.get("description")).split())[:420],
                "orbit": _text(orbit.get("abbrev"), _text(orbit.get("name"), "—")),
                "pad": _text(pad.get("name"), "Pad TBD"),
                "location": _text(location.get("name"), "Location TBD"),
                "webcast_live": bool(raw.get("webcast_live", False)),
                "provider_abbrev": _text(provider.get("abbrev")),
                "provider_id": provider.get("id") if type(provider.get("id")) is int else None,
                "mission_type": _text(mission.get("type")),
                "country_code": _text(country.get("alpha_2_code")),
                "window_start": window_start.isoformat() if window_start else "",
                "window_end": window_end.isoformat() if window_end else "",
                "weather_go": _count(raw.get("probability")),
                "provider_launches_year": _count(raw.get("agency_launch_attempt_count_year")),
                "orbital_launches_year": _count(raw.get("orbital_launch_attempt_count_year")),
                "image_url": primary_image.get("image_url", ""),
                "thumbnail_url": primary_image.get("thumbnail_url", ""),
                "image_credit": primary_image.get("image_credit", ""),
                "image_license": primary_image.get("image_license", ""),
                "image_source": primary_image.get("image_source", ""),
                "fallback_image_url": fallback_image.get("image_url", ""),
                "fallback_thumbnail_url": fallback_image.get("thumbnail_url", ""),
                "fallback_image_credit": fallback_image.get("image_credit", ""),
                "fallback_image_license": fallback_image.get("image_license", ""),
                "fallback_image_source": fallback_image.get("image_source", ""),
            }
        )

    rows.sort(key=lambda row: row["net"])
    return rows[: max(0, int(limit))]


def normalize_events(payload, now=None, limit=3):
    """The coming spaceflight events dated to the day or finer within EVENT_HORIZON, soonest first:
    {"id", "name", "type", "label", "date", "precision", "location", "webcast_live"}."""
    now_utc = _utc(now or datetime.now(timezone.utc))
    rows = []
    for raw in _mapping(payload).get("results") or []:
        raw = _mapping(raw)
        name, kind = _text(raw.get("name")), _text(_mapping(raw.get("type")).get("name"))
        when = _parse_time(raw.get("date"))
        precision = _text(_mapping(raw.get("date_precision")).get("name"), "Day").casefold()
        if not name or when is None or precision not in EVENT_PRECISIONS:
            continue
        if not now_utc - timedelta(hours=6) <= when <= now_utc + EVENT_HORIZON:
            continue
        if any(word in kind.casefold() for word in ("press", "conference", "briefing")):
            continue
        rows.append({
            "id": str(raw.get("id") or name)[:80], "name": " ".join(name.split())[:120], "type": kind[:40],
            "label": EVENT_LABELS.get(kind.casefold(), kind.upper()[:18] or "EVENT"), "date": when.isoformat(),
            "precision": precision, "location": " ".join(_text(raw.get("location")).split())[:80],
            "webcast_live": bool(raw.get("webcast_live", False)),
        })
    rows.sort(key=lambda row: row["date"])
    return rows[: max(0, int(limit))]


def normalize_previous(payload, now=None, limit=3):
    """The latest launches that reached a final state, newest first:
    {"id", "rocket", "mission", "net", "result" ("success", "failure" or "partial")}."""
    now_utc = _utc(now or datetime.now(timezone.utc))
    rows = []
    for raw in _mapping(payload).get("results") or []:
        raw = _mapping(raw)
        name, net = _text(raw.get("name")), _parse_time(raw.get("net"))
        status_id = _mapping(raw.get("status")).get("id")
        result = LAUNCH_RESULTS.get(status_id) if type(status_id) is int else None
        if not name or net is None or result is None or net > now_utc + timedelta(minutes=5):
            continue
        rocket, _bar, mission = name.partition("|")
        rows.append({"id": _text(raw.get("id"), name)[:80], "rocket": " ".join(rocket.split())[:60],
                     "mission": " ".join(mission.split())[:80], "net": net.isoformat(), "result": result})
    rows.sort(key=lambda row: row["net"], reverse=True)
    return rows[: max(0, int(limit))]


def fetch_space_events(session=None, now=None):
    session = session or get_http_session()
    response = session.get(
        EVENTS_URL,
        params={"limit": 6, "mode": "list"},
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    response.raise_for_status()
    return normalize_events(response.json(), now=now, limit=3)


def fetch_previous_launches(session=None, now=None):
    session = session or get_http_session()
    response = session.get(
        PREVIOUS_URL,
        params={"limit": 4, "mode": "list"},
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    response.raise_for_status()
    return normalize_previous(response.json(), now=now, limit=3)


def heat_score(volume_24h, change_24h):
    volume = max(0.0, _number(volume_24h, 0.0))
    movement = abs(_number(change_24h, 0.0))
    volume_component = max(0.0, min(70.0, (math.log10(volume + 1) - 3.0) / 4.0 * 70.0))
    movement_component = min(100.0, movement * 1_000.0)
    return int(round(max(0.0, min(100.0, volume_component + movement_component))))


def _category_for_event(event):
    labels = {
        _text(tag.get("label")).casefold()
        for tag in event.get("tags", [])
        if isinstance(tag, dict) and _text(tag.get("label"))
    }
    joined = f"{_text(event.get('title')).casefold()} {' '.join(sorted(labels))}"
    if any(token in joined for token in ("econom", "fed", "interest rate", "finance", "business")):
        return "ECONOMY"
    if any(token in joined for token in ("crypto", "bitcoin", "ethereum")):
        return "CRYPTO"
    if any(token in joined for token in ("sport", "soccer", "football", "esport", "basketball")):
        return "SPORT"
    if any(token in joined for token in ("politic", "election", "government")):
        return "POLITICS"
    if any(token in joined for token in ("tech", "science", "ai")):
        return "TECH"
    return "MARKET"


def _event_teams(event):
    """The two sides of a game market: name, short name, logo and colour.

    NBA and NFL sides take the team's own logo from ESPN (Polymarket's are lettered tiles),
    with Polymarket's kept as the fallback; other leagues keep Polymarket's logos.
    """
    teams = []
    for team in event.get("teams") if isinstance(event.get("teams"), list) else []:
        if not isinstance(team, dict) or not _text(team.get("name")):
            continue
        league = _text(team.get("league")).casefold()
        code = _text(team.get("abbreviation")).casefold()
        logo = _upload_url(team.get("logo"))
        if league in ESPN_LOGO_LEAGUES and code:
            espn = ESPN_TEAM_LOGO.format(league=league, code=ESPN_CODES.get(league, {}).get(code, code))
            logo, fallback = espn, logo
        else:
            fallback = ""
        teams.append({
            "name": _text(team.get("name")),
            "alias": _text(team.get("alias")) or _text(team.get("name")),
            "logo": logo,
            "fallback_logo": fallback,
            "color": _text(team.get("color")),
        })
    return teams[:2] if len(teams) >= 2 else []


def _decided_side(markets):
    """The side a settled match-winner market paid out on, or ""."""
    for raw in markets:
        if not isinstance(raw, dict) or raw.get("sportsMarketType") != "moneyline" or raw.get("closed") is not True:
            continue
        outcomes = [_text(value) for value in _json_list(raw.get("outcomes"))]
        prices = [_number(value) for value in _json_list(raw.get("outcomePrices"))]
        if len(outcomes) == len(prices) and prices:
            best = max(range(len(prices)), key=lambda index: prices[index] or 0)
            if (prices[best] or 0) >= 0.99 and outcomes[best]:
                return outcomes[best]
    return ""


def _market_candidate(raw, now_utc):
    if not isinstance(raw, dict) or raw.get("closed") is True or raw.get("active") is False:
        return None
    market_end = _parse_time(raw.get("endDate"))
    if market_end is not None and market_end < now_utc - timedelta(hours=6):
        return None

    outcomes = [_text(value) for value in _json_list(raw.get("outcomes"))]
    prices = [_number(value) for value in _json_list(raw.get("outcomePrices"))]
    if not outcomes or len(outcomes) != len(prices):
        return None
    if any(not outcome or price is None or not 0 <= price <= 1 for outcome, price in zip(outcomes, prices)):
        return None

    group_label = _text(raw.get("groupItemTitle"))
    normalized_outcomes = [outcome.casefold() for outcome in outcomes]
    raw_change = _number(raw.get("oneDayPriceChange"), 0.0)
    if group_label and "yes" in normalized_outcomes:
        selected_index = normalized_outcomes.index("yes")
        leader = group_label
    else:
        selected_index = max(range(len(prices)), key=prices.__getitem__)
        leader = outcomes[selected_index]
    change = raw_change if selected_index == 0 else -raw_change
    return {
        "leader": leader,
        "probability": prices[selected_index],
        "change_24h": change,
        "question": _text(raw.get("question")),
        # A candidate's own picture (a portrait, a party's mark) when Polymarket gives it one.
        "image": _upload_url(raw.get("image") or raw.get("icon")),
    }


def normalize_market_events(payload, now=None, limit=3):
    now_utc = _utc(now or datetime.now(timezone.utc))
    rows = []
    for event in payload if isinstance(payload, list) else []:
        if not isinstance(event, dict):
            continue
        event_id = _text(event.get("id"))
        title = _text(event.get("title"))
        if not event_id or not title or event.get("closed") is True or event.get("active") is False:
            continue
        event_end = _parse_time(event.get("endDate"))
        if event_end is not None and event_end < now_utc - timedelta(hours=6):
            continue

        event_markets = event.get("markets")
        event_markets = event_markets if isinstance(event_markets, list) else []
        candidates = [
            candidate
            for candidate in (
                _market_candidate(market, now_utc)
                for market in event_markets
            )
            if candidate is not None
        ]
        # A game's leader is its match winner, not whichever player prop is surest.
        teams = _event_teams(event)
        sides = {name.casefold() for team in teams for name in (team["name"], team["alias"])}
        winners = [candidate for candidate in candidates if candidate["leader"].casefold() in sides]
        decided = "" if winners or not sides else _decided_side(event_markets)
        if not candidates and not decided:
            continue
        if decided:
            # The game is over (its match market has settled): its winner, marked final.
            leader = {"leader": decided, "probability": 1.0, "change_24h": 0.0, "question": title}
        else:
            leader = max(winners or candidates, key=lambda item: item["probability"])
        sport = event.get("sport") if isinstance(event.get("sport"), dict) else {}
        volume = max(0.0, _number(event.get("volume24hr"), 0.0))
        liquidity = max(0.0, _number(event.get("liquidity"), 0.0))
        score = heat_score(volume, leader["change_24h"])
        rows.append(
            {
                "id": event_id,
                "title": title,
                "category": _category_for_event(event),
                "leader": leader["leader"],
                "probability": leader["probability"],
                "change_24h": leader["change_24h"],
                "volume_24h": volume,
                "liquidity": liquidity,
                "heat": score,
                "heat_label": "HOT" if score >= 70 else "WARM" if score >= 45 else "CALM",
                "end_date": event_end.isoformat() if event_end is not None else "",
                "question": leader["question"],
                # Polymarket's own marks: each side's team logo, the league's icon and the event's art.
                "teams": teams,
                "final": bool(decided),
                "league": _text(sport.get("name")).upper(),
                "league_icon": _upload_url(sport.get("image")),
                "event_icon": _upload_url(event.get("icon") or event.get("image")),
                # The event's larger art, laid behind the top of its column.
                "event_image": _upload_url(event.get("image") or event.get("icon")),
                # The leading option's own picture; one shared with the whole event says nothing of it.
                "leader_image": "" if (leader.get("image") or "") in {"", _upload_url(event.get("image")),
                                                                       _upload_url(event.get("icon"))} else leader["image"],
            }
        )

    rows.sort(key=lambda row: (-row["volume_24h"], -row["heat"], row["title"].casefold()))
    return rows[: max(0, int(limit))]


def normalize_news(payload, now=None, limit=3):
    """The newest spaceflight stories: their title, the site that ran them, and when."""
    now_utc = _utc(now or datetime.now(timezone.utc))
    rows = []
    for raw in _mapping(payload).get("results") or []:
        raw = _mapping(raw)
        title, site = _text(raw.get("title")), _text(raw.get("news_site"))
        published = _parse_time(raw.get("published_at"))
        if not title or not site or published is None or title.startswith("APOD:"):
            continue
        if not timedelta(0) <= now_utc - published <= NEWS_MAX_AGE:
            continue
        rows.append({"title": " ".join(title.split())[:200], "site": site[:60], "published_at": published.isoformat()})
    rows.sort(key=lambda row: row["published_at"], reverse=True)
    return rows[:limit]


def fetch_space_news(session=None, now=None):
    session = session or get_http_session()
    response = session.get(
        NEWS_URL,
        params={"limit": 20, "ordering": "-published_at"},
        timeout=REQUEST_TIMEOUT,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    response.raise_for_status()
    return normalize_news(response.json(), now=now)


def fetch_launches(session=None, now=None):
    """Share one time budget across the initial GET and at most one transport retry."""
    parent = current_task_context()
    clock = parent.clock if parent else time.monotonic
    started = clock()
    deadline = started + LAUNCH_FETCH_SECONDS
    context = (TaskContext(parent.cancel_event, min(parent.deadline_monotonic, deadline), clock)
               if parent else TaskContext.never_cancelled(deadline_monotonic=deadline, clock=clock))
    context.raise_if_cancelled()
    # The shared session has its own status/connect retries. Avoid stacking attempts
    # against Launch Library's hourly quota, including when it returns HTTP 429.
    with (HttpClient(session=session, max_attempts=1) if session is not None
          else create_single_attempt_http_client()) as client:
        try:
            payload = _launch_request(client, context)
        except TaskDeadlineExceeded as exc:
            if parent:
                parent.raise_if_cancelled()
            # A slow body can expire the local deadline between streamed chunks.
            # Only the launch panel needs to fall back in that case.
            raise TimeoutError("Launch list exceeded its time budget") from exc
    launches = normalize_launches(payload, now=now, limit=4)
    logger.info("Orbital Signal launches received. | rows: %d | elapsed_seconds: %.2f", len(launches), clock() - started)
    return launches


def _launch_request(client, context):
    for attempt in range(2):
        context.raise_if_cancelled()
        remaining = context.remaining_seconds()
        connect = min(3, remaining / 3)
        try:
            return client.request_json(
                "GET", LAUNCHES_URL, context=context, max_bytes=LAUNCH_MAX_BYTES,
                params={"limit": 4, "mode": "normal", "ordering": "net", "hide_recent_previous": "true"},
                timeout=(connect, min(9, remaining - connect)),
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            ).data
        except (HttpClientError, requests.ConnectionError, requests.Timeout) as exc:
            context.raise_if_cancelled()
            # Requests may fail at connect time (wrapped) or while reading the body (direct).
            error = exc.__cause__ if isinstance(exc, HttpClientError) else exc
            if (attempt or context.remaining_seconds() < 2
                    or not isinstance(error, (requests.ConnectionError, requests.Timeout))
                    or isinstance(error, (requests.exceptions.SSLError, requests.exceptions.ProxyError))):
                raise
            logger.info("Orbital Signal launches retry after %s, %.1fs remaining",
                        type(error).__name__, context.remaining_seconds())


def _market_json(client, url, *, max_bytes, params=None):
    return client.request_json("GET", url, max_bytes=max_bytes, timeout=REQUEST_TIMEOUT, params=params,
                               headers={"User-Agent": USER_AGENT, "Accept": "application/json"}).data


def _event_with_markets(client, row):
    """A listed event with the markets its leader is read from, or None when it has no usable id."""
    slug, event_id = _text(row.get("slug")), _text(row.get("id"))
    if _event_teams(row) and MARKET_SLUG.fullmatch(slug):
        # The market listing leaves settled markets out unless asked: a game just over is read again
        # for its settled match market, which names the winner.
        for params in ({"slug": slug}, {"slug": slug, "closed": "true"}):
            markets = _market_json(client, MARKET_DETAIL_URL, max_bytes=GAME_MARKET_MAX_BYTES, params=params)
            if isinstance(markets, list) and markets:
                return {**row, "markets": markets}
    if not MARKET_EVENT_ID.fullmatch(event_id):
        return None
    event = _market_json(client, f"{MARKETS_URL}/{event_id}", max_bytes=MARKET_EVENT_MAX_BYTES)
    return {**row, "markets": event.get("markets")} if isinstance(event, dict) else None


def fetch_market_events(session=None, now=None, limit=3):
    """Polymarket's busiest open events by 24-hour volume, each with its leading outcome.

    Every read is capped. An event that cannot be read (a fault, or a body over its cap) gives its
    place to the next busiest; the listing's own failure is the source's."""
    client = get_http_client() if session is None else HttpClient(session=session)
    listed = _market_json(client, MARKETS_URL, max_bytes=MARKET_LIST_MAX_BYTES, params={
        "active": "true", "closed": "false", "order": "volume24hr", "ascending": "false",
        "limit": MARKET_LIST_EVENTS, "include_markets": "false"})
    listed = [row for row in listed if isinstance(row, dict)] if isinstance(listed, list) else []
    listed.sort(key=lambda row: -max(0.0, _number(row.get("volume24hr"), 0.0)))
    rows = []
    for row in listed:
        if len(rows) >= limit:
            break
        try:
            event = _event_with_markets(client, row)
        except TaskCancelled:
            raise
        except (HttpClientError, ValueError) as error:
            logger.warning("Orbital Signal market event skipped (%s)", type(error).__name__)
            continue
        rows.extend(normalize_market_events([event] if event else [], now=now, limit=1))
    rows.sort(key=lambda row: (-row["volume_24h"], -row["heat"], row["title"].casefold()))
    return rows
