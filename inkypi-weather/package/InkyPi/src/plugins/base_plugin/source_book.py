"""Per-source JSON caches for pages that combine several public providers.

Each source keeps its own freshness. A refresh re-fetches only stale sources, gives
each one a child deadline so a slow provider fails alone, and falls back to a
usable cache instead of failing the page. Cache-only redraws never touch the network.

A source that keeps failing is asked less and less often. The count is kept in the file of its
last reading, so it outlives a restart and goes away with the next good answer.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from plugins.base_plugin.render_provenance import SourceProvenance
from runtime.long_task_executor import current_instance_identity
from runtime.source_diagnostics import record_groups
from runtime.source_refresh_scope import manual_refresh, needed_seconds
from runtime.refresh_contracts import TaskCancelled, TaskContext, TaskDeadlineExceeded
from utils.cache_manager import CacheBudget, CacheError, cache_namespace_for_directory
from utils.http_client import HttpClientError, HttpStatusError, observe_http_reads


logger = logging.getLogger(__name__)

LIVE = "live"
FRESH_CACHE = "fresh_cache"
STALE_CACHE = "stale_cache"
UNAVAILABLE = "unavailable"
DISABLED = "disabled"
CLOCK_SKEW_SECONDS = 300
# How long a source with a kept reading rests after its second, third, ... failure in a row, and
# never longer than this share of its fresh time: a source that is to be asked every half hour is
# asked again after a few minutes, one asked twice a day after at most three hours.
FAILURE_WAITS = (0, 1800, 3600, 3 * 3600, 6 * 3600)
FAILURE_WAIT_SHARE = 0.25
MAX_FAILURE_REASONS = 8
# A reading this new is not fetched again for the page's coming turn, however short its fresh time.
EARLY_MIN_AGE_SECONDS = 120
_UNREAD = object()


def primary_source_context(context: TaskContext, *, reserve_seconds: float) -> TaskContext:
    """Save time for an alternative feed without extending the caller's deadline."""
    context.raise_if_cancelled()
    if reserve_seconds <= 0 or context.remaining_seconds() < 2 * reserve_seconds:
        return context
    return TaskContext(context.cancel_event, context.deadline_monotonic - reserve_seconds, context.clock)


def _is_dict(data):
    return isinstance(data, dict)


@dataclass(frozen=True)
class Source:
    """One provider feed. ``fetch`` is None when the source is not configured (no key)."""

    name: str
    identity: Mapping[str, Any]
    fetch: Callable[[TaskContext], dict] | None
    fresh_seconds: float
    usable_seconds: float
    validate: Callable[[dict], bool] = _is_dict
    timeout_seconds: float = 12.0
    min_remaining_seconds: float = 4.0
    # Opt in only for a single idempotent read. Both attempts share one deadline.
    retry_read_once: bool = False


def parse_utc(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class SourceBook:
    def __init__(self, directory, budget: CacheBudget, *, schema, max_bytes=512 * 1024,
                 checkpoint: Callable[[TaskContext], None] | None = None, also_reads=(), reserve_seconds=0):
        """``also_reads`` names the earlier schemas whose readings this release still reads: a
        page whose turn comes after an update and before its next refresh shows them (as stale)
        instead of going blank, and the refresh fetches them anew however recent they are."""
        self.directory = Path(directory)
        self.budget = budget
        self.schema = schema
        # A malformed JSON schema can be a list or dict. Compare it without hashing.
        self.also_reads = tuple(also_reads)
        self.max_bytes = int(max_bytes)
        self.checkpoint = checkpoint or (lambda context: context.raise_if_cancelled())
        self.reserve_seconds = max(0.0, float(reserve_seconds))
        self._groups = {}
        self._diagnostics = {}
        self._network_failure = False
        self._retry_blocked = False

    @property
    def transient_network_failure(self):
        """True only when every failed fetch in this render was a temporary read failure."""
        return self._network_failure and not self._retry_blocked

    @staticmethod
    def _identity(source):
        return json.loads(json.dumps(dict(source.identity), sort_keys=True))

    def _path(self, source):
        digest = hashlib.sha256(
            json.dumps(self._identity(source), sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        return self.directory / f"{source.name}-{digest}.json"

    def read(self, source):
        path = self._path(source)
        try:
            if path.is_symlink() or path.stat().st_size > self.max_bytes:
                return None
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        if (not isinstance(payload, dict)
                or (payload.get("schema") != self.schema and payload.get("schema") not in self.also_reads)
                or payload.get("identity") != self._identity(source)
                or parse_utc(payload.get("fetched_at")) is None):
            return None
        try:
            if not source.validate(payload.get("data")):
                return None
        except (TypeError, ValueError, KeyError, AttributeError):
            return None
        self._mark_in_use(path)
        return payload

    def _mark_in_use(self, path):
        """Count a read as a use. The cache makes room by removing its least recently used files,
        and on a card mounted noatime a read leaves nothing on the file to go by: a reading
        fetched every few days but read at every refresh would be the first to go, ahead of
        files no refresh asks for any more."""
        try:
            cache_namespace_for_directory(self.directory, self.budget).get_path(path.name)
        except (OSError, ValueError, CacheError):
            pass  # the reading is in hand; only its place in the queue was not moved

    def write(self, source, payload):
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(encoded) > self.max_bytes:
            raise ValueError(f"{source.name} cache exceeds {self.max_bytes} bytes")
        self.directory.mkdir(parents=True, exist_ok=True)
        namespace = cache_namespace_for_directory(self.directory, self.budget)
        namespace.put_bytes(self._path(source).name, encoded)

    @staticmethod
    def _failure(cached):
        """{"count", "at", "reasons"}: the failures in a row since the kept reading was fetched."""
        failure = cached.get("failure") if cached else None
        if (not isinstance(failure, dict) or type(failure.get("count")) is not int or failure["count"] < 1
                or not isinstance(failure.get("reasons"), list)):
            return None
        return failure

    def _resting(self, source, cached, now):
        """Whether a source that failed lately is left alone in this refresh. One without a kept
        reading that can still be shown, or whose reading an earlier release wrote, is always asked."""
        failure = self._failure(cached)
        if failure is None or cached.get("schema") != self.schema or manual_refresh():
            return False
        if not -CLOCK_SKEW_SECONDS <= self._age(cached, now) <= source.usable_seconds:
            return False
        failed_at = parse_utc(failure.get("at"))
        if failed_at is None:
            return False
        wait = min(FAILURE_WAITS[min(failure["count"], len(FAILURE_WAITS)) - 1],
                   source.fresh_seconds * FAILURE_WAIT_SHARE)
        return 0 <= (now - failed_at).total_seconds() < wait

    def _note_failure(self, source, cached, now, reason, context):
        """Log a failure the first time it is seen, and count it beside the kept reading."""
        failure = self._failure(cached) or {"count": 0, "reasons": []}
        known = reason in failure["reasons"]
        logger.log(logging.DEBUG if known else logging.WARNING, "%s refresh failed (%s)", source.name, reason)
        if not cached or context.remaining_seconds() <= 0:
            return
        self.checkpoint(context)
        reasons = failure["reasons"] if known else [*failure["reasons"], reason][-MAX_FAILURE_REASONS:]
        try:
            self.write(source, {**cached, "failure": {
                "count": failure["count"] + 1, "at": now.astimezone(timezone.utc).isoformat(), "reasons": reasons}})
        except (OSError, ValueError, CacheError):
            pass  # without the note the source is only asked again sooner

    def _publish(self, source, payload, context):
        # Only a storage I/O failure can leave a validated, bounded reading usable
        # for this render. Invalid JSON, size limits and cache policy still reject it.
        try:
            self.write(source, payload)
        except OSError as error:
            self.checkpoint(context)
            logger.warning("%s cache write failed (%s); using current reading in memory",
                           source.name, type(error).__name__)
            return {**payload, "state": LIVE, "persisted": False, "error": "cache_write"}
        return {**payload, "state": LIVE, "persisted": True, "error": ""}

    @staticmethod
    def _age(payload, now):
        fetched = parse_utc(payload.get("fetched_at"))
        return None if fetched is None else (now - fetched).total_seconds()

    def load(self, source: Source, now: datetime, *, allow_network: bool, context: TaskContext,
             force: bool = False, kept: Any = _UNREAD, group: str | None = None) -> dict:
        """``kept`` is what ``read`` just returned for this source's file, from a caller that
        already read it; without it the file is read here."""
        started = context.clock() if allow_network and source.fetch is not None else None
        result = self._load(source, now, allow_network=allow_network, context=context, force=force, kept=kept)
        if started is not None:
            stats = self._groups.setdefault(group or source.name, {"elapsed_ms": 0, "oldest_s": None})
            stats["elapsed_ms"] += round((context.clock() - started) * 1000)
            age = self._age(result, now)
            if age is not None:
                stats["oldest_s"] = max(stats["oldest_s"] or 0, int(age))
            state = result["state"]
            stats[state] = stats.get(state, 0) + 1
            self._checked_at = now
            if source.name in {"news-nyt", "news-sspai", "news-dw"}:
                self._diagnostics[source.name] = {state: 1, "oldest_s": int(age) if age is not None else None}
            else:
                self._diagnostics[group or source.name] = stats
        return result

    def log_summary(self, plugin_id, context):
        """One line per page, without request parameters, identities, data or error text."""
        if self._groups:
            record_groups(current_instance_identity(), self._diagnostics, self._checked_at)
            self._diagnostics.clear()
            groups = ["group=" + name + " " + " ".join(f"{key}={value}" for key, value in stats.items())
                      for name, stats in self._groups.items()]
            logger.info("Source summary plugin=%s remaining_s=%.2f | %s",
                        plugin_id, context.remaining_seconds(), " | ".join(groups))
            self._groups.clear()

    @staticmethod
    def _expires_before_display(source, age):
        """Whether a fresh reading would be past its fresh time once the page, shown next, is drawn
        again for the panel. A source with more time left than that is left alone."""
        needed = needed_seconds()
        return needed is not None and age >= EARLY_MIN_AGE_SECONDS and age + needed >= source.fresh_seconds

    @staticmethod
    def _reading(cached, state, error=""):
        return {**{key: value for key, value in cached.items() if key != "failure"}, "state": state, "error": error}

    def _load(self, source, now, *, allow_network, context, force, kept):
        if source.fetch is None:
            return {"data": {}, "fetched_at": None, "state": DISABLED, "error": "not_configured"}
        cached = self.read(source) if kept is _UNREAD else kept
        age = self._age(cached, now) if cached else None
        fresh = (cached is not None and age is not None and cached.get("schema") == self.schema
                 and -CLOCK_SKEW_SECONDS <= age < source.fresh_seconds)
        if fresh and not force and not (allow_network and self._expires_before_display(source, age)):
            return self._reading(cached, FRESH_CACHE)
        error = ""
        if allow_network and not force and self._resting(source, cached, now):
            error = "backoff"
        elif allow_network:
            status = ""
            transient = False
            if context.remaining_seconds() - self.reserve_seconds < source.min_remaining_seconds:
                error = "deadline_budget"
            else:
                child = TaskContext(
                    context.cancel_event,
                    min(context.deadline_monotonic - self.reserve_seconds, context.clock() + source.timeout_seconds),
                    context.clock,
                )
                reads = None
                try:
                    self.checkpoint(context)
                    with observe_http_reads() as reads:
                        try:
                            data = source.fetch(child)
                        except HttpClientError as exc:
                            # The adapter already handles connect/status retries. Only
                            # retry an interrupted read with time left on this source.
                            if (not source.retry_read_once or reads.connection_retry or not reads.transient(exc)
                                    or child.remaining_seconds() < source.min_remaining_seconds):
                                raise
                            self.checkpoint(context)
                            child.raise_if_cancelled()
                            data = source.fetch(child)
                    self._retry_blocked |= reads.blocked
                    if not source.validate(data):
                        raise ValueError("provider data is invalid")
                    self.checkpoint(context)
                    payload = {"schema": self.schema, "identity": self._identity(source),
                               "fetched_at": now.astimezone(timezone.utc).isoformat(), "data": data}
                    failure = self._failure(cached)
                    if failure is not None:
                        logger.info("%s recovered after %d failed refreshes", source.name, failure["count"])
                    return self._publish(source, payload, context)
                except TaskDeadlineExceeded as exc:
                    # Only this source ran out of its slice; the page keeps going.
                    context.raise_if_cancelled()
                    transient = reads is not None and reads.transient(exc)
                    error = "source_deadline"
                except TaskCancelled:
                    raise
                except Exception as exc:  # provider faults stay local to this source
                    transient = reads is not None and reads.transient(exc)
                    error = type(exc).__name__
                    if isinstance(exc, HttpStatusError):
                        status = f", HTTP {exc.status}"
                if error:
                    self._note_failure(source, cached, now, error + status, context)
            # A reading that is still fresh needs no early second attempt.
            self._network_failure |= transient and not fresh
            self._retry_blocked |= not transient
        if cached and age is not None and -CLOCK_SKEW_SECONDS <= age <= source.usable_seconds:
            # Fetched ahead of its time in vain, or forced: the kept reading is still a fresh one.
            early = fresh and not force
            return self._reading(cached, FRESH_CACHE if early else STALE_CACHE, error)
        return {"data": {}, "fetched_at": None, "state": UNAVAILABLE, "error": error or "no_cache"}


def combined_provenance(results: Iterable[Mapping[str, Any]]) -> SourceProvenance:
    """Unconfigured sources do not count; any degraded configured source marks the page."""
    states = [result.get("state") for result in results if result.get("state") != DISABLED]
    if not states or all(state == UNAVAILABLE for state in states):
        return SourceProvenance.LOCAL_FALLBACK
    if any(state in (UNAVAILABLE, STALE_CACHE) for state in states):
        return SourceProvenance.STALE_CACHE
    if any(state == LIVE for state in states):
        return SourceProvenance.LIVE
    return SourceProvenance.FRESH_CACHE
