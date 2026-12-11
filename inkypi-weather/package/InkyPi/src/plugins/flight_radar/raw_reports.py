"""Raw METAR and TAF reports, as the NWS publishes them one small text file per station, read into
the same values the airport board takes from aviationweather.gov's JSON. It is the board's second
source, asked only when the first fails.

A station file is a timestamp line ("2026/12/10 19:53", UTC) and then the report, a TAF over
several lines. What a report leaves out stays None or "" here, so the board shows its own "no data"
state for it rather than a guess.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

NWS_METAR_URL = "https://tgftp.nws.noaa.gov/data/observations/metar/stations/{icao}.TXT"
NWS_TAF_URL = "https://tgftp.nws.noaa.gov/data/forecasts/taf/stations/{icao}.TXT"
RAW_REPORT_MAX_BYTES = 8 * 1024
KT_PER_MPS = 1.943844
KT_PER_KMH = 0.539957

_STAMP_LINE = re.compile(r"^\s*(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2})\s*$")
_WIND = re.compile(r"^(\d{3}|VRB|///)(\d{2,3}|//)(?:G(\d{2,3}))?(KT|MPS|KMH)$")
_VISIBILITY = re.compile(r"^([MP])?(?:(\d{1,2})|(\d{1,2})/(\d{1,2}))SM$")
_WHOLE_MILES = re.compile(r"^\d{1,2}$")
_FRACTION_MILES = re.compile(r"^\d{1,2}/\d{1,2}SM$")
_CLOUD = re.compile(r"^(FEW|SCT|BKN|OVC|VV)(\d{3}|///)(?:CB|TCU|///)?$")
_CLEAR_SKY = ("SKC", "CLR", "NSC", "NCD", "CAVOK")
_TEMPERATURE = re.compile(r"^(M?\d{2})/(M?\d{2}|//)?$")
_TEMPERATURE_TENTHS = re.compile(r"^T([01])(\d{3})(?:[01]\d{3})?$")
_REPORT_TIME = re.compile(r"^(\d{2})(\d{2})(\d{2})Z$")
_VALID_SPAN = re.compile(r"^(\d{2})(\d{2})/(\d{2})(\d{2})$")
_FROM = re.compile(r"^FM(\d{2})(\d{2})(\d{2})$")
_PROBABILITY = re.compile(r"^PROB(\d{2})$")
_WEATHER = re.compile(
    r"^(?:[-+]|VC)?(?:MI|PR|BC|DR|BL|SH|TS|FZ)*"
    r"(?:DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)*$")


def flight_category(visibility_sm, ceiling_ft):
    """The FAA's flight category for a visibility in statute miles and a ceiling in feet (None
    for no ceiling): LIFR under 500 ft or 1 SM, IFR under 1,000 ft or 3 SM, MVFR up to 3,000 ft
    or 5 SM, else VFR; "" when the visibility is unknown."""
    if visibility_sm is None:
        return ""
    ceiling = float("inf") if ceiling_ft is None else ceiling_ft
    if ceiling < 500 or visibility_sm < 1:
        return "LIFR"
    if ceiling < 1000 or visibility_sm < 3:
        return "IFR"
    if ceiling <= 3000 or visibility_sm <= 5:
        return "MVFR"
    return "VFR"


def _split(text):
    """(the file's own UTC time or None, the report's words)."""
    stamp = None
    words = []
    for line in str(text or "").replace("\r", "\n").split("\n"):
        match = _STAMP_LINE.match(line)
        if match and stamp is None and not words:
            try:
                stamp = datetime(*(int(part) for part in match.groups()), tzinfo=timezone.utc)
            except ValueError:
                stamp = None
            continue
        words.extend(line.replace("=", " ").split())
    return stamp, words


def report_file_time(text):
    """The epoch seconds a station file says it was written, or None without its first line."""
    stamp, _words = _split(text)
    return stamp.timestamp() if stamp else None


def _moment(reference, day, hour, minute=0):
    """The UTC time nearest ``reference`` that falls on this day of the month at this hour (24 is
    the following midnight); None for an impossible time."""
    extra = timedelta(0)
    if hour == 24:
        hour, extra = 0, timedelta(days=1)
    best = None
    for shift in (-1, 0, 1):
        month = reference.month - 1 + shift
        try:
            candidate = datetime(reference.year + month // 12, month % 12 + 1, day, hour, minute,
                                 tzinfo=timezone.utc) + extra
        except ValueError:
            continue
        if best is None or abs(candidate - reference) < abs(best - reference):
            best = candidate
    return best


def _wind(word):
    """(direction, speed in knots, gust in knots) of a wind group, or None when the word is not
    one; a direction or speed the station left out is None."""
    match = _WIND.match(word)
    if not match:
        return None
    direction, speed, gust, unit = match.groups()
    scale = KT_PER_MPS if unit == "MPS" else KT_PER_KMH if unit == "KMH" else 1.0
    heading = "VRB" if direction == "VRB" else None if direction == "///" else float(direction)
    knots = None if speed == "//" else float(round(int(speed) * scale))
    if knots is None:
        heading = None
    return heading, knots, float(round(int(gust) * scale)) if gust else None


def _visibility(words, index):
    """(statute miles, "more than" flag, words used) for the visibility group at ``index``:
    "10SM", "1/2SM", "M1/4SM", "P6SM", and "1 1/2SM" across two words; None when there is none."""
    word = words[index]
    if _WHOLE_MILES.match(word) and index + 1 < len(words) and _FRACTION_MILES.match(words[index + 1]):
        top, bottom = words[index + 1][:-2].split("/")
        if int(bottom):
            return int(word) + int(top) / int(bottom), False, 2
        return None
    match = _VISIBILITY.match(word)
    if not match:
        return None
    prefix, whole, top, bottom = match.groups()
    if whole is not None:
        miles = float(whole)
    elif int(bottom):
        miles = int(top) / int(bottom)
    else:
        return None
    return miles, prefix == "P", 1


def _conditions(words):
    """What a run of report words says: wind, visibility, the weather words and the ceiling (the
    lowest broken, overcast or vertical-visibility layer). ``sky`` tells whether the run said
    anything about the sky at all, ``unmeasured`` whether a ceiling's height is missing."""
    found = {"wind": None, "visibility": None, "more": False, "wx": [], "ceiling_ft": None, "sky": False,
             "unmeasured": False}
    bases = []
    index = 0
    while index < len(words):
        word = words[index]
        step = 1
        wind = _wind(word) if found["wind"] is None else None
        visibility = _visibility(words, index) if found["visibility"] is None else None
        cloud = _CLOUD.match(word)
        if wind is not None:
            found["wind"] = wind
        elif visibility is not None:
            found["visibility"], found["more"], step = visibility
        elif word in _CLEAR_SKY:
            found["sky"] = True
            if word == "CAVOK" and found["visibility"] is None:
                found["visibility"], found["more"] = 6.0, True
        elif cloud:
            found["sky"] = True
            if cloud.group(1) in ("BKN", "OVC", "VV"):
                if cloud.group(2) == "///":
                    found["unmeasured"] = True  # a ceiling is there, its height is not
                else:
                    bases.append(int(cloud.group(2)) * 100)
        elif len(word.lstrip("+-")) >= 2 and _WEATHER.match(word):
            found["wx"].append(word)
        index += step
    found["ceiling_ft"] = float(min(bases)) if bases else None
    return found


def _station_words(words, station):
    """The report's words after its station identifier, or None when it is another station's."""
    lead = 0
    while lead < len(words) and words[lead] in ("METAR", "SPECI", "TAF", "AMD", "COR"):
        lead += 1
    if lead >= len(words) or words[lead] != str(station or "").upper():
        return None
    return words[lead + 1:]


def parse_raw_metar(text, station, now_ts, max_age_seconds):
    """A station's METAR file as the board's weather: {category, wind_dir, wind_kt, gust_kt,
    visibility, ceiling_ft, temp_c, raw}, the way ``parse_metar`` gives it. None when the file is
    another station's, unreadable, or its observation is older than ``max_age_seconds``."""
    stamp, words = _split(text)
    body = _station_words(words, station)
    if not body:
        return None
    reference = stamp or datetime.fromtimestamp(now_ts, timezone.utc)
    observed = stamp
    match = _REPORT_TIME.match(body[0])
    if match:
        try:
            observed = _moment(reference, int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            observed = None
        body = body[1:]
    if observed is None or not -3600 <= now_ts - observed.timestamp() <= max_age_seconds:
        return None
    remarks = body.index("RMK") if "RMK" in body else len(body)
    main, tail = body[:remarks], body[remarks + 1:]
    found = _conditions(main)
    temperature = None
    for word in main:
        match = _TEMPERATURE.match(word)
        if match:
            temperature = float(match.group(1).replace("M", "-"))
            break
    for word in tail:
        match = _TEMPERATURE_TENTHS.match(word)
        if match:
            temperature = (-1 if match.group(1) == "1" else 1) * int(match.group(2)) / 10
            break
    direction, speed, gust = found["wind"] or (None, None, None)
    miles = found["visibility"]
    if miles is None:
        shown = ""
    elif miles >= 10 or found["more"]:
        shown = f"{miles:g}+"
    else:
        shown = f"{miles:g}"
    return {
        # Without a word on the sky, or with a ceiling of unmeasured height, the category cannot
        # be told.
        "category": flight_category(miles, found["ceiling_ft"]) if found["sky"] and not found["unmeasured"] else "",
        "wind_dir": direction,
        "wind_kt": speed,
        "gust_kt": gust,
        "visibility": shown[:6],
        "ceiling_ft": found["ceiling_ft"],
        "temp_c": temperature,
        "raw": " ".join(words)[:160],
    }


def parse_raw_taf(text, station, now_ts):
    """A station's TAF file as the board's forecast periods, the way ``parse_taf`` gives them:
    [{start, end, change, probability, wx, wind_kt, gust_kt, visibility, ceiling_ft}]. [] when the
    file is another station's, unreadable, or the forecast has run out."""
    stamp, words = _split(text)
    body = _station_words(words, station)
    if not body:
        return []
    reference = stamp or datetime.fromtimestamp(now_ts, timezone.utc)
    if _REPORT_TIME.match(body[0]):
        body = body[1:]
    span = _VALID_SPAN.match(body[0]) if body else None
    if not span:
        return []
    valid_start = _moment(reference, int(span.group(1)), int(span.group(2)))
    valid_end = _moment(valid_start, int(span.group(3)), int(span.group(4))) if valid_start else None
    if valid_start is None or valid_end is None or valid_end <= valid_start or valid_end.timestamp() <= now_ts:
        return []

    def window(word):
        match = _VALID_SPAN.match(word)
        if not match:
            return None
        start = _moment(valid_start, int(match.group(1)), int(match.group(2)))
        end = _moment(start, int(match.group(3)), int(match.group(4))) if start else None
        return (start, end) if start and end else None

    groups = [{"change": "", "probability": 0, "start": valid_start, "end": None, "words": []}]
    index = 1
    while index < len(body):
        word = body[index]
        if word == "RMK":
            break
        from_time = _FROM.match(word)
        probability = _PROBABILITY.match(word)
        if from_time:
            start = _moment(valid_start, *(int(part) for part in from_time.groups()))
            if start is None:
                return []
            groups.append({"change": "FM", "probability": 0, "start": start, "end": None, "words": []})
            index += 1
            continue
        if word in ("TEMPO", "BECMG") or probability:
            change = "PROB" if probability else word
            at = index + 1
            if probability and at < len(body) and body[at] == "TEMPO":
                at += 1
            times = window(body[at]) if at < len(body) else None
            if times is None:
                return []
            groups.append({"change": change, "probability": int(probability.group(1)) if probability else 0,
                           "start": times[0], "end": None if change == "BECMG" else times[1], "words": []})
            index = at + 1
            continue
        groups[-1]["words"].append(word)
        index += 1

    # A prevailing period (the first, FM, BECMG) lasts until the next one begins.
    prevailing = [group for group in groups if group["change"] in ("", "FM", "BECMG")]
    for group, following in zip(prevailing, prevailing[1:] + [None]):
        group["end"] = following["start"] if following else valid_end
    periods = []
    for group in groups:
        start, end = int(group["start"].timestamp()), int(group["end"].timestamp())
        if end <= start:
            continue
        found = _conditions(group["words"])
        _direction, speed, gust = found["wind"] or (None, None, None)
        periods.append({
            "start": start, "end": end, "change": group["change"], "probability": group["probability"],
            "wx": " ".join(found["wx"])[:40],
            "wind_kt": speed, "gust_kt": gust,
            "visibility": found["visibility"],
            "ceiling_ft": found["ceiling_ft"],
        })
    return sorted(periods, key=lambda period: period["start"])[:24]
