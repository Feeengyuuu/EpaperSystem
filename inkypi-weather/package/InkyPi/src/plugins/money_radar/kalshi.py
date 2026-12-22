"""What Kalshi's traders expect of the US economy: the Fed's next decision, CPI, jobs, GDP, petrol, the
S&P 500's year end and a recession, for the strip that sets each figure's present against its future.

Kalshi's public trade API lists a series' next open event with its markets: one per outcome for the
Fed, thresholds ("CPI above 3.0%") whose middle reads as the market's median expectation, or ranges
of which the likeliest is shown. A series that fails keeps its last row for two days.
"""

from __future__ import annotations

import logging
import math
import re

from runtime.refresh_contracts import TaskCancelled
from utils.http_client import get_http_client

from .sources import REQUEST_TIMEOUT, USER_AGENT, parse_time


logger = logging.getLogger(__name__)
API = "https://api.elections.kalshi.com/trade-api/v2"
EVENTS = f"{API}/events"
# Kalshi series on the page: (series, how a value reads), the most telling first: a rate limit
# ends the walk and costs only the ones after it.
SERIES = (("KXFEDDECISION", "decision"), ("KXCPIYOY", "median"), ("KXPAYROLLS", "median"), ("KXAAAGASM", "median"),
          ("KXGDP", "median"), ("KXRECSSNBER", "yes"), ("KXINXY", "range"))
# Kalshi's Fed outcomes, in Chinese, from the deepest cut to the steepest hike.
FED_OUTCOMES = {"Cut >25bps": "降息超 25 基点", "Cut 25bps": "降息 25 基点", "Fed maintains rate": "维持利率",
                "Hike 0bps": "维持利率", "Hike 25bps": "加息 25 基点", "Hike >25bps": "加息超 25 基点"}
FED_ORDER = tuple(dict.fromkeys(FED_OUTCOMES.values()))
FED_SERIES = "KXFEDDECISION"
HISTORY_DAYS = 90
# An untraded market's bid and ask count as its price when they are no further apart than this.
QUOTE_WIDTH = 0.10
TICKER = re.compile(r"[A-Z0-9][A-Z0-9.\-]{2,63}")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
BLOCKED = (401, 403, 429)


def _float(value, default=None):
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return parsed if math.isfinite(parsed) else default


def valid_chance(value):
    return type(value) in (float, int) and 0 <= value <= 1


def _get(url, context, *, max_bytes, params=None):
    context.raise_if_cancelled()
    response = get_http_client().request_json(
        "GET", url, context=context, timeout=REQUEST_TIMEOUT, max_bytes=max_bytes, params=params,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    context.raise_if_cancelled()
    return response.data


def market_chance(market):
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


def median_of_thresholds(markets):
    """The value a set of "above X" markets puts at even odds: between the last strike the market
    gives 50% or more and the next, in proportion. None without a price."""
    points = sorted((_float(market.get("floor_strike")), market_chance(market)) for market in markets
                    if market.get("strike_type") == "greater" and market_chance(market) is not None
                    and _float(market.get("floor_strike")) is not None)
    for (low, p_low), (high, p_high) in zip(points, points[1:]):
        if p_low >= 0.5 > p_high:
            return low + (high - low) * (p_low - 0.5) / max(1e-9, p_low - p_high)
    if points and points[0][1] < 0.5:
        return points[0][0]
    return points[-1][0] if points else None


def normalize_event(event, kind):
    """One Kalshi event read for the page: when it settles and its value by ``kind``; None without a price."""
    markets = [market for market in event.get("markets") or [] if isinstance(market, dict)]
    base = {"kind": kind, "when": " ".join(str(event.get("sub_title") or "").split())[:40],
            "date": str(event.get("strike_date") or "")[:10]}
    if kind == "decision":
        outcomes = {}
        for market in markets:
            label, chance = FED_OUTCOMES.get(str(market.get("yes_sub_title") or "")), market_chance(market)
            ticker = str(market.get("ticker") or "")
            if label and chance is not None:
                outcomes[label] = {"name": label, "chance": chance,
                                   "ticker": ticker if TICKER.fullmatch(ticker) else None}
        return {**base, "outcomes": [outcomes[name] for name in FED_ORDER if name in outcomes]} if outcomes else None
    if kind == "yes":
        chance = market_chance(markets[0]) if markets else None
        return None if chance is None else {**base, "chance": chance}
    if kind == "range":
        ranged = [market for market in markets if market.get("strike_type") == "between"
                  and market_chance(market) is not None and _float(market.get("floor_strike")) is not None]
        if not ranged:
            return None
        best = max(ranged, key=market_chance)
        return {**base, "low": _float(best.get("floor_strike")), "high": _float(best.get("cap_strike")),
                "chance": market_chance(best)}
    median = median_of_thresholds(markets)
    return None if median is None else {**base, "median": median}


def fetch_board(context):
    """Each series' next open event, read as the page shows it: {"board", "failed_series"}."""
    board, failed = {}, []
    for index, (series, kind) in enumerate(SERIES):
        try:
            payload = _get(EVENTS, context, max_bytes=512 * 1024, params={
                "series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": 1})
            events = payload.get("events") if isinstance(payload, dict) else None
            if not isinstance(events, list) or (events and not isinstance(events[0], dict)):
                raise ValueError("Invalid Kalshi event list")
            reading = normalize_event(events[0], kind) if events else None
        except TaskCancelled:
            raise
        except Exception as error:
            status = getattr(error, "status", None)
            logger.warning("Kalshi %s skipped (%s%s)", series, type(error).__name__,
                           f", HTTP {status}" if status else "")
            failed.append(series)
            if status in BLOCKED:
                failed.extend(row[0] for row in SERIES[index + 1:])
                break
            continue
        if reading is not None:
            board[series] = reading
    if not board:
        raise ValueError("Kalshi returned no open events")
    return {"board": board, "failed_series": failed}


def readable_rows(data):
    """The board's rows whose values can be shown: a kept file bypasses the provider's checks."""
    board = data.get("board") if isinstance(data, dict) else None
    rows = {}
    for series, kind in SERIES:
        row = board.get(series) if isinstance(board, dict) else None
        if not isinstance(row, dict) or row.get("kind") != kind:
            continue
        if kind == "decision":
            outcomes = [item for item in row.get("outcomes") or [] if isinstance(item, dict)
                        and valid_chance(item.get("chance")) and item.get("name") in FED_ORDER]
            if outcomes:
                rows[series] = {**row, "outcomes": outcomes}
        elif kind == "median":
            if _float(row.get("median")) is not None:
                rows[series] = row
        elif valid_chance(row.get("chance")) and (kind == "yes" or _float(row.get("low")) is not None):
            rows[series] = row
    return rows


def valid_board(data):
    return bool(readable_rows(data))


def carry_failed(data, kept, now, usable_seconds):
    """A new reading with the last row of each series that failed this time, taken from the ``kept``
    cache file. A carried row names the refresh that really fetched it (``fetched_at``)."""
    rows, carried = readable_rows((kept or {}).get("data")), {}
    for series in data.get("failed_series") or []:
        if series in rows:
            row = {**rows[series], "fetched_at": rows[series].get("fetched_at") or kept.get("fetched_at")}
            if row_usable(row, now, usable_seconds):
                carried[series] = row
    return {**data, "board": {**data["board"], **carried}} if carried else data


def row_usable(row, now, usable_seconds):
    """Whether a row may still be shown; one read with its board stands as long as the board."""
    if row.get("fetched_at") is None:
        return True
    fetched = parse_time(row["fetched_at"])
    return fetched is not None and (now - fetched).total_seconds() <= usable_seconds


def likeliest(row):
    """The Fed's likeliest outcome on a decision row, or None."""
    return max((row or {}).get("outcomes") or [], key=lambda outcome: outcome["chance"], default=None)


def _candle_chance(candle):
    """A daily candle's closing chance: its last trade, else the middle of its closing bid and ask."""
    close = _float((candle.get("price") or {}).get("close_dollars"), -1)
    if 0 <= close <= 1:
        return close
    bid = _float((candle.get("yes_bid") or {}).get("close_dollars"), -1)
    ask = _float((candle.get("yes_ask") or {}).get("close_dollars"), -1)
    return (bid + ask) / 2 if 0 <= bid <= 1 and 0 <= ask <= 1 else None


def fetch_history(ticker, now, context):
    """A Fed market's daily closing chance over HISTORY_DAYS: {"points": [[unix seconds, chance], ...]}."""
    if not TICKER.fullmatch(str(ticker or "")):
        raise ValueError("not a Kalshi market")
    end = int(now.timestamp())
    payload = _get(f"{API}/series/{FED_SERIES}/markets/{ticker}/candlesticks", context, max_bytes=192 * 1024,
                   params={"start_ts": end - HISTORY_DAYS * 86400, "end_ts": end, "period_interval": 1440})
    candles = payload.get("candlesticks") if isinstance(payload, dict) else None
    points = [[int(_float(candle.get("end_period_ts"), 0)), _candle_chance(candle)]
              for candle in (candles if isinstance(candles, list) else []) if isinstance(candle, dict)]
    points = sorted(point for point in points if point[0] > 0 and point[1] is not None)
    if len(points) < 2:
        raise ValueError("Kalshi returned no candles")
    return {"points": points}


def valid_history(data):
    points = data.get("points") if isinstance(data, dict) else None
    return isinstance(points, list) and len(points) >= 2 and all(
        isinstance(point, list) and len(point) == 2 and valid_chance(point[1]) for point in points)


def settle_month(row):
    """The month a row's figure is for ("In Nov 2026" -> 11, "On Dec 31, 2026" -> 12), or None."""
    found = re.search(r"\b([A-Z][a-z]{2})\b", str((row or {}).get("when") or "").replace("In ", "").replace("On ", ""))
    return MONTHS.index(found.group(1)) + 1 if found and found.group(1) in MONTHS else None


def settle_quarter(row):
    """The quarter a row's figure is for ("In Q4 2026" -> 4), or None."""
    found = re.search(r"\bQ([1-4])\b", str((row or {}).get("when") or ""))
    return int(found.group(1)) if found else None
