from datetime import datetime, timezone

from PIL import Image, ImageDraw
import pytest

from plugins.sports_dashboard import common
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from tests.test_sports_cs2_follow import cs_match


def test_live_cs2_keeps_visible_upcoming_heading_even_when_no_further_fixture_is_listed(monkeypatch):
    now = datetime(2026, 9, 6, 12, tzinfo=timezone.utc)
    card = SportsDashboard._parse_pandascore_cs2_card(
        [cs_match(now, status="running", offset=-1)], timezone.utc, now, {}
    )
    plugin = SportsDashboard({"id": "sports_dashboard"})
    monkeypatch.setattr(plugin, "_load_team_logo_for_render", lambda *args: None)
    original = ImageDraw.ImageDraw.text
    visible_text = []

    def record_text(draw, xy, text, *args, **kwargs):
        visible_text.append(str(text))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    with Image.new("RGB", (800, 480), "white") as canvas:
        plugin._draw_valve_esports_sidebar(canvas, 552, {"primary": card}, "PANDASCORE LIVE", now)
    assert "UPCOMING" in visible_text
    assert "RECENT" in visible_text
    assert "No further event matches" in visible_text


@pytest.mark.parametrize(
    "schedule_state,expected", [("fresh", "No further event matches"), ("unavailable", "Schedule unavailable")]
)
def test_empty_upcoming_uses_own_schedule_status_independent_of_discovery(monkeypatch, schedule_state, expected):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    text = []
    with Image.new("RGB", (800, 480), "white") as canvas:
        draw = ImageDraw.Draw(canvas)
        monkeypatch.setattr(draw, "text", lambda xy, value, **kwargs: text.append(value))
        plugin._draw_valve_esports_recent_rows(
            canvas,
            draw,
            552,
            248,
            282,
            [],
            {"auto_follow": True, "schedule_state": schedule_state, "source_state": "PANDASCORE CACHE PARTIAL"},
            "black",
            title="UPCOMING",
        )
    assert expected in text


@pytest.mark.parametrize("palette", [common.DAY_COLORS, common.DEEP_NIGHT_COLORS])
def test_upcoming_row_keeps_both_teams_without_repeating_event_branding(monkeypatch, palette):
    now = datetime(2026, 9, 6, 12, tzinfo=timezone.utc)
    live = cs_match(now, status="running", offset=-1, event="Current Cup")
    future = cs_match(now, match_id=502, offset=24, event="Current Cup")
    future["tournament"]["id"] = 23002
    future["tournament"]["image_url"] = "https://cdn-api.pandascore.co/future.png"
    future["opponents"][0]["opponent"]["image_url"] = "https://cdn-api.pandascore.co/left.png"
    future["opponents"][1]["opponent"]["image_url"] = "https://cdn-api.pandascore.co/right.png"
    colors = {
        future["tournament"]["image_url"]: (47, 170, 187),
        future["opponents"][0]["opponent"]["image_url"]: (255, 51, 119),
        future["opponents"][1]["opponent"]["image_url"]: (102, 170, 51),
    }
    logos = {url: Image.new("RGBA", (16, 16), color + (255,)) for url, color in colors.items()}
    card = SportsDashboard._parse_pandascore_cs2_card([live, future], timezone.utc, now, {})
    plugin = SportsDashboard({"id": "sports_dashboard"})
    monkeypatch.setattr(plugin, "_load_team_logo_for_render", lambda url, size: logos.get(url))
    captions = []
    original_caption = plugin._draw_cs2_event_caption
    def record_caption(draw, box, caption):
        captions.append((box, caption))
        return original_caption(draw, box, caption)
    monkeypatch.setattr(plugin, "_draw_cs2_event_caption", record_caption)
    token = common._ACTIVE_COLORS.set(palette)
    try:
        with Image.new("RGB", (800, 480), palette["paper"]) as canvas:
            plugin._draw_valve_esports_sidebar(canvas, 552, {"primary": card}, "PANDASCORE LIVE", now)
            with canvas.crop((570, 311, 787, 373)) as upcoming:
                pixels = {upcoming.getpixel((x, y)) for x in range(upcoming.width) for y in range(upcoming.height)}
                team_colors = [colors[entry['opponent']['image_url']] for entry in future['opponents']]
                assert all(color in pixels for color in team_colors), "Upcoming keeps both team logos"
                assert colors[future['tournament']['image_url']] not in pixels, "Event logo is already above"
                assert all(box[1] < 311 for box, caption in captions), "Event caption must appear only in the focus card"
    finally:
        common._ACTIVE_COLORS.reset(token)
        for logo in logos.values():
            logo.close()


def test_next_focus_match_is_not_repeated_in_upcoming_after_deserialization():
    now = datetime(2026, 9, 6, 12, tzinfo=timezone.utc)
    card = SportsDashboard._parse_pandascore_cs2_card([cs_match(now)], timezone.utc, now, {})
    card["main"] = dict(card["main"])
    assert SportsDashboard._valve_sidebar_secondary_sections(card) == [("UPCOMING", []), ("RECENT", [])]


@pytest.mark.parametrize("palette", [common.DAY_COLORS, common.DEEP_NIGHT_COLORS])
@pytest.mark.parametrize("schedule_state", ["fresh", "unavailable"])
def test_empty_cs2_schedule_makes_room_for_two_same_event_results(monkeypatch, palette, schedule_state):
    now = datetime(2026, 12, 20, 18, 24, tzinfo=timezone.utc)
    live = cs_match(now, status="running", offset=-0.25)
    results = [cs_match(now, match_id=i, status="finished", offset=-hours)
               for i, hours in [(502, 4), (503, 21), (504, 25)]]
    other = cs_match(now, match_id=505, status="finished", offset=-2, event="Another Cup")
    other["serie"]["id"] = 1002
    plugin = SportsDashboard({"id": "sports_dashboard"})
    card = plugin._parse_pandascore_cs2_card([live, other, *reversed(results)], timezone.utc, now, {})
    card["schedule_state"] = schedule_state
    drawn, texts = [], []
    original = plugin._draw_valve_esports_recent_row
    original_text = ImageDraw.ImageDraw.text

    def record_row(image, draw, x, width, y, event, accent):
        drawn.append((event["match_id"], y))
        return original(image, draw, x, width, y, event, accent)

    def record_text(draw, xy, text, *args, **kwargs):
        texts.append((text, draw.textbbox(xy, text, font=kwargs.get("font"))))
        return original_text(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(plugin, "_load_team_logo_for_render", lambda *_: None)
    monkeypatch.setattr(plugin, "_draw_valve_esports_recent_row", record_row)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    token = common._ACTIVE_COLORS.set(palette)
    try:
        with Image.new("RGB", (800, 480), palette["paper"]) as canvas:
            plugin._draw_valve_esports_sidebar(canvas, 552, {"primary": card}, "PANDASCORE LIVE", now)
    finally:
        common._ACTIVE_COLORS.reset(token)
    assert [match_id for match_id, _ in drawn] == ["502", "503"]
    boxes = dict(texts)
    message = "暂无后续对阵" if schedule_state == "fresh" else "赛程暂不可用"
    assert boxes["UPCOMING"][2] < boxes[message][0] < boxes[message][2] <= 786
    assert boxes[message][3] < boxes["RECENT"][1] < boxes["RECENT"][3] < drawn[0][1]
    assert drawn[0][1] + 50 < drawn[1][1] and drawn[1][1] + 50 < 480


def test_cs2_results_never_repeat_the_focus_and_give_way_to_the_next_fixture():
    now = datetime(2026, 12, 20, 18, 24, tzinfo=timezone.utc)
    rows = [cs_match(now, status="finished", offset=-i, match_id=500 + i) for i in (1, 2, 3)]
    card = SportsDashboard._parse_pandascore_cs2_card(rows, timezone.utc, now, {})
    card["main"] = dict(card["main"])
    assert SportsDashboard._valve_sidebar_secondary_sections(card) == [
        ("UPCOMING", []), ("RECENT", card["recent"][1:3]),
    ]
    card["upcoming"] = [{"match_id": "600"}]
    assert SportsDashboard._valve_sidebar_secondary_sections(card) == [
        ("UPCOMING", card["upcoming"]), ("RECENT", card["recent"][1:2]),
    ]


@pytest.mark.parametrize("palette", [common.DAY_COLORS, common.DEEP_NIGHT_COLORS])
def test_a_lone_cs2_result_uses_the_space_below_the_compact_schedule(monkeypatch, palette):
    now = datetime(2026, 12, 20, 18, 24, tzinfo=timezone.utc)
    live = cs_match(now, status="running", offset=-1)
    finished = cs_match(now, match_id=502, status="finished", offset=-4)
    finished["results"] = [{"team_id": 1, "score": 1}, {"team_id": 2, "score": 2}]
    plugin = SportsDashboard({"id": "sports_dashboard"})
    card = plugin._parse_pandascore_cs2_card([live, finished], timezone.utc, now, {})
    logos = []
    monkeypatch.setattr(plugin, "_draw_valve_team_icon", lambda im, draw, event, side, x, y, size:
                        logos.append((event["match_id"], side, y, size)))
    monkeypatch.setattr(plugin, "_load_team_logo_for_render", lambda *_: None)
    token = common._ACTIVE_COLORS.set(palette)
    try:
        with Image.new("RGB", (800, 480), palette["paper"]) as canvas:
            plugin._draw_valve_esports_sidebar(canvas, 552, {"primary": card}, "PANDASCORE LIVE", now)
    finally:
        common._ACTIVE_COLORS.reset(token)
    assert [side for match, side, top, size in logos
            if match == "502" and size >= 28 and 355 < top < top + size < 460] == ["a", "b"]


def test_other_event_cannot_replace_current_events_stale_schedule():
    now = datetime(2026, 9, 6, 12, tzinfo=timezone.utc)
    live = cs_match(now, status="running", offset=-1)
    stale = cs_match(now, match_id=502, offset=1)
    stale["_cs2_feed_fresh"] = False
    fresh = cs_match(now, match_id=503, offset=24, event="Next Cup")
    fresh["serie"]["id"] = 1002
    card = SportsDashboard._parse_pandascore_cs2_card([live, stale, fresh], timezone.utc, now, {})
    assert card["main"]["match_id"] == "501"
    assert SportsDashboard._valve_sidebar_secondary_sections(card)[0][1][0]["match_id"] == "502"


@pytest.mark.parametrize("with_stale_fixture", [False, True])
def test_failed_upcoming_feed_does_not_present_unavailable_schedule_as_fresh(monkeypatch, with_stale_fixture):
    now = datetime(2026, 9, 6, 12, tzinfo=timezone.utc)
    rows = [cs_match(now, status="running", offset=-1)]
    if with_stale_fixture:
        upcoming = cs_match(now, match_id=502)
        upcoming["_cs2_feed_fresh"] = False
        rows.append(upcoming)
    card = SportsDashboard._parse_pandascore_cs2_card(rows, timezone.utc, now, {})
    card["source_state"] = "PANDASCORE CACHE PARTIAL"
    plugin = SportsDashboard({"id": "sports_dashboard"})
    monkeypatch.setattr(plugin, "_load_team_logo_for_render", lambda *args: None)
    original = ImageDraw.ImageDraw.text
    visible_text = []

    def record_text(draw, xy, text, *args, **kwargs):
        visible_text.append(str(text))
        return original(draw, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
    with Image.new("RGB", (800, 480), "white") as canvas:
        plugin._draw_valve_esports_sidebar(canvas, 552, {"primary": card}, card["source_state"], now)
    assert ("STALE" if with_stale_fixture else "Schedule unavailable") in visible_text
    assert "No further event matches" not in visible_text
