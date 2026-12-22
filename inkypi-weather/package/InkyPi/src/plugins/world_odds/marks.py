"""How 世界赔率榜 marks an event and its outcomes: a portrait or logo, else a tick or cross, the flags of
the states an outcome names, a calendar page for a deadline, or its initial."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from utils.picture_grounds import cut_flat_ground


ASSETS = Path(__file__).resolve().parent / "assets"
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


def emblem(canvas, art, box, radius=6):
    """The lead's picture: a seal or logo cut from its ground and contained in ``box``, else the
    picture framed as ``picture`` frames it."""
    x0, y0, x1, y1 = [int(value) for value in box]
    cut = cut_flat_ground(art, max(x1 - x0, y1 - y0)) if art is not None else None
    if cut is None:
        return picture(canvas, art, box, radius)
    cut = ImageOps.contain(cut, (x1 - x0, y1 - y0), Image.Resampling.LANCZOS)
    canvas.image.paste(cut, (x0 + (x1 - x0 - cut.width) // 2, y0 + (y1 - y0 - cut.height) // 2), cut)
    return True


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


def outcome_mark(canvas, name, art, x, middle, side, color):
    """The outcome's mark centred in a ``side`` square from ``x``: its own picture, else by its kind."""
    top = round(middle - side / 2)
    x = round(x)
    kind = outcome_kind(name)
    if art is not None:
        picture(canvas, art, (x, top, x + side, top + side), radius=side // 2)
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
    else:
        canvas.write(x + side / 2, middle, _initial(name), side - 4, color=color, align="middle")
