"""Cut generated icon sheets into the pages' own icons.

Usage: python tools/build_topic_icons.py apod|odds <folder with the generated sheets> [YYYY-MM-DD]

``apod`` writes the space-weather drawings of the NASA page (src/plugins/apod/assets/art), ``odds`` the subjects
of 世界赔率榜's questions (src/plugins/world_odds/assets/topics). Each icon is one drawing of its sheet, found by
the empty bands between them and centred in a transparent square; ``icons.source.json`` beside them records the
jobs and every file's hash.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

from PIL import Image, ImageChops

from build_weather_assets import GENERATOR, icons, sha256

PLUGINS = Path(__file__).resolve().parents[1] / "inkypi-weather" / "package" / "InkyPi" / "src" / "plugins"
# page: (folder, side in px, what they mark, {sheet: (columns, rows, job, names)})
PAGES = {
    "apod": (PLUGINS / "apod" / "assets" / "art", 128, "the NASA page's space-weather column", {
        "icons-space.png": (4, 3, "ea4ec149-96db-4e6f-90fd-d4debb3e808d", (
            "calm", "aurora", "storm", "wind", "field", "flare", "radio", "satellite",
            "asteroid", "telescope", "warning", "moon")),
    }),
    "odds": (PLUGINS / "world_odds" / "assets" / "topics", 72, "the subject of a question on 世界赔率榜", {
        "topics-a.png": (5, 4, "735625cd-5c94-4d93-ba7d-acc37b61299f", (
            "virus", "medicine", "vote", "democrat", "republican",
            "court", "peace", "war", "nuclear", "leader",
            "congress", "law", "arrest", "border", "trade",
            "default", "listing", "merger", "energy", "disaster")),
        "topics-b.png": (5, 4, "139c8859-9f2b-4f47-98ec-dec3beacc29b", (
            "ai", "robot", "maths", "phone", "car",
            "rocket", "mars", "alien", "film", "film-award",
            "singer", "album", "television", "game", "wedding",
            "person", "social", "book", "trophy", "secret")),
    }),
}


def lit(drawing):
    """The drawing with its deep cyan lines paled: on black paper the panel prints that cyan as dark blue."""
    red, green, blue, alpha = drawing.split()
    cyan = ImageChops.darker(ImageChops.darker(red.point(lambda v: 255 if v < 110 else 0), green.point(lambda v: 255 if v > 190 else 0)),
                             blue.point(lambda v: 255 if v > 190 else 0))
    paled = Image.composite(Image.new("RGB", drawing.size, (175, 240, 255)), Image.merge("RGB", (red, green, blue)), cyan)
    paled.putalpha(alpha)
    return paled


def main():
    folder, side, use, sheets = PAGES[sys.argv[1]]
    source = Path(sys.argv[2]).resolve()
    made = sys.argv[3] if len(sys.argv) > 3 else date.today().isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    assets = {}
    for sheet, (columns, rows, job, names) in sheets.items():
        with Image.open(source / sheet) as opened:
            page = opened.convert("RGBA")
        for cell, (name, drawing) in enumerate(zip(names, icons(page, columns, rows), strict=True)):
            path = folder / f"{name}.png"
            if sys.argv[1] == "apod":
                drawing = lit(drawing)
            drawing.resize((side, side), Image.LANCZOS).save(path, optimize=True)
            assets[path.name] = {"source": sheet, "cell": cell, "job_id": job, "source_sha256": sha256(source / sheet),
                                 "sha256": sha256(path)}
    record = {"generator": GENERATOR, "generated": made, "use": use,
              "processing": f"trimmed to alpha above 24, centred in {side} x {side} (tools/build_topic_icons.py)", "assets": assets}
    (folder / "icons.source.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                                              newline="\n")
    print(f"{len(assets)} icons in {folder}")


if __name__ == "__main__":
    main()
