"""Cut the modern Weather page's generated art into its files (src/plugins/weather/art).

Usage: python tools/build_weather_assets.py <folder with the generated originals> [YYYY-MM-DD]

The folder holds the icon sheets and the portrait scenes as named below. Each icon is
one drawing of its sheet, found by the empty bands between them, contained in a square; each scene is cropped to
the page's left panel. ``art.source.json`` records the jobs, the originals' and the files' hashes.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import date
from pathlib import Path

from PIL import Image

ART = Path(__file__).resolve().parents[1] / "inkypi-weather" / "package" / "InkyPi" / "src" / "plugins" / "weather" / "art"
GENERATOR = "image/gpt-image-2.6-sunburst (Creative Claw)"
ICON_SIZE = 128
# The left panel is 296 x 480 page pixels; scenes are kept at twice that.
SCENE_SIZE = (592, 960)
SHEETS = {
    "icons-weather.png": ("sky", 4, 4, "bf0e489f-80cc-48fd-a5a0-6df73e9d28a7", (
        "clear", "clear-night", "mostly-clear", "mostly-clear-night",
        "partly-cloudy", "overcast", "drizzle", "rain",
        "heavy-rain", "shower", "shower-night", "thunder",
        "fog", "snow", "heavy-snow", "freezing-rain")),
    "icons-life.png": ("life", 4, 3, "588d2126-b85f-4254-9401-9d92204def9e", (
        "puffer", "coat", "hoodie", "shirt",
        "tee", "umbrella", "umbrella-closed", "sun-care",
        "run", "laundry", "car", "outdoor")),
    "icons-more.png": ("life", 2, 2, "39168958-1cb5-4f0a-8d36-bd93db36ac2a", ("home", "mask", "wind", "water")),
}
SCENES = {
    "clear-day": "1c3843f8-ac92-42c0-9dda-4c9c57423f7c",
    "clear-day-2": "515c90cc-7fec-4d23-95a2-0e044c8e0056",
    "clear-night": "19568a3b-f4cf-46d3-aa67-7063b7b97fef",
    "clear-night-2": "ce9173ae-c5b3-4f6d-babc-901f4f84e7db",
    "cloudy-day": "d48f2a84-b0c7-4ec5-90ad-b80aeb943d56",
    "cloudy-day-2": "6dfd9416-f853-447d-9a5d-435fc4503db3",
    "cloudy-night": "1c575f31-3564-40c1-b2a4-d08a90836ec6",
    "rain": "fc152f50-9317-4f7e-9894-0ab1de6e7dda",
    "rain-2": "b90f98de-4610-44c1-9fb5-803d335a2ec1",
    "thunder": "48700222-dd9b-4373-934e-e1c1915353e3",
    "fog": "39a86a3d-d723-49fd-af09-4a1f3feca3da",
    "snow": "8e4fd898-78ad-4c32-a1e7-13744fd9a925",
    "hot": "81dd2d11-9ed1-4f79-8b7f-8afe5d617b15",
    "windy": "66995852-a2cb-4036-b808-5ee69953420e",
    "smog": "51c529be-f2c1-4979-996f-1d94f8e2a9e1",
}


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bands(mask, across, count):
    """The ``count`` widest-apart spans of drawing along one axis of a visibility mask."""
    line = mask.resize((mask.width, 1), Image.BOX) if across else mask.resize((1, mask.height), Image.BOX)
    filled = [value > 0 for value in line.tobytes()]
    spans, start = [], None
    for index, value in enumerate(filled + [False]):
        if value and start is None:
            start = index
        elif not value and start is not None:
            spans.append((start, index))
            start = None
    while len(spans) > count:  # parts of one drawing (drops under a cloud) lie closest together
        gap = min(range(len(spans) - 1), key=lambda k: spans[k + 1][0] - spans[k][1])
        spans[gap:gap + 2] = [(spans[gap][0], spans[gap + 1][1])]
    if len(spans) != count:
        raise ValueError(f"{len(spans)} spans where {count} were drawn")
    return spans


def icons(page, columns, rows):
    """Each drawing of the sheet, row by row, trimmed and centred in a transparent square."""
    mask = page.getchannel("A").point(lambda alpha: 255 if alpha > 24 else 0)
    for top, bottom in bands(mask, False, rows):
        row = mask.crop((0, top, page.width, bottom))
        for left, right in bands(row, True, columns):
            box = row.crop((left, 0, right, bottom - top)).getbbox()
            drawing = page.crop((left, top + box[1], right, top + box[3]))
            scale = ICON_SIZE / max(drawing.size)
            drawing = drawing.resize([max(1, round(side * scale)) for side in drawing.size], Image.LANCZOS)
            square = Image.new("RGBA", (ICON_SIZE, ICON_SIZE))
            square.paste(drawing, ((ICON_SIZE - drawing.width) // 2, (ICON_SIZE - drawing.height) // 2))
            yield square


def scene(picture):
    """The picture cropped about its centre line to the panel's shape, its foot kept."""
    picture = picture.convert("RGB")
    width = min(picture.width, round(picture.height * SCENE_SIZE[0] / SCENE_SIZE[1]))
    height = round(width * SCENE_SIZE[1] / SCENE_SIZE[0])
    left = (picture.width - width) // 2
    return picture.crop((left, picture.height - height, left + width, picture.height)).resize(SCENE_SIZE, Image.LANCZOS)


def main():
    source = Path(sys.argv[1]).resolve()
    made = sys.argv[2] if len(sys.argv) > 2 else date.today().isoformat()
    assets = {}
    for sheet, (folder, columns, rows, job, names) in SHEETS.items():
        with Image.open(source / sheet) as opened:
            page = opened.convert("RGBA")
        for index, (name, drawing) in enumerate(zip(names, icons(page, columns, rows), strict=True)):
            path = ART / folder / f"{name}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            drawing.save(path, optimize=True)
            assets[f"{folder}/{name}.png"] = {"source": sheet, "cell": index, "job_id": job,
                                              "source_sha256": sha256(source / sheet), "sha256": sha256(path)}
    for name, job in SCENES.items():
        original = source / f"scene-{name}.png"
        path = ART / f"{name}.jpg"
        with Image.open(original) as opened:
            scene(opened).save(path, quality=88, optimize=True)
        assets[path.name] = {"source": original.name, "job_id": job, "source_sha256": sha256(original), "sha256": sha256(path)}
    record = {
        "generator": GENERATOR, "generated": made,
        "use": "the modern Weather page: sky/ marks a condition, life/ what to wear, carry and do, and the scenes fill the left panel",
        "processing": f"icons trimmed to alpha above 24 and contained in {ICON_SIZE} x {ICON_SIZE}; scenes cropped and resized to "
                      f"{SCENE_SIZE[0]} x {SCENE_SIZE[1]}, JPEG quality 88 (tools/build_weather_assets.py)",
        "assets": assets,
    }
    (ART / "art.source.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(assets)} files in {ART}")


if __name__ == "__main__":
    main()
