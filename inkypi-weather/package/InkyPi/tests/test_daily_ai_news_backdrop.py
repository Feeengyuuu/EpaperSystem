"""The photos behind 整点新闻's blocks of stories: to every edge, clear at the right, readable under the type."""

from PIL import Image, ImageChops
import pytest

from plugins.daily_ai_news import news_layout
from tests.test_daily_ai_news import _plugin


def _page(mode="day"):
    plugin = _plugin()
    palette = plugin._page_palette({"mode": mode})
    return news_layout.NewsPage(plugin, Image.new("RGB", (800, 480), palette["background"]), palette, "Microsoft YaHei")


def _stories(count=4, photo=None):
    stories = [{"title": f"全国新闻报道{index}", "why": "相关工作正在有序推进", "tag": "经济", "time": "07:00"} for index in range(count)]
    if photo is not None:
        stories[0]["photo"] = photo
    return stories


def _render(page, photo=None):
    page.render(title="整点新闻", lead={"title": "今日新闻", "why": "持续关注重要消息", "tag": "经济"},
                columns=[("国内", [_stories(4, photo), _stories(3)]), ("国际", [_stories(5)])], quotes={},
                meta={"date_text": "11月15日 周日", "detail": "07:47 更新"})
    return page.img


def _luminance(rgb):
    channels = [value / 255 for value in rgb[:3]]
    linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
    return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def _contrast(first, second):
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("mode", ["day", "night"])
def test_a_blocks_photo_reaches_every_edge_of_its_block_and_nothing_else(mode):
    plain, pictured = _render(_page(mode)), _render(_page(mode), Image.new("RGB", (480, 270), (20, 130, 205)))

    top = news_layout.LEAD_BOX[1] + news_layout.SECTION_HEIGHT
    height = (news_layout.MARKET_TOP - top) / 7
    foot = round(top + 4 * height)
    changed = ImageChops.difference(plain, pictured).getbbox()
    # From the page's edge to the rule between the columns, from the heading's rule to the next block's.
    assert changed[0] == 0 and changed[2] == news_layout.COLUMNS[0][1]
    assert top <= changed[1] <= top + 1 and foot - 1 <= changed[3] <= foot + 1
    # At the right, where no line reaches, it stands in the clear right up to the edges.
    paper = _page(mode).c["background"]
    clear = tuple(paper[i] + ((20, 130, 205)[i] - paper[i]) * news_layout.PHOTO_CLEAR for i in range(3))
    for point in ((398, top + 3), (398, foot - 3), (360, (top + foot) // 2 + 4)):
        assert max(abs(shown - wanted) for shown, wanted in zip(pictured.getpixel(point), clear)) <= 3


@pytest.mark.parametrize("mode", ["day", "night"])
def test_type_stays_readable_over_the_worst_picture_colour(monkeypatch, mode):
    page = _page(mode)
    drawn = []
    monkeypatch.setattr(page, "text", lambda x, middle, text, size, weight=500, fill=None, align="l": drawn.append(
        (x, middle, page.width(text, size, weight), size)) or page.width(text, size, weight))
    # A picture the colour of the letters is the worst case for reading them.
    page.column(0, 400, "国内", [_stories(11, Image.new("RGB", (480, 270), page.c["ink"]))], "")

    rows = [entry for entry in drawn if entry[1] > news_layout.LEAD_BOX[1] + news_layout.SECTION_HEIGHT]
    assert len(rows) == 44
    for x, middle, width, size in rows:
        ground = page.img.crop((int(x), int(middle - size / 2) + 1, int(x + width) + 1, int(middle + size / 2)))
        colours = {rgb for _count, rgb in ground.getcolors(ground.width * ground.height)}
        # The rule between two rows may pass under a letter's edge.
        colours.discard(tuple(page.c["rule"]))
        assert min(_contrast(page.c["ink"], colour) for colour in colours) >= 4.5


@pytest.mark.parametrize("size", [(480, 270), (240, 360), (360, 360), (90, 60)])
def test_a_photo_of_any_shape_fills_its_block_with_no_bare_ground(size):
    picture = news_layout.block_picture(Image.new("RGB", size, (200, 40, 40)), (400, 130))
    assert picture.size == (400, 130)
    assert min(picture.getchannel("R").getextrema()) > 150


def test_a_wide_photo_keeps_its_middle_where_the_lines_end():
    photo = Image.new("RGB", (480, 270), (0, 0, 0))
    photo.paste((255, 255, 255), (235, 0, 245, 270))
    picture = news_layout.block_picture(photo, (400, 130)).convert("L")
    row = [picture.getpixel((x, 60)) for x in range(300, 400)]
    assert abs(300 + row.index(max(row)) - 400 * news_layout.PHOTO_CENTRE) <= 5
