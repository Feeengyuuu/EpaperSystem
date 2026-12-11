"""The household card (家用) in the yield-curve card's place when its turn comes: one row a
number, each led by its publisher's mark where the page has the file. Labels and figures are ink;
only a change (its arrow and its size) wears its direction's colour.
"""

from utils.flat_icons import draw_icon

from . import extras, household, render


# The card's colour: a deep sea green, apart from the page's rates blue and macro red.
HOUSEHOLD_COLOUR = (0x12, 0x8A, 0x6E)
TITLE = "家用行情"
# Each row's publisher by its official mark (assets/logos/household-<feed>.png), this tall in a
# slot this wide before the label; without the files the labels start at the card's margin.
MARK_SIZE, MARK_SLOT = 13, 17
ROW_TOP, ROW_PITCH_MAX = 38, 18
# A single figure's column ends this far before the card's right margin, leaving the change its room.
CHANGE_ROOM = 54
ARROW = 8


def _mark(name):
    return render._asset(f"logos/household-{name}", MARK_SIZE)


def _change(canvas, right, y, change, digits):
    """A change right-aligned at ``right``: its size in its direction's colour after an arrow; a
    dash when it has not moved, nothing when it is not known. Returns the width it took."""
    if change is None:
        return 0
    icon, tone = render._direction(change)
    if icon == "flat":
        return canvas.text((right, y), "持平", 10, "muted", anchor="rm", bold=False)
    width = canvas.text((right, y), f"{abs(change):.{digits}f}", 11, tone, anchor="rm")
    draw_icon(canvas.draw, icon, (right - width - ARROW - 2, y - ARROW / 2), ARROW, canvas.color(tone),
              canvas.color("paper"))
    return width + ARROW + 2


def _delta(current, before):
    return None if current is None or before is None else current - before


def _single(canvas, left, right, y, value, unit, change, digits):
    """One figure (its unit small after it) with its change at the row's end."""
    _change(canvas, right, y, change, digits)
    x = right - CHANGE_ROOM
    if unit:
        x -= canvas.text((x, y), unit, 10, "muted", anchor="rm", bold=False) + 1
    render._number(canvas, (x, y), value, 12, x - left, anchor="rm")


def _groups_width(canvas, groups, size, gap):
    width = gap * (len(groups) - 1)
    for label, value, change in groups:
        moved = change is not None and render._direction(change)[0] != "flat"
        width += canvas.width(label, size - 1, bold=False) + 2 + canvas.width(value, size) + (ARROW + 1 if moved else 0)
    return width


def _groups(canvas, left, right, y, groups):
    """Several small figures, each after its own short label, set from the row's end leftwards;
    a figure that moved carries a small arrow in its direction's colour. The type and the gaps
    step down until the whole row fits beside its label."""
    for size, gap in ((11, 7), (11, 4), (10, 3), (9, 2)):
        if _groups_width(canvas, groups, size, gap) <= right - left:
            break
    x = right
    for index, (label, value, change) in enumerate(reversed(groups)):
        if index:
            x -= gap
        icon, tone = render._direction(change)
        if change is not None and icon != "flat":
            draw_icon(canvas.draw, icon, (x - ARROW + 1, y - ARROW / 2), ARROW - 1, canvas.color(tone),
                      canvas.color("paper"))
            x -= ARROW + 1
        x -= canvas.text((x, y), value, size, anchor="rm")
        x -= 2 + canvas.text((x - 2, y), label, size - 1, "muted", anchor="rm", bold=False)


def _two(value):
    """A rate to two places, halves rounded up as they are quoted (4.175 reads 4.18)."""
    return f"{value + 1e-9:.2f}"


def _rows(loaded, payload):
    """(feed, label, draw(canvas, left, right, y)) for each household number with a reading."""
    def data(name):
        return extras.feed_data(loaded, name)

    macro = ((payload or {}).get("macro") or {}).get("data") or {}
    rows = []
    for name in household.ready_rows(data):
        reading = data(name)
        if name == "pmms":
            if macro.get("mortgage30"):
                continue  # the macro tiles already carry FRED's copy of the same survey
            rows.append((name, "30年房贷", lambda canvas, left, right, y, r=reading: _single(
                canvas, left, right, y, _two(r["rate"]), "%", _delta(r["rate"], r.get("previous")), 2)))
        elif name == "tbills":
            groups = [(bill["label"], _two(bill["rate"]), _delta(bill["rate"], bill.get("previous")))
                      for bill in reading["bills"]]
            rows.append((name, "国库券", lambda canvas, left, right, y, g=groups: _groups(canvas, left, right, y, g)))
        elif name == "lpr":
            groups = [("1年", f"{reading['one']:.2f}%", _delta(reading["one"], reading.get("one_before"))),
                      ("5年", f"{reading['five']:.2f}%", _delta(reading["five"], reading.get("five_before")))]
            rows.append((name, "LPR", lambda canvas, left, right, y, g=groups: _groups(canvas, left, right, y, g)))
        elif name == "boc_usd":
            groups = [("买入", f"{reading['buy']:.2f}", None), ("卖出", f"{reading['sell']:.2f}", None)]
            rows.append((name, "中行美元", lambda canvas, left, right, y, g=groups: _groups(canvas, left, right, y, g)))
        elif name == "cn_fuel":
            rows.append((name, f"{reading.get('city') or ''}92#汽油", lambda canvas, left, right, y, r=reading: _single(
                canvas, left, right, y, f"{r['price']:.2f}", "元/升", r.get("change"), 2)))
        elif name == "au_td":
            rows.append((name, "上海金T+D", lambda canvas, left, right, y, r=reading: _single(
                canvas, left, right, y, f"{r['price']:.2f}", "元/克", _delta(r["price"], r.get("previous")), 2)))
    return rows


def draw(canvas, loaded, _now, payload=None):
    box = render.CURVE_CARD
    left, top, right, bottom = box
    canvas.draw.rounded_rectangle(box, radius=6, outline=canvas.color("rule"), width=1)
    render._accent_bar(canvas, box, HOUSEHOLD_COLOUR)
    render._card_doodles(canvas, box, "cpi", HOUSEHOLD_COLOUR)
    canvas.text((left + 10, top + 18), TITLE, 15, anchor="lm")
    x = right - 10
    for name in ("flag-cn", "flag-us"):
        flag = render._asset(name, 12)
        if flag is not None:
            x -= flag.width
            render._paste(canvas, flag, (x, top + 12))
            x -= 4
    rows = _rows(loaded, payload)[:6]
    marks = {name: _mark(name) for name, _label, _draw in rows}
    indent = MARK_SLOT if any(mark is not None for mark in marks.values()) else 0
    pitch = min(ROW_PITCH_MAX, int((bottom - 13 - top - ROW_TOP) / max(1, len(rows) - 1)))
    for index, (name, label, draw_row) in enumerate(rows):
        y = top + ROW_TOP + index * pitch
        if index:
            canvas.rule((left + 8, y - pitch / 2, right - 8, y - pitch / 2))
        mark = marks[name]
        if mark is not None:
            render._paste(canvas, mark, (round(left + 9 + (MARK_SLOT - 3 - mark.width) / 2), round(y - mark.height / 2)))
        label_right = left + 9 + indent + canvas.text((left + 9 + indent, y), label, 12, anchor="lm")
        draw_row(canvas, label_right + 6, right - 10, y)
