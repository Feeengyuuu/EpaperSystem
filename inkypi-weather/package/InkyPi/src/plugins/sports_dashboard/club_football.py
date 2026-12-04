import re
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone

from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded

from .common import *
from .common import _normalize_country_alias, _safe_exception_text
from .football_espn import fetch_scoreboard
from . import club_table, event_ranking
from .club_football_localization import (
    CLUB_FOOTBALL_TEAM_LOCALIZATIONS,
    contains_chinese,
)


SportsDashboard = None

CLUB_FOOTBALL_LIVE_STATE_VERSION = "sports-dashboard-club-football-live-v1"
CLUB_FOOTBALL_WORLD_CUP_LEAD = timedelta(days=14)
CLUB_FOOTBALL_WORLD_CUP_TAIL = timedelta(hours=24)
CLUB_FOOTBALL_DEFAULT_FINAL_DURATION = timedelta(hours=3)
CLUB_FOOTBALL_PROVIDER_CACHE_VERSION = "sports-dashboard-club-football-provider-v1"
CLUB_FOOTBALL_ESPN_PROVIDER_CACHE_VERSION = (
    "sports-dashboard-club-football-espn-provider-v2"
)
CLUB_FOOTBALL_ESPN_LIVE_CACHE_VERSION = (
    "sports-dashboard-club-football-espn-live-v1"
)
CLUB_FOOTBALL_STANDINGS_CACHE_VERSION = "sports-dashboard-club-football-standings-v1"
CLUB_FOOTBALL_ESPN_STATE_VERSION = "sports-dashboard-club-football-espn-state-v1"
CLUB_ESPN_SCOREBOARD_BASE_URL = f"{ESPN_SITE_API_BASE_URL}/sports/soccer"
CLUB_FOOTBALL_NORMAL_CACHE_SECONDS = 6 * 60 * 60
CLUB_FOOTBALL_MATCHDAY_CACHE_SECONDS = 15 * 60
CLUB_FOOTBALL_LIVE_CACHE_SECONDS = 60
CLUB_FOOTBALL_DATA_LIVE_CACHE_SECONDS = 5 * 60
CLUB_FOOTBALL_LIVE_CONFIRMATION_MAX_AGE = timedelta(minutes=5)
CLUB_FOOTBALL_ESPN_LOOKBACK = timedelta(days=30)
CLUB_FOOTBALL_ESPN_LOOKAHEAD = timedelta(days=120)
CLUB_FOOTBALL_ESPN_LIVE_LOOKBACK = timedelta(days=1)
CLUB_FOOTBALL_ESPN_LIVE_LOOKAHEAD = timedelta(days=1)
CLUB_FOOTBALL_PREGAME_WINDOW = timedelta(minutes=15)
CLUB_FOOTBALL_DEFAULT_MATCH_WINDOW = timedelta(hours=2)
CLUB_FOOTBALL_ROTATION_STATE_VERSION = "sports-dashboard-club-football-rotation-v1"
CLUB_FOOTBALL_API_ODDS_CACHE_VERSION = "sports-dashboard-club-api-football-odds-v1"
CLUB_FOOTBALL_LEAGUE_REGISTRY_VERSION = 2
CLUB_FOOTBALL_LEGACY_DEFAULT_LEAGUES = ("PL", "PD", "BL1", "SA", "FL1")
DEFAULT_CLUB_FOOTBALL_ESPN_DAILY_LIMIT = 720
DEFAULT_CLUB_FOOTBALL_API_ODDS_CACHE_HOURS = 3
DEFAULT_CLUB_FOOTBALL_API_ODDS_DAILY_LIMIT = 40
CLUB_FOOTBALL_API_ODDS_LOOKBACK = timedelta(days=7)
CLUB_FOOTBALL_API_ODDS_LOOKAHEAD = timedelta(days=14)
CLUB_FOOTBALL_PENDING_TEAM_KEYS = {
    "",
    "tba",
    "tbc",
    "tbd",
    "tobeannounced",
    "tobedecided",
    "tobedetermined",
    "unknown",
}
CLUB_FOOTBALL_STATUS_RANK = {
    "SCHEDULED": 1,
    "LIVE": 2,
    "FINAL": 3,
}
CLUB_FOOTBALL_LEAGUES = {
    "PL": {"name": "英超", "short_name": "英超", "espn_slug": "eng.1", "api_football_id": 39},
    "PD": {"name": "西甲", "short_name": "西甲", "espn_slug": "esp.1", "api_football_id": 140},
    "BL1": {"name": "德甲", "short_name": "德甲", "espn_slug": "ger.1", "api_football_id": 78},
    "SA": {"name": "意甲", "short_name": "意甲", "espn_slug": "ita.1", "api_football_id": 135},
    "FL1": {"name": "法甲", "short_name": "法甲", "espn_slug": "fra.1", "api_football_id": 61},
    "MLS": {
        "name": "美职联",
        "short_name": "美职联",
        "espn_slug": "usa.1",
        # football-data.org exposes MLS only on its Tier Two paid plan. Keep
        # the default path ESPN-only so a normal/free token does not fail on
        # every refresh.
        "football_data_code": None,
        "espn_lookback_days": 7,
        "espn_lookahead_days": 14,
    },
}
CLUB_FOOTBALL_LOCAL_TEAM_LOGO_KEYS = {
    ("FL1", "name:lemans"): "fl1-2697",
}


class ClubApiFootballPlanRefused(RuntimeError):
    """API-Football's plan does not reach the season asked for (a free plan reaches only past seasons)."""


class _ClubFootballRotationSeed(int):
    def __new__(cls, value, previous_league=None):
        instance = int.__new__(cls, int(value))
        instance.previous_league = previous_league
        return instance


class ClubFootballMixin:
    @staticmethod
    def _club_football_enabled_leagues(settings):
        settings = settings or {}
        default_value = ",".join(CLUB_FOOTBALL_LEAGUES)
        raw = str(settings.get("clubFootballEnabledLeagues") or default_value)
        requested = {item.strip().upper() for item in raw.split(",") if item.strip()}
        try:
            registry_version = int(
                settings.get("clubFootballLeagueRegistryVersion") or 1
            )
        except (TypeError, ValueError):
            registry_version = 1
        if (
            registry_version < CLUB_FOOTBALL_LEAGUE_REGISTRY_VERSION
            and requested == set(CLUB_FOOTBALL_LEGACY_DEFAULT_LEAGUES)
        ):
            requested.add("MLS")
        enabled = tuple(code for code in CLUB_FOOTBALL_LEAGUES if code in requested)
        return enabled or tuple(CLUB_FOOTBALL_LEAGUES)

    @staticmethod
    def _football_panel_mode(settings):
        mode = str((settings or {}).get("footballPanelMode") or "club").strip().lower()
        return mode if mode in {"auto", "worldcup", "csl", "club"} else "club"

    @staticmethod
    def _select_football_panel_kind(
        mode,
        now,
        worldcup_summary,
        csl_summary=None,
        club_summary=None,
    ):
        if mode in {"worldcup", "csl", "club"}:
            return mode
        if not isinstance(now, datetime):
            return "club"

        if isinstance(worldcup_summary, Mapping):
            first = worldcup_summary.get("first_start")
            final = worldcup_summary.get("final_start")
            if isinstance(first, datetime) and isinstance(final, datetime):
                if first.tzinfo is None:
                    first = first.replace(tzinfo=timezone.utc)
                if final.tzinfo is None:
                    final = final.replace(tzinfo=timezone.utc)

                final_end = worldcup_summary.get("final_end")
                if not isinstance(final_end, datetime):
                    final_end = final + CLUB_FOOTBALL_DEFAULT_FINAL_DURATION
                if final_end.tzinfo is None:
                    final_end = final_end.replace(tzinfo=timezone.utc)

                if (
                    first - CLUB_FOOTBALL_WORLD_CUP_LEAD
                    <= now
                    <= final_end + CLUB_FOOTBALL_WORLD_CUP_TAIL
                ):
                    return "worldcup"

        csl_rank = ClubFootballMixin._football_panel_summary_rank(csl_summary, now)
        club_rank = ClubFootballMixin._football_panel_summary_rank(club_summary, now)
        if csl_rank is not None and club_rank is not None:
            return "csl" if csl_rank <= club_rank else "club"
        if csl_rank is not None:
            return "csl"

        return "club"

    @staticmethod
    def _football_panel_summary_rank(summary, now):
        if not isinstance(summary, Mapping) or not bool(
            summary.get(
                "has_relevant_events",
                summary.get("active"),
            )
        ):
            return None
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current_utc = current.astimezone(timezone.utc)

        priority_label = str(summary.get("selection_priority") or "").upper()
        if not priority_label:
            if bool(summary.get("has_live")):
                priority_label = "LIVE"
            elif isinstance(summary.get("next_start"), datetime):
                priority_label = "UPCOMING"
            elif isinstance(summary.get("latest_result_start"), datetime):
                priority_label = "FINAL"
            else:
                priority_label = "OTHER"
        priority = {"LIVE": 0, "UPCOMING": 1, "FINAL": 2}.get(
            priority_label,
            3,
        )

        if priority_label == "UPCOMING":
            start = summary.get("next_start") or summary.get("main_start")
        elif priority_label == "FINAL":
            start = summary.get("latest_result_start") or summary.get("main_start")
        else:
            start = summary.get("main_start")
        if isinstance(start, datetime):
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            distance = abs(
                (start.astimezone(timezone.utc) - current_utc).total_seconds()
            )
        else:
            distance = float("inf")

        fetched_at = ClubFootballMixin._club_parse_utc(summary.get("fetched_at"))
        freshness = -fetched_at.timestamp() if fetched_at is not None else float("inf")
        return priority, distance, freshness


    @staticmethod
    def _club_parse_utc(value):
        if isinstance(value, datetime):
            parsed = value
        else:
            try:
                parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
            except ValueError:
                return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _club_score_value(value):
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _club_first_logo(item):
        singular = str((item or {}).get("logo") or "").strip()
        if singular:
            return singular
        logos = (item or {}).get("logos") or []
        for logo in logos:
            href = str((logo or {}).get("href") or "").strip()
            if href:
                return href
        return ""

    @staticmethod
    def _club_team_match_key(name):
        key = _normalize_country_alias(name)
        for suffix in ("footballclub", "calcio", "fc", "cf"):
            if key.endswith(suffix) and len(key) > len(suffix) + 2:
                key = key[:-len(suffix)]
                break
        return key

    @staticmethod
    def _club_team_identity_keys(league_code, name):
        league_key = str(league_code or "").upper()
        name_key = SportsDashboard._club_team_match_key(name)
        if not name_key:
            return set()

        keys = {name_key}
        for entry_id, english_name, _chinese_name in (
            CLUB_FOOTBALL_TEAM_LOCALIZATIONS.get(league_key, ())
        ):
            if SportsDashboard._club_team_match_key(english_name) == name_key:
                keys.add(f"local:{league_key}:{entry_id}")
        return keys

    @staticmethod
    def _club_team_zh_name(league_code, name, team_id="", aliases=()):
        display_name = str(name or "").strip()
        if contains_chinese(display_name):
            return display_name

        entries = CLUB_FOOTBALL_TEAM_LOCALIZATIONS.get(
            str(league_code or "").upper(), ()
        )
        requested_id = str(team_id or "").strip()
        if requested_id:
            for entry_id, _english_name, chinese_name in entries:
                if entry_id == requested_id:
                    return chinese_name

        requested_key = SportsDashboard._club_team_match_key(display_name)
        # Provider short names (football-data.org "shortName") are tried as
        # exact aliases only after the full name misses.
        for candidate in (display_name, *(aliases or ())):
            candidate_key = SportsDashboard._club_team_match_key(candidate)
            if not candidate_key:
                continue
            for _entry_id, english_name, chinese_name in entries:
                if SportsDashboard._club_team_match_key(english_name) == candidate_key:
                    return chinese_name
        if requested_key in CLUB_FOOTBALL_PENDING_TEAM_KEYS:
            return "待定球队"
        return display_name

    @staticmethod
    def _club_zh_team_name_resolved(value):
        text = str(value or "").strip()
        return contains_chinese(text) and text != "待定球队"

    @staticmethod
    def _club_event_key(league_code, start_utc, home_name, away_name):
        if not isinstance(start_utc, datetime):
            return ""
        start_key = start_utc.astimezone(timezone.utc).strftime("%Y%m%dT%H%M")
        home = SportsDashboard._club_team_match_key(home_name)
        away = SportsDashboard._club_team_match_key(away_name)
        return f"{league_code}:{start_key}:{home}:{away}"

    @staticmethod
    def _club_base_event(
        league_code,
        start_utc,
        status,
        home_name,
        away_name,
        *,
        provider,
        provider_status_confirmed=False,
    ):
        league = CLUB_FOOTBALL_LEAGUES[league_code]
        return {
            "league_code": league_code,
            "league_name": league["name"],
            "espn_slug": league["espn_slug"],
            "event_key": SportsDashboard._club_event_key(
                league_code, start_utc, home_name, away_name
            ),
            "start_utc": start_utc,
            "status": status,
            "home_name": home_name,
            "away_name": away_name,
            "home_name_zh": SportsDashboard._club_team_zh_name(league_code, home_name),
            "away_name_zh": SportsDashboard._club_team_zh_name(league_code, away_name),
            "home_normalized": SportsDashboard._club_team_match_key(home_name),
            "away_normalized": SportsDashboard._club_team_match_key(away_name),
            "home_aliases": [home_name],
            "away_aliases": [away_name],
            "home_score": None,
            "away_score": None,
            "display_clock": "",
            "venue": "",
            "broadcast": "",
            "matchday": None,
            "league_logo_url": "",
            "home_logo_url": "",
            "away_logo_url": "",
            "provider": provider,
            "source_state": provider,
            "fetched_at": None,
            "provider_status_confirmed": bool(provider_status_confirmed),
            "provider_status_delayed": False,
            "inferred_live_window": False,
        }

    @staticmethod
    def _club_american_odds_to_decimal(value):
        if value is None:
            return None
        text = str(value).strip().upper().replace(",", "")
        if text in {"EVEN", "EVENS"}:
            return 2.0
        try:
            american = float(text)
        except (TypeError, ValueError):
            return None
        if american == 0:
            return None
        decimal = 1.0 + (american / 100.0 if american > 0 else 100.0 / abs(american))
        return round(decimal, 2)

    @staticmethod
    def _club_odds_provider_short(provider):
        name = str(provider or "").strip()
        compact = "".join(character for character in name if character.isalnum())
        normalized = compact.casefold()
        if normalized == "draftkings":
            return "DK"
        if normalized == "bet365":
            return "365"
        return compact.upper()[:6] or "BOOK"

    @staticmethod
    def _club_espn_moneyline_price(market, side):
        moneyline = market.get("moneyline") if isinstance(market, Mapping) else None
        moneyline = moneyline if isinstance(moneyline, Mapping) else {}
        side_block = moneyline.get(side)
        if isinstance(side_block, Mapping):
            for phase in ("close", "open"):
                phase_block = side_block.get(phase)
                if isinstance(phase_block, Mapping) and phase_block.get("odds") is not None:
                    return phase_block.get("odds")
            if side_block.get("odds") is not None:
                return side_block.get("odds")

        legacy_key = {
            "home": "homeTeamOdds",
            "draw": "drawOdds",
            "away": "awayTeamOdds",
        }[side]
        legacy = market.get(legacy_key) if isinstance(market, Mapping) else None
        if isinstance(legacy, Mapping):
            return legacy.get("moneyLine")
        return None

    @staticmethod
    def _club_espn_moneyline_odds(competition):
        markets = competition.get("odds") if isinstance(competition, Mapping) else None
        for market in markets or []:
            if not isinstance(market, Mapping):
                continue
            decimals = {
                side: SportsDashboard._club_american_odds_to_decimal(
                    SportsDashboard._club_espn_moneyline_price(market, side)
                )
                for side in ("home", "draw", "away")
            }
            if any(value is None for value in decimals.values()):
                continue
            provider_block = market.get("provider") or {}
            provider = str(
                (provider_block or {}).get("name")
                if isinstance(provider_block, Mapping)
                else provider_block
            ).strip()
            return {
                "odds_home_decimal": decimals["home"],
                "odds_draw_decimal": decimals["draw"],
                "odds_away_decimal": decimals["away"],
                "odds_provider": provider or "ESPN",
                "odds_provider_short": SportsDashboard._club_odds_provider_short(
                    provider or "ESPN"
                ),
                "odds_source": "ESPN",
            }
        return {}

    @staticmethod
    def _club_espn_broadcast_label(competition):
        labels = []
        for broadcast in (competition or {}).get("broadcasts") or []:
            for name in (broadcast or {}).get("names") or []:
                label = str(name or "").strip()
                if label and label not in labels:
                    labels.append(label)
        if not labels:
            for broadcast in (competition or {}).get("geoBroadcasts") or []:
                media = (broadcast or {}).get("media") or {}
                label = str(media.get("shortName") or media.get("name") or "").strip()
                if label and label not in labels:
                    labels.append(label)
        return " / ".join(labels[:2])

    @staticmethod
    def _club_event_has_complete_odds(event):
        if not isinstance(event, Mapping):
            return False
        for key in (
            "odds_home_decimal",
            "odds_draw_decimal",
            "odds_away_decimal",
        ):
            try:
                value = float(event.get(key))
            except (TypeError, ValueError):
                return False
            if value <= 1.0 or value != value or value == float("inf"):
                return False
        return True

    @staticmethod
    def _club_event_team_keys(event, side):
        values = list((event or {}).get(f"{side}_aliases") or [])
        values.append((event or {}).get(f"{side}_name"))
        league_code = (event or {}).get("league_code")
        keys = set()
        for value in values:
            if str(value or "").strip():
                keys.update(
                    SportsDashboard._club_team_identity_keys(league_code, value)
                )
        return keys

    @staticmethod
    def _club_api_football_fixture_id(event, payload, tolerance=timedelta(minutes=20)):
        if not isinstance(event, Mapping) or not isinstance(payload, Mapping):
            return ""
        event_start = SportsDashboard._club_parse_utc(event.get("start_utc"))
        if event_start is None:
            return ""
        league_code = str(event.get("league_code") or "").upper()
        expected_league_id = CLUB_FOOTBALL_LEAGUES.get(league_code, {}).get(
            "api_football_id"
        )
        home_keys = SportsDashboard._club_event_team_keys(event, "home")
        away_keys = SportsDashboard._club_event_team_keys(event, "away")
        for item in payload.get("response") or []:
            if not isinstance(item, Mapping):
                continue
            league = item.get("league") or {}
            if expected_league_id and str(league.get("id") or "") != str(
                expected_league_id
            ):
                continue
            fixture = item.get("fixture") or {}
            fixture_start = SportsDashboard._club_parse_utc(fixture.get("date"))
            if fixture_start is None or abs(fixture_start - event_start) > tolerance:
                continue
            teams = item.get("teams") or {}
            api_home_keys = SportsDashboard._club_team_identity_keys(
                league_code, (teams.get("home") or {}).get("name")
            )
            api_away_keys = SportsDashboard._club_team_identity_keys(
                league_code, (teams.get("away") or {}).get("name")
            )
            if home_keys & api_home_keys and away_keys & api_away_keys:
                return str(fixture.get("id") or "")
        return ""

    @staticmethod
    def _club_parse_api_football_odds(payload):
        if not isinstance(payload, Mapping):
            return {}
        candidates = []
        for item in payload.get("response") or []:
            if not isinstance(item, Mapping):
                continue
            for bookmaker in item.get("bookmakers") or []:
                if not isinstance(bookmaker, Mapping):
                    continue
                provider = str(bookmaker.get("name") or "").strip() or "API-Football"
                for bet in bookmaker.get("bets") or []:
                    if not isinstance(bet, Mapping):
                        continue
                    bet_name = str(bet.get("name") or "").strip().casefold()
                    if str(bet.get("id") or "") != "1" and bet_name != "match winner":
                        continue
                    values = {}
                    for raw_value in bet.get("values") or []:
                        if not isinstance(raw_value, Mapping):
                            continue
                        outcome = str(raw_value.get("value") or "").strip().casefold()
                        if outcome not in {"home", "draw", "away"}:
                            continue
                        try:
                            decimal = round(float(raw_value.get("odd")), 2)
                        except (TypeError, ValueError):
                            continue
                        if decimal > 1.0:
                            values[outcome] = decimal
                    if all(side in values for side in ("home", "draw", "away")):
                        normalized = "".join(
                            character for character in provider if character.isalnum()
                        ).casefold()
                        priority = 0 if normalized == "bet365" else 1
                        candidates.append((priority, provider, values))
        if not candidates:
            return {}
        _priority, provider, values = sorted(candidates, key=lambda item: item[:2])[0]
        return {
            "odds_home_decimal": values["home"],
            "odds_draw_decimal": values["draw"],
            "odds_away_decimal": values["away"],
            "odds_provider": provider,
            "odds_provider_short": SportsDashboard._club_odds_provider_short(provider),
            "odds_source": "API-Football",
        }

    @staticmethod
    def _club_apply_odds_fallback(event, fallback):
        merged = dict(event or {})
        if SportsDashboard._club_event_has_complete_odds(merged):
            return merged
        if SportsDashboard._club_event_has_complete_odds(fallback):
            merged.update(
                {
                    key: fallback.get(key)
                    for key in (
                        "odds_home_decimal",
                        "odds_draw_decimal",
                        "odds_away_decimal",
                        "odds_provider",
                        "odds_provider_short",
                        "odds_source",
                    )
                }
            )
        return merged

    @staticmethod
    def _parse_club_espn_events(
        league_code,
        payload,
        timezone_info,
        fetched_at=None,
    ):
        if league_code not in CLUB_FOOTBALL_LEAGUES or not isinstance(payload, Mapping):
            return []

        league_logo_url = ""
        for league in payload.get("leagues") or []:
            if str((league or {}).get("slug") or "") == CLUB_FOOTBALL_LEAGUES[league_code]["espn_slug"]:
                league_logo_url = SportsDashboard._club_first_logo(league)
                break
        if not league_logo_url and payload.get("leagues"):
            league_logo_url = SportsDashboard._club_first_logo(payload["leagues"][0])

        parsed_events = []
        for raw_event in payload.get("events") or []:
            competitions = (raw_event or {}).get("competitions") or []
            competition = competitions[0] if competitions else {}
            competitors = competition.get("competitors") or []
            home = next(
                (item for item in competitors if str((item or {}).get("homeAway") or "").lower() == "home"),
                None,
            )
            away = next(
                (item for item in competitors if str((item or {}).get("homeAway") or "").lower() == "away"),
                None,
            )
            if not home or not away:
                continue

            start_utc = SportsDashboard._club_parse_utc(raw_event.get("date"))
            if start_utc is None:
                continue
            home_team = home.get("team") or {}
            away_team = away.get("team") or {}
            home_name = str(
                home_team.get("displayName")
                or home_team.get("shortDisplayName")
                or home_team.get("name")
                or "TBD"
            ).strip()
            away_name = str(
                away_team.get("displayName")
                or away_team.get("shortDisplayName")
                or away_team.get("name")
                or "TBD"
            ).strip()

            status_block = competition.get("status") or raw_event.get("status") or {}
            type_block = status_block.get("type") or {}
            provider_state = str(type_block.get("state") or "").strip().lower()
            provider_name = str(type_block.get("name") or "").strip().upper()
            completed = bool(type_block.get("completed")) or provider_state == "post"
            provider_status_delayed = provider_name == "STATUS_DELAYED"
            confirmed_live = not provider_status_delayed and (
                provider_state in {"in", "live"}
                or provider_name in {"STATUS_IN_PROGRESS", "STATUS_HALFTIME"}
            )
            status = "FINAL" if completed else ("LIVE" if confirmed_live else "SCHEDULED")
            event = SportsDashboard._club_base_event(
                league_code,
                start_utc,
                status,
                home_name,
                away_name,
                provider="ESPN",
                provider_status_confirmed=confirmed_live,
            )
            event.update(
                {
                    "provider_event_id": str(raw_event.get("id") or ""),
                    "home_team_id": str(home_team.get("id") or ""),
                    "away_team_id": str(away_team.get("id") or ""),
                    # ESPN's own ids under their own name: a fixture merged from the schedule
                    # provider keeps that provider's ids above, and the league table is ESPN's.
                    "home_espn_team_id": str(home_team.get("id") or ""),
                    "away_espn_team_id": str(away_team.get("id") or ""),
                    "home_name_zh": SportsDashboard._club_team_zh_name(
                        league_code, home_name, team_id=home_team.get("id")
                    ),
                    "away_name_zh": SportsDashboard._club_team_zh_name(
                        league_code, away_name, team_id=away_team.get("id")
                    ),
                    "home_aliases": [
                        value
                        for value in (
                            home_name,
                            home_team.get("shortDisplayName"),
                            home_team.get("abbreviation"),
                        )
                        if value
                    ],
                    "away_aliases": [
                        value
                        for value in (
                            away_name,
                            away_team.get("shortDisplayName"),
                            away_team.get("abbreviation"),
                        )
                        if value
                    ],
                    "home_score": SportsDashboard._club_score_value(home.get("score")),
                    "away_score": SportsDashboard._club_score_value(away.get("score")),
                    "display_clock": str(
                        status_block.get("displayClock")
                        or type_block.get("shortDetail")
                        or type_block.get("detail")
                        or ""
                    ).strip(),
                    "venue": str((competition.get("venue") or {}).get("fullName") or "").strip(),
                    "broadcast": SportsDashboard._club_espn_broadcast_label(
                        competition
                    ),
                    "league_logo_url": league_logo_url,
                    "home_logo_url": SportsDashboard._club_first_logo(home_team),
                    "away_logo_url": SportsDashboard._club_first_logo(away_team),
                    "source_state": "ESPN",
                    "fetched_at": payload.get("fetched_at") or fetched_at,
                    "provider_status_delayed": provider_status_delayed,
                    **SportsDashboard._club_espn_moneyline_odds(competition),
                    "match_details": SportsDashboard._club_espn_match_details(competition, home, away, status),
                }
            )
            parsed_events.append(event)
        return parsed_events

    @staticmethod
    def _club_espn_match_details(competition, home, away, status):
        """What ESPN's scoreboard says beyond the score, by side ("home" / "away"): each team's
        last five results oldest first ("form", before kick-off), and once the ball is rolling its
        possession, its goals ({"name", "minute", "kind": "" | "pen" | "og"}, credited to the side
        that benefits) and its cards ({"name", "minute", "red"})."""
        sides = {str((item.get("team") or {}).get("id") or ""): side
                 for side, item in (("home", home), ("away", away))}
        details = {}
        if status == "SCHEDULED":
            form = {}
            for side, item in (("home", home), ("away", away)):
                # ESPN lists the most recent result first.
                results = "".join(char for char in str(item.get("form") or "").upper() if char in "WDL")[:5][::-1]
                if results:
                    form[side] = results
            if form:
                details["form"] = form
            return details
        possession = {}
        for side, item in (("home", home), ("away", away)):
            for stat in item.get("statistics") or []:
                if isinstance(stat, Mapping) and stat.get("name") == "possessionPct":
                    try:
                        value = float(stat.get("displayValue"))
                    except (TypeError, ValueError):
                        continue
                    if 0 <= value <= 100:
                        possession[side] = value
        if set(possession) == {"home", "away"} and sum(possession.values()) > 0:
            details["possession"] = possession
        goals, cards = [], []
        for item in (competition or {}).get("details") or []:
            if not isinstance(item, Mapping) or item.get("shootout"):
                continue
            side = sides.get(str((item.get("team") or {}).get("id") or ""))
            athletes = [athlete for athlete in item.get("athletesInvolved") or [] if isinstance(athlete, Mapping)]
            name = SportsDashboard._club_detail_player_name(athletes[0]) if athletes else ""
            minute = str((item.get("clock") or {}).get("displayValue") or "").strip()
            if not side or not minute:
                continue
            if item.get("scoringPlay"):
                kind = "og" if item.get("ownGoal") else ("pen" if item.get("penaltyKick") else "")
                goals.append({"side": side, "name": name, "minute": minute, "kind": kind})
            elif item.get("redCard") or item.get("yellowCard"):
                cards.append({"side": side, "name": name, "minute": minute, "red": bool(item.get("redCard"))})
        if goals:
            details["goals"] = goals[:12]
        if cards:
            details["cards"] = cards[:20]
        return details

    @staticmethod
    def _club_detail_player_name(athlete):
        """A scorer or booked player by surname: "D. Burn" -> "Burn", "V. van Dijk" -> "van Dijk"."""
        short = " ".join(str(athlete.get("shortName") or "").split())
        name = re.sub(r"^(?:[A-Z][a-z]?\.\s*)+", "", short).strip()
        if name:
            return name[:24]
        full = " ".join(str(athlete.get("displayName") or "").split())
        return full.split(" ")[-1][:24] if full else ""

    @staticmethod
    def _club_swap_match_details(details):
        """The same details with home and away exchanged (a schedule listing the sides reversed)."""
        swap = {"home": "away", "away": "home"}
        result = {}
        for key, value in (details or {}).items():
            if isinstance(value, Mapping):
                result[key] = {swap.get(side, side): item for side, item in value.items()}
            elif isinstance(value, list):
                result[key] = [{**item, "side": swap.get(item.get("side"), item.get("side"))} for item in value]
        return result

    @staticmethod
    def _parse_club_football_data_events(
        league_code,
        matches,
        timezone_info,
        *,
        fetched_at=None,
    ):
        if league_code not in CLUB_FOOTBALL_LEAGUES:
            return []

        parsed_events = []
        for raw_match in matches or []:
            start_utc = SportsDashboard._club_parse_utc((raw_match or {}).get("utcDate"))
            if start_utc is None:
                continue
            home_team = raw_match.get("homeTeam") or {}
            away_team = raw_match.get("awayTeam") or {}
            home_name = str(home_team.get("name") or home_team.get("shortName") or "TBD").strip()
            away_name = str(away_team.get("name") or away_team.get("shortName") or "TBD").strip()
            provider_status = str(raw_match.get("status") or "").strip().upper()
            completed = provider_status in {"FINISHED", "AWARDED"}
            confirmed_live = provider_status in {"IN_PLAY", "PAUSED"}
            status = "FINAL" if completed else ("LIVE" if confirmed_live else "SCHEDULED")
            event = SportsDashboard._club_base_event(
                league_code,
                start_utc,
                status,
                home_name,
                away_name,
                provider="football-data.org",
                provider_status_confirmed=confirmed_live,
            )
            full_time = (raw_match.get("score") or {}).get("fullTime") or {}
            event.update(
                {
                    "provider_event_id": str(raw_match.get("id") or ""),
                    "home_team_id": str(home_team.get("id") or ""),
                    "away_team_id": str(away_team.get("id") or ""),
                    "home_name_zh": SportsDashboard._club_team_zh_name(
                        league_code,
                        home_name,
                        aliases=(home_team.get("shortName"),),
                    ),
                    "away_name_zh": SportsDashboard._club_team_zh_name(
                        league_code,
                        away_name,
                        aliases=(away_team.get("shortName"),),
                    ),
                    "home_aliases": [
                        value
                        for value in (
                            home_name,
                            home_team.get("shortName"),
                            home_team.get("tla"),
                        )
                        if value
                    ],
                    "away_aliases": [
                        value
                        for value in (
                            away_name,
                            away_team.get("shortName"),
                            away_team.get("tla"),
                        )
                        if value
                    ],
                    "home_score": SportsDashboard._club_score_value(full_time.get("home")),
                    "away_score": SportsDashboard._club_score_value(full_time.get("away")),
                    "venue": str(raw_match.get("venue") or "").strip(),
                    "matchday": raw_match.get("matchday"),
                    "home_logo_url": str(home_team.get("crest") or "").strip(),
                    "away_logo_url": str(away_team.get("crest") or "").strip(),
                    "source_state": "football-data.org",
                    "fetched_at": raw_match.get("fetched_at") or fetched_at,
                }
            )
            parsed_events.append(event)
        return parsed_events

    @staticmethod
    def _merge_club_football_events(
        schedule_events,
        score_events,
        tolerance=timedelta(minutes=15),
    ):
        remaining_scores = list(score_events or [])
        merged_events = []

        for schedule in schedule_events or []:
            match_index = None
            reverse_order = False
            for index, score in enumerate(remaining_scores):
                if schedule.get("league_code") != score.get("league_code"):
                    continue
                schedule_start = schedule.get("start_utc")
                score_start = score.get("start_utc")
                if not isinstance(schedule_start, datetime) or not isinstance(score_start, datetime):
                    continue
                if abs(schedule_start - score_start) > tolerance:
                    continue
                schedule_home_keys = SportsDashboard._club_event_team_keys(
                    schedule, "home"
                )
                schedule_away_keys = SportsDashboard._club_event_team_keys(
                    schedule, "away"
                )
                score_home_keys = SportsDashboard._club_event_team_keys(score, "home")
                score_away_keys = SportsDashboard._club_event_team_keys(score, "away")
                same_order = (
                    bool(schedule_home_keys & score_home_keys)
                    and bool(schedule_away_keys & score_away_keys)
                )
                reversed_names = (
                    bool(schedule_home_keys & score_away_keys)
                    and bool(schedule_away_keys & score_home_keys)
                )
                if same_order or reversed_names:
                    match_index = index
                    reverse_order = reversed_names
                    break

            if match_index is None:
                merged_events.append(dict(schedule))
                continue

            score = remaining_scores.pop(match_index)
            merged = dict(schedule)
            schedule_status = str(schedule.get("status") or "").upper()
            score_status = str(score.get("status") or "").upper()
            schedule_fetched_at = schedule.get("fetched_at")
            score_fetched_at = score.get("fetched_at")
            schedule_fetched_utc = SportsDashboard._parse_cached_utc(
                schedule_fetched_at
            )
            score_fetched_utc = SportsDashboard._parse_cached_utc(score_fetched_at)
            schedule_rank = CLUB_FOOTBALL_STATUS_RANK.get(schedule_status, 0)
            score_rank = CLUB_FOOTBALL_STATUS_RANK.get(score_status, 0)
            if schedule_status == "FINAL" and score_status != "FINAL":
                prefer_schedule_evidence = True
            elif score_status == "FINAL" and schedule_status != "FINAL":
                prefer_schedule_evidence = False
            elif (
                schedule_fetched_utc is not None
                and score_fetched_utc is not None
                and schedule_fetched_utc != score_fetched_utc
            ):
                prefer_schedule_evidence = (
                    schedule_fetched_utc > score_fetched_utc
                )
            else:
                prefer_schedule_evidence = schedule_rank > score_rank

            if prefer_schedule_evidence:
                status = schedule_status or score_status
                home_score = schedule.get("home_score")
                away_score = schedule.get("away_score")
                display_clock = str(schedule.get("display_clock") or "")
                fallback_home_score = (
                    score.get("away_score")
                    if reverse_order
                    else score.get("home_score")
                )
                fallback_away_score = (
                    score.get("home_score")
                    if reverse_order
                    else score.get("away_score")
                )
            else:
                status = score_status or schedule_status
                home_score = (
                    score.get("away_score")
                    if reverse_order
                    else score.get("home_score")
                )
                away_score = (
                    score.get("home_score")
                    if reverse_order
                    else score.get("away_score")
                )
                display_clock = str(score.get("display_clock") or "")
                fallback_home_score = schedule.get("home_score")
                fallback_away_score = schedule.get("away_score")
            if home_score is None:
                home_score = fallback_home_score
            if away_score is None:
                away_score = fallback_away_score
            home_logo = score.get("away_logo_url") if reverse_order else score.get("home_logo_url")
            away_logo = score.get("home_logo_url") if reverse_order else score.get("away_logo_url")
            home_odds = (
                score.get("odds_away_decimal")
                if reverse_order
                else score.get("odds_home_decimal")
            )
            away_odds = (
                score.get("odds_home_decimal")
                if reverse_order
                else score.get("odds_away_decimal")
            )
            fetched_at = score_fetched_at or schedule_fetched_at
            if schedule_fetched_utc is not None and (
                score_fetched_utc is None
                or schedule_fetched_utc >= score_fetched_utc
            ):
                fetched_at = schedule_fetched_at
            selected_delayed = (
                schedule.get("provider_status_delayed")
                if prefer_schedule_evidence
                else score.get("provider_status_delayed")
            )
            # The schedule provider can spell a club in a way the registry does
            # not know yet; the matched ESPN side then supplies the Chinese name.
            home_name_zh = schedule.get("home_name_zh")
            away_name_zh = schedule.get("away_name_zh")
            score_home_name_zh = (
                score.get("away_name_zh") if reverse_order else score.get("home_name_zh")
            )
            score_away_name_zh = (
                score.get("home_name_zh") if reverse_order else score.get("away_name_zh")
            )
            if not SportsDashboard._club_zh_team_name_resolved(
                home_name_zh
            ) and SportsDashboard._club_zh_team_name_resolved(score_home_name_zh):
                home_name_zh = score_home_name_zh
            if not SportsDashboard._club_zh_team_name_resolved(
                away_name_zh
            ) and SportsDashboard._club_zh_team_name_resolved(score_away_name_zh):
                away_name_zh = score_away_name_zh

            merged.update(
                {
                    "home_name_zh": home_name_zh,
                    "away_name_zh": away_name_zh,
                    "status": status,
                    "home_score": home_score,
                    "away_score": away_score,
                    "display_clock": display_clock,
                    "venue": score.get("venue") or schedule.get("venue") or "",
                    "broadcast": score.get("broadcast") or schedule.get("broadcast") or "",
                    "league_logo_url": score.get("league_logo_url") or schedule.get("league_logo_url") or "",
                    "home_logo_url": home_logo or schedule.get("home_logo_url") or "",
                    "away_logo_url": away_logo or schedule.get("away_logo_url") or "",
                    "home_espn_team_id": score.get("away_espn_team_id" if reverse_order else "home_espn_team_id") or "",
                    "away_espn_team_id": score.get("home_espn_team_id" if reverse_order else "away_espn_team_id") or "",
                    "provider": "football-data.org+ESPN",
                    "source_state": "football-data.org+ESPN",
                    "fetched_at": fetched_at,
                    "provider_status_confirmed": bool(
                        status == "FINAL"
                        or (
                            schedule_status == status
                            and schedule.get("provider_status_confirmed")
                        )
                        or (
                            score_status == status
                            and score.get("provider_status_confirmed")
                        )
                    ),
                    "provider_status_delayed": bool(
                        status == "SCHEDULED" and selected_delayed
                    ),
                    "inferred_live_window": False,
                    "odds_home_decimal": home_odds,
                    "odds_draw_decimal": score.get("odds_draw_decimal"),
                    "odds_away_decimal": away_odds,
                    "odds_provider": score.get("odds_provider"),
                    "odds_provider_short": score.get("odds_provider_short"),
                    "odds_source": score.get("odds_source"),
                    "match_details": (SportsDashboard._club_swap_match_details(score.get("match_details"))
                                      if reverse_order else dict(score.get("match_details") or {})),
                }
            )
            merged_events.append(merged)

        merged_events.extend(dict(score) for score in remaining_scores)
        unique = {}
        for event in merged_events:
            event_key = event.get("event_key") or SportsDashboard._club_event_key(
                event.get("league_code"),
                event.get("start_utc"),
                event.get("home_name"),
                event.get("away_name"),
            )
            unique[event_key] = event
        return list(unique.values())


    @staticmethod
    def _club_espn_cache_seconds(events, now):
        if not isinstance(now, datetime):
            return CLUB_FOOTBALL_NORMAL_CACHE_SECONDS
        for event in events or []:
            if event.get("status") == "FINAL":
                continue
            start = (event or {}).get("start_utc")
            if (
                event.get("status") == "LIVE"
                and event.get("provider_status_confirmed")
            ):
                return CLUB_FOOTBALL_LIVE_CACHE_SECONDS
            if isinstance(start, datetime) and now <= start <= now + CLUB_FOOTBALL_PREGAME_WINDOW:
                return CLUB_FOOTBALL_LIVE_CACHE_SECONDS
        for event in events or []:
            start = (event or {}).get("start_utc")
            if isinstance(start, datetime) and start.astimezone(now.tzinfo).date() == now.date():
                return CLUB_FOOTBALL_MATCHDAY_CACHE_SECONDS
        return CLUB_FOOTBALL_NORMAL_CACHE_SECONDS

    @staticmethod
    def _club_espn_wide_cache_seconds(events, now):
        return CLUB_FOOTBALL_NORMAL_CACHE_SECONDS

    @staticmethod
    def _validate_club_espn_payload(payload, label="ESPN"):
        if not isinstance(payload, Mapping):
            raise ValueError(f"club football {label} response is not an object")
        if not isinstance(payload.get("events"), list):
            raise ValueError(f"club football {label} response has no event list")
        return payload

    @staticmethod
    def _club_espn_live_window_bounds(now_utc):
        start_date = (now_utc - CLUB_FOOTBALL_ESPN_LIVE_LOOKBACK).date()
        end_date = (now_utc + CLUB_FOOTBALL_ESPN_LIVE_LOOKAHEAD).date()
        window_start = datetime(
            start_date.year,
            start_date.month,
            start_date.day,
            tzinfo=timezone.utc,
        )
        window_end = datetime(
            end_date.year,
            end_date.month,
            end_date.day,
            tzinfo=timezone.utc,
        ) + timedelta(days=1)
        return window_start, window_end

    @staticmethod
    def _club_espn_raw_event_is_final(raw_event):
        if not isinstance(raw_event, Mapping):
            return False
        competitions = raw_event.get("competitions") or []
        competition = competitions[0] if competitions else {}
        status_block = competition.get("status") or raw_event.get("status") or {}
        type_block = status_block.get("type") or {}
        return bool(type_block.get("completed")) or str(
            type_block.get("state") or ""
        ).strip().lower() == "post"

    @staticmethod
    def _merge_club_espn_payloads(base_payload, overlay_payload):
        base = dict(base_payload) if isinstance(base_payload, Mapping) else {}
        overlay = (
            dict(overlay_payload) if isinstance(overlay_payload, Mapping) else {}
        )
        merged = dict(base)
        for key, value in overlay.items():
            if key != "events":
                merged[key] = value

        events = []
        indexes = {}
        window_start = SportsDashboard._parse_cached_utc(
            overlay.get("window_start")
        )
        window_end = SportsDashboard._parse_cached_utc(overlay.get("window_end"))
        for payload_index, payload in enumerate((base, overlay)):
            for raw_event in payload.get("events") or []:
                if not isinstance(raw_event, Mapping):
                    continue
                event = dict(raw_event)
                if (
                    payload_index == 0
                    and window_start is not None
                    and window_end is not None
                ):
                    event_start = SportsDashboard._club_parse_utc(
                        event.get("date")
                    )
                    if (
                        event_start is not None
                        and window_start <= event_start < window_end
                        and not SportsDashboard._club_espn_raw_event_is_final(
                            event
                        )
                    ):
                        continue
                event_id = str(event.get("id") or event.get("uid") or "").strip()
                event_key = ("id", event_id) if event_id else None
                if event_key is not None and event_key in indexes:
                    existing_index = indexes[event_key]
                    if (
                        SportsDashboard._club_espn_raw_event_is_final(
                            events[existing_index]
                        )
                        and not SportsDashboard._club_espn_raw_event_is_final(
                            event
                        )
                    ):
                        continue
                    events[existing_index] = event
                    continue
                if event_key is not None:
                    indexes[event_key] = len(events)
                events.append(event)
        merged["events"] = events
        return merged

    @staticmethod
    def _club_football_data_cache_seconds(events, now):
        cache_seconds = SportsDashboard._club_espn_cache_seconds(events, now)
        if cache_seconds == CLUB_FOOTBALL_LIVE_CACHE_SECONDS:
            return CLUB_FOOTBALL_DATA_LIVE_CACHE_SECONDS
        return cache_seconds

    @staticmethod
    def _club_espn_scoreboard_url(league_code):
        league = CLUB_FOOTBALL_LEAGUES[league_code]
        base_url = str(
            league.get("espn_base_url") or CLUB_ESPN_SCOREBOARD_BASE_URL
        ).rstrip("/")
        return f"{base_url}/{league['espn_slug']}/scoreboard"

    @staticmethod
    def _club_football_data_code(league_code):
        league = CLUB_FOOTBALL_LEAGUES[league_code]
        if "football_data_code" in league:
            return league.get("football_data_code")
        return league_code

    @staticmethod
    def _club_espn_scoreboard_bounds(league_code, now_utc):
        league = CLUB_FOOTBALL_LEAGUES[league_code]
        lookback_days = int(league.get("espn_lookback_days") or 0)
        lookahead_days = int(league.get("espn_lookahead_days") or 0)
        if lookback_days <= 0 and lookahead_days <= 0:
            lookback_days = CLUB_FOOTBALL_ESPN_LOOKBACK.days
            lookahead_days = CLUB_FOOTBALL_ESPN_LOOKAHEAD.days
        current = SportsDashboard._club_parse_utc(now_utc)
        if current is None:
            raise ValueError("Invalid football scoreboard time")
        midnight = current.replace(hour=0, minute=0, second=0, microsecond=0)
        return (
            midnight - timedelta(days=max(0, lookback_days)),
            midnight + timedelta(days=max(0, lookahead_days) + 1),
        )

    def _club_football_cache_path(self, provider, league_code):
        safe_provider = str(provider).replace("-", "_")
        return self._sports_dashboard_cache_dir() / (
            f"club_football_{safe_provider}_{league_code.lower()}.json"
        )

    def _club_football_last_good_cache_path(self, provider, league_code):
        safe_provider = str(provider).replace("-", "_")
        return self._sports_dashboard_cache_dir() / (
            f"club_football_{safe_provider}_{league_code.lower()}.last_good.json"
        )

    def _club_football_standings_cache_path(self, league_code):
        return self._club_football_cache_path("standings", league_code)

    def _club_football_standings_last_good_path(self, league_code):
        return self._club_football_last_good_cache_path("standings", league_code)

    def _load_club_table(self, league_code, settings, now):
        """{ESPN team id: {"rank", "points", "played", "name"}} from the league's table: the kept
        one while it is fresh (an hour after a good answer, a quarter of an hour after a failed
        request), else ESPN's. {} for a league without one, and once the kept one is three days old."""
        league = CLUB_FOOTBALL_LEAGUES.get(league_code) or {}
        if not league.get("espn_slug") or league.get("espn_base_url"):
            return {}
        now_utc = now.astimezone(timezone.utc)
        path = self._club_football_cache_path("espn_table", league_code)
        cache = self._read_json_file(path)
        if cache.get("version") != club_table.CACHE_VERSION:
            cache = {}
        fetched = self._parse_cached_utc(cache.get("fetched_at"))
        checked = self._parse_cached_utc(cache.get("checked_at")) or fetched
        wait = club_table.CACHE_SECONDS if checked == fetched else club_table.RETRY_SECONDS
        due = checked is None or not timedelta(0) <= now_utc - checked < timedelta(seconds=wait)
        if (
            due
            and not self._bool_setting(settings, "_inkypi_ewc_cache_only", False)
            and self._club_espn_calls_left(settings, now_utc) > 0
        ):
            stamp = now_utc.isoformat()
            try:
                try:
                    payload = club_table.fetch_table(
                        get_http_session(), club_table.table_url(ESPN_SITE_API_HOST, league["espn_slug"])
                    )
                finally:
                    self._record_club_espn_call(now_utc)
                cache = {"version": club_table.CACHE_VERSION, "league_code": league_code, "fetched_at": stamp,
                         "checked_at": stamp, "table": club_table.parse_table(payload)}
                fetched = now_utc
            except (TaskCancelled, TaskDeadlineExceeded):
                raise
            except Exception as exc:
                logger.warning("Club football table %s failed: %s", league_code, _safe_exception_text(exc))
                cache = {**cache, "version": club_table.CACHE_VERSION, "league_code": league_code, "checked_at": stamp}
            self._write_json_file(path, cache)
        table = cache.get("table")
        if (
            not isinstance(table, Mapping)
            or fetched is None
            or now_utc - fetched > timedelta(seconds=club_table.MAX_AGE_SECONDS)
        ):
            return {}
        return {str(team_id): dict(row) for team_id, row in table.items() if isinstance(row, Mapping)}

    def _attach_club_table(self, by_league, selected, settings, now):
        """Give the matches of the league on the page each club's row of its league table
        ("home_table" / "away_table"). Only that league's table is asked for."""
        focus = selected.get("focus") if isinstance(selected, Mapping) else None
        league_code = str(focus.get("league_code") or "").upper() if isinstance(focus, Mapping) else ""
        if league_code not in CLUB_FOOTBALL_LEAGUES:
            return
        table = self._load_club_table(league_code, settings, now)
        if not table:
            return
        for event in [focus, *((by_league or {}).get(league_code) or [])]:
            if not isinstance(event, dict):
                continue
            for side in ("home", "away"):
                # Only ESPN's own id: a fixture from the schedule provider carries that
                # provider's id, which can be another club's ESPN id; without an ESPN twin
                # the name decides.
                row = club_table.team_row(table, event.get(f"{side}_espn_team_id"), event.get(f"{side}_name"))
                if row:
                    event[f"{side}_table"] = row

    def _club_espn_state_path(self):
        return self._sports_dashboard_cache_dir() / "club_football_espn_requests.json"

    @staticmethod
    def _club_read_cached_payload(current_path, last_good_path, version, league_code):
        for path in dict.fromkeys((current_path, last_good_path)):
            cache = SportsDashboard._read_json_file(path)
            if (
                cache.get("version") == version
                and cache.get("league_code") == league_code
                and isinstance(cache.get("payload"), Mapping)
            ):
                return cache
        return {}

    @staticmethod
    def _club_read_valid_espn_cache(
        current_path,
        last_good_path,
        version,
        league_code,
        label,
    ):
        for path in (current_path, last_good_path):
            cache = SportsDashboard._club_read_cached_payload(
                path,
                path,
                version,
                league_code,
            )
            if not cache:
                continue
            try:
                SportsDashboard._validate_club_espn_payload(
                    cache.get("payload"), label
                )
            except ValueError:
                continue
            return cache
        return {}

    def _club_write_cached_payload(
        self,
        current_path,
        last_good_path,
        version,
        league_code,
        payload,
        fetched_at,
    ):
        wrapper = {
            "version": version,
            "league_code": league_code,
            "fetched_at": fetched_at,
            "payload": payload,
        }
        self._write_json_file(current_path, wrapper)
        self._write_json_file(last_good_path, wrapper)

    @staticmethod
    def _club_cache_fresh(cache, cache_seconds, now_utc):
        fetched_at = SportsDashboard._parse_cached_utc(cache.get("fetched_at"))
        if fetched_at is None:
            return False
        return now_utc - fetched_at <= timedelta(seconds=cache_seconds)

    def _club_keep_parsed_events(self, provider, payload, timezone_info, fetched_at, events):
        """Leave the events a provider loader parsed from the payload it returns for
        _load_club_football_data, so a season of fixtures is parsed once per refresh."""
        self._club_parsed_events = {
            **(getattr(self, "_club_parsed_events", None) or {}),
            provider: (payload, timezone_info, fetched_at, events),
        }

    def _club_take_parsed_events(self, provider, payload, timezone_info, fetched_at):
        """The events left for this exact payload, time zone and fetch time, else None. Whatever
        was left for the provider is dropped either way."""
        kept = (getattr(self, "_club_parsed_events", None) or {}).pop(provider, None)
        if (
            kept is not None
            and kept[0] is payload
            and kept[1] is timezone_info
            and kept[2] == fetched_at
        ):
            return kept[3]
        return None

    def _club_espn_calls_left(self, settings, now_utc):
        limit = self._int_setting(
            settings,
            "clubFootballEspnDailyLimit",
            DEFAULT_CLUB_FOOTBALL_ESPN_DAILY_LIMIT,
            1,
            1440,
        )
        state = self._read_json_file(self._club_espn_state_path())
        if (
            state.get("version") != CLUB_FOOTBALL_ESPN_STATE_VERSION
            or state.get("date") != now_utc.date().isoformat()
        ):
            return limit
        try:
            count = int(state.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        return max(0, limit - count)

    def _record_club_espn_call(self, now_utc):
        path = self._club_espn_state_path()
        state = self._read_json_file(path)
        today = now_utc.date().isoformat()
        if (
            state.get("version") != CLUB_FOOTBALL_ESPN_STATE_VERSION
            or state.get("date") != today
        ):
            count = 0
        else:
            try:
                count = int(state.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
        self._write_json_file(
            path,
            {
                "version": CLUB_FOOTBALL_ESPN_STATE_VERSION,
                "date": today,
                "count": count + 1,
                "updated_at": now_utc.isoformat(),
            },
        )

    def _fetch_club_espn_payload(
        self,
        league_code,
        settings,
        now_utc,
        *,
        live_window=False,
    ):
        if self._bool_setting(settings, "_inkypi_ewc_cache_only", False):
            raise RuntimeError("football ESPN cache-only fetch is disabled")
        if live_window:
            window_start, window_end = self._club_espn_live_window_bounds(now_utc)
        else:
            window_start, window_end = self._club_espn_scoreboard_bounds(
                league_code, now_utc
            )
        payload = fetch_scoreboard(
            get_http_session(), self._club_espn_scoreboard_url(league_code),
            window_start, window_end,
            can_request=lambda: self._club_espn_calls_left(settings, now_utc) > 0,
            record_request=lambda: self._record_club_espn_call(now_utc),
        )
        return self._validate_club_espn_payload(payload)

    def _load_club_espn_league_payload(
        self,
        league_code,
        settings,
        timezone_info,
        now,
    ):
        now_utc = now.astimezone(timezone.utc)
        current_path = self._club_football_cache_path("espn", league_code)
        last_good_path = self._club_football_last_good_cache_path("espn", league_code)
        cache = self._club_read_valid_espn_cache(
            current_path,
            last_good_path,
            CLUB_FOOTBALL_ESPN_PROVIDER_CACHE_VERSION,
            league_code,
            "ESPN cache",
        )
        cached_payload = cache.get("payload") or {}
        fetched_at = cache.get("fetched_at")
        cached_events = self._parse_club_espn_events(
            league_code, cached_payload, timezone_info, fetched_at
        )
        cache_seconds = self._club_espn_wide_cache_seconds(cached_events, now)
        force_refresh = self._force_refresh_requested(settings)
        live_current_path = self._club_football_cache_path("espn_live", league_code)
        live_last_good_path = self._club_football_last_good_cache_path(
            "espn_live", league_code
        )
        live_cache = self._club_read_valid_espn_cache(
            live_current_path,
            live_last_good_path,
            CLUB_FOOTBALL_ESPN_LIVE_CACHE_VERSION,
            league_code,
            "ESPN live cache",
        )
        live_payload = live_cache.get("payload") or {}
        base_fetched_utc = self._parse_cached_utc(fetched_at)
        live_fetched_at = live_cache.get("fetched_at")
        live_fetched_utc = self._parse_cached_utc(live_fetched_at)
        live_is_newer = bool(
            live_cache
            and live_fetched_utc is not None
            and (
                base_fetched_utc is None
                or live_fetched_utc >= base_fetched_utc
            )
        )
        combined_payload = (
            self._merge_club_espn_payloads(cached_payload, live_payload)
            if live_is_newer
            else cached_payload
        )
        combined_fetched_at = live_fetched_at if live_is_newer else fetched_at
        # Without a newer live window the combined payload is the kept one, already parsed.
        combined_events = (
            self._parse_club_espn_events(
                league_code, combined_payload, timezone_info, combined_fetched_at
            )
            if live_is_newer
            else cached_events
        )

        def parsed(payload, state, stamp, events):
            self._club_keep_parsed_events("espn", payload, timezone_info, stamp, events)
            return payload, state, stamp

        wide_cache_fresh = bool(
            cache and self._club_cache_fresh(cache, cache_seconds, now_utc)
        )
        overlay_cache_seconds = self._club_espn_cache_seconds(
            combined_events, now
        )
        if (
            live_is_newer
            and not live_payload.get("events")
            and wide_cache_fresh
        ):
            overlay_cache_seconds = min(
                overlay_cache_seconds,
                self._club_espn_cache_seconds(cached_events, now),
            )
        needs_overlay_refresh = (
            overlay_cache_seconds < CLUB_FOOTBALL_NORMAL_CACHE_SECONDS
        )
        source_state = "ESPN CACHE" if wide_cache_fresh else "ESPN STALE"
        wide_fetch_failed = False
        if self._bool_setting(settings, "_inkypi_ewc_cache_only", False):
            if needs_overlay_refresh and not (
                live_is_newer and self._club_cache_fresh(live_cache, overlay_cache_seconds, now_utc)
            ):
                source_state = "ESPN STALE"
            return parsed(combined_payload, source_state, combined_fetched_at, combined_events)

        def fetch_wide_payload():
            payload = self._fetch_club_espn_payload(
                league_code, settings, now_utc
            )
            self._validate_club_espn_payload(payload)
            refreshed_at = now_utc.isoformat()
            payload = dict(payload)
            payload["fetched_at"] = refreshed_at
            # Parsing comes before the write: a payload that cannot be parsed is not kept.
            events = self._parse_club_espn_events(
                league_code, payload, timezone_info, refreshed_at
            )
            self._club_write_cached_payload(
                current_path,
                last_good_path,
                CLUB_FOOTBALL_ESPN_PROVIDER_CACHE_VERSION,
                league_code,
                payload,
                refreshed_at,
            )
            return payload, "ESPN LIVE", refreshed_at, events

        if force_refresh or not cache:
            try:
                cached_payload, source_state, fetched_at, cached_events = fetch_wide_payload()
                base_fetched_utc = self._parse_cached_utc(fetched_at)
                combined_payload = cached_payload
                combined_events = cached_events
                wide_cache_fresh = True
                overlay_cache_seconds = self._club_espn_cache_seconds(
                    combined_events, now
                )
                needs_overlay_refresh = (
                    force_refresh
                    or overlay_cache_seconds < CLUB_FOOTBALL_NORMAL_CACHE_SECONDS
                )
                combined_fetched_at = fetched_at
                live_is_newer = False
            except Exception:
                if not cache and not live_cache:
                    raise
                source_state = "ESPN STALE"
                wide_fetch_failed = True

        if needs_overlay_refresh:
            if live_is_newer and self._club_cache_fresh(
                live_cache, overlay_cache_seconds, now_utc
            ):
                return parsed(combined_payload, "ESPN CACHE", live_fetched_at, combined_events)

            try:
                live_payload = self._fetch_club_espn_payload(
                    league_code,
                    settings,
                    now_utc,
                    live_window=True,
                )
                self._validate_club_espn_payload(live_payload, "ESPN live")
                self._parse_club_espn_events(
                    league_code, live_payload, timezone_info
                )
                refreshed_at = now_utc.isoformat()
                live_payload = dict(live_payload)
                live_payload["fetched_at"] = refreshed_at
                window_start, window_end = self._club_espn_live_window_bounds(
                    now_utc
                )
                live_payload["window_start"] = window_start.isoformat()
                live_payload["window_end"] = window_end.isoformat()
                self._club_write_cached_payload(
                    live_current_path,
                    live_last_good_path,
                    CLUB_FOOTBALL_ESPN_LIVE_CACHE_VERSION,
                    league_code,
                    live_payload,
                    refreshed_at,
                )
                return (
                    self._merge_club_espn_payloads(
                        cached_payload, live_payload
                    ),
                    "ESPN LIVE",
                    refreshed_at,
                )
            except Exception:
                return parsed(combined_payload, source_state, combined_fetched_at, combined_events)

        if wide_fetch_failed:
            return parsed(combined_payload, "ESPN STALE", combined_fetched_at, combined_events)

        if wide_cache_fresh:
            return parsed(combined_payload, source_state, combined_fetched_at, combined_events)

        try:
            return parsed(*fetch_wide_payload())
        except Exception:
            return parsed(combined_payload, "ESPN STALE", combined_fetched_at, combined_events)

    def _load_club_football_data_league_payload(
        self,
        league_code,
        settings,
        api_key,
        timezone_info,
        now,
    ):
        now_utc = now.astimezone(timezone.utc)
        competition_code = self._club_football_data_code(league_code)
        if not competition_code:
            raise ValueError(f"football-data.org is disabled for {league_code}")
        current_path = self._club_football_cache_path("football_data", league_code)
        last_good_path = self._club_football_last_good_cache_path(
            "football_data", league_code
        )
        cache = self._club_read_cached_payload(
            current_path,
            last_good_path,
            CLUB_FOOTBALL_PROVIDER_CACHE_VERSION,
            league_code,
        )
        cached_payload = cache.get("payload") or {}
        cached_events = self._parse_club_football_data_events(
            league_code,
            cached_payload.get("matches") or [],
            timezone_info,
            fetched_at=cache.get("fetched_at"),
        )
        cache_seconds = self._club_football_data_cache_seconds(cached_events, now)
        force_refresh = self._force_refresh_requested(settings)
        self._club_keep_parsed_events(
            "football_data", cached_payload, timezone_info, cache.get("fetched_at"), cached_events
        )
        if cache and not force_refresh and self._club_cache_fresh(
            cache, cache_seconds, now_utc
        ):
            return cached_payload, "FOOTBALL CACHE", cache.get("fetched_at")

        try:
            payload = self._football_data_get_json(
                f"/competitions/{competition_code}/matches",
                {},
                api_key,
                settings,
                now_utc,
            )
            if not isinstance(payload, Mapping) or not isinstance(
                payload.get("matches"), list
            ):
                raise ValueError("football-data.org matches response is invalid")
            fetched_at = now_utc.isoformat()
            payload = dict(payload)
            payload["fetched_at"] = fetched_at
            self._club_write_cached_payload(
                current_path,
                last_good_path,
                CLUB_FOOTBALL_PROVIDER_CACHE_VERSION,
                league_code,
                payload,
                fetched_at,
            )
            return payload, "FOOTBALL LIVE", fetched_at
        except Exception:
            if cache:
                return cached_payload, "FOOTBALL STALE", cache.get("fetched_at")
            raise

    def _load_club_standings_league_payload(
        self,
        league_code,
        settings,
        api_key,
        timezone_info,
        now,
        league_events=None,
    ):
        now_utc = now.astimezone(timezone.utc)
        competition_code = self._club_football_data_code(league_code)
        if not competition_code:
            raise ValueError(f"football-data.org standings are disabled for {league_code}")
        current_path = self._club_football_standings_cache_path(league_code)
        last_good_path = self._club_football_standings_last_good_path(league_code)
        cache = self._club_read_cached_payload(
            current_path,
            last_good_path,
            CLUB_FOOTBALL_STANDINGS_CACHE_VERSION,
            league_code,
        )
        force_refresh = self._force_refresh_requested(settings)
        cache_seconds = self._club_standings_cache_seconds(league_events, now)
        if cache and not force_refresh and self._club_cache_fresh(
            cache, cache_seconds, now_utc
        ):
            return cache["payload"], "STANDINGS CACHE", cache.get("fetched_at")

        try:
            payload = self._football_data_get_json(
                f"/competitions/{competition_code}/standings",
                {},
                api_key,
                settings,
                now_utc,
            )
            if not isinstance(payload, Mapping) or not isinstance(
                payload.get("standings"), list
            ):
                raise ValueError("football-data.org standings response is invalid")
            fetched_at = now_utc.isoformat()
            payload = dict(payload)
            payload["fetched_at"] = fetched_at
            self._club_write_cached_payload(
                current_path,
                last_good_path,
                CLUB_FOOTBALL_STANDINGS_CACHE_VERSION,
                league_code,
                payload,
                fetched_at,
            )
            return payload, "STANDINGS LIVE", fetched_at
        except Exception:
            if cache:
                return cache["payload"], "STANDINGS STALE", cache.get("fetched_at")
            raise

    def _load_club_football_data(
        self,
        settings,
        device_config,
        timezone_info,
        now,
    ):
        enabled_leagues = self._club_football_enabled_leagues(settings)
        api_key = self._football_data_key(settings, device_config)
        by_league = {}
        standings = {}
        freshness_values = []
        live_provider_count = 0
        cached_provider_count = 0
        usable_event_count = 0
        expected_provider_count = sum(
            1
            + int(
                bool(api_key)
                and bool(self._club_football_data_code(league_code))
            )
            for league_code in enabled_leagues
        )

        for league_code in enabled_leagues:
            espn_payload = {}
            football_payload = {}
            espn_fetched_at = None
            football_fetched_at = None
            try:
                espn_payload, espn_state, espn_fetched_at = (
                    self._load_club_espn_league_payload(
                        league_code, settings, timezone_info, now
                    )
                )
                if espn_state.endswith("LIVE"):
                    live_provider_count += 1
                elif espn_state.endswith("CACHE"):
                    cached_provider_count += 1
                if espn_fetched_at:
                    freshness_values.append(espn_fetched_at)
            except Exception as exc:
                logger.warning(
                    "Club football ESPN %s failed: %s",
                    league_code,
                    _safe_exception_text(exc),
                )

            football_data_code = self._club_football_data_code(league_code)
            if api_key and football_data_code:
                try:
                    football_payload, football_state, football_fetched_at = (
                        self._load_club_football_data_league_payload(
                            league_code,
                            settings,
                            api_key,
                            timezone_info,
                            now,
                        )
                    )
                    if football_state.endswith("LIVE"):
                        live_provider_count += 1
                    elif football_state.endswith("CACHE"):
                        cached_provider_count += 1
                    if football_fetched_at:
                        freshness_values.append(football_fetched_at)
                except Exception as exc:
                    logger.warning(
                        "Club football football-data.org %s failed: %s",
                        league_code,
                        _safe_exception_text(exc),
                    )
                football_events = self._club_take_parsed_events(
                    "football_data", football_payload, timezone_info, football_fetched_at
                )
                if football_events is None:
                    football_events = self._parse_club_football_data_events(
                        league_code,
                        football_payload.get("matches") or [],
                        timezone_info,
                        fetched_at=football_fetched_at,
                    )
                try:
                    standings_payload, _standings_state, standings_fetched_at = (
                        self._load_club_standings_league_payload(
                            league_code,
                            settings,
                            api_key,
                            timezone_info,
                            now,
                            football_events,
                        )
                    )
                    standings[league_code] = standings_payload.get("standings") or []
                    if standings_fetched_at:
                        freshness_values.append(standings_fetched_at)
                except Exception as exc:
                    standings[league_code] = []
                    logger.warning(
                        "Club football standings %s failed: %s",
                        league_code,
                        _safe_exception_text(exc),
                    )
            else:
                football_events = []
                standings[league_code] = []

            espn_events = self._club_take_parsed_events(
                "espn", espn_payload, timezone_info, espn_fetched_at
            )
            if espn_events is None:
                espn_events = self._parse_club_espn_events(
                    league_code,
                    espn_payload,
                    timezone_info,
                    espn_fetched_at,
                )
            merged_events = self._merge_club_football_events(
                football_events, espn_events
            )
            by_league[league_code] = merged_events
            usable_event_count += len(merged_events)

        if (
            expected_provider_count
            and live_provider_count == expected_provider_count
        ):
            source_state = "CLUB LIVE"
        elif usable_event_count and live_provider_count:
            source_state = "CLUB PARTIAL"
        elif (
            expected_provider_count
            and cached_provider_count == expected_provider_count
        ):
            source_state = "CLUB CACHE"
        elif usable_event_count and cached_provider_count:
            source_state = "CLUB PARTIAL CACHE"
        elif usable_event_count:
            source_state = "CLUB STALE"
        else:
            source_state = "CLUB UNAVAILABLE"

        fetched_at = max(freshness_values) if freshness_values else None
        return by_league, standings, source_state, fetched_at


    def _club_api_football_odds_cache_path(self):
        return self._sports_dashboard_cache_dir() / "club_api_football_odds.json"

    def _club_api_football_odds_state_path(self):
        return self._sports_dashboard_cache_dir() / "club_api_football_odds_state.json"

    def _club_api_football_odds_calls_left(self, settings, now_utc):
        limit = self._int_setting(
            settings,
            "clubFootballOddsDailyLimit",
            DEFAULT_CLUB_FOOTBALL_API_ODDS_DAILY_LIMIT,
            1,
            80,
        )
        try:
            state = self._read_json_file(self._club_api_football_odds_state_path())
        except (OSError, ValueError, TypeError):
            state = {}
        if state.get("date") != now_utc.date().isoformat():
            return limit
        try:
            count = int(state.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        return max(0, limit - count)

    def _record_club_api_football_odds_call(self, settings, now_utc):
        path = self._club_api_football_odds_state_path()
        try:
            state = self._read_json_file(path)
        except (OSError, ValueError, TypeError):
            state = {}
        today = now_utc.date().isoformat()
        try:
            count = int(state.get("count") or 0) if state.get("date") == today else 0
        except (TypeError, ValueError):
            count = 0
        self._write_json_file(
            path,
            {
                "version": CLUB_FOOTBALL_API_ODDS_CACHE_VERSION,
                "date": today,
                "count": count + 1,
                "updated_at": now_utc.isoformat(),
            },
        )

    def _club_api_football_get_json(
        self, path, params, api_key, settings, now_utc
    ):
        if self._club_api_football_odds_calls_left(settings, now_utc) <= 0:
            raise RuntimeError("Club API-Football odds daily request limit reached")
        session = get_http_session()
        try:
            response = session.get(
                f"{API_FOOTBALL_BASE_URL}{path}",
                params=params,
                headers={"x-apisports-key": api_key, "Accept": "application/json"},
                timeout=25,
            )
        finally:
            self._record_club_api_football_odds_call(settings, now_utc)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, Mapping):
            raise ValueError("API-Football returned an invalid payload")
        errors = payload.get("errors")
        if isinstance(errors, Mapping) and errors.get("plan"):
            raise ClubApiFootballPlanRefused(str(errors.get("plan")))
        if errors:
            raise RuntimeError(f"API-Football returned errors: {errors}")
        return payload

    def _club_api_football_refusals_path(self):
        return self._sports_dashboard_cache_dir() / "club_api_football_refusals.json"

    def _club_api_football_season_refused(self, season):
        """True once the account's plan has refused ``season`` (a free plan reaches only past seasons)."""
        try:
            refusals = self._read_json_file(self._club_api_football_refusals_path())
        except (OSError, ValueError, TypeError):
            return False
        return str(season) in dict((refusals or {}).get("seasons") or {})

    def _record_club_api_football_season_refused(self, season, reason, now_utc):
        path = self._club_api_football_refusals_path()
        try:
            refusals = dict(self._read_json_file(path) or {})
        except (OSError, ValueError, TypeError):
            refusals = {}
        seasons = dict(refusals.get("seasons") or {})
        seasons[str(season)] = {"refused_at": now_utc.isoformat(), "reason": str(reason)[:200]}
        self._write_json_file(path, {"version": 1, "seasons": seasons})
        logger.info("Club API-Football odds paused for season %s: the plan refuses it (%s)", season,
                    str(reason)[:120])

    @staticmethod
    def _club_api_football_season(start_utc):
        start = SportsDashboard._club_parse_utc(start_utc)
        if start is None:
            return ""
        return str(start.year if start.month >= 7 else start.year - 1)

    def _load_club_api_football_odds_for_event(
        self,
        event,
        settings,
        api_key,
        timezone_info,
        now,
    ):
        now_utc = SportsDashboard._club_parse_utc(now) or datetime.now(timezone.utc)
        event_start = SportsDashboard._club_parse_utc((event or {}).get("start_utc"))
        event_key = str((event or {}).get("event_key") or "").strip()
        if not event_key:
            event_key = SportsDashboard._club_event_key(
                (event or {}).get("league_code"),
                event_start,
                (event or {}).get("home_name"),
                (event or {}).get("away_name"),
            )
        if not event_key:
            return {}

        path = self._club_api_football_odds_cache_path()
        try:
            cache = self._read_json_file(path)
        except (OSError, ValueError, TypeError):
            cache = {}
        if cache.get("version") != CLUB_FOOTBALL_API_ODDS_CACHE_VERSION:
            cache = {}
        entries = dict(cache.get("events") or {})
        cached_entry = entries.get(event_key) or {}
        cached_odds = dict(cached_entry.get("odds") or {})
        fetched_at = SportsDashboard._club_parse_utc(cached_entry.get("fetched_at"))
        cache_hours = self._int_setting(
            settings,
            "clubFootballOddsCacheHours",
            DEFAULT_CLUB_FOOTBALL_API_ODDS_CACHE_HOURS,
            1,
            12,
        )
        force_refresh = self._force_refresh_requested(settings)
        if (
            not force_refresh
            and fetched_at is not None
            and timedelta(0) <= now_utc - fetched_at < timedelta(hours=cache_hours)
        ):
            return cached_odds

        if event_start is None:
            return cached_odds
        if not (
            now_utc - CLUB_FOOTBALL_API_ODDS_LOOKBACK
            <= event_start
            <= now_utc + CLUB_FOOTBALL_API_ODDS_LOOKAHEAD
        ):
            return cached_odds
        if self._club_api_football_odds_calls_left(settings, now_utc) < 2:
            return cached_odds

        league_code = str((event or {}).get("league_code") or "").upper()
        league_id = CLUB_FOOTBALL_LEAGUES.get(league_code, {}).get("api_football_id")
        if not league_id:
            return cached_odds
        season = self._club_api_football_season(event_start)
        # A season the plan has refused stays refused: no request is spent on it again.
        if self._club_api_football_season_refused(season):
            return cached_odds
        try:
            fixtures_payload = self._club_api_football_get_json(
                "/fixtures",
                {
                    "league": league_id,
                    "season": season,
                    "date": event_start.date().isoformat(),
                    "timezone": "UTC",
                },
                api_key,
                settings,
                now_utc,
            )
        except ClubApiFootballPlanRefused as refusal:
            self._record_club_api_football_season_refused(season, refusal, now_utc)
            return cached_odds
        fixture_id = SportsDashboard._club_api_football_fixture_id(
            event, fixtures_payload
        )
        odds = {}
        if fixture_id:
            odds_payload = self._club_api_football_get_json(
                "/odds",
                {"fixture": fixture_id, "bet": 1},
                api_key,
                settings,
                now_utc,
            )
            odds = SportsDashboard._club_parse_api_football_odds(odds_payload)

        entries[event_key] = {
            "fetched_at": now_utc.isoformat(),
            "fixture_id": fixture_id,
            "odds": odds,
        }
        if len(entries) > 100:
            entries = dict(
                sorted(
                    entries.items(),
                    key=lambda item: str((item[1] or {}).get("fetched_at") or ""),
                )[-100:]
            )
        self._write_json_file(
            path,
            {
                "version": CLUB_FOOTBALL_API_ODDS_CACHE_VERSION,
                "fetched_at": now_utc.isoformat(),
                "events": entries,
            },
        )
        return odds

    def _attach_club_api_football_odds(
        self,
        selected,
        settings,
        device_config,
        timezone_info,
        now,
    ):
        if not isinstance(selected, Mapping) or not self._bool_setting(
            settings, "clubFootballApiOddsEnabled", True
        ):
            return selected
        api_key = self._api_sports_key(settings, device_config)
        if not api_key:
            return selected

        candidates = [selected.get("focus")] + list(selected.get("rail") or [])
        seen = set()
        for event in candidates:
            if not isinstance(event, dict) or event.get("no_schedule"):
                continue
            identity = event.get("event_key") or id(event)
            if identity in seen:
                continue
            seen.add(identity)
            if SportsDashboard._club_event_has_complete_odds(event):
                continue
            try:
                fallback = self._load_club_api_football_odds_for_event(
                    event,
                    settings,
                    api_key,
                    timezone_info,
                    now,
                )
            except Exception as exc:
                logger.warning(
                    "Club API-Football odds fallback failed for %s: %s",
                    event.get("event_key") or event.get("league_code"),
                    _safe_exception_text(exc),
                )
                continue
            merged = SportsDashboard._club_apply_odds_fallback(event, fallback)
            event.clear()
            event.update(merged)
        return selected

    @staticmethod
    def _club_standings_cache_seconds(events, now):
        if not isinstance(now, datetime):
            return CLUB_FOOTBALL_NORMAL_CACHE_SECONDS
        for event in events or []:
            start = (event or {}).get("start_utc")
            if isinstance(start, datetime) and start.astimezone(now.tzinfo).date() == now.date():
                return 60 * 60
        return CLUB_FOOTBALL_NORMAL_CACHE_SECONDS

    @staticmethod
    def _club_event_selection_priority(event, now):
        status = str((event or {}).get("status") or "").upper()
        confirmed = bool((event or {}).get("provider_status_confirmed"))
        start = (event or {}).get("start_utc")
        if status == "LIVE" and confirmed:
            return 0
        if status == "SCHEDULED" and isinstance(start, datetime):
            if start >= now or start + CLUB_FOOTBALL_DEFAULT_MATCH_WINDOW > now:
                return 1
        if status == "FINAL":
            return 2
        return 3

    @staticmethod
    def _select_club_league_event(events, now):
        if not isinstance(now, datetime):
            return None
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now_utc = now.astimezone(timezone.utc)
        candidates = []
        for raw_event in events or []:
            if not isinstance(raw_event, Mapping):
                continue
            event = dict(raw_event)
            start = event.get("start_utc")
            if isinstance(start, datetime):
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
                start = start.astimezone(timezone.utc)
                event["start_utc"] = start
            status = str(event.get("status") or "").upper()
            inferred = bool(
                status == "SCHEDULED"
                and isinstance(start, datetime)
                and start <= now_utc < start + CLUB_FOOTBALL_DEFAULT_MATCH_WINDOW
            )
            event["inferred_live_window"] = inferred
            priority = ClubFootballMixin._club_event_selection_priority(event, now_utc)
            event["_selection_priority"] = priority
            if isinstance(start, datetime):
                if priority == 0:
                    order_value = abs((start - now_utc).total_seconds())
                elif priority == 1:
                    order_value = abs((start - now_utc).total_seconds())
                elif priority == 2:
                    order_value = abs((start - now_utc).total_seconds())
                else:
                    order_value = abs((start - now_utc).total_seconds())
            else:
                order_value = float("inf")
            event["_selection_order_value"] = order_value
            freshness = ClubFootballMixin._club_event_selection_rank(event)[2]
            candidates.append(
                (
                    priority,
                    order_value,
                    freshness,
                    str(event.get("event_id") or ""),
                    event,
                )
            )
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[:4])
        return candidates[0][4]

    @staticmethod
    def _select_club_football_events(by_league, enabled_leagues, now, rotation_seed):
        rail = []
        focus_candidates = []
        for league_code in enabled_leagues or ():
            league = CLUB_FOOTBALL_LEAGUES.get(league_code, {})
            event = ClubFootballMixin._select_club_league_event(
                (by_league or {}).get(league_code) or [], now
            )
            if event is None:
                event = {
                    "event_id": "",
                    "league_code": league_code,
                    "league_name": league.get("name") or league_code,
                    "status": "NO SCHEDULE",
                    "provider_status_confirmed": False,
                    "inferred_live_window": False,
                    "no_schedule": True,
                    "_selection_priority": 99,
                }
            else:
                event["league_code"] = league_code
                event.setdefault("league_name", league.get("name") or league_code)
                event["no_schedule"] = False
                focus_candidates.append(event)
            rail.append(event)

        if not focus_candidates:
            if len(rail) > 5:
                start_index = int(rotation_seed or 0) % len(rail)
                rail = (rail[start_index:] + rail[:start_index])[:5]
            return {"focus": None, "rail": rail, "priority": "NO SCHEDULE"}

        best_rank = min(
            ClubFootballMixin._club_event_selection_rank(event)
            for event in focus_candidates
        )
        best_priority = best_rank[0]
        equal_priority = [
            event
            for event in focus_candidates
            if ClubFootballMixin._club_event_selection_rank(event) == best_rank
        ]
        focus_index = int(rotation_seed or 0) % len(equal_priority)
        previous_league = getattr(rotation_seed, "previous_league", None)
        if (
            previous_league
            and len(equal_priority) > 1
            and equal_priority[focus_index].get("league_code") == previous_league
        ):
            focus_index = (focus_index + 1) % len(equal_priority)
        focus = equal_priority[focus_index]
        if len(rail) > 5:
            focus_league = str(focus.get("league_code") or "")
            rail = [
                event
                for event in rail
                if str(event.get("league_code") or "") != focus_league
            ][:5]
        priority_labels = {0: "LIVE", 1: "UPCOMING", 2: "FINAL", 3: "OTHER"}
        return {
            "focus": focus,
            "rail": rail,
            "priority": priority_labels.get(best_priority, "OTHER"),
        }

    @staticmethod
    def _club_event_selection_rank(event):
        if not isinstance(event, Mapping):
            return 99, float("inf"), float("inf")
        try:
            priority = int(event.get("_selection_priority", 99))
        except (TypeError, ValueError):
            priority = 99
        try:
            order_value = float(event.get("_selection_order_value", float("inf")))
        except (TypeError, ValueError):
            order_value = float("inf")
        fetched_at = ClubFootballMixin._club_parse_utc(event.get("fetched_at"))
        freshness = -fetched_at.timestamp() if fetched_at is not None else float("inf")
        return priority, order_value, freshness

    @staticmethod
    def _club_football_event_identity(event):
        if not isinstance(event, Mapping):
            return ""
        for key in ("event_key", "event_id", "provider_event_id"):
            value = str(event.get(key) or "").strip()
            if value:
                return value
        return SportsDashboard._club_event_key(
            event.get("league_code"),
            event.get("start_utc"),
            event.get("home_name"),
            event.get("away_name"),
        )

    @staticmethod
    def _club_football_timeline_team_code(event, side):
        aliases = list((event or {}).get(f"{side}_aliases") or [])
        aliases.append((event or {}).get(f"{side}_name"))
        for alias in aliases:
            words = re.findall(r"[A-Za-z0-9]+", str(alias or ""))
            if not words:
                continue
            if len(words) == 1:
                return words[0][:3].upper()
            return "".join(word[0] for word in words)[:3].upper()
        localized = str((event or {}).get(f"{side}_name_zh") or "").strip()
        return localized[:2] or "TBD"

    @staticmethod
    def _club_football_local_team_logo_key(event, side):
        league_code = str((event or {}).get("league_code") or "").upper()
        aliases = list((event or {}).get(f"{side}_aliases") or [])
        aliases.append((event or {}).get(f"{side}_name"))
        for alias in aliases:
            normalized = SportsDashboard._club_team_match_key(alias)
            if not normalized:
                continue
            key = CLUB_FOOTBALL_LOCAL_TEAM_LOGO_KEYS.get(
                (league_code, f"name:{normalized}")
            )
            if key:
                return key
        return ""

    @staticmethod
    def _club_football_worldcup_event(event, timezone_info):
        if not isinstance(event, Mapping):
            return None
        start = event.get("start_utc")
        if not isinstance(start, datetime):
            return None
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        if timezone_info is not None:
            start = start.astimezone(timezone_info)

        league_code = str(event.get("league_code") or "").upper()
        league = CLUB_FOOTBALL_LEAGUES.get(league_code, {})
        league_name = str(event.get("league_name") or league.get("name") or league_code)
        matchday = event.get("matchday")
        context_parts = []
        if matchday not in (None, ""):
            context_parts.append(f"第{matchday}轮")
        context_parts.extend(
            value
            for value in (
                str(event.get("broadcast") or "").strip(),
                str(event.get("venue") or "").strip(),
            )
            if value
        )
        # The device's bold YaHei font lacks the middle-dot separator.
        block = " | ".join(context_parts) or league_name

        status = str(event.get("status") or "").upper()
        provider_status_delayed = bool(event.get("provider_status_delayed"))
        current_status_pending = bool(
            event.get("inferred_live_window") or provider_status_delayed
        )
        show_score = status in {"LIVE", "FINAL"}
        home_score = event.get("home_score") if show_score else None
        away_score = event.get("away_score") if show_score else None
        if provider_status_delayed:
            state = "TIMED"
            status_label = "DELAYED"
        elif status == "LIVE":
            state = "IN_PLAY"
            status_label = str(event.get("display_clock") or "LIVE").strip()
        elif status == "FINAL":
            state = "FINISHED"
            status_label = "FT"
        elif current_status_pending:
            state = "TIMED"
            status_label = "赛况待确认"
        else:
            state = "TIMED"
            status_label = start.strftime("%H:%M")

        home_name = str(event.get("home_name_zh") or "").strip()
        away_name = str(event.get("away_name_zh") or "").strip()
        if not home_name:
            home_name = SportsDashboard._club_team_zh_name(
                league_code,
                event.get("home_name"),
                team_id=event.get("home_team_id"),
            )
        if not away_name:
            away_name = SportsDashboard._club_team_zh_name(
                league_code,
                event.get("away_name"),
                team_id=event.get("away_team_id"),
            )

        adapted = {
            "event_id": SportsDashboard._club_football_event_identity(event),
            "league_code": league_code,
            "league_name": league_name,
            "start": start,
            "state": state,
            "status": status_label,
            "elapsed": str(event.get("display_clock") or "").strip(),
            "team_a": home_name or "待定球队",
            "team_b": away_name or "待定球队",
            "team_a_tla": SportsDashboard._club_football_timeline_team_code(
                event, "home"
            ),
            "team_b_tla": SportsDashboard._club_football_timeline_team_code(
                event, "away"
            ),
            "team_a_source_name": str(event.get("home_name") or ""),
            "team_b_source_name": str(event.get("away_name") or ""),
            "team_a_logo": str(event.get("home_logo_url") or "").strip(),
            "team_b_logo": str(event.get("away_logo_url") or "").strip(),
            "team_a_local_logo_key": (
                SportsDashboard._club_football_local_team_logo_key(event, "home")
            ),
            "team_b_local_logo_key": (
                SportsDashboard._club_football_local_team_logo_key(event, "away")
            ),
            "team_a_flag": str(event.get("home_logo_url") or "").strip(),
            "team_b_flag": str(event.get("away_logo_url") or "").strip(),
            "wins_a": home_score,
            "wins_b": away_score,
            "block": block,
            "provider": str(event.get("provider") or ""),
            "score_source": str(event.get("provider") or ""),
            "provider_status_confirmed": bool(
                event.get("provider_status_confirmed") or status == "FINAL"
            ),
            "provider_status_delayed": provider_status_delayed,
            "current_status_pending": current_status_pending,
            "score_confirmed": bool(
                show_score and home_score is not None and away_score is not None
            ),
            "broadcast": str(event.get("broadcast") or "").strip(),
            "venue": str(event.get("venue") or "").strip(),
            "fetched_at": event.get("fetched_at"),
            "league_logo_url": str(event.get("league_logo_url") or "").strip(),
            "season": str(start.year),
        }
        details = event.get("match_details") if isinstance(event.get("match_details"), Mapping) else {}
        for key, values in details.items():
            if key in ("form", "possession") and isinstance(values, Mapping):
                for side, target in (("home", "a"), ("away", "b")):
                    if values.get(side) is not None:
                        adapted[f"{key}_{target}"] = values[side]
            elif key in ("goals", "cards") and isinstance(values, list) and show_score:
                adapted[key] = [{**item, "side": "a" if item.get("side") == "home" else "b"}
                                for item in values if isinstance(item, Mapping) and item.get("side") in ("home", "away")]
        for side, target in (("home", "a"), ("away", "b")):
            if isinstance(event.get(f"{side}_table"), Mapping):
                adapted[f"table_{target}"] = dict(event[f"{side}_table"])
        if SportsDashboard._club_event_has_complete_odds(event):
            adapted["odds"] = {
                "team_a": f"{float(event['odds_home_decimal']):.2f}",
                "draw": f"{float(event['odds_draw_decimal']):.2f}",
                "team_b": f"{float(event['odds_away_decimal']):.2f}",
            }
        return adapted

    @staticmethod
    def _club_football_source_allows_live(source_state):
        state = str(source_state or "").strip().upper()
        return "STALE" not in state and "UNAVAILABLE" not in state

    @staticmethod
    def _club_football_event_is_current_live(event, now, source_state=""):
        if not isinstance(event, Mapping):
            return False
        if str(event.get("status") or "").upper() != "LIVE":
            return False
        if not bool(event.get("provider_status_confirmed")):
            return False
        if not SportsDashboard._club_football_source_allows_live(source_state):
            return False
        fetched_at = SportsDashboard._parse_cached_utc(event.get("fetched_at"))
        if fetched_at is None:
            return True
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        age = current.astimezone(timezone.utc) - fetched_at.astimezone(timezone.utc)
        return -timedelta(minutes=1) <= age <= CLUB_FOOTBALL_LIVE_CONFIRMATION_MAX_AGE

    @staticmethod
    def _select_club_football_timeline_league_event(
        events,
        now,
        *,
        source_state="",
    ):
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        now_utc = current.astimezone(timezone.utc)
        candidates = []
        for raw_event in events or []:
            if not isinstance(raw_event, Mapping):
                continue
            event = dict(raw_event)
            start = event.get("start_utc")
            if isinstance(start, datetime):
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
                start = start.astimezone(timezone.utc)
                event["start_utc"] = start
            status = str(event.get("status") or "").upper()
            inferred_live_window = bool(
                status == "SCHEDULED"
                and isinstance(start, datetime)
                and start <= now_utc < start + CLUB_FOOTBALL_DEFAULT_MATCH_WINDOW
            )
            if SportsDashboard._club_football_event_is_current_live(
                event, now_utc, source_state
            ):
                priority = 0
                order_value = (
                    abs((start - now_utc).total_seconds())
                    if isinstance(start, datetime)
                    else 0
                )
            elif (
                status == "SCHEDULED"
                and isinstance(start, datetime)
                and (inferred_live_window or start >= now_utc)
            ):
                priority = 1
                order_value = abs((start - now_utc).total_seconds())
            elif status == "FINAL" and isinstance(start, datetime):
                priority = 2
                order_value = abs((start - now_utc).total_seconds())
            else:
                continue
            event["_selection_priority"] = priority
            event["_selection_order_value"] = order_value
            event["inferred_live_window"] = inferred_live_window
            event["no_schedule"] = False
            candidates.append(
                (
                    priority,
                    order_value,
                    SportsDashboard._club_event_selection_rank(event)[2],
                    SportsDashboard._club_football_event_identity(event),
                    event,
                )
            )
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[:4])
        return candidates[0][4]

    @staticmethod
    def _club_timeline_focus_points(event, now, recent_shown=()):
        """Within one status, how soon (or how recently) the match is, less a
        penalty for a league the panel showed at its last display."""
        state = {0: "live", 1: "scheduled", 2: "final"}.get(event.get("_selection_priority"), "")
        start = event.get("start_utc")
        points = event_ranking.state_points(state, start, now) if state else 0.0
        return points - event_ranking.fairness_penalty(str(event.get("league_code") or ""), recent_shown)

    @staticmethod
    def _select_club_football_timeline_events(
        by_league,
        enabled_leagues,
        now,
        rotation_seed,
        *,
        source_state="",
        recent_shown=(),
    ):
        candidates = []
        league_events = []
        for league_code in enabled_leagues or ():
            league = CLUB_FOOTBALL_LEAGUES.get(league_code, {})
            event = SportsDashboard._select_club_football_timeline_league_event(
                (by_league or {}).get(league_code) or [],
                now,
                source_state=source_state,
            )
            if event is None:
                league_events.append(
                    {
                        "event_id": "",
                        "league_code": league_code,
                        "league_name": league.get("name") or league_code,
                        "status": "NO SCHEDULE",
                        "provider_status_confirmed": False,
                        "inferred_live_window": False,
                        "no_schedule": True,
                        "_selection_priority": 99,
                    }
                )
                continue
            event["league_code"] = league_code
            event.setdefault(
                "league_name",
                league.get("name") or league_code,
            )
            league_events.append(event)
            candidates.append(event)
        if not candidates:
            if len(league_events) > 5:
                start_index = int(rotation_seed or 0) % len(league_events)
                league_events = (
                    league_events[start_index:] + league_events[:start_index]
                )[:5]
            return {
                "focus": None,
                "rail": league_events,
                "priority": "NO SCHEDULE",
            }

        # Live, then upcoming, then results; within that status the nearest
        # match, unless its league was on the panel at the last display.
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)

        def focus_key(event):
            rank = SportsDashboard._club_event_selection_rank(event)
            points = SportsDashboard._club_timeline_focus_points(event, current, recent_shown)
            return rank[0], -round(points, 6), rank[1:]

        best_key = min(focus_key(event) for event in candidates)
        eligible = [event for event in candidates if focus_key(event) == best_key]
        focus_index = int(rotation_seed or 0) % len(eligible)
        previous_league = getattr(rotation_seed, "previous_league", None)
        if (
            previous_league
            and len(eligible) > 1
            and eligible[focus_index].get("league_code") == previous_league
        ):
            focus_index = (focus_index + 1) % len(eligible)
        focus = eligible[focus_index]
        focus_league = str(focus.get("league_code") or "")
        rail = [
            event
            for event in league_events
            if str(event.get("league_code") or "") != focus_league
        ][:5]
        priority_labels = {0: "LIVE", 1: "UPCOMING", 2: "FINAL"}
        return {
            "focus": focus,
            "rail": rail,
            "priority": priority_labels.get(
                focus.get("_selection_priority"), "OTHER"
            ),
        }

    @staticmethod
    def _build_club_football_event_sections(
        by_league,
        selected,
        enabled_leagues,
        now,
        timezone_info,
        *,
        visible_matches=DEFAULT_WORLD_CUP_VISIBLE_MATCHES,
        source_state="",
    ):
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        now_utc = current.astimezone(timezone.utc)
        focus = (selected or {}).get("focus") if isinstance(selected, Mapping) else None
        focus = focus if isinstance(focus, Mapping) else None
        focus_league = str((focus or {}).get("league_code") or "").upper()
        if focus_league not in tuple(enabled_leagues or ()):
            focus_league = ""

        focus_identity = SportsDashboard._club_football_event_identity(focus)
        source_events = []
        for raw_event in (by_league or {}).get(focus_league) or []:
            if not isinstance(raw_event, Mapping):
                continue
            if (
                focus_identity
                and SportsDashboard._club_football_event_identity(raw_event)
                == focus_identity
            ):
                source_events.append(focus)
            else:
                source_events.append(raw_event)

        adapted_events = []
        seen = set()
        for raw_event in source_events:
            adapted = SportsDashboard._club_football_worldcup_event(
                raw_event, timezone_info
            )
            if adapted is None:
                continue
            identity = adapted.get("event_id")
            if identity in seen:
                continue
            seen.add(identity)
            adapted_events.append((raw_event, adapted))

        live = sorted(
            [
                adapted
                for raw_event, adapted in adapted_events
                if SportsDashboard._club_football_event_is_current_live(
                    raw_event, now_utc, source_state
                )
            ],
            key=lambda event: event["start"],
            reverse=True,
        )
        upcoming = sorted(
            [
                adapted
                for raw_event, adapted in adapted_events
                if str(raw_event.get("status") or "").upper() == "SCHEDULED"
                and raw_event.get("start_utc") is not None
                and (
                    bool(raw_event.get("inferred_live_window"))
                    or (
                        raw_event["start_utc"].replace(tzinfo=timezone.utc)
                        if raw_event["start_utc"].tzinfo is None
                        else raw_event["start_utc"].astimezone(timezone.utc)
                    )
                    >= now_utc
                )
            ],
            key=lambda event: event["start"],
        )
        recent = sorted(
            [
                adapted
                for raw_event, adapted in adapted_events
                if str(raw_event.get("status") or "").upper() == "FINAL"
            ],
            key=lambda event: event["start"],
            reverse=True,
        )

        focus_adapted = next(
            (
                adapted
                for _raw_event, adapted in adapted_events
                if adapted.get("event_id") == focus_identity
            ),
            None,
        )
        visible_candidates = live + upcoming + recent
        main = (
            focus_adapted
            if focus_adapted in visible_candidates
            else (live[0] if live else (upcoming[0] if upcoming else (recent[0] if recent else None)))
        )
        main_is_recent = any(main is event for event in recent)
        visible = max(
            1,
            min(
                WORLD_CUP_VISIBLE_MATCH_LIMIT,
                int(visible_matches or DEFAULT_WORLD_CUP_VISIBLE_MATCHES),
            ),
        )
        league = CLUB_FOOTBALL_LEAGUES.get(focus_league, {})
        league_name = str(league.get("name") or "俱乐部联赛")
        logo_url = next(
            (
                str(event.get("league_logo_url") or "")
                for _raw, event in adapted_events
                if str(event.get("league_logo_url") or "")
            ),
            "",
        )
        return {
            "live": live,
            "upcoming": upcoming,
            "recent": recent,
            "main": main,
            "focus": focus,
            "rail": list((selected or {}).get("rail") or [])
            if isinstance(selected, Mapping)
            else [],
            "visible_matches": visible,
            "season": str(current.year),
            "_source_timezone_info": timezone_info,
            "presentation": {
                "competition": "club",
                "title": league_name,
                "league_code": focus_league,
                "league_logo_url": logo_url,
                "team_asset_kind": "logo",
                "empty_schedule_text": "暂无俱乐部联赛赛程",
                "upcoming_empty_text": "暂无后续赛程",
                "recent_empty_text": (
                    "暂无更多赛果" if main_is_recent else "暂无近期赛果"
                ),
                "show_worldcup_banner": False,
                "show_five_leagues_filler": False,
                "show_worldcup_pitch_art": False,
                "show_recent_empty_state": True,
                "upcoming_max_rows": 2,
                "upcoming_row_gap": 0,
                # The club crests stand large, rising beside the kick-off time.
                "show_gap_art": True,
                "main_team_logo_scale": 1.5,
                "main_team_logo_top": 42,
                "main_team_name_max_size": 14,
                "main_team_name_min_size": 7,
                "main_team_points_offset": 11,
                "main_team_odds_offset": 6,
                "main_status_include_score": False,
            },
        }

    def _club_football_rotation_state_path(self):
        return self._sports_dashboard_cache_dir() / "club_football_rotation_state.json"

    def _club_football_rotation_seed(self, now):
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current_utc = current.astimezone(timezone.utc)
        base_seed = int(current_utc.timestamp() // CLUB_FOOTBALL_MATCHDAY_CACHE_SECONDS)
        previous_league = None
        try:
            state = self._read_json_file(self._club_football_rotation_state_path())
        except (OSError, ValueError, TypeError):
            state = {}
        if isinstance(state, Mapping) and state.get("version") == CLUB_FOOTBALL_ROTATION_STATE_VERSION:
            candidate = str(state.get("last_focus_league") or "").upper()
            if candidate in CLUB_FOOTBALL_LEAGUES:
                previous_league = candidate
        return _ClubFootballRotationSeed(base_seed, previous_league)

    def _write_club_football_rotation_state(self, selected, now):
        focus = (selected or {}).get("focus") if isinstance(selected, Mapping) else None
        league_code = str((focus or {}).get("league_code") or "").upper()
        if league_code not in CLUB_FOOTBALL_LEAGUES:
            return
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        self._write_json_file(
            self._club_football_rotation_state_path(),
            {
                "version": CLUB_FOOTBALL_ROTATION_STATE_VERSION,
                "last_focus_league": league_code,
                "updated_at": current.astimezone(timezone.utc).isoformat(),
            },
        )

    @staticmethod
    def _club_football_live_activity(selected, now, source_state=""):
        if not isinstance(selected, Mapping) or not isinstance(now, datetime):
            return None, []
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now_utc = now.astimezone(timezone.utc)
        events = []
        seen = set()
        for event in list(selected.get("rail") or []) + [selected.get("focus")]:
            if not isinstance(event, Mapping) or event.get("no_schedule"):
                continue
            identity = event.get("event_id") or id(event)
            if identity in seen:
                continue
            seen.add(identity)
            start = event.get("start_utc")
            if isinstance(start, datetime):
                if start.tzinfo is None:
                    start = start.replace(tzinfo=timezone.utc)
                start = start.astimezone(timezone.utc)
            status = str(event.get("status") or "").upper()
            confirmed_live = SportsDashboard._club_football_event_is_current_live(
                event,
                now_utc,
                source_state,
            )
            if not isinstance(start, datetime) and not confirmed_live:
                continue
            event_end = (
                start + CLUB_FOOTBALL_DEFAULT_MATCH_WINDOW
                if isinstance(start, datetime)
                else now_utc + CLUB_FOOTBALL_LIVE_CACHE_SECONDS * timedelta(seconds=1)
            )
            if confirmed_live and event_end <= now_utc:
                event_end = now_utc + timedelta(seconds=CLUB_FOOTBALL_LIVE_CACHE_SECONDS)
            events.append(
                {
                    "league_code": str(event.get("league_code") or ""),
                    "start": start,
                    "end": event_end,
                    "confirmed_live": confirmed_live,
                    "scheduled": status == "SCHEDULED",
                }
            )

        refresh_until = None
        active_leagues = []
        for item in events:
            start = item["start"]
            starts_activity = item["confirmed_live"] or (
                item["scheduled"]
                and isinstance(start, datetime)
                and start - CLUB_FOOTBALL_PREGAME_WINDOW <= now_utc < item["end"]
            )
            if not starts_activity:
                continue
            if refresh_until is None or item["end"] > refresh_until:
                refresh_until = item["end"]
            if item["league_code"] and item["league_code"] not in active_leagues:
                active_leagues.append(item["league_code"])

        if refresh_until is None:
            return None, []

        changed = True
        while changed:
            changed = False
            for item in events:
                start = item["start"]
                if not isinstance(start, datetime):
                    continue
                if start - CLUB_FOOTBALL_PREGAME_WINDOW <= refresh_until and item["end"] > refresh_until:
                    refresh_until = item["end"]
                    changed = True
                    if item["league_code"] and item["league_code"] not in active_leagues:
                        active_leagues.append(item["league_code"])
        return refresh_until, active_leagues

    @staticmethod
    def _club_football_live_refresh_until(selected, now):
        return ClubFootballMixin._club_football_live_activity(selected, now)[0]

    def _club_football_live_state_path(self):
        return self._sports_dashboard_cache_dir() / "club_football_live_state.json"

    def _write_club_football_live_state(self, selected, now, source_state, fetched_at):
        current = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current_utc = current.astimezone(timezone.utc)
        live_until, active_leagues = self._club_football_live_activity(
            selected,
            current_utc,
            source_state,
        )
        focus = (selected or {}).get("focus") if isinstance(selected, Mapping) else None
        focus = focus if isinstance(focus, Mapping) else {}
        start = focus.get("start_utc")
        if isinstance(start, datetime):
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            start = start.astimezone(timezone.utc).isoformat()
        selected_event = {
            "event_id": focus.get("event_id") or "",
            "league_code": focus.get("league_code") or "",
            "home_name": focus.get("home_name") or "",
            "away_name": focus.get("away_name") or "",
            "home_score": focus.get("home_score"),
            "away_score": focus.get("away_score"),
            "status": focus.get("status") or "",
            "start_utc": start,
            "provider_status_confirmed": bool(focus.get("provider_status_confirmed")),
            "inferred_live_window": bool(focus.get("inferred_live_window")),
        }
        payload = {
            "version": CLUB_FOOTBALL_LIVE_STATE_VERSION,
            "updated_at": current_utc.isoformat(),
            "source_state": str(source_state or ""),
            "has_live": isinstance(live_until, datetime) and current_utc <= live_until,
            "live_until": live_until.astimezone(timezone.utc).isoformat()
            if isinstance(live_until, datetime)
            else None,
            "active_leagues": active_leagues,
            "selected_event": selected_event,
            "provider": str(focus.get("provider") or ""),
            "fetched_at": fetched_at,
            "freshness": {
                "source_state": str(source_state or ""),
                "fetched_at": fetched_at,
            },
        }
        try:
            self._write_json_file(self._club_football_live_state_path(), payload)
            self._write_club_football_rotation_state(selected, current_utc)
        except OSError as exc:
            logger.warning("Failed to write club football live refresh state: %s", exc)
