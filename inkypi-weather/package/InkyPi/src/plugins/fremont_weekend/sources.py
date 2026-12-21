"""Public East Bay feeds. Keep just the fields on this page, never whole provider responses."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from html import unescape
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, SoupStrainer

from utils.http_client import get_http_client

PACIFIC = ZoneInfo("America/Los_Angeles")
LIBRARY = "https://aclibrary.bibliocommons.com/v2/events?locations=FRM"
MARKET = "https://www.pcfma.org/market/irvington-farmers-market"
PARKS = "https://www.ebparks.org"
WEATHER = ("https://api.open-meteo.com/v1/forecast?latitude=37.548&longitude=-121.9886"
           "&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunset"
           "&timezone=America%2FLos_Angeles&forecast_days=7&past_days=2")
AGENT = "InkyPi FremontWeekend/1.0 (personal e-paper guide)"
PICTURE_HOSTS = {"aclibrary.bibliocommons.com": "/events/uploads/images/",
                 "www.ebparks.org": "/sites/default/files/", "www.pcfma.org": "/sites/default/files/"}
WEEKDAYS = "一二三四五六日"


def local_now():
    return datetime.now(PACIFIC)


def friday(now):
    return now.date() + timedelta(days=4 - now.weekday())


def _clean(s, n=90):
    return " ".join(unescape(str(s or "")).split())[:n]


def _text(node, n=90):
    return _clean(node.get_text(" ", strip=True), n) if node else ""


def safe_image(url):
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    if (parts.scheme == "https" and parts.netloc in PICTURE_HOSTS and not parts.fragment
            and parts.path.startswith(PICTURE_HOSTS[parts.netloc]) and len(url) <= 500):
        return url
    return None


def fetch(url, parse, size, context):
    response = get_http_client().request_text("GET", url, headers={"User-Agent": AGENT}, context=context,
                                               max_bytes=size, timeout=(3, 8))
    return parse(response.data)


def local_stamp(value):
    stamp = datetime.fromisoformat(value)
    return stamp.astimezone(PACIFIC).replace(tzinfo=None) if stamp.tzinfo else stamp


def _hours_by_date(location, entities):
    regular = {r["timeRef"]: [r.get("openTime"), r.get("closeTime")]
               for r in location.get("hours", []) if "timeRef" in r}
    specials = []
    for key in location.get("specialHoursIds", []):
        row = (entities.get("specialHours") or {}).get(key) or {}
        if row.get("startDate") and row.get("endDate"):
            specials.append([row["startDate"], row["endDate"], row.get("openTime"), row.get("closeTime")])
    return {"regular": regular, "specials": specials[:64]}


def library_hours(data, day):
    key = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[day.weekday()]
    opened, closed = data.get("regular", {}).get(key, (None, None))
    for start, end, first, last in data.get("specials", []):
        if start <= day.isoformat() <= end:
            if not first and not last:
                return "闭馆"
            opened, closed = first or opened, last or closed
    if not (opened and closed):
        return ""
    return opened.lstrip("T") + "–" + closed.lstrip("T")


def library(page):
    """BiblioCommons publishes its chronologically sorted, branch-specific results in the HTML.
    Its separate gateway may ignore the branch and send months-away events first.
    """
    match = re.search(r'<script\b[^>]*type="application/json"[^>]*>(.*?)</script>', page, re.S)
    entities = json.loads(match[1])["entities"] if match else {}
    if not isinstance(entities.get("events"), dict):
        raise ValueError("missing event catalog")
    location = (entities.get("locations") or {}).get("FRM") or {}
    address = location.get("address") or {}
    rows = []
    for item in entities["events"].values():
        d = item.get("definition") or {}
        if d.get("branchLocationId") != "FRM" or d.get("isCancelled") or not _clean(d.get("title")):
            continue
        try:
            start, end = local_stamp(d.get("start")), local_stamp(d.get("end"))
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        img = (entities.get("images") or {}).get(d.get("featuredImageId")) or {}
        sizes = {pic.get("key"): pic for pic in img.get("sizes", [])}
        full = sizes.get("full", {})
        if max(full.get("width", 0), full.get("height", 0)) > 2048:
            img = sizes.get("thumbnail", img)
        audience = entities.get("eventAudiences") or {}
        registration = d.get("registrationInfo") or {}
        rows.append({"title": _clean(d["title"]), "start": start.isoformat(), "end": end.isoformat(),
                     "room": _clean(d.get("locationDetails"), 56),
                     "audiences": [_clean((audience.get(i) or {}).get("name"), 30)
                                   for i in (d.get("audienceIds") or [])[:6]],
                     "registration": ("已满" if registration.get("isFull") else "报名截止"
                                      if item.get("registrationClosed") else "需报名"
                                      if registration.get("enabledMethods") else ""),
                     "image": safe_image(img.get("url"))})
    return {**_hours_by_date(location, entities),
            "address": _clean(f"{address.get('number', '')} {address.get('street', '')}"),
            "events": sorted(rows, key=lambda r: (r["start"], r["title"]))[:32]}


def agenda(data, now):
    """Use remaining weekend events first, then explicitly dated later listings."""
    start = max(now.replace(tzinfo=None), datetime.combine(friday(now), datetime.min.time()))
    return [row for row in data.get("events", []) if local_stamp(row["end"]) > start][:4]


def _hours(value):
    times = re.findall(r"(\d{1,2})(?::(\d{2}))?\s*([ap])m", value.lower())
    if len(times) != 2:
        return ""
    return "–".join(f"{int(h) % 12 + (12 if part == 'p' else 0):02d}:{m or '00'}" for h, m, part in times)


def market(page):
    soup = BeautifulSoup(page, "html.parser", parse_only=SoupStrainer(["img", "span", "h2", "h3", "div"]))
    days = soup.select_one(".market__top__right .paragraph--type--market-days")
    if not days or "Sundays" not in _text(days):
        raise ValueError("Irvington regular Sunday schedule unavailable")
    hours = _hours(_text(days.select_one(".field--name-field-open-time")))
    if not hours:
        raise ValueError("missing market time")
    photo = soup.find("img", alt="Irvington")
    return {"hours": hours, "address": _text(soup.select_one("#address")).split(",")[0],
            "highlight": _text(soup.select_one('h3 a[href^="/produce/"]')),
            "image": safe_image(urljoin(MARKET, photo.get("src", ""))) if photo else None}


def park(page, name):
    soup = BeautifulSoup(page, "html.parser")
    section = soup.select_one(".field--hours")
    if not section:
        raise ValueError("missing park schedule")
    hours = list(section.stripped_strings)
    if name == "mission":
        label = next((row for row in hours if "year-round" in row), "")
        schedule = [_hours(label)] if "Ohlone College Entrance" in hours else []
    else:
        schedule = [row for row in hours if re.match(r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", row)]
    if not schedule or not schedule[0]:
        raise ValueError("unknown entrance hours")
    picture = soup.select_one('img[src*="short_hero"]')
    address = _text(soup.select_one(".field--address p")).split(",")[0].removeprefix("Ohlone Entrance: ")
    if name == "mission":
        fee = re.search(r"college charges a (\$\d+) parking fee", page, re.I)
        note = "往返约 5 小时" if "five hours are required to reach the summit and return" in page else ""
    else:
        fee = re.search(r"(\$\d+) per vehicle", _text(soup.select_one(".field--fees")))
        note = "湿地与草坡" if "marshland and rolling grassland" in page else ""
    return {"address": address, "schedule": schedule[:16], "parking": fee[1] if fee else "", "note": note,
            "image": safe_image(urljoin(PARKS, picture.get("src", ""))) if picture else None}


def gate_hours(schedule, day):
    """Evaluate the Coyote Hills gate (not visitor center) schedule on the intended visit day."""
    months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    stamp = day.month, day.day
    for row in schedule:
        interval, _, times = row.partition(":")
        dates = re.fullmatch(r"([A-Za-z.]+)\s*(\d+)?(?:\s*[-–]\s*([A-Za-z.]+)?\s*(\d+)?)?", interval.strip())
        if not dates:
            continue
        try:
            start = months.index(dates[1][:3]) + 1, int(dates[2] or 1)
            end = months.index((dates[3] or dates[1])[:3]) + 1, int(dates[4] or 31)
        except ValueError:
            continue
        if start <= stamp <= end or (end < start and (stamp >= start or stamp <= end)):
            return _hours(times)
    return ""


def alerts(page):
    soup = BeautifulSoup(page, "html.parser", parse_only=SoupStrainer("table"))
    entries = [tr.find_all("td") for tr in soup.select("tr")]
    if not any(len(row) >= 3 for row in entries):
        raise ValueError("missing EBRPD notices")
    notices = []
    for row in entries:
        if len(row) < 3:
            continue
        places = _text(row[1], 500)
        place = next((key for key in ("Mission Peak", "Coyote Hills", "Alameda Creek", "Ardenwood", "Quarry Lakes")
                      if key in places), None)
        if place:
            status = _text(row[0]).removesuffix(" Posted")
            note = _text(row[2].select_one("b, strong") or row[2])
            if "blue-green algae" in _text(row[2], 400).lower():
                note = note.split(" Water Quality")[0] + " 蓝绿藻提示"
            status = {"Trail Closure": "步道关闭", "Area Closure": "区域关闭", "Caution Advisory": "注意",
                      "Other": "公告"}.get(status, status)
            priority = (place not in ("Coyote Hills", "Mission Peak"), "关闭" not in status, status == "公告")
            notices.append((priority, f"{place} · {status} · {note}"))
    return {"notices": [note for _, note in sorted(notices)[:10]]}


def weather(page):
    daily = json.loads(page)["daily"]
    days = {}
    for index, key in enumerate(daily["time"][:10]):
        try:
            day = date.fromisoformat(key)
            low, high, code, rain = (round(daily[name][index]) for name in (
                "temperature_2m_min", "temperature_2m_max", "weather_code", "precipitation_probability_max"))
            sunset = datetime.fromisoformat(daily["sunset"][index]).strftime("%H:%M")
        except (TypeError, ValueError, KeyError, IndexError, OverflowError):
            continue
        if 0 <= rain <= 100 and low <= high and 0 <= code <= 99:
            days[day.isoformat()] = {"lo": low, "hi": high, "code": code, "rain": rain, "sunset": sunset}
    if not days:
        raise ValueError("empty forecast")
    return {"days": days}
