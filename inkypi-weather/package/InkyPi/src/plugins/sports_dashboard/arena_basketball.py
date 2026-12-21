"""Full-width CBA match, with pre-game comparisons or a verified line score."""

from plugins.outside_now import render

from .arena_render import _feature_score, _fit, _quarters


def _comparison(canvas, label, home, away, x, y, room, size):
    size = _fit(canvas, f"{label}  {home}–{away}", size, room, minimum=8)
    x -= canvas.width(f"{label}  {home}–{away}", size) / 2
    x += canvas.text((x, y), label, size, "accent", anchor="lm") + canvas.width("  ", size)
    colors = ("ink", "ink") if home == away else ("up", "down") if home > away else ("down", "up")
    x += canvas.text((x, y), str(home), size, colors[0], anchor="lm")
    x += canvas.text((x, y), "–", size, anchor="lm")
    canvas.text((x, y), str(away), size, colors[1], anchor="lm")


def periods_for_display(quarters, bucket):
    rows = list(zip(*quarters)) if quarters else []
    if bucket == "live":
        # The feed frequently includes 0–0 columns for quarters that have not started.
        while rows and rows[-1] == (0, 0):
            rows.pop()
    return rows


def draw_periods(canvas, rows, left, right, y):
    step = (right - left) / len(rows)
    for i, (home, away) in enumerate(rows):
        if i:
            x = round(left + step * i)
            canvas.rule((x, y - 8, x, y + 8))
        x = round(left + step * (i + 0.5))
        label = f"Q{i + 1}" if i < 4 else f"OT{i - 3}"
        _comparison(canvas, label, home, away, x, y, step - 4, 15 if step > 90 else 11)


def _form(canvas, games, x, y, room):
    wins = sum(games)
    label = f"近{len(games)}场 {wins}胜{len(games) - wins}负"
    dots = len(games) * 10 + 4 if canvas.width(label, 12) + len(games) * 10 + 4 <= room else 0
    size = _fit(canvas, label, 13, room - dots)
    canvas.text((x - dots // 2, y), label, size, width=room - dots, anchor="mm")
    if dots:
        start = round(x + (canvas.width(label, size) - dots) / 2) + 9
        for i, won in enumerate(games):
            cx = start + 10 * i
            canvas.draw.ellipse((cx - 3, y - 3, cx + 3, y + 3), fill=canvas.color("up" if won else "down"))


def _leader(canvas, player, images, x, y, room):
    # Keep the points visible even when the player has a long translated name.
    icon = images.get(player.get("icon"))
    badge = (18 if room < 88 else 21) if icon is not None else 0
    points = f"{player['points']}分"
    name = player["name"]
    size = _fit(canvas, f"{name} {points}", 13, room - badge)
    name = canvas.fit(name, size, room - badge - canvas.width(points, size) - 4)
    label = f"{name} {points}"
    if icon is not None:
        render.place_art(canvas, [render.portrait(icon, badge - 3)], x - (canvas.width(label, size) + badge) / 2, y)
    canvas.text((x + badge // 2, y), label, size, anchor="mm")


def draw_basketball(canvas, match, model, images, now, box):
    """Both columns follow the teams' order in the score, even for past meetings."""
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    center = (left + right) // 2
    detail = (model.get("details") or {}).get(match.get("id")) or {}
    played = match["bucket"] in ("live", "result")
    quarters = _quarters(detail, match, width) if played else None
    periods = periods_for_display(quarters, match["bucket"])
    home, away = match.get("home_score"), match.get("away_score")
    stats = detail.get("team_stats") or {}
    counters = []
    if played and stats.get("得分") == [home, away] and height >= 102:
        counters = [(key, stats[key]) for key in ("篮板", "助攻", "抢断", "盖帽") if key in stats]
    form = detail.get("form") or {}
    ranks = detail.get("ranks") or {}
    scorers = (detail.get("scorers") or {}) if played else {}
    meetings = detail.get("meetings") if not played else None
    if not (periods or counters or form or ranks or scorers or meetings):
        return False

    footer = bool(periods or meetings or form or counters)
    rule = bottom - (47 if periods and counters else min(34, height // 3)) if footer else bottom
    y = (top + rule) // 2
    score_room = min(160, width // 3) if played else 108
    _feature_score(canvas, match, now, center, y - 7 if played else y, score_room, False)
    if played and home is not None and away is not None:
        gap = abs(home - away)
        caption = f"分差 {gap} 分" if gap else "平分"
        canvas.text((center, y + 17), caption, 12, anchor="mm")

    if footer:
        canvas.rule((left, rule, right, rule))
        baseline = rule + 12 if periods and counters else (rule + bottom) // 2
        if periods:
            draw_periods(canvas, periods, left, right, baseline)
        elif meetings:
            _comparison(canvas, f"近{sum(meetings)}次交锋", *meetings, center, baseline, 130, 13)
        if counters:
            step = width / len(counters)
            for i, (label, pair) in enumerate(counters):
                _comparison(canvas, label, *pair, left + step * (i + 0.5),
                            bottom - 11 if periods else baseline, step - 5, 12)

    for side, sign in (("home", -1), ("away", 1)):
        edge = left if side == "home" else right
        side_w = (width - score_room) // 2 - 3
        size = min(58, side_w // 3, rule - top - 2)
        art, _ = render.side_art(match, side, model, images, canvas.color("rule"), size=size)
        used = render.place_art(canvas, art, edge, y, right=side == "away")
        room = side_w - (used + 5 if used else 0)
        x = edge - sign * (side_w - room // 2)
        scorer = scorers.get(side)
        rank = ranks.get(side)
        name = match[side]
        canvas.text((x, y - 11 if scorer or rank else y), name, _fit(canvas, name, 18, room),
                    width=room, anchor="mm")
        if scorer:
            _leader(canvas, scorer, images, x, y + 12, room)
        elif rank:
            canvas.text((x, y + 12), f"排名第{rank}", 13, anchor="mm")
        if not periods and not counters and form.get(side):
            segment = (width - (140 if meetings else 0)) // 2
            _form(canvas, form[side], edge - sign * segment // 2, baseline, segment - 6)
    return True
