"""What one Steam Charts refresh downloads, parses and encodes."""

import base64
import random
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import plugins.steam_charts.steam_charts as module  # noqa: E402
from plugins.steam_charts.steam_charts import SteamCharts  # noqa: E402
from runtime.refresh_contracts import TaskCancelled  # noqa: E402

HOUR = 3_600_000
HOMEPAGE = """
<table id="trending-recent"><tr><td><a href="/app/730">CS2</a></td><td>+5%</td><td></td><td>1,000</td></tr></table>
<table id="top-games"><tr><td>1.</td><td><a href="/app/570">Dota 2</a></td><td>2,000</td><td></td><td>3,000</td>
<td>9</td></tr></table>
"""


@pytest.fixture(autouse=True)
def _no_kept_store_details():
    module._STORE_DETAILS.clear()
    yield
    module._STORE_DETAILS.clear()


def _plugin(tmp_path=None):
    plugin = SteamCharts({"id": "steam_charts"})
    if tmp_path is not None:
        plugin.cache_dir = lambda **kwargs: tmp_path
    return plugin


def _figures_scanned_separately(data, sparkline_hours, include_change):
    """The figures as six separate scans of the series work them out."""
    latest = data[-1][0]
    window = [p for p in data if p[0] >= latest - sparkline_hours * HOUR]
    current = window[-1][1] if window else data[-1][1]
    change = base = None
    if include_change and len(data) >= 2:
        target = min(data, key=lambda p: abs(p[0] - (latest - 24 * HOUR)))
        base = target[1]
        if target[1] > 0:
            change = (current - target[1]) / target[1] * 100
    day = [p[1] for p in data if p[0] >= latest - 24 * HOUR] or [current]
    month = [p[1] for p in data if p[0] >= latest - 30 * 24 * HOUR]
    peak = max(data, key=lambda p: p[1])
    return {"current_players": current, "change_24h": change, "peak_24h": max(day), "peak_all": peak[1],
            "peak_all_ts": peak[0], "avg_30d": round(sum(month) / len(month)) if month else None,
            "spark_base": base, "window": window}


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("hours,style,change", [(48, "line", True), (48, "line", False), (720, "bars", False)])
def test_one_pass_over_a_chart_gives_the_figures_of_separate_scans(monkeypatch, seed, hours, style, change):
    rng = random.Random(seed)
    start = 1_700_000_000_000
    # Uneven gaps, repeated peaks, zero counts and (odd seeds) out-of-order points.
    data, at = [], start
    for _ in range(rng.choice((1, 2, 30, 900, 2400))):
        at += rng.choice((HOUR, HOUR, 10 * 60_000, 26 * HOUR))
        data.append([at, rng.choice((0, 5, 5, 700, 700, rng.randrange(1000)))])
    if seed % 2 and len(data) > 3:
        head = data[:-1]
        rng.shuffle(head)
        data = head + data[-1:]
    monkeypatch.setattr(module, "get_http_client",
                        lambda: SimpleNamespace(request_json=lambda *a, **k: SimpleNamespace(data=data)))
    monkeypatch.setattr(module.steamcharts_rate_limiter, "wait", lambda: None)
    plugin = _plugin()

    stats = plugin._fetch_chart_stats(730, sparkline_hours=hours, include_change=change, sparkline_style=style)

    expected = _figures_scanned_separately(data, hours, change)
    window = expected.pop("window")
    assert {key: stats[key] for key in expected} == expected
    assert stats["sparkline_svg"] == SteamCharts._generate_sparkline_svg(window, chart_style=style)
    assert stats["spark"] == SteamCharts._spark_values(window, daily=style == "bars")


def test_chart_figures_are_kept_45_minutes_per_app_and_window(monkeypatch, tmp_path):
    plugin = _plugin(tmp_path)
    now = [1_800_000_000.0]
    asked = []
    monkeypatch.setattr(module.time, "time", lambda: now[0])

    def stats(app_id, hours, include_change, style):
        asked.append((app_id, hours, style))
        return {} if app_id == 13 else {"current_players": app_id, "sparkline_svg": None, "spark": [1, 2]}

    monkeypatch.setattr(plugin, "_fetch_chart_stats", stats)

    first = plugin._fetch_chart_data_batch([730, 570, 13], sparkline_hours=48, include_change=True)
    assert sorted(asked) == [(13, 48, "line"), (570, 48, "line"), (730, 48, "line")]
    now[0] += 44 * 60
    asked.clear()
    again = plugin._fetch_chart_data_batch([730, 570, 13], sparkline_hours=48, include_change=True)
    # A failed download keeps nothing, so only that game is asked for again.
    assert asked == [(13, 48, "line")] and again == first
    assert again[730] == {"current_players": 730, "sparkline_svg": None, "spark": [1, 2]}
    # Another window of the same app is its own entry and does not displace the first.
    asked.clear()
    plugin._fetch_chart_data_batch([730], sparkline_hours=720, sparkline_style="bars")
    assert asked == [(730, 720, "bars")]
    asked.clear()
    plugin._fetch_chart_data_batch([730], sparkline_hours=48, include_change=True)
    assert asked == []
    now[0] += 2 * 60
    plugin._fetch_chart_data_batch([730, 570], sparkline_hours=48, include_change=True)
    assert sorted(asked) == [(570, 48, "line"), (730, 48, "line")]


def test_unreadable_or_malformed_kept_chart_figures_are_downloaded_again(monkeypatch, tmp_path):
    plugin = _plugin(tmp_path)
    asked = []
    monkeypatch.setattr(plugin, "_fetch_chart_stats",
                        lambda app_id, *args: asked.append(app_id) or {"current_players": 1})
    for text in ("not json", "[]", '{"730:48:0:line": {"at": "soon", "stats": {"current_players": 9}}}',
                 '{"730:48:0:line": {"at": 99999999999, "stats": {"current_players": 9}}}'):
        (tmp_path / module.CHART_STATS_FILE).write_text(text, encoding="utf-8")
        assert plugin._fetch_chart_data_batch([730]) == {730: {"current_players": 1}}
    assert asked == [730] * 4


def test_combined_page_downloads_the_homepage_once(monkeypatch, tmp_path):
    plugin = _plugin(tmp_path)
    requests = []

    class Client:
        def request_text(self, method, url, **kwargs):
            requests.append(url)
            return SimpleNamespace(data=HOMEPAGE)

    monkeypatch.setattr(module, "get_http_client", Client)
    monkeypatch.setattr(module.steamcharts_rate_limiter, "wait", lambda: None)
    monkeypatch.setattr(plugin, "_fetch_chart_data_batch", lambda *args, **kwargs: {})
    monkeypatch.setattr(plugin, "_apply_store_metadata", lambda games, **_options: None)
    monkeypatch.setattr(plugin, "_studio_wordmark", lambda name, state, budget: ("", budget))

    groups = plugin._fetch_combined_chart_groups(5, show_images=False)

    assert requests == [module.STEAMCHARTS_HOME_URL]
    assert [[game["app_id"] for game in group["games"]] for group in groups] == [[730], [570]]
    # Outside the combined page every call downloads its own copy.
    plugin._scrape_steamcharts_trending(1)
    plugin._scrape_steamcharts_top_games(1)
    assert len(requests) == 3


@pytest.mark.parametrize("include_images", [True, False])
def test_combined_boards_share_details_and_art_but_keep_each_rows_metrics(monkeypatch, tmp_path, include_images):
    plugin = _plugin(tmp_path)
    lookups, covers, studios = [], [], []

    def games(source, _count):
        return [{"app_id": app, "name": f"{source} {app}", "rank": i, "current_players": count,
                 "current_players_fmt": str(count), "change_24h_fmt": "+5%", "peak_players_fmt": "1000"}
                for i, (app, count) in enumerate([(730, 50), (570, 75)], 1)]

    def details(app, language):
        lookups.append((app, language))
        return {} if app == 570 else {"name": "Game", "header_image": "https://example.test/730"}

    def get_cover(app, _primary, _secondary):
        covers.append(app)
        return f"cover-{app}"

    def clans(rows, items, state):
        studios.append(len({row["app_id"] for row in rows}))
        return {str(row["app_id"]): "one-studio" for row in rows}

    monkeypatch.setattr(plugin, "_fetch_games", games)
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", details)
    monkeypatch.setattr(plugin, "_resolve_cover_image", get_cover)
    monkeypatch.setattr(plugin, "_developer_clans", clans)
    monkeypatch.setattr(plugin, "_studio_logo", lambda *args: (studios.append("logo") or "data:sample", 0))
    monkeypatch.setattr(plugin, "_studio_wordmark", lambda name, state, budget: ("", budget))
    for _ in range(2):
        lookups.clear()
        covers.clear()
        studios.clear()
        boards = plugin._fetch_combined_chart_groups(5, show_images=include_images)
        first, second = [group["games"] for group in boards]
        assert [[row["app_id"] for row in group] for group in (first, second)] == [[730, 570], [570, 730]]
        assert first[1]["name"] != second[0]["name"]
        assert first[0]["store"] is not second[1]["store"]
        assert len(lookups) == len(set(lookups)) == 4
        assert covers == ([730, 570] if include_images else [])
        assert studios == ([2, "logo"] if include_images else [])
        if include_images:
            assert first[0]["image"] == second[1]["image"] == "cover-730"
            # Only the movers' rows show a studio, so only they are given its mark.
            assert first[1]["store"]["studio_logo"] and "studio_logo" not in second[0]["store"]


def test_cancelling_the_homepage_download_is_not_reported_as_a_failed_fetch(monkeypatch):
    class Client:
        def request_text(self, *args, **kwargs):
            raise TaskCancelled("stop")

    monkeypatch.setattr(module, "get_http_client", Client)
    monkeypatch.setattr(module.steamcharts_rate_limiter, "wait", lambda: None)
    with pytest.raises(TaskCancelled):
        _plugin()._fetch_homepage("Unable to fetch")


def test_a_kept_cover_goes_out_as_its_file_bytes_and_still_opens(monkeypatch, tmp_path):
    source = BytesIO()
    Image.new("RGB", (460, 215), (200, 30, 40)).save(source, format="JPEG")
    monkeypatch.setattr(module, "get_http_client", lambda: SimpleNamespace(
        request_bytes=lambda *a, **k: SimpleNamespace(data=source.getvalue())))
    plugin = _plugin(tmp_path)
    encodes = []
    save = Image.Image.save

    def counted(self, target, *args, **kwargs):
        if isinstance(target, BytesIO):
            encodes.append(kwargs.get("format"))
        return save(self, target, *args, **kwargs)

    first = plugin._image_url_to_data_uri("https://example.test/cover.jpg")
    monkeypatch.setattr(Image.Image, "save", counted)
    second = plugin._image_url_to_data_uri("https://example.test/cover.jpg")

    kept = next(tmp_path.glob("capsule_*.png")).read_bytes()
    assert first == second == "data:image/png;base64," + base64.b64encode(kept).decode("ascii")
    assert encodes == []
    cover = SteamCharts._decode_data_image(second)
    assert cover.size == (460, 215) and cover.convert("RGB").getpixel((5, 5))[0] > 150


def test_a_kept_file_that_is_not_a_png_is_encoded_instead_of_passed_on(monkeypatch, tmp_path):
    plugin = _plugin(tmp_path)
    url = "https://example.test/cover.jpg"
    path = tmp_path / ("capsule_" + module.hashlib.sha256(url.encode("utf-8")).hexdigest() + ".png")
    Image.new("RGB", (32, 16), "blue").save(path, format="JPEG")

    uri = plugin._image_url_to_data_uri(url)

    assert base64.b64decode(uri.split(",", 1)[1]).startswith(module.PNG_SIGNATURE)


def test_store_details_come_due_a_few_at_a_time(monkeypatch):
    now = [1000.0]
    calls = []
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])

    class Client:
        def request_json(self, method, url, params, **kwargs):
            calls.append((params["appids"], params["l"]))
            return SimpleNamespace(data={params["appids"]: {"success": True, "data": {
                "steam_appid": int(params["appids"]), "name": "Game"}}})

    monkeypatch.setattr(module, "get_http_client", Client)
    pairs = [(appid, language) for appid in range(100, 110) for language in ("schinese", "english")]

    def refresh():
        calls.clear()
        for appid, language in pairs:
            assert SteamCharts._fetch_store_appdetails(appid, language)["name"] == "Game"
        return len(calls)

    assert refresh() == len(pairs)
    ttl = module.STEAM_STORE_METADATA_TTL
    lives = [SteamCharts._store_details_life(str(appid), language) for appid, language in pairs]
    assert all(ttl * 0.5 <= life <= ttl * 1.5 for life in lives) and len({round(life) for life in lives}) == len(pairs)
    now[0] += ttl * 0.5 - 1
    assert refresh() == 0
    # Hourly refreshes from then on: never the whole page at once, and every entry by 1.5 x TTL.
    per_refresh = []
    for _ in range(int(ttl // 3600) + 1):
        now[0] += 3600
        per_refresh.append(refresh())
    assert max(per_refresh) < len(pairs) / 2 and sum(per_refresh) >= len(pairs)
