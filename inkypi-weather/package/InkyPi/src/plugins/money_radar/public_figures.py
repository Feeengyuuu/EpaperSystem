"""Money Radar's slow public figures: the US debt, California's petrol, the crypto mood and long price histories.

- Fiscal Data's Debt to the Penny: the total public debt outstanding on its last two record days.
- EIA's weekly California retail prices (the dnav table page, 19 KB): regular gasoline's last six
  weeks. EIA's keyless download of the series is an Excel file; this page is the same series as HTML.
- Alternative.me's crypto Fear & Greed Index over the last seven days.
- Yahoo's charts: ten years of months for the figures that take turns as the day's focus, and a year
  of days for the coins it lists.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

from utils.http_client import HttpClientError

from .sources import DATED_SYMBOLS, YAHOO_CHART_URL, _finite, _get, chart_points, downsample


DEBT_URL = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v2/accounting/od/debt_to_penny"
            "?sort=-record_date&page[size]=2")
CRYPTO_MOOD_URL = "https://api.alternative.me/fng/?limit=7"
CRYPTO_MOOD_NAMES = {"extreme fear": "极度恐惧", "fear": "恐惧", "neutral": "中性", "greed": "贪婪",
                     "extreme greed": "极度贪婪"}
GAS_URL = "https://www.eia.gov/dnav/pet/pet_pri_gnd_dcus_sca_w.htm"
GAS_SERIES = "EMM_EPMR_PTE_SCA_DPG"
GAS_PRICE_RANGE = (1.0, 15.0)
_WEEK = re.compile(r'<th[^>]*class="Series5"[^>]*>\s*(\d{2})/(\d{2})/(\d{2})\s*</th>', re.I)
_CELL = re.compile(r'<td[^>]*class="(?:DataB|Current2|Data)"[^>]*>\s*([^<]*?)\s*</td>', re.I)
# Yahoo's names of the coins with a year to show.
COIN_SYMBOLS = {"bitcoin": "BTC-USD", "ethereum": "ETH-USD", "solana": "SOL-USD"}


def _number(value):
    return _finite(str(value).replace(",", "")) if value is not None else None


# --- Debt to the Penny ---------------------------------------------------------------------------

def normalize_debt(payload):
    readings = [{"date": str(row["record_date"])[:10], "total": _number(row.get("tot_pub_debt_out_amt"))}
                for row in (payload or {}).get("data") or [] if isinstance(row, dict) and row.get("record_date")]
    readings = sorted((reading for reading in readings if reading["total"]), key=lambda reading: reading["date"],
                      reverse=True)
    if not readings:
        raise ValueError("Fiscal Data returned no debt total")
    return {**readings[0], "previous_total": readings[1]["total"] if len(readings) > 1 else None}


def fetch_debt(context):
    return normalize_debt(_get("GET", DEBT_URL, context, max_bytes=64 * 1024))


def valid_debt(data):
    return isinstance(data, dict) and bool(_finite(data.get("total")))


# --- Crypto Fear & Greed --------------------------------------------------------------------------

def normalize_crypto_mood(payload):
    """The index's days, newest first: {"days": [{"value", "name", "day"}]}."""
    days = []
    for row in (payload or {}).get("data") or []:
        value, stamp = (_number(row.get(key)) for key in ("value", "timestamp")) if isinstance(row, dict) else (None, None)
        if value is None or not 0 <= value <= 100 or stamp is None:
            continue
        label = str(row.get("value_classification") or "").strip().lower()
        days.append({"value": int(round(value)), "name": CRYPTO_MOOD_NAMES.get(label, ""),
                     "day": datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()})
    if not days:
        raise ValueError("Alternative.me returned no index")
    return {"days": sorted(days, key=lambda day: day["day"], reverse=True)}


def fetch_crypto_mood(context):
    return normalize_crypto_mood(_get("GET", CRYPTO_MOOD_URL, context, max_bytes=64 * 1024))


def valid_crypto_mood(data):
    return isinstance(data, dict) and bool(data.get("days"))


# --- EIA California gasoline -------------------------------------------------------------------

def normalize_gas(page):
    """California regular gasoline's weeks on EIA's table page, oldest first: [{"week", "price"}]."""
    weeks = [date(2000 + int(year), int(month), int(day)).isoformat() for month, day, year in _WEEK.findall(page or "")]
    row = next((chunk for chunk in re.split(r'<tr[^>]*class="DataRow"[^>]*>', page or "", flags=re.I)
                if re.search(rf"s={GAS_SERIES}(?:&|&amp;)", chunk)), None)
    if row is None or not weeks:
        raise ValueError("EIA page has no California regular gasoline row")
    # The row's figures run up to its history link (its stub holds a nested table of its own).
    prices = [_number(cell) for cell in _CELL.findall(re.split(r'class="DataHist"', row, flags=re.I)[0])]
    series = [{"week": week, "price": round(price, 3)} for week, price in zip(weeks, prices)
              if price is not None and GAS_PRICE_RANGE[0] < price < GAS_PRICE_RANGE[1]]
    if len(series) < 2:
        raise ValueError("EIA page has too few California prices")
    return {"weeks": series}


def fetch_gas(context):
    return normalize_gas(_get("GET", GAS_URL, context, max_bytes=256 * 1024, as_text=True))


def valid_gas(data):
    return isinstance(data, dict) and len(data.get("weeks") or []) >= 2


# --- Long histories (Yahoo chart) -------------------------------------------------------------

def _histories(symbols, params, context, known, read):
    """{"lines": {name: line}} for ``symbols`` ({name: Yahoo symbol}); one that fails keeps the line it
    had in ``known``, the last reading."""
    kept = (known or {}).get("lines") or {}
    lines, answered = {}, False
    for name, symbol in symbols.items():
        try:
            lines[name] = read(chart_points(_get("GET", YAHOO_CHART_URL.format(symbol=symbol), context,
                                                 max_bytes=256 * 1024, params=params)))
            answered = True
        except (HttpClientError, ValueError, KeyError, TypeError):
            if name in kept:
                lines[name] = kept[name]
    if not answered:
        raise ValueError("Yahoo returned no long history")
    return {"lines": lines}


def fetch_decade(context, known=None):
    """Ten years of months for each figure that takes its turn as the page's focus, dated."""
    return _histories({symbol: symbol for symbol in DATED_SYMBOLS}, {"range": "10y", "interval": "1mo"}, context, known,
                      lambda points: [[stamp, round(value, 4)] for stamp, value in points])


def fetch_coin_years(coins, context, known=None):
    """A year of daily closes for each coin the page lists that Yahoo quotes."""
    return _histories({coin: COIN_SYMBOLS[coin] for coin in coins if coin in COIN_SYMBOLS},
                      {"range": "1y", "interval": "1d"}, context, known,
                      lambda points: [round(value, 4) for value in downsample([value for _stamp, value in points])])


def valid_lines(data):
    lines = data.get("lines") if isinstance(data, dict) else None
    return isinstance(lines, dict) and bool(lines) and all(isinstance(line, list) and len(line) >= 2
                                                           for line in lines.values())
