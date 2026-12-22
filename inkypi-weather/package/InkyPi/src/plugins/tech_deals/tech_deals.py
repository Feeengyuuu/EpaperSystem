"""RSS price snapshots for electronics. Filter the post before extracting its advertised price."""
from __future__ import annotations

import calendar
import html
import re
from datetime import datetime
from io import BytesIO
from math import isfinite
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import feedparser
from bs4 import BeautifulSoup
from PIL import Image

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import Source, SourceBook, combined_provenance, parse_utc
from runtime.long_task_executor import task_context_or_default
from utils.app_utils import coerce_bool
from utils.cache_manager import CacheBudget
from utils.http_client import get_http_client
from utils.remote_thumbnails import load_thumbnails

PACIFIC = ZoneInfo("America/Los_Angeles")
FEEDS = {
    "Slickdeals": "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1",
    "DealNews": "https://www.dealnews.com/?rss=1&sort=time",
}
UA = "EpaperSystem/1.0 (personal display RSS reader)"
BUDGET = CacheBudget(3 * 86400, 6, 1024 * 1024)
CATEGORIES = [
    ("游戏", r"playstation|nintendo switch|xbox|rog ally|legion go|steam deck|handheld gaming|gamepad"),
    ("电脑", r"macbook|mac mini|imac|chromebook|laptop|notebook pc|thinkpad|mini pc|desktop pc|gaming pc|ideapad"),
    ("显示", r"monitor|oled|qled|smart tv|4k tv|projector|digital (picture|photo) frame"),
    ("硬件", r"ssd|nvme|hdd|hard drive|nas|ram kit|ddr[45]|sodimm|ryzen|rtx|radeon|geforce|motherboard|gpu|cpu|core i[579]"),
    ("移动", r"iphone|ipad|kindle|pixel \d+|galaxy (z|tab|[sa]\d+)|smartphone|tablet|smartwatch|apple watch|garmin"),
    ("创客", r"3d printer|raspberry pi|bambu (lab|[pax]\d)|arduino|(pla|petg|abs)[ +\-]+filament|esp32"),
    ("影音", r"headphones?|headset|earbuds?|airpods?|soundbar|speakers?|microphone|camera|dash cam|webcam|instax|gopro|mirrorless"),
    ("网络", r"router|mesh wi-?fi|ethernet switch|modem|access point|wi-?fi [67]"),
    ("外设", r"keyboard|mouse|power bank|usb-c|thunderbolt|docking station|magsafe|gan charger|wireless charger|microsd(xc)?"),
]
PATTERNS = [(name, re.compile(r"\b(?:" + words + r")\b", re.I)) for name, words in CATEGORIES]
IGNORE = re.compile(r"\b(backpack|sleeve|screen protectors?|cases?|cover|gift card|t-shirt|mount|stand|"
                    r"refill|sweepstakes|laptop bag|credit card|trade[- ]in|monthly payment|per month)\b", re.I)
STORES = (("Amazon", "amazon"), ("Best Buy", r"best ?buy"), ("B&H", r"b&h|bhphoto"),
          ("Walmart", "walmart"), ("Costco", "costco"), ("Newegg", "newegg"), ("eBay", "ebay"),
          ("Target", r"target\.com"), ("Adorama", "adorama"), ("Dell", r"dell\.com"), ("Micro Center", "microcenter"))
MONEY = re.compile(r"\$\d+(?:,\d{3})*(?:\.\d{1,2})?(?!\d|[.,]\d)")
CONDITIONS = (("开箱", r"open[- ]box"), ("翻新", r"refurb|renewed"), ("起价", r"from \$|starting at"),
              ("限门店", r"select (?:[\w&']+ ){0,3}stores|in.store only"), ("限账号", r"select accounts"),
              ("需会员", r"members? only|^\w+ members:|prime members?|membership required"),
              ("需用券", r"coupon|promo code|w/ code"), ("自提", r"pickup|pick.up"),
              ("包邮", r"free (?:s&h|shipping|delivery)"))


def safe_image(url):
    if not isinstance(url, str):
        return None
    try:
        u = urlsplit(url)
        if u.scheme == "https" and u.netloc.lower() in ("static.slickdealscdn.com", "d.dlnws.com"):
            return url
    except ValueError:
        pass
    return None


def classify(title):
    if IGNORE.search(title):
        return ""
    return next((name for name, rx in PATTERNS if rx.search(title)), "")


def price(title):
    """Do not display a saving, minimum purchase or a shipping charge as the item price."""
    for match in MONEY.finditer(title):
        if re.match(r"\s*(off\b|discount|credit|savings|gift|cash\s*back|coupon|rebate|shipping|s&h|"
                    r"/\s*(mo|month|yr|year|wk|week)\b|per month)", title[match.end():], re.I):
            continue
        prefix = title[:match.start()].rstrip()
        if re.search(r"(?:orders? (?:of|over)|save|was|spend|regularly|shipping)$", prefix, re.I):
            continue
        if re.search(r"(?:coupon|rebate)$", prefix, re.I) and not re.search(
                r"\$[\d.,]+\s+(coupon|rebate)$", prefix, re.I):
            continue
        return match.group()
    return ""


def _item(entry, source):
    title = " ".join(html.unescape(entry.get("title", "")).split())[:230]
    category = classify(title)
    offer = price(title)
    if not category or not offer or not entry.get("published_parsed"):
        return None
    encoded = (entry.get("content") or [{}])[0].get("value", "")
    body = BeautifulSoup((encoded or entry.get("summary", ""))[:12000], "html.parser")
    image = safe_image((entry.get("media_content") or [{}])[0].get("url"))
    if not image and (tag := body.find("img")):
        image = safe_image(tag.get("src"))
    detail = html.unescape(body.get_text(" ", strip=True))[:1200] + " " + entry.get("summary", "")[:350]
    store = entry.get("dealnews_retailer") or next(
        (store for store, pattern in STORES if re.search(pattern, detail, re.I)), "")
    votes = re.search(r"Thumb Score:\s*\+?(\d+)", detail)
    expires = parse_utc(entry.get("dealnews_expires"))
    clean = re.sub(r"^(?:open[- ]box|select accounts|refurbished):\s*", "", title, flags=re.I)
    clean = re.sub(r"\s+(?:for|from|only|starting at)$", "", clean.rsplit(offer, 1)[0].strip(), flags=re.I)
    clean = re.sub(r"\s+\$[\d,.]+\s+(?:coupon|rebate|off|discount)$", "", clean, flags=re.I)
    clean = re.sub(r"\s+w/\s+", " + ", clean).strip(" :,-")
    if not clean:
        return None
    flags = [label for label, pattern in CONDITIONS if re.search(pattern, title, re.I)]
    if re.search(r"\brebate\b", title, re.I):
        flags.append("返现")
    return {"title": clean, "category": category, "price": offer, "store": store[:30], "source": source,
            "image": image, "published": calendar.timegm(entry.published_parsed), "conditions": flags,
            "expires": expires.timestamp() if expires else None, "score": int(votes.group(1)[:6]) if votes else 0}


def parse_feed(content, source):
    # Use a byte stream, never let feedparser interpret a failed provider body as a URL or file path.
    feed = feedparser.parse(BytesIO(content))
    if not feed.entries:
        raise ValueError("Empty or invalid RSS response")
    return {"items": [item for entry in feed.entries[:80] if (item := _item(entry, source))]}


def _valid(data):
    rows = data.get("items") if isinstance(data, dict) else None
    return isinstance(rows, list) and len(rows) <= 80 and all(
        isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("title", "store", "price", "category", "source"))
        and r["source"] in FEEDS and MONEY.fullmatch(r["price"]) and type(r.get("score")) is int
        and type(r.get("published")) is int and 0 < r["published"] < 10**10
        and (r.get("expires") is None or (type(r["expires"]) in (int, float) and isfinite(r["expires"])))
        and isinstance(r.get("conditions"), list) and all(isinstance(x, str) for x in r["conditions"])
        and (r.get("image") is None or safe_image(r["image"])) for r in rows)


def choose(rows, watch, now):
    terms = [s.strip().casefold() for s in re.split("[,，]", str(watch or "")[:160]) if s.strip()]
    def score(item):
        wanted = any(term in item["title"].casefold() for term in terms)
        return wanted, min(item["score"], 100), item["published"]

    seen = set()
    picked = []
    for item in sorted(rows, key=score, reverse=True):
        key = re.sub(r"\W+", "", item["title"].casefold())
        if key in seen or not -300 <= now.timestamp()-item["published"] <= 48*3600:
            continue
        if item.get("expires") and item["expires"] <= now.timestamp():
            continue
        seen.add(key)
        picked.append(item)
    return picked


def fetch(name, context):
    response = get_http_client().request_bytes("GET", FEEDS[name], headers={"User-Agent": UA},
                                               context=context, timeout=(3, 8), max_bytes=640*1024)
    return parse_feed(response.data, name)


class TechDeals(BasePlugin):
    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        from .render import render_page

        settings = dict(settings or {})
        settings["_inkypi_theme"] = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        offline = any(coerce_bool(settings.get(k)) for k in
                      ("_theme_render_only", "_cached_render_only", "cached_render_only"))
        context = task_context_or_default(timeout_seconds=45)
        root = self.cache_dir(leaf="cache", create=not offline)
        book = SourceBook(root / "sources", BUDGET, schema=1, reserve_seconds=5)
        now = datetime.now(PACIFIC)
        results = {}
        for name in FEEDS:
            spec = Source(name.lower(), {"feed": name}, lambda ctx, n=name: fetch(n, ctx),
                          1800, 6*3600, validate=_valid, timeout_seconds=10)
            results[name] = book.load(spec, now, allow_network=not offline, context=context)
        if not offline:
            book.log_summary("tech_deals", context)
        rows = choose([row for res in results.values() for row in res["data"].get("items", [])],
                      settings.get("watchTerms"), now)
        pictures = load_thumbnails([r.get("image") for r in rows[:9]], root / "products", http=get_http_client(),
                                   context=context, cached_only=offline, safe_url=safe_image, user_agent=UA,
                                   size=(300, 300), keep_alpha=True, render_reserve_seconds=3)
        try:
            image = render_page(rows, pictures, now, settings, results)
        finally:
            for picture in pictures.values():
                picture.close()
        context.raise_if_cancelled()
        size = tuple(self.get_dimensions(device_config))
        if image.size != size:
            with image:
                image = image.resize(size, Image.Resampling.LANCZOS)
        return attach_source_provenance(image, combined_provenance(results.values()), detail="tech_deals",
                                        transient_network_failure=book.transient_network_failure)
