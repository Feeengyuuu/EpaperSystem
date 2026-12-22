"""How Money Radar's page is laid out: the focus, the markets, the expectations, the panels and the holdings."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

from plugins.money_radar import extra_panels, extras, holdings_panel, market_panels, marks, outlook, render, sources
from plugins.money_radar import kalshi, public_figures
from plugins.money_radar.trend_lines import delta, direction
from tests.ledger_recorder import Recorder
from tests.test_money_radar_extras import _all_extras, _core_payload, _logo_base64, _result, _schedule
from utils.ledger_page import LedgerCanvas

NOW = datetime(2026, 11, 11, 13, 0, tzinfo=sources.PACIFIC)
START = int((NOW - timedelta(days=364)).timestamp())
KALSHI = {"board": {
    "KXFEDDECISION": {"kind": "decision", "when": "On Dec 9, 2026", "date": "2026-12-09", "outcomes": [
        {"name": "维持利率", "chance": 0.16, "ticker": "KXFED-H0"}, {"name": "加息 25 基点", "chance": 0.84, "ticker": "KXFED-H25"}]},
    "KXCPIYOY": {"kind": "median", "when": "In Nov 2026", "median": 3.31},
    "KXPAYROLLS": {"kind": "median", "when": "In Nov 2026", "median": 82000.0},
    "KXAAAGASM": {"kind": "median", "when": "On Nov 30, 2026", "median": 3.384},
    "KXGDP": {"kind": "median", "when": "In Q4 2026", "median": 1.94},
    "KXRECSSNBER": {"kind": "yes", "when": "In 2026", "chance": 0.012},
    "KXINXY": {"kind": "range", "when": "On Dec 31, 2026", "low": 7200.0, "high": 7399.99, "chance": 0.48}}, "failed_series": []}


def _year(first, last, days=252):
    """A year of closes from ``first`` to ``last``, dated."""
    return [[START + round(index * 364 * 86400 / (days - 1)), first + (last - first) * index / (days - 1)]
            for index in range(days)]


def _quote(first, last, low, high):
    days = _year(first, last)
    return {"last": last, "month_ago": days[-22][1], "year_ago": first, "low_52w": low, "high_52w": high,
            "series": [value for _stamp, value in days[::4]], "days": days}


def _payload():
    payload = {**_core_payload(), "extras": {**_all_extras(), "kalshi": _result(deepcopy(KALSHI)),
               "fed_history": _result({"points": [[START, 0.4], [START + 86400, 0.6], [START + 172800, 0.84]]}),
               "decade": _result({"lines": {symbol: [[START - index * 30 * 86400, 80 + index % 9] for index in range(119, -1, -1)]
                                            for symbol in market_panels.FOCUS}}),
               "coin_years": _result({"lines": {"bitcoin": [50000, 90000, 84000]}}),
               "debt": _result({"date": "2026-11-10", "total": 40.86e12, "previous_total": 40.85e12}),
               "gas": _result({"weeks": [{"week": "2026-11-02", "price": 5.13}, {"week": "2026-11-09", "price": 5.05}]}),
               "crypto_mood": _result({"days": [{"value": 12 + day, "name": "极度恐惧", "day": f"2026-11-{11 - day:02d}"}
                                               for day in range(7)]})}}
    quotes = payload["markets"]["data"]["quotes"]
    quotes["DX-Y.NYB"] = _quote(98.0, 106.1, 96.0, 106.6)
    quotes["GC=F"] = _quote(4000.0, 4153.0, 3500.0, 5300.0)
    quotes["^GSPC"] = _quote(6500.0, 7349.0, 6000.0, 7350.0)
    quotes["^TNX"].update(low_52w=3.9, high_52w=6.0)
    payload["fx"]["data"]["series"] = {
        "CNY": [[(NOW - timedelta(days=364 - day)).date().isoformat(), 7.1 - day / 1000] for day in range(365)],
        "EUR": [["2026-11-11", 0.93]], "JPY": [["2026-11-11", 162.1]], "HKD": [["2026-11-11", 7.83]]}
    payload["crypto"]["data"]["coins"] = [
        {"id": "bitcoin", "symbol": "BTC", "name": "Bitcoin", "price": 84476.0, "change_24h": 2.4},
        {"id": "ethereum", "symbol": "ETH", "name": "Ethereum", "price": 1468.2, "change_24h": -0.95}]
    payload["macro"]["data"]["history"] = {"cpi": [["2026-07", 3.1], ["2026-08", 3.4], ["2026-09", 3.7]],
                                           "unemployment": [["2026-08", 4.1], ["2026-09", 4.2]]}
    payload["fear_greed"]["data"]["history"] = [[stamp, 20 + index % 50] for index, (stamp, _v) in enumerate(_year(0, 1))]
    return payload


@pytest.mark.parametrize("value, tone", [(1, "up"), (-1, "down"), (0, "muted"), (None, "muted"), (float("nan"), "muted")])
def test_only_a_finite_difference_has_a_direction(value, tone):
    assert direction(value)[1] == tone
    assert delta(4.2, None) is None


# --- the focus and the markets -----------------------------------------------------------------------

def test_the_focus_is_the_figure_nearest_an_end_of_its_52_week_range():
    quotes = market_panels.quotes_of(_payload())
    assert market_panels.focus_symbol(quotes) == "DX-Y.NYB"
    quotes["GC=F"] = {**quotes["GC=F"], "last": 3501.0}
    assert market_panels.focus_symbol(quotes) == "GC=F"
    # Without a range to compare, the first figure quoted leads; the S&P never does.
    bare = {symbol: {"last": quote["last"]} for symbol, quote in quotes.items()}
    assert market_panels.focus_symbol(bare) == "DX-Y.NYB"
    assert market_panels.focus_symbol({"^GSPC": quotes["^GSPC"]}) is None


def test_the_focus_charts_its_year_and_decade_only_when_it_has_them():
    payload, canvas = _payload(), Recorder()
    market_panels.draw_focus(canvas, payload)
    words = canvas.words()
    assert {"美元指数", "106.1", "近 1 年", "1周", "1月", "3月", "1年"} <= set(words)
    assert any(word.startswith("近 10 年") for word in words) and any(word.startswith("最高 106.1") for word in words)
    assert len(canvas.lined) == 2 and len(canvas.lined[0][1]) == 252

    # A quote kept from before the long histories: no line is passed off as a year's.
    for quote in payload["markets"]["data"]["quotes"].values():
        quote.pop("days", None), quote.pop("year_ago", None)
    canvas = Recorder()
    market_panels.draw_focus(canvas, payload)
    assert not canvas.lined and "近 1 年" not in canvas.words() and "1年" not in canvas.words()
    assert "1月" in canvas.words() and "106.1" in canvas.words()


def test_the_yields_changes_are_in_basis_points():
    payload, canvas = _payload(), Recorder()
    for symbol in ("DX-Y.NYB", "GC=F"):
        payload["markets"]["data"]["quotes"].pop(symbol)
    payload["markets"]["data"]["quotes"]["^TNX"] = _quote(4.0, 5.0, 3.9, 5.3)
    market_panels.draw_focus(canvas, payload)
    assert "5.00%" in canvas.words() and "100基点" in canvas.words()


def test_the_market_rows_carry_figure_change_and_a_year_only_when_known():
    rows = {row[1]: row for row in market_panels.market_rows(_payload())}
    assert list(rows) == ["美元/人民币", "比特币", "以太坊", "标普 500", "黄金", "10年美债"]
    assert rows["美元/人民币"][3] == "6.7360" and rows["美元/人民币"][4] < 0 and len(rows["美元/人民币"][2]) == 365
    # Bitcoin's year ends at its price now; Ethereum has no year yet.
    assert rows["比特币"][2] == [50000, 90000, 84000, 84476.0] and rows["以太坊"][2] == []
    assert rows["10年美债"][4] == pytest.approx(10) and rows["10年美债"][5] == "{:.0f}基点"

    old = _payload()
    old["fx"]["data"]["series"]["CNY"] = old["fx"]["data"]["series"]["CNY"][-40:]
    old["markets"]["data"]["quotes"].pop("^GSPC")
    old["markets"]["data"]["quotes"]["GC=F"].pop("year_ago")
    rows = {row[1]: row for row in market_panels.market_rows(old)}
    assert "标普 500" not in rows and rows["美元/人民币"][2] == rows["黄金"][2] == []


def test_the_change_of_a_market_wears_its_direction():
    canvas = Recorder()
    market_panels.draw_markets(canvas, _payload())
    assert canvas.tone("2.40%") == "up" and canvas.tone("0.95%") == "down"
    assert {"€0.93", "¥162", "HK$7.83"} <= set(canvas.words())


def test_searched_coins_are_listed_with_their_logos_as_far_as_they_fit():
    payload, canvas = _payload(), Recorder()
    payload["trending"]["data"] = {"coins": [{"symbol": f"COIN{index}", "logo": _logo_base64((200, 30, 30, 255))}
                                             for index in range(12)]}
    market_panels.draw_markets(canvas, payload)
    shown = [text for text in canvas.words() if text.startswith("COIN")]
    assert 2 <= len(shown) < 12 and canvas.reach <= market_panels.LIST_BOX[2] + 1
    assert (200, 30, 30) in set(canvas.image.crop((476, 220, 790, 248)).get_flattened_data())


def test_price_text_scales_its_decimals():
    assert [market_panels.price_text(value) for value in (84476.2, 23.456, 0.12345)] == ["$84,476", "$23.46", "$0.1235"]


# --- the expectations ------------------------------------------------------------------------------

def test_the_strip_sets_each_figure_now_over_what_the_market_expects(monkeypatch):
    monkeypatch.setattr(extras, "slot_index", lambda _now: 0)
    canvas = Recorder()
    outlook.draw(canvas, _payload(), NOW)
    words = canvas.words()
    assert ["12/9 议息", "84%", "加息 25 基点"] == [text for text in words if text in ("12/9 议息", "84%", "加息 25 基点")]
    assert {"3.7%", "11月预计 3.3%", "4.2%", "非农预计 +8.2万", "$5.05", "0.08", "全美11月底 $3.38", "1.9%", "四季度预计",
            "今年衰退", "1%"} <= set(words)
    assert "标普年末" not in words and canvas.reach <= outlook.BOX[2]
    monkeypatch.setattr(extras, "slot_index", lambda _now: 1)
    turned = outlook.cells(_payload(), NOW)
    assert (turned[-1]["label"], turned[-1]["value"]) == ("标普年末", "7,200–7,400")


def test_a_cell_without_its_present_leads_with_the_expectation_and_without_both_is_left_out():
    payload = _payload()
    payload["macro"] = {"data": {}}
    payload["extras"].pop("gas")
    cells = {cell["label"]: cell for cell in outlook.cells(payload, NOW)}
    assert (cells["CPI 同比"]["value"], cells["CPI 同比"]["note"]) == ("3.3%", "11月预计")
    assert cells["非农就业"]["value"] == "+8.2万" and cells["全美汽油"]["value"] == "$3.38"
    payload["extras"].pop("kalshi")
    assert outlook.cells(payload, NOW) == []
    assert [cell["label"] for cell in outlook.cells(_core_payload(), NOW)] == ["CPI 同比", "失业率"]


def test_a_carried_expectation_leaves_the_strip_after_two_days():
    payload = _payload()
    row = payload["extras"]["kalshi"]["data"]["board"]["KXGDP"]
    row["fetched_at"] = (NOW - timedelta(hours=47)).isoformat()
    assert any(cell["label"] == "GDP 年化" for cell in outlook.cells(payload, NOW))
    row["fetched_at"] = (NOW - timedelta(hours=49)).isoformat()
    assert not any(cell["label"] == "GDP 年化" for cell in outlook.cells(payload, NOW))


# --- the mood and the panels that take turns ---------------------------------------------------------

def test_the_mood_shows_its_dated_year_or_the_past_readings():
    canvas = Recorder()
    market_panels.draw_mood(canvas, _payload())
    assert {"35", "恐惧", "加密", "12"} <= set(canvas.words()) and any(text.startswith("年低 20") for text in canvas.words())
    assert "极度恐惧" in canvas.words()  # whole
    payload = _payload()
    payload["fear_greed"]["data"]["history"] = [20.0, 34.6] * 60  # the list kept before the scores were dated
    canvas = Recorder()
    market_panels.draw_mood(canvas, payload)
    assert "周前 17 · 月前 30" in canvas.words() and not canvas.lined


def test_the_yield_curve_prints_each_yield_and_the_debt(monkeypatch):
    canvas = Recorder()
    market_panels.draw_curve(canvas, _payload(), extra_panels.BOX)
    assert {"4.06", "4.97", "5.15", "5.44", "今天", "月前", "国债总额", "$40.86 万亿", "100亿"} <= set(canvas.words())
    assert "年前" not in canvas.words() and canvas.reach <= extra_panels.BOX[2]


def _panel(monkeypatch, panel, payload, mode="day"):
    _schedule(monkeypatch, panel)
    canvas = Recorder(mode)
    assert extra_panels.draw_panel(canvas, payload, NOW) == panel
    left, top, right, bottom = extra_panels.BOX
    assert all(left <= x and top <= y <= bottom for x, y, _text, _colour in canvas.texts) and canvas.reach <= right + 1
    return canvas


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_volatility_panel_draws_the_curve_and_the_ratios(monkeypatch, mode):
    words = _panel(monkeypatch, "volatility", _payload(), mode).words()
    assert {"VIX 期货", "Put/Call", "0.95", "0.77", "1.02"} <= set(words)
    assert any("升水" in text for text in words)


def test_the_china_panel_lists_five_indices_by_their_exchange_and_the_parity(monkeypatch):
    asked, asset = [], marks.asset
    monkeypatch.setattr(marks, "asset", lambda name, *args, **kwargs: asked.append(name) or asset(name, *args, **kwargs))
    words = _panel(monkeypatch, "china", _payload()).words()
    assert [text for text in words if text in extra_panels.INDEX_MARKS] == ["上证", "深成", "创业板", "恒生", "恒生科技"]
    assert [name for name in asked if name.startswith("logos/index-")] == [
        "logos/index-sse", "logos/index-szse", "logos/index-szse", "logos/index-hsi", "logos/index-hsi"]
    assert "中间价" in words


def test_the_household_panel_drops_only_the_rows_it_has_no_reading_for(monkeypatch):
    payload = _payload()
    canvas = _panel(monkeypatch, "household", payload)
    labels = ("30年房贷", "国库券", "LPR", "中行美元", "北京92#汽油", "上海金T+D")
    assert [text for text in canvas.words() if text in labels] == list(labels)
    assert {"7.23", "4.18", "3.00%", "666.85", "669.66", "8.02", "800.21"} <= set(canvas.words())
    assert (canvas.tone("0.02"), canvas.tone("0.35"), canvas.tone("7.23")) == ("up", "down", "ink")
    payload["extras"]["boc_usd"] = _result({}, "unavailable")
    assert [text for text in _panel(monkeypatch, "household", payload).words() if text in labels] == [
        label for label in labels if label != "中行美元"]


# --- the holdings ----------------------------------------------------------------------------------------

def _holdings(monkeypatch, payload, turn="news", mode="day"):
    monkeypatch.setattr(extras, "slot_index", lambda _now: extras.SLOT_B.index(turn))
    canvas = Recorder(mode)
    holdings_panel.draw_holdings(canvas, payload, NOW)
    assert canvas.reach <= holdings_panel.BOX[2] + 1
    return canvas


def test_the_news_are_the_three_newest_whatever_their_order_or_offset(monkeypatch):
    payload = _payload()
    stamps = ["2026-11-11T19:55:00+00:00", "2026-11-11T12:50:00-08:00", None, "invalid", "2026-11-11T21:30:00+01:00",
              "2026-11-11T20:49:00Z"]
    payload["news"]["data"]["items"] = [{"symbol": "AAPL", "title": f"Story {index}", "time": stamp}
                                        for index, stamp in enumerate(stamps)]
    kept = deepcopy(payload)
    assert [text for text in _holdings(monkeypatch, payload).words() if text.startswith("Story")] == [
        "Story 1", "Story 5", "Story 4"]
    assert payload == kept
    payload["news"]["data"]["items"] = []
    assert "暂无持仓相关新闻" in _holdings(monkeypatch, payload).words()


def test_filings_take_the_last_storys_place(monkeypatch):
    payload = _payload()
    payload["filings"] = {"data": {"items": [{"symbol": "TSLA", "form": "8-K", "date": "2026-11-09", "items": ["2.02"]}],
                                   "insider": {"TSLA": 3}}}
    words = _holdings(monkeypatch, payload).words()
    assert sum(text.startswith("Story") for text in words) == 2
    assert any(text.startswith("11/09 8-K 业绩") for text in words) and "30 天内部人交易 3 笔" in words


def test_the_news_and_the_chatter_take_turns(monkeypatch):
    assert "散户热议" not in _holdings(monkeypatch, _payload()).words()
    words = _holdings(monkeypatch, _payload(), "chatter").words()
    assert {"散户热议", "NVDA", "AMD", "2,430", "535", "新"} <= set(words)
    assert not any(text.startswith("Story") for text in words)


def test_reports_stand_in_two_columns_and_one_or_two_show_their_earnings_a_share(monkeypatch):
    cost = {"symbol": "COST", "date": "2026-11-18", "hour": "amc", "eps_estimate": 4.92, "eps_year_ago": 4.34}
    plain = [{"symbol": symbol, "date": "2026-11-19", "hour": "bmo"} for symbol in ("AAPL", "NVDA", "TSLA")]
    payload = _payload()
    payload["earnings"]["data"]["items"] = [cost]
    words = _holdings(monkeypatch, payload).words()
    assert {"11/18", "周三", "7天后", "预期 $4.92 · 去年 $4.34"} <= set(words)
    payload["earnings"]["data"]["items"] = [cost, *plain]
    canvas = _holdings(monkeypatch, payload)
    assert not any("预期" in text for text in canvas.words())
    assert len({round(x) for x, _y, text, _colour in canvas.texts if text.startswith("11/1")}) == 2
    assert holdings_panel.earnings_figures({"eps_estimate": -0.22}) == ["预期 -$0.22"]


@pytest.mark.parametrize("markets_age, crypto_age, note", [
    (0.5, 0.5, None), (0.5, 1.4, None), (0.5, 3, "行情截至 10:00"), (15, 3, "行情截至 11.10 22:00"), (15, None, "行情截至 11.10 22:00"),
    (None, None, None)])
def test_the_header_says_when_old_prices_were_read(monkeypatch, markets_age, crypto_age, note):
    payload, canvas = _payload(), Recorder()
    for name, age in (("markets", markets_age), ("crypto", crypto_age)):
        payload[name]["fetched_at"] = None if age is None else (NOW - timedelta(hours=age)).astimezone(timezone.utc).isoformat()

    render._header(canvas, payload, NOW)

    assert next((text for text in canvas.words() if "截至" in text), None) == note
    # The clock and the note stand clear of each other, of the rule below and of the logos beside them.
    corner = canvas.image.crop((720, 0, 790, 52)).convert("L")
    rows = [y for y in range(50) if min(corner.crop((0, y, 70, y + 1)).get_flattened_data()) < 200]
    assert rows[-1] < 48 and sum(after - before > 1 for before, after in zip(rows, rows[1:])) == (note is not None)
    assert canvas.image.info["source_logos"][1] < min(x for x, *_rest in canvas.texts)
    assert all(colour == "ink" for *_place, colour in canvas.texts)


@pytest.mark.parametrize("source, logo", [("nasdaq", "nasdaq"), (None, "finnhub")])
def test_an_unread_calendar_keeps_its_own_logo(monkeypatch, source, logo):
    payload, asked = _payload(), []
    payload["earnings"] = {"state": "unavailable", "data": {}, "source": source}
    monkeypatch.setattr(render, "_source_logos", lambda _canvas, _left, _right, name=None: asked.append(
        render.EARNINGS_SOURCE_LOGOS.get(name, "finnhub")))
    render._header(Recorder(), payload, NOW)
    assert asked == [logo]


def test_no_report_due_is_told_from_no_calendar(monkeypatch):
    payload = _payload()
    assert "近 5 个交易日持仓无财报" in _holdings(monkeypatch, payload).words()
    payload["earnings"] = {"state": "unavailable", "data": {}}
    assert "财报日历暂不可用" in _holdings(monkeypatch, payload).words()


@pytest.mark.parametrize("count", [1, 12, 24])
def test_every_holding_stands_in_the_heading_by_its_mark_or_ticker(monkeypatch, count):
    payload = _payload()
    payload["symbols"] = ["TSLA", "ZZZZ", "NVDA", "AAPL", "GOOGL", "NTDOY", "TTWO", "SPY", "VTI", "VXUS", "BRK.B", "AMD",
                          *[f"AB{index}" for index in range(12)]][:count]
    canvas = _holdings(monkeypatch, payload)
    assert ("ZZZZ" in canvas.words()) is (count > 1)


@pytest.mark.parametrize("symbol", ["BRK.B", "brk-b", "BRK/B", "BRK.A"])
def test_berkshire_shares_find_the_stock_pages_monogram_and_it_reads_at_night(symbol):
    assert marks.holding_logo_name(symbol) == "brk" and marks.holding_logo_name("NVDA") == "nvda"
    canvas = LedgerCanvas(True)
    logo = marks.holding_logo(canvas, symbol, 18, 40)
    assert {pixel[:3] for pixel in logo.get_flattened_data() if pixel[3] == 255} == {canvas.color("ink")}


@pytest.mark.parametrize("night", [False, True])
def test_a_logo_that_would_vanish_takes_the_ink_and_a_tile_keeps_its_ground(night):
    canvas = LedgerCanvas(night)
    paper, ink = canvas.color("paper"), canvas.color("ink")
    mark = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    mark.paste((*paper, 255), (4, 4, 12, 12))
    assert marks.visible(mark, paper, ink).getpixel((8, 8)) == (*ink, 255)
    tile = Image.new("RGBA", (16, 16), (*paper, 255))
    assert marks.visible(tile, paper, ink).getpixel((8, 8)) == (*paper, 255)


def test_topics_are_read_from_whole_headlines():
    assert holdings_panel.topic_icon("Nvidia's new chip ships") == "cpu"
    assert holdings_panel.topic_icon("Why AI spending keeps rising") == "brain"
    assert holdings_panel.topic_icon("Nothing in particular") == "news"
    # A topic inside another word is not the topic; its plural is.
    assert holdings_panel.topic_icon("Nvidia's first quarterly dividend hike") == "cash"
    assert holdings_panel.topic_icon("Netflix stock jumps") == "chart-line"
    assert holdings_panel.topic_icon("Chipotle to open in Miami") == "news"
    assert [holdings_panel.topic_icon(title) for title in ("New ETFs", "AI-chips race", "Corporate taxes rise")] == [
        "chart-pie", "cpu", "receipt-tax"]
    # The forms a whole word would miss, and the hyphens a phrase may carry.
    assert [holdings_panel.topic_icon(title) for title in (
        "Cryptocurrencies slide", "Taxpayers face a bill", "Robotics startup", "Cash-flow beats",
        "Analyst lifts price-target")] == [
        "currency-bitcoin", "receipt-tax", "brain", "report-money", "target-arrow"]


# --- the page ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_page_draws_every_turn_and_survives_missing_data(mode):
    settings, seen = {"_inkypi_theme": {"mode": mode}}, set()
    for step in range(6):
        image = render.render_page((800, 480), _payload(), settings, NOW + timedelta(seconds=step * extras.SLOT_SECONDS))
        seen.add(image.crop(extra_panels.BOX).tobytes())
    assert len(seen) == 4
    for missing in _payload():
        partial = {key: value for key, value in _payload().items() if key != missing or key == "symbols"}
        assert render.render_page((800, 480), partial, settings, NOW).size == (800, 480)
    assert render.render_page((400, 240), {"symbols": ["AAPL"]}, {**settings, "fontFamily": "Noto Sans SC"}, NOW).size == (400, 240)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_header_is_one_row_of_source_logos(mode):
    image = render.render_page((800, 480), {"symbols": []}, {"_inkypi_theme": {"mode": mode}}, NOW)
    left, right = image.info["source_logos"]
    assert 150 < left < right < 650 and right - left > 300
    canvas = LedgerCanvas(mode == "night")
    assert render._source_logos(canvas, 0, 40) is None


# --- the feeds that are always on the page ---------------------------------------------------------------

def _stand_in(monkeypatch, calls, failing=()):
    readings = {"kalshi": KALSHI, "debt": {"total": 1.0}, "gas": {"weeks": [1, 2]}, "crypto_mood": {"days": [1]},
                "decade": {"lines": {"GC=F": [[1, 2], [3, 4]]}}, "coin_years": {"lines": {"bitcoin": [1, 2]}},
                "fed_history": {"points": [[1, 0.5], [2, 0.6]]}}

    def fetcher(name):
        def fetch(*_args):
            calls.append(name)
            if name in failing:
                raise ValueError(name)
            return deepcopy(readings[name])
        return fetch

    monkeypatch.setattr(kalshi, "fetch_board", fetcher("kalshi"))
    monkeypatch.setattr(kalshi, "fetch_history", fetcher("fed_history"))
    for name in ("debt", "gas", "crypto_mood", "decade", "coin_years"):
        monkeypatch.setattr(public_figures, f"fetch_{name}", fetcher(name))


def _load(tmp_path, moment, **options):
    from plugins.money_radar import money_radar

    book = money_radar.SourceBook(tmp_path / "sources", money_radar.CACHE_BUDGET, schema=money_radar.CACHE_SCHEMA)
    context = money_radar.TaskContext.never_cancelled(deadline_monotonic=1e12)
    return extras.load(book, moment, allow_network=True, context=context, coins=("bitcoin", "ethereum"), **options)


def test_unread_standing_feeds_catch_up_three_at_a_time_then_one(monkeypatch, tmp_path):
    calls = []
    _stand_in(monkeypatch, calls)
    _load(tmp_path, NOW)
    assert len(calls) == extras.STEADY_CATCH_UP and "fed_history" not in calls  # the board names its market first
    for step in (1, 2):
        _load(tmp_path, NOW + timedelta(minutes=step))
    assert sorted(calls) == sorted(extras.STEADY)
    calls.clear()
    # Two hours on only Kalshi's board is due; a week on, one feed a refresh.
    loaded = _load(tmp_path, NOW + timedelta(hours=2))
    assert calls == ["kalshi"] and loaded["fed_history"]["data"]["points"]
    calls.clear()
    _load(tmp_path, NOW + timedelta(days=1, hours=12))
    assert len(calls) == 1


def test_a_failed_standing_feed_waits_and_does_not_hold_up_the_others(monkeypatch, tmp_path):
    calls = []
    _stand_in(monkeypatch, calls, failing=("debt", "decade"))
    for step in range(5):
        _load(tmp_path, NOW + timedelta(minutes=step))
    assert calls.count("debt") == calls.count("decade") == 1
    assert {"gas", "crypto_mood", "coin_years", "kalshi", "fed_history"} <= set(calls)


def test_a_history_keeps_the_lines_of_the_symbols_that_failed(monkeypatch):
    def reply(_method, url, *_args, **_kwargs):
        if "GC" in url:
            raise ValueError("down")
        return {"chart": {"result": [{"meta": {}, "timestamp": [1, 2], "indicators": {"quote": [{"close": [1.0, 2.0]}]}}]}}

    monkeypatch.setattr(public_figures, "_get", reply)
    known = {"lines": {"GC=F": [[1, 3000.0], [2, 3100.0]]}}
    lines = public_figures.fetch_decade(None, known)["lines"]
    assert lines["GC=F"] == known["lines"]["GC=F"] and lines["DX-Y.NYB"] == [[1, 1.0], [2, 2.0]]
    monkeypatch.setattr(public_figures, "_get", lambda *_args, **_kwargs: {})
    with pytest.raises(ValueError):
        public_figures.fetch_decade(None, known)


def test_the_quotes_keep_the_name_of_their_cache_file():
    """The S&P 500 joined the quotes; the file they are kept in must still be found after the update."""
    from plugins.money_radar import money_radar

    assert money_radar.MARKETS_IDENTITY == {"symbols": ["^IRX", "^FVX", "^TNX", "^TYX", "DX-Y.NYB", "GC=F"]}
    assert set(money_radar.MARKETS_IDENTITY["symbols"]) < set(sources.MARKET_SYMBOLS)


def test_every_publisher_mark_of_the_strip_is_shipped():
    canvas = LedgerCanvas(False)
    for name in ("eia", "aaa", "bea", "nber", "spdji", "treasury"):
        art = marks.publisher(canvas, name, 18)
        assert art is not None and max(art.size) == 18, name
    assert (marks.SHARED_LOGOS / "fed.png").is_file() and (Path(marks.ASSETS) / "logos" / "kalshi.png").is_file()
