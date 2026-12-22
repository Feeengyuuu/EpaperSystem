"""800 x 480 Money Radar page, set like a ledger: the day's focus with its year and decade beside the
markets one a line; a strip of the economy's figures now and as the market expects them; then the
yield curve (or the panel whose turn it is), the mood of the market and the owner's holdings."""

from __future__ import annotations

from datetime import timedelta

from PIL import Image

from plugins.base_plugin.source_book import parse_utc
from utils.ledger_page import FIGURE, LedgerCanvas, is_night
from utils.local_wordmark import load_source_logo, paste_header_logo_row, paste_local_wordmark, source_logo_width

from . import extra_panels, holdings_panel, market_panels, outlook
from .marks import ASSETS, SHARED_LOGOS
from .sources import local_now


# The header names the page's sources by their logos in one row between the title and the date: official
# statistics first, then market data, as tall as the row fits. The panels name their own (CNN, Kalshi,
# the Treasury, EIA). The last is the earnings calendar in use: Finnhub's with its key, else Nasdaq's.
SOURCE_LOGO_ROW = ("ecb", "fred", "bls", "sec", "yahoo_finance", "coingecko", "alternative_me", "finnhub")
EARNINGS_SOURCE_LOGOS = {"nasdaq": "nasdaq"}
SOURCE_LOGO_HEIGHTS = range(26, 11, -1)
SOURCE_LOGO_GAP = 12
# The SEC's, Yahoo Finance's and Nasdaq's logos are the stock page's too: they live with the
# shared source logos (base_plugin/assets/source_logos), the rest in this page's assets/logos.
SHARED_SOURCE_LOGOS = frozenset({"sec", "yahoo_finance", "nasdaq"})
# Logos whose black lettering takes the night ink (True: every dark part, as Yahoo prints its
# wordmark white on dark grounds); the seals and emblems keep their printed colours.
SOURCE_LOGO_INKED = {"fred": False, "coingecko": False, "nasdaq": False, "yahoo_finance": True}
WEEKDAYS = "一二三四五六日"
# Prices are read every half hour; past this age the header says when they were.
QUOTES_AGED = timedelta(minutes=90)


def _source_logos(canvas, left, right, earnings_source=None):
    """The sources' logos in one centred row between ``left`` and ``right``, as tall as the row
    fits; nothing when even the smallest do not. Returns the row's (left, right), or None."""
    ink = canvas.color("ink") if canvas.night else None
    calendar = EARNINGS_SOURCE_LOGOS.get(earnings_source, "finnhub")
    paths = {name: (SHARED_LOGOS if name in SHARED_SOURCE_LOGOS else ASSETS / "logos") / f"{name}.png"
             for name in (calendar if name == "finnhub" else name for name in SOURCE_LOGO_ROW)}
    # The row's width at each height follows from the logos' proportions, so only the height
    # that fits is drawn.
    for height in SOURCE_LOGO_HEIGHTS:
        widths = [width for width in (source_logo_width(path, height) for path in paths.values()) if width is not None]
        if widths and sum(widths) + SOURCE_LOGO_GAP * (len(widths) - 1) <= right - left:
            break
    else:
        return None
    row = [load_source_logo(path, height, ink if name in SOURCE_LOGO_INKED else None,
                            dark_parts=SOURCE_LOGO_INKED.get(name, False)) for name, path in paths.items()]
    return paste_header_logo_row(canvas.image, row, left, right, 28, SOURCE_LOGO_GAP, snap=False)


def quotes_note(payload, now):
    """When the older of the market and coin prices was read ("行情截至 08:01"), once that is a while ago."""
    read = [stamp for stamp in (parse_utc((payload.get(name) or {}).get("fetched_at")) for name in ("markets", "crypto"))
            if stamp is not None]
    if not read or now - min(read) <= QUOTES_AGED:
        return ""
    oldest = min(read).astimezone(now.tzinfo)
    return f"行情截至 {oldest:{'%H:%M' if oldest.date() == now.date() else '%m.%d %H:%M'}}"


def _header(canvas, payload, now):
    # The night artwork lightens the navy outline and radar ring so they survive a dark ground.
    wordmark = ASSETS / ("title_wordmark_night.png" if canvas.night else "title_wordmark.png")
    pasted = paste_local_wordmark(canvas.image, wordmark, (12, 2, 206, 51), align="left")
    title_right = pasted[2] if pasted else 16 + canvas.write(16, 27, "资金雷达", 30)
    note = quotes_note(payload, now)
    clock = f"{now:%m.%d} 周{WEEKDAYS[now.weekday()]} {now:%H:%M}"
    width = canvas.write(788, 19 if note else 27, clock, 16, FIGURE, align="right")
    if note:
        width = max(width, canvas.write(788, 39, note, 12, align="right"))
    date_left = 788 - width
    earnings = payload.get("earnings") or {}
    earnings_source = (earnings.get("data") or {}).get("source") or earnings.get("source")
    canvas.image.info["source_logos"] = _source_logos(canvas, title_right + 16, date_left - 16, earnings_source)
    canvas.across(12, 788, 52, "ink", 2)


def render_page(dimensions, payload, settings, now):
    now = local_now(now)
    canvas = LedgerCanvas(is_night(settings), family=(settings or {}).get("fontFamily"))
    _header(canvas, payload, now)
    market_panels.draw_focus(canvas, payload)
    canvas.down(464, 62, 246)
    market_panels.draw_markets(canvas, payload)
    canvas.across(12, 788, 251, "ink")
    outlook.draw(canvas, payload, now)
    canvas.across(12, 788, 311, "ink")
    extra_panels.draw_panel(canvas, payload, now)
    market_panels.draw_mood(canvas, payload)
    holdings_panel.draw_holdings(canvas, payload, now)
    result = canvas.image
    if tuple(dimensions) != (800, 480):
        result = result.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return result
