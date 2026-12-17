"""Weather admission margins and recovery receipts, without device I/O."""

from datetime import datetime, timedelta
import math

from runtime.refresh_planning import align_datetime_tz

from runtime.runtime_state import InstanceRuntimeState


class WeatherPressureRecovery:
    """Remember admission-only deferrals while unrelated work keeps running."""

    def __init__(self):
        self._receipts = {}

    def remember(self, candidate, state):
        self._receipts[candidate.instance.instance_uuid] = (candidate, state)

    def discard(self, instance_uuid):
        self._receipts.pop(instance_uuid, None)

    def select(self, active_instances, candidates, runtime_instances):
        # A new attempt, success, failure, retry change, or instance revision
        # invalidates recovery. The caller supplies candidates that have passed
        # due evaluation and normal resource/rotation admission filters.
        active_by_uuid = {item.instance_uuid: item for item in active_instances}
        for uuid, (deferred, state) in list(self._receipts.items()):
            current = active_by_uuid.get(uuid)
            if (
                current is None
                or current.structural_generation != deferred.instance.structural_generation
                or current.settings_revision != deferred.instance.settings_revision
                or runtime_instances.get(uuid, InstanceRuntimeState()).data != state
            ):
                self.discard(uuid)
        return next((
            candidate for candidate in candidates
            if candidate.instance.instance_uuid in self._receipts
        ), None)


class WeatherDisplayStarvation:
    """Remember fresh Weather displays deferred for memory until one succeeds.

    A first display attempt keeps the normal browser start margin. In steady
    state the device rarely regains that margin (11-03/04: 110-147 MiB at every
    Weather turn for 23 hours), so once a display has been deferred for memory,
    later attempts may start at the lower starved-display margin. The in-flight
    Chromium abort and the worker's OOM preference still protect the service.
    """

    def __init__(self):
        self._deferred_since = {}
        self._rotation_retries = {}
        self._prepared_slot = None
        self.preparing = False

    def remember(self, instance_uuid, deferred_at, *, rotation=None, retry_at=None):
        if instance_uuid:
            self._deferred_since.setdefault(instance_uuid, deferred_at)
        if rotation is not None and retry_at:
            self._rotation_retries[instance_uuid] = (
                rotation.structural_generation, rotation.settings_revision,
                datetime.fromisoformat(retry_at),
            )

    def deferred_since(self, instance_uuid):
        return self._deferred_since.get(instance_uuid)

    def discard(self, instance_uuid):
        self._deferred_since.pop(instance_uuid, None)
        self.finish_rotation_retry(instance_uuid)

    def finish_rotation_retry(self, instance_uuid):
        """After admission, a provider failure follows its own backoff, without a quiet window."""
        self._rotation_retries.pop(instance_uuid, None)

    def rotation_preference(
        self, active, candidates, *, now, latest_display, interval, due,
        sample, margin, maintain,
    ):
        """Protect one upcoming retry without reserving the panel while RAM is low."""
        self.preparing = False
        if not self._rotation_retries:
            return None
        weather = {item.instance_uuid: item for item in active.plugins if item.plugin_id == "weather"}
        for identity, (generation, revision, retry_at) in tuple(self._rotation_retries.items()):
            item = weather.get(identity)
            if item is None:
                continue  # Another playlist may be active now.
            if (item.structural_generation, item.settings_revision) != (generation, revision):
                self.discard(identity)
                continue
            if due:
                # The caller already excluded failure, presentation and display retries.
                if identity in candidates and align_datetime_tz(retry_at, now) <= now and margin(sample(), starved=True)[0]:
                    return identity
                continue
            if latest_display is None or not math.isfinite(interval) or interval <= 0:
                continue
            remaining = interval - (now - align_datetime_tz(latest_display, now)).total_seconds()
            if not 0 < remaining <= min(60.0, interval / 4):
                continue
            if align_datetime_tz(retry_at, now) > now + timedelta(seconds=remaining):
                continue
            self.preparing = True
            slot = (active.name, latest_display)
            if self._prepared_slot != slot:
                self._prepared_slot = slot
                maintain("weather-rotation-preparation", force=True)
            break
        return None


def weather_concession_margin(sample, minimum, default):
    if not math.isfinite(minimum) or minimum < 0:
        minimum = default
    try:
        available = float(sample.available_mb)
        swap = float(sample.swap_percent)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False, minimum
    return math.isfinite(available) and math.isfinite(swap) and available >= minimum, minimum


def weather_start_margin(sample, *, min_available_mb=150, max_swap_percent=70):
    if not math.isfinite(min_available_mb) or min_available_mb < 0:
        min_available_mb = 150
    if not math.isfinite(max_swap_percent) or not 0 <= max_swap_percent <= 100:
        max_swap_percent = 70
    try:
        available_mb = float(sample.available_mb)
        swap_percent = float(sample.swap_percent)
    except (AttributeError, TypeError, ValueError, OverflowError):
        return False, min_available_mb, max_swap_percent
    return (
        math.isfinite(available_mb) and math.isfinite(swap_percent)
        and available_mb >= min_available_mb and swap_percent < max_swap_percent,
        min_available_mb, max_swap_percent,
    )
