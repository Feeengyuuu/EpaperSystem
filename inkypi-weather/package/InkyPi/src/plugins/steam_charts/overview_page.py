"""The live overview page: Steam-wide totals over two boards of five games each.

Drawn natively (no browser): a header with the wordmark and Steam's users online and in
game, then trending games (SteamCharts' 24-hour movers) and the most played, each row with the
store header art, names, genres and developer, price or release, the all-time peak and 30-day
average, and the player count over its own trend line.

Every figure says what it measures: a mover's gain is its players now over its average in the
week before (both printed, the average dashed on its line), a peak names its span, and a chip
from Steam's own chart names that chart.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from plugins.base_plugin import steam_studios
from utils.doodle_backdrop import paint_doodles
from utils.flat_icons import draw_icon
from utils.image_badges import draw_image_badge
from utils.theme_utils import contrast_ratio

ICON_DIR = Path(__file__).resolve().parent / "assets" / "icons"
# SteamCharts' own site icon, SOURCE_ICON_SIZE square before its address in the header.
SOURCE_ICON_PATH = Path(__file__).resolve().parent / "assets" / "steamcharts_icon.png"
SOURCE_ICON_SIZE = 16
HEADER_H = 56
SECTION_TOP = 62
ROWS_TOP = 90
COVER = (112, 52)
COVER_RADIUS = 6
# A studio's logo leads a row's second line: a published square this wide, or, off its avatar's
# flat ground, this tall and at most this wide, inked when its colours have less than this
# contrast with the page.
STUDIO_MARK = 13
STUDIO_CUT_H, STUDIO_CUT_W = 13, 60
STUDIO_MIN_CONTRAST = 2.0
# ...unless at least this share of it already stands out (it keeps its own colours).
STUDIO_KEEP_SHARE = 0.25
METRIC_W = 112
NAME_SIZES = (17, 16, 15, 14, 13, 12, 11)
FIRST_WEEK_DAYS, NEW_RELEASE_DAYS = 7, 30
# Metacritic's score on the art's top right corner, in its own bands: green from 75, gold from 50.
METACRITIC_GREEN, METACRITIC_GOLD = 75, 50
# The Steam logo (x, y, size), then the wordmark from WORDMARK_LEFT to WORDMARK_RIGHT: its lettering
# drawn larger than its own pixels and its skyline grown into what is left, both standing on the
# header rule so their underline and the rule are one line.
LOGO_BOX = (10, 4, 48)
WORDMARK_LEFT, WORDMARK_RIGHT, WORDMARK_BASELINE = 64, 420, HEADER_H + 2
LETTERING_SCALE = 1.45
# Where the wordmark's pieces sit in its own 320x72 pixels: the skyline's first building,
# the end of the lettering, the row below "STEAM CHARTS" and the underline's first row.
SKYLINE_X, LETTERING_END, LETTERING_BOTTOM, UNDERLINE_TOP = 116, 158, 58, 70
# Refined accents rather than the panel's pure inks; night lifts each tone.
# Quiet doodles under each board's rows, in the board's own colour (utils.doodle_backdrop): flames
# and rising charts under the trending games, gamepads and headsets under the most played. The
# tiles are the ones 环球此刻's trends and LiveRadar's Twitch wall use.
BOARD_DOODLES = {True: Path(__file__).resolve().parent / "assets" / "doodles" / "trending.png",
                 False: Path(__file__).resolve().parent / "assets" / "doodles" / "players.png"}
ACCENTS = {
    "day": {"up": (5, 150, 105), "down": (200, 30, 50), "blue": (27, 111, 168), "gold": (196, 140, 0)},
    "night": {"up": (52, 211, 153), "down": (255, 107, 120), "blue": (102, 192, 244), "gold": (251, 191, 36)},
}


def _release_date(text):
    """A store release date ("2026 年 10 月 16 日" or "Oct 16, 2026"), or None."""
    match = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    try:
        if match:
            return date(*(int(part) for part in match.groups()))
        for pattern in ("%b %d, %Y", "%d %b, %Y", "%B %d, %Y", "%d %B, %Y"):
            try:
                return datetime.strptime(text.strip(), pattern).date()
            except ValueError:
                continue
    except ValueError:
        return None
    return None


def _blend(colour, other, amount):
    return tuple(round(a * amount + b * (1 - amount)) for a, b in zip(colour, other))


def _split_wordmark(source):
    """(lettering, skyline) of the title wordmark, in its own pixel grid.

    The skyline is everything right of the lettering plus the low buildings under its end;
    the underline beneath those buildings stays in both, so the two halves join on it.
    """
    width, height = source.size
    skyline_mask = Image.new("L", source.size, 0)
    mask_draw = ImageDraw.Draw(skyline_mask)
    mask_draw.rectangle((LETTERING_END, 0, width, height), fill=255)
    mask_draw.rectangle((SKYLINE_X, LETTERING_BOTTOM, width, height), fill=255)
    skyline = Image.new("RGBA", source.size, (0, 0, 0, 0))
    skyline.paste(source, (0, 0), skyline_mask)
    lettering_mask = skyline_mask.copy()
    ImageDraw.Draw(lettering_mask).rectangle((SKYLINE_X, UNDERLINE_TOP, LETTERING_END - 1, height), fill=0)
    lettering = source.copy()
    lettering.paste((0, 0, 0, 0), (0, 0, width, height), lettering_mask)
    return lettering, skyline


def _shown(part):
    """The part cropped to what shows: the art carries near-clear specks across its whole canvas."""
    box = part.getchannel("A").point(lambda alpha: 255 if alpha > 24 else 0).getbbox()
    return part.crop(box) if box else None


@lru_cache(maxsize=4)
def _steamcharts_icon(size):
    """SteamCharts' site icon ``size`` square, or None without the file."""
    try:
        with Image.open(SOURCE_ICON_PATH) as source:
            return source.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=32)
def _icon(name, size):
    """The badge at this size, decoded once per process (the rows reuse three of them)."""
    path = ICON_DIR / f"{name}.png"
    if not path.is_file():
        return None
    try:
        with Image.open(path) as source:
            return ImageOps.contain(source.convert("RGBA"), (size, size), method=Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None


def wan(value):
    """A count in 万/亿 for the header totals."""
    if not isinstance(value, (int, float)):
        return "--"
    if value >= 1e8:
        return f"{value / 1e8:.2f}亿"
    if value >= 1e4:
        return f"{value / 1e4:.0f}万" if value >= 1e7 else f"{value / 1e4:.1f}万"
    return f"{int(value):,}"


class LiveOverviewMixin:
    def _render_live_overview(self, dimensions, chart_groups, totals, theme_context, updated_at_text):
        night = isinstance(theme_context, dict) and theme_context.get("mode") == "night"
        colors = dict(self._theme_colors(theme_context))
        colors.update(ACCENTS["night" if night else "day"])
        colors["muted"] = _blend(colors["ink"], colors["paper"], 0.58)
        colors["rule"] = _blend(colors["ink"], colors["paper"], 0.22)
        image = Image.new("RGB", (800, 480), colors["paper"])
        draw = ImageDraw.Draw(image)

        self._overview_header(image, draw, totals or {}, colors, updated_at_text)
        columns = ((12, 394), (406, 788))
        for (left, right), group in zip(columns, chart_groups):
            self._overview_board(image, draw, (left, right), group, colors)
        if tuple(dimensions) != (800, 480):
            image = image.resize(tuple(dimensions), Image.Resampling.LANCZOS)
        return image

    # -- pieces ----------------------------------------------------------------------
    def _overview_icon(self, image, draw, name, fallback, xy, size, colour, colors):
        """A generated icon from assets/icons when present, else the flat procedural one."""
        icon = _icon(name, size)
        if icon is not None:
            image.paste(icon, (int(xy[0]), int(xy[1])), icon)
            return
        draw_icon(draw, fallback, xy, size, colour, colors["paper"])

    def _overview_wordmark(self, image, colors):
        """The wordmark's lettering enlarged, then its skyline lifted out and grown up to WORDMARK_RIGHT."""
        source = self._theme_title_wordmark(colors)
        if source is None:
            return
        lettering, skyline = (_shown(part) for part in _split_wordmark(source))
        if lettering is None:
            return
        lettering = lettering.resize((round(lettering.width * LETTERING_SCALE), round(lettering.height * LETTERING_SCALE)),
                                     Image.Resampling.LANCZOS)
        image.paste(lettering, (WORDMARK_LEFT, WORDMARK_BASELINE - lettering.height), lettering)
        if skyline is None:
            return
        # It starts where the lettering's underline ends and stands on the same line.
        left = WORDMARK_LEFT + lettering.width
        grow = min((WORDMARK_RIGHT - left) / skyline.width, (WORDMARK_BASELINE - 2) / skyline.height)
        skyline = skyline.resize((round(skyline.width * grow), round(skyline.height * grow)), Image.Resampling.LANCZOS)
        image.paste(skyline, (left, WORDMARK_BASELINE - skyline.height), skyline)

    def _overview_header(self, image, draw, totals, colors, updated_at_text):
        """Logo and wordmark standing on the header rule, the 48-hour line, then the totals by the source."""
        self._paste_steam_logo(image, *LOGO_BOX, colors)
        self._overview_wordmark(image, colors)
        # The source by its own site icon (green bars on a dark tile) before its address.
        site = "steamcharts.com"
        text_left = 788 - draw.textlength(site, font=self._font(9))
        draw.text((text_left, 12), site, font=self._font(9), fill=colors["muted"])
        source_icon = _steamcharts_icon(SOURCE_ICON_SIZE)
        if source_icon is not None:
            image.paste(source_icon, (round(text_left) - 4 - source_icon.width, 17 - source_icon.height // 2), source_icon)
            text_left -= 4 + source_icon.width
        if updated_at_text:
            width = draw.textlength(updated_at_text, font=self._font(11))
            draw.text((788 - width, 38), updated_at_text, font=self._font(11), fill=colors["muted"])
            text_left = min(text_left, 788 - width)

        number_font = self._font(19, "bold")
        # Each total over the highest it stood in the 48 hours the line beside it shows.
        peaks = {key: f"48h 峰值 {wan(totals.get(key + '_peak'))}" for key in ("online", "ingame")}
        blocks = [(key, label, icon, fallback,
                   24 + max(draw.textlength(wan(totals[key]), font=number_font),
                            draw.textlength(peaks[key], font=self._font(10)), 70))
                  for key, label, icon, fallback in (("online", "在线", "users", "users"),
                                                     ("ingame", "游戏中", "ingame", "gamepad")) if key in totals]
        # The totals sit just left of the source and refresh time; the 48-hour line takes the space before them.
        x = round(text_left - 14 - sum(block[-1] for block in blocks) - 18 * max(0, len(blocks) - 1))
        spark = totals.get("spark") or []
        if len(spark) > 1 and x - 16 - (WORDMARK_RIGHT + 12) > 60:
            # The filled line stands on the header rule like the skyline; its label lies over it, haloed,
            # and a dashed cursor drops from the latest point as if it were being hovered.
            left = WORDMARK_RIGHT + 12
            end_x, end_y = self._overview_spark(draw, (left, 8, x - 16, HEADER_H - 1), spark, colors["blue"], colors)
            for y in range(round(end_y) + 5, HEADER_H - 1, 4):
                draw.line((end_x, y, end_x, min(y + 1, HEADER_H - 2)), fill=colors["blue"], width=1)
            draw.text((left + 4, HEADER_H - 18), "48 小时", font=self._font(11, "bold"), fill=colors["ink"],
                      stroke_width=2, stroke_fill=colors["paper"])
        for key, label, icon, fallback, width in blocks:
            self._overview_icon(image, draw, icon, fallback, (x, 10), 18, colors["blue"], colors)
            draw.text((x + 24, 7), label, font=self._font(11), fill=colors["muted"])
            draw.text((x + 24, 21), wan(totals[key]), font=number_font, fill=colors["ink"])
            draw.text((x + 24, 42), peaks[key], font=self._font(10), fill=colors["muted"])
            x += width + 18
        draw.line((12, HEADER_H, 788, HEADER_H), fill=colors["ink"], width=2)

    def _overview_board(self, image, draw, columns, group, colors):
        left, right = columns
        trending = group.get("table_variant") == "trending"
        title = "热门飙升 ‧ 24H" if trending else "在线人数 TOP 5"
        icon, fallback, colour = ("trending", "fire", colors["up"]) if trending else ("live", "pulse", colors["blue"])
        self._overview_icon(image, draw, icon, fallback, (left, SECTION_TOP + 2), 20, colour, colors)
        draw.text((left + 26, SECTION_TOP), title, font=self._font(16, "bold"), fill=colors["ink"])
        note = self._overview_note(group.get("games") or [], trending)
        draw.text((right - draw.textlength(note, font=self._font(10)), SECTION_TOP + 5), note,
                  font=self._font(10), fill=colors["muted"])
        games = (group.get("games") or [])[:5]
        row_h = (472 - ROWS_TOP) / 5
        if games:
            # Laid first: the covers, type and charts stand on top of it.
            region = (left, ROWS_TOP - 2, right, 472)
            paint_doodles(image, region, BOARD_DOODLES[trending], colour, offset=region[:2])
        for index, game in enumerate(games):
            top = ROWS_TOP + index * row_h
            self._overview_row(image, draw, (left + 4, top, right, top + row_h), game, trending, colors)
            if index < len(games) - 1:
                for x in range(left, right, 4):
                    draw.point((x, int(top + row_h - 2)), fill=colors["rule"])

    @staticmethod
    def _overview_note(games, trending):
        """What the board's figures measure, beside its title: the base of the movers' gain and the
        span of the rows' lines, and whose chart the chips on the art quote."""
        if trending:
            based = any(_week_base(game) for game in games)
            return "当前在线 较前 7 天均值 ‧ 走势 48h" if based else "SteamCharts 24 小时涨幅 ‧ 走势 48h"
        weekly = any(game.get("rank_move_weekly") and game.get("rank_move") for game in games)
        return "走势 30 天 ‧ 角标：Steam 日活榜较上周" if weekly else "走势 30 天"

    def _overview_row(self, image, draw, box, game, trending, colors):
        left, top, right, bottom = box
        top = int(top)
        cover_xy = (left, top + 5)
        self._overview_cover(image, draw, cover_xy, game, colors)
        self._overview_badges(image, draw, cover_xy, game, colors)

        text_x, text_right = left + COVER[0] + 10, right - METRIC_W - 8
        hero_w = self._overview_metric(draw, box, game, trending, colors)
        store = game.get("store") or {}
        name = str(game.get("name") or "")
        # Line two is the English name or the developer, then the genres; line three the price,
        # or the record and the month's average. Without line two the others centre on the art.
        secondary = str(game.get("secondary_name") or "")
        developer = str(store.get("developer") or "")
        genres = " / ".join(store.get("genres") or [])
        # With its studio's logo, line two starts with the logo and the studio's name is not
        # printed after it (owner: the logo instead of the text).
        studio = self._decode_data_image(store.get("studio_logo")) if developer else None
        order = (secondary, genres) if studio is not None else (
            (secondary, genres, developer) if secondary else (developer, genres))
        facts = " · ".join(part for part in order if part)
        name_y, detail_y = (top + 3, top + 41) if facts or studio is not None else (top + 11, top + 35)
        # The name runs on to the figure beside it, smaller before it is cut short.
        name_width = right - hero_w - 10 - text_x
        name_font = next((self._font(size, "bold") for size in NAME_SIZES
                          if draw.textlength(name, font=self._font(size, "bold")) <= name_width),
                         self._font(NAME_SIZES[-1], "bold"))
        draw.text((text_x, name_y + (17 - name_font.size) // 2), self._overview_clip(draw, name, name_font, name_width),
                  font=name_font, fill=colors["ink"])
        if facts or studio is not None:
            facts_x = text_x
            if studio is not None:
                facts_x += self._overview_studio_logo(image, (text_x, top + 23), studio, colors) + 6
            draw.text((facts_x, top + 24), self._overview_clip(draw, facts, self._font(10), text_right - facts_x),
                      font=self._font(10), fill=colors["muted"])
        # A top game's record and average run up to its trend line; a mover's price stops short of
        # the two counts under its chip.
        detail_right = text_right if trending else right - METRIC_W - 2
        self._overview_detail_line(image, draw, (text_x, detail_y, detail_right), game, store, trending, colors)

    @staticmethod
    def _overview_studio_logo(image, xy, logo, colors):
        """The studio's logo (its Steam avatar) at ``xy``; returns its width. Off its avatar's flat
        ground it stands STUDIO_CUT_H tall and up to STUDIO_CUT_W wide on the page, in its own
        colours unless they melt into the page (then in its ink); an avatar with no flat ground (a
        photo), or whose cut-out would not read at that size, stays a STUDIO_MARK square with rounded
        corners."""
        cut = steam_studios.cut_ground(logo)
        cut = steam_studios.peel_plate(cut) if cut is not None else None
        shown = ImageOps.contain(cut, (STUDIO_CUT_W, STUDIO_CUT_H), method=Image.Resampling.LANCZOS) if cut else None
        # Off its ground it must still read at this size; fine lettering that crumbles into specks
        # keeps its published square instead.
        if shown is not None and steam_studios.legible(shown):
            mark = _on_page(shown, tuple(colors["paper"][:3]), tuple(colors["ink"][:3]))
            x, y = round(xy[0]), round(xy[1] + (STUDIO_MARK - mark.height) / 2)
            image.paste(mark, (x, y), mark)
            return mark.width
        size = STUDIO_MARK
        mark = ImageOps.fit(logo.convert("RGB"), (size * 4, size * 4), method=Image.Resampling.LANCZOS)
        mask = Image.new("L", mark.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size * 4 - 1, size * 4 - 1), radius=10, fill=255)
        image.paste(mark.resize((size, size), Image.Resampling.LANCZOS), (round(xy[0]), round(xy[1])),
                    mask.resize((size, size), Image.Resampling.LANCZOS))
        return size

    def _overview_cover(self, image, draw, xy, game, colors):
        """The store art with rounded corners on a hairline shadow."""
        x, y = xy
        box = (x, y, x + COVER[0], y + COVER[1])
        draw.rounded_rectangle((x + 2, y + 2, box[2] + 2, box[3] + 2), radius=COVER_RADIUS, fill=colors["rule"])
        cover = self._decode_data_image(game.get("image"))
        if cover is None:
            draw.rounded_rectangle(box, radius=COVER_RADIUS, fill=colors["rule"])
            return
        fitted = ImageOps.fit(cover.convert("RGB"), COVER, method=Image.Resampling.LANCZOS)
        mask = Image.new("L", COVER, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, COVER[0] - 1, COVER[1] - 1), radius=COVER_RADIUS, fill=255)
        image.paste(fitted, (x, y), mask)

    def _overview_badges(self, image, draw, xy, game, colors):
        """The rank inside the art's corner, its move since
        the board last changed along the art's foot, and a new release's tag beside it."""
        x, y = xy
        rank = int(game.get("rank") or 0)
        if rank:
            draw_image_badge(image, draw, (x + 3, y + 3), str(rank), font=self._font(9, "bold"))
        foot = y + COVER[1] - 3
        score = int(((game.get("store") or {}).get("metacritic")) or 0)
        if score:
            font = self._font(9, "bold")
            label = f"MC {score}"
            width = draw.textlength(label, font=font) + 10
            right = x + COVER[0] - 3
            fill = colors["up"] if score >= METACRITIC_GREEN else (
                colors["gold"] if score >= METACRITIC_GOLD else colors["down"])
            draw.rounded_rectangle((right - width, y + 3, right, y + 16), radius=4, fill=fill)
            draw.text((right - width + 5, y + 3), label, font=font, fill=colors["paper"])
        move = game.get("rank_move")
        chip_x = x + 3
        if move == "new" or (isinstance(move, int) and move):
            font = self._font(9, "bold")
            # A move on Steam's own chart (by daily players, against last week) names the chart and
            # the place there, which is not the place on this board.
            weekly = bool(game.get("rank_move_weekly"))
            place = game.get("steam_rank")
            prefix = (f"日活第{place}" if isinstance(place, int) and place > 0 and move != "new" else "日活榜") \
                if weekly else ""
            if move == "new":
                label, fill, arrow = "新进" if weekly else "新上榜", colors["gold"], None
            else:
                label, fill, arrow = str(abs(move)), colors["up"] if move > 0 else colors["down"], move > 0
            prefix_w = draw.textlength(prefix, font=font) + 2 if prefix else 0
            width = prefix_w + draw.textlength(label, font=font) + (17 if arrow is not None else 10)
            draw.rounded_rectangle((chip_x, foot - 13, chip_x + width, foot), radius=4, fill=fill)
            text_x = chip_x + 5
            if prefix:
                draw.text((text_x, foot - 13), prefix, font=font, fill=colors["paper"])
                text_x += prefix_w
            if arrow is not None:
                tip, base = (foot - 11, foot - 3) if arrow else (foot - 3, foot - 11)
                draw.polygon(((text_x, base), (text_x + 7, base), (text_x + 3.5, tip)), fill=colors["paper"])
                text_x += 9
            draw.text((text_x, foot - 13), label, font=font, fill=colors["paper"])
            chip_x += width + 4
        tag = self._overview_release_tag(game)
        if tag:
            font = self._font(9, "bold")
            width = draw.textlength(tag, font=font) + 10
            right = x + COVER[0] - 3
            draw.rounded_rectangle((right - width, foot - 13, right, foot), radius=4, fill=colors["blue"])
            draw.text((right - width + 5, foot - 13), tag, font=font, fill=colors["paper"])

    @staticmethod
    def _overview_release_tag(game, today=None):
        """首周 in a game's first week out, 新品 in its first month; nothing before release or after."""
        released = _release_date(str(((game.get("store") or {}).get("release")) or ""))
        if released is None:
            return ""
        age = ((today or datetime.now(timezone.utc).date()) - released).days
        if 0 <= age < FIRST_WEEK_DAYS:
            return "首周"
        if 0 <= age < NEW_RELEASE_DAYS:
            return "新品"
        return ""

    def _overview_metric(self, draw, box, game, trending, colors):
        """The row's figure and its trend line; returns how wide the figure stands at the top.

        A mover's figure is its gain (on a solid chip) over the two counts it compares, the week
        before's average and the players now; a top game's is its players now, with how far that
        is up the last 24 hours' peak as a bar and its 30-day line."""
        left, top, right, bottom = box
        top = int(top)
        current = game.get("current_players")
        number = f"{current:,}" if isinstance(current, (int, float)) else str(game.get("current_players_fmt") or "--")
        change = self._overview_change(game) if trending else None
        spark = game.get("spark") or []
        if trending and isinstance(change, (int, float)):
            text = f"{'+' if change >= 0 else ''}{change:,.0f}%" if abs(change) >= 100 else f"{change:+.1f}%"
            chip_font = self._font(14, "bold")
            chip_w = draw.textlength(text, font=chip_font) + 14
            colour = colors["up"] if change >= 0 else colors["down"]
            draw.rounded_rectangle((right - chip_w, top + 2, right, top + 23), radius=6, fill=colour)
            draw.text((right - chip_w + 7, top + 3), text, font=chip_font, fill=colors["paper"])
            # The two counts the gain compares, the average first in the shortest form that fits.
            base = _week_base(game)
            forms = [f"{number} 在线"]
            if base and isinstance(current, (int, float)):
                forms = [f"周均 {base:,} → {number} 人", f"周均 {wan(base)} → {number} 人",
                         f"周均 {wan(base)}→{number} 人", f"周均 {wan(base)} → {wan(current)} 人",
                         f"周均 {wan(base)}→{wan(current)} 人"] + forms
            players = next((form for form in forms if draw.textlength(form, font=self._font(10)) <= METRIC_W),
                           forms[-1])
            draw.text((right - draw.textlength(players, font=self._font(10)), top + 26), players, font=self._font(10),
                      fill=colors["ink"])
            if len(spark) > 1:
                # The line wears the chip's colour, over a dashed line at the average it is measured from.
                self._overview_spark(draw, (right - METRIC_W, top + 42, right, bottom - 6), spark, colour, colors,
                                     base=base)
            return chip_w
        number_font = self._font(18, "bold")
        width = draw.textlength(number, font=number_font)
        draw.text((right - width, top + 1), number, font=number_font, fill=colors["ink"])
        peak = game.get("peak_24h")
        if not trending and isinstance(peak, (int, float)) and peak > 0:
            label = f"24h 峰值 {peak:,}"
            draw.text((right - draw.textlength(label, font=self._font(10)), top + 30), label, font=self._font(10),
                      fill=colors["muted"])
            # How far today's peak the players now are, right under the count.
            share = max(0.0, min(1.0, current / peak)) if isinstance(current, (int, float)) else 0.0
            bar = (right - METRIC_W, top + 24, right, top + 28)
            draw.rounded_rectangle(bar, radius=2, fill=colors["rule"])
            if share > 0:
                draw.rounded_rectangle((bar[0], bar[1], bar[0] + max(4, (bar[2] - bar[0]) * share), bar[3]), radius=2,
                                       fill=colors["blue"])
        if len(spark) > 1:
            # 48 hours of a mover in green or red; 30 days of daily peaks of a top game in blue.
            colour = (colors["up"] if spark[-1] >= spark[0] else colors["down"]) if trending else colors["blue"]
            self._overview_spark(draw, (right - METRIC_W, top + 45, right, bottom - 6), spark, colour, colors,
                                 mark_peak=not trending)
        return width

    def _overview_detail_line(self, image, draw, box, game, store, trending, colors):
        """A mover's price (Steam's own discount block) and reviews; a top game's all-time peak
        and 30-day average."""
        x, y, right = box
        font = self._font(10)
        text_y = y + 1
        if trending:
            price = str(store.get("price") or "")
            discount = store.get("discount")
            # The price leads the line, large, on one baseline with Steam's own discount block;
            # its dollar sign in the page's green like the deals page's price tags.
            baseline = y + 14
            if discount:
                label = f"-{discount}%"
                block_font = self._font(11, "bold")
                width = draw.textlength(label, font=block_font) + 8
                draw.rectangle((x, y - 2, x + width, y + 17), fill=colors["up"])
                draw.text((x + 4, baseline - 1), label, font=block_font, fill=colors["paper"], anchor="ls")
                x += width + 6
            if price:
                price_font = self._font(16, "bold")
                sign, figures = ("$", price[1:]) if price.startswith("$") else ("", price)
                if sign:
                    draw.text((x, baseline), sign, font=price_font, fill=colors["up"], anchor="ls")
                    x += draw.textlength(sign, font=price_font) + 1
                draw.text((x, baseline), figures, font=price_font, fill=colors["ink"], anchor="ls")
                x += draw.textlength(figures, font=price_font) + 9
            text_y = y + 4
            reviews = store.get("recommendations")
            parts = [("reviews", "ok", f"{wan(reviews)} 评测", colors["ink"])] if isinstance(reviews, int) and reviews else []
            # How many reviewed it says how big the game is, so it comes first; the achievement
            # count follows while its word fits too.
            if store.get("achievements"):
                parts.append(("achievements", "star", f"{store['achievements']} 成就", colors["ink"]))
        else:
            parts = []
            peak = game.get("peak_all")
            average = game.get("avg_30d")
            if isinstance(peak, (int, float)):
                when = datetime.fromtimestamp(game["peak_all_ts"] / 1000, timezone.utc).strftime("%y/%m") \
                    if game.get("peak_all_ts") else ""
                # The all-time record says so, apart from the 24-hour peak beside it; its month,
                # then its word, give way before the month's average does.
                rest = draw.textlength(f"月均 {wan(average)}", font=font) + 10 if isinstance(average, (int, float)) else 0
                records = [f"历史 {wan(peak)} {when}".strip(), f"历史 {wan(peak)}", wan(peak)]
                record = next((form for form in records
                               if x + 15 + draw.textlength(form, font=font) + rest <= right), records[-1])
                parts.append(("peak", "trophy", record, colors["gold"]))
            if isinstance(average, (int, float)):
                parts.append((None, None, f"月均 {wan(average)}", colors["ink"]))
            if store.get("achievements"):
                parts.append(("achievements", "star", f"{store['achievements']} 成就", colors["ink"]))
        for name, fallback, text, colour in parts:
            text_w = draw.textlength(text, font=font) + (15 if name else 0)
            # Behind a large price the review count keeps its figure by its thumb and drops its
            # word; an achievement count without its word would read as a rating, so it goes whole.
            if x + text_w > right and name == "reviews":
                text = text.split()[0]
                text_w = draw.textlength(text, font=font) + 15
            if x + text_w > right:
                break
            if name:
                # The achievement star is gold like a Steam achievement; its count stays in ink.
                icon_colour = colors["gold"] if name == "achievements" else colour
                self._overview_icon(image, draw, name, fallback, (x, text_y + 1), 12, icon_colour, colors)
                x += 15
            draw.text((x, text_y), text, font=font, fill=colour)
            x += text_w - (15 if name else 0) + 10

    def _overview_spark(self, draw, box, values, colour, colors, base=None, mark_peak=False):
        """A filled trend line ending on a dot; ``base`` adds a dashed line at that value (24 hours
        back) and ``mark_peak`` a small pointer on the highest point."""
        left, top, right, bottom = box
        if mark_peak:
            top += 7  # room for the pointer over the highest point
        scale = list(values) + ([base] if base is not None else [])
        low, high = min(scale), max(scale)
        span = (high - low) or 1

        def y_of(value):
            return bottom - (bottom - top) * (value - low) / span

        points = [(left + (right - left) * index / (len(values) - 1), y_of(value)) for index, value in enumerate(values)]
        draw.polygon(points + [(right, bottom), (left, bottom)], fill=_blend(colour, colors["paper"], 0.22))
        if base is not None:
            y = round(y_of(base))
            for x in range(int(left), int(right), 6):
                draw.line((x, y, min(x + 2, right), y), fill=colors["muted"], width=1)
        draw.line(points, fill=colour, width=2, joint="curve")
        if mark_peak:
            peak_x, peak_y = max(points, key=lambda point: -point[1])
            draw.polygon(((peak_x - 3.5, peak_y - 8), (peak_x + 3.5, peak_y - 8), (peak_x, peak_y - 3)),
                         fill=colors["gold"])
        end_x, end_y = points[-1]
        draw.ellipse((end_x - 2.5, end_y - 2.5, end_x + 2.5, end_y + 2.5), fill=colour)
        return end_x, end_y

    @staticmethod
    def _overview_change(game):
        """A mover's gain in percent: its players now over its average in the week before the last
        24 hours, the two counts its row prints. Without that average (a new release, a chart
        that failed) it is SteamCharts' own figure, which is measured over other spans."""
        base, current = _week_base(game), game.get("current_players")
        if base and isinstance(current, (int, float)) and not isinstance(current, bool):
            return (current / base - 1) * 100
        text = str(game.get("change_24h_fmt") or "").replace(",", "").replace("%", "").strip()
        try:
            return float(text)
        except ValueError:
            change = game.get("change_24h")
            return change if isinstance(change, (int, float)) else None

    @staticmethod
    def _overview_clip(draw, text, font, width):
        text = str(text or "")
        if draw.textlength(text, font=font) <= width:
            return text
        while text and draw.textlength(text + "…", font=font) > width:
            text = text[:-1]
        return text.rstrip() + "…" if text else ""



def _week_base(game):
    """The game's average players in the week before its last 24 hours, or None without one."""
    base = game.get("avg_week")
    return base if isinstance(base, (int, float)) and not isinstance(base, bool) and base > 0 else None


def _on_page(mark, paper, ink):
    """A studio mark off its ground, as it reads on the page: in its own colours while enough of it
    stands out from the paper (what does not just melts in: Valve's white box, its red letters
    left), else with its faint parts in the page's ink (a white logo on a white page)."""
    visible = [pixel[:3] for pixel in mark.get_flattened_data() if pixel[3] > 128]
    strong = sum(contrast_ratio(pixel, paper) >= STUDIO_MIN_CONTRAST for pixel in visible)
    if visible and strong >= len(visible) * STUDIO_KEEP_SHARE:
        return mark
    inked = mark.copy()
    pixels = inked.load()
    for y in range(inked.height):
        for x in range(inked.width):
            red, green, blue, alpha = pixels[x, y]
            if alpha and contrast_ratio((red, green, blue), paper) < STUDIO_MIN_CONTRAST:
                pixels[x, y] = (*ink, alpha)
    return inked
