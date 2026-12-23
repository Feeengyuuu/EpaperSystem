"""Build the Bambu Monitor page's line icons and its table of printer error texts.

    python tools/build_bambu_assets.py

The icons are Material Design Icons (https://pictogrammers.com, Apache-2.0) at the pinned version,
fetched from jsDelivr's copy of the npm package, drawn by PyMuPDF white on transparent, SIZE px
square, as plugins/bambu_monitor/icons/<name>.png. error_texts.json is Bambu Lab's own Simplified
Chinese wording for each printer error code, from the public table Bambu Studio reads.
icons/icons.source.json and the table's "source" record where each came from.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import fitz
import requests
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN = REPO_ROOT / "inkypi-weather" / "package" / "InkyPi" / "src" / "plugins" / "bambu_monitor"
VERSION = "7.4.47"
PACKAGE = f"https://cdn.jsdelivr.net/npm/@mdi/svg@{VERSION}"
ERROR_TABLE = "https://e.bambulab.com/query.php?lang=zh-cn"
HEADERS = {"User-Agent": "epaper-system-asset-builder/1.0"}
SIZE = 96
# The page's name for each icon and the Material Design icon it is.
ICONS = {
    "nozzle": "printer-3d-nozzle",
    "bed": "radiator",
    "fan": "fan",
    "speed": "speedometer",
    "alert": "alert-circle",
    "no_camera": "video-off",
}


def _fetch(url):
    response = requests.get(url, headers=HEADERS, timeout=60)
    response.raise_for_status()
    return response.content


def rasterize(svg, size=SIZE):
    """The icon white on transparent, ``size`` px square."""
    with fitz.open(stream=svg, filetype="svg") as document:
        page = document[0]
        scale = size / page.rect.width
        pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=True)
        coverage = Image.frombytes("RGBA", (pixmap.width, pixmap.height), pixmap.samples).getchannel("A").copy()
    icon = Image.new("RGBA", coverage.size, (255, 255, 255, 0))
    icon.putalpha(coverage)
    return icon


def _write_json(path, value):
    path.write_text(json.dumps(value, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def build_icons():
    out = PLUGIN / "icons"
    out.mkdir(parents=True, exist_ok=True)
    (out / "MDI-LICENSE.txt").write_bytes(_fetch(f"{PACKAGE}/LICENSE").replace(b"\r\n", b"\n"))
    record = {
        "source": f"Material Design Icons {VERSION} (https://pictogrammers.com), from {PACKAGE}/svg/",
        "licence": "Apache-2.0, MDI-LICENSE.txt",
        "rendered": f"PyMuPDF, white on transparent, {SIZE} px",
        "icons": {},
    }
    for name, mdi in ICONS.items():
        svg = _fetch(f"{PACKAGE}/svg/{mdi}.svg")
        target = out / f"{name}.png"
        rasterize(svg).save(target, optimize=True)
        record["icons"][name] = {"mdi": mdi, "svg_sha256": hashlib.sha256(svg).hexdigest(),
                                 "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}
    _write_json(out / "icons.source.json", record)
    print(f"{len(ICONS)} icons")


def build_error_texts():
    table = json.loads(_fetch(ERROR_TABLE))["data"]["device_error"]
    texts = {row["ecode"].upper(): " ".join(row["intro"].split()) for row in table["zh-cn"]}
    _write_json(PLUGIN / "error_texts.json",
                {"source": ERROR_TABLE, "version": table["ver"], "texts": dict(sorted(texts.items()))})
    print(f"{len(texts)} error texts")


if __name__ == "__main__":
    build_icons()
    build_error_texts()
