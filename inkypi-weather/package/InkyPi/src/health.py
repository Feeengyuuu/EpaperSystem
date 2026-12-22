"""Lock-free health publication and readiness evaluation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
import logging
import math
import re
import threading
import time
from types import MappingProxyType
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from runtime.display_staleness import (
    RotationExpectation,
    display_overdue_seconds,
    panel_component,
)


logger = logging.getLogger(__name__)


_SENSITIVE_HEALTH_KEYS = {
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "password",
    "secret",
    "session",
    "token",
}


def _is_sensitive_health_key(key):
    normalized = key.lower().replace("-", "_")
    return normalized in _SENSITIVE_HEALTH_KEYS or normalized.endswith(
        ("_api_key", "_password", "_secret", "_token")
    )


def _freeze(value, *, key_hint=None):
    normalized_key = "" if key_hint is None else key_hint.lower().replace("-", "_")
    if normalized_key and _is_sensitive_health_key(normalized_key):
        return "<redacted>"
    if normalized_key.endswith("settings") and isinstance(
        value,
        Mapping,
    ):
        return tuple(sorted(str(key) for key in value))
    if (
        normalized_key in {"url", "uri"}
        or normalized_key.endswith(("_url", "_uri"))
    ) and isinstance(
        value,
        str,
    ):
        parsed = urlsplit(value)
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    if isinstance(value, Mapping):
        return MappingProxyType(
            {
                str(key): _freeze(item, key_hint=str(key))
                for key, item in value.items()
            }
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(_freeze(item) for item in value)
    return value


def health_jsonable(value):
    """Return plain JSON containers from a published immutable value."""

    if isinstance(value, Mapping):
        return {str(key): health_jsonable(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [health_jsonable(item) for item in value]
    return value


@dataclass(frozen=True)
class HealthSnapshot:
    release_id: str
    boot_id: str
    started_monotonic: float
    published_at_monotonic: float
    components: Mapping[str, object]

    def uptime_seconds(self, now_monotonic: float) -> float:
        return max(0.0, float(now_monotonic) - self.started_monotonic)


@dataclass(frozen=True)
class ReadinessResult:
    status: str
    error_codes: tuple[str, ...]


class HealthPublisher:
    """Publish detached component values and expose an unlocked snapshot read."""

    def __init__(
        self,
        *,
        release_id,
        boot_id=None,
        clock=time.monotonic,
        started_monotonic=None,
    ):
        self._clock = clock
        self._lock = threading.Lock()
        started = float(clock()) if started_monotonic is None else float(started_monotonic)
        self._snapshot = HealthSnapshot(
            release_id=str(release_id or "unknown"),
            boot_id=str(boot_id or uuid4()),
            started_monotonic=started,
            published_at_monotonic=started,
            components=MappingProxyType({}),
        )

    def snapshot(self) -> HealthSnapshot:
        """Return the current immutable reference without acquiring any lock."""

        return self._snapshot

    def now_monotonic(self) -> float:
        return float(self._clock())

    def publish_component(self, name, value) -> HealthSnapshot:
        return self.publish_components({name: value})

    def publish_components(self, components) -> HealthSnapshot:
        if not isinstance(components, Mapping):
            raise TypeError("components must be a mapping")
        detached = {}
        for name, value in components.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("health component names must be non-empty strings")
            canonical_name = name.strip()
            detached[canonical_name] = _freeze(
                value,
                key_hint=canonical_name,
            )
        published_at = float(self._clock())
        with self._lock:
            merged = dict(self._snapshot.components)
            merged.update(detached)
            self._snapshot = replace(
                self._snapshot,
                published_at_monotonic=published_at,
                components=MappingProxyType(merged),
            )
            return self._snapshot


class ReadinessEvaluator:
    """Evaluate only immutable health data; never touch live components."""

    def __init__(
        self,
        *,
        startup_grace_seconds=120.0,
        queue_full_grace_seconds=60.0,
        active_deadline_grace_seconds=10.0,
    ):
        self.startup_grace_seconds = max(0.0, float(startup_grace_seconds))
        self.queue_full_grace_seconds = max(
            0.0,
            float(queue_full_grace_seconds),
        )
        self.active_deadline_grace_seconds = max(
            0.0,
            float(active_deadline_grace_seconds),
        )

    def evaluate(self, snapshot: HealthSnapshot, *, now_monotonic=None):
        now = (
            float(time.monotonic())
            if now_monotonic is None
            else float(now_monotonic)
        )
        components = snapshot.components
        runtime = components.get("runtime", {})
        lifecycle = components.get("lifecycle", {})
        config = components.get("config", {})
        display = components.get("display", {})
        queue = components.get("queue", {})
        scheduler = components.get("scheduler", {})
        startup = components.get("startup", {})
        disk = components.get("disk", {})
        cache_lifecycle = components.get("cache_lifecycle", {})
        fatal = []
        degraded = []
        uptime = snapshot.uptime_seconds(now)

        lifecycle_state = lifecycle.get("state", "starting")
        within_startup_grace = uptime < self.startup_grace_seconds
        starting = lifecycle_state == "starting" and within_startup_grace
        if lifecycle_state != "running":
            fatal.append("lifecycle_not_running")

        if not config.get("valid", False):
            fatal.append("config_invalid")
        elif not config.get("writable", False) or config.get("source") != "primary":
            degraded.append("config_degraded")

        display_state = display.get("state", "unknown")
        if display_state != "committed":
            if bool(runtime.get("dev_mode")):
                degraded.append("development_display_unavailable")
            else:
                fatal.append(
                    "display_unknown"
                    if display_state in {"unknown", "display_unknown"}
                    else "display_not_ready"
                )

        overdue = display_overdue_seconds(display, now)
        if overdue is not None and lifecycle_state == "running":
            # Pages may be held back for a while by their sources; a panel that also refuses
            # writes, or twice the allowance, means the picture is frozen.
            frozen = (
                display.get("consecutive_write_failures", 0) > 0
                or overdue > display["stale_after_seconds"]
            )
            if frozen and not runtime.get("dev_mode"):
                fatal.append("display_stale")
            else:
                degraded.append("display_stale")

        heartbeat = self._optional_float(scheduler.get("heartbeat_monotonic"))
        tick_seconds = self._positive_float(
            scheduler.get("tick_seconds"),
            default=30.0,
        )
        active_deadline = self._optional_float(
            scheduler.get("active_deadline_monotonic")
        )
        scheduler_stalled = False
        if heartbeat is None:
            if within_startup_grace:
                starting = True
                fatal.append("scheduler_starting")
            else:
                fatal.append("scheduler_not_started")
                scheduler_stalled = True
        else:
            allowed_until = heartbeat + 2.0 * tick_seconds
            if active_deadline is not None:
                allowed_until = max(
                    allowed_until,
                    active_deadline + self.active_deadline_grace_seconds,
                )
            scheduler_stalled = now > allowed_until
            if scheduler_stalled:
                fatal.append("scheduler_stalled")

        progress = scheduler.get("progress", {})
        if (
            isinstance(progress, Mapping)
            and progress.get("enabled") is True
            and progress.get("observed") is True
        ):
            for field, error_code in (
                ("data_stalled_count", "data_progress_stalled"),
                ("presentation_stalled_count", "presentation_progress_stalled"),
            ):
                count = progress.get(field)
                if isinstance(count, int) and not isinstance(count, bool) and count > 0:
                    degraded.append(error_code)

        if lifecycle_state == "running" and not queue.get("accepting", False):
            fatal.append("queue_not_accepting")
        try:
            queue_full = int(queue.get("depth", 0)) >= int(queue.get("capacity", 1))
        except (TypeError, ValueError, OverflowError):
            queue_full = True
        if queue_full:
            degraded.append("queue_full")
            full_since = self._optional_float(queue.get("full_since_monotonic"))
            sustained = (
                full_since is not None
                and now - full_since >= self.queue_full_grace_seconds
            )
            if sustained and scheduler_stalled:
                fatal.append("queue_full_stalled")

        if startup.get("degraded", False):
            degraded.append("startup_degraded")

        if cache_lifecycle:
            disk_tier = str(cache_lifecycle.get("tier", "unknown"))
            if disk_tier == "hard":
                degraded.append("cache_lifecycle_disk_hard")
            elif disk_tier == "soft":
                degraded.append("cache_lifecycle_disk_soft")
            elif disk_tier != "healthy":
                degraded.append("disk_status_unavailable")
        else:
            free_bytes = self._optional_float(disk.get("free_bytes"))
            hard_min = self._optional_float(disk.get("hard_min_bytes"))
            soft_min = self._optional_float(disk.get("soft_min_bytes"))
            if free_bytes is None:
                degraded.append("disk_status_unavailable")
            elif hard_min is not None and free_bytes < hard_min:
                fatal.append("disk_hard_limit")
            elif soft_min is not None and free_bytes < soft_min:
                degraded.append("disk_low")

        error_codes = tuple(dict.fromkeys((*fatal, *degraded)))
        if fatal:
            status = "starting" if starting else "not_ready"
        elif degraded:
            status = "degraded"
        else:
            status = "ready"
        return ReadinessResult(status=status, error_codes=error_codes)

    @staticmethod
    def _positive_float(value, *, default):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return default
        return number if math.isfinite(number) and number > 0 else default

    @staticmethod
    def _optional_float(value):
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if math.isfinite(number) else None


# Journal a worse verdict only once it has held this long, so a transient flip
# (before f84fb37d the scheduler liveness check blipped for 1-4 s around every
# rotation) never reaches the journal; recoveries are logged at once.
READINESS_LOG_SETTLE_SECONDS = 30.0
# Higher is worse; anything outside the evaluator's vocabulary ranks worst.
_READINESS_STATUS_RANK = {"ready": 0, "degraded": 1, "starting": 2, "not_ready": 3}
_READINESS_LOG_TOKEN = re.compile(r"[a-z][a-z0-9_]{0,63}")


def _readiness_log_token(value, *, fallback):
    if isinstance(value, str) and _READINESS_LOG_TOKEN.fullmatch(value):
        return value
    return fallback


def _readiness_log_list(codes):
    return ",".join(codes) if codes else "none"


class ReadinessTransitionLog:
    """Journal each readiness verdict change once, with stable codes only.

    Anonymous /readyz callers see only the status, so a sustained
    ``degraded`` used to leave no trace for operators or audits. Logging the
    status and its reason codes on change, and never on repeats, keeps the
    journal quiet while making every new degradation visible. Only tokens
    from the evaluator's fixed vocabulary are logged; component values,
    paths, settings and administrator-only detail never reach the journal.
    """

    def __init__(self, settle_seconds=0.0):
        self._lock = threading.Lock()
        self._last = None
        self._settle_seconds = max(0.0, float(settle_seconds))
        self._pending = None

    def observe(self, result, now=None) -> bool:
        """Log ``result`` if it differs from the last verdict; return whether it did.

        A worse verdict is logged only after it has held for ``settle_seconds``
        (measured with ``now``, a monotonic time); one that clears sooner is
        dropped, so transient blips never reach the journal.
        """

        status = _readiness_log_token(result.status, fallback="unknown")
        codes = tuple(
            dict.fromkeys(
                _readiness_log_token(code, fallback="unrecognized_code")
                for code in result.error_codes
            )
        )
        with self._lock:
            previous = self._last
            if previous is None and status == "starting":
                # The startup grace is expected on every boot. Wait for the
                # first settled verdict; it becomes not_ready if grace expires.
                return False
            if (
                previous is not None
                and previous.status == status
                and set(previous.error_codes) == set(codes)
            ):
                self._pending = None
                return False
            previous_status = "startup" if previous is None else previous.status
            previous_codes = () if previous is None else previous.error_codes
            added = tuple(code for code in codes if code not in previous_codes)
            removed = tuple(code for code in previous_codes if code not in codes)
            worst_rank = len(_READINESS_STATUS_RANK)
            worsened = status != "ready" and (
                previous is None
                or bool(added)
                or _READINESS_STATUS_RANK.get(status, worst_rank)
                > _READINESS_STATUS_RANK.get(previous_status, worst_rank)
            )
            if worsened and self._settle_seconds > 0:
                # Settle on the status when it changed, else on the new codes,
                # so code churn inside one worse status cannot defer forever.
                key = status if status != previous_status else frozenset(codes)
                moment = time.monotonic() if now is None else float(now)
                if self._pending is None or self._pending[0] != key:
                    self._pending = (key, moment)
                    return False
                if moment - self._pending[1] < self._settle_seconds:
                    return False
            self._pending = None
            self._last = ReadinessResult(status=status, error_codes=codes)
            # Log under the lock so journal order always matches state order.
            logger.log(
                logging.WARNING if worsened else logging.INFO,
                "Readiness status changed. | status: %s | previous_status: %s | "
                "error_codes: %s | added: %s | removed: %s",
                status,
                previous_status,
                _readiness_log_list(codes),
                _readiness_log_list(added),
                _readiness_log_list(removed),
            )
            return True


class HealthCollector:
    """Sample mutable runtime components away from HTTP request threads."""

    def __init__(
        self,
        publisher,
        *,
        refresh_task,
        device_config,
        runtime_paths,
        dev_mode,
        startup_state,
        cache_manager=None,
        clock=time.monotonic,
        interval_seconds=1.0,
        readiness_evaluator=None,
        readiness_settle_seconds=READINESS_LOG_SETTLE_SECONDS,
    ):
        self.publisher = publisher
        self.refresh_task = refresh_task
        self.device_config = device_config
        self.runtime_paths = runtime_paths
        self.dev_mode = bool(dev_mode)
        self.startup_state = startup_state
        self.cache_manager = cache_manager
        self._clock = clock
        self.interval_seconds = max(0.1, float(interval_seconds))
        self.readiness_evaluator = (
            ReadinessEvaluator()
            if readiness_evaluator is None
            else readiness_evaluator
        )
        self.readiness_log = ReadinessTransitionLog(
            settle_seconds=readiness_settle_seconds,
        )
        self._readiness_check_failed = False
        self._queue_full_since = None
        self._rotation_expectation = RotationExpectation()
        self._stop_event = threading.Event()
        self._thread = None
        self._thread_lock = threading.Lock()

    def collect_once(self):
        now = float(self._clock())
        cache_lifecycle = self._cache_lifecycle_component()
        components = {
            "runtime": {"dev_mode": self.dev_mode},
            "lifecycle": self._lifecycle_component(),
            "config": self._config_component(),
            "display": self._display_component(now),
            "queue": self._queue_component(now),
            "scheduler": self._scheduler_component(),
            "parallel_runtime": self._parallel_runtime_component(),
            "startup": self._startup_component(),
            "cache_lifecycle": cache_lifecycle,
            "disk": self._disk_component(cache_lifecycle),
        }
        snapshot = self.publisher.publish_components(components)
        self._observe_readiness(snapshot)
        return snapshot

    def _observe_readiness(self, snapshot):
        """Journal readiness changes from the periodic path, not per request.

        The collector runs whether or not anyone polls /readyz, so evaluating
        here records a degradation even when no probe is watching.
        """

        try:
            result = self.readiness_evaluator.evaluate(
                snapshot,
                now_monotonic=self.publisher.now_monotonic(),
            )
            self.readiness_log.observe(
                result, now=self.publisher.now_monotonic(),
            )
        except Exception as error:
            # Publishing already succeeded; report a broken check once per
            # failure streak instead of on every collection tick, and only by
            # type so exception text cannot carry component values.
            if not self._readiness_check_failed:
                logger.warning(
                    "Readiness transition check failed. | error_code: %s",
                    type(error).__name__,
                )
            self._readiness_check_failed = True
            return
        self._readiness_check_failed = False

    def start(self):
        with self._thread_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="inkypi-health-collector",
                daemon=True,
            )
            self._thread.start()

    def stop(self, join_timeout=2.0):
        self._stop_event.set()
        with self._thread_lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout=max(0.0, float(join_timeout)))
        return thread is None or not thread.is_alive()

    def _run(self):
        while not self._stop_event.is_set():
            try:
                self.collect_once()
            except Exception:
                logger.exception("Health snapshot collection failed")
            if self._stop_event.wait(self.interval_seconds):
                break

    def _lifecycle_component(self):
        try:
            snapshot = self.refresh_task.lifecycle.snapshot()
            state = getattr(snapshot.state, "value", snapshot.state)
            return {
                "state": str(state),
                "changed_at_monotonic": snapshot.changed_at_monotonic,
            }
        except Exception as error:
            return {"state": "starting", "error_code": type(error).__name__}

    def _config_component(self):
        try:
            state = self.device_config._config_store.current()
            status = state.status
            return {
                "valid": bool(status.valid),
                "writable": bool(status.writable),
                "source": status.source,
                "version": status.version,
                "degraded_reason": status.degraded_reason,
            }
        except Exception as error:
            return {
                "valid": False,
                "writable": False,
                "source": "unavailable",
                "version": 0,
                "error_code": type(error).__name__,
            }

    def _display_component(self, now):
        try:
            snapshot = self.refresh_task.runtime_state.snapshot()
            return {
                "state": snapshot.display_state,
                "commit_id": snapshot.display_commit_id,
                "updated_at": snapshot.updated_at,
                **panel_component(self.refresh_task, now),
                **self._rotation_expectation.sample(self.refresh_task, now),
            }
        except Exception as error:
            return {
                "state": "unknown",
                "commit_id": None,
                "error_code": type(error).__name__,
            }

    def _queue_component(self, now):
        try:
            snapshot = self.refresh_task.refresh_queue.snapshot()
            full = snapshot.depth >= snapshot.capacity
            if full and self._queue_full_since is None:
                self._queue_full_since = now
            elif not full:
                self._queue_full_since = None
            return {
                "depth": snapshot.depth,
                "capacity": snapshot.capacity,
                "rejected_total": snapshot.rejected_total,
                "superseded_total": snapshot.superseded_total,
                "accepting": snapshot.accepting,
                "full_since_monotonic": self._queue_full_since,
            }
        except Exception as error:
            return {
                "depth": 1,
                "capacity": 1,
                "accepting": False,
                "full_since_monotonic": self._queue_full_since,
                "error_code": type(error).__name__,
            }

    def _scheduler_component(self):
        try:
            # The worker beats before it withdraws a command deadline, so
            # reading the deadline first never pairs it with an older beat.
            active = self.refresh_task.active_operation_snapshot()
            snapshot = self.refresh_task.scheduler_snapshot()
            aggregate = self.refresh_task.refresh_health_snapshot()
            due_counts = aggregate.get("due_counts", {})
            active_intent = None if active is None else active.intent
            active_intent = getattr(active_intent, "value", active_intent)
            return {
                "heartbeat_monotonic": snapshot.heartbeat_monotonic,
                # Not the rotation-narrowed poll: that collapses to 1 s while
                # a due rotation probe is still preparing its display.
                "tick_seconds": self.refresh_task._scheduler_idle_poll_seconds(),
                "active_deadline_monotonic": (
                    None if active is None else active.deadline_monotonic
                ),
                "resource_tier": str(aggregate.get("resource_tier", "unknown")),
                "due_counts": {
                    lane: max(0, int(due_counts.get(lane, 0)))
                    for lane in ("data", "live", "theme", "presentation")
                },
                "oldest_data_overdue_seconds": aggregate.get(
                    "oldest_data_overdue_seconds"
                ),
                "progress": self._progress_component(aggregate.get("progress")),
                "active_intent": (
                    None if active_intent is None else str(active_intent)
                ),
                "ian": {
                    "name": "Ian",
                    "status": str(aggregate.get("ian_status", "unknown")),
                    "last_queue_status": str(
                        aggregate.get("ian_last_queue_status", "unknown")
                    ),
                    "retained": max(
                        0,
                        int(aggregate.get("ian_retained", 0)),
                    ),
                    "retained_limit": max(
                        0,
                        int(aggregate.get("ian_retained_limit", 0)),
                    ),
                },
            }
        except Exception as error:
            return {
                "heartbeat_monotonic": None,
                "tick_seconds": 30.0,
                "active_deadline_monotonic": None,
                "error_code": type(error).__name__,
            }

    @staticmethod
    def _progress_component(value):
        """Publish the producer's aggregate policy verdict, never instance data."""

        if not isinstance(value, Mapping):
            value = {}

        def nonnegative_int(item):
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                return 0
            return min(item, 2_147_483_647)

        def optional_seconds(item):
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                return None
            try:
                converted = float(item)
            except OverflowError:
                return None
            return converted if math.isfinite(converted) and converted >= 0 else None

        return {
            "enabled": value.get("enabled") is True,
            "observed": value.get("observed") is True,
            **{
                field: nonnegative_int(value.get(field))
                for field in (
                    "active_instances",
                    "data_overdue_count",
                    "data_stalled_count",
                    "data_backoff_count",
                    "never_succeeded_count",
                    "presentation_pending_count",
                    "presentation_stalled_count",
                    "obsolete_presentation_count",
                )
            },
            **{
                field: optional_seconds(value.get(field))
                for field in (
                    "oldest_data_overdue_seconds",
                    "oldest_presentation_pending_seconds",
                    "data_stall_grace_floor_seconds",
                    "presentation_stall_threshold_seconds",
                )
            },
        }

    def _parallel_runtime_component(self):
        """Publish only bounded, identity-free image-stage aggregates."""

        try:
            aggregate = self.refresh_task.refresh_health_snapshot()
            value = aggregate.get("parallel_runtime", {})
            if not isinstance(value, Mapping):
                value = {}
        except Exception:
            value = {}

        def optional_float(item):
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                return None
            converted = float(item)
            return converted if math.isfinite(converted) and converted >= 0 else None

        def nonnegative_int(item, *, default=0, maximum=None):
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                return default
            return item if maximum is None else min(item, maximum)

        sample = value.get("resource_sample", {})
        if not isinstance(sample, Mapping):
            sample = {}
        known_reasons = {
            "not_run",
            "resource_snapshot_unavailable",
            "serial_requested",
            "cpu_quota_below_parallel_threshold",
            "memory_below_parallel_threshold",
            "swap_above_parallel_threshold",
            "parallel_threshold_not_met",
            "parallel_batch_busy",
        }
        reason = value.get("degrade_reason")
        if reason not in known_reasons:
            reason = None
        status = value.get("status")
        if status not in {"not_run", "succeeded", "failed", "canceled"}:
            status = "unknown"
        worker_count = nonnegative_int(
            value.get("worker_count"),
            default=1,
            maximum=3,
        )
        if worker_count < 1:
            worker_count = 1
        selected_tier = {
            1: "serial",
            2: "2_worker",
            3: "3_worker",
        }[worker_count]
        child_peak_rss = value.get("child_peak_rss_bytes")
        if (
            isinstance(child_peak_rss, bool)
            or not isinstance(child_peak_rss, int)
            or child_peak_rss < 0
        ):
            child_peak_rss = None
        throttling = value.get("cpu_throttling", {})
        if not isinstance(throttling, Mapping):
            throttling = {}
        cumulative = value.get("cumulative", {})
        if not isinstance(cumulative, Mapping):
            cumulative = {}
        admission_counts = cumulative.get("admission_tier_counts", {})
        if not isinstance(admission_counts, Mapping):
            admission_counts = {}
        fallback_counts = cumulative.get(
            "serial_fallback_reason_counts",
            {},
        )
        if not isinstance(fallback_counts, Mapping):
            fallback_counts = {}
        sanitized_fallback_counts = {
            known_reason: nonnegative_int(fallback_counts.get(known_reason))
            for known_reason in sorted(known_reasons)
            if nonnegative_int(fallback_counts.get(known_reason)) > 0
        }
        cumulative_child_peak_rss = cumulative.get("child_peak_rss_bytes")
        if (
            isinstance(cumulative_child_peak_rss, bool)
            or not isinstance(cumulative_child_peak_rss, int)
            or cumulative_child_peak_rss < 0
        ):
            cumulative_child_peak_rss = None

        def optional_int(item):
            if isinstance(item, bool) or not isinstance(item, int) or item < 0:
                return None
            return item

        return {
            "resource_sample": {
                "available_mb": optional_float(sample.get("available_mb")),
                "swap_percent": optional_float(sample.get("swap_percent")),
                "cpu_quota_cores": optional_float(sample.get("cpu_quota_cores")),
            },
            "selected_tier": selected_tier,
            "worker_count": worker_count,
            "degrade_reason": reason,
            "status": status,
            "batch_duration_ms": optional_float(
                value.get("batch_duration_ms")
            ) or 0.0,
            "worker_thread_count": nonnegative_int(
                value.get("worker_thread_count"),
                maximum=3,
            ),
            "child_peak_rss_bytes": child_peak_rss,
            "cancellation_count": nonnegative_int(
                value.get("cancellation_count")
            ),
            "active_child_count": nonnegative_int(
                value.get("active_child_count"),
                maximum=1,
            ),
            "cumulative": {
                "admission_tier_counts": {
                    "serial": nonnegative_int(admission_counts.get("serial")),
                    "2_worker": nonnegative_int(
                        admission_counts.get("2_worker")
                    ),
                    "3_worker": nonnegative_int(
                        admission_counts.get("3_worker")
                    ),
                },
                "serial_fallback_reason_counts": sanitized_fallback_counts,
                "batch_count": nonnegative_int(cumulative.get("batch_count")),
                "batch_duration_ms_total": optional_float(
                    cumulative.get("batch_duration_ms_total")
                ) or 0.0,
                "normalized_work_pixels_total": nonnegative_int(
                    cumulative.get("normalized_work_pixels_total")
                ),
                "child_peak_rss_bytes": cumulative_child_peak_rss,
                "cancellation_count": nonnegative_int(
                    cumulative.get("cancellation_count")
                ),
            },
            "cpu_throttling": {
                "nr_periods": optional_int(throttling.get("nr_periods")),
                "nr_throttled": optional_int(throttling.get("nr_throttled")),
                "throttled_usec": optional_int(throttling.get("throttled_usec")),
            },
        }

    def _startup_component(self):
        try:
            state = self.startup_state()
            degraded = bool(state.get("degraded", False))
            reasons = state.get("reasons", {})
            reason_codes = tuple(sorted(str(key) for key in reasons))
            return {"degraded": degraded, "reason_codes": reason_codes}
        except Exception as error:
            return {
                "degraded": True,
                "reason_codes": ("startup_state_unavailable",),
                "error_code": type(error).__name__,
            }

    def _cache_lifecycle_component(self):
        try:
            snapshot_reader = getattr(
                self.refresh_task,
                "cache_lifecycle_snapshot",
                None,
            )
            snapshot = (
                snapshot_reader()
                if callable(snapshot_reader)
                else self.refresh_task.cache_lifecycle.snapshot()
            )
            tier = getattr(snapshot.disk_tier, "value", snapshot.disk_tier)
            return {
                "enabled": bool(snapshot.enabled),
                "tier": str(tier),
                "ran_at": snapshot.ran_at,
                "dry_run": bool(snapshot.dry_run),
                "scanned_entries": max(0, int(snapshot.scanned_entries)),
                "candidate_entries": max(0, int(snapshot.candidate_entries)),
                "deleted_entries": max(0, int(snapshot.deleted_entries)),
                "deleted_bytes": max(0, int(snapshot.deleted_bytes)),
                "retained_current": max(0, int(snapshot.retained_current)),
                "retained_last_good": max(0, int(snapshot.retained_last_good)),
                "retained_recent": max(0, int(snapshot.retained_recent)),
                "skipped_unsafe": max(0, int(snapshot.skipped_unsafe)),
                "error_count": max(0, int(snapshot.error_count)),
                "backlog_entries": max(0, int(snapshot.backlog_entries)),
            }
        except Exception:
            return {
                "enabled": False,
                "tier": "unknown",
                "ran_at": None,
                "dry_run": False,
                "scanned_entries": 0,
                "candidate_entries": 0,
                "deleted_entries": 0,
                "deleted_bytes": 0,
                "retained_current": 0,
                "retained_last_good": 0,
                "retained_recent": 0,
                "skipped_unsafe": 0,
                "error_count": 1,
                "backlog_entries": 0,
            }

    @staticmethod
    def _disk_component(cache_lifecycle):
        return {
            "tier": str(cache_lifecycle.get("tier", "unknown")),
        }

    def _config_number(self, key, default):
        try:
            value = float(self.device_config.get_config(key, default=default))
        except (TypeError, ValueError, OverflowError):
            return default
        return max(0.0, value)
