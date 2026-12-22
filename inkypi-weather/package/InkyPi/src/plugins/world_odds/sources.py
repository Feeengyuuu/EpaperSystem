"""Bounded keyless prediction-market feeds for 世界赔率榜: Polymarket's busiest events by category
and Kalshi's US-economy markets.

Polymarket's Gamma API lists events by 24-hour volume within a tag; each event's markets are its
outcomes. Kalshi's public trade API lists a series' open events with their markets: the Fed's next
decision (one market per outcome), and thresholds ("CPI above 3.0%") whose middle the page reads as
the market's median expectation. Every fetcher returns a small normalised dict.
"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timezone
from itertools import pairwise
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from plugins.base_plugin.source_book import parse_utc
from runtime.refresh_contracts import TaskCancelled
from utils.http_client import get_http_client


logger = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")
USER_AGENT = "InkyPi WorldOdds/1.0 (personal e-paper display)"
REQUEST_TIMEOUT = (3, 12)
POLYMARKET_EVENTS = "https://gamma-api.polymarket.com/events"
KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_EVENTS = f"{KALSHI_API}/events"
PRICE_HISTORY = "https://data-api.polymarket.com/v2/prices-history"
# A week of an outcome's price at one point every three hours.
HISTORY_BUCKET_SECONDS = 3 * 3600
# Polymarket tags in the page's order, with their Chinese names.
CATEGORIES = {"politics": "政治", "geopolitics": "地缘", "economy": "经济", "tech": "科技", "crypto": "加密"}
# A tag's listing comes without markets (about 6 KB an event); only the events the page shows are
# then read whole, one at a time, since one event's markets can run to 600 KB.
EVENTS_PER_TAG = 6
LIST_MAX_BYTES = 256 * 1024
EVENT_MAX_BYTES = 1024 * 1024
# The busiest events tried for the lead, and each category's tried for its tile, when one fails.
LEAD_TRIES = 2
TILE_TRIES = 2
EVENT_ID = re.compile(r"\d{1,12}")
MAX_OUTCOMES = 5
ON_THE_BOARD = re.compile(r"\bFed\b|\bFOMC\b|\bCPI\b|inflation|recession|rate (?:cut|hike)", re.I)
MONTHS = {name: number for number, name in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), start=1)}
QUARTERS = {"1": "一", "2": "二", "3": "三", "4": "四"}
IMAGE_HOSTS = ("polymarket-upload.s3.us-east-2.amazonaws.com",)
# Kalshi series on the page: (series, Chinese label, how a value reads).
KALSHI_SERIES = (
    ("KXFEDDECISION", "美联储议息", "decision"),
    ("KXRECSSNBER", "年内经济衰退", "yes"),
    ("KXCPIYOY", "CPI 同比", "percent"),
    ("KXGDP", "GDP 年化增速", "percent"),
    ("KXPAYROLLS", "非农新增就业", "jobs"),
    ("KXAAAGASM", "月底全美油价", "gas"),
    ("KXINXY", "标普 500 年末", "index"),
    ("KXBTCD", "比特币中位预期", "btc"),
)
# A threshold or range row keeps at most this many points for its little distribution chart.
LADDER_POINTS = 40
# Kalshi's Fed outcomes, in Chinese, from the deepest cut to the steepest hike.
FED_OUTCOMES = {"Cut >25bps": "降息>25", "Cut 25bps": "降息25", "Fed maintains rate": "维持", "Hike 0bps": "维持",
                "Hike 25bps": "加息25", "Hike >25bps": "加息>25"}
FED_ORDER = ("降息>25", "降息25", "维持", "加息25", "加息>25")
# The series whose headline market gets a month of daily closes: the Fed's likeliest decision, and
# for CPI the threshold the market is least sure of (nearest even odds).
SPARK_SERIES = ("KXFEDDECISION", "KXCPIYOY")
SPARK_DAYS = 30
# An untraded market's bid and ask count as its price when they are no further apart than this.
QUOTE_WIDTH = 0.10
KALSHI_TICKER = re.compile(r"[A-Z0-9][A-Z0-9.\-]{2,63}")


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


def fetch_history(token, context):
    """An outcome's price over the past week: [[unix seconds, chance], ...], oldest first."""
    payload = _get(PRICE_HISTORY, context, max_bytes=128 * 1024,
                   params={"token_id": token, "interval": "1w", "bucket_seconds": HISTORY_BUCKET_SECONDS})
    # The latest quote can have resolution_seconds=0. Keep it alongside the regular buckets.
    points = {}
    for row in (payload or {}).get("data") or []:
        if not isinstance(row, dict):
            continue
        stamp, price = row.get("timestamp"), row.get("price")
        if _valid_point(stamp, price):
            points[stamp] = price
    if len(points) < 2:
        raise ValueError("Polymarket returned no price history")
    return {"points": [[stamp, points[stamp]] for stamp in sorted(points)]}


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
            and _clean(row.get("title"), 90)] if isinstance(payload, list) else []


def fetch_polymarket(context):
    """The events the page shows, with their outcomes, by 24-hour volume: the busiest of all (the
    lead) and each category's busiest that Kalshi's board does not price (its tile).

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
        if event is not None:
            events.append(event)
        return event is not None

    for category, row in listed[:LEAD_TRIES]:
        if read(category, row):
            break
    for category in CATEGORIES.values():
        candidates = [row for owner, row in listed if owner == category and str(row["id"]) not in tried
                      and not ON_THE_BOARD.search(str(row.get("title") or ""))]
        for row in candidates[:TILE_TRIES]:
            if read(category, row):
                break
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
    """The busiest event of all, then each other category's busiest (no event twice). The tiles
    leave out what Kalshi's board already prices (the Fed, CPI, recession)."""
    events = sorted(events or [], key=lambda event: event["volume_24h"], reverse=True)
    if not events:
        return None, []
    lead, seen, tiles = events[0], {events[0]["id"]}, []
    for category in CATEGORIES.values():
        pick = next((event for event in events if event["category"] == category and event["id"] not in seen
                     and not ON_THE_BOARD.search(event["title"])), None)
        if pick is not None:
            seen.add(pick["id"])
            tiles.append(pick)
    return lead, tiles


# --- Kalshi ----------------------------------------------------------------------------------------

def _kalshi_price(market):
    """A market's chance: its last trade, else the middle of its bid and ask; None without a price.

    Kalshi reports a market that has never traded with a last price of 0 (its lowest real price
    is one cent), which is no price rather than a 0% chance: a deep rung of a ladder nobody has
    needed to trade is quoted 0.99 bid / 1.00 ask. Such a market is read from its quote when the
    two sides are close enough to be a price (an empty side reads 0 or 1), and has none otherwise."""
    last = _float(market.get("last_price_dollars"), -1)
    if 0 < last <= 1:
        return last
    bid, ask = _float(market.get("yes_bid_dollars"), -1), _float(market.get("yes_ask_dollars"), -1)
    if not (0 <= bid <= ask <= 1) or ask - bid > QUOTE_WIDTH:
        return None
    return (bid + ask) / 2


def _kalshi_change(market, price):
    """A market's move since its previous price; 0 where it had none (Kalshi reports that as 0 too)."""
    previous = _float(market.get("previous_price_dollars"), -1)
    return price - previous if 0 < previous <= 1 else 0.0


def median_of_thresholds(markets):
    """The value a set of "above X" markets puts at even odds: between the last strike the market
    gives 50% or more and the next, in proportion. None without a crossing."""
    points = sorted((_float(market.get("floor_strike")), _kalshi_price(market)) for market in markets
                    if market.get("strike_type") == "greater" and _kalshi_price(market) is not None)
    for (low, p_low), (high, p_high) in zip(points, points[1:]):
        if p_low >= 0.5 > p_high:
            return low + (high - low) * (p_low - 0.5) / max(1e-9, p_low - p_high)
    if points and points[0][1] < 0.5:
        return points[0][0]
    return points[-1][0] if points else None


def _ticker(market):
    ticker = str(market.get("ticker") or "")
    return ticker if KALSHI_TICKER.fullmatch(ticker) else None


def _notional(markets, field):
    """The markets' total of a contract count (Kalshi's fixed-point strings) in dollars at each
    contract's notional value ($1)."""
    return sum(max(0.0, _float(market.get(field))) * _float(market.get("notional_value_dollars"), 1.0)
               for market in markets)


def pivot_market(markets):
    """The "above x" market nearest even odds (where the market is least sure), as
    {"ticker", "strike", "chance"}; None without one."""
    priced = [(market, _kalshi_price(market)) for market in markets
              if market.get("strike_type") == "greater" and _ticker(market)]
    priced = [(market, price) for market, price in priced if price is not None]
    if not priced:
        return None
    market, price = min(priced, key=lambda pair: abs(pair[1] - 0.5))
    return {"ticker": _ticker(market), "strike": _float(market.get("floor_strike")), "chance": price}


def normalize_kalshi_event(event, kind):
    """One Kalshi event read for the page: its title, settle date and value (by ``kind``), and
    its markets' 24-hour volume and open interest in dollars."""
    markets = [market for market in event.get("markets") or [] if isinstance(market, dict)]
    base = {"title": _clean(event.get("title"), 60), "when": _clean(event.get("sub_title"), 40),
            "date": str(event.get("strike_date") or "")[:10],
            "volume_24h": _notional(markets, "volume_24h_fp"), "open_interest": _notional(markets, "open_interest_fp")}
    if kind == "decision":
        outcomes = {}
        for market in markets:
            label = FED_OUTCOMES.get(str(market.get("yes_sub_title") or ""))
            price = _kalshi_price(market)
            if label and price is not None:
                outcomes[label] = {"chance": price, "change": _kalshi_change(market, price), "ticker": _ticker(market)}
        if not outcomes:
            return None
        return {**base, "outcomes": [{"name": name, **outcomes[name]} for name in FED_ORDER if name in outcomes]}
    if kind == "yes":
        price = _kalshi_price(markets[0]) if markets else None
        if price is None:
            return None
        return {**base, "chance": price, "change": _kalshi_change(markets[0], price)}
    if any(market.get("strike_type") == "between" for market in markets):
        # Mutually exclusive ranges: the likeliest one.
        ranged = [market for market in markets if market.get("strike_type") == "between"
                  and _kalshi_price(market) is not None]
        if not ranged:
            return None
        best = max(ranged, key=_kalshi_price)
        ranges = sorted([_float(market.get("floor_strike")), _kalshi_price(market)] for market in ranged)
        return {**base, "low": _float(best.get("floor_strike")), "high": _float(best.get("cap_strike")),
                "chance": _kalshi_price(best), "ranges": ranges[:LADDER_POINTS]}
    median = median_of_thresholds(markets)
    ladder = sorted([_float(market.get("floor_strike")), _kalshi_price(market)] for market in markets
                    if market.get("strike_type") == "greater" and _kalshi_price(market) is not None)
    if len(ladder) > LADDER_POINTS:
        step = len(ladder) / LADDER_POINTS
        ladder = [ladder[int(index * step)] for index in range(LADDER_POINTS)]
    return None if median is None else {**base, "median": median, "ladder": ladder, "pivot": pivot_market(markets)}


def spark_market(series, reading):
    """The headline market of a series on the board whose month of odds the page charts: the
    Fed's likeliest decision ({"ticker", "name"}) or CPI's pivot ({"ticker", "strike"}); None
    for any other series or without one."""
    if series not in SPARK_SERIES or not reading:
        return None
    if reading.get("kind") == "decision":
        outcomes = [outcome for outcome in reading.get("outcomes") or [] if outcome.get("ticker")]
        best = max(outcomes, key=lambda outcome: outcome["chance"], default=None)
        return {"ticker": best["ticker"], "name": best["name"]} if best else None
    pivot = reading.get("pivot") or {}
    return {"ticker": pivot["ticker"], "strike": pivot.get("strike")} if pivot.get("ticker") else None


def _candle_price(candle):
    """A daily candle's closing chance: its last trade, else the middle of its closing bid and ask."""
    close = _float((candle.get("price") or {}).get("close_dollars"), -1)
    if 0 <= close <= 1:
        return close
    bid = _float((candle.get("yes_bid") or {}).get("close_dollars"), -1)
    ask = _float((candle.get("yes_ask") or {}).get("close_dollars"), -1)
    return (bid + ask) / 2 if 0 <= bid <= 1 and 0 <= ask <= 1 else None


def fetch_candles(series, ticker, context, now=None):
    """A Kalshi market's daily closing chance over the past SPARK_DAYS days (about 14 KB):
    {"points": [[unix seconds, chance], ...]}, oldest first."""
    if series not in SPARK_SERIES or not KALSHI_TICKER.fullmatch(str(ticker or "")):
        raise ValueError("not a charted Kalshi market")
    end = int((now or utc_now()).timestamp())
    payload = _get(f"{KALSHI_API}/series/{series}/markets/{ticker}/candlesticks", context, max_bytes=128 * 1024,
                   params={"start_ts": end - SPARK_DAYS * 86400, "end_ts": end, "period_interval": 1440})
    candles = payload.get("candlesticks") if isinstance(payload, dict) else None
    points = []
    for candle in candles if isinstance(candles, list) else []:
        if not isinstance(candle, dict):
            continue
        when, price = int(_float(candle.get("end_period_ts"))), _candle_price(candle)
        if when > 0 and price is not None:
            points.append([when, price])
    if len(points) < 2:
        raise ValueError("Kalshi returned no candles")
    return {"points": sorted(points)}


def fetch_kalshi(context):
    """Each series' next open event, read as the page shows it."""
    board, failed = {}, []
    for index, (series, label, kind) in enumerate(KALSHI_SERIES):
        try:
            payload = _get(KALSHI_EVENTS, context, max_bytes=512 * 1024,
                           params={"series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": 1})
            events = payload.get("events") if isinstance(payload, dict) else None
            if not isinstance(events, list) or (events and not isinstance(events[0], dict)):
                raise ValueError("Invalid Kalshi event list")
            reading = normalize_kalshi_event(events[0], kind) if events else None
        except TaskCancelled:
            raise
        except Exception as error:
            status = getattr(error, "status", None)
            logger.warning("Kalshi %s skipped (%s%s)", series, type(error).__name__,
                           f", HTTP {status}" if status else "")
            failed.append(series)
            if status in (401, 403, 429):
                failed.extend(row[0] for row in KALSHI_SERIES[index + 1:])
                break
            continue
        if reading is not None:
            board[series] = {**reading, "label": label, "kind": kind}
    if not board:
        raise ValueError("Kalshi returned no open events")
    return {"board": board, "failed_series": failed}


def quoted_board(data):
    board = data.get("board") if isinstance(data, dict) else None
    if not isinstance(board, dict):
        return {}
    available = {}
    for series, row in board.items():
        if not isinstance(row, dict) or not isinstance(row.get("label"), str):
            continue
        kind = row.get("kind")
        if kind == "decision":
            outcomes = [item for item in _quoted_outcomes(row) if item["name"] in FED_ORDER]
            if not outcomes:
                continue
            row = {**row, "outcomes": outcomes}
        elif kind in ("yes", "index") and not valid_chance(row.get("chance")):
            continue
        elif kind == "index":
            if not _number(row.get("low")) or (row.get("high") is not None and not _number(row["high"])):
                continue
        elif kind != "yes" and not _number(row.get("median")):
            continue
        # A damaged chart point must not hide a valid independently stored headline value.
        for key in ("ranges", "ladder"):
            if key in row:
                points = row[key] if isinstance(row[key], list) else []
                row = {**row, key: [pair for pair in points if isinstance(pair, list) and len(pair) == 2
                                    and _number(pair[0]) and valid_chance(pair[1])]}
        available[series] = row
    return available


def carry_failed_series(data, kept, now, usable_seconds):
    """A new Kalshi reading with the last row of each series that failed this time, taken from the
    ``kept`` cache file. A carried row names the refresh that really fetched it (``fetched_at``) and
    is passed on until it is ``usable_seconds`` old."""
    rows = quoted_board((kept or {}).get("data"))
    carried = {}
    for series in data.get("failed_series") or []:
        if series in rows:
            row = {**rows[series], "fetched_at": rows[series].get("fetched_at") or kept.get("fetched_at")}
            if row_usable(row, now, usable_seconds):
                carried[series] = row
    return {**data, "board": {**data["board"], **carried}} if carried else data


def row_usable(row, now, usable_seconds):
    """Whether a board row may still be shown; one read with its board stands as long as the board."""
    if row.get("fetched_at") is None:
        return True
    fetched = parse_utc(row["fetched_at"])
    return fetched is not None and (now - fetched).total_seconds() <= usable_seconds


def valid_kalshi(data):
    return bool(quoted_board(data))


def utc_now():
    return datetime.now(timezone.utc)


def chinese_when(text):
    """Kalshi's settle phrase in Chinese: "In Nov 2026" -> "2026年11月", "In Q3 2026" -> "2026年第三季度",
    "On Oct 31, 2026" -> "10月31日", "… at 4pm EST" -> "…收盘", "… at 9pm EST" -> "… 美东21时",
    "In 2026" -> "2026年"."""
    text = str(text or "").strip()
    match = re.fullmatch(r"In Q([1-4]) (\d{4})", text)
    if match:
        return f"{match.group(2)}年第{QUARTERS[match.group(1)]}季度"
    match = re.fullmatch(r"In ([A-Z][a-z]{2}) (\d{4})", text)
    if match and match.group(1) in MONTHS:
        return f"{match.group(2)}年{MONTHS[match.group(1)]}月"
    match = re.fullmatch(r"In (\d{4})", text)
    if match:
        return f"{match.group(1)}年"
    match = re.match(r"On ([A-Z][a-z]{2}) (\d{1,2}), \d{4}(?: at (.*))?$", text)
    if match and match.group(1) in MONTHS:
        day = f"{MONTHS[match.group(1)]}月{int(match.group(2))}日"
        # Only 4pm Eastern is the stock market's close; bitcoin settles on any hour.
        hour = re.fullmatch(r"(\d{1,2})(am|pm) E[SD]T", match.group(3) or "")
        if hour and hour.groups() != ("4", "pm"):
            return f"{day} 美东{int(hour.group(1)) % 12 + (12 if hour.group(2) == 'pm' else 0)}时"
        return day + ("收盘" if match.group(3) else "")
    return text
