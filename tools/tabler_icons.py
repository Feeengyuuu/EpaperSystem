"""Tabler Icons (https://tabler.io/icons, MIT licence) at the pinned version, fetched from jsDelivr's copy of the npm
package and drawn by PyMuPDF white on transparent; tools/build_ledger_icons.py saves the pages' line icons with it."""

from __future__ import annotations

from pathlib import Path

import fitz
import requests
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSION = "3.52.0"
PACKAGE = f"https://cdn.jsdelivr.net/npm/@tabler/icons@{VERSION}"
HEADERS = {"User-Agent": "epaper-system-asset-builder/1.0"}
SIZE = 96
STROKE = 2.25


def _fetch(path):
    response = requests.get(f"{PACKAGE}/{path}", headers=HEADERS, timeout=30)
    response.raise_for_status()
    return response.content


def rasterize(svg, size=SIZE, stroke=STROKE):
    """The icon white on transparent, ``size`` px square, its lines ``stroke`` wide on the 24 grid."""
    text = svg.decode("utf-8").replace("currentColor", "#000000")
    if 'stroke-width="2"' not in text:
        raise ValueError("not a Tabler outline icon: no stroke-width=\"2\"")
    text = text.replace('stroke-width="2"', f'stroke-width="{stroke:g}"')
    with fitz.open(stream=text.encode("utf-8"), filetype="svg") as document:
        page = document[0]
        scale = size / page.rect.width
        pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=True)
        coverage = Image.frombytes("RGBA", (pixmap.width, pixmap.height), pixmap.samples).getchannel("A").copy()
    icon = Image.new("RGBA", coverage.size, (255, 255, 255, 0))
    icon.putalpha(coverage)
    return icon
