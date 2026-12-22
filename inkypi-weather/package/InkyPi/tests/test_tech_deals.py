import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from PIL import Image, ImageColor, ImageDraw

from plugins.tech_deals import tech_deals as deals
from plugins.tech_deals import cutout, render, stage
from plugins.tech_deals.render import render_page
from utils.page_canvas import PageCanvas
from plugins.base_plugin.render_provenance import read_source_provenance

NOW = datetime(2026, 12, 21, 22, tzinfo=timezone.utc)
XML = """<rss version="2.0"><channel><title>Sale</title>
<item><title>Open Box: 16GB DDR5 Laptop $1,099.99 + Free S&amp;H</title>
<link>https://slickdeals.net/f/21122-laptop</link>
<description><![CDATA[<img src="https://static.slickdealscdn.com/a.thumb">Thumb Score: +23 Best Buy]]></description>
<pubDate>Mon, 21 Dec 2026 18:43:11 +0000</pubDate></item>
<item><title>Carry Sleeve for Laptop $25</title></item>
<item><title>32" OLED Monitor $75 off $850</title></item>
<item><title>Buy one, get one free T-shirt $5</title></item></channel></rss>"""


def test_rss_filter_and_currency():
    a = deals.parse_feed(XML.encode(), "Slickdeals")["items"][0]
    assert a["price"] == "$1,099.99" and "开箱" in a["conditions"] and "包邮" in a["conditions"]
    assert a["store"] == "Best Buy" and a["image"].endswith(".thumb")
    assert a["score"] == 23
    assert deals.price("Monitor $75 off") == ""
    assert deals.price("Monitor for $300 + $10 shipping") == "$300"
    assert deals.price("ASUS OLED Monitor $50 coupon for $449") == "$449"
    assert deals.price("Dell Laptop $100 rebate $600") == "$600"
    assert deals.price("Tablet $25 / month") == ""
    assert deals.price("Apple iPad $299.99, $6 shipping") == "$299.99"
    assert not deals.classify("Laptop Backpack for 15 inch Laptop")
    assert not deals.classify("Electronics gift card $20")
    with pytest.raises(ValueError):
        deals.parse_feed(b"<html>Sign in</html>", "Slickdeals")


@pytest.mark.parametrize("url", ["http://d.dlnws.com/x","https://slickdealscdn.com.evil.test/x",
                                 "https://localhost/x","https://user@d.dlnws.com/x",[],None])
def test_image_allowlist(url):
    assert deals.safe_image(url) is None


def test_watch_terms_keep_unrelated_slots_but_no_duplicate_or_expired():
    base = deals.parse_feed(XML.encode(), "Slickdeals")["items"][0]
    card = {**base, "title": "Canon Camera", "score": 0}
    expired = {**card, "title": "Expired", "expires": NOW.timestamp() - 40}
    assert [x["title"] for x in deals.choose([base, base, expired, card], "usb，CANON", NOW)] == [
        "Canon Camera", base["title"]]


@pytest.mark.parametrize("size", [0, 1, 3, 9])
@pytest.mark.parametrize("mode", ["day", "night"])
def test_render_no_pictures(size, mode):
    item = deals.parse_feed(XML.encode(), "Slickdeals")["items"][0]
    with render_page([item] * size, {}, NOW, {"themeMode": mode}, {}) as image:
        assert image.size == (800, 480) and image.mode == "RGB"


def test_the_leads_source_stands_clear_of_its_category_pill(monkeypatch):
    item = deals.parse_feed(XML.encode(), "Slickdeals")["items"][0]
    ends, starts = [], []
    pill, text = PageCanvas.pill, PageCanvas.text

    def record_pill(self, xy, value, *args, **kwargs):
        width = pill(self, xy, value, *args, **kwargs)
        ends.append((value, xy[0] + width))
        return width

    def record_text(self, xy, value, *args, **kwargs):
        starts.append((value, xy[0]))
        return text(self, xy, value, *args, **kwargs)

    monkeypatch.setattr(PageCanvas, "pill", record_pill)
    monkeypatch.setattr(PageCanvas, "text", record_text)
    render_page([item], {}, NOW, {"themeMode": "day"}, {}).close()

    end = next(edge for value, edge in ends if value.startswith("精选"))
    start = next(x for value, x in starts if value.startswith("Slickdeals  /"))
    assert start - end >= 6


@pytest.mark.parametrize("title, name, specs", [
    ('Apple MacBook Air Laptop + M5 Chip (2026): 13.6", 16GB RAM, 512GB SSD',
     "Apple MacBook Air M5", "2026 款 · 13.6 英寸 · 16GB 内存 · 512GB SSD"),
    ('8" Legion Go S Handheld Gaming System: Z1 Extreme, 32GB RAM, 1TB SSD',
     "Legion Go S 掌机", "8 英寸 · Z1 Extreme · 32GB 内存 · 1TB SSD"),
    ('Sceptre 100Hz 1ms 27" Gaming Monitor', "Sceptre 电竞显示器", "27 英寸 · 100Hz · 1ms"),
    ('Anker Prime 26,250mAh 300W Power Bank', 'Anker Prime 充电宝', '26,250mAh · 300W'),
    ('Logitech Brio 101 1080p Webcam', 'Logitech Brio 101', '1080p 摄像头'),
    ('Xbox Series X: 1TB SSD', 'Xbox Series X', '1TB SSD'),
    ('Anker Soundcore 2 Bluetooth Speaker', 'Anker Soundcore 2', '蓝牙音箱'),
    ('FUJIFILM Instax Mini Evo Cinema Hybrid Instant Camera + Film Starter Pack',
     'FUJIFILM Instax Mini Evo Cinema', '混合拍立得 · 胶片套装'),
])
def test_brand_model_and_full_specs_have_separate_lines(title, name, specs):
    assert render._product(title) == (name, specs)


@pytest.mark.parametrize("price, printed", [("$1599", "$1,599"), ("$1,099.99", "$1,099.99"), ("$18.00", "$18.00")])
def test_prices_keep_cents_and_fit_the_column_without_clipping(price, printed, monkeypatch):
    c = PageCanvas(render.DAY)
    labels = []
    monkeypatch.setattr(c, "text", lambda xy, text, size, color, *, anchor, width: labels.append(c.fit(text, size, width)))
    with c.image:
        render._price(c, price, (350, 80))
        render._price(c, price, (720, 80), featured=True)
    assert labels == [printed, printed]


def _shot(size=160):
    return Image.new("RGB", (size, size), "white")


def test_a_white_product_keeps_its_body_on_white():
    with _shot() as photo:
        d = ImageDraw.Draw(photo)
        # A lit white body: pure paper outside, a hair of grey inside, no outline.
        d.ellipse((30, 20, 130, 140), fill=(247, 247, 248))
        d.ellipse((60, 40, 80, 60), fill=(30, 30, 34))
        art = cutout.cut_product(photo)
    assert abs(art.width - 101) <= 2 and abs(art.height - 121) <= 2
    alpha = art.getchannel("A")
    assert alpha.getpixel((0, 0)) == 0
    assert min(alpha.crop((25, 15, 75, 105)).get_flattened_data()) == 255


def test_the_opening_of_a_headband_is_ground_and_a_lit_panel_is_not():
    with _shot() as photo:
        d = ImageDraw.Draw(photo)
        d.ellipse((20, 20, 140, 140), fill=(40, 40, 44))
        d.ellipse((50, 50, 90, 90), fill="white")
        for x in range(100, 126):
            d.line((x, 70, x, 95), fill=(251 + x % 3, 252, 250 + x % 4))
        art = cutout.cut_product(photo)
    alpha = art.getchannel("A")
    assert alpha.getpixel((50, 50)) == 0
    assert alpha.getpixel((93, 62)) == 255


def test_a_neckbands_wide_opening_is_ground_and_a_white_screen_is_not():
    with _shot() as photo:
        d = ImageDraw.Draw(photo)
        d.ellipse((10, 20, 149, 139), fill=(20, 20, 22))
        d.ellipse((35, 35, 124, 114), fill="white")      # four tenths of the shape is its opening
        art = cutout.cut_product(photo)
    assert art.getchannel("A").getpixel((art.width//2, art.height//2)) == 0
    with _shot() as photo:
        d = ImageDraw.Draw(photo)
        d.rectangle((10, 30, 149, 129), fill=(20, 20, 22))
        d.rectangle((18, 38, 141, 121), fill="white")
        art = cutout.cut_product(photo)
    assert art.getchannel("A").getpixel((art.width//2, art.height//2)) == 255


def test_noise_round_a_dark_product_leaves_no_white_fringe():
    with _shot() as photo:
        d = ImageDraw.Draw(photo)
        d.rectangle((40, 40, 119, 119), fill=(20, 20, 22))
        for i in range(36, 124, 3):     # the flicker JPEG leaves beside a hard edge
            for x, y in ((i, 37), (i, 122), (37, i), (122, i)):
                photo.putpixel((x, y), (238, 239, 240))
        d.line((120, 80, 150, 80), fill=(20, 20, 22), width=1)      # a cable one pixel thin
        art = cutout.cut_product(photo)
    assert art.height == 80 and art.width > 105
    assert max(p[0] for p in art.crop((0, 0, 80, 80)).get_flattened_data() if p[3] > 128) < 60


def test_scenes_and_covers_lose_only_their_margins():
    with _shot() as photo:
        ImageDraw.Draw(photo).rectangle((40, 0, 119, 159), fill=(20, 90, 60))
        assert cutout.without_margins(photo).size == (80, 160)
    with Image.new("RGB", (120, 90), (20, 90, 60)) as scene:
        assert cutout.cut_product(scene) is None
        assert cutout.without_margins(scene).size == (120, 90)
    with _shot() as blank:
        assert cutout.cut_product(blank) is None
        assert cutout.without_margins(blank).size == (160, 160)


def test_only_dark_products_are_raised_at_night():
    with Image.new("RGBA", (40, 40), (10, 10, 12, 255)) as dark, Image.new("RGBA", (40, 40), (230, 230, 232, 255)) as light:
        assert min(cutout.raised_darks(dark).getpixel((5, 5))[:3]) >= 45
        assert cutout.raised_darks(light).getpixel((5, 5)) == (230, 230, 232, 255)


@pytest.mark.parametrize("night", [True, False])
def test_the_stage_fills_its_band_and_mirrors_inside_it(night):
    with Image.new("RGB", (800, 200), (1, 2, 3)) as page, Image.new("RGBA", (60, 90), (200, 30, 30, 255)) as art:
        foot = stage.draw_stage(page, 46, 165, night)
        before = page.copy()
        stage.stand(page, art, (8, 51, 164, foot))
        for x in (0, 86, 799):
            assert page.getpixel((x, 45)) == (1, 2, 3) == page.getpixel((x, 165))
            assert before.getpixel((x, 46)) != (1, 2, 3) != before.getpixel((x, 164))
        assert page.getpixel((86, foot - 1)) == (200, 30, 30)
        assert page.getpixel((86, foot + 2)) != before.getpixel((86, foot + 2))


def test_a_long_title_never_breaks_inside_a_chinese_word():
    c = PageCanvas(render.DAY, size=(640, 80))
    drawn = []
    c.text = lambda xy, text, *args, **kwargs: drawn.append(text) or 0
    with c.image:
        for width in range(330, 440, 7):
            drawn.clear()
            render._title(c, "Bose QuietComfort Ultra 2nd Gen Bluetooth Headphones (Black)", 0, 40, width, featured=True)
            assert any("蓝牙耳机" in line for line in drawn), (width, drawn)


def test_who_may_buy_is_a_condition_not_the_model():
    title = "Select Micro Center Stores: Apple Mac Studio Desktop: M5 Max, 36GB RAM, 512GB SSD $1800"
    assert render._product(title)[0].startswith("Apple Mac Studio")
    assert "限门店" in [name for name, words in deals.CONDITIONS if re.search(words, title, re.I)]


def test_alpha_and_full_bleed_photos_survive():
    c = PageCanvas(render.NIGHT, size=(100, 100))
    with c.image, Image.new("RGBA", (100, 100), (255, 255, 255, 0)) as photo:
        d = ImageDraw.Draw(photo)
        d.ellipse((20, 20, 80, 80), fill="white")
        render._photo(c, {"image": "x"}, {"x": photo}, (0, 0, 100, 100))
        assert c.image.getpixel((5, 5)) == (0, 0, 0)
        assert c.image.getpixel((50, 50)) == (255, 255, 255)
        d.rectangle((0, 0, 99, 99), fill="green")
        render._photo(c, {"image": "x"}, {"x": photo}, (0, 0, 100, 100))
        assert c.image.getpixel((8, 8)) == (0, 128, 0)


@pytest.mark.parametrize("palette", [render.DAY, render.NIGHT])
@pytest.mark.parametrize("store", ["", "B&H", "Walmart", "Newegg"])
def test_seller_wordmarks_lie_directly_on_the_page(store, palette):
    c = PageCanvas(palette, size=(80, 32))
    c.draw.rectangle((0, 0, 79, 31), fill=c.color("tint"))
    with c.image:
        render._merchant(c, 40, 16, {"source": "Slickdeals", "store": store}, 74, 25)
        paper = ImageColor.getrgb(c.color("tint"))
        if not store:
            # The former navy badge extended above and below the Slickdeals lettering.
            assert c.image.getpixel((40, 7)) == paper
            assert c.image.getpixel((40, 25)) == paper
        if store == "Newegg":
            assert c.image.getpixel((17, 5)) == paper
        pixels = list(c.image.get_flattened_data())
        assert sum(p != paper for p in pixels) > 100
        if store == "B&H":
            assert (0, 0, 0) not in pixels
            assert any(r > 150 and g < 80 and b < 60 for r, g, b in pixels)


def test_cached_redraw_replays_sources_without_downloading(monkeypatch, tmp_path):
    monkeypatch.setenv("INKYPI_CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(deals, "datetime", SimpleNamespace(now=lambda tz: NOW.astimezone(tz)))
    requests = []

    def fake_fetch(source, context):
        requests.append(source)
        data = deals.parse_feed(XML.encode(), source)
        for row in data["items"]:
            row["image"] = None
        return data

    monkeypatch.setattr(deals, "fetch", fake_fetch)
    plugin = deals.TechDeals({"id": "tech_deals"})
    monkeypatch.setattr(plugin, "get_dimensions", lambda _: (800, 480))
    with plugin.generate_image({"_inkypi_theme": {"mode": "day"}}, None) as day:
        assert read_source_provenance(day) == "live"
        with plugin.render_cached_display({}, None, resolved_theme_context={"mode": "night"}) as night:
            assert read_source_provenance(night) == "fresh_cache"
            assert day.tobytes() != night.tobytes()
    assert requests == list(deals.FEEDS)
