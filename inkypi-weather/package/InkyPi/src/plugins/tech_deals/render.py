"""A weekly circular layout with one featured offer and a two-column comparison list."""
import re
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageOps

from plugins.base_plugin.source_book import STALE_CACHE, UNAVAILABLE, parse_utc
from utils.flat_icons import draw_icon
from utils.local_wordmark import load_source_logo, paste_local_wordmark
from utils.page_canvas import PageCanvas
from utils.picture_grounds import cut_flat_ground

from .cutout import cut_product, raised_darks, without_margins
from .stage import draw_stage, stand

ASSETS = Path(__file__).with_name("assets")
BRAND = {"Best Buy": "bestbuy", "Walmart": "walmart", "Amazon": "amazon", "Costco": "costco",
         "B&H": "bh", "Newegg": "newegg"}
DAY = {"paper": "#ffffff", "ink": "#101f36", "muted": "#324556", "rule": "#a1afbb",
       "blue": "#005392", "red": "#c91e24", "tint": "#e8f4ff", "green": "#007242"}
NIGHT = {"paper": "#000000", "ink": "#f6f9fc", "muted": "#d2e1ef", "rule": "#415362",
         "blue": "#73cdff", "red": "#ff7575", "tint": "#0e2438", "green": "#5ddfa1"}
NAVY, YELLOW, WHITE = "#102b50", "#ffda37", "#ffffff"
TERMS = (
    ("Hybrid Instant Camera", "混合拍立得"), ("Gaming Monitor", "电竞显示器"),
    ("Handheld Gaming System", "掌机"), ("Instant Camera", "拍立得"), ("Film Starter Pack", "胶片套装"),
    ("Built-In", "内置"), ("Retractable Cable", "伸缩线"), ("Car Charger", "车充"), ("Charger", "充电器"),
    ("Foldable Plug", "折叠插头"), ("Magnetic Wireless Power Bank", "磁吸无线充电宝"),
    ("Power Bank", "充电宝"), ("Bluetooth Speaker", "蓝牙音箱"),
    ("Wireless Earbuds", "无线耳机"), ("Bluetooth Headphones", "蓝牙耳机"), ("Wireless", "无线"), ("Webcam", "摄像头"), ("Docking Station", "扩展坞"), ("Gaming Headset", "游戏耳机"),
    ("Smart webOS TV", "webOS 智能电视"), ("Laptop PC", "笔记本"), ("Laptop", "笔记本"), (" (Black)", " 黑色"),
    ("Touchscreen", "触控"), ("Digital Picture Frame", "数码相框"), ("Magnetic", "磁吸"),
    (" RAM", " 内存"), ("Triple Display", "三屏"),
)


def _product(title):
    """Separate a feed title into the model and the attributes, keeping model numbers intact."""
    # Who may buy it is a condition (tech_deals.CONDITIONS), not the model.
    title = re.sub(r"^(?:Select [\w&' ]{2,30} Stores|[\w&' ]{2,20} Members):\s+", "", title)
    title = re.sub(r"Laptop \+ (M\d+(?: Pro| Max)?) Chip\b", r"\1", title)
    for term, label in TERMS:
        title = title.replace(term, label)
    title = re.sub(r"\b(\d+)-Port\b", r"\1 口", title)
    title = re.sub(r'(\d)["″]', r"\1 英寸", title)
    title = re.sub(r"\s+([:,])", r"\1", title)
    # A comma inside 10,000mAh is part of the spec. A comma followed by a space is a delimiter.
    model, *bundle = re.split(r":\s+|,\s+|\s+\+\s+", title)
    specs = []
    for pattern, suffix in ((r"\((20\d\d)\)", " 款"), (r"(\d+(?:\.\d+)?) 英寸", " 英寸"),
                            (r"(?<!\S)([\d,]+(?:\.\d+)?(?:mAh|W|Hz|ms)|Qi\d+(?:\.\d+)?)(?!\S)", "")):
        specs.extend(value+suffix for value in re.findall(pattern, model))
        model = re.sub(pattern, " ", model)
    model = " ".join(model.split())
    kind = re.search(r" ((?:\d+p )?摄像头|混合拍立得|蓝牙音箱|webOS 智能电视|磁吸无线充电宝)$", model)
    if kind:
        model = model[:kind.start()]
        specs.append(kind[1])
    if not model:
        return title, ""
    return model, " · ".join([*specs, *bundle])


def _title(c, title, x, y, width, *, featured=False):
    """Prefer two stable baselines. Long unstructured names can borrow the second line."""
    model, detail = _product(title)
    big, small, gap = (23, 16, 24) if featured else (16, 13, 20)
    if c.width(model, big-3) > width:
        lines = c.wrap(model, big-2, width, 2)
        first, rest = lines[0].rstrip(), " ".join(lines[1:])
        if len(lines) > 1 and " " in first and not model[len(first):].startswith(" "):
            # Broken inside a Chinese word: the whole word goes down.
            first, word = first.rsplit(" ", 1)
            rest = word + lines[1]
        model, detail = first, " · ".join(filter(None, [rest, detail]))
    if c.width(detail, small) > width:
        detail = detail.replace(" 内存 · ", " · ").replace(" 英寸", "″")
        detail = detail.replace("W · 磁吸无线充电宝", "W 磁吸充电宝")
    a = next((s for s in range(big, big-4, -1) if c.width(model, s) <= width), big-3)
    b = next((s for s in range(small, small-3, -1) if c.width(detail, s) <= width), small-2)
    c.text((x, y-gap//2 if detail else y), model, a, anchor="lm", width=width)
    if detail:
        c.text((x, y+gap//2+1), detail, b, "muted", anchor="lm", width=width)


def _head(c, now, results):
    c.draw.rectangle((0, 0, 799, 45), fill=NAVY)
    c.draw.polygon(((0, 0), (247, 0), (220, 45), (0, 45)), fill="#015cbc")
    for x in (230, 241):
        c.draw.line((x, 44, x+26, 0), fill=YELLOW, width=4)
    draw_icon(c.draw, "tag", (11, 8), 30, YELLOW, NAVY)
    c.text((48, 22), "北美数码好价", 26, WHITE, anchor="lm")
    for logo, box in (("sdmark", (274, 8, 305, 39)), ("sdword", (309, 11, 420, 36)),
                      ("dealnews-white", (448, 10, 547, 36))):
        paste_local_wordmark(c.image, ASSETS / (logo+".png"), box)
    c.text((788, 14), f"{now:%m.%d} 周{'一二三四五六日'[now.weekday()]} {now:%H:%M}", 16, WHITE, anchor="rm")
    stale = [k for k, v in results.items() if v.get("state") in (STALE_CACHE, UNAVAILABLE)]
    msg = "发布时价格  /  美元 USD"
    if stale:
        msg = "  ".join(k + (" 缓存" if results[k].get("state") == STALE_CACHE else " 暂缺") for k in stale)
    c.text((788, 34), msg, 11, YELLOW if stale else "#dcecff", anchor="rm", width=218)


def _mark(key, height, night):
    ink = (255, 255, 255) if night and key in ("bestbuy", "amazon") else None
    mark = load_source_logo(ASSETS / (key+".png"), 88 if key in ("bh", "newegg") else height, ink)
    if mark is None:
        return None
    if key == "bh":
        # The B&H asset is on opaque black. Keep the red letters and the yellow ampersand
        # without the frame and the microscopic tagline at this scale.
        with mark:
            letters = mark.crop((5, 7, 118, 63))
        letters.putalpha(letters.getchannel("R").point(lambda red: min(255, red*255//190)))
        return letters
    if key == "newegg":
        with mark:
            return cut_flat_ground(mark, 32, tolerance=12)
    if key in ("sdword", "walmart") and not night:
        with mark:
            ink = Image.new("RGBA", mark.size, NAVY)
            ink.putalpha(mark.getchannel("A"))
        return ink
    return mark


def _merchant(c, x, y, row, width, height):
    # A marketplace post without a named retailer identifies only its publisher.
    night = c.palette is NIGHT
    store = row["store"]
    key = BRAND.get(store)
    if not store:
        key = "sdword" if row["source"] == "Slickdeals" else "dealnews-white" if night else "dealnews"
    mark = _mark(key, height-2, night) if key else None
    if mark is None:
        name = store or row["source"]
        size = next((s for s in (12, 11, 10) if c.width(name, s) <= width), 10)
        c.text((x, y), name, size, "blue", anchor="mm", width=width)
        return
    with mark:
        if key == "sdword":
            left = x-width//2
            paste_local_wordmark(c.image, ASSETS / "sdmark.png", (left, y-8, left+16, y+8))
            x, width = x+9, width-18
        mark.thumbnail((width-4, height-2), Image.Resampling.LANCZOS)
        c.image.paste(mark, (x-mark.width//2, y-mark.height//2), mark)


def _art(row, images, side, night):
    """(picture, cut) of a row's product at most ``side`` px: alone on a clear ground, or a whole photo."""
    pic = images.get(row.get("image"))
    if pic is None:
        return None, False
    with pic.copy() as small:
        small.thumbnail((side, side), Image.Resampling.LANCZOS)
        clear = small.mode == "RGBA" and small.getextrema()[3][0] < 128
        art = small.crop(small.getbbox()) if clear else cut_product(small)
        if art is None:
            return without_margins(small), False
        return (raised_darks(art) if night else art), True


def _photo(c, row, images, box):
    x, y, r, b = box
    w, h = r-x, b-y
    art, cut = _art(row, images, 160, c.palette is NIGHT)
    if art is None:
        edge = min(w, h) // 2
        draw_icon(c.draw, "tag", (x+(w-edge)//2, y+(h-edge)//2), edge, c.color("blue"), YELLOW)
        return
    if cut or art.width > art.height * 1.6:
        tile = ImageOps.contain(art, (w, h), Image.Resampling.LANCZOS)
    else:
        # A cover or a scene fills its square to the edges.
        tile = ImageOps.fit(art, (min(w, h), min(w, h)), Image.Resampling.LANCZOS, centering=(.5, .35))
    with tile:
        c.image.paste(tile, (x+(w-tile.width)//2, y+(h-tile.height)//2), tile if cut else None)


def _stamp(now, row):
    stamp = datetime.fromtimestamp(row["published"], now.tzinfo)
    return stamp.strftime("%H:%M" if now.date() == stamp.date() else "%m/%d %H:%M")


def _price(c, amount, xy, *, featured=False):
    # Format only the integer part. Preserve the publisher's cents exactly.
    price = re.sub(r"(?<=\d)(?=(?:\d{3})+(?:\.|$))", ",", amount.replace(",", ""))
    width, sizes = (145, (36, 32, 28, 24, 19)) if featured else (78, (21, 18, 16, 14, 12))
    size = next((s for s in sizes if c.width(price, s) <= width), sizes[-1])
    c.text(xy, price, size, "#ac1716" if featured else "red", anchor="mm", width=width)


def _featured(c, row, images, now, bottom):
    night = c.palette is NIGHT
    foot = draw_stage(c.image, 46, bottom+1, night)
    y = (46+bottom)//2
    art, _cut = _art(row, images, 300, night)
    if art is None:
        _photo(c, row, images, (9, 51, 161, bottom-5))
    else:
        with art.convert("RGBA") as product:
            stand(c.image, product, (8, 51, 164, foot))
    pill_width = c.pill((172, y-51), "精选 · "+row["category"], 12, fill="#0054ad", color=WHITE, height=21, pad=9)
    c.text((172+pill_width+8, y-40), row["source"]+"  /  "+_stamp(now, row)+" 发布", 12, "muted", anchor="lm")
    if row["score"]:
        c.text((612, y-40), f"推荐 +{row['score']}", 13, "green", anchor="rm")
    _title(c, row["title"], 172, y-2, 436, featured=True)
    _merchant(c, 207, y+39, row, 72, 26)
    c.rule((249, y+31, 249, y+47))
    c.text((260, y+39), "  ·  ".join(row["conditions"]) or "优惠条件见原帖", 14, "blue", anchor="lm", width=347)
    c.draw.polygon(((615, y), (643, y-40), (799, y-40), (799, y+40), (643, y+40)), fill=YELLOW)
    c.draw.ellipse((632,y-4,640,y+4),fill=NAVY)
    c.text((718, y-23), "起售价  USD" if "起价" in row["conditions"] else "优惠价  USD", 13, NAVY, anchor="mm")
    _price(c, row["price"], (718, y+10), featured=True)


def _offer(c, row, images, now, box):
    x, top, end, bottom = box
    y = (top + bottom)//2
    height = min(66, bottom-top-6)
    _photo(c, row, images, (x, y-height//2, x+63, y+height//2))
    x += 69
    limit = end-x-84
    _title(c, row["title"], x, y-10, limit)
    _price(c, row["price"], (end-39, y-12))
    _merchant(c, end-39, y+15, row, 74, 25)
    info_y = y+21
    w = c.text((x, info_y), row["category"], 11, "blue", anchor="lm")
    meta = [*row["conditions"]]
    if row["score"] and len(meta) < 3:
        meta.append(f"推荐 +{row['score']}")
    if not meta:
        meta.append(row["source"])
    stamp = _stamp(now, row)
    sw = c.text((x+limit-1,info_y), stamp, 11, "muted", anchor="rm")
    c.text((x+w+7, info_y), " · ".join(meta), 11, "muted", anchor="lm", width=limit-w-sw-13)


def render_page(items, images, now, settings, results):
    night = (settings.get("_inkypi_theme") or {}).get("mode", settings.get("themeMode")) == "night"
    c = PageCanvas(NIGHT if night else DAY)
    _head(c, now, results)
    if not items:
        c.text((400,220), "暂未找到近期有效的数码报价", 21, anchor="mm")
        c.text((400,254), "仅收录最近 48 小时发布且标明价格的商品", 14, "muted", anchor="mm")
        return c.image
    rows = items[1:9]
    cols = 1 if len(rows) <= 4 else 2
    count = (len(rows)+cols-1)//cols
    edge = 165 if count >= 4 else 201 if count >= 2 else 287 if count else 479
    _featured(c, items[0], images, now, edge)
    if not rows:
        return c.image
    c.draw.rectangle((0, edge, 799, edge+23), fill=NAVY)
    c.text((10, edge+11), "更多好价", 13, YELLOW, anchor="lm")
    c.text((84, edge+11), f"精选 {1+len(rows)} / {len(items)} 件", 12, WHITE, anchor="lm")
    stamps = [parse_utc(v.get("fetched_at")) for v in results.values()]
    updated = min((t.astimezone(now.tzinfo) for t in stamps if t), default=now)
    c.text((786, edge+11), f"来源更新 {updated:%m/%d %H:%M}  ·  价格及条件以结算页为准", 11, WHITE, anchor="rm")
    top = edge+24
    step = (480-top)/count
    for i,item in enumerate(rows):
        line, col = divmod(i,cols)
        y = round(top+line*step)
        bottom = round(top+(line+1)*step)
        if line:
            c.rule((9,y,790,y))
        if col:
            c.rule((400,y+3,400,bottom-3))
        end = 392 if cols == 2 and not col and i+1 < len(rows) else 792
        _offer(c, item, images, now, (8+400*col, y, end, bottom))
    return c.image
