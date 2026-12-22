"""Money Radar's slow public figures and Kalshi's board: what each reading keeps and what it refuses."""

import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.money_radar import kalshi, public_figures  # noqa: E402
from runtime.refresh_contracts import TaskContext  # noqa: E402

NOW = datetime(2026, 12, 22, 20, 0, tzinfo=timezone.utc)
# The table page's shape: a stub cell holding a nested table, then one cell per week, then history.
EIA_PAGE = """<table><tr><th class="Series5">09/21/26</th><th class="Series5">09/28/26</th>
<th class="Series5">10/05/26</th><th class="Series5">10/12/26</th><th class="Series5">10/19/26</th>
<th class="Series5">10/26/26</th><th class="Cross">View<br>History</th></tr>
<tr class="DataRow"><td class="DataStub"><table class="data2"><tr><td></td><td class="DataStub1">Gasoline - All Grades</td>
</tr></table></td><td class="DataB">6.112</td><td class="DataB">6.300</td><td class="DataB">6.335</td>
<td class="DataB">6.216</td><td class="DataB">6.145</td><td class="Current2">6.003</td>
<td class="DataHist"><a href="./hist/LeafHandler.ashx?n=PET&s=EMM_EPM0_PTE_SCA_DPG&f=W">2000-2026</a></td></tr>
<tr class="DataRow"><td class="DataStub"><table class="data2"><tr><td></td><td class="DataStub1">Regular</td>
</tr></table></td><td class="DataB">6.003</td><td class="DataB">6.189</td><td class="DataB">6.227</td>
<td class="DataB">6.104</td><td class="DataB">NA</td><td class="Current2">5.888</td>
<td class="DataHist"><a href="./hist/LeafHandler.ashx?n=PET&s=EMM_EPMR_PTE_SCA_DPG&f=W">2000-2026</a></td></tr>
</table>"""
DEBT = {"data": [
    {"record_date": "2026-10-28", "tot_pub_debt_out_amt": "40551054852362.41", "debt_held_public_amt": "32671924859186.91",
     "intragov_hold_amt": "7879129993175.50"},
    {"record_date": "2026-10-29", "tot_pub_debt_out_amt": "40593637262883.48", "debt_held_public_amt": "32712190190967.42",
     "intragov_hold_amt": "7881447071916.06"}]}
MOOD = {"data": [{"value": "26", "value_classification": "Fear", "timestamp": "1793664000"},
                       {"value": "51", "value_classification": "Neutral", "timestamp": "1793232000"},
                       {"value": "abc", "timestamp": "1793145600"}]}


def _context():
    return TaskContext(threading.Event(), time.monotonic() + 30, time.monotonic)


def test_eia_table_gives_california_regular_gasoline_by_week():
    weeks = public_figures.normalize_gas(EIA_PAGE)["weeks"]

    # The all-grades row above is not regular gasoline; a week EIA marks NA is skipped.
    assert weeks == [{"week": "2026-09-21", "price": 6.003}, {"week": "2026-09-28", "price": 6.189},
                     {"week": "2026-10-05", "price": 6.227}, {"week": "2026-10-12", "price": 6.104},
                     {"week": "2026-10-26", "price": 5.888}]
    assert public_figures.valid_gas({"weeks": weeks}) and not public_figures.valid_gas({"weeks": weeks[:1]})
    with pytest.raises(ValueError):
        public_figures.normalize_gas(EIA_PAGE.replace("EMM_EPMR_PTE_SCA_DPG", "OTHER"))


def test_the_debt_reads_its_total_and_the_day_before():
    debt = public_figures.normalize_debt(DEBT)

    assert debt["date"] == "2026-10-29" and round(debt["total"] - debt["previous_total"]) == 42582410521
    assert public_figures.normalize_debt({"data": DEBT["data"][:1]})["previous_total"] is None
    with pytest.raises(ValueError):
        public_figures.normalize_debt({"data": [{"record_date": "2026-10-29", "tot_pub_debt_out_amt": "n/a"}]})


def test_the_crypto_mood_keeps_its_days_newest_first_with_chinese_names():
    assert public_figures.normalize_crypto_mood(MOOD)["days"] == [
        {"value": 26, "name": "恐惧", "day": "2026-11-03"}, {"value": 51, "name": "中性", "day": "2026-10-29"}]
    with pytest.raises(ValueError):
        public_figures.normalize_crypto_mood({"data": [{"value": "140", "timestamp": "1793664000"}]})


def _market(strike=None, last=None, **more):
    market = {"strike_type": "greater", "floor_strike": strike, **more}
    return market if last is None else {**market, "last_price_dollars": str(last)}


def test_a_market_that_never_traded_reads_from_a_tight_quote_and_never_as_nought():
    assert kalshi.market_chance({"last_price_dollars": "0.42"}) == 0.42
    assert kalshi.market_chance({"last_price_dollars": "0", "yes_bid_dollars": "0.98", "yes_ask_dollars": "1"}) == 0.99
    assert kalshi.market_chance({"last_price_dollars": "0", "yes_bid_dollars": "0", "yes_ask_dollars": "1"}) is None
    assert kalshi.market_chance({}) is None


def test_thresholds_read_as_the_value_at_even_odds():
    assert kalshi.median_of_thresholds([_market(3.2, 0.3), _market(3.0, 0.7)]) == pytest.approx(3.1)
    # Every rung unlikely or every rung likely: the end of the ladder. No price: nothing.
    assert kalshi.median_of_thresholds([_market(3.0, 0.4), _market(3.2, 0.2)]) == 3.0
    assert kalshi.median_of_thresholds([_market(3.0, 0.9), _market(3.2, 0.8)]) == 3.2
    assert kalshi.median_of_thresholds([_market(3.0)]) is None


def test_a_fed_meeting_lists_its_outcomes_from_cut_to_hike():
    event = {"sub_title": "On Jan 27, 2027", "strike_date": "2027-01-27T19:00:00Z", "markets": [
        {"yes_sub_title": "Hike 25bps", "last_price_dollars": "0.03", "ticker": "KXFEDDECISION-27JAN-H25"},
        {"yes_sub_title": "Fed maintains rate", "last_price_dollars": "0.8", "ticker": "KXFEDDECISION-27JAN-H0"},
        {"yes_sub_title": "Cut 25bps", "last_price_dollars": "0.17", "ticker": "../evil"},
        {"yes_sub_title": "Something else", "last_price_dollars": "0.5"}]}
    row = kalshi.normalize_event(event, "decision")

    assert [outcome["name"] for outcome in row["outcomes"]] == ["降息 25 基点", "维持利率", "加息 25 基点"]
    assert row["outcomes"][0]["ticker"] is None and row["date"] == "2027-01-27"
    assert kalshi.likeliest(row)["name"] == "维持利率" and kalshi.likeliest(None) is None
    assert kalshi.settle_month(row) == 1 and kalshi.settle_quarter(row) is None
    assert kalshi.settle_quarter({"when": "In Q4 2026"}) == 4 and kalshi.settle_month({"when": "In Nov 2026"}) == 11
    assert kalshi.settle_month({"when": ""}) is None


def test_a_range_reads_as_its_likeliest_band_and_a_yes_as_its_chance():
    band = kalshi.normalize_event({"markets": [
        {"strike_type": "between", "floor_strike": 7000, "cap_strike": 7200, "last_price_dollars": "0.2"},
        {"strike_type": "between", "floor_strike": 7200, "cap_strike": 7400, "last_price_dollars": "0.35"}]}, "range")
    assert (band["low"], band["high"], band["chance"]) == (7200, 7400, 0.35)
    assert kalshi.normalize_event({"markets": [{"last_price_dollars": "0.12"}]}, "yes")["chance"] == 0.12
    assert kalshi.normalize_event({"markets": []}, "yes") is None


class _Refused(Exception):
    status = 429


def test_a_rate_limit_ends_the_walk_and_the_series_after_it_keep_their_last_row(monkeypatch):
    asked = []

    def get(url, context, *, max_bytes, params=None):
        series = params["series_ticker"]
        asked.append(series)
        if series == "KXPAYROLLS":
            raise _Refused()
        if series == "KXFEDDECISION":
            return {"events": [{"markets": [{"yes_sub_title": "Fed maintains rate", "last_price_dollars": "0.8"}]}]}
        return {"events": [{"markets": [_market(3.0, 0.7), _market(3.2, 0.3)]}]}

    monkeypatch.setattr(kalshi, "_get", get)
    data = kalshi.fetch_board(_context())
    assert asked == ["KXFEDDECISION", "KXCPIYOY", "KXPAYROLLS"] and set(data["board"]) == {"KXFEDDECISION", "KXCPIYOY"}
    assert data["failed_series"] == [series for series, _kind in kalshi.SERIES[2:]]

    kept = {"fetched_at": (NOW - timedelta(hours=12)).isoformat(), "data": {"board": {
        "KXPAYROLLS": {"kind": "median", "median": 50000}, "KXGDP": {"kind": "median", "median": 2.1,
                                                                     "fetched_at": (NOW - timedelta(days=3)).isoformat()},
        "KXCPIYOY": {"kind": "median", "median": 9.9}, "KXRECSSNBER": {"kind": "yes", "chance": 7}}}}
    carried = kalshi.carry_failed(data, kept, NOW, 2 * 86400)["board"]
    # The failed series' row stands with the time it was really read; one too old or unreadable does not,
    # and a series that answered keeps its new reading.
    assert carried["KXPAYROLLS"] == {"kind": "median", "median": 50000, "fetched_at": kept["fetched_at"]}
    assert "KXGDP" not in carried and "KXRECSSNBER" not in carried
    assert carried["KXCPIYOY"]["median"] == pytest.approx(3.1)
    assert kalshi.carry_failed(data, None, NOW, 86400) is data
    json.dumps(carried)

    monkeypatch.setattr(kalshi, "_get", lambda *args, **kwargs: {"events": []})
    with pytest.raises(ValueError):
        kalshi.fetch_board(_context())


def test_a_fed_markets_history_is_its_daily_closes(monkeypatch):
    asked = []
    candles = {"candlesticks": [
        {"end_period_ts": 200, "price": {}, "yes_bid": {"close_dollars": "0.4"}, "yes_ask": {"close_dollars": "0.5"}},
        {"end_period_ts": 100, "price": {"close_dollars": "0.3"}}, {"end_period_ts": 300, "price": {}}]}
    monkeypatch.setattr(kalshi, "_get", lambda url, context, **kwargs: asked.append((url, kwargs["params"])) or candles)

    history = kalshi.fetch_history("KXFEDDECISION-27JAN-H0", NOW, _context())
    assert history == {"points": [[100, 0.3], [200, pytest.approx(0.45)]]} and kalshi.valid_history(history)
    assert asked[0][0].endswith("/markets/KXFEDDECISION-27JAN-H0/candlesticks")
    assert asked[0][1]["end_ts"] - asked[0][1]["start_ts"] == kalshi.HISTORY_DAYS * 86400
    with pytest.raises(ValueError):
        kalshi.fetch_history("../x", NOW, _context())
    assert len(asked) == 1 and not kalshi.valid_history({"points": [[1, 0.2]]})
