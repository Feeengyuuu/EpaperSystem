import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.money_radar import money_radar as money_module  # noqa: E402
from plugins.money_radar import sources  # noqa: E402
from plugins.money_radar.money_radar import MoneyRadar  # noqa: E402
from plugins.money_radar import render as money_render  # noqa: E402
from plugins.money_radar.render import render_page  # noqa: E402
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

    def bad_extra(book, now, *, allow_network, context, force, coins):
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


def test_an_unread_calendar_day_is_not_told_as_no_report(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(money_module, "read_contexts", lambda *_args, **_kwargs: [])
    _fake_sources(monkeypatch)
    now = datetime(2026, 11, 2, 9, 0, tzinfo=sources.PACIFIC)
    unread = {"2026-11-05"}

    def fetch(day, _symbols, _ctx):
        if day in unread:
            raise HttpStatusError("GET", "nasdaq", 503)
        return {"items": [], "date": day}

    monkeypatch.setattr(sources, "fetch_nasdaq_earnings", fetch)
    plugin = MoneyRadar({"id": "money_radar"})
    context = money_module.TaskContext.never_cancelled(deadline_monotonic=1e12)

    def earnings():
        return plugin._payload({"symbols": "AAPL"}, Device(), now, allow_network=True, context=context)["earnings"]

    # The page then says the calendar is unavailable, still under Nasdaq's logo.
    assert (earnings()["data"], earnings()["source"]) == ({}, "nasdaq")
    unread.clear()
    assert earnings()["data"] == {"items": [], "source": "nasdaq", "days": 5}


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


def test_cnn_fear_and_greed_reads_its_score_band_and_history():
    payload = {"fear_and_greed": {"score": 34.6, "rating": "fear", "timestamp": "2026-10-30T00:00:00+00:00",
                                  "previous_close": 34.6, "previous_1_week": 16.69, "previous_1_month": 30.31},
               "fear_and_greed_historical": {"data": [{"x": 1790000000000, "y": 20.0}, {"x": 2, "y": "bad"},
                                                      {"x": 1790086400000, "y": 34.6}]}}
    reading = sources.normalize_fear_greed(payload)

    assert (reading["score"], reading["week"], reading["month"], reading["history"]) == (
        34.6, 16.69, 30.31, [[1790000000, 20.0], [1790086400, 34.6]])
    assert [sources.fear_greed_band(score)[1] for score in (10, 30, 50, 60, 90)] == [
        "极度恐惧", "恐惧", "中性", "贪婪", "极度贪婪"]
    with pytest.raises(ValueError):
        sources.normalize_fear_greed({"fear_and_greed": {"score": None}})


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
