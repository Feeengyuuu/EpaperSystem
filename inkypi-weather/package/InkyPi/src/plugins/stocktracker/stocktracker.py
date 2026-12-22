#!/usr/bin/env python3

"""
Stock Tracker Plugin for InkyPi – Enhanced Dashboard

File: src/plugins/stocktracker/stocktracker.py
Author: MEAN-GAIN
Description:
    A portfolio tracking plugin for InkyPi that retrieves market data using
    yfinance and renders a visual dashboard showing stock performance,
    portfolio value, and historical trends.

DISCLAIMER:
    This software is provided for informational and educational purposes only.
    It is NOT intended to be financial, investment, trading, or legal advice.
    Market data is obtained from third-party sources and may be delayed,
    inaccurate, or incomplete.

    The authors and contributors make no representations or warranties of any
    kind regarding the accuracy, reliability, or suitability of the information
    displayed and accept no liability for any losses or damages arising from
    its use. Use this software entirely at your own risk.

Dependencies:
    - yfinance
    - matplotlib
    - numpy
    - Pillow (PIL)

Compatible with:
    InkyPi plugin architecture

Note:
    Logging is used for debugging and error reporting. The InkyPi framework
    is responsible for configuring the logging system.
"""

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.cover_gallery import SOURCE_LOGO_DIR
from plugins.base_plugin.refresh_on_display_presentation import RefreshOnDisplayPresentationMixin
from plugins.base_plugin.render_provenance import SourceProvenance, attach_source_provenance
from plugins.context_cache import write_context

import os
import sys
from collections.abc import Mapping
from contextvars import ContextVar

VENDOR_DIR = os.path.join(os.path.dirname(__file__), "_vendor")
if os.path.isdir(VENDOR_DIR) and VENDOR_DIR not in sys.path:
	sys.path.insert(0, VENDOR_DIR)

GOOGLE_VENDOR_DIR = os.path.join(VENDOR_DIR, "google")
if os.path.isdir(GOOGLE_VENDOR_DIR):
	try:
		import google
		google_path = getattr(google, "__path__", None)
		if google_path is not None and GOOGLE_VENDOR_DIR not in list(google_path):
			google_path.append(GOOGLE_VENDOR_DIR)
	except Exception:
		pass

def _default_mpl_config_dir():
	cache_root = os.getenv("INKYPI_CACHE_DIR", "").strip()
	if cache_root:
		return os.path.join(
			os.path.expanduser(cache_root),
			"plugins",
			"stocktracker",
			"matplotlib",
		)
	return os.path.join(os.path.dirname(__file__), "_mplconfig")


MPLCONFIGDIR = _default_mpl_config_dir()
os.environ.setdefault("MPLCONFIGDIR", MPLCONFIGDIR)
os.makedirs(os.environ["MPLCONFIGDIR"], exist_ok=True)

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps
from utils.local_wordmark import load_source_logo, paste_header_logo_row
from utils.doodle_backdrop import paint_doodles
from utils.fonts import load_font
from utils.app_utils import get_base_ui_font, get_font
from utils.cache_manager import CacheError, cache_namespace_for_directory
from utils.image_utils import text_width
from utils.massive_market_data import (
	MassiveMarketData,
	MassiveMarketDataError,
	load_massive_api_key,
	massive_ticker_candidates,
)
from utils.robinhood_mcp import RobinhoodMCPClient
from utils.theme_utils import get_theme_palette
from plugins.stocktracker import fundamentals, market_signals, sec_filings, trend_chart
from runtime.long_task_executor import task_context_or_default
from runtime.refresh_contracts import TaskCancelled
import csv
import hashlib
import json
import logging
import math
import re
from functools import lru_cache
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
PAPER = (255, 248, 220)  # 25Y PANTONE 100, vintage comic paper ground
PANEL = (255, 253, 240)
PANEL_BLUE = (235, 246, 255)  # 25B PANTONE 304 family, paper-tinted
PANEL_GOLD = (255, 239, 176)  # 50Y PANTONE 101 family, paper-tinted
INK = (8, 8, 8)  # PROCESS BLACK
MUTED = (126, 112, 82)  # 50Y-25R-25B PANTONE 465 family
GRID = (190, 177, 134)
BORDER = INK
ACCENT_BLUE = (0, 92, 185)  # 100B-25R PANTONE 285 family
ACCENT_GOLD = (255, 196, 30)  # 100Y-25R PANTONE 123 family
# The portfolio card, in a pixel-cut gold frame SUMMARY_FRAME px deep: between SUMMARY_CHART rows
# under its top, the total (SUMMARY_FIGURE_SIZE type at most, its digits' middle
# SUMMARY_FIGURE_FOOT rows above the chart's foot) includes its engraved dollar sign in the
# same type and today's colour: deep green up and deep red down on the day
# page (GAIN_INK, LOSS_INK; the night page's own green and red), as is today's change under it.
# Behind it the account's value over the window shows only as a trend, out to the frame on the
# left, right and foot: a hill on a fine grid (SUMMARY_GRID px) resting on the chart's foot, its
# low SUMMARY_HILL_GAP above it, tinted in today's colour and blurred by SUMMARY_BLUR, its top
# SUMMARY_FADE rows fading into the card, a sparkle on today's value.
SUMMARY_FRAME, SUMMARY_CHART, SUMMARY_GRID, SUMMARY_FIGURE_SIZE = 7, (33, 92), 12, 38
SUMMARY_FIGURE_FOOT, SUMMARY_HILL_GAP, SUMMARY_BLUR, SUMMARY_FADE = 17, 6, 1.2, 10
SUMMARY_FIGURE_TRACKING = 3
# The hill's chart reaches up to the frame's top, behind the card's title; its ridge keeps
# SUMMARY_CURVE_TOP rows clear under the top so the title reads over the faded grid.
SUMMARY_CURVE_TOP = 18
SUMMARY_NIGHT_EDGE = (230, 225, 208)
TOTAL_FIGURE_FONT = os.path.join(os.path.dirname(__file__), "assets", "fonts", "BodoniModa-Variable.ttf")
COIN_GOLD = (232, 186, 62)
GAIN_INK, LOSS_INK = (0, 92, 50), (176, 32, 30)
ACCENT_ORANGE = (245, 122, 38)  # 100Y-50R PANTONE ORANGE 021 family
CINNABAR = (222, 45, 38)  # 100Y-100R PANTONE RED 032 family
MALACHITE = (0, 152, 82)  # 100Y-100B PANTONE 354 family
CHART_MARKER_GREEN = (0, 92, 50)  # 100Y-100B-50R PANTONE 350 family
TICKER_PALETTES = {
	"day": {
		"fill": PANEL_GOLD,
		"border": ACCENT_GOLD,
		"top_line": ACCENT_ORANGE,
		"separator": GRID,
		"symbol": INK,
		"price": ACCENT_BLUE,
		"value": MUTED,
	},
	"night": {
		"fill": INK,
		"border": ACCENT_GOLD,
		"top_line": ACCENT_ORANGE,
		"separator": ACCENT_GOLD,
		"symbol": WHITE,
		"price": ACCENT_GOLD,
		"value": WHITE,
	},
}
# The holdings' marks: each scaled to the same visual area (LOGO_AREA_SHARE of the slot's
# height, squared) in a slot LOGO_SLOT_RATIO times as wide as tall (the holdings rows' slot is
# HOLDING_LOGO_SLOT_W); at night, parts darker than LOGO_NIGHT_INK_BELOW turn to the ink, and a
# mark printed wholly in a deep brand ink (NIGHT_INKED_LOGOS: Berkshire's navy) takes the ink whole.
LOGO_AREA_SHARE, LOGO_SLOT_RATIO, HOLDING_LOGO_SLOT_W, LOGO_NIGHT_INK_BELOW = 0.86, 1.2, 22, 56
NIGHT_INKED_LOGOS = {"brk.png"}
LOGO_ASSET_BY_SYMBOL = {
	"AAPL": "aapl.png",
	"AMZN": "amzn.png",
	# Berkshire Hathaway's class A and B shares, as brokers, Yahoo and Nasdaq spell them.
	"BRK.A": "brk.png", "BRK-A": "brk.png", "BRK/A": "brk.png",
	"BRK.B": "brk.png", "BRK-B": "brk.png", "BRK/B": "brk.png", "BRK B": "brk.png",
	"CASH": "cash.png",
	"FIG": "fig.png",
	"GOOG": "goog.png",
	"GOOGL": "googl.png",
	"MSFT": "msft.png",
	"NTDOY": "ntdoy.png",
	"NVDA": "nvda.png",
	"SPCX": "spcx.png",
	"SPY": "spy.png",
	"TSLA": "tsla.png",
	"TTWO": "ttwo.png",
	"VGIT": "vgit.png",
	"VTI": "vti.png",
	"VXUS": "vxus.png",
}
SECTION_WORDMARK_IMAGES = {
	"PORTFOLIO": ("subtitle_portfolio.png", (118, 24)),
	"PORTFOLIO TREND": ("subtitle_portfolio_trend.png", (184, 24)),
	"HOLDINGS": ("subtitle_holdings.png", (116, 24)),
}
CSV_SYMBOL_FIELDS = ("symbol", "ticker", "tickersymbol", "instrument", "securitysymbol")
CSV_SHARE_FIELDS = ("shares", "share", "quantity", "qty", "currentquantity", "position")
CSV_ACTION_FIELDS = ("action", "type", "activitytype", "transactiontype", "transcode", "description")
CSV_NEGATIVE_ACTION_HINTS = ("sell", "sold", "transfer out", "outgoing", "journal out", "removed")
CSV_POSITIVE_ACTION_HINTS = ("buy", "bought", "reinvest", "transfer in", "incoming", "journal in", "received")
CASH_SYMBOLS = ("cash", "usd", "us dollar", "money market")
EXTENDED_HISTORY_PERIOD = "1d"
EXTENDED_HISTORY_INTERVAL = "1m"
PORTFOLIO_HISTORY_DIR_ENV = "INKYPI_STOCKTRACKER_HISTORY_DIR"
# Saved snapshots are taken after the close, so on a shared day they match the
# official close-based value closely unless deposits or holdings changed.
LOCAL_HISTORY_SEAM_TOLERANCE = 0.01
PORTFOLIO_HISTORY_FILE_ENV = "INKYPI_STOCKTRACKER_HISTORY_FILE"
PORTFOLIO_HISTORY_MAX_DAYS = 180
SOURCE_CACHE_SCHEMA_VERSION = "stocktracker-source-v2"
SOURCE_CACHE_LEAF = "source"
# Per-symbol 52-week range, ex-dividend and analyst fields for rows that bring none (fundamentals.py).
FUNDAMENTALS_CACHE_LEAF = "fundamentals"
# Per-company SEC filings and the ticker map (sec_filings.py).
SEC_FILINGS_CACHE_LEAF = "sec_filings"
MARKET_ZONE = ZoneInfo("America/New_York")
# The page takes its quotes once a day; a snapshot older than that missed a refresh.
SNAPSHOT_FRESH = timedelta(hours=26)
WINDOW_SHORT_LABELS = {
	"1d": "1D",
	"5d": "1W",
	"1mo": "1M",
	"3mo": "3M",
	"6mo": "6M",
	"1y": "1Y",
	"ytd": "YTD",
	"max": "MAX",
}
# Dashboard geometry for the 800x480 panel; cards keep a 16px gutter.
DASHBOARD_MARGIN = 16
HEADER_RULE_Y = 38
# The header names the page's other sources by their official logos between the broker's wordmark
# and the source line: SEC (filings), Nasdaq (fundamentals, earnings) and Yahoo Finance (quotes
# and trends), this tall and this far apart; the first that fit are shown. The logos are the
# shared source logos (base_plugin/assets/source_logos), which the money page prints too.
HEADER_SOURCE_DIR = str(SOURCE_LOGO_DIR)
HEADER_SOURCES = ("sec", "nasdaq", "yahoo_finance")
HEADER_SOURCE_HEIGHTS = {"sec": 24, "nasdaq": 15, "yahoo_finance": 22}
HEADER_SOURCE_GAP = 16
# Yahoo prints its wordmark white on dark grounds: its dark parts take the night ink.
HEADER_SOURCE_INKED = {"yahoo_finance": True, "nasdaq": False}
# Dollar bills on the wind across the header, flown only when no source logo is at hand
# (GPT Image 2.5; tools/build_flying_header_art.py).
HEADER_MONEY_PATH = os.path.join(os.path.dirname(__file__), "assets", "header_flying_bills.png")
# Bills and coins drifting down, quietly, behind the holdings table.
HOLDINGS_DOODLES_PATH = os.path.join(os.path.dirname(__file__), "assets", "doodles", "money.png")
HOLDINGS_DOODLES_STRENGTH = 0.16
# Taking the art apart: a stroke of at least HEADER_BILL_AREA pixels is a bill, of at least
# HEADER_COIN_AREA a coin; smaller marks (a coin's motion lines) go with the nearest piece, and
# one cut off at the art's edge is left out. Pieces fly at least HEADER_MONEY_MIN_GAP apart.
HEADER_BILL_AREA, HEADER_COIN_AREA, HEADER_MONEY_MIN_GAP = 2500, 300, 4
_HEADER_MONEY_PIECES = {}


def _header_money_pieces():
	"""([(bill, top)], [(coin, top)], art height) from the header art, bills and coins left to
	right, each cut to its own strokes; None without the art. Worked out once per process."""
	if "pieces" in _HEADER_MONEY_PIECES:
		return _HEADER_MONEY_PIECES["pieces"]
	pieces = None
	try:
		with Image.open(HEADER_MONEY_PATH) as source:
			art = source.convert("RGBA")
	except (OSError, ValueError) as e:
		logging.warning(f"Could not load the header bills: {type(e).__name__}")
	else:
		# Number each connected stroke by flooding it with its own grey level.
		labels = art.getchannel("A").point(lambda value: 255 if value > 24 else 0)
		strokes = []
		while len(strokes) < 250:
			bounds = labels.point(lambda value: 255 if value == 255 else 0).getbbox()
			if not bounds:
				break
			seed = next(x for x in range(bounds[0], bounds[2]) if labels.getpixel((x, bounds[1])) == 255)
			level = len(strokes) + 1
			ImageDraw.floodfill(labels, (seed, bounds[1]), level)
			mask = labels.point(lambda value, level=level: 255 if value == level else 0)
			strokes.append((mask.histogram()[255], mask.getbbox(), mask))
		big = [stroke for stroke in strokes if stroke[0] >= HEADER_COIN_AREA]
		groups = {id(stroke): [stroke] for stroke in big}
		for stroke in strokes:
			area, (x0, _y0, x1, _y1), _mask = stroke
			if area >= HEADER_COIN_AREA or x0 == 0 or x1 == art.width:
				continue
			middle = (x0 + x1) / 2
			nearest = min(big, key=lambda other: abs((other[1][0] + other[1][2]) / 2 - middle), default=None)
			if nearest is not None:
				groups[id(nearest)].append(stroke)
		bills, coins = [], []
		for stroke in sorted(big, key=lambda stroke: stroke[1][0]):
			mask = Image.new("L", art.size, 0)
			for _area, _box, part in groups[id(stroke)]:
				mask.paste(255, (0, 0), part)
			x0, y0, x1, y1 = mask.getbbox()
			piece = art.crop((x0, y0, x1, y1))
			piece.putalpha(Image.composite(piece.getchannel("A"), Image.new("L", piece.size, 0), mask.crop((x0, y0, x1, y1))))
			(bills if stroke[0] >= HEADER_BILL_AREA else coins).append((piece, y0))
		if bills and coins:
			pieces = (bills, coins, art.height)
	_HEADER_MONEY_PIECES["pieces"] = pieces
	return pieces
TOP_CARDS = (48, 186)
SUMMARY_CARD_WIDTH = 300
# The trend card's column of figures and the strip of daily moves under its curve.
TREND_FACTS_WIDTH = 142
TREND_BARS_HEIGHT = 20
# Index funds the account may hold, and the line each stands for in the trend card (day, night).
BENCHMARK_FUNDS = {"SPY": "S&P 500", "VOO": "S&P 500", "IVV": "S&P 500", "SPLG": "S&P 500", "VTI": "US MARKET",
				   "ITOT": "US MARKET", "SCHB": "US MARKET"}
BENCHMARK_INKS = ((92, 72, 200), (178, 160, 255))
HOLDINGS_TOP = 198
HOLDING_ROW_MIN_HEIGHT = 15
HOLDING_ROW_MAX_HEIGHT = 24
# Holdings table columns as fractions of the inner table width.
HOLDING_COLUMNS = {
	"price": 0.205,
	"range": (0.222, 0.315),
	"value": 0.43,
	"weight_bar": (0.448, 0.528),
	"weight": 0.597,
	"day": 0.70,
	"day_pl": 0.81,
	"trend": (0.835, 0.915),
	"window": 1.0,
}
# What kind of investment each holding is; the table groups its rows by kind. Unlisted symbols
# are "other", cash is "cash".
HOLDING_CATEGORY_BY_SYMBOL = {
	"AAPL": "tech", "AMZN": "tech", "FIG": "tech", "GOOG": "tech", "GOOGL": "tech", "MSFT": "tech", "NVDA": "tech",
	"NTDOY": "games", "TTWO": "games",
	"SPCX": "mobility", "TSLA": "mobility",
	"SPY": "index", "VTI": "index", "VXUS": "index",
	"VGIT": "bonds",
}
# Each kind: its name on the table's left rail and its colour (a key of the active palette).
HOLDING_CATEGORIES = {
	"tech": ("科技", "accent_blue"),
	"games": ("游戏", "cinnabar"),
	"mobility": ("出行", "accent_orange"),
	"index": ("指数", "malachite"),
	"bonds": ("债券", "accent_gold"),
	"other": ("其他", "grid"),
	"cash": ("现金", "muted"),
}
# The rail left of the rows: a bar in the kind's colour, its name, share of the portfolio and day.
HOLDING_RAIL_W = 46
# A row's weight bar is filled in its kind's colour. An ink tick marks where its weight stood at
# the window's start (from the window's price change, at today's shares) once it has moved by
# WEIGHT_DRIFT_MIN points: past the bar's end for a position that grew, beyond it over an
# outline of the lost share for one that shrank.
WEIGHT_DRIFT_MIN = 0.3
# The 52W column (in place of the share count): the year's range as a track, the price a dot on it
# and the analysts' mean target a triangle above it in its rating's colour (key of the palette).
RATING_COLOURS = {"strong_buy": "malachite", "buy": "malachite", "hold": "accent_gold", "underperform": "cinnabar",
	"sell": "cinnabar"}
# The HOLDINGS title row lists the holdings' ex-dividend dates (除息) within EVENT_DAYS behind a solid
# pill, each holding by its logo and symbol (coming earnings are Money Radar's to show).
EVENT_DAYS = 30
EVENT_KINDS = (("ex_dividend_date", "除息", "malachite"),)
# The week's SEC filings (sec_filings.py) follow as their own pill, each holding by its form
# (8-K, 季报, 年报, 内部人) in place of a date.
FILING_EVENT = ("公告", "accent_blue")
EVENT_LOGO_SIZE = 14
# A row's trend ends on a gold star at the window's high and a ring at its low (within
# EXTREME_SLACK percent).
EXTREME_SLACK = 0.3
# The holdings' insider trading and short interest (market_signals.py) follow the title row's dates
# and filings as two more pills: 内部人3月 with each holding's open-market buys (买) and sells (卖)
# of the past three months, the busiest first; 空头 with the change of its short interest on the
# report before, the largest moves first (SHORT_CHANGE_MIN percent or more); SIGNAL_ENTRIES of each
# at most. With such a note to show, the status on the row's right is cut to its figures
# (N POS, the day's risers and fallers by their arrows) to make their room: the window it also
# named stands on the trend card and over the trend column.
MARKET_SIGNALS_CACHE_LEAF = "market_signals"
INSIDER_SIGNAL = ("内部人3月", "accent_orange")
SHORT_SIGNAL = ("空头", "cinnabar")
SHORT_CHANGE_MIN, SIGNAL_ENTRIES = 5.0, 2

_LEGACY_STOCK_COLORS = {
	"mode": "day",
	"white": WHITE,
	"paper": PAPER,
	"panel": PANEL,
	"panel_blue": PANEL_BLUE,
	"panel_gold": PANEL_GOLD,
	"ink": INK,
	"muted": MUTED,
	"grid": GRID,
	"border": BORDER,
	"accent_blue": ACCENT_BLUE,
	"accent_gold": ACCENT_GOLD,
	"accent_orange": ACCENT_ORANGE,
	"cinnabar": CINNABAR,
	"malachite": MALACHITE,
	"chart_marker_green": CHART_MARKER_GREEN,
	"shadow": ACCENT_ORANGE,
	"frame_gold": ACCENT_GOLD,
	"frame_light": (255, 226, 142),
	"frame_shade": (248, 148, 35),
	"coin_gold": COIN_GOLD,
	"currency_gold": (180, 125, 20),
}
_ACTIVE_STOCK_COLORS = ContextVar("stocktracker_render_colors", default=None)


def _rgb(value, fallback):
	if isinstance(value, (list, tuple)) and len(value) == 3:
		try:
			channels = tuple(int(channel) for channel in value)
		except (TypeError, ValueError):
			return fallback
		if all(0 <= channel <= 255 for channel in channels):
			return channels
	return fallback


def _blend_rgb(foreground, background, amount):
	amount = min(max(float(amount), 0.0), 1.0)
	return tuple(
		int(round(foreground[index] * amount + background[index] * (1.0 - amount)))
		for index in range(3)
	)


def _stock_render_colors(theme_context):
	if not isinstance(theme_context, Mapping):
		return _LEGACY_STOCK_COLORS
	mode = "night" if str(theme_context.get("mode") or "").strip().lower() == "night" else "day"
	if mode == "day":
		return _LEGACY_STOCK_COLORS
	canonical = get_theme_palette(mode)
	supplied = theme_context.get("palette")
	if isinstance(supplied, Mapping):
		for role in ("background", "panel", "ink", "muted", "rule", "accent"):
			canonical[role] = _rgb(supplied.get(role), canonical[role])
	background = canonical["background"]
	panel = canonical["panel"]
	ink = canonical["ink"]
	muted = canonical["muted"]
	rule = canonical["rule"]
	accent = canonical["accent"]
	# Keep small data marks bright enough for colour e-paper while toning down the wide
	# comic-frame bands. Gold and orange stay distinct for bonds and mobility holdings.
	gold = (226, 177, 96)
	orange = (235, 146, 88)
	green = (130, 210, 155)
	red = (255, 116, 108)
	return {
		"mode": mode,
		"white": panel,
		"paper": background,
		"panel": panel,
		"panel_blue": _blend_rgb(accent, panel, 0.07),
		"panel_gold": _blend_rgb(gold, panel, 0.07),
		"ink": ink,
		"muted": muted,
		"grid": rule,
		"border": _blend_rgb(ink, panel, 0.38),
		"accent_blue": accent,
		"accent_gold": gold,
		"accent_orange": orange,
		"cinnabar": red,
		"malachite": green,
		"chart_marker_green": green,
		"shadow": _blend_rgb(gold, background, 0.17),
		"frame_gold": _blend_rgb(gold, panel, 0.48),
		"frame_light": _blend_rgb(gold, panel, 0.65),
		"frame_shade": _blend_rgb(gold, panel, 0.32),
		"coin_gold": gold,
		"currency_gold": (239, 194, 111),
	}


def _active_stock_colors():
	return _ACTIVE_STOCK_COLORS.get() or _LEGACY_STOCK_COLORS

_yf = None


def _load_yfinance():
	global _yf
	if _yf is None:
		import yfinance as yf
		_yf = yf
	return _yf


class _SimpleIloc:
	def __init__(self, values):
		self.values = values

	def __getitem__(self, index):
		return self.values[index]


class _SimpleCloseSeries:
	def __init__(self, values, index):
		self.values = list(values)
		self.index = list(index)
		self.iloc = _SimpleIloc(self.values)
		self.empty = len(self.values) == 0

	def dropna(self):
		pairs = [(index, value) for index, value in zip(self.index, self.values) if value is not None]
		return _SimpleCloseSeries([value for _, value in pairs], [index for index, _ in pairs])


class _SimpleLoc:
	def __init__(self, values):
		self.values = values

	def __getitem__(self, key):
		date_key, column = key
		if column != "Close":
			raise KeyError(column)
		return self.values[date_key]

	def __setitem__(self, key, value):
		date_key, column = key
		if column != "Close":
			raise KeyError(column)
		self.values[date_key] = value


class _SimpleHistory:
	def __init__(self, points):
		self.index = [date_key for date_key, _close in points]
		self.loc = _SimpleLoc({date_key: close for date_key, close in points})
		self.columns = ["Close"]
		self.empty = len(points) == 0

	def __getitem__(self, key):
		if key != "Close":
			raise KeyError(key)
		return _SimpleCloseSeries([self.loc.values[index] for index in self.index], self.index)

	def copy(self):
		return _SimpleHistory([(index, self.loc.values[index]) for index in self.index])


class StockTracker(RefreshOnDisplayPresentationMixin, BasePlugin):

	"""Stock portfolio tracker plugin for InkyPi"""

	# Constants for improved code readability
	CARD_HEIGHT_RATIO = 0.22
	CARD_WIDTH_RATIO = 0.42
	CHART_MARGIN_RATIO = 0.15
	DEFAULT_TICKER_NAME_MAX_LENGTH = 25
	_holding_logo_cache = {}
	_header_logo_cache = {}
	_section_wordmark_cache = {}

	def render_cached_display(self, settings, device_config, *, resolved_theme_context):
		"""The dashboard redrawn from the last refresh's source cache just before it goes on screen
		(the theme-only path: no provider, no history or cache write). The page refreshes its data
		once a day after the close, so a new release's layout shows on the next display turn rather
		than the next day."""
		return self.render_themed_image(settings, device_config, theme_render_only=True,
										resolved_theme_context=resolved_theme_context)

	def generate_image(self, settings, device_config):

		"""Generate stock portfolio dashboard"""
		settings = settings or {}
		dimensions = self.get_dimensions(device_config)
		theme_context = settings.get("_inkypi_theme")
		if not isinstance(theme_context, Mapping):
			theme_context = self.resolve_theme(settings, device_config)

		data_provider = self._data_provider(settings)
		portfolio_meta = self._portfolio_meta_from_settings(settings)
		if data_provider == "robinhood_mcp":
			period = settings.get("period", "1mo")
			account_hash = str(settings.get("robinhood_account_hash") or "").strip().lower()
			if not account_hash:
				raise RuntimeError("Robinhood official MCP requires robinhood_account_hash")
			holdings = [(f"ROBINHOOD-MCP-{account_hash}", 0.0)]
		else:
			period, holdings = self._portfolio_holdings_from_settings(settings)
		source_key = self._source_cache_key(period, holdings, portfolio_meta, data_provider)
		theme_render_only = self._enabled(settings.get("_theme_render_only"))
		incomplete = False
		if not theme_render_only:
			if data_provider == "robinhood_mcp":
				try:
					stock_data, portfolio_meta = self._fetch_robinhood_mcp_data(settings)
				except TaskCancelled:
					raise
				except Exception as e:
					raise RuntimeError(f"Robinhood official MCP refresh failed: {str(e)}") from e
			else:
				massive_client = self._massive_client(device_config, data_provider)
				stock_data = []
				for ticker, share_count in holdings:
					try:
						data = self._fetch_stock_data(
							ticker,
							share_count,
							period,
							data_provider=data_provider,
							massive_client=massive_client,
						)
						if data:
							stock_data.append(data)
					except TaskCancelled:
						raise
					except Exception as e:
						raise RuntimeError(f"Error fetching {ticker}: {str(e)}")
				incomplete = not self._complete_quotes(holdings, stock_data)

		if theme_render_only or incomplete:
			cached = self._read_source_cache(source_key)
			if cached is None or (data_provider != "robinhood_mcp"
								  and not self._complete_quotes(holdings, cached["stock_data"])):
				if incomplete:
					raise RuntimeError("Incomplete portfolio quotes and no matching complete snapshot")
				raise RuntimeError("Theme-only redraw requires a matching StockTracker source cache.")
			stock_data = cached["stock_data"]
			history_points = cached["history_points"]
			updated_at = cached["generated_at"]
			portfolio_meta = cached.get("portfolio_meta") or portfolio_meta
		else:
			stock_data.extend(self._portfolio_meta_rows(portfolio_meta, stock_data))
			if not stock_data:
				raise RuntimeError("No valid stock data retrieved")
			self._attach_fundamentals(stock_data)
			self._publish_holdings_context(stock_data)
			updated_at = datetime.now()
			history_points = self._record_portfolio_snapshot(
				stock_data,
				now=updated_at,
				account_value_override=portfolio_meta.get("account_value"),
			)
			self._write_source_cache(
				source_key,
				stock_data,
				history_points,
				updated_at,
				portfolio_meta,
			)

		account_value_override = portfolio_meta.get("account_value")
		image = self._create_dashboard(
			stock_data,
			dimensions,
			history_points,
			tracking_window_label=self._tracking_window_label(period),
			tracking_period=period,
			holdings_pin_symbols=self._symbols_setting(settings.get("holdings_pin_symbols")),
			holdings_sink_symbols=self._symbols_setting(settings.get("holdings_sink_symbols")),
			account_value_override=account_value_override,
			header_brand=self._header_brand_from_settings(settings, portfolio_meta),
			ticker_theme=settings.get("ticker_theme", "auto"),
			theme_context=theme_context,
			updated_at=updated_at,
			portfolio_meta=portfolio_meta,
			holdings_order=settings.get("holdings_order") or "smart",
			stale_quotes=incomplete,
			now=datetime.now(),
		)
		if hasattr(image, "info"):
			if incomplete:
				image.info["inkypi_skip_cache"] = True
				return attach_source_provenance(image, SourceProvenance.STALE_CACHE, detail="incomplete_quotes")
			provenance = SourceProvenance.LIVE
			if theme_render_only:
				fresh = datetime.now() - updated_at <= SNAPSHOT_FRESH
				provenance = SourceProvenance.FRESH_CACHE if fresh else SourceProvenance.STALE_CACHE
			return attach_source_provenance(image, provenance)
		return image

	@staticmethod
	def _complete_quotes(holdings, rows):
		"""Match even repeated tickers to the requested lots before publishing a portfolio total."""
		try:
			expected = sorted((symbol.upper(), round(float(shares), 8)) for symbol, shares in holdings)
			actual = []
			for row in rows:
				if row.get("is_cash"):
					continue
				price, value = float(row["price"]), float(row["total_value"])
				if not math.isfinite(price) or price <= 0 or not math.isfinite(value):
					return False
				actual.append((str(row["symbol"]).upper(), round(float(row["shares"]), 8)))
			return bool(expected) and expected == sorted(actual)
		except (KeyError, ValueError, TypeError, OverflowError):
			return False

	def _attach_fundamentals(self, stock_data):
		"""Each holding's 52-week range, ex-dividend date and analyst view: Yahoo's
		info already carries them; other rows get them from fundamentals.py's per-symbol cache. A
		failure only leaves those marks off the table."""
		try:
			directory = self.cache_dir(leaf=FUNDAMENTALS_CACHE_LEAF, create=True)
			fundamentals.attach(stock_data, directory, context=task_context_or_default(timeout_seconds=30))
		except TaskCancelled:
			raise
		except (OSError, ValueError, TypeError) as error:
			logging.warning(f"Holding fundamentals unavailable: {type(error).__name__}: {error}")
		try:
			directory = self.cache_dir(leaf=SEC_FILINGS_CACHE_LEAF, create=True)
			sec_filings.attach(stock_data, directory, context=task_context_or_default(timeout_seconds=30))
		except TaskCancelled:
			raise
		except (OSError, ValueError, TypeError) as error:
			logging.warning(f"Holding SEC filings unavailable: {type(error).__name__}: {error}")
		# Insider trading and short interest, a few holdings a refresh (market_signals.py).
		try:
			directory = self.cache_dir(leaf=MARKET_SIGNALS_CACHE_LEAF, create=True)
			market_signals.attach(stock_data, directory, context=task_context_or_default(timeout_seconds=30))
		except TaskCancelled:
			raise
		except (OSError, ValueError, TypeError) as error:
			logging.warning(f"Holding insider and short interest unavailable: {type(error).__name__}: {error}")

	def _publish_holdings_context(self, stock_data):
		"""Share only the held ticker symbols (largest first) so Money Radar can follow the portfolio."""
		equities = [data for data in stock_data if not self._is_cash_holding(data)]
		equities.sort(key=lambda data: -self._finite_float(data.get("total_value")))
		symbols = [str(data.get("symbol") or "").strip().upper() for data in equities]
		symbols = [symbol for symbol in dict.fromkeys(symbols) if symbol]
		if symbols:
			write_context(
				"stocktracker",
				{"kind": "portfolio_symbols", "source": "Stock Tracker", "symbols": symbols[:20],
				 "summary": f"{len(symbols)} holdings"},
				ttl_seconds=7 * 86400,
			)

	@staticmethod
	def _enabled(value):
		if isinstance(value, bool):
			return value
		return str(value or "").strip().lower() in {"1", "true", "yes", "on"}

	@staticmethod
	def _source_cache_key(period, holdings, portfolio_meta, data_provider):
		payload = {
			"schema": SOURCE_CACHE_SCHEMA_VERSION,
			"period": str(period or ""),
			"holdings": [
				[str(symbol or "").upper(), round(float(shares), 8)]
				for symbol, shares in holdings
			],
			"portfolio_meta": {
				**{
					key: portfolio_meta.get(key)
					for key in ("account_value", "cash_balance", "buying_power")
					if portfolio_meta.get(key) is not None
				},
				"currency": str(portfolio_meta.get("currency") or "USD").strip().upper() or "USD",
			},
			"data_provider": str(data_provider or "auto"),
		}
		encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
		return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:24]

	def _source_cache_file(self, source_key, *, create):
		return self.cache_dir(leaf=SOURCE_CACHE_LEAF, create=create) / f"{source_key}.json"

	@staticmethod
	def _source_cache_in_use(path):
		"""Count the snapshot as used now. It is written once a day and read on every display turn,
		and the cache drops its least recently used files first: read and written straight on disk
		it was never seen in use, and on 2026-11-25 it was dropped when the cache filled, so every
		display turn failed until the next day's refresh wrote it again."""
		try:
			if path.is_file() and not path.is_symlink():
				cache_namespace_for_directory(path.parent).get_path(path.name)
		except (OSError, CacheError, ValueError):
			pass

	@staticmethod
	def _serialized_history(history):
		if history is None or getattr(history, "empty", True):
			return []
		points = []
		for date_key in list(getattr(history, "index", [])):
			try:
				close = float(history.loc[date_key, "Close"])
			except (KeyError, TypeError, ValueError, IndexError):
				continue
			if math.isfinite(close):
				points.append([str(date_key), close])
		return points

	@classmethod
	def _serialized_stock_data(cls, stock_data):
		serialized = []
		for item in stock_data:
			record = {}
			for key, value in item.items():
				if key == "history":
					record[key] = cls._serialized_history(value)
				elif value is None or isinstance(value, (str, int, float, bool)):
					record[key] = value
				elif isinstance(value, (list, tuple)) and len(value) == 3:
					record[key] = list(value)
				elif isinstance(value, Mapping):
					record[key] = {str(name): field for name, field in value.items()
								   if field is None or isinstance(field, (str, int, float, bool))}
				else:
					record[key] = str(value)
			serialized.append(record)
		return serialized

	@staticmethod
	def _rehydrated_stock_data(raw_stock_data):
		if not isinstance(raw_stock_data, list) or not raw_stock_data:
			return None
		stock_data = []
		for raw in raw_stock_data:
			if not isinstance(raw, dict) or not str(raw.get("symbol") or "").strip():
				return None
			record = dict(raw)
			points = record.get("history")
			if not isinstance(points, list):
				return None
			clean_points = []
			for point in points:
				if not isinstance(point, (list, tuple)) or len(point) != 2:
					continue
				try:
					close = float(point[1])
				except (TypeError, ValueError):
					continue
				if math.isfinite(close):
					clean_points.append((str(point[0]), close))
			if not clean_points:
				return None
			record["history"] = _SimpleHistory(clean_points)
			for color_key in ("change_text_color", "indicator_color"):
				if isinstance(record.get(color_key), list):
					record[color_key] = _rgb(record[color_key], MUTED)
			stock_data.append(record)
		return stock_data

	def _write_source_cache(self, source_key, stock_data, history_points, generated_at, portfolio_meta=None):
		path = self._source_cache_file(source_key, create=True)
		payload = {
			"schema": SOURCE_CACHE_SCHEMA_VERSION,
			"cache_key": source_key,
			"generated_at": generated_at.isoformat(),
			"stock_data": self._serialized_stock_data(stock_data),
			"history_points": [
				point
				for point in (
					self._normalize_portfolio_history_entry(item)
					for item in (history_points or [])
				)
				if point
			],
			"portfolio_meta": {
				key: value
				for key, value in (portfolio_meta or {}).items()
				if value is None or isinstance(value, (str, int, float, bool))
			},
		}
		temp = path.with_suffix(path.suffix + ".tmp")
		try:
			temp.write_text(
				json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(",", ":")),
				encoding="utf-8",
			)
			os.replace(temp, path)
			self._source_cache_in_use(path)
		except Exception as e:
			logging.warning(f"Could not write StockTracker source cache: {type(e).__name__}: {e}")
			try:
				temp.unlink(missing_ok=True)
			except Exception:
				pass

	def _read_source_cache(self, source_key):
		path = self._source_cache_file(source_key, create=False)
		try:
			payload = json.loads(path.read_text(encoding="utf-8"))
		except Exception:
			return None
		if (
			payload.get("schema") != SOURCE_CACHE_SCHEMA_VERSION
			or payload.get("cache_key") != source_key
		):
			return None
		stock_data = self._rehydrated_stock_data(payload.get("stock_data"))
		if not stock_data:
			return None
		history_points = [
			point
			for point in (
				self._normalize_portfolio_history_entry(item)
				for item in (payload.get("history_points") or [])
			)
			if point
		]
		try:
			generated_at = datetime.fromisoformat(str(payload.get("generated_at") or ""))
		except ValueError:
			return None
		self._source_cache_in_use(path)
		return {
			"stock_data": stock_data,
			"history_points": history_points,
			"generated_at": generated_at,
			"portfolio_meta": payload.get("portfolio_meta")
			if isinstance(payload.get("portfolio_meta"), dict)
			else {},
		}

	def _portfolio_holdings_from_settings(self, settings):
		period = settings.get('period', '1mo')
		csv_paths = [
			str(value).strip()
			for value in (
				settings.get('portfolio_csv_path'),
				settings.get('portfolio_csv_file'),
			)
			if str(value or '').strip()
		]
		first_error = None
		if csv_paths:
			for csv_path in dict.fromkeys(csv_paths):
				try:
					resolved_path = self._resolve_portfolio_csv_path(csv_path)
				except RuntimeError as error:
					if first_error is None:
						first_error = error
					continue
				return period, self._load_portfolio_csv(resolved_path)

		try:
			tickers_str = settings.get('tickers', '').strip()
			shares_str = settings.get('shares', '').strip()

			if not tickers_str or not shares_str:
				if first_error is not None:
					raise first_error
				raise RuntimeError("Please provide both tickers and shares, or upload a portfolio CSV")

			tickers = [t.strip().upper() for t in tickers_str.split(',') if t.strip()]
			shares = [float(s.strip()) for s in shares_str.split(',') if s.strip()]

			if len(tickers) != len(shares):
				raise RuntimeError("Number of tickers and shares must match")

			return period, list(zip(tickers, shares))
		except ValueError as e:
			raise RuntimeError(f"Invalid input format: {str(e)}")

	@staticmethod
	def _data_provider(settings):
		provider = str((settings or {}).get("data_provider") or "auto").strip().lower()
		return provider if provider in {"auto", "massive", "yfinance", "robinhood_mcp"} else "auto"

	def _massive_client(self, device_config, data_provider):
		if data_provider in {"yfinance", "robinhood_mcp"}:
			return None
		api_key = load_massive_api_key(device_config)
		if not api_key:
			return None
		return MassiveMarketData(api_key)

	def _fetch_robinhood_mcp_data(self, settings):
		account_hash = str(settings.get("robinhood_account_hash") or "").strip().lower()
		token_path = str(settings.get("robinhood_token_path") or "").strip() or None
		period = str(settings.get("period") or "1mo").strip() or "1mo"
		snapshot = RobinhoodMCPClient(token_path=token_path).fetch_snapshot(
			account_hash,
			period=period,
		)
		quotes = snapshot.get("quotes") or {}
		histories = snapshot.get("histories") or {}
		quote_times = [
			str((quotes.get(str(position.get("symbol") or "").strip().upper()) or {}).get("timestamp") or "").strip()
			for position in snapshot.get("positions") or []
		]
		if not quote_times or any(not quote_time for quote_time in quote_times):
			raise RuntimeError("Missing official Robinhood quote timestamp for held position")
		# Dated by the market's day: Friday's last extended trade is stamped Saturday in UTC.
		newest_quote = max(quote_times)
		market_time = self._market_time(newest_quote)
		current_history_key = f"current:{market_time.isoformat() if market_time else newest_quote}"
		stock_data = []
		for position in snapshot.get("positions") or []:
			symbol = str(position.get("symbol") or "").strip().upper()
			shares = float(position.get("quantity"))
			quote = quotes.get(symbol)
			if not isinstance(quote, dict):
				raise RuntimeError(f"Missing official Robinhood quote for {symbol}")
			current_price = float(quote["price"])
			previous_close = float(quote["previous_close"])
			quote_time = str(quote.get("timestamp") or "").strip()
			if not quote_time:
				raise RuntimeError(f"Missing official Robinhood quote timestamp for {symbol}")
			change = current_price - previous_close
			change_percent = (change / previous_close) * 100 if previous_close else 0.0
			history_points = histories.get(symbol)
			if not isinstance(history_points, list) or len(history_points) < 2:
				# Too new for a window (the client has said which). The row keeps its quote and
				# its day; its window reads "-" and the curve carries it at this price.
				history_points = []
			history = _SimpleHistory(
				[(str(timestamp), float(close)) for timestamp, close in history_points]
				+ [(current_history_key, current_price)]
			)
			stock_data.append(
				{
					"symbol": symbol,
					"name": symbol,
					"price": current_price,
					"regular_price": previous_close,
					"change": change,
					"change_percent": change_percent,
					"shares": shares,
					"total_value": current_price * shares,
					"total_change": change * shares,
					"history": history,
					"quote_source": "robinhood_extended"
					if quote.get("extended_hours")
					else "robinhood_realtime",
					"quote_time": quote_time,
					"extended_hours": bool(quote.get("extended_hours")),
					"data_provider": "robinhood_mcp",
				}
			)
		if not stock_data:
			raise RuntimeError("Robinhood official MCP returned no equity positions")
		portfolio_meta = snapshot.get("portfolio_meta")
		if not isinstance(portfolio_meta, dict):
			raise RuntimeError("Robinhood official MCP returned no portfolio metadata")
		portfolio_meta = dict(portfolio_meta)
		portfolio_meta["official_mcp"] = True
		return stock_data, portfolio_meta

	def _resolve_portfolio_csv_path(self, csv_path):
		csv_path = os.path.expanduser(str(csv_path).strip())
		if os.path.isabs(csv_path):
			resolved_path = csv_path
		else:
			candidates = [
				os.path.abspath(csv_path),
				os.path.abspath(os.path.join(os.path.dirname(__file__), csv_path)),
				os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", csv_path)),
			]
			resolved_path = next((path for path in candidates if os.path.isfile(path)), candidates[0])

		if not os.path.isfile(resolved_path):
			raise RuntimeError(f"Portfolio CSV not found: {resolved_path}")
		return resolved_path

	@staticmethod
	def _csv_key(value):
		return ''.join(ch for ch in str(value).lower() if ch.isalnum())

	@staticmethod
	def _csv_value(row, field_names):
		for field_name in field_names:
			value = row.get(field_name)
			if value not in (None, ''):
				return str(value).strip()
		return ''

	@staticmethod
	def _parse_csv_number(value):
		text = str(value or '').strip()
		if not text:
			return None
		negative = text.startswith('(') and text.endswith(')')
		text = text.strip('()').replace('$', '').replace(',', '').replace('%', '').strip()
		try:
			number = float(text)
		except ValueError:
			return None
		return -number if negative else number

	@staticmethod
	def _clean_csv_symbol(value):
		symbol = str(value or '').strip().upper()
		if not symbol or symbol.lower() in CASH_SYMBOLS:
			return ''
		return symbol

	def _signed_csv_quantity(self, row, quantity):
		action_text = ' '.join(
			self._csv_value(row, (field_name,)).lower()
			for field_name in CSV_ACTION_FIELDS
			if self._csv_value(row, (field_name,))
		)
		if any(hint in action_text for hint in CSV_NEGATIVE_ACTION_HINTS):
			return -abs(quantity)
		if any(hint in action_text for hint in CSV_POSITIVE_ACTION_HINTS):
			return abs(quantity)
		if self._csv_value(row, ("transcode",)).upper() == "SPL":
			return abs(quantity)
		return quantity

	def _load_portfolio_csv(self, csv_path):
		holdings = {}
		order = []
		with open(csv_path, newline='', encoding='utf-8-sig') as csv_file:
			reader = csv.DictReader(csv_file)
			if not reader.fieldnames:
				raise RuntimeError("Portfolio CSV is missing a header row")

			for raw_row in reader:
				row = {self._csv_key(key): value for key, value in raw_row.items()}
				symbol = self._clean_csv_symbol(self._csv_value(row, CSV_SYMBOL_FIELDS))
				quantity = self._parse_csv_number(self._csv_value(row, CSV_SHARE_FIELDS))
				if not symbol or quantity is None:
					continue

				quantity = self._signed_csv_quantity(row, quantity)
				if symbol not in holdings:
					holdings[symbol] = 0.0
					order.append(symbol)
				holdings[symbol] += quantity

		result = [(symbol, holdings[symbol]) for symbol in order if holdings[symbol] > 0.0001]
		if not result:
			raise RuntimeError("No positive stock holdings found in portfolio CSV")
		return result

	def _fetch_extended_quote(self, stock, ticker):
		try:
			extended_hist = stock.history(
				period=EXTENDED_HISTORY_PERIOD,
				interval=EXTENDED_HISTORY_INTERVAL,
				prepost=True,
			)
		except TaskCancelled:
			raise
		except Exception as e:
			logging.warning(f"Extended-hours quote unavailable for {ticker}: {type(e).__name__}: {e}")
			return None

		if getattr(extended_hist, "empty", True):
			return None
		if "Close" not in getattr(extended_hist, "columns", []):
			return None

		closes = extended_hist["Close"].dropna()
		if getattr(closes, "empty", True):
			return None

		return {
			"price": float(closes.iloc[-1]),
			"timestamp": closes.index[-1] if len(closes.index) else None,
		}

	@staticmethod
	def _history_with_latest_close(hist, latest_price):
		try:
			updated_hist = hist.copy()
			updated_hist.loc[updated_hist.index[-1], "Close"] = float(latest_price)
			return updated_hist
		except Exception as e:
			logging.warning(f"Unable to apply latest quote to trend history: {type(e).__name__}: {e}")
			return hist

	def _fetch_stock_data(self, ticker, shares, period, data_provider="yfinance", massive_client=None):

		"""Fetch stock data using yfinance with proper error handling"""

		if data_provider in {"auto", "massive"}:
			massive_data = self._fetch_massive_stock_data(ticker, shares, period, massive_client)
			if massive_data:
				return massive_data
			if data_provider == "massive":
				return None

		try:
			yf = _load_yfinance()
			stock = yf.Ticker(ticker)
			hist = stock.history(period=period)

			if hist.empty:
				# Intraday periods (e.g. '1d') return no data outside market hours.
				# Fall back to 5 trading days of daily candles which are always available.
				logging.warning(
					f"No data for {ticker} with period={period}, retrying with period='5d', interval='1d'"
				)
				hist = stock.history(period='5d', interval='1d')

			if hist.empty:
				logging.warning(f"No historical data available for ticker: {ticker}")
				return None

			# Safely access stock info with explicit error handling
			# yfinance may fail when fetching info due to network issues or invalid responses
			try:
				info = stock.info
				# Validate that info is a dictionary
				if not isinstance(info, dict):
					logging.warning(f"Invalid info response for {ticker}: expected dict, got {type(info)}")
					info = {}
			except Exception as e:
				# Catch any error from yfinance when accessing info
				# This includes JSONDecodeError wrapped by yfinance, network errors, etc.
				logging.error(f"Error fetching info for {ticker}: {type(e).__name__}: {e}", exc_info=True)
				info = {}

			regular_price = float(hist['Close'].iloc[-1])
			current_price = regular_price
			quote_source = "historical_close"
			quote_time = hist.index[-1] if len(hist.index) else None
			extended_quote = self._fetch_extended_quote(stock, ticker)
			if extended_quote:
				current_price = extended_quote["price"]
				quote_source = "extended_1m"
				quote_time = extended_quote["timestamp"]

			prev_price = float(hist['Close'].iloc[0])
			change = current_price - prev_price
			change_percent = (change / prev_price) * 100 if prev_price != 0 else 0
			history = self._history_with_latest_close(hist, current_price)

			return {
				'symbol': ticker,
				'name': info.get('shortName', ticker),
				'price': current_price,
				'regular_price': regular_price,
				'change': change,
				'change_percent': change_percent,
				'shares': shares,
				'total_value': current_price * shares,
				'total_change': change * shares,
				'history': history,
				'quote_source': quote_source,
				'quote_time': quote_time,
				'extended_hours': quote_source == "extended_1m",
				'data_provider': "yfinance",
				**fundamentals.from_yfinance_info(info),
			}
		except Exception as e:
			# Log detailed error information for debugging
			logging.error(f"Failed to fetch data for {ticker}: {type(e).__name__}: {e}", exc_info=True)
			# Re-raise the original exception so that callers can handle or wrap it as needed
			raise

	def _fetch_massive_stock_data(self, ticker, shares, period, massive_client=None):
		if massive_client is None:
			return None
		for massive_symbol in massive_ticker_candidates(ticker):
			try:
				bars = massive_client.fetch_daily_bars(massive_symbol, period=period)
			except MassiveMarketDataError as e:
				logging.warning(f"Massive data unavailable for {ticker}/{massive_symbol}: {type(e).__name__}: {e}")
				continue
			if not bars:
				continue

			points = [(bar.date or str(index), float(bar.close)) for index, bar in enumerate(bars)]
			hist = _SimpleHistory(points)
			if hist.empty:
				continue

			info = {}
			try:
				info = massive_client.fetch_ticker_details(massive_symbol)
			except MassiveMarketDataError as e:
				logging.warning(f"Massive ticker details unavailable for {ticker}: {type(e).__name__}: {e}")

			regular_price = float(hist['Close'].iloc[-1])
			current_price = regular_price
			prev_price = float(hist['Close'].iloc[0])
			change = current_price - prev_price
			change_percent = (change / prev_price) * 100 if prev_price != 0 else 0

			return {
				'symbol': ticker,
				'name': info.get('name') or info.get('ticker') or ticker,
				'price': current_price,
				'regular_price': regular_price,
				'change': change,
				'change_percent': change_percent,
				'shares': shares,
				'total_value': current_price * shares,
				'total_change': change * shares,
				'history': hist,
				'quote_source': "massive_daily",
				'quote_time': hist.index[-1] if len(hist.index) else None,
				'extended_hours': False,
				'data_provider': "massive",
				'massive_symbol': massive_symbol,
			}
		return None

	def _font(self, size, bold=False):
		font_size = int(size)
		font_name = "Jost-SemiBold.ttf" if bold else "Jost.ttf"
		font_paths = [
			os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "static", "fonts", font_name)),
			"/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
			"/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
		]
		try:
			for font_path in font_paths:
				if os.path.isfile(font_path):
					return load_font(font_path, font_size)
			font = get_font("Jost", font_size, "bold" if bold else "normal")
			if font:
				return font
		except Exception as e:
			logging.warning(f"Falling back to default font: {e}")
		return ImageFont.load_default()

	@staticmethod
	def _text_width(draw, text, font):
		return text_width(draw, str(text), font)

	@staticmethod
	def _centered_text_y(draw, text, font, center_y):
		bbox = draw.textbbox((0, 0), str(text), font=font)
		return int(round(center_y - (bbox[3] - bbox[1]) / 2 - bbox[1]))

	def _fit_font(self, draw, text, max_width, start_size, bold=False, min_size=10):
		size = int(start_size)
		while size > min_size:
			font = self._font(size, bold)
			if self._text_width(draw, text, font) <= max_width:
				return font
			size -= 1
		return self._font(min_size, bold)

	@staticmethod
	def _money(value, decimals=2):
		return f"${value:,.{decimals}f}"

	@staticmethod
	def _change_text(value, percent):
		return f"{value:+,.2f} ({percent:+.2f}%)"

	@staticmethod
	def _tracking_window_label(period):
		period_labels = {
			"1d": "TODAY",
			"5d": "LAST WEEK",
			"1mo": "LAST MONTH",
			"3mo": "3 MONTHS",
			"6mo": "6 MONTHS",
			"1y": "1 YEAR",
			"ytd": "YTD",
			"max": "MAX",
		}
		period_key = str(period or "").strip()
		if not period_key:
			return None
		window = period_labels.get(period_key, period_key.upper())
		return f"WINDOW: {window}"

	@staticmethod
	def _symbols_setting(value):
		if value is None:
			return []
		if isinstance(value, (list, tuple, set)):
			candidates = value
		else:
			candidates = str(value).replace("\n", ",").replace(";", ",").split(",")
		return [str(symbol).strip().upper() for symbol in candidates if str(symbol).strip()]

	def _portfolio_meta_from_settings(self, settings):
		settings = settings or {}
		return {
			"cash_balance": self._number_setting(settings, "cash_balance", "cash"),
			"buying_power": self._number_setting(settings, "buying_power"),
			"pending_deposits": self._number_setting(settings, "pending_deposits"),
			"account_value": self._number_setting(settings, "account_value", "portfolio_value", "total_value"),
			"currency": str(settings.get("currency") or "USD").strip().upper() or "USD",
		}

	def _number_setting(self, settings, *keys):
		for key in keys:
			number = self._parse_csv_number(settings.get(key))
			if number is not None and math.isfinite(number):
				return number
		return None

	def _header_brand_from_settings(self, settings, portfolio_meta=None):
		settings = settings or {}
		portfolio_meta = portfolio_meta or {}
		explicit = str(settings.get("header_brand") or settings.get("brokerage_brand") or "").strip().lower()
		if explicit in ("robinhood", "rh"):
			return "robinhood"
		if explicit in ("none", "off", "stocktracker"):
			return None
		if self._data_provider(settings) == "robinhood_mcp":
			return "robinhood"

		csv_path = str(settings.get("portfolio_csv_file") or settings.get("portfolio_csv_path") or "").lower()
		if "robinhood" in csv_path:
			return "robinhood"
		if portfolio_meta.get("buying_power") is not None or portfolio_meta.get("pending_deposits") is not None:
			return "robinhood"
		return None

	def _portfolio_meta_rows(self, portfolio_meta, stock_data):
		cash_balance = portfolio_meta.get("cash_balance")
		if cash_balance is None or abs(cash_balance) < 0.0001:
			return []

		buying_power = portfolio_meta.get("buying_power")
		currency = portfolio_meta.get("currency") or "USD"
		change_text = ""
		if buying_power is not None:
			change_text = f"BP {self._money(buying_power)}"

		return [
			{
				"symbol": "CASH",
				"name": "Cash",
				"price": 1.0,
				"regular_price": 1.0,
				"change": 0.0,
				"change_percent": 0.0,
				"shares": cash_balance,
				"total_value": cash_balance,
				"total_change": 0.0,
				"history": self._constant_value_history(stock_data),
				"quote_source": "account_cash",
				"extended_hours": False,
				"data_provider": "robinhood_mcp"
				if portfolio_meta.get("official_mcp")
				else "robinhood",
				"is_cash": True,
				"price_text": currency,
				"shares_text": "Cash",
				"change_text": change_text,
				"change_text_color": MUTED,
				"indicator_color": ACCENT_BLUE,
			}
		]

	def _constant_value_history(self, stock_data):
		for data in stock_data:
			history = data.get("history")
			if getattr(history, "empty", True):
				continue
			return _SimpleHistory([(date_key, 1.0) for date_key in history.index])

		today = datetime.now().strftime("%Y-%m-%d")
		return _SimpleHistory([(f"{today}-start", 1.0), (today, 1.0)])

	def _portfolio_series(self, stock_data, account_value_override=None):
		"""Today's holdings back-projected over the window: one total per date every holding has.

		A date missing from a holding that was already trading is left out for all of them. A
		holding first listed inside the window has no earlier dates to miss: before its first one
		it is carried at that day's close, as cash is carried at its balance. Left to the common
		dates alone, a holding in its first days cut the whole curve down to those days."""
		held = [
			data
			for data in stock_data
			if not getattr(data.get("history"), "empty", True)
		]
		if not held:
			return []
		# The longest history sets the dates (the first of them when several are as long).
		reference = max((data["history"] for data in held), key=lambda history: len(history.index))
		position = {date: index for index, date in enumerate(reference.index)}
		series = []
		for index, date in enumerate(reference.index):
			total = 0
			for data in held:
				history = data["history"]
				if date in history.index:
					close = history.loc[date, "Close"]
				elif index < position.get(history.index[0], -1):
					close = history.loc[history.index[0], "Close"]
				else:
					break
				total += float(close) * data["shares"]
			else:
				series.append((str(date), total))
		if account_value_override is not None and series:
			series[-1] = (series[-1][0], account_value_override)
		return series

	def _portfolio_values(self, stock_data, account_value_override=None):
		return [
			value
			for _date_key, value in self._portfolio_series(
				stock_data,
				account_value_override=account_value_override,
			)
		]

	@staticmethod
	def _history_cutoff_date(period, now):
		period = str(period or "1mo").strip().lower()
		if period == "ytd":
			return now.date().replace(month=1, day=1)
		days = {
			"1d": 1,
			"5d": 5,
			"1mo": 32,
			"3mo": 95,
			"6mo": 190,
			"1y": 370,
		}.get(period, 32)
		return (now - timedelta(days=days)).date()

	@staticmethod
	def _series_date(date_key):
		match = re.search(r"\d{4}-\d{2}-\d{2}", str(date_key or ""))
		if not match:
			return None
		try:
			return datetime.strptime(match.group(0), "%Y-%m-%d").date()
		except ValueError:
			return None

	def _portfolio_curve(
		self,
		stock_data,
		history_points=None,
		*,
		period="1mo",
		now=None,
		account_value_override=None,
	):
		now = now or datetime.now()
		official_series = self._portfolio_series(
			stock_data,
			account_value_override=account_value_override,
		)
		official_dates = [
			date
			for date in (self._series_date(date_key) for date_key, _value in official_series)
			if date is not None
		]
		cutoff = self._history_cutoff_date(period, now)
		earliest_official = min(official_dates) if official_dates else None
		local_by_date = {}
		local_on_official = {}
		for item in history_points or []:
			point = self._normalize_portfolio_history_entry(item)
			if point is None:
				continue
			point_date = self._series_date(point["date"])
			if point_date is None or point_date < cutoff:
				continue
			if earliest_official is not None and point_date >= earliest_official:
				local_on_official[point_date] = float(point["value"])
				continue
			local_by_date[point_date] = point
		supplemental = [local_by_date[date] for date in sorted(local_by_date)]
		if supplemental and official_series and not self._local_history_meets_official(
			official_series, local_on_official,
		):
			# Saved snapshots record the account as it was, while the official
			# series back-projects today's holdings and cash. Splice them only
			# when both agree on their first shared day, never across a jump.
			supplemental = []
		values = [float(point["value"]) for point in supplemental]
		values.extend(value for _date_key, value in official_series)
		return values, supplemental

	@classmethod
	def _local_history_meets_official(cls, official_series, local_on_official):
		for date_key, official_value in official_series:
			local_value = local_on_official.get(cls._series_date(date_key))
			if local_value is None:
				continue
			scale = max(abs(float(official_value)), 1.0)
			return abs(float(official_value) - local_value) / scale <= LOCAL_HISTORY_SEAM_TOLERANCE
		return False

	def _portfolio_curve_values(self, stock_data, history_points=None, **kwargs):
		values, _supplemental = self._portfolio_curve(stock_data, history_points, **kwargs)
		return values

	def _record_portfolio_snapshot(self, stock_data, now=None, account_value_override=None):
		now = now or datetime.now()
		snapshot = self._portfolio_snapshot(stock_data, now, account_value_override=account_value_override)
		history_path = self._portfolio_history_path(stock_data)
		current_history = self._read_portfolio_history(history_path)
		current_history = self._upsert_portfolio_snapshot(current_history, snapshot)
		try:
			self._write_portfolio_history(history_path, current_history)
		except Exception as e:
			logging.warning(f"Could not write stock portfolio history: {type(e).__name__}: {e}")
		imported_path = os.path.join(os.path.dirname(history_path), "imported-history.json")
		if os.path.abspath(imported_path) == os.path.abspath(history_path):
			return current_history
		combined = self._read_portfolio_history(imported_path)
		for point in current_history:
			combined = self._upsert_portfolio_snapshot(combined, point)
		return combined

	def _portfolio_totals(self, stock_data, account_value_override=None):
		calculated_value = sum(self._finite_float(data.get("total_value")) for data in stock_data)
		total_value = account_value_override if account_value_override is not None else calculated_value
		total_change = sum(self._finite_float(data.get("total_change")) for data in stock_data)
		base_value = total_value - total_change
		total_change_percent = (total_change / base_value) * 100 if base_value else 0
		total_change_percent = self._finite_float(total_change_percent)
		return total_value, total_change, total_change_percent

	def _portfolio_snapshot(self, stock_data, now, account_value_override=None):
		total_value, total_change, total_change_percent = self._portfolio_totals(
			stock_data,
			account_value_override=account_value_override,
		)
		return {
			"date": now.strftime("%Y-%m-%d"),
			"timestamp": now.isoformat(),
			"value": round(float(total_value), 4),
			"change": round(float(total_change), 4),
			"change_percent": round(float(total_change_percent), 4),
		}

	@staticmethod
	def _finite_float(value, default=0.0):
		try:
			number = float(value)
		except (TypeError, ValueError):
			return default
		return number if math.isfinite(number) else default

	def _portfolio_history_path(self, stock_data):
		explicit_file = os.getenv(PORTFOLIO_HISTORY_FILE_ENV)
		if explicit_file:
			explicit_file = os.path.expanduser(explicit_file)
			if not os.path.isabs(explicit_file) and os.getenv("INKYPI_DATA_DIR", "").strip():
				explicit_file = os.path.join(str(self.data_dir()), explicit_file)
			return os.path.abspath(explicit_file)

		history_dir = self.data_dir(
			env_var=PORTFOLIO_HISTORY_DIR_ENV,
			leaf="history",
			legacy_leaf=".stocktracker_history",
		)
		history_key = self._portfolio_history_key(stock_data)
		return os.path.abspath(os.path.join(str(history_dir), f"{history_key}.json"))

	@staticmethod
	def _portfolio_history_key(stock_data):
		holdings = [
			{
				"symbol": str(data.get("symbol", "")).upper(),
				"shares": 0.0 if data.get("is_cash") else round(float(data.get("shares", 0)), 6),
			}
			for data in stock_data
		]
		holdings.sort(key=lambda item: item["symbol"])
		payload = json.dumps(holdings, sort_keys=True, separators=(",", ":"))
		return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]

	def _read_portfolio_history(self, history_path):
		try:
			if not os.path.isfile(history_path):
				return []
			with open(history_path, "r", encoding="utf-8") as history_file:
				raw_history = json.load(history_file)
		except Exception as e:
			logging.warning(f"Could not read stock portfolio history: {type(e).__name__}: {e}")
			return []

		if not isinstance(raw_history, list):
			return []
		return [entry for entry in (self._normalize_portfolio_history_entry(item) for item in raw_history) if entry]

	@staticmethod
	def _normalize_portfolio_history_entry(item):
		if not isinstance(item, dict):
			return None
		date_text = str(item.get("date") or "").strip()
		if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_text):
			return None
		try:
			value = float(item.get("value"))
		except (TypeError, ValueError):
			return None
		if not math.isfinite(value):
			return None
		normalized = {
			"date": date_text,
			"timestamp": str(item.get("timestamp") or date_text),
			"value": value,
		}
		for key in ("change", "change_percent"):
			try:
				number = float(item.get(key))
				if math.isfinite(number):
					normalized[key] = number
			except (TypeError, ValueError):
				pass
		return normalized

	def _upsert_portfolio_snapshot(self, history, snapshot):
		by_date = {}
		for item in history:
			normalized = self._normalize_portfolio_history_entry(item)
			if normalized:
				by_date[normalized["date"]] = normalized
		by_date[snapshot["date"]] = snapshot
		return [
			by_date[date_key]
			for date_key in sorted(by_date.keys())[-PORTFOLIO_HISTORY_MAX_DAYS:]
		]

	@staticmethod
	def _write_portfolio_history(history_path, history):
		os.makedirs(os.path.dirname(history_path), exist_ok=True)
		temp_path = f"{history_path}.tmp"
		with open(temp_path, "w", encoding="utf-8") as history_file:
			json.dump(history, history_file, ensure_ascii=True, indent=2, allow_nan=False)
		os.replace(temp_path, history_path)

	@staticmethod
	def _blend(fg, bg, amount):
		amount = min(max(amount, 0.0), 1.0)
		return tuple(int(round(f * amount + b * (1.0 - amount))) for f, b in zip(fg, bg))

	@staticmethod
	def _change_color(percent):
		colors = _active_stock_colors()
		if percent > 0.005:
			return colors["malachite"]
		if percent < -0.005:
			return colors["cinnabar"]
		return colors["muted"]

	def _draw_box(self, draw, box, title=None, accent=None, fill=None, canvas=None):
		colors = _active_stock_colors()
		accent = colors["accent_blue"] if accent is None else accent
		fill = colors["panel"] if fill is None else fill
		left, top, right, bottom = [int(v) for v in box]
		draw.rectangle((left + 3, top + 4, right + 3, bottom + 4), fill=colors["shadow"])
		draw.rectangle((left, top, right, bottom), fill=fill)
		draw.rectangle((left, top, right, bottom), outline=colors["border"], width=2)
		band = self._blend(accent, fill, 0.6) if colors["mode"] == "night" else accent
		draw.rectangle((left, top, right, top + 6), fill=band)
		if title:
			if canvas is not None and self._draw_section_wordmark(canvas, title, left + 10, top + 8):
				return
			draw.text((left + 12, top + 12), title, fill=colors["ink"], font=self._font(16, True))

	@staticmethod
	def _window_short_label(period):
		key = str(period or "").strip().lower()
		return WINDOW_SHORT_LABELS.get(key, key.upper() or "1M")

	@staticmethod
	def _signed_money(value, decimals=2):
		sign = "-" if value < 0 else "+"
		return f"{sign}${abs(value):,.{decimals}f}"

	@staticmethod
	def _compact_money(value):
		abs_value = abs(value)
		if abs_value >= 1000000:
			return f"${value / 1000000:.2f}M"
		if abs_value >= 1000:
			return f"${value / 1000:.1f}K"
		return f"${value:.0f}"

	def _history_closes(self, data):
		history = data.get("history")
		if history is None or getattr(history, "empty", True):
			return []
		closes = []
		for date_key in list(getattr(history, "index", [])):
			try:
				close = float(history.loc[date_key, "Close"])
			except (KeyError, TypeError, ValueError, IndexError):
				continue
			if math.isfinite(close):
				closes.append(close)
		return closes

	def _holding_metrics(self, data, portfolio_total):
		"""Day and window movement for one table row, derived from the fetched quote and history."""
		is_cash = self._is_cash_holding(data)
		value = self._finite_float(data.get("total_value"))
		shares = self._finite_float(data.get("shares"))
		price = self._finite_float(data.get("price"))
		closes = [] if is_cash else self._history_closes(data)
		day_change = None
		day_percent = None
		if not is_cash:
			if data.get("data_provider") != "robinhood_mcp" and len(closes) >= 2 and closes[-2]:
				# Yahoo and Massive report change over the whole window; the bar before the
				# live point is the previous session's close.
				day_change = price - closes[-2]
				day_percent = day_change / closes[-2] * 100
			else:
				day_change = self._finite_float(data.get("change"))
				day_percent = self._finite_float(data.get("change_percent"))
		window_percent = None
		if len(closes) >= 2 and closes[0]:
			window_percent = (closes[-1] - closes[0]) / closes[0] * 100
		return {
			"data": data,
			"is_cash": is_cash,
			"value": value,
			"weight": value / portfolio_total * 100 if portfolio_total else 0.0,
			"day_percent": day_percent,
			"day_pl": day_change * shares if day_change is not None else None,
			"window_percent": window_percent,
			"closes": closes,
		}

	@staticmethod
	def _market_time(timestamp):
		"""A quote's time in New York, or None when it cannot be read."""
		try:
			moment = datetime.fromisoformat(str(timestamp or "").strip().replace("Z", "+00:00"))
		except ValueError:
			return None
		return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).astimezone(MARKET_ZONE)

	def _quotes_are_of(self, today, stock_data, updated_at):
		"""Whether the newest quote is of ``today`` (or, late in the evening here, already of New York's
		next day), so its day's move may be called today's."""
		times = [self._market_time(data.get("quote_time")) for data in stock_data if not self._is_cash_holding(data)]
		days = [moment.date() for moment in times if moment]
		return (max(days) if days else updated_at.date()) >= today

	def _summary_stats(self, metrics, portfolio_meta, is_today=True):
		portfolio_meta = portfolio_meta or {}
		stats = []
		equities = [item for item in metrics if not item["is_cash"]]
		stats.append(("INVESTED", self._money(sum(item["value"] for item in equities))))
		cash = portfolio_meta.get("cash_balance")
		if cash is None:
			cash_rows = [item["value"] for item in metrics if item["is_cash"]]
			cash = sum(cash_rows) if cash_rows else None
		if cash is not None:
			stats.append(("CASH", self._money(cash)))
		if portfolio_meta.get("buying_power") is not None:
			stats.append(("BUYING POWER", self._money(portfolio_meta["buying_power"])))
		pending = portfolio_meta.get("pending_deposits")
		if pending is not None and abs(pending) >= 0.005:
			stats.append(("PENDING", self._money(pending)))
		movers = [item for item in equities if item["day_percent"] is not None]
		if movers:
			best = max(movers, key=lambda item: item["day_percent"])
			worst = min(movers, key=lambda item: item["day_percent"])
			stats.append(("BEST TODAY" if is_today else "DAY'S BEST", f"{best['data']['symbol']} {best['day_percent']:+.2f}%"))
			if worst is not best:
				stats.append(("WORST TODAY" if is_today else "DAY'S WORST", f"{worst['data']['symbol']} {worst['day_percent']:+.2f}%"))
		stats.append(("POSITIONS", str(len(equities))))
		return stats[:4]

	def _draw_change_arrow(self, draw, x, center_y, percent, size=8):
		"""Solid up/down triangle: color lives in a filled shape, which survives e-paper dithering."""
		colors = _active_stock_colors()
		half = size / 2
		if percent is None or abs(percent) <= 0.005:
			draw.rectangle((x + 1, round(center_y) - 1, x + size - 1, round(center_y) + 1), fill=colors["ink"])
			return
		color = self._change_color(percent)
		if percent > 0:
			points = [(x, center_y + half * 0.85), (x + size, center_y + half * 0.85), (x + half, center_y - half * 0.95)]
		else:
			points = [(x, center_y - half * 0.85), (x + size, center_y - half * 0.85), (x + half, center_y + half * 0.95)]
		draw.polygon(points, fill=color)

	def _draw_summary(
		self,
		img,
		draw,
		box,
		total_value,
		day_change,
		day_percent,
		day_label="TODAY",
		stats=(),
		curve_values=(),
	):
		"""The portfolio card in its gold frame: the complete dollar amount, in today's colour, standing
		on the floor of a softened chart of the account's value over the window; today's change in that
		colour on the ruled row under it, then the first two balances."""
		colors = _active_stock_colors()
		left, top, right, bottom = (int(edge) for edge in box)
		self._draw_gold_frame(draw, box, colors["panel_gold"])
		# The holdings' falling money carries on up through the portfolio card, over its chart too.
		doodles = (left + 4, top + 4, right - 4, bottom - 4)
		paint_doodles(img, doodles, HOLDINGS_DOODLES_PATH, colors["malachite"], strength=HOLDINGS_DOODLES_STRENGTH,
					  radius=3, offset=doodles[:2])
		today_ink = self._today_ink(day_percent)
		# The chart runs out to the frame on the left, right and foot, and up to its top behind the
		# title; the total still centres between SUMMARY_CHART rows. The window's dates are the
		# trend card's to name.
		plot = (left + SUMMARY_FRAME, top + SUMMARY_CHART[0], right - SUMMARY_FRAME + 1, top + SUMMARY_CHART[1])
		chart = (plot[0], top + SUMMARY_FRAME - 2, plot[2], plot[3])
		chart_bg = self._blend(colors["panel"], colors["panel_gold"], 0.6)
		self._draw_summary_chart(img, draw, chart, curve_values, chart_bg, self._change_color(day_percent),
								 colors["panel_gold"])
		paint_doodles(img, (chart[0], chart[1], chart[2] - 1, chart[3] - 1), HOLDINGS_DOODLES_PATH, colors["malachite"],
					  strength=HOLDINGS_DOODLES_STRENGTH, offset=chart[:2])
		if not self._draw_section_wordmark(img, "PORTFOLIO", left + 10, top + 8):
			draw.text((left + 13, top + 11), "PORTFOLIO", fill=colors["ink"], font=self._font(16, True))
		self._draw_total_figure(img, draw, self._total_figure_layout(draw, plot, total_value), today_ink, chart_bg)

		# Today's change, in today's colour by its solid arrow.
		inner_left, inner_right = left + SUMMARY_FRAME, right - SUMMARY_FRAME
		row_top = plot[3]
		draw.line((inner_left, row_top, inner_right, row_top), fill=colors["border"], width=1)
		row_mid = row_top + 11
		self._draw_change_arrow(draw, inner_left + 6, row_mid, day_percent, size=12)
		label_font = self._font(10, True)
		label_width = self._text_width(draw, day_label, label_font)
		draw.text(
			(inner_right - 6 - label_width, self._centered_text_y(draw, day_label, label_font, row_mid)),
			day_label,
			fill=colors["ink"],
			font=label_font,
		)
		change_text = self._change_text(day_change, day_percent)
		change_font = self._fit_font(draw, change_text, inner_right - inner_left - 40 - label_width, 17, True, 11)
		draw.text(
			(inner_left + 24, self._centered_text_y(draw, change_text, change_font, row_mid)),
			change_text,
			fill=today_ink,
			font=change_font,
		)

		# The balances, two cells side by side.
		stats = list(stats)[:2]
		stats_top = row_top + 22
		draw.line((inner_left, stats_top, inner_right, stats_top), fill=colors["border"], width=1)
		if not stats:
			return
		center_y = (stats_top + bottom - SUMMARY_FRAME) / 2 + 0.5
		cell_w = (inner_right - inner_left) / len(stats)
		stat_label_font = self._font(9, True)
		for index, (label, value) in enumerate(stats):
			cell_left = inner_left + index * cell_w
			cell_right = cell_left + cell_w
			label_x = cell_left + 7
			draw.text((label_x, self._centered_text_y(draw, label, stat_label_font, center_y)), label,
					  fill=colors["ink"], font=stat_label_font)
			label_width = self._text_width(draw, label, stat_label_font)
			value_font = self._fit_font(draw, value, cell_right - label_x - label_width - 14, 13, True, 8)
			value_x = cell_right - 7 - self._text_width(draw, value, value_font)
			draw.text((value_x, self._centered_text_y(draw, value, value_font, center_y)), value, fill=colors["ink"],
					  font=value_font)
			if index:
				draw.line((cell_left, stats_top + 4, cell_left, bottom - SUMMARY_FRAME - 3), fill=colors["grid"], width=1)

	def _draw_gold_frame(self, draw, box, fill):
		"""A slim double frame with chamfered corners and restrained gold accents."""
		colors = _active_stock_colors()
		left, top, right, bottom = (int(edge) for edge in box)
		gold = colors["frame_gold"]
		outer = self._notched(left, top, right, bottom, 4)
		inner = self._notched(left + 3, top + 3, right - 3, bottom - 3, 3)
		draw.polygon(outer, fill=fill)
		draw.line(outer + [outer[0]], fill=colors["border"], width=1)
		draw.line(inner + [inner[0]], fill=gold, width=1)
		for x, y, direction in ((left + 9, top, 1), (right - 9, bottom, -1)):
			draw.line((x, y, x + 25 * direction, y), fill=colors["accent_gold"], width=2)

	@staticmethod
	def _notched(left, top, right, bottom, notch):
		"""A rectangle's outline with its corners cut ``notch`` px, pixel-art fashion."""
		return [(left + notch, top), (right - notch, top), (right, top + notch), (right, bottom - notch),
				(right - notch, bottom), (left + notch, bottom), (left, bottom - notch), (left, top + notch)]

	@staticmethod
	def _today_ink(percent):
		"""The total's and today's change's colour: deep green up, deep red down (the night page's own
		green and red), ink when flat."""
		colors = _active_stock_colors()
		if percent is None or abs(percent) <= 0.005:
			return colors["ink"]
		if colors["mode"] == "night":
			return colors["malachite"] if percent > 0 else colors["cinnabar"]
		return GAIN_INK if percent > 0 else LOSS_INK

	def _draw_summary_chart(self, img, draw, plot, values, chart_bg, tint, card):
		"""The account's value over the window behind the total, only its trend and softened: a fine
		grid and the values as a hill in ``tint`` from the left edge to the right resting on the foot,
		blurred by SUMMARY_BLUR, its top SUMMARY_FADE rows fading into the ``card`` colour above it,
		with a sparkle on today's value."""
		colors = _active_stock_colors()
		width, height = plot[2] - plot[0], plot[3] - plot[1]
		layer = Image.new("RGB", (width, height), chart_bg)
		pen = ImageDraw.Draw(layer)
		grid = self._blend(colors["grid"], chart_bg, 0.5)
		for x in range(SUMMARY_GRID, width, SUMMARY_GRID):
			pen.line((x, 0, x, height), fill=grid)
		for y in range(SUMMARY_GRID, height, SUMMARY_GRID):
			pen.line((0, y, width, y), fill=grid)
		values = [float(value) for value in values or () if math.isfinite(float(value))]
		end = None
		if len(values) >= 2:
			# Unpadded, the window's low nearly touches the foot and its high the top: the swings show.
			vmin, vmax = trend_chart.value_bounds(values, 0.0)
			points = trend_chart.plot_points((0, SUMMARY_CURVE_TOP, width - 9, height - SUMMARY_HILL_GAP), values, vmin, vmax)
			curve = trend_chart.monotone_curve(points)
			# Today's value carries on flat to the right edge, past its sparkle.
			ridge = [*curve, (width, curve[-1][1])]
			pen.polygon([(0, height), *ridge, (width, height)], fill=self._blend(tint, chart_bg, 0.26))
			pen.line([(round(x), round(y)) for x, y in ridge], fill=tint, width=2, joint="curve")
			end = (plot[0] + round(points[-1][0]), plot[1] + round(points[-1][1]))
		layer = layer.filter(ImageFilter.GaussianBlur(SUMMARY_BLUR))
		fade = Image.linear_gradient("L").resize((width, SUMMARY_FADE)).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
		layer.paste(Image.new("RGB", (width, SUMMARY_FADE), card), (0, 0), fade)
		img.paste(layer, plot[:2])
		if end:
			self._draw_sparkle(draw, end, 6, colors["coin_gold"], colors["ink"])
			self._draw_sparkle(draw, (end[0] - 5, end[1] - 10), 2, colors["coin_gold"], None)
			self._draw_sparkle(draw, (end[0] + 2, end[1] - 15), 2, colors["coin_gold"], None)

	@staticmethod
	def _draw_sparkle(draw, center, size, fill, outline):
		"""A four-point star ``size`` px from its centre to each point."""
		x, y = center
		waist = max(1, size * 0.3)
		draw.polygon([(x, y - size), (x + waist, y - waist), (x + size, y), (x + waist, y + waist), (x, y + size),
					  (x - waist, y + waist), (x - size, y), (x - waist, y - waist)], fill=fill, outline=outline)

	def _total_figure_layout(self, draw, plot, value):
		"""Fit and centre the full currency amount, keeping punctuation and its halo above the foot."""
		text = f"-${abs(value):,.2f}" if value < 0 else f"${value:,.2f}"
		max_width = plot[2] - plot[0] - 20
		def tracked_glyphs(font):
			tracking = SUMMARY_FIGURE_TRACKING * font.size / SUMMARY_FIGURE_SIZE
			x, glyphs, bounds = 0.0, [], []
			for character in text:
				glyphs.append((character, x))
				bounds.append(draw.textbbox((x, 0), character, font=font, stroke_width=2))
				x += font.getlength(character) + tracking
			# Fit the full visible ink and its halo, including serif overhangs. Offsets
			# start at that left edge so fitting and centering use the same measure.
			left, right = min(box[0] for box in bounds), max(box[2] for box in bounds)
			return [(character, offset - left) for character, offset in glyphs], right - left
		try:
			font = load_font(TOTAL_FIGURE_FONT, SUMMARY_FIGURE_SIZE)
			# The unchanged variable font's axes are weight, optical size. Low optical size
			# retains the fine serifs on the native e-paper raster; weight gives engraving room.
			font.set_variation_by_axes([700, 11])
		except (OSError, ValueError):
			font = self._font(SUMMARY_FIGURE_SIZE, True)
		glyphs, text_w = tracked_glyphs(font)
		# Do not stop at the former 16 px floor: long asset balances must retain all
		# digits, separators and cents rather than clipping or switching to K/M notation.
		while font.size > 1 and text_w > max_width:
			font = font.font_variant(size=font.size - 1)
			glyphs, text_w = tracked_glyphs(font)
		x = plot[0] + (plot[2] - plot[0] - text_w) / 2
		digits = draw.textbbox((0, 0), "0", font=font)
		reach = draw.textbbox((0, 0), text, font=font, stroke_width=2)[3]
		middle = min(plot[3] - SUMMARY_FIGURE_FOOT, plot[3] - 1 - reach + (digits[1] + digits[3]) / 2)
		return {"text": text, "font": font, "glyphs": glyphs,
				"origin": (x, round(middle - (digits[1] + digits[3]) / 2))}

	def _draw_total_figure(self, img, draw, figure, ink, halo):
		"""Engrave the currency sign and digits together, haloed clear of the chart behind."""
		origin, font, glyphs = figure["origin"], figure["font"], figure["glyphs"]
		colors = _active_stock_colors()
		currency_ink = colors["currency_gold"]
		bounds = []
		for character, offset in glyphs:
			position = (origin[0] + offset, origin[1])
			glyph_ink = currency_ink if character == "$" else ink
			draw.text(position, character, fill=glyph_ink, font=font, stroke_width=2, stroke_fill=halo)
			edge = self._blend(glyph_ink, halo, 0.72)
			if colors["mode"] == "night" and character != "$":
				# A single fine rim stays inside the existing halo. Small fitted totals
				# get a quieter rim so the semantic ink and engraved interiors remain visible.
				edge = self._blend(SUMMARY_NIGHT_EDGE, halo, min(0.82, 0.82 * font.size / SUMMARY_FIGURE_SIZE))
			draw.text(position, character, fill=glyph_ink, font=font, stroke_width=1,
					  stroke_fill=edge)
			bounds.append(draw.textbbox(position, character, font=font))
		# Engraved horizontal cuts belong only inside thick strokes. Eroding the glyph
		# mask keeps hairlines, serifs and punctuation intact at the display's native size.
		left, top = math.floor(min(box[0] for box in bounds)), math.floor(min(box[1] for box in bounds))
		right, bottom = math.ceil(max(box[2] for box in bounds)), math.ceil(max(box[3] for box in bounds))
		digit_mask = Image.new("L", (right - left + 2, bottom - top + 2))
		currency_mask = Image.new("L", digit_mask.size)
		for character, offset in glyphs:
			if character.isdecimal() or character == "$":
				mask_draw = ImageDraw.Draw(currency_mask if character == "$" else digit_mask)
				mask_draw.text((origin[0] + offset - left + 1, origin[1] - top + 1), character, fill=255, font=font)
		cuts = Image.new("L", digit_mask.size)
		cut_draw = ImageDraw.Draw(cuts)
		for y in range(3, cuts.height - 1, 3):
			cut_draw.line((0, y, cuts.width - 1, y), fill=255)
		for glyph_ink, mask in ((ink, digit_mask), (currency_ink, currency_mask)):
			engraving = ImageChops.multiply(cuts, mask.filter(ImageFilter.MinFilter(3)))
			img.paste(self._blend(glyph_ink, halo, 0.55), (left - 1, top - 1), engraving)

	def _draw_trend(self, img, draw, box, values, window_label, *, dates=None, benchmark=None, drivers=None):
		"""The account's window: its curve above and below where it started, each day's move beneath, and
		beside them the window's figures. ``benchmark`` is (label, values) of an index held over the same
		dates; ``drivers`` names the holding behind each day's move."""
		colors = _active_stock_colors()
		left, top, right, bottom = box
		self._draw_box(draw, box, "PORTFOLIO TREND", accent=colors["accent_blue"], fill=colors["panel_blue"], canvas=img)
		values = [float(value) for value in values]
		if len(values) >= 2:
			self._draw_trend_return(draw, (right - 14, top + 22), values, window_label)
		moves = trend_chart.daily_changes(dates, values) if dates and len(dates) == len(values) else []
		plot = (left + 16, top + 40, right - (TREND_FACTS_WIDTH + 24 if moves else 16), bottom - 12)
		chart_bg = self._blend(colors["panel"], colors["paper"], 0.78)
		draw.rounded_rectangle(plot, radius=4, fill=chart_bg,
							   outline=self._blend(colors["grid"], colors["panel_blue"], 0.65), width=1)
		if len(values) < 2:
			return

		start, ended_up = values[0], values[-1] >= values[0]
		rival = benchmark[1] if benchmark and len(benchmark[1]) == len(values) and benchmark[1][0] else None
		if rival:
			rival = [start * value / rival[0] for value in rival]
		bars_top = plot[3] - (TREND_BARS_HEIGHT + 5 if moves else 0)
		inner = (plot[0] + 50, plot[1] + 6, plot[2] - 10, bars_top - 4)
		vmin, vmax = trend_chart.value_bounds([*values, *(rival or ())], 0.06 if moves else 0.14)
		points = trend_chart.plot_points(inner, values, vmin, vmax)
		curve = trend_chart.monotone_curve(points)
		base_y = points[0][1]
		gain, loss = colors["malachite"], colors["cinnabar"]

		self._fill_against_baseline(img, plot, curve, base_y, chart_bg)
		self._draw_trend_scale(draw, plot, inner, vmin, vmax, chart_bg, start, base_y)
		self._draw_dashed_line(draw, inner[0] - 3, plot[2] - 4, round(base_y), colors["muted"])
		if rival:
			draw.line([(round(x), round(y)) for x, y in
					   trend_chart.monotone_curve(trend_chart.plot_points(inner, rival, vmin, vmax))],
					  fill=self._benchmark_ink(), width=2, joint="curve")
		for run, above in trend_chart.split_at_baseline(curve, base_y):
			draw.line([(round(x), round(y)) for x, y in run], fill=gain if above else loss, width=3, joint="curve")
		peak, floor = (values.index(pick(values)) for pick in (max, min))
		for index in {0, peak, floor} - {len(values) - 1}:
			x, y = round(points[index][0]), round(points[index][1])
			draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=chart_bg, outline=colors["ink"], width=2)
		self._draw_latest_value_marker(draw, (round(points[-1][0]), round(points[-1][1])), gain if ended_up else loss)
		if not moves:
			return
		self._draw_day_bars(draw, plot, bars_top, moves, dates, points, chart_bg)
		self._draw_trend_dates(draw, plot, bottom, dates, points)
		self._draw_trend_facts(img, draw, (plot[2] + 10, plot[1] - 2, right - 14, bottom - 4), values, dates, moves,
							   (benchmark[0], (rival[-1] / start - 1) * 100) if rival and start else None, drivers or {})

	@staticmethod
	def _benchmark_ink():
		return BENCHMARK_INKS[_active_stock_colors()["mode"] == "night"]

	def _draw_day_bars(self, draw, plot, top, moves, dates, points, chart_bg):
		"""Each day's gain or loss as a bar over or under a middle line, under its point on the curve."""
		colors = _active_stock_colors()
		bottom = plot[3] - 4
		middle, reach = (top + bottom) // 2, (bottom - top) / 2
		most = max(abs(change) for _day, change in moves)
		spacing = (points[-1][0] - points[0][0]) / max(1, len(points) - 1)
		half = max(0, min(4, int(spacing * 0.32)))
		at = {day: points[index][0] for index, day in enumerate(dates)}
		draw.line((plot[0] + 47, middle, plot[2] - 5, middle), fill=self._blend(colors["muted"], chart_bg, 0.45))
		for day, change in moves:
			length = round(reach * abs(change) / most) if most else 0
			if length:
				x = round(at[day])
				ends = (middle - length, middle - 1) if change > 0 else (middle + 1, middle + length)
				draw.rectangle((x - half, ends[0], x + half, ends[1]),
							   fill=colors["malachite"] if change > 0 else colors["cinnabar"])
		font = self._font(9, True)
		draw.text((plot[0] + 4, self._centered_text_y(draw, "DAILY", font, middle)), "DAILY", fill=colors["ink"], font=font)

	def _draw_trend_facts(self, img, draw, box, values, dates, moves, benchmark, drivers):
		"""The window in figures: the index over the same days, when the account stood highest and lowest,
		how far it is off that high, its best and worst day with the holding behind each, its up days."""
		colors = _active_stock_colors()
		left, top, right, bottom = box
		label_font, value_font = self._font(10, True), self._font(11, True)
		high, low = max(values), min(values)
		short = lambda day: f"{day.month}/{day.day}"  # noqa: E731
		rows = [(benchmark[0], "", None, f"{benchmark[1]:+.2f}%", "benchmark")] if benchmark else []
		rows += [("HIGH", short(dates[values.index(high)]), None, self._compact_money(high), None),
				 ("LOW", short(dates[values.index(low)]), None, self._compact_money(low), None)]
		if high > 0:
			rows.append(("OFF HIGH", "", None, f"{(values[-1] / high - 1) * 100:+.2f}%", None))
		best, worst = (pick(moves, key=lambda move: move[1]) for pick in (max, min))
		for label, (day, change), shown in (("BEST", best, best[1] > 0), ("WORST", worst, worst[1] < 0)):
			if shown:
				rows.append((label, short(day), drivers.get(day), ("+" if change > 0 else "-") + self._compact_money(abs(change)), None))
		rows.append(("UP DAYS", "", None, f"{sum(change > 0 for _day, change in moves)} / {len(moves)}", None))
		pitch = (bottom - top) / len(rows)
		for index, (label, day, symbol, value, mark) in enumerate(rows):
			y = top + pitch * (index + 0.5)
			if index:
				rule = round(top + pitch * index)
				draw.line((left, rule, right, rule), fill=self._blend(colors["muted"], colors["panel_blue"], 0.3))
			x = left
			if mark:
				draw.line((left, round(y), left + 11, round(y)), fill=self._benchmark_ink(), width=3)
				x += 15
			draw.text((x, self._centered_text_y(draw, label, label_font, y)), label, fill=colors["ink"], font=label_font)
			width = self._text_width(draw, value, value_font)
			draw.text((right - width, self._centered_text_y(draw, value, value_font, y)), value, fill=colors["ink"], font=value_font)
			if day:
				draw.text((left + 47, self._centered_text_y(draw, day, label_font, y)), day, fill=colors["ink"], font=label_font)
			logo = self._holding_logo_image(symbol, 11, 14) if symbol else None
			if logo is not None and right - width - 17 >= left + 47 + self._text_width(draw, day, label_font):
				img.paste(logo, (round(right - width - 17), round(y - logo.height / 2)), logo)

	def _draw_trend_scale(self, draw, plot, inner, vmin, vmax, chart_bg, start, base_y):
		"""The value the window started from on its own line, and round dollar levels clear of it."""
		colors = _active_stock_colors()
		bold, font = self._font(10, True), self._font(9)
		text = self._compact_money(start)
		draw.text((plot[0] + 4, self._centered_text_y(draw, text, bold, base_y)), text, fill=colors["ink"], font=bold)
		if vmax - vmin < 0.005:
			return
		raw_step = (vmax - vmin) / 3
		magnitude = 10 ** math.floor(math.log10(raw_step))
		step = next(multiplier * magnitude for multiplier in (1, 2, 5, 10) if multiplier * magnitude >= raw_step)
		line = self._blend(colors["muted"], chart_bg, 0.18)
		first = math.ceil(vmin / step) * step
		for index in range(3):
			value = first + index * step
			if value > vmax:
				break
			y = inner[3] - (inner[3] - inner[1]) * (value - vmin) / (vmax - vmin)
			self._draw_dashed_line(draw, inner[0] - 3, plot[2] - 4, round(y), line, dash=2, gap=5)
			scale, suffix = (1e6, "M") if abs(value) >= 1e6 else (1e3, "K") if abs(value) >= 1e3 else (1, "")
			precision = max(0, math.ceil(math.log10(scale / step)))
			text = f"${value / scale:.{precision}f}{suffix}"
			# A tiny observed range can demand more precision than this compact axis can show.
			# Keep the grid rather than rounding several different levels to the same amount.
			if abs(y - base_y) >= 11 and self._text_width(draw, text, font) <= inner[0] - plot[0] - 8:
				draw.text((plot[0] + 4, self._centered_text_y(draw, text, font, y)), text, fill=colors["ink"], font=font)

	def _draw_trend_return(self, draw, anchor, values, window_label):
		"""Window return right-aligned in the trend card's title row."""
		colors = _active_stock_colors()
		change = values[-1] - values[0]
		percent = change / values[0] * 100 if values[0] else 0.0
		right, center_y = anchor
		label_font = self._font(11, True)
		label = f"{window_label} RETURN"
		value_text = f"{self._signed_money(change)} ({percent:+.2f}%)"
		value_font = self._font(15, True)
		label_width = self._text_width(draw, label, label_font)
		value_width = self._text_width(draw, value_text, value_font)
		value_x = right - label_width - 8 - value_width
		draw.text(
			(right - label_width, self._centered_text_y(draw, label, label_font, center_y)),
			label,
			fill=colors["ink"],
			font=label_font,
		)
		draw.text(
			(value_x, self._centered_text_y(draw, value_text, value_font, center_y)),
			value_text,
			fill=colors["ink"],
			font=value_font,
		)
		self._draw_change_arrow(draw, value_x - 13, center_y, percent, size=9)

	def _draw_trend_dates(self, draw, plot, bottom, dates, points):
		"""Both ends of the window and each week (or month) between them that has room, under its point."""
		colors = _active_stock_colors()
		font = self._font(9, True)
		center_y = (plot[3] + bottom) / 2 + 0.5
		ticks = trend_chart.date_ticks(dates)
		placed = []
		for index in dict.fromkeys((ticks[0], ticks[-1], *ticks)):
			text = dates[index].strftime("%b %d").upper()
			width = self._text_width(draw, text, font)
			x = min(max(points[index][0] - width / 2, plot[0] + 2), plot[2] - 2 - width)
			if any(x < right + 8 and left - 8 < x + width for left, right in placed):
				continue
			placed.append((x, x + width))
			draw.text((x, self._centered_text_y(draw, text, font, center_y)), text, fill=colors["ink"], font=font)

	def _fill_against_baseline(self, img, plot, curve, base_y, chart_bg):
		"""Tint the area between the curve and the start baseline: gain above, loss below."""
		colors = _active_stock_colors()
		# Close the area on the whole baseline row; that row belongs to the dashed line, so a
		# fractional baseline never spills one tint into the other side.
		split = int(round(base_y))
		area = Image.new("L", img.size, 0)
		ImageDraw.Draw(area).polygon(
			[(curve[0][0], split), *curve, (curve[-1][0], split)],
			fill=255,
		)
		for color, region in (
			(colors["malachite"], (plot[0], plot[1], plot[2], split)),
			(colors["cinnabar"], (plot[0], split + 1, plot[2], plot[3])),
		):
			if region[3] <= region[1]:
				continue
			tint = Image.new(
				"RGB",
				(region[2] - region[0], region[3] - region[1]),
				self._blend(color, chart_bg, 0.22),
			)
			img.paste(tint, region[:2], area.crop(region))

	@staticmethod
	def _draw_dashed_line(draw, x0, x1, y, fill, dash=5, gap=4):
		x = x0
		while x < x1:
			draw.line((x, y, min(x + dash, x1), y), fill=fill, width=1)
			x += dash + gap

	def _draw_latest_value_marker(self, draw, point, color=None):
		colors = _active_stock_colors()
		color = colors["accent_blue"] if color is None else color
		draw.ellipse(
			(point[0] - 5, point[1] - 5, point[0] + 5, point[1] + 5),
			fill=colors["white"],
			outline=colors["ink"],
			width=1,
		)
		draw.ellipse((point[0] - 3, point[1] - 3, point[0] + 3, point[1] + 3), fill=color)

	def _ordered_holdings(self, stock_data, pin_symbols=None, sink_symbols=None):
		configured_pins = self._symbols_setting(pin_symbols)
		pin_order = ("SPCX",) + tuple(
			symbol for symbol in configured_pins if symbol != "SPCX"
		)
		pin_rank = {
			symbol: index
			for index, symbol in enumerate(pin_order)
		}
		sink_set = set(self._symbols_setting(sink_symbols))

		def sort_key(item):
			symbol = str(item.get("symbol") or "").upper()
			value_rank = -self._finite_float(item.get("total_value"))
			if self._is_cash_holding(item):
				return (3, 0, value_rank, symbol)
			if symbol in pin_rank:
				return (0, pin_rank[symbol], value_rank, symbol)
			if symbol in sink_set:
				return (2, 0, value_rank, symbol)
			return (1, 0, value_rank, symbol)

		return sorted(stock_data, key=sort_key)

	def _smart_order(self, metrics, portfolio_total, pin_symbols=None, sink_symbols=None):
		"""Rows by how much each matters today: its share of the day's P/L, raised when the move is unusual.

		A move counts as unusual against the holding's own daily swings over the window, so a 4%
		day for a steady fund ranks above the same 4% for a volatile stock. Lower-priority symbols
		follow the rest and cash comes last; pinned symbols are only kept on the table (never
		pushed into the overflow ticker), not forced to the top.
		"""
		pins = set(self._symbols_setting(pin_symbols))
		sinks = set(self._symbols_setting(sink_symbols))

		def sort_key(item):
			symbol = str(item["data"].get("symbol") or "").upper()
			bucket = 3 if item["is_cash"] else 2 if symbol in sinks and symbol not in pins else 1
			return (bucket, -self._attention(item, portfolio_total), -item["value"], symbol)

		return sorted(metrics, key=sort_key)

	@classmethod
	def _attention(cls, item, portfolio_total):
		if item["is_cash"] or item["day_pl"] is None or not portfolio_total:
			return 0.0
		impact = abs(item["day_pl"]) / portfolio_total * 100
		swing = cls._daily_swing(item["closes"])
		surprise = abs(item["day_percent"] or 0.0) / swing if swing else 1.0
		return impact * (1.0 + 0.5 * max(0.0, surprise - 1.0))

	@staticmethod
	def _daily_swing(closes):
		"""The typical size of one day's move (%) over the window, without today's live point."""
		returns = [abs(b - a) / a * 100 for a, b in zip(closes[:-2], closes[1:-1]) if a]
		if len(returns) < 5:
			return None
		return max(0.25, sum(returns) / len(returns))

	@staticmethod
	def _is_cash_holding(item):
		symbol = str(item.get("symbol") or "").strip().lower()
		return bool(item.get("is_cash")) or symbol in CASH_SYMBOLS

	@staticmethod
	def _holding_logo_asset(symbol):
		return LOGO_ASSET_BY_SYMBOL.get(" ".join(str(symbol or "").strip().upper().split()))

	@staticmethod
	def _trim_transparent_border(image):
		if image.mode != "RGBA":
			image = image.convert("RGBA")
		alpha = image.getchannel("A")
		threshold_bbox = alpha.point(lambda value: 255 if value > 8 else 0).getbbox()
		return image.crop(threshold_bbox or alpha.getbbox()) if alpha.getbbox() else image

	def _draw_section_wordmark(self, canvas, title, x, y):
		if _active_stock_colors()["mode"] == "night":
			return False
		config = SECTION_WORDMARK_IMAGES.get(title)
		if not config:
			return False
		source = self._load_section_wordmark(title)
		if source is None:
			return False

		try:
			_, size = config
			target_w, target_h = [int(value) for value in size]
			source = self._trim_transparent_border(source.copy())
			resample = Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS
			art = ImageOps.contain(source, (target_w, target_h), method=resample)
			layer = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
			layer.alpha_composite(art, ((target_w - art.width) // 2, (target_h - art.height) // 2))
			canvas.paste(layer.convert("RGB"), (int(x), int(y)), layer.getchannel("A"))
			return True
		except Exception as e:
			logging.warning(f"Could not render stock section wordmark {title}: {type(e).__name__}: {e}")
			return False

	def _section_wordmark_file(self, title):
		config = SECTION_WORDMARK_IMAGES.get(title)
		if not config:
			return None
		asset_name, _ = config
		return os.path.join(os.path.dirname(__file__), "assets", "subtitles", asset_name)

	def _load_section_wordmark(self, title):
		path = self._section_wordmark_file(title)
		if not path or not os.path.exists(path):
			return None
		cache_key = (title, path)
		if cache_key in self._section_wordmark_cache:
			return self._section_wordmark_cache[cache_key]
		try:
			wordmark = Image.open(path).convert("RGBA")
		except Exception as e:
			logging.warning(f"Could not load stock section wordmark {title}: {type(e).__name__}: {e}")
			return None
		self._section_wordmark_cache[cache_key] = wordmark
		return wordmark

	def _holding_logo_image(self, symbol, size, width=None):
		"""The holding's official mark centred in a ``size``-tall slot ``width`` wide.

		Every mark is scaled to the same visual area (a wide one such as Nintendo's runs wider,
		a tall one stands taller) within the slot; at night its near-black parts (Apple,
		SpaceX, Take-Two) turn to the page's ink.
		"""
		asset_name = self._holding_logo_asset(symbol)
		if not asset_name:
			return None
		size = int(size)
		width = int(width or round(size * LOGO_SLOT_RATIO))
		colors = _active_stock_colors()
		night = colors["mode"] == "night"
		cache_key = (asset_name, size, width, night)
		if cache_key in self._holding_logo_cache:
			return self._holding_logo_cache[cache_key]

		path = os.path.join(os.path.dirname(__file__), "assets", "logos", asset_name)
		if not os.path.exists(path):
			return None
		try:
			logo = self._trim_transparent_border(Image.open(path).convert("RGBA"))
			try:
				resample = Image.Resampling.LANCZOS
			except AttributeError:
				resample = Image.LANCZOS
			area = (size * LOGO_AREA_SHARE) ** 2
			scale = min(math.sqrt(area / (logo.width * logo.height)), width / logo.width, size / logo.height)
			logo = logo.resize((max(1, round(logo.width * scale)), max(1, round(logo.height * scale))), resample)
			if night:
				ink = colors["ink"]
				pixels = logo.load()
				for y in range(logo.height):
					for x in range(logo.width):
						r, g, b, a = pixels[x, y]
						if a and (max(r, g, b) < LOGO_NIGHT_INK_BELOW or asset_name in NIGHT_INKED_LOGOS):
							pixels[x, y] = (*ink[:3], a)
			canvas = Image.new("RGBA", (width, size), (0, 0, 0, 0))
			canvas.alpha_composite(logo, ((width - logo.width) // 2, (size - logo.height) // 2))
		except Exception as e:
			logging.warning(f"Could not load holding logo for {symbol}: {type(e).__name__}: {e}")
			return None

		self._holding_logo_cache[cache_key] = canvas
		return canvas

	def _header_logo_image(self, brand, max_width, max_height):
		if brand != "robinhood":
			return None
		cache_key = (brand, int(max_width), int(max_height))
		if cache_key in self._header_logo_cache:
			return self._header_logo_cache[cache_key]

		path = os.path.join(os.path.dirname(__file__), "assets", "robinhood_logo.png")
		if not os.path.exists(path):
			return None
		try:
			logo = Image.open(path).convert("RGBA")
			try:
				resample = Image.Resampling.LANCZOS
			except AttributeError:
				resample = Image.LANCZOS
			logo.thumbnail((max_width, max_height), resample)
		except Exception as e:
			logging.warning(f"Could not load Robinhood header logo: {type(e).__name__}: {e}")
			return None

		self._header_logo_cache[cache_key] = logo
		return logo

	def _draw_header_sources(self, img, box):
		"""The page's other sources by their official logos, centred in the header's free stretch;
		the row's (left, right), or None when none was drawn."""
		left, top, right, bottom = [int(value) for value in box]
		colors = _active_stock_colors()
		ink = colors["ink"] if colors["mode"] == "night" else None
		logos = []
		for name in HEADER_SOURCES:
			logo = load_source_logo(
				os.path.join(HEADER_SOURCE_DIR, f"{name}.png"), HEADER_SOURCE_HEIGHTS[name],
				ink if name in HEADER_SOURCE_INKED else None, dark_parts=HEADER_SOURCE_INKED.get(name, False))
			width = sum(item.width for item in logos) + HEADER_SOURCE_GAP * len(logos)
			if logo is not None and width + logo.width <= right - left:
				logos.append(logo)
		row = paste_header_logo_row(img, logos, left, right, (top + bottom) / 2, HEADER_SOURCE_GAP, snap=False)
		return None if row is None else (round(row[0]), round(row[1]))

	def _draw_header_money(self, img, box, turn=0):
		"""Dollar bills on the wind filling the header's free stretch: the art's bills and coins
		taken apart and flown again, bill and coin by turns from ``turn`` on, at the stretch's
		height and spaced out to reach both its ends."""
		left, top, right, bottom = [int(value) for value in box]
		pieces = _header_money_pieces()
		if right - left < 28 or bottom - top < 12 or not pieces:
			return
		bills, coins, art_height = pieces
		scale = (bottom - top) / art_height
		flight, used = [], 0
		for index in range(64):
			piece, piece_top = bills[(turn + index // 2) % len(bills)] if index % 2 == 0 else coins[(turn + index // 2) % len(coins)]
			width = max(1, round(piece.width * scale))
			if used + width + HEADER_MONEY_MIN_GAP * len(flight) > right - left:
				break
			flight.append((piece, piece_top, width))
			used += width
		if len(flight) > 1 and len(flight) % 2 == 0:
			# The flight ends on a bill, not a coin.
			used -= flight.pop()[2]
		if not flight:
			return
		gap = (right - left - used) / max(1, len(flight) - 1)
		x = left if len(flight) > 1 else left + (right - left - used) / 2
		for piece, piece_top, width in flight:
			height = max(1, round(piece.height * scale))
			art = piece.resize((width, height), Image.Resampling.LANCZOS)
			img.paste(art, (round(x), top + round(piece_top * scale)), art)
			x += width + gap

	def _draw_header(self, img, draw, width, stock_data, header_brand=None, updated_at=None, *, stale_quotes=False, now=None):
		colors = _active_stock_colors()
		margin = DASHBOARD_MARGIN
		draw.rectangle((0, 0, width, HEADER_RULE_Y), fill=colors["paper"])
		header_logo = self._header_logo_image(header_brand, 190, 28)
		if header_logo and colors["mode"] == "night":
			# The wordmark is black artwork; on a dark ground draw its silhouette in ink.
			tinted = Image.new("RGBA", header_logo.size, (*colors["ink"], 255))
			tinted.putalpha(header_logo.getchannel("A"))
			header_logo = tinted
		if header_logo:
			img.paste(header_logo, (margin + 4, (HEADER_RULE_Y - header_logo.height) // 2), header_logo)
			title_right = margin + 4 + header_logo.width
		else:
			draw.text((margin + 4, 7), "STOCK TRACKER", fill=colors["ink"], font=self._font(22, True))
			title_right = margin + 4 + self._text_width(draw, "STOCK TRACKER", self._font(22, True))

		center_y = HEADER_RULE_Y / 2
		chip_font = self._font(11, True)
		right = width - margin
		stamp = updated_at or datetime.now()
		dated = stale_quotes or (now or stamp).date() != stamp.date()
		as_of = f"{'CACHED' if stale_quotes else 'AS OF'} {stamp:{'%m/%d %H:%M' if dated else '%H:%M'}}"
		chips = [(as_of, colors["ink"])]
		if any(data.get("extended_hours") for data in stock_data):
			chips.append(("EXTENDED HOURS", colors["accent_blue"]))
		for text, outline in chips:
			text_width = self._text_width(draw, text, chip_font)
			chip = (right - text_width - 16, center_y - 10, right, center_y + 10)
			draw.rounded_rectangle(chip, radius=10, fill=colors["panel"], outline=outline, width=2)
			draw.text(
				(chip[0] + 8, self._centered_text_y(draw, text, chip_font, center_y)),
				text,
				fill=colors["ink"],
				font=chip_font,
			)
			right = chip[0] - 8
		source_label = self._source_label(stock_data).upper()
		source_font = self._font(12, True)
		source_left = right - 4 - self._text_width(draw, source_label, source_font)
		draw.text(
			(source_left, self._centered_text_y(draw, source_label, source_font, center_y)),
			source_label,
			fill=colors["ink"],
			font=source_font,
		)
		stretch = (title_right + 14, 4, source_left - 14, HEADER_RULE_Y - 5)
		row = self._draw_header_sources(img, stretch)
		# Bills on the wind in the room the logos leave on either side (the whole stretch without a
		# logo), the flight starting from another bill each hour.
		turn = (updated_at or datetime.now()).hour
		if row is None:
			self._draw_header_money(img, stretch, turn=turn)
		else:
			self._draw_header_money(img, (stretch[0], stretch[1], row[0] - HEADER_SOURCE_GAP, stretch[3]), turn=turn)
			self._draw_header_money(img, (row[1] + HEADER_SOURCE_GAP, stretch[1], stretch[2], stretch[3]), turn=turn + 2)
		draw.line((margin, HEADER_RULE_Y, width - margin, HEADER_RULE_Y), fill=colors["accent_gold"], width=3)

	@staticmethod
	def _ticker_theme_key(theme=None, theme_context=None):
		requested = str(theme or "auto").strip().lower()
		if requested in ("day", "light"):
			return "day"
		if requested in ("night", "dark"):
			return "night"
		if isinstance(theme_context, Mapping):
			return "night" if str(theme_context.get("mode") or "").strip().lower() == "night" else "day"
		return _active_stock_colors()["mode"]

	def _ticker_palette(self, theme=None, theme_context=None):
		mode = self._ticker_theme_key(theme, theme_context)
		if (
			not isinstance(theme_context, Mapping)
			and _ACTIVE_STOCK_COLORS.get() is _LEGACY_STOCK_COLORS
		):
			return TICKER_PALETTES[mode]
		colors = _active_stock_colors()
		if mode != colors["mode"]:
			colors = _stock_render_colors({"mode": mode})
		return {
			"fill": colors["paper"] if mode == _active_stock_colors()["mode"] else TICKER_PALETTES[mode]["fill"],
			"border": colors["accent_gold"],
			"top_line": colors["accent_orange"],
			"separator": colors["grid"],
			"symbol": colors["ink"],
			"price": colors["accent_blue"],
			"value": colors["muted"],
		}

	def _draw_hidden_holdings_ticker(
		self,
		img,
		draw,
		box,
		hidden_rows,
		ticker_theme=None,
		theme_context=None,
	):
		if not hidden_rows:
			return

		left, top, right, bottom = box
		palette = self._ticker_palette(ticker_theme, theme_context)
		ticker_mode = self._ticker_theme_key(ticker_theme, theme_context)
		ticker_colors = _active_stock_colors()
		if ticker_mode != ticker_colors["mode"]:
			ticker_colors = _stock_render_colors({"mode": ticker_mode})
		ticker_top = max(top, bottom - 36)
		ticker_bottom = bottom - 7
		if ticker_bottom - ticker_top < 24:
			return

		visible_rows = list(hidden_rows[:6])
		strip = (left + 12, ticker_top, right - 12, ticker_bottom)
		draw.rounded_rectangle(strip, radius=4, fill=palette["fill"], outline=palette["border"], width=2)
		draw.line((strip[0] + 2, strip[1] + 3, strip[2] - 2, strip[1] + 3), fill=palette["top_line"], width=1)

		segment_count = len(visible_rows)
		segment_width = max(1, (strip[2] - strip[0]) // segment_count)
		meta_font = self._font(7)
		price_font = self._font(8, True)
		logo_size = 16

		for idx, data in enumerate(visible_rows):
			seg_left = strip[0] + idx * segment_width
			seg_right = strip[2] if idx == segment_count - 1 else seg_left + segment_width
			if idx:
				draw.line((seg_left, strip[1] + 4, seg_left, strip[3] - 4), fill=palette["separator"], width=1)

			logo_x = seg_left + 5
			logo_theme = _ACTIVE_STOCK_COLORS.set(ticker_colors)
			try:
				logo = self._holding_logo_image(data.get("symbol"), logo_size)
			finally:
				_ACTIVE_STOCK_COLORS.reset(logo_theme)
			if logo:
				logo_y = int(round((strip[1] + strip[3] - logo.height) / 2))
				img.paste(logo, (logo_x, logo_y), logo)

			text_left = seg_left + 25
			text_right = seg_right - 5
			if text_right <= text_left:
				continue
			symbol = str(data.get("symbol") or "")[:5]
			price = data.get("price_text", self._money(float(data.get("price") or 0)))
			change = data.get("change_text", f"{float(data.get('change_percent') or 0):+.2f}%")
			change_color = data.get("change_text_color", self._change_color(float(data.get("change_percent") or 0)))
			if _active_stock_colors()["mode"] == "night":
				# Source snapshots may retain the day render's dark red/green. Resolve the
				# change from its value in the ticker's own theme (which can override the page).
				percent = float(data.get("change_percent") or 0)
				change_color = ticker_colors["malachite" if percent > 0.005 else "cinnabar" if percent < -0.005 else "muted"]
			value_text = self._compact_money(float(data.get("total_value") or 0))
			price_width = self._text_width(draw, price, price_font)
			max_symbol_width = max(22, text_right - text_left - price_width - 3)
			symbol_font = self._fit_font(draw, symbol, max_symbol_width, 10, True, min_size=8)
			draw.text((text_left, strip[1] + 6), symbol, fill=palette["symbol"], font=symbol_font)
			draw.text((text_right, strip[1] + 6), price, fill=palette["price"], font=price_font, anchor="ra")
			draw.text((text_left, strip[1] + 18), change, fill=change_color, font=meta_font)
			if self._text_width(draw, change, meta_font) + self._text_width(draw, value_text, meta_font) + 6 < text_right - text_left:
				draw.text((text_right, strip[1] + 18), value_text, fill=palette["value"], font=meta_font, anchor="ra")

	def _draw_holdings(
		self,
		img,
		draw,
		box,
		metrics,
		tracking_window_label=None,
		ticker_theme=None,
		theme_context=None,
		window_short="1M",
		sorted_by_day=False,
		keep_symbols=None,
		today=None,
	):
		colors = _active_stock_colors()
		left, top, right, bottom = box
		today = today or datetime.now().date()
		self._draw_box(
			draw,
			box,
			"HOLDINGS",
			accent=colors["malachite"],
			fill=colors["panel"],
			canvas=img,
		)
		status_left = self._draw_holdings_status(draw, (right - 14, top + 22), metrics, tracking_window_label,
												 brief=bool(self._holding_signals(metrics)))
		self._draw_holding_events(img, draw, (left + 142, status_left - 18), top + 22, metrics, today)
		doodles = (left + 3, top + 30, right - 3, bottom - 3)
		paint_doodles(img, doodles, HOLDINGS_DOODLES_PATH, colors["malachite"], strength=HOLDINGS_DOODLES_STRENGTH,
					  radius=4, offset=doodles[:2])

		table_left, table_right = left + 12, right - 12
		rows_left = table_left + HOLDING_RAIL_W
		columns = self._holding_column_positions(rows_left + 16, table_right)
		header_font = self._font(10, True)
		header_center = top + 41
		draw.text((table_left, self._centered_text_y(draw, "TYPE", header_font, header_center)), "TYPE", fill=colors["ink"],
				  font=header_font)
		for label, key, align in (
			("SYMBOL", "symbol", "left"),
			("PRICE", "price", "right"),
			("52W", "range", "left"),
			("VALUE", "value", "right"),
			("WEIGHT", "weight_bar", "left"),
			("DAY", "day", "right"),
			("DAY P/L", "day_pl", "right"),
			(f"{window_short} TREND", "trend", "left"),
		):
			x = columns[key][0] if isinstance(columns[key], tuple) else columns[key]
			if align == "right":
				x -= self._text_width(draw, label, header_font)
			draw.text((x, self._centered_text_y(draw, label, header_font, header_center)), label, fill=colors["ink"], font=header_font)
			if key == "weight_bar":
				# The weight bars' tick is the window's start: its key beside the column's name.
				tick_x = x + self._text_width(draw, label, header_font) + 7
				draw.rectangle((tick_x, header_center - 4, tick_x + 1, header_center + 4), fill=colors["ink"])
				key_font = self._font(8, True)
				key_text = f"{window_short} AGO"
				draw.text((tick_x + 4, self._centered_text_y(draw, key_text, key_font, header_center)), key_text,
						  fill=colors["ink"], font=key_font)
			if key == "range":
				# The triangle on each track is the analysts' target: its key beside the column's name.
				key_x = x + self._text_width(draw, label, header_font) + 6
				draw.polygon(((key_x, header_center - 3), (key_x + 7, header_center - 3), (key_x + 3.5, header_center + 3)),
							 fill=colors["ink"])
				key_font = self._font(8, True)
				draw.text((key_x + 10, self._centered_text_y(draw, "TGT", key_font, header_center)), "TGT",
						  fill=colors["ink"], font=key_font)
			if sorted_by_day and key == "day_pl":
				# The rows follow today's impact: a small sort mark before the column's name.
				draw.polygon(((x - 10, header_center - 2), (x - 4, header_center - 2), (x - 7, header_center + 2)),
							 fill=colors["ink"])
		rows_top = top + 51
		self._draw_allocation_rule(draw, (table_left, rows_top - 4, table_right, rows_top - 1), metrics)

		rows_bottom = bottom - 6
		max_rows = int((rows_bottom - rows_top) // HOLDING_ROW_MIN_HEIGHT)
		visible = list(metrics)
		hidden = []
		if len(visible) > max_rows:
			rows_bottom = bottom - 40
			max_rows = max(int((rows_bottom - rows_top) // HOLDING_ROW_MIN_HEIGHT), 1)
			# Pinned symbols stay on the table: they take the places of the lowest-ranked others.
			keep = set(keep_symbols or ())
			pinned = {id(item) for item in visible if str(item["data"].get("symbol") or "").upper() in keep}
			others = [item for item in visible if id(item) not in pinned]
			room = max(0, max_rows - len(pinned))
			on_table = pinned | {id(item) for item in others[:room]}
			ranked = visible
			visible = [item for item in ranked if id(item) in on_table][:max_rows]
			shown = {id(item) for item in visible}
			hidden = [item for item in ranked if id(item) not in shown]
		if visible:
			row_height = min((rows_bottom - rows_top) / len(visible), HOLDING_ROW_MAX_HEIGHT)
			self._set_window_weights(metrics)
			# The bars share one scale with the shares at the window's start, so a shrunk largest
			# position still shows what it lost.
			max_weight = max((max(item["weight"], item.get("weight_then") or 0.0) for item in visible), default=0.0)
			groups = self._holding_groups(visible, metrics)
			index = 0
			for group_index, (category, items, weight, day_percent) in enumerate(groups):
				group_top = round(rows_top + index * row_height)
				for item in items:
					row_top = rows_top + index * row_height
					self._draw_holding_row(
						img,
						draw,
						(rows_left, round(row_top), table_right, round(row_top + row_height)),
						item,
						columns,
						max_weight,
					)
					index += 1
				group_bottom = round(rows_top + index * row_height)
				self._draw_holding_rail(draw, (table_left, group_top, rows_left - 4, group_bottom), category, weight,
										day_percent)
				if group_index < len(groups) - 1:
					draw.line((table_left, group_bottom - 1, table_right, group_bottom - 1), fill=colors["ink"], width=1)

		if hidden:
			self._draw_hidden_holdings_ticker(
				img,
				draw,
				box,
				[item["data"] for item in hidden],
				ticker_theme=ticker_theme,
				theme_context=theme_context,
			)

	@staticmethod
	def _set_window_weights(metrics):
		"""Each holding's share of the portfolio at the window's start as ``weight_then``: its value
		then from the window's price change at today's shares, cash and holdings without a window
		as they are now."""
		then = [item["value"] / (1 + item["window_percent"] / 100)
				if not item["is_cash"] and item["window_percent"] is not None and item["window_percent"] > -100
				else item["value"] for item in metrics]
		total = sum(then)
		for item, value in zip(metrics, then):
			item["weight_then"] = value / total * 100 if total else None

	@staticmethod
	def _holding_category(item):
		if item["is_cash"]:
			return "cash"
		return HOLDING_CATEGORY_BY_SYMBOL.get(str(item["data"].get("symbol") or "").upper(), "other")

	@classmethod
	def _holding_groups(cls, visible, metrics):
		"""The shown rows grouped by kind of investment: (kind, rows in their given order, the
		kind's share of the portfolio %, its day change % or None), the largest kind first and
		other then cash last. Shares and day count every holding of the kind, shown or not."""
		rows, totals = {}, {}
		for item in visible:
			rows.setdefault(cls._holding_category(item), []).append(item)
		for item in metrics:
			total = totals.setdefault(cls._holding_category(item), {"weight": 0.0, "pl": 0.0, "base": 0.0, "known": False})
			total["weight"] += item["weight"]
			if item["day_pl"] is not None and not item["is_cash"]:
				total["pl"] += item["day_pl"]
				total["base"] += item["value"] - item["day_pl"]
				total["known"] = True
		order = sorted(rows, key=lambda kind: (kind == "cash", kind == "other", -totals[kind]["weight"]))
		groups = []
		for kind in order:
			total = totals[kind]
			day = total["pl"] / total["base"] * 100 if total["known"] and total["base"] else None
			groups.append((kind, rows[kind], total["weight"], day))
		return groups

	def _draw_allocation_rule(self, draw, box, metrics):
		"""The rule under the column names, as the portfolio's mix: one segment per kind of
		investment in its colour, as wide as its share, in the table's group order."""
		colors = _active_stock_colors()
		left, top, right, bottom = box
		groups = self._holding_groups(metrics, metrics)
		total = sum(weight for _kind, _rows, weight, _day in groups)
		if total <= 0:
			draw.line((left, bottom, right, bottom), fill=colors["ink"], width=1)
			return
		x = float(left)
		for kind, _rows, weight, _day in groups:
			end = x + (right - left) * weight / total
			colour_key = HOLDING_CATEGORIES.get(kind, HOLDING_CATEGORIES["other"])[1]
			draw.rectangle((round(x), top, max(round(x), round(end) - 1), bottom), fill=colors[colour_key])
			x = end
		draw.line((left, bottom, right, bottom), fill=colors["ink"], width=1)

	def _draw_holding_rail(self, draw, box, category, weight, day_percent):
		"""A group's rail: a bar in its kind's colour beside the kind's name, then (room allowing)
		its share of the portfolio and its day change."""
		colors = _active_stock_colors()
		left, top, right, bottom = box
		label, colour_key = HOLDING_CATEGORIES.get(category, HOLDING_CATEGORIES["other"])
		draw.rectangle((left, top + 2, left + 4, bottom - 3), fill=colors[colour_key])
		text_left = left + 9
		name_font, figure_font = get_base_ui_font(11, bold=True), self._font(10)
		lines = [(label, name_font, None)]
		height = bottom - top
		if height >= 28:
			lines.append((f"{weight:.0f}%" if weight >= 9.5 else f"{weight:.1f}%", figure_font, None))
		if height >= 44 and day_percent is not None:
			lines.append((f"{abs(day_percent):.1f}%", figure_font, day_percent))
		line_h = 13
		y = (top + bottom) / 2 - line_h * (len(lines) - 1) / 2
		for text, font, change in lines:
			x = text_left
			if change is not None:
				self._draw_change_arrow(draw, x, y, change, size=6)
				x += 8
			text = text if self._text_width(draw, text, font) <= right - x else text[:2]
			draw.text((x, self._centered_text_y(draw, text, font, y)), text, fill=colors["ink"], font=font)
			y += line_h

	@staticmethod
	def _holding_column_positions(left, right):
		width = right - left
		positions = {"symbol": left + 18}
		for key, fraction in HOLDING_COLUMNS.items():
			if isinstance(fraction, tuple):
				positions[key] = (round(left + width * fraction[0]), round(left + width * fraction[1]))
			else:
				positions[key] = round(left + width * fraction)
		return positions

	def _draw_holdings_status(self, draw, anchor, metrics, tracking_window_label, brief=False):
		"""Right side of the HOLDINGS title row: position count, today's breadth, window; ``brief``
		keeps the figures alone (N POS, the risers and fallers by their arrows) and leaves the
		window to the trend card, for a row with more notes to carry."""
		colors = _active_stock_colors()
		right, center_y = anchor
		font = self._font(11, True)
		equities = [item for item in metrics if not item["is_cash"]]
		up = sum(1 for item in equities if (item["day_percent"] or 0) > 0.005)
		down = sum(1 for item in equities if (item["day_percent"] or 0) < -0.005)
		parts = [(f"{len(equities)} POSITIONS", None), (f"{up} UP", 1.0), (f"{down} DOWN", -1.0)]
		if brief:
			parts = [(f"{len(equities)} POS", None), (str(up), 1.0), (str(down), -1.0)]
		elif tracking_window_label:
			parts.append((tracking_window_label, None))
		x = right
		for index, (text, arrow) in enumerate(reversed(parts)):
			width = self._text_width(draw, text, font)
			x -= width
			draw.text((x, self._centered_text_y(draw, text, font, center_y)), text, fill=colors["ink"], font=font)
			if arrow is not None:
				x -= 12
				self._draw_change_arrow(draw, x, center_y, arrow, size=9)
			if index < len(parts) - 1:
				x -= 16
				draw.ellipse((x + 6, center_y - 1.5, x + 9, center_y + 1.5), fill=colors["ink"])
		return x

	def _draw_holding_row(self, img, draw, row_box, item, columns, max_weight):
		colors = _active_stock_colors()
		left, top, right, bottom = row_box
		data = item["data"]
		center_y = (top + bottom) / 2
		draw.line((left + 6, bottom - 1, right, bottom - 1), fill=colors["grid"], width=1)
		day_percent = item["day_percent"]
		indicator = colors["accent_blue"] if item["is_cash"] else self._change_color(day_percent or 0)
		draw.rectangle((left, top + 1, left + 3, bottom - 2), fill=indicator)

		logo_size = max(min(bottom - top - 2, 16), 10)
		# The marks share one slot between the day's colour bar and the symbol.
		logo = self._holding_logo_image(data.get("symbol"), logo_size, width=HOLDING_LOGO_SLOT_W)
		if logo:
			img.paste(logo, (left + 7, round(center_y - logo.height / 2)), logo)

		row_font = self._font(12)
		bold_font = self._font(12, True)
		symbol = str(data.get("symbol") or "")
		symbol_font = self._fit_font(draw, symbol, columns["price"] - columns["symbol"] - 62, 13, True, 9)

		def text_at(x, text, font, align="right"):
			if align == "right":
				x -= self._text_width(draw, text, font)
			draw.text((x, self._centered_text_y(draw, text, font, center_y)), text, fill=colors["ink"], font=font)

		text_at(columns["symbol"], symbol, symbol_font, align="left")
		if item["is_cash"]:
			text_at(columns["price"], data.get("price_text") or "USD", row_font)
		else:
			text_at(columns["price"], self._money(self._finite_float(data.get("price"))), row_font)
			self._draw_range_bar(draw, columns["range"], center_y, data)
		text_at(columns["value"], self._money(item["value"]), bold_font)

		self._draw_weight_bar(draw, columns["weight_bar"], center_y, item, max_weight)
		text_at(columns["weight"], f"{item['weight']:.1f}%", row_font)

		if day_percent is None:
			text_at(columns["day"], "-", row_font)
			text_at(columns["day_pl"], "-", row_font)
		else:
			day_text = f"{day_percent:+.2f}%"
			day_width = self._text_width(draw, day_text, row_font)
			self._draw_change_arrow(draw, columns["day"] - day_width - 11, center_y, day_percent)
			text_at(columns["day"], day_text, row_font)
			text_at(columns["day_pl"], self._signed_money(item["day_pl"] or 0.0), row_font)

		trend_left, trend_right = columns["trend"]
		window_percent = item["window_percent"]
		if item["is_cash"] or window_percent is None:
			text_at(columns["window"], "-", row_font)
			return
		self._draw_row_sparkline(
			draw,
			(trend_left, top + 3, trend_right, bottom - 4),
			item["closes"],
			self._change_color(window_percent),
		)
		text_at(columns["window"], f"{window_percent:+.1f}%", bold_font)

	def _draw_range_bar(self, draw, span, center_y, data):
		"""The 52-week range as a slim track with the price as an ink dot on it and the analysts'
		mean target as a triangle above it in its rating's colour (held to the track's ends when
		beyond them); nothing without a range."""
		colors = _active_stock_colors()
		low, high, price = (self._finite_float(data.get(key), None) for key in ("low_52w", "high_52w", "price"))
		if low is None or high is None or price is None or not 0 < low < high:
			return
		left, right = span
		track_y = round(center_y + 2)

		def at(value):
			return left + (right - left) * min(1.0, max(0.0, (value - low) / (high - low)))

		draw.line((left, track_y, right, track_y), fill=colors["grid"], width=2)
		for x in (left, right):
			draw.line((x, track_y - 3, x, track_y + 3), fill=colors["grid"], width=1)
		target = self._finite_float(data.get("target_price"), None)
		if target is not None and target > 0:
			x = at(target)
			colour = colors[RATING_COLOURS.get(str(data.get("rating") or ""), "muted")]
			draw.polygon(((x - 3.5, track_y - 8), (x + 3.5, track_y - 8), (x, track_y - 2)), fill=colour)
		x = at(price)
		draw.ellipse((x - 3, track_y - 3, x + 3, track_y + 3), fill=colors["ink"], outline=colors["panel"])

	def _holding_events(self, metrics, today):
		"""[(day, kind label, colour key, symbol)] of the holdings' ex-dividend dates from today to
		EVENT_DAYS ahead, soonest first."""
		events = []
		for item in metrics:
			data = item["data"]
			symbol = str(data.get("symbol") or "").upper()
			for key, label, colour in EVENT_KINDS:
				try:
					day = datetime.strptime(str(data.get(key) or ""), "%Y-%m-%d").date()
				except ValueError:
					continue
				if not item["is_cash"] and 0 <= (day - today).days <= EVENT_DAYS:
					events.append((day, label, colour, symbol))
			# The week's latest SEC filing, newest first after the coming dates.
			filing = data.get("sec_filing")
			try:
				filed = datetime.strptime(str(filing.get("date") or ""), "%Y-%m-%d").date()
			except (AttributeError, ValueError):
				continue
			if not item["is_cash"] and 0 <= (today - filed).days <= sec_filings.WINDOW_DAYS:
				events.append((filed, *FILING_EVENT, symbol))
		coming = sorted({event for event in events if event[1] != FILING_EVENT[0]}, key=lambda event: (event[0], event[3]))
		filed = sorted({event for event in events if event[1] == FILING_EVENT[0]}, key=lambda event: (-event[0].toordinal(), event[3]))
		return coming + filed

	def _holding_signals(self, metrics):
		"""[(pill label, colour key, [(symbol, note)])] of the holdings' insider trading (买N卖N:
		open-market buys and sells of the past three months, buyers then the most sold first) and
		short interest (its change on the report before, the largest moves first)."""
		insiders, shorts = [], []
		for item in metrics:
			data = item["data"]
			if item.get("is_cash"):
				continue
			symbol = str(data.get("symbol") or "").upper()
			buys, sells = (self._finite_float(data.get(key), 0.0) for key in ("insider_buys_3m", "insider_sells_3m"))
			if buys > 0 or sells > 0:
				note = (f"买{buys:.0f}" if buys > 0 else "") + (f"卖{sells:.0f}" if sells > 0 else "")
				insiders.append((-buys, -sells, symbol, note))
			change = self._finite_float(data.get("short_change_percent"), None)
			if change is not None and abs(change) >= SHORT_CHANGE_MIN:
				shorts.append((-abs(change), symbol, f"{change:+.0f}%"))
		groups = []
		for (label, colour), rows in ((INSIDER_SIGNAL, insiders), (SHORT_SIGNAL, shorts)):
			if rows:
				groups.append((label, colour, [row[-2:] for row in sorted(rows)[:SIGNAL_ENTRIES]]))
		return groups

	def _draw_holding_events(self, img, draw, span, center_y, metrics, today):
		"""The title row's notes, as many as fit between ``span``'s ends: the coming ex-dividend
		dates behind a solid 除息 pill and the week's filings behind 公告, each holding by the
		table's logo, its symbol (the Vanguard funds share one mark) and the date or form; then the
		insider and short-interest pills (_holding_signals)."""
		colors = _active_stock_colors()
		left, right = span
		events = self._holding_events(metrics, today)
		forms = {str(item["data"].get("symbol") or "").upper(): item["data"]["sec_filing"].get("label")
				 for item in metrics if isinstance(item["data"].get("sec_filing"), dict)}
		groups = []
		for _key, label, colour in (*EVENT_KINDS, (None, *FILING_EVENT)):
			rows = [((forms.get(symbol) or "公告") if label == FILING_EVENT[0] else (
				"TODAY" if day == today else day.strftime("%m/%d")), symbol)
				for day, kind, _colour, symbol in events if kind == label]
			if rows:
				groups.append((label, colour, [(symbol, when) for when, symbol in rows]))
		signals = self._holding_signals(metrics)
		if not (groups or signals) or right - left < 80:
			return
		pill_font, date_font, symbol_font = get_base_ui_font(10, bold=True), self._font(11), self._font(11, True)

		def group_width(label, rows):
			width = self._text_width(draw, label, pill_font) + 10 + 5 + 6
			for symbol, when in rows:
				logo = self._holding_logo_image(symbol, EVENT_LOGO_SIZE, width=EVENT_LOGO_SIZE + 4)
				width += (logo.width + 2 if logo else 0) + self._text_width(draw, symbol, symbol_font) + 3 + self._text_width(
					draw, when, date_font if when.isascii() else get_base_ui_font(10, bold=True)) + 9
			return width

		# The dates and filings keep all their entries; the insider and short-interest pills share
		# the room after them: one holding each first, then a second where it still fits.
		room = right - left - sum(group_width(label, rows) for label, _colour, rows in groups)
		shown = [1] * len(signals)
		for index, (label, _colour, rows) in enumerate(signals):
			planned = sum(group_width(name, entries[:count]) for (name, _c, entries), count in zip(signals, shown))
			if len(rows) > 1 and planned - group_width(label, rows[:1]) + group_width(label, rows) <= room:
				shown[index] = len(rows)
		groups += [(label, colour, rows[:count]) for (label, colour, rows), count in zip(signals, shown)]
		x = left
		for label, colour, rows in groups:
			pill_w = self._text_width(draw, label, pill_font) + 10
			if x + pill_w + 60 > right:
				break
			draw.rounded_rectangle((x, center_y - 8, x + pill_w, center_y + 8), radius=8, fill=colors[colour])
			draw.text((x + 5, self._centered_text_y(draw, label, pill_font, center_y)), label, fill=colors["panel"],
					  font=pill_font)
			x += pill_w + 5
			for symbol, when in rows:
				# A form named in Chinese (季报, 内部人) takes the UI face: the table's has no Chinese.
				when_font = date_font if when.isascii() else get_base_ui_font(10, bold=True)
				logo = self._holding_logo_image(symbol, EVENT_LOGO_SIZE, width=EVENT_LOGO_SIZE + 4)
				logo_w = logo.width + 2 if logo else 0
				mark_w = self._text_width(draw, symbol, symbol_font)
				if x + logo_w + mark_w + 3 + self._text_width(draw, when, when_font) > right:
					return
				if logo:
					img.paste(logo, (round(x), round(center_y - logo.height / 2)), logo)
					x += logo_w
				draw.text((x, self._centered_text_y(draw, symbol, symbol_font, center_y)), symbol, fill=colors["ink"],
						  font=symbol_font)
				x += mark_w + 3
				draw.text((x, self._centered_text_y(draw, when, when_font, center_y)), when, fill=colors["ink"],
						  font=when_font)
				x += self._text_width(draw, when, when_font) + 9
			x += 6

	def _draw_weight_bar(self, draw, span, center_y, item, max_weight):
		"""The row's weight against the largest shown, filled in its kind's colour, with the tick
		of its weight at the window's start when that moved by WEIGHT_DRIFT_MIN points or more."""
		colors = _active_stock_colors()
		bar_left, bar_right = span
		bar_top, bar_bottom = round(center_y - 3), round(center_y + 3)
		draw.rectangle((bar_left, bar_top, bar_right, bar_bottom), outline=colors["grid"], width=1)
		if max_weight <= 0:
			return
		colour = colors[HOLDING_CATEGORIES.get(self._holding_category(item), HOLDING_CATEGORIES["other"])[1]]

		def at(weight):
			return bar_left + max(2, round((bar_right - bar_left) * min(1.0, weight / max_weight)))

		fill_right = at(item["weight"]) if item["weight"] > 0 else bar_left
		if item["weight"] > 0:
			draw.rectangle((bar_left, bar_top, fill_right, bar_bottom), fill=colour)
		then = item.get("weight_then")
		if then is None or abs(then - item["weight"]) < WEIGHT_DRIFT_MIN:
			return
		tick_x = at(then)
		if tick_x > fill_right:
			# The share it lost since: an outline in its colour out to where it stood.
			draw.rectangle((fill_right, bar_top + 1, tick_x, bar_bottom - 1), outline=colour, width=1)
		draw.rectangle((tick_x - 1, bar_top - 2, tick_x, bar_bottom + 2), fill=colors["ink"])

	@staticmethod
	def _draw_row_sparkline(draw, box, closes, color):
		"""The window's closes as a line in ``color``; its end a gold star at the window's high, a
		ring at its low (within EXTREME_SLACK percent), else a dot."""
		left, top, right, bottom = box
		if len(closes) < 2 or right <= left or bottom <= top:
			return
		colors = _active_stock_colors()
		low, high = min(closes), max(closes)
		span = high - low
		last = len(closes) - 1
		points = [
			(
				left + (right - left) * index / last,
				(top + bottom) / 2 if span < 1e-9 else bottom - (bottom - top) * (close - low) / span,
			)
			for index, close in enumerate(closes)
		]
		draw.line(points, fill=color, width=2, joint="curve")
		end_x, end_y = points[-1]
		if span >= 1e-9 and closes[-1] >= high * (1 - EXTREME_SLACK / 100):
			waist = 1.5
			draw.polygon([(end_x, end_y - 5), (end_x + waist, end_y - waist), (end_x + 5, end_y), (end_x + waist, end_y + waist),
						  (end_x, end_y + 5), (end_x - waist, end_y + waist), (end_x - 5, end_y), (end_x - waist, end_y - waist)],
					 fill=colors["coin_gold"], outline=colors["ink"])
		elif span >= 1e-9 and closes[-1] <= low * (1 + EXTREME_SLACK / 100):
			draw.ellipse((end_x - 4, end_y - 4, end_x + 4, end_y + 4), fill=colors["paper"], outline=color, width=2)
		else:
			draw.ellipse((end_x - 2, end_y - 2, end_x + 2, end_y + 2), fill=color)

	def _create_dashboard(
		self,
		stock_data,
		dimensions,
		history_points=None,
		tracking_window_label=None,
		tracking_period="1mo",
		holdings_pin_symbols=None,
		holdings_sink_symbols=None,
		account_value_override=None,
		header_brand=None,
		ticker_theme=None,
		theme_context=None,
		updated_at=None,
		portfolio_meta=None,
		holdings_order="smart",
		stale_quotes=False,
		now=None,
	):
		"""Account summary and trend on top, every holding with its day and window movement below.

		``holdings_order`` "smart" ranks the rows by today's impact (see _smart_order); "value"
		keeps the pinned symbols first and the rest by value. ``now`` is the time of drawing, which
		a redraw from the last refresh's snapshot has later than ``updated_at``.
		"""
		now = now or updated_at or datetime.now()
		colors = _stock_render_colors(theme_context)
		token = _ACTIVE_STOCK_COLORS.set(colors)
		try:
			width, height = dimensions
			margin = DASHBOARD_MARGIN
			img = Image.new("RGB", (width, height), colors["paper"])
			draw = ImageDraw.Draw(img)
			window_short = self._window_short_label(tracking_period)

			self._draw_header(img, draw, width, stock_data, header_brand=header_brand,
							  updated_at=updated_at, stale_quotes=stale_quotes, now=now)

			total_value, _window_change, _window_percent = self._portfolio_totals(
				stock_data,
				account_value_override=account_value_override,
			)
			smart = str(holdings_order or "smart").strip().lower() != "value"
			if smart:
				metrics = self._smart_order([self._holding_metrics(data, total_value) for data in stock_data],
											total_value, holdings_pin_symbols, holdings_sink_symbols)
			else:
				ordered = self._ordered_holdings(stock_data, holdings_pin_symbols, holdings_sink_symbols)
				metrics = [self._holding_metrics(data, total_value) for data in ordered]
			day_change = sum(item["day_pl"] or 0.0 for item in metrics)
			day_base = total_value - day_change
			day_percent = self._finite_float(day_change / day_base * 100 if day_base else 0.0)
			all_live = all(
				item["data"].get("data_provider") == "robinhood_mcp"
				for item in metrics
				if not item["is_cash"]
			)

			is_today = all_live and self._quotes_are_of(now.date(), stock_data, updated_at or now)

			card_top, card_bottom = TOP_CARDS
			summary_right = margin + SUMMARY_CARD_WIDTH
			curve_values, supplemental_history = self._portfolio_curve(
				stock_data,
				history_points,
				period=tracking_period,
				now=updated_at,
				account_value_override=account_value_override,
			)
			curve_dates = self._curve_dates(stock_data, supplemental_history, account_value_override)
			self._draw_summary(
				img,
				draw,
				(margin, card_top, summary_right, card_bottom),
				total_value,
				day_change,
				day_percent,
				day_label="TODAY" if is_today else "LAST SESSION",
				stats=self._summary_stats(metrics, portfolio_meta, is_today),
				curve_values=curve_values,
			)
			self._draw_trend(
				img,
				draw,
				(summary_right + 12, card_top, width - margin, card_bottom),
				curve_values,
				window_short,
				dates=curve_dates,
				# Saved days before the holdings' histories have no index price to set beside them.
				benchmark=None if supplemental_history else self._benchmark(stock_data, account_value_override),
				drivers=self._day_drivers(stock_data, account_value_override),
			)
			self._draw_holdings(
				img,
				draw,
				(margin, HOLDINGS_TOP, width - margin, height - 10),
				metrics,
				tracking_window_label,
				ticker_theme,
				theme_context,
				window_short=window_short,
				sorted_by_day=smart,
				keep_symbols=self._symbols_setting(holdings_pin_symbols) if smart else None,
				today=now.date(),
			)

			return img
		finally:
			_ACTIVE_STOCK_COLORS.reset(token)

	def _curve_dates(self, stock_data, supplemental_history, account_value_override=None):
		"""The day of every value on the curve, or None when one of them has no day."""
		series = self._portfolio_series(stock_data, account_value_override=account_value_override)
		dates = [self._series_date(point["date"]) for point in supplemental_history or []]
		dates.extend(self._series_date(date_key) for date_key, _value in series)
		return dates if len(set(dates)) >= 2 and None not in dates else None

	@staticmethod
	def _closes_on(data, keys):
		"""A holding's close on each of ``keys``; a day it was not listed yet reads None."""
		history = data.get("history")
		if getattr(history, "empty", True):
			return [None] * len(keys)
		known = {str(key): float(history.loc[key, "Close"]) for key in history.index}
		return [known.get(key) for key in keys]

	def _benchmark(self, stock_data, account_value_override=None):
		"""(label, closes) of the held index fund the curve is set against, the S&P 500's before the whole
		market's; None without one that has a price on every day of the curve."""
		keys = [key for key, _value in self._portfolio_series(stock_data, account_value_override)]
		held = {str(data.get("symbol") or "").upper(): data for data in stock_data}
		for symbol, label in BENCHMARK_FUNDS.items():
			if symbol in held:
				closes = self._closes_on(held[symbol], keys)
				if closes and all(closes):
					return label, closes
		return None

	def _day_drivers(self, stock_data, account_value_override=None):
		"""{day: the holding that moved the account most that day, in the direction it went}."""
		series = self._portfolio_series(stock_data, account_value_override)
		last_keys = {}
		for key, _value in series:
			last_keys[self._series_date(key)] = key
		days = [day for day in last_keys if day is not None]
		closes = [(str(data.get("symbol") or "").upper(), self._finite_float(data.get("shares")),
				   self._closes_on(data, [last_keys[day] for day in days]))
				  for data in stock_data if not self._is_cash_holding(data)]
		drivers = {}
		for index in range(1, len(days)):
			moved = {}
			for symbol, shares, line in closes:
				if line[index] is not None and line[index - 1] is not None:
					moved[symbol] = moved.get(symbol, 0.0) + (line[index] - line[index - 1]) * shares
			total = sum(moved.values())
			if total:
				drivers[days[index]] = max(moved, key=lambda symbol: moved[symbol] * (1 if total > 0 else -1))
		return drivers

	@staticmethod
	def _source_label(stock_data):
		providers = {str(data.get("data_provider") or "yfinance") for data in stock_data}
		if "robinhood_mcp" in providers:
			return "Robinhood official real-time"
		if any(data.get("extended_hours") for data in stock_data):
			return "Yahoo realtime + extended hours"
		if "robinhood" in providers:
			providers.discard("robinhood")
			if not providers:
				return "Robinhood account data"
			return "Yahoo + Robinhood account data"
		if providers == {"massive"}:
			return "Massive market data"
		if "massive" in providers:
			return "Massive + Yahoo fallback"
		return "Yahoo Finance data"

	def generate_settings_template(self):

		"""Generate template variables for settings form"""

		template_params = super().generate_settings_template()

		template_params['period_options'] = [
			('1d', '1 Day'),
			('5d', '5 Days'),
			('1mo', '1 Month'),
			('3mo', '3 Months'),
			('6mo', '6 Months'),
			('1y', '1 Year'),
			('ytd', 'Year to Date')
		]
		template_params['data_provider_options'] = [
			('robinhood_mcp', 'Robinhood official MCP (real-time account)'),
			('auto', 'Auto: Massive first, yfinance fallback'),
			('massive', 'Massive only'),
			('yfinance', 'yfinance only'),
		]

		# Ensure settings dict is included
		if 'settings' not in template_params:
			template_params['settings'] = {}

		return template_params
