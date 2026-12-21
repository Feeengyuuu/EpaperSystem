"""窗外此刻's sources: small keyless feeds, each fetched and cached on its own.

A 湾区之窗 (live stills; the pictures are fetched by the plugin, this module names and judges them):
  ALERTCalifornia's fire-watch cameras (cameras.alertcalifornia.org/public-camera-data/<stream>/
  latest-frame.jpg answers 302 to a dated JPEG on the same host, whose name carries the time it was
  taken), Lick Observatory's HamCam and Yosemite Conservancy's Half Dome camera. NDBC's buoy camera
  (a 2880 x 300 strip of six views) was looked at and left out: too thin for the slot.
B 赛场: Tencent Sports' matchUnion/list, one request per competition (CBA, snooker, WTT, BWF). The
  interface is undocumented. What its samples of 2026-12-10/11 showed: ``startTime`` is Beijing
  time; ``matchPeriod`` is "0" before a match (``quarter`` "未开始"), "1" while it is played
  (``quarter`` the running period, "第1局"; ``quarterTime`` was empty in badminton), "2" once it
  is over (``quarter`` stays at the last period played, "第4节" or "第1局", or is empty) and "6" for
  a match put off without a date ("比赛待定"). ``livePeriod`` follows it, and turns "1" a few
  minutes before ``matchPeriod`` does (``quarter`` "进行中" meanwhile). Anything else is skipped.
  A CBA row is filled in from two more answers by its ``mid``: kbs/matchStat (before the game both
  clubs' latest results and their last meetings; during and after it each side's top scorer with a
  portrait) and match/detail (``leftTeamDesc`` "主/排名第3": the club's place in the table). The
  other three name players, of whom Tencent gives no portrait and no record: a player's last match
  is read from the same list, and a portrait is asked of Chinese Wikipedia, taken only when the
  page's description names the player's sport ("雨果" alone is Victor Hugo).
C 电台此刻: KEXP's plays, KCRW's tracklist, BBC Radio 6 Music's latest segments, NTS's live
  channels and SomaFM's Groove Salad songs.
D 湾区吃什么: Eater SF's Atom feed, San Francisco's mobile food schedule and its restaurant
  inspections (Socrata, data.sf.gov; the inspections carry rows dated years ahead, so every
  request bounds its dates).
E Tahoe 雪况: the Sierra Avalanche Center's danger rating and forecast (api.avalanche.org), NRCS
  SNOTEL snow depths, temperatures and snow water at three ski-area stations, the National Weather
  Service's snowfall forecast for the crest above Olympic Valley, and NOHRSC's modelled snow-depth map.

Every fetcher returns a small normalised dict and raises on anything it cannot read, so a failing
provider only quiets its own block.
"""

from __future__ import annotations

import html
import json
import math
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import feedparser
import requests
from PIL import ImageChops, ImageFilter, ImageStat

from utils.http_client import HttpClientError, get_http_client


PACIFIC = ZoneInfo("America/Los_Angeles")
BEIJING = ZoneInfo("Asia/Shanghai")
USER_AGENT = "InkyPi OutsideNow/1.0 (personal e-paper display)"
REQUEST_TIMEOUT = (3, 8)
JSON_MAX_BYTES = 256 * 1024
ASSETS = Path(__file__).resolve().parent / "assets"


def local_now(now=None, zone=PACIFIC):
    value = now or datetime.now(zone)
    return value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)


def device_zone(name):
    """The device's configured time zone, Pacific when it names none the system knows."""
    try:
        return ZoneInfo(str(name)) if name else PACIFIC
    except (ZoneInfoNotFoundError, ValueError):
        return PACIFIC


def parse_time(value):
    """An ISO time as an aware UTC datetime (a naive one is taken as UTC), or None."""
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat() if moment else None


def _clean(text, limit=120):
    value = html.unescape(str(text or ""))
    value = re.sub(r"<[^>]+>", " ", value)
    return " ".join(value.split())[:limit].strip()


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _get(url, context, *, kind="json", max_bytes=JSON_MAX_BYTES, params=None, headers=None):
    context.raise_if_cancelled()
    request = {"context": context, "timeout": REQUEST_TIMEOUT, "max_bytes": max_bytes, "params": params,
               "headers": {"User-Agent": USER_AGENT, **(headers or {})}}
    client = get_http_client()
    if kind == "json":
        data = client.request_json("GET", url, **request).data
    else:
        data = client.request_text("GET", url, **request).data
    context.raise_if_cancelled()
    return data


# --- A 湾区之窗 ------------------------------------------------------------------------------------

ALERT_HOST = "cameras.alertcalifornia.org"
ALERT_FRAME = "https://" + ALERT_HOST + "/public-camera-data/{stream}/latest-frame.jpg"
STILL_HOSTS = ("mthamilton.ucolick.org", "pixelcaster.com")
_STREAM = re.compile(r"^[A-Za-z0-9-]{3,48}$")
# The dated JPEG a camera's latest-frame address redirects to: .../image/2026-12-11T00/2026-12-11T00-32-25_000Z-ff72.jpg
_ALERT_STAMP = re.compile(r"/(\d{4})-(\d{2})-(\d{2})T(\d{2})-(\d{2})-(\d{2})_\d+Z")
# San Francisco, for telling day from night; the sun this far under the horizon is night.
BAY = (37.77, -122.42)
NIGHT_ELEVATION = -4.0
# A frame judged on a small grey copy of its view. Night without lights, a lens cap or a dead feed
# is dark all over; fog, a white-out or a blank card has nearly no variation. A night view of city
# lights is dark on average but keeps bright points, and so passes.
PROBE_SIZE = (64, 36)
DARK_MEAN = 16.0
DARK_PEAK = 70
FLAT_SPREAD = 9.0
# Fog and haze keep a soft gradient but no detail: the mean difference between the view (grey,
# 256 x 144) and its own blur. The fogged views of 2026-12-10 measured 0.85-1.1, the clear ones
# 2.2-10. Only a bright frame is judged this way: a night view is dark between its lights.
DETAIL_SIZE = (256, 144)
FOG_DETAIL = 1.5
FOG_MEAN = 60.0
# Fog at night through an infrared camera is grainy (the grain reads as detail) but stays an even
# grey with no light in it: the three fogged night views of 2026-12-10/11 had a mean of 75-85, a
# spread of 11-18 and a brightest percent of 100-129; a hazy city at dusk had a spread of 25.
GREY_SPREAD = 20.0
GREY_PEAK = 135
CARD_DETAIL = 4.0
# A card in place of the picture ("camera offline"): a few flat tones and little else.
CARD_TONES = 6
CARD_SHARE = 0.92
# A still older than this is not "now": the page shows it only as the last frame it has.
FRAME_FRESH_SECONDS = 45 * 60


def load_views(path=None):
    """The shortlist of views (assets/views.json): [{id, kind, url, name, place, crop, night}]."""
    try:
        raw = json.loads((path or ASSETS / "views.json").read_text(encoding="utf-8")).get("views") or []
    except (OSError, ValueError, AttributeError):
        return []
    views = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("id") or not item.get("name"):
            continue
        if item.get("kind") == "alert":
            if not _STREAM.match(str(item.get("stream") or "")):
                continue
            url = ALERT_FRAME.format(stream=item["stream"])
        else:
            url = safe_still_url(item.get("url"))
            if not url:
                continue
        crop = item.get("crop") if isinstance(item.get("crop"), list) and len(item["crop"]) == 2 else [0, 0]
        views.append({"id": str(item["id"]), "kind": "alert" if item.get("kind") == "alert" else "still",
                      "url": url, "name": str(item["name"]), "place": str(item.get("place") or ""),
                      "crop": (max(0.0, min(0.3, float(crop[0]))), max(0.0, min(0.3, float(crop[1])))),
                      "night": bool(item.get("night"))})
    return views


def safe_still_url(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.hostname in STILL_HOSTS and not parts.username else None


def same_host_redirects(host, limit=1):
    """A ``requests`` response hook that lets a request follow at most ``limit`` redirects, and
    only to https addresses on ``host``: a camera's latest-frame address answers 302 to its dated
    JPEG on the same host, and nothing else is followed."""
    followed = []

    def hook(response, *_args, **_kwargs):
        if getattr(response, "is_redirect", False):
            target = urlsplit(urljoin(str(response.url), str(response.headers.get("Location") or "")))
            followed.append(target.hostname)
            if target.scheme != "https" or target.hostname != host or target.username or len(followed) > limit:
                raise requests.exceptions.TooManyRedirects("camera redirect leaves its host")
        return response

    return hook


def frame_taken(view, final_url, headers):
    """When a still was taken (UTC): ALERTCalifornia names its JPEG by the time, the others say
    it in Last-Modified. None when neither does."""
    match = _ALERT_STAMP.search(str(final_url or "")) if view.get("kind") == "alert" else None
    if match:
        try:
            return datetime(*(int(part) for part in match.groups()), tzinfo=timezone.utc)
        except ValueError:
            return None
    value = (headers or {}).get("Last-Modified") or (headers or {}).get("last-modified")
    try:
        stamp = parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None
    if stamp is None or stamp.year < 2000:
        return None
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def view_window(image, view):
    """The frame without the bars and logos burned into its top and bottom."""
    width, height = image.size
    top, bottom = view.get("crop") or (0, 0)
    return image.crop((0, round(height * top), width, height - round(height * bottom)))


def frame_fault(image):
    """Why a view cannot be shown: "dark" (night without lights, a dead feed), "flat" (fog, a
    white-out, a blank frame) or "card" (a notice in place of the picture); "" for a usable view."""
    small = image.convert("L").resize(PROBE_SIZE)
    stat = ImageStat.Stat(small)
    counts = small.histogram()
    total = sum(counts) or 1
    peak = next((level for level in range(255, -1, -1) if sum(counts[level:]) >= total * 0.01), 0)
    if stat.mean[0] < DARK_MEAN and peak < DARK_PEAK:
        return "dark"
    if stat.stddev[0] < FLAT_SPREAD:
        return "flat"
    if stat.mean[0] >= FOG_MEAN and stat.stddev[0] < GREY_SPREAD and peak < GREY_PEAK:
        return "flat"
    tones = sorted((sum(counts[start:start + 8]) for start in range(0, 256, 8)), reverse=True)
    card = sum(tones[:CARD_TONES]) >= total * CARD_SHARE and tones[0] >= total * 0.5
    if stat.mean[0] >= FOG_MEAN or card:
        fine = image.convert("L").resize(DETAIL_SIZE)
        detail = ImageStat.Stat(ImageChops.difference(fine, fine.filter(ImageFilter.GaussianBlur(3)))).mean[0]
        if stat.mean[0] >= FOG_MEAN and detail < FOG_DETAIL:
            return "flat"
        # A city before dawn is half one dark tone too (Sutro Tower, 2026-12-11 05:55), but its
        # lights are fine detail all over (6-7.5); a notice is flat but for its lettering.
        if card and detail < CARD_DETAIL:
            return "card"
    return ""


def sun_elevation(moment, place=BAY):
    """The sun's height over the horizon at ``place`` in degrees (to about a degree: no equation
    of time), enough to tell day from night."""
    utc = moment.astimezone(timezone.utc)
    day = utc.timetuple().tm_yday + utc.hour / 24
    declination = math.radians(-23.44) * math.cos(2 * math.pi * (day + 10) / 365)
    hour_angle = math.radians((utc.hour + utc.minute / 60 + place[1] / 15 - 12) * 15)
    latitude = math.radians(place[0])
    return math.degrees(math.asin(math.sin(latitude) * math.sin(declination)
                                  + math.cos(latitude) * math.cos(declination) * math.cos(hour_angle)))


def is_night(moment):
    return sun_elevation(moment) < NIGHT_ELEVATION


def view_order(views, slot, night):
    """The views in the order to try them for this ten-minute ``slot``: the list turned by the
    slot, so the lead changes every slot and comes round only after all the others; after dark the
    views with city lights go first, in the same turn."""
    if not views:
        return []
    start = slot % len(views)
    turned = views[start:] + views[:start]
    if night:
        lit = [view for view in views if view["night"]]
        start = slot % len(lit) if lit else 0
        lit = lit[start:] + lit[:start]
        turned = lit + [view for view in turned if not view["night"]]
    return turned


# --- B 赛场 ----------------------------------------------------------------------------------------

MATCHES = "https://matchweb.sports.qq.com/matchUnion/list"
MATCH_MAX_BYTES = 768 * 1024
# The competitions in the page's order: column id -> (key, the tag the row wears).
COMPETITIONS = {"100008": ("cba", "CBA"), "100979": ("wtt", "乒乓"), "100506": ("bwf", "羽毛球"),
                "100607": ("snooker", "斯诺克")}
MATCH_IMAGE_HOST = re.compile(r"^sports\d*\.gtimg\.com$")
# Tencent's flag for China: its players' matches are the ones this household follows first.
CHINA_FLAG = "/nationalFlag/26.png"
MATCH_STATES = {"0": "upcoming", "1": "live", "2": "finished"}
_LABELS = ("CBA", "WCBA", "WTT", "BWF", "斯诺克")
SOON_SECONDS = 12 * 3600
RESULT_SECONDS = 24 * 3600
# A match still "upcoming" this long after its start has begun, whatever its state says.
STARTED_GRACE = 20 * 60
KEPT_PER_STATE = 10
MATCH_ROWS = 4
PER_COMPETITION = 2


def safe_match_image(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not MATCH_IMAGE_HOST.match(parts.hostname or "") or parts.username:
        return None
    return url


def match_stage(desc):
    """How late in its competition a match is, from its description: 5 a final, 4 a semi-final,
    3 a quarter-final, 2 a round of 16, 1 anything else ("总决赛" is the event's name, not a round)."""
    text = str(desc or "").replace("总决赛", "")
    for mark, rank in (("半决赛", 4), ("1/4决赛", 3), ("1/8决赛", 2), ("决赛", 5)):
        if mark in text:
            return rank
    return 1


def short_stage(desc):
    """"CBA常规赛第11轮" -> "常规赛第11轮": the row's tag already names the competition."""
    text = _clean(desc, 40)
    for label in _LABELS:
        if text.upper().startswith(label):
            return text[len(label):].strip() or text
    return text


def _beijing(value):
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=BEIJING)
    except (TypeError, ValueError):
        return None


_EVENT_STAGE = re.compile(r"(.+?)(第\d+轮|1/\d+决赛|小组赛|半决赛|决赛)$")


def _event_stage(desc):
    # 总决赛 is a competition name. The discipline (e.g. 女双) must stay with the event.
    stage = _EVENT_STAGE.fullmatch(desc)
    if stage and not desc.endswith("总决赛"):
        return stage[1], stage[2]
    return desc, ""


def _previous_rounds(match, played):
    """Join prior rounds by event, discipline and player or pair, even across midnight."""
    event, current = _event_stage(match["desc"])
    if not event:
        return "", []
    rounds = {}
    for row in played:  # newest first
        if row["start"] >= match["start"] or min(row["home_score"], row["away_score"]) < 0:
            continue
        if not {row["home"], row["away"]}.intersection((match["home"], match["away"])):
            continue
        other_event, stage = _event_stage(row["desc"])
        repeated = stage in ("小组赛", "")
        if other_event != event or (not repeated and stage == current):
            continue
        date = parse_time(row["start"]).astimezone(BEIJING).date() if repeated else None
        label = stage or date.strftime("%m/%d")
        for side in ("home", "away"):
            name = match[side]
            if name not in (row["home"], row["away"]):
                continue
            then = "home" if name == row["home"] else "away"
            player, earlier = match["_players"][side], row["_players"][then]
            if player and earlier and player != earlier:
                continue
            entry = rounds.setdefault((stage, date), {"round": label})
            entry.setdefault(side, last_result(row, name))
    recent = list(rounds.values())[:3]
    return current, recent[::-1]


def normalize_matches(payload, now, *, individual=False):
    """Tencent's day-grouped list as {"matches": [...]}: what is being played, the next matches and
    the latest results. Keep the window page's favourites and the dashboard's nearest starts
    and newest results in the same bounded cache. ValueError for an answer that is no match list."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or (isinstance(payload, dict) and payload.get("code") not in (0, "0", None)):
        raise ValueError("Tencent returned no match list")
    now = now.astimezone(timezone.utc)
    matches = []
    for rows in data.values():
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            start = _beijing(row.get("startTime"))
            home, away = _clean(row.get("leftName"), 24), _clean(row.get("rightName"), 24)
            state = MATCH_STATES.get(str(row.get("matchPeriod", "")).strip(), "other")
            if start is None or not home or not away or state == "other":
                continue
            started = (now - start).total_seconds()
            if state == "finished" and started < 0:
                state = "upcoming"
            home_score, away_score = _int(row.get("leftGoal")), _int(row.get("rightGoal"))
            if state == "upcoming" and (str(row.get("livePeriod") or "").strip() == "1"
                                        or (started > STARTED_GRACE and (home_score or away_score))):
                state = "live"
            period = _clean(row.get("quarter"), 12)
            clock = _clean(row.get("quarterTime"), 8)
            badges = [str(row.get("leftBadge") or ""), str(row.get("rightBadge") or "")]
            matches.append({
                "id": _clean(row.get("mid"), 40), "desc": short_stage(row.get("matchDesc")),
                "stage": match_stage(row.get("matchDesc")), "start": _iso(start), "state": state,
                "home": home, "away": away, "home_score": home_score, "away_score": away_score,
                "home_badge": safe_match_image(badges[0]), "away_badge": safe_match_image(badges[1]),
                "china": any(CHINA_FLAG in badge for badge in badges),
                "period": "" if period in ("未开始", "比赛待定", "进行中") else period,
                "clock": "" if clock in ("00:00", "0:00") else clock,
            })
            if individual:
                matches[-1]["_players"] = {"home": _int(row.get("leftId")), "away": _int(row.get("rightId"))}

    def favour(match):
        return (-int(match["china"]), -match["stage"])

    def keep(rows, newest_first):
        if len(rows) <= KEPT_PER_STATE:
            return rows
        # The combined page can use up to four favourites. A single sport can
        # need the focus plus four more in time order, even on a busy day.
        nearest = sorted(rows, key=lambda m: m["start"], reverse=newest_first)[:MATCH_ROWS + 1]
        priority = rows[:MATCH_ROWS] + nearest
        return sorted(rows, key=lambda m: m not in priority)[:KEPT_PER_STATE]

    # Each side's last match in this list (the same event's round before, mostly): who, how it went.
    played = sorted((m for m in matches if m["state"] == "finished" and m["home_score"] is not None
                     and m["away_score"] is not None and m["home_score"] != m["away_score"]),
                    key=lambda m: m["start"], reverse=True)
    if individual:
        # Older fixtures supply history only. They must not revive an abandoned live listing.
        today = now.astimezone(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = _iso(today - timedelta(days=2))
        matches = [match for match in matches if match["start"] >= cutoff]

    live = sorted((m for m in matches if m["state"] == "live"), key=lambda m: (favour(m), m["start"]))
    grace_edge = _iso(now - timedelta(seconds=STARTED_GRACE))
    upcoming = sorted((m for m in matches if m["state"] == "upcoming" and m["start"] >= grace_edge),
                      key=lambda m: m["start"])
    soon_edge = _iso(now + timedelta(seconds=SOON_SECONDS))
    soon = sorted((m for m in upcoming if m["start"] <= soon_edge), key=lambda m: (favour(m), m["start"]))
    later = [m for m in upcoming if m["start"] > soon_edge]
    result_edge = _iso(now - timedelta(seconds=RESULT_SECONDS))
    finished = sorted((m for m in matches if m["state"] == "finished" and m["start"] >= result_edge),
                      key=lambda m: (favour(m), [-ord(char) for char in m["start"]]))
    kept = keep(live, True) + keep(soon, False) + later[:MATCH_ROWS + 1] + keep(finished, True)
    for match in kept:
        if individual:
            match["round_label"], match["rounds"] = _previous_rounds(match, played)
            for side in ("home", "away"):
                match[f"{side}_last"] = next((r[side] for r in reversed(match["rounds"]) if side in r), None)
            continue
        for side in ("home", "away"):
            match[f"{side}_last"] = next((last_result(earlier, match[side]) for earlier in played
                                          if earlier["start"] < match["start"]
                                          and match[side] in (earlier["home"], earlier["away"])), None)
    if individual:
        for match in kept:
            del match["_players"]
    return {"matches": kept}


def last_result(match, name):
    """A finished ``match`` as ``name`` saw it: {"won", "score" (own figure first), "opponent"}."""
    own, other = ("home", "away") if match["home"] == name else ("away", "home")
    return {"won": match[f"{own}_score"] > match[f"{other}_score"],
            "score": f"{match[f'{own}_score']}-{match[f'{other}_score']}", "opponent": match[other]}


def fetch_matches(column, now, context):
    """Include the previous round for individual sports even after midnight in Beijing."""
    today = now.astimezone(BEIJING).date()
    sport = COMPETITIONS[column][0]
    lookback = {"snooker": 9, "wtt": 5, "bwf": 5}.get(sport, 1)
    params = {"today": today.isoformat(), "startTime": (today - timedelta(days=lookback)).isoformat(),
              "endTime": (today + timedelta(days=3)).isoformat(), "columnId": column, "index": 3, "isInit": "true"}
    payload = _get(MATCHES, context, params=params, max_bytes=MATCH_MAX_BYTES)
    return normalize_matches(payload, now, individual=sport in SPORT_WORDS)


def _valid_rounds(rows):
    if not isinstance(rows, list) or len(rows) > 3:
        return False
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("round"), str):
            return False
        for side in ("home", "away"):
            if side not in row:
                continue
            result = row[side]
            if not (isinstance(result, dict) and isinstance(result.get("won"), bool)
                    and isinstance(result.get("score"), str) and isinstance(result.get("opponent"), str)):
                return False
    return True


def valid_matches(data):
    return (isinstance(data, dict) and isinstance(data.get("matches"), list)
            and all(isinstance(row, dict) and isinstance(row.get("home"), str) and isinstance(row.get("away"), str)
                    and isinstance(row.get("id", ""), str) and isinstance(row.get("stage", 1), int)
                    and isinstance(row.get("start"), str) and _valid_rounds(row.get("rounds", []))
                    and all(row.get(field) is None or isinstance(row[field], int) for field in ("home_score", "away_score"))
                    for row in data["matches"]))


def _match_buckets(by_competition, now):
    """The same time windows and preferred players for both the combined and single-sport pages."""
    now = now.astimezone(timezone.utc)
    buckets = {"live": {}, "soon": {}, "result": {}, "next": {}}
    for key, matches in by_competition.items():
        for match in matches or []:
            start = parse_time(match.get("start"))
            if start is None:
                continue
            delta = (start - now).total_seconds()
            state = match.get("state")
            if state == "live":
                bucket = "live"
            elif state == "upcoming" and -STARTED_GRACE <= delta <= SOON_SECONDS:
                bucket = "soon"
            elif state == "upcoming" and delta > SOON_SECONDS:
                bucket = "next"
            elif state == "finished" and -RESULT_SECONDS <= delta <= 0:
                bucket = "result"
            else:
                continue
            favour = (-int(bool(match.get("china"))), -int(match.get("stage") or 1))
            order = {"live": (favour, delta), "soon": (favour, delta), "next": (delta,), "result": (favour, -delta)}
            buckets[bucket].setdefault(key, []).append((order[bucket], {**match, "competition": key, "bucket": bucket}))
    for per_competition in buckets.values():
        for key in per_competition:
            per_competition[key] = [match for _order, match in sorted(per_competition[key], key=lambda item: item[0])]
    return buckets


def pick_matches(by_competition, now, rows=MATCH_ROWS):
    """The rows 赛场 shows, from {competition key: [match, ...]}: what is live first, then what
    starts within twelve hours, then the day's latest results; at most two rows a competition while
    another still has something to show. With room left (or nothing at all) each competition's next
    scheduled match follows, marked "next". Each row is the match with its "competition" and "bucket"."""
    buckets = _match_buckets(by_competition, now)
    buckets["next"] = {key: matches[:1] for key, matches in buckets["next"].items()}
    chosen, counts = [], {}
    for cap in (PER_COMPETITION, rows):
        for bucket in ("live", "soon", "result", "next"):
            depth = 0
            per_competition = buckets[bucket]
            while len(chosen) < rows and any(len(matches) > depth for matches in per_competition.values()):
                for key in by_competition:
                    matches = per_competition.get(key) or []
                    if len(chosen) >= rows or depth >= len(matches):
                        continue
                    match = matches[depth]
                    if match in chosen or counts.get(key, 0) >= cap:
                        continue
                    chosen.append(match)
                    counts[key] = counts.get(key, 0) + 1
                depth += 1
    rank = {"live": 0, "soon": 1, "result": 2, "next": 3}
    return sorted(chosen, key=lambda match: (rank[match["bucket"]],
                                             match["start"] if match["bucket"] != "result" else "",
                                             [-ord(char) for char in match["start"]]))


def competition_matches(key, matches, now):
    """The dashboard's timeline, in focus order. Preserve both sides of the
    schedule until layout assigns room to each, even on a busy match day."""
    buckets = _match_buckets({key: matches}, now)

    def start(row):
        return parse_time(row["start"])

    live = buckets["live"].get(key, [])
    upcoming = buckets["soon"].get(key, []) + buckets["next"].get(key, [])
    recent = buckets["result"].get(key, [])
    # Break equal start times using the existing player and round preferences.
    upcoming.sort(key=lambda row: (start(row), not row.get("china"), -(row.get("stage") or 1)))
    recent.sort(key=start, reverse=True)
    live.sort(key=start, reverse=True)
    seen = set()
    rows = []
    for match in live + upcoming + recent:
        identity = match.get("id") or (match["start"], match["home"], match["away"])
        if identity in seen:
            continue
        seen.add(identity)
        if match["bucket"] == "soon" and start(match) < now:
            # The start passed, but the provider has not confirmed a live score.
            match = {**match, "bucket": "pending"}
        rows.append(match)
    return rows


MATCH_STAT = "https://matchweb.sports.qq.com/kbs/matchStat"
MATCH_DETAIL = "https://app.sports.qq.com/match/detail"
DETAIL_MAX_BYTES = 96 * 1024
# The club competitions whose rows are filled in from Tencent's match pages, and how many a refresh asks.
DETAILED = ("cba",)
DETAIL_MATCHES = 3
FORM_GAMES = 5
_MID = re.compile(r"^\d{3,9}:\d{1,12}$")
_RANK = re.compile(r"排名第\s*(\d{1,2})")
_SCORE = re.compile(r"^\s*(\d{1,3})\s*-\s*(\d{1,3})\s*$")


def _team_results(rows, team):
    """Tencent's result rows ([date, round, home, "83-95", away], newest first) as ``team``'s last
    FORM_GAMES games, oldest first: True for a win."""
    results = []
    for row in rows if isinstance(rows, list) else []:
        score = _SCORE.match(str(row[3])) if isinstance(row, list) and len(row) >= 5 else None
        if not score or team not in (row[2], row[4]) or score.group(1) == score.group(2):
            continue
        results.append((int(score.group(1)) > int(score.group(2))) == (row[2] == team))
        if len(results) >= FORM_GAMES:
            break
    return results[::-1]


def normalize_match_stat(payload):
    """What kbs/matchStat adds to a club match: {"form": {side: [win, ...]}, "meetings": [home's
    wins, away's wins] over their last games, "scorers": {side: {"name", "points", "icon"}},
    "quarters": [home's points per period, away's points per period]}, each
    only when the answer carries it. ValueError for an answer about no match."""
    data = payload.get("data") if isinstance(payload, dict) else None
    info = data.get("teamInfo") if isinstance(data, dict) else None
    if not isinstance(info, dict) or not info.get("leftName") or not info.get("rightName"):
        raise ValueError("Tencent returned no match statistics")
    names = {"home": str(info["leftName"]), "away": str(info["rightName"])}
    detail = {}
    # Keep the score with the counters so an older cached box score cannot describe a new lead.
    stats = {}
    for item in data.get("teamStats") if isinstance(data.get("teamStats"), list) else []:
        if not isinstance(item, dict) or item.get("text") not in ("得分", "篮板", "助攻", "抢断", "盖帽"):
            continue
        pair = [_int(item.get(key)) for key in ("leftVal", "rightVal")]
        if all(n is not None and 0 <= n <= 250 for n in pair):
            stats[item["text"]] = pair
    if "得分" in stats and len(stats) > 1:
        detail["team_stats"] = stats
    # The last column repeats the final score, the first is a team placeholder.
    periods = data.get("periodGoals")
    rows = periods.get("rows") if isinstance(periods, dict) else None
    if (isinstance(rows, list) and len(rows) == 2 and all(isinstance(row, list) for row in rows)
            and 3 <= len(rows[0]) == len(rows[1]) <= 10):
        quarters = [[_int(value) for value in row[1:-1]] for row in rows]
        if (all(value is not None and 0 <= value <= 99 for side in quarters for value in side)
                and all(sum(side) == _int(row[-1]) for side, row in zip(quarters, rows))):
            detail["quarters"] = quarters
    form = {}
    for block in data.get("finishMatches") if isinstance(data.get("finishMatches"), list) else []:
        head = block.get("head") if isinstance(block, dict) else None
        team = head[0].get("badge") if isinstance(head, list) and head and isinstance(head[0], dict) else None
        side = next((side for side, name in names.items() if name == team), None)
        results = _team_results(block.get("rows"), team) if side else []
        if results:
            form[side] = results
    if form:
        detail["form"] = form
    history = data.get("historyVs") if isinstance(data.get("historyVs"), dict) else {}
    meetings = _team_results(history.get("rows"), names["home"])
    if meetings:
        detail["meetings"] = [sum(meetings), len(meetings) - sum(meetings)]
    scorers = {}
    for entry in data.get("maxPlayers") if isinstance(data.get("maxPlayers"), list) else []:
        if not isinstance(entry, dict) or entry.get("text") != "得分":
            continue
        for side, key in (("home", "left"), ("away", "right")):
            player = entry.get(f"{key}Player") if isinstance(entry.get(f"{key}Player"), dict) else {}
            points = _int(entry.get(f"{key}Val"))
            if player.get("name") and points:
                scorers[side] = {"name": _clean(player["name"], 16), "points": points,
                                 "icon": safe_match_image(player.get("icon"))}
    if scorers:
        detail["scorers"] = scorers
    return detail


def normalize_match_ranks(payload):
    """{"home": 3, "away": 17} from match/detail's "主/排名第3" and "客/排名第17" (a side without a
    place is left out)."""
    data = payload.get("data") if isinstance(payload, dict) else None
    info = data.get("matchInfo") if isinstance(data, dict) else None
    ranks = {}
    for side, key in (("home", "leftTeamDesc"), ("away", "rightTeamDesc")):
        found = _RANK.search(str((info or {}).get(key) or ""))
        if found:
            ranks[side] = int(found.group(1))
    return ranks


def detail_requests(matches):
    """The picked rows Tencent's match pages can fill in: [[mid, with the table places], ...]. A
    finished game's places are not asked: its row shows the scorers."""
    wanted = [[match["id"], match.get("bucket") != "result"] for match in matches
              if match.get("competition") in DETAILED and _MID.match(str(match.get("id") or ""))]
    return wanted[:DETAIL_MATCHES]


def fetch_match_details(requests_, context):
    """{"details": {mid: {...}}} for ``requests_`` (see detail_requests). One match's pages failing
    leaves only that match plain; all of them failing is the feed's failure."""
    details, failure = {}, None
    for mid, with_ranks in requests_:
        try:
            detail = normalize_match_stat(_get(MATCH_STAT, context, params={"mid": mid}, max_bytes=DETAIL_MAX_BYTES))
            if with_ranks:
                ranks = normalize_match_ranks(_get(MATCH_DETAIL, context, params={"mid": mid},
                                                   max_bytes=DETAIL_MAX_BYTES))
                if ranks:
                    detail["ranks"] = ranks
            details[mid] = detail
        except (HttpClientError, ValueError) as exc:
            failure = exc
    if failure is not None and not details:
        raise failure
    return {"details": details}


def valid_details(data):
    return isinstance(data, dict) and isinstance(data.get("details"), dict)


WIKI = "https://zh.wikipedia.org/w/api.php"
WIKI_MAX_BYTES = 96 * 1024
HEAD_WIDTH = 160
HEAD_NAMES = 16
# What a player's page must say of them (Wikidata's description, in either script) before its
# picture is taken for theirs.
SPORT_WORDS = {"wtt": ("乒乓", "桌球"), "bwf": ("羽毛球", "羽球"),
               "snooker": ("斯诺克", "斯諾克", "台球", "撞球", "桌球", "士碌架")}
_WIKI_THUMB = re.compile(r"^https://(?:thumb|upload)\.wikimedia\.org(/wikipedia/commons/thumb/[^?#\s]+\.(?:jpe?g|png))"
                         r"(?:\?.*)?$", re.IGNORECASE)
HEAD_PREFIX = "https://upload.wikimedia.org/wikipedia/commons/thumb/"


def side_players(name):
    """"王楚钦/孙颖莎" -> ["王楚钦", "孙颖莎"]: a side's players, a pair in the order written."""
    return [part.strip() for part in str(name or "").split("/") if part.strip()][:2]


def head_requests(matches):
    """{player: competition key} for the picked rows that name players, in the rows' order."""
    wanted = {}
    for match in matches:
        if match.get("competition") in SPORT_WORDS:
            for side in ("home", "away"):
                for player in side_players(match.get(side)):
                    if len(wanted) < HEAD_NAMES and not re.search(r"[|#<>\[\]{}]", player):
                        wanted.setdefault(player, match["competition"])
    return wanted


def safe_head(value):
    url = str(value or "").strip()
    return url if url.startswith(HEAD_PREFIX) and _WIKI_THUMB.match(url) else None


def normalize_heads(payload, wanted):
    """{"heads": {player: picture address}} from one Wikipedia query for ``wanted`` (see
    head_requests): only a page that is no list of namesakes, describes its subject by the player's
    sport and has a picture."""
    query = payload.get("query") if isinstance(payload, dict) else None
    if not isinstance(query, dict):
        raise ValueError("Wikipedia returned no pages")
    moved = {}
    for key in ("normalized", "converted", "redirects"):
        for item in query.get(key) if isinstance(query.get(key), list) else []:
            if isinstance(item, dict) and item.get("from") and item.get("to"):
                moved[str(item["from"])] = str(item["to"])
    pages = {str(page.get("title")): page for page in (query.get("pages") or {}).values() if isinstance(page, dict)}
    heads = {}
    for player, key in wanted.items():
        title = player
        for _hop in range(4):
            title = moved.get(title, title)
        page = pages.get(title) or {}
        props = page.get("pageprops") if isinstance(page.get("pageprops"), dict) else {}
        description = str(page.get("description") or "")
        thumb = page.get("thumbnail") if isinstance(page.get("thumbnail"), dict) else {}
        found = _WIKI_THUMB.match(str(thumb.get("source") or ""))
        if found and "disambiguation" not in props and any(word in description for word in SPORT_WORDS[key]):
            heads[player] = "https://upload.wikimedia.org" + found.group(1)
    return {"heads": heads}


def fetch_heads(wanted, context):
    params = {"action": "query", "format": "json", "redirects": 1, "converttitles": 1, "uselang": "zh-cn",
              "prop": "pageimages|description|pageprops", "ppprop": "disambiguation", "piprop": "thumbnail",
              "pithumbsize": HEAD_WIDTH, "titles": "|".join(wanted)}
    return normalize_heads(_get(WIKI, context, params=params, max_bytes=WIKI_MAX_BYTES), wanted)


def valid_heads(data):
    return isinstance(data, dict) and isinstance(data.get("heads"), dict)


# --- C 电台此刻 ------------------------------------------------------------------------------------

KEXP_PLAYS = "https://api.kexp.org/v2/plays/?limit=5"
KEXP_SHOWS = "https://api.kexp.org/v2/shows/?limit=1"
KCRW = "https://tracklist-api.kcrw.com/Music/"
BBC6 = "https://rms.api.bbc.co.uk/v2/services/bbc_6music/segments/latest?experience=domestic&offset=0&limit=4"
NTS = "https://www.nts.live/api/v2/live"
SOMA = "https://somafm.com/songs/groovesalad.json"
# The stations in the page's order, with the call letters written until a logo is built.
STATIONS = {"kexp": "KEXP", "kcrw": "KCRW", "bbc6": "BBC 6 Music", "nts": "NTS", "somafm": "SomaFM"}
STATION_PLACES = {"kexp": "西雅图", "kcrw": "洛杉矶", "bbc6": "伦敦", "nts": "伦敦", "somafm": "旧金山"}
# A play older than this is not what the station is playing now.
NOW_SECONDS = 15 * 60
COVER_HOST = re.compile(r"^([a-z0-9-]+\.(us|ca)\.archive\.org|i\.scdn\.co|media\d*\.ntslive\.co\.uk)$")
_MINUTES_AGO = re.compile(r"(\d+)\s+minutes?\s+ago", re.IGNORECASE)


def safe_cover(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not COVER_HOST.match(parts.hostname or "") or parts.username:
        return None
    return url


def _play(station, *, title="", artist="", album="", cover=None, played_at=None, ends_at=None, show="",
          kind="track"):
    return {"station": station, "kind": kind, "title": _clean(title, 100), "artist": _clean(artist, 80),
            "album": _clean(album, 80), "cover": safe_cover(cover), "played_at": _iso(played_at),
            "ends_at": _iso(ends_at), "show": _clean(show, 80)}


def normalize_kexp(plays, shows=None):
    """KEXP's newest track (air breaks are skipped) and the show on air."""
    show = ""
    results = (shows or {}).get("results") if isinstance(shows, dict) else None
    if isinstance(results, list) and results and isinstance(results[0], dict):
        show = results[0].get("program_name") or ""
    for item in (plays.get("results") if isinstance(plays, dict) else None) or []:
        if isinstance(item, dict) and item.get("play_type") == "trackplay" and item.get("song"):
            return _play("kexp", title=item["song"], artist=item.get("artist"), album=item.get("album"),
                         cover=item.get("thumbnail_uri") or item.get("image_uri"),
                         played_at=parse_time(item.get("airdate")), show=show)
    if show:
        return _play("kexp", show=show)
    raise ValueError("KEXP returned no track")


def fetch_kexp(context):
    plays = _get(KEXP_PLAYS, context)
    try:
        shows = _get(KEXP_SHOWS, context, max_bytes=32 * 1024)
    except (HttpClientError, ValueError):
        shows = None  # the track stands without its show's name
    return normalize_kexp(plays, shows)


def normalize_kcrw(payload):
    if not isinstance(payload, dict) or not (payload.get("title") or payload.get("program_title")):
        raise ValueError("KCRW returned no track")
    return _play("kcrw", title=payload.get("title"), artist=payload.get("artist"), album=payload.get("album"),
                 cover=payload.get("albumImage"), played_at=parse_time(payload.get("datetime")),
                 show=payload.get("program_title"))


def normalize_bbc6(payload, now):
    """6 Music's newest music segment. It carries no clock time, only "now playing" or "N minutes
    ago", which is turned into a time from ``now`` (the moment of the request). Its picture is the
    station's stock image, not a cover, and is left out."""
    for item in (payload.get("data") if isinstance(payload, dict) else None) or []:
        titles = item.get("titles") if isinstance(item, dict) else None
        if not isinstance(titles, dict) or item.get("segment_type") != "music" or not titles.get("secondary"):
            continue
        offset = item.get("offset") if isinstance(item.get("offset"), dict) else {}
        label = str(offset.get("label") or "")
        ago = _MINUTES_AGO.search(label)
        if offset.get("now_playing") or "now" in label.lower():
            played = now
        elif ago:
            played = now - timedelta(minutes=int(ago.group(1)))
        else:
            played = None  # "1 hour ago" and the like: not now
        return _play("bbc6", title=titles["secondary"], artist=titles.get("primary"), played_at=played)
    raise ValueError("BBC returned no music segment")


def normalize_nts(payload):
    """NTS 1's show on air: NTS names shows, not tracks."""
    for channel in (payload.get("results") if isinstance(payload, dict) else None) or []:
        current = channel.get("now") if isinstance(channel, dict) else None
        if not isinstance(current, dict) or not current.get("broadcast_title"):
            continue
        details = (current.get("embeds") or {}).get("details") or {}
        media = details.get("media") if isinstance(details.get("media"), dict) else {}
        genres = [str(genre.get("value")) for genre in details.get("genres") or []
                  if isinstance(genre, dict) and genre.get("value")]
        return _play("nts", kind="show", show=current["broadcast_title"],
                     title=current["broadcast_title"], artist=" · ".join(genres[:2]) or details.get("location_long"),
                     cover=media.get("picture_medium") or media.get("background_medium"),
                     played_at=parse_time(current.get("start_timestamp")),
                     ends_at=parse_time(current.get("end_timestamp")))
    raise ValueError("NTS returned no live show")


def normalize_soma(payload):
    for song in (payload.get("songs") if isinstance(payload, dict) else None) or []:
        if isinstance(song, dict) and song.get("title"):
            stamp = _int(song.get("date"))
            played = datetime.fromtimestamp(stamp, timezone.utc) if stamp else None
            return _play("somafm", title=song["title"], artist=song.get("artist"), album=song.get("album"),
                         played_at=played, show="Groove Salad")
    raise ValueError("SomaFM returned no song")


def fetch_station(station, now, context):
    if station == "kexp":
        return fetch_kexp(context)
    if station == "kcrw":
        return normalize_kcrw(_get(KCRW, context))
    if station == "bbc6":
        return normalize_bbc6(_get(BBC6, context), now)
    if station == "nts":
        return normalize_nts(_get(NTS, context))
    return normalize_soma(_get(SOMA, context))


def valid_play(data):
    return isinstance(data, dict) and data.get("station") in STATIONS and bool(data.get("title") or data.get("show"))


def on_air(play, now):
    """True while ``play`` is what its station has on: a track for NOW_SECONDS after it began, a
    show until it ends."""
    if play.get("cache_label"):
        return False
    played = parse_time(play.get("played_at"))
    if played is None:
        return False
    age = (now - played).total_seconds()
    if play.get("kind") == "show":
        ends = parse_time(play.get("ends_at"))
        return age >= -300 and (ends is None or now <= ends + timedelta(minutes=5))
    return -300 <= age <= NOW_SECONDS and bool(play.get("title"))


def pick_stations(plays, now, slot, covers=()):
    """(lead, [two others]) from {station: play}: the lead is a station whose cover is at hand
    (``covers`` holds their addresses), KEXP first and the others in turn by ``slot``; without any
    cover the first station with a track on. Each entry is the play with "now" set."""
    entries = [{**play, "now": on_air(play, now)} for station in STATIONS
               if (play := plays.get(station)) and valid_play(play)]
    if not entries:
        return None, []
    with_art = [entry for entry in entries if entry["now"] and entry.get("cover") in covers]
    lead = with_art[slot % len(with_art)] if with_art else next((entry for entry in entries if entry["now"]),
                                                                 entries[0])
    rest = [entry for entry in entries if entry is not lead]
    start = slot % len(rest) if rest else 0
    rest = sorted(rest[start:] + rest[:start], key=lambda entry: not entry["now"])
    return lead, rest[:2]


# --- D 湾区吃什么 ----------------------------------------------------------------------------------

EATER = "https://sf.eater.com/rss/index.xml"
EATER_MAX_BYTES = 512 * 1024
EATER_IMAGE_HOST = "platform.sf.eater.com"
# Eater's image host resizes on request; a 480 px copy is about 43 KB (the original runs to megabytes).
EATER_IMAGE_QUERY = "?quality=80&strip=all&w=480"
EATER_ITEMS = 4
TRUCKS = "https://data.sf.gov/resource/jjew-r69b.json"
INSPECTIONS = "https://data.sf.gov/resource/tvy3-wexg.json"
SOCRATA_MAX_BYTES = 512 * 1024
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
# A permit row whose note says it is not approved is not a truck on the street.
_NOT_APPROVED = re.compile(r"do not approve|under review|denied|expired", re.IGNORECASE)
_IMG = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.IGNORECASE)
INSPECTION_DAYS = 3
RATING_NAMES = {"conditional pass": "有条件通过", "closure": "勒令停业", "fail": "未通过"}


def eater_image(value):
    """Eater's picture at 480 px over https, or None for one off its image host."""
    parts = urlsplit(html.unescape(str(value or "").strip()))
    if parts.scheme != "https" or parts.hostname != EATER_IMAGE_HOST or parts.username:
        return None
    return f"https://{EATER_IMAGE_HOST}{parts.path}{EATER_IMAGE_QUERY}"


def safe_eater_image(value):
    url = str(value or "").strip()
    return url if url.startswith(f"https://{EATER_IMAGE_HOST}/") and url.endswith(EATER_IMAGE_QUERY) else None


def normalize_eater(text):
    """Eater SF's newest stories: [{title, published, image}], headlines as written (English)."""
    feed = feedparser.parse(text)
    items = []
    for entry in feed.entries:
        title = _clean(entry.get("title"), 140)
        if not title:
            continue
        body = " ".join(str(part.get("value") or "") for part in entry.get("content") or [] if isinstance(part, dict))
        found = _IMG.search(body)
        items.append({"title": title, "published": _iso(parse_time(entry.get("published"))),
                      "image": eater_image(found.group(1)) if found else None})
        if len(items) >= EATER_ITEMS:
            break
    if not items:
        raise ValueError("Eater SF returned no stories")
    return {"items": items}


def fetch_eater(context):
    return normalize_eater(_get(EATER, context, kind="text", max_bytes=EATER_MAX_BYTES))


def valid_items(data):
    return isinstance(data, dict) and isinstance(data.get("items"), list) and bool(data["items"])


def _minutes(value):
    match = re.match(r"^(\d{1,2}):(\d{2})$", str(value or "").strip())
    return int(match.group(1)) * 60 + int(match.group(2)) if match else None


def street_name(location):
    """"353 BAY SHORE BLVD" -> "Bay Shore Blvd": the street without its house number."""
    words = re.sub(r"^\s*\d+[A-Za-z]?\s+", "", str(location or "")).split()
    return " ".join(word.capitalize() if not word[:1].isdigit() else word.lower() for word in words)[:28]


def normalize_trucks(rows):
    """The day's permitted stops as {"stops": [[start minute, end minute, street], ...]}."""
    if not isinstance(rows, list):
        raise ValueError("Socrata returned no schedule")
    stops, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or _NOT_APPROVED.search(str(row.get("optionaltext") or "")):
            continue
        start, end = _minutes(row.get("start24")), _minutes(row.get("end24"))
        key = (row.get("applicant"), row.get("location"), start)
        if start is None or end is None or end <= start or key in seen or not row.get("location"):
            continue
        seen.add(key)
        stops.append([start, end, street_name(row["location"])])
    return {"stops": stops}


def fetch_trucks(weekday, context):
    params = {"$limit": 500, "dayofweekstr": WEEKDAY_NAMES[weekday],
              "$select": "applicant,location,optionaltext,start24,end24"}
    return normalize_trucks(_get(TRUCKS, context, params=params, max_bytes=SOCRATA_MAX_BYTES))


def valid_trucks(data):
    return isinstance(data, dict) and isinstance(data.get("stops"), list)


def trucks_now(data, minute):
    """What the schedule says for ``minute`` of the day: {"open": stops serving now, "street": the
    street with most of them, "street_count", "next": minute the next stops open, "next_count"}."""
    stops = [stop for stop in (data or {}).get("stops") or [] if isinstance(stop, list) and len(stop) == 3]
    serving = [stop for stop in stops if stop[0] <= minute < stop[1]]
    later = sorted(stop[0] for stop in stops if stop[0] > minute)
    streets = {}
    for stop in serving:
        streets[stop[2]] = streets.get(stop[2], 0) + 1
    street = max(streets, key=lambda name: (streets[name], name)) if streets else ""
    return {"open": len(serving), "street": street, "street_count": streets.get(street, 0),
            "next": later[0] if later else None, "next_count": later.count(later[0]) if later else 0}


def inspection_params(today):
    """The inspections request: the last few days' places that did not simply pass. The upper date
    bound is not optional: the dataset holds rows dated years ahead."""
    first = today - timedelta(days=INSPECTION_DAYS)
    return {"$limit": 20, "$order": "inspection_date DESC",
            "$select": "inspection_date,dba,facility_rating_status,analysis_neighborhood",
            "$where": (f"inspection_date between '{first.isoformat()}T00:00:00' and '{today.isoformat()}T23:59:59'"
                       " and facility_rating_status != 'Pass'")}


def normalize_inspections(rows, today):
    if not isinstance(rows, list):
        raise ValueError("Socrata returned no inspections")
    items = []
    for row in rows:
        day = str(row.get("inspection_date") or "")[:10] if isinstance(row, dict) else ""
        name = _clean(row.get("dba"), 40) if isinstance(row, dict) else ""
        rating = RATING_NAMES.get(str(row.get("facility_rating_status") or "").strip().lower()) if name else None
        if not rating or not re.match(r"^\d{4}-\d{2}-\d{2}$", day) or day > today.isoformat():
            continue
        items.append({"day": day, "name": name.title(), "rating": rating,
                      "area": _clean(row.get("analysis_neighborhood"), 30)})
    return {"items": items}


def fetch_inspections(today, context):
    return normalize_inspections(_get(INSPECTIONS, context, params=inspection_params(today),
                                      max_bytes=SOCRATA_MAX_BYTES), today)


def valid_inspections(data):
    return isinstance(data, dict) and isinstance(data.get("items"), list)


# --- E Tahoe 雪况 ----------------------------------------------------------------------------------

AVALANCHE_MAP = "https://api.avalanche.org/v2/public/products/map-layer/SAC"
AVALANCHE_FORECAST = "https://api.avalanche.org/v2/public/product"
AVALANCHE_ZONE = 2458
# The North American Public Avalanche Danger Scale: level -> (Chinese name, the scale's own colour).
DANGER_SCALE = {1: ("低", (80, 184, 72)), 2: ("中等", (255, 242, 0)), 3: ("较高", (247, 148, 30)),
                4: ("高", (237, 28, 36)), 5: ("极高", (35, 31, 32))}
SNOTEL = "https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1/data"
# NRCS SNOTEL stations at Tahoe's ski areas: triplet -> the name the page writes.
SNOTEL_STATIONS = {"784:CA:SNTL": "Palisades", "518:CA:SNTL": "Heavenly", "652:NV:SNTL": "Mt Rose"}
NOHRSC_HOST = "www.nohrsc.noaa.gov"
NOHRSC_MAP = ("https://" + NOHRSC_HOST + "/snow_model/images/full/Sierra_Nevada/nsm_depth/{month}/"
              "nsm_depth_{day}05_Sierra_Nevada.jpg")
_NOHRSC = re.compile(r"^https://www\.nohrsc\.noaa\.gov/snow_model/images/full/Sierra_Nevada/nsm_depth/"
                     r"\d{6}/nsm_depth_\d{8}05_Sierra_Nevada\.jpg$")
INCH_CM = 2.54


def normalize_danger(payload):
    """The Central Sierra zone's rating from the centre's map layer: {level 0-5 (0 = none issued),
    start, end, off_season}."""
    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        raise ValueError("avalanche.org returned no zones")
    chosen = next((f for f in features if isinstance(f, dict) and f.get("id") == AVALANCHE_ZONE), None)
    chosen = chosen or next((f for f in features if isinstance(f, dict) and isinstance(f.get("properties"), dict)), None)
    if chosen is None or not isinstance(chosen.get("properties"), dict):
        raise ValueError("avalanche.org returned no zone")
    properties = chosen["properties"]
    level = _int(properties.get("danger_level"))
    return {"level": level if level in DANGER_SCALE else 0, "zone": _clean(properties.get("name"), 40),
            "start": _iso(parse_time(properties.get("start_date"))), "end": _iso(parse_time(properties.get("end_date"))),
            "off_season": bool(properties.get("off_season"))}


def fetch_danger(context):
    return normalize_danger(_get(AVALANCHE_MAP, context))


def valid_danger(data):
    return isinstance(data, dict) and data.get("level") in (0, 1, 2, 3, 4, 5)


# The avalanche problems' names as the centres write them ("Wet Loose" and "Loose Wet" both occur),
# most specific first: every word of a mark must be in the name.
PROBLEM_NAMES = (("deep persistent", "深层雪板"), ("persistent", "持续性雪板"), ("storm slab", "风暴雪板"),
                 ("wind slab", "风板"), ("wet slab", "湿雪板"), ("wet loose", "湿松雪"), ("dry loose", "干松雪"),
                 ("loose", "松雪"), ("cornice", "雪檐"), ("glide", "滑移雪崩"))


def problem_name(value):
    words = str(value or "").lower().split()
    return next((name for mark, name in PROBLEM_NAMES if all(word in words for word in mark.split())), "")


def normalize_forecast(payload):
    """Today's and tomorrow's danger by elevation: {"current": {"upper", "middle", "lower"},
    "tomorrow": ..., "problem": the first avalanche problem's name ("" for none named)}."""
    days = {}
    for entry in (payload.get("danger") if isinstance(payload, dict) else None) or []:
        if not isinstance(entry, dict) or entry.get("valid_day") not in ("current", "tomorrow"):
            continue
        levels = {band: _int(entry.get(band)) for band in ("upper", "middle", "lower")}
        if all(level in DANGER_SCALE for level in levels.values()):
            days[entry["valid_day"]] = levels
    if not days:
        raise ValueError("avalanche.org returned no forecast")
    problems = sorted((entry for entry in payload.get("forecast_avalanche_problems") or [] if isinstance(entry, dict)),
                      key=lambda entry: _int(entry.get("rank")) or 99)
    return {**days, "expires": _iso(parse_time(payload.get("expires_time"))),
            "problem": problem_name(problems[0].get("name")) if problems else ""}


def fetch_forecast(context):
    return normalize_forecast(_get(AVALANCHE_FORECAST, context, params={"type": "forecast", "center_id": "SAC",
                                                                         "zone_id": AVALANCHE_ZONE}))


def valid_forecast(data):
    return isinstance(data, dict) and isinstance(data.get("current") or data.get("tomorrow"), dict)


def _celsius(fahrenheit):
    return None if fahrenheit is None else round((fahrenheit - 32) / 1.8)


def normalize_snotel(payload):
    """Each station's newest daily reading: snow depth and its change on the day before (cm), the
    day's lowest and highest temperature (°C) and its snow water as a percentage of the median for
    the date; any of the last three None where the station gave none."""
    stations = []
    for entry in payload if isinstance(payload, list) else []:
        name = SNOTEL_STATIONS.get(entry.get("stationTriplet")) if isinstance(entry, dict) else None
        series = {}
        for item in (entry.get("data") if name else None) or []:
            code = (item.get("stationElement") or {}).get("elementCode") if isinstance(item, dict) else None
            values = sorted((str(value.get("date"))[:10], value.get("value"), value.get("median"))
                            for value in item.get("values") or []
                            if isinstance(value, dict) and isinstance(value.get("value"), (int, float)))
            if code and values:
                series[code] = values
        if "SNWD" not in series:
            continue
        depths = series["SNWD"]
        day, depth, _median = depths[-1]
        change = depth - depths[-2][1] if len(depths) > 1 else None

        def newest(code, index=1):
            return series[code][-1][index] if code in series and series[code][-1][0] == day else None

        water, median = newest("WTEQ"), newest("WTEQ", 2)
        normal = round(water / median * 100) if water is not None and isinstance(median, (int, float)) and median > 0 else None
        stations.append({"name": name, "day": day, "depth_cm": round(depth * INCH_CM),
                         "change_cm": None if change is None else round(change * INCH_CM),
                         "low_c": _celsius(newest("TMIN")), "high_c": _celsius(newest("TMAX")), "normal_pct": normal})
    if not stations:
        raise ValueError("SNOTEL returned no snow depth")
    order = list(SNOTEL_STATIONS.values())
    return {"stations": sorted(stations, key=lambda station: order.index(station["name"]))}


def fetch_snotel(today, context):
    params = {"stationTriplets": ",".join(SNOTEL_STATIONS), "elements": "SNWD,WTEQ,TMAX,TMIN", "duration": "DAILY",
              "beginDate": (today - timedelta(days=4)).isoformat(), "endDate": today.isoformat(),
              "centralTendencyType": "MEDIAN"}
    return normalize_snotel(_get(SNOTEL, context, params=params))


def valid_snotel(data):
    return isinstance(data, dict) and isinstance(data.get("stations"), list) and bool(data["stations"])


# The National Weather Service's forecast grid over the crest above Olympic Valley (39.197 N,
# 120.236 W, 1915 m): 196 KB of JSON, 9 KB as sent.
SNOWFALL = "https://api.weather.gov/gridpoints/REV/28,94"
SNOWFALL_MAX_BYTES = 512 * 1024
SNOWFALL_HOURS = 72
_PERIOD = re.compile(r"^(?P<start>[^/]+)/P(?:(?P<days>\d+)D)?(?:T(?P<hours>\d+)H)?$")


def normalize_snowfall(payload, now):
    """The snow forecast to fall in the next SNOWFALL_HOURS, in centimetres: {"snow_cm", "hours"}."""
    properties = payload.get("properties") if isinstance(payload, dict) else None
    values = (properties.get("snowfallAmount") or {}).get("values") if isinstance(properties, dict) else None
    if not isinstance(values, list) or not values:
        raise ValueError("NWS returned no snowfall forecast")
    now = now.astimezone(timezone.utc)
    edge = now + timedelta(hours=SNOWFALL_HOURS)
    total, counted = 0.0, 0
    for item in values:
        period = _PERIOD.match(str(item.get("validTime") or "")) if isinstance(item, dict) else None
        start = parse_time(period.group("start")) if period else None
        amount = item.get("value") if period else None
        if start is None or not isinstance(amount, (int, float)):
            continue
        end = start + timedelta(days=int(period.group("days") or 0), hours=int(period.group("hours") or 0))
        if end > now and start < edge:
            total += amount
            counted += 1
    if not counted:
        raise ValueError("NWS snowfall forecast covers no hour ahead")
    return {"snow_cm": round(total / 10), "hours": SNOWFALL_HOURS}


def fetch_snowfall(now, context):
    return normalize_snowfall(_get(SNOWFALL, context, max_bytes=SNOWFALL_MAX_BYTES,
                                   headers={"Accept": "application/geo+json"}), now)


def valid_snowfall(data):
    return isinstance(data, dict) and isinstance(data.get("snow_cm"), int)


def snow_map_urls(now):
    """NOHRSC's snow-depth map for today (UTC) and the two days before, newest first: one map a day,
    named by its date, published some hours into it."""
    today = now.astimezone(timezone.utc).date()
    return [NOHRSC_MAP.format(month=f"{day:%Y%m}", day=f"{day:%Y%m%d}")
            for day in (today - timedelta(days=back) for back in range(3))]


def safe_snow_map(value):
    url = str(value or "").strip()
    return url if _NOHRSC.match(url) else None


def snow_season(now):
    """What to say when the centre issues no rating: the season has not begun (August to December)
    or is over."""
    return "雪季未开始" if now.month >= 8 else "雪季已结束"
