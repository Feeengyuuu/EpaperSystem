"""A two-column tennis scoreboard for the lower-left region.

Each tournament has one heading. Each match uses two aligned player rows.
When both sides are quoted, a single decimal odds column follows the set scores.
"""

from datetime import datetime
import re

from .common import *
from . import tennis, tennis_events, tennis_photos
from .tennis_places import venue_label
from .icon_marks import espn_flag_url
from utils.tennis_font import tour_font
from .sport_type import sport_panel

SportsDashboard = None

TOUR_MARKS = {"ATP": os.path.join(LOCAL_TEAM_LOGO_DIR, "atp.png"), "WTA": os.path.join(LOCAL_TEAM_LOGO_DIR, "wta.png")}
COLUMN_GAP = 12
HEAD_HEIGHT = 26
SET_W = 20
ODDS_WIDTH = 43
# The share of a WTA torso cut-out kept to match a headshot's framing (head and shoulders).
TORSO_BUST_SHARE = 0.5
# The share of a Wikidata photo's width, from its top middle, kept as the player's head.
WIKI_HEAD_SHARE = 0.62
# A seeded player's tennis-ball mark (_tennis_seed_icon): optic-yellow felt, a darker rim, white
# seams and the seed in dark ink; cached by (seed, size).
SEED_BALL = (214, 232, 60)
SEED_RIM = (128, 146, 30)
SEED_SEAM = (255, 255, 255)
SEED_INK = (20, 24, 16)
SEED_ICON_CACHE = {}
# The place beside the tournament's name, by its logo (tennis.place_mark), in this box at most (tall
# enough for a crest such as the Royal Tennis Hall's in the 24 px header); a venue named in words takes
# at most this share of the header.
PLACE_LOGO = (72, 20)
VENUE_SHARE = 0.36
VENUE_ICON_WIDTH, VENUE_ICON_HEIGHT, VENUE_ICON_GAP = 15, 11, 3
# The draw a column shows, after the tournament's name: a joint event's two columns read alike without it.
DRAW_ZH = {"ATP": "男单", "WTA": "女单"}
DRAW_GAP = 6
# Events whose own logo does not say their name at the header's size (a wreath, a crest, a past
# sponsor): the name in words stays beside it.
FAINT_MARKS = {"gstaad", "estoril", "winston_salem", "barcelona", "acapulco", "houston", "wta_hamburg"}
SPONSOR_TAIL = re.compile(r"\s+(?:presented|powered|présenté|presentado)\s+(?:by|par|por)\s.*", re.I)


def match_state_label(match, now):
    if match.get("state") == "in":
        return "进行中"
    moment = tennis._scheduled_start(match) if match.get("state") == "pre" else tennis._date(match.get("date"))
    local = moment.astimezone(now.tzinfo) if moment and isinstance(now, datetime) and now.tzinfo else moment
    detail = str(match.get("detail") or "").lower()
    if match.get("state") == "post":
        if "retired" in detail:
            return "对手退赛"
        if "walkover" in detail:
            return "不战而胜"
        if local and isinstance(now, datetime) and local.date() < now.date():
            return f"{local:%m/%d} 完赛"
        return "已结束"
    if local is None:
        return "待定"
    return f"{local:%m/%d %H:%M}"


def _short_name(player):
    name = str(player.get("name") or "").strip()
    parts = name.split()
    return (name, f"{parts[0][0]}. {' '.join(parts[1:])}", parts[-1]) if len(parts) > 1 else (name,)


class TennisRenderMixin:
    @sport_panel("TENNIS")
    def _draw_tennis_panel(self, image, draw, bounds, card, source_state, now):
        x1, y1, x2, y2 = [int(value) for value in bounds]
        draw.rectangle((x1, y1, x2, y2), fill=COLORS["panel"])
        columns = tennis.card_columns(card)
        if not columns:
            self._draw_centered_in_box(draw, bounds, "本周暂无网球赛事", self._font(15, True), COLORS["text"])
            return
        left, top, right, bottom = x1 + 5, y1 + 2, x2 - 5, y2 - 2
        if "STALE" in str(source_state):
            self._draw_text_in_box(draw, (left + 3, bottom - 15, right, bottom), "ESPN  旧缓存",
                                   self._font(11, True), COLORS["text"])
            bottom -= 16
        width = (right - left - COLUMN_GAP * (len(columns) - 1)) // len(columns)
        for index, entry in enumerate(columns):
            x = left + index * (width + COLUMN_GAP)
            if index:
                draw.line((x - COLUMN_GAP // 2, top, x - COLUMN_GAP // 2, bottom), fill=COLORS["line"])
            self._draw_tennis_column(image, draw, (x, top, x + width, bottom), entry["tour"], entry, now, COLORS["blue"])

    def _draw_tennis_column(self, image, draw, box, tour, entry, now, accent):
        x1, y1, x2, y2 = [int(value) for value in box]
        tournament = entry.get("tournament") or {}
        header = (x1, y1, x2, y1 + HEAD_HEIGHT)
        if entry.get("continued"):
            self._draw_tennis_continued_head(draw, header, tour, tournament, accent)
        else:
            self._draw_tennis_event_head(image, draw, header, tour, tournament, accent)
        top = y1 + HEAD_HEIGHT + 2
        draw.rectangle((x1, top - 2, x2, top - 1), fill=COLORS["text"])
        matches = entry.get("shown") or []
        for index, match in enumerate(matches):
            start = top + (y2 - top + 1) * index // len(matches)
            end = top + (y2 - top + 1) * (index + 1) // len(matches) - 1
            self._draw_tennis_match(image, draw, (x1, start, x2, end), match, now, accent, tour=tour)

    def _draw_tennis_continued_head(self, draw, box, tour, tournament, accent):
        """The header of a column that carries on the tournament beside it: what it holds and, where
        ESPN names one, last year's champion."""
        x1, y1, x2, y2 = [int(value) for value in box]
        title_font = self._tennis_font(tour, 12, True)
        title = f"更多{DRAW_ZH[tour]}对阵"
        self._draw_text_in_box(draw, (x1 + 8, y1, x2 - 8, y2), title, title_font, COLORS["text"])
        champion = str(tournament.get("champion") or "")
        if not champion:
            return
        left = x1 + 8 + self._text_width(draw, title, title_font) + 12
        tag_font = self._tennis_font(tour, 9, True)
        tag = "上届冠军"
        tag_w = self._text_width(draw, tag, tag_font) + 8
        champion, name_font = self._tennis_fit(draw, champion, x2 - 8 - left - tag_w - 5, 10, tour, bold=True, min_size=8)
        name_w = self._text_width(draw, champion, name_font)
        tag_left = x2 - 8 - name_w - 5 - tag_w
        if not champion or tag_left < left:
            return
        draw.rounded_rectangle((tag_left, y1 + 5, tag_left + tag_w, y2 - 5), radius=4, fill=accent,
                               outline=COLORS["border"], width=1)
        self._draw_centered_in_box(draw, (tag_left, y1 + 5, tag_left + tag_w, y2 - 5), tag, tag_font, (255, 255, 255))
        self._draw_text_in_box(draw, (x2 - 8 - name_w, y1, x2 - 6, y2), champion, name_font, COLORS["text"], align="right")

    def _draw_tennis_event_head(self, image, draw, box, tour, tournament, accent):
        x1, y1, x2, _y2 = [int(value) for value in box]
        # The tournament by its official mark: a Grand Slam's logo, else the event's own logo
        # (tennis_events), else the ATP's tier stamp or the WTA's tier tag; a WTA event without either
        # by the tour's wordmark and its tier as a badge.
        key = tennis.tournament_mark(tournament)
        event = tennis_events.event_for(tournament) or {}
        path = os.path.join(LOCAL_TEAM_LOGO_DIR, f"{key}.png") if key else TOUR_MARKS[tour]
        boxed = key == event.get("mark") and event.get("ink") == "boxed"
        mark = self._load_local_logo(path, (66, 20) if key and key != "wta" else (40, 14), alpha_threshold=8,
                                     keep_ground=boxed)
        x = x1 + 8
        if mark:
            # A logo printed on its own dark box keeps its colours by night (its letters are white).
            if not boxed:
                mark = self._kit_title_wordmark(SportsDashboard._night_inked_mark(mark))
            image.paste(mark, (x, y1 + (HEAD_HEIGHT - mark.height) // 2), mark)
            x += mark.width + 6
        category = tennis.tournament_category(tournament)
        if key in (None, "wta") and category in ("1000", "500", "250", "125"):
            badge_font = self._font(9, True)
            badge_w = self._text_width(draw, category, badge_font) + 10
            draw.rounded_rectangle((x, y1 + 6, x + badge_w, y1 + HEAD_HEIGHT - 6), radius=4,
                                   fill=accent, outline=COLORS["border"], width=1)
            self._draw_centered_in_box(draw, (x, y1 + 6, x + badge_w, y1 + HEAD_HEIGHT - 6), category, badge_font,
                                       (255, 255, 255))
            x += badge_w + 6
        name = tournament.get("name_zh") or tournament.get("name") or tour
        # The place by its official logo (the host city's or the venue's), else the venue by name
        # (tennis_events), else the city ESPN gives.
        place_key = tennis.place_mark(tournament)
        place = self._load_local_logo(os.path.join(LOCAL_TEAM_LOGO_DIR, f"{place_key}.png"), PLACE_LOGO,
                                      alpha_threshold=8) if place_key else None
        city = "" if place is not None else event.get("venue") or tournament.get("city") or ""
        if place is None and city:
            # Reuse already verified shared venue artwork before falling back to a court pictogram.
            place = self._kit_venue_logo(city, PLACE_LOGO)
            if place is not None:
                city = ""
        city = venue_label(city)
        city_font = self._tennis_font(tour, 9)
        icon_room = VENUE_ICON_WIDTH + VENUE_ICON_GAP if city else 0
        if city:
            city, city_font = self._tennis_fit(draw, city, (x2 - x1) * VENUE_SHARE - icon_room,
                                              9, tour, min_size=8)
        city_w = place.width if place is not None else (self._text_width(draw, city, city_font) + icon_room if city else 0)
        whole = SPONSOR_TAIL.sub("", str(name))
        name, name_font, draw_w = self._tennis_title_fit(draw, whole, x2 - x - city_w - 14, tour)
        named = mark and key and key == event.get("mark") and event["key"] not in FAINT_MARKS
        if name != whole and named:
            # The event's own logo already names it; a cut name beside it would add nothing.
            name, name_font = "", self._tennis_font(tour, 14, True)
        elif name != whole and city_w:
            # The tournament's whole name comes before its place, if that is what it takes.
            alone = self._tennis_title_fit(draw, whole, x2 - x - 14, tour)
            if alone[0] == whole:
                city, city_w, place = "", 0, None
                name, name_font, draw_w = alone
        end = x2 - city_w - 10
        if name:
            self._draw_text_in_box(draw, (x, y1, end - draw_w - DRAW_GAP, y1 + HEAD_HEIGHT), name, name_font, COLORS["text"])
            x += self._text_width(draw, name, name_font) + DRAW_GAP
        self._draw_text_in_box(draw, (x, y1, end, y1 + HEAD_HEIGHT), DRAW_ZH[tour], name_font, COLORS["text"])
        if place is not None:
            if place_key not in tennis_events.VENUE_MARKS_IN_COLOUR:
                place = SportsDashboard._night_inked_mark(place)
            place = self._kit_title_wordmark(place)
            image.paste(place, (x2 - 8 - place.width, y1 + (HEAD_HEIGHT - place.height) // 2), place)
        elif city:
            left = x2 - city_w - 8
            self._draw_tennis_venue_icon(draw, left, y1 + (HEAD_HEIGHT - VENUE_ICON_HEIGHT) // 2)
            self._draw_text_in_box(draw, (left + icon_room, y1, x2 - 6, y1 + HEAD_HEIGHT), city, city_font, COLORS["text"],
                                   align="right")

    def _tennis_title_fit(self, draw, name, room, tour):
        """(name, font, the width of the draw's label) with the label (DRAW_ZH) after the name in ``room``."""
        for size in range(14, 9, -1):
            font = self._tennis_font(tour, size, True)
            label = self._text_width(draw, DRAW_ZH[tour], font)
            fitted, font = self._tennis_fit(draw, name, room - label - DRAW_GAP, size, tour, bold=True, min_size=size)
            if fitted == name:
                break
        return fitted, font, label

    @staticmethod
    def _draw_tennis_venue_icon(draw, x, y):
        """A generic court pictogram, never presented as a venue's official trademark."""
        right, bottom = x + VENUE_ICON_WIDTH - 1, y + VENUE_ICON_HEIGHT - 1
        ink = COLORS["text"]
        draw.rectangle((x, y, right, bottom), outline=ink, width=1)
        draw.line((x, y + 2, right, y + 2), fill=ink, width=1)
        draw.line((x, bottom - 2, right, bottom - 2), fill=ink, width=1)
        draw.line((x + 7, y, x + 7, bottom), fill=ink, width=1)
        draw.line((x + 3, y + 2, x + 3, bottom - 2), fill=ink, width=1)
        draw.line((right - 3, y + 2, right - 3, bottom - 2), fill=ink, width=1)
        draw.line((x + 3, y + 5, right - 3, y + 5), fill=ink, width=1)

    def _draw_tennis_match(self, image, draw, box, match, now, accent, tour=None):
        x1, y1, x2, y2 = [int(value) for value in box]
        live = match.get("state") == "in"
        odds = match.get("odds") if match.get("state") in ("pre", "in") else None
        players = match.get("players") or []
        sets = max((len(p.get("sets") or []) for p in players), default=0)
        # Keep the numbers aligned under their own heading, separate from the set scores.
        right = x2 - (ODDS_WIDTH if odds else 0)
        bar = y1 + 17
        draw.rectangle((x1, y1, x2, bar), fill=COLORS["panel_gold"] if live else COLORS["paper"])
        draw.line((x1, y1, x2, y1), fill=COLORS["line"])
        state = match_state_label(match, now)
        scheduled = match.get("state") == "pre" and state != "待定"
        state_font = self._tennis_font(tour, 11, not scheduled)
        state_left = right - 5 - self._text_width(draw, state, state_font)
        self._draw_text_in_box(draw, (state_left, y1 + 1, right - 5, bar), state, state_font,
                               COLORS["text"], align="right")
        if live:
            draw.ellipse((state_left - 10, y1 + 5, state_left - 3, y1 + 12), fill=COLORS["red"], outline=COLORS["text"])
        elif scheduled:
            self._draw_sport_info_icon(draw, "CLOCK", state_left - 12, y1 + 4, accent)
        round_end = state_left - (17 if live or scheduled else 6)
        label = match.get("round_zh") or match.get("round") or ""
        label, font = self._tennis_fit(draw, label, round_end - x1 - 5, 11, tour, bold=True, min_size=10)
        self._draw_text_in_box(draw, (x1 + 4, y1 + 1, round_end, bar), label, font, accent)
        court_left = x1 + 13 + self._text_width(draw, label, font)
        court = match.get("court_zh") or match.get("court") or ""
        if court and round_end - court_left >= 37:
            court, font = self._tennis_fit(draw, court, round_end - court_left, 10, tour, min_size=10)
            self._draw_text_in_box(draw, (court_left, y1 + 1, round_end, bar), court, font, COLORS["text"])

        split = (bar + y2) // 2
        rows = [(bar + 1, split), (split + 1, y2)]
        if odds:
            draw.line((right, y1 + 2, right, y2 - 1), fill=COLORS["line"])
            self._draw_centered_in_box(draw, (right + 1, y1 + 1, x2, bar), "赔率", self._font(11, True), accent)
            for (top, bottom), value in zip(rows, odds):
                text, font = self._tennis_fit(draw, f"{value:.2f}", ODDS_WIDTH - 3, 14, tour,
                                              bold=value < max(odds), min_size=10)
                self._draw_centered_in_box(draw, (right + 1, top, x2, bottom), text, font, COLORS["text"])
        for (top, bottom), player in zip(rows, players):
            self._draw_tennis_player(image, draw, (x1 + 2, top, right - 2, bottom), player, match, sets, tour=tour)

    def _tennis_face(self, url, height):
        size = int(height * 1.22)
        if url.startswith("https://media.prod.tennis.com/"):
            # The cutouts include shoulders. Keep the face recognisable even on a 24 px row.
            photo = self._load_team_logo_for_render(url, height * 5)
            if photo is None:
                return None
            side = min(photo.height, max(1, round(photo.width * 0.71)))
            left = (photo.width - side) // 2
            face = photo.crop((left, 0, left + side, side))
            return face.resize((height, height), Image.LANCZOS)
        if "upload.wikimedia.org/" in url:
            # A Wikidata photo shows the player at play: its top middle (the head) is shown round.
            photo = self._load_icon_flag(url, (height * 6, height * 6))
            if photo is None or min(photo.size) < 4:
                return None
            side = max(2, round(photo.width * WIKI_HEAD_SHARE))
            left, top = (photo.width - side) // 2, 0
            if framing := tennis_photos.COMMONS_FRAMING.get(url):
                x, y, share = framing
                side = max(2, round(photo.width * share))
                left, top = round(photo.width * x), round(photo.height * y)
            photo = photo.convert("RGBA").crop((left, top, left + side, min(photo.height, top + side)))
            photo = ImageOps.fit(photo, (height - 2, height - 2), Image.LANCZOS, centering=(0.5, 0.3))
            mask = Image.new("L", photo.size, 0)
            ImageDraw.Draw(mask).ellipse((0, 0, photo.width - 1, photo.height - 1), fill=255)
            photo.putalpha(mask)
            return photo
        if url.lower().endswith(".jpg"):
            # A photo with its own ground (the WTA's plain headshot) is shown as a round avatar.
            photo = self._load_icon_flag(url, (height * 3, height * 3))
            if photo is None or min(photo.size) < 2:
                return None
            photo = ImageOps.fit(photo.convert("RGBA"), (height - 2, height - 2), Image.LANCZOS, centering=(0.5, 0.2))
            mask = Image.new("L", photo.size, 0)
            ImageDraw.Draw(mask).ellipse((0, 0, photo.width - 1, photo.height - 1), fill=255)
            photo.putalpha(mask)
            return photo
        if "-Torso_" not in url:
            return self._load_team_logo_for_render(url, size)
        torso = self._load_team_logo_for_render(url, size * 3)
        if torso is None:
            return None
        bust = torso.crop((0, 0, torso.width, int(torso.height * TORSO_BUST_SHARE)))
        return ImageOps.contain(bust, (size, height), Image.LANCZOS)

    def _draw_tennis_player(self, image, draw, box, player, match, sets, *, tour=None):
        x1, y1, x2, y2 = [int(value) for value in box]
        middle = (y1 + y2) // 2
        winner = match.get("state") == "post" and player.get("winner")
        serving = match.get("state") == "in" and player.get("serving")
        size = min(36, y2 - y1)
        left = x1 + 1
        top = middle - size // 2
        avatar = (left, top, left + size, top + size)
        if not self._paste_tennis_row_face(image, avatar, player):
            parts = str(player.get("name") or "").split()
            initials = "".join(word[0] for word in (parts[:1] + parts[-1:] if len(parts) > 1 else parts)).upper()
            draw.ellipse(avatar, fill=COLORS["panel_gold"], outline=COLORS["line"])
            self._draw_centered_in_box(draw, avatar, initials, self._font(min(13, size // 2), True), COLORS["text"])
        if player.get("seed"):
            seed = self._tennis_seed_icon(player["seed"], min(14, size - 2))
            image.paste(seed, (left + size - seed.width // 2, top + size - seed.height), seed)
        score_x = x2 - SET_W * sets
        name_end = score_x - (14 if sets or winner or serving else 2)
        name_x = left + size + 9
        if name_end - name_x >= 89:
            flag = player.get("flag") or espn_flag_url(player.get("country"))
            self._draw_flag_icon(image, draw, flag, (name_x, middle - 6, name_x + 18, middle + 6), player.get("country"))
            name_x += 23
        # Prefer a shorter given name to shrinking the whole row to 8 px.
        bold = bool(winner or match.get("state") != "post")
        name_width = name_end - name_x
        for candidate in _short_name(player):
            name, font = self._tennis_fit(draw, candidate, name_width, 15, tour, bold=bold, min_size=13)
            if name == candidate:
                break
        self._draw_text_in_box(draw, (name_x, y1, name_end, y2), name, font, COLORS["text"])
        if winner:
            x = score_x - 13
            draw.line((x, middle, x + 3, middle + 3, x + 10, middle - 4), fill=COLORS["green"], width=2)
        elif serving:
            draw.ellipse((score_x - 12, middle - 4, score_x - 4, middle + 4), fill=SEED_BALL, outline=COLORS["text"])
        for index, (games, tiebreak) in enumerate(player.get("sets") or []):
            start = score_x + index * SET_W
            cell = (start, middle - 9, start + SET_W - 2, middle + 9)
            won_set = self._tennis_set_won(match, index, player)
            if won_set:
                draw.rectangle(cell, fill=COLORS["panel_gold"])
            mark_font = self._tennis_font(tour, 8, True)
            mark_w = self._text_width(draw, str(tiebreak), mark_font) + 1 if tiebreak is not None else 0
            self._draw_centered_in_box(draw, (start, cell[1], cell[2] - mark_w, cell[3]), str(games),
                                       self._tennis_font(tour, 14, won_set), COLORS["text"])
            if tiebreak is not None:
                self._draw_centered_in_box(draw, (cell[2] - mark_w, cell[1], cell[2], middle),
                                           str(tiebreak), mark_font, COLORS["text"])

    def _tennis_font(self, tour, size, bold=False):
        """The tour's own typeface (the ATP's Creato Display, the WTA's General Sans) when installed on the
        device (utils.tennis_font), missing glyphs from the panel's font; else the panel's font."""
        return tour_font(tour, size, bold, self._font(size, bold))

    def _tennis_fit(self, draw, text, max_width, size, tour, bold=False, min_size=8):
        """(text, font) in the tour's typeface: the largest size from ``size`` down to ``min_size`` that
        fits ``max_width``, else ``text`` cut with an ellipsis at ``min_size``."""
        text, max_width = str(text or ""), max(1, int(max_width))
        for step in range(int(size), int(min_size) - 1, -1):
            font = self._tennis_font(tour, step, bold)
            if self._text_width(draw, text, font) <= max_width:
                return text, font
        font = self._tennis_font(tour, min_size, bold)
        low, high, best = 0, len(text), ""
        while low <= high:
            middle = (low + high) // 2
            candidate = text[:middle].rstrip() + "..."
            if self._text_width(draw, candidate, font) <= max_width:
                best, low = candidate, middle + 1
            else:
                high = middle - 1
        return best, font

    def _tennis_seed_icon(self, seed, size):
        """A seeded player's mark: a tennis ball in optic yellow, its white seams at the edges, the
        seed's number in dark ink across it. Drawn four times larger and scaled down, so it stays crisp
        at the row's 16 px; the same in both themes (the ball carries its own contrast)."""
        size = max(8, int(size))
        key = (int(seed), size)
        cached = SEED_ICON_CACHE.get(key)
        if cached is not None:
            return cached
        big = size * 4
        ball = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        pen = ImageDraw.Draw(ball)
        pen.ellipse((0, 0, big - 1, big - 1), fill=SEED_BALL + (255,), outline=SEED_RIM + (255,), width=4)
        # The seams: arcs of two circles centred beyond the ball's left and right edges, kept inside it.
        seams = Image.new("RGBA", (big, big), (0, 0, 0, 0))
        seam_pen = ImageDraw.Draw(seams)
        radius, width = big * 0.78, max(3, round(big * 0.055))
        for cx in (-big * 0.57, big * 1.57):
            seam_pen.ellipse((cx - radius, big / 2 - radius, cx + radius, big / 2 + radius), outline=SEED_SEAM + (255,),
                             width=width)
        inside = Image.new("L", (big, big), 0)
        ImageDraw.Draw(inside).ellipse((4, 4, big - 5, big - 5), fill=255)
        seams.putalpha(ImageChops.multiply(seams.getchannel("A"), inside))
        ball.alpha_composite(seams)
        label = str(int(seed))
        font = self._font(int(big * (0.66 if len(label) == 1 else 0.52)), True)
        # Centred on the digits' own ink, not the font's line box (which sits them low).
        left, top, right, bottom = pen.textbbox((0, 0), label, font=font)
        pen.text(((big - (right - left)) / 2 - left, (big - (bottom - top)) / 2 - top), label, font=font, fill=SEED_INK)
        icon = ball.resize((size, size), Image.LANCZOS)
        SEED_ICON_CACHE[key] = icon
        return icon

    def _paste_tennis_row_face(self, image, box, player):
        """Frame a portrait beside its own name at the same position in every state."""
        x1, y1, x2, y2 = box
        urls = [player.get("headshot"), player.get("photo")]
        if str(urls[1] or "").startswith(("https://media.prod.tennis.com/", "https://upload.wikimedia.org/")):
            urls.reverse()
        for url in urls:
            face = self._tennis_face(url, y2 - y1) if url else None
            if face is not None:
                face = ImageOps.contain(face, (x2 - x1, y2 - y1), Image.LANCZOS)
                image.paste(face, (x1 + (x2 - x1 - face.width) // 2, y1 + (y2 - y1 - face.height) // 2), face)
                return True
        return False

    @staticmethod
    def _tennis_set_won(match, index, player):
        players = match.get("players") or []
        other = next((item for item in players if item is not player), None)
        mine = (player.get("sets") or [])[index] if index < len(player.get("sets") or []) else None
        theirs = (other.get("sets") or [])[index] if other and index < len(other.get("sets") or []) else None
        if not mine or not theirs:
            return False
        # The feed's own mark first: it knows a short set (first to four, Next Gen's) and a match tie-break.
        marks = player.get("sets_won") or []
        if index < len(marks) and marks[index] is True:
            return True
        # A set is won at six games two clear, or seven to five or six; one still in play is not.
        return (mine[0] >= 6 and mine[0] - theirs[0] >= 2) or (mine[0] == 7 and theirs[0] in (5, 6))
