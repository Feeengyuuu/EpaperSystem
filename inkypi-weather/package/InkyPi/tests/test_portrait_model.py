import numpy as np
from PIL import Image

from plugins.outside_now.portrait_model import probabilities


def test_portrait_probabilities_match_mediapipe_selfie_segmenter_v1():
    # Draw shoulders, hair and face with deterministic texture, using integer math.
    y, x = np.ogrid[:256, :256]
    rgb = np.empty((256, 256, 3), dtype=np.int32)
    rgb[:] = (35, 80, 120)
    rgb[(x - 128) ** 2 + (y - 256) ** 2 < 94**2] = (150, 50, 30)
    rgb[((x - 128) * 11) ** 2 + ((y - 88) * 9) ** 2 < 594**2] = (34, 23, 14)
    rgb[((x - 128) * 6) ** 2 + ((y - 108) * 5) ** 2 < 300**2] = (230, 170, 125)
    rgb += ((x * 7 + y * 11 + x * y * 13) % 25 - 12)[:, :, None]

    mask = probabilities(Image.fromarray(rgb.astype(np.uint8)), checkpoint=lambda: None)
    assert mask.shape == (256, 256)
    assert 0 <= mask.min() <= mask.max() <= 1

    # MediaPipe 1.5.0 ImageSegmenter (CPU, float16/1), confidence_masks[0].
    # Check the soft boundary on both sides and allow for float32 rounding.
    np.testing.assert_allclose(mask.mean(), 0.39630848, atol=1e-4)
    np.testing.assert_allclose(
        [mask[0, 0], mask[128, 128], mask[152, 91], mask[165, 156],
         mask[199, 53], mask[35, 114], mask[78, 180], mask[78, 81]],
        [0.0, 1.0, 0.05023838, 0.249941, 0.50008404, 0.69986105, 0.8499359, 0.950016],
        atol=5e-4,
    )
