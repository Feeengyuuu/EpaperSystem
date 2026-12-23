"""How the NASA page is laid out: the picture and its words at the left, space weather in plain Chinese at the right."""

from dataclasses import replace
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from plugins.apod import apod as apod_module
from plugins.apod import apod_page, picture_notes, weather_column
from tests import test_apod

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=timezone.utc)  # noon in the Bay
SKY = {"neos": {"count": 2, "objects": [{"name": "2025 UK9", "lunar": 3.2, "when": "2026-12-26T02:35:00+00:00"},
                                        {"name": "2026 UE2", "lunar": 1.42, "when": "2026-12-25T01:26:00+00:00", "size_m": 5}]},
       "planets": {"planets": [{"name": "木星", "when": "2026-12-24T09:00:00+00:00", "direction": "东南"},
                               {"name": "土星", "when": "2026-12-24T02:00:00+00:00", "direction": "南"}]}}
STORY = "一颗恒星爆炸后留下的气体外壳，红色是被激波点亮的氢。按理中心应剩下一颗中子星，天文学家至今没有找到它。"
LONG_CREDIT = ("DES/DOE/FNAL/DECam/CTIO/NOIRLab/NSF/AURA Image Processing: T.A. Rector (UAA/NOIRLab), "
               "R. Colombari & M. Zamani (NOIRLab)")


def _weather(rows=None, **changes):
    base = test_apod._page_weather()
    rows = rows if rows is not None else [
        {"time_tag": f"2026-12-{24 + (21 + 3 * index) // 24 - 1:02d}T{(21 + 3 * index) % 24:02d}:00:00Z", "kp": kp}
        for index, kp in enumerate((5.0, 4.33, 3.67, 2, 2, 2.33, 2.67, 3, 4, 4, 2.67, 1.67, 2, 2, 2.33, 2))]
    envelope = replace(base.kp.envelope, payload={**base.kp.envelope.payload, "forecast_48h": rows})
    return replace(base, kp=replace(base.kp, envelope=envelope), **changes)


@pytest.fixture
def drawn(monkeypatch):
    """Renders a page; returns it with every text drawn as (text, box)."""
    texts = []
    original = ImageDraw.ImageDraw.text

    def note(draw, xy, text, *args, **kwargs):
        if draw.im.size == apod_page.PAGE_SIZE:  # not the fonts' own scratch drawings
            texts.append((str(text), draw.textbbox(xy, text, font=kwargs.get("font"), anchor=kwargs.get("anchor"))))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", note)

    def draw(record=None, weather=None, sky=SKY, photo=None):
        texts.clear()
        record = record or test_apod._page_record()
        page = apod_page.render_apod_page(
            apod=record, title_zh=record.title_zh, translation_unavailable=record.title_zh is None,
            weather=weather or _weather(), source_image=photo or Image.new("RGB", (960, 640), (90, 40, 30)),
            rendered_at_utc=NOW, sky=sky)
        assert page.size == (800, 480) and page.mode == "RGB"
        return page, list(texts)
    return draw


def _words(texts):
    return [text for text, _box in texts]


def _apart(texts):
    """No text leaves the page, and no two overlap."""
    boxes = [box for _text, box in texts]
    assert all(box[0] >= 10 and box[1] >= 0 and box[2] <= 792 and box[3] <= 480 for box in boxes), texts
    for index, (text, one) in enumerate(texts):
        for other_text, other in texts[index + 1:]:
            across, down = min(one[2], other[2]) - max(one[0], other[0]), min(one[3], other[3]) - max(one[1], other[1])
            assert across <= 1 or down <= 1, (text, other_text)


# --- the picture and its words -------------------------------------------------------------------------------

def test_the_picture_fills_the_upper_left_to_its_edges_without_a_fade(drawn):
    page, _texts = drawn(photo=test_apod._quadrant_image((900, 600)))
    measured = apod_page.measure_apod_page(apod=test_apod._page_record(), title_zh="南冕座分子云与变色龙星团",
                                           translation_unavailable=False)
    left, top, right, bottom = measured.photo_rect
    assert (left, top, right) == (0, 0, 500) and measured.photo_size == (500, bottom)
    assert test_apod._photo_edge_pixels(page.crop(measured.photo_rect)) == test_apod._photo_edge_pixels(
        apod_page.fit_photo(test_apod._quadrant_image((900, 600)), measured.photo_size))
    assert all(page.getpixel(point) == (0, 0, 0) for point in ((500, 0), (0, bottom), (499, bottom), (500, 479)))


def test_the_caption_says_what_the_picture_is_and_what_it_shows(drawn):
    record = replace(test_apod._page_record(title_en="The Missing Corpse", title_zh="消失的残骸", copyright="Zdeněk Bardon"),
                     summary_zh=STORY)
    _page, texts = drawn(record)
    caption = apod_page.measure_apod_page(apod=record, title_zh=record.title_zh, translation_unavailable=False).caption
    assert caption.copy("kicker") == ("NASA 每日天文图 | 2026年7月22日",)
    assert caption.copy("title") == ("消失的残骸",) and caption.copy("original") == ("The Missing Corpse",)
    assert "".join(caption.copy("summary")) == STORY and caption.copy("credit") == ("图片：Zdeněk Bardon",)
    assert all(line.text in _words(texts) for line in caption.lines)
    _apart(texts)
    # Without the story the picture is taller; the page needs neither it nor a credit.
    plain = apod_page.measure_apod_page(apod=replace(record, summary_zh=None, copyright=None), title_zh="消失的残骸",
                                        translation_unavailable=False)
    assert plain.photo_size[1] > caption.top + 50 and plain.caption.copy("credit") == ()


def test_long_copy_stays_on_the_page_and_the_story_gives_way(drawn):
    title = "NGC 1055 Near M77: Dusty Tidal Tails, Interacting Spiral Galaxies and the Faint Integrated Flux Nebula over Cetus"
    record = replace(test_apod._page_record(title_en=title, title_zh="鲸鱼座 NGC 1055 与 M77：尘埃潮汐尾、相互作用的旋涡星系和暗淡的银河卷云",
                                            copyright=LONG_CREDIT), summary_zh=STORY * 2)
    _page, texts = drawn(record)
    caption = apod_page.measure_apod_page(apod=record, title_zh=record.title_zh, translation_unavailable=False).caption
    assert caption.top >= 480 - apod_page.CAPTION_MAX_HEIGHT and caption.lines[-1].y < 480 - 10
    assert " ".join(caption.copy("original")) == title and " ".join(caption.copy("credit")) == f"图片：{LONG_CREDIT}"
    assert caption.copy("summary") == ()
    _apart(texts)
    endless = replace(record, copyright="Observatory team " * 60)
    assert apod_page.measure_apod_page(apod=endless, title_zh=None, translation_unavailable=True).caption.copy("credit")[-1].endswith("…")


def test_the_english_title_leads_without_a_translation_and_an_endless_one_is_refused():
    record = test_apod._page_record(title_zh=None)
    caption = apod_page.measure_apod_page(apod=record, title_zh=None, translation_unavailable=True).caption
    assert " ".join(caption.copy("title")) == record.title_en and caption.copy("original") == ()
    with pytest.raises(apod_page.ApodTranslationLayoutError):
        apod_page.measure_apod_page(apod=record, title_zh="很长的标题" * 20, translation_unavailable=False)
    with pytest.raises(ValueError):
        apod_page.measure_apod_page(apod=record, title_zh=None, translation_unavailable=True, dimensions=(640, 400))


@pytest.mark.parametrize("reason", ["video", "current_media_unavailable"])
def test_a_stand_in_and_a_fallback_say_so_over_the_title(reason):
    def kicker(record):
        return apod_page.measure_apod_page(apod=record, title_zh="标题", translation_unavailable=False).caption.copy("kicker")[0]

    record = replace(test_apod._page_record(), date="2026-11-28", stand_in=True, warning=apod_module.STAND_IN_WARNINGS[reason])
    assert kicker(record) == apod_module.STAND_IN_WARNINGS[reason].replace("·", "|") + " | 2026年11月28日"
    assert kicker(replace(record, stand_in=False, warning="LATEST AVAILABLE · APOD 2026-11-28")) == "最近一张 | APOD | 2026年11月28日"
    assert kicker(replace(record, stand_in=False, warning=None, video_still=True)) == "NASA 每日天文视频的截帧 | 2026年11月28日"


# --- space weather -------------------------------------------------------------------------------------------

def test_the_column_tells_the_day_in_words(drawn):
    weather = _weather(
        current_kp={"value": 3.67}, current_scales={"g": 0, "r": 0, "s": 0}, solar_wind={"speed_km_s": 434.0},
        magnetic_field={"bz_nt": 15.0}, xray={"peak_class": "M1.7"}, flare_probabilities={"x": [5, 5, 5]}, donki_event=None,
        alert={"kind": "WARNING", "headline": "Geomagnetic K-index of 5 expected", "valid_until": "2026-12-24T09:00:00Z"})
    _page, texts = drawn(weather=weather)
    assert {"地磁活跃", "Kp 3.7", "湾区看不到极光", "极光最南到阿拉斯加、加拿大", "预警：预计 Kp 将达 5，弱磁暴", "有效到明天 01:00",
            "未来 48 小时地磁", "最高 5  今天13时", "今天", "明天", "434 km/s", "+15 nT", "向北，较安稳", "M1.7", "大耀斑机会 5%", "正常",
            "太阳辐射正常", "小行星 2026 UE2", "1.4 倍月球距离  明天 17:26  约 5 米", "木星", "东南 1时", "土星", "南 18时"} <= set(_words(texts))
    _apart(texts)


def test_a_great_storm_and_a_silent_day_both_keep_their_places(drawn):
    storm = _weather(
        rows=[{"time_tag": f"2026-12-24T{hour:02d}:00:00Z", "kp": 9 - hour / 9} for hour in range(0, 24, 3)],
        current_kp={"value": 8.33}, current_scales={"g": 4, "r": 3, "s": 2}, solar_wind={"speed_km_s": 1284},
        magnetic_field={"bz_nt": -27.55}, xray={"peak_class": "X28.0"}, flare_probabilities={"x": [75]},
        alert={"kind": "WARNING", "headline": "Geomagnetic K-index of 8, 9- or greater expected", "valid_until": "2026-12-24T09:00:00Z"})
    _page, texts = drawn(weather=storm)
    assert {"严重磁暴", "湾区有机会看到极光", "−28 nT", "向南，易起磁暴", "R3 强烈中断", "辐射风暴 S2", "大耀斑机会 75%"} <= set(_words(texts))
    _apart(texts)
    silent = _weather(rows=[], current_kp={"value": None}, current_scales={}, solar_wind={}, magnetic_field={}, xray={},
                      flare_probabilities={}, probabilities={}, alert=None, donki_event=None, alert_state="unavailable",
                      oldest_core_observed_at_utc=None)
    _page, texts = drawn(weather=silent, sky=None)
    assert {"暂无读数", "NOAA 告警暂时读不到", "预报暂时读不到", "NOAA 数据暂时读不到"} <= set(_words(texts))
    _apart(texts)


def test_nothing_out_means_no_alert_row(drawn):
    _page, texts = drawn(weather=_weather(alert=None, donki_event=None, alert_state="confirmed_empty"))
    assert not any("告警" in text or "警报" in text for text in _words(texts))


@pytest.mark.parametrize("kp, word, bay", [(0, "地磁平静", False), (3.33, "小幅扰动", False), (3.67, "地磁活跃", False),
                                           (4.67, "弱磁暴", False), (7, "强磁暴", False), (7.67, "严重磁暴", True), (9, "极端磁暴", True)])
def test_kp_levels_are_noaas(kp, word, bay):
    assert weather_column.level_facts(kp)[0] == word
    assert ("有机会" in weather_column.aurora_copy(kp)[0]) is bay


@pytest.mark.parametrize("headline, copy", [
    ("Geomagnetic K-index of 4", "Kp 已达 4，地磁活跃"),
    ("Geomagnetic K-index of 6 expected", "预计 Kp 将达 6，中等磁暴"),
    ("Geomagnetic Storm Category G2 Predicted", "预计有 G2 级中等磁暴"),
    ("Electron 2MeV Integral Flux exceeded 1,000pfu", "高能电子偏多，卫星易受干扰"),
    ("X-ray Flux exceeded M5", "太阳爆发 M5 级以上耀斑"),
    ("Type II Radio Emission", "太阳射电爆发，可能抛出日冕物质"),
    ("Something new", "Something new")])
def test_noaas_headlines_are_read_in_chinese(headline, copy):
    assert weather_column.headline_copy(headline) == copy


def test_nasas_event_stands_in_for_an_alert():
    now = weather_column.local(NOW)

    def copy(**event):
        return weather_column.alert_copy(SimpleNamespace(alert=None, donki_event=event, alert_state="confirmed_empty"), now)

    assert copy(kind="CME", predicted_arrival_utc="2026-12-25T12:50:00Z") == ("日冕物质正飞向地球", "预计周五 04:50 到达")
    assert copy(kind="FLR", class_type="M5.1") == ("太阳爆发 M5.1 级耀斑", "")
    assert copy(kind="CME") == ("NASA 记录到 CME", "")


def test_every_drawing_the_column_names_is_there():
    names = {facts[1] for facts in weather_column.LEVELS.values()} | {"warning", "wind", "field", "flare", "radio", "asteroid", "telescope"}
    assert all(weather_column._picture("art", name, 34).size[1] <= 34 for name in names)
    assert all(weather_column._picture("sky_icons", name, 20) for name in [*weather_column.PLANET_ICONS.values(), "earth", "moon"])


# --- the notes on the picture --------------------------------------------------------------------------------

def _ask(reply, calls):
    def ask(key, **request):
        calls.append((key, request))
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(text=json.dumps(reply, ensure_ascii=False), model="claude-test", usage={})
    return ask


def test_the_notes_are_asked_for_once_a_picture(tmp_path):
    record, calls = test_apod._page_record(), []
    ask = _ask({"title": "消失的残骸", "summary": STORY}, calls)
    first = picture_notes.picture_notes(tmp_path, record, "key", ask=ask)
    again = picture_notes.picture_notes(tmp_path, record, "", ask=ask)
    assert (first.title, first.summary, first.cached, again.summary, again.cached) == ("消失的残骸", STORY, False, STORY, True)
    assert len(calls) == 1 and record.explanation in calls[0][1]["prompt"] and calls[0][0] == "key"
    # Another explanation under the same title is another picture.
    assert picture_notes.cached_notes(tmp_path, replace(record, explanation="Corrected.")) is None


@pytest.mark.parametrize("reply", [RuntimeError("HTTP 400 key=secret"), {"title": "English", "summary": STORY},
                                   {"title": "标题", "summary": "短"}, {"title": "标题", "summary": STORY * 3}, ["标题"]])
def test_unusable_notes_leave_the_page_without_them(tmp_path, reply):
    record, calls = test_apod._page_record(), []
    assert picture_notes.picture_notes(tmp_path, record, "key", ask=_ask(reply, calls)) is None
    assert len(calls) == 1 and list(tmp_path.iterdir()) == []


def test_no_key_no_words_and_no_time_ask_nothing(tmp_path):
    record, calls = test_apod._page_record(), []
    ask = _ask({"title": "标题", "summary": STORY}, calls)
    short = SimpleNamespace(raise_if_cancelled=lambda: None, remaining_seconds=lambda: 15)
    assert picture_notes.picture_notes(tmp_path, record, "", ask=ask) is None
    assert picture_notes.picture_notes(tmp_path, replace(record, explanation=" "), "key", ask=ask) is None
    assert picture_notes.picture_notes(tmp_path, record, "key", short, ask=ask) is None and calls == []


def test_a_prepared_record_carries_the_notes_and_needs_no_translator(tmp_path, monkeypatch):
    monkeypatch.setattr(apod_module, "picture_notes", lambda *_args: picture_notes.PictureNotes("消失的残骸", STORY))
    monkeypatch.setattr(apod_module, "_translate_title", lambda **_kwargs: pytest.fail("asked for a translation"))
    plugin = apod_module.Apod({"id": "apod"})
    record, unavailable, measured = plugin._prepare_record(
        test_apod._page_record(title_zh=None), paths=SimpleNamespace(cache=tmp_path), device_config=None, context=None)
    assert (record.title_zh, record.summary_zh, record.translation_state, unavailable) == ("消失的残骸", STORY, "live", False)
    assert "".join(measured.caption.copy("summary")) == STORY
    assert "summary_zh" not in apod_module._record_document(record)
