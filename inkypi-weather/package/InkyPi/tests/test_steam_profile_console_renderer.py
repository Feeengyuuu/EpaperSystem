"""Acceptance checks for the data-driven profile page, without network access."""

import colorsys
from collections import Counter
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

from PIL import Image, ImageChops
import pytest

from plugins.steam_profile_dashboard import avatar_frame, console_renderer
from plugins.steam_profile_dashboard.avatar_frame import AVATAR_SIZE, load_avatar_frame
from plugins.steam_profile_dashboard.console_renderer import (
    _Console,
    AVATAR_ROOM,
    AVATAR_SIDES,
    AWAY,
    DEFAULT_PALETTE,
    FRIEND_COLUMN,
    GAME_COLUMN,
    GREEN,
    HOURS_ART,
    HOURS_COLUMN,
    EMBLEM_ORIGIN,
    MEDALS,
    STEAM_ONLINE,
    WHITE,
    avatar_place,
    render_console,
)
from plugins.steam_profile_dashboard.steam_profile_dashboard import SteamProfileDashboard

ICON = (200, 80, 40)
FACE = (105, 120, 90)


@pytest.fixture
def data():
    return {
        "profile": {"personaname": "AshenOne", "personastate": 1,
                    "gameid": "108600", "gameextrainfo": "Project Zomboid"},
        "level": 103,
        "friend_count": 57,
        "online_friend_count": 6,
        "friends": [{"steamid": str(index), "personaname": f"Friend {index}",
                     "personastate": 1, "avatarfull": f"cached-avatar-{index}"} for index in range(6)],
        "recent_games": [
            {"appid": 108600, "name": "Project Zomboid", "playtime_2weeks": 60,
             "playtime_forever": 180},
            {"appid": 3751260, "name": "The Blood of Dawnwalker 黎明行者",
             "playtime_2weeks": 1260, "playtime_forever": 2040},
            {"appid": 1867240, "name": "WARDOGS", "playtime_2weeks": 900,
             "playtime_forever": 2760},
            {"appid": 292030, "name": "巫师3：狂猎 — 重制版", "playtime_2weeks": 600,
             "playtime_forever": 8220},
        ],
        "owned_games": [
            {"appid": 1454400, "name": "Cookie Clicker", "playtime_forever": 39000},
            {"appid": 730, "name": "Counter-Strike 2", "playtime_forever": 31380},
            {"appid": 431960, "name": "Wallpaper Engine：壁纸引擎", "playtime_forever": 18960},
            {"appid": 108600, "name": "Project Zomboid", "playtime_forever": 180},
        ],
        "badges": {"badges": [{}] * 54, "player_xp": 59107},
    }


@pytest.fixture
def plugin(monkeypatch):
    plugin = SteamProfileDashboard({"id": "steam_profile_dashboard"})
    plugin.asset_calls = []

    def background(_data, appid, size, zoom=1.0):
        plugin.asset_calls.append(("background", str(appid), size))
        return Image.new("RGB", size, (130, 110, 70))

    def icon(_data, appid, size):
        plugin.asset_calls.append(("icon", str(appid), size))
        return Image.new("RGB", (size, size), ICON)

    def avatar(_url, size, **_kwargs):
        plugin.asset_calls.append(("avatar", "", size))
        return Image.new("RGB", (size, size), FACE)

    monkeypatch.setattr(plugin, "_game_background", background)
    monkeypatch.setattr(plugin, "_game_title_art", lambda _data, appid, size: (
        plugin.asset_calls.append(("title", str(appid), size)) or (Image.new("RGB", size, (130, 110, 70)),) * 2))
    monkeypatch.setattr(plugin, "_next_avatar_frame", lambda: load_avatar_frame("12"))
    monkeypatch.setattr(plugin, "_game_square_icon", icon)
    monkeypatch.setattr(plugin, "_avatar_image", avatar)
    monkeypatch.setattr(plugin, "_profile_avatar_image", avatar)
    monkeypatch.setattr(console_renderer, "load_mosaic_avatars", lambda owner, records, size: [
        (friend, owner._avatar_image(url, size)) for friend, url in records
    ])
    return plugin


@pytest.fixture
def drawn(monkeypatch):
    """Every line of type on the page: its words, ink box, size and colour."""
    records = []
    original = _Console.text

    def record(self, xy, value, size=13, bold=False, fill=WHITE, anchor="lm", outline=0):
        if str(value).strip():
            box = self.draw.textbbox(xy, str(value), font=self.font(size, bold), anchor=anchor)
            records.append(SimpleNamespace(value=str(value), box=box, size=size, fill=fill, outline=outline))
        return original(self, xy, value, size, bold, fill, anchor, outline)

    monkeypatch.setattr(_Console, "text", record)
    return records


def words(drawn, column=None):
    return [line.value for line in drawn
            if column is None or (column[0] <= line.box[0] < column[1] + 4 and line.box[1] > 186)]


def crowd(data, playing, online, listed=None):
    data["friends"] = [{"steamid": str(index), "personaname": f"Friend {index:02}",
                        "personastate": 1 if index % 3 else 2, "avatarfull": f"cached-avatar-{index}"}
                       for index in range(online if listed is None else listed)]
    data["online_friend_count"] = online
    for friend in data["friends"][:playing]:
        friend.update(gameid="730", gameextrainfo="Counter-Strike 2")
    return data["friends"]


def _has(image, colour):
    """Whether the colour shows, give or take the smoothing of a shape's edges."""
    return sum(count for count, shown in image.getcolors(1 << 16)
               if max(abs(a - b) for a, b in zip(shown, colour)) <= 12) > 20


def hue(colour):
    return colorsys.rgb_to_hsv(*(channel / 255 for channel in colour))[0]


# --- the whole page --------------------------------------------------------------------------


def test_each_shown_games_media_is_asked_for_once_and_before_any_friends_portrait(plugin, data):
    data["owned_games"].append({"appid": 99999, "name": "Not on screen", "playtime_forever": 1})
    for index, appid in enumerate(("1172470", "2868840", "570")):
        data["friends"][index].update(gameid=appid, gameextrainfo=f"Game {appid}")
    image = render_console(plugin, data, (800, 480))

    assert image.mode == "RGB" and image.size == (800, 480)
    icons = Counter(appid for kind, appid, _ in plugin.asset_calls if kind == "icon")
    # The focus game's icon stands by its title and in the list; every other game's once.
    assert icons == Counter({"108600": 2, "3751260": 1, "1867240": 1, "292030": 1, "1454400": 1,
                             "730": 1, "431960": 1, "1172470": 1, "2868840": 1, "570": 1})
    # Every listed game lends its row its art; the focus game also a small one for the page's colours,
    # and its own picture with its title.
    assert [appid for kind, appid, _ in plugin.asset_calls if kind == "title"] == ["108600"]
    art = Counter(appid for kind, appid, _ in plugin.asset_calls if kind == "background")
    assert art == Counter({"108600": 2, "3751260": 1, "1867240": 1, "292030": 1, "1454400": 1, "730": 1,
                           "431960": 1, "1172470": 1, "2868840": 1, "570": 1})
    avatars = [index for index, (kind, _, _) in enumerate(plugin.asset_calls) if kind == "avatar"]
    games = [index for index, (kind, _, _) in enumerate(plugin.asset_calls) if kind != "avatar"]
    assert len(avatars) == 7
    # Slow friend avatars cannot consume the shared game-art network deadline.
    assert max(games) < avatars[1]


def test_day_and_night_are_the_same_page_and_the_data_is_left_alone(plugin, data):
    original = deepcopy(data)
    day = render_console(plugin, data, (800, 480), {"mode": "day"})
    night = render_console(plugin, data, (800, 480), {"mode": "night"})
    assert day.tobytes() == night.tobytes()
    assert render_console(plugin, data, (1600, 960)).size == (1600, 960)
    assert data == original


LONG = "这是一个很长的未来新游戏名称 The Northern Lights"


def _long_names(data):
    data["profile"].update(personaname="VeryLongSteamAccountName_2026 终极玩家", gameextrainfo=LONG)
    data["level"] = 1050
    data["recent_games"][0]["name"] = LONG
    data["owned_games"][-1]["name"] = LONG
    crowd(data, 2, 5)
    for index, friend in enumerate(data["friends"]):
        friend["personaname"] = ("好友备注名字非常非常长的一位" if index % 2 else "xX_NightOwl_Destroyer_Xx")
    data["friends"][0]["gameextrainfo"] = LONG
    data["game_progress"] = {"appid": "108600", "news": {"date": 1793224089, "patch": True},
                             "achievements": {"total": 1420, "unlocked": 1250, "rarest": {
                                 "name": "在一场游戏里不使用任何道具击败所有首领", "percent": 0.4}}}


def _private(data):
    data.update(profile={"personaname": "AshenOne", "personastate": 1}, level=None, friend_count=None,
                online_friend_count=None, friends=[], recent_games=[], owned_games=[], badges={})


def _few_games(count):
    def change(data):
        data["owned_games"] = []
        data["recent_games"] = data["recent_games"][:count]
    return change


PAGES = {
    "as-is": lambda data: None, "long-names": _long_names, "private": _private,
    "stale": lambda data: data.update(_cached_source_stale=True, updated_at="2026-12-16 07:10"),
    **{f"{count}-games": _few_games(count) for count in (0, 1, 2, 3, 4)},
    **{f"{playing}-of-{online}-friends": lambda data, p=playing, o=online: crowd(data, p, o)
       for playing, online in ((0, 0), (0, 1), (1, 1), (0, 5), (0, 6), (0, 9), (0, 15), (1, 9), (2, 6), (3, 3),
                               (3, 7), (3, 15), (4, 4), (4, 5), (6, 6))},
    "crowd-beyond-the-list": lambda data: crowd(data, 3, 40, listed=18),
}


@pytest.mark.parametrize("page", PAGES)
def test_no_line_of_type_is_cut_covers_another_or_leaves_its_column(plugin, data, drawn, monkeypatch, page):
    PAGES[page](data)
    shapes = []
    original = _Console.shape
    monkeypatch.setattr(_Console, "shape", lambda self, box, paint: (shapes.append(box), original(self, box, paint)))
    render_console(plugin, data, (800, 480))

    # Bars, rings and marks stay on the page too (a ring's box is a pixel larger than the ring).
    assert all(0 <= left and right <= 800 and 0 <= top and bottom <= 481 for left, top, right, bottom in shapes)
    assert drawn
    for line in drawn:
        left, top, right, bottom = line.box
        assert "…" not in line.value
        assert 0 <= left and right <= 800 and 0 <= top and bottom <= 480, line
        if top > 186:
            column = next(edges for edges in (FRIEND_COLUMN, HOURS_COLUMN, GAME_COLUMN) if left >= edges[0] - 2)
            assert right <= column[1] + 12, line
    for index, line in enumerate(drawn):
        for other in drawn[index + 1:]:
            across = min(line.box[2], other.box[2]) - max(line.box[0], other.box[0])
            down = min(line.box[3], other.box[3]) - max(line.box[1], other.box[1])
            assert across <= 1 or down <= 1, (line, other)


def test_even_an_endless_name_keeps_the_hours_readable(plugin, data, drawn):
    data["profile"]["personaname"] = "VeryLongSteamAccountName" * 8
    data["profile"]["gameextrainfo"] = data["recent_games"][0]["name"] = LONG * 5
    data["friends"][0]["personaname"] = "好友备注名字非常非常非常长" * 6
    render_console(plugin, data, (800, 480))
    assert all(0 <= line.box[0] and line.box[2] <= 800 and line.box[3] <= 480 for line in drawn)
    assert "近2周 1h" in words(drawn) and "3h" in words(drawn)


def test_small_type_is_white_and_colour_stays_on_shapes_and_large_figures(plugin, data, drawn):
    data["game_progress"] = {"appid": "108600", "news": None,
                             "achievements": {"total": 42, "unlocked": 25,
                                              "rarest": {"name": "Survivor", "percent": 1.5}}}
    data["friends"][0].update(gameid="730", gameextrainfo="Counter-Strike 2")
    image = render_console(plugin, data, (800, 480))

    assert not [line.value for line in drawn if line.fill != WHITE and line.size < 15]
    assert {"成就", "25/42", "60%", "最稀有", "Survivor", "1.5% 玩家", "游戏中 · AppID 108600"} <= set(words(drawn))
    colours = {colour for _count, colour in image.crop((16, 380, 300, 470)).getcolors(1 << 16)}
    assert MEDALS[0] in colours  # the gem


# --- the banner ------------------------------------------------------------------------------


def test_the_figures_are_the_accounts_totals(plugin, data, drawn):
    render_console(plugin, data, (800, 480))
    banner = [line.value for line in drawn if line.box[3] < 186]
    for figure in ("4", "6/57", "47h", "1492h", "54", "59107", "103"):
        assert figure in banner, figure


def test_what_a_private_profile_hides_is_a_dash_not_nought(plugin, data, drawn):
    _private(data)
    render_console(plugin, data, (800, 480))
    banner = [line.value for line in drawn if line.box[3] < 186]
    # Games, both hours, badges, XP and the level; friends in one figure.
    assert banner.count("—") == 6 and "—/—" in banner
    assert "0h" not in banner and "0" not in banner
    assert "STEAM LEVEL" in banner and "未公开" in banner
    assert not any(value.endswith(" LP") or value.startswith("距") for value in banner)
    assert "好友列表暂不可用" in words(drawn) and "没有公开的近期游戏数据" in words(drawn)


def test_level_zero_is_a_level_and_the_last_tier_has_no_next(plugin, data, drawn):
    render_console(plugin, dict(data, level=0), (800, 480))
    assert "0" in words(drawn) and "未公开" not in words(drawn)
    drawn.clear()
    render_console(plugin, dict(data, level=9000), (800, 480))
    assert "9000" in words(drawn) and not any(value.startswith("距") for value in words(drawn))


def test_the_persona_name_is_plain_white_type(plugin, data, drawn):
    render_console(plugin, data, (800, 480))
    name, = [line for line in drawn if line.value == "AshenOne"]
    assert name.fill == WHITE and not name.outline and name.size >= 33
    assert name.box[0] >= AVATAR_ROOM[0] and name.box[2] <= EMBLEM_ORIGIN[0]
    # The banner behind it is the page's own: only the type's shades of grey stand there.
    before = Counter(render_console(plugin, dict(data, profile=dict(data["profile"], personaname="I")), (800, 480)).crop(
        (name.box[0] + 20, *name.box[1:])).tobytes()[::3])
    assert len(before) == 1


def test_the_profile_background_stands_behind_the_banner_only(plugin, data, monkeypatch):
    monkeypatch.setattr(console_renderer, "game_palette", lambda _art: None)
    plain = render_console(plugin, deepcopy(data), (800, 480))
    loaded = []

    def background(url):
        loaded.append(url)
        return Image.new("RGB", (853, 480), (240, 200, 0))

    monkeypatch.setattr(plugin, "_profile_background_image", background)
    data["profile_background"] = {"url": "https://example.test/bg.jpg", "name": "Bg"}
    image = render_console(plugin, data, (800, 480))

    assert loaded == ["https://example.test/bg.jpg"]
    top, bottom = image.getpixel((512, 80)), image.getpixel((512, 180))
    # The picture's yellow, dark enough for white type, stands to the banner's foot and ends there.
    assert top[0] > top[2] + 20 and sum(top) / 3 < 60 and bottom == top == image.getpixel((512, 185))
    assert image.getpixel((512, 186)) == plain.getpixel((512, 186)) != top
    below = (190, 187, 800, 480)
    assert ImageChops.difference(image.crop(below), plain.crop(below)).getbbox() is None


def _avatar_tile(plugin, data, monkeypatch, frame):
    """The page, and the avatar's tile with the corner it was put at."""
    monkeypatch.setattr(plugin, "_next_avatar_frame", lambda: frame)
    tiles = []
    original = _Console.paste
    monkeypatch.setattr(_Console, "paste", lambda self, tile, xy: (tiles.append((tile, xy)), original(self, tile, xy)))
    plugin.asset_calls.clear()
    image = render_console(plugin, data, (800, 480))
    monkeypatch.setattr(_Console, "paste", original)
    return image, *tiles[0]


def test_the_avatar_is_large_and_nothing_covers_its_frame(plugin, data, monkeypatch):
    image, tile, (left, top) = _avatar_tile(plugin, data, monkeypatch, load_avatar_frame("90"))
    side = next(call for call in plugin.asset_calls if call[0] == "avatar")[2]
    assert AVATAR_SIDES[0] <= side <= AVATAR_SIDES[1]
    solid = [(x, y) for x in range(tile.width) for y in range(tile.height) if tile.getpixel((x, y))[3] == 255]
    assert len(solid) > 5000
    assert all(image.getpixel((left + x, top + y)) == tile.getpixel((x, y))[:3] for x, y in solid)


def test_every_frame_keeps_to_the_banner_and_off_the_name():
    for frame_id, _title in avatar_frame.frame_catalog():
        frame = load_avatar_frame(frame_id)
        side, (x, y) = avatar_place(frame)
        scale = side / AVATAR_SIZE
        ink = frame.image.getchannel("A").point(lambda alpha: 255 if alpha > 40 else 0).getbbox()
        assert AVATAR_SIDES[0] <= side <= AVATAR_SIDES[1], frame_id
        assert x + ink[2] * scale <= AVATAR_ROOM[0] + 1, frame_id
        # What the opening shows of the photo is on the screen whole, and an edge the art is cut at is never seen.
        left, top, _right, bottom = ((16 + edge) * scale for edge in frame.mask.point(lambda alpha: 255 if alpha > 40 else 0).getbbox())
        assert x + left >= -1 and y + top >= -1 and y + bottom <= AVATAR_ROOM[1] + 1, frame_id
        assert (ink[0] > 0 or x <= 0) and (ink[1] > 0 or y <= 0), frame_id


def test_without_a_frame_the_photo_fills_the_banners_corner(plugin, data, monkeypatch):
    image, tile, corner = _avatar_tile(plugin, data, monkeypatch, None)
    assert corner == (0, 0) and tile.size == (186, 186) and image.getpixel((185, 185)) == FACE


def test_consecutive_renders_change_the_avatar_frame(plugin, data, monkeypatch):
    monkeypatch.setattr(avatar_frame, "_memory_states", {})
    dealt = []

    def rotate():
        frame = SteamProfileDashboard._next_avatar_frame(plugin)
        dealt.append(frame.frame_id)
        return frame

    monkeypatch.setattr(plugin, "_next_avatar_frame", rotate)
    corners = [render_console(plugin, data, (800, 480)).crop((0, 0, 182, 178)) for _ in range(12)]
    assert len(set(dealt)) == 12
    assert all(ImageChops.difference(a, b).getbbox() is not None for a, b in zip(corners, corners[1:]))


def test_the_avatar_stands_alone_when_no_frame_loads(plugin, data, monkeypatch):
    monkeypatch.setattr(plugin, "_next_avatar_frame", lambda: None)
    image = render_console(plugin, data, (800, 480))
    assert image.getpixel((75, 75)) == FACE


# --- the page's colours ----------------------------------------------------------------------


def test_game_palette_takes_the_hue_of_the_art_and_skips_grey_art():
    assert console_renderer.game_palette(Image.new("RGB", (96, 54), (120, 120, 120))) is None
    assert console_renderer.game_palette(None) is None
    for colour in ((200, 40, 30), (40, 150, 140)):
        palette = console_renderer.game_palette(Image.new("RGB", (96, 54), colour))
        for role in ("surface", "line", "accent"):
            assert abs(hue(palette[role]) - hue(colour)) < 0.03, role
        # A dark page under light accents, so white text still reads.
        assert max(palette["canvas"]) < 20 and max(palette["surface"]) < 60
        assert sum(palette["accent"]) > 3 * 150


def test_the_page_takes_the_colours_of_its_game(plugin, data, drawn, monkeypatch):
    monkeypatch.setattr(plugin, "_game_background", lambda _data, appid, size, zoom=1.0: Image.new(
        "RGB", size, (200, 40, 30) if str(appid) == "108600" else (40, 150, 140)))
    for appid, colour in (("108600", (200, 40, 30)), ("730", (40, 150, 140))):
        drawn.clear()
        data["profile"].update(gameid=None, gameextrainfo=None)
        data["recent_games"] = [{"appid": int(appid), "name": "A game", "playtime_2weeks": 60, "playtime_forever": 600}]
        image = render_console(plugin, data, (800, 480))
        heading = next(line for line in drawn if line.value == "最近游玩")
        assert abs(hue(heading.fill) - hue(colour)) < 0.05
        # The line over the game's region is in the same colour; the friends' is always Steam's blue.
        assert image.getpixel((150, console_renderer.LIGHT_TOP)) == heading.fill
        friends, = [line for line in drawn if line.value == "在线好友"]
        assert friends.fill == image.getpixel((790, console_renderer.LIGHT_TOP)) == console_renderer.STEAM_ONLINE


def test_the_regions_lines_run_through_and_meet_in_a_gem(plugin, data):
    image = render_console(plugin, data, (800, 480))
    top, dark = console_renderer.LIGHT_TOP, sum(image.getpixel((306, 300)))
    for before, after in zip(console_renderer.REGIONS, console_renderer.REGIONS[1:]):
        joint = (before[1] + after[0]) // 2
        # The gem has a white heart, and its dark setting keeps it off the lines.
        assert min(image.getpixel((joint, top + 1))) > 230
        assert sum(image.getpixel((joint + 8, top + 1))) < 200
        # The light that comes down between the pictures grows fainter and never touches them.
        down = [sum(image.getpixel((joint, y))) for y in range(top + 14, 480)]
        assert down == sorted(down, reverse=True) and down[0] > 2 * down[-1] > 2 * dark
    # Past the gems the line is whole, and passes from colour to colour without a step.
    line = [image.getpixel((x, top)) for x in range(800)]
    assert all(max(pixel) > 180 for x, pixel in enumerate(line) if min(abs(x - 309), abs(x - 577)) > 11)
    assert max(abs(one - two) for x in (*range(280, 297), *range(589, 620))
               for one, two in zip(line[x], line[x + 1])) < 12


# --- the game of the page --------------------------------------------------------------------


def test_the_game_being_played_leads_in_green(plugin, data, drawn):
    render_console(plugin, data, (800, 480))
    heading, = [line for line in drawn if line.value == "正在玩" and line.size == 18]
    assert heading.fill == GREEN
    assert "NOW PLAYING" in words(drawn) and "游戏中 · AppID 108600" in words(drawn)


def test_an_offline_profile_with_a_recent_game_does_not_claim_playing(plugin, data, drawn):
    data["profile"] = {"personaname": "AshenOne", "personastate": 0}
    render_console(plugin, data, (800, 480))
    assert "离线 · AppID 108600" in words(drawn) and "RECENT ACTIVITY" in words(drawn)
    assert "正在玩" not in words(drawn) and "最近 / 常玩" in words(drawn)


def test_owned_favourites_are_not_labelled_recent_activity(plugin, data, drawn):
    data["profile"] = {"personaname": "AshenOne", "personastate": 0}
    data["recent_games"] = []
    render_console(plugin, data, (800, 480))
    assert {"游戏精选", "最近 / 常玩", "LIBRARY FAVORITES"} <= set(words(drawn))
    assert "最近游玩" not in words(drawn)


@pytest.mark.parametrize("playing", [False, True])
def test_a_stale_page_shows_the_samples_time_instead_of_claiming_it_is_live(plugin, data, drawn, playing):
    data.update(friends=[], online_friend_count=0, _cached_source_stale=True, updated_at="2026-12-16 07:10")
    if not playing:
        data["profile"] = {"personastate": 0}
    render_console(plugin, data, (800, 480))
    assert "缓存 12/16 07:10" in words(drawn) and "当时没有在线好友" in words(drawn)
    assert "目前没有在线好友" not in words(drawn) and "正在玩" not in words(drawn)
    # Said over the game and in its row of the list.
    assert words(drawn).count("当时在玩") == (2 if playing else 0)


def test_a_stale_page_without_a_sample_time_still_says_it_is_cached(plugin, data, drawn):
    data["_cached_source_stale"] = True
    render_console(plugin, data, (800, 480))
    assert "缓存资料" in words(drawn)


def test_an_empty_profile_without_any_art_says_so(plugin, drawn, monkeypatch):
    monkeypatch.setattr(plugin, "_game_title_art", lambda *_args: None)
    monkeypatch.setattr(plugin, "_game_background", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(plugin, "_game_square_icon", lambda *_args: None)
    image = render_console(plugin, {"profile": {"personastate": 0}, "friend_count": 0,
                                    "online_friend_count": 0}, (800, 480))
    assert {"最近游玩", "离线", "目前没有在线好友", "没有公开的近期游戏数据", "暂无公开的累计游玩记录",
            "暂无公开游戏"} <= set(words(drawn))
    assert "正在玩" not in words(drawn)
    assert image.mode == "RGB"


@pytest.mark.parametrize("titled", [True, False])
def test_the_art_fills_its_box_to_a_clean_edge(plugin, data, drawn, monkeypatch, titled):
    monkeypatch.setattr(console_renderer, "game_palette", lambda _art: None)
    # Without the art that carries the title, the game's plain art stands there.
    monkeypatch.setattr(plugin, "_game_title_art",
                        lambda _data, _appid, size: (Image.new("RGB", size, (235, 235, 225)),) * 2 if titled else None)
    monkeypatch.setattr(plugin, "_game_background",
                        lambda _data, _appid, size, zoom=1.0: Image.new("RGB", size, (235, 235, 225)))
    image = render_console(plugin, data, (800, 480))
    left, top, right = console_renderer.GAME_ART
    title, = [line for line in drawn if line.value == "Project Zomboid" and line.size >= 20]
    column = [y for y in range(200, 480) if image.getpixel((left, y)) == (235, 235, 225)]
    # Whole from the heading to just above the title, and nothing of it past its sides.
    assert column == list(range(top, column[-1] + 1)) and title.box[1] - 14 < column[-1] < title.box[1]
    assert image.crop((left, top, right, column[-1] + 1)).getcolors() == [(right * len(column), (235, 235, 225))]
    assert image.getpixel((right, top + 5)) == DEFAULT_PALETTE["canvas"]


def test_the_art_is_reflected_under_the_words_to_the_pages_foot(plugin, data, drawn, monkeypatch):
    monkeypatch.setattr(console_renderer, "game_palette", lambda _art: None)

    def titled(_data, _appid, size):
        # A title in green, and a picture whose left half is red.
        bare = Image.new("RGB", size, (30, 60, 220))
        bare.paste((220, 40, 30), (0, 0, size[0] // 2, size[1]))
        art = bare.copy()
        art.paste((0, 255, 0), (size[0] - 110, size[1] - 40, size[0] - 10, size[1] - 5))
        return art, bare

    monkeypatch.setattr(plugin, "_game_title_art", titled)
    image = render_console(plugin, data, (800, 480))
    left, top, right = console_renderer.GAME_ART
    foot = next(y for y in range(top, 480) if image.getpixel((2, y)) != (220, 40, 30))
    title, = [line for line in drawn if line.value == "Project Zomboid" and line.size >= 20]
    assert foot < title.box[1]
    # Each side keeps its colour down to the last row, and grows darker.
    for x, channel in ((2, 0), (right - 3, 2)):
        near, far = image.getpixel((x, foot + 1)), image.getpixel((x, 479))
        assert near[channel] == max(near) and far[channel] == max(far) and near[channel] > far[channel] > 40
    # The title is not repeated upside down, and nothing passes the picture's side.
    assert all(green < max(red, blue) for red, green, blue in
               image.crop((right - 12, foot, right, 480)).get_flattened_data())
    assert image.crop((right, foot, right + 1, 480)).getcolors() == [(480 - foot, DEFAULT_PALETTE["canvas"])]


def test_white_words_stand_clear_on_the_reflection_of_a_white_picture():
    from plugins.steam_profile_dashboard.reflection import LIGHT, reflection

    water = reflection(Image.new("RGB", (306, 60), (255, 255, 255)), 130, (6, 10, 14))
    # Taller than the picture itself, and whole.
    assert water.size == (306, 130) and max(water.convert("L").getextrema()) <= LIGHT[0] + 12
    dark = reflection(Image.new("RGB", (306, 60)), 130, (6, 10, 14))
    assert max(dark.convert("L").getextrema()) <= 14


# --- hours -----------------------------------------------------------------------------------


def _rows(plugin, data):
    return console_renderer.hour_rows(plugin, data, console_renderer._recent_games(plugin, data))


def test_recent_and_most_played_games_are_one_list_by_total_hours(plugin, data):
    rows = _rows(plugin, data)
    assert [row["appid"] for row in rows] == ["1454400", "730", "431960", "292030", "1867240", "3751260", "108600"]
    assert [row["playing"] for row in rows] == [False] * 6 + [True]


def test_a_game_both_recent_and_most_played_has_one_row(plugin, data, drawn):
    data["recent_games"][0]["playtime_forever"] = data["owned_games"][-1]["playtime_forever"] = 39035
    rows = _rows(plugin, data)
    assert [row["appid"] for row in rows].count("108600") == 1 and rows[0]["appid"] == "108600"
    # The third most played game gives way, and nothing else does.
    assert len(rows) == 6
    render_console(plugin, data, (800, 480))
    assert words(drawn, HOURS_COLUMN).count("651h") == 1


def test_a_row_has_its_own_games_hours_never_the_accounts(plugin, data, drawn):
    data["profile"].update(gameid="777777", gameextrainfo="New Release")
    rows = _rows(plugin, data)
    # Without public hours it stands last, whatever it is.
    assert rows[-1] == {"appid": "777777", "name": "New Release", "fortnight": None, "total": None, "last": None,
                        "playing": True}
    render_console(plugin, data, (800, 480))
    assert "—" in words(drawn, HOURS_COLUMN) and "近2周 —" in words(drawn, HOURS_COLUMN)
    assert "47h" not in words(drawn, HOURS_COLUMN) and "1492h" not in words(drawn, HOURS_COLUMN)


def test_a_live_game_without_an_appid_is_marked_by_its_name(plugin, data):
    data["profile"] = {"personaname": "AshenOne", "personastate": 1, "gameextrainfo": "WARDOGS"}
    assert [row["name"] for row in _rows(plugin, data) if row["playing"]][:1] == ["WARDOGS"]


@pytest.mark.parametrize("count", [1, 2, 3, 4, 7])
def test_fewer_games_stand_larger_and_the_list_keeps_inside_the_page(plugin, data, drawn, count):
    if count < 7:
        _few_games(count)(data)
    render_console(plugin, data, (800, 480))
    totals = [line for line in drawn if line.value.endswith("h") and line.box[0] > HOURS_COLUMN[0]
              and line.box[2] > HOURS_COLUMN[1] - 4 and line.box[2] <= HOURS_COLUMN[1] + 1 and line.box[1] > 215]
    assert len(totals) == count
    assert {line.size for line in totals} == {24 if count <= 3 else 20 if count == 4 else 15}
    assert totals[-1].box[3] < 476
    ranks = [line.value for line in drawn if line.box[2] < HOURS_COLUMN[0] + 22 and line.box[0] >= HOURS_COLUMN[0]
             and line.value.isdigit() and line.box[1] > 215]
    assert ranks == [str(index + 1) for index in range(count)]


def _list_facts(data):
    data["updated_at"] = "2026-12-22 14:10"
    data["list_facts"] = {
        "1454400": {"achievements": {"total": 622, "unlocked": 512}, "players": 9376},
        "730": {"achievements": {"total": 1, "unlocked": 1}, "players": 1063953},
        "431960": {"achievements": None, "players": 94693}, "108600": {"achievements": {"total": 48, "unlocked": 17}, "players": 0}}
    stamps = {"1454400": datetime(2024, 3, 9, 20), "431960": datetime(2026, 12, 11, 20), "730": datetime(1970, 1, 2)}
    for game in data["owned_games"]:
        if str(game["appid"]) in stamps:
            game["rtime_last_played"] = int(stamps[str(game["appid"])].timestamp()) if game["appid"] != 730 else 86400


def test_four_games_stand_on_their_art_with_what_is_known_of_each(plugin, data, drawn):
    _list_facts(data)
    data["recent_games"] = data["recent_games"][:1]
    data["profile"] = {"personaname": "AshenOne", "personastate": 1}
    image = render_console(plugin, data, (800, 480))
    said = words(drawn, HOURS_COLUMN)
    # Not played these two weeks: the day it last was, with its year unless that is this one.
    assert "上次 2024/03/09" in said and "上次 12/11" in said
    # Steam's 1970 stands for "before it kept count".
    assert not any("1970" in line for line in said) and "近2周 —" in said
    assert {"512/622", "1/1", "17/48", "9376人在玩", "106万人在玩", "9.5万人在玩"} <= set(said)
    # No achievements and no players are no zeros.
    assert not any(line.startswith("0") for line in said if line != "0h")
    # The art reaches each row's very edges, at the page's own rounding: nothing fades into the page.
    left, right = HOURS_ART
    for index in range(4):
        y = 218 + index * 66 + 1
        page, first, last = (image.getpixel((x, y)) for x in (left - 2, left, right - 1))
        assert first == last != page


def test_seven_games_keep_one_line_of_facts_each(plugin, data, drawn):
    _list_facts(data)
    render_console(plugin, data, (800, 480))
    said = words(drawn, HOURS_COLUMN)
    assert {"上次 2024/03", "512/622", "近2周 21h"} <= set(said)


def test_games_saved_before_the_list_knew_more_still_draw(plugin, data, drawn):
    data["list_facts"] = {"730": None, "1454400": {"achievements": "x", "players": "many"}}
    render_console(plugin, data, (800, 480))
    assert "近2周 —" in words(drawn, HOURS_COLUMN)


def test_the_row_of_the_game_being_played_says_so(plugin, data, drawn):
    render_console(plugin, data, (800, 480))
    assert words(drawn, HOURS_COLUMN).count("正在玩") == 1


# --- friends ---------------------------------------------------------------------------------


@pytest.mark.parametrize("height", [264, 260, 200, 142, 84])
@pytest.mark.parametrize("more", [0, 5])
@pytest.mark.parametrize("count", range(1, 16))
def test_the_friends_plan_fits_the_column_and_gives_everyone_a_place(count, more, height):
    singles, pairs, lines, (_size, across, _step, line_height) = console_renderer._friend_plan(count, more, height)
    assert singles * console_renderer.FRIEND_ROW_H <= height
    assert pairs * console_renderer.FRIEND_PAIR_H + lines * line_height <= height
    assert singles + pairs * 2 + lines * across >= count + bool(more)


def test_friends_get_names_before_portraits_alone_and_large_portraits_before_small():
    large, small = console_renderer.FRIEND_FACES
    assert console_renderer._friend_plan(6, 0, 260) == (6, 0, 0, large)
    assert console_renderer._friend_plan(9, 0, 260) == (0, 5, 0, large)
    assert console_renderer._friend_plan(8, 0, 84) == (0, 0, 2, large)
    assert console_renderer._friend_plan(12, 0, 84) == (0, 0, 2, small)
    assert console_renderer._friend_plan(13, 0, 142) == (0, 2, 2, small)


@pytest.mark.parametrize("playing, online", [(0, 1), (0, 6), (0, 9), (1, 9), (2, 6), (3, 7), (3, 15), (0, 15), (5, 5)])
def test_everyone_online_has_a_portrait_and_a_missing_one_keeps_its_place(
        plugin, data, drawn, monkeypatch, playing, online):
    friends = crowd(data, playing, online)
    batches, faces = [], []
    original_load, original_face = console_renderer.load_mosaic_avatars, _Console._face
    monkeypatch.setattr(console_renderer, "load_mosaic_avatars", lambda owner, records, size: (
        batches.append((len(records), size)), original_load(owner, records[1:], size))[1])
    monkeypatch.setattr(_Console, "_face", lambda self, friend, *args, **kwargs: (
        faces.append(friend["steamid"]), original_face(self, friend, *args, **kwargs))[1])
    render_console(plugin, data, (800, 480))
    assert batches == [(online, 46)]
    assert sorted(faces) == sorted(friend["steamid"] for friend in friends)
    assert not any(value.startswith("+") for value in words(drawn))
    # The friend whose portrait is missing is an initial in the ring.
    assert words(drawn, FRIEND_COLUMN).count("F") == 1


def test_friends_beyond_the_portraits_are_counted(plugin, data, drawn, monkeypatch):
    crowd(data, 3, 40, listed=18)
    faces = []
    original = _Console._face
    monkeypatch.setattr(_Console, "_face", lambda self, friend, *args, **kwargs: (
        faces.append(friend["steamid"]), original(self, friend, *args, **kwargs))[1])
    render_console(plugin, data, (800, 480))
    assert f"+{40 - len(faces)}" in words(drawn)


def test_a_friend_in_a_game_has_the_games_icon_and_whole_name(plugin, data, drawn):
    data["friends"][3].update(gameid="1172470", gameextrainfo="Company of Heroes 3", remark="城",
                              _inkypi_friend_remark="城")
    render_console(plugin, data, (800, 480))
    assert ("icon", "1172470", console_renderer.FRIEND_GAME_ICON) in plugin.asset_calls
    names = words(drawn, FRIEND_COLUMN)
    assert "Company of Heroes 3" in names and "城" in names and "Friend 3" not in names
    # In a game comes first.
    assert names.index("城") < names.index("Friend 0")


def test_a_friends_words_stay_readable_over_bright_art(plugin, data, drawn, monkeypatch):
    monkeypatch.setattr(plugin, "_game_background",
                        lambda _data, _appid, size, zoom=1.0: Image.new("RGB", size, (245, 245, 235)))
    crowd(data, 1, 1)
    image = render_console(plugin, data, (800, 480))
    lines = [line for line in drawn if line.value in ("Friend 00", "Counter-Strike 2") and line.box[0] > FRIEND_COLUMN[0]]
    assert len(lines) == 2
    for line in lines:
        assert line.fill == WHITE and line.outline == 2
        left, top, right, bottom = line.box
        # Just above and below the words the bright art is held down to a dark grey ...
        around = [sum(image.getpixel((x, y))) / 3 for x in range(int(left), int(right), 3)
                  for y in (int(top) - 4, int(bottom) + 3)]
        assert max(around) < 60
    # ... and it is the same picture to every edge of its row.
    ends = {image.getpixel((x, y)) for x in (console_renderer.FRIEND_ART_LEFT, 799)
            for y in (console_renderer.FRIENDS_TOP, console_renderer.FRIENDS_TOP + console_renderer.FRIEND_PLAYING_H - 1)}
    assert len(ends) == 1 and 30 < sum(ends.pop()) / 3 < 60
    assert image.getpixel((799, console_renderer.FRIENDS_TOP - 1)) == image.getpixel((306, 300))


def test_a_friends_game_without_art_or_icon_keeps_ring_and_name(plugin, data, drawn, monkeypatch):
    monkeypatch.setattr(plugin, "_game_background", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(plugin, "_game_square_icon", lambda *_args: None)
    crowd(data, 1, 1)
    image = render_console(plugin, data, (800, 480))
    assert "Counter-Strike 2" in words(drawn, FRIEND_COLUMN)
    assert _has(image.crop((586, 218, 645, 290)), GREEN)


@pytest.mark.parametrize("presence, colour", [
    ({"personastate": 1}, STEAM_ONLINE), ({"personastate": 5}, STEAM_ONLINE), ({"personastate": "6"}, STEAM_ONLINE),
    ({"personastate": 2}, AWAY), ({"personastate": 3}, AWAY), ({"personastate": 4}, AWAY),
    ({"personastate": 3, "gameid": "730"}, GREEN), ({"personastate": 1, "gameextrainfo": "Game"}, GREEN),
])
def test_a_portraits_ring_is_the_friends_presence(plugin, presence, colour):
    console = _Console(plugin, {})
    friend = {"personaname": "F", **presence}
    with Image.new("RGBA", (46, 46), (*FACE, 255)) as avatar:
        console._face(friend, 300, 100, 34, {id(friend): avatar})
    assert _has(console.image.crop((296, 96, 338, 138)), colour)
    assert console.image.getpixel((317, 117)) == FACE


@pytest.mark.parametrize("playing, others, top", [(0, 5, 218), (0, 9, 218), (2, 6, 218 + 2 * 58)])
def test_the_hours_night_scene_stands_behind_the_friends_who_are_not_playing(
        plugin, data, drawn, monkeypatch, playing, others, top):
    monkeypatch.setattr(plugin, "_game_background",
                        lambda _data, _appid, size, zoom=1.0: Image.new("RGB", size, (90, 20, 20)))
    crowd(data, playing, others)
    image = render_console(plugin, data, (800, 480))
    # To the screen's edge and foot, and only from where no game's art stands.
    assert len(image.crop((790, top, 800, 480)).getcolors(1 << 16)) > 100
    assert playing == 0 or len(image.crop((790, 218, 800, 218 + 54)).getcolors(1 << 16)) == 1
    # Held down for the words, which are all outlined on it.
    scene = image.crop((740, top, 800, 480)).convert("L").resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    assert 8 < scene < 90
    names = [line for line in drawn if line.box[0] > FRIEND_COLUMN[0] and line.box[1] > 218 and len(line.value) > 2]
    assert names and all(line.outline == 2 for line in names)


def test_an_empty_column_gets_the_hours_quiet_scene(plugin, data):
    data.update(friends=[], online_friend_count=0)
    first, second = (render_console(plugin, dict(data, updated_at=f"2026-12-22 {hour}:10"), (800, 480))
                     .crop((640, 320, 800, 440)) for hour in ("10", "11"))
    assert len(first.getcolors(1 << 16)) > 500
    assert ImageChops.difference(first, second).getbbox() is not None


# --- the plugin around it --------------------------------------------------------------------


def test_official_asset_budget_covers_the_page(tmp_path):
    plugin = SteamProfileDashboard({"id": "steam_profile_dashboard"})
    plugin._cache_dir = lambda: tmp_path
    # The hours list 7 (the focus game among them) + three friends' games and spare.
    assert plugin._official_game_assets().max_games >= 12


def test_style_version_moves_on_while_previous_cache_stays_compatible():
    from plugins.steam_profile_dashboard.steam_profile_dashboard import (
        STEAM_CACHED_DISPLAY_COMPATIBLE_STYLES,
        STEAM_DASHBOARD_STYLE_VERSION,
    )

    assert STEAM_DASHBOARD_STYLE_VERSION == "midnight-console-region-lights-v59"
    # The device redraws from what the released version saved until its next refresh.
    assert STEAM_CACHED_DISPLAY_COMPATIBLE_STYLES[:3] == (
        "midnight-console-reflected-art-v58", "midnight-console-larger-avatar-v57",
        "midnight-console-title-on-hero-v56")
    assert STEAM_DASHBOARD_STYLE_VERSION not in STEAM_CACHED_DISPLAY_COMPATIBLE_STYLES


def test_equipped_profile_background_becomes_a_still_image_record():
    record = SteamProfileDashboard._profile_background_record({"response": {"profile_background": {
        "image_large": "items/1091500/2f2692d068cb37afb353e8577b2c039da9fe7944.jpg",
        "movie_webm": "items/1091500/994eb96bd85c1204e49f38da6e8e90180bdb93c4.webm",
        "item_title": "Consumerism"}}})

    assert record == {"url": "https://shared.akamai.steamstatic.com/community_assets/images/items/1091500/"
                             "2f2692d068cb37afb353e8577b2c039da9fe7944.jpg", "name": "Consumerism",
                      "slot": "profile_background"}
    for equipped in ({}, {"response": {"profile_background": {}}},
                     {"response": {"profile_background": {"image_large": "https://evil.example/x.jpg"}}}):
        assert SteamProfileDashboard._profile_background_record(equipped) is None


def test_equipped_mini_profile_background_is_preferred():
    record = SteamProfileDashboard._profile_background_record({"response": {
        "profile_background": {"image_large": "items/1091500/2f2692d068cb37afb353e8577b2c039da9fe7944.jpg"},
        "mini_profile_background": {"image_large": "items/1999520/b48f1a22a3752a3fd66c056b0728bcf3b67e740e.jpg",
                                    "item_title": "Multicato"},
    }})

    assert record["slot"] == "mini_profile_background"
    assert record["name"] == "Multicato"
    assert record["url"].endswith("items/1999520/b48f1a22a3752a3fd66c056b0728bcf3b67e740e.jpg")
    # An invalid mini background falls back to the profile background.
    fallback = SteamProfileDashboard._profile_background_record({"response": {
        "profile_background": {"image_large": "items/1091500/2f2692d068cb37afb353e8577b2c039da9fe7944.jpg"},
        "mini_profile_background": {"image_large": "https://evil.example/x.jpg"},
    }})
    assert fallback["slot"] == "profile_background"


@pytest.mark.parametrize("more", [17, -26])
def test_a_store_header_shown_whole_moves_the_lines_under_it(plugin, data, drawn, monkeypatch, more):
    monkeypatch.setattr(console_renderer, "game_palette", lambda _art: None)
    sizes = []

    def page(extra):
        drawn.clear()
        monkeypatch.setattr(plugin, "_game_title_art", lambda _data, _appid, size: (
            sizes.append(size) or (Image.new("RGB", (size[0], size[1] + extra), (235, 235, 225)),) * 2))
        image = render_console(plugin, data, (800, 480))
        title, = [line for line in drawn if line.value == "Project Zomboid" and line.size >= 20]
        return image, title, max(line.box[3] for line in drawn if line.box[0] < 300)

    _image, before, _foot = page(0)
    image, title, foot = page(more)
    left, top, right = console_renderer.GAME_ART
    # The whole picture is there, and the name and all under it stand clear of it and of the page's foot.
    height = sizes[0][1] + more
    assert image.crop((left, top, right, top + height)).getcolors() == [(right * height, (235, 235, 225))]
    assert top + height + 2 <= title.box[1] <= top + height + 16 and foot <= 476
    assert (title.box[1] > before.box[1]) is (more > 0)
