"""The pictures of 整点新闻's stories: the lead's own, and one for each block of stories.

A story's photo is the one its article page names (its og:image or twitter:image; a 中新网 or DW page,
which names none, by the first photo of its body), else its RSS item's. The lead without either takes a
generated illustration of its topic (lead_backdrops/<kind>.jpg, one per news_art topic). A page is
read only on the outlets the page knows (ARTICLE_HOSTS), only its head, and only during a data
refresh; its answer is kept per link (a found picture for 7 days, a miss for 6 hours), so a redraw
reads what is kept and never fetches.
"""

from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image

from runtime.refresh_contracts import TaskCancelled
from utils.atomic_file import atomic_write_json
from utils.decoded_art import decoded_art_cache

from .news_sources import lead_image_url

logger = logging.getLogger(__name__)
BACKDROP_DIR = Path(__file__).resolve().parent / "lead_backdrops"
# The outlets whose article pages are read for their picture (the page's own feeds).
ARTICLE_HOSTS = ("bbc.co.uk", "bbc.com", "npr.org", "theguardian.com", "aljazeera.com", "dw.com", "pbs.org",
                 "abcnews.go.com", "abcnews.com", "chinanews.com.cn", "chinanews.com", "nytimes.com", "france24.com",
                 "rthk.hk")
PAGE_BYTES = 400 * 1024
PAGE_SECONDS = 8
PAGE_AGENT = "Mozilla/5.0 (compatible; InkyPi DailyNews/1.0; +https://github.com/Feeengyuuu/EpaperSystem)"
FOUND_TTL, MISSED_TTL = timedelta(days=7), timedelta(hours=6)
KEPT_LINKS = 200
_META = re.compile(r"<meta\b[^>]*(?:property|name)\s*=\s*[\"'](?:og:image(?::secure_url)?|twitter:image(?::src)?)[\"'][^>]*>",
                   re.I)
_CONTENT = re.compile(r"content\s*=\s*[\"']([^\"']+)[\"']", re.I)
# The photos of pages that name none: a 中新网 story's sit in its body on its image hosts
# (i2.chinanews.com.cn/simg/cmshd/... or /simg/ypt/...), a DW story's on its image server.
_BODY_PHOTO = re.compile(r"(?:https?:)?//(?:i\d\.chinanews\.com\.cn/simg/(?:cmshd|ypt)/[^\"'\s<>]+?\.(?:jpe?g|png)"
                         r"|static\.dw\.com/image/\d+_\d+\.(?:jpe?g|png|webp))", re.I)
# Where a 中新网 story's own body begins, and the marks of other stories' thumbnails.
_CHINANEWS_BODY, _THUMBNAIL = "left_zw", re.compile(r"_sl\.|700x1000", re.I)


def _absolute(url):
    url = html.unescape(str(url or "").strip())
    return "https:" + url if url.startswith("//") else url


def page_picture(text):
    """The picture an article page names for itself, on the outlets' image hosts; "" for none."""
    text = str(text or "")
    for tag in _META.findall(text):
        found = _CONTENT.search(tag)
        url = _absolute(found.group(1)) if found else ""
        # BBC's share picture carries its branded strip; its plain copy is at the same path.
        url = re.sub(r"/ace/branded_news/(\d+)/", r"/ace/standard/\1/", url)
        if lead_image_url(url):
            return url
    body = text[max(0, text.find(_CHINANEWS_BODY)):]
    urls = (_absolute(found.group(0)) for found in _BODY_PHOTO.finditer(body))
    return next((url for url in urls if lead_image_url(url) and not _THUMBNAIL.search(url)), "")


def _article_host(link):
    host = re.sub(r"^www\.", "", urlparse(str(link or "")).netloc.lower().split(":")[0])
    return urlparse(str(link or "")).scheme == "https" and any(host == item or host.endswith("." + item)
                                                               for item in ARTICLE_HOSTS)


def article_known(link, cache_path, now=None):
    """Whether the link's page was read recently enough that ``article_picture`` answers from what
    is kept (a page that named no picture counts for MISSED_TTL)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        kept = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        entry = kept[str(link or "")]
        return now - datetime.fromisoformat(entry["at"]) <= (FOUND_TTL if entry.get("picture") else MISSED_TTL)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def article_picture(link, cache_path, *, http, context, cached_only, now=None):
    """The picture the lead's article page names (kept per link), "" when it names none or is not
    at hand; the page is fetched only when ``cached_only`` is false."""
    link = str(link or "")
    if not link or not _article_host(link):
        return ""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    path = Path(cache_path)
    try:
        kept = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        kept = {}
    kept = kept if isinstance(kept, dict) else {}
    entry = kept.get(link) if isinstance(kept.get(link), dict) else None
    if entry is not None:
        try:
            fresh = now - datetime.fromisoformat(entry["at"]) <= (FOUND_TTL if entry.get("picture") else MISSED_TTL)
        except (KeyError, TypeError, ValueError):
            fresh = False
        if fresh or cached_only:
            return str(entry.get("picture") or "")
    if cached_only:
        return ""
    try:
        page = http.request_text_head("GET", link, max_bytes=PAGE_BYTES, timeout=PAGE_SECONDS, context=context,
                                      headers={"User-Agent": PAGE_AGENT})
        picture = page_picture(page.data)
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - the RSS picture or the topic's illustration stands in.
        logger.info("Lead article picture unavailable: %s", type(exc).__name__)
        return str((entry or {}).get("picture") or "")
    kept[link] = {"picture": picture, "at": now.isoformat()}
    while len(kept) > KEPT_LINKS:
        kept.pop(next(iter(kept)))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, kept)
    except (OSError, ValueError) as exc:
        logger.warning("Failed to keep the lead's article picture: %s", exc)
    return picture


@decoded_art_cache(maxsize=4)
def _backdrop(kind):
    for name in (kind, "news"):
        path = BACKDROP_DIR / f"{name}.jpg"
        if path.is_file():
            with Image.open(path) as image:
                return image.convert("RGB")
    return None


def topic_backdrop(kind):
    """A copy of the generated illustration for the lead's topic (the general news one for a topic
    without its own), or None without the art."""
    image = _backdrop(str(kind or "news"))
    return image.copy() if image is not None else None
