"""Original miniature East Bay masthead, scaled once from the vector-like paths."""

from __future__ import annotations

from PIL import Image, ImageDraw


def panorama(night):
    """Mission hills, BART viaduct and an adobe bell tower between two palms."""
    scale = 3
    img = Image.new("RGB", (800 * scale, 70 * scale), "#061931" if night else "#fff4d7")
    d = ImageDraw.Draw(img)
    ink = "#073d3e" if not night else "#0c2931"
    leaf = "#095951" if not night else "#38827a"
    stucco = "#fff4d2"
    roof = "#c73d25"

    def pts(coords):
        return [round(x * scale) for x in coords]

    def rect(coords, fill):
        d.rectangle(pts(coords), fill)

    def shape(coords, fill):
        d.polygon(pts(coords), fill)

    def line(coords, fill, w=1):
        d.line(pts(coords), fill, width=round(w * scale))

    def circle(x, y, r, fill):
        d.ellipse(pts((x-r, y-r, x+r, y+r)), fill)

    sun = "#ffd16c" if night else "#ffad19"
    circle(488, 30, 27, sun)
    if night:
        circle(478, 23, 23, "#061931")
        for x, y in [(364, 14), (412, 7), (452, 16), (532, 11), (614, 23), (567, 15), (693, 6)]:
            circle(x, y, 1, stucco)
    else:
        for y in range(25, 51, 5):
            line((456, y, 518, y), "#ffe3ac", 1)
        for x, y in [(380, 17), (532, 14), (416, 24)]:
            line((x-6, y-2, x-2, y-1, x, y+1, x+3, y-2, x+6, y-3), ink, 1.3)

    shape((0, 64, 180, 60, 269, 62, 343, 37, 378, 42, 429, 21, 479, 41, 512, 30,
           554, 39, 605, 17, 657, 39, 712, 50, 800, 44, 800, 70, 0, 70), "#205266" if night else "#e39a39")
    shape((380, 43, 429, 21, 424, 29, 429, 33, 419, 32, 390, 46),
          "#709db0" if night else "#ffe19a")
    shape((0, 65, 121, 61, 202, 63, 309, 46, 359, 53, 400, 42, 434, 50, 508, 34,
           535, 47, 577, 41, 672, 57, 800, 53, 800, 70, 0, 70), "#1c6765" if night else "#9cb548")
    shape((0, 70, 0, 66, 123, 64, 192, 68, 305, 57, 351, 59, 428, 51,
           494, 61, 530, 53, 595, 48, 705, 59, 799, 59, 799, 70), leaf)
    rect((352, 57, 509, 59), ink)
    for x in range(361, 506, 24):
        rect((x, 58, x+2, 69), ink)
    for offset in (0, 40, 80):
        x = 366 + offset
        shape((x, 56, x+2, 48, x+35, 48, x+39, 53, x+39, 56), stucco)
        rect((x+2, 54, x+37, 55), "#037aa9")
        for i in range(6):
            rect((x+4+i*5, 50, x+7+i*5, 52), ink)
    for x in (515, 580, 609):
        rect((x, 47, x+19, 61), stucco)
        shape((x-2, 47, x+9, 40, x+21, 47), roof)
        for dx in (3, 10):
            rect((x+dx, 51, x+dx+3, 59), ink)
    rect((536, 35, 574, 64), stucco)
    shape((533, 36, 555, 25, 577, 36), roof)
    circle(555, 40, 3, ink)
    circle(555, 53, 6, roof)
    rect((549, 53, 561, 64), roof)
    circle(555, 53, 4, ink)
    rect((551, 53, 559, 63), ink)
    for x in (535, 573):
        rect((x-6, 24, x+6, 62), stucco)
        rect((x-7, 36, x+7, 38), roof)
        circle(x, 25, 6, roof)
        rect((x-7, 24, x+7, 25), roof)
        circle(x, 30, 2.6, ink)
        rect((x-2.6, 30, x+2.6, 35), ink)
        line((x, 15, x, 20), roof)
        line((x-2, 17, x+2, 17), roof)
    for x, y in ((325, 26), (343, 34), (502, 30), (601, 18), (625, 31)):
        shape((x-1, y, x+3, 62, x+6, 62, x+1, y), ink)
        for sign in (-1, 1):
            shape((x, y, x+sign*7, y-5, x+sign*14, y-3, x+sign*6, y-2, x, y+2), leaf)
            shape((x, y, x+sign*9, y, x+sign*13, y+8, x+sign*7, y+3, x, y+2), ink)
            shape((x, y, x+sign*2, y-7, x+sign*7, y-10, x+sign*4, y-4, x, y+2), ink)
    for x in range(499, 638, 7):
        circle(x, 66, 5 + (x % 3), ink)
    for x in range(312, 654, 21):
        circle(x, 67 - x % 4, 1.5, sun)
    return img.resize((800, 70), Image.Resampling.LANCZOS)
