import json
import os
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import plugins.lol_info.lol_info as lol_info_module  # noqa: E402
from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance  # noqa: E402
from plugins.lol_info.lol_info import (  # noqa: E402
    LOCAL_ASSET_IMAGE_LIMITS,
    LoLInfo,
    STYLE_VERSION,
)


class FakeDeviceConfig:
    def get_resolution(self):
        return (800, 480)

    def get_config(self, key=None, default=None):
        values = {"orientation": "horizontal", "theme_mode": "night"}
        if key is None:
            return values
        return values.get(key, default)

    def load_env_key(self, key):
        return ""


def make_plugin(tmp_path):
    plugin = LoLInfo({"id": "lol_info"})
    plugin._cache_dir = lambda: tmp_path
    return plugin


def _theme_context(mode, requested_mode="auto"):
    palettes = {
        "day": {
            "background": (237, 243, 244),
            "panel": (255, 255, 255),
            "ink": (10, 12, 15),
            "muted": (74, 78, 84),
            "rule": (185, 188, 194),
            "accent": (26, 112, 128),
        },
        "night": {
            "background": (8, 20, 22),
            "panel": (0, 0, 0),
            "ink": (255, 255, 255),
            "muted": (194, 196, 202),
            "rule": (46, 48, 56),
            "accent": (101, 189, 201),
        },
    }
    return {
        "requested_mode": requested_mode,
        "mode": mode,
        "source": "weather",
        "reason": "sunrise/sunset",
        "sunrise": "2026-07-13T05:57:00-07:00",
        "sunset": "2026-07-13T20:30:00-07:00",
        "palette": palettes[mode],
    }


def _theme_payload(plugin):
    payload = plugin._sample_payload()
    payload["ranked"] = {}
    payload["matches"] = []
    payload["mastery"] = []
    payload["skin_art_pool"] = []
    payload["summary"] = {}
    return payload


def test_lol_renderer_uses_original_day_and_injected_night_palette(
    tmp_path,
):
    plugin = make_plugin(tmp_path)
    payload = _theme_payload(plugin)
    day_theme = _theme_context("day", requested_mode="day")
    night_theme = _theme_context("night", requested_mode="night")
    auto_theme = _theme_context("night")

    pick = plugin._tracked_pool({"includeCs2": "false"})[0]
    board = plugin._lol_board({}, FakeDeviceConfig(), refresh=False)
    day = plugin._render_lol_pro(payload, (800, 480), day_theme, pick, board)
    night = plugin._render_lol_pro(payload, (800, 480), night_theme, pick, board)
    auto = plugin._render_lol_pro(payload, (800, 480), auto_theme, pick, board)

    assert day.size == night.size == auto.size == (800, 480)
    # Outside the panels the page shows its ground; the panels' edges show the rule.
    assert day.getpixel((797, 300)) == (5, 7, 12)
    assert night.getpixel((797, 300)) == night_theme["palette"]["background"]
    assert day.getpixel((408, 300)) == (236, 232, 206)
    assert night.getpixel((408, 300)) == night_theme["palette"]["rule"]
    assert auto.getpixel((797, 300)) == auto_theme["palette"]["background"]
    assert auto.getpixel((408, 300)) == auto_theme["palette"]["rule"]
    assert day.tobytes() != night.tobytes()


def test_lol_theme_only_render_uses_expired_cache_and_injected_context(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    settings = {
        "_theme_render_only": True,
        "_inkypi_theme": _theme_context("night"),
    }
    dimensions = (800, 480)
    cache_key = plugin._cache_key(settings, dimensions, plugin._identity(settings))
    old_image = plugin._cache_image_path(cache_key)
    Image.new("RGB", dimensions, (1, 2, 3)).save(old_image)
    provider_cache_path = plugin._cache_path(cache_key)
    plugin._write_json(
        provider_cache_path,
        {
            "schema": STYLE_VERSION,
            "updated_ts": 0,
            "identity": plugin._identity(settings),
            "image_path": str(old_image),
            "data": _theme_payload(plugin),
        },
    )
    provider_cache_bytes = provider_cache_path.read_bytes()
    canonical_png_bytes = old_image.read_bytes()
    calls = {"fetch": 0, "context": 0, "render": 0, "write_context": 0}

    def fail_fetch(*_args, **_kwargs):
        calls["fetch"] += 1
        raise AssertionError("theme-only render fetched Riot provider data")

    def fail_context(*_args, **_kwargs):
        calls["context"] += 1
        raise AssertionError("theme-only render ignored injected theme context")

    def fake_render(data, dimensions, theme_context, pick, board):
        calls["render"] += 1
        assert pick["account"]["label"] == "Faker" and len(board) == 20
        assert data["source"] == "Mock Riot API"
        assert theme_context == settings["_inkypi_theme"]
        return Image.new("RGB", dimensions, theme_context["palette"]["background"])

    def fail_write_context(*_args, **_kwargs):
        calls["write_context"] += 1
        raise AssertionError("theme-only render rewrote provider context")

    plugin._fetch_dashboard_data = fail_fetch
    plugin._render_lol_pro = fake_render
    plugin._write_context = fail_write_context
    monkeypatch.setattr(lol_info_module, "get_theme_context", fail_context)

    image = plugin.generate_image(settings, FakeDeviceConfig())

    assert calls == {"fetch": 0, "context": 0, "render": 1, "write_context": 0}
    assert image.getpixel((0, 0)) == settings["_inkypi_theme"]["palette"]["background"]
    assert provider_cache_path.read_bytes() == provider_cache_bytes
    assert old_image.read_bytes() == canonical_png_bytes
    assert read_source_provenance(image) == SourceProvenance.STALE_CACHE


def test_mock_generate_image_renders_branded_dashboard(tmp_path):
    plugin = make_plugin(tmp_path)

    image = plugin.generate_image({"useMockData": "true", "includeCs2": "false"}, FakeDeviceConfig())

    assert isinstance(image, Image.Image)
    assert image.size == (800, 480)
    generated = list(tmp_path.glob("*.png"))
    assert generated
    cache_files = list(tmp_path.glob("*.json"))
    assert cache_files
    cached_image_paths = []
    for path in cache_files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("image_path"):
            cached_image_paths.append(Path(payload["image_path"]))
    assert any(path in generated for path in cached_image_paths)


def test_riot_logo_light_background_is_removed(tmp_path):
    plugin = make_plugin(tmp_path)
    raw = Image.new("RGBA", (4, 2), (255, 255, 255, 255))
    raw.putpixel((1, 1), (20, 20, 20, 255))

    cleaned = plugin._remove_light_background(raw)

    assert cleaned.getpixel((0, 0))[3] == 0
    assert cleaned.getpixel((1, 1))[3] == 255


def test_asset_logos_are_available(tmp_path):
    plugin = make_plugin(tmp_path)

    lol_logo = plugin._asset_logo("league-of-legends-logo.png", (100, 42))
    riot_logo = plugin._asset_logo("riot-games-logo.png", (90, 28), tint=(236, 82, 78), remove_light=True)

    assert lol_logo is not None
    assert riot_logo is not None
    assert lol_logo.width <= 100 and lol_logo.height <= 42
    assert riot_logo.width <= 90 and riot_logo.height <= 28
    for filename in ("league-of-legends-logo.png", "riot-games-logo.png"):
        path = Path(plugin.get_plugin_dir()) / "assets" / filename
        with Image.open(path) as source:
            width, height = source.size
        assert width <= LOCAL_ASSET_IMAGE_LIMITS.max_width
        assert height <= LOCAL_ASSET_IMAGE_LIMITS.max_height
        assert width * height <= LOCAL_ASSET_IMAGE_LIMITS.max_pixels
        assert path.stat().st_size <= LOCAL_ASSET_IMAGE_LIMITS.max_bytes


def test_asset_logo_rejects_oversized_source(tmp_path):
    plugin = make_plugin(tmp_path)
    asset_dir = tmp_path / "plugin" / "assets"
    asset_dir.mkdir(parents=True)
    path = asset_dir / "oversized.png"
    Image.new(
        "RGBA",
        (LOCAL_ASSET_IMAGE_LIMITS.max_width + 1, 1),
        (0, 0, 0, 0),
    ).save(path)
    plugin.get_plugin_dir = lambda: str(tmp_path / "plugin")

    assert plugin._asset_logo("oversized.png", (100, 42)) is None


def test_hangul_riot_id_uses_font_with_korean_glyphs(tmp_path):
    plugin = make_plugin(tmp_path)
    base_font = plugin._font(15)
    hangul_text = "BLG " + chr(0xC628)

    hangul_font = plugin._font_for_text(base_font, hangul_text)

    assert plugin._contains_hangul(hangul_text) is True
    assert Path(getattr(hangul_font, "path", "")).name == "LXGWWenKai-Regular.ttf"


def test_lol_normal_font_uses_shared_resolver(monkeypatch, tmp_path):
    plugin = make_plugin(tmp_path)
    sentinel = object()
    calls = []
    monkeypatch.setattr(
        lol_info_module,
        "get_base_ui_font",
        lambda size, bold=False: calls.append((size, bold)) or sentinel,
        raising=False,
    )

    assert plugin._font(19, bold=True) is sentinel
    assert calls == [(19, True)]


def test_lol_hangul_font_falls_back_when_shared_font_lacks_glyphs(
    monkeypatch, tmp_path
):
    plugin = make_plugin(tmp_path)
    shared_font = object()
    hangul_font = object()
    calls = []
    monkeypatch.setattr(
        lol_info_module,
        "get_base_ui_font",
        lambda size, bold=False: calls.append((size, bold)) or shared_font,
        raising=False,
    )
    monkeypatch.setattr(
        plugin,
        "_font_supports_text",
        lambda font, text: font is hangul_font,
        raising=False,
    )
    monkeypatch.setattr(
        lol_info_module.Path,
        "exists",
        lambda path: "NotoSansCJK" in str(path),
    )
    monkeypatch.setattr(
        lol_info_module,
        "load_font",
        lambda path, size: hangul_font,
    )

    assert plugin._font(16, prefer_hangul=True) is hangul_font
    assert calls == [(16, False)]


def test_pro_accounts_parse_default_pool_with_korean_names(tmp_path):
    plugin = make_plugin(tmp_path)

    accounts = plugin._pro_accounts({"proAccounts": lol_info_module.DEFAULT_PRO_ACCOUNTS_TEXT})

    assert [account["label"] for account in accounts] == ["Faker", "Knight", "ShowMaker", "Chovy"]
    assert accounts[1]["gameName"] == "BLG " + chr(0xC628)
    assert accounts[3]["gameName"] == chr(0xD5C8) + chr(0xAC70) + chr(0xB369)
    assert all(account["platformRoute"] == "kr" for account in accounts)
    assert all(account["regionalRoute"] == "asia" for account in accounts)


def test_pro_account_rotation_random_queue_removes_displayed_accounts(tmp_path):
    plugin = make_plugin(tmp_path)
    settings = {
        "proAccounts": "\n".join([
            "A|Alpha|KR1|kr|asia",
            "B|Beta|KR1|kr|asia",
            "C|Gamma|KR1|kr|asia",
        ])
    }

    settings["includeCs2"] = "false"
    # The recorded accounts lead and the roster tops the pool up to twenty pros.
    selected = [plugin._pick(settings)["account"]["label"] for _ in range(20)]

    assert {"A", "B", "C"} <= set(selected) and len(set(selected)) == 20
    state = json.loads((tmp_path / "pro_pool_rotation.json").read_text(encoding="utf-8"))
    assert state["queue"] == []
    next_selected = plugin._pick(settings)["account"]["label"]
    assert next_selected != selected[-1]
    assert len(json.loads((tmp_path / "pro_pool_rotation.json").read_text(encoding="utf-8"))["queue"]) == 19
    # A theme redraw shows the same player again.
    assert plugin._pick(settings, advance=False)["account"]["label"] == next_selected


def test_selected_pro_account_settings_override_single_riot_id(tmp_path):
    plugin = make_plugin(tmp_path)
    settings = {
        "gameName": "Old",
        "tagLine": "NA1",
        "platformRoute": "na1",
        "regionalRoute": "americas",
        "proAccounts": "Chovy|" + chr(0xD5C8) + chr(0xAC70) + chr(0xB369) + "|0303|kr|asia",
    }

    pick = next(item for item in plugin._tracked_pool(settings) if item["account"]["label"] == "Chovy")
    effective = plugin._settings_for_pick(settings, pick)

    assert effective["gameName"] == chr(0xD5C8) + chr(0xAC70) + chr(0xB369)
    assert effective["tagLine"] == "0303"
    assert effective["platformRoute"] == "kr"
    assert effective["regionalRoute"] == "asia"
    assert effective["_proAccountLabel"] == "Chovy"


def test_recent_summary_calculates_metrics(tmp_path):
    plugin = make_plugin(tmp_path)

    summary = plugin._recent_summary([
        {"kills": 6, "deaths": 2, "assists": 4, "win": True, "duration": 1800, "cs": 210, "kp": 60},
        {"kills": 2, "deaths": 4, "assists": 8, "win": False, "duration": 1200, "cs": 90, "kp": 50},
    ])

    assert summary["games"] == 2
    assert summary["wins"] == 1
    assert summary["losses"] == 1
    assert round(summary["kda"], 2) == 3.33
    assert summary["cs_per_min"] == 6


def test_champion_full_name_combines_title_and_name(tmp_path):
    plugin = make_plugin(tmp_path)

    label = plugin._champion_full_name_from_match(
        {"champion_id": 201, "champion_name": "布隆"},
        {
            "by_key": {
                "201": {
                    "id": "Braum",
                    "name": "弗雷尔卓德之心",
                    "title": "布隆",
                    "icon_url": "",
                }
            },
            "by_id": {},
        },
    )

    assert label == "弗雷尔卓德之心 布隆"


def test_match_history_status_marks_stale_match_v5_data(tmp_path):
    plugin = make_plugin(tmp_path)
    latest = 1_000_000
    revision = latest + 15 * 24 * 60 * 60 * 1000

    status = plugin._match_history_status(
        [{"timestamp": latest}],
        {"revisionDate": revision},
    )

    assert status["stale"] is True
    assert status["latest_match_ts"] == latest
    assert status["summoner_revision_ts"] == revision


def test_match_history_status_keeps_recent_match_v5_data(tmp_path):
    plugin = make_plugin(tmp_path)
    latest = 1_000_000
    revision = latest + 2 * 24 * 60 * 60 * 1000

    status = plugin._match_history_status(
        [{"timestamp": latest}],
        {"revisionDate": revision},
    )

    assert status["stale"] is False


def test_local_match_history_merges_ahead_of_match_v5_matches(tmp_path):
    plugin = make_plugin(tmp_path)
    history_path = tmp_path / "league_client_matches.json"
    history_path.write_text(json.dumps({
        "matches": [
            {
                "match_id": "LCU_20260610",
                "champion_id": 32,
                "champion_name": "Amumu",
                "kills": 4,
                "deaths": 13,
                "assists": 21,
                "win": "Fail",
                "lane": "ARAM",
                "queueId": 450,
                "timestamp": 1781132529188,
                "duration": 902,
                "cs": 28,
                "gold": 11914,
                "damage": 18000,
                "kp": 56,
            }
        ]
    }), encoding="utf-8")
    stale = [
        {
            "match_id": "NA1_5161178880",
            "champion_id": 115,
            "champion_name": "Ziggs",
            "kills": 7,
            "deaths": 9,
            "assists": 25,
            "win": True,
            "lane": "ARAM",
            "queue": "ARAM",
            "timestamp": 1732338189188,
            "duration": 1435,
            "cs": 64,
            "gold": 15667,
            "damage": 24000,
            "kp": 60,
        }
    ]

    local = plugin._local_match_summaries(
        {"localMatchHistoryPath": str(history_path)},
        {"puuid": "test-puuid"},
        {"by_key": {"32": {"id": "Amumu", "name": "Amumu", "icon_url": "amumu.png"}}},
    )
    merged = plugin._merge_match_summaries(local, stale, 5)

    assert [row["match_id"] for row in merged] == ["LCU_20260610", "NA1_5161178880"]
    assert merged[0]["source"] == "local_lcu"
    assert merged[0]["win"] is False
    assert merged[0]["champion_key"] == "Amumu"


def test_lcu_raw_match_history_payload_normalizes_player_stats(tmp_path):
    plugin = make_plugin(tmp_path)
    history_path = tmp_path / "league_client_matches.json"
    history_path.write_text(json.dumps({
        "puuid": "player-puuid",
        "games": {
            "games": {
                "games": [
                    {
                        "gameId": 123456,
                        "queueId": 2400,
                        "gameCreation": 1781131619000,
                        "gameDuration": 902,
                        "participants": [
                            {
                                "participantId": 1,
                                "teamId": 100,
                                "championId": 32,
                                "stats": {
                                    "kills": 4,
                                    "deaths": 13,
                                    "assists": 21,
                                    "win": "Fail",
                                    "totalMinionsKilled": 26,
                                    "neutralMinionsKilled": 2,
                                    "goldEarned": 11914,
                                    "totalDamageDealtToChampions": 18000,
                                },
                                "timeline": {"lane": "MIDDLE"},
                            },
                            {
                                "participantId": 2,
                                "teamId": 100,
                                "championId": 81,
                                "stats": {"kills": 6, "assists": 9},
                            },
                        ],
                        "participantIdentities": [
                            {"participantId": 1, "player": {"puuid": "player-puuid"}},
                            {"participantId": 2, "player": {"puuid": "other-puuid"}},
                        ],
                    }
                ]
            }
        },
    }), encoding="utf-8")

    matches = plugin._local_match_summaries(
        {"localMatchHistoryPath": str(history_path)},
        {"puuid": "player-puuid"},
        {"by_key": {"32": {"id": "Amumu", "name": "Amumu", "icon_url": "amumu.png"}}},
    )

    assert len(matches) == 1
    assert matches[0]["match_id"] == "123456"
    assert matches[0]["kills"] == 4
    assert matches[0]["deaths"] == 13
    assert matches[0]["assists"] == 21
    assert matches[0]["win"] is False
    assert matches[0]["cs"] == 28
    assert matches[0]["gold"] == 11914
    assert matches[0]["queue"] == "大混战"
    assert round(matches[0]["kp"], 1) == 100.0
    assert matches[0]["timestamp"] == 1781132521000


def test_local_match_history_ignores_payload_for_different_account(tmp_path):
    plugin = make_plugin(tmp_path)
    history_path = tmp_path / "league_client_matches.json"
    history_path.write_text(json.dumps({
        "puuid": "old-puuid",
        "summoner": {"gameName": "Old Player", "tagLine": "NA1", "puuid": "old-puuid"},
        "games": {
            "games": {
                "games": [
                    {
                        "gameId": 222,
                        "queueId": 420,
                        "gameCreation": 1781131619000,
                        "gameDuration": 1800,
                        "participants": [
                            {
                                "participantId": 1,
                                "teamId": 100,
                                "championId": 32,
                                "stats": {"kills": 9, "deaths": 1, "assists": 3, "win": "Win"},
                            }
                        ],
                        "participantIdentities": [
                            {"participantId": 1, "player": {"puuid": "old-puuid"}},
                        ],
                    }
                ]
            }
        },
    }), encoding="utf-8")

    matches = plugin._local_match_summaries(
        {"localMatchHistoryPath": str(history_path)},
        {"puuid": "current-puuid", "gameName": "Current Player", "tagLine": "KR1"},
        {"by_key": {"32": {"id": "Amumu", "name": "Amumu", "icon_url": "amumu.png"}}},
    )

    assert matches == []


def test_local_match_history_filters_flat_rows_for_current_account(tmp_path):
    plugin = make_plugin(tmp_path)
    history_path = tmp_path / "league_client_matches.json"
    history_path.write_text(json.dumps({
        "matches": [
            {
                "match_id": "OLD_1",
                "puuid": "old-puuid",
                "champion_id": 32,
                "kills": 9,
                "deaths": 1,
                "assists": 3,
                "win": True,
                "timestamp": 1781131619000,
                "duration": 1800,
            },
            {
                "match_id": "KR_1",
                "puuid": "current-puuid",
                "champion_id": 81,
                "kills": 2,
                "deaths": 4,
                "assists": 8,
                "win": False,
                "timestamp": 1781132529000,
                "duration": 1200,
            },
        ]
    }), encoding="utf-8")

    matches = plugin._local_match_summaries(
        {"localMatchHistoryPath": str(history_path)},
        {"puuid": "current-puuid", "gameName": "Current Player", "tagLine": "KR1"},
        {"by_key": {
            "32": {"id": "Amumu", "name": "Amumu", "icon_url": "amumu.png"},
            "81": {"id": "Ezreal", "name": "Ezreal", "icon_url": "ezreal.png"},
        }},
    )

    assert [row["match_id"] for row in matches] == ["KR_1"]
    assert matches[0]["champion_key"] == "Ezreal"

def test_write_context_includes_local_match_metrics(tmp_path):
    plugin = make_plugin(tmp_path)
    captured = {}
    original = lol_info_module.write_context

    def fake_write_context(plugin_id, payload, **kwargs):
        captured["plugin_id"] = plugin_id
        captured["payload"] = payload
        captured["kwargs"] = kwargs
        return True

    lol_info_module.write_context = fake_write_context
    try:
        plugin._write_context(
            {
                "account": {"gameName": "Test", "tagLine": "NA1"},
                "ranked": {},
                "summary": {"games": 5, "wins": 2, "losses": 3, "kda": 2.89, "winrate": 40.0},
                "matches": [
                    {
                        "champion_name": "Amumu",
                        "kills": 4,
                        "deaths": 13,
                        "assists": 21,
                        "source": "local_lcu",
                    }
                ],
                "match_source_counts": {"local_lcu": 1, "match_v5": 4, "total": 5},
                "source": "Riot API + 本机记录",
                "active_game": None,
            },
            time.time(),
            120,
        )
    finally:
        lol_info_module.write_context = original

    payload = captured["payload"]
    assert payload["source"] == "Riot API + 本机记录"
    assert payload["recent_games"] == 5
    assert payload["recent_kda"] == 2.89
    assert payload["recent_winrate"] == 40.0
    assert payload["local_match_count"] == 1
    assert payload["match_v5_count"] == 4
    assert "最近一局 Amumu: 4/13/21" in payload["summary"]


def test_featured_champions_combines_mastery_and_recent_usage(tmp_path):
    plugin = make_plugin(tmp_path)

    featured = plugin._featured_champions(
        [
            {"champion_key": "Ahri", "champion_name": "阿狸", "champion_icon": "", "points": 500000},
            {"champion_key": "Yasuo", "champion_name": "亚索", "champion_icon": "", "points": 200000},
        ],
        [
            {"champion_key": "Riven", "champion_name": "锐雯", "champion_icon": ""},
            {"champion_key": "Riven", "champion_name": "锐雯", "champion_icon": ""},
            {"champion_key": "Ahri", "champion_name": "阿狸", "champion_icon": ""},
        ],
    )

    by_key = {item["champion_key"]: item for item in featured}
    assert set(by_key) == {"Ahri", "Riven", "Yasuo"}
    assert by_key["Ahri"]["mastery_points"] == 500000
    assert by_key["Riven"]["recent_games"] == 2


def test_skin_art_pool_uses_non_chroma_skin_splash_urls(tmp_path):
    plugin = make_plugin(tmp_path)
    plugin._dragon_champion_detail = lambda champion_key, version: {
        "skins": [
            {"name": "default", "num": 0},
            {"name": "Star Guardian Ahri", "num": 1},
            {"name": "Star Guardian Ahri Chroma", "num": 2, "parentSkin": 1},
        ]
    }

    pool = plugin._skin_art_pool(
        [{"champion_key": "Ahri", "champion_name": "阿狸", "mastery_points": 1000, "recent_games": 2}],
        {"version": "16.11.1"},
    )

    assert [item["id"] for item in pool] == ["Ahri:1"]
    assert pool[0]["splash_url"].endswith("/cdn/img/champion/splash/Ahri_1.jpg")
    assert pool[0]["loading_url"].endswith("/cdn/img/champion/loading/Ahri_1.jpg")


def test_skin_art_pool_can_use_configured_owned_skin_ids(tmp_path):
    plugin = make_plugin(tmp_path)
    plugin._communitydragon_skins = lambda **_kwargs: [
        {
            "id": 103001,
            "championId": 103,
            "name": "Owned Ahri",
            "releaseDate": "2011-12-14",
            "uncenteredSplashPath": "/lol-game-data/assets/ASSETS/Characters/Ahri/Skins/Skin01/Images/Ahri_Splash_Uncentered_1.jpg",
            "loadScreenPath": "/lol-game-data/assets/ASSETS/Characters/Ahri/Skins/Skin01/AhriLoadscreen_1.jpg",
        },
        {
            "id": 92002,
            "championId": 92,
            "name": "Owned Riven",
            "releaseDate": "2012-03-01",
            "uncenteredSplashPath": "/lol-game-data/assets/ASSETS/Characters/Riven/Skins/Skin02/Images/Riven_Splash_Uncentered_2.jpg",
        },
        {
            "id": 157001,
            "championId": 157,
            "name": "Not Owned Yasuo",
            "releaseDate": "2013-12-13",
        },
    ]

    pool = plugin._skin_art_pool(
        [],
        {
            "version": "16.11.1",
            "by_key": {
                "103": {"id": "Ahri", "name": "Ahri"},
                "92": {"id": "Riven", "name": "Riven"},
                "157": {"id": "Yasuo", "name": "Yasuo"},
            },
        },
        {"ownedSkinIds": "103001, Riven:2", "includeLatestSkins": "false"},
    )

    assert [item["id"] for item in pool] == ["Ahri:1", "Riven:2", "Yasuo:1"]
    assert [item["pool_source"] for item in pool] == ["owned", "owned", "catalog"]
    assert pool[0]["splash_url"].endswith("/assets/characters/ahri/skins/skin01/images/ahri_splash_uncentered_1.jpg")


def test_owned_skin_manual_fallback_keeps_canonical_champion_key(tmp_path):
    plugin = make_plugin(tmp_path)
    plugin._communitydragon_skins = lambda **_kwargs: []

    pool = plugin._skin_art_pool(
        [],
        {
            "version": "16.11.1",
            "by_id": {
                "riven": {"id": "Riven", "name": "Riven"},
            },
        },
        {"ownedSkinIds": "riven:2", "includeLatestSkins": "false"},
    )

    assert [item["id"] for item in pool] == ["Riven:2"]
    assert pool[0]["splash_url"].endswith("/cdn/img/champion/splash/Riven_2.jpg")


def test_skin_art_pool_adds_latest_skins_by_release_date(tmp_path):
    plugin = make_plugin(tmp_path)
    plugin._communitydragon_skins = lambda **_kwargs: [
        {"id": 103001, "championId": 103, "name": "Old Ahri", "releaseDate": "2011-12-14"},
        {"id": 92002, "championId": 92, "name": "New Riven", "releaseDate": "2026-06-01"},
        {"id": 157001, "name": "Newest Yasuo", "releaseDate": "2026-06-03"},
    ]

    pool = plugin._skin_art_pool(
        [],
        {
            "version": "16.11.1",
            "by_key": {
                "103": {"id": "Ahri", "name": "Ahri"},
                "92": {"id": "Riven", "name": "Riven"},
                "157": {"id": "Yasuo", "name": "Yasuo"},
            },
        },
        {"includeLatestSkins": "true", "latestSkinCount": "2"},
    )

    assert [item["id"] for item in pool] == ["Yasuo:1", "Riven:2", "Ahri:1"]
    assert [item["pool_source"] for item in pool] == ["latest", "latest", "catalog"]


def test_skin_art_pool_includes_full_catalog_even_without_latest_priority(tmp_path):
    plugin = make_plugin(tmp_path)
    plugin._communitydragon_skins = lambda **_kwargs: [
        {"id": 103001, "championId": 103, "name": "Old Ahri", "releaseDate": "2011-12-14"},
        {"id": 92002, "championId": 92, "name": "New Riven", "releaseDate": "2026-06-01"},
        {"id": 157001, "championId": 157, "name": "Newest Yasuo", "releaseDate": "2026-06-03"},
    ]

    pool = plugin._skin_art_pool(
        [],
        {
            "version": "16.11.1",
            "by_key": {
                "103": {"id": "Ahri", "name": "Ahri"},
                "92": {"id": "Riven", "name": "Riven"},
                "157": {"id": "Yasuo", "name": "Yasuo"},
            },
        },
        {"includeLatestSkins": "false"},
    )

    assert [item["id"] for item in pool] == ["Yasuo:1", "Riven:2", "Ahri:1"]
    assert all(item["pool_source"] == "catalog" for item in pool)

def test_skin_art_pool_dedupes_owned_and_latest_skins(tmp_path):
    plugin = make_plugin(tmp_path)
    plugin._communitydragon_skins = lambda **_kwargs: [
        {"id": 103001, "championId": 103, "name": "Ahri Skin", "releaseDate": "2026-06-03"},
        {"id": 92002, "championId": 92, "name": "Riven Skin", "releaseDate": "2026-06-01"},
    ]

    pool = plugin._skin_art_pool(
        [],
        {
            "version": "16.11.1",
            "by_key": {
                "103": {"id": "Ahri", "name": "Ahri"},
                "92": {"id": "Riven", "name": "Riven"},
            },
        },
        {"ownedSkinIds": "Ahri:1", "includeLatestSkins": "true", "latestSkinCount": "2"},
    )

    assert [item["id"] for item in pool] == ["Ahri:1", "Riven:2"]
    assert pool[0]["pool_source"] == "owned"


def test_skin_art_choice_rotates_without_immediate_repeat(tmp_path):
    plugin = make_plugin(tmp_path)
    data = {
        "account": {"puuid": "rotation-test"},
        "skin_art_pool": [
            {"id": "Ahri:1", "splash_url": "https://example.test/Ahri_1.jpg"},
            {"id": "Riven:2", "splash_url": "https://example.test/Riven_2.jpg"},
        ],
    }

    first = plugin._choose_skin_art(data)
    second = plugin._choose_skin_art(data)

    assert first["id"] != second["id"]


def test_skin_art_choice_rotates_through_existing_pool_in_order(tmp_path):
    plugin = make_plugin(tmp_path)
    data = {
        "account": {"puuid": "ordered-rotation-test"},
        "skin_art_pool": [
            {"id": "Ahri:1", "splash_url": "https://example.test/Ahri_1.jpg"},
            {"id": "Riven:2", "splash_url": "https://example.test/Riven_2.jpg"},
            {"id": "Yasuo:3", "splash_url": "https://example.test/Yasuo_3.jpg"},
        ],
    }

    selected = [plugin._choose_skin_art(data)["id"] for _ in range(4)]

    assert selected == ["Ahri:1", "Riven:2", "Yasuo:3", "Ahri:1"]


def test_skin_art_choice_restarts_when_catalog_pool_changes(tmp_path):
    plugin = make_plugin(tmp_path)
    data = {
        "account": {"puuid": "catalog-change-test"},
        "skin_art_pool": [
            {"id": "Ahri:1", "splash_url": "https://example.test/Ahri_1.jpg"},
            {"id": "Riven:2", "splash_url": "https://example.test/Riven_2.jpg"},
        ],
    }

    first = plugin._choose_skin_art(data)
    data["skin_art_pool"] = [
        {"id": "Mel:1", "splash_url": "https://example.test/Mel_1.jpg"},
        {"id": "Ahri:1", "splash_url": "https://example.test/Ahri_1.jpg"},
        {"id": "Riven:2", "splash_url": "https://example.test/Riven_2.jpg"},
    ]
    second = plugin._choose_skin_art(data)

    assert first["id"] == "Ahri:1"
    assert second["id"] == "Mel:1"


def test_rank_emblem_url_uses_communitydragon_shared_image(tmp_path):
    plugin = make_plugin(tmp_path)

    url = plugin._rank_emblem_url({"tier": "GRANDMASTER"})

    assert url == "https://raw.communitydragon.org/latest/plugins/rcp-fe-lol-shared-components/global/default/images/grandmaster.png"
    assert plugin._rank_emblem_url({"tier": "UNRANKED"}) == ""


class _RiotResponse:
    def __init__(self, payload):
        self.status_code = 200 if payload is not None else 404
        self._payload = payload

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _RiotSession:
    """An account with one mastered champion per Riot ID; every other endpoint has nothing."""

    def __init__(self, mastered):
        self.mastered = mastered

    def get(self, url, **_kwargs):
        if "/riot/account/" in url:
            name = url.rsplit("/", 2)[1]
            return _RiotResponse({"puuid": f"puuid-{name}", "gameName": name, "tagLine": "KR1"})
        if "/champion-masteries/" in url:
            name = url.split("/by-puuid/puuid-")[1].split("/")[0]
            return _RiotResponse([{"championId": self.mastered[name], "championLevel": 7, "championPoints": 900}])
        return _RiotResponse(None)


def _catalogue_plugin(tmp_path, monkeypatch, champion_count=40, skins_per_champion=6):
    plugin = make_plugin(tmp_path)
    by_key = {
        str(number): {"id": f"Champ{number}", "key": str(number), "name": f"英雄{number}", "title": "称号",
                      "icon_url": f"https://example.test/16.21.1/img/champion/Champ{number}.png"}
        for number in range(1, champion_count + 1)
    }
    champions = {"version": "16.21.1", "by_key": by_key,
                 "by_id": {row["id"].lower(): row for row in by_key.values()}, "profile_icon_base": ""}
    records = [
        {"id": number * 1000 + skin, "championId": number, "name": f"Skin {number}-{skin}",
         "releaseDate": f"2026-{1 + number % 12:02d}-{1 + skin:02d}",
         "splashPath": f"/lol-game-data/assets/ASSETS/Characters/Champ{number}/Skins/Skin{skin}/splash.jpg"}
        for number in range(1, champion_count + 1) for skin in range(1, skins_per_champion + 1)
    ]
    plugin._dragon_champions = lambda: champions
    plugin._communitydragon_skins = lambda **_kwargs: records
    plugin._dragon_champion_detail = lambda champion_key, version: {
        "skins": [{"name": "default", "num": 0}, {"name": f"{champion_key} One", "num": 1}]}
    monkeypatch.setattr(lol_info_module, "get_http_session", lambda: _RiotSession({"Faker": 3, "Chovy": 7}))
    return plugin, champions, len(records)


def _player_settings(name):
    return {"apiKey": "test-key", "gameName": name, "tagLine": "KR1"}


def test_players_share_one_stored_catalogue_and_champion_table(tmp_path, monkeypatch):
    plugin, champions, catalogue_size = _catalogue_plugin(tmp_path, monkeypatch)

    faker = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    chovy = plugin._fetch_dashboard_data(_player_settings("Chovy"), FakeDeviceConfig())

    # Each player's data holds only the skins of that player's champions and names the shared files.
    assert [item["id"] for item in faker["skin_art_pool"]] == ["Champ3:1"]
    assert [item["id"] for item in chovy["skin_art_pool"]] == ["Champ7:1"]
    assert faker["champions"] == chovy["champions"] == {}
    assert faker["skin_art_shared"] == chovy["skin_art_shared"]
    assert faker["champions_shared"] == chovy["champions_shared"]
    assert sorted(path.name for path in tmp_path.glob("shared_*.json")) == sorted(
        [faker["skin_art_shared"], faker["champions_shared"], plugin._skin_index_name(faker["skin_art_shared"])])
    assert len(json.dumps(plugin._json_safe(faker))) < 4096
    assert len(json.loads((tmp_path / faker["skin_art_shared"]).read_text(encoding="utf-8"))) == catalogue_size

    # The page still draws from the whole pool, in the order it had when stored in one piece.
    expected = plugin._skin_art_pool(faker["featured_champions"], champions, _player_settings("Faker"))
    assert len(expected) == catalogue_size
    assert [item["pool_source"] for item in expected[:9]] == ["latest"] * 8 + ["featured"]
    shown = [plugin._choose_skin_art(faker)["id"] for _ in range(len(expected))]
    assert shown == [item["id"] for item in expected]
    assert plugin._data_champions(faker) == champions


def test_player_data_cached_with_the_catalogue_inside_is_read_as_before(tmp_path, monkeypatch):
    plugin, champions, _catalogue_size = _catalogue_plugin(tmp_path, monkeypatch, champion_count=3, skins_per_champion=2)
    pool = plugin._skin_art_pool([], champions, _player_settings("Faker"))
    kept = {"account": {"puuid": "kept"}, "skin_art_pool": pool, "champions": champions}

    assert [plugin._choose_skin_art(kept)["id"] for _ in pool] == [item["id"] for item in pool]
    assert plugin._data_champions(kept) == champions
    assert not list(tmp_path.glob("shared_*.json"))


def test_a_lost_shared_file_leaves_the_players_own_skins_until_the_next_fetch(tmp_path, monkeypatch):
    plugin, champions, catalogue_size = _catalogue_plugin(tmp_path, monkeypatch)
    data = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    for path in tmp_path.glob("shared_*.json"):
        path.unlink()

    assert plugin._choose_skin_art(data)["id"] == "Champ3:1"
    assert plugin._data_champions(data) == {}
    # A name that is not one of the shared files is never opened.
    (tmp_path / "other.json").write_text('[{"id": "X:1", "splash_url": "u"}]', encoding="utf-8")
    assert plugin._read_shared("other.json", []) == []

    again = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())

    assert again["skin_art_shared"] == data["skin_art_shared"]
    assert len({plugin._choose_skin_art(again)["id"] for _ in range(catalogue_size)}) == catalogue_size
    assert plugin._data_champions(again) == champions


def test_reading_a_shared_file_counts_it_as_in_use(tmp_path, monkeypatch):
    plugin, _champions, _catalogue_size = _catalogue_plugin(tmp_path, monkeypatch)
    data = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    old = time.time() - 3 * 24 * 60 * 60
    paths = [tmp_path / data["skin_art_shared"], tmp_path / data["champions_shared"]]
    for path in paths:
        os.utime(path, (old, old))

    plugin._choose_skin_art(data)
    plugin._data_champions(data)

    assert all(path.stat().st_mtime > old + 24 * 60 * 60 for path in paths)
    # A fetch that finds the files already there leaves their content alone and counts them as used.
    before = [path.read_bytes() for path in paths]
    for path in paths:
        os.utime(path, (old, old))
    plugin._fetch_dashboard_data(_player_settings("Chovy"), FakeDeviceConfig())
    assert [path.read_bytes() for path in paths] == before
    assert all(path.stat().st_mtime > old + 24 * 60 * 60 for path in paths)


class _CatalogueSession(_RiotSession):
    """The Riot answers of ``_RiotSession`` plus the CommunityDragon skin catalogue."""

    def __init__(self, mastered, records):
        super().__init__(mastered)
        self.records = records
        self.catalogue_fetches = 0

    def get(self, url, **kwargs):
        if url == lol_info_module.CDRAGON_SKINS_URL:
            self.catalogue_fetches += 1
            return _RiotResponse(list(self.records))
        return super().get(url, **kwargs)


def _stored_catalogue_plugin(tmp_path, monkeypatch):
    """A plugin whose catalogue comes from the network and its file, with every reading counted."""
    plugin, champions, _size = _catalogue_plugin(tmp_path, monkeypatch, champion_count=6, skins_per_champion=3)
    records = plugin._communitydragon_skins()
    del plugin._communitydragon_skins
    session = _CatalogueSession({"Faker": 3, "Chovy": 5}, records)
    monkeypatch.setattr(lol_info_module, "get_http_session", lambda: session)
    readings = []
    read_catalogue = plugin._communitydragon_skins

    def counted(**kwargs):
        readings.append(kwargs)
        return read_catalogue(**kwargs)

    plugin._communitydragon_skins = counted
    return plugin, champions, session, readings


def test_an_unchanged_catalogue_is_not_read_again_for_the_next_player(tmp_path, monkeypatch):
    plugin, _champions, session, readings = _stored_catalogue_plugin(tmp_path, monkeypatch)

    faker = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    pool_path = tmp_path / faker["skin_art_shared"]
    stored = pool_path.read_bytes()
    old = time.time() - 3 * 24 * 60 * 60
    os.utime(pool_path, (old, old))
    chovy = plugin._fetch_dashboard_data(_player_settings("Chovy"), FakeDeviceConfig())

    assert chovy["skin_art_shared"] == faker["skin_art_shared"]
    assert (len(readings), session.catalogue_fetches) == (1, 1)
    # The reused file is left as it is and counted as used.
    assert pool_path.read_bytes() == stored
    assert pool_path.stat().st_mtime > old + 24 * 60 * 60
    assert [item["id"] for item in chovy["skin_art_pool"]] == ["Champ5:1"]


def test_a_changed_catalogue_file_builds_the_skin_pool_again(tmp_path, monkeypatch):
    plugin, _champions, session, readings = _stored_catalogue_plugin(tmp_path, monkeypatch)
    first = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    catalogue = tmp_path / lol_info_module.SKIN_CATALOGUE_FILE
    kept = json.loads(catalogue.read_text(encoding="utf-8"))
    kept["records"] = kept["records"][:-1]
    catalogue.write_text(json.dumps(kept), encoding="utf-8")

    second = plugin._fetch_dashboard_data(_player_settings("Chovy"), FakeDeviceConfig())

    assert len(readings) == 2 and session.catalogue_fetches == 1
    assert second["skin_art_shared"] != first["skin_art_shared"]
    assert len(json.loads((tmp_path / second["skin_art_shared"]).read_text(encoding="utf-8"))) == len(kept["records"])
    # The new pool is the one reused from then on.
    third = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    assert third["skin_art_shared"] == second["skin_art_shared"] and len(readings) == 2


def test_the_skin_pool_is_built_again_when_its_file_settings_or_champions_differ(tmp_path, monkeypatch):
    plugin, champions, _session, readings = _stored_catalogue_plugin(tmp_path, monkeypatch)
    first = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())

    (tmp_path / first["skin_art_shared"]).unlink()
    again = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    assert again["skin_art_shared"] == first["skin_art_shared"] and len(readings) == 2
    assert (tmp_path / first["skin_art_shared"]).is_file()
    _keep_as_player_data(plugin, tmp_path, "a", again)

    owned = plugin._fetch_dashboard_data({**_player_settings("Faker"), "ownedSkinIds": "Champ2:3"}, FakeDeviceConfig())
    assert len(readings) == 3
    assert json.loads((tmp_path / owned["skin_art_shared"]).read_text(encoding="utf-8"))[0]["pool_source"] == "owned"
    # Both sets of settings keep their own stored pool.
    plugin._fetch_dashboard_data(_player_settings("Chovy"), FakeDeviceConfig())
    assert len(readings) == 3

    renamed = json.loads(json.dumps(champions))
    renamed["by_key"]["2"]["name"] = "新名字"
    plugin._dragon_champions = lambda: renamed
    changed = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    assert len(readings) == 4 and changed["skin_art_shared"] != first["skin_art_shared"]


def test_an_old_or_force_refreshed_catalogue_is_fetched_and_read_again(tmp_path, monkeypatch):
    plugin, _champions, session, readings = _stored_catalogue_plugin(tmp_path, monkeypatch)
    plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    catalogue = tmp_path / lol_info_module.SKIN_CATALOGUE_FILE

    plugin._fetch_dashboard_data({**_player_settings("Faker"), "forceRefresh": "true"}, FakeDeviceConfig())
    assert (len(readings), session.catalogue_fetches) == (2, 2)

    aged = json.loads(catalogue.read_text(encoding="utf-8"))
    aged["updated_ts"] -= 7 * 60 * 60
    catalogue.write_text(json.dumps(aged), encoding="utf-8")
    os.utime(catalogue, (aged["updated_ts"], aged["updated_ts"]))
    plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    assert (len(readings), session.catalogue_fetches) == (3, 3)
    plugin._fetch_dashboard_data(_player_settings("Chovy"), FakeDeviceConfig())
    assert (len(readings), session.catalogue_fetches) == (3, 3)


def _count_whole_pool_reads(plugin, pool_name):
    reads = []
    read_shared = plugin._read_shared

    def counted(name, default):
        if name == pool_name:
            reads.append(name)
        return read_shared(name, default)

    plugin._read_shared = counted
    return reads


def test_a_page_picks_its_skin_from_the_index_and_reads_only_that_entry(tmp_path, monkeypatch):
    plugin, champions, catalogue_size = _catalogue_plugin(tmp_path, monkeypatch)
    settings = {**_player_settings("Faker"), "ownedSkinIds": "Champ9:4, Nobody:7"}
    data = plugin._fetch_dashboard_data(settings, FakeDeviceConfig())
    pool_path = tmp_path / data["skin_art_shared"]
    index_path = tmp_path / plugin._skin_index_name(data["skin_art_shared"])
    expected = plugin._skin_art_pool(data["featured_champions"], champions, settings)
    # The pool file keeps the name and text it had when written as one list.
    text = json.dumps(json.loads(pool_path.read_text(encoding="utf-8")), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    assert pool_path.read_text(encoding="utf-8") == text
    assert data["skin_art_shared"] == plugin._store_shared("skin_art", json.loads(text))
    assert index_path.stat().st_size * 4 < pool_path.stat().st_size
    reads = _count_whole_pool_reads(plugin, data["skin_art_shared"])
    old = time.time() - 3 * 24 * 60 * 60
    for path in (pool_path, index_path):
        os.utime(path, (old, old))

    shown = [plugin._choose_skin_art(data) for _ in range(len(expected) + 1)]

    assert shown == expected + expected[:1]
    assert len(expected) == catalogue_size + 1 and reads == []
    assert all(path.stat().st_mtime > old + 24 * 60 * 60 for path in (pool_path, index_path))


def test_a_stored_pool_without_a_fitting_index_is_read_whole_in_the_same_order(tmp_path, monkeypatch):
    plugin, champions, _catalogue_size = _catalogue_plugin(tmp_path, monkeypatch, champion_count=4, skins_per_champion=2)
    data = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    index_path = tmp_path / plugin._skin_index_name(data["skin_art_shared"])
    index_text = index_path.read_text(encoding="utf-8")
    expected = plugin._skin_art_pool(data["featured_champions"], champions, _player_settings("Faker"))
    reads = _count_whole_pool_reads(plugin, data["skin_art_shared"])

    def one_round(puuid):
        player = {**data, "account": {"puuid": puuid}}
        return [plugin._choose_skin_art(player) for _ in expected]

    index_path.unlink()
    assert one_round("no-index") == expected and len(reads) == len(expected)
    # An index written for another file, or one that is not an index at all, is not used.
    index = json.loads(index_text)
    index["entries"][0][3] += 1
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert one_round("wrong-lengths") == expected
    index_path.write_text("[1, 2]", encoding="utf-8")
    assert one_round("not-an-index") == expected
    # Lengths that add up but point between entries: the entry is found by its id in the whole file.
    index = json.loads(index_text)
    index["entries"][0][3] += 1
    index["entries"][1][3] -= 1
    index_path.write_text(json.dumps(index), encoding="utf-8")
    assert one_round("shifted") == expected


def test_a_pool_the_index_cannot_describe_gets_no_index(tmp_path):
    plugin = make_plugin(tmp_path)
    pool = [{"id": "Ahri:1", "champion_key": "Ahri", "skin_num": 1, "pool_source": "catalog", "splash_url": "u1"},
            {"id": "odd", "champion_key": "Riven", "skin_num": 2, "pool_source": "catalog", "splash_url": "u2"}]

    name = plugin._store_skin_pool(pool)

    assert [path.name for path in tmp_path.glob("shared_*.json")] == [name]
    data = {"account": {"puuid": "odd"}, "skin_art_pool": [], "skin_art_shared": name}
    assert [plugin._choose_skin_art(data)["id"] for _ in range(3)] == ["Ahri:1", "odd", "Ahri:1"]


def _rotation_pool(*ids):
    return [{"id": item_id, "splash_url": f"https://example.test/{item_id}.jpg"} for item_id in ids]


def test_rotation_state_names_its_pool_by_a_digest_instead_of_listing_the_ids(tmp_path):
    plugin = make_plugin(tmp_path)
    data = {"account": {"puuid": "digest"}, "skin_art_pool": _rotation_pool(*[f"Champ{n}:1" for n in range(400)])}
    state_path = plugin._skin_art_rotation_path(data)

    assert [plugin._choose_skin_art(data)["id"] for _ in range(3)] == ["Champ0:1", "Champ1:1", "Champ2:1"]

    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state_path.stat().st_size < 300
    assert (state["last"], state["index"], state["pool_size"]) == ("Champ2:1", 2, 400)
    # The same ids in another order, or one more id, are another pool: the rotation starts over.
    data["skin_art_pool"] = _rotation_pool("Champ1:1", "Champ0:1", *[f"Champ{n}:1" for n in range(2, 400)])
    assert plugin._choose_skin_art(data)["id"] == "Champ1:1"
    assert plugin._choose_skin_art(data)["id"] == "Champ0:1"
    data["skin_art_pool"] = data["skin_art_pool"] + _rotation_pool("New:1")
    assert plugin._choose_skin_art(data)["id"] == "Champ1:1"


def test_rotation_state_that_lists_the_pool_ids_is_continued_and_rewritten(tmp_path):
    plugin = make_plugin(tmp_path)
    data = {"account": {"puuid": "listed"}, "skin_art_pool": _rotation_pool("Ahri:1", "Riven:2", "Yasuo:3")}
    state_path = plugin._skin_art_rotation_path(data)
    listed = {"last": "Riven:2", "index": 1, "recent": ["Ahri:1", "Riven:2"],
              "pool_ids": ["Ahri:1", "Riven:2", "Yasuo:3"], "pool_size": 3, "updated_ts": 1.0}
    state_path.write_text(json.dumps(listed), encoding="utf-8")

    assert plugin._choose_skin_art(data)["id"] == "Yasuo:3"
    assert "pool_ids" not in json.loads(state_path.read_text(encoding="utf-8"))
    assert plugin._choose_skin_art(data)["id"] == "Ahri:1"

    # A listed pool that differs from the present one starts over, as a digest that differs does.
    state_path.write_text(json.dumps({**listed, "pool_ids": ["Riven:2", "Ahri:1", "Yasuo:3"]}), encoding="utf-8")
    assert plugin._choose_skin_art(data)["id"] == "Ahri:1"
    # A state with neither goes on from the skin it showed last.
    state_path.write_text(json.dumps({"last": "Riven:2"}), encoding="utf-8")
    assert plugin._choose_skin_art(data)["id"] == "Yasuo:3"


def _keep_as_player_data(plugin, tmp_path, key, data):
    (tmp_path / f"{key * 24}.json").write_text(
        json.dumps({"schema": STYLE_VERSION, "data": plugin._json_safe(data)}), encoding="utf-8")


def test_shared_files_no_player_names_are_removed_when_a_pool_is_stored(tmp_path, monkeypatch):
    plugin, champions, session, _readings = _stored_catalogue_plugin(tmp_path, monkeypatch)
    faker = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    _keep_as_player_data(plugin, tmp_path, "a", faker)
    first = {faker["skin_art_shared"], faker["champions_shared"], plugin._skin_index_name(faker["skin_art_shared"])}
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    bystanders = [tmp_path / "shared_notes.json", tmp_path / "shared_skin_art_0123456789abcdef.json.bak",
                  outside / "shared_skin_art_0123456789abcdef.json", tmp_path / "shared_champions_0123456789abcdef.json"]
    for path in bystanders[:3]:
        path.write_text("[]", encoding="utf-8")
    bystanders[3].mkdir()

    # A new catalogue and champion table: Chovy's data names new files, Faker's still names the first.
    session.records = session.records[:-1]
    renamed = json.loads(json.dumps(champions))
    renamed["by_key"]["2"]["name"] = "新名字"
    plugin._dragon_champions = lambda: renamed
    chovy = plugin._fetch_dashboard_data({**_player_settings("Chovy"), "forceRefresh": "true"}, FakeDeviceConfig())
    _keep_as_player_data(plugin, tmp_path, "b", chovy)
    second = {chovy["skin_art_shared"], chovy["champions_shared"], plugin._skin_index_name(chovy["skin_art_shared"])}
    assert not first & second
    assert {path.name for path in tmp_path.glob("shared_*_*.json") if path.is_file()} == first | second
    assert len({item["id"] for item in (plugin._choose_skin_art(faker) for _ in range(30))}) == 18

    # Once Faker's data names the new files too, the next stored pool leaves only those.
    faker = plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    _keep_as_player_data(plugin, tmp_path, "a", faker)
    plugin._fetch_dashboard_data({**_player_settings("Chovy"), "forceRefresh": "true"}, FakeDeviceConfig())

    assert {path.name for path in tmp_path.glob("shared_*_*.json") if path.is_file()} == second
    assert all(path.exists() for path in bystanders)


def test_no_shared_file_is_removed_when_a_players_data_cannot_be_read(tmp_path, monkeypatch):
    plugin, _champions, _size = _catalogue_plugin(tmp_path, monkeypatch, champion_count=3, skins_per_champion=2)
    stale = tmp_path / "shared_skin_art_0123456789abcdef.json"
    stale.write_text("[]", encoding="utf-8")
    (tmp_path / ("c" * 24 + ".json")).write_bytes(bytes([255, 254, 32, 110]))

    plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    assert stale.exists()

    (tmp_path / ("c" * 24 + ".json")).unlink()
    plugin._fetch_dashboard_data(_player_settings("Faker"), FakeDeviceConfig())
    assert not stale.exists()


def test_a_page_cleans_the_image_cache_once_and_keeps_every_image_it_loaded(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    cleanups = []
    monkeypatch.setattr(lol_info_module, "cached_resource_image",
                        lambda path, fetch, **_kwargs: Image.new("RGB", (4, 4)))
    monkeypatch.setattr(lol_info_module, "prune_resource_images",
                        lambda directory, **kwargs: cleanups.append((directory, set(kwargs["protected"]))))
    urls = ["https://example.test/a.png", "https://example.test/b.png", "https://example.test/a.png"]

    with plugin._one_image_cleanup():
        for url in urls:
            assert plugin._image_from_url(url) is not None
        assert cleanups == []
    assert cleanups == [(tmp_path, {plugin._image_cache_path(url) for url in urls})]

    # A page that loaded nothing cleans nothing; an image loaded outside a page is cleaned up after at once.
    with plugin._one_image_cleanup():
        pass
    plugin._image_from_url(urls[1])
    assert cleanups[1:] == [(tmp_path, {plugin._image_cache_path(urls[1])})]


def test_champion_detail_keeps_only_the_skins_and_the_catalogue_is_stored_compact(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    skins = [{"id": "103000", "num": 0, "name": "default"}, {"id": "103001", "num": 1, "name": "王朝阿狸"}]
    records = [{"id": 103001, "championId": 103, "name": "Dynasty Ahri"}]

    class Session:
        def get(self, url, **_kwargs):
            if url == lol_info_module.CDRAGON_SKINS_URL:
                return _RiotResponse(records)
            return _RiotResponse({"data": {"Ahri": {"id": "Ahri", "lore": "x" * 5000, "spells": [{}] * 4, "skins": skins}}})

    monkeypatch.setattr(lol_info_module, "get_http_session", lambda: Session())

    assert plugin._dragon_champion_detail("Ahri", "16.21.1") == {"skins": skins}
    stored = tmp_path / "ddragon_champion_16.21.1_Ahri_zh.json"
    assert json.loads(stored.read_text(encoding="utf-8"))["detail"] == {"skins": skins}
    # A whole document stored before is read as it is.
    whole = {"updated_ts": time.time(), "detail": {"id": "Ahri", "lore": "old", "skins": skins[:1]}}
    stored.write_text(json.dumps(whole), encoding="utf-8")
    assert plugin._dragon_champion_detail("Ahri", "16.21.1")["skins"] == skins[:1]

    assert plugin._communitydragon_skins() == records
    text = (tmp_path / lol_info_module.SKIN_CATALOGUE_FILE).read_text(encoding="utf-8")
    assert len(text.splitlines()) == 1 and json.loads(text)["records"] == records
    monkeypatch.setattr(lol_info_module, "get_http_session", lambda: None)
    assert plugin._communitydragon_skins() == records
