"""环球此刻's feeds: California's grid, the sky over the Bay, what America is searching, and space.

Every feed is public and needs no key: CAISO's Today's Outlook CSVs, NOAA's GOES-West
GeoColor image of the Pacific Southwest, RainViewer's radar, NASA's EPIC Earth images,
Google Trends' daily RSS, Wikipedia's featured feed, Apple's charts, NASA's Perseverance
raw images, CelesTrak's orbital elements for the ISS, the people-in-space list and NASA Earth Observatory's image of
the day. Pictures are cut and shrunk as they arrive and kept in the
feed's cached data (base64 JPEG), so a theme redraw needs no network. Parsers are plain
functions over the fetched text, testable offline.
"""

from __future__ import annotations

import base64
import csv
import io
import logging
import math
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

from PIL import Image, ImageOps

from plugins.base_plugin.source_book import primary_source_context
from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded
from utils.http_client import HttpClientError, HttpStatusError, create_single_attempt_http_client, get_http_client
from utils.safe_image import ImageLimits, safe_image_view, safe_open_base64_image, safe_open_image

logger = logging.getLogger(__name__)
PACIFIC = ZoneInfo("America/Los_Angeles")
USER_AGENT = "InkyPi PlanetNow/1.0 (https://github.com/Feeengyuuu/EpaperSystem)"
REQUEST_TIMEOUT = (4, 15)
# Home: Fremont, as the other Bay pages place it.
HOME = (37.5485, -121.9886)

CAISO_FUEL_URL = "https://www.caiso.com/outlook/current/fuelsource.csv"
CAISO_DEMAND_URL = "https://www.caiso.com/outlook/current/demand.csv"
# Today's Outlook's own summary (2.5 KB JSON): grid status, renewables share, CO2 intensity, batteries.
CAISO_STATS_URL = "https://www.caiso.com/outlook/current/stats.txt"
# CAISO's grid conditions and how the page names them: (Chinese name, severity).
GRID_STATUS = {
    "normal": ("电网正常", "ok"), "restricted maintenance operations": ("限制检修", "watch"),
    "rmo": ("限制检修", "watch"), "flex alert": ("节电警报", "watch"), "eea watch": ("能源紧急观察", "watch"),
    "eea 1": ("一级能源紧急", "alert"), "eea 2": ("二级能源紧急", "alert"), "eea 3": ("三级能源紧急", "alert"),
    "transmission emergency": ("输电紧急", "alert"),
}
# CAISO's fuel columns by the group the page draws (batteries count while discharging).
FUEL_GROUPS = (
    ("solar", ("Solar",)), ("wind", ("Wind",)), ("hydro", ("Large Hydro", "Small hydro")),
    ("nuclear", ("Nuclear",)), ("gas", ("Natural Gas",)), ("imports", ("Imports",)),
    ("batteries", ("Batteries",)), ("other", ("Geothermal", "Biomass", "Biogas", "Coal", "Other")),
)
RENEWABLE_COLUMNS = ("Solar", "Wind", "Geothermal", "Biomass", "Biogas", "Small hydro")
GRID_STEP_MINUTES = 15

GOES_URL = "https://cdn.star.nesdis.noaa.gov/GOES18/ABI/SECTOR/psw/GEOCOLOR/2400x2400.jpg"
# The sector image is a fixed Mercator map, GOES_PX_PER_DEGREE pixels to a degree of longitude,
# with home (Fremont) at GOES_HOME. The page shows GOES_SPAN of it centred on home, from the
# Golden Gate and the coast to the East Bay hills and San Jose, at GOES_SIZE.
GOES_HOME = (716, 1180)
GOES_PX_PER_DEGREE = 158.0
GOES_SPAN = (420, 190)
GOES_SIZE = (366, 166)
_GOES_LIMITS = ImageLimits(max_bytes=8 * 1024 * 1024, max_width=2400, max_height=2400, max_pixels=2400 * 2400)
# A fixed Northern California window in Web Mercator metres. Never send the
# household marker to a map server. One pixel here spans 1 km in the map.
_NOWCOAST = "https://nowcoast.noaa.gov/geoserver/satellite/ows"
_IR_LAYER = "goes_longwave_imagery"
_IR_REGION = (-13850000, 4350000, -13350000, 4650000)
_IR_SIZE = (500, 300)
_IR_LIMITS = ImageLimits(max_bytes=1024 * 1024, max_width=500, max_height=300, max_pixels=150000,
                         allowed_formats=frozenset({"PNG"}))
_WMS = {"SERVICE": "WMS", "VERSION": "1.1.1"}
RAINVIEWER_URL = "https://api.rainviewer.com/public/weather-maps.json"
RAIN_ZOOM, RAIN_RADIUS_KM = 7, 30
EPIC_URL = "https://epic.gsfc.nasa.gov/api/natural"
EPIC_THUMB = "https://epic.gsfc.nasa.gov/archive/natural/{date:%Y/%m/%d}/thumbs/{image}.jpg"
# EPIC photographs Earth through the day; the Americas face it near this longitude.
EPIC_LONGITUDE = -110
# Himawari-9's full disc over Asia and the Pacific, from NICT's real-time site (true colour from
# the visible bands, every 10 minutes; the site allows non-commercial use). latest.json names the
# newest observation in UTC; its 550 px picture is one whole disc, 175 to 480 KB.
HIMAWARI_LATEST_URL = "https://himawari8-dl.nict.go.jp/himawari8/img/D531106/latest.json"
HIMAWARI_IMAGE = "https://himawari8-dl.nict.go.jp/himawari8/img/D531106/1d/550/{taken:%Y/%m/%d/%H%M%S}_0_0.png"
HIMAWARI_LONGITUDE = 140.7
# The visible bands show nothing of the night side: the disc is asked for, and drawn, only while
# at least this share of it is in daylight. An older picture than this is not shown as "now".
HIMAWARI_MIN_LIT = 0.6
HIMAWARI_MAX_AGE = timedelta(hours=2)
TRENDS_URL = "https://trends.google.com/trending/rss?geo=US"
TRENDS_NS = {"ht": "https://trends.google.com/trending/rss"}
WIKI_FEED_URL = "https://en.wikipedia.org/api/rest_v1/feed/featured/{date:%Y/%m/%d}"
APPLE_SONGS_URL = "https://rss.marketingtools.apple.com/api/v2/us/music/most-played/5/songs.json"
# The iTunes Store's own top-songs feed: the stand-in while Apple's marketing RSS is down or slow
# (it answers in 20 s or not at all some days). A sales chart, not a play count: the page says so.
ITUNES_SONGS_URL = "https://itunes.apple.com/us/rss/topsongs/limit=5/json"
APPLE_SONGS_TIMEOUT = (3, 4)
MARS_URL = "https://mars.nasa.gov/rss/api/"
# The raw-image feed answers in 14 to 18 s when NASA's CDN has no copy at hand (0.04 s when it
# has), longer than the page's other feeds are given: it alone may wait this long for the answer.
MARS_TIMEOUT = (4, 30)
# Perseverance's cameras worth a look on the page, best first (the colour and wide views).
MARS_CAMERAS = ("MCZ_LEFT", "MCZ_RIGHT", "NAVCAM_LEFT", "NAVCAM_RIGHT", "FRONT_HAZCAM_LEFT_A",
                "FRONT_HAZCAM_RIGHT_A", "REAR_HAZCAM_LEFT", "REAR_HAZCAM_RIGHT", "SKYCAM")
MARS_CAMERA_NAMES = {"MCZ": "桅杆相机 Mastcam-Z", "NAVCAM": "导航相机", "HAZCAM": "避障相机", "SKYCAM": "天空相机",
                     "SHERLOC": "SHERLOC 显微相机", "SUPERCAM": "SuperCam", "PIXL": "PIXL", "CACHECAM": "采样相机"}
# The cameras whose full frames make a landscape, best first; the mast cameras count only when
# looking within MARS_HORIZON degrees of the horizon.
MARS_SCENIC = ("MCZ", "NAVCAM", "FRONT_HAZCAM", "REAR_HAZCAM")
MARS_MIN_WIDTH = 1000
MARS_HORIZON = (-35.0, 20.0)
MARS_SKYLINE = -2.0  # a mast camera's elevation that puts the skyline in the frame
MARS_RECENT_SOLS = 4
AU_KM = 149_597_870.7
LIGHT_KM_S = 299_792.458
# Mean orbital elements at J2000 and their rates per Julian century (JPL's approximate positions
# of the planets, 1800-2050): a (AU), e, I, L, long. perihelion, long. node (degrees).
ORBITS = {
    "earth": ((1.00000261, 0.01671123, -0.00001531, 100.46457166, 102.93768193, 0.0),
              (0.00000562, -0.00004392, -0.01294668, 35999.37244981, 0.32327364, 0.0)),
    "mars": ((1.52371034, 0.09339410, 1.84969142, -4.55343205, -23.94362959, 49.55953891),
             (0.00001847, 0.00007882, -0.00813131, 19140.30268499, 0.44441088, -0.29257343)),
}
# The ISS's orbit for its drawn ground track: inclination, period, and the Earth's turn per minute.
ISS_INCLINATION = 51.64
ISS_PERIOD_MIN = 92.9
EARTH_DEG_PER_MIN = 360 / 1436.07
EARTH_RADIUS_KM = 6371.0
# The ISS's orbital elements from CelesTrak, which publishes the US Space Force's tracking: the
# station's place is worked out from them for the moment the page is drawn, so the page asks once
# in six hours instead of asking a position service every few minutes (wheretheiss.at, which the
# page used until December 2026, took over ten seconds to answer and left the map without a station).
ISS_ELEMENTS_URL = "https://celestrak.org/NORAD/elements/gp.php"
ISS_ELEMENTS_PARAMS = {"CATNR": "25544", "FORMAT": "json"}
ISS_CATALOG_NUMBER = 25544
# name here -> (CelesTrak's field, lowest, highest): bounds no set of the ISS's elements leaves.
ISS_ELEMENT_FIELDS = {
    "mean_motion": ("MEAN_MOTION", 15.0, 16.5), "eccentricity": ("ECCENTRICITY", 0.0, 0.01),
    "inclination": ("INCLINATION", 51.0, 52.2), "node": ("RA_OF_ASC_NODE", 0.0, 360.0),
    "perigee": ("ARG_OF_PERICENTER", 0.0, 360.0), "anomaly": ("MEAN_ANOMALY", 0.0, 360.0),
    "decay": ("MEAN_MOTION_DOT", -0.01, 0.01),
}
# The Earth for that sum (WGS 84 and its J2): gravity, equatorial radius, oblateness, flattening.
EARTH_MU_KM3_S2 = 398600.4418
EARTH_EQUATOR_KM = 6378.137
EARTH_J2 = 1.08262668e-3
EARTH_FLATTENING = 1 / 298.257223563
# JPL's fireball reports: bright meteors US government sensors caught, with where and how much
# energy they released (a few a month).
FIREBALL_URL = "https://ssd-api.jpl.nasa.gov/fireball.api"
FIREBALLS = 5
PEOPLE_URL = "https://corquaid.github.io/international-space-station-APIs/JSON/people-in-space.json"
# A crew portrait is asked this wide (one of Wikimedia's standard thumbnail steps).
PORTRAIT_WIDTH = 120
# NASA's Exoplanet Archive: how many planets beyond the Solar System are confirmed (one row per
# planet in the Planetary Systems table), asked through its keyless TAP service.
EXOPLANET_URL = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
EXOPLANET_QUERY = "select count(*) from ps where default_flag=1"
EXOPLANET_FLOOR = 5000
# NASA Earth Observatory's image of the day, as science.nasa.gov's posts list gives it: the newest
# post of that series with its picture's sizes (13 KB against the 650 KB feed). The series is term
# 22453 ("Image of the Day", under "Earth Observatory") of the taxonomy the endpoint calls
# "science-org". The first query named "science_org", which the endpoint ignores: it answered with
# the newest post of the whole site, or with nothing when that post is one the list hides.
EARTH_PHOTO_URL = "https://science.nasa.gov/wp-json/wp/v2/posts"
EARTH_PHOTO_PARAMS = {"science-org": "22453", "per_page": "1", "_embed": "wp:featuredmedia",
                      "_fields": "date,link,title,excerpt,_links.wp:featuredmedia,_embedded"}
# The photo slot on the page; a listed size must cover it to be asked for.
PHOTO_SLOT = (112, 164)
WIKI_API = {"en": "https://en.wikipedia.org/w/api.php", "zh": "https://zh.wikipedia.org/w/api.php"}
CREW_ROLES = {"commander": "指令长", "pilot": "驾驶员", "payload specialist": "载荷专家",
              "flight engineer": "飞行工程师", "mission specialist": "任务专家", "spaceflight participant": "太空游客"}
CHINESE_DIGITS = "零一二三四五六七八九"
IMAGE_HOSTS = {"encrypted-tbn0.gstatic.com", "encrypted-tbn1.gstatic.com", "encrypted-tbn2.gstatic.com",
               "encrypted-tbn3.gstatic.com", "upload.wikimedia.org", "thumb.wikimedia.org", "mars.nasa.gov",
               "assets.science.nasa.gov",
               "is1-ssl.mzstatic.com", "is2-ssl.mzstatic.com", "is3-ssl.mzstatic.com", "is4-ssl.mzstatic.com",
               "is5-ssl.mzstatic.com"}
_LIMITS = ImageLimits(max_bytes=4 * 1024 * 1024, max_width=4096, max_height=4096, max_pixels=4096 * 4096)


def local_now(now=None):
    value = now or datetime.now(PACIFIC)
    return value.astimezone(PACIFIC) if value.tzinfo else value.replace(tzinfo=PACIFIC)


def safe_image_url(value):
    url = str(value or "").strip()
    parts = urlsplit(url)
    return url if parts.scheme == "https" and parts.hostname in IMAGE_HOSTS else None


def _text(method, url, context, *, max_bytes=512 * 1024, params=None):
    context.raise_if_cancelled()
    response = get_http_client().request_text(method, url, context=context, timeout=REQUEST_TIMEOUT,
                                              max_bytes=max_bytes, params=params,
                                              headers={"User-Agent": USER_AGENT})
    context.raise_if_cancelled()
    return response.data


def _json(url, context, *, max_bytes=512 * 1024, params=None, timeout=REQUEST_TIMEOUT):
    context.raise_if_cancelled()
    response = get_http_client().request_json("GET", url, context=context, timeout=timeout,
                                              max_bytes=max_bytes, params=params,
                                              headers={"User-Agent": USER_AGENT})
    context.raise_if_cancelled()
    return response.data


def _bytes(url, context, *, max_bytes=2 * 1024 * 1024):
    context.raise_if_cancelled()
    response = get_http_client().request_bytes("GET", url, context=context, timeout=REQUEST_TIMEOUT,
                                               max_bytes=max_bytes, headers={"User-Agent": USER_AGENT})
    context.raise_if_cancelled()
    return response


def encode_jpeg(image, quality=86):
    out = io.BytesIO()
    image.convert("RGB").save(out, format="JPEG", quality=quality)
    return base64.b64encode(out.getvalue()).decode("ascii")


def decode_image(value):
    """A picture kept in a feed's data, or None."""
    try:
        with safe_open_base64_image(value or "", limits=_LIMITS) as source:
            return source.convert("RGB")
    except TaskCancelled:
        raise
    except Exception:
        return None


# --- California's grid (CAISO Today's Outlook) ---------------------------------------------------

def _rows(text):
    return [row for row in csv.DictReader(io.StringIO(str(text or "").lstrip("﻿"))) if row.get("Time")]


def _number(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def parse_grid(fuel_text, demand_text):
    """Today's supply in GRID_STEP_MINUTES steps by group (MW), the newest reading, the share from
    renewables, and the demand so far with the day-ahead forecast for the whole day."""
    series, latest = [], None
    for row in _rows(fuel_text):
        values = {column: _number(row.get(column)) for column in row if column != "Time"}
        if all(value is None for value in values.values()):
            continue
        groups = {name: sum(max(0.0, values.get(column) or 0.0) for column in columns)
                  for name, columns in FUEL_GROUPS}
        point = {"time": row["Time"][:5], **{name: round(value) for name, value in groups.items()}}
        latest = (point, values)
        hour, minute = (int(part) for part in point["time"].split(":"))
        if minute % GRID_STEP_MINUTES == 0:
            series.append(point)
    if latest is None:
        return {}
    point, values = latest
    if series[-1:] != [point]:
        series.append(point)
    supply = sum(value for name, value in point.items() if name != "time")
    renewables = sum(max(0.0, values.get(column) or 0.0) for column in RENEWABLE_COLUMNS)
    demand, forecast = [], []
    for row in _rows(demand_text):
        hour, minute = (int(part) for part in row["Time"][:5].split(":"))
        if minute % GRID_STEP_MINUTES:
            continue
        ahead, current = _number(row.get("Day ahead forecast")), _number(row.get("Current demand"))
        if ahead is not None:
            forecast.append({"time": row["Time"][:5], "mw": round(ahead)})
        if current is not None:
            demand.append({"time": row["Time"][:5], "mw": round(current)})
    peak = max(forecast, key=lambda item: item["mw"]) if forecast else None
    return {"series": series, "now": point, "supply_mw": round(supply),
            "renewable_share": renewables / supply if supply else 0.0,
            "demand": demand, "forecast": forecast, "peak": peak}


def fetch_grid(context):
    return parse_grid(_text("GET", CAISO_FUEL_URL, context, max_bytes=128 * 1024),
                      _text("GET", CAISO_DEMAND_URL, context, max_bytes=128 * 1024))


def valid_grid(data):
    return isinstance(data, dict) and bool(data.get("series")) and isinstance(data.get("now"), dict)


def _finite(value):
    number = _number(value)
    return number if number is not None and math.isfinite(number) else None


def parse_grid_stats(raw):
    """CAISO's summary: {"status", "status_zh", "severity", "renewables_percent", "co2_intensity" (t/MWh),
    "co2_tph", "batteries_mw" (negative while charging), "time"}; {} without a status or intensity."""
    if not isinstance(raw, dict):
        return {}
    statuses = raw.get("gridstatus")
    statuses = statuses if isinstance(statuses, list) else [statuses]
    status = next((str(item).strip() for item in statuses if isinstance(item, str) and item.strip()), "")
    name, severity = GRID_STATUS.get(status.lower(), (status, "alert")) if status else ("", "")
    intensity = _finite(raw.get("currentCo2intensity"))
    share = _finite(raw.get("renewablesPercent"))
    slot = re.search(r"(\d{1,2}:\d{2})\s*$", str(raw.get("slotDate") or ""))
    data = {
        "status": status, "status_zh": name, "severity": severity,
        "renewables_percent": share if share is not None and 0 <= share <= 100 else None,
        "co2_intensity": round(intensity, 3) if intensity is not None and 0 <= intensity < 5 else None,
        "co2_tph": _finite(raw.get("currentCo2")),
        "batteries_mw": _finite(raw.get("currentBatteries")),
        "time": slot.group(1) if slot else "",
    }
    return data if data["status"] or data["co2_intensity"] is not None else {}


def fetch_grid_stats(context):
    return parse_grid_stats(_json(CAISO_STATS_URL, context, max_bytes=64 * 1024))


def valid_grid_stats(data):
    return isinstance(data, dict) and (bool(data.get("status")) or data.get("co2_intensity") is not None)


# --- The sky over the Bay --------------------------------------------------------------------------

def _mercator(lat):
    return math.degrees(math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)))


def sky_position(lat, lon):
    """Where a place falls on the page's satellite crop, in GOES_SIZE pixels (home is its centre)."""
    x = GOES_SPAN[0] / 2 + (lon - HOME[1]) * GOES_PX_PER_DEGREE
    y = GOES_SPAN[1] / 2 - (_mercator(lat) - _mercator(HOME[0])) * GOES_PX_PER_DEGREE
    return x * GOES_SIZE[0] / GOES_SPAN[0], y * GOES_SIZE[1] / GOES_SPAN[1]


def sky_pixels(km):
    """A distance on the ground as pixels across the page's satellite crop."""
    km_per_degree = 111.32 * math.cos(math.radians(HOME[0]))
    return km / km_per_degree * GOES_PX_PER_DEGREE * GOES_SIZE[0] / GOES_SPAN[0]


def cut_goes(image):
    """The crop round home of the sector image at GOES_SIZE, and home's position in it."""
    left, top = GOES_HOME[0] - GOES_SPAN[0] // 2, GOES_HOME[1] - GOES_SPAN[1] // 2
    # Cut before converting: the sector image is 2400 px square, the crop a fraction of it.
    crop = image.crop((left, top, left + GOES_SPAN[0], top + GOES_SPAN[1])).convert("RGB")
    home = sky_position(*HOME)
    return crop.resize(GOES_SIZE, Image.Resampling.LANCZOS), (round(home[0]), round(home[1]))


def _check_goes_time(taken, now):
    if taken.tzinfo is None or not -timedelta(minutes=5) <= now - taken <= timedelta(minutes=30):
        raise ValueError("GOES image is outside the current observation window")


def _infrared_time(metadata, now):
    # Read the specific GOES layer only. GeoServer also lists unrelated mosaics.
    xml = metadata.decode("utf-8")
    if "<!ENTITY" in xml or "\x00" in xml:
        raise ValueError("unexpected nowCOAST capabilities document")
    root = ElementTree.fromstring(xml)
    for layer in root.iter("Layer"):
        if layer.findtext("Name") == _IR_LAYER:
            times = layer.find("Extent[@name='time']")
            if times is not None:
                taken = datetime.fromisoformat(times.get("default", ""))
                _check_goes_time(taken, now)
                return taken.astimezone(timezone.utc)
    raise ValueError("nowCOAST listed no GOES observation time")


def _infrared_crop(tile):
    # Use the same Mercator scale and field of view as sky_position / cut_goes,
    # so all existing city labels and the rain ring keep their coordinates.
    west, south, east, north = _IR_REGION
    per_degree = math.pi * 6378137 / 180
    sx = tile.width * per_degree / (east - west)
    sy = tile.height * per_degree / (north - south)
    x = (HOME[1] - west / per_degree) * sx
    y = (north / per_degree - _mercator(HOME[0])) * sy
    dx = GOES_SPAN[0] * sx / (2 * GOES_PX_PER_DEGREE)
    dy = GOES_SPAN[1] * sy / (2 * GOES_PX_PER_DEGREE)
    with tile.convert("RGBA") as rgba:
        region = rgba.resize(GOES_SIZE, Image.Resampling.LANCZOS, box=(x - dx, y - dy, x + dx, y + dy))
    with region, region.convert("L") as gray:
        if region.getextrema()[3][0] < 250 or gray.getextrema()[0] == gray.getextrema()[1]:
            raise ValueError("nowCOAST returned an incomplete infrared image")
        return ImageOps.autocontrast(gray)


def _goes_infrared(context, now):
    def request(params, limit):
        context.raise_if_cancelled()
        response = get_http_client().request_bytes(
            "GET", _NOWCOAST, params={**_WMS, **params}, headers={"User-Agent": USER_AGENT},
            context=context, timeout=(2, 4), max_bytes=limit, allow_redirects=False,
        )
        context.raise_if_cancelled()
        return response.data

    taken = _infrared_time(request({"REQUEST": "GetCapabilities"}, 160 * 1024), now)
    raw = request({
        "REQUEST": "GetMap", "LAYERS": _IR_LAYER, "STYLES": "", "SRS": "EPSG:3857",
        "BBOX": ",".join(map(str, _IR_REGION)), "WIDTH": _IR_SIZE[0], "HEIGHT": _IR_SIZE[1],
        "FORMAT": "image/png", "TRANSPARENT": "TRUE", "TIME": taken.isoformat().replace("+00:00", "Z"),
    }, _IR_LIMITS.max_bytes)
    with safe_image_view(raw, limits=_IR_LIMITS) as tile:
        if tile.size != _IR_SIZE:
            raise ValueError("wrong dimensions for nowCOAST image")
        with _infrared_crop(tile) as crop:
            return {"image": encode_jpeg(crop), "home": list(map(round, sky_position(*HOME))),
                    "taken_at": taken.isoformat(), "product": "infrared"}


def _goes_geocolor(context, now):
    with create_single_attempt_http_client() as client:
        response = client.request_bytes(
            "GET", GOES_URL, context=context, timeout=(3, 6), max_bytes=_GOES_LIMITS.max_bytes,
            headers={"User-Agent": USER_AGENT}, allow_redirects=False,
        )
    context.raise_if_cancelled()
    stamp = response.headers.get("Last-Modified") or response.headers.get("last-modified") or ""
    taken = datetime.strptime(stamp, "%a, %d %b %Y %H:%M:%S GMT").replace(tzinfo=timezone.utc)
    _check_goes_time(taken, now)
    with safe_image_view(response.data, limits=_GOES_LIMITS) as image:
        if image.size != (2400, 2400):
            raise ValueError("wrong dimensions for GOES GeoColor sector")
        crop, home = cut_goes(image)
    with crop:
        return {"image": encode_jpeg(crop), "home": list(home), "taken_at": taken.isoformat()}


def fetch_goes(context, *, now=None):
    now = now or datetime.now(timezone.utc)
    primary = primary_source_context(context, reserve_seconds=5)
    try:
        product = _goes_geocolor(primary, now)
    except (TaskDeadlineExceeded, HttpClientError, ValueError, OSError) as exc:
        # Only the primary may have exhausted its slice. Cancellation and the
        # overall feed deadline still abort both requests.
        context.raise_if_cancelled()
        if context.remaining_seconds() < 4:
            raise
        reason = f"HTTP {exc.status}" if isinstance(exc, HttpStatusError) else type(exc).__name__
        logger.info("GOES GeoColor unavailable (%s), trying NOAA nowCOAST infrared", reason)
        product = _goes_infrared(context, now)
    context.raise_if_cancelled()
    return product


def valid_goes(data):
    return isinstance(data, dict) and bool(data.get("image"))


def tile_position(lat, lon, zoom):
    """(tile x, tile y, pixel x, pixel y) of a point in a 256 px Web Mercator tile."""
    scale = 2 ** zoom
    x = (lon + 180) / 360 * scale
    lat_rad = math.radians(lat)
    y = (1 - math.log(math.tan(lat_rad) + 1 / math.cos(lat_rad)) / math.pi) / 2 * scale
    return int(x), int(y), int((x % 1) * 256), int((y % 1) * 256)


def rain_coverage(tile, pixel, radius_px):
    """The share of the disc round ``pixel`` that the radar paints (any echo at all)."""
    alpha = tile.convert("RGBA").getchannel("A")
    cx, cy = pixel
    inside = painted = 0
    for y in range(max(0, cy - radius_px), min(alpha.height, cy + radius_px + 1)):
        for x in range(max(0, cx - radius_px), min(alpha.width, cx + radius_px + 1)):
            if (x - cx) ** 2 + (y - cy) ** 2 <= radius_px ** 2:
                inside += 1
                painted += alpha.getpixel((x, y)) > 40
    return painted / inside if inside else 0.0


def fetch_rain(context):
    maps = _json(RAINVIEWER_URL, context, max_bytes=64 * 1024)
    frames = ((maps or {}).get("radar") or {}).get("past") or []
    if not frames:
        raise ValueError("RainViewer listed no radar frame")
    frame = frames[-1]
    tile_x, tile_y, pixel_x, pixel_y = tile_position(HOME[0], HOME[1], RAIN_ZOOM)
    url = f"{maps['host']}{frame['path']}/256/{RAIN_ZOOM}/{tile_x}/{tile_y}/2/1_1.png"
    tile = safe_open_image(io.BytesIO(_bytes(url, context, max_bytes=256 * 1024).data), limits=_LIMITS)
    km_per_px = 40075 * math.cos(math.radians(HOME[0])) / (256 * 2 ** RAIN_ZOOM)
    coverage = rain_coverage(tile, (pixel_x, pixel_y), max(2, round(RAIN_RADIUS_KM / km_per_px)))
    return {"coverage": round(coverage, 3), "time": int(frame.get("time") or 0)}


def valid_rain(data):
    return isinstance(data, dict) and "coverage" in data


def pick_epic(items):
    """The day's EPIC image facing the Americas (its centroid nearest EPIC_LONGITUDE)."""
    rows = [item for item in items or [] if isinstance(item, dict) and item.get("image")]
    if not rows:
        return None
    return min(rows, key=lambda item: abs(((item.get("centroid_coordinates") or {}).get("lon", 0) - EPIC_LONGITUDE
                                           + 180) % 360 - 180))


def fetch_epic(context):
    item = pick_epic(_json(EPIC_URL, context, max_bytes=256 * 1024))
    if item is None:
        raise ValueError("EPIC listed no image")
    taken = datetime.strptime(item["date"], "%Y-%m-%d %H:%M:%S")
    response = _bytes(EPIC_THUMB.format(date=taken, image=item["image"]), context, max_bytes=512 * 1024)
    image = safe_open_image(io.BytesIO(response.data), limits=_LIMITS).convert("RGB")
    image.thumbnail((140, 140), Image.Resampling.LANCZOS)
    return {"image": encode_jpeg(image), "date": taken.strftime("%Y-%m-%d")}


def valid_epic(data):
    return isinstance(data, dict) and bool(data.get("image"))


def himawari_lit(moment):
    """The share of Himawari's disc in daylight at ``moment`` (0 to 1): the Sun's angle from the
    point under the satellite, on the equator at HIMAWARI_LONGITUDE."""
    lat, lon = subsolar_point(moment)
    cosine = math.cos(math.radians(lat)) * math.cos(math.radians(lon - HIMAWARI_LONGITUDE))
    return (1 + cosine) / 2


def himawari_shown(data, now):
    """Whether the kept Himawari disc is recent and lit enough to stand for the Earth now."""
    try:
        taken = datetime.fromisoformat(str((data or {}).get("taken_at")))
    except (TypeError, ValueError):
        return False
    if taken.tzinfo is None or not (data or {}).get("image"):
        return False
    return timedelta(minutes=-10) <= now - taken <= HIMAWARI_MAX_AGE and himawari_lit(taken) >= HIMAWARI_MIN_LIT


def fetch_himawari(context):
    latest = _json(HIMAWARI_LATEST_URL, context, max_bytes=4 * 1024)
    taken = datetime.strptime(str((latest or {}).get("date")), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    response = _bytes(HIMAWARI_IMAGE.format(taken=taken), context, max_bytes=1024 * 1024)
    image = safe_open_image(io.BytesIO(response.data), limits=_LIMITS).convert("RGB")
    if image.width != image.height:
        raise ValueError("Himawari's picture is not one whole disc")
    image.thumbnail((140, 140), Image.Resampling.LANCZOS)
    return {"image": encode_jpeg(image), "taken_at": taken.isoformat()}


def valid_himawari(data):
    return isinstance(data, dict) and bool(data.get("image")) and bool(data.get("taken_at"))


# --- What America is searching -------------------------------------------------------------------

def traffic_number(text):
    """'100000+' -> 100000; '2,000+' -> 2000 (0 when unreadable)."""
    digits = re.sub(r"[^\d]", "", str(text or ""))
    return int(digits) if digits else 0


def parse_trends(xml_text, limit=8):
    """[{title, traffic, picture, news, source, source_url}] of Google Trends' daily RSS, the most searched
    first (the feed lists them newest first), each with its leading headline and outlet."""
    root = ElementTree.fromstring(xml_text)
    items = []
    for item in root.iter("item"):
        title = unescape((item.findtext("title") or "").strip())
        if not title:
            continue
        news = item.find("ht:news_item", TRENDS_NS)

        def field(name, news=news):
            return unescape((news.findtext(name, "", TRENDS_NS) if news is not None else "") or "").strip()

        items.append({"title": title, "traffic": traffic_number(item.findtext("ht:approx_traffic", "", TRENDS_NS)),
                      "picture": (item.findtext("ht:picture", "", TRENDS_NS) or "").strip(),
                      "news": field("ht:news_item_title"), "source": field("ht:news_item_source"),
                      "source_url": field("ht:news_item_url")})
    items.sort(key=lambda item: -item["traffic"])
    return items[:limit]


def fetch_trends(context):
    return {"items": parse_trends(_text("GET", TRENDS_URL, context, max_bytes=256 * 1024))}


def valid_trends(data):
    return isinstance(data, dict) and bool(data.get("items"))


def parse_most_read(feed, limit=5):
    """[{title, views, description, thumbnail}] of a featured feed's most-read articles, skipping
    Wikipedia's own pages (the Main Page, Special: pages)."""
    articles = ((feed or {}).get("mostread") or {}).get("articles") or []
    rows = []
    for article in articles:
        title = str(article.get("normalizedtitle") or article.get("title") or "")
        if not title or ":" in str(article.get("title") or "") or title == "Main Page" or title.startswith("Deaths in"):
            continue
        rows.append({"title": title, "views": int(article.get("views") or 0),
                     "description": str(article.get("description") or ""),
                     "thumbnail": str((article.get("thumbnail") or {}).get("source") or "")})
        if len(rows) >= limit:
            break
    return {"date": str(((feed or {}).get("mostread") or {}).get("date") or "")[:10], "articles": rows}


def wiki_feed_day(now, days_back=0):
    return f"{now - timedelta(days=days_back):%Y-%m-%d}"


def wiki_is_todays(data, now):
    """Whether a kept most-read reading came from today's feed: nothing newer is published today."""
    return valid_wiki(data) and data.get("feed_day") == wiki_feed_day(now)


def fetch_wiki(now, context, kept=None):
    """The most-read list from the newest daily feed that has one, with the feed's day
    (``feed_day``). The block appears a day or so late, and not in every day's feed. ``kept`` is
    the reading already in hand: only the days after its feed are asked for, and it is returned
    as it is when none of them has a list yet."""
    held = kept.get("feed_day") if valid_wiki(kept) else None
    for days in (0, 1, 2, 3):
        day = wiki_feed_day(now, days)
        if held == day:
            return kept
        feed = _json(WIKI_FEED_URL.format(date=now - timedelta(days=days)), context, max_bytes=1024 * 1024)
        parsed = parse_most_read(feed)
        if parsed["articles"]:
            return {**parsed, "feed_day": day}
    raise ValueError("Wikipedia listed no most-read articles")


def valid_wiki(data):
    return isinstance(data, dict) and bool(data.get("articles"))


def parse_apple(feed):
    results = (((feed or {}).get("feed") or {}).get("results")) or []
    return {"songs": [{"name": str(row.get("name") or ""), "artist": str(row.get("artistName") or ""),
                       "artwork": str(row.get("artworkUrl100") or "")} for row in results if row.get("name")][:5]}


def parse_itunes(feed):
    entries = (((feed or {}).get("feed") or {}).get("entry")) or []
    songs = []
    for row in entries if isinstance(entries, list) else []:
        name = ((row or {}).get("im:name") or {}).get("label") if isinstance(row, dict) else None
        if not name:
            continue
        images = row.get("im:image") or []
        artwork = (images[-1] or {}).get("label") if isinstance(images, list) and images else ""
        artist = row.get("im:artist") if isinstance(row.get("im:artist"), dict) else {}
        songs.append({"name": str(name), "artist": str(artist.get("label") or ""), "artwork": str(artwork or "")})
    return {"songs": songs[:5], "chart": "itunes"}


def fetch_apple(context):
    """Apple Music's most played, or the iTunes Store's top songs when Apple's feed is down."""
    try:
        data = parse_apple(_json(APPLE_SONGS_URL, context, max_bytes=128 * 1024, timeout=APPLE_SONGS_TIMEOUT))
        if data["songs"]:
            return {**data, "chart": "apple_music"}
        logger.info("Apple Music chart listed no songs; using the iTunes Store chart")
    except TaskCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - any Apple failure falls through to the iTunes chart.
        logger.info("Apple Music chart unavailable (%s); using the iTunes Store chart", type(exc).__name__)
    return parse_itunes(_json(ITUNES_SONGS_URL, context, max_bytes=128 * 1024))


def valid_apple(data):
    return isinstance(data, dict) and bool(data.get("songs"))


# --- Space --------------------------------------------------------------------------------------

def camera_label(instrument):
    instrument = str(instrument or "").upper()
    for key, label in MARS_CAMERA_NAMES.items():
        if key in instrument:
            return label
    return instrument.replace("_", " ").title()


def _dimension(image):
    match = re.fullmatch(r"\(?\s*(\d+)\s*,\s*(\d+)\s*\)?", str((image.get("extended") or {}).get("dimension") or ""))
    return (int(match.group(1)), int(match.group(2))) if match else (0, 0)


def _mast_elevation(image):
    try:
        value = float((image.get("extended") or {}).get("mastEl"))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _sequence(image):
    match = re.search(r"([A-Z]{4}\d{5})_", str(image.get("imageid") or ""))
    return match.group(1) if match else ""


def scenic_rank(image, mosaics=frozenset()):
    """How good a landscape a raw picture is, smaller first, or None for one never shown: the
    colour mast camera, then the navigation and hazard cameras, full frames only. A mast camera
    frame counts when it belongs to a mosaic (a sequence panning across several azimuths, not a
    close-up held on one target), is the colour frame (EBY) rather than its grey companion (ECM),
    and looks near the horizon, the skyline nearest best."""
    instrument = str((image.get("camera") or {}).get("instrument") or "")
    family = next((index for index, prefix in enumerate(MARS_SCENIC) if instrument.startswith(prefix)), None)
    width, _height = _dimension(image)
    if family is None or width < MARS_MIN_WIDTH:
        return None
    mast = MARS_SCENIC[family] in ("MCZ", "NAVCAM")
    elevation = _mast_elevation(image) if mast else None
    off_horizon = elevation is not None and not MARS_HORIZON[0] <= elevation <= MARS_HORIZON[1]
    held = mast and (instrument[:3], _sequence(image)) not in mosaics
    grey = bool(re.search(r"_\d{3}ECM_", str(image.get("imageid") or "")))
    skyline = round(abs(elevation - MARS_SKYLINE), 1) if elevation is not None else 0.0
    return int(off_horizon), int(held), int(grey), family, skyline


def mosaic_sequences(images):
    """{(camera prefix, sequence)} of the mast camera sequences that pan across 3+ azimuths."""
    azimuths = {}
    for image in images:
        try:
            azimuth = round(float((image.get("extended") or {}).get("mastAz")))
        except (TypeError, ValueError):
            continue
        key = (str((image.get("camera") or {}).get("instrument") or "")[:3], _sequence(image))
        azimuths.setdefault(key, set()).add(azimuth)
    return frozenset(key for key, values in azimuths.items() if len(values) >= 3)


def pick_mars(payload):
    """The best landscape of the last few sols (scenic_rank, the newest on a tie), else the newest
    full-size picture from the most scenic camera."""
    images = [image for image in (payload or {}).get("images") or [] if isinstance(image, dict)
              and (image.get("image_files") or {}).get("medium") and image.get("sample_type") == "Full"]
    if not images:
        return None
    latest_sol = max(int(image.get("sol") or 0) for image in images)
    recent = [image for image in images if int(image.get("sol") or 0) >= latest_sol - MARS_RECENT_SOLS]
    mosaics = mosaic_sequences(recent)
    scenic = [(scenic_rank(image, mosaics), image) for image in recent]
    scenic = [(rank, image) for rank, image in scenic if rank is not None]
    if scenic:
        best = min(scenic, key=lambda pair: (pair[0], -int(pair[1].get("sol") or 0)))[1]
    else:
        def rank(image):
            instrument = str((image.get("camera") or {}).get("instrument") or "")
            order = MARS_CAMERAS.index(instrument) if instrument in MARS_CAMERAS else len(MARS_CAMERAS)
            return order, -int(image.get("sol") or 0)

        best = min(recent or images, key=rank)
    instrument = (best.get("camera") or {}).get("instrument")
    files = best["image_files"]
    return {"sol": int(best.get("sol") or 0), "camera": camera_label(instrument),
            "taken_utc": str(best.get("date_taken_utc") or ""),
            "image": files.get("large") if _dimension(best)[0] >= MARS_MIN_WIDTH and files.get("large") else files["medium"]}


def fetch_mars(context):
    payload = _json(MARS_URL, context, max_bytes=2 * 1024 * 1024,
                    params={"feed": "raw_images", "category": "mars2020", "feedtype": "json", "num": 200,
                            "page": 0, "order": "sol desc", "extended": "sample_type::full,"},
                    timeout=MARS_TIMEOUT)
    picked = pick_mars(payload)
    if picked is None:
        raise ValueError("Perseverance listed no picture")
    return {**picked, "photos": mars_album(payload, picked)}


def mars_album(payload, first=None):
    """A small collection of distinct landscape views, with each photo's own facts.

    Keep the established scenic choice first. Exclude stereo/processing duplicates
    at the same mast direction instead of filling the carousel with near copies.
    """
    first = first or pick_mars(payload)
    if first is None:
        return []
    candidates = [row for row in (payload or {}).get("images") or [] if isinstance(row, dict)
                  and row.get("sample_type") == "Full" and (row.get("image_files") or {}).get("medium")
                  and int(row.get("sol") or 0) >= first["sol"] - MARS_RECENT_SOLS]
    mosaics = mosaic_sequences(candidates)
    ranked = sorted(((rank, row) for rank, row in ((scenic_rank(row, mosaics), row) for row in candidates)
                     if rank is not None), key=lambda item: item[0])
    result, seen_views = [first], set()
    for _rank, row in ranked:
        chosen = pick_mars({"images": [row]})
        if chosen and chosen["image"] == first["image"]:
            seen_views.add(_mars_view_key(row))
    for rank, row in ranked:
        if rank[0] or rank[2]:  # no off-horizon or monochrome padding
            continue
        view = _mars_view_key(row)
        chosen = pick_mars({"images": [row]})
        if view in seen_views or not chosen or any(photo["image"] == chosen["image"] for photo in result):
            continue
        if not safe_image_url(chosen["image"]):
            continue
        result.append(chosen)
        seen_views.add(view)
        if len(result) == 3:
            break
    return result


def _mars_view_key(row):
    try:
        direction = round(float((row.get("extended") or {}).get("mastAz")) / 15)
    except (ValueError, TypeError):
        direction = None
    return int(row.get("sol") or 0), _sequence(row), direction


def valid_mars(data):
    return isinstance(data, dict) and bool(data.get("image"))


OCEANS = (("北冰洋", lambda lat, lon: lat > 66), ("南大洋", lambda lat, lon: lat < -55),
          ("印度洋", lambda lat, lon: 20 <= lon <= 120 and lat < 25),
          ("大西洋", lambda lat, lon: -70 <= lon <= 20), ("太平洋", lambda lat, lon: True))


def ocean_name(lat, lon):
    return next(name for name, test in OCEANS if test(lat, lon))


def parse_iss_elements(payload):
    """CelesTrak's element set for the ISS as {epoch, mean_motion (revolutions a day),
    eccentricity, inclination, node, perigee, anomaly (degrees), decay (half the mean motion's
    change a day, as the set gives it)}; ValueError for anything that is not the station's."""
    row = payload[0] if isinstance(payload, list) and payload and isinstance(payload[0], dict) else None
    if row is None or row.get("NORAD_CAT_ID") != ISS_CATALOG_NUMBER:
        raise ValueError("no element set for the ISS")
    epoch = datetime.fromisoformat(str(row.get("EPOCH")))
    elements = {"epoch": (epoch if epoch.tzinfo else epoch.replace(tzinfo=timezone.utc)).isoformat()}
    for name, (field, low, high) in ISS_ELEMENT_FIELDS.items():
        value = row.get(field)
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"ISS element out of range: {field}")
        elements[name] = float(value)
    return elements


def fetch_iss_elements(context):
    return parse_iss_elements(_json(ISS_ELEMENTS_URL, context, max_bytes=16 * 1024, params=ISS_ELEMENTS_PARAMS))


def valid_iss_elements(data):
    try:
        datetime.fromisoformat(str(data["epoch"]))
        return all(math.isfinite(float(data[name])) for name in ISS_ELEMENT_FIELDS)
    except (KeyError, TypeError, ValueError):
        return False


def iss_position(elements, now):
    """Where the ISS is at ``now`` from its elements: {lat, lon, altitude (km), velocity (km/h),
    daylight, ascending, time}, as the page draws it. The orbit is carried on from the set's epoch
    with the Earth's oblateness turning its plane and its perigee (the secular J2 terms) and the
    set's own decay; against live trackers that is within 0.2 degrees for a set a day old, a tenth
    of a pixel on the page's map."""
    epoch = datetime.fromisoformat(elements["epoch"])
    minutes = (now - epoch).total_seconds() / 60
    motion = elements["mean_motion"] * 2 * math.pi / 1440  # radians a minute
    eccentricity, inclination = elements["eccentricity"], math.radians(elements["inclination"])
    axis = (EARTH_MU_KM3_S2 / (motion / 60) ** 2) ** (1 / 3)
    drift = 1.5 * EARTH_J2 * (EARTH_EQUATOR_KM / (axis * (1 - eccentricity ** 2))) ** 2 * motion
    node = math.radians(elements["node"]) - drift * math.cos(inclination) * minutes
    perigee = math.radians(elements["perigee"]) + drift * (2 - 2.5 * math.sin(inclination) ** 2) * minutes
    mean = (math.radians(elements["anomaly"]) + motion * minutes
            + 2 * math.pi * elements["decay"] * (minutes / 1440) ** 2)
    eccentric = mean
    for _round in range(6):
        eccentric = mean + eccentricity * math.sin(eccentric)
    true = 2 * math.atan2(math.sqrt(1 + eccentricity) * math.sin(eccentric / 2),
                          math.sqrt(1 - eccentricity) * math.cos(eccentric / 2))
    along = perigee + true  # the angle from the northbound crossing of the equator
    radius = axis * (1 - eccentricity * math.cos(eccentric))
    days = now.timestamp() / 86400 + 2440587.5 - 2451545.0  # since noon UT on 1 January 2000
    greenwich = math.radians((280.46061837 + 360.98564736629 * days) % 360)
    centric = math.asin(math.sin(inclination) * math.sin(along))
    lon = math.degrees(node + math.atan2(math.cos(inclination) * math.sin(along), math.cos(along)) - greenwich)
    # Map latitude (geodetic), and the height above the ellipsoid under the station.
    lat = math.degrees(math.atan(math.tan(centric) / (1 - EARTH_FLATTENING) ** 2))
    lon = (lon + 180) % 360 - 180
    altitude = radius - EARTH_EQUATOR_KM * (1 - EARTH_FLATTENING * math.sin(centric) ** 2)
    speed = math.sqrt(EARTH_MU_KM3_S2 * (2 / radius - 1 / axis))
    return {"lat": lat, "lon": lon, "altitude": altitude, "velocity": speed * 3600,
            "daylight": iss_sunlit(lat, lon, altitude, subsolar_point(now)), "ascending": math.cos(along) > 0,
            "time": now.isoformat()}


def normalize_fireballs(payload):
    """JPL's newest fireballs that have a place: when (UTC), where, and their impact energy (kt)."""
    fields = list((payload or {}).get("fields") or [])
    rows = []
    for values in (payload or {}).get("data") or []:
        row = dict(zip(fields, values))
        try:
            lat = float(row["lat"]) * (-1 if row.get("lat-dir") == "S" else 1)
            lon = float(row["lon"]) * (-1 if row.get("lon-dir") == "W" else 1)
            when = datetime.strptime(str(row["date"]), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except (KeyError, TypeError, ValueError):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        try:
            energy = float(row.get("impact-e"))
        except (TypeError, ValueError):
            energy = None
        rows.append({"time": when.isoformat(), "lat": lat, "lon": lon, "impact_kt": energy})
    return {"fireballs": rows}


def fetch_fireballs(context):
    return normalize_fireballs(_json(FIREBALL_URL, context, max_bytes=32 * 1024, params={"limit": FIREBALLS}))


def valid_fireballs(data):
    return isinstance((data or {}).get("fireballs"), list)


def parse_exoplanets(payload):
    """{count} from the archive's one-row answer; {} for anything else (the count only grows, so
    one below EXOPLANET_FLOOR is a broken answer, not news)."""
    row = payload[0] if isinstance(payload, list) and payload and isinstance(payload[0], dict) else {}
    try:
        count = int(row.get("count(*)"))
    except (TypeError, ValueError):
        return {}
    return {"count": count} if count >= EXOPLANET_FLOOR else {}


def fetch_exoplanets(context):
    return parse_exoplanets(_json(EXOPLANET_URL, context, max_bytes=4 * 1024,
                                  params={"query": EXOPLANET_QUERY, "format": "json"}))


def valid_exoplanets(data):
    return isinstance((data or {}).get("count"), int)


def _julian_centuries(now):
    return (now.timestamp() - 946728000) / 86400 / 36525  # since J2000.0 (2000-01-01 12:00 TT ~ UTC)


def heliocentric(planet, now):
    """A planet's ecliptic position (x, y, z) in AU from its mean orbital elements."""
    base, rate = ORBITS[planet]
    t = _julian_centuries(now)
    a, e, inclination, mean_longitude, perihelion, node = (b + r * t for b, r in zip(base, rate))
    anomaly = math.radians((mean_longitude - perihelion + 180) % 360 - 180)
    eccentric = anomaly
    for _ in range(8):
        eccentric -= (eccentric - e * math.sin(eccentric) - anomaly) / (1 - e * math.cos(eccentric))
    x_orbit, y_orbit = a * (math.cos(eccentric) - e), a * math.sqrt(1 - e * e) * math.sin(eccentric)
    w, o, i = (math.radians(value) for value in (perihelion - node, node, inclination))
    x = ((math.cos(w) * math.cos(o) - math.sin(w) * math.sin(o) * math.cos(i)) * x_orbit
         + (-math.sin(w) * math.cos(o) - math.cos(w) * math.sin(o) * math.cos(i)) * y_orbit)
    y = ((math.cos(w) * math.sin(o) + math.sin(w) * math.cos(o) * math.cos(i)) * x_orbit
         + (-math.sin(w) * math.sin(o) + math.cos(w) * math.cos(o) * math.cos(i)) * y_orbit)
    z = math.sin(w) * math.sin(i) * x_orbit + math.cos(w) * math.sin(i) * y_orbit
    return x, y, z


def mars_distance_km(now):
    """How far Mars is from the Earth now, to within about one per cent."""
    earth, mars = heliocentric("earth", now), heliocentric("mars", now)
    return math.dist(earth, mars) * AU_KM


def subsolar_point(now):
    """(lat, lon) where the Sun is overhead now (declination and equation of time, to ~0.1 deg)."""
    utc = now.astimezone(timezone.utc)
    day = utc.timetuple().tm_yday + (utc.hour + utc.minute / 60) / 24
    angle = 2 * math.pi / 365 * (day - 1)
    declination = (0.006918 - 0.399912 * math.cos(angle) + 0.070257 * math.sin(angle)
                   - 0.006758 * math.cos(2 * angle) + 0.000907 * math.sin(2 * angle)
                   - 0.002697 * math.cos(3 * angle) + 0.00148 * math.sin(3 * angle))
    equation = 229.18 * (0.000075 + 0.001868 * math.cos(angle) - 0.032077 * math.sin(angle)
                         - 0.014615 * math.cos(2 * angle) - 0.040849 * math.sin(2 * angle))
    minutes = utc.hour * 60 + utc.minute + utc.second / 60
    longitude = -(minutes + equation - 720) / 4
    return math.degrees(declination), (longitude + 180) % 360 - 180


def sun_elevation(lat, lon, sun):
    """The Sun's elevation in degrees seen from (lat, lon), given the subsolar point."""
    lat, lon, slat, slon = (math.radians(value) for value in (lat, lon, *sun))
    cosine = math.sin(lat) * math.sin(slat) + math.cos(lat) * math.cos(slat) * math.cos(lon - slon)
    return math.degrees(math.asin(max(-1.0, min(1.0, cosine))))


def iss_sunlit(lat, lon, altitude_km, sun):
    """Whether the ISS is in sunlight: the Sun clears its horizon, lowered by its height."""
    dip = math.degrees(math.acos(EARTH_RADIUS_KM / (EARTH_RADIUS_KM + max(0.0, altitude_km))))
    return sun_elevation(lat, lon, sun) > -dip


def iss_ground_track(lat, lon, ascending, minutes):
    """[(minute, lat, lon)] of the ISS's ground track for a circular orbit through its position now."""
    inclination = math.radians(ISS_INCLINATION)
    ratio = max(-1.0, min(1.0, math.sin(math.radians(lat)) / math.sin(inclination)))
    argument = math.asin(ratio) if ascending else math.pi - math.asin(ratio)

    def from_node(u):
        return math.degrees(math.atan2(math.cos(inclination) * math.sin(u), math.cos(u)))

    node = lon - from_node(argument)
    points = []
    for minute in minutes:
        u = argument + 2 * math.pi * minute / ISS_PERIOD_MIN
        point_lat = math.degrees(math.asin(math.sin(inclination) * math.sin(u)))
        point_lon = (node + from_node(u) - EARTH_DEG_PER_MIN * minute + 180) % 360 - 180
        points.append((minute, point_lat, point_lon))
    return points


def iss_next_switch(iss, now, horizon=100):
    """(minutes, entering_daylight) to the ISS's next sunrise or sunset along its track, or None."""
    sun = subsolar_point(now)
    ascending = iss_ascending(iss)
    altitude = float(iss.get("altitude") or 420)
    lit = iss_sunlit(iss["lat"], iss["lon"], altitude, sun)
    for minute, lat, lon in iss_ground_track(iss["lat"], iss["lon"], ascending, range(1, horizon + 1)):
        moment_sun = subsolar_point(now + timedelta(minutes=minute))
        if iss_sunlit(lat, lon, altitude, moment_sun) != lit:
            return minute, not lit
    return None


def iss_ascending(iss):
    """Whether the ISS is heading north: from its stored flag, else its next track point."""
    if "ascending" in iss:
        return bool(iss["ascending"])
    track = iss.get("track") or []
    later = track[len(track) // 2] if track else None
    return later is None or later[0] >= iss["lat"]


def wiki_thumbnail(url, width=PORTRAIT_WIDTH):
    """A Wikimedia Commons file's thumbnail at ``width`` pixels (other URLs as they are)."""
    parts = urlsplit(str(url or ""))
    match = re.fullmatch(r"/wikipedia/commons/(\w)/(\w\w)/([^/]+\.(?:jpe?g|png))", parts.path, re.IGNORECASE)
    if parts.hostname != "upload.wikimedia.org" or not match:
        return str(url or "")
    first, second, name = match.groups()
    return f"https://upload.wikimedia.org/wikipedia/commons/thumb/{first}/{second}/{name}/{width}px-{name}"


def chinese_number(number):
    """23 -> '二十三' (1 to 99)."""
    tens, ones = divmod(int(number), 10)
    if not tens:
        return CHINESE_DIGITS[ones]
    return (CHINESE_DIGITS[tens] if tens > 1 else "") + "十" + (CHINESE_DIGITS[ones] if ones else "")


def craft_name(craft):
    """'Shenzhou 23' -> '神舟二十三号'; 'Soyuz MS-29' -> '联盟 MS-29'; 'Crew-13 Dragon' -> '龙飞船 Crew-13'."""
    text = " ".join(str(craft or "").split())
    match = re.fullmatch(r"Shenzhou[- ]?(\d{1,2})", text, re.IGNORECASE)
    if match:
        return f"神舟{chinese_number(match.group(1))}号"
    match = re.fullmatch(r"Soyuz\s+(.+)", text, re.IGNORECASE)
    if match:
        return f"联盟 {match.group(1)}"
    match = re.fullmatch(r"(.+?)\s+Dragon", text, re.IGNORECASE)
    if match:
        return f"龙飞船 {match.group(1)}"
    return text.replace("Starliner", "星际客机")[:24]


def wiki_title(url):
    """'https://en.wikipedia.org/wiki/Luke_Delaney_(astronaut)' -> 'Luke Delaney (astronaut)'."""
    parts = urlsplit(str(url or ""))
    if parts.hostname != "en.wikipedia.org" or not parts.path.startswith("/wiki/"):
        return ""
    return unquote(parts.path[len("/wiki/"):]).replace("_", " ")[:100]


def short_chinese_name(title):
    """'张志远 (航天员)' -> '张志远'; '安娜·基金娜' -> '基金娜' (a transliterated name keeps its surname)."""
    name = re.sub(r"\s*[(（].*?[)）]\s*", "", str(title or "")).strip()
    return name.split("·")[-1].strip()[:6] if name else ""


def _page_portrait(page):
    """A Wikipedia page's lead picture as its API gives it (a thumbnail on an allowed host), or ''."""
    return safe_image_url(((page or {}).get("thumbnail") or {}).get("source")) or ""


def add_chinese_names(people, context):
    """Each crew member's Chinese name from Wikipedia: the zh article their English one links to,
    in its simplified title. Best effort: a missing name keeps the English one. The same two
    answers carry each article's lead picture, kept as the person's ``portrait``: the list's own
    picture is a Commons file that is sometimes deleted, and the page then has this one to show."""
    crew = [person for station in people.get("stations") or [] for person in station.get("crew") or []
            if person.get("wiki")]
    if not crew:
        return people
    pages = _json(WIKI_API["en"], context, max_bytes=256 * 1024, params={
        "action": "query", "prop": "langlinks|pageimages", "lllang": "zh", "redirects": 1, "format": "json",
        "formatversion": 2, "piprop": "thumbnail", "pithumbsize": PORTRAIT_WIDTH, "pilimit": 50,
        "titles": "|".join(person["wiki"] for person in crew)})
    query = (pages or {}).get("query") or {}
    renamed = {row.get("from"): row.get("to") for row in (query.get("normalized") or []) + (query.get("redirects") or [])}
    linked = {page.get("title"): ((page.get("langlinks") or [{}])[0]).get("title") for page in query.get("pages") or []}
    portraits = {page.get("title"): _page_portrait(page) for page in query.get("pages") or []}
    zh_titles = {title: linked.get(renamed.get(title, title)) for title in (person["wiki"] for person in crew)}
    wanted = sorted({title for title in zh_titles.values() if title})
    simplified = {}
    if wanted:
        variants = _json(WIKI_API["zh"], context, max_bytes=256 * 1024, params={
            "action": "query", "prop": "info|pageimages", "inprop": "varianttitles", "format": "json",
            "formatversion": 2, "piprop": "thumbnail", "pithumbsize": PORTRAIT_WIDTH, "pilimit": 50,
            "titles": "|".join(wanted)})
        for page in ((variants or {}).get("query") or {}).get("pages") or []:
            simplified[page.get("title")] = (page.get("varianttitles") or {}).get("zh-cn") or page.get("title")
            portraits[page.get("title")] = _page_portrait(page)
    for person in crew:
        title = zh_titles.get(person["wiki"])
        if title:
            person["zh_name"] = short_chinese_name(simplified.get(title, title))
        # The English article's picture first, then the Chinese one's.
        portrait = portraits.get(renamed.get(person["wiki"], person["wiki"])) or portraits.get(title)
        if portrait and portrait != person.get("image"):
            person["portrait"] = portrait
    return people


def _station(person):
    if person.get("iss"):
        return "iss"
    craft = str(person.get("spacecraft") or "")
    return "tiangong" if craft.lower().startswith("shenzhou") else craft


def parse_people(payload):
    """Everyone in orbit by station, Tiangong and the ISS first: {total, stations: [{station,
    launched (the crew's first launch), expedition (the ISS's), crew: [{name, country, commander,
    image}]}]}."""
    stations = {}
    for person in (payload or {}).get("people") or []:
        if not isinstance(person, dict) or not person.get("name"):
            continue
        key = _station(person)
        station = stations.setdefault(key, {"station": key, "launched": 0, "crew": []})
        launched = int(person.get("launched") or 0)
        if launched and (not station["launched"] or launched < station["launched"]):
            station["launched"] = launched
        position = str(person.get("position") or "").strip()
        station["crew"].append({"name": str(person["name"]), "country": str(person.get("flag_code") or "")[:2].lower(),
                                "commander": "commander" in position.lower(),
                                "role": CREW_ROLES.get(position.lower(), position[:16]),
                                "craft": craft_name(person.get("spacecraft")),
                                "wiki": wiki_title(person.get("url")),
                                "image": wiki_thumbnail(person.get("image"))})
    order = {"tiangong": 0, "iss": 1}
    rows = sorted(stations.values(), key=lambda row: (order.get(row["station"], 2), row["station"]))
    for row in rows:
        row["crew"].sort(key=lambda person: not person["commander"])
        if row["station"] == "iss" and str((payload or {}).get("iss_expedition") or "").isdigit():
            row["expedition"] = int(payload["iss_expedition"])
    return {"total": sum(len(row["crew"]) for row in rows), "stations": rows}


def fetch_people(context):
    people = parse_people(_json(PEOPLE_URL, context, max_bytes=128 * 1024))
    try:
        return add_chinese_names(people, context)
    except TaskCancelled:
        raise
    except Exception:
        return people


def valid_people(data):
    return isinstance(data, dict) and bool(data.get("stations"))


# --- NASA Earth Observatory's image of the day ------------------------------------------------

def pick_photo_size(media, slot=PHOTO_SLOT):
    """The address of the smallest listed size of a post's picture that covers ``slot`` (a size's
    width and height bound the picture, which keeps its shape), else the largest listed; the
    original only when no size is listed. '' without an address the page trusts."""
    details = media.get("media_details") if isinstance(media.get("media_details"), dict) else {}
    full = _finite(details.get("width")), _finite(details.get("height"))
    listed = []
    for size in (details.get("sizes") if isinstance(details.get("sizes"), dict) else {}).values():
        if not isinstance(size, dict):
            continue
        url = safe_image_url(size.get("source_url"))
        width, height = _finite(size.get("width")), _finite(size.get("height"))
        if not url or not width or not height:
            continue
        if full[0] and full[1]:
            scale = min(width / full[0], height / full[1], 1.0)
            width, height = full[0] * scale, full[1] * scale
        listed.append((width * height, width >= slot[0] and height >= slot[1], url))
    covering = [size for size in listed if size[1]]
    if covering:
        return min(covering)[2]
    return max(listed)[2] if listed else (safe_image_url(media.get("source_url")) or "")


def parse_earth_photo(payload):
    """{title, date, image} of the newest Earth Observatory post; {} without a title or a picture,
    and for a post from another part of the site (a filter the endpoint stopped honouring must
    not put some other picture under "Earth")."""
    post = payload[0] if isinstance(payload, list) and payload and isinstance(payload[0], dict) else {}
    link = urlsplit(str(post.get("link") or ""))
    if (link.scheme != "https" or link.hostname != "science.nasa.gov"
            or not link.path.startswith("/earth/earth-observatory/")):
        return {}
    title = post.get("title") if isinstance(post.get("title"), dict) else {}
    title = " ".join(re.sub(r"<[^>]+>", "", unescape(str(title.get("rendered") or ""))).split())
    embedded = post.get("_embedded") if isinstance(post.get("_embedded"), dict) else {}
    media = embedded.get("wp:featuredmedia") or []
    media = media[0] if isinstance(media, list) and media and isinstance(media[0], dict) else {}
    image = pick_photo_size(media)
    if not title or not image:
        return {}
    return {"title": title[:120], "date": str(post.get("date") or "")[:10], "image": image}


def fetch_earth_photo(context):
    return parse_earth_photo(_json(EARTH_PHOTO_URL, context, max_bytes=128 * 1024, params=EARTH_PHOTO_PARAMS))


def valid_earth_photo(data):
    return isinstance(data, dict) and bool(data.get("image")) and bool(data.get("title"))
