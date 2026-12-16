"""Optional public tennis prices, in cents per $1 contract.

Both sources quote the match winner. Polymarket also identifies spread and total
contracts by unit. The displayed price is the midpoint of a two-sided book, never
a settled result, a first-set winner, or the default 50 on a nearly empty book.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone

from runtime.refresh_contracts import TaskCancelled

from . import extra_feeds
from .tennis_photos import name_key

logger = logging.getLogger(__name__)
POLY_URL = "https://gamma-api.polymarket.com/events"
POLY_SERIES = {"ATP": 10365, "WTA": 10366}
KALSHI_URL = "https://external-api.kalshi.com/trade-api/v2/events"
MAX_SPREAD = 0.12  # dollars, between the bid and ask
MAX_START_GAP = timedelta(hours=12)  # order-of-play changes, never a different day's rematch
TTL_SECONDS = 180
BOOKS = {"tennis_game_handicap": ("handicap", "局"), "tennis_match_totals": ("total", "局"),
         "tennis_set_handicap": ("handicap", "盘"), "tennis_set_totals": ("total", "盘")}


def _timestamp(value):
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return moment if moment.tzinfo else None
    except ValueError:
        return None


def _same_start(date, match):
    start = _timestamp(match.get("date"))
    other = _timestamp(date)
    return bool(start and other and abs(start - other) <= MAX_START_GAP)


def _names(rows):
    return [name_key(row.get("name")) for row in rows or [] if isinstance(row, dict)]


def _aligned(players, names):
    return len(players) == 2 and all(players) and players[0] != players[1] and names in (players, players[::-1])


def _number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _midpoint(bid, ask):
    low, high = _number(bid), _number(ask)
    if low is None or high is None or not 0 < low <= high < 1 or high - low > MAX_SPREAD + 1e-9:
        return None
    cents = round((low + high) * 50, 1)
    return cents if 0 < cents < 100 else None


def _outcomes(market):
    raw = market.get("outcomes")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    return [name_key(item) for item in raw] if isinstance(raw, list) else []


def poly_prices(event, tour, match):
    """Project the two outcomes into scoreboard order, including the sign of the handicap."""
    players = _names(match.get("players"))
    if (match.get("state") not in ("in", "pre") or event.get("closed") or event.get("ended")
            or event.get("seriesSlug") != tour.lower() or not _same_start(event.get("startTime"), match)
            or not _aligned(players, _names(event.get("teams")))):
        return {}
    prices, ranks = {}, {}
    for market in event.get("markets") or []:
        if (not isinstance(market, dict) or market.get("active") is not True
                or market.get("acceptingOrders") is not True or market.get("closed")):
            continue
        kind = market.get("sportsMarketType")
        midpoint = _midpoint(market.get("bestBid"), market.get("bestAsk"))
        if midpoint is None or (kind != "moneyline" and kind not in BOOKS):
            continue
        names = _outcomes(market)
        key, unit = BOOKS.get(kind, ("poly", ""))
        reference = ["over", "under"] if key == "total" else players
        if not _aligned(reference, names):
            continue
        pair = [midpoint, 100 - midpoint]
        if names != reference:
            pair.reverse()
        if key == "poly":
            prices[key] = pair
            continue
        line = _number(market.get("line"))
        if line is None or abs(line) > 99 or (key == "total" and line <= 0):
            continue
        if key == "handicap" and names != reference:
            line = -line
        # One useful main line, not all alternate thresholds for the same match.
        rank = (unit == "局", -abs(midpoint - 50), _number(market.get("liquidityNum")) or 0)
        if key not in ranks or rank > ranks[key]:
            prices[key] = {"unit": unit, "line": line, "prices": pair}
            ranks[key] = rank
    return prices


def _series(tour):
    return (f"KX{tour}MATCH", f"KX{tour}CHALLENGERMATCH")


def kalshi_prices(event, tour, match):
    """Require a current two-player winner market. Scheduled close may be a week after play."""
    if match.get("state") not in ("in", "pre") or event.get("series_ticker") not in _series(tour):
        return {}
    legs = event.get("markets") or []
    players = _names(match.get("players"))
    names = [name_key(leg.get("yes_sub_title")) for leg in legs if isinstance(leg, dict)]
    if len(legs) != 2 or not _aligned(players, names):
        return {}
    prices = []
    for leg in legs:
        if leg.get("status") != "active" or not _same_start(leg.get("expected_expiration_time"), match):
            return {}
        price = _midpoint(leg.get("yes_bid_dollars"), leg.get("yes_ask_dollars"))
        if price is None:
            return {}
        prices.append(price)
    if abs(sum(prices) - 100) > 2:
        return {}
    return {"kalshi": prices if players == names else prices[::-1]}


def _feeds(tours):
    for tour in tours:
        yield tour, POLY_URL, {"series_id": POLY_SERIES[tour], "limit": 25, "active": "true", "closed": "false",
                               "order": "startTime", "ascending": "true"}, poly_prices
    for tour in tours:
        for series in _series(tour):
            yield tour, KALSHI_URL, {"series_ticker": series, "limit": 60, "status": "open",
                                    "with_nested_markets": "true"}, kalshi_prices


def attach_prices(plugin, settings, columns, now):
    """Only enrich the selected panel. No stale odds, saved account, trade endpoint or API key."""
    now = now.astimezone(timezone.utc)
    wanted = []
    for column in columns:
        for match in column["shown"]:
            match.pop("prices", None)
            if (column["tour"] in POLY_SERIES and match.get("state") in ("in", "pre")
                    and _timestamp(match.get("date"))
                    and not re.search(r"\b(?:TBD|TBA)\b", str(match.get("detail") or ""), re.I)):
                wanted.append((column["tour"], match))
    if not wanted:
        return
    keys = [(tour, row["date"], row["state"], _names(row.get("players"))) for tour, row in wanted]
    version = "tennis-prices-v1-" + hashlib.sha256(json.dumps(keys).encode()).hexdigest()[:20]

    def fetch(client, deadline):
        deadline = min(deadline, time.monotonic() + 7)
        results = [{} for _ in wanted]
        for tour, url, params, parse in _feeds(dict.fromkeys(tour for tour, _ in wanted)):
            if time.monotonic() + 1 >= deadline:
                break
            try:
                response = client.request_json("GET", url, params=params, max_bytes=3 * 1024 * 1024,
                                               timeout=min(3.5, extra_feeds.remaining(deadline)), allow_redirects=False)
                data = response.data
                events = data.get("events") if isinstance(data, dict) else data
                for event in events or []:
                    if not isinstance(event, dict):
                        continue
                    for i, (league, row) in enumerate(wanted):
                        if league == tour:
                            results[i].update(parse(event, tour, row))
            except TaskCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - a quote feed is optional even when its peer answers.
                logger.info("Tennis %s skipped %s: %s", tour, parse.__name__, type(exc).__name__)
        return {"as_of": now.isoformat(), "rows": results}

    data, _state = extra_feeds.load(plugin, settings, "tennis_prices", version, fetch, TTL_SECONDS, now,
                                    label="TENNIS PRICES")
    when = _timestamp(data.get("as_of"))
    if not when or not timedelta() <= now - when <= timedelta(seconds=TTL_SECONDS):
        return
    for (_, row), result in zip(wanted, data.get("rows") or []):
        if isinstance(result, dict) and result:
            row["prices"] = {**result, "as_of": data["as_of"]}
