"""Cover recovery at the metadata-to-render boundary, including cached misses."""
import sys
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import plugins.steam_charts.steam_charts as module
from plugins.steam_charts.steam_charts import SteamCharts
from runtime.refresh_contracts import TaskCancelled
from PIL import Image


@pytest.fixture(autouse=True)
def clear_metadata_caches():
    def clear():
        for name in ("_fetch_store_appdetails", "_fetch_store_appdetails_cached", "_fetch_store_page_images"):
            method = getattr(SteamCharts, name, None)
            if hasattr(method, "cache_clear"):
                method.cache_clear()
        module._STORE_DETAILS.clear()
    clear()
    yield
    clear()


def test_live_missing_cover_recovers_from_identity_checked_store_page(monkeypatch):
    """The live API returned a different AppID; the legacy capsule returns 404."""
    url = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/1867240/hash/header.jpg"
    requests = []

    class Client:
        def request_json(self, *args, **kwargs):
            return SimpleNamespace(data={"4840670": {"success": True, "data": {"name": "Wrong game"}}})

        def request_text(self, method, source, **kwargs):
            assert "/app/1867240/" in source
            return SimpleNamespace(data=f'<img class="game_header_image_full" src="{url}">')

    monkeypatch.setattr(module, "get_http_client", Client)
    plugin = SteamCharts({"id": "steam_charts"})

    def image(source):
        requests.append(source)
        return "data:image/png;base64,valid-cover" if source == url else ""

    monkeypatch.setattr(plugin, "_image_url_to_data_uri", image)
    games = [{"app_id": 1867240, "name": "WARDOGS"}]
    plugin._apply_store_metadata(games)
    assert games[0]["image"].startswith("data:image/"), requests
    assert games[0]["name"] == "WARDOGS"
    assert requests == [url]


@pytest.mark.parametrize("failure", ["empty", "exception"])
def test_cover_tries_next_candidate_after_download_or_negative_cache_miss(monkeypatch, failure):
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", lambda app, language: {
        "name": "Bongo Cat", "header_image": "https://example.test/broken.jpg",
        "capsule_image": "https://example.test/capsule.jpg",
    })
    calls = []

    def image(url):
        calls.append(url)
        if url.endswith("broken.jpg"):
            if failure == "exception":
                raise RuntimeError("HTTP 404")
            return ""
        return "data:image/png;base64,valid-cover"

    monkeypatch.setattr(plugin, "_image_url_to_data_uri", image)
    games = [{"app_id": 3419430, "name": "Bongo Cat"}]
    plugin._apply_store_metadata(games)
    assert games[0]["image"].startswith("data:image/"), calls
    # The sharper header art is tried first; a miss falls through to the capsule.
    assert calls == ["https://example.test/broken.jpg", "https://example.test/capsule.jpg"]


@pytest.mark.parametrize("first", ["wrong_id", "unsuccessful", "transport", "wrong_data_id"])
def test_store_metadata_failure_is_retried_on_next_refresh(monkeypatch, first):
    calls = []

    class Client:
        def request_json(self, *args, **kwargs):
            calls.append(1)
            if len(calls) == 1 or (first == "unsuccessful" and len(calls) <= 3):
                if first == "transport":
                    raise RuntimeError("connection reset")
                if first == "wrong_id":
                    return SimpleNamespace(data={"4840670": {"success": True, "data": {"name": "Wrong"}}})
                if first == "wrong_data_id":
                    return SimpleNamespace(data={"1867240": {"success": True, "data": {"steam_appid": 4840670, "name": "Wrong"}}})
                return SimpleNamespace(data={"1867240": {"success": False}})
            return SimpleNamespace(data={"1867240": {"success": True, "data": {"steam_appid": 1867240, "name": "WARDOGS"}}})

    monkeypatch.setattr(module, "get_http_client", Client)
    assert SteamCharts._fetch_store_appdetails(1867240, "english") == {}
    assert SteamCharts._fetch_store_appdetails(1867240, "english")["name"] == "WARDOGS"
    assert SteamCharts._fetch_store_appdetails(1867240, "english")["name"] == "WARDOGS"
    assert len(calls) == (4 if first == "unsuccessful" else 2)


@pytest.mark.parametrize("failure", ["absent", "transport", "page_timeout", "cdn_available", "cdn_recovered"])
def test_only_confirmed_missing_listing_and_cover_use_a_short_negative_cache(monkeypatch, failure):
    now = [0.0]
    calls = []
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(plugin, "_attach_studio_logos", lambda games, items: None)

    class Client:
        def request_json(self, *args, params, **kwargs):
            if "input_json" in params:
                return SimpleNamespace(data={"response": {}})  # the store items know nothing of it either
            calls.append((params["l"], params.get("cc")))
            if failure == "transport" and params["l"] == "english" and not now[0]:
                raise TimeoutError
            entry = {"success": True, "data": {"name": "Recovered"}} if now[0] else {"success": False}
            return SimpleNamespace(data={"8770": entry})

        def request_text(self, *args, **kwargs):
            calls.append("page")
            if failure == "page_timeout":
                raise TimeoutError
            return SimpleNamespace(data="<html></html>")

    def image(url):
        calls.append(url)
        available = failure == "cdn_available" or (failure == "cdn_recovered" and calls.count(url) > 1)
        return "data:image/png;base64,header" if available else ""

    monkeypatch.setattr(module, "get_http_client", Client)
    monkeypatch.setattr(plugin, "_image_url_to_data_uri", image)
    for refresh in range(2):
        games = [{"app_id": 8770, "name": "Chart name"}]
        plugin._apply_store_metadata(games)
        assert games[0]["name"] == "Chart name" and games[0]["_metadata_missing"] == 2
        assert bool(games[0]["image"]) == (failure == "cdn_available" or (failure == "cdn_recovered" and refresh == 1))
    assert calls.count("page") == (1 if failure in ("absent", "cdn_recovered") else 2)
    assert calls.count(("schinese", "cn")) == calls.count("page")
    assert calls.count(("english", None)) == calls.count("page")
    now[0] += module.STEAM_MISSING_COVER_TTL + 1
    plugin._apply_store_metadata(games)
    assert games[0]["name"] == "Recovered"


def test_default_region_metadata_success_needs_no_fallback(monkeypatch):
    calls = []

    class Client:
        def request_json(self, *args, **kwargs):
            calls.append(dict(kwargs["params"]))
            return SimpleNamespace(data={"2315040": {"success": True, "data": {
                "steam_appid": 2315040, "name": "火炬之光：无限",
            }}})

    monkeypatch.setattr(module, "get_http_client", Client)
    for _ in range(2):
        assert SteamCharts._fetch_store_appdetails(2315040, "schinese")["steam_appid"] == 2315040
    assert calls == [{"appids": "2315040", "l": "schinese"}]


def test_region_fallback_supplies_localized_name_cover_and_caches_without_warnings(monkeypatch, tmp_path, caplog):
    cover_url = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/2315040/hash/header.jpg"
    output = BytesIO()
    Image.new("RGB", (64, 32), "red").save(output, format="PNG")
    metadata_calls = []
    image_calls = []

    class Client:
        def request_json(self, *args, **kwargs):
            params = dict(kwargs["params"])
            if "input_json" in params:
                return SimpleNamespace(data={"response": {}})
            metadata_calls.append(params)
            assert params["appids"] == "2315040"
            if "cc" not in params:
                return SimpleNamespace(data={"2315040": {"success": False}})
            assert params["cc"] == "cn"
            name = "火炬之光：无限" if params["l"] == "schinese" else "Torchlight: Infinite"
            return SimpleNamespace(data={"2315040": {"success": True, "data": {
                "steam_appid": 2315040, "name": name, "header_image": cover_url,
            }}})

        def request_bytes(self, method, url, **kwargs):
            image_calls.append(url)
            assert url == cover_url
            return SimpleNamespace(data=output.getvalue())

    monkeypatch.setattr(module, "get_http_client", Client)
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(plugin, "cache_dir", lambda **kwargs: tmp_path)
    # The studio logos ask Steam's other services; their own tests cover them.
    monkeypatch.setattr(plugin, "_attach_studio_logos", lambda games, items: None)
    for _ in range(2):
        games = [{"app_id": 2315040, "name": "Torchlight: Infinite"}]
        plugin._apply_store_metadata(games)
        assert games[0]["name"] == "火炬之光：无限"
        assert games[0]["secondary_name"] == "Torchlight: Infinite"
        assert games[0]["_metadata_missing"] == 0
        assert games[0]["image"].startswith("data:image/png;base64,")
    assert metadata_calls == [
        {"appids": "2315040", "l": "schinese"},
        {"appids": "2315040", "l": "schinese", "cc": "cn"},
        {"appids": "2315040", "l": "english"},
        {"appids": "2315040", "l": "english", "cc": "cn"},
    ]
    assert image_calls == [cover_url]
    assert not [record for record in caplog.records if record.levelno >= 30]


@pytest.mark.parametrize("failure", ["transport", "missing_entry", "empty_data", "wrong_appid", "missing_success", "zero_success"])
def test_default_region_other_failures_do_not_trigger_region_fallback(monkeypatch, failure):
    calls = []

    class Client:
        def request_json(self, *args, **kwargs):
            calls.append(dict(kwargs["params"]))
            if failure == "transport":
                raise RuntimeError("connection reset")
            if failure == "missing_entry":
                return SimpleNamespace(data={"1974050": {"success": False}})
            if failure == "missing_success":
                return SimpleNamespace(data={"2315040": {}})
            if failure == "zero_success":
                return SimpleNamespace(data={"2315040": {"success": 0}})
            data = {} if failure == "empty_data" else {"steam_appid": 1974050, "name": "Wrong game"}
            return SimpleNamespace(data={"2315040": {"success": True, "data": data}})

    monkeypatch.setattr(module, "get_http_client", Client)
    assert SteamCharts._fetch_store_appdetails(2315040, "english") == {}
    assert calls == [{"appids": "2315040", "l": "english"}]


@pytest.mark.parametrize("failure", ["wrong_entry", "wrong_data_id", "empty_data"])
def test_region_fallback_rejects_invalid_metadata_without_caching(monkeypatch, failure):
    calls = []

    class Client:
        def request_json(self, *args, **kwargs):
            params = dict(kwargs["params"])
            calls.append(params)
            if "cc" not in params:
                return SimpleNamespace(data={"2315040": {"success": False}})
            assert params["cc"] == "cn"
            if failure == "wrong_entry":
                return SimpleNamespace(data={"1974050": {"success": True, "data": {"name": "Wrong game"}}})
            data = {} if failure == "empty_data" else {"steam_appid": 1974050, "name": "Wrong game"}
            return SimpleNamespace(data={"2315040": {"success": True, "data": data}})

    monkeypatch.setattr(module, "get_http_client", Client)
    for _ in range(2):
        assert SteamCharts._fetch_store_appdetails(2315040, "schinese") == {}
    assert [params.get("cc") for params in calls] == [None, "cn", None, "cn"]


def test_region_fallback_cancellation_propagates_without_warning(monkeypatch, caplog):
    calls = []

    class Client:
        def request_json(self, *args, **kwargs):
            params = dict(kwargs["params"])
            calls.append(params)
            if "cc" not in params:
                return SimpleNamespace(data={"2315040": {"success": False}})
            raise TaskCancelled("cancelled during region fallback")

    monkeypatch.setattr(module, "get_http_client", Client)
    with pytest.raises(TaskCancelled, match="region fallback"):
        SteamCharts._fetch_store_appdetails(2315040, "english")
    assert [params.get("cc") for params in calls] == [None, "cn"]
    assert not [record for record in caplog.records if record.levelno >= 30]


def test_successful_metadata_expires_and_refreshes_asset_urls(monkeypatch):
    now = [100.0]
    calls = []
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])

    class Client:
        def request_json(self, *args, **kwargs):
            calls.append(1)
            return SimpleNamespace(data={"1867240": {"success": True, "data": {"name": "WARDOGS", "header_image": str(len(calls))}}})

    monkeypatch.setattr(module, "get_http_client", Client)
    assert SteamCharts._fetch_store_appdetails(1867240, "english")["header_image"] == "1"
    now[0] += 24 * 3600
    assert SteamCharts._fetch_store_appdetails(1867240, "english")["header_image"] == "2"


@pytest.mark.parametrize("image_url", [
    "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/730/header.jpg",
    "https://untrusted.example/steam/apps/1867240/header.jpg",
])
def test_store_page_never_uses_another_games_or_untrusted_image(monkeypatch, image_url):
    class Client:
        def request_text(self, *args, **kwargs):
            return SimpleNamespace(data=f'<meta property="og:image" content="{image_url}">')

    monkeypatch.setattr(module, "get_http_client", Client)
    with pytest.raises(ValueError, match="cover"):
        SteamCharts._fetch_store_page_images("1867240", 0)


def test_store_page_supports_og_image_and_decodes_query_entities(monkeypatch):
    class Client:
        def request_text(self, *args, **kwargs):
            return SimpleNamespace(data='<meta property="og:image" content="https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/3419430/hash/capsule.jpg?t=1&amp;lang=en">')

    monkeypatch.setattr(module, "get_http_client", Client)
    urls = SteamCharts._fetch_store_page_images("3419430", 0)
    assert len(urls) == 1
    assert parse_qs(urlsplit(urls[0]).query) == {"t": ["1"], "lang": ["en"]}


def test_cover_cancellation_is_not_swallowed(monkeypatch):
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", lambda *args: {"capsule_image": "https://example.test/cover.jpg"})

    def image(url):
        raise TaskCancelled("cancelled")

    monkeypatch.setattr(plugin, "_image_url_to_data_uri", image)
    with pytest.raises(TaskCancelled):
        plugin._apply_store_metadata([{"app_id": 1867240, "name": "WARDOGS"}])


def test_disk_negative_cache_does_not_hide_cached_fallback_on_next_refresh(monkeypatch, tmp_path):
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(plugin, "cache_dir", lambda **kwargs: tmp_path)
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", lambda *args: {
        "name": "Bongo Cat", "header_image": "https://example.test/broken.jpg",
        "capsule_image": "https://example.test/capsule.jpg",
    })
    output = BytesIO()
    Image.new("RGB", (64, 32), "red").save(output, format="PNG")
    calls = []

    class Client:
        def request_bytes(self, method, url, **kwargs):
            calls.append(url)
            if url.endswith("broken.jpg"):
                raise RuntimeError("HTTP 404")
            return SimpleNamespace(data=output.getvalue())

    monkeypatch.setattr(module, "get_http_client", Client)
    for _ in range(2):
        games = [{"app_id": 3419430, "name": "Bongo Cat"}]
        plugin._apply_store_metadata(games)
        assert games[0]["image"].startswith("data:image/png;base64,")
    # The sharper header art is tried first; a miss falls through to the capsule.
    assert calls == ["https://example.test/broken.jpg", "https://example.test/capsule.jpg"]


def test_all_cover_candidates_unavailable_leaves_no_browser_network_url(monkeypatch):
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", lambda *args: {})
    monkeypatch.setattr(plugin, "_fetch_store_page_images", lambda *args: ())
    monkeypatch.setattr(plugin, "_image_url_to_data_uri", lambda *args: "")
    games = [{"app_id": 1867240, "name": "WARDOGS", "image": "https://example.test/remote.jpg"}]
    plugin._apply_store_metadata(games)
    assert games[0]["image"] == ""


def test_disabled_covers_do_not_fetch_store_page(monkeypatch):
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", lambda *args: {})

    def unexpected(*args):
        raise AssertionError("disabled covers must not fetch images")

    monkeypatch.setattr(plugin, "_fetch_store_page_images", unexpected)
    monkeypatch.setattr(plugin, "_image_url_to_data_uri", unexpected)
    plugin._apply_store_metadata([{"app_id": 1867240, "name": "WARDOGS"}], include_images=False)


def test_a_game_hidden_from_this_country_still_shows_its_cdn_header(monkeypatch):
    """GIRLS' FRONTLINE 2: EXILIUM: appdetails fails and the store page errors in the US, but the
    CDN serves its header (the legacy small capsule 404s)."""
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(plugin, "_fetch_store_appdetails", lambda *args: {})

    def page_errors(*args):
        raise ValueError("Steam page has no verified cover for app 3308670")

    monkeypatch.setattr(plugin, "_fetch_store_page_images", page_errors)
    tried = []
    header = module.STEAM_HEADER_URL.format(appid=3308670)
    monkeypatch.setattr(plugin, "_image_url_to_data_uri",
                        lambda url: tried.append(url) or ("data:image/png;base64,header" if url == header else ""))
    games = [{"app_id": 3308670, "name": "GIRLS' FRONTLINE 2: EXILIUM"}]

    plugin._apply_store_metadata(games)

    assert games[0]["image"] == "data:image/png;base64,header" and tried == [header]


def test_a_game_sold_only_in_japan_gets_its_details_cover_and_review_from_there(monkeypatch):
    """ウマ娘 プリティーダービー (3564400): every store but Japan's rejects it, and its art has no
    address without a hash, so its row stood blank."""
    asked = []
    art = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/3564400/hash/"

    class Client:
        def request_json(self, method, url, params, **kwargs):
            if "input_json" in params:
                country = json.loads(params["input_json"])["context"]["country_code"]
                asked.append(country)
                item = {"appid": 3564400, "success": 15, "visible": False, "name": "ウマ娘"}
                if country == "JP":
                    item = {"appid": 3564400, "success": 1, "visible": True, "name": "ウマ娘",
                            "reviews": {"summary_filtered": {"review_count": 906, "percent_positive": 85,
                                                             "review_score_label": "特别好评"}},
                            "basic_info": {"developers": [{"name": "Cygames, Inc.", "creator_clan_account_id": 43153491}]},
                            "assets": {"asset_url_format": "steam/apps/3564400/${FILENAME}?t=1",
                                       "header": "hash/header.jpg"}}
                return SimpleNamespace(data={"response": {"store_items": [item]}})
            asked.append(params.get("cc"))
            entry = {"success": params.get("cc") == "jp", "data": {
                "steam_appid": 3564400, "name": "ウマ娘 プリティーダービー", "header_image": art + "header.jpg",
                "price_overview": {"currency": "JPY", "final_formatted": "¥ 4,840"}}}
            return SimpleNamespace(data={"3564400": entry})

    monkeypatch.setattr(module, "get_http_client", Client)
    plugin = SteamCharts({"id": "steam_charts"})
    monkeypatch.setattr(plugin, "_image_url_to_data_uri", lambda url: url)
    monkeypatch.setattr(plugin, "_attach_studio_logos", lambda games, items: None)
    games = [{"app_id": 3564400, "name": "x"}]

    plugin._apply_store_metadata(games)

    assert asked == ["US", "JP", None, "cn", "jp", None, "cn", "jp"]
    assert games[0]["name"] == "ウマ娘 プリティーダービー" and games[0]["image"] == art + "header.jpg"
    # The store item alone gives the art too, when the details do not answer.
    monkeypatch.setattr(plugin, "_resolve_cover_image", lambda *args: "")
    plugin._apply_store_metadata(games)
    assert games[0]["image"] == art + "header.jpg?t=1"
    store = games[0]["store"]
    assert (store["studio"], store["review_percent"], store["review_label"]) == ("Cygames, Inc.", 85, "特别好评")
    # Yen and yuan share a sign, so the price says which it is.
    assert store["price"] == "JP¥ 4,840"
