import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.money_radar import money_radar as money_module  # noqa: E402
from plugins.money_radar import sources  # noqa: E402
from plugins.money_radar.money_radar import MoneyRadar  # noqa: E402
from plugins.money_radar import render as money_render  # noqa: E402
from plugins.money_radar.render import chip_style, price_text, render_page  # noqa: E402
from utils.page_canvas import PageCanvas  # noqa: E402
from utils.http_client import HttpStatusError  # noqa: E402

NOW = datetime(2026, 10, 21, 13, 0, tzinfo=sources.PACIFIC)


class Device:
    def __init__(self, keys=None):
        self.keys = keys or {}

    def get_resolution(self):
        return (800, 480)

    def get_config(self, key=None, default=None):
        values = {"orientation": "horizontal", "timezone": "America/Los_Angeles"}
        return values if key is None else values.get(key, default)

    def load_env_key(self, key):
        return self.keys.get(key)


def test_fx_crypto_and_chart_payloads_normalize():
    fx = sources.normalize_fx({"rates": {
        "2026-09-22": {"CNY": 7.1, "EUR": 0.9, "JPY": 150.0, "HKD": 7.8},
        "2026-10-21": {"CNY": 6.6761, "EUR": 0.86, "JPY": 157.9, "HKD": 7.85},
    }})
    crypto = sources.normalize_crypto([{
        "id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "current_price": 84476,
        "price_change_percentage_24h_in_currency": 2.38, "price_change_percentage_7d_in_currency": 3.5,
        "sparkline_in_7d": {"price": list(range(168))},
    }], ("bitcoin", "ethereum"))
    chart = sources.normalize_chart({"chart": {"result": [{
        "meta": {"regularMarketPrice": 5.146},
        "timestamp": [1758000000 + day * 86400 for day in range(40)],
        "indicators": {"quote": [{"close": [4.9 + day * 0.01 for day in range(40)]}]},
    }]}})

    assert fx["date"] == "2026-10-21" and fx["series"]["CNY"][-1] == ["2026-10-21", 6.6761]
    assert crypto["coins"][0]["symbol"] == "BTC" and len(crypto["coins"][0]["sparkline"]) == sources.SPARK_POINTS
    # 40 daily closes: the first one within 30 days of the last is index 9.
    assert chart["last"] == 5.146 and chart["month_ago"] == pytest.approx(4.99)
    assert "low_52w" not in chart  # no range in this meta


def test_chart_meta_carries_the_52_week_range():
    def chart(meta):
        return sources.normalize_chart({"chart": {"result": [{
            "meta": {"regularMarketPrice": 4.894, **meta}, "timestamp": [1758000000, 1758086400],
            "indicators": {"quote": [{"close": [4.9, 4.894]}]}}]}})

    ranged = chart({"fiftyTwoWeekHigh": 5.364, "fiftyTwoWeekLow": 3.956})
    assert (ranged["low_52w"], ranged["high_52w"]) == (3.956, 5.364)
    assert "low_52w" not in chart({"fiftyTwoWeekHigh": 3.0, "fiftyTwoWeekLow": 5.0})  # upside down
    assert "high_52w" not in chart({"fiftyTwoWeekHigh": "n/a", "fiftyTwoWeekLow": 3.9})
    assert money_render._range_position(ranged) == pytest.approx((3.956, 5.364, (4.894 - 3.956) / (5.364 - 3.956)))
    assert money_render._range_position({"last": 9.0, "low_52w": 3.0, "high_52w": 5.0})[2] == 1.0
    assert money_render._range_position({"last": 4.0}) is None


@pytest.mark.parametrize("mode", ["day", "night"])
def test_yield_dollar_and_gold_cards_show_where_they_sit_in_their_52_week_range(monkeypatch, mode):
    canvas = PageCanvas(money_render._palette({"_inkypi_theme": {"mode": mode}}), family="Microsoft YaHei")
    drawn = []
    original = canvas.text
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs:
                        drawn.append((round(xy[0]), round(xy[1]), text)) or original(xy, text, *args, **kwargs))
    quotes = {"^TNX": {"last": 4.89, "month_ago": 5.31, "series": [5.3, 4.89], "low_52w": 3.956, "high_52w": 5.364},
              "DX-Y.NYB": {"last": 101.8, "month_ago": 102.2, "series": [1, 2], "low_52w": 95.5, "high_52w": 103.0},
              "GC=F": {"last": 3960.0, "month_ago": 4157.0, "series": [1, 2], "low_52w": 3879.0, "high_52w": 5586.0}}
    payload = {"markets": {"data": {"quotes": quotes}},
               "macro": {"data": {"source": "BLS", "cpi": {"value": 3.7, "previous": 3.4, "period": "2026-09"},
                                  "unemployment": {"value": 4.2, "previous": 4.1, "period": "2026-09"}}}}

    money_render._yield_tile(canvas, payload, money_render.TILES[3])
    money_render._macro_tiles(canvas, payload)

    texts = [text for *_xy, text in drawn]
    assert texts.count("52周") == 3
    # Gold's range drops the dollar sign its figure carries, so the block fits beside it.
    assert {"3.96", "5.36", "95.5", "103.0", "3,879", "5,586"} <= set(texts)
    # Every range stands as a block beside its card's figure: the low and high on the figure's line,
    # right of the figure and inside the card, the track under them.
    (x, y), = [(x, y) for x, y, text in drawn if text == "5.36"]
    assert money_render.TILES[3][0] + 90 < x <= money_render.TILES[3][1] - 10 and 100 < y < 125
    figures = {text: x for x, _y, text in drawn if text in {"101.8", "$3,960"}}
    for low, high, figure, left in (("95.5", "103.0", "101.8", 400), ("3,879", "5,586", "$3,960", 597)):
        (low_x, low_y), = [(x, y) for x, y, text in drawn if text == low]
        (high_x, high_y), = [(x, y) for x, y, text in drawn if text == high]
        assert figures[figure] < low_x < high_x == left + 181 and low_y == high_y == 204 + 64 + 32
    # The change reads under the figure in its direction's colour (both fell), at 12 px.
    assert {"-0.40点", "-$197"} <= set(texts)
    # The dot of each range wears its card's colour.
    gold_block = canvas.image.crop((597 + 96, 268 + 38, 788, 268 + 50)).convert("RGB")
    assert money_render.KIND_COLOURS["商品"] in set(gold_block.get_flattened_data())


def test_bls_year_over_year_and_unemployment():
    def series(values, start_year=2025):
        rows = []
        for index, value in enumerate(values):
            year, month = start_year + index // 12, index % 12 + 1
            rows.append({"year": str(year), "period": f"M{month:02d}", "value": str(value)})
        return {"Results": {"series": [{"data": rows}]}}

    cpi = series([100 + index for index in range(21)])
    data = sources.normalize_bls(cpi, series([4.0] * 20 + [4.2]))

    assert data["cpi"]["period"] == "2026-09"
    assert data["cpi"]["value"] == pytest.approx(round((120 / 108 - 1) * 100, 1))
    assert data["unemployment"] == {"value": 4.2, "previous": 4.0, "period": "2026-09"}


def _monthly(values_by_period):
    rows = [{"year": period[:4], "period": f"M{period[5:]}", "value": str(value)}
            for period, value in values_by_period.items()]
    return {"Results": {"series": [{"data": rows}]}}


def _months(first, count):
    year, month = (int(part) for part in first.split("-"))
    periods = []
    for _ in range(count):
        periods.append(f"{year}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return periods


def test_cpi_falls_back_past_a_month_without_a_year_ago_reading():
    # BLS never published October 2025 CPI (the 2025 lapse in appropriations); its value is "-".
    values = {period: 300 + index for index, period in enumerate(_months("2024-09", 26))}
    values["2025-10"] = "-"
    unemployment = _monthly({"2026-09": 4.3, "2026-10": 4.4})

    october = sources.normalize_bls(_monthly(values), unemployment)
    values["2026-11"] = 330
    november = sources.normalize_bls(_monthly(values), unemployment)

    # October 2026 has no year-ago base, so the newest comparable month is shown instead of nothing.
    assert october["cpi"]["period"] == "2026-09"
    assert october["cpi"]["value"] == pytest.approx(round((324 / 312 - 1) * 100, 1))
    assert october["cpi"]["previous"] == pytest.approx(round((323 / 311 - 1) * 100, 1))
    # November compares with November; the month before it has no reading to compare with.
    assert november["cpi"] == {"value": pytest.approx(round((330 / 314 - 1) * 100, 1)),
                               "previous": None, "period": "2026-11"}


def test_fred_cpi_compares_each_month_with_the_same_month_a_year_earlier(monkeypatch):
    cpi = {period: 300 + index for index, period in enumerate(_months("2024-09", 26))}
    del cpi["2025-10"]  # FRED leaves the unpublished month out of the series

    def fake_series(series_id, _key, _context, limit):
        rows = {"CPIAUCSL": cpi, "UNRATE": {"2026-09": 4.3, "2026-10": 4.4},
                "DFF": {"2026-10": 4.1}, "MORTGAGE30US": {"2026-10": 6.2}}[series_id]
        return [(f"{period}-01", value) for period, value in sorted(rows.items(), reverse=True)][:limit]

    monkeypatch.setattr(sources, "_fred_series", fake_series)
    data = sources.fetch_macro("key", None)

    assert data["cpi"] == {"value": pytest.approx(round((324 / 312 - 1) * 100, 1)),
                           "previous": pytest.approx(round((323 / 311 - 1) * 100, 1)), "period": "2026-09"}
    assert data["unemployment"] == {"value": 4.4, "previous": 4.3, "period": "2026-10"}


def test_one_failing_market_symbol_keeps_the_others(monkeypatch):
    chart = {"chart": {"result": [{
        "meta": {"regularMarketPrice": 4.2},
        "timestamp": [1758000000 + day * 86400 for day in range(5)],
        "indicators": {"quote": [{"close": [4.0, 4.1, 4.2, 4.1, 4.2]}]},
    }]}}

    def fake_get(_method, url, _context, **_kwargs):
        if "DX-Y.NYB" in url:
            raise HttpStatusError("GET", url, 404)
        return chart

    monkeypatch.setattr(sources, "_get", fake_get)
    quotes = sources.fetch_markets(None)["quotes"]

    assert "DX-Y.NYB" not in quotes
    assert set(quotes) == set(sources.MARKET_SYMBOLS) - {"DX-Y.NYB"}


def test_earnings_already_reported_drop_out_of_a_kept_cache():
    items = [{"symbol": "TSLA", "date": "2026-10-20"}, {"symbol": "AAPL", "date": "2026-10-21"},
             {"symbol": "NVDA", "date": "2026-11-19"}, {"symbol": "BAD", "date": "soon"}]

    assert [item["symbol"] for item in sources.upcoming_earnings(items, NOW)] == ["AAPL", "NVDA"]


def test_news_rss_and_sec_submissions_normalize():
    rss = """<?xml version="1.0"?><rss version="2.0"><channel><title>Yahoo</title>
      <item><title>Tesla to report earnings</title><pubDate>Wed, 21 Oct 2026 20:05:00 +0000</pubDate></item>
      <item><title>Tesla to report earnings</title><pubDate>Wed, 21 Oct 2026 20:06:00 +0000</pubDate></item>
      <item><title>Nvidia partner news</title><pubDate>Wed, 21 Oct 2026 19:00:00 +0000</pubDate></item>
    </channel></rss>"""
    news = sources.normalize_news(rss)
    filings, insider = sources.normalize_submissions("TSLA", {"filings": {"recent": {
        "form": ["4", "8-K", "10-Q", "4", "8-K"],
        "filingDate": ["2026-10-20", "2026-10-19", "2026-10-10", "2026-08-01", "2026-06-01"],
        "items": ["", "2.02,9.01", "", "", "5.02"],
        "primaryDocDescription": ["", "8-K", "10-Q", "", "8-K"],
    }}}, NOW)

    assert [item["title"] for item in news["items"]] == ["Tesla to report earnings", "Nvidia partner news"]
    assert [(item["form"], item["items"]) for item in filings] == [("8-K", ["2.02"]), ("10-Q", [])]
    assert insider == 1


def test_news_is_fetched_per_holding_and_sorted_newest_first(monkeypatch):
    feeds = {
        "TSLA": "<rss><channel><item><title>Tesla A</title><pubDate>Wed, 21 Oct 2026 20:00:00 +0000</pubDate></item>"
                "<item><title>Tesla B</title><pubDate>Wed, 21 Oct 2026 19:00:00 +0000</pubDate></item></channel></rss>",
        "AAPL": "<rss><channel><item><title>Apple A</title><pubDate>Wed, 21 Oct 2026 18:00:00 +0000</pubDate></item>"
                "<item><title>Tesla A</title><pubDate>Wed, 21 Oct 2026 20:00:00 +0000</pubDate></item></channel></rss>",
    }

    def fake_get(_method, _url, _context, **kwargs):
        symbol = kwargs["params"]["s"]
        if symbol == "FAIL":
            raise sources.HttpClientError("down")
        return feeds[symbol]

    monkeypatch.setattr(sources, "_get", fake_get)
    items = sources.fetch_news(("TSLA", "FAIL", "AAPL"), None)["items"]

    assert [(item["symbol"], item["title"]) for item in items] == [
        ("TSLA", "Tesla A"), ("TSLA", "Tesla B"), ("AAPL", "Apple A")]


def test_symbols_follow_the_stock_page_unless_set(monkeypatch):
    plugin = MoneyRadar({"id": "money_radar"})
    monkeypatch.setattr(money_module, "read_contexts",
                        lambda *_args, **_kwargs: [{"payload": {"symbols": ["SPCX", "AAPL", "CASH", "aapl"]}}])

    assert plugin._symbols({}) == (("SPCX", "AAPL"), True)
    assert plugin._symbols({"symbols": "msft, nvda"}) == (("MSFT", "NVDA"), False)
    monkeypatch.setattr(money_module, "read_contexts", lambda *_args, **_kwargs: [])
    assert plugin._symbols({"symbols": "auto"}) == (sources.DEFAULT_SYMBOLS, False)
    with pytest.raises(ValueError):
        sources.symbols_setting("$$$")


def _fake_sources(monkeypatch):
    # Keep unrelated public feeds from consuming the page deadline before the feed under test.
    monkeypatch.setattr(sources, "fetch_fear_greed", lambda _ctx: {"score": 50})
    monkeypatch.setattr(sources, "fetch_nasdaq_earnings", lambda day, _symbols, _ctx: {"date": day, "items": []})
    monkeypatch.setattr(sources, "fetch_trending", lambda *_args: {"coins": [{"symbol": "ETH", "logo": ""}]})
    monkeypatch.setattr(money_module.extras, "load", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(sources, "fetch_markets", lambda _ctx: {"quotes": {
        symbol: {"last": value, "month_ago": value - 0.1, "series": [value - 0.1, value]}
        for symbol, value in (("^IRX", 4.06), ("^FVX", 4.97), ("^TNX", 5.15), ("^TYX", 5.44),
                              ("DX-Y.NYB", 101.7), ("GC=F", 4153.0))}})
    monkeypatch.setattr(sources, "fetch_fx", lambda *_args: {"base": "USD", "date": "2026-10-21", "series": {
        "CNY": [["2026-09-22", 6.7], ["2026-10-21", 6.6761]], "EUR": [["2026-10-21", 0.86]]}})
    monkeypatch.setattr(sources, "fetch_crypto", lambda *_args: {"coins": [
        {"id": "bitcoin", "symbol": "BTC", "name": "Bitcoin", "price": 84476.0, "change_24h": 2.4,
         "change_7d": 3.5, "sparkline": [1, 2, 3]}]})
    monkeypatch.setattr(sources, "fetch_news", lambda *_args: {"items": [
        {"title": "Tesla to report earnings", "time": "2026-10-21T20:05:00+00:00"}]})
    monkeypatch.setattr(sources, "fetch_macro", lambda *_args: {
        "source": "BLS", "cpi": {"value": 3.7, "previous": 3.4, "period": "2026-09"},
        "unemployment": {"value": 4.2, "previous": 4.1, "period": "2026-09"}})


def test_crypto_transport_failure_attests_a_single_early_data_retry(monkeypatch, tmp_path):
    from datetime import timedelta
    from requests import ConnectionError
    from plugins.base_plugin.render_provenance import (
        SourceProvenance, has_transient_network_failure, read_source_provenance,
    )
    from utils.http_client import HttpClient

    class Offline:
        def request(self, method, url, **kwargs):
            assert method == "GET" and url == sources.COINGECKO_URL
            raise ConnectionError("temporary DNS failure")

    plugin = MoneyRadar({"id": "money_radar"})
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(money_module, "read_contexts", lambda *_args, **_kwargs: [])
    fetch_crypto = sources.fetch_crypto
    _fake_sources(monkeypatch)
    healthy = sources.fetch_crypto
    settings = {"_inkypi_theme": {"mode": "day"}}
    monkeypatch.setattr(sources, "local_now", lambda: NOW)
    plugin.generate_image(settings, Device())

    monkeypatch.setattr(sources, "local_now", lambda: NOW + timedelta(minutes=31))
    monkeypatch.setattr(sources, "fetch_crypto", fetch_crypto)
    monkeypatch.setattr(sources, "get_http_client", lambda: HttpClient(session=Offline()))
    stale = plugin.generate_image(settings, Device())
    assert read_source_provenance(stale) is SourceProvenance.STALE_CACHE
    assert has_transient_network_failure(stale)
    assert not has_transient_network_failure(plugin.generate_image({**settings, "_cached_render_only": True}, Device()))

    monkeypatch.setattr(sources, "fetch_crypto", healthy)
    monkeypatch.setattr(sources, "fetch_markets", lambda *_args: pytest.fail("fresh quotes refetched"))
    monkeypatch.setattr(sources, "local_now", lambda: NOW + timedelta(minutes=34))
    recovered = plugin.generate_image(settings, Device())
    assert read_source_provenance(recovered) is SourceProvenance.LIVE
    assert not has_transient_network_failure(recovered)


@pytest.mark.parametrize("name", ["fx", "crypto"])
def test_slow_quotes_complete_in_budget_and_do_not_extend_cache_lifetime(monkeypatch, tmp_path, name):
    from datetime import timedelta
    from runtime.refresh_contracts import TaskContext

    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path))
    _fake_sources(monkeypatch)
    plugin = MoneyRadar({"id": "money_radar"})
    original = getattr(sources, "fetch_" + name)
    elapsed, calls = [0.0], []

    def delayed(key, ctx):
        calls.append(ctx.remaining_seconds())
        elapsed[0] += 10.4  # the observed slow request exceeded the old 8s source deadline
        ctx.raise_if_cancelled()
        return original(key, ctx)

    def fetch(at, network=True):
        ctx = TaskContext.never_cancelled(deadline_monotonic=elapsed[0] + 45, clock=lambda: elapsed[0])
        return plugin._payload({"symbols": "AAPL"}, Device(), at, allow_network=network, context=ctx)[name]

    monkeypatch.setattr(sources, "fetch_" + name, delayed)
    fresh = fetch(NOW)
    assert fresh["state"] == "live" and len(calls) == 1
    ttl = 1200 if name == "crypto" else 21600
    assert fetch(NOW + timedelta(seconds=ttl - 1))["state"] == "fresh_cache"
    stale = fetch(NOW + timedelta(seconds=ttl), network=False)
    assert stale["state"] == "stale_cache" and stale["fetched_at"] == fresh["fetched_at"]
    assert len(calls) == 1


def test_quote_retry_finishes_before_the_optional_feeds_and_keeps_real_failures_stale(monkeypatch, tmp_path):
    from datetime import timedelta
    import requests
    from runtime.refresh_contracts import TaskContext
    from utils.http_client import HttpClient

    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path))
    fetch_crypto = sources.fetch_crypto
    _fake_sources(monkeypatch)
    plugin = MoneyRadar({"id": "money_radar"})
    elapsed, calls = [0.0], []

    class Flaky:
        def request(self, method, url, **kwargs):
            assert method == "GET" and url == sources.COINGECKO_URL
            calls.append(kwargs["timeout"])
            if len(calls) != 2:
                elapsed[0] += 8.2 if len(calls) % 2 else 1
                raise requests.ReadTimeout("interrupted")
            response = requests.Response()
            response.status_code = 200
            response._content = b'[{"id":"bitcoin","symbol":"btc","current_price":123}]'
            response._content_consumed = True
            return response

    def refresh(at):
        ctx = TaskContext.never_cancelled(deadline_monotonic=elapsed[0] + 45, clock=lambda: elapsed[0])
        return plugin._payload({"symbols": "AAPL", "coins": "bitcoin"}, Device(), at, allow_network=True, context=ctx)

    monkeypatch.setattr(sources, "fetch_crypto", fetch_crypto)
    monkeypatch.setattr(sources, "get_http_client", lambda: HttpClient(session=Flaky()))
    restored = refresh(NOW)
    assert len(calls) == 2 and calls[1][1] < calls[0][1]
    assert restored["crypto"]["state"] == "live" and restored["crypto"]["data"]["coins"][0]["price"] == 123
    assert not restored["transient_network_failure"]

    def bad_extra(book, now, *, allow_network, context, force):
        def invalid(_ctx):
            raise ValueError("bad optional panel")
        spec = money_module.Source("pmms", {}, invalid, fresh_seconds=86400, usable_seconds=7 * 86400)
        return {"pmms": book.load(spec, now, allow_network=allow_network, context=context, force=force)}

    monkeypatch.setattr(money_module.extras, "load", bad_extra)
    stale = refresh(NOW + timedelta(hours=3))
    assert len(calls) == 4 and stale["transient_network_failure"]
    assert stale["crypto"]["state"] == "stale_cache"
    assert stale["crypto"]["fetched_at"] == restored["crypto"]["fetched_at"]


def test_keyless_refresh_disables_key_gated_feeds(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(money_module, "read_contexts", lambda *_args, **_kwargs: [])
    _fake_sources(monkeypatch)
    for name in ("fetch_earnings", "fetch_ciks", "fetch_filings"):
        monkeypatch.setattr(sources, name, lambda *_args: pytest.fail("key-gated feed fetched without its key"))
    days = []
    monkeypatch.setattr(sources, "fetch_nasdaq_earnings", lambda day, symbols, _ctx: days.append(day) or {
        "items": [{"symbol": "AAPL", "date": day, "hour": "amc", "eps_estimate": 1.98}] if not days[1:] else [],
        "date": day})

    image = MoneyRadar({"id": "money_radar"}).generate_image({"_inkypi_theme": {"mode": "day"}}, Device())

    assert image.size == (800, 480)
    # Without Finnhub's key the coming week's reports come from Nasdaq's calendar, a day at a time.
    assert len(days) == sources.NASDAQ_EARNINGS_DAYS == len(set(days))


def test_nasdaq_calendar_keeps_only_the_holdings_rows():
    payload = {"data": {"asOf": "Wed, Nov 4, 2026", "rows": [
        {"symbol": "TM", "time": "time-not-supplied", "epsForecast": "", "name": "Toyota"},
        {"symbol": "FIG", "time": "time-after-hours", "epsForecast": "($0.22)", "lastYearEPS": "$0.04", "name": "Figma"},
        {"symbol": "AAPL", "time": "time-pre-market", "epsForecast": "$1,201.98"},
        {"symbol": "AAPL", "time": "time-after-hours", "epsForecast": "$1.98"},
        {"symbol": "NVDA", "time": "time-not-supplied", "epsForecast": "N/A"}, "junk"]}}

    data = sources.normalize_nasdaq_earnings(payload, "2026-11-04", ("AAPL", "FIG", "NVDA", "TSLA"))

    assert data["items"] == [
        {"symbol": "FIG", "date": "2026-11-04", "hour": "amc", "eps_estimate": -0.22, "eps_year_ago": 0.04},
        {"symbol": "AAPL", "date": "2026-11-04", "hour": "bmo", "eps_estimate": 1201.98, "eps_year_ago": None},
        {"symbol": "NVDA", "date": "2026-11-04", "hour": "", "eps_estimate": None, "eps_year_ago": None}]
    assert sources.valid_earnings(data)
    # Weekends and market holidays come back with null rows: nobody reports.
    assert sources.normalize_nasdaq_earnings({"data": {"rows": None}}, "2026-11-07", ("AAPL",))["items"] == []
    with pytest.raises(ValueError):
        sources.normalize_nasdaq_earnings({"data": None, "status": {"rCode": 400}}, "2026-11-07", ("AAPL",))


def test_the_coming_week_is_five_weekdays_from_today():
    monday = datetime(2026, 11, 2, 9, 0, tzinfo=sources.PACIFIC)
    friday = datetime(2026, 11, 6, 20, 0, tzinfo=sources.PACIFIC)
    saturday = datetime(2026, 11, 7, 9, 0, tzinfo=sources.PACIFIC)

    assert sources.earnings_days(monday) == ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"]
    assert sources.earnings_days(friday)[:2] == ["2026-11-06", "2026-11-09"]
    assert sources.earnings_days(saturday)[0] == "2026-11-09"


def test_nasdaq_days_merge_into_one_earnings_result(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(money_module, "read_contexts", lambda *_args, **_kwargs: [])
    _fake_sources(monkeypatch)
    now = datetime(2026, 11, 2, 9, 0, tzinfo=sources.PACIFIC)

    def fetch(day, symbols, _ctx):
        if day == "2026-11-05":
            raise HttpStatusError("GET", "nasdaq", 503)
        rows = {"2026-11-02": [("AAPL", "amc")], "2026-11-04": [("FIG", "amc")]}.get(day, [])
        return {"items": [{"symbol": symbol, "date": day, "hour": hour, "eps_estimate": None} for symbol, hour in rows],
                "date": day}

    monkeypatch.setattr(sources, "fetch_nasdaq_earnings", fetch)
    plugin = MoneyRadar({"id": "money_radar"})
    context = money_module.TaskContext.never_cancelled(deadline_monotonic=1e12)
    payload = plugin._payload({"symbols": "AAPL, FIG"}, Device(), now, allow_network=True, context=context)

    earnings = payload["earnings"]
    assert [item["symbol"] for item in earnings["data"]["items"]] == ["AAPL", "FIG"]
    assert (earnings["data"]["source"], earnings["data"]["days"]) == ("nasdaq", 5)
    # One day that could not be read marks the result, not the page, as degraded.
    assert earnings["state"] == "stale_cache" and earnings["error"] == "HttpStatusError"
    image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, now)
    assert image.size == (800, 480)


def test_keys_and_contact_switch_on_earnings_and_filings(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(money_module, "read_contexts", lambda *_args, **_kwargs: [])
    _fake_sources(monkeypatch)
    seen = {}
    monkeypatch.setattr(sources, "fetch_earnings", lambda symbols, key, *_args: seen.setdefault("key", key) and {
        "items": [{"symbol": "TSLA", "date": "2026-10-28", "hour": "amc", "eps_estimate": 0.5}]})
    monkeypatch.setattr(sources, "fetch_ciks", lambda symbols, contact, _ctx: seen.setdefault("contact", contact)
                        and {"map": {"TSLA": 1318605}})
    monkeypatch.setattr(sources, "fetch_filings", lambda *_args: {
        "items": [{"symbol": "TSLA", "form": "8-K", "date": "2026-10-19", "items": ["2.02"], "description": ""}],
        "insider": {"TSLA": 2}})
    plugin = MoneyRadar({"id": "money_radar"})
    payload = plugin._payload({"secContact": "me@example.com", "symbols": "TSLA"},
                              Device({"FINNHUB_API_KEY": "k"}), NOW, allow_network=True,
                              context=money_module.TaskContext.never_cancelled(deadline_monotonic=1e12))

    assert seen == {"key": "k", "contact": "me@example.com"}
    assert payload["earnings"]["state"] == payload["filings"]["state"] == "live"
    image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "night"}}, NOW)
    assert image.size == (800, 480)


def _canvas(mode):
    return PageCanvas(money_render._palette({"_inkypi_theme": {"mode": mode}}))


def _luminance(colour):
    def channel(value):
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(value) for value in colour[:3])
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _hex(colour):
    return "#" + "".join(f"{channel:02X}" for channel in colour[:3])


def test_holding_chips_wear_their_brands_published_colours_unchanged():
    canvas = _canvas("day")
    ink, paper = canvas.color("ink"), canvas.color("paper")

    assert _hex(chip_style(canvas, "NVDA")[0]) == "#76B900"
    assert _hex(chip_style(canvas, "TSLA")[0]) == "#E82127"
    assert _hex(chip_style(canvas, "SPY")[0]) == "#001AFF"
    assert chip_style(canvas, "NTDOY") == (paper, (0xE6, 0x00, 0x12), (0xE6, 0x00, 0x12))
    assert chip_style(canvas, "AAPL") == (ink, paper, None)
    assert chip_style(canvas, "SPCX") == (paper, ink, ink)
    # Vanguard's funds share its maroon; an unknown ticker keeps the plain ink chip.
    assert chip_style(canvas, "VTI") == chip_style(canvas, "vxus")
    assert _hex(chip_style(canvas, "VTI")[0]) == "#96151D"
    assert chip_style(canvas, "ZZZZ") == (ink, paper, None)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_every_brand_chip_keeps_its_text_legible(mode):
    canvas = _canvas(mode)
    for symbol in [*money_render.BRAND_CHIPS, "ZZZZ"]:
        fill, text, _outline = chip_style(canvas, symbol)
        lighter, darker = sorted((_luminance(fill), _luminance(text)), reverse=True)
        assert (lighter + 0.05) / (darker + 0.05) >= 3, symbol
    # At night the monochrome chips invert with the page instead of vanishing into it.
    assert chip_style(canvas, "AAPL")[0] == canvas.color("ink")


def test_price_text_scales_decimals():
    assert price_text(84476.2) == "$84,476"
    assert price_text(3512.4) == "$3,512"
    assert price_text(23.456) == "$23.46"
    assert price_text(0.12345) == "$0.1235"


@pytest.mark.parametrize("key", ["cpi", "unemployment", "dxy", "gold", "fed_funds", "mortgage30", "curve"])
def test_every_macro_indicator_has_its_own_icon(key):
    icon = money_render._asset(f"macro-{key}", money_render.MACRO_ICON_SIZE)
    assert icon is not None and icon.height <= money_render.MACRO_ICON_SIZE
    assert icon.getchannel("A").getextrema()[1] == 255
    # The stored artwork keeps a transparent background (a card icon only at its rounded corners).
    with money_render.Image.open(money_render.ASSETS / f"macro-{key}.png") as source:
        assert source.convert("RGBA").getchannel("A").getextrema()[0] == 0


def test_macro_tiles_put_the_icon_before_the_title():
    canvas = PageCanvas(money_render._palette({}), family="Microsoft YaHei")
    payload = {"macro": {"data": {"cpi": {"value": 3.7, "previous": 3.4, "period": "2026-09"}, "source": "BLS"}},
               "markets": {"data": {"quotes": {"GC=F": {"last": 4030.0, "month_ago": 4318.0}}}}}
    money_render._macro_tiles(canvas, payload)
    # The cart's warm red-orange sits left of where the title text starts (below the card's colour bar).
    corner = canvas.image.crop((408, 211, 430, 226)).convert("RGB")
    assert any(r > 180 and g < 140 for r, g, _b in corner.get_flattened_data())
    # Each card's top bar is its kind's colour: macro for CPI, commodity for gold.
    assert canvas.image.getpixel((450, 206)) == money_render.KIND_COLOURS["宏观"]
    assert canvas.image.getpixel((647, 206)) == money_render.KIND_COLOURS["商品"]


def test_holdings_keep_two_earnings_rows_and_give_the_rest_to_the_news(monkeypatch):
    canvas = PageCanvas(money_render._palette({}), family="Microsoft YaHei")
    earnings_rows, news_calls = [], []
    monkeypatch.setattr(money_render, "_earnings", lambda *args: earnings_rows.append(args[-1]))
    monkeypatch.setattr(money_render, "_news", lambda _canvas, items, _now, left, right, _top, rows:
                        news_calls.append((len(items), left, right, rows)))
    news = [{"symbol": "TSLA", "title": f"Story {index}", "time": "2026-10-21T20:05:00+00:00"} for index in range(6)]
    reports = [{"symbol": symbol, "date": "2026-10-28"} for symbol in ("TSLA", "AAPL", "NVDA")]
    payload = {"earnings": {"state": "live", "data": {"items": reports}}, "filings": {"state": "disabled", "data": {}},
               "news": {"data": {"items": news}}, "symbols": ["TSLA"], "symbols_from_portfolio": True}

    money_render._holdings(canvas, payload, NOW)

    assert earnings_rows == [money_render.EARNINGS_ROWS]
    # The halves stay split: three stories under the earnings, the next five down the right half.
    assert news_calls == [(6, 22, 390, 3), (3, 410, 778, 5)]
    # Two reports share one row across the columns; none due takes one line for saying so.
    for count, rows in ((2, 1), (0, 1)):
        earnings_rows.clear(), news_calls.clear()
        payload["earnings"]["data"]["items"] = reports[:count]
        money_render._holdings(canvas, payload, NOW)
        assert earnings_rows == [rows] and news_calls[0] == (6, 22, 390, 4)


def test_no_nasdaq_report_due_says_so_for_the_coming_trading_days(monkeypatch):
    canvas = PageCanvas(money_render._palette({}), family="Microsoft YaHei")
    drawn = []
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs: drawn.append(text) or 10)

    money_render._earnings(canvas, {"earnings": {"data": {"items": [], "source": "nasdaq", "days": 5}}}, NOW,
                           22, 390, 378, 1)
    money_render._earnings(canvas, {"earnings": {"data": {"items": []}}}, NOW, 22, 390, 378, 1)

    assert drawn == ["近 5 个交易日持仓无财报", "45 天内持仓无财报"]


def test_the_dollar_card_shows_each_currency_by_its_flag_and_sign():
    canvas = PageCanvas(money_render._palette({}), family="Microsoft YaHei")
    days = [("2026-10-%02d" % day, 0) for day in range(20, 27)]
    series = {"CNY": [(day, 6.70) for day, _ in days], "EUR": [(day, 0.891) for day, _ in days],
              "JPY": [(day, 156.82) for day, _ in days], "HKD": [(day, 7.842) for day, _ in days]}
    drawn = []
    original = canvas.text

    def record(xy, text, *args, **kwargs):
        drawn.append(text)
        return original(xy, text, *args, **kwargs)

    canvas.text = record
    money_render._fx_tile(canvas, {"fx": {"data": {"series": series}}}, (10, 200))

    # The yuan rate and each rate along the foot carry their currency's sign after its flag; the
    # yen keeps its decimal only while the three fit the card (that depends on the font's widths).
    assert {"¥6.7000", "€0.89", "HK$7.84"} <= set(drawn) and not any("欧元" in str(text) for text in drawn)
    assert {"¥157", "¥156.8"} & set(drawn)
    foot = {canvas.image.getpixel((x, 187)) for x in range(20, 200)}
    assert any(blue > 120 and red < 60 for red, _green, blue in foot)  # the EU flag's blue


def test_holdings_are_shown_by_their_logos_alone_and_a_chip_only_without_one(monkeypatch):
    from plugins.money_radar import news_rows

    canvas = PageCanvas(money_render._palette({}), family="Microsoft YaHei")
    chips = []
    monkeypatch.setattr(news_rows, "chip", lambda _canvas, x, y, symbol, width=64: chips.append(symbol) or width)
    monkeypatch.setattr(money_render, "_draw_chip", lambda _canvas, box, symbol, radius: chips.append(symbol))
    news = [{"symbol": symbol, "title": f"{symbol} story", "time": "2026-10-21T20:05:00+00:00"}
            for symbol in ("NTDOY", "SPY", "ZZZZ")]
    payload = {"earnings": {"state": "disabled", "data": {}}, "filings": {"state": "disabled", "data": {}},
               "news": {"data": {"items": news}}, "symbols": ["NTDOY", "SPY", "ZZZZ"], "symbols_from_portfolio": True}

    money_render._holdings(canvas, payload, NOW)

    # Nintendo and SPDR show as their logos in the header and the rows; a ticker with no logo
    # keeps its chip in both.
    assert chips == ["ZZZZ", "ZZZZ"]
    nintendo = money_render._holding_logo(canvas, "NTDOY", money_render.HEADER_HOLDING_LOGO_SIZE,
                                          money_render.HEADER_HOLDING_LOGO_WIDTH)
    assert nintendo.width > money_render.HOLDING_LOGO_SLOT  # the wordmark keeps a readable width
    assert news_rows.mark(canvas, 30, 400, "NTDOY") == news_rows.MARK_SLOT


def test_earnings_rows_lead_with_the_holdings_mark():
    day = PageCanvas(money_render._palette({}))
    night = PageCanvas(money_render._palette({"_inkypi_theme": {"mode": "night"}}))

    google = money_render._holding_logo(day, "GOOGL", money_render.HOLDING_LOGO_SIZE)
    apple = money_render._holding_logo(night, "aapl", money_render.HOLDING_LOGO_SIZE)

    assert google.height <= money_render.HOLDING_LOGO_SIZE and google.width <= money_render.HOLDING_LOGO_SLOT
    # Apple's black mark takes the night ink.
    assert night.color("ink") in {pixel[:3] for pixel in apple.get_flattened_data() if pixel[3] == 255}
    assert money_render._holding_logo(day, "ZZZZ", money_render.HOLDING_LOGO_SIZE) is None


def test_earnings_dates_stand_in_two_columns_under_the_generated_calendar(monkeypatch):
    canvas = PageCanvas(money_render._palette({}), family="Microsoft YaHei")
    drawn, pasted = [], []
    original_text, original_paste = canvas.text, canvas.image.paste
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs:
                        drawn.append((round(xy[0]), round(xy[1]), text)) or original_text(xy, text, *args, **kwargs))
    monkeypatch.setattr(canvas.image, "paste", lambda image, box=None, mask=None:
                        pasted.append((image.size, box)) or original_paste(image, box, mask))
    items = [{"symbol": symbol, "date": day, "hour": hour} for symbol, day, hour in (
        ("GOOGL", "2026-10-28", "amc"), ("AAPL", "2026-11-02", "amc"), ("FIG", "2026-11-04", ""),
        ("TTWO", "2026-11-09", ""), ("NVDA", "2026-11-17", "amc"))]

    used = money_render._earnings(canvas, {"earnings": {"data": {"items": items}}}, NOW, 22, 390, 378,
                                  money_render.EARNINGS_ROWS)

    # Four dates in two rows: the nearest two down the left column, the next two down the right.
    assert used == money_render.EARNINGS_ROWS == 2
    symbols = {text: (x, y) for x, y, text in drawn if text in {"GOOGL", "AAPL", "FIG", "TTWO", "NVDA"}}
    assert set(symbols) == {"GOOGL", "AAPL", "FIG", "TTWO"}
    assert symbols["GOOGL"][1] == symbols["FIG"][1] < symbols["AAPL"][1] == symbols["TTWO"][1]
    assert symbols["GOOGL"][0] < 206 < symbols["FIG"][0]
    # Every cell keeps its after-close tag, and the dates drop their weekday together.
    assert sum(text == "盘后" for *_, text in drawn) == 2
    assert {text for *_, text in drawn if "/" in str(text)} == {"10/28", "11/02", "11/04", "11/09"}
    # Each cell leads with 科技与游戏's generated calendar icon.
    icon = money_render._calendar_icon()
    assert icon.height == money_render.CALENDAR_ICON_HEIGHT
    assert sum(size == icon.size for size, _box in pasted) == 4


@pytest.mark.parametrize("night", [False, True])
def test_macro_tiles_name_bls_by_its_official_logo(monkeypatch, night):
    canvas = PageCanvas(money_render._palette({"_inkypi_theme": {"mode": "night" if night else "day"}}),
                        family="Microsoft YaHei")
    drawn = []
    original = canvas.text
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs: drawn.append(text) or original(xy, text, *args, **kwargs))
    payload = {"macro": {"data": {"cpi": {"value": 3.7, "previous": 3.4, "period": "2026-09"}, "source": "BLS"}},
               "markets": {"data": {"quotes": {}}}}
    money_render._macro_tiles(canvas, payload)
    # "9 月" stays words; the source is the BLS seal (its red stripes) at the tile's top right.
    assert "9 月" in drawn and not any("BLS" in str(text) for text in drawn)
    seal = canvas.image.crop((565, 208, 584, 226)).convert("RGB")
    assert any(r > 170 and g < 90 and b < 90 for r, g, b in seal.get_flattened_data())
    # A source without a logo keeps its name.
    drawn.clear()
    payload["macro"]["data"]["source"] = "OECD"
    money_render._macro_tiles(canvas, payload)
    assert "9 月 · OECD" in drawn


def test_cnn_fear_and_greed_reads_its_score_band_and_history():
    payload = {"fear_and_greed": {"score": 34.6, "rating": "fear", "timestamp": "2026-10-30T00:00:00+00:00",
                                  "previous_close": 34.6, "previous_1_week": 16.69, "previous_1_month": 30.31},
               "fear_and_greed_historical": {"data": [{"x": 1, "y": 20.0}, {"x": 2, "y": "bad"}, {"x": 3, "y": 34.6}]}}
    reading = sources.normalize_fear_greed(payload)

    assert (reading["score"], reading["week"], reading["month"], reading["history"]) == (34.6, 16.69, 30.31, [20.0, 34.6])
    assert [sources.fear_greed_band(score)[1] for score in (10, 30, 50, 60, 90)] == [
        "极度恐惧", "恐惧", "中性", "贪婪", "极度贪婪"]
    with pytest.raises(ValueError):
        sources.normalize_fear_greed({"fear_and_greed": {"score": None}})


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_fear_and_greed_gauge_sits_beside_the_yield_curve(monkeypatch, mode):
    canvas = PageCanvas(money_render._palette({"_inkypi_theme": {"mode": mode}}), family="Microsoft YaHei")
    drawn = []
    original = canvas.text
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs: drawn.append(text) or original(xy, text, *args, **kwargs))

    money_render._fear_greed(canvas, {"fear_greed": {"data": {"score": 34.6, "week": 16.7, "month": 30.3}}})

    assert {"恐惧贪婪", "35", "恐惧", "周前 17 · 月前 30"} <= set(drawn)
    left, top, right, bottom = money_render.FEAR_GREED_CARD
    assert money_render.CURVE_CARD[2] < left
    gauge = canvas.image.crop((left, top + 30, right, top + 80)).convert("RGB")
    assert money_render.FEAR_GREED_COLOURS[0] in set(gauge.get_flattened_data())  # the red end of the dial
    drawn.clear()
    money_render._fear_greed(canvas, {"fear_greed": {"data": {}}})
    assert "暂不可用" in drawn


@pytest.mark.parametrize("symbol", ["BRK.B", "brk-b", "BRK/B", "BRK.A"])
def test_berkshire_shares_find_the_stock_pages_monogram(symbol):
    assert money_render.holding_logo_name(symbol) == "brk"
    assert money_render.holding_logo_name("NVDA") == "nvda"


@pytest.mark.parametrize("mode", ["day", "night"])
def test_berkshires_navy_mark_reads_on_both_grounds(mode):
    canvas = PageCanvas(money_render._palette({"_inkypi_theme": {"mode": mode}}))

    logo = money_render._holding_logo(canvas, "BRK.B", money_render.HOLDING_LOGO_SIZE)

    solid = {pixel[:3] for pixel in logo.get_flattened_data() if pixel[3] == 255}
    assert solid
    if mode == "night":
        assert solid == {canvas.color("ink")}
    else:
        assert all(blue > 2 * red for red, _green, blue in solid)


def test_share_classes_match_nasdaqs_and_yahoos_spelling():
    payload = {"data": {"rows": [{"symbol": "BRK/B", "time": "time-pre-market", "epsForecast": "$4.81"}]}}

    items = sources.normalize_nasdaq_earnings(payload, "2026-11-06", ("BRK.B", "AAPL"))["items"]

    assert items == [{"symbol": "BRK.B", "date": "2026-11-06", "hour": "bmo", "eps_estimate": 4.81,
                      "eps_year_ago": None}]
    assert (sources.yahoo_symbol("BRK.B"), sources.yahoo_symbol("BRK/B"), sources.yahoo_symbol("AAPL")) == (
        "BRK-B", "BRK-B", "AAPL")


TRENDING = {"coins": [
    {"item": {"id": "pudgy-penguins", "symbol": "pengu", "name": "Pudgy Penguins", "market_cap_rank": 114,
              "small": "https://coin-images.coingecko.com/coins/images/52622/small/PENGU.png",
              "data": {"price_change_percentage_24h": {"usd": 0.137}}}},
    {"item": {"id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "market_cap_rank": 1,
              "small": "https://coin-images.coingecko.com/coins/images/1/small/bitcoin.png"}},
    {"item": {"id": "bittensor", "symbol": "TAO", "name": "Bittensor", "market_cap_rank": 39,
              "small": "https://coin-images.coingecko.com/coins/images/28452/small/tao.jpeg",
              "data": {"price_change_percentage_24h": {"usd": -2.94}}}},
    {"item": {"id": "", "symbol": "X"}}, "junk"],
    "nfts": [{"id": "ignored"}]}


def test_coingeckos_trending_coins_skip_the_ones_the_page_already_shows():
    trending = sources.normalize_trending(TRENDING, ("bitcoin", "ethereum"))

    assert [(coin["id"], coin["symbol"], coin["rank"], coin["change_24h"]) for coin in trending["coins"]] == [
        ("pudgy-penguins", "PENGU", 114, 0.1), ("bittensor", "TAO", 39, -2.9)]
    assert trending["coins"][0]["thumb"].startswith("https://coin-images.coingecko.com/")
    assert sources.valid_trending(trending) and not sources.valid_trending({"coins": []})


def test_trending_coins_carry_their_official_logos_from_coingeckos_image_host(monkeypatch):
    real_logo = sources._coin_logo
    monkeypatch.setattr(sources, "_get", lambda *_args, **_kwargs: TRENDING)
    fetched = []
    monkeypatch.setattr(sources, "_coin_logo", lambda url, _ctx: fetched.append(url) or "UE5H")

    trending = sources.fetch_trending(("bitcoin",), None)

    assert [coin["logo"] for coin in trending["coins"]] == ["UE5H", "UE5H"]
    assert all("thumb" not in coin for coin in trending["coins"]) and len(fetched) == 2
    # A logo comes only from CoinGecko's own image hosts.
    assert real_logo("https://example.com/a.png", None) == ""


def _trending_coin(symbol, colour):
    import base64
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.new("RGBA", (32, 32), colour).save(out, format="PNG")
    return {"id": symbol.lower(), "symbol": symbol, "logo": base64.b64encode(out.getvalue()).decode("ascii")}


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_crypto_tiles_list_whats_trending_on_coingecko(monkeypatch, mode):
    canvas = PageCanvas(money_render._palette({"_inkypi_theme": {"mode": mode}}), family="Microsoft YaHei")
    drawn = []
    original = canvas.text
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs: drawn.append(text) or original(
        xy, text, *args, **kwargs))
    coins = [{"id": "bitcoin", "symbol": "BTC", "name": "Bitcoin", "price": 84476.0, "change_24h": 2.4,
              "change_7d": 3.5, "sparkline": [1, 2, 3]},
             {"id": "ethereum", "symbol": "ETH", "name": "Ethereum", "price": 2323.0, "change_24h": -1.3,
              "change_7d": -3.2, "sparkline": [3, 2, 1]}]
    symbols = ("PENGU", "REBOOT", "DENIM", "PEARL", "ZRO", "INJ")
    trending = [_trending_coin(symbol, (0xF2, 0x8C, 0x28, 255)) for symbol in symbols]
    payload = {"crypto": {"data": {"coins": coins}}, "trending": {"data": {"coins": trending}}}

    money_render._crypto_tiles(canvas, payload)
    page = canvas.image

    assert "热搜" in drawn
    shown = [symbol for symbol in symbols if symbol in drawn]
    # The bottom rows are the list's own: it runs from the first coin tile into the second, in
    # CoinGecko's order, and the 7-day change moves to the end of its sparkline.
    assert shown[:4] == ["PENGU", "REBOOT", "DENIM", "PEARL"]
    assert {"7 天", "+3.5%", "-3.2%"} <= set(drawn)
    for left, right in money_render.TILES[1:3]:
        row = page.crop((left + 60, 180, right - 6, 195)).convert("RGB")
        assert (0xF2, 0x8C, 0x28) in set(row.get_flattened_data())  # a logo in each tile's bottom row

    drawn.clear()
    money_render._crypto_tiles(canvas, {"crypto": {"data": {"coins": coins}}})
    assert "热搜" not in drawn and "7 天" in drawn


def test_trending_is_an_extra_feed_outside_the_pages_provenance(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(money_module, "read_contexts", lambda *_args, **_kwargs: [])
    _fake_sources(monkeypatch)
    monkeypatch.setattr(sources, "fetch_trending", lambda coins, _ctx: {"coins": [
        {"id": "bittensor", "symbol": "TAO", "logo": ""}]} if "bitcoin" in coins else pytest.fail(coins))
    captured = {}
    original = money_render.render_page
    monkeypatch.setattr(money_render, "render_page", lambda size, payload, *args: captured.update(payload) or original(
        size, payload, *args))

    MoneyRadar({"id": "money_radar"}).generate_image({"_inkypi_theme": {"mode": "day"}}, Device())

    assert captured["trending"]["data"]["coins"][0]["symbol"] == "TAO"
    text = Path(money_module.__file__).read_text(encoding="utf-8")
    assert '"trending"' in text and 'results["trending"]' not in text


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_header_is_one_row_of_source_logos_without_the_colour_key(monkeypatch, mode):
    from plugins.money_radar import render as money_render

    drawn = []
    original = money_render.PageCanvas.text
    monkeypatch.setattr(money_render.PageCanvas, "text", lambda self, xy, text, *args, **kwargs: drawn.append(
        str(text)) or original(self, xy, text, *args, **kwargs))
    for name in ("_fx_tile", "_crypto_tiles", "_yield_tile", "_curve", "_fear_greed", "_macro_tiles", "_holdings"):
        monkeypatch.setattr(money_render, name, lambda *args, **options: None)

    image = render_page((800, 480), {}, {"_inkypi_theme": {"mode": mode}}, NOW)

    # The kinds' colour key is gone from the header (the cards still wear their colours).
    assert not set(drawn) & set(money_render.KIND_COLOURS)
    left, right = image.info["source_logos"]
    assert 150 < left < right < 650 and right - left > 300
    # One row: every logo is centred on the header's middle line, the tallest that fits.
    canvas = money_render.PageCanvas(money_render._palette({"_inkypi_theme": {"mode": mode}}))
    assert money_render._source_logos(canvas, 0, 40, mode == "night") is None
    wide = money_render._source_logos(canvas, 0, 2000, mode == "night")
    assert wide is not None and wide[1] - wide[0] > right - left


def test_one_or_two_reports_take_a_line_each_to_show_their_earnings_a_share(monkeypatch):
    canvas = PageCanvas(money_render._palette({}), family="Microsoft YaHei")
    drawn = []
    original = canvas.text
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs:
                        drawn.append((round(xy[0]), round(xy[1]), text)) or original(xy, text, *args, **kwargs))
    cost = {"symbol": "COST", "date": "2026-10-28", "hour": "amc", "eps_estimate": 4.92, "eps_year_ago": 4.34}
    fig = {"symbol": "FIG", "date": "2026-11-04", "hour": "", "eps_estimate": -0.22, "eps_year_ago": None}
    plain = {"symbol": "TSLA", "date": "2026-11-05", "hour": ""}
    assert money_render.earnings_figures(cost) == ["预期 $4.92 · 去年 $4.34", "预期 $4.92"]
    assert money_render.earnings_figures(fig) == ["预期 -$0.22"] and money_render.earnings_figures(plain) == []

    def payload(*items):
        return {"earnings": {"data": {"items": list(items)}}}

    # Two reports with figures: a line each (two rows), the figures inside the half before the days left.
    assert money_render._earnings_rows(payload(cost, fig), NOW) == 2
    assert money_render._earnings(canvas, payload(cost, fig), NOW, 22, 390, 378, 2) == 2
    spots = {text: (x, y) for x, y, text in drawn}
    assert spots["COST"][1] < spots["FIG"][1] and max(spots["COST"][0], spots["FIG"][0]) < 206
    assert spots["预期 $4.92 · 去年 $4.34"][1] == spots["COST"][1] and spots["预期 -$0.22"][1] == spots["FIG"][1]
    assert all(22 <= x <= 390 for x, _y, _text in drawn)
    # Without a figure, and with more reports than lines, the columns stay as they were.
    assert money_render._earnings_rows(payload(plain, {**plain, "symbol": "AAPL"}), NOW) == 1
    assert money_render._earnings_rows(payload(cost, fig, plain), NOW) == 2
    drawn.clear()
    money_render._earnings(canvas, payload(cost, fig, plain), NOW, 22, 390, 378, 2)
    assert not any("预期" in str(text) for *_xy, text in drawn)
    # A line too narrow for both figures keeps the estimate.
    drawn.clear()
    money_render._earnings(canvas, payload(cost), NOW, 22, 290, 378, 1)
    assert [text for *_xy, text in drawn if "预期" in str(text)] == ["预期 $4.92"]
