"""Scheduled BART delays must retain their time window, affected stations and forecast status."""

import pytest

from plugins.bay_commute.bart_advisory import compact_delay
from plugins.bay_commute.command_render import Page, draw_bart_notes
from plugins.bay_commute.sources import parse_bart_advisories
from tests.test_bay_commute import BSA_DELAY


NOTICE = parse_bart_advisories(BSA_DELAY)[0]["text"]


@pytest.mark.parametrize(("notice", "expected"), [
    (NOTICE, "周日–周四 21时起 MLBR/SFO/DALY 预计延误30分"),
    ("Expect 15 minute delays starting at 12:30 AM on Friday through Sunday "
     "between West Oakland and MacArthur stations.", "周五–周日 00:30起 WOAK/MCAR 预计延误15分"),
    ("Expect 5-min delays starting at 12pm on Saturday for passengers travelling "
     "between Lake Merritt and 24th St. Mission stations due to maintenance.",
     "周六 12时起 LAKE/24TH 预计延误5分"),
    ("Expect 45-minute delays starting at 8:15 p.m. each night on Monday – Friday "
     "for riders traveling between Warm Springs/South Fremont, West Oakland and MacArthur stations.",
     "周一–周五 20:15起 WARM/WOAK/MCAR 预计延误45分"),
])
def test_forecast_fits_one_note_line(notice, expected):
    assert compact_delay(notice) == expected
    page = Page({})
    try:
        draw_bart_notes(page, [("延误 2", "crimson", [expected])], 410)
        assert dict(page.text_bounds)[expected][2] <= 784
    finally:
        page.image.close()


@pytest.mark.parametrize("notice", [
    "", "No delays reported.", "There is a 30-minute delay at SFO.",
    NOTICE.replace("30-minute", "up to 30-minute"),
    NOTICE.replace("9pm", "13pm"), NOTICE.replace("9pm", "8:66am"),
    NOTICE.replace("Sunday-Thursday", "Sunday and Thursday"),
    NOTICE.replace("Sunday-Thursday", "Sunday-Thursday except holidays"),
    NOTICE.replace("Daly City", "Unknown Station"),
    NOTICE.replace("Daly City", "Millbrae"),
    NOTICE.replace("Millbrae, SFO, and Daly City", "Millbrae"),
    NOTICE.replace("work.", "work until December 31."),
    NOTICE + " Transfer to a bus at San Bruno.",
])
def test_qualified_or_unrecognized_advisories_keep_the_original_text(notice):
    assert compact_delay(notice) is None
