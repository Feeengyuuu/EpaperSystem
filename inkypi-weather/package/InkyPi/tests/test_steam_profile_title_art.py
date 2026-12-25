"""A game's title set on its hero art: clear of the subject, readable, and the same every time."""

from io import BytesIO

from PIL import Image, ImageChops, ImageDraw
import pytest

from plugins.steam_profile_dashboard import title_art as subject

SIZE = (306, 126)


def hero(figure, ground=(60, 90, 140)):
    """A plain 960 x 310 hero with a busy figure between two x positions."""
    image = Image.new("RGB", (960, 310), ground)
    pen = ImageDraw.Draw(image)
    for y in range(20, 300, 14):
        for x in range(figure[0], figure[1], 14):
            pen.rectangle((x, y, x + 6, y + 6), fill=(240, 60, 40))
    return image


def title(colour=(255, 255, 255), size=(400, 90)):
    return Image.new("RGBA", size, (*colour, 255))


def placed(art, logo):
    sizes = [subject._sized(logo, SIZE, share).size for share in subject.SMALLER]
    box, corner, index = subject._arrange(art, SIZE, sizes)
    return (box, corner), sizes[index]


@pytest.mark.parametrize("figure, side", [((690, 940), "left"), ((20, 270), "right")])
def test_the_title_stands_beside_the_subject_wherever_that_is(figure, side):
    (box, corner), size = placed(hero(figure), title())
    scale = SIZE[0] / (box[2] - box[0])
    seen = (figure[0] - box[0]) * scale, (figure[1] - box[0]) * scale
    # All of the figure is in view, and the title is beside it.
    assert seen[0] >= -4 and seen[1] <= SIZE[0] + 4
    assert corner[0] + size[0] <= seen[0] if side == "left" else corner[0] >= seen[1]


@pytest.mark.parametrize("size", [(306, 126), (306, 60), (306, 190), (300, 20)])
@pytest.mark.parametrize("logo", [(640, 90), (300, 300), (60, 400), (3, 2)])
def test_the_picture_is_filled_to_its_edges_and_holds_the_whole_title(size, logo):
    art = Image.new("RGB", (960, 310), (40, 60, 90))
    result, _bare = subject.title_art(art, title(size=logo), size)
    assert result.mode == "RGB" and result.size == size
    drawn = ImageChops.difference(result, Image.new("RGB", size, (40, 60, 90))).convert("L").getbbox()
    assert drawn[0] > 0 and drawn[1] >= 0 and drawn[2] < size[0] and drawn[3] <= size[1]
    assert drawn[2] - drawn[0] <= size[0] * subject.TITLE_WIDTH + 1
    assert drawn[3] - drawn[1] <= size[1] * subject.TITLE_HEIGHT + 1


def test_art_the_title_reads_on_is_left_as_it_is():
    result, _bare = subject.title_art(Image.new("RGB", (960, 310), (40, 60, 90)), title(), SIZE)
    assert {colour for _count, colour in result.getcolors(SIZE[0] * SIZE[1])} == {(40, 60, 90), (255, 255, 255)}


def test_the_same_picture_without_the_title_comes_beside_it():
    # Toned for the title too: the reflection made from it is the shown picture's own.
    art, bare = subject.title_art(hero((690, 940), (245, 235, 10)), title((250, 240, 20)), SIZE)
    box = ImageChops.difference(art, bare).getbbox()
    assert art.size == bare.size == SIZE and box is not None
    assert (box[2] - box[0]) * (box[3] - box[1]) < 0.4 * SIZE[0] * SIZE[1]
    assert max(bare.getpixel((2, 2))) < 245


@pytest.mark.parametrize("ink, ground", [((170, 15, 20), (10, 10, 10)), ((255, 255, 255), (40, 60, 90))])
def test_a_title_that_differs_in_colour_leaves_dark_art_dark(ink, ground):
    result, _bare = subject.title_art(Image.new("RGB", (960, 310), ground), title(ink), SIZE)
    assert {colour for _count, colour in result.getcolors(SIZE[0] * SIZE[1])} == {ground, ink}


def test_a_title_with_its_own_outline_leaves_the_art_as_it_is():
    # Mid-grey letters on mid-grey art, each with a black edge and a white one of its own.
    logo = Image.new("RGBA", (400, 90), (128, 128, 128, 255))
    pen = ImageDraw.Draw(logo)
    for x in range(0, 400, 12):
        pen.rectangle((x, 0, x + 3, 90), fill=(0, 0, 0, 255))
        pen.rectangle((x + 6, 0, x + 9, 90), fill=(255, 255, 255, 255))
    result, _bare = subject.title_art(Image.new("RGB", (960, 310), (128, 120, 128)), logo, SIZE)
    assert result.getpixel((2, 2)) == result.getpixel((303, 123)) == (128, 120, 128)


def test_a_title_with_no_free_side_is_set_smaller_rather_than_over_the_subject():
    (_box, _corner), wide = placed(hero((20, 270)), title())
    (_box, _corner), crowded = placed(hero((250, 710)), title(size=(400, 300)))
    full = subject._sized(title(size=(400, 300)), SIZE).size
    assert wide == subject._sized(title(), SIZE).size and crowded[0] < full[0]


def test_art_is_never_dimmed_to_a_black_field():
    grey = title((128, 128, 128))
    result, _bare = subject.title_art(Image.new("RGB", (960, 310), (128, 128, 128)), grey, SIZE)
    assert result.getpixel((2, 2))[0] >= 0.55 * 128


@pytest.mark.parametrize("ink, ground, darker", [((250, 240, 20), (245, 235, 10), True), ((20, 20, 24), (40, 40, 44), False)])
def test_a_title_as_light_as_its_art_gets_the_whole_picture_toned(ink, ground, darker):
    result, _bare = subject.title_art(Image.new("RGB", (960, 310), ground), title(ink), SIZE)
    grounds = {colour for _count, colour in result.getcolors(SIZE[0] * SIZE[1])} - {ink}
    # One even tone to the edges: no plate and no outline round the title, whose own colour is kept.
    assert len(grounds) == 1
    tone = Image.new("RGB", (1, 1), grounds.pop()).convert("L").getpixel((0, 0))
    own = Image.new("RGB", (1, 1), ink).convert("L").getpixel((0, 0))
    assert (tone < own) is darker and abs(tone - own) >= subject.LEGIBLE_STEP


def test_the_kept_copy_of_the_art_places_the_title_as_the_download_did():
    art = hero((560, 900), (230, 130, 10))
    stream = BytesIO()
    art.save(stream, "JPEG")
    (first, corner), _size = placed(art, title())
    (again, kept), _size = placed(Image.open(stream).convert("RGB"), title())
    assert corner == kept and first == again


def test_only_a_cut_out_counts_as_a_title():
    assert subject.trimmed(Image.new("RGBA", (40, 20), (9, 9, 9, 255))) is None
    assert subject.trimmed(Image.new("RGBA", (40, 20))) is None
    logo = Image.new("RGBA", (40, 20))
    logo.paste((9, 9, 9, 255), (5, 6, 30, 12))
    assert subject.trimmed(logo).size == (25, 6)
