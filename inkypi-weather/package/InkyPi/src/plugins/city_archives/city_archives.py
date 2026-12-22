"""A daily Library of Congress print, optionally paired with a verified modern view."""
from contextlib import ExitStack
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import SourceProvenance, attach_source_provenance
from runtime.long_task_executor import task_context_or_default
from utils.app_utils import coerce_bool
from utils.http_client import get_http_client
from utils.remote_thumbnails import load_thumbnails

from .catalog import COMPARISONS, PRINTS, SF


def sequence(collection):
    return tuple(p for p in PRINTS if p.location == SF) if collection == "classic" else PRINTS


# Leave room for the bridge crop, but keep even a noisy 4:3 RGB image below the
# 1 MiB PNG cache read limit.
MODERN_SIZE = (664, 498)


def size_of(item):
    return (960, 510) if item.record in COMPARISONS else (800, 480)


class CityArchives(BasePlugin):
    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        from .render import render

        settings = settings or {}
        cached = any(coerce_bool(settings.get(k)) for k in
                     ("_theme_render_only", "_cached_render_only", "cached_render_only"))
        theme = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        day = datetime.now(ZoneInfo("America/Los_Angeles")).date()
        ctx = task_context_or_default(timeout_seconds=20)
        directory = self.cache_dir(env_var="CITY_ARCHIVES_CACHE_DIR", leaf="cache")
        album = sequence(settings.get("collection"))
        allowed = {url for p in album for url in (p.url, p.small_url)}
        allowed.update(COMPARISONS[p.record].url for p in album if p.record in COMPARISONS)

        def load(url, size, offline):
            return load_thumbnails(
                [url], directory, size=size, http=get_http_client(), context=ctx,
                cached_only=offline, user_agent="InkyPiCityArchives/1.0 (+https://github.com/Feeengyuuu/EpaperSystem)",
                safe_url=lambda u: u if u in allowed else None, render_reserve_seconds=2,
            ).get(url)

        def get_picture(url, size, offline):
            image = load(url, size, True)
            if image is None and not offline:
                image = load(url, size, False)
                return image, image is not None
            return image, False

        def fetch_ahead(item):
            """Keep tomorrow's pictures: the page turns at midnight, hours before the next refresh."""
            wanted = [(url, size_of(item)) for url in dict.fromkeys((item.url, item.small_url))]
            for url, size in wanted:
                image, _live = get_picture(url, size, False)
                if image is not None:
                    image.close()
                    break
            comparison = COMPARISONS.get(item.record)
            if comparison:
                image, _live = get_picture(comparison.url, MODERN_SIZE, False)
                if image is not None:
                    image.close()

        # Only today's item and tomorrow's can trigger network traffic. Fall back to a smaller
        # print of the same record, then to an intact older page with its date.
        for offset in range(8):
            ctx.raise_if_cancelled()
            date = day - timedelta(days=offset)
            index = date.toordinal() % len(album)
            item = album[index]
            offline = cached or offset > 0
            comparison = COMPARISONS.get(item.record)
            size = size_of(item)
            with ExitStack() as images:
                photo, live = get_picture(item.url, size, offline)
                if photo is None and item.small_url != item.url:
                    photo, live = get_picture(item.small_url, size, offline)
                if photo is None:
                    continue
                images.enter_context(photo)
                modern = None
                if comparison:
                    modern, fetched = get_picture(comparison.url, MODERN_SIZE, offline)
                    if modern is not None:
                        images.enter_context(modern)
                        live = live or fetched
                page = render(item, photo, date, index + 1, len(album), theme["mode"] == "night",
                              self.get_dimensions(device_config), modern=modern)
                ctx.raise_if_cancelled()
                if not cached:
                    fetch_ahead(album[(day + timedelta(days=1)).toordinal() % len(album)])
                state = SourceProvenance.LIVE if live else SourceProvenance.FRESH_CACHE
                if offset:
                    state = SourceProvenance.STALE_CACHE
                return attach_source_provenance(page, state, detail="city_archives")
        raise RuntimeError("暂无可用的馆藏照片，请刷新数据")
