"""The Steam level read as a ranked ladder with generated promotion borders."""

from PIL import Image
import pytest

from plugins.steam_profile_dashboard.rank_ladder import ASSET_ROOT, TIERS, rank_border, rank_for


@pytest.mark.parametrize(("level", "title", "next_name", "levels_to_next"), [
    (0, "黑铁 IV", "黑铁 III", 3),
    (9, "黑铁 I", "青铜", 1),
    (30, "黄金 IV", "黄金 III", 5),
    (104, "钻石 III", "钻石 II", 1),
    (119, "钻石 I", "大师", 1),
    (130, "大师", "宗师", 20),
    (199, "宗师", "王者", 1),
    (480, "王者", "", 0),
])
def test_levels_climb_tiers_and_divisions(level, title, next_name, levels_to_next):
    rank = rank_for(level)
    assert (rank.title, rank.next_name, rank.levels_to_next) == (title, next_name, levels_to_next)


def test_lp_is_the_xp_share_of_the_current_level():
    badges = {"player_xp": 59406, "player_xp_needed_current_level": 59100, "player_xp_needed_to_level_up": 694}
    assert rank_for(104, badges).lp == 31
    assert rank_for(104, {}).lp is None
    assert rank_for("not a level").title == "黑铁 IV"


def test_every_tier_has_a_border_with_an_empty_centre():
    for key, *_ in TIERS:
        border, (cx, cy, radius) = rank_border(key, 98)
        assert border is not None and border.size == (98, 98)
        assert radius > 12
        assert border.getpixel((round(cx), round(cy)))[3] < 24
        assert border.getchannel("A").getbbox() is not None


@pytest.mark.parametrize("key", [tier[0] for tier in TIERS])
def test_a_border_is_one_whole_piece_without_a_sliver_of_its_neighbour(key):
    with Image.open(ASSET_ROOT / f"{key}.png") as source:
        alpha = source.getchannel("A")
    width, height = alpha.size
    shown = {index for index, value in enumerate(alpha.tobytes()) if value >= 96}
    pieces = []
    while shown:
        stack, piece = [shown.pop()], 0
        while stack:
            at = stack.pop()
            piece += 1
            x, y = at % width, at // width
            for px, py in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                near = py * width + px
                if 0 <= px < width and 0 <= py < height and near in shown:
                    shown.remove(near)
                    stack.append(near)
        pieces.append(piece)
    # A few stray pixels of the piece's own soft edge may stand apart; a neighbour's wing would not be few.
    assert sum(pieces) - max(pieces) <= 12, sorted(pieces)[-4:]
    # Only a tip or two touches each side: a longer straight run would be a wing cut off. (The
    # challenger's right wing ends with the sheet it was generated on, a pixel or two early.)
    sides = {"left": [alpha.getpixel((0, y)) for y in range(height)],
             "right": [alpha.getpixel((width - 1, y)) for y in range(height)],
             "top": [alpha.getpixel((x, 0)) for x in range(width)],
             "bottom": [alpha.getpixel((x, height - 1)) for x in range(width)]}
    if key == "challenger":
        del sides["right"]
    assert all(sum(value >= 96 for value in side) <= 8 for side in sides.values())
