"""Read official Steam announcements. Prefer the store's localized events,
then the public Steam Web API's game feed. Only accept image IDs, never post URLs.
"""

import html
import json
import logging
import re
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from runtime.refresh_contracts import TaskCancelled
from utils.http_client import get_http_client

try:
    PACIFIC = ZoneInfo("America/Los_Angeles")
except ZoneInfoNotFoundError:
    PACIFIC = timezone.utc

USER_AGENT = "InkyPi GameUpdates/1.0 (personal e-paper display)"
EVENTS = "https://store.steampowered.com/events/ajaxgetadjacentpartnerevents/"
NEWS = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"
STORE = "https://store.steampowered.com/api/appdetails"
CLAN_FEED = "steam_community_announcements"
CDN = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/"
CLAN_CDN = "https://clan.akamai.steamstatic.com/images/"
COUNT = 8
KINDS = ("补丁", "赛事", "试玩", "特卖", "公告")
logger = logging.getLogger(__name__)


def cover(app):
    return f"{CDN}{app}/header.jpg"


def logo(app):
    """Valve's Steam library transparent game logo, published by the game's owner."""
    return f"{CDN}{app}/logo.png"


def safe_image_url(url):
    if not isinstance(url, str):
        return None
    if re.fullmatch(re.escape(CDN) + r"[1-9][0-9]{0,9}/(?:header\.jpg|logo\.png)", url):
        return url
    if re.fullmatch(re.escape(CLAN_CDN) + r"[1-9][0-9]{0,9}/[a-f0-9]{40}\.(?:jpg|png)", url):
        return url
    return None


def _event_art(event, body):
    try:
        metadata = json.loads(event.get("jsondata") or "{}")
    except (TypeError, ValueError, RecursionError):
        return None
    choices = metadata.get("localized_capsule_image") if isinstance(metadata, dict) else None
    if not isinstance(choices, list):
        return None
    for i in (6, 0):  # Steam Simplified Chinese, then English.
        if len(choices) > i and isinstance(choices[i], str):
            url = safe_image_url(f"{CLAN_CDN}{body.get('clanid')}/{choices[i]}")
            if url:
                return url
    return None


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def clean(value):
    """Drop Steam's BBCode, media, links and greetings. Keep meaningful subheadings."""
    if not isinstance(value, str):
        return ""
    text = html.unescape(value[:5000])
    text = re.sub(r"(?is)\[(img|previewyoutube|previewyoutu|video|previewimg|dynamiclink)\b[^\]]*].*?\[/\1]", " ", text)
    text = re.sub(r"(?i)\[/?(?:p|h[1-6]|list|\*|olist|br|li|hr)(?:\s[^]]*|=[^]]*)?]", "\n", text)
    text = re.sub(r"(?i)\[/?(?:b|i|u|s|url|spoiler|table|tr|td|quote|code|strike|color|size)(?:=[^]]*)?]", "", text)
    text = re.sub(r"(?i)<[^<>]{1,500}>|\{STEAM_[^}]+\}\S*|https?://[^\s\[\]<>]+", "", text)
    parts = []
    for line in text.splitlines():
        line = " ".join(line.split()).strip("\\[] \t")
        if not line or re.fullmatch(r"(?:各位|亲爱的|尊敬的).{0,9}[：:！!，,]", line):
            continue
        if parts and not parts[-1].endswith(tuple("。？！.!?:：，；")):
            parts.append(" · ")
        elif parts and parts[-1][-1:] in ".!?:":
            parts.append(" ")
        parts.append(line)
    return "".join(parts)[:480]


def category(title, event_type):
    if (event_type == 12 or re.search(
            r"版本更新|补丁|更新公告|更新日志|更新说明|修复公告|平衡性公告|\b(?:patch|hotfix)\b|^update\b", title, re.I)):
        return "补丁"
    if re.search(r"冠军|决赛|锦标赛|赛事|\b(?:major|finals|tournament|championships?)\b", title, re.I):
        return "赛事"
    if re.search(r"免费试玩|免费畅玩|\bfree (trial|weekend)\b", title, re.I):
        return "试玩"
    if re.search(r"优惠|特卖|折扣|\b(?:sale|discount)\b", title, re.I):
        return "特卖"
    return "公告"


def _entry(title, body, stamp, event_type=None, *, up=None, down=None, comments=None):
    title = clean(title)[:126]
    stamp = _int(stamp)
    if title and 946684800 <= stamp <= 4102444800:
        return {"title": title, "body": clean(body), "at": stamp, "kind": category(title, event_type),
                "up": _int(up, None), "down": _int(down, None), "comments": _int(comments, None)}
    return None


def events(payload, app):
    rows = {}
    for event in (payload.get("events") or []) if isinstance(payload, dict) else []:
        if (not isinstance(event, dict) or str(event.get("appid")) != app or event.get("hidden")
                or event.get("unlisted") or not event.get("published")):
            continue
        body = event.get("announcement_body")
        if not isinstance(body, dict) or body.get("hidden") or body.get("banned"):
            continue
        row = _entry(body.get("headline") or event.get("event_name"), body.get("body"), body.get("posttime"),
                     event.get("event_type"), up=body.get("voteupcount"), down=body.get("votedowncount"),
                     comments=body.get("commentcount"))
        if row:
            row["image"] = _event_art(event, body)
            rows[(row["title"], row["at"])] = row
    return sorted(rows.values(), key=lambda r: r["at"], reverse=True)[:COUNT]


def news(payload, app):
    data = (payload or {}).get("appnews")
    if not isinstance(data, dict) or str(data.get("appid")) != app:
        return []
    rows = {}
    for item in data.get("newsitems") or []:
        if not isinstance(item, dict) or item.get("feedname") != CLAN_FEED or str(item.get("appid")) != app:
            continue
        row = _entry(item.get("title"), item.get("contents"), item.get("date"))
        if row:
            rows[(row["title"], row["at"])] = row
    return sorted(rows.values(), key=lambda r: r["at"], reverse=True)[:COUNT]


def _get(url, params, context):
    context.raise_if_cancelled()
    return get_http_client().request_json("GET", url, params=params, headers={"User-Agent": USER_AGENT},
                                          timeout=(2, 4), max_bytes=768 * 1024, context=context).data


def fetch(app, name, context):
    rows = []
    try:
        data = _get(EVENTS, {"appid": app, "count_before": 0, "count_after": COUNT, "lang_list": "6_0",
                             "origin": "https://store.steampowered.com"}, context)
        rows = events(data, app)
    except TaskCancelled:
        raise
    except (RuntimeError, ValueError, OSError, TypeError) as error:
        logger.info("Steam localizations unavailable (%s)", type(error).__name__)
    if not rows:
        data = _get(NEWS, {"appid": app, "feeds": CLAN_FEED, "count": COUNT, "maxlength": 1600}, context)
        rows = news(data, app)
    if not rows:
        raise ValueError("Steam has no matching public announcement")
    if not name and context.remaining_seconds() > 2:
        try:
            store = _get(STORE, {"appids": app, "l": "schinese", "filters": "basic"}, context)
            name = clean(store[app]["data"]["name"])
        except TaskCancelled:
            raise
        except (KeyError, RuntimeError, ValueError, OSError, TypeError):
            pass
    return {"game": app, "name": (name or f"Steam #{app}")[:90], "rows": rows}


def valid(data, app):
    return (isinstance(data, dict) and data.get("game") == app and isinstance(data.get("name"), str)
            and isinstance(data.get("rows"), list) and 0 < len(data["rows"]) <= COUNT and all(
                isinstance(r, dict) and isinstance(r.get("title"), str) and bool(r["title"])
                and isinstance(r.get("body"), str) and r.get("kind") in KINDS
                and (r.get("image") is None or safe_image_url(r["image"]))
                and type(r.get("at")) is int and 946684800 <= r["at"] <= 4102444800
                and all(r.get(k) is None or (type(r[k]) is int and 0 <= r[k] < 10**10)
                        for k in ("up", "down", "comments")) for r in data["rows"]))
