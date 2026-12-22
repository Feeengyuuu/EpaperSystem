from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.render_provenance import read_source_provenance  # noqa: E402
from plugins.daily_trading_card import daily_trading_card as feed  # noqa: E402
from plugins.daily_trading_card import artists  # noqa: E402
from plugins.daily_trading_card.render import _prices, render  # noqa: E402

TODAY = date(2026, 12, 21)


def sample(number="199"):
    return {"category": "Pokemon", "id": f"sv03.5-{number}", "name": "Charizard ex", "dexId": [6],
            "day": TODAY.isoformat(), "set": {"id": "sv03.5"}, "localId": number,
            "image": f"{feed.ASSETS}/{number}", "types": ["Fire"], "hp": 330, "stage": "Stage2",
            "rarity": "Special illustration rare", "attacks": [{"name": "Brave Wing", "damage": "60+"}],
            "pricing": {"tcgplayer": {"unit": "USD", "holofoil": {"marketPrice": 299.39}},
                        "cardmarket": {"unit": "EUR", "avg7": 300.52, "avg30": 310.89}}}


def fx():
    return {"base": "EUR", "quote": "USD", "date": TODAY.isoformat(), "rate": 1.0707}


@pytest.mark.parametrize("deck,period", [("featured", 34), ("classic", 151)])
def test_card_sequence_repeatable_and_skips_trainers(deck, period):
    days = [TODAY + timedelta(days=i) for i in range(period + 1)]
    order = [feed.card_number(d, deck) for d in days]
    assert len(set(order)) == period and order[0] == order[-1]
    assert not ({194, 195, 196, 197, 203, 204} & set(order))


@pytest.mark.parametrize("field,bad", [("image", "https://example.org/199"),
                                       ("image", feed.ASSETS + "/181"), ("set", {"id": "sv04"}),
                                       ("dexId", [399]), ("attacks", [None])])
def test_no_substitution_of_an_unrelated_face(field, bad):
    assert feed._valid(sample())
    assert not feed._valid({**sample(), field: bad})


def test_cardmarket_same_rate_rounded_usd_and_native_tcgplayer():
    data = sample()
    metrics, label = _prices({**data, "fx": fx()})
    assert [value for _, value in metrics] == ["$299.39", "$321.77", "$332.87"]
    assert "1.0707" in label and str(TODAY) in label
    missing, label = _prices(data)
    assert [value for _, value in missing] == ["$299.39", "—", "—"]
    assert "汇率暂缺" in label
    data["pricing"]["cardmarket"]["avg7"] = 2.5
    assert _prices({**data, "fx": dict(fx(), rate=1.002)})[0][1][1] == "$2.51"


@pytest.mark.parametrize("bad", [{"base": "USD"}, {"quote": "JPY"}, {"rate": True}, {"rate": float("nan")},
                                 {"rate": -0.1}, {"date": "2026-12-22"}, {"date": "2026-12-13"}, {"date": None}])
def test_wrong_pair_stale_future_and_invalid_rates_ignored(bad):
    assert feed._valid_rate(fx(), TODAY)
    assert not feed._valid_rate(dict(fx(), **bad), TODAY)


def test_day_night_full_card_without_pricing_or_pokedex():
    row = sample()
    del row["pricing"]
    with Image.new("RGB", (300, 420), "lime") as face:
        day = render(row, face, None)
        night = render(row, face, None, night=True)
    assert day.size == night.size == (800, 480)
    assert day.getpixel((150, 250)) == (0, 255, 0)
    assert day.getpixel((0, 450)) != night.getpixel((0, 450))


@pytest.mark.parametrize("night", [False, True])
def test_dark_footer_keeps_transparent_marks_and_legible_lettering(night):
    row = {**sample(), "species": {"cn": "喷火龙"}}
    with Image.new("RGB", (300, 420), "gray") as face, render(row, face, None, night) as page:
        bar = page.getpixel((500, 456))
        assert all(page.getpixel(pt) == bar for pt in ((331, 451), (423, 458), (475, 448)))
        assert any(min(page.getpixel((x, y))) > 200 for x in range(368, 417) for y in range(453, 465))
        assert any(page.getpixel((x, y))[0] > 190 for x in range(431, 479) for y in range(450, 467))


def test_second_series_uses_its_own_card_face_set_and_symbol():
    row = dict(sample("215"), name="Umbreon VMAX", dexId=[197], id="swsh7-215",
               image=feed.ROOTS["swsh7"] + "/215", set={"id": "swsh7"})
    assert feed._valid(row, "swsh7") and not feed._valid(row)
    assert feed._sizes("215", "swsh7")[0] == row["image"] + "/high.webp"
    assert len({feed.card_number(TODAY + timedelta(days=i), "skies") for i in range(16)}) == 16
    with Image.new("RGB", (300, 420), "gray") as face, render(sample(), face, None) as first, render(row, face, None) as second:
        for region in ((407, 3, 525, 40), (526, 2, 602, 40), (665, 183, 691, 207)):
            assert first.crop(region).tobytes() != second.crop(region).tobytes()


@pytest.mark.parametrize("night", [False, True])
def test_ecb_emblem_only_appears_beside_a_dated_reference_rate(night):
    def gold_pixels(page):
        return sum(1 for x in range(487, 644) for y in range(446, 469)
                   if (p := page.getpixel((x, y)))[0] > 135 and p[1] > 125 and p[2] < 115)

    with Image.new("RGB", (300, 420), "gray") as face:
        with render({**sample(), "fx": fx()}, face, None, night) as page:
            assert gold_pixels(page) > 3
        with render(sample(), face, None, night) as page:
            assert gold_pixels(page) == 0


def test_illustrator_identity_requires_exact_signature_and_one_explicit_profile():
    text = """<h1 id="firstHeading">sample name</h1>
    <div class="mw-parser-output">Illustrator for the Pokémon Trading Card Game
    <a class="external" href="https://x.com/example">sample name's Twitter</a>
    <a class="external" href="https://x.com/test/status/1">sample name's Twitter</a>
    <a class="external" href="https://fake.example/test">sample name's Twitter</a></div>"""
    assert artists.parse_profile(text, "Sample Name") == "example"
    assert not artists.parse_profile(text, "Sample")
    assert not artists.parse_profile(text.replace("Pokémon Trading Card Game", "music"), "sample name")
    duplicate = '<a class="external" href="https://twitter.com/another">sample name on Twitter</a>'
    assert not artists.parse_profile(text.replace("</div>", duplicate + "</div>"), "sample name")


def test_portrait_uses_local_cache_without_network_on_theme_change(monkeypatch, tmp_path):
    from runtime.long_task_executor import task_context_or_default
    ctx = task_context_or_default(timeout_seconds=15)
    now = datetime.now(ZoneInfo("America/Los_Angeles"))
    calls = []

    def get(method, url, **kwargs):
        calls.append(url)
        out = BytesIO()
        Image.new("RGB", (128, 128), "red").save(out, "PNG")
        return SimpleNamespace(data=out.getvalue())

    monkeypatch.setattr(artists, "get_http_client", lambda: SimpleNamespace(request_bytes=get))
    for cached in (False, True):
        with artists.portrait("miki kudo", tmp_path, now, ctx, cached) as icon:
            assert icon.size == (96, 96)
    assert not artists.portrait("Other Artist", tmp_path, now, ctx, True)
    assert not artists.portrait("../../Other", tmp_path, now, ctx, False)
    assert calls == ["https://unavatar.io/x/mikikudo_p?fallback=false"]


def test_night_edition_has_no_opaque_symbol_tile_or_white_pricing_strip():
    card = dict(sample("215"), name="Umbreon VMAX", dexId=[197], id="swsh7-215", set={"id":"swsh7"},
                illustrator="KEIICHIRO ITO", fx=fx())
    with Image.new("RGB", (300, 420), "gray") as face, Image.new("RGBA", (50, 50), "lime") as avatar:
        with render(card, face, None, True, avatar=avatar) as page:
            assert page.getpixel((666, 187)) == page.getpixel((650, 187))
            assert page.getpixel((331, 393)) == page.getpixel((331, 420))
            assert any(page.getpixel((x, 357)) == (0,255,0) for x in range(600,700))


def test_live_data_and_matching_face_cached_without_redraw_requests(tmp_path, monkeypatch):
    today = feed.datetime.now(ZoneInfo("America/Los_Angeles")).date()
    number = f"{feed.card_number(today, 'featured'):03}"
    calls = []

    def get(url, ctx):
        calls.append(url)
        if "frankfurter" in url:
            return dict(fx(), date=today.isoformat())
        if "pokemon-species" in url:
            return {"id": 6, "names": [{"language": {"name": "zh-hans"}, "name": "喷火龙"}]}
        return sample(number)

    def get_image(method, url, **kwargs):
        calls.append(url)
        if "high.webp" in url or "sprites" in url:
            raise OSError("not available")
        out = BytesIO()
        Image.new("RGB", (200, 280), "lime").save(out, "PNG")
        return SimpleNamespace(data=out.getvalue())

    monkeypatch.setenv("DAILY_TRADING_CARD_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(feed, "_get", get)
    monkeypatch.setattr(feed, "get_http_client", lambda: SimpleNamespace(request_bytes=get_image))
    plugin = feed.DailyTradingCard({"id": "daily_trading_card"})
    monkeypatch.setattr(plugin, "get_dimensions", lambda _: (800, 480))
    settings = {"_inkypi_theme": {"mode": "day"}}
    with plugin.generate_image(settings, None) as live:
        assert read_source_provenance(live) == "live"
        assert live.getpixel((120, 240)) == (0, 255, 0)
    assert f"{feed.ASSETS}/{number}/high.png" in calls
    assert any("frankfurter" in u for u in calls)
    calls.clear()
    with plugin.generate_image(dict(settings, _cached_render_only=True), None) as cached:
        assert read_source_provenance(cached) == "fresh_cache"
        assert cached.getpixel((120, 240)) == (0, 255, 0)
    assert not calls

@pytest.mark.parametrize("night", [False, True])
def test_card_rules_in_chinese_keep_original_face_costs_damage_and_weakness(monkeypatch, night):
    from plugins.daily_trading_card import render as page

    row = {**sample(), "retreat": 2, "weaknesses": [{"type": "Water", "value": "×2"}],
           "attacks": [{"name": "Brave Wing", "effect": "If this Pokémon has any damage counters on it...",
                        "cost": ["Fire"], "damage": "60+"},
                       {"name": "Explosive Vortex", "effect": "Discard 3 Energy from this Pokémon.",
                        "cost": ["Fire"] * 4, "damage": 330}]}
    marks, texts = [], []
    text, energy = page.PageCanvas.text, page._energy

    def record(canvas, xy, value, *args, **kwargs):
        texts.append(str(value))
        return text(canvas, xy, value, *args, **kwargs)

    def symbol(canvas, x, y, kind):
        marks.append(kind)
        return energy(canvas, x, y, kind)

    monkeypatch.setattr(page.PageCanvas, "text", record)
    monkeypatch.setattr(page, "_energy", symbol)
    with Image.new("RGB", (300, 420), "lime") as face, render(row, face, None, night) as img:
        assert img.getpixel((150, 250)) == (0, 255, 0)
    assert {"无畏之翼", "爆焰旋涡", "60+", "330"} <= set(texts)
    assert marks.count("Fire") == 6 and marks.count("Water") == 1
    assert "伤害指示物" in "".join(texts) and "100点伤害" in "".join(texts) and "3个能量" in "".join(texts)
    assert "Brave Wing" not in texts and "Discard" not in "".join(texts)
    assert row["attacks"][0]["name"] == "Brave Wing"


def test_printed_card_lookup_is_complete_and_keeps_unknown_moves_intact():
    from plugins.daily_trading_card.rules_zh import _REPRINTS, _RULES, localized_move

    expected = {f"sv03.5-{n:03}" for n in (*range(1, 152), *feed.FEATURED)} | {f"swsh7-{n}" for n in feed.SKIES}
    assert set(_RULES) | set(_REPRINTS) == expected
    assert set(_REPRINTS.values()) <= set(_RULES)
    for printing in expected:
        for move, (cn, note) in _RULES[_REPRINTS.get(printing, printing)].items():
            assert cn and any("一" <= char <= "鿿" for char in cn)
            assert localized_move(printing, {"name": move}) == (cn, note)
    unknown = {"name": "Brave Wing", "effect": "A different printing."}
    assert localized_move("other-199", unknown) == ("Brave Wing", unknown["effect"])
    assert localized_move("sv03.5-199", {"name": "New", "effect": "Other"}) == ("New", "Other")


class CardDesk:
    """The plugin over fake providers, at a clock the test sets."""

    def __init__(self, tmp_path, monkeypatch, start):
        self.now, self.calls, self.online = start, [], True
        monkeypatch.setenv("DAILY_TRADING_CARD_CACHE_DIR", str(tmp_path))
        monkeypatch.setattr(feed, "datetime", SimpleNamespace(now=lambda _tz: self.now))
        monkeypatch.setattr(feed, "_get", self.get)
        client = SimpleNamespace(request_bytes=self.picture)
        monkeypatch.setattr(feed, "get_http_client", lambda: client)
        monkeypatch.setattr(artists, "get_http_client", lambda: client)
        self.shown = []
        from plugins.daily_trading_card import render as page

        def draw(card, *args, **kwargs):
            self.shown.append(card["localId"])
            return render(card, *args, **kwargs)

        monkeypatch.setattr(page, "render", draw)
        self.plugin = feed.DailyTradingCard({"id": "daily_trading_card"})
        monkeypatch.setattr(self.plugin, "get_dimensions", lambda _: (800, 480))

    def get(self, url, ctx):
        self.calls.append(url)
        if not self.online:
            raise OSError("offline")
        if "frankfurter" in url:
            return dict(fx(), date=self.now.date().isoformat())
        if "pokemon-species" in url:
            return {"id": 6}
        return {**sample(url.rsplit("-", 1)[1]), "illustrator": "Miki Kudo"}

    def picture(self, method, url, **kwargs):
        self.calls.append(url)
        if not self.online:
            raise OSError("offline")
        out = BytesIO()
        Image.new("RGB", (200, 280), "lime").save(out, "PNG")
        return SimpleNamespace(data=out.getvalue())

    def draw(self, **settings):
        self.calls.clear()
        with self.plugin.generate_image({"_inkypi_theme": {"mode": "day"}, **settings}, None) as image:
            return self.shown[-1], read_source_provenance(image)


def test_the_card_changes_at_midnight_without_waiting_for_the_next_refresh(tmp_path, monkeypatch):
    zone = ZoneInfo("America/Los_Angeles")
    desk = CardDesk(tmp_path, monkeypatch, datetime(2026, 12, 21, 14, 17, tzinfo=zone))
    number = [f"{feed.card_number(date(2026, 12, day), 'featured'):03}" for day in (21, 22, 23)]

    assert desk.draw() == (number[0], "live")
    assert any(f"-{number[1]}" in url for url in desk.calls)
    # The refresh of the same day finds both cards and asks for neither again.
    assert desk.draw() == (number[0], "fresh_cache") and not desk.calls

    desk.now = datetime(2026, 12, 22, 1, 12, tzinfo=zone)
    assert desk.draw(_theme_render_only=True) == (number[1], "fresh_cache")
    assert not desk.calls
    # Offline at the next refresh: the right card, but the refresh is still one to try again.
    desk.now = datetime(2026, 12, 22, 14, 17, tzinfo=zone)
    desk.online = False
    assert desk.draw() == (number[1], "stale_cache")
    # Still offline a day later: the page does not turn back to the card before it.
    desk.now = datetime(2026, 12, 23, 1, 12, tzinfo=zone)
    assert desk.draw(_theme_render_only=True) == (number[1], "stale_cache")
    desk.now = datetime(2026, 12, 22, 14, 17, tzinfo=zone)
    desk.online = True
    assert desk.draw() == (number[1], "live")
    desk.now = datetime(2026, 12, 23, 0, 30, tzinfo=zone)
    assert desk.draw(_cached_render_only=True) == (number[2], "fresh_cache")


def test_a_failed_card_for_tomorrow_leaves_todays_page_as_it_is(tmp_path, monkeypatch):
    from runtime.refresh_contracts import TaskCancelled

    zone = ZoneInfo("America/Los_Angeles")
    desk = CardDesk(tmp_path, monkeypatch, datetime(2026, 12, 21, 14, 17, tzinfo=zone))
    today, tomorrow = (f"{feed.card_number(date(2026, 12, day), 'featured'):03}" for day in (21, 22))
    get, failure = desk.get, [OSError("down")]

    def failing(url, ctx):
        if url.endswith(f"-{tomorrow}"):
            raise failure[0]
        return get(url, ctx)

    monkeypatch.setattr(feed, "_get", failing)
    assert desk.draw() == (today, "live")
    failure[0] = TaskCancelled("stopped")
    with pytest.raises(TaskCancelled):
        desk.draw()
