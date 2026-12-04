"""Build the two glyphs Vehicle Status draws before each site in its Supercharger news.

    python tools/build_vehicle_charger_icons.py

They are Tabler Icons (https://tabler.io/icons, MIT licence) at the pinned version, from the
filled set, fetched from jsDelivr's copy of the npm package and drawn by PyMuPDF. Each is cropped
to what is visible, fitted inside 48x48 and centred on a 64x64 transparent canvas like the page's
other alert glyphs, and saved as plugins/vehicle_status/alert_icons/<name>.png; the page uses the
alpha channel only and colours it. charger_icons.source.json records each icon's Tabler name and
hashes, and TABLER-LICENSE.txt is the package's licence.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import fitz
import requests
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT = (REPO_ROOT / "inkypi-weather" / "package" / "InkyPi" / "src" / "plugins" / "vehicle_status"
       / "alert_icons")
VERSION = "3.52.0"
PACKAGE = f"https://cdn.jsdelivr.net/npm/@tabler/icons@{VERSION}"
HEADERS = {"User-Agent": "epaper-system-asset-builder/1.0"}
CANVAS, FIT, WORKING = 64, 48, 768
# The page's name for each glyph and the Tabler filled icon it is: a site that has opened, and
# one under construction.
ICONS = {
    "charger_open": "charging-pile",
    "charger_building": "barrier-block",
}


def _fetch(path):
    response = requests.get(f"{PACKAGE}/{path}", headers=HEADERS, timeout=30)
    response.raise_for_status()
    return response.content


def rasterize(svg):
    """The icon black on transparent: its visible part inside FIT px, centred on a CANVAS px square."""
    text = svg.decode("utf-8").replace("currentColor", "#000000")
    if 'fill="#000000"' not in text:
        raise ValueError("not a Tabler filled icon: no fill=\"currentColor\"")
    with fitz.open(stream=text.encode("utf-8"), filetype="svg") as document:
        page = document[0]
        scale = WORKING / page.rect.width
        pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=True)
        coverage = Image.frombytes("RGBA", (pixmap.width, pixmap.height), pixmap.samples).getchannel("A").copy()
    coverage = coverage.crop(coverage.getbbox())
    coverage.thumbnail((FIT, FIT), Image.Resampling.LANCZOS)
    alpha = Image.new("L", (CANVAS, CANVAS), 0)
    alpha.paste(coverage, ((CANVAS - coverage.width) // 2, (CANVAS - coverage.height) // 2))
    icon = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    icon.putalpha(alpha)
    return icon


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "TABLER-LICENSE.txt").write_bytes(_fetch("LICENSE").replace(b"\r\n", b"\n"))
    record = {
        "source": f"Tabler Icons {VERSION} (https://tabler.io/icons), filled set, from {PACKAGE}/icons/filled/",
        "licence": "MIT, TABLER-LICENSE.txt",
        "rendered": f"PyMuPDF; visible bounds fitted inside {FIT}x{FIT}, centred on {CANVAS}x{CANVAS}, alpha only",
        "icons": {},
    }
    for name, tabler in ICONS.items():
        svg = _fetch(f"icons/filled/{tabler}.svg")
        target = OUT / f"{name}.png"
        rasterize(svg).save(target, optimize=True)
        record["icons"][name] = {"tabler": tabler, "svg_sha256": hashlib.sha256(svg).hexdigest(),
                                 "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}
        print(name, tabler)
    (OUT / "charger_icons.source.json").write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n",
                                                   encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
