"""Short-lived Sports Dashboard region renderer.

This module intentionally keeps its import surface small. The spawned worker
raises its own OOM preference before importing the large Sports Dashboard
module so earlyoom can sacrifice the worker without taking down the InkyPi
service process.
"""

from __future__ import annotations

from datetime import datetime
from io import BytesIO
import os


WORKER_OOM_SCORE_ADJ = 800
PANEL_PROVENANCE_ORDER = ("football", "lower", "esports")


def _is_posix_platform():
    return os.name == "posix"


def _prefer_worker_as_oom_victim(
    score_path="/proc/self/oom_score_adj",
):
    if not _is_posix_platform():
        return False
    try:
        with open(score_path, "w", encoding="ascii") as handle:
            handle.write(str(WORKER_OOM_SCORE_ADJ))
        with open(score_path, "r", encoding="ascii") as handle:
            applied_value = int(handle.read().strip())
        return applied_value >= WORKER_OOM_SCORE_ADJ
    except (OSError, TypeError, ValueError):
        return False


def _require_worker_oom_preference():
    adjusted = _prefer_worker_as_oom_victim()
    if _is_posix_platform() and not adjusted:
        raise RuntimeError(
            "isolated Sports Dashboard worker could not establish OOM isolation"
        )
    return WORKER_OOM_SCORE_ADJ if adjusted else None


class _WorkerDeviceConfig:
    def __init__(self, values, env_file=None):
        self._values = dict(values or {})
        self._env_values = dict(os.environ)
        if env_file:
            try:
                from dotenv import dotenv_values

                self._env_values.update(
                    {
                        key: value
                        for key, value in dotenv_values(env_file).items()
                        if value is not None
                    }
                )
            except OSError:
                pass

    def get_config(self, key, default=None):
        return self._values.get(key, default)

    def get_resolution(self):
        resolution = self._values.get("resolution") or (800, 480)
        return int(resolution[0]), int(resolution[1])

    def load_env_key(self, key):
        try:
            from secret_schema import SecretSchema

            candidates = SecretSchema.load().resolve_names(key)
        except (KeyError, OSError, ValueError):
            candidates = (key,)
        for candidate in candidates:
            value = self._env_values.get(candidate)
            if value:
                return value
        return ""


def _ordered_panel_provenances(values, region, region_provenance):
    panel_provenance_values = dict(values or {})
    panel_provenance_values[region] = region_provenance.value
    return [
        region_provenance.__class__(panel_provenance_values[panel_region])
        for panel_region in PANEL_PROVENANCE_ORDER
    ]


def render_sports_region_task(payload, cancel_event):
    """Render one region and return bounded counters with its image receipt."""
    from runtime.sports_asset_metrics import capture_asset_metrics

    with capture_asset_metrics() as metrics:
        result = _render_sports_region_task(payload, cancel_event)
        result["asset_metrics"] = dict(metrics)
    # Each worker renders just one region. Read its VmHWM after PNG encoding,
    # before the process exits and the parent loses access to /proc/<pid>.
    try:
        from runtime.command_memory import process_memory_mb

        memory = process_memory_mb()
        peak = memory.get("peak") if memory else None
        if type(peak) in (int, float) and 0 <= peak < float("inf"):
            result["worker_peak_mb"] = float(peak)
    except Exception:
        # A failed diagnostic must leave the completed image usable.
        pass
    return result


def _render_sports_region_task(payload, cancel_event):
    """Render exactly one provider region and return bounded PNG bytes."""

    worker_oom_score_adj = _require_worker_oom_preference()
    if cancel_event.is_set():
        from runtime.refresh_contracts import TaskCancelled

        raise TaskCancelled("isolated Sports Dashboard region was canceled")

    # Import the heavyweight renderer only after making this child the preferred
    # earlyoom victim.
    from plugins.base_plugin.render_provenance import read_source_provenance
    from plugins.sports_dashboard.sports_dashboard import SportsDashboard
    from runtime.refresh_contracts import TaskCancelled
    from utils.safe_image import ImageLimits, safe_open_image

    base_png = payload.get("base_png")
    base_image = None
    if base_png:
        base_image = safe_open_image(
            base_png,
            limits=ImageLimits(
                max_bytes=8 * 1024 * 1024,
                max_width=2048,
                max_height=2048,
                max_pixels=4_000_000,
                allowed_formats=frozenset({"PNG"}),
            ),
        )

    device_config = _WorkerDeviceConfig(
        payload.get("device_config"),
        payload.get("env_file"),
    )
    plugin = SportsDashboard({"id": "sports_dashboard"})
    plugin._isolated_region_cache_identity = str(
        payload.get("cache_identity") or ""
    )
    now_value = payload.get("now")
    now = datetime.fromisoformat(now_value) if now_value else None
    image, region_provenance = plugin.render_isolated_region(
        payload.get("settings") or {},
        device_config,
        region=payload["region"],
        base_image=base_image,
        reuse_base=True,
        now=now,
    )
    if cancel_event.is_set():
        raise TaskCancelled("isolated Sports Dashboard region was canceled")

    response = {
        "region": payload["region"],
        "region_provenance": region_provenance.value,
        "worker_oom_score_adj": worker_oom_score_adj,
        "worker_pid": os.getpid(),
    }
    if payload.get("finalize"):
        panel_provenances = _ordered_panel_provenances(
            payload.get("panel_provenances"),
            payload["region"],
            region_provenance,
        )
        primary_live_override = (
            plugin._worldcup_release_one_shot_window_active(now)
            and panel_provenances
            and panel_provenances[0].value == "live"
        )
        image = plugin._attest_sports_dashboard_image(
            image,
            *panel_provenances,
            force_refresh=plugin._force_refresh_requested(
                payload.get("settings") or {}
            ),
            primary_live_override=primary_live_override,
        )
        composite = read_source_provenance(image)
        response.update(
            {
                "composite_provenance": composite.value,
                "skip_cache": bool(image.info.get("inkypi_skip_cache")),
            }
        )

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    response["image_png"] = output.getvalue()
    response["theme_mode"] = image.info.get("inkypi_theme_mode")
    return response
