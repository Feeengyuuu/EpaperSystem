"""Bay Traffic Cams: the Caltrans freeway cameras nearest home, live, with a time-lapse.

The main camera fills the left with its last three hourly stills beneath it; four more
cameras on other roads fill the right. Each refresh takes the newest stills; when one
cannot be fetched the last copy on disk stands in, marked with its age. A message one of
Caltrans' changeable message signs shows that matters heads the page on a message board.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import SourceProvenance, attach_source_provenance
from plugins.base_plugin.source_book import LIVE, Source, SourceBook
from runtime.long_task_executor import (
    current_instance_identity, current_instance_identity_validator, task_context_or_default,
)
from runtime.refresh_contracts import TaskCancelled, TaskContext
from utils.app_utils import coerce_bool, get_available_font_names
from utils.atomic_file import atomic_write_json
from utils.cache_manager import CacheBudget, cache_namespace_for_directory
from utils.http_client import get_http_client
from utils.safe_image import ImageLimits, safe_open_image

from . import sources


logger = logging.getLogger(__name__)
PLUGIN_ID = "bay_traffic_cams"
CACHE_SCHEMA = 2
CACHE_BUDGET = CacheBudget(30 * 86400, 8, 2 * 1024 * 1024)
FRAME_BUDGET = CacheBudget(7 * 86400, 96, 6 * 1024 * 1024)
# The still index keeps a camera for as long as the cache keeps its still. Bay Commute reads the
# same index and gives up on one larger than 256 KB, so it must not grow with every camera seen.
FRAME_INDEX_SECONDS = 7 * 86400
FRAME_LIMITS = ImageLimits(max_bytes=512 * 1024, max_width=1280, max_height=1024, max_pixels=1280 * 1024)
DEFAULT_FONT = "Microsoft YaHei"
TASK_SECONDS = 45
CAMERA_COUNT = 5
SIDE_COUNT = CAMERA_COUNT - 1
SPARE_CAMERAS = 4
PATROL_CANDIDATES = 10
# The wall's lower row: the main view's time-lapse and one more camera, or this many more cameras
# when there is no real time-lapse.
EXTRA_PATROL = 4
MIN_SECONDS_PER_FRAME = 3.0
# When the wall is already full of usable fallbacks, bound the work to improve it.
FRESHNESS_PROBES = 2
MIN_SECONDS_FOR_SPARE = 12.0


def _frame_rank(frame, now, allow_network):
    """Keep camera order within each tier. A cached redraw never needs a network hit."""
    minutes = sources.frame_age_minutes(frame, now)
    if minutes is None or minutes >= sources.STALE_MINUTES:
        return 2
    return 1 if allow_network and not frame.get("live") else 0


def _checkpoint(context):
    context.raise_if_cancelled()
    identity = current_instance_identity()
    validator = current_instance_identity_validator()
    if identity is not None and validator is not None and not validator(identity):
        raise TaskCancelled("Bay Traffic Cams instance changed during refresh")


def _float(value, fallback):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return number if -180 <= number <= 180 else fallback


class BayTrafficCams(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["available_fonts"] = get_available_font_names(default=DEFAULT_FONT)
        return params

    def _home(self, settings):
        return (_float(settings.get("homeLat"), sources.FREMONT[0]), _float(settings.get("homeLon"), sources.FREMONT[1]))

    def _cache_subdir(self, name):
        """One directory per cache budget, under the plugin's cache (or the override)."""
        path = self.cache_dir(env_var="BAY_TRAFFIC_CAMS_CACHE_DIR", leaf="cache", create=True, strip=True) / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _frames_dir(self):
        return self._cache_subdir("frames")

    @staticmethod
    def _frame_name(url):
        return hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]

    def _read_meta(self, directory):
        try:
            data = json.loads((directory / "frames.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _recent_meta(meta, now):
        """The index entries whose still was fetched within FRAME_INDEX_SECONDS."""
        recent = {}
        for name, entry in meta.items():
            try:
                age = (now - datetime.fromisoformat(str(entry.get("fetched")))).total_seconds()
            except (AttributeError, TypeError, ValueError):
                continue
            if -300 <= age <= FRAME_INDEX_SECONDS:
                recent[name] = entry
        return recent

    def _last_fetch(self, now):
        """When stills were last fetched, or ``now``: a redraw from cache keeps the patrol of that
        time, whose stills it has, while the patrol of this moment may have none."""
        entries = self._recent_meta(self._read_meta(self._frames_dir()), now).values()
        return max((datetime.fromisoformat(entry["fetched"]) for entry in entries), default=now)

    def _load_frames(self, urls, now, *, allow_network, context, want=None, attempted=None):
        """{url: {"image", "taken", "fetched", "live"}} for every still that is fetched or on disk.

        Caltrans' "Temporarily Unavailable" card is left out, as if that camera had no still.
        With ``want`` try a bounded number of spares for stopped feeds. Historical
        stills omit ``want`` and have no requirement to be current.
        """
        directory = self._frames_dir()
        meta = self._recent_meta(self._read_meta(directory), now)
        namespace = None
        frames, changed = {}, False
        http = get_http_client()
        probes = 0

        def retain(url, entry, source, live):
            frames[url] = {**entry, "image": source.convert("RGB"), "live": live}
            if want is not None and len(frames) > want:
                # Drop the last of equally good candidates. Release native pixels
                # before decoding another still, including on an offline redraw.
                worst = max(reversed(frames), key=lambda key: _frame_rank(frames[key], now, allow_network))
                frames.pop(worst)["image"].close()

        for url in dict.fromkeys(url for url in urls if sources.safe_image_url(url)):
            if want is not None and len(frames) >= want:
                if all(_frame_rank(frame, now, allow_network) == 0 for frame in frames.values()):
                    break
                if allow_network and (probes >= FRESHNESS_PROBES or context.remaining_seconds() < MIN_SECONDS_FOR_SPARE):
                    break
                probes += 1
            if attempted is not None:
                attempted.add(url)
            name = self._frame_name(url)
            path = directory / f"{name}.jpg"
            if allow_network and context.remaining_seconds() >= MIN_SECONDS_PER_FRAME:
                try:
                    response = http.request_bytes("GET", url, timeout=6, max_bytes=FRAME_LIMITS.max_bytes,
                                                  context=context, headers={"User-Agent": sources.USER_AGENT},
                                                  allow_redirects=False)
                    with safe_open_image(response.data, limits=FRAME_LIMITS) as source:
                        if not sources.is_placeholder(source):
                            taken = sources.frame_time(response.headers)
                            _checkpoint(context)
                            namespace = namespace or cache_namespace_for_directory(directory, FRAME_BUDGET)
                            namespace.put_bytes(path.name, response.data)
                            meta[name] = {"taken": taken.isoformat() if taken else None, "fetched": now.isoformat()}
                            retain(url, meta[name], source, True)
                            changed = True
                            continue
                except TaskCancelled:
                    for frame in frames.values():
                        frame["image"].close()
                    raise
                except Exception as exc:  # one camera down never blanks the wall
                    logger.warning("Traffic camera still unavailable (%s)", type(exc).__name__)
            try:
                if name in meta and path.is_file() and not path.is_symlink():
                    with safe_open_image(path, limits=FRAME_LIMITS) as source:
                        if not sources.is_placeholder(source):
                            retain(url, meta[name], source, False)
            except Exception as exc:
                logger.debug("Stored traffic still unreadable: %s", exc)
        if changed:
            try:
                atomic_write_json(directory / "frames.json", meta)
            except OSError as exc:
                logger.warning("Traffic still index not saved: %s", exc)
        return frames

    def _payload(self, settings, now, *, allow_network, context):
        frames = {}
        try:
            return self._collect(settings, now, frames, allow_network=allow_network, context=context)
        except BaseException:
            # Completed batches still belong to us until the renderer gets the payload.
            for frame in frames.values():
                frame["image"].close()
            raise

    def _collect(self, settings, now, frames, *, allow_network, context):
        home = self._home(settings)
        book = SourceBook(self._cache_subdir("sources"), CACHE_BUDGET, schema=CACHE_SCHEMA, max_bytes=512 * 1024, checkpoint=_checkpoint)
        force = allow_network and coerce_bool(settings.get("forceRefresh"), default=False)
        cameras = book.load(Source("cameras", {"home": [round(home[0], 3), round(home[1], 3)]},
                                   lambda ctx: sources.fetch_cameras(home, ctx), fresh_seconds=12 * 3600,
                                   usable_seconds=14 * 86400, validate=sources.valid_cameras, timeout_seconds=25,
                                   min_remaining_seconds=8),
                            now, allow_network=allow_network, context=context, force=force)
        data = cameras["data"]
        main_id = str(settings.get("mainCamera") or "").strip()
        nearby = sources.choose(data.get("cameras"), SIDE_COUNT + SPARE_CAMERAS + (1 if main_id else 0), main_id)
        if main_id:
            # A named camera leads the page; the rest of the wall is still the nearest.
            leads, nearby = nearby[:1], nearby[1:]
        else:
            # The main view patrols the whole Bay Area; the wall stays the nearest to home.
            leads = [dict(camera, patrol=True) for camera in sources.patrol(
                data.get("patrol"), now if allow_network else self._last_fetch(now), {camera["id"] for camera in nearby[:SIDE_COUNT]}, PATROL_CANDIDATES)]
        attempted = set()

        def collect(urls, want=None):
            pending = [url for url in urls if url not in attempted]
            frames.update(self._load_frames(pending, now, allow_network=allow_network, context=context,
                                            want=want, attempted=attempted))

        def available(candidates):
            usable = [camera for camera in candidates if camera["image"] in frames]
            return sorted(usable, key=lambda camera: _frame_rank(frames[camera["image"]], now, allow_network))

        collect([camera["image"] for camera in leads], want=1)
        lead = next(iter(available(leads)), None)
        # Spare cameras stand by in order for any of the nearest that are down.
        nearby = [camera for camera in nearby if lead is None or camera["id"] != lead["id"]]
        # If every patrol probe is stale, a current nearby feed can take the
        # main slot. A user-pinned camera stays first even when it is stale.
        replaceable = lead is not None and not main_id and _frame_rank(frames[lead["image"]], now, allow_network) > 0
        collect([camera["image"] for camera in nearby], want=SIDE_COUNT if lead and not replaceable else CAMERA_COUNT)
        if replaceable:
            chosen = available([lead, *nearby])[:CAMERA_COUNT]
            for url in frames.keys() - {camera["image"] for camera in chosen}:
                frames.pop(url)["image"].close()
        else:
            chosen = (([lead] if lead else []) + available(nearby))[:CAMERA_COUNT]
        extras, lapse = [], False
        if chosen:
            collect(chosen[0].get("history") or [])
            # Old reference stills would mislead: the row shows more of the Bay Area instead.
            lapse = sources.history_is_fresh(chosen[0], frames, now)
            used = {camera["image"] for camera in chosen}
            # A camera can be on both lists; the wall shows it once.
            others = list({camera["image"]: camera for camera in [*leads, *nearby] if camera["image"] not in used}.values())
            more = 1 if lapse else EXTRA_PATROL
            collect([camera["image"] for camera in others], want=more)
            # Stills passed over for the main view were let go, but they are on disk: read them back
            # rather than leave a monitor dark.
            passed = [camera["image"] for camera in others if camera["image"] in attempted and camera["image"] not in frames]
            short = more - len(available(others))
            if passed and short > 0:
                again = self._load_frames(passed, now, allow_network=False, context=context, want=short)
                for frame in again.values():
                    frame["live"] = allow_network and frame.get("fetched") == now.isoformat()
                frames.update(again)
            extras = available(others)[:more]
        # What the district's message signs report, for the header's board: an extra, asked last so
        # it never takes a still's time, and never part of the page's health.
        signs = book.load(Source("signs", {"home": [round(home[0], 3), round(home[1], 3)]},
                                 lambda ctx: sources.fetch_signs(home, ctx), fresh_seconds=300,
                                 usable_seconds=30 * 60, validate=sources.valid_signs, timeout_seconds=8),
                          now, allow_network=allow_network, context=context, force=force)
        sign = sources.pick_message(signs["data"], chosen + extras)
        if not chosen:
            provenance = SourceProvenance.LOCAL_FALLBACK
        elif any(_frame_rank(frames[camera["image"]], now, allow_network) for camera in chosen):
            provenance = SourceProvenance.STALE_CACHE
        elif allow_network or cameras["state"] == LIVE:
            provenance = SourceProvenance.LIVE
        else:
            provenance = SourceProvenance.FRESH_CACHE
        return {"cameras": chosen, "extras": extras, "frames": frames, "list_state": cameras["state"],
                "lapse": lapse,
                "sign": sign, "signs_state": signs["state"], "provenance": provenance}

    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        from .render import render_page

        settings = dict(settings or {})
        settings["_inkypi_theme"] = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        cache_only = any(coerce_bool(settings.get(key), default=False)
                         for key in ("_theme_render_only", "_cached_render_only", "cached_render_only"))
        parent = task_context_or_default(timeout_seconds=TASK_SECONDS)
        context = TaskContext(parent.cancel_event, min(parent.deadline_monotonic, parent.clock() + TASK_SECONDS),
                              parent.clock)
        now = sources.local_now()
        _checkpoint(context)
        payload = self._payload(settings, now, allow_network=not cache_only, context=context)
        try:
            image = render_page(self.get_dimensions(device_config), payload, settings, now)
        finally:
            for frame in payload["frames"].values():
                frame["image"].close()
        try:
            _checkpoint(context)
            return attach_source_provenance(image, payload["provenance"], detail=PLUGIN_ID)
        except BaseException:
            image.close()
            raise
