from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
from utils.fonts import load_font

from plugins.base_plugin import cover_gallery
from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.parallel_image_stage import prepare_local_bank_images
from plugins.base_plugin.presentation import (
    PresentationMode,
    PresentationPreparation,
    get_presentation_instance_uuid,
)
from plugins.base_plugin.render_provenance import SourceProvenance, attach_source_provenance
from plugins.base_plugin.theme_presentation import apply_media_theme_chrome
from plugins.context_cache import write_context
from plugins.daily_art.presentation_bank import (
    READY_TARGET,
    REFILL_THRESHOLD,
    DailyArtPresentationBank,
    instance_profile_fingerprint,
    read_bounded_json_object,
    settings_fingerprint,
    settings_key,
    validate_provider_media_target,
)
from runtime.long_task_executor import current_task_context
from runtime.refresh_contracts import TaskCancelled, TaskDeadlineExceeded
from security.ssrf import get_ssrf_policy
from utils.atomic_file import atomic_write_bytes
from utils.app_utils import DEFAULT_FONT_FAMILY, get_available_font_names, get_font
from utils.image_utils import text_width
from utils.http_client import get_http_client
from utils.safe_image import ImageLimits, safe_open_image

logger = logging.getLogger(__name__)

PLUGIN_ID = "daily_art"
CACHE_SCHEMA_VERSION = "daily-art-cache-v2"
STATE_SCHEMA_VERSION = "daily-art-state-v1"
DEFAULT_TIMEZONE = "America/Los_Angeles"
DEFAULT_FONT = DEFAULT_FONT_FAMILY
DEFAULT_LAYOUT_MODE = "auto_gallery"
DEFAULT_GALLERY_COUNT = 3
DEFAULT_BACKGROUND_STYLE = "gallery_decor"
GALLERY_LAYOUT_MODES = {"auto_gallery", "gallery"}
DAILY_ART_DECOR_PATH = Path(__file__).with_name("assets") / "daily_art_decor_800x480.png"
DAILY_ART_RENDER_STYLE_VERSION = "daily-art-gallery-v3"
# The gallery's accent: the label numbers, date chips and timeline markers.
DAILY_ART_ACCENT = (0, 70, 200)
DAILY_ART_TITLE = "DAILY ART"
DEFAULT_SOURCES = ("met", "artic", "cleveland", "vam", "smk", "jpsearch", "artsmia", "rumsey", "cooperhewitt", "europeana",
                   "harvard")
# The open collections that need no key; Europeana and Harvard need one each.
OPEN_SOURCES = ("met", "artic", "cleveland", "vam", "smk", "jpsearch", "artsmia", "rumsey", "cooperhewitt")
DEFAULT_QUERY_TERMS = (
    "painting",
    "portrait",
    "landscape",
    "still life",
    "impressionism",
    "japanese print",
    "watercolor",
    "drawing",
    "flowers",
    "night",
    "river",
    "garden",
    "rembrandt",
    "vermeer",
    "monet",
    "hokusai",
)

# /v1/search was retired on 2026-10-01. /v1.1/search is paginated and only
# serves the first 10,000 results (offset + limit must stay within the window).
MET_SEARCH_URL = "https://collectionapi.metmuseum.org/public/collection/v1.1/search"
MET_SEARCH_WINDOW = 10_000
MET_SEARCH_PAGE_SIZE = 100
MET_OBJECT_URL = "https://collectionapi.metmuseum.org/public/collection/v1/objects/{object_id}"
ARTIC_SEARCH_URL = "https://api.artic.edu/api/v1/artworks/search"
ARTIC_IIIF_BASE_URL = "https://www.artic.edu/iiif/2"
EUROPEANA_SEARCH_URL = "https://api.europeana.eu/record/v2/search.json"
HARVARD_OBJECT_URL = "https://api.harvardartmuseums.org/object"
# Keyless open-access collections: the Cleveland Museum of Art (CC0), the V&A and SMK (public domain).
CLEVELAND_SEARCH_URL = "https://openaccess-api.clevelandart.org/api/artworks/"
VAM_SEARCH_URL = "https://api.vam.ac.uk/v2/objects/search"
VAM_IMAGE_SIZE = "full/!1200,1200/0/default.jpg"
SMK_SEARCH_URL = "https://api.smk.dk/api/v1/art/search/"
# Three themed keyless collections, each its own subject whatever the page's search term:
# ukiyo-e through Japan Search (pictures whose record states open rights: ColBase's are CC BY),
# the Minneapolis Institute of Art's public-domain Chinese works (its search answers a random
# set), and antique maps from the David Rumsey Map Collection (maps to RUMSEY_LATEST_YEAR, whose
# originals are out of copyright; the collection licenses its scans CC BY-NC-SA).
JAPAN_SEARCH_URL = "https://jpsearch.go.jp/api/item/search/jps-cross"
JAPAN_SEARCH_KEYWORD, JAPAN_SEARCH_ROWS, JAPAN_SEARCH_DEPTH = "浮世絵", 30, 600
JAPAN_SEARCH_RIGHTS = {"pdm": "Public Domain", "cc0": "CC0", "ccby": "CC BY"}
MIA_SEARCH_URL = "https://search.artsmia.org/random/art"
MIA_QUERY = 'image:valid rights_type:"Public Domain" country:China'
MIA_IMAGE_URL = "https://{shard}.api.artsmia.org/800/{id}.jpg"
RUMSEY_SEARCH_URL = "https://www.davidrumsey.com/luna/servlet/as/search"
RUMSEY_QUERIES = ("San Francisco", "California", "China")
RUMSEY_ROWS, RUMSEY_DEPTH, RUMSEY_LATEST_YEAR = 24, 480, 1925
RUMSEY_RIGHTS = "Public Domain · image CC BY-NC-SA, David Rumsey Map Collection"
# Cooper Hewitt, Smithsonian Design Museum (no key): one page of one of these searches of its
# GraphQL catalogue (the search's arguments, the pages it has), kept to the works with a picture
# the museum marks CC0. Design on paper and cloth: prints, textile and other designs, landscape
# drawings, wallpapers, posters (few of its posters are CC0).
COOPER_HEWITT_URL = "https://api.cooperhewitt.org/"
COOPER_HEWITT_SEARCHES = (
    ('name:"Print", country:"Japan"', 8), ('title:"textile"', 8), ('title:"design for"', 8),
    ('department:"Drawings, Prints, and Graphic Design Department", title:"landscape"', 8),
    ('name:"Sidewall"', 8), ('title:"poster"', 4), ('name:"Textile", country:"China"', 1))
COOPER_HEWITT_QUERY = ("{ object(hasImages:true, size:60, page:%d, %s) { id collectionsOnlineId title name date "
                       "maker { summary } medium geography measurements description multimedia } }")
COOPER_HEWITT_MIN_SIDE = 800
COLLECTION_FRESH_SECONDS = 24 * 60 * 60
COLLECTION_USABLE_SECONDS = 7 * COLLECTION_FRESH_SECONDS
COLLECTION_MAX_BYTES = 300 * 1024
# Leave enough time after the catalogue request for the selected artwork images and rendering.
COLLECTION_MIN_REMAINING_SECONDS = 24

REQUEST_HEADERS = {
    "User-Agent": "InkyPi DailyArt/1.0",
    "Accept": "application/json,text/plain;q=0.9,*/*;q=0.8",
}
IMAGE_HEADERS = {
    "User-Agent": "InkyPi DailyArt/1.0",
    "Accept": "image/jpeg,image/png,image/webp,image/*;q=0.8,*/*;q=0.5",
}
MAX_MEDIA_REDIRECTS = 4
ARTIC_HEADERS = {
    **REQUEST_HEADERS,
    "AIC-User-Agent": "InkyPi DailyArt",
}

EUROPEANA_ENV_KEYS = (
    "EUROPEANA_API_KEY",
    "EUROPEANA_KEY",
    "EUROPEANA_WSKEY",
    "EUROPEANA_APIKEY",
    "EUROPEANA_PERSONAL_API_KEY",
    "Europeana_API_Key",
    "Europeana",
    "Europeana_Key",
    "EuropeanaApiKey",
    "EUROPEANA",
)
HARVARD_ENV_KEYS = (
    "HARVARD_ART_MUSEUMS_API_KEY",
    "HARVARD_ART_MUSEUM_API_KEY",
    "HARVARD_ART_MUSEUMS_KEY",
    "HARVARD_ART_MUSEUM_KEY",
    "HARVARD_ART_API_KEY",
    "HARVARD_API_KEY",
    "Harvard_Art_Museums_Key",
    "Harvard_Art_Museum_Key",
    "Harvard_Art_Museums_API_Key",
    "Harvard_Art_Museum_API_Key",
    "Harvard_Art_Key",
    "HarvardArtMuseums",
    "HAM_API_KEY",
    "Harverd_Key",
    "Harvard",
    "HARVARD",
)

RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS
NEAREST = getattr(Image, "Resampling", Image).NEAREST
# The gallery page's own wordmark (GPT Image 2.5; assets/gallery_wordmark.source.json).
GALLERY_WORDMARK_PATH = Path(__file__).with_name("assets") / "gallery_wordmark.png"


@dataclass
class ArtworkCandidate:
    source: str
    source_label: str
    artwork_id: str
    title: str
    artist: str = ""
    date: str = ""
    medium: str = ""
    museum: str = ""
    rights: str = ""
    image_url: str = ""
    page_url: str = ""
    culture: str = ""
    # What the museum's own record adds (each "" when it says nothing): the artist's life years
    # ("1853–1890"), the work's size in centimetres, the gallery it hangs in today ("822", or
    # ON_VIEW when on view without a number), "1" for a museum highlight, and a line about it
    # (Cleveland's "did you know", the AIC's short description, the Met's subject tags).
    lifespan: str = ""
    dimensions: str = ""
    gallery: str = ""
    highlight: str = ""
    note: str = ""


# A work on view in a gallery the museum does not number.
ON_VIEW = "展出中"
# The Cleveland Museum of Art answers 413 KB for 36 full records: only the fields the page uses.
CLEVELAND_FIELDS = ("id,title,creators,creation_date,technique,type,culture,department,url,images,"
                    "did_you_know,current_location,measurements,is_highlight")
# The badges on a label's last line: on view (emerald) and a museum highlight (crimson), day and night.
ON_VIEW_FILL = {False: (5, 150, 105), True: (16, 185, 129)}
HIGHLIGHT_FILL = {False: (200, 30, 50), True: (232, 72, 92)}


class DailyArt(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = False
        params["default_query_terms"] = ", ".join(DEFAULT_QUERY_TERMS)
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    def generate_image(self, settings, device_config):
        settings = settings or {}
        cadence = self._rotation_cadence(settings)
        if get_presentation_instance_uuid(settings) is None:
            return self._generate_stateless_preview(settings, device_config)
        if cadence == "every_refresh":
            return self._generate_banked_image(settings, device_config)
        return self._generate_bucketed_image(settings, device_config)

    def _generate_bucketed_image(self, settings, device_config):
        dimensions = self._display_dimensions(device_config)
        now = self._now_for_device(device_config)
        rotation_key = self._rotation_key(now, settings)
        cache_key = self._cache_key(settings, dimensions, rotation_key)
        cache = self._read_daily_cache()

        force_refresh = _enabled(settings.get("forceRefresh"), default=False) or _enabled(
            settings.get("force_refresh"),
            default=False,
        )
        if (
            cache.get("schema") == CACHE_SCHEMA_VERSION
            and cache.get("cache_key") == cache_key
            and not force_refresh
        ):
            image = self._cached_art_image(self._themed_cache(cache, self._gallery_dark(settings)))
            if image is not None:
                logger.info("Using cached DailyArt image for %s", rotation_key)
                self._write_art_context(cache.get("artworks") or cache.get("artwork") or {}, now, settings)
                return attach_source_provenance(image, SourceProvenance.FRESH_CACHE)

        self._prune_cache_files()
        state = self._read_state()
        candidates = self._candidate_pool(settings, device_config, now)
        ordered = self._candidate_order(candidates, state, rotation_key)
        attempt_limit = _bounded_int(settings.get("maxAttempts"), 10, 1, 40)
        layout_mode = self._layout_mode(settings)
        gallery_count = self._gallery_count(settings)
        gallery_selection = []
        landscape_fallback = None
        errors = []

        for candidate in ordered[:attempt_limit]:
            try:
                source_image = self._download_image_preview(
                    candidate.image_url,
                    dimensions,
                    self._media_download_settings(settings, candidate.source),
                )
                if not source_image:
                    raise RuntimeError("image could not be downloaded")

                if layout_mode == "single":
                    return self._save_artwork_render(
                        [(candidate, source_image)],
                        "single",
                        dimensions,
                        settings,
                        state,
                        rotation_key,
                        cache_key,
                        now,
                    )

                if layout_mode == "gallery" or self._is_portrait_art(source_image):
                    gallery_selection.append((candidate, source_image))
                    if len(gallery_selection) >= gallery_count:
                        return self._save_artwork_render(
                            gallery_selection,
                            "gallery",
                            dimensions,
                            settings,
                            state,
                            rotation_key,
                            cache_key,
                            now,
                        )
                    continue

                if landscape_fallback is None:
                    landscape_fallback = (candidate, source_image)
            except TaskCancelled:
                raise
            except Exception as exc:
                errors.append(f"{candidate.artwork_id}: {exc}")
                logger.warning("DailyArt candidate failed for %s: %s", candidate.artwork_id, exc)

        if gallery_selection:
            return self._save_artwork_render(
                gallery_selection,
                "gallery",
                dimensions,
                settings,
                state,
                rotation_key,
                cache_key,
                now,
            )

        if landscape_fallback:
            return self._save_artwork_render(
                [landscape_fallback],
                "single",
                dimensions,
                settings,
                state,
                rotation_key,
                cache_key,
                now,
            )

        logger.warning("DailyArt exhausted candidates: %s", "; ".join(errors[-4:]))
        return self._recovery_image(self._themed_cache(cache, self._gallery_dark(settings)), dimensions)

    def kept_theme_picture(self, settings, device_config, theme_mode):
        """The day's works on the other theme's wall, for a theme change between two refreshes."""
        settings = {**(settings or {}), "_inkypi_theme": {"mode": theme_mode}}
        if self._rotation_cadence(settings) == "every_refresh":
            return None
        cache = self._read_daily_cache()
        rotation_key = self._rotation_key(self._now_for_device(device_config), settings)
        if (cache.get("schema") != CACHE_SCHEMA_VERSION or not isinstance(cache.get("images"), dict)
                or cache.get("cache_key") != self._cache_key(
                    settings, self._display_dimensions(device_config), rotation_key)):
            return None
        image = self._cached_art_image(self._themed_cache(cache, self._gallery_dark(settings)))
        return None if image is None else attach_source_provenance(image, SourceProvenance.FRESH_CACHE)

    @staticmethod
    def _themed_cache(cache, dark):
        """The record with the picture of one theme; a record of an earlier release has only one."""
        images = cache.get("images")
        if not isinstance(images, dict):
            return cache
        return {**cache, "image_path": images.get("night" if dark else "day")}

    @staticmethod
    def _cached_art_image(cache):
        path = cache.get("image_path")
        if isinstance(path, (str, Path)) and path:
            try:
                with safe_open_image(path) as source:
                    return source.convert("RGB")
            except (OSError, ValueError, SyntaxError) as exc:
                logger.warning("Unreadable DailyArt image (%s)", type(exc).__name__)
        return None

    def _recovery_image(self, cache, dimensions):
        image = self._cached_art_image(cache)
        if image is not None:
            image.info["inkypi_skip_cache"] = True
            return attach_source_provenance(image, SourceProvenance.STALE_CACHE)
        return self._fallback_image(dimensions, "Daily Art", "No museum scan available")

    def _generate_stateless_preview(self, settings, device_config):
        dimensions = self._display_dimensions(device_config)
        now = self._now_for_device(device_config)
        candidates = self._candidate_pool(settings, device_config, now)
        ordered = self._candidate_order(
            candidates,
            {"schema": STATE_SCHEMA_VERSION, "buckets": {}},
            self._rotation_key(now, settings),
        )
        selected, layout, errors = self._select_downloaded_artworks(
            ordered,
            dimensions,
            settings,
        )
        if selected:
            return self._render_selected_artworks(selected, layout, dimensions, settings)
        logger.warning("DailyArt stateless preview failed: %s", "; ".join(errors[-4:]))
        return self._fallback_image(dimensions, "Daily Art", "No museum scan available")

    def _generate_banked_image(self, settings, device_config):
        dimensions = self._display_dimensions(device_config)
        now = self._now_for_device(device_config)
        date_key = now.strftime("%Y-%m-%d")
        self._prune_cache_files()
        bank = self._presentation_bank(settings, dimensions, date_key, device_config)
        document, profile = bank.load_for_data()

        protected_changed = False
        for protected in bank.protected_records(profile):
            try:
                bank.load_media(protected)
            except RuntimeError as media_error:
                try:
                    recovered = self._download_image_preview(
                        protected["image_url"],
                        dimensions,
                        self._media_download_settings(settings, protected.get("source")),
                    )
                    if recovered is None:
                        raise RuntimeError("DailyArt exact media recovery returned no image")
                    bank.recover_media(profile, protected, recovered)
                    protected_changed = True
                except Exception as recovery_error:
                    raise RuntimeError("DailyArt protected media recovery failed") from recovery_error
                logger.info(
                    "Recovered exact protected DailyArt media for %s after: %s",
                    protected.get("artwork_id"),
                    media_error,
                )
        if protected_changed:
            bank.save(document)

        ready = bank.ready_records(profile, prune=True)
        force_refresh = _enabled(settings.get("forceRefresh"), default=False) or _enabled(
            settings.get("force_refresh"),
            default=False,
        )
        live_record_keys = set()
        provider_attempted = False
        provider_attempted_at = None
        provider_status = None
        if len(ready) < REFILL_THRESHOLD:
            profile["refill_in_progress"] = True
        if force_refresh or (
            profile.get("refill_in_progress") is True and len(ready) < READY_TARGET
        ):
            provider_attempted = True
            provider_attempted_at = datetime.now(timezone.utc).isoformat()
            try:
                candidates = self._candidate_pool(settings, device_config, now)
            except Exception:
                profile["last_provider_attempt_at"] = provider_attempted_at
                profile["last_provider_status"] = "error"
                bank.save(document)
                raise
            provider_status = "success" if candidates else "empty"
            ordered = self._candidate_order(
                candidates,
                {"schema": STATE_SCHEMA_VERSION, "buckets": {}},
                date_key,
            )
            existing_ids = {record["artwork_id"] for record in profile["records"]}
            existing_urls = {record["image_url"] for record in profile["records"]}
            attempt_limit = _bounded_int(settings.get("maxAttempts"), 10, 1, 40)
            attempts = 0
            ingested = 0
            provider_had_error = False
            full_force_refresh = force_refresh and len(ready) >= READY_TARGET
            for candidate in ordered:
                if attempts >= attempt_limit:
                    break
                if full_force_refresh and ingested >= 1:
                    break
                if not full_force_refresh and len(ready) >= READY_TARGET:
                    break
                if candidate.artwork_id in existing_ids or candidate.image_url in existing_urls:
                    continue
                attempts += 1
                try:
                    source_image = self._download_image_preview(
                        candidate.image_url,
                        dimensions,
                        self._media_download_settings(settings, candidate.source),
                    )
                    if source_image is None:
                        continue
                    record = bank.ingest(profile, asdict(candidate), source_image)
                except TaskCancelled:
                    raise
                except Exception as exc:
                    provider_had_error = True
                    logger.warning("DailyArt bank candidate failed for %s: %s", candidate.artwork_id, exc)
                    continue
                existing_ids.add(record["artwork_id"])
                existing_urls.add(record["image_url"])
                ready.append(record)
                live_record_keys.add(record["record_key"])
                ingested += 1
            if not ingested and provider_had_error:
                provider_status = "error"
        if profile.get("refill_in_progress") is True:
            profile["refill_in_progress"] = len(ready) < READY_TARGET
        if provider_attempted:
            profile["last_provider_attempt_at"] = provider_attempted_at
            profile["last_provider_status"] = provider_status or "empty"

        bank.save(document)
        ready = bank.ready_records(profile, prune=True)
        if not ready:
            return self._recovery_image(self._read_daily_cache(), dimensions)

        current = bank.ensure_current(
            document,
            profile,
            ready,
            self._layout_mode(settings),
            self._gallery_count(settings),
        )
        image = self._render_bank_selection(bank, profile, current, dimensions, settings)
        self._write_banked_output_cache(image, bank, profile, current, settings, now)
        provenance = (
            SourceProvenance.LIVE
            if set(current.get("record_keys") or []).intersection(live_record_keys)
            else SourceProvenance.FRESH_CACHE
        )
        if force_refresh and provider_status == "error":
            provenance = SourceProvenance.STALE_CACHE
            image.info["inkypi_skip_cache"] = True
        return attach_source_provenance(image, provenance)

    def presentation_mode(self, settings):
        if self._rotation_cadence(settings or {}) == "every_refresh":
            return PresentationMode.PREPARED_BANK
        return PresentationMode.NO_CHANGE

    def prepare_presentation(
        self,
        settings,
        device_config,
        *,
        request,
        resolved_theme_context,
    ):
        settings = settings or {}
        if self.presentation_mode(settings) is PresentationMode.NO_CHANGE:
            return PresentationPreparation(
                request_id=request.request_id,
                image=None,
                changed=False,
            )
        dimensions = self._display_dimensions(device_config)
        now = self._now_for_device(device_config)
        bank = self._presentation_bank(
            settings,
            dimensions,
            now.strftime("%Y-%m-%d"),
            device_config,
        )
        document, profile = bank.load_warm()
        committed_origin = bank.apply_trusted_origin(document, profile, request)
        if committed_origin:
            self._write_art_context(
                committed_origin,
                _datetime_or_utc(request.requested_at),
                settings,
            )
        ready = bank.ready_records(profile, prune=False)
        pending = bank.pending_for_request(profile, request.request_id)
        if pending is None:
            selection = bank.choose_selection(
                document,
                profile,
                ready,
                self._layout_mode(settings),
                self._gallery_count(settings),
            )
        else:
            selection = pending
        image = self._render_bank_selection(
            bank,
            profile,
            selection,
            dimensions,
            settings,
            use_bound_image_stage=True,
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
        settings = settings or {}
        instance_uuid = get_presentation_instance_uuid(settings)
        if instance_uuid is None:
            raise RuntimeError("DailyArt receipt reconciliation requires trusted instance identity")
        bank = self._presentation_bank_for_receipt(instance_uuid, receipt.request_id)
        if bank is None:
            return None
        document, profile = bank.load_receipt_profile(receipt.request_id)
        committed = bank.reconcile_receipt(document, profile, receipt)
        if committed:
            self._write_art_context(
                committed,
                _datetime_or_utc(receipt.committed_at),
                settings,
            )
        return None

    def _presentation_bank(self, settings, dimensions, date_key, device_config):
        instance_uuid = get_presentation_instance_uuid(settings)
        if instance_uuid is None:
            raise RuntimeError("DailyArt presentation bank requires trusted instance identity")
        enabled_sources = self._enabled_sources(settings, device_config)
        base_fingerprint = settings_fingerprint(
            settings,
            dimensions,
            date_key,
            enabled_sources,
        )
        fingerprint = instance_profile_fingerprint(base_fingerprint, instance_uuid)
        return DailyArtPresentationBank(
            self._presentation_state_path(),
            self._presentation_media_dir(),
            fingerprint=fingerprint,
            base_fingerprint=base_fingerprint,
            profile_settings_key=settings_key(settings, enabled_sources),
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
            return DailyArtPresentationBank(
                state_path,
                self._presentation_media_dir(),
                fingerprint=fingerprint,
                base_fingerprint=profile.get("settings_fingerprint"),
                profile_settings_key=profile.get("settings_key"),
                instance_uuid=instance_uuid,
                date_key=profile.get("date_key") or pending.get("date_key"),
            )
        return None

    def _render_bank_selection(
        self,
        bank,
        profile,
        selection,
        dimensions,
        settings,
        *,
        use_bound_image_stage=False,
        expected_instance_uuid=None,
    ):
        selected = bank.selection_records(
            profile,
            selection,
            load_media=not use_bound_image_stage,
        )
        staged = None
        if (
            use_bound_image_stage
            and expected_instance_uuid
            and len(selected) > 1
        ):
            staged = prepare_local_bank_images(
                plugin_id=PLUGIN_ID,
                media_root=bank.media.root,
                source_paths=tuple(
                    bank.media.path(record["media_key"], suffix=".png")
                    for record, _image in selected
                ),
                target_sizes=tuple(None for _record, _image in selected),
                expected_instance_uuid=expected_instance_uuid,
            )
        if staged is None and use_bound_image_stage:
            selected = bank.selection_records(profile, selection, load_media=True)
        images = (
            staged
            if staged is not None
            else tuple(image for _record, image in selected)
        )
        pairs = [
            (
                ArtworkCandidate(
                    **{
                        key: record.get(key, "")
                        for key in ArtworkCandidate.__dataclass_fields__
                    }
                ),
                image,
            )
            for (record, _image), image in zip(selected, images)
        ]
        try:
            return self._render_selected_artworks(
                pairs,
                selection["layout"],
                dimensions,
                settings,
            )
        finally:
            for staged_image in staged or ():
                staged_image.close()

    def _render_selected_artworks(self, selected, layout, dimensions, settings):
        candidates = [candidate for candidate, _image in selected]
        images = [ImageOps.exif_transpose(image).convert("RGB") for _candidate, image in selected]
        if layout == "gallery":
            return self._render_artwork_gallery(images, candidates, dimensions, settings)
        return self._render_artwork(images[0], candidates[0], dimensions, settings)

    def _select_downloaded_artworks(self, ordered, dimensions, settings):
        attempt_limit = _bounded_int(settings.get("maxAttempts"), 10, 1, 40)
        layout_mode = self._layout_mode(settings)
        gallery_count = self._gallery_count(settings)
        gallery = []
        landscape = None
        errors = []
        with tempfile.TemporaryDirectory(prefix="inkypi-daily-art-preview-") as temporary:
            self._stateless_download_dir = Path(temporary)
            try:
                for candidate in ordered[:attempt_limit]:
                    try:
                        image = self._download_image_preview(
                            candidate.image_url,
                            dimensions,
                            self._media_download_settings(settings, candidate.source),
                        )
                        if image is None:
                            raise RuntimeError("image could not be downloaded")
                        if layout_mode == "single":
                            return [(candidate, image)], "single", errors
                        if layout_mode == "gallery" or self._is_portrait_art(image):
                            gallery.append((candidate, image))
                            if len(gallery) >= gallery_count:
                                return gallery, "gallery", errors
                        elif landscape is None:
                            landscape = (candidate, image)
                    except TaskCancelled:
                        raise
                    except Exception as exc:
                        errors.append(f"{candidate.artwork_id}: {exc}")
            finally:
                self._stateless_download_dir = None
        if gallery:
            return gallery, "gallery", errors
        if landscape:
            return [landscape], "single", errors
        return [], "single", errors

    def _write_banked_output_cache(self, image, bank, profile, selection, settings, now):
        rotation_key = self._rotation_key(now, settings)
        image_path = self._cache_image_path(rotation_key)
        image_path.parent.mkdir(parents=True, exist_ok=True)
        image.save(image_path)
        selected = bank.selection_records(profile, selection, load_media=False)
        artworks = [
            {key: record.get(key, "") for key in ArtworkCandidate.__dataclass_fields__}
            for record, _image in selected
        ]
        self._write_daily_cache(
            {
                "schema": CACHE_SCHEMA_VERSION,
                "cache_key": self._cache_key(settings, image.size, rotation_key),
                "rotation_key": rotation_key,
                "generated_at": now.isoformat(),
                "layout": selection["layout"],
                "artwork": artworks[0],
                "artworks": artworks,
                "image_path": str(image_path),
            }
        )

    def _presentation_state_path(self):
        return self._cache_dir() / "presentation-state.json"

    def _presentation_media_dir(self):
        return self._cache_dir() / "presentation-media"

    def _rotation_cadence(self, settings):
        cadence = str((settings or {}).get("rotationCadence") or "daily").strip().lower()
        return cadence if cadence in {"daily", "hourly", "every_refresh"} else "daily"

    def _display_dimensions(self, device_config):
        dimensions = self.get_dimensions(device_config)
        return tuple(int(value) for value in dimensions)

    def _now_for_device(self, device_config):
        timezone_name = ""
        try:
            timezone_name = device_config.get_config("timezone", default="") or DEFAULT_TIMEZONE
            import pytz

            return datetime.now(pytz.timezone(timezone_name))
        except Exception:
            return datetime.now(timezone.utc)

    def _rotation_key(self, now, settings):
        cadence = str(settings.get("rotationCadence") or "daily").strip().lower()
        if cadence == "every_refresh":
            return now.strftime("%Y-%m-%d-%H-%M-%S-%f")
        if cadence == "hourly":
            return now.strftime("%Y-%m-%d-%H")
        return now.strftime("%Y-%m-%d")

    def _cache_key(self, settings, dimensions, rotation_key):
        parts = [
            CACHE_SCHEMA_VERSION,
            DAILY_ART_RENDER_STYLE_VERSION,
            rotation_key,
            str(dimensions),
            self._source_mode(settings),
            ",".join(self._query_terms(settings)),
            str(settings.get("fitMode") or "contain"),
            self._layout_mode(settings),
            str(self._gallery_count(settings)),
            str(settings.get("showCaption") or "true"),
            str(settings.get("backgroundStyle") or DEFAULT_BACKGROUND_STYLE),
            str(settings.get("backgroundColor") or "warm"),
            str(settings.get("fontFamily") or DEFAULT_FONT),
        ]
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()

    def _layout_mode(self, settings):
        raw = str(settings.get("layoutMode") or DEFAULT_LAYOUT_MODE).strip().lower()
        aliases = {
            "auto": "auto_gallery",
            "portrait": "auto_gallery",
            "portrait_gallery": "auto_gallery",
            "triptych": "gallery",
            "three": "gallery",
            "three_artworks": "gallery",
        }
        mode = aliases.get(raw, raw)
        if mode in {"single", "gallery", "auto_gallery"}:
            return mode
        return DEFAULT_LAYOUT_MODE

    def _gallery_count(self, settings):
        return _bounded_int(settings.get("galleryCount"), DEFAULT_GALLERY_COUNT, 1, 4)

    def _is_portrait_art(self, image):
        if not image:
            return False
        return int(image.height) >= int(image.width) * 1.08

    def _candidate_pool(self, settings, device_config, now):
        sources = self._enabled_sources(settings, device_config)
        if not sources:
            logger.warning("DailyArt has no enabled sources with available credentials.")
            return []

        terms = self._query_terms(settings)
        rng = random.Random(self._stable_seed(now.strftime("%Y-%m-%d"), self._source_mode(settings), ",".join(terms)))
        source_order = list(sources)
        rng.shuffle(source_order)
        term_order = list(terms)
        rng.shuffle(term_order)
        limit = _bounded_int(settings.get("sourceLimit"), 12, 3, 50)

        candidates = []
        for index, source in enumerate(source_order):
            term = term_order[index % len(term_order)] if term_order else "painting"
            try:
                if source == "met":
                    candidates.extend(self._fetch_met_candidates(term, limit, rng))
                elif source == "artic":
                    candidates.extend(self._fetch_artic_candidates(term, limit, settings, rng))
                elif source == "cleveland":
                    candidates.extend(self._fetch_cleveland_candidates(term, limit, rng))
                elif source == "vam":
                    candidates.extend(self._fetch_vam_candidates(term, limit, rng))
                elif source == "smk":
                    candidates.extend(self._fetch_smk_candidates(term, limit, rng))
                elif source in {"jpsearch", "artsmia", "rumsey", "cooperhewitt"}:
                    candidates.extend(self._cached_collection_candidates(source, term, limit, rng, now))
                elif source == "europeana":
                    key = self._env_value(device_config, EUROPEANA_ENV_KEYS, settings, ("europeanaApiKey",))
                    if key:
                        candidates.extend(self._fetch_europeana_candidates(term, limit, key, rng))
                elif source == "harvard":
                    key = self._env_value(device_config, HARVARD_ENV_KEYS, settings, ("harvardApiKey",))
                    if key:
                        candidates.extend(self._fetch_harvard_candidates(term, limit, key, rng))
            except (TaskCancelled, TaskDeadlineExceeded):
                raise
            except Exception as exc:
                logger.warning("DailyArt source %s failed: %s", source, exc)

        return self._dedupe_candidates(candidates)

    def _read_collection_candidates(self, path, source, now):
        """Read one bounded, normalised collection pool; corrupt or expired pools are discarded."""
        try:
            cached = read_bounded_json_object(path)
            age = now.timestamp() - float(cached["fetched_at"])
            if cached.get("source") != source or not 0 <= age <= COLLECTION_USABLE_SECONDS:
                return [], None, 0
            rows = cached.get("candidates")
            if not isinstance(rows, list) or len(rows) > 50:
                return [], None, 0
            candidates = [ArtworkCandidate(**row) for row in rows if isinstance(row, dict)]
            candidates = [work for work in candidates if work.source == source and work.artwork_id and work.image_url]
            return candidates, age, int(cached.get("limit", 0))
        except (TaskCancelled, TaskDeadlineExceeded):
            raise
        except (OSError, RuntimeError, KeyError, TypeError, ValueError):
            return [], None, 0

    def _cached_collection_candidates(self, source, term, limit, rng, now):
        """Reuse static art catalogues for a day and retain a last good pool through short outages."""
        parent = current_task_context()
        if parent is not None:
            parent.raise_if_cancelled()
        path = self._cache_dir() / f"collection-{source}.json"
        previous, age, cached_limit = self._read_collection_candidates(path, source, now)
        if previous and age < COLLECTION_FRESH_SECONDS and cached_limit >= limit:
            return previous[:limit]
        if parent is not None and parent.remaining_seconds() < COLLECTION_MIN_REMAINING_SECONDS:
            return previous[:limit]
        loaders = {"jpsearch": self._fetch_japan_search_candidates, "artsmia": self._fetch_mia_candidates,
                   "rumsey": self._fetch_rumsey_candidates, "cooperhewitt": self._fetch_cooper_hewitt_candidates}
        try:
            candidates = loaders[source](term, limit, rng)[:limit]
        except TaskDeadlineExceeded:
            if parent is not None:
                parent.raise_if_cancelled()
            logger.warning("DailyArt collection %s exceeded its request budget", source)
            return previous[:limit]
        except TaskCancelled:
            raise
        except Exception as exc:
            logger.warning("DailyArt collection %s refresh failed: %s", source, exc)
            return previous[:limit]
        if not candidates:
            return previous[:limit]
        document = {"source": source, "fetched_at": now.timestamp(), "limit": limit,
                    "candidates": [asdict(work) for work in candidates]}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(path, json.dumps(document, ensure_ascii=True).encode("utf-8"), mode=0o600)
        except OSError as exc:
            logger.warning("DailyArt collection %s cache write failed: %s", source, exc)
        return candidates

    def _met_search_page(self, term, offset):
        payload = self._get_json(
            MET_SEARCH_URL,
            {"hasImages": "true", "q": term, "offset": offset, "limit": MET_SEARCH_PAGE_SIZE},
            headers=REQUEST_HEADERS,
        )
        if not isinstance(payload, dict):
            return 0, []
        object_ids = payload.get("objectIDs")
        total = payload.get("total")
        return (
            total if isinstance(total, int) and total > 0 else 0,
            object_ids if isinstance(object_ids, list) else [],
        )

    def _fetch_met_candidates(self, term, limit, rng):
        total, object_ids = self._met_search_page(term, 0)
        # Sample a random page of the reachable window, as the retired search
        # sampled from every match rather than only the top-ranked results.
        reachable = min(total, MET_SEARCH_WINDOW)
        if reachable > MET_SEARCH_PAGE_SIZE:
            offset = rng.randrange(1, reachable - MET_SEARCH_PAGE_SIZE + 1)
            _total, page_ids = self._met_search_page(term, offset)
            object_ids = page_ids or object_ids
        if not object_ids:
            return []
        rng.shuffle(object_ids)

        candidates = []
        for object_id in object_ids[: max(limit * 2, 8)]:
            if len(candidates) >= limit:
                break
            try:
                detail = self._get_json(MET_OBJECT_URL.format(object_id=object_id), {}, headers=REQUEST_HEADERS)
                if not isinstance(detail, dict):
                    continue
                image_url = _first_text(detail, ["primaryImageSmall", "primaryImage"])
                if not image_url:
                    continue
                if detail.get("isPublicDomain") is False:
                    continue
                candidates.append(ArtworkCandidate(
                    source="met",
                    source_label="The Met",
                    artwork_id=f"met:{detail.get('objectID') or object_id}",
                    title=_first_text(detail, ["title"]) or "Untitled",
                    artist=_first_text(detail, ["artistDisplayName"]),
                    date=_first_text(detail, ["objectDate"]),
                    medium=_first_text(detail, ["medium"]),
                    museum="The Metropolitan Museum of Art",
                    rights="Open Access / Public Domain",
                    image_url=image_url,
                    page_url=_first_text(detail, ["objectURL"]),
                    culture=_first_text(detail, ["culture", "department"]),
                    lifespan=_life_years(_first_text(detail, ["artistDisplayBio"])),
                    dimensions=_cm_dimensions(_first_text(detail, ["dimensions"])),
                    gallery=_gallery_number(_first_text(detail, ["GalleryNumber"])),
                    highlight="1" if detail.get("isHighlight") is True else "",
                    note=_tag_terms(detail.get("tags")),
                ))
            except TaskCancelled:
                raise
            except Exception as exc:
                logger.debug("Met object %s skipped: %s", object_id, exc)
        return candidates

    def _fetch_artic_candidates(self, term, limit, settings, rng):
        fields = ",".join([
            "id",
            "title",
            "artist_display",
            "artist_title",
            "date_display",
            "image_id",
            "medium_display",
            "classification_title",
            "place_of_origin",
            "is_public_domain",
            "dimensions",
            "is_on_view",
            "gallery_title",
            "short_description",
        ])
        params = {
            "q": term,
            "query[term][is_public_domain]": "true",
            "limit": int(limit),
            "fields": fields,
        }
        payload = self._get_json(ARTIC_SEARCH_URL, params, headers=ARTIC_HEADERS)
        records = payload.get("data") if isinstance(payload, dict) else []
        if not isinstance(records, list):
            return []
        rng.shuffle(records)
        iiif_base = _first_text(payload.get("config") if isinstance(payload, dict) else {}, ["iiif_url"]) or ARTIC_IIIF_BASE_URL
        iiif_width = _bounded_int(settings.get("iiifWidth"), 1200, 600, 2400)

        candidates = []
        for record in records:
            if not isinstance(record, dict):
                continue
            image_id = _first_text(record, ["image_id"])
            if not image_id:
                continue
            image_url = f"{iiif_base.rstrip('/')}/{image_id}/full/{iiif_width},/0/default.jpg"
            artist = _first_text(record, ["artist_title"]) or _first_text(record, ["artist_display"])
            candidates.append(ArtworkCandidate(
                source="artic",
                source_label="Art Institute of Chicago",
                artwork_id=f"artic:{record.get('id')}",
                title=_first_text(record, ["title"]) or "Untitled",
                artist=artist,
                date=_first_text(record, ["date_display"]),
                medium=_first_text(record, ["medium_display", "classification_title"]),
                museum="Art Institute of Chicago",
                rights="Public Domain",
                image_url=image_url,
                page_url=f"https://www.artic.edu/artworks/{record.get('id')}",
                culture=_first_text(record, ["place_of_origin"]),
                # "Claude Monet\nFrench, 1840–1926"
                lifespan=_life_years(record.get("artist_display")),
                dimensions=_cm_dimensions(record.get("dimensions")),
                gallery=(_gallery_number(_first_text(record, ["gallery_title"])) or ON_VIEW)
                if record.get("is_on_view") is True else "",
                note=_plain_text(record.get("short_description")),
            ))
        return candidates

    def _fetch_cleveland_candidates(self, term, limit, rng):
        """The Cleveland Museum of Art's CC0 works with an image (no key)."""
        params = {"q": term, "has_image": 1, "cc0": 1, "limit": min(100, int(limit) * 3), "fields": CLEVELAND_FIELDS}
        payload = self._get_json(CLEVELAND_SEARCH_URL, params, headers=REQUEST_HEADERS)
        records = payload.get("data") if isinstance(payload, dict) else []
        if not isinstance(records, list):
            return []
        rng.shuffle(records)
        candidates = []
        for record in records[: int(limit)]:
            images = record.get("images") if isinstance(record, dict) else None
            image_url = _first_text((images or {}).get("web") or {}, ["url"])
            if not image_url:
                continue
            creators = record.get("creators") if isinstance(record.get("creators"), list) else []
            # "Rembrandt van Rijn (Dutch, 1606–1669)": the name before its parenthesis, its years in it.
            creator = _first_text(creators[0], ["description"]) if creators else ""
            artist = creator.split(" (")[0]
            culture = record.get("culture") if isinstance(record.get("culture"), list) else []
            # "222 Impressionism & Post-Impressionism": the gallery it hangs in (None in storage).
            location = re.match(r"(\d{1,4}[A-Z]?)\b", _first_text(record, ["current_location"]))
            candidates.append(ArtworkCandidate(
                source="cleveland",
                source_label="Cleveland Museum of Art",
                artwork_id=f"cleveland:{record.get('id')}",
                title=_first_text(record, ["title"]) or "Untitled",
                artist=artist,
                date=_first_text(record, ["creation_date"]),
                medium=_first_text(record, ["technique", "type"]),
                museum="Cleveland Museum of Art",
                rights="CC0",
                image_url=image_url,
                page_url=_first_text(record, ["url"]),
                culture=_clean_text(culture[0]) if culture else _first_text(record, ["department"]),
                lifespan=_life_years(creator[len(artist):]),
                dimensions=_cm_dimensions(record.get("measurements")),
                gallery=location.group(1) if location else "",
                highlight="1" if record.get("is_highlight") is True else "",
                note=_plain_text(record.get("did_you_know")),
            ))
        return candidates

    def _fetch_vam_candidates(self, term, limit, rng):
        """The Victoria and Albert Museum's objects with an image (no key), its IIIF image."""
        params = {"q": term, "images_exist": 1, "page_size": int(limit), "page": rng.randint(1, 4)}
        payload = self._get_json(VAM_SEARCH_URL, params, headers=REQUEST_HEADERS)
        records = payload.get("records") if isinstance(payload, dict) else []
        if not records and params["page"] > 1:
            payload = self._get_json(VAM_SEARCH_URL, {**params, "page": 1}, headers=REQUEST_HEADERS)
            records = payload.get("records") if isinstance(payload, dict) else []
        if not isinstance(records, list):
            return []
        rng.shuffle(records)
        candidates = []
        for record in records:
            if not isinstance(record, dict):
                continue
            base = _first_text(record.get("_images") or {}, ["_iiif_image_base_url"])
            number = _first_text(record, ["systemNumber"])
            if not base or not number:
                continue
            maker = record.get("_primaryMaker") if isinstance(record.get("_primaryMaker"), dict) else {}
            # The V&A files makers surname first ("Goyen, Jan van"): set as they are known.
            surname, _comma, forenames = _first_text(maker, ["name"]).partition(", ")
            candidates.append(ArtworkCandidate(
                source="vam",
                source_label="V&A",
                artwork_id=f"vam:{number}",
                title=_first_text(record, ["_primaryTitle", "objectType"]) or "Untitled",
                artist=f"{forenames} {surname}" if forenames and "," not in forenames else surname or forenames,
                date=_first_text(record, ["_primaryDate"]),
                medium=_first_text(record, ["objectType"]),
                museum="Victoria and Albert Museum",
                rights="© Victoria and Albert Museum, London",
                image_url=f"{base.rstrip('/')}/{VAM_IMAGE_SIZE}",
                page_url=f"https://collections.vam.ac.uk/item/{number}/",
                culture=_first_text(record, ["_primaryPlace"]),
            ))
        return candidates

    def _fetch_smk_candidates(self, term, limit, rng):
        """SMK - the National Gallery of Denmark's public-domain works with an image (no key),
        their English titles."""
        params = {"keys": term, "filters": "[has_image:true],[public_domain:true]", "offset": rng.randrange(0, 60),
                  "rows": int(limit), "lang": "en"}
        payload = self._get_json(SMK_SEARCH_URL, params, headers=REQUEST_HEADERS)
        records = payload.get("items") if isinstance(payload, dict) else []
        if not records and params["offset"]:
            payload = self._get_json(SMK_SEARCH_URL, {**params, "offset": 0}, headers=REQUEST_HEADERS)
            records = payload.get("items") if isinstance(payload, dict) else []
        if not isinstance(records, list):
            return []
        rng.shuffle(records)
        candidates = []
        for record in records:
            if not isinstance(record, dict):
                continue
            image_url = _first_text(record, ["image_thumbnail"])
            number = _first_text(record, ["object_number"])
            if not image_url or not number:
                continue
            titles = record.get("titles") if isinstance(record.get("titles"), list) else []
            production = record.get("production") if isinstance(record.get("production"), list) else []
            maker = production[0] if production and isinstance(production[0], dict) else {}
            artist = " ".join(part for part in (_first_text(maker, ["creator_forename"]),
                                                _first_text(maker, ["creator_surname"])) if part) \
                or _first_text(maker, ["creator"])
            dates = record.get("production_date") if isinstance(record.get("production_date"), list) else []
            techniques = record.get("techniques") if isinstance(record.get("techniques"), list) else []
            candidates.append(ArtworkCandidate(
                source="smk",
                source_label="SMK",
                artwork_id=f"smk:{number}",
                title=_first_text(titles[0], ["title"]) if titles and isinstance(titles[0], dict) else "Untitled",
                artist=artist,
                date=_first_text(dates[0], ["period"]) if dates and isinstance(dates[0], dict) else "",
                medium=_clean_text(techniques[0]) if techniques else "",
                museum="SMK – Statens Museum for Kunst",
                rights="Public Domain",
                image_url=image_url,
                page_url=_first_text(record, ["frontend_url"]),
                culture="Denmark",
            ))
        return candidates

    def _fetch_japan_search_candidates(self, _term, limit, rng):
        """Ukiyo-e from Japan Search (no key): the pictures of one page of its results whose record
        states open rights. Most are the Tokyo National Museum's through ColBase, whose address
        for the full picture differs from its small thumbnail's by one folder."""
        params = {"keyword": JAPAN_SEARCH_KEYWORD, "size": JAPAN_SEARCH_ROWS,
                  "from": rng.randrange(0, JAPAN_SEARCH_DEPTH, JAPAN_SEARCH_ROWS)}
        payload = self._get_json(JAPAN_SEARCH_URL, params, headers=REQUEST_HEADERS)
        records = payload.get("list") if isinstance(payload, dict) else []
        if not isinstance(records, list):
            return []
        rng.shuffle(records)
        candidates = []
        for record in records:
            common = record.get("common") if isinstance(record, dict) and isinstance(record.get("common"), dict) else {}
            rights = JAPAN_SEARCH_RIGHTS.get(_clean_text(common.get("contentsRightsType")).lower())
            image_url = _first_list_text(common.get("thumbnailUrl"))
            identity = _first_text(common, ["id"])
            if not rights or not image_url or not identity or common.get("contentsType") != "image":
                continue
            names = [_clean_text(name) for name in common.get("contributor") or [] if _clean_text(name)] \
                if isinstance(common.get("contributor"), list) else []
            latin = [name for name in names if name.isascii()]
            by = next((name[3:] for name in latin if name.startswith("By ")), "")
            maker = by or next((name for name in names if name.endswith("筆")), "")
            temporal = [_clean_text(value) for value in common.get("temporal") or [] if _clean_text(value)] \
                if isinstance(common.get("temporal"), list) else []
            candidates.append(ArtworkCandidate(
                source="jpsearch",
                source_label="Japan Search",
                artwork_id=f"jpsearch:{identity}",
                title=_first_text(common, ["titleEn", "title"]) or "Untitled",
                artist=re.split(r"\s*[(（]", maker)[0].removesuffix("筆").strip(),
                date=next((value for value in temporal if value.isascii()), temporal[0] if temporal else ""),
                medium="Ukiyo-e",
                museum=next((name for name in latin if not name.startswith("By ")), "") or (names[-1] if names else ""),
                rights=rights,
                image_url=image_url.replace("/image/slideshow_s/", "/image/slideshow/"),
                page_url=_first_text(common, ["linkUrl"]),
                culture="Japan",
                lifespan=_life_years(maker),
            ))
            if len(candidates) >= int(limit):
                break
        return candidates

    def _fetch_mia_candidates(self, _term, limit, _rng):
        """The Minneapolis Institute of Art's public-domain Chinese works with a picture (no key).
        Its search answers a random set each time, so the day's works are the first it gives."""
        payload = self._get_json(MIA_SEARCH_URL, {"q": MIA_QUERY, "size": int(limit)}, headers=REQUEST_HEADERS)
        if not isinstance(payload, list):
            return []
        candidates = []
        for hit in payload:
            record = hit.get("_source") if isinstance(hit, dict) and isinstance(hit.get("_source"), dict) else {}
            try:
                number = int(record.get("id"))
            except (TypeError, ValueError):
                continue
            if record.get("image") != "valid" or _clean_text(record.get("rights_type")) != "Public Domain":
                continue
            artist = _first_text(record, ["artist"])
            # A work without a known maker is filed under its country or as "Unknown".
            if artist.lower() in {"unknown", "", _first_text(record, ["country"]).lower()}:
                artist = ""
            room = re.fullmatch(r"G?(\d{1,4}[A-Z]?)", _first_text(record, ["room"]))
            candidates.append(ArtworkCandidate(
                source="artsmia",
                source_label="Minneapolis Institute of Art",
                artwork_id=f"artsmia:{number}",
                title=_first_text(record, ["title"]) or "Untitled",
                artist=artist,
                date=_first_text(record, ["dated"]),
                medium=_first_text(record, ["medium"]),
                museum="Minneapolis Institute of Art",
                rights="Public Domain",
                image_url=MIA_IMAGE_URL.format(shard=number % 7, id=number),
                page_url=f"https://collections.artsmia.org/art/{number}",
                culture=_first_text(record, ["culture", "country"]) or "China",
                lifespan=_life_years(record.get("life_date")),
                dimensions=_cm_dimensions(record.get("dimension")),
                gallery=room.group(1) if room else "",
                highlight="1" if record.get("highlights") in (1, "1", True) else "",
            ))
        return candidates

    def _fetch_rumsey_candidates(self, _term, limit, rng):
        """Antique maps from the David Rumsey Map Collection (no key): one page of the results for
        one of RUMSEY_QUERIES, its maps dated to RUMSEY_LATEST_YEAR (text pages and later maps
        left out), each in the size nearest the page's frames."""
        params = {"q": rng.choice(RUMSEY_QUERIES), "lc": "RUMSEY~8~1",
                  "os": rng.randrange(0, RUMSEY_DEPTH, RUMSEY_ROWS), "bs": RUMSEY_ROWS}
        payload = self._get_json(RUMSEY_SEARCH_URL, params, headers=REQUEST_HEADERS)
        records = payload.get("results") if isinstance(payload, dict) else []
        if not isinstance(records, list):
            return []
        rng.shuffle(records)
        candidates = []
        for record in records:
            if not isinstance(record, dict):
                continue
            fields = {}
            for entry in record.get("fieldValues") if isinstance(record.get("fieldValues"), list) else []:
                if isinstance(entry, dict):
                    fields.update({name: _first_list_text(value) for name, value in entry.items()})
            year = re.search(r"(?<!\d)(1[0-9]{3})(?!\d)", fields.get("Date") or "")
            kind = fields.get("Type") or ""
            image_url = _first_text(record, ["urlSize3", "urlSize2"])
            identity = _first_text(record, ["id"])
            if (not year or int(year.group(1)) > RUMSEY_LATEST_YEAR or "map" not in kind.lower() or not image_url
                    or not identity):
                continue
            height, width = fields.get("Obj Height cm"), fields.get("Obj Width cm")
            candidates.append(ArtworkCandidate(
                source="rumsey",
                source_label="David Rumsey Map Collection",
                artwork_id=f"rumsey:{identity}",
                title=_first_text(record, ["displayName"]) or fields.get("Short Title") or "Untitled",
                artist=fields.get("Author") or fields.get("Publisher") or "",
                date=year.group(1),
                medium=kind,
                museum="David Rumsey Map Collection",
                rights=RUMSEY_RIGHTS,
                image_url=image_url,
                page_url=f"https://www.davidrumsey.com/luna/servlet/detail/{identity}",
                culture=fields.get("State/Province") or fields.get("City") or fields.get("Country") or "",
                dimensions=f"{height}×{width} cm" if height and width else "",
            ))
            if len(candidates) >= int(limit):
                break
        return candidates

    def _fetch_cooper_hewitt_candidates(self, _term, limit, rng):
        """Design from Cooper Hewitt (no key): one page of one of COOPER_HEWITT_SEARCHES, the works
        whose picture the museum marks CC0, in its "large" size (1024 px on the long side; the
        original runs to megabytes)."""
        arguments, pages = rng.choice(COOPER_HEWITT_SEARCHES)
        payload = self._post_json(COOPER_HEWITT_URL, {"query": COOPER_HEWITT_QUERY % (rng.randint(1, pages), arguments)})
        data = payload.get("data") if isinstance(payload, dict) else None
        records = data.get("object") if isinstance(data, dict) else []
        if not isinstance(records, list):
            return []
        rng.shuffle(records)
        # A work the museum gave a title of its own comes before one known only as "Textile".
        records.sort(key=lambda record: not (isinstance(record, dict) and _cooper_value(record.get("title"))))
        candidates = []
        for record in records:
            if not isinstance(record, dict):
                continue
            image_url = _cooper_cc0_picture(record.get("multimedia"))
            identity = _clean_text(record.get("id"))
            kind = _cooper_value(record.get("name"))
            if not image_url or not identity:
                continue
            geography = record.get("geography") if isinstance(record.get("geography"), dict) else {}
            country = geography.get("country") if isinstance(geography.get("country"), dict) else {}
            makers = record.get("maker") if isinstance(record.get("maker"), list) else []
            maker = next((_first_text(entry.get("summary"), ["title"]) for entry in makers
                          if isinstance(entry, dict) and isinstance(entry.get("summary"), dict)), "")
            measurements = record.get("measurements") if isinstance(record.get("measurements"), dict) else {}
            online = _clean_text(record.get("collectionsOnlineId"))
            candidates.append(ArtworkCandidate(
                source="cooperhewitt",
                source_label="Cooper Hewitt",
                artwork_id=f"cooperhewitt:{identity}",
                title=_cooper_value(record.get("title")) or kind or "Untitled",
                artist=maker,
                date=_cooper_value(record.get("date")),
                medium=_cooper_value(record.get("medium")) or kind,
                museum="Cooper Hewitt, Smithsonian Design Museum",
                rights="CC0",
                image_url=image_url,
                page_url=f"https://collection.cooperhewitt.org/objects/{online}/" if online.isdigit() else "",
                culture=_clean_text(country.get("value")),
                dimensions=_cm_dimensions(_cooper_value(measurements.get("dimensions"))),
                note=_cooper_value(record.get("description")),
            ))
            if len(candidates) >= int(limit):
                break
        return candidates

    def _fetch_europeana_candidates(self, term, limit, api_key, rng):
        params = {
            "wskey": api_key,
            "query": term,
            "rows": int(limit),
            "media": "true",
            "thumbnail": "true",
            "reusability": "open",
            "profile": "rich",
            "qf": "TYPE:IMAGE",
        }
        payload = self._get_json(EUROPEANA_SEARCH_URL, params, headers=REQUEST_HEADERS)
        records = payload.get("items") if isinstance(payload, dict) else []
        if not isinstance(records, list):
            return []
        rng.shuffle(records)

        candidates = []
        for record in records:
            if not isinstance(record, dict):
                continue
            image_url = _first_list_text(record.get("edmIsShownBy")) or _first_list_text(record.get("edmPreview"))
            if not image_url:
                continue
            title = _first_list_text(record.get("title")) or _first_text(record, ["title"])
            creator = _first_list_text(record.get("dcCreator")) or _first_list_text(record.get("edmAgentLabel"))
            provider = _first_list_text(record.get("dataProvider")) or _first_list_text(record.get("provider"))
            rights = _first_list_text(record.get("rights"))
            candidates.append(ArtworkCandidate(
                source="europeana",
                source_label="Europeana",
                artwork_id=f"europeana:{_clean_text(str(record.get('id') or record.get('guid') or title))}",
                title=title or "Untitled",
                artist=creator,
                date=_first_list_text(record.get("year")),
                medium=_first_list_text(record.get("type")),
                museum=provider or "Europeana",
                rights=rights or "Open reuse",
                image_url=image_url,
                page_url=_first_text(record, ["guid", "link"]),
                culture=_first_list_text(record.get("country")),
            ))
        return candidates

    def _fetch_harvard_candidates(self, term, limit, api_key, rng):
        page = rng.randint(1, 80)
        params = {
            "apikey": api_key,
            "classification": "Paintings",
            "hasimage": "1",
            "size": int(limit),
            "page": page,
            "fields": ",".join([
                "id",
                "objectnumber",
                "title",
                "dated",
                "people",
                "images",
                "primaryimageurl",
                "url",
                "classification",
                "medium",
                "culture",
                "creditline",
            ]),
        }
        if term and term not in {"painting", "paintings"}:
            params["title"] = term
        records = self._harvard_records(params)
        if not records and "title" in params:
            params.pop("title", None)
            records = self._harvard_records(params)
        rng.shuffle(records)

        candidates = []
        for record in records:
            if not isinstance(record, dict):
                continue
            image_url = self._harvard_image_url(record)
            if not image_url:
                continue
            people = record.get("people") if isinstance(record.get("people"), list) else []
            artist = ""
            if people:
                artist = _first_text(people[0], ["displayname", "name", "persondisplayname"])
            candidates.append(ArtworkCandidate(
                source="harvard",
                source_label="Harvard Art Museums",
                artwork_id=f"harvard:{record.get('id') or record.get('objectnumber')}",
                title=_first_text(record, ["title"]) or "Untitled",
                artist=artist,
                date=_first_text(record, ["dated"]),
                medium=_first_text(record, ["medium", "classification"]),
                museum="Harvard Art Museums",
                rights=_first_text(record, ["creditline"]) or "Harvard Art Museums",
                image_url=image_url,
                page_url=_first_text(record, ["url"]) or f"https://www.harvardartmuseums.org/collections/object/{record.get('id')}",
                culture=_first_text(record, ["culture"]),
            ))
        return candidates

    def _harvard_records(self, params):
        payload = self._get_json(HARVARD_OBJECT_URL, params, headers=REQUEST_HEADERS)
        records = payload.get("records") if isinstance(payload, dict) else []
        return records if isinstance(records, list) else []

    def _harvard_image_url(self, record):
        images = record.get("images") if isinstance(record.get("images"), list) else []
        for image in images:
            if not isinstance(image, dict):
                continue
            base = _first_text(image, ["baseimageurl", "iiifbaseuri"])
            if base:
                return f"{base.rstrip('/')}/full/1200,/0/default.jpg"
            url = _first_text(image, ["primaryimageurl", "imageurl"])
            if url:
                return url
        return _first_text(record, ["primaryimageurl"])

    def _get_json(self, url, params, headers=None):
        limits = {"max_bytes": COLLECTION_MAX_BYTES} if url in {
            JAPAN_SEARCH_URL, MIA_SEARCH_URL, RUMSEY_SEARCH_URL} else {}
        response = get_http_client().request_json(
            "GET",
            url,
            params=params,
            headers=headers or REQUEST_HEADERS,
            timeout=(5, 12),
            **limits,
        )
        return response.data

    def _post_json(self, url, body):
        """A catalogue asked by a JSON body (Cooper Hewitt's GraphQL), within the collections' budget."""
        response = get_http_client().request_json(
            "POST", url, json=body, headers=REQUEST_HEADERS, timeout=(5, 12), max_bytes=COLLECTION_MAX_BYTES)
        return response.data

    def _download_image_preview(self, image_url, dimensions, settings):
        if not image_url:
            return None
        max_bytes = _bounded_int(settings.get("maxImageBytes"), 12_000_000, 1_000_000, 25_000_000)
        timeout = _bounded_int(settings.get("imageTimeoutSeconds"), 14, 4, 40)
        source = str(settings.get("_inkypiDailyArtSource") or "").strip().lower()
        payload = self._download_media_bytes(
            image_url,
            source=source,
            max_bytes=max_bytes,
            timeout=timeout,
        )
        with tempfile.TemporaryDirectory(prefix="inkypi-daily-art-media-") as temporary:
            tmp_path = Path(temporary) / "download.img"
            atomic_write_bytes(tmp_path, payload, mode=0o600)
            image = safe_open_image(
                tmp_path,
                limits=ImageLimits(max_bytes=max_bytes),
                draft_size=(dimensions[0] * 3, dimensions[1] * 3),
            ).convert("RGB")
            image.thumbnail((dimensions[0] * 3, dimensions[1] * 3), RESAMPLE)
            return image

    def _download_media_bytes(self, image_url, *, source, max_bytes, timeout):
        policy = get_ssrf_policy()
        client = get_http_client()
        current_url = str(image_url or "").strip()

        for redirect_count in range(MAX_MEDIA_REDIRECTS + 1):
            approved = policy.resolve_and_validate(current_url)
            request_url = validate_provider_media_target(approved, source)
            response = client.session.request(
                "GET",
                request_url,
                headers=IMAGE_HEADERS,
                timeout=(5, timeout),
                stream=True,
                allow_redirects=False,
            )
            try:
                response_url = str(getattr(response, "url", request_url) or request_url)
                final_hop = policy.resolve_and_validate(response_url)
                validate_provider_media_target(final_hop, source)
                status = int(response.status_code)
                if 300 <= status < 400:
                    if redirect_count >= MAX_MEDIA_REDIRECTS:
                        raise RuntimeError("DailyArt media redirect limit was exceeded")
                    location = str(response.headers.get("Location") or "").strip()
                    if not location:
                        raise RuntimeError("DailyArt media redirect has no Location")
                    next_url = urljoin(final_hop.normalized_url, location)
                    next_hop = policy.resolve_and_validate(next_url)
                    current_url = validate_provider_media_target(next_hop, source)
                    continue
                if not 200 <= status < 300:
                    raise RuntimeError(f"DailyArt media request failed with status {status}")
                content_length = response.headers.get("Content-Length")
                if content_length is not None:
                    try:
                        if int(content_length) > max_bytes:
                            raise RuntimeError("DailyArt media response exceeds its object budget")
                    except ValueError:
                        pass
                payload = bytearray()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    if len(payload) + len(chunk) > max_bytes:
                        raise RuntimeError("DailyArt media response exceeds its object budget")
                    payload.extend(chunk)
                if not payload:
                    raise RuntimeError("DailyArt media response is empty")
                return bytes(payload)
            finally:
                response.close()
        raise RuntimeError("DailyArt media redirect limit was exceeded")

    def _media_download_settings(self, settings, source):
        download_settings = dict(settings or {})
        download_settings["_inkypiDailyArtSource"] = str(source or "").strip().lower()
        return download_settings

    def _save_artwork_render(self, selected, layout, dimensions, settings, state, rotation_key, cache_key, now):
        selected = [
            (candidate, ImageOps.exif_transpose(source_image).convert("RGB"))
            for candidate, source_image in selected
            if candidate and source_image
        ]
        if not selected:
            return self._fallback_image(dimensions, "Daily Art", "No museum scan available")

        candidates = [candidate for candidate, _image in selected]
        source_images = [image for _candidate, image in selected]
        shown = "night" if self._gallery_dark(settings) else "day"
        images, image_paths = {}, {}
        # The works stay for the whole day, the theme does not: both walls are drawn while the
        # scans are at hand. A wall the settings keep black is the same in both themes.
        for mode in ("day", "night"):
            themed = {**settings, "_inkypi_theme": {"mode": mode}}
            if self._gallery_dark(themed) != (mode == "night"):
                continue
            if layout == "gallery":
                images[mode] = self._render_artwork_gallery(source_images, candidates, dimensions, themed)
            else:
                images[mode] = self._render_artwork(source_images[0], candidates[0], dimensions, themed)
            path = self._cache_image_path(f"{rotation_key}-{mode}")
            path.parent.mkdir(parents=True, exist_ok=True)
            images[mode].save(path)
            image_paths[mode] = str(path)
        image = images.pop(shown)
        for other in images.values():
            other.close()

        artworks = [asdict(candidate) for candidate in candidates]
        payload = {
            "schema": CACHE_SCHEMA_VERSION,
            "cache_key": cache_key,
            "rotation_key": rotation_key,
            "generated_at": now.isoformat(),
            "layout": layout,
            "artwork": artworks[0],
            "artworks": artworks,
            "image_path": image_paths[shown],
            "images": image_paths,
        }
        self._write_daily_cache(payload)
        for candidate in candidates:
            self._mark_seen(state, rotation_key, candidate)
        self._write_state(state)
        self._write_art_context(artworks, now, settings)

        logger.info(
            "Selected DailyArt %s: %s",
            layout,
            " || ".join(
                f"{candidate.source_label} | {candidate.title} | {candidate.image_url}"
                for candidate in candidates
            ),
        )
        return image

    def _render_artwork(self, image, artwork, dimensions, settings):
        return self._render_artwork_gallery([image], [artwork], dimensions, settings)

    def _render_artwork_gallery(self, images, artworks, dimensions, settings):
        """The museum wall: each work framed over its label (title, date, artist, medium,
        culture, museum) and a timeline placing the works in their centuries."""
        images = [ImageOps.exif_transpose(image).convert("RGB") for image in images if image]
        if not images:
            return self._fallback_image(dimensions, "Daily Art", "No usable artwork image")
        visible = min(len(images), self._gallery_count(settings))
        dark = self._gallery_dark(settings)
        labels = [self._gallery_label(artwork, dark) for artwork in list(artworks)[:visible]]
        sources = []
        for artwork in list(artworks)[:visible]:
            name = _clean_text(getattr(artwork, "source_label", "") or "")
            if name and name not in sources:
                sources.append(name)
        now = datetime.now()
        return cover_gallery.compose(
            images[:visible], labels, tuple(dimensions), title=DAILY_ART_TITLE,
            subtitle="今日馆藏", sources=sources,
            date_text=f"{now.month}月{now.day}日 周{'一二三四五六日'[now.weekday()]}",
            accent=DAILY_ART_ACCENT, dark=dark, timeline=True,
            wordmark=cover_gallery.load_wordmark(GALLERY_WORDMARK_PATH), style="gallery",
            # A label grows a last line for its badges and note only when one of the works has them.
            fact_rows=2 if any(label.badges or label.note for label in labels) else 1)

    @staticmethod
    def _gallery_label(artwork, dark=False):
        get = lambda key: _clean_text(getattr(artwork, key, "") or "")  # noqa: E731
        date = get("date")
        artist, lifespan = get("artist") or "佚名", get("lifespan")
        # The artist's years show beside the name when the label has room for both.
        lines = ((f"{artist} ({lifespan})", artist) if lifespan else artist, get("medium"), get("dimensions"),
                 get("culture"))
        # The collection's logo leads the facts' line; a holding museum other than it (Europeana's
        # partners) is still named after it.
        source, museum = get("source_label"), get("museum")
        same = cover_gallery.SOURCE_LOGOS.get(museum.casefold()) == cover_gallery.SOURCE_LOGOS.get(source.casefold())
        # The last line: where it hangs today (its whole name when the label has room) and whether
        # it is one of the museum's highlights, then a line about it.
        gallery, badges = get("gallery"), []
        if gallery == ON_VIEW:
            badges.append((ON_VIEW, ON_VIEW_FILL[dark]))
        elif gallery:
            badges.append(((f"{ON_VIEW} · {gallery} 号展厅", f"{gallery} 号展厅"), ON_VIEW_FILL[dark]))
        if get("highlight"):
            badges.append(("镇馆之宝", HIGHLIGHT_FILL[dark]))
        return cover_gallery.Label(
            title=get("title") or "Untitled", chip=date[:18], lines=tuple(line for line in lines if line),
            source="" if same else museum, source_logo=source or museum, year=cover_gallery.year_of(date),
            badges=tuple(badges), note=get("note"))

    @staticmethod
    def _gallery_dark(settings):
        theme = (settings or {}).get("_inkypi_theme")
        mode = str((theme or {}).get("mode") or "").lower() if isinstance(theme, dict) else ""
        return mode == "night" or str((settings or {}).get("backgroundColor") or "").lower() == "black"

    def _daily_art_backdrop(self, image, dimensions, settings):
        background_style = str(
            settings.get("backgroundStyle") or DEFAULT_BACKGROUND_STYLE
        ).strip().lower()
        background_color = str(settings.get("backgroundColor") or "warm").strip().lower()
        if background_style == DEFAULT_BACKGROUND_STYLE:
            base = {
                "black": (0, 0, 0),
                "white": (255, 255, 255),
                "gray": (226, 224, 218),
            }.get(background_color, (255, 255, 255))
            background = Image.new("RGB", dimensions, base)
        else:
            background = self._art_backdrop(image, dimensions, settings)
        try:
            decor_source = safe_open_image(DAILY_ART_DECOR_PATH)
            try:
                decor = decor_source.convert("RGBA")
            finally:
                decor_source.close()
            if decor.size != dimensions:
                decor = decor.resize(dimensions, resample=NEAREST)
            composed = background.convert("RGBA")
            composed.alpha_composite(decor)
            return composed.convert("RGB")
        except Exception as exc:
            logger.warning("DailyArt decor failed: %s", exc)
            return background

    def _daily_art_title_layout(self, dimensions, settings):
        width, height = dimensions
        scale = min(width / 800.0, height / 480.0)
        x0 = max(12, round(14 * scale))
        y0 = max(10, round(10 * scale))
        edge_margin = max(12, round(12 * scale))
        right_limit = width - edge_margin
        bottom_limit = height - edge_margin
        if right_limit <= x0 or bottom_limit <= y0:
            return None

        horizontal_pad = max(7, round(9 * scale))
        text_gap = max(8, round(10 * scale))
        marker_size = max(5, round(7 * scale))
        minimum_width = max(132, round(178 * scale))
        minimum_height = max(30, round(36 * scale))
        font_family = str(settings.get("fontFamily") or DEFAULT_FONT)
        font_size = max(16, round(20 * scale))
        minimum_font_size = max(11, round(13 * scale))

        while True:
            title_font = _font(font_family, font_size, "bold")
            probe = ImageDraw.Draw(Image.new("L", (1, 1), 0))
            text_bbox = probe.textbbox((0, 0), DAILY_ART_TITLE, font=title_font)
            text_width_px = text_bbox[2] - text_bbox[0]
            text_height_px = text_bbox[3] - text_bbox[1]
            content_width = (
                horizontal_pad
                + marker_size
                + text_gap
                + text_width_px
                + horizontal_pad
            )
            plate_width = max(minimum_width, content_width)
            if x0 + plate_width <= right_limit or font_size <= minimum_font_size:
                break
            font_size -= 1

        plate_height = max(
            minimum_height,
            text_height_px + max(10, round(12 * scale)),
        )
        x1 = min(right_limit, x0 + plate_width)
        y1 = min(bottom_limit, y0 + plate_height)
        marker_x = x0 + horizontal_pad
        marker_y = y0 + ((y1 - y0) - marker_size) // 2
        text_x = marker_x + marker_size + text_gap
        text_y = y0 + ((y1 - y0) - text_height_px) // 2
        if (
            text_x + text_width_px + horizontal_pad > x1
            or text_y < y0
            or text_y + text_height_px > y1
            or marker_y < y0
            or marker_y + marker_size > y1
        ):
            return None
        return {
            "plate": (x0, y0, x1, y1),
            "marker": (marker_x, marker_y, marker_x + marker_size, marker_y + marker_size),
            "font": title_font,
            "text_bbox": text_bbox,
            "text_position": (text_x, text_y),
        }

    def _with_daily_art_title(self, image, settings, layout=None):
        image = image.copy()
        layout = layout or self._daily_art_title_layout(image.size, settings)
        if not layout:
            return image
        draw = ImageDraw.Draw(image)
        x0, y0, x1, y1 = layout["plate"]
        scale = min(image.width / 800.0, image.height / 480.0)
        dark = str(settings.get("backgroundColor") or "warm").strip().lower() == "black"
        plate_fill = (0, 0, 0) if dark else (255, 255, 255)
        ink = (255, 255, 255) if dark else (0, 0, 0)
        accent = (255, 255, 0) if dark else (0, 0, 255)
        border_width = max(1, round(scale))
        draw.rectangle(
            (x0, y0, x1 - 1, y1 - 1),
            fill=plate_fill,
            outline=ink,
            width=border_width,
        )

        marker_x0, marker_y0, marker_x1, marker_y1 = layout["marker"]
        draw.rectangle((marker_x0, marker_y0, marker_x1 - 1, marker_y1 - 1), fill=accent)

        title_font = layout["font"]
        text_bbox = layout["text_bbox"]
        text_x, text_y = layout["text_position"]
        text_width_px = text_bbox[2] - text_bbox[0]
        text_height_px = text_bbox[3] - text_bbox[1]
        mask = Image.new("L", (max(1, text_width_px), max(1, text_height_px)), 0)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.text(
            (-text_bbox[0], -text_bbox[1]),
            DAILY_ART_TITLE,
            font=title_font,
            fill=255,
        )
        mask = mask.point(lambda value: 255 if value >= 128 else 0)
        image.paste(ink, (text_x, text_y), mask)
        return image

    def _art_backdrop(self, image, dimensions, settings):
        color = str(settings.get("backgroundColor") or "warm").strip().lower()
        base = {
            "black": (15, 14, 13),
            "white": (248, 247, 244),
            "gray": (226, 224, 218),
        }.get(color, (241, 237, 229))
        background = Image.new("RGB", dimensions, base)
        background_style = str(
            settings.get("backgroundStyle") or DEFAULT_BACKGROUND_STYLE
        ).strip().lower()
        if background_style not in {"blur", DEFAULT_BACKGROUND_STYLE}:
            return background
        try:
            backdrop = ImageOps.fit(image, dimensions, method=RESAMPLE)
            blur_radius = max(10, min(dimensions) // 22)
            backdrop = backdrop.filter(ImageFilter.GaussianBlur(radius=blur_radius))
            backdrop = ImageEnhance.Color(backdrop).enhance(0.42)
            backdrop = ImageEnhance.Contrast(backdrop).enhance(0.76)
            return Image.blend(backdrop, background, 0.64)
        except Exception as exc:
            logger.warning("DailyArt backdrop failed: %s", exc)
            return background

    def _with_caption(self, image, artwork, settings):
        width, height = image.size
        draw = ImageDraw.Draw(image)
        font_family = str(settings.get("fontFamily") or DEFAULT_FONT)
        title_font = _font(font_family, max(22, width // 27), "bold")
        meta_font = _font(font_family, max(16, width // 44), "normal")
        label_font = _font(font_family, max(13, width // 60), "bold")
        title_size = _font_size(title_font, max(22, width // 27))
        meta_size = _font_size(meta_font, max(16, width // 44))
        label_size = _font_size(label_font, max(13, width // 60))

        title = _clean_text(artwork.title or "Untitled")
        artist = _clean_text(artwork.artist or "Unknown artist")
        date = _clean_text(artwork.date or "")
        source = _clean_text(artwork.source_label or artwork.museum or "Museum")
        medium = _clean_text(artwork.medium or artwork.culture or "")
        meta_bits = [bit for bit in [artist, date, medium] if bit]
        meta = " | ".join(meta_bits)

        margin = max(16, width // 38)
        panel_w = min(width - margin * 2, max(width // 2, 560))
        max_title_width = panel_w - margin * 2
        title_lines = self._wrap_text(draw, title, title_font, max_title_width, 2)
        meta_lines = self._wrap_text(draw, meta, meta_font, max_title_width, 2) if meta else []
        panel_h = margin + len(title_lines) * (title_size + 4) + len(meta_lines) * (meta_size + 3) + label_size + 16
        panel_h = min(max(panel_h, 86), height // 3)
        x0 = margin
        y0 = height - panel_h - margin
        x1 = x0 + panel_w
        y1 = y0 + panel_h

        fill = (246, 244, 238)
        outline = (32, 31, 29)
        draw.rectangle((x0, y0, x1, y1), fill=fill, outline=outline, width=2)
        y = y0 + margin // 2 + 2
        draw.text((x0 + margin, y), source.upper()[:48], fill=(104, 76, 42), font=label_font)
        y += label_size + 7
        for line in title_lines:
            draw.text((x0 + margin, y), line, fill=(24, 24, 22), font=title_font)
            y += title_size + 4
        for line in meta_lines:
            draw.text((x0 + margin, y), line, fill=(62, 60, 56), font=meta_font)
            y += meta_size + 3
        return image

    def _fallback_image(self, dimensions, title, subtitle):
        width, height = dimensions
        image = Image.new("RGB", dimensions, (242, 239, 231))
        draw = ImageDraw.Draw(image)
        title_font = _font(DEFAULT_FONT, max(36, width // 14), "bold")
        body_font = _font(DEFAULT_FONT, max(18, width // 38), "normal")
        draw.rectangle((24, 24, width - 24, height - 24), outline=(50, 45, 38), width=3)
        self._draw_centered(draw, title, width // 2, height // 2 - 34, title_font, (26, 25, 23))
        self._draw_centered(draw, subtitle, width // 2, height // 2 + 28, body_font, (82, 75, 66))
        image.info["inkypi_skip_cache"] = True
        return attach_source_provenance(image, SourceProvenance.LOCAL_FALLBACK)

    def _write_art_context(self, artwork, now, settings):
        if isinstance(artwork, list):
            artworks = [item for item in artwork if isinstance(item, dict) and item]
        elif isinstance(artwork, dict) and artwork:
            artworks = [artwork]
        else:
            artworks = []
        if not artworks:
            return
        first = artworks[0]
        title = _clean_text(first.get("title") or "Untitled")
        artist = _clean_text(first.get("artist") or "")
        source = _clean_text(first.get("source_label") or first.get("museum") or "Daily Art")
        if len(artworks) > 1:
            titles = "; ".join(_clean_text(item.get("title") or "Untitled") for item in artworks)
            summary = f"Daily Art gallery: {titles}"
            context_kind = "museum_artwork_gallery"
        else:
            summary = f"{source}: {title}"
            if artist:
                summary += f" by {artist}"
            context_kind = "museum_artwork"
        write_context(
            PLUGIN_ID,
            {
                "kind": context_kind,
                "source": source,
                "summary": summary[:220],
                "facts": [
                    {"label": "count", "value": str(len(artworks))},
                    {"label": "title", "value": title[:120]},
                    {"label": "artist", "value": artist[:120]},
                    {"label": "date", "value": _clean_text(first.get("date") or "")[:80]},
                    {"label": "museum", "value": _clean_text(first.get("museum") or source)[:120]},
                ],
                "items": [
                    {
                        "artwork_id": item.get("artwork_id"),
                        "source": item.get("source"),
                        "title": _clean_text(item.get("title") or "Untitled"),
                        "artist": _clean_text(item.get("artist") or ""),
                        "date": item.get("date"),
                        "image_url": item.get("image_url"),
                        "page_url": item.get("page_url"),
                        "rights": item.get("rights"),
                        "gallery": item.get("gallery") or "",
                        "highlight": bool(item.get("highlight")),
                        "note": _clean_text(item.get("note") or "")[:200],
                    }
                    for item in artworks
                ],
            },
            generated_at=now,
            ttl_seconds=self._context_ttl_seconds(settings),
        )

    def _context_ttl_seconds(self, settings):
        cadence = str(settings.get("rotationCadence") or "daily").strip().lower()
        if cadence == "every_refresh":
            return 45 * 60
        if cadence == "hourly":
            return 2 * 60 * 60
        return 26 * 60 * 60

    def _candidate_order(self, candidates, state, rotation_key):
        candidates = list(candidates)
        seed = self._stable_seed(rotation_key, "candidate-order")
        rng = random.Random(seed)
        rng.shuffle(candidates)
        bucket_key = self._state_bucket_key(rotation_key)
        bucket = state.setdefault("buckets", {}).setdefault(bucket_key, {})
        seen = {str(value) for value in bucket.get("seen_artwork_ids", [])}
        unseen = [candidate for candidate in candidates if candidate.artwork_id not in seen]
        seen_candidates = [candidate for candidate in candidates if candidate.artwork_id in seen]
        if not unseen and candidates:
            bucket["seen_artwork_ids"] = []
            unseen = candidates
            seen_candidates = []
        return unseen + seen_candidates

    def _mark_seen(self, state, rotation_key, candidate):
        bucket_key = self._state_bucket_key(rotation_key)
        bucket = state.setdefault("buckets", {}).setdefault(bucket_key, {})
        seen = [str(value) for value in bucket.get("seen_artwork_ids", []) if value]
        if candidate.artwork_id in seen:
            seen.remove(candidate.artwork_id)
        seen.append(candidate.artwork_id)
        bucket["seen_artwork_ids"] = seen[-220:]
        bucket["last_artwork_id"] = candidate.artwork_id
        bucket["updated_at"] = datetime.now(timezone.utc).isoformat()

    def _state_bucket_key(self, rotation_key):
        match = re.match(r"^\d{4}-\d{2}-\d{2}", str(rotation_key))
        return match.group(0) if match else str(rotation_key)

    def _enabled_sources(self, settings, device_config):
        mode = self._source_mode(settings)
        if mode == "open":
            source_names = list(OPEN_SOURCES)
        elif mode == "keyed":
            source_names = ["europeana", "harvard"]
        elif mode in DEFAULT_SOURCES:
            source_names = [mode]
        else:
            raw = str(settings.get("sources") or "").strip()
            source_names = _source_tokens(raw) if raw else list(DEFAULT_SOURCES)

        enabled = []
        for source in source_names:
            if source == "europeana" and not self._env_value(device_config, EUROPEANA_ENV_KEYS, settings, ("europeanaApiKey",)):
                continue
            if source == "harvard" and not self._env_value(device_config, HARVARD_ENV_KEYS, settings, ("harvardApiKey",)):
                continue
            if source in DEFAULT_SOURCES and source not in enabled:
                enabled.append(source)
        return enabled

    def _source_mode(self, settings):
        return str(settings.get("sourceMode") or "all").strip().lower()

    def _query_terms(self, settings):
        raw = str(settings.get("queryTerms") or "").strip()
        if not raw:
            return list(DEFAULT_QUERY_TERMS)
        terms = [_clean_text(part) for part in re.split(r"[,;\n]+", raw) if _clean_text(part)]
        return terms or list(DEFAULT_QUERY_TERMS)

    def _env_value(self, device_config, names, settings=None, setting_keys=()):
        settings = settings or {}
        for key in setting_keys:
            value = str(settings.get(key) or "").strip()
            if value:
                return value
        for name in names:
            value = ""
            if device_config is not None and hasattr(device_config, "load_env_key"):
                try:
                    value = device_config.load_env_key(name) or ""
                except Exception as exc:
                    logger.warning("Could not read DailyArt env key %s: %s", name, exc)
            if not value:
                value = os.getenv(name, "")
            value = str(value or "").strip()
            if value:
                return value
        return ""

    def _read_daily_cache(self):
        return self._read_json(self._daily_cache_path(), {})

    def _write_daily_cache(self, payload):
        self._write_json(self._daily_cache_path(), payload)

    def _read_state(self):
        data = self._read_json(self._state_path(), {})
        if data.get("schema") != STATE_SCHEMA_VERSION:
            return {"schema": STATE_SCHEMA_VERSION, "buckets": {}}
        return data

    def _write_state(self, state):
        state["schema"] = STATE_SCHEMA_VERSION
        self._write_json(self._state_path(), state)

    def _read_json(self, path, default):
        try:
            path = Path(path)
            if not path.is_file():
                return default
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Could not read DailyArt JSON %s: %s", path, exc)
            return default

    def _write_json(self, path, payload):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(payload, ensure_ascii=True, indent=2)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        try:
            tmp.replace(path)
        except PermissionError:
            logger.warning("Atomic DailyArt JSON write denied for %s; using direct write fallback.", path)
            path.write_text(text, encoding="utf-8")
            try:
                tmp.unlink()
            except Exception:
                pass

    def _cache_dir(self):
        return self.cache_dir(env_var="INKYPI_DAILY_ART_CACHE", leaf=".daily_art_cache", create=False)

    def _daily_cache_path(self):
        return self._cache_dir() / "daily.json"

    def _state_path(self):
        return self._cache_dir() / "state.json"

    def _cache_image_path(self, rotation_key):
        safe_key = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(rotation_key)).strip("-") or "daily"
        return self._cache_dir() / f"{safe_key}.png"

    def _prune_cache_files(self):
        cutoff = time.time() - timedelta(days=10).total_seconds()
        try:
            for path in self._cache_dir().glob("*.png"):
                if path.stat().st_mtime < cutoff:
                    path.unlink()
        except Exception as exc:
            logger.debug("DailyArt cache prune skipped: %s", exc)

    def _dedupe_candidates(self, candidates):
        deduped = {}
        for candidate in candidates:
            if not isinstance(candidate, ArtworkCandidate):
                continue
            key = candidate.artwork_id or hashlib.sha256(candidate.image_url.encode("utf-8")).hexdigest()
            if key and key not in deduped:
                deduped[key] = candidate
        return list(deduped.values())

    def _stable_seed(self, *parts):
        digest = hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()
        return int(digest[:16], 16)

    def _wrap_text(self, draw, text, font, max_width, max_lines=2):
        words = str(text or "").split()
        if not words:
            return []
        lines = []
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if _text_width(draw, candidate, font) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
            current = word
            if len(lines) >= max_lines:
                break
        if current and len(lines) < max_lines:
            lines.append(current)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
        if lines and _text_width(draw, lines[-1], font) > max_width:
            lines[-1] = self._ellipsize(draw, lines[-1], font, max_width)
        return lines

    def _ellipsize(self, draw, text, font, max_width):
        text = str(text or "")
        if _text_width(draw, text, font) <= max_width:
            return text
        suffix = "..."
        while text and _text_width(draw, text + suffix, font) > max_width:
            text = text[:-1]
        return (text + suffix) if text else suffix

    def _draw_centered(self, draw, text, x, y, font, fill):
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text((x - (bbox[2] - bbox[0]) / 2, y - (bbox[3] - bbox[1]) / 2), text, font=font, fill=fill)


def _font(family, size, weight="normal"):
    font = get_font(family or DEFAULT_FONT, int(size), weight)
    if font:
        return font
    try:
        return load_font("DejaVuSans.ttf", int(size))
    except Exception:
        return ImageFont.load_default()


def _font_size(font, fallback):
    return int(getattr(font, "size", fallback) or fallback)


def _bounded_int(value, default, minimum, maximum):
    try:
        number = int(value)
    except Exception:
        number = int(default)
    return max(int(minimum), min(int(maximum), number))


def _enabled(value, default=False):
    if value is None:
        return bool(default)
    return str(value).strip().lower() in {"1", "true", "yes", "on", "show"}


def _rectangles_overlap(first, second):
    return (
        first[0] < second[2]
        and first[2] > second[0]
        and first[1] < second[3]
        and first[3] > second[1]
    )


def _clean_text(value):
    if isinstance(value, list):
        value = " ".join(str(item) for item in value if item)
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text


def _first_text(data, keys):
    if not isinstance(data, dict):
        return ""
    for key in keys:
        value = data.get(key)
        if isinstance(value, list):
            value = _first_list_text(value)
        value = _clean_text(value)
        if value:
            return value
    return ""


# "Dutch, Zundert 1853–1890 Auvers-sur-Oise", "(Flemish, c. 1475/78–1532)": born–died years.
_LIFE_YEARS = re.compile(r"(?<!\d)(\d{3,4})(?:/\d{1,4})?\s*[–—-]\s*(?:c\.\s*)?(\d{3,4})(?!\d)")
# "28 13/16 × 36 3/4 in. (73.2 × 93.4 cm)", "Unframed: 65.4 x 54.3 cm": two or three sides in cm.
_CM_SIZE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?(?:\s*[x×]\s*\d+(?:\.\d+)?){1,2})\s*cm\b", re.IGNORECASE)
# A measurement of something around the work rather than the work itself.
_AROUND_WORK = ("framed", "mounted", "secondary", "overall with", "mat", "frame", "mount")


def _life_years(text):
    """The artist's "born–died" years from a museum's artist line, or ""."""
    match = _LIFE_YEARS.search(str(text or ""))
    if not match or int(match.group(2)) <= int(match.group(1)):
        return ""
    return f"{match.group(1)}–{match.group(2)}"


def _cm_dimensions(text):
    """The work's own size in centimetres ("73.2×93.4 cm"), its frame or mount only when nothing else is given."""
    around = ""
    for segment in re.split(r"[;\n]", str(text or "")):
        match = _CM_SIZE.search(segment)
        if not match:
            continue
        size = re.sub(r"\s*[x×]\s*", "×", match.group(1)) + " cm"
        label = segment[:match.start()].split(":")[0].strip().lower() if ":" in segment[:match.start()] else ""
        if not label.startswith(_AROUND_WORK):
            return size
        around = around or size
    return around


def _gallery_number(text):
    """The number of the gallery a work hangs in ("822", "Gallery 243" -> "243"), ON_VIEW when it has
    none, "" when there is no gallery."""
    text = _clean_text(text)
    if not text:
        return ""
    match = re.search(r"\b(\d{1,4}[A-Z]?)\b", text)
    return match.group(1) if match else ON_VIEW


def _plain_text(value, limit=300):
    """A museum's HTML or plain paragraph as one line of text."""
    text = _clean_text(re.sub(r"<[^>]+>", " ", str(value or "")))
    return text[:limit].rstrip()


def _tag_terms(tags, count=3):
    """The Met's subject tags ("Landscapes · Cypresses · Summer")."""
    terms = [_clean_text(tag.get("term")) for tag in tags or [] if isinstance(tag, dict)]
    return " · ".join([term for term in terms if term][:count])


def _cooper_value(entries):
    """The first usable "value" of one of Cooper Hewitt's lists ([{"type": ..., "value": ...}]),
    passing over the titles it marks "DO NOT USE"."""
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and "DO NOT USE" not in str(entry.get("type") or ""):
            text = _clean_text(entry.get("value"))
            if text:
                return text
    return ""


def _cooper_cc0_picture(multimedia):
    """The "large" address of a work's first picture that Cooper Hewitt marks CC0 and that is at
    least COOPER_HEWITT_MIN_SIDE on its long side, or ""."""
    for media in multimedia if isinstance(multimedia, list) else []:
        large = media.get("large") if isinstance(media, dict) else None
        if not isinstance(large, dict) or media.get("cc0") is not True or media.get("type") != "image":
            continue
        measurements = large.get("measurements") if isinstance(large.get("measurements"), dict) else {}
        sides = [entry.get("value") for entry in measurements.get("dimensions") or []
                 if isinstance(entry, dict) and isinstance(entry.get("value"), (int, float))] \
            if isinstance(measurements.get("dimensions"), list) else []
        url = _clean_text(large.get("url"))
        if url.startswith("https://") and sides and max(sides) >= COOPER_HEWITT_MIN_SIDE:
            return url
    return ""


def _first_list_text(value):
    if isinstance(value, list):
        for item in value:
            text = _clean_text(item)
            if text:
                return text
        return ""
    return _clean_text(value)


def _source_tokens(value):
    aliases = {
        "aic": "artic",
        "chicago": "artic",
        "art-institute": "artic",
        "artinstitute": "artic",
        "themet": "met",
        "metmuseum": "met",
        "metropolitan": "met",
        "europeana": "europeana",
        "harvard": "harvard",
        "cma": "cleveland",
        "clevelandart": "cleveland",
        "v&a": "vam",
        "va": "vam",
        "victoria-and-albert": "vam",
        "statens-museum-for-kunst": "smk",
        "japan-search": "jpsearch",
        "japansearch": "jpsearch",
        "ukiyo-e": "jpsearch",
        "ukiyoe": "jpsearch",
        "mia": "artsmia",
        "minneapolis": "artsmia",
        "david-rumsey": "rumsey",
        "davidrumsey": "rumsey",
        "maps": "rumsey",
        "cooper-hewitt": "cooperhewitt",
        "cooper": "cooperhewitt",
    }
    tokens = []
    for raw in re.split(r"[,;\s]+", str(value or "").strip().lower()):
        if not raw:
            continue
        token = aliases.get(raw, raw)
        if token in DEFAULT_SOURCES and token not in tokens:
            tokens.append(token)
    return tokens


def _text_width(draw, text, font):
    return text_width(draw, str(text), font)


def _datetime_or_utc(value):
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
