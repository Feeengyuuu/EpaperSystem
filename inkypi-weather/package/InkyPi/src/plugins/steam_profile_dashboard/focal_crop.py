"""Frame a game's artwork on its subject when the page shows only part of it.

Steam's library hero art is three times as wide as it is tall and its subject stands anywhere
along it (Counter-Strike 2's soldiers are at the far right). The window with the most edge
detail is kept, with a light pull to the middle. This is a bounded local estimate: no model,
no network and no cache writes.
"""

from PIL import Image, ImageFilter

THUMBNAIL = 192
CENTRE_PULL = 0.25


def _detail(source, horizontal):
    """The edge detail of each column (or row) of a small grey copy."""
    thumb = source.convert("L")
    thumb.thumbnail((THUMBNAIL, THUMBNAIL), Image.Resampling.LANCZOS)
    if min(thumb.size) < 6:
        return []
    # Fine texture is softened first; the filter's artificial outer boundary is left out.
    edges = thumb.filter(ImageFilter.GaussianBlur(0.8)).filter(ImageFilter.FIND_EDGES)
    edges = edges.crop((2, 2, edges.width - 2, edges.height - 2))
    width, height = edges.size
    pixels = edges.tobytes()
    if horizontal:
        return [sum((pixels[y * width + x] / 255) ** 2 for y in range(height)) ** 0.5 for x in range(width)]
    return [sum((pixels[y * width + x] / 255) ** 2 for x in range(width)) ** 0.5 for y in range(height)]


def _window_start(scores, share):
    """Where the window covering ``share`` of the scores should start, 0-1 of the whole."""
    count = len(scores)
    span = max(1, min(count, round(count * share)))
    totals = [sum(scores[start:start + span]) for start in range(count - span + 1)]
    most = max(totals, default=0)
    if most <= 1e-6:
        return (1 - share) / 2
    best = max(range(len(totals)),
               key=lambda start: totals[start] / most - CENTRE_PULL * abs((start + span / 2) / count - 0.5))
    return min(best / count, 1 - share)


def subject_cover_fit(source, size, zoom=1.0):
    """``source`` filling ``size`` (``zoom`` times closer), cropped round its subject, and the box
    taken from it."""
    scale = max(size[0] / source.width, size[1] / source.height) * zoom
    width, height = min(source.width, size[0] / scale), min(source.height, size[1] / scale)
    left = top = 0.0
    if width < source.width - 1:
        left = _window_start(_detail(source, True), width / source.width) * source.width
    if height < source.height - 1:
        top = _window_start(_detail(source, False), height / source.height) * source.height
    box = (left, top, left + width, top + height)
    return source.resize(size, Image.Resampling.LANCZOS, box=box), {"source_box": [round(edge, 1) for edge in box]}
