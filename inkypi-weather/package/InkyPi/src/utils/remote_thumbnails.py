"""Small, bounded thumbnails of remote cover art; cache-only reads have no write side effects.

Each caller supplies its own host allowlist (``safe_url``) and User-Agent. Downloads only
happen during a data refresh and stop when the task is short on time.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from PIL import Image

from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
from utils.cache_manager import CacheBudget, cache_namespace_for_directory
from utils.safe_image import ImageLimits, safe_image_view
from utils.svg_logo import is_svg_url, render_svg


LIMITS = ImageLimits(max_bytes=1024 * 1024, max_width=2048, max_height=2048, max_pixels=2048 * 2048)
BUDGET = CacheBudget(max_bytes=6 * 1024 * 1024, max_files=64, max_age_seconds=21 * 86400)
MIN_SECONDS_PER_IMAGE = 4.0
# An SVG names itself near its start; an error page served under a logo's address does not.
SVG_SNIFF_BYTES = 4096


@contextmanager
def collect_thumbnails():
    """Transfer the finished batch to the caller, closing partial results on any interruption."""
    images = {}
    try:
        yield images
    except BaseException:
        for picture in images.values():
            picture.close()
        raise


def _key(url, keep_alpha=False):
    # A picture kept with its transparency is cached apart from one flattened before.
    return ("v1a-" if keep_alpha else "v1-") + sha256(url.encode("utf-8")).hexdigest() + ".png"


def _drawn_svg(payload, side):
    """The SVG ``payload`` drawn ``side`` px on its longer side (RGBA); ValueError for a body that
    is no drawable SVG, whatever its renderer raised (MuPDF's own errors are plain Exceptions)."""
    if b"<svg" not in bytes(payload[:SVG_SNIFF_BYTES]).lower():
        raise ValueError("not an SVG")
    try:
        return render_svg(payload, side)
    except Exception as error:
        raise ValueError("SVG could not be drawn") from error


def _thumbnail(original, size, mode):
    # Pillow cannot reduce all 16-bit PNGs directly. Scale their full range
    # before resampling so that highlights do not clip to white.
    if original.mode == "I;16":
        with original.point(lambda v: v / 257 + 0.5).convert("L") as gray:
            gray.thumbnail(size, Image.Resampling.LANCZOS)
            return gray.convert(mode)
    original.thumbnail(size, Image.Resampling.LANCZOS)
    return original.convert(mode)


def load_thumbnails(urls, cache_dir, *, http, context, cached_only, safe_url, user_agent,
                    size=(480, 270), budget=BUDGET, keep_alpha=False, max_bytes=LIMITS.max_bytes, headers=None,
                    svg_side=None, render_reserve_seconds=0):
    """Return {url: RGB thumbnail} for URLs that are cached or could be fetched in time; RGBA
    with ``keep_alpha``, so a transparent seal or logo keeps its transparency. A download may run
    to ``max_bytes`` (a large but poorly compressed figure); its pixels stay within ``LIMITS``.
    ``headers`` go with each download beside the User-Agent (a CDN that wants its site as Referer).
    With ``svg_side`` an address ending in .svg is drawn that many px on its longer side and kept
    as a picture like the rest; without it such an address gives none."""
    directory = Path(cache_dir)
    download_limits = replace(LIMITS, max_bytes=max_bytes)
    mode = "RGBA" if keep_alpha else "RGB"
    # A child timeout can stop downloads while the parent still owns the pictures already found.
    task = context
    if render_reserve_seconds > 0 and not cached_only:
        task = TaskContext(context.cancel_event, context.deadline_monotonic - render_reserve_seconds, context.clock)
    images, namespace = {}, None
    if not cached_only:
        # Every kept picture asked for again counts as just used before any new one is stored: the
        # cache drops its least recently used files first, and a picture still on the page must not
        # be the one a newcomer pushes out (a later cache-only redraw would show its placeholder).
        kept = [name for name in dict.fromkeys(_key(url, keep_alpha) for url in map(safe_url, urls) if url)
                if (directory / name).is_file() and not (directory / name).is_symlink()]
        if kept:
            try:
                namespace = cache_namespace_for_directory(directory, budget)
                for name in kept:
                    namespace.get_path(name)
            except (OSError, ValueError, RuntimeError):
                pass
    for raw in urls:
        url = safe_url(raw)
        if not url or url in images:
            continue
        path = directory / _key(url, keep_alpha)
        thumb = None
        try:
            if path.is_symlink():
                continue
            if path.is_file():
                with safe_image_view(path, limits=LIMITS) as cached:
                    images[url] = cached.convert(mode)
                continue
            if cached_only or task.remaining_seconds() < MIN_SECONDS_PER_IMAGE:
                continue
            response = http.request_bytes("GET", url, timeout=7, max_bytes=max_bytes, context=task,
                                          headers={**(headers or {}), "User-Agent": user_agent},
                                          allow_redirects=False)
            with (_drawn_svg(response.data, svg_side) if svg_side and is_svg_url(url)
                  else safe_image_view(response.data, limits=download_limits)) as original:
                thumb = _thumbnail(original, size, mode)
            output = BytesIO()
            thumb.save(output, format="PNG", compress_level=6)
            task.raise_if_cancelled()
            namespace = namespace or cache_namespace_for_directory(directory, budget)
            namespace.put_bytes(path.name, output.getvalue())
            images[url] = thumb
            thumb = None
        except TaskCancelled as exc:
            if task is not context and isinstance(exc, TaskDeadlineExceeded):
                try:
                    context.raise_if_cancelled()
                except TaskCancelled:
                    for image in images.values():
                        image.close()
                    raise
                cached_only = True
                continue
            for image in images.values():
                image.close()
            raise
        except (OSError, ValueError, RuntimeError):
            # A missing picture never turns valid listings into a failed refresh.
            continue
        finally:
            if thumb is not None:
                thumb.close()
    return images
