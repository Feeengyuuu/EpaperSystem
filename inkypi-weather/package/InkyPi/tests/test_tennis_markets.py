"""Match both names, the tour and kickoff before putting prices alongside an ESPN score."""

import contextlib
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.sports_dashboard import tennis_markets as markets  # noqa: E402
from tests.test_sports_extra_feeds import _Plugin  # noqa: E402

NOW = datetime(2026, 12, 16, 19, 45, tzinfo=timezone.utc)
START = "2026-12-16T20:00:00Z"
NAMES = ["Greet Minnen", "Maria Timofeeva"]


def match(state="pre"):
    return {"date": START, "state": state, "players": [{"name": name} for name in NAMES]}


def poly(kind, names, bid, ask, line=None, **kwargs):
    return {"sportsMarketType": kind, "outcomes": json.dumps(names), "bestBid": bid, "bestAsk": ask,
            "active": True, "closed": False, "acceptingOrders": True, "line": line, **kwargs}


def event(*quotes, **kwargs):
    return {"teams": [{"name": n} for n in NAMES], "seriesSlug": "wta", "startTime": START,
            "markets": list(quotes), **kwargs}


def kalshi():
    return {"series_ticker": "KXWTACHALLENGERMATCH", "markets": [
        {"status": "active", "yes_sub_title": name, "expected_expiration_time": START,
         "yes_bid_dollars": bid, "yes_ask_dollars": ask}
        for name, bid, ask in [(NAMES[1], "0.23", "0.25"), (NAMES[0], "0.75", "0.77")]]}


def test_prices_follow_the_player_on_screen_even_when_provider_order_differs():
    obj = event(poly("moneyline", NAMES[::-1], .26, .28),
                poly("tennis_game_handicap", NAMES[::-1], .44, .46, -2.5),
                poly("tennis_match_totals", ["Under", "Over"], .42, .44, 21.5),
                poly("tennis_first_set_winner", NAMES, .99, .99))
    assert markets.poly_prices(obj, "WTA", match()) == {
        "poly": [73, 27], "handicap": {"unit": "局", "line": 2.5, "prices": [55, 45]},
        "total": {"unit": "局", "line": 21.5, "prices": [57, 43]}}
    assert markets.kalshi_prices(kalshi(), "WTA", match()) == {"kalshi": [76, 24]}


def test_main_lines_prefer_games_and_competitive_quotes_without_confusing_sets_with_games():
    obj = event(poly("tennis_set_totals", ["Over 2.5", "Under 2.5"], .54, .56, 2.5),
                poly("tennis_match_totals", ["Over", "Under"], .01, .99, 20.5),
                poly("tennis_set_handicap", NAMES, .45, .47, -1.5),
                poly("tennis_game_handicap", NAMES, .55, .57, -3.5))
    result = markets.poly_prices(obj, "WTA", match())
    assert result["total"] == {"unit": "盘", "line": 2.5, "prices": [55, 45]}
    assert result["handicap"] == {"unit": "局", "line": -3.5, "prices": [56, 44]}


@pytest.mark.parametrize("values", [
    {"closed": True}, {"ended": True}, {"startTime": "2026-12-19T20:00Z"}, {"seriesSlug": "atp"},
    {"teams": [{"name": "Other Minnen"}, {"name": NAMES[1]}]}, {"startTime": None}
])
def test_no_quotes_for_finished_mismatched_or_undated_events(values):
    assert not markets.poly_prices(event(poly("moneyline", NAMES, .45, .47), **values), "WTA", match())


@pytest.mark.parametrize("invalid", [
    {"closed": True}, {"active": False}, {"acceptingOrders": False}, {"bestBid": 0}, {"bestAsk": 1},
    {"bestAsk": "nan"}, {"bestBid": None}, {"bestBid": .96}, {"bestBid": .01, "bestAsk": .99},
    {"outcomes": "invalid"}, {"outcomes": '["Other Minnen", "Maria Timofeeva"]'},
    {"sportsMarketType": "tennis_first_set_winner"},
])
def test_an_unavailable_or_wide_book_is_never_presented_as_an_even_price(invalid):
    assert not markets.poly_prices(event({**poly("moneyline", NAMES, .45, .47), **invalid}), "WTA", match())


def test_kalshi_checks_both_legs_and_rejects_late_or_unrelated_contracts():
    data = kalshi()
    assert not markets.kalshi_prices(data, "ATP", match())
    assert not markets.kalshi_prices(data, "WTA", match("post"))
    for changed in ({"status": "finalized"}, {"expected_expiration_time": "2026-11-21T12:00Z"},
                    {"yes_sub_title": "John Minnen"}, {"yes_bid_dollars": ".25", "yes_ask_dollars": ".27"}):
        data = kalshi()
        data["markets"][1].update(changed)
        assert not markets.kalshi_prices(data, "WTA", match())


def test_prices_are_short_lived_match_specific_and_optional(tmp_path, monkeypatch):
    hits = []

    class Client:
        def request_json(self, method, url, **kwargs):
            hits.append(url)
            assert method == "GET" and kwargs["max_bytes"] and kwargs["timeout"] <= 4
            if "polymarket" in url:
                return SimpleNamespace(data=[event(poly("moneyline", NAMES, .74, .76))])
            if kwargs["params"]["series_ticker"] == "KXWTACHALLENGERMATCH":
                return SimpleNamespace(data={"events": [kalshi()]})
            raise TimeoutError

    monkeypatch.setattr(markets.extra_feeds, "create_single_attempt_http_client", lambda: contextlib.nullcontext(Client()))
    plugin = _Plugin(tmp_path)

    def fetch(when, settings=None, state="pre"):
        row = match(state)
        markets.attach_prices(plugin, settings or {}, [{"tour": "WTA", "shown": [row]}], when)
        return row.get("prices") or {}

    assert not fetch(NOW, state="post") and not hits
    assert not fetch(NOW, {"_theme_render_only": True}) and not hits
    result = fetch(NOW)
    assert result["poly"] == [75, 25] and result["kalshi"] == [76, 24] and 2 <= len(hits) <= 3
    hits.clear()
    assert fetch(NOW + timedelta(minutes=1)) == result
    assert not fetch(NOW + timedelta(minutes=30), {"_theme_render_only": True}) and not hits
    assert not fetch(NOW, {"_theme_render_only": True}, "in") and not hits


@pytest.mark.parametrize("time_label", ["Time TBD", "TBA"])
def test_unknown_start_never_queries_a_market_for_a_placeholder_date(tmp_path, monkeypatch, time_label):
    hits = []
    monkeypatch.setattr(markets.extra_feeds, "load", lambda *args, **kwargs: hits.append(args[2]) or ({}, ""))
    row = {**match(), "detail": time_label}
    markets.attach_prices(_Plugin(tmp_path), {}, [{"tour": "WTA", "shown": [row]}], NOW)
    assert not hits and "prices" not in row
