"""Small, high-contrast energy symbols shared by type, weakness and attack costs."""

from functools import lru_cache

from PIL import Image, ImageDraw

_COLOURS = {
    "Fire": "#ff542b", "Water": "#39aeff", "Grass": "#79cd46", "Lightning": "#ffdc21",
    "Psychic": "#cc80ec", "Fighting": "#ed8c49", "Darkness": "#5097a0", "Metal": "#b1c1ca",
    "Fairy": "#fa83b3", "Dragon": "#e9be46", "Colorless": "#f1f3f6",
}
_INK = "#101621"


@lru_cache(maxsize=12)
def _symbol(kind):
    # Draw at four times the final size. The two rings separate the disc from
    # both the light attack panel and the dark weakness bar without a matte.
    tile = Image.new("RGBA", (76, 76))
    draw = ImageDraw.Draw(tile)
    colour = _COLOURS.get(kind, "#c6ced7")
    draw.ellipse((0, 0, 75, 75), fill="white", outline="#455363", width=2)
    draw.ellipse((5, 5, 70, 70), fill=colour)

    if kind == "Fire":
        draw.polygon([(37, 8), (49, 21), (50, 32), (56, 24), (61, 38), (60, 48), (53, 58),
                      (43, 63), (32, 63), (20, 56), (15, 46), (16, 36), (23, 25), (23, 34),
                      (28, 37), (27, 27), (35, 19)], fill=_INK)
        draw.polygon([(34, 64), (28, 56), (29, 48), (38, 36), (40, 45), (45, 50),
                      (46, 56), (42, 64)], fill=colour)
    elif kind == "Water":
        draw.polygon([(38, 10), (52, 31), (57, 42), (19, 42), (24, 31)], fill=_INK)
        draw.ellipse((19, 26, 57, 63), fill=_INK)
        draw.arc((26, 33, 49, 56), 92, 191, fill=colour, width=5)
    elif kind == "Grass":
        draw.polygon([(58, 15), (57, 39), (51, 51), (41, 57), (27, 57), (18, 47),
                      (18, 37), (24, 26), (35, 21), (48, 20)], fill=_INK)
        draw.polygon([(21, 56), (46, 28), (30, 55)], fill=colour)
        draw.line((16, 60, 32, 45), fill=_INK, width=5)
    elif kind == "Lightning":
        draw.polygon([(36, 12), (58, 12), (40, 33), (56, 33), (23, 65), (31, 43),
                      (16, 43)], fill=_INK)
    elif kind == "Psychic":
        draw.polygon([(8, 38), (21, 23), (30, 19), (45, 19), (54, 23), (67, 38),
                      (54, 53), (45, 57), (30, 57), (21, 53)], fill=_INK)
        draw.ellipse((25, 25, 50, 50), fill=colour)
        draw.ellipse((32, 32, 43, 43), fill=_INK)
    elif kind == "Fighting":
        for x, y in ((17, 22), (28, 16), (39, 14), (50, 19)):
            draw.rounded_rectangle((x, y, x+8, y+16), radius=3, fill=_INK)
        draw.polygon([(17, 38), (30, 38), (33, 34), (57, 34), (57, 46),
                      (47, 59), (47, 62), (27, 62), (27, 57), (17, 46)], fill=_INK)
        draw.line((34, 37, 44, 44, 52, 44), fill=colour, width=4)
    elif kind == "Darkness":
        draw.ellipse((13, 13, 62, 62), fill=_INK)
        draw.ellipse((19, 11, 56, 48), fill=colour)
        draw.ellipse((25, 13, 50, 38), fill=_INK)
    elif kind == "Metal":
        draw.polygon([(11, 38), (26, 16), (50, 16), (64, 38), (50, 59), (26, 59)], fill=_INK)
        draw.polygon([(23, 38), (32, 25), (43, 25), (52, 38), (43, 50), (32, 50)], fill=colour)
        draw.polygon([(31, 38), (38, 28), (45, 38), (38, 48)], fill=_INK)
    elif kind == "Fairy":
        draw.polygon([(38, 11), (46, 28), (59, 20), (55, 35), (64, 40), (48, 46),
                      (50, 57), (42, 52), (38, 64), (34, 52), (26, 57), (28, 46),
                      (12, 40), (21, 35), (17, 20), (30, 28)], fill=_INK)
        draw.polygon([(38, 27), (45, 39), (38, 49), (31, 39)], fill=colour)
    elif kind == "Dragon":
        draw.polygon([(17, 43), (30, 29), (23, 22), (38, 21), (50, 11), (48, 23),
                      (61, 19), (53, 32), (59, 42), (57, 49), (46, 45), (39, 40), (32, 44),
                      (33, 50), (45, 52), (52, 57), (43, 63), (28, 61), (19, 54)], fill=_INK)
        draw.polygon([(38, 29), (49, 29), (47, 36)], fill=colour)
    elif kind == "Colorless":
        draw.polygon([(38, 9), (45, 26), (63, 23), (52, 38), (63, 52), (45, 49),
                      (38, 66), (31, 49), (13, 52), (24, 38), (13, 23), (31, 26)], fill=_INK)
    else:
        draw.arc((20, 15, 55, 45), 180, 455, fill=_INK, width=9)
        draw.line((38, 43, 38, 49), fill=_INK, width=9)
        draw.ellipse((33, 54, 43, 64), fill=_INK)
    return tile.resize((19, 19), Image.Resampling.LANCZOS)


def draw_energy(c, x, y, kind):
    """Paste a 19 px badge around (x, y), leaving the corners transparent."""
    mark = _symbol(kind if isinstance(kind, str) and kind in _COLOURS else None)
    c.image.paste(mark, (round(x) - 9, round(y) - 9), mark)
