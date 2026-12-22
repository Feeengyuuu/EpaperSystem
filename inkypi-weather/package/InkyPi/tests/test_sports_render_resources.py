"""Exercise font ownership at the same render entrypoint used by workers."""

from datetime import datetime, timezone
from types import SimpleNamespace
import weakref
import gc

import pytest

from PIL import Image

from plugins.base_plugin.render_provenance import SourceProvenance
from plugins.sports_dashboard import common
from plugins.sports_dashboard.sports_dashboard import SportsDashboard
from plugins.sports_dashboard.render_fonts import reference_height, render_font, render_font_scope


@pytest.mark.parametrize("size", [9, 13, 38, 50])
def test_type_matching_keeps_the_hinted_height_without_loading_a_spacing_face(size, monkeypatch):
    from plugins.sports_dashboard.score_fonts import FONT_DIR
    from utils.fonts import SystemFont

    # Exercise the same spacing code without the owner's private font files.
    font = SystemFont(str(FONT_DIR / "BarlowCondensed-Bold.ttf"), size)
    boxes = {text: font.getbbox(text) for text in ("8", "8H")}
    monkeypatch.setattr(font, "_hires_font", lambda: pytest.fail("unneeded 4x face for vertical metrics"))
    for text, box in boxes.items():
        assert reference_height(font, text) == box[3] - box[1]


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_wall_contrast_reads_just_the_label_background(mode, monkeypatch):
    from PIL import ImageStat
    from plugins.sports_dashboard.lower_wall_render import _ground_stats

    with Image.new(mode, (800, 480), "black") as image:
        box = (354, 200, 432, 216)
        image.paste("orange", (374, 196, 443, 210))
        expected = ImageStat.Stat(image.convert("RGB").crop(box))
        monkeypatch.setattr(image, "convert", lambda *_: pytest.fail("copied the entire scoreboard"))
        stats = _ground_stats(image, box)
        assert stats.median == expected.median
        assert stats.mean == expected.mean


def test_worker_draws_on_its_own_decoded_canvas_but_a_borrowed_canvas_is_unchanged(monkeypatch):
    from io import BytesIO
    from threading import Event

    from plugins.sports_dashboard import isolated_refresh
    from utils import safe_image

    monkeypatch.setattr(isolated_refresh, "_require_worker_oom_preference", lambda: None)
    monkeypatch.setattr(SportsDashboard, "_sports_dashboard_theme_context", lambda *args: {"mode": "day"})
    canvas = Image.new("RGB", (800, 480), "red")
    monkeypatch.setattr(safe_image, "safe_open_image", lambda *args, **kwargs: canvas)
    seen = []

    def draw(self, image, *args):
        seen.append(image is canvas)
        image.putpixel((0, 0), (0, 0, 255))
        return SourceProvenance.LIVE

    monkeypatch.setattr(SportsDashboard, "_render_dashboard_region", draw)
    plugin = SportsDashboard({"id": "sports_dashboard"})
    device = SimpleNamespace(get_config=lambda key, default=None: default, get_resolution=lambda: canvas.size)
    rendered, _ = plugin.render_isolated_region({}, device, region="football", base_image=canvas)
    assert canvas.getpixel((0, 0)) == (255, 0, 0)
    result = isolated_refresh.render_sports_region_task({"region": "football", "base_png": b"prior"}, Event())
    assert seen == [False, True]
    with Image.open(BytesIO(result["image_png"])) as image:
        assert image.tobytes() == rendered.tobytes()


def test_hub_drops_old_payload_before_refresh_and_checks_fallback_again(monkeypatch, tmp_path):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    monkeypatch.setattr(plugin, "_sports_dashboard_cache_dir", lambda: tmp_path)
    monkeypatch.setattr(plugin, "_offseason_hub_cache_key", lambda *_: "key")
    monkeypatch.setattr(plugin, "_offseason_hub_calls_left", lambda *_: 1)
    refs = []

    class Old(dict):
        pass

    def read(path):
        if path != plugin._offseason_hub_cache_path():
            return {}
        item = Old(cache_key="key", payloads={}, fetched_at="2026-01-01T00:00:00Z")
        refs.append(weakref.ref(item))
        return item

    held = []

    def fetch(*_args):
        held.append(refs[0]() is not None)
        raise OSError("offline")

    monkeypatch.setattr(plugin, "_read_json_file", read)
    monkeypatch.setattr(plugin, "_fetch_offseason_hub_payload", fetch)
    result, source, _ = plugin._load_offseason_hub_payload(
        {"_inkypi_sports_low_memory": True}, timezone.utc, datetime.now(timezone.utc)
    )
    assert held == [False]
    assert source == "HUB STALE" and result is refs[1]()


def test_region_reuses_identical_fonts_and_releases_them_between_renders(monkeypatch):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    calls = []
    original = common.get_base_ui_font

    def load(size, bold=False):
        calls.append((size, bold))
        return original(size, bold=bold)

    monkeypatch.setattr(common, "get_base_ui_font", load)
    monkeypatch.setattr(plugin, "_sports_dashboard_theme_context", lambda *args: {"mode": "day"})

    def draw(*args):
        fonts = []
        for _ in range(6):
            fonts.append(plugin._font(12, True))
            fonts.append(plugin._font(10, False))
        assert len(fonts) == 12
        return SourceProvenance.LIVE

    monkeypatch.setattr(plugin, "_render_dashboard_region", draw)
    device = SimpleNamespace(get_config=lambda key, default=None: default, get_resolution=lambda: (800, 480))
    for expected in (2, 4):
        image, _ = plugin.render_isolated_region(
            {},
            device,
            region="esports",
            now=datetime(2026, 9, 10, tzinfo=timezone.utc),
        )
        image.close()
        assert len(calls) == expected


def test_unselected_league_payload_is_released_before_pillow_drawing(monkeypatch):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    retained = []

    class ProviderPayload:
        pass

    def cards(*args):
        unused = ProviderPayload()
        retained.append(weakref.ref(unused))
        return [
            {"league_key": "LPL", "selected": {}, "source_state": "LIVE DATA", "priority": 0},
            {"league_key": "LCK", "selected": {"raw": unused}, "source_state": "LCK LIVE DATA", "priority": 1},
        ]

    monkeypatch.setattr(plugin, "_load_lol_esports_sidebar_cards", cards)
    monkeypatch.setattr(plugin, "_attach_lpl_realtime_info", lambda *args, **kwargs: None)
    monkeypatch.setattr(plugin, "_write_lol_live_state", lambda *args, **kwargs: None)

    def draw(*args, **kwargs):
        assert retained[0]() is None, "Unselected provider data overlaps font/image allocations"

    monkeypatch.setattr(plugin, "_draw_lpl_sidebar", draw)
    with Image.new("RGB", (800, 480)) as image:
        plugin._draw_right_esports_region(
            image,
            {"lolEsportsSidebarOverride": "LPL"},
            None,
            timezone.utc,
            datetime(2026, 9, 10, tzinfo=timezone.utc),
            550,
        )


def test_font_sharing_never_keeps_native_font_alive_or_leaks_across_scopes():
    class Font:
        pass

    def load(*args, **kwargs):
        return Font()

    with render_font_scope():
        regular = render_font(load, 12)
        assert render_font(load, 12) is regular
        assert render_font(load, 12, True) is not regular
        reference = weakref.ref(regular)
        with pytest.raises(RuntimeError), render_font_scope():
            assert render_font(load, 12) is not regular
            raise RuntimeError("render canceled")
        assert render_font(load, 12) is regular
        del regular
        gc.collect()
        assert reference() is None
    assert render_font(load, 12) is not render_font(load, 12)


def test_valve_tracking_sees_all_candidates_but_drawing_only_owns_primary(monkeypatch):
    plugin = SportsDashboard({"id": "sports_dashboard"})
    refs, tracked = [], []
    primary = {"status": "LIVE"}

    class Unselected:
        pass

    monkeypatch.setattr(plugin, "_load_lol_esports_sidebar_cards", lambda *args: [])
    monkeypatch.setattr(plugin, "_load_pandascore_cs2_card", lambda *args: (primary, "PANDASCORE LIVE"))
    monkeypatch.setattr(plugin, "_read_json_file", lambda *args: {})
    monkeypatch.setattr(plugin, "_valve_esports_live_state_path", lambda: "unused")
    monkeypatch.setattr(plugin, "_valve_sidebar_candidate_phase", lambda *args: 0)

    def select(cards, now):
        extra = Unselected()
        refs.append(weakref.ref(extra))
        return {"primary": primary, "cards": [primary, {"payload": extra}]}

    monkeypatch.setattr(plugin, "_select_valve_esports", select)
    monkeypatch.setattr(
        plugin,
        "_select_right_esports_sidebar",
        lambda lol, selected, source, now, **_kwargs: {"kind": "valve", "selected": selected, "source_state": source},
    )
    monkeypatch.setattr(
        plugin, "_write_valve_esports_live_state", lambda selected, *args: tracked.append(len(selected["cards"]))
    )

    def draw(image, left, selected, *args):
        assert tracked == [2]
        assert selected == {"primary": primary}
        assert refs[0]() is None

    monkeypatch.setattr(plugin, "_draw_valve_esports_sidebar", draw)
    with Image.new("RGB", (800, 480)) as image:
        plugin._draw_right_esports_region(
            image,
            {"valveEsportsTiOfficialEnabled": False},
            None,
            timezone.utc,
            datetime(2026, 9, 10, tzinfo=timezone.utc),
            550,
        )
