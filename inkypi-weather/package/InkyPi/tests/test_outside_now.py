import json
import random
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from PIL import Image, ImageChops, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.base_plugin.render_provenance import SourceProvenance, read_source_provenance  # noqa: E402
from plugins.outside_now import outside_now, render, sources  # noqa: E402
from plugins.outside_now.outside_now import OutsideNow  # noqa: E402
from runtime.refresh_contracts import TaskContext  # noqa: E402
from utils.http_client import HttpClientError  # noqa: E402

# Thursday 2026-12-10 16:35 in California is Friday 08:35 in Beijing.
NOW = datetime(2026, 12, 10, 16, 35, tzinfo=sources.PACIFIC)
SLOT = 2994598


def _context(seconds=30):
    return TaskContext(threading.Event(), time.monotonic() + seconds, time.monotonic)


# --- trimmed real samples (2026-12-10/11) ----------------------------------------------------------

def _row(mid, desc, start, period, home, away, goals=("0", "0"), quarter="", clock="", flags=("26", "16")):
    host = "https://sports3.gtimg.com"
    return {"mid": mid, "matchDesc": desc, "startTime": start, "matchPeriod": period, "livePeriod": period,
            "leftName": home, "rightName": away, "leftGoal": goals[0], "rightGoal": goals[1], "quarter": quarter,
            "quarterTime": clock, "leftBadge": f"{host}/nationalFlag/{flags[0]}.png/0",
            "rightBadge": f"{host}/nationalFlag/{flags[1]}.png/0", "updateFrequency": "1800"}


CBA = {"code": 0, "msg": "Success", "data": {
    "2026-12-10": [_row("100008:100110647", "CBA常规赛第11轮", "2026-12-10 19:35:00", "2", "北京首钢", "长白山恩都里",
                        ("95", "83"), "第4节")],
    "2026-12-11": [_row("100008:100110650", "CBA常规赛第12轮", "2026-12-11 19:35:00", "0", "南京同曦宙光", "山西汾酒",
                        quarter="未开始")],
    "2026-12-12": [_row("100008:100110655", "CBA常规赛第12轮", "2026-12-12 19:35:00", "6", "长白山恩都里", "福建晋江文旅",
                        quarter="比赛待定", clock="00:00")],
}}
WTT = {"code": 0, "data": {
    "2026-12-10": [_row("100979:130848", "WTT总决赛混双1/4决赛", "2026-12-10 12:00:00", "2", "罗伯勒斯/肖瑶茜",
                        "林昀儒/郑怡静", ("1", "3"), flags=("145", "31")),
                   _row("100979:130850", "WTT总决赛女单1/8决赛", "2026-12-10 20:40:00", "2", "陈幸同", "孙颖莎",
                        ("3", "4"), flags=("26", "26"))],
    "2026-12-11": [_row("100979:130860", "WTT总决赛混双半决赛", "2026-12-11 12:00:00", "0", "雨果/高桥布鲁娜",
                        "王楚钦/孙颖莎", quarter="未开始", flags=("16", "26")),
                   _row("100979:130861", "WTT总决赛男单1/8决赛", "2026-12-11 20:20:00", "0", "王楚钦", "A.勒布伦",
                        quarter="未开始", flags=("26", "144"))],
}}
BWF = {"code": 0, "data": {
    "2026-12-11": [_row("100506:131001", "BWF总决赛混双小组赛", "2026-12-11 08:00:00", "1", "蒋振邦/魏雅欣", "古贺辉/斋藤夏",
                        ("1", "0"), "第2局", flags=("26", "39")),
                   _row("100506:131002", "BWF总决赛男单小组赛", "2026-12-11 10:30:00", "0", "石宇奇", "安东森",
                        quarter="未开始", flags=("26", "50"))],
}}
SNOOKER = {"code": 0, "data": {
    "2026-12-11": [_row("100607:131060", "斯诺克单局限时赛第1轮", "2026-12-11 07:00:00", "2", "赵心童", "刘杨", ("0", "1"),
                        "第1局", flags=("26", "26")),
                   _row("100607:131061", "斯诺克单局限时赛第1轮", "2026-12-11 04:40:00", "2", "范争一", "加里·威尔逊",
                        ("1", "0"), "第1局", flags=("26", "196"))],
    "2026-12-14": [_row("100607:131090", "斯诺克单局限时赛第2轮", "2026-12-14 20:00:00", "0", "待定", "待定",
                        quarter="未开始")],
}}
MATCH_PAYLOADS = {"100008": CBA, "100979": WTT, "100506": BWF, "100607": SNOOKER}

KEXP_COVER = "https://dn721901.ca.archive.org/0/items/mbid-218f/mbid-218f-15457622056_thumb250.jpg"
KEXP = {"results": [
    {"play_type": "airbreak", "airdate": "2026-12-10T16:33:24-08:00", "song": None, "artist": None, "thumbnail_uri": ""},
    {"play_type": "trackplay", "airdate": "2026-12-10T16:28:33-08:00", "song": "I Want Some More",
     "artist": "Dan Auerbach", "album": "Keep It Hid", "thumbnail_uri": KEXP_COVER, "show": 68546},
    {"play_type": "trackplay", "airdate": "2026-12-10T16:25:13-08:00", "song": "The Baddest Man Alive",
     "artist": "The Black Keys & RZA", "album": "The Man With the Iron Fists", "thumbnail_uri": ""},
]}
KEXP_SHOW = {"results": [{"id": 68548, "program_name": "Drive Time", "host_names": ["Evie Stokes"]}]}
KCRW_COVER = "https://i.scdn.co/image/ab67616d00001e02a30ac42529d47e0abeebfc94"
KCRW = {"program_title": "Eclectic 24", "title": "Pray 4 Me", "artist": "Boy Harsher", "album": "Get Mean",
        "albumImage": KCRW_COVER, "datetime": "2026-12-10T16:30:24-08:00"}
BBC6 = {"data": [{"segment_type": "music", "titles": {"primary": "Tim Reaper", "secondary": "In On It (feat. DJ Harmony)"},
                  "image_url": "https://ichef.bbci.co.uk/images/ic/{recipe}/p0bqcdzf.jpg",
                  "offset": {"start": 5099, "end": 5407, "label": "6 Minutes Ago", "now_playing": False}}]}
NTS_COVER = "https://media2.ntslive.co.uk/resize/400x400/62dc9d47-e807-4b0a-8baa-e0f210dd6f2f_1741219200.jpeg"
NTS = {"results": [{"channel_name": "1", "now": {
    "broadcast_title": "Ghost Notes Worldwide w/ TAH &amp; Calvo", "start_timestamp": "2026-12-11T00:00:00Z",
    "end_timestamp": "2026-12-11T02:00:00Z",
    "embeds": {"details": {"location_long": "London", "media": {"picture_medium": NTS_COVER},
                           "genres": [{"id": "g1", "value": "Electronica"}, {"id": "g2", "value": "Beats"}]}}}}]}
# 2026-12-11 00:32:09 UTC, three minutes before NOW.
SOMA = {"id": "groovesalad", "songs": [{"title": "Green Hair", "artist": "Tetris", "album": "Sweet Tears", "albumArt": "",
                                        "date": str(int(datetime(2026, 12, 11, 0, 32, 9, tzinfo=timezone.utc).timestamp()))}]}
EATER_PHOTO = "https://platform.sf.eater.com/wp-content/uploads/sites/28/2026/12/IMG_5948.jpeg"
EATER = f"""<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en-US">
<title type="text">Eater SF</title>
<entry><title type="html"><![CDATA[The 15 Best Chinese Restaurants in San Francisco]]></title>
<link rel="alternate" type="text/html" href="https://sf.eater.com/maps/best-chinese-restaurants-san-francisco" />
<published>2026-12-10T11:51:52-08:00</published>
<content type="html"><![CDATA[<figure><img alt="Duck" src="{EATER_PHOTO}?quality=90&#038;strip=all&#038;crop=0,0,100,100" />
</figure><p>San Francisco</p>]]></content></entry>
<entry><title type="html"><![CDATA[An SF Culinary Dream Team Ushers in a New Era in the Former Mourad Space]]></title>
<published>2026-12-08T13:06:00-08:00</published>
<content type="html"><![CDATA[<img src="https://evil.example/photo.jpg" />]]></content></entry>
</feed>"""
TRUCKS = [
    {"applicant": "Tacos El Shaddai", "location": "200 INDUSTRIAL ST", "optionaltext": "Do not approve - Under review",
     "start24": "08:00", "end24": "17:00"},
    {"applicant": "Taqueria Angelica's", "location": "1301 CESAR CHAVEZ ST", "optionaltext": "Tacos, Burritos",
     "start24": "09:00", "end24": "17:00"},
    {"applicant": "Giant Burrito", "location": "353 BAY SHORE BLVD", "optionaltext": "Tacos", "start24": "07:00",
     "end24": "18:00"},
    {"applicant": "Senor Sisig", "location": "401 BAY SHORE BLVD", "optionaltext": "Sisig", "start24": "11:00",
     "end24": "19:00"},
    {"applicant": "Night Dogs", "location": "2 MARKET ST", "optionaltext": "Hot dogs", "start24": "20:00", "end24": "23:00"},
    {"applicant": "Giant Burrito", "location": "353 BAY SHORE BLVD", "optionaltext": "Tacos", "start24": "07:00",
     "end24": "18:00"},
]
INSPECTIONS = [
    {"inspection_date": "2031-03-01T00:00:00.000", "dba": "FROM THE FUTURE", "facility_rating_status": "Closure"},
    {"inspection_date": "2026-12-08T00:00:00.000", "dba": "LA CASBAH INC", "facility_rating_status": "Conditional Pass",
     "analysis_neighborhood": "Mission"},
]
AVALANCHE_MAP = {"type": "FeatureCollection", "features": [{"type": "Feature", "id": 2458, "properties": {
    "name": "Central Sierra Nevada", "center_id": "SAC", "off_season": False, "danger": "low", "danger_level": 1,
    "color": "#55b64f", "start_date": "2026-12-10T14:37:00", "end_date": "2026-12-11T12:00:00",
    "travel_advice": "Generally safe avalanche conditions."}}]}
AVALANCHE_FORECAST = {"published_time": "2026-12-10T14:37:00+00:00", "expires_time": "2026-12-11T12:00:00+00:00",
                      "bottom_line": "<p>Avalanches remain unlikely today.</p>",
                      "danger": [{"lower": 1, "upper": 1, "middle": 1, "valid_day": "current"},
                                 {"lower": 1, "upper": 3, "middle": 2, "valid_day": "tomorrow"}]}
AVALANCHE_FORECAST["forecast_avalanche_problems"] = [
    {"rank": 2, "name": "Loose Wet", "likelihood": "possible"}, {"rank": 1, "name": "Wind Slab", "likelihood": "unlikely"}]
SNOTEL = [{"stationTriplet": "784:CA:SNTL", "data": [
    {"stationElement": {"elementCode": "SNWD", "storedUnitCode": "in"},
     "values": [{"date": "2026-12-08", "value": 31}, {"date": "2026-12-09", "value": 30}]},
    {"stationElement": {"elementCode": "WTEQ"}, "values": [{"date": "2026-12-09", "value": 9.7, "median": 10.0}]},
    {"stationElement": {"elementCode": "TMIN"}, "values": [{"date": "2026-12-09", "value": 27.0}]},
    {"stationElement": {"elementCode": "TMAX"}, "values": [{"date": "2026-12-09", "value": 44.1}]}]},
          {"stationTriplet": "652:NV:SNTL", "data": [{"stationElement": {"elementCode": "SNWD"},
                                                     "values": [{"date": "2026-12-09", "value": 36}]}]},
          {"stationTriplet": "999:XX:SNTL", "data": [{"stationElement": {"elementCode": "SNWD"},
                                                     "values": [{"date": "2026-12-09", "value": 99}]}]}]


# kbs/matchStat before a game (2026-12-11, for 北京首钢 v 天津先行者 of 12-12) and after one (12-10).
STAT_BEFORE = {"code": 0, "data": {
    "teamInfo": {"leftName": "南京同曦宙光", "rightName": "山西汾酒", "leftRank": "", "rightRank": ""},
    "historyVs": {"head": ["历史对阵", "赛事", "主队", "比分", "客队"], "rows": [
        ["2026.03.16", "CBA常规赛第26轮", "山西汾酒", "75-88", "南京同曦宙光"],
        ["2026.01.28", "CBA常规赛第21轮", "南京同曦宙光", "78-93", "山西汾酒"],
        ["2025.03.31", "CBA常规赛", "南京同曦宙光", "110-92", "山西汾酒"]]},
    "finishMatches": [
        {"head": [{"badge": "南京同曦宙光", "teamId": "40319", "text": "近期战绩"}, "赛事", "主队", "比分", "客队"],
         "rows": [["2026.12.10", "CBA常规赛第11轮", "长白山恩都里", "83-95", "南京同曦宙光"],
                  ["2026.12.07", "CBA常规赛第10轮", "南京同曦宙光", "84-91", "山西汾酒"],
                  ["2026.12.05", "CBA常规赛第9轮", "南京同曦宙光", "92-89", "北京控股"],
                  ["2026.11.03", "CBA常规赛第8轮", "宁波町渥", "88-120", "南京同曦宙光"],
                  ["2026.11.01", "CBA常规赛第7轮", "浙江浙商证券", "76-114", "南京同曦宙光"],
                  ["2026.10.29", "CBA常规赛第6轮", "南京同曦宙光", "105-86", "青岛崂山啤酒"]]},
        {"head": [{"badge": "山西汾酒", "teamId": "40316", "text": "近期战绩"}, "赛事", "主队", "比分", "客队"],
         "rows": [["2026.12.10", "CBA常规赛第11轮", "辽宁本钢", "92-106", "山西汾酒"],
                  ["2026.12.07", "CBA常规赛第10轮", "上海久事", "89-91", "山西汾酒"],
                  ["bad row"], ["2026.12.05", "CBA常规赛第9轮", "山西汾酒", "81-85", "浙江稠州金租"]]}]}}
SCORER_ICON = "https://sports3.gtimg.com/tidesMatchPic/9a81fa4ea5eb46419a3dd948257df659.png/0"
STAT_AFTER = {"code": 0, "data": {
    "teamInfo": {"leftName": "北京首钢", "rightName": "长白山恩都里"},
    "maxPlayers": [
        {"leftVal": "28", "rightVal": "26", "text": "得分",
         "leftPlayer": {"name": "桑普森", "icon": SCORER_ICON},
         "rightPlayer": {"name": "姜伟泽", "icon": "https://example.org/face.png"}},
        {"leftVal": "5", "rightVal": "5", "text": "助攻", "leftPlayer": {"name": "周琦"}, "rightPlayer": {"name": "珀塞尔"}}]}}
MATCH_DETAIL = {"code": 0, "data": {"matchInfo": {"leftTeamDesc": "主/排名第3", "rightTeamDesc": "客/排名第17"}}}
HEAD_SUN = ("https://thumb.wikimedia.org/wikipedia/commons/thumb/f/f6/Sun_Yingsha.jpg/250px-Sun_Yingsha.jpg"
            "?utm_source=api")
WIKI = {"query": {
    "converted": [{"from": "韦尔斯", "to": "韋爾斯"}],
    "redirects": [{"from": "雨果", "to": "维克多·雨果"}, {"from": "孙颖莎", "to": "孫穎莎"}],
    "pages": {
        "1": {"title": "孫穎莎", "description": "中國女子乒乓球運動員", "thumbnail": {"source": HEAD_SUN}},
        "2": {"title": "维克多·雨果", "description": "法國作家（1802－1885）",
              "thumbnail": {"source": "https://thumb.wikimedia.org/wikipedia/commons/thumb/e/e6/Victor_Hugo.jpg/250px-Victor_Hugo.jpg"}},
        "3": {"title": "韋爾斯", "description": "维基媒体消歧义页", "pageprops": {"disambiguation": ""}},
        "4": {"title": "王楚钦", "description": "中国乒乓球运动员",
              "thumbnail": {"source": "https://thumb.wikimedia.org/wikipedia/commons/thumb/7/7d/Wang_Chuqin.jpg/250px-Wang_Chuqin.jpg"}},
        "5": {"title": "石宇奇", "description": "中国男子羽毛球运动员"},
        "6": {"title": "安东森", "description": "丹麦羽毛球运动员",
              "thumbnail": {"source": "https://evil.example/wikipedia/commons/thumb/a/ab/x.jpg/250px-x.jpg"}},
        "-1": {"title": "高桥布鲁娜", "missing": ""}}}}
# api.weather.gov's grid: millimetres of snow by period, some past and some beyond three days.
SNOWFALL = {"properties": {"snowfallAmount": {"uom": "wmoUnit:mm", "values": [
    {"validTime": "2026-12-10T12:00:00+00:00/PT6H", "value": 90},
    {"validTime": "2026-12-11T00:00:00+00:00/PT6H", "value": 25.4},
    {"validTime": "2026-12-12T06:00:00+00:00/PT6H", "value": 50.8},
    {"validTime": "2026-12-13T12:00:00+00:00/P1DT6H", "value": 41},
    {"validTime": "2026-12-14T06:00:00+00:00/PT6H", "value": 300},
    {"validTime": "nonsense", "value": 5}, {"validTime": "2026-12-12T12:00:00+00:00/PT6H", "value": None}]}}}


# --- 赛场 ------------------------------------------------------------------------------------------

def _matches(payload):
    return sources.normalize_matches(payload, NOW)["matches"]


def test_a_match_tencent_has_just_opened_is_live_before_its_period_turns():
    # Seen 2026-12-11 09:34 Beijing: livePeriod "1" with matchPeriod still "0" and quarter "进行中";
    # eight minutes later both were "1" and quarter "第1局", the score still 0:0.
    opening = _row("100506:1", "BWF总决赛混双小组赛", "2026-12-11 09:30:00", "0", "蒋振邦/魏雅欣", "古贺辉/斋藤夏",
                   quarter="进行中")
    opening["livePeriod"] = "1"
    playing = _row("100506:2", "BWF总决赛男双小组赛", "2026-12-11 09:30:00", "1", "吴世飞/伊祖丁", "保木卓朗/小林优吾",
                   quarter="第1局")
    now = datetime(2026, 12, 11, 1, 34, tzinfo=timezone.utc)
    found = {match["id"]: match for match in sources.normalize_matches(
        {"code": 0, "data": {"2026-12-11": [opening, playing]}}, now)["matches"]}

    assert found["100506:1"]["state"] == "live" and found["100506:1"]["period"] == ""
    assert found["100506:2"]["state"] == "live" and found["100506:2"]["period"] == "第1局"


def test_tencent_states_and_beijing_times_are_read_from_the_real_shapes():
    cba = {match["id"]: match for match in _matches(CBA)}
    finished, upcoming = cba["100008:100110647"], cba["100008:100110650"]

    # matchPeriod "2" is over even though its quarter still reads "第4节"; "0" is to come; "6" (待定) is left out.
    assert finished["state"] == "finished" and (finished["home_score"], finished["away_score"]) == (95, 83)
    assert upcoming["state"] == "upcoming" and upcoming["period"] == ""
    assert "100008:100110655" not in cba
    # 19:35 in Beijing is 11:35 UTC, 03:35 in California.
    assert finished["start"] == "2026-12-10T11:35:00+00:00"
    assert finished["desc"] == "常规赛第11轮" and finished["home"] == "北京首钢"
    live = next(match for match in _matches(BWF) if match["state"] == "live")
    assert live["period"] == "第2局" and live["china"] is True
    assert live["home_badge"] == "https://sports3.gtimg.com/nationalFlag/26.png/0"
    with pytest.raises(ValueError):
        sources.normalize_matches({"code": 0, "data": []}, NOW)
    with pytest.raises(ValueError):
        sources.normalize_matches({"code": 500, "msg": "busy", "data": {}}, NOW)


def test_a_match_tolerates_missing_fields_and_foreign_badges():
    payload = {"data": {"2026-12-11": [
        {"matchPeriod": "0", "startTime": "2026-12-11 12:00:00", "leftName": "甲", "rightName": "乙",
         "leftBadge": "https://evil.example/flag.png"},
        {"matchPeriod": "0", "startTime": "not a time", "leftName": "甲", "rightName": "乙"},
        {"matchPeriod": "0", "startTime": "2026-12-11 12:00:00", "leftName": "", "rightName": "乙"},
        "junk",
    ], "2026-12-12": None}}

    matches = _matches(payload)

    assert len(matches) == 1
    assert matches[0]["home_badge"] is None and matches[0]["home_score"] is None and matches[0]["stage"] == 1


def test_later_rounds_rank_above_earlier_ones():
    assert sources.match_stage("WTT总决赛混双半决赛") == 4
    assert sources.match_stage("WTT总决赛混双1/4决赛") == 3
    assert sources.match_stage("WTT总决赛男单1/8决赛") == 2
    assert sources.match_stage("WTT总决赛男单决赛") == 5
    assert sources.match_stage("BWF总决赛混双小组赛") == 1  # "总决赛" names the event, not a round
    assert sources.short_stage("斯诺克单局限时赛第1轮") == "单局限时赛第1轮"


def _picked():
    by_competition = {key: _matches(MATCH_PAYLOADS[column]) for column, (key, _tag) in sources.COMPETITIONS.items()}
    return sources.pick_matches(by_competition, NOW)


def test_the_four_rows_are_live_then_soon_then_results_two_a_competition():
    rows = _picked()

    assert [(row["competition"], row["bucket"]) for row in rows] == [
        ("bwf", "live"), ("bwf", "soon"), ("wtt", "soon"), ("cba", "soon")]
    # Within table tennis the semi-final comes before the round of 16.
    assert [row["desc"] for row in rows if row["competition"] == "wtt"] == ["总决赛混双半决赛"]
    assert sum(row["competition"] == "bwf" for row in rows) <= sources.PER_COMPETITION


def test_one_competition_alone_may_fill_the_rows_and_results_follow():
    snooker = _matches(SNOOKER) + _matches({"data": {"2026-12-11": [
        _row(f"100607:9{index}", "斯诺克单局限时赛第1轮", f"2026-12-11 0{index}:10:00", "2", f"选手{index}", "对手",
             ("1", "0"), "第1局") for index in range(1, 5)]}})

    rows = sources.pick_matches({"cba": [], "wtt": [], "bwf": [], "snooker": snooker}, NOW)

    assert len(rows) == 4 and {row["competition"] for row in rows} == {"snooker"}
    assert [row["bucket"] for row in rows] == ["result"] * 4
    # China's players first, then the newest results.
    assert rows[0]["home"] == "赵心童"


@pytest.mark.parametrize("period,direction", [("0", 1), ("1", -1), ("2", -1)])
def test_busy_match_day_retains_both_favourites_and_the_dashboard_timeline(period, direction):
    payload = []
    for i in range(1, 19):
        # The later rounds involving China are further from now. Both pages
        # need their own choices without adding another feed or a larger cache.
        start = (NOW + timedelta(minutes=direction * i * 10)).astimezone(sources.BEIJING)
        payload.append(_row(f"100979:{i}", "WTT女单决赛" if i > 5 else "WTT女单第1轮",
                            f"{start:%Y-%m-%d %H:%M:%S}", period, f"球员{i}", "对手",
                            flags=("26", "16") if i > 5 else ("8", "16")))
    rows = _matches({"data": {"2026-12-11": payload}})
    assert len(rows) == sources.KEPT_PER_STATE
    assert all(row["china"] for row in sources.pick_matches({"wtt": rows}, NOW))
    dashboard = sources.competition_matches("wtt", rows, NOW)
    assert [row["id"] for row in dashboard[:5]] == [f"100979:{i}" for i in range(1, 6)]


def test_each_side_carries_its_last_match_in_the_list():
    rows = {row["id"]: row for row in _matches({"code": 0, "data": {"2026-12-10": [
        _row("100979:1", "WTT总决赛女单1/8决赛", "2026-12-10 12:00:00", "2", "陈幸同", "孙颖莎", ("3", "4")),
        _row("100979:2", "WTT总决赛女单1/8决赛", "2026-12-10 13:00:00", "2", "王曼昱", "早田希娜", ("4", "1")),
        _row("100979:3", "WTT总决赛女单1/4决赛", "2026-12-11 12:00:00", "0", "孙颖莎", "王曼昱", quarter="未开始")]}})}

    assert rows["100979:3"]["home_last"] == {"won": True, "score": "4-3", "opponent": "陈幸同"}
    assert rows["100979:3"]["away_last"] == {"won": True, "score": "4-1", "opponent": "早田希娜"}
    # A match is never its own "last", and a first match has none.
    assert rows["100979:1"]["home_last"] is None and rows["100979:1"]["away_last"] is None


def test_a_club_game_is_filled_in_from_tencents_match_pages():
    before = sources.normalize_match_stat(STAT_BEFORE)

    # The last five games, oldest first; the meetings as (home's wins, away's wins).
    assert before["form"] == {"home": [True, True, True, False, True], "away": [False, True, True]}
    assert before["meetings"] == [2, 1] and "scorers" not in before
    after = sources.normalize_match_stat(STAT_AFTER)
    assert after == {"scorers": {"home": {"name": "桑普森", "points": 28, "icon": SCORER_ICON},
                                 "away": {"name": "姜伟泽", "points": 26, "icon": None}}}
    assert sources.normalize_match_ranks(MATCH_DETAIL) == {"home": 3, "away": 17}
    assert sources.normalize_match_ranks({"data": {"matchInfo": {"leftTeamDesc": "中国"}}}) == {}
    with pytest.raises(ValueError):
        sources.normalize_match_stat({"code": 0, "data": {}})


def test_only_club_rows_are_asked_for_and_one_failing_leaves_the_rest(monkeypatch):
    rows = [{"id": "100008:1", "competition": "cba", "bucket": "result"},
            {"id": "100008:2", "competition": "cba", "bucket": "soon"},
            {"id": "100979:3", "competition": "wtt", "bucket": "soon"},
            {"id": "../etc", "competition": "cba", "bucket": "soon"}]
    asked = sources.detail_requests(rows)
    assert asked == [["100008:1", False], ["100008:2", True]]
    calls = []

    def fake_get(url, context, **kwargs):
        calls.append((url, kwargs["params"]["mid"]))
        if kwargs["params"]["mid"] == "100008:1":
            raise HttpClientError("offline")
        return STAT_BEFORE if url == sources.MATCH_STAT else MATCH_DETAIL

    monkeypatch.setattr(sources, "_get", fake_get)
    details = sources.fetch_match_details(asked, _context())["details"]
    assert list(details) == ["100008:2"] and details["100008:2"]["ranks"] == {"home": 3, "away": 17}
    # The finished game's table places are not asked.
    assert (sources.MATCH_DETAIL, "100008:1") not in calls
    with pytest.raises(HttpClientError):
        sources.fetch_match_details(asked[:1], _context())


def test_a_portrait_is_taken_only_from_a_page_about_the_players_sport():
    rows = [{"competition": "wtt", "home": "雨果/高桥布鲁娜", "away": "王楚钦/孙颖莎"},
            {"competition": "snooker", "home": "韦尔斯", "away": "廖予生"},
            {"competition": "bwf", "home": "石宇奇", "away": "安东森"},
            {"competition": "cba", "home": "北京首钢", "away": "山西汾酒"}]
    wanted = sources.head_requests(rows)
    assert wanted == {"雨果": "wtt", "高桥布鲁娜": "wtt", "王楚钦": "wtt", "孙颖莎": "wtt", "韦尔斯": "snooker",
                      "廖予生": "snooker", "石宇奇": "bwf", "安东森": "bwf"}

    heads = sources.normalize_heads(WIKI, wanted)["heads"]

    # Hugo the writer, a list of namesakes, a page without a picture and a picture off Wikimedia are left out.
    assert heads == {
        "王楚钦": "https://upload.wikimedia.org/wikipedia/commons/thumb/7/7d/Wang_Chuqin.jpg/250px-Wang_Chuqin.jpg",
        "孙颖莎": "https://upload.wikimedia.org/wikipedia/commons/thumb/f/f6/Sun_Yingsha.jpg/250px-Sun_Yingsha.jpg"}
    assert all(sources.safe_head(url) for url in heads.values())
    assert sources.safe_head(HEAD_SUN) is None and sources.safe_head("https://upload.wikimedia.org/x.jpg") is None
    with pytest.raises(ValueError):
        sources.normalize_heads({"error": {}}, wanted)


def test_what_stands_under_a_side_follows_the_game(monkeypatch):
    model = {"details": {"100008:1": {**sources.normalize_match_stat(STAT_BEFORE), "ranks": {"home": 3, "away": 17}},
                         "100008:2": sources.normalize_match_stat(STAT_AFTER)}, "heads": {}}
    coming = {"id": "100008:1", "competition": "cba", "bucket": "soon"}
    rule = (166, 166, 166)

    home = render.side_notes(coming, "home", model, {}, False, rule)
    away = render.side_notes(coming, "away", model, {}, False, rule)
    # The place and the last games before the game, the away side's mirrored.
    assert home == [("text", "第3", "ink", True), ("dots", [True, True, True, False, True])]
    assert away == [("dots", [False, True, True]), ("text", "第17", "ink", True)]
    played = {"id": "100008:2", "competition": "cba", "bucket": "result"}
    assert render.side_notes(played, "home", model, {}, False, rule) == [
        ("text", "桑普森", "ink", False), ("text", "28分", "ink", True)]
    # A player: the last match, won in green and lost in red.
    player = {"id": "100979:3", "competition": "wtt", "bucket": "soon", "home": "孙颖莎",
              "home_last": {"won": False, "score": "2-3", "opponent": "王曼昱"}, "away_last": None}
    assert render.side_notes(player, "home", model, {}, False, rule) == [
        ("text", "负", "down", True), ("text", "2-3", "ink", True), ("text", "王曼昱", "ink", False)]
    assert render.side_notes(player, "away", model, {}, False, rule) == []


def test_with_nothing_in_the_window_each_competition_shows_its_next_match():
    later = {"data": {"2026-12-13": [_row("100008:1", "CBA常规赛第13轮", "2026-12-13 19:35:00", "0", "广东", "辽宁"),
                                     _row("100008:2", "CBA常规赛第13轮", "2026-12-13 20:00:00", "0", "北京", "上海")]}}

    rows = sources.pick_matches({"cba": _matches(later), "wtt": [], "bwf": [], "snooker": _matches(
        {"data": {"2026-12-14": SNOOKER["data"]["2026-12-14"]}})}, NOW)

    assert [(row["competition"], row["bucket"]) for row in rows] == [("cba", "next"), ("snooker", "next")]
    assert render.match_state(rows[0], NOW) == "12/13 03:35"
    assert sources.pick_matches({"cba": [], "wtt": []}, NOW) == []


def test_a_row_says_its_state_in_the_frames_own_time():
    rows = {(row["competition"], row["bucket"]): row for row in _picked()}

    assert render.match_state(rows[("bwf", "live")], NOW) == "第2局"
    assert render.match_state(rows[("bwf", "soon")], NOW) == "18:30"  # 10:30 in Beijing
    assert render.match_state(rows[("cba", "soon")], NOW) == "明天 03:35"
    assert render.match_state({"bucket": "result"}, NOW) == "已结束"
    assert render.match_state({"bucket": "live", "period": "第4节", "clock": "3:20"}, NOW) == "第4节 3:20"


def test_the_match_request_spans_beijings_yesterday_to_three_days_on(monkeypatch):
    seen = {}

    def fake_get(url, context, **kwargs):
        seen.update(url=url, **kwargs)
        return CBA

    monkeypatch.setattr(sources, "_get", fake_get)
    sources.fetch_matches("100008", NOW, _context())

    assert seen["url"] == sources.MATCHES and seen["max_bytes"] == sources.MATCH_MAX_BYTES
    assert seen["params"] == {"today": "2026-12-11", "startTime": "2026-12-10", "endTime": "2026-12-14",
                              "columnId": "100008", "index": 3, "isInit": "true"}


def test_the_individual_sports_include_the_previous_round_across_beijing_midnight(monkeypatch):
    params = {}

    def fetch(url, context, **options):
        params.update(options["params"])
        return {"data": {"day": [
            _row("1", "女单半决赛", "2026-12-09 22:15:00", "2", "甲", "乙", ("4", "1")),
            _row("2", "女单决赛", "2026-12-10 23:15:00", "2", "甲", "丙", ("3", "4")),
            _row("3", "男单决赛", "2026-12-11 23:15:00", 0, "丁", "戊"),
        ]}}

    monkeypatch.setattr(sources, "_get", fetch)
    data = sources.fetch_matches("100979", NOW, _context())
    assert params["startTime"] == "2026-12-09"
    assert {row["id"] for row in data["matches"]} == {"2", "3"}
    final = next(row for row in data["matches"] if row["id"] == "2")
    assert final["home_last"] == {"opponent": "乙", "score": "4-1", "won": True}


def test_cba_quarters_require_matching_lengths_and_totals():
    rows = [["-", "22", "21", "21", "11", "75"], ["-", "18", "25", "24", "22", "89"]]
    data = {"teamInfo": {"leftName": "南京", "rightName": "上海"}, "periodGoals": {"rows": rows}}
    assert sources.normalize_match_stat({"data": data})["quarters"] == [[22, 21, 21, 11], [18, 25, 24, 22]]
    rows[0][-1] = "74"
    assert "quarters" not in sources.normalize_match_stat({"data": data})
    rows[0][-1] = "75"
    rows[1][2] = "-"
    assert "quarters" not in sources.normalize_match_stat({"data": data})
    rows[1] = ["-", "18", "18"]
    assert "quarters" not in sources.normalize_match_stat({"data": data})


# --- 电台此刻 --------------------------------------------------------------------------------------

def test_kexp_skips_air_breaks_and_names_its_show():
    play = sources.normalize_kexp(KEXP, KEXP_SHOW)

    assert (play["title"], play["artist"], play["show"]) == ("I Want Some More", "Dan Auerbach", "Drive Time")
    assert play["cover"] == KEXP_COVER and play["played_at"] == "2026-12-11T00:28:33+00:00"
    assert sources.on_air(play, NOW)
    # Only air breaks: the show stands alone, and is not "now playing" a track.
    quiet = sources.normalize_kexp({"results": KEXP["results"][:1]}, KEXP_SHOW)
    assert quiet["title"] == "" and quiet["show"] == "Drive Time" and not sources.on_air(quiet, NOW)
    with pytest.raises(ValueError):
        sources.normalize_kexp({"results": KEXP["results"][:1]}, None)


def test_each_station_reads_its_own_shape():
    kcrw = sources.normalize_kcrw(KCRW)
    bbc = sources.normalize_bbc6(BBC6, NOW)
    nts = sources.normalize_nts(NTS)
    soma = sources.normalize_soma(SOMA)

    assert (kcrw["title"], kcrw["cover"], kcrw["show"]) == ("Pray 4 Me", KCRW_COVER, "Eclectic 24")
    # "6 Minutes Ago" becomes a time; the BBC's stock picture is no cover.
    assert bbc["played_at"] == (NOW - timedelta(minutes=6)).astimezone(timezone.utc).isoformat()
    assert bbc["cover"] is None and (bbc["title"], bbc["artist"]) == ("In On It (feat. DJ Harmony)", "Tim Reaper")
    assert nts["kind"] == "show" and nts["show"] == "Ghost Notes Worldwide w/ TAH & Calvo"
    assert nts["artist"] == "Electronica · Beats" and nts["cover"] == NTS_COVER
    assert (soma["title"], soma["artist"]) == ("Green Hair", "Tetris") and sources.on_air(soma, NOW)
    assert sources.safe_cover("https://evil.example/cover.jpg") is None
    for normalise, empty in ((sources.normalize_kcrw, {}), (sources.normalize_nts, {"results": []}),
                             (sources.normalize_soma, {"songs": []})):
        with pytest.raises(ValueError):
            normalise(empty)
    with pytest.raises(ValueError):
        sources.normalize_bbc6({"data": []}, NOW)


def test_a_play_older_than_fifteen_minutes_is_a_programme_not_a_song():
    old = {**sources.normalize_kcrw(KCRW), "played_at": (NOW - timedelta(minutes=16)).isoformat()}
    hour_old = sources.normalize_bbc6({"data": [{**BBC6["data"][0], "offset": {"label": "1 Hour Ago"}}]}, NOW)

    assert not sources.on_air(old, NOW) and not sources.on_air(hour_old, NOW)
    assert render.station_line({**old, "now": False}) == "节目中 · Eclectic 24"
    assert render.station_line({**hour_old, "now": False}) == "节目中"
    assert render.station_line({**sources.normalize_kcrw(KCRW), "now": True}) == "Pray 4 Me — Boy Harsher"
    # A show is on until it ends.
    nts = sources.normalize_nts(NTS)
    assert sources.on_air(nts, NOW) and not sources.on_air(nts, NOW + timedelta(hours=3))


def test_the_lead_station_has_a_cover_and_takes_turns():
    plays = {"kexp": sources.normalize_kexp(KEXP, KEXP_SHOW), "kcrw": sources.normalize_kcrw(KCRW),
             "bbc6": sources.normalize_bbc6(BBC6, NOW), "nts": sources.normalize_nts(NTS),
             "somafm": sources.normalize_soma(SOMA)}
    covers = {KEXP_COVER, KCRW_COVER, NTS_COVER}

    leads = [sources.pick_stations(plays, NOW, slot, covers)[0]["station"] for slot in range(4)]
    lead, rest = sources.pick_stations(plays, NOW, 0, covers)

    assert leads == ["kexp", "kcrw", "nts", "kexp"]
    assert len(rest) == 2 and lead["station"] not in {entry["station"] for entry in rest}
    # Without any cover at hand the first station with a track on leads.
    assert sources.pick_stations(plays, NOW, 1, set())[0]["station"] == "kexp"
    assert sources.pick_stations({}, NOW, 0) == (None, [])


# --- 湾区吃什么 ------------------------------------------------------------------------------------

def test_eater_keeps_its_headlines_and_only_its_own_pictures():
    items = sources.normalize_eater(EATER)["items"]

    assert items[0]["title"] == "The 15 Best Chinese Restaurants in San Francisco"
    assert items[0]["image"] == EATER_PHOTO + sources.EATER_IMAGE_QUERY
    assert sources.safe_eater_image(items[0]["image"]) == items[0]["image"]
    assert items[0]["published"] == "2026-12-10T19:51:52+00:00"
    assert items[1]["image"] is None  # a picture off Eater's host
    with pytest.raises(ValueError):
        sources.normalize_eater("<feed></feed>")


def test_socrata_requests_always_bound_their_rows_and_dates(monkeypatch):
    calls = []

    def fake_get(url, context, **kwargs):
        calls.append((url, kwargs))
        return INSPECTIONS if url == sources.INSPECTIONS else TRUCKS

    monkeypatch.setattr(sources, "_get", fake_get)
    inspections = sources.fetch_inspections(date(2026, 12, 10), _context())
    sources.fetch_trucks(3, _context())

    where = calls[0][1]["params"]["$where"]
    assert "inspection_date between '2026-12-07T00:00:00' and '2026-12-10T23:59:59'" in where
    assert "facility_rating_status != 'Pass'" in where
    assert calls[0][1]["params"]["$limit"] == 20 and calls[0][1]["params"]["$order"] == "inspection_date DESC"
    assert calls[1][1]["params"]["$limit"] == 500 and calls[1][1]["params"]["dayofweekstr"] == "Thursday"
    # A row dated past today is dropped even if the provider returns it.
    assert inspections["items"] == [{"day": "2026-12-08", "name": "La Casbah Inc", "rating": "有条件通过",
                                     "area": "Mission"}]
    assert render.inspection_line(inspections["items"]) == "12/8 · La Casbah Inc 有条件通过"
    assert render.inspection_line([]) == ""


def test_the_food_truck_line_follows_the_schedule_through_the_day():
    trucks = sources.normalize_trucks(TRUCKS)

    # The unapproved permit and the repeated row are left out.
    assert trucks["stops"] == [[540, 1020, "Cesar Chavez St"], [420, 1080, "Bay Shore Blvd"],
                               [660, 1140, "Bay Shore Blvd"], [1200, 1380, "Market St"]]
    noon = sources.trucks_now(trucks, 12 * 60)
    assert (noon["open"], noon["street"], noon["street_count"]) == (3, "Bay Shore Blvd", 2)
    assert render.truck_line(trucks, NOW.replace(hour=12, minute=0)) == "现在营业 3 处 · Bay Shore Blvd 最多"
    assert render.truck_line(trucks, NOW.replace(hour=19, minute=30)) == "20:00 起 1 处开张"
    assert render.truck_line(trucks, NOW.replace(hour=23, minute=30)) == "今天已收摊"
    assert sources.street_name("1301 CESAR CHAVEZ ST") == "Cesar Chavez St"
    assert sources.street_name("2 3RD ST") == "3rd St"
    with pytest.raises(ValueError):
        sources.normalize_trucks({"error": True})


# --- Tahoe 雪况 ------------------------------------------------------------------------------------

def test_avalanche_levels_follow_the_official_scale():
    danger = sources.normalize_danger(AVALANCHE_MAP)
    forecast = sources.normalize_forecast(AVALANCHE_FORECAST)

    assert danger == {"level": 1, "zone": "Central Sierra Nevada", "start": "2026-12-10T14:37:00+00:00",
                      "end": "2026-12-11T12:00:00+00:00", "off_season": False}
    assert forecast["tomorrow"] == {"upper": 3, "middle": 2, "lower": 1}
    assert [sources.DANGER_SCALE[level][0] for level in range(1, 6)] == ["低", "中等", "较高", "高", "极高"]
    for level in range(1, 6):
        feature = {"id": 2458, "properties": {**AVALANCHE_MAP["features"][0]["properties"], "danger_level": level}}
        assert sources.normalize_danger({"features": [feature]})["level"] == level
    # No rating (-1) and the off-season: nothing to colour.
    summer = {"id": 2458, "properties": {"name": "Central Sierra Nevada", "danger_level": -1, "off_season": True}}
    off = sources.normalize_danger({"features": [summer]})
    assert off["level"] == 0 and off["off_season"] is True and sources.valid_danger(off)
    # Between two forecasts (seen 2026-12-11 05:50) the zone reads "no rating" in season: no chip, not off season.
    lapsed = sources.normalize_danger({"features": [{"id": 2458, "properties": {
        "name": "Central Sierra Nevada", "danger": "no rating", "danger_level": -1, "off_season": False,
        "start_date": None, "end_date": None}}]})
    assert lapsed["level"] == 0 and lapsed["off_season"] is False and lapsed["end"] is None
    assert sources.snow_season(NOW.replace(month=10)) == "雪季未开始"
    assert sources.snow_season(NOW.replace(month=5)) == "雪季已结束"
    with pytest.raises(ValueError):
        sources.normalize_danger({"features": []})
    with pytest.raises(ValueError):
        sources.normalize_forecast({"danger": [{"valid_day": "current", "upper": 9, "middle": 1, "lower": 1}]})


def test_snow_depths_come_in_centimetres_with_the_days_change():
    stations = sources.normalize_snotel(SNOTEL)["stations"]

    assert stations == [{"name": "Palisades", "day": "2026-12-09", "depth_cm": 76, "change_cm": -3, "low_c": -3,
                         "high_c": 7, "normal_pct": 97},
                        {"name": "Mt Rose", "day": "2026-12-09", "depth_cm": 91, "change_cm": None, "low_c": None,
                         "high_c": None, "normal_pct": None}]
    assert render.temperature_words(stations[0]) == "−3/7°" and render.temperature_words(stations[1]) == ""
    assert render.snowpack_normal(stations) == 97 and render.snowpack_normal(stations[1:]) is None
    with pytest.raises(ValueError):
        sources.normalize_snotel([])


def test_the_snow_to_fall_is_summed_over_the_next_three_days():
    # NOW is 2026-12-11 00:35 UTC: the period that ended, and the one starting past three days, are left out.
    snowfall = sources.normalize_snowfall(SNOWFALL, NOW)

    assert snowfall == {"snow_cm": 12, "hours": 72} and sources.valid_snowfall(snowfall)
    assert render.snowfall_words(snowfall) == "新雪约 12 cm"
    assert render.snowfall_words({"snow_cm": 0, "hours": 72}) == "无新雪"
    with pytest.raises(ValueError):
        sources.normalize_snowfall({"properties": {"snowfallAmount": {"values": []}}}, NOW)
    with pytest.raises(ValueError):
        sources.normalize_snowfall({"properties": {"snowfallAmount": {"values": [
            {"validTime": "2026-12-01T00:00:00+00:00/PT6H", "value": 3}]}}}, NOW)


def test_the_forecast_names_its_first_avalanche_problem():
    assert sources.normalize_forecast(AVALANCHE_FORECAST)["problem"] == "风板"
    assert sources.problem_name("Deep Persistent Slab") == "深层雪板" and sources.problem_name("Loose Wet") == "湿松雪"
    assert sources.problem_name("Something New") == ""


def test_the_snow_map_is_asked_by_date_newest_first():
    urls = sources.snow_map_urls(NOW)  # 00:35 UTC on the 11th

    assert urls[0].endswith("/nsm_depth/202612/nsm_depth_2026121105_Sierra_Nevada.jpg")
    assert urls[1].endswith("/nsm_depth_2026121005_Sierra_Nevada.jpg") and len(urls) == 3
    assert all(sources.safe_snow_map(url) == url for url in urls)
    assert sources.safe_snow_map(urls[0].replace("www.nohrsc.noaa.gov", "evil.example")) is None


# --- 湾区之窗 --------------------------------------------------------------------------------------

def _scene(size=(960, 540), seed=7):
    """A picture with a sky, a ridge and detail: what a usable camera view measures like."""
    rng = random.Random(seed)
    image = Image.new("RGB", size, (150, 180, 220))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, size[1] // 2, size[0], size[1]), fill=(60, 80, 50))
    for _ in range(500):
        x, y = rng.randrange(size[0]), rng.randrange(size[1])
        shade = rng.randrange(256)
        draw.rectangle((x, y, x + rng.randrange(4, 40), y + rng.randrange(4, 30)), fill=(shade, shade // 2, 255 - shade))
    return image


def _fog(size=(960, 540)):
    image = Image.new("RGB", size)
    image.putdata([(110 + 60 * y // size[1],) * 3 for y in range(size[1]) for _x in range(size[0])])
    return image


def _city_at_night(size=(960, 540)):
    rng = random.Random(3)
    image = Image.new("RGB", size, (6, 6, 10))
    draw = ImageDraw.Draw(image)
    for _ in range(900):
        x, y = rng.randrange(size[0]), rng.randrange(size[1] // 2, size[1])
        draw.rectangle((x, y, x + 5, y + 5), fill=(255, 220, 150))
    return image


def test_unusable_frames_are_told_from_usable_ones():
    card = Image.new("RGB", (960, 540), (40, 40, 40))
    ImageDraw.Draw(card).rectangle((300, 240, 660, 300), fill=(230, 230, 230))

    assert sources.frame_fault(_scene()) == ""
    assert sources.frame_fault(_city_at_night()) == ""  # dark on average, but lit
    assert sources.frame_fault(Image.new("RGB", (960, 540), (4, 4, 6))) == "dark"
    assert sources.frame_fault(Image.new("RGB", (960, 540), (245, 245, 245))) == "flat"
    assert sources.frame_fault(_fog()) == "flat"  # a soft gradient with no detail
    assert sources.frame_fault(card) == "card"
    # A city before dawn: more than half of it one dark tone, lights all over. Not a notice.
    city = Image.new("RGB", (960, 540), (38, 38, 38))
    for y in range(330, 540, 30):
        for x in range(0, 960, 30):
            ImageDraw.Draw(city).rectangle((x, y, x + 7, y + 7), fill=(255, 255, 255))
    assert sources.frame_fault(city) == ""
    # Fog through a night camera: grainy, but an even grey with no light in it.
    rng = random.Random(3)
    grain = Image.new("L", (960, 540))
    grain.putdata([78 + rng.randrange(-22, 23) for _ in range(960 * 540)])
    assert sources.frame_fault(grain.convert("RGB")) == "flat"


def test_the_shortlist_is_about_eight_named_views_on_known_hosts():
    views = sources.load_views()

    assert 8 <= len(views) <= 12 and len({view["id"] for view in views}) == len(views)
    assert sum(view["night"] for view in views) >= 3
    for view in views:
        host = view["url"].split("/")[2]
        assert host == sources.ALERT_HOST if view["kind"] == "alert" else host in sources.STILL_HOSTS
        assert any("一" <= char <= "鿿" for char in view["name"])
    assert sources.load_views(Path("missing.json")) == []


def test_the_lead_view_holds_for_its_slot_and_does_not_repeat():
    views = sources.load_views()

    leads = [sources.view_order(views, SLOT + step, False)[0]["id"] for step in range(len(views))]
    night = sources.view_order(views, SLOT, True)

    assert sources.view_order(views, SLOT, False) == sources.view_order(views, SLOT, False)
    assert sorted(leads) == sorted(view["id"] for view in views)  # every view leads once a round
    lit = sum(view["night"] for view in views)
    assert all(view["night"] for view in night[:lit]) and len(night) == len(views)
    assert sources.is_night(NOW.replace(hour=22)) and not sources.is_night(NOW.replace(hour=12))


def test_a_frames_time_comes_from_its_dated_address_or_last_modified():
    alert = {"kind": "alert"}
    dated = "https://cameras.alertcalifornia.org/insight/sutrotower-cam01/image/2026-12-11T00/2026-12-11T00-32-25_000Z-ff72.jpg"

    assert sources.frame_taken(alert, dated, {}) == datetime(2026, 12, 11, 0, 32, 25, tzinfo=timezone.utc)
    assert sources.frame_taken({"kind": "still"}, "https://pixelcaster.com/x.jpg",
                               {"Last-Modified": "Fri, 11 Dec 2026 00:30:58 GMT"}) == datetime(
                                   2026, 12, 11, 0, 30, 58, tzinfo=timezone.utc)
    assert sources.frame_taken({"kind": "still"}, "", {"Last-Modified": "Thu, 01 Jan 1970 00:00:00 GMT"}) is None
    assert sources.frame_taken(alert, "https://cameras.alertcalifornia.org/latest-frame.jpg", {}) is None


def test_a_camera_redirect_is_followed_once_and_only_on_its_own_host():
    def response(location, url="https://cameras.alertcalifornia.org/public-camera-data/Axis-X/latest-frame.jpg"):
        return SimpleNamespace(is_redirect=location is not None, url=url, headers={"Location": location or ""})

    hook = sources.same_host_redirects(sources.ALERT_HOST)
    first = response("/insight/x/image/2026-12-11T00/2026-12-11T00-32-25_000Z-ff72.jpg")
    assert hook(first) is first
    assert hook(response(None)) is not None  # the picture itself
    with pytest.raises(requests.exceptions.TooManyRedirects):
        hook(response("/again.jpg"))  # a second hop
    for target in ("https://evil.example/frame.jpg", "http://cameras.alertcalifornia.org/frame.jpg",
                   "https://user@cameras.alertcalifornia.org/frame.jpg"):
        with pytest.raises(requests.exceptions.TooManyRedirects):
            sources.same_host_redirects(sources.ALERT_HOST)(response(target))


# --- the page ----------------------------------------------------------------------------------------

def _jpeg(image):
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=85)
    return buffer.getvalue()


def _png(image):
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class _Feeds:
    """Stands in for the JSON and text client: every feed answers from the samples above."""

    def __init__(self, failing=False):
        self.failing = failing
        self.calls = []

    def _answer(self, url, params):
        self.calls.append(url)
        if self.failing:
            raise HttpClientError("offline")
        answers = {sources.KEXP_PLAYS: KEXP, sources.KEXP_SHOWS: KEXP_SHOW, sources.KCRW: KCRW, sources.BBC6: BBC6,
                   sources.NTS: NTS, sources.SOMA: SOMA, sources.EATER: EATER, sources.TRUCKS: TRUCKS,
                   sources.INSPECTIONS: INSPECTIONS, sources.AVALANCHE_MAP: AVALANCHE_MAP,
                   sources.AVALANCHE_FORECAST: AVALANCHE_FORECAST, sources.SNOTEL: SNOTEL,
                   sources.SNOWFALL: SNOWFALL, sources.MATCH_STAT: STAT_BEFORE, sources.MATCH_DETAIL: MATCH_DETAIL,
                   sources.WIKI: WIKI}
        if url == sources.MATCHES:
            return MATCH_PAYLOADS[params["columnId"]]
        return answers[url]

    def request_json(self, method, url, **kwargs):
        return SimpleNamespace(data=self._answer(url, kwargs.get("params")))

    def request_text(self, method, url, **kwargs):
        return SimpleNamespace(data=self._answer(url, kwargs.get("params")))


class _Pictures:
    """Stands in for the picture client: camera frames by view, and any other picture asked for."""

    def __init__(self, frames=None, failing=False):
        self.frames = frames or {}
        self.failing = failing
        self.calls = []

    def request_bytes(self, method, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.failing:
            raise HttpClientError("offline")
        if url.startswith(f"https://{sources.ALERT_HOST}/"):
            stream = url.split("/")[-2]
            picture = self.frames.get(stream, _scene(seed=len(stream)))
            final = (f"https://{sources.ALERT_HOST}/insight/{stream.lower()}/image/2026-12-11T00/"
                     "2026-12-11T00-32-25_000Z-ff72.jpg")
            return SimpleNamespace(data=_jpeg(picture), url=final, headers={})
        if url.split("/")[2] in sources.STILL_HOSTS:
            picture = self.frames.get(url, _scene(seed=11))
            return SimpleNamespace(data=_jpeg(picture), url=url,
                                   headers={"Last-Modified": "Fri, 11 Dec 2026 00:30:58 GMT"})
        if "nohrsc" in url:
            return SimpleNamespace(data=_jpeg(_scene((445, 604), seed=5)), url=url, headers={})
        if "gtimg" in url:
            return SimpleNamespace(data=_png(Image.new("RGBA", (64, 43), (222, 41, 16, 255))), url=url, headers={})
        return SimpleNamespace(data=_jpeg(_scene((300, 300), seed=2)), url=url, headers={})


def _stub(monkeypatch, tmp_path, feeds=None, pictures=None):
    monkeypatch.setenv("OUTSIDE_NOW_CACHE_DIR", str(tmp_path))
    feeds, pictures = feeds or _Feeds(), pictures or _Pictures()
    monkeypatch.setattr(sources, "get_http_client", lambda: feeds)
    monkeypatch.setattr(outside_now, "get_http_client", lambda: pictures)
    return feeds, pictures


def _draw(plugin, *, network=True, now=NOW, slot=SLOT, mode="day"):
    payload = plugin._payload({}, now, allow_network=network, context=_context())
    model = plugin._model(payload, now)
    plugin._match_extras({}, model, now, allow_network=network, context=_context())
    frames = plugin._frames(now, slot, allow_network=network, context=_context())
    images = plugin._images(model, now, allow_network=network, context=_context())
    model.update(frames=frames, slot=slot)
    page = render.render_page((800, 480), model, {"themeMode": mode}, now, images)
    return SimpleNamespace(payload=payload, model=model, frames=frames, images=images, page=page)


def _band(page, box, name, night=False):
    return page.getpixel((box[0] + 20, box[1] + 2)) == render.BLOCKS[name][1 if night else 0]


def _inked(page, box, paper):
    """How many pixels inside ``box`` below its title line differ from the paper."""
    area = page.crop((box[0], box[1] + render.BAND + render.HEAD, box[2], box[3]))
    difference = ImageChops.difference(area, Image.new("RGB", area.size, paper)).convert("L")
    return area.width * area.height - difference.histogram()[0]


def test_old_rows_keep_their_own_clocks_beside_live_feeds(monkeypatch, tmp_path, caplog):
    _stub(monkeypatch, tmp_path)
    plugin = OutsideNow({"id": "outside_now"})
    with caplog.at_level("INFO"):
        payload = plugin._payload({}, NOW, allow_network=True, context=_context())
    for group in ("matches", "radio", "inspections"):
        assert f"group={group} " in caplog.text
    for result in (payload["matches"]["bwf"], payload["radio"]["kexp"]):
        result.update(state="stale_cache", fetched_at=(NOW - timedelta(minutes=10)).isoformat())
    payload["inspections"].update(state="stale_cache", fetched_at=(NOW - timedelta(days=1)).isoformat())
    model = plugin._model(payload, NOW)
    states = {(m["competition"], m["bucket"]): render.match_state(m, NOW) for m in model["matches"]}
    assert states["bwf", "live"] == "缓存 16:25"
    assert states["cba", "soon"] == "明天 03:35"
    play = model["plays"]["kexp"]
    assert not sources.on_air(play, NOW)
    assert render.station_line(play).startswith("缓存 16:25")
    assert not render.station_line(model["plays"]["bbc6"]).startswith("缓存")
    assert "cache_label" not in payload["radio"]["kexp"]["data"]
    assert render.inspection_line(model["inspections"], model["inspection_status"]).startswith("缓存 昨天 16:35")
    payload["inspections"].update(state="unavailable", data={})
    assert plugin._model(payload, NOW)["inspection_status"] == "暂无数据"
    with render.render_page((800, 480), model, {"themeMode": "day"}, NOW, {}) as image:
        assert image.size == (800, 480)


def test_the_whole_page_draws_five_blocks_from_stubbed_sources(monkeypatch, tmp_path):
    feeds, pictures = _stub(monkeypatch, tmp_path)
    plugin = OutsideNow({"id": "outside_now"})

    drawn = _draw(plugin)

    assert drawn.page.size == (800, 480) and drawn.page.getpixel((2, 2)) == (255, 255, 255)
    states = [result["state"] for result in drawn.payload["results"]]
    assert states == ["live"] * 4
    for box, name in ((render.WINDOW, "window"), (render.ARENA, "arena"), (render.RADIO, "radio"),
                      (render.FOOD, "food"), (render.SNOW, "snow")):
        assert _band(drawn.page, box, name)
        assert _inked(drawn.page, box, (255, 255, 255)) > 1500
    # Three views, the lead first, each asked once and following its camera's own redirect rule.
    assert len(drawn.frames) == 3 and all(frame["live"] for frame in drawn.frames)
    lead = sources.view_order(sources.load_views(), SLOT, False)[0]
    assert drawn.frames[0]["view"]["id"] == lead["id"]
    camera_calls = [kwargs for url, kwargs in pictures.calls if sources.ALERT_HOST in url]
    assert camera_calls and all(kwargs["allow_redirects"] is True and "response" in kwargs["hooks"]
                                and kwargs["max_bytes"] == outside_now.FRAME_LIMITS.max_bytes for kwargs in camera_calls)
    others = [kwargs for url, kwargs in pictures.calls if sources.ALERT_HOST not in url]
    assert others and all(kwargs["allow_redirects"] is False for kwargs in others)
    # The crests of the rows shown, the covers on air, the story's photo and the snow map.
    assert "snow_map" in drawn.images and KEXP_COVER in drawn.images and EATER_PHOTO + sources.EATER_IMAGE_QUERY in drawn.images
    assert "https://sports3.gtimg.com/nationalFlag/26.png/0" in drawn.images
    # The club row's record and the portraits of the players Wikipedia vouches for, asked once.
    assert drawn.model["details"]["100008:100110650"]["ranks"] == {"home": 3, "away": 17}
    assert set(drawn.model["heads"]) == {"王楚钦", "孙颖莎"} and all(url in drawn.images for url in drawn.model["heads"].values())
    assert feeds.calls.count(sources.WIKI) == 1 and drawn.model["snowfall"] == {"snow_cm": 12, "hours": 72}
    night = _draw(plugin, mode="night")
    assert night.page.getpixel((2, 2)) == (0, 0, 0) and _band(night.page, render.SNOW, "snow", night=True)


def test_with_every_source_failing_the_page_still_draws_five_quiet_blocks(monkeypatch, tmp_path):
    _stub(monkeypatch, tmp_path, _Feeds(failing=True), _Pictures(failing=True))
    plugin = OutsideNow({"id": "outside_now"})

    drawn = _draw(plugin)

    assert all(result["state"] == "unavailable" for result in drawn.payload["results"])
    assert drawn.frames == [] and drawn.images == {}
    assert drawn.model["matches"] == [] and drawn.model["plays"] == {} and drawn.model["danger"] is None
    for box, name in ((render.WINDOW, "window"), (render.ARENA, "arena"), (render.RADIO, "radio"),
                      (render.FOOD, "food"), (render.SNOW, "snow")):
        assert _band(drawn.page, box, name)
        # A quiet line and its note, and nothing else: no error text, no empty frame.
        assert 150 < _inked(drawn.page, box, (255, 255, 255)) < 4000


def test_one_failing_block_leaves_the_others_alone(monkeypatch, tmp_path):
    feeds, _pictures = _stub(monkeypatch, tmp_path)
    answer = feeds._answer

    def without_tencent(url, params):
        if url == sources.MATCHES:
            raise HttpClientError("offline")
        return answer(url, params)

    feeds._answer = without_tencent
    drawn = _draw(OutsideNow({"id": "outside_now"}))

    assert drawn.model["matches"] == [] and len(drawn.model["plays"]) == 5 and drawn.model["stories"]
    assert [result["state"] for result in drawn.payload["results"]] == ["unavailable", "live", "live", "live"]


@pytest.mark.parametrize("minutes", (2, 5))
def test_a_cached_redraw_shows_the_same_page_without_the_network(monkeypatch, tmp_path, minutes):
    feeds, pictures = _stub(monkeypatch, tmp_path)
    plugin = OutsideNow({"id": "outside_now"})
    first = _draw(plugin)
    feeds.calls.clear()
    pictures.calls.clear()
    feeds.failing = pictures.failing = True

    again = _draw(plugin, network=False, now=NOW + timedelta(minutes=minutes), slot=SLOT + 1)

    assert feeds.calls == [] and pictures.calls == []
    assert [frame["view"]["id"] for frame in again.frames] == [frame["view"]["id"] for frame in first.frames]
    # Once radio expires (3 minutes), its rows show the last reading without a live cover.
    expired = {play.get("cover") for play in first.model["plays"].values()} if minutes == 5 else set()
    assert set(again.images) == set(first.images) - expired
    assert bool(again.model["plays"]["kexp"]["cache_label"]) == (minutes == 5)
    assert [row["id"] for row in again.model["matches"]] == [row["id"] for row in first.model["matches"]]
    assert _inked(again.page, render.WINDOW, (255, 255, 255)) > 20000


@pytest.mark.parametrize("frames", (True, False))
def test_cancel_during_second_batch_closes_the_first_picture(monkeypatch, tmp_path, frames):
    _stub(monkeypatch, tmp_path)
    plugin = OutsideNow({"id": "outside_now"})
    first = Image.new("RGB", (10, 10))
    results = iter([{"slot": SLOT, "taken": NOW.isoformat()} if frames else {"a": first}])

    def fetch(*_a, **_kw):
        item = next(results, None)
        if item is None:
            raise outside_now.TaskCancelled("stopped")
        return item

    monkeypatch.setattr(plugin, "_fetch_frame", fetch)
    monkeypatch.setattr(plugin, "_open_frame", lambda *_a: first)
    monkeypatch.setattr(outside_now, "load_thumbnails", fetch)
    with pytest.raises(outside_now.TaskCancelled):
        if frames:
            plugin._frames(NOW, SLOT, allow_network=True, context=_context())
        else:
            plugin._images({"matches": []}, NOW, allow_network=True, context=_context())
    with pytest.raises(ValueError, match="closed"):
        first.getpixel((0, 0))


def test_a_bad_frame_gives_way_to_the_next_view_and_the_last_good_one_stands_in(monkeypatch, tmp_path):
    views = sources.view_order(sources.load_views(), SLOT, False)
    lead = views[0]
    key = lead["url"].split("/")[-2] if lead["kind"] == "alert" else lead["url"]
    feeds, pictures = _stub(monkeypatch, tmp_path, pictures=_Pictures(frames={key: _fog((1920, 1080))}))
    plugin = OutsideNow({"id": "outside_now"})

    drawn = _draw(plugin)

    shown = [frame["view"]["id"] for frame in drawn.frames]
    assert lead["id"] not in shown and shown == [view["id"] for view in views[1:4]]
    index = json.loads((tmp_path / "frames" / "frames.json").read_text(encoding="utf-8"))
    assert index["frames"][lead["id"]]["fault"] == "flat" and index["shown"] == shown
    # Two hours on every camera is down: the newest good view stays, marked as the last frame.
    pictures.failing = True
    later = NOW + timedelta(hours=2)
    stale = _draw(plugin, now=later, slot=SLOT + 12)
    assert len(stale.frames) == 1 and stale.frames[0]["live"] is False
    assert render.frame_caption(stale.frames[0], later) == "最近一帧 16:32"
    assert render.frame_caption(drawn.frames[0], NOW) == "16:32 拍摄"


def test_generate_image_reports_where_the_page_came_from(monkeypatch, tmp_path):
    _stub(monkeypatch, tmp_path)
    plugin = OutsideNow({"id": "outside_now"})
    monkeypatch.setattr(plugin, "resolve_theme", lambda settings, device_config: {"mode": "day"})
    monkeypatch.setattr(plugin, "get_dimensions", lambda device_config: (800, 480))
    monkeypatch.setattr(sources, "local_now", lambda now=None, zone=sources.PACIFIC: NOW)
    device = SimpleNamespace(get_config=lambda key, default=None: "America/Los_Angeles" if key == "timezone" else default)

    image = plugin.generate_image({}, device)
    cached = plugin.generate_image({"_theme_render_only": True}, device)

    assert image.size == (800, 480) and read_source_provenance(image) == SourceProvenance.LIVE
    assert read_source_provenance(cached) in (SourceProvenance.FRESH_CACHE, SourceProvenance.STALE_CACHE)


def test_every_source_logo_and_line_icon_the_page_names_is_packaged():
    for name in (name for row in render.HEADER_LOGOS for name in row):
        assert (render.LOGOS / f"{name}.png").is_file(), name
        assert name in render.HEADER_LOGO_H
    assert set(sources.STATIONS) <= {name for row in render.HEADER_LOGOS for name in row}
    icons = [f"sport-{key}" for key in render.TAGS] + ["truck", "inspection", "news", "snowfall", "snow-water"]
    for name in icons:
        assert (render.ICONS / f"{name}.png").is_file(), name


def test_plate_logos_keep_their_print_by_night_and_dark_lettering_takes_the_ink():
    canvas = render.PageCanvas(dict(render.NIGHT))
    plate = render._logo(canvas, True, "somafm", 16)
    assert plate.tobytes() == render._logo(canvas, False, "somafm", 16).tobytes()
    inked = render._logo(canvas, True, "eater_sf", 16)
    visible = [pixel[:3] for pixel in inked.get_flattened_data() if pixel[3] > 200]
    assert visible and min(min(pixel) for pixel in visible) > 200
