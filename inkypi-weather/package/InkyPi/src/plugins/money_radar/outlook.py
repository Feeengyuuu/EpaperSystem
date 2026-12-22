"""The strip across Money Radar's middle: each figure of the economy now, over what the market expects next.

The present comes from BLS (or FRED), EIA and the Fed's own rate; the expectation from Kalshi's
traders (kalshi.py). Without its present a cell leads with the expectation; without either it is left out.
"""

from __future__ import annotations

from datetime import date

from utils.ledger_page import BOLD, FIGURE, PLAIN
from utils.local_wordmark import load_source_logo

from . import extras, kalshi, marks
from .trend_lines import finite


BOX = (12, 254, 788)
CELLS_LEFT = 74
SPARK_W = 46
LEAST_GAP = 15
QUARTERS = "一二三四"


def _percent(share):
    value = share * 100
    return "<1%" if value < 1 else ">99%" if value > 99 else f"{value:.0f}%"


def _line(payload, key):
    rows = ((((payload.get("macro") or {}).get("data") or {}).get("history")) or {}).get(key) or []
    return [row[1] for row in rows if isinstance(row, list) and finite(row[1]) is not None][-24:]


def _reading(payload, key):
    item = ((payload.get("macro") or {}).get("data") or {}).get(key)
    return finite(item.get("value")) if isinstance(item, dict) else None


def _month(row):
    month = kalshi.settle_month(row)
    return f"{month}月" if month else ""


def _fed(row, payload):
    outcome = kalshi.likeliest(row)
    try:
        day = date.fromisoformat(row.get("date") or "")
        label = f"{day.month}/{day.day} 议息"
    except ValueError:
        label = "下次议息"
    points = extras.feed_data(payload.get("extras"), "fed_history").get("points") or []
    rate = _reading(payload, "fed_funds")
    return {"mark": "fed", "label": label, "value": _percent(outcome["chance"]), "note": outcome["name"],
            "more": f" · 现 {rate:.2f}%" if rate is not None else "", "line": [point[1] for point in points], "colour": "blue"}


def _cpi(row, payload):
    now, expected = _reading(payload, "cpi"), finite((row or {}).get("median"))
    if now is None and expected is None:
        return None
    ahead = f"{_month(row)}预计 {expected:.1f}%" if expected is not None else "同比涨幅"
    return {"mark": "macro-cpi", "label": "CPI 同比", "value": f"{expected if now is None else now:.1f}%",
            "note": f"{_month(row)}预计" if now is None else ahead, "line": _line(payload, "cpi") if now is not None else [],
            "colour": "red"}


def _jobs(row, payload):
    now, expected = _reading(payload, "unemployment"), finite((row or {}).get("median"))
    added = f"{expected / 1e4:+.1f}万" if expected is not None else ""
    if now is None:
        return {"mark": "macro-unemployment", "label": "非农就业", "value": added, "note": f"{_month(row)}预计",
                "line": [], "colour": "red"} if added else None
    return {"mark": "macro-unemployment", "label": "失业率", "value": f"{now:.1f}%",
            "note": f"非农预计 {added}" if added else "美国劳工局", "line": _line(payload, "unemployment"), "colour": "red"}


def _petrol(row, payload):
    weeks = extras.feed_data(payload.get("extras"), "gas").get("weeks") or []
    expected = finite((row or {}).get("median"))
    national = f"全美{_month(row) or '月'}底 ${expected:.2f}" if expected is not None else ""
    if len(weeks) >= 2:
        return {"mark": "eia", "label": "加州汽油", "value": f"${weeks[-1]['price']:.2f}",
                "note": national or "每加仑 · 周均", "change": weeks[-1]["price"] - weeks[-2]["price"], "colour": "gold"}
    return {"mark": "aaa", "label": "全美汽油", "value": f"${expected:.2f}", "note": f"{_month(row) or '月'}底预计",
            "colour": "gold"} if expected is not None else None


def _growth(row, _payload):
    if finite((row or {}).get("median")) is None:
        return None
    quarter = kalshi.settle_quarter(row)
    return {"mark": "bea", "label": "GDP 年化", "value": f"{row['median']:.1f}%",
            "note": f"{QUARTERS[quarter - 1]}季度预计" if quarter else "预计", "colour": "red"}


def _recession(row, now):
    if not row:
        return None
    year = "".join(character for character in str(row.get("when") or "") if character.isdigit())[-4:]
    return {"mark": "nber", "label": "今年衰退" if year in ("", str(now.year)) else f"{year}年衰退",
            "value": _percent(row["chance"]), "note": "发生概率", "colour": "red"}


def _index(row):
    if not row:
        return None
    high = finite(row.get("high"))
    return {"mark": "spdji", "label": "标普年末", "value": f"{row['low']:,.0f}" + (f"–{round(high):,.0f}" if high else "+"),
            "size": 14, "note": f"{_percent(row['chance'])} 最可能", "colour": "violet"}


def cells(payload, now):
    """The strip's cells, left to right; the last place takes turns between recession and the S&P's year end."""
    board = kalshi.readable_rows(extras.feed_data(payload.get("extras"), "kalshi"))
    board = {series: row for series, row in board.items()
             if kalshi.row_usable(row, now, extras.USABLE_SECONDS["kalshi"])}
    last = [_recession(board.get("KXRECSSNBER"), now), _index(board.get("KXINXY"))]
    if extras.slot_index(now) % 2:
        last.reverse()
    shown = [
        _fed(board["KXFEDDECISION"], payload) if "KXFEDDECISION" in board else None,
        _cpi(board.get("KXCPIYOY"), payload), _jobs(board.get("KXPAYROLLS"), payload),
        _petrol(board.get("KXAAAGASM"), payload), _growth(board.get("KXGDP"), payload),
        next((cell for cell in last if cell), None),
    ]
    return [cell for cell in shown if cell]


def _mark(canvas, name):
    if name == "fed":
        return load_source_logo(marks.SHARED_LOGOS / "fed.png", 18, canvas.color("ink") if canvas.night else None)
    return marks.asset(name, 17, width=20) if name.startswith("macro-") else marks.publisher(canvas, name, 18)


def _width(canvas, cell):
    beside = SPARK_W + 8 if len(cell.get("line") or []) > 1 else 46 if cell.get("change") is not None else 0
    return max(22 + canvas.measure(cell["label"], 12), canvas.measure(cell["value"], cell.get("size", 18), FIGURE) + beside,
               canvas.measure(cell["note"], 11, PLAIN))


def draw(canvas, payload, now):
    left, top, right = BOX
    shown = cells(payload, now)
    if not shown:
        canvas.write((left + right) / 2, top + 28, "经济数据暂不可用", 14, BOLD, "muted", "middle")
        return
    if extras.feed_data(payload.get("extras"), "kalshi"):
        canvas.put(load_source_logo(marks.ASSETS / "logos" / "kalshi.png", 14, canvas.color("ink") if canvas.night else None),
                   left, top + 12)
    canvas.write(left, top + 31, "现在", 12)
    canvas.icon("trending-up", left + 28, top + 31, 13, "red")
    canvas.write(left, top + 46, "市场预计", 12)
    # The Fed's rate itself follows the meeting's odds when the strip has room for it.
    longer = [{**cell, "note": cell["note"] + cell.get("more", "")} for cell in shown]
    if sum(_width(canvas, cell) for cell in longer) + LEAST_GAP * (len(shown) - 1) <= right - CELLS_LEFT:
        shown = longer
    widths = [_width(canvas, cell) for cell in shown]
    gap = min(60, (right - CELLS_LEFT - sum(widths)) / max(1, len(shown) - 1))
    x = CELLS_LEFT
    for cell, width in zip(shown, widths):
        canvas.down(x - 7, top + 4, top + 52)
        canvas.put(_mark(canvas, cell["mark"]), x + 9, top + 12, "middle")
        canvas.write(x + 22, top + 12, cell["label"], 12)
        taken = canvas.write(x, top + 32, cell["value"], cell.get("size", 18), FIGURE)
        if len(cell.get("line") or []) > 1:
            canvas.line((x + taken + 8, top + 25, x + taken + 4 + SPARK_W, top + 38), cell["line"], cell["colour"], dot=2)
        elif cell.get("change") is not None:
            canvas.change(x + taken + 8, top + 33, round(cell["change"], 2), f"{abs(cell['change']):.2f}", 12)
        canvas.write(x, top + 49, cell["note"], 11, PLAIN)
        x += width + gap
