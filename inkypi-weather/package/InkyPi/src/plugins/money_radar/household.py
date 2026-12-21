"""Money Radar's household numbers (家用): what borrowing, saving and filling up cost a household
on both sides of the Pacific, each from the institution that publishes it.

- the US 30-year fixed mortgage rate, Freddie Mac's weekly survey (PMMS);
- the latest 4-, 13- and 26-week Treasury bill auctions (TreasuryDirect), as investment rates;
- China's loan prime rates for one and five years (the interbank funding centre, chinamoney);
- the Bank of China's posted prices for a dollar remitted in or out (现汇买入 / 卖出);
- the retail price of 92# petrol in Beijing (the NDRC's price, as Eastmoney lists it);
- Shanghai's deferred gold contract Au(T+D) in yuan a gram (Sina's quote line).

Each is a feed of its own among the page's rotating feeds (extras.py): its own cache and life, so
one that fails only leaves its own row out of the card. ``get`` is extras' bounded GET.
"""

from __future__ import annotations

import csv
import re
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from .sources import _finite


SHANGHAI = ZoneInfo("Asia/Shanghai")
HOUR = 3600
# The feeds in the card's row order.
FEEDS = ("pmms", "tbills", "lpr", "boc_usd", "cn_fuel", "au_td")
# The card needs this many of its rows to take its turn.
MIN_ROWS = 3
FRESH_SECONDS = {"pmms": 24 * HOUR, "tbills": 12 * HOUR, "lpr": 24 * HOUR, "boc_usd": 3 * HOUR,
                 "cn_fuel": 24 * HOUR, "au_td": HOUR}
USABLE_SECONDS = {"pmms": 21 * 86400, "tbills": 14 * 86400, "lpr": 45 * 86400, "boc_usd": 3 * 86400,
                  "cn_fuel": 30 * 86400, "au_td": 4 * 86400}

# Freddie Mac publishes the whole survey since 1971 in one file (98 KB) each Thursday; only its
# end is asked for (a server that ignores the range sends it whole, which the cap allows).
PMMS_URL = "https://www.freddiemac.com/pmms/docs/PMMS_history.csv"
PMMS_TAIL_BYTES = 1024
PMMS_MAX_BYTES = 192 * 1024
PMMS_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
PMMS_RATE = re.compile(r"\d{1,2}(?:\.\d+)?")
# A week of bills is six auctions of 7 KB each (100 fields a row): twelve rows hold the last two
# auctions of every term shown.
TBILL_URL = "https://www.treasurydirect.gov/TA_WS/securities/auctioned"
TBILL_ROWS = 12
TBILL_MAX_BYTES = 256 * 1024
TBILL_TERMS = (("4-Week", "4周"), ("13-Week", "13周"), ("26-Week", "26周"))
LPR_URL = "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/LprHis"
LPR_DAYS = 150
BOC_URL = "https://www.boc.cn/sourcedb/whpj/"
BOC_MAX_BYTES = 96 * 1024
# The dollar's row of the board: 现汇买入, 现钞买入, 现汇卖出, 现钞卖出, 中行折算价 (yuan per 100 dollars).
BOC_ROW = re.compile(r"<tr[^>]*data-currency=['\"]美元['\"][^>]*>(.*?)</tr>", re.S)
BOC_CELL = re.compile(r"<td[^>]*>\s*([^<]*?)\s*</td>")
FUEL_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
FUEL_CITY = "北京"
GOLD_URL = "https://hq.sinajs.cn/list=gds_AUTD"
GOLD_REFERER = "https://finance.sina.com.cn/"
GOLD_LINE = re.compile(r'hq_str_gds_AUTD="([^"]*)"')
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _rate(value, low=0.0, high=30.0):
    number = _finite(value)
    return number if number is not None and low < number < high else None


# --- Freddie Mac: the 30-year fixed mortgage rate ---------------------------------------------

def normalize_pmms(text):
    """{date, rate, previous, rate15} from the end of the survey's history: the newest week's
    30-year rate, the week before's and the 15-year rate. The first line is dropped: a ranged
    reply starts mid-row (a whole file starts with its header)."""
    # Freddie Mac mixes bare and quoted CSV records. Discard the partial line
    # before parsing so an unmatched quote cannot swallow a complete record.
    rows = {}
    try:
        for row in csv.reader(str(text or "").splitlines()[1:], strict=True):
            if len(row) < 4:
                continue
            stamp, fixed30, _points, fixed15 = (field.strip() for field in row[:4])
            match = PMMS_DATE.fullmatch(stamp)
            if not match:
                continue
            month, day, year = map(int, match.groups())
            try:
                published = date(year, month, day)
            except ValueError:
                continue
            rate = _rate(fixed30) if PMMS_RATE.fullmatch(fixed30) else None
            rows[published] = (rate, _rate(fixed15) if PMMS_RATE.fullmatch(fixed15) else None)
    except csv.Error as exc:
        raise ValueError("Invalid Freddie Mac survey CSV") from exc
    if not rows:
        raise ValueError("Freddie Mac returned no survey rows")
    dates = sorted(rows)
    rate, rate15 = rows[dates[-1]]
    if rate is None:
        raise ValueError("Freddie Mac returned no current 30-year rate")
    return {"date": dates[-1].isoformat(), "rate": rate, "previous": rows[dates[-2]][0] if len(dates) > 1 else None,
            "rate15": rate15}


def fetch_pmms(get, context):
    return normalize_pmms(get(PMMS_URL, context, max_bytes=PMMS_MAX_BYTES, encoding="utf-8",
                              headers={"Range": f"bytes=-{PMMS_TAIL_BYTES}", "Accept": "text/csv"}))


def valid_pmms(data):
    if not isinstance(data, dict) or _rate(data.get("rate")) is None or not ISO_DAY.fullmatch(str(data.get("date"))):
        return False
    try:
        date.fromisoformat(str(data["date"]))
    except ValueError:
        return False
    return True


# --- TreasuryDirect: the latest bill auctions --------------------------------------------------

def normalize_tbills(payload):
    """{date, bills: [{term, label, rate, previous}]}: each shown term's newest auction as its
    investment rate (the yield a buyer earns; the quoted high rate is a bank discount) and the
    auction before's, in the page's order. A term without an auction is left out."""
    auctions = {}
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict) or row.get("type") != "Bill":
            continue
        day = str(row.get("issueDate") or "")[:10]
        rate = _rate(row.get("investmentRate")) or _rate(row.get("highRate"))
        if ISO_DAY.fullmatch(day) and rate is not None:
            auctions.setdefault(str(row.get("securityTerm") or ""), []).append((day, rate))
    bills = []
    for term, label in TBILL_TERMS:
        rows = sorted(auctions.get(term) or [], reverse=True)
        if rows:
            bills.append({"term": term, "label": label, "rate": rows[0][1], "date": rows[0][0],
                          "previous": rows[1][1] if len(rows) > 1 else None})
    if not bills:
        raise ValueError("TreasuryDirect returned no bill auctions")
    return {"date": max(bill["date"] for bill in bills), "bills": bills}


def fetch_tbills(get, context):
    return normalize_tbills(get(TBILL_URL, context, max_bytes=TBILL_MAX_BYTES, headers={"Accept": "application/json"},
                                params={"format": "json", "type": "Bill", "pagesize": TBILL_ROWS}))


def valid_tbills(data):
    bills = (data or {}).get("bills") if isinstance(data, dict) else None
    return isinstance(bills, list) and bool(bills) and all(
        isinstance(bill, dict) and bill.get("label") and _rate(bill.get("rate")) is not None for bill in bills)


# --- China's loan prime rates -----------------------------------------------------------------

def normalize_lpr(payload):
    """{date, one, five, one_before, five_before}: the newest monthly fixing and the one before."""
    rows = []
    for row in (payload.get("records") if isinstance(payload, dict) else None) or []:
        if not isinstance(row, dict):
            continue
        day, one, five = str(row.get("showDateCN") or ""), _rate(row.get("1Y")), _rate(row.get("5Y"))
        if ISO_DAY.fullmatch(day) and one is not None and five is not None:
            rows.append((day, one, five))
    rows.sort(reverse=True)
    if not rows:
        raise ValueError("chinamoney returned no loan prime rates")
    before = rows[1] if len(rows) > 1 else (None, None, None)
    return {"date": rows[0][0], "one": rows[0][1], "five": rows[0][2], "one_before": before[1],
            "five_before": before[2]}


def fetch_lpr(get, now, context):
    end = now.astimezone(SHANGHAI).date()
    return normalize_lpr(get(LPR_URL, context, max_bytes=64 * 1024, headers={"Accept": "application/json"}, params={
        "lang": "CN", "strStartDate": (end - timedelta(days=LPR_DAYS)).isoformat(), "strEndDate": end.isoformat()}))


def valid_lpr(data):
    return isinstance(data, dict) and _rate(data.get("one")) is not None and _rate(data.get("five")) is not None


# --- Bank of China: the dollar's posted prices ---------------------------------------------------

def normalize_boc_usd(text):
    """{date, buy, sell}: what the bank pays for and charges for 100 dollars remitted (现汇买入价,
    现汇卖出价), from the dollar's row of its board. A row that does not read as a quote (a missing
    cell, the two prices crossed or far apart) is refused rather than guessed at."""
    row = BOC_ROW.search(str(text or ""))
    cells = BOC_CELL.findall(row.group(1)) if row else []
    if len(cells) < 7:
        raise ValueError("Bank of China's board has no dollar row")
    buy, sell = _rate(cells[1], 300, 1500), _rate(cells[3], 300, 1500)
    if buy is None or sell is None or not buy < sell <= buy * 1.03:
        raise ValueError("Bank of China's dollar row is not a quote")
    day = re.match(r"(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})", cells[6])
    return {"date": f"{day.group(1)}-{int(day.group(2)):02d}-{int(day.group(3)):02d}" if day else "",
            "buy": buy, "sell": sell}


def fetch_boc_usd(get, context):
    return normalize_boc_usd(get(BOC_URL, context, max_bytes=BOC_MAX_BYTES, encoding="utf-8",
                                 headers={"Accept": "text/html"}))


def valid_boc_usd(data):
    if not isinstance(data, dict):
        return False
    buy, sell = _rate(data.get("buy"), 300, 1500), _rate(data.get("sell"), 300, 1500)
    return buy is not None and sell is not None and buy < sell


# --- China's retail petrol price ----------------------------------------------------------------

def normalize_cn_fuel(payload):
    """{date, city, price, change}: 92# petrol in yuan a litre after the newest adjustment and what
    that adjustment changed."""
    result = payload.get("result") if isinstance(payload, dict) else None
    rows = [row for row in (result.get("data") if isinstance(result, dict) else None) or [] if isinstance(row, dict)]
    rows.sort(key=lambda row: str(row.get("DIM_DATE") or ""), reverse=True)
    for row in rows:
        price, day = _rate(row.get("V92"), 2, 30), str(row.get("DIM_DATE") or "")[:10]
        if price is not None and ISO_DAY.fullmatch(day):
            change = _finite(row.get("ZDE92"))
            return {"date": day, "city": FUEL_CITY, "price": price,
                    "change": change if change is not None and abs(change) < 5 else None}
    raise ValueError("Eastmoney returned no petrol price")


def fetch_cn_fuel(get, context):
    return normalize_cn_fuel(get(FUEL_URL, context, max_bytes=32 * 1024, headers={"Accept": "application/json"}, params={
        "reportName": "RPTA_WEB_YJ_JH", "columns": "ALL", "filter": f'(CITYNAME="{FUEL_CITY}")',
        "sortColumns": "DIM_DATE", "sortTypes": -1, "pageSize": 3}))


def valid_cn_fuel(data):
    return isinstance(data, dict) and _rate(data.get("price"), 2, 30) is not None


# --- Shanghai gold: Au(T+D) ------------------------------------------------------------------------

def normalize_au_td(text):
    """{date, price, previous}: the deferred contract's last price in yuan a gram and the day
    before's settlement (the quote line's first and eighth fields)."""
    line = GOLD_LINE.search(str(text or ""))
    parts = line.group(1).split(",") if line else []
    price = _rate(parts[0], 100, 5000) if len(parts) >= 13 else None
    if price is None:
        raise ValueError("Sina returned no Au(T+D) quote")
    return {"date": parts[12] if ISO_DAY.fullmatch(parts[12]) else "", "price": price,
            "previous": _rate(parts[7], 100, 5000)}


def fetch_au_td(get, context):
    return normalize_au_td(get(GOLD_URL, context, max_bytes=8 * 1024, encoding="gb18030",
                               headers={"Referer": GOLD_REFERER}))


def valid_au_td(data):
    return isinstance(data, dict) and _rate(data.get("price"), 100, 5000) is not None


VALID = {"pmms": valid_pmms, "tbills": valid_tbills, "lpr": valid_lpr, "boc_usd": valid_boc_usd,
         "cn_fuel": valid_cn_fuel, "au_td": valid_au_td}


def ready_rows(feed_data):
    """The feeds with a reading to draw, in row order (``feed_data(name)`` gives a feed's data)."""
    return [name for name in FEEDS if VALID[name](feed_data(name))]
