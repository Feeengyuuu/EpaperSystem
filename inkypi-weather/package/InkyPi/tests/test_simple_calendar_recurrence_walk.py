"""The recurrence walk gives the days a day-by-day walk from DTSTART gives, and one refresh parses
each feed and asks for each holiday year once."""

import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import icalendar
import pytest
import pytz

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.simple_calendar import apple_event_sources, cn_holidays, game_event_sources  # noqa: E402
from plugins.simple_calendar import simple_calendar as calendar_module  # noqa: E402
from plugins.simple_calendar.simple_calendar import SimpleCalendar  # noqa: E402
from runtime.refresh_contracts import TaskCancelled  # noqa: E402

TZ = pytz.timezone("America/Los_Angeles")

RULES = (
    "FREQ=DAILY",
    "FREQ=DAILY;INTERVAL=3",
    "FREQ=DAILY;INTERVAL=7;UNTIL=20260615",
    "FREQ=DAILY;COUNT=5",
    "FREQ=DAILY;INTERVAL=400;COUNT=9",
    "FREQ=DAILY;BYDAY=MO,WE,FR",
    "FREQ=WEEKLY",
    "FREQ=WEEKLY;INTERVAL=2",
    "FREQ=WEEKLY;INTERVAL=3;BYDAY=TU,TH",
    "FREQ=WEEKLY;BYDAY=SA,SU;UNTIL=20260704T120000Z",
    "FREQ=WEEKLY;COUNT=700",
    "FREQ=WEEKLY;INTERVAL=2;COUNT=3",
    "FREQ=MONTHLY",
    "FREQ=MONTHLY;INTERVAL=2",
    "FREQ=MONTHLY;BYMONTHDAY=10",
    "FREQ=MONTHLY;BYMONTHDAY=-1",
    "FREQ=MONTHLY;BYMONTHDAY=1,15;UNTIL=20360910",
    "FREQ=MONTHLY;BYDAY=2TU",
    "FREQ=MONTHLY;INTERVAL=3;BYDAY=-1FR",
    "FREQ=MONTHLY;COUNT=40;BYMONTHDAY=31",
    "FREQ=YEARLY",
    "FREQ=YEARLY;INTERVAL=4",
    "FREQ=YEARLY;BYMONTH=6;BYMONTHDAY=14",
    "FREQ=YEARLY;BYMONTH=11;BYDAY=4TH",
    "FREQ=YEARLY;BYMONTH=6,7;BYDAY=MO",
    "FREQ=YEARLY;COUNT=30",
    "FREQ=YEARLY;UNTIL=20200101",
    "FREQ=HOURLY",
)
# All-day and timed first days, long ago and recent, with one-day, week-long and late-night lengths.
STARTS = (
    ("DTSTART;VALUE=DATE:19840614", "DTEND;VALUE=DATE:19840615"),
    ("DTSTART;VALUE=DATE:20260529", "DTEND;VALUE=DATE:20260608"),
    ("DTSTART;TZID=America/Los_Angeles:20190131T233000", "DTEND;TZID=America/Los_Angeles:20190201T013000"),
    ("DTSTART:20260601T020000Z", "DURATION:PT45M"),
    ("DTSTART;VALUE=DATE:20260620", ""),
    ("DTSTART;VALUE=DATE:19500101", "DTEND;VALUE=DATE:19500102"),
)
MONTHS = (date(2026, 6, 4), date(2026, 7, 31), date(2026, 12, 15), date(2027, 2, 1), date(2019, 2, 1),
          date(1984, 6, 1), date(1980, 1, 1), date(2040, 2, 29))
# A series older than the walk limit: the months around the day the walk gives up (2004-10-04).
OLD_SERIES_MONTHS = (date(2004, 9, 1), date(2004, 10, 1), date(2004, 11, 1), date(2026, 6, 4))


def _component(rule, start, end, extra=""):
    text = "\n".join(line for line in (
        "BEGIN:VCALENDAR", "BEGIN:VEVENT", "UID:walk", start, end, f"RRULE:{rule}", extra, "SUMMARY:Walk",
        "END:VEVENT", "END:VCALENDAR") if line)
    return icalendar.Calendar.from_ical(text.encode("utf-8"))


def _matches_reading_the_rule(plugin, current, start_date, recur):
    """Whether a day is an occurrence, reading every field from the rule for that day."""
    freq = str(plugin._rrule_first(recur, "FREQ", "")).upper()
    interval = max(plugin._rrule_int(recur, "INTERVAL") or 1, 1)
    bymonth = plugin._rrule_int_values(recur, "BYMONTH")
    bymonthday = plugin._rrule_int_values(recur, "BYMONTHDAY")
    byday = [str(value).upper() for value in plugin._rrule_values(recur, "BYDAY")]
    if bymonth and current.month not in bymonth:
        return False
    if bymonthday and not plugin._monthday_matches(current, bymonthday):
        return False
    if byday and not plugin._byday_matches(current, byday, freq):
        return False
    if freq == "DAILY":
        return (current - start_date).days % interval == 0
    if freq == "WEEKLY":
        # Calendar weeks (Monday first, no rule here says otherwise), counted from the first day's.
        monday = start_date - timedelta(days=start_date.weekday())
        if ((current - monday).days // 7) % interval != 0:
            return False
        return True if byday else current.weekday() == start_date.weekday()
    if freq == "MONTHLY":
        if ((current.year - start_date.year) * 12 + current.month - start_date.month) % interval != 0:
            return False
        return True if bymonthday or byday else current.day == start_date.day
    if freq == "YEARLY":
        if (current.year - start_date.year) % interval != 0:
            return False
        if not bymonth and current.month != start_date.month:
            return False
        return True if bymonthday or byday else current.day == start_date.day
    return current == start_date


def _walked_from_the_first_day(plugin, start_value, duration, recur, selected_date, tz):
    """Every day from DTSTART to the month's end, one at a time."""
    start_date = plugin._date_from_value(start_value, tz)
    month_start, month_end = plugin._selected_month_bounds(selected_date)
    until_value = plugin._rrule_until(recur, tz)
    count = plugin._rrule_int(recur, "COUNT")
    occurrences, generated, cursor, iterations = [], 0, start_date, 0
    while cursor < month_end and iterations < calendar_module.RECURRENCE_ITERATION_LIMIT:
        iterations += 1
        if _matches_reading_the_rule(plugin, cursor, start_date, recur):
            occurrence = plugin._same_kind_value_on_date(start_value, cursor, tz)
            if plugin._date_value_sort_key(occurrence) >= plugin._date_value_sort_key(start_value):
                if until_value and plugin._occurrence_after_until(occurrence, until_value, tz):
                    break
                generated += 1
                if not count or generated <= count:
                    if plugin._occurrence_overlaps_month(occurrence, duration, month_start, month_end, tz):
                        occurrences.append(occurrence)
                if count and generated >= count:
                    break
        cursor += timedelta(days=1)
    return occurrences


@pytest.mark.parametrize("start,end", STARTS)
def test_recurrences_match_a_day_by_day_walk_from_the_first_day(start, end):
    plugin = SimpleCalendar({"id": "simple_calendar"})
    found = 0
    for rule in RULES:
        component = _component(rule, start, end).walk("VEVENT")[0]
        recur = component.get("rrule")
        start_value, duration = plugin._component_start_and_duration(component, TZ)
        for month in (OLD_SERIES_MONTHS if "1950" in start else MONTHS):
            expected = _walked_from_the_first_day(plugin, start_value, duration, recur, month, TZ)
            assert plugin._rrule_occurrence_starts(start_value, duration, recur, month, TZ) == expected, (rule, month)
            found += len(expected)
            current = month
            assert plugin._rrule_date_matches(current, plugin._date_from_value(start_value, TZ), recur) == (
                _matches_reading_the_rule(plugin, current, plugin._date_from_value(start_value, TZ), recur))
    assert found > 50


def test_a_rule_is_followed_no_further_than_the_walk_limit(monkeypatch):
    plugin = SimpleCalendar({"id": "simple_calendar"})
    component = _component("FREQ=DAILY", "DTSTART;VALUE=DATE:20200101", "DTEND;VALUE=DATE:20200102").walk("VEVENT")[0]
    start_value, duration = plugin._component_start_and_duration(component, TZ)
    monkeypatch.setattr(calendar_module, "RECURRENCE_ITERATION_LIMIT", 2356)
    # Day 2356 of the walk is 2026-06-13: the rule stops there with or without the days passed over.
    days = plugin._rrule_occurrence_starts(start_value, duration, component.get("rrule"), date(2026, 6, 1), TZ)
    assert days == _walked_from_the_first_day(plugin, start_value, duration, component.get("rrule"), date(2026, 6, 1), TZ)
    assert days[0] == date(2026, 6, 1) and days[-1] == date(2026, 6, 13)
    assert plugin._rrule_occurrence_starts(start_value, duration, component.get("rrule"), date(2026, 7, 1), TZ) == []


def test_an_old_yearly_event_reads_its_rule_once_and_checks_only_the_days_near_the_month(monkeypatch):
    plugin = SimpleCalendar({"id": "simple_calendar"})
    component = _component("FREQ=YEARLY", "DTSTART;VALUE=DATE:19840614", "DTEND;VALUE=DATE:19840615").walk("VEVENT")[0]
    start_value, duration = plugin._component_start_and_duration(component, TZ)
    reads, checks = [], []
    fields, match = plugin._rrule_fields, plugin._rrule_fields_match
    monkeypatch.setattr(plugin, "_rrule_fields", lambda recur: reads.append(1) or fields(recur))
    monkeypatch.setattr(plugin, "_rrule_fields_match", lambda *args: checks.append(args[0]) or match(*args))

    assert plugin._rrule_occurrence_starts(start_value, duration, component.get("rrule"), date(2026, 6, 4), TZ) == [
        date(2026, 6, 14)]
    assert len(reads) == 1 and len(checks) <= 34 and min(checks) >= date(2026, 5, 28)


def test_exdate_and_overrides_still_apply_to_a_long_running_series():
    plugin = SimpleCalendar({"id": "simple_calendar"})
    cal = _component("FREQ=WEEKLY;BYDAY=MO", "DTSTART;VALUE=DATE:20100104", "DTEND;VALUE=DATE:20100105",
                     "EXDATE;VALUE=DATE:20260608")
    events = plugin._extract_holiday_events(cal, {"label": "ME", "color": (1, 2, 3), "kind": "personal"},
                                            date(2026, 6, 4), TZ)
    assert [event["date"].day for event in events] == [1, 15, 22, 29]


def _personal(rule, *lines, months=(date(2026, 12, 1),)):
    """(date, time) of every row a personal event with these lines gives in the months."""
    plugin = SimpleCalendar({"id": "simple_calendar"})
    cal = _component(rule, lines[0], lines[1], "\n".join(lines[2:]))
    return [(event["date"].isoformat(), event["time"]) for month in months for event in
            plugin._extract_holiday_events(cal, {"label": "ME", "color": (1, 2, 3), "kind": "personal"}, month, TZ)]


def test_every_second_week_counts_calendar_weeks_not_seven_day_spans():
    start = ("DTSTART;TZID=America/Los_Angeles:20261202T170000", "DTEND;TZID=America/Los_Angeles:20261202T180000")
    days = [day for day, _time in _personal("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE", *start)]
    assert days == ["2026-12-02", "2026-12-14", "2026-12-16", "2026-12-28", "2026-12-30"]
    # RFC 5545's own example: a week that starts on Sunday puts the Sunday in the other week.
    start = ("DTSTART;TZID=America/Los_Angeles:19970805T090000", "DTEND;TZID=America/Los_Angeles:19970805T100000")
    for wkst, expected in (("MO", ["05", "10", "19", "24"]), ("SU", ["05", "17", "19", "31"])):
        rows = _personal(f"FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST={wkst}", *start, months=(date(1997, 8, 1),))
        assert [day[-2:] for day, _time in rows] == expected, wkst


def test_a_rule_repeats_in_the_zone_its_event_was_written_in():
    start = ("DTSTART;TZID=Asia/Shanghai:20261207T090000", "DTEND;TZID=Asia/Shanghai:20261207T100000",
             "EXDATE;TZID=Asia/Shanghai:20261221T090000")
    # Mondays 9:00 in Shanghai are Sunday afternoons in California, an hour later from March.
    assert _personal("FREQ=WEEKLY;BYDAY=MO", *start, months=(date(2026, 12, 1), date(2027, 3, 1))) == [
        ("2026-12-06", "5p"), ("2026-12-13", "5p"), ("2026-12-27", "5p"),
        ("2027-03-07", "5p"), ("2027-03-14", "6p"), ("2027-03-21", "6p"), ("2027-03-28", "6p")]
    # The first day of a month there can still be the last of the month before here.
    first = ("DTSTART;TZID=Asia/Shanghai:20260101T090000", "DTEND;TZID=Asia/Shanghai:20260101T100000")
    assert _personal("FREQ=MONTHLY", *first) == [("2026-12-31", "5p")]
    # UNTIL is an instant: the 14th at 9:00 in Shanghai is the last.
    assert [day for day, _time in _personal("FREQ=WEEKLY;BYDAY=MO;UNTIL=20261214T010000Z", *start)] == [
        "2026-12-06", "2026-12-13"]


def _single(start, end, months):
    plugin = SimpleCalendar({"id": "simple_calendar"})
    cal = icalendar.Calendar.from_ical("\n".join((
        "BEGIN:VCALENDAR", "BEGIN:VEVENT", "UID:one", f"DTSTART;TZID=America/Los_Angeles:{start}",
        f"DTEND;TZID=America/Los_Angeles:{end}", "SUMMARY:Trip", "END:VEVENT", "END:VCALENDAR")))
    return [event for month in months for event in
            plugin._extract_holiday_events(cal, {"label": "ME", "color": (1, 2, 3), "kind": "personal"}, month, TZ)]


def test_a_timed_trip_covers_its_last_day_and_names_its_start_time_once():
    months = (date(2026, 12, 1), date(2027, 1, 1))
    rows = [(event["date"].isoformat(), event["time"]) for event in _single("20261230T150000", "20270102T110000", months)]
    assert rows == [("2026-12-30", "3p"), ("2026-12-31", ""), ("2027-01-01", ""), ("2027-01-02", "")]
    # A trip that ends on the month's first day still reaches that month; one ending at midnight does not.
    assert [event["date"].day for event in _single("20261230T150000", "20270101T110000", months[1:])] == [1]
    assert _single("20261230T150000", "20270101T000000", months[1:]) == []
    # One night stays on the day it starts.
    assert [event["date"].day for event in _single("20261230T220000", "20261231T060000", months)] == [30]


def _remote_settings():
    return {
        "showHolidays": "true", "holidayPreset": "custom",
        "holidayCalendarURLs[]": ["https://example.com/holidays.ics"],
        "holidayCalendarLabels[]": ["HOL"], "holidayCalendarColors[]": ["#345995"],
        "showPersonalCalendars": "true",
        "personalCalendarURLs[]": ["https://example.com/personal.ics"],
        "personalCalendarLabels[]": ["ME"], "personalCalendarColors[]": ["#2e7d32"],
    }


FEED = b"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:monthly
DTSTART;VALUE=DATE:20200110
DTEND;VALUE=DATE:20200111
RRULE:FREQ=MONTHLY;BYMONTHDAY=10
SUMMARY:Rent
END:VEVENT
END:VCALENDAR
"""


def test_one_refresh_downloads_and_parses_each_feed_once_for_both_months(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_DATA_DIR", os.fspath(tmp_path / "data"))
    plugin = SimpleCalendar({"id": "simple_calendar"})
    downloads, parses = [], []
    monkeypatch.setattr(plugin, "_download_calendar_source", lambda url: downloads.append(url) or FEED)
    from_ical = icalendar.Calendar.from_ical
    monkeypatch.setattr(calendar_module.icalendar.Calendar, "from_ical",
                        staticmethod(lambda content: parses.append(1) or from_ical(content)))

    events, _provenance = plugin._refresh_calendar_event_snapshots(_remote_settings(), date(2026, 7, 11), TZ)

    assert sorted(downloads) == ["https://example.com/holidays.ics", "https://example.com/personal.ics"]
    assert len(parses) == 2
    assert sorted({event["date"] for event in events}) == [date(2026, 7, 10), date(2026, 8, 10)]
    # Nothing is shared with the next refresh, or with a read outside one.
    assert plugin._calendar_source_downloads is None
    plugin._refresh_calendar_event_snapshots(_remote_settings(), date(2026, 7, 11), TZ)
    assert len(downloads) == 4 and len(parses) == 4


def test_one_refresh_asks_for_a_holiday_year_once(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_DATA_DIR", os.fspath(tmp_path / "data"))
    plugin = SimpleCalendar({"id": "simple_calendar"})
    years = []
    payload = {"holiday": {"10-01": {"holiday": True, "name": "国庆节", "date": "2026-10-01"},
                           "01-01": {"holiday": True, "name": "元旦", "date": "2027-01-01"}}}
    monkeypatch.setattr(cn_holidays, "fetch_year", lambda year, context=None: years.append(year) or payload)
    source = {"provider": calendar_module.CN_HOLIDAY_PROVIDER, "label": "CN", "color": (1, 2, 3), "kind": "holiday",
              "url": "cn"}
    monkeypatch.setattr(plugin, "_configured_calendar_sources", lambda settings: [source])

    plugin._refresh_calendar_event_snapshots({}, date(2026, 9, 11), TZ)
    assert years == [2026]
    # December and January are different years of the API.
    plugin._refresh_calendar_event_snapshots({}, date(2026, 12, 11), TZ)
    assert years == [2026, 2026, 2027]
    plugin._fetch_holiday_events(source, date(2026, 10, 1), TZ)
    plugin._fetch_holiday_events(source, date(2026, 10, 1), TZ)
    assert years[3:] == [2026, 2026]


def _cancel(*args, **kwargs):
    raise TaskCancelled("stop")


def test_cancelling_a_feed_download_stops_the_refresh_instead_of_counting_as_a_failed_source():
    plugin = SimpleCalendar({"id": "simple_calendar"})
    plugin._fetch_holiday_events = _cancel
    source = {"url": "https://example.com/a.ics", "label": "A", "kind": "holiday"}
    with pytest.raises(TaskCancelled):
        plugin._fetch_calendar_sources([source], date(2026, 6, 1), TZ)
    with pytest.raises(TaskCancelled):
        plugin._get_holiday_events({"showHolidays": "true", "holidayPreset": "custom",
                                     "holidayCalendarURLs[]": ["https://example.com/a.ics"]},
                                    date(2026, 6, 1), TZ)


def test_cancelling_the_panel_weather_request_is_not_swallowed(monkeypatch):
    plugin = SimpleCalendar({"id": "simple_calendar"})
    monkeypatch.setattr(calendar_module, "get_http_session", lambda: type("S", (), {"get": _cancel})())
    with pytest.raises(TaskCancelled):
        plugin._fetch_current_weather_background_slug({"latitude": 37.3, "longitude": -122.0})


def test_cancelling_an_event_source_read_is_not_recorded_as_a_source_error():
    now = datetime(2026, 6, 1, tzinfo=pytz.UTC)
    with pytest.raises(TaskCancelled):
        apple_event_sources.fetch_source("apple", _cancel, [], now)
    source_id = next(iter(game_event_sources.SOURCE_URLS))
    with pytest.raises(TaskCancelled):
        game_event_sources.fetch_source(source_id, _cancel, [], now)


def test_a_later_apple_read_cancelled_after_the_event_page_failed_still_stops():
    calls = []

    def fetch(url):
        calls.append(url)
        if len(calls) == 1:
            raise ValueError("page down")
        raise TaskCancelled("stop")

    with pytest.raises(TaskCancelled):
        apple_event_sources.fetch_source("apple", fetch, [], datetime(2026, 6, 1, tzinfo=pytz.UTC))
    assert len(calls) == 2
