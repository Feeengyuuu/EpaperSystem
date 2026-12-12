"""Validate the fields used by the OpenWeather views before accepting a cache entry."""

import math
import re
from datetime import datetime, timezone

import pytz


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _observation(row):
    if not isinstance(row, dict) or not _number(row.get("dt")) or row["dt"] <= 0:
        return False
    datetime.fromtimestamp(row["dt"], tz=timezone.utc)
    icons = row.get("weather")
    return (isinstance(icons, list) and bool(icons) and isinstance(icons[0], dict)
            and re.fullmatch(r"[0-9]{2}[dn]", str(icons[0].get("icon"))) is not None)


def _day(row):
    return (_observation(row) and isinstance(row.get("temp"), dict)
            and all(_number(row["temp"].get(key)) for key in ("min", "max"))
            and _number(row.get("moon_phase")) and 0 <= row["moon_phase"] <= 1)


def _hour(row):
    if not _observation(row) or not _number(row.get("temp")):
        return False
    for key in ("rain", "snow"):
        amounts = row.get(key, {})
        if not isinstance(amounts, dict) or not _number(amounts.get("1h", 0)):
            return False
    return True


def _onecall(data, require_zone):
    # Polar days and nights legitimately lack sunrise and sunset.
    current, daily, hourly = data.get("current"), data.get("daily"), data.get("hourly")
    if not _observation(current) or not _number(current.get("wind_deg", 0)):
        return False
    if not all(_number(current.get(key)) for key in ("temp", "feels_like")):
        return False
    if require_zone or "timezone" in data:
        if not isinstance(data.get("timezone"), str):
            return False
        pytz.timezone(data["timezone"])
    return (isinstance(daily, list) and all(_day(day) for day in daily)
            and isinstance(hourly, list) and all(_hour(hour) for hour in hourly[:24]))


def valid_payload(namespace, data, *, require_zone=False):
    """Malformed provider data and old, malformed disk entries use the same failure path."""
    try:
        if namespace == "geocoding":
            return (isinstance(data, list) and bool(data) and isinstance(data[0], dict)
                    and isinstance(data[0].get("name"), str) and bool(data[0]["name"].strip()))
        if not isinstance(data, dict):
            return False
        if namespace == "air_quality":
            rows = data.get("list")
            if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
                return False
            components, main = rows[0].get("components"), rows[0].get("main")
            if components is not None:
                return isinstance(components, dict) and any(_number(value) for value in components.values())
            return isinstance(main, dict) and _number(main.get("aqi"))
        return namespace == "onecall" and _onecall(data, require_zone)
    except (ValueError, OSError, OverflowError, pytz.UnknownTimeZoneError):
        return False
