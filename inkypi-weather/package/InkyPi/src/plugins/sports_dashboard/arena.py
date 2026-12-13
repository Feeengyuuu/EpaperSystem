"""One full upper-left panel per sport. Advance only after an actual display."""

from __future__ import annotations

import logging
from datetime import timedelta

from plugins.base_plugin.source_book import combined_provenance, parse_utc
from runtime.long_task_executor import task_context_or_default
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded

logger = logging.getLogger(__name__)
SPORTS = ("cba", "wtt", "bwf", "snooker")
LIVE_VERSION = "sports-dashboard-arena-v1"
REFRESH_SECONDS = 4 * 60  # The lifetime of a match list shared with 窗外此刻.
BUDGET_SECONDS = 16


def enabled(plugin, settings):
    return plugin._bool_setting(settings, "arenaRotationEnabled", True)


def next_sports(recent):
    """Football starts each round. A missing sport yields to the next, never to itself."""
    if not recent or not recent[0]:
        return ()
    previous = recent[0][0].lower()
    return SPORTS[SPORTS.index(previous) + 1:] if previous in SPORTS else SPORTS


def live_state_path(plugin):
    return plugin._sports_dashboard_cache_dir() / "arena_live_state.json"


def _record_activity(plugin, rows, now):
    # Recheck active matches and imminent starts, but a lost feed or a change
    # of panel must never leave background refresh active indefinitely.
    active = any(row["bucket"] in ("live", "pending") or (
        row["bucket"] == "soon" and parse_utc(row["start"]) <= now + timedelta(minutes=15)
    ) for row in rows)
    try:
        path = live_state_path(plugin)
        if active or plugin._read_json_file(path).get("has_live"):
            plugin._write_json_file(path, {
                "version": LIVE_VERSION, "has_live": active,
                "live_until": (now + timedelta(seconds=3 * REFRESH_SECONDS)).isoformat() if active else None,
            })
    except OSError as exc:
        logger.warning("Arena refresh state unavailable (%s)", type(exc).__name__)


def try_panel(plugin, settings, dimensions, now):
    """Return the usual top-left result, or None to run the existing football route."""
    if not enabled(plugin, settings):
        return None
    candidates = next_sports(plugin._region_recent_shown(settings, "football"))
    if not candidates:
        return None

    parent = task_context_or_default()
    parent.raise_if_cancelled()
    context = TaskContext(parent.cancel_event, min(parent.deadline_monotonic, parent.clock() + BUDGET_SECONDS),
                          parent.clock)
    cached_only = plugin._provider_cache_only(settings) or any(
        plugin._bool_setting(settings, key, False) for key in ("_cached_render_only", "cached_render_only")
    )
    try:
        # Load the shared feed and artwork code only in this region's worker.
        from plugins.outside_now.outside_now import OutsideNow
        from .arena_render import panel_layout, render_panel

        layout = None

        def select_rows(rows):
            # Reserve a row for each schedule section before looking up any photos.
            nonlocal layout
            layout = panel_layout(dimensions, rows)
            return [layout.main, *(row for section in layout.sections for row in section.rows)]

        source = OutsideNow({"id": "outside_now"})
        model, feed = source.competition_panel(
            {"forceRefresh": plugin._force_refresh_requested(settings)}, now, candidates,
            allow_network=not cached_only, context=context, consumer="sports_dashboard", select_rows=select_rows,
        )
        parent.raise_if_cancelled()
        if model is None:
            return None
        key = model["matches"][0]["competition"].upper()
        provenance = combined_provenance([feed])
        fetched = parse_utc(feed["fetched_at"])
        try:
            images = source.arena_images(model, allow_network=not cached_only, context=context, reserve_seconds=1)
        except (OSError, TaskDeadlineExceeded) as exc:
            parent.raise_if_cancelled()
            logger.warning("Sports pictures unavailable (%s), keeping scores", type(exc).__name__)
            images = {}
        try:
            parent.raise_if_cancelled()
            panel = render_panel(plugin, dimensions, model, now, images, fetched, layout=layout)
        finally:
            for picture in images.values():
                picture.close()
    except TaskDeadlineExceeded:
        parent.raise_if_cancelled()
        return None
    except TaskCancelled:
        raise
    except Exception as exc:
        logger.warning("Arena panel unavailable (%s), keeping football", type(exc).__name__)
        return None
    if not cached_only:
        _record_activity(plugin, model["matches"], now)
    plugin._record_region_choice("football", now, [key], settings)
    return panel, provenance, f"TENCENT {key} {provenance.value.upper()}", None
