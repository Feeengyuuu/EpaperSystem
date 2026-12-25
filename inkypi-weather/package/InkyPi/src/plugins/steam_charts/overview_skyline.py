"""The overview's skyline: Steam's last 48 hours, one building an hour, beside the page's title.

Each building stands as tall as that hour's average users online; the hours of the night are dark, so
the days read apart, the busiest hour is gold and the hour now green.
"""

from __future__ import annotations

from datetime import datetime

# The quietest hour's building still stands this share of the tallest one.
LOWEST_SHARE = 0.25
NIGHT_FROM, NIGHT_TO = 19, 6
TONES = {"day": {"day": (74, 144, 196), "night": (27, 45, 84)},
         "night": {"day": (102, 192, 244), "night": (62, 88, 150)}}


def draw_skyline(draw, box, hours, tz, colors, mode):
    """The skyline of ``hours`` ([hour's start in seconds, average, highest, lowest], oldest first),
    standing on the foot of ``box``; whether anything was drawn (nothing for under two hours)."""
    hours = [hour for hour in hours or [] if hour[1]]
    if len(hours) < 2:
        return False
    left, top, right, bottom = box
    tones = TONES["night" if mode == "night" else "day"]
    low, high = min(hour[1] for hour in hours), max(hour[1] for hour in hours)
    peak = max(range(len(hours)), key=lambda index: hours[index][2])
    marks = {peak: colors["gold"], len(hours) - 1: colors["up"]}
    width = (right - left) / len(hours)
    for index, (stamp, value, *_extremes) in enumerate(hours):
        share = LOWEST_SHARE + (1 - LOWEST_SHARE) * (value - low) / ((high - low) or 1)
        clock = datetime.fromtimestamp(stamp, tz).hour
        dark = clock >= NIGHT_FROM or clock < NIGHT_TO
        x = round(left + index * width)
        roof = round(bottom - (bottom - top) * share)
        draw.rectangle((x, roof, round(left + (index + 1) * width) - 2, bottom),
                       fill=marks.get(index) or tones["night" if dark else "day"])
    return True
