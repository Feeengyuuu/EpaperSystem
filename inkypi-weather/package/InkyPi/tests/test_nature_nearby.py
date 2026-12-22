import json
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance  # noqa: E402
from plugins.nature_nearby import sources  # noqa: E402
from plugins.nature_nearby.nature_nearby import NatureNearby  # noqa: E402
from plugins.nature_nearby.render import render_page  # noqa: E402
from runtime.refresh_contracts import TaskContext  # noqa: E402
from utils.remote_thumbnails import load_thumbnails  # noqa: E402
from tests.test_http_client import FakeResponse, FakeSession  # noqa: E402
from utils.http_client import HttpClient  # noqa: E402

NOW = datetime(2026, 10, 21, 14, 0, tzinfo=sources.PACIFIC)
PHOTO = "https://inaturalist-open-data.s3.amazonaws.com/photos/753861248/square.jpg"
WATER_FETCHERS = {name: getattr(sources, name) for name in ("fetch_reservoirs", "fetch_snow")}


THREATENED = {"level": "VU", "total": 35, "partial": False, "items": [
    {"count": 71, "name": "君主斑蝶", "scientific": "Danaus plexippus", "group": "Insecta", "iucn": "VU",
     "authority": "NatureServe"},
    {"count": 24, "name": "美洲鹈鹕", "scientific": "Pelecanus erythrorhynchos", "group": "Aves", "iucn": "CR",
     "authority": "NatureServe"}]}
SEASON = {"months": [45, 32, 57, 31, 2, 0, 0, 0, 0, 28, 42, 39]}


@pytest.fixture(autouse=True)
def quiet_extras(monkeypatch):
    """No test reaches the threatened species, the species' months or Wikipedia: they read the
    samples above (and the blurb is Wikipedia's monarch lead) unless a test says otherwise."""
    monkeypatch.setattr(sources, "fetch_threatened", lambda *_args: THREATENED)
    monkeypatch.setattr(sources, "fetch_season", lambda *_args: SEASON)
    monkeypatch.setattr(sources, "fetch_blurb", lambda title, name, _ctx: {"text": "君主斑蝶是一种斑蝶。", "title": title})
    # California's water (reservoirs, Sierra snow) stays offline: left out unless a test gives it.
    for name in ("fetch_reservoirs", "fetch_snow"):
        monkeypatch.setattr(sources, name, lambda *_args: (_ for _ in ()).throw(OSError("offline")))


class Device:
    def get_resolution(self):
        return (800, 480)

    def get_config(self, key=None, default=None):
        values = {"orientation": "horizontal", "timezone": "America/Los_Angeles"}
        return values if key is None else values.get(key, default)

    def load_env_key(self, _key):
        return None


def test_places_photos_and_hosts_normalize():
    assert sources.short_place("Grand Blvd, San Jose, CA, US") == "San Jose"
    assert sources.short_place("Santa Clara, CA 95050, USA") == "Santa Clara"
    assert sources.photo_url(PHOTO) == PHOTO.replace("/square.", "/medium.")
    assert sources.photo_url("https://evil.example/photos/1/square.jpg") is None
    assert sources.group_info("Aves") == ("鸟类", "bird", "blue")
    assert sources.group_info("Chromista")[0] == "其他"


def test_recent_observations_keep_photo_name_distance_and_observer():
    data = sources.normalize_recent({"results": [
        {"id": 1, "time_observed_at": "2026-10-21T13:20:43-07:00", "place_guess": "Grand Blvd, San Jose, CA, US",
         "location": "37.4326,-121.9624", "user": {"login": "abbyvb56"},
         "photos": [{"url": PHOTO, "attribution": "(c) abbyvb56"}],
         "taxon": {"name": "Ardea alba", "preferred_common_name": "大白鹭", "iconic_taxon_name": "Aves"}},
        {"id": 2, "observed_on": "2026-10-21", "photos": [], "taxon": {"name": "No photo"}},
    ]}, sources.DEFAULT_HOME)

    assert len(data["items"]) == 1
    item = data["items"][0]
    assert (item["name"], item["place"], item["observer"]) == ("大白鹭", "San Jose", "abbyvb56")
    assert 10 < item["distance_km"] < 16 and item["photo"].endswith("/medium.jpg")


def test_species_and_group_counts_normalize():
    species = sources.normalize_species({"total_results": 533, "results": [
        {"count": 140, "taxon": {"name": "Danaus plexippus", "preferred_common_name": "君主斑蝶",
                                 "iconic_taxon_name": "Insecta", "default_photo": {"medium_url": PHOTO}}}]})
    groups = sources.normalize_groups({"results": [
        {"count": 146, "taxon": {"name": "Aves"}}, {"count": 553, "taxon": {"name": "Plantae"}},
        {"count": 0, "taxon": {"name": "Protozoa"}}]})

    assert species["total"] == 533 and species["items"][0]["count"] == 140
    assert [group["group"] for group in groups["groups"]] == ["Plantae", "Aves"]


def test_notable_birds_keep_each_species_latest_report():
    rows = [
        {"speciesCode": "baleag", "comName": "白头海雕", "sciName": "Haliaeetus leucocephalus",
         "locName": "Coyote Hills RP--Main Marsh", "obsDt": "2026-10-20 08:10", "howMany": 1,
         "lat": 37.55, "lng": -122.09, "obsValid": True},
        {"speciesCode": "baleag", "comName": "白头海雕", "sciName": "Haliaeetus leucocephalus",
         "locName": "Lake Elizabeth", "obsDt": "2026-10-21 07:45", "howMany": 2, "lat": 37.55, "lng": -121.96},
        {"speciesCode": "tufduc", "comName": "凤头潜鸭", "sciName": "Aythya fuligula", "locName": "37.5, -122.0",
         "obsDt": "2026-10-19", "lat": 37.5, "lng": -122.0},
        {"speciesCode": "bad"},
    ]
    data = sources.normalize_notable(rows, sources.DEFAULT_HOME)

    assert data["species"] == 2
    eagle, duck = data["items"]
    assert (eagle["name"], eagle["place"], eagle["count"], eagle["confirmed"]) == ("白头海雕", "Lake Elizabeth", 2, False)
    assert eagle["distance_km"] < 5
    assert (duck["name"], duck["place"]) == ("凤头潜鸭", "")
    assert sources.ebird_place("Coyote Hills RP--Main Marsh") == "Coyote Hills RP"
    with pytest.raises(ValueError):
        sources.normalize_notable({"errors": []}, sources.DEFAULT_HOME)


def test_the_newest_finds_species_gives_its_family_red_list_category_and_reach():
    data = sources.normalize_taxon({"results": [{
        "id": 19975, "observations_count": 47923, "preferred_establishment_means": "native",
        "ancestors": [{"rank": "class", "name": "Aves", "preferred_common_name": "鸟纲"},
                      {"rank": "order", "name": "Strigiformes", "preferred_common_name": "鸮形目"},
                      {"rank": "family", "name": "Strigidae"}],
        "conservation_statuses": [
            {"authority": "NatureServe", "status": "S2", "place": {"id": 14}},
            {"authority": "IUCN Red List", "status": "lc", "place": None}],
    }]})

    assert data == {"id": 19975, "order": "鸮形目", "family": "Strigidae", "iucn": "LC", "establishment": "native",
                    "observations": 47923, "name": "", "wiki_title": "", "wiki_summary": ""}
    assert sources.normalize_taxon({"results": [{"id": 1, "conservation_statuses": [
        {"authority": "IUCN Red List", "status": "S1", "place": None}]}]})["iucn"] == ""
    with pytest.raises(ValueError):
        sources.normalize_taxon({"results": []})


def test_the_hero_shows_the_species_line_and_the_sources_logos():
    from plugins.nature_nearby import render

    payload = _payload()
    plain = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    payload["taxon"] = {"state": "live", "data": {"order": "鹈形目", "family": "鹭科", "iucn": "LC",
                                                  "establishment": "native", "observations": 120345}}
    shown = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})

    green = tuple(int(sources.IUCN_CATEGORIES["LC"][1][index:index + 2], 16) for index in (1, 3, 5))
    line = (150, render.HERO_CARD[3] - 60, render.HERO_CARD[2] - 4, render.HERO_CARD[3] - 34)
    assert green in set(shown.crop(line).get_flattened_data())
    assert green not in set(plain.crop(line).get_flattened_data())
    # iNaturalist's logo (its green "i") heads the page.
    assert any(r < 140 and g > 150 and b < 90 for r, g, b in plain.crop((200, 10, 330, 50)).get_flattened_data())


def _payload():
    recent = [{"id": index, "name": name, "scientific": "Sci name", "group": group, "time": NOW.isoformat(),
               "place": "Fremont", "distance_km": 3.0, "observer": "someone",
               "photo": PHOTO.replace("/square.", "/medium.")}
              for index, (name, group) in enumerate([("大白鹭", "Aves"), ("郊狼", "Mammalia"), ("君主斑蝶", "Insecta")])]
    return {
        "recent": {"state": "live", "data": {"items": recent}},
        "species": {"state": "live", "data": {"total": 533, "items": [
            {"count": 140, "name": "君主斑蝶", "scientific": "Danaus plexippus", "group": "Insecta", "photo": None}]}},
        "groups": {"state": "live", "data": {"groups": [{"group": "Plantae", "count": 553},
                                                         {"group": "Insecta", "count": 388}]}},
        "stats": {"state": "live", "data": {"observations": 6229, "observers": 813, "top_observer": "sms273",
                                            "top_observations": 278, "top_species": 116}},
        "home": list(sources.DEFAULT_HOME), "radius_km": 40,
    }


@pytest.mark.parametrize("mode", ["day", "night"])
def test_page_renders_without_photos(mode):
    image = render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": mode}}, NOW, {})

    assert image.size == (800, 480)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_notable_birds_have_a_card_beside_the_ranking(mode):
    from plugins.nature_nearby import render

    payload = _payload()
    payload["birds"] = {"state": "live", "data": {"species": 9, "items": [
        {"name": "白头海雕", "scientific": "Haliaeetus leucocephalus", "place": "Coyote Hills RP",
         "time": NOW.isoformat(), "count": 1, "distance_km": 9.0, "confirmed": True}]}}

    with_birds = render_page((800, 480), payload, {"_inkypi_theme": {"mode": mode}}, NOW, {})
    without = render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": mode}}, NOW, {})

    assert with_birds.size == (800, 480)
    # The ranking makes room for them; the newest find and the strip stay as they were.
    assert with_birds.crop(render.WATCH_CARD).tobytes() != without.crop(render.WATCH_CARD).tobytes()
    for box in (render.HERO_CARD, render.RECENT_CARD):
        assert with_birds.crop(box).tobytes() == without.crop(box).tobytes()


def test_birds_load_only_with_an_ebird_key(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    payload = _payload()
    for name in ("recent", "species", "groups", "stats"):
        monkeypatch.setattr(sources, f"fetch_{name}", lambda *_args, data=payload[name]["data"]: data)
    keys = []
    monkeypatch.setattr(sources, "fetch_notable",
                        lambda _home, _radius, key, _ctx, _names: keys.append(key) or {"species": 0, "items": []})

    class KeyedDevice(Device):
        def load_env_key(self, key):
            return " ebird-test-key " if key == "EBIRD_API_KEY" else None

    plugin = NatureNearby({"id": "nature_nearby"})
    plugin.generate_image({"_inkypi_theme": {"mode": "day"}}, Device())
    assert keys == []
    plugin.generate_image({"_inkypi_theme": {"mode": "day"}, "forceRefresh": True}, KeyedDevice())
    assert keys == ["ebird-test-key"]


def test_the_newest_finds_species_loads_once_per_species(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    payload = _payload()
    payload["recent"]["data"]["items"][0]["taxon_id"] = 7458
    for name in ("recent", "species", "groups", "stats"):
        monkeypatch.setattr(sources, f"fetch_{name}", lambda *_args, data=payload[name]["data"]: data)
    asked = []
    monkeypatch.setattr(sources, "fetch_taxon", lambda taxon_id, _ctx: asked.append(taxon_id) or {
        "order": "鹈形目", "family": "鹭科", "iucn": "LC", "establishment": "native", "observations": 9,
        "wiki_title": ""})
    plugin = NatureNearby({"id": "nature_nearby"})

    plugin.generate_image({"_inkypi_theme": {"mode": "day"}}, Device())
    plugin.generate_image({"_inkypi_theme": {"mode": "day"}}, Device())

    assert asked == [7458]


def test_cache_only_redraw_reuses_sources(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    payload = _payload()
    monkeypatch.setattr(sources, "fetch_recent", lambda *_args: payload["recent"]["data"])
    monkeypatch.setattr(sources, "fetch_species", lambda *_args: payload["species"]["data"])
    monkeypatch.setattr(sources, "fetch_groups", lambda *_args: payload["groups"]["data"])
    monkeypatch.setattr(sources, "fetch_stats", lambda *_args: payload["stats"]["data"])
    plugin = NatureNearby({"id": "nature_nearby"})

    live = plugin.generate_image({"_inkypi_theme": {"mode": "day"}}, Device())
    for name in ("fetch_recent", "fetch_species", "fetch_groups", "fetch_stats"):
        monkeypatch.setattr(sources, name, lambda *_args: pytest.fail("cache-only redraw fetched"))
    cached = plugin.generate_image({"_inkypi_theme": {"mode": "day"}, "_theme_render_only": True}, Device())

    assert read_source_provenance(live) is SourceProvenance.LIVE
    assert read_source_provenance(cached) is SourceProvenance.FRESH_CACHE


def test_thumbnails_respect_allowlist_cache_only_and_time_budget(tmp_path):
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (64, 48), (0, 128, 0)).save(buffer, format="PNG")
    calls = []

    class Http:
        def request_bytes(self, _method, url, **_kwargs):
            calls.append(url)
            return type("Response", (), {"data": buffer.getvalue()})()

    context = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30)
    kwargs = {"http": Http(), "context": context, "safe_url": sources.safe_photo_url, "user_agent": "test"}
    first = load_thumbnails([PHOTO, "https://evil.example/x.jpg"], tmp_path, cached_only=False, **kwargs)
    cached = load_thumbnails([PHOTO], tmp_path, cached_only=True, **kwargs)
    nothing = load_thumbnails(["https://static.inaturalist.org/photos/2/small.jpg"], tmp_path, cached_only=True,
                              **kwargs)

    assert list(first) == [PHOTO] and calls == [PHOTO]
    assert cached[PHOTO].size == (64, 48)
    assert nothing == {}


def test_birds_get_their_chinese_names_from_inaturalist(monkeypatch):
    calls = []

    def fake_get_json(url, params, _context, max_bytes=0, headers=None):
        calls.append(params["q"])
        if params["q"] == "Aegolius acadicus":
            return {"results": [{"name": "Aegolius acadicus", "preferred_common_name": "棕榈鬼鸮"}]}
        return {"results": [{"name": "Something else", "preferred_common_name": "别的"}]}

    monkeypatch.setattr(sources, "_get_json", fake_get_json)
    items = [{"name": "Northern Saw-whet Owl", "scientific": "Aegolius acadicus"},
             {"name": "Western Tanager", "scientific": "Piranga ludoviciana"},
             {"name": "白头海雕", "scientific": "Haliaeetus leucocephalus"}]

    sources.chinese_bird_names(items, None)

    assert items[0] == {"name": "棕榈鬼鸮", "name_en": "Northern Saw-whet Owl", "scientific": "Aegolius acadicus"}
    assert items[1]["name"] == "Western Tanager"  # the match was for another species
    assert calls == ["Aegolius acadicus", "Piranga ludoviciana"]  # an already-Chinese name is not looked up


def test_species_are_named_in_a_field_guides_faces_and_rare_characters_keep_the_page_face():
    from plugins.nature_nearby import render

    assert render._face("serif", 13) is not None and render._face("latin", 11) is not None
    assert render._covers("白冠带雀 Zonotrichia") and not render._covers("白冠带鹀") and not render._covers("棕榈鬼鸮")
    drawn = []
    original = render.PageCanvas.text

    def capture(self, xy, text, size=14, color="ink", **kwargs):
        drawn.append((type(self).__name__, getattr(self, "kind", ""), str(text)))
        return original(self, xy, text, size, color, **kwargs)

    render.PageCanvas.text = capture
    try:
        render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    finally:
        render.PageCanvas.text = original
    # The cards' titles go through the serif face.
    assert ("_FaceCanvas", "serif", "最新发现") in drawn and ("_FaceCanvas", "serif", "本周热门物种") in drawn


INAT_MONARCH_SUMMARY = ("<b>君主斑蝶</b>（学名：<i>Danaus plexippus</i>），又名<b>黑脉金斑蝶</b>，是一種斑蝶。"
                        "牠們可能是北美洲最廣為人知的蝴蝶。")


def test_the_species_wikipedia_lead_becomes_a_simplified_blurb(monkeypatch):
    taxon = sources.normalize_taxon({"results": [{
        "id": 48662, "observations_count": 565881, "preferred_common_name": "君主斑蝶",
        "wikipedia_url": "http://zh.wikipedia.org/wiki/%E5%90%9B%E4%B8%BB%E6%96%91%E8%9D%B6",
        "wikipedia_summary": INAT_MONARCH_SUMMARY}]})

    assert taxon["wiki_title"] == "君主斑蝶" and taxon["name"] == "君主斑蝶"
    # Markup, the parenthesis and the alias go; the copy stays Traditional, so it is not shown as is.
    assert taxon["wiki_summary"] == "君主斑蝶是一種斑蝶。牠們可能是北美洲最廣為人知的蝴蝶。"
    assert not sources.is_simplified(taxon["wiki_summary"])
    assert sources.is_simplified("白冠带鹀以昆虫为食。") and not sources.is_simplified("Monarch butterfly")
    assert sources.wiki_title("http://en.wikipedia.org/wiki/Monarch_butterfly") is None
    assert sources.wiki_title("https://zh.wikipedia.org/wiki/Special:Random") is None
    # Wikipedia's newer standard form (𫛭) takes the name's 鵟; another out-of-font character hides the blurb.
    assert sources.clean_blurb("赤肩\U0002B6ED为鹰科\U0002B6ED属的一种鸟", "赤肩鵟") == "赤肩鵟为鹰科鵟属的一种鸟"
    assert sources.clean_blurb("某鸟为\U0002B6ED属的一种鸟", "某鸟") == ""
    calls = []

    def fake_get_json(url, params, context, max_bytes=0, headers=None):
        calls.append((url, headers))
        return {"title": "君主斑蝶", "extract": "君主斑蝶 又名帝王蝶、大桦斑蝶，是一种斑蝶。它们可能是北美洲最广为人知的蝴蝶。"}

    monkeypatch.undo()
    monkeypatch.setattr(sources, "_get_json", fake_get_json)
    blurb = sources.fetch_blurb("君主斑蝶", "君主斑蝶", None)
    assert blurb["text"] == "君主斑蝶是一种斑蝶。它们可能是北美洲最广为人知的蝴蝶。"
    assert calls[0][0].endswith("/page/summary/%E5%90%9B%E4%B8%BB%E6%96%91%E8%9D%B6")
    assert calls[0][1] == {"Accept-Language": "zh-cn"}
    monkeypatch.setattr(sources, "_get_json", lambda *_args, **_kwargs: {"extract": "君主斑蝶是一種斑蝶。"})
    with pytest.raises(ValueError):
        sources.fetch_blurb("君主斑蝶", "君主斑蝶", None)


def test_months_and_threatened_species_normalize(monkeypatch):
    assert sources.normalize_season({"results": {"month_of_year": {str(month): month for month in range(1, 13)}}}) == {
        "months": list(range(1, 13))}
    with pytest.raises(ValueError):
        sources.normalize_season({"results": {}})
    def row(count, name, chinese, iucn):
        return {"count": count, "taxon": {"name": name, "preferred_common_name": chinese, "iconic_taxon_name": "Aves",
                                          "conservation_status": {"authority": "NatureServe", "iucn": iucn}}}

    data = sources.normalize_threatened({"total_results": 300, "results": [
        row(71, "Danaus plexippus", "君主斑蝶", 30), row(37, "Ardea alba", "大白鹭", 20),
        row(25, "Pelecanus erythrorhynchos", "美洲鹈鹕", 50), row(11, "Sequoia sempervirens", "北美红杉", 40),
        row(3, "Calidris canutus", "红腹滨鹬", 10), row(2, "Rallus obsoletus", "加州长嘴秧鸡", 70)]})
    # Near threatened (a locally rated S4 egret) and least concern drop out; VU, EN, CR, EX stay.
    assert data["total"] == 4 and data["level"] == "VU"
    assert [(item["name"], item["iucn"]) for item in data["items"]] == [
        ("君主斑蝶", "VU"), ("美洲鹈鹕", "CR"), ("北美红杉", "EN")]
    assert data["partial"] is True  # 300 reported, six received: more than one page, so "at least"
    assert sources.valid_threatened(data) and not sources.valid_threatened({"total": 56, "items": []})
    none = sources.normalize_threatened({"total_results": 1, "results": [row(37, "Ardea alba", "大白鹭", 20)]})
    assert (none["total"], none["items"], none["partial"]) == (0, [], False)
    calls = []
    monkeypatch.undo()  # the real fetch, not the autouse sample
    monkeypatch.setattr(sources, "_get_json", lambda url, params, ctx, **_k: calls.append((url, params)) or {
        "total_results": 0, "results": []})
    sources.fetch_threatened(sources.DEFAULT_HOME, 40, NOW, None)
    assert calls[0][0].startswith("https://api.inaturalist.org/v2/") and calls[0][1]["per_page"] == 200
    assert "taxon.conservation_status.iucn" in calls[0][1]["fields"] and calls[0][1]["threatened"] == "true"


def _rich_payload():
    payload = _payload()
    payload["taxon"] = {"state": "live", "data": {"order": "鳞翅目", "family": "蛱蝶科", "iucn": "", "establishment": "native",
                                                  "observations": 565881, "name": "君主斑蝶", "wiki_title": "君主斑蝶",
                                                  "wiki_summary": "君主斑蝶是一種斑蝶。"}}
    payload["blurb"] = {"state": "live", "data": {"text": "君主斑蝶是一种斑蝶。它们可能是北美洲最广为人知的蝴蝶。"}}
    payload["season"] = {"state": "live", "data": SEASON}
    payload["threatened"] = {"state": "live", "data": THREATENED}
    return payload


def _recorded(monkeypatch):
    from utils.page_canvas import PageCanvas

    drawn = []
    original = PageCanvas.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(PageCanvas, "text", record)
    return drawn


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_hero_gives_the_blurb_and_months_and_the_card_beside_the_ranking_the_threatened(monkeypatch, mode):
    from plugins.nature_nearby import render

    drawn = _recorded(monkeypatch)
    image = render_page((800, 480), _rich_payload(), {"_inkypi_theme": {"mode": mode}}, NOW, {})

    assert image.size == (800, 480)
    assert any(text.startswith("君主斑蝶是一种斑蝶。它们") for text in drawn) and "高峰 3 月" in drawn
    # The monarch is already pictured in the filmstrip: the list names the next one instead.
    assert {"受威胁物种", "本周 35 种", "极危", "24 次"} <= set(drawn)
    assert "71 次" not in drawn and "易危" not in drawn
    # This month's bar in the card's green.
    green = render._palette({"_inkypi_theme": {"mode": mode}})["green"]
    assert green in set(image.crop((render.HERO_CARD[2] - 290, render.HERO_CARD[3] - 45, render.HERO_CARD[2] - 9, render.HERO_CARD[3] - 20)).get_flattened_data())
    # Without the blurb, a Traditional copy is not shown; without months either, the hero is as before.
    plain = {**_rich_payload(), "blurb": None, "season": {"state": "live", "data": {"months": [0] * 12}}}
    drawn.clear()
    render_page((800, 480), plain, {"_inkypi_theme": {"mode": mode}}, NOW, {})
    assert not any("斑蝶是" in text for text in drawn) and not any(text.startswith("高峰") for text in drawn)


def test_with_ebirds_birds_the_threatened_species_take_the_foot(monkeypatch):
    drawn = _recorded(monkeypatch)
    payload = _rich_payload()
    payload["birds"] = {"state": "live", "data": {"species": 9, "items": [
        {"name": "白头海雕", "scientific": "Haliaeetus leucocephalus", "place": "Coyote Hills RP",
         "time": NOW.isoformat(), "count": 1, "distance_km": 9.0, "confirmed": True}]}}
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})

    # The foot is the water's two lines: a key, then the species not already pictured with its
    # Red List code and count, and the week's most active observer in the room that is left.
    assert {"易危及以上", "本周 35 种", "美洲鹈鹕", "24 次", "@sms273", "278 条观察"} <= set(drawn)
    assert "本周最活跃" not in drawn and "受威胁物种" not in drawn


def test_without_threatened_species_at_the_foot_the_most_active_observer_fills_it(monkeypatch):
    from plugins.nature_nearby import render

    drawn = _recorded(monkeypatch)
    image = render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": "day"}}, NOW, {})

    assert {"本周最活跃", "观察者", "@sms273", "278 条观察", "记录物种", "116 种", "占本周观察", "4%"} <= set(drawn)
    # Both of the foot's lines carry ink, right across its half.
    left, _top, right, _bottom = render.TURN_FOOT
    paper = render._palette({"_inkypi_theme": {"mode": "day"}})["paper"]
    for band in ((render.FOOT_TOP - 2, render.FOOT_TOP + 10), (render.FOOT_TOP + 13, render.FOOT_TOP + 25)):
        for box in ((left, band[0], left + 60, band[1]), (left + 66, band[0], left + 200, band[1]),
                    (left + 250, band[0], right, band[1])):
            assert any(pixel != paper for pixel in image.crop(box).convert("RGB").get_flattened_data())


def test_the_extras_load_with_the_species_and_never_decide_provenance(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    payload = _payload()
    payload["recent"]["data"]["items"][0]["taxon_id"] = 48662
    for name in ("recent", "species", "groups", "stats"):
        monkeypatch.setattr(sources, f"fetch_{name}", lambda *_args, data=payload[name]["data"]: data)
    monkeypatch.setattr(sources, "fetch_taxon", lambda taxon_id, _ctx: {
        "order": "鳞翅目", "family": "蛱蝶科", "iucn": "", "establishment": "native", "observations": 9,
        "name": "君主斑蝶", "wiki_title": "君主斑蝶", "wiki_summary": ""})
    plugin = NatureNearby({"id": "nature_nearby"})
    task = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30)

    loaded, images = plugin._refresh({}, NOW, allow_network=True, context=task)
    assert loaded["blurb"]["data"]["text"] == "君主斑蝶是一种斑蝶。"
    assert loaded["season"]["data"] == SEASON and loaded["threatened"]["data"] == THREATENED

    def offline(*_args):
        raise OSError("offline")

    for name in ("fetch_threatened", "fetch_season", "fetch_blurb"):
        monkeypatch.setattr(sources, name, offline)
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "other"))
    failed, _images = plugin._refresh({}, NOW, allow_network=True, context=task)
    assert failed["threatened"]["state"] == "unavailable" and failed["season"]["state"] == "unavailable"
    assert failed["provenance"] is SourceProvenance.LIVE
    assert render_page((800, 480), failed, {"_inkypi_theme": {"mode": "day"}}, NOW, images).size == (800, 480)


def test_a_week_without_vulnerable_species_says_so_quietly(monkeypatch):
    drawn = _recorded(monkeypatch)
    payload = _rich_payload()
    payload["threatened"] = {"state": "live", "data": {"level": "VU", "total": 0, "partial": False, "items": []}}
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    assert {"受威胁物种", "本周无易危及以上物种"} <= set(drawn) and not any("次" == text[-1:] and "斑蝶" in text
                                                                    for text in drawn)
    # With eBird's birds, the filmstrip's foot keeps the week's most active observer instead.
    payload["birds"] = {"state": "live", "data": {"species": 1, "items": [
        {"name": "白头海雕", "scientific": "Haliaeetus leucocephalus", "place": "Coyote Hills RP",
         "time": NOW.isoformat(), "count": 1, "distance_km": 9.0, "confirmed": True}]}}
    drawn.clear()
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    assert any(text.startswith("本周最活跃") for text in drawn)
    payload["threatened"] = {"state": "live", "data": {**THREATENED, "partial": True}}
    drawn.clear()
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    assert {"易危及以上", "本周 35+ 种"} <= set(drawn)


# cdec.water.ca.gov/resapp/service/res/conditions?date=2026-11-10&stationIds=SHA,ORO,SNL,DNP,HTH,NML
# as it answered on 2026-11-11 (the fields the page reads, all six reservoirs).
CDEC = [
    {"stationId": "SHA", "reservoirName": "Lake Shasta", "actDate": "2026-11-10", "storage": 2248248.25,
     "avg": 2438175, "cap": 4552000, "pctAvg": 92.21, "pctCap": 49.39},
    {"stationId": "DNP", "reservoirName": "Don Pedro Reservoir", "actDate": "2026-11-09", "storage": 1471223,
     "avg": 1334850, "cap": 2030000, "pctAvg": 110.22, "pctCap": 72.47},
    {"stationId": "ORO", "reservoirName": "Lake Oroville", "actDate": "2026-11-10", "storage": 1439462.75,
     "avg": 1790158, "cap": 3424753, "pctAvg": 80.41, "pctCap": 42.03},
    {"stationId": "SNL", "reservoirName": "San Luis Reservoir", "actDate": "2026-11-10", "storage": 1323451,
     "avg": 960301, "cap": 2041000, "pctAvg": 137.82, "pctCap": 64.84},
    {"stationId": "NML", "reservoirName": "New Melones Reservoir", "actDate": "2026-11-10", "storage": 1510331.88,
     "avg": 1289013, "cap": 2400000, "pctAvg": 117.17, "pctCap": 62.93},
    {"stationId": "HTH", "reservoirName": "Hetch-Hetchy Reservoir", "actDate": "2026-11-09", "storage": 258355,
     "avg": 256115, "cap": 360000, "pctAvg": 100.87, "pctCap": 71.77}]


def _snotel_station(triplet, depths, water):
    return {"stationTriplet": triplet, "data": [
        {"stationElement": {"elementCode": "SNWD", "storedUnitCode": "in"},
         "values": [{"date": day, "value": value} for day, value in depths]},
        {"stationElement": {"elementCode": "WTEQ", "storedUnitCode": "in"},
         "values": [{"date": day, "value": value, "median": median} for day, value, median in water]}]}


# The AWDB REST answer of 2026-11-11 for the three Sierra stations (values and medians verbatim).
SNOTEL = [
    _snotel_station("784:CA:SNTL", [("2026-11-08", 3), ("2026-11-09", 2), ("2026-11-10", 1)],
                    [("2026-11-08", 1.0, 1.7), ("2026-11-09", 0.7, 1.7), ("2026-11-10", 1.5, 1.4)]),
    _snotel_station("463:CA:SNTL", [("2026-11-08", 3), ("2026-11-09", 2), ("2026-11-10", 2)],
                    [("2026-11-08", 0.9, 1.0), ("2026-11-09", 0.7, 1.2), ("2026-11-10", 1.6, 1.1)]),
    _snotel_station("428:CA:SNTL", [("2026-11-08", 1), ("2026-11-09", 1), ("2026-11-10", 1)],
                    [("2026-11-08", 0.1, 0.2), ("2026-11-09", 0.1, 0.0), ("2026-11-10", 0.1, 0.0)])]


def test_reservoirs_and_sierra_snow_normalize():
    water = sources.normalize_reservoirs(CDEC)
    snow = sources.normalize_snow(SNOTEL)

    # North to south, each with its share of capacity and of the date's historical average.
    assert [(row["id"], row["name"], row["pct_avg"], row["pct_cap"]) for row in water["items"]] == [
        ("SHA", "沙斯塔", 92, 49), ("ORO", "奥罗维尔", 80, 42), ("NML", "新梅洛", 117, 63),
        ("DNP", "唐佩德罗", 110, 72), ("HTH", "赫奇赫奇", 101, 72), ("SNL", "圣路易斯", 138, 65)]
    assert water["date"] == "2026-11-10" and sources.valid_reservoirs(water)
    # The three stations' latest day together: 3.2 in of water against a median of 2.5 in.
    assert snow == {"date": "2026-11-10", "stations": 3, "swe_in": 1.07, "median_in": 0.83, "pct_median": 128,
                    "depth_in": 1.3}
    assert sources.valid_snow(snow)
    # Before the snow the median is next to nothing: no percentage is made of it.
    bare = sources.normalize_snow([_snotel_station("784:CA:SNTL", [("2026-09-01", 0)], [("2026-09-01", 0.0, 0.0)])])
    assert bare["pct_median"] is None and bare["swe_in"] == 0
    for broken in ([], {"error": "x"}, [{"stationId": "SHA", "pctAvg": "n/a"}]):
        with pytest.raises(ValueError):
            sources.normalize_reservoirs(broken)
    with pytest.raises(ValueError):
        sources.normalize_snow([{"stationTriplet": "784:CA:SNTL", "data": []}])


def test_snow_compares_measurements_and_medians_on_the_same_common_day():
    stations = [
        _snotel_station("784:CA:SNTL", [("2026-11-09", 2), ("2026-11-10", 6)],
                        [("2026-11-09", 1.0, 2.0), ("2026-11-10", 5.0, None)]),
        _snotel_station("463:CA:SNTL", [("2026-11-09", 4), ("2026-11-10", 10)],
                        [("2026-11-09", 3.0, 2.0), ("2026-11-10", 9.0, 3.0)]),
    ]
    snow = sources.normalize_snow(stations)

    assert snow == {"date": "2026-11-09", "stations": 2, "swe_in": 2.0, "median_in": 2.0,
                    "pct_median": 100, "depth_in": 3.0}
    # A late station must not silently turn yesterday's measurement into today's average.
    stations[0]["data"][1]["values"] = [{"date": "2026-11-08", "value": 1.0, "median": 2.0}]
    with pytest.raises(ValueError, match="common day"):
        sources.normalize_snow(stations)


def _water_payload():
    payload = _rich_payload()
    payload["water"] = {"state": "live", "data": sources.normalize_reservoirs(CDEC)}
    payload["snow"] = {"state": "live", "data": sources.normalize_snow(SNOTEL)}
    return payload


@pytest.mark.parametrize("mode", ["day", "night"])
def test_californias_water_takes_turns_with_the_filmstrips_foot_line(monkeypatch, mode):
    from plugins.nature_nearby import render

    drawn = _recorded(monkeypatch)
    settings = {"_inkypi_theme": {"mode": mode}}
    plain = render_page((800, 480), _rich_payload(), settings, NOW, {})
    assert any(text.startswith("本周最活跃") for text in drawn)
    drawn.clear()
    wet = render_page((800, 480), _water_payload(), settings, NOW, {})

    # An even hour: three level gauges with their share of the average (14:00, the southern three),
    # then the Sierra's snow; the other even hours have the northern three.
    assert {"唐佩德罗", "110%", "赫奇赫奇", "101%", "圣路易斯", "138%", "占常年", "雪深 3 cm", "雪水 128%"} <= set(drawn)
    assert "沙斯塔" not in drawn and not any(text.startswith("本周最活跃") for text in drawn)
    drawn.clear()
    render_page((800, 480), _water_payload(), settings, NOW.replace(hour=12), {})
    assert {"沙斯塔", "92%", "奥罗维尔", "80%", "新梅洛", "117%", "雪水 128%"} <= set(drawn) and "圣路易斯" not in drawn
    foot = (render.TURN_FOOT[0] - 2, render.RECENT_CARD[3] + 1, 800, 480)
    assert render._palette(settings)["blue"] in set(wet.crop(foot).get_flattened_data())
    # Only the foot changes.
    for box in ((0, 0, 800, foot[1]), (0, foot[1], foot[0], 480)):
        assert wet.crop(box).tobytes() == plain.crop(box).tobytes()
    assert wet.crop(foot).tobytes() != plain.crop(foot).tobytes()
    # An odd hour: the line the foot had.
    drawn.clear()
    odd = render_page((800, 480), _water_payload(), settings, NOW.replace(hour=15), {})
    assert any(text.startswith("本周最活跃") for text in drawn) and "沙斯塔" not in drawn
    assert odd.size == (800, 480)
    # A reservoir reading that failed leaves the line as it was (the snow alone does not take it).
    drawn.clear()
    render_page((800, 480), {**_water_payload(), "water": {"state": "unavailable", "data": {}}}, settings, NOW, {})
    assert any(text.startswith("本周最活跃") for text in drawn)


def test_the_water_loads_on_its_own_ttl_and_never_decides_provenance(monkeypatch, tmp_path):
    from datetime import timedelta

    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    payload = _payload()
    for name in ("recent", "species", "groups", "stats"):
        monkeypatch.setattr(sources, f"fetch_{name}", lambda *_args, data=payload[name]["data"]: data)
    calls = []
    monkeypatch.setattr(sources, "fetch_reservoirs",
                        lambda *_args: calls.append("water") or sources.normalize_reservoirs(CDEC))
    monkeypatch.setattr(sources, "fetch_snow", lambda *_args: calls.append("snow") or sources.normalize_snow(SNOTEL))
    plugin = NatureNearby({"id": "nature_nearby"})
    task = TaskContext.never_cancelled(deadline_monotonic=time.monotonic() + 30)

    first, _images = plugin._refresh({}, NOW, allow_network=True, context=task)
    plugin._refresh({}, NOW + timedelta(hours=11), allow_network=True, context=task)
    assert calls == ["water", "snow"] and first["water"]["data"]["items"][0]["pct_avg"] == 92

    def offline(*_args):
        calls.append("failed")
        raise OSError("offline")

    monkeypatch.setattr(sources, "fetch_reservoirs", offline)
    monkeypatch.setattr(sources, "fetch_snow", offline)
    later, _images = plugin._refresh({}, NOW + timedelta(hours=13), allow_network=True, context=task)
    assert calls[2:] == ["failed", "failed"] and later["water"]["state"] == "stale_cache"
    assert later["water"]["data"] == first["water"]["data"] and later["provenance"] is SourceProvenance.LIVE
    cached, _images = plugin._refresh({}, NOW + timedelta(hours=14), allow_network=False, context=task)
    assert len(calls) == 4 and cached["snow"]["data"]["pct_median"] == 128
    gone, _images = plugin._refresh({}, NOW + timedelta(days=9), allow_network=True, context=task)
    assert gone["water"]["state"] == "unavailable" and gone["provenance"] is SourceProvenance.LIVE


@pytest.mark.parametrize("warm", [False, True])
def test_slow_water_sources_leave_time_to_draw_the_main_picture(monkeypatch, tmp_path, warm):
    from plugins.nature_nearby import nature_nearby

    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    data = _payload()
    for name in ("recent", "species", "groups", "stats"):
        monkeypatch.setattr(sources, f"fetch_{name}", lambda *_args, name=name: data[name]["data"])
    now = [0.0]
    context = TaskContext.never_cancelled(deadline_monotonic=19, clock=lambda: now[0])

    def slow(_today, task):
        now[0] = task.deadline_monotonic
        task.raise_if_cancelled()

    def picture(urls, _, *, context, cached_only, **kwargs):
        assert not cached_only
        if not warm:
            assert context.remaining_seconds() >= 4
            now[0] += 4
        return {urls[0]: "photo"}

    monkeypatch.setattr(sources, "fetch_reservoirs", slow)
    monkeypatch.setattr(sources, "fetch_snow", slow)
    monkeypatch.setattr(nature_nearby, "load_thumbnails", picture)
    result, images = NatureNearby({"id": "nature_nearby"})._refresh({}, NOW, allow_network=True, context=context)
    assert result["water"]["error"] == "source_deadline" and result["snow"]["error"] == "deadline_budget"
    assert images and context.remaining_seconds() >= 4
    assert result["provenance"] is SourceProvenance.LIVE


def test_water_retry_after_is_local_to_each_optional_source(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    payload = _payload()
    for name in ("recent", "species", "groups", "stats"):
        monkeypatch.setattr(sources, f"fetch_{name}", lambda *_args, data=payload[name]["data"]: data)
    for name, fetch in WATER_FETCHERS.items():
        monkeypatch.setattr(sources, name, fetch)
    responses = [FakeResponse(503, headers={"Retry-After": "30"}) for _ in range(2)]
    session = FakeSession(responses)
    monkeypatch.setattr(sources, "get_http_client", lambda: HttpClient(session=session))
    parent = TaskContext.never_cancelled(deadline_monotonic=120, clock=lambda: 0)
    plugin = NatureNearby({"id": "nature_nearby"})

    result, _images = plugin._refresh({}, NOW, allow_network=True, context=parent)

    assert len(session.calls) == 2 and all(response.closed for response in responses)
    assert parent.remaining_seconds() == 120
    assert all(result[name]["error"] == "source_deadline" for name in ("water", "snow"))
    assert result["provenance"] is SourceProvenance.LIVE


def test_the_pictures_are_large_tiles_and_the_newest_finds_photo_takes_the_room_its_text_leaves(monkeypatch):
    from plugins.nature_nearby import render

    boxes = []
    monkeypatch.setattr(render, "_photo", lambda canvas, images, url, box, group: boxes.append(box))
    payload = _payload()
    payload["species"]["data"]["items"] = [
        {"count": 140 - index, "name": f"物种{index}", "scientific": "Sci name", "group": "Aves", "photo": None}
        for index in range(6)]
    payload["recent"]["data"]["items"] = [dict(payload["recent"]["data"]["items"][0], id=index) for index in range(8)]
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})

    hero, species, recent = boxes[0], boxes[1:1 + sources.SPECIES_TILES], boxes[1 + sources.SPECIES_TILES:]
    assert len(species) == sources.SPECIES_TILES == 4 and len(recent) == sources.RECENT_TILES == 4
    # The ranking's square photos never touch, the strip's are about a hundred pixels wide, all
    # inside their cards, and the newest find's photo leads the page.
    assert all(right - left == bottom - top == render.RANK_PHOTO for left, top, right, bottom in species)
    assert all(above[3] < below[1] for above, below in zip(species, species[1:]))
    assert all(right - left >= 95 and bottom - top >= 90 for left, top, right, bottom in recent)
    assert all(render.SPECIES_CARD[0] < box[0] and box[2] < render.SPECIES_CARD[2] for box in species)
    assert all(box[3] < render.RECENT_CARD[3] for box in recent)
    assert hero[2] - hero[0] >= 320 and hero[3] - hero[1] >= 220
    # With the species' lead to print, the photo gives it two lines and no more.
    boxes.clear()
    render_page((800, 480), _rich_payload(), {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    assert render.HERO_PHOTO_MIN <= boxes[0][3] - boxes[0][1] < hero[3] - hero[1]


def test_a_species_the_page_pictures_is_not_listed_again_among_the_threatened():
    from plugins.nature_nearby import render

    payload = _rich_payload()
    shown = render.pictured(payload)
    assert "Danaus plexippus" in shown
    assert [item["name"] for item in render._unshown(THREATENED["items"], shown)] == ["美洲鹈鹕"]
    # With nothing else to name, the list keeps what it has.
    assert render._unshown(THREATENED["items"][:1], shown) == THREATENED["items"][:1]


def test_the_most_active_observer_stands_on_the_foot_with_their_avatar(monkeypatch):
    from PIL import Image

    from plugins.nature_nearby import render

    icon = "https://static.inaturalist.org/attachments/users/icons/8953913/medium.jpg?1776529104"
    answers = {"observations": {"total_results": 6229},
               "observations/observers": {"total_results": 813, "results": [
                   {"observation_count": 278, "species_count": 116,
                    "user": {"login": "sms273", "icon": icon.replace("medium", "thumb"), "icon_url": icon}}]}}
    monkeypatch.setattr(sources, "_get_json", lambda url, *_args, **_kwargs: answers[url.split("/v1/")[1]])
    stats = sources.fetch_stats(sources.DEFAULT_HOME, 40, NOW, None)
    assert stats["top_icon"] == icon and stats["top_observer"] == "sms273"
    # An avatar anywhere but iNaturalist's own image hosts is not fetched.
    answers["observations/observers"]["results"][0]["user"] = {"login": "sms273", "icon_url": "https://example.com/a.jpg"}
    assert sources.fetch_stats(sources.DEFAULT_HOME, 40, NOW, None)["top_icon"] == ""

    payload = _payload()
    payload["stats"]["data"]["top_icon"] = icon
    plain = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    shown = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW,
                        {icon: Image.new("RGB", (96, 96), (200, 40, 160))})
    left, top = render.TURN_FOOT[0] + render.WATER_KEY_W + 6, render.FOOT_TOP - 1
    face = (left, top, left + render.FOOT_AVATAR, top + render.FOOT_AVATAR)
    assert (200, 40, 160) in set(shown.crop(face).convert("RGB").get_flattened_data())
    assert (200, 40, 160) not in set(plain.convert("RGB").get_flattened_data())
    # Round: the portrait's corners stay paper.
    assert shown.getpixel((face[0], face[1])) != (200, 40, 160)


def test_a_birds_chinese_name_or_its_lack_of_one_is_asked_once_and_kept(monkeypatch, tmp_path):
    from datetime import timedelta

    calls, failing = [], set()

    def fake_get_json(url, params, _context, max_bytes=0, headers=None):
        calls.append(params["q"])
        if params["q"] in failing:
            raise OSError("timed out")
        if params["q"] == "Aegolius acadicus":
            return {"results": [{"name": "Aegolius acadicus", "preferred_common_name": "棕榈鬼鸮"}]}
        return {"results": []}

    def birds():
        return [{"name": "Northern Saw-whet Owl", "scientific": "Aegolius acadicus"},
                {"name": "Western Tanager", "scientific": "Piranga ludoviciana"},
                {"name": "Mystery Gull", "scientific": "Larus incognitus"}]

    monkeypatch.setattr(sources, "_get_json", fake_get_json)
    path = tmp_path / "names" / "bird_names.json"
    failing.add("Larus incognitus")

    first = sources.chinese_bird_names(birds(), None, sources.BirdNames(path, NOW))
    again = sources.chinese_bird_names(birds(), None, sources.BirdNames(path, NOW + timedelta(hours=1)))

    assert [item["name"] for item in first] == [item["name"] for item in again] == [
        "棕榈鬼鸮", "Western Tanager", "Mystery Gull"]
    assert again[0]["name_en"] == "Northern Saw-whet Owl"
    # The name and the species without one are read from the file; the lookup that failed is asked again.
    assert calls == ["Aegolius acadicus", "Piranga ludoviciana", "Larus incognitus", "Larus incognitus"]
    assert set(json.loads(path.read_text(encoding="utf-8"))) == {"Aegolius acadicus", "Piranga ludoviciana"}

    # After thirty days each is asked again.
    del calls[:]
    sources.chinese_bird_names(birds(), None, sources.BirdNames(path, NOW + timedelta(days=31)))
    assert calls == ["Aegolius acadicus", "Piranga ludoviciana", "Larus incognitus"]


def test_the_kept_bird_names_stay_bounded_and_survive_a_damaged_file(monkeypatch, tmp_path):
    path = tmp_path / "bird_names.json"
    path.write_text("{not json", encoding="utf-8")
    kept = sources.BirdNames(path, NOW)
    assert kept.get("Aegolius acadicus") is None
    monkeypatch.setattr(sources, "BIRD_NAMES_KEPT", 3)
    for index in range(5):
        kept.put(f"Species {index}", "")
    kept.save()

    assert len(json.loads(path.read_text(encoding="utf-8"))) == 3
    assert sources.BirdNames(path, NOW).get("Species 4") == ""


def test_a_bird_place_too_long_for_its_line_takes_ebirds_short_form():
    from utils.page_canvas import PageCanvas

    from plugins.nature_nearby import render

    canvas = PageCanvas(render._palette({}))
    place = "Don Castro Regional Recreation Area"
    assert render._place_line(canvas, place, 11, 120) == "Don Castro RRA"
    assert render._place_line(canvas, place, 11, 400) == place


def test_without_birds_or_threatened_species_the_ranking_takes_the_whole_row(monkeypatch):
    from plugins.nature_nearby import render

    boxes = []
    original = render._card
    monkeypatch.setattr(render, "_card", lambda canvas, box, *args: (boxes.append(box), original(canvas, box, *args)))
    render_page((800, 480), _payload(), {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    assert (render.SPECIES_CARD[0], 58, 788, 250) in boxes and render.WATCH_CARD not in boxes


def test_the_card_beside_the_ranking_keeps_four_digit_counts_whole(monkeypatch):
    from plugins.nature_nearby import render

    drawn, fitted = _recorded(monkeypatch), []
    original = render.PageCanvas.fit
    monkeypatch.setattr(render.PageCanvas, "fit",
                        lambda self, *args: (fitted.append(original(self, *args)), fitted[-1])[1])
    payload = _rich_payload()
    payload["species"]["data"]["total"] = 1033
    payload["threatened"] = {"state": "live", "data": {**THREATENED, "total": 142, "partial": True}}
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW, {})
    assert "7 天 1,033 种" in drawn and {"7 天 1,033 种", "本周 142+ 种"} <= set(fitted)
    # Every card has its quiet doodles.
    assert {"leaf", "trophy", "bird", "alert", "clock"} == set(render.DOODLES)
