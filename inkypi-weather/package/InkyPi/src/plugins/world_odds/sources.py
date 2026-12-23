"""Bounded keyless Polymarket feeds for 世界赔率榜: the busiest questions about people and events, the
whole history of an outcome's price, and the questions whose odds moved most in a month.

Polymarket's Gamma API lists events by 24-hour volume within a tag; each event's markets are its
outcomes. It also lists every market by its month's move. Prices of money (the Fed, CPI, coins,
stocks) belong to 资金雷达 and sports to the sports page: both are left out here. Every fetcher
returns a small normalised dict.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime
from itertools import pairwise
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from runtime.refresh_contracts import TaskCancelled
from utils.http_client import get_http_client


logger = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")
USER_AGENT = "InkyPi WorldOdds/1.0 (personal e-paper display)"
REQUEST_TIMEOUT = (3, 12)
POLYMARKET_EVENTS = "https://gamma-api.polymarket.com/events"
POLYMARKET_MARKETS = "https://gamma-api.polymarket.com/markets"
PRICE_HISTORY = "https://data-api.polymarket.com/v2/prices-history"
# One point a day; an outcome younger than YOUNG_POINTS days is read every three hours instead.
DAY_SECONDS = 86400
YOUNG_POINTS, YOUNG_BUCKET_SECONDS = 14, 3 * 3600
HISTORY_SPANS = ("max", "1m")
# Polymarket tags in the page's order, with their Chinese names.
CATEGORIES = {"politics": "政治", "geopolitics": "地缘", "tech": "科技", "pop-culture": "文娱"}
# A mover's subject by the first of these tags it carries.
MOVER_KINDS = {"geopolitics": "地缘", "space": "航天", "pandemics": "健康", "fda": "健康", "vaccine": "健康", "tech": "科技",
               "ai": "科技", "movies": "文娱", "music": "文娱", "pop-culture": "文娱", "politics": "政治", "elections": "政治"}
# Money's own questions, sports, the weather and bets on other bets.
OTHER_PAGES_TAGS = frozenset((
    "crypto", "crypto-prices", "token-launch", "pre-market", "fed", "fed-rates", "fomc", "economy", "inflation",
    "stocks", "treasuries", "commodities", "real-estate", "privates", "sports", "soccer", "nfl", "nba", "mlb", "nhl",
    "football", "esports", "climate", "weather-science", "daily-temperature", "parlays", "derivatives"))
OTHER_PAGES = re.compile(r"\bFed\b|\bFOMC\b|\bCPI\b|inflation|recession|interest rate|rate (?:cut|hike)|\bbps\b"
                         r"|treasury yield|rental price|market cap|\bBitcoin\b|\bEthereum\b", re.I)
# Questions nobody needs on the wall: counts of posts, and private lives.
IDLE = re.compile(r"# (?:of )?(?:tweets|posts)|\baffairs?\b|divorc|pregnan|\bdating\b|\bengaged\b", re.I)
# A tag's listing comes without markets (about 6 KB an event); only the events the page shows are
# then read whole, one at a time, since one event's markets can run to 600 KB.
EVENTS_PER_TAG = 12
LIST_MAX_BYTES = 256 * 1024
EVENT_MAX_BYTES = 1024 * 1024
# The busiest events tried for the lead, and each category's tried for its tile, when one fails.
LEAD_TRIES = 2
TILE_TRIES = 3
# The page's tiles: a category without an open question gives its tile to the next busiest of any.
TILES = 4
EVENT_ID = re.compile(r"\d{1,12}")
MAX_OUTCOMES = 5
# An outcome this likely has settled in all but name.
DECIDED = 0.97
# A month's movers: from markets with a real book and trades today, one an event.
MOVERS_LISTED, MOVERS_KEPT = 40, 12
MOVER_MIN_TRADED, MOVER_MIN_LIQUIDITY, MOVER_MIN_24H = 50_000, 5_000, 500
MOVERS_MAX_BYTES = 1024 * 1024
UPLOADS = "polymarket-upload.s3.us-east-2.amazonaws.com"
IMAGE_HOSTS = (UPLOADS, "upload.wikimedia.org", "thumb.wikimedia.org")
# The site's own resizer: it answers for widths of 256, 600 and 1024 only.
SMALL_COPY = "https://polymarket.com/_next/image?url={url}&w=600&q=75"


def local_now(now=None):
    value = now or datetime.now(PACIFIC)
    return value.replace(tzinfo=PACIFIC) if value.tzinfo is None else value.astimezone(PACIFIC)


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]


def _float(value, default=0.0):
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if math.isfinite(parsed) else default


def safe_image_url(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in IMAGE_HOSTS:
        return None
    return url


def small_copy_url(url):
    """Where the site serves an uploaded picture 600 px wide; None for a picture that is not its own."""
    return SMALL_COPY.format(url=quote(url, safe="")) if urlsplit(url).hostname == UPLOADS else None


def safe_copy_url(value):
    url = str(value or "")
    return url if url.startswith(SMALL_COPY.partition("{url}")[0]) else None


def _get(url, context, *, max_bytes, params=None):
    context.raise_if_cancelled()
    response = get_http_client().request_json(
        "GET", url, context=context, timeout=REQUEST_TIMEOUT, max_bytes=max_bytes, params=params,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    context.raise_if_cancelled()
    return response.data


# --- Polymarket ------------------------------------------------------------------------------------

def _array(raw):
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return values if isinstance(values, list) else []


def _prices(market):
    """Keep missing slots until labels and history tokens have been paired by index."""
    return [_float(value, None) for value in _array(market.get("outcomePrices"))]


def _labels(market):
    return [_clean(value, 40) for value in _array(market.get("outcomes"))]


def normalize_polymarket_event(event, category):
    """{"title", "category", "volume_24h", "volume", "liquidity", "open_interest", "ends", "image",
    "outcomes": [{name, chance, change, week}]}.

    A multi-market event's outcomes are its markets (each one's Yes price); a single market's are
    its own outcomes (Yes / No, or the two sides of a match). The likeliest come first. ``change``
    and ``week`` are the moves over a day and a week (None where a move is unknown)."""
    markets = [market for market in event.get("markets") or [] if isinstance(market, dict)
               and not market.get("closed") and market.get("active", True)]
    outcomes = []
    if len(markets) > 1:
        for market in markets:
            prices = _prices(market)
            name = _clean(market.get("groupItemTitle") or market.get("question"), 40)
            if prices and name:
                # A candidate's own picture (a portrait, a party's mark) when the event gives one.
                image = safe_image_url(market.get("image") or market.get("icon"))
                outcomes.append({"name": name, "chance": prices[0], "change": _move(market.get("oneDayPriceChange")),
                                 "week": _move(market.get("oneWeekPriceChange")),
                                 "image": image if image != safe_image_url(event.get("image")) else None,
                                 "token": _token(market, 0), "volume_24h": _float(market.get("volume24hr"))})
    elif markets:
        market = markets[0]
        change, week = _move(market.get("oneDayPriceChange")), _move(market.get("oneWeekPriceChange"))
        for index, (name, chance) in enumerate(zip(_labels(market), _prices(market))):
            outcomes.append({"name": name, "chance": chance,
                             "change": change if index == 0 or change is None else -change,
                             "week": week if index == 0 or week is None else -week,
                             "image": None, "token": _token(market, index),
                             "volume_24h": _float(market.get("volume24hr"))})
    outcomes = [outcome for outcome in outcomes
                if outcome["name"] and outcome["chance"] is not None and 0 <= outcome["chance"] <= 1]
    outcomes.sort(key=lambda outcome: outcome["chance"], reverse=True)
    title = _clean(event.get("title"), 90)
    if not title or not outcomes:
        return None
    return {"id": str(event.get("id") or event.get("slug") or title), "title": title, "category": category,
            "volume_24h": _float(event.get("volume24hr")), "volume": _float(event.get("volume")),
            "liquidity": _float(event.get("liquidity")), "open_interest": _float(event.get("openInterest")),
            "comments": int(_float(event.get("commentCount"))),
            "ends": str(event.get("endDate") or "")[:10], "image": safe_image_url(event.get("image") or event.get("icon")),
            "outcomes": outcomes[:MAX_OUTCOMES]}


def _move(value):
    """A price move as a share (-1..1), or None when the market gives none."""
    move = _float(value, None)
    return move if move is not None and -1 <= move <= 1 else None


def _token(market, index):
    """The CLOB token of a market's ``index``-th outcome (its price history's key), or None."""
    tokens = _array(market.get("clobTokenIds"))
    if len(tokens) <= index:
        return None
    token = str(tokens[index] or "")
    return token if token.isdigit() else None


def _valid_point(stamp, price):
    # The chart formats Unix seconds on its axis. Reject milliseconds and invalid prices.
    return type(stamp) is int and 0 < stamp < 10**10 and valid_chance(price)


def _history_points(token, context, interval, bucket):
    payload = _get(PRICE_HISTORY, context, max_bytes=256 * 1024,
                   params={"token_id": token, "interval": interval, "bucket_seconds": bucket})
    # The latest quote can have resolution_seconds=0. Keep it alongside the regular buckets.
    points = {}
    for row in (payload or {}).get("data") or []:
        if isinstance(row, dict) and _valid_point(row.get("timestamp"), row.get("price")):
            points[row["timestamp"]] = row["price"]
    return [[stamp, points[stamp]] for stamp in sorted(points)]


def fetch_history(token, span, context):
    """An outcome's daily price over ``span`` ("max": since it opened; "1m"): [[unix seconds, chance],
    ...], oldest first. An outcome only days old is read every three hours."""
    points = _history_points(token, context, span, DAY_SECONDS)
    if span == "max" and len(points) < YOUNG_POINTS:
        points = _history_points(token, context, span, YOUNG_BUCKET_SECONDS) or points
    if len(points) < 2:
        raise ValueError("Polymarket returned no price history")
    return {"points": points}


def valid_history(data):
    points = data.get("points") if isinstance(data, dict) else None
    if not isinstance(points, list) or len(points) < 2:
        return False
    if not all(isinstance(pair, list) and len(pair) == 2 and _valid_point(*pair) for pair in points):
        return False
    return points[0][0] < points[-1][0] and all(a[0] <= b[0] for a, b in pairwise(points))


def _isolated(label, fetch):
    """``fetch()``, or None when it fails: one tag's or one event's fault leaves the rest of the
    board standing. Cancellation (and the source's own deadline) still ends the walk."""
    try:
        return fetch()
    except TaskCancelled:
        raise
    except Exception as error:  # a provider fault costs only this part of the board
        logger.warning("Polymarket %s skipped (%s)", label, type(error).__name__)
        return None


def _list_tag(tag, context):
    """A tag's busiest open events by 24-hour volume, without their markets."""
    payload = _get(POLYMARKET_EVENTS, context, max_bytes=LIST_MAX_BYTES,
                   params={"tag_slug": tag, "order": "volume24hr", "ascending": "false", "closed": "false",
                           "limit": EVENTS_PER_TAG, "include_markets": "false"})
    return [row for row in payload if isinstance(row, dict) and EVENT_ID.fullmatch(str(row.get("id") or ""))
            and _belongs(row.get("title"), row)] if isinstance(payload, list) else []


def _tags(row):
    return {str(tag.get("slug") or "").lower() for tag in row.get("tags") or [] if isinstance(tag, dict)}


def _belongs(title, row):
    """Whether a question is this page's: about people and events, not money, sports or gossip."""
    title = _clean(title, 160)
    return bool(title) and not (OTHER_PAGES.search(title) or IDLE.search(title) or _tags(row) & OTHER_PAGES_TAGS)


def undecided(event):
    return bool(event["outcomes"]) and event["outcomes"][0]["chance"] <= DECIDED


def fetch_polymarket(context):
    """The events the page shows, with their outcomes, by 24-hour volume: the busiest of all (the
    lead) and each category's busiest still open (its tile).

    Each tag is listed without markets (about 40 KB where the full listing ran to 750 KB), then only
    those events are read whole. A tag or an event that fails is left out and the others stand; a
    lead or tile that fails gives way to the next busiest in its place."""
    listed, seen = [], set()
    for tag, category in CATEGORIES.items():
        for row in _isolated(f"tag {tag}", lambda tag=tag: _list_tag(tag, context)) or []:
            if str(row["id"]) not in seen:
                seen.add(str(row["id"]))
                listed.append((category, row))
    listed.sort(key=lambda pair: _float(pair[1].get("volume24hr")), reverse=True)
    events, tried = [], set()

    def read(category, row):
        event_id = str(row["id"])
        tried.add(event_id)
        raw = _isolated(f"event {event_id}", lambda: _get(f"{POLYMARKET_EVENTS}/{event_id}", context,
                                                          max_bytes=EVENT_MAX_BYTES))
        event = normalize_polymarket_event(raw, category) if isinstance(raw, dict) else None
        if event is None or not undecided(event):
            return False
        events.append(event)
        return True

    for category, row in listed[:LEAD_TRIES]:
        if read(category, row):
            break
    for category in CATEGORIES.values():
        candidates = [row for owner, row in listed if owner == category and str(row["id"]) not in tried]
        for row in candidates[:TILE_TRIES]:
            if read(category, row):
                break
    for category, row in [pair for pair in listed if str(pair[1]["id"]) not in tried][:TILE_TRIES]:
        if not events or len(events) > TILES:
            break
        read(category, row)
    if not events:
        raise ValueError("Polymarket returned no open events")
    return {"events": events}


def valid_chance(value):
    return type(value) in (float, int) and 0 <= value <= 1


def _number(value):
    return type(value) in (float, int) and _float(value, None) is not None


def _quoted_outcomes(row):
    outcomes = row.get("outcomes")
    if not isinstance(outcomes, list):
        return []
    return [item for item in outcomes if isinstance(item, dict) and valid_chance(item.get("chance"))
            and isinstance(item.get("name"), str) and item["name"]]


def quoted_events(data):
    """Disk readings bypass provider normalization. Drop a damaged quote, keeping its peers."""
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return []
    available = []
    for event in events:
        if not isinstance(event, dict) or not all(isinstance(event.get(key), str) and event[key]
                                                  for key in ("id", "title", "category")):
            continue
        outcomes = _quoted_outcomes(event)
        if outcomes:
            available.append({**event, "outcomes": outcomes, "volume_24h": _float(event.get("volume_24h"))})
    return available


def valid_polymarket(data):
    return bool(quoted_events(data))


def lead_and_categories(events):
    """The busiest event of all, then each category's busiest other one and, where a category has
    none, the next busiest of any. A reading kept from before
    the page left money to 资金雷达 still holds its events: they are passed over."""
    events = sorted((event for event in events or [] if event["category"] in CATEGORIES.values()
                     and not OTHER_PAGES.search(event["title"]) and not IDLE.search(event["title"])),
                    key=lambda event: event["volume_24h"], reverse=True)
    if not events:
        return None, []
    lead, tiles = events[0], []
    for category in CATEGORIES.values():
        pick = next((event for event in events[1:] if event["category"] == category and event["id"] != lead["id"]), None)
        if pick is not None:
            tiles.append(pick)
    shown = {event["id"] for event in [lead, *tiles]}
    tiles += [event for event in events if event["id"] not in shown][:TILES - len(tiles)]
    return lead, tiles


# --- Posters and covers ------------------------------------------------------------------------------

WIKIPEDIA = "https://en.wikipedia.org/w/api.php"
WIKIPEDIA_MAX_BYTES = 64 * 1024
COVER_WIDTH = 250
# Questions whose outcomes are works with a poster or a cover, and what Wikipedia calls such a work.
WORK_QUESTIONS = re.compile(r"\b(?:movies?|films?|box office|opening week(?:end)?|grossing|best picture|series|shows?|video games?"
                            r"|game of the year|albums?|songs?)\b", re.I)
WORK = re.compile(r"\b(?:film|series|video game|game|album|song|single)\b", re.I)


def works_named(events, count):
    """The outcomes without a picture that name a film, a game or an album, of the ``count`` shown for each."""
    return list(dict.fromkeys(
        outcome["name"] for event in events if event and WORK_QUESTIONS.search(event["title"])
        for outcome in event["outcomes"][:count] if not outcome.get("image") and outcome["name"].lower() not in ("yes", "no", "other")))


def normalize_covers(payload, names):
    """{name: poster} of the works Wikipedia has an article on; an article on something else is passed over."""
    query = payload.get("query") if isinstance(payload, dict) else None
    if not isinstance(query, dict):
        raise ValueError("Wikipedia returned no articles")
    moved = {row.get("from"): row.get("to") for step in ("normalized", "redirects") for row in query.get(step) or ()}
    pages = {page.get("title"): page for page in query.get("pages") or () if isinstance(page, dict)}
    covers = {}
    for name in names:
        for title in (f"{name} (film)", name):
            for _step in range(3):
                title = moved.get(title, title)
            page = pages.get(title) or {}
            thumb = page.get("thumbnail") if isinstance(page.get("thumbnail"), dict) else {}
            url = safe_image_url(str(thumb.get("source") or "").partition("?")[0])
            if url and WORK.search(str(page.get("description") or "")):
                covers[name] = url
                break
    return {"covers": covers}


def fetch_covers(names, context):
    titles = [title for name in names for title in (name, f"{name} (film)")]
    return normalize_covers(_get(WIKIPEDIA, context, max_bytes=WIKIPEDIA_MAX_BYTES, params={
        "action": "query", "format": "json", "formatversion": 2, "redirects": 1, "prop": "pageimages|description",
        "piprop": "thumbnail", "pilicense": "any", "pithumbsize": COVER_WIDTH, "titles": "|".join(titles)}), names)


def valid_covers(data):
    return isinstance(data, dict) and isinstance(data.get("covers"), dict)


# --- A month's movers -------------------------------------------------------------------------------

def normalize_mover(market):
    """{"id", "event", "title", "category", "chance", "month", "volume_24h", "image", "token"} of a market
    whose odds moved over the month; None for one that is not this page's, settled or untraded."""
    if not isinstance(market, dict):
        return None
    events = [event for event in market.get("events") or [] if isinstance(event, dict)]
    event = events[0] if events else {}
    chance, month = next(iter(_prices(market)), None), _move(market.get("oneMonthPriceChange"))
    volume, tags = _float(market.get("volume24hr")), _tags(market)
    category = next((name for tag, name in MOVER_KINDS.items() if tag in tags), None)
    if category is None or chance is None or month is None or not 1 - DECIDED <= chance <= DECIDED \
            or not 0 <= chance - month <= 1 or volume < MOVER_MIN_24H or not _belongs(market.get("question"), market) \
            or not _belongs(event.get("title") or market.get("question"), market):
        return None
    return {"id": str(market.get("id") or market.get("question")), "event": str(event.get("id") or market.get("id") or ""),
            "title": _clean(market.get("question"), 120), "category": category, "chance": chance, "month": month,
            "volume_24h": volume, "token": _token(market, 0),
            "image": safe_image_url(market.get("image") or market.get("icon")) or safe_image_url(event.get("image"))}


def fetch_movers(context):
    """The markets whose odds rose and fell most in a month (Gamma sorts them), the largest move first,
    one an event."""
    listed = []
    for ascending in ("false", "true"):
        payload = _isolated("movers", lambda order=ascending: _get(
            POLYMARKET_MARKETS, context, max_bytes=MOVERS_MAX_BYTES,
            params={"order": "oneMonthPriceChange", "ascending": order, "closed": "false", "limit": MOVERS_LISTED,
                    "volume_num_min": MOVER_MIN_TRADED, "liquidity_num_min": MOVER_MIN_LIQUIDITY, "include_tag": "true"}))
        listed.extend(payload if isinstance(payload, list) else [])
    movers, events = [], set()
    for mover in sorted(filter(None, map(normalize_mover, listed)), key=lambda mover: abs(mover["month"]), reverse=True):
        if mover["event"] not in events:
            events.add(mover["event"])
            movers.append(mover)
    if not movers:
        raise ValueError("Polymarket returned no movers")
    return {"movers": movers[:MOVERS_KEPT]}


def readable_movers(data):
    """The kept movers whose figures can be shown."""
    movers = data.get("movers") if isinstance(data, dict) else None
    return [mover for mover in movers if isinstance(mover, dict) and valid_chance(mover.get("chance"))
            and _number(mover.get("month")) and isinstance(mover.get("title"), str) and mover["title"]
            and isinstance(mover.get("category"), str)] if isinstance(movers, list) else []


def valid_movers(data):
    return bool(readable_movers(data))
