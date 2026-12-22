"""A single collector's binder page. The card face is always shown whole."""
import math
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageOps

from utils.page_canvas import PageCanvas
from utils.local_wordmark import load_source_logo
from utils.safe_image import safe_image_view

from .energy import draw_energy as _energy
from .rules_zh import localized_move

ASSETS = Path(__file__).parent / "assets"

DAY = {"paper": "#fff9e8", "ink": "#152237", "rule": "#9d926d", "red": "#bc2129", "bar": "#172940",
       "panel": "#fffef7", "hint": "#385164", "dots": "#f6dba6", "gold": "#ffcc38", "ribbon": "#f4dfac"}
NIGHT = {"paper": "#0e151d", "ink": "#fff9df", "rule": "#647487", "red": "#ff7968", "bar": "#213e55",
         "panel": "#172839", "hint": "#c9dce8", "dots": "#3a3936", "gold": "#ffd740", "ribbon": "#3d3432"}
TYPES = {"Fire": "火", "Grass": "草", "Water": "水", "Psychic": "超", "Fighting": "斗",
         "Colorless": "无色", "Metal": "钢", "Darkness": "恶", "Lightning": "雷", "Dragon": "龙", "Fairy": "妖"}
RARITY = {"Common": "普通", "Uncommon": "非普通", "Rare": "稀有", "Double rare": "双稀有",
          "Illustration rare": "插画稀有", "Special illustration rare": "特别插画稀有",
          "Ultra rare": "超级稀有", "Hyper rare": "极稀有", "Secret Rare": "隐藏稀有", "Ultra Rare": "超级稀有"}
STAGE = {"Basic": "基础", "Stage1": "一阶进化", "Stage2": "二阶进化"}


def _brand(c, name, x, y, size):
    with safe_image_view(ASSETS / name) as image:
        logo = ImageOps.contain(image.convert("RGBA"), size, Image.Resampling.LANCZOS)
        c.image.paste(logo, (round(x-logo.width/2), round(y-logo.height/2)), logo)


def ball(draw, x, y, r):
    box = x-r, y-r, x+r, y+r
    dark = "#16202f"
    draw.ellipse(box, fill="white")
    draw.pieslice(box, 180, 360, fill="#e92327")
    draw.ellipse(box, outline=dark, width=2)
    draw.line((x-r, y, x+r, y), fill=dark, width=3)
    mid = max(3, r // 3)
    draw.ellipse((x-mid, y-mid, x+mid, y+mid), fill="white", outline=dark, width=2)


def _prices(card):
    source = card.get("pricing") or {}
    usd = source.get("tcgplayer") or {}
    euro = source.get("cardmarket") or {}
    version = next((usd.get(name) for name in ("holofoil", "normal", "reverse-holofoil")
                    if (usd.get(name) or {}).get("marketPrice") is not None), {}) if usd.get("unit") == "USD" else {}
    metrics = []
    fx = card.get("fx") or {}
    rate = fx.get("rate") if euro.get("unit") == "EUR" else None
    for label, amount, factor in (("TCGplayer 市价", version.get("marketPrice"), 1),
                                  ("Cardmarket 7日均价", euro.get("avg7"), rate),
                                  ("Cardmarket 30日均价", euro.get("avg30"), rate)):
        if type(amount) in (int, float) and 0 < amount < 1e6 and math.isfinite(amount):
            if factor is None:
                metrics.append((label, "—"))
                continue
            value = (Decimal(str(amount)) * Decimal(str(factor))).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
            metrics.append((label, f"${value:,.2f}"))
    if euro.get("unit") == "EUR":
        stamp = f"ECB  {fx['date']}   ·   1 EUR = ${rate:.4f}" if rate else "汇率暂缺  ·  仅显示原币为美元的报价"
    else:
        stamp = "参考价更新  " + usd["updated"][:10] if usd.get("updated") else (card.get("set") or {}).get("name", "")
    return metrics, stamp


def _market(c, card, night):
    metrics, stamp = _prices(card)
    prices = bool(metrics)
    if not metrics:
        marks = card.get("legal") or {}
        metrics = [("卡片标记", card.get("regulationMark") or "—")]
        metrics += [(name, "可用" if marks[key] else "不可用")
                    for key, name in (("standard", "标准赛制"), ("expanded", "扩充赛制")) if key in marks]
    step = 460 / len(metrics)
    for i, (label, value) in enumerate(metrics):
        if i:
            c.rule((328 + i*step, 378, 328 + i*step, 439))
        x = 328 + (i+.5)*step
        if prices:
            name, detail = label.split(" ", 1)
            if name == "TCGplayer":
                mark = load_source_logo(ASSETS / "tcgplayer.png", 26, (255, 255, 255) if night else None)
                if mark is not None:
                    with mark:
                        c.image.paste(mark, (round(x-18-mark.width/2), 376), mark)
                c.text((x+21, 389), detail, 13, anchor="lm")
            else:
                _brand(c, "cardmarket-dark.png" if night else "cardmarket.png", x-27, 389, (84, 20))
                c.text((x+20, 389), detail, 12, anchor="lm")
        else:
            c.text((x, 391), label, 14, "hint", anchor="mm", width=step-4)
        c.text((x, 423), value, 23, "red", anchor="mm", width=step-4)
    return stamp


def _attack_layout(c, effects):
    """Use the largest common type size that keeps every rule on the page."""
    for size in (16, 15, 14, 13, 12):
        step = size + 3
        budget = (132 - 28 * len(effects)) // step
        lines = [c.wrap(text, size, 442, budget + 1) for text in effects]
        if sum(map(len, lines)) <= budget:
            return size, step, lines
    # An unfamiliar card can have more text than this panel permits.
    allocated = [0] * len(effects)
    for _ in range(budget):
        choices = [i for i, row in enumerate(lines) if len(row) > allocated[i]]
        if not choices:
            break
        allocated[min(choices, key=allocated.__getitem__)] += 1
    return size, step, [c.wrap(text, size, 442, n) for text, n in zip(effects, allocated)]


def _attacks(c, card):
    abilities = card.get("abilities") or []
    rows = (abilities + (card.get("attacks") or []))[:3]
    if not rows:
        return
    titles, effects = [], []
    for row in rows:
        title, note = localized_move(card.get("id"), row)
        if not note and str(row.get("damage")).isdigit():
            note = f"给对手的战斗宝可梦造成{row['damage']}点伤害。"
        titles.append(title)
        effects.append(note)
    size, step, lines = _attack_layout(c, effects)
    spare = (132 - sum(map(len, lines)) * step) / len(rows)
    y = 208
    for index, row in enumerate(rows):
        if index:
            c.rule((335, y, 782, y))
        special = index < len(abilities)
        offset = int((spare - 28) / 3) if lines[index] else int((spare - 28) / 2)
        middle = y + 14 + offset
        cost = (row.get("cost") or [])[:6]
        if special:
            c.pill((335, middle - 10), "特性", 12, fill="red", color="paper", height=20)
        for i, kind in enumerate(cost):
            _energy(c, 345 + 21*i, middle, kind)
        x = 383 if special else 338 + 21*len(cost)
        c.text((x, middle), titles[index], 18, width=704-x, anchor="lm")
        c.text((780, middle), row.get("damage"), 20, "red", anchor="rm", width=72)
        for j, text in enumerate(lines[index]):
            c.text((336, middle + 13 + step // 2 + j * step), text, size, "hint", anchor="lm")
        y += step * len(lines[index]) + int(spare)


def _credit(c, name, avatar):
    width = c.text((778, 356), str(name or "未署名"), 16, anchor="rm", width=210 if avatar else 244)
    right = round(778-width-7)
    if avatar is not None:
        with ImageOps.fit(avatar, (30, 30), method=Image.Resampling.LANCZOS) as chip:
            mask = Image.new("L", chip.size)
            ImageDraw.Draw(mask).ellipse((0, 0, 29, 29), fill=255)
            if chip.mode == "RGBA":
                mask = ImageChops.multiply(mask, chip.getchannel("A"))
            c.image.paste(chip, (right-30, 342), mask)
        right -= 36
    c.text((right, 356), "插画", 13, anchor="rm")


def render(card, face, sprite, night=False, dimensions=(800, 480), *, avatar=None):
    c = PageCanvas(NIGHT if night else DAY)
    draw = c.draw
    for y in range(48, 480, 10):
        for x in range(3+y % 4*2, 800, 10):
            draw.ellipse((x, y, x+2, y+2), fill=c.color("dots"))
    draw.rectangle((0, 0, 799, 42), fill=c.color("bar"))
    draw.polygon([(0, 0), (312, 0), (280, 42), (0, 42)], fill="#ca2533")
    for x in range(276, 299, 8):
        draw.line((x, 5, x-24, 37), fill="#ffed8a", width=4)
    ball(draw, 29, 21, 17)
    c.text((56, 19), "每日收藏卡", 25, "white", anchor="lm")
    c.text((191, 20), "TCG", 22, "gold", anchor="lm")
    if not night:
        draw.polygon([(314, 0), (628, 0), (596, 42), (282, 42)], fill=c.color("ribbon"))
    _brand(c, "pokemon.png", 354, 21, (96, 37))
    skies = card["set"]["id"] == "swsh7"
    _brand(c, "swsh.webp" if skies else "sv.webp", 467, 21, (114, 36))
    _brand(c, "swsh7.webp" if skies else "set-logo.webp", 563, 21, (74, 40))
    c.text((784, 20), card["day"].replace("-", ".") + "   英文版", 17, "white", anchor="rm")
    draw.rounded_rectangle((10, 52, 317, 472), 16, fill=c.color("bar"), outline=c.color("ink"), width=2)
    draw.rounded_rectangle((7, 48, 314, 469), 16, fill=c.color("gold"), outline="#142439", width=2)
    scaled = ImageOps.contain(face, (297, 412), Image.Resampling.LANCZOS)
    c.image.paste(scaled, (161-scaled.width//2, 259-scaled.height//2), scaled if scaled.mode == "RGBA" else None)
    draw.rounded_rectangle((325, 49, 791, 471), 9, fill=c.color("panel"), outline=c.color("ink"), width=2)
    draw.rounded_rectangle((327, 51, 789, 133), 8, fill=c.color("ribbon"))
    species = card.get("species") or {}
    cn = species.get("cn") or card["name"]
    suffix = card.get("suffix") or (card["name"].split()[-1] if skies else "")
    if species.get("cn") and suffix:
        cn += " " + suffix
    c.text((338, 75), cn, 27, width=243, anchor="lm")
    c.text((338, 112), f"#{card['dexId'][0]:04}    {card['name']}", 17, "hint", width=250, anchor="lm")
    if sprite is not None and (bounds := sprite.getbbox()):
        tiny = ImageOps.contain(sprite.crop(bounds), (78, 77), Image.Resampling.NEAREST)
        c.image.paste(tiny, (638-tiny.width//2, 92-tiny.height//2), tiny)
    else:
        ball(draw, 637, 92, 32)
    c.text((778, 73), f"HP {card.get('hp') or '—'}", 20, "red", anchor="rm")
    kind = (card.get("types") or [""])[0]
    stage = STAGE.get(card.get("stage"), card.get("stage")) or ""
    type_line = "·".join(filter(None, (TYPES.get(kind), stage)))
    type_size = next((s for s in (14, 13) if c.width(type_line, s) <= 76), 12)
    line_width = c.text((778, 110), type_line, type_size, anchor="rm", width=76)
    _energy(c, 764 - line_width, 111, kind)
    intro = species.get("note") or card.get("description") or card.get("rarity")
    if species.get("genus"):
        intro = species["genus"] + "  ·  " + str(intro)
    for i, line in enumerate(c.wrap(intro, 15, 442, 2)):
        c.text((336, 148+i*19), line, 15, anchor="lm")
    draw.rectangle((326, 182, 790, 207), fill=c.color("bar"))
    weak = (card.get("weaknesses") or [{}])[0]
    c.text((336, 194), "招式档案", 14, "gold", anchor="lm")
    if weak:
        c.text((440, 194), "弱点", 13, "white", anchor="lm")
        kind = weak.get("type")
        _energy(c, 483, 195, kind)
        label = f"{TYPES.get(kind, '')} {weak.get('value', '')}"
        c.text((498, 194), label, 14, "white", anchor="lm", width=60)
    c.text((567, 194), "撤退", 13, "white", anchor="lm")
    retreat = card.get("retreat")
    if retreat:
        _energy(c, 609, 195, "Colorless")
        c.text((624, 194), f"×{retreat}", 14, "white", anchor="lm")
    else:
        c.text((602, 194), "免费" if retreat == 0 else "—", 13, "white", anchor="lm")
    if skies:
        with safe_image_view(ASSETS / "swsh7-symbol.webp") as symbol:
            # This mark has opaque white around its ink in addition to an alpha channel.
            alpha = symbol.convert("RGBA").getchannel("A")
            ink = ImageChops.multiply(alpha, ImageOps.invert(symbol.convert("L")))
            mask = ink.resize((22, 22), Image.Resampling.LANCZOS)
            c.image.paste(c.color("gold"), (667, 184, 689, 206), mask)
    else:
        _brand(c, "symbol.webp", 678, 195, (22, 22))
    total = 203 if skies else 165
    c.text((777, 194), f"{card['localId']} / {total}", 14, "white", anchor="rm")
    _attacks(c, card)
    draw.rectangle((327, 340, 789, 374), fill=c.color("ribbon"))
    c.text((337, 356), RARITY.get(card.get("rarity"), card.get("rarity")), 16, "red", width=164, anchor="lm")
    _credit(c, card.get("illustrator"), avatar)
    stamp = _market(c, card, night)
    draw.rectangle((326, 446, 790, 469), fill=c.color("bar"))
    _brand(c, "tcgdex.png", 377, 458, (86, 21))
    if species:
        _brand(c, "pokeapi.png", 455, 458, (55, 22))
    width = c.text((780, 457), stamp, 12, "white", anchor="rm", width=261)
    if stamp.startswith("ECB "):
        _brand(c, "ecb.png", round(780 - width - 19), 457, (28, 23))
    return c.image if tuple(dimensions) == c.image.size else c.image.resize(tuple(dimensions), Image.Resampling.LANCZOS)
