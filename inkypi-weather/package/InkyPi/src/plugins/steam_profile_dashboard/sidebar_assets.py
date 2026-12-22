"""Read the page's bundled small artwork without network or writable cache state."""

from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps

from utils.safe_image import ImageLimits, safe_open_image


ASSET_ROOT = Path(__file__).resolve().parent / "assets" / "sidebar"
STROKE_ROOT = Path(__file__).resolve().parent / "assets" / "name_strokes"
STROKE_COUNT = 4
ASSET_NAMES = frozenset({"games", "friends", "recent", "total", "badges", "xp", "steam",
                         "heading_game", "heading_hours", "heading_friends"})
_LIMITS = ImageLimits(max_bytes=8 * 1024 * 1024, max_width=2048,
                      max_height=2048, max_pixels=4_194_304,
                      allowed_formats=frozenset({"PNG"}))


@lru_cache(maxsize=len(ASSET_NAMES))
def _source(name):
    if name not in ASSET_NAMES:
        return None
    try:
        with safe_open_image(ASSET_ROOT / f"{name}.png", limits=_LIMITS) as opened:
            image = opened.convert("RGBA")
        bounds = image.getchannel("A").getbbox()
        if bounds is None:
            image.close()
            return None
        cropped = image.crop(bounds)
        image.close()
        # Retain only a small in-memory master for the 15–30 px display assets.
        cropped.thumbnail((128, 128), Image.Resampling.LANCZOS)
        return cropped
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=STROKE_COUNT)
def name_stroke(index):
    """One of the hand-painted name strokes (white paint on transparency), or None."""
    if type(index) is not int or not 0 <= index < STROKE_COUNT:
        return None
    try:
        with safe_open_image(STROKE_ROOT / f"stroke_{index + 1}.png", limits=_LIMITS) as opened:
            return opened.convert("RGBA")
    except (OSError, ValueError):
        return None


def sidebar_asset(name, size):
    """Contain visible alpha bounds in a fresh transparent square.

    The source PNG is immutable package artwork. Missing or invalid artwork
    returns None and the renderer leaves the symbol out.
    """
    if name not in ASSET_NAMES or type(size) is not int or not 1 <= size <= 128:
        return None
    source = _source(name)
    if source is None:
        return None
    fitted = ImageOps.contain(source, (size, size), method=Image.Resampling.LANCZOS)
    tile = Image.new("RGBA", (size, size))
    tile.alpha_composite(fitted, ((size - fitted.width) // 2, (size - fitted.height) // 2))
    return tile
