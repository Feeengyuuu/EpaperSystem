"""The owner's holdings on Money Radar: every company by its mark, the coming earnings, then their
news in turn with r/wallstreetbets' most mentioned tickers; the last filings when the SEC feed is on."""

from __future__ import annotations

import math
import re
from datetime import date

from utils.ledger_page import FIGURE, PLAIN

from . import extras, marks
from .sources import FORM_NAMES, ITEM_NAMES, days_until, newest_news, parse_time, upcoming_earnings
from .trend_lines import finite


BOX = (418, 314, 788, 472)
EARNINGS_ROWS, EARNINGS_COLUMNS, EARNINGS_PITCH = 2, 2, 19
HOUR_ICONS = {"bmo": "sunrise", "amc": "moon-stars", "dmh": "sun"}
NEWS_ROWS, NEWS_PITCH = 3, 31
CHATTER_ROWS, CHATTER_COLUMNS, CHATTER_PITCH = 4, 2, 18
WEEKDAYS = "一二三四五六日"
# What a headline is about, by the first of these words it holds, as an icon beside its age.
TOPICS = (("bitcoin", "currency-bitcoin"), ("crypto", "currency-bitcoin"),
          ("cryptocurrency", "currency-bitcoin"), ("cryptocurrencies", "currency-bitcoin"), ("etf", "chart-pie"),
          ("chip", "cpu"), ("chipmaker", "cpu"), ("chipmaking", "cpu"), ("ai", "brain"), ("robot", "brain"),
          ("robotic", "brain"), ("spacex", "rocket"), ("tax", "receipt-tax"), ("taxpayer", "receipt-tax"), ("irs", "receipt-tax"),
          ("buyback", "cash"), ("dividend", "cash"), ("holiday", "gift"), ("santa", "gift"), ("earnings", "report-money"),
          ("revenue", "report-money"), ("cash flow", "report-money"), ("price target", "target-arrow"),
          ("raises", "target-arrow"), ("hours", "clock"), ("stock", "chart-line"), ("shares", "chart-line"))


def topic_icon(title):
    # Whole words and their plurals: "Netflix" is no ETF, "first" no IRS, "Chipotle" no chip.
    text = str(title).lower().replace("-", " ")
    return next((icon for word, icon in TOPICS if re.search(rf"\b{word}(?:e?s)?\b", text)), "news")


def short_age(stamp, now):
    minutes = max(0, int((now - stamp).total_seconds() // 60))
    if minutes < 60:
        return f"{max(1, minutes)}分"
    return f"{minutes // 60}时" if minutes < 1440 else f"{minutes // 1440}天"


def draw_holdings(canvas, payload, now):
    left, top, right, _bottom = BOX
    title_right = canvas.section(left, right, top + 10, "briefcase", "我的持仓", "violet")
    _companies(canvas, payload["symbols"], title_right + 14, right, top + 9)
    _earnings(canvas, payload, now, left, right, top + 36)
    canvas.across(left, right, top + 67)
    if extras.shown_list(payload.get("extras"), now) == "chatter":
        _chatter(canvas, payload.get("extras"), left, right, top + 80)
        return
    filings = ((payload.get("filings") or {}).get("data") or {}).get("items") or []
    _news(canvas, payload, now, left, right, top + 83, NEWS_ROWS - (1 if filings else 0))
    if filings:
        _filings(canvas, payload["filings"]["data"], left, right, top + 83 + (NEWS_ROWS - 1) * NEWS_PITCH)


def _companies(canvas, symbols, left, right, y):
    """Every holding by its company's mark, spread along the heading; funds of one house share one mark."""
    for size, widest, least in ((15, 36, 8), (14, 32, 7), (13, 28, 5), (12, 24, 4)):
        row, seen = [], set()
        for symbol in symbols:
            logo = marks.holding_logo(canvas, symbol, size, widest)
            key = logo.tobytes() if logo is not None else symbol
            if key not in seen:
                seen.add(key)
                row.append((logo, symbol, logo.width if logo is not None else canvas.measure(symbol, 11)))
        used = sum(width for _logo, _symbol, width in row)
        if used + least * (len(row) - 1) <= right - left:
            break
    gap = min(26, max(least, (right - left - used) / max(1, len(row) - 1)))
    x = left
    for logo, symbol, width in row:
        if x + width > right + 1:
            break
        if logo is not None:
            canvas.put(logo, x, y)
        else:
            canvas.write(x, y, symbol, 11)
        x += width + gap


# --- Earnings ------------------------------------------------------------------------------------

def _eps_money(value):
    return f"-${abs(value):.2f}" if value < 0 else f"${value:.2f}"


def earnings_figures(item):
    """A report's consensus and year-ago earnings a share, longest wording first:
    ["预期 $4.92 · 去年 $4.34", "预期 $4.92"]; empty without a figure."""
    estimate, year_ago = finite(item.get("eps_estimate")), finite(item.get("eps_year_ago"))
    parts = ([f"预期 {_eps_money(estimate)}"] if estimate is not None else []) + (
        [f"去年 {_eps_money(year_ago)}"] if year_ago is not None else [])
    return [" · ".join(parts[:count]) for count in range(len(parts), 0, -1)]


def _earnings_window(data):
    """How far ahead the earnings list looks: Nasdaq's coming trading days, or Finnhub's 45 days."""
    days = data.get("days")
    return f"近 {days} 个交易日" if data.get("source") == "nasdaq" and isinstance(days, int) else "45 天内"


def _earnings(canvas, payload, now, left, right, top):
    """The coming reports, nearest first down two columns: the company, the day, before or after the
    market, and how long is left. One or two with earnings-a-share figures take a whole line each."""
    canvas.icon("calendar-event", left, top, 16, "violet")
    canvas.write(left + 20, top, "财报", 12)
    left += 56
    data = (payload.get("earnings") or {}).get("data") or {}
    items = upcoming_earnings(data.get("items"), now)[:EARNINGS_ROWS * EARNINGS_COLUMNS]
    if not data:
        canvas.write(left, top, "财报日历暂不可用", 12, PLAIN, "muted")
        return
    if not items:
        canvas.write(left, top, f"{_earnings_window(data)}持仓无财报", 12, PLAIN, "muted")
        return
    stacked = len(items) <= EARNINGS_ROWS and any(earnings_figures(item) for item in items)
    rows = len(items) if stacked else math.ceil(len(items) / EARNINGS_COLUMNS)
    columns = 1 if stacked else EARNINGS_COLUMNS
    gap = 16
    width = (right - left - gap * (columns - 1)) / columns
    for index, item in enumerate(items):
        column, row = divmod(index, rows)
        x0, y = left + column * (width + gap), top + row * EARNINGS_PITCH
        if row:
            canvas.across(x0, x0 + width, y - EARNINGS_PITCH / 2)
        elif column:
            canvas.down(x0 - gap / 2, y - 7, y + (rows - 1) * EARNINGS_PITCH + 7)
        marks.holding(canvas, item["symbol"], x0, y, 15, 24)
        day = date.fromisoformat(item["date"])
        x = x0 + 30 + canvas.write(x0 + 30, y, f"{day.month}/{day.day}", 13, FIGURE) + 5
        left_days = days_until(item["date"], now)
        end = x0 + width - canvas.write(x0 + width, y, "今天" if left_days == 0 else f"{left_days}天后", 12, PLAIN, "ink", "right")
        if stacked:
            x += canvas.write(x, y, f"周{WEEKDAYS[day.weekday()]}", 12, PLAIN) + 6
        icon = HOUR_ICONS.get(item.get("hour"))
        if icon and x + 14 < end:
            x += canvas.icon(icon, x, y, 14, "violet") + 8
        if stacked:
            figures = next((text for text in earnings_figures(item) if canvas.measure(text, 12, PLAIN) <= end - 10 - x), None)
            if figures:
                canvas.write(x, y, figures, 12, PLAIN)


# --- News, filings and chatter ------------------------------------------------------------------

def _news(canvas, payload, now, left, right, top, rows):
    """The newest headlines whole over two lines, each led by its company and closed by what it is
    about and its age."""
    items = newest_news(((payload.get("news") or {}).get("data") or {}).get("items") or [])[:rows]
    if not items:
        canvas.write((left + right) / 2, top + 28, "暂无持仓相关新闻", 13, PLAIN, "muted", "middle")
        return
    for index, item in enumerate(items):
        y = top + index * NEWS_PITCH
        if index:
            canvas.across(left, right, y - NEWS_PITCH / 2)
        marks.holding(canvas, item.get("symbol"), left, y, 16, 30)
        canvas.icon(topic_icon(item["title"]), right - 15, y - 7, 14, "violet")
        stamp = parse_time(item.get("time"))
        if stamp is not None:
            canvas.write(right, y + 8, short_age(stamp, now), 11, PLAIN, "muted", "right")
        lines = canvas.lines(item["title"], 12, right - 34 - left - 38, 2)
        for number, line in enumerate(lines):
            canvas.write(left + 38, y + (number - (len(lines) - 1) / 2) * 14, line, 12)


def _filings(canvas, data, left, right, y):
    """The two newest filings on one row, each with its day, form and what it means; then the
    insiders' trades of the month where there is room."""
    canvas.across(left, right, y - NEWS_PITCH / 2)
    insider = data.get("insider") or {}
    for index, item in enumerate(data["items"][:2]):
        line = y - 7 + index * 15
        marks.holding(canvas, item["symbol"], left, line, 13, 30)
        meaning = "、".join(ITEM_NAMES[code] for code in item.get("items", []) if code in ITEM_NAMES) \
            or FORM_NAMES.get(item["form"], item.get("description", ""))
        day = item["date"][5:].replace("-", "/")
        end = right
        if index == 0 and insider:
            text = f"30 天内部人交易 {sum(insider.values())} 笔"
            end -= canvas.write(right, line, text, 11, PLAIN, "muted", "right") + 10
        canvas.write(left + 38, line, f"{day} {item['form']} {meaning}", 12, PLAIN, width=end - left - 38)


def _chatter(canvas, loaded, left, right, top):
    """The most mentioned tickers in two columns: the company's logo, the ticker, the day's mentions as a
    bar and a count, then the places climbed or lost since yesterday (新 for a newcomer)."""
    x = left + canvas.icon("message-circle", left, top, 16, "orange") + 5
    canvas.write(x, top, "散户热议", 13)
    note = canvas.write(right, top, "r/wallstreetbets · 24 小时提及", 11, PLAIN, "muted", "right")
    canvas.put(marks.asset("logos/reddit", 14), right - note - 5, top, "right")
    tickers = extras.feed_data(loaded, "chatter")["tickers"][:CHATTER_ROWS * CHATTER_COLUMNS]
    most = max(row["mentions"] for row in tickers) or 1
    gap = 16
    width = (right - left - gap * (CHATTER_COLUMNS - 1)) / CHATTER_COLUMNS
    for index, row in enumerate(tickers):
        column, line = divmod(index, CHATTER_ROWS)
        x0, y = left + column * (width + gap), top + 19 + line * CHATTER_PITCH
        x1 = x0 + width
        canvas.across(x0, x1, y - CHATTER_PITCH / 2)
        canvas.put(marks.ticker_logo(canvas, row, 18, 14), x0 + 9, y, "middle")
        canvas.write(x0 + 24, y, row["ticker"], 12, width=44)
        room = x1 - 66 - (x0 + 72)
        canvas.draw.rectangle((x0 + 72, y - 3, x0 + 72 + max(2, room * row["mentions"] / most), y + 3),
                              fill=canvas.color("orange"))
        canvas.write(x1 - 30, y, f"{row['mentions']:,}", 12, FIGURE, align="right")
        move = extras.rank_move(row)
        if move is None:
            canvas.write(x1, y, "新", 11, align="right")
        elif move:
            canvas.change(x1, y, move, str(abs(move)), 11, "right")
        else:
            canvas.across(x1 - 9, x1 - 1, y, "muted", 2)
