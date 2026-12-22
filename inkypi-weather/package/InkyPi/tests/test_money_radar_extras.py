"""Money Radar's rotating feeds: CBOE positioning, China's indices, the central parity and the
retail chatter list."""

import sys
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.render_provenance import SourceProvenance  # noqa: E402
from plugins.money_radar import extra_panels, extras, household, sources  # noqa: E402
from plugins.money_radar import money_radar as money_module  # noqa: E402
from plugins.money_radar import render as money_render  # noqa: E402
from plugins.money_radar.money_radar import MoneyRadar  # noqa: E402
from utils.http_client import HttpStatusError  # noqa: E402
from utils.page_canvas import PageCanvas  # noqa: E402
from tests.test_http_client import FakeResponse, FakeSession  # noqa: E402
from utils.http_client import HttpClient  # noqa: E402

NOW = datetime(2026, 11, 11, 13, 0, tzinfo=sources.PACIFIC)
EXTRA_HTTP_GET = extras._get

# nfs.faireconomy.media/ff_calendar_thisweek.json, 2026-11-11 (rows of the week's 106).
PUT_CALL = {"ratios": [
    {"name": "TOTAL PUT/CALL RATIO", "value": "0.95"}, {"name": "INDEX PUT/CALL RATIO", "value": "1.02"},
    {"name": "EXCHANGE TRADED PRODUCTS PUT/CALL RATIO", "value": "1.04"},
    {"name": "EQUITY PUT/CALL RATIO", "value": "0.77"},
    {"name": "CBOE VOLATILITY INDEX (VIX) PUT/CALL RATIO", "value": "0.59"},
    {"name": "SPX + SPXW + SPXO PUT/CALL RATIO", "value": "1.11"}, {"name": "OEX PUT/CALL RATIO", "value": "0.00"}],
    "SUM OF ALL PRODUCTS": [{"name": "VOLUME", "call": 6632948, "put": 6319117, "total": 12952065}]}
# www.cboe.com/us/futures/market_statistics/settlement/csv?dt=2026-11-10 (the VIX futures, then
# the first of the other products).
VIX_CSV = """Product,Symbol,Expiration Date,Price
VX,VX45/X6,2026-11-11,19.9067
VX,VX/X6,2026-11-18,19.9067
VX,VX47/X6,2026-11-24,19.9067
VX,VX/Z6,2026-12-16,19.5125
VX,VX51/Z6,2026-12-23,19.5125
VX,VX/F7,2027-01-20,20.0385
VX,VX/G7,2027-02-17,20.3507
VX,VX/H7,2027-03-17,20.5457
VX,VX/J7,2027-04-21,20.8593
VX,VX/K7,2027-05-18,20.9492
VX,VX/M7,2027-06-16,21.00
VX,VX/N7,2027-07-21,21.325
VXM,VXM/X6,2026-11-18,19.9067
VA,VA/X6,2026-11-20,203.75
"""
# The same address for the running day, before its settlement: only the expiring weekly.
VIX_CSV_EARLY = "Product,Symbol,Expiration Date,Price\nVX,VX45/X6,2026-11-11,18.56\n"
# qt.gtimg.cn/q=s_sh000001,s_sz399001,s_sz399006,s_hkHSI,s_hkHSTECH, 2026-11-11 (GBK names).
CN_INDICES = (
    'v_s_sh000001="1~上证指数~000001~3680.64~16.92~0.46~433120083~73615479~~646127.31~ZS~";\n'
    'v_s_sz399001="51~深证成指~399001~11389.74~148.20~1.32~569401113~94012379~~385956.73~ZS~";\n'
    'v_s_sz399006="51~创业板指~399006~2572.07~77.67~3.11~184074734~47841677~~156129.27~ZS~";\n'
    'v_s_hkHSI="100~恒生指数~HSI~24315.920~-241.120~-0.98~18074914.7485~18074914.748~~0";\n'
    'v_s_hkHSTECH="100~恒生科技指数~HSTECH~4027.060~-57.390~-1.41~4839883.8013~4839883.801~~0";\n')
# www.chinamoney.com.cn/ags/ms/cm-u-bk-ccpr/CcprHisNew?...currency=USD/CNY (newest first).
PARITY = {"head": {"rep_code": "200"}, "data": {"currency": "USD/CNY", "total": 23}, "records": [
    {"date": "2026-11-11", "values": ["6.7191"]}, {"date": "2026-11-10", "values": ["6.7167"]},
    {"date": "2026-11-09", "values": ["6.7188"]}, {"date": "2026-11-06", "values": ["6.7168"]},
    {"date": "2026-11-05", "values": ["6.7156"]}, {"date": "bad", "values": ["6.7"]},
    {"date": "2026-11-04", "values": ["---"]}]}
# api.nasdaq.com/api/ipo/calendar?date=2026-11 (its upcoming table, one priced row).
# apewisdom.io/api/v1.0/filter/wallstreetbets/page/1, cut down.
CHATTER = {"count": 600, "pages": 6, "current_page": 1, "results": [
    {"rank": 1, "ticker": "NVDA", "name": "NVIDIA", "mentions": "2430", "upvotes": "9000", "rank_24h_ago": "1",
     "mentions_24h_ago": "1800"},
    {"rank": 2, "ticker": "AMD", "name": "AMD", "mentions": 535, "upvotes": 800, "rank_24h_ago": 4, "mentions_24h_ago": 300},
    {"rank": 3, "ticker": "NBIS", "name": "Nebius", "mentions": 476, "upvotes": 500, "rank_24h_ago": None,
     "mentions_24h_ago": None},
    {"rank": 4, "ticker": "SPY", "name": "SPDR S&P 500", "mentions": 281, "upvotes": 300, "rank_24h_ago": 3,
     "mentions_24h_ago": 400},
    {"rank": 5, "ticker": "not a ticker", "mentions": 100},
    {"rank": 6, "ticker": "MU", "name": "Micron", "mentions": 198, "upvotes": 100, "rank_24h_ago": 7, "mentions_24h_ago": 90}]}


# The household feeds, cut down from their replies of 2026-12-10.
# www.freddiemac.com/pmms/docs/PMMS_history.csv, its last bytes: the first line is cut mid-row.
PMMS_TAIL = ("1/5/2026,7.18,,6.57,,,,,\n11/25/2026,7.21,,6.54,,,,,\n12/3/2026,7.21,,6.5,,,,,\n"
             "12/10/2026,7.23,,6.51,,,,,\n")
# www.treasurydirect.gov/TA_WS/securities/auctioned?format=json&type=Bill (100 fields a row).
TBILLS = [
    {"type": "Bill", "securityTerm": "4-Week", "issueDate": "2026-12-15T00:00:00", "highRate": "4.105", "investmentRate": "4.175"},
    {"type": "Bill", "securityTerm": "8-Week", "issueDate": "2026-12-15T00:00:00", "highRate": "4.200", "investmentRate": "4.286"},
    {"type": "Bill", "securityTerm": "13-Week", "issueDate": "2026-12-10T00:00:00", "highRate": "4.255", "investmentRate": "4.361"},
    {"type": "Bill", "securityTerm": "26-Week", "issueDate": "2026-12-10T00:00:00", "highRate": "4.390", "investmentRate": ""},
    {"type": "Bill", "securityTerm": "4-Week", "issueDate": "2026-12-08T00:00:00", "highRate": "4.100", "investmentRate": "4.170"},
    {"type": "Bill", "securityTerm": "13-Week", "issueDate": "2026-12-03T00:00:00", "highRate": "4.220", "investmentRate": "4.325"},
    {"type": "Note", "securityTerm": "2-Year", "issueDate": "2026-12-01T00:00:00", "highRate": "4.9"}, "junk"]
# www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/LprHis (newest first).
LPR = {"records": [{"5Y": "3.50", "1Y": "3.00", "showDateCN": "2026-11-20"},
                   {"5Y": "3.60", "1Y": "3.00", "showDateCN": "2026-10-20"}, {"5Y": "x", "1Y": "3.00", "showDateCN": "bad"}]}
# www.boc.cn/sourcedb/whpj/: the board's rows (currency, 现汇买入, 现钞买入, 现汇卖出, 现钞卖出, 折算价, date, time).
BOC_BOARD = ("<table><tr data-currency='新台币'> <td>新台币</td> <td></td> <td>19.38</td> <td></td> <td>21.24</td> "
             "<td>20.22</td> <td class=\"pjrq\">2026/12/11 08:40:28</td> <td>08:40:28</td> </tr>\n"
             "<tr data-currency='美元'> <td>美元</td> <td>666.85</td> <td>666.85</td> <td>669.66</td> <td>669.66</td> "
             "<td>670.53</td> <td class=\"pjrq\">2026/12/11 08:40:28</td> <td>08:40:28</td> </tr></table>")
# datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPTA_WEB_YJ_JH (newest first).
CN_FUEL = {"result": {"data": [
    {"DIM_DATE": "2026-11-27 00:00:00", "CITYNAME": "北京", "V92": 8.02, "V95": 8.54, "ZDE92": -0.35},
    {"DIM_DATE": "2026-11-13 00:00:00", "CITYNAME": "北京", "V92": 8.37, "ZDE92": -0.52}]}, "success": True}
# hq.sinajs.cn/list=gds_AUTD (GB18030; last, -, bid, ask, high, low, time, previous settlement, open, ...).
AU_TD = 'var hq_str_gds_AUTD="800.21,0,800.21,801.24,823.12,798.60,02:19:04,811.37,811.20,10982,1.00,3.00,2026-12-11,黄金延期";\n'


def _context():
    return money_module.TaskContext.never_cancelled(deadline_monotonic=1e12)


def _result(data, state="fresh_cache"):
    return {"data": data, "state": state, "error": "", "fetched_at": NOW.isoformat()}


def _all_extras():
    """Every rotating feed as its normalised reading of the fixtures above."""
    return {
        "put_call": _result(extras.normalize_put_call(PUT_CALL, "2026-11-10")),
        "vix_curve": _result(extras.normalize_vix_curve(VIX_CSV, "2026-11-10")),
        "cn_indices": _result(extras.normalize_cn_indices(CN_INDICES)),
        "parity": _result(extras.normalize_parity(PARITY)),
        "chatter": _result(extras.normalize_chatter(CHATTER)),
        "pmms": _result(household.normalize_pmms(PMMS_TAIL)),
        "tbills": _result(household.normalize_tbills(TBILLS)),
        "lpr": _result(household.normalize_lpr(LPR)),
        "boc_usd": _result(household.normalize_boc_usd(BOC_BOARD)),
        "cn_fuel": _result(household.normalize_cn_fuel(CN_FUEL)),
        "au_td": _result(household.normalize_au_td(AU_TD)),
    }


def _slot_time(panel):
    """The start of a three-hour slot from NOW on that schedules ``panel`` on the yield-curve card."""
    first = int(NOW.timestamp() // extras.SLOT_SECONDS)
    for index in range(first, first + len(extras.SLOT_A)):
        if extras.SLOT_A[index % len(extras.SLOT_A)] == panel:
            return datetime.fromtimestamp(index * extras.SLOT_SECONDS, sources.PACIFIC)
    raise AssertionError(panel)


def _schedule(monkeypatch, panel):
    """Make the slot of every moment the one that schedules ``panel``."""
    index = int(_slot_time(panel).timestamp() // extras.SLOT_SECONDS)
    monkeypatch.setattr(extras, "slot_index", lambda _now: index)


# --- parsers --------------------------------------------------------------------------------

def test_cboe_put_call_ratios_and_the_vix_futures_curve():
    ratios = extras.normalize_put_call(PUT_CALL, "2026-11-10")
    curve = extras.normalize_vix_curve(VIX_CSV, "2026-11-10")

    assert ratios == {"date": "2026-11-10", "ratios": {"total": 0.95, "index": 1.02, "etp": 1.04, "equity": 0.77,
                                                        "vix": 0.59, "spx": 1.11}}
    # Only the monthly VIX futures make the curve: no weeklies, minis or other products.
    assert [point["month"] for point in curve["points"]] == [11, 12, 1, 2, 3, 4, 5, 6, 7]
    assert curve["points"][0] == {"expiry": "2026-11-18", "month": 11, "price": 19.9067}
    assert curve["points"][-1]["price"] == 21.325 and curve["date"] == "2026-11-10"
    assert extras.valid_put_call(ratios) and extras.valid_vix_curve(curve)
    # The running day's file holds only the expiring weekly until the settlement is published.
    with pytest.raises(ValueError):
        extras.normalize_vix_curve(VIX_CSV_EARLY, "2026-11-11")
    with pytest.raises(ValueError):
        extras.normalize_put_call({"ratios": [{"name": "OEX PUT/CALL RATIO", "value": "0.00"}]}, "2026-11-10")


def test_cboe_files_are_dated_and_the_newest_published_day_is_asked_once(monkeypatch):
    # 13:00 Pacific on Wednesday is before that day's files; the candidates start at Tuesday.
    assert extras.cboe_days(NOW)[:3] == ["2026-11-10", "2026-11-09", "2026-11-06"]
    evening = NOW.replace(hour=18)
    assert extras.cboe_days(evening)[:2] == ["2026-11-11", "2026-11-10"]
    saturday = datetime(2026, 11, 14, 9, 0, tzinfo=sources.PACIFIC)
    assert extras.cboe_days(saturday)[0] == "2026-11-13"

    asked = []

    def fake_get(url, _context, **_kwargs):
        asked.append(url)
        if "2026-11-11" in url:
            raise HttpStatusError("GET", url, 403)
        return PUT_CALL

    monkeypatch.setattr(extras, "_get", fake_get)
    missed = {}
    with pytest.raises(HttpStatusError):
        extras.fetch_put_call(evening, None, known={}, missed=missed)
    # The missing day is remembered, so the next refresh asks for the day before: one request each.
    assert list(missed) == ["2026-11-11"] and len(asked) == 1
    data = extras.fetch_put_call(evening, None, known={}, missed=missed)
    assert data["date"] == "2026-11-10" and len(asked) == 2
    # Nothing newer than the kept reading can exist yet: it is kept without a request.
    assert extras.fetch_put_call(evening, None, known=data, missed=missed) == data and len(asked) == 2
    # A miss is forgotten after a few hours, when the day's file may have been published.
    later = {"2026-11-11": (evening - timedelta(seconds=extras.MISSED_DAY_SECONDS + 60)).isoformat()}
    with pytest.raises(HttpStatusError):
        extras.fetch_put_call(evening, None, known=data, missed=later)
    assert len(asked) == 3 and "2026-11-11" in asked[-1]


def test_chinas_indices_and_the_central_parity():
    indices = extras.normalize_cn_indices(CN_INDICES)
    parity = extras.normalize_parity(PARITY)

    assert [(row["name"], row["last"], row["pct"]) for row in indices["indices"]] == [
        ("上证", 3680.64, 0.46), ("深成", 11389.74, 1.32), ("创业板", 2572.07, 3.11), ("恒生", 24315.92, -0.98),
        ("恒生科技", 4027.06, -1.41)]
    assert indices["indices"][3]["change"] == -241.12 and extras.valid_cn_indices(indices)
    with pytest.raises(ValueError):
        extras.normalize_cn_indices('v_pv_none_match="1";')
    # Oldest first, the unreadable rows left out.
    assert parity == {"date": "2026-11-11", "series": [["2026-11-05", 6.7156], ["2026-11-06", 6.7168],
                                                       ["2026-11-09", 6.7188], ["2026-11-10", 6.7167],
                                                       ["2026-11-11", 6.7191]]}
    assert extras.parity_reading(parity) == (6.7191, pytest.approx(24.0), [6.7156, 6.7168, 6.7188, 6.7167, 6.7191])
    assert extras.parity_reading({}) is None and extras.valid_parity(parity)
    with pytest.raises(ValueError):
        extras.normalize_parity({"records": [{"date": "2026-11-11", "values": ["6.7191"]}]})


# --- rotation -------------------------------------------------------------------------------

def test_the_yield_curve_card_takes_turns_every_three_hours():
    moments = [NOW + timedelta(seconds=step * extras.SLOT_SECONDS) for step in range(6)]
    scheduled = [extras.slot_panel(moment) for moment in moments]

    assert extras.SLOT_A == ("curve", "volatility", "china", "household")
    first = extras.SLOT_A.index(scheduled[0])
    assert scheduled == [extras.SLOT_A[(first + step) % 4] for step in range(6)]
    assert extras.slot_panel(moments[0] + timedelta(minutes=30)) in (scheduled[0], scheduled[1])
    # Of the lists that shared the holdings card for a day, only the retail chatter is kept: it
    # takes turns with the holdings news.
    assert extras.FEEDS == ("put_call", "vix_curve", "cn_indices", "parity", "chatter", *household.FEEDS)
    assert extras.SLOT_B == ("chatter", "news") and not hasattr(extras, "fetch_wire")
    assert [extras.list_panel(moment) for moment in moments[:4]] in (["chatter", "news"] * 2, ["news", "chatter"] * 2)


def test_the_chatter_list_gives_its_turn_to_the_news_without_its_ranking(monkeypatch):
    full = _all_extras()
    monkeypatch.setattr(extras, "slot_index", lambda _now: 0)
    assert extras.shown_list(full, NOW) == "chatter"
    assert extras.shown_list({**full, "chatter": _result({}, "unavailable")}, NOW) == "news"
    assert extras.shown_list(None, NOW) == "news"
    short = {"tickers": full["chatter"]["data"]["tickers"][:extras.CHATTER_MIN - 1]}
    assert extras.shown_list({**full, "chatter": _result(short)}, NOW) == "news"
    monkeypatch.setattr(extras, "slot_index", lambda _now: 1)
    assert extras.shown_list(full, NOW) == "news"


def test_the_chatter_ranking_normalizes_and_keeps_the_logos_it_already_has(monkeypatch):
    chatter = extras.normalize_chatter(CHATTER)
    assert [row["ticker"] for row in chatter["tickers"]] == ["NVDA", "AMD", "NBIS", "SPY", "MU"]
    assert chatter["tickers"][0] == {"ticker": "NVDA", "mentions": 2430, "rank": 1, "rank_before": 1,
                                     "mentions_before": 1800}
    assert [extras.rank_move(row) for row in chatter["tickers"]] == [0, 2, None, -1, 1]
    assert extras.valid_chatter(chatter) and not extras.valid_chatter({"tickers": []})
    with pytest.raises(ValueError):
        extras.normalize_chatter({"results": [{"ticker": "??", "mentions": 1, "rank": 1}]})

    asked = []
    monkeypatch.setattr(extras, "_get", lambda *_args, **_kwargs: CHATTER)
    monkeypatch.setattr(extras, "_ticker_logo", lambda ticker, _context: asked.append(ticker) or f"logo-{ticker}")
    monkeypatch.setattr(extras, "TICKER_LOGOS", 4)
    first = extras.fetch_chatter(None)
    # The list's first four have their logos; the fifth is not asked for.
    assert asked == ["NVDA", "AMD", "NBIS", "SPY"] and "logo" not in first["tickers"][4]
    assert first["tickers"][1]["logo"] == "logo-AMD" and extras.valid_chatter(first)
    # The next reading asks only for the tickers it has no logo for ("" counts: there is none).
    first["tickers"][2]["logo"] = ""
    asked.clear()
    again = extras.fetch_chatter(None, {"tickers": first["tickers"][1:]})
    assert asked == ["NVDA"] and again["tickers"][2]["logo"] == ""


def test_a_ticker_logo_is_read_from_the_image_host_and_kept_small(monkeypatch):
    import base64
    import io

    from PIL import Image

    art = Image.new("RGBA", (250, 250), (0, 0, 0, 0))
    art.paste((118, 185, 0, 255), (25, 75, 225, 175))
    out = io.BytesIO()
    art.save(out, format="PNG")
    asked = []

    class Client:
        def request_bytes(self, method, url, **_options):
            asked.append(url)
            if "MISSING" in url:
                raise HttpStatusError("GET", url, 404)
            return type("Reply", (), {"data": out.getvalue()})()

    monkeypatch.setattr(extras, "get_http_client", lambda: Client())
    logo = Image.open(io.BytesIO(base64.b64decode(extras._ticker_logo("NVDA", None))))
    # Its transparent margin is cut and the mark kept at most TICKER_LOGO_PIXELS a side.
    assert logo.size == (extras.TICKER_LOGO_PIXELS, extras.TICKER_LOGO_PIXELS // 2)
    assert asked == ["https://images.financialmodelingprep.com/symbol/NVDA.png"]
    assert extras._ticker_logo("MISSING", None) == ""


def test_a_panel_without_its_data_gives_its_turn_to_the_next(monkeypatch):
    full = _all_extras()
    _schedule(monkeypatch, "china")

    assert extras.shown_panel(full, NOW) == "china"
    # Without the indices the turn passes to the next card that has its data: the household
    # numbers, and without those the yield curve.
    assert extras.shown_panel({**full, "cn_indices": _result({}, "unavailable")}, NOW) == "household"
    markets_only = {name: result for name, result in full.items() if name not in household.FEEDS}
    assert extras.shown_panel({**markets_only, "cn_indices": _result({}, "unavailable")}, NOW) == "curve"
    # Nothing at all: the page is the one it was.
    assert extras.shown_panel({}, NOW) == "curve"
    _schedule(monkeypatch, "volatility")
    assert extras.shown_panel(None, NOW) == "curve"
    # The volatility card needs the curve; the ratios are an extra on it.
    assert extras.shown_panel({"vix_curve": full["vix_curve"]}, NOW) == "volatility"
    assert extras.shown_panel({"put_call": full["put_call"]}, NOW) == "curve"
    assert extras.shown_panel({"put_call": full["put_call"], "cn_indices": full["cn_indices"]}, NOW) == "china"


# --- loading --------------------------------------------------------------------------------

def _fetchers(monkeypatch, calls, failing=()):
    """Stand-ins for every feed's fetch that record their name; ``failing`` ones raise."""
    readings = _all_extras()

    def fetcher(name):
        def fetch(*_args, **_kwargs):
            calls.append(name)
            if name in failing:
                raise HttpStatusError("GET", name, 503)
            return readings[name]["data"]
        return fetch

    for name in extras.FEEDS:
        monkeypatch.setattr(extras, f"fetch_{name}", fetcher(name))


def _rotating_only(monkeypatch):
    """Leave the standing feeds (extras.STEADY) out of the loader."""
    monkeypatch.setattr(extras, "_steady_sources", lambda *_args: {})


def _book(tmp_path):
    return money_module.SourceBook(tmp_path / "sources", money_module.CACHE_BUDGET, schema=money_module.CACHE_SCHEMA)


@pytest.mark.parametrize("feed", extras.FEEDS)
def test_retry_after_stays_within_the_rotating_sources_budget(monkeypatch, tmp_path, feed):
    _rotating_only(monkeypatch)
    response = FakeResponse(503, headers={"Retry-After": "30"})
    session = FakeSession([response])
    monkeypatch.setattr(extras, "_get", EXTRA_HTTP_GET)
    monkeypatch.setattr(extras, "get_http_client", lambda: HttpClient(session=session))
    monkeypatch.setattr(extras, "_due", lambda _read, feeds, *_args: feed if feed in feeds else None)
    parent = money_module.TaskContext.never_cancelled(deadline_monotonic=120, clock=lambda: 0)

    loaded = extras.load(_book(tmp_path), NOW, allow_network=True, context=parent)

    assert loaded[feed]["error"] == "source_deadline"
    assert loaded[feed]["state"] == "unavailable"
    assert len(session.calls) == 1 and response.closed
    assert parent.remaining_seconds() == 120


def test_a_refresh_fetches_at_most_one_rotating_feed_and_those_on_show_first(monkeypatch, tmp_path):
    _rotating_only(monkeypatch)
    calls = []
    _fetchers(monkeypatch, calls)
    book = _book(tmp_path)
    moment = _slot_time("volatility")
    order = []
    for step in range(len(extras.FEEDS)):
        calls.clear()
        loaded = extras.load(book, moment + timedelta(minutes=step), allow_network=True, context=_context())
        assert len(calls) == 1 and set(loaded) == set(extras.FEEDS)
        order.extend(calls)

    # Each refresh brought one feed: first the ones this slot shows .
    assert sorted(order) == sorted(extras.FEEDS)
    shown = extras.shown_feeds(moment)
    assert {"vix_curve", "put_call"} <= shown and not {"cn_indices", "parity"} & shown
    rotating = shown - set(extras.STEADY)
    assert set(order[:len(rotating)]) == rotating
    assert all(result["state"] in ("live", "fresh_cache") for result in loaded.values())
    # Everything is fresh now: the next refresh asks nobody, and a hidden feed (the indices, an
    # hour's life) waits three hours however short its own life.
    calls.clear()
    extras.load(book, moment + timedelta(minutes=20), allow_network=True, context=_context())
    extras.load(book, moment + timedelta(minutes=100), allow_network=True, context=_context())
    assert calls == []


def test_a_redraw_from_cache_fetches_nothing(monkeypatch, tmp_path):
    calls = []
    _fetchers(monkeypatch, calls)

    loaded = extras.load(_book(tmp_path), NOW, allow_network=False, context=_context())

    assert calls == [] and all(result["state"] == "unavailable" for result in loaded.values())


def test_a_failing_feed_keeps_its_last_reading_and_waits_before_its_next_try(monkeypatch, tmp_path):
    _rotating_only(monkeypatch)
    calls = []
    _fetchers(monkeypatch, calls)
    # The chatter list stays out of this: it is fresh for the whole test.
    monkeypatch.setitem(extras.FRESH_SECONDS, "chatter", 86400)
    book = _book(tmp_path)
    moment = _slot_time("china")
    # China's markets keep the card for the whole test (three hours on, the next card's feeds
    # would be the ones on show).
    _schedule(monkeypatch, "china")
    for step in range(len(extras.FEEDS)):
        extras.load(book, moment + timedelta(minutes=step), allow_network=True, context=_context())
    _fetchers(monkeypatch, calls, failing=("cn_indices",))

    calls.clear()
    later = moment + timedelta(minutes=70)
    loaded = extras.load(book, later, allow_network=True, context=_context())
    # The indices failed: the page keeps the last ones, marked stale for nobody but themselves.
    assert calls == ["cn_indices"] and loaded["cn_indices"]["state"] == "stale_cache"
    assert loaded["cn_indices"]["data"]["indices"]
    # They are not asked again at once, so they cannot take every refresh's one request.
    calls.clear()
    extras.load(book, later + timedelta(minutes=30), allow_network=True, context=_context())
    assert "cn_indices" not in calls
    calls.clear()
    retry = later + timedelta(seconds=extras.RETRY_SECONDS + 60)
    # A refresh with no time left for it is no failure of the feed's: it is asked at the next one.
    spent = money_module.TaskContext.never_cancelled(deadline_monotonic=1.0, clock=lambda: 0.0)
    assert extras.load(book, retry, allow_network=True, context=spent)["cn_indices"]["error"] == "deadline_budget"
    extras.load(book, retry + timedelta(minutes=30), allow_network=True, context=_context())
    assert calls == ["cn_indices"]


def _fake_core(monkeypatch):
    monkeypatch.setattr(sources, "fetch_markets", lambda _ctx: {"quotes": {
        symbol: {"last": value, "month_ago": value - 0.1, "series": [value - 0.1, value]}
        for symbol, value in (("^IRX", 4.06), ("^FVX", 4.97), ("^TNX", 5.15), ("^TYX", 5.44),
                              ("DX-Y.NYB", 101.7), ("GC=F", 4153.0))}})
    monkeypatch.setattr(sources, "fetch_fx", lambda *_args: {"base": "USD", "date": "2026-11-11", "series": {
        "CNY": [["2026-10-12", 6.7], ["2026-11-11", 6.6761]], "EUR": [["2026-11-11", 0.86]]}})
    monkeypatch.setattr(sources, "fetch_crypto", lambda *_args: {"coins": [
        {"id": "bitcoin", "symbol": "BTC", "name": "Bitcoin", "price": 84476.0, "change_24h": 2.4,
         "change_7d": 3.5, "sparkline": [1, 2, 3]}]})
    monkeypatch.setattr(sources, "fetch_news", lambda *_args: {"items": [
        {"title": "Tesla to report earnings", "time": "2026-11-11T20:05:00+00:00", "symbol": "TSLA"}]})
    monkeypatch.setattr(sources, "fetch_macro", lambda *_args: {
        "source": "BLS", "cpi": {"value": 3.7, "previous": 3.4, "period": "2026-09"},
        "unemployment": {"value": 4.2, "previous": 4.1, "period": "2026-09"}})
    monkeypatch.setattr(sources, "fetch_fear_greed", lambda _ctx: {"score": 34.6, "week": 16.7, "month": 30.3})
    monkeypatch.setattr(sources, "fetch_trending", lambda *_args: {"coins": [{"id": "x", "symbol": "X", "logo": ""}]})
    monkeypatch.setattr(sources, "fetch_nasdaq_earnings", lambda day, *_args: {"items": [], "date": day})


def test_put_call_denial_waits_for_its_own_retry_and_keeps_core_data(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(money_module, "read_contexts", lambda *a, **kw: [])
    _fake_core(monkeypatch)
    calls = []
    _fetchers(monkeypatch, calls)
    monkeypatch.setattr(extras, "shown_feeds", lambda now: {"put_call"})

    def put_call(*args):
        calls.append("put_call")
        if calls.count("put_call") == 1:
            raise HttpStatusError("GET", "https://example.test/?token=hidden", 403)
        return _all_extras()["put_call"]["data"]

    monkeypatch.setattr(extras, "fetch_put_call", put_call)
    plugin = MoneyRadar({"id": "money_radar"})
    caplog.set_level("INFO")
    for minutes, state in ((0, "unavailable"), (20, "unavailable"), (121, "live")):
        payload = plugin._payload({}, None, NOW + timedelta(minutes=minutes), allow_network=True, context=_context())
        assert payload["extras"]["put_call"]["state"] == state
        assert payload["provenance"] in (SourceProvenance.LIVE, SourceProvenance.FRESH_CACHE)
    assert len(calls) == 3 and calls[0] == calls[2] == "put_call" and calls[1] != "put_call"
    assert "HTTP 403" in caplog.text and "group=put_call" in caplog.text and "hidden" not in caplog.text


def test_the_rotating_feeds_never_mark_the_page_stale_or_failed(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(money_module, "read_contexts", lambda *_args, **_kwargs: [])
    _fake_core(monkeypatch)
    calls = []
    _fetchers(monkeypatch, calls, failing=tuple(extras.FEEDS))
    plugin = MoneyRadar({"id": "money_radar"})

    payload = plugin._payload({}, None, NOW, allow_network=True, context=_context())

    # One feed was tried and failed; every core feed is live, and so is the page.
    assert len(calls) == 1 and payload["provenance"] is SourceProvenance.LIVE
    assert all(result["state"] == "unavailable" for result in payload["extras"].values())
    image = money_render.render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW)
    plain = money_render.render_page((800, 480), {key: value for key, value in payload.items() if key != "extras"},
                                     {"_inkypi_theme": {"mode": "day"}}, NOW)
    # With no rotating feed at hand the page is drawn exactly as it was.
    assert image.tobytes() == plain.tobytes()


# --- drawing --------------------------------------------------------------------------------

def _core_payload():
    quotes = {symbol: {"last": value, "month_ago": value - 0.1, "series": [value - 0.1, value]}
              for symbol, value in (("^IRX", 4.06), ("^FVX", 4.97), ("^TNX", 5.15), ("^TYX", 5.44),
                                    ("DX-Y.NYB", 101.7), ("GC=F", 4153.0))}
    news = [{"symbol": "AAPL", "title": f"Story {index}", "time": "2026-11-11T20:05:00+00:00"} for index in range(8)]
    return {
        "markets": {"data": {"quotes": quotes}},
        "fx": {"data": {"series": {"CNY": [[f"2026-10-{day:02d}", 6.66 + day / 1000] for day in range(12, 31)]}}},
        "crypto": {"data": {"coins": []}}, "trending": {"data": {}},
        "macro": {"data": {"source": "BLS", "cpi": {"value": 3.7, "previous": 3.4, "period": "2026-09"},
                           "unemployment": {"value": 4.2, "previous": 4.1, "period": "2026-09"}}},
        "fear_greed": {"data": {"score": 34.6, "week": 16.7, "month": 30.3}},
        "news": {"data": {"items": news}},
        "earnings": {"state": "live", "data": {"items": [], "source": "nasdaq", "days": 5}},
        "filings": {"state": "disabled", "data": {}},
        "symbols": ["AAPL", "NVDA", "MSFT"], "symbols_from_portfolio": False,
    }


def _logo_base64(colour):
    import base64
    import io

    from PIL import Image

    out = io.BytesIO()
    art = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    art.paste(colour, (4, 4, 28, 28))
    art.save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def test_a_refresh_reads_each_feeds_kept_file_once(monkeypatch, tmp_path):
    _rotating_only(monkeypatch)
    from collections import Counter

    _fetchers(monkeypatch, [])
    book = _book(tmp_path)
    moment = _slot_time("volatility")
    for step in range(len(extras.FEEDS)):
        extras.load(book, moment + timedelta(minutes=step), allow_network=True, context=_context())
    reads = Counter()
    read = book.read
    monkeypatch.setattr(book, "read", lambda spec: reads.update([spec.name]) or read(spec))

    extras.load(book, moment + timedelta(minutes=len(extras.FEEDS)), allow_network=True, context=_context())

    # Choosing the feed to fetch and loading it share one read of each kept file.
    assert {reads[name] for name in extras.FEEDS} == {1}

    reads.clear()
    cached = extras.load(book, moment + timedelta(minutes=len(extras.FEEDS)), allow_network=False,
                         context=_context())
    assert {reads[name] for name in extras.FEEDS} == {1}
    assert {result["state"] for result in cached.values()} <= {"fresh_cache", "stale_cache", "unavailable"}


# --- the household numbers ---------------------------------------------------------------------

def test_the_household_feeds_read_their_publishers_replies():
    assert household.normalize_pmms(PMMS_TAIL) == {"date": "2026-12-10", "rate": 7.23, "previous": 7.21, "rate15": 6.51}
    bills = household.normalize_tbills(TBILLS)
    # Each term's newest auction as its investment rate (the high rate where that is missing), with the one before.
    assert [(bill["label"], bill["rate"], bill["previous"]) for bill in bills["bills"]] == [
        ("4周", 4.175, 4.17), ("13周", 4.361, 4.325), ("26周", 4.39, None)]
    assert household.normalize_lpr(LPR) == {"date": "2026-11-20", "one": 3.0, "five": 3.5, "one_before": 3.0,
                                            "five_before": 3.6}
    assert household.normalize_boc_usd(BOC_BOARD) == {"date": "2026-12-11", "buy": 666.85, "sell": 669.66}
    assert household.normalize_cn_fuel(CN_FUEL) == {"date": "2026-11-27", "city": "北京", "price": 8.02, "change": -0.35}
    assert household.normalize_au_td(AU_TD) == {"date": "2026-12-11", "price": 800.21, "previous": 811.37}
    for name, reading in _all_extras().items():
        if name in household.FEEDS:
            assert household.VALID[name](reading["data"]), name
            assert not household.VALID[name]({}), name


@pytest.mark.parametrize("normalize, reply", [
    (household.normalize_pmms, "date,pmms30\n"), (household.normalize_tbills, [{"type": "Note"}]),
    (household.normalize_lpr, {"records": []}), (household.normalize_cn_fuel, {"result": None}),
    (household.normalize_au_td, 'var hq_str_gds_AUTD="";'),
    # A board whose dollar row lost a price, or whose prices are crossed, is refused rather than guessed at.
    (household.normalize_boc_usd, BOC_BOARD.replace("<td>669.66</td> <td>669.66</td>", "<td></td> <td>669.66</td>")),
    (household.normalize_boc_usd, BOC_BOARD.replace("<td>666.85</td> <td>666.85</td>", "<td>766.85</td> <td>666.85</td>")),
    (household.normalize_boc_usd, "<html>maintenance</html>")])
def test_a_household_reply_without_its_figure_is_refused(normalize, reply):
    with pytest.raises(ValueError):
        normalize(reply)


def test_the_mortgage_survey_is_asked_for_its_last_bytes_only():
    asked = []

    def get(url, _context, **options):
        asked.append((url, options))
        return PMMS_TAIL

    assert household.fetch_pmms(get, _context())["rate"] == 7.23
    assert asked[0][0] == household.PMMS_URL and asked[0][1]["headers"]["Range"] == "bytes=-1024"
    assert asked[0][1]["max_bytes"] == household.PMMS_MAX_BYTES


@pytest.mark.parametrize("first", [
    '6.48","","5.79"',  # Range starts inside a quoted row.
    'date,pmms30,pmms30p,pmms15,pmms15p,pmms51,pmms51p,pmms51m,pmms51spread',
])
def test_pmms_accepts_mixed_csv_quoting_and_keeps_distinct_weeks(first):
    tail = '\r\n'.join((first, '12/3/2026,7.21,,6.5,,,,,',
                       '"12/17/2026","7.15","","6.55","","","",""',
                       '"12/10/2026","7.23","0.5","6.51","","","",""',
                       '"12/17/2026","7.15","","6.55","","","",""'))
    assert household.normalize_pmms(tail) == {
        "date": "2026-12-17", "rate": 7.15, "previous": 7.23, "rate15": 6.55}


def test_pmms_ignores_partial_first_row_and_does_not_read_points_as_a_rate():
    tail = '1/05/2026,7.18,,6.57,,,,,\n"11/25/2026","7.21","0.73",""\n'
    assert household.normalize_pmms(tail) == {
        "date": "2026-11-25", "rate": 7.21, "previous": None, "rate15": None}


@pytest.mark.parametrize("row", ['"02/30/2026","7.15","","6.55"', '"12/17/26","7.15","","6.55"',
                                 '"12/17/2026","NaN","","6.55"', '"12/17/2026","7.15","","6.55'])
def test_pmms_rejects_broken_dates_rates_and_quotes(row):
    with pytest.raises(ValueError):
        household.normalize_pmms("cut\n" + row)


def test_pmms_neither_promotes_an_older_row_nor_accepts_an_impossible_cached_date():
    with pytest.raises(ValueError):
        household.normalize_pmms(PMMS_TAIL + '"12/17/2026","N/A","","6.55"')
    assert not household.valid_pmms({"date": "2026-02-30", "rate": 7.15})
