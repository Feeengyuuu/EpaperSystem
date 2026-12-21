"""Fremont weekend guide, independent of the playlist and of the other local pages."""

from __future__ import annotations

from functools import partial

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import Source, SourceBook, combined_provenance
from runtime.long_task_executor import (
    current_instance_identity, current_instance_identity_validator, task_context_or_default,
)
from runtime.refresh_contracts import TaskCancelled
from utils.app_utils import coerce_bool, get_available_font_names
from utils.cache_manager import CacheBudget
from utils.http_client import get_http_client
from utils.remote_thumbnails import load_thumbnails

from . import sources


PLUGIN_ID = "fremont_weekend"
BUDGET = CacheBudget(14 * 86400, 16, 1024 * 1024)
# Source, URL, parser, maximum expanded KiB, fresh hours, usable hours.
FEEDS = (
    ("library", sources.LIBRARY, sources.library, 1400, 6, 36),
    ("alerts", sources.PARKS + "/alerts-closures", sources.alerts, 512, 6, 18),
    ("weather", sources.WEATHER, sources.weather, 32, 6, 24),
    ("market", sources.MARKET, sources.market, 2560, 24, 120),
    ("mission", sources.PARKS + "/parks/mission-peak", partial(sources.park, name="mission"), 512, 24, 120),
    ("hills", sources.PARKS + "/parks/coyote-hills", partial(sources.park, name="hills"), 512, 24, 120),
)


def _check(context):
    context.raise_if_cancelled()
    identity = current_instance_identity()
    validator = current_instance_identity_validator()
    if identity is not None and validator is not None and not validator(identity):
        raise TaskCancelled("Fremont guide instance changed during refresh")


def _valid(name, data):
    if not isinstance(data, dict):
        return False
    if data.get("image") is not None and not sources.safe_image(data["image"]):
        return False
    if name == "library":
        if not isinstance(data.get("regular", {}), dict) or not isinstance(data.get("specials", []), list):
            return False
        for rows, count in ((data.get("regular", {}).values(), 2), (data.get("specials", []), 4)):
            if not all(isinstance(r, list) and len(r) == count and
                       all(s is None or isinstance(s, str) for s in r) for r in rows):
                return False
        if not all(row[0] and row[1] for row in data.get("specials", [])):
            return False
        return isinstance(data.get("events"), list) and all(
            isinstance(row["title"], str) and isinstance(row["audiences"], list)
            and all(isinstance(a, str) for a in row["audiences"])
            and isinstance(row.get("room", ""), str)
            and (row.get("image") is None or sources.safe_image(row["image"]))
            and sources.local_stamp(row["start"]) < sources.local_stamp(row["end"])
            for row in data["events"])
    if name == "alerts":
        return isinstance(data.get("notices"), list) and all(isinstance(s, str) for s in data["notices"])
    if name == "weather":
        return isinstance(data.get("days"), dict) and all(
            all(isinstance(row[key], int) for key in ("hi", "lo", "code", "rain"))
            and 0 <= row["code"] <= 99 and isinstance(row["sunset"], str) for row in data["days"].values())
    if name == "market":
        return (isinstance(data.get("hours"), str) and bool(data["hours"])
                and isinstance(data.get("highlight", ""), str))
    return (isinstance(data.get("schedule"), list) and bool(data["schedule"])
            and isinstance(data.get("note", ""), str)
            and all(isinstance(s, str) for s in data["schedule"]))


class FremontWeekend(BasePlugin):
    def generate_settings_template(self):
        params = super().generate_settings_template()
        params["style_settings"] = True
        params["available_fonts"] = get_available_font_names(default="Microsoft YaHei")
        return params

    def _cache(self):
        return self.cache_dir(env_var="FREMONT_WEEKEND_CACHE_DIR", leaf="cache", create=True, strip=True)

    def _payload(self, now, context, network):
        book = SourceBook(self._cache() / "sources", BUDGET, schema=1, max_bytes=128 * 1024,
                          checkpoint=_check, reserve_seconds=3)
        results = {}
        for name, url, parse, size, fresh, usable in FEEDS:
            source = Source(name, {"url": url}, partial(sources.fetch, url, parse, size * 1024),
                            fresh_seconds=fresh * 3600, usable_seconds=usable * 3600,
                            timeout_seconds=10, validate=partial(_valid, name))
            results[name] = book.load(source, now, allow_network=network, context=context)
        book.log_summary(PLUGIN_ID, context)
        return results, book.transient_network_failure

    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        from .render import render_page

        settings = dict(settings or {})
        settings["_inkypi_theme"] = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        cached = any(coerce_bool(settings.get(key)) for key in (
            "_theme_render_only", "_cached_render_only", "cached_render_only"))
        context = task_context_or_default(timeout_seconds=48)
        now = sources.local_now()
        _check(context)
        results, temporary = self._payload(now, context, not cached)
        data = {key: result["data"] for key, result in results.items()}
        data["agenda"] = sources.agenda(data["library"], now)
        urls = [data[name].get("image") for name in ("market", "mission", "hills")]
        urls.extend(event.get("image") for event in data["agenda"])
        photos = load_thumbnails(urls, self._cache() / "photos", http=get_http_client(), context=context,
                                 cached_only=cached, safe_url=sources.safe_image, user_agent=sources.AGENT,
                                 size=(320, 220), render_reserve_seconds=3, revalidate_seconds=7 * 86400)
        try:
            image = render_page(self.get_dimensions(device_config), settings, data, now, photos, results)
        finally:
            for photo in photos.values():
                photo.close()
        _check(context)
        return attach_source_provenance(image, combined_provenance(results.values()), detail=PLUGIN_ID,
                                        transient_network_failure=temporary)
