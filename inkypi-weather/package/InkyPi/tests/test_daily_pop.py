import sys
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.daily_pop import sources  # noqa: E402
from plugins.daily_pop.daily_pop import DailyPop, chart_moves  # noqa: E402
from plugins.daily_pop.render import earth_disc, render_page  # noqa: E402

NOW = datetime(2026, 10, 24, 10, 30, tzinfo=sources.PACIFIC)


@pytest.mark.parametrize("bad", [7, {"current": [None]}, {"previous": [{"name": []}]}])
def test_invalid_chart_and_puzzle_history_are_isolated(tmp_path, monkeypatch, bad):
    from plugins.base_plugin.source_book import SourceBook

    monkeypatch.setenv("DAILY_POP_CACHE_DIR", str(tmp_path))
    plugin = DailyPop({"id": "daily_pop"})
    good = {"previous": [{"title": "B", "views": 100}]}
    path = tmp_path / "history.json"
    path.write_text(json.dumps({"songs": bad, "bilibili": good, "puzzle": {"current": "?", "previous": 2}}))
    monkeypatch.setattr(SourceBook, "load", lambda *args, **kw: {"state": "unavailable", "data": {}})
    for network in (False, True):
        history = plugin._payload({}, NOW, allow_network=network, context=None)["history"]
        assert not history.get("songs") and not history.get("puzzle")
        assert history["bilibili"] == good
    assert json.loads(path.read_text())["songs"] == bad


def test_bilibili_keeps_titles_counts_and_https_covers():
    payload = {"data": {"list": [
        {"title": "  一个  视频 ", "owner": {"name": "UP"}, "tname": "知识", "pic": "http://i0.hdslb.com/a.jpg",
         "stat": {"view": 1234567, "like": "890"}, "rcmd_reason": {"content": "百万播放"}},
        {"title": ""},
    ]}}
    video = sources.normalize_bilibili(payload)["videos"][0]

    assert (video["title"], video["owner"], video["views"], video["likes"]) == ("一个 视频", "UP", 1234567, 890)
    assert video["cover"] == "https://i0.hdslb.com/a.jpg"
    assert sources.safe_image_url(video["cover"]) == video["cover"]
    assert sources.safe_image_url("https://example.com/a.jpg") is None
    # A video cover is fetched scaled to the page's size, never as a 2560 px original.
    cover = "http://i1.hdslb.com/bfs/archive/58b1.jpg"
    assert sources.safe_image_url(cover) == "https://i1.hdslb.com/bfs/archive/58b1.jpg@640w_360h_1c.jpg"
    assert sources.safe_image_url(cover + "@320w_180h.jpg") == "https://i1.hdslb.com/bfs/archive/58b1.jpg@320w_180h.jpg"
    with pytest.raises(ValueError):
        sources.normalize_bilibili({"data": {"list": []}})


def test_bangumi_takes_today_and_puts_the_most_watched_first():
    payload = [{"weekday": {"id": 6}, "items": [
        {"name": "Quiet", "rating": {"score": 9.1}, "collection": {"doing": 10}},
        {"name": "Loud", "name_cn": "热门", "rating": {"score": 7.0}, "collection": {"doing": 900}},
    ]}, {"weekday": {"id": 5}, "items": [{"name": "Friday"}]}]
    week = sources.normalize_bangumi(payload)
    data = sources.bangumi_day(week, 6)

    assert [show["name"] for show in data["shows"]] == ["热门", "Quiet"]
    assert data["count"] == 2
    # The reading keeps the whole week, so one taken on Friday still knows Saturday's shows.
    assert [show["name"] for show in sources.bangumi_day(week, 5)["shows"]] == ["Friday"]
    assert sources.bangumi_day(week, 7) == {"weekday": 7, "count": 0, "shows": []}
    with pytest.raises(ValueError):
        sources.normalize_bangumi([{"weekday": {"id": 6}, "items": []}])


def test_bangumi_and_wikipedia_keep_their_cards_when_the_network_is_gone_after_midnight(tmp_path, monkeypatch):
    import time

    from plugins.base_plugin.source_book import LIVE, STALE_CACHE
    from plugins.daily_pop import daily_pop as module
    from runtime.refresh_contracts import TaskContext

    calendar = [{"weekday": {"id": 6}, "items": [{"id": 1, "name": "Saturday", "collection": {"doing": 5}}]},
                {"weekday": {"id": 7}, "items": [{"id": 2, "name": "Sunday", "collection": {"doing": 7}},
                                                 {"id": 3, "name": "Late", "collection": {"doing": 1}}]}]
    feed = {"mostread": {"date": "2026-12-04Z", "articles": [{"title": "条目", "views": 9}]}}
    online = {"yes": True}

    def get(url, _context, **_options):
        if not online["yes"]:
            raise TimeoutError("no network")
        if url == sources.BANGUMI_URL:
            return calendar
        if "wikimedia" in url:
            return feed
        raise ValueError("not part of this test")

    monkeypatch.setattr(sources, "_get", get)
    monkeypatch.setattr(sources, "fetch_show_details", lambda *_args: {"shows": {}})
    plugin = module.DailyPop({"id": "daily_pop"})
    monkeypatch.setattr(plugin, "_cache_root", lambda: tmp_path)

    def payload(now):
        context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 60)
        return plugin._payload({}, now, allow_network=True, context=context)

    saturday = payload(datetime(2026, 12, 5, 23, 40, tzinfo=sources.PACIFIC))
    assert saturday["bangumi"]["state"] == saturday["wiki"]["state"] == LIVE
    assert [show["name"] for show in saturday["bangumi"]["data"]["shows"]] == ["Saturday"]

    online["yes"] = False  # every fetch fails from here on, as on the night of 5 December
    sunday = payload(datetime(2026, 12, 6, 8, 30, tzinfo=sources.PACIFIC))

    assert sunday["bangumi"]["state"] == sunday["wiki"]["state"] == STALE_CACHE
    assert sunday["bangumi"]["data"]["weekday"] == 7 and sunday["bangumi"]["data"]["count"] == 2
    assert [show["name"] for show in sunday["bangumi"]["data"]["shows"]] == ["Sunday", "Late"]
    assert [row["title"] for row in sunday["wiki"]["data"]["articles"]] == ["条目"]
    assert sunday["wiki"]["data"]["day"] == "2026-12-04"


def test_most_read_skips_special_pages_and_puzzle_counts_the_mate():
    articles = sources.normalize_most_read({"mostread": {"articles": [
        {"title": "Special:Search", "views": 9}, {"title": "首页"}, {"normalizedtitle": "地球", "views": 50}]}})
    puzzle = sources.normalize_puzzle({"title": "Mate", "fen": "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1",
                                       "pgn": '[Event "x"]\n1. Rd8# 1-0', "image": "https://www.chess.com/x.png"})

    assert [row["title"] for row in articles["articles"]] == ["地球"]
    assert (puzzle["to_move"], puzzle["solution"], puzzle["mate_in"]) == ("w", "1. Rd8#", 1)
    with pytest.raises(ValueError):
        sources.normalize_puzzle({"fen": "not a position"})


def test_most_read_falls_back_a_day_while_wikimedia_has_not_loaded_the_views(monkeypatch):
    from plugins.daily_pop.render import wiki_day_label

    # 16:32 Pacific on 11-08 is 00:32 UTC on 11-09: UTC yesterday's feed (11-08) has no list yet.
    now = datetime(2026, 11, 8, 16, 32, tzinfo=sources.PACIFIC)
    asked = []
    feeds = {"2026/11/08": {"tfa": {}, "onthisday": []},
             "2026/11/07": {"mostread": {"date": "2026-11-06Z", "articles": [{"title": "地球", "views": 50}]}}}

    def fake_get(url, context, **kwargs):
        asked.append(url.rsplit("featured/", 1)[1])
        return feeds[asked[-1]]

    monkeypatch.setattr(sources, "_get", fake_get)
    data = sources.fetch_most_read(now, object())

    assert asked == ["2026/11/08", "2026/11/07"]
    assert data == {"articles": [{"title": "地球", "views": 50, "description": "", "trend": []}], "day": "2026-11-06"}
    assert (wiki_day_label(data["day"]), wiki_day_label(None)) == ("中文维基 · 11月6日", "中文维基 · 每日阅读量")
    # With neither list out the source fails, so the page keeps its cached list.
    feeds["2026/11/07"] = {"tfa": {}}
    with pytest.raises(ValueError):
        sources.fetch_most_read(now, object())


def test_epic_frames_sort_and_the_globe_turns_with_the_time_of_day():
    rows = [{"image": f"epic_1b_20261023{hour:02d}0000", "date": f"2026-10-23 {hour:02d}:00:00",
             "centroid_coordinates": {"lat": 5, "lon": -15 * hour}} for hour in (20, 2, 14)]
    epic = sources.normalize_epic(rows)

    assert [frame["taken"][11:13] for frame in epic["frames"]] == ["02", "14", "20"]
    assert epic["frames"][0]["image"].endswith("/2026/10/23/jpg/epic_1b_20261023020000.jpg")
    # 10:30 Pacific is 17:30 UTC: the 20:00 frame is nearest by time of day.
    assert sources.epic_frame_index(epic, NOW) == 2
    assert sources.facing(5, -100).endswith("上空")
    assert sources.epic_frames_ahead(epic, NOW, 2) == [2, 0]
    assert sources.epic_frames_by_nearness(epic, NOW) == [2, 1, 0]


def test_a_cached_render_shows_the_nearest_cached_earth_not_an_empty_circle(tmp_path, monkeypatch):
    from plugins.daily_pop import daily_pop as module

    rows = [{"image": f"epic_1b_20261023{hour:02d}0000", "date": f"2026-10-23 {hour:02d}:00:00",
             "centroid_coordinates": {"lat": 0, "lon": 0}} for hour in (2, 14, 20)]
    epic = sources.normalize_epic(rows)
    cached = {epic["frames"][1]["image"]}  # only the 14:00 frame was fetched at the last refresh
    fetched = []

    def load(urls, _directory, *, cached_only, **_options):
        if not cached_only:
            fetched.extend(urls)
            cached.update(urls)
        return {url: Image.new("RGB", (4, 4)) for url in urls if url in cached}

    monkeypatch.setattr(module, "load_thumbnails", load)
    monkeypatch.setattr(module, "EPIC_PREFETCH", 2)
    plugin = module.DailyPop({"id": "daily_pop"})
    monkeypatch.setattr(plugin, "_cache_subdir", lambda name: tmp_path / name)

    # Now wants the 20:00 frame, which the cache lacks: the nearest cached one (14:00) stands in.
    index, url, picture = plugin._earth(epic, NOW, False, {})
    assert (index, url) == (1, epic["frames"][1]["image"]) and picture is not None
    # A refresh fetches the frame for now and the ones the clock turns to next.
    index, url, _picture = plugin._earth(epic, NOW, True, {})
    assert index == 2 and fetched == [epic["frames"][i]["image"] for i in (2, 0)]


def test_chart_moves_mark_new_entries_and_places_gained():
    previous = [{"name": "A"}, {"name": "B"}, {"name": "C"}]
    current = [{"name": "C"}, {"name": "A"}, {"name": "D"}]

    assert chart_moves(current, previous, "name") == {"C": 2, "A": -1, "D": "new"}


def test_earth_disc_cuts_the_globe_out_of_black_space():
    picture = Image.new("RGB", (200, 200), (0, 0, 0))
    picture.paste((40, 90, 160), (50, 50, 150, 150))
    disc = earth_disc(picture, 64)

    assert disc.size == (64, 64) and disc.mode == "RGBA"
    assert disc.getpixel((0, 0))[3] == 0 and disc.getpixel((32, 32))[3] == 255


def test_late_earth_cancellation_closes_all_previous_picture_groups(monkeypatch, tmp_path):
    from plugins.daily_pop import daily_pop
    from runtime.refresh_contracts import TaskCancelled, TaskContext

    plugin = DailyPop({"id": "daily_pop"})
    monkeypatch.setattr(plugin, "_cache_subdir", lambda name: tmp_path / name)
    images = []

    def picture(urls, folder, **kwargs):
        images.append(Image.new("RGB", (12, 12)))
        return {folder.name: images[-1]}

    def cancel(*args):
        raise TaskCancelled("stop")

    monkeypatch.setattr(daily_pop, "load_thumbnails", picture)
    monkeypatch.setattr(plugin, "_earth", cancel)
    payload = _payload()
    payload["bilibili"]["data"]["videos"][0]["face"] = "face"
    payload["artist_photos"] = {"id": "artist"}
    with pytest.raises(TaskCancelled):
        plugin._images(payload, NOW, allow_network=False,
                       context=TaskContext.never_cancelled(deadline_monotonic=float("inf")))
    assert len(images) == 3
    for image in images:
        with pytest.raises(ValueError, match="closed"):
            image.load()


def _payload():
    def ok(data):
        return {"data": data, "state": "live"}

    return {
        "bilibili": ok({"videos": [{"title": f"视频 {index} " * 4, "owner": "UP", "section": "知识", "views": 12345 * index,
                                    "likes": 10, "cover": "", "reason": ""} for index in range(1, 7)]}),
        "bangumi": ok({"weekday": 6, "count": 3, "shows": [{"name": "很长很长的新番名字" * 3, "score": 8.1, "votes": 10,
                                                           "watching": 100, "cover": ""}] * 3}),
        "songs": ok({"songs": [{"name": "Song " * 8, "artist": "Artist " * 6, "artwork": ""}] * 5}),
        "wiki": ok({"articles": [{"title": "条目" * 10, "views": 99999, "description": "说明" * 10}] * 6}),
        "puzzle": ok({"title": "Daily", "fen": "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1", "to_move": "w",
                      "image": "", "solution": "1. Rd8#", "mate_in": 1}),
        "epic": ok({"frames": []}),
        "history": {"puzzle": {"previous": {"title": "Yesterday", "solution": "1. Qh7+ Kf8 2. Qh8# " * 3}}},
        "provenance": None,
    }


@pytest.mark.parametrize("mode", ["day", "night"])
def test_page_renders_long_text_without_any_images(mode):
    image = render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": mode}}, NOW, {})

    assert image.size == (800, 480)
    assert len(image.getcolors(800 * 480)) > 4


@pytest.mark.parametrize("mode", ["day", "night"])
def test_bilibili_covers_fade_under_their_titles_and_ranks_fit_inside(mode, monkeypatch):
    from plugins.daily_pop import render

    payload = _payload()
    for index, video in enumerate(payload["bilibili"]["data"]["videos"]):
        video["cover"] = f"https://i0.hdslb.com/{index}.jpg"
    red = Image.new("RGB", (320, 180), (200, 30, 30))
    images = {sources.safe_image_url(video["cover"]): red for video in payload["bilibili"]["data"]["videos"]}
    covers, ranks = [], []
    original_cover, original_rank = render._paste_fade, render._rank

    def cover(canvas, picture, box, **kwargs):
        covers.append(box)
        return original_cover(canvas, picture, box, **kwargs)

    def rank(canvas, xy, number, *args):
        box = original_rank(canvas, xy, number, *args)
        ranks.append((number, box))
        return box

    monkeypatch.setattr(render, "_paste_fade", cover)
    monkeypatch.setattr(render, "_rank", rank)
    image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": mode}}, NOW, images)

    left, top, right, _bottom = render.CARDS["bilibili"]
    cover_top = top + render.BAR + 24 + 2
    middle = (left + right) // 2
    fade = cover_top + round(render.BILI_LEAD_HEIGHT * render.BILI_LEAD_FADE)
    # Solid cover above the fade, then easing to the page by the cover's foot, under the title.
    assert image.getpixel((middle, fade - 30)) == (200, 30, 30)
    foot = image.getpixel((right - 12, covers[0][3] - 2))
    assert (foot[1] > 200 and foot[2] > 200) if mode == "day" else max(foot) < 10
    assert [number for number, _box in ranks[:4]] == [1, 2, 3, 4]
    for (_number, (x0, y0, x1, y1)), (a, b, c, d) in zip(ranks[:4], covers):
        assert a < x0 < x1 < c and b < y0 < y1 < d
        assert (x1 - x0 + 1) * (y1 - y0 + 1) < (c - a) * (d - b) / 8


def test_wiki_globe_is_a_lit_sphere_with_a_glow():
    from plugins.daily_pop.render import WIKI_GLOW_PAD, wiki_globe

    sphere = wiki_globe(94, False)

    assert sphere.size == (94 + 2 * WIKI_GLOW_PAD,) * 2
    lit, shaded = sphere.getpixel((40, 40)), sphere.getpixel((80, 84))
    # Light from the upper left: the near side brighter than the far side.
    assert sum(lit[:3]) > sum(shaded[:3])
    # The blue glow just outside the disc, on its right.
    assert sphere.getpixel((94 + WIKI_GLOW_PAD + 1, 53))[3] > 0


def test_the_header_names_each_source_by_its_logo_and_a_card_without_a_note_sets_its_title_right():
    from plugins.daily_pop import render

    for name, (file_name, height) in render.KEY_LOGOS.items():
        assert render._logo(file_name, height, False) is not None, name
    drawn = []
    from utils.page_canvas import PageCanvas

    original = PageCanvas.text

    def capture(self, xy, text, size=14, color="ink", **kwargs):
        drawn.append((str(text), xy[0], kwargs.get("anchor")))
        return original(self, xy, text, size, color, **kwargs)

    PageCanvas.text = capture
    try:
        render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    finally:
        PageCanvas.text = original
    texts = [text for text, _x, _anchor in drawn]
    # No colour-square key labels beside the title (热歌 is the songs card's own title); 每日棋题 closes its
    # row at the card's right.
    assert not {"B站", "新番", "维基", "地球", "棋题"} & set(texts)
    puzzle = next(entry for entry in drawn if entry[0] == "每日棋题")
    assert puzzle[2] == "rm" and puzzle[1] == render.CARDS["puzzle"][2] - 10


@pytest.mark.parametrize("mode", ["day", "night"])
def test_itunes_fallback_names_the_actual_source_in_header_and_song_card(monkeypatch, mode):
    from plugins.daily_pop import render

    payload = _payload()
    payload["songs"]["data"]["chart"] = "itunes"
    requested, texts = [], []
    original_logo, original_text = render._logo, render.PageCanvas.text

    def logo(name, *args):
        requested.append(name)
        return original_logo(name, *args)

    monkeypatch.setattr(render, "_logo", logo)
    monkeypatch.setattr(render.PageCanvas, "text", lambda self, xy, text, *a, **k: (
        texts.append(str(text)), original_text(self, xy, text, *a, **k))[1])
    render_page((800, 480), payload, {"themeMode": mode}, NOW, {})
    assert requested.count("itunes") == 2 and "apple_music" not in requested
    assert "美国 · 热销榜" in texts and "iTunes 热歌" not in texts
    monkeypatch.setattr(render, "_logo", lambda name, *a: None if name == "itunes" else original_logo(name, *a))
    texts.clear()
    render_page((800, 480), payload, {"themeMode": mode}, NOW, {})
    assert {"iTunes", "iTunes 热歌", "美国 · 热销榜"} <= set(texts)


SUBJECT = {"id": 624923, "eps": 12, "total_episodes": 12, "rating": {"rank": 812, "score": 6.4},
           "meta_tags": ["TV", "奇幻", "日本", "百合", "小说改"]}
AIRDATES = ("2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26", "2026-11-02", "2026-11-09")
# Six dated episodes and one without a date yet.
EPISODES = {"total": 12, "data": [{"ep": number, "sort": number, "airdate": airdate}
                                  for number, airdate in enumerate(AIRDATES, start=1)] + [{"ep": 7, "airdate": ""}]}


def test_a_shows_details_give_its_genre_rank_and_how_far_it_has_aired():
    details = sources.normalize_show_details(SUBJECT, EPISODES)

    assert (details["episodes"], details["genre"], details["rank"]) == (12, "奇幻", 812)
    assert details["aired"][0] == [1, "2026-10-05"] and len(details["aired"]) == 6
    # Air dates are Tokyo's: early on 11-02 in California it is already 11-02 evening there.
    morning = datetime(2026, 11, 2, 7, 0, tzinfo=sources.PACIFIC)
    assert sources.episode_progress(details, morning) == (5, 12)
    assert sources.episode_progress(details, datetime(2026, 10, 1, tzinfo=sources.PACIFIC)) == (0, 12)
    assert sources.episode_progress({}, morning) == (0, 0)
    assert sources.show_genre({"meta_tags": ["TV", "日本"]}) == ""
    # Only the episodes around today are kept.
    many = [[number, f"2026-{1 + number // 28:02d}-{1 + number % 28:02d}"] for number in range(1, 200)]
    kept = sources.kept_episodes(many, "2026-05-10")
    assert len(kept) == sources.BANGUMI_KEPT_EPISODES and kept[0][1] < "2026-05-10" < kept[-1][1]


def test_show_details_ask_only_for_a_long_runners_latest_episodes(monkeypatch):
    asked = []

    def fake_get(url, context, *, max_bytes, params=None, timeout=None):
        asked.append((url, dict(params or {})))
        if url.endswith("/975"):
            return {"eps": 1160}
        if url.endswith("/13"):
            raise RuntimeError("down")
        if "subjects" in url:
            return SUBJECT
        return EPISODES

    monkeypatch.setattr(sources, "_get", fake_get)
    data = sources.fetch_show_details([624923, 975, 13], NOW, None)

    assert set(data["shows"]) == {"624923", "975"} and sources.valid_show_details(data)
    episodes = {params["subject_id"]: params for url, params in asked if url == sources.BANGUMI_EPISODES_URL}
    assert episodes[624923]["offset"] == 0 and episodes[624923]["limit"] == 100
    assert episodes[975]["offset"] == 1160 - sources.BANGUMI_RECENT_EPISODES
    monkeypatch.setattr(sources, "_get", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    with pytest.raises(ValueError):
        sources.fetch_show_details([1], NOW, None)


def test_bangumi_keeps_each_shows_id_and_rank():
    payload = [{"weekday": {"id": 1}, "items": [{"id": 624923, "rank": 5310, "name": "Witch", "collection": {"doing": 9}}]}]

    show = sources.bangumi_day(sources.normalize_bangumi(payload), 1)["shows"][0]
    assert (show["id"], show["rank"]) == (624923, 5310)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_a_show_wears_its_episodes_genre_and_top_rank(mode, monkeypatch):
    from PIL import ImageDraw

    drawn = []
    original = ImageDraw.ImageDraw.text
    monkeypatch.setattr(ImageDraw.ImageDraw, "text",
                        lambda self, xy, text, *a, **k: drawn.append(str(text)) or original(self, xy, text, *a, **k))
    payload = _payload()
    payload["bangumi"]["data"]["shows"] = [
        {"id": 1, "rank": 812, "name": "魔女", "score": 6.4, "watching": 87, "cover": ""},
        {"id": 2, "rank": 5310, "name": "战记", "score": 6.5, "watching": 2107, "cover": ""},
    ]
    payload["bangumi_details"] = {"1": sources.normalize_show_details(SUBJECT, EPISODES),
                                  "2": {"episodes": 0, "genre": "很长很长的类型名字", "rank": 5310, "aired": [[3, "2026-10-19"]]}}
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": mode}}, datetime(2026, 11, 2, 7, 0, tzinfo=sources.PACIFIC), {})

    assert {"5/12话", "812", "第3话", "2107在追"} <= set(drawn)
    assert any(text.startswith("87在追") for text in drawn)
    # Rank 5310 is not shown, nor a genre that does not fit beside the count.
    assert "5310" not in drawn and not any("很长" in text for text in drawn)


def test_a_songs_artist_is_found_by_their_apple_music_page():
    itunes = {"feed": {"entry": [{"im:name": {"label": "Choosin' Texas"},
                                  "im:artist": {"label": "Ella Langley", "attributes": {
                                      "href": "https://music.apple.com/us/artist/ella-langley/1384373733?uo=2"}},
                                  "im:image": [{"label": "https://is1-ssl.mzstatic.com/a/170x170bb.png"}]}]}}
    song = sources.normalize_itunes_songs(itunes)["songs"][0]
    assert song["artist_url"] == "https://music.apple.com/us/artist/ella-langley/1384373733"
    apple = {"feed": {"results": [{"name": "Dead Fresh", "artistName": "Lil Baby",
                                   "artistUrl": "https://music.apple.com/us/artist/lil-baby/1276656483"}]}}
    assert sources.normalize_songs(apple)["songs"][0]["artist_url"].endswith("/lil-baby/1276656483")
    assert sources.artist_page("https://example.com/us/artist/x/1") == ""
    # The page's share picture, asked for as a small square crop on Apple's image service.
    page = ('<meta name="x"><meta property="og:image" content="https://is1-ssl.mzstatic.com/image/thumb/'
            'AMCArtistImages211/v4/7d/f9/a.png/1200x630cw.png">')
    assert sources.artist_photo_url(page) == "https://is1-ssl.mzstatic.com/image/thumb/AMCArtistImages211/v4/7d/f9/a.png/120x120cc.jpg"
    assert sources.artist_photo_url('<meta property="og:image" content="https://example.com/a/1200x630cw.png">') == ""


def test_artist_photos_are_looked_up_a_few_at_a_time_and_kept(tmp_path, monkeypatch):
    from plugins.daily_pop.daily_pop import ARTIST_LOOKUPS, DailyPop
    from runtime.refresh_contracts import TaskContext

    plugin = DailyPop({"id": "daily_pop"})
    monkeypatch.setattr(plugin, "_cache_root", lambda: tmp_path)
    asked = []

    def fetch(page, context):
        asked.append(page)
        return "" if page.endswith("/0") else page.replace("music.apple.com", "is1-ssl.mzstatic.com") + "/120x120cc.jpg"

    monkeypatch.setattr(sources, "fetch_artist_photo", fetch)
    context = TaskContext.never_cancelled(deadline_monotonic=10 ** 9)
    songs = [{"artist_url": f"https://music.apple.com/us/artist/a/{index}"} for index in range(5)]
    found = plugin._artist_photos(songs, NOW, allow_network=True, context=context)
    assert len(asked) == ARTIST_LOOKUPS and set(found) == {song["artist_url"] for song in songs[1:ARTIST_LOOKUPS]}
    asked.clear()
    # A redraw reads the kept answers, a page that named no photo included, and asks nothing.
    assert plugin._artist_photos(songs[:ARTIST_LOOKUPS], NOW, allow_network=False, context=context) == found
    assert plugin._artist_photos(songs[:ARTIST_LOOKUPS], NOW, allow_network=True, context=context) == found
    assert asked == []


def test_each_song_shows_its_artists_photo_before_the_artists_name():
    from plugins.daily_pop import render

    payload = _payload()
    page_url = "https://music.apple.com/us/artist/a/1"
    photo_url = "https://is1-ssl.mzstatic.com/image/thumb/a.png/120x120cc.jpg"
    payload["songs"]["data"]["songs"] = [{"name": "Song", "artist": "Artist", "artwork": "", "artist_url": page_url}] * 3
    payload["artist_photos"] = {page_url: photo_url}
    green = Image.new("RGB", (96, 96), (20, 200, 60))
    image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {photo_url: green})
    left, top, right, bottom = render.CARDS["songs"]
    pixels = [image.getpixel((x, y)) for x in range(left, right) for y in range(top, bottom)]
    assert sum(pixel == (20, 200, 60) for pixel in pixels) > 3 * 60


def test_a_songs_genre_and_release_close_its_artists_line():
    from plugins.daily_pop import render

    itunes = {"feed": {"entry": [{"im:name": {"label": "Talk To God"}, "im:artist": {"label": "Tom MacDonald"},
                                  "category": {"attributes": {"label": "Hip-Hop/Rap"}},
                                  "im:releaseDate": {"label": "2026-11-06T04:00:00-07:00"}}]}}
    song = sources.normalize_itunes_songs(itunes)["songs"][0]
    assert (song["genre"], song["released"]) == ("嘻哈", "2026-11-06")
    now = datetime(2026, 11, 8, 12, tzinfo=sources.PACIFIC)
    assert render.release_label(song, now) == "11/06"
    assert render.release_label({"released": "2025-10-17"}, now) == "2025"
    # Each genre has its glyph (an unknown one the music notes), in the page's muted ink.
    for genre in list(render.GENRE_ICONS) + ["福音", ""]:
        glyph = render.genre_icon(genre, (60, 70, 80))
        assert (glyph is None) == (genre == "") and (glyph is None or glyph.height == render.GENRE_ICON_H)
    payload = _payload()
    payload["songs"]["data"]["songs"] = [dict(song, artwork="")] * 3
    drawn = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, now, {})
    left, top, right, bottom = render.CARDS["songs"]
    muted = render.DAY["muted"]
    from PIL import ImageColor
    ink = ImageColor.getrgb(muted)
    # The glyph and the day at the end of each artist line.
    end = [drawn.getpixel((x, y)) for x in range(right - 60, right - 8) for y in range(top + 20, bottom)]
    assert sum(pixel == ink for pixel in end) > 20


def test_bilibili_titles_are_plain_ink_on_a_cover_that_has_all_but_faded(monkeypatch):
    from plugins.daily_pop import render

    strokes = []
    original = render.PageCanvas.text

    def record(self, xy, text, *args, **kwargs):
        strokes.append((str(text), kwargs.get("stroke")))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(render.PageCanvas, "text", record)
    payload = _payload()
    for index, video in enumerate(payload["bilibili"]["data"]["videos"]):
        video["cover"] = f"https://i0.hdslb.com/{index}.jpg"
    red = Image.new("RGB", (320, 180), (200, 30, 30))
    images = {sources.safe_image_url(video["cover"]): red for video in payload["bilibili"]["data"]["videos"]}

    render._bilibili(render.PageCanvas(render._palette({"_inkypi_theme": {"mode": "day"}})), payload, images)

    # No outline round any of the card's text: titles, views, gains.
    assert strokes and all(stroke is None for _text, stroke in strokes)
    # The covers start fading before their middle, so the titles over them sit on a thin ground.
    assert render.BILI_LEAD_FADE < 0.5 and render.BILI_THUMB_FADE < 0.5 < render.BILI_THUMB_TITLE


def test_bilibili_videos_carry_their_uploaders_avatars_beside_the_name_and_the_views(monkeypatch):
    from plugins.daily_pop import render

    row = {"title": "视频", "owner": {"name": "UP", "face": "http://i2.hdslb.com/bfs/face/ab12.jpg"},
           "pic": "http://i0.hdslb.com/bfs/archive/a.jpg", "stat": {"view": 5}}
    video = sources.normalize_bilibili({"data": {"list": [row]}})["videos"][0]
    # The avatar comes over https at the small size the page shows; one with no avatar keeps "".
    assert video["face"] == "https://i2.hdslb.com/bfs/face/ab12.jpg"
    assert sources.safe_image_url(video["face"]) == "https://i2.hdslb.com/bfs/face/ab12.jpg" + sources.BILIBILI_FACE_SIZE
    bare = sources.normalize_bilibili({"data": {"list": [{**row, "owner": {"name": "UP"}}]}})["videos"][0]
    assert not bare["face"] and sources.safe_image_url(bare["face"]) is None

    payload = _payload()
    videos = payload["bilibili"]["data"]["videos"]
    for index, item in enumerate(videos):
        item["face"] = f"https://i2.hdslb.com/bfs/face/{index}.jpg"
    green = Image.new("RGB", (96, 96), (20, 200, 60))
    images = {sources.safe_image_url(item["face"]): green for item in videos[:3]}
    placed = []
    original = render._paste_fit
    monkeypatch.setattr(render, "_paste_fit", lambda canvas, picture, box, **options: placed.append((box, options)) or original(
        canvas, picture, box, **options))

    image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, images)

    left, _top, right, bottom = render.CARDS["bilibili"]
    faces = [box for box, options in placed if options.get("radius") == render.BILI_FACE // 2
             and box[2] - box[0] == render.BILI_FACE and left < box[0] < right]
    # The lead and the two rows whose avatars are at hand show them, round; the fourth goes without.
    assert len(faces) == 3 and all(box[3] <= bottom for box in faces)
    for box in faces:
        assert image.getpixel(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)) == (20, 200, 60)
        assert image.getpixel((box[0], box[1])) != (20, 200, 60)


def test_most_read_rows_draw_their_five_day_reads_only_beside_a_whole_title(monkeypatch):
    from plugins.daily_pop import render

    days = [{"date": f"2026-12-0{day}Z", "views": views} for day, views in ((4, 18), (5, 19), (6, 56180), (7, 341097), (8, 237683))]
    data = sources.normalize_most_read({"mostread": {"date": "2026-12-08Z", "articles": [
        {"normalizedtitle": "短条目", "views": 237683, "view_history": days},
        {"normalizedtitle": "一个长到这张卡片一行放不下的维基百科条目名字", "views": 500, "view_history": days},
        {"normalizedtitle": "无历史", "views": 400},
        {"normalizedtitle": "两天", "views": 300, "view_history": days[:2]}]}})
    assert [row["trend"] for row in data["articles"]] == [[18, 19, 56180, 341097, 237683]] * 2 + [[], []]

    drawn = []
    original = render.sparkline
    monkeypatch.setattr(render, "sparkline", lambda canvas, box, values, dot: drawn.append((box, values)) or
                        original(canvas, box, values, dot))
    payload = _payload()
    payload["wiki"]["data"] = data
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})

    left, _top, right, _bottom = render.CARDS["wiki"]
    # The short titles have the room; the long one keeps its whole line. A row without history draws nothing.
    assert [values for _box, values in drawn] == [[18, 19, 56180, 341097, 237683], [], []]
    assert all(left < box[0] and box[2] <= right - 8 for box, _values in drawn)
    # A kept reading from before the trend was stored still draws.
    for row in data["articles"]:
        row.pop("trend")
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "night"}}, NOW, {})


SPOTIFY = {"chartEntryViewResponses": [
    {"displayChart": {"date": "2026-12-03", "chartMetadata": {"alias": "ALBUM_GLOBAL_WEEKLY"}},
     "entries": [{"chartEntryData": {"currentRank": 1}, "albumMetadata": {"albumName": "An Album"}}]},
    {"displayChart": {"date": "2026-12-03", "chartMetadata": {"alias": "REGIONAL_GLOBAL_WEEKLY"}}, "entries": [
        {"chartEntryData": {"currentRank": 1, "previousRank": 6, "entryStatus": "MOVED_UP"},
         "trackMetadata": {"trackName": "All I Want for Christmas Is You",
                           "displayImageUri": "https://i.scdn.co/image/ab67616d00001e02c086",
                           "artists": [{"name": "Mariah Carey"}]}},
        {"chartEntryData": {"currentRank": 2, "previousRank": -1, "entryStatus": "NEW_ENTRY"},
         "trackMetadata": {"trackName": "Brand New", "displayImageUri": "https://evil.example/x.jpg",
                           "artists": [{"name": "One"}, {"name": "Two"}]}},
        {"chartEntryData": {"currentRank": 3, "previousRank": -1, "entryStatus": "RE_ENTRY"},
         "trackMetadata": {"trackName": "Back Again", "artists": []}},
        {"chartEntryData": {"currentRank": 4, "previousRank": 2, "entryStatus": "MOVED_DOWN"},
         "trackMetadata": {"trackName": "Falling", "artists": [{"name": "Three"}]}},
        {"chartEntryData": {"currentRank": 5}, "trackMetadata": {"trackName": ""}}]}]}


def test_spotifys_weekly_chart_gives_each_song_its_move_since_last_week():
    data = sources.normalize_spotify(SPOTIFY)

    assert (data["chart"], data["day"]) == ("spotify", "2026-12-03")
    assert [(song["name"], song["artist"], song["rank"], song["previous"]) for song in data["songs"]] == [
        ("All I Want for Christmas Is You", "Mariah Carey", 1, 6), ("Brand New", "One, Two", 2, None),
        ("Back Again", "", 3, None), ("Falling", "Three", 4, 2)]
    assert [sources.spotify_move(song) for song in data["songs"]] == [5, "new", None, -2]
    # Covers come only from Spotify's image host.
    assert sources.safe_image_url(data["songs"][0]["artwork"]) == "https://i.scdn.co/image/ab67616d00001e02c086"
    assert sources.safe_image_url(data["songs"][1]["artwork"]) is None
    for empty in ({}, {"chartEntryViewResponses": [SPOTIFY["chartEntryViewResponses"][0]]}):
        with pytest.raises(ValueError):
            sources.normalize_spotify(empty)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_songs_card_takes_turns_between_apple_and_spotify_under_each_ones_logo(monkeypatch, mode):
    from plugins.daily_pop import render

    payload = _payload()
    spotify = sources.normalize_spotify(SPOTIFY)
    apple_turn = NOW.replace(minute=0)
    spotify_turn = NOW.replace(minute=10)
    assert int(apple_turn.timestamp()) // sources.MUSIC_TURN_SECONDS % 2 == 0
    # Without Spotify's chart the card is Apple's on every turn; without Apple's, Spotify's.
    assert sources.music_chart(payload, spotify_turn) is payload["songs"]["data"]
    payload["spotify"] = {"data": spotify, "state": "live"}
    assert sources.music_chart(payload, apple_turn) is payload["songs"]["data"]
    assert sources.music_chart(payload, spotify_turn) is spotify
    assert sources.music_chart({**payload, "songs": {"data": {}}}, apple_turn) is spotify

    requested, texts, moves = [], [], []
    original_logo, original_text, original_move = render._logo, render.PageCanvas.text, render._move_badge
    monkeypatch.setattr(render, "_logo", lambda name, *a: requested.append(name) or original_logo(name, *a))
    monkeypatch.setattr(render.PageCanvas, "text", lambda self, xy, text, *a, **k: (
        texts.append(str(text)), original_text(self, xy, text, *a, **k))[1])
    monkeypatch.setattr(render, "_move_badge", lambda canvas, xy, move, **k: moves.append(move) or
                        original_move(canvas, xy, move, **k))
    image = render_page((800, 480), payload, {"themeMode": mode}, spotify_turn, {})
    assert requested.count("spotify") == 2 and "apple_music" not in requested
    assert {"周榜", "全球 · 截至 12/03", "All I Want for Christmas Is You", "Mariah Carey", "上周 #6"} <= set(texts)
    assert moves[-3:] == [5, "new", None]
    left, top, right, _bottom = render.CARDS["songs"]
    assert image.getpixel(((left + right) // 2, top + 2))[:3] == render.SPOTIFY_GREEN

    requested.clear()
    image = render_page((800, 480), payload, {"themeMode": mode}, apple_turn, {})
    assert "apple_music" in requested and "spotify" not in requested
    assert image.getpixel(((left + right) // 2, top + 2))[:3] == render.BRANDS["songs"]


def test_spotifys_chart_is_kept_through_a_cached_redraw_and_a_failed_refresh(tmp_path, monkeypatch):
    from plugins.daily_pop.daily_pop import DailyPop
    from runtime.refresh_contracts import TaskContext
    import threading
    import time

    monkeypatch.setenv("DAILY_POP_CACHE_DIR", str(tmp_path))
    asked = []

    def fake_get(url, context, **kwargs):
        asked.append(url)
        if "spotify" in url:
            if len([one for one in asked if "spotify" in one]) > 1:
                raise RuntimeError("down")
            return SPOTIFY
        raise RuntimeError("offline")

    monkeypatch.setattr(sources, "_get", fake_get)
    plugin = DailyPop({"id": "daily_pop"})
    context = TaskContext(threading.Event(), time.monotonic() + 30, time.monotonic)
    first = plugin._payload({}, NOW, allow_network=True, context=context)
    assert first["spotify"]["data"]["songs"][0]["rank"] == 1
    assert len([one for one in asked if "spotify" in one]) == 1
    # A cached redraw reads the kept chart; a later failed refresh keeps showing it.
    cached = plugin._payload({}, NOW, allow_network=False, context=context)
    later = plugin._payload({}, NOW + timedelta(days=1), allow_network=True, context=context)
    assert cached["spotify"]["data"] == later["spotify"]["data"] == first["spotify"]["data"]


def test_bilibilis_site_ranking_stands_in_when_popular_fails_but_not_after_a_refusal(monkeypatch):
    from plugins.daily_pop import render
    from utils.http_client import HttpStatusError

    row = {"title": "排行第一", "owner": {"name": "UP"}, "tname": "鬼畜剧场", "stat": {"view": 6066676},
           "pic": "http://i2.hdslb.com/bfs/archive/a.jpg"}
    asked = []

    def answers(popular):
        def fake_get(url, context, **kwargs):
            asked.append((url, kwargs.get("headers")))
            if url == sources.BILIBILI_URL:
                if isinstance(popular, Exception):
                    raise popular
                return popular
            return {"code": 0, "data": {"list": [row] * 100}}
        return fake_get

    # A working popular list is the only request.
    monkeypatch.setattr(sources, "_get", answers({"data": {"list": [dict(row, title="热门第一")]}}))
    data = sources.fetch_bilibili(None)
    assert data["videos"][0]["title"] == "热门第一" and "chart" not in data and len(asked) == 1
    # A failed one (a transport error, or an answer without its list) asks the ranking once.
    for failure in (RuntimeError("timeout"), {"code": -352, "message": "风控"}):
        asked.clear()
        monkeypatch.setattr(sources, "_get", answers(failure))
        data = sources.fetch_bilibili(None)
        assert [url for url, _headers in asked] == [sources.BILIBILI_URL, sources.BILIBILI_RANKING_URL]
        assert asked[1][1] == {"Referer": "https://www.bilibili.com/"}
        assert (data["chart"], data["videos"][0]["title"], len(data["videos"])) == ("ranking", "排行第一", sources.MAX_VIDEOS)
    # Bilibili's refusal is not answered with a second request.
    asked.clear()
    monkeypatch.setattr(sources, "_get", answers(HttpStatusError("GET", sources.BILIBILI_URL, 412)))
    with pytest.raises(HttpStatusError):
        sources.fetch_bilibili(None)
    assert len(asked) == 1

    # The card names the list it shows.
    texts = []
    original = render.PageCanvas.text
    monkeypatch.setattr(render.PageCanvas, "text", lambda self, xy, text, *a, **k: (
        texts.append(str(text)), original(self, xy, text, *a, **k))[1])
    payload = _payload()
    render_page((800, 480), payload, {"themeMode": "day"}, NOW, {})
    assert "热门推荐 TOP 6" in texts and "全站排行 TOP 6" not in texts
    payload["bilibili"]["data"]["chart"] = "ranking"
    render_page((800, 480), payload, {"themeMode": "day"}, NOW, {})
    assert "全站排行 TOP 6" in texts


def test_the_earth_card_names_the_antimeridian_and_southern_africa():
    assert sources.facing(0, -175) == sources.facing(0, 175) == "太平洋上空"
    assert sources.facing(-23, 37) == "非洲上空" and sources.facing(-23, -10) == "大西洋上空"
    assert sources.facing(5, 37) == "非洲与欧洲上空" and sources.facing(20, -90) == "美洲上空"


@pytest.mark.parametrize("name, key, field, own, stand_in", [
    ("songs", "songs", "name", "apple_music", "itunes"), ("bilibili", "videos", "title", None, "ranking")])
def test_a_stand_in_charts_ranks_are_never_compared_with_the_charts_own(tmp_path, monkeypatch, name, key, field, own,
                                                                        stand_in):
    monkeypatch.setenv("DAILY_POP_CACHE_DIR", str(tmp_path))
    plugin, history = DailyPop({"id": "daily_pop"}), {}

    def read(titles, chart):
        data = {key: [{field: title} for title in titles], **({"chart": chart} if chart else {})}
        plugin._roll_history(history, name, {"state": "live", "data": data, "fetched_at": NOW.isoformat()}, key)
        return [row[field] for row in history[name].get("previous") or []]

    assert read("ABC", own) == [] and read("BAC", own) == ["A", "B", "C"]
    assert read("XYA", stand_in) == [] and read("YXA", stand_in) == ["X", "Y", "A"]
    assert read("ABC", own) == []
