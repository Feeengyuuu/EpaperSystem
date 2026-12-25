"""The live overview page: two boards of games under one line of Steam's own figures.

Drawn natively (no browser), and laid out to be read at a glance: every game leads with its art, its
name on a strip of its key art and one large figure, and says the rest on one quiet line, in rows of one height on both sides.
On the left the seven most played games, their players as bars on one scale (the paler end is the
last 24 hours' peak); on the right the five movers, each gain beside its 48-hour line, over the art
of the week's best sellers. The header's skyline is data: a building an hour, as tall as the users
then online (overview_skyline).

A mover's gain is its players now over its average in the week before, which is dashed on its line.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from plugins.base_plugin import steam_studios
from plugins.steam_charts.overview_skyline import draw_skyline
from plugins.steam_charts.overview_titles import WHITE, draw_name_band, draw_ribbon, white_glyph
from utils.flat_icons import draw_icon
from utils.image_badges import draw_image_badge
from utils.theme_utils import contrast_ratio

ICON_DIR = Path(__file__).resolve().parent / "assets" / "icons"
# SteamCharts' own site icon, SOURCE_ICON_SIZE square before its address in the header.
SOURCE_ICON_PATH = Path(__file__).resolve().parent / "assets" / "steamcharts_icon.png"
SOURCE_ICON_SIZE = 16
# The header: the wordmark, the skyline and the users online, all standing on one rule.
HEADER_H, SKYLINE_LEFT, SKYLINE_TOP = 47, 268, 18
SECTION_TOP, ROWS_TOP = 49, 74
# How far a section's ribbon runs from its board's left edge.
PLAYED_RIBBON, SIDE_RIBBON = 296, 206
# Both boards share one row and one size of art (Steam's own 460x215), at each board's left end.
PLAYED_LEFT, PLAYED_RIGHT, MOVERS_LEFT, MOVERS_RIGHT = 0, 452, 468, 792
ROW_H, COVER, TEXT_GAP = 58, (124, 58), 10
PLAYED_ROWS, MOVER_ROWS = 7, 5
# The band under a game's name, from its art to the board's end.
PLAYED_BAND_H, MOVER_BAND_H, PLAYED_BAND_RIGHT = 25, 20, 460
# The best sellers' art (published 231x87) fills what the movers leave of their column.
SELLERS_TOP, SELLERS_ART_TOP, SELLER_GRID = ROWS_TOP + MOVER_ROWS * ROW_H + 2, 390, (3, 2)
BAR_H, MOVER_SPARK_W = 8, 66
# The paler tone that carries a bar on to its peak.
PEAK_TONE = 0.32
# A studio's official logo is drawn to one area rather than one height, so a wide wordmark and a
# square badge weigh the same (larger for one whose fine lines need it); an avatar's emblem stands before the studio's name.
LOGO_AREAS, LOGO_HEIGHTS, LOGO_MAX_W = (700, 1100), (11, 16), 84
EMBLEM_H, EMBLEM_W = 14, 40
# A mark is inked when its colours have less than this contrast with the page (a white page, a black
# one: a dark grey that measures 2 against black still does not read there)...
STUDIO_MIN_CONTRAST = {"day": 1.7, "night": 3.0}
# ...unless at least this share of it already stands out (it keeps its own colours).
STUDIO_KEEP_SHARE = 0.25
NAME_SIZES = (17, 16, 15, 14, 13, 12, 11)
FIRST_WEEK_DAYS, NEW_RELEASE_DAYS = 7, 30
# Steam's bands for a game's reviews: positive from 70 percent, mixed from 40.
REVIEWS_GOOD, REVIEWS_MIXED = 70, 40
# The Steam logo (x, y, size) and the wordmark's lettering beside it, larger than its own pixels.
LOGO_BOX = (8, 2, 42)
WORDMARK_LEFT, WORDMARK_TOP, LETTERING_SCALE = 58, 6, 1.28
# Where the wordmark's pieces sit in its own 320x72 pixels: the skyline's first building,
# the end of the lettering, the row below "STEAM CHARTS" and the underline's first row.
SKYLINE_X, LETTERING_END, LETTERING_BOTTOM, UNDERLINE_TOP = 116, 158, 58, 70
# Refined accents rather than the panel's pure inks; night lifts each tone.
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


def _wordmark_lettering(source):
    """The title wordmark's lettering, without the drawn skyline beside and under it (the page's
    own stands for it) or the underline."""
    lettering = source.copy()
    clear = Image.new("L", source.size, 0)
    mask_draw = ImageDraw.Draw(clear)
    mask_draw.rectangle((LETTERING_END, 0, *source.size), fill=255)
    mask_draw.rectangle((SKYLINE_X, LETTERING_BOTTOM, *source.size), fill=255)
    mask_draw.rectangle((0, UNDERLINE_TOP - 1, *source.size), fill=255)
    lettering.paste((0, 0, 0, 0), (0, 0), clear)
    return lettering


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
    def _render_live_overview(self, dimensions, chart_groups, totals, theme_context, updated_at_text, now=None):
        night = isinstance(theme_context, dict) and theme_context.get("mode") == "night"
        colors = dict(self._theme_colors(theme_context))
        colors.update(ACCENTS["night" if night else "day"])
        colors["muted"] = _blend(colors["ink"], colors["paper"], 0.66)
        colors["rule"] = _blend(colors["ink"], colors["paper"], 0.22)
        colors["mode"] = "night" if night else "day"
        image = Image.new("RGB", (800, 480), colors["paper"])
        draw = ImageDraw.Draw(image)
        boards = {group.get("table_variant"): group for group in chart_groups}
        played, movers = boards.get("top_games") or {}, boards.get("trending") or {}

        self._overview_header(image, draw, totals or {}, colors, updated_at_text, now or datetime.now(timezone.utc))
        self._overview_played(image, draw, played, colors)
        self._overview_sellers(image, draw, played, colors)
        self._overview_movers(image, draw, movers, colors)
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

    def _overview_header(self, image, draw, totals, colors, updated_at_text, now):
        """The logo and wordmark, the skyline, the users online, the source and the refresh time."""
        self._paste_steam_logo(image, *LOGO_BOX, colors)
        source = self._theme_title_wordmark(colors)
        lettering = _shown(_wordmark_lettering(source)) if source is not None else None
        if lettering is not None:
            lettering = lettering.resize([round(side * LETTERING_SCALE) for side in lettering.size],
                                         Image.Resampling.LANCZOS)
            image.paste(lettering, (WORDMARK_LEFT, WORDMARK_TOP), lettering)

        # The source by its own site icon (green bars on a dark tile) before its address.
        small = self._font(10)
        site_left = 792 - draw.textlength("steamcharts.com", font=small)
        draw.text((site_left, 6), "steamcharts.com", font=small, fill=colors["muted"])
        source_icon = _steamcharts_icon(SOURCE_ICON_SIZE)
        if source_icon is not None:
            site_left -= 4 + source_icon.width
            image.paste(source_icon, (round(site_left), 5), source_icon)
        refreshed_left = 792 - draw.textlength(updated_at_text or "", font=small)
        draw.text((refreshed_left, 25), updated_at_text or "", font=small, fill=colors["muted"])

        right = min(site_left, refreshed_left) - 18
        online, day_ago = totals.get("online"), totals.get("day_ago")
        if online:
            number, number_font = wan(online), self._font(23, "bold")
            label = "Steam 在线" + (f" ‧ 较昨日 {online / day_ago - 1:+.1%}" if day_ago else "")
            right -= max(draw.textlength(label, font=small), draw.textlength(number, font=number_font))
            draw.text((right, 4), label, font=small, fill=colors["ink"])
            draw.text((right, 41), number, font=number_font, fill=colors["ink"], anchor="ls")
            right -= 22
        drawn = draw_skyline(draw, (SKYLINE_LEFT, SKYLINE_TOP, right, HEADER_H - 1), totals.get("hours"), now.tzinfo,
                             colors, colors["mode"])
        if drawn:
            draw.text((SKYLINE_LEFT, 4), "近 48 小时在线", font=small, fill=colors["ink"])
            if totals.get("online_peak"):
                # The gold building's figure, by a square of its colour.
                text = f"最高 {wan(totals['online_peak'])}"
                text_left = right - draw.textlength(text, font=small)
                draw.text((text_left, 4), text, font=small, fill=colors["ink"])
                draw.rectangle((text_left - 11, 7, text_left - 5, 13), fill=colors["gold"])
        draw.line((0, HEADER_H, 800, HEADER_H), fill=colors["ink"], width=2)

    def _overview_heading(self, image, draw, section, box, note_right, icon, title, note, colors):
        """A section's title in white on its ribbon and, at the board's right end, what its figures
        measure."""
        left, top, right, bottom = box
        draw_ribbon(image, box, section)
        middle, x = (top + bottom) / 2, left + 8
        badge = _icon(icon, 64)
        glyph = white_glyph(badge) if badge is not None else None
        if glyph is not None:
            glyph = ImageOps.contain(glyph, (18, 16), method=Image.Resampling.LANCZOS)
            image.paste(glyph, (x, round(middle - glyph.height / 2)), glyph)
            x += glyph.width + 7
        draw.text((x, middle), title, font=self._font(17, "bold"), fill=WHITE, anchor="lm")
        note_font = self._font(10)
        if draw.textlength(note, font=note_font) <= note_right - right - 4:
            draw.text((note_right, middle), note, font=note_font, fill=colors["ink"], anchor="rm")

    # -- the most played -------------------------------------------------------------
    def _overview_played(self, image, draw, group, colors):
        games = (group.get("games") or [])[:PLAYED_ROWS]
        self._overview_heading(image, draw, "played", (PLAYED_LEFT, SECTION_TOP, PLAYED_LEFT + PLAYED_RIBBON, ROWS_TOP),
                               PLAYED_RIGHT, "live", f"在线人数 TOP {len(games) or PLAYED_ROWS}", "", colors)
        # One scale for all the bars: the most any of them had in the last 24 hours.
        counts = [value for game in games for value in (game.get("current_players"), game.get("peak_24h"))
                  if isinstance(value, (int, float))]
        if any(isinstance(game.get("peak_24h"), (int, float)) for game in games):
            self._overview_bar_key(draw, PLAYED_RIGHT, (SECTION_TOP + ROWS_TOP) / 2, colors)
        for index, game in enumerate(games):
            top = ROWS_TOP + index * ROW_H
            self._overview_cover(image, draw, (PLAYED_LEFT, top), COVER, game, colors)
            self._overview_badges(image, draw, (PLAYED_LEFT, top), COVER, game, colors)
            self._overview_played_row(image, draw, top, game, max(counts, default=0), colors)

    def _overview_bar_key(self, draw, right, middle, colors):
        """What the bars' two tones are, at the board's right end."""
        font = self._font(11)
        for label, colour in (("24h 峰值", _blend(colors["blue"], colors["paper"], PEAK_TONE)), ("现在", colors["blue"])):
            right -= draw.textlength(label, font=font)
            draw.text((right, middle), label, font=font, fill=colors["ink"], anchor="lm")
            draw.rectangle((right - 14, middle - 4, right - 5, middle + 4), fill=colour)
            right -= 26

    def _overview_played_row(self, image, draw, top, game, scale, colors):
        """Beside the art: the name and the players now, their bar, then the studio, the reviews and
        the all-time record."""
        left, store = PLAYED_LEFT + COVER[0] + TEXT_GAP, game.get("store") or {}
        current, peak = game.get("current_players"), game.get("peak_24h")
        number = f"{current:,}" if isinstance(current, (int, float)) else str(game.get("current_players_fmt") or "--")
        number_font = self._font(21, "bold")
        ink = self._overview_name_band(image, (PLAYED_LEFT + COVER[0], top, PLAYED_BAND_RIGHT, top + PLAYED_BAND_H), game, colors)
        draw.text((PLAYED_RIGHT, top + 20), number, font=number_font, fill=ink, anchor="rs")
        self._overview_name(draw, (left, top + 4), str(game.get("name") or ""),
                            PLAYED_RIGHT - draw.textlength(number, font=number_font) - 12 - left, ink, 17)
        for value, colour in ((peak, _blend(colors["blue"], colors["paper"], PEAK_TONE)), (current, colors["blue"])):
            if isinstance(value, (int, float)) and value > 0 and scale:
                draw.rectangle((left, top + 29, left + max(2, (PLAYED_RIGHT - left) * value / scale), top + 28 + BAR_H),
                               fill=colour)

        middle, small = top + 48, self._font(11)
        record, released = game.get("peak_all"), _release_date(str(store.get("release") or ""))
        text = f"历史最高 {wan(record)}" if isinstance(record, (int, float)) else f"{released:%Y/%m/%d} 上线" if released else \
            "尚未发售" if store.get("release") else ""
        text_left = PLAYED_RIGHT - draw.textlength(text, font=small)
        draw.text((text_left, middle), text, font=small, fill=colors["ink"], anchor="lm")
        room = text_left - 12 - left
        x = left + self._overview_studio(image, draw, (left, middle), store, room - 54, colors) + 6
        self._overview_reviews(image, draw, (x, middle), store, left + room - x, colors)

    # -- the best sellers ------------------------------------------------------------
    def _overview_sellers(self, image, draw, group, colors):
        """The week's best sellers under the movers: their store capsules, which carry the games' own
        names, side by side to the page's right and bottom edges."""
        columns, lines = SELLER_GRID
        rows = [row for row in group.get("sellers") or [] if self._decode_data_image(row.get("image")) is not None]
        rows = rows[:columns * lines]
        if not rows:
            return
        top = SELLERS_ART_TOP
        self._overview_heading(image, draw, "sellers", (MOVERS_LEFT, SELLERS_TOP, MOVERS_LEFT + SIDE_RIBBON, top),
                               MOVERS_RIGHT, "price", f"本周热销 TOP {len(rows)}", "Steam 美区", colors)
        for index, row in enumerate(rows):
            column, line = index % columns, index // columns
            x, y = (MOVERS_LEFT + (800 - MOVERS_LEFT) * column // columns, top + (480 - top) * line // lines)
            size = (MOVERS_LEFT + (800 - MOVERS_LEFT) * (column + 1) // columns - x, top + (480 - top) * (line + 1) // lines - y)
            self._overview_cover(image, draw, (x, y), size, row, colors)
            draw_image_badge(image, draw, (x + 3, y + 3), str(row.get("rank") or index + 1), font=self._font(11, "bold"))

    # -- the movers ------------------------------------------------------------------
    def _overview_movers(self, image, draw, group, colors):
        games = (group.get("games") or [])[:MOVER_ROWS]
        note = "较前 7 天均值" if any(_week_base(game) for game in games) else "24 小时涨幅"
        self._overview_heading(image, draw, "movers", (MOVERS_LEFT, SECTION_TOP, MOVERS_LEFT + SIDE_RIBBON, ROWS_TOP),
                               MOVERS_RIGHT, "trending", "热门飙升", note, colors)
        for index, game in enumerate(games):
            top = ROWS_TOP + index * ROW_H
            self._overview_cover(image, draw, (MOVERS_LEFT, top), COVER, game, colors)
            self._overview_badges(image, draw, (MOVERS_LEFT, top), COVER, game, colors)
            self._overview_mover_row(image, draw, (MOVERS_LEFT + COVER[0] + TEXT_GAP, top, MOVERS_RIGHT), game, colors)

    def _overview_mover_row(self, image, draw, box, game, colors):
        """The name; the gain and the players now beside the 48-hour line, which wears the gain's
        colour over a dashed line at the week's average; then the studio and the price."""
        left, top, right = box
        store = game.get("store") or {}
        ink = self._overview_name_band(image, (MOVERS_LEFT + COVER[0], top, 800, top + MOVER_BAND_H), game, colors)
        self._overview_name(draw, (left, top + 2), str(game.get("name") or ""), right - left, ink, 15)
        change, current = self._overview_change(game), game.get("current_players")
        colour = colors["up"] if (change or 0) >= 0 else colors["down"]
        column = right - MOVER_SPARK_W
        x = left
        if isinstance(change, (int, float)):
            text = f"{change:+,.0f}%"
            draw.text((x, top + 38), text, font=self._font(19, "bold"), fill=colour, anchor="ls")
            x += draw.textlength(text, font=self._font(19, "bold")) + 5
        count = f"{current:,} 人" if isinstance(current, (int, float)) else str(game.get("current_players_fmt") or "")
        count = next((form for form in (count, f"{wan(current)}人") if x + draw.textlength(form, font=self._font(11)) <= column - 4), "")
        draw.text((x, top + 38), count, font=self._font(11), fill=colors["ink"], anchor="ls")
        spark = game.get("spark") or []
        if len(spark) > 1:
            self._overview_spark(draw, (column, top + 21, right - 3, top + 38), spark, colour, colors, base=_week_base(game))
        price_left = self._overview_price(draw, (right, top + 54), store, colors)
        self._overview_studio(image, draw, (left, top + 49), store, price_left - 8 - left, colors)

    def _overview_price(self, draw, xy, store, colors):
        """The price ending at ``xy`` on its baseline, after Steam's own discount block; returns
        where it starts."""
        (x, y), price, discount = xy, str(store.get("price") or ""), store.get("discount")
        font = self._font(13, "bold")
        x -= draw.textlength(price, font=font)
        draw.text((x, y), price, font=font, fill=colors["ink"], anchor="ls")
        if discount and price:
            label, block_font = f"-{discount}%", self._font(10, "bold")
            width = draw.textlength(label, font=block_font) + 6
            x -= width + 4
            draw.rectangle((x, y - 11, x + width, y + 2), fill=colors["up"])
            draw.text((x + 3, y - 1), label, font=block_font, fill=colors["paper"], anchor="ls")
        return x

    # -- what both boards print ------------------------------------------------------
    def _overview_name(self, draw, xy, name, room, ink, largest):
        """A game's name, smaller before it is cut short; returns its width."""
        sizes = [size for size in NAME_SIZES if size <= largest]
        font = next((self._font(size, "bold") for size in sizes
                     if draw.textlength(name, font=self._font(size, "bold")) <= room), self._font(sizes[-1], "bold"))
        text = self._overview_clip(draw, name, font, room)
        draw.text((xy[0], xy[1] + largest - 2), text, font=font, fill=ink, anchor="ls")
        return draw.textlength(text, font=font)

    def _overview_name_band(self, image, box, game, colors):
        """A strip of the game's key art (its cover's without any) under its name; returns the ink
        for what stands on it (the page's own without either)."""
        art = self._decode_data_image(game.get("strip")) or self._decode_data_image(game.get("image"))
        if art is None:
            return colors["ink"]
        draw_name_band(image, box, art)
        return WHITE

    def _overview_reviews(self, image, draw, xy, store, room, colors):
        """How many percent of a game's reviews are positive by a thumb, after Steam's word for it
        where that fits; returns the width with its gap, 0 when there is none or no room."""
        percent = store.get("review_percent")
        if percent is None:
            return 0
        font, (x, y) = self._font(10, "bold"), xy
        colour = colors["up"] if percent >= REVIEWS_GOOD else colors["gold"] if percent >= REVIEWS_MIXED else colors["down"]
        for label in (f"{store.get('review_label') or ''} ".lstrip(), ""):
            label_w = draw.textlength(label, font=self._font(10))
            width = 14 + label_w + draw.textlength(f"{percent}%", font=font)
            if width <= room:
                self._overview_icon(image, draw, "reviews", "ok", (x, y - 6), 12, colour, colors)
                draw.text((x + 14, y), label, font=self._font(10), fill=colors["ink"], anchor="lm")
                draw.text((x + 14 + label_w, y), f"{percent}%", font=font, fill=colour, anchor="lm")
                return width + 7
        return 0

    def _overview_studio(self, image, draw, xy, store, room, colors):
        """A game's studio, centred on ``xy``'s height: its official logo alone; without one its
        Steam avatar's emblem before its name (an emblem does not say who it is); a photo or a mark
        that does not read at this size is left out. Returns the width with its gap."""
        x, middle = xy
        paper, ink, contrast = tuple(colors["paper"][:3]), tuple(colors["ink"][:3]), STUDIO_MIN_CONTRAST[colors["mode"]]
        logo = self._decode_data_image(store.get("studio_wordmark"))
        for area in LOGO_AREAS if logo is not None else ():
            mark = _logo_mark(logo.convert("RGBA"), area, min(LOGO_MAX_W, room))
            if steam_studios.legible(mark):
                mark = _on_page(mark, paper, ink, contrast)
                image.paste(mark, (round(x), round(middle - mark.height / 2)), mark)
                return mark.width + 7
        name = str(store.get("studio") or store.get("developer") or "")
        if not name:
            return 0
        start, avatar = x, self._decode_data_image(store.get("studio_logo"))
        emblem = None
        if avatar is not None:
            emblem = steam_studios.one_ink_mark(avatar, ink) or steam_studios.cut_ground(avatar)
        if emblem is not None:
            emblem = ImageOps.contain(emblem, (EMBLEM_W, EMBLEM_H), method=Image.Resampling.LANCZOS)
            if steam_studios.legible(emblem):
                emblem = _on_page(emblem, paper, ink, contrast)
                image.paste(emblem, (round(x), round(middle - emblem.height / 2)), emblem)
                x += emblem.width + 4
        font = self._font(10)
        room -= x - start
        names = _studio_names(name)
        text = next((form for form in names if draw.textlength(form, font=font) <= room), None) or self._overview_clip(
            draw, names[-1], font, room)
        draw.text((x, middle), text, font=font, fill=colors["ink"], anchor="lm")
        return x + draw.textlength(text, font=font) + 7 - start

    def _overview_cover(self, image, draw, xy, size, game, colors):
        """The store art, square to the page's edge and to the rows above and below it; without any,
        the game's name on a quiet ground."""
        x, y = xy
        cover = self._decode_data_image(game.get("image"))
        if cover is not None:
            image.paste(ImageOps.fit(cover.convert("RGB"), size, method=Image.Resampling.LANCZOS), (x, round(y)))
            return
        draw.rectangle((x, y, x + size[0] - 1, y + size[1] - 1), fill=_blend(colors["blue"], colors["paper"], 0.2))
        font = self._font(12, "bold")
        draw.text((x + size[0] / 2, y + size[1] / 2), self._overview_clip(draw, game.get("name"), font, size[0] - 12),
                  font=font, fill=colors["ink"], anchor="mm")

    def _overview_badges(self, image, draw, xy, size, game, colors):
        """The rank in the art's corner and, along its foot, a new release's tag or that the game is
        new to the board."""
        x, y = xy[0], round(xy[1])
        rank = int(game.get("rank") or 0)
        if rank:
            draw_image_badge(image, draw, (x + 3, y + 3), str(rank), font=self._font(11, "bold"))
        tag = self._overview_release_tag(game)
        fill = colors["blue"]
        if not tag and game.get("rank_move") == "new":
            tag, fill = "新上榜", colors["gold"]
        if tag:
            font = self._font(10, "bold")
            right, foot = x + size[0] - 3, y + size[1] - 3
            width = draw.textlength(tag, font=font) + 10
            draw.rounded_rectangle((right - width, foot - 15, right, foot), radius=4, fill=fill)
            draw.text((right - width / 2, foot - 7), tag, font=font, fill=colors["paper"], anchor="mm")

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

    def _overview_spark(self, draw, box, values, colour, colors, base=None):
        """A filled trend line ending on a dot; ``base`` adds a dashed line at that value."""
        left, top, right, bottom = box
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


def _studio_names(name):
    """A studio's name without its legal form ("Cygames, Inc." is Cygames), then, for a narrow
    place, without the word that says it is a studio ("Grinding Gear Games")."""
    name = re.sub(r"[,\s]+(?:inc|ltd|llc|corp|co|gmbh)\.?$", "", name.strip(), flags=re.IGNORECASE)
    return [name, re.sub(r"\s+(?:Games|Studios?|Entertainment|Interactive)$", "", name)]


def _logo_mark(logo, area, widest):
    """An official logo at the size it is shown: ``area`` px large within LOGO_HEIGHTS and ``widest``."""
    height = min(max((area * logo.height / logo.width) ** 0.5, LOGO_HEIGHTS[0]), LOGO_HEIGHTS[1])
    scale = min(height / logo.height, widest / logo.width)
    return logo.resize((max(1, round(logo.width * scale)), max(1, round(logo.height * scale))), Image.Resampling.LANCZOS)


def _on_page(mark, paper, ink, contrast):
    """A studio mark off its ground, as it reads on the page: in its own colours while enough of it
    stands out from the paper (what does not just melts in: Valve's white box, its red letters
    left), else with its faint parts in the page's ink (a white logo on a white page)."""
    visible = [pixel[:3] for pixel in mark.get_flattened_data() if pixel[3] > 128]
    strong = sum(contrast_ratio(pixel, paper) >= contrast for pixel in visible)
    if visible and strong >= len(visible) * STUDIO_KEEP_SHARE:
        return mark
    inked = mark.copy()
    pixels = inked.load()
    for y in range(inked.height):
        for x in range(inked.width):
            red, green, blue, alpha = pixels[x, y]
            if alpha and contrast_ratio((red, green, blue), paper) < contrast:
                pixels[x, y] = (*ink, alpha)
    return inked
