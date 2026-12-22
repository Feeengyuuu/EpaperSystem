"""How 世界赔率榜 is laid out: the lead's race, each subject's busiest, and what a month changed."""

from datetime import datetime, timedelta

import pytest
from PIL import Image, ImageDraw

from plugins.world_odds import marks, render, sources
from tests.ledger_recorder import Recorder

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=sources.PACIFIC)
DAY = 86400
END = int(NOW.timestamp()) - 3600


def _history(days, first, last, top=None):
    values = [first + (last - first) * index / days for index in range(days + 1)]
    if top is not None:
        values[days // 3] = top
    return [[END - (days - index) * DAY, value] for index, value in enumerate(values)]


def _event(title, category, names=("Yes", "No"), chances=(0.6, 0.4), token="t", **more):
    return {"id": title, "title": title, "category": category, "volume_24h": 8.2e5, "volume": 7.5e8, "open_interest": 1.3e7,
            "comments": 523, "ends": "2028-11-07", "image": None, "outcomes": [
                {"name": name, "chance": chance, "change": 0.03, "week": -0.05, "image": None, "token": f"{token}{index}"}
                for index, (name, chance) in enumerate(zip(names, chances))], **more}


def _payload():
    lead = _event("Republican Presidential Nominee 2028", "政治", ("J.D. Vance", "Marco Rubio", "Ron DeSantis", "John McEntee", "Fifth"),
                  (0.29, 0.21, 0.13, 0.08, 0.02))
    tiles = [_event(f"What will {word} do before the end of 2027?", word, token=word) for word in ("政治", "地缘", "科技", "文娱")]
    movers = [{"id": str(index), "event": str(index), "title": f"Will question {index} come true this year?", "category": category,
               "chance": 0.5, "month": month, "volume_24h": 5000, "image": None, "token": f"m{index}"}
              for index, (category, month) in enumerate((("科技", 0.4), ("健康", -0.3), ("航天", 0.2), ("文娱", -0.2), ("地缘", 0.1)))]
    histories = {"t0": _history(520, 0.5, 0.29, 0.6), "t1": _history(520, 0.1, 0.21), "t2": _history(400, 0.02, 0.13),
                 "t3": _history(40, 0.01, 0.08), "政治0": _history(30, 0.4, 0.6), "m0": _history(30, 0.1, 0.5)}
    return {"polymarket": {"fetched_at": (NOW - timedelta(minutes=20)).isoformat()}, "lead": lead, "tiles": tiles, "movers": movers,
            "histories": histories}


@pytest.fixture
def drawn(monkeypatch):
    """Renders a page and returns the canvas it was drawn on."""
    canvases = []

    def canvas(night, family=None):
        canvases.append(Recorder(night, family))
        return canvases[-1]

    monkeypatch.setattr(render, "LedgerCanvas", canvas)

    def draw(payload, mode="day", images=None):
        page = render.render_page((800, 480), payload, {"_inkypi_theme": {"mode": mode}}, NOW, images or {})
        assert page.size == (800, 480) and canvases[-1].reach <= 789
        return canvases[-1]
    return draw


@pytest.mark.parametrize("mode", ["day", "night"])
def test_the_lead_names_four_outcomes_with_their_odds_and_moves(drawn, mode):
    canvas = drawn(_payload(), mode)
    words = canvas.words()
    assert {"今日最热", "24 小时成交 $820K", "累计 $750.0M", "持仓 $13.0M", "523 条评论", "686 天后揭晓"} <= set(words)
    assert [canvas.tone(text) for text in ("29%", "21%", "13%")] == ["blue", "orange", "teal"] and "Fifth" not in words
    assert {"比上周", "比去年", "新"} <= set(words)  # John McEntee has no last year
    assert canvas.tone("5") == "down" and "概率 = 预测市场的成交价" in words


def test_the_race_dates_the_leaders_highest_day(drawn):
    assert "最高 60% · 2026年1月" in drawn(_payload()).words()
    payload = _payload()
    payload["histories"] = {"t0": _history(20, 0.2, 0.29, 0.44)}
    words = drawn(payload).words()
    assert any(text.startswith("最高 44% · 12/") for text in words) and "比去年" not in words and "比上月" not in words
    payload["histories"] = {"t0": _history(60, 0.2, 0.29)}
    assert "比上月" in drawn(payload).words()


@pytest.mark.parametrize("days", [2, 9, 40, 120, 400, 1500])
def test_the_dates_under_the_race_stand_inside_it_and_apart(days):
    dates = render._dates(END - days * DAY, END)
    assert 1 <= len(dates) <= 8
    assert all(END - days * DAY < stamp < END for stamp, _label in dates)
    left, _top, right, _bottom = render.PLOT
    places = [(right - left) * (stamp - END) / (days * DAY) for stamp, _label in dates]
    assert all(later - earlier > 30 for earlier, later in zip(places, places[1:]))


def test_yes_and_no_are_told_by_one_line(monkeypatch, drawn):
    lines = []
    monkeypatch.setattr(render, "_race", lambda _canvas, given: lines.extend(given))
    payload = _payload()
    payload["lead"] = _event("Will it happen?", "地缘")
    payload["histories"] = {"t0": _history(30, 0.4, 0.6), "t1": _history(30, 0.6, 0.4)}
    drawn(payload)
    assert len(lines[0]) == 31 and lines[1] == []


def test_a_newcomers_line_starts_after_its_first_week(monkeypatch, drawn):
    """A new outcome opens at a price nobody meant."""
    lines = []
    monkeypatch.setattr(render, "_race", lambda _canvas, given: lines.extend(given))
    drawn(_payload())
    assert [len(points) for points in lines] == [521, 521, 394, 34]


def test_a_tile_shows_its_question_two_outcomes_and_its_month(drawn):
    canvas = drawn(_payload())
    assert canvas.words().count("Yes") == 4 and "30天 40–60%" in canvas.words()
    chances = [colour for x, _y, text, colour in canvas.texts if text == "60%" and x > 100]
    assert sorted(chances) == sorted(render.KINDS[event["category"]][1] for event in _payload()["tiles"])
    long = _payload()
    long["tiles"][0]["outcomes"][0]["name"] = "Avengers: Doomsday"
    assert "Avengers: Doomsday" in drawn(long).words()


def test_the_movers_go_from_a_month_ago_to_now(drawn):
    canvas = drawn(_payload())
    words = canvas.words()
    assert "一个月来变化最大" in words and sum("come true" in text for text in words) >= 1
    assert canvas.tone("40") == "up" and canvas.tone("30") == "down"
    assert "10%" in words  # question 0 a month ago


@pytest.mark.parametrize("mode", ["day", "night"])
def test_a_page_with_nothing_yet_says_so(drawn, mode):
    words = drawn({"lead": None, "tiles": [], "movers": [], "histories": {}}, mode).words()
    assert "Polymarket 数据暂不可用" in words and "变化榜待下次更新" in words
    payload = {**_payload(), "histories": {}, "movers": []}
    assert "走势待下次更新" in drawn(payload, mode).words()


def test_figures_hours_old_say_since_when(drawn):
    payload = _payload()
    payload["polymarket"]["fetched_at"] = (NOW - timedelta(hours=7)).isoformat()
    assert "赔率更新延迟，截至 12.22 02:00" in drawn(payload).words()


def test_a_question_without_a_picture_shows_its_subjects_icon_once(monkeypatch, drawn):
    icons = []
    icon = Recorder.icon
    monkeypatch.setattr(Recorder, "icon", lambda self, name, *args: icons.append(name) or icon(self, name, *args))
    drawn({**_payload(), "movers": []})
    assert icons.count("cpu") == icons.count("star") == icons.count("world") == 1
    icons.clear()
    url = "https://polymarket-upload.s3.us-east-2.amazonaws.com/a.png"
    payload = {**_payload(), "movers": []}
    payload["tiles"][2]["image"] = url
    canvas = drawn(payload, images={url: Image.new("RGB", (80, 80), (250, 10, 200))})
    assert icons.count("cpu") == 1 and (250, 10, 200) in set(canvas.image.convert("RGB").get_flattened_data())


# --- the marks -----------------------------------------------------------------------------------------------

def test_outcomes_are_told_by_kind():
    names = ("Yes", "no", "None", "October 28", "June 30, 2027", "Sept 3", "IA, KS", "IA", "Ohio", "IA, Ohio", "Google", "October")
    assert [marks.outcome_kind(name) for name in names] == [
        "yes", "no", "none", ("date", 28), ("date", 30), ("date", 3), ("states", ("IA", "KS")), ("states", ("IA",)), None, None, None, None]
    assert len(marks.US_STATES) == 50


@pytest.mark.parametrize("mode", ["day", "night"])
def test_an_outcome_without_a_picture_is_marked_without_a_plate(mode):
    colour = (0x1F, 0x6F, 0xEB)
    for name in ("Yes", "No", "None", "IA, KS", "June 30, 2027", "Google", "特朗普"):
        canvas = Recorder(mode)
        paper = canvas.color("paper")
        marks.outcome_mark(canvas, name, None, 100, 100, 24, colour)
        box = canvas.image.convert("RGB").crop((100, 88, 125, 113))
        inked = sum(pixel != paper for pixel in box.get_flattened_data())
        assert inked > 20, name
        if marks.outcome_kind(name) in (None, "yes", "no", "none"):
            assert inked < 0.6 * box.width * box.height, name


def test_the_leads_picture_loses_its_flat_ground_but_a_photo_keeps_its_frame():
    seal = Image.new("RGB", (120, 120), (76, 105, 113))
    ImageDraw.Draw(seal).ellipse((10, 10, 110, 110), fill=(250, 60, 60))
    canvas = Recorder()
    assert marks.emblem(canvas, seal, (10, 10, 56, 56), 6)
    assert canvas.image.getpixel((11, 11)) == canvas.color("paper") and canvas.image.getpixel((33, 33)) == (250, 60, 60)
    canvas = Recorder()
    marks.emblem(canvas, Image.effect_noise((120, 120), 80).convert("RGB"), (10, 10, 56, 56), 6)
    assert canvas.image.getpixel((33, 11)) != canvas.color("paper")
