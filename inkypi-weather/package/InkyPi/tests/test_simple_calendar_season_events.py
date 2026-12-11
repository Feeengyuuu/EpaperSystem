"""Steam's seasonal sales and the GDQ marathons: read from their organisers, kept, and drawn as spans."""
from datetime import date, datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

from PIL import ImageDraw
import pytest

from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance
from plugins.simple_calendar import season_event_sources as sources
from plugins.simple_calendar.season_events import SeasonEventProvider
from plugins.simple_calendar.simple_calendar import SimpleCalendar
from tests.test_simple_calendar_holidays import PresentationDeviceConfig

NOW = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)
PACIFIC = ZoneInfo("America/Los_Angeles")
SETTINGS = {"showGameEvents": "true"}
STEAM_PAGE = """<html><body><div class="documentation_bbcode"><h2>Seasonal Sales</h2>
<p>Four times a year, we run Steam-wide seasonal sale events.</p>
<strong>Winter Sale 2026</strong> | December 17, 2026 - January 4, 2027<br>
<strong>Spring Sale 2027</strong> | March 18, 2027 - March 25, 2027<br>
<strong>Summer Sale 2027</strong> | June 24, 2027 - July 8, 2027<br>
<strong>Autumn Sale 2027</strong> | TBD<br>
<h2>Themed Sale Events (Fests)</h2><table><tr><td>Jan 14</td><td>Jan 18</td><td>Desktop Companion Fest</td></tr></table>
</div></body></html>"""


def _event(event_id, name, start, draft=False):
    return {"type": "event", "id": event_id, "short": name[:4], "name": name, "datetime": start,
            "timezone": "US/Eastern", "draft": draft}


EVENTS = {"count": 5, "next": None, "previous": None, "results": [
    _event(75, "Back to Black 2027", "2027-02-04T12:00:00-05:00"),
    _event(74, "Awesome Games Done Quick 2027", "2027-01-03T11:30:00-05:00"),
    _event(76, "Summer Games Done Quick 2027", "2027-07-04T12:00:00-04:00", draft=True),
    _event(70, "Summer Games Done Quick 2026", "2026-07-05T12:00:00-04:00"),
    _event(5, "Awesome Games Done Quick 2011", "2011-01-06T12:00:00-05:00"),
]}
RUNS = {"count": 3, "results": [
    {"type": "speedrun", "name": "Pre-Show", "starttime": "2027-01-03T11:30:00-05:00", "endtime": "2027-01-03T12:00:00-05:00"},
    {"type": "speedrun", "name": "A run", "starttime": "2027-01-05T10:00:00-05:00", "endtime": "2027-01-05T11:00:00-05:00"},
    {"type": "speedrun", "name": "Finale", "starttime": "2027-01-09T23:48:00-05:00", "endtime": "2027-01-10T00:03:00-05:00"},
]}


class Web:
    def __init__(self):
        self.calls, self.failing = [], set()
        self.pages = {sources.STEAM_EVENTS_URL: STEAM_PAGE, sources.GDQ_EVENTS_URL: json.dumps(EVENTS),
                      sources.GDQ_RUNS_URL.format(id=74): json.dumps(RUNS)}

    def __call__(self, url):
        self.calls.append(url)
        if url in self.failing or url not in self.pages:
            raise OSError("offline")
        return self.pages[url]


def test_the_steam_page_gives_each_dated_seasonal_sale_and_no_themed_fest():
    sales = sources.parse_steam_sales(STEAM_PAGE)

    assert [(sale.title, sale.event_date, sale.end_date) for sale in sales] == [
        ("冬季特卖", date(2026, 12, 17), date(2027, 1, 4)),
        ("春季特卖", date(2027, 3, 18), date(2027, 3, 25)),
        ("夏季特卖", date(2027, 6, 24), date(2027, 7, 8)),
    ]
    assert len({sale.external_id for sale in sales}) == 3
    with pytest.raises(ValueError):
        sources.parse_steam_sales("<html><body>Sign in to Steamworks</body></html>")


def test_the_coming_marathon_is_found_in_the_trackers_list_and_spans_its_runs():
    assert sources.upcoming_marathons(json.dumps(EVENTS), NOW) == [
        (74, "AGDQ 2027", datetime(2027, 1, 3, 16, 30, tzinfo=timezone.utc))]
    start, end = sources.marathon_span(json.dumps(RUNS), datetime(2027, 1, 3, 16, 30, tzinfo=timezone.utc))
    assert (start, end) == (datetime(2027, 1, 3, 16, 30, tzinfo=timezone.utc),
                            datetime(2027, 1, 10, 5, 3, tzinfo=timezone.utc))
    # Runs of some other week do not date this event.
    with pytest.raises(ValueError):
        sources.marathon_span(json.dumps(RUNS), datetime(2027, 7, 4, 16, tzinfo=timezone.utc))


def test_a_sale_marks_every_day_of_its_span_under_one_title(tmp_path):
    web = Web()
    provider = SeasonEventProvider(tmp_path, fetch_text=web)
    result = provider.refresh(SETTINGS, now=NOW)

    assert result.provenance == SourceProvenance.FRESH_CACHE
    december = provider.calendar_events(result, date(2026, 12, 10), PACIFIC)
    assert [event["date"].day for event in december] == list(range(17, 32))
    assert {(event["title"], event["label"], event["time"]) for event in december} == {("冬季特卖 至1/4", "STEAM", "")}
    january = provider.calendar_events(result, date(2027, 1, 1), PACIFIC)
    sale = [event for event in january if event["label"] == "STEAM"]
    marathon = [event for event in january if event["label"] == "GDQ"]
    assert [event["date"].day for event in sale] == [1, 2, 3, 4]
    # 11:30 Eastern on the 3rd to 00:03 Eastern on the 10th is the 3rd to the 9th on the Pacific coast.
    assert [event["date"].day for event in marathon] == list(range(3, 10))
    assert {event["title"] for event in marathon} == {"AGDQ 2027 至1/9"}
    assert all(event["time"] == "" and "starts_at" not in event for event in marathon)
    # The stored state reads back without the network.
    assert SeasonEventProvider(tmp_path).read(SETTINGS, now=NOW).events == result.events


def test_a_schedule_that_stops_answering_keeps_its_entries_and_marks_them_pending(tmp_path):
    web = Web()
    provider = SeasonEventProvider(tmp_path, fetch_text=web)
    provider.refresh(SETTINGS, now=NOW)
    web.failing = set(web.pages)
    later = NOW + timedelta(hours=4)
    result = provider.refresh(SETTINGS, now=later)

    assert len(result.events) == 4 and all(event["pending_verification"] for event in result.events)
    assert result.provenance == SourceProvenance.STALE_CACHE
    assert result.sources["steam"]["error"] == "partner.steamgames.com: OSError"
    assert result.sources["gdq"]["error"] == "tracker.gamesdonequick.com: OSError"
    titles = {event["title"] for event in provider.calendar_events(result, date(2026, 12, 10), PACIFIC)}
    assert titles == {"[待核验] 冬季特卖 至1/4"}
    # Failing for more than half a day, the entries stay but no longer hold the page stale.
    much_later = later + timedelta(hours=13)
    assert provider.refresh(SETTINGS, now=much_later).provenance == SourceProvenance.FRESH_CACHE
    web.failing = set()
    recovered = provider.refresh(SETTINGS, now=much_later + timedelta(hours=4))
    assert not any(event["pending_verification"] for event in recovered.events)


def test_a_marathon_without_a_published_schedule_is_not_listed_with_a_guessed_length(tmp_path):
    web = Web()
    web.failing = {sources.GDQ_RUNS_URL.format(id=74)}
    provider = SeasonEventProvider(tmp_path, fetch_text=web)
    result = provider.refresh(SETTINGS, now=NOW)

    assert {event["family"] for event in result.events} == {sources.STEAM_SALE}
    assert result.sources["gdq"]["error"] == ""


def test_only_the_two_organisers_hosts_are_visited_and_the_switch_is_the_game_events_one(tmp_path):
    assert sources.valid_source_url(sources.STEAM_EVENTS_URL) and sources.valid_source_url(sources.GDQ_EVENTS_URL)
    assert not sources.valid_source_url("http://partner.steamgames.com/doc/marketing/upcoming_events")
    assert not sources.valid_source_url("https://example.com/tracker/api/v2/events/")
    web = Web()
    provider = SeasonEventProvider(tmp_path, fetch_text=web)
    assert provider.refresh({"showGameEvents": "false"}, now=NOW).events == [] and web.calls == []
    assert "json" in provider.accept_header


def test_the_month_page_lists_a_running_sale_once_and_marks_its_days(tmp_path, monkeypatch):
    monkeypatch.setenv("INKYPI_DATA_DIR", str(tmp_path))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)
    monkeypatch.setattr("plugins.simple_calendar.game_events.datetime", Clock)
    provider = SeasonEventProvider(tmp_path / "seasons", fetch_text=Web())
    texts = []
    original = ImageDraw.ImageDraw.text

    def record(self, xy, text, *args, **kwargs):
        texts.append(str(text))
        return original(self, xy, text, *args, **kwargs)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    settings = {"showGameEvents": "true", "gameEventSeries[]": [], "allowGameEventMedia": "false",
                "customDate": "2026-12-10", "showHolidays": "off", "holidayPreset": "off",
                "showPersonalCalendars": "false", "weatherPanelBackground": "false", "dateHeroOverlays": "false"}
    plugin = SimpleCalendar({"id": "simple_calendar"}, season_event_provider=provider)
    image = plugin.generate_image(settings, PresentationDeviceConfig())

    assert image.size == (800, 480)
    assert sum("冬季特卖" in text for text in texts) == 1
    assert any("AGDQ 2027" in text for text in texts)  # next month's, under its heading
    assert read_source_provenance(image) in (SourceProvenance.LIVE, SourceProvenance.FRESH_CACHE)
