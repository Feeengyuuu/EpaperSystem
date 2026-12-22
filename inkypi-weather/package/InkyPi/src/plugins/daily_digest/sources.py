"""万象速览's sources: small keyless feeds, each fetched and cached on its own.

- 一言 (v1.hitokoto.cn, category i): a line of classical poetry, its work and poet.
- NetEase Cloud Music's soaring, new, original and hot charts: each chart's top three songs with their
  album covers, from its playlist detail cut to three tracks (music.163.com/api/v6/playlist/detail,
  n=3, 26 KB; the full playlists run to 600 KB and the chart summary, 94 KB, names the songs only).
  The covers come from NetEase's image CDN at 200 px (?param=200y200, about 8 KB each).
- Douban's mobile collections (m.douban.com/rexxar): films now showing in Chinese cinemas and the
  American series people are watching, with their Douban ratings and posters (the 270 px copies,
  about 17 KB each). Douban and its image CDN answer only with its own mobile page as the Referer.
- Headlines from DW 中文 (rss.dw.com), 纽约时报中文网 (cn.nytimes.com) and 少数派 (sspai.com), and the
  picture of each one's latest story: the Times' feed carries it, the others' article page names it.
- ESA/Webb's and ESA/Hubble's pictures of the month (their listing pages, each picture's 700 px copy).
- NYT Games' Wordle answer for yesterday, never today's, and today's xkcd.

Every fetcher returns a small normalised dict and raises on anything it cannot read, so a failing
provider only loses its own card. The live sun (SDO) is a picture, fetched by the plugin.
"""

from __future__ import annotations

import calendar
import html
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import feedparser

from plugins.daily_ai_news.news_text import TRADITIONAL_PHRASE_REPLACEMENTS, TRADITIONAL_TO_SIMPLIFIED
from utils.http_client import HttpClientError, create_single_attempt_http_client, get_http_client


logger = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")
USER_AGENT = "InkyPi DailyDigest/1.0 (personal e-paper display)"
REQUEST_TIMEOUT = (3, 10)
HITOKOTO = "https://v1.hitokoto.cn/"
# A line longer than this does not fit the header beside the title.
POEM_MAX_LENGTH = 24
NETEASE_PLAYLIST = "https://music.163.com/api/v6/playlist/detail"
NETEASE_REFERER = "https://music.163.com/"
# The charts the page reads, by their ids: soaring, new, original, hot.
NETEASE_CHARTS = {19723756: "飙升榜", 3779629: "新歌榜", 2884035: "原创榜", 3778678: "热歌榜"}
MUSIC_IMAGE_HOST = re.compile(r"^(p\d+\.music\.126\.net|is\d+-ssl\.mzstatic\.com)$")
# Billboard's Hot 100 as a community mirror keeps it (weekly, 12 KB), and the iTunes Store's
# search for each song's cover, album and length.
BILLBOARD_URL = "https://raw.githubusercontent.com/mhollingshead/billboard-hot-100/main/recent.json"
BILLBOARD_ID = "billboard"
ITUNES_SEARCH = "https://itunes.apple.com/search"
MUSIC_COVER_SIZE = "200y200"
DOUBAN = "https://m.douban.com/rexxar/api/v2/subject_collection/{collection}/items"
DOUBAN_REFERER = "https://m.douban.com/movie/"
DOUBAN_COLLECTIONS = {"showing": "movie_showing", "us_tv": "tv_american"}
DOUBAN_IMAGE_HOST = re.compile(r"^img\d+\.doubanio\.com$")
# Douban's posters come in s_ (270 px wide), m_ and l_ copies.
DOUBAN_POSTER_SIZE = "s_ratio_poster"
NEWS_FEEDS = {"dw": "https://rss.dw.com/rdf/rss-chi-all", "nyt": "https://cn.nytimes.com/rss/",
              "sspai": "https://sspai.com/feed"}
# A story's page names its picture within its first 48 KB (DW's at 11 KB, 少数派's at 5 KB).
ARTICLE_HOSTS = ("www.dw.com", "cn.nytimes.com", "sspai.com")
ARTICLE_HEAD_BYTES = 48 * 1024
NEWS_IMAGE_HOST = re.compile(r"^(static\.dw\.com|static01\.nyt\.com|(?:cdn|cdnfile|rssfile)\.sspai\.com)$")
# 少数派's image host scales its originals (some run to several MB) on request.
SSPAI_IMAGE_SIZE = "imageMogr2/auto-orient/thumbnail/640x/format/jpg"
# The Picture of the Month pages (10-17 KB). Their RSS feeds went stale on 2026-11-02 (Webb's
# listed nothing, Hubble's served its 2025 Picture of the Week), the pages did not.
SPACE_PAGES = {"webb": "https://esawebb.org/images/potm/", "hubble": "https://esahubble.org/images/potm/"}
SPACE_IMAGE_HOSTS = ("cdn.esawebb.org", "cdn.esahubble.org")
# Each picture's 700 px copy (80-140 KB), a fifth of its 1280 px "screen" copy.
SPACE_IMAGE_SIZE = "thumb700x"
WORDLE = "https://www.nytimes.com/svc/wordle/v2/{day}.json"
SUN = "https://sdo.gsfc.nasa.gov/assets/img/latest/latest_512_0193.jpg"
SUN_HOST = "sdo.gsfc.nasa.gov"
JSON_MAX_BYTES = 256 * 1024
FEED_MAX_BYTES = 512 * 1024
NEWS_ITEMS = 6
MEDIA_ITEMS = 6
SPACE_ITEMS = 3
TRACKS = 3


def local_now(now=None, zone=PACIFIC):
    value = now or datetime.now(zone)
    return value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)


def device_zone(name):
    """The device's configured time zone, Pacific when it names none the system knows."""
    try:
        return ZoneInfo(str(name)) if name else PACIFIC
    except (ZoneInfoNotFoundError, ValueError):
        return PACIFIC


_WRITTEN_ZHU = re.compile("(?<=[显顯卓昭名土原专專编編译譯巨])著|著(?=[名作称稱述者录錄])")


def simplified(text):
    """``text`` in Simplified Chinese, one line, without invisible format marks (a stray U+200E)."""
    value = html.unescape(str(text or ""))
    value = "".join(char for char in value if unicodedata.category(char) != "Cf")
    value = " ".join(value.split())
    for traditional, replacement in TRADITIONAL_PHRASE_REPLACEMENTS:
        value = value.replace(traditional, replacement)
    # 著 is 着 only as the particle ("看著"); in 显著, 著名 and their like it is the simplified word already.
    parts = _WRITTEN_ZHU.split(value)
    return "著".join(part.translate(TRADITIONAL_TO_SIMPLIFIED) for part in parts)


def _clean(text, limit):
    return simplified(text)[:limit].strip()


def _number(value):
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _get(url, context, *, kind="json", max_bytes=JSON_MAX_BYTES, params=None, headers=None, client=None):
    context.raise_if_cancelled()
    request = {"context": context, "timeout": REQUEST_TIMEOUT, "max_bytes": max_bytes, "params": params,
               "headers": {"User-Agent": USER_AGENT, **(headers or {})}}
    client = client if client is not None else get_http_client()
    if kind == "json":
        data = client.request_json("GET", url, **request).data
    elif kind == "text":
        data = client.request_text("GET", url, **request).data
    else:
        data = client.request_bytes("GET", url, **request).data
    context.raise_if_cancelled()
    return data


# --- 一言 ----------------------------------------------------------------------------------------

_CJK = "[" + chr(0x3000) + "-" + chr(0x9FFF) + chr(0xFF00) + "-" + chr(0xFFEF) + "]"
_CJK_GAP = re.compile(rf"(?<={_CJK})\s+(?={_CJK})")


def normalize_poem(payload):
    payload = payload if isinstance(payload, dict) else {}
    # A line broken across two rows reads as one: no space between Chinese characters.
    text = _CJK_GAP.sub("", _clean(payload.get("hitokoto"), 80))
    if not text:
        raise ValueError("Hitokoto returned no line")
    author = _clean(payload.get("from_who"), 30)
    return {"text": text, "work": _clean(payload.get("from"), 40),
            "author": "" if author in ("佚名", "未知") else author, "id": str(payload.get("uuid") or "")}


def fetch_poem(context):
    return normalize_poem(_get(HITOKOTO, context, params={"c": "i", "max_length": POEM_MAX_LENGTH, "encode": "json"}))


def valid_poem(data):
    return isinstance(data, dict) and bool(data.get("text"))


# --- NetEase Cloud Music -------------------------------------------------------------------------

def safe_music_image(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not MUSIC_IMAGE_HOST.match(parts.hostname or ""):
        return None
    return url


def music_cover(value):
    """An album cover's 200 px copy over https, or None for a picture off NetEase's image CDN."""
    url = str(value or "").strip().split("?")[0]
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return safe_music_image(f"{url}?param={MUSIC_COVER_SIZE}" if url else "")


def _chart_moves(playlist):
    """{song id: (last rank or None, soaring ratio or None)} from the chart's trackIds, where NetEase
    keeps each song's place in the last edition ("lr", from 0; absent for a newcomer) and, on the
    soaring chart, how far its plays rose ("ratio", in %). Empty when the chart keeps no last ranks."""
    entries = [entry for entry in playlist.get("trackIds") or [] if isinstance(entry, dict)]
    if not any("lr" in entry or "ratio" in entry for entry in entries):
        return {}
    moves = {}
    for entry in entries:
        last = _number(entry.get("lr"))
        ratio = _number(entry.get("ratio"))
        moves[entry.get("id")] = (int(last) + 1 if last is not None and last >= 0 else None,
                                  int(ratio) if ratio is not None and ratio > 0 else None)
    return moves


def _published(value):
    """A song's release day ("2026-10-30") from NetEase's publishTime in ms; "" when it gives none
    (0, or a date before 1950 that stands for unknown)."""
    stamp = _number(value)
    if not stamp or stamp <= 0:
        return ""
    day = datetime.fromtimestamp(stamp / 1000, timezone.utc).astimezone(timezone(timedelta(hours=8))).date()
    return day.isoformat() if day.year >= 1950 else ""


def normalize_chart(payload, chart_id):
    """One NetEase chart: its name, when it was last updated, its top songs with artists, covers,
    album, release day, length and how each moved since the last edition."""
    playlist = (payload or {}).get("playlist") if isinstance(payload, dict) else None
    if not isinstance(playlist, dict):
        raise ValueError("NetEase returned no playlist")
    moves = _chart_moves(playlist)
    tracks = []
    for raw in playlist.get("tracks") or []:
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        artists = "/".join(_clean(artist.get("name"), 30) for artist in raw.get("ar") or []
                           if isinstance(artist, dict) and artist.get("name"))
        album = raw.get("al") or {}
        seconds = _number(raw.get("dt"))
        track = {"title": _clean(raw.get("name"), 60), "artist": artists[:60],
                 "cover": music_cover(album.get("picUrl")), "album": _clean(album.get("name"), 40),
                 "published": _published(raw.get("publishTime")),
                 "seconds": int(seconds // 1000) if seconds and 0 < seconds < 3600 * 1000 else None}
        if moves:
            last, ratio = moves.get(raw.get("id"), (None, None))
            track.update({"last_rank": last, "soaring": ratio})
        tracks.append(track)
    if not tracks:
        raise ValueError("NetEase chart lists no songs")
    stamp = _number(playlist.get("updateTime"))
    updated = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat() if stamp else ""
    return {"id": int(chart_id), "name": NETEASE_CHARTS.get(int(chart_id), _clean(playlist.get("name"), 12)),
            "updated": updated, "tracks": tracks[:TRACKS]}


def fetch_chart(chart_id, context):
    payload = _get(NETEASE_PLAYLIST, context, params={"id": int(chart_id), "n": TRACKS, "s": 0},
                   headers={"Referer": NETEASE_REFERER})
    return normalize_chart(payload, chart_id)


def valid_chart(data):
    return isinstance(data, dict) and bool(data.get("tracks"))


# --- Billboard Hot 100 -----------------------------------------------------------------------------

def normalize_billboard(payload):
    """This week's Hot 100 top songs: each with its place last week (None off the chart), its weeks
    on the chart and its peak; a song back after weeks away is marked a re-entry."""
    rows = (payload or {}).get("data") if isinstance(payload, dict) else None
    tracks = []
    for row in sorted((row for row in rows or [] if isinstance(row, dict) and row.get("song")),
                      key=lambda row: _number(row.get("this_week")) or 999):
        last, weeks, peak = (_number(row.get(key)) for key in ("last_week", "weeks_on_chart", "peak_position"))
        tracks.append({"title": _clean(row.get("song"), 60), "artist": _clean(row.get("artist"), 60), "cover": "",
                       "album": "", "published": "", "seconds": None,
                       "last_rank": int(last) if last else None, "reentry": not last and (weeks or 0) > 1,
                       "weeks": int(weeks) if weeks else None, "peak": int(peak) if peak else None})
        if len(tracks) >= TRACKS:
            break
    if not tracks:
        raise ValueError("Billboard chart lists no songs")
    return {"id": BILLBOARD_ID, "name": "Hot 100", "updated": str(payload.get("date") or "")[:10], "tracks": tracks}


def _itunes_song(track, context):
    """The song's cover (200 px), album, length and release day from the iTunes Store's search."""
    payload = _get(ITUNES_SEARCH, context, params={"term": f"{track['title']} {track['artist']}", "entity": "song",
                                                   "limit": 1, "country": "us"}, max_bytes=64 * 1024)
    found = next((item for item in (payload or {}).get("results") or [] if isinstance(item, dict)), None)
    if not found:
        return {}
    millis = _number(found.get("trackTimeMillis"))
    album = re.sub(r" - (Single|EP)$", "", _clean(found.get("collectionName"), 60))
    return {"cover": safe_music_image(str(found.get("artworkUrl100") or "").replace("100x100bb", "200x200bb")) or "",
            "album": album[:40], "seconds": int(millis // 1000) if millis and 0 < millis < 3600 * 1000 else None,
            "published": str(found.get("releaseDate") or "")[:10]}


def fetch_billboard(context):
    chart = normalize_billboard(_get(BILLBOARD_URL, context, max_bytes=64 * 1024))
    for track in chart["tracks"]:
        try:
            track.update(_itunes_song(track, context))
        except (HttpClientError, ValueError, TypeError) as error:
            logger.info("No iTunes match for a Billboard song: %s", type(error).__name__)
    return chart


# --- Douban ----------------------------------------------------------------------------------------

def safe_douban_image(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or not DOUBAN_IMAGE_HOST.match(parts.hostname or ""):
        return None
    return url


def douban_poster(value):
    """A poster's 270 px copy (Douban's s_ratio_poster), or None for a picture off its image CDN."""
    url = re.sub(r"/view/photo/[a-z]_ratio_poster/", f"/view/photo/{DOUBAN_POSTER_SIZE}/", str(value or "").strip())
    return safe_douban_image(url)


def normalize_douban(payload):
    items = []
    for raw in (payload or {}).get("subject_collection_items") or []:
        if not isinstance(raw, dict) or not raw.get("title"):
            continue
        rating = _number((raw.get("rating") or {}).get("value"))
        # "2026 / 美国 / 剧情 惊悚 / director / cast": the year, countries and genres.
        parts = [part.strip() for part in simplified(raw.get("card_subtitle")).split("/")]
        picture = (raw.get("cover") or {}).get("url") or (raw.get("pic") or {}).get("normal")
        items.append({"title": _clean(raw.get("title"), 40), "rating": rating if rating and rating > 0 else None,
                      "year": _clean(raw.get("year"), 4), "region": parts[1].split(" ")[0] if len(parts) > 1 else "",
                      "genres": parts[2].split(" ")[:2] if len(parts) > 2 else [], "poster": douban_poster(picture)})
    if not items:
        raise ValueError("Douban returned no titles")
    return {"items": items[:MEDIA_ITEMS]}


def fetch_douban(collection, context):
    url = DOUBAN.format(collection=DOUBAN_COLLECTIONS[collection])
    return normalize_douban(_get(url, context, params={"start": 0, "count": 10},
                                 headers={"Referer": DOUBAN_REFERER}))


def valid_items(data):
    return isinstance(data, dict) and bool(data.get("items"))


# --- Headlines -------------------------------------------------------------------------------------

def _entry_time(entry):
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    return datetime.fromtimestamp(calendar.timegm(stamp), timezone.utc).isoformat() if stamp else ""


_INLINE_IMAGE = re.compile(r"<img\b[^>]*\bsrc=[\"']([^\"']+)[\"']", re.I)
_PAGE_IMAGE = re.compile(r"<meta\b(?=[^>]*\bproperty=[\"']og:image[\"'])[^>]*\bcontent=[\"']([^\"']+)[\"']", re.I)


def safe_news_image(value):
    parts = urlsplit(str(value or ""))
    return value if parts.scheme == "https" and NEWS_IMAGE_HOST.fullmatch(parts.netloc or "") else None


def news_image(value):
    """A story's picture on its outlet's own image host, at a size the page needs; None for any other."""
    url = safe_news_image(html.unescape(str(value or "").strip()))
    if url and urlsplit(url).netloc.endswith("sspai.com"):
        url = f"{url.split('?')[0]}?{SSPAI_IMAGE_SIZE}"
    return url


def _article_link(value):
    parts = urlsplit(str(value or ""))
    return parts.scheme == "https" and parts.netloc in ARTICLE_HOSTS


def fetch_article_picture(link, context):
    """{"image": the picture a story's own page names, or None when it names none}."""
    if not _article_link(link):
        raise ValueError("not a known outlet's story")
    context.raise_if_cancelled()
    page = get_http_client().request_text_head("GET", link, max_bytes=ARTICLE_HEAD_BYTES, timeout=REQUEST_TIMEOUT,
                                               context=context, headers={"User-Agent": USER_AGENT}).data
    found = _PAGE_IMAGE.search(str(page or ""))
    return {"image": news_image(found.group(1)) if found else None}


def valid_article_picture(data):
    return isinstance(data, dict) and "image" in data and (data["image"] is None or bool(safe_news_image(data["image"])))


def normalize_news(content):
    feed = feedparser.parse(content)
    items, seen = [], set()
    for entry in feed.entries:
        title = _clean(entry.get("title"), 120)
        if not title or title in seen:
            continue
        seen.add(title)
        link = str(entry.get("link") or "")
        found = _INLINE_IMAGE.search(str(entry.get("summary") or ""))
        items.append({"title": title, "time": _entry_time(entry), "link": link if _article_link(link) else "",
                      "image": news_image(found.group(1)) if found else None})
    if not items:
        raise ValueError("feed returned no headlines")
    items.sort(key=lambda item: item["time"], reverse=True)
    return {"items": items[:NEWS_ITEMS]}


def fetch_news(name, context):
    url = NEWS_FEEDS[name]
    try:
        content = _get(url, context, kind="bytes", max_bytes=FEED_MAX_BYTES)
    except HttpClientError as error:
        # Only a transport failure warrants another connection. HTTP status,
        # decoding and size errors are subclasses and go straight to SourceBook.
        if name != "nyt" or type(error) is not HttpClientError:
            raise
        context.raise_if_cancelled()
        if context.remaining_seconds() < 2:
            raise
        with create_single_attempt_http_client() as client:
            content = _get(url, context, kind="bytes", max_bytes=FEED_MAX_BYTES, client=client)
    return normalize_news(content)


# --- pictures of the month ----------------------------------------------------------------------------

def safe_space_image(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in SPACE_IMAGE_HOSTS:
        return None
    return url


_SPACE_ENTRY = re.compile(r'<a href="/images/(potm\d{4}[a-z])/">', re.I)
_SPACE_TITLE = re.compile(r'class="news-title[^"]*"[^>]*>\s*([^<]+?)\s*</div>', re.I)
_SPACE_DATE = re.compile(r"<strong>\s*(\d{1,2} [A-Za-z]+ \d{4})\s*</strong>")


def normalize_space(page, name):
    """The newest pictures on ESA/Webb's or ESA/Hubble's Picture of the Month page, newest first:
    each one's title, publication date and its 700 px copy on the site's CDN."""
    host = SPACE_IMAGE_HOSTS[0] if name == "webb" else SPACE_IMAGE_HOSTS[1]
    items, seen = [], set()
    parts = _SPACE_ENTRY.split(page or "")
    for code, block in zip(parts[1::2], parts[2::2]):
        title = _SPACE_TITLE.search(block)
        if code in seen or not title:
            continue
        seen.add(code)
        stamp = _SPACE_DATE.search(block)
        try:
            published = datetime.strptime(stamp.group(1), "%d %B %Y").date().isoformat() if stamp else ""
        except ValueError:
            published = ""
        items.append({"title": _clean(title.group(1), 120), "code": code, "time": published,
                      "image": f"https://{host}/archives/images/{SPACE_IMAGE_SIZE}/{code}.jpg"})
        if len(items) == SPACE_ITEMS:
            break
    if not items:
        raise ValueError("page lists no pictures")
    return {"items": items}


def fetch_space(name, context):
    return normalize_space(_get(SPACE_PAGES[name], context, kind="text", max_bytes=FEED_MAX_BYTES), name)


def space_pick(webb, hubble, today):
    """Which picture of the month leads today: Webb's and Hubble's take turns by the day, and one
    whose feed failed gives way to the other. ("webb" | "hubble", the picture) or (None, None)."""
    order = ["webb", "hubble"] if today.toordinal() % 2 == 0 else ["hubble", "webb"]
    found = {"webb": ((webb or {}).get("items") or [None])[0], "hubble": ((hubble or {}).get("items") or [None])[0]}
    for name in order:
        if found[name]:
            return name, found[name]
    return None, None


# --- Wordle -----------------------------------------------------------------------------------------

def wordle_day(now):
    """Yesterday in the device's time zone: the page never shows today's answer."""
    return (now.date() - timedelta(days=1)).isoformat()


def normalize_wordle(payload, day):
    payload = payload if isinstance(payload, dict) else {}
    solution = str(payload.get("solution") or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{5}", solution) or str(payload.get("print_date") or "") != day:
        raise ValueError("Wordle returned no answer for the day")
    number = payload.get("days_since_launch")
    return {"day": day, "solution": solution, "number": int(number) if isinstance(number, int) else None}


def fetch_wordle(day, context):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(day)):
        raise ValueError("not a date")
    return normalize_wordle(_get(WORDLE.format(day=day), context), day)


def valid_wordle(data):
    return isinstance(data, dict) and bool(re.fullmatch(r"[A-Z]{5}", str(data.get("solution") or "")))


# --- xkcd: today's comic ----------------------------------------------------------------------------

XKCD = "https://xkcd.com/info.0.json"
XKCD_IMAGE_HOST = "imgs.xkcd.com"


def safe_xkcd_image(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.hostname == XKCD_IMAGE_HOST else None


def normalize_xkcd(payload):
    payload = payload if isinstance(payload, dict) else {}
    image = safe_xkcd_image(payload.get("img"))
    title = _clean(payload.get("safe_title") or payload.get("title"), 60)
    if not image or not title or not isinstance(payload.get("num"), int):
        raise ValueError("xkcd returned no comic")
    return {"kind": "xkcd", "num": payload["num"], "title": title, "image": image}


def fetch_xkcd(context):
    return normalize_xkcd(_get(XKCD, context))


def valid_xkcd(data):
    return isinstance(data, dict) and data.get("kind") == "xkcd" and bool(data.get("image"))


# --- The sun ----------------------------------------------------------------------------------------

def safe_sun_image(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != SUN_HOST:
        return None
    return url


def sun_url(stamp):
    """SDO's latest 193 Å picture, its URL marked with ``stamp`` (a refresh slot), so each slot
    caches its own copy: SDO always serves the latest picture under one name."""
    return f"{SUN}?slot={int(stamp)}"
