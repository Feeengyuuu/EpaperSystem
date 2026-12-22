"""Who the date panel's host is and what it says (pure scene choice)."""

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.simple_calendar import panel_scene  # noqa: E402
from plugins.simple_calendar.panel_scene import choose_scene  # noqa: E402

TZ = timezone(timedelta(hours=-7))
THURSDAY = date(2026, 10, 22)


def at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ)


def plan(day, hour, minute, title="Dentist appointment"):
    return {"date": day, "title": title, "label": "ME", "kind": "personal", "starts_at": at(day, hour, minute)}


def holiday(day, title, label="US"):
    return {"date": day, "title": title, "label": label, "kind": "holiday"}


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [(4, 59, "night"), (5, 0, "dawn"), (8, 59, "dawn"), (9, 0, "day"),
     (16, 59, "day"), (17, 0, "dusk"), (19, 59, "dusk"), (20, 0, "night")],
)
def test_daypart_boundaries(hour, minute, expected):
    assert panel_scene.daypart(at(THURSDAY, hour, minute)) == expected


def test_upcoming_appointment_brings_the_robot_counting_down():
    scene = choose_scene([plan(THURSDAY, 11, 45)], THURSDAY, at(THURSDAY, 9, 40))

    assert scene.host == "clockwork_robot"
    assert scene.costume == "appointment"
    assert scene.lines == ("上午 11:45 预约", "还有 2 小时")
    assert choose_scene([plan(THURSDAY, 11, 45)], THURSDAY, at(THURSDAY, 11, 20)).lines[1] == "还有 25 分钟"


def test_a_past_appointment_leaves_the_stage():
    scene = choose_scene([plan(THURSDAY, 11, 45)], THURSDAY, at(THURSDAY, 12, 30))

    assert scene.occasion != "appointment"
    assert scene.costume is None


def test_festival_brings_its_costume_greeting_and_the_next_plan():
    halloween = date(2026, 10, 31)
    events = [holiday(halloween, "Halloween"), plan(halloween, 15, 0, "Team sync")]

    scene = choose_scene(events, halloween, at(halloween, 10))

    assert (scene.host, scene.costume, scene.occasion) == ("moon_magnet", "halloween", "festival:halloween")
    assert scene.lines == ("万圣节快乐！", "下午 3:00 会议")


def test_chinese_festival_titles_are_recognised():
    day = date(2026, 9, 25)

    scene = choose_scene([holiday(day, "中秋节", "CN")], day, at(day, 19))

    assert scene.costume == "mid_autumn"
    assert scene.lines == ("中秋快乐！",)


def test_launch_day_brings_the_rocket_inventor():
    event = {"date": THURSDAY, "title": "Nintendo Direct", "label": "GAME", "starts_at": at(THURSDAY, 7)}

    scene = choose_scene([event], THURSDAY, at(THURSDAY, 6))

    assert (scene.host, scene.costume) == ("rocket_inventor", "launch")
    assert scene.lines == ("今天有发布会", "上午 7:00 开始")


def test_payday_is_announced():
    scene = choose_scene([{"date": THURSDAY, "title": "Pay Salary/401(k)", "label": "ME"}], THURSDAY,
                         at(THURSDAY, 13))

    assert scene.costume == "payday"
    assert scene.lines == ("今天发薪日！",)


def test_rain_casts_the_umbrella_glider_with_advice():
    scene = choose_scene([], THURSDAY, at(THURSDAY, 13), weather_slug="rain")

    assert (scene.host, scene.pose, scene.costume) == ("umbrella_glider", "sit", None)
    assert scene.lines[-1] == "下雨记得带伞"


def test_night_brings_the_moon_magnet_asleep():
    scene = choose_scene([], THURSDAY, at(THURSDAY, 22))

    assert (scene.host, scene.pose) == ("moon_magnet", "sleep")
    assert "晚安，明天见" in scene.lines


def test_ordinary_day_counts_down_to_the_next_notable_day():
    monday = date(2026, 10, 26)
    events = [holiday(date(2026, 10, 31), "Halloween")]

    assert choose_scene(events, monday, at(monday, 13)).lines[0] == "万圣节还有 5 天"
    tomorrow_plan = plan(monday + timedelta(days=1), 10, 50)
    assert choose_scene(events + [tomorrow_plan], monday, at(monday, 13)).lines[0] == "明天上午10:50有预约"


def test_quiet_days_say_where_the_week_stands():
    assert choose_scene([], date(2026, 10, 26), at(date(2026, 10, 26), 13)).lines == ("离周末还有 5 天",)
    assert choose_scene([], date(2026, 10, 23), at(date(2026, 10, 23), 13)).lines == ("周五啦，周末快到了",)
    saturday = choose_scene([], date(2026, 10, 24), at(date(2026, 10, 24), 13))
    assert saturday.host == "shield_skater"
    assert saturday.lines == ("周末愉快",)


def test_everyday_host_is_stable_within_a_daypart():
    first = choose_scene([], THURSDAY, at(THURSDAY, 10))
    later = choose_scene([], THURSDAY, at(THURSDAY, 15, 30))

    assert first.host == later.host
    assert first.host in panel_scene.EVERYDAY_HOSTS


def test_events_without_real_dates_are_ignored():
    events = [{"date": "2026-10-22", "title": "Halloween"}, None, {"title": "Payday"}]

    scene = choose_scene(events, THURSDAY, at(THURSDAY, 13))

    assert scene.occasion == "everyday"


def test_until_text_rounds_to_what_a_glance_needs():
    now = at(THURSDAY, 9)

    assert panel_scene.until_text(now + timedelta(seconds=30), now) == "马上开始"
    assert panel_scene.until_text(now + timedelta(minutes=59), now) == "还有 59 分钟"
    assert panel_scene.until_text(now + timedelta(minutes=90), now) == "还有 1.5 小时"
    assert panel_scene.until_text(now + timedelta(hours=11), now) == "今天晚些时候"
    assert panel_scene.days_text(2, "春节") == "后天就是春节"
    assert panel_scene.days_text(9, "春节") == "春节还有 9 天"


def test_an_eve_is_greeted_as_itself_and_the_countdown_is_to_the_festival():
    events = [holiday(date(2026, 12, 24), "Christmas Eve"), holiday(date(2026, 12, 25), "Christmas Day")]

    def first_line(day, rows=events):
        return choose_scene(rows, day, at(day, 13)).lines[0]

    assert first_line(date(2026, 12, 20)) == "圣诞节还有 5 天"
    assert first_line(date(2026, 12, 22)) == "圣诞节还有 3 天"
    assert first_line(date(2026, 12, 23)) == "后天就是圣诞节"
    eve = choose_scene(events, date(2026, 12, 24), at(date(2026, 12, 24), 13))
    assert (eve.lines, eve.costume, eve.occasion) == (("平安夜快乐！",), "christmas", "festival:christmas_eve")
    assert first_line(date(2026, 12, 25)) == "圣诞快乐！"

    spring = [holiday(date(2027, 2, 5), "除夕", "CN"), holiday(date(2027, 2, 6), "春节", "CN")]
    assert first_line(date(2027, 2, 2), spring) == "春节还有 4 天"
    assert first_line(date(2027, 2, 4), spring) == "后天就是春节"
    assert first_line(date(2027, 2, 5), spring) == first_line(date(2027, 2, 6), spring) == "过年好！"
    for title in ("Lunar New Year's Eve", "平安夜"):
        assert panel_scene.festival_of({"title": title})[0] in panel_scene.EVES
    assert panel_scene.EVES.keys() <= {row[0] for row in panel_scene.FESTIVALS}


def test_a_make_up_workday_or_a_moved_holiday_is_not_the_festival():
    workday = date(2027, 1, 31)
    make_up = {**holiday(workday, "补班（春节）", "CN"), "day_off": "work"}
    days_off = [{**holiday(date(2027, 2, day), "春节 休9天", "CN"), "day_off": "off", **({"festival_day": True} if day == 6 else {})}
                for day in range(5, 14)]
    events = [make_up, holiday(date(2027, 2, 5), "除夕", "CN"), *days_off]

    assert choose_scene(events, workday, at(workday, 13)).lines[0] == "春节还有 6 天"
    # Nothing to count down to within reach, rather than the workday.
    assert choose_scene(events, date(2027, 1, 20), at(date(2027, 1, 20), 13)).lines[0].startswith("离周末")
    assert choose_scene(events, date(2027, 2, 6), at(date(2027, 2, 6), 13)).lines[0] == "过年好！"

    moved = [holiday(date(2027, 12, 24), "Christmas Day (substitute)"), holiday(date(2027, 12, 25), "Christmas Day")]
    assert choose_scene(moved, date(2027, 12, 22), at(date(2027, 12, 22), 13)).lines[0] == "圣诞节还有 3 天"


def test_days_off_that_start_early_do_not_bring_the_festival_forward():
    days = [{**holiday(date(2027, 4, day), "清明节 休3天", "CN"), "day_off": "off", **({"festival_day": True} if day == 5 else {})}
            for day in (3, 4, 5)]
    thursday = date(2027, 4, 1)
    assert choose_scene(days, thursday, at(thursday, 13)).lines[0] == "清明节还有 4 天"
    # Nor is the first day off greeted as the festival: that waits for the day itself.
    assert choose_scene(days, date(2027, 4, 3), at(date(2027, 4, 3), 13)).lines[0] == "后天就是清明节"
    assert choose_scene(days, date(2027, 4, 5), at(date(2027, 4, 5), 13)).lines[0] == "清明安康"
    eve = date(2026, 2, 16)
    spring = [{**holiday(date(2026, 2, day), "春节 休9天", "CN"), "day_off": "off", **({"festival_day": True} if day == 17 else {})}
              for day in range(15, 24)] + [holiday(eve, "除夕", "CN")]
    lines = [choose_scene(spring, date(2026, 2, day), at(date(2026, 2, day), 13)).lines[0] for day in (15, 16, 17, 20)]
    assert lines == ["后天就是春节", "过年好！", "过年好！", "过年好！"]
    # A snapshot from before the festival's own day was kept still counts to the first one.
    old = [{key: value for key, value in day.items() if key != "festival_day"} for day in days]
    assert choose_scene(old, thursday, at(thursday, 13)).lines[0] == "后天就是清明节"
