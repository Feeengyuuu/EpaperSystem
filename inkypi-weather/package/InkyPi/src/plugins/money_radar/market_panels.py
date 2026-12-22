"""Money Radar's upper half: the day's focus with its year and decade, the markets beside it, and the
Fear & Greed dial below.

The focus is the one of the dollar index, gold and the 10-year yield that stands nearest an end of its
52-week range. A chart is drawn only over the span its label names: a reading kept from before the
long histories shows its figure without one.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from datetime import datetime, timezone

from utils.ledger_page import BOLD, FIGURE, PLAIN
from utils.local_wordmark import load_source_logo

from . import extras, marks
from .sources import CURVE_POINTS, fear_greed_band
from .trend_lines import delta, finite


# symbol: (name, picture, colour, figure, axis figure)
FOCUS = {
    "DX-Y.NYB": ("美元指数", "macro-dxy", "teal", "{:.1f}", "{:.0f}"),
    "GC=F": ("黄金", "macro-gold", "gold", "${:,.0f}", "{:,.0f}"),
    "^TNX": ("10年期美债", "macro-curve", "blue", "{:.2f}%", "{:.1f}"),
}
FOCUS_BOX = (12, 58, 452, 246)
SPANS = (("1周", 7), ("1月", 30), ("3月", 91), ("1年", 364))
MEAN_DAYS = 50
YEAR_DAYS = 300  # a history shorter than this is not labelled a year
GRID_STEPS = (0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000)
LIST_BOX = (476, 58, 788)
ROW_PITCH, ROW_PLACES = 21.5, 6
MOOD_BOX = (266, 314, 402)
COIN_NAMES = {"bitcoin": "比特币", "ethereum": "以太坊", "solana": "Solana"}
# What a dollar buys elsewhere: (currency, flag, sign, decimals).
DOLLAR_BUYS = (("EUR", "flag-eu", "€", 2), ("JPY", "flag-jp", "¥", 0), ("HKD", "flag-hk", "HK$", 2))
# CNN's five bands from extreme fear to extreme greed, as the dial's arc colours them.
MOOD_COLOURS = ((0xD4, 0x20, 0x20), (0xF0, 0x8C, 0x00), (0x8C, 0x96, 0xA0), (0x6C, 0xC0, 0x4A), (0x00, 0xA8, 0x3A))
MOOD_EDGES = (0, 25, 45, 55, 75, 100)


def quotes_of(payload):
    quotes = ((payload.get("markets") or {}).get("data") or {}).get("quotes") or {}
    return {symbol: quote for symbol, quote in quotes.items()
            if isinstance(quote, dict) and finite(quote.get("last")) is not None}


def percent(current, before):
    current, before = finite(current), finite(before)
    return (current / before - 1) * 100 if current is not None and before else None


def month_day(stamp):
    day = datetime.fromtimestamp(stamp, timezone.utc)
    return f"{day.month}/{day.day}"


def reading_before(points, days):
    """The first close inside the last ``days`` of a dated line."""
    cutoff = points[-1][0] - days * 86400
    return next(value for stamp, value in points if stamp >= cutoff)


def covers_year(points):
    return len(points or []) >= 2 and points[-1][0] - points[0][0] >= YEAR_DAYS * 86400


def _edge_distance(quote):
    """How near a quote stands to an end of its 52-week range, 0 at the end itself; None without one."""
    low, high = finite(quote.get("low_52w")), finite(quote.get("high_52w"))
    if low is None or high is None or not low < high:
        return None
    share = (quote["last"] - low) / (high - low)
    return min(share, 1 - share)


def focus_symbol(quotes):
    """The figure to lead with: the nearest to an end of its 52-week range, else the first quoted."""
    quoted = [symbol for symbol in FOCUS if symbol in quotes]
    ranged = [symbol for symbol in quoted if _edge_distance(quotes[symbol]) is not None]
    return min(ranged, key=lambda symbol: _edge_distance(quotes[symbol])) if ranged else next(iter(quoted), None)


def draw_focus(canvas, payload):
    left, top, right, _bottom = FOCUS_BOX
    quotes = quotes_of(payload)
    symbol = focus_symbol(quotes)
    if symbol is None:
        canvas.icon("target-arrow", left, top + 10, 18, "blue")
        canvas.write(left + 24, top + 10, "今日焦点", 14)
        canvas.write((left + right) / 2, top + 94, "行情暂不可用", 15, BOLD, "muted", "middle")
        return
    quote, (name, picture, colour, figure, axis) = quotes[symbol], FOCUS[symbol]
    canvas.icon("target-arrow", left, top + 10, 18, colour)
    canvas.write(left + 24, top + 10, "今日焦点", 14)
    canvas.put(marks.asset(picture, 28, width=32), left, top + 40)
    canvas.write(left + 35, top + 40, name, 19)
    canvas.number(left - 2, top + 80, figure.format(quote["last"]), 46, 138)
    days = quote.get("days") if covers_year(quote.get("days")) else None
    for index, (label, change) in enumerate(_span_changes(quote, days)):
        x, y = left + (index % 2) * 68, top + 118 + (index // 2) * 34
        canvas.write(x, y, label, 11, PLAIN, "muted")
        if symbol == "^TNX":
            change = None if change is None else delta(quote["last"], quote["last"] / (1 + change / 100)) * 100
            text = "—" if change is None else f"{abs(change):.0f}基点"
        else:
            text = "—" if change is None else f"{abs(change):.1f}%"
        canvas.change(x, y + 15, None if change is None else round(change, 1), text, 12 if symbol == "^TNX" else 13)
    chart_left = left + 150
    if days is None:
        canvas.write((chart_left + right) / 2, top + 94, "一年走势待下次更新", 13, PLAIN, "muted", "middle")
        return
    _year_chart(canvas, (chart_left, top, right), days, colour, figure, axis)
    decade = (extras.feed_data(payload.get("extras"), "decade").get("lines") or {}).get(symbol)
    if decade:
        _decade_chart(canvas, (chart_left, top + 160, right), decade, quote["last"], colour, axis)


def _span_changes(quote, days):
    if days:
        return [(label, percent(quote["last"], reading_before(days, span))) for label, span in SPANS]
    return [(label, percent(quote["last"], quote.get(key))) for label, key in (("1月", "month_ago"), ("1年", "year_ago"))
            if finite(quote.get(key))]


def _grid(low, high):
    """Round values between ``low`` and ``high``, about four of them."""
    step = next((step for step in GRID_STEPS if (high - low) / step <= 4.5), GRID_STEPS[-1])
    return [index * step for index in range(math.ceil(low / step), math.floor(high / step) + 1)]


def _year_chart(canvas, box, days, colour, figure, axis):
    """A year of closes over their 50-day mean, its highest and lowest close ringed and dated."""
    left, top, right = box
    x0, y0, x1, y1 = left, top + 36, right - 30, top + 118
    values = [value for _stamp, value in days]
    low, high = min(values), max(values)
    span = high - low or 1

    def y_of(value):
        return y1 - (y1 - y0) * (value - low) / span

    canvas.write(x0, top + 8, "近 1 年", 12)
    legend = x0 + 50
    canvas.across(legend, legend + 16, top + 8, "past", 2)
    canvas.write(legend + 21, top + 8, f"{MEAN_DAYS} 日均线", 11, PLAIN, "muted")
    for value in _grid(low, high):
        canvas.across(x0, x1, y_of(value))
        canvas.write(right, y_of(value), axis.format(value), 11, PLAIN, "muted", "right")
    means, total = [], sum(values[:MEAN_DAYS])
    for index in range(MEAN_DAYS, len(values) + 1):
        means.append(total / MEAN_DAYS)
        if index < len(values):
            total += values[index] - values[index - MEAN_DAYS]
    xs = [x0 + (x1 - x0) * index / (len(values) - 1) for index in range(len(values))]
    if len(means) > 1:
        canvas.draw.line([(x, y_of(mean)) for x, mean in zip(xs[MEAN_DAYS - 1:], means)], fill=canvas.color("past"),
                         width=2)
    points = canvas.line((x0, y0, x1, y1), values, colour, width=3, dot=5)
    for index, word, offset in ((values.index(high), "最高", -13), (values.index(low), "最低", 14)):
        x, y = points[index]
        canvas.ring(x, y)
        text = f"{word} {figure.format(values[index])} · {month_day(days[index][0])}"
        width = canvas.measure(text, 12)
        canvas.write(min(max(x - width / 2, x0), x1 - width), y + offset, text, 12)
    start, end = days[0][0], days[-1][0]
    for quarter in range(5):
        # The closes are evenly spaced along the chart, so a label stands under the month it names.
        x = x0 + (x1 - x0) * quarter / 4
        month = datetime.fromtimestamp(start + (end - start) * quarter / 4, timezone.utc).month
        canvas.write(x, y1 + 30, f"{month}月", 11, PLAIN, "muted", ("left", "middle", "middle", "middle", "right")[quarter])


def _decade_chart(canvas, box, points, last, colour, axis):
    """Ten years small: how many of their months stood lower than today, and when the peak was."""
    left, top, right = box
    values = [value for _stamp, value in points]
    share = sum(value <= last for value in values) / len(values)
    years = max(1, round((points[-1][0] - points[0][0]) / (365.25 * 86400)))
    canvas.across(left, right, top - 7)
    canvas.write(left, top + 6, f"近 {years} 年", 12)
    canvas.write(left, top + 22, f"高于 {share * 100:.0f}% 的月份", 11, PLAIN)
    line = canvas.line((left + 104, top, right - 62, top + 26), values, colour)
    peak = values.index(max(values))
    canvas.write(right, top + 4, f"峰值 {axis.format(values[peak])}", 11, PLAIN, "ink", "right")
    canvas.write(right, top + 20, f"{datetime.fromtimestamp(points[peak][0], timezone.utc).year} 年", 11, PLAIN, "muted",
                 "right")
    x, y = line[peak]
    canvas.draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=canvas.color("ink"))


# --- The markets, one a line ------------------------------------------------------------------

def _yuan_year(payload):
    """(rates, latest, change on a month ago) of dollar/yuan; the rates only when they span a year."""
    rows = (((payload.get("fx") or {}).get("data") or {}).get("series") or {}).get("CNY") or []
    rows = [(str(day), float(value)) for day, value in rows if finite(value) is not None]
    if not rows:
        return [], None, None
    ordinals = [datetime.fromisoformat(day[:10]).toordinal() for day, _value in rows]
    month_ago = rows[bisect_left(ordinals, ordinals[-1] - 30)][1]
    whole = ordinals[-1] - ordinals[0] >= YEAR_DAYS
    return [value for _day, value in rows] if whole else [], rows[-1][1], percent(rows[-1][1], month_ago)


def price_text(value):
    if value >= 1000:
        return f"${value:,.0f}"
    if value >= 1:
        return f"${value:,.2f}"
    return f"${value:.4f}"


def market_rows(payload):
    """(mark, name, year line, figure, change, change's figure, its span, colour) for each market with a price."""
    quotes, rows = quotes_of(payload), []
    year, yuan, change = _yuan_year(payload)
    if yuan is not None:
        rows.append(("flag-us", "美元/人民币", year, f"{yuan:.4f}", change, "{:.2f}%", "月", "teal"))
    coin_years = extras.feed_data(payload.get("extras"), "coin_years").get("lines") or {}
    for coin in (((payload.get("crypto") or {}).get("data") or {}).get("coins") or [])[:2]:
        line = coin_years.get(coin["id"])
        rows.append((f"coin-{coin['id']}", COIN_NAMES.get(coin["id"], coin.get("name") or coin["symbol"]),
                     [*line, coin["price"]] if line else [], price_text(coin["price"]), coin.get("change_24h"), "{:.2f}%",
                     "日", "orange"))
    for symbol, mark, name, figure, colour in (("^GSPC", "sp500", "标普 500", "{:,.0f}", "violet"),
                                               ("GC=F", "macro-gold", "黄金", "${:,.0f}", "gold"),
                                               ("^TNX", "macro-curve", "10年美债", "{:.2f}%", "blue")):
        quote = quotes.get(symbol)
        if quote is None:
            continue
        line = (quote.get("series") or []) if finite(quote.get("year_ago")) is not None else []
        if symbol == "^TNX":
            moved, form = delta(quote["last"], quote.get("month_ago")), "{:.0f}基点"
            moved = None if moved is None else moved * 100
        else:
            moved, form = percent(quote["last"], quote.get("month_ago")), "{:.1f}%"
        rows.append((mark, name, line, figure.format(quote["last"]), moved, form, "月", colour))
    return rows


def draw_markets(canvas, payload):
    left, top, right = LIST_BOX
    for x, text, align in ((left + 128, "近 1 年", "middle"), (left + 226, "最新", "right"), (right, "涨跌", "right")):
        canvas.write(x, top + 7, text, 11, PLAIN, "muted", align)
    rows = market_rows(payload)
    if not rows:
        canvas.write((left + right) / 2, top + 80, "行情暂不可用", 14, BOLD, "muted", "middle")
    # Fewer markets than places share the list's height.
    pitch = ROW_PITCH * ROW_PLACES / max(ROW_PLACES - 2, len(rows))
    for index, (mark, name, year, figure, change, form, span, colour) in enumerate(rows):
        y = top + 16 + pitch * (index + 0.5)
        canvas.across(left, right, top + 16 + pitch * index)
        if mark == "flag-us":
            marks.flag(canvas, mark, left + 1, y, 12)
        elif mark == "sp500":
            canvas.put(marks.publisher(canvas, "spdji", 20), left + 11, y, "middle")
        else:
            canvas.put(marks.asset(mark, 18, width=21), left + 11, y, "middle")
        canvas.write(left + 28, y, name, 13, width=74)
        canvas.line((left + 106, y - 7, left + 150, y + 7), year, colour, dot=2)
        canvas.number(left + 226, y, figure, 15, 68, align="right")
        canvas.write(right, y, span, 10, PLAIN, "muted", "right")
        canvas.change(right - 14, y, change, "—" if change is None else form.format(abs(change)), 12, "right")
    foot = top + 27 + ROW_PLACES * ROW_PITCH
    _dollar_buys(canvas, payload, left, right - 1, foot)
    _searched_coins(canvas, payload, left, right, foot + ROW_PITCH)


def _dollar_buys(canvas, payload, left, right, y):
    """What a dollar buys in the other currencies, each by its flag."""
    series = ((payload.get("fx") or {}).get("data") or {}).get("series") or {}
    bought = [(name, f"{sign}{series[code][-1][1]:.{digits}f}") for code, name, sign, digits in DOLLAR_BUYS
              if series.get(code)]
    if not bought:
        return
    canvas.across(left, right + 1, y - 11)
    x = left + canvas.write(left, y, "1美元", 11) + 10
    widths = [22 + canvas.measure(text, 12) for _name, text in bought]
    gap = (right - x - sum(widths)) / max(1, len(bought) - 1)
    for (name, text), width in zip(bought, widths):
        taken = marks.flag(canvas, name, x, y, 11)
        canvas.write(x + taken + 5, y, text, 12)
        x += width + gap


def _searched_coins(canvas, payload, left, right, y):
    """CoinGecko's most searched coins of the day, as many as fit, each by its logo."""
    coins = [coin for coin in ((payload.get("trending") or {}).get("data") or {}).get("coins") or []
             if isinstance(coin, dict) and coin.get("symbol")]
    if not coins:
        return
    canvas.across(left, right, y - 11)
    canvas.icon("flame", left, y, 15, "orange")
    x = left + 19
    x += canvas.write(x, y, "热搜币", 12) + 10
    shown, used = [], 0
    for coin in coins:
        width = 18 + canvas.measure(coin["symbol"], 12)
        if used + width + 8 * len(shown) > right - x:
            break
        shown.append((coin, width))
        used += width
    gap = min(26, (right - x - used) / max(1, len(shown) - 1))
    for coin, width in shown:
        logo = marks.kept_logo(canvas, coin.get("logo"), 14, 14)
        canvas.put(logo, x, y)
        canvas.write(x + (18 if logo is not None else 0), y, coin["symbol"], 12)
        x += width + gap


# --- Fear & Greed --------------------------------------------------------------------------------

def gauge_point(centre, radius, score):
    angle = math.pi * (1 - score / 100)
    return centre[0] + radius * math.cos(angle), centre[1] - radius * math.sin(angle)


def _dial(canvas, centre, radius, width, score):
    box = (centre[0] - radius, centre[1] - radius, centre[0] + radius, centre[1] + radius)
    for colour, start, end in zip(MOOD_COLOURS, MOOD_EDGES, MOOD_EDGES[1:]):
        # PIL's angles run clockwise from 3 o'clock: the dial's left end is 180 degrees.
        canvas.draw.arc(box, 180 + 1.8 * start + 1, 180 + 1.8 * end - 1, fill=colour, width=width)
    canvas.draw.line((centre, gauge_point(centre, radius - width - 3, score)), fill=canvas.color("ink"), width=3)
    canvas.draw.ellipse((centre[0] - 5, centre[1] - 5, centre[0] + 5, centre[1] + 5), fill=canvas.color("ink"))


def mood_history(reading):
    """CNN's dated scores over a year, or [] (a reading kept from before they were dated has none)."""
    points = [point for point in reading.get("history") or [] if isinstance(point, list) and len(point) == 2]
    return points if covers_year(points) else []


def draw_mood(canvas, payload):
    """CNN's Fear & Greed dial over its year, then the crypto market's own index and its week."""
    left, top, right = MOOD_BOX
    canvas.section(left, right, top + 10, "gauge", "恐惧贪婪", "orange")
    canvas.put(load_source_logo(marks.ASSETS / "logos" / "cnn.png", 11), right, top + 10, "right")
    reading = (payload.get("fear_greed") or {}).get("data") or {}
    score = finite(reading.get("score"))
    if score is None:
        canvas.write((left + right) / 2, top + 72, "暂不可用", 13, BOLD, "muted", "middle")
    else:
        _dial(canvas, (left + 42, top + 66), 40, 9, score)
        canvas.write(left + 94, top + 42, f"{score:.0f}", 28, FIGURE)
        canvas.write(left + 92, top + 65, fear_greed_band(score)[1], 13, width=right - left - 92)
        _mood_year(canvas, reading, left, right, top + 82)
    days = extras.feed_data(payload.get("extras"), "crypto_mood").get("days") or []
    if days:
        y = top + 148
        canvas.across(left, right, y - 13)
        canvas.icon("currency-bitcoin", left, y, 15, "orange")
        x = left + 17 + canvas.write(left + 17, y, "加密", 12) + 4
        x += canvas.write(x, y, days[0]["value"], 15, FIGURE) + 4
        week = list(reversed(days[:7]))
        bars = right - 3 * len(week)
        canvas.write(x, y, days[0].get("name") or "", 11, BOLD, width=max(1, bars - 3 - x))
        for index, day in enumerate(week):
            tone = MOOD_COLOURS[fear_greed_band(day["value"])[0]]
            canvas.draw.rectangle((bars + index * 3, y + 7 - max(2, day["value"] * 0.16), bars + index * 3 + 1, y + 7),
                                  fill=tone)


def _mood_year(canvas, reading, left, right, top):
    points = mood_history(reading)
    if not points:
        past = [f"{label} {value:.0f}" for label, value in (("周前", finite(reading.get("week"))),
                                                          ("月前", finite(reading.get("month")))) if value is not None]
        canvas.write((left + right) / 2, top + 20, " · ".join(past), 12, PLAIN, align="middle")
        return
    values = [value for _stamp, value in points]
    low, high = min(values), max(values)
    if low < 50 < high:
        canvas.dashes(left + 2, right - 4, top + 28 - 28 * (50 - low) / (high - low))
    canvas.line((left + 2, top, right - 4, top + 28), values, "orange")
    bottom, peak = values.index(low), values.index(high)
    canvas.write(left, top + 41, f"年低 {low:.0f} · {month_day(points[bottom][0])}", 11, PLAIN)
    canvas.write(right, top + 41, f"高 {high:.0f} · {month_day(points[peak][0])}", 11, PLAIN, align="right")


# --- The Treasury yield curve ----------------------------------------------------------------------

def draw_curve(canvas, payload, box):
    """Today's yields from three months to thirty years over where they stood a month and a year
    ago, then the public debt they are paid on."""
    left, top, right, bottom = box
    canvas.section(left, right, top + 10, "building-bank", "美债收益率", "blue")
    quotes = quotes_of(payload)
    points = [(label, quotes.get(symbol)) for symbol, label in CURVE_POINTS]
    known = [quote for _label, quote in points if quote]
    debt = extras.feed_data(payload.get("extras"), "debt")
    if len(known) < 2:
        canvas.write((left + right) / 2, (top + bottom) / 2, "收益率暂不可用", 14, BOLD, "muted", "middle")
    else:
        _curve_lines(canvas, points, (left, top + 42, right, top + (102 if debt else 122)))
    if finite(debt.get("total")):
        y = bottom - 9
        canvas.across(left, right, y - 12)
        canvas.put(load_source_logo(marks.ASSETS / "logos" / "treasury.png", 17), left, y)
        canvas.write(left + 22, y, "国债总额", 12)
        x = left + 78
        x += canvas.write(x, y, f"${debt['total'] / 1e12:.2f} 万亿", 14, FIGURE)
        change = delta(debt["total"], debt.get("previous_total"))
        if change is not None:
            # The public debt's growth is a fact, not good news: its arrow keeps the page's directions.
            canvas.change(right, y, change, f"{abs(change) / 1e8:.0f}亿", 12, "right")


def _curve_lines(canvas, points, plot):
    left, top, right, bottom = plot
    legend = left + 110
    lines = (("今天", "last", "blue"), ("月前", "month_ago", "past"), ("年前", "year_ago", "gold"))
    values = [finite(quote.get(key)) for _label, quote in points if quote for _name, key, _colour in lines]
    values = [value for value in values if value is not None]
    low, high = min(values) - 0.1, max(values) + 0.1

    def y_of(value):
        return bottom - (bottom - top) * (value - low) / (high - low)

    for value in range(math.ceil(low), math.floor(high) + 1):
        canvas.across(left, right, y_of(value))
    xs = [left + 18 + (right - left - 36) * index / (len(points) - 1) for index in range(len(points))]
    for name, key, colour in reversed(lines):
        line = [(x, y_of(quote[key])) for x, (_label, quote) in zip(xs, points)
                if quote and finite(quote.get(key)) is not None]
        if len(line) < 2:
            continue
        if key == "month_ago":
            _dashed_line(canvas, line, colour)
        else:
            canvas.draw.line(line, fill=canvas.color(colour), width=3 if key == "last" else 2)
    for name, key, colour in lines:
        if not any(quote and finite(quote.get(key)) is not None for _label, quote in points):
            continue
        y = plot[1] - 31
        if key == "month_ago":
            _dashed_line(canvas, [(legend, y), (legend + 13, y)], colour)
        else:
            canvas.across(legend, legend + 13, y, colour, 2)
        legend += 17 + canvas.write(legend + 17, y, name, 11, PLAIN) + 7
    for x, (label, quote) in zip(xs, points):
        canvas.write(x, bottom + 24, label, 12, align="middle")
        if not quote:
            continue
        y, before = y_of(quote["last"]), finite(quote.get("year_ago"))
        canvas.draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=canvas.color("blue"))
        # The year-ago figure stands on its own line's far side, so the two never meet.
        lower = before is not None and before > quote["last"]
        canvas.write(x, y + (14 if lower else -12), f"{quote['last']:.2f}", 12, FIGURE, align="middle")
        if before is not None:
            canvas.write(x, y_of(before) + (-10 if lower else 11), f"{before:.2f}", 10, PLAIN, align="middle")


def _dashed_line(canvas, points, colour):
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        steps = max(1, round(math.hypot(x1 - x0, y1 - y0) / 5))
        for index in range(0, steps, 2):
            start, end = index / steps, min(1, (index + 1) / steps)
            canvas.draw.line((x0 + (x1 - x0) * start, y0 + (y1 - y0) * start, x0 + (x1 - x0) * end,
                              y0 + (y1 - y0) * end), fill=canvas.color(colour), width=2)
