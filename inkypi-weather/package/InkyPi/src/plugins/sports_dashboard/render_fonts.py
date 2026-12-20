"""Share fonts already owned by a render without extending their lifetime."""

from contextlib import contextmanager
from contextvars import ContextVar
from weakref import WeakValueDictionary

from utils.fonts import GlyphSafeFont, SystemFont


_FONTS = ContextVar("sports_render_fonts", default=None)
_MAX_ACTIVE_KEYS = 128


def reference_height(font, text):
    """Measure the hinted height without caching a 4x face just for spacing.

    SystemFont keeps the native vertical bounds. Its supersampling only
    changes the horizontal bounds, which sports type matching discards.
    """
    box = GlyphSafeFont.getbbox(font, text) if isinstance(font, SystemFont) else font.getbbox(text)
    return box[3] - box[1]


@contextmanager
def render_font_scope():
    # Each render, including nested renders, owns a separate lookup. Values are
    # weak: the caller's last reference releases the native font immediately.
    fonts = WeakValueDictionary()
    token = _FONTS.set(fonts)
    try:
        yield
    finally:
        fonts.clear()
        _FONTS.reset(token)


def render_font(loader, size, bold=False):
    size, bold = int(size), bool(bold)
    fonts = _FONTS.get()
    if fonts is None:
        return loader(size, bold=bold)
    key = (loader, size, bold)
    font = fonts.get(key)
    if font is not None:
        return font
    font = loader(size, bold=bold)
    if len(fonts) < _MAX_ACTIVE_KEYS:
        try:
            fonts[key] = font
        except TypeError:
            # Compatibility with alternate font implementations without weakrefs.
            pass
    return font
