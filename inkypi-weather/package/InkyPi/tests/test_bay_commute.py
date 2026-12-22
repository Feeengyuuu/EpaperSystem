import csv
import io
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance
from plugins.bay_commute import sierra, sources
from plugins.bay_commute.bay_commute import BayCommute
from plugins.bay_commute.command_render import Page as Canvas
from plugins.bay_commute.render import render_page
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded


NOW = datetime(2026, 9, 29, 22, 30, tzinfo=sources.PACIFIC)
SETTINGS = {"routes": "I-880, I-680, SR-84", "tideStation": "9414523", "windowDays": 7}


def context():
    return TaskContext.never_cancelled(deadline_monotonic=time.monotonic()+30)


def csv_row(route="I-880", **overrides):
    row = {"index": "closure-1", "beginRoute": route, "closureStartDate": "2026-09-29",
           "closureStartTime": "20:00:00", "closureEndDate": "2026-09-30", "closureEndTime": "05:00:00",
           "typeOfClosure": "Lane", "isCode1097": "true", "isCode1098": "false", "isCode1022": "false",
           "recordEpoch": str(NOW.timestamp()), "travelFlowDirection": "North",
           "beginLocationName": "Adeline St", "endLocationName": "Union St", "beginNearbyPlace": "Oakland",
           "facility": "Mainline", "typeOfWork": "Electrical Work"}
    row.update(overrides)
    return row


def csv_text(rows):
    output = io.StringIO()
    headers = list(dict.fromkeys(key for row in rows for key in row))
    writer = csv.DictWriter(output, headers)
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def road_data(now=NOW):
    row = csv_row(recordEpoch=str(now.timestamp()), closureStartDate=now.date().isoformat(),
                  closureEndDate=(now.date()+timedelta(days=1)).isoformat())
    return sources.parse_roads_csv(csv_text([row]), sources.DEFAULT_ROUTES, now)


def tide_data(now=NOW):
    begin = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = begin+timedelta(days=2)
    cursor = begin.astimezone(timezone.utc)
    curve = []
    while cursor < end:
        curve.append({"time": cursor.isoformat(), "height": 3.5})
        cursor += timedelta(minutes=15)
    extremes = []
    for day in (0,1):
        for hour, kind in ((6,"H"),(12,"L"),(18,"H"),(23,"L")):
            stamp = begin+timedelta(days=day,hours=hour)
            extremes.append({"time": stamp.astimezone(timezone.utc).isoformat(),
                             "height": 7.1 if kind == "H" else 0.9, "type": kind})
    return {"station": "9414523", "prediction_date": now.date().isoformat(),
            "end_date": (now.date()+timedelta(days=1)).isoformat(), "extremes": extremes, "curve": curve}


BUOY_PAGE = """Station 46026
37\xb0 45.0' N  122\xb0 50.3' W

8:00 am PDT
1500 GMT 10/25/26
Wind: NE (40\xb0), 3.9 kt
Gust: 5.8 kt
Pres: 30.05 rising
Water Temp: 64.0 \xb0F

Wave Summary
7:40 am PDT
1400 GMT 10/25/26
Swell: 3.0 ft
Period: 8.3 sec
Direction: NW
Wind Wave: 1.0 ft
Period: 3.6 sec
Direction: WNW
"""


@pytest.fixture(autouse=True)
def quiet_buoy(monkeypatch):
    """No test reaches NDBC: the buoy reads the page above unless a test says otherwise."""
    def buoy(task):
        task.raise_if_cancelled()
        return sources.parse_buoy(BUOY_PAGE)
    monkeypatch.setattr(sources, "fetch_buoy", buoy)


BART_PAYLOAD = {"root": {"station": [{"name": "Warm Springs/South Fremont", "abbr": "WARM", "etd": [
    {"destination": "Berryessa", "abbreviation": "BERY", "estimate": [
        {"minutes": "13", "direction": "South", "color": "ORANGE", "hexcolor": "#ff9933", "cancelflag": "0"},
        {"minutes": "33", "direction": "South", "hexcolor": "#ff9933", "cancelflag": "0"}]},
    {"destination": "Richmond", "abbreviation": "RICH", "estimate": [
        {"minutes": "Leaving", "direction": "North", "color": "ORANGE", "hexcolor": "#ff9933", "cancelflag": "0"},
        {"minutes": "28", "direction": "North", "hexcolor": "#ff9933", "cancelflag": "1"}]},
    {"destination": "Daly City", "abbreviation": "DALY", "estimate": [
        {"minutes": "5", "direction": "North", "color": "GREEN", "hexcolor": "#339933", "cancelflag": "0"}]}]}]}}


@pytest.fixture(autouse=True)
def quiet_bart(monkeypatch):
    """No test reaches BART: the network reads the departures above unless a test says otherwise."""
    def bart(now, task):
        task.raise_if_cancelled()
        return sources.parse_bart_network(BART_PAYLOAD, now)
    monkeypatch.setattr(sources, "fetch_bart_network", bart)


BSA_DELAY = {"root": {"bsa": [{"@id": "560", "station": "BART", "type": "DELAY", "description": {
    "#cdata-section": "Expect 30-minute delays starting at 9pm each night on Sunday-Thursday for riders traveling "
                      "between Millbrae, SFO, and Daly City stations due to planned train control modernization "
                      "construction work. "},
    "sms_text": {"#cdata-section": "Expect 30 min delays starting at 9pm each night between MLBR, SFO, and DALY."},
    "posted": "Mon Nov 02 2026 06:00 AM PST", "expires": "No time provided."}], "message": ""}}
BSA_QUIET = {"root": {"bsa": [{"station": "", "description": {"#cdata-section": "No delays reported."},
                               "sms_text": {"#cdata-section": "No delays reported."}}]}}
ELEVATORS_FINE = {"root": {"bsa": [{"station": "ALL", "description": {
    "#cdata-section": "Attention passengers: All elevators are in service. Thank You."}}]}}
ELEVATORS_OUT = {"root": {"bsa": [{"station": "BART", "description": {
    "#cdata-section": "There are 2 elevators out of service at this time: Civic Center Elevator, "
                      "and Lake Merritt Elevator. Thank you."}}]}}
TRAIN_COUNT = {"root": {"traincount": "56", "message": ""}}


def cms_entry(index, route, direction, lat, lon, lines, *, place="Union City", clock="22:24:39", in_service="true",
              phase2=("", "", "")):
    return {"cms": {"index": str(index), "recordTimestamp": {"recordDate": "2026-09-29", "recordTime": "23:31:00"},
                    "location": {"route": route, "direction": direction, "nearbyPlace": place,
                                 "latitude": str(lat), "longitude": str(lon)},
                    "inService": in_service,
                    "message": {"messageTimestamp": {"messageDate": "2026-09-29", "messageTime": clock},
                                "display": "1 Page (Normal)",
                                "phase1": {f"phase1Line{n}": line for n, line in enumerate(lines, 1)},
                                "phase2": {f"phase2Line{n}": line for n, line in enumerate(phase2, 1)}}}}


CMS_PAYLOAD = {"data": [
    cms_entry(1, "I-880", "South", 37.594, -122.05, ("MILPITAS  17 MIN", "SJ ARPT   25 MIN", "MENLO PRK 13 MIN")),
    cms_entry(2, "I-680", "North", 37.573, -121.886, ("DUBLIN    14 MIN", "WALNUT CR 32 MIN", "ANTIOCH   66 MIN"),
              place="Sunol", clock="22:26:10"),
    cms_entry(3, "I-880", "North", 37.65, -122.1, ("S101 FULL CLSURE", "AT SF JCT 80/101", "NOV 6- NOV 9")),
    cms_entry(4, "US-101", "South", 37.44, -122.14, ("SJ ARPT   22 MIN", "MILPITAS  27 MIN", "LOS GATOS 26 MIN")),
    cms_entry(5, "SR-84", "East", 37.49, -122.14, ("", "", ""), phase2=("FREMONT   13 MIN", "HAYWARD   28 MIN",
                                                                         "MILPITAS  23 MIN")),
    cms_entry(6, "I-680", "South", 37.45, -121.9, ("Not Reported",) * 3, in_service="false"),
]}


@pytest.fixture(autouse=True)
def quiet_extras(monkeypatch):
    """No test reaches BART's advisories, Caltrans' signs or NOAA's observed level: they read the
    samples above (advisory, elevators fine, 56 trains; the signs; the water 1.1 ft above the
    prediction) unless a test says otherwise."""
    def status(now, task):
        task.raise_if_cancelled()
        return {"time": now.isoformat(), "advisories": sources.parse_bart_advisories(BSA_DELAY),
                "elevators": sources.parse_bart_elevators(ELEVATORS_FINE), "trains": 56}

    def signs(routes, task):
        task.raise_if_cancelled()
        return sources.parse_signs(CMS_PAYLOAD, routes)

    def water(station, task):
        task.raise_if_cancelled()
        stamp = NOW - timedelta(minutes=6)
        return {"time": stamp.astimezone(timezone.utc).isoformat(), "height": 4.6, "quality": "p"}

    monkeypatch.setattr(sources, "fetch_bart_status", status)
    monkeypatch.setattr(sources, "fetch_signs", signs)
    monkeypatch.setattr(sources, "fetch_water_level", water)
    monkeypatch.setattr(sources, "fetch_bike_stations", lambda task: sources.parse_bike_stations(BIKE_INFO))
    monkeypatch.setattr(sources, "fetch_bike_status", lambda ids, task: sources.parse_bike_status(BIKE_STATUS, set(ids)))
    # The Sierra's three readings stay out of these tests (tests/test_bay_commute_sierra.py has them).
    for name in ("fetch_road_conditions", "fetch_chain_controls", "fetch_resort"):
        monkeypatch.setattr(sierra, name, lambda *args: (_ for _ in ()).throw(OSError("offline")))


FREMONT = {"name": "Fremont", "abbr": "FRMT", "etd": [
    {"destination": "Richmond", "estimate": [
        {"minutes": "4", "platform": "2", "length": "6", "color": "ORANGE", "hexcolor": "#ff9933", "delay": "143",
         "cancelflag": "0"},
        {"minutes": "19", "platform": "2", "length": "5", "color": "ORANGE", "hexcolor": "#ff9933", "delay": "0",
         "cancelflag": "0"}]}]}
NETWORK_PAYLOAD = {"root": {"station": [BART_PAYLOAD["root"]["station"][0], FREMONT]}}


def test_the_network_reading_keeps_each_trains_delay_and_the_next_trains_cars():
    network = sources.parse_bart_network(NETWORK_PAYLOAD, NOW)

    assert sources.valid_bart_network(network) and [station["code"] for station in network["stations"]] == ["WARM", "FRMT"]
    richmond = sources.pick_bart_station(network, "FRMT")["lines"][0]
    assert richmond["delays"] == [143, 0] and richmond["cars"] == 6 and richmond["platform"] == "2"
    # Once the late train has gone its delay goes with it.
    later = sources.coming_trains({"lines": [richmond]}, NOW + timedelta(minutes=10))
    assert later[0]["delays"] == [0] and len(later[0]["departures"]) == 1
    # Drawn at random among the stations with trains, or the one named.
    assert sources.pick_bart_station(network, None, choose=lambda stations: stations[-1])["code"] == "FRMT"
    assert sources.pick_bart_station(network, "WARM", choose=lambda stations: stations[-1])["code"] == "WARM"
    assert sources.pick_bart_station({"stations": []}) is None


def test_the_page_draws_a_bart_station_at_random_unless_one_is_fixed(plugin, monkeypatch):
    mock_sources(monkeypatch, [])
    monkeypatch.setattr(sources, "fetch_bart_network", lambda now, task: sources.parse_bart_network(NETWORK_PAYLOAD, now))
    monkeypatch.setattr(sources.random, "choice", lambda stations: stations[-1])

    drawn = plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    fixed = plugin._payload({**SETTINGS, "bartMode": "fixed", "bartStation": "warm"}, NOW, allow_network=False,
                            context=context())

    assert drawn["bart"]["data"]["code"] == "FRMT" and fixed["bart"]["data"]["code"] == "WARM"
    assert drawn["station"] == "9414523"


def test_bart_departures_become_clock_times_and_drop_cancelled_and_departed_trains():
    data = sources.parse_bart(BART_PAYLOAD, NOW)

    assert data["station"] == "Warm Springs/South Fremont" and sources.valid_bart(data)
    assert [len(line["departures"]) for line in data["lines"]] == [2, 1, 1]  # the cancelled train is gone
    assert [line["line"] for line in data["lines"]] == ["orange", "orange", "green"]
    from plugins.bay_commute.map_view import source_logo
    assert all(source_logo(f"bart-{name}", 12) is not None for name in sources.BART_LINES)
    lines = sources.coming_trains(data, NOW + timedelta(minutes=6))
    assert [(line["destination"], [stamp.strftime("%H:%M") for stamp in line["departures"]]) for line in lines] == [
        ("Berryessa", ["22:43", "23:03"])]
    assert sources.bart_station_setting("frmt") == "FRMT" and sources.bart_station_setting("../x") == "WARM"
    with pytest.raises(ValueError):
        sources.parse_bart({"root": {"station": []}}, NOW)


def test_buoy_page_gives_waves_period_swell_and_water_temperature():
    data = sources.parse_buoy(BUOY_PAGE)

    assert data == {"time": "2026-10-25T15:00:00+00:00", "wave_ft": 3.0, "period_s": 8.3, "swell_dir": "NW",
                    "water_f": 64.0, "wind_kt": 3.9, "wind_dir": "NE"}
    # A significant wave height and dominant period win over the swell's when reported.
    measured = sources.parse_buoy(BUOY_PAGE.replace("Wave Summary", "Wave Height: 4.6 ft\nDominant Wave Period: 11 sec"))
    assert (measured["wave_ft"], measured["period_s"]) == (4.6, 11.0)
    assert sources.valid_buoy(data) and not sources.valid_buoy({"time": data["time"]})
    with pytest.raises(ValueError):
        sources.parse_buoy("Station 46026\nno observation")


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setenv("BAY_COMMUTE_CACHE_DIR", str(tmp_path / "bay-cache"))
    return BayCommute({"id": "bay_commute"})


def mock_sources(monkeypatch, calls):
    def roads(routes, now, task, **kwargs):
        task.raise_if_cancelled()
        calls.append("roads")
        return road_data(now)
    def tides(station, now, task):
        task.raise_if_cancelled()
        calls.append("tides")
        return tide_data(now)
    monkeypatch.setattr(sources, "fetch_roads", roads)
    monkeypatch.setattr(sources, "fetch_tides", tides)


def test_csv_filters_finished_cancelled_dates_and_preserves_current_vs_planned():
    rows = [csv_row(), csv_row("I-680", index="plan", isCode1097="false"),
            csv_row("SR-84", index="cancelled", isCode1022="true"),
            csv_row(index="finished", isCode1098="true"),
            csv_row(index="expired", closureEndDate="2026-09-29", closureEndTime="21:00:00"),
            csv_row("SR-1", index="other")]
    result = sources.parse_roads_csv(csv_text(rows), sources.DEFAULT_ROUTES, NOW)
    assert [row["id"] for row in result["items"]] == ["closure-1", "plan"]
    assert sources.road_state(result["items"][0], NOW) == "active"
    assert sources.road_state(result["items"][1], NOW) == "scheduled_now"
    assert sources.parse_time(result["source_updated_at"]) == NOW


def test_valid_empty_filter_is_success_but_malformed_selected_row_is_failure():
    assert sources.parse_roads_csv(csv_text([csv_row("SR-1")]), ("I-880",), NOW)["items"] == []
    with pytest.raises(ValueError, match="schema"):
        sources.parse_roads_csv("<html>maintenance</html>", sources.DEFAULT_ROUTES, NOW)
    with pytest.raises(ValueError, match="invalid dates"):
        sources.parse_roads_csv(csv_text([csv_row(closureStartDate="bad")]), sources.DEFAULT_ROUTES, NOW)


def test_epoch_times_override_ambiguous_local_strings():
    row = csv_row(closureStartDate="invalid", closureStartEpoch=str(NOW.timestamp()-3600))
    result = sources.parse_roads_csv(csv_text([row]), sources.DEFAULT_ROUTES, NOW)
    assert sources.parse_time(result["items"][0]["start"]) == NOW-timedelta(hours=1)


def test_indefinite_official_sentinel_is_not_a_real_end_time():
    raw = csv_row(isClosureEndIndefinite="true", closureEndDate="2999-12-31",
                  closureEndTime="23:59:00", closureEndEpoch="32503708740")
    row = sources.parse_roads_csv(csv_text([raw]), sources.DEFAULT_ROUTES, NOW)["items"][0]
    assert row["end"] is None
    assert row["indefinite"] is True
    assert sources.road_state(row, NOW+timedelta(days=10)) == "active"


def test_caltrans_coordinates_preserved_as_real_numeric_positions():
    raw = csv_row(beginLatitude="37.589684", beginLongitude="-121.957626",
                  endLatitude="37.594945", endLongitude="-121.930611")
    row = sources.parse_roads_csv(csv_text([raw]), sources.DEFAULT_ROUTES, NOW)["items"][0]
    assert (row["begin_lat"],row["begin_lon"]) == (37.589684,-121.957626)
    assert (row["end_lat"],row["end_lon"]) == (37.594945,-121.930611)


@pytest.mark.parametrize("lat,lon", [("nan","-121.9"),("37.5","inf"),("91","-121.9"),
                                     ("37.5","-181"),("0","0"),("","-121.9"),
                                     ("Not Reported","Not Reported"),("-121.9","37.5")])
def test_invalid_coordinates_do_not_invent_a_map_position_or_hide_closure(lat,lon):
    raw = csv_row(beginLatitude=lat,beginLongitude=lon,endLatitude="37.6",endLongitude="-122.0")
    rows = sources.parse_roads_csv(csv_text([raw]),sources.DEFAULT_ROUTES,NOW)["items"]
    assert len(rows) == 1
    assert rows[0]["begin_lat"] is rows[0]["begin_lon"] is None
    assert (rows[0]["end_lat"],rows[0]["end_lon"]) == (37.6,-122.0)


def test_cache_schema_invalidates_pre_coordinate_payload(plugin,monkeypatch):
    mock_sources(monkeypatch,[])
    plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    identity={"routes":list(sources.DEFAULT_ROUTES),"window_days":7}
    cache_path=plugin._cache_dir()/plugin._cache_key("roads",identity)
    payload=json.loads(cache_path.read_text(encoding="utf-8"))
    payload["schema"]=1
    cache_path.write_text(json.dumps(payload),encoding="utf-8")
    assert plugin._read_cache("roads",identity) is None


def test_window_and_route_selection_keep_high_impact_current_closures_first():
    rows = [csv_row(index="lane"), csv_row("I-680", index="full", typeOfClosure="Full"),
            csv_row("SR-84", index="future", closureStartDate="2026-10-02", closureEndDate="2026-10-03"),
            csv_row(index="another", typeOfClosure="Full")]
    parsed = sources.parse_roads_csv(csv_text(rows), sources.DEFAULT_ROUTES, NOW)
    chosen = sources.select_roads(parsed["items"], NOW)
    assert chosen[0]["kind"] == "Full"
    assert {row["route"] for row in chosen} == set(sources.DEFAULT_ROUTES)
    limited = sources.parse_roads_csv(csv_text(rows), sources.DEFAULT_ROUTES, NOW, window_days=1)
    assert "future" not in {row["id"] for row in limited["items"]}


@pytest.mark.parametrize("value,expected", [(None,sources.DEFAULT_ROUTES), ("880,680,84",sources.DEFAULT_ROUTES),
                                           ("I880 SR84 I880",("I-880","SR-84"))])
def test_route_settings(value, expected):
    assert sources.routes_setting(value) == expected


@pytest.mark.parametrize("value", ["../../file", "I-880<svg>", "not a road"])
def test_invalid_routes_rejected(value):
    with pytest.raises(ValueError):
        sources.routes_setting(value)


class FakeClient:
    def __init__(self, now):
        self.now, self.calls = now, []

    def request_json(self, method, url, **kwargs):
        self.calls.append((method,url,kwargs))
        params = kwargs["params"]
        data = tide_data(self.now)
        key = "extremes" if params["interval"] == "hilo" else "curve"
        rows = [{"t": sources.parse_time(row["time"]).strftime("%Y-%m-%d %H:%M"),
                 "v": str(row["height"]), **({"type":row["type"]} if key == "extremes" else {})}
                for row in data[key]]
        return SimpleNamespace(data={"predictions":rows})


@pytest.mark.parametrize("now,points", [(NOW,192),
    (datetime(2026,10,31,20,tzinfo=sources.PACIFIC),196),
    (datetime(2026,3,7,20,tzinfo=sources.PACIFIC),188)])
def test_tides_request_local_two_day_range_via_gmt_and_validate_dst(now, points, monkeypatch):
    client = FakeClient(now)
    monkeypatch.setattr(sources, "get_http_client", lambda: client)
    task = context()
    result = sources.fetch_tides("9414523",now,task)
    assert len(result["curve"]) == points
    assert result["prediction_date"] == now.date().isoformat()
    assert len(client.calls) == 2
    for _,_,kwargs in client.calls:
        assert kwargs["context"] is task
        assert kwargs["max_bytes"] == 128*1024
        assert kwargs["params"]["time_zone"] == "gmt"
        assert kwargs["params"]["datum"] == "MLLW"


def test_noaa_rejects_empty_errors_partial_curve_and_nonfinite_values():
    begin = NOW.replace(hour=0,minute=0)
    end = begin+timedelta(days=2)
    for payload in ({"error":{"message":"no data"}}, {"predictions":[]},
                    {"predictions":[{"t":"2026-09-29 07:00","v":"nan"}]},
                    {"predictions":[{"t":"2026-09-29 07:00","v":"1.1"}]}):
        with pytest.raises(ValueError):
            sources.normalize_tides(payload,interval="15",begin=begin,end=end)


def test_independent_hourly_daily_cache_and_next_event_recomputed(plugin, monkeypatch):
    calls=[]
    mock_sources(monkeypatch,calls)
    first=plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    assert first["provenance"] == SourceProvenance.LIVE
    second=plugin._payload(SETTINGS,NOW+timedelta(minutes=30),allow_network=True,context=context())
    assert calls == ["roads","tides"]
    assert second["provenance"] == SourceProvenance.FRESH_CACHE
    plugin._payload(SETTINGS,NOW+timedelta(hours=1),allow_network=True,context=context())
    assert calls == ["roads","tides","roads"]
    plugin._payload(SETTINGS,NOW+timedelta(hours=2),allow_network=True,context=context())
    assert calls == ["roads","tides","roads","roads","tides"]
    before=sources.next_tides(first["tides"]["data"],NOW)["L"]["time"]
    after=sources.next_tides(first["tides"]["data"],NOW+timedelta(hours=1))["L"]["time"]
    assert before != after


def test_force_road_refresh_reuses_same_day_tides(plugin,monkeypatch):
    calls=[]
    mock_sources(monkeypatch,calls)
    plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    plugin._payload({**SETTINGS,"forceRefresh":True},NOW+timedelta(minutes=5),allow_network=True,context=context())
    assert calls == ["roads","tides","roads"]


def test_failure_retains_original_fetch_time_and_marks_stale_independently(plugin,monkeypatch):
    calls=[]
    mock_sources(monkeypatch,calls)
    first=plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    def fail(*args,**kwargs):
        raise OSError("offline")
    monkeypatch.setattr(sources,"fetch_roads",fail)
    result=plugin._payload(SETTINGS,NOW+timedelta(hours=1),allow_network=True,context=context())
    assert result["roads"]["state"] == "stale_cache"
    assert result["roads"]["fetched_at"] == first["roads"]["fetched_at"]
    assert result["tides"]["state"] == "fresh_cache"
    assert result["provenance"] == SourceProvenance.STALE_CACHE


def test_no_cache_failure_is_truthfully_unavailable_while_other_provider_succeeds(plugin,monkeypatch):
    mock_sources(monkeypatch,[])
    monkeypatch.setattr(sources,"fetch_roads",lambda *a,**k: (_ for _ in ()).throw(OSError("offline")))
    payload=plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    assert payload["roads"]["state"] == "unavailable"
    assert payload["tides"]["state"] == "live"
    assert payload["provenance"] == SourceProvenance.LOCAL_FALLBACK


def test_cache_only_makes_no_network_or_filesystem_mutations(plugin,monkeypatch):
    calls=[]
    mock_sources(monkeypatch,calls)
    empty=plugin._payload(SETTINGS,NOW,allow_network=False,context=context())
    assert not plugin._cache_dir().exists()
    assert empty["roads"]["state"] == "unavailable"
    plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    snapshot={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in plugin._cache_dir().iterdir()}
    plugin._payload({**SETTINGS,"forceRefresh":True},NOW+timedelta(minutes=1),allow_network=False,context=context())
    assert calls == ["roads","tides"]
    assert snapshot == {p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in plugin._cache_dir().iterdir()}


def test_cancellation_propagates_and_never_publishes_a_fallback_cache(plugin,monkeypatch):
    calls=[]
    mock_sources(monkeypatch,calls)
    task=context()
    task.cancel_event.set()
    with pytest.raises(TaskCancelled):
        plugin._payload(SETTINGS,NOW,allow_network=True,context=task)
    assert calls == []
    assert not plugin._cache_dir().exists()


def test_old_source_snapshot_is_stale_even_after_http_success(plugin,monkeypatch):
    mock_sources(monkeypatch,[])
    old=road_data()
    old["source_updated_at"]=(NOW-timedelta(hours=4)).isoformat()
    monkeypatch.setattr(sources,"fetch_roads",lambda *a,**k:old)
    payload=plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    assert payload["roads"]["state"] == "stale_cache"
    assert payload["provenance"] == SourceProvenance.STALE_CACHE


def test_repeated_old_roads_rest_without_blocking_tides_or_trains_and_recover(plugin, monkeypatch):
    from plugins.bay_commute import bay_commute as module
    from runtime.long_task_executor import InstanceIdentity

    monkeypatch.setattr(module, "current_instance_identity", lambda: InstanceIdentity("test-instance", 3, 5))
    mock_sources(monkeypatch, [])
    old = road_data()
    old["source_updated_at"] = (NOW - timedelta(hours=4)).isoformat()
    calls = []

    def fetch(routes, now, task, **kwargs):
        calls.append(now)
        return old if len(calls) < 3 else road_data(now)

    monkeypatch.setattr(sources, "fetch_roads", fetch)
    start = NOW + timedelta(minutes=50)
    def read(minutes):
        return plugin._payload(SETTINGS, start + timedelta(minutes=minutes), allow_network=True, context=context())

    first = read(0)
    repeat = read(30)
    assert len(calls) == 2
    assert first["roads"]["error"] == "source_timestamp_stale"
    assert repeat["roads"]["error"] == "source_unchanged"
    assert repeat["roads"]["next_retry_at"] == (start + timedelta(minutes=90)).isoformat()
    with monkeypatch.context() as guard:
        guard.setattr(sources, "fetch_signs", lambda *a: pytest.fail("road extras retried"))
        held = read(60)
    assert len(calls) == 2 and held["roads"]["fetched_at"] == repeat["roads"]["fetched_at"]
    assert held["roads"]["data"]["source_updated_at"] == old["source_updated_at"]
    assert held["provenance"] == SourceProvenance.STALE_CACHE
    assert held["tides"]["state"] == held["bart"]["state"] == "live"
    path = plugin._cache_dir() / "source-health.json"
    assert path.stat().st_size < 4096
    text = path.read_text(encoding="utf-8")
    assert all(private not in text for private in ("I-880", "9414523", "Warm Springs", "Oakland", "Adeline"))
    report = json.loads(text)
    assert report["schema"] == 1 and "settings_hash" not in report
    assert report["instance_uuid"] == "test-instance"
    assert report["structural_generation"] == 3 and report["settings_revision"] == 5
    assert report["checked_at"] == (start + timedelta(minutes=60)).isoformat()
    roads = report["sources"]["roads"]
    assert roads["state"] == "stale_cache" and roads["reason"] == "source_unchanged"
    assert roads["age_seconds"] == 350 * 60 and roads["fetch_age_seconds"] == 30 * 60
    assert roads["next_retry_at"] == repeat["roads"]["next_retry_at"]
    assert report["sources"]["tides"]["age_seconds"] == report["sources"]["bart"]["age_seconds"] == 0
    assert read(90)["provenance"] == SourceProvenance.LIVE and len(calls) == 3
    roads = json.loads(path.read_text(encoding="utf-8"))["sources"]["roads"]
    assert roads["reason"] == "" and roads["next_retry_at"] is None and roads["age_seconds"] == 0


def test_forced_refresh_bypasses_road_rest_and_ignores_older_snapshots(plugin, monkeypatch):
    mock_sources(monkeypatch, [])
    old = road_data()
    old["source_updated_at"] = (NOW - timedelta(hours=4)).isoformat()
    earlier = {**old, "source_updated_at": (NOW - timedelta(hours=5)).isoformat()}
    sequence = iter([old, old, earlier, road_data()])
    monkeypatch.setattr(sources, "fetch_roads", lambda *a, **kw: next(sequence))

    def read(minutes):
        return plugin._payload({**SETTINGS, "forceRefresh": True}, NOW + timedelta(minutes=minutes),
                               allow_network=True, context=context())["roads"]
    first = read(0)
    assert read(1)["error"] == "source_unchanged"
    assert read(2)["data"] == first["data"]
    assert read(3)["state"] == "live"


def test_road_rest_survives_redraw_without_renewing_the_report(plugin, monkeypatch):
    mock_sources(monkeypatch, [])
    old = road_data()
    monkeypatch.setattr(sources, "fetch_roads", lambda *a, **kw: old)
    plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    one_hour = NOW + timedelta(minutes=61)
    stale = plugin._payload(SETTINGS, one_hour, allow_network=True, context=context())["roads"]
    # The previous successful copy was fresh. Only a second stale response justifies the longer rest.
    assert stale["next_retry_at"] == (one_hour + timedelta(minutes=15)).isoformat()
    path = plugin._cache_dir() / "source-health.json"
    saved = path.read_bytes()
    redrawn = plugin._payload(SETTINGS, one_hour + timedelta(minutes=3), allow_network=False, context=context())
    assert redrawn["roads"]["state"] == "stale_cache" and redrawn["roads"]["retry_deferred"]
    assert redrawn["roads"]["fetched_at"] == stale["fetched_at"]
    assert path.read_bytes() == saved


def test_status_file_failure_leaves_page_healthy(plugin, monkeypatch):
    from utils.cache_manager import CacheError, CacheNamespace

    put = CacheNamespace.put_bytes
    def fail_report(namespace, key, data, **kwargs):
        if key == "source-health.json":
            raise CacheError("no diagnostics space")
        return put(namespace, key, data, **kwargs)
    monkeypatch.setattr(CacheNamespace, "put_bytes", fail_report)
    mock_sources(monkeypatch, [])
    data = plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    assert data["provenance"] == SourceProvenance.LIVE
    assert not (plugin._cache_dir() / "source-health.json").exists()


def test_road_deadline_does_not_consume_the_page_budget(plugin, monkeypatch):
    mock_sources(monkeypatch, [])
    task = context()
    def fail(routes, now, child, **kwargs):
        assert child.deadline_monotonic < task.deadline_monotonic
        raise TaskDeadlineExceeded("private request detail")
    monkeypatch.setattr(sources, "fetch_roads", fail)
    result = plugin._payload(SETTINGS, NOW, allow_network=True, context=task)
    assert result["roads"]["error"] == "source_deadline"
    assert result["roads"]["state"] == "unavailable"
    assert result["tides"]["state"] == result["bart"]["state"] == "live"
    assert result["provenance"] == SourceProvenance.LOCAL_FALLBACK
    report = (plugin._cache_dir() / "source-health.json").read_text(encoding="utf-8")
    assert "private" not in report and json.loads(report)["sources"]["roads"]["reason"] == "source_deadline"


def test_missing_record_timestamp_keeps_last_age_but_hides_expired_rows(plugin, monkeypatch):
    mock_sources(monkeypatch, [])
    plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    broken = csv_text([csv_row(recordEpoch="")])
    monkeypatch.setattr(sources, "fetch_roads", lambda routes, now, task, **kw:
                        sources.parse_roads_csv(broken, routes, now))
    payload = plugin._payload(SETTINGS, NOW + timedelta(hours=49), allow_network=True, context=context())
    assert payload["roads"]["state"] == "unavailable" and payload["roads"]["data"] == {}
    status = json.loads((plugin._cache_dir() / "source-health.json").read_text(encoding="utf-8"))
    assert status["sources"]["roads"]["reason"] == "source_timestamp_missing"
    assert status["sources"]["roads"]["age_seconds"] == 49 * 3600


@pytest.mark.parametrize("theme", ["day", "night"])
def test_stale_closures_show_source_time_and_never_claim_live_work(plugin, monkeypatch, theme):
    mock_sources(monkeypatch, [])
    old = road_data()
    old["source_updated_at"] = (NOW - timedelta(hours=4)).isoformat()
    monkeypatch.setattr(sources, "fetch_roads", lambda *a, **kw: old)
    payload = plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    with render_page((800, 480), payload, {"themeMode": theme}, NOW) as page:
        drawn = dict(page.info["bay_text_bounds"])
        title = next(text for text in drawn if "已过期" in text)
        x0, y0, x1, y1 = drawn[title]
        assert "09/29 18:30" in title and "4 小时前" in title
        assert 223 <= x0 < x1 <= 483 and 75 <= y0 < y1 <= 103
        assert "待确认" in drawn and not {"管制中", "时段内待核实", "待开始", "距计划结束", "距计划开始"} & drawn.keys()
        assert not any(text.startswith("确认管制 ") for text in drawn)
        assert any("NOAA 预测" in text for text in drawn)


@pytest.mark.parametrize("hours", [None, 49, -2])
def test_missing_expired_future_road_time_never_certifies_active_closures(plugin, monkeypatch, hours):
    mock_sources(monkeypatch, [])
    invalid = {**road_data(), "source_updated_at": (NOW - timedelta(hours=hours)).isoformat() if hours else None}
    monkeypatch.setattr(sources, "fetch_roads", lambda *a, **kw: invalid)
    result = plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    assert result["roads"]["state"] in {"unavailable", "stale_cache"}
    assert not result["roads"]["data"].get("items")
    assert result["tides"]["state"] == "live"


def test_changed_route_settings_never_show_another_route_cache(plugin,monkeypatch):
    mock_sources(monkeypatch,[])
    plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    payload=plugin._payload({**SETTINGS,"routes":"I-80"},NOW,allow_network=False,context=context())
    assert payload["roads"]["state"] == "unavailable"
    assert payload["tides"]["state"] == "fresh_cache"


def test_empty_road_filter_attests_success_and_avoids_fake_closures(plugin,monkeypatch):
    mock_sources(monkeypatch,[])
    monkeypatch.setattr(sources,"fetch_roads",lambda *a,**k:{"items":[],"source_updated_at":NOW.isoformat()})
    payload=plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    assert payload["roads"]["state"] == "live"
    assert payload["provenance"] == SourceProvenance.LIVE
    recorded=[]
    original=Canvas.text
    def capture(self,xy,text,*args,**kwargs):
        recorded.append(str(text))
        return original(self,xy,text,*args,**kwargs)
    monkeypatch.setattr(Canvas,"text",capture)
    image=render_page((800,480),payload,{},NOW)
    assert image.size == (800,480)
    assert "所选路线暂无封闭记录" in recorded


def test_pillow_day_night_render_and_cache_display_provenance(plugin,monkeypatch):
    mock_sources(monkeypatch,[])
    monkeypatch.setattr(sources,"local_now",lambda now=None:now or NOW)
    device=SimpleNamespace(get_resolution=lambda:(800,480),
                           get_config=lambda key=None,default=None:({"orientation":"horizontal","timezone":"America/Los_Angeles"}.get(key,default)))
    payload=plugin._payload(SETTINGS,NOW,allow_network=True,context=context())
    day=render_page((800,480),payload,{"_inkypi_theme":{"mode":"day"}},NOW)
    night=render_page((800,480),payload,{"_inkypi_theme":{"mode":"night"}},NOW)
    assert day.getpixel((0,0)) != night.getpixel((0,0))
    assert day.mode == night.mode == "RGB"
    result=plugin.generate_image({**SETTINGS,"_theme_render_only":True,"_inkypi_theme":{"mode":"day"}},device)
    assert read_source_provenance(result) == SourceProvenance.FRESH_CACHE


def test_buoy_is_drawn_beside_the_tides_and_never_decides_provenance(plugin, monkeypatch):
    mock_sources(monkeypatch, [])
    payload = plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    assert payload["buoy"]["state"] == "live" and payload["provenance"] == SourceProvenance.LIVE
    with_buoy = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW)
    without = render_page((800, 480), {**payload, "buoy": {"state": "unavailable", "data": {}}},
                          {"_inkypi_theme": {"mode": "day"}}, NOW)
    from plugins.bay_commute.command_render import BUOY_Y
    row = (510, BUOY_Y - 4, 790, BUOY_Y + 12)
    assert with_buoy.crop(row).tobytes() != without.crop(row).tobytes()
    assert with_buoy.crop((0, 100, 460, 480)).tobytes() == without.crop((0, 100, 460, 480)).tobytes()

    monkeypatch.setattr(sources, "fetch_buoy", lambda task: (_ for _ in ()).throw(OSError("offline")))
    later = plugin._payload({**SETTINGS, "forceRefresh": True}, NOW + timedelta(hours=7), allow_network=True,
                            context=context())
    assert later["buoy"]["state"] == "unavailable"
    assert later["provenance"] != SourceProvenance.LOCAL_FALLBACK


def test_the_tide_readouts_are_set_in_space_grotesk_with_inter_standing_in(monkeypatch, tmp_path):
    from plugins.bay_commute import command_render

    assert command_render.font(32, "display").getname()[0] == "Space Grotesk"
    monkeypatch.setattr(command_render, "DISPLAY_FACE", (tmp_path / "missing.ttf", None))
    command_render.font.cache_clear()
    try:
        assert command_render.font(32, "display").getname()[0] == command_render.font(32, "number").getname()[0]
    finally:
        command_render.font.cache_clear()


def test_bart_departures_sit_under_the_buoy_and_never_decide_provenance(plugin, monkeypatch):
    mock_sources(monkeypatch, [])
    payload = plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    assert payload["bart"]["state"] == "live" and payload["provenance"] == SourceProvenance.LIVE
    recorded = []
    original = Canvas.text

    def capture(self, xy, text, *args, **kwargs):
        recorded.append(str(text))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(Canvas, "text", capture)
    with_bart = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW)
    assert {"Warm Springs", "Daly City", "Berryessa", "22:35"} <= set(recorded)
    without = render_page((800, 480), {**payload, "bart": {"state": "unavailable", "data": {}}},
                          {"_inkypi_theme": {"mode": "day"}}, NOW)
    assert with_bart.crop((510, 395, 790, 444)).tobytes() != without.crop((510, 395, 790, 444)).tobytes()
    assert with_bart.crop((0, 100, 460, 480)).tobytes() == without.crop((0, 100, 460, 480)).tobytes()


def test_bart_rows_lead_from_destination_to_times_along_the_line_level_with_the_bullet(monkeypatch):
    payload = {"roads": {"state": "live", "data": {"items": []}, "fetched_at": NOW.isoformat()},
               "tides": {"state": "live", "data": tide_data(NOW), "fetched_at": NOW.isoformat()},
               "buoy": {"state": "live", "data": sources.parse_buoy(BUOY_PAGE)},
               "bart": {"state": "live", "data": sources.parse_bart(BART_PAYLOAD, NOW)},
               "routes": [], "station": "9414523", "window_days": 7, "nearby_cameras": {}}
    rows = {}
    original = Canvas.text

    def capture(self, xy, text, *args, **kwargs):
        width = original(self, xy, text, *args, **kwargs)
        rows[str(text)] = (round(xy[0]), round(xy[1]), width)
        return width

    monkeypatch.setattr(Canvas, "text", capture)
    image = render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW)
    x, y, width = rows["Daly City"]
    green = (0x33, 0x99, 0x33)
    # The leader runs in the line's green from after the name, level with the capitals' middle.
    leader = [row for row in range(y - 4, y + 14) if image.getpixel((x + round(width) + 20, row)) == green]
    assert leader and min(leader) <= y + 4 <= max(leader)
    # The lettered bullet is centred on that same middle.
    bullet = [row for row in range(y - 6, y + 16)
              if any(image.getpixel((column, row)) != image.getpixel((505, row)) for column in range(512, 524))]
    assert abs((min(bullet) + max(bullet)) / 2 - (y + 4)) <= 1
    # The station's stop ring before its name shares its outline between the lines calling there.
    name_x, name_y, _width = rows["Warm Springs"]
    ring = image.crop((name_x - 16, name_y - 4, name_x - 2, name_y + 13)).get_flattened_data()

    def near(colour):
        return any(sum(abs(a - b) for a, b in zip(pixel, colour)) < 30 for pixel in ring)

    assert near((0xff, 0x99, 0x33)) and near(green)


def test_bart_rows_give_the_next_trains_cars_and_mark_late_trains_red(monkeypatch):
    fremont = sources.pick_bart_station(sources.parse_bart_network(NETWORK_PAYLOAD, NOW), "FRMT")
    payload = {"roads": {"state": "live", "data": {"items": []}, "fetched_at": NOW.isoformat()},
               "tides": {"state": "live", "data": tide_data(NOW), "fetched_at": NOW.isoformat()},
               "buoy": {"state": "live", "data": sources.parse_buoy(BUOY_PAGE)},
               "bart": {"state": "live", "data": fremont},
               "routes": [], "station": "9414523", "window_days": 7, "nearby_cameras": {}}
    recorded = []
    original = Canvas.text

    def capture(self, xy, text, size=13, color="ink", *args, **kwargs):
        recorded.append((str(text), color))
        return original(self, xy, text, size, color, *args, **kwargs)

    monkeypatch.setattr(Canvas, "text", capture)
    render_page((800, 480), payload, {"_inkypi_theme": {"mode": "day"}}, NOW)
    late, on_time = [(NOW + timedelta(minutes=wait)).astimezone(sources.PACIFIC).strftime("%H:%M") for wait in (4, 19)]
    assert {("1 班晚点", "red"), ("6节", "muted"), (late, "red"), (on_time, "blue")} <= set(recorded)


def test_bart_keeps_each_trains_length_and_line_and_the_row_follows_the_next_train_to_come():
    richmond = sources.pick_bart_station(sources.parse_bart_network(NETWORK_PAYLOAD, NOW), "FRMT")["lines"][0]
    assert richmond["lengths"] == [6, 5] and richmond["cars"] == 6 and richmond["train_lines"] == ["orange", "orange"]
    # Once the six-car train has gone, the row's train is the five-car one after it.
    later = sources.coming_trains({"lines": [richmond]}, NOW + timedelta(minutes=10))[0]
    assert later["cars"] == 5 and later["lengths"] == [5] and later["next_line"] == "orange"
    # A reading kept from before lengths and lines were kept still gives its first train's cars.
    kept = {key: value for key, value in richmond.items() if key not in ("lengths", "train_lines")}
    kept_later = sources.coming_trains({"lines": [kept]}, NOW + timedelta(minutes=10))[0]
    assert kept_later["cars"] == 6 and "next_line" not in kept_later
    # Trains BART gives no length read as None, and two leaving together never compare lengths.
    assert [line["lengths"] for line in sources.parse_bart(BART_PAYLOAD, NOW)["lines"]] == [[None, None], [None], [None]]
    together = {"root": {"station": [{"name": "Fremont", "abbr": "FRMT", "etd": [{"destination": "Richmond", "estimate": [
        {"minutes": "4", "length": "6", "hexcolor": "#ff9933"}, {"minutes": "4", "hexcolor": "#ff9933"}]}]}]}}
    assert sources.parse_bart(together, NOW)["lines"][0]["lengths"] == [6, None]
    # A destination two lines serve: each train keeps its own line, the row the next one's.
    mixed = sources.parse_bart({"root": {"station": [{"name": "12th St. Oakland City Center", "etd": [
        {"destination": "Richmond", "estimate": [{"minutes": "2", "length": "5", "color": "ORANGE"},
                                                 {"minutes": "9", "length": "6", "color": "RED"}]}]}]}}, NOW)
    assert mixed["lines"][0]["line"] == "orange" and mixed["lines"][0]["train_lines"] == ["orange", "red"]
    next_red = sources.coming_trains(mixed, NOW + timedelta(minutes=4))[0]
    assert next_red["next_line"] == "red" and next_red["cars"] == 6


def bart_rows_page(monkeypatch, etds, mode="day", at=NOW, status=None):
    """The page for one station whose destinations are ``etds`` (BART's own shape) read at NOW and
    drawn ``at``, with where each text went: {text: (x, y, width)}."""
    reading = {"root": {"station": [{"name": "Fremont", "abbr": "FRMT", "etd": etds}]}}
    payload = {"roads": {"state": "live", "data": {"items": []}, "fetched_at": NOW.isoformat()},
               "tides": {"state": "live", "data": tide_data(NOW), "fetched_at": NOW.isoformat()},
               "buoy": {"state": "live", "data": sources.parse_buoy(BUOY_PAGE)},
               "bart": {"state": "live", "data": sources.parse_bart(reading, NOW)},
               "bart_status": status or {"state": "unavailable"},
               "routes": [], "station": "9414523", "window_days": 7, "nearby_cameras": {}}
    rows = {}
    original = Canvas.text

    def capture(self, xy, text, *args, **kwargs):
        width = original(self, xy, text, *args, **kwargs)
        rows[str(text)] = (round(xy[0]), round(xy[1]), width)
        return width

    monkeypatch.setattr(Canvas, "text", capture)
    return render_page((800, 480), payload, {"_inkypi_theme": {"mode": mode}}, at), rows


def bart_etd(destination, line, hexcolor, minutes, length):
    return {"destination": destination, "estimate": [
        {"minutes": str(wait), "length": str(length), "color": line, "hexcolor": hexcolor, "cancelflag": "0"}
        for wait in minutes]}


def stripe_runs(image, row, colour, left=529, right=784):
    """The runs of ``colour`` along ``row`` between ``left`` and ``right``, as (first x, last x)."""
    runs = []
    for x in range(left, right):
        if image.getpixel((x, row)) == colour:
            if runs and runs[-1][1] == x - 1:
                runs[-1] = (runs[-1][0], x)
            else:
                runs.append((x, x))
    return runs


def stripe_rows(image, x, colour, top, bottom):
    return [y for y in range(top, bottom) if image.getpixel((x, y)) == colour]


@pytest.mark.parametrize("mode", ["day", "night"])
def test_bart_rows_draw_the_next_train_as_long_as_it_runs_on_one_scale(monkeypatch, mode):
    from PIL import ImageColor

    from plugins.bay_commute.command_render import BART_LINE_COLOURS

    image, rows = bart_rows_page(monkeypatch, [
        bart_etd("Millbrae", "RED", "#ff0000", (4, 25, 45), 5),
        bart_etd("SFO/Millbrae", "YELLOW", "#ffff33", (9, 29, 49), 10),
        bart_etd("Dublin/Pleasanton", "BLUE", "#0099cc", (14, 34), 3)], mode)
    # Ten cars beside three times take the room the whole name would; three cars leave it.
    assert "SFO" in rows and "SFO/Millbrae" not in rows and "Dublin/Pleasanton" in rows
    assert {"5节", "10节", "3节"} <= set(rows)
    trains = {}
    for name, line, cars in (("Millbrae", "red", 5), ("SFO", "yellow", 10), ("Dublin/Pleasanton", "blue", 3)):
        _x, y, _width = rows[name]
        colour = ImageColor.getrgb(BART_LINE_COLOURS[line])
        # One run of the line's own colour (BART's, not the feed's) per car along its stripe.
        runs = stripe_runs(image, y + 5, colour)
        assert len(runs) == cars
        first_time = min(x for text, (x, row_y, _w) in rows.items() if row_y == y and ":" in text)
        assert runs[-1][1] < first_time - 3
        # A slim uninterrupted livery band below a dark window and a light sill.
        x = runs[0][0] + 2
        assert stripe_rows(image, x, colour, y - 6, y + 16) == [y + 5, y + 6]
        assert max(image.getpixel((x, y + 3))) < 128
        assert min(image.getpixel((x, y + 4))) >= 224
        trains[cars] = runs
    # One scale for the page: every car as wide (7 to 12 px), the same pitch, the same nose.
    widths = {run[1] - run[0] + 1 for runs in trains.values() for run in runs[:-1]}
    pitches = {later[0] - earlier[0] for runs in trains.values() for earlier, later in zip(runs, runs[1:])}
    noses = {runs[-1][1] - runs[-1][0] + 1 for runs in trains.values()}
    assert len(widths) == 1 and 7 <= min(widths) <= 12 and len(pitches) == 1 and len(noses) == 1
    span = {cars: runs[-1][1] - runs[0][0] + 1 for cars, runs in trains.items()}
    assert span[3] < span[5] < span[10]


def test_bart_trains_take_the_widest_cars_the_tightest_row_allows(monkeypatch):
    from plugins.bay_commute.command_render import row_plan, train_shape_for

    # Two trains with room to spare: wide cars, as wide as lets the rows stand as a table (their
    # length labels in one column after the wider destination).
    image, rows = bart_rows_page(monkeypatch, [bart_etd("Millbrae", "RED", "#ff0000", (4, 25, 45), 5),
                                               bart_etd("Berryessa", "ORANGE", "#ff9933", (17, 37), 6)])
    _x, y, _width = rows["Millbrae"]
    runs = stripe_runs(image, y + 5, (0xed, 0x1c, 0x24))
    assert len(runs) == 5 and 10 <= runs[0][1] - runs[0][0] + 1 <= 12
    assert rows["5节"][0] == rows["6节"][0]
    # Under an advisory and elevator notes the rows close up, and the body with them, rail and all
    # clear of the next row; its stripe keeps both rows of colour.
    busy = {"state": "live", "data": {"time": NOW.isoformat(), "advisories": sources.parse_bart_advisories(BSA_DELAY),
                                      "elevators": sources.parse_bart_elevators(ELEVATORS_OUT), "trains": 56}}
    # An exception keeps the notice in its original, two-line layout.
    busy["data"]["advisories"][0]["text"] += " Except holidays."
    image, rows = bart_rows_page(monkeypatch, [
        bart_etd("Millbrae", "RED", "#ff0000", (4, 25, 45), 5),
        bart_etd("Antioch", "YELLOW", "#ffff33", (9, 29, 49), 9),
        bart_etd("Berryessa", "ORANGE", "#ff9933", (17, 37), 6)], status=busy)
    first, second = rows["Millbrae"][1], rows["Antioch"][1]
    assert second - first <= 16
    runs = stripe_runs(image, first + 5, (0xed, 0x1c, 0x24))
    assert len(runs) == 5 and len(stripe_rows(image, runs[0][0] + 2, (0xed, 0x1c, 0x24), first - 6, second)) == 2
    page = Canvas({"_inkypi_theme": {"mode": "day"}})
    lines = sources.coming_trains(sources.parse_bart({"root": {"station": [{"name": "Fremont", "etd": [
        bart_etd("Antioch", "YELLOW", "#ffff33", (9, 29, 49), 9)]}]}}, NOW), NOW)
    shape = train_shape_for([row_plan(page, line) for line in lines], 15.3)
    assert shape.height + 3 <= 15 - 2


@pytest.mark.parametrize("mode", ["day", "night"])
@pytest.mark.parametrize("width, cars", [(5, 10), (7, 9), (9, 6), (12, 2), (12, 1)])
def test_bart_icons_keep_the_cab_wheels_and_track_in_their_row(mode, width, cars):
    from PIL import ImageChops

    from plugins.bay_commute.command_render import draw_train, train_shape, train_width

    page = Canvas({"themeMode": mode})
    shape = train_shape(width, 10)
    front, middle = 684, 388
    left = front + 1 - train_width(cars, shape)
    top = middle - shape.height // 2
    bottom = top + shape.height - 1
    with page.image as image, image.copy() as empty:
        draw_train(page, left - 5, front, middle, cars, "#ffe600", shape)
        x0, y0, x1, y1 = ImageChops.difference(image, empty).getbbox()
        assert left - 5 <= x0 < x1 <= front + 3 and top <= y0 < y1 <= top + 13
        assert len(stripe_runs(image, middle + 1, (255, 230, 0))) == cars
        # The nose projects beyond the roof.
        assert image.getpixel((front, top)) == empty.getpixel((front, top))
        assert image.getpixel((front, middle + 1)) != empty.getpixel((front, middle + 1))
        # The rail must run through the axles and lower rims, not below two-pixel legs.
        # Sample its steel at the clear end, then check the whole channel around each hub.
        steel = image.getpixel((front + 1, bottom + 1))
        assert image.getpixel((front + 1, bottom + 2)) == steel != empty.getpixel((front + 1, bottom + 2))
        centres = [left + 1, *(left + i * (width + 1) - 1 for i in range(1, cars)), front - 5]
        for x in centres:
            rim = image.getpixel((x, bottom + 2))
            assert min(image.getpixel((x, bottom + 1))) > 240
            assert max(rim) < 64 and rim != steel
            assert image.getpixel((x - 1, bottom + 1)) == image.getpixel((x + 1, bottom + 1)) == rim
        for a, b in zip(centres, centres[1:]):
            assert any(image.getpixel((x, bottom + 1)) == steel for x in range(a, b))
            assert any(image.getpixel((x, bottom + 2)) == steel for x in range(a, b))
        rail = {image.getpixel((x, bottom + 3)) for x in range(left, front + 2)}
        assert len(rail) == 1 and steel not in rail and empty.getpixel((left, bottom + 3)) not in rail


@pytest.mark.parametrize("cars", [9, 10])
def test_bart_long_trains_keep_the_short_station_names_and_all_three_times(monkeypatch, cars):
    image, _ = bart_rows_page(monkeypatch, [
        bart_etd("SF Airport", "YELLOW", "#ffff33", (22, 30, 42), cars),
        bart_etd("Pittsburg/Bay Point", "YELLOW", "#ffff33", (23, 43, 63), cars),
        bart_etd("Antioch", "YELLOW", "#ffff33", (31, 54, 71), cars)])
    with image:
        # Page.text records what was actually drawn, after any ellipsis.
        labels = image.info["bay_text_bounds"]
        for station in ("SF Airport", "Pittsburg", "Antioch"):
            _, y, last, _ = dict(labels)[station]
            times = [box[0] for text, box in labels if box[1] == y and ":" in text]
            train = stripe_runs(image, y + 5, (255, 230, 0))
            assert len(times) == 3 and len(train) == cars
            assert last < train[0][0] < train[-1][1] < min(times) - 3


def test_bart_trains_stripe_follows_the_line_the_next_train_runs_on(monkeypatch):
    # A destination two lines serve: an orange train first, then a red one; once the orange has gone
    # the train drawn is the red one, six cars in BART's red.
    image, rows = bart_rows_page(monkeypatch, [{"destination": "Richmond", "estimate": [
        {"minutes": "2", "length": "5", "color": "ORANGE", "hexcolor": "#ff9933", "cancelflag": "0"},
        {"minutes": "9", "length": "6", "color": "RED", "hexcolor": "#ff0000", "cancelflag": "0"}]}],
        at=NOW + timedelta(minutes=4))
    _x, y, _width = rows["Richmond"]
    assert "6节" in rows
    assert len(stripe_runs(image, y + 5, (0xed, 0x1c, 0x24))) == 6
    assert not stripe_runs(image, y + 5, (0xfa, 0xa6, 0x1a))


def test_bart_rows_without_a_length_bart_runs_keep_the_leader(monkeypatch):
    image, rows = bart_rows_page(monkeypatch, [bart_etd("Berryessa", "ORANGE", "#ff9933", (4, 19), 14)])
    _x, y, _width = rows["Berryessa"]
    # No train and no "14节": the destination leads along its line in the feed's orange, as before.
    assert "14节" not in rows
    assert stripe_runs(image, y + 4, (0xff, 0x99, 0x33)) and not stripe_runs(image, y + 5, (0xfa, 0xa6, 0x1a))


def test_bart_rows_are_set_in_bart_typeface():
    from plugins.bay_commute.command_render import ASSETS, font

    assert font(12, "bart").getname()[0] == "Hind"
    assert font(12, "bart", bold=False).getname() != font(12, "bart").getname()
    record = json.loads((ASSETS / "fonts" / "Hind.source.json").read_text(encoding="utf-8"))
    assert record["licence"].startswith("SIL Open Font License") and (ASSETS / "fonts" / "Hind-OFL.txt").is_file()


def test_the_tide_readout_holds_past_midnight_and_falls_back_to_the_day_range(monkeypatch):
    from plugins.bay_commute import command_render

    late = NOW.replace(hour=23, minute=55)
    recorded = []
    original = Canvas.text

    def capture(self, xy, text, *args, **kwargs):
        recorded.append((round(xy[1]), str(text)))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(Canvas, "text", capture)
    page = Canvas({})
    # Today's samples end at 23:45; the prediction runs on into tomorrow, so the readout stays.
    command_render.tide_chart(page, tide_data(late), late)
    assert (command_render.READOUT_Y, "预测此刻") in recorded
    recorded.clear()
    morning_only = {**tide_data(late), "curve": [row for row in tide_data(late)["curve"]
                                                 if sources.parse_time(row["time"]) < late.replace(hour=12)]}
    command_render.tide_chart(Canvas({}), morning_only, late)
    assert (command_render.READOUT_Y, "今日潮位") in recorded
    assert command_render.READOUT_Y < command_render.CHART_HEADER_Y < command_render.CHART[1]


def test_bart_status_reads_advisories_elevators_and_trains_in_service():
    advisories = sources.parse_bart_advisories(BSA_DELAY)
    assert [(item["type"], item["station"]) for item in advisories] == [("DELAY", "BART")]
    assert advisories[0]["text"].startswith("Expect 30-minute delays") and advisories[0]["sms"]
    assert sources.parse_bart_advisories(BSA_QUIET) == []
    assert sources.parse_bart_elevators(ELEVATORS_FINE) == {"out": 0, "stations": []}
    assert sources.parse_bart_elevators(ELEVATORS_OUT) == {"out": 2, "stations": ["Civic Center", "Lake Merritt"]}
    one = {"root": {"bsa": [{"description": {"#cdata-section":
                                             "There is one elevator out of service at this time: Balboa Park "
                                             "Elevator. Thank you."}}]}}
    assert sources.parse_bart_elevators(one) == {"out": 1, "stations": ["Balboa Park"]}
    assert sources.parse_bart_count(TRAIN_COUNT) == 56
    for broken in ({}, {"root": {}}, {"root": {"traincount": "many"}}):
        with pytest.raises(ValueError):
            sources.parse_bart_count(broken)
    with pytest.raises(ValueError):
        sources.parse_bart_advisories({"root": {"message": ""}})


def test_bart_status_keeps_the_advisories_when_elevators_or_the_count_fail(monkeypatch):
    replies = {"bsa": BSA_DELAY, "elev": {"root": {"bsa": []}}, "count": TRAIN_COUNT}
    calls = []

    class Client:
        def request_json(self, method, url, **kwargs):
            calls.append(kwargs["params"]["cmd"])
            assert kwargs["params"]["key"] == sources.BART_PUBLIC_KEY and kwargs["max_bytes"] <= 64 * 1024
            return SimpleNamespace(data=replies[kwargs["params"]["cmd"]])

    monkeypatch.undo()
    monkeypatch.setattr(sources, "get_http_client", lambda: Client())
    status = sources.fetch_bart_status(NOW, context())
    assert calls == ["bsa", "elev", "count"]
    assert status["elevators"] is None and status["trains"] == 56 and len(status["advisories"]) == 1
    assert sources.valid_bart_status(status)
    assert not sources.valid_bart_status({**status, "trains": "56"})


def test_signs_keep_travel_times_on_the_pages_routes_nearest_home_first():
    data = sources.parse_signs(CMS_PAYLOAD, sources.DEFAULT_ROUTES)

    assert sources.valid_signs(data)
    # The closure message, the other route and the sign out of service are left out; SR-84's
    # travel times are on its second page.
    assert [(sign["route"], sign["direction"]) for sign in data["signs"]] == [
        ("I-880", "South"), ("I-680", "North"), ("SR-84", "East")]
    first = data["signs"][0]
    assert first["lines"] == [{"to": "MILPITAS", "minutes": 17}, {"to": "SJ ARPT", "minutes": 25},
                              {"to": "MENLO PRK", "minutes": 13}]
    assert first["distance_km"] < data["signs"][1]["distance_km"] < data["signs"][2]["distance_km"]
    # The reading's age is its newest message (the feed's own record time ran an hour ahead).
    assert data["source_updated_at"] == NOW.replace(hour=22, minute=26, second=10).isoformat()
    assert sources.pick_sign(data, NOW, choose=lambda signs: signs[-1])["route"] == "SR-84"
    assert sources.pick_sign(data, NOW + timedelta(hours=1)) is None
    assert sources.pick_sign({"signs": []}, NOW) is None
    with pytest.raises(ValueError):
        sources.parse_signs({"data": None}, sources.DEFAULT_ROUTES)


def test_observed_water_is_set_against_the_prediction_for_its_moment():
    observed = sources.parse_water_level({"metadata": {"id": "9414523"}, "data": [
        {"t": "2026-09-30 05:24", "v": "4.612", "s": "0.016", "f": "0,0,0,0", "q": "p"}]})
    assert observed == {"time": "2026-09-30T05:24:00+00:00", "height": 4.612, "quality": "p"}
    compared = sources.water_versus_prediction(observed, tide_data(NOW), NOW)
    assert compared["delta"] == pytest.approx(1.11) and compared["height"] == 4.612
    # Too old a reading, or none to compare it with, says nothing.
    assert sources.water_versus_prediction(observed, tide_data(NOW), NOW + timedelta(hours=2)) is None
    assert sources.water_versus_prediction(observed, {"curve": []}, NOW) is None
    for broken in ({"error": {"message": "No data was found"}}, {"data": [{"t": "x", "v": "1"}]},
                   {"data": [{"t": "2026-09-30 05:24", "v": "nan"}]}):
        with pytest.raises(ValueError):
            sources.parse_water_level(broken)


def test_the_extras_never_decide_provenance_and_a_failure_only_hides_them(plugin, monkeypatch):
    mock_sources(monkeypatch, [])
    payload = plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    assert payload["provenance"] == SourceProvenance.LIVE
    assert payload["bart_status"]["state"] == "live" and payload["bart_status"]["data"]["trains"] == 56
    assert payload["sign"]["route"] in {"I-880", "I-680", "SR-84"}
    assert payload["water"]["delta"] == pytest.approx(1.1)

    def offline(*args, **kwargs):
        raise OSError("offline")

    for name in ("fetch_bart_status", "fetch_signs", "fetch_water_level"):
        monkeypatch.setattr(sources, name, offline)
    later = plugin._payload({**SETTINGS, "forceRefresh": True}, NOW + timedelta(hours=3), allow_network=True,
                            context=context())
    assert later["bart_status"]["state"] == "unavailable" and later["sign"] is None and later["water"] is None
    assert later["provenance"] != SourceProvenance.LOCAL_FALLBACK


def test_the_header_shows_a_travel_time_sign_and_the_readout_the_measured_water(plugin, monkeypatch):
    from plugins.bay_commute.command_render import SIGN_BOX

    mock_sources(monkeypatch, [])
    payload = plugin._payload(SETTINGS, NOW, allow_network=True, context=context())
    recorded = []
    original = Canvas.text

    def capture(self, xy, text, size=13, color="ink", *args, **kwargs):
        recorded.append((str(text), color))
        return original(self, xy, text, size, color, *args, **kwargs)

    monkeypatch.setattr(Canvas, "text", capture)
    signed = render_page((800, 480), {**payload, "sign": sources.parse_signs(CMS_PAYLOAD, ["I-880"])["signs"][0]},
                         {"_inkypi_theme": {"mode": "day"}}, NOW)
    texts = {text for text, _color in recorded}
    assert {"MILPITAS", "17 MIN", "南向", "实测此刻", "4.6 ft", "+1.1 ft 高于预测"} <= texts
    # The advisory is led by its glyph now, not a lettered chip.
    assert not {"延误", "电梯", "单车"} & texts and "在线 56 列 ·" in texts
    assert "周日–周四 21时起 MLBR/SFO/DALY 预计延误30分" in texts
    plain = render_page((800, 480), {**payload, "sign": None, "water": None, "bart_status": {"state": "unavailable"}},
                        {"_inkypi_theme": {"mode": "night"}}, NOW)
    assert signed.crop(SIGN_BOX).getcolors(4096) and len(signed.crop(SIGN_BOX).getcolors(4096)) > 2
    assert len(plain.crop(SIGN_BOX).getcolors(4096)) == 1
    recorded.clear()
    quiet = {**payload, "bart_status": {"state": "live", "data": {
        "time": NOW.isoformat(), "advisories": [], "elevators": {"out": 0, "stations": []}, "trains": None}}}
    render_page((800, 480), quiet, {"_inkypi_theme": {"mode": "day"}}, NOW)
    assert "全线无延误公告 · 电梯全部运行" in {text for text, _color in recorded}
    assert "预测此刻" not in {text for text, _color in recorded}


BIKE_INFO = {"data": {"stations": [
    {"station_id": "pn", "name": "Powell St BART North", "lat": 37.78, "lon": -122.41, "capacity": 31},
    {"station_id": "ps", "name": "Powell St BART South", "lat": 37.78, "lon": -122.41, "capacity": 23},
    {"station_id": "gp", "name": "Glen Park BART", "lat": 37.73, "lon": -122.43, "capacity": 19},
    {"station_id": "be", "name": "Berryessa BART", "lat": 37.37, "lon": -121.87, "capacity": 15},
    {"station_id": "x", "name": "Market St at 10th St", "lat": 37.77, "lon": -122.42, "capacity": 27}]}}
BIKE_STATUS = {"data": {"stations": [
    {"station_id": "pn", "num_bikes_available": 10, "num_ebikes_available": 6, "num_docks_available": 17,
     "is_renting": 1},
    {"station_id": "ps", "num_bikes_available": 3, "num_ebikes_available": 1, "num_docks_available": 20,
     "is_renting": 1},
    {"station_id": "gp", "num_bikes_available": 0, "num_ebikes_available": 0, "num_docks_available": 19,
     "is_renting": 0},
    {"station_id": "x", "num_bikes_available": 5, "num_ebikes_available": 5, "num_docks_available": 2}]}}


@pytest.mark.parametrize("days,state", [(6, "fresh_cache"), (7, "stale_cache"), (15, "stale_cache"),
                                         (30, "stale_cache"), (31, "unavailable")])
def test_bike_directory_has_its_own_offline_window_without_renewing_counts(plugin, days, state):
    from plugins.bay_commute.bay_commute import CACHE_SCHEMA

    then = NOW - timedelta(days=days)
    stations = sources.parse_bike_stations(BIKE_INFO)
    plugin._write_cache("bike_stations", {}, {"schema": CACHE_SCHEMA, "identity": {}, "fetched_at": then.isoformat(),
                                             "data": stations})
    reading = plugin._source("bike_stations", {}, NOW, allow_network=False, force=False,
                             context=context(), fetcher=None)
    assert reading["state"] == state
    assert not plugin._usable("bike_status", {"fetched_at": then.isoformat()}, NOW)


def test_bay_wheels_docks_beside_a_bart_station_are_found_by_name_and_counted():
    stations = sources.parse_bike_stations(BIKE_INFO)
    assert [station["name"] for station in stations["stations"]] == [
        "Powell St BART North", "Powell St BART South", "Glen Park BART", "Berryessa BART"]
    status = sources.parse_bike_status(BIKE_STATUS, {station["id"] for station in stations["stations"]})
    assert set(status["stations"]) == {"pn", "ps", "gp"}
    # Powell's two docks add up: e-bikes apart from the classic bikes, and the free docks.
    assert sources.bikes_at(stations, status, "Powell St.") == {
        "name": "Powell St BART", "docks_count": 2, "bikes": 6, "ebikes": 7, "free": 37}
    # BART's own names with a qualifier still find their docks; a closed dock counts nothing.
    assert sources.bikes_at(stations, status, "Glen Park (SF)")["bikes"] == 0
    assert sources.bikes_at(stations, status, "Berryessa/North San Jose") is None  # no status for it
    assert sources.bikes_at(stations, status, "Fremont") is None
    assert sources.valid_bike_stations(stations) and sources.valid_bike_status(status)


def test_bart_notes_add_the_bikes_at_the_station_and_keep_three_trains():
    from plugins.bay_commute.command_render import bart_notes

    page = Canvas({"_inkypi_theme": {"mode": "day"}})
    status = {"state": "live", "data": {"time": NOW.isoformat(), "advisories": sources.parse_bart_advisories(BSA_DELAY),
                                        "elevators": {"out": 0, "stations": []}, "trains": 56}}
    bikes = {"name": "Powell St BART", "docks_count": 2, "bikes": 6, "ebikes": 7, "free": 37}
    notes = bart_notes(page, {"bart_status": status, "bikes": bikes})
    labels = [label for label, _colour, _lines in notes]
    assert labels[-1] == "单车"
    assert "6 辆普通" in notes[-1][2][0] and "7 辆电助力" in notes[-1][2][0] and "37 个空桩" in notes[-1][2][0]
    # The advisory gives up its second line to the bikes, so the trains keep their rows.
    assert len(notes[0][2]) == 1
    assert sum(len(lines) for _label, _colour, lines in notes) <= 3


@pytest.mark.parametrize("mode", ["day", "night"])
def test_bart_notes_lead_with_a_glyph_in_their_colour_and_no_chip(mode):
    from PIL import ImageColor

    from plugins.bay_commute.command_render import NOTE_ICON_SLOT, NOTE_ICONS, NOTE_STEP, draw_bart_notes

    page = Canvas({"_inkypi_theme": {"mode": mode}})
    notes = [("延误 2", "crimson", ["Expect delays"]), ("电梯", "orange", ["1 部停用"]), ("单车", "blue", ["站旁"])]
    draw_bart_notes(page, notes, 380)

    assert set(NOTE_ICONS.values()) == {"delay", "emergency", "maintenance", "notice", "elevator", "bike"}
    for index, (_label, colour, _lines) in enumerate(notes):
        top = 380 + index * NOTE_STEP
        slot = page.image.convert("RGB").crop((512, top, 512 + NOTE_ICON_SLOT, top + NOTE_STEP))
        colours = {rgb for _count, rgb in slot.getcolors(4096)}
        # The glyph is drawn in the note's colour straight on the paper: no filled chip behind it.
        assert ImageColor.getrgb(page.palette[colour]) in colours
        assert ImageColor.getrgb(page.palette["paper"]) in colours


def test_no_advisories_issued_reads_as_the_quiet_line():
    payload = {"root": {"bsa": [{"type": "", "description": {"#cdata-section": "No advisories issued."}}]}}
    assert sources.parse_bart_advisories(payload) == []


def test_the_tide_chart_keeps_its_labels_apart(monkeypatch):
    """A real day's swing (-0.5 to 7 ft): the heights label every 4 ft inside the plot (no figure on its
    top or foot to meet the header or the hours), and the time now sits clear of the tides' labels."""
    import math as _math

    from plugins.bay_commute import command_render

    now = NOW.replace(hour=15, minute=58)
    begin = now.replace(hour=0, minute=0, second=0, microsecond=0)
    curve, cursor = [], begin.astimezone(timezone.utc)
    while cursor < begin + timedelta(days=2):
        hours = (cursor - begin.astimezone(timezone.utc)).total_seconds() / 3600
        curve.append({"time": cursor.isoformat(), "height": 3.25 + 3.75 * _math.cos((hours - 11) / 12.4 * 2 * _math.pi)})
        cursor += timedelta(minutes=15)
    extremes = [{"time": (begin + timedelta(hours=hour)).astimezone(timezone.utc).isoformat(), "height": height,
                 "type": kind} for hour, height, kind in ((5.1, 2.0, "L"), (11.1, 7.0, "H"), (18.1, -0.5, "L"))]
    data = {**tide_data(now), "curve": curve, "extremes": extremes}
    recorded, boxes = [], []
    original_text, original_label = Canvas.text, command_render._chart_label

    def capture(self, xy, text, *args, **kwargs):
        recorded.append((xy, str(text)))
        return original_text(self, xy, text, *args, **kwargs)

    def label(page, x, y, text, high, taken=()):
        box = original_label(page, x, y, text, high, taken)
        boxes.append(box)
        return box

    monkeypatch.setattr(Canvas, "text", capture)
    monkeypatch.setattr(command_render, "_chart_label", label)
    command_render.tide_chart(Canvas({}), data, now)

    left, top, right, bottom = command_render.CHART
    heights = [(xy[1] + 5, text) for xy, text in recorded if xy[0] == 528]
    # (-2 to 8 ft: 8 lies on the plot's top edge, so only 0 and 4 carry figures.)
    assert [text for _y, text in heights] == ["0", "4"]
    assert all(top + command_render.CHART_LABEL_INSET <= y <= bottom - command_render.CHART_LABEL_INSET for y, _text in heights)
    tag = next(xy for xy, text in recorded if text == "15:58")
    tag_box = (tag[0] - 3, tag[1] - 1, tag[0] + 30, tag[1] + 11)
    assert len(boxes) == 3 and not any(command_render._overlaps(box, [tag_box]) for box in boxes)


def test_bart_rows_set_their_cars_labels_and_rails_in_one_column(monkeypatch):
    """The destinations from one left, each train's length in one column after the widest of them
    and every rail from after that column, so the rows read as a table."""
    image, rows = bart_rows_page(monkeypatch, [bart_etd("Millbrae", "RED", "#ff0000", (4, 25, 45), 5),
                                               bart_etd("Berryessa", "ORANGE", "#ff9933", (17, 37), 6)])
    assert rows["Millbrae"][0] == rows["Berryessa"][0]
    assert rows["5节"][0] == rows["6节"][0] >= rows["Berryessa"][0] + rows["Berryessa"][2]


def test_bart_note_glyphs_stand_level_with_their_own_lines():
    """Each note's glyph as tall as its line's letters, with a clear gap to the next note's."""
    from plugins.bay_commute import command_render

    assert command_render.NOTE_ICON_H <= command_render.NOTE_STEP - 2
    for kind in command_render.NOTE_ICONS:
        assert command_render.note_icon(kind, (0, 0, 0)).height == command_render.NOTE_ICON_H


def test_the_road_title_row_carries_the_road_works_frieze_clear_of_the_count(monkeypatch):
    from plugins.bay_commute import command_render

    drawn = []
    original = command_render.construction_strip
    monkeypatch.setattr(command_render, "construction_strip",
                        lambda page, box: drawn.append(box) or original(page, box))
    image, rows = bart_rows_page(monkeypatch, [bart_etd("Millbrae", "RED", "#ff0000", (4, 25, 45), 5)])
    (x0, y0, x1, y1), = drawn
    count_x = next(x for text, (x, _y, _w) in rows.items() if text.startswith("重点"))
    assert x0 >= 223 and x1 <= count_x - 8 + 1 and (y0, y1) == (77, 101)
    # The art stands in that stretch: some of its orange and yellow, nothing past it.
    strip = image.crop((x0, y0, x1, y1 + 1)).convert("RGB")
    assert any(r > 200 and 120 < g < 200 and b < 90 for r, g, b in strip.get_flattened_data())


def test_reading_a_long_kept_source_counts_as_using_its_file(plugin, monkeypatch):
    from plugins.bay_commute import bay_commute as module

    identity = {"station": "9414523"}
    payload = {"schema": 2, "identity": identity, "fetched_at": NOW.isoformat(), "data": tide_data(NOW)}
    plugin._write_cache("tides", identity, payload)
    path = plugin._cache_dir() / plugin._cache_key("tides", identity)
    used = []
    monkeypatch.setattr(module, "touch_in_use", lambda *paths: used.extend(paths))

    assert plugin._read_cache("tides", identity)["data"] == payload["data"]
    assert used == [path]
    # A file that fails validation is not kept alive by being looked at.
    path.write_text("{}", encoding="utf-8")
    assert plugin._read_cache("tides", identity) is None and used == [path]


def test_the_elevator_notice_by_station_codes_names_every_station():
    def notice(text):
        return {"root": {"bsa": [{"description": {"#cdata-section": text}}]}}

    assert sources.parse_bart_elevators(notice(
        "There are 3 elevators out of service at this time: 16TH: Station; MCAR: Station - Richmond/Bay Point; "
        "SFO: Platform. Thank you.")) == {"out": 3, "stations": ["16TH", "MCAR", "SFO"]}
    assert sources.parse_bart_elevators(notice(
        "There are 2 elevators out of service at this time: 16TH: Station and EMBR: Platform. Thank you.")) == {
            "out": 2, "stations": ["16TH", "EMBR"]}


def test_a_closures_next_night_waits_behind_every_other_closure():
    ramp = {"typeOfClosure": "Full", "facility": "On Ramp", "beginLocationName": "Route 82", "isCode1097": "false"}
    rows = [csv_row(index="tonight", **ramp),
            csv_row(index="tomorrow", closureStartDate="2026-09-30", closureEndDate="2026-10-01", **ramp),
            csv_row("I-680", index="sunol", isCode1097="false"),
            csv_row(index="other", beginLocationName="42nd Ave", closureStartDate="2026-10-01",
                    closureEndDate="2026-10-02", isCode1097="false")]
    items = sources.parse_roads_csv(csv_text(rows), sources.DEFAULT_ROUTES, NOW)["items"]

    assert [row["id"] for row in sources.select_roads(items, NOW)] == ["tonight", "sunol", "other"]
    # With nothing else to show, the next night has its card.
    assert [row["id"] for row in sources.select_roads(
        [row for row in items if row["id"] != "other"], NOW)] == ["tonight", "sunol", "tomorrow"]
