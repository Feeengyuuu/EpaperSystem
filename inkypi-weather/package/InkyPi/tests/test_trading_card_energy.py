from pathlib import Path
import sys

from PIL import Image, ImageChops
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plugins.daily_trading_card.energy import draw_energy  # noqa: E402
from utils.page_canvas import PageCanvas  # noqa: E402


KINDS = ("Fire", "Grass", "Water", "Psychic", "Fighting", "Colorless",
         "Metal", "Darkness", "Lightning", "Dragon", "Fairy")


@pytest.mark.parametrize("paper", ["#fffef7", "#172839"])
def test_energy_marks_stay_in_their_circle_and_use_distinct_shapes(paper):
    silhouettes = set()
    for kind in KINDS:
        canvas = PageCanvas({"paper": paper}, size=(27, 27))
        draw_energy(canvas, 13, 13, kind)
        with Image.new("RGB", canvas.image.size, paper) as ground:
            assert ImageChops.difference(ground, canvas.image).getbbox() == (4, 4, 23, 23)
            assert canvas.image.getpixel((4, 4)) == ground.getpixel((4, 4))
        # Inspect just the glyph, so changing the disc colour alone cannot distinguish cards.
        with canvas.image.crop((7, 7, 20, 20)).convert("L") as center:
            silhouette = center.point(lambda p: 255 if p < 75 else 0)
            assert silhouette.getbbox()
            silhouettes.add(silhouette.tobytes())
    assert len(silhouettes) == len(KINDS)


def test_repeated_cost_and_unknown_energy_preserve_alignment():
    canvas = PageCanvas({"paper": "#213e55"}, size=(105, 21))
    for i, kind in enumerate(("Fire", "Fire", "Water", "Other", None)):
        draw_energy(canvas, 10 + 21*i, 10, kind)
    icons = [canvas.image.crop((21*i, 0, 21*i + 21, 21)).tobytes() for i in range(5)]
    assert icons[0] == icons[1] and icons[3] == icons[4]
    assert len(set(icons)) == 3
