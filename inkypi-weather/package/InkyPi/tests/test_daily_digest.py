import json
import sys
import threading
import time
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.daily_digest import daily_digest, render, sources  # noqa: E402
from plugins.daily_digest.daily_digest import DailyDigest  # noqa: E402
from runtime.refresh_contracts import TaskCancelled, TaskContext  # noqa: E402

NOW = datetime(2026, 11, 2, 16, 30, tzinfo=sources.PACIFIC)
LRM = chr(0x200E)

COVER = "http://p2.music.126.net/ucdEaYKU_dL0U2ae-wSRCQ==/109951174184824841.jpg"
SOARING = {"code": 200, "playlist": {"id": 19723756, "name": "飙升榜", "updateTime": 1793666229302, "tracks": [
    {"id": 306675, "name": "明年依然好时节", "ar": [{"name": "许飞"}], "al": {"picUrl": COVER}},
    {"id": 3448738711, "name": "无 意", "ar": [{"name": "加木"}, {"name": "Demxntia"}],
     "al": {"picUrl": "https://evil.example/cover.jpg"}},
    {"id": 3451003254, "name": "宝船", "ar": [{"name": "DOUDOU"}], "al": {}},
    {"id": 1, "name": "第四首", "ar": [], "al": {"picUrl": COVER}},
]}}
POSTER = "https://img9.doubanio.com/view/photo/m_ratio_poster/public/p2935834896.jpg"
SHOWING = {"subject_collection_items": [
    {"title": "生日快乐", "rating": {"value": 8.9}, "year": "2025", "card_subtitle": "2025 / 埃及 / 剧情 / 萨拉 / 朵哈",
     "cover": {"url": POSTER}},
    {"title": f"神探之痕迹{LRM}", "rating": {"value": 6.7}, "year": "2026",
     "card_subtitle": "2026 / 中国大陆 中国香港 / 犯罪 惊悚 悬疑 / 陈思诚 / 张译",
     "pic": {"normal": "https://evil.example/poster.jpg"}},
    {"title": "三星堆：未来往事", "rating": None, "year": "2026", "card_subtitle": "2026 / 中国大陆 / 科幻 动画 / 越明"},
]}
RSS = """<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>纽约时报中文网</title>
<item><title><![CDATA[较早的一条]]></title><pubDate>Mon, 02 Nov 2026 08:00:00 +0800</pubDate></item>
<item><title><![CDATA[人工智能时代，美中关系将迎来重大变革]]></title><pubDate>Tue, 03 Nov 2026 07:27:48 +0800</pubDate></item>
<item><title><![CDATA[较早的一条]]></title><pubDate>Mon, 02 Nov 2026 07:00:00 +0800</pubDate></item>
</channel></rss>""".encode("utf-8")
RDF = """<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/"
 xmlns:dc="http://purl.org/dc/elements/1.1/">
 <channel rdf:about="https://rss.dw.com/rdf/rss-chi-all"><title>DW</title><link>https://www.dw.com/zh/</link></channel>
 <item rdf:about="https://www.dw.com/zh/a-1"><title>德國總理與美國國會</title><link>https://www.dw.com/zh/a-1</link>
  <dc:date>2026-11-02T15:45:00Z</dc:date></item>
</rdf:RDF>""".encode("utf-8")
WEBB_PAGE = """<div class="row news-list"><div class="col-lg-4"><a href="/images/potm2610a/">
<div class="news-image"><img src="https://cdn.esawebb.org/archives/images/thumb350x/potm2610a.jpg"></div>
<div class="news-title h6 text-capitalize text-primary mx-3 mt-2 fw-bold" style="height: 40px;">Stars brewing in a nebulous cauldron
</div><div class="news-teaser-potm small"><strong>22 October 2026</strong><br>In this Picture of the Month</div></a></div>
<div class="col-lg-4"><a href="/images/potm2609a/"><div class="news-title h6">Galaxies in a cosmic house of mirrors</div>
<strong>29 September 2026</strong></a></div></div>"""
HUBBLE_PAGE = """<a href="/images/potm2609a/"><div class="news-wrapper"><img class="img-responsive" alt="x">
<div class="news-title">A galaxy spinning out of sync</div><div class="news-teaser"><strong>18 September 2026</strong>:
Though the spiral galaxy</div></div></a>"""


def _context(seconds=30):
    return TaskContext(threading.Event(), time.monotonic() + seconds, time.monotonic)


def test_a_poem_reads_in_simplified_chinese_with_its_work_and_poet():
    poem = sources.normalize_poem({"hitokoto": " 對岸流莺闲不住，\n長歌戴月到江東。", "from": "浪淘沙·飞云湖月夜",
                                   "from_who": "徐清", "uuid": "u-1"})

    assert poem == {"text": "对岸流莺闲不住，长歌戴月到江东。", "work": "浪淘沙·飞云湖月夜", "author": "徐清", "id": "u-1"}
    assert render.poem_credit(poem) == "—— 徐清《浪淘沙·飞云湖月夜》"
    anonymous = sources.normalize_poem({"hitokoto": "执子之手，与子偕老。", "from": "击鼓", "from_who": "佚名"})
    assert anonymous["author"] == "" and render.poem_credit(anonymous) == "—— 《击鼓》"
    with pytest.raises(ValueError):
        sources.normalize_poem({"hitokoto": "  "})


def test_a_netease_chart_keeps_its_top_three_with_their_album_covers():
    chart = sources.normalize_chart(SOARING, 19723756)

    assert (chart["id"], chart["name"]) == (19723756, "飙升榜")
    assert chart["updated"].startswith("2026-11-03T")
    # Covers come over https at their 200 px size; one off NetEase's image CDN is dropped, the song kept.
    # Without trackIds the chart keeps no record of its last edition, so no song carries a move.
    blank = {"album": "", "published": "", "seconds": None}
    assert chart["tracks"] == [
        {"title": "明年依然好时节", "artist": "许飞",
         "cover": "https://p2.music.126.net/ucdEaYKU_dL0U2ae-wSRCQ==/109951174184824841.jpg?param=200y200", **blank},
        {"title": "无 意", "artist": "加木/Demxntia", "cover": None, **blank},
        {"title": "宝船", "artist": "DOUDOU", "cover": None, **blank}]
    assert sources.safe_music_image("https://p1.music.126.net.evil.example/x.jpg") is None
    with pytest.raises(ValueError):
        sources.normalize_chart({"code": 200, "playlist": {"tracks": []}}, 19723756)


def test_a_chart_song_carries_its_album_release_length_and_move():
    hot = {"code": 200, "playlist": {"id": 3778678, "name": "热歌榜", "tracks": [
        {"id": 11, "name": "Hong Kong (feat. 王菲季候风)", "ar": [{"name": "The Weeknd"}],
         "al": {"name": "Hong Kong (feat. 王菲季候风)"}, "dt": 216993, "publishTime": 1793376000000},
        {"id": 12, "name": "我不难过", "ar": [{"name": "孙燕姿"}], "al": {"name": "未完成"}, "dt": 320000,
         "publishTime": 1042128000000},
        {"id": 13, "name": "海屿你", "ar": [{"name": "马也_Crabbit"}], "al": {"name": "海屿你"}, "dt": 295000,
         "publishTime": 1660924800000},
        {"id": 14, "name": "无 意", "ar": [], "al": {"name": "无 意"}, "dt": 176000, "publishTime": 0},
    ], "trackIds": [{"id": 11, "lr": 2}, {"id": 12, "lr": 1}, {"id": 13}, {"id": 14, "lr": 3}]}}
    soaring = {"code": 200, "playlist": {"tracks": SOARING["playlist"]["tracks"][:2],
                                         "trackIds": [{"id": 306675, "lr": 18, "ratio": 446}, {"id": 3448738711}]}}

    tracks = sources.normalize_chart(hot, 3778678)["tracks"]
    # NetEase's last ranks count from 0; a song without one is new to the chart. Release days are
    # Beijing's; a publishTime of 0 means NetEase does not know.
    assert [(track["last_rank"], track["soaring"]) for track in tracks] == [(3, None), (2, None), (None, None)]
    assert [(track["album"], track["published"], track["seconds"]) for track in tracks] == [
        ("Hong Kong (feat. 王菲季候风)", "2026-10-31", 216), ("未完成", "2003-01-10", 320),
        ("海屿你", "2022-08-20", 295)]
    assert [render.song_move(track, rank) for rank, track in enumerate(tracks, 1)] == [
        ("up", "2"), None, ("new", "NEW")]
    assert render.song_move({**tracks[1], "last_rank": 1}, 2) == ("down", "1")
    # The soaring chart reads its rise in plays instead of its places.
    moved = sources.normalize_chart(soaring, 19723756)["tracks"]
    assert [render.song_move(track, rank) for rank, track in enumerate(moved, 1)] == [("up", "446%"), ("new", "NEW")]
    # A chart cached before the moves were read shows none.
    assert render.song_move({"title": "x"}, 1) is None

    # The album when the song is not its own single, else its release (the day while it is new).
    assert [render.song_note(track, NOW) for track in tracks] == [
        "10.31 发行 · 3:36", "《未完成》 · 5:20", "2022 发行 · 4:55"]
    assert render.song_note({"title": "x", "seconds": 61}, NOW) == "1:01"
    assert render.song_note({"title": "x"}, NOW) == ""


def test_the_charts_take_turns_by_the_hour_and_a_failed_one_gives_way():
    soaring = {"data": sources.normalize_chart(SOARING, 19723756)}
    new = {"data": {**soaring["data"], "id": 3779629, "name": "新歌榜"}}
    music = {19723756: soaring, 3779629: new, 2884035: {"data": {}}, 3778678: {"data": {}}}

    assert [render.music_chart(music, NOW.replace(hour=hour))["name"] for hour in (16, 17, 18)] == [
        "飙升榜", "新歌榜", "飙升榜"]
    assert render.music_chart({}, NOW) is None


def test_netease_reads_each_chart_cut_to_three_songs(monkeypatch):
    seen = {}

    class Client:
        def request_json(self, method, url, **kwargs):
            seen.update(url=url, **kwargs)
            return SimpleNamespace(data=SOARING)

    monkeypatch.setattr(sources, "get_http_client", Client)

    assert len(sources.fetch_chart(19723756, _context())["tracks"]) == 3
    assert seen["url"] == "https://music.163.com/api/v6/playlist/detail"
    assert seen["params"] == {"id": 19723756, "n": 3, "s": 0}


def test_douban_reads_ratings_regions_and_genres_without_format_marks():
    items = sources.normalize_douban(SHOWING)["items"]

    assert items[0] == {"title": "生日快乐", "rating": 8.9, "year": "2025", "region": "埃及", "genres": ["剧情"],
                        "poster": "https://img9.doubanio.com/view/photo/s_ratio_poster/public/p2935834896.jpg"}
    assert items[1]["title"] == "神探之痕迹" and items[1]["region"] == "中国大陆" and items[1]["genres"] == ["犯罪", "惊悚"]
    assert items[2]["rating"] is None
    # A poster off Douban's image CDN, or none at all, leaves the title without one.
    assert items[1]["poster"] is None and items[2]["poster"] is None
    with pytest.raises(ValueError):
        sources.normalize_douban({"subject_collection_items": []})


def test_douban_asks_with_its_mobile_page_as_referer(monkeypatch):
    seen = {}

    class Client:
        def request_json(self, method, url, **kwargs):
            seen.update(url=url, **kwargs)
            return SimpleNamespace(data=SHOWING)

    monkeypatch.setattr(sources, "get_http_client", Client)

    assert sources.fetch_douban("us_tv", _context())["items"]
    assert seen["url"].endswith("/subject_collection/tv_american/items")
    assert seen["headers"]["Referer"] == "https://m.douban.com/movie/"
    assert seen["params"] == {"start": 0, "count": 10}


def test_nyt_retries_transport_once_in_the_same_feed_budget(monkeypatch):
    context = TaskContext.never_cancelled(deadline_monotonic=8, clock=lambda: 0)
    attempts = []

    class Client:
        def request_bytes(self, method, url, **kwargs):
            attempts.append((url, kwargs["context"]))
            if len(attempts) == 1:
                raise sources.HttpClientError("connection interrupted")
            return SimpleNamespace(data=RSS)

    monkeypatch.setattr(sources, "get_http_client", Client)
    monkeypatch.setattr(sources, "create_single_attempt_http_client", lambda: nullcontext(Client()))
    assert sources.fetch_news("nyt", context) == sources.normalize_news(RSS)
    assert attempts == [(sources.NEWS_FEEDS["nyt"], context)] * 2


@pytest.mark.parametrize("feed,remaining,status", [("dw", 8, None), ("nyt", 1, None), ("nyt", 8, 429)])
def test_news_does_not_repeat_other_feeds_late_failures_or_http_rejections(monkeypatch, feed, remaining, status):
    from utils.http_client import HttpStatusError

    context = TaskContext.never_cancelled(deadline_monotonic=remaining, clock=lambda: 0)

    class Client:
        def request_bytes(self, method, url, **kwargs):
            if status:
                raise HttpStatusError(method, url, status)
            raise sources.HttpClientError("connection interrupted")

    monkeypatch.setattr(sources, "get_http_client", Client)
    monkeypatch.setattr(sources, "create_single_attempt_http_client", lambda: pytest.fail("unexpected retry"))
    with pytest.raises(sources.HttpClientError):
        sources.fetch_news(feed, context)


def test_headlines_come_newest_first_once_each_from_rss_and_rdf():
    nyt = sources.normalize_news(RSS)["items"]
    dw = sources.normalize_news(RDF)["items"]

    assert [item["title"] for item in nyt] == ["人工智能时代，美中关系将迎来重大变革", "较早的一条"]
    assert nyt[0]["time"].startswith("2026-11-02T23:27:48")
    assert dw == [{"title": "德国总理与美国国会", "time": "2026-11-02T15:45:00+00:00",  # in Simplified Chinese
                   "link": "https://www.dw.com/zh/a-1", "image": None}]
    with pytest.raises(ValueError):
        sources.normalize_news(b"<rss><channel></channel></rss>")


def test_the_pictures_of_the_month_come_from_either_sites_page_and_take_turns():
    webb = sources.normalize_space(WEBB_PAGE, "webb")
    hubble = sources.normalize_space(HUBBLE_PAGE, "hubble")

    assert webb["items"][0] == {"title": "Stars brewing in a nebulous cauldron", "code": "potm2610a", "time": "2026-10-22",
                                "image": "https://cdn.esawebb.org/archives/images/thumb700x/potm2610a.jpg"}
    assert [item["code"] for item in webb["items"]] == ["potm2610a", "potm2609a"]
    assert hubble["items"][0]["image"] == "https://cdn.esahubble.org/archives/images/thumb700x/potm2609a.jpg"
    assert hubble["items"][0]["time"] == "2026-09-18"
    even, odd = date(2026, 11, 2), date(2026, 11, 3)
    assert {even.toordinal() % 2, odd.toordinal() % 2} == {0, 1}
    picks = {sources.space_pick(webb, hubble, day)[0] for day in (even, odd)}
    assert picks == {"webb", "hubble"}
    # One whose page failed gives way to the other.
    assert sources.space_pick({}, hubble, even)[0] == "hubble" and sources.space_pick(webb, None, odd)[0] == "webb"
    assert sources.space_pick({}, {}, even) == (None, None)
    assert sources.safe_space_image("https://evil.example/x.jpg") is None
    with pytest.raises(ValueError):
        sources.normalize_space("<html></html>", "webb")


def test_wordle_is_yesterdays_answer_never_todays(monkeypatch):
    late = datetime(2026, 11, 2, 23, 59, tzinfo=sources.PACIFIC)
    assert sources.wordle_day(late) == "2026-11-01"
    assert sources.wordle_day(datetime(2026, 11, 3, 0, 1, tzinfo=sources.PACIFIC)) == "2026-11-02"
    asked = []

    class Client:
        def request_json(self, method, url, **kwargs):
            asked.append(url)
            return SimpleNamespace(data={"solution": "viper", "print_date": "2026-11-01", "days_since_launch": 1961})

    monkeypatch.setattr(sources, "get_http_client", Client)

    assert sources.fetch_wordle("2026-11-01", _context()) == {"day": "2026-11-01", "solution": "VIPER", "number": 1961}
    assert asked == ["https://www.nytimes.com/svc/wordle/v2/2026-11-01.json"]
    with pytest.raises(ValueError):
        sources.fetch_wordle("../today", _context())
    # An answer for another day than the one asked for is refused.
    with pytest.raises(ValueError):
        sources.normalize_wordle({"solution": "viper", "print_date": "2026-11-02"}, "2026-11-01")


def _fake_fetchers(monkeypatch, failing=()):
    calls = []

    def fake(name, value):
        def fetch(*args):
            calls.append(name)
            if name in failing:
                raise RuntimeError(f"{name} is down")
            return value
        return fetch

    news = {"items": [{"title": "头条", "time": "2026-11-02T22:00:00+00:00"}]}
    monkeypatch.setattr(sources, "fetch_poem", fake("poem", {"text": "水是眼波横，山是眉峰聚。", "work": "卜算子", "author": "王观"}))
    monkeypatch.setattr(sources, "fetch_news", fake("news", news))
    monkeypatch.setattr(sources, "fetch_chart", lambda chart_id, ctx: fake("chart", {
        **sources.normalize_chart(SOARING, 19723756), "id": chart_id, "name": sources.NETEASE_CHARTS[chart_id]})())
    monkeypatch.setattr(sources, "fetch_billboard", fake("chart", sources.normalize_billboard(BILLBOARD)))
    monkeypatch.setattr(sources, "fetch_douban", fake("douban", sources.normalize_douban(SHOWING)))
    monkeypatch.setattr(sources, "fetch_space", lambda name, ctx: fake("space", sources.normalize_space(
        WEBB_PAGE if name == "webb" else HUBBLE_PAGE, name))())
    monkeypatch.setattr(sources, "fetch_wordle", fake("wordle", {"day": "2026-11-01", "solution": "VIPER", "number": 1961}))
    monkeypatch.setattr(sources, "fetch_xkcd", fake("xkcd", {"kind": "xkcd", "num": 3323, "title": "Meteor Fear",
                                                             "image": "https://imgs.xkcd.com/comics/meteor_fear.png"}))
    return calls


def test_slow_news_and_optional_feeds_preserve_the_page_budget(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("DAILY_DIGEST_CACHE_DIR", str(tmp_path))
    _fake_fetchers(monkeypatch, failing={"space"})
    clock = [0.0]
    parent = TaskContext.never_cancelled(deadline_monotonic=32, clock=lambda: clock[0])
    news = sources.fetch_news

    def timeout(ctx):
        clock[0] = ctx.deadline_monotonic
        ctx.raise_if_cancelled()

    monkeypatch.setattr(sources, "fetch_news", lambda name, ctx: timeout(ctx) if name == "dw" else news(name, ctx))
    monkeypatch.setattr(sources, "fetch_billboard", timeout)
    monkeypatch.setattr(sources, "fetch_xkcd", timeout)
    caplog.set_level("INFO")
    payload = DailyDigest({"id": "daily_digest"})._payload({}, NOW, allow_network=True, context=parent)
    assert payload["news"]["dw"]["state"] == "unavailable"
    assert any(item["state"] == "live" for item in payload["news"].values())
    assert payload["showing"]["state"] == "live" and payload["wordle"]["data"]["solution"] == "VIPER"
    assert payload["music"][sources.BILLBOARD_ID]["error"] == "source_deadline"
    assert payload["xkcd"]["error"] in {"deadline_budget", "source_deadline"}
    assert parent.remaining_seconds() >= 4
    assert "group=news" in caplog.text and "group=space" in caplog.text
    with render.render_page((800, 480), payload, {}, NOW, {}) as image:
        assert image.size == (800, 480)


def test_a_failing_source_only_loses_its_own_part(monkeypatch, tmp_path):
    monkeypatch.setenv("DAILY_DIGEST_CACHE_DIR", str(tmp_path))
    _fake_fetchers(monkeypatch, failing={"wordle", "chart"})

    payload = DailyDigest({"id": "daily_digest"})._payload({}, NOW, allow_network=True, context=_context())

    assert payload["wordle"]["state"] == "unavailable"
    assert {result["state"] for result in payload["music"].values()} == {"unavailable"}
    assert payload["showing"]["state"] == "live" and payload["news"]["dw"]["state"] == "live"
    drawn = []
    monkeypatch.setattr(render, "_wordle_tile", lambda *args: drawn.append("wordle"))
    monkeypatch.setattr(render, "_music_panel", lambda *args: drawn.append("music"))
    monkeypatch.setattr(render, "_douban_panel", lambda canvas, night, box, items, title, images: drawn.append(title))
    page = render.render_page((800, 480), payload, {}, NOW, {})
    assert page.size == (800, 480)
    # Wordle and the chart are left out; the rest close up.
    assert drawn == ["正在热映", "热门美剧"]


def test_nyt_outage_preserves_the_original_timestamp_and_usable_limit(monkeypatch, tmp_path):
    monkeypatch.setenv("DAILY_DIGEST_CACHE_DIR", str(tmp_path))
    fetch_news = sources.fetch_news
    _fake_fetchers(monkeypatch)
    plugin = DailyDigest({"id": "daily_digest"})
    initial = plugin._payload({}, NOW, allow_network=True, context=_context())["news"]["nyt"]
    other_news = sources.fetch_news
    attempts = []

    class Offline:
        def request_bytes(self, method, url, **kwargs):
            attempts.append(url)
            raise sources.HttpClientError("connection interrupted")

    monkeypatch.setattr(sources, "get_http_client", Offline)
    monkeypatch.setattr(sources, "create_single_attempt_http_client", lambda: nullcontext(Offline()))
    monkeypatch.setattr(sources, "fetch_news", lambda name, ctx:
                        fetch_news(name, ctx) if name == "nyt" else other_news(name, ctx))
    later = plugin._payload({}, NOW.replace(hour=20), allow_network=True, context=_context())["news"]
    assert attempts == [sources.NEWS_FEEDS["nyt"]] * 2
    assert later["nyt"]["state"] == "stale_cache" and later["dw"]["state"] == "live"
    assert later["nyt"]["fetched_at"] == initial["fetched_at"]
    # A day and a half into the outage its headlines still stand in; after two days they are gone.
    kept = plugin._payload({}, NOW + timedelta(hours=36), allow_network=True, context=_context())["news"]["nyt"]
    assert kept["state"] == "stale_cache" and kept["fetched_at"] == initial["fetched_at"]
    expired = plugin._payload({}, NOW + timedelta(hours=49), allow_network=True, context=_context())["news"]
    assert expired["nyt"]["state"] == "unavailable" and not expired["nyt"]["data"]


def test_a_cache_only_redraw_never_touches_the_network(monkeypatch, tmp_path):
    monkeypatch.setenv("DAILY_DIGEST_CACHE_DIR", str(tmp_path))
    calls = _fake_fetchers(monkeypatch)
    plugin = DailyDigest({"id": "daily_digest"})
    plugin._payload({}, NOW, allow_network=True, context=_context())
    calls.clear()

    later = plugin._payload({}, NOW.replace(hour=20), allow_network=False, context=_context())

    assert calls == []
    assert later["news"]["nyt"]["state"] == "stale_cache"  # past its hour, still shown
    assert later["showing"]["state"] == "fresh_cache"


class _PictureClient:
    def __init__(self):
        self.urls = []

    def request_bytes(self, method, url, **kwargs):
        self.urls.append(url)
        buffer = BytesIO()
        Image.new("RGB", (512, 512), (200, 120, 30)).save(buffer, format="JPEG")
        return SimpleNamespace(data=buffer.getvalue())


def test_the_sun_is_fetched_once_a_slot_and_an_earlier_copy_stands_in(monkeypatch, tmp_path):
    monkeypatch.setenv("DAILY_DIGEST_CACHE_DIR", str(tmp_path))
    client = _PictureClient()
    monkeypatch.setattr(daily_digest, "get_http_client", lambda: client)
    plugin = DailyDigest({"id": "daily_digest"})
    options = {"http": client, "context": _context(), "user_agent": sources.USER_AGENT}
    epoch = 1793665800 + 60

    picture, slot = plugin._sun(epoch, allow_network=True, context=options["context"], options=options)
    assert picture is not None and slot == 1793665800
    assert client.urls == [sources.sun_url(1793665800)]
    # Half an hour on, a redraw without the network keeps the earlier slot's sun.
    picture, slot = plugin._sun(epoch + 1800, allow_network=False, context=options["context"], options=options)
    assert slot == 1793665800 and len(client.urls) == 1
    # Past SUN_USABLE_SLOTS the sun is left out.
    late = epoch + daily_digest.SUN_SLOT_SECONDS * daily_digest.SUN_USABLE_SLOTS
    assert plugin._sun(late, allow_network=False, context=options["context"], options=options) == (None, None)
    assert sources.safe_sun_image("https://example.com/latest_512_0193.jpg") is None


class _HeaderClient(_PictureClient):
    def __init__(self):
        super().__init__()
        self.headers = {}

    def request_bytes(self, method, url, **kwargs):
        self.headers[url] = kwargs.get("headers") or {}
        return super().request_bytes(method, url, **kwargs)


def test_the_foot_fetches_covers_and_posters_douban_with_its_referer(monkeypatch, tmp_path):
    monkeypatch.setenv("DAILY_DIGEST_CACHE_DIR", str(tmp_path))
    client = _HeaderClient()
    plugin = DailyDigest({"id": "daily_digest"})
    chart = sources.normalize_chart(SOARING, 19723756)
    payload = {"music": {19723756: {"data": chart}}, "showing": {"data": sources.normalize_douban(SHOWING)},
               "us_tv": {"data": {}}}
    options = {"http": client, "context": _context(), "user_agent": sources.USER_AGENT}

    art = plugin._art(payload, NOW, allow_network=True, options=options)

    cover, poster = chart["tracks"][0]["cover"], sources.douban_poster(POSTER)
    assert set(art) == {cover, poster} and client.urls == [cover, poster]
    assert client.headers[poster]["Referer"] == "https://m.douban.com/movie/"
    assert "Referer" not in client.headers[cover]
    # A redraw without the network finds them cached.
    assert set(plugin._art(payload, NOW, allow_network=False, options=options)) == {cover, poster}
    assert len(client.urls) == 2


def test_posters_cancel_closes_sun_and_covers_already_collected(monkeypatch, tmp_path):
    monkeypatch.setenv("DAILY_DIGEST_CACHE_DIR", str(tmp_path))
    plugin = DailyDigest({"id": "daily_digest"})
    sun, cover = Image.new("RGB", (8, 8)), Image.new("RGB", (8, 8))
    monkeypatch.setattr(plugin, "_sun", lambda *_a, **_kw: (sun, NOW.timestamp()))
    monkeypatch.setattr(sources, "space_pick", lambda *_a: ("", None))

    def fetch(*_a, **kw):
        if kw.get("headers"):
            raise TaskCancelled("stop after covers")
        return {"cover": cover}

    monkeypatch.setattr(daily_digest, "load_thumbnails", fetch)
    with pytest.raises(TaskCancelled):
        plugin._images(dict(_full_payload(), webb={}, hubble={}), NOW, NOW.timestamp(),
                       allow_network=True, context=_context())
    for picture in (sun, cover):
        with pytest.raises(ValueError, match="closed"):
            picture.getpixel((0, 0))


def _full_payload():
    news = {name: {"data": {"items": [
        {"title": f"{label}的第{index}条新闻标题，写得相当长以便测试换行与省略号的处理是否越界", "time": "2026-11-02T22:00:00+00:00"}
        for index in range(1, 7)]}} for name, label in (("dw", "德国之声"), ("nyt", "纽约时报"), ("sspai", "少数派"))}
    long_douban = {"items": [{"title": "一部名字非常非常长的电影：续集之再续集之终章", "rating": 9.1, "year": "2026",
                              "region": "中国大陆", "genres": ["剧情", "历史"]}] * 3}
    return {
        "poem": {"data": {"text": "对岸流莺闲不住，长歌戴月到江东，还要再长一点看看会不会越过日期", "work": "浪淘沙·飞云湖月夜·加长的出处名字",
                          "author": "徐清"}},
        "news": news,
        "music": {19723756: {"data": sources.normalize_chart(SOARING, 19723756)}},
        "showing": {"data": long_douban},
        "us_tv": {"data": sources.normalize_douban(SHOWING)},
        "wordle": {"data": {"day": "2026-11-01", "solution": "VIPER", "number": 1961}},
        "space": {"name": "webb", "title": "Stars brewing in a nebulous cauldron and a much longer title than usual",
                  "image": "https://cdn.esawebb.org/archives/images/thumb700x/potm2610a.jpg", "time": "2026-10-22"},
        "sun_slot": 1793665800,
    }


COVER_URL = "https://p2.music.126.net/ucdEaYKU_dL0U2ae-wSRCQ==/109951174184824841.jpg?param=200y200"
POSTER_URL = "https://img9.doubanio.com/view/photo/s_ratio_poster/public/p2935834896.jpg"


def _images():
    return {"space": Image.new("RGB", (700, 500), (30, 40, 90)), "sun": Image.new("RGB", (320, 320), (200, 120, 30)),
            COVER_URL: Image.new("RGB", (160, 160), (10, 200, 220)), POSTER_URL: Image.new("RGB", (160, 240), (240, 0, 160))}


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_page_draws_every_part_by_day_and_night(mode):
    page = render.render_page((800, 480), _full_payload(), {"themeMode": mode}, NOW, _images())

    assert page.size == (800, 480)
    # The month's picture fills its column from the header's rule to the page's margin, with no soft edge.
    left, top, right = render.DIVIDER + 2, render.HEADER_RULE + 3, render.RIGHT
    for point in ((left, top), (right, top), (left, top + 80), (right, top + 80), ((left + right) // 2, top + 40)):
        assert page.getpixel(point) == (30, 40, 90), point
    # The foot shows the album cover and the poster big enough to make out, with no frame round them.
    cover = sum(1 for pixel in page.crop(render.MEDIA).get_flattened_data() if pixel == (10, 200, 220))
    poster = sum(1 for pixel in page.crop(render.MEDIA).get_flattened_data() if pixel == (240, 0, 160))
    assert cover > 60 * 60 and poster > 55 * 85
    assert render.render_page((400, 240), _full_payload(), {"themeMode": mode}, NOW, _images()).size == (400, 240)


def test_a_missing_picture_keeps_its_song_or_title(monkeypatch):
    shown = []
    original = render.PageCanvas.text

    def text(self, xy, value, *args, **kwargs):
        shown.append(value)
        return original(self, xy, value, *args, **kwargs)

    monkeypatch.setattr(render.PageCanvas, "text", text)
    ratings = []
    original_rating = render._rating_mark
    monkeypatch.setattr(render, "_rating_mark", lambda canvas, right, bottom, rating: (
        ratings.append(rating), original_rating(canvas, right, bottom, rating)))
    images = {key: picture for key, picture in _images().items() if key not in (COVER_URL, POSTER_URL)}

    render.render_page((800, 480), _full_payload(), {}, NOW, images)

    assert "明年依然好时节" in shown and "生日快乐" in shown and 8.9 in ratings


@pytest.mark.parametrize("mode", ["day", "night"])
def test_media_ranks_are_inside_the_covers_and_posters(monkeypatch, mode):
    artwork, ranks = [], []
    original_artwork, original_rank = render._artwork, render._rank

    def art(canvas, picture, box):
        artwork.append(box)
        return original_artwork(canvas, picture, box)

    def rank_mark(canvas, x, y, rank):
        ranks.append((x, y, rank))
        return original_rank(canvas, x, y, rank)

    monkeypatch.setattr(render, "_artwork", art)
    monkeypatch.setattr(render, "_rank", rank_mark)
    page = render.render_page((800, 480), _full_payload(), {"themeMode": mode}, NOW, _images())
    assert len(ranks) == len(artwork) >= 6
    for (x, y, rank), (left, top, right, bottom) in zip(ranks, artwork):
        assert left <= x and top <= y and 1 <= rank <= 3
        assert x < (left + right) / 2 and y < (top + bottom) / 2
        corner = page.crop((round(left) + 4, round(top) + 4, round(left) + 12, round(top) + 12))
        assert len(set(corner.get_flattened_data())) > 1


@pytest.mark.parametrize("mode", ["day", "night"])
def test_a_posters_rating_sits_on_the_picture_without_a_plate(monkeypatch, mode):
    placed = []
    original = render._rating_mark
    monkeypatch.setattr(render, "_rating_mark", lambda canvas, right, bottom, rating: (
        placed.append((right, bottom)), original(canvas, right, bottom, rating)))
    payload = _full_payload()
    payload["showing"] = {"data": sources.normalize_douban(SHOWING)}

    page = render.render_page((800, 480), payload, {"themeMode": mode}, NOW, _images())

    right, bottom = placed[0]
    # Left of the star the poster shows through where the old ink chip stood; the score is white,
    # haloed in dark ink.
    assert page.getpixel((round(right) - 44, round(bottom) - 6)) == (240, 0, 160)
    corner = page.crop((round(right) - 40, round(bottom) - 18, round(right), round(bottom))).convert("RGB")
    colours = set(corner.get_flattened_data())
    assert (255, 255, 255) in colours and render.RATING_HALO_INK in colours


@pytest.mark.parametrize("mode", ["day", "night"])
def test_no_text_runs_past_its_part_or_the_page(monkeypatch, mode):
    records, current = [], {"box": None}
    original_text = render.PageCanvas.text

    def within(name, box_at):
        original = getattr(render, name)

        def part(*args):
            before, current["box"] = current["box"], args[box_at]
            result = original(*args)
            current["box"] = before
            return result

        monkeypatch.setattr(render, name, part)

    for name, box_at in {"_news": 2, "_sky": 2, "_space": 2, "_wordle_tile": 2, "_music_panel": 2, "_douban_panel": 2}.items():
        within(name, box_at)

    def text(self, xy, value, size=14, color="ink", *, width=None, bold=True, anchor="la", stroke=None):
        shown = self.fit(value, size, width, bold)
        if shown:
            records.append((current["box"], self.draw.textbbox(xy, shown, font=self.font(size, bold), anchor=anchor), shown))
        return original_text(self, xy, value, size, color, width=width, bold=bold, anchor=anchor, stroke=stroke)

    monkeypatch.setattr(render.PageCanvas, "text", text)

    render.render_page((800, 480), _full_payload(), {"themeMode": mode}, NOW, _images())

    assert len(records) > 35
    for box, (left, top, right, bottom), shown in records:
        assert 0 <= left and right <= 800 and 0 <= top and bottom <= 480, shown
        if box is None:
            assert bottom <= render.HEADER_RULE, shown
            continue
        assert box[0] <= left and right <= box[2] and box[1] <= top and bottom <= box[3] + 2, (shown, box)
    # The header's line and its credit stop short of the date.
    header = [(bbox, shown) for box, bbox, shown in records if box is None]
    date_left = min(bbox[0] for bbox, shown in header if "周一" in shown)
    poem = next(bbox for bbox, shown in header if shown.startswith("对岸"))
    assert poem[2] < date_left


@pytest.mark.parametrize("missing", [(), ("us_tv",), ("showing",), ("showing", "us_tv")])
def test_a_songs_lines_stay_apart_when_a_douban_list_is_missing(monkeypatch, missing):
    payload = _full_payload()
    payload["showing"] = {"data": sources.normalize_douban(SHOWING)}
    payload.update({key: {"data": {}} for key in missing})
    for track in payload["music"][19723756]["data"]["tracks"]:
        track.update(album="相机", seconds=209)
    lines, original = [], render.PageCanvas.text

    def text(self, xy, value, size=14, *args, width=None, bold=True, anchor="la", **kwargs):
        if value:
            lines.append((self.draw.textbbox(xy, self.fit(value, size, width, bold), font=self.font(size, bold),
                                             anchor=anchor), value))
        return original(self, xy, value, size, *args, width=width, bold=bold, anchor=anchor, **kwargs)

    monkeypatch.setattr(render.PageCanvas, "text", text)
    render.render_page((800, 480), payload, {}, NOW, _images())

    foot = [(box, value) for box, value in lines if box[1] >= render.MEDIA[1]]
    assert [value for _box, value in foot].count("《相机》 · 3:29") == 3
    for index, (first, value) in enumerate(foot):
        for second, other in foot[index + 1:]:
            assert (first[2] <= second[0] or second[2] <= first[0] or first[3] <= second[1] or second[3] <= first[1]), (
                value, other)


STORY_COLOURS = {"dw": (200, 60, 20), "nyt": (20, 160, 90), "sspai": (60, 60, 220)}


def _story_pictures():
    return {f"news-{name}": Image.new("RGB", (640, 360), colour) for name, colour in STORY_COLOURS.items()}


def _bars(page):
    """The brand bars down the page's left edge, top to bottom: [(colour, first row, last row)]."""
    runs = []
    for y in range(render.HEADER_RULE + 2, render.GRID_BOTTOM + 4):
        pixel = page.getpixel((render.LEFT + 1, y))
        if runs and runs[-1][0] == pixel:
            runs[-1][2] = y
        else:
            runs.append([pixel, y, y])
    return [tuple(run) for run in runs if run[2] - run[1] > 20]


@pytest.mark.parametrize("mode", ["day", "night"])
def test_each_outlet_reads_beside_a_bar_of_its_own_brand_colour(monkeypatch, mode):
    texts = []
    original = render.PageCanvas.text
    monkeypatch.setattr(render.PageCanvas, "text", lambda self, xy, value, size=14, color="ink", **kwargs: (
        texts.append((value, size, color)), original(self, xy, value, size, color, **kwargs))[1])
    page = render.render_page((800, 480), _full_payload(), {"themeMode": mode}, NOW, _images())

    paper = (0, 0, 0) if mode == "night" else (255, 255, 255)
    bars = _bars(page)
    assert [colour for colour, _top, _bottom in bars] == [
        render.brand_edge(render.NEWS_BRANDS[name], paper) for name in ("dw", "nyt", "sspai")]
    # One under the other between the rules, a rule apart.
    assert all(1 <= after[1] - before[2] <= 3 for before, after in zip(bars, bars[1:]))
    assert bars[0][1] == render.HEADER_RULE + 2 and bars[-1][2] >= render.GRID_BOTTOM - 6
    # Beyond the bar the page itself shows: a story without a picture has no ground of its own.
    for _colour, top, _bottom in bars:
        assert page.getpixel((render.DIVIDER - 3, top + 4)) == paper
    # Each outlet's latest headline leads a size up, all in the page's ink.
    leads = [size for value, size, _color in texts if "的第1条" in value]
    others = [size for value, size, _color in texts if "条新闻标题" in value and "的第1条" not in value]
    assert len(leads) == 3 and others and min(leads) > max(others)
    assert {color for value, _size, color in texts if "条新闻标题" in value} == {"ink"}


@pytest.mark.parametrize("mode", ["day", "night"])
def test_a_storys_picture_fills_its_block_edge_to_edge_and_is_pale_under_the_type(mode):
    payload = _full_payload()
    for feed in payload["news"].values():
        for item in feed["data"]["items"]:
            item["title"] = item["title"][:12]  # short enough to leave the right of the block to the picture
    images = {**_images(), **_story_pictures()}
    page = render.render_page((800, 480), payload, {"themeMode": mode}, NOW, images)
    paper = (0, 0, 0) if mode == "night" else (255, 255, 255)

    for (_colour, top, bottom), name in zip(_bars(page), STORY_COLOURS):
        colour = STORY_COLOURS[name]
        # Full strength right up to the block's top, bottom and right edges and along the column's rule.
        for point in ((render.DIVIDER - 1, top), (render.DIVIDER - 1, bottom), (render.DIVIDER - 1, (top + bottom) // 2),
                      (450, top), (450, bottom)):
            assert max(abs(a - b) for a, b in zip(page.getpixel(point), colour)) <= 2, (name, point)
        # Under the headline the page's own ground is what shows.
        ground = page.getpixel((render.LEFT + 10, top + 5 + render.NEWS_HEAD + render.NEWS_LEAD // 2))
        assert max(abs(a - b) for a, b in zip(ground, paper)) <= 60, name
    # One outlet without a picture stands on the page's ground beside the others'.
    images.pop("news-nyt")
    plain = render.render_page((800, 480), payload, {"themeMode": mode}, NOW, images)
    _colour, top, _bottom = _bars(plain)[1]
    assert plain.getpixel((render.DIVIDER - 3, top + 4)) == paper


NYT_PICTURE = "https://static01.nyt.com/images/2026/12/17/x/17dc-articleLarge.jpg"
DW_PAGE = '<html><head><meta data-rh="true" content="https://static.dw.com/image/59893000_6.jpg" property="og:image"/></head>'
SSPAI_PAGE = ('<meta property="og:image" content="https://rssfile.sspai.com/2026/6/30/article/83.png'
              '?imageMogr2/auto-orient/ignore-error/1">')


def test_a_storys_picture_comes_with_its_feed_or_from_its_own_page(monkeypatch):
    feed = RSS.decode("utf-8").replace(
        "<pubDate>Tue", f'<link>https://cn.nytimes.com/x/</link><description><![CDATA[<img src="{NYT_PICTURE}">]]></description><pubDate>Tue')
    items = sources.normalize_news(feed.encode("utf-8"))["items"]
    assert (items[0]["link"], items[0]["image"]) == ("https://cn.nytimes.com/x/", NYT_PICTURE)
    assert (items[1]["link"], items[1]["image"]) == ("", None)

    pages, asked = {"https://www.dw.com/zh/a-1": DW_PAGE, "https://sspai.com/post/1": SSPAI_PAGE,
                    "https://www.dw.com/zh/a-2": "<html></html>"}, []

    class Client:
        def request_text_head(self, method, url, **kwargs):
            asked.append((url, kwargs["max_bytes"]))
            return SimpleNamespace(data=pages[url])

    monkeypatch.setattr(sources, "get_http_client", Client)
    found = {url: sources.fetch_article_picture(url, _context()) for url in pages}
    assert found["https://www.dw.com/zh/a-1"] == {"image": "https://static.dw.com/image/59893000_6.jpg"}
    # 少数派's original is asked for at the size the page needs; a page that names no picture is an answer too.
    assert found["https://sspai.com/post/1"] == {
        "image": f"https://rssfile.sspai.com/2026/6/30/article/83.png?{sources.SSPAI_IMAGE_SIZE}"}
    assert found["https://www.dw.com/zh/a-2"] == {"image": None}
    assert all(sources.valid_article_picture(data) for data in found.values())
    assert {size for _url, size in asked} == {sources.ARTICLE_HEAD_BYTES}
    # Only the outlets' own pages are opened and only their own image hosts are used.
    for link in ("https://evil.example/a-1", "http://www.dw.com/zh/a-1", ""):
        with pytest.raises(ValueError):
            sources.fetch_article_picture(link, _context())
    assert sources.news_image("https://static.dw.com.evil.example/a.jpg") is None
    assert not sources.valid_article_picture({"image": "https://evil.example/a.jpg"})


def test_story_pictures_are_read_once_a_story_and_never_count_against_the_page(monkeypatch, tmp_path):
    monkeypatch.setenv("DAILY_DIGEST_CACHE_DIR", str(tmp_path))
    _fake_fetchers(monkeypatch)
    items = {"dw": {"link": "https://www.dw.com/zh/a-1", "image": None}, "nyt": {"link": "", "image": NYT_PICTURE},
             "sspai": {}}  # as a cache written before the pictures kept it
    monkeypatch.setattr(sources, "fetch_news", lambda name, ctx: {"items": [
        {"title": "头条", "time": "2026-11-02T22:00:00+00:00", **items[name]}]})
    opened, down = [], [False]

    def article(link, context):
        opened.append(link)
        if down[0]:
            raise RuntimeError("down")
        return {"image": "https://static.dw.com/image/1_6.jpg"}

    monkeypatch.setattr(sources, "fetch_article_picture", article)
    plugin = DailyDigest({"id": "daily_digest"})
    first = plugin._payload({}, NOW, allow_network=True, context=_context())
    wanted = {"dw": "https://static.dw.com/image/1_6.jpg", "nyt": NYT_PICTURE}
    assert first["news_pictures"] == wanted and opened == ["https://www.dw.com/zh/a-1"]
    # The same story later, on a refresh and on a redraw: its page is not opened again.
    for network in (True, False):
        later = plugin._payload({}, NOW + timedelta(hours=3), allow_network=network, context=_context())
        assert later["news_pictures"] == wanted
    assert len(opened) == 1

    client = _HeaderClient()
    monkeypatch.setattr(daily_digest, "get_http_client", lambda: client)
    for network in (True, False):
        images = plugin._images(first, NOW, NOW.timestamp(), allow_network=network, context=_context())
        assert {name for name in images if name.startswith("news-")} == {"news-dw", "news-nyt"}
    assert all(client.urls.count(url) == 1 for url in wanted.values())
    # A new story whose page fails has no picture, and the page is no less fresh for it.
    down[0], items["dw"] = True, {"link": "https://www.dw.com/zh/a-2", "image": None}
    failed = plugin._payload({}, NOW + timedelta(hours=6), allow_network=True, context=_context())
    assert opened[-1].endswith("a-2") and failed["news_pictures"] == {"nyt": NYT_PICTURE}
    assert failed["provenance"] == first["provenance"]


def test_a_brand_colour_that_would_not_show_on_the_page_is_lightened_for_its_line():
    dw, nyt, sspai = (render.NEWS_BRANDS[name] for name in ("dw", "nyt", "sspai"))
    white, black = (255, 255, 255), (0, 0, 0)

    # By day every brand colour shows on the white page as it is.
    assert [render.brand_edge(colour, white) for colour in (dw, nyt, sspai)] == [dw, nyt, sspai]
    # By night DW's navy turns to a light blue and the Times' black to white; 少数派 red stays.
    night_dw = render.brand_edge(dw, black)
    assert night_dw[2] == max(night_dw) and night_dw[0] < night_dw[1] < night_dw[2] and min(night_dw) >= 120
    assert render.brand_edge(nyt, black) == white
    assert render.brand_edge(sspai, black) == sspai


def test_written_words_with_zhu_keep_it_in_simplified_chinese():
    assert sources.simplified("人均顯著高於日韓") == "人均显著高于日韩" and sources.simplified("人均显著高于") == "人均显著高于"
    assert sources.simplified("著名作家的著作，名著与原著") == "著名作家的著作，名著与原著"
    assert sources.simplified("他看著遠方") == "他看着远方"


def test_an_empty_payload_still_draws_a_page():
    page = render.render_page((800, 480), {}, {}, NOW, {})

    assert page.size == (800, 480)


def test_every_logo_the_page_names_is_built_with_its_provenance():
    names = {"hitokoto", "netease_music", "douban", "sspai", "dw", "nyt", "sdo", "esa_webb", "esa_hubble", "wordle"}
    record = json.loads((render.LOGOS / "logos.source.json").read_text(encoding="utf-8"))["logos"]

    for name in names:
        assert (render.LOGOS / f"{name}.png").is_file(), name
        assert record[name]["source"] and record[name]["licence"], name
        assert render.logo(name, 16, True, (237, 241, 234)) is not None
    assert render.TITLE.is_file()


def test_a_slow_hubble_site_does_not_degrade_the_page_while_webb_is_fresh():
    webb, hubble = {"state": "live", "data": {"items": [{}]}}, {"state": "stale_cache", "data": {}}
    assert daily_digest.space_result(webb, hubble) is webb
    assert daily_digest.space_result({"state": "unavailable", "data": {}}, hubble) is hubble
    assert daily_digest.combined_provenance([daily_digest.space_result(webb, hubble)]).value == "live"


def test_one_late_news_feed_does_not_degrade_the_page_while_the_others_are_fresh():
    fresh, late = {"state": "live", "data": {"items": [{}]}}, {"state": "stale_cache", "data": {"items": [{}]}}
    assert daily_digest.healthiest_result([late, fresh, late]) is fresh
    assert daily_digest.healthiest_result([late, late])["state"] == "stale_cache"
    assert daily_digest.combined_provenance([daily_digest.healthiest_result([late, fresh])]).value == "live"


BILLBOARD = {"date": "2026-11-07", "data": [
    {"song": "Choosin' Texas", "artist": "Ella Langley", "this_week": 1, "last_week": 1, "peak_position": 1,
     "weeks_on_chart": 54},
    {"song": "Housewife", "artist": "Tate McRae", "this_week": 2, "last_week": None, "peak_position": 2,
     "weeks_on_chart": 1},
    {"song": "Boston", "artist": "Stella Lefty", "this_week": 3, "last_week": None, "peak_position": 2,
     "weeks_on_chart": 30},
    {"song": "Been By Now", "artist": "Morgan Wallen", "this_week": 4, "last_week": 7, "peak_position": 2,
     "weeks_on_chart": 14}]}
ARTWORK = "https://is1-ssl.mzstatic.com/image/thumb/Music221/v4/69/64/e4/196874840146.jpg/100x100bb.jpg"
ITUNES = {"resultCount": 1, "results": [{"kind": "song", "trackName": "Housewife", "artistName": "Tate McRae",
                                         "collectionName": "Housewife - Single", "artworkUrl100": ARTWORK,
                                         "trackTimeMillis": 175000, "releaseDate": "2026-10-24T07:00:00Z"}]}


def test_billboards_hot_100_reads_its_top_songs_moves_and_weeks():
    chart = sources.normalize_billboard(BILLBOARD)

    assert (chart["id"], chart["name"], chart["updated"]) == ("billboard", "Hot 100", "2026-11-07")
    tracks = chart["tracks"]
    assert [track["title"] for track in tracks] == ["Choosin' Texas", "Housewife", "Boston"]
    assert [(track["last_rank"], track["weeks"], track["peak"]) for track in tracks] == [
        (1, 54, 1), (None, 1, 2), (None, 30, 2)]
    # A song back on the chart after weeks away is a re-entry, not a debut.
    assert [render.song_move(track, rank) for rank, track in enumerate(tracks, 1)] == [
        None, ("new", "NEW"), ("new", "RE")]
    with pytest.raises(ValueError):
        sources.normalize_billboard({"date": "2026-11-07", "data": []})


def test_each_billboard_song_finds_its_cover_album_and_length_on_itunes(monkeypatch):
    asked = []

    def get(url, context, **kwargs):
        if url == sources.BILLBOARD_URL:
            return BILLBOARD
        asked.append(kwargs["params"]["term"])
        return ITUNES if "Housewife" in kwargs["params"]["term"] else {"resultCount": 0, "results": []}

    monkeypatch.setattr(sources, "_get", get)
    chart = sources.fetch_billboard(_context())

    assert asked == ["Choosin' Texas Ella Langley", "Housewife Tate McRae", "Boston Stella Lefty"]
    song = chart["tracks"][1]
    assert song["cover"] == ARTWORK.replace("100x100bb", "200x200bb") and sources.safe_music_image(song["cover"])
    assert (song["album"], song["seconds"], song["published"]) == ("Housewife", 175, "2026-10-24")
    assert chart["tracks"][0]["cover"] == ""


def test_billboard_takes_its_turn_after_the_netease_charts_under_its_own_logo(monkeypatch):
    soaring = {"data": sources.normalize_chart(SOARING, 19723756)}
    billboard = {"data": sources.normalize_billboard(BILLBOARD)}
    music = {19723756: soaring, "billboard": billboard}
    assert [chart["name"] for chart in render.music_charts(music)] == ["飙升榜", "Hot 100"]

    canvas = render.PageCanvas(render._palette({"themeMode": "day"})[0], family="Microsoft YaHei")
    drawn, logos = [], []
    original_text, original_logo = canvas.text, render._paste_logo
    monkeypatch.setattr(canvas, "text", lambda xy, text, *args, **kwargs: drawn.append(text) or original_text(
        xy, text, *args, **kwargs))
    monkeypatch.setattr(render, "_paste_logo", lambda canvas, night, name, *args, **kwargs: logos.append(name) or
                        original_logo(canvas, night, name, *args, **kwargs))
    render._music_panel(canvas, False, (20, 330, 280, 470), billboard["data"], {}, sources.PACIFIC, NOW)

    assert logos == ["billboard"] and "Hot 100" in drawn and "11.07 榜单" in drawn
    # A song below its peak names the peak, which a narrow slot drops before the weeks.
    assert "上榜 54 周" in drawn and "首周上榜" in drawn and "上榜 30 周" in drawn
    tracks = billboard["data"]["tracks"]
    assert [render.song_note(track, NOW, rank) for rank, track in enumerate(tracks, 1)] == [
        "上榜 54 周", "首周上榜", "上榜 30 周 · 最高第 2"]


def test_the_billboard_logo_is_built_with_its_provenance():
    record = json.loads((render.LOGOS / "logos.source.json").read_text(encoding="utf-8"))["logos"]
    assert (render.LOGOS / "billboard.png").is_file() and record["billboard"]["source"]
    assert render.logo("billboard", 16, True, (237, 241, 234)) is not None
