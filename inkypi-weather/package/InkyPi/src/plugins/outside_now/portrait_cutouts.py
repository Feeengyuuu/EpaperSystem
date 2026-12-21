"""Optional player mattes, shared between the arena and 窗外此刻.

The original thumbnail stays intact on disk. A changed image gets a new key
even at the same URL, and identical pixels can share a matte across providers.
"""

import logging
from hashlib import sha256
from io import BytesIO
from pathlib import Path

from PIL import Image

from runtime.refresh_contracts import TaskCancelled
from utils.cache_manager import CacheBudget, cache_namespace_for_directory
from utils.safe_image import ImageLimits, safe_image_view


logger = logging.getLogger(__name__)
BUNDLED = Path(__file__).parent / "assets" / "portrait_masks"
BUDGET = CacheBudget(max_age_seconds=30 * 86400, max_files=256, max_bytes=2 * 1024 * 1024)
LIMITS = ImageLimits(max_bytes=65536, max_width=160, max_height=200, max_pixels=32000)
MAX_NEW = 4
MAX_SECONDS = 2.5


def _key(photo):
    if photo.mode == "RGBA":
        if photo.getextrema()[3][0] < 16:
            return None  # The publisher supplied transparency.
        if photo.size == (160, 160) and (BUNDLED / (sha256(photo.tobytes()).hexdigest() + ".png")).is_file():
            return None  # Keep the reviewed, pixel-specific BWF matte.
    with photo.convert("RGB") as rgb:
        return f"v1-{photo.width}x{photo.height}-{sha256(rgb.tobytes()).hexdigest()}.png"


def _generate(photo, checkpoint):
    import numpy as np

    from .portrait_model import probabilities

    prob = probabilities(photo, checkpoint)
    checkpoint()
    # A blank, full or off-centre prediction would erase the player or keep
    # the whole background. Remember a refusal until the pixels/model change.
    if not (0.10 < prob.mean() < 0.92 and prob[80:170, 80:170].mean() > 0.5):
        return Image.new("L", (1, 1), 255)
    confidence = np.asarray(Image.fromarray(prob).resize(photo.size, Image.Resampling.BILINEAR))
    alpha = ((confidence - 0.18) / 0.64).clip(0, 1)
    # A plain studio backdrop can bleed into a shoulder. Trim only the lower
    # half, only matching pixels connected to an edge, and leave hair untouched.
    rgb = np.asarray(photo, dtype=np.float32)[:, :, :3]
    background = rgb[confidence < 0.06]
    if len(background) > confidence.size * 0.08:
        distance = np.abs(rgb - np.median(background, axis=0)).max(axis=2)
        if (distance[confidence < 0.06] < 8).mean() > 0.75 and np.median(distance[confidence > 0.5]) > 24:
            for step in (1, -1):
                reach = np.maximum.accumulate(distance[:, ::step], axis=1)
                # Preserve fine detail at the boundary with a one-row overlap.
                reach[1:-1] = np.maximum(reach[1:-1], np.maximum(reach[2:], reach[:-2]))
                edge = confidence[:, ::step][:, :3].mean(axis=1)
                rows = (np.arange(len(edge)) >= len(edge) // 2) & (edge < 0.95)
                alpha[rows, ::step] *= ((reach[rows] - 8) / 10).clip(0, 1)
    return Image.fromarray((alpha * 255).astype("uint8"))


def _apply(photo, mask):
    if mask.mode != "L":
        return False
    if mask.size == (1, 1):
        return mask.getpixel((0, 0)) == 255
    if mask.size != photo.size or mask.getextrema() == (0, 0):
        return False
    photo.putalpha(mask)
    photo.info["portrait_cutout"] = True
    return True


def apply_cutouts(images, urls, directory, *, allow_network, context, reserve_seconds):
    """Apply known masks even on read-only redraws. Bound new inference to the refresh budget."""
    stop = min(context.clock() + MAX_SECONDS, context.deadline_monotonic - max(0.5, reserve_seconds))
    new = 0
    namespace = None

    def checkpoint():
        context.raise_if_cancelled()
        if context.clock() >= stop:
            raise TimeoutError("portrait budget exhausted")

    for url in dict.fromkeys(urls):
        photo = images.get(url)
        if photo is None:
            continue
        context.raise_if_cancelled()
        try:
            key = _key(photo)
            if key is None:
                continue
            path = directory / key
            if path.is_symlink():
                continue
            if allow_network:
                namespace = namespace or cache_namespace_for_directory(directory, BUDGET)
                path = namespace.get_path(key)
            if path and path.is_file():
                try:
                    with safe_image_view(path, limits=LIMITS) as mask:
                        if _apply(photo, mask):
                            continue
                except (OSError, ValueError):
                    pass  # Rebuild a damaged entry on the next writable refresh.
            if not allow_network or new >= MAX_NEW or context.clock() >= stop:
                continue
            new += 1
            with _generate(photo, checkpoint) as mask:
                output = BytesIO()
                mask.save(output, format="PNG")
                checkpoint()
                namespace.put_bytes(key, output.getvalue())
                _apply(photo, mask)
        except TaskCancelled:
            raise
        except TimeoutError:
            continue
        except Exception as exc:
            # A missing model or disk error must not suppress a match or discard its original photo.
            logger.warning("Player cutout unavailable (%s)", type(exc).__name__)
