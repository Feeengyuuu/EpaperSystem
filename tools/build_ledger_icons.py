"""Build the line icons 资金雷达, 世界赔率榜 and 万象速览 share (utils/ledger_page.py).

    python tools/build_ledger_icons.py

Tabler Icons (https://tabler.io/icons, MIT licence), fetched, drawn and recorded the way
build_apod_icons.py does for its page, saved by their Tabler names in utils/assets/line_icons.
"""

from __future__ import annotations

import hashlib
import json

import build_apod_icons as tabler


OUT = tabler.REPO_ROOT / "inkypi-weather" / "package" / "InkyPi" / "src" / "utils" / "assets" / "line_icons"
ICONS = (
    "activity", "brain", "briefcase", "building-bank", "calendar-event", "cash", "chart-line", "chart-pie", "clock",
    "coins", "cpu", "currency-bitcoin", "flame", "gauge", "gift", "heart-rate-monitor", "home-dollar", "message-2",
    "message-circle", "moon-stars", "news", "receipt-tax", "report-money", "rocket", "star", "sun", "sunrise",
    "target-arrow", "trending-up", "wallet", "world",
)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    licence = tabler._fetch("LICENSE")
    (OUT / "TABLER-LICENSE.txt").write_bytes(licence.replace(b"\r\n", b"\n"))
    record = {
        "source": f"Tabler Icons {tabler.VERSION} (https://tabler.io/icons), outline set, from "
                  f"{tabler.PACKAGE}/icons/outline/",
        "licence": "MIT, TABLER-LICENSE.txt",
        "rendered": f"PyMuPDF, stroke {tabler.STROKE:g} on the 24-unit grid, white on transparent, {tabler.SIZE} px",
        "icons": {},
    }
    for name in ICONS:
        svg = tabler._fetch(f"icons/outline/{name}.svg")
        target = OUT / f"{name}.png"
        tabler.rasterize(svg).save(target, optimize=True)
        record["icons"][name] = {"svg_sha256": hashlib.sha256(svg).hexdigest(),
                                 "sha256": hashlib.sha256(target.read_bytes()).hexdigest()}
        print(name)
    (OUT / "icons.source.json").write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8",
                                           newline="\n")


if __name__ == "__main__":
    main()
