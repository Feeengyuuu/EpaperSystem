"""Fixed 800x480 NASA page: the day's picture with what it shows, beside space weather in plain words.

The picture fills the page's upper left to its edges. Under it on black stand its Chinese and English titles, one
or two sentences on what it shows, and its credit. The right column is weather_column's.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

from PIL import Image, ImageDraw, ImageOps

from plugins.apod.space_weather import SpaceWeatherSnapshot
from plugins.apod.weather_column import WeatherColumn
from utils.content_fonts import content_font

if TYPE_CHECKING:
    from plugins.apod.apod import ApodRecord

PAGE_SIZE = (800, 480)
PAGE_COLOR = (0, 0, 0)
TEXT_COLOR = (255, 255, 255)
PHOTO_WIDTH = 500
# The caption's box under the picture: its sides, its head and foot, and the most it may take.
CAPTION_LEFT, CAPTION_RIGHT = 14, 490
CAPTION_HEAD, CAPTION_FOOT = 11, 11
CAPTION_MIN_HEIGHT, CAPTION_MAX_HEIGHT = 96, 204
NASA_INSIGNIA_PATH = Path(__file__).resolve().parent / "nasa_logo.png"
NASA_INSIGNIA_SIZE = (52, 44)
TITLE_WIDTH = CAPTION_RIGHT - CAPTION_LEFT - NASA_INSIGNIA_SIZE[0] - 12
# What the picture is, over its title.
APOD_SOURCE_LABEL = "NASA 每日天文图"
STAND_IN_SOURCE_LABEL = "NASA 新图"
VIDEO_STILL_LABEL = "NASA 每日天文视频的截帧"
# Sizes tried from the largest, and the most lines: a title takes one line where it can.
ONE_LINE_SIZES, TITLE_SIZES, TITLE_LINES = (24, 22, 20), (22, 20, 18), 2
SUMMARY_SIZES, SUMMARY_LINES = (14, 13), 3
CLOSING_MARKS = "，。；：、！？）》”’…,.;:!?)"


class ApodPageLayoutError(ValueError):
    """The page's copy cannot be laid out."""


class ApodTranslationLayoutError(ApodPageLayoutError):
    """The Chinese title does not fit, while the page without it would."""


@dataclass(frozen=True)
class CaptionLine:
    role: str
    text: str
    size: int
    bold: bool
    y: int


@dataclass(frozen=True)
class CaptionLayout:
    top: int
    lines: tuple[CaptionLine, ...]

    def copy(self, role):
        """The lines of one role ("kicker", "title", "original", "summary", "credit")."""
        return tuple(line.text for line in self.lines if line.role == role)


@dataclass(frozen=True)
class ApodPageMeasurement:
    """Pure measured geometry shared by media admission and final rendering."""

    caption: CaptionLayout
    photo_rect: tuple[int, int, int, int]
    photo_size: tuple[int, int]
    content_signature: tuple[str, ...]


def _measurement_signature(*, apod: "ApodRecord", title_zh, translation_unavailable, dimensions) -> tuple[str, ...]:
    return (
        str(apod.title_en),
        str(title_zh or ""),
        "1" if translation_unavailable else "0",
        str(getattr(apod, "summary_zh", None) or ""),
        str(apod.copyright or ""),
        str(apod.date),
        str(apod.warning or ""),
        "still" if getattr(apod, "video_still", False) else "",
        "stand-in" if getattr(apod, "stand_in", False) else "",
        f"{int(dimensions[0])}x{int(dimensions[1])}",
    )


def fit_photo(source: Image.Image, photo_size: tuple[int, int]) -> Image.Image:
    """Apply EXIF orientation and one centered cover crop with no letterboxing."""

    # Work on the caller's pixels until rotation or a mode conversion really
    # needs a separate buffer. fit() always returns its own image.
    with ExitStack() as stack:
        photo = source
        if source.getexif().get(274) in (2, 3, 4, 5, 6, 7, 8):
            photo = ImageOps.exif_transpose(source)
            stack.callback(photo.close)
        if photo.mode != "RGB":
            photo = photo.convert("RGB")
            stack.callback(photo.close)
        return ImageOps.fit(photo, photo_size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.5))


# --- The caption ---------------------------------------------------------------------------------------

def _width(text, size, bold):
    return content_font(size, bold, profile="news").getlength(text)


def _wrap(text, size, bold, width):
    """``text`` in lines of at most ``width`` px: Latin breaks between words, Chinese anywhere but before a
    closing mark; a single word longer than the line is broken where it must be."""
    rest, lines = " ".join(str(text or "").split()), []
    while rest:
        if _width(rest, size, bold) <= width:
            return [*lines, rest]
        cut = 1
        while cut < len(rest) and _width(rest[:cut + 1].rstrip(), size, bold) <= width:
            cut += 1
        at = cut
        while at > 1 and (rest[at] in CLOSING_MARKS or (rest[at - 1].isascii() and rest[at].isascii()
                                                      and not rest[at - 1].isspace() and not rest[at].isspace())):
            at -= 1
        cut = at if at > 1 else cut
        lines.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return lines


def _cut(lines, count, size, bold, width):
    """The first ``count`` lines, the last ending in "…" when more was said."""
    if len(lines) <= count:
        return lines
    last = lines[count - 1]
    while last and _width(last.rstrip() + "…", size, bold) > width:
        last = last[:-1]
    return [*lines[:count - 1], last.rstrip() + "…"]


def _fitted(text, sizes, bold, width, most):
    """(size, lines) of the largest size that needs at most ``most`` lines, else of the smallest."""
    for size in sizes:
        lines = _wrap(text, size, bold, width)
        if len(lines) <= most:
            break
    return size, lines


def _kicker(apod):
    """What the picture is and its day; a stand-in's or a fallback's reason takes the name's place."""
    day = date.fromisoformat(str(apod.date))
    label = STAND_IN_SOURCE_LABEL if getattr(apod, "stand_in", False) else APOD_SOURCE_LABEL
    if getattr(apod, "video_still", False):
        label = VIDEO_STILL_LABEL
    if apod.warning:
        label = " ".join(str(apod.warning).replace("\N{MIDDLE DOT}", "|").replace("\N{BULLET}", "|").split())
        # A fallback's warning names its day itself: "LATEST AVAILABLE | APOD 2026-07-21".
        label = label.replace("LATEST AVAILABLE |", "最近一张 |").replace(f" {day.isoformat()}", "")
    return f"{label} | {day.year}年{day.month}月{day.day}日"


def _layout_caption(apod, title_zh) -> CaptionLayout:
    full = CAPTION_RIGHT - CAPTION_LEFT
    kicker_size = next((size for size in (12, 11) if _width(_kicker(apod), size, False) <= TITLE_WIDTH), 10)
    kicker = _cut(_wrap(_kicker(apod), kicker_size, False, TITLE_WIDTH), 1, kicker_size, False, TITLE_WIDTH)
    name = title_zh or apod.title_en
    size, title = _fitted(name, ONE_LINE_SIZES, True, TITLE_WIDTH, 1)
    if len(title) > 1:
        size, title = _fitted(name, TITLE_SIZES, True, TITLE_WIDTH, TITLE_LINES)
    if title_zh and len(title) > TITLE_LINES:
        raise ApodTranslationLayoutError("the Chinese title needs more than two lines")
    # (role, lines, size, bold, room over the first line, line pitch)
    blocks = [("kicker", kicker, kicker_size, False, 0, 16),
              ("title", _cut(title, 3, size, True, TITLE_WIDTH), size, True, 2, size + 6)]
    if title_zh:
        small, original = _fitted(apod.title_en, (13, 12, 11), False, full, 2)
        blocks.append(("original", _cut(original, 2, small, False, full), small, False, 1, small + 5))
    foot = []
    if apod.copyright:
        small, credit = _fitted(f"图片：{apod.copyright}", (11, 10), False, full, 2)
        foot.append(("credit", _cut(credit, 4, small, False, full), small, False, 6, small + 4))

    def height(parts):
        return CAPTION_HEAD + CAPTION_FOOT + sum(room + len(lines) * pitch for _r, lines, _s, _b, room, pitch in parts)

    summary = getattr(apod, "summary_zh", None)
    if summary:
        # The words about the picture give way to its titles and its credit.
        small, told = _fitted(summary, SUMMARY_SIZES, False, full, SUMMARY_LINES)
        said = [("summary", _cut(told, SUMMARY_LINES, small, False, full), small, False, 6, small + 6)]
        if height([*blocks, *said, *foot]) <= CAPTION_MAX_HEIGHT:
            blocks += said
    blocks += foot
    top = PAGE_SIZE[1] - min(CAPTION_MAX_HEIGHT, max(CAPTION_MIN_HEIGHT, height(blocks)))
    y, placed = top + CAPTION_HEAD, []
    for role, lines, size, bold, room, pitch in blocks:
        y += room
        for text in lines:
            placed.append(CaptionLine(role, text, size, bold, y + pitch // 2))
            y += pitch
    return CaptionLayout(top, tuple(placed))


def measure_apod_page(
    *,
    apod: "ApodRecord",
    title_zh: str | None,
    translation_unavailable: bool,
    dimensions: tuple[int, int] = PAGE_SIZE,
) -> ApodPageMeasurement:
    """Measure the exact caption and final photo rectangle without decoding media."""

    if tuple(dimensions) != PAGE_SIZE:
        raise ValueError("APOD page requires the approved 800x480 dimensions")
    caption = _layout_caption(apod, title_zh)
    return ApodPageMeasurement(
        caption=caption,
        photo_rect=(0, 0, PHOTO_WIDTH, caption.top),
        photo_size=(PHOTO_WIDTH, caption.top),
        content_signature=_measurement_signature(
            apod=apod, title_zh=title_zh, translation_unavailable=translation_unavailable, dimensions=dimensions),
    )


@lru_cache(maxsize=1)
def _insignia():
    with Image.open(NASA_INSIGNIA_PATH) as source:
        art = source.convert("RGBA")
    return ImageOps.contain(art.crop(art.getchannel("A").getbbox()), NASA_INSIGNIA_SIZE, Image.Resampling.LANCZOS)


def _draw_caption(canvas, draw, layout):
    for line in layout.lines:
        draw.text((CAPTION_LEFT, line.y), line.text, font=content_font(line.size, line.bold, profile="news"),
                  fill=TEXT_COLOR, anchor="lm")
    insignia = _insignia()
    canvas.paste(insignia, (CAPTION_RIGHT - insignia.width, layout.top + CAPTION_HEAD), insignia)


def render_apod_page(
    *,
    apod: "ApodRecord",
    title_zh: str | None,
    translation_unavailable: bool,
    weather: SpaceWeatherSnapshot,
    source_image: Image.Image,
    rendered_at_utc: datetime,
    dimensions: tuple[int, int] = PAGE_SIZE,
    measurement: ApodPageMeasurement | None = None,
    sky: Mapping | None = None,
) -> Image.Image:
    """The page for one picture and one reading; ``sky`` holds JPL's asteroids and tonight's planets."""

    if tuple(dimensions) != PAGE_SIZE:
        raise ValueError("APOD page requires the approved 800x480 dimensions")
    copy = {"apod": apod, "title_zh": title_zh, "translation_unavailable": translation_unavailable, "dimensions": dimensions}
    measured = measurement or measure_apod_page(**copy)
    if measured.content_signature != _measurement_signature(**copy):
        raise ValueError("APOD page measurement does not match caption content")

    canvas = Image.new("RGB", PAGE_SIZE, PAGE_COLOR)
    draw = ImageDraw.Draw(canvas)
    with fit_photo(source_image, measured.photo_size) as photo:
        canvas.paste(photo, measured.photo_rect[:2])
    _draw_caption(canvas, draw, measured.caption)
    WeatherColumn(canvas, draw, weather, sky, rendered_at_utc).render()
    return canvas
