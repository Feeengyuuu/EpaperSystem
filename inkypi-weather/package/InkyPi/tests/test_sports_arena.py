"""One sport per actual display in the Sports Dashboard top-left region."""

from datetime import datetime, timedelta, timezone
import hashlib
import json

from PIL import Image, ImageChops
import pytest

from plugins.base_plugin.render_provenance import SourceProvenance
from plugins.outside_now import outside_now, player_photos, render, sources
from plugins.outside_now.outside_now import OutsideNow
from plugins.sports_dashboard import arena, arena_render, display_rotation as rotation
from plugins.sports_dashboard.common import DAY_COLORS, DEEP_NIGHT_COLORS, _ACTIVE_COLORS
from plugins.sports_dashboard.isolated_refresh import _WorkerDeviceConfig
from plugins.sports_dashboard.scorebug_kit import _kit_result_ink
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded
from utils.page_canvas import PageCanvas


NOW = datetime(2026, 12, 13, 12, tzinfo=sources.PACIFIC)
SIZE = (556, 208)


def _match(number=1, **fields):
    return {"id": f"100008:{number}", "home": "主队", "away": "客队", "home_score": 108, "away_score": 115,
            "state": "finished", "desc": "常规赛第13轮", "start": (NOW - timedelta(hours=number)).isoformat(),
            **fields}


def _model(key="cba", **fields):
    matches = [_match(i, home=f"主队{i}", away=f"客队{i}") for i in range(2, 6)]
    return {"matches": sources.competition_matches(key, [_match(**fields), *matches], NOW),
            "heads": {}, "details": {}}


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("OUTSIDE_NOW_CACHE_DIR", str(tmp_path / "outside"))
    monkeypatch.setattr(sources, "fetch_heads", lambda *_: {"heads": {}})
    monkeypatch.setattr(sources, "fetch_match_details", lambda *_: {"details": {}})
    monkeypatch.setattr(sources, "_get", lambda *_a, **_kw: pytest.fail("unexpected request"))
    return SportsDashboard({"id": "sports_dashboard"})


def _display(plugin, previous="PL"):
    stamp = datetime.now(timezone.utc) - timedelta(minutes=5)
    journal = {}
    for region, key in zip(rotation.REGIONS, (previous, "NBA", "CS")):
        journal = rotation.with_render(journal, region, stamp, [key], recorded_at=stamp)
    plugin._write_json_file(plugin._display_rotation_state_path(), journal)
    return {rotation.RECENT_DISPLAYS_SETTING: [(stamp + timedelta(minutes=2)).isoformat()]}


def test_rotation_waits_for_an_actual_complete_display_and_reuses_the_outside_feed(plugin, monkeypatch):
    calls = []

    def fetch(column, now, context):
        calls.append(sources.COMPETITIONS[column][0])
        return {"matches": [_match()]}

    monkeypatch.setattr(sources, "fetch_matches", fetch)
    assert arena.try_panel(plugin, {}, SIZE, NOW) is None
    settings = _display(plugin)
    for index, key in enumerate(arena.SPORTS):
        stamp = NOW + timedelta(seconds=5 * index)
        panel, provenance, label, _ = arena.try_panel(plugin, settings, SIZE, stamp)
        assert provenance is SourceProvenance.LIVE and key.upper() in label
        panel.close()
        assert calls == list(arena.SPORTS[:index + 1])
        # A redraw from cache and repeated background renders stay on this sport.
        cached = {**settings, "_theme_render_only": True, "forceRefresh": True}
        panel, provenance, label, _ = arena.try_panel(plugin, cached, SIZE, stamp)
        assert provenance is SourceProvenance.FRESH_CACHE and key.upper() in label
        panel.close()
        for region in ("lower", "esports"):
            plugin._record_region_choice(region, stamp, ["other"], settings)
        settings[rotation.RECENT_DISPLAYS_SETTING].insert(0, datetime.now(timezone.utc).isoformat())
        assert plugin._region_recent_shown(settings, "football")[0] == (key.upper(),)
    assert arena.try_panel(plugin, settings, SIZE, NOW) is None
    assert calls == ["cba", "wtt", "bwf", "snooker"]
    # The existing window plugin reads these exact same cache entries.
    source = OutsideNow({"id": "outside_now"})
    load, _ = source._loader({}, NOW, allow_network=False, context=arena.task_context_or_default())
    for column, (key, _) in sources.COMPETITIONS.items():
        assert source._match_feed(load, NOW, column, key)["state"] == "fresh_cache"


def test_empty_faulty_and_stale_feeds_do_not_block_the_next_usable_sport(plugin, monkeypatch):
    calls = []
    settings = _display(plugin)

    def fetch(column, now, context):
        key = sources.COMPETITIONS[column][0]
        calls.append(key)
        if key == "cba":
            raise OSError("offline")
        if key == "wtt":
            return {"matches": []}
        return {"matches": [_match()]}

    monkeypatch.setattr(sources, "fetch_matches", fetch)
    panel, _, label, _ = arena.try_panel(plugin, settings, SIZE, NOW)
    panel.close()
    assert "BWF" in label and calls == ["cba", "wtt", "bwf"]
    cached = {**settings, "cached_render_only": True}
    assert arena.try_panel(plugin, cached, SIZE, NOW + timedelta(minutes=5)) is None
    assert len(calls) == 3


def test_all_feeds_unavailable_returns_to_the_original_football_route(plugin, monkeypatch):
    calls = []

    def fetch(column, *_):
        calls.append(sources.COMPETITIONS[column][0])
        return {"matches": [{"id": [], "home": "甲", "away": "乙", "start": NOW.isoformat()}]}

    monkeypatch.setattr(sources, "fetch_matches", fetch)
    monkeypatch.setattr(plugin, "_render_club_football_slot", lambda *_: (None, None, "club"))
    result = plugin._render_selected_football_panel(_display(plugin), {}, SIZE, NOW.tzinfo, 3, NOW)
    assert result[2] == "club" and tuple(calls) == arena.SPORTS


@pytest.mark.parametrize("mode", ["club", "auto", "worldcup", "csl"])
def test_disabled_rotation_and_pinned_football_do_not_open_a_new_feed(plugin, monkeypatch, mode):
    settings = {**_display(plugin), "footballPanelMode": mode, "arenaRotationEnabled": mode != "club"}
    monkeypatch.setattr(OutsideNow, "competition_panel", lambda *a, **kw: pytest.fail("should stay on football"))
    monkeypatch.setattr(plugin, "_worldcup_schedule_summary",
                        lambda *_: {"first_start": NOW - timedelta(days=1), "final_start": NOW + timedelta(days=3)})
    monkeypatch.setattr(plugin, "_render_csl_slot", lambda *_: (None, None, "csl"))
    monkeypatch.setattr(plugin, "_render_club_football_slot", lambda *_: (None, None, "club"))
    monkeypatch.setattr(plugin, "_render_worldcup_slot", lambda *_: (None, None, "worldcup", None))
    result = plugin._render_selected_football_panel(settings, {}, SIZE, NOW.tzinfo, 3, NOW)
    assert result[2] == ("worldcup" if mode == "auto" else mode)


def test_cba_requests_feature_and_visible_results_and_only_the_top_left_changes(plugin, monkeypatch):
    settings = {**_display(plugin), "footballPanelMode": "auto", "worldCupTopHeight": 208, "worldCupLeftWidth": 556}
    wanted = []
    monkeypatch.setattr(plugin, "_worldcup_schedule_summary", lambda *_: None)
    monkeypatch.setattr(plugin, "_load_club_route_summary", lambda *_: pytest.fail("unneeded league request"))
    games = [_future(1, 1), _future(2, 2), _future(3, 3), _match(4), _match(5)]
    monkeypatch.setattr(sources, "fetch_matches", lambda *_: {"matches": games})
    monkeypatch.setattr(sources, "fetch_match_details", lambda matches, ctx: wanted.extend(matches) or {"details": {}})
    device = _WorkerDeviceConfig({"timezone": "America/Los_Angeles", "resolution": [800, 480]})
    with Image.new("RGB", (800, 480), (27, 19, 47)) as base:
        page, provenance = plugin.render_isolated_region(settings, device, region="football", now=NOW, base_image=base)
        with page:
            assert ImageChops.difference(page, base).getbbox() == (0, 0, 556, 212)  # includes the separator
            assert wanted == [["100008:1", True], ["100008:4", False]]
            assert provenance is SourceProvenance.LIVE


def _flag(code):
    return f"https://sports3.gtimg.com/nationalFlag/{code}.png/0"


def test_official_photos_require_sport_name_and_flag_and_preserve_doubles_order():
    left = {"competition": "wtt", "home": "雨果", "home_badge": _flag(16)}
    wrong_team = {**left, "home_badge": _flag(26)}
    wrong_sport = {**left, "competition": "snooker"}
    assert not player_photos.for_matches([wrong_sport])
    assert not player_photos.for_matches([left, wrong_team])
    assert not player_photos.for_matches([wrong_team, left])
    assert not player_photos.for_matches([{**left, "home": "雨果二世"}])
    OutsideNow._fill_match_extras(lambda *_a, **_kw: pytest.fail("must not guess a namesake"),
                                  {"heads": {}}, [wrong_team], roster=player_photos.PLAYERS["wtt"])
    pair = {"competition": "bwf", "home": "冯彦哲/黄东萍", "home_badge": _flag(26)}
    urls = player_photos.for_matches([pair])
    assert [url.rsplit("/", 1)[1] for url in urls.values()] == ["65267.png", "89426.png"]
    with Image.new("RGB", (15, 15), "red") as img:
        images = {urls["黄东萍"]: img, pair["home_badge"]: img}
        art, portraits = render.side_art(pair, "home", {"heads": urls}, images, (0, 0, 0))
        assert len(art) == 1 and not portraits


def test_cba_result_keeps_both_team_marks_and_adds_the_scoring_leaders(plugin, monkeypatch):
    match = _match(2, home_badge="team1", away_badge="team2", home="南京同曦宙光", away="上海久事")
    rows = sources.competition_matches("cba", [_future(1, 1), match], NOW)
    scorers = {"home": {"name": "郭昊文", "points": 16, "icon": "player1"},
               "away": {"name": "李添荣", "points": 22, "icon": "player2"}}
    model = {"matches": rows, "heads": {}, "details": {match["id"]: {"scorers": scorers}}}
    seen = []
    original = render.portrait

    def track(picture, side):
        seen.append(picture.getpixel((0, 0)))
        return original(picture, side)

    monkeypatch.setattr(render, "portrait", track)
    with Image.new("RGB", (36, 36), "red") as red, Image.new("RGB", (36, 36), "blue") as blue:
        pictures = {"player1": red, "player2": blue, "team1": blue, "team2": red}
        with arena_render.render_panel(plugin, SIZE, model, NOW, pictures, NOW) as panel:
            assert seen == [(255, 0, 0), (0, 0, 255)]
            with panel.crop((280, 0, 350, 208)) as home, panel.crop((486, 0, 556, 208)) as away:
                assert (0, 0, 255) in home.get_flattened_data()
                assert (255, 0, 0) in away.get_flattened_data()


def test_athletes_come_from_visible_matches_only_and_survive_cache_only_redraws(plugin, monkeypatch):
    settings = _display(plugin, previous="CBA")
    matches = [
        _match(1, home="雨果", away="户上隼辅", home_badge=_flag(16), away_badge=_flag(18)),
        _match(2, home="王艺迪", away="孙颖莎", home_badge=_flag(26), away_badge=_flag(26)),
        _match(3, home="雨果", away="新选手", home_badge=_flag(16), away_badge=_flag(18)),
        _match(4, home="王艺迪", away="雨果", home_badge=_flag(26), away_badge=_flag(16)),
        *[_match(i, home=f"屏外选手{i}") for i in range(5, 9)],
    ]
    monkeypatch.setattr(sources, "fetch_matches", lambda *_: {"matches": matches})
    wiki, pictures = [], []

    def download(urls, _cache_dir, *, safe_url, cached_only, **options):
        for url in urls:
            assert safe_url(url) == url
            if "worldtabletennis.com" in url:
                assert options["keep_alpha"]
                assert not safe_url(url + "?other")
                assert not safe_url(url.replace("worldtabletennis.com", "example.org"))
                pictures.append((url, cached_only))
        return {}

    monkeypatch.setattr(sources, "fetch_heads", lambda wanted, _: wiki.append(wanted) or {"heads": {}})
    monkeypatch.setattr(outside_now, "load_thumbnails", download)
    for cached in (False, True):
        panel, *_ = arena.try_panel(plugin, {**settings, "cached_render_only": cached}, SIZE, NOW)
        panel.close()
        urls = [u for u, only in pictures if only == cached]
        assert len(urls) == len(set(urls)) == 4
        assert {url.rsplit("/", 1)[1].split("_")[0] for url in urls} == {"115641", "133694", "124110", "131163"}
    assert wiki == [{"新选手": "wtt"}]


@pytest.mark.parametrize("competition, home, away, count", [
    ("wtt", "王艺迪", "孙颖莎", 2),
    ("snooker", "张安达", "张家玮", 2),
    ("bwf", "冯彦哲/黄东萍", "吉凯尔/德尔吕", 4),
])
def test_schedule_has_its_own_portraits_without_needing_flags(plugin, monkeypatch, competition, home, away, count):
    result = _match(2, home=home, away=away, home_score=2, away_score=0)
    rows = sources.competition_matches(competition, [_match(1), result], NOW)
    players = sources.head_requests(rows[1:])
    model = {"matches": rows, "heads": {key: key for key in players}, "details": {}}
    layout = arena_render.panel_layout(SIZE, rows)
    used = []
    place = render.place_art

    def record(canvas, arts, x, y, **kw):
        w = place(canvas, arts, x, y, **kw)
        if x > layout.split and arts:
            used.extend(a.width for a in arts)
        return w

    monkeypatch.setattr(render, "place_art", record)
    with Image.new("RGB", (80, 100), "navy") as picture:
        with arena_render.render_panel(plugin, SIZE, model, NOW, dict.fromkeys(players, picture), NOW) as panel:
            assert panel.size == SIZE
    assert len(used) == count
    assert min(used) >= 15


@pytest.mark.parametrize("background_alpha", [0, 1])
def test_cutout_portrait_retains_alpha_and_top_of_head(background_alpha):
    with Image.new("RGBA", (100, 160), (0, 0, 0, background_alpha)) as picture:
        picture.paste((200, 45, 34, 255), (24, 3, 76, 160))
        with render.portrait(picture, 32) as tile:
            assert tile.getpixel((0, 16))[3] <= 1
            assert tile.getpixel((16, 2))[3] > 200


@pytest.mark.parametrize("failure", [OSError, TaskDeadlineExceeded, TaskCancelled])
def test_missing_optional_art_keeps_the_score_and_cancellation_closes_partial_images(plugin, monkeypatch, failure):
    settings = _display(plugin)
    monkeypatch.setattr(sources, "fetch_matches", lambda *_: {"matches": [_match()]})
    picture = Image.new("RGB", (12, 12))
    calls = []

    def interrupted(*args, **kwargs):
        if calls:
            raise failure("stopped")
        calls.append(True)
        return {"logo": picture}

    monkeypatch.setattr(outside_now, "load_thumbnails", interrupted)
    if failure is TaskCancelled:
        with pytest.raises(TaskCancelled):
            arena.try_panel(plugin, settings, SIZE, NOW)
    else:
        panel, _, label, _ = arena.try_panel(plugin, settings, SIZE, NOW)
        assert "CBA" in label
        panel.close()
    with pytest.raises(ValueError):
        picture.getpixel((0, 0))


def test_refresh_is_bounded_and_only_active_during_live_or_imminent_matches(plugin):
    rows = [_match(bucket="soon", start=(NOW + timedelta(minutes=16)).isoformat())]
    arena._record_activity(plugin, rows, NOW)
    assert not plugin.get_live_refresh_state({}, NOW)
    arena._record_activity(plugin, rows, NOW + timedelta(minutes=1))
    assert plugin.get_live_refresh_state({}, NOW + timedelta(minutes=1)) == {"active": True, "interval_seconds": 240}
    assert not plugin.get_live_refresh_state({"arenaRotationEnabled": "false"}, NOW + timedelta(minutes=1))
    assert not plugin.get_live_refresh_state({"footballPanelMode": "csl"}, NOW + timedelta(minutes=1))
    assert not plugin.get_live_refresh_state({}, NOW + timedelta(minutes=14))
    arena._record_activity(plugin, [_match(bucket="live")], NOW)
    assert plugin.wants_background_live_refresh({}, NOW)
    arena._record_activity(plugin, [_match(bucket="result")], NOW)
    assert not plugin.wants_background_live_refresh({}, NOW)


def _future(number, hours, **fields):
    return _match(number, state="upcoming", start=(NOW + timedelta(hours=hours)).isoformat(), **fields)


@pytest.mark.parametrize("key", arena.SPORTS)
def test_football_order_keeps_the_nearest_fixtures_above_the_latest_result_and_omits_the_focus(key):
    later_final = _future(9, 18, china=True, stage=5)
    nearest = _future(7, 1)
    rows = sources.competition_matches(
        key, [_match(5, china=True, stage=5), later_final, _future(8, 13), nearest, _match(1),
              _future(10, 3), _match(2), nearest, _future(11, 20), _future(12, 21)], NOW,
    )
    assert all(row["competition"] == key for row in rows)
    assert len({row["id"] for row in rows}) == len(rows) == 9
    layout = arena_render.panel_layout(SIZE, rows)
    assert layout.main["id"] == nearest["id"]
    assert [(section.title, [row["id"] for row in section.rows]) for section in layout.sections] == [
        ("UPCOMING", ["100008:10", "100008:8"]), ("RECENT", ["100008:1"]),
    ]


@pytest.mark.parametrize("key,day,night", [
    ("cba", "cba", "cba"), ("wtt", "wtt", "wtt_white"), ("bwf", "bwf", "bwf_white"), ("snooker", "wst", "wst"),
])
def test_header_uses_the_bundled_official_mark_in_each_theme_and_keeps_the_feed_attribution(
        monkeypatch, key, day, night):
    records = json.loads((arena_render.LOGO_DIR / "logos.source.json").read_text(encoding="utf-8"))["logos"]
    calls = []
    original = arena_render.load_source_logo

    def observe(path, height, ink):
        art = original(path, height, ink)
        assert art is not None
        calls.append(path.stem)
        return art

    monkeypatch.setattr(arena_render, "load_source_logo", observe)
    for dark, name in [(False, day), (True, night)]:
        path = arena_render.LOGO_DIR / f"{name}.png"
        record = records[name]
        assert record["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert record["source"].startswith("https://") and record["page"].startswith("https://")
        with Image.open(path) as mark:
            assert list(mark.size) == record["size"]
            assert mark.convert("RGBA").getchannel("A").getextrema() == (0, 255)
        for height in (35, 48):
            palette = DEEP_NIGHT_COLORS if dark else DAY_COLORS
            canvas = PageCanvas({**palette, "paper": palette["panel"], "ink": palette["text"]}, size=(180, height))
            with canvas.image:
                calls.clear()
                arena_render._competition_title(canvas, key, height, NOW, dark)
                assert calls == [name, "tencent_sports"]
                with Image.new("RGB", canvas.image.size, canvas.color("paper")) as blank:
                    left, top, right, bottom = ImageChops.difference(canvas.image, blank).getbbox()
                    assert left >= 13 and top >= 0 and right <= 160 and bottom < height


@pytest.mark.parametrize("size", [SIZE, (450, 170), (360, 140)])
@pytest.mark.parametrize("palette", [DAY_COLORS, DEEP_NIGHT_COLORS], ids=["day", "night"])
def test_illustrations_between_attribution_and_date_rest_on_the_divider(plugin, monkeypatch, size, palette):
    original = arena_render.paste_local_wordmark
    placed = []

    def record(image, path, box, **kwargs):
        with image.crop(box) as before:
            bounds = original(image, path, box, **kwargs)
            assert bounds
            with image.crop(box) as after, ImageChops.difference(before, after) as delta:
                changed = delta.getbbox()
                assert changed and changed[2] - changed[0] > (bounds[2] - bounds[0]) * 0.9
                assert changed[3] == before.height
            # The last visible row of the sport sits directly on the unbroken divider.
            with before.crop((0, before.height - 1, before.width, before.height)) as line:
                assert line.getcolors(1) == [(before.width, palette["text"])]
            with before.crop((0, 0, before.width, before.height - 1)) as background:
                assert background.getcolors(2) is not None
            placed.append((path.stem, bounds))
        return bounds

    monkeypatch.setattr(arena_render, "paste_local_wordmark", record)
    token = _ACTIVE_COLORS.set(palette)
    try:
        for key in arena.SPORTS:
            model = _model(key)
            header = arena_render.panel_layout(size, model["matches"]).header
            with arena_render.render_panel(plugin, size, model, NOW, {}, NOW):
                sport, (left, top, right, bottom) = placed.pop()
                assert sport == key
                assert right - left >= (185 if size == SIZE else 90)
                assert 0 < top < bottom == header + 1
    finally:
        _ACTIVE_COLORS.reset(token)


def test_snooker_divider_touches_opaque_art_even_with_soft_padding(plugin, tmp_path, monkeypatch):
    monkeypatch.setattr(arena_render, "ARENA_ART_DIR", tmp_path)
    green = (4, 122, 61)
    with Image.new("RGBA", (80, 21)) as cue:
        cue.paste((*green, 255), (0, 2, 80, 10))
        cue.paste((*green, 24), (0, 10, 80, 12))
        cue.save(tmp_path / "snooker.png")
    model = _model("snooker")
    divider = arena_render.panel_layout(SIZE, model["matches"]).header
    with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW) as page:
        with page.crop((160, divider, 375, divider + 1)) as line:
            assert (80, green) in line.getcolors()
        with page.crop((160, divider + 1, 375, divider + 2)) as gap:
            assert gap.getcolors(2) is not None


def test_missing_illustration_keeps_the_matching_court(plugin, tmp_path, monkeypatch):
    monkeypatch.setattr(arena_render, "ARENA_ART_DIR", tmp_path)
    model = _model("cba")
    with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW) as page:
        assert (231, 147, 57) in page.crop((160, 1, 375, 47)).get_flattened_data()


def test_missing_logo_falls_back_to_the_sport_name_and_timestamp(monkeypatch):
    monkeypatch.setattr(arena_render, "load_source_logo", lambda *_: None)
    words = []
    text = PageCanvas.text

    def capture(self, xy, value, *args, **kwargs):
        words.append(value)
        return text(self, xy, value, *args, **kwargs)

    monkeypatch.setattr(PageCanvas, "text", capture)
    canvas = PageCanvas({"paper": "white", "ink": "black", "accent": "blue", "muted": "gray"}, size=(180, 48))
    with canvas.image:
        arena_render._competition_title(canvas, "bwf", 48, NOW, False)
    assert words == ["羽毛球", "腾讯体育", "12:00"]


def test_simultaneous_live_matches_get_their_own_section_and_an_unconfirmed_start_is_never_a_result():
    rows = sources.competition_matches(
        "cba", [_match(2, state="live"), _match(4), _future(5, 4), _match(1, state="live")], NOW,
    )
    layout = arena_render.panel_layout(SIZE, rows)
    assert layout.main["id"] == "100008:1"
    assert [(s.title, [row["bucket"] for row in s.rows]) for s in layout.sections] == [
        ("LIVE", ["live"]), ("UPCOMING", ["soon"]), ("RECENT", ["result"]),
    ]
    pending = sources.competition_matches("cba", [_future(6, -0.1), _match(1), _future(7, 2)], NOW)
    assert [row["bucket"] for row in pending] == ["pending", "soon", "result"]


@pytest.mark.parametrize("palette", [DAY_COLORS, DEEP_NIGHT_COLORS], ids=["day", "night"])
def test_live_scores_show_who_leads_in_both_feature_and_list(plugin, monkeypatch, palette):
    rows = sources.competition_matches("cba", [
        _match(1, state="live", home_score=58, away_score=65),
        _match(2, state="live", home_score=56, away_score=72),
        _match(3, state="live", home_score=89, away_score=76),
    ], NOW)
    model = {"matches": rows, "heads": {}, "details": {}}
    colors = {}
    original = PageCanvas.text

    def capture(canvas, xy, text, size=14, color="ink", **kwargs):
        if str(text).isdigit():
            colors[text] = canvas.color(color)
        return original(canvas, xy, text, size, color, **kwargs)

    monkeypatch.setattr(PageCanvas, "text", capture)
    token = _ACTIVE_COLORS.set(palette)
    try:
        with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW):
            green, red = _kit_result_ink("win"), _kit_result_ink("loss")
            assert colors["58"] == colors["56"] == colors["76"] == red
            assert colors["65"] == colors["72"] == colors["89"] == green
    finally:
        _ACTIVE_COLORS.reset(token)


@pytest.mark.parametrize("bucket, home, away, expected", [
    ("live", 1, 0, ("up", "down")),
    ("live", 5, 5, ("ink", "ink")),
    ("live", None, 2, ("ink", "ink")),
    ("live", 2, None, ("ink", "ink")),
    ("pending", 1, 2, ("ink", "ink")),
    ("result", 0, 3, ("down", "up")),
])
def test_score_colors_require_a_confirmed_lead(bucket, home, away, expected):
    match = _match(bucket=bucket, home_score=home, away_score=away)
    assert tuple(arena_render._ink(match, side) for side in ("home", "away")) == expected


@pytest.mark.parametrize("finished", [True, False])
def test_one_sided_schedules_use_the_original_section_headers_with_a_short_empty_message(
        plugin, monkeypatch, finished):
    matches = [_match(i) if finished else _future(i, 18 + i) for i in (5, 4, 3, 2, 1)]
    rows = sources.competition_matches("wtt", matches, NOW)
    layout = arena_render.panel_layout(SIZE, rows)
    assert layout.main["id"] == "100008:1"
    empty, populated = layout.sections if finished else reversed(layout.sections)
    assert not empty.rows
    assert [row["id"] for row in populated.rows] == ["100008:2", "100008:3", "100008:4"]
    titles, messages = [], []
    header, text = plugin._draw_worldcup_mini_section_header, PageCanvas.text

    def track_header(image, draw, x1, x2, y, title, **kwargs):
        titles.append(title)
        return header(image, draw, x1, x2, y, title, **kwargs)

    def track_text(self, xy, value, *args, **kwargs):
        messages.append(value)
        return text(self, xy, value, *args, **kwargs)

    monkeypatch.setattr(plugin, "_draw_worldcup_mini_section_header", track_header)
    monkeypatch.setattr(PageCanvas, "text", track_text)
    model = {"matches": rows, "heads": {}, "details": {}}
    with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW):
        assert titles == ["UPCOMING", "RECENT"]
        assert ("暂无后续赛程" if finished else "暂无近期赛果") in messages
        assert ("VS" in messages) is not finished


@pytest.mark.parametrize("key", arena.SPORTS)
@pytest.mark.parametrize("palette", [DAY_COLORS, DEEP_NIGHT_COLORS], ids=["day", "night"])
def test_each_sport_uses_its_own_scene_and_list_pattern_without_altering_ink(plugin, monkeypatch, key, palette):
    model = _model(key)
    token = _ACTIVE_COLORS.set(palette)
    try:
        with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW) as actual:
            monkeypatch.setattr(arena_render, "paint_list_backdrop", lambda *a, **kw: None)
            with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW) as plain:
                box = ImageChops.difference(plain, actual).getbbox()
                assert box and box[0] > SIZE[0] // 2
                changed = [a for a, b in zip(plain.get_flattened_data(), actual.get_flattened_data()) if a != b]
                assert len(changed) > 200 and set(changed) == {palette["panel"]}
            monkeypatch.setattr(arena_render, "paint_card_backdrop", lambda *a, **kw: None)
            with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW) as blank:
                assert ImageChops.difference(blank, actual).getbbox()[0] < 30
    finally:
        _ACTIVE_COLORS.reset(token)


def test_horizontal_scores_and_names_for_feature_and_list_no_boxes_behind_the_notes(plugin, monkeypatch):
    model = _model("bwf", home="冯彦哲/黄东萍", away="吉凯尔/德尔吕", home_score=2, away_score=0,
                   away_last={"opponent": "克里斯蒂安森/博尔", "score": "2-1", "won": True})
    calls = {}
    text = PageCanvas.text

    def observe(self, xy, value, size=14, *args, **kwargs):
        calls.setdefault(value, (xy, size, kwargs))
        return text(self, xy, value, size, *args, **kwargs)

    monkeypatch.setattr(PageCanvas, "text", observe)
    with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW) as page:
        assert page.size == SIZE
    lhs, rhs = (calls[name][0] for name in ("冯彦哲/黄东萍", "吉凯尔/德尔吕"))
    assert lhs[1] == rhs[1] and lhs[0] < calls["2"][0][0] < calls["0"][0][0] < rhs[0]
    assert calls["2"][0][1] == calls["0"][0][1] < lhs[1]
    assert calls["主队2"][0][1] == calls["客队2"][0][1] == calls["108"][0][1] == calls["115"][0][1]
    assert calls["主队2"][0][0] < calls["108"][0][0] < calls["115"][0][0] < calls["客队2"][0][0]
    assert calls["克里斯蒂安森/博尔"][0][1] > rhs[1]
    canvas = PageCanvas({"paper": "white", "ink": "black"}, size=(120, 40))
    canvas.image.paste("salmon", (0, 0, 120, 40))
    render.draw_notes(canvas, [("text", "2-1", "ink", True)], 0, 20, 120, right=False, center=60)
    assert (255, 255, 255) not in canvas.image.get_flattened_data()


def test_an_upcoming_match_shows_the_start_not_a_zero_score_and_stale_quarters_are_omitted(plugin, monkeypatch):
    match = _match(state="upcoming", start=(NOW + timedelta(minutes=55)).isoformat(), home_score=0, away_score=0)
    model = {"matches": sources.competition_matches("cba", [match], NOW), "details": {}, "heads": {}}
    calls = []
    text = PageCanvas.text

    def observe(self, xy, value, *args, **kwargs):
        calls.append(value)
        return text(self, xy, value, *args, **kwargs)

    monkeypatch.setattr(PageCanvas, "text", observe)
    with arena_render.render_panel(plugin, SIZE, model, NOW, {}, NOW):
        assert "12:55" in calls and "0" not in calls
    quarters = [[22, 21, 21, 11], [18, 25, 24, 22]]
    assert not arena_render._quarters({"quarters": quarters}, _match(), 240)
    assert arena_render._quarters({"quarters": quarters}, _match(home_score=75, away_score=89), 240) == quarters


@pytest.mark.parametrize("dimensions, count", [
    ((360, 140), 5), ((440, 170), 5), (SIZE, 1), (SIZE, 2), (SIZE, 5),
])
def test_pair_portraits_leave_room_for_the_clock_at_all_schedule_sizes(plugin, monkeypatch, dimensions, count):
    match = _match(home="克里斯蒂安森/博尔", away="福岛由纪/松本麻佑", state="upcoming",
                   start=(NOW + timedelta(minutes=55)).isoformat(), home_score=0, away_score=0)
    rows = sources.competition_matches("bwf", [match, *[_match(i) for i in range(2, count + 1)]], NOW)
    players = sources.head_requests(rows[:1])
    model = {"matches": rows, "heads": {player: player for player in players}, "details": {}}
    positions = []
    place_art = render.place_art

    def track(canvas, arts, x, y, **kwargs):
        width = place_art(canvas, arts, x, y, **kwargs)
        if kwargs.get("centered"):
            positions.append((x, width, len(arts)))
        return width

    monkeypatch.setattr(render, "place_art", track)
    with Image.new("RGB", (80, 100), "navy") as portrait:
        with arena_render.render_panel(plugin, dimensions, model, NOW, dict.fromkeys(players, portrait), NOW) as panel:
            assert panel.size == dimensions
    (left, left_w, home_count), (right, right_w, away_count) = positions
    assert home_count == away_count == 2
    assert right - left - (left_w + right_w) / 2 >= 58
