"""Labels, stickers and the tide water shared by the Bay Commute page (command_render)."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image
from utils.safe_image import ImageLimits, safe_open_image

from .sources import PACIFIC, parse_time


DIRECTIONS = {"North": "北向", "South": "南向", "East": "东向", "West": "西向",
              "North / South": "南北双向", "East / West": "东西双向"}
KINDS = {"Full": "全部封闭", "One-Way Traffic": "单向交替通行", "Alternating Lanes": "交替封道",
         "Lane": "车道封闭", "Shoulder": "路肩封闭", "Moving": "移动施工"}
FACILITIES = {"On Ramp": "入口匝道", "Off Ramp": "出口匝道", "Connector": "连接匝道",
              "Ramp": "匝道", "Mainline": "主线", "Conventional Hwy": "道路"}
ASSETS = Path(__file__).with_name("assets")


def source_label(source, now):
    if source["state"] == "unavailable":
        return "暂不可用"
    fetched = parse_time(source.get("fetched_at"))
    stamp = fetched.astimezone(PACIFIC).strftime("%m/%d %H:%M") if fetched else "未知"
    prefix = "过期缓存 " if source["state"] == "stale_cache" else "更新 "
    return prefix + stamp


_STICKER_LIMITS = ImageLimits(max_bytes=256 * 1024, max_width=256, max_height=256, max_pixels=256 * 256)


def paste_sticker(canvas, name, centre, height):
    """Paste assets/sticker_<name>.png centred on ``centre`` at ``height``; returns its box or None."""
    path = ASSETS / f"sticker_{name}.png"
    if not path.is_file():
        return None
    with safe_open_image(path, limits=_STICKER_LIMITS) as source:
        with source.convert("RGBA") as rgba:
            art = rgba.resize((max(1, round(rgba.width * height / rgba.height)), height), Image.Resampling.LANCZOS)
    left, top = round(centre[0] - art.width / 2), round(centre[1] - art.height / 2)
    canvas.image.paste(art, (left, top), art)
    box = (left, top, left + art.width, top + art.height)
    art.close()
    return box


# The water under the tide curve, as tide apps draw it: layers that deepen in colour and follow
# the surface down (shares of the depth below it), a foam line under the surface and two
# dashed white wave lines rippling through the water.
WATER_LAYERS = ((0.34, "water_mid"), (0.68, "water_deep"))
WAVE_LINES = (0.2, 0.52)


def draw_water(canvas, points, bottom):
    floor = [(points[0][0], bottom), *points, (points[-1][0], bottom)]
    canvas.draw.polygon(floor, fill=canvas.palette["chart"])
    for share, colour in WATER_LAYERS:
        layer = [(x, y + (bottom - y) * share) for x, y in points]
        canvas.draw.polygon([(points[0][0], bottom), *layer, (points[-1][0], bottom)], fill=canvas.palette[colour])
    canvas.draw.line([(x, y + 3) for x, y in points], fill=canvas.palette["foam"], width=2)
    for share in WAVE_LINES:
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            steps = max(1, int(x1 - x0))
            for step in range(steps):
                x = x0 + (x1 - x0) * step / steps
                surface = y0 + (y1 - y0) * step / steps
                # Dashes of 6 px with 4 px gaps, each with a gentle ripple.
                if int(x) % 10 >= 6:
                    continue
                y = surface + (bottom - surface) * share + 1.6 * math.sin(x / 3.2)
                if y < bottom - 2:
                    canvas.draw.point((x, y), fill=canvas.palette["foam"])


def tide_now(rows, now):
    """(height now, rising) from the day's curve by linear interpolation; None outside it."""
    stamps = [(parse_time(row["time"]), row["height"]) for row in rows]
    for (start, low), (end, high) in zip(stamps, stamps[1:]):
        if start <= now <= end:
            share = (now - start).total_seconds() / max(1.0, (end - start).total_seconds())
            return low + (high - low) * share, high >= low
    return None


def render_page(dimensions, payload, settings, now):
    from .command_render import render_page as command_page

    return command_page(dimensions, payload, settings, now)
