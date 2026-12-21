from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from PIL import Image, ImageColor, ImageDraw

from plugins.tech_deals import tech_deals as deals
from plugins.tech_deals import render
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


@pytest.mark.parametrize("palette", [render.DAY, render.NIGHT])
def test_only_connected_white_margins_are_removed(palette):
    c = PageCanvas(palette, size=(120, 100))
    c.draw.rectangle((0, 0, 119, 99), fill=c.color("tint"))
    with c.image, Image.new("RGB", (120, 100), "white") as photo:
        d = ImageDraw.Draw(photo)
        d.ellipse((28, 18, 92, 82), fill="white", outline="navy", width=4)
        render._photo(c, {"image": "x"}, {"x": photo}, (0, 0, 120, 100))
        assert c.image.getpixel((1, 1)) == ImageColor.getrgb(c.color("tint"))
        assert c.image.getpixel((60, 50)) == (255, 255, 255)
        assert photo.getpixel((0, 0)) == (255, 255, 255)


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
