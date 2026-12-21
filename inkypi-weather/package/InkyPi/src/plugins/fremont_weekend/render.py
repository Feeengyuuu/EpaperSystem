"""One 800 × 480 guide. Dates, event and gate hours are in Fremont local time."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageOps

from plugins.base_plugin.source_book import STALE_CACHE, UNAVAILABLE, parse_utc
from utils.local_wordmark import load_source_logo, paste_local_wordmark
from utils.page_canvas import PageCanvas

from . import sources
from .art import panorama

ASSETS = Path(__file__).parent / "assets"
DAY = {"paper": "#fffdf3", "ink": "#152c2a", "muted": "#354646", "rule": "#a8b7aa",
       "green": "#00644d", "blue": "#005085", "red": "#bd391e", "gold": "#ffd469",
       "tint": "#e4f2e6", "warm": "#ffe9c1", "sky": "#e4f3fe", "white": "#ffffff"}
NIGHT = {"paper": "#000000", "ink": "#fff9e3", "muted": "#dce5de", "rule": "#557471",
         "green": "#72e3bc", "blue": "#8dcaff", "red": "#ff895e", "gold": "#ffd469",
         "tint": "#082923", "warm": "#31190f", "sky": "#081c31", "white": "#ffffff"}
AUDIENCES = {"Adults": "成人", "Babies & Toddlers": "婴幼儿", "Everyone": "全年龄", "Teens": "青少年",
             "Kids": "儿童", "Seniors": "长者", "Preschoolers": "学龄前"}
# Keep the provider title below a short Chinese label for recurring local programs.
PROGRAMS = {"Fremont Adult Tabletop Gamers": "成人桌游会", "Funday Family Board Games": "亲子桌游日",
            "Open Sew": "自由缝纫工坊", "Holiday Music Hour at the Library": "节日音乐会",
            "Teen Gamers Club": "青少年游戏社", "Spin a Yarn - Adult Craft Social": "成人手工交流",
            "3D Printing 101": "3D 打印入门", "English Buddies": "英语伙伴",
            "Adult Tai Chi": "成人太极", "Chess for Kids": "少儿国际象棋",
            "English Conversation Club for Kids": "少儿英语会话",
            "Youth Journalism Workshop": "青少年新闻工作坊", "New Year's Eve Dance Party": "跨年舞会"}


def _label(c, box, text, fill, color="paper", size=12):
    x, y, r, b = box
    c.draw.rounded_rectangle(box, radius=4, fill=c.color(fill))
    c.text(((x + r) / 2, (y + b) / 2 - 1), text, size, color, anchor="mm", width=r - x - 4)


def _head(c, now, start, night):
    c.image.paste(panorama(night))
    c.text((11, 12), "EAST BAY  /  CALIFORNIA", 11, "green", anchor="lm", width=273)
    c.text((13, 39), "FREMONT", 31, "gold", anchor="lm", width=165)
    c.text((11, 37), "FREMONT", 31, "green", anchor="lm", width=165)
    c.text((177, 37), "周末手册", 29, "red", anchor="lm", width=126)
    c.text((790, 18), f"{start:%m.%d} — {start + timedelta(days=2):%m.%d}", 20, "ink",
           anchor="rm", width=153)
    c.text((789, 40), f"周{sources.WEEKDAYS[now.weekday()]}  {now:%m/%d  %H:%M} PT",
           12, "ink", anchor="rm", width=152)
    c.rule((0, 69, 799, 69), "ink", 2)


def _forecast_icon(c, x, y, code):
    d = c.draw
    if code < 3:
        d.ellipse((x-12, y-13, x+6, y+5), "#ffb719", outline="#d67e09", width=2)
    if code:
        for a, b, r in ((-6, 0, 6), (1, -4, 8), (8, 0, 6)):
            d.ellipse((x+a-r, y+b-r, x+a+r, y+b+r), fill=c.color("blue"))
        d.rectangle((x-6, y-2, x+8, y+6), fill=c.color("blue"))
        if code > 50:
            for dx in (-6, 1, 8):
                d.line((x+dx+1, y+8, x+dx-1, y+12), fill=c.color("blue"), width=2)


def _condition(code):
    if code <= 3:
        return ("晴", "晴间云", "多云", "阴")[code]
    if code >= 95:
        return "雷雨"
    if 71 <= code <= 77 or code in (85, 86):
        return "降雪"
    if code in (45, 48):
        return "有雾"
    if code in (80, 81, 82):
        return "阵雨"
    return "小雨" if code in (51, 53, 55) else "降雨"


def _forecast(c, data, now, start):
    for i in range(3):
        day = start + timedelta(days=i)
        x = 9 + i * 263
        info = data.get("days", {}).get(day.isoformat())
        c.draw.rounded_rectangle((x, 76, x+255, 119), radius=6, fill=c.color("sky" if i != 1 else "warm"))
        c.text((x+8, 88), "周" + "五六日"[i], 15, "red" if i else "blue", anchor="lm")
        c.text((x+8, 107), day.strftime("%m/%d"), 11, "ink", anchor="lm")
        if info:
            _forecast_icon(c, x+65, 96, info["code"])
            c.text((x+89, 88), _condition(info["code"]), 15, anchor="lm", width=48)
            c.text((x+89, 107), f"降水 {info['rain']}%", 12, "blue", anchor="lm", width=72)
            c.text((x+244, 87), f"{info['lo']}–{info['hi']}°C", 18, anchor="rm", width=95)
            c.text((x+244, 107), f"日落 {info['sunset']}", 12, "muted", anchor="rm")
        else:
            label = "已过" if day < now.date() else "天气待更新"
            c.text((x+152, 97), label, 15, "muted", anchor="mm")


def _picture(c, photos, url, box, alt, tint):
    if not url or url not in photos:
        _label(c, box, alt, tint, "ink", 16)
        return
    x, y, right, bottom = box
    with ImageOps.fit(photos[url], (right - x, bottom - y), method=Image.Resampling.LANCZOS) as thumb:
        c.image.paste(thumb, (x, y))
    c.draw.rectangle(box, outline=c.color("rule"))


def _row(c, row, y, h, photos, start):
    when = datetime.fromisoformat(row["start"])
    end = datetime.fromisoformat(row["end"])
    later = when.date() > start + timedelta(days=2)
    key = "green" if later else ("red" if when.weekday() == 6 else "blue")
    middle = int(y + h / 2)
    c.rule((10, y, 435, y))
    day = sources.WEEKDAYS[when.weekday()]
    stamp = ("下期" if later else "周" + day) + when.strftime(" %m/%d")
    _label(c, (10, middle-29, 85, middle-10), stamp, key, size=11)
    c.text((47, middle), f"{when:%H:%M}", 18, "ink", anchor="mm", width=73)
    c.text((47, middle+19), f"至 {end:%H:%M}", 12, "muted", anchor="mm")
    _picture(c, photos, row.get("image"), (92, middle-29, 172, middle+29), "图书馆", "sky")
    title = row["title"]
    label = PROGRAMS.get(title)
    if label:
        c.text((180, middle-22), label, 17, key, anchor="lm", width=173)
        c.text((180, middle), title, 13, "ink", anchor="lm", width=255)
    else:
        for i, line in enumerate(c.wrap(title, 15, 254, 2)):
            c.text((180, middle-22+i*21), line, 15, anchor="lm", width=254)
    people = " / ".join(AUDIENCES.get(a, a) for a in row["audiences"])
    room = (row.get("room") or "").replace("Alternative location: ", "备选 ").replace(
        "In The Spark, on the 2nd floor", "二楼 The Spark")
    detail = "  ·  ".join(s for s in (people, room) if s)
    reg = row.get("registration")
    if reg:
        _label(c, (374, middle+11, 434, middle+29), reg, "warm", "red", 11)
    c.text((180, middle+20), detail or "Fremont Library", 12, "muted", anchor="lm", width=188 if reg else 254)


def _venue_mark(c, brand, right, top, height, ink):
    """Use each mark's transparency as ink, leaving the underlying row visible."""
    mark = load_source_logo(ASSETS / (brand + ".png"), height)
    if mark is None:
        c.text((right, top + height // 2), brand.upper(), 11, ink, anchor="rm")
        return
    with mark:
        x = right - mark.width
        seal_width = height if brand == "pcfma" else 0
        if seal_width:
            # The square seal is full colour. Only its white wordmark needs theme ink.
            with mark.crop((0, 0, seal_width, height)) as seal:
                c.image.paste(seal, (x, top), seal)
        with mark.getchannel("A") as alpha, alpha.crop((seal_width, 0, mark.width, height)) as mask:
            c.image.paste(c.color(ink), (x + seal_width, top, right, top + height), mask)


def _address(c, text, y, pin, background, *, library=False):
    if not text:
        if library:
            c.text((427, y), "Alameda County Library", 13, "paper", anchor="rm", width=215)
        else:
            c.text((568, y), "地址待更新", 13, anchor="lm")
        return
    size = next((s for s in (13, 12, 11) if c.width(text, s) <= 200), 11)
    if library:
        width = c.text((427, y), text, size, "paper", anchor="rm", width=200)
        x = 417 - round(width)
    else:
        c.text((584, y), text, size, anchor="lm", width=200)
        x = 573
    c.draw.ellipse((x-5, y-7, x+5, y+3), fill=c.color(pin))
    c.draw.polygon(((x-4, y+1), (x+4, y+1), (x, y+7)), fill=c.color(pin))
    c.draw.ellipse((x-2, y-4, x+2, y), fill=c.color(background))


def _library(c, data, photos, start):
    c.draw.rectangle((9, 126, 435, 155), fill=c.color("blue"))
    _venue_mark(c, "acl", 54, 127, 27, "paper")
    c.text((61, 139), "Fremont 图书馆", 16, "paper", anchor="lm", width=147)
    _address(c, data["library"].get("address"), 140, "paper", "blue", library=True)
    top = 156
    if data["library"].get("regular"):
        c.draw.rectangle((9, 156, 435, 176), fill=c.color("sky"))
        for i in range(3):
            hours = sources.library_hours(data["library"], start + timedelta(days=i)) or "时间待核实"
            c.text((15 + 141*i, 165), f"周{'五六日'[i]}  {hours}", 12, "red" if hours == "闭馆" else "ink",
                   anchor="lm", width=136)
        top = 177
    rows = data["agenda"]
    h = (448 - top) / max(3, len(rows))
    for i, row in enumerate(rows):
        _row(c, row, round(top+i*h), h, photos, start)
    if len(rows) < 3:
        y = round(top + len(rows)*h)
        c.rule((10, y, 435, y))
        notices = data["alerts"].get("notices", [])[1:3]
        if not rows:
            label = "暂无后续场次" if data["library"] else "图书馆活动待更新"
            c.text((15, y+22), label, 16, "ink", anchor="lm")
            c.text((430, y+22), "aclibrary.org", 14, "blue", anchor="rm")
            y += 45
        if notices:
            c.text((15, y+15), "周边公园公告", 15, "red", anchor="lm")
            for i, message in enumerate(notices):
                c.text((15, y+40+23*i), message, 12, anchor="lm", width=412)
        else:
            c.text((15, y+20), "周末行前查询", 15, "green", anchor="lm")
            c.text((15, y+46), "东湾步道  ·  ebparks.org/alerts-closures", 14, anchor="lm")
            c.text((15, y+69), "市集安排  ·  pcfma.org/irvington", 14, anchor="lm")


def _destinations(c, data, photos, start, now):
    for i, (name, title, tag, color, tint) in enumerate((
        ("market", "Irvington", "农贸市集", "red", "warm"),
        ("mission", "Mission Peak", "徒步", "green", "tint"),
        ("hills", "Coyote Hills", "湿地", "green", "tint"),
    )):
        y = 126 + 109*i
        item = data.get(name) or {}
        c.draw.rectangle((444, y, 790, y+102), fill=c.color(tint))
        c.draw.rectangle((444, y, 448, y+102), fill=c.color(color))
        _picture(c, photos, item.get("image"), (449, y, 560, y+102), tag, "sky")
        _label(c, (450, y+78, 509, y+101), tag, color)
        c.text((568, y+14), title, 18, "ink", anchor="lm", width=110 if not i else 152)
        _venue_mark(c, "pcfma" if not i else "ebrpd", 786, y+1, 31, "ink" if not i else "green")
        if name == "market":
            label = "周日常规"
            hours = item.get("hours")
            highlight = item.get("highlight")
            highlight = {"Baked Goods": "烘焙点心", "Oranges": "橙子", "Mandarins": "橘子",
                         "Apples": "苹果", "Strawberries": "草莓", "Persimmons": "柿子"}.get(highlight, highlight)
            detail = f"当季推荐  ·  {highlight}" if highlight else "节假日以市集公告为准"
        elif name == "mission":
            label = "Ohlone 入口"
            hours = item.get("schedule", [""])[0]
        else:
            label = "公园大门"
            days = [start + timedelta(days=j) for j in range(3) if start + timedelta(days=j) >= now.date()]
            times = [sources.gate_hours(item.get("schedule", []), d) for d in days]
            if len(set(times)) > 1:
                label = "周" + sources.WEEKDAYS[days[0].weekday()] + " 大门"
            hours = times[0]
        if name != "market":
            parking = f"停车 {item['parking']} / 辆" if item.get("parking") else ""
            detail = "   ·   ".join(t for t in (parking, item.get("note")) if t) or "以园区现场公告为准"
        c.text((568, y+43), label, 12, color, anchor="lm", width=92)
        c.text((784, y+43), hours or "时段待核实", 17, color, anchor="rm", width=123)
        _address(c, item.get("address"), y+66, color, tint)
        c.text((568, y+86), detail if item else "请查看官方公告", 12, "muted", anchor="lm", width=214)


def _notice(c, data, results):
    issues = [r for r in results.values() if r["state"] in (STALE_CACHE, UNAVAILABLE)]
    notices = data["alerts"].get("notices", [])
    updated = parse_utc(results["weather"].get("fetched_at"))
    if notices:
        note = notices[0]
    else:
        note = "出发前请核对步道临时公告" if data["alerts"] else "公园公告暂不可用"
    stamp = f"Open-Meteo  {updated.astimezone(sources.PACIFIC):%m/%d %H:%M}" if updated else "天气待更新"
    if issues:
        stamp = "Open-Meteo  部分数据待更新"
    c.rule((9, 451, 791, 451), "ink", 2)
    _label(c, (9, 456, 86, 476), "公园公告", "red")
    c.text((94, 465), note, 12, anchor="lm", width=495)
    paste_local_wordmark(c.image, ASSETS / "open-meteo.png", (599, 456, 620, 477))
    c.text((790, 465), stamp, 12, "red" if issues else "muted", anchor="rm", width=167)


def render_page(dimensions, settings, data, now, photos, results):
    night = settings["_inkypi_theme"].get("mode") == "night"
    c = PageCanvas(NIGHT if night else DAY, family=settings.get("fontFamily"))
    start = sources.friday(now)
    _head(c, now, start, night)
    _forecast(c, data["weather"], now, start)
    _library(c, data, photos, start)
    _destinations(c, data, photos, start, now)
    _notice(c, data, results)
    if tuple(dimensions) != c.image.size:
        return c.image.resize(tuple(dimensions), Image.Resampling.LANCZOS)
    return c.image
