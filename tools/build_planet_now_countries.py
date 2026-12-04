"""Build the country map 环球此刻 names the land under the ISS from.

    python tools/build_planet_now_countries.py

Natural Earth's 1:110m countries (public domain), at the pinned tag of nvkelso/natural-earth-vector,
drawn on the same 720x360 equirectangular grid as the page's land mask: each pixel of
plugins/planet_now/assets/world_countries.png is 0 over sea, else one more than its country's place
in world_countries.json, a list of ISO 3166-1 alpha-2 codes. Larger countries are drawn first, so
one enclosed by another (Lesotho) stays. assets.source.json records the source and the hashes.

Every country on the map then has its flag beside the others in assets/flags (flagcdn.com's w40
picture at 16 px high, as flags.source.json describes); only the missing ones are fetched.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import requests
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT = REPO_ROOT / "inkypi-weather" / "package" / "InkyPi" / "src" / "plugins" / "planet_now" / "assets"
TAG = "v5.1.2"
URL = f"https://raw.githubusercontent.com/nvkelso/natural-earth-vector/{TAG}/geojson/ne_110m_admin_0_countries.geojson"
HEADERS = {"User-Agent": "epaper-system-asset-builder/1.0"}
WIDTH, HEIGHT = 720, 360
# Places Natural Earth draws apart without a code of their own, under the code the page names them by.
UNCODED = {"N. Cyprus": "CY", "Somaliland": "SO", "Kosovo": "XK"}
FLAG_URL = "https://flagcdn.com/w40/{code}.png"
FLAG_HEIGHT = 16


def _code(properties):
    for key in ("ISO_A2_EH", "ISO_A2"):
        value = str(properties.get(key) or "")
        if len(value) == 2 and value.isalpha():
            return value.upper()
    return UNCODED.get(str(properties.get("NAME") or ""), "")


def _polygons(geometry):
    if geometry["type"] == "Polygon":
        return [geometry["coordinates"]]
    return list(geometry["coordinates"]) if geometry["type"] == "MultiPolygon" else []


def _pixels(ring):
    return [((lon + 180) / 360 * WIDTH, (90 - lat) / 180 * HEIGHT) for lon, lat in ring]


def _extent(ring):
    lons, lats = [point[0] for point in ring], [point[1] for point in ring]
    return (max(lons) - min(lons)) * (max(lats) - min(lats))


def build(collection):
    """(the indexed map, its list of codes) from Natural Earth's countries."""
    shapes = []
    for feature in collection["features"]:
        code = _code(feature["properties"])
        if code:
            shapes += [(code, polygon) for polygon in _polygons(feature["geometry"])]
    codes = sorted({code for code, _polygon in shapes})
    if len(codes) > 254:
        raise ValueError("more countries than one byte indexes")
    image = Image.new("L", (WIDTH, HEIGHT), 0)
    draw = ImageDraw.Draw(image)
    for code, polygon in sorted(shapes, key=lambda shape: -_extent(shape[1][0])):
        draw.polygon(_pixels(polygon[0]), fill=codes.index(code) + 1)
        for hole in polygon[1:]:
            draw.polygon(_pixels(hole), fill=0)
    return image, codes


def add_missing_flags(codes):
    """Fetch the flag of each country on the map that assets/flags lacks; the codes added."""
    flags = OUT / "flags"
    added = []
    for code in (code.lower() for code in codes):
        target = flags / f"{code}.png"
        if target.exists():
            continue
        response = requests.get(FLAG_URL.format(code=code), headers=HEADERS, timeout=30)
        response.raise_for_status()
        with Image.open(io.BytesIO(response.content)) as source:
            flag = source.convert("RGB")
        flag = flag.resize((round(flag.width * FLAG_HEIGHT / flag.height), FLAG_HEIGHT), Image.Resampling.LANCZOS)
        flag.save(target, optimize=True)
        added.append(code)
    if added:
        record_path = flags / "flags.source.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["codes"] = sorted(set(record["codes"]) | set(added))
        record_path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + chr(10), encoding="utf-8",
                               newline=chr(10))
    return added


def main():
    response = requests.get(URL, headers=HEADERS, timeout=60)
    response.raise_for_status()
    image, codes = build(response.json())
    target = OUT / "world_countries.png"
    image.save(target, optimize=True)
    (OUT / "world_countries.json").write_text(json.dumps(codes) + "\n", encoding="utf-8", newline="\n")
    record_path = OUT / "assets.source.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["world_countries.png"] = {
        "generator": "Natural Earth 1:110m countries (public domain), tools/build_planet_now_countries.py",
        "job_id": "",
        "note": f"country index map {WIDTH}x{HEIGHT}, equirectangular, from ne_110m_admin_0_countries.geojson "
                f"(nvkelso/natural-earth-vector {TAG}); codes in world_countries.json",
        "source_sha256": hashlib.sha256(response.content).hexdigest(),
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }
    record_path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(codes)} countries, {target.stat().st_size} bytes")
    print("flags added:", " ".join(add_missing_flags(codes)) or "none")


if __name__ == "__main__":
    main()
