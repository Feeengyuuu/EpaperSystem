"""Bounded keyless feeds for Daily Pop: Bilibili trending, today's anime, Apple charts,
Chinese Wikipedia's most read, the daily chess puzzle and NASA EPIC's Earth.

Every fetcher returns a small normalised dict; the plugin caches each one in a SourceBook
and the page draws whatever is cached when a provider is down.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from runtime.refresh_contracts import TaskCancelled
from utils.http_client import get_http_client


logger = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")
USER_AGENT = "InkyPi DailyPop/1.0 (personal e-paper display)"
REQUEST_TIMEOUT = (3, 9)
BILIBILI_URL = "https://api.bilibili.com/x/web-interface/popular"
# The whole-site ranking (100 videos, the same fields): the stand-in for a refresh whose popular
# list fails. Bilibili answers 412 to a client it has had enough of, and then the ranking is not
# asked either: a second request would only prolong the refusal.
BILIBILI_RANKING_URL = "https://api.bilibili.com/x/web-interface/ranking/v2"
BILIBILI_REFUSED = 412
BANGUMI_URL = "https://api.bgm.tv/calendar"
# A shown show's own record (genres, episode count) and its episodes' air dates (Bangumi asks for
# a User-Agent naming the client, which USER_AGENT does).
BANGUMI_SUBJECT_URL = "https://api.bgm.tv/v0/subjects/{id}"
BANGUMI_EPISODES_URL = "https://api.bgm.tv/v0/episodes"
TOKYO = ZoneInfo("Asia/Tokyo")
# Bangumi's official tags that say what a show is rather than its genre.
BANGUMI_PLAIN_TAGS = {"TV", "WEB", "OVA", "OAD", "剧场版", "日本", "中国", "韩国", "欧美", "美国", "原创", "小说改",
                      "漫画改", "游戏改", "轻小说改", "短片", "动画", "季番", "续作"}
# A long-running show lists its last BANGUMI_RECENT_EPISODES episodes only; each show keeps
# BANGUMI_KEPT_EPISODES (episode, air date) pairs around today.
BANGUMI_RECENT_EPISODES = 40
BANGUMI_KEPT_EPISODES = 30
APPLE_SONGS_URL = "https://rss.marketingtools.apple.com/api/v2/us/music/most-played/10/songs.json"
# The iTunes Store's own top-songs feed: the stand-in while Apple's marketing RSS is down
# (it answered 502/504 for hours on 2026-10-24).
ITUNES_SONGS_URL = "https://itunes.apple.com/us/rss/topsongs/limit=10/json"
APPLE_SONGS_TIMEOUT = (3, 4)
# Spotify's weekly global chart, as its own charts site reads it without a login (songs, albums and
# artists, 50 each, out on Thursdays): the songs card takes turns between it and Apple's chart.
SPOTIFY_CHARTS_URL = "https://charts-spotify-com-service.spotify.com/public/v0/charts"
SPOTIFY_SONGS_CHART = "REGIONAL_GLOBAL_WEEKLY"
MUSIC_TURN_SECONDS = 10 * 60
WIKI_FEED_URL = "https://api.wikimedia.org/feed/v1/wikipedia/zh/featured/{date:%Y/%m/%d}"
# Feeds tried for the most-read list, newest first (fetch_most_read).
WIKI_FEED_DAYS = 2
CHESS_URL = "https://api.chess.com/pub/puzzle"
EPIC_URL = "https://epic.gsfc.nasa.gov/api/natural"
EPIC_IMAGE_URL = "https://epic.gsfc.nasa.gov/archive/natural/{date:%Y/%m/%d}/jpg/{name}.jpg"
IMAGE_HOSTS = ("i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com", "lain.bgm.tv", "is1-ssl.mzstatic.com",
               "is2-ssl.mzstatic.com", "is3-ssl.mzstatic.com", "is4-ssl.mzstatic.com", "is5-ssl.mzstatic.com",
               "upload.wikimedia.org", "www.chess.com", "epic.gsfc.nasa.gov", "i.scdn.co")
MAX_VIDEOS = 6
MAX_SHOWS = 8
# The page shows today's first BANGUMI_SHOWN shows; only they get their details fetched.
BANGUMI_SHOWN = 6
MAX_SONGS = 5
# A song's artist by their Apple Music page (the charts link it), whose share picture is the
# artist's official photo on Apple's image service; it is asked for as a small square centre crop.
ARTIST_PAGE_HOST = "music.apple.com"
ARTIST_PAGE_BYTES = 320 * 1024
ARTIST_PHOTO_CROP = "120x120cc.jpg"
_OG_IMAGE = re.compile(r"<meta\b[^>]*property=[\"']og:image[\"'][^>]*content=[\"']([^\"']+)[\"']", re.I)
_MZSTATIC_SIZE = re.compile(r"/\d+x\d+[a-z]{0,3}\.(?:png|jpe?g|webp)$", re.I)
BILIBILI_COVER_SIZE = "@640w_360h_1c.jpg"
# An uploader's avatar, as small as the page shows it (twice over, for a clean circle).
BILIBILI_FACE_SIZE = "@96w_96h_1c.jpg"
MAX_ARTICLES = 6
# Wikipedia's most-read list always has its main page and search pages on top.
WIKI_SKIP = re.compile(r"^(?:Wikipedia|Special|Help|File|Portal|Template|Category|Talk|User):|^首页$", re.I)
WEEKDAYS = "一二三四五六日"


def local_now(now=None):
    value = now or datetime.now(PACIFIC)
    return value.replace(tzinfo=PACIFIC) if value.tzinfo is None else value.astimezone(PACIFIC)


def _clean(text, limit):
    return " ".join(str(text or "").split())[:limit]


def https(url):
    """Upgrade a provider's http image link to https (Bilibili and Bangumi serve both)."""
    text = str(url or "").strip()
    return "https://" + text[len("http://"):] if text.startswith("http://") else text


def safe_image_url(value):
    """The link a picture is fetched (and looked up) by, or None off the allowed hosts. Bilibili's
    image service scales on request, so a video cover comes at the size the page shows rather than
    as its original, which can be 2560 px wide, past what the thumbnail loader opens."""
    url = https(value)
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in IMAGE_HOSTS:
        return None
    if parts.hostname.endswith(".hdslb.com") and parts.path.startswith("/bfs/archive/") and "@" not in parts.path:
        return url + BILIBILI_COVER_SIZE
    if parts.hostname.endswith(".hdslb.com") and parts.path.startswith("/bfs/face/") and "@" not in parts.path:
        return url + BILIBILI_FACE_SIZE
    return url


# Apple's genre names in the page's Chinese; any other keeps Apple's name.
GENRES_ZH = {"hip-hop/rap": "嘻哈", "hip hop/rap": "嘻哈", "rap": "说唱", "country": "乡村", "pop": "流行",
             "r&b/soul": "节奏蓝调", "alternative": "另类", "rock": "摇滚", "dance": "舞曲", "electronic": "电子",
             "latin": "拉丁", "música mexicana": "墨西哥", "k-pop": "韩流", "christian": "福音",
             "christian & gospel": "福音", "singer/songwriter": "唱作", "soundtrack": "原声", "jazz": "爵士",
             "blues": "布鲁斯", "reggae": "雷鬼", "classical": "古典", "metal": "金属", "indie pop": "独立流行",
             "j-pop": "日流", "afrobeats": "非洲节拍", "holiday": "节日"}


def genre_zh(name):
    text = _clean(name, 24)
    return GENRES_ZH.get(text.lower(), text) if text and text.lower() != "music" else ""


def _release_day(value):
    """The release's calendar day (YYYY-MM-DD) from Apple's date or timestamp; "" when unreadable."""
    text = str(value or "").strip()[:10]
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else ""


def artist_page(url):
    """The artist's Apple Music page (https, no query), or "" for any other link."""
    parts = urlsplit(https(url))
    if parts.scheme != "https" or parts.hostname != ARTIST_PAGE_HOST or "/artist/" not in parts.path:
        return ""
    return f"https://{parts.hostname}{parts.path}"


def artist_photo_url(page_text):
    """The artist's official photo from their Apple Music page's share picture, as a small square
    crop on Apple's image service; "" when the page names none there."""
    found = _OG_IMAGE.search(str(page_text or ""))
    url = https(found.group(1)) if found else ""
    if not safe_image_url(url) or ".mzstatic.com/" not in url or not _MZSTATIC_SIZE.search(url):
        return ""
    return _MZSTATIC_SIZE.sub("/" + ARTIST_PHOTO_CROP, url)


def fetch_artist_photo(page, context):
    """The photo the artist's Apple Music page names (only its head is read)."""
    context.raise_if_cancelled()
    response = get_http_client().request_text_head("GET", page, context=context, timeout=REQUEST_TIMEOUT,
                                                   max_bytes=ARTIST_PAGE_BYTES, headers={"User-Agent": USER_AGENT})
    context.raise_if_cancelled()
    return artist_photo_url(response.data)


def _get(url, context, *, max_bytes, params=None, timeout=REQUEST_TIMEOUT, headers=None):
    context.raise_if_cancelled()
    response = get_http_client().request_json("GET", url, context=context, timeout=timeout,
                                              max_bytes=max_bytes, params=params,
                                              headers={"User-Agent": USER_AGENT, **(headers or {})})
    context.raise_if_cancelled()
    return response.data


def _count(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


# --- Bilibili trending ---------------------------------------------------------------------

def normalize_bilibili(payload):
    rows = (((payload or {}).get("data") or {}).get("list")) or []
    videos = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("title"):
            continue
        stat = row.get("stat") or {}
        videos.append({
            "title": _clean(row.get("title"), 80), "owner": _clean((row.get("owner") or {}).get("name"), 30),
            "section": _clean(row.get("tname"), 12), "views": _count(stat.get("view")),
            "likes": _count(stat.get("like")), "cover": https(row.get("pic")),
            "face": https((row.get("owner") or {}).get("face")),
            "reason": _clean((row.get("rcmd_reason") or {}).get("content"), 12),
        })
        if len(videos) >= MAX_VIDEOS:
            break
    if not videos:
        raise ValueError("Bilibili returned no trending videos")
    return {"videos": videos}


def fetch_bilibili(context):
    """The popular list; the whole-site ranking's first videos ("chart": "ranking") when it fails
    for any reason but Bilibili's refusal."""
    try:
        return normalize_bilibili(_get(BILIBILI_URL, context, max_bytes=512 * 1024, params={"ps": 10, "pn": 1}))
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure but a refusal tries the ranking once.
        if getattr(exc, "status", None) == BILIBILI_REFUSED:
            raise
        logger.info("Bilibili popular unavailable (%s); using the site ranking", type(exc).__name__)
    ranking = _get(BILIBILI_RANKING_URL, context, max_bytes=768 * 1024, params={"rid": 0, "type": "all"},
                   headers={"Referer": "https://www.bilibili.com/"})
    return {**normalize_bilibili(ranking), "chart": "ranking"}


def valid_bilibili(data):
    return bool((data or {}).get("videos"))


# --- Bangumi: today's anime ------------------------------------------------------------------

def normalize_bangumi(payload):
    """The week's shows by Bangumi weekday id (Monday=1..Sunday=7), each day's most watched first.

    The calendar is one answer for all seven days and the reading keeps them all: one taken
    yesterday still knows today's shows, so the card outlives a night without a network."""
    days = {}
    for day in payload if isinstance(payload, list) else []:
        weekday = ((day or {}).get("weekday") or {}).get("id")
        shows = []
        for item in (day or {}).get("items") or []:
            if not isinstance(item, dict):
                continue
            rating = (item.get("rating") or {})
            images = item.get("images") or {}
            shows.append({
                "id": _count(item.get("id")), "rank": _count(item.get("rank")),
                "name": _clean(item.get("name_cn") or item.get("name"), 40),
                "score": float(rating.get("score") or 0), "votes": _count(rating.get("total")),
                "watching": _count((item.get("collection") or {}).get("doing")),
                "cover": https(images.get("common") or images.get("medium") or images.get("large")),
            })
        if weekday in range(1, 8) and shows:
            shows.sort(key=lambda show: (show["watching"], show["score"]), reverse=True)
            days[str(weekday)] = {"count": len(shows), "shows": shows[:MAX_SHOWS]}
    if not days:
        raise ValueError("Bangumi returned no shows")
    return {"days": days}


def fetch_bangumi(context):
    return normalize_bangumi(_get(BANGUMI_URL, context, max_bytes=1024 * 1024))


def valid_bangumi(data):
    days = (data or {}).get("days")
    return isinstance(days, dict) and any((day or {}).get("shows") for day in days.values())


def bangumi_day(week, weekday):
    """One weekday's shows out of the week's reading, in the shape the card draws."""
    day = ((week or {}).get("days") or {}).get(str(weekday)) or {}
    return {"weekday": weekday, "count": _count(day.get("count")), "shows": list(day.get("shows") or [])}


def show_genre(subject):
    """The show's first official tag that names a genre ("奇幻"), "" without one."""
    tags = subject.get("meta_tags") if isinstance(subject.get("meta_tags"), list) else []
    return next((_clean(tag, 6) for tag in tags if str(tag).strip() and str(tag).strip() not in BANGUMI_PLAIN_TAGS), "")


def normalize_show_details(subject, episodes):
    """A show's episode count, genre, rank and its episodes' (number, air date) pairs."""
    subject = subject if isinstance(subject, dict) else {}
    pairs = []
    for episode in ((episodes or {}).get("data") if isinstance(episodes, dict) else None) or []:
        if not isinstance(episode, dict):
            continue
        number = episode.get("ep") or episode.get("sort")
        airdate = str(episode.get("airdate") or "")
        if isinstance(number, (int, float)) and number > 0 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", airdate):
            pairs.append([int(number), airdate])
    rating = subject.get("rating") if isinstance(subject.get("rating"), dict) else {}
    return {"episodes": _count(subject.get("eps") or subject.get("total_episodes")), "genre": show_genre(subject),
            "rank": _count(rating.get("rank")), "aired": pairs}


def kept_episodes(pairs, today):
    """The BANGUMI_KEPT_EPISODES pairs around ``today`` (an ISO date): the latest aired and the next ones."""
    pairs = sorted(pairs, key=lambda pair: pair[1])
    aired = [index for index, (_number, airdate) in enumerate(pairs) if airdate <= today]
    start = max(0, (aired[-1] if aired else 0) - BANGUMI_KEPT_EPISODES // 2)
    return pairs[start:start + BANGUMI_KEPT_EPISODES]


def fetch_show_details(show_ids, now, context):
    """{"shows": {id: details}} for the shows the page shows; a show that fails is left out."""
    today = now.astimezone(TOKYO).date().isoformat()
    shows = {}
    for show_id in show_ids:
        try:
            subject = _get(BANGUMI_SUBJECT_URL.format(id=int(show_id)), context, max_bytes=256 * 1024)
            count = _count((subject or {}).get("eps") or (subject or {}).get("total_episodes"))
            # A long runner (One Piece is past 1,150) lists only its latest episodes.
            offset = max(0, count - BANGUMI_RECENT_EPISODES) if count > 100 else 0
            episodes = _get(BANGUMI_EPISODES_URL, context, max_bytes=256 * 1024,
                            params={"subject_id": int(show_id), "type": 0, "offset": offset,
                                    "limit": BANGUMI_RECENT_EPISODES if offset else 100})
            details = normalize_show_details(subject, episodes)
            details["aired"] = kept_episodes(details["aired"], today)
            shows[str(int(show_id))] = details
        except TaskCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - one show's failure leaves only its details out.
            logger.info("Bangumi details for %s skipped: %s", show_id, type(exc).__name__)
    if not shows:
        raise ValueError("Bangumi returned no show details")
    return {"shows": shows}


def valid_show_details(data):
    return bool((data or {}).get("shows"))


def episode_progress(details, now):
    """(latest aired episode, episode count) for a show on ``now``'s date in Tokyo, where its air dates
    are; (0, count) before its first episode."""
    today = now.astimezone(TOKYO).date().isoformat()
    aired = [number for number, airdate in (details or {}).get("aired") or [] if airdate <= today]
    return (max(aired) if aired else 0), _count((details or {}).get("episodes"))


# --- Apple Music most played ---------------------------------------------------------------

def normalize_songs(payload):
    results = (((payload or {}).get("feed") or {}).get("results")) or []
    songs = [{"name": _clean(row.get("name"), 50), "artist": _clean(row.get("artistName"), 40),
              "artwork": str(row.get("artworkUrl100") or "").replace("100x100bb", "200x200bb"),
              "artist_url": artist_page(row.get("artistUrl")),
              "genre": next((genre_zh(item.get("name")) for item in row.get("genres") or []
                             if isinstance(item, dict) and genre_zh(item.get("name"))), ""),
              "released": _release_day(row.get("releaseDate"))}
             for row in results if isinstance(row, dict) and row.get("name")]
    if not songs:
        raise ValueError("Apple returned no songs")
    return {"songs": songs[:MAX_SONGS]}


def normalize_itunes_songs(payload):
    entries = (((payload or {}).get("feed") or {}).get("entry")) or []
    songs = []
    for row in entries if isinstance(entries, list) else []:
        name = ((row or {}).get("im:name") or {}).get("label") if isinstance(row, dict) else None
        if not name:
            continue
        images = row.get("im:image") or []
        artwork = (images[-1] or {}).get("label") if isinstance(images, list) and images else ""
        artist = row.get("im:artist") if isinstance(row.get("im:artist"), dict) else {}
        category = ((row.get("category") or {}).get("attributes") or {}) if isinstance(row.get("category"), dict) else {}
        songs.append({"name": _clean(name, 50), "artist": _clean(artist.get("label"), 40),
                      "artwork": str(artwork or ""),
                      "artist_url": artist_page((artist.get("attributes") or {}).get("href")),
                      "genre": genre_zh(category.get("label")),
                      "released": _release_day((row.get("im:releaseDate") or {}).get("label")
                                               if isinstance(row.get("im:releaseDate"), dict) else "")})
    if not songs:
        raise ValueError("iTunes returned no songs")
    return {"songs": songs[:MAX_SONGS], "chart": "itunes"}


def fetch_songs(context):
    """Apple Music's most played, or the iTunes Store's top songs when Apple's feed is down."""
    try:
        data = normalize_songs(_get(APPLE_SONGS_URL, context, max_bytes=256 * 1024, timeout=APPLE_SONGS_TIMEOUT))
        return {**data, "chart": "apple_music"}
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - any Apple failure falls through to the iTunes chart.
        logger.info("Apple Music chart unavailable (%s); using the iTunes Store chart", type(exc).__name__)
    return normalize_itunes_songs(_get(ITUNES_SONGS_URL, context, max_bytes=256 * 1024))


def valid_songs(data):
    return bool((data or {}).get("songs"))


# --- Spotify: weekly top songs, global -------------------------------------------------------

def normalize_spotify(payload):
    """The weekly global chart's first songs: each with its place, last week's (None for a song new
    to the chart or back on it) and whether it is new, and the chart's last day ("day")."""
    charts = (payload or {}).get("chartEntryViewResponses") if isinstance(payload, dict) else None
    songs, day = [], ""
    for chart in charts if isinstance(charts, list) else []:
        shown = (chart or {}).get("displayChart") if isinstance(chart, dict) else None
        if not isinstance(shown, dict) or (shown.get("chartMetadata") or {}).get("alias") != SPOTIFY_SONGS_CHART:
            continue
        day = _release_day(shown.get("date"))
        for row in chart.get("entries") or []:
            track = (row or {}).get("trackMetadata") if isinstance(row, dict) else None
            entry = row.get("chartEntryData") if isinstance(track, dict) else None
            name = _clean(track.get("trackName"), 50) if isinstance(track, dict) else ""
            if not name or not isinstance(entry, dict):
                continue
            artists = [_clean(artist.get("name"), 30) for artist in track.get("artists") or []
                       if isinstance(artist, dict) and artist.get("name")]
            songs.append({"name": name, "artist": _clean(", ".join(artists[:3]), 40),
                          "artwork": https(track.get("displayImageUri")), "rank": _count(entry.get("currentRank")),
                          "previous": _count(entry.get("previousRank")) or None,
                          "new": entry.get("entryStatus") == "NEW_ENTRY"})
            if len(songs) >= MAX_SONGS:
                break
        break
    if not songs:
        raise ValueError("Spotify returned no weekly songs")
    return {"songs": songs, "chart": "spotify", **({"day": day} if day else {})}


def fetch_spotify(context):
    return normalize_spotify(_get(SPOTIFY_CHARTS_URL, context, max_bytes=512 * 1024))


def spotify_move(song):
    """A song's move on Spotify's chart since last week: "new", places gained (+) or lost (-), or
    None for one back on the chart (it has no last week to compare)."""
    if song.get("new"):
        return "new"
    if not song.get("previous") or not song.get("rank"):
        return None
    return int(song["previous"]) - int(song["rank"])


def music_chart(payload, now):
    """The chart the songs card shows now: Apple's and Spotify's take turns every MUSIC_TURN_SECONDS;
    either stands alone while the other is not at hand."""
    apple = ((payload.get("songs") or {}).get("data")) or {}
    spotify = ((payload.get("spotify") or {}).get("data")) or {}
    turn = int(now.timestamp()) // MUSIC_TURN_SECONDS % 2 if now is not None else 0
    if valid_songs(spotify) and (turn or not valid_songs(apple)):
        return spotify
    return apple


# --- Chinese Wikipedia: most read ----------------------------------------------------------

def view_trend(article):
    """An article's daily reads over the feed's last days (``view_history``, oldest first, five at
    most), or [] when the feed gives fewer than three."""
    days = article.get("view_history") if isinstance(article, dict) else None
    reads = [_count(day.get("views")) for day in days if isinstance(day, dict)] if isinstance(days, list) else []
    return reads[-5:] if len(reads) >= 3 else []


def normalize_most_read(payload):
    """The top articles of a featured feed's most-read list, with the UTC day they were read on
    ("day", from the list's own "2026-11-06Z") when the feed names it."""
    mostread = (payload or {}).get("mostread") or {}
    articles = []
    for row in mostread.get("articles") or []:
        title = _clean(row.get("normalizedtitle") or row.get("title"), 30)
        if not title or WIKI_SKIP.search(title):
            continue
        articles.append({"title": title, "views": _count(row.get("views")),
                         "description": _clean(row.get("description"), 30), "trend": view_trend(row)})
        if len(articles) >= MAX_ARTICLES:
            break
    if not articles:
        raise ValueError("Wikipedia returned no most-read articles")
    day = re.fullmatch(r"(\d{4}-\d{2}-\d{2})Z?", str(mostread.get("date") or "").strip())
    return {"articles": articles, **({"day": day.group(1)} if day else {})}


def fetch_most_read(now, context):
    """The newest most-read list out: the featured feed for UTC yesterday carries the reads of the
    finished day before it, once Wikimedia has loaded that day's page views. The load can run more
    than a day late (at 00:42 UTC on 2026-11-09 the feed for 11-08 still had no list), so a feed
    without its list falls back to the one a day earlier."""
    newest = now.astimezone(timezone.utc) - timedelta(days=1)
    for back in range(WIKI_FEED_DAYS):
        day = newest - timedelta(days=back)
        try:
            return normalize_most_read(_get(WIKI_FEED_URL.format(date=day), context, max_bytes=1024 * 1024))
        except TaskCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - a list not out yet (or that day's feed down) tries the day before.
            if back + 1 >= WIKI_FEED_DAYS:
                raise
            logger.info("Wikipedia most read for %s not out (%s); using the day before", day.date(), type(exc).__name__)


def valid_most_read(data):
    return bool((data or {}).get("articles"))


# --- Chess.com daily puzzle ----------------------------------------------------------------

def normalize_puzzle(payload):
    fen = str((payload or {}).get("fen") or "")
    if not re.fullmatch(r"[pnbrqkPNBRQK1-8/]+ [wb] [-KQkq]+ [-a-h1-8]+ \d+ \d+", fen):
        raise ValueError("Chess.com returned no puzzle position")
    moves = re.sub(r"\[[^\]]*\]", "", str(payload.get("pgn") or ""))
    moves = " ".join(re.sub(r"(?:1-0|0-1|1/2-1/2|\*)\s*$", "", moves.strip()).split())
    plies = [token for token in moves.split() if not re.fullmatch(r"\d+\.+", token)]
    side_moves = (len(plies) + 1) // 2
    return {"title": _clean(payload.get("title"), 40), "fen": fen, "to_move": fen.split()[1],
            "image": str(payload.get("image") or ""), "solution": moves[:80],
            "mate_in": side_moves if plies and plies[-1].endswith("#") else None}


def fetch_puzzle(context):
    return normalize_puzzle(_get(CHESS_URL, context, max_bytes=64 * 1024))


def valid_puzzle(data):
    return bool((data or {}).get("fen"))


# --- NASA EPIC: the whole Earth ------------------------------------------------------------

def normalize_epic(payload):
    """The day's natural-colour frames (UTC), oldest first, each with where its centre looks."""
    frames = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("image") or "")
        try:
            taken = datetime.strptime(str(row.get("date")), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if not re.fullmatch(r"epic_1b_\d{14}", name):
            continue
        centre = row.get("centroid_coordinates") or {}
        frames.append({"taken": taken.isoformat(), "image": EPIC_IMAGE_URL.format(date=taken, name=name),
                       "lat": float(centre.get("lat") or 0), "lon": float(centre.get("lon") or 0)})
    if not frames:
        raise ValueError("EPIC returned no frames")
    frames.sort(key=lambda frame: frame["taken"])
    return {"frames": frames}


def fetch_epic(context):
    return normalize_epic(_get(EPIC_URL, context, max_bytes=256 * 1024))


def valid_epic(data):
    return bool((data or {}).get("frames"))


def epic_frame_index(epic, now):
    """The frame whose UTC time of day is nearest now's, so the globe turns through the day."""
    frames = (epic or {}).get("frames") or []
    if not frames:
        return None
    minute = now.astimezone(timezone.utc).hour * 60 + now.astimezone(timezone.utc).minute

    def distance(frame):
        taken = datetime.fromisoformat(frame["taken"])
        delta = abs(taken.hour * 60 + taken.minute - minute)
        return min(delta, 1440 - delta)

    return min(range(len(frames)), key=lambda index: distance(frames[index]))


def epic_frames_ahead(epic, now, count):
    """The frame for now and the ``count - 1`` the clock turns to next, as indexes."""
    frames = (epic or {}).get("frames") or []
    index = epic_frame_index(epic, now)
    return [] if index is None else [(index + step) % len(frames) for step in range(min(count, len(frames)))]


def epic_frames_by_nearness(epic, now):
    """Every frame's index, the one whose time of day is nearest now's first."""
    frames = (epic or {}).get("frames") or []
    minute = now.astimezone(timezone.utc).hour * 60 + now.astimezone(timezone.utc).minute

    def distance(index):
        taken = datetime.fromisoformat(frames[index]["taken"])
        delta = abs(taken.hour * 60 + taken.minute - minute)
        return min(delta, 1440 - delta)

    return sorted(range(len(frames)), key=distance)


def facing(lat, lon):
    """Which part of the globe the frame looks at, in Chinese."""
    if lon <= -100 or lon >= 150:
        place = "太平洋"
    elif -100 < lon <= -30:
        place = "美洲"
    elif -30 < lon <= 60:
        place = "非洲与欧洲" if lat >= -10 else "大西洋" if lon < 10 else "非洲"
    elif 60 < lon <= 100:
        place = "印度洋"
    else:
        place = "亚洲与澳洲"
    return place + "上空"
