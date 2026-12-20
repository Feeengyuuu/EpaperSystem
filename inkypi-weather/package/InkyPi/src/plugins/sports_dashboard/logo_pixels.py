"""Fit validated sports artwork without allocating a second large RGBA image."""

from contextlib import ExitStack, closing, contextmanager

from PIL import Image, ImageChops, ImageOps


# Each stripe holds at most 128 KiB of RGBA pixels at our source limits.
_STRIP_PIXELS = 32 * 1024
_LARGE_LOGO_PIXELS = 384 * 384


@contextmanager
def logo_pixels(source, *, keep_ground=False, alpha_threshold=1):
    """Use only on an owned decode. The pixels may be edited and cannot escape."""
    rgba = source if source.mode == "RGBA" and not source.readonly else source.convert("RGBA")
    try:
        if not keep_ground:
            clear_flat_ground(rgba)
        if alpha_threshold > 1:
            table = [0 if level < alpha_threshold else level for level in range(256)]
            for box in _bands(rgba.width, rgba.height):
                with closing(rgba.crop(box)) as band, closing(band.getchannel("A")) as alpha:
                    with closing(alpha.point(table)) as mask:
                        band.putalpha(mask)
                    rgba.paste(band, box)
        yield rgba
    finally:
        if rgba is not source:
            rgba.close()


def _bands(width, height):
    step = max(1, _STRIP_PIXELS // width)
    for top in range(0, height, step):
        yield (0, top, width, min(top + step, height))


def clear_flat_ground(logo):
    """Clear pixels near the dominant neutral corner colour of an opaque logo."""
    width, height = logo.size
    if width < 2 or height < 2 or logo.getextrema()[3][0] < 255:
        return
    corners = [logo.getpixel(p)[:3] for p in (
        (0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1),
    )]
    background = max(corners, key=corners.count)
    if max(background) - min(background) > 18:
        return

    # Preserve the original RGB values. A pixel stays opaque if any channel
    # differs by more than 28. Let Pillow apply the three lookup tables in C.
    tables = [[255 if abs(level - value) > 28 else 0 for level in range(256)] for value in background]
    for box in _bands(width, height):
        with ExitStack() as scratch:
            def own(image):
                return scratch.enter_context(closing(image))

            stripe = own(logo.crop(box))
            red, green, blue = [own(own(stripe.getchannel(i)).point(table)) for i, table in enumerate(tables)]
            rg = own(ImageChops.lighter(red, green))
            stripe.putalpha(own(ImageChops.lighter(rg, blue)))
            logo.paste(stripe, box)


def fit_region(image, box, size, method):
    """Fit the visible rectangle, leaving the result independent of the source."""
    small = fit_large_logo(image, box, size, method)
    if small is not None:
        return small
    if box == (0, 0, *image.size):
        return ImageOps.contain(image, size, method)
    with closing(image.crop(box)) as cropped:
        return ImageOps.contain(cropped, size, method)


def fit_large_logo(image, box, size, method):
    """Return a fitted RGBA thumbnail or None for the ordinary Pillow path.

    Pillow resamples premultiplied channels. Premultiply one stripe at a
    time and retain only the first pass's reduced pixels for the second.
    """
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    if width * height < _LARGE_LOGO_PIXELS or min(size) < 1 or image.mode != "RGBA":
        return None
    target_w, target_h = size
    if width / height > target_w / target_h:
        target_h = round(height / width * target_w)
    elif width / height < target_w / target_h:
        target_w = round(width / height * target_h)
    if not (0 < target_w <= width // 2 and 0 < target_h < height):
        return None

    # Match the pinned Pillow 13 ImagingResampleInner order, including the
    # rounded target dimensions. Swapping passes changes some alpha edges.
    vertical_first = height - target_h > 2 * (width - target_w)
    stage_size = (width, target_h) if vertical_first else (target_w, height)
    span, depth = (height, width) if vertical_first else (width, height)
    step = max(1, _STRIP_PIXELS // span)
    with closing(Image.new("RGBa", stage_size)) as stage:
        for start in range(0, depth, step):
            stop = min(depth, start + step)
            if vertical_first:
                stripe_box = (left + start, top, left + stop, bottom)
                stripe_size, offset = (stop - start, target_h), (start, 0)
            else:
                stripe_box = (left, top + start, right, top + stop)
                stripe_size, offset = (target_w, stop - start), (0, start)
            with closing(image.crop(stripe_box)) as stripe:
                with closing(stripe.convert("RGBa")) as premultiplied:
                    with closing(premultiplied.resize(stripe_size, method)) as reduced:
                        stage.paste(reduced, offset)
        with closing(stage.resize((target_w, target_h), method)) as result:
            fitted = result.convert("RGBA")
            fitted.info = image.info.copy()
            return fitted
