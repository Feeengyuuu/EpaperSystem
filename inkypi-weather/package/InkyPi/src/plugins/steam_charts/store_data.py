"""What Steam's own keyless services say about the overview's games.

The most played right now (ISteamChartsService), the week's best sellers (IStoreTopSellersService)
and each game's store item (IStoreBrowseService/GetItems: its reviews, its studio, its art), with a
studio's official logo from Wikidata (plugins.base_plugin.steam_studios). Every function takes the
HTTP client; failures are the caller's to handle.
"""

from __future__ import annotations

import json
from io import BytesIO

from plugins.base_plugin import steam_studios
from runtime.refresh_contracts import TaskCancelled
from utils.http_client import HttpStatusError
from utils.safe_image import ImageLimits, safe_open_image

CONCURRENT_URL = "https://api.steampowered.com/ISteamChartsService/GetGamesByConcurrentPlayers/v1/"
TOP_SELLERS_URL = "https://api.steampowered.com/IStoreTopSellersService/GetWeeklyTopSellers/v1/"
ASSET_URL = "https://shared.akamai.steamstatic.com/store_item_assets/"
TIMEOUT, CHART_BYTES, ITEMS_BYTES, WIKI_BYTES = 20, 256 * 1024, 2 * 1024 * 1024, 1024 * 1024
LOGO_LIMITS = ImageLimits(max_bytes=2 * 1024 * 1024, max_width=4096, max_height=4096, max_pixels=8_000_000)
LANGUAGE = "schinese"
# The store is asked as the US sees it; a game sold only elsewhere (the Japanese ウマ娘) is asked for
# again as these countries see it.
COUNTRY, OTHER_COUNTRIES = "US", ("JP", "CN")
# A studio's official logo here is its wordmark first: it names the studio where an emblem cannot.
WORDMARK_CLAIMS = ("P154", "P8972", "P2910")
WORDMARK_HEIGHT = 64


def _whole(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _response(payload):
    response = payload.get("response") if isinstance(payload, dict) else None
    return response if isinstance(response, dict) else {}


def most_played(client):
    """Steam's 100 most played games right now, in order: [{"appid", "players", "peak"}]."""
    ranks = _response(client.request_json("GET", CONCURRENT_URL, timeout=TIMEOUT, max_bytes=CHART_BYTES).data).get("ranks")
    rows = [{"appid": str(row["appid"]), "players": row["concurrent_in_game"], "peak": _whole(row.get("peak_in_game"))}
            for row in ranks or [] if isinstance(row, dict) and _whole(row.get("appid")) and _whole(row.get("concurrent_in_game"))]
    if not rows:
        raise ValueError("Steam's most played chart is empty")
    return sorted(rows, key=lambda row: -row["players"])


def weekly_sellers(client, count=6):
    """The US store's best sellers of the last full week: [{"appid", "rank", "name"}]."""
    query = {"country_code": COUNTRY, "context": {"language": LANGUAGE, "country_code": COUNTRY}, "page_count": count}
    ranks = _response(client.request_json(
        "GET", TOP_SELLERS_URL, params={"input_json": json.dumps(query, separators=(",", ":"))}, timeout=TIMEOUT,
        max_bytes=CHART_BYTES).data).get("ranks")
    rows = []
    for row in ranks or []:
        item = row.get("item") if isinstance(row, dict) and isinstance(row.get("item"), dict) else {}
        if not _whole(row.get("rank") if isinstance(row, dict) else 0) or not item.get("name"):
            continue
        rows.append({"appid": str(row.get("appid") or ""), "rank": row["rank"], "name": str(item["name"])})
    if not rows:
        raise ValueError("Steam's top sellers chart is empty")
    return rows[:count]


def store_items(client, appids):
    """{app id: store item} for these games, each as the first country that sells it sees it."""
    found, wanted = {}, [str(appid) for appid in dict.fromkeys(appids) if str(appid).isdecimal()]
    for country in (COUNTRY, *OTHER_COUNTRIES):
        if not wanted:
            break
        query = {"ids": [{"appid": int(appid)} for appid in wanted],
                 "context": {"language": LANGUAGE, "country_code": country},
                 "data_request": {"include_basic_info": True, "include_assets": True, "include_reviews": True}}
        try:
            payload = client.request_json(
                "GET", steam_studios.STORE_ITEMS_URL, params={"input_json": json.dumps(query, separators=(",", ":"))},
                timeout=TIMEOUT, max_bytes=ITEMS_BYTES).data
        except TaskCancelled:
            raise
        except Exception:
            if country == COUNTRY:
                raise
            break  # the games already found stand without the ones sold elsewhere
        for item in _response(payload).get("store_items") or []:
            appid = str(item.get("appid") or "") if isinstance(item, dict) else ""
            if appid in wanted and item.get("success") == 1 and item.get("visible") is not False:
                found[appid] = item
        wanted = [appid for appid in wanted if appid not in found]
    return found


def art_url(item, kind):
    """The address of one of a store item's pictures (``header`` 460x215, ``small_capsule``
    231x87, ``library_hero`` 1920x620), or ""."""
    assets = (item or {}).get("assets") if isinstance((item or {}).get("assets"), dict) else {}
    layout, name = str(assets.get("asset_url_format") or ""), str(assets.get(kind) or "")
    return ASSET_URL + layout.replace("${FILENAME}", name) if name and layout.startswith("steam/apps/") else ""


def item_facts(item):
    """What a row prints of a store item: how many percent of its reviews are positive with Steam's
    word for it, and its studio (the first developer, else the first publisher)."""
    item = item if isinstance(item, dict) else {}
    reviews = item.get("reviews") if isinstance(item.get("reviews"), dict) else {}
    summary = reviews.get("summary_filtered") if isinstance(reviews.get("summary_filtered"), dict) else {}
    basic = item.get("basic_info") if isinstance(item.get("basic_info"), dict) else {}
    studio = next((str(entry["name"]) for role in ("developers", "publishers") for entry in basic.get(role) or []
                   if isinstance(entry, dict) and entry.get("name")), "")
    counted = _whole(summary.get("review_count"))
    return {"studio": studio, "review_percent": int(summary.get("percent_positive") or 0) if counted else None,
            "review_label": str(summary.get("review_score_label") or "") if counted else "", "review_count": counted}


def official_logo(client, name):
    """A studio's official logo by its Steam name (RGBA, at most WORDMARK_HEIGHT tall), or None when
    Wikidata knows no such game studio or no logo of it."""
    def wiki(params):
        return client.request_json("GET", steam_studios.WIKIDATA_API, params=params, timeout=TIMEOUT,
                                   max_bytes=WIKI_BYTES, headers={"User-Agent": steam_studios.WIKIMEDIA_AGENT}).data

    entity = steam_studios.studio_entity(wiki(steam_studios.studio_search(name)), name)
    file_name = ""
    for claim in WORDMARK_CLAIMS if entity else ():
        file_name = steam_studios.logo_file(wiki(steam_studios.claims_query(entity, claim)))
        if file_name:
            break
    if not file_name:
        return None
    refused = None
    for url in steam_studios.commons_urls(file_name):
        try:
            payload = client.request_bytes("GET", url, timeout=TIMEOUT, max_bytes=LOGO_LIMITS.max_bytes,
                                           headers={"User-Agent": steam_studios.WIKIMEDIA_AGENT}).data
        except HttpStatusError as error:
            refused = error  # a picture narrower than the thumbnail is read whole next
            continue
        return steam_studios.official_mark(safe_open_image(BytesIO(payload), limits=LOGO_LIMITS), height=WORDMARK_HEIGHT)
    raise refused or ValueError("no address for the logo")
