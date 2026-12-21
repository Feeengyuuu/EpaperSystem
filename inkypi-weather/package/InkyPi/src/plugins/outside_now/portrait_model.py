"""CPU inference for the fixed MediaPipe Selfie Segmenter v1 (see assets/portrait_model).

Only used for a new opaque player photo. Keep the activations in HWC order, one
image at a time, and keep just three skip connections between encoder and decoder.
"""

from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image


@lru_cache(maxsize=1)
def _layers():
    path = Path(__file__).parent / "assets" / "portrait_model" / "portrait.npz"
    with np.load(path, allow_pickle=False) as model:
        values = model["values"].astype(np.float32)
        layers = []
        offset = 0
        for out, h, w, channels, count in model["dimensions"].tolist():
            end = offset + out * h * w * channels
            kernel = values[offset:end].reshape(out, h, w, channels)
            layers.append((kernel.squeeze(), values[end:end + count]))
            offset = end + count
    return layers


def _sigmoid(x):
    return 1 / (1 + np.exp(-np.clip(x, -80, 80)))


def _relu(x):
    return np.maximum(x, 0)


def _swish(x):
    return x * np.clip(x + 3, 0, 6) / 6


def _point(x, layer):
    weights, bias = _layers()[layer]
    return (x.reshape(-1, x.shape[-1]) @ weights.T + bias).reshape(*x.shape[:-1], bias.size)


def _depth(x, layer, stride=1):
    weights, bias = _layers()[layer]
    size = weights.shape[0]
    before = (size - stride) // 2
    pad = (before, size // 2)
    h, w, channels = x.shape
    padded = np.pad(x, (pad, pad, (0, 0)))
    result = np.empty((h // stride, w // stride, channels), dtype=np.float32)
    result[:] = bias
    for i in range(size):
        for j in range(size):
            result += padded[i:i + h:stride, j:j + w:stride] * weights[i, j]
    return result


def _gate(x, layer):
    pooled = x.mean(axis=(0, 1))
    return _sigmoid(_point(_relu(_point(pooled, layer)), layer + 1))


def _double(x):
    """TFLite bilinear resize with half-pixel centers and clamped boundaries."""
    for axis in (0, 1):
        a = x.swapaxes(0, axis)
        b = np.empty((2 * len(a), *a.shape[1:]), dtype=a.dtype)
        b[0], b[-1] = a[0], a[-1]
        b[1:-1:2] = a[:-1] * 0.75 + a[1:] * 0.25
        b[2::2] = a[:-1] * 0.25 + a[1:] * 0.75
        x = b.swapaxes(0, axis)
    return x


def probabilities(picture, checkpoint):
    """Return a 256-square foreground probability map for a single RGB(A) thumbnail."""
    checkpoint()
    rgb = picture.convert("RGB").resize((256, 256), Image.Resampling.BILINEAR)
    x = np.asarray(rgb, dtype=np.float32) / 255
    weights, bias = _layers()[0]
    padded = np.pad(x, ((0, 1), (0, 1), (0, 0)))
    patches = np.concatenate([padded[i:i+256:2, j:j+256:2] for i in range(3) for j in range(3)], axis=2)
    first = _swish((patches.reshape(-1, 27) @ weights.reshape(16, 27).T + bias).reshape(128, 128, 16))
    del patches, padded
    x = _relu(_depth(_relu(_point(first, 1)), 2, 2))
    second = _point(x * _gate(x, 3), 5)
    x = _point(_relu(_depth(_relu(_point(second, 6)), 7, 2)), 8)
    third = x + _point(_relu(_depth(_relu(_point(x, 9)), 10)), 11)
    for start in (12, 17, 22, 27, 32):
        checkpoint()
        block = _swish(_depth(_swish(_point(third if start == 12 else x, start)), start + 1,
                              2 if start == 12 else 1))
        residual = _point(block * _gate(block, start + 2), start + 4)
        x = residual if start == 12 else x + residual

    x = _relu(_point(x, 37)) * _sigmoid(_point(x.mean(axis=(0, 1)), 38))
    for start, skip in ((39, third), (44, second), (49, first)):
        checkpoint()
        # A linear projection commutes with bilinear interpolation. Upscale fewer channels.
        x = _double(_point(x, start))
        x = _relu(_point(x + skip * _gate(x + skip, start + 1), start + 3))
        x += _relu(_depth(x, start + 4))
    checkpoint()
    # The final transpose convolution has kernel size and stride two, hence no overlap.
    weights, bias = _layers()[54]
    logits = x.reshape(-1, 16) @ weights.reshape(4, 16).T + bias
    return _sigmoid(logits.reshape(128, 128, 2, 2).transpose(0, 2, 1, 3).reshape(256, 256))
