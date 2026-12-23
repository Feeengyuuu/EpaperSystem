"""Offline Bay Area hazard map: the coast, the alerts' areas, the week's quakes and home.

The layered raster in assets/ is a one-time USGS public-domain export (see the JSON
manifests); the NWS alert zones and named fault traces beside it are one-time exports
too (tools/build_bay_alerts_overlays.py). Rendering never contacts a map service; markers
sit on their true coordinates.

The map says a few things and leaves the rest to the cards: flat land and water, one alert at
a spot (the most severe), the quakes as dots with only the strong ones named, and the larger
towns. Nothing is hatched over the land and no box of figures stands on it.
"""

from __future__ import annotations

import json
import math
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter

from utils.flat_icons import draw_icon
from utils.safe_image import ImageLimits, safe_open_image

from .sources import BAY_COUNTIES, distance_km, parse_time


ASSETS = Path(__file__).resolve().parent / "assets"
BAY_MAP = "bay-alerts-map"
CA_MAP = "california-map"
ZONES = "bay-alerts-zones"
FAULTS = "bay-alerts-faults"
_OVERLAY_BYTES = 256 * 1024
# The page shows the raster from this row down, at MAP_SIZE: the hills around Vallejo make
# room for the strip of figures under the map.
MAP_TOP = 22
MAP_SIZE = (440, 362)
# NWS county zone of each Bay county ("Alameda" -> "CAC001"), for alerts that name no zone.
COUNTY_ZONES = {name: "CAC" + code[3:] for code, name in BAY_COUNTIES.items()}
# Shore hazards mark only the shore itself, as a solid line this many pixels wide on land.
COASTAL_WORDS = ("coastal", "surf", "beach", "rip current", "tsunami", "sneaker wave")
SHORE_BAND = 4
# A land alert's area is a sparse, even dot screen (one pixel in LAND_DOT_STEP each way) in a
# solid outline: it reads as a tint on the panel and leaves the names on it clear.
LAND_DOT_STEP = 8
# An alert whose own part of the map is smaller than this many pixels carries no tag.
TAG_AREA_MIN = 60
NEAR_FAULT_KM = 8
# Quakes from here up are named on the map; the smaller ones are dots.
SHOCK_MAGNITUDE = 3.0
# Quakes this near the headline one are its swarm: its callout counts them, no chip names them.
SWARM_KM = 10
EDGE_GROUP_PX = 40
EDGE_MARKERS_MAX = 2
# The headline quake beyond the map gets a larger edge arrow than the others (px from its centre).
FOCUS_ARROW_SIZE, EDGE_ARROW_SIZE = 10, 7
_RADIUS = 6378137.0
_LIMITS = ImageLimits(max_bytes=512 * 1024, max_width=1024, max_height=1024, max_pixels=1024 * 1024)
# Place labels in priority order: (name, lat, lon, font size). The largest are always named;
# the others are skipped when they would touch a marker or an earlier label.
CITIES = (
    ("旧金山", 37.7749, -122.4194, 15), ("奥克兰", 37.8044, -122.2712, 15), ("圣何塞", 37.3382, -121.8863, 15),
    ("弗里蒙特", 37.5485, -121.9886, 12), ("帕洛阿尔托", 37.4419, -122.1430, 12), ("半月湾", 37.4636, -122.4286, 12),
    ("圣拉斐尔", 37.9735, -122.5311, 12), ("核桃溪", 37.9101, -122.0652, 12), ("利弗莫尔", 37.6819, -121.7680, 12),
    ("圣马特奥", 37.5630, -122.3255, 12), ("海沃德", 37.6688, -122.0808, 12),
    ("康科德", 37.9780, -122.0311, 12),
)
# Bridge decks as [(lat, lon), ...]; each was checked to span water on the map. They are drawn
# as thin lines that make the Bay recognisable, without names.
BRIDGES = (
    ("金门大桥", ((37.8100, -122.4775), (37.8330, -122.4800))),
    ("海湾大桥", ((37.7885, -122.3885), (37.8095, -122.3640), (37.8255, -122.3050))),
    ("里士满大桥", ((37.9500, -122.5000), (37.9280, -122.3900))),
    ("圣马特奥大桥", ((37.5720, -122.2800), (37.6250, -122.1100))),
    ("邓巴顿大桥", ((37.4985, -122.1180), (37.5130, -122.0560))),
)
# The three faults the Bay talks about, as dotted traces.
MAP_FAULTS = ("圣安德烈亚斯断层", "海沃德断层", "卡拉韦拉斯断层")
# Label colours on the solid crimson and yellow grounds, the same in both themes.
WHITE, DARK = (255, 255, 255), (20, 20, 20)
# A magnitude chip on the map, this tall.
CHIP_HEIGHT = 17


@lru_cache(maxsize=8)
def read_manifest(name):
    """A map's manifest from assets/, read once: the files ship with the code and do not change.
    Callers share the result and must not change it."""
    path = ASSETS / f"{name}.json"
    if path.stat().st_size > 8192:
        raise ValueError("map manifest exceeds its size bound")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    bounds = manifest.get("mercator_bounds", {})
    if (manifest.get("schema") != 1 or manifest.get("projection") != "EPSG:3857"
            or any(not isinstance(bounds.get(key), (int, float)) or not math.isfinite(bounds[key])
                   for key in ("xmin", "ymin", "xmax", "ymax"))
            or bounds["xmin"] >= bounds["xmax"] or bounds["ymin"] >= bounds["ymax"]):
        raise ValueError("map manifest has invalid projected bounds")
    return manifest


@lru_cache(maxsize=4)
def read_overlay(name):
    """A bounded JSON overlay (alert zones or fault traces) from assets/, read once: the files
    ship with the code and do not change. Callers share the result and must not change it."""
    path = ASSETS / f"{name}.json"
    if path.stat().st_size > _OVERLAY_BYTES:
        raise ValueError("map overlay exceeds its size bound")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("map overlay has an unknown schema")
    return data


def project(lat, lon, manifest, size, *, clip=True):
    """Pixel for a coordinate on this map, or None when missing or (with clip) outside it."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon) and -85 < lat < 85 and -180 <= lon <= 180):
        return None
    bounds = manifest["mercator_bounds"]
    x = _RADIUS * math.radians(lon)
    y = _RADIUS * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    if clip and not (bounds["xmin"] <= x <= bounds["xmax"] and bounds["ymin"] <= y <= bounds["ymax"]):
        return None
    return ((x - bounds["xmin"]) / (bounds["xmax"] - bounds["xmin"]) * size[0],
            (bounds["ymax"] - y) / (bounds["ymax"] - bounds["ymin"]) * size[1])


def _layers(name, manifest):
    with safe_open_image(ASSETS / f"{name}.png", limits=_LIMITS) as source:
        if list(source.size) != manifest["image_size"]:
            raise ValueError("map raster does not match its manifest")
        return source.convert("RGB").split()


def _overlaps(first, second):
    return first[0] < second[2] and first[2] > second[0] and first[1] < second[3] and first[3] > second[1]


def quake_age_class(quake, now):
    stamp = parse_time(quake.get("time"))
    if stamp is None:
        return "old"
    age = now - stamp
    return "day" if age <= timedelta(hours=24) else "recent" if age <= timedelta(days=3) else "old"


def _free_box(width, height, corners, occupied, frame):
    """The first box of this size, by its top-left corner in `corners`, inside `frame` and clear of `occupied`."""
    for x, y in corners:
        box = (x, y, x + width, y + height)
        if (box[0] >= frame[0] and box[1] >= frame[1] and box[2] <= frame[2] and box[3] <= frame[3]
                and not any(_overlaps(box, other) for other in occupied)):
            return box
    return None


def _around(x, y, width, height, gaps):
    """Top-left corners that put a box beside the point (x, y), nearest first."""
    corners = []
    for gap in gaps:
        corners += [(x + gap, y - height / 2), (x - gap - width, y - height / 2), (x + gap, y - gap - height),
                    (x - gap - width, y - gap - height), (x + gap, y + gap), (x - gap - width, y + gap),
                    (x - width / 2, y - gap - height), (x - width / 2, y + gap)]
    return corners


def _leader(draw, point, box, colour, gap=0):
    """A short line from a marker's rim (`gap` from its centre) to the nearest edge of its label box."""
    x = min(max(point[0], box[0]), box[2])
    y = min(max(point[1], box[1]), box[3])
    length = math.hypot(x - point[0], y - point[1])
    if length > gap + 4:
        start = (point[0] + (x - point[0]) * gap / length, point[1] + (y - point[1]) * gap / length)
        draw.line((start[0], start[1], x, y), fill=colour, width=1)


def quake_chip_colors(age, palette):
    """Fill and label colour of a quake's magnitude chip: the same on the map and in the quake list."""
    if age == "day":
        return palette["alert_fill"], WHITE
    if age == "recent":
        # Yellow stays a light ground in both themes, so its label is always dark.
        return palette["quake_recent"], DARK
    return palette["panel"], palette["ink"]


def tone_fill(tone, palette):
    """The ground a label stands on in a severity's colour: a deep crimson and a deep cobalt in both
    themes, which the panel shows nearly solid, so the label on them reads."""
    return palette[f"{tone}_fill"] if tone in ("alert", "minor") else palette[tone]


def tone_ink(tone, palette):
    """Label colour on a severity's ground: white on crimson and cobalt, dark on yellow, else the
    badge ink."""
    return WHITE if tone in ("alert", "minor") else DARK if tone == "moderate" else palette["badge_ink"]


def alert_tag_size(font):
    return round(28 + font.getlength("0")), 20


def draw_alert_tag(draw, palette, font, xy, number, kind, tone):
    """The alert's tag: its hazard icon and number on the severity colour. The card row and the
    alert's area on the map carry the same tag."""
    width, height = alert_tag_size(font)
    x, y = xy
    fill, ink = tone_fill(tone, palette), tone_ink(tone, palette)
    draw.rounded_rectangle((x, y, x + width, y + height), radius=5, fill=fill)
    draw_icon(draw, kind, (x + 4, y + 3), 14, ink, fill)
    draw.text((x + width - 6, y + height / 2), str(number), font=font, fill=ink, anchor="rm")
    return (x, y, x + width, y + height)


def _alert_mask(alert, zones, manifest, size):
    """Where an alert applies: its own polygon, else its NWS zones, else its whole counties."""
    if alert.get("polygon"):
        shapes = [[alert["polygon"]]]
    else:
        ids = [zone for zone in alert.get("zones") or [] if zone in zones]
        if not ids:
            ids = [COUNTY_ZONES[name] for name in alert.get("counties") or [] if COUNTY_ZONES.get(name) in zones]
        shapes = [polygon for zone in ids for polygon in zones[zone]["polygons"]]
    mask = Image.new("L", size, 0)
    for polygon in shapes:
        rings = [[project(lat, lon, manifest, size, clip=False) for lon, lat in ring] for ring in polygon]
        rings = [ring for ring in rings if len(ring) >= 3 and None not in ring]
        if not rings:
            continue
        # A ring with holes is drawn on its own, so a hole never erases another zone.
        layer = mask if len(rings) == 1 else Image.new("L", size, 0)
        layer_draw = ImageDraw.Draw(layer)
        for index, ring in enumerate(rings):
            layer_draw.polygon(ring, fill=0 if index else 255)
        if layer is not mask:
            mask = ImageChops.lighter(mask, layer)
    return mask


def is_coastal(alert):
    text = str(alert.get("event") or "").lower()
    return any(word in text for word in COASTAL_WORDS)


def _tag_spot(mask, width, height, occupied, frame):
    """A tag box on the alert's area: the solid part nearest its middle that is clear of markers."""
    small = mask.resize((mask.width // 4, mask.height // 4), Image.Resampling.BOX)
    pixels = small.load()
    for level in (250, 128, 1):
        cells = [(x * 4 + 2, y * 4 + 2) for y in range(small.height) for x in range(small.width)
                 if pixels[x, y] >= level]
        if not cells:
            continue
        middle_x = sum(x for x, _ in cells) / len(cells)
        middle_y = sum(y for _, y in cells) / len(cells)
        cells.sort(key=lambda cell: (cell[0] - middle_x) ** 2 + (cell[1] - middle_y) ** 2)
        box = _free_box(width, height, [(x - width / 2, y - height / 2) for x, y in cells[:400]], occupied, frame)
        if box:
            return box
    return None


def nearest_fault(lat, lon, max_km=NEAR_FAULT_KM):
    """(name, km) of the nearest named active fault within `max_km` of the point, else None."""
    try:
        data = read_overlay(FAULTS)
        west, south = data["origin_wgs84"]
        cell = float(data["cell_degrees"])
        faults = data["faults"]
        lat, lon = float(lat), float(lon)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    scale = math.cos(math.radians(lat))
    best = None
    for fault in faults:
        cells = fault.get("cells") or []
        for index in range(0, len(cells) - 1, 2):
            dx = (west + cells[index] * cell - lon) * scale
            dy = south + cells[index + 1] * cell - lat
            distance = dx * dx + dy * dy
            if best is None or distance < best[0]:
                best = (distance, fault.get("name"))
    if best is None:
        return None
    km = math.sqrt(best[0]) * 111.2
    return (best[1], km) if best[1] and km <= max_km else None


def _edge_groups(quakes, manifest, size, rank):
    """Quakes beyond the map, bundled by where their arrow meets the frame (most important first).

    `rank(quake)` orders them; None leaves a quake out.
    """
    centre_x, centre_y = size[0] / 2, size[1] / 2
    left, top, right, bottom = 12, 12, size[0] - 12, size[1] - 12
    candidates = []
    for quake in quakes:
        order = rank(quake)
        if order is None or project(quake.get("lat"), quake.get("lon"), manifest, size) is not None:
            continue
        point = project(quake.get("lat"), quake.get("lon"), manifest, size, clip=False)
        if point is None:
            continue
        dx, dy = point[0] - centre_x, point[1] - centre_y
        scale = min(bound / delta for bound, delta in ((right - centre_x, dx), (left - centre_x, dx),
                                                       (bottom - centre_y, dy), (top - centre_y, dy))
                    if delta and bound / delta > 0)
        length = math.hypot(dx, dy)
        x, y = centre_x + dx * scale, centre_y + dy * scale
        side = ("right" if abs(x - right) < 0.5 else "left" if abs(x - left) < 0.5
                else "bottom" if abs(y - bottom) < 0.5 else "top")
        candidates.append((order, quake, (x, y), (dx / length, dy / length), side))
    candidates.sort(key=lambda item: item[0])
    groups = []
    for _order, quake, edge, direction, side in candidates:
        group = next((group for group in groups if math.dist(group["edge"], edge) <= EDGE_GROUP_PX), None)
        if group:
            group["quakes"].append(quake)
        else:
            groups.append({"quake": quake, "edge": edge, "direction": direction, "side": side, "quakes": [quake]})
    return groups[:EDGE_MARKERS_MAX]


def _edge_corners(edge, side, width, height):
    """Top-left corners for an edge arrow's label: beside the arrow along the frame, else just inside it."""
    x, y = edge
    if side in ("top", "bottom"):
        row = y - height / 2
        inside = y - 10 - height if side == "bottom" else y + 10
        corners = [(x - 10 - width, row), (x + 10, row), (x - width / 2, inside), (x - width - 2, inside),
                   (x + 2, inside)]
        # Then further along the frame, then stacked inward from it.
        corners += [corner for step in range(1, 9) for corner in ((x - 10 - width - step * 12, row),
                                                                  (x + 10 + step * 12, row))]
        lift = -(height + 4) if side == "bottom" else height + 4
        return corners + [corner for step in range(1, 5) for corner in ((x - 10 - width, row + step * lift),
                                                                        (x + 10, row + step * lift))]
    column = x - 10 - width if side == "right" else x + 10
    inside = x + 8 - width if side == "right" else x - 8
    corners = [(column, y - height / 2), (column, y + 10), (column, y - 10 - height), (inside, y + 10),
               (inside, y - 10 - height)]
    return corners + [corner for step in range(1, 11) for corner in ((column, y - height / 2 - step * 12),
                                                                     (column, y - height / 2 + step * 12))]


def _draw_arrow(draw, palette, edge, direction, fill, reach=EDGE_ARROW_SIZE):
    (x, y), (ux, uy) = edge, direction
    tip, back = (x + ux * reach, y + uy * reach), (x - ux * reach, y - uy * reach)
    draw.polygon([tip, (back[0] - uy * reach, back[1] + ux * reach), (back[0] + uy * reach, back[1] - ux * reach)],
                 fill=fill, outline=palette["ink"], width=2 if reach > EDGE_ARROW_SIZE else 1)
    return (x - reach - 2, y - reach - 2, x + reach + 2, y + reach + 2)


def _draw_distance(draw, palette, fonts, home, point, quake):
    """The headline quake's distance from home ("79 km") in a small ink-ringed label at the middle
    of the line between them; its box, or None when the line is too short to carry it."""
    distance = quake.get("distance_km") if quake else None
    if distance is None or math.dist(home, point) < 60:
        return None
    text = f"{float(distance):.0f} km"
    font = fonts(13)
    width, height = draw.textlength(text, font=font) + 12, 20
    x, y = (home[0] + point[0]) / 2, (home[1] + point[1]) / 2
    box = (round(x - width / 2), round(y - height / 2), round(x + width / 2), round(y + height / 2))
    draw.rounded_rectangle(box, radius=4, fill=palette["paper"], outline=palette["ink"], width=1)
    draw.text((x, y), text, font=font, fill=palette["ink"], anchor="mm")
    return box


def _chip_width(draw, font, quake):
    return draw.textlength(f"M{float(quake.get('mag', 0)):.1f}", font=font) + 8


def _draw_chip(draw, palette, font, xy, quake, now):
    """A quake's magnitude chip, coloured by its age like the list's."""
    fill, ink = quake_chip_colors(quake_age_class(quake, now), palette)
    width = _chip_width(draw, font, quake)
    x, y = xy
    draw.rounded_rectangle((x, y, x + width, y + CHIP_HEIGHT), radius=3, fill=fill, outline=palette["ink"])
    draw.text((x + width / 2, y + CHIP_HEIGHT / 2), f"M{float(quake.get('mag', 0)):.1f}", font=font, fill=ink, anchor="mm")
    return (x, y, x + width, y + CHIP_HEIGHT)


def draw_bolt(draw, centre, size, fill, halo):
    """A solid lightning bolt ``size`` (width, height) about ``centre``, edged in ``halo``."""
    (x, y), (width, height) = centre, size
    points = [(x + (u - 0.5) * width, y + (v - 0.5) * height) for u, v in (
        (0.64, 0.0), (0.06, 0.57), (0.45, 0.57), (0.32, 1.0), (0.94, 0.4), (0.55, 0.4))]
    draw.polygon(points, fill=halo, outline=halo, width=3)
    draw.polygon(points, fill=fill)


def outage_bolt_size(customers):
    return next(size for floor, size in OUTAGE_BOLTS if customers >= floor)


def _dashed(draw, start, end, colour, dash=5, gap=3, width=2):
    length = math.dist(start, end)
    if not length:
        return
    position = 0.0
    while position < length:
        first, last = position / length, min(1.0, (position + dash) / length)
        draw.line((start[0] + (end[0] - start[0]) * first, start[1] + (end[1] - start[1]) * first,
                   start[0] + (end[0] - start[0]) * last, start[1] + (end[1] - start[1]) * last),
                  fill=colour, width=width)
        position += dash + gap


def bay_view():
    """(manifest, water mask) of the part of the Bay raster the page shows: MAP_SIZE pixels from
    row MAP_TOP down, with the manifest's bounds cut to match."""
    manifest = read_manifest(BAY_MAP)
    width, height = manifest["image_size"]
    if width != MAP_SIZE[0] or MAP_TOP + MAP_SIZE[1] > height:
        raise ValueError("Bay Alerts map is drawn at its exported scale only")
    water, _faults, _shade = _layers(BAY_MAP, manifest)
    bounds = manifest["mercator_bounds"]
    row = (bounds["ymax"] - bounds["ymin"]) / height
    cut = {**bounds, "ymax": bounds["ymax"] - MAP_TOP * row,
           "ymin": bounds["ymax"] - (MAP_TOP + MAP_SIZE[1]) * row}
    return ({**manifest, "mercator_bounds": cut, "image_size": list(MAP_SIZE)},
            water.crop((0, MAP_TOP, width, MAP_TOP + MAP_SIZE[1])))


def quake_radius(magnitude):
    """A quake's dot: 2.5 px up to M2, then growing to 9 px at M4 and beyond."""
    return min(12.0, 2.5 + max(0.0, float(magnitude) - 2.0) * 3.25)


def _draw_faults(draw, palette, manifest, size):
    """The named faults as thin dotted traces: context for the quakes, in a colour of their own."""
    try:
        data = read_overlay(FAULTS)
        west, south = data["origin_wgs84"]
        cell = float(data["cell_degrees"])
        faults = [fault for fault in data["faults"] if fault.get("name") in MAP_FAULTS]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    drawn = 0
    for fault in faults:
        cells = fault.get("cells") or []
        points = []
        for index in range(0, len(cells) - 1, 2):
            point = project(south + cells[index + 1] * cell, west + cells[index] * cell, manifest, size)
            # The cells run dense: a dot every 6 px reads as a trace, all of them as a smear.
            if point is not None and all(math.dist(point, other) >= 6 for other in points):
                points.append(point)
        for x, y in points:
            draw.rectangle((round(x), round(y), round(x) + 1, round(y) + 1), fill=palette["fault"])
        drawn += bool(points)
    return drawn


def alert_areas(alerts, water, manifest, size):
    """[(alert, mask, coastal)] for the alerts that show on the map, in the order given (most
    severe first). A spot belongs to the first alert that covers it, so areas never cross: the
    shore for the shore's hazards, the land for the others."""
    try:
        zones = read_overlay(ZONES)["zones"]
    except (OSError, ValueError, KeyError, TypeError):
        zones = {}
    land = ImageChops.invert(water)
    shore = ImageChops.multiply(water.filter(ImageFilter.MaxFilter(SHORE_BAND * 2 + 1)), land)
    free = {True: shore, False: land}
    areas = []
    for alert in alerts:
        coastal = is_coastal(alert)
        area = Image.new("L", size, 0)
        for part in alert.get("parts") or (alert,):
            area = ImageChops.lighter(area, _alert_mask(part, zones, manifest, size))
        own = ImageChops.multiply(area, free[coastal])
        if own.getbbox() is None:
            continue
        free[coastal] = ImageChops.subtract(free[coastal], own)
        areas.append((alert, own, coastal))
    return areas


def _dot_screen(size):
    """Single pixels on a staggered grid, LAND_DOT_STEP apart."""
    screen = Image.new("L", size, 0)
    pixels = screen.load()
    for row, y in enumerate(range(0, size[1], LAND_DOT_STEP // 2)):
        for x in range((row % 2) * (LAND_DOT_STEP // 2), size[0], LAND_DOT_STEP):
            pixels[x, y] = 255
    return screen


def _draw_alert_areas(image, palette, areas, water, size):
    """The land alerts as a light dot screen in an outline, then the shore's as a solid line."""
    screen = _dot_screen(size)
    coast = water.filter(ImageFilter.MaxFilter(5))
    for alert, mask, coastal in areas:
        if coastal:
            continue
        colour = palette[alert.get("tone") or "alert"]
        # A yellow of the panel's own for the dots: a mixed one comes out as specks of red, which
        # would pass for quakes.
        image.paste(palette["moderate_dot"] if alert.get("tone") == "moderate" else colour,
                    mask=ImageChops.multiply(mask, screen))
        # Its edge on land; along the shore the coastline already draws it.
        edge = ImageChops.subtract(mask, mask.filter(ImageFilter.MinFilter(3)))
        image.paste(colour, mask=ImageChops.subtract(edge, coast))
    for alert, mask, coastal in areas:
        if coastal:
            image.paste(palette[alert.get("tone") or "alert"], mask=mask)


def _callout_size(draw, fonts, quake, focus):
    head = draw.textlength(f"M{float(quake.get('mag', 0)):.1f}", font=fonts(20))
    width = max([head + 6 + draw.textlength(focus["title"], font=fonts(12))] +
                [draw.textlength(line, font=fonts(12, index == 0)) for index, line in enumerate(focus["lines"])])
    return round(width + 18), 32 + 16 * len(focus["lines"])


def _draw_callout(draw, palette, fonts, box, quake, focus):
    """The headline quake's box: its magnitude, where, when. Ink on the page's paper in a frame of
    its colour, so every line reads on the panel."""
    draw.rounded_rectangle(box, radius=6, fill=palette["paper"], outline=palette[focus.get("tone") or "ink"], width=2)
    x, y = box[0] + 9, box[1]
    head = f"M{float(quake.get('mag', 0)):.1f}"
    draw.text((x, y + 16), head, font=fonts(20), fill=palette["ink"], anchor="lm")
    draw.text((x + draw.textlength(head, font=fonts(20)) + 6, y + 18), focus["title"], font=fonts(12),
              fill=palette["ink"], anchor="lm")
    for index, line in enumerate(focus["lines"]):
        draw.text((x, y + 37 + 16 * index), line, font=fonts(12, index == 0), fill=palette["ink"], anchor="lm")


def _callout_box(point, radius, width, height, occupied, towns, water, frame):
    """Where the headline quake's callout goes: off every mark, then near the quake and off the
    water, whose outline makes the map recognisable, and off the smaller ``towns``."""
    left, top, right, bottom = frame
    best = None
    for y in range(top, bottom - height + 1, 6):
        for x in range(left, right - width + 1, 6):
            box = (x, y, x + width, y + height)
            gap = math.hypot(max(x - point[0], 0, point[0] - box[2]), max(y - point[1], 0, point[1] - box[3]))
            if gap < radius + 8:
                continue
            wet = water.crop(box).histogram()[255] / (width * height)
            hidden = sum(_overlaps(box, town) for town in towns)
            score = (sum(_overlaps(box, other) for other in occupied), gap + 200 * wet + 15 * hidden)
            if best is None or score < best[0]:
                best = (score, box)
    return best[1] if best else None


# A power outage's bolt on the map: (width, height) from this many customers up, largest first.
# Smaller outages are left to the strip's total unless they are near home; from
# OUTAGE_LABEL_CUSTOMERS one carries its size beside it (at most OUTAGE_LABELS of them).
OUTAGE_BOLTS = ((1000, (13, 21)), (100, (10, 16)), (0, (8, 13)))
OUTAGE_SHOWN_CUSTOMERS = 100
OUTAGE_NEAR_KM = 10
OUTAGE_LABEL_CUSTOMERS = 1000
OUTAGE_LABELS = 4


def _draw_outages(draw, palette, manifest, size, points, occupied):
    """The sizeable or nearby power outages inside the map as ink bolts, the small ones first so a
    large one is never hidden. Returns (point, customers, reach) of the drawn ones, largest first."""
    drawn = []
    for outage in sorted(points, key=lambda item: item.get("customers", 0)):
        customers = int(outage.get("customers", 0))
        if customers < OUTAGE_SHOWN_CUSTOMERS and outage.get("distance_km", OUTAGE_NEAR_KM + 1) > OUTAGE_NEAR_KM:
            continue
        point = project(outage.get("lat"), outage.get("lon"), manifest, size)
        if point is None:
            continue
        width, height = outage_bolt_size(customers)
        draw_bolt(draw, point, (width, height), palette["ink"], palette["paper"])
        occupied.append((point[0] - width / 2 - 1, point[1] - height / 2 - 1,
                         point[0] + width / 2 + 1, point[1] + height / 2 + 1))
        drawn.append((point, customers, height / 2))
    return drawn[::-1]


def _draw_fires(draw, palette, manifest, size, fires, hotspots, occupied):
    """FIRMS hotspots as small flames and CAL FIRE incidents inside the map as ringed fire icons;
    returns how many of each landed on the map."""
    shown = {"hotspots": 0, "incidents": 0}
    for spot in hotspots:
        point = project(spot.get("lat"), spot.get("lon"), manifest, size)
        if point is None:
            continue
        x, y = point
        draw_icon(draw, "fire", (x - 5, y - 5), 10, palette["moderate"], palette["paper"])
        occupied.append((x - 5, y - 5, x + 5, y + 5))
        shown["hotspots"] += 1
    for fire in fires:
        point = project(fire.get("lat"), fire.get("lon"), manifest, size)
        if point is None:
            continue
        x, y = point
        draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill=palette["paper"], outline=palette["alert"], width=2)
        draw_icon(draw, "fire", (x - 8, y - 8), 16, palette["alert"], palette["paper"])
        occupied.append((x - 12, y - 12, x + 12, y + 12))
        shown["incidents"] += 1
    return shown


LEGEND_ROW = 17


def _legend_rows(quakes, now, has_faults, hotspots):
    ages = {quake_age_class(quake, now) for quake in quakes}
    rows = [(kind, label) for kind, label in (("day", "24 小时内"), ("recent", "3 天内"), ("old", "7 天内"))
            if kind in ages]
    if rows:
        rows.insert(0, ("title", "地震"))
    if hotspots:
        rows.append(("hotspot", "卫星热点"))
    if has_faults:
        rows.append(("fault", "断层"))
    return rows


def _draw_legend(draw, palette, fonts, manifest, size, latitude, rows):
    """What the marks mean, on the open ocean off the Peninsula, over a 10 km scale. Only marks the
    map carries are listed. Returns the box it takes."""
    left, bottom = 9, size[1] - 10
    bounds = manifest["mercator_bounds"]
    metres = (bounds["xmax"] - bounds["xmin"]) / size[0] * math.cos(math.radians(latitude))
    length = 10000 / metres
    ink, water = palette["ink"], palette["water"]
    draw.line((left, bottom, left + length, bottom), fill=ink, width=2)
    for x in (left, left + length):
        draw.line((x, bottom - 4, x, bottom), fill=ink, width=2)
    font = fonts(12)
    draw.text((left + length + 5, bottom + 1), "10 km", font=font, fill=ink, anchor="ls",
              stroke_width=2, stroke_fill=water)
    top = bottom - 14 - LEGEND_ROW * len(rows)
    y = top + LEGEND_ROW / 2
    for kind, label in rows:
        if kind == "title":
            draw.text((left, y), label, font=font, fill=ink, anchor="lm", stroke_width=2, stroke_fill=water)
            y += LEGEND_ROW
            continue
        if kind == "hotspot":
            draw_icon(draw, "fire", (left - 1, y - 6), 12, palette["moderate"], water)
        elif kind == "fault":
            for x in (left, left + 5, left + 10):
                draw.rectangle((x, y - 1, x + 1, y), fill=palette["fault"])
        else:
            _quake_dot(draw, palette, (left + 5, y), 4.5 if kind != "old" else 3, kind)
        draw.text((left + 17, y), label, font=font, fill=ink, anchor="lm", stroke_width=2, stroke_fill=water)
        y += LEGEND_ROW
    return (0, top - 3, 86, size[1])


def _quake_dot(draw, palette, centre, radius, age):
    """A quake: solid in its age's colour, a small ring once it is older than three days."""
    x, y = centre
    box = (x - radius, y - radius, x + radius, y + radius)
    if age == "old":
        draw.ellipse(box, fill=palette["paper"], outline=palette["ink"], width=1)
    else:
        draw.ellipse(box, fill=palette["quake_day" if age == "day" else "quake_recent"],
                     outline=palette["paper"], width=1)


def render_bay_map(palette, fonts, *, quakes, alerts, home, home_label, now, focus=None, fires=(), hotspots=(),
                   outages=()):
    """The Bay map (MAP_SIZE) with the page's live data drawn on it.

    `alerts` are the card's rows, most severe first, with their "number" and "tone"; a row that
    gathers several notices carries them as "parts". Numbered ones get the card's tag on their area.
    `focus` ({"id", "title", "lines", "tone"}) is the quake the callout explains.
    `fires` (CAL FIRE incidents), `hotspots` (FIRMS detections) and `outages` (PG&E's points) mark
    the map where they fall.
    """
    size = MAP_SIZE
    manifest, water = bay_view()
    image = Image.new("RGB", size, palette["paper"])
    image.paste(palette["water"], mask=water)
    areas = alert_areas(alerts, water, manifest, size)
    _draw_alert_areas(image, palette, areas, water, size)
    image.paste(palette["water_line"], mask=ImageChops.subtract(water, water.filter(ImageFilter.MinFilter(3))))
    draw = ImageDraw.Draw(image)
    frame = (4, 4, size[0] - 4, size[1] - 4)
    faults = _draw_faults(draw, palette, manifest, size)
    for _name, points in BRIDGES:
        pixels = [project(lat, lon, manifest, size) for lat, lon in points]
        if None not in pixels:
            draw.line(pixels, fill=palette["ink"], width=1)
    legend_rows = _legend_rows(quakes, now, faults, any(
        project(spot.get("lat"), spot.get("lon"), manifest, size) for spot in hotspots))
    occupied = [_draw_legend(draw, palette, fonts, manifest, size, home[0], legend_rows)]

    focus_quake = next((quake for quake in quakes if focus and quake.get("id") == focus["id"]), None)

    def rank(quake):
        """Beyond the map only the week's strongest quake and other strong recent ones are news."""
        if quake is focus_quake:
            return (0, 0.0)
        if float(quake.get("mag", 0)) >= SHOCK_MAGNITUDE and quake_age_class(quake, now) != "old":
            return (1, -float(quake["mag"]))
        return None

    fire_marks = _draw_fires(draw, palette, manifest, size, fires, hotspots, occupied)
    outage_marks = _draw_outages(draw, palette, manifest, size, outages, occupied)
    groups = _edge_groups(quakes, manifest, size, rank)
    home_point = project(home[0], home[1], manifest, size)
    focus_point = project(focus_quake.get("lat"), focus_quake.get("lon"), manifest, size) if focus_quake else None
    if home_point is not None and focus_point is not None:
        # A dashed ink line from home to the headline quake, its distance written on it.
        _dashed(draw, home_point, focus_point, palette["ink"])

    markers, dots = [], {}
    order = sorted(quakes, key=lambda quake: (quake_age_class(quake, now) != "old",
                                               quake_age_class(quake, now) == "day", float(quake.get("mag", 0)),
                                               quake.get("time") or ""))
    for quake in order:
        point = project(quake.get("lat"), quake.get("lon"), manifest, size)
        markers.append((quake, {"id": quake.get("id"), "visible": point is not None}))
        if point is None:
            continue
        radius = quake_radius(quake.get("mag", 1.5))
        _quake_dot(draw, palette, point, radius, quake_age_class(quake, now))
        dots[id(quake)] = (point, radius)
    if focus_point is not None:
        # Two rings around the headline quake, so the eye lands there first.
        radius = dots[id(focus_quake)][1]
        for gap in (4, 8):
            reach = radius + gap
            draw.ellipse((focus_point[0] - reach, focus_point[1] - reach, focus_point[0] + reach,
                          focus_point[1] + reach), outline=palette[focus.get("tone") or "ink"], width=2 if gap == 4 else 1)
    dot_boxes = {key: (x - radius, y - radius, x + radius, y + radius) for key, ((x, y), radius) in dots.items()}
    occupied += [box for key, box in dot_boxes.items() if dots[key][1] >= 4]
    small_dots = [box for key, box in dot_boxes.items() if dots[key][1] < 4]

    if home_point is not None:
        x, y = home_point
        # Home stands out in gold: a gold disc ringed in ink with a dark house on it, its label gold.
        draw.ellipse((x - 12, y - 12, x + 12, y + 12), fill=palette["home"], outline=palette["ink"], width=2)
        draw_icon(draw, "home", (x - 7, y - 8), 14, palette["home_ink"], palette["home"])
        occupied.append((x - 13, y - 13, x + 13, y + 13))
        if home_label:
            font = fonts(15)
            spots = [((x + 16, y), "lm"), ((x - 16, y), "rm"), ((x, y + 15), "mt"), ((x, y - 15), "mb")]
            boxes = [draw.textbbox(spot, home_label, font=font, anchor=anchor, stroke_width=2) for spot, anchor in spots]
            best = min(range(len(spots)), key=lambda index: sum(_overlaps(boxes[index], other) for other in occupied))
            draw.text(spots[best][0], home_label, font=font, fill=palette["home"], anchor=spots[best][1],
                      stroke_width=1, stroke_fill=palette["home_ink"])
            occupied.append(boxes[best])

    if home_point is not None and focus_point is not None:
        distance_box = _draw_distance(draw, palette, fonts, home_point, focus_point, focus_quake)
        if distance_box is not None:
            occupied.append(distance_box)
        steps = max(1, int(math.dist(home_point, focus_point) // 8))
        occupied += [(home_point[0] + (focus_point[0] - home_point[0]) * step / steps - 3,
                      home_point[1] + (focus_point[1] - home_point[1]) * step / steps - 3,
                      home_point[0] + (focus_point[0] - home_point[0]) * step / steps + 3,
                      home_point[1] + (focus_point[1] - home_point[1]) * step / steps + 3)
                     for step in range(1, steps)]

    edge_ids = set()
    for group in groups:
        lead = group["quake"]
        edge_ids.update(id(quake) for quake in group["quakes"])
        fill, _ink = quake_chip_colors(quake_age_class(lead, now), palette)
        reach = FOCUS_ARROW_SIZE if lead is focus_quake else EDGE_ARROW_SIZE
        occupied.append(_draw_arrow(draw, palette, group["edge"], group["direction"], fill, reach))

    labels = []

    def place_label(name, point, font):
        (x, y), width = point, draw.textlength(name, font=font)
        for dx, anchor in ((6, "lm"), (-6, "rm"), (0, "mt"), (0, "mb")):
            spot = (x + dx, y + (5 if anchor == "mt" else -5 if anchor == "mb" else 0))
            box = draw.textbbox(spot, name, font=font, anchor=anchor, stroke_width=2)
            if (box[0] < frame[0] or box[1] < frame[1] or box[2] > frame[2] or box[3] > frame[3]
                    or any(_overlaps(box, other) for other in occupied + small_dots + labels)):
                continue
            if not any(math.dist(point, centre) <= radius + 3 for centre, radius in dots.values()):
                draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=palette["ink"], outline=palette["paper"])
            draw.text(spot, name, font=font, fill=palette["ink"], anchor=anchor, stroke_width=2,
                      stroke_fill=palette["paper"])
            labels.append(box)
            return width
        return 0

    cities = [(name, project(lat, lon, manifest, size), size_) for name, lat, lon, size_ in CITIES]
    cities = [(name, point, size_) for name, point, size_ in cities if point is not None]
    # The three large cities first: everything after keeps clear of them.
    for name, point, font_size in cities:
        if font_size >= 15:
            place_label(name, point, fonts(font_size))
    occupied += labels
    labels_large = len(labels)
    labels.clear()

    callout = None
    if focus_point is not None:
        width, height = _callout_size(draw, fonts, focus_quake, focus)
        radius = dots[id(focus_quake)][1]
        towns = [(x - 4, y - 8, x + 40, y + 8) for _name, (x, y), font_size in cities if font_size < 15]
        callout = _callout_box(focus_point, radius + 6, width, height, occupied, towns, water, frame)
        if callout is not None:
            _leader(draw, focus_point, callout, palette["ink"], gap=radius + 9)
            _draw_callout(draw, palette, fonts, callout, focus_quake, focus)
            occupied.append(callout)

    chip_font = fonts(12)
    for group in groups:
        lead, (x, y) = group["quake"], group["edge"]
        extra = f"{float(lead.get('distance_km', 0)):.0f} km"
        if lead is focus_quake:
            extra += f" · {focus['title']}"
        width = _chip_width(draw, chip_font, lead) + 8 + draw.textlength(extra, font=chip_font)
        box = _free_box(width, CHIP_HEIGHT, _edge_corners((x, y), group["side"], width, CHIP_HEIGHT),
                        occupied, frame)
        if box is None:
            continue
        chip = _draw_chip(draw, palette, chip_font, box[:2], lead, now)
        draw.text((chip[2] + 5, chip[1] + CHIP_HEIGHT / 2), extra, font=chip_font, fill=palette["ink"],
                  anchor="lm", stroke_width=2, stroke_fill=palette["paper"])
        occupied.append(box)

    tag_font = fonts(13)
    tag_width, tag_height = alert_tag_size(tag_font)
    tags = []
    for alert, mask, _coastal in areas:
        if not alert.get("number") or mask.histogram()[255] < TAG_AREA_MIN:
            continue
        box = _tag_spot(mask, tag_width, tag_height, occupied + small_dots, frame)
        if box is None:
            continue
        draw.rounded_rectangle((box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2), radius=7, fill=palette["paper"])
        draw_alert_tag(draw, palette, tag_font, box[:2], alert["number"], alert.get("kind"), alert.get("tone"))
        occupied.append(box)
        tags.append({"number": alert["number"], "box": box})

    chips = set()
    for quake in sorted(quakes, key=lambda quake: -float(quake.get("mag", 0))):
        if quake is focus_quake or id(quake) not in dots or float(quake.get("mag", 0)) < SHOCK_MAGNITUDE:
            continue
        if focus_quake is not None and distance_km(quake["lat"], quake["lon"], focus_quake["lat"],
                                                   focus_quake["lon"]) <= SWARM_KM:
            continue
        (x, y), radius = dots[id(quake)]
        width = _chip_width(draw, chip_font, quake)
        box = _free_box(width, CHIP_HEIGHT, _around(x, y, width, CHIP_HEIGHT, (radius + 3, radius + 12)),
                        [other for other in occupied if other != dot_boxes[id(quake)]], frame)
        if box is None:
            continue
        _leader(draw, (x, y), box, palette["ink"], gap=radius + 1)
        occupied.append(_draw_chip(draw, palette, chip_font, box[:2], quake, now))
        chips.add(id(quake))

    # A large outage carries its customers beside its bolt.
    for (x, y), customers, reach in [mark for mark in outage_marks if mark[1] >= OUTAGE_LABEL_CUSTOMERS][:OUTAGE_LABELS]:
        text = f"{customers:,} 户"
        width = draw.textlength(text, font=chip_font) + 4
        box = _free_box(width, 14, _around(x, y, width, 14, (reach + 2, reach + 9)), occupied, frame)
        if box:
            draw.text((box[0] + 2, box[1] + 7), text, font=chip_font, fill=palette["ink"], anchor="lm",
                      stroke_width=2, stroke_fill=palette["paper"])
            occupied.append(box)

    for name, point, font_size in cities:
        if font_size < 15:
            place_label(name, point, fonts(font_size, False))

    for quake, marker in markers:
        marker["edge"] = id(quake) in edge_ids
        marker["chip"] = id(quake) in chips or quake is focus_quake
    image.info["map_markers"] = [marker for _quake, marker in markers]
    image.info["map_labels"] = labels_large + len(labels)
    image.info["alert_tags"] = tags
    image.info["map_callout"] = callout
    image.info["fire_marks"] = fire_marks
    image.info["outage_marks"] = len(outage_marks)
    return image


def rgb(colour):
    """(r, g, b) of a palette colour given as "#rrggbb" or as a tuple."""
    return tuple(ImageColor.getrgb(colour) if isinstance(colour, str) else colour)[:3]


def source_logo(name, height, ink=None):
    """A data source's official logo (assets/logos/<name>.png, tools/build_source_logos.py)
    ``height`` tall; with ``ink`` (a dark page), its black parts take that colour while its
    coloured parts stay as printed. None without the file."""
    try:
        with Image.open(ASSETS / "logos" / f"{name}.png") as source:
            logo = source.convert("RGBA")
    except (OSError, ValueError):
        return None
    logo = logo.resize((max(1, round(logo.width * height / logo.height)), height), Image.Resampling.LANCZOS)
    if ink is not None:
        pixels = logo.load()
        for y in range(logo.height):
            for x in range(logo.width):
                red, green, blue, alpha = pixels[x, y]
                if alpha and max(red, green, blue) < 110 and max(red, green, blue) - min(red, green, blue) < 40:
                    pixels[x, y] = (*ink, alpha)
    return logo


def paste_logos(image, names, right, middle, height, ink=None, gap=4):
    """The named logos side by side ending at ``right``, centred on ``middle``; the left edge of
    the row, or None (nothing drawn) when any of them is missing."""
    logos = [source_logo(name, height, ink) for name in names]
    if not logos or any(logo is None for logo in logos):
        return None
    x = right - sum(logo.width for logo in logos) - gap * (len(logos) - 1)
    left = x
    for logo in logos:
        image.paste(logo, (round(x), round(middle - logo.height / 2)), logo)
        x += logo.width + gap
    return left


def california_map_size(max_width, max_height):
    """The largest minimap size within the box that keeps the map's proportions."""
    native_width, native_height = read_manifest(CA_MAP)["image_size"]
    scale = min(max_width / native_width, max_height / native_height)
    return max(1, round(native_width * scale)), max(1, round(native_height * scale))


def render_california_map(size, palette, events):
    manifest = read_manifest(CA_MAP)
    water, land, _unused = _layers(CA_MAP, manifest)
    native = tuple(manifest["image_size"])
    size = tuple(size)
    water = water.resize(size, Image.Resampling.NEAREST)
    land = land.resize(size, Image.Resampling.NEAREST)
    image = Image.new("RGB", size, palette["panel"])
    image.paste(palette["water"], mask=water)
    image.paste(palette["paper"], mask=land)
    image.paste(palette["ink"], mask=ImageChops.subtract(land, land.filter(ImageFilter.MinFilter(3))))
    draw = ImageDraw.Draw(image)
    scale = (size[0] / native[0], size[1] / native[1])
    placed = []
    for event in reversed(events):
        point = project(event.get("lat"), event.get("lon"), manifest, native)
        if point is None:
            continue
        x, y = point[0] * scale[0], point[1] * scale[1]
        draw_icon(draw, event.get("kind"), (x - 6, y - 6), 12, palette["alert"], palette["paper"])
        placed.append(event.get("id"))
    image.info["event_markers"] = placed
    return image
