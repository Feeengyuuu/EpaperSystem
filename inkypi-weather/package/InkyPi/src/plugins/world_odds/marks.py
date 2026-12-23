"""How 世界赔率榜 marks a question and its outcomes. A question: the logos, flags or drawing of its subject
(subjects), else its own picture. An outcome: a portrait or logo, else a tick or cross, the flags of the states it
names, a calendar page for a deadline, its company's logo or country's flag, or its initial."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageOps

from utils.picture_grounds import cut_flat_ground, light_on_dark

from . import subjects


ASSETS = Path(__file__).resolve().parent / "assets"
# A logo made for the other paper is drawn in its negative once this share of it would be lost.
LOST_SHARE = 0.25
# A logo wider than this many times its height cannot be read in a mark's square.
THINNEST = 5
# The US states whose flags are bundled (assets/state_flags, by postal code) mark an outcome naming them.
US_STATES = frozenset(path.stem.upper() for path in (ASSETS / "state_flags").glob("*.png"))
WHITE, DARK = (255, 255, 255), (0x12, 0x1A, 0x20)
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
# A deadline outcome: "October 28", "June 30, 2027", "Dec 31, 2026", "Sept 3" (a month, full or cut to
# three or four letters, its day, then perhaps the year).
DEADLINE = re.compile(r"(?P<month>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2})(?:,?\s+\d{4})?")



def picture(canvas, art, box, radius=6):
    """``art`` fitted to ``box`` with rounded corners (a round one when ``radius`` is half its
    side); a quiet tile without one. Returns whether a picture was drawn."""
    x0, y0, x1, y1 = [int(value) for value in box]
    size = (max(1, x1 - x0), max(1, y1 - y0))
    mask = Image.new("L", (size[0] * 4, size[1] * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] * 4 - 1, size[1] * 4 - 1), radius=radius * 4, fill=255)
    mask = mask.resize(size, Image.Resampling.LANCZOS)
    if art is None:
        canvas.image.paste(canvas.color("track"), (x0, y0, x1, y1), mask)
        return False
    # A transparent picture stands on the paper, not on whatever colour its palette hides there.
    ground = Image.new("RGBA", art.size, canvas.color("paper"))
    ground.alpha_composite(art.convert("RGBA"))
    canvas.image.paste(ImageOps.fit(ground.convert("RGB"), size, method=Image.Resampling.LANCZOS,
                                    centering=(0.5, 0.3)), (x0, y0), mask)
    return True


def _drawn_for(art, night):
    """Whether a logo came on a ground like the page's: light by day, dark by night."""
    if "A" in art.getbands() and art.getchannel("A").getextrema()[0] < 128:
        return False
    light = art.convert("L").getpixel((1, 1))
    return light < 96 if night else light > 160


def _lost(logo, night):
    """Whether a good part of ``logo`` (RGBA) is nearly the page's own shade."""
    shades = logo.convert("L").histogram(logo.getchannel("A").point(lambda value: 255 if value > 128 else 0))
    return sum(shades[:80] if night else shades[205:]) > LOST_SHARE * max(1, sum(shades))


def _negative(logo):
    turned = light_on_dark(logo.convert("RGB"))
    turned.putalpha(logo.getchannel("A"))
    return turned


def _lifted(logo):
    """``logo`` with its dark hues paler, so that a deep blue is seen on black; its black stays."""
    red, green, blue, alpha = logo.split()
    high = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    hue = ImageChops.subtract(high, ImageChops.darker(ImageChops.darker(red, green), blue))
    dark = logo.convert("L").point(lambda value: max(0, min(150, (110 - value) * 3)))
    lifted = Image.composite(Image.new("RGB", logo.size, WHITE), logo.convert("RGB"), ImageChops.multiply(dark, hue))
    lifted.putalpha(alpha)
    return lifted


def outcome_kind(name):
    """How an outcome with no picture of its own is marked: "yes" / "no", "none" for a None outcome,
    ("states", codes) for one naming US states ("IA, KS"), ("date", day) for an "October 28" deadline,
    else None."""
    text = str(name or "").strip()
    if text.lower() in ("yes", "no"):
        return text.lower()
    if text.lower() in ("none", "neither", "no one", "nobody"):
        return "none"
    states = [part.strip().upper() for part in text.replace("&", ",").replace("/", ",").split(",")]
    if states and all(part in US_STATES for part in states):
        return ("states", tuple(states))
    deadline = DEADLINE.fullmatch(text)
    if deadline and 1 <= int(deadline.group("day")) <= 31 and _is_month(deadline.group("month")):
        return ("date", int(deadline.group("day")))
    return None


def _is_month(word):
    """True for a month's name, whole ("June") or cut to its first three or four letters ("Dec", "Sept")."""
    word = word.lower()
    return any(month.lower() == word or (len(word) in (3, 4) and month.lower().startswith(word)) for month in MONTHS)


def _initial(name):
    """The first letter, digit or character of an outcome's name, for its badge ("G" for "Google")."""
    return next((character.upper() for character in str(name or "") if character.isalnum()), "")


@lru_cache(maxsize=32)
def _flag_images(states, side):
    """The flags of the US states an outcome names (assets/state_flags), the first two: each ``side``
    px tall at most, a little shorter when two share the room."""
    flags = []
    for code in states[:2]:
        with Image.open(ASSETS / "state_flags" / f"{code.lower()}.png") as source:
            flags.append(ImageOps.contain(source.convert("RGB"), (side * 2, side - (4 if len(states) > 1 else 0)),
                                          Image.Resampling.LANCZOS))
    return tuple(flags)


def _state_flags(canvas, states, x, middle, side):
    """The states' flags (_flag_images) edged with a hairline, a second one set over the first's
    right half, a little lower."""
    flags = _flag_images(states, side)
    for index, flag in enumerate(flags):
        left, top = x + index * (flags[0].width // 2 + 2), round(middle - side / 2) + index * 4
        canvas.image.paste(flag, (left, top))
        canvas.draw.rectangle((left, top, left + flag.width - 1, top + flag.height - 1), outline=canvas.color("rule"))


def _put(canvas, kind, name, x, middle, width, height):
    """One logo, flag or drawing (subjects.art) centred in ``width`` x ``height``; False when its file is gone."""
    art = subjects.art(kind, name)
    if art is None:
        return False
    art = subjects.contained(art, width, height)
    left, top = round(x + (width - art.width) / 2), round(middle - art.height / 2)
    if kind == "logo" and _lost(art, canvas.night):
        art = _negative(art)
    if canvas.night and kind != "flag":
        art = _lifted(art)
    canvas.image.paste(art, (left, top), art)
    if kind == "flag":
        canvas.draw.rectangle((left, top, left + art.width - 1, top + art.height - 1), outline=canvas.color("rule"))
    return True


def question_mark(canvas, question, art, x, middle, width, height, fallback):
    """What the question is about, in ``width`` x ``height`` from ``x``: its subject (two companies or countries
    one over the other), else its own picture ``art``, else the drawing named ``fallback``."""
    kind, names = subjects.subject(question["title"]) or (None, ())
    if len(names) == 2:
        half = (height - 4) / 2
        drawn = [_put(canvas, kind, name, x, middle + step * (half + 4) / 2, width, half) for name, step in zip(names, (-1, 1))]
    else:
        drawn = [_put(canvas, kind, name, x, middle, width, height) for name in names]
    if any(drawn):
        return
    if art is not None:
        side = min(width, height)
        outcome_mark(canvas, "", art, x + (width - side) / 2, middle, side, canvas.color("ink"))
    else:
        _put(canvas, "topic", fallback, x, middle, width, height)


def poster_mark(canvas, art, x, middle, side):
    """A film's poster or an album's cover, whole, ``side`` px tall or wide."""
    art = ImageOps.contain(art.convert("RGB"), (side, side), Image.Resampling.LANCZOS)
    canvas.image.paste(art, (round(x + (side - art.width) / 2), round(middle - art.height / 2)))


def outcome_mark(canvas, name, art, x, middle, side, color):
    """The outcome's mark centred in a ``side`` square from ``x``: its own picture, else by its kind."""
    top = round(middle - side / 2)
    x = round(x)
    kind = outcome_kind(name)
    if art is not None:
        # A logo stands on the page without the ground it came on; a portrait is round.
        logo = cut_flat_ground(art, side)
        if logo is None:
            picture(canvas, art, (x, top, x + side, top + side), radius=side // 2)
        else:
            logo = ImageOps.contain(logo, (side, side), Image.Resampling.LANCZOS)
            if logo.width > THINNEST * logo.height:
                # A word that long would be a hairline here.
                canvas.write(x + side / 2, middle, _initial(name), side - 4, color=color, align="middle")
                return
            if not _drawn_for(art, canvas.night) and _lost(logo, canvas.night):
                logo = _negative(logo)
            if canvas.night:
                logo = _lifted(logo)
            canvas.image.paste(logo, (x + (side - logo.width) // 2, top + (side - logo.height) // 2), logo)
    elif kind in ("yes", "no", "none"):
        # A bare tick, cross or slashed ring: no disc behind it.
        inset, width = side * 0.2, max(2, side // 7)
        if kind == "yes":
            canvas.draw.line(((x + inset, top + side * 0.55), (x + side * 0.42, top + side - inset),
                              (x + side - inset, top + inset)), fill=canvas.color("up"), width=width, joint="curve")
        elif kind == "no":
            for y0, y1 in ((top + inset, top + side - inset), (top + side - inset, top + inset)):
                canvas.draw.line((x + inset, y0, x + side - inset, y1), fill=canvas.color("down"), width=width)
        else:
            canvas.draw.ellipse((x + inset, top + inset, x + side - inset, top + side - inset),
                                outline=canvas.color("muted"), width=width)
            canvas.draw.line((x + inset, top + side - inset, x + side - inset, top + inset),
                             fill=canvas.color("muted"), width=width)
    elif kind and kind[0] == "states":
        flags = _flag_images(kind[1], side)
        _state_flags(canvas, kind[1], round(x + (side - sum(flag.width for flag in flags)) / 2), middle, side)
    elif kind:
        band = max(4, round(side * 0.3))
        canvas.draw.rounded_rectangle((x, top, x + side, top + side), radius=3, fill=WHITE, outline=color, width=1)
        canvas.draw.rounded_rectangle((x, top, x + side, top + band), radius=3, fill=color)
        canvas.draw.rectangle((x, top + band - 2, x + side, top + band), fill=color)
        canvas.write(x + side / 2 + 0.5, top + band + (side - band) / 2, str(kind[1]), max(7, side - band - 3), color=DARK,
                     align="middle")
    elif (named := subjects.outcome_subject(name)) and _put(canvas, named[0], named[1][0], x, middle, side, side):
        pass
    else:
        canvas.write(x + side / 2, middle, _initial(name), side - 4, color=color, align="middle")
