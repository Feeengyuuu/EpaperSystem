"""How 世界赔率榜 is laid out: the lead's race, each subject's busiest, and what a month changed."""

from datetime import datetime, timedelta

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageStat

from plugins.world_odds import backdrops, marks, render, sources, subjects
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

    def canvas(night, family=None, palette=None):
        canvases.append(Recorder(night, family))
        canvases[-1].palette.update(palette or {})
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
    # At night the figures are white and the bar beside each has its line's colour.
    tones = ["blue", "orange", "teal"] if mode == "day" else ["ink"] * 3
    assert [canvas.tone(text) for text in ("29%", "21%", "13%")] == tones and "Fifth" not in words
    assert {"比上周", "比去年", "新"} <= set(words)  # John McEntee has no last year
    assert canvas.tone("5") == ("down" if mode == "day" else "ink") and "概率 = 预测市场的成交价" in words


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


HOST = "https://polymarket-upload.s3.us-east-2.amazonaws.com/"


def _portrait(colour=(150, 90, 60), backdrop=(250, 200, 200)):
    """A head and shoulders on a backdrop that deepens downwards."""
    art = Image.linear_gradient("L").resize((200, 200)).convert("RGB")
    art = Image.blend(Image.new("RGB", art.size, backdrop), art, 0.3)
    draw = ImageDraw.Draw(art)
    draw.ellipse((60, 16, 140, 120), fill=colour)
    draw.rectangle((0, 150, 199, 199), fill=(20, 20, 60))
    return art


def _logo(colour=(220, 30, 30), ground=(255, 255, 255)):
    art = Image.new("RGB", (200, 200), ground)
    ImageDraw.Draw(art).rectangle((60, 60, 140, 140), fill=colour)
    return art


@pytest.mark.parametrize("mode", ["day", "night"])
def test_every_question_stands_on_a_ground_that_fills_its_box(drawn, mode):
    """With its picture or without one, no paper is left inside a box, to its very corners."""
    payload, boxes = _payload(), [render.LEAD_GROUND]
    boxes += [(left, top, right, bottom) for top, bottom in render.TILE_ROWS for left, right in render.TILE_COLUMNS]
    boxes += [(render.MOVERS_LEFT, top, 800, top + render.MOVER_PITCH - 1)
              for top in range(render.MOVER_TOP, render.MOVER_TOP + 5 * render.MOVER_PITCH, render.MOVER_PITCH)]
    assert boxes[-1][1] < 480 and boxes[-1][3] <= 480
    bare = drawn(payload, mode).image.copy()
    questions = [payload["lead"], *payload["tiles"], *payload["movers"]]
    for index, question in enumerate(questions):
        question["image"] = f"{HOST}{index}.png"
    noise = Image.merge("RGB", [Image.effect_noise((400, 200), 90)] * 3).convert("RGB")
    canvas = drawn(payload, mode, {question["image"]: noise for question in questions})
    paper = canvas.color("paper")
    for left, top, right, bottom in boxes:
        corners = [(left, top), (right - 1, top), (left, bottom - 1), (right - 1, bottom - 1)]
        assert all(bare.getpixel(corner) != paper for corner in corners), (left, top)
        assert canvas.image.crop((left, top, right, bottom)).tobytes() != bare.crop((left, top, right, bottom)).tobytes()


@pytest.mark.parametrize("art", [_portrait(), _logo((0, 0, 0)), _logo((250, 250, 250), (0, 0, 0)), Image.new("RGB", (300, 200), (0, 0, 0)),
                                 Image.new("RGB", (300, 200), (255, 255, 255)), Image.effect_noise((400, 220), 120).convert("RGB")])
@pytest.mark.parametrize("size", [(510, 236), (254, 93), (289, 75)])
def test_ink_reads_on_every_ground(art, size):
    from utils.ledger_page import DAY, NIGHT
    from utils.theme_utils import contrast_ratio

    for night, palette in ((False, DAY), (True, NIGHT)):
        ground = backdrops.backdrop([art], size, palette["blue"], night)
        assert ground.size == size
        mean = tuple(round(value) for value in ImageStat.Stat(ground).mean)
        worst = min(contrast_ratio(colour, palette["ink"]) for _count, colour in ground.getcolors(ground.width * ground.height))
        assert contrast_ratio(mean, palette["ink"]) > (13 if night else 9) and worst > (7 if night else 4.5), (night, mean, worst)


def test_night_colours_stay_solid_in_the_panels_six_inks():
    """A hue made mostly of black or dark blue dots breaks a thin line or a small figure up on a dark picture."""
    inks = Image.new("P", (1, 1))
    inks.putpalette([0, 0, 0, 0, 0, 255, 255, 255, 255, 255, 255, 0, 255, 0, 0, 0, 255, 0] + [0, 0, 0] * 250)
    for name, colour in render.ON_PICTURES[True].items():
        if name != "past":  # the gridlines, meant to stand back
            dots = Image.new("RGB", (60, 60), colour).quantize(palette=inks, dither=Image.Dither.FLOYDSTEINBERG).histogram()
            assert dots[0] + dots[1] < 0.3 * 3600, name
    assert set(render.RACE) | {colour for _icon, colour in render.KINDS.values()} <= set(render.ON_PICTURES[True])


def test_the_moves_and_chances_are_white_at_night_beside_their_coloured_arrows_and_lines(drawn):
    canvas = drawn(_payload(), "night")
    assert all(colour in ("ink", "muted") for _x, _y, text, colour in canvas.texts if text.endswith("%") or text.isdigit())
    assert (0, 255, 0) in set(canvas.image.get_flattened_data()) and (255, 0, 0) in set(canvas.image.get_flattened_data())


def test_a_portrait_keeps_its_whole_head_in_a_wide_box_and_its_backdrop_runs_on():
    ground = backdrops._filled(_portrait(), (289, 75))
    head = [(x, y) for y in range(75) for x in range(289) if max(abs(a - b) for a, b in zip(ground.getpixel((x, y)), (150, 90, 60))) < 12]
    rows, columns = {y for _x, y in head}, {x for x, _y in head}
    assert min(rows) > 0 and max(rows) < 74
    # Not stretched: 80 x 104 in the picture.
    assert (max(columns) - min(columns)) / (max(rows) - min(rows)) == pytest.approx(80 / 104, abs=0.06)
    assert ground.getpixel((0, 40)) == ground.getpixel((100, 40))


def test_a_mark_is_shown_whole_on_a_tint_of_its_own_colour():
    for picture in (_logo(), _logo((255, 255, 255), (0, 30, 220))):
        ground = backdrops.backdrop([picture], (254, 93), (0, 200, 0), False)
        tint = ground.getpixel((0, 0))
        box = ImageChops.difference(ground, Image.new("RGB", ground.size, tint)).getbbox()
        assert box[1] > 0 and box[3] < 93 and box[2] < 254 and abs((box[2] - box[0]) - (box[3] - box[1])) <= 2
        assert max(tint) - min(tint) >= 20 and tint[1] < max(tint)  # its own red or blue, not the subject's green
    grey = backdrops.backdrop([_logo((0, 0, 0))], (254, 93), (0, 200, 0), False).getpixel((0, 0))
    assert grey[1] == max(grey) > min(grey)


def test_a_round_seal_that_touches_its_edges_is_a_mark_and_a_photo_is_not():
    seal = Image.new("RGB", (300, 300), (255, 255, 255))
    ImageDraw.Draw(seal).ellipse((0, 0, 299, 299), outline=(220, 0, 20), width=18)
    assert backdrops.flat_ground(seal) == (255, 255, 255)
    assert backdrops.flat_ground(_portrait()) is None


def test_people_a_question_chooses_between_stand_side_by_side():
    """The two a tile names, the four of the lead; logos leave the box to the event's own picture."""
    event = _event("Who wins?", "政治", ("A", "B", "C", "D", "E"), (0.4, 0.3, 0.1, 0.1, 0.05), image=f"{HOST}event.png")
    images = {f"{HOST}event.png": _logo()}
    for index, outcome in enumerate(event["outcomes"]):
        outcome["image"] = f"{HOST}{index}.png"
        images[outcome["image"]] = _portrait((100 + index, 90, 60))
    faces = [images[outcome["image"]] for outcome in event["outcomes"]]
    assert render._pictures(images, event, 2) == faces[:2] and render._pictures(images, event, 4) == faces[:4]
    logos = {url: _logo() for url in images}
    assert render._pictures(logos, event, 2) == [logos[f"{HOST}event.png"]]
    del logos[f"{HOST}event.png"]
    assert render._pictures(logos, event, 2) == [logos[f"{HOST}0.png"]] and render._pictures({}, event, 2) == []


def test_a_long_lead_question_takes_two_lines(drawn):
    payload = _payload()
    payload["lead"]["title"] = "Will the Republican Party nominate somebody other than the sitting Vice President in 2028?"
    words = drawn(payload).words()
    first = next(index for index, text in enumerate(words) if text.startswith("Will the Republican"))
    assert " ".join(words[first:first + 2]) == payload["lead"]["title"]


# --- the marks -----------------------------------------------------------------------------------------------

def test_outcomes_are_told_by_kind():
    names = ("Yes", "no", "None", "October 28", "June 30, 2027", "Sept 3", "IA, KS", "IA", "Ohio", "IA, Ohio", "Google", "October")
    assert [marks.outcome_kind(name) for name in names] == [
        "yes", "no", "none", ("date", 28), ("date", 30), ("date", 3), ("states", ("IA", "KS")), ("states", ("IA",)), None, None, None, None]
    assert len(marks.US_STATES) == 50


@pytest.mark.parametrize("mode", ["day", "night"])
def test_an_outcome_without_a_picture_is_marked_without_a_plate(mode):
    colour = (0x1F, 0x6F, 0xEB)
    for name in ("Yes", "No", "None", "IA, KS", "June 30, 2027", "Acme", "特朗普"):
        canvas = Recorder(mode)
        paper = canvas.color("paper")
        marks.outcome_mark(canvas, name, None, 100, 100, 24, colour)
        box = canvas.image.convert("RGB").crop((100, 88, 125, 113))
        inked = sum(pixel != paper for pixel in box.get_flattened_data())
        assert inked > 20, name
        if marks.outcome_kind(name) in (None, "yes", "no", "none"):
            assert inked < 0.6 * box.width * box.height, name


def test_a_logo_has_no_plate_and_is_turned_where_the_page_would_swallow_it():
    def drawn_logo(art, mode):
        canvas = Recorder(mode)
        marks.outcome_mark(canvas, "OpenAI", art, 100, 100, 24, (0, 0, 0))
        box = canvas.image.convert("RGB").crop((100, 88, 124, 112))
        return canvas.color("paper"), box.getpixel((12, 12)), box.getpixel((12, 0)), drawn_corner(box)

    def drawn_corner(box):
        return box.getpixel((3, 3))

    wide = Image.new("RGB", (200, 200), (255, 255, 255))
    ImageDraw.Draw(wide).rectangle((10, 70, 190, 130), fill=(0, 0, 0))
    paper, middle, top, corner = drawn_logo(wide, "day")
    assert top == corner == paper and max(middle) < 40
    paper, middle, top, corner = drawn_logo(wide, "night")
    assert top == corner == paper and min(middle) > 215
    paper, middle, _top, _corner = drawn_logo(ImageChops.invert(wide), "day")
    assert max(middle) < 40
    blue = Image.new("RGB", (200, 200), (255, 255, 255))
    ImageDraw.Draw(blue).rectangle((10, 70, 190, 130), fill=(0, 0, 255))
    assert min(drawn_logo(blue, "night")[1]) > 90 and drawn_logo(blue, "day")[1] == (0, 0, 255)
    face = Recorder()
    marks.outcome_mark(face, "J.D. Vance", _portrait(), 100, 100, 24, (0, 0, 0))
    assert face.image.getpixel((112, 90)) != face.color("paper")


# --- what a question is about ----------------------------------------------------------------------------------

@pytest.mark.parametrize("title, kind, names", [
    ("Will there be at least 10000 measles cases in the U.S. in 2026?", "topic", ["virus"]),
    ("AI labs announce 2 Millennium solutions in 2026?", "topic", ["maths"]),
    ("Will Take-Two report between 30 million and 33 million GTA VI units sold before 2027?", "topic", ["game"]),
    ("Democratic Presidential Nominee 2028", "topic", ["democrat"]),
    ("Which movie has biggest opening week in 2026?", "topic", ["film"]),
    ("Which AI companies default before 2028?", "topic", ["default"]),
    ("Presidential Election Winner 2028", "topic", ["vote"]),
    ("Will Google have the best AI model at the end of December 2026?", "logo", ["provider-google"]),
    ("Tesla and SpaceX merger officially announced by February 28, 2027?", "logo", ["tsla", "spcx"]),
    ("Next Prime Minister of Serbia?", "flag", ["rs"]),
    ("Russia x Ukraine Ceasefire by...?", "flag", ["ru", "ua"]),
    ("Will the U.S. invade Iran before 2027?", "flag", ["ir", "us"]),
    ("Will China invade Taiwan by end of 2026?", "flag", ["cn", "tw"]),
    ("Putin out as President of Russia by...?", "flag", ["ru"]),
    ("US-Iran Final Nuclear Deal by…?", "topic", ["nuclear"])])
def test_a_question_is_told_by_its_subject(title, kind, names):
    found, marks_named = subjects.subject(title)
    assert (found, [name.rpartition("/")[2] for name in marks_named]) == (kind, names)


def test_a_question_no_word_of_which_is_known_has_no_subject():
    assert subjects.subject("Will Clavicular wear a Yarmulke in 2026?") is None and subjects.subject("") is None
    assert [subjects.outcome_subject(name) for name in ("Democratic", "Iran", "US", "Iran deal", "Jon Ossoff")] == [
        ("topic", ("democrat",)), ("flag", ("ir",)), ("flag", ("us",)), None, None]
    assert subjects.outcome_subject("Google")[0] == "logo"


def test_every_mark_a_question_can_have_is_bundled():
    for table, kind in ((subjects.PLAIN_TOPICS, "topic"), (subjects.EVENTS, "topic"), (subjects.PLACES, "flag"), (subjects.COMPANIES, "logo")):
        assert all(subjects.art(kind, name) is not None for _words, name in table)
    assert all(subjects.art("topic", name) for name in subjects.CATEGORY_TOPICS.values())
    assert set(subjects.CATEGORY_TOPICS) == set(render.KINDS) and subjects.art("topic", "gone") is None


@pytest.mark.parametrize("mode", ["day", "night"])
def test_every_question_and_outcome_in_the_lists_has_its_own_mark(monkeypatch, drawn, mode):
    questions, outcomes = [], []
    mark, outcome_mark = marks.question_mark, marks.outcome_mark
    monkeypatch.setattr(marks, "question_mark", lambda canvas, question, *args: (questions.append(question["title"]), mark(canvas, question, *args)))
    monkeypatch.setattr(marks, "outcome_mark", lambda canvas, name, *args: (outcomes.append(name), outcome_mark(canvas, name, *args)))
    payload = _payload()
    drawn(payload, mode)
    assert questions == [event["title"] for event in [*payload["tiles"], *payload["movers"]]]
    assert len(outcomes) == 4 + 4 * 2


@pytest.mark.parametrize("mode", ["day", "night"])
@pytest.mark.parametrize("title", ["Tesla and SpaceX merger by March?", "Russia x Ukraine Ceasefire by...?", "Measles in 2026?", "Will Clavicular wear a hat?"])
def test_a_questions_mark_stays_in_its_place(title, mode):
    for art in (None, _portrait(), _logo()):
        canvas = Recorder(mode)
        paper = Image.new("RGB", canvas.image.size, canvas.color("paper"))
        marks.question_mark(canvas, {"title": title}, art, 100, 100, 38, 46, "vote")
        box = ImageChops.difference(canvas.image.convert("RGB"), paper).getbbox()
        assert box[0] >= 100 and box[1] >= 77 and box[2] <= 139 and box[3] <= 124 and box[3] - box[1] >= 20


def test_a_films_poster_marks_it_and_a_deadline_keeps_its_year(drawn):
    payload, poster = _payload(), f"{HOST}poster.jpg"
    payload["tiles"][3] = _event("Which movie has biggest opening week in 2026?", "文娱", ("Avengers: Doomsday", "Dune"), (0.9, 0.1))
    payload["tiles"][3]["outcomes"][0].update(image=poster, poster=True)
    payload["tiles"][1] = _event("Iran leadership change by...?", "地缘", ("December 31, 2027", "June 30, 2027"), (0.3, 0.2))
    canvas = drawn(payload, images={poster: Image.new("RGB", (250, 370), (250, 0, 250))})
    colours = canvas.image.crop((256, 385, 285, 480)).getcolors(10000)
    assert next(count for count, colour in colours if colour == (250, 0, 250)) >= 200
    assert {"Dec 31, 2027", "June 30, 2027"} <= set(canvas.words())


def test_posters_are_looked_up_for_works_only_and_only_works_are_taken():
    film = _event("Which movie has biggest opening week in 2026?", "文娱", ("Avengers: Doomsday", "Lambda", "Third"), (0.8, 0.1, 0.1))
    film["outcomes"][1]["image"] = f"{HOST}has.png"
    assert sources.works_named([None, film, _event("Which AI companies default?", "科技", ("Lambda", "Nscale"))], 2) == ["Avengers: Doomsday"]
    thumb = "https://thumb.wikimedia.org/wikipedia/en/thumb/a/ab/P.jpg/250px-P.jpg"
    payload = {"query": {"redirects": [{"from": "Supergirl (film)", "to": "Supergirl (2026 film)"}], "pages": [
        {"title": "Supergirl", "description": "Fictional superheroine", "thumbnail": {"source": thumb}},
        {"title": "Supergirl (2026 film)", "description": "DC Studios film", "thumbnail": {"source": thumb + "?utm_source=x"}},
        {"title": "Dune", "description": "Hill of sand", "thumbnail": {"source": thumb}},
        {"title": "Heat", "description": "1995 film", "thumbnail": {"source": "https://example.com/p.jpg"}}]}}
    assert sources.normalize_covers(payload, ["Supergirl", "Dune", "Heat", "Unknown"]) == {"covers": {"Supergirl": thumb}}
    with pytest.raises(ValueError):
        sources.normalize_covers({"error": {}}, ["Dune"])
    assert sources.small_copy_url(thumb) is None and sources.small_copy_url(f"{HOST}a.png")


@pytest.mark.parametrize("late", [False, True])
def test_the_race_stands_on_the_headers_rule_clear_of_the_words(monkeypatch, late):
    words = []
    monkeypatch.setattr(subjects, "art", lambda *_args: Image.new("RGBA", (480, 100), (250, 0, 250, 255)))
    monkeypatch.setattr(render, "_reading_note", lambda *_args: "赔率更新延迟，截至 12.23 12:09" if late else "概率 = 预测市场的成交价")
    write = Recorder.write
    monkeypatch.setattr(Recorder, "write", lambda canvas, x, y, *args, **kwargs: words.append((x, y, write(canvas, x, y, *args, **kwargs))) or words[-1][2])
    monkeypatch.setattr(render, "LedgerCanvas", lambda night, family=None, palette=None: Recorder(night, family))
    for part in ("_lead", "_tiles", "_movers"):
        monkeypatch.setattr(render, part, lambda *_args: None)
    page = render.render_page((800, 480), _payload(), {}, NOW, {})
    race = [x for x in range(800) if page.getpixel((x, 30))[:3] == (250, 0, 250)]
    assert race and 300 < race[0] and race[-1] < 788 - max(width for x, _y, width in words if x == 788)
    column = [y for y in range(60) if page.getpixel((race[0] + 2, y))[:3] == (250, 0, 250)]
    assert column[0] >= 1 and column[-1] <= 52 and len(column) >= 40


def test_a_header_without_its_race_is_still_a_header(monkeypatch):
    art = subjects.art
    monkeypatch.setattr(subjects, "art", lambda kind, name: None if kind == "header" else art(kind, name))
    assert render.render_page((800, 480), _payload(), {}, NOW, {}).size == (800, 480)
