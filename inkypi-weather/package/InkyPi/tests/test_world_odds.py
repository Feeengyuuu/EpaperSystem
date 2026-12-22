import json
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.world_odds import sources  # noqa: E402
from plugins.world_odds.render import chance_text, money_text, points_between, render_page  # noqa: E402

NOW = datetime(2026, 10, 28, 22, 0, tzinfo=sources.PACIFIC)


def _market(name, yes, change=0.0, volume=0.0, image=None, token="11"):
    return {"groupItemTitle": name, "outcomePrices": json.dumps([str(yes), str(1 - yes)]), "oneDayPriceChange": change,
            "volume24hr": volume, "image": image, "clobTokenIds": json.dumps([token, "22"]), "active": True}


def test_a_multi_outcome_event_lists_its_markets_likeliest_first():
    event = {"id": 1, "title": "Prime Minister of Israel after the next election?", "volume24hr": 5148981,
             "volume": 78795591, "commentCount": 1605, "endDate": "2026-10-28T03:59:00Z",
             "image": "https://polymarket-upload.s3.us-east-2.amazonaws.com/pm.png",
             "markets": [_market("Gadi Eizenkot", 0.249, -0.08), _market("Benjamin Netanyahu", 0.455, -0.06,
                                                                          image="https://polymarket-upload.s3.us-east-2.amazonaws.com/bn.png"),
                         {**_market("Closed", 0.9), "closed": True}]}
    parsed = sources.normalize_polymarket_event(event, "政治")

    assert [outcome["name"] for outcome in parsed["outcomes"]] == ["Benjamin Netanyahu", "Gadi Eizenkot"]
    assert (parsed["comments"], parsed["ends"]) == (1605, "2026-10-28")
    assert parsed["outcomes"][0]["image"].endswith("/bn.png") and parsed["outcomes"][0]["token"] == "11"


@pytest.mark.parametrize("bad", [None, "unquoted", "NaN", "Infinity", -0.2, 1.5, False])
def test_missing_quotes_do_not_turn_into_zero_or_shift_a_tokens_position(bad):
    assert chance_text(bad) == "—"
    market = {"outcomes": ["Yes", "No"], "outcomePrices": [bad, "0.55"], "clobTokenIds": ["5", "6"],
              "oneDayPriceChange": 0.12}
    event = {"title": "Example", "markets": [market]}
    parsed = sources.normalize_polymarket_event(event, "经济")
    assert [(o["name"], o["chance"], o["token"], o["change"]) for o in parsed["outcomes"]] == [
        ("No", 0.55, "6", -0.12)]
    event["markets"] = [dict(market, groupItemTitle="Missing"), _market("Zero", 0)]
    rows = sources.normalize_polymarket_event(event, "经济")["outcomes"]
    assert [(o["name"], chance_text(o["chance"])) for o in rows] == [("Zero", "<1%")]
    assert sources.normalize_polymarket_event({"title": "Example", "markets": [
        dict(market, outcomePrices=42)]}, "经济") is None


def test_a_binary_event_shows_yes_and_no_with_opposite_moves():
    event = {"id": 2, "title": "Strait of Hormuz traffic returns to normal?", "volume24hr": 72000,
             "markets": [{"outcomes": '["Yes", "No"]', "outcomePrices": '["0.105", "0.895"]', "oneDayPriceChange": -0.01,
                          "clobTokenIds": '["5", "6"]'}]}
    outcomes = sources.normalize_polymarket_event(event, "经济")["outcomes"]

    assert [(o["name"], o["chance"], o["change"], o["token"]) for o in outcomes] == [
        ("No", 0.895, 0.01, "6"), ("Yes", 0.105, -0.01, "5")]


def test_money_chances_and_moves_as_printed():
    assert (money_text(5148981), money_text(177642)) == ("$5.1M", "$178K")
    assert (chance_text(0.455), chance_text(0.004), chance_text(0.996)) == ("46%", "<1%", ">99%")
    # The move is between the two figures as printed, so 13% -> 82% is 69 whatever the decimals.
    assert points_between(0.1315, 0.8233) == 69 and points_between(0.125, 0.1249) == 0


def test_pictures_keep_their_transparency_in_their_own_cache(tmp_path):
    import io
    import time

    from PIL import Image

    from runtime.refresh_contracts import TaskContext
    from utils.remote_thumbnails import load_thumbnails

    buffer = io.BytesIO()
    Image.new("RGBA", (40, 40), (76, 105, 113, 0)).save(buffer, format="PNG")
    url = "https://polymarket-upload.s3.us-east-2.amazonaws.com/seal.png"

    class Http:
        def request_bytes(self, _method, _url, **_kwargs):
            return type("Response", (), {"data": buffer.getvalue()})()

    kwargs = {"http": Http(), "context": TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30),
              "safe_url": sources.safe_image_url, "user_agent": "test"}
    kept = load_thumbnails([url], tmp_path, cached_only=False, keep_alpha=True, **kwargs)[url]
    flat = load_thumbnails([url], tmp_path, cached_only=False, **kwargs)[url]
    cached = load_thumbnails([url], tmp_path, cached_only=True, keep_alpha=True, **kwargs)[url]

    assert (kept.mode, flat.mode, cached.mode) == ("RGBA", "RGB", "RGBA")
    assert cached.getpixel((0, 0))[3] == 0 and len(list(tmp_path.iterdir())) == 2


def _listing(*rows):
    return [{"id": str(identifier), "title": title, "volume24hr": volume} for identifier, title, volume in rows]


def _full(identifier, title, volume):
    return {"id": str(identifier), "title": title, "volume24hr": volume, "liquidity": 3.8e7, "openInterest": 4.2e6,
            "markets": [_market("Yes side", 0.6, 0.02), _market("Other side", 0.3, -0.01)]}


class _FakeGamma:
    """Polymarket's listing (without markets) per tag and each event in full, with chosen failures."""

    def __init__(self, lists, events, broken=()):
        self.lists, self.events, self.broken, self.calls = lists, events, set(broken), []

    def __call__(self, url, context, *, max_bytes, params=None):
        self.calls.append((url, dict(params or {}), max_bytes))
        if url == sources.POLYMARKET_EVENTS:
            assert params["include_markets"] == "false" and max_bytes <= 256 * 1024
            if params["tag_slug"] in self.broken:
                raise RuntimeError("HTTP response exceeded the cap")
            return self.lists.get(params["tag_slug"], [])
        identifier = url.rsplit("/", 1)[-1]
        if identifier in self.broken:
            raise RuntimeError("event failed")
        return self.events[identifier]


def _gamma(broken=()):
    lists = {"politics": _listing((1, "Senate swing states", 2.4e7), (2, "Balance of Power", 8e6)),
             "geopolitics": _listing((3, "US-Iran ceasefire", 1.3e6)),
             "tech": _listing((4, "H100 average rental price in January?", 6e5), (5, "Best AI model", 9e4),
                              (6, "Jensen Huang out as CEO?", 4e4)),
             "pop-culture": _listing((7, "Elon Musk # tweets December 15 - December 22?", 7e6), (8, "Highest grossing movie", 1.6e6))}
    events = {row["id"]: _full(row["id"], row["title"], row["volume24hr"]) for rows in lists.values() for row in rows}
    return _FakeGamma(lists, events, broken)


def test_polymarket_lists_without_markets_then_reads_only_the_lead_and_tiles(monkeypatch):
    gamma = _gamma()
    monkeypatch.setattr(sources, "_get", gamma)
    events = sources.fetch_polymarket(object())["events"]
    read = [url.rsplit("/", 1)[-1] for url, _params, _cap in gamma.calls if url != sources.POLYMARKET_EVENTS]

    # The lead (busiest of all), then each category's busiest that belongs to this page: no prices of
    # chips, no counts of tweets.
    assert read == ["1", "2", "3", "5", "8"]
    lead, tiles = sources.lead_and_categories(events)
    assert lead["id"] == "1" and [tile["id"] for tile in tiles] == ["2", "3", "5", "8"]
    assert (lead["liquidity"], lead["open_interest"]) == (3.8e7, 4.2e6)


def test_one_failing_category_or_event_leaves_the_others(monkeypatch):
    # The politics listing is too large and the best model's event fails: the lead moves to the next
    # busiest, tech falls back to its next event, the rest stand.
    monkeypatch.setattr(sources, "_get", _gamma(broken={"politics", "5"}))
    lead, tiles = sources.lead_and_categories(sources.fetch_polymarket(object())["events"])

    assert lead["id"] == "8"
    assert sorted(tile["id"] for tile in tiles) == ["3", "6"]


def test_a_category_that_fails_leaves_its_tile_to_the_next_busiest(monkeypatch):
    monkeypatch.setattr(sources, "_get", _gamma(broken={"geopolitics"}))
    events = sources.fetch_polymarket(object())["events"]
    _lead, tiles = sources.lead_and_categories(events)

    assert len(events) == 5 and len(tiles) == 4 and "地缘" not in {tile["category"] for tile in tiles}


def test_cancellation_still_ends_the_polymarket_walk(monkeypatch):
    from runtime.refresh_contracts import TaskCancelled

    def cancelled(*_args, **_kwargs):
        raise TaskCancelled("stop")

    monkeypatch.setattr(sources, "_get", cancelled)
    with pytest.raises(TaskCancelled):
        sources.fetch_polymarket(object())


def test_nothing_read_is_an_error_so_the_cache_stands(monkeypatch):
    monkeypatch.setattr(sources, "_get", _gamma(broken=set(sources.CATEGORIES)))
    with pytest.raises(ValueError):
        sources.fetch_polymarket(object())


def test_a_corrupt_chart_cannot_break_the_rest_of_a_cached_page():
    assert sources.valid_history({"points": [[1797012000, 0.2], [1797022800, 1]]})
    for bad in (None, [], [1797022800], [1797022800000, 0.3], [1797022800, "bad"]):
        assert not sources.valid_history({"points": [[1797012000, 0.2], bad]})
    assert not sources.valid_history({"points": [[10, 0.2], [10, 0.3]]})
    assert not sources.valid_history({"points": [[10, 0.2], [30, 0.5], [20, 0.8]]})


def test_outcomes_carry_their_week_move_when_the_market_has_one():
    week_old = {**_market("Google", 0.555, 0.02), "oneWeekPriceChange": 0.22}
    young = _market("Anthropic", 0.385, 0.02)
    multi = sources.normalize_polymarket_event({"id": 1, "title": "Best AI model", "markets": [week_old, young]}, "科技")
    binary = sources.normalize_polymarket_event(
        {"id": 2, "title": "Hormuz", "markets": [{"outcomes": '["Yes", "No"]', "outcomePrices": '["0.1", "0.9"]',
                                                  "oneDayPriceChange": -0.01, "oneWeekPriceChange": "0.03"}]}, "经济")

    assert [(o["name"], o["week"]) for o in multi["outcomes"]] == [("Google", 0.22), ("Anthropic", None)]
    assert [(o["name"], o["week"]) for o in binary["outcomes"]] == [("No", -0.03), ("Yes", 0.03)]


def _rung(strike, last, bid, ask, previous="0.0000"):
    return {"strike_type": "greater", "floor_strike": strike, "last_price_dollars": last, "yes_bid_dollars": bid,
            "yes_ask_dollars": ask, "previous_price_dollars": previous, "ticker": f"KXBTCD-T{strike}"}


def test_a_settled_question_gives_its_tile_to_the_next(monkeypatch):
    gamma = _gamma()
    gamma.events["5"]["markets"] = [_market("Google", 0.985), _market("OpenAI", 0.01)]
    monkeypatch.setattr(sources, "_get", gamma)
    _lead, tiles = sources.lead_and_categories(sources.fetch_polymarket(object())["events"])
    assert [tile["id"] for tile in tiles] == ["2", "3", "6", "8"]


def test_events_kept_from_before_the_page_left_money_to_the_money_page_are_passed_over():
    def event(identifier, category, title, volume):
        return {"id": identifier, "title": title, "category": category, "volume_24h": volume,
                "outcomes": [{"name": "Yes", "chance": 0.5, "change": 0}]}
    events = [event("btc", "加密", "Bitcoin above 100k?", 9e6), event("fed", "政治", "Fed Decision in December?", 8e6),
              event("a", "政治", "Israel PM", 5e6), event("b", "政治", "House 2026", 2e6),
              event("d", "经济", "Hormuz traffic", 7e4), event("e", "科技", "Best AI model", 1e5)]
    lead, tiles = sources.lead_and_categories(events)
    assert lead["id"] == "a" and [tile["id"] for tile in tiles] == ["b", "e"]
    # A category without a question of its own leaves its tile to the next busiest, up to four.
    more = [event(name, "政治", f"Race {name}", volume) for name, volume in (("x", 3e5), ("y", 4e5), ("z", 2e5))]
    _lead, tiles = sources.lead_and_categories(events + more)
    assert [tile["id"] for tile in tiles] == ["b", "e", "y", "x"]
    assert sources.lead_and_categories(events[:2]) == (None, [])


@pytest.mark.parametrize("title, belongs", [
    ("Putin out as President of Russia by...?", True), ("Will Federer return?", True), ("Which AI companies default before 2028?", True),
    ("Fed Decision in January?", False), ("Will the Fed increase interest rates by 25 bps?", False), ("US recession in 2026?", False),
    ("How low will 10-year Treasury yield go?", False), ("How many Jensen Huang affairs reported?", False),
    ("Elon Musk # tweets December 18 - December 25, 2026?", False), ("", False)])
def test_questions_of_money_and_gossip_are_not_this_pages(title, belongs):
    assert sources._belongs(title, {"tags": [{"slug": "politics"}]}) is belongs
    assert not sources._belongs(title, {"tags": [{"slug": "politics"}, {"slug": "crypto"}]})


# --- the histories ---------------------------------------------------------------------------------------

TOKEN = "123456789012345678901234567890"


def test_a_history_is_read_by_the_day_with_the_latest_price(monkeypatch):
    def history(url, context, *, max_bytes, params):
        assert url == "https://data-api.polymarket.com/v2/prices-history"
        assert params == {"token_id": TOKEN, "interval": "1m", "bucket_seconds": 86400} and max_bytes <= 256 * 1024
        return {"data": [{"timestamp": 1797028989, "price": 0.745, "resolution_seconds": 0},
                         {"timestamp": 1796860800, "price": 0, "resolution_seconds": 86400},
                         {"timestamp": 1796947200, "price": 0.71, "resolution_seconds": 86400}]}

    monkeypatch.setattr(sources, "_get", history)
    assert sources.fetch_history(TOKEN, "1m", object()) == {
        "points": [[1796860800, 0], [1796947200, 0.71], [1797028989, 0.745]]}


def test_an_outcome_days_old_is_read_every_three_hours_and_keeps_the_days_if_that_is_empty(monkeypatch):
    asked, hours = [], [{"timestamp": 1797012000 + step * 10800, "price": 0.3} for step in range(20)]

    def history(_url, _context, *, max_bytes, params):
        asked.append((params["interval"], params["bucket_seconds"]))
        days = [{"timestamp": 1796860800 + day * 86400, "price": 0.5} for day in range(3)]
        return {"data": days if params["bucket_seconds"] == 86400 else hours}

    monkeypatch.setattr(sources, "_get", history)
    assert len(sources.fetch_history(TOKEN, "max", object())["points"]) == 20
    assert asked == [("max", 86400), ("max", 10800)]
    hours.clear()
    assert len(sources.fetch_history(TOKEN, "max", object())["points"]) == 3


@pytest.mark.parametrize("bad_point", [
    None, {}, {"timestamp": None, "price": 0.4}, {"timestamp": 0, "price": 0.4}, {"timestamp": 1797022800000, "price": 0.4},
    {"timestamp": 1797022800, "price": None}, {"timestamp": 1797022800, "price": True},
    {"timestamp": 1797022800, "price": 1.01}, {"timestamp": 1797022800, "price": -0.1}, {"timestamp": 1797012000, "price": 0.6}])
def test_an_incomplete_history_cannot_replace_a_cached_one(monkeypatch, bad_point):
    payload = {"data": [{"timestamp": 1797012000, "price": 0.5}, bad_point]}
    monkeypatch.setattr(sources, "_get", lambda *_args, **_kwargs: payload)
    with pytest.raises(ValueError, match="no price history"):
        sources.fetch_history(TOKEN, "1m", object())


# --- a month's movers ------------------------------------------------------------------------------------

def _mover(question, chance, month, tags=("politics",), volume=5000, event="7", **more):
    return {"id": question, "question": question, "outcomePrices": json.dumps([str(chance), str(1 - chance)]),
            "oneMonthPriceChange": month, "volume24hr": volume, "tags": [{"slug": tag} for tag in tags],
            "clobTokenIds": json.dumps(["31", "32"]), "events": [{"id": event, "title": question}], **more}


def test_the_movers_are_the_largest_moves_either_way_one_an_event(monkeypatch):
    asked = []
    replies = {"false": [_mover("OpenAI best?", 0.74, 0.72, ("ai", "tech"), event="best"), _mover("Serbia PM?", 0.75, 0.42, event="s")],
               "true": [_mover("Google best?", 0.05, -0.81, ("ai", "tech"), event="best"), "junk", _mover("Dune nominated?", 0.29, -0.58, ("movies",), event="d")]}

    def listing(url, _context, *, max_bytes, params):
        asked.append(params)
        assert url == sources.POLYMARKET_MARKETS and params["include_tag"] == "true" and params["closed"] == "false"
        return replies[params["ascending"]]

    monkeypatch.setattr(sources, "_get", listing)
    movers = sources.fetch_movers(object())["movers"]
    assert [(mover["title"], mover["category"], mover["month"]) for mover in movers] == [
        ("Google best?", "科技", -0.81), ("Dune nominated?", "文娱", -0.58), ("Serbia PM?", "政治", 0.42)]
    assert [params["ascending"] for params in asked] == ["false", "true"] and movers[0]["token"] == "31"

    # One direction failing leaves the other; both failing keeps the list already cached.
    replies["true"] = None
    assert [mover["title"] for mover in sources.fetch_movers(object())["movers"]] == ["OpenAI best?", "Serbia PM?"]
    replies["false"] = []
    with pytest.raises(ValueError):
        sources.fetch_movers(object())


@pytest.mark.parametrize("market", [
    None, _mover("Settled?", 0.99, 0.7), _mover("Gone?", 0.01, -0.6), _mover("Quiet?", 0.5, 0.3, volume=20),
    _mover("No month?", 0.5, None), _mover("Impossible?", 0.2, 0.4), _mover("NFL MVP?", 0.8, 0.6, ("nfl", "sports")),
    _mover("Token launch?", 0.4, -0.3, ("crypto", "politics")), _mover("Fed hike?", 0.8, 0.3), _mover("No subject?", 0.5, 0.3, ("misc",)),
    {**_mover("Named in the event only?", 0.5, 0.3), "events": [{"id": "1", "title": "Fed decisions (Oct-Jan)"}]}])
def test_a_settled_quiet_or_foreign_market_is_no_mover(market):
    assert sources.normalize_mover(market) is None


# --- what the page loads ---------------------------------------------------------------------------------

def _plugin(monkeypatch, tmp_path):
    import time

    from plugins.world_odds.world_odds import WorldOdds
    from runtime.refresh_contracts import TaskContext

    monkeypatch.setenv("WORLD_ODDS_CACHE_DIR", str(tmp_path))
    return WorldOdds({"id": "world_odds"}), TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30)


def _stand_in(monkeypatch, histories):
    events = [sources.normalize_polymarket_event(_full(number, title, volume), category) for number, title, volume, category in (
        (1, "Lead", 9e6, "政治"), (2, "Tile", 1e6, "科技"))]
    for number, event in enumerate(events):
        for index, outcome in enumerate(event["outcomes"]):
            outcome["token"] = f"{number}{index}"
    monkeypatch.setattr(sources, "fetch_polymarket", lambda _ctx: {"events": events})
    monkeypatch.setattr(sources, "fetch_movers", lambda _ctx: {"movers": [
        sources.normalize_mover(_mover(f"Mover {number}?", 0.5, 0.4, event=str(number))) | {"token": f"9{number}"} for number in range(1, 9)]})

    def history(token, span, _ctx):
        histories.append((token, span))
        return {"points": [[1796860800, 0.2], [1796947200, 0.3]]}

    monkeypatch.setattr(sources, "fetch_history", history)


def test_the_lead_is_read_whole_and_the_others_by_the_month(monkeypatch, tmp_path):
    histories = []
    plugin, context = _plugin(monkeypatch, tmp_path)
    _stand_in(monkeypatch, histories)
    payload = plugin._payload({}, NOW, allow_network=True, context=context)
    # A mover whose event already leads or has a tile is not told twice.
    assert [mover["event"] for mover in payload["movers"]] == ["3", "4", "5", "6", "7"]
    assert histories == [("00", "max"), ("01", "max"), ("10", "1m"), *((f"9{number}", "1m") for number in range(3, 8))]
    assert payload["provenance"].value == "live" and set(payload["histories"]) == {token for token, _span in histories}
    assert plugin._payload({}, NOW, allow_network=False, context=context)["histories"] == payload["histories"]


def test_failed_extras_leave_the_page_live(monkeypatch, tmp_path):
    plugin, context = _plugin(monkeypatch, tmp_path)
    _stand_in(monkeypatch, [])

    def down(*_args):
        raise RuntimeError("down")

    monkeypatch.setattr(sources, "fetch_movers", down)
    monkeypatch.setattr(sources, "fetch_history", down)
    payload = plugin._payload({}, NOW, allow_network=True, context=context)
    assert payload["lead"]["title"] == "Lead" and payload["movers"] == [] and payload["histories"] == {}
    assert payload["provenance"].value == "live"
    assert render_page((800, 480), payload, {}, NOW, {}).size == (800, 480)


def test_the_events_keep_the_name_of_their_cache_file():
    """The page's subjects changed; the file their events are kept in must still be found after the update."""
    from plugins.world_odds import world_odds

    assert world_odds.EVENTS_IDENTITY == {"tags": ["politics", "geopolitics", "economy", "tech", "crypto"]}


def test_a_missing_quote_in_the_kept_events_hides_only_that_outcome(monkeypatch, tmp_path):
    plugin, context = _plugin(monkeypatch, tmp_path)
    _stand_in(monkeypatch, [])
    plugin._payload({}, NOW, allow_network=True, context=context)
    path = next(tmp_path.rglob("polymarket-*.json"))
    value = json.loads(path.read_text(encoding="utf-8"))
    value["data"]["events"][0]["outcomes"][0]["chance"] = None
    path.write_text(json.dumps(value), encoding="utf-8")
    payload = plugin._payload({}, NOW, allow_network=False, context=context)
    assert [outcome["name"] for outcome in payload["lead"]["outcomes"]] == ["Other side"]


def test_pictures_are_fetched_on_a_refresh_only_and_a_huge_one_as_the_sites_copy(monkeypatch, tmp_path):
    from io import BytesIO
    from types import SimpleNamespace

    from PIL import Image

    from plugins.world_odds import world_odds

    plugin, context = _plugin(monkeypatch, tmp_path)
    host = "https://polymarket-upload.s3.us-east-2.amazonaws.com/"
    asked, stored = [], BytesIO()
    Image.new("RGB", (600, 300), (10, 120, 200)).save(stored, "PNG")

    def request(_method, url, **_options):
        asked.append(url)
        if url == host + "huge.jpg":
            raise ValueError("response too large")
        return SimpleNamespace(data=stored.getvalue())

    monkeypatch.setattr(world_odds, "get_http_client", lambda: SimpleNamespace(request_bytes=request))

    def event(image, *outcomes):
        return {"image": image, "outcomes": [{"image": host + name if name else None} for name in outcomes]}

    payload = {"lead": event(host + "lead.png", "a.png", "b.png", "c.png", "d.png", "fifth.png"),
               "tiles": [event(host + "huge.jpg", "e.png", "f.png", "third.png")],
               "movers": [{"image": host + "mover.png"}, {"image": "https://elsewhere.example/x.png"}, {"image": None}]}
    copy = sources.small_copy_url(host + "huge.jpg")
    images = plugin._images(payload, allow_network=True, context=context)
    shown = {host + name for name in ("lead.png", "huge.jpg", "mover.png", "a.png", "b.png", "c.png", "d.png", "e.png", "f.png")}
    assert set(images) == shown and set(asked) == shown | {copy} and max(images[host + "lead.png"].size) == 512
    asked.clear()
    assert set(plugin._images(payload, allow_network=False, context=context)) == shown and asked == []
    # Once the copy is kept, the huge original is not asked for again.
    assert set(plugin._images(payload, allow_network=True, context=context)) == shown and asked == []


def test_only_the_sites_own_resizer_serves_a_copy():
    copy = sources.small_copy_url("https://polymarket-upload.s3.us-east-2.amazonaws.com/a b.png?x=1&w=9")
    assert copy.endswith("a%20b.png%3Fx%3D1%26w%3D9&w=600&q=75") and sources.safe_copy_url(copy) == copy
    assert sources.safe_copy_url("https://polymarket.com.evil.example/_next/image?url=x") is None and sources.safe_copy_url(None) is None
