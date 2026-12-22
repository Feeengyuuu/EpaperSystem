import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.daily_wiki_page import daily_wiki_page as wiki_module  # noqa: E402
from plugins.daily_wiki_page.daily_wiki_page import DailyWikiPage, DEFAULT_FONT  # noqa: E402
from plugins.base_plugin.presentation import PresentationMode  # noqa: E402
from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance  # noqa: E402
from utils import cache_manager  # noqa: E402
from utils.cache_manager import CacheBudget, CachePathError  # noqa: E402


class FakeDeviceConfig:
    def __init__(self, resolution=(800, 480), timezone="America/Los_Angeles", orientation="horizontal"):
        self.resolution = resolution
        self.timezone = timezone
        self.orientation = orientation

    def get_resolution(self):
        return self.resolution

    def get_config(self, key=None, default=None):
        values = {"timezone": self.timezone, "orientation": self.orientation}
        if key is None:
            return values
        return values.get(key, default)


def make_plugin(tmp_path):
    plugin = DailyWikiPage({"id": "daily_wiki_page"})
    plugin._cache_dir = lambda create=True: tmp_path
    return plugin


def luma(color):
    red, green, blue = color[:3]
    return (red * 299 + green * 587 + blue * 114) / 1000


def canonical_theme(mode):
    palette = {
        "background": (244, 240, 230) if mode == "day" else (16, 21, 27),
        "panel": (255, 255, 255) if mode == "day" else (0, 0, 0),
        "ink": (10, 12, 15) if mode == "day" else (255, 255, 255),
        "muted": (74, 78, 84) if mode == "day" else (194, 196, 202),
        "rule": (185, 188, 194) if mode == "day" else (46, 48, 56),
        "accent": (56, 95, 143) if mode == "day" else (121, 174, 230),
    }
    return {
        "mode": mode,
        "requested_mode": "auto",
        "palette": palette,
        "css": {
            role: "#{:02x}{:02x}{:02x}".format(*color)
            for role, color in palette.items()
        },
    }


def image_digest(image):
    return hashlib.sha256(image.tobytes()).hexdigest()


DAILY_MEDIA_URL = "https://media.example.test/daily.png"
HISTORY_MEDIA_URL = "https://media.example.test/history.png"


class FakeImageResponse:
    def __init__(self, payload):
        self._payload = payload
        self.headers = {"Content-Length": str(len(payload))}
        self.closed = False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        for offset in range(0, len(self._payload), chunk_size):
            yield self._payload[offset : offset + chunk_size]

    def close(self):
        self.closed = True


class RecordingImageSession:
    def __init__(self, payloads=None, *, forbidden=False):
        self.payloads = payloads or {}
        self.forbidden = forbidden
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.forbidden:
            raise AssertionError(f"unexpected HTTP GET: {url}")
        return FakeImageResponse(self.payloads[url])


def png_bytes(color):
    output = BytesIO()
    Image.new("RGB", (96, 72), color).save(output, format="PNG")
    return output.getvalue()


def media_payload(plugin, current, language, settings):
    payload = plugin._payload_from_feed(sample_feed(), language, settings)
    payload["date"] = current.strftime("%Y-%m-%d")
    payload["image_url"] = DAILY_MEDIA_URL
    payload["history_image_url"] = HISTORY_MEDIA_URL
    return payload


def media_cache_path(tmp_path, url):
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return tmp_path / "media" / f"{key}.png"


def sample_feed():
    return {
        "tfa": {
            "titles": {"normalized": "Knowledge graph"},
            "description": "A network of entities and relationships",
            "extract": "A knowledge graph organizes information as entities and relationships. It can connect people, places, concepts, and events in a structure that supports search and discovery.",
            "thumbnail": {"source": "https://example.com/article.jpg"},
            "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Knowledge_graph"}},
        },
        "image": {
            "titles": {"normalized": "Daily image"},
            "thumbnail": {"source": "https://example.com/image.jpg"},
            "description": {"text": "A connected diagram"},
            "artist": {"text": "Example credit"},
        },
        "onthisday": [
            {"year": 1991, "text": "The first public web page was announced.", "pages": [{"titles": {"normalized": "1991年"}}, {"titles": {"normalized": "Flag page"}, "thumbnail": {"source": "https://example.com/flag.svg.png"}}, {"titles": {"normalized": "Map page"}, "thumbnail": {"source": "https://example.com/map.jpg"}}]},
            {"year": 2001, "text": "An encyclopedia project reached a wider audience."},
            {"year": 2005, "text": "A collaborative knowledge project grew."},
            {"year": 2010, "text": "A public digital archive expanded."},
            {"year": 2016, "text": "A research milestone was published."},
            {"year": 2020, "text": "This sixth event should not be included."},
        ],
        "mostread": {
            "articles": [
                {"titles": {"normalized": "Knowledge graph"}, "views": 1000},
                {"titles": {"normalized": "Wikipedia"}, "views": 900},
            ]
        },
    }


def test_fetch_feed_uses_official_per_wiki_rest_endpoint(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    captured = {}

    def fake_get_json(url, params=None):
        captured["url"] = url
        captured["params"] = params
        return {"tfa": {}}

    monkeypatch.setattr(plugin, "_get_json", fake_get_json)

    plugin._fetch_feed(
        datetime(2026, 8, 28, 1, 19),
        "zh",
    )

    assert captured == {
        "url": "https://zh.wikipedia.org/api/rest_v1/feed/featured/2026/08/28",
        "params": None,
    }


def test_daily_wiki_settings_refresh_on_display_default_enabled():
    settings_path = Path(__file__).resolve().parents[1] / "src" / "plugins" / "daily_wiki_page" / "settings.html"
    html = settings_path.read_text(encoding="utf-8")

    assert 'name="refreshOnDisplay"' in html
    assert 'value="true"' in html


def test_daily_wiki_font_defaults_to_microsoft_yahei_and_preserves_explicit_choice(tmp_path):
    plugin = make_plugin(tmp_path)
    settings_path = Path(__file__).resolve().parents[1] / "src" / "plugins" / "daily_wiki_page" / "settings.html"
    html = settings_path.read_text(encoding="utf-8")

    assert DEFAULT_FONT == "Microsoft YaHei"
    assert plugin._resolved_font_family({}) == "Microsoft YaHei"
    assert plugin._resolved_font_family({"fontFamily": ""}) == "Microsoft YaHei"
    assert plugin._resolved_font_family({"fontFamily": "Jost"}) == "Jost"
    assert plugin._resolved_font_family({"fontFamily": "LXGW WenKai"}) == "LXGW WenKai"
    assert "fontFamily.value = 'Microsoft YaHei';" in html
    assert "fontFamily.value = 'Jost';" not in html
    assert "fontFamily.value === 'Jost'" not in html


def test_daily_wiki_font_default_and_explicit_choice(monkeypatch, tmp_path):
    plugin = make_plugin(tmp_path)
    sentinel = object()
    calls = []

    def fake_get_font(family, size, weight="normal"):
        calls.append((family, size, weight))
        return sentinel

    monkeypatch.setattr(wiki_module, "get_font", fake_get_font)

    assert plugin._font(None, 18) is sentinel
    assert plugin._font("", 18) is sentinel
    assert plugin._font("Jost", 18, "bold") is sentinel
    assert calls == [
        ("Microsoft YaHei", 18, "normal"),
        ("Microsoft YaHei", 18, "normal"),
        ("Jost", 18, "bold"),
    ]


def test_daily_wiki_cjk_font_uses_shared_base_ui_resolver(monkeypatch, tmp_path):
    plugin = make_plugin(tmp_path)
    sentinel = object()
    calls = []

    def fake_base_ui_font(size, bold=False):
        calls.append((size, bold))
        return sentinel

    monkeypatch.setattr(wiki_module, "get_base_ui_font", fake_base_ui_font, raising=False)

    assert plugin._font("__cjk__", 21, "bold") is sentinel
    assert calls == [(21, True)]


def test_daily_wiki_cjk_font_prefers_microsoft_yahei_static_file(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    plugin_dir = tmp_path / "src" / "plugins" / "daily_wiki_page"
    static_fonts_dir = tmp_path / "src" / "static" / "fonts"
    plugin_dir.mkdir(parents=True)
    static_fonts_dir.mkdir(parents=True)
    yahei_path = static_fonts_dir / "msyh.ttf"
    noto_path = static_fonts_dir / "NotoSansSC-VF.ttf"
    yahei_path.touch()
    noto_path.touch()
    monkeypatch.setattr(plugin, "get_plugin_dir", lambda: plugin_dir)

    selected = plugin._cjk_font_path()

    assert selected.resolve() == yahei_path.resolve()


def test_daily_wiki_cjk_font_uses_tracked_noto_fallback_without_microsoft_yahei(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    tracked_noto_path = (
        Path(__file__).resolve().parents[1] / "src" / "static" / "fonts" / "NotoSansSC-VF.ttf"
    )
    original_is_file = Path.is_file

    def is_file_without_microsoft_yahei(path):
        if path.name in {"msyh.ttf", "msyh.ttc"}:
            return False
        return original_is_file(path)

    monkeypatch.setattr(Path, "is_file", is_file_without_microsoft_yahei)

    selected = plugin._cjk_font_path()

    assert tracked_noto_path.is_file()
    assert selected.resolve() == tracked_noto_path.resolve()

def test_payload_uses_daily_image_and_history_only(tmp_path):
    plugin = make_plugin(tmp_path)

    payload = plugin._payload_from_feed(sample_feed(), "en", {})

    assert payload["title"] == "Knowledge graph"
    assert payload["article_source"] == "featured article"
    assert payload["page_url"] == "https://en.wikipedia.org/wiki/Knowledge_graph"
    assert payload["image_url"] == "https://example.com/image.jpg"
    assert payload["daily_image_title"] == "Daily image"
    assert payload["image_caption"] == "A connected diagram"
    assert payload["image_source"] == "daily_image"
    assert payload["history_image_url"] == "https://example.com/map.jpg"
    assert payload["history_image_title"] == "Map page"
    assert payload["history_image_year"] == "1991"
    assert [item["year"] for item in payload["on_this_day"]] == ["1991", "2001", "2005", "2010", "2016"]
    assert all("topics_text" not in item for item in payload["on_this_day"])
    assert payload["most_read"] == []


def test_on_this_day_deduplicates_normalized_event_when_pages_change(tmp_path):
    plugin = make_plugin(tmp_path)
    feed = sample_feed()
    galileo_pages = [
        {"titles": {"normalized": "Galileo (spacecraft)"}},
        {"titles": {"normalized": "243 Ida"}},
        {"titles": {"normalized": "Minor-planet moon"}},
    ]
    feed["onthisday"] = [
        {
            "year": 2021,
            "text": "The second phase of a rapid-transit line opened.",
            "pages": [{"titles": {"normalized": "Thomson-East Coast Line"}}],
        },
        {
            "year": 1993,
            "text": "The NASA spacecraft Galileo flew by 243 Ida (both pictured).",
            "pages": galileo_pages,
        },
        {
            "year": 1993,
            "text": "THE NASA SPACECRAFT GALILEO—FLEW BY 243 IDA!",
            "pages": [
                {"titles": {"normalized": "Galileo (spacecraft)"}},
                {"titles": {"normalized": "Dactyl (moon)"}},
            ],
        },
        {
            "year": 1987,
            "text": "Construction began on the Ryugyong Hotel.",
            "pages": [{"titles": {"normalized": "Ryugyong Hotel"}}],
        },
        {
            "year": 1973,
            "text": "The Norrmalmstorg robbery ended.",
            "pages": [{"titles": {"normalized": "Norrmalmstorg robbery"}}],
        },
        {
            "year": 1963,
            "text": "Martin Luther King Jr. delivered the I Have a Dream speech.",
            "pages": [{"titles": {"normalized": "I Have a Dream"}}],
        },
    ]

    payload = plugin._payload_from_feed(feed, "en", {})

    assert [item["year"] for item in payload["on_this_day"]] == [
        "2021",
        "1993",
        "1987",
        "1973",
        "1963",
    ]
    assert payload["on_this_day"][1]["text"] == (
        "The NASA spacecraft Galileo flew by 243 Ida (both pictured)."
    )


def test_on_this_day_keeps_same_year_same_pages_when_event_text_differs(tmp_path):
    plugin = make_plugin(tmp_path)
    feed = sample_feed()
    shared_pages = [
        {"titles": {"normalized": "Galileo (spacecraft)"}},
        {"titles": {"normalized": "1993"}},
    ]
    feed["onthisday"] = [
        {
            "year": 1993,
            "text": "Galileo photographed the asteroid 243 Ida.",
            "pages": shared_pages,
        },
        {
            "year": 1993,
            "text": "The Oslo Accords were signed.",
            "pages": list(reversed(shared_pages)),
        },
    ]

    payload = plugin._payload_from_feed(feed, "en", {})

    assert payload["on_this_day"] == [
        {"year": "1993", "text": "Galileo photographed the asteroid 243 Ida."},
        {"year": "1993", "text": "The Oslo Accords were signed."},
    ]


@pytest.mark.parametrize("annotation", ["(pictured)", "(both pictured)", "（图）", "（圖）"])
def test_history_event_signature_ignores_pictorial_annotations(tmp_path, annotation):
    plugin = make_plugin(tmp_path)

    signature = plugin._history_event_signature(
        "1993",
        f"The NASA spacecraft Galileo flew by 243 Ida {annotation}.",
    )

    assert signature == plugin._history_event_signature(
        "1993",
        "THE NASA SPACECRAFT GALILEO—FLEW BY 243 IDA!",
    )


def test_history_image_tracks_displayed_events(tmp_path):
    plugin = make_plugin(tmp_path)
    feed = sample_feed()
    feed["onthisday"][0]["text"] = ""
    feed["onthisday"][0]["pages"] = [{"titles": {"normalized": "Skipped event"}, "thumbnail": {"source": "https://example.com/skipped.jpg"}}]
    feed["onthisday"][1]["pages"] = [{"titles": {"normalized": "Selected event"}, "thumbnail": {"source": "https://example.com/selected.jpg"}}]

    selected = plugin._on_this_day_items(feed, {}, date_page_events=[])
    history_image = plugin._history_image_from_feed(feed, selected)

    assert selected[0]["year"] == "2001"
    assert history_image["url"] == "https://example.com/selected.jpg"
    assert history_image["title"] == "Selected event"
    assert history_image["year"] == "2001"


def test_history_image_scans_beyond_six_events_for_selected_item(tmp_path):
    plugin = make_plugin(tmp_path)
    feed = sample_feed()
    feed["onthisday"] = [
        {"year": 1900 + index, "text": "", "pages": []}
        for index in range(6)
    ]
    feed["onthisday"].append(
        {
            "year": 2007,
            "text": "The seventh feed item is the first displayable event.",
            "pages": [
                {
                    "titles": {"normalized": "Seventh selected event"},
                    "thumbnail": {"source": "https://example.com/seventh.jpg"},
                }
            ],
        }
    )

    selected = plugin._on_this_day_items(feed, {}, date_page_events=[])
    history_image = plugin._history_image_from_feed(feed, selected)

    assert selected == [
        {"year": "2007", "text": "The seventh feed item is the first displayable event."}
    ]
    assert history_image == {
        "url": "https://example.com/seventh.jpg",
        "title": "Seventh selected event",
        "year": "2007",
        "event_index": 0,
    }


def test_simplified_chinese_keeps_daily_image_with_its_caption(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    feed = sample_feed()
    feed["image"]["description"] = {"text": "一张关联示意图", "lang": "zh"}

    def fake_get_json(url, params=None):
        if params["action"] == "query":
            return {
                "query": {
                    "pages": [{
                        "pageid": 100,
                        "title": "Knowledge graph",
                        "extract": "Knowledge graph article extract.",
                        "thumbnail": {"source": "https://example.com/article-zh.jpg"},
                    }]
                }
            }
        if params["action"] == "parse":
            return {"parse": {"displaytitle": "Knowledge graph"}}
        raise AssertionError(params)

    monkeypatch.setattr(plugin, "_get_json", fake_get_json)
    monkeypatch.setattr(plugin, "_convert_zh_cn_texts", lambda values: values)

    payload = plugin._payload_from_feed(feed, "zh-cn", {})

    assert payload["image_url"] == "https://example.com/image.jpg"
    assert payload["image_caption"] == "一张关联示意图"
    assert payload["daily_image_title"] == "Daily image"
    assert payload["image_source"] == "daily_image"


GERMANICUS_FILE = "File:Bust of Germanicus, front - Getty Museum (2021.66).jpg"
GERMANICUS_ZH_PAGE = (
    "{{Featurepic/format\n"
    "| type = packed-hover\n"
    "| Image = Bust of Germanicus, front - Getty Museum (2021.66).jpg\n"
    "| Content = [[蓋蒂別墅]]收藏的[[日耳曼尼庫斯|凱撒]][[胸像|半身大理石像]]\n"
    "}}"
)


def germanicus_feed():
    feed = sample_feed()
    feed["image"] = {
        "title": GERMANICUS_FILE,
        "thumbnail": {"source": "https://thumb.example.test/germanicus.jpg"},
        "description": {
            "text": "Bust of Germanicus, Getty Villa, California.",
            "lang": "en",
        },
        "artist": {"text": "J. Paul Getty Museum"},
        "structured": {"captions": {"en": "Ancient Roman marble bust", "zh-hant": "蓋蒂別墅收藏的半身像"}},
    }
    return feed


def zh_api(revision_content=None, parsed_html=None, image_info=None, calls=None):
    """Fake zh.wikipedia API for the daily-picture page, caption parse and image info."""
    calls = calls if calls is not None else []

    def get_json(url, params=None):
        calls.append(("GET", params))
        if params.get("prop") == "revisions":
            if revision_content is None:
                return {"query": {"pages": [{"title": params["titles"], "missing": True}]}}
            return {"query": {"pages": [{"title": params["titles"], "revisions": [
                {"slots": {"main": {"content": revision_content}}}]}]}}
        if params.get("prop") == "imageinfo":
            if image_info is None:
                raise RuntimeError("imageinfo unavailable")
            return {"query": {"pages": [{"title": params["titles"], "imageinfo": [image_info]}]}}
        raise RuntimeError(f"unexpected zh API call: {params}")

    def post_json(url, data=None):
        calls.append(("POST", data))
        if parsed_html is None:
            raise RuntimeError("parse unavailable")
        return {"parse": {"text": parsed_html}}

    return get_json, post_json, calls


def chinese_daily_image(plugin, feed, now=datetime(2026, 10, 10, 9, 0)):
    featured = feed["image"]
    current = {
        "image_url": plugin._image_url(featured),
        "image_caption": plugin._image_caption(featured),
        "daily_image_title": plugin._page_title(featured),
        "image_credit": plugin._image_credit(featured),
        "image_source": "daily_image",
    }
    current.update(plugin._chinese_daily_image(featured, current, now))
    return current


def test_zh_daily_picture_caption_replaces_english_commons_description(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    get_json, post_json, calls = zh_api(
        revision_content=GERMANICUS_ZH_PAGE,
        parsed_html=(
            '<div class="mw-content-ltr mw-parser-output" lang="zh-CN"><p>'
            '<a href="/wiki/x">盖蒂别墅</a>收藏的<a href="/wiki/y">凯撒</a>'
            '<a href="/wiki/z">半身大理石像</a>\n</p></div>'
        ),
    )
    monkeypatch.setattr(plugin, "_get_json", get_json)
    monkeypatch.setattr(plugin, "_post_json", post_json)

    image = chinese_daily_image(plugin, germanicus_feed())

    assert image["image_caption"] == "盖蒂别墅收藏的凯撒半身大理石像"
    assert image["image_url"] == "https://thumb.example.test/germanicus.jpg"
    assert image["image_credit"] == "J. Paul Getty Museum"
    assert calls[0][1]["titles"] == "Wikipedia:每日图片/2026年10月10日"
    assert calls[1][1]["variant"] == "zh-cn"
    assert "<ref" not in calls[1][1]["text"]


def test_zh_daily_picture_caption_parses_locally_when_parser_fails(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    page = GERMANICUS_ZH_PAGE.replace(
        "[[胸像|半身大理石像]]",
        "[[胸像|半身大理石像]]（{{lang|en|Germanicus}}，''Getty''）<ref>注</ref>"
        "，[[喜马偕尔邦|-{zh-cn:喜马偕尔邦;zh-tw:喜馬恰爾邦}-]]{{Convert|4166|m|ft|0}}",
    )
    get_json, post_json, _calls = zh_api(revision_content=page, parsed_html=None)
    monkeypatch.setattr(plugin, "_get_json", get_json)
    monkeypatch.setattr(plugin, "_post_json", post_json)

    image = chinese_daily_image(plugin, germanicus_feed())

    # No wiki markup survives; the offline character table simplifies common characters only.
    assert image["image_caption"] == "蓋蒂别墅收藏的凱撒半身大理石像（Germanicus，Getty），喜马偕尔邦4166米"


def test_zh_daily_picture_with_a_different_file_shows_that_picture(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    page = (
        "{{Featurepic/format\n| Image = 双龙桥 - 2025-05-04 14.jpg\n"
        "| Content = 云南[[建水县]]的[[双龙桥]]。\n}}"
    )
    get_json, post_json, _calls = zh_api(
        revision_content=page,
        parsed_html="<p>云南建水县的双龙桥。</p>",
        image_info={
            "thumburl": "https://upload.example.test/960px-shuanglong.jpg",
            "extmetadata": {"Artist": {"value": '<a href="//x">Zhang San</a>'}},
        },
    )
    monkeypatch.setattr(plugin, "_get_json", get_json)
    monkeypatch.setattr(plugin, "_post_json", post_json)

    image = chinese_daily_image(plugin, germanicus_feed())

    assert image["image_url"] == "https://upload.example.test/960px-shuanglong.jpg"
    assert image["image_caption"] == "云南建水县的双龙桥。"
    assert image["image_credit"] == "Zhang San"
    assert image["daily_image_title"] == "File:双龙桥 - 2025-05-04 14.jpg"
    assert image["image_source"] == "daily_image"


def test_zh_daily_picture_missing_uses_structured_chinese_caption(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    get_json, post_json, _calls = zh_api(revision_content=None)
    monkeypatch.setattr(plugin, "_get_json", get_json)
    monkeypatch.setattr(plugin, "_post_json", post_json)

    image = chinese_daily_image(plugin, germanicus_feed())

    assert image["image_caption"] == "蓋蒂別墅收藏的半身像"
    assert image["image_url"] == "https://thumb.example.test/germanicus.jpg"


def test_zh_daily_picture_other_file_without_image_info_keeps_feed_picture(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    page = "{{Featurepic/format\n| Image = Other.jpg\n| Content = 另一张图片。\n}}"
    get_json, post_json, _calls = zh_api(revision_content=page, parsed_html="<p>另一张图片。</p>")
    monkeypatch.setattr(plugin, "_get_json", get_json)
    monkeypatch.setattr(plugin, "_post_json", post_json)

    image = chinese_daily_image(plugin, germanicus_feed())

    assert image["image_url"] == "https://thumb.example.test/germanicus.jpg"
    assert image["image_caption"] == "蓋蒂別墅收藏的半身像"


def test_zh_page_never_captions_the_daily_image_in_english(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    feed = germanicus_feed()
    del feed["image"]["structured"]

    def offline(*_args, **_kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(plugin, "_get_json", offline)
    monkeypatch.setattr(plugin, "_post_json", offline)

    image = chinese_daily_image(plugin, feed)

    assert image["image_caption"] == "维基共享资源每日图片"


def test_zh_payload_end_to_end_uses_zh_daily_picture(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    get_json, post_json, _calls = zh_api(
        revision_content=GERMANICUS_ZH_PAGE,
        parsed_html="<p>盖蒂别墅收藏的凯撒半身大理石像</p>",
    )

    def fake_get_json(url, params=None):
        if params.get("prop") in {"revisions", "imageinfo"}:
            return get_json(url, params)
        raise RuntimeError("article enrichment offline")

    monkeypatch.setattr(plugin, "_get_json", fake_get_json)
    monkeypatch.setattr(plugin, "_post_json", post_json)
    monkeypatch.setattr(plugin, "_fetch_zh_date_page_events", lambda _now: [])
    monkeypatch.setattr(plugin, "_convert_zh_cn_texts", lambda values: [plugin._to_simplified_cn(v) for v in values])

    payload = plugin._payload_from_feed(germanicus_feed(), "zh-cn", {}, now=datetime(2026, 10, 10, 9, 0))

    assert payload["image_caption"] == "盖蒂别墅收藏的凯撒半身大理石像"
    assert payload["image_url"] == "https://thumb.example.test/germanicus.jpg"


def test_english_payload_keeps_commons_description(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    monkeypatch.setattr(plugin, "_get_json", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no zh call")))

    payload = plugin._payload_from_feed(germanicus_feed(), "en", {}, now=datetime(2026, 10, 10, 9, 0))

    assert payload["image_caption"] == "Bust of Germanicus, Getty Villa, California."


def test_image_caption_collapses_duplicate_chinese_sentence_punctuation(tmp_path):
    plugin = make_plugin(tmp_path)
    feed = sample_feed()
    feed["image"]["description"] = {"text": "\u8fd9\u662f\u4e00\u6bb5\u56fe\u7247\u8bf4\u660e\u3002\u3002"}

    payload = plugin._payload_from_feed(feed, "zh-cn", {})

    assert payload["image_caption"] == "\u8fd9\u662f\u4e00\u6bb5\u56fe\u7247\u8bf4\u660e\u3002"


def test_daily_payload_fetches_once_then_uses_cache(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    calls = {"fetch": 0}

    def fake_fetch(now, language, fallback_language, settings):
        calls["fetch"] += 1
        payload = plugin._payload_from_feed(sample_feed(), language, settings)
        payload["date"] = now.strftime("%Y-%m-%d")
        return payload

    monkeypatch.setattr(plugin, "_fetch_live_payload", fake_fetch)

    now = datetime(2026, 6, 25, 10, 0)
    first = plugin._daily_payload({"language": "en"}, now)
    second = plugin._daily_payload({"language": "en"}, now)

    assert first["source_state"] == "live"
    assert second["source_state"] == "cache"
    assert calls["fetch"] == 1


def test_daily_payload_ignores_v6_cache_and_fetches_current_source(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 8, 28, 1, 19)
    settings = {
        "language": "zh-cn",
        "fallbackLanguage": "en",
        "showImage": True,
        "showOnThisDay": True,
    }
    plugin._write_cache(
        {
            "schema": "daily-wiki-page-v6",
            "cache_key": "7a19ac743fc6ac9e52dedacc752db098f8202579",
            "generated_at": "2026-08-28T01:19:00-07:00",
            "payload": {
                "date": "2026-08-28",
                "language": "en",
                "source": "Wikimedia",
                "title": "Cached English fallback",
                "extract": "Cached English content.",
                "source_state": "live",
            },
        }
    )
    calls = {"fetch": 0}

    def fake_fetch(current, language, fallback_language, current_settings):
        calls["fetch"] += 1
        assert language == "zh-cn"
        assert fallback_language == "en"
        assert current_settings == settings
        return {
            "date": current.strftime("%Y-%m-%d"),
            "language": "zh-cn",
            "source": "Wikimedia",
            "title": "Fresh Chinese source",
            "extract": "Fresh Chinese content.",
        }

    monkeypatch.setattr(plugin, "_fetch_live_payload", fake_fetch)

    payload = plugin._daily_payload(settings, now)

    assert calls["fetch"] == 1
    assert payload["language"] == "zh-cn"
    assert payload["title"] == "Fresh Chinese source"
    assert payload["source_state"] == "live"
    assert plugin._read_cache()["schema"] == "daily-wiki-page-v10"


def test_daily_payload_rejects_v6_cache_when_live_fetch_fails(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 8, 28, 1, 19)
    settings = {
        "language": "zh-cn",
        "fallbackLanguage": "en",
        "showImage": True,
        "showOnThisDay": True,
        "forceRefresh": True,
    }
    plugin._write_cache(
        {
            "schema": "daily-wiki-page-v6",
            "cache_key": "7a19ac743fc6ac9e52dedacc752db098f8202579",
            "payload": {
                "date": "2026-08-28",
                "language": "en",
                "source": "Wikimedia",
                "title": "Cached English fallback",
                "extract": "Cached English content.",
            },
        }
    )
    monkeypatch.setattr(
        plugin,
        "_fetch_live_payload",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("private upstream detail")),
    )

    payload = plugin._daily_payload(settings, now)

    assert payload["source_state"] == "local"
    assert payload["_source_provenance"] == "local_fallback"
    assert payload["source"] == "Local Encyclopedia"
    assert payload["language"] == "zh-cn"
    assert payload["title"] != "Cached English fallback"


def test_daily_wiki_theme_only_opposite_palette_reuses_warm_source_cache(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 6, 25, 10, 0)
    fetch_calls = 0

    def fake_fetch(current, language, _fallback_language, settings):
        nonlocal fetch_calls
        fetch_calls += 1
        return media_payload(plugin, current, language, settings)

    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)
    monkeypatch.setattr(plugin, "_fetch_live_payload", fake_fetch)
    monkeypatch.setattr(plugin, "_write_context", lambda *_args: None)
    warm_session = RecordingImageSession(
        {
            DAILY_MEDIA_URL: png_bytes((30, 90, 160)),
            HISTORY_MEDIA_URL: png_bytes((180, 120, 45)),
        }
    )
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: warm_session)

    day_settings = {
        "language": "en",
        "theme": "dark",
        "_inkypi_theme": canonical_theme("day"),
    }
    night_settings = {
        "language": "en",
        "theme": "paper",
        "_inkypi_theme": canonical_theme("night"),
        "_theme_render_only": True,
    }
    day = plugin.generate_image(day_settings, FakeDeviceConfig())

    assert [url for url, _kwargs in warm_session.calls] == [
        DAILY_MEDIA_URL,
        HISTORY_MEDIA_URL,
    ]
    assert all(call[1]["stream"] is True for call in warm_session.calls)
    assert all(call[1]["timeout"] == (5, 12) for call in warm_session.calls)
    cached_media = [
        media_cache_path(tmp_path, DAILY_MEDIA_URL),
        media_cache_path(tmp_path, HISTORY_MEDIA_URL),
    ]

    forbidden_session = RecordingImageSession(forbidden=True)
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden_session)
    night = plugin.generate_image(night_settings, FakeDeviceConfig())

    assert fetch_calls == 1
    assert forbidden_session.calls == []
    assert all(path.is_file() for path in cached_media)
    assert all(len(path.stem) == 64 and path.stem.isalnum() for path in cached_media)
    assert plugin._cache_key("2026-06-25", day_settings, "en", "") == plugin._cache_key(
        "2026-06-25",
        night_settings,
        "en",
        "",
    )
    assert image_digest(day) != image_digest(night)
    assert plugin._palette({**day_settings, "theme": "paper"}) == plugin._palette(
        day_settings,
    )


def test_daily_wiki_normal_render_reuses_cached_media_without_http(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 6, 25, 10, 0)

    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)
    monkeypatch.setattr(
        plugin,
        "_fetch_live_payload",
        lambda current, language, _fallback, settings: media_payload(
            plugin,
            current,
            language,
            settings,
        ),
    )
    monkeypatch.setattr(plugin, "_write_context", lambda *_args: None)
    warm_session = RecordingImageSession(
        {
            DAILY_MEDIA_URL: png_bytes((30, 90, 160)),
            HISTORY_MEDIA_URL: png_bytes((180, 120, 45)),
        }
    )
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: warm_session)
    settings = {"language": "en", "_inkypi_theme": canonical_theme("day")}

    plugin.generate_image(settings, FakeDeviceConfig())
    forbidden_session = RecordingImageSession(forbidden=True)
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden_session)
    plugin.generate_image(settings, FakeDeviceConfig())

    assert len(warm_session.calls) == 2
    assert forbidden_session.calls == []


def test_daily_wiki_normal_render_refreshes_stale_cached_media(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    cache_path = media_cache_path(tmp_path, DAILY_MEDIA_URL)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(png_bytes((12, 34, 56)))
    stale_timestamp = time.time() - (2 * 60 * 60)
    os.utime(cache_path, (stale_timestamp, stale_timestamp))
    session = RecordingImageSession(
        {DAILY_MEDIA_URL: png_bytes((210, 120, 30))},
    )
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: session)

    loaded = plugin._download_image(
        DAILY_MEDIA_URL,
        (96, 72),
        {"imageCacheHours": 1},
    )

    assert loaded.getpixel((0, 0)) == (210, 120, 30)
    assert [url for url, _kwargs in session.calls] == [DAILY_MEDIA_URL]
    with Image.open(cache_path) as refreshed:
        assert refreshed.convert("RGB").getpixel((0, 0)) == (210, 120, 30)


def test_daily_wiki_fresh_media_read_does_not_extend_download_age(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    cache_path = media_cache_path(tmp_path, DAILY_MEDIA_URL)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(png_bytes((18, 52, 86)))
    downloaded_at = time.time() - (30 * 60)
    os.utime(cache_path, (downloaded_at, downloaded_at))
    forbidden_session = RecordingImageSession(forbidden=True)
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden_session)

    loaded = plugin._download_image(
        DAILY_MEDIA_URL,
        (96, 72),
        {"imageCacheHours": 1},
    )

    assert loaded.getpixel((0, 0)) == (18, 52, 86)
    assert cache_path.stat().st_mtime == pytest.approx(
        downloaded_at,
        abs=0.01,
        rel=0,
    )
    assert forbidden_session.calls == []


def test_daily_wiki_theme_only_reuses_stale_media_without_http(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    cache_path = media_cache_path(tmp_path, DAILY_MEDIA_URL)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_bytes(png_bytes((24, 68, 112)))
    stale_timestamp = time.time() - (2 * 60 * 60)
    os.utime(cache_path, (stale_timestamp, stale_timestamp))
    forbidden_session = RecordingImageSession(forbidden=True)
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden_session)

    loaded = plugin._download_image(
        DAILY_MEDIA_URL,
        (96, 72),
        {"imageCacheHours": 1, "_theme_render_only": True},
    )

    assert loaded.getpixel((0, 0)) == (24, 68, 112)
    assert forbidden_session.calls == []


def test_daily_wiki_media_url_change_uses_a_new_cache_object(tmp_path):
    plugin = make_plugin(tmp_path)
    first = plugin._media_cache_path(DAILY_MEDIA_URL)
    second = plugin._media_cache_path(f"{DAILY_MEDIA_URL}?revision=2")

    plugin._write_cached_media(first, Image.new("RGB", (8, 8), (10, 20, 30)))
    plugin._write_cached_media(second, Image.new("RGB", (8, 8), (40, 50, 60)))

    assert first != second
    assert first.is_file()
    assert second.is_file()
    assert len(first.stem) == 64
    assert len(second.stem) == 64


def test_daily_wiki_media_cache_uses_managed_budget_namespace(tmp_path):
    plugin = make_plugin(tmp_path)

    namespace = plugin._media_cache_namespace()

    assert namespace.root == tmp_path / "media"
    assert namespace.budget == CacheBudget(
        max_age_seconds=30 * 24 * 60 * 60,
        max_files=256,
        max_bytes=50 * 1024 * 1024,
    )
    assert wiki_module.MEDIA_CACHE_BUDGET == namespace.budget


def test_daily_wiki_atomic_cache_replace_failure_preserves_existing_file(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    cache_path = plugin._media_cache_path(DAILY_MEDIA_URL)
    plugin._write_cached_media(
        cache_path,
        Image.new("RGB", (8, 8), (10, 20, 30)),
    )
    original = cache_path.read_bytes()

    def fail_replace(_source, _target):
        raise PermissionError("simulated atomic replace failure")

    monkeypatch.setattr(cache_manager.os, "replace", fail_replace)
    plugin._write_cached_media(
        cache_path,
        Image.new("RGB", (8, 8), (200, 210, 220)),
    )

    assert cache_path.read_bytes() == original
    assert not list(cache_path.parent.glob("*.tmp"))


def test_daily_wiki_media_cache_rejects_symlink_root_without_os_privileges(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    media_root = tmp_path / "media"
    media_root.mkdir()
    original = Path.is_symlink
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda path: path == media_root or original(path),
    )

    with pytest.raises(CachePathError):
        plugin._media_cache_path(DAILY_MEDIA_URL)


def test_daily_wiki_theme_only_reads_stale_cached_media_without_http(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 6, 25, 10, 0)

    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)
    monkeypatch.setattr(
        plugin,
        "_fetch_live_payload",
        lambda current, language, _fallback, settings: media_payload(
            plugin,
            current,
            language,
            settings,
        ),
    )
    monkeypatch.setattr(plugin, "_write_context", lambda *_args: None)
    plugin._daily_payload({"language": "en"}, now)
    for url, payload in (
        (DAILY_MEDIA_URL, png_bytes((30, 90, 160))),
        (HISTORY_MEDIA_URL, png_bytes((180, 120, 45))),
    ):
        path = media_cache_path(tmp_path, url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        os.utime(path, (1, 1))

    forbidden_session = RecordingImageSession(forbidden=True)
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden_session)
    image = plugin.generate_image(
        {
            "language": "en",
            "_inkypi_theme": canonical_theme("night"),
            "_theme_render_only": True,
        },
        FakeDeviceConfig(),
    )

    assert image.size == (800, 480)
    assert forbidden_session.calls == []


def test_daily_wiki_theme_only_with_warm_source_and_cold_media_stays_offline(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 6, 25, 10, 0)
    fetch_calls = 0

    def fake_fetch(current, language, _fallback, settings):
        nonlocal fetch_calls
        fetch_calls += 1
        return media_payload(plugin, current, language, settings)

    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)
    monkeypatch.setattr(plugin, "_fetch_live_payload", fake_fetch)
    monkeypatch.setattr(plugin, "_write_context", lambda *_args: None)
    plugin._daily_payload({"language": "en"}, now)
    assert not (tmp_path / "media").exists()

    forbidden_session = RecordingImageSession(forbidden=True)
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden_session)
    image = plugin.generate_image(
        {
            "language": "en",
            "_inkypi_theme": canonical_theme("night"),
            "_theme_render_only": True,
        },
        FakeDeviceConfig(),
    )

    assert image.size == (800, 480)
    assert fetch_calls == 1
    assert forbidden_session.calls == []


def test_daily_wiki_theme_only_with_corrupt_media_stays_offline(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 6, 25, 10, 0)

    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)
    monkeypatch.setattr(
        plugin,
        "_fetch_live_payload",
        lambda current, language, _fallback, settings: media_payload(
            plugin,
            current,
            language,
            settings,
        ),
    )
    monkeypatch.setattr(plugin, "_write_context", lambda *_args: None)
    plugin._daily_payload({"language": "en"}, now)
    for url in (DAILY_MEDIA_URL, HISTORY_MEDIA_URL):
        path = media_cache_path(tmp_path, url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"not a valid image")

    forbidden_session = RecordingImageSession(forbidden=True)
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden_session)
    image = plugin.generate_image(
        {
            "language": "en",
            "_inkypi_theme": canonical_theme("night"),
            "_theme_render_only": True,
        },
        FakeDeviceConfig(),
    )

    assert image.size == (800, 480)
    assert forbidden_session.calls == []


def test_render_page_returns_display_image(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    payload = plugin._payload_from_feed(sample_feed(), "en", {})
    payload["source_state"] = "live"
    payload["date"] = "2026-06-25"

    monkeypatch.setattr(plugin, "_download_image", lambda *_args, **_kwargs: Image.new("RGB", (320, 240), (80, 120, 160)))

    image = plugin._render_page((800, 480), payload, {}, datetime(2026, 6, 25, 10, 0))

    assert isinstance(image, Image.Image)
    assert image.size == (800, 480)


def test_render_page_downloads_selected_history_image_with_positive_target(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    payload = plugin._payload_from_feed(sample_feed(), "zh-cn", {})
    payload["source_state"] = "live"
    payload["date"] = "2026-06-25"
    calls = []

    def fake_download(url, target_size, _settings):
        calls.append((url, target_size))
        return Image.new("RGB", (max(1, target_size[0]), max(1, target_size[1])), (80, 120, 160))

    monkeypatch.setattr(plugin, "_download_image", fake_download)

    plugin._render_page((800, 480), payload, {"language": "zh-cn"}, datetime(2026, 6, 25, 10, 0))

    history_targets = [target for url, target in calls if url == payload["history_image_url"]]
    assert history_targets
    assert all(width > 0 and height > 0 for width, height in history_targets)


def test_zh_date_page_events_keep_link_text(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    html = """
    <h2 id="\u5927\u4e8b\u8bb0">\u5927\u4e8b\u8bb0</h2>
    <ul><li><a href="/wiki/1991\u5e74">1991\u5e74</a>\uff1a\u514b\u7f57\u5730\u4e9a\u548c<a href="/wiki/\u65af\u6d1b\u6587\u5c3c\u4e9a">\u65af\u6d1b\u6587\u5c3c\u4e9a</a>\u5404\u81ea\u5ba3\u5e03\u8131\u79bb\u5357\u65af\u62c9\u592b\u72ec\u7acb\u3002</li></ul>
    <h2 id="\u51fa\u751f">\u51fa\u751f</h2>
    <ul><li>1991\u5e74\uff1a\u4e0d\u5e94\u8be5\u8bfb\u5230\u51fa\u751f\u533a\u5757</li></ul>
    """
    monkeypatch.setattr(plugin, "_get_json", lambda *_args, **_kwargs: {"parse": {"text": html}})

    events = plugin._fetch_zh_date_page_events(datetime(2026, 6, 25, 10, 0))

    assert events == [{"year": "1991", "text": "\u514b\u7f57\u5730\u4e9a\u548c\u65af\u6d1b\u6587\u5c3c\u4e9a\u5404\u81ea\u5ba3\u5e03\u8131\u79bb\u5357\u65af\u62c9\u592b\u72ec\u7acb\u3002"}]


def test_zh_date_page_events_drop_a_broken_links_raw_brackets(tmp_path, monkeypatch):
    # 2026-10-28: an edit wrote "[[赫魯雪夫[[", which the page shows as raw brackets.
    plugin = make_plugin(tmp_path)
    html = """
    <h2 id="大事记">大事记</h2>
    <ul><li><a href="/wiki/1962年">1962年</a>：<a href="/wiki/x">苏联共产党</a>第一书记[[赫鲁晓夫[[宣布自古巴撤回所有武器。</li>
    <li>1963年：[[甲|乙]]与{{丙}}。</li></ul>
    <h2 id="出生">出生</h2>
    """
    monkeypatch.setattr(plugin, "_get_json", lambda *_args, **_kwargs: {"parse": {"text": html}})

    events = plugin._fetch_zh_date_page_events(datetime(2026, 10, 28, 10, 0))

    assert events == [
        {"year": "1962", "text": "苏联共产党第一书记赫鲁晓夫宣布自古巴撤回所有武器。"},
        {"year": "1963", "text": "乙与丙。"},
    ]
    # Text already cached with the brackets is cleaned where it is wrapped for the page.
    assert plugin._clean_text("第一书记[[赫鲁晓夫[[宣布") == "第一书记赫鲁晓夫宣布"


def test_zh_date_page_text_restores_missing_link_text(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    feed = sample_feed()
    feed["onthisday"][0] = {
        "year": 1991,
        "text": "\u548c\u5404\u81ea\u5ba3\u5e03\u8131\u79bb\u5357\u65af\u62c9\u592b\u72ec\u7acb\uff0c\u968f\u540e\u5f15\u53d1\u957f\u671f\u7684\u5357\u65af\u62c9\u592b\u5185\u6218\u3002",
        "pages": [
            {"titles": {"normalized": "1991\u5e74"}},
            {"titles": {"normalized": "\u514b\u7f57\u5730\u4e9a"}},
            {"titles": {"normalized": "\u65af\u6d1b\u6587\u5c3c\u4e9a"}},
            {"titles": {"normalized": "\u5357\u65af\u62c9\u592b\u5185\u6218"}},
        ],
    }
    full_text = "\u514b\u7f57\u5730\u4e9a\u548c\u65af\u6d1b\u6587\u5c3c\u4e9a\u5404\u81ea\u5ba3\u5e03\u8131\u79bb\u5357\u65af\u62c9\u592b\u72ec\u7acb\uff0c\u968f\u540e\u5f15\u53d1\u957f\u671f\u7684\u5357\u65af\u62c9\u592b\u5185\u6218\u3002"
    monkeypatch.setattr(plugin, "_fetch_zh_date_page_events", lambda _now: [{"year": "1991", "text": full_text}])
    monkeypatch.setattr(plugin, "_apply_simplified_chinese_variant", lambda payload, _article: payload)

    payload = plugin._payload_from_feed(feed, "zh-cn", {}, now=datetime(2026, 6, 25, 10, 0))

    assert payload["on_this_day"][0]["text"] == full_text


def test_local_fallback_uses_requested_language_when_available(tmp_path):
    plugin = make_plugin(tmp_path)

    payload = plugin._local_fallback_payload("zh-cn", "2026-06-25")

    assert payload["language"] == "zh-cn"
    assert payload["title"]
    assert payload["extract"]


def test_empty_fallback_language_disables_fallback(tmp_path):
    plugin = make_plugin(tmp_path)

    assert plugin._fallback_language({"fallbackLanguage": ""}, "zh-cn") == ""


def test_live_payload_logs_primary_language_failure_when_fallback_succeeds(
    tmp_path,
    monkeypatch,
    caplog,
):
    plugin = make_plugin(tmp_path)

    def fake_fetch_feed(_now, language):
        if language == "zh":
            raise TimeoutError("private upstream detail")
        return sample_feed()

    monkeypatch.setattr(plugin, "_fetch_feed", fake_fetch_feed)
    caplog.set_level(30, logger=wiki_module.__name__)

    payload = plugin._fetch_live_payload(
        datetime(2026, 8, 28, 1, 19),
        "zh-cn",
        "en",
        {},
    )

    assert payload["language"] == "en"
    assert caplog.messages == [
        "DailyWikiPage primary language zh-cn failed; using fallback language en (TimeoutError)"
    ]
    assert "private upstream detail" not in caplog.text


def test_live_payload_combined_failures_only_include_safe_error_types(
    tmp_path,
    monkeypatch,
):
    plugin = make_plugin(tmp_path)

    def fake_fetch_feed(_now, language):
        if language == "zh":
            raise TimeoutError("primary credential=do-not-log")
        raise ConnectionError("fallback token=do-not-log")

    monkeypatch.setattr(plugin, "_fetch_feed", fake_fetch_feed)

    with pytest.raises(RuntimeError) as exc_info:
        plugin._fetch_live_payload(
            datetime(2026, 8, 28, 1, 19),
            "zh-cn",
            "en",
            {},
        )

    message = str(exc_info.value)
    assert message == "zh-cn: TimeoutError; en: ConnectionError"
    assert "credential" not in message
    assert "token" not in message


def test_simplified_chinese_payload_uses_zh_cn_variant(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    traditional_title = "\u4fe0\u76dc\u7375\u8eca\u624bV\u7372\u734e\u8207\u63d0\u540d\u5217\u8868"
    simplified_title = "\u4fa0\u76d7\u730e\u8f66\u624bV\u83b7\u5956\u4e0e\u63d0\u540d\u5217\u8868"
    feed = {
        "tfa": {
            "pageid": 5997202,
            "titles": {"normalized": traditional_title},
            "description": "\u7dad\u57fa\u5a92\u9ad4\u5217\u8868\u689d\u76ee",
            "extract": "\u300a\u4fe0\u76dc\u7375\u8eca\u624bV\u300b\u662f\u4e00\u6b3e\u958b\u653e\u4e16\u754c\u52a8\u4f5c\u5192\u9669\u6e38\u620f\u3002",
            "content_urls": {"desktop": {"page": "https://zh.wikipedia.org/wiki/original"}},
        },
        "onthisday": [{"year": 2001, "text": "\u7dad\u57fa\u767e\u79d1\u4e0a\u7ebf\u3002"}],
        "mostread": {"articles": []},
    }

    def fake_get_json(url, params=None):
        assert params["variant"] == "zh-cn"
        if params["action"] == "query":
            return {
                "query": {
                    "pages": [{
                        "pageid": 5997202,
                        "title": traditional_title,
                        "extract": "\u300a\u4fa0\u76d7\u730e\u8f66\u624bV\u300b\u662f\u4e00\u6b3e\u5f00\u653e\u4e16\u754c\u52a8\u4f5c\u5192\u9669\u6e38\u620f\u3002",
                        "fullurl": "https://zh.wikipedia.org/wiki/original",
                        "thumbnail": {"source": "https://example.com/zh-cn.jpg"},
                    }]
                }
            }
        if params["action"] == "parse":
            return {"parse": {"displaytitle": f"<span>{simplified_title}</span>"}}
        raise AssertionError(params)

    monkeypatch.setattr(plugin, "_get_json", fake_get_json)
    monkeypatch.setattr(plugin, "_convert_zh_cn_texts", lambda values: [plugin._to_simplified_cn(value) for value in values])

    payload = plugin._payload_from_feed(feed, "zh-cn", {})

    assert payload["language"] == "zh-cn"
    assert payload["title"] == simplified_title
    assert payload["description"] == "\u7ef4\u57fa\u5a92\u4f53\u5217\u8868\u6761\u76ee"
    assert payload["extract"].startswith("\u300a\u4fa0\u76d7\u730e\u8f66\u624bV\u300b")
    assert "\u4fe0" not in payload["title"]
    assert payload["image_url"] == "https://example.com/zh-cn.jpg"
    assert payload["page_url"].startswith("https://zh.wikipedia.org/zh-cn/")
    assert payload["most_read"] == []


def test_swiss_day_and_canonical_night_use_epaper_readable_contrast(tmp_path):
    plugin = make_plugin(tmp_path)
    day = plugin._palette({"theme": "dark", "_inkypi_theme": canonical_theme("day")})
    night = plugin._palette({"theme": "paper", "_inkypi_theme": canonical_theme("night")})

    assert day["background"] == day["panel"] == (255, 255, 255)
    assert day["ink"] == day["rule"] == (0, 0, 0)
    assert day["accent"] == (0, 82, 255)
    assert night["background"] == night["panel"] == (0, 0, 0)
    assert night["ink"] == night["rule"] == (255, 255, 255)
    assert night["accent"] == (92, 158, 255)
    assert luma(day["background"]) - luma(day["muted"]) >= 140
    assert luma(night["muted"]) - luma(night["background"]) >= 140


def test_daily_wiki_presentation_is_explicit_no_change(monkeypatch, tmp_path):
    plugin = make_plugin(tmp_path)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("NO_CHANGE presentation must not render, fetch, or write")

    monkeypatch.setattr(plugin, "generate_image", forbidden)
    monkeypatch.setattr(plugin, "_daily_payload", forbidden)
    monkeypatch.setattr(plugin, "_write_cache", forbidden)
    monkeypatch.setattr(plugin, "_write_context", forbidden)

    assert "presentation_mode" in DailyWikiPage.__dict__
    assert plugin.presentation_mode({}) is PresentationMode.NO_CHANGE


def test_daily_wiki_provenance_covers_live_fresh_stale_and_local(monkeypatch, tmp_path):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 7, 12, 10, 0)
    settings = {"language": "en"}
    monkeypatch.setattr(
        plugin,
        "_fetch_live_payload",
        lambda current, language, _fallback, local_settings: media_payload(
            plugin,
            current,
            language,
            local_settings,
        ),
    )
    live = plugin._daily_payload(settings, now)
    fresh = plugin._daily_payload(settings, now)

    monkeypatch.setattr(
        plugin,
        "_fetch_live_payload",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("offline")),
    )
    stale = plugin._daily_payload({**settings, "forceRefresh": True}, now)
    cache = plugin._read_cache()
    cache["cache_key"] = "wrong-key"
    plugin._write_cache(cache)
    assert plugin._daily_payload(settings, now)["source_state"] == "local"

    plugin._cache_path().unlink()
    local = plugin._daily_payload({**settings, "forceRefresh": True}, now)

    assert live["_source_provenance"] == "live"
    assert fresh["_source_provenance"] == "fresh_cache"
    assert stale["_source_provenance"] == "stale_cache"
    assert local["_source_provenance"] == "local_fallback"


def test_daily_wiki_theme_provenance_is_read_only_and_context_has_health_label(
    monkeypatch,
    tmp_path,
):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 7, 12, 10, 0)
    settings = {
        "language": "en",
        "_theme_render_only": True,
        "_inkypi_theme": canonical_theme("day"),
    }
    payload = plugin._local_fallback_payload("en", "2026-07-12")
    key = plugin._cache_key("2026-07-12", settings, "en", "")
    plugin._write_cache(
        {
            "schema": wiki_module.CACHE_SCHEMA_VERSION,
            "cache_key": key,
            "generated_at": now.isoformat(),
            "payload": payload,
        }
    )
    before = plugin._cache_path().read_bytes()
    captured = []
    monkeypatch.setattr(
        wiki_module,
        "write_context",
        lambda *args, **kwargs: captured.append((args, kwargs)),
    )
    plugin._write_context({**payload, "_source_provenance": "fresh_cache"}, now)
    assert captured[0][0][1]["source_provenance"] == "fresh_cache"

    def forbidden(*_args, **_kwargs):
        raise AssertionError("theme-only work must not fetch or write")

    monkeypatch.setattr(plugin, "_fetch_live_payload", forbidden)
    monkeypatch.setattr(plugin, "_write_context", forbidden)
    monkeypatch.setattr(plugin, "_write_cache", forbidden)
    monkeypatch.setattr(
        plugin,
        "_render_page",
        lambda *_args: Image.new("RGB", (2, 1), "white"),
    )
    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)

    image = plugin.generate_image(settings, FakeDeviceConfig())

    assert read_source_provenance(image).value == "fresh_cache"
    assert plugin._cache_path().read_bytes() == before


def test_daily_wiki_cold_theme_render_does_not_create_cache_tree(
    monkeypatch,
    tmp_path,
):
    cache_root = tmp_path / "runtime-cache"
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(cache_root))
    plugin = DailyWikiPage({"id": "daily_wiki_page"})

    def forbidden(*_args, **_kwargs):
        raise AssertionError("cold theme-only render must not fetch or write")

    monkeypatch.setattr(plugin, "_fetch_live_payload", forbidden)
    monkeypatch.setattr(plugin, "_write_cache", forbidden)
    monkeypatch.setattr(plugin, "_write_context", forbidden)

    with pytest.raises(RuntimeError, match="matching cached source data"):
        plugin.generate_image(
            {
                "language": "en",
                "_theme_render_only": True,
                "_inkypi_theme": canonical_theme("day"),
            },
            FakeDeviceConfig(),
        )

    assert not cache_root.exists()

    writer = DailyWikiPage({"id": "daily_wiki_page"})
    writer._write_cache({"schema": wiki_module.CACHE_SCHEMA_VERSION})
    assert (
        cache_root / "plugins" / "daily_wiki_page" / "cache" / "daily.json"
    ).is_file()


CACHED_DISPLAY_SETTINGS = {
    "language": "zh-cn",
    "fallbackLanguage": "en",
    "showImage": "true",
    "showOnThisDay": "true",
    "forceRefresh": "true",
}


def cached_display_snapshot(root):
    return {
        "files": {
            str(path.relative_to(root)): (
                hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns,
            )
            for path in root.rglob("*") if path.is_file()
        },
        "directories": sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_dir()),
    }


def seed_cached_daily_display(plugin, source_time):
    root = plugin._cache_dir()
    settings = dict(CACHED_DISPLAY_SETTINGS)
    payload = media_payload(plugin, source_time, "en", settings)
    payload["language"] = settings["language"]
    payload["source_state"] = "live"
    key = plugin._cache_key(payload["date"], settings, "zh-cn", "en")
    payload["cache_key"] = key
    source = {
        "schema": wiki_module.CACHE_SCHEMA_VERSION,
        "cache_key": key,
        "generated_at": source_time.isoformat(),
        "payload": payload,
    }
    plugin._write_cache(source)
    media = root / "media"
    media.mkdir(exist_ok=True)
    for url, color in ((DAILY_MEDIA_URL, (30, 90, 160)), (HISTORY_MEDIA_URL, (180, 120, 45))):
        path = media_cache_path(root, url)
        path.write_bytes(png_bytes(color))
        # Cache age must not trigger acquisition or extend age on a DISPLAY.
        old_time = time.time() - 40 * 24 * 60 * 60
        os.utime(path, (old_time, old_time))
    return source


def forbid_cached_daily_writes(plugin, monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("cached DISPLAY must not fetch, generate DATA, write context/source, or prune media")

    for name in ("_daily_payload", "_fetch_live_payload", "_write_cache", "_write_context", "_write_cached_media"):
        monkeypatch.setattr(plugin, name, forbidden)
    monkeypatch.setattr(wiki_module, "get_http_session", forbidden)
    monkeypatch.setattr(wiki_module, "prune_resource_images", forbidden)
    return forbidden


@pytest.mark.parametrize("mode", ["day", "night"])
@pytest.mark.parametrize("age_days,expected", [(0, SourceProvenance.FRESH_CACHE), (1, SourceProvenance.STALE_CACHE)])
def test_cached_display_redraw_is_local_preserves_source_and_uses_current_swiss_style(
    tmp_path, monkeypatch, mode, age_days, expected,
):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)
    source = seed_cached_daily_display(plugin, now - timedelta(days=age_days))
    before = cached_display_snapshot(tmp_path)
    forbid_cached_daily_writes(plugin, monkeypatch)
    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)

    image = plugin.render_cached_display(
        CACHED_DISPLAY_SETTINGS, FakeDeviceConfig(), resolved_theme_context=canonical_theme(mode),
    )

    assert image.size == (800, 480)
    assert image.info["inkypi_theme_mode"] == mode
    assert read_source_provenance(image) is expected
    assert image.info["daily_wiki_cached_display"] is True
    assert image.info["daily_wiki_source_date"] == source["payload"]["date"]
    assert image.info["daily_wiki_source_generated_at"] == source["generated_at"]
    if age_days:
        assert image.info["inkypi_skip_cache"] is True
    audit = image.info["daily_wiki_layout"]
    assert audit["complete"] is True
    assert audit["date"] == source["payload"]["date"]
    assert audit["header"]["title"]["asset_used"] is True
    assert len(audit["events"]) == len(source["payload"]["on_this_day"])
    assert audit["media_available"] == {"daily_image": True, "history_image": True}
    assert "LIVE" not in audit["source"]["source_text"].upper()
    assert cached_display_snapshot(tmp_path) == before


@pytest.mark.parametrize("invalid", ["schema", "cache_key", "payload_date", "future_date", "future_generated", "language"])
def test_cached_display_rejects_incompatible_or_future_source_without_mutations(tmp_path, monkeypatch, invalid):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)
    source = seed_cached_daily_display(plugin, now)
    settings = dict(CACHED_DISPLAY_SETTINGS)
    if invalid == "schema":
        source["schema"] = "daily-wiki-page-v6"
    elif invalid == "cache_key":
        source["cache_key"] = "wrong-settings-key"
    elif invalid == "payload_date":
        source["payload"]["date"] = "invalid-date"
    elif invalid == "future_date":
        source["payload"]["date"] = "2026-10-07"
        source["cache_key"] = plugin._cache_key("2026-10-07", settings, "zh-cn", "en")
        source["payload"]["cache_key"] = source["cache_key"]
    elif invalid == "future_generated":
        source["generated_at"] = (now + timedelta(minutes=6)).isoformat()
    elif invalid == "language":
        settings["language"] = "en"
    plugin._write_cache(source)
    before = cached_display_snapshot(tmp_path)
    forbid_cached_daily_writes(plugin, monkeypatch)
    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)

    with pytest.raises(RuntimeError):
        plugin.render_cached_display(settings, FakeDeviceConfig(), resolved_theme_context=canonical_theme("day"))

    assert cached_display_snapshot(tmp_path) == before


def test_cold_cached_display_does_not_create_a_cache_tree(tmp_path, monkeypatch):
    root = tmp_path / "cold-cache"
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(root))
    plugin = DailyWikiPage({"id": "daily_wiki_page"})
    forbid_cached_daily_writes(plugin, monkeypatch)

    with pytest.raises(RuntimeError):
        plugin.render_cached_display(
            CACHED_DISPLAY_SETTINGS, FakeDeviceConfig(), resolved_theme_context=canonical_theme("day"),
        )

    assert not root.exists()


@pytest.mark.parametrize("missing", ["daily_image", "history_image", "corrupt_history_image"])
def test_cached_display_missing_media_is_readonly_and_never_claims_complete_fresh_source(tmp_path, monkeypatch, missing):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)
    seed_cached_daily_display(plugin, now)
    url = DAILY_MEDIA_URL if missing == "daily_image" else HISTORY_MEDIA_URL
    path = media_cache_path(tmp_path, url)
    if missing == "corrupt_history_image":
        path.write_bytes(b"not a valid PNG")
    else:
        path.unlink()
    before = cached_display_snapshot(tmp_path)
    forbid_cached_daily_writes(plugin, monkeypatch)
    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)

    image = plugin.render_cached_display(
        CACHED_DISPLAY_SETTINGS, FakeDeviceConfig(), resolved_theme_context=canonical_theme("day"),
    )

    assert image.info["daily_wiki_layout"]["complete"] is False
    assert image.info["daily_wiki_layout"]["text_complete"] is True
    assert read_source_provenance(image) is SourceProvenance.STALE_CACHE
    assert image.info["inkypi_skip_cache"] is True
    assert cached_display_snapshot(tmp_path) == before


@pytest.mark.parametrize("month,day", [(3, 8), (11, 1)])
def test_midnight_and_dst_keep_one_article_even_with_a_corrupt_picture(tmp_path, monkeypatch, month, day):
    plugin = make_plugin(tmp_path)
    zone = wiki_module.ZoneInfo("America/Los_Angeles")
    now = datetime(2026, month, day, 0, 1, tzinfo=zone)
    previous = seed_cached_daily_display(plugin, now - timedelta(minutes=2))
    media_cache_path(tmp_path, DAILY_MEDIA_URL).write_bytes(b"broken")
    settings = dict(CACHED_DISPLAY_SETTINGS, forceRefresh=False)
    reads = []
    original = plugin._read_cache

    def read(*args, **kw):
        reads.append(1)
        return original(*args, **kw)

    def offline(*_a, **_kw):
        raise OSError("offline")

    monkeypatch.setattr(plugin, "_read_cache", read)
    monkeypatch.setattr(plugin, "_fetch_live_payload", offline)
    cached = plugin._daily_payload(settings, now)
    assert len(reads) == 1
    assert cached["_source_provenance"] == SourceProvenance.STALE_CACHE.value
    for field in ("title", "extract", "image_url", "date"):
        assert cached[field] == previous["payload"][field]
    unrelated = plugin._daily_payload(dict(settings, showOnThisDay=False), now)
    assert unrelated["source_state"] == "local"
    assert unrelated.get("image_url") != DAILY_MEDIA_URL
    with monkeypatch.context() as patch:
        before = cached_display_snapshot(tmp_path)
        forbid_cached_daily_writes(plugin, patch)
        for moment in (now, now.replace(hour=3, minute=10)):
            patch.setattr(plugin, "_now_for_device", lambda _device: moment)
            with plugin.render_cached_display(settings, FakeDeviceConfig(), resolved_theme_context=canonical_theme("day")) as image:
                assert image.info["daily_wiki_source_date"] == previous["payload"]["date"]
                layout = image.info["daily_wiki_layout"]
                assert layout["text_complete"] and not layout["media_available"]["daily_image"]
                assert layout["media_available"]["history_image"]
                assert read_source_provenance(image) is SourceProvenance.STALE_CACHE
        assert cached_display_snapshot(tmp_path) == before

    def recovered(*_args):
        return dict(previous["payload"], title="New entry", extract="New article", image_url="https://example.test/new.png")

    monkeypatch.setattr(plugin, "_fetch_live_payload", recovered)
    new = plugin._daily_payload(settings, now.replace(hour=4))
    assert (new["date"], new["title"], new["image_url"]) == (now.date().isoformat(), "New entry", "https://example.test/new.png")
    assert plugin._daily_payload(settings, now.replace(hour=5))["title"] == "New entry"


def test_replaced_article_media_and_failed_snapshot_write_are_isolated(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)
    settings = dict(CACHED_DISPLAY_SETTINGS, forceRefresh=False)
    monkeypatch.setattr(plugin, "_fetch_live_payload", lambda *_: media_payload(plugin, now, "en", settings))
    first = plugin._daily_payload(settings, now)
    assert first["source_state"] == "live"
    path = plugin._cache_path()
    entry = json.loads(path.read_text("utf-8"))
    entry["payload"]["image_url"] = "https://example.test/different-article.png"
    path.write_text(json.dumps(entry), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="matching"):
        plugin._cached_display_source(settings, now)

    def blocked(*_a, **_kw):
        raise PermissionError("storage busy")

    monkeypatch.setattr(wiki_module, "atomic_write_json", blocked)
    recovered = plugin._daily_payload(settings, now)
    assert recovered["image_url"] == DAILY_MEDIA_URL and recovered["source_state"] == "live"
    assert path.read_bytes() == before


@pytest.mark.parametrize("missing_source", [False, True])
def test_native_daily_display_redraw_replaces_old_pixels_without_advancing_data(
    tmp_path, monkeypatch, caplog, missing_source,
):
    import refresh_task as runtime_module
    from plugins.plugin_manifest import PluginManifest
    from refresh_task import RefreshTask
    from runtime.refresh_contracts import CommandSource, JobStatus, RefreshIntent
    from runtime.refresh_policy import ResourceSample
    from runtime.runtime_state import RefreshLane
    from tests.test_refresh_task import (
        PresentationTransactionDisplayManager, RuntimeClock, RuntimeDeviceConfig,
        _queue_and_process, _runtime_playlist, _runtime_plugin_data, _write_runtime_theme_cache,
    )

    source_root = tmp_path / "source"
    source_root.mkdir()
    plugin = make_plugin(source_root)
    now = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)
    seed_cached_daily_display(plugin, now - timedelta(days=1))
    if missing_source:
        plugin._cache_path().unlink()
    before_source = cached_display_snapshot(source_root)
    forbid_cached_daily_writes(plugin, monkeypatch)
    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)

    data = _runtime_plugin_data("daily_wiki_page", "DailyWiki", latest_refresh_time=None)
    data["plugin_settings"].update({**CACHED_DISPLAY_SETTINGS, "themeMode": "day"})
    playlist = _runtime_playlist(data)
    device = RuntimeDeviceConfig(tmp_path / "display", [playlist])
    device.config.update({"theme_mode": "day", "active_theme": "day"})
    device.get_resolution = lambda: (800, 480)
    manifest = PluginManifest.from_path(Path(wiki_module.__file__).with_name("plugin-info.json"))
    assert manifest.capabilities.supports_cached_display_redraw is True
    plugin.config = {"id": "daily_wiki_page", "_manifest": manifest}
    device.get_plugin = lambda _plugin_id: plugin.config
    clock = RuntimeClock(wall=now.timestamp())
    display = PresentationTransactionDisplayManager()
    task = RefreshTask(device, display, clock=clock.monotonic, wall_clock=clock.wall_time)
    monkeypatch.setattr(task, "_get_current_datetime", lambda: now)
    monkeypatch.setattr(task, "_resource_sample", lambda: ResourceSample(available_mb=512, swap_percent=0))
    monkeypatch.setattr(runtime_module, "get_plugin_instance", lambda _config: plugin)
    instance = playlist.plugins[0].snapshot()
    old_image = _write_runtime_theme_cache(task, instance, "day", Image.new("RGB", (800, 480), (232, 226, 214)))
    old_bytes = old_image.read_bytes()
    task.runtime_state.record_attempt(instance.instance_uuid, (now - timedelta(minutes=2)).isoformat(), lane=RefreshLane.DATA)
    task.runtime_state.record_failure(
        instance.instance_uuid, (now - timedelta(minutes=1)).isoformat(),
        "pre-existing DATA source failure", lane=RefreshLane.DATA,
    )
    before = task.runtime_state.snapshot().instances[instance.instance_uuid]
    command = task._playlist_command(
        playlist.name, instance, source=CommandSource.SCHEDULER,
        intent=RefreshIntent.DISPLAY_CACHE, force=False, display_cached_only=True,
        cache_theme_mode="day", current_dt=now,
    )
    with caplog.at_level("INFO", logger="refresh_task"):
        result = _queue_and_process(task, command)

    if missing_source:
        assert result.job.status is JobStatus.FAILED
        assert display.calls == []
    else:
        assert result.job.status is JobStatus.SUCCEEDED
        displayed = display.calls[-1]["image"]
        assert displayed.getpixel((0, 0)) == (255, 255, 255)
        assert displayed.info["daily_wiki_layout"]["header"]["title"]["asset_used"] is True
        assert "Local cached display redrawn." in caplog.text
    after = task.runtime_state.snapshot().instances[instance.instance_uuid]
    assert after.data == before.data
    assert after.last_good_cache == before.last_good_cache
    assert after.presentation_request == before.presentation_request
    assert old_image.read_bytes() == old_bytes
    assert cached_display_snapshot(source_root) == before_source


def test_cached_display_keeps_original_source_date_after_device_timezone_changes(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    source_time = datetime.fromisoformat("2026-10-05T23:30:00-07:00")
    now = datetime.fromisoformat("2026-10-06T08:00:00+00:00")
    source = seed_cached_daily_display(plugin, source_time)
    before = cached_display_snapshot(tmp_path)
    forbid_cached_daily_writes(plugin, monkeypatch)
    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)

    image = plugin.render_cached_display(
        CACHED_DISPLAY_SETTINGS,
        FakeDeviceConfig(timezone="UTC"),
        resolved_theme_context=canonical_theme("day"),
    )

    assert read_source_provenance(image) is SourceProvenance.STALE_CACHE
    assert image.info["inkypi_skip_cache"] is True
    assert image.info["daily_wiki_source_date"] == "2026-10-05"
    assert image.info["daily_wiki_source_generated_at"] == source["generated_at"] == "2026-10-05T23:30:00-07:00"
    assert image.info["daily_wiki_layout"]["date"] == "2026-10-05"
    assert image.info["daily_wiki_layout"]["complete"] is True
    assert cached_display_snapshot(tmp_path) == before


def test_live_fetch_failures_name_the_failed_check_and_cause_without_message_text():
    try:
        try:
            raise ValueError("token=do-not-log")
        except ValueError as cause:
            raise wiki_module.WikiSourceError("not_json", "response from https://x.test/?key=do-not-log") from cause
    except RuntimeError as error:
        summary = DailyWikiPage._failure_summary(error)

    assert summary == "WikiSourceError[not_json] from ValueError"
    assert DailyWikiPage._failure_summary(TimeoutError("credential=do-not-log")) == "TimeoutError"


def test_feed_failures_carry_safe_details(tmp_path):
    plugin = make_plugin(tmp_path)

    with pytest.raises(wiki_module.WikiSourceError) as error:
        plugin._payload_from_feed({"onthisday": [], "image": {}}, "zh-cn", {})
    response = type("Response", (), {"status_code": 200, "headers": {"Content-Type": "text/html; charset=UTF-8"}})()

    assert error.value.code == "no_article_keys_image-onthisday"
    assert DailyWikiPage._response_kind(response) == "200_text-html"


def test_a_recent_chinese_page_is_kept_instead_of_switching_to_english(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 10, 21, 19, 25)
    settings = {"language": "zh-cn", "fallbackLanguage": "en"}
    earlier = now - timedelta(hours=22)
    day = earlier.date().isoformat()
    plugin._write_cache({"schema": wiki_module.CACHE_SCHEMA_VERSION,
                         "cache_key": plugin._cache_key(day, settings, "zh-cn", "en"),
                         "generated_at": earlier.isoformat(),
                         "payload": {"language": "zh-cn", "date": day, "title": "中文页面", "extract": "中文内容"}})
    requested = []

    def fake_fetch(_now, language, fallback_language, _settings):
        requested.append((language, fallback_language))
        raise RuntimeError("zh-cn: WikiSourceError[not_json_200_text-html]")

    monkeypatch.setattr(plugin, "_fetch_live_payload", fake_fetch)

    payload = plugin._daily_payload(settings, now)

    assert requested == [("zh-cn", "")]
    assert (payload["title"], payload["source_state"]) == ("中文页面", "cache")

DATE_PAGE_HTML = """
<div class="mw-heading"><h2 id="大事記">大事记</h2></div>
<ul><li><a href="/wiki/1917年">1917年</a>：英国外交大臣发表《贝尔福宣言》。</li></ul>
<div class="mw-heading"><h2 id="出生">出生</h2></div>
<ul><li>1082年：宋徽宗赵佶，北宋皇帝（1135年逝世）</li>
<li>1815年：乔治·布尔，英国数学家、哲学家（1864年逝世）</li>
<li>1932年：梅尔文·施瓦茨，美国物理学家，1988年诺贝尔物理学奖得主（2006年逝世）</li>
<li>1993年：力丸，中国男子偶像团体INTO1成员</li>
<li>1998年：高本彩花，日本女子偶像团体日向坂46成员</li>
<li>生年不详：宫世真理子，日本女性声优</li></ul>
<div class="mw-heading"><h2 id="逝世">逝世</h2></div>
<ul><li>1950年：萧伯纳，英国现实主义戏剧家（1856年出生）</li>
<li>1963年：吴廷瑈，越南共和国首任总统吴廷琰的胞弟和主要政治顾问（1910年出生）</li>
<li>1966年：彼得·德拜，荷兰物理学家，1936年诺贝尔化学奖得主（1884年出生）</li></ul>
<div class="mw-heading"><h2 id="節假日和習俗">节假日和习俗</h2></div>
<ul><li><a href="/wiki/x">终止针对记者犯罪不受惩罚现象国际日</a><sup class="reference">[2]</sup></li>
<li>西方基督教：诸灵节</li>
<li><span class="flagicon"><img alt=""/>&#160;</span>墨西哥、 巴西：亡灵节</li></ul>
<div class="mw-heading"><h2 id="參考資料">参考资料</h2></div>
<ul><li>不该读到的参考资料</li></ul>
"""


def test_zh_date_page_gives_the_days_best_known_births_deaths_and_holidays(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    monkeypatch.setattr(plugin, "_get_json", lambda *_args, **_kwargs: {"parse": {"text": DATE_PAGE_HTML}})

    page = plugin._fetch_zh_date_page(datetime(2026, 11, 2, 10, 0))

    assert page["events"] == [{"year": "1917", "text": "英国外交大臣发表《贝尔福宣言》。"}]
    almanac = page["almanac"]
    # Best known first: a Nobel laureate, an emperor, a mathematician; idol-group members last.
    assert [person["name"] for person in almanac["births"]] == ["梅尔文·施瓦茨", "宋徽宗赵佶", "乔治·布尔", "力丸"]
    assert almanac["births"][1] == {"year": "1082", "name": "宋徽宗赵佶", "role": "北宋皇帝", "other_year": "1135"}
    # A president's brother is not a president.
    assert [person["name"] for person in almanac["deaths"]] == ["彼得·德拜", "萧伯纳", "吴廷瑈"]
    # Holidays (the traditional section id on a zh-cn page), short names first, citation marks gone;
    # each placed where the page says (a religion is no place) or, unplaced, as the UN's day it is.
    assert almanac["holidays"] == [
        {"name": "诸灵节", "where": "西方基督教"},
        {"name": "亡灵节", "where": "墨西哥、巴西",
         "places": [{"name": "墨西哥", "flag": "mx"}, {"name": "巴西", "flag": "br"}]},
        {"name": "终止针对记者犯罪不受惩罚现象国际日", "where": "", "places": [{"name": "联合国", "flag": "un"}]},
    ]
    # The 大事记 reader still answers with the events alone.
    monkeypatch.setattr(plugin, "_fetch_zh_date_page", lambda _now: {"events": ["e"], "almanac": {}})
    assert plugin._fetch_zh_date_page_events(datetime(2026, 11, 2, 10, 0)) == ["e"]


def test_payload_carries_the_almanac_only_with_on_this_day(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    almanac = {"births": [{"year": "1815", "name": "乔治·布尔", "role": "英国数学家"}], "deaths": [], "holidays": []}
    monkeypatch.setattr(plugin, "_fetch_zh_date_page", lambda _now: {"events": [], "almanac": almanac})
    monkeypatch.setattr(plugin, "_apply_simplified_chinese_variant", lambda payload, _article: payload)
    now = datetime(2026, 11, 2, 10, 0)

    assert plugin._payload_from_feed(sample_feed(), "zh-cn", {}, now=now)["almanac"] == almanac
    assert plugin._payload_from_feed(sample_feed(), "zh-cn", {"showOnThisDay": "false"}, now=now)["almanac"] == {}


def flag_icon(file_name):
    """A {{flagicon}} as the zh-cn date page renders it (Commons thumbnails with tracking)."""
    base = f"//thumb.wikimedia.org/wikipedia/commons/thumb/a/a5/{file_name}"
    return (f'<span class="flagicon"><span class="mw-image-border notpageimage" typeof="mw:File"><span>'
            f'<img alt="" src="{base}/40px-{file_name}.png?utm_source=zh.wikipedia.org&amp;utm_content=thumbnail" '
            f'srcset="{base}/60px-{file_name}.png?utm_source=zh.wikipedia.org 2x" data-file-width="1200" '
            f'data-file-height="600" /></span></span>&#160;</span>')


# The 11-05 page's holidays (世界海啸日 names no place and links 海嘯), with a place the table does
# not know (its Commons flag), and a place heading a nested list (its holidays inherit it).
PLACES_DATE_PAGE_HTML = f"""
<div class="mw-heading"><h2 id="節假日和習俗">节假日和习俗</h2></div>
<ul><li><a href="/wiki/%E6%B5%B7%E5%98%AF" class="mw-redirect" title="海啸">世界海啸日</a></li>
<li>{flag_icon("Flag_of_the_United_Kingdom_%281-2%29.svg")}<a href="/wiki/%E8%8B%B1%E5%9B%BD" title="英国">英国</a>：<a href="/wiki/%E7%AF%9D%E7%81%AB%E4%B9%8B%E5%A4%9C" title="篝火之夜">篝火之夜</a></li>
<li>{flag_icon("Flag_of_the_United_States.svg")}<a href="/wiki/US" title="美国">美国</a>：<span class="ilh-all"><span class="ilh-page"><a href="/w/index.php?title=X&amp;action=edit&amp;redlink=1" class="new" title="银行转账日（页面不存在）">银行转账日</a></span><span class="noprint ilh-comment"><span class="ilh-paren">（</span><span class="ilh-lang">英语</span><span class="ilh-colon">：</span><span class="ilh-link"><a href="https://en.wikipedia.org/wiki/Bank_Transfer_Day" class="extiw" title="en:Bank Transfer Day"><span lang="en" dir="auto">Bank Transfer Day</span></a></span><span class="ilh-paren">）</span></span></span></li>
<li>{flag_icon("Flag_of_Catalonia.svg")}<a href="/wiki/Catalonia" title="加泰罗尼亚">加泰罗尼亚</a>：民族日</li>
<li>{flag_icon("Flag_of_the_Republic_of_China.svg")}<a href="/wiki/ROC" title="中华民国">中华民国</a>：
<ul><li>双胞胎日</li>
<li><a href="/wiki/Industry" title="工业节">工业节</a>，纪念工业建设的节日。</li></ul></li></ul>
<div class="mw-heading"><h2 id="參考資料">参考资料</h2></div>
"""


def test_zh_date_page_places_each_holiday_where_the_page_or_the_un_says(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    calls = []

    def fake_get_json(url, params=None):
        calls.append(params)
        return {"parse": {"text": PLACES_DATE_PAGE_HTML}}

    monkeypatch.setattr(plugin, "_get_json", fake_get_json)

    holidays = plugin._fetch_zh_date_page(datetime(2026, 11, 5, 10, 0))["almanac"]["holidays"]

    catalonia = "https://thumb.wikimedia.org/wikipedia/commons/thumb/a/a5/Flag_of_Catalonia.svg/60px-Flag_of_Catalonia.svg.png"
    assert holidays == [
        # No place on the page, but the UN's 世界海啸意识日 that day: the UN's.
        {"name": "世界海啸日", "where": "", "places": [{"name": "联合国", "flag": "un"}]},
        {"name": "篝火之夜", "where": "英国", "places": [{"name": "英国", "flag": "gb"}]},
        # The other-language note after a missing article is not part of the name.
        {"name": "银行转账日", "where": "美国", "places": [{"name": "美国", "flag": "us"}]},
        # A place without a flagcdn code keeps the Commons flag the page shows (largest, untracked).
        {"name": "民族日", "where": "加泰罗尼亚", "places": [{"name": "加泰罗尼亚", "flag_url": catalonia}]},
        # A place heading a nested list leads each holiday under it; a note after the name is dropped.
        {"name": "双胞胎日", "where": "中华民国", "places": [{"name": "中华民国", "flag": "tw"}]},
        {"name": "工业节", "where": "中华民国", "places": [{"name": "中华民国", "flag": "tw"}]},
    ]
    # Everything was placed from the page itself: no Wikidata request.
    assert len(calls) == 1


WIKIDATA_DATE_PAGE_HTML = """
<div class="mw-heading"><h2 id="节假日和习俗">节假日和习俗</h2></div>
<ul><li><a href="/wiki/%E7%AF%9D%E7%81%AB%E4%B9%8B%E5%A4%9C" title="篝火之夜">篝火之夜</a></li>
<li><a href="/wiki/Kindness" title="世界善意日">世界善意日</a></li>
<li><a href="/wiki/Christmas" title="圣诞节">圣诞节</a></li>
<li>无链接日</li></ul>
<div class="mw-heading"><h2 id="参考资料">参考资料</h2></div>
"""


def wikidata_binding(item, iso=None, label=None, observance=False):
    binding = {"item": {"type": "uri", "value": f"http://www.wikidata.org/entity/{item}"}}
    if iso:
        binding.update(iso={"type": "literal", "value": iso}, placeLabel={"type": "literal", "value": label})
    if observance:
        binding["class"] = {"type": "uri", "value": f"http://www.wikidata.org/entity/{wiki_module.UN_OBSERVANCE}"}
    return binding


def test_unplaced_holidays_are_placed_from_wikidata_once_with_the_page(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    calls = []

    def fake_get_json(url, params=None):
        calls.append((url, params))
        if params.get("action") == "parse":
            return {"parse": {"text": WIKIDATA_DATE_PAGE_HTML}}
        if params.get("prop") == "pageprops":
            assert params["titles"].split("|") == ["Christmas", "Kindness", "篝火之夜"]
            return {"query": {
                "redirects": [{"from": "篝火之夜", "to": "盖伊·福克斯之夜"}],
                "pages": [{"title": "盖伊·福克斯之夜", "pageprops": {"wikibase_item": "Q1"}},
                          {"title": "Kindness", "pageprops": {"wikibase_item": "Q2"}},
                          {"title": "Christmas", "pageprops": {"wikibase_item": "Q3"}}],
            }}
        assert url == wiki_module.WIKIDATA_SPARQL_URL
        assert "wd:Q1 wd:Q2 wd:Q3" in params["query"] and wiki_module.UN_OBSERVANCE in params["query"]
        return {"results": {"bindings": [
            wikidata_binding("Q1", "GB", "大不列顛及北愛爾蘭聯合王國"),
            wikidata_binding("Q2", observance=True),
            # Celebrated in more than one country: no single place.
            wikidata_binding("Q3", "US", "美国"), wikidata_binding("Q3", "GB", "英国"),
        ]}}

    monkeypatch.setattr(plugin, "_get_json", fake_get_json)

    # 11-03 has no UN day, so 世界善意日 is placed only by Wikidata (a UN observance there).
    holidays = plugin._fetch_zh_date_page(datetime(2026, 11, 3, 10, 0))["almanac"]["holidays"]

    assert holidays == [
        {"name": "篝火之夜", "where": "", "places": [{"name": "英国", "flag": "gb"}]},
        {"name": "世界善意日", "where": "", "places": [{"name": "联合国", "flag": "un"}]},
        {"name": "圣诞节", "where": ""},
        {"name": "无链接日", "where": ""},
    ]
    # The page, its articles' Wikidata items, one query: then the payload cache keeps the answer.
    assert len(calls) == 3


def test_a_wikidata_failure_leaves_holidays_as_their_plain_names(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)

    def fake_get_json(url, params=None):
        if params.get("action") == "parse":
            return {"parse": {"text": WIKIDATA_DATE_PAGE_HTML}}
        raise RuntimeError("Wikidata is down")

    monkeypatch.setattr(plugin, "_get_json", fake_get_json)

    holidays = plugin._fetch_zh_date_page(datetime(2026, 11, 3, 10, 0))["almanac"]["holidays"]

    assert [holiday["name"] for holiday in holidays] == ["篝火之夜", "世界善意日", "圣诞节", "无链接日"]
    assert not any("places" in holiday for holiday in holidays)


def test_holiday_places_name_the_un_and_the_stated_places():
    from plugins.daily_wiki_page import holiday_places

    # The UN's own list, on its own date: 世界海啸日 is its 世界海啸意识日.
    assert holiday_places.is_un_day("世界海啸日", 11, 5)
    assert holiday_places.is_un_day("国际青年日", 8, 12)
    assert not holiday_places.is_un_day("世界海啸日", 11, 6)
    assert not holiday_places.is_un_day("世界素食日", 11, 1)
    # Stated places, their notes dropped; every part must be a place.
    assert holiday_places.stated_places("美国（部分州）") == [{"name": "美国", "flag": "us"}]
    assert holiday_places.stated_places("德国 · 荷兰") == [{"name": "德国", "flag": "de"}, {"name": "荷兰", "flag": "nl"}]
    assert holiday_places.stated_places("联合国教科文组织") == [{"name": "联合国", "flag": "un"}]
    assert holiday_places.stated_places("美国阿拉斯加州") == [{"name": "美国阿拉斯加州", "flag": "us"}]
    assert holiday_places.stated_places("西方基督教") == []
    assert holiday_places.stated_places("马里亚纳群岛") == []
    assert holiday_places.stated_places("美国、西方基督教") == []
    # Only a Wikimedia flag picture stands in for a place the table does not know.
    assert holiday_places.stated_places("加泰罗尼亚", ["https://example.test/flag.png"]) == []
    assert holiday_places.place_name("gb") == "英国"


def test_holiday_flags_come_from_the_plugin_flagcdn_or_commons_through_the_media_cache(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    forbidden = RecordingImageSession(forbidden=True)
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden)

    # The UN's ships with the plugin (Wikimedia Commons, 3:2).
    un = plugin._holiday_flag("un", "", {})
    assert un.mode == "RGBA" and un.size == (120, 80)
    # Nothing but Wikimedia stands in for a flag; a theme-only render never fetches one.
    assert plugin._holiday_flag("", "https://example.test/flag.png", {}) is None
    assert plugin._holiday_flag("gb", "", {"_theme_render_only": True}) is None
    assert forbidden.calls == []

    gb_url = wiki_module.FLAG_URL.format(code="gb")
    session = RecordingImageSession({gb_url: png_bytes((1, 33, 105))})
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: session)
    flag = plugin._holiday_flag("gb", "", {})

    assert [url for url, _kwargs in session.calls] == [gb_url]
    assert flag.mode == "RGBA" and media_cache_path(tmp_path, gb_url).is_file()
    # Kept on disk: the next render (here a theme-only one) reads it without a request.
    monkeypatch.setattr(wiki_module, "get_http_session", lambda: forbidden)
    assert plugin._holiday_flag("gb", "", {"_theme_render_only": True}).size == flag.size
    assert forbidden.calls == []


# --- 你知道吗 beside the day's page ------------------------------------------------------------------

DYK_PAGE = ('<div id="column-dyk"><ul><li><b><a href="/wiki/x" title="诺肯袋">哪种袋子</a></b>为西巴布亚所特有？</li>'
            '</ul></div>')


def seed_did_you_know(root, when):
    from plugins.daily_wiki_page import did_you_know

    entry = {"schema": did_you_know.CACHE_SCHEMA, "fetched_at": when.timestamp(), "image_url": "",
             "facts": [{"question": "哪种袋子为西巴布亚所特有？", "answer": "诺肯袋", "pictured": False}]}
    (root / did_you_know.CACHE_FILE).write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")


def test_cached_display_draws_the_kept_did_you_know_and_stays_local(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 10, 6, 10, 0, tzinfo=timezone.utc)
    seed_cached_daily_display(plugin, now)
    # Past its six fresh hours: a redraw still shows it, and does not go and ask for a newer one.
    seed_did_you_know(tmp_path, now - timedelta(hours=30))
    before = cached_display_snapshot(tmp_path)
    forbid_cached_daily_writes(plugin, monkeypatch)
    monkeypatch.setattr(plugin, "_get_json", lambda *_args, **_kwargs: pytest.fail("cached DISPLAY must not fetch"))
    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)

    image = plugin.render_cached_display(
        CACHED_DISPLAY_SETTINGS, FakeDeviceConfig(), resolved_theme_context=canonical_theme("day"),
    )

    audit = image.info["daily_wiki_layout"]
    assert [fact["answer"] for fact in audit["did_you_know"]["facts"]] == ["诺肯袋"]
    assert audit["complete"] is True and read_source_provenance(image) is SourceProvenance.FRESH_CACHE
    assert cached_display_snapshot(tmp_path) == before


def test_generate_image_shows_did_you_know_and_its_failure_leaves_the_page_and_its_health_alone(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    now = datetime(2026, 6, 25, 10, 0)

    def fake_fetch(current, _language, _fallback_language, settings):
        payload = media_payload(plugin, current, "en", settings)
        payload["language"] = "zh-cn"
        return payload

    asked = []

    def offline(_url, params=None, **_kwargs):
        asked.append((params or {}).get("page"))
        raise RuntimeError("offline")

    monkeypatch.setattr(plugin, "_now_for_device", lambda _device: now)
    monkeypatch.setattr(plugin, "_fetch_live_payload", fake_fetch)
    monkeypatch.setattr(plugin, "_write_context", lambda *_args: None)
    monkeypatch.setattr(plugin, "_download_image", lambda *_args, **_kwargs: Image.new("RGB", (640, 320), (80, 120, 160)))
    monkeypatch.setattr(plugin, "_get_json", offline)
    settings = {"language": "zh-cn", "_inkypi_theme": canonical_theme("day")}

    failed = plugin.generate_image(settings, FakeDeviceConfig())

    # One request, a failure: the page is drawn without the block and stays live.
    assert asked == ["Template:Dyk"] and "did_you_know" not in failed.info["daily_wiki_layout"]
    assert read_source_provenance(failed) is SourceProvenance.LIVE
    assert failed.info["daily_wiki_layout"]["complete"] is True
    # The next refresh asks again (nothing was kept) and shows it; the day's own cache holds no facts.
    monkeypatch.setattr(plugin, "_get_json",
                        lambda _url, params=None, **_kwargs: asked.append(params.get("page")) or {"parse": {"text": DYK_PAGE}})
    shown = plugin.generate_image(settings, FakeDeviceConfig())
    assert [fact["answer"] for fact in shown.info["daily_wiki_layout"]["did_you_know"]["facts"]] == ["诺肯袋"]
    assert read_source_provenance(shown) is SourceProvenance.FRESH_CACHE and asked == ["Template:Dyk"] * 2
    assert "did_you_know" not in plugin._read_cache()["payload"]
    # A theme redraw reads the kept facts and never asks.
    monkeypatch.setattr(plugin, "_get_json", lambda *_args, **_kwargs: pytest.fail("a theme redraw must not fetch"))
    themed = plugin.generate_image({**settings, "_theme_render_only": True, "_inkypi_theme": canonical_theme("night")},
                                   FakeDeviceConfig())
    assert [fact["answer"] for fact in themed.info["daily_wiki_layout"]["did_you_know"]["facts"]] == ["诺肯袋"]


@pytest.mark.parametrize("stage", ["live payload", "feed", "zh date page", "zh short texts", "zh article page"])
def test_a_cancelled_refresh_is_not_taken_for_a_failed_fetch(tmp_path, monkeypatch, stage):
    from runtime.refresh_contracts import TaskCancelled

    plugin = make_plugin(tmp_path)

    def cancelled(*_args, **_kwargs):
        raise TaskCancelled("task was canceled")

    now = datetime(2026, 10, 5, 9, 0, tzinfo=timezone.utc)
    with pytest.raises(TaskCancelled):
        if stage == "live payload":
            monkeypatch.setattr(plugin, "_fetch_live_payload", cancelled)
            plugin._daily_payload({"language": "en"}, now)
        elif stage == "feed":
            monkeypatch.setattr(plugin, "_fetch_feed", cancelled)
            plugin._fetch_live_payload(now, "en", "", {})
        elif stage == "zh date page":
            monkeypatch.setattr(plugin, "_fetch_zh_date_page", cancelled)
            plugin._payload_from_feed(sample_feed(), "zh-cn", {}, now=now)
        elif stage == "zh short texts":
            monkeypatch.setattr(plugin, "_convert_payload_short_texts", cancelled)
            plugin._apply_simplified_chinese_variant({"on_this_day": [], "most_read": []}, {})
        else:
            monkeypatch.setattr(plugin, "_convert_payload_short_texts", lambda payload: payload)
            monkeypatch.setattr(plugin, "_fetch_zh_cn_page", cancelled)
            plugin._apply_simplified_chinese_variant({"on_this_day": [], "most_read": []}, {})


def test_date_page_reads_years_before_the_common_era_as_the_feed_writes_them(tmp_path, monkeypatch):
    plugin = make_plugin(tmp_path)
    html = """<h2 id="大事记">大事记</h2>
    <ul><li>前45年：罗马共和国独裁官尤利乌斯·凯撒规定开始使用儒略历，取代旧有的罗马历。</li></ul>
    <h2 id="出生">出生</h2>"""
    monkeypatch.setattr(plugin, "_get_json", lambda *_args, **_kwargs: {"parse": {"text": html}})

    assert plugin._fetch_zh_date_page_events(datetime(2027, 1, 1, 10, 0)) == [
        {"year": "-45", "text": "罗马共和国独裁官尤利乌斯·凯撒规定开始使用儒略历，取代旧有的罗马历。"}]


@pytest.mark.parametrize("item,where,name", [
    ("在大多数年份，这一天是冬至。", "", "冬至"),
    ("日本：天皇诞生日（平成，1989年至2018年）", "日本", "天皇诞生日"),
    ("瑞典：王后寿辰（希尔维亚王后，1976年－）", "瑞典", "王后寿辰"),
    ("云南起义纪念日[1]: 1", "", "云南起义纪念日"),
    ("印度：国家数学日（英语：National Mathematics Day (India)）", "印度", "国家数学日"),
    # What already read well is left as it was.
    ("越南：军人节", "越南", "军人节"),
    ("中华人民共和国：毛泽东诞辰日（毛诞）。中国非官方节日", "中华人民共和国", "毛泽东诞辰日（毛诞）"),
    ("世界上大多数国家的新年，这一天是公历新一年的开始。", "", "世界上大多数国家的新年"),
    ("日本[2]：12月节", "日本", "12月节"),
])
def test_holiday_names_come_whole_out_of_notes_citations_and_sentences(item, where, name):
    from plugins.daily_wiki_page import almanac

    assert almanac.parse_holiday(almanac.item_text(item, lambda text: text)) == {"where": where, "name": name}
