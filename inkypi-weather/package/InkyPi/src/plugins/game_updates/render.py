"""Steam bulletin: one lead story, then a two-column illustrated digest."""

from datetime import datetime
from pathlib import Path
import re

from PIL import Image, ImageColor, ImageOps

from utils.content_fonts import ContentCanvas
from utils.theme_utils import contrast_ratio

from .sources import cover, logo


PLUGINS = Path(__file__).resolve().parents[1]
LOGO = PLUGINS / "game_deals/assets/steam_logo.png"
DAY = {"paper": "#ffffff", "ink": "#101922", "muted": "#243344", "rule": "#9aaebb",
       "panel": "#e2f1fb", "accent": "#005885", "on": "#ffffff", "track": "#acbec9",
       "补丁": "#00618e", "公告": "#44349b", "特卖": "#b12b22", "试玩": "#00784c", "赛事": "#a64200"}
NIGHT = {"paper": "#07111a", "ink": "#ffffff", "muted": "#d5e6ee", "rule": "#577084",
         "panel": "#132d46", "accent": "#72daff", "on": "#05131f", "track": "#7390a0",
         "补丁": "#75d4ff", "公告": "#c3b2ff", "特卖": "#ff837b", "试玩": "#77e6a0", "赛事": "#ffb755"}


def _header(c, now, posts, origin, total):
    c.draw.rectangle((0, 0, 799, 47), "#14253b")
    c.draw.polygon(((154, 0), (340, 0), (307, 47), (121, 47)), "#006295")
    for x in (345, 354, 363):
        c.draw.polygon(((x, 0), (x + 4, 0), (x - 29, 47), (x - 33, 47)), "#58cfff")
    try:
        with Image.open(LOGO) as art:
            mask = art.getchannel("A").resize((116, 35), Image.Resampling.LANCZOS)
            c.image.paste("#ffffff", (10, 6, 126, 41), mask)
    except (OSError, ValueError):
        c.text((66, 23), "STEAM", 26, "#ffffff", anchor="mm")
    c.text((231, 23), "游戏更新快报", 25, "#ffffff", anchor="mm")
    n = len({p["game"] for p in posts})
    count = str(n) if n == total else f"{n}/{total}"
    for x, tag, value in [(374, origin, f"{count} 款"), (508, "本页补丁", f"{sum(p['kind'] == '补丁' for p in posts)} 条")]:
        c.text((x, 23), tag, 13, "#bdeaff", anchor="lm")
        c.text((x + 116, 23), value, 17, "#ffffff", width=61, anchor="rm")
        c.rule((x + 124, 10, x + 124, 37), "#6a8798")
    date = f"{now:%m.%d} 周{'一二三四五六日'[now.weekday()]}"
    c.text((789, 23), f"{date}  {now:%H:%M}", 17, "#ffffff", anchor="rm", width=148)
    c.rule((0, 47, 799, 47), "#38acde", 2)


def _art(c, box, post, images):
    left, top, right, bottom = box
    size = right - left, bottom - top
    image = images.get(post.get("image")) or images.get(cover(post["game"]))
    if image is not None:
        with ImageOps.fit(image, size, method=Image.Resampling.LANCZOS) as fitted:
            c.image.paste(fitted, (left, top))
        return
    c.draw.rectangle(box, "#143048")
    for i in range(4):
        x = right - 6 - 7 * i
        c.rule((x, top, x - 20, bottom - 1), "#225e81", 3)
    h = 19 if size[0] > 200 else 13
    lines = c.wrap(post["name"], h, size[0] - 10, 2)
    for i, line in enumerate(lines):
        y = (top + bottom) / 2 + (i - (len(lines) - 1) / 2) * (h + 3)
        c.text(((left + right) / 2, y), line, h, "#ffffff", anchor="mm")


def _label(c, x, y, post, large=False):
    w, h = (55, 22) if large else (40, 17)
    color = c.color(post["kind"])
    c.draw.polygon(((x, y), (x + w, y), (x + w - 6, y + h), (x, y + h)), fill=color)
    c.text((x + w / 2 - 2, y + h / 2), post["kind"], 15 if large else 12, "on", anchor="mm")
    return x + w + 5


def _logo_contrast(cutout, background, accent):
    """Adjust only faint strokes on the small copy. A single logo can include
    both white and black lettering over transparent gaps (e.g. CS2)."""
    dark = background[0] < 128
    pixels = cutout.load()
    for y in range(cutout.height):
        for x in range(cutout.width):
            red, green, blue, alpha = pixels[x, y]
            rgb = red, green, blue
            neutral = max(rgb) - min(rgb) < 48
            if not alpha:
                continue
            if contrast_ratio(rgb, background) < (4.5 if neutral else 3):
                if neutral:
                    rgb = accent
                else:
                    rgb = tuple((v + 255) // 2 if dark else v // 2 for v in rgb)
            # Fine lines lose coverage when reduced to a fraction of a pixel.
            pixels[x, y] = (*rgb, min(255, alpha * 4 // 3))


def _paste_logo(c, mark, x, y, bounds, background):
    # Remove diffuse artwork shadows before shrinking the strokes to 17px.
    with mark.getchannel("A") as alpha, alpha.point(lambda a: max(0, (a - 90) * 255 / 165)) as mask:
        box = mask.getbbox()
        if not box:
            return 0
        with mark.crop(box) as cutout, mask.crop(box) as coverage:
            cutout.putalpha(coverage)
            cutout.thumbnail(bounds, Image.Resampling.LANCZOS)
            _logo_contrast(cutout, background, c.color("accent"))
            c.image.paste(cutout, (x + 2, int(y - cutout.height // 2)), cutout)
            return cutout.width + 9


def _brand(c, x, y, width, post, art, *, large=False):
    size, height = (16, 23) if large else (13, 17)
    name = post["name"]
    mark = art.get(logo(post["game"]))
    room = min(112 if large else 78, int(width - c.width(name, size) - 9))
    if mark is not None and room >= 38:
        step = _paste_logo(c, mark, x, y, (room, height), c.color("panel" if large else "paper"))
        x += step
        width -= step
    c.text((x, y), name, size, "accent", anchor="lm", width=width)


def _number(n):
    if n >= 10000:
        return f"{n / 10000:.1f}万"
    return f"{n:,}"


def _votes(c, x, y, p, width):
    up, down = p.get("up"), p.get("down")
    if up is None or down is None or up + down < 1:
        return
    ratio = up / (up + down)
    c.draw.rectangle((x, y, x + width, y + 5), c.color("track"))
    if ratio > 0:
        c.draw.rectangle((x, y, x + round(width * ratio), y + 5), c.color("试玩"))


def _excerpt(c, post, width, count, size):
    """Use whole sentences where possible. Prefer an explicit sale period or release
    detail over boilerplate in a two-line slot. Do not invent or translate dates."""
    text = post["body"]
    if not text or not count:
        return []
    phrases = re.split(r"(?<=[。！？])| · |——", text)
    if post["kind"] == "特卖":
        focus = r"\d+月|折扣时间|促销时间|打折时间"
    elif post["kind"] == "补丁":
        focus = r"不停服|修复|削弱|提升|平衡|新增"
    else:
        focus = r"推出|上线|登陆|开幕|回归|新英雄|夺得|限时"
    # Avoid tiny isolated sentences when there is room for the original paragraph.
    if count <= 2:
        for phrase in phrases:
            if len(phrase) >= 13 and re.search(focus, phrase):
                # A title quoted again in the middle of a sentence costs most of
                # a line on the small cards; the game name is already just above.
                if post["kind"] == "试玩":
                    phrase = re.sub(r"《([^》]+)》", lambda m: "" if m.group(0) in post["title"] else m.group(0),
                                    phrase)
                lines = c.wrap(phrase, size, width, count, bold=False)
                if post["kind"] == "试玩" and lines and lines[-1].endswith("…"):
                    # Prefer a date range + a whole eligibility or content clause.
                    for _ in range(3):
                        phrase = phrase.rpartition("，")[0]
                        if len(phrase) < 14:
                            break
                        lines = c.wrap(phrase, size, width, count, bold=False)
                        if lines and not lines[-1].endswith("…"):
                            break
                if lines and not lines[-1].endswith("…"):
                    return lines
    lines = c.wrap(text, size, width, count, bold=False)
    if lines and lines[-1].endswith("…"):
        tail = re.match(r"^(.+[。！？])|^(.+) · ", lines[-1])
        if tail:
            lines[-1] = (tail.group(1) or tail.group(2)).strip()
    return lines


def _hero(c, post, art, now, tall):
    height = 227 if tall else 150
    top, bottom = 55, 55 + height
    c.draw.rectangle((9, top, 790, bottom), c.color("panel"))
    _art(c, (9, top, 324, bottom - 53 if tall else bottom), post, art)
    if tall:
        c.draw.rectangle((9, bottom - 53, 324, bottom), "#14253b")
        c.text((20, bottom - 37), post["name"], 17, "#ffffff", width=290, anchor="lm")
        c.text((20, bottom - 15), f"STEAM  /  APP {post['game']}", 12, "#bdeaff", anchor="lm")
    c.rule((324, top, 324, bottom), "accent", 3)
    center = top + 17
    x = _label(c, 336, top + 6, post, True)
    _brand(c, x, center, 224, post, art, large=True)
    stamp = datetime.fromtimestamp(post["at"], now.tzinfo)
    date = stamp.strftime("%m/%d %H:%M" if stamp.year == now.year else "%Y/%m/%d")
    c.text((779, center), ("缓存  " if post["stale"] else "") + date, 13, "muted", anchor="rm")
    title = post["title"]
    topic, sep, remainder = post["body"].partition(" · ")
    if sep and 2 < len(topic) <= 20 and not re.search(r"[。！？]", topic) and c.width(title + " · " + topic, 21) < 442:
        title += " · " + topic
        post = dict(post, body=remainder)
    title_size = 21 if c.width(title, 21) <= 442 else 18
    lines = c.wrap(title, title_size, 442, 2)
    y = top + 46
    for line in lines:
        c.text((336, y), line, title_size, anchor="lm")
        y += title_size + 3
    y -= 2
    remaining = max(1, (bottom - 33 - y) // 16 + 1)
    for line in _excerpt(c, post, 442, remaining, 14):
        c.text((336, y), line, 14, "muted", anchor="lm", bold=False)
        y += 16
    c.rule((336, bottom - 25, 780, bottom - 25), "rule")
    y = bottom - 13
    if post.get("up") is not None and post.get("down") is not None:
        c.text((336, y), "赞 " + _number(post["up"]), 13, "试玩", anchor="lm", width=90)
        _votes(c, 428, y - 2, post, 88)
        c.text((529, y), "踩 " + _number(post["down"]), 13, "特卖", anchor="lm", width=94)
    else:
        c.text((336, y), "Steam 官方公告", 13, "accent", anchor="lm")
    suffix = f"评论 {_number(post['comments'])}" if post.get("comments") is not None else f"APP {post['game']}"
    c.text((779, y), suffix, 13, "accent", anchor="rm")


def _single(c, post, art, now):
    """One post: enlarge its art and print the body once, across the full page."""
    _art(c, (9, 56, 492, 291), post, art)
    c.draw.rectangle((492, 56, 790, 290), fill=c.color("panel"))
    x = _label(c, 505, 66, post, True)
    _brand(c, x, 77, 212, post, art, large=True)
    stamp = datetime.fromtimestamp(post["at"], now.tzinfo)
    date = stamp.strftime("%Y/%m/%d  %H:%M")
    c.text((505, 110), ("缓存  " if post["stale"] else "") + date, 14, "muted", anchor="lm")
    for i, line in enumerate(c.wrap(post["title"], 21, 273, 4)):
        c.text((505, 142 + i * 25), line, 21, anchor="lm")
    c.rule((505, 245, 779, 245), "rule")
    if post.get("up") is not None and post.get("down") is not None:
        c.text((505, 267), "赞 " + _number(post["up"]), 15, "试玩", anchor="lm", width=92)
        _votes(c, 608, 265, post, 55)
        c.text((778, 267), "踩 " + _number(post["down"]), 15, "特卖", anchor="rm", width=108)
    else:
        c.text((505, 267), f"STEAM  /  APP {post['game']}", 16, "accent", anchor="lm")
    text = post["body"] or "该公告未附文字说明。"
    for i, line in enumerate(c.wrap(text, 16, 776, 8, bold=False)):
        c.text((12, 308 + i * 21), line, 16, "ink", anchor="lm", bold=False)


def _card(c, box, post, art, now):
    x, y, r, b = box
    h = b - y
    wide = r - x > 500
    poster = min(235 if wide else 120, round((h - 27) * 2.13))
    left = x + poster + 9
    thumb_h = min(h - 23, round(poster * (0.5625 if post.get("image") in art else 0.467)))
    top = y + max(5, (h - thumb_h - 16) // 2)
    _art(c, (x, top, x + poster, top + thumb_h), post, art)
    stamp = datetime.fromtimestamp(post["at"], now.tzinfo)
    date = stamp.strftime("%m/%d  %H:%M" if stamp.year == now.year else "%Y/%m/%d")
    c.text((x + poster / 2, top + thumb_h + 9), ("缓存 " if post["stale"] else "") + date,
           11, "muted", anchor="mm", width=poster)
    lead = _label(c, left, y + 6, post)
    votes = f"赞 {_number(post['up'])}" if post.get("up") is not None else ""
    c.text((r, y + 14), votes, 12, "accent", anchor="rm")
    _brand(c, lead, y + 14, r - lead - c.width(votes, 12) - 4, post, art)
    width = r - left
    title = re.sub(r"^《" + re.escape(post["name"]) + r"》\s*(?=.{6})", "", post["title"])
    title = re.sub(r"\s*\|\s*", " ", title)
    fontsize = next((s for s in (16, 15, 14, 13) if c.width(title, s) <= width), 14)
    titles = c.wrap(title, fontsize, width, 2)
    middle = y + 35
    for line in titles:
        c.text((left, middle), line, fontsize, anchor="lm")
        middle += 18
    count = max(0, (b - 10 - middle) // 15 + 1)
    if count and post["body"]:
        for line in _excerpt(c, post, width, count, 13):
            c.text((left, middle), line, 13, "muted", anchor="lm", bold=False)
            middle += 15


def render_page(dimensions, posts, images, night, now, origin, total):
    colors = {k: ImageColor.getrgb(v) for k, v in (NIGHT if night else DAY).items()}
    c = ContentCanvas(colors, profile="steam")
    _header(c, now, posts, origin, total)
    tall = len(posts) <= 5
    more = posts[1:]
    top = 289 if tall else 212
    if more:
        _hero(c, posts[0], images, now, tall)
    else:
        _single(c, posts[0], images, now)
    columns = 2 if len(more) >= 3 else 1
    n = (len(more) + columns - 1) // columns
    for i in range(n):
        y = top + (476 - top) * i // n
        end = top + (476 - top) * (i + 1) // n
        c.rule((9, y, 790, y), "rule")
        pair = more[i * columns:(i + 1) * columns]
        if len(pair) == 1:
            _card(c, (9, y, 790, end), pair[0], images, now)
        else:
            c.rule((399, y + 6, 399, end - 5), "rule")
            _card(c, (9, y, 391, end), pair[0], images, now)
            _card(c, (407, y, 790, end), pair[1], images, now)
    c.rule((9, 476, 790, 476), "accent", 2)
    if tuple(dimensions) == c.image.size:
        return c.image
    return c.image.resize(tuple(dimensions), Image.Resampling.LANCZOS)
