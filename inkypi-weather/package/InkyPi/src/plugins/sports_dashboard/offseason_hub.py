from runtime.refresh_contracts import TaskCancelled

from .common import *
from .espn_date_range import fetch_scoreboard
from .espn_status import called_off
from .nba import ESPN_POSTSEASON, ESPN_PRESEASON
from . import hockey
from .common import _ACTIVE_COLORS, _safe_exception_text, _normalize_country_alias

SportsDashboard = None
# AccuWeather's condition numbers (ESPN's weather.conditionId) in short Chinese, night icons alike.
FOOTBALL_WEATHER_CONDITIONS = {
    **dict.fromkeys(("1", "2", "33", "34"), "晴"), **dict.fromkeys(("3", "4", "35", "36"), "晴间多云"),
    **dict.fromkeys(("5", "37"), "霾"), **dict.fromkeys(("6", "7", "38"), "多云"), "8": "阴", "11": "雾",
    **dict.fromkeys(("12", "13", "14", "39", "40"), "阵雨"), **dict.fromkeys(("15", "16", "17", "41", "42"), "雷雨"),
    "18": "雨", **dict.fromkeys(("19", "20", "21", "43"), "小雪"), **dict.fromkeys(("22", "23", "44"), "雪"),
    "24": "结冰", **dict.fromkeys(("25", "29"), "雨夹雪"), "26": "冻雨", "30": "炎热", "31": "严寒", "32": "大风",
}

# One people request adds the probable starters' throwing hand and season/postseason lines.
MLB_PITCHER_HYDRATE = "stats(group=[pitching],type=[season],gameType=[R,P])"
MLB_PITCHER_GAMES = 3

# A feed that fails is asked again after a quarter of an hour, and its last good answer stays on the
# page meanwhile; one still failing after three hours goes, and waits for the ordinary refresh. When
# all fail together (no network), none is asked for that quarter of an hour, a live game's page included.
HUB_FAILURE_RETRY_SECONDS = 15 * 60
HUB_FAILURE_WINDOW = timedelta(hours=3)
# (words of ESPN's headline, the label of that round), the first match wins.
FOOTBALL_POSTSEASON_LABELS = {
    "NFL": (("WILD CARD", "WILD CARD"), ("DIVISIONAL", "DIVISIONAL"), ("AFC CHAMPIONSHIP", "AFC CHAMPIONSHIP"),
            ("NFC CHAMPIONSHIP", "NFC CHAMPIONSHIP"), ("SUPER BOWL", "SUPER BOWL"), ("PRO BOWL", "PRO BOWL")),
    "NCAA": ((r"\bFCS\b", "FCS POSTSEASON"), ("NATIONAL CHAMPIONSHIP", "NATIONAL CHAMPIONSHIP"), ("PLAYOFF", "PLAYOFF"),
             ("BOWL", "BOWL SEASON")),
}
# What a league's payload brings along from a second request.
HUB_COMPANION_PAYLOADS = {"mlb": "mlb_pitchers", "wnba": "wnba_series"}


class OffseasonHubMixin:
    def _load_offseason_hub(self, settings, timezone_info, now):
        try:
            payload, source_state, _fetched_at = self._load_offseason_hub_payload(settings, timezone_info, now)
            parsed = self._parse_offseason_hub_payload(payload, timezone_info, now)
            selected = self._select_offseason_hub(parsed, now)
            if self._offseason_hub_has_displayable_card(selected):
                return selected, source_state
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("Offseason hub fetch failed: %s", exc)
        parsed = self._fallback_offseason_hub_data(timezone_info, now)
        return self._select_offseason_hub(parsed, now), "HUB FALLBACK"

    @staticmethod
    def _offseason_hub_has_displayable_card(selected):
        for card in (selected or {}).get("cards") or []:
            if (card or {}).get("main") or str((card or {}).get("status") or "").upper() != "BREAK":
                return True
        return False

    def _load_offseason_hub_payload(self, settings, timezone_info, now):
        now_utc = datetime.now(timezone.utc)
        cache_path = self._offseason_hub_cache_path()
        cache_key = self._offseason_hub_cache_key(settings, timezone_info, now_utc)
        cache_only = self._provider_cache_only(settings)
        force_refresh = self._force_refresh_requested(settings) and not cache_only
        low_memory = self._bool_setting(settings, "_inkypi_sports_low_memory", False)
        cache = {} if low_memory and force_refresh else self._read_json_file(cache_path)
        has_compatible_cache = cache.get("cache_key") == cache_key and isinstance(cache.get("payloads"), dict)
        if (
            has_compatible_cache
            and not force_refresh
            and self._offseason_hub_cache_is_fresh(cache, settings, timezone_info, now, now_utc)
        ):
            return cache, "HUB CACHE", cache.get("fetched_at")
        if cache_only:
            if has_compatible_cache:
                return cache, "HUB STALE", cache.get("fetched_at")
            return {}, "HUB NO DATA", None

        if not force_refresh and (
            self._offseason_hub_calls_left(settings, now_utc) <= 0 or self._offseason_hub_just_failed(now_utc)
        ):
            if has_compatible_cache:
                return cache, "HUB STALE", cache.get("fetched_at")
            return {}, "HUB LIMIT", None

        # A routine live update needs the old scoreboards to assess freshness,
        # but can leave them on disk while assembling their replacements.
        if low_memory:
            cache = None
        try:
            payload = self._fetch_offseason_hub_payload(settings, timezone_info, cache_key, now_utc)
        except TaskCancelled:
            raise
        except Exception:
            if low_memory and (force_refresh or has_compatible_cache):
                cache = self._read_json_file(cache_path)
                has_compatible_cache = cache.get("cache_key") == cache_key and isinstance(
                    cache.get("payloads"), dict
                )
            if has_compatible_cache:
                return cache, "HUB STALE", cache.get("fetched_at")
            raise

        if payload.get("errors"):
            self._keep_failed_hub_sources(payload, self._read_json_file(cache_path), now_utc)
        try:
            self._write_json_file(cache_path, payload)
        except OSError as exc:
            logger.warning("Failed to write offseason hub cache: %s", exc)
        return payload, "HUB LIVE", payload.get("fetched_at")

    @staticmethod
    def _keep_failed_hub_sources(payload, previous, now_utc):
        """Log each feed that failed and give it back what the ``previous`` cache holds for it."""
        since = previous.get("failing_since") if isinstance(previous.get("failing_since"), Mapping) else {}
        payload["failing_since"] = {key: since.get(key) or now_utc.isoformat() for key in payload["errors"]}
        same_window = previous.get("cache_key") == payload.get("cache_key")
        kept = previous.get("payloads") if same_window and isinstance(previous.get("payloads"), Mapping) else {}
        for key, error in payload["errors"].items():
            logger.warning("Offseason hub source failed. | source: %s | error: %s", key, error)
            if not kept.get(key) or not SportsDashboard._hub_failure_is_recent(payload, key, now_utc):
                continue
            # Some of the hockey board's days may have answered: they come first.
            payload["payloads"][key] = (hockey.merge_scoreboards([payload["payloads"].get(key), kept[key]])
                                        if key == "nhl" else kept[key])
            companion = HUB_COMPANION_PAYLOADS.get(key)
            if kept.get(companion):
                payload["payloads"].setdefault(companion, kept[companion])

    @staticmethod
    def _hub_failure_is_recent(payload, key, now_utc):
        since = SportsDashboard._parse_cached_utc((payload.get("failing_since") or {}).get(key))
        return since is not None and now_utc - since < HUB_FAILURE_WINDOW

    def _fetch_offseason_hub_payload(self, settings, timezone_info, cache_key, now_utc):
        local_date = now_utc.astimezone(timezone_info).date()
        lookback = self._int_setting(settings, "offseasonHubLookbackDays", DEFAULT_OFFSEASON_HUB_LOOKBACK_DAYS, 0, 7)
        lookahead = self._int_setting(settings, "offseasonHubLookaheadDays", DEFAULT_OFFSEASON_HUB_LOOKAHEAD_DAYS, 1, 14)
        start_date = local_date - timedelta(days=lookback)
        end_date = local_date + timedelta(days=lookahead)
        session = get_http_session()
        payloads = {}
        errors = {}
        endpoints = (
            (
                "mlb",
                self._mlb_scoreboard_url(settings),
                {
                    "sportId": "1",
                    "startDate": start_date.isoformat(),
                    "endDate": end_date.isoformat(),
                    "hydrate": "team,linescore,probablePitcher,decisions,seriesStatus,broadcasts(all)",
                },
            ),
            (
                "wnba",
                self._wnba_scoreboard_url(settings),
                {
                    "dates": f"{start_date.strftime('%Y%m%d')}-{end_date.strftime('%Y%m%d')}",
                    "limit": "100",
                },
            ),
            ("pga", self._pga_scoreboard_url(settings), {}),
            (
                "nfl",
                self._nfl_scoreboard_url(settings),
                {
                    "dates": f"{start_date.strftime('%Y%m%d')}-{end_date.strftime('%Y%m%d')}",
                    "limit": "100",
                },
            ),
            (
                "ncaa",
                self._ncaa_scoreboard_url(settings),
                {
                    "dates": f"{start_date.strftime('%Y%m%d')}-{end_date.strftime('%Y%m%d')}",
                    "limit": "100",
                },
            ),
        )
        try:
            for key, url, params in endpoints:
                try:
                    payloads[key] = fetch_scoreboard(session, url, params)
                except TaskCancelled:
                    raise
                except Exception as exc:
                    errors[key] = _safe_exception_text(exc)
                    payloads[key] = {}
            # The scoreboard window holds only the next few days; a playoff series' earlier
            # games come from one game summary, kept compact.
            event_id = SportsDashboard._wnba_series_event_id(payloads.get("wnba"))
            if event_id:
                try:
                    summary_url = self._wnba_scoreboard_url(settings).rsplit("/scoreboard", 1)[0] + "/summary"
                    series = SportsDashboard._compact_wnba_series(
                        fetch_scoreboard(session, summary_url, {"event": event_id}), event_id)
                    if series:
                        payloads["wnba_series"] = series
                except TaskCancelled:
                    raise
                except Exception as exc:
                    errors["wnba_series"] = _safe_exception_text(exc)
            # ESPN's hockey board answers one day at a time: the days around today, merged.
            boards = []
            for day in hockey.scoreboard_days(local_date):
                try:
                    boards.append(fetch_scoreboard(session, hockey.scoreboard_url(settings), {"dates": day, "limit": "100"}))
                except TaskCancelled:
                    raise
                except Exception as exc:
                    errors["nhl"] = _safe_exception_text(exc)
            payloads["nhl"] = hockey.merge_scoreboards(boards)
            pitchers = SportsDashboard._mlb_probable_ids(payloads.get("mlb"))
            if pitchers:
                try:
                    people_url = self._mlb_scoreboard_url(settings).rsplit("/schedule", 1)[0] + "/people"
                    compact = SportsDashboard._compact_mlb_pitchers(fetch_scoreboard(
                        session, people_url, {"personIds": ",".join(pitchers), "hydrate": MLB_PITCHER_HYDRATE}))
                    if compact:
                        payloads["mlb_pitchers"] = compact
                except TaskCancelled:
                    raise
                except Exception as exc:
                    errors["mlb_pitchers"] = _safe_exception_text(exc)
        finally:
            self._record_offseason_hub_call(settings, now_utc)
        if not boards and all(key in errors for key, _url, _params in endpoints):
            self._record_offseason_hub_call(settings, now_utc, failed=True)
            raise RuntimeError(f"every source failed ({next(iter(errors.values()))})")
        return {
            "version": OFFSEASON_HUB_STATE_VERSION,
            "cache_key": cache_key,
            "fetched_at": now_utc.isoformat(),
            "range_start": start_date.isoformat(),
            "range_end": end_date.isoformat(),
            "payloads": payloads,
            "errors": errors,
        }

    def _offseason_hub_cache_is_fresh(self, cache, settings, timezone_info, now, now_utc):
        cache_hours = self._int_setting(settings, "offseasonHubCacheHours", DEFAULT_OFFSEASON_HUB_CACHE_HOURS, 1, 12)
        if not self._worldcup_cache_is_fresh(cache, cache_hours, now_utc):
            return False
        if any(self._hub_failure_is_recent(cache, key, now_utc) for key in cache.get("failing_since") or {}):
            if not self._cache_is_fresh_seconds(cache, HUB_FAILURE_RETRY_SECONDS, now_utc):
                return False
        try:
            parsed = self._parse_offseason_hub_payload(cache, timezone_info, now)
            selected = self._select_offseason_hub(parsed, now)
        except Exception as exc:
            logger.debug("Offseason hub cache live candidate parse failed: %s", exc)
            return True
        if str(((selected.get("primary") or {}).get("status") or "")).upper() == "LIVE":
            return self._cache_is_fresh_seconds(cache, self._offseason_hub_live_refresh_seconds(settings), now_utc)
        # A game past its start that the cache still lists as scheduled has
        # probably gone live: refresh at the live cadence to catch it.
        if SportsDashboard._offseason_hub_has_started_game(selected, now):
            return self._cache_is_fresh_seconds(cache, self._offseason_hub_live_refresh_seconds(settings), now_utc)
        return True

    @staticmethod
    def _offseason_hub_has_started_game(selected, now):
        for card in (selected or {}).get("cards") or []:
            if str(card.get("sport") or "").upper() == "PGA":
                continue
            for event in card.get("events") or []:
                start = event.get("start")
                if (
                    SportsDashboard._hub_event_state(event) == "scheduled"
                    and isinstance(start, datetime)
                    and start <= now <= start + OFFSEASON_HUB_START_DETECTION_WINDOW
                ):
                    return True
        return False

    def _offseason_hub_cache_key(self, settings, timezone_info, now_utc):
        local_date = now_utc.astimezone(timezone_info).date()
        lookback = self._int_setting(settings, "offseasonHubLookbackDays", DEFAULT_OFFSEASON_HUB_LOOKBACK_DAYS, 0, 7)
        lookahead = self._int_setting(settings, "offseasonHubLookaheadDays", DEFAULT_OFFSEASON_HUB_LOOKAHEAD_DAYS, 1, 14)
        return "|".join(
            [
                OFFSEASON_HUB_STATE_VERSION,
                self._mlb_scoreboard_url(settings),
                self._wnba_scoreboard_url(settings),
                self._pga_scoreboard_url(settings),
                self._nfl_scoreboard_url(settings),
                self._ncaa_scoreboard_url(settings),
                (local_date - timedelta(days=lookback)).isoformat(),
                (local_date + timedelta(days=lookahead)).isoformat(),
                getattr(timezone_info, "key", DEFAULT_TIMEZONE),
            ]
        )

    @staticmethod
    def _mlb_scoreboard_url(settings):
        value = str((settings or {}).get("mlbScoreboardUrl") or DEFAULT_MLB_SCOREBOARD_URL).strip()
        return value or DEFAULT_MLB_SCOREBOARD_URL

    @staticmethod
    def _pga_scoreboard_url(settings):
        value = str((settings or {}).get("pgaScoreboardUrl") or DEFAULT_PGA_SCOREBOARD_URL).strip()
        return normalize_espn_site_api_url(value or DEFAULT_PGA_SCOREBOARD_URL)

    @staticmethod
    def _nfl_scoreboard_url(settings):
        value = str((settings or {}).get("nflScoreboardUrl") or DEFAULT_NFL_SCOREBOARD_URL).strip()
        return normalize_espn_site_api_url(value or DEFAULT_NFL_SCOREBOARD_URL)

    @staticmethod
    def _nhl_scoreboard_url(settings):
        return normalize_espn_site_api_url(hockey.scoreboard_url(settings))

    @staticmethod
    def _ncaa_scoreboard_url(settings):
        value = str((settings or {}).get("ncaaScoreboardUrl") or DEFAULT_NCAA_SCOREBOARD_URL).strip()
        return normalize_espn_site_api_url(value or DEFAULT_NCAA_SCOREBOARD_URL)

    def _offseason_hub_cache_path(self):
        return self._sports_dashboard_cache_dir() / "offseason_hub.json"

    def _offseason_hub_state_path(self):
        return self._sports_dashboard_cache_dir() / "offseason_hub_state.json"

    def _offseason_hub_live_state_path(self):
        return self._sports_dashboard_cache_dir() / "offseason_hub_live.json"

    def _offseason_hub_calls_left(self, settings, now_utc):
        limit = self._int_setting(settings, "offseasonHubDailyLimit", DEFAULT_OFFSEASON_HUB_DAILY_LIMIT, 1, 240)
        state = self._read_json_file(self._offseason_hub_state_path())
        today = now_utc.date().isoformat()
        if state.get("date") != today:
            return limit
        try:
            count = int(state.get("count") or 0)
        except (TypeError, ValueError):
            count = 0
        return max(0, limit - count)

    def _offseason_hub_just_failed(self, now_utc):
        failed = self._parse_cached_utc(self._read_json_file(self._offseason_hub_state_path()).get("failed_at"))
        return failed is not None and timedelta(0) <= now_utc - failed < timedelta(seconds=HUB_FAILURE_RETRY_SECONDS)

    def _record_offseason_hub_call(self, settings, now_utc, failed=False):
        """Count one round of requests; ``failed`` marks the round already counted as one nothing answered."""
        path = self._offseason_hub_state_path()
        state = self._read_json_file(path)
        today = now_utc.date().isoformat()
        count = 0
        if state.get("date") == today:
            try:
                count = int(state.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
        try:
            self._write_json_file(
                path,
                {
                    "version": OFFSEASON_HUB_STATE_VERSION,
                    "date": today,
                    "count": count if failed else count + 1,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    **({"failed_at": now_utc.isoformat()} if failed else {}),
                },
            )
        except OSError as exc:
            logger.warning("Failed to update offseason hub request counter: %s", exc)

    @staticmethod
    def _offseason_hub_live_refresh_seconds(settings):
        return SportsDashboard._int_setting(
            settings,
            "offseasonHubLiveRefreshSeconds",
            DEFAULT_OFFSEASON_HUB_LIVE_REFRESH_SECONDS,
            30,
            900,
        )

    @staticmethod
    def _parse_offseason_hub_payload(payload, timezone_info, now):
        payloads = (payload or {}).get("payloads") or {}
        return {
            "mlb": SportsDashboard._attach_mlb_pitchers(SportsDashboard._parse_mlb_scoreboard(payloads.get("mlb"), timezone_info),
                                                        payloads.get("mlb_pitchers")),
            "wnba": {**SportsDashboard._parse_wnba_scoreboard(payloads.get("wnba"), timezone_info),
                     "series_history": SportsDashboard._parse_wnba_series(payloads.get("wnba_series"), timezone_info)},
            "pga": SportsDashboard._parse_pga_scoreboard(payloads.get("pga"), timezone_info, now),
            "nhl": hockey.parse_scoreboard(SportsDashboard, payloads.get("nhl"), timezone_info),
            "nfl": SportsDashboard._parse_football_scoreboard(payloads.get("nfl"), timezone_info, "NFL"),
            "ncaa": SportsDashboard._parse_football_scoreboard(payloads.get("ncaa"), timezone_info, "NCAA"),
        }

    @staticmethod
    def _parse_mlb_scoreboard(payload, timezone_info):
        events = []
        for date_bucket in (payload or {}).get("dates") or []:
            for game in date_bucket.get("games") or []:
                event = SportsDashboard._parse_mlb_game(game, timezone_info)
                if event:
                    events.append(event)
        events.sort(key=lambda item: item["start"])
        return {"events": events}

    @staticmethod
    def _parse_mlb_game(game, timezone_info):
        if not isinstance(game, Mapping):
            return None
        start = SportsDashboard._parse_start_time(game.get("gameDate"), timezone_info)
        if not start:
            return None
        teams = game.get("teams") or {}
        away = teams.get("away") or {}
        home = teams.get("home") or {}
        away_team = away.get("team") or {}
        home_team = home.get("team") or {}
        away_name = str(away_team.get("name") or "Away").strip() or "Away"
        home_name = str(home_team.get("name") or "Home").strip() or "Home"
        away_code = SportsDashboard._mlb_team_code(away_name)
        home_code = SportsDashboard._mlb_team_code(home_name)
        status = game.get("status") or {}
        # A postponed or cancelled game returns as its own makeup game.
        if str(status.get("detailedState") or "").strip().lower() in {"postponed", "cancelled", "canceled"}:
            return None
        state = SportsDashboard._mlb_state(status)
        show_score = state in {"live", "final"}
        linescore = game.get("linescore") or {}
        return {
            "sport": "MLB",
            "event_id": str(game.get("gamePk") or game.get("id") or "").strip(),
            "start": start,
            "state": state,
            "status_text": str(status.get("detailedState") or status.get("abstractGameState") or "").strip(),
            "team_a": SportsDashboard._mlb_display_team_name(away_code, away_name),
            "team_b": SportsDashboard._mlb_display_team_name(home_code, home_name),
            "team_a_name": away_name,
            "team_b_name": home_name,
            "team_a_code": away_code,
            "team_b_code": home_code,
            "team_a_logo": SportsDashboard._mlb_team_logo_url(away_team, away_code),
            "team_b_logo": SportsDashboard._mlb_team_logo_url(home_team, home_code),
            "wins_a": SportsDashboard._lpl_int_value(away.get("score")) if show_score else None,
            "wins_b": SportsDashboard._lpl_int_value(home.get("score")) if show_score else None,
            "record_a": SportsDashboard._mlb_record_label(away.get("leagueRecord")),
            "record_b": SportsDashboard._mlb_record_label(home.get("leagueRecord")),
            "probable_a": SportsDashboard._mlb_pitcher_name(away.get("probablePitcher")),
            "probable_b": SportsDashboard._mlb_pitcher_name(home.get("probablePitcher")),
            "probable_a_id": str((away.get("probablePitcher") or {}).get("id") or ""),
            "probable_b_id": str((home.get("probablePitcher") or {}).get("id") or ""),
            "venue": str((game.get("venue") or {}).get("name") or "").strip(),
            "inning": SportsDashboard._lpl_int_value(linescore.get("currentInning")),
            "inning_label": str(linescore.get("currentInningOrdinal") or "").strip(),
            "inning_state": str(linescore.get("inningState") or "").strip(),
            "outs": SportsDashboard._lpl_int_value(linescore.get("outs")),
            "balls": SportsDashboard._lpl_int_value(linescore.get("balls")),
            "strikes": SportsDashboard._lpl_int_value(linescore.get("strikes")),
            "bases": SportsDashboard._mlb_base_state(linescore.get("offense") or {}),
            "current_batter": SportsDashboard._mlb_pitcher_name((linescore.get("offense") or {}).get("batter")),
            "current_pitcher": SportsDashboard._mlb_pitcher_name((linescore.get("defense") or {}).get("pitcher")),
            "away_line": SportsDashboard._mlb_line_score((linescore.get("teams") or {}).get("away") or {}),
            "home_line": SportsDashboard._mlb_line_score((linescore.get("teams") or {}).get("home") or {}),
            **SportsDashboard._mlb_scorebug_fields(game, linescore, away_code, home_code, state),
        }

    @staticmethod
    def _parse_pga_scoreboard(payload, timezone_info, now):
        events = []
        skipped_team_event = False
        for event in (payload or {}).get("events") or []:
            competitors = [competitor for competition in event.get("competitions") or []
                           for competitor in competition.get("competitors") or []]
            if any(competitor.get("type") == "team" for competitor in competitors):
                # Team match-play points cannot be ranked as individual stroke totals.
                skipped_team_event = True
                continue
            parsed = SportsDashboard._parse_pga_event(event, timezone_info, now)
            if parsed:
                events.append(parsed)
        if not events and not skipped_team_event:
            events.extend(SportsDashboard._parse_pga_calendar((payload or {}).get("leagues") or [], timezone_info, now))
        events.sort(key=lambda item: item.get("start") or datetime.max.replace(tzinfo=timezone.utc))
        # The season calendar rides along for the "on tour" schedule.
        shown = {str(event.get("event_id") or "") for event in events}
        calendar = [
            event for event in SportsDashboard._parse_pga_calendar((payload or {}).get("leagues") or [], timezone_info, now)
            if event.get("state") == "scheduled" and str(event.get("event_id") or "") not in shown
        ]
        return {"events": events, "calendar": calendar[:4]}

    @staticmethod
    def _parse_football_scoreboard(payload, timezone_info, sport):
        sport = str(sport or "NFL").upper()
        events = []
        for event in (payload or {}).get("events") or []:
            parsed = SportsDashboard._parse_football_event(event, timezone_info, sport)
            if parsed:
                events.append(parsed)
        events.sort(key=lambda item: item["start"])
        return {
            "events": events,
            "season_label": SportsDashboard._football_season_label(payload),
            "week_label": SportsDashboard._football_week_label(payload),
        }

    @staticmethod
    def _parse_football_event(event, timezone_info, sport):
        if not isinstance(event, Mapping):
            return None
        competitions = event.get("competitions") or []
        competition = competitions[0] if competitions else {}
        start, time_tbd = SportsDashboard._espn_game_start(event, competition, timezone_info)
        if not start:
            return None
        away, home = SportsDashboard._nba_competitors_by_side(competition.get("competitors") or [])
        if not away or not home:
            return None
        status = competition.get("status") or event.get("status") or {}
        if called_off(status):
            return None
        situation = competition.get("situation") or event.get("situation") or {}
        show_score = SportsDashboard._football_state(status) in {"live", "final"}
        away_info = SportsDashboard._football_team_info(away, sport, show_score)
        home_info = SportsDashboard._football_team_info(home, sport, show_score)
        odds = SportsDashboard._football_odds_info(competition.get("odds") or event.get("odds") or [])
        broadcasts = SportsDashboard._football_broadcast_label(competition.get("broadcasts") or event.get("broadcasts") or [])
        notes = SportsDashboard._football_event_note(event, competition)
        week_info = event.get("week") if isinstance(event.get("week"), Mapping) else {}
        week = SportsDashboard._lpl_int_value((week_info or {}).get("number"))
        week_label = SportsDashboard._football_event_week_label(event, competition, week_info, sport)
        return {
            "sport": sport,
            "event_id": str(event.get("id") or competition.get("id") or "").strip(),
            "start": start,
            "time_tbd": time_tbd,
            "state": SportsDashboard._football_state(status),
            "status_text": SportsDashboard._football_status_text(status, start, time_tbd),
            "team_a": away_info["display"],
            "team_b": home_info["display"],
            "team_a_code": away_info["code"],
            "team_b_code": home_info["code"],
            "team_a_id": away_info["id"],
            "team_b_id": home_info["id"],
            "team_a_zh": away_info["zh"],
            "team_b_zh": home_info["zh"],
            "team_a_name": away_info["name"],
            "team_b_name": home_info["name"],
            "team_a_logo": away_info["logo"],
            "team_b_logo": home_info["logo"],
            "team_a_rank": away_info["rank"],
            "team_b_rank": home_info["rank"],
            "record_a": away_info["record"],
            "record_b": home_info["record"],
            "wins_a": away_info["score"],
            "wins_b": home_info["score"],
            "winner_a": away_info["winner"],
            "winner_b": home_info["winner"],
            "period": SportsDashboard._lpl_int_value(status.get("period")),
            "clock": str(status.get("displayClock") or "").strip(),
            "possession": SportsDashboard._football_possession_code(situation, away_info["id"], home_info["id"], away_info["code"], home_info["code"]),
            "down_distance": SportsDashboard._football_down_distance(situation),
            "yard_line": SportsDashboard._football_yard_line(situation),
            "last_play": SportsDashboard._football_last_play(situation),
            "venue": str(((competition.get("venue") or {}).get("fullName") or (competition.get("venue") or {}).get("displayName") or "")).strip(),
            "city": SportsDashboard._football_venue_city(competition.get("venue") or {}),
            "neutral_site": bool(competition.get("neutralSite") or event.get("neutralSite")),
            "broadcast": broadcasts,
            "spread": odds.get("spread", ""),
            "over_under": odds.get("over_under", ""),
            "note": notes,
            "week": week,
            "week_label": week_label,
            "season_label": str(((event.get("season") or {}).get("slug") if isinstance(event.get("season"), Mapping) else "") or "").strip(),
            **SportsDashboard._football_scorebug_fields(
                event,
                competition,
                status,
                situation,
                (away, home),
                (away_info["id"], home_info["id"]),
            ),
        }

    @staticmethod
    def _football_team_info(competitor, sport, show_score):
        team = (competitor or {}).get("team") or {}
        raw_code = str(team.get("abbreviation") or team.get("shortDisplayName") or team.get("name") or "TBD").strip().upper() or "TBD"
        name = str(team.get("shortDisplayName") or team.get("displayName") or team.get("name") or raw_code).strip() or raw_code
        aliases = [
            raw_code,
            name,
            team.get("displayName"),
            team.get("shortDisplayName"),
            team.get("name"),
            team.get("location"),
            team.get("nickname"),
        ]
        code = SportsDashboard._football_normalized_team_code(raw_code, aliases, sport)
        if sport == "NCAA":
            code = NCAA_ESPN_ID_TO_CODE.get(str(team.get("id") or ""), code)
        score = SportsDashboard._lpl_int_value((competitor or {}).get("score")) if show_score else None
        rank = SportsDashboard._football_rank(competitor)
        display = SportsDashboard._football_display_team_name(code, name, sport, aliases)
        zh = ""
        if sport == "NCAA":
            zh = SportsDashboard._ncaa_display_school_name(code, name, aliases, team_id=team.get("id"))
            display = zh
        return {
            "id": str(team.get("id") or (competitor or {}).get("id") or "").strip(),
            "code": code,
            "display": display,
            "zh": zh,
            "name": name,
            "logo": SportsDashboard._football_team_logo_url(team, code, sport),
            "score": score,
            "winner": SportsDashboard._espn_competitor_winner(competitor),
            "rank": rank,
            "record": SportsDashboard._football_record_label((competitor or {}).get("records") or []),
        }

    @staticmethod
    def _football_team_logo_url(team, code, sport):
        logo = SportsDashboard._espn_team_logo(team)
        if logo:
            if str(sport or "").upper() == "NFL":
                return SportsDashboard._espn_logo_thumbnail_url(logo)
            return logo
        league = "ncaa" if str(sport or "").upper() == "NCAA" else "nfl"
        team_id = ""
        if isinstance(team, Mapping):
            team_id = str(team.get("id") or "").strip()
        return SportsDashboard._espn_cdn_team_logo_url(league, code, team_id)

    @staticmethod
    def _espn_logo_thumbnail_url(url, side=ESPN_LOGO_THUMBNAIL_SIDE):
        """Ask ESPN's image combiner for a small PNG of a team logo.

        Some NFL scoreboard originals are 4096 px (LV, GB), past the decode
        limit, so those teams lost their logos; the combiner serves ~200 px.
        """
        parsed = urlparse(str(url or ""))
        if parsed.scheme != "https" or parsed.netloc != "a.espncdn.com" or not parsed.path.startswith("/i/teamlogos/"):
            return url
        return f"https://a.espncdn.com/combiner/i?{urlencode({'img': parsed.path, 'w': side, 'h': side})}"

    @staticmethod
    def _football_normalized_team_code(raw_code, aliases, sport):
        code = str(raw_code or "").strip().upper()
        if sport == "NFL":
            if code in NFL_TEAM_ZH_NAMES:
                return code
            for value in aliases or []:
                alias_code = NFL_TEAM_ALIAS_TO_CODE.get(_normalize_country_alias(value))
                if alias_code:
                    return alias_code
            return code[:4] if code else "TBD"
        if sport == "NCAA":
            if code in NCAA_TEAM_ZH_NAMES:
                return code
            for value in aliases or []:
                alias_code = NCAA_TEAM_ALIAS_TO_CODE.get(_normalize_country_alias(value))
                if alias_code:
                    return alias_code
            return code[:5] if code else "TBD"
        return code[:5] if sport == "NCAA" else code[:4]

    @staticmethod
    def _football_display_team_name(code, fallback="", sport="NFL", aliases=None, full=False):
        sport = str(sport or "").strip().upper()
        normalized = str(code or "").strip().upper()
        if sport == "NFL":
            if full and normalized in NFL_TEAM_ZH_FULL_NAMES:
                return NFL_TEAM_ZH_FULL_NAMES[normalized]
            if normalized in NFL_TEAM_ZH_NAMES:
                return NFL_TEAM_ZH_NAMES[normalized]
            for value in aliases or []:
                alias_code = NFL_TEAM_ALIAS_TO_CODE.get(_normalize_country_alias(value))
                if full and alias_code and alias_code in NFL_TEAM_ZH_FULL_NAMES:
                    return NFL_TEAM_ZH_FULL_NAMES[alias_code]
                if alias_code and alias_code in NFL_TEAM_ZH_NAMES:
                    return NFL_TEAM_ZH_NAMES[alias_code]
            return str(fallback or normalized or "TBD").strip() or "TBD"
        if sport == "NCAA":
            return SportsDashboard._ncaa_display_school_name(
                normalized,
                fallback=fallback,
                aliases=aliases,
                full=full,
            )
        if normalized:
            return normalized
        return str(fallback or normalized or "TBD").strip() or "TBD"

    @staticmethod
    def _ncaa_display_school_name(code, fallback="", aliases=None, full=False, team_id=""):
        normalized = str(code or "").strip().upper()
        identity_code = NCAA_ESPN_ID_TO_CODE.get(str(team_id or ""))
        if not identity_code:
            # Old parsed caches do not carry IDs. A named school disambiguates
            # a reused abbreviation (for example the two SDSU programs).
            for value in [*(aliases or []), fallback]:
                if _normalize_country_alias(value) == _normalize_country_alias(code):
                    continue
                identity_code = NCAA_TEAM_ALIAS_TO_CODE.get(_normalize_country_alias(value))
                if identity_code:
                    break
        normalized = identity_code or normalized
        if full and normalized in NCAA_TEAM_ZH_FULL_NAMES:
            return NCAA_TEAM_ZH_FULL_NAMES[normalized]
        if normalized in NCAA_TEAM_ZH_NAMES:
            return NCAA_TEAM_ZH_NAMES[normalized]
        for value in [fallback, code, *(aliases or [])]:
            alias_code = NCAA_TEAM_ALIAS_TO_CODE.get(_normalize_country_alias(value))
            if full and alias_code and alias_code in NCAA_TEAM_ZH_FULL_NAMES:
                return NCAA_TEAM_ZH_FULL_NAMES[alias_code]
            if alias_code and alias_code in NCAA_TEAM_ZH_NAMES:
                return NCAA_TEAM_ZH_NAMES[alias_code]
        for value in [fallback, *(aliases or [])]:
            text = str(value or "").strip()
            if any("\u4e00" <= char <= "\u9fff" for char in text):
                return text
        if str(fallback or normalized).strip().upper() in {"", "TBD", "TBA", "UNKNOWN"}:
            return "待定"
        return str(fallback or normalized).strip()

    @staticmethod
    def _football_rank(competitor):
        # Polls rank 25 teams; ESPN sends 99 for an unranked team.
        rank = SportsDashboard._lpl_int_value((competitor or {}).get("curatedRank", {}).get("current") if isinstance((competitor or {}).get("curatedRank"), Mapping) else None)
        if rank and rank <= NCAA_POLL_SIZE:
            return rank
        team = (competitor or {}).get("team") or {}
        rank = SportsDashboard._lpl_int_value(team.get("rank"))
        return rank if rank and rank <= NCAA_POLL_SIZE else None

    @staticmethod
    def _football_record_label(records):
        for record in records or []:
            summary = str((record or {}).get("summary") or "").strip()
            if summary:
                return summary
        return ""

    @staticmethod
    def _football_state(status):
        status_type = (status or {}).get("type") or {}
        state = str(status_type.get("state") or "").strip().lower()
        name = str(status_type.get("name") or "").strip().lower()
        description = str(status_type.get("description") or "").strip().lower()
        detail = str(status_type.get("detail") or status_type.get("shortDetail") or "").strip().lower()
        if status_type.get("completed") is True or state == "post" or "final" in name or "final" in description:
            return "final"
        if state == "in" or "progress" in name or "halftime" in detail or "end of" in detail:
            return "live"
        return "scheduled"

    @staticmethod
    def _football_status_text(status, start, time_tbd=False):
        state = SportsDashboard._football_state(status)
        status_type = (status or {}).get("type") or {}
        if state == "live":
            period = SportsDashboard._lpl_int_value((status or {}).get("period"))
            clock = str((status or {}).get("displayClock") or "").strip()
            if period and clock:
                return f"Q{period} {clock}"
            return str(status_type.get("shortDetail") or status_type.get("detail") or "LIVE").strip() or "LIVE"
        if state == "final":
            return str(status_type.get("shortDetail") or status_type.get("detail") or status_type.get("description") or "Final").strip() or "Final"
        return "TBD" if time_tbd else SportsDashboard._format_time(start)

    @staticmethod
    def _football_possession_code(situation, away_id, home_id, away_code, home_code):
        possession = str((situation or {}).get("possession") or "").strip()
        if not possession:
            return ""
        if possession == str(away_id):
            return away_code
        if possession == str(home_id):
            return home_code
        return possession

    @staticmethod
    def _football_down_distance(situation):
        text = str((situation or {}).get("downDistanceText") or "").strip()
        if text:
            return text.upper()
        down = SportsDashboard._lpl_int_value((situation or {}).get("down"))
        distance = SportsDashboard._lpl_int_value((situation or {}).get("distance"))
        if down and distance is not None:
            return f"{SportsDashboard._ordinal_text(down).upper()} & {distance}"
        return ""

    @staticmethod
    def _football_yard_line(situation):
        return str((situation or {}).get("yardLineText") or (situation or {}).get("possessionText") or "").strip()

    @staticmethod
    def _football_last_play(situation):
        last_play = (situation or {}).get("lastPlay") or {}
        text = str(last_play.get("text") or (situation or {}).get("lastPlayText") or "").strip()
        return text[:86]

    @staticmethod
    def _football_scorebug_fields(event, competition, status, situation, competitors, team_ids):
        """Scorebug details from the ESPN scoreboard: quarter scores, team colours,
        timeouts, ball spot, current drive, win odds and game leaders.

        Yard values keep ESPN's frame: yards from the home team's goal line.
        """
        state = SportsDashboard._football_state(status)
        status_type = (status or {}).get("type") or {}
        away, home = competitors
        fields = {
            "status_detail": str(status_type.get("shortDetail") or status_type.get("detail") or "").strip(),
            # Only a real headline (London game, playoff round); "note" falls
            # back to the plain "X at Y" event name.
            "headline": SportsDashboard._football_event_headline(event, competition),
            "team_a_color": SportsDashboard._football_team_color(away),
            "team_b_color": SportsDashboard._football_team_color(home),
            "linescore_a": SportsDashboard._football_linescores(away) if state != "scheduled" else [],
            "linescore_b": SportsDashboard._football_linescores(home) if state != "scheduled" else [],
            # Game leaders once play starts; ESPN sends season leaders before kickoff.
            "leaders": SportsDashboard._football_game_leaders(competition, team_ids),
            "timeouts_a": None,
            "timeouts_b": None,
            "red_zone": False,
            "down_distance_short": "",
            "distance": None,
            "ball_yard": None,
            "drive_summary": "",
            "drive_start_yard": None,
            "win_pct_a": None,
            "win_pct_b": None,
            # Before kick-off at an open-air stadium, ESPN's forecast; after the final whistle its recap.
            "weather": SportsDashboard._football_weather(event, competition) if state == "scheduled" else {},
            "recap": SportsDashboard._espn_recap_headline(competition) if state == "final" else "",
        }
        if state != "live":
            return fields
        situation = situation or {}
        possession = str(situation.get("possession") or "").strip()
        last_play = situation.get("lastPlay") or {}
        probability = last_play.get("probability") or {}
        drive = last_play.get("drive") or {}
        fields.update(
            {
                "timeouts_a": SportsDashboard._lpl_int_value(situation.get("awayTimeouts")),
                "timeouts_b": SportsDashboard._lpl_int_value(situation.get("homeTimeouts")),
                "red_zone": situation.get("isRedZone") is True,
                "down_distance_short": str(situation.get("shortDownDistanceText") or "").strip().upper(),
                "distance": SportsDashboard._lpl_int_value(situation.get("distance")),
                "ball_yard": SportsDashboard._football_yard_value(situation.get("yardLine")) if possession else None,
                "win_pct_a": SportsDashboard._football_probability(probability.get("awayWinPercentage")),
                "win_pct_b": SportsDashboard._football_probability(probability.get("homeWinPercentage")),
            }
        )
        # lastPlay carries the drive of whoever ran it; after a change of
        # possession that is the previous drive, so only keep the offense's own.
        if possession and str((last_play.get("team") or {}).get("id") or "").strip() == possession:
            fields["drive_summary"] = str(drive.get("description") or "").strip()
            fields["drive_start_yard"] = SportsDashboard._football_yard_value((drive.get("start") or {}).get("yardLine"))
        return fields

    @staticmethod
    def _football_team_color(competitor):
        color = str((((competitor or {}).get("team") or {}).get("color") or "")).strip().lstrip("#")
        return color.lower() if re.fullmatch(r"[0-9a-fA-F]{6}", color) else ""

    @staticmethod
    def _football_linescores(competitor):
        scores = []
        for item in (competitor or {}).get("linescores") or []:
            value = (item or {}).get("value") if isinstance(item, Mapping) else None
            try:
                scores.append(int(float(value)))
            except (TypeError, ValueError):
                scores.append(None)
        return scores[:8]

    @staticmethod
    def _football_yard_value(value):
        try:
            yard = int(round(float(value)))
        except (TypeError, ValueError):
            return None
        return yard if 0 <= yard <= 100 else None

    @staticmethod
    def _football_probability(value):
        try:
            probability = float(value)
        except (TypeError, ValueError):
            return None
        return probability if 0.0 <= probability <= 1.0 else None

    @staticmethod
    def _football_game_leaders(competition, team_ids):
        away_id, home_id = (str(value or "") for value in team_ids)
        leaders = []
        for category in (competition or {}).get("leaders") or []:
            if not isinstance(category, Mapping):
                continue
            label = str(category.get("shortDisplayName") or category.get("abbreviation") or "").strip().upper()
            top = ((category.get("leaders") or [None])[0]) or {}
            athlete = top.get("athlete") or {}
            name = str(athlete.get("shortName") or athlete.get("displayName") or "").strip()
            value = str(top.get("displayValue") or "").strip()
            if not (label and name and value):
                continue
            team_id = str((top.get("team") or athlete.get("team") or {}).get("id") or "").strip()
            side = "a" if team_id and team_id == away_id else ("b" if team_id and team_id == home_id else "")
            leaders.append({"label": label, "name": name, "value": value, "side": side})
        return leaders[:3]

    @staticmethod
    def _football_venue_city(venue):
        address = (venue or {}).get("address") or {}
        city = str(address.get("city") or "").strip()
        state = str(address.get("state") or "").strip()
        return ", ".join(part for part in (city, state) if part)

    @staticmethod
    def _football_broadcast_label(broadcasts):
        names = []
        for broadcast in broadcasts or []:
            market = str((broadcast or {}).get("market") or "").lower()
            if market and market not in {"national", "us"}:
                continue
            for name in (broadcast or {}).get("names") or []:
                text = str(name or "").strip()
                if text and text not in names:
                    names.append(text)
            media = (broadcast or {}).get("media") or {}
            short = str(media.get("shortName") or "").strip()
            if short and short not in names:
                names.append(short)
        return " / ".join(names[:2])

    @staticmethod
    def _football_odds_info(odds):
        if not odds:
            return {"spread": "", "over_under": ""}
        item = odds[0] or {}
        spread = str(item.get("details") or "").strip()
        over_under = item.get("overUnder")
        if over_under is None:
            over_under = item.get("over_under")
        return {
            "spread": spread,
            "over_under": f"O/U {over_under}" if over_under not in {None, ""} else "",
        }

    @staticmethod
    def _football_event_headline(event, competition):
        notes = (event or {}).get("notes") or (competition or {}).get("notes") or []
        for note in notes:
            headline = str((note or {}).get("headline") or "").strip()
            if headline:
                return headline[:40]
        return ""

    @staticmethod
    def _football_weather(event, competition):
        """{"temp": 47, "condition": "晴间多云"} of an outdoor game's forecast (ESPN's AccuWeather
        figures, Fahrenheit); {} indoors or without a temperature."""
        venue = (competition or {}).get("venue") if isinstance((competition or {}).get("venue"), Mapping) else {}
        weather = (event or {}).get("weather") or (competition or {}).get("weather") or {}
        if venue.get("indoor") is not False or not isinstance(weather, Mapping):
            return {}
        temperature = weather.get("temperature", weather.get("highTemperature"))
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not -40 <= temperature <= 130:
            return {}
        condition = FOOTBALL_WEATHER_CONDITIONS.get(str(weather.get("conditionId") or "").strip(), "")
        return {"temp": round(temperature), "condition": condition}

    @staticmethod
    def _football_event_note(event, competition):
        notes = (event or {}).get("notes") or (competition or {}).get("notes") or []
        for note in notes:
            headline = str((note or {}).get("headline") or (note or {}).get("type") or "").strip()
            if headline:
                return headline[:40]
        name = str((event or {}).get("name") or (event or {}).get("shortName") or "").strip()
        return name[:40]

    @staticmethod
    def _football_season_label(payload):
        season = (payload or {}).get("season") or {}
        return str(season.get("displayName") or season.get("year") or "").strip()

    @staticmethod
    def _football_week_label(payload):
        week = (payload or {}).get("week") or {}
        text = str(week.get("text") or "").strip()
        number = SportsDashboard._lpl_int_value(week.get("number"))
        if text:
            text_upper = text.upper()
            compact = re.sub(r"\s+", "", text_upper)
            if not number or compact not in {f"WEEK{number}", f"WK{number}"}:
                return text_upper
        if number:
            return f"WEEK {number}"
        return text.upper()

    @staticmethod
    def _football_event_week_label(event, competition, week_info, sport):
        """'WEEK 16', or the round of a playoff game and PRESEASON: ESPN starts the week numbers again
        at 1 in each part of the season, and seldom names the week itself."""
        label = SportsDashboard._football_week_label({"week": week_info})
        season = event.get("season") if isinstance(event.get("season"), Mapping) else {}
        part = SportsDashboard._lpl_int_value(season.get("type"))
        if part not in (ESPN_PRESEASON, ESPN_POSTSEASON) or (label and not re.fullmatch(r"WEEK \d+", label)):
            return label
        if part == ESPN_PRESEASON:
            return "PRESEASON"
        notes = event.get("notes") or competition.get("notes") or []
        headline = " ".join(str((note or {}).get("headline") or "") for note in notes).upper()
        for pattern, stage in FOOTBALL_POSTSEASON_LABELS.get(sport, ()):
            if re.search(pattern, headline):
                return stage
        return "PLAYOFFS" if sport == "NFL" else "POSTSEASON"

    @staticmethod
    def _football_header_week_label(card, event):
        """The game's own week before the card's: the board's first day may still be last week's."""
        label = str((event or {}).get("week_label") or (card or {}).get("week_label") or (event or {}).get("week") or "").strip()
        if not label:
            return ""
        number = SportsDashboard._lpl_int_value(label)
        if number is not None and re.fullmatch(r"\d+", label):
            return f"WEEK {number}"
        return label.upper()

    @staticmethod
    def _parse_pga_event(event, timezone_info, now):
        if not isinstance(event, Mapping):
            return None
        start = SportsDashboard._parse_start_time(event.get("date"), timezone_info)
        end = SportsDashboard._parse_start_time(event.get("endDate"), timezone_info)
        competitions = event.get("competitions") or []
        competition = competitions[0] if competitions else {}
        if competition:
            start = SportsDashboard._parse_start_time(competition.get("date"), timezone_info) or start
            end = SportsDashboard._parse_start_time(competition.get("endDate"), timezone_info) or end
        if not start:
            return None
        leaderboard = SportsDashboard._parse_pga_leaderboard(competition.get("competitors") or event.get("competitors") or [])
        provider_state = SportsDashboard._pga_provider_state(event, competition)
        if provider_state:
            state = provider_state
        elif end and start <= now <= end + timedelta(hours=18):
            state = "live"
        elif end and now > end + timedelta(hours=18):
            state = "final"
        else:
            state = "scheduled"
        event_name = str(event.get("shortName") or event.get("name") or "PGA TOUR").strip() or "PGA TOUR"
        return {
            "sport": "PGA",
            "event_id": str(event.get("id") or competition.get("id") or "").strip(),
            "start": start,
            "end": end,
            "state": state,
            "status_text": SportsDashboard._pga_provider_status_text(event, competition, state)
            or SportsDashboard._pga_status_label(start, end, now),
            "name": SportsDashboard._pga_display_event_name(event_name),
            "name_en": event_name,
            "venue": SportsDashboard._pga_venue_label(competition, event),
            "leaderboard": leaderboard,
            "leader": SportsDashboard._pga_leader_summary(leaderboard),
        }

    @staticmethod
    def _pga_provider_state(event, competition):
        status = (competition or {}).get("status") or (event or {}).get("status") or {}
        status_type = status.get("type") if isinstance(status, Mapping) else {}
        status_type = status_type if isinstance(status_type, Mapping) else {}
        state = str(status_type.get("state") or "").strip().lower()
        name = str(status_type.get("name") or "").strip().lower()
        description = str(status_type.get("description") or "").strip().lower()
        detail = str(
            status_type.get("detail") or status_type.get("shortDetail") or ""
        ).strip().lower()
        if (
            status_type.get("completed") is True
            or state == "post"
            or "play complete" in detail
            or "final" in name
            or "final" in description
        ):
            return "final"
        if state == "in" or "progress" in name or "in progress" in description:
            return "live"
        return ""

    @staticmethod
    def _pga_provider_status_text(event, competition, state):
        status = (competition or {}).get("status") or (event or {}).get("status") or {}
        status_type = status.get("type") if isinstance(status, Mapping) else {}
        status_type = status_type if isinstance(status_type, Mapping) else {}
        detail = str(
            status_type.get("shortDetail")
            or status_type.get("detail")
            or status_type.get("description")
            or ""
        ).strip()
        if not detail:
            return ""
        text = detail.upper()
        if state == "final":
            text = re.sub(r"\s*-\s*PLAY COMPLETE\s*$", " COMPLETE", text)
        return text

    @staticmethod
    def _pga_venue_label(competition, event=None):
        for source in (competition, event):
            venue = (source or {}).get("venue") if isinstance(source, Mapping) else {}
            if not isinstance(venue, Mapping):
                continue
            for key in ("fullName", "displayName", "name", "shortName"):
                value = str(venue.get(key) or "").strip()
                if value:
                    return value
        return ""

    @staticmethod
    def _parse_pga_calendar(leagues, timezone_info, now):
        events = []
        for league in leagues:
            for item in (league or {}).get("calendar") or []:
                start = SportsDashboard._parse_start_time(item.get("startDate"), timezone_info)
                end = SportsDashboard._parse_start_time(item.get("endDate"), timezone_info)
                if not start:
                    continue
                if end and now > end + timedelta(hours=18):
                    state = "final"
                elif start <= now <= (end or start + timedelta(days=4)) + timedelta(hours=18):
                    state = "live"
                else:
                    state = "scheduled"
                event_name = str(item.get("label") or "PGA TOUR").strip() or "PGA TOUR"
                events.append(
                    {
                        "sport": "PGA",
                        "event_id": str(item.get("id") or "").strip(),
                        "start": start,
                        "end": end,
                        "state": state,
                        "status_text": SportsDashboard._pga_status_label(start, end, now),
                        "name": SportsDashboard._pga_display_event_name(event_name),
                        "name_en": event_name,
                        "venue": "",
                        "leaderboard": [],
                        "leader": {},
                    }
                )
        return events

    @staticmethod
    def _pga_leader_summary(leaderboard):
        rows = list(leaderboard or [])
        if not rows:
            return {}
        leader = rows[0]
        summary = {
            "name": str(leader.get("name") or "Leader").strip(),
            "score": str(leader.get("score") or "E").strip() or "E",
            "round": leader.get("round"),
            "today": str(leader.get("today") or "").strip(),
            "strokes": str(leader.get("strokes") or "").strip(),
        }
        country = str(leader.get("country") or "").strip()
        if country:
            summary["country"] = country
        return summary

    @staticmethod
    def _parse_pga_leaderboard(competitors):
        rows = []
        for index, competitor in enumerate(competitors or []):
            athlete = (competitor or {}).get("athlete") or {}
            linescores = competitor.get("linescores") or []
            latest_round = SportsDashboard._pga_latest_round(linescores)
            country = SportsDashboard._pga_athlete_country_code(athlete, competitor)
            position = SportsDashboard._pga_position_value(competitor, index)
            raw_score = competitor.get("score")
            rows.append(
                {
                    "position": position,
                    "position_label": SportsDashboard._pga_position_display_label(competitor, position),
                    "name": str(athlete.get("shortName") or athlete.get("displayName") or athlete.get("fullName") or "Player").strip(),
                    "country": country,
                    "flag": str(((athlete.get("flag") or {}) if isinstance(athlete.get("flag"), Mapping) else {}).get("href") or ""),
                    "score": str(raw_score or "E").strip() or "E",
                    "_score_provided": raw_score is not None and bool(str(raw_score).strip()),
                    "_rank_provided": SportsDashboard._pga_has_provider_rank(competitor),
                    "round": latest_round.get("round"),
                    "today": latest_round.get("today") or "",
                    "strokes": latest_round.get("strokes") or "",
                    "rounds": [
                        str(item.get("displayValue") or "").strip()
                        for item in sorted(linescores, key=lambda item: SportsDashboard._lpl_int_value(item.get("period")) or 0)
                        if isinstance(item, Mapping) and item.get("displayValue") is not None
                    ][:4],
                    "thru": SportsDashboard._pga_thru_label(competitor),
                }
            )
        rows.sort(key=lambda item: item["position"])
        tied_scores = {}
        for row in rows:
            if row.get("_score_provided"):
                tied_scores.setdefault(str(row.get("score") or "").upper(), []).append(row)
        for tied_rows in tied_scores.values():
            if len(tied_rows) < 2 or any(row.get("_rank_provided") for row in tied_rows):
                continue
            tie_position = min(int(row["position"]) for row in tied_rows)
            for row in tied_rows:
                row["position_label"] = f"T{tie_position}"
        for row in rows:
            row.pop("_score_provided", None)
            row.pop("_rank_provided", None)
        return rows[:8]

    @staticmethod
    def _pga_thru_label(competitor):
        """Holes played in the current round ('14', 'F'), when ESPN sends it."""
        status = (competitor or {}).get("status") if isinstance((competitor or {}).get("status"), Mapping) else {}
        thru = status.get("thru") if status else None
        if thru in (None, ""):
            return ""
        thru = SportsDashboard._lpl_int_value(thru)
        if thru is None:
            return ""
        return "F" if thru >= 18 else str(thru)

    @staticmethod
    def _pga_has_provider_rank(competitor):
        competitor = competitor or {}
        curated = (
            competitor.get("curatedRank")
            if isinstance(competitor.get("curatedRank"), Mapping)
            else {}
        )
        candidates = [
            curated.get("displayValue"),
            curated.get("abbreviation"),
            curated.get("current"),
            curated.get("rank"),
            curated.get("value"),
            competitor.get("displayRank"),
            competitor.get("rankDisplay"),
            competitor.get("currentRank"),
            competitor.get("currentRankDisplay"),
            competitor.get("rank"),
        ]
        return any(value is not None and bool(str(value).strip()) for value in candidates)

    @staticmethod
    def _pga_position_value(competitor, index):
        competitor = competitor or {}
        curated = competitor.get("curatedRank") if isinstance(competitor.get("curatedRank"), Mapping) else {}
        candidates = [
            curated.get("displayValue"),
            curated.get("current"),
            curated.get("rank"),
            curated.get("value"),
            competitor.get("displayRank"),
            competitor.get("rankDisplay"),
            competitor.get("currentRank"),
            competitor.get("rank"),
            competitor.get("order"),
        ]
        for value in candidates:
            parsed = SportsDashboard._lpl_int_value(value)
            if parsed is not None:
                return parsed
            match = re.search(r"\d+", str(value or ""))
            if match:
                return int(match.group(0))
        return index + 1

    @staticmethod
    def _pga_position_display_label(competitor, position):
        competitor = competitor or {}
        curated = competitor.get("curatedRank") if isinstance(competitor.get("curatedRank"), Mapping) else {}
        candidates = [
            curated.get("displayValue"),
            curated.get("abbreviation"),
            competitor.get("displayRank"),
            competitor.get("rankDisplay"),
            competitor.get("currentRankDisplay"),
            competitor.get("rank"),
        ]
        for value in candidates:
            label = SportsDashboard._pga_clean_position_label(value)
            if label:
                return label
        return f"P{position}"

    @staticmethod
    def _pga_clean_position_label(value):
        text = str(value or "").strip().upper()
        if not text:
            return ""
        text = text.replace(" ", "").replace("-", "")
        tied = re.fullmatch(r"T(\d+)", text)
        if tied:
            return f"T{int(tied.group(1))}"
        plain = re.fullmatch(r"(?:P|#)?(\d+)", text)
        if plain:
            return f"P{int(plain.group(1))}"
        return ""

    @staticmethod
    def _pga_athlete_country_code(athlete, competitor=None):
        for value in SportsDashboard._pga_country_candidates(athlete):
            code = SportsDashboard._pga_country_code(value)
            if code:
                return code
        for value in SportsDashboard._pga_country_candidates(competitor):
            code = SportsDashboard._pga_country_code(value)
            if code:
                return code
        return ""

    @staticmethod
    def _pga_country_candidates(source):
        if not isinstance(source, Mapping):
            return []
        values = []
        for key in ("country", "countryCode", "country_code", "nationality", "flag"):
            value = source.get(key)
            if isinstance(value, Mapping):
                values.extend(
                    value.get(field)
                    for field in ("abbreviation", "code", "countryCode", "displayName", "name", "alt")
                )
            else:
                values.append(value)
        return [str(value).strip() for value in values if str(value or "").strip()]

    @staticmethod
    def _pga_country_code(value):
        text = str(value or "").strip()
        if not text:
            return ""
        upper = text.upper().replace(".", "")
        common = {
            "UNITED STATES": "USA",
            "UNITED STATES OF AMERICA": "USA",
            "US": "USA",
            "U S": "USA",
            "NORTHERN IRELAND": "NIR",
            "ENGLAND": "ENG",
            "SCOTLAND": "SCO",
            "WALES": "WAL",
            "SOUTH AFRICA": "RSA",
            "REPUBLIC OF KOREA": "KOR",
            "SOUTH KOREA": "KOR",
        }
        if upper in common:
            return common[upper]
        if re.fullmatch(r"[A-Z]{2,3}", upper):
            return common.get(upper, upper)
        alias = FIFA_COUNTRY_ALIAS_TO_TLA.get(_normalize_country_alias(text))
        if alias:
            return alias
        return ""

    @staticmethod
    def _pga_display_event_name(name):
        text = str(name or "").strip()
        key = _normalize_country_alias(text)
        if key in PGA_EVENT_ZH_NAMES:
            return PGA_EVENT_ZH_NAMES[key]
        return text or "PGA TOUR"

    @staticmethod
    def _pga_latest_round(linescores):
        best = {}
        for item in linescores or []:
            if item.get("displayValue") is None:
                continue
            period = SportsDashboard._lpl_int_value(item.get("period")) or 0
            if period >= (best.get("round") or 0):
                best = {
                    "round": period,
                    "today": str(item.get("displayValue") or "").strip(),
                    "strokes": str(item.get("value") or "").strip(),
                }
        return best

    @staticmethod
    def _select_offseason_hub(parsed, now):
        cards = [
            SportsDashboard._offseason_hub_card("MLB", (parsed or {}).get("mlb"), now),
            SportsDashboard._offseason_hub_card("WNBA", (parsed or {}).get("wnba"), now),
            # The NHL joins only with games on its board (no idle card in its off-season).
            SportsDashboard._offseason_hub_card("NHL", (parsed or {}).get("nhl"), now)
            if ((parsed or {}).get("nhl") or {}).get("events") else None,
            SportsDashboard._offseason_hub_card("PGA", (parsed or {}).get("pga"), now),
            SportsDashboard._offseason_hub_card("NFL", (parsed or {}).get("nfl"), now),
            SportsDashboard._offseason_hub_card("NCAA", (parsed or {}).get("ncaa"), now),
        ]
        cards = [card for card in cards if card]
        live_cards = [card for card in cards if card.get("status") == "LIVE"]
        active_cards = [card for card in cards if card.get("status") != "BREAK"]
        pinned_urgent_next = False
        urgent_next_cards = [] if live_cards else [
            card for card in active_cards
            if SportsDashboard._offseason_hub_is_urgent_next_card(card, now)
        ]
        if urgent_next_cards:
            pinned_urgent_next = True
        pool = live_cards or urgent_next_cards or active_cards or cards
        pool = sorted(pool, key=lambda card: SportsDashboard._offseason_hub_priority_key(card, now))
        if not pool:
            primary = None
        elif pinned_urgent_next:
            primary = pool[0]
        else:
            minute_key = int(now.timestamp() // max(1, OFFSEASON_HUB_ROTATION_MINUTES * 60))
            primary = pool[minute_key % len(pool)]
        return {
            "primary": primary,
            "cards": cards,
            "rotation_pool": [card.get("sport") for card in pool],
            "updated_at": now.isoformat() if hasattr(now, "isoformat") else "",
        }

    @staticmethod
    def _offseason_hub_card(sport, parsed, now):
        events = list(((parsed or {}).get("events") or []))
        if sport in {"MLB", "WNBA", "NHL", "NFL", "NCAA"}:
            live = sorted(
                [event for event in events if SportsDashboard._hub_event_state(event) == "live"],
                key=lambda item: item.get("start") or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )
            upcoming = sorted(
                [
                    event for event in events
                    if SportsDashboard._hub_event_state(event) == "scheduled"
                    and event.get("start")
                    and event["start"] >= now
                ],
                key=lambda item: item.get("start") or datetime.max.replace(tzinfo=timezone.utc),
            )
            recent = sorted(
                [
                    event for event in events
                    if SportsDashboard._hub_event_state(event) == "final"
                    or (
                        SportsDashboard._hub_event_state(event) != "live"
                        and event.get("start")
                        and event["start"] < now
                    )
                ],
                key=lambda item: item.get("start") or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )
            main = live[0] if live else (upcoming[0] if upcoming else (recent[0] if recent else None))
        else:
            live = sorted(
                [event for event in events if SportsDashboard._hub_event_state(event) == "live"],
                key=lambda item: item.get("start") or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )
            upcoming = sorted(
                [
                    event for event in events
                    if SportsDashboard._hub_event_state(event) == "scheduled"
                    and event.get("start")
                    and event["start"] >= now
                ],
                key=lambda item: item.get("start") or datetime.max.replace(tzinfo=timezone.utc),
            )
            recent = sorted(
                [event for event in events if SportsDashboard._hub_event_state(event) == "final" or (event.get("end") and event["end"] < now)],
                key=lambda item: item.get("start") or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )
            main = live[0] if live else (upcoming[0] if upcoming else (recent[0] if recent else None))
        status = "BREAK"
        if live:
            status = "LIVE"
        elif upcoming:
            status = "NEXT"
        elif recent:
            status = "RECENT"
        return {
            "sport": sport,
            "status": status,
            "main": main,
            "live": live,
            "upcoming": upcoming,
            "recent": recent,
            "events": events,
            "season_label": str(((parsed or {}).get("season_label") or "")).strip(),
            "week_label": str(((parsed or {}).get("week_label") or "")).strip(),
            "order": {"MLB": 0, "WNBA": 1, "PGA": 2, "NFL": 3, "NCAA": 4}.get(sport, 99),
            "calendar": list((parsed or {}).get("calendar") or []),
            "series_history": list((parsed or {}).get("series_history") or []),
        }

    @staticmethod
    def _offseason_hub_status_rank(status):
        return {"LIVE": 0, "NEXT": 1, "RECENT": 2, "BREAK": 3}.get(str(status or "").upper(), 4)

    @staticmethod
    def _offseason_hub_is_urgent_next_card(card, now):
        if str((card or {}).get("status") or "").upper() != "NEXT":
            return False
        seconds = SportsDashboard._offseason_hub_seconds_until_main(card, now)
        return 0 <= seconds <= int(OFFSEASON_HUB_URGENT_NEXT_WINDOW.total_seconds())

    @staticmethod
    def _offseason_hub_priority_key(card, now):
        status = str((card or {}).get("status") or "").upper()
        order = (card or {}).get("order", 99)
        if status == "LIVE":
            return (
                SportsDashboard._offseason_hub_status_rank(status),
                SportsDashboard._offseason_hub_seconds_since_main(card, now),
                order,
            )
        if status == "NEXT":
            return (
                SportsDashboard._offseason_hub_status_rank(status),
                SportsDashboard._offseason_hub_seconds_until_main(card, now),
                order,
            )
        if status == "RECENT":
            return (
                SportsDashboard._offseason_hub_status_rank(status),
                SportsDashboard._offseason_hub_seconds_since_main(card, now),
                order,
            )
        return (SportsDashboard._offseason_hub_status_rank(status), order, 0)

    @staticmethod
    def _offseason_hub_seconds_until_main(card, now):
        start = ((card or {}).get("main") or {}).get("start")
        if isinstance(start, datetime) and isinstance(now, datetime):
            return max(0, int((start - now).total_seconds()))
        return 10**12

    @staticmethod
    def _offseason_hub_seconds_since_main(card, now):
        start = ((card or {}).get("main") or {}).get("start")
        if isinstance(start, datetime) and isinstance(now, datetime):
            return max(0, int((now - start).total_seconds()))
        return 10**12

    @staticmethod
    def _hub_event_state(event):
        state = str((event or {}).get("state") or "").strip().lower()
        if state in NBA_LIVE_STATES or state in {"inprogress", "in_progress", "in-progress"}:
            return "live"
        if state in NBA_FINISHED_STATES or state in {"completed", "post", "finished"}:
            return "final"
        if state in {"pre", "preview", "unstarted", "not_started", "not-started"}:
            return "scheduled"
        return state or "scheduled"

    @staticmethod
    def _mlb_state(status):
        abstract = str((status or {}).get("abstractGameState") or "").strip().lower()
        coded = str((status or {}).get("codedGameState") or "").strip().lower()
        detailed = str((status or {}).get("detailedState") or "").strip().lower()
        if coded == "p" or detailed in {"warmup", "pre-game", "pregame"}:
            return "scheduled"
        if abstract == "live" or coded in {"i", "m"}:
            return "live"
        if abstract == "final" or "final" in detailed or coded == "f":
            return "final"
        return "scheduled"

    @staticmethod
    def _mlb_team_code(name):
        text = str(name or "").strip()
        if text in MLB_TEAM_CODES:
            return MLB_TEAM_CODES[text]
        alias_code = MLB_TEAM_ALIAS_TO_CODE.get(_normalize_country_alias(text))
        if alias_code:
            return alias_code
        words = [part for part in re.split(r"[^A-Za-z0-9]+", text.upper()) if part]
        if not words:
            return "TBD"
        if len(words) == 1:
            return words[0][:3]
        return "".join(word[0] for word in words[-2:])[:3]

    @staticmethod
    def _mlb_display_team_name(code, fallback="", full=False):
        normalized = str(code or "").strip().upper()
        if full and normalized in MLB_TEAM_ZH_FULL_NAMES:
            return MLB_TEAM_ZH_FULL_NAMES[normalized]
        if normalized in MLB_TEAM_ZH_NAMES:
            return MLB_TEAM_ZH_NAMES[normalized]
        return str(fallback or normalized or "MLB").strip() or "MLB"

    @staticmethod
    def _mlb_display_team_from_event(event, side, full=False):
        prefix = "team_a" if side == "a" else "team_b"
        raw_event = event or {}
        raw_team = str(raw_event.get(prefix) or "").strip()
        raw_code = str(raw_event.get(f"{prefix}_code") or "").strip()
        raw_name = str(raw_event.get(f"{prefix}_name") or "").strip()
        code = raw_code
        if not code or code.upper() == "TBD":
            for value in (raw_team, raw_name):
                candidate = SportsDashboard._mlb_team_code(value)
                if candidate and candidate != "TBD":
                    code = candidate
                    break
        fallback = raw_team or raw_name or raw_code or "TBD"
        return SportsDashboard._mlb_display_team_name(code or raw_team, fallback, full=full)

    @staticmethod
    def _mlb_team_logo_url(team, code):
        logo = SportsDashboard._espn_team_logo(team)
        if logo:
            return logo
        normalized = str(code or "").strip().upper()
        if not normalized or normalized == "TBD":
            return ""
        espn_code = MLB_ESPN_LOGO_CODES.get(normalized, normalized).lower()
        return f"https://a.espncdn.com/i/teamlogos/mlb/500/{espn_code}.png"

    @staticmethod
    def _mlb_record_label(record):
        if not isinstance(record, Mapping):
            return ""
        wins = SportsDashboard._lpl_int_value(record.get("wins"))
        losses = SportsDashboard._lpl_int_value(record.get("losses"))
        if wins is None or losses is None:
            return ""
        return f"{wins}-{losses}"

    @staticmethod
    def _mlb_pitcher_name(pitcher):
        if not isinstance(pitcher, Mapping):
            return ""
        full = str(pitcher.get("fullName") or "").strip()
        if not full:
            return ""
        parts = full.split()
        if len(parts) <= 1:
            return parts[0][:12]
        return f"{parts[0][0]}. {parts[-1]}"[:16]

    @staticmethod
    def _mlb_probable_ids(payload, games=MLB_PITCHER_GAMES):
        """The probable starters' person ids for the next ``games`` games still to be played."""
        upcoming = [game for bucket in (payload or {}).get("dates") or [] for game in (bucket or {}).get("games") or []
                    if isinstance(game, Mapping) and (game.get("status") or {}).get("abstractGameState") == "Preview"]
        ids = []
        for game in sorted(upcoming, key=lambda game: str(game.get("gameDate") or ""))[:games]:
            for side in ("away", "home"):
                person = str((((game.get("teams") or {}).get(side) or {}).get("probablePitcher") or {}).get("id") or "")
                if person.isdigit() and person not in ids:
                    ids.append(person)
        return ids

    @staticmethod
    def _compact_mlb_pitchers(payload):
        """{person id: {"hand": "R"/"L", "season": line, "post": line}} from a people request,
        each line {"w", "l", "era", "k"} for the regular season and the postseason."""
        pitchers = {}
        for person in (payload or {}).get("people") or []:
            if not isinstance(person, Mapping) or not str(person.get("id") or "").isdigit():
                continue
            entry = {"hand": str((person.get("pitchHand") or {}).get("code") or "")[:1].upper()}
            for stats in person.get("stats") or []:
                for split in (stats or {}).get("splits") or []:
                    key = {"R": "season", "P": "post"}.get(str((split or {}).get("gameType") or ""))
                    stat = (split or {}).get("stat")
                    if key and key not in entry and isinstance(stat, Mapping):
                        entry[key] = {"w": SportsDashboard._lpl_int_value(stat.get("wins")),
                                      "l": SportsDashboard._lpl_int_value(stat.get("losses")),
                                      "era": str(stat.get("era") or "").strip()[:5],
                                      "k": SportsDashboard._lpl_int_value(stat.get("strikeOuts"))}
            pitchers[str(person["id"])] = entry
        return pitchers

    @staticmethod
    def _attach_mlb_pitchers(parsed, pitchers):
        """Each probable starter's record (see _compact_mlb_pitchers) as probable_<side>_stats."""
        for event in (parsed or {}).get("events") or []:
            for side in ("a", "b"):
                record = (pitchers or {}).get(event.get(f"probable_{side}_id") or "")
                if isinstance(record, Mapping):
                    event[f"probable_{side}_stats"] = record
        return parsed

    @staticmethod
    def _mlb_base_state(offense):
        bases = []
        if isinstance(offense.get("first"), Mapping):
            bases.append("1")
        if isinstance(offense.get("second"), Mapping):
            bases.append("2")
        if isinstance(offense.get("third"), Mapping):
            bases.append("3")
        return "".join(bases)

    @staticmethod
    def _mlb_scorebug_fields(game, linescore, away_code, home_code, state):
        """Inning line, series status, pitching decisions, national TV and
        club colours for the scorebug."""
        innings = []
        for inning in (linescore or {}).get("innings") or []:
            if not isinstance(inning, Mapping):
                continue
            innings.append(
                (
                    SportsDashboard._lpl_int_value((inning.get("away") or {}).get("runs")),
                    SportsDashboard._lpl_int_value((inning.get("home") or {}).get("runs")),
                )
            )
        series = game.get("seriesStatus") if isinstance(game.get("seriesStatus"), Mapping) else {}
        decisions = game.get("decisions") if isinstance(game.get("decisions"), Mapping) else {}
        tv = []
        for broadcast in game.get("broadcasts") or []:
            if not isinstance(broadcast, Mapping) or broadcast.get("type") != "TV" or not broadcast.get("isNational"):
                continue
            name = str(broadcast.get("name") or "").split("/")[0].strip()
            if name and name not in tv and not any(word in name for word in ("Univision", "Deportes", "TUDN")):
                tv.append(name)
        return {
            "status_detail": str(((game.get("status") or {}).get("detailedState")) or "").strip(),
            "team_a_color": MLB_TEAM_COLORS.get(away_code, ""),
            "team_b_color": MLB_TEAM_COLORS.get(home_code, ""),
            "innings": innings if state != "scheduled" else [],
            "scheduled_innings": SportsDashboard._lpl_int_value((linescore or {}).get("scheduledInnings")) or 9,
            "is_top_inning": (linescore or {}).get("isTopInning") is True,
            "series_summary": str(series.get("result") or "").strip(),
            "series_length": SportsDashboard._lpl_int_value(game.get("gamesInSeries") or series.get("totalGames")) or 0,
            "series_game": str(game.get("description") or series.get("shortDescription") or "").split(",")[0].strip(),
            "decisions": [
                {"label": label, "name": SportsDashboard._mlb_pitcher_name(decisions.get(key))}
                for key, label in (("winner", "W"), ("loser", "L"), ("save", "S"))
                if SportsDashboard._mlb_pitcher_name(decisions.get(key))
            ],
            "broadcast": " / ".join(tv[:2]),
        }

    @staticmethod
    def _mlb_line_score(line):
        if not isinstance(line, Mapping):
            return {}
        return {
            "runs": SportsDashboard._lpl_int_value(line.get("runs")),
            "hits": SportsDashboard._lpl_int_value(line.get("hits")),
            "errors": SportsDashboard._lpl_int_value(line.get("errors")),
        }

    @staticmethod
    def _pga_status_label(start, end, now):
        if start and now < start:
            return f"NEXT {start.strftime('%m/%d')}"
        if end and now > end + timedelta(hours=18):
            return "FINAL"
        if end:
            return f"THRU {end.strftime('%m/%d')}"
        return "LIVE"

    @staticmethod
    def _fallback_offseason_hub_data(timezone_info, now):
        start = now + timedelta(hours=2)
        return {
            "mlb": {
                "events": [
                    {
                        "sport": "MLB",
                        "event_id": "fallback-mlb",
                        "start": start,
                        "state": "scheduled",
                        "status_text": "Preview",
                        "team_a": SportsDashboard._mlb_display_team_name("LAD", "LAD"),
                        "team_b": SportsDashboard._mlb_display_team_name("SF", "SF"),
                        "team_a_code": "LAD",
                        "team_b_code": "SF",
                        "team_a_name": "Los Angeles Dodgers",
                        "team_b_name": "San Francisco Giants",
                        "team_a_logo": "https://a.espncdn.com/i/teamlogos/mlb/500/lad.png",
                        "team_b_logo": "https://a.espncdn.com/i/teamlogos/mlb/500/sf.png",
                        "wins_a": None,
                        "wins_b": None,
                        "record_a": "",
                        "record_b": "",
                        "probable_a": "",
                        "probable_b": "",
                        "venue": "MLB",
                        "inning_label": "",
                        "inning_state": "",
                        "outs": None,
                        "balls": None,
                        "strikes": None,
                        "bases": "",
                        "away_line": {},
                        "home_line": {},
                    }
                ]
            },
            "wnba": {
                "events": [
                    {
                        "sport": "WNBA",
                        "event_id": "fallback-wnba",
                        "start": start + timedelta(hours=1),
                        "state": "scheduled",
                        "status_text": "Preview",
                        "team_a": SportsDashboard._wnba_display_team_name("NY", "NY"),
                        "team_b": SportsDashboard._wnba_display_team_name("LV", "LV"),
                        "team_a_code": "NY",
                        "team_b_code": "LV",
                        "team_a_name": "New York Liberty",
                        "team_b_name": "Las Vegas Aces",
                        "team_a_logo": "https://a.espncdn.com/i/teamlogos/wnba/500/ny.png",
                        "team_b_logo": "https://a.espncdn.com/i/teamlogos/wnba/500/lv.png",
                        "wins_a": None,
                        "wins_b": None,
                        "record_a": "0-0",
                        "record_b": "0-0",
                        "venue": "WNBA",
                        "period": None,
                        "clock": "",
                        "period_scores_a": [],
                        "period_scores_b": [],
                    }
                ]
            },
            "pga": {
                "events": [
                    {
                        "sport": "PGA",
                        "event_id": "fallback-pga",
                        "start": start + timedelta(days=2),
                        "end": start + timedelta(days=5),
                        "state": "scheduled",
                        "status_text": "NEXT",
                        "name": "PGA TOUR",
                        "venue": "",
                        "leaderboard": [],
                    }
                ]
            },
            "nfl": {
                "events": [
                    {
                        "sport": "NFL",
                        "event_id": "fallback-nfl",
                        "start": start + timedelta(days=1),
                        "state": "scheduled",
                        "status_text": "Preview",
                        "team_a": SportsDashboard._football_display_team_name("KC", "KC", "NFL"),
                        "team_b": SportsDashboard._football_display_team_name("BUF", "BUF", "NFL"),
                        "team_a_code": "KC",
                        "team_b_code": "BUF",
                        "team_a_name": "Kansas City Chiefs",
                        "team_b_name": "Buffalo Bills",
                        "team_a_logo": "https://a.espncdn.com/i/teamlogos/nfl/500/kc.png",
                        "team_b_logo": "https://a.espncdn.com/i/teamlogos/nfl/500/buf.png",
                        "wins_a": None,
                        "wins_b": None,
                        "record_a": "0-0",
                        "record_b": "0-0",
                        "season_label": "2026 NFL",
                        "week_label": "WEEK 1",
                        "period": None,
                        "clock": "",
                        "possession": "",
                        "down_distance": "SEASON WATCH",
                        "yard_line": "KICKOFF TBA",
                        "last_play": "",
                        "venue": "NFL",
                        "city": "",
                        "neutral_site": False,
                        "broadcast": "",
                        "spread": "",
                        "over_under": "",
                        "note": "",
                    }
                ],
                "season_label": "2026 NFL",
                "week_label": "WEEK 1",
            },
            "ncaa": {
                "events": [
                    {
                        "sport": "NCAA",
                        "event_id": "fallback-ncaa",
                        "start": start + timedelta(days=2),
                        "state": "scheduled",
                        "status_text": "Preview",
                        "team_a": SportsDashboard._ncaa_display_school_name("TEX", "TEX"),
                        "team_b": SportsDashboard._ncaa_display_school_name("MICH", "MICH"),
                        "team_a_code": "TEX",
                        "team_b_code": "MICH",
                        "team_a_zh": SportsDashboard._ncaa_display_school_name("TEX", "TEX"),
                        "team_b_zh": SportsDashboard._ncaa_display_school_name("MICH", "MICH"),
                        "team_a_name": "Texas Longhorns",
                        "team_b_name": "Michigan Wolverines",
                        "team_a_logo": "https://a.espncdn.com/i/teamlogos/ncaa/500/251.png",
                        "team_b_logo": "https://a.espncdn.com/i/teamlogos/ncaa/500/130.png",
                        "team_a_rank": 12,
                        "team_b_rank": 7,
                        "wins_a": None,
                        "wins_b": None,
                        "record_a": "0-0",
                        "record_b": "0-0",
                        "season_label": "2026 College Football",
                        "week_label": "WEEK 1",
                        "period": None,
                        "clock": "",
                        "possession": "",
                        "down_distance": "RANKED WATCH",
                        "yard_line": "NEUTRAL SITE",
                        "last_play": "",
                        "venue": "College Football",
                        "city": "",
                        "neutral_site": True,
                        "broadcast": "",
                        "spread": "",
                        "over_under": "",
                        "note": "Kickoff Watch",
                    }
                ],
                "season_label": "2026 College Football",
                "week_label": "WEEK 1",
            },
        }

    def _write_offseason_hub_state(self, selected, now, source_state):
        primary = (selected or {}).get("primary") or {}
        main = primary.get("main") or {}
        has_live = str(primary.get("status") or "").upper() == "LIVE"
        live_until = self._offseason_hub_live_until(primary, now) if has_live else None
        payload = {
            "version": OFFSEASON_HUB_STATE_VERSION,
            "source_state": source_state,
            "status": primary.get("status"),
            "sport": primary.get("sport"),
            "has_live": has_live,
            "live_until": live_until.astimezone(timezone.utc).isoformat() if isinstance(live_until, datetime) else None,
            "event_id": main.get("event_id") or "",
            "rotation_pool": (selected or {}).get("rotation_pool") or [],
            "updated_at": now.isoformat() if hasattr(now, "isoformat") else datetime.now(timezone.utc).isoformat(),
        }
        try:
            self._write_json_file(self._offseason_hub_live_state_path(), payload)
        except OSError as exc:
            logger.warning("Failed to write offseason hub live state: %s", exc)

    @staticmethod
    def _offseason_hub_live_until(primary, now):
        main = (primary or {}).get("main") or {}
        sport = str((primary or {}).get("sport") or main.get("sport") or "").strip().upper()
        start = main.get("start")
        end = main.get("end")
        if sport == "PGA":
            if isinstance(end, datetime):
                return end + OFFSEASON_HUB_PGA_POST_EVENT_WINDOW
            if isinstance(start, datetime):
                return start + timedelta(days=5)
            return now + timedelta(days=1)
        if isinstance(start, datetime):
            return start + OFFSEASON_HUB_DEFAULT_LIVE_WINDOW
        return now + OFFSEASON_HUB_DEFAULT_LIVE_WINDOW

    def _api_football_get_json(self, path, params, api_key, settings, now_utc):
        if self._worldcup_api_calls_left(settings, now_utc) <= 0:
            raise RuntimeError("World Cup API daily request limit reached")
        session = get_http_session()
        try:
            response = session.get(
                f"{API_FOOTBALL_BASE_URL}{path}",
                params=params,
                headers={"x-apisports-key": api_key, "Accept": "application/json"},
                timeout=25,
            )
        finally:
            self._record_worldcup_api_call(settings, now_utc)
        response.raise_for_status()
        return response.json()
