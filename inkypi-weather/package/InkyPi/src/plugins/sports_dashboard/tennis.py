"""ATP and WTA tennis for the lower panel: ESPN's keyless tennis scoreboards (from 50 KB to the
2 MB of a Grand Slam, each the tour's tournaments of the week with their whole draws: a combined
event's board carries the men's and the women's for both tours).

Only the singles main draw is kept: each match's round (in Chinese), state, start, ESPN's one-line
result and both players with their seed, country flag, headshot and set scores (tie-breaks
included). Each tour shows its biggest tournament of the week, live matches first, the nearest
starts and a recent result. Grand Slams and the year-end Finals rank as big events, the
1000-level events above the rest; an early round at a small event never counts as a live game.

The panel has two columns. In a week when only one tour plays, the second column is that tour's
other tournament of the week, else more matches of the same one, so no half of the panel stays
empty. Each match also names its court, and a match under way the player serving.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from runtime.refresh_contracts import TaskCancelled

from . import event_ranking, extra_feeds, tennis_events, tennis_markets, tennis_photos

logger = logging.getLogger(__name__)
SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/tennis/{tour}/scoreboard"
HEADSHOT_URL = "https://a.espncdn.com/i/headshots/tennis/players/full/{id}.png"
TOURS = ("ATP", "WTA")
# v2: each tournament keeps ESPN's whole place line ("place"), which finds its own mark and venue.
VERSION = "tennis-scoreboard-v3"
MAX_BYTES = 4 * 1024 * 1024
TTL_SECONDS = 5 * 60
MATCHES_KEPT = 16
SHOWN = 3
UNKNOWN_NAMES = {"", "tbd", "tba", "bye", "qualifier", "to be determined"}
LATE_ROUNDS = {"Quarterfinal", "Semifinal", "Final"}
RECENT_WINDOW = timedelta(hours=12)
# How long after its start a match in a kept reading may still be in play.
LIVE_WINDOW = timedelta(hours=6)
ROUNDS_ZH = {"Round 1": "第一轮", "Round 2": "第二轮", "Round 3": "第三轮", "Round 4": "第四轮", "Round of 16": "16强",
             "Quarterfinal": "1/4决赛", "Semifinal": "半决赛", "Final": "决赛", "Round Robin": "小组赛",
             "Group Stage": "小组赛"}
SLAMS = (("australian open", "澳大利亚网球公开赛"), ("roland garros|french open", "法国网球公开赛"),
         ("wimbledon", "温布尔登网球锦标赛"), ("us open", "美国网球公开赛"))
# Tour events by their Chinese name where the feed's is too long for the header and the logo too faint.
TOUR_EVENTS = (("clay court championship", "美国男子红土锦标赛"),)
FINALS = (("next gen atp finals", "ATP 新生代总决赛"), ("atp finals", "ATP 年终总决赛"), ("wta finals", "WTA 年终总决赛"))
THOUSANDS = (("indian wells|bnp paribas open", "印第安维尔斯大师赛"), ("miami", "迈阿密大师赛"),
             ("monte.?carlo", "蒙特卡洛大师赛"), ("mutua madrid|madrid open", "马德里大师赛"),
             (r"\bbnl\b|d'italia|italian open|rome masters", "罗马大师赛"),
             ("canadian open|national bank|banque nationale|canada", "加拿大大师赛"), ("cincinnati", "辛辛那提大师赛"),
             ("shanghai", "上海大师赛"), ("paris", "巴黎大师赛"), ("china open|beijing", "中国网球公开赛"),
             ("wuhan", "武汉网球公开赛"), ("qatar|doha", "多哈公开赛"), ("dubai", "迪拜网球锦标赛"))


SLAM_KEYS = (("australian open", "australian_open"), ("roland garros|french open", "roland_garros"),
             ("wimbledon", "wimbledon"), ("us open", "us_open"))
# The 500-level events of each tour (the rest below the 1000s are 250s).
ATP_500 = ("rotterdam|abn amro|dallas|rio open|mexican open|acapulco|abierto mexicano|dubai|qatar|doha|barcelona|munich|"
           "bmw open|queen|halle|terra wortmann|hamburg|washington|citi open|china open|beijing|japan open|tokyo|basel|"
           "swiss indoors|vienna|erste bank")
WTA_1000 = (r"qatar|doha|dubai|indian wells|bnp paribas|miami|mutua madrid|madrid open|\bbnl\b|d'italia|italian open|"
            r"rome masters|canadian|national bank|banque nationale|cincinnati|china open|beijing|wuhan")
WTA_500 = ("brisbane|adelaide|abu dhabi|linz|charleston|credit one|stuttgart|porsche|berlin|queen|bad homburg|eastbourne|"
           "washington|citi open|monterrey|san diego|seoul|korea open|pan pacific|toray|tokyo|ningbo|strasbourg|"
           "guadalajara|zhengzhou")
# The bundled official marks: the Grand Slams' logos, the ATP Finals' logo and the tours' own tier
# stamps and tags.
MARKS = {"australian_open", "roland_garros", "wimbledon", "us_open"}
# The place beside a tournament's name by its official logo, matched in ESPN's venue line: the host
# city's own logo where ESPN names only the city (Paris), else the venue's (assets/logos).
PLACE_MARKS = (("indian wells", "tennis_place_indian_wells"), ("inalpi|turin|torino", "tennis_place_inalpi_arena"),
               ("paris", "tennis_place_paris"))
# ESPN's court names in Chinese; a named stadium ("Rod Laver Arena") keeps its own name.
CENTRE_COURT = re.compile(r"central|cent(?:er|re)(?: court)?|court central|pista central|cancha central", re.I)
NUMBERED_COURT = re.compile(r"court (\d{1,2})", re.I)


def court_zh(name):
    """ESPN's court name for the match's label: "中央球场", "3号场", else the name as it is."""
    text = str(name or "").strip()
    if CENTRE_COURT.fullmatch(text):
        return "中央球场"
    numbered = NUMBERED_COURT.fullmatch(text)
    return f"{int(numbered.group(1))}号场" if numbered else text


def _city(place):
    """The tournament's city from ESPN's place line, which may lead with a court ("Central, Angers,
    France"): the court belongs to a match, not to the tournament."""
    parts = [part.strip() for part in str(place or "").split(",") if part.strip()]
    if len(parts) > 2 and court_zh(parts[0]) != parts[0]:
        parts = parts[1:]
    return parts[0][:30] if parts else ""


def _champion(raw, tour):
    """The tour's last singles winner, as ESPN names them on the tournament."""
    singles = "womens-singles" if tour == "WTA" else "mens-singles"
    for winner in raw.get("previousWinners") or []:
        kind = winner.get("type") if isinstance(winner, dict) else None
        if isinstance(kind, dict) and kind.get("slug") == singles:
            return str(winner.get("displayName") or "")[:36]
    return ""


def place_mark(tournament):
    """The bundled logo naming the tournament's place: its venue's own (tennis_events.VENUE_MARKS), else
    the city's or venue's matched in ESPN's venue line (tennis_place_paris ...), or None."""
    event = tennis_events.event_for(tournament)
    if event and event.get("venue_mark"):
        return event["venue_mark"]
    text = str((tournament or {}).get("city") or "").lower()
    return next((key for pattern, key in PLACE_MARKS if re.search(pattern, text)), None)


def tournament_category(tournament):
    """"australian_open" / "roland_garros" / "wimbledon" / "us_open" for a Grand Slam, "finals" for
    the year-end Finals, else the tour's tier: "1000", "500" or "250"."""
    tournament = tournament or {}
    name = str(tournament.get("name") or "").lower()
    slam = next((key for pattern, key in SLAM_KEYS if re.search(pattern, name)), None)
    if slam:
        return slam
    if _match_name(name, FINALS):
        return "finals"
    if tournament.get("tour") == "WTA":
        if re.search(r"\b(?:limoges|wta 125)\b", name):
            return "125"
        if re.search(WTA_1000, name) or "1000" in name:
            return "1000"
        return "500" if re.search(WTA_500, name) else "250"
    # Dubai, Doha and Beijing are 1000s for the women only.
    if re.search(ATP_500, name):
        return "500"
    return "1000" if _match_name(name, THOUSANDS) or re.search(r"masters|1000", name) else "250"


def tournament_mark(tournament):
    """The bundled official mark naming the tournament: a Grand Slam's logo, else the event's own logo
    (tennis_events), else the ATP Finals' logo or the tour's tier stamp or tag (tennis_atp_1000 /
    tennis_wta_250 ...); None for a WTA Finals without its own."""
    category = tournament_category(tournament)
    tour = "wta" if (tournament or {}).get("tour") == "WTA" else "atp"
    if category in MARKS:
        return f"tennis_{category}"
    event = tennis_events.event_for(tournament)
    if event and event["mark"]:
        return event["mark"]
    if category == "finals":
        return "tennis_atp_finals" if tour == "atp" else None
    if category == "125":
        return "wta"
    return f"tennis_{tour}_{category}"


def _date(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _match_name(name, table):
    text = str(name or "").lower()
    return next((zh for pattern, zh in table if re.search(pattern, text)), "")


def tournament_tier(tournament):
    category = tournament_category(tournament)
    if (tournament or {}).get("major") or category in MARKS or category == "finals":
        return "A"
    return "B" if category == "1000" else "C"


def tournament_zh(name):
    if re.search(r"\blimoges\b", str(name or ""), re.I):
        return "利摩日公开赛"
    return _match_name(name, SLAMS) or _match_name(name, FINALS) or _match_name(name, THOUSANDS + TOUR_EVENTS)


def _player(raw):
    athlete = raw.get("athlete") if isinstance(raw.get("athlete"), dict) else {}
    flag = athlete.get("flag") if isinstance(athlete.get("flag"), dict) else {}
    seed = (raw.get("curatedRank") or {}).get("current") if isinstance(raw.get("curatedRank"), dict) else None
    sets, sets_won = [], []
    for line in raw.get("linescores") or []:
        if isinstance(line, dict) and isinstance(line.get("value"), (int, float)):
            tiebreak = line.get("tiebreak")
            sets.append([int(line["value"]), int(tiebreak) if isinstance(tiebreak, (int, float)) else None])
            # ESPN's own mark of who took the set: a short set (first to four) is won below six games.
            sets_won.append(line.get("winner") is True)
    player_id = str(raw.get("id") or "")
    return {"id": player_id, "name": str(athlete.get("displayName") or "TBD")[:36],
            "short": str(athlete.get("shortName") or athlete.get("displayName") or "TBD")[:24],
            "country": str(flag.get("alt") or "")[:30], "flag": str(flag.get("href") or ""),
            "headshot": HEADSHOT_URL.format(id=player_id) if player_id.isdigit() else "",
            "seed": seed if isinstance(seed, int) and 0 < seed < 99 else None, "winner": bool(raw.get("winner")),
            "sets": sets, "sets_won": sets_won, "serving": raw.get("possession") is True, "order": raw.get("order") or 0}


def _match(raw):
    status = (raw.get("status") or {}).get("type") or {}
    round_name = str((raw.get("round") or {}).get("displayName") or "")
    note = next((item.get("text") for item in raw.get("notes") or [] if isinstance(item, dict) and item.get("text")), "")
    players = sorted((_player(item) for item in raw.get("competitors") or [] if isinstance(item, dict)),
                     key=lambda player: player["order"])
    venue = raw.get("venue") if isinstance(raw.get("venue"), dict) else {}
    court = str(venue.get("court") or "").strip()[:30]
    return {"round": round_name, "round_zh": ROUNDS_ZH.get(round_name, round_name), "date": str(raw.get("date") or ""),
            "state": str(status.get("state") or "pre"), "detail": str(status.get("detail") or "")[:40],
            "note": str(note or "")[:120], "court": court, "court_zh": court_zh(court),
            "players": [{key: value for key, value in player.items() if key != "order"} for player in players[:2]]}


def _scheduled_start(match):
    """A draw date can be a placeholder until the order of play is announced."""
    if re.search(r"\b(?:TBD|TBA)\b", str(match.get("detail") or ""), re.I):
        return None
    return _date(match.get("date"))


def _playable(match, now, fresh=True):
    """Apply the same rules before the cache limit and when reading an older draw. A kept reading
    (not ``fresh``) never says that a match ended."""
    players = match.get("players") or []
    if len(players) != 2 or any(str(p.get("name") or "").strip().casefold() in UNKNOWN_NAMES for p in players):
        return False
    # ESPN also marks canceled fixtures as "post", sometimes days before the round.
    if re.search(r"\bcancell?ed\b", str(match.get("detail") or ""), re.I):
        return False
    start = _date(match.get("date"))
    if match.get("state") == "pre":
        # Allow for late starts, but do not keep promoting yesterday's unplayed match.
        return not now or not start or start >= now - RECENT_WINDOW
    if match.get("state") == "post":
        if now and start and start > now:
            return False
        # A walkover can have a winner without any set scores.
        return any(p.get("winner") or p.get("sets") for p in players)
    return match.get("state") == "in" and (fresh or not start or now < start + LIVE_WINDOW)


def _ordered(matches):
    """Lead with live play and the next start. Keep a slot for the latest result when possible."""
    live = [m for m in matches if m["state"] == "in"]
    ahead = sorted((m for m in matches if m["state"] == "pre"),
                   key=lambda m: _scheduled_start(m) or datetime.max.replace(tzinfo=timezone.utc))
    done = sorted((m for m in matches if m["state"] == "post"),
                  key=lambda m: _date(m["date"]) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    starts = max(1, SHOWN - len(live) - 1)
    return live + ahead[:starts] + done[:1] + ahead[starts:] + done[1:]


def parse_scoreboard(payload, tour, now=None):
    """Each tournament's main draw singles of ``tour``, bounded after choosing the most useful
    matches."""
    tournaments = []
    other_tour = "men" if tour == "WTA" else "women"
    for raw in (payload or {}).get("events") or [] if isinstance(payload, dict) else []:
        if not isinstance(raw, dict):
            continue
        matches = []
        for group in raw.get("groupings") or []:
            name = str(((group or {}).get("grouping") or {}).get("displayName") or "")
            if "singles" not in name.lower() or name.lower().startswith(other_tour):
                continue
            for item in group.get("competitions") or []:
                if isinstance(item, dict) and not str((item.get("round") or {}).get("displayName") or "").startswith("Qualifying"):
                    match = _match(item)
                    if _playable(match, now):
                        matches.append(match)
        if not matches:
            continue
        if len(matches) > MATCHES_KEPT:
            matches = _ordered(matches)[:MATCHES_KEPT]
        matches.sort(key=lambda match: _date(match["date"]) or datetime.min.replace(tzinfo=timezone.utc))
        venue = raw.get("venue") if isinstance(raw.get("venue"), dict) else {}
        tournament = {"id": str(raw.get("id") or ""), "tour": tour, "name": str(raw.get("name") or "")[:60],
                      "city": _city(venue.get("displayName")),
                      "place": str(venue.get("displayName") or "").strip()[:80], "champion": _champion(raw, tour),
                      "start": str(raw.get("date") or ""), "end": str(raw.get("endDate") or ""),
                      "major": bool(raw.get("major")), "matches": matches}
        tournament["name_zh"] = tournament_zh(tournament["name"])
        tournament["tier"] = tournament_tier(tournament)
        tournaments.append(tournament)
    return {"tour": tour, "tournaments": tournaments}


def _rank(tournament):
    live = any(match["state"] == "in" for match in tournament["matches"])
    return (live, {"A": 3, "B": 2, "C": 1}.get(tournament.get("tier"), 0))


def _columns(tours, picked):
    """Use both tours, a second event on the same tour, or the next matches of one draw."""
    columns = [dict(entry, tour=tour) for tour, entry in picked.items()]
    if len(columns) != 1:
        return columns
    tour, first = columns[0]["tour"], columns[0]["tournament"]
    if len(tours[tour]) > 1:
        other = tours[tour][1]
        columns.append({"tour": tour, "tournament": other, "shown": _ordered(other["matches"])[:SHOWN]})
    else:
        more = _ordered(first["matches"])[SHOWN:2 * SHOWN]
        if more:
            columns.append({"tour": tour, "tournament": first, "shown": more, "continued": True})
    return columns


def card_columns(card):
    """The card's columns ({"tour", "tournament", "shown"[, "continued"]}); from its tours for a card
    built without them."""
    card = card or {}
    tours = card.get("tours") or {}
    return card.get("columns") or [dict(tours[tour], tour=tour) for tour in TOURS if tour in tours]


def build_card(tours, now, *, fresh=True):
    """{"sport": "TENNIS", "status", "tours": {tour: {"tournament", "shown"}}, "columns": [...]} or
    None: "tours" is each tour's main tournament, "columns" what the panel draws (_columns)."""
    now = now.astimezone(timezone.utc)
    available, picked = {}, {}
    for tour in TOURS:
        events = []
        for event in ((tours or {}).get(tour) or {}).get("tournaments") or []:
            matches = [match for match in event["matches"] if _playable(match, now, fresh)]
            if matches:
                events.append(dict(event, matches=matches, name_zh=tournament_zh(event.get("name")) or event.get("name_zh")))
        if events:
            available[tour] = sorted(events, key=_rank, reverse=True)
            tournament = available[tour][0]
            picked[tour] = {"tournament": tournament, "shown": _ordered(tournament["matches"])[:SHOWN]}
    if not picked:
        return None
    columns = _columns(available, picked)
    shown = [match for column in columns for match in column["shown"]]
    if any(match["state"] == "in" for match in shown):
        status = "LIVE"
    elif not any(match["state"] == "pre" for match in shown) or any(
            match["state"] == "post" and (_date(match["date"]) or now) >= now - RECENT_WINDOW for match in shown):
        status = "RECENT"
    else:
        status = "NEXT"
    return {"sport": "TENNIS", "status": status, "tours": picked, "columns": columns}


def _tour_score(tournament, now):
    tier = tournament.get("tier") or "C"
    matches = tournament["matches"]
    live = [match for match in matches if match["state"] == "in"]
    if any(match["round"] in LATE_ROUNDS for match in live) or (live and tier in ("A", "B")):
        return event_ranking.score("live", None, now, tier)
    scores = []
    ahead = [start for match in matches if match["state"] == "pre" and (start := _scheduled_start(match))]
    if ahead:
        scores.append(event_ranking.score("scheduled", min(ahead), now, tier))
    done = [_date(match["date"]) for match in matches if match["state"] in ("post", "in") and _date(match["date"])]
    if done:
        latest = max(done)
        scores.append(event_ranking.score("final", latest, now, tier, end=latest + timedelta(hours=2)))
    return max(scores, default=0.0)


def candidate(card, now):
    if not card:
        return None
    score = max(_tour_score(entry["tournament"], now) for entry in card["tours"].values())
    return {"kind": "extra", "key": "TENNIS", "card": card, "score": score, "order": 8}


def load_card(plugin, settings, now):
    now = now.astimezone(timezone.utc)

    def read(client, deadline, tour):
        # A Slam's board is large: it is let go before the other tour's is asked for.
        response = client.request_json("GET", SCOREBOARD_URL.format(tour=tour.lower()),
                                       timeout=extra_feeds.remaining(deadline), max_bytes=MAX_BYTES)
        return parse_scoreboard(response.data, tour, now)

    def fetch(client, deadline):
        data = {}
        for tour in TOURS:
            try:
                data[tour] = read(client, deadline, tour)
            except TaskCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - one tour alone still fills the panel.
                logger.warning("%s scoreboard unavailable: %s", tour, type(exc).__name__)
        if not data:
            raise ValueError("no tennis scoreboard answered")
        return data

    data, state = extra_feeds.load(plugin, settings, "tennis", VERSION, fetch, TTL_SECONDS, now, label="ESPN TENNIS")
    return build_card(data, now, fresh=not state.endswith("STALE")), state


def prepare_display(plugin, settings, card, now):
    """Only the chosen panel needs portraits and prices. A failed optional feed keeps the score."""
    columns = card_columns(card)
    if not columns:
        return
    for label, load, target in (("prices", tennis_markets.attach_prices, columns), ("photos", attach_photos, card)):
        try:
            load(plugin, settings, target, now)
        except TaskCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - independent of the scoreboard.
            logger.warning("Tennis %s unavailable: %s", label, type(exc).__name__)


def attach_photos(plugin, settings, card, now):
    """Attach an identified portrait for each shown player. The scoreboard can still use ESPN."""
    shown = [(column["tour"], player) for column in card_columns(card) for match in column["shown"]
             for player in match["players"]]
    photos = tennis_photos.official_photos(plugin, settings, [dict(player, tour=tour) for tour, player in shown], now)
    for tour, player in shown:
        player["photo"] = photos.get(f"{tour}:{tennis_photos.name_key(player.get('name'))}", "")
