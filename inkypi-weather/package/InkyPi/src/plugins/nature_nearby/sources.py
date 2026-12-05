"""Bounded feeds for the Nature Nearby page: iNaturalist's newest finds, this week's species,
life-group counts, threatened species and observer totals around home (keyless), the featured
species' Chinese Wikipedia lead and its months around home, and, with an eBird key, the notable
birds reported nearby this week."""

from __future__ import annotations

import html
import json
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo

from runtime.refresh_contracts import TaskCancelled
from utils.atomic_file import atomic_write_json
from utils.cache_manager import touch_in_use
from utils.http_client import get_http_client


logger = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")
USER_AGENT = "InkyPi NatureNearby/1.0 (personal e-paper display)"
REQUEST_TIMEOUT = (3, 9)
V2_OBSERVATIONS_URL = "https://api.inaturalist.org/v2/observations"
V1_URL = "https://api.inaturalist.org/v1"
PHOTO_HOSTS = ("inaturalist-open-data.s3.amazonaws.com", "static.inaturalist.org")
OBSERVATION_FIELDS = ("id,observed_on,time_observed_at,place_guess,location,user.login,photos.url,"
                      "photos.attribution,taxon.id,taxon.name,taxon.preferred_common_name,taxon.iconic_taxon_name")
# The newest find's species: its global IUCN Red List category (with the Red List's own
# colours) and whether it is native to California.
IUCN_CATEGORIES = {
    "LC": ("无危", "#60C659"), "NT": ("近危", "#CCE226"), "VU": ("易危", "#F9E814"), "EN": ("濒危", "#FC7F3F"),
    "CR": ("极危", "#D81E05"), "EW": ("野外灭绝", "#542344"), "EX": ("灭绝", "#000000"), "DD": ("数据缺乏", "#D1D1C6"),
}
ESTABLISHMENT = {"native": "加州本土", "endemic": "加州特有", "introduced": "外来物种"}
DEFAULT_HOME = (37.5485, -121.9886)  # Fremont
PREFERRED_PLACE = 14  # California, for regional common names
MAX_RECENT = 12
# How many of them the page shows as picture tiles: the week's species, and the newest
# observations after the first (the newest find has its own card).
SPECIES_TILES, RECENT_TILES = 4, 4
MAX_SPECIES = 12
# Life groups: Chinese label, icon, colour role (four native panel inks, then ink).
GROUPS = {
    "Plantae": ("植物", "leaf", "green"), "Insecta": ("昆虫", "bug", "yellow"), "Aves": ("鸟类", "bird", "blue"),
    "Fungi": ("真菌", "mushroom", "red"), "Arachnida": ("蛛形", "spider", "ink"), "Mammalia": ("哺乳", "paw", "ink"),
    "Reptilia": ("爬行", "lizard", "ink"), "Amphibia": ("两栖", "frog", "ink"),
    "Actinopterygii": ("鱼类", "fish", "ink"), "Mollusca": ("软体", "snail", "ink"),
}
OTHER_GROUP = ("其他", "info", "ink")
# The featured species' Chinese Wikipedia lead, in Simplified Chinese by Wikipedia's own converter
# (about 3 KB), kept with the species.
WIKI_HOSTS = ("zh.wikipedia.org", "zh.m.wikipedia.org")
WIKI_SUMMARY_URL = "https://zh.wikipedia.org/api/rest_v1/page/summary/{title}"
MAX_BLURB = 240
# Traditional-only characters common in species descriptions; one of them marks a text as Traditional.
TRADITIONAL_MARKERS = frozenset("們這個為於與種屬華國區長東學說時會來對實體發現開關樣經過還點機動產類鳥蟲魚龜馬牠廣歐"
                                "亞灣島陸葉樹後鳴飛雲紀蘭並臺裡邊間無數條雜帶從當兩態環護瀕級記錄獵")
# iNaturalist's IUCN-equivalent codes for a conservation status.
IUCN_LEVELS = {5: "DD", 10: "LC", 20: "NT", 30: "VU", 40: "EN", 50: "CR", 60: "EW", 70: "EX"}
# The threatened species card counts and lists only vulnerable or worse (VU, EN, CR, EW, EX).
VULNERABLE = 30
MAX_THREATENED = 3
THREATENED_PAGE = 200
V2_SPECIES_COUNTS_URL = "https://api.inaturalist.org/v2/observations/species_counts"
THREATENED_FIELDS = ("count,taxon.name,taxon.preferred_common_name,taxon.iconic_taxon_name,"
                     "taxon.conservation_status.iucn,taxon.conservation_status.authority")
EBIRD_NOTABLE_URL = "https://api.ebird.org/v2/data/obs/geo/recent/notable"
EBIRD_DAYS = 7
EBIRD_MAX_KM = 50  # eBird's largest search radius
MAX_BIRDS = 6
# A bird's Chinese name on iNaturalist (or its lack of one) is kept this long, for this many species.
BIRD_NAME_DAYS = 30
BIRD_NAMES_KEPT = 200
BIRD_NAMES_MAX_BYTES = 64 * 1024
# California's water: the six large reservoirs' storage against capacity and the date's historical
# average (CDEC's daily conditions, 3.5 KB), north to south with their Chinese names; and the
# Sierra's snow at three SNOTEL stations (Palisades Tahoe, Echo Peak, the Central Sierra Snow Lab)
# against the median for the date (NRCS's AWDB, 2.7 KB).
CDEC_URL = "https://cdec.water.ca.gov/resapp/service/res/conditions"
RESERVOIRS = {"SHA": "沙斯塔", "ORO": "奥罗维尔", "NML": "新梅洛", "DNP": "唐佩德罗", "HTH": "赫奇赫奇",
              "SNL": "圣路易斯"}
SNOTEL_URL = "https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1/data"
SNOTEL_STATIONS = ("784:CA:SNTL", "463:CA:SNTL", "428:CA:SNTL")
# Under this much median snow water (inches, the stations' mean) a percentage of it means nothing.
SNOW_MEDIAN_MIN = 0.2
WATER_BYTES = 64 * 1024


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=PACIFIC)


def local_now(now=None):
    value = now or datetime.now(PACIFIC)
    return value.replace(tzinfo=PACIFIC) if value.tzinfo is None else value.astimezone(PACIFIC)


def group_info(name):
    return GROUPS.get(str(name or ""), OTHER_GROUP)


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def home_setting(latitude=None, longitude=None):
    if latitude in (None, "") and longitude in (None, ""):
        return DEFAULT_HOME
    lat, lon = _finite(latitude), _finite(longitude)
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("请填写有效的纬度和经度")
    return (round(lat, 4), round(lon, 4))


def distance_km(lat1, lon1, lat2, lon2):
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlmb = phi2 - phi1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))


def safe_photo_url(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.hostname in PHOTO_HOSTS else None


def photo_url(url, size="medium"):
    """iNaturalist photo URLs differ only by the size segment (square/small/medium/large)."""
    url = safe_photo_url(url)
    return re.sub(r"/(square|small|thumb|medium|large|original)\.", f"/{size}.", url) if url else None


def short_place(place):
    """'Grand Blvd, San Jose, CA, US' -> 'San Jose'."""
    parts = [part.strip() for part in str(place or "").split(",") if part.strip()]
    # Drop country names and state/ZIP fragments such as "CA", "95035" or "CA 95035".
    parts = [part for part in parts if part not in {"USA", "California", "United States"}
             and not re.fullmatch(r"(?:[A-Z]{2})?\s*(?:\d{5}(?:-\d{4})?)?", part)]
    return parts[-1][:28] if parts else ""


def _common(params, home, radius):
    return {**params, "lat": home[0], "lng": home[1], "radius": radius, "locale": "zh-CN",
            "preferred_place_id": PREFERRED_PLACE}


def _get_json(url, params, context, max_bytes=512 * 1024, headers=None):
    context.raise_if_cancelled()
    response = get_http_client().request_json("GET", url, context=context, timeout=REQUEST_TIMEOUT,
                                              max_bytes=max_bytes, params=params,
                                              headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                                       **(headers or {})})
    context.raise_if_cancelled()
    return response.data


def week_start(now):
    return (now - timedelta(days=7)).date().isoformat()


def normalize_recent(payload, home):
    results = (payload or {}).get("results")
    if not isinstance(results, list):
        raise ValueError("iNaturalist returned no observations")
    items = []
    for row in results:
        taxon = (row or {}).get("taxon") or {}
        photos = row.get("photos") or []
        photo = photo_url((photos[0] or {}).get("url")) if photos else None
        stamp = parse_time(row.get("time_observed_at")) or parse_time(row.get("observed_on"))
        if not taxon.get("name") or not photo or stamp is None:
            continue
        lat = lon = None
        match = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*", str(row.get("location") or ""))
        if match:
            lat, lon = float(match.group(1)), float(match.group(2))
        taxon_id = taxon.get("id")
        items.append({
            "id": row.get("id"), "taxon_id": taxon_id if isinstance(taxon_id, int) and taxon_id > 0 else None,
            "name": str(taxon.get("preferred_common_name") or "")[:24],
            "scientific": str(taxon["name"])[:48], "group": str(taxon.get("iconic_taxon_name") or ""),
            "time": stamp.isoformat(), "place": short_place(row.get("place_guess")),
            "distance_km": round(distance_km(home[0], home[1], lat, lon), 1) if lat is not None else None,
            "observer": str(((row.get("user") or {}).get("login")) or "")[:30], "photo": photo,
            "attribution": str((photos[0] or {}).get("attribution") or "")[:80],
        })
    items.sort(key=lambda item: item["time"], reverse=True)
    if not items:
        raise ValueError("iNaturalist returned no usable observations")
    return {"items": items[:MAX_RECENT]}


def fetch_recent(home, radius, context):
    params = _common({"quality_grade": "research", "photos": "true", "order_by": "observed_on", "order": "desc",
                      "per_page": MAX_RECENT, "fields": OBSERVATION_FIELDS}, home, radius)
    return normalize_recent(_get_json(V2_OBSERVATIONS_URL, params, context), home)


def normalize_species(payload):
    results = (payload or {}).get("results")
    if not isinstance(results, list):
        raise ValueError("iNaturalist returned no species counts")
    items = []
    for row in results:
        taxon = (row or {}).get("taxon") or {}
        count = row.get("count")
        if not taxon.get("name") or not isinstance(count, int):
            continue
        default_photo = taxon.get("default_photo") or {}
        items.append({"count": count, "name": str(taxon.get("preferred_common_name") or "")[:24],
                      "scientific": str(taxon["name"])[:48], "group": str(taxon.get("iconic_taxon_name") or ""),
                      "photo": photo_url(default_photo.get("medium_url") or default_photo.get("square_url"))})
    return {"items": items[:MAX_SPECIES], "total": int((payload or {}).get("total_results") or len(items))}


def fetch_species(home, radius, now, context):
    params = _common({"d1": week_start(now), "quality_grade": "research", "per_page": MAX_SPECIES}, home, radius)
    return normalize_species(_get_json(f"{V1_URL}/observations/species_counts", params, context))


def normalize_groups(payload):
    results = (payload or {}).get("results")
    if not isinstance(results, list):
        raise ValueError("iNaturalist returned no group counts")
    groups = [{"group": str(((row or {}).get("taxon") or {}).get("name") or ""), "count": int(row.get("count") or 0)}
              for row in results if isinstance(row, dict)]
    groups = [group for group in groups if group["group"] and group["count"] > 0]
    groups.sort(key=lambda group: -group["count"])
    return {"groups": groups}


def fetch_groups(home, radius, now, context):
    params = _common({"d1": week_start(now)}, home, radius)
    return normalize_groups(_get_json(f"{V1_URL}/observations/iconic_taxa_species_counts", params, context))


def fetch_stats(home, radius, now, context):
    params = _common({"d1": week_start(now)}, home, radius)
    total = _get_json(f"{V1_URL}/observations", {**params, "per_page": 0}, context, max_bytes=64 * 1024)
    observers = _get_json(f"{V1_URL}/observations/observers", {**params, "per_page": 1}, context)
    top = ((observers or {}).get("results") or [{}])[0] or {}
    user = top.get("user") if isinstance(top.get("user"), dict) else {}
    return {
        # Their avatar, when it is on iNaturalist's own image hosts.
        "top_icon": safe_photo_url(user.get("icon_url")) or safe_photo_url(user.get("icon")) or "",
        "observations": int((total or {}).get("total_results") or 0),
        "observers": int((observers or {}).get("total_results") or 0),
        "top_observer": str(((top.get("user") or {}).get("login")) or "")[:30],
        "top_observations": int(top.get("observation_count") or 0),
        "top_species": int(top.get("species_count") or 0),
    }


def ebird_place(name):
    """'Coyote Hills RP--Main Marsh' -> 'Coyote Hills RP'; a private spot's coordinates are dropped."""
    place = str(name or "").split("--")[0].split("(")[0].strip()
    return "" if re.fullmatch(r"[-\d.,\s]+", place) else place[:28]


def normalize_notable(rows, home):
    """eBird's notable sightings, one per species (its latest report), newest first:
    {species, items: [{name, scientific, place, time, count, distance_km, confirmed}]}."""
    if not isinstance(rows, list):
        raise ValueError("eBird returned no sightings")
    latest = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("speciesCode") or not row.get("comName"):
            continue
        stamp = parse_time(str(row.get("obsDt") or "").replace(" ", "T"))
        if stamp is None:
            continue
        lat, lon = _finite(row.get("lat")), _finite(row.get("lng"))
        item = {"name": str(row["comName"])[:24], "scientific": str(row.get("sciName") or "")[:48],
                "place": ebird_place(row.get("locName")), "time": stamp.isoformat(),
                "count": int(row.get("howMany") or 0) if str(row.get("howMany") or "").isdigit() else 0,
                "distance_km": (round(distance_km(home[0], home[1], lat, lon), 1)
                                if lat is not None and lon is not None else None),
                "confirmed": bool(row.get("obsValid"))}
        current = latest.get(row["speciesCode"])
        if current is None or item["time"] > current["time"]:
            latest[row["speciesCode"]] = item
    items = sorted(latest.values(), key=lambda item: item["time"], reverse=True)
    return {"species": len(latest), "items": items[:MAX_BIRDS]}


class BirdNames:
    """iNaturalist's answers kept in ``path``: each scientific name with its Chinese common name
    ("" when iNaturalist has none) and when it was asked, for BIRD_NAME_DAYS. A lookup that
    failed is not kept, so the next refresh asks again."""

    def __init__(self, path, now):
        self.path = Path(path)
        self.now = now.astimezone(timezone.utc)
        self.answers, self.changed = {}, False
        try:
            if self.path.is_symlink() or self.path.stat().st_size > BIRD_NAMES_MAX_BYTES:
                return
            # The download cache drops its least recently used files by file time: a read counts as a use.
            touch_in_use(self.path)
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for scientific, answer in (data.items() if isinstance(data, dict) else ()):
            asked = parse_time(answer.get("at")) if isinstance(answer, dict) else None
            if (asked is not None and timedelta(0) <= self.now - asked < timedelta(days=BIRD_NAME_DAYS)
                    and isinstance(answer.get("name"), str)):
                self.answers[str(scientific)] = {"name": answer["name"][:24], "at": asked.isoformat()}

    def get(self, scientific):
        """The kept Chinese name, "" for a species known to have none, None when not asked yet."""
        answer = self.answers.get(scientific)
        return None if answer is None else answer["name"]

    def put(self, scientific, name):
        self.answers[scientific] = {"name": name, "at": self.now.isoformat()}
        while len(self.answers) > BIRD_NAMES_KEPT:
            self.answers.pop(min(self.answers, key=lambda key: self.answers[key]["at"]))
        self.changed = True

    def save(self):
        if not self.changed:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(self.path, self.answers)
            self.changed = False
        except (OSError, ValueError) as exc:
            logger.warning("Nature Nearby could not keep the birds' Chinese names (%s)", type(exc).__name__)


def chinese_bird_names(items, context, kept=None):
    """Give each bird its Chinese common name from iNaturalist (by scientific name), since eBird's
    notable feed answers in English; a name not found stays as it is. With ``kept`` (a BirdNames)
    a species is asked about once and its answer, a name or none, read from there afterwards."""
    try:
        for item in items:
            scientific = item.get("scientific")
            if not scientific or re.search(r"[一-鿿]", item.get("name") or ""):
                continue
            name = kept.get(scientific) if kept is not None else None
            if name is None:
                try:
                    data = _get_json(f"{V1_URL}/taxa", {"q": scientific, "rank": "species", "per_page": 1,
                                                        "locale": "zh-CN"}, context, max_bytes=128 * 1024)
                except TaskCancelled:
                    raise
                except Exception:
                    continue
                taxon = ((data or {}).get("results") or [{}])[0]
                name = str(taxon.get("preferred_common_name") or "")
                name = name[:24] if taxon.get("name") == scientific and re.search(r"[一-鿿]", name) else ""
                if kept is not None:
                    kept.put(scientific, name)
            if name:
                item["name_en"], item["name"] = item["name"], name
    finally:
        if kept is not None:
            kept.save()
    return items


def fetch_notable(home, radius, key, context, bird_names=None):
    """eBird's notable birds around home; ``bird_names`` (a BirdNames) keeps their Chinese names."""
    params = {"lat": home[0], "lng": home[1], "dist": min(radius, EBIRD_MAX_KM), "back": EBIRD_DAYS,
              "detail": "simple", "sppLocale": "zh_SIM", "maxResults": 200}
    data = normalize_notable(_get_json(EBIRD_NOTABLE_URL, params, context, headers={"X-eBirdApiToken": key}), home)
    chinese_bird_names(data["items"], context, bird_names)
    return data


def normalize_taxon(payload):
    """A species' order and family (Chinese names where iNaturalist has them), its global IUCN
    category, how it stands in California and how often it has been observed worldwide."""
    results = (payload or {}).get("results")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise ValueError("iNaturalist returned no taxon")
    taxon = results[0]
    ranks = {ancestor.get("rank"): ancestor for ancestor in taxon.get("ancestors") or [] if isinstance(ancestor, dict)}

    def named(rank):
        ancestor = ranks.get(rank) or {}
        return str(ancestor.get("preferred_common_name") or ancestor.get("name") or "")[:16]

    iucn = next((str(status.get("status") or "").upper() for status in taxon.get("conservation_statuses") or []
                 if isinstance(status, dict) and "IUCN" in str(status.get("authority") or "") and not status.get("place")),
                "")
    means = str(taxon.get("preferred_establishment_means") or "")
    count = taxon.get("observations_count")
    name = str(taxon.get("preferred_common_name") or "")[:24]
    return {"id": taxon.get("id"), "order": named("order"), "family": named("family"),
            "iucn": iucn if iucn in IUCN_CATEGORIES else "", "establishment": means if means in ESTABLISHMENT else "",
            "observations": count if isinstance(count, int) and count >= 0 else 0, "name": name,
            # Its Chinese Wikipedia article: the title (for the article's Simplified text) and the
            # summary iNaturalist gives, as Wikipedia's editors wrote it (often Traditional).
            "wiki_title": wiki_title(taxon.get("wikipedia_url")) or "",
            "wiki_summary": clean_blurb(taxon.get("wikipedia_summary"), name)}


def fetch_taxon(taxon_id, context):
    params = {"locale": "zh-CN", "preferred_place_id": PREFERRED_PLACE}
    return normalize_taxon(_get_json(f"{V1_URL}/taxa/{int(taxon_id)}", params, context, max_bytes=1024 * 1024))


def valid_taxon(data):
    # A reading from before the Wikipedia fields counts as stale, so the blurb's title is fetched.
    return isinstance(data, dict) and isinstance(data.get("observations"), int) and "wiki_title" in data


def valid_notable(data):
    items = (data or {}).get("items")
    return isinstance(items, list) and all(isinstance(item, dict) and item.get("name") for item in items)


def valid_recent(data):
    items = (data or {}).get("items")
    return isinstance(items, list) and all(isinstance(item, dict) and item.get("scientific") and item.get("photo")
                                           for item in items)


def valid_species(data):
    items = (data or {}).get("items")
    return isinstance(items, list) and all(isinstance(item, dict) and isinstance(item.get("count"), int)
                                           for item in items)


def valid_groups(data):
    groups = (data or {}).get("groups")
    return isinstance(groups, list) and all(isinstance(group, dict) and group.get("group") for group in groups)


def valid_stats(data):
    return isinstance(data, dict) and isinstance(data.get("observations"), int)


def wiki_title(url):
    """The article title of a Chinese Wikipedia link ("http://zh.wikipedia.org/wiki/君主斑蝶"); None
    for any other link."""
    parts = urlsplit(str(url or "").strip())
    if parts.scheme not in ("http", "https") or parts.hostname not in WIKI_HOSTS or not parts.path.startswith("/wiki/"):
        return None
    title = unquote(parts.path[len("/wiki/"):]).strip()
    return title[:120] if title and "/" not in title and ":" not in title else None


def clean_blurb(text, name=""):
    """A Wikipedia summary as a short blurb: markup and parentheticals (the scientific name, other
    languages) dropped and, after the species' own name, its aliases ("又名……，") too, so the
    first lines say what it is."""
    text = html.unescape(re.sub(r"<[^>]+>", "", str(text or "")))
    text = re.sub(r"[（(][^（）()]*[）)]", "", text)
    text = " ".join(text.split())
    # A newly standardised character outside the fonts' reach (Wikipedia's 𫛭 for 鵟) takes the
    # form the species' own name uses when the text opens with that name.
    if name and len(text) >= len(name) and text[:len(name)] != name and all(
            ours == theirs or ord(theirs) > 0xFFFF for ours, theirs in zip(name, text)):
        for ours, theirs in zip(name, text):
            if ours != theirs:
                text = text.replace(theirs, ours)
    if any(ord(char) > 0xFFFF for char in text):
        return ""
    if name and text.startswith(name):
        rest = text[len(name):].lstrip(" ，,、")
        rest = re.sub(r"^(?:又[名称]|别[名称]|俗[名称]|亦[称作名]|简称)[^，。；]*[，；]\s*", "", rest)
        text = name + rest
    return text[:MAX_BLURB]


def is_simplified(text):
    """Whether ``text`` reads as Simplified Chinese: Chinese characters in it and none of the
    common Traditional-only forms (們, 為, 種, 屬, 牠…). Rare characters (birds' 鹀, 鸻) are not
    held against it, as a GB 2312 test would."""
    value = str(text or "")
    return (any("一" <= char <= "鿿" for char in value)
            and not any(char in TRADITIONAL_MARKERS for char in value))


def fetch_blurb(title, name, context):
    """The article's lead in Simplified Chinese, as Chinese Wikipedia's own converter gives it for
    zh-cn readers (iNaturalist's copy keeps the article's mixed Traditional text)."""
    data = _get_json(WIKI_SUMMARY_URL.format(title=quote(title, safe="")), None, context, max_bytes=128 * 1024,
                     headers={"Accept-Language": "zh-cn"})
    blurb = clean_blurb((data or {}).get("extract"), name)
    if not is_simplified(blurb):
        raise ValueError("Wikipedia returned no Simplified Chinese summary")
    return {"text": blurb, "title": str((data or {}).get("title") or title)[:120]}


def valid_blurb(data):
    return isinstance(data, dict) and isinstance(data.get("text"), str) and bool(data["text"])


def normalize_season(payload):
    """iNaturalist's month-of-year histogram as twelve counts, January first."""
    months = (((payload or {}).get("results") or {}).get("month_of_year")) if isinstance(payload, dict) else None
    if not isinstance(months, dict):
        raise ValueError("iNaturalist returned no histogram")
    counts = []
    for month in range(1, 13):
        value = months.get(str(month), months.get(month, 0))
        counts.append(int(value) if isinstance(value, int) and value >= 0 else 0)
    return {"months": counts}


def fetch_season(taxon_id, home, radius, context):
    """How the featured species' research-grade sightings around home fall through the year."""
    params = {"taxon_id": int(taxon_id), "lat": home[0], "lng": home[1], "radius": radius,
              "interval": "month_of_year", "date_field": "observed", "quality_grade": "research"}
    return normalize_season(_get_json(f"{V1_URL}/observations/histogram", params, context, max_bytes=64 * 1024))


def valid_season(data):
    months = data.get("months") if isinstance(data, dict) else None
    return isinstance(months, list) and len(months) == 12 and all(isinstance(value, int) for value in months)


def normalize_threatened(payload):
    """This week's threatened species around home at vulnerable or worse: how many, and the most
    observed with the IUCN category their status stands for. iNaturalist's own test (any status
    worse than least concern where it was seen) also counts near-threatened ones; they are left
    out, locally rated ones included."""
    results = (payload or {}).get("results")
    if not isinstance(results, list):
        raise ValueError("iNaturalist returned no threatened species")
    items = []
    for row in results:
        taxon = (row or {}).get("taxon") or {}
        count = row.get("count")
        status = taxon.get("conservation_status") or {}
        level = status.get("iucn")
        if not taxon.get("name") or not isinstance(count, int) or not isinstance(level, int) or level < VULNERABLE:
            continue
        items.append({"count": count, "name": str(taxon.get("preferred_common_name") or "")[:24],
                      "scientific": str(taxon["name"])[:48], "group": str(taxon.get("iconic_taxon_name") or ""),
                      "iucn": IUCN_LEVELS.get(level, ""), "authority": str(status.get("authority") or "")[:30]})
    items.sort(key=lambda item: -item["count"])
    reported = int((payload or {}).get("total_results") or 0)
    # More species than one page holds: the count is at least this many.
    return {"level": "VU", "total": len(items), "partial": reported > len(results), "items": items[:MAX_THREATENED]}


def fetch_threatened(home, radius, now, context):
    """Every threatened species seen around home this week, only the fields the card reads (about
    12 KB for 60 species), to count those at vulnerable or worse."""
    params = _common({"d1": week_start(now), "quality_grade": "research", "threatened": "true",
                      "per_page": THREATENED_PAGE, "fields": THREATENED_FIELDS}, home, radius)
    return normalize_threatened(_get_json(V2_SPECIES_COUNTS_URL, params, context))


def valid_threatened(data):
    # A reading from before the vulnerable-or-worse filter counts as stale.
    items = (data or {}).get("items")
    return (isinstance(data, dict) and data.get("level") == "VU" and isinstance(data.get("total"), int)
            and isinstance(items, list)
            and all(isinstance(item, dict) and isinstance(item.get("count"), int) for item in items))


def _share(value):
    number = _finite(value)
    return int(round(number)) if number is not None and 0 <= number <= 400 else None


def normalize_reservoirs(payload):
    """CDEC's conditions as {date, items: [{id, name, pct_avg, pct_cap, storage_af}]}: the page's
    reservoirs north to south, each with its storage as a share of the historical average for the
    date and of its capacity; ``date`` the newest reading's."""
    rows = {str(row.get("stationId")): row for row in payload if isinstance(row, dict)} if isinstance(payload, list) else {}
    items = []
    for station, name in RESERVOIRS.items():
        row = rows.get(station) or {}
        average, capacity = _share(row.get("pctAvg")), _share(row.get("pctCap"))
        if average is None or capacity is None:
            continue
        storage = _finite(row.get("storage"))
        items.append({"id": station, "name": name, "pct_avg": average, "pct_cap": capacity,
                      "storage_af": int(storage) if storage is not None and storage >= 0 else None,
                      "date": str(row.get("actDate") or "")[:10]})
    if not items:
        raise ValueError("CDEC returned no reservoir conditions")
    return {"date": max(item.pop("date") for item in items), "items": items}


def fetch_reservoirs(now, context):
    """Yesterday's conditions (today's are not posted until the day is out)."""
    params = {"date": (local_now(now) - timedelta(days=1)).date().isoformat(), "stationIds": ",".join(RESERVOIRS)}
    return normalize_reservoirs(_get_json(CDEC_URL, params, context, max_bytes=WATER_BYTES))


def valid_reservoirs(data):
    items = (data or {}).get("items") if isinstance(data, dict) else None
    return (isinstance(items, list) and 0 < len(items) <= len(RESERVOIRS) and isinstance(data.get("date"), str)
            and all(isinstance(item, dict) and item.get("id") in RESERVOIRS and item.get("name")
                    and type(item.get("pct_avg")) is int and type(item.get("pct_cap")) is int for item in items))


def _daily_values(element, key="value"):
    """A SNOTEL element's valid daily readings, indexed by their observation date."""
    readings = {}
    for row in element.get("values") or []:
        number = _finite(row.get(key)) if isinstance(row, dict) else None
        if number is not None and number >= 0:
            day = str(row.get("date") or "")[:10]
            try:
                datetime.strptime(day, "%Y-%m-%d")
            except ValueError:
                continue
            readings[day] = number
    return readings


def normalize_snow(payload):
    """The stations' newest day together as {date, stations, swe_in, median_in, pct_median,
    depth_in}: their mean snow water equivalent, the mean median for the date and the one as a
    percentage of the other (None while the median is next to nothing), and their mean depth."""
    stations = []
    for station in payload if isinstance(payload, list) else []:
        entries = station.get("data") if isinstance(station, dict) else None
        elements = {((entry.get("stationElement") or {}).get("elementCode")): entry
                    for entry in entries or [] if isinstance(entry, dict)}
        swe = _daily_values(elements.get("WTEQ") or {})
        median = _daily_values(elements.get("WTEQ") or {}, "median")
        paired_days = swe.keys() & median.keys()
        if paired_days:
            stations.append((swe, median, _daily_values(elements.get("SNWD") or {}), paired_days))
    if not stations:
        raise ValueError("SNOTEL returned no snow water")
    common_days = set.intersection(*(station[3] for station in stations))
    if not common_days:
        raise ValueError("SNOTEL returned no common day of snow water")
    day = max(common_days)
    water = [station[0][day] for station in stations]
    medians = [station[1][day] for station in stations]
    depths = [station[2][day] for station in stations if day in station[2]]
    mean_median = sum(medians) / len(medians)
    return {"date": day, "stations": len(water), "swe_in": round(sum(water) / len(water), 2),
            "median_in": round(mean_median, 2),
            "pct_median": int(round(sum(water) / sum(medians) * 100)) if mean_median >= SNOW_MEDIAN_MIN else None,
            "depth_in": round(sum(depths) / len(depths), 1) if depths else None}


def fetch_snow(now, context):
    today = local_now(now).date()
    params = {"stationTriplets": ",".join(SNOTEL_STATIONS), "elements": "SNWD,WTEQ", "duration": "DAILY",
              "beginDate": (today - timedelta(days=3)).isoformat(), "endDate": today.isoformat(),
              "periodRef": "END", "centralTendencyType": "MEDIAN", "returnFlags": "false"}
    return normalize_snow(_get_json(SNOTEL_URL, params, context, max_bytes=WATER_BYTES))


def valid_snow(data):
    return (isinstance(data, dict) and _finite(data.get("swe_in")) is not None and isinstance(data.get("date"), str)
            and (data.get("pct_median") is None or type(data["pct_median"]) is int)
            and (data.get("depth_in") is None or _finite(data["depth_in"]) is not None))
