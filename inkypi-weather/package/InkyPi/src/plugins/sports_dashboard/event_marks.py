"""Competition marks for the lower-left panels, bundled locally.

Postseason and finals logos (ALCS, NLCS, World Series, WNBA Finals, NBA
Cup), PGA TOUR event logos and F1 circuit outlines live under
assets/logos/events (events_manifest.json records each source). Marks whose
artwork carries a year are looked up by edition, so a 2026 logo never lands
on a 2027 event; an event without a mark simply draws none.
"""

from PIL import ImageFilter

from .common import *

SportsDashboard = None
# Width of the light contour that keeps a colour mark's dark strokes visible at night.
EVENT_MARK_HALO_PX = 2

EVENT_MARK_DIR = os.path.join(LOCAL_TEAM_LOGO_DIR, "events")
MLB_SERIES_MARKS = {
    (2026, "ALCS"): "mlb/2026_alcs.png",
    (2026, "NLCS"): "mlb/2026_nlcs.png",
    (2026, "WORLD SERIES"): "mlb/2026_world_series.png",
}
WNBA_FINALS_MARKS = {2026: "wnba/2026_finals.png"}
NBA_CUP_MARK = "nba/nba_cup.png"
# (keyword in the ESPN event name, asset) by season; first match wins, so
# "mexico" precedes the generic "open" names.
PGA_EVENT_MARKS = {
    2026: (
        ("baycurrent", "pga/2026_baycurrent.png"),
        ("bermuda", "pga/2026_bermuda.png"),
        ("mexico", "pga/2026_mexico_open.png"),
        ("world wide technology", "pga/2026_world_wide_technology.png"),
        ("austin", "pga/2026_austin.png"),
        ("rsm", "pga/2026_rsm.png"),
        ("procore", "pga/2026_procore.png"),
        ("sanderson", "pga/2026_sanderson_farms.png"),
        ("shriners", "pga/2026_shriners.png"),
        ("isco", "pga/2026_isco.png"),
        ("masters", "pga/2026_masters.png"),
        ("pga championship", "pga/2026_pga_championship.png"),
        ("u.s. open", "pga/2026_us_open.png"),
        ("us open", "pga/2026_us_open.png"),
        ("open championship", "pga/2026_the_open.png"),
        ("the open", "pga/2026_the_open.png"),
        ("players", "pga/2026_players.png"),
    ),
}

# The stage a league's game belongs to, as that stage's official logo for the panel's header: by
# league and season (None: any season), a word in the game's ESPN note (or MLB series) and the
# logo; first match wins. A stage with no logo here leaves the header's caption as it is.
STAGE_MARKS = {
    "MLB": {2026: (("wild card", "mlb/2026_postseason.png"), ("division series", "mlb/2026_postseason.png"),
                   ("alds", "mlb/2026_postseason.png"), ("nlds", "mlb/2026_postseason.png"))},
    "NFL": {2027: (("super bowl", "nfl/2027_super_bowl.png"),)},
    "NCAA": {None: (("college football playoff", "ncaa/cfp.png"), ("cfp ", "ncaa/cfp.png"))},
}

# A game's ESPN note ("NBA Cup - Group Play", "NFL Munich Game") as its competition's or showcase
# game's official logo: by league and season (None: any season), a phrase in the note and the logo;
# first match wins. What the note says after the phrase is its stage (NOTE_STAGES).
NOTE_MARKS = {
    "NBA": {None: (("nba cup", "nba/nba_cup.png"),),
            2026: (("mexico city game", "nba/2026_mexico_city_game.png"),)},
    "NHL": {2026: (("global series", "nhl/2026_global_series.png"),)},
    # A conference's championship game ("ACC Championship", "Big Ten Championship Game") wears the
    # conference's own logo; the space after a short name keeps it a whole word.
    "NCAA": {None: (("big ten ", "ncaa/conf_big_ten.png"), ("big 12 ", "ncaa/conf_big_12.png"),
                    ("mountain west ", "ncaa/conf_mountain_west.png"), ("sun belt ", "ncaa/conf_sun_belt.png"),
                    ("conference usa ", "ncaa/conf_conference_usa.png"), ("c-usa ", "ncaa/conf_conference_usa.png"),
                    ("cusa ", "ncaa/conf_conference_usa.png"), ("american ", "ncaa/conf_american.png"),
                    ("acc ", "ncaa/conf_acc.png"), ("sec ", "ncaa/conf_sec.png"), ("mac ", "ncaa/conf_mac.png"))},
    "NFL": {2026: tuple((f"{city} game", f"nfl/2026_{slug}_game.png") for city, slug in (
        ("london", "london"), ("madrid", "madrid"), ("melbourne", "melbourne"), ("mexico city", "mexico_city"),
        ("munich", "munich"), ("paris", "paris"), ("rio", "rio")))},
}
# A note's stage words in Chinese ("Group Play" -> "小组赛"); first match wins, others are left out.
NOTE_STAGES = (
    (r"\bgroup play\b", "小组赛"), (r"\b(east|west)(?:ern)? group ([a-c])\b", None),
    (r"\bquarter-?finals?\b", "1/4决赛"), (r"\bsemi-?finals?\b", "半决赛"),
    (r"\bchampionship\b|\bfinals?\b", "决赛"),
)


# Jolpica's Location.country -> ISO code of the bundled host flag (F1's own
# race cards identify each Grand Prix by its host flag).
F1_COUNTRY_FLAGS = {
    "australia": "au", "china": "cn", "japan": "jp", "usa": "us", "united states": "us",
    "canada": "ca", "monaco": "mc", "spain": "es", "austria": "at", "uk": "gb",
    "united kingdom": "gb", "great britain": "gb", "belgium": "be", "hungary": "hu",
    "netherlands": "nl", "italy": "it", "azerbaijan": "az", "malaysia": "my",
    "singapore": "sg", "mexico": "mx", "brazil": "br", "qatar": "qa", "uae": "ae",
    "united arab emirates": "ae", "bahrain": "bh", "saudi arabia": "sa",
    "portugal": "pt", "turkey": "tr",
}


class EventMarksMixin:
    # Lookups -------------------------------------------------------------------

    @staticmethod
    def _event_mark_file(relative):
        if not relative:
            return None
        path = os.path.join(EVENT_MARK_DIR, relative)
        return path if os.path.exists(path) else None

    @staticmethod
    def _event_mark_year(event):
        start = (event or {}).get("start")
        return start.astimezone(timezone.utc).year if isinstance(start, datetime) else None

    @staticmethod
    def _mlb_series_mark_path(event):
        series = str((event or {}).get("series_game") or "").split(" Game")[0].strip().upper()
        return SportsDashboard._event_mark_file(MLB_SERIES_MARKS.get((SportsDashboard._event_mark_year(event), series)))

    @staticmethod
    def _wnba_series_mark_path(event):
        headline = str((event or {}).get("headline") or "").upper()
        if not re.search(r"(?<![A-Z])FINALS", headline):  # not "Semifinals"
            return None
        return SportsDashboard._event_mark_file(WNBA_FINALS_MARKS.get(SportsDashboard._event_mark_year(event)))

    @staticmethod
    def _sport_stage_mark_path(sport, event):
        """The official logo of the stage ``event`` (a league's main game) belongs to, else None: a
        series' or Finals' own mark, a PGA event's, then STAGE_MARKS by the game's note."""
        sport = str(sport or "").upper()
        if not event:
            return None
        if sport == "MLB" and SportsDashboard._mlb_series_mark_path(event):
            return SportsDashboard._mlb_series_mark_path(event)
        if sport == "WNBA":
            return SportsDashboard._wnba_series_mark_path(event)
        if sport == "PGA":
            return SportsDashboard._pga_event_mark_path(event)
        text = " ".join(str(event.get(key) or "") for key in ("series_game", "headline", "note")).lower() + " "
        marks = STAGE_MARKS.get(sport, {})
        for keyword, relative in (*marks.get(SportsDashboard._event_mark_year(event), ()), *marks.get(None, ())):
            if keyword in text:
                return SportsDashboard._event_mark_file(relative)
        return None

    @staticmethod
    def _nba_event_mark_path(event):
        headline = str((event or {}).get("headline") or "").upper()
        return SportsDashboard._event_mark_file(NBA_CUP_MARK) if "NBA CUP" in headline else None

    @staticmethod
    def _pga_event_mark_path(event):
        name = str((event or {}).get("name_en") or (event or {}).get("name") or "").lower()
        for keyword, relative in PGA_EVENT_MARKS.get(SportsDashboard._event_mark_year(event), ()):
            if keyword in name:
                return SportsDashboard._event_mark_file(relative)
        return None

    @staticmethod
    def _sport_note_mark(sport, event):
        """(logo path, stage) for a game whose ESPN note names a competition or a showcase game with an
        official logo (NOTE_MARKS), the stage in Chinese ('小组赛') or ''; None otherwise, so the note
        keeps its words."""
        headline = str((event or {}).get("headline") or "").strip()
        if not headline:
            return None
        text = headline.lower()
        marks = NOTE_MARKS.get(str(sport or "").upper(), {})
        for phrase, relative in (*marks.get(SportsDashboard._event_mark_year(event), ()), *marks.get(None, ())):
            if phrase not in text:
                continue
            path = SportsDashboard._event_mark_file(relative)
            if path:
                return path, SportsDashboard._note_stage_label(text.split(phrase, 1)[1])
        return None

    @staticmethod
    def _note_stage_label(rest):
        """The stage a note names after its competition ('- Group Play'), in Chinese, else ''."""
        rest = str(rest or "").lower()
        for pattern, label in NOTE_STAGES:
            match = re.search(pattern, rest)
            if not match:
                continue
            if label is None:  # "East Group A" -> "东部A组"
                return ("东部" if match.group(1) == "east" else "西部") + match.group(2).upper() + "组"
            return label
        return ""

    def _note_mark_image(self, path, height, max_width=None, ground=None):
        """The note's logo ``height`` px tall (at most ``max_width`` wide), with the thin light contour
        a colour mark wears on a dark ground (``ground``, else the theme's panel); None when it cannot
        be loaded."""
        mark = self._load_local_logo(path, (max_width or height * 4, height), alpha_threshold=8) if path else None
        if not mark:
            return None
        red, green, blue = (COLORS["panel"] if ground is None else ground)[:3]
        if 0.299 * red + 0.587 * green + 0.114 * blue < 96:
            light = max((COLORS["text"], COLORS["panel"]), key=lambda colour: sum(colour[:3]))
            halo = SportsDashboard._event_mark_halo(mark, light, pad=1)
            halo.alpha_composite(mark, (1, 1))
            return halo
        return mark

    @staticmethod
    def _f1_circuit_mark_path(race):
        circuit = re.sub(r"[^a-z0-9_]", "", str((race or {}).get("circuit_id") or "").lower())
        return SportsDashboard._event_mark_file(f"f1/{circuit}.png") if circuit else None

    @staticmethod
    def _f1_grand_prix_mark_path(race):
        """The Grand Prix's name as its promoter letters it, for a circuit with no logo of its own."""
        circuit = re.sub(r"[^a-z0-9_]", "", str((race or {}).get("circuit_id") or "").lower())
        return SportsDashboard._event_mark_file(f"f1/gp/{circuit}.png") if circuit else None

    @staticmethod
    def _f1_country_flag_path(race):
        iso = F1_COUNTRY_FLAGS.get(str((race or {}).get("country") or "").strip().lower())
        return SportsDashboard._event_mark_file(f"f1/flags/{iso}.png") if iso else None

    # Drawing -------------------------------------------------------------------

    def _draw_event_mark(self, image, path, box, align="center", line_art=False, keep_ground=False):
        """Fit a mark into box; returns the drawn box or None. A flag keeps its ground (``keep_ground``):
        Japan's white field is the flag, not a background to clear.

        Line art (circuit outlines) is re-inked in the theme's ink and panel
        colours. On dark themes a colour logo gets a thin light contour that
        follows its own outline, so its dark strokes stay visible without a
        box behind it.
        """
        if not path:
            return None
        x1, y1, x2, y2 = [int(value) for value in box]
        mark = self._load_local_logo(path, (max(1, x2 - x1), max(1, y2 - y1)), alpha_threshold=8, keep_ground=keep_ground)
        if not mark:
            return None
        if line_art:
            mark = SportsDashboard._event_mark_reinked(mark)
        if align == "left":
            left = x1
        elif align == "right":
            left = x2 - mark.width
        else:
            left = x1 + (x2 - x1 - mark.width) // 2
        top = y1 + (y2 - y1 - mark.height) // 2
        if not line_art and SportsDashboard._event_mark_dark_theme():
            halo = SportsDashboard._event_mark_halo(mark, COLORS["text"])
            image.paste(halo, (left - EVENT_MARK_HALO_PX, top - EVENT_MARK_HALO_PX), halo)
        image.paste(mark, (left, top), mark)
        return left, top, left + mark.width, top + mark.height

    @staticmethod
    def _event_mark_halo(mark, color, pad=EVENT_MARK_HALO_PX):
        """The mark's silhouette grown by ``pad`` pixels, filled with color."""
        alpha = Image.new("L", (mark.width + 2 * pad, mark.height + 2 * pad), 0)
        alpha.paste(mark.getchannel("A"), (pad, pad))
        grown = alpha.filter(ImageFilter.MaxFilter(2 * pad + 1)).point(lambda value: 255 if value >= 96 else 0)
        halo = Image.new("RGBA", grown.size, tuple(color[:3]) + (255,))
        halo.putalpha(grown)
        return halo

    @staticmethod
    def _event_mark_reinked(mark):
        ink = Image.new("RGBA", mark.size, tuple(COLORS["text"][:3]) + (255,))
        paper = Image.new("RGBA", mark.size, tuple(COLORS["panel"][:3]) + (255,))
        dark = mark.convert("L").point(lambda value: 255 if value < 128 else 0)
        result = Image.composite(ink, paper, dark)
        result.putalpha(mark.getchannel("A").point(lambda value: 255 if value >= 128 else 0))
        return result

    @staticmethod
    def _event_mark_dark_theme():
        red, green, blue = COLORS["panel"][:3]
        return 0.299 * red + 0.587 * green + 0.114 * blue < 96
