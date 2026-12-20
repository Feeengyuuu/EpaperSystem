"""The official China chart shares one page with the North America weekly chart."""
from datetime import datetime, timezone

from PIL import Image
import pytest

from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance
from plugins.box_office_top_movies import two_markets
from plugins.box_office_top_movies.box_office_top_movies import BoxOfficeMovie, BoxOfficeTopMovies, MarketSnapshot
from runtime.refresh_contracts import TaskCancelled
from tests.test_box_office_top_movies import DummyDeviceConfig, canonical_theme


NOW = datetime(2026, 10, 24, 5, 0, tzinfo=timezone.utc)
SETTINGS = {"sourceMode": "official_china", "itemsCount": "5", "cacheHours": "3", "tmdbLanguage": "zh-CN",
            "tmdbRegion": "CN", "maoyanUrl": "https://piaofang.maoyan.com/dashboard-ajax",
            "chartUrl": "https://www.the-numbers.com/weekend-box-office-chart", "localizedLanguage": "zh-CN",
            "showLocalizedTitles": "true", "tmdbApiKeyEnv": "TMDB_API_KEY", "tmdbBearerTokenEnv": "TMDB_BEARER_TOKEN"}


def china_movies():
    rows = [("生化危机：爆发夜", "24.25%", "4.06亿", "20", "23.46%"), ("神探之痕迹", "16.95%", "5.96亿", "24", "20.12%"),
            ("什么意思夫妇", "7.89%", "3.59亿", "24", "11.66%"), ("八仙！", "7.01%", "20.51亿", "99", "3.54%"),
            ("小羊肖恩3：怪兽来袭", "5.01%", "48.51万", "1", "8.05%")]
    return [BoxOfficeMovie(rank=index, title=title, weekend_gross=share, total_gross=total, weeks=days,
                           extra={"source": "zgdypw_realtime", "official_chinese_title": title,
                                  "show_count_rate": sessions, "english_title": f"Film {index}",
                                  "source_metadata": {"source_updated_at": NOW.isoformat()}})
            for index, (title, share, total, days, sessions) in enumerate(rows, start=1)]


def america_movies():
    rows = [("Street Fighter", "街头霸王", "$30,775,377", "$30,775,377", "3575", "3"),
            ("You Can See Everything", "你能看到一切", "$15,601,418", "$15,601,418", "855", "3"),
            ("Other Mommy", "另一个妈咪", "$8,204,680", "$44,709,120", "3370", "10"),
            ("Whalefall", "鲸口脱险", "$7,837,153", "$7,837,153", "3065", "3"),
            ("Sense and Sensibility", "理智与情感", "$7,203,465", "$7,203,465", "2545", "3")]
    return [BoxOfficeMovie(rank=index, title=title, localized_title=zh, weekend_gross=gross, total_gross=total,
                           theaters=theaters, weeks=days)
            for index, (title, zh, gross, total, theaters, days) in enumerate(rows, start=1)]


def snapshot(movies, label, provenance=SourceProvenance.LIVE, *, ready=0):
    return MarketSnapshot(movies, label, NOW, provenance is SourceProvenance.STALE_CACHE, provenance, ready)


@pytest.fixture
def page(monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    america = plugin._north_america_market()
    calls = {"china": [], "america": []}

    def market(name, result):
        def load(settings, _device, _dimensions):
            calls[name].append(dict(settings))
            if isinstance(result, Exception):
                raise result
            return result
        return load

    def wire(china=None, america_result=None):
        monkeypatch.setattr(plugin, "_market_snapshot",
                            market("china", china or snapshot(china_movies(), "中国电影票房", ready=5)))
        monkeypatch.setattr(america, "_market_snapshot", market(
            "america", america_result if america_result is not None else snapshot(america_movies(), "The Numbers",
                                                                                  ready=4)))
        return plugin, america, calls

    return wire


def test_north_america_column_keeps_its_own_source_and_shares_only_presentation_settings():
    settings = {**SETTINGS, "mainlandRealtimeUrl": "https://zgdypf.zgdypw.cn/box", "forceRefresh": True,
                "_inkypi_theme": {"mode": "night"}}

    america = two_markets.north_america_settings(settings)

    assert america["sourceMode"] == "the_numbers"
    assert america["cacheHours"] == two_markets.NORTH_AMERICA_CACHE_HOURS
    assert america["chartUrl"] == SETTINGS["chartUrl"]
    assert america["tmdbApiKeyEnv"] == "TMDB_API_KEY" and america["forceRefresh"] is True
    assert america["_inkypi_theme"] == {"mode": "night"}
    assert "mainlandRealtimeUrl" not in america and "maoyanUrl" not in america and "tmdbRegion" not in america


def test_official_china_chart_draws_both_markets_unless_switched_off(page, monkeypatch):
    plugin, _america, calls = page()

    image = plugin.generate_image({**SETTINGS, "_inkypi_theme": canonical_theme("night")}, DummyDeviceConfig())

    assert image.size == (800, 480)
    assert read_source_provenance(image) is SourceProvenance.LIVE
    assert (image.info["inkypi_media_ready"], image.info["inkypi_media_total"]) == (9, 10)
    assert "inkypi_skip_cache" not in image.info
    assert calls["america"][0]["sourceMode"] == "the_numbers"
    assert image.getpixel((400, 300)) == two_markets.PALETTES["night"]["rule"]
    assert image.getpixel((150, 60)) == two_markets.PALETTES["night"]["china"]["banner"]
    assert image.getpixel((600, 70)) == two_markets.PALETTES["night"]["america"]["banner"]

    single = []
    monkeypatch.setattr(plugin, "_render_chart", lambda *args: single.append(args) or Image.new("RGB", (800, 480)))
    plugin.generate_image({**SETTINGS, "northAmericaColumn": "false", "_inkypi_theme": canonical_theme("day")},
                          DummyDeviceConfig())
    assert len(single) == 1 and len(calls["america"]) == 1


def test_no_china_cache_keeps_the_weekly_chart_and_recovers_next_time(page, monkeypatch):
    plugin, _america, calls = page()
    china = iter((None, snapshot(china_movies(), "中国电影票房")))
    monkeypatch.setattr(plugin, "_market_snapshot", lambda *a: next(china))
    drawn = _drawn_texts(monkeypatch)
    with plugin.generate_image(SETTINGS, DummyDeviceConfig()) as partial:
        texts = [str(text) for _, text in drawn]
        assert any("内地数据暂不可用" in text for text in texts)
        assert any("The Numbers" in text for text in texts)
        assert partial.info["inkypi_media_total"] == 5
        assert read_source_provenance(partial) is SourceProvenance.STALE_CACHE
        assert partial.info["inkypi_skip_cache"]
    with plugin.generate_image(SETTINGS, DummyDeviceConfig()) as recovered:
        assert read_source_provenance(recovered) is SourceProvenance.LIVE
    assert len(calls["america"]) == 2


def test_yesterdays_china_chart_shows_its_own_day_without_live_labels(page, monkeypatch):
    movies = china_movies()
    movies[0].extra.update(today_box_wan="108.75", source_metadata={
        "source_updated_at": "2026-10-23T15:57:00+00:00", "national_sales": "888.00万"})
    plugin, _, _ = page(china=snapshot(movies, "中国电影票房", SourceProvenance.STALE_CACHE))
    drawn = _drawn_texts(monkeypatch)
    with plugin.generate_image(SETTINGS, DummyDeviceConfig()) as image:
        texts = [str(text) for _, text in drawn]
        assert any("10/23 23:57" in text for text in texts)
        assert not any("今日" in text or "实时" in text for text in texts)
        assert {"当日大盘", "当日占比", "当日票房"} <= set(texts)
        assert image.info["inkypi_skip_cache"]


def test_the_page_stays_up_and_reports_stale_while_north_america_is_unavailable(page):
    plugin, _america, _calls = page(america_result=RuntimeError("offline"))

    image = plugin.generate_image({**SETTINGS, "_inkypi_theme": canonical_theme("day")}, DummyDeviceConfig())

    assert read_source_provenance(image) is SourceProvenance.STALE_CACHE
    assert image.info["inkypi_skip_cache"] is True
    assert image.info["inkypi_media_total"] == 5


def test_cancellation_while_loading_north_america_is_not_hidden(page):
    plugin, _america, _calls = page(america_result=TaskCancelled("deadline"))

    with pytest.raises(TaskCancelled):
        plugin.generate_image({**SETTINGS, "_inkypi_theme": canonical_theme("day")}, DummyDeviceConfig())


@pytest.mark.parametrize("china, america, expected", [
    (SourceProvenance.LIVE, SourceProvenance.FRESH_CACHE, SourceProvenance.FRESH_CACHE),
    (SourceProvenance.FRESH_CACHE, SourceProvenance.STALE_CACHE, SourceProvenance.STALE_CACHE),
    (SourceProvenance.LOCAL_FALLBACK, SourceProvenance.LIVE, SourceProvenance.LOCAL_FALLBACK),
    (SourceProvenance.LIVE, None, SourceProvenance.STALE_CACHE),
])
def test_the_page_is_as_fresh_as_its_staler_column(china, america, expected):
    first = snapshot([], "中国电影票房", china)
    second = None if america is None else snapshot([], "The Numbers", america)

    assert two_markets.combined_provenance(first, second) is expected


@pytest.mark.parametrize("china_ready, america_ready", [(True, False), (False, True), (True, True)])
def test_media_repair_completes_the_column_that_needs_it_and_draws_the_other_from_cache(
        page, monkeypatch, china_ready, america_ready):
    plugin, america, calls = page()
    monkeypatch.setattr(plugin, "_media_repair_ready", lambda *_a: china_ready)
    monkeypatch.setattr(america, "_media_repair_ready", lambda *_a: america_ready)

    plugin.generate_image({**SETTINGS, "_movie_media_only": True, "_inkypi_theme": canonical_theme("day")},
                          DummyDeviceConfig())

    for name, ready in (("china", china_ready), ("america", america_ready)):
        settings = calls[name][0]
        assert bool(settings.get("_movie_media_only")) is ready
        assert bool(settings.get("_theme_render_only")) is not ready


def test_media_repair_with_nothing_to_complete_waits_for_data(page, monkeypatch):
    plugin, america, calls = page()
    monkeypatch.setattr(plugin, "_media_repair_ready", lambda *_a: False)
    monkeypatch.setattr(america, "_media_repair_ready", lambda *_a: False)

    with pytest.raises(TaskCancelled, match="await DATA refresh"):
        plugin.generate_image({**SETTINGS, "_movie_media_only": True}, DummyDeviceConfig())
    assert calls == {"china": [], "america": []}


def test_china_column_without_a_cache_during_north_america_repair_waits_for_data(page, monkeypatch):
    plugin, america, _calls = page(china=None)
    monkeypatch.setattr(plugin, "_media_repair_ready", lambda *_a: False)
    monkeypatch.setattr(america, "_media_repair_ready", lambda *_a: True)
    monkeypatch.setattr(plugin, "_market_snapshot", lambda *_a: (_ for _ in ()).throw(RuntimeError("no cache")))

    with pytest.raises(TaskCancelled, match="await DATA refresh"):
        plugin.generate_image({**SETTINGS, "_movie_media_only": True}, DummyDeviceConfig())


def test_live_poster_repair_follows_whichever_column_misses_posters(monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    america = plugin._north_america_market()
    seen = []
    monkeypatch.setattr(plugin, "_media_repair_state", lambda *_a: None)
    monkeypatch.setattr(america, "get_live_refresh_state",
                        lambda settings, _now: seen.append(settings) or {"active": True, "interval_seconds": 300})

    assert plugin.get_live_refresh_state(SETTINGS, NOW) == {"active": True, "interval_seconds": 300}
    assert seen[0]["sourceMode"] == "the_numbers"
    assert plugin.get_live_refresh_state({**SETTINGS, "northAmericaColumn": "false"}, NOW) is None
    assert len(seen) == 1


def test_chips_and_totals_read_each_market_in_its_own_units():
    china, america = china_movies(), america_movies()

    assert two_markets.china_chips(china[0]) == (("bars", "累计", "4.06亿"), ("reel", "排片", "23.46%"),
                                                 ("calendar", "上映", "20天"))
    assert two_markets.america_chips(america[0]) == (("bars", "累计", "$30.8M"), ("seats", "影院", "3,575"),
                                                     ("calendar", "上映", "3天"))
    assert two_markets.america_chips(BoxOfficeMovie(rank=1, title="Unknown")) == (
        ("bars", "累计", "—"), ("seats", "影院", "—"), ("calendar", "上映", "—"))
    assert two_markets.china_total(china) == "内地 TOP5 占比 61.1%"
    assert two_markets.america_total(america) == "北美 TOP5 $69.6M"
    assert two_markets.compact_money("$512,300") == "$512.3K"
    assert two_markets.compact_money("暂无") == "暂无"


@pytest.mark.parametrize("mode", ["day", "night"])
def test_both_themes_render_the_unavailable_column_inside_its_panel(mode):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    china = snapshot(china_movies(), "中国电影票房")

    image = two_markets.render_two_markets(plugin, (800, 480), china, None, {"_inkypi_theme": {"mode": mode}})

    colors = two_markets.PALETTES[mode]
    assert image.getpixel((5, 300)) == colors["page"]
    assert image.getpixel((600, 70)) == colors["america"]["banner"]
    panel = image.crop((410, 230, 790, 270))
    assert colors["text"] in {color for _count, color in panel.getcolors(maxcolors=panel.width * panel.height)}


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_page_title_is_its_wordmark_in_the_themes_ink(mode, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    typed = []
    original = two_markets._Page.text

    def record(self, xy, text, *args, **kwargs):
        typed.append(text)
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(two_markets._Page, "text", record)
    image = two_markets.render_two_markets(plugin, (800, 480), snapshot(china_movies(), "中国电影票房"), None,
                                           {"_inkypi_theme": {"mode": mode}})

    assert "全球票房" not in typed
    # The white lettering stays white at night and turns to ink by day; 双城榜 stays red.
    lettering = [image.getpixel((x, y)) for x in range(14, 120) for y in range(6, 34)]
    ink = two_markets.PALETTES[mode]["text"]
    assert sum(1 for pixel in lettering if max(abs(a - b) for a, b in zip(pixel, ink)) < 40) > 150


def test_banner_icons_sit_on_the_tile_centre_and_the_right_margin():
    canvas = Image.new("RGB", (120, 40), (0, 0, 0))

    width = two_markets.paste_icon(canvas, "liberty", 22, 4, 27, (255, 255, 255), anchor="center")
    columns = [x for x in range(120) if any(canvas.getpixel((x, y))[0] > 128 for y in range(40))]
    assert abs((columns[0] + columns[-1]) / 2 - 22) <= 1.5 and width < 20

    canvas = Image.new("RGB", (120, 40), (0, 0, 0))
    two_markets.paste_icon(canvas, "skyline", 110, 4, 24, (255, 255, 255), anchor="right")
    columns = [x for x in range(120) if any(canvas.getpixel((x, y))[0] > 128 for y in range(40))]
    assert 106 <= columns[-1] <= 110


def test_icons_are_transparent_white_silhouettes():
    for name in ("pagoda", "liberty", "skyline", "bars", "reel", "calendar", "seats", "camera", "ticket"):
        with Image.open(two_markets.ICON_DIR / f"{name}.png") as icon:
            assert icon.mode == "RGBA" and max(icon.size) == 128
            assert icon.getchannel("A").getextrema()[0] == 0
            assert icon.getchannel("A").getbbox() is not None


def test_footer_names_the_sources_by_their_logos():
    page = two_markets._Page(BoxOfficeTopMovies({"id": "box_office_top_movies"}), (800, 480), {})

    runs = two_markets._source_runs(page, ["中国电影票房", "The Numbers", "Box Office Mojo"])

    assert isinstance(runs[0], Image.Image) and runs[1] == " 中国电影票房"
    assert runs[2] == " / " and isinstance(runs[3], Image.Image) and runs[3].height == 11
    assert runs[4:] == [" / ", "Box Office Mojo"]
    assert [type(run) for run in two_markets._source_runs(page, ["TMDb", "猫眼"])] == [Image.Image, str, Image.Image]


@pytest.mark.parametrize("mode", ["day", "night"])
def test_champion_cards_show_extra_source_facts_without_touching_lower_rankings(mode, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    china, america = china_movies(), america_movies()
    china[0].extra["today_box_wan"] = "24.60"
    america[0].extra = {"theaters_verified": True, "theater_average": "$8,609"}
    drawn = []
    original = two_markets.ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        drawn.append((xy, text, draw.textbbox(xy, text, font=kwargs.get("font"))))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(two_markets.ImageDraw.ImageDraw, "text", capture)
    image = two_markets.render_two_markets(plugin, (800, 480), snapshot(china, "中国电影票房"),
                                         snapshot(america, "The Numbers"), {"_inkypi_theme": {"mode": mode}})
    assert image.size == (800, 480)
    texts = [text for _xy, text, _box in drawn]
    assert "24.60万" in texts and "$8,609" in texts and "本期票房" in texts
    assert "24.25%" in texts and "$30,775,377" in texts
    # Supplemental facts remain in their own headliner; the next four films keep their rows.
    for xy, text, box in drawn:
        if text in ("24.60万", "$8,609", "+7.30pp"):
            assert box[1] >= 130 and box[3] < 234
            assert (128 <= box[0] < box[2] <= 384) if xy[0] < 400 else (526 <= box[0] < box[2] <= 782)
    assert sum(text == "2" and 240 <= xy[1] < 255 for xy, text, _box in drawn) == 2


@pytest.mark.parametrize("mode", ["day", "night"])
def test_champion_rank_is_inside_the_poster_and_does_not_narrow_the_title(mode, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    posters, text = [], []
    colour = (220, 25, 180)
    original_text = two_markets.ImageDraw.ImageDraw.text

    def poster(canvas, _movie, box, _palette):
        left, top, width, height = box
        posters.append(box)
        canvas.paste(Image.new("RGB", (width, height), colour), (left, top))

    def record(draw, xy, value, *args, **kwargs):
        text.append((value, draw.textbbox(xy, value, font=kwargs.get("font"), anchor=kwargs.get("anchor")), xy))
        return original_text(draw, xy, value, *args, **kwargs)

    monkeypatch.setattr(plugin, "_paste_poster", poster)
    monkeypatch.setattr(two_markets.ImageDraw.ImageDraw, "text", record)
    image = two_markets.render_two_markets(plugin, (800, 480), snapshot(china_movies(), "中国电影票房"),
                                         snapshot(america_movies(), "The Numbers"), {"_inkypi_theme": {"mode": mode}})
    champions = [box for box in posters if box[2:] == (102, 146)]
    assert champions == [(16, 88, 102, 146), (414, 88, 102, 146)]
    ranks = [box for value, box, _xy in text if value == "1" and 88 <= box[1] < 110]
    assert len(ranks) == 2
    for (left, top, width, height), rank in zip(champions, ranks):
        assert left < rank[0] < rank[2] < left + 24
        assert top < rank[1] < rank[3] < top + 24
        assert image.crop((left + 24, top, left + width, top + 100)).getcolors() == [((width - 24) * 100, colour)]
    # Both primary titles still start at the original column edge and have its complete width.
    assert next(xy[0] for value, _box, xy in text if value.startswith("生化危机")) == 128
    assert next(xy[0] for value, _box, xy in text if value == "街头霸王") == 526


def test_missing_or_unverified_source_values_do_not_become_new_hero_statistics():
    movie = BoxOfficeMovie(rank=1, title="Cached film", weekend_gross="$24,002,731", theaters="3458")
    assert two_markets.theater_average(movie) is None
    assert all(label != "单馆" for _icon, label, _value in two_markets.hero_details("america", movie))
    for raw in (None, "", "—", "nan", "not available"):
        movie.extra = {"today_box_wan": raw}
        assert two_markets.china_today_gross(movie) is None
    movie.extra = {"today_box_wan": "0"}
    assert two_markets.china_today_gross(movie) == "0.00万"
    movie.extra = {"today_box_wan": "12000"}
    assert two_markets.china_today_gross(movie) == "1.20亿"


@pytest.mark.parametrize("count, expected", [("7", "$500"), ("-", None), ("0", None)])
def test_single_cinema_average_uses_the_theaters_column_not_rank_or_release_days(count, expected):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    html = f"""<table><tr><th>Rank</th><th>Movie</th><th>Gross</th><th>Theaters</th><th>Total Gross</th><th>Days</th></tr>
      <tr><td>12</td><td><a href='/movie/Small-Release'>Small Release</a></td><td>$3,500</td>
      <td>{count}</td><td>$10,000</td><td>17</td></tr></table>"""
    movie = plugin._parse_the_numbers_chart(html)[0]
    assert movie.theaters == (count if count == "7" else "")
    assert two_markets.theater_average(movie) == expected


def _drawn_texts(monkeypatch):
    drawn = []
    original = two_markets.ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        drawn.append((xy, text))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(two_markets.ImageDraw.ImageDraw, "text", capture)
    return drawn


def test_the_china_headliner_lists_seat_occupancy_and_online_share_in_a_third_row():
    movie, runner_up = china_movies()[:2]
    movie.extra.update(seat_rate="1.48%", online_rate="83.74%")

    facts = two_markets.hero_details("china", movie, runner_up)

    assert [label for _icon, label, _value in facts] == ["累计", "排片", "上映", "上座", "网售", "领先#2"]
    assert facts[3][2] == "1.48%" and facts[4][2] == "83.74%"
    movie.extra.update(seat_rate="n/a", online_rate="120%")
    assert [label for _icon, label, _value in two_markets.hero_details("china", movie)] == ["累计", "排片", "上映"]


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_china_column_shows_the_national_total_maoyan_scores_and_seat_occupancy(mode, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    china = china_movies()
    china[0].extra.update(seat_rate="1.48%", online_rate="83.74%", maoyan_score=9.6, maoyan_votes=99404,
                          genres="犯罪", runtime=140, director="陈思诚")
    china[0].extra["source_metadata"]["national_sales"] = "123.66万"
    china[1].extra.update(seat_rate="1.09%", maoyan_score=8.1)
    china[2].extra.update(maoyan_wish=158764)
    drawn = _drawn_texts(monkeypatch)

    image = two_markets.render_two_markets(plugin, (800, 480), snapshot(china, "中国电影票房"),
                                           snapshot(america_movies(), "The Numbers"), {"_inkypi_theme": {"mode": mode}})

    texts = [text for _xy, text in drawn]
    assert {"123.66万", "今日大盘", "上座", "1.48%", "网售", "83.74%", "上座 1.09%", "8.1"} <= set(texts)
    assert "CHINA BOX OFFICE" not in "".join(texts).replace(" ", "")
    assert any(text.startswith("猫眼 9.6") for text in texts)
    assert any("140分钟" in text for text in texts)
    # The headliner's six facts and the rows stay in their places: the third fact row ends above #2.
    assert all(xy[1] < 234 for xy, text in drawn if text in {"网售", "83.74%"})
    assert sum(text == "2" and 240 <= xy[1] < 255 for xy, text in drawn) == 2
    # Maoyan's score pill is red on the headliner's poster.
    pill = image.crop((20, 205, 120, 232)).convert("RGB")
    assert two_markets.MAOYAN_RED in set(pill.get_flattened_data())


def test_without_the_new_fields_the_china_column_keeps_its_old_layout(monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    drawn = _drawn_texts(monkeypatch)

    two_markets.render_two_markets(plugin, (800, 480), snapshot(china_movies(), "中国电影票房"), None,
                                   {"_inkypi_theme": {"mode": "day"}})

    texts = [text for _xy, text in drawn]
    assert "今日大盘" not in texts and not any(str(text).startswith("上座") for text in texts)
    assert {xy[1] for xy, text in drawn if text.startswith("累计 ")} == {257, 311, 365, 419}


def test_rank_movement_reads_last_weeks_place():
    movies = america_movies()
    for movie, previous in zip(movies, (2, 1, 3, "new", None)):
        if previous is not None:
            movie.extra["previous_rank"] = previous

    assert [two_markets.rank_move(movie) for movie in movies] == [("up", 1), ("down", 1), None, ("new", 0), None]


def test_the_north_america_headliner_adds_last_weeks_rank_and_the_weekly_change():
    movie = america_movies()[0]
    movie.extra = {"theaters_verified": True, "theater_average": "$8,609", "previous_rank": 2, "weekly_change": "-39%"}

    facts = two_markets.hero_details("america", movie)

    assert [(label, value) for _icon, label, value in facts][-3:] == [("单馆", "$8,609"), ("上周", "#2"), ("环比", "-39%")]
    movie.extra = {"previous_rank": "new", "weekly_change": "bogus"}
    assert [(label, value) for _icon, label, value in two_markets.hero_details("america", movie)][-1] == ("上周", "新上映")


@pytest.mark.parametrize("mode", ["day", "night"])
def test_north_america_rows_show_their_rank_move_and_weekly_change(mode, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    america = america_movies()
    for movie, previous, change in zip(america, (2, 1, 3, "new", 9), ("-39%", "-54%", "-27%", "", "+12%")):
        movie.extra.update(previous_rank=previous, **({"weekly_change": change} if change else {}))
    drawn = _drawn_texts(monkeypatch)

    image = two_markets.render_two_markets(plugin, (800, 480), snapshot(china_movies(), "中国电影票房"),
                                           snapshot(america, "The Numbers"), {"_inkypi_theme": {"mode": mode}})

    texts = [text for _xy, text in drawn]
    assert {"环比 -54%", "环比 -27%", "环比 +12%", "NEW", "上周", "#2"} <= set(texts)
    colors = two_markets.PALETTES[mode]
    # Rank movement sits after the subtitle, clear of both the poster and the revenue column.
    fell = image.crop((600, 240 + 30, 612, 240 + 42)).convert("RGB")
    rose = image.crop((600, 456 - 54 + 30, 612, 456 - 54 + 42)).convert("RGB")
    assert colors["down"] in set(fell.get_flattened_data()) and colors["up"] in set(rose.get_flattened_data())
    assert "4" in texts


def test_the_numbers_chart_carries_the_weekend_its_heading_names():
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    table = """<table><tr><th>Rank</th><th>Movie</th><th>Gross</th><th>Theaters</th><th>Total Gross</th><th>Days</th></tr>
      <tr><td>1</td><td><a href='/movie/Zero-AD'>Zero A.D.</a></td><td>$14,436,128</td>
      <td>3355</td><td>$14,436,128</td><td>3</td></tr></table>"""

    dated = plugin._parse_the_numbers_chart(
        "<title>The Numbers - Weekend Domestic Box Office Chart for December 11, 2026</title>" + table)[0]
    undated = plugin._parse_the_numbers_chart("<h1>Daily Domestic Chart for Smarch 41, 2026</h1>" + table)[0]

    assert dated.extra["chart_weekend"] == "2026-12-11"
    assert plugin._the_numbers_weekend("<h1>Weekend Domestic Box Office December 11, 2026</h1>") == "2026-12-11"
    assert plugin._the_numbers_weekend("<h1>Weekend Domestic Chart for Smarch 41, 2026</h1>") == ""
    assert "chart_weekend" not in undated.extra
    assert BoxOfficeMovie.from_dict(dated.to_dict()).extra["chart_weekend"] == "2026-12-11"


def _weekend_chart(rows):
    # During Sunday's estimates the first column can be "-" even for films with a gross.
    header = """<h1>Weekend Domestic Box Office December 18, 2026</h1><table>
    <tr><th>Rank</th><th>Prev</th><th>Title</th><th>Gross</th><th>Weekly<br>Change</th>
    <th>Theaters</th><th>Theater Average</th><th>Total&nbsp;Gross</th><th>Days in Release</th></tr>"""
    return header + "".join(
        f"""<tr><td>{rank}</td><td>(2)</td><td><a href="/movie/{name}-(2026)">{name}</a></td>
        <td class="data chart_estimate">{gross}</td><td>-55%</td><td>2,857</td>
        <td>$2,100</td><td>$301,905,000</td><td>31</td></tr>""" for rank, name, gross in rows
    ) + "</table>"


ESTIMATES = [("1", "First", "$365,000,000"), ("-", "Second", "$6,000,000"), ("-", "Third", "$3,206,643"),
             ("-", "Fourth", "$2,700,000"), ("-", "Fifth", "$1,700,000"), ("-", "Sixth", "$1,400,199")]


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_numbers_estimates_fill_the_four_rows_below_the_only_numbered_film(mode, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    america = plugin._north_america_market()
    monkeypatch.setattr(america, "_fetch_text", lambda url: _weekend_chart(ESTIMATES))
    movies, label = america._load_movies(two_markets.north_america_settings(SETTINGS), 5)
    assert [(m.rank, m.title) for m in movies] == [(i, name) for i, (_, name, _) in enumerate(ESTIMATES[:5], 1)]
    assert not movies[0].extra.get("provisional_rank")
    assert all(m.extra["provisional_rank"] for m in movies[1:])
    assert movies[1].extra["previous_rank"] == 2 and movies[1].extra["weekly_change"] == "-55%"
    assert movies[1].extra["chart_weekend"] == "2026-12-18" and movies[1].theaters == "2857"
    assert movies[1].chart_url == "https://www.the-numbers.com/movie/Second-(2026)"
    drawn = _drawn_texts(monkeypatch)
    image = two_markets.render_two_markets(plugin, (800, 480), snapshot(china_movies(), "中国电影票房"),
                                           snapshot(movies, label), {"_inkypi_theme": {"mode": mode}})
    texts = [text for _, text in drawn]
    assert "北美 · 12/18–20 周末暂排" in texts and "北美 TOP5 $378.6M" in texts
    accent = two_markets.PALETTES[mode]["america"]["accent"]
    assert all(_bar_fill(image, accent, 406, 240 + index * 54) > 0 for index in range(4))


def test_provisional_ranks_require_a_movie_and_gross_and_yield_to_published_ranks():
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    rows = [ESTIMATES[0], ("-", "NoGross", "—"), ("-", "Summary", "$150,000,000"),
            ESTIMATES[4], ESTIMATES[3], ("3", "Third", "$3,206,643"), ESTIMATES[1], ESTIMATES[1]]
    html = _weekend_chart(rows).replace("/movie/Summary", "/other/Summary")
    movies = plugin._parse_the_numbers_chart(html)
    assert [(m.rank, m.title) for m in movies[:5]] == [(i, name) for i, (_, name, _) in enumerate(ESTIMATES[:5], 1)]
    assert not movies[2].extra.get("provisional_rank")
    assert two_markets.rank_move(movies[3]) is None
    assert two_markets.rank_move(movies[2]) == ("down", 1)


def test_a_lower_gross_cannot_fill_a_gap_above_a_numbered_movie():
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    movies = plugin._parse_the_numbers_chart(_weekend_chart([
        ESTIMATES[0], ("3", "Third", "$3,206,643"), ESTIMATES[3],
    ]))
    assert [(m.rank, m.title) for m in movies] == [(1, "First"), (3, "Third"), (4, "Fourth")]


@pytest.mark.parametrize("requested", [1, 5])
def test_a_genuinely_short_chart_explains_the_gap_only_when_more_rows_were_requested(requested, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    drawn = _drawn_texts(monkeypatch)
    two_markets.render_two_markets(plugin, (800, 480), None, snapshot(america_movies()[:1], "The Numbers"),
                                   {"itemsCount": str(requested)})
    texts = [text for (x, y), text in drawn if x > 406 and 240 <= y < 456]
    assert ("本期暂有 1 部影片数据" in texts) is (requested == 5)


def test_short_weekend_cache_retries_on_data_refresh_only_and_recovers_official_ranks(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CHINA_BOX_OFFICE_CACHE", str(tmp_path))
    market = BoxOfficeTopMovies({"id": "box_office_top_movies"})._north_america_market()
    settings = two_markets.north_america_settings(SETTINGS)
    monkeypatch.setattr(market, "_complete_movie_posters", lambda *args: None)
    monkeypatch.setattr(market, "_write_box_office_context", lambda *args: None)
    charts = iter([ESTIMATES[:1], ESTIMATES, [(str(i), name, gross) for i, (_, name, gross) in enumerate(ESTIMATES, 1)]])
    monkeypatch.setattr(market, "_fetch_text", lambda url: _weekend_chart(next(charts)))

    def read(**flags):
        return market._market_snapshot({**settings, **flags}, DummyDeviceConfig(), (800, 480))

    assert len(read().movies) == 1
    assert len(read(_theme_render_only=True).movies) == len(read(_movie_media_only=True).movies) == 1
    assert len(read().movies) == 5
    cached = read()
    assert cached.provenance is SourceProvenance.FRESH_CACHE and cached.movies[1].extra["provisional_rank"]
    official = read(forceRefresh=True)
    assert len(official.movies) == 5 and not any(m.extra.get("provisional_rank") for m in official.movies)


@pytest.mark.parametrize("friday, label", [("2026-12-11", "12/11–13"), ("2026-10-30", "10/30–11/1"),
                                           ("2027-01-01", "1/1–3"), ("not a date", ""), (None, "")])
def test_the_north_america_weekend_reads_as_a_short_date_range(friday, label):
    movies = america_movies()
    if friday is not None:
        movies[0].extra["chart_weekend"] = friday

    assert two_markets.chart_weekend(snapshot(movies, "The Numbers")) == label
    assert two_markets.chart_weekend(None) == ""


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_north_america_column_names_its_weekend_instead_of_the_day_it_was_read(mode, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    america = america_movies()
    america[0].extra["chart_weekend"] = "2026-10-16"
    drawn = _drawn_texts(monkeypatch)

    two_markets.render_two_markets(plugin, (800, 480), snapshot(china_movies(), "中国电影票房"),
                                   snapshot(america, "The Numbers"), {"_inkypi_theme": {"mode": mode}})

    texts = [str(text) for _xy, text in drawn]
    assert "北美 · 10/16–18 周末" in texts and "周末票房" in texts and "本期票房" not in texts
    assert any(text.endswith("北美 The Numbers 周末 10/16–18") for text in texts)
    assert not any("The Numbers 10/24" in text for text in texts)


def test_a_chart_saved_without_its_weekend_keeps_the_old_wording(monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    drawn = _drawn_texts(monkeypatch)

    two_markets.render_two_markets(plugin, (800, 480), snapshot(china_movies(), "中国电影票房"),
                                   snapshot(america_movies(), "The Numbers"), {"_inkypi_theme": {"mode": "day"}})

    texts = [str(text) for _xy, text in drawn]
    assert "北美 · 本期" in texts and "本期票房" in texts
    assert any(text.endswith("北美 The Numbers 10/24") for text in texts)


def _bar_fill(image, colour, left, top):
    """How many pixels of a row's 84 px bar are in ``colour``, along its middle line."""
    return sum(image.getpixel((x, top + 31)) == colour for x in range(left + 232, left + 232 + 84))


@pytest.mark.parametrize("mode", ["day", "night"])
def test_row_bars_compare_the_rows_with_each_other_under_a_runaway_first_place(mode):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    china = china_movies()
    for movie, share in zip(china, ("91.88%", "2.50%", "1.58%", "0.73%", "0.57%")):
        movie.weekend_gross = share

    image = two_markets.render_two_markets(plugin, (800, 480), snapshot(china, "中国电影票房"),
                                           snapshot(america_movies(), "The Numbers"), {"_inkypi_theme": {"mode": mode}})

    accent = two_markets.PALETTES[mode]["china"]["accent"]
    fills = [_bar_fill(image, accent, 8, 240 + index * 54) for index in range(4)]
    # The second film's bar is full and the rest follow their shares of it (63%, 29%, 23%).
    assert fills[0] >= 80 and fills[0] > fills[1] > fills[2] > fills[3] >= 15
    assert abs(fills[1] / fills[0] - 1.58 / 2.50) < 0.06
    assert two_markets.row_scale("china", china[1:5]) == 2.5 and two_markets.row_scale("china", []) == 0


@pytest.mark.parametrize("mode", ["day", "night"])
def test_north_america_rows_give_the_gross_in_short_clear_of_the_running_total(mode, monkeypatch):
    plugin = BoxOfficeTopMovies({"id": "box_office_top_movies"})
    america = america_movies()
    america[1].weekend_gross, america[1].total_gross = "$13,365,048", "$290,012,345"
    drawn = []
    original = two_markets.ImageDraw.ImageDraw.text

    def capture(draw, xy, text, *args, **kwargs):
        drawn.append((text, draw.textbbox(xy, text, font=kwargs.get("font"))))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(two_markets.ImageDraw.ImageDraw, "text", capture)
    two_markets.render_two_markets(plugin, (800, 480), snapshot(china_movies(), "中国电影票房"),
                                   snapshot(america, "The Numbers"), {"_inkypi_theme": {"mode": mode}})

    boxes = dict(drawn)
    assert "$13,365,048" not in boxes and "$30,775,377" in boxes  # the headliner keeps its full figure
    assert boxes["$13.4M"][2] + 12 <= boxes["累计 $290.0M"][0]
