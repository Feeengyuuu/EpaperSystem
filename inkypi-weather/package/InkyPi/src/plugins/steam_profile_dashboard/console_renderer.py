"""The Steam profile page, composed from live data and original Steam artwork.

A banner says who: the owner's framed avatar, name, six figures and the level as a rank, on
their mini profile background. Three columns under it say what: the game being played (or
the latest one), every listed game by its hours, and the friends online now.

All geometry is authored at the physical 800 x 480 display resolution.  Game
artwork and independent icons are resolved by AppID by the provider; this module
does not contain game-specific images, names, or network requests.
"""

import colorsys
from contextlib import ExitStack
from datetime import datetime
import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat

from plugins.steam_profile_dashboard.avatar_frame import AVATAR_BOX, AVATAR_SIZE, OVERLAY_SIZE
from plugins.steam_profile_dashboard.friend_avatars import MOSAIC_PORTRAITS, load_mosaic_avatars
from plugins.steam_profile_dashboard.rank_ladder import TIERS, rank_border, rank_for
from plugins.steam_profile_dashboard.reflection import reflection
from plugins.steam_profile_dashboard.sidebar_assets import sidebar_asset


SIZE = (800, 480)
# Small type is this white at full strength; colour stays on solid shapes and large figures.
WHITE = (250, 249, 247)
GREEN = (129, 237, 105)
# Steam's presence colours for an avatar's ring: online blue, away or busy amber (in a game: GREEN).
STEAM_ONLINE = (87, 203, 222)
AWAY = (234, 176, 72)
# The first three by hours, then everyone else; the gold also marks the rarest achievement.
MEDALS = ((249, 202, 77), (196, 212, 226), (222, 160, 96))
PLAIN = (222, 214, 206)

# Every picture on the page fills its box to a clean edge; none fades into the page. Only the focus
# game's art goes on below its own, as its reflection under the words.
# The banner's profile background is never stronger than this, nor
# lighter on average (0-255) than this under the type.
BANNER_BOX = (0, 0, 800, 186)
BANNER_STRENGTH = 0.42
BANNER_LIGHT = 40
# The avatar with its frame fills this much of the banner; the photo's own side stays in this range,
# so a heavy frame does not shrink it and a slight one does not outgrow the photo.
AVATAR_ROOM = (204, 186)
AVATAR_SIDES = (150, 172)
NAME_X, NAME_RIGHT, NAME_Y = 212, 520, 37
# From one of the six figures to the next.
FIGURE_PITCH = 105
EMBLEM_ORIGIN, EMBLEM_SIZE = (526, 2), 142
RANK_X, RANK_RIGHT = 676, 788
LADDER_BOX = (545, 780, 151)

# The three columns' headings stand on one line; each column's type keeps inside its x range.
HEADING_Y = 202
# Each region stands under a line of light in its own colour, thicker over the heading and shining
# down behind it. The line passes from one region's colour into the next one's over JOINT_BLEND to
# each side of the joint, a small gem, from which a fainter light comes down between the two.
REGIONS = ((0, 306), (312, 574), (580, 800))
LIGHT_TOP, LIGHT_FOOT, LIGHT_THICK, LIGHT_THIN = 186, 218, 5, 2
LIGHT_SHINE = 0.34
JOINT_BLEND, JOINT_CLEAR = 22, 12
GAME_COLUMN = (16, 292)
HOURS_COLUMN = (318, 570)
FRIEND_COLUMN = (586, 796)
# The focus game's art: left, top, right; it ends this far above the title, which stands on the
# art's reflection with everything under it.
GAME_ART = (0, 218, 306)
GAME_ART_GAP = 9
GAME_ART_SHARED = 0.85
# A hero without its title is moved in on by this much: its subject would stand small otherwise.
GAME_ART_ZOOM = 1.25
GAME_ICON = 46
# Between two facts on one line of a listed game.
FACT_SPACE = 8
# The last line of the column stands here; the lines above it are this far apart.
FOOT_Y, FACT_GAP = 450, 26
HOURS_TOP, HOURS_HEIGHT = 218, 264
# A listed game's art fills its row, between the focus game's picture and the friends' ones, with
# a strip of page under it. It is dimmed for the type like a friend's row.
HOURS_ART = (312, 574)

FRIENDS_TOP, FRIENDS_BOTTOM = 218, 482
FRIEND_PLAYING_ROWS = 3
FRIEND_PLAYING_PITCH, FRIEND_PLAYING_H = 58, 54
FRIEND_PLAYING_AVATAR = 42
FRIEND_GAME_ICON = 16
# Pictures in the friends' column run from here to the screen's edge. A row's game art is at most this
# strong, and dimmed until its average lightness under the words is FRIEND_TEXT_LIGHT, so white type
# keeps its edges on the six-colour panel.
FRIEND_ART_LEFT = 580
FRIEND_ART_STRENGTH = 0.9
FRIEND_TEXT_LIGHT = 40
# A name takes a second line before it gets hard to read.
FRIEND_NAME_STEPS = ((1, 14), (1, 13), (1, 12), (2, 11), (2, 10))
# Everyone else: a row each with name and state, two to a line with the name, or portraits alone.
FRIEND_ROW_H, FRIEND_PAIR_H = 42, 40
# Portraits alone, as (size, how many to a line, step across, line height); the small ones are for
# a crowd that would not all have a place otherwise.
FRIEND_FACES = ((34, 4, 52, 42), (22, 6, 35, 27))
# Night scenes behind the friends who are not on a game's art, one per hour in turn. Each is lit up or
# dimmed to this average lightness (0-255), brightened at most this many times.
FRIEND_BACKDROP_DIR = Path(__file__).resolve().parent / "assets" / "friend_backdrops"
FRIEND_BACKDROPS = ("desk", "valley", "alley", "nebula")
FRIEND_BACKDROP_LEAST = 40
FRIEND_BACKDROP_LIGHT, FRIEND_BACKDROP_GAIN = 40, 2.0


def _palette(hue):
    """The page's colours in one hue: a near-black canvas, two quiet surfaces, and a light accent for
    headings and bars."""
    def tone(saturation, value):
        return tuple(round(channel * 255) for channel in colorsys.hsv_to_rgb(hue, saturation, value))

    return {"canvas": tone(0.45, 0.06), "surface": tone(0.42, 0.16), "line": tone(0.42, 0.36),
            "accent": tone(0.48, 1.0)}


# Steam's blue; a game's own hue replaces it when its artwork has one (game_palette).
DEFAULT_PALETTE = _palette(202 / 360)


def game_palette(art):
    """The palette in the hue of a game's artwork, or None when the art has no clear colour.

    The art is reduced to eight swatches; swatches of nearby hue pool their weight (share of
    the picture x saturation x brightness), and the heaviest family gives the hue.
    """
    if art is None:
        return None
    small = art.convert("RGB").resize((48, 27), Image.Resampling.BILINEAR)
    quantized = small.quantize(colors=8, method=Image.Quantize.MEDIANCUT)
    swatches = quantized.getpalette()
    tinted = []
    for count, index in quantized.getcolors() or []:
        red, green, blue = swatches[index * 3:index * 3 + 3]
        hue, saturation, value = colorsys.rgb_to_hsv(red / 255, green / 255, blue / 255)
        if value >= 0.15 and saturation >= 0.15:
            tinted.append((hue, count * saturation * (0.4 + value)))

    def near(a, b):
        return min(abs(a - b), 1 - abs(a - b)) <= 0.06

    family = max(([swatch for swatch in tinted if near(swatch[0], centre[0])] for centre in tinted),
                 key=lambda members: sum(weight for _hue, weight in members), default=[])
    # A hue needs a real share of the picture, not a few highlight pixels.
    if sum(weight for _hue, weight in family) < 48 * 27 * 0.05:
        return None
    x = sum(weight * math.cos(2 * math.pi * hue) for hue, weight in family)
    y = sum(weight * math.sin(2 * math.pi * hue) for hue, weight in family)
    return _palette((math.atan2(y, x) / (2 * math.pi)) % 1.0)


def _between(first, second, share):
    """The colour ``share`` (kept within 0-1) of the way from ``first`` to ``second``."""
    share = min(1.0, max(0.0, share))
    return tuple(round(one + (two - one) * share) for one, two in zip(first, second))


def _appid(value):
    return str(value or "").strip()


def _number(value):
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _value(value):
    return "—" if value is None else str(value)


def _hours(minutes):
    if minutes is None:
        return "—"
    # Match the provider's TOP 3 and existing dashboard rounding convention.
    return f"{int(round(_number(minutes) / 60))}h"


def _short_time(minutes):
    """A fortnight's play: whole hours, and minutes below one."""
    if minutes is not None and 0 < _number(minutes) < 60:
        return f"{_number(minutes)}分"
    return _hours(minutes)


def _last_played(stamp, updated_at):
    """The day a game was last played, with its year unless that is the page's own; "" when unknown.
    Steam gives 0, or a day in 1970, for a game played before it kept count."""
    if type(stamp) is not int or stamp < 1_000_000_000:
        return ""
    day = datetime.fromtimestamp(stamp)
    same_year = str(updated_at or "")[:4] == f"{day:%Y}"
    return f"{day:%m/%d}" if same_year else f"{day:%Y/%m/%d}"


def _people(count):
    """9376 as it is, 94693 as "9.5万", 1063953 as "106万"."""
    count = _number(count)
    if count < 10_000:
        return f"{count}人"
    return f"{count / 10_000:.1f}万人" if count < 995_000 else f"{round(count / 10_000)}万人"


def _game_minutes(data, appid, field):
    """A current-game row must never inherit the whole account's playtime."""
    wanted = _appid(appid)
    if not wanted:
        return None
    # Recent records are authoritative for the two-week field.  Owned records
    # can supply the lifetime field when a live game is absent from the recent API.
    for collection in ("recent_games", "owned_games"):
        for game in data.get(collection, []) or []:
            if _appid(game.get("appid")) == wanted and field in game:
                return game.get(field)
    spotlight = data.get("spotlight_game") or {}
    if _appid(spotlight.get("appid")) == wanted:
        return spotlight.get(field)
    return None


def _news_label(news):
    """The latest announcement's day: "10/28 更新" for patch notes, "10/28 公告" otherwise."""
    if not isinstance(news, dict) or not isinstance(news.get("date"), int) or news["date"] <= 0:
        return ""
    day = datetime.fromtimestamp(news["date"]).strftime("%m/%d")
    return f"{day} {'更新' if news.get('patch') else '公告'}"


def _game_progress(data, appid):
    """The saved progress record when it is for this game, else {}."""
    progress = data.get("game_progress")
    if not isinstance(progress, dict) or not appid or _appid(progress.get("appid")) != _appid(appid):
        return {}
    return progress


def _recent_games(plugin, data):
    """Use the existing selection policy, without repeating the live game."""
    items, seen = [], set()
    for item in plugin._recent_items(data):
        appid = _appid(item.get("appid"))
        if not item.get("name") or (appid and appid in seen):
            continue
        if appid:
            seen.add(appid)
        items.append(item)
        if len(items) == 4:
            break
    # _recent_items may count a duplicate live game toward its four-row limit.
    # Fill only with other actual recent games, then the existing owned fallback.
    candidates = list(data.get("recent_games") or [])
    candidates += sorted(
        data.get("owned_games") or [],
        key=lambda game: _number(game.get("playtime_forever")),
        reverse=True,
    )
    for game in candidates:
        if len(items) == 4:
            break
        appid = _appid(game.get("appid"))
        if not appid or appid in seen:
            continue
        name = plugin._display_game_name(data, appid, game.get("name"))
        if name:
            items.append({"appid": appid, "name": name})
            seen.add(appid)
    return items


def _focus(plugin, data, recent):
    """The game the page is about: the one being played, else the most recent, else a favourite."""
    profile = data.get("profile") or {}
    if profile.get("gameid") or profile.get("gameextrainfo"):
        appid = profile.get("gameid")
        return {"appid": appid, "playing": True, "favorite": False,
                "name": plugin._display_game_name(data, appid, profile.get("gameextrainfo"))}
    game = next(iter(recent), None) or data.get("spotlight_game") or {}
    appid = game.get("appid")
    recent_ids = {_appid(item.get("appid")) for item in data.get("recent_games") or []}
    return {"appid": appid, "playing": False, "favorite": bool(appid and _appid(appid) not in recent_ids),
            "name": game.get("name") or "暂无公开游戏"}


def hour_rows(plugin, data, recent=None):
    """The recent and favourite games and the three most played as one list, the most played
    first; a game without public hours stands last."""
    recent = _recent_games(plugin, data) if recent is None else recent
    profile = data.get("profile") or {}
    current = _appid(profile.get("gameid"))
    live_name = "" if current or not profile.get("gameextrainfo") else plugin._display_game_name(
        data, None, profile.get("gameextrainfo"))
    rows, seen = [], set()
    for item in [*recent, *plugin._top_game_items(data)[:3]]:
        appid, name = _appid(item.get("appid")), item.get("name")
        if not name or (appid or name) in seen:
            continue
        seen.add(appid or name)
        rows.append({"appid": appid, "name": name,
                     "fortnight": _game_minutes(data, appid, "playtime_2weeks"),
                     "total": _game_minutes(data, appid, "playtime_forever"),
                     "last": _game_minutes(data, appid, "rtime_last_played"),
                     "playing": appid == current if current else bool(live_name and name == live_name)})
    return sorted(rows, key=lambda row: -1 if row["total"] is None else _number(row["total"]), reverse=True)


def _friend_plan(count, more, height):
    """How ``count`` friends stand in ``height``: rows of one, pairs with names, lines of portraits
    and those portraits' kind (FRIEND_FACES).

    Everyone has a place while that is possible, with a name for as many as it allows;
    ``more`` says a "+N" needs a place too.
    """
    if not more and count <= height // FRIEND_ROW_H:
        return count, 0, 0, FRIEND_FACES[0]
    places = count + bool(more)
    for faces in FRIEND_FACES:
        _size, across, _step, line_height = faces
        for pairs in range(min(height // FRIEND_PAIR_H, math.ceil(count / 2)), -1, -1):
            lines = (height - pairs * FRIEND_PAIR_H) // line_height
            if min(count, pairs * 2) + lines * across >= places:
                return 0, pairs, math.ceil(max(0, places - pairs * 2) / across), faces
    return 0, 0, height // line_height, faces


def avatar_place(frame):
    """(the photo's side, the tile's corner) that show ``frame`` as large as AVATAR_ROOM and AVATAR_SIDES
    allow. A frame drawn as cut by the screen's left or top edge stays on that edge; else it stands midway."""
    shown = Image.new("L", OVERLAY_SIZE)
    shown.paste(frame.mask, AVATAR_BOX[:2])
    left, top, right, bottom = ImageChops.lighter(shown, frame.image.getchannel("A")).point(
        lambda alpha: 255 if alpha > 40 else 0).getbbox()
    fitting = min(AVATAR_ROOM[0] / (right - left), AVATAR_ROOM[1] / (bottom - top))
    side = round(min(max(AVATAR_SIDES[0], AVATAR_SIZE * fitting), AVATAR_SIDES[1]))
    scale = side / AVATAR_SIZE

    def corner(start, end, room):
        spare = room - (end - start) * scale
        return round(0 if start == 0 and spare >= 0 else spare / 2 - start * scale)

    # A frame too wide even so runs off the screen's edge, never into the name.
    x = corner(left, right, AVATAR_ROOM[0])
    return side, (min(x, round(AVATAR_ROOM[0] - right * scale)) if left == 0 else x, corner(top, bottom, AVATAR_ROOM[1]))


def _strength(image, light, most):
    """How strong ``image`` may stand on the dark page for an average lightness of ``light``."""
    mean = ImageStat.Stat(image.convert("L")).mean[0]
    return min(most, light / mean) if mean else most


class _Console:
    def __init__(self, plugin, data, palette=None):
        self.plugin = plugin
        self.data = data
        self.c = palette or DEFAULT_PALETTE
        self.image = Image.new("RGB", SIZE, self.c["canvas"])
        self.draw = ImageDraw.Draw(self.image)
        self.fonts = {}

    # --- drawing -----------------------------------------------------------------------------

    def font(self, size, bold=False):
        key = (size, bold)
        if key not in self.fonts:
            self.fonts[key] = self.plugin._font(size, bold=bold)
        return self.fonts[key]

    def width(self, value, size, bold=False):
        return self.draw.textlength(str(value), font=self.font(size, bold))

    def text(self, xy, value, size=13, bold=False, fill=WHITE, anchor="lm", outline=0):
        """One line of type; returns its right edge. ``outline`` strokes it in the page's dark."""
        value = str(value)
        self.draw.text(xy, value, font=self.font(size, bold), fill=fill, anchor=anchor,
                       stroke_width=outline, stroke_fill=self.c["canvas"])
        span = self.width(value, size, bold)
        return xy[0] + {"l": span, "m": span / 2, "r": 0}[anchor[0]]

    def fit(self, value, width, steps, bold=False):
        """The first (lines, size) of ``steps`` the whole text fits in without breaking a word, else
        with words broken where a line is full, as (size, its lines); only a text too long for
        every step is cut."""
        value = " ".join(str(value or "").split())
        for anywhere in (False, True):
            for lines, size in steps:
                wrapped, whole = self._wrap(value, self.font(size, bold), width, anywhere)
                if len(wrapped) <= lines and (whole or anywhere):
                    return size, wrapped
        last = wrapped[lines - 1]
        while last and self.width(last + "…", size, bold) > width:
            last = last[:-1]
        return size, [*wrapped[:lines - 1], last.rstrip() + "…"]

    def _wrap(self, text, font, width, anywhere=False):
        """``text`` in lines of ``width``, and whether every word stayed whole. Lines break at a space
        near their end, inside a run-together name (SilverFox, Night_Owl) or between Chinese
        characters; with ``anywhere``, wherever they are full."""
        result, line, whole = [], "", True
        for character in text:
            if not line or self.draw.textlength(line + character, font=font) <= width:
                line += character
                continue
            split = len(line)
            if not anywhere:
                following = line[1:] + character
                split = next((at for at in range(len(line), 0, -1) if self._breaks(line[at - 1], following[at - 1])), 0)
                space = line.rfind(" ") + 1
                if len(line) // 2 < space < split <= space + 5:
                    split = space
                whole = whole and bool(split)
                split = split or len(line)
            result.append(line[:split].rstrip())
            line = (line[split:] + character).lstrip()
        if line:
            result.append(line.rstrip())
        return result or [""], whole

    @staticmethod
    def _breaks(before, after):
        if before == " " or after == " " or before in "_-":
            return True
        if not before.isascii() or not after.isascii():
            return after not in "，。、：；！？）》」』,.:;!?)"
        return before.islower() and after.isupper()

    def shape(self, box, paint):
        """Smooth-edged vector drawing: ``paint(pen, scale)`` draws in the box at ``scale`` times its size."""
        x, y, right, bottom = (round(edge) for edge in box)
        scale = 4
        tile = Image.new("RGBA", ((right - x) * scale, (bottom - y) * scale))
        paint(ImageDraw.Draw(tile), scale)
        # Averaged with its alpha, so an edge does not darken.
        tile = tile.convert("RGBa").resize((right - x, bottom - y), Image.Resampling.LANCZOS).convert("RGBA")
        self.image.paste(tile, (x, y), tile)

    def bar(self, x, y, right, share, height, colour):
        def paint(pen, scale):
            tall = height * scale - 1
            pen.rounded_rectangle((0, 0, (round(right) - round(x)) * scale - 1, tall), tall / 2, fill=self.c["line"])
            if share > 0:
                long = max(height, (right - x) * min(1, share)) * scale - 1
                pen.rounded_rectangle((0, 0, long, tall), tall / 2, fill=colour)
        self.shape((x, y, right, y + height), paint)

    def paste(self, image, xy):
        self.image.paste(image, (round(xy[0]), round(xy[1])), image if image.mode == "RGBA" else None)

    def picture(self, image, xy, strength=1.0):
        """``image`` with its corner at ``xy``, whole to its edges, as strong on the page as ``strength``."""
        self.image.paste(image.convert("RGB"), xy[:2], Image.new("L", image.size, round(255 * strength)))

    def symbol(self, name, x, y, size, colour):
        """A one-colour bundled symbol centred on the line ``y``."""
        symbol = sidebar_asset(name, size)
        if symbol is not None:
            self.image.paste(Image.new("RGB", symbol.size, colour), (round(x), round(y - size / 2)), symbol)

    def region_light(self, region, colour, heading_right):
        """A region's shine on the page behind its heading, and the thicker light over the heading."""
        left, right = REGIONS[region]
        size = (right - left, LIGHT_FOOT - LIGHT_TOP)
        down, along = Image.new("L", (1, size[1])), Image.new("L", (size[0], 1))
        down.putdata([round(255 * LIGHT_SHINE * (1 - y / size[1]) ** 2) for y in range(size[1])])
        along.putdata([round(255 * (1 - 0.75 * x / size[0])) for x in range(size[0])])
        self.image.paste(Image.new("RGB", size, colour), (left, LIGHT_TOP),
                         ImageChops.multiply(down.resize(size), along.resize(size)))
        # Slanted at its end, and at its start where it leaves a joint.
        start = left + JOINT_CLEAR if region else left
        end, slant = min(heading_right + 6, right) - start, LIGHT_THICK if region else 0
        self.shape((start, LIGHT_TOP, start + end, LIGHT_TOP + LIGHT_THICK), lambda pen, scale: pen.polygon(
            ((0, 0), (end * scale, 0), ((end - LIGHT_THICK) * scale, LIGHT_THICK * scale),
             (slant * scale, LIGHT_THICK * scale)), fill=colour))

    def region_lines(self, colours):
        """One line of light over all regions, its colour passing into the next region's at each joint,
        and a light coming down between every two, thinner and fainter towards the foot."""
        joints = [(before[1] + after[0]) // 2 for before, after in zip(REGIONS, REGIONS[1:])]
        for x in range(SIZE[0]):
            colour = colours[0]
            for joint, following in zip(joints, colours[1:]):
                colour = _between(colour, following, (x - joint) / (2 * JOINT_BLEND) + 0.5)
            for y in range(LIGHT_THIN):
                self.image.putpixel((x, LIGHT_TOP + y), colour)
        for joint, colour, following in zip(joints, colours, colours[1:]):
            both = _between(colour, following, 0.5)
            for y in range(LIGHT_TOP + LIGHT_THIN, SIZE[1]):
                depth = (y - LIGHT_TOP) / (SIZE[1] - LIGHT_TOP)
                for x, strength in ((-2, 0.45 * (1 - depth)), (-1, 1), (0, 1), (1, 0.45 * (1 - depth))):
                    self.image.putpixel((joint + x, y), _between(self.c["canvas"], both, strength * (1 - 0.8 * depth)))
            self.joint(joint, both)

    def joint(self, x, colour):
        """A lit gem where the lines meet, cut like the rank ladder's: a glow, dark setting, the colour
        and a bright heart."""
        y, reach = LIGHT_TOP + LIGHT_THIN / 2, 15
        glow = Image.new("L", (2 * reach, 2 * reach))
        glow.putdata([round(150 * max(0.0, 1 - math.hypot(across + 0.5 - reach, down + 0.5 - reach) / reach) ** 1.5)
                      for down in range(2 * reach) for across in range(2 * reach)])
        self.image.paste(Image.new("RGB", glow.size, colour), (x - reach, round(y) - reach), glow)

        def paint(pen, scale):
            middle = 10 * scale
            for half, fill in ((9, self.c["canvas"]), (7, colour), (3.2, WHITE)):
                half *= scale
                pen.polygon(((middle - half, middle), (middle, middle - half), (middle + half, middle),
                             (middle, middle + half)), fill=fill)
        self.shape((x - 10, round(y) - 10, x + 10, round(y) + 10), paint)

    def heading(self, column, symbol, value, colour=None):
        """A column's heading under its region's light; returns its right edge."""
        colour = colour or self.c["accent"]
        region = (GAME_COLUMN, HOURS_COLUMN, FRIEND_COLUMN).index(column)
        self.region_light(region, colour, column[0] + 26 + self.width(value, 18, True))
        self.symbol(symbol, column[0], HEADING_Y, 20, colour)
        return self.text((column[0] + 26, HEADING_Y), value, 18, True, colour)

    def icon(self, appid, x, y, size):
        icon = self.plugin._game_square_icon(self.data, appid, size) if appid else None
        if icon is not None:
            # Game logos sit straight on the page, without a frame.
            self.paste(icon, (x, y))
        else:
            # A neutral controller never borrows a different game's icon.
            inner = round(size * 0.8)
            self.symbol("heading_game", x + (size - inner) / 2, y + size / 2, inner, self.c["accent"])

    # --- the banner: who ---------------------------------------------------------------------

    def banner(self, focus):
        profile = self.data.get("profile") or {}
        self.profile_backdrop()
        self.framed_avatar(profile.get("avatarfull") or profile.get("avatarmedium") or profile.get("avatar"))
        self.name(profile.get("personaname") or "Steam User")
        self.symbol("steam", NAME_X + 2, 74, 15, WHITE)
        self.text((NAME_X + 23, 74), "STEAM PLAYER", 12)
        self.figures()
        self.rank()

    def profile_backdrop(self):
        """The owner's equipped mini profile (else profile) background behind the banner, sharp, and
        faint enough for the type on it; the page's quiet surface without one."""
        record = self.data.get("profile_background") or {}
        loader = getattr(self.plugin, "_profile_background_image", None)
        source = loader(record.get("url")) if loader is not None and record.get("url") else None
        size = (BANNER_BOX[2], BANNER_BOX[3])
        if source is None:
            self.picture(Image.new("RGB", size, self.c["surface"]), BANNER_BOX)
            return
        art = ImageOps.fit(source.convert("RGB"), size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.35))
        self.picture(art, BANNER_BOX, _strength(art, BANNER_LIGHT, BANNER_STRENGTH))

    def framed_avatar(self, url):
        """The avatar in the next frame of the rotation, as large as the banner takes the frame whole."""
        avatar_method = getattr(self.plugin, "_profile_avatar_image", self.plugin._avatar_image)
        next_frame = getattr(self.plugin, "_next_avatar_frame", None)
        frame = next_frame() if next_frame is not None else None
        if frame is None:
            avatar = avatar_method(url, AVATAR_ROOM[1])
            if avatar is not None:
                self.paste(avatar.convert("RGBA"), (0, 0))
            return
        side, (x, y) = avatar_place(frame)
        scale = side / AVATAR_SIZE
        avatar = avatar_method(url, side)
        tile = Image.new("RGBA", tuple(round(edge * scale) for edge in OVERLAY_SIZE))
        if avatar is not None:
            # The photo keeps its shape; the frame's opening decides what shows of it.
            tile.paste(avatar.convert("RGB"), tuple(round(edge * scale) for edge in AVATAR_BOX[:2]),
                       frame.mask.resize((side, side), Image.Resampling.LANCZOS))
        tile.alpha_composite(frame.image.convert("RGBa").resize(tile.size, Image.Resampling.LANCZOS).convert("RGBA"))
        # What a heavy frame has beyond the banner is cut at its foot and at the screen's edges.
        self.paste(tile.crop((max(0, -x), max(0, -y), tile.width, min(tile.height, BANNER_BOX[3] - y))), (max(0, x), max(0, y)))

    def name(self, persona):
        size, lines = self.fit(persona, NAME_RIGHT - NAME_X,
                               ((1, 37), (1, 33), (1, 29), (1, 25), (2, 21), (2, 18), (2, 16)), True)
        for index, line in enumerate(lines):
            self.text((NAME_X, NAME_Y + (index - (len(lines) - 1) / 2) * (size + 3)), line, size, True)

    def figures(self):
        data = self.data
        owned, recent, badges = data.get("owned_games") or [], data.get("recent_games") or [], data.get("badges") or {}
        game_count = data.get("game_count")
        # A private library lists no games at all: its hours are unknown, not nought.
        public = bool(owned or recent)
        for index, (symbol, label, value) in enumerate((
            ("games", "游戏", _value((len(owned) or None) if game_count is None else game_count)),
            ("friends", "好友", f"{_value(data.get('online_friend_count'))}/{_value(data.get('friend_count'))}"),
            ("recent", "近2周", _hours(sum(_number(game.get("playtime_2weeks")) for game in recent) if public else None)),
            ("total", "总计", _hours(sum(_number(game.get("playtime_forever")) for game in owned) if owned else None)),
            ("badges", "徽章", _value(len(badges.get("badges", [])) if badges else None)),
            ("xp", "XP", _value(badges.get("player_xp"))),
        )):
            x, y = NAME_X + index % 3 * FIGURE_PITCH, 94 + index // 3 * 38
            icon = sidebar_asset(symbol, 24)
            if icon is not None:
                self.paste(icon, (x, y + 6))
            self.text((x + 31, y + 8), label, 12)
            size, lines = self.fit(value, FIGURE_PITCH - 34, ((1, 18), (1, 16), (1, 14), (1, 12)), True)
            self.text((x + 31, y + 24), lines[0], size, True)

    def rank(self):
        """The level as a ranked tier: its emblem round the number, name, progress and the ladder."""
        level = self.data.get("level")
        rank = rank_for(level, self.data.get("badges"))
        known = level is not None
        x0, y0 = EMBLEM_ORIGIN
        emblem, hole = rank_border(rank.key, EMBLEM_SIZE)
        cx, cy, radius = hole or (EMBLEM_SIZE / 2, EMBLEM_SIZE / 2, EMBLEM_SIZE * 0.22)
        cx, cy = x0 + cx, y0 + cy

        def disc(pen, scale):
            pen.ellipse((0, 0, (2 * radius + 4) * scale, (2 * radius + 4) * scale), fill=self.c["canvas"],
                        outline=rank.color if emblem is None else None, width=3 * scale)
        # A dark disc fills the empty centre so the number reads over any backdrop.
        self.shape((cx - radius - 2, cy - radius - 2, cx + radius + 3, cy + radius + 3), disc)
        if emblem is not None:
            self.paste(emblem, (x0, y0))
        size, lines = self.fit(_value(level), 2 * radius - 4, ((1, 33), (1, 27), (1, 22), (1, 18), (1, 16), (1, 14)), True)
        self.text((cx, cy), lines[0], size, True, anchor="mm")
        if known:
            self.text((RANK_X, 22), rank.english, 12, True)
            end = self.text((RANK_X, 47), rank.name, 27, True, rank.color)
            self.text((end + 8, 48), rank.division, 24, True)
            y = 73
            if rank.lp is not None:
                self.bar(RANK_X, 70, RANK_RIGHT - 2, rank.lp / 100, 7, rank.color)
                self.text((RANK_X, 90), f"{rank.lp} LP", 14, True)
                y = 109
            if rank.next_name:
                size, lines = self.fit(f"距{rank.next_name} 差{rank.levels_to_next}级", RANK_RIGHT - RANK_X,
                                       ((1, 12), (1, 11), (1, 10)))
                self.text((RANK_X, y), lines[0], size)
        else:
            self.text((RANK_X, 22), "STEAM LEVEL", 12, True)
            self.text((RANK_X, 47), "未公开", 22, True)
        self.rank_ladder(rank if known else None)

    def rank_ladder(self, rank):
        """Ten tier pips: climbed tiers filled in their colours, the current one large."""
        left, right, y = LADDER_BOX
        step, large, small = (right - left) / (len(TIERS) - 1), 8, 4
        edge, reached = large + 2, rank.index if rank else -1

        def paint(pen, scale):
            def at(index):
                return (edge + index * step) * scale
            middle = edge * scale
            pen.line((at(0), middle, at(len(TIERS) - 1), middle), fill=self.c["line"], width=2 * scale)
            if rank:
                pen.line((at(0), middle, at(reached), middle), fill=rank.color, width=2 * scale)
            for index, tier in enumerate(TIERS):
                half = (large if index == reached else small) * scale
                pen.polygon(((at(index), middle - half), (at(index) + half, middle),
                             (at(index), middle + half), (at(index) - half, middle)),
                            fill=tier[4] if index <= reached else self.c["line"])
        self.shape((left - edge, y - edge, right + edge + 1, y + edge), paint)

    # --- the game of the page ----------------------------------------------------------------

    def game(self, focus):
        data, appid, playing = self.data, focus["appid"], focus["playing"]
        stale = bool(data.get("_cached_source_stale"))
        heading = ("当时在玩" if stale else "正在玩") if playing else ("游戏精选" if focus["favorite"] else "最近游玩")
        if stale:
            try:
                stamp = datetime.strptime(str(data.get("updated_at") or ""), "%Y-%m-%d %H:%M")
                label = f"缓存 {stamp:%m/%d %H:%M}"
            except ValueError:
                label = "缓存资料"
        else:
            label = "NOW PLAYING" if playing else ("LIBRARY FAVORITES" if focus["favorite"] else "RECENT ACTIVITY")
        end = self.heading(GAME_COLUMN, "heading_game", heading, GREEN if playing else None)
        self.text((end + 9, HEADING_Y + (1 if stale else 2)), label, 13 if stale else 10)

        # From the foot up: the achievements, the facts line, then the title.
        achievements = self._achievements(appid)
        rarest = self._rarest(achievements)
        fact_lines = (1 + (rarest["lines"] if rarest else 0)) if achievements else 0
        status_y = FOOT_Y - fact_lines * FACT_GAP - (10 if fact_lines else 0)
        left, right = GAME_COLUMN
        text_x = left + GAME_ICON + 10 if appid else left
        size, lines = self.fit(focus["name"], right + 10 - text_x,
                               ((1, 23), (1, 20), (2, 20), (2, 18), (3, 17), (4, 15)), True)
        line_height = size + 5
        last_y = status_y - 24 + (23 - size) / 4
        first_y = last_y - (len(lines) - 1) * line_height

        x, y, art_right = GAME_ART
        art_size = (art_right - x, round(first_y - size / 2 - GAME_ART_GAP - y))
        art = None
        if appid:
            titled = self.plugin._game_title_art(data, appid, art_size)
            if titled is None:
                art = bare = self.plugin._game_background(data, appid, art_size, zoom=GAME_ART_ZOOM)
            else:
                art, bare = titled
                # A store header is shown whole: the lines under it share what it is taller or shorter by.
                moved = round((art.height - art_size[1]) * GAME_ART_SHARED)
                first_y, status_y = first_y + moved, status_y + moved
        if art is not None:
            self.picture(art, (x, y))
            foot = y + art.height
            self.picture(reflection(bare, SIZE[1] - foot, self.c["canvas"]), (x, foot))
        else:
            # No art at all: the plain page with a quiet controller where the art would stand.
            self.symbol("heading_game", x + (art_size[0] - 110) / 2, (HEADING_Y + 14 + first_y - size) / 2, 110,
                        self.c["line"])
        if appid:
            self.icon(appid, left, round((first_y - size / 2 + status_y + 7) / 2 - GAME_ICON / 2), GAME_ICON)
        for index, line in enumerate(lines):
            self.text((text_x, first_y + index * line_height), line, size, True, outline=2)

        status = "游戏中" if playing else self.plugin._persona_text(data.get("profile") or {})[0]
        # The game's latest announcement takes the AppID's place once it is known.
        news = _news_label(_game_progress(data, appid).get("news"))
        detail = f"{status} · {news}" if news else (f"{status} · AppID {appid}" if appid else status)
        self.text((text_x, status_y), detail, 13, outline=2)
        if achievements:
            y = status_y + 10 + FACT_GAP
            self._achievement_bar(achievements, y)
            if rarest:
                self._rarest_line(rarest, y + FACT_GAP)

    def _achievements(self, appid):
        achievements = _game_progress(self.data, appid).get("achievements")
        return achievements if isinstance(achievements, dict) and _number(achievements.get("total")) else None

    def _achievement_bar(self, achievements, y):
        """Unlocked of all, on a bar in the page's hue, and the share."""
        left, right = GAME_COLUMN
        total = _number(achievements.get("total"))
        unlocked = min(_number(achievements.get("unlocked")), total)
        icon = sidebar_asset("badges", 17)
        if icon is not None:
            self.paste(icon, (left, y - 9))
        end = self.text((left + 24, y), "成就", 13, outline=2)
        end = self.text((end + 6, y), f"{unlocked}/{total}", 14, True, outline=2)
        share = f"{round(100 * unlocked / total)}%"
        self.text((right, y), share, 13, True, anchor="rm", outline=2)
        bar_right = right - self.width(share, 13, True) - 9
        self.bar(end + 10, y - 3, bar_right, unlocked / total, 6, self.c["accent"])

    def _rarest(self, achievements):
        """The rarest achievement unlocked, its name on the label's line or, when long, on its own."""
        rarest = (achievements or {}).get("rarest")
        if not isinstance(rarest, dict) or not rarest.get("name"):
            return None
        left, right = GAME_COLUMN
        percent = f"{rarest.get('percent')}% 玩家"
        room = right - self.width(percent, 13, True) - 8 - (left + 30 + self.width("最稀有", 13))
        name = " ".join(str(rarest["name"]).split())
        if self.width(name, 13, True) <= room:
            return {"percent": percent, "size": 13, "name": name, "lines": 1}
        size, lines = self.fit(name, right - left - 24, ((1, 13), (1, 12), (1, 11), (1, 10)), True)
        return {"percent": percent, "size": size, "name": lines[0], "lines": 2}

    def _rarest_line(self, rarest, y):
        """A gold gem, the achievement and how few players have it; the words stay white."""
        left, right = GAME_COLUMN
        self.shape((left + 1, y - 8, left + 16, y + 8), lambda pen, scale: pen.polygon(
            ((7.5 * scale, 0), (15 * scale, 7 * scale), (7.5 * scale, 16 * scale), (0, 7 * scale)), fill=MEDALS[0]))
        end = self.text((left + 24, y), "最稀有", 13, outline=2)
        self.text((right, y), rarest["percent"], 13, True, anchor="rm", outline=2)
        xy = (end + 6, y) if rarest["lines"] == 1 else (left + 24, y + FACT_GAP - 5)
        self.text(xy, rarest["name"], rarest["size"], True, outline=2)

    # --- hours -------------------------------------------------------------------------------

    def hours(self, rows):
        """Every listed game, the most played first, each on its own art."""
        left, right = HOURS_COLUMN
        recent_ids = {_appid(game.get("appid")) for game in self.data.get("recent_games") or []}
        favorites = any(row["appid"] not in recent_ids and not row["playing"] for row in rows)
        self.heading(HOURS_COLUMN, "heading_hours", "最近 / 常玩" if favorites or not rows else "最近游玩",
                     MEDALS[0])
        self.text((right, HEADING_Y + 1), "累计时长", 12, anchor="rm")
        if not rows:
            self.text((left, HOURS_TOP + 18), "没有公开的近期游戏数据", 14)
            self.text((left, HOURS_TOP + 42), "暂无公开的累计游玩记录", 14)
            return
        most = max(_number(row["total"]) for row in rows) or 1
        # Up to three games stand large; four at the usual size; five to seven closer together.
        pitch = min(88, HOURS_HEIGHT // len(rows))
        for index, row in enumerate(rows):
            self._hours_row(index, row, HOURS_TOP + index * pitch, pitch - (2 if pitch < 60 else 4), most)

    def _hours_row(self, index, row, y, height, most):
        """A game on its own art: rank, icon and name, what is known of it, and its hours in all,
        which the bar along the row's foot compares with the most played one's."""
        left, right = HOURS_COLUMN
        large, tight = height >= 76, height < 56
        icon = 46 if large else 28 if tight else 38
        text_x = left + 26 + max(icon, 38) + 8
        total, total_size = _hours(row["total"]), 15 if tight else 24 if large else 20
        facts_right = right - self.width(total, total_size, True) - 8
        # Art first: everything else stands on it.
        art_left, art_right = HOURS_ART
        art = self.plugin._game_background(self.data, row["appid"], (art_right - art_left, height)) if row["appid"] else None
        if art is not None:
            under = art.crop((text_x - art_left, 0, art.width, height))
            self.picture(art, (art_left, y), _strength(under, FRIEND_TEXT_LIGHT, FRIEND_ART_STRENGTH))
        medal = MEDALS[index] if index < len(MEDALS) and _number(row["total"]) else PLAIN
        bar = 5 if large else 4 if not tight else 2
        middle = y + (height - bar) / 2
        self.text((left + 9, middle), index + 1, 18 if tight else 26 if large else 24, True, medal, anchor="mm", outline=2)
        self.icon(row["appid"], left + 26 + max(0, 38 - icon) // 2, round(middle - icon / 2), icon)

        steps = (((1, 16), (1, 15), (2, 14), (2, 12)) if large else
                 ((1, 14), (1, 13), (1, 12), (2, 12), (2, 11)) if not tight else ((1, 14), (1, 13), (1, 12), (2, 11), (2, 10)))
        size, names = self.fit(row["name"], right - text_x, steps, True)
        fact_size = 11 if tight else 12
        # A second name line takes the place of the second line of facts, but in a large row.
        fact_lines = self._fact_lines(row, fact_size, (facts_right - text_x, right - text_x),
                                      1 if tight or (len(names) > 1 and not large) else 2)
        # Two name lines in a close row leave its facts no air but their own.
        packed = tight and len(names) > 1
        heights = [size + (0 if packed else 3)] * len(names) + [fact_size + (0 if packed else 2 if tight else 4)] * len(fact_lines)
        top = y + (height - bar - sum(heights)) / 2
        for line, line_height in zip(names, heights):
            self.text((text_x, top + line_height / 2), line, size, True, outline=2)
            top += line_height
        hours_y = top + heights[-1] / 2
        for facts in fact_lines:
            line_height = heights[-1]
            x = text_x
            for symbol, words, bold in facts:
                x = self._fact(symbol, words, bold, x, top + line_height / 2, fact_size) + FACT_SPACE
            top += line_height
        self.text((right, hours_y), total, total_size, True, anchor="rm", outline=2)
        self.bar(art_left, y + height - bar, art_right, _number(row["total"]) / most, bar, medal)

    def _fact_lines(self, row, size, room, most):
        """What is known of a listed game, in at most ``most`` lines: when it was played, beside its
        hours, then the owner's achievements and how many play it now. ``room`` is the first line's
        width and a further one's. What has no place is left out."""
        facts = self.data.get("list_facts")
        facts = facts.get(row["appid"]) if isinstance(facts, dict) else None
        facts = facts if isinstance(facts, dict) else {}
        when = []
        if row["playing"]:
            when.append(("play", "当时在玩" if self.data.get("_cached_source_stale") else "正在玩", True))
        last = _last_played(row["last"], self.data.get("updated_at"))
        # An earlier year's day gives way to its month where the line is short or shared.
        if most == 1 or self.width(f"上次 {last}", size) > room[0]:
            last = last if last.count("/") < 2 else last.rpartition("/")[0]
        if row["fortnight"] is not None or not last or row["playing"]:
            when.append((None, f"近2周 {_short_time(row['fortnight'])}", False))
        else:
            when.append((None, f"上次 {last}", False))
        more = []
        achievements = facts.get("achievements")
        if isinstance(achievements, dict) and _number(achievements.get("total")):
            total = _number(achievements.get("total"))
            more.append(("badges", f"{min(total, _number(achievements.get('unlocked')))}/{total}", False))
        # A game that reports no players at all (a purely local one) says nothing by a zero.
        if _number(facts.get("players")):
            more.append(("friends", f"{_people(facts['players'])}在玩", False))
        lines, waiting = [], [when, more]
        for number in range(most):
            wanted = waiting[number] if most > 1 else when + more
            line, x = [], 0
            for fact in wanted:
                width = self._fact_width(fact, size)
                if x + width <= room[number]:
                    line.append(fact)
                    x += width + FACT_SPACE
            # The first line stands even when it is empty: the game's hours are on it.
            if line or not number:
                lines.append(line)
        return lines

    def _fact_width(self, fact, size):
        symbol, words, bold = fact
        return (size + 3 if symbol else 0) + self.width(words, size, bold)

    def _fact(self, symbol, words, bold, x, y, size):
        """One fact behind its small picture; a green mark leads the game being played."""
        if symbol == "play":
            half = size // 2 - 1
            self.shape((x, y - half, x + 2 * half, y + half), lambda pen, scale: pen.polygon(
                ((0, 0), (2 * half * scale - 1, half * scale), (0, 2 * half * scale - 1)), fill=GREEN))
        elif symbol:
            picture = sidebar_asset(symbol, size + 1)
            if picture is not None:
                self.paste(picture, (x - 1, y - (size + 1) / 2))
        return self.text((x + (size + 3 if symbol else 0), y), words, size, bold, outline=2)

    # --- friends -----------------------------------------------------------------------------

    def friends(self):
        data = self.data
        self.heading(FRIEND_COLUMN, "heading_friends", "在线好友", STEAM_ONLINE)
        counter = f"{_value(data.get('online_friend_count'))}/{_value(data.get('friend_count'))}"
        self.text((788, HEADING_Y), counter, 16, True, STEAM_ONLINE, anchor="rm")
        # Order at display time so saved data and remarks follow the presence rule.
        friends = sorted((friend for friend in data.get("friends", []) or []
                          if _number(friend.get("personastate")) > 0),
                         key=lambda friend: (self.plugin._friend_presence_rank(friend),
                                             self.plugin._friend_display_id(friend).casefold()))
        if not friends:
            unavailable = data.get("friend_count") is None or _number(data.get("online_friend_count")) > 0
            empty = "当时没有在线好友" if data.get("_cached_source_stale") else "目前没有在线好友"
            self._friend_backdrop(FRIENDS_TOP)
            self.text((FRIEND_COLUMN[0], HOURS_TOP + 18), "好友列表暂不可用" if unavailable else empty, 14, outline=2)
            return
        total = max(len(friends), _number(data.get("online_friend_count")))
        playing = [friend for friend in friends if friend.get("gameid") or friend.get("gameextrainfo")]
        # A fourth game row takes the whole column, so only when nobody else is online.
        rows = playing if len(playing) == total == FRIEND_PLAYING_ROWS + 1 else playing[:FRIEND_PLAYING_ROWS]
        rest = [friend for friend in friends if friend not in rows]
        top = FRIENDS_TOP + (len(rows) * FRIEND_PLAYING_PITCH + 6 if rows else 4)
        # Portraits have one bounded budget; whoever is beyond it is only counted.
        shown = rest[:MOSAIC_PORTRAITS - len(rows)]
        plan = _friend_plan(len(shown), total - len(rows) - len(shown), FRIENDS_BOTTOM - top)
        singles, pairs, lines, faces = plan
        places = singles + pairs * 2 + lines * faces[1]
        if places < total - len(rows):
            shown = shown[:places - 1]
        records = [(friend, friend.get("avatarfull") or friend.get("avatarmedium") or friend.get("avatar"))
                   for friend in rows + shown]
        records = [(friend, url) for friend, url in records if url]
        # Fetch all game media first, then share one optional 8s budget across every
        # visible friend's portrait. Drawing never falls back to the legacy 25s fetch.
        with ExitStack() as owned:
            def retain(image):
                if image is not None:
                    owned.callback(image.close)
                return image

            icons, art = {}, {}
            for friend in rows:
                appid = _appid(friend.get("gameid"))
                if appid and appid not in art:
                    art[appid] = retain(self.plugin._game_background(
                        data, appid, (SIZE[0] - FRIEND_ART_LEFT, FRIEND_PLAYING_H)))
            for friend in rows + shown:
                appid = _appid(friend.get("gameid"))
                if appid and appid not in icons:
                    icons[appid] = retain(self.plugin._game_square_icon(data, appid, FRIEND_GAME_ICON))
            portraits = {id(friend): retain(avatar)
                         for friend, avatar in load_mosaic_avatars(self.plugin, records, 46)} if records else {}
            self._friend_backdrop(FRIENDS_TOP + len(rows) * FRIEND_PLAYING_PITCH)
            for index, friend in enumerate(rows):
                self._playing_friend(friend, FRIENDS_TOP + index * FRIEND_PLAYING_PITCH, art, icons, portraits)
            self._other_friends(shown, total - len(rows) - len(shown), top, plan, icons, portraits)

    def _words(self, y, height, name, second):
        """A friend's name over a second fact, each a (size, lines, x) block, centred in ``height``;
        returns the second block's middle."""
        blocks = [(name, 2), (second, 1)]
        tall = [len(lines) * (size + extra) for (size, lines, _x), extra in blocks]
        count = len(name[1]) + len(second[1])
        gap = min(max(0, height - sum(tall)), 8 if count == 2 else 4)
        top = y + (height - sum(tall) - gap) / 2
        for ((size, lines, left), extra), bold in zip(blocks, (True, False)):
            for index, line in enumerate(lines):
                self.text((left, top + (index + 0.5) * (size + extra)), line, size, bold, outline=2)
            middle = top + len(lines) * (size + extra) / 2
            top += len(lines) * (size + extra) + gap
        return middle

    def _playing_friend(self, friend, y, art, icons, portraits):
        """A friend in a game: portrait, name and the game's whole name on its art, which fills the
        row and is as strong as the words on it allow."""
        left, right = FRIEND_COLUMN
        text_x, middle = left + 3 + FRIEND_PLAYING_AVATAR + 9, y + FRIEND_PLAYING_H / 2
        appid = _appid(friend.get("gameid"))
        icon = icons.get(appid)
        game_x = text_x + (FRIEND_GAME_ICON + 5 if icon is not None else 0)
        name = self.plugin._friend_display_id(friend)
        name_size, name_lines = self.fit(name, right - text_x, FRIEND_NAME_STEPS, True)
        game = self.plugin._display_game_name(self.data, friend.get("gameid"), friend.get("gameextrainfo")) or "游戏中"
        game_size, game_lines = self.fit(game, right - game_x, ((1, 13), (1, 12), (2, 12), (2, 11), (2, 10)))
        source = art.get(appid)
        if source is not None:
            x = SIZE[0] - source.width
            words = max(*(text_x + self.width(line, name_size, True) for line in name_lines),
                        *(game_x + self.width(line, game_size) for line in game_lines)) + 8 - x
            under = source.crop((text_x - x, 0, max(text_x - x + 1, min(source.width, round(words))), source.height))
            self.picture(source, (x, y), _strength(under, FRIEND_TEXT_LIGHT, FRIEND_ART_STRENGTH))
        self._face(friend, left + 3, round(middle - FRIEND_PLAYING_AVATAR / 2), FRIEND_PLAYING_AVATAR, portraits)
        game_y = self._words(y, FRIEND_PLAYING_H, (name_size, name_lines, text_x), (game_size, game_lines, game_x))
        if icon is not None:
            self.paste(icon, (text_x, game_y - FRIEND_GAME_ICON / 2))

    def _other_friends(self, friends, more, top, plan, icons, portraits):
        """Everyone else, as many as possible with their names."""
        singles, pairs, lines, (face, across, step, line_height) = plan
        left, right = FRIEND_COLUMN
        y = top
        if singles:
            pitch = min(54, (FRIENDS_BOTTOM - top) // singles)
            size = min(42, pitch - 8)
            for friend in friends:
                self._face(friend, left + 3, y + 3, size, portraits, icons)
                x = left + size + 12
                name = self.fit(self.plugin._friend_display_id(friend), right - x, FRIEND_NAME_STEPS, True)
                status = (self.plugin._display_game_name(self.data, friend.get("gameid"), friend.get("gameextrainfo"))
                          if friend.get("gameid") or friend.get("gameextrainfo")
                          else self.plugin._persona_text(friend)[0])
                self._words(y + 3 + size / 2 - pitch / 2, pitch, (*name, x),
                            (*self.fit(status, right - x, ((1, 12), (1, 11), (1, 10))), x))
                y += pitch
            return
        named, faces = friends[:pairs * 2], friends[pairs * 2:]
        for index, friend in enumerate(named):
            x, row_y = left + 3 + index % 2 * 106, y + index // 2 * FRIEND_PAIR_H
            self._face(friend, x, row_y + 3, 32, portraits, icons)
            text_x = x + 40
            size, words = self.fit(self.plugin._friend_display_id(friend), (left + 101 if index % 2 == 0 else 798) - text_x,
                                   ((1, 13), (1, 12), (1, 11), (2, 12), (2, 11), (2, 10), (3, 10)), True)
            for number, line in enumerate(words):
                self.text((text_x, row_y + 19 + (number - (len(words) - 1) / 2) * (size + 1)), line, size, True, outline=2)
        y += pairs * FRIEND_PAIR_H
        places = [*faces, None] if more else faces
        for start in range(0, len(places), across):
            line = places[start:start + across]
            for index, friend in enumerate(line):
                x = left + 3 + round((index + (across - len(line)) / 2) * step)
                if friend is not None:
                    self._face(friend, x, y + 3, face, portraits, icons if face > 30 else None)
                else:
                    self.text((x + face / 2, y + 3 + face / 2), f"+{more}", face // 2, True, anchor="mm", outline=2)
            y += line_height

    def _face(self, friend, x, y, size, portraits, icons=None):
        """A round portrait in its presence ring (Steam's: green in a game, blue online, amber away or
        busy), the friend's initial without one, and the game's icon at its foot."""
        ring = self._friend_ring_colour(friend)

        def paint(pen, scale):
            pen.ellipse((scale, scale, (size + 5) * scale, (size + 5) * scale), fill=ring)
            pen.ellipse((3 * scale, 3 * scale, (size + 3) * scale, (size + 3) * scale), fill=self.c["surface"])
        self.shape((x - 3, y - 3, x + size + 3, y + size + 3), paint)
        avatar = portraits.get(id(friend))
        if avatar is not None:
            with avatar.resize((size, size), Image.Resampling.LANCZOS) as resized:
                self.paste(resized, (x, y))
        else:
            self.text((x + size / 2, y + size / 2), self.plugin._friend_display_id(friend)[:1].upper(),
                      round(size * 0.5), True, anchor="mm")
        icon = (icons or {}).get(_appid(friend.get("gameid")))
        if icon is not None:
            self.paste(icon, (x + size - icon.width + 5, y + size - icon.height + 3))

    @staticmethod
    def _friend_ring_colour(friend):
        playing = bool(friend.get("gameid") or friend.get("gameextrainfo"))
        state = _number(friend.get("personastate"))
        return GREEN if playing else (STEAM_ONLINE if state in (1, 5, 6) else AWAY)

    def _friend_backdrop(self, top):
        """This hour's night scene behind everyone under ``top``, as light as their words allow."""
        size = (SIZE[0] - FRIEND_ART_LEFT, SIZE[1] - top)
        if size[1] < FRIEND_BACKDROP_LEAST:
            return
        try:
            moment = datetime.strptime(str(self.data.get("updated_at") or ""), "%Y-%m-%d %H:%M")
            index = (moment.toordinal() * 24 + moment.hour) % len(FRIEND_BACKDROPS)
        except ValueError:
            index = 0
        try:
            with Image.open(FRIEND_BACKDROP_DIR / f"{FRIEND_BACKDROPS[index]}.jpg") as source:
                scene = ImageOps.fit(source.convert("RGB"), size, method=Image.Resampling.LANCZOS)
        except OSError:
            return
        with scene:
            gain = min(FRIEND_BACKDROP_GAIN, FRIEND_BACKDROP_LIGHT / max(1, ImageStat.Stat(scene.convert("L")).mean[0]))
            self.picture(scene.point(lambda value: min(255, round(value * gain))), (FRIEND_ART_LEFT, top))


def render_console(plugin, data, dimensions, theme_context=None):
    """Return the page at the device's requested resolution."""
    # This visual design is intentionally consistent across day/night modes; its colours
    # follow the game being played (else the most recent one) when that art has a clear hue.
    data = data or {}
    recent = _recent_games(plugin, data)
    focus = _focus(plugin, data, recent)
    palette = game_palette(plugin._game_background(data, focus["appid"], (96, 31))) if focus["appid"] else None
    console = _Console(plugin, data, palette)
    console.banner(focus)
    console.game(focus)
    console.hours(hour_rows(plugin, data, recent))
    # Finish the bounded game-art acquisition before optional friend avatars can
    # spend time on the network.  These columns do not overlap.
    console.friends()
    console.region_lines((GREEN if focus["playing"] else console.c["accent"], MEDALS[0], STEAM_ONLINE))
    if tuple(dimensions) != SIZE:
        return console.image.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return console.image
