"""The panels that take turns in the yield curve's place (extras.py says whose turn it is): the VIX
futures curve under the day's put/call ratios, China's five indices over the yuan's central parity,
or the household numbers, each figure led by its publisher's mark. Figures are ink; colour is on the
lines, bars, marks and the direction of a change."""

from __future__ import annotations

from utils.flat_icons import draw_icon
from utils.ledger_page import BOLD, FIGURE, PLAIN

from . import extras, household, marks
from .market_panels import draw_curve
from .trend_lines import delta, direction, finite


BOX = (12, 314, 250, 472)
PUT_CALL_LABELS = (("total", "总"), ("equity", "股票"), ("index", "指数"))
# An index's change as a bar from the middle of its lane, full at this many percent.
CHINA_BAR_FULL = 3.0
# Each index by the mark of the exchange (or index company) that publishes it (assets/logos).
INDEX_MARKS = {"上证": "logos/index-sse", "深成": "logos/index-szse", "创业板": "logos/index-szse",
               "恒生": "logos/index-hsi", "恒生科技": "logos/index-hsi"}
HOUSEHOLD_ROWS = 6
# Each household number's icon; Treasury bills carry the Treasury's seal.
HOUSEHOLD_ICONS = {"pmms": ("home-dollar", "blue"), "lpr": ("building-bank", "red"), "boc_usd": ("cash", "up"),
                   "cn_fuel": ("flame", "orange"), "au_td": ("coins", "gold")}


def draw_panel(canvas, payload, now):
    loaded = payload.get("extras")
    panel = extras.shown_panel(loaded, now)
    if panel == "curve":
        draw_curve(canvas, payload, BOX)
    else:
        PANELS[panel](canvas, loaded)
    return panel


def _flags(canvas, right, y, names):
    for name in reversed(names):
        art = marks.asset(name, 11)
        if art is not None:
            right -= art.width
            marks.flag(canvas, name, right, y, 11)
            right -= 6


def _volatility(canvas, loaded):
    """The VIX futures' settlements from the nearest month out, as a curve: far above near is the
    calm shape (升水), near above far the stressed one (贴水)."""
    left, top, right, bottom = BOX
    curve = extras.feed_data(loaded, "vix_curve")
    points = curve["points"]
    spread = points[-1]["price"] - points[0]["price"]
    shape = "升水" if spread > 0 else "贴水" if spread < 0 else "持平"
    day = str(curve.get("date") or "")[5:].replace("-", "/")
    canvas.section(left, right, top + 10, "activity", "VIX 期货", "teal", note=f"远月{shape} {spread:+.2f} · {day}")
    ratios = extras.feed_data(loaded, "put_call").get("ratios") or {}
    if finite(ratios.get("total")) is not None:
        x = left + canvas.write(left, top + 34, "Put/Call", 12) + 10
        for key, label in PUT_CALL_LABELS:
            if finite(ratios.get(key)) is not None:
                x += canvas.write(x, top + 34, label, 11, PLAIN, "muted") + 4
                x += canvas.write(x, top + 34, f"{ratios[key]:.2f}", 12, FIGURE) + 11
    prices = [point["price"] for point in points]
    low, high = min(prices) - 0.2, max(prices) + 0.2
    plot = (left + 8, top + 62, right - 38, bottom - 20)
    for step in range(3):
        value = low + (high - low) * step / 2
        y = plot[3] - (plot[3] - plot[1]) * step / 2
        canvas.across(left, plot[2] + 8, y)
        canvas.write(right, y, f"{value:.1f}", 11, PLAIN, "muted", "right")
    line = canvas.line(plot, prices, "teal", width=3, low=low, high=high)
    # Every other month is named along the foot, and the far end always.
    named = set(range(0, len(points), 2))
    if len(points) - 1 not in named:
        named.discard(len(points) - 2)
        named.add(len(points) - 1)
    for index, ((x, y), point) in enumerate(zip(line, points)):
        canvas.draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=canvas.color("teal"))
        if index in (0, len(points) - 1):
            # The ends carry their settlements (21.325 rounds up, as it is quoted).
            figure = f"{point['price'] + 1e-9:.2f}"
            if index == 0 and spread > 0:
                canvas.write(x + 10, y - 1, figure, 12, FIGURE)  # beside the dot: the line climbs over it
            else:
                canvas.write(max(x, left + 16), y - 13, figure, 12, FIGURE, align="middle")
        if index in named:
            canvas.write(max(x, left + 10), bottom - 6, f"{point['month']}月", 11, PLAIN, align="middle")


def _china(canvas, loaded):
    """Shanghai, Shenzhen, ChiNext, the Hang Seng and its tech index, each with its change as a bar
    and a figure; under them the yuan's central parity, its change on the day before and its run."""
    left, top, right, bottom = BOX
    canvas.section(left, right, top + 10, "world", "中国市场", "red")
    _flags(canvas, right, top + 10, ("flag-cn", "flag-hk"))
    reading = extras.parity_reading(extras.feed_data(loaded, "parity"))
    middle, pitch = left + 170, 19 if reading is not None else 25
    for index, row in enumerate(extras.feed_data(loaded, "cn_indices")["indices"][:5]):
        y = top + 36 + index * pitch
        if index:
            canvas.across(left, right, y - pitch / 2)
        canvas.put(marks.asset(INDEX_MARKS.get(row["name"], ""), 14, width=17), left + 8, y, "middle")
        canvas.write(left + 21, y, row["name"], 13)
        canvas.write(left + 143, y, f"{row['last']:,.0f}", 13, FIGURE, align="right")
        change = row["pct"]
        reach = 18 * min(abs(change), CHINA_BAR_FULL) / CHINA_BAR_FULL
        tone = direction(change)[1]
        canvas.down(middle, y - 6, y + 6)
        if reach >= 1:
            canvas.draw.rectangle((middle - (reach if change < 0 else 0), y - 4, middle + (reach if change > 0 else 0), y + 4),
                                  fill=canvas.color(tone))
        canvas.write(right, y, f"{change:+.2f}%", 12, FIGURE, tone, "right")
    if reading is None:
        return
    value, pips, rates = reading
    y = bottom - 12
    canvas.across(left, right, y - 13)
    x = left + canvas.write(left, y, "中间价", 12) + 7
    x += canvas.write(x, y, f"{value:.4f}", 14, FIGURE) + 8
    x += canvas.change(x, y, pips, f"{abs(pips):.0f}点", 12) + 10
    if right - x >= 30:
        canvas.line((x, y - 7, right - 4, y + 7), rates, "teal")


# --- The household numbers -------------------------------------------------------------------------

def _two(value):
    """A rate to two places, halves rounded up as they are quoted (4.175 reads 4.18)."""
    return f"{value + 1e-9:.2f}"


def _single(value, unit, change):
    """One figure, its unit small after it, its change at the row's end."""
    def draw(canvas, left, right, y):
        if change is not None:
            flat = direction(change)[0] == "flat"
            if flat:
                canvas.write(right, y, "持平", 11, PLAIN, "muted", "right")
            else:
                canvas.change(right, y, change, f"{abs(change):.2f}", 12, "right")
        end = right - 48
        if unit:
            end -= canvas.write(end, y, unit, 10, PLAIN, "muted", "right") + 2
        canvas.number(end, y, value, 14, end - left, align="right")
    return draw


def _several(groups):
    """Several figures, each after its own short label and with a small arrow when it moved, set from the
    row's end leftwards; the type and the gaps step down until the row fits beside its label."""
    def moved(change):
        return change is not None and direction(change)[0] != "flat"

    def draw(canvas, left, right, y):
        for size, gap in ((13, 9), (12, 7), (11, 5), (10, 3)):
            width = sum(canvas.measure(label, size - 2, PLAIN) + 3 + canvas.measure(value, size, FIGURE)
                        + (9 if moved(change) else 0) for label, value, change in groups) + gap * (len(groups) - 1)
            if width <= right - left:
                break
        x = right
        for label, value, change in reversed(groups):
            if moved(change):
                kind, tone = direction(change)
                draw_icon(canvas.draw, kind, (x - 7, y - 3.5), 7, canvas.color(tone), canvas.color("paper"))
                x -= 9
            x -= canvas.write(x, y, value, size, FIGURE, align="right") + 3
            x -= canvas.write(x, y, label, size - 2, PLAIN, "muted", "right") + gap
    return draw


def household_rows(loaded):
    """(feed, label, draw(canvas, left, right, y)) for each household number with a reading."""
    rows = []
    for name in household.ready_rows(lambda feed: extras.feed_data(loaded, feed)):
        reading = extras.feed_data(loaded, name)
        if name == "pmms":
            rows.append((name, "30年房贷", _single(_two(reading["rate"]), "%",
                                                 delta(reading["rate"], reading.get("previous")))))
        elif name == "tbills":
            rows.append((name, "国库券", _several([(bill["label"], _two(bill["rate"]), delta(bill["rate"], bill.get("previous")))
                                                for bill in reading["bills"]])))
        elif name == "lpr":
            rows.append((name, "LPR", _several([
                ("1年", f"{reading['one']:.2f}%", delta(reading["one"], reading.get("one_before"))),
                ("5年", f"{reading['five']:.2f}%", delta(reading["five"], reading.get("five_before")))])))
        elif name == "boc_usd":
            rows.append((name, "中行美元", _several([("买入", f"{reading['buy']:.2f}", None),
                                                  ("卖出", f"{reading['sell']:.2f}", None)])))
        elif name == "cn_fuel":
            rows.append((name, f"{reading.get('city') or ''}92#汽油", _single(f"{reading['price']:.2f}", "元/升",
                                                                           reading.get("change"))))
        elif name == "au_td":
            rows.append((name, "上海金T+D", _single(f"{reading['price']:.2f}", "元/克",
                                                 delta(reading["price"], reading.get("previous")))))
    return rows


def _household(canvas, loaded):
    left, top, right, bottom = BOX
    canvas.section(left, right, top + 10, "home-dollar", "家用行情", "up")
    _flags(canvas, right, top + 10, ("flag-us", "flag-cn"))
    rows = household_rows(loaded)[:HOUSEHOLD_ROWS]
    pitch = min(24, (bottom - 10 - top - 36) / max(1, len(rows) - 1))
    for index, (name, label, draw_row) in enumerate(rows):
        y = top + 36 + index * pitch
        if index:
            canvas.across(left, right, y - pitch / 2)
        if name == "tbills":
            canvas.put(marks.publisher(canvas, "treasury", 16), left + 8, y, "middle")
        else:
            icon, colour = HOUSEHOLD_ICONS[name]
            canvas.icon(icon, left, y, 16, colour)
        taken = canvas.write(left + 21, y, label, 13, BOLD)
        draw_row(canvas, left + 27 + taken, right, y)


PANELS = {"volatility": _volatility, "china": _china, "household": _household}
