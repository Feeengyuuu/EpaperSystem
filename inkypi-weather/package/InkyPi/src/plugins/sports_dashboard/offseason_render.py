from .common import *
from .common import _ACTIVE_COLORS, _safe_exception_text, _normalize_country_alias

SportsDashboard = None


class OffseasonRenderMixin:
    def _draw_offseason_hub_compact_panel(self, image, draw, bounds, selected, source_state, now):
        x1, y1, x2, y2 = [int(value) for value in bounds]
        primary = (selected or {}).get("primary") or {}
        sport = str(primary.get("sport") or "MLB").upper()
        if sport == "WNBA":
            self._draw_wnba_standalone_panel(image, draw, (x1, y1, x2, y2), primary, source_state, now)
        elif sport == "NHL":
            self._draw_nhl_standalone_panel(image, draw, (x1, y1, x2, y2), primary, source_state, now)
        elif sport == "PGA":
            self._draw_pga_standalone_panel(image, draw, (x1, y1, x2, y2), primary, source_state, now)
        elif sport == "NFL":
            self._draw_nfl_standalone_panel(image, draw, (x1, y1, x2, y2), primary, source_state, now)
        elif sport == "NCAA":
            self._draw_ncaa_standalone_panel(image, draw, (x1, y1, x2, y2), primary, source_state, now)
        else:
            self._draw_mlb_standalone_panel(image, draw, (x1, y1, x2, y2), primary, source_state, now)

    def _draw_nfl_title_wordmark(self, image, x, y, max_width, max_height):
        wordmark = self._load_local_logo(
            LOCAL_NFL_TITLE_WORDMARK_PATH,
            (int(max_width), int(max_height)),
            alpha_threshold=8,
        )
        if not wordmark:
            return False
        wordmark = self._kit_title_wordmark(wordmark)
        image.paste(
            wordmark,
            (int(x), int(y + (int(max_height) - wordmark.height) / 2)),
            wordmark,
        )
        return True

    @staticmethod
    def _hub_sport_accent(sport):
        sport = str(sport or "").upper()
        if sport == "WNBA":
            return COLORS["wnba_accent"]
        if sport == "NHL":
            return COLORS["nhl_accent"]
        if sport == "PGA":
            return COLORS["pga_accent"]
        if sport == "NFL":
            return COLORS["nfl_accent"]
        if sport == "NCAA":
            return COLORS["ncaa_accent"]
        if sport in ("UFC", "TENNIS", "MOTOGP"):
            return COLORS[{"UFC": "red", "TENNIS": "blue", "MOTOGP": "orange"}[sport]]
        return COLORS["mlb_accent"]

    def _draw_hub_card_shell(self, draw, x1, y1, x2, y2, accent):
        draw.rounded_rectangle((x1 + 3, y1 + 3, x2 + 3, y2 + 3), radius=5, fill=self._blend(accent, COLORS["border"], 0.28))
        draw.rounded_rectangle((x1, y1, x2, y2), radius=5, fill=COLORS["panel"], outline=COLORS["border"], width=2)
        draw.rectangle((x1 + 1, y1 + 1, x1 + 8, y2 - 1), fill=accent)

    @staticmethod
    def _football_final_winner_label(event, sport):
        winner_side = SportsDashboard._football_winner_side(event)
        if not winner_side:
            return ""
        winner = SportsDashboard._football_display_team(event, winner_side, sport, full=True)
        score_a = SportsDashboard._coerce_int((event or {}).get("wins_a"))
        score_b = SportsDashboard._coerce_int((event or {}).get("wins_b"))
        if score_a is not None and score_b is not None and score_a != score_b:
            return f"{winner} \u80dc{abs(score_a - score_b)}\u5206"
        return f"{winner} \u80dc"

    @staticmethod
    def _football_winner_side(event):
        if SportsDashboard._hub_event_state(event) != "final":
            return ""
        event = event or {}
        if event.get("winner_a") is True and event.get("winner_b") is not True:
            return "a"
        if event.get("winner_b") is True and event.get("winner_a") is not True:
            return "b"
        score_a = SportsDashboard._coerce_int(event.get("wins_a"))
        score_b = SportsDashboard._coerce_int(event.get("wins_b"))
        if score_a is None or score_b is None or score_a == score_b:
            return ""
        return "a" if score_a > score_b else "b"

    @staticmethod
    def _ncaa_school_label(event, side, include_rank=False, full=False):
        prefix = "team_a" if side == "a" else "team_b"
        raw_event = event or {}
        code = str(raw_event.get(f"{prefix}_code") or raw_event.get(prefix) or "TBD").strip()
        fallback = str(raw_event.get(f"{prefix}_zh") or raw_event.get(prefix) or raw_event.get(f"{prefix}_name") or code or "TBD").strip()
        aliases = [
            raw_event.get(f"{prefix}_name"),
            raw_event.get(prefix),
            code,
        ]
        school = SportsDashboard._ncaa_display_school_name(
            code, fallback=fallback, aliases=aliases, full=full,
            team_id=raw_event.get(f"{prefix}_id"),
        )
        if include_rank:
            rank = (event or {}).get(f"{prefix}_rank")
            if rank:
                return f"#{rank} {school}"
        return school

    @staticmethod
    def _ncaa_matchup_label(event):
        away = SportsDashboard._ncaa_school_label(event, "a", include_rank=True)
        home = SportsDashboard._ncaa_school_label(event, "b", include_rank=True)
        if away and home:
            connector = "VS" if (event or {}).get("neutral_site") else "@"
            return f"{away} {connector} {home}"
        return ""

    @staticmethod
    def _ncaa_header_badge_label(event):
        event = event or {}
        ranks = [
            rank
            for rank in (
                SportsDashboard._lpl_int_value(event.get("team_a_rank")),
                SportsDashboard._lpl_int_value(event.get("team_b_rank")),
            )
            if rank and rank < 100
        ]
        if len(ranks) >= 2 and max(ranks) <= 25:
            return "TOP 25"
        if ranks:
            return "RANKED"
        if event.get("neutral_site"):
            return "NEUTRAL"
        return ""

    @staticmethod
    def _football_possession_side_fill_key(event, side):
        event = event or {}
        if SportsDashboard._hub_event_state(event) != "live":
            return "text"
        prefix = "team_a" if side == "a" else "team_b"
        possession = str(event.get("possession") or "").strip().upper()
        if not possession:
            return "text"
        values = [
            event.get(f"{prefix}_code"),
            event.get(prefix),
            event.get(f"{prefix}_name"),
        ]
        for value in values:
            if possession == str(value or "").strip().upper():
                return "amber"
        return "text"

    @staticmethod
    def _football_display_team(event, side, sport, full=False):
        prefix = "team_a" if side == "a" else "team_b"
        raw_event = event or {}
        code = str(raw_event.get(f"{prefix}_code") or raw_event.get(prefix) or "TBD").strip()
        fallback = str(raw_event.get(prefix) or code or "TBD").strip() or "TBD"
        aliases = [
            raw_event.get(f"{prefix}_name"),
            raw_event.get(prefix),
            code,
        ]
        if sport == "NCAA":
            return SportsDashboard._ncaa_school_label(raw_event, side, include_rank=True, full=full)
        if sport == "NFL":
            team = str(raw_event.get(f"{prefix}_zh") or "").strip()
            if full:
                team = SportsDashboard._football_display_team_name(code, fallback=fallback, sport=sport, aliases=aliases, full=True)
            elif not team:
                team = SportsDashboard._football_display_team_name(code, fallback=fallback, sport=sport, aliases=aliases)
            return team
        return fallback

    @staticmethod
    def _mlb_winner_side(event):
        if SportsDashboard._hub_event_state(event) != "final":
            return ""
        event = event or {}
        score_a = SportsDashboard._coerce_int(event.get("wins_a"))
        score_b = SportsDashboard._coerce_int(event.get("wins_b"))
        if score_a is None or score_b is None or score_a == score_b:
            return ""
        return "a" if score_a > score_b else "b"
