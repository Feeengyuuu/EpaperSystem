from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import logging
import math
import os
import random
import re
import tempfile
import time
from contextlib import ExitStack
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps, ImageStat

from plugins.base_plugin import cover_gallery
from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.presentation import (
    PresentationMode,
    PresentationPreparation,
    get_presentation_instance_uuid,
)
from plugins.base_plugin.render_provenance import SourceProvenance, attach_source_provenance
from plugins.base_plugin.theme_presentation import apply_media_theme_chrome
from plugins.base_plugin.parallel_image_stage import prepare_local_bank_images
from plugins.context_cache import write_context
from plugins.magazine_covers import cover_info
from plugins.magazine_covers.text_page import looks_like_text_page
from plugins.magazine_covers.historical_catalog import (
    CATALOG_TARGET_ITEMS,
    CATEGORY_TARGET_ITEMS,
    FEATURED_TARGET_ITEMS,
    HISTORICAL_CATEGORIES,
    SUPPORTED_SOURCES,
    MagazineHistoricalCatalog,
)
from plugins.magazine_covers.presentation_bank import (
    READY_TARGET,
    REFILL_THRESHOLD,
    MagazinePresentationBank,
    instance_profile_fingerprint,
    read_bounded_json_object,
    settings_fingerprint,
    settings_key,
)
from runtime.long_task_executor import current_task_context
from runtime.refresh_contracts import TaskCancelled, TaskContext
from security.ssrf import get_ssrf_policy
from utils.app_utils import get_base_ui_font
from utils.http_client import DeadlineRetry, get_http_client
from utils.safe_image import ImageLimits, safe_open_image

logger = logging.getLogger(__name__)

PLUGIN_ID = "magazine_covers"
REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; InkyPi MagazineCovers/1.0; "
        "+https://github.com/fatihak/InkyPi/)"
    )
}

# Shops whose collections publish a product feed naming each issue (magazine, headline, date, price).
SHOP_FEED_HOSTS = {"magazineshop.us"}
SHOP_FEED_PAGES = 4
# A feed page read for one refresh serves that refresh's other covers, then is read afresh.
SHOP_FEED_MEMO_SECONDS = 30 * 60
SHOP_FACT_KEYS = ("publication", "issue", "issue_date", "year", "price")
_SHOP_ISSUE_CODE = re.compile(r"^(\d{2})(\d{2})(\d{2})$")


def _shop_file_key(url):
    """A shop image's file name, the same on its CDN and in its product feed."""
    path = urlparse(str(url or "")).path
    return path.rsplit("/", 1)[-1].lower() if path else ""


def _shop_product_facts(product):
    vendor = str(product.get("vendor") or "").strip()
    title = " ".join(str(product.get("title") or "").split())
    headline = title
    if vendor and headline.lower().startswith(vendor.lower()):
        headline = headline[len(vendor):].lstrip(" -:|").strip() or title
    # A date code leading the headline ("26.10.10 Edition:", "02.02.26:") says what the issue date says.
    headline = re.sub(r"^\d{1,2}[./]\d{1,2}[./]\d{2,4}(?:\s+Edition)?\s*[:\-]\s*", "", headline, flags=re.IGNORECASE)
    issue_date = ""
    code = _SHOP_ISSUE_CODE.match(str(product.get("product_type") or "").strip())
    if code:
        year, month, day = (int(part) for part in code.groups())
        if 1 <= month <= 12 and 1 <= day <= 31:
            issue_date = f"{2000 + year:04d}-{month:02d}-{day:02d}"
    if not issue_date:
        issue_date = str(product.get("published_at") or "")[:10]
    variants = product.get("variants") or [{}]
    price = str((variants[0] or {}).get("price") or "").strip() if isinstance(variants, list) else ""
    facts = {"issue": headline[:512], "issue_date": issue_date if re.match(r"^\d{4}-\d{2}-\d{2}$", issue_date) else ""}
    if vendor:
        facts["publication"] = vendor[:200]
    if facts["issue_date"]:
        facts["year"] = int(facts["issue_date"][:4])
    if re.match(r"^\d{1,4}(?:\.\d{2})?$", price):
        facts["price"] = f"${price}"
    return facts


def _magazineshop_pages(label, slug, first_page, last_page):
    lines = []
    for page in range(first_page, last_page + 1):
        name = label if page == 1 else f"{label} Page {page}"
        if page == 1:
            url = f"https://magazineshop.us/collections/{slug}"
        else:
            url = f"https://magazineshop.us/collections/{slug}?page={page}"
        lines.append(f"{name}|{url}")
    return "\n".join(lines)


CORE_DEFAULT_SOURCES = """TIME|https://magazineshop.us/collections/time
Rolling Stone|https://magazineshop.us/collections/rolling-stone
Billboard|https://magazineshop.us/collections/billboard
Vanity Fair|https://www.vanityfair.com/magazine
The Atlantic|https://www.theatlantic.com/magazine/
Variety|https://magazineshop.us/collections/variety
The Hollywood Reporter|https://magazineshop.us/collections/the-hollywood-reporter
Us Weekly|https://magazineshop.us/collections/us-weekly
Sports Illustrated|https://magazineshop.us/collections/sports-illustrated
Robb Report|https://magazineshop.us/collections/robb-report
Reader's Digest|https://magazineshop.us/collections/readers-digest
Taste of Home|https://magazineshop.us/collections/taste-of-home
TV Guide|https://magazineshop.us/collections/tv-guide-tv"""

ADDITIONAL_DEFAULT_SOURCES = """Newest Releases|https://magazineshop.us/collections/new-releases
Newest Releases Page 2|https://magazineshop.us/collections/new-releases?page=2
Newest Releases Page 3|https://magazineshop.us/collections/new-releases?page=3
Best Sellers|https://magazineshop.us/collections/best-sellers
Digital Magazines|https://magazineshop.us/collections/digital-magazines
Digital Magazines Page 2|https://magazineshop.us/collections/digital-magazines?page=2
People Magazine|https://magazineshop.us/collections/people-magazine
People Special Editions|https://magazineshop.us/collections/people-special-editions
Newsweek|https://magazineshop.us/collections/newsweek
Men's Journal|https://magazineshop.us/collections/mens-journal
Athlon Sports|https://magazineshop.us/collections/athlon-sports
Surfer|https://magazineshop.us/collections/surfer
Powder|https://magazineshop.us/collections/powder-magazine
First for Women|https://magazineshop.us/collections/first-for-women-magazine
Woman's World Specials|https://magazineshop.us/collections/womans-world-special
Health Food & Wellness|https://magazineshop.us/collections/health-food-and-wellness
Entertainment & Celebrity|https://magazineshop.us/collections/entertainment
Food & Recipes|https://magazineshop.us/collections/food-and-recipes
Football|https://magazineshop.us/collections/football
Politics|https://magazineshop.us/collections/politics"""

LEGACY_PRE_ART_DEFAULT_SOURCES = f"{CORE_DEFAULT_SOURCES}\n{ADDITIONAL_DEFAULT_SOURCES}"

FRESH_COLLECTION_SOURCES = "\n".join([
    _magazineshop_pages("Newest Releases", "new-releases", 4, 20),
    _magazineshop_pages("All In Stock", "all-in-stock-products", 1, 20),
    _magazineshop_pages("All Magazines", "all", 1, 20),
    _magazineshop_pages("Best Sellers", "best-sellers", 2, 10),
    _magazineshop_pages("Digital Magazines", "digital-magazines", 3, 10),
])

EXPANDED_CATEGORY_SOURCES = """Archie Comics|https://magazineshop.us/collections/archie-comics
DC Comics|https://magazineshop.us/collections/dc-comics
Celebrate with Woman's World|https://magazineshop.us/collections/celebrate-with-womans-world
Closer Weekly|https://magazineshop.us/collections/closer-weekly-1
Harvard Health|https://magazineshop.us/collections/harvard-health
Hoffman Media|https://magazineshop.us/collections/hoffman
Penny Press|https://magazineshop.us/collections/penny-press
Sur La Table|https://magazineshop.us/collections/sur-la-table
VegNews|https://magazineshop.us/collections/vegnews
Woman's World|https://magazineshop.us/collections/womans-world-magazine
Coloring Books|https://magazineshop.us/collections/coloring-books
Fitness and Active Living|https://magazineshop.us/collections/fitness-and-active-living
Gift Guide|https://magazineshop.us/collections/gift-guide
Men's Interest|https://magazineshop.us/collections/mens-interest
Music|https://magazineshop.us/collections/music
Special Interest|https://magazineshop.us/collections/special-interest
Taylor Swift|https://magazineshop.us/collections/taylor-swift
Women's Interest|https://magazineshop.us/collections/womens-interest"""

PRE_ART_DEFAULT_SOURCES = (
    f"{LEGACY_PRE_ART_DEFAULT_SOURCES}\n"
    f"{FRESH_COLLECTION_SOURCES}\n"
    f"{EXPANDED_CATEGORY_SOURCES}"
)

ART_DEFAULT_SOURCES = """Art in America|https://magazineshop.us/collections/art-in-america
Artforum|https://magazineshop.us/collections/artforum
Aspire Design and Home|https://magazineshop.us/collections/aspire-design-and-home
Decorator|https://magazineshop.us/collections/decorator
Home Design|https://magazineshop.us/collections/home-design"""

LEGACY_PRE_MATURE_DEFAULT_SOURCES = f"{LEGACY_PRE_ART_DEFAULT_SOURCES}\n{ART_DEFAULT_SOURCES}"
PRE_MATURE_DEFAULT_SOURCES = f"{PRE_ART_DEFAULT_SOURCES}\n{ART_DEFAULT_SOURCES}"

LEGACY_MATURE_DEFAULT_SOURCES = """Playboy|https://magazineshop.us/collections/playboy"""
LEGACY_DEFAULT_SOURCES = f"{LEGACY_PRE_MATURE_DEFAULT_SOURCES}\n{LEGACY_MATURE_DEFAULT_SOURCES}"

MATURE_DEFAULT_SOURCES = """Playboy|https://magazineshop.us/collections/playboy
Playboy Page 2|https://magazineshop.us/collections/playboy?page=2
Playboy Magazine|https://www.playboy.com/magazine
Penthouse Magazine|https://penthousemagazine.com/
Hustler Magazine|https://hustlermagazine.com/
Maxim|https://www.maxim.com/"""

DEFAULT_SOURCES = f"{PRE_MATURE_DEFAULT_SOURCES}\n{MATURE_DEFAULT_SOURCES}"

ROTATION_STATE_VERSION = "magazine-covers-rotation-v1"
COVER_CACHE_VERSION = "magazine-covers-cache-v2-title-crop"
IMAGE_CACHE_TTL = timedelta(hours=20)
COVER_CACHE_FILE_RETENTION = timedelta(days=7)
DAILY_LIBRARY_REFRESH_INTERVAL = timedelta(hours=6)
LEGACY_DAILY_LIBRARY_REFRESH_HOURS = 12
RANDOM_COVER_POOL_TTL = timedelta(days=7)
MAX_PI_SAFE_SOURCE_PIXELS = 900_000
DOWNLOAD_CHUNK_SIZE = 8192
RESAMPLING_FILTER = getattr(Image, "Resampling", Image).BICUBIC
DEFAULT_FIT_MODE = "triptych"
TRIPTYCH_COVER_COUNT = 3
# The gallery page's accent: the issue-date chips (the red of the old "最新" tag).
GALLERY_ACCENT = (205, 38, 46)
# A cover's label has two fact lines: its headline beside the collection's logo, then who
# published it, its category and whether it is in the public domain.
LABEL_FACT_ROWS = 2
DATA_PROVIDER_ATTEMPT_LIMIT = 6
DATA_HYDRATION_TIME_LIMIT_SECONDS = 75
COVER_FETCH_RESERVE_SECONDS = 20.0
HISTORICAL_FALLBACK_RESERVE_SECONDS = 6.0
HISTORICAL_CATALOG_REFRESH_HOURS = 24
LATEST_COVER_REFRESH_HOURS = 6
DEFAULT_SELECTION_HOLD_HOURS = 3
DEFAULT_HISTORICAL_PERCENT = 80
# Archives whose pictures no longer load: their catalog entries would only use up download attempts.
UNREACHABLE_ARCHIVES = frozenset({"gallica"})
HISTORICAL_CATALOG_PAGE_SIZE = 40
# Each group is to hold one featured issue. They are about one in nine of the catalogue and stand
# at the front of the library scan, so the bank is topped up with them apart from that scan.
FEATURED_UNSEEN_TARGET = 4
FEATURED_FETCH_LIMIT = 3
MAX_PROVIDER_REDIRECTS = 4
MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_IMAGE_BYTES = 16 * 1024 * 1024
# An oversized download is opened for downsampling within the bounds its header was checked against.
DOWNSAMPLE_SOURCE_LIMITS = ImageLimits(
    max_bytes=MAX_IMAGE_BYTES,
    max_width=8192,
    max_height=8192,
    max_pixels=32_000_000,
)
# Folder under the plugin's cache for a download while it is being decoded.
DOWNLOAD_SCRATCH_DIR = "downloads"

_PERSISTENT_WRITES_ENABLED = ContextVar(
    "magazine_covers_persistent_writes_enabled",
    default=True,
)

_SOURCE_HOST_ALLOWLISTS = {
    "archive.org": ("archive.org", "us.archive.org"),
    "wikimedia.org": ("wikimedia.org",),
    "loc.gov": ("loc.gov",),
    "bnf.fr": ("bnf.fr",),
    "magazineshop.us": ("magazineshop.us", "cdn.shopify.com", "shopifycdn.net"),
    "vanityfair.com": ("vanityfair.com", "condenast.com", "condenastdigital.com"),
    "theatlantic.com": ("theatlantic.com",),
    "playboy.com": ("playboy.com", "plbygroup.com"),
    "penthousemagazine.com": ("penthousemagazine.com",),
    "hustlermagazine.com": ("hustlermagazine.com",),
    "maxim.com": ("maxim.com",),
}

_FEATURED_PUBLICATION_TOKENS = (
    "time",
    "vogue",
    "sports illustrated",
    "rolling stone",
    "playboy",
    "national geographic",
    "the new yorker",
    "life",
    "vanity fair",
    "newsweek",
    "billboard",
)

_LATEST_CATEGORY_KEYWORDS = {
    "adult": ("playboy", "penthouse", "hustler", "maxim"),
    "sports": (
        "sport",
        "football",
        "baseball",
        "basketball",
        "hockey",
        "soccer",
        "surfer",
        "powder",
        "fitness",
        "athlon",
    ),
    "news_politics": ("time", "news", "politic", "atlantic"),
    "art_design": ("art", "design", "decorator", "coloring"),
    "science_nature": ("science", "nature", "health", "wellness"),
    "entertainment_music": (
        "rolling stone",
        "billboard",
        "music",
        "entertainment",
        "hollywood",
        "variety",
        "tv guide",
        "taylor swift",
    ),
    "fashion_culture": (
        "vogue",
        "fashion",
        "vanity fair",
        "people",
        "women",
        "woman",
        "men's",
        "mens",
        "culture",
    ),
}
# The gallery page's own wordmark (GPT Image 2.5; assets/gallery_wordmark.source.json).
GALLERY_WORDMARK_PATH = Path(__file__).with_name("assets") / "gallery_wordmark.png"


class _ImageCandidateParser(HTMLParser):
    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title = ""
        self.meta_images = []
        self.images = []
        self._in_title = False
        self._title_text = []
        # The shop product link most recently opened: a collection's cover sits under its product's.
        self._product = ""

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs = dict(attrs)
        if tag == "a":
            product = re.match(r"^(?:https?://[^/]+)?/(?:collections/[^/]+/)?products/([A-Za-z0-9_-]+)",
                               str(attrs.get("href") or ""))
            if product:
                self._product = product.group(1)
            return
        if tag == "title":
            self._in_title = True
            self._title_text = []
            return

        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key in {"og:image", "og:image:url", "twitter:image", "twitter:image:src"}:
                self._add_meta_image(attrs.get("content"), key)
            return

        if tag != "img":
            return

        for raw_url in self._image_urls_from_attrs(attrs):
            self.images.append({
                "url": urljoin(self.base_url, raw_url),
                "alt": attrs.get("alt") or "",
                "width": attrs.get("width") or "",
                "height": attrs.get("height") or "",
                "class": attrs.get("class") or "",
                "id": attrs.get("id") or "",
                "product": self._product,
            })

    def handle_data(self, data):
        if self._in_title:
            self._title_text.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "title" and self._in_title:
            self.title = _clean_text(" ".join(self._title_text))
            self._in_title = False

    def _add_meta_image(self, url, key):
        if not url:
            return
        self.meta_images.append({
            "url": urljoin(self.base_url, url),
            "alt": key,
            "width": "",
            "height": "",
            "class": "",
            "id": "",
        })

    def _image_urls_from_attrs(self, attrs):
        urls = []
        src = attrs.get("src") or attrs.get("data-src") or attrs.get("data-original")
        if src:
            urls.append(src)

        for attr in ["srcset", "data-srcset"]:
            srcset = attrs.get(attr)
            if not srcset:
                continue
            urls.extend(self._srcset_urls(srcset))
        return urls

    def _srcset_urls(self, srcset):
        candidates = []
        for part in srcset.split(","):
            bits = part.strip().split()
            if not bits:
                continue
            url = bits[0]
            score = 0
            if len(bits) > 1:
                match = re.search(r"(\d+)(?:w|x)?$", bits[-1])
                if match:
                    score = int(match.group(1))
            candidates.append((score, url))
        return [url for _score, url in sorted(candidates)]


class MagazineCovers(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = False
        params["default_sources"] = DEFAULT_SOURCES
        return params

    def generate_image(self, settings, device_config):
        settings = settings or {}
        instance_uuid = get_presentation_instance_uuid(settings)
        if instance_uuid is None:
            return self._generate_stateless_preview(settings, device_config)
        if settings.get("_theme_render_only") is True:
            return self._generate_banked_theme_only(settings, device_config)
        return self._generate_banked_image(settings, device_config)

    def _generate_stateless_preview(self, settings, device_config):
        token = _PERSISTENT_WRITES_ENABLED.set(False)
        try:
            return self._render_stateless_preview(settings, device_config)
        finally:
            _PERSISTENT_WRITES_ENABLED.reset(token)

    def _render_stateless_preview(self, settings, device_config):
        dimensions = self._display_dimensions(device_config)
        sources = self._sources_from_settings(settings)
        if not sources:
            raise RuntimeError("No magazine cover sources configured.")
        rotation_mode = (settings.get("rotationMode") or "random").lower()
        if rotation_mode == "single":
            ordered_sources = sources[:1]
        else:
            ordered_sources = list(sources)
            if rotation_mode not in {"rotate", "sequential"}:
                random.shuffle(ordered_sources)

        errors = []
        triptych = self._fit_mode(settings) in {"triptych", "three_covers", "gallery"}
        with ExitStack() as decoded:
            covers, text_pages = [], []
            for source in ordered_sources:
                try:
                    cover = self._load_cover(source, dimensions)
                    if not triptych:
                        try:
                            image = self._fit_cover(cover["image"], dimensions, settings, source)
                            return self._mark_provenance(image, "live")
                        finally:
                            cover["image"].close()
                    # Retain at most three text-heavy scans to fill gaps after illustrated covers.
                    pool = text_pages if cover.get("text_page") else covers
                    if len(pool) >= TRIPTYCH_COVER_COUNT:
                        cover["image"].close()
                        continue
                    decoded.callback(cover["image"].close)
                    pool.append((source, cover))
                    if len(covers) == TRIPTYCH_COVER_COUNT:
                        break
                except TaskCancelled:
                    raise
                except Exception as exc:
                    logger.warning("Magazine cover failed for %s (%s)", source["name"], type(exc).__name__)
                    errors.append(f"{source['name']}: {type(exc).__name__}")

            covers.extend(text_pages[:TRIPTYCH_COVER_COUNT - len(covers)])
            if len(covers) == TRIPTYCH_COVER_COUNT:
                return self._mark_provenance(self._fit_cover_triptych(covers, dimensions, settings), "live")
            if covers:
                logger.warning("Only %s covers loaded for triptych; falling back to first cover.", len(covers))
                source, cover = covers[0]
                image = self._fit_cover(cover["image"], dimensions, settings, source)
                return self._mark_provenance(image, "live")

        detail = "; ".join(errors[-4:])
        logger.warning("No Pi-safe magazine cover could be fetched. %s", detail)
        return self._mark_provenance(
            self._fallback_image(dimensions, "Magazine Covers", "No Pi-safe cover image"),
            "local_fallback",
        )

    def _generate_banked_image(self, settings, device_config):
        self._raise_if_data_cancelled()
        parent = current_task_context()
        remaining = DATA_HYDRATION_TIME_LIMIT_SECONDS
        if parent is not None:
            remaining = min(remaining, parent.remaining_seconds())
        data_deadline = self._monotonic() + remaining
        dimensions = self._display_dimensions(device_config)
        latest_sources = self._sources_from_settings(settings)
        if not latest_sources:
            raise RuntimeError("No magazine cover sources configured.")
        now = self._now_utc()
        force_refresh = _setting_enabled(settings.get("forceRefresh")) or _setting_enabled(
            settings.get("force_refresh")
        )
        bank = self._presentation_bank(
            settings,
            dimensions,
            self._presentation_date_key(device_config),
            latest_sources,
        )
        document, profile = bank.load_for_data()

        protected_changed = False
        for protected in bank.protected_records(profile):
            self._raise_if_data_cancelled()
            try:
                bank.check_media(protected, now=now)
            except RuntimeError as media_error:
                try:
                    if self._remaining_data_time(data_deadline) <= 0:
                        raise RuntimeError(
                            "Magazine DATA deadline expired before protected recovery"
                        )
                    recovered = self._download_candidate_image(
                        {
                            "url": protected["image_url"],
                            "score": 100,
                            "_source": {
                                "name": protected["source_name"],
                                "url": protected["source_url"],
                            },
                        },
                        dimensions,
                        deadline=data_deadline,
                    )
                    self._raise_if_data_cancelled()
                    if self._remaining_data_time(data_deadline) <= 0:
                        raise RuntimeError(
                            "Magazine DATA deadline expired during protected recovery"
                        )
                    bank.recover_media(profile, protected, recovered, recovered_at=now)
                    protected_changed = True
                except TaskCancelled:
                    raise
                except Exception as recovery_error:
                    raise RuntimeError("Magazine protected cover exact recovery failed") from recovery_error
                logger.info(
                    "Recovered exact protected magazine cover %s after: %s",
                    protected.get("source_id"),
                    media_error,
                )
        if protected_changed:
            bank.save(document)

        # A cover banked before scans were checked for pages of type carries no verdict: it is
        # judged here from its stored picture, once, and the verdict stays on its record.
        text_pages_changed = bank.judge_text_pages(profile, providers=SUPPORTED_SOURCES, now=now) > 0
        ready = self._eligible_bank_records(
            settings,
            bank.ready_records(profile, prune=True, now=now),
        )
        if self._cover_count(ready) >= TRIPTYCH_COVER_COUNT:
            # The covers fill the page by themselves: the pages of type leave the bank, and
            # their sources are noted so that the library scan does not fetch them again.
            for dropped in bank.drop_text_pages(profile):
                logger.info("Magazine banked scan is a page of text, dropped: %s", dropped.get("title"))
                bank.remember_text_page_source(document, dropped["source_id"], now=now)
                text_pages_changed = True
        if text_pages_changed:
            bank.save(document)
        # Sources the scan need not fetch while the covers suffice: those noted as pages of type,
        # and those whose page of type is still banked (on screen, so not yet dropped).
        known_text_pages = bank.text_page_sources(document, now=now) | {
            record["source_id"] for record in profile["records"] if record.get("text_page") is True
        }
        comprehensive_mode = self._content_mode(settings) == "comprehensive"
        sources = list(latest_sources)
        if comprehensive_mode:
            sources = self._comprehensive_data_sources(
                settings,
                latest_sources,
                deadline=data_deadline,
                force_refresh=force_refresh,
            )
        if not sources:
            sources = list(latest_sources)
        pool_key = self._pool_key(sources)
        if profile.get("library_pool_key") != pool_key:
            profile["library_pool_key"] = pool_key
            profile["refill_in_progress"] = True
            if not comprehensive_mode:
                profile["hydration_cursor"] = 0
                profile["library_scan_source_ids"] = []
                profile["library_scan_started_at"] = None
        library_due = force_refresh or self._bank_library_due(profile, pool_key, settings, now)
        refill_needed = (
            len(ready) < READY_TARGET or bank.needs_unseen_refill(profile, ready)
            if comprehensive_mode
            else len(ready) < REFILL_THRESHOLD
        )
        if refill_needed:
            profile["refill_in_progress"] = True
        featured_source_ids = (
            self._featured_sources_to_fetch(bank, profile, ready, sources, known_text_pages)
            if comprehensive_mode and not force_refresh
            else []
        )

        live_record_keys = set()
        source_by_id = {self._source_id(source): source for source in sources}
        latest_refresh_source_ids = {
            record.get("source_id")
            for record in ready
            if comprehensive_mode
            and record.get("temporal_class") == "latest"
            and record.get("source_id") in source_by_id
        }
        scan_queue = [
            source_id
            for source_id in profile.get("library_scan_source_ids") or []
            if source_id in source_by_id
        ]
        if library_due and not scan_queue:
            record_source_ids = {
                record.get("source_id")
                for record in ready
                if isinstance(record, dict)
            }
            cursor = int(profile.get("hydration_cursor") or 0) % len(sources)
            ordered_sources = sources[cursor:] + sources[:cursor]
            if force_refresh:
                scan_queue = [self._source_id(source) for source in ordered_sources]
            elif comprehensive_mode:
                ordered_source_ids = [
                    self._source_id(source) for source in ordered_sources
                ]
                due_latest = [
                    source_id
                    for source_id in ordered_source_ids
                    if source_id in latest_refresh_source_ids
                ]
                scan_queue = due_latest + [
                    source_id
                    for source_id in ordered_source_ids
                    if source_id not in record_source_ids
                    and source_id not in latest_refresh_source_ids
                ]
            else:
                scan_queue = [
                    self._source_id(source)
                    for source in ordered_sources
                    if self._source_id(source) not in record_source_ids
                ]
            profile["library_scan_source_ids"] = list(scan_queue)
            profile["library_scan_started_at"] = now.isoformat()
            if not scan_queue:
                profile["library_refreshed_at"] = now.isoformat()
                profile["library_last_attempt_at"] = now.isoformat()
                profile["last_provider_status"] = "empty"
                profile["library_scan_started_at"] = None
                library_due = False

        existing_fresh_sources = {record["source_id"] for record in ready}
        work_source_ids = list(scan_queue)
        if not work_source_ids and profile.get("refill_in_progress") is True:
            cursor = int(profile.get("hydration_cursor") or 0) % len(sources)
            ordered_sources = sources[cursor:] + sources[:cursor]
            work_source_ids = [
                self._source_id(source)
                for source in ordered_sources
                if self._source_id(source) not in existing_fresh_sources
            ]

        work_source_ids = featured_source_ids + [
            source_id for source_id in work_source_ids if source_id not in featured_source_ids
        ]

        attempts = 0
        provider_successes = 0
        provider_errors = 0
        if work_source_ids and self._remaining_data_time(data_deadline) <= 0:
            profile["library_last_attempt_at"] = now.isoformat()
            profile["last_provider_status"] = "error"
            profile["refill_in_progress"] = True
            bank.save(document)
            if not ready or not comprehensive_mode:
                raise RuntimeError("Magazine library scan could not start before the DATA deadline")
            work_source_ids = []
            logger.warning(
                "Magazine DATA deadline expired after catalog refresh; keeping warm cover bank."
            )
        if work_source_ids:
            profile["refill_in_progress"] = True
            for source_id in list(work_source_ids):
                self._raise_if_data_cancelled()
                if attempts >= DATA_PROVIDER_ATTEMPT_LIMIT:
                    break
                if self._remaining_data_time(data_deadline) <= 0:
                    break
                source = source_by_id[source_id]
                if source_id in known_text_pages and self._cover_count(ready) >= TRIPTYCH_COVER_COUNT:
                    # Known to be a page of type and not needed: passed over without a download.
                    if source_id in scan_queue:
                        scan_queue.remove(source_id)
                    profile["hydration_cursor"] = (sources.index(source) + 1) % len(sources)
                    continue
                attempts += 1
                provider_record = None
                try:
                    cover = self._load_cover(
                        source,
                        dimensions,
                        force_refresh=True,
                        deadline=data_deadline,
                    )
                    self._raise_if_data_cancelled()
                    if cover.get("text_page") and self._cover_count(ready) >= TRIPTYCH_COVER_COUNT:
                        # A scan that is a page of type stays out of the bank while the bank
                        # can fill the page without it; the scan moves on to the next source,
                        # and this one is noted so that later scans do not download it again.
                        logger.info("Magazine scan is a page of text, left out: %s", source["name"])
                        bank.remember_text_page_source(document, source_id, now=now)
                        record = None
                    else:
                        cover = self._decorate_cover_metadata(source, cover)
                        record = bank.ingest(
                            profile,
                            source,
                            cover,
                            cover["image"],
                            fetched_at=now,
                        )
                        provider_record = record
                    provider_successes += 1
                except TaskCancelled:
                    raise
                except Exception as exc:
                    self._raise_if_data_cancelled()
                    provider_errors += 1
                    cached = self._read_cached_cover(source, dimensions)
                    if cached is None:
                        logger.warning("Magazine bank source failed for %s: %s", source["name"], exc)
                        record = None
                    else:
                        try:
                            record = bank.ingest(
                                profile,
                                source,
                                self._decorate_cover_metadata(source, cached),
                                cached["image"],
                                fetched_at=cached.get("fetched_at") or now,
                            )
                        except Exception as cache_exc:
                            logger.warning(
                                "Magazine validated legacy cache import failed for %s: %s",
                                source["name"],
                                cache_exc,
                            )
                            record = None
                if source_id in scan_queue:
                    scan_queue.remove(source_id)
                if source_id not in featured_source_ids:
                    profile["hydration_cursor"] = (
                        sources.index(source) + 1
                    ) % len(sources)
                if record is not None:
                    existing_fresh_sources.add(record["source_id"])
                    if provider_record is record and not record.get("_content_duplicate"):
                        live_record_keys.add(record["record_key"])
                    ready = self._eligible_bank_records(
                        settings,
                        bank.ready_records(profile, prune=True, now=now),
                    )
            profile["library_last_attempt_at"] = now.isoformat()
            profile["last_provider_status"] = (
                "success"
                if provider_successes
                else ("error" if provider_errors else "empty")
            )
            profile["library_scan_source_ids"] = list(scan_queue)
            if (
                comprehensive_mode
                and len(ready) >= READY_TARGET
                and not bank.needs_unseen_refill(profile, ready)
                and not any(
                    source_id in latest_refresh_source_ids
                    for source_id in scan_queue
                )
            ):
                scan_queue = []
                profile["library_scan_source_ids"] = []
                profile["library_refreshed_at"] = now.isoformat()
                profile["library_scan_started_at"] = None
            if library_due and not scan_queue:
                profile["library_refreshed_at"] = now.isoformat()
                profile["library_scan_started_at"] = None
        profile["refill_in_progress"] = (
            len(ready) < READY_TARGET or bank.needs_unseen_refill(profile, ready)
            if comprehensive_mode
            else len(ready) < READY_TARGET
        )
        self._raise_if_data_cancelled()
        bank.save(document)
        ready = self._eligible_bank_records(
            settings,
            bank.ready_records(profile, prune=True, now=now),
        )
        logger.info(
            "Magazine presentation bank ready. | records: %s | ready: %s | "
            "unseen: %s | refill_in_progress: %s",
            len(profile.get("records") or []),
            len(ready),
            bank.unseen_ready_count(profile, ready),
            profile.get("refill_in_progress") is True,
        )
        if not ready:
            raise RuntimeError("Magazine cover bank has no fresh prepared cover")
        if self._current_shows_text_page(profile, ready):
            # The group being held includes a page of type the covers can now replace.
            profile["current_selection"] = None
        current = bank.ensure_current(
            document,
            profile,
            ready,
            self._fit_mode(settings),
            settings.get("rotationMode") or "random",
            selection_hold_hours=self._selection_hold_hours(settings),
            historical_percent=self._historical_percent(settings),
            now=now,
        )
        try:
            selected = bank.selection_records(profile, current, load_media=True, now=now)
        except RuntimeError:
            if not ready:
                raise
            current = bank.ensure_current(
                document,
                profile,
                ready,
                self._fit_mode(settings),
                settings.get("rotationMode") or "random",
                selection_hold_hours=self._selection_hold_hours(settings),
                historical_percent=self._historical_percent(settings),
                now=now,
            )
            selected = bank.selection_records(profile, current, load_media=True, now=now)
        if any(
            bank.record_provenance(record, now=now) == "stale_cache"
            for record, _image in selected
        ):
            raise RuntimeError("Magazine current selection has no fresh prepared cover")
        image = self._render_bank_records(selected, current, dimensions, settings)
        provenance = "live" if any(record["record_key"] in live_record_keys for record, _image in selected) else "fresh_cache"
        if force_refresh and profile.get("last_provider_status") == "error":
            provenance = "stale_cache"
            image.info["inkypi_skip_cache"] = True
        return self._mark_provenance(image, provenance)

    def _generate_banked_theme_only(self, settings, device_config):
        dimensions = self._display_dimensions(device_config)
        sources = self._sources_from_settings(settings)
        bank = self._presentation_bank(
            settings,
            dimensions,
            self._presentation_date_key(device_config),
            sources,
        )
        _document, profile = bank.load_warm()
        current = profile.get("current_selection")
        if not isinstance(current, dict):
            raise RuntimeError("Magazine theme redraw has no prepared current cover")
        now = self._now_utc()
        selected = bank.selection_records(profile, current, load_media=True, now=now)
        image = self._render_bank_records(selected, current, dimensions, settings)
        provenance = "stale_cache" if any(
            bank.record_provenance(record, now=now) == "stale_cache"
            for record, _image in selected
        ) else "fresh_cache"
        return self._mark_provenance(image, provenance)

    def presentation_mode(self, settings):
        return PresentationMode.PREPARED_BANK

    def prepare_presentation(
        self,
        settings,
        device_config,
        *,
        request,
        resolved_theme_context,
    ):
        settings = settings or {}
        dimensions = self._display_dimensions(device_config)
        sources = self._sources_from_settings(settings)
        bank = self._presentation_bank(
            settings,
            dimensions,
            self._presentation_date_key(device_config),
            sources,
        )
        document, profile = bank.load_warm()
        ready = self._eligible_bank_records(
            settings,
            bank.ready_records(profile, prune=False, now=self._now_utc()),
        )
        pending = bank.pending_for_request(profile, request.request_id)
        selection = pending or bank.choose_selection(
            profile,
            ready,
            self._fit_mode(settings),
            settings.get("rotationMode") or "random",
            selection_hold_hours=self._selection_hold_hours(settings),
            historical_percent=self._historical_percent(settings),
            now=self._now_utc(),
        )
        selected = bank.selection_records(profile, selection, load_media=False, now=self._now_utc())
        image = self._render_bank_records(
            selected,
            selection,
            dimensions,
            settings,
            bank=bank,
            expected_instance_uuid=get_presentation_instance_uuid(settings),
        )
        if resolved_theme_context is not None:
            image = apply_media_theme_chrome(
                image,
                self.get_plugin_id(),
                resolved_theme_context,
                dimensions,
            )
            mode = resolved_theme_context.get("mode")
            if mode in {"day", "night"}:
                image.info["inkypi_theme_mode"] = mode
        if pending is None:
            bank.set_pending(document, profile, request, selection)
        return PresentationPreparation(
            request_id=request.request_id,
            image=image,
            changed=True,
        )

    def reconcile_presentation_receipt(self, settings, receipt):
        if receipt is None:
            return None
        instance_uuid = get_presentation_instance_uuid(settings or {})
        if instance_uuid is None:
            raise RuntimeError("Magazine receipt reconciliation requires trusted instance identity")
        bank = self._presentation_bank_for_receipt(instance_uuid, receipt.request_id)
        if bank is None:
            return None
        document, profile = bank.load_receipt_profile(receipt.request_id)
        committed = bank.reconcile_receipt(document, profile, receipt)
        if committed:
            self._write_records_context(committed)
        return None

    def _presentation_bank(self, settings, dimensions, date_key, sources=None):
        instance_uuid = get_presentation_instance_uuid(settings)
        if instance_uuid is None:
            raise RuntimeError("Magazine presentation bank requires trusted instance identity")
        sources = list(sources or self._sources_from_settings(settings))
        base_fingerprint = settings_fingerprint(settings, sources, dimensions, date_key)
        fingerprint = instance_profile_fingerprint(base_fingerprint, instance_uuid)
        return MagazinePresentationBank(
            self._presentation_state_path(),
            self._presentation_media_dir(),
            fingerprint=fingerprint,
            base_fingerprint=base_fingerprint,
            profile_settings_key=settings_key(settings, sources),
            instance_uuid=instance_uuid,
            date_key=date_key,
        )

    def _presentation_bank_for_receipt(self, instance_uuid, request_id):
        state_path = self._presentation_state_path()
        if not state_path.exists():
            return None
        document = read_bounded_json_object(state_path)
        profiles = document.get("profiles")
        if not isinstance(profiles, dict):
            return None
        for fingerprint, profile in profiles.items():
            if not isinstance(profile, dict) or profile.get("instance_uuid") != instance_uuid:
                continue
            pending = profile.get("pending_selection")
            if not isinstance(pending, dict) or pending.get("request_id") != request_id:
                continue
            return MagazinePresentationBank.from_profile(
                state_path,
                self._presentation_media_dir(),
                fingerprint,
                profile,
            )
        return None

    def _render_bank_records(
        self,
        selected,
        selection,
        dimensions,
        settings,
        *,
        bank=None,
        expected_instance_uuid=None,
    ):
        staged_images = None
        if any(image is None for _record, image in selected):
            staged = self._stage_bank_selection(
                bank,
                selected,
                selection,
                dimensions,
                expected_instance_uuid,
            )
            if staged is not None:
                staged_images = staged
                if selection.get("layout") == "triptych" and len(selected) >= 2:
                    try:
                        return self._gallery_page(
                            staged,
                            [record for record, _image in selected],
                            dimensions,
                            settings,
                        )
                    finally:
                        for staged_image in staged_images:
                            staged_image.close()
                selected = ((selected[0][0], staged[0]),)
            elif bank is not None:
                selected = tuple(
                    (record, bank.load_media(record, now=self._now_utc()))
                    for record, _image in selected
                )
        try:
            source_covers = []
            for record, image in selected:
                source = {"name": record["source_name"], "url": record["source_url"]}
                cover = {
                    "image": image,
                    "image_url": record["image_url"],
                    "page_url": record["page_url"],
                    "title": record["title"],
                }
                source_covers.append((source, cover))
            if selection.get("layout") == "triptych" and len(source_covers) >= 2:
                return self._fit_cover_triptych(
                    source_covers,
                    dimensions,
                    settings,
                    records=[record for record, _image in selected],
                )
            source, cover = source_covers[0]
            return self._fit_cover(cover["image"], dimensions, settings, source)
        finally:
            for staged_image in staged_images or ():
                staged_image.close()

    def _stage_bank_selection(
        self,
        bank,
        selected,
        selection,
        dimensions,
        expected_instance_uuid,
    ):
        if bank is None or not expected_instance_uuid:
            return None
        records = [record for record, _image in selected]
        paths = [
            bank.media.path(record["media_key"], suffix=".png")
            for record in records
        ]
        if selection.get("layout") == "triptych" and len(records) >= 2:
            # Each cover is resized once, to exactly the frame the gallery page gives it.
            sizes = cover_gallery.art_sizes(min(len(records), TRIPTYCH_COVER_COUNT), dimensions,
                                            fact_rows=LABEL_FACT_ROWS)
            targets = [sizes[min(index, len(sizes) - 1)] for index in range(len(records))]
        else:
            targets = [None]
            paths = paths[:1]
        return prepare_local_bank_images(
            plugin_id=PLUGIN_ID,
            media_root=bank.media.root,
            source_paths=tuple(paths),
            target_sizes=tuple(targets),
            expected_instance_uuid=expected_instance_uuid,
        )

    def _gallery_page(self, images, records, dimensions, settings):
        """The newsstand: each cover framed over its card (magazine, issue date and price,
        headline, category and shop)."""
        today = self._now_utc().date()
        count = min(len(images), TRIPTYCH_COVER_COUNT)
        labels = [cover_info.gallery_label(record, today) for record in list(records)[:count]]
        labels += [cover_info.gallery_label({}, today)] * (count - len(labels))
        now = datetime.now()
        shops = sorted({cover_info.provider_label(record) for record in list(records)[:count]} - {""})
        return cover_gallery.compose(
            [ImageOps.exif_transpose(image).convert("RGB") for image in images[:count]], labels, tuple(dimensions),
            title="MAGAZINES", subtitle="本期封面", sources=shops,
            date_text=f"{now.month}月{now.day}日 周{'一二三四五六日'[now.weekday()]}",
            accent=GALLERY_ACCENT, dark=self._gallery_dark(settings),
            wordmark=cover_gallery.load_wordmark(GALLERY_WORDMARK_PATH), style="newsstand",
            fact_rows=LABEL_FACT_ROWS)

    @staticmethod
    def _gallery_dark(settings):
        theme = (settings or {}).get("_inkypi_theme")
        mode = str((theme or {}).get("mode") or "").lower() if isinstance(theme, dict) else ""
        return mode == "night" or str((settings or {}).get("backgroundColor") or "").lower() == "black"

    def _write_records_context(self, records):
        records = list(records or [])
        if not records:
            return
        logger.info(
            "Magazine display receipt committed. | covers: %s",
            " | ".join(
                ":".join(
                    filter(
                        None,
                        (
                            str(record.get("cover_id") or record.get("source_id") or "")[:80],
                            str(record.get("publication") or record.get("source_name") or "")[:80],
                            str(record.get("year") or "")[:8],
                            str(record.get("category") or "")[:40],
                            str(record.get("provider") or "")[:40],
                        ),
                    )
                )
                for record in records
            ),
        )
        first = records[0]
        self._write_cover_context(
            {"name": first["source_name"], "url": first["source_url"]},
            {
                "title": first["title"],
                "page_url": first["page_url"],
                "image_url": first["image_url"],
            },
        )

    def _bank_library_due(self, profile, pool_key, settings, now):
        if profile.get("library_pool_key") != pool_key:
            return True
        refreshed_at = self._parse_datetime(profile.get("library_refreshed_at"))
        if refreshed_at is None:
            return True
        return now - refreshed_at >= self._daily_library_refresh_interval(settings)

    def _featured_sources_to_fetch(self, bank, profile, ready, sources, known_text_pages):
        """A few featured issues to fetch when too few unseen ones are banked.

        They are drawn at random, so an issue that cannot be downloaded does not stand in the way
        of the others; issues already shown come only once all have been.
        """
        shortage = FEATURED_UNSEEN_TARGET - bank.unseen_featured_count(profile, ready)
        if shortage <= 0:
            return []
        banked = {record.get("source_id") for record in profile["records"]}
        featured = [
            source_id
            for source_id in (
                self._source_id(source)
                for source in sources
                if source.get("curation_tier") == "featured"
                and source.get("temporal_class") == "historical"
            )
            if source_id not in banked and source_id not in known_text_pages
        ]
        shown = set(profile.get("epoch_seen_cover_ids") or [])
        for bucket in (profile.get("date_buckets") or {}).values():
            shown.update(bucket.get("seen_source_ids") or [])
        fresh = [source_id for source_id in featured if source_id not in shown]
        pool = fresh or featured
        return random.sample(pool, min(len(pool), shortage, FEATURED_FETCH_LIMIT))

    def _content_mode(self, settings):
        mode = str((settings or {}).get("contentMode") or "comprehensive").strip().lower()
        return mode if mode in {"comprehensive", "latest"} else "comprehensive"

    def _selection_hold_hours(self, settings):
        if self._content_mode(settings) != "comprehensive":
            return 0.0
        return self._bounded_number_setting(
            (settings or {}).get("selectionHoldHours"),
            DEFAULT_SELECTION_HOLD_HOURS,
            minimum=1,
            maximum=168,
        )

    def _historical_percent(self, settings):
        return int(
            self._bounded_number_setting(
                (settings or {}).get("historicalPercent"),
                DEFAULT_HISTORICAL_PERCENT,
                minimum=0,
                maximum=100,
            )
        )

    def _historical_categories(self, settings):
        configured = str((settings or {}).get("categories") or "").split(",")
        selected = []
        for value in configured:
            category = value.strip().lower()
            if category in HISTORICAL_CATEGORIES and category not in selected:
                selected.append(category)
        if not selected:
            selected = list(HISTORICAL_CATEGORIES)
        include_adult = self._include_adult(settings)
        if not include_adult:
            selected = [category for category in selected if category != "adult"]
        return tuple(selected)

    def _include_adult(self, settings):
        value = (settings or {}).get("includeAdult")
        return True if value is None or value == "" else _setting_enabled(value)

    def _history_start_year(self, settings):
        raw = (settings or {}).get("historyStartYear")
        if raw is None or str(raw).strip() == "":
            return None
        try:
            year = int(raw)
        except (TypeError, ValueError):
            return None
        return min(2100, max(1, year))

    def _catalog_refresh_interval(self, settings):
        hours = self._bounded_number_setting(
            (settings or {}).get("catalogRefreshHours"),
            HISTORICAL_CATALOG_REFRESH_HOURS,
            minimum=1,
            maximum=168,
        )
        return timedelta(hours=hours)

    def _latest_refresh_interval(self, settings):
        hours = self._bounded_number_setting(
            (settings or {}).get("latestRefreshHours"),
            LATEST_COVER_REFRESH_HOURS,
            minimum=1,
            maximum=72,
        )
        return timedelta(hours=hours)

    def _eligible_bank_records(self, settings, records):
        mode = self._content_mode(settings)
        categories = set(self._historical_categories(settings))
        include_adult = self._include_adult(settings)
        start_year = self._history_start_year(settings)
        eligible = []
        for record in records:
            if mode == "latest" and record.get("temporal_class") != "latest":
                continue
            if mode == "comprehensive" and record.get("category") not in categories:
                continue
            if not include_adult and record.get("adult") is True:
                continue
            year = record.get("year")
            if (
                mode == "comprehensive"
                and start_year is not None
                and isinstance(year, int)
                and year < start_year
            ):
                continue
            eligible.append(record)
        # A page of type gives way to covers, but is kept rather than leave a place empty.
        covers = [record for record in eligible if record.get("text_page") is not True]
        return covers if len(covers) >= TRIPTYCH_COVER_COUNT else eligible

    @staticmethod
    def _cover_count(records):
        """How many of ``records`` are covers rather than pages of type."""
        return sum(1 for record in records if record.get("text_page") is not True)

    @staticmethod
    def _current_shows_text_page(profile, ready):
        """Whether the current selection holds a page of type that ``ready`` has set aside."""
        current = profile.get("current_selection")
        if not isinstance(current, dict):
            return False
        ready_keys = {record["record_key"] for record in ready}
        return any(
            record.get("text_page") is True
            and record["record_key"] in (current.get("record_keys") or [])
            and record["record_key"] not in ready_keys
            for record in profile["records"]
        )

    @staticmethod
    def _raise_if_data_cancelled():
        context = current_task_context()
        if context is not None:
            context.raise_if_cancelled()

    def _comprehensive_data_sources(
        self,
        settings,
        latest_sources,
        *,
        deadline,
        force_refresh,
    ):
        catalog = MagazineHistoricalCatalog(
            self._historical_catalog_path(),
            personal_mode=True,
        )
        categories = self._historical_categories(settings)
        candidates = catalog.load()
        if force_refresh or self._historical_catalog_due(settings, candidates=candidates):
            try:
                result = catalog.refresh(
                    categories=categories,
                    include_adult=self._include_adult(settings),
                    page_size=HISTORICAL_CATALOG_PAGE_SIZE,
                    context=self._catalog_task_context(deadline),
                )
                candidates = result.candidates
                if result.errors:
                    # Keep URLs, publication names and search terms out of the summary.
                    counts = {
                        source: sum(key.startswith(source + ":") for key in result.errors)
                        for source in sorted(SUPPORTED_SOURCES)
                    }
                    logger.warning(
                        "Historical magazine catalog refreshed with partial provider errors. | "
                        "requests: %s | entries: %s | errors: %s | deadline_exhausted: %s | providers: %s",
                        result.request_count,
                        len(candidates),
                        len(result.errors),
                        result.deadline_exhausted,
                        ", ".join(f"{name}={n}" for name, n in counts.items() if n) or "none",
                    )
                else:
                    logger.info(
                        "Historical magazine catalog refreshed. | requests: %s | entries: %s | added: %s",
                        result.request_count,
                        len(candidates),
                        result.added_count,
                    )
            except TaskCancelled:
                raise
            except Exception as exc:
                candidates = catalog.load()
                logger.warning(
                    "Historical magazine catalog refresh failed; keeping last-good catalog. | "
                    "entries: %s | error: %s",
                    len(candidates),
                    exc,
                )

        selected_categories = set(categories)
        start_year = self._history_start_year(settings)
        include_adult = self._include_adult(settings)
        eligible = []
        for candidate in candidates:
            if candidate.provider in UNREACHABLE_ARCHIVES:
                continue
            if candidate.category not in selected_categories:
                continue
            if candidate.adult and not include_adult:
                continue
            if start_year is not None and candidate.year is not None and candidate.year < start_year:
                continue
            eligible.append(candidate)

        historical = [
            candidate
            for candidate in eligible
            if candidate.temporal_class == "historical"
        ]
        catalog_latest = [
            candidate
            for candidate in eligible
            if candidate.temporal_class == "latest"
        ]
        historical = self._balanced_historical_candidates(historical, categories)

        filtered_latest = [
            source
            for source in latest_sources
            if self._latest_source_category(source) in selected_categories
            and (include_adult or self._latest_source_category(source) != "adult")
        ]
        latest = list(filtered_latest)
        latest.extend(self._candidate_source(candidate) for candidate in catalog_latest)
        historical_sources = [self._candidate_source(candidate) for candidate in historical]
        combined = self._weighted_source_interleave(
            historical_sources,
            latest,
            historical_percent=self._historical_percent(settings),
            limit=5000,
        )
        if not combined:
            combined = list(latest_sources)

        category_counts = {
            category: sum(candidate.category == category for candidate in eligible)
            for category in HISTORICAL_CATEGORIES
        }
        logger.info(
            "Historical magazine catalog ready. | catalog: %s | eligible: %s | "
            "historical: %s | latest: %s | provider_pool: %s | categories: %s",
            len(candidates),
            len(eligible),
            len(historical_sources),
            len(latest),
            len(combined),
            ",".join(f"{key}={value}" for key, value in category_counts.items()),
        )
        return combined

    def _historical_catalog_due(self, settings, *, candidates=None):
        if candidates is None:
            candidates = MagazineHistoricalCatalog(
                self._historical_catalog_path(),
                personal_mode=True,
            ).load()
        candidates = tuple(candidates)
        categories = self._historical_categories(settings)
        if len(candidates) < CATALOG_TARGET_ITEMS:
            return True
        if any(
            sum(candidate.category == category for candidate in candidates)
            < CATEGORY_TARGET_ITEMS
            for category in categories
        ):
            return True
        if (
            sum(candidate.curation_tier == "featured" for candidate in candidates)
            < FEATURED_TARGET_ITEMS
        ):
            return True
        path = self._historical_catalog_path()
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except (FileNotFoundError, OSError, ValueError, OverflowError):
            return True
        return self._now_utc() - modified >= self._catalog_refresh_interval(settings)

    def _catalog_task_context(self, deadline):
        parent = current_task_context()
        remaining = max(0.0, self._remaining_data_time(deadline))
        if parent is not None:
            remaining = min(remaining, parent.remaining_seconds())
        # A partially refreshed catalog is usable. Leave time for cover downloads,
        # validation and rendering even when all providers take their full slice.
        reserve = min(COVER_FETCH_RESERVE_SECONDS, remaining / 2)
        if parent is None:
            return TaskContext.never_cancelled(
                deadline_monotonic=deadline - reserve,
                clock=self._monotonic,
            )
        return TaskContext(
            cancel_event=parent.cancel_event,
            deadline_monotonic=min(parent.deadline_monotonic, parent.clock() + remaining) - reserve,
            clock=parent.clock,
        )

    def _candidate_source(self, candidate):
        document = candidate.to_document()
        return {
            "source_id": candidate.cover_id,
            "name": candidate.publication,
            "url": candidate.record_url,
            "publication": candidate.publication,
            "category": candidate.category,
            "temporal_class": candidate.temporal_class,
            "curation_tier": candidate.curation_tier,
            "historical_candidate": document,
        }

    def _balanced_historical_candidates(self, candidates, categories):
        category_queues = {}
        for category in categories:
            category_candidates = [
                candidate for candidate in candidates if candidate.category == category
            ]
            featured = [
                candidate
                for candidate in category_candidates
                if candidate.curation_tier == "featured"
            ]
            discovery = [
                candidate
                for candidate in category_candidates
                if candidate.curation_tier != "featured"
            ]
            editorial = []
            while featured or discovery:
                if featured:
                    editorial.append(featured.pop(0))
                for _index in range(2):
                    if discovery:
                        editorial.append(discovery.pop(0))
                if not featured and discovery:
                    editorial.extend(discovery)
                    discovery = []
            category_queues[category] = editorial

        ordered = []
        while any(category_queues.values()):
            for category in categories:
                queue = category_queues.get(category) or []
                if queue:
                    ordered.append(queue.pop(0))
        return ordered

    @staticmethod
    def _weighted_source_interleave(
        historical,
        latest,
        *,
        historical_percent,
        limit,
    ):
        historical = list(historical)
        latest = list(latest)
        historical_index = 0
        latest_index = 0
        accumulator = 0
        combined = []
        while len(combined) < limit and (
            historical_index < len(historical) or latest_index < len(latest)
        ):
            if historical_index >= len(historical):
                take_historical = False
            elif latest_index >= len(latest):
                take_historical = True
            elif historical_percent <= 0:
                take_historical = False
            elif historical_percent >= 100:
                take_historical = True
            else:
                accumulator += historical_percent
                take_historical = accumulator >= 100
                if take_historical:
                    accumulator -= 100
            if take_historical:
                combined.append(historical[historical_index])
                historical_index += 1
            else:
                combined.append(latest[latest_index])
                latest_index += 1
        return combined

    @staticmethod
    def _bounded_number_setting(value, default, *, minimum, maximum):
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            parsed = float(default)
        if not math.isfinite(parsed):
            parsed = float(default)
        if not (minimum <= parsed <= maximum):
            parsed = min(maximum, max(minimum, parsed))
        return parsed

    def _presentation_state_path(self):
        return self._cache_dir() / "presentation-state.json"

    def _presentation_media_dir(self):
        return self._cache_dir() / "presentation-media"

    def _historical_catalog_path(self):
        return self._cache_dir() / "historical-catalog.json"

    def _presentation_date_key(self, _device_config):
        return self._now_utc().astimezone().date().isoformat()

    def _monotonic(self):
        return time.monotonic()

    def _remaining_data_time(self, deadline):
        if deadline is None:
            return None
        return float(deadline) - self._monotonic()

    def _mark_provenance(self, image, provenance):
        image.info["inkypi_source_provenance"] = provenance
        trusted = {
            "live": SourceProvenance.LIVE,
            "fresh_cache": SourceProvenance.FRESH_CACHE,
            "stale_cache": SourceProvenance.STALE_CACHE,
            "local_fallback": SourceProvenance.LOCAL_FALLBACK,
        }.get(str(provenance).strip().lower(), SourceProvenance.LOCAL_FALLBACK)
        return attach_source_provenance(image, trusted)

    def _write_cover_context(self, source, cover):
        if not _PERSISTENT_WRITES_ENABLED.get():
            return
        publication = str(source.get("name") or "Magazine").strip()
        title = str(cover.get("title") or publication).strip()
        write_context(
            "magazine_covers",
            {
                "kind": "magazine_cover",
                "source": "Magazine Covers",
                "summary": f"Magazine cover: {publication} - {title}"[:180],
                "facts": [
                    {"label": "publication", "value": publication[:80]},
                    {"label": "title", "value": title[:100]},
                ],
                "items": [{
                    "publication": publication[:80],
                    "title": title[:120],
                    "page_url": cover.get("page_url"),
                    "image_url": cover.get("image_url"),
                }],
            },
            generated_at=datetime.now(timezone.utc),
            ttl_seconds=int(IMAGE_CACHE_TTL.total_seconds()),
        )

    def _display_dimensions(self, device_config):
        return self.get_dimensions(device_config)

    def _parse_sources(self, sources_text):
        sources = []
        seen = set()
        for line in (sources_text or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue

            parts = [part.strip() for part in line.split("|", 1)]
            if len(parts) == 2:
                name, url = parts
            else:
                url = parts[0]
                name = urlparse(url).netloc or url

            if not url.startswith(("http://", "https://")):
                logger.warning("Ignoring magazine source with invalid URL: %s", line)
                continue

            source_id = f"{name}|{url}"
            if source_id in seen:
                continue
            seen.add(source_id)
            sources.append({"name": name or urlparse(url).netloc or url, "url": url})
        return sources

    def _sources_from_settings(self, settings):
        configured_text = settings.get("sources") or ""
        configured = self._parse_sources(configured_text)
        defaults = self._parse_sources(DEFAULT_SOURCES)
        if not configured:
            return defaults

        legacy_default_texts = [
            CORE_DEFAULT_SOURCES,
            LEGACY_PRE_ART_DEFAULT_SOURCES,
            PRE_ART_DEFAULT_SOURCES,
            LEGACY_PRE_MATURE_DEFAULT_SOURCES,
            PRE_MATURE_DEFAULT_SOURCES,
            LEGACY_DEFAULT_SOURCES,
        ]
        legacy_default_id_sets = [
            {self._source_id(source) for source in self._parse_sources(sources_text)}
            for sources_text in legacy_default_texts
        ]
        configured_ids = {self._source_id(source) for source in configured}
        if any(configured_ids == legacy_ids for legacy_ids in legacy_default_id_sets):
            merged = list(configured)
            merged_ids = set(configured_ids)
            for source in defaults:
                source_id = self._source_id(source)
                if source_id not in merged_ids:
                    merged.append(source)
                    merged_ids.add(source_id)
            return merged

        return configured

    def _decorate_cover_metadata(self, source, cover):
        decorated = dict(cover or {})
        if isinstance((source or {}).get("historical_candidate"), dict):
            candidate = source["historical_candidate"]
            for key in (
                "cover_id",
                "provider",
                "source_record_id",
                "publication",
                "issue",
                "year",
                "issue_date",
                "category",
                "temporal_class",
                "curation_tier",
                "adult",
                "rights",
                "rights_uri",
                "attribution",
                "personal_use_only",
            ):
                if decorated.get(key) in {None, ""} and candidate.get(key) not in {None, ""}:
                    decorated[key] = candidate[key]
            decorated.setdefault("provider_record_id", candidate.get("source_record_id"))
            return decorated

        image_url = str(decorated.get("image_url") or "").strip()
        publication = re.sub(
            r"\s+(?:page\s+\d+|special editions?)$",
            "",
            str((source or {}).get("name") or "Magazine").strip(),
            flags=re.IGNORECASE,
        )
        category = self._latest_source_category(source)
        lowered = publication.lower()
        decorated.setdefault(
            "cover_id",
            "latest_" + hashlib.sha256(image_url.encode("utf-8")).hexdigest(),
        )
        decorated.setdefault("provider", "publisher_web")
        decorated.setdefault("provider_record_id", image_url)
        decorated.setdefault("source_record_id", image_url)
        decorated.setdefault("publication", publication)
        decorated.setdefault("issue", "")
        decorated.setdefault("issue_date", "")
        decorated.setdefault("year", None)
        decorated.setdefault("category", category)
        decorated.setdefault("temporal_class", "latest")
        decorated.setdefault(
            "curation_tier",
            "featured"
            if any(token in lowered for token in _FEATURED_PUBLICATION_TOKENS)
            else "discovery",
        )
        decorated.setdefault("adult", category == "adult")
        decorated.setdefault("rights", "")
        decorated.setdefault("rights_uri", "")
        decorated.setdefault("attribution", publication)
        decorated.setdefault("personal_use_only", True)
        return decorated

    def _shop_product_facts(self, source, image_url, deadline=None, product=None):
        """The magazine, this issue's headline, its date and price from the shop's own data for a
        cover of one of its collections: the product the cover sits under (its .json), else the
        collection's product feed searched for the cover's file; {} when neither names it."""
        page = urlparse(str((source or {}).get("url") or ""))
        collection = re.match(r"^/collections/([A-Za-z0-9_-]+)/?$", page.path or "")
        if page.scheme != "https" or (page.hostname or "").lower() not in SHOP_FEED_HOSTS or not collection:
            return {}
        wanted = _shop_file_key(image_url)
        if not wanted:
            return {}
        if product and re.match(r"^[A-Za-z0-9_-]{1,200}$", str(product)):
            try:
                found = json.loads(self._fetch_text(f"https://{page.hostname}/products/{product}.json", source,
                                                    deadline=deadline) or "{}").get("product")
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.info("Magazine shop product %s unavailable: %s", product, exc)
                found = None
            if isinstance(found, dict) and any(_shop_file_key(item.get("src")) == wanted
                                               for item in found.get("images") or [] if isinstance(item, dict)):
                return _shop_product_facts(found)
        # The feed pages 250 products at a time, not as the collection's own pages do, so walk
        # its first pages until the cover's file turns up. A page is read once per refresh and
        # kept only as file name -> facts for SHOP_FEED_MEMO_SECONDS: the plugin object lives as
        # long as the service, and whole pages (descriptions included) held about 5 MB there.
        now = self._monotonic()
        feeds = self.__dict__.setdefault("_shop_feed_index", {})
        for stale in [feed for feed, (read_at, _count, _index) in feeds.items()
                      if not 0 <= now - read_at <= SHOP_FEED_MEMO_SECONDS]:
            del feeds[stale]
        for number in range(1, SHOP_FEED_PAGES + 1):
            feed = f"https://{page.hostname}/collections/{collection.group(1)}/products.json?limit=250&page={number}"
            if feed not in feeds:
                try:
                    products = json.loads(self._fetch_text(feed, source, deadline=deadline) or "{}").get("products")
                except TaskCancelled:
                    raise
                except Exception as exc:
                    logger.info("Magazine shop feed unavailable for %s: %s", source.get("name"), exc)
                    return {}
                products = [item for item in products if isinstance(item, dict)] if isinstance(products, list) else []
                index = {}
                for item in products:
                    keys = [_shop_file_key(image.get("src")) for image in item.get("images") or []
                            if isinstance(image, dict)]
                    keys = [key for key in keys if key and key not in index]
                    if keys:
                        facts = _shop_product_facts(item)
                        index.update(dict.fromkeys(keys, facts))
                feeds[feed] = (now, len(products), index)
            _read_at, count, index = feeds[feed]
            if wanted in index:
                return dict(index[wanted])
            if count < 250:
                break
        return {}

    def _latest_source_category(self, source):
        haystack = " ".join(
            (
                str((source or {}).get("name") or ""),
                str((source or {}).get("url") or ""),
            )
        ).lower()
        for category, keywords in _LATEST_CATEGORY_KEYWORDS.items():
            if any(keyword in haystack for keyword in keywords):
                return category
        return "general_history"

    def _load_cover(self, source, dimensions, force_refresh=False, deadline=None):
        self._raise_if_data_cancelled()
        historical = (source or {}).get("historical_candidate")
        if isinstance(historical, dict):
            return self._load_historical_cover(
                source,
                historical,
                dimensions,
                deadline=deadline,
            )
        if not force_refresh:
            cached = self._read_cached_cover(source, dimensions)
            if cached:
                return cached

        if deadline is not None and self._remaining_data_time(deadline) <= 0:
            raise RuntimeError("Magazine DATA deadline expired before source fetch")
        html_text = self._fetch_text(source["url"], source, deadline=deadline)
        parser = _ImageCandidateParser(source["url"])
        parser.feed(html_text or "")

        candidates = self._rank_candidates(source, parser)
        errors = []
        for candidate in candidates[:12]:
            self._raise_if_data_cancelled()
            if deadline is not None and self._remaining_data_time(deadline) <= 0:
                raise RuntimeError("Magazine DATA deadline expired during candidate scan")
            try:
                image = self._download_candidate_image(candidate, dimensions, deadline=deadline)
                if image and self._looks_like_cover(image, candidate):
                    if deadline is not None and self._remaining_data_time(deadline) <= 0:
                        raise RuntimeError("Magazine DATA deadline expired after candidate decode")
                    cover = {
                        "image": image,
                        "image_url": candidate["url"],
                        "page_url": source["url"],
                        "title": parser.title or source["name"],
                    }
                    cover.update(self._shop_product_facts(source, candidate["url"], deadline=deadline,
                                                          product=candidate.get("product")))
                    self._write_cached_cover(source, dimensions, cover)
                    return cover
            except TaskCancelled:
                raise
            except Exception as exc:
                errors.append(f"{candidate['url']}: {exc}")

        detail = "; ".join(errors[-3:])
        raise RuntimeError(f"no usable cover image found. {detail}")

    def _load_historical_cover(self, source, candidate, dimensions, *, deadline=None):
        self._raise_if_data_cancelled()
        image_urls = []
        for key in ("cover_url", "fallback_cover_url"):
            url = str(candidate.get(key) or "").strip()
            if url and url not in image_urls:
                image_urls.append(url)
        if not image_urls:
            raise RuntimeError("Historical magazine candidate has no cover URL")

        errors = []
        for index, image_url in enumerate(image_urls):
            self._raise_if_data_cancelled()
            remaining = self._remaining_data_time(deadline)
            if remaining is not None and remaining <= 0:
                raise RuntimeError("Magazine DATA deadline expired during historical cover fetch")
            attempt_deadline = deadline
            attempt_source = source
            if index == 0 and len(image_urls) > 1 and remaining is not None and remaining >= 4:
                # Give the alternate scan of this same issue a chance before moving on.
                attempt_deadline -= min(HISTORICAL_FALLBACK_RESERVE_SECONDS, remaining / 2)
                attempt_source = {**source, "_alternate_scan_reserved": True}
            image_candidate = {
                "url": image_url,
                "score": 100,
                "alt": candidate.get("issue_title") or candidate.get("publication") or "",
                "_source": attempt_source,
            }
            try:
                image = self._download_candidate_image(
                    image_candidate,
                    dimensions,
                    deadline=attempt_deadline,
                )
                if not self._looks_like_cover(image, image_candidate):
                    raise RuntimeError("historical image does not look like a magazine cover")
                return {
                    "image": image,
                    "image_url": image_url,
                    "page_url": candidate.get("record_url") or source["url"],
                    # An archive's first page is now and then a typed bulletin, not a cover.
                    "text_page": looks_like_text_page(image),
                    "title": candidate.get("issue_title") or candidate.get("publication") or source["name"],
                    "cover_id": candidate.get("cover_id"),
                    "provider": candidate.get("provider"),
                    "provider_record_id": candidate.get("source_record_id"),
                    "source_record_id": candidate.get("source_record_id"),
                    "publication": candidate.get("publication") or source["name"],
                    "issue": candidate.get("issue") or "",
                    "issue_date": candidate.get("issue_date") or "",
                    "year": candidate.get("year"),
                    "category": candidate.get("category") or "general_history",
                    "temporal_class": candidate.get("temporal_class") or "historical",
                    "curation_tier": candidate.get("curation_tier") or "discovery",
                    "adult": bool(candidate.get("adult")),
                    "rights": candidate.get("rights") or "",
                    "rights_uri": candidate.get("rights_uri") or "",
                    "attribution": candidate.get("attribution") or "",
                    "personal_use_only": bool(candidate.get("personal_use_only")),
                }
            except TaskCancelled:
                raise
            except Exception as exc:
                errors.append(f"{image_url}: {exc}")
        raise RuntimeError(
            "historical magazine cover download failed. " + "; ".join(errors[-2:])
        )

    def _fetch_text(self, url, source=None, deadline=None):
        source = source or {"name": urlparse(url).hostname or "source", "url": url}
        payload = self._download_provider_bytes(
            url,
            source=source,
            kind="html",
            max_bytes=MAX_HTML_BYTES,
            timeout=25,
            deadline=deadline,
        )
        return payload.decode("utf-8", errors="replace")

    def _download_provider_bytes(self, url, *, source, kind, max_bytes, timeout, deadline=None):
        def check_retry(delay):
            self._raise_if_data_cancelled()
            remaining = self._remaining_data_time(deadline)
            if remaining is not None and delay >= remaining:
                raise RuntimeError("Magazine DATA deadline cannot accommodate provider retry")
            # The adapter reuses both socket timeouts even after a failed connect.
            if (remaining is not None and source.get("_alternate_scan_reserved")
                    and delay + connect_timeout + read_timeout > remaining):
                raise RuntimeError("Magazine primary retry would cut into the alternate scan deadline")

        policy = get_ssrf_policy()
        client = get_http_client()
        current_url = str(url or "").strip()
        for redirect_count in range(MAX_PROVIDER_REDIRECTS + 1):
            self._raise_if_data_cancelled()
            remaining = self._remaining_data_time(deadline)
            if remaining is not None and remaining <= 0:
                raise RuntimeError("Magazine DATA deadline expired before provider request")
            approved = policy.resolve_and_validate(current_url)
            request_url = self._validate_provider_target(approved, source, kind)
            remaining = self._remaining_data_time(deadline)
            if remaining is not None and remaining <= 0:
                raise RuntimeError("Magazine DATA deadline expired before provider request")
            if remaining is None:
                connect_timeout = 5
                read_timeout = timeout
            else:
                connect_timeout = min(5, remaining / 2)
                read_timeout = min(timeout, remaining - connect_timeout)
            with DeadlineRetry.guard_retries(check_retry):
                response = client.session.request(
                    "GET",
                    request_url,
                    headers=REQUEST_HEADERS,
                    timeout=(connect_timeout, read_timeout),
                    stream=True,
                    allow_redirects=False,
                )
            try:
                self._raise_if_data_cancelled()
                remaining = self._remaining_data_time(deadline)
                if remaining is not None and remaining <= 0:
                    raise RuntimeError("Magazine DATA deadline expired after provider response")
                response_url = str(getattr(response, "url", request_url) or request_url)
                final_hop = policy.resolve_and_validate(response_url)
                self._validate_provider_target(final_hop, source, kind)
                status = int(response.status_code)
                if 300 <= status < 400:
                    if redirect_count >= MAX_PROVIDER_REDIRECTS:
                        raise RuntimeError("Magazine provider redirect limit was exceeded")
                    location = str(response.headers.get("Location") or "").strip()
                    if not location:
                        raise RuntimeError("Magazine provider redirect has no Location")
                    next_url = urljoin(final_hop.normalized_url, location)
                    next_hop = policy.resolve_and_validate(next_url)
                    current_url = self._validate_provider_target(next_hop, source, kind)
                    continue
                if not 200 <= status < 300:
                    raise RuntimeError(f"Magazine provider request failed with status {status}")
                content_length = response.headers.get("Content-Length")
                if content_length is not None:
                    try:
                        if int(content_length) > max_bytes:
                            raise RuntimeError("Magazine provider response exceeds its object budget")
                    except ValueError:
                        pass
                payload = bytearray()
                chunks = iter(response.iter_content(chunk_size=64 * 1024))
                while True:
                    self._raise_if_data_cancelled()
                    remaining = self._remaining_data_time(deadline)
                    if remaining is not None and remaining <= 0:
                        raise RuntimeError("Magazine DATA deadline expired during provider stream")
                    if remaining is not None:
                        self._set_response_stream_timeout(
                            response,
                            min(read_timeout, remaining),
                        )
                    try:
                        chunk = next(chunks)
                    except StopIteration:
                        break
                    remaining = self._remaining_data_time(deadline)
                    if remaining is not None and remaining <= 0:
                        raise RuntimeError("Magazine DATA deadline expired during provider stream")
                    if not chunk:
                        continue
                    if len(payload) + len(chunk) > max_bytes:
                        raise RuntimeError("Magazine provider response exceeds its object budget")
                    payload.extend(chunk)
                if not payload:
                    raise RuntimeError("Magazine provider response is empty")
                self._raise_if_data_cancelled()
                remaining = self._remaining_data_time(deadline)
                if remaining is not None and remaining <= 0:
                    raise RuntimeError("Magazine DATA deadline expired after provider stream")
                return bytes(payload)
            finally:
                response.close()
        raise RuntimeError("Magazine provider redirect limit was exceeded")

    @staticmethod
    def _set_response_stream_timeout(response, timeout):
        setter = getattr(response, "set_stream_timeout", None)
        if callable(setter):
            setter(timeout)
            return
        raw = getattr(response, "raw", None)
        connection = getattr(raw, "_connection", None)
        socket_candidate = getattr(connection, "sock", None)
        if socket_candidate is None:
            try:
                socket_candidate = raw._fp.fp.raw._sock
            except AttributeError:
                socket_candidate = None
        settimeout = getattr(socket_candidate, "settimeout", None)
        if callable(settimeout):
            settimeout(timeout)

    def _validate_provider_target(self, approved, source, kind):
        if getattr(approved, "scheme", None) != "https" or getattr(approved, "port", None) != 443:
            raise RuntimeError("Magazine provider target must use HTTPS on the default port")
        hostname = str(getattr(approved, "hostname", "") or "").strip().rstrip(".").lower()
        source_host = (urlparse(str((source or {}).get("url") or "")).hostname or "").lower().rstrip(".")
        if not source_host or not hostname:
            raise RuntimeError("Magazine provider target authority is missing")
        allowed_suffixes = (source_host,)
        for configured_host, suffixes in _SOURCE_HOST_ALLOWLISTS.items():
            if source_host == configured_host or source_host.endswith(f".{configured_host}"):
                allowed_suffixes = suffixes
                break
        if kind == "html":
            allowed_suffixes = (source_host,)
        if not any(hostname == suffix or hostname.endswith(f".{suffix}") for suffix in allowed_suffixes):
            raise RuntimeError("Magazine provider target authority is not allowed for its source")
        addresses = tuple(getattr(approved, "addresses", ()) or ())
        if not addresses:
            raise RuntimeError("Magazine provider target has no approved public address")
        for value in addresses:
            try:
                address = ipaddress.ip_address(value)
            except ValueError as exc:
                raise RuntimeError("Magazine provider target resolved to an invalid address") from exc
            if (
                not address.is_global
                or (isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped)
            ):
                raise RuntimeError("Magazine provider target resolved to a non-public address")
        return approved.normalized_url

    def _rank_candidates(self, source, parser):
        candidates = []
        for candidate in parser.meta_images + parser.images:
            url = candidate.get("url") or ""
            if not self._usable_image_url(url):
                continue
            candidate = dict(candidate)
            candidate["_source"] = dict(source)
            candidate["score"] = self._candidate_score(source, candidate)
            candidates.append(candidate)

        deduped = {}
        for candidate in candidates:
            existing = deduped.get(candidate["url"])
            if not existing or candidate["score"] > existing["score"]:
                deduped[candidate["url"]] = candidate
        return sorted(deduped.values(), key=lambda item: item["score"], reverse=True)

    def _usable_image_url(self, url):
        lower = (url or "").lower()
        if not lower.startswith(("http://", "https://")):
            return False
        reject = ["logo", "icon", "sprite", "avatar", "favicon", "newsletter", "adchoices"]
        if any(token in lower for token in reject):
            return False
        if lower.endswith((".svg", ".gif", ".ico")):
            return False
        return True

    def _candidate_score(self, source, candidate):
        haystack = " ".join([
            candidate.get("url", ""),
            candidate.get("alt", ""),
            candidate.get("class", ""),
            candidate.get("id", ""),
            source.get("name", ""),
        ]).lower()

        score = 0
        for token, weight in [
            ("cover", 80),
            ("magazine", 35),
            ("issue", 28),
            ("current", 20),
            ("new-yorker", 20),
            ("nationalgeographic", 20),
            ("natgeo", 20),
            ("vogue", 20),
            ("vanityfair", 20),
            ("wired", 20),
            ("time", 16),
            ("rolling", 16),
            ("stone", 16),
            ("billboard", 16),
            ("atlantic", 16),
            ("variety", 16),
            ("hollywood", 16),
            ("reporter", 16),
            ("weekly", 16),
            ("sports", 16),
            ("illustrated", 16),
            ("robb", 16),
            ("digest", 16),
            ("taste", 16),
            ("tv-guide", 16),
            ("newest", 14),
            ("best", 14),
            ("digital", 14),
            ("people", 14),
            ("newsweek", 14),
            ("mens", 14),
            ("journal", 14),
            ("athlon", 14),
            ("surfer", 14),
            ("powder", 14),
            ("first", 14),
            ("woman", 14),
            ("health", 14),
            ("wellness", 14),
            ("entertainment", 14),
            ("food", 14),
            ("football", 14),
            ("politics", 14),
            ("artforum", 16),
            ("art", 14),
            ("design", 14),
            ("decorator", 14),
            ("aspire", 14),
            ("home-design", 14),
            ("all-in-stock", 14),
            ("archie", 14),
            ("comics", 14),
            ("harvard", 14),
            ("hoffman", 14),
            ("penny", 14),
            ("sur-la-table", 14),
            ("vegnews", 14),
            ("coloring", 12),
            ("fitness", 14),
            ("gift", 12),
            ("music", 12),
            ("special-interest", 12),
            ("taylor", 12),
            ("swift", 12),
            ("playboy", 16),
            ("penthouse", 16),
            ("hustler", 16),
            ("maxim", 14),
        ]:
            if token in haystack:
                score += weight

        for token in ["logo", "newsletter", "avatar", "icon", "promo", "ad-"]:
            if token in haystack:
                score -= 60

        width = self._safe_int(candidate.get("width"), 0)
        height = self._safe_int(candidate.get("height"), 0)
        if width >= 250 and height >= 250:
            score += 20
        if height > width:
            score += 18
        if width >= 700 or height >= 700:
            score += 14
        issue_date = self._candidate_issue_date(candidate)
        if issue_date is not None:
            age_days = (self._now_utc().date() - issue_date.date()).days
            if age_days > 730:
                score -= 240
            elif age_days > 365:
                score -= 180
            elif age_days > 180:
                score -= 120
            elif age_days > 90:
                score -= 45
            elif age_days >= -45:
                score += max(-45, 45 - (2 * max(age_days, 0)))
        return score

    def _candidate_issue_date(self, candidate):
        alt = str(candidate.get("alt", ""))
        catalog_mdy = "edition" in alt.lower()
        for text in (alt, candidate.get("url", "")):
            for match in re.finditer(
                r"(?<!\d)(\d{2,4})[._/-](\d{1,2})[._/-](\d{2,4})(?!\d)",
                str(text),
            ):
                first, second, third = match.groups()
                parsed = self._unambiguous_issue_date(
                    first,
                    second,
                    third,
                    allow_catalog_mdy=catalog_mdy,
                )
                if parsed is not None:
                    return parsed
        return None

    @staticmethod
    def _unambiguous_issue_date(first, second, third, *, allow_catalog_mdy=False):
        values = [int(first), int(second), int(third)]
        year = month = day = None
        if len(first) == 4:
            year, month, day = values
        elif len(third) == 4:
            month, day, year = values
        elif len(first) == 2 and len(third) == 2:
            if values[0] > 12:
                year, month, day = 2000 + values[0], values[1], values[2]
            elif values[1] > 12:
                month, day, year = values[0], values[1], 2000 + values[2]
            elif allow_catalog_mdy:
                month, day, year = values[0], values[1], 2000 + values[2]
        if year is None:
            return None
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            return None

    def _download_candidate_image(self, candidate, dimensions, deadline=None):
        self._raise_if_data_cancelled()
        if deadline is None:
            tmp_path = self._download_candidate_to_temp(
                candidate["url"],
                candidate.get("_source"),
            )
        else:
            tmp_path = self._download_candidate_to_temp(
                candidate["url"],
                candidate.get("_source"),
                deadline=deadline,
            )
        decode_path = tmp_path
        resized_path = None
        try:
            self._raise_if_data_cancelled()
            if deadline is not None and self._remaining_data_time(deadline) <= 0:
                raise RuntimeError("Magazine DATA deadline expired before candidate decode")
            image_info = self._source_image_info(tmp_path)
            if image_info and (
                image_info["width"] > 8192
                or image_info["height"] > 8192
                or image_info["pixels"] > 32_000_000
            ):
                raise RuntimeError("magazine cover dimensions exceed the safety limit")
            if image_info and image_info["pixels"] > MAX_PI_SAFE_SOURCE_PIXELS:
                if image_info["format"] == "WEBP":
                    raise RuntimeError("oversized WebP source cannot be safely downsampled on Pi")
                resized_path = self._downsample_to_pi_safe_image(tmp_path)
                decode_path = resized_path

            if deadline is not None and self._remaining_data_time(deadline) <= 0:
                raise RuntimeError("Magazine DATA deadline expired before image loading")
            image = self.image_loader.from_file(str(decode_path), dimensions, resize=False)
            if not image:
                raise RuntimeError("image load returned empty")
            self._raise_if_data_cancelled()
            if deadline is not None and self._remaining_data_time(deadline) <= 0:
                raise RuntimeError("Magazine DATA deadline expired during image loading")
            return image.convert("RGB")
        finally:
            for path in [tmp_path, resized_path]:
                if not path:
                    continue
                try:
                    Path(path).unlink(missing_ok=True)
                except Exception:
                    pass

    def _download_candidate_to_temp(self, url, source=None, deadline=None):
        source = source or {"name": urlparse(url).hostname or "image", "url": url}
        payload = self._download_provider_bytes(
            url,
            source=source,
            kind="image",
            max_bytes=MAX_IMAGE_BYTES,
            timeout=35,
            deadline=deadline,
        )
        self._raise_if_data_cancelled()
        temp_file = self._download_scratch_file()
        tmp_path = Path(temp_file.name)
        try:
            with temp_file:
                temp_file.write(payload)
                temp_file.flush()
            os.chmod(tmp_path, 0o600)
            return tmp_path
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def _download_scratch_file(self):
        """An open, uniquely named file in the plugin's own cache folder for one download; the
        caller removes it. The cache manager clears a ``.tmp`` file a stopped refresh left behind."""
        folder = self._cache_dir() / DOWNLOAD_SCRATCH_DIR
        folder.mkdir(parents=True, exist_ok=True)
        return tempfile.NamedTemporaryFile(delete=False, dir=folder, prefix="cover-", suffix=".tmp")

    def _image_exceeds_pi_safe_size(self, image_path):
        image_info = self._source_image_info(image_path)
        if not image_info:
            return False

        if image_info["pixels"] <= MAX_PI_SAFE_SOURCE_PIXELS:
            return False

        logger.info(
            "Skipping oversized magazine cover candidate for Pi-safe decode: %sx%s",
            image_info["width"],
            image_info["height"],
        )
        return True

    def _source_image_info(self, image_path):
        """The size and format in the file's header; no pixels are decoded."""
        try:
            with Image.open(image_path) as image:
                width, height = image.size
                image_format = (image.format or "").upper()
        except Exception:
            return None

        return {
            "width": width,
            "height": height,
            "pixels": width * height,
            "format": image_format,
        }

    def _downsample_to_pi_safe_image(self, image_path):
        image_info = self._source_image_info(image_path)
        if not image_info:
            raise RuntimeError("magazine cover header could not be read")
        original_size = (image_info["width"], image_info["height"])
        target_size = self._pi_safe_downsample_size(original_size)
        # A JPEG is decoded at the smallest scale that still covers the target.
        with safe_open_image(
            Path(image_path),
            limits=DOWNSAMPLE_SOURCE_LIMITS,
            draft_size=target_size,
        ) as image:
            if image.mode != "RGB":
                image = image.convert("RGB")
            image.thumbnail(target_size, RESAMPLING_FILTER)

            temp_file = self._download_scratch_file()
            resized_path = Path(temp_file.name)
            try:
                with temp_file:
                    image.save(temp_file, format="JPEG", quality=88)
                logger.info(
                    "Downsampled oversized magazine cover for Pi-safe decode: %sx%s -> %sx%s",
                    original_size[0],
                    original_size[1],
                    image.size[0],
                    image.size[1],
                )
                return resized_path
            except Exception:
                resized_path.unlink(missing_ok=True)
                raise

    def _pi_safe_downsample_size(self, size):
        width, height = max(1, int(size[0])), max(1, int(size[1]))
        pixels = width * height
        if pixels <= MAX_PI_SAFE_SOURCE_PIXELS:
            return width, height
        scale = (MAX_PI_SAFE_SOURCE_PIXELS / pixels) ** 0.5
        return max(1, int(width * scale)), max(1, int(height * scale))

    def _looks_like_cover(self, image, candidate):
        width, height = image.size
        if width < 160 or height < 160:
            return False
        ratio = max(width, height) / max(1, min(width, height))
        score = candidate.get("score", 0)
        if ratio >= 1.15 and max(width, height) >= 420:
            return True
        return score >= 80 and max(width, height) >= 300

    def _fit_cover(self, image, dimensions, settings, source=None):
        fit_mode = self._fit_mode(settings)
        image = ImageOps.exif_transpose(image).convert("RGB")

        if fit_mode == "cover":
            fitted = self._fit_cover_crop(image, dimensions)
            return self._with_source_label(fitted, source, settings)

        should_rotate = fit_mode in {"rotate_full", "rotate", "auto"} and image.height > image.width
        if should_rotate:
            image = image.rotate(90, expand=True)

        fitted = ImageOps.contain(image, dimensions, method=Image.LANCZOS)
        background = self._solid_background(dimensions, settings)
        x = (dimensions[0] - fitted.width) // 2
        y = (dimensions[1] - fitted.height) // 2
        background.paste(fitted, (x, y))
        return self._with_source_label(background, source, settings)

    def _fit_mode(self, settings):
        return str(settings.get("fitMode") or DEFAULT_FIT_MODE).strip().lower()

    def _fit_cover_triptych(self, source_covers, dimensions, settings, records=None):
        cover_images = [
            ImageOps.exif_transpose(cover["image"]).convert("RGB")
            for _source, cover in source_covers[:TRIPTYCH_COVER_COUNT]
        ]
        if records is None:
            records = [
                {**self._decorate_cover_metadata(source, cover), "source_name": (source or {}).get("name")}
                for source, cover in source_covers[:TRIPTYCH_COVER_COUNT]
            ]
        return self._gallery_page(cover_images, records, dimensions, settings)

    def _fit_cover_crop(self, image, dimensions):
        target_width, target_height = dimensions
        target_ratio = target_width / target_height
        image_ratio = image.width / image.height

        if image_ratio > target_ratio:
            crop_width = max(1, min(image.width, int(round(image.height * target_ratio))))
            title_focus = self._title_focus_region(image)
            if title_focus:
                x = self._crop_offset_for_focus(title_focus["center_x"], image.width, crop_width)
            else:
                x = max(0, (image.width - crop_width) // 2)
            crop_box = (x, 0, x + crop_width, image.height)
        else:
            crop_height = max(1, min(image.height, int(round(image.width / target_ratio))))
            y = self._masthead_crop_offset(image, crop_height)
            crop_box = (0, y, image.width, y + crop_height)

        cropped = image.crop(crop_box)
        return cropped.resize((target_width, target_height), Image.LANCZOS)

    def _masthead_crop_offset(self, image, crop_height):
        max_offset = max(0, image.height - crop_height)
        if max_offset == 0:
            return 0

        title_focus = self._title_focus_region(image)
        if title_focus:
            if title_focus["center_y"] <= crop_height * 0.45:
                return 0
            offset = int(round(title_focus["center_y"] - crop_height * 0.15))
            return max(0, min(max_offset, offset))

        return 0

    def _title_focus_region(self, image):
        sample = image.convert("L")
        sample.thumbnail((320, 320), Image.BILINEAR)
        if sample.width < 80 or sample.height < 80:
            return None

        edges = sample.filter(ImageFilter.FIND_EDGES)
        scan_height = max(1, int(sample.height * 0.68))
        window_height = max(18, min(scan_height, sample.height // 6))
        if window_height >= scan_height:
            return None

        step = max(4, window_height // 4)
        best = None
        best_score = 0.0

        for y in range(0, scan_height - window_height + 1, step):
            box = (0, y, sample.width, y + window_height)
            gray_region = sample.crop(box)
            edge_region = edges.crop(box)
            score = self._title_region_score(gray_region, edge_region, y, scan_height)
            if score > best_score:
                best_score = score
                best = {
                    "center_x": sample.width / 2,
                    "center_y": y + window_height / 2,
                    "score": score,
                }

        if not best or best_score < 42:
            return None

        return {
            "center_x": best["center_x"] * image.width / sample.width,
            "center_y": best["center_y"] * image.height / sample.height,
            "score": best_score,
        }

    def _title_region_score(self, gray_region, edge_region, y, scan_height):
        area = max(1, gray_region.width * gray_region.height)
        gray_hist = gray_region.histogram()
        edge_hist = edge_region.histogram()
        dark_ratio = sum(gray_hist[:90]) / area
        light_ratio = sum(gray_hist[200:]) / area
        edge_ratio = sum(edge_hist[32:]) / area
        edge_mean = ImageStat.Stat(edge_region).mean[0]
        contrast = ImageStat.Stat(gray_region).stddev[0]
        coverage = self._title_region_horizontal_coverage(gray_region, edge_region)
        top_bias = 1 - min(1.0, y / max(1, scan_height))

        score = (
            edge_mean * 1.35
            + contrast * 0.65
            + min(42.0, dark_ratio * 120)
            + min(30.0, edge_ratio * 260)
            + coverage * 34
            + top_bias * 12
        )

        if dark_ratio > 0.92 or light_ratio > 0.98:
            score *= 0.45
        if dark_ratio < 0.025 and edge_ratio < 0.035:
            score *= 0.55
        return score

    def _title_region_horizontal_coverage(self, gray_region, edge_region):
        segments = 8
        active = 0
        for index in range(segments):
            left = int(round(index * gray_region.width / segments))
            right = int(round((index + 1) * gray_region.width / segments))
            if right <= left:
                continue
            box = (left, 0, right, gray_region.height)
            gray_slice = gray_region.crop(box)
            edge_slice = edge_region.crop(box)
            area = max(1, gray_slice.width * gray_slice.height)
            dark_ratio = sum(gray_slice.histogram()[:90]) / area
            edge_ratio = sum(edge_slice.histogram()[32:]) / area
            if dark_ratio > 0.055 or edge_ratio > 0.04:
                active += 1
        return active / segments

    def _crop_offset_for_focus(self, focus_coord, full_size, crop_size):
        max_offset = max(0, full_size - crop_size)
        if max_offset == 0:
            return 0
        offset = int(round(focus_coord - crop_size / 2))
        return max(0, min(max_offset, offset))

    def _with_source_label(self, image, source, settings):
        if self._content_mode(settings) == "comprehensive" and str(
            settings.get("overlayMode") or "none"
        ).strip().lower() == "none":
            return image
        if str(settings.get("showSourceLabel", "true")).lower() in {"false", "0", "off", "no"}:
            return image

        label = str((source or {}).get("name") or "").strip()
        if not label:
            return image

        image = image.copy()
        draw = ImageDraw.Draw(image)
        width, height = image.size
        max_label_width = max(120, int(width * 0.58))
        font_size = max(16, min(width, height) // 22)
        font = self._fallback_font(font_size, bold=True)
        while font_size > 12 and draw.textlength(label.upper(), font=font) > max_label_width:
            font_size -= 1
            font = self._fallback_font(font_size, bold=True)
        text = self._fit_text(draw, label.upper(), font, max_label_width)
        bbox = draw.textbbox((0, 0), text, font=font)
        text_w = bbox[2] - bbox[0]
        text_h = bbox[3] - bbox[1]
        pad_x = max(8, width // 80)
        pad_y = max(5, height // 96)
        x = max(8, width // 70)
        y = height - text_h - pad_y * 2 - max(8, height // 70)
        box = (x, y, x + text_w + pad_x * 2, y + text_h + pad_y * 2)
        draw.rectangle(box, fill="white", outline="black", width=1)
        draw.text((x + pad_x, y + pad_y - bbox[1]), text, fill="black", font=font)
        return image

    def _fallback_image(self, dimensions, title, subtitle):
        image = Image.new("RGB", dimensions, "white")
        draw = ImageDraw.Draw(image)
        width, height = dimensions
        border = max(12, min(width, height) // 24)
        draw.rectangle((border, border, width - border, height - border), outline="black", width=3)
        draw.line((border, height // 2, width - border, height // 2), fill=(180, 180, 180), width=2)

        title_font = self._fallback_font(max(28, width // 12), bold=True)
        subtitle_font = self._fallback_font(max(18, width // 24))
        self._draw_centered(draw, title, width // 2, height // 2 - 46, title_font, "black")
        self._draw_centered(draw, subtitle, width // 2, height // 2 + 24, subtitle_font, (70, 70, 70))
        return image

    def _fallback_font(self, size, bold=False):
        return get_base_ui_font(int(size), bold=bool(bold))

    def _draw_centered(self, draw, text, x, y, font, fill):
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text(
            (x - (bbox[2] - bbox[0]) // 2, y - (bbox[3] - bbox[1]) // 2),
            text,
            font=font,
            fill=fill,
        )

    def _fit_text(self, draw, text, font, max_width):
        if draw.textlength(text, font=font) <= max_width:
            return text

        candidate = text
        while candidate and draw.textlength(candidate, font=font) > max_width:
            candidate = candidate[:-1].rstrip()
        return candidate or text[:1]

    def _solid_background(self, dimensions, settings):
        color = (settings.get("backgroundColor") or "white").lower()
        base_color = (0, 0, 0) if color == "black" else (255, 255, 255)
        return Image.new("RGB", dimensions, base_color)

    def _read_cached_cover(self, source, dimensions):
        meta_path = self._cache_meta_path(source, dimensions)
        try:
            if not meta_path.is_file():
                return None
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            fetched_at = datetime.fromisoformat(meta.get("fetched_at"))
            if fetched_at.tzinfo is None:
                fetched_at = fetched_at.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) - fetched_at > IMAGE_CACHE_TTL:
                return None
            image_path = Path(meta.get("image_path") or "")
            if not image_path.is_file():
                return None
            if self._image_exceeds_pi_safe_size(image_path):
                return None
            loaded = self.image_loader.from_file(str(image_path), dimensions, resize=False)
            if not loaded:
                return None
            cover = {
                "image": loaded,
                "image_url": meta.get("image_url"),
                "page_url": meta.get("page_url"),
                "title": meta.get("title"),
                "fetched_at": fetched_at.isoformat(),
            }
            cover.update({key: meta[key] for key in SHOP_FACT_KEYS if meta.get(key) not in (None, "")})
            return cover
        except Exception as exc:
            logger.warning("Could not read cached magazine cover for %s: %s", source["name"], exc)
            return None

    def _write_cached_cover(self, source, dimensions, cover):
        if not _PERSISTENT_WRITES_ENABLED.get():
            return
        meta_path = self._cache_meta_path(source, dimensions)
        image_path = meta_path.with_suffix(".jpg")
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            cover["image"].save(image_path, quality=92)
            meta = {
                "source": source,
                "image_url": cover.get("image_url"),
                "page_url": cover.get("page_url"),
                "title": cover.get("title"),
                "image_path": str(image_path),
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                **{key: cover[key] for key in SHOP_FACT_KEYS if cover.get(key) not in (None, "")},
            }
            meta_path.write_text(
                json.dumps(meta, ensure_ascii=True, separators=(",", ":")), encoding="utf-8"
            )
        except Exception as exc:
            logger.warning("Could not cache magazine cover for %s: %s", source["name"], exc)

    def _remember_success(self, source, cover):
        self._remember_successes([(source, cover)])

    def _remember_successes(self, source_covers):
        source_covers = list(source_covers or [])
        if not source_covers:
            return

        first_source, first_cover = source_covers[0]
        state = self._read_state()
        source_ids = [self._source_id(source) for source, _cover in source_covers]
        state["last_source"] = first_source.get("name")
        state["last_source_id"] = source_ids[0]
        state["last_sources"] = [source.get("name") for source, _cover in source_covers]
        state["last_source_ids"] = source_ids
        state["last_page_url"] = first_cover.get("page_url")
        state["last_image_url"] = first_cover.get("image_url")
        state["last_title"] = first_cover.get("title")
        state["last_page_urls"] = [cover.get("page_url") for _source, cover in source_covers if cover.get("page_url")]
        state["last_image_urls"] = [cover.get("image_url") for _source, cover in source_covers if cover.get("image_url")]
        state["last_displayed_at"] = datetime.now(timezone.utc).isoformat()
        if isinstance(state.get("random_queue"), list):
            source_id_set = set(source_ids)
            state["random_queue"] = [
                queued_id for queued_id in state["random_queue"] if queued_id not in source_id_set
            ]
        self._write_state(state)

    def _remember_failure(self, source):
        state = self._read_state()
        queue = state.get("random_queue")
        if not isinstance(queue, list):
            return

        source_id = self._source_id(source)
        updated_queue = [queued for queued in queue if queued != source_id]
        if updated_queue == queue:
            return

        state["random_queue"] = updated_queue
        self._write_state(state)

    def _state_path(self):
        return self._cache_dir() / "rotation_state.json"

    def _cache_meta_path(self, source, dimensions):
        key = hashlib.sha256(
            f"{COVER_CACHE_VERSION}|{source['name']}|{source['url']}|{dimensions[0]}x{dimensions[1]}".encode("utf-8")
        ).hexdigest()[:20]
        safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", source["name"]).strip("_") or "source"
        return self._cache_dir() / "covers" / f"{safe_name}_{key}.json"

    def _cache_dir(self):
        return self.cache_dir(env_var="INKYPI_MAGAZINE_COVERS_CACHE", leaf=".magazine_covers_cache", create=False)

    def _prune_stale_cover_cache_files(self):
        if not _PERSISTENT_WRITES_ENABLED.get():
            return 0
        covers_dir = self._cache_dir() / "covers"
        if not covers_dir.is_dir():
            return 0

        cutoff = self._now_utc() - COVER_CACHE_FILE_RETENTION
        removed = 0
        try:
            resolved_covers_dir = covers_dir.resolve()
        except Exception:
            resolved_covers_dir = covers_dir

        for meta_path in covers_dir.glob("*.json"):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                fetched_at = self._parse_datetime(meta.get("fetched_at"))
                if not fetched_at:
                    fetched_at = datetime.fromtimestamp(meta_path.stat().st_mtime, timezone.utc)
                if fetched_at >= cutoff:
                    continue

                image_path = Path(meta.get("image_path") or meta_path.with_suffix(".jpg"))
                try:
                    image_parent = image_path.resolve().parent
                except Exception:
                    image_parent = image_path.parent
                if image_parent != resolved_covers_dir:
                    image_path = meta_path.with_suffix(".jpg")

                for cache_path in (meta_path, image_path):
                    if cache_path.is_file():
                        cache_path.unlink()
                        removed += 1
            except Exception as exc:
                logger.warning("Could not prune stale magazine cover cache %s: %s", meta_path, exc)
        return removed

    def _read_state(self):
        self._prune_stale_cover_cache_files()
        path = self._state_path()
        try:
            if path.is_file():
                state = json.loads(path.read_text(encoding="utf-8"))
                legacy_saved_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                return self._prune_stale_cover_pool_state(state, legacy_saved_at=legacy_saved_at)
        except Exception as exc:
            logger.warning("Could not read Magazine Covers state %s: %s", path, exc)
        return {}

    def _write_state(self, state):
        if not _PERSISTENT_WRITES_ENABLED.get():
            return
        state = self._prune_stale_cover_pool_state(state)
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(state, ensure_ascii=True, separators=(",", ":"))
        tmp = path.with_suffix(path.suffix + ".tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            path.write_text(text, encoding="utf-8")
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

    def _prune_stale_cover_pool_state(self, state, legacy_saved_at=None):
        if not isinstance(state, dict):
            return {}

        pruned = dict(state)
        if self._pool_timestamp_is_stale(pruned.get("random_pool_saved_at") or legacy_saved_at):
            for key in ("random_queue", "random_source_ids", "random_pool_saved_at"):
                pruned.pop(key, None)

        if self._pool_timestamp_is_stale(pruned.get("daily_library_refreshed_at") or legacy_saved_at):
            for key in (
                "daily_library_source_ids",
                "daily_library_queue",
                "daily_library_next_index",
                "daily_library_refreshed_at",
                "daily_library_day_key",
                "daily_library_dimensions",
                "daily_library_pool_key",
                "daily_library_version",
            ):
                pruned.pop(key, None)

        return pruned

    def _pool_timestamp_is_stale(self, value):
        if isinstance(value, datetime):
            saved_at = value
        else:
            saved_at = self._parse_datetime(value)

        if not saved_at:
            return False
        if saved_at.tzinfo is None:
            saved_at = saved_at.replace(tzinfo=timezone.utc)

        return self._now_utc() - saved_at.astimezone(timezone.utc) > RANDOM_COVER_POOL_TTL

    def _pool_key(self, sources):
        raw = "|".join([ROTATION_STATE_VERSION] + [self._source_id(source) for source in sources])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _source_id(self, source):
        explicit = str((source or {}).get("source_id") or "").strip()
        if explicit:
            return explicit[:600]
        return f"{source['name']}|{source['url']}"

    def _daily_library_refresh_interval(self, settings):
        if str((settings or {}).get("contentMode") or "").strip().lower() == "comprehensive":
            return self._latest_refresh_interval(settings)
        try:
            hours = float(settings.get("libraryRefreshHours") or 0)
        except (TypeError, ValueError):
            hours = 0
        if hours <= 0 or hours == LEGACY_DAILY_LIBRARY_REFRESH_HOURS:
            return DAILY_LIBRARY_REFRESH_INTERVAL
        return timedelta(hours=max(1.0, hours))

    def _parse_datetime(self, value):
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    def _now_utc(self):
        return datetime.now(timezone.utc)

    def _safe_int(self, value, default):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default


def _setting_enabled(value):
    return value is True or str(value).lower() in {"1", "true", "on", "yes"}


def _clean_text(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()
