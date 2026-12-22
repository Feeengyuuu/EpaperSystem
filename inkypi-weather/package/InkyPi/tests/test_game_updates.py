import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance  # noqa: E402
from plugins.game_updates import game_updates, sources  # noqa: E402
from runtime.refresh_contracts import TaskCancelled  # noqa: E402
from utils.cache_manager import CacheError  # noqa: E402

INFO = json.loads(Path(game_updates.__file__).with_name("plugin-info.json").read_text(encoding="utf-8"))


def event(app=730, stamp=1760000000, title="《反恐精英》更新", **kwargs):
    return {"appid": app, "event_type": 12, "event_name": title, "published": True, "gid": str(stamp),
            "announcement_body": {"posttime": stamp, "body": r"[p]\[ 地图 ][/p][b]修复问题[/b][img]bad[/img]",
                                  "voteupcount": 35, "commentcount": 12}, **kwargs}


def test_only_public_matching_announcements_are_kept():
    data = {"events": [event(570), event(hidden=True), event(published=False), event(), event(), None,
                       event(stamp=1760000200, title="FURIA，新加坡冠军", event_type=13)]}
    new, old = sources.events(data, "730")
    assert new["kind"] == "赛事"
    assert old["kind"] == "补丁"
    assert old["body"] == "地图 · 修复问题"
    assert old["up"] == 35 and old["comments"] == 12
    assert sources.events({"events": [event(unlisted=True)]}, "730") == []


@pytest.mark.parametrize("title,kind", [("《漫威争锋》版本更新公告", "补丁"), ("Developer Update", "公告"),
                                        ("冬季特卖七折优惠", "特卖"), ("Version 2.15 patch notes", "补丁"),
                                        ("Summer Championships", "赛事"), ("限时免费试玩", "试玩")])
def test_kinds(title, kind):
    assert sources.category(title, 13) == kind


def test_news_fallback_and_content_safety():
    data = {"appnews": {"appid": 730, "newsitems": [
        {"appid": 730, "feedname": "pcgamer", "date": 1700000002, "title": "Editorial"},
        {"appid": 730, "feedname": "steam_community_announcements", "date": 1700000001,
         "title": "Update", "contents": "[img]https://evil.net/photo.jpg[/img] Fix [u]bugs[/u] &amp; bots."},
    ]}}
    item, = sources.news(data, "730")
    assert item["body"] == "Fix bugs & bots."
    assert item["up"] is None
    assert sources.news(data, "570") == []
    assert sources.safe_image_url("https://evil.net/header.jpg") is None
    assert sources.safe_image_url(sources.cover("730"))


def test_watchlist():
    assert game_updates.app_ids("730， 570；730 2767030") == ["730", "570", "2767030"]
    assert not game_updates.app_ids("")
    for unsafe in ("730/a", "1 2 3 4 5 6 7", "0", "abc", "999999999999999"):
        with pytest.raises(ValueError):
            game_updates.app_ids(unsafe)


def device():
    return SimpleNamespace(get_resolution=lambda: (800, 480), get_config=lambda key: "horizontal")


def test_actual_profile_settings_are_used_without_sign_in(monkeypatch):
    import time
    from plugins.steam_profile_dashboard.steam_profile_dashboard import SteamProfileDashboard

    config = device()
    account = "76561198000000000"
    config.get_playlist_manager = lambda: SimpleNamespace(snapshot_all_instances=lambda: [
        SimpleNamespace(plugin_id="weather", settings={}),
        SimpleNamespace(plugin_id="steam_profile_dashboard", settings={"steamId": account, "recentLimit": 3})])

    def read(self, settings, dimensions, steam_id, theme):
        assert settings["recentLimit"] == 3 and steam_id == account and dimensions == (800, 480)
        return {"full_updated_at": time.time(), "data": {"profile": {"gameid": "570"},
                "recent_games": [{"appid": 730, "name": "CS"}],
                "localized_game_names": {"730": {"display": "反恐精英"}}}}

    monkeypatch.setattr(SteamProfileDashboard, "_compatible_display_cache", read)
    result = game_updates.profile_games(config, (800, 480))
    assert list(result) == ["570", "730"] and result["730"] == "反恐精英"


def test_selection_prefers_recent_patches_and_distinct_games():
    a, b, c = ({"game": str(i), "at": 1760000000 + i, "kind": "公告"} for i in range(3))
    rows = game_updates.select([a, b, c, dict(c, kind="补丁", at=1760000000)])
    assert rows[0]["kind"] == "补丁"
    assert len({row["game"] for row in rows[:3]}) == 3
    assert len(rows) == 4


def test_bounded_feed_fallback_does_not_swallow_cancel(monkeypatch):
    ctx = game_updates.task_context_or_default(timeout_seconds=5)

    def cancelled(*args, **kw):
        raise TaskCancelled("stopped")

    monkeypatch.setattr(sources, "_get", cancelled)
    with pytest.raises(TaskCancelled):
        sources.fetch("730", "Test", ctx)


def test_cache_roundtrip_render_and_failed_feed_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("GAME_UPDATES_CACHE_DIR", str(tmp_path))
    calls = []

    def fetch(app, name, ctx):
        calls.append(app)
        if app == "570":
            raise ValueError("offline")
        return {"game": app, "name": "Counter Strike 2", "rows": sources.events({"events": [
            event(stamp=1760000200+i, title="超长中文标题" * 18, event_type=12) for i in range(8)]}, app)}

    monkeypatch.setattr(sources, "fetch", fetch)
    monkeypatch.setattr(game_updates, "load_thumbnails", lambda *a, **k: {})
    plugin = game_updates.GameUpdates(INFO)
    options = {"gameAppIds": "730,570", "_inkypi_theme": {"mode": "day"}}
    with plugin.generate_image(options, device()) as day:
        assert day.size == (800, 480) and day.mode == "RGB"
        assert read_source_provenance(day) == SourceProvenance.STALE_CACHE
        day_pixel = day.getpixel((0, 475))
    options.update(_theme_render_only=True, _inkypi_theme={"mode": "night"})
    with plugin.generate_image(options, device()) as night:
        assert night.getpixel((0, 475)) != day_pixel
    assert calls == ["730", "570"]
    with pytest.raises(RuntimeError):
        plugin.generate_image(dict(options, gameAppIds="123"), device())


def test_localized_event_art_and_steam_logo_are_id_bound():
    en = "1" * 40 + ".png"
    cn = "a" * 40 + ".jpg"
    row = event()
    row["announcement_body"]["clanid"] = 33711
    for value, expected in ((cn, cn), ("https://example.org/banner.jpg", en), ("../anything", en), (None, en)):
        row["jsondata"] = json.dumps({"localized_capsule_image": [en] + 5 * [None] + [value]})
        result, = sources.events({"events": [row]}, "730")
        assert result["image"] == sources.CLAN_CDN + "33711/" + expected
    row["announcement_body"]["clanid"] = "../123"
    assert not sources.events({"events": [row]}, "730")[0]["image"]
    assert sources.safe_image_url(sources.logo("570")) == sources.logo("570")
    assert not sources.safe_image_url(sources.logo("730/../570"))


def test_official_fallback_on_malformed_store_response(monkeypatch):
    calls = []

    def get(url, params, ctx):
        calls.append(url)
        if url == sources.EVENTS:
            raise ValueError("HTML")
        if url == sources.NEWS:
            return {"appnews": {"appid": 730, "newsitems": [
                {"appid": 730, "feedname": sources.CLAN_FEED, "date": 1700000001, "title": "Patch 2"}]}}
        return {"730": {"data": {"name": "Game name"}}}

    monkeypatch.setattr(sources, "_get", get)
    data = sources.fetch("730", None, game_updates.task_context_or_default(timeout_seconds=15))
    assert data["name"] == "Game name" and data["rows"][0]["kind"] == "补丁"
    assert calls == [sources.EVENTS, sources.NEWS, sources.STORE]


@pytest.mark.parametrize("count", range(1, 8))
def test_adaptive_layout_and_optional_logos(count):
    from datetime import datetime
    from PIL import Image

    now = datetime(2026, 12, 21, tzinfo=sources.PACIFIC)
    posts = [{"game": "730", "name": "反恐精英 2", "title": "地图更新", "body": "更新。" * 120,
              "kind": "补丁", "stale": False, "at": 1760000000} for _ in range(count)]
    with Image.new("RGBA", (225, 45), "white") as logo, Image.new("RGB", (420, 235), "gold") as banner:
        images = {sources.logo("730"): logo, sources.cover("730"): banner}
        with game_updates.render_page((800, 480), posts, images, count % 2, now, "我的关注", 1) as image:
            assert image.getpixel((40, 90)) == (255, 215, 0)
            assert image.size == (800, 480)


@pytest.mark.parametrize("night", [True, False])
@pytest.mark.parametrize("large", [True, False])
def test_brand_preserves_transparency_and_legibility(night, large):
    from PIL import Image, ImageColor, ImageDraw

    from plugins.game_updates import render
    from utils.theme_utils import contrast_ratio

    palette = render.NIGHT if night else render.DAY
    canvas = render.ContentCanvas({k: ImageColor.getrgb(v) for k, v in palette.items()}, profile="steam")
    background = canvas.color("panel" if large else "paper")
    canvas.draw.rectangle((0, 0, 200, 50), fill=background)
    with canvas.image, Image.new("RGBA", (40, 12)) as mark:
        draw = ImageDraw.Draw(mark)
        draw.rectangle((6, 0, 9, 11), fill=(12, 12, 16, 65))  # faint baked-in shadow
        for x, color in ((0, "black"), (10, "white"), (20, "#e54530"), (30, "yellow")):
            draw.rectangle((x, 0, x + 5, 11), fill=color)
        original = mark.tobytes()
        post = {"game": "730", "name": "反恐精英 2"}
        render._brand(canvas, 8, 24, 190, post, {sources.logo("730"): mark}, large=large)
        assert mark.tobytes() == original
        for x in (8, 18, 28, 38, 48):
            assert canvas.image.getpixel((x, 24)) == background
        for x in (12, 22, 32, 42):
            assert contrast_ratio(canvas.image.getpixel((x, 24)), background) >= 3
        assert canvas.image.getpixel((32, 24)) == (229, 69, 48)


def test_engagement_cannot_overrule_a_newer_patch_for_the_same_game():
    old = {"game": "A", "kind": "补丁", "up": 1000, "at": 1700000000}
    new = dict(old, up=100, at=1700000100)
    assert game_updates.select([old, new])[0] == new
    assert game_updates.select([dict(old, game="B"), new])[0]["game"] == "B"
    assert game_updates.select([dict(old, game="B", at=1699800000), new])[0] == new


def test_few_recent_games_are_topped_up_from_the_popular_ones(monkeypatch):
    popular = list(game_updates.POPULAR)
    for recent, expected, origin in (
            ({}, popular, "热门游戏"),
            ({"620": "Portal 2", "570": "Dota 2"}, ["620", "570", "730", "2767030", "2358720", "1091500"], "游玩+热门"),
            (dict.fromkeys("1234", "x"), list("1234"), "最近游玩")):
        monkeypatch.setattr(game_updates, "profile_games", lambda *args, value=recent: dict(value))
        games, label = game_updates.choose_games(device(), (800, 480))
        assert list(games) == expected and label == origin


def test_redraws_keep_the_games_of_the_last_refresh(tmp_path, monkeypatch):
    monkeypatch.setenv("GAME_UPDATES_CACHE_DIR", str(tmp_path))
    recent = {"730": "CS2", "570": "Dota 2", "440": "TF2", "550": "L4D2"}
    monkeypatch.setattr(game_updates, "profile_games", lambda *args: dict(recent))
    monkeypatch.setattr(sources, "fetch", lambda app, name, ctx: {
        "game": app, "name": name, "rows": sources.events({"events": [event(app=int(app))]}, app)})
    monkeypatch.setattr(game_updates, "load_thumbnails", lambda *a, **k: {})
    shown = []
    render = game_updates.render_page
    monkeypatch.setattr(game_updates, "render_page", lambda size, posts, images, night, now, origin, total: shown.append(
        ({post["game"] for post in posts}, origin, total)) or render(size, posts, images, night, now, origin, total))
    plugin = game_updates.GameUpdates(INFO)
    settings = {"_inkypi_theme": {"mode": "day"}}
    plugin.generate_image(settings, device()).close()
    # Another game is played before the page's turn; its announcements were never read.
    recent.clear()
    recent.update({str(app): "New" for app in range(1000, 1004)})
    plugin.generate_image({**settings, "_cached_render_only": True}, device()).close()
    assert shown == [({"730", "570", "440", "550"}, "最近游玩", 4)] * 2
    plugin.generate_image(settings, device()).close()
    assert shown[-1][0] == {"1000", "1001", "1002", "1003"}


@pytest.mark.parametrize("error", [OSError, ValueError, CacheError])
def test_a_game_list_that_cannot_be_saved_never_costs_the_page(monkeypatch, tmp_path, caplog, error):
    book = game_updates.SourceBook(tmp_path / "feeds", game_updates.FEED_BUDGET, schema=1)

    def refused(*_args):
        raise error("private detail")

    monkeypatch.setattr(book, "write", refused)
    game_updates._keep_choice(book, {"730": "CS2"}, "最近游玩", datetime.now(timezone.utc))
    assert f"Game list not saved ({error.__name__})" in caplog.text and "private" not in caplog.text
