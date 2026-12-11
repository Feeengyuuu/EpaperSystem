"""The airport board's second weather source: the NWS's raw METAR and TAF station files, read into
what the board takes from aviationweather.gov's JSON; and adsb.fi as the second aircraft source."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import plugins.flight_radar.flight_radar as flight_radar_module
from plugins.flight_radar import raw_reports
from plugins.flight_radar.flight_radar import FlightRadar
from runtime.refresh_contracts import TaskCancelled

PACIFIC = ZoneInfo("America/Los_Angeles")
# The station files and aviationweather.gov's JSON below were fetched together on 2026-12-10 at
# 20:33 UTC; the expected values are what parse_metar / parse_taf made of that JSON.
FETCHED = datetime(2026, 12, 10, 20, 33, tzinfo=timezone.utc).timestamp()
METAR_FILES = {
    "KSFO": "2026/12/10 19:56\nKSFO 101956Z 02004KT 10SM FEW006 SCT010 10/07 A3029 RMK AO2 SLP255 T01000067 $\n",
    "KSJC": "2026/12/10 19:53\nKSJC 101953Z 31005KT 9SM FEW014 FEW050 FEW100 12/07 A3028 RMK AO2 SLP251 T01220067\n",
    "KOAK": "2026/12/10 19:53\nKOAK 101953Z 27006KT 10SM FEW200 11/07 A3028 RMK AO2 SLP254 T01060067\n",
}
TAF_FILES = {
    "KSFO": ("2026/12/10 19:48\nTAF \n      AMD KSFO 101847Z 1019/1124 03008KT P6SM FEW006 BKN012 \n"
             "     FM101930 35005KT P6SM SCT035 \n     FM102200 27005KT P6SM SCT015 BKN030 \n"
             "     FM110600 30013KT P6SM VCSH SCT020 BKN050 \n     FM111200 29015G25KT P6SM SCT050 BKN100 \n"
             "     FM111800 32015KT P6SM SCT100 BKN250\n"),
    "KSJC": ("2026/12/10 18:42\nTAF KSJC 101740Z 1018/1118 14003KT P6SM BKN010 \n     FM101900 32006KT P6SM SCT200 \n"
             "     FM110700 29005KT P6SM VCSH SCT025 OVC050 \n     FM111100 32007KT P6SM FEW050 SCT250\n"),
    "KOAK": ("2026/12/10 18:42\nTAF KOAK 101740Z 1018/1124 31004KT P6SM FEW006 BKN012 \n     FM101900 27008KT P6SM SKC \n"
             "     FM110500 28007KT 5SM BR VCSH BKN025 \n     FM110700 31010KT P6SM SCT020 BKN050 \n"
             "     FM111200 32014KT P6SM SCT250 \n     FM111700 33010KT P6SM FEW250\n"),
}
# Two real forecasts from the same day with the harder groups: a temporary period with a
# two-word visibility, and probabilities after an amended first line.
TAF_PABR = ("2026/12/10 18:24\nTAF PABR 101721Z 1018/1118 04006KT 3SM -SHSN BR BKN025 OVC070 \n"
            "      TEMPO 1018/1020 1 1/2SM -SN BR FEW009 \n     FM102000 05005KT 1 1/2SM BR OVC030 \n"
            "     FM110000 32007KT P6SM VCSH OVC015\n")
TAF_KACV = ("2026/12/10 23:52\nTAF \n      AMD KACV 102250Z 1023/1118 20011KT 3SM -RA SCT015 OVC025 \n"
            "      TEMPO 1023/1024 22014G25KT 2SM +RA BKN015 \n     FM110000 31011KT 6SM -SHRA SCT015 BKN030 \n"
            "     FM110600 30007KT P6SM VCSH OVC050 PROB30 1106/1110 4SM -SHRAGS BKN030 \n"
            "     FM111000 VRB05KT P6SM VCSH OVC050 PROB30 1110/1116 4SM -SHRAGS BKN030\n")


def _plugin():
    return FlightRadar({"id": "flight_radar"})


def _metar(report, station="KSFO", stamp="2026/12/13 17:56"):
    now = datetime(2026, 12, 13, 18, 5, tzinfo=timezone.utc).timestamp()
    return raw_reports.parse_raw_metar(f"{stamp}\n{report}\n", station, now, 3 * 3600)


def _shape(period):
    return (period["start"], period["end"], period["change"], period["probability"], period["wx"],
            period["wind_kt"], period["gust_kt"], period["visibility"], period["ceiling_ft"])


def test_flight_category_follows_the_faa_thresholds():
    category = raw_reports.flight_category

    assert [category(10, ceiling) for ceiling in (None, 3100, 3000, 1000, 900, 500, 400, 0)] == [
        "VFR", "VFR", "MVFR", "MVFR", "IFR", "IFR", "LIFR", "LIFR"]
    assert [category(miles, None) for miles in (6, 5.5, 5, 3, 2.5, 1, 0.75, 0)] == [
        "VFR", "VFR", "MVFR", "MVFR", "IFR", "IFR", "LIFR", "LIFR"]
    assert category(10, 400) == "LIFR" and category(0.5, 5000) == "LIFR" and category(2, 2500) == "IFR"
    assert category(None, 5000) == ""


def test_real_metar_files_give_what_the_json_gave():
    sfo = raw_reports.parse_raw_metar(METAR_FILES["KSFO"], "KSFO", FETCHED, 3 * 3600)
    sjc = raw_reports.parse_raw_metar(METAR_FILES["KSJC"], "KSJC", FETCHED, 3 * 3600)
    oak = raw_reports.parse_raw_metar(METAR_FILES["KOAK"], "KOAK", FETCHED, 3 * 3600)

    assert sfo == {"category": "VFR", "wind_dir": 20.0, "wind_kt": 4.0, "gust_kt": None, "visibility": "10+",
                   "ceiling_ft": None, "temp_c": 10.0,
                   "raw": "KSFO 101956Z 02004KT 10SM FEW006 SCT010 10/07 A3029 RMK AO2 SLP255 T01000067 $"}
    assert (sjc["category"], sjc["wind_dir"], sjc["wind_kt"], sjc["visibility"], sjc["ceiling_ft"], sjc["temp_c"]) == (
        "VFR", 310.0, 5.0, "9", None, 12.2)
    assert (oak["category"], oak["wind_dir"], oak["wind_kt"], oak["visibility"], oak["ceiling_ft"], oak["temp_c"]) == (
        "VFR", 270.0, 6.0, "10+", None, 10.6)
    # The same keys the JSON reader stores, so the board and the kept copy need no second shape.
    json_row = flight_radar_module.parse_metar([{"icaoId": "KSFO", "fltCat": "VFR"}])["SFO"]
    assert set(sfo) == set(json_row)


def test_metar_hard_cases_keep_what_is_reported_and_nothing_else():
    fog = _metar("KSFO 131756Z 00000KT 1/4SM R28R/1800V2400FT FG VV002 09/09 A3012 RMK AO2 SLP199 T00890089")
    assert (fog["category"], fog["wind_dir"], fog["wind_kt"], fog["gust_kt"], fog["visibility"], fog["ceiling_ft"],
            fog["temp_c"]) == ("LIFR", 0.0, 0.0, None, "0.25", 200.0, 8.9)

    mist = _metar("KOAK 131753Z VRB03KT 1 1/2SM BR BKN004 OVC010 11/10 A3010", "KOAK")
    assert (mist["category"], mist["wind_dir"], mist["wind_kt"], mist["visibility"], mist["ceiling_ft"], mist["temp_c"]) == (
        "LIFR", "VRB", 3.0, "1.5", 400.0, 11.0)

    gusty = _metar("SPECI KSJC 131812Z 28018G27KT 250V310 3SM -RA BKN009 OVC020 14/12 A3005 RMK AO2 P0001", "KSJC",
                   "2026/12/13 18:12")
    assert (gusty["category"], gusty["wind_dir"], gusty["wind_kt"], gusty["gust_kt"], gusty["visibility"],
            gusty["ceiling_ft"]) == ("IFR", 280.0, 18.0, 27.0, "3", 900.0)

    freezing = _metar("METAR KSFO 131756Z AUTO 31012KT M1/4SM FZFG VV001 M02/M03 A3040")
    assert (freezing["category"], freezing["visibility"], freezing["ceiling_ft"], freezing["temp_c"]) == (
        "LIFR", "0.25", 100.0, -2.0)

    haze = _metar("KOAK 131753Z 29008KT 4SM HZ SCT008 BKN030 18/09 A2992 RMK AO2 T01781094", "KOAK")
    assert (haze["category"], haze["visibility"], haze["ceiling_ft"], haze["temp_c"]) == ("MVFR", "4", 3000.0, 17.8)

    cold = _metar("KSJC 131753Z 27005KT 10SM CLR M05/M11 A3041 RMK AO2 T10501106", "KSJC")
    assert (cold["category"], cold["ceiling_ft"], cold["temp_c"]) == ("VFR", None, -5.0)

    cavok = _metar("KSFO 131756Z 27010KT CAVOK 15/10 A3001")
    assert (cavok["category"], cavok["visibility"], cavok["ceiling_ft"]) == ("VFR", "6+", None)


def test_metar_groups_the_station_left_out_stay_unknown():
    no_wind = _metar("KSJC 131753Z /////KT 10SM CLR 21/M01 A3001", "KSJC")
    assert (no_wind["wind_dir"], no_wind["wind_kt"], no_wind["gust_kt"], no_wind["category"]) == (None, None, None, "VFR")

    no_sky = _metar("KSFO 131756Z 27010KT 10SM 15/10 A3001")
    assert (no_sky["category"], no_sky["visibility"], no_sky["ceiling_ft"]) == ("", "10+", None)

    no_visibility = _metar("KSFO 131756Z 27010KT FEW010 15/10 A3001")
    assert (no_visibility["category"], no_visibility["visibility"]) == ("", "")

    unmeasured = _metar("KOAK 131753Z 27010KT 2SM BR VV/// 10/10 A3000", "KOAK")
    assert (unmeasured["category"], unmeasured["ceiling_ft"], unmeasured["visibility"]) == ("", None, "2")

    no_temperature = _metar("KSFO 131756Z 27010KT 10SM FEW010 A3001 RMK AO2")
    assert no_temperature["temp_c"] is None and no_temperature["category"] == "VFR"

    assert _metar("KSFO 131756Z 27010KT 10SM CLR 15/10 A3001", "KOAK") is None  # another station's file
    assert _metar("KSFO 131156Z 27010KT 10SM CLR 15/10 A3001", stamp="2026/12/13 11:56") is None  # six hours old
    for junk in ("", "<html><body>502 Bad Gateway</body></html>", "2026/12/13 17:56\n", None):
        assert raw_reports.parse_raw_metar(junk, "KSFO", FETCHED, 3 * 3600) is None


def test_real_taf_files_give_the_periods_the_json_gave():
    sfo = raw_reports.parse_raw_taf(TAF_FILES["KSFO"], "KSFO", FETCHED)
    sjc = raw_reports.parse_raw_taf(TAF_FILES["KSJC"], "KSJC", FETCHED)
    oak = raw_reports.parse_raw_taf(TAF_FILES["KOAK"], "KOAK", FETCHED)

    assert [_shape(period) for period in sfo] == [
        (1796929200, 1796931000, "", 0, "", 8.0, None, 6.0, 1200.0),
        (1796931000, 1796940000, "FM", 0, "", 5.0, None, 6.0, None),
        (1796940000, 1796968800, "FM", 0, "", 5.0, None, 6.0, 3000.0),
        (1796968800, 1796990400, "FM", 0, "VCSH", 13.0, None, 6.0, 5000.0),
        (1796990400, 1797012000, "FM", 0, "", 15.0, 25.0, 6.0, 10000.0),
        (1797012000, 1797033600, "FM", 0, "", 15.0, None, 6.0, 25000.0),
    ]
    assert [_shape(period) for period in sjc] == [
        (1796925600, 1796929200, "", 0, "", 3.0, None, 6.0, 1000.0),
        (1796929200, 1796972400, "FM", 0, "", 6.0, None, 6.0, None),
        (1796972400, 1796986800, "FM", 0, "VCSH", 5.0, None, 6.0, 5000.0),
        (1796986800, 1797012000, "FM", 0, "", 7.0, None, 6.0, None),
    ]
    assert [_shape(period) for period in oak][2] == (1796965200, 1796972400, "FM", 0, "BR VCSH", 7.0, None, 5.0, 2500.0)
    assert len(oak) == 6 and oak[-1]["end"] == 1797033600  # "1124" is the following midnight
    # The same keys the JSON reader stores, and the board's sentence comes out of them unchanged.
    json_period = flight_radar_module.parse_taf(
        [{"icaoId": "KOAK", "fcsts": [{"timeFrom": 1, "timeTo": 2}]}])["OAK"][0]
    assert set(oak[0]) == set(json_period)
    now = datetime.fromtimestamp(FETCHED, PACIFIC)
    assert flight_radar_module.taf_outlook(oak, now) == "今 21 时起 轻雾 · 云底 2,500ft"
    assert flight_radar_module.taf_outlook(sfo, now) == "明 4 时起 阵风 25KT"


def test_taf_temporary_and_probable_periods_keep_their_own_windows():
    barrow = raw_reports.parse_raw_taf(TAF_PABR, "PABR", FETCHED)
    assert [_shape(period) for period in barrow] == [
        (1796925600, 1796932800, "", 0, "-SHSN BR", 6.0, None, 3.0, 2500.0),
        (1796925600, 1796932800, "TEMPO", 0, "-SN BR", None, None, 1.5, None),
        (1796932800, 1796947200, "FM", 0, "BR", 5.0, None, 1.5, 3000.0),
        (1796947200, 1797012000, "FM", 0, "VCSH", 7.0, None, 6.0, 1500.0),
    ]

    arcata = raw_reports.parse_raw_taf(TAF_KACV, "KACV", FETCHED + 3.5 * 3600)
    assert [_shape(period) for period in arcata] == [
        (1796943600, 1796947200, "", 0, "-RA", 11.0, None, 3.0, 2500.0),
        (1796943600, 1796947200, "TEMPO", 0, "+RA", 14.0, 25.0, 2.0, 1500.0),
        (1796947200, 1796968800, "FM", 0, "-SHRA", 11.0, None, 6.0, 3000.0),
        (1796968800, 1796983200, "FM", 0, "VCSH", 7.0, None, 6.0, 5000.0),
        (1796968800, 1796983200, "PROB", 30, "-SHRAGS", None, None, 4.0, 3000.0),
        (1796983200, 1797012000, "FM", 0, "VCSH", 5.0, None, 6.0, 5000.0),
        (1796983200, 1797004800, "PROB", 30, "-SHRAGS", None, None, 4.0, 3000.0),
    ]
    during = datetime.fromtimestamp(1796943600 + 600, PACIFIC)
    assert flight_radar_module.taf_outlook(arcata, during) == "现 小雨 · 云底 2,500ft · 能见 3SM"


def test_taf_hard_cases_cross_the_month_and_refuse_what_they_cannot_read():
    now = datetime(2026, 12, 31, 23, 50, tzinfo=timezone.utc).timestamp()
    text = ("2026/12/31 23:44\nTAF KSFO 312340Z 0100/0206 28012KT P6SM SCT015 \n"
            "     FM010800 VRB03KT 1/2SM FG VV002 \n      TEMPO 0110/0114 M1/4SM FG VV001 \n"
            "     FM011800 30020G32KT P6SM BKN040 PROB30 TEMPO 0120/0124 3SM TSRA BKN025CB\n")
    periods = raw_reports.parse_raw_taf(text, "KSFO", now)
    new_year = datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp()

    assert [(period["start"] - new_year) / 3600 for period in periods] == [0, 8, 10, 18, 20]
    assert [(period["end"] - new_year) / 3600 for period in periods] == [8, 18, 14, 30, 24]
    assert [period["change"] for period in periods] == ["", "FM", "TEMPO", "FM", "PROB"]
    assert [_shape(period)[3:] for period in periods] == [
        (0, "", 12.0, None, 6.0, None),
        (0, "FG", 3.0, None, 0.5, 200.0),
        (0, "FG", None, None, 0.25, 100.0),
        (0, "", 20.0, 32.0, 6.0, 4000.0),
        (30, "TSRA", None, None, 3.0, 2500.0),
    ]
    local = datetime.fromtimestamp(now, PACIFIC)
    assert flight_radar_module.taf_outlook(periods, local) == "明 0 时起 雾 · 云底 200ft · 能见 0.5SM"

    assert raw_reports.parse_raw_taf(text, "KOAK", now) == []  # another station's file
    assert raw_reports.parse_raw_taf(text, "KSFO", now + 3 * 86400) == []  # run out
    assert raw_reports.parse_raw_taf("2026/12/31 23:44\nTAF KSFO 312340Z NIL\n", "KSFO", now) == []
    assert raw_reports.parse_raw_taf("2026/12/31 23:44\nTAF KSFO 312340Z 0100/0206 28012KT TEMPO P6SM\n", "KSFO", now) == []
    for junk in ("", "<html>502</html>", None):
        assert raw_reports.parse_raw_taf(junk, "KSFO", now) == []


class _Weather:
    """aviationweather.gov down; the NWS station files answer from ``files`` ({ICAO: text})."""

    def __init__(self, metar=None, taf=None, fail_at=None):
        self.files = {"observations/metar": metar or {}, "forecasts/taf": taf or {}}
        self.fail_at = fail_at
        self.json_calls = 0
        self.text_calls = []

    def request_json(self, *_args, **_kwargs):
        self.json_calls += 1
        raise TimeoutError("read timed out")

    def request_text(self, _method, url, **kwargs):
        assert url.startswith("https://tgftp.nws.noaa.gov/data/") and kwargs["max_bytes"] <= 16 * 1024
        assert kwargs["timeout"][1] <= 8
        icao = url.rsplit("/", 1)[1].removesuffix(".TXT")
        self.text_calls.append(icao)
        if icao == self.fail_at:
            raise OSError("connection reset")
        kind = next(key for key in self.files if key in url)
        return type("Result", (), {"data": self.files[kind].get(icao, "")})()


def test_metar_comes_from_the_station_files_when_the_json_fails(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = _plugin()
    client = _Weather(metar=METAR_FILES)
    monkeypatch.setattr(plugin, "_client", lambda: client)

    airports = plugin._metar_status(FETCHED, allow_network=True)

    assert client.json_calls == 1 and client.text_calls == ["KSFO", "KSJC", "KOAK"]
    assert {code: (row["category"], row["wind_kt"], row["temp_c"]) for code, row in airports.items()} == {
        "SFO": ("VFR", 4.0, 10.0), "SJC": ("VFR", 5.0, 12.2), "OAK": ("VFR", 6.0, 10.6)}
    # A full answer is kept like the JSON's: nothing is asked again while it is fresh, and a
    # theme-only redraw reads it from disk.
    assert plugin._metar_status(FETCHED + 300, allow_network=True) == airports
    assert plugin._metar_status(FETCHED + 300, allow_network=False) == airports
    assert client.json_calls == 1 and len(client.text_calls) == 3


def test_station_files_are_not_asked_while_the_json_answers(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = _plugin()

    class Client:
        def request_json(self, *_args, **_kwargs):
            return type("Result", (), {"data": [{"icaoId": "KSFO", "fltCat": "MVFR", "wdir": 280, "wspd": 12}]})()

        def request_text(self, *_args, **_kwargs):
            pytest.fail("asked the fallback although the primary answered")

    monkeypatch.setattr(plugin, "_client", lambda: Client())
    assert plugin._metar_status(FETCHED, allow_network=True)["SFO"]["category"] == "MVFR"


def test_a_partial_or_older_fallback_never_displaces_a_newer_kept_copy(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = _plugin()
    path = tmp_path / "cache" / "plugins" / "flight_radar" / "metar_status.json"
    kept = {code: {"category": "IFR", "wind_dir": 100.0, "wind_kt": 9.0, "gust_kt": None, "visibility": "2",
                   "ceiling_ft": 800.0, "temp_c": 9.0, "raw": ""} for code in ("SFO", "SJC", "OAK")}

    # The kept copy was fetched after the files were written: the files are no newer, so it stays.
    plugin._write_json(path, {"fetched_at": FETCHED - 900, "airports": kept})
    client = _Weather(metar=METAR_FILES)
    monkeypatch.setattr(plugin, "_client", lambda: client)
    assert plugin._metar_status(FETCHED, allow_network=True) == kept and len(client.text_calls) == 3

    # The kept copy is older than the files, and the second file cannot be fetched: the one new
    # report is shown over the kept ones, the attempt stops there, and the kept copy is not renewed.
    plugin._write_json(path, {"fetched_at": FETCHED - 2 * 3600, "airports": kept})
    client = _Weather(metar=METAR_FILES, fail_at="KSJC")
    monkeypatch.setattr(plugin, "_client", lambda: client)
    mixed = plugin._metar_status(FETCHED, allow_network=True)
    assert client.text_calls == ["KSFO", "KSJC"]
    assert (mixed["SFO"]["category"], mixed["SJC"]["category"], mixed["OAK"]["category"]) == ("VFR", "IFR", "IFR")
    assert plugin._read_json(path)["fetched_at"] == FETCHED - 2 * 3600

    # Nothing kept and nothing readable: the board gets None and draws its own "METAR --".
    path.unlink()
    client = _Weather(metar={"KSFO": "<html>503</html>"})
    monkeypatch.setattr(plugin, "_client", lambda: client)
    assert plugin._metar_status(FETCHED, allow_network=True) is None


def test_taf_comes_from_the_station_files_when_the_json_fails(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = _plugin()
    client = _Weather(taf=TAF_FILES)
    monkeypatch.setattr(plugin, "_client", lambda: client)

    airports = plugin._taf_status(FETCHED, allow_network=True)

    assert client.text_calls == ["KSFO", "KSJC", "KOAK"]
    assert {code: len(periods) for code, periods in airports.items()} == {"SFO": 6, "SJC": 4, "OAK": 6}
    assert plugin._taf_status(FETCHED + 600, allow_network=False) == airports
    assert plugin._taf_status(FETCHED + 600, allow_network=True) == airports and client.json_calls == 1


def test_cancellation_leaves_the_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = _plugin()

    class Client:
        def request_json(self, *_args, **_kwargs):
            raise OSError("offline")

        def request_text(self, *_args, **_kwargs):
            raise TaskCancelled("stop")

    monkeypatch.setattr(plugin, "_client", lambda: Client())
    with pytest.raises(TaskCancelled):
        plugin._metar_status(FETCHED, allow_network=True)
    with pytest.raises(TaskCancelled):
        plugin._taf_status(FETCHED, allow_network=True)


def test_the_board_draws_the_fallback_like_the_json(monkeypatch, tmp_path):
    from PIL import ImageDraw as Draw

    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path / "cache"))
    plugin = _plugin()
    client = _Weather(metar=METAR_FILES, taf=TAF_FILES)
    monkeypatch.setattr(plugin, "_client", lambda: client)
    snapshot = {
        "schema": flight_radar_module.CACHE_SCHEMA_VERSION, "center": {"lat": 37.6213, "lon": -122.3790, "label": "SFO"},
        "radius_nm": 160, "source": "adsb_fi", "source_label": flight_radar_module.SOURCE_LABELS["adsb_fi"],
        "warning": "", "from_cache": False, "statuses": [], "generated_at": "2026-12-10T12:33:00-08:00", "aircraft": [],
        "metar": plugin._metar_status(FETCHED, allow_network=True),
        "taf": plugin._taf_status(FETCHED, allow_network=True),
    }
    drawn = []
    original = Draw.ImageDraw.text

    def record(self, xy, text, *args, **kwargs):
        drawn.append(str(text))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(Draw.ImageDraw, "text", record)
    image = plugin._render(snapshot, (800, 480), {}, datetime.fromtimestamp(FETCHED, PACIFIC))

    assert image.size == (800, 480)
    assert {"VFR", "020°/4KT", "310°/5KT", "270°/6KT", "TAF"} <= set(drawn)
    assert "今 21 时起 轻雾 · 云底 2,500ft" in drawn
    assert any("ADSB.FI" in text.upper() for text in drawn)
