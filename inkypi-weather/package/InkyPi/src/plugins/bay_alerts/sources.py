"""Bounded public feeds for the Bay Alerts page: USGS quakes (with how they were felt), NWS alerts
and the forecasters' key messages, NASA EONET events, CAL FIRE's active incidents, the Air
District's Spare the Air status and, with a FIRMS map key, NASA's satellite fire hotspots; power
outages (Cal OES, PG&E) and the sea (NWS's surf zone and Bay coastal waters forecasts)."""

from __future__ import annotations

import csv
import io
import math
import re
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from runtime.refresh_contracts import TaskCancelled
from utils.http_client import get_http_client


PACIFIC = ZoneInfo("America/Los_Angeles")
USER_AGENT = "InkyPi BayAlerts/1.0 (personal e-paper display)"
USGS_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query"
NWS_URL = "https://api.weather.gov/alerts/active"
EONET_URL = "https://eonet.gsfc.nasa.gov/api/v3/events"
CALFIRE_URL = "https://incidents.fire.ca.gov/umbraco/api/IncidentApi/List"
FIRMS_URL = "https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{sensor}/{bbox}/{days}"
FIRMS_SENSORS = ("VIIRS_NOAA20_NRT", "VIIRS_SNPP_NRT")
FIRMS_BBOX = "-122.8,37.2,-121.5,38.2"  # the Bay map's extent, west,south,east,north
MAX_FIRES = 20
MAX_HOTSPOTS = 200
REQUEST_TIMEOUT = (3, 9)
DEFAULT_HOME = (37.5485, -121.9886)  # Fremont, the middle of the Bay
QUAKE_WINDOW_DAYS = 7
MAX_QUAKES = 300
MAX_ALERTS = 30
MAX_EVENTS = 40
MAX_POLYGON_POINTS = 240
MAX_ALERT_ZONES = 30
ZONE_CODE = re.compile(r"[A-Z]{2}[CZ]\d{3}")  # NWS UGC: CAZ508 (forecast zone), CAC001 (county)
# NWS geocode SAME values for the Bay Area counties (state 06 + county FIPS).
BAY_COUNTIES = {
    "006001": "Alameda", "006013": "Contra Costa", "006041": "Marin", "006055": "Napa",
    "006075": "San Francisco", "006081": "San Mateo", "006085": "Santa Clara",
    "006087": "Santa Cruz", "006095": "Solano", "006097": "Sonoma",
}
CALIFORNIA_BBOX = "-124.6,42.1,-114.0,32.4"  # EONET order: west,north,east,south
SEVERITY_RANK = {"Extreme": 4, "Severe": 3, "Moderate": 2, "Minor": 1}
EVENT_NAMES = {
    "Red Flag Warning": "红旗火险警告", "Fire Weather Watch": "火险天气监视",
    "Wind Advisory": "大风提示", "High Wind Warning": "强风警告", "High Wind Watch": "强风监视",
    "Heat Advisory": "高温提示", "Excessive Heat Warning": "酷热警告", "Excessive Heat Watch": "酷热监视",
    "Extreme Heat Warning": "极端高温警告", "Extreme Heat Watch": "极端高温监视",
    "Flood Watch": "洪水监视", "Flood Warning": "洪水警告", "Flood Advisory": "洪水提示",
    "Flash Flood Warning": "山洪警告", "Flash Flood Watch": "山洪监视",
    "Coastal Flood Advisory": "沿海洪水提示", "Coastal Flood Warning": "沿海洪水警告",
    "Coastal Flood Watch": "沿海洪水监视",
    "Beach Hazards Statement": "海滩危险声明", "Rip Current Statement": "离岸流声明",
    "High Surf Advisory": "大浪提示", "High Surf Warning": "大浪警告", "High Surf Watch": "大浪监视",
    "Dense Fog Advisory": "浓雾提示", "Freezing Fog Advisory": "冻雾提示",
    "Dense Smoke Advisory": "浓烟提示", "Air Quality Alert": "空气质量警报",
    "Frost Advisory": "霜冻提示", "Freeze Warning": "冰冻警告", "Freeze Watch": "冰冻监视",
    "Cold Weather Advisory": "寒冷天气提示", "Extreme Cold Warning": "极端严寒警告", "Extreme Cold Watch": "极端严寒监视",
    "Blizzard Warning": "暴风雪警告", "Snow Squall Warning": "雪飑警告",
    "Winter Storm Warning": "冬季风暴警告", "Winter Storm Watch": "冬季风暴监视",
    "Winter Weather Advisory": "冬季天气提示", "Special Weather Statement": "特别天气声明",
    "Severe Thunderstorm Warning": "强雷暴警告", "Severe Thunderstorm Watch": "强雷暴监视",
    "Tornado Warning": "龙卷风警告", "Tsunami Warning": "海啸警告", "Tsunami Advisory": "海啸提示",
    "Tsunami Watch": "海啸监视", "Hazardous Weather Outlook": "危险天气展望",
}
COMPASS = {
    "N": "北", "NNE": "北偏东", "NE": "东北", "ENE": "东偏北", "E": "东", "ESE": "东偏南",
    "SE": "东南", "SSE": "南偏东", "S": "南", "SSW": "南偏西", "SW": "西南", "WSW": "西偏南",
    "W": "西", "WNW": "西偏北", "NW": "西北", "NNW": "北偏西",
}
EONET_KINDS = {
    "wildfires": "fire", "severeStorms": "storm", "volcanoes": "volcano", "floods": "flood",
    "earthquakes": "quake", "landslides": "landslide", "snow": "snow", "seaLakeIce": "snow",
    "dustHaze": "haze", "drought": "heat", "tempExtremes": "heat",
}
# USGS PAGER's alert levels, in Chinese, mildest first.
PAGER_LEVELS = {"green": "绿色", "yellow": "黄色", "orange": "橙色", "red": "红色"}
ROMAN = ("", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI", "XII")
# The San Francisco Bay Area forecast office's latest Area Forecast Discussion (about 7 KB), for
# the forecasters' key messages; it is issued a few times a day.
AFD_URL = "https://api.weather.gov/products/types/AFD/locations/MTR/latest"
MAX_KEY_MESSAGES = 5
# The Bay Area Air District's Spare the Air status (about 0.5 KB).
SPARE_THE_AIR_URL = "https://www.baaqmd.gov/Feeds/AlertRSS.aspx"
WEEKDAY_SHORT = {"Monday": "Mon", "Tuesday": "Tue", "Wednesday": "Wed", "Thursday": "Thu", "Friday": "Fri",
                 "Saturday": "Sat", "Sunday": "Sun"}


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def local_now(now=None):
    value = now or datetime.now(PACIFIC)
    return value.replace(tzinfo=PACIFIC) if value.tzinfo is None else value.astimezone(PACIFIC)


def _finite(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def valid_coordinates(lat, lon):
    lat, lon = _finite(lat), _finite(lon)
    return lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180


def home_setting(latitude=None, longitude=None):
    if latitude in (None, "") and longitude in (None, ""):
        return DEFAULT_HOME
    lat, lon = _finite(latitude), _finite(longitude)
    if lat is None or lon is None or not (35.0 <= lat <= 40.0 and -125.0 <= lon <= -119.0):
        raise ValueError("家的位置须在湾区附近（纬度 35–40，经度 -125 至 -119）")
    return (round(lat, 4), round(lon, 4))


def counties_setting(value=None):
    if value is None or (isinstance(value, str) and not value.strip()):
        return tuple(BAY_COUNTIES)
    parts = value if isinstance(value, (list, tuple)) else re.split(r"[,，;\s]+", str(value))
    chosen = [part.strip() for part in parts if str(part).strip() in BAY_COUNTIES]
    if not chosen:
        raise ValueError("请至少选择一个湾区县")
    return tuple(dict.fromkeys(chosen))


def distance_km(lat1, lon1, lat2, lon2):
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlmb = phi2 - phi1, math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlmb / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))


def chinese_place(place):
    """'5 km NW of San Ramon, CA' -> 'San Ramon 西北 5 公里'."""
    text = " ".join(str(place or "").split())
    text = re.sub(r",\s*(CA|California)$", "", text)
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*km\s+([NSEW]{1,3})\s+of\s+(.+)", text)
    if match and match.group(2) in COMPASS:
        return f"{match.group(3)} {COMPASS[match.group(2)]} {match.group(1)} 公里"
    return text[:60]


def event_name(event):
    return EVENT_NAMES.get(event, event)


def hazard_kind(event):
    text = str(event or "").lower()
    for kind, words in (
        ("fire", ("fire", "red flag")), ("heat", ("heat",)), ("wind", ("wind", "gale")),
        ("storm", ("thunder", "tornado")), ("snow", ("winter", "snow", "blizzard", "cold", "freeze", "frost", "ice")),
        ("flood", ("flood", "surf", "rip", "tsunami", "beach", "coastal")),
        ("haze", ("fog", "smoke", "air quality", "dust")),
    ):
        if any(word in text for word in words):
            return kind
    return "alert"


def _get_json(url, params, context, max_bytes):
    context.raise_if_cancelled()
    response = get_http_client().request_json(
        "GET", url, context=context, timeout=REQUEST_TIMEOUT, max_bytes=max_bytes,
        params=params, headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json, application/json"},
    )
    context.raise_if_cancelled()
    return response.data


def normalize_quakes(payload, home, now):
    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        raise ValueError("USGS returned no feature list")
    items = []
    for feature in features[: MAX_QUAKES * 2]:
        props = feature.get("properties") if isinstance(feature, dict) else None
        geometry = feature.get("geometry") if isinstance(feature, dict) else None
        coords = geometry.get("coordinates") if isinstance(geometry, dict) else None
        if not isinstance(props, dict) or not isinstance(coords, list) or len(coords) < 2:
            continue
        if str(props.get("type") or "earthquake") != "earthquake":
            continue  # quarry blasts and explosions are not earthquakes
        mag, lon, lat = _finite(props.get("mag")), _finite(coords[0]), _finite(coords[1])
        millis = _finite(props.get("time"))
        if mag is None or millis is None or not valid_coordinates(lat, lon):
            continue
        stamp = datetime.fromtimestamp(millis / 1000, timezone.utc)
        if stamp > now + timedelta(minutes=5):
            continue
        depth = _finite(coords[2]) if len(coords) > 2 else None
        felt = props.get("felt")
        # How it was felt: "Did You Feel It?" reports and their highest intensity, ShakeMap's
        # intensity, the PAGER alert level, the tsunami flag and USGS's significance.
        cdi, mmi, sig = _finite(props.get("cdi")), _finite(props.get("mmi")), _finite(props.get("sig"))
        alert = str(props.get("alert") or "").lower()
        items.append({
            "id": str(feature.get("id") or props.get("code") or "")[:40],
            "mag": round(mag, 1), "time": stamp.isoformat(),
            "lat": round(lat, 4), "lon": round(lon, 4),
            "depth_km": round(depth, 1) if depth is not None else None,
            "place": chinese_place(props.get("place")),
            "felt": int(felt) if isinstance(felt, int) and felt >= 0 else None,
            "cdi": round(cdi, 1) if cdi is not None and 0 < cdi <= 12 else None,
            "mmi": round(mmi, 1) if mmi is not None and 0 < mmi <= 12 else None,
            "alert": alert if alert in PAGER_LEVELS else None,
            "tsunami": props.get("tsunami") == 1,
            "sig": int(sig) if sig is not None and 0 <= sig <= 3000 else None,
            "distance_km": round(distance_km(home[0], home[1], lat, lon), 1),
        })
        if len(items) >= MAX_QUAKES:
            break
    items.sort(key=lambda item: item["time"], reverse=True)
    return {"items": items, "home": list(home), "window_days": QUAKE_WINDOW_DAYS}


def fetch_quakes(home, radius_km, min_magnitude, now, context):
    params = {
        "format": "geojson", "orderby": "time", "limit": MAX_QUAKES,
        "starttime": (now - timedelta(days=QUAKE_WINDOW_DAYS)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        "latitude": home[0], "longitude": home[1], "maxradiuskm": radius_km, "minmagnitude": min_magnitude,
    }
    data = normalize_quakes(_get_json(USGS_URL, params, context, 1024 * 1024), home, now)
    data["radius_km"] = radius_km
    return data


def _simplified_polygon(geometry):
    if not isinstance(geometry, dict) or geometry.get("type") != "Polygon":
        return None
    rings = geometry.get("coordinates")
    if not isinstance(rings, list) or not rings or not isinstance(rings[0], list):
        return None
    ring = [point for point in rings[0] if isinstance(point, list) and len(point) >= 2
            and valid_coordinates(point[1], point[0])]
    if len(ring) < 3:
        return None
    step = max(1, math.ceil(len(ring) / MAX_POLYGON_POINTS))
    return [[round(float(point[0]), 3), round(float(point[1]), 3)] for point in ring[::step]]


def alert_zones(props):
    """The NWS zones an alert covers (its UGC codes, else its affectedZones links), for the map."""
    codes = (props.get("geocode") or {}).get("UGC") or [
        str(link).rstrip("/").rsplit("/", 1)[-1] for link in props.get("affectedZones") or []]
    zones = [code for code in codes if isinstance(code, str) and ZONE_CODE.fullmatch(code)]
    return list(dict.fromkeys(zones))[:MAX_ALERT_ZONES]


def normalize_alerts(payload, counties, now):
    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        raise ValueError("NWS returned no feature list")
    wanted = set(counties)
    items, seen = [], set()
    for feature in features:
        props = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(props, dict) or props.get("status") != "Actual" or props.get("messageType") == "Cancel":
            continue
        same = (props.get("geocode") or {}).get("SAME") or []
        matched = [BAY_COUNTIES[code] for code in same if code in wanted]
        if not matched:
            continue
        ends = parse_time(props.get("ends") or props.get("expires"))
        if ends is not None and ends <= now:
            continue
        event = str(props.get("event") or "").strip()[:60]
        key = (event, tuple(sorted(matched)), props.get("onset"))
        if not event or key in seen:
            continue
        seen.add(key)
        onset = parse_time(props.get("onset") or props.get("effective"))
        items.append({
            "id": str(props.get("id") or "")[-60:], "event": event, "name": event_name(event),
            "kind": hazard_kind(event), "severity": str(props.get("severity") or "Unknown")[:12],
            "urgency": str(props.get("urgency") or "")[:12],
            "headline": " ".join(str(props.get("headline") or "").split())[:180],
            "onset": onset.isoformat() if onset else None, "ends": ends.isoformat() if ends else None,
            "counties": matched[:10], "zones": alert_zones(props),
            "polygon": _simplified_polygon(feature.get("geometry")),
        })
        if len(items) >= MAX_ALERTS:
            break
    items.sort(key=lambda item: (-SEVERITY_RANK.get(item["severity"], 0), item["onset"] or ""))
    return {"items": items, "counties": list(counties)}


def fetch_alerts(counties, now, context):
    return normalize_alerts(_get_json(NWS_URL, {"area": "CA"}, context, 2 * 1024 * 1024), counties, now)


def _event_point(geometries):
    for geometry in reversed(geometries):
        if not isinstance(geometry, dict):
            continue
        coords = geometry.get("coordinates")
        if geometry.get("type") == "Point" and isinstance(coords, list) and len(coords) >= 2:
            if valid_coordinates(coords[1], coords[0]):
                return geometry, float(coords[1]), float(coords[0])
        if geometry.get("type") == "Polygon" and isinstance(coords, list) and coords and isinstance(coords[0], list):
            ring = [point for point in coords[0] if isinstance(point, list) and len(point) >= 2]
            if ring:
                lat = sum(float(point[1]) for point in ring) / len(ring)
                lon = sum(float(point[0]) for point in ring) / len(ring)
                if valid_coordinates(lat, lon):
                    return geometry, lat, lon
    return None, None, None


def _event_title(title):
    text = " ".join(str(title or "").split())
    text = re.sub(r"^(Wildfires?|Fire)\b\s*[-–:]?\s*", "", text, flags=re.I)
    text = re.sub(r",?\s*(California|CA)(,?\s*United States)?$", "", text)
    return text[:70]


NEIGHBOUR_STATES = (", Arizona", ", Nevada", ", Oregon", ", Utah")


def normalize_events(payload, now):
    events = payload.get("events") if isinstance(payload, dict) else None
    if not isinstance(events, list):
        raise ValueError("EONET returned no event list")
    items = []
    for event in events:
        if not isinstance(event, dict) or event.get("closed"):
            continue
        categories = [str(item.get("id")) for item in event.get("categories") or [] if isinstance(item, dict)]
        geometry, lat, lon = _event_point(event.get("geometry") or [])
        stamp = parse_time(geometry.get("date")) if geometry else None
        if geometry is None or stamp is None or not (32.3 <= lat <= 42.2 and -124.8 <= lon <= -113.9):
            continue
        # The box around California takes in its neighbours; EONET's titles end with the state.
        if str(event.get("title") or "").rstrip(" .").endswith(NEIGHBOUR_STATES):
            continue
        magnitude = _finite(geometry.get("magnitudeValue"))
        kind = next((EONET_KINDS[item] for item in categories if item in EONET_KINDS), "alert")
        items.append({
            "id": str(event.get("id") or "")[:40], "title": _event_title(event.get("title")),
            "kind": kind, "categories": categories[:4], "date": stamp.isoformat(),
            "lat": round(lat, 3), "lon": round(lon, 3),
            "magnitude": round(magnitude, 1) if magnitude is not None else None,
            "unit": str(geometry.get("magnitudeUnit") or "")[:12],
        })
    items.sort(key=lambda item: item["date"], reverse=True)
    return {"items": items[:MAX_EVENTS]}


def fetch_events(now, context):
    params = {"status": "open", "bbox": CALIFORNIA_BBOX, "days": 30}
    return normalize_events(_get_json(EONET_URL, params, context, 1024 * 1024), now)


def fire_name(name):
    """'Cooley Fire' -> 'Cooley 山火'."""
    text = " ".join(str(name or "").split())[:60]
    return re.sub(r"\s+Fire$", " 山火", text, flags=re.I)


def normalize_fires(rows, home):
    """CAL FIRE's active incidents in California as page events: newest first, each with its acres
    and containment."""
    if not isinstance(rows, list):
        raise ValueError("CAL FIRE returned no incident list")
    items = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("Name") or row.get("IsActive") is False or row.get("Final"):
            continue
        lat, lon = _finite(row.get("Latitude")), _finite(row.get("Longitude"))
        stamp = parse_time(row.get("Started"))
        if stamp is None or not valid_coordinates(lat, lon) or not (32.3 <= lat <= 42.2 and -124.8 <= lon <= -113.9):
            continue
        acres, contained = _finite(row.get("AcresBurned")), _finite(row.get("PercentContained"))
        items.append({
            "id": "calfire-" + str(row.get("UniqueId") or row["Name"])[:40], "title": fire_name(row["Name"]),
            "kind": "fire", "categories": ["calfire"], "date": stamp.isoformat(),
            "lat": round(lat, 3), "lon": round(lon, 3),
            "magnitude": round(acres, 1) if acres is not None else None, "unit": "acres" if acres is not None else "",
            "contained": round(contained) if contained is not None else None,
            "county": str(row.get("County") or "")[:30],
            "distance_km": round(distance_km(home[0], home[1], lat, lon), 1),
        })
    items.sort(key=lambda item: item["date"], reverse=True)
    return {"items": items[:MAX_FIRES]}


def fetch_fires(home, context):
    return normalize_fires(_get_json(CALFIRE_URL, {"inactive": "false"}, context, 512 * 1024), home)


def normalize_hotspots(text, now):
    """FIRMS' VIIRS detections as [{lat, lon, time, frp}], low-confidence ones left out."""
    rows = list(csv.DictReader(io.StringIO(str(text or ""))))
    if rows and "latitude" not in rows[0]:
        raise ValueError("FIRMS returned no detections table")
    items = []
    for row in rows:
        lat, lon = _finite(row.get("latitude")), _finite(row.get("longitude"))
        if not valid_coordinates(lat, lon) or str(row.get("confidence") or "").lower() in ("l", "low"):
            continue
        clock = str(row.get("acq_time") or "").zfill(4)
        stamp = parse_time(f"{row.get('acq_date')}T{clock[:2]}:{clock[2:]}:00+00:00")
        if stamp is None or stamp > now + timedelta(minutes=5):
            continue
        frp = _finite(row.get("frp"))
        items.append({"lat": round(lat, 4), "lon": round(lon, 4), "time": stamp.isoformat(),
                      "frp": round(frp, 1) if frp is not None else None})
    items.sort(key=lambda item: item["time"], reverse=True)
    return {"items": items[:MAX_HOTSPOTS]}


def fetch_hotspots(key, now, context):
    """The last day's hotspots over the Bay map from both VIIRS satellites. The map key sits in
    the URL path, so a failure is reported without the URL."""
    items = []
    for sensor in FIRMS_SENSORS:
        url = FIRMS_URL.format(key=key, sensor=sensor, bbox=FIRMS_BBOX, days=1)
        context.raise_if_cancelled()
        try:
            response = get_http_client().request_text("GET", url, context=context, timeout=REQUEST_TIMEOUT,
                                                      max_bytes=512 * 1024, headers={"User-Agent": USER_AGENT})
        except TaskCancelled:
            raise
        except Exception as error:
            raise RuntimeError(f"FIRMS request failed ({type(error).__name__})") from None
        items += normalize_hotspots(response.data, now)["items"]
    items.sort(key=lambda item: item["time"], reverse=True)
    return {"items": items[:MAX_HOTSPOTS]}


def valid_fires(data):
    items = data.get("items") if isinstance(data, dict) else None
    return isinstance(items, list) and len(items) <= MAX_FIRES and all(
        isinstance(item, dict) and parse_time(item.get("date")) and valid_coordinates(item.get("lat"), item.get("lon"))
        for item in items)


def valid_hotspots(data):
    items = data.get("items") if isinstance(data, dict) else None
    return isinstance(items, list) and len(items) <= MAX_HOTSPOTS and all(
        isinstance(item, dict) and valid_coordinates(item.get("lat"), item.get("lon")) for item in items)


def valid_quakes(data):
    items = data.get("items") if isinstance(data, dict) else None
    return isinstance(items, list) and len(items) <= MAX_QUAKES and all(
        isinstance(item, dict) and _finite(item.get("mag")) is not None and parse_time(item.get("time"))
        and valid_coordinates(item.get("lat"), item.get("lon")) for item in items)


def valid_alerts(data):
    items = data.get("items") if isinstance(data, dict) else None
    return isinstance(items, list) and len(items) <= MAX_ALERTS and all(
        isinstance(item, dict) and item.get("event") and isinstance(item.get("counties"), list)
        for item in items)


def valid_events(data):
    items = data.get("items") if isinstance(data, dict) else None
    return isinstance(items, list) and len(items) <= MAX_EVENTS and all(
        isinstance(item, dict) and parse_time(item.get("date")) and valid_coordinates(item.get("lat"), item.get("lon"))
        for item in items)


def intensity_roman(value):
    """An intensity (CDI or MMI, 1-12) as USGS writes it, rounded: 3.8 -> 'IV'."""
    number = _finite(value)
    return ROMAN[max(1, min(12, int(number + 0.5)))] if number is not None and number > 0 else ""


def compact_message(text):
    """A forecaster's key message a little shorter for a narrow card: weekdays abbreviated,
    'through' as 'thru', 'temperatures' as 'temps'."""
    text = " ".join(str(text or "").split())
    for day, short in WEEKDAY_SHORT.items():
        text = re.sub(rf"\b{day}\b", short, text)
    text = re.sub(r"\bthrough\b", "thru", text)
    return re.sub(r"\btemperatures\b", "temps", text)


def parse_key_messages(text):
    """The '.KEY MESSAGES...' block of an Area Forecast Discussion as its bullets (each joined onto
    one line), with the time it says it was updated; ValueError when the product has none."""
    match = re.search(r"^\.KEY MESSAGES\.\.\.\s*$(.*?)^&&", str(text or ""), re.MULTILINE | re.DOTALL)
    if not match:
        raise ValueError("The discussion has no key messages")
    block = match.group(1)
    updated = re.search(r"Updated at\s+(\d{3,4}\s+[AP]M\s+[A-Z]{3})", block)
    messages, current = [], None
    for line in block.splitlines():
        bullet = re.match(r"^\s*[-*]\s+(.*)$", line)
        if bullet:
            current = [bullet.group(1).strip()]
            messages.append(current)
        elif current is not None and line.strip():
            current.append(line.strip())
        elif not line.strip():
            current = None
    messages = [" ".join(parts)[:240] for parts in messages if parts and parts[0]]
    if not messages:
        raise ValueError("The key messages are empty")
    return {"messages": messages[:MAX_KEY_MESSAGES], "updated": updated.group(1) if updated else ""}


def fetch_key_messages(context):
    product = _get_json(AFD_URL, None, context, 256 * 1024)
    if not isinstance(product, dict) or product.get("productCode") not in (None, "AFD"):
        raise ValueError("NWS returned no forecast discussion")
    issued = parse_time(product.get("issuanceTime"))
    return {**parse_key_messages(product.get("productText")), "issued": issued.isoformat() if issued else None,
            "office": str(product.get("issuingOffice") or "KMTR")[:6]}


def valid_key_messages(data):
    messages = data.get("messages") if isinstance(data, dict) else None
    return (isinstance(messages, list) and 0 < len(messages) <= MAX_KEY_MESSAGES
            and all(isinstance(message, str) and message for message in messages))


def parse_spare_the_air(text):
    """The Air District's feed as [{date, alert, status}]: one item a day (today, and tomorrow once
    it is forecast), each an alert or not."""
    try:
        root = ElementTree.fromstring(str(text or "").strip())
    except ElementTree.ParseError:
        raise ValueError("The Spare the Air feed is not XML") from None
    days = []
    for item in root.iter("item"):
        status = " ".join(str(item.findtext("description") or "").split())[:120]
        raw_date = " ".join(str(item.findtext("date") or "").split())
        try:
            date = datetime.strptime(raw_date, "%A, %B %d, %Y").date().isoformat()
        except ValueError:
            continue
        if status:
            days.append({"date": date, "status": status,
                         "alert": not re.search(r"\bno alert\b", status, re.IGNORECASE),
                         "winter": bool(re.search(r"\bwinter\b|\bwood\b|\bburn", status, re.IGNORECASE))})
    if not days:
        raise ValueError("The Spare the Air feed has no day")
    return {"days": days[:3]}


def fetch_spare_the_air(context):
    context.raise_if_cancelled()
    response = get_http_client().request_text("GET", SPARE_THE_AIR_URL, context=context, timeout=REQUEST_TIMEOUT,
                                              max_bytes=64 * 1024, headers={"User-Agent": USER_AGENT})
    context.raise_if_cancelled()
    return parse_spare_the_air(response.data)


def valid_spare_the_air(data):
    days = data.get("days") if isinstance(data, dict) else None
    return isinstance(days, list) and 0 < len(days) <= 3 and all(
        isinstance(day, dict) and day.get("date") and isinstance(day.get("alert"), bool) for day in days)


def air_today(data, now):
    """Today's Spare the Air day from the feed, with tomorrow's when it is an alert; None without today."""
    days = {day["date"]: day for day in (data or {}).get("days") or [] if isinstance(day, dict)}
    today = days.get(now.date().isoformat())
    if today is None:
        return None
    tomorrow = days.get((now + timedelta(days=1)).date().isoformat())
    return {**today, "tomorrow_alert": bool(tomorrow and tomorrow.get("alert"))}


# --- California's flu activity (CDC ILINet through CMU Delphi's keyless Epidata API) -----------

# The V5 snapshot endpoint: CSV, one row per week. The FluView endpoint the page first read
# answers "no longer provides data with time values after 2026-09-22" for any range past that
# date, which is every range asked here: from 2026-11-22 each refresh failed there.
FLU_URL = "https://delphi.cmu.edu/epidata/v5/snapshot/"
FLU_WEEKS = 8


def mmwr_week(day):
    """The CDC's (MMWR) epidemiological week of ``day`` as YYYYWW: weeks run Sunday to Saturday,
    and week 1 is the first one with at least four days in the new year."""
    def first_sunday(year):
        new_year = datetime(year, 1, 1).date()
        back = (new_year.weekday() + 1) % 7
        return new_year - timedelta(days=back) + timedelta(days=7 if back > 3 else 0)

    year = day.year
    if day >= first_sunday(year + 1):
        year += 1
    elif day < first_sunday(year):
        year -= 1
    return year * 100 + (day - first_sunday(year)).days // 7 + 1


def normalize_flu(payload):
    """The latest week's share of outpatient visits for influenza-like illness in California (%),
    the week before and the last weeks' series, from the snapshot's CSV rows (a week is named by
    the Saturday it ends on); {} without readings."""
    weeks = {}
    for row in csv.DictReader(io.StringIO(payload if isinstance(payload, str) else "")):
        try:
            saturday = datetime.strptime(str(row.get("reference_time") or "")[:10], "%Y-%m-%d").date()
            ili = float(row.get("value"))
        except (TypeError, ValueError):
            continue
        if 0 <= ili <= 100:
            weeks[mmwr_week(saturday)] = (ili, str(row.get("report_time") or "")[:10])
    if not weeks:
        return {}
    ordered = sorted(weeks)
    series = [round(weeks[week][0], 1) for week in ordered]
    return {"week": ordered[-1], "ili": series[-1], "previous": series[-2] if len(series) > 1 else None,
            "series": series, "released": weeks[ordered[-1]][1]}


def fetch_flu(now, context):
    params = {"source": "fluview_ilinet", "signal": "ili", "geo_type": "state", "geo_value": "ca",
              "reference_times": f"{(now - timedelta(weeks=FLU_WEEKS)).date().isoformat()}:",
              "columns": "reference_time,report_time,value"}
    context.raise_if_cancelled()
    response = get_http_client().request_text("GET", FLU_URL, context=context, timeout=REQUEST_TIMEOUT,
                                              max_bytes=16 * 1024, params=params,
                                              headers={"User-Agent": USER_AGENT})
    context.raise_if_cancelled()
    return normalize_flu(response.data)


def valid_flu(data):
    return isinstance(data, dict) and isinstance(data.get("ili"), float) and isinstance(data.get("series"), list)


# --- Power outages: Cal OES's statewide layer by county, PG&E's outage points for the map -------

# Every California utility's outages (ArcGIS FeatureServer, refreshed about every 15 minutes),
# asked as statistics for the page's counties: about 3 KB.
OUTAGE_URL = ("https://services.arcgis.com/BLN4oKB0N1YSgvY8/arcgis/rest/services/Power_Outages_(View)/"
              "FeatureServer/0/query")
OUTAGE_STATISTICS = ('[{"statisticType":"sum","onStatisticField":"ImpactedCustomers","outStatisticFieldName":"customers"},'
                     '{"statisticType":"count","onStatisticField":"OBJECTID","outStatisticFieldName":"outages"}]')
# The outage map PG&E publishes (ArcGIS MapServer; layer 4 is its outage points).
PGE_OUTAGE_URL = "https://ags.pge.esriemcs.com/arcgis/rest/services/43/outages/MapServer/4/query"
OUTAGE_MAP_BBOX = "-122.743,37.28,-121.557,38.15"  # the Bay map's extent, west,south,east,north
# An outage this small is not marked on the map; the largest MAX_OUTAGE_POINTS are asked for.
MIN_POINT_CUSTOMERS = 10
MAX_OUTAGE_POINTS = 40
UTILITY_NAMES = {"PGE": "PG&E", "SDGE": "SDG&E"}


def normalize_outages(payload, counties):
    """Cal OES's statistics rows as the page's counties, most customers first: each with its
    customers, outages, the customers of planned work among them and its utilities."""
    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        raise ValueError("Cal OES returned no outage statistics")
    wanted = {BAY_COUNTIES[code].upper(): BAY_COUNTIES[code] for code in counties if code in BAY_COUNTIES}
    rows = {}
    for feature in features:
        row = feature.get("attributes") if isinstance(feature, dict) else None
        if not isinstance(row, dict) or str(row.get("County") or "").strip().upper() not in wanted:
            continue
        customers, outages = _finite(row.get("customers")), _finite(row.get("outages"))
        if customers is None or outages is None or customers < 0 or outages < 0:
            continue
        county = rows.setdefault(wanted[str(row["County"]).strip().upper()],
                                 {"customers": 0, "outages": 0, "planned": 0, "utilities": []})
        county["customers"] += int(customers)
        county["outages"] += int(outages)
        if str(row.get("OutageType") or "").strip().lower() == "planned":
            county["planned"] += int(customers)
        utility = str(row.get("UtilityCompany") or "").strip()[:20]
        utility = UTILITY_NAMES.get(utility, utility)
        if utility and utility not in county["utilities"]:
            county["utilities"].append(utility)
    listed = sorted(({"county": name, **row} for name, row in rows.items()),
                    key=lambda row: (-row["customers"], row["county"]))
    return {"counties": listed, "customers": sum(row["customers"] for row in listed),
            "outages": sum(row["outages"] for row in listed), "planned": sum(row["planned"] for row in listed)}


def fetch_outages(counties, context):
    names = ",".join(f"'{BAY_COUNTIES[code].upper()}'" for code in counties if code in BAY_COUNTIES)
    params = {"where": f"County IN ({names})", "groupByFieldsForStatistics": "County,UtilityCompany,OutageType",
              "outStatistics": OUTAGE_STATISTICS, "orderByFields": "customers DESC", "f": "json"}
    return normalize_outages(_get_json(OUTAGE_URL, params, context, 48 * 1024), counties)


def valid_outages(data):
    counties = data.get("counties") if isinstance(data, dict) else None
    return (isinstance(counties, list) and len(counties) <= len(BAY_COUNTIES)
            and all(isinstance(data.get(key), int) and data[key] >= 0 for key in ("customers", "outages", "planned"))
            and all(isinstance(row, dict) and isinstance(row.get("county"), str)
                    and isinstance(row.get("customers"), int) and row["customers"] >= 0 for row in counties))


def normalize_outage_points(payload, home):
    """PG&E's outage points as [{lat, lon, customers, planned, restore, distance_km}], the largest
    first; one below MIN_POINT_CUSTOMERS or without a place is left out."""
    features = payload.get("features") if isinstance(payload, dict) else None
    if not isinstance(features, list):
        raise ValueError("PG&E returned no outage points")
    items = []
    for feature in features:
        row = feature.get("attributes") if isinstance(feature, dict) else None
        point = feature.get("geometry") if isinstance(feature, dict) else None
        if not isinstance(row, dict) or not isinstance(point, dict):
            continue
        lat, lon, customers = _finite(point.get("y")), _finite(point.get("x")), _finite(row.get("EST_CUSTOMERS"))
        if customers is None or customers < MIN_POINT_CUSTOMERS or not valid_coordinates(lat, lon):
            continue
        restore = parse_time(row.get("CURRENT_ETOR_TEXT")) if row.get("CURRENT_ETOR_TEXT") else None
        items.append({"lat": round(lat, 4), "lon": round(lon, 4), "customers": int(customers),
                      "planned": "PLNND" in str(row.get("OUTAGE_CAUSE") or "").upper(),
                      "restore": restore.isoformat() if restore else None,
                      "distance_km": round(distance_km(home[0], home[1], lat, lon), 1)})
    items.sort(key=lambda item: -item["customers"])
    return {"items": items[:MAX_OUTAGE_POINTS]}


def fetch_outage_points(home, context):
    params = {"where": f"EST_CUSTOMERS>={MIN_POINT_CUSTOMERS}", "geometry": OUTAGE_MAP_BBOX,
              "geometryType": "esriGeometryEnvelope", "inSR": "4326", "spatialRel": "esriSpatialRelIntersects",
              "outFields": "EST_CUSTOMERS,OUTAGE_CAUSE,CURRENT_ETOR_TEXT", "outSR": "4326",
              "orderByFields": "EST_CUSTOMERS DESC", "resultRecordCount": MAX_OUTAGE_POINTS, "f": "json"}
    return normalize_outage_points(_get_json(PGE_OUTAGE_URL, params, context, 48 * 1024), home)


def valid_outage_points(data):
    items = data.get("items") if isinstance(data, dict) else None
    return isinstance(items, list) and len(items) <= MAX_OUTAGE_POINTS and all(
        isinstance(item, dict) and valid_coordinates(item.get("lat"), item.get("lon"))
        and isinstance(item.get("customers"), int) and item["customers"] > 0 for item in items)


# --- The sea: NWS's surf zone forecast and its coastal waters forecast for the Bay --------------

# The San Francisco Bay Area office's surf zone forecast (about 6 KB, issued a few times a day):
# breaker heights by coast zone for today and tomorrow, under each zone's hazard headlines.
SURF_URL = "https://tgftp.nws.noaa.gov/data/raw/fz/fzus56.kmtr.srf.mtr.txt"
# The coast the map shows, nearest the Bay first: San Francisco and San Mateo's, then Sonoma and
# Marin's.
SURF_ZONES = ("CAZ509", "CAZ505")
HIGH_SURF = {"High Surf Warning": "alert", "High Surf Advisory": "moderate"}
# The coastal waters forecast for San Pablo Bay, Suisun Bay and the Bay north of the Bay Bridge
# (about 1.3 KB): its advisory headline, when it has one.
MARINE_URL = "https://tgftp.nws.noaa.gov/data/forecasts/marine/coastal/pz/pzz530.txt"
MARINE_ZONE = "PZZ530"
MARINE_NAMES = {
    "Small Craft Advisory": ("小船提示", "moderate"), "Gale Warning": ("烈风警告", "alert"),
    "Gale Watch": ("烈风监视", "moderate"), "Storm Warning": ("风暴警告", "alert"),
    "Storm Watch": ("风暴监视", "moderate"), "Hazardous Seas Warning": ("险恶海况警告", "alert"),
    "Hazardous Seas Watch": ("险恶海况监视", "moderate"), "Special Marine Warning": ("特别海事警告", "alert"),
    "Dense Fog Advisory": ("浓雾提示", "moderate"),
}
_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
_WEEKDAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")
_STAMP = re.compile(r"^(\d{1,2})(\d{2}) ([AP])M [A-Z]{3,4} \w{3} (\w{3}) (\d{1,2}) (\d{4})\s*$", re.MULTILINE)
_ZONE_HEAD = re.compile(r"^([A-Z]{2}Z)(\d{3}(?:[->]\d{3})*)-\d{6}-\s*$", re.MULTILINE)
_HEADLINE = re.compile(r"^\.\.\.(?!\.)(.+?)\.\.\.\s*$", re.MULTILINE | re.DOTALL)
_HEADLINE_SPLIT = re.compile(r"\s+(?=(?:REMAINS |NOW )?IN EFFECT\b|FROM\b|THROUGH\b|UNTIL\b|FOR\b)")
_PERIOD = re.compile(r"^\.([A-Z][A-Z ]*?)\.\.\.", re.MULTILINE)
_SURF_FIELD = re.compile(r"^Surf Height\.+(.*(?:\n[ \t]+\S.*)*)", re.MULTILINE)
_BREAKERS = re.compile(r"(?:([A-Za-z]+) Facing Beaches\s*-\s*)?(?:Around |Up to )?(\d{1,2})(?: to (\d{1,2}))? (?:feet|foot)")
_CLOCK = re.compile(r"(\d{1,2}?)(?::?(\d{2}))? ([AP])M(?: P[SD]T)?(?: (.+))?")
_DAY_PARTS = {"MORNING": "晨", "AFTERNOON": "午后", "EVENING": "晚", "NIGHT": "夜"}
_WEEKDAY_ZH = "一二三四五六日"


def product_time(text):
    """When an NWS text product says it was issued ("1206 PM PST Wed Nov 11 2026"), Pacific; None
    without the line."""
    match = _STAMP.search(str(text or ""))
    if not match or match.group(4).upper() not in _MONTHS:
        return None
    hour = int(match.group(1)) % 12 + (12 if match.group(3) == "P" else 0)
    try:
        return datetime(int(match.group(6)), _MONTHS.index(match.group(4).upper()) + 1, int(match.group(5)),
                        hour, int(match.group(2)), tzinfo=PACIFIC)
    except ValueError:
        return None


def _headlines(block):
    """A zone block's "...NAME WHEN..." headlines as [{event, when}] (the event in title case)."""
    found = []
    for raw in _HEADLINE.findall(block):
        parts = _HEADLINE_SPLIT.split(" ".join(raw.split()), maxsplit=1)
        if parts[0] and not parts[0].startswith(("FROM ", "THROUGH ", "UNTIL ")):
            found.append({"event": parts[0].title()[:60], "when": (parts[1] if len(parts) > 1 else "")[:120]})
    return found[:6]


def _period_date(name, issued):
    """The day a forecast period is about: a weekday is the next such day from the issue date,
    anything else (today, tonight, this afternoon) the issue date itself."""
    for index, weekday in enumerate(_WEEKDAYS):
        if weekday in name:
            return issued.date() + timedelta(days=(index - issued.weekday()) % 7)
    return issued.date()


def _zone_days(block, issued):
    """A surf zone's days as [{date, low, high, facing}] in feet: each day's most exposed beaches."""
    parts = _PERIOD.split(block)
    days = {}
    for name, body in zip(parts[1::2], parts[2::2]):
        field = _SURF_FIELD.search(body)
        entries = [(int(high or low), int(low), facing) for facing, low, high in
                   _BREAKERS.findall(field.group(1))] if field else []
        if not entries:
            continue
        high, low, facing = max(entries)
        date = _period_date(name, issued).isoformat()
        if date not in days or high > days[date]["high"]:
            days[date] = {"date": date, "low": min(low, high), "high": high, "facing": facing[:12]}
    return [days[date] for date in sorted(days)][:4]


def parse_surf(text):
    """The surf zone forecast as {issued, zones: {code: {days, headlines}}}; ValueError when no
    zone gives a breaker height."""
    text = str(text or "")
    issued = product_time(text)
    if issued is None:
        raise ValueError("The surf forecast has no issue time")
    zones = {}
    for block in re.split(r"^\$\$\s*$", text, flags=re.MULTILINE):
        head = _ZONE_HEAD.search(block)
        if not head:
            continue
        body = block[head.end():]
        zone = {"days": _zone_days(body, issued), "headlines": _headlines(body)}
        if zone["days"]:
            for number in re.findall(r"\d{3}", head.group(2)):
                zones[head.group(1) + number] = zone
    if not zones:
        raise ValueError("The surf forecast has no breaker heights")
    return {"issued": issued.isoformat(), "zones": dict(list(zones.items())[:12])}


def _get_text(url, context, max_bytes):
    context.raise_if_cancelled()
    response = get_http_client().request_text("GET", url, context=context, timeout=REQUEST_TIMEOUT,
                                              max_bytes=max_bytes, headers={"User-Agent": USER_AGENT})
    context.raise_if_cancelled()
    return response.data


def fetch_surf(context):
    return parse_surf(_get_text(SURF_URL, context, 64 * 1024))


def valid_surf(data):
    zones = data.get("zones") if isinstance(data, dict) else None
    return isinstance(zones, dict) and 0 < len(zones) <= 12 and parse_time(data.get("issued")) is not None and all(
        isinstance(zone, dict) and isinstance(zone.get("days"), list) and isinstance(zone.get("headlines"), list)
        and all(isinstance(day, dict) and isinstance(day.get("low"), int) and isinstance(day.get("high"), int)
                and isinstance(day.get("date"), str) for day in zone["days"])
        and all(isinstance(line, dict) and isinstance(line.get("event"), str) and isinstance(line.get("when"), str)
                for line in zone["headlines"])
        for zone in zones.values())


def _moment(words):
    """A headline's moment in Chinese: "6 PM FRIDAY" -> "周五 18:00", "THURSDAY EVENING" -> "周四晚",
    "LATE TONIGHT" -> "今晚深夜"; "" for any other wording."""
    words = " ".join(str(words or "").split())
    clock = _CLOCK.fullmatch(words)
    if clock:
        hour = int(clock.group(1)) % 12 + (12 if clock.group(3) == "P" else 0)
        day = _moment(clock.group(4)) if clock.group(4) else ""
        if clock.group(4) and not day:
            return ""
        day = {"今晨": "今天", "今天午后": "今天"}.get(day, day)
        return f"{day} {hour:02d}:{clock.group(2) or '00'}".strip()
    tokens = words.split()
    late = bool(tokens) and tokens[0] in ("LATE", "EARLY") and tokens.pop(0) == "LATE"
    if tokens == ["TONIGHT"]:
        return "今晚深夜" if late else "今晚"
    if tokens == ["TODAY"]:
        return "今天"
    if len(tokens) == 2 and tokens[0] == "THIS" and tokens[1] in _DAY_PARTS:
        return {"MORNING": "今晨", "AFTERNOON": "今天午后", "EVENING": "今晚", "NIGHT": "今晚"}[tokens[1]]
    if tokens and tokens[0] in _WEEKDAYS and len(tokens) <= 2:
        day = "周" + _WEEKDAY_ZH[_WEEKDAYS.index(tokens[0])]
        if len(tokens) == 1:
            return day
        if tokens[1] in _DAY_PARTS:
            return day + ("深夜" if late and tokens[1] == "NIGHT" else _DAY_PARTS[tokens[1]])
    return ""


def headline_span(when):
    """(start, end) of a headline's "FROM ... THROUGH ..." wording in Chinese, either "" when the
    headline does not say it or says it another way."""
    text = re.sub(r"\b(?:REMAINS |NOW )?IN EFFECT\b", "", str(when or "").upper())
    text = " ".join(text.split())
    both = re.search(r"\bFROM (.+?) (?:THROUGH|UNTIL|TO) (.+)$", text)
    if both:
        return _moment(both.group(1)), _moment(both.group(2))
    end = re.search(r"\b(?:THROUGH|UNTIL) (.+)$", text)
    if end:
        return "", _moment(end.group(1))
    start = re.search(r"\bFROM (.+)$", text)
    return (_moment(start.group(1)) if start else ""), ""


def surf_outlook(data, now):
    """The nearest coast's breakers from today on (at most two days, in feet as the forecast gives them) and its high-surf
    headline, from the surf forecast; None once the forecast has no day left."""
    zones = data.get("zones") if isinstance(data, dict) else None
    today = now.date()
    labels = {today.isoformat(): "今天", (today + timedelta(days=1)).isoformat(): "明天"}
    for code in SURF_ZONES:
        zone = zones.get(code) if isinstance(zones, dict) else None
        days = [day for day in (zone or {}).get("days") or [] if str(day.get("date")) >= today.isoformat()][:2]
        if not days:
            continue
        listed = [{"label": labels.get(day["date"]) or "周" + _WEEKDAY_ZH[datetime.fromisoformat(day["date"]).weekday()],
                   "low": day["low"], "high": day["high"]} for day in days]
        alert = next((line for line in zone.get("headlines") or [] if line.get("event") in HIGH_SURF), None)
        if alert:
            start, end = headline_span(alert.get("when"))
            alert = {"event": alert["event"], "name": event_name(alert["event"]), "tone": HIGH_SURF[alert["event"]],
                     "start": start, "end": end}
        return {"zone": code, "days": listed, "alert": alert}
    return None


def parse_marine(text):
    """The Bay's coastal waters forecast as {issued, expires, zone, headlines}; ValueError without
    the zone."""
    text = str(text or "")
    head = re.search(rf"^{MARINE_ZONE}-\d{{6}}-\s*$", text, re.MULTILINE)
    issued = product_time(text)
    if not head or issued is None:
        raise ValueError("The marine forecast has no Bay zone")
    block = re.split(r"^\$\$\s*$", text[head.end():], maxsplit=1, flags=re.MULTILINE)[0]
    expires = re.search(r"^Expires:(\d{12})", text, re.MULTILINE)
    try:
        expiry = datetime.strptime(expires.group(1), "%Y%m%d%H%M").replace(tzinfo=timezone.utc) if expires else None
    except ValueError:
        expiry = None
    return {"issued": issued.isoformat(), "expires": expiry.isoformat() if expiry else None, "zone": MARINE_ZONE,
            "headlines": _headlines(block)}


def fetch_marine(context):
    return parse_marine(_get_text(MARINE_URL, context, 32 * 1024))


def valid_marine(data):
    headlines = data.get("headlines") if isinstance(data, dict) else None
    return isinstance(headlines, list) and parse_time(data.get("issued")) is not None and all(
        isinstance(line, dict) and isinstance(line.get("event"), str) and isinstance(line.get("when"), str)
        for line in headlines)


def marine_notice(data, now):
    """The Bay forecast's advisory as {event, name, tone, start, end}; None without one, or once
    the forecast has expired (a day after its issue when it names no expiry)."""
    if not isinstance(data, dict):
        return None
    expires = parse_time(data.get("expires")) or (parse_time(data.get("issued")) or now) + timedelta(days=1)
    if expires <= now:
        return None
    for line in data.get("headlines") or []:
        if line.get("event") in MARINE_NAMES:
            name, tone = MARINE_NAMES[line["event"]]
            start, end = headline_span(line.get("when"))
            return {"event": line["event"], "name": name, "tone": tone, "start": start, "end": end}
    return None
