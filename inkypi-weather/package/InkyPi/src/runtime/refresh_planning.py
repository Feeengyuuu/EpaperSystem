"""Pure snapshot-to-command planning, independent of plugins and device I/O."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Mapping, Sequence

from runtime.refresh_contracts import CommandSource, RefreshIntent
from runtime.refresh_policy import (
    AdmissionState, DisplayFreshness, DueCandidate, ResourceTier, evaluate_data_due, evaluate_presentation_due,
)

# Plugins whose live refresh renders the whole page through the same provider path as a data
# refresh (no intent-specific narrowing), so a live success also renews the data lane. The
# box-office pages are not here: their live refresh only renews media.
LIVE_REFRESH_RENEWS_DATA = frozenset({"sports_dashboard"})
from runtime.runtime_state import InstanceRuntimeState, RefreshLane

if TYPE_CHECKING:
    from model import PluginInstanceSnapshot


@dataclass(frozen=True)
class RefreshPlan:
    """The semantic work to perform; execution and persistence belong to the caller."""

    instance: PluginInstanceSnapshot
    source: CommandSource
    intent: RefreshIntent
    priority: int
    presentation_request_id: str | None = None
    expected_displayed_instance_uuid: str | None = None
    background_live_refresh: bool = False
    theme_render_only: bool = False
    automatic_rotation: bool = False
    presence_probe: bool = False


@dataclass(frozen=True)
class PlannedAdmission:
    """A choice and the fairness state to publish only when accepting it."""

    plan: RefreshPlan
    state: AdmissionState


@dataclass(frozen=True)
class InstanceDueInput:
    """Resolved plugin capabilities and state for one due evaluation."""

    instance: PluginInstanceSnapshot
    state: InstanceRuntimeState
    has_cache: bool
    first_due_since: datetime | None = None
    presentation_enabled: bool = False
    provider_presentation: bool = False
    theme_mode: str | None = None
    refresh_data_before_display: bool = False
    live_refresh_renews_data: bool = False
    precedes_display: bool = False


@dataclass(frozen=True)
class DueCandidates:
    """Candidates and observations; publishing scheduler state is a separate step."""

    data: tuple[DueCandidate, ...]
    presentations: tuple[DueCandidate, ...]
    wakeups: tuple[datetime, ...]
    invalid_fields: tuple[tuple[str, tuple[str, ...]], ...]


def _steam_presence_window(
    item: InstanceDueInput, now: datetime, window: DisplayFreshness | None, remaining: float | None,
    wakeups: list[datetime], ordinary: DueCandidate | None,
) -> DueCandidate | None:
    """One optional, status-only DATA turn. Never change backoff or the display lane."""
    if (remaining is None or not item.has_cache or window is None
            or not item.precedes_display or item.presentation_enabled
            or item.instance.plugin_id != "steam_profile_dashboard"):
        return ordinary
    try:
        ttl = max(30, min(3600, int(item.instance.settings.get("statusCacheSeconds", 60))))
    except (TypeError, ValueError, OverflowError):
        ttl = 60
    if ttl >= window.window_seconds:
        return ordinary
    if remaining > 20:
        wakeups.append(now + timedelta(seconds=remaining - 20))
        return ordinary
    if remaining < 10:
        # Once the display deadline is too close, resume after this rotation.
        return None
    # The regular pass has already had a chance to populate the full snapshot.
    # Evaluate through the usual interval, eligibility and next-retry gates.
    probe = evaluate_data_due(item.instance, item.state, True, now,
                              display_freshness=replace(window, window_seconds=ttl))
    if probe.candidate is not None:
        return replace(probe.candidate, presence_probe=True)
    return None


def collect_due_candidates(
    inputs: Sequence[InstanceDueInput], *, now: datetime, display_freshness: DisplayFreshness | None = None,
    rotation_wait_seconds: float | None = None,
) -> DueCandidates:
    """Evaluate each immutable input without importing or invoking any plugin.

    With ``display_freshness``, the page the rotation shows next has its data made
    current first. A page with its own presentation step is left to it: that step already
    prepares what goes on the panel, and its data is a bank to refill on its own cadence.
    """
    data, presentations, wakeups, invalid = [], [], [], []
    for item in inputs:
        if item.refresh_data_before_display:
            # The display transaction owns this provider request, including a
            # cold start. A saved interval must not also schedule background I/O.
            continue
        state = with_live_data_freshness(item.state, now) if item.live_refresh_renews_data else item.state
        evaluation = evaluate_data_due(
            item.instance, state, item.has_cache, now,
            first_due_since=item.first_due_since,
            display_freshness=(
                display_freshness
                if item.precedes_display and not item.presentation_enabled else None
            ),
        )
        if evaluation.next_due_at is not None:
            wakeups.append(evaluation.next_due_at)
        if evaluation.invalid_fields:
            invalid.append((item.instance.plugin_id, tuple(evaluation.invalid_fields)))
        presentation_due = False
        if item.presentation_enabled:
            presentation = evaluate_presentation_due(
                item.instance, item.state, item.has_cache, item.theme_mode, now,
            )
            if presentation.next_due_at is not None:
                wakeups.append(presentation.next_due_at)
            if presentation.candidate is not None:
                presentations.append(presentation.candidate)
                presentation_due = item.provider_presentation
        if not presentation_due:
            candidate = _steam_presence_window(
                item, now, display_freshness, rotation_wait_seconds, wakeups, evaluation.candidate,
            )
            if candidate is not None:
                data.append(candidate)
    return DueCandidates(tuple(data), tuple(presentations), tuple(wakeups), tuple(invalid))


def with_live_data_freshness(state: InstanceRuntimeState, now: datetime) -> InstanceRuntimeState:
    """``state`` with a newer live success counted as the data lane's last success.

    Without this the data lane, which only knew its own successes, fetched the sports page
    again about a minute after every live refresh had just done the same work. The progress
    diagnostic applies it too, or /readyz reports that renewed data lane as stalled.
    """
    live_text, data_text = state.live.last_success_at, state.data.last_success_at
    live = _parse_time(live_text, now)
    if live is None:
        return state
    data = _parse_time(data_text, now)
    if data is not None and data.timestamp() >= live.timestamp():
        return state
    return replace(state, data=replace(state.data, last_success_at=live_text))


def _parse_time(value: str | None, now: datetime) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return align_datetime_tz(parsed, now)


def align_datetime_tz(value: datetime, reference: datetime) -> datetime:
    """Compare legacy naive timestamps using the reference's timezone semantics."""
    if value.tzinfo is None and reference.tzinfo is not None:
        localize = getattr(reference.tzinfo, "localize", None)
        return localize(value) if localize else value.replace(tzinfo=reference.tzinfo)
    if value.tzinfo is not None and reference.tzinfo is not None:
        return value.astimezone(reference.tzinfo)
    if value.tzinfo is not None and reference.tzinfo is None:
        return value.replace(tzinfo=None)
    return value


def plan_candidate(
    candidate: DueCandidate,
    runtime_instances: Mapping[str, InstanceRuntimeState],
) -> RefreshPlan | None:
    """Preserve the selected lane's display identity, priority, and refresh intent."""
    instance = candidate.instance
    if candidate.lane is RefreshLane.PRESENTATION:
        state = runtime_instances.get(instance.instance_uuid)
        request = state.presentation_request if state is not None else None
        if request is None:
            return None
        return RefreshPlan(
            instance, CommandSource.BACKGROUND, RefreshIntent.PRESENTATION_REFRESH, 20,
            presentation_request_id=request.request_id,
        )
    if candidate.lane is RefreshLane.THEME:
        return RefreshPlan(
            instance, CommandSource.SCHEDULER, RefreshIntent.THEME_REDRAW, 80,
            expected_displayed_instance_uuid=instance.instance_uuid,
            theme_render_only=True,
        )
    if candidate.lane is RefreshLane.LIVE:
        return RefreshPlan(
            instance, CommandSource.LIVE, RefreshIntent.LIVE_REFRESH, 70,
            expected_displayed_instance_uuid=(
                instance.instance_uuid if candidate.requires_displayed_instance else None
            ),
            background_live_refresh=not candidate.requires_displayed_instance,
        )
    return RefreshPlan(instance, CommandSource.BACKGROUND, RefreshIntent.DATA_REFRESH, 10,
                       presence_probe=candidate.presence_probe)


def plan_reserved_presentation(
    *,
    data: Sequence[DueCandidate],
    presentations: Sequence[DueCandidate],
    runtime_instances: Mapping[str, InstanceRuntimeState],
    reserved_instance_uuids: frozenset[str],
    state: AdmissionState,
    tier: ResourceTier,
    blocked: frozenset[tuple[str, RefreshLane]],
) -> PlannedAdmission | None:
    """Give a reserved display one due data attempt, then its exact presentation."""
    data_by_id = {item.instance.instance_uuid: item for item in data}
    for presentation in presentations:
        instance = presentation.instance
        if instance.instance_uuid not in reserved_instance_uuids:
            continue
        runtime = runtime_instances.get(instance.instance_uuid)
        request = runtime.presentation_request if runtime is not None else None
        if request is None:
            continue
        pending = data_by_id.get(instance.instance_uuid)
        if (
            pending is not None
            and tier is not ResourceTier.HARD
            and (instance.plugin_id, RefreshLane.DATA) not in blocked
            and (
                pending.last_attempt_at is None
                or align_datetime_tz(pending.last_attempt_at, presentation.due_since)
                <= presentation.due_since
            )
        ):
            return PlannedAdmission(
                RefreshPlan(instance, CommandSource.BACKGROUND, RefreshIntent.DATA_REFRESH, 95,
                            automatic_rotation=True),
                replace(state, consecutive_data_admissions=0, consecutive_background_live_admissions=0),
            )
        if (instance.plugin_id, presentation.lane) in blocked:
            continue
        return PlannedAdmission(
            RefreshPlan(instance, CommandSource.BACKGROUND, RefreshIntent.PRESENTATION_REFRESH, 90,
                        presentation_request_id=request.request_id, automatic_rotation=True),
            replace(state, consecutive_data_admissions=0),
        )
    return None
