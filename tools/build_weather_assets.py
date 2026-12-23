"""Cut the modern Weather page's generated art into its files (src/plugins/weather/art).

Usage: python tools/build_weather_assets.py <folder with the generated originals> [YYYY-MM-DD]

The folder holds the icon sheets and one portrait scene per sky as named below. Each icon is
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
    "clear-day": "5480d615-f9e0-4046-bf63-d91e9b8c121f",
    "clear-night": "bd150169-05bf-481d-9f36-6b01264c77fb",
    "cloudy-day": "4ac8508f-3d60-4b3b-807e-2c80b11f1c95",
    "cloudy-night": "50b28807-00f9-4e56-84df-fc11bb7b570e",
    "rain": "bf10ac93-9816-4ee2-893a-2ad448c39d62",
    "thunder": "24060509-3358-4d78-9cc9-d81dd0d4fb86",
    "fog": "22803455-74a3-482a-b33c-7b24cd139e4a",
    "snow": "d2fcd64a-8f97-40e0-a704-2a3c2820591a",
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
