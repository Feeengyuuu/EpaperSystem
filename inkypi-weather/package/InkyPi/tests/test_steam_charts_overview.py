"""The native live overview: Steam-wide totals, store facts, peaks and the two boards."""

import base64
import json
import sys
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.steam_charts import overview_page, overview_skyline, overview_titles, store_data  # noqa: E402
from plugins.steam_charts.steam_charts import SteamCharts  # noqa: E402

HOUR = 3_600_000


def _plugin():
    return SteamCharts({"id": "steam_charts"})


def test_chart_stats_add_day_and_all_time_peaks_month_average_and_a_trend(monkeypatch):
    plugin = _plugin()
    start = 1_700_000_000_000
    data = [[start + hour * HOUR, 1000 + (hour % 24) * 10] for hour in range(24 * 40)]
    data[100][1] = 99_999  # an old all-time peak
    monkeypatch.setattr("plugins.steam_charts.steam_charts.get_http_client",
                        lambda: type("C", (), {"request_json": lambda self, *a, **k: type("R", (), {"data": data})()})())
    monkeypatch.setattr("plugins.steam_charts.steam_charts.steamcharts_rate_limiter.wait", lambda: None)

    line = plugin._fetch_chart_stats(730, sparkline_hours=48)
    daily = plugin._fetch_chart_stats(730, sparkline_hours=30 * 24, sparkline_style="bars")

    assert line["peak_24h"] == 1230 and line["peak_all"] == 99_999
    assert line["peak_all_ts"] == data[100][0]
    assert 1000 < line["avg_30d"] < 1230
    # The week before the last 24 hours, here every hour of the daily cycle seven times over.
    assert line["avg_week"] == daily["avg_week"] == 1115
    assert 2 <= len(line["spark"]) <= 40
    # The 30-day window becomes one value per day: that day's peak.
    assert len(daily["spark"]) in (30, 31) and set(daily["spark"]) == {1230}


def test_a_game_without_a_week_of_counts_before_its_last_day_has_no_week_average(monkeypatch):
    plugin = _plugin()
    start = 1_700_000_000_000
    monkeypatch.setattr("plugins.steam_charts.steam_charts.steamcharts_rate_limiter.wait", lambda: None)

    def week_average(data):
        monkeypatch.setattr("plugins.steam_charts.steam_charts.get_http_client", lambda: type(
            "C", (), {"request_json": lambda self, *a, **k: type("R", (), {"data": data})()})())
        return plugin._fetch_chart_stats(1, sparkline_hours=48)["avg_week"]

    # Three days out: the days before the last one are too few to stand for a week.
    assert week_average([[start + hour * HOUR, 500] for hour in range(24 * 3)]) is None
    # A gap in the record is written as 0 players; it is left out rather than averaged in.
    week = [[start + hour * HOUR, 0 if hour % 10 == 0 else 400] for hour in range(24 * 9)]
    assert week_average(week) == 400
    # The surge of the last 24 hours is what is measured, so it is not part of the base.
    surge = [[start + hour * HOUR, 300 if hour < 24 * 8 else 9000] for hour in range(24 * 9)]
    assert week_average(surge) == 300


def test_store_facts_pick_genres_developer_price_release_and_reviews():
    facts = SteamCharts._store_facts({
        "genres": [{"description": "动作"}, {"description": "冒险"}, {"description": "独立"}],
        "developers": ["Valve", "Hidden Path"],
        "price_overview": {"final_formatted": "$15.99", "discount_percent": 20},
        "release_date": {"date": "2026 年 10 月 16 日"},
        "recommendations": {"total": 12_345},
        "metacritic": {"score": 94, "url": "https://www.metacritic.com/game/pc/x"},
        "achievements": {"total": 42, "highlighted": []},
    })

    assert facts == {"genres": ["动作", "冒险"], "developer": "Valve", "price": "$15.99", "discount": 20,
                     "release": "2026 年 10 月 16 日", "recommendations": 12_345, "metacritic": 94,
                     "achievements": 42}
    assert SteamCharts._store_facts({"is_free": True})["price"] == "免费"
    assert SteamCharts._store_facts(None)["genres"] == []
    # A missing or odd score or count is none at all, never a zero on the page.
    odd = SteamCharts._store_facts({"metacritic": {"score": "94"}, "achievements": {"total": True}})
    assert (odd["metacritic"], odd["achievements"]) == (0, 0)


def test_steam_totals_read_the_logged_in_series(monkeypatch):
    # A count now, one 24 hours back (with another in its hour) and one between.
    now = 1_798_218_000_000
    payload = [{"label": "Steam users logged in", "data": [
        [now - 24 * HOUR, 30_000_000], [now - 24 * HOUR + 600_000, 32_000_000], [now - 9 * HOUR, 41_000_000],
        [now, 35_700_000]]}]
    monkeypatch.setattr("plugins.steam_charts.steam_charts.get_http_client",
                        lambda: type("C", (), {"request_json": lambda self, *a, **k: type("R", (), {"data": payload})()})())

    totals = _plugin()._steam_totals()

    assert (totals["online"], totals["online_peak"]) == (35_700_000, 41_000_000)
    assert totals["day_ago"] == 30_000_000 and "ingame" not in totals
    # The hours the skyline builds on: start, average, highest and lowest.
    assert [hour[1:] for hour in totals["hours"]] == [[31_000_000, 32_000_000, 30_000_000], [41_000_000] * 3,
                                                      [35_700_000] * 3]
    assert SteamCharts._day_ago([[now, 5]]) is None


def test_counts_read_in_wan_and_yi():
    assert overview_page.wan(35_724_548) == "3572万"
    assert overview_page.wan(1_818_000) == "181.8万"
    assert overview_page.wan(250_000_000) == "2.50亿"
    assert overview_page.wan(876) == "876" and overview_page.wan(None) == "--"


def test_a_movers_gain_is_its_players_now_over_the_week_before():
    change = overview_page.LiveOverviewMixin._overview_change
    # 3,914 players against an average of 332: the two counts the row prints.
    assert round(change({"current_players": 3914, "avg_week": 332, "change_24h_fmt": "+647.1%"})) == 1079
    assert round(change({"current_players": 313, "avg_week": 626, "change_24h_fmt": "+513.2%"})) == -50
    # Without that average (a new release) it is SteamCharts' own figure.
    assert change({"current_players": 3914, "avg_week": None, "change_24h_fmt": "+1,424.3%", "change_24h": -11.8}) == 1424.3
    assert change({"current_players": 3914, "avg_week": 0, "change_24h_fmt": "+12.5%"}) == 12.5
    assert change({"change_24h_fmt": "--", "change_24h": 5.0}) == 5.0


def test_the_movers_board_ranks_by_the_gain_it_shows(monkeypatch):
    plugin = _plugin()
    games = {"steamcharts_top_games": [], "steamcharts_trending": [
        {"rank": 1, "app_id": 1, "name": "Faded", "current_players": 313, "avg_week": 151, "change_24h_fmt": "+647%"},
        {"rank": 2, "app_id": 2, "name": "New", "current_players": 900, "avg_week": None, "change_24h_fmt": "+610%"},
        {"rank": 3, "app_id": 3, "name": "Surging", "current_players": 25_055, "avg_week": 2118,
         "change_24h_fmt": "+513%"}]}
    monkeypatch.setattr(plugin, "_fetch_games", lambda source, count: [dict(game) for game in games[source]])
    monkeypatch.setattr(plugin, "_apply_store_metadata", lambda games, **_options: None)
    monkeypatch.setattr(plugin, "_mark_rank_moves", lambda groups: None)

    movers = plugin._fetch_combined_chart_groups(5, show_images=False)[0]["games"]

    # +1,083%, then SteamCharts' +610% for the game with no week behind it, then +107%.
    assert [(game["name"], game["rank"]) for game in movers] == [("Surging", 1), ("New", 2), ("Faded", 3)]


def _captured(monkeypatch):
    """What the page writes, as (text, xy), while it draws as before."""
    drawn = []
    original = ImageDraw.ImageDraw.text
    monkeypatch.setattr(ImageDraw.ImageDraw, "text",
                        lambda self, xy, text, *args, **kwargs: drawn.append((str(text), xy)) or original(
                            self, xy, text, *args, **kwargs))
    return drawn


def _uri(picture):
    buffer = BytesIO()
    picture.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def test_a_mover_leads_with_its_gain_over_a_line_dashed_at_the_weeks_average(monkeypatch):
    plugin = _plugin()
    drawn = _captured(monkeypatch)
    lines = []
    spark = plugin._overview_spark
    monkeypatch.setattr(plugin, "_overview_spark",
                        lambda draw, box, values, colour, colors, **options: lines.append((colour, options)) or spark(
                            draw, box, values, colour, colors, **options))
    games = [{"rank": 1, "name": "人中之龙 极", "current_players": 3914, "avg_week": 332, "change_24h_fmt": "+647.1%",
              "spark": [300, 900, 3914]},
             {"rank": 2, "name": "Faded", "current_players": 313, "avg_week": 626, "spark": [5, 9, 3]},
             {"rank": 3, "name": "New", "current_players": 900, "change_24h_fmt": "+610.5%", "spark": [1, 2, 9]}]

    plugin._render_live_overview((800, 480), [{"table_variant": "trending", "games": games}], {}, {"mode": "day"}, "")

    texts = [text for text, _xy in drawn]
    assert {"+1,079%", "-50%", "313 人", "+610%", "900 人", "较前 7 天均值"} <= set(texts)
    accents = overview_page.ACCENTS["day"]
    assert [(colour, options.get("base")) for colour, options in lines] == [
        (accents["up"], 332), (accents["down"], 626), (accents["up"], None)]
    # With no week average on the board, its note says what SteamCharts' own figure spans instead.
    drawn.clear()
    plugin._render_live_overview((800, 480), [{"table_variant": "trending", "games": games[2:]}], {}, {"mode": "day"}, "")
    assert "24 小时涨幅" in [text for text, _xy in drawn]


def test_every_overview_icon_is_a_generated_badge_with_its_provenance():
    names = ("users", "ingame", "trending", "live", "peak", "release", "price", "reviews")
    record = json.loads((overview_page.ICON_DIR / "icons.source.json").read_text(encoding="utf-8"))

    assert set(record["icons"]) == set(names)
    for name in names:
        icon = overview_page._icon(name, 18)
        assert icon is not None and icon.size == (18, 18) and icon.mode == "RGBA"
        # A round badge: clear corners, an opaque middle.
        assert icon.getpixel((0, 0))[3] == 0 and icon.getpixel((9, 9))[3] == 255
    assert overview_page._icon("no-such-icon", 18) is None


def test_the_header_holds_a_skyline_of_the_last_48_hours(monkeypatch):
    plugin = _plugin()
    drawn = _captured(monkeypatch)
    skylines = []
    draw_skyline = overview_page.draw_skyline
    monkeypatch.setattr(overview_page, "draw_skyline", lambda draw, box, *args: skylines.append(box) or draw_skyline(draw, box, *args))
    now = datetime(2026, 12, 25, 9, 30, tzinfo=timezone.utc)
    start = int(now.timestamp()) // 3600 * 3600 - 47 * 3600
    counts = [30_000_000] * 48
    counts[10], counts[30] = 40_000_000, 20_000_000
    hours = [[start + index * 3600, count, count + 100_000, count - 100_000] for index, count in enumerate(counts)]

    image = plugin._render_live_overview((800, 480), [], {"online": 30_500_000, "day_ago": 30_000_000, "hours": hours,
                                                          "online_peak": 40_100_000}, {"mode": "day"}, "", now=now)

    assert {"3050万", "Steam 在线 ‧ 较昨日 +1.7%", "近 48 小时在线", "最高 4010万"} <= {text for text, _xy in drawn}
    (left, top, right, bottom), = skylines
    accents, tones = overview_page.ACCENTS["day"], overview_skyline.TONES["day"]

    def building(index):
        x = round(left + index * (right - left) / 48)
        column = [y for y in range(top, bottom) if image.getpixel((x, y)) != (255, 255, 255)]
        return image.getpixel((x, bottom - 2)), min(column)

    # The busiest hour is gold and the tallest, the hour now green; night is dark and day light
    # (23 December 22:00 and 24 December 12:00).
    assert building(10) == (accents["gold"], top) and building(47)[0] == accents["up"]
    assert building(12)[0] == tones["night"] and building(26)[0] == tones["day"]
    assert building(30)[1] > building(29)[1] > building(10)[1]
    # Without the hours the page still draws, and says nothing of them.
    drawn.clear()
    plugin._render_live_overview((800, 480), [], {}, {"mode": "night"}, "", now=now)
    assert not any("48 小时" in text for text, _xy in drawn)


def test_the_most_played_stand_as_bars_on_one_scale(monkeypatch):
    plugin = _plugin()
    drawn = _captured(monkeypatch)
    top = {"table_variant": "top_games", "games": [
        {"rank": 1, "name": "Counter-Strike 2", "current_players": 1_000_000, "peak_24h": 1_250_000,
         "peak_all": 1_818_000, "store": {"studio": "Valve", "review_percent": 85, "review_label": "特别好评"}},
        {"rank": 2, "name": "ROB RUN", "current_players": 500_000, "peak_24h": 500_000,
         "store": {"studio": "Kefir", "review_percent": 49, "release": "2026 年 11 月 4 日"}},
        {"rank": 3, "name": "Deadlock", "current_players": 100_000, "store": {"studio": "Valve", "release": "即将宣布"}}]}

    image = plugin._render_live_overview((800, 480), [top], {}, {"mode": "day"}, "刷新时间 12/25 10:51")

    texts = {text for text, _xy in drawn}
    assert {"1,000,000", "500,000", "100,000", "现在", "24h 峰值"} <= texts
    # The small board says no more than that of a game.
    assert not {"85%", "Valve", "49%", "Kefir"} & texts
    left, right = overview_page.SIDE_LEFT + overview_page.PLAYED_COVER_W + overview_page.TEXT_GAP, overview_page.SIDE_RIGHT
    blue = overview_page.ACCENTS["day"]["blue"]

    def ends(row):
        y = overview_page.ROWS_TOP + row * overview_page.PLAYED_ROW_H + 32
        solid = [x for x in range(left, right + 1) if image.getpixel((x, y)) == blue]
        shown = [x for x in range(left, right + 1) if image.getpixel((x, y)) != (255, 255, 255)]
        return max(solid) - left, max(shown) - left

    width = right - left
    assert abs(ends(0)[0] - width * 0.8) <= 1 and ends(0)[1] == width
    assert ends(1)[0] == ends(1)[1] and abs(ends(1)[0] - width * 0.4) <= 1


def test_the_movers_fill_the_left_and_the_most_played_stand_over_the_best_sellers_on_the_right(monkeypatch):
    plugin = _plugin()
    drawn = _captured(monkeypatch)

    def art(red):
        return _uri(Image.new("RGB", (460, 215), (red, 20, 90)))

    played = [{"rank": rank, "name": f"Played {rank}", "current_players": 100, "image": art(rank * 10)} for rank in range(1, 8)]
    movers = [{"rank": rank, "name": f"Mover {rank}", "current_players": 100, "image": art(100 + rank * 10)}
              for rank in range(1, 6)]
    sellers = [{"rank": rank, "name": f"Seller {rank}", "image": art(180 + rank * 10)} for rank in range(1, 7)]
    page = plugin._render_live_overview((800, 480), [
        {"table_variant": "trending", "games": movers},
        {"table_variant": "top_games", "games": played, "sellers": sellers}], {}, {"mode": "day"}, "")

    def middle(left, row, height):
        return page.getpixel((left + 60, overview_page.ROWS_TOP + row * height + 29))[0]

    # The art stands at the left end of its row on both boards, the movers' last row ending the page.
    assert [middle(0, row, overview_page.MOVER_ROW_H) for row in range(5)] == [100 + rank * 10 for rank in range(1, 6)]
    assert page.getpixel((60, 479))[0] == 150
    assert [middle(overview_page.SIDE_LEFT, row, overview_page.PLAYED_ROW_H) for row in range(7)] == [
        rank * 10 for rank in range(1, 8)]
    assert [page.getpixel((x, y))[0] for y in (405, 478) for x in (530, 640, 799)] == [190, 200, 210, 220, 230, 240]
    assert "在线人数 TOP 7" in {text for text, _xy in drawn} and "本周热销 TOP 6" in {text for text, _xy in drawn}
    # A seller without its art is left out, and with none the title is too.
    drawn.clear()
    plugin._render_live_overview((800, 480), [{"table_variant": "top_games", "games": [], "sellers": [{"rank": 1, "image": ""}]}],
                                 {}, {"mode": "day"}, "")
    assert not any("本周热销" in text for text, _xy in drawn)


def test_steams_own_chart_decides_the_most_played_and_steamcharts_adds_only_a_missing_peak(monkeypatch):
    plugin = _plugin()
    played = [{"appid": "730", "players": 1_100_000, "peak": 1_280_000}, {"appid": "570", "players": 500_000, "peak": 0},
              {"appid": "4262460", "players": 317_000, "peak": 0}]
    monkeypatch.setattr(plugin, "_most_played", lambda: played)
    monkeypatch.setattr(plugin, "_fetch_games", lambda source, count: [] if "trending" in source else 1 / 0)
    asked = []
    monkeypatch.setattr(plugin, "_fetch_chart_data_batch", lambda ids, **options: asked.append(ids) or {
        570: {"current_players": 5, "peak_24h": 600_000}, 4262460: {}})
    monkeypatch.setattr(plugin, "_apply_store_metadata", lambda games, **_options: None)
    monkeypatch.setattr(plugin, "_mark_rank_moves", lambda groups: None)

    board = plugin._fetch_combined_chart_groups(5, show_images=False)[1]

    assert [(game["app_id"], game["current_players"], game["peak_24h"]) for game in board["games"]] == [
        (730, 1_100_000, 1_280_000), (570, 500_000, 600_000), (4262460, 317_000, None)]
    # Its history is megabytes: Counter-Strike 2, whose peak Steam gave, is not asked for.
    assert asked == [[570, 4262460]]
    assert board["sellers"] == []


def test_steams_charts_are_read_in_order_and_an_empty_one_is_an_error():
    def client(response):
        return type("C", (), {"request_json": lambda self, *a, **k: type("R", (), {"data": {"response": response}})()})()

    ranks = [{"appid": 570, "concurrent_in_game": 5, "peak_in_game": 9}, {"appid": 730, "concurrent_in_game": 8},
             {"appid": "x", "concurrent_in_game": 7}, None]
    assert store_data.most_played(client({"ranks": ranks})) == [
        {"appid": "730", "players": 8, "peak": 0}, {"appid": "570", "players": 5, "peak": 9}]
    sellers = [{"rank": 1, "appid": 730, "item": {"name": "CS2"}}, {"rank": 2, "appid": 1}, "x"]
    assert store_data.weekly_sellers(client({"ranks": sellers})) == [{"appid": "730", "rank": 1, "name": "CS2"}]
    for read in (store_data.most_played, store_data.weekly_sellers):
        with pytest.raises(ValueError):
            read(client({}))


def test_a_top_games_daily_line_ends_on_the_past_day_not_the_new_utc_day():
    day = 24 * HOUR
    # The newest point is half an hour into a UTC day: by calendar days that day's peak is tiny.
    latest = 1_700_006_400_000 + 30 * 60 * 1000
    points = [[latest - step * HOUR, 5000 if (latest - step * HOUR) % day < 30 * 60 * 1000 else 9000]
              for step in range(30 * 24)][::-1]

    values = SteamCharts._spark_values(points, daily=True)

    assert len(values) == 30 and values[-1] == 9000 and min(values) == 9000


def test_rows_show_their_move_since_the_board_last_changed(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path))
    plugin = _plugin()

    def board(*ids):
        return [{"key": "trending", "games": [{"app_id": app_id, "rank": rank} for rank, app_id in enumerate(ids, 1)]}]

    first = board(10, 20, 30)
    plugin._mark_rank_moves(first)
    assert all("rank_move" not in game for game in first[0]["games"])

    second = board(30, 10, 40)
    plugin._mark_rank_moves(second)
    assert [game.get("rank_move") for game in second[0]["games"]] == [2, -1, "new"]

    # A board that has grown holds games it had no room for before: they are not new to it.
    grown = [{"key": "grown", "games": [{"app_id": 1, "rank": 1}]}]
    plugin._mark_rank_moves(grown)
    grown = [{"key": "grown", "games": [{"app_id": 1, "rank": 1}, {"app_id": 2, "rank": 2}]}]
    plugin._mark_rank_moves(grown)
    assert "rank_move" not in grown[0]["games"][1]

    # The same order again keeps showing how it last changed.
    again = board(30, 10, 40)
    plugin._mark_rank_moves(again)
    assert [game.get("rank_move") for game in again[0]["games"]] == [2, -1, "new"]


def test_new_releases_wear_a_first_week_or_new_tag():
    from datetime import date

    def tag(release):
        return overview_page.LiveOverviewMixin._overview_release_tag({"store": {"release": release}},
                                                                     today=date(2026, 10, 24))

    assert tag("2026 年 10 月 20 日") == "首周"
    assert tag("Oct 5, 2026") == "新品"
    assert tag("2026 年 8 月 1 日") == "" and tag("2026 年 11 月 1 日") == "" and tag("即将推出") == ""


def test_the_top_board_ranks_by_the_count_it_shows(monkeypatch):
    plugin = _plugin()
    games = {"steamcharts_trending": [], "steamcharts_top_games": [
        {"rank": 1, "app_id": 730, "name": "CS2", "current_players": 576_038},
        {"rank": 2, "app_id": 570, "name": "Dota 2", "current_players": 629_214}]}
    monkeypatch.setattr(plugin, "_fetch_games", lambda source, count: [dict(game) for game in games[source]])
    monkeypatch.setattr(plugin, "_apply_store_metadata", lambda games, **_options: None)
    monkeypatch.setattr(plugin, "_mark_rank_moves", lambda groups: None)

    top = plugin._fetch_combined_chart_groups(5, show_images=False)[1]["games"]

    assert [(game["name"], game["rank"]) for game in top] == [("Dota 2", 1), ("CS2", 2)]


def test_a_long_game_name_runs_on_to_the_player_count(monkeypatch):
    plugin = _plugin()
    drawn = []
    original = ImageDraw.ImageDraw.text

    def capture(self, xy, text, *args, **kwargs):
        drawn.append((str(text), xy))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", capture)
    game = {"rank": 1, "name": "Waifusitter - Furry Collection", "current_players": 3201,
            "change_24h_fmt": "+1,515%", "spark": [1, 2, 3]}
    plugin._render_live_overview((800, 480), [{"table_variant": "trending", "games": [game]},
                                              {"table_variant": "top_games", "games": []}], {}, {"mode": "day"}, "")

    assert "Waifusitter - Furry Collection" in [text for text, _xy in drawn]


def test_the_header_names_steamcharts_by_its_site_icon():
    plugin = _plugin()
    totals = {"online": 35_630_000, "online_peak": 40_120_000, "spark": [1, 3, 2]}

    image = plugin._render_live_overview((800, 480), [], totals, {"mode": "day"}, "刷新时间 10/23 10:51")

    # The icon's green bars on its dark tile stand just left of "steamcharts.com" in the top right corner.
    corner = [image.getpixel((x, y)) for x in range(690, 760) for y in range(8, 27)]
    assert any(green > 150 and red < 140 and blue < 110 for red, green, blue in corner)
    assert overview_page.SOURCE_ICON_PATH.is_file()


class _Steam:
    """Steam's store, its clan pages and its avatar CDN: what a studio logo lookup asks for."""

    def __init__(self, clans, avatars, refuse=()):
        self.clans, self.avatars, self.refuse, self.asked = clans, avatars, set(refuse), []

    def request_json(self, method, url, params=None, **_kwargs):
        query = json.loads(params["input_json"])
        self.asked.append("items")
        items = [{"appid": entry["appid"], "basic_info": {"developers": [
            {"name": "Studio", "creator_clan_account_id": self.clans.get(entry["appid"], 0)}]}}
            for entry in query["ids"]]
        return type("R", (), {"data": {"response": {"store_items": items}}})()

    def request_bytes(self, method, url, **_kwargs):
        from io import BytesIO

        from PIL import Image

        if "memberslistxml" in url:
            clan = str(int(url.split("/gid/")[1].split("/")[0]) - 103582791429521408)
            self.asked.append(f"clan {clan}")
            if clan in self.refuse:
                raise RuntimeError("429")
            avatar = self.avatars.get(clan, "")
            page = f"<avatarFull><![CDATA[{avatar}]]></avatarFull>" if avatar else "<memberList/>"
            return type("R", (), {"data": page.encode()})()
        self.asked.append("avatar")
        buffer = BytesIO()
        Image.new("RGB", (184, 184), (200, 30, 30)).save(buffer, format="JPEG")
        return type("R", (), {"data": buffer.getvalue()})()


def _studio_games(*app_ids):
    return [{"app_id": app_id, "store": {"studio": f"Studio {app_id}"}} for app_id in app_ids]


def _items(clans):
    return {str(app_id): {"appid": app_id, "basic_info": {"developers": [{"name": "S", "creator_clan_account_id": clan}]}}
            for app_id, clan in clans.items()}


def test_a_studios_official_logo_comes_first_and_its_steam_avatar_stands_in(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path))
    asked = []
    logos = {"Studio 730": Image.new("RGBA", (120, 30), (244, 80, 77, 255))}
    monkeypatch.setattr(store_data, "official_logo", lambda client, name: asked.append(name) or logos.get(name))
    avatar = "https://avatars.fastly.steamstatic.com/" + "a" * 40 + "_full.jpg"
    steam = _Steam({}, {"4": avatar, "7": avatar, "9": ""})
    monkeypatch.setattr("plugins.steam_charts.steam_charts.get_http_client", lambda: steam)
    plugin, items = _plugin(), _items({730: 4, 578080: 7, 1: 9})

    first = _studio_games(730, 578080, 1)
    plugin._attach_studio_logos(first, items)
    # The studio with an official logo needs no avatar.
    assert asked == ["Studio 730", "Studio 578080", "Studio 1"] and steam.asked == ["clan 7", "avatar", "clan 9"]
    assert first[0]["store"]["studio_wordmark"].startswith("data:image/png;base64,")
    assert "studio_logo" not in first[0]["store"] and first[1]["store"]["studio_logo"]
    assert not {"studio_logo", "studio_wordmark"} & set(first[2]["store"])
    # All of it is kept, the lookups that found nothing too, and the clans when the store is silent.
    second = _studio_games(730, 578080, 1)
    plugin._attach_studio_logos(second, {})
    assert len(asked) == 3 and len(steam.asked) == 3 and second == first


def test_a_failed_logo_lookup_stops_the_new_ones_until_the_next_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path))
    asked = []

    def refuse(client, name):
        asked.append(name)
        raise RuntimeError("429")

    monkeypatch.setattr(store_data, "official_logo", refuse)
    steam = _Steam({}, {"7": ""}, refuse={"4"})
    monkeypatch.setattr("plugins.steam_charts.steam_charts.get_http_client", lambda: steam)
    plugin, games = _plugin(), _studio_games(730, 578080)
    plugin._attach_studio_logos(games, _items({730: 4, 578080: 7}))
    assert asked == ["Studio 730"] and steam.asked == ["clan 4"]
    plugin._attach_studio_logos(games, _items({730: 4, 578080: 7}))
    assert len(asked) == 2


def test_the_official_logo_is_the_wordmark_of_the_game_studio_of_that_name():
    asked = []

    class Client:
        def request_json(self, method, url, params, **kwargs):
            asked.append(params.get("property") or params["action"])
            if params["action"] == "wbsearchentities":
                data = {"search": [{"id": "Q193559", "label": "Valve Corporation", "description": "American video game company"}]}
            else:
                data = {"claims": {"P154": [{"rank": "normal", "mainsnak": {"datavalue": {"value": "Valve logo.svg"}}}]}}
            return type("R", (), {"data": data})()

        def request_bytes(self, method, url, **kwargs):
            asked.append(url.rsplit("/", 1)[1])
            buffer = BytesIO()
            logo = Image.new("RGBA", (250, 70), (0, 0, 0, 0))
            logo.paste((244, 80, 77, 255), (0, 0, 250, 64))
            logo.save(buffer, format="PNG")
            return type("R", (), {"data": buffer.getvalue()})()

    assert store_data.official_logo(Client(), "Valve").size == (250, 64)
    assert asked == ["wbsearchentities", "P154", "250px-Valve_logo.svg.png"]
    assert store_data.official_logo(Client(), "Another Studio") is None


def test_a_row_shows_the_official_logo_alone_an_emblem_with_the_name_and_no_photo(monkeypatch):
    plugin = _plugin()
    drawn = _captured(monkeypatch)

    def page(**store):
        drawn.clear()
        game = {"rank": 1, "name": "Game", "current_players": 5, "store": {"studio": "Grinding Gear Games", **store}}
        image = plugin._render_live_overview((800, 480), [{"table_variant": "trending", "games": [game]}], {},
                                             {"mode": "day"}, "")
        left = overview_page.MOVER_COVER_W + overview_page.TEXT_GAP
        mark = image.crop((left, overview_page.ROWS_TOP + 60, left + 30, overview_page.ROWS_TOP + 79))
        return mark, next((xy[0] for text, xy in drawn if text == "Grinding Gear Games"), None), left

    red = (200, 30, 30)
    mark, name_x, _left = page(studio_wordmark=_uri(Image.new("RGBA", (120, 40), (*red, 255))))
    assert name_x is None and red in set(mark.get_flattened_data())
    # A white emblem on black is redrawn in the page's ink, before the name.
    avatar = Image.new("RGB", (96, 96), (0, 0, 0))
    ImageDraw.Draw(avatar).rectangle((20, 20, 76, 76), fill=(255, 255, 255))
    mark, name_x, left = page(studio_logo=_uri(avatar))
    assert name_x > left + 10 and (0, 0, 0) in set(mark.crop((0, 0, 12, 19)).get_flattened_data())
    # A photo says nothing about a studio at this size: the name stands alone.
    photo = Image.linear_gradient("L").resize((96, 96)).convert("RGB")
    ImageDraw.Draw(photo).rectangle((0, 0, 40, 40), fill=red)
    assert page(studio_logo=_uri(photo))[1] == left


def test_a_studio_mark_that_melts_into_the_page_takes_its_ink_and_one_that_reads_keeps_its_colours():
    from PIL import Image

    paper, ink = (255, 255, 255), (20, 20, 20)
    white = Image.new("RGBA", (10, 5), (255, 255, 255, 255))
    assert overview_page._on_page(white, paper, ink, 1.7).getpixel((1, 1))[:3] == ink
    red = Image.new("RGBA", (10, 5), (244, 80, 77, 255))
    assert overview_page._on_page(red, paper, ink, 1.7).getpixel((1, 1))[:3] == (244, 80, 77)
    # By night a dark mark turns to the page's light ink; its bright parts keep their colour.
    mark = Image.new("RGBA", (10, 5), (30, 40, 60, 255))
    mark.putpixel((9, 4), (230, 120, 20, 255))
    night = overview_page._on_page(mark, (0, 0, 0), (240, 240, 240), 3.0)
    assert night.getpixel((1, 1))[:3] == (240, 240, 240) and night.getpixel((9, 4))[:3] == (230, 120, 20)


def test_the_art_wears_its_rank_and_one_tag_and_a_blank_one_the_games_name(monkeypatch):
    plugin = _plugin()
    drawn = _captured(monkeypatch)
    movers = {"table_variant": "trending", "games": [
        {"rank": 1, "name": "Leaf it Alone", "current_players": 5002, "change_24h_fmt": "+164%", "rank_move": "new",
         "store": {"studio": "Eternity", "price": "$1.99", "discount": 90}},
        {"rank": 2, "name": "Up", "current_players": 800, "change_24h_fmt": "+90%", "rank_move": 3,
         "store": {"price": "免费"}}]}

    plugin._render_live_overview((800, 480), [movers], {}, {"mode": "day"}, "")

    texts = [text for text, _xy in drawn]
    # (_captured hears a text of both Chinese and Latin twice: whole, then in its parts.)
    assert "新上榜" in texts and {"-90%", "$1.99", "免费", "Eternity"} <= set(texts)
    # Its name stands in its row and on the ground where its art would be; "Up" is on the board already.
    assert len({xy for text, xy in drawn if text == "Leaf it Alone"}) >= 2
    assert all(xy[1] < overview_page.ROWS_TOP + overview_page.MOVER_ROW_H for text, xy in drawn if text == "新上榜")


@pytest.mark.parametrize("mode", ["day", "night"])
def test_each_section_title_stands_in_white_on_a_ribbon_of_its_own_colour(monkeypatch, mode):
    boxes = []
    draw_ribbon = overview_page.draw_ribbon
    monkeypatch.setattr(overview_page, "draw_ribbon",
                        lambda image, box, section: boxes.append((section, box)) or draw_ribbon(image, box, section))
    page = _plugin()._render_live_overview((800, 480), [{"table_variant": "top_games", "games": []},
                                                       {"table_variant": "trending", "games": []}], {}, {"mode": mode}, "")

    assert [section for section, _box in boxes] == ["played", "movers"]
    for section, (left, top, _right, bottom) in boxes:
        colour = overview_titles.RIBBONS[section]
        assert overview_page.contrast_ratio(overview_titles.WHITE, colour) >= 4.5
        # To the board's edge and down to its first row of art.
        assert page.getpixel((left, top + 2)) == page.getpixel((left, bottom - 1)) == colour
        assert bottom == overview_page.ROWS_TOP


def test_a_badge_gives_its_white_drawing_without_its_disc():
    for name in ("live", "trending", "price"):
        badge = overview_page._icon(name, 64)
        glyph = overview_titles.white_glyph(badge)
        assert glyph.width < badge.width and glyph.height < badge.height
        assert 0.15 < sum(value > 128 for value in glyph.getchannel("A").get_flattened_data()) / (glyph.width * glyph.height) < 0.95
    assert overview_titles.white_glyph(Image.new("RGBA", (64, 64), (0, 0, 80, 255))) is None


@pytest.mark.parametrize("art", [(255, 255, 255), (250, 200, 60), (120, 160, 240), (30, 30, 40)])
def test_a_games_name_reads_in_white_on_a_strip_of_any_art(art):
    page = Image.new("RGB", (400, 60))
    overview_titles.draw_name_band(page, (10, 10, 346, 35), Image.new("RGB", (336, 33), art))

    assert overview_page.contrast_ratio(overview_titles.WHITE, page.getpixel((100, 20))) >= overview_titles.NAME_CONTRAST
    assert page.getpixel((9, 20)) == page.getpixel((100, 36)) == (0, 0, 0)


def _data_uri(colour):
    buffer = BytesIO()
    Image.new("RGB", (460, 215), colour).save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def test_both_boards_lay_the_games_name_on_its_key_art_else_its_cover_else_the_page():
    games = [{"rank": 1, "name": "A", "current_players": 5, "image": _data_uri((200, 0, 0)), "strip": _data_uri((0, 0, 200))},
             {"rank": 2, "name": "B", "current_players": 4, "image": _data_uri((200, 0, 0)), "strip": ""},
             {"rank": 3, "name": "C", "current_players": 3}]
    page = _plugin()._render_live_overview((800, 480), [{"table_variant": "top_games", "games": games},
                                                       {"table_variant": "trending", "games": games}], {}, {"mode": "day"}, "")

    for x, height in ((overview_page.MOVER_COVER_W + 2, overview_page.MOVER_ROW_H),
                      (overview_page.SIDE_LEFT + overview_page.PLAYED_COVER_W + 2, overview_page.PLAYED_ROW_H)):
        key_art, cover, bare = (page.getpixel((x, overview_page.ROWS_TOP + row * height + 1)) for row in range(3))
        assert key_art[2] > 80 and key_art[0] == 0
        assert cover[0] > 80 and cover[2] == 0
        assert bare == (255, 255, 255)


def test_only_a_strip_of_the_key_art_is_kept(monkeypatch, tmp_path):
    plugin, asked = _plugin(), []
    art = Image.new("RGB", (1920, 620), (10, 20, 30))
    buffer = BytesIO()
    art.save(buffer, "JPEG")
    monkeypatch.setattr(plugin, "cache_dir", lambda **_kwargs: tmp_path)
    monkeypatch.setattr("plugins.steam_charts.steam_charts.get_http_client", lambda: SimpleNamespace(
        request_bytes=lambda method, url, **_kwargs: asked.append(url) or SimpleNamespace(data=buffer.getvalue())))
    item = {"assets": {"asset_url_format": "steam/apps/1/${FILENAME}?t=2", "library_hero": "library_hero.jpg"}}

    strip = plugin._decode_data_image(plugin._item_art(item, "library_hero", overview_titles.STRIP_SIZE))
    whole = plugin._decode_data_image(plugin._item_art(item, "library_hero"))

    assert strip.size == overview_titles.STRIP_SIZE and whole.size == (800, 258)
    assert asked == [store_data.ASSET_URL + "steam/apps/1/library_hero.jpg?t=2"] * 2
    assert plugin._item_art({}, "library_hero", overview_titles.STRIP_SIZE) == ""
