"""Content and image fidelity requirements for the selected Swiss page."""

import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.daily_wiki_page.daily_wiki_page import DailyWikiPage  # noqa: E402
from plugins.daily_wiki_page import swiss_renderer  # noqa: E402
from plugins.daily_wiki_page.swiss_renderer import LayoutOverflowError  # noqa: E402


DAILY_URL = "https://media.example.test/daily.png"
HISTORY_URL = "https://media.example.test/history.png"
NOW = datetime(2026, 10, 6, 10, 0)
CORNER_COLORS = ((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 0, 255))


@pytest.fixture
def payload():
    return {
        "date": "2026-10-05",
        "language": "zh-cn",
        "source": "Wikimedia",
        "source_state": "fresh_cache",
        "image_url": DAILY_URL,
        "image_caption": (
            "Twin mills (front: green mill, 1856; rear: red mill or Schoof's mill, "
            "1706), Greetsiel, Krummhörn, Lower Saxony, Germany"
        ),
        "daily_image_title": "Greetsiel twin mills",
        "history_image_url": HISTORY_URL,
        "history_image_title": "糯康",
        "history_image_year": "2011",
        "on_this_day": [
            {"year": "2011", "text": "缅甸毒枭糯康及同伙在金三角一带的湄公河水域劫杀13名船员，引发多国政府介入。"},
            {"year": "1991", "text": "芬兰电脑程序员托瓦兹开发的Linux内核首个公开版本0.02版发布。"},
            {"year": "1962", "text": "披头士乐队首张单曲《Love Me Do》在英国正式发行。"},
            {"year": "1789", "text": "数千名不满物价高昂和面包短缺的妇女在法国巴黎发动大规模游行，并前往凡尔赛宫抗议。"},
            {"year": "610", "text": "希拉克略在君士坦丁堡加冕成为拜占庭皇帝，并亲自处决前任皇帝福卡斯。"},
        ],
    }


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    instance = DailyWikiPage({"id": "daily_wiki_page"})
    monkeypatch.setattr(instance, "_cache_dir", lambda create=True: tmp_path)
    monkeypatch.setattr(
        instance,
        "_download_image",
        lambda *_args, **_kwargs: Image.new("RGB", (320, 240), (80, 120, 160)),
    )
    return instance


def settings(mode="day", **overrides):
    return {
        "language": "zh-cn",
        "showImage": "true",
        "showOnThisDay": "true",
        "_inkypi_theme": {"mode": mode},
        **overrides,
    }


def compact(text):
    """Ignore only layout whitespace, never characters or punctuation."""
    return re.sub(r"\s+", "", str(text))


def assert_inside(inner, outer):
    x0, y0, x1, y1 = inner
    left, top, right, bottom = outer
    assert left <= x0 < x1 <= right
    assert top <= y0 < y1 <= bottom


def assert_disjoint(first, second):
    assert (
        first[2] <= second[0] or second[2] <= first[0]
        or first[3] <= second[1] or second[3] <= first[1]
    ), "Complete text must not be covered by the history image"


def assert_complete_text(block, source, drawn_text):
    assert block["complete"] is True
    assert compact(block["source_text"]) == compact(source)
    assert compact("".join(line["text"] for line in block["lines"])) == compact(source)
    previous_bottom = -1
    for line in block["lines"]:
        assert line["text"] in drawn_text, "Audit must describe text actually drawn"
        assert_inside(line["bounds"], block["bounds"])
        assert line["bounds"][1] >= previous_bottom
        previous_bottom = line["bounds"][3]


def corner_marked_image(size):
    image = Image.new("RGB", size, (245, 245, 245))
    draw = ImageDraw.Draw(image)
    width, height = size
    boxes = (
        (0, 0, width // 5, height // 5),
        (width - 1 - width // 5, 0, width - 1, height // 5),
        (0, height - 1 - height // 5, width // 5, height - 1),
        (width - 1 - width // 5, height - 1 - height // 5, width - 1, height - 1),
    )
    for box, color in zip(boxes, CORNER_COLORS):
        draw.rectangle(box, fill=color)
    return image


def assert_complete_image(image, record, source_size):
    assert record["fit"] == "contain"
    assert tuple(record["source_size"]) == source_size
    box = record["bounds"]
    assert_inside(box, (0, 0, 800, 480))
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    # A one-pixel resize rounding allowance, independent of the selected slot.
    assert abs(width * source_size[1] - height * source_size[0]) <= max(source_size)
    for (x_ratio, y_ratio), color in zip(
        ((0.08, 0.08), (0.92, 0.08), (0.08, 0.92), (0.92, 0.92)),
        CORNER_COLORS,
    ):
        pixel = image.getpixel((left + int((width - 1) * x_ratio), top + int((height - 1) * y_ratio)))
        assert max(abs(actual - expected) for actual, expected in zip(pixel, color)) <= 4


@pytest.mark.parametrize("mode", ["day", "night"])
def test_native_page_draws_all_five_events_and_complete_caption(plugin, payload, monkeypatch, mode):
    drawn_text = []
    original_text = ImageDraw.ImageDraw.text

    def record_text(self, xy, text, *args, **kwargs):
        drawn_text.append(str(text))
        return original_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    image = plugin._render_page((800, 480), payload, settings(mode), NOW)
    audit = image.info["daily_wiki_layout"]

    assert image.size == (800, 480)
    assert image.mode == "RGB"
    assert image.getpixel((0, 0)) == ((255, 255, 255) if mode == "day" else (0, 0, 0))
    assert audit["mode"] == mode
    assert audit["complete"] is True
    assert audit["omitted_events"] == []
    assert len(audit["events"]) == len(payload["on_this_day"]) == 5
    json.dumps(audit, ensure_ascii=False)

    previous_bottom = -1
    for index, (event, source) in enumerate(zip(audit["events"], payload["on_this_day"])):
        assert event["index"] == index
        assert str(event["year"]) == source["year"]
        assert event["font_size"] >= 14
        assert_inside(event["bounds"], (0, 0, 800, 480))
        assert event["bounds"][1] >= previous_bottom
        previous_bottom = event["bounds"][3]
        assert_complete_text(event, source["text"], drawn_text)
        if event["image"]:
            for line in event["lines"]:
                assert_disjoint(line["bounds"], event["image"]["bounds"])
    assert_complete_text(audit["caption"], payload["image_caption"], drawn_text)
    title = audit["header"]["title"]
    assert title["text"] == "每日图片"
    assert title["asset_used"] is True
    title_pixels = image.crop(title["bounds"]).convert("L")
    assert title_pixels.getextrema()[1] - title_pixels.getextrema()[0] >= 200
    assert "历史上的今天" in drawn_text
    assert "2026.10.05" in drawn_text
    assert "2026.10.06" not in drawn_text


def test_mixed_cjk_latin_and_unbroken_word_wrap_without_omissions(plugin, payload, monkeypatch):
    payload["on_this_day"][1]["text"] = (
        "1991年，Linux 0.02 正式发布。\n版本标识 "
        + "LongUnbrokenReleaseIdentifier" * 3
        + " 仍应完整展示，保留末尾标点。"
    )
    drawn_text = []
    original_text = ImageDraw.ImageDraw.text

    def record_text(self, xy, text, *args, **kwargs):
        drawn_text.append(str(text))
        return original_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]
    assert len(audit["events"]) == 5
    for event, source in zip(audit["events"], payload["on_this_day"]):
        assert_complete_text(event, source["text"], drawn_text)


@pytest.mark.parametrize("source_size", [(320, 100), (100, 320)])
def test_history_image_is_complete_and_belongs_to_its_matching_year(plugin, payload, monkeypatch, source_size):
    payload["history_image_year"] = "1962"
    payload["history_image_title"] = "Love Me Do"
    source = corner_marked_image(source_size)
    calls = []

    def download(url, target_size, _settings):
        calls.append((url, target_size))
        return source.copy() if url == HISTORY_URL else Image.new("RGB", (320, 240), (80, 120, 160))

    monkeypatch.setattr(plugin, "_download_image", download)
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    events = image.info["daily_wiki_layout"]["events"]
    pictured = [event for event in events if event.get("image")]
    assert len(pictured) == 1
    assert pictured[0]["index"] == 2
    assert str(pictured[0]["year"]) == "1962"
    assert_inside(pictured[0]["image"]["bounds"], pictured[0]["bounds"])
    assert_complete_image(image, pictured[0]["image"], source_size)
    assert sum(url == HISTORY_URL for url, _size in calls) == 1


@pytest.mark.parametrize("source_size", [(360, 100), (100, 360)])
def test_daily_photograph_preserves_all_four_corners_and_source_aspect(plugin, payload, monkeypatch, source_size):
    source = corner_marked_image(source_size)

    def download(url, _target_size, _settings):
        return source.copy() if url == DAILY_URL else Image.new("RGB", (100, 120), (80, 120, 160))

    monkeypatch.setattr(plugin, "_download_image", download)
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]
    photograph = audit["regions"]["daily_image"]
    assert_complete_image(image, photograph, source_size)
    assert photograph["bounds"][3] < audit["caption"]["bounds"][1]


@pytest.mark.parametrize("unknown_year", [None, "", "2000"])
def test_history_image_with_unknown_year_is_not_attached_to_another_event(plugin, payload, unknown_year):
    payload["history_image_year"] = unknown_year
    with pytest.raises(LayoutOverflowError):
        plugin._render_page((800, 480), payload, settings(), NOW)


@pytest.mark.parametrize("use_provider_index", [True, False])
def test_provider_image_for_second_same_year_event_keeps_its_exact_identity(plugin, use_provider_index):
    feed = {
        "tfa": {"titles": {"normalized": "Reference article"}, "extract": "Reference text."},
        "image": {"thumbnail": {"source": DAILY_URL}, "description": {"text": "Twin mills."}},
        "onthisday": [
            {"year": 1991, "text": "The institute opened a new research building."},
            {
                "year": 1991,
                "text": "A composer released the Second concerto.",
                "pages": [{"titles": {"normalized": "Second concerto"}, "thumbnail": {"source": HISTORY_URL}}],
            },
        ],
    }
    source_payload = plugin._payload_from_feed(feed, "en", {})
    assert source_payload["history_image_event_index"] == 1
    assert source_payload["history_image_year"] == "1991"
    if not use_provider_index:
        # Old caches have no event index; the unique title still identifies row 2.
        source_payload.pop("history_image_event_index")
    image = plugin._render_page((800, 480), source_payload, settings(), NOW)
    events = image.info["daily_wiki_layout"]["events"]
    assert len(events) == 2
    assert events[0]["image"] is None
    assert events[1]["image"]["event_year"] == "1991"
    assert events[1]["source_text"] == feed["onthisday"][1]["text"]


def test_ambiguous_legacy_same_year_image_is_not_guessed(plugin, payload):
    payload["on_this_day"][0]["year"] = "1991"
    payload["history_image_year"] = "1991"
    payload["history_image_title"] = "An unrelated photograph"
    with pytest.raises(LayoutOverflowError):
        plugin._render_page((800, 480), payload, settings(), NOW)


@pytest.mark.parametrize("invalid_index", [-1, 20, "1", True])
def test_invalid_explicit_event_index_is_rejected(plugin, payload, invalid_index):
    payload["history_image_event_index"] = invalid_index
    with pytest.raises(LayoutOverflowError):
        plugin._render_page((800, 480), payload, settings(), NOW)


def test_explicit_event_index_cannot_override_mismatched_source_year(plugin, payload):
    payload["history_image_event_index"] = 1
    assert payload["on_this_day"][1]["year"] != payload["history_image_year"]
    with pytest.raises(LayoutOverflowError):
        plugin._render_page((800, 480), payload, settings(), NOW)


def october_tenth_payload(payload):
    """The live zh-cn source of 2026-10-10, whose enriched 1911 entry overflowed."""
    payload.update(
        date="2026-10-10",
        image_caption=(
            "Bust of Germanicus, Getty Villa, California. The young Germanicus is depicted "
            "before the Roman rite of depositio barbae, the first shaving of the beard. "
            "Adopted by emperor Tiberius, Germanicus should succed him as Emperor, if he "
            "hadn't died on this day 2007 years ago."
        ),
        history_image_title="卡萊斯·普吉德蒙",
        history_image_year="2017",
        history_image_event_index=0,
        on_this_day=[
            {"year": "2017", "text": "加泰罗尼亚政府主席卡莱斯·普吉德蒙签署《加泰罗尼亚独立宣言》，然而随即宣布暂缓独立进程。"},
            {"year": "1964", "text": "第十八届夏季奥林匹克运动会在日本东京开幕，首次使用人造卫星向全世界直播奥运实况。"},
            {"year": "1911", "text": (
                "中国湖北省武昌革命组织文学社和共进会发动武昌起义，随后演变为推翻清朝政府的辛亥革命；"
                "因中国各地革命行动成功，孙中山回中国肇建了中华民国，形成孙中山领导的南京政府及清朝"
                "袁世凯的北京政府南北对峙，直到袁世凯翌年逼清帝退位，中华民国始取代清朝。"
            )},
            {"year": "1780", "text": "历史上最致命的大西洋飓风袭击加勒比海地区，最终共造成至少22,000人死亡。"},
            {"year": "732", "text": "查理·马特率领的法兰克军队在图尔战役中击败拉赫曼率领的倭马亚军队。"},
        ],
    )
    return payload


def portrait_history_download(source_size=(224, 300)):
    """Serve a portrait history thumbnail, as the 2026-10-10 source did."""
    def download(url, _target_size, _settings):
        if url == HISTORY_URL:
            return corner_marked_image(source_size)
        return Image.new("RGB", (320, 240), (80, 120, 160))
    return download


def assert_history_rows_do_not_overlap(audit):
    history = audit["regions"]["history"]["bounds"]
    previous_bottom = -1
    for event in audit["events"]:
        assert_inside(event["bounds"], history)
        assert event["bounds"][1] >= previous_bottom
        previous_bottom = event["bounds"][3]
        for line in event["lines"]:
            assert_inside(line["bounds"], event["bounds"])
        if event["image"]:
            assert_inside(event["image"]["bounds"], event["bounds"])


def test_long_enriched_history_day_renders_every_event_at_a_legible_size(plugin, payload, monkeypatch):
    """Regression for 2026-10-10: 341px of history in a 319px column raised at 13px."""
    payload = october_tenth_payload(payload)
    drawn_text = []
    original_text = ImageDraw.ImageDraw.text

    def record_text(self, xy, text, *args, **kwargs):
        drawn_text.append(str(text))
        return original_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    monkeypatch.setattr(plugin, "_download_image", portrait_history_download())
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]

    assert audit["complete"] is True
    assert audit["omitted_events"] == []
    assert len(audit["events"]) == 5
    for event, source in zip(audit["events"], payload["on_this_day"]):
        assert event["font_size"] >= swiss_renderer.MIN_BODY_FONT_SIZE
        assert_complete_text(event, source["text"], drawn_text)
        if event["image"]:
            for line in event["lines"]:
                assert_disjoint(line["bounds"], event["image"]["bounds"])
    assert_history_rows_do_not_overlap(audit)
    pictured = [event for event in audit["events"] if event["image"]]
    assert [event["year"] for event in pictured] == ["2017"]
    assert_complete_image(image, pictured[0]["image"], (224, 300))
    assert_complete_text(audit["caption"], payload["image_caption"], drawn_text)


def test_long_daily_image_caption_keeps_every_word_over_a_shorter_photograph(plugin, payload, monkeypatch):
    """Regression for 01-25: a 463-character caption left the photo under 200px at 13px."""
    payload["image_caption"] = (
        "This stained glass window from Eglise Sainte-Madeleine, a church in Gramond, France, "
        "depicts Saints Victor of Damascus and Paul the Apostle. Though they were not "
        "contemporaries, both men have a connection to Damascus. Moreover, legend has it that "
        "each were martyred by beheading, hence they are displayed holding swords. Today is the "
        "feast of The Conversion of St. Paul and the conclusion of the Week of Prayer for "
        "Christian Unity in much of Western Christianity."
    )
    drawn_text = []
    original_text = ImageDraw.ImageDraw.text

    def record_text(self, xy, text, *args, **kwargs):
        drawn_text.append(str(text))
        return original_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]

    assert_complete_text(audit["caption"], payload["image_caption"], drawn_text)
    assert audit["caption"]["font_size"] >= swiss_renderer.MIN_BODY_FONT_SIZE
    photo = audit["regions"]["daily_image"]["bounds"]
    assert photo[3] - photo[1] >= 120
    assert photo[3] <= audit["caption"]["bounds"][1]


def assert_visible_cut(block, source):
    """A cut keeps the opening of the source, ends with an ellipsis and says so."""
    shown = compact("".join(line["text"] for line in block["lines"]))
    assert shown.endswith("\u2026")
    assert compact(source).startswith(shown[:-1])
    assert block["complete"] is False and block["shortened"] is True


def test_over_capacity_history_is_cut_visibly_instead_of_failing_the_page(plugin, payload):
    """A day that cannot fit at the tightest layout still renders every event."""
    payload["on_this_day"][-1]["text"] = "不可悄悄删除的完整历史正文。" * 300
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]

    assert len(audit["events"]) == len(payload["on_this_day"])
    assert audit["omitted_events"] == []
    for event, source in zip(audit["events"][:-1], payload["on_this_day"]):
        assert event["complete"] is True and event["shortened"] is False
        assert compact(event["source_text"]) == compact(source["text"])
    assert_visible_cut(audit["events"][-1], payload["on_this_day"][-1]["text"])
    assert audit["events"][-1]["font_size"] >= swiss_renderer.MIN_BODY_FONT_SIZE
    assert audit["history_fit"]["shortened"] == 1
    assert_history_rows_do_not_overlap(audit)


def test_two_long_history_entries_are_both_capped_to_fit(plugin, payload):
    """Regression for 10-21: 115- and 71-character entries overflowed even compact rows."""
    payload["on_this_day"][1]["text"] = "地方士绅恳请英国长老教会牧师向日军将领交涉，" * 6
    payload["on_this_day"][3]["text"] = "英国皇家海军将领在特拉法加海战前发表讯息，" * 4
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]

    assert len(audit["events"]) == 5
    assert_history_rows_do_not_overlap(audit)
    for event, source in zip(audit["events"], payload["on_this_day"]):
        assert event["font_size"] >= swiss_renderer.MIN_BODY_FONT_SIZE
        if event["shortened"]:
            assert_visible_cut(event, source["text"])
        else:
            assert compact("".join(line["text"] for line in event["lines"])) == compact(source["text"])


def test_over_capacity_caption_is_cut_visibly_over_a_usable_photograph(plugin, payload):
    payload["image_caption"] = "Complete photograph description must remain intact. " * 200
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]

    assert_visible_cut(audit["caption"], payload["image_caption"])
    # The cut lands on a sentence end, not mid-word.
    assert compact("".join(line["text"] for line in audit["caption"]["lines"])).endswith(".\u2026")
    photo = audit["regions"]["daily_image"]["bounds"]
    assert photo[3] - photo[1] >= swiss_renderer.MIN_SHORT_PHOTOGRAPH_HEIGHT


@pytest.mark.parametrize("missing_role", ["daily_image", "history_image"])
def test_missing_requested_media_reports_incomplete_without_losing_text(plugin, payload, monkeypatch, missing_role):
    payload["language"] = "en"
    missing_url = DAILY_URL if missing_role == "daily_image" else HISTORY_URL
    drawn_text = []
    original_text = ImageDraw.ImageDraw.text

    def record_text(self, xy, text, *args, **kwargs):
        drawn_text.append(str(text))
        return original_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    monkeypatch.setattr(
        plugin, "_download_image",
        lambda url, *_args: None if url == missing_url else Image.new("RGB", (320, 240), (80, 120, 160)),
    )
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]
    assert audit["media_requested"][missing_role] is True
    assert audit["media_available"][missing_role] is False
    assert audit["complete"] is False
    assert audit["text_complete"] is True
    assert audit["omitted_events"] == []
    assert len(audit["events"]) == 5
    for event, source in zip(audit["events"], payload["on_this_day"]):
        assert_complete_text(event, source["text"], drawn_text)
    assert_complete_text(audit["caption"], payload["image_caption"], drawn_text)
    if missing_role == "daily_image":
        assert "Image unavailable" in drawn_text
    else:
        status = audit["regions"]["history_image_status"]
        assert status["text"] == "History image unavailable"
        assert status["text"] in drawn_text
        assert_disjoint(status["bounds"], audit["header"]["history"]["bounds"])
        assert all(event["image"] is None for event in audit["events"])


def test_disabled_media_and_history_do_not_download_or_draw_hidden_content(plugin, payload, monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail("Disabled image/history must not acquire media")

    monkeypatch.setattr(plugin, "_download_image", forbidden)
    image = plugin._render_page(
        (800, 480), payload, settings(showImage="false", showOnThisDay="false"), NOW,
    )
    assert image.size == (800, 480)
    audit = image.info["daily_wiki_layout"]
    assert audit["events"] == []
    assert audit["media_requested"] == {"daily_image": False, "history_image": False}
    assert audit["complete"] is True


def assert_tones_follow_theme(plugin, day_pixels, night_pixels, accent="accent"):
    """Paper, ink and accent map one-to-one between themes, so both tones keep their exact shapes."""
    pairs = set(zip(day_pixels, night_pixels))
    # The page takes the colour pair of the payload's date (2026-10-05 falls in National Day).
    page_day = datetime(2026, 10, 5)
    day_palette = plugin._palette(settings("day"), page_day)
    night_palette = plugin._palette(settings("night"), page_day)
    for role in ("background", "ink", accent):
        assert day_pixels.count(day_palette[role]) >= 20
        assert {night for day, night in pairs if day == day_palette[role]} == {night_palette[role]}


def test_two_tone_wordmark_alpha_is_preserved_and_day_night_shapes_match(plugin, payload):
    asset_path = swiss_renderer.TITLE_ASSET_PATH
    before = hashlib.sha256(asset_path.read_bytes()).hexdigest()
    with Image.open(asset_path) as native:
        assert native.mode == "RGBA"
        source_size = native.size
        alpha = native.getchannel("A")
        assert alpha.getextrema() == (0, 255)
        alpha_bounds = alpha.getbbox()
        assert alpha_bounds is not None
        assert alpha_bounds[0] > 0 and alpha_bounds[1] > 0
        assert alpha_bounds[2] < source_size[0] and alpha_bounds[3] < source_size[1]

    day = plugin._render_page((800, 480), payload, settings("day"), NOW)
    night = plugin._render_page((800, 480), payload, settings("night"), NOW)
    day_title = day.info["daily_wiki_layout"]["header"]["title"]
    night_title = night.info["daily_wiki_layout"]["header"]["title"]
    assert day_title["asset_used"] is night_title["asset_used"] is True
    assert day_title["bounds"] == night_title["bounds"]
    assert tuple(day_title["source_size"]) == source_size
    assert tuple(day_title["alpha_source_bounds"]) == alpha_bounds
    # Glyphs, the accent slash and the transparent counters all stay distinguishable.
    assert_tones_follow_theme(plugin, list(day.crop(day_title["bounds"]).get_flattened_data()),
                              list(night.crop(night_title["bounds"]).get_flattened_data()))
    assert hashlib.sha256(asset_path.read_bytes()).hexdigest() == before


def test_header_ornament_fills_the_gap_between_title_and_date(plugin, payload):
    day = plugin._render_page((800, 480), payload, settings("day"), NOW)
    night = plugin._render_page((800, 480), payload, settings("night"), NOW)
    header = day.info["daily_wiki_layout"]["header"]
    ornament = header["ornament"]
    assert ornament == night.info["daily_wiki_layout"]["header"]["ornament"]
    left_rule, right_rule = ornament["rules"]
    bounds = ornament["bounds"]
    assert header["title"]["bounds"][2] < left_rule[0] < left_rule[2] < bounds[0]
    assert bounds[2] < right_rule[0] < right_rule[2] < header["date"]["bounds"][0]
    assert 0 <= bounds[1] and bounds[3] < 70
    assert_tones_follow_theme(plugin, list(day.crop(bounds).get_flattened_data()),
                              list(night.crop(bounds).get_flattened_data()), accent="accent2")


def test_header_ornament_stays_clear_on_the_smallest_page(plugin, payload):
    header = plugin._render_page((480, 280), payload, settings(), NOW).info["daily_wiki_layout"]["header"]
    ornament = header["ornament"]
    assert header["title"]["bounds"][2] < ornament["rules"][0][0]
    assert ornament["rules"][1][2] < header["date"]["bounds"][0]
    assert ornament["bounds"][3] < 41  # the header rule sits at px(70) = 41 on this page


def test_missing_header_ornament_leaves_a_complete_page(plugin, payload, monkeypatch, tmp_path):
    monkeypatch.setattr(swiss_renderer, "ORNAMENT_ASSET_PATH", tmp_path / "missing-ornament.png")
    audit = plugin._render_page((800, 480), payload, settings(), NOW).info["daily_wiki_layout"]
    assert audit["header"]["ornament"] is None
    assert audit["complete"] is True


def test_swiss_typography_uses_real_noto_variable_weights(plugin, payload, monkeypatch):
    assert swiss_renderer.SWISS_FONT_PATH.is_file()
    original_set_axes = ImageFont.FreeTypeFont.set_variation_by_axes
    applied_weights = []

    def record_axes(self, axes):
        for axis, value in zip(self.get_variation_axes(), axes):
            if axis["name"] == b"Weight":
                applied_weights.append(value)
        return original_set_axes(self, axes)

    monkeypatch.setattr(ImageFont.FreeTypeFont, "set_variation_by_axes", record_axes)
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    typography = image.info["daily_wiki_layout"]["typography"]
    assert typography["family"] == "Noto Sans SC"
    assert typography["font_file"] == "NotoSansSC-VF.ttf"
    assert typography["weights"]["heading"] == 900
    assert typography["weights"]["body"] == 500
    assert typography["fallback_used"] is False
    assert {500, 800, 900}.issubset(applied_weights)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_missing_wordmark_uses_visible_real_heavy_font(plugin, payload, monkeypatch, tmp_path, mode):
    monkeypatch.setattr(swiss_renderer, "TITLE_ASSET_PATH", tmp_path / "missing-wordmark.png")
    drawn_titles = []
    original_text = ImageDraw.ImageDraw.text

    def record_text(self, xy, text, *args, **kwargs):
        if text == "每日图片":
            drawn_titles.append(kwargs.get("font"))
        return original_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    image = plugin._render_page((800, 480), payload, settings(mode), NOW)
    audit = image.info["daily_wiki_layout"]
    title = audit["header"]["title"]
    assert title["asset_used"] is False
    assert title["font_weight"] == 900
    assert audit["typography"]["fallback_used"] is False
    assert len(drawn_titles) == 1
    assert isinstance(drawn_titles[0], ImageFont.FreeTypeFont)
    assert Path(drawn_titles[0].path).name == "NotoSansSC-VF.ttf"
    pixels = image.crop(title["bounds"]).convert("L")
    assert pixels.getextrema()[1] - pixels.getextrema()[0] >= 200
    assert audit["complete"] is True


def test_missing_swiss_font_uses_shared_fallback_without_losing_content(plugin, payload, monkeypatch, tmp_path):
    monkeypatch.setattr(swiss_renderer, "SWISS_FONT_PATH", tmp_path / "missing-font.ttf")
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]
    assert audit["typography"]["fallback_used"] is True
    assert audit["complete"] is True
    assert len(audit["events"]) == len(payload["on_this_day"]) == 5
    for event, source in zip(audit["events"], payload["on_this_day"]):
        assert compact("".join(line["text"] for line in event["lines"])) == compact(source["text"])


def test_straight_closing_quote_never_starts_a_line():
    # "...唐睿宗为"皇嗣"。" used to leave '"。' alone at the start of the last line.
    page = object.__new__(swiss_renderer._Page)
    page.width_of = lambda text, _font: len(text)
    text = '武则天在神都洛阳登极成为皇帝，以遭废黜的唐睿宗为"皇嗣"。'
    width = text.index('"。') - text.index("以")  # break exactly before the closing quote

    lines = page.wrap(text[text.index("以"):], None, lambda _line: width)

    assert "".join(lines) == text[text.index("以"):]
    assert all(not line.startswith(('"', "。")) for line in lines[1:])
    assert all(not line.endswith('"') or line.count('"') % 2 == 0 for line in lines[:-1])


def test_the_photograph_melts_into_the_page_through_a_wash_of_itself(plugin, payload):
    image = plugin._render_page((800, 480), payload, settings(), NOW)
    audit = image.info["daily_wiki_layout"]
    left, top, right, bottom = audit["regions"]["daily_image"]["bounds"]
    slot_left, slot_top, slot_right, _slot_bottom = audit["regions"]["daily_image"]["slot_bounds"]
    background = tuple(plugin._palette(settings(), swiss_renderer._source_date(payload, NOW))["background"])

    # Beside the contained photograph its own colours glow, between the page and the picture.
    beside = image.getpixel((left + 20, top - 12)) if top - slot_top > 20 else image.getpixel((left - 12, top + 20))
    assert beside != background and beside != (80, 120, 160)
    # The wash has faded to the page at the slot's very edge.
    assert image.getpixel((slot_left, slot_top)) == background


def test_a_wikimedia_picture_is_credited_by_wikimedias_logo():
    from plugins.daily_wiki_page import swiss_renderer as renderer
    from plugins.daily_wiki_page.daily_wiki_page import DailyWikiPage

    plugin = DailyWikiPage({"id": "daily_wiki_page"})
    payload = {"source": "Wikimedia", "language": "zh-cn", "source_state": "live"}

    assert plugin._source_label(payload) == "WIKIMEDIA / ZH-CN / LIVE"
    # With the logo before it, the line keeps only the edition and its state.
    assert plugin._source_label(payload, named=False) == "ZH-CN / LIVE"
    assert renderer._source_logo(payload, 17).height == 17
    assert renderer._source_logo({**payload, "source": "Bing"}, 17) is None


ALMANAC = {
    "births": [{"year": "1932", "name": "梅尔文·施瓦茨", "role": "美国物理学家，1988年诺贝尔物理学奖得主"},
               {"year": "1082", "name": "宋徽宗赵佶", "role": "北宋皇帝"},
               {"year": "1815", "name": "约瑟夫·拉德茨基·冯·拉德茨·冯·拉德茨", "role": "波希米亚贵族"}],
    "deaths": [{"year": "1966", "name": "彼得·德拜", "role": "荷兰物理学家、物理化学家"},
               {"year": "1950", "name": "萧伯纳", "role": "英国现实主义戏剧家"}],
    "holidays": [{"name": "诸灵节"}, {"name": "亡灵节"}, {"name": "终止针对记者犯罪不受惩罚现象国际日"}],
}


@pytest.mark.parametrize("mode", ["day", "night"])
def test_almanac_rows_sit_under_the_history_with_whole_entries(plugin, payload, monkeypatch, mode):
    drawn_text = []
    original_text = ImageDraw.ImageDraw.text

    def record_text(self, xy, text, *args, **kwargs):
        drawn_text.append(str(text))
        return original_text(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    image = plugin._render_page((800, 480), {**payload, "almanac": ALMANAC}, settings(mode), NOW)
    audit = image.info["daily_wiki_layout"]

    rows = audit["almanac"]["rows"]
    assert [row["key"] for row in rows] == ["births", "deaths", "holidays"]
    # Each row is led by a drawn icon, not a word: a cake, a candle, a lantern, each solid in its
    # category's colour (the day's lead accent, ink, the day's second accent), clear of its text.
    assert [row["icon"] for row in rows] == ["cake", "candle", "lantern"]
    assert not {"诞辰", "逝世", "节日"} & set(drawn_text)
    palette = plugin._palette(settings(mode), datetime(2026, 10, 5))
    for row, role in zip(rows, ("accent", "ink", "accent2")):
        left, top, right, bottom = row["icon_bounds"]
        pixels = [image.getpixel((x, y)) for x in range(left, right) for y in range(top, bottom)]
        assert sum(pixel == palette[role] for pixel in pixels) >= 30
        assert right <= row["bounds"][0] + swiss_renderer.ALMANAC_ICON_SLOT
        assert all(other["icon_bounds"][1] >= bottom or other["icon_bounds"][3] <= top
                   for other in rows if other is not row)
    # Whole entries only: a name with its year and role, a second one by name and year when its
    # role does not fit, and one that does not fit at all is left out, never cut.
    assert rows[0]["text"].startswith("梅尔文·施瓦茨 1932 美国物理学家")
    assert "约瑟夫" not in rows[0]["text"]
    assert rows[1]["text"] == "彼得·德拜 1966 荷兰物理学家 · 萧伯纳 1950"
    assert rows[2]["text"].startswith("诸灵节 · 亡灵节")
    for row in rows:
        assert_inside(row["bounds"], audit["regions"]["history"]["bounds"])
    # The history above keeps its events whole and ends above the block.
    block_top = audit["almanac"]["bounds"][1]
    assert all(event["complete"] and event["bounds"][3] <= block_top for event in audit["events"])
    assert len(audit["events"]) + len(audit["omitted_events"]) == 5
    assert all(item["reason"] == "almanac" for item in audit["omitted_events"])


def test_no_almanac_leaves_the_history_column_as_before(plugin, payload):
    image = plugin._render_page((800, 480), {**payload, "almanac": {}}, settings(), NOW)
    audit = image.info["daily_wiki_layout"]

    assert "almanac" not in audit and audit["omitted_events"] == [] and len(audit["events"]) == 5


@pytest.mark.parametrize("kind", ["cake", "candle", "lantern"])
def test_almanac_icons_are_solid_shapes_with_their_gaps_cut(kind):
    icon = swiss_renderer.almanac_icon(kind, 18)

    assert icon.mode == "L" and icon.size == (22, 18)
    solid = sum(icon.histogram()[201:])
    # Solid enough to read at a line's height, never a filled block.
    assert 60 <= solid <= 0.6 * 22 * 18
    assert icon.getpixel((0, 0)) == 0 and icon.getpixel((21, 17)) == 0


# Stand-in flags: one solid colour each, at the real flags' proportions.
FLAG_COLOURS = {"un": ((0, 158, 219), (3, 2)), "gb": ((200, 16, 46), (2, 1)), "pa": ((0, 82, 147), (3, 2)),
                "us": ((178, 34, 52), (19, 10)), "ph": ((0, 56, 168), (2, 1))}
PLACED_ALMANAC = {
    **ALMANAC,
    "holidays": [
        {"name": "世界海啸日", "where": "", "places": [{"name": "联合国", "flag": "un"}]},
        {"name": "篝火之夜", "where": "英国", "places": [{"name": "英国", "flag": "gb"}]},
        {"name": "科隆日", "where": "巴拿马", "places": [{"name": "巴拿马", "flag": "pa"}]},
        {"name": "银行转账日", "where": "美国", "places": [{"name": "美国", "flag": "us"}]},
        {"name": "内格罗斯革命纪念日", "where": "菲律宾", "places": [{"name": "菲律宾", "flag": "ph"}]},
    ],
}


def solid_flags(monkeypatch, plugin):
    def holiday_flag(key, _url, _settings):
        colour, (width, height) = FLAG_COLOURS[key]
        return Image.new("RGBA", (width * 40, height * 40), (*colour, 255))

    monkeypatch.setattr(plugin, "_holiday_flag", holiday_flag)


def holiday_row(image):
    return next(row for row in image.info["daily_wiki_layout"]["almanac"]["rows"] if row["key"] == "holidays")


@pytest.mark.parametrize("mode", ["day", "night"])
def test_placed_holidays_lead_with_their_flag_and_place(plugin, payload, monkeypatch, mode):
    solid_flags(monkeypatch, plugin)
    image = plugin._render_page((800, 480), {**payload, "almanac": PLACED_ALMANAC}, settings(mode), NOW)
    audit = image.info["daily_wiki_layout"]
    row = holiday_row(image)
    region = audit["regions"]["history"]["bounds"]
    palette = plugin._palette(settings(mode), datetime(2026, 10, 5))

    # "[flag] 联合国 世界海啸日 · [flag] 英国 篝火之夜": each holiday whole, after its place's name.
    assert row["lines"][0].startswith("联合国 世界海啸日 · 英国 篝火之夜")
    shown = [holiday for holiday in PLACED_ALMANAC["holidays"] if holiday["name"] in row["text"]]
    assert all(f'{holiday["places"][0]["name"]} {holiday["name"]}' in row["text"] for holiday in shown)
    assert sorted(flag["key"] for flag in row["flags"]) == sorted(holiday["places"][0]["flag"] for holiday in shown)
    # One height for every flag, each at its own proportions (never wider than 2:1), solid on the
    # page, ringed in the rule colour, inside the column like the lines it leads.
    heights = {flag["bounds"][3] - flag["bounds"][1] - 2 for flag in row["flags"]}
    assert len(heights) == 1
    height = heights.pop()
    assert 8 <= height <= 16
    for flag in row["flags"]:
        left, top, right, bottom = flag["bounds"]
        colour, (width, tall) = FLAG_COLOURS[flag["key"]]
        assert abs((right - left - 2) - height * width / tall) <= 1 and right - left - 2 <= 2 * height
        assert image.getpixel(((left + right) // 2, (top + bottom) // 2)) == colour
        assert image.getpixel((left, (top + bottom) // 2)) == palette["rule"]
        assert_inside(flag["bounds"], region)
    assert_inside(row["bounds"], region)
    assert all(event["complete"] for event in audit["events"])


def test_holidays_in_the_same_place_share_its_flag_and_name(plugin, payload, monkeypatch):
    solid_flags(monkeypatch, plugin)
    britain = [{"name": "英国", "flag": "gb"}]
    almanac = {"holidays": [{"name": "篝火之夜", "where": "英国", "places": britain},
                            {"name": "银行日", "where": "英国", "places": britain},
                            {"name": "科隆日", "where": "巴拿马", "places": [{"name": "巴拿马", "flag": "pa"}]}]}
    roomy = {**payload, "on_this_day": payload["on_this_day"][1:3], "history_image_url": "",
             "history_image_year": "", "almanac": almanac}

    row = holiday_row(plugin._render_page((800, 480), roomy, settings(), NOW))

    assert row["text"] == "英国 篝火之夜、银行日 · 巴拿马 科隆日"
    assert [flag["key"] for flag in row["flags"]] == ["gb", "pa"]


def test_a_placed_holiday_whose_flag_cannot_load_keeps_its_place_name(plugin, payload, monkeypatch):
    monkeypatch.setattr(plugin, "_holiday_flag", lambda *_args: None)
    image = plugin._render_page((800, 480), {**payload, "almanac": PLACED_ALMANAC}, settings(), NOW)
    row = holiday_row(image)

    assert row["lines"][0].startswith("联合国 世界海啸日 · 英国 篝火之夜")
    assert row["flags"] == []


def test_holidays_take_a_second_line_only_from_room_the_history_leaves(plugin, payload, monkeypatch):
    solid_flags(monkeypatch, plugin)
    # Two short events and no history picture leave the column room to spare.
    roomy = {**payload, "on_this_day": payload["on_this_day"][1:3], "history_image_url": "",
             "history_image_year": "", "almanac": PLACED_ALMANAC}

    lines = swiss_renderer.ALMANAC_HOLIDAY_LINES
    two = plugin._render_page((800, 480), roomy, settings(), NOW)
    monkeypatch.setattr(swiss_renderer, "ALMANAC_HOLIDAY_LINES", 1)
    one = plugin._render_page((800, 480), roomy, settings(), NOW)
    monkeypatch.setattr(swiss_renderer, "ALMANAC_HOLIDAY_LINES", lines)

    # One line keeps the holidays that fit it and leaves the rest out whole; with room to spare
    # they continue on a second line, and the history keeps exactly its type.
    assert len(holiday_row(one)["lines"]) == 1 and len(holiday_row(two)["lines"]) == 2
    assert holiday_row(two)["lines"][0] == holiday_row(one)["lines"][0]
    assert "巴拿马" not in holiday_row(one)["text"] and "科隆日" not in holiday_row(one)["text"]
    assert "巴拿马 科隆日" in holiday_row(two)["text"]
    fit = one.info["daily_wiki_layout"]["history_fit"]
    assert two.info["daily_wiki_layout"]["history_fit"] == fit
    assert_inside(holiday_row(two)["bounds"], two.info["daily_wiki_layout"]["regions"]["history"]["bounds"])

    # When the history would need a smaller type in the room left, the holidays keep one line.
    original, rooms = swiss_renderer._Page.fit_history_rows, []

    def tighter(self, events, source, image_index, available):
        rows, size = original(self, events, source, image_index, available)
        rooms.append(available)
        if rows is not None and len(rooms) > 1:
            self.audit["history_fit"] = {**self.audit["history_fit"], "font_size": size - 1}
        return rows, size

    monkeypatch.setattr(swiss_renderer._Page, "fit_history_rows", tighter)
    tight = plugin._render_page((800, 480), roomy, settings(), NOW)

    assert len(rooms) == 2 and rooms[1] < rooms[0]
    assert holiday_row(tight)["lines"] == holiday_row(one)["lines"]
    assert tight.info["daily_wiki_layout"]["history_fit"] == fit


def test_flags_keep_their_proportions_at_one_height_up_to_two_to_one():
    fit = swiss_renderer.fit_flag

    assert fit(Image.new("RGB", (300, 200), "red"), 12).size == (18, 12)
    assert fit(Image.new("RGB", (1200, 600), "red"), 12).size == (24, 12)
    # Wider than 2:1 (Qatar): as wide as the cap, shorter, never squeezed.
    qatar = fit(Image.new("RGB", (280, 110), "red"), 12)
    assert qatar.width == 24 and qatar.height == 9
    # Transparent padding around a flag is not part of it.
    padded = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    padded.paste((0, 0, 255, 255), (20, 30, 80, 70))
    assert fit(padded, 12).size == (18, 12)


# --- 你知道吗 at the foot of the photograph's column ------------------------------------------------

DYK_PICTURE_URL = ("https://thumb.wikimedia.org/wikipedia/commons/thumb/b/b9/Siegfried_Kasche.JPG/"
                   "250px-Siegfried_Kasche.JPG")
DYK = {"facts": [
    {"question": "哪艘潜艇是二战中最后一艘撤离法国圣纳泽尔基地的纳粹U艇？", "answer": "U-267号潜艇", "pictured": False},
    {"question": "日本女国脚岛田芽依自2026-27赛季起效力于哪支德甲球队？", "answer": "云达不来梅女子足球队", "pictured": False},
    {"question": "1941年，希特勒选定哪位德国驻克罗地亚公使担任计划中的莫斯科专员辖区总督？", "answer": "齐格弗里德·卡舍",
     "pictured": True},
], "image_url": DYK_PICTURE_URL}
DYK_PICTURE_COLOUR = (200, 30, 30)


def photographs(monkeypatch, plugin, daily_size, dyk_picture=(116, 140)):
    """The daily photograph at ``daily_size`` (its shape decides the room under it), a small
    history picture, and the 你知道吗 picture (None: it cannot be loaded)."""
    asked = []

    def download(url, _target, _settings):
        asked.append(url)
        if url == DYK_PICTURE_URL:
            return Image.new("RGB", dyk_picture, DYK_PICTURE_COLOUR) if dyk_picture else None
        return Image.new("RGB", daily_size if url == DAILY_URL else (320, 240), (80, 120, 160))

    monkeypatch.setattr(plugin, "_download_image", download)
    return asked


def at_hour(hour):
    return NOW.replace(hour=hour)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_did_you_know_takes_the_room_a_wide_photograph_leaves_under_its_column(plugin, payload, monkeypatch, mode):
    photographs(monkeypatch, plugin, (640, 320))
    base = plugin._render_page((800, 480), dict(payload), settings(mode), at_hour(10)).info["daily_wiki_layout"]
    image = plugin._render_page((800, 480), {**payload, "did_you_know": DYK}, settings(mode), at_hour(10))
    audit = image.info["daily_wiki_layout"]

    block = audit["did_you_know"]
    column = audit["regions"]["daily_image_column"]["bounds"]
    assert_inside(block["bounds"], column) and block["bounds"][3] == column[3]
    # The hour picks the fact that leads (10 % 3): whole, its answer after it.
    lead = block["facts"][0]
    assert lead["text"] == "你知道吗？日本女国脚岛田芽依自2026-27赛季起效力于哪支德甲球队？答：云达不来梅女子足球队"
    assert "".join(line["text"] for line in lead["lines"]) == lead["text"] and lead["shortened"] is False
    for fact in block["facts"]:
        for line in fact["lines"]:
            assert_inside(line["bounds"], block["bounds"])
    # A solid bulb in the day's accent leads it, as the almanac's icons lead theirs.
    palette = plugin._palette(settings(mode), datetime(2026, 10, 5))
    left, top, right, bottom = lead["icon_bounds"]
    assert sum(image.getpixel((x, y)) == palette["accent"] for x in range(left, right) for y in range(top, bottom)) >= 30
    assert right <= lead["lines"][0]["bounds"][0]
    # The photograph keeps its size, the caption every word; both and the source line move up.
    before, after = base["regions"]["daily_image"]["bounds"], audit["regions"]["daily_image"]["bounds"]
    assert (after[2] - after[0], after[3] - after[1]) == (before[2] - before[0], before[3] - before[1])
    assert after[1] >= column[1] and after[3] <= audit["caption"]["bounds"][1]
    assert audit["caption"]["complete"] and audit["caption"]["font_size"] == base["caption"]["font_size"]
    assert [line["text"] for line in audit["caption"]["lines"]] == [line["text"] for line in base["caption"]["lines"]]
    assert max(line["bounds"][3] for line in audit["source"]["lines"]) <= block["bounds"][1]
    # The history column is drawn exactly as without it, and the page still counts as complete.
    assert audit["events"] == base["events"] and audit["complete"] is True


def test_did_you_know_leads_with_a_different_fact_each_hour(plugin, payload, monkeypatch):
    photographs(monkeypatch, plugin, (640, 320))
    leads = []
    for hour in (9, 10, 11, 12):
        audit = plugin._render_page((800, 480), {**payload, "did_you_know": DYK}, settings(),
                                    at_hour(hour)).info["daily_wiki_layout"]
        leads.append(audit["did_you_know"]["facts"][0]["answer"])

    assert leads == ["U-267号潜艇", "云达不来梅女子足球队", "齐格弗里德·卡舍", "U-267号潜艇"]


@pytest.mark.parametrize("case", ["portrait photograph", "english page", "no facts", "facts of another shape"])
def test_without_room_or_facts_the_page_is_drawn_exactly_as_before(plugin, payload, monkeypatch, case):
    photographs(monkeypatch, plugin, (300, 400) if case == "portrait photograph" else (640, 320))
    page = dict(payload, language="en") if case == "english page" else dict(payload)
    extra = {"no facts": {"facts": [], "image_url": ""}, "facts of another shape": {"facts": "soon"}}.get(case, DYK)
    base = plugin._render_page((800, 480), dict(page), settings(), at_hour(10))
    image = plugin._render_page((800, 480), {**page, "did_you_know": extra}, settings(), at_hour(10))

    assert "did_you_know" not in image.info["daily_wiki_layout"]
    assert image.tobytes() == base.tobytes()


def test_a_fact_too_long_for_the_room_gives_way_to_one_that_fits_whole(plugin, payload, monkeypatch):
    # This photograph leaves two lines: the hour's fact needs more, a shorter one is shown whole.
    photographs(monkeypatch, plugin, (640, 460))
    short ={"question": "哪种袋子为西巴布亚所特有？", "answer": "诺肯袋", "pictured": False}
    facts = {"facts": [DYK["facts"][2], short, DYK["facts"][0]], "image_url": ""}
    audit = plugin._render_page((800, 480), {**payload, "did_you_know": facts}, settings(),
                                at_hour(9)).info["daily_wiki_layout"]

    shown = audit["did_you_know"]["facts"]
    assert [fact["text"] for fact in shown] == ["你知道吗？哪种袋子为西巴布亚所特有？答：诺肯袋"]
    assert shown[0]["shortened"] is False and len(shown[0]["lines"]) == 2


def test_when_no_fact_fits_whole_one_is_cut_at_a_clause_and_keeps_its_answer(plugin, payload, monkeypatch):
    # Room for three lines; the question whole would need four with its answer.
    photographs(monkeypatch, plugin, (640, 440))
    question ="哪种料理以将鸡肉印尼炒饭用薄煎蛋或煎蛋卷包裹的方式制成，其中一个称呼得自泰国热门海滩度假胜地芭堤雅？"
    facts = {"facts": [{"question": question, "answer": "蛋包印尼炒饭", "pictured": False}], "image_url": ""}
    audit = plugin._render_page((800, 480), {**payload, "did_you_know": facts}, settings(),
                                at_hour(9)).info["daily_wiki_layout"]

    fact = audit["did_you_know"]["facts"][0]
    assert fact["shortened"] is True and fact["question"] == question
    # Cut where a clause ends, marked with an ellipsis; the answer is never cut.
    assert fact["text"] == "你知道吗？哪种料理以将鸡肉印尼炒饭用薄煎蛋或煎蛋卷包裹的方式制成…答：蛋包印尼炒饭"
    # A question with no clause to cut at is not cut inside a word: the block stays off instead.
    unbroken = {"facts": [{"question": "哪" + "很长的问题" * 16 + "？", "answer": "答案", "pictured": False}], "image_url": ""}
    audit = plugin._render_page((800, 480), {**payload, "did_you_know": unbroken}, settings(),
                                at_hour(9)).info["daily_wiki_layout"]
    assert "did_you_know" not in audit


def test_a_second_fact_follows_when_the_room_holds_both_whole(plugin, payload, monkeypatch):
    # A panorama leaves room for two facts; only the first carries the 你知道吗？ lead-in.
    photographs(monkeypatch, plugin, (900, 300))
    audit = plugin._render_page((800, 480), {**payload, "did_you_know": DYK}, settings(),
                                at_hour(9)).info["daily_wiki_layout"]

    shown = audit["did_you_know"]["facts"]
    assert [fact["answer"] for fact in shown] == ["U-267号潜艇", "云达不来梅女子足球队"]
    assert shown[0]["text"].startswith("你知道吗？哪艘潜艇") and shown[1]["text"].startswith("日本女国脚")
    assert shown[0]["bounds"][3] <= shown[1]["bounds"][1]
    assert len(shown) <= swiss_renderer.DID_YOU_KNOW_FACTS


def test_the_pictured_fact_shows_the_blocks_picture_beside_its_lines(plugin, payload, monkeypatch):
    asked = photographs(monkeypatch, plugin, (900, 300))
    image = plugin._render_page((800, 480), {**payload, "did_you_know": DYK}, settings(), at_hour(11))
    audit = image.info["daily_wiki_layout"]

    fact = audit["did_you_know"]["facts"][0]
    assert fact["answer"] == "齐格弗里德·卡舍" and DYK_PICTURE_URL in asked
    left, top, right, bottom = fact["picture"]["bounds"]
    assert_inside((left, top, right, bottom), audit["did_you_know"]["bounds"])
    assert image.getpixel(((left + right) // 2, (top + bottom) // 2)) == DYK_PICTURE_COLOUR
    # Its own proportions (116 x 140), never stretched; the lines beside it stop short of it.
    assert abs((right - left) * 140 - (bottom - top) * 116) <= 140
    for line in fact["lines"]:
        if line["bounds"][1] < bottom:
            assert line["bounds"][2] <= left
    assert "".join(line["text"] for line in fact["lines"]) == fact["text"]
    # The other facts carry no picture, and the page's media audit does not count this one.
    assert audit["did_you_know"]["facts"][-1]["picture"] is None or len(audit["did_you_know"]["facts"]) == 1
    assert audit["media_requested"] == {"daily_image": True, "history_image": True}


def test_a_picture_that_cannot_load_leaves_the_fact_in_words(plugin, payload, monkeypatch):
    photographs(monkeypatch, plugin, (900, 300), dyk_picture=None)
    audit = plugin._render_page((800, 480), {**payload, "did_you_know": DYK}, settings(),
                                at_hour(11)).info["daily_wiki_layout"]

    fact = audit["did_you_know"]["facts"][0]
    assert fact["answer"] == "齐格弗里德·卡舍" and fact["picture"] is None and fact["shortened"] is False


def test_the_bulb_icon_is_a_solid_shape_like_the_almanacs():
    icon = swiss_renderer.almanac_icon("bulb", 18)

    assert icon.mode == "L" and icon.size == (22, 18)
    solid = sum(icon.histogram()[201:])
    assert 60 <= solid <= 0.6 * 22 * 18
    assert icon.getpixel((0, 0)) == 0 and icon.getpixel((21, 17)) == 0


@pytest.mark.parametrize("dimensions", [(640, 384), (480, 288), (1600, 960)])
def test_did_you_know_scales_with_the_page_and_never_breaks_it(plugin, payload, monkeypatch, dimensions):
    photographs(monkeypatch, plugin, (900, 300))
    image = plugin._render_page(dimensions, {**payload, "did_you_know": DYK}, settings(), at_hour(9))
    audit = image.info["daily_wiki_layout"]

    assert image.size == dimensions and audit["caption"]["complete"]
    if "did_you_know" in audit:
        assert_inside(audit["did_you_know"]["bounds"], audit["regions"]["daily_image_column"]["bounds"])


# --- Measurements kept while one page is laid out ------------------------------------------------

def layout_cases(payload):
    """Pages that take every path of the history fit: (payload, daily photograph size, history picture size)."""
    crowded = {**payload, "on_this_day": [{**event, "text": event["text"] * 3} for event in payload["on_this_day"]]}
    return {
        "plain": (dict(payload), (320, 240), (320, 240)),
        "long day": (october_tenth_payload(dict(payload)), (320, 240), (224, 300)),
        "almanac": ({**payload, "almanac": ALMANAC}, (320, 240), (320, 100)),
        "flags and facts": ({**payload, "almanac": PLACED_ALMANAC, "did_you_know": DYK}, (640, 320), (100, 320)),
        "cut history": (crowded, (320, 240), (320, 240)),
    }


def lay_out(monkeypatch, plugin, case, mode, dimensions=(800, 480)):
    case_payload, daily_size, history_size = case
    solid_flags(monkeypatch, plugin)

    def download(url, _target, _settings):
        if url == HISTORY_URL:
            return corner_marked_image(history_size)
        if url == DYK_PICTURE_URL:
            return Image.new("RGB", (116, 140), DYK_PICTURE_COLOUR)
        return Image.new("RGB", daily_size, (80, 120, 160))

    monkeypatch.setattr(plugin, "_download_image", download)
    return plugin._render_page(dimensions, dict(case_payload), settings(mode), at_hour(10))


@pytest.mark.parametrize("mode", ["day", "night"])
@pytest.mark.parametrize("name", ["plain", "long day", "almanac", "flags and facts", "cut history"])
@pytest.mark.parametrize("dimensions", [(800, 480), (640, 384)])
def test_kept_measurements_draw_the_same_pixels_as_measuring_every_time(plugin, payload, monkeypatch, mode, name,
                                                                         dimensions):
    case = layout_cases(payload)[name]
    kept = lay_out(monkeypatch, plugin, case, mode, dimensions)

    def glyph_height(self, text, font):
        box = self.draw.textbbox((0, 0), text or "Ag", font=font)
        return box[3] - box[1]

    # The page as it is laid out with nothing kept: every width and height measured each time it is
    # asked for, and the history thumbnail's size taken from a real ImageOps.contain.
    monkeypatch.setattr(swiss_renderer._Page, "width_of", swiss_renderer._Page.measured_width)
    monkeypatch.setattr(swiss_renderer._Page, "glyph_height", glyph_height)
    monkeypatch.setattr(swiss_renderer, "contained_size",
                        lambda size, box: swiss_renderer.ImageOps.contain(Image.new("L", size), box).size)
    measured = lay_out(monkeypatch, plugin, case, mode, dimensions)

    assert kept.size == measured.size == dimensions
    assert kept.tobytes() == measured.tobytes()
    assert kept.info["daily_wiki_layout"] == measured.info["daily_wiki_layout"]


def test_a_page_measures_each_text_once_however_often_the_fit_asks(plugin, payload, monkeypatch):
    asked, measured = [], []
    width_of, measured_width = swiss_renderer._Page.width_of, swiss_renderer._Page.measured_width
    monkeypatch.setattr(swiss_renderer._Page, "width_of",
                        lambda self, text, font: asked.append(text) or width_of(self, text, font))
    monkeypatch.setattr(swiss_renderer._Page, "measured_width",
                        lambda self, text, font: measured.append((font, text)) or measured_width(self, text, font))
    pages = []
    original = swiss_renderer._Page.__init__
    monkeypatch.setattr(swiss_renderer._Page, "__init__",
                        lambda self, *args: pages.append(self) or original(self, *args))

    lay_out(monkeypatch, plugin, layout_cases(payload)["long day"], "day")

    assert len(measured) == len(set(measured))  # no text is measured twice in one font
    assert len(measured) * 2 < len(asked)
    # Nothing measured outlives the page.
    assert pages[0].widths == {} and pages[0].glyph_heights == {}


def test_the_measurement_memo_starts_over_at_its_limit(plugin, payload, monkeypatch):
    case = layout_cases(payload)["long day"]
    whole = lay_out(monkeypatch, plugin, case, "day")
    monkeypatch.setattr(swiss_renderer, "MEASUREMENT_MEMO_LIMIT", 7)
    sizes = []
    width_of = swiss_renderer._Page.width_of
    monkeypatch.setattr(swiss_renderer._Page, "width_of",
                        lambda self, text, font: (width_of(self, text, font), sizes.append(len(self.widths)))[0])

    bounded = lay_out(monkeypatch, plugin, case, "day")

    assert max(sizes) <= 7
    assert bounded.tobytes() == whole.tobytes()


def test_contained_size_is_the_size_image_ops_contain_gives():
    boxes = [(92, 74), (76, 61), (64, 51), (115, 93), (58, 68), (1, 1), (7, 300), (300, 7)]
    sizes = [(width, height) for width in range(1, 64) for height in range(1, 64)]
    sizes += [(width, height) for width in (97, 224, 320, 640, 1023, 4000) for height in (1, 3, 100, 240, 300, 2999)]
    sizes += [(5, 0)]
    for box in boxes:
        for size in sizes:
            expected = swiss_renderer.ImageOps.contain(Image.new("L", size), box, method=Image.Resampling.NEAREST).size
            assert swiss_renderer.contained_size(size, box) == expected, (size, box)
    assert swiss_renderer.contained_size((10, 10), (5, 0)) == swiss_renderer.ImageOps.contain(
        Image.new("L", (10, 10)), (5, 0)).size


@pytest.mark.parametrize("mode", ["day", "night"])
def test_a_year_before_the_common_era_is_named_in_chinese(plugin, payload, mode):
    payload["on_this_day"][-1] = {"year": "-45", "text": "罗马共和国独裁官尤利乌斯·凯撒规定开始使用儒略历。"}

    audit = plugin._render_page((800, 480), payload, settings(mode), NOW).info["daily_wiki_layout"]

    row = audit["events"][-1]
    assert (row["year"], row["year_label"]["text"]) == ("-45", "前45")
    assert row["year_label"]["bounds"][2] <= row["lines"][0]["bounds"][0] - 9
