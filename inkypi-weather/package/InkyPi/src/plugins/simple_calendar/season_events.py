"""Steam's seasonal sales and the GDQ marathons on the calendar: the game schedule's durable state
and poll gate, with entries that run for days."""
from datetime import date, timedelta

from plugins.simple_calendar.game_events import GameEventProvider, _instant
from plugins.simple_calendar.season_event_sources import (
    DEFAULT_TIMEZONES, GDQ, SERIES, SOURCE_FAMILIES, STEAM_SALE, fetch_source, valid_source_url,
)

MAX_SPAN_DAYS = 31


class SeasonEventProvider(GameEventProvider):
    """Shown with the game broadcasts (the same switch); its state is its own."""

    enabled_setting = "showGameEvents"
    state_subdir = "season_events"
    series = SERIES
    source_families = SOURCE_FAMILIES
    default_timezones = DEFAULT_TIMEZONES
    fetch_source = staticmethod(fetch_source)
    valid_source_url = staticmethod(valid_source_url)
    accept_header = "text/html,application/json"
    labels = {STEAM_SALE: "STEAM", GDQ: "GDQ"}

    @staticmethod
    def selected_series(settings):
        return list(SERIES)

    @staticmethod
    def selected_sources(settings):
        return list(SOURCE_FAMILIES)

    def calendar_events(self, result, selected_date, tz):
        """One entry a day from the first day to the last, all under one short title that names the
        last day, so the month marks the whole span and the agenda lists it once, in one line. The
        days carry no clock time: a week-long marathon's opening minute is not what the month shows."""
        events = []
        for item in result.events:
            starts, ends = _instant(item.get("starts_at")), _instant(item.get("ends_at"))
            local = starts.astimezone(tz) if starts else None
            first = local.date() if local else date.fromisoformat(item["event_date"])
            last = (ends.astimezone(tz).date() if ends
                    else date.fromisoformat(item["end_date"]) if item.get("end_date") else first)
            last = min(max(last, first), first + timedelta(days=MAX_SPAN_DAYS))
            title = item["title"] + (f" 至{last.month}/{last.day}" if last > first else "")
            if item["pending_verification"]:
                title = "[待核验] " + title
            day = first
            while day <= last:
                if (day.year, day.month) == (selected_date.year, selected_date.month):
                    events.append({"date": day, "title": title, "label": self.labels[item["family"]],
                                   "color": self.event_color, "kind": "personal", "time": ""})
                day += timedelta(days=1)
        return events
