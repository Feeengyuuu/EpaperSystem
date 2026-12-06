"""Capacity-bounded process isolation for slow or untrusted plugin work."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import importlib
import errno
import logging
import logging.config
import math
import multiprocessing
import os
import queue
import signal
import sys
import threading
import time
from typing import Any, Callable, Mapping
from uuid import uuid4
import weakref

from runtime.refresh_contracts import (
    TaskCancelled,
    TaskContext,
    TaskDeadlineExceeded,
)
from runtime.resource_governor import (
    CHROMIUM,
    HEAVY_CHILD,
    PROVIDER_IO_EXCLUSIVE,
    RuntimeResourceGovernor,
)


logger = logging.getLogger(__name__)

DEFAULT_LONG_TASK_TIMEOUT_SECONDS = 180.0
DEFAULT_POLL_INTERVAL_SECONDS = 0.05
DEFAULT_TERMINATE_GRACE_SECONDS = 0.25
QUARANTINE_POLL_MAX_SECONDS = 1.0
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
MAX_RESULT_BYTES = 32 * 1024 * 1024
MAX_PRIMITIVE_ITEMS = 20_000
MAX_PRIMITIVE_DEPTH = 32
# The service process configures logging from this file in inkypi.py.
_SERVICE_LOGGING_CONF = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "logging.conf",
)
_SERVICE_LOG_FORMAT = "%(asctime)s - %(levelname)s - %(name)s - %(message)s"
_SERVICE_LOG_DATEFMT = "%H:%M:%S"

_CURRENT_TASK_CONTEXT: ContextVar[TaskContext | None] = ContextVar(
    "inkypi_long_task_context",
    default=None,
)
_CURRENT_INSTANCE_IDENTITY: ContextVar[InstanceIdentity | None] = ContextVar(
    "inkypi_long_task_identity",
    default=None,
)
_CURRENT_INSTANCE_IDENTITY_VALIDATOR: ContextVar[
    Callable[[InstanceIdentity], bool] | None
] = ContextVar(
    "inkypi_long_task_identity_validator",
    default=None,
)
_CURRENT_PARALLEL_IMAGE_RUNNER: ContextVar[Any | None] = ContextVar(
    "inkypi_parallel_image_runner",
    default=None,
)
_GLOBAL_EXECUTORS: weakref.WeakSet[LongTaskExecutor] = weakref.WeakSet()
_GLOBAL_EXECUTORS_LOCK = threading.Lock()
_STOP = object()
_ADDITIONAL_CHILD_RESOURCE_KINDS = frozenset({CHROMIUM})
_LONG_TASK_CHILD_PROCESS_GROUP_ACTIVE = False


class LongTaskQueueFull(RuntimeError):
    """Raised when the fixed active-plus-queued capacity is exhausted."""


class LongTaskExecutorClosed(RuntimeError):
    """Raised when work is submitted after shutdown begins."""


class LongTaskProcessLeakError(RuntimeError):
    """A child survived the complete terminate/kill/reap sequence."""

    def __init__(self, pid: int | None, process=None, process_group: int | None = None):
        self.pid = pid
        self.process = process
        self.process_group = process_group
        super().__init__("isolated task child could not be reaped")


class LongTaskFailure(RuntimeError):
    """A child-process failure with a safe code and user-facing message."""

    def __init__(self, code: str, public_message: str):
        self.code = str(code or "long_task_failed")[:64]
        self.public_message = _sanitize_message(public_message)
        super().__init__(self.public_message)


@dataclass(frozen=True)
class InstanceIdentity:
    """Immutable identity used to reject ABA/stale plugin results."""

    instance_uuid: str | None
    structural_generation: int | None
    settings_revision: int | None

    def __post_init__(self):
        if self.instance_uuid is not None and not isinstance(self.instance_uuid, str):
            raise TypeError("instance_uuid must be a string or None")
        for name in ("structural_generation", "settings_revision"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise TypeError(f"{name} must be an integer or None")


@dataclass(frozen=True)
class LongTaskResult:
    status: str
    value: Any = None
    error_code: str | None = None
    error: str | None = None


class LongTaskHandle:
    """Thread-safe handle for one queued or running isolated task."""

    def __init__(self, executor: LongTaskExecutor, task_id: str):
        self.id = task_id
        self._executor = executor
        self._done = threading.Event()
        self._cancel_requested = threading.Event()
        self._result: LongTaskResult | None = None
        self._result_lock = threading.Lock()

    @property
    def done(self) -> bool:
        return self._done.is_set()

    @property
    def cancel_requested(self) -> bool:
        return self._cancel_requested.is_set()

    def cancel(self) -> bool:
        return self._executor.cancel(self)

    def result(self, timeout: float | None = None) -> LongTaskResult:
        if not self._done.wait(timeout):
            raise TimeoutError("isolated task did not finish before the wait timeout")
        with self._result_lock:
            if self._result is None:
                raise RuntimeError("isolated task completed without a result")
            return self._result

    def _request_cancel(self) -> bool:
        if self._done.is_set():
            return False
        self._cancel_requested.set()
        return True

    def _set_result(self, result: LongTaskResult) -> bool:
        with self._result_lock:
            if self._result is not None:
                return False
            self._result = result
            self._done.set()
            return True


@dataclass
class _Job:
    task_name: str
    task: Callable[[Any, Any], Any]
    payload: Any
    context: TaskContext
    identity: InstanceIdentity
    identity_validator: Callable[[InstanceIdentity], bool] | None
    resource_kinds: tuple[str, ...]
    handle: LongTaskHandle
    termination_lock: threading.Lock = field(default_factory=threading.Lock)


class _JobCancellationEvent:
    """Expose scheduler or handle cancellation through one TaskContext event."""

    def __init__(self, job: _Job):
        self._job = job

    def is_set(self) -> bool:
        return bool(
            self._job.handle.cancel_requested
            or self._job.context.cancel_event.is_set()
        )


@dataclass
class _PrimitiveBudget:
    bytes_remaining: int
    items_remaining: int = MAX_PRIMITIVE_ITEMS

    def consume(self, size: int = 0) -> None:
        self.items_remaining -= 1
        self.bytes_remaining -= max(0, int(size))
        if self.items_remaining < 0 or self.bytes_remaining < 0:
            raise TypeError("primitive payload exceeds the process boundary limit")


def _copy_primitive(value: Any, *, max_bytes: int, _depth: int = 0, _budget=None):
    if _depth > MAX_PRIMITIVE_DEPTH:
        raise TypeError("primitive payload nesting is too deep")
    budget = _budget or _PrimitiveBudget(max_bytes)
    value_type = type(value)
    if value is None or value_type in {bool, int}:
        budget.consume()
        return value
    if value_type is float:
        if not math.isfinite(value):
            raise TypeError("primitive payload floats must be finite")
        budget.consume()
        return value
    if value_type is str:
        budget.consume(len(value.encode("utf-8")))
        return value
    if value_type is bytes:
        budget.consume(len(value))
        return bytes(value)
    if value_type in {list, tuple}:
        budget.consume()
        copied = [
            _copy_primitive(
                item,
                max_bytes=max_bytes,
                _depth=_depth + 1,
                _budget=budget,
            )
            for item in value
        ]
        return copied if value_type is list else tuple(copied)
    if value_type is dict:
        budget.consume()
        copied = {}
        for key, item in value.items():
            if type(key) is not str:
                raise TypeError("primitive payload mappings require string keys")
            budget.consume(len(key.encode("utf-8")))
            copied[key] = _copy_primitive(
                item,
                max_bytes=max_bytes,
                _depth=_depth + 1,
                _budget=budget,
            )
        return copied
    raise TypeError(
        f"primitive process payload cannot contain {type(value).__name__}"
    )


def _sanitize_message(value: Any) -> str:
    text = " ".join(str(value or "isolated task failed").split())
    return text[:512] or "isolated task failed"


def _is_posix_platform() -> bool:
    return os.name == "posix"


def long_task_child_process_group_active() -> bool:
    """Return whether this process owns the LongTask POSIX process group."""

    return bool(_LONG_TASK_CHILD_PROCESS_GROUP_ACTIVE)


def _enter_long_task_child_process_group() -> None:
    global _LONG_TASK_CHILD_PROCESS_GROUP_ACTIVE
    if not _is_posix_platform():
        return
    os.setsid()
    _LONG_TASK_CHILD_PROCESS_GROUP_ACTIVE = True


def _resolve_task(value: Any) -> Callable[[Any, Any], Any]:
    if callable(value):
        return value
    if isinstance(value, str) and ":" in value:
        module_name, attribute_name = value.rsplit(":", 1)
        candidate = getattr(importlib.import_module(module_name), attribute_name)
        if callable(candidate):
            return candidate
    raise TypeError("isolated tasks must be callables or 'module:callable' strings")


def _configure_child_logging() -> None:
    """Give a spawned child the service log format instead of lastResort.

    A spawned interpreter does not inherit the parent's logging setup, so its
    warnings lost their level, logger and time, and INFO records vanished.
    In-process callers and forked children keep the handlers they already have.
    """

    root = logging.getLogger()
    if multiprocessing.parent_process() is None or root.handlers:
        return
    try:
        logging.config.fileConfig(
            _SERVICE_LOGGING_CONF,
            disable_existing_loggers=False,
        )
    except Exception:
        # Logging setup must never fail the isolated task itself.
        if root.handlers:
            return
        try:
            from utils.secret_redaction import RedactingFormatter as formatter_class
        except Exception:
            formatter_class = logging.Formatter
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            formatter_class(_SERVICE_LOG_FORMAT, _SERVICE_LOG_DATEFMT)
        )
        root.addHandler(handler)
        root.setLevel(logging.INFO)


def _child_main(
    task,
    payload,
    cancel_event,
    process_group_ready_event,
    terminal_hold_event,
    sender,
) -> None:
    try:
        _configure_child_logging()
        _enter_long_task_child_process_group()
        if long_task_child_process_group_active():
            process_group_ready_event.set()
        value = task(payload, cancel_event)
        value = _copy_primitive(value, max_bytes=MAX_RESULT_BYTES)
        message = ("succeeded", value, None, None)
    except LongTaskFailure as error:
        message = ("failed", None, error.code, error.public_message)
    except TaskDeadlineExceeded as error:
        message = (
            "abandoned",
            None,
            "deadline_expired",
            _sanitize_message(error),
        )
    except TaskCancelled as error:
        message = ("canceled", None, "task_canceled", _sanitize_message(error))
    except BaseException as error:
        # Exception text may contain prompts, credentials, or remote response data.
        message = (
            "failed",
            None,
            type(error).__name__[:64],
            "isolated task failed",
        )
    finally:
        try:
            sender.send(message)
        finally:
            # Keep the session leader alive after publishing every terminal
            # message. The parent can now reap the exact PGID without a PID
            # reuse window between result delivery and group cleanup.
            if long_task_child_process_group_active():
                terminal_hold_event.wait()
            try:
                sender.close()
            except Exception:
                pass


@contextmanager
def bind_long_task_runtime(
    context: TaskContext,
    instance_identity: InstanceIdentity,
    identity_validator: Callable[[InstanceIdentity], bool] | None = None,
    *,
    parallel_image_runner: Any | None = None,
):
    """Bind refresh identity and its optional parent-only validator."""

    if not isinstance(instance_identity, InstanceIdentity):
        raise TypeError("instance_identity must be an InstanceIdentity")
    if (
        identity_validator is not None
        and not callable(identity_validator)
    ):
        raise TypeError("identity_validator must be callable or None")
    context_token = _CURRENT_TASK_CONTEXT.set(context)
    identity_token = _CURRENT_INSTANCE_IDENTITY.set(instance_identity)
    validator_token = _CURRENT_INSTANCE_IDENTITY_VALIDATOR.set(
        identity_validator
    )
    parallel_runner_token = _CURRENT_PARALLEL_IMAGE_RUNNER.set(
        parallel_image_runner
    )
    try:
        yield
    finally:
        _CURRENT_PARALLEL_IMAGE_RUNNER.reset(parallel_runner_token)
        _CURRENT_INSTANCE_IDENTITY_VALIDATOR.reset(validator_token)
        _CURRENT_INSTANCE_IDENTITY.reset(identity_token)
        _CURRENT_TASK_CONTEXT.reset(context_token)


def current_task_context() -> TaskContext | None:
    return _CURRENT_TASK_CONTEXT.get()


def current_instance_identity() -> InstanceIdentity | None:
    return _CURRENT_INSTANCE_IDENTITY.get()


def current_instance_identity_validator() -> Callable[[InstanceIdentity], bool] | None:
    """Return the parent-only stale-result validator bound to this refresh."""

    return _CURRENT_INSTANCE_IDENTITY_VALIDATOR.get()


def current_parallel_image_runner() -> Any | None:
    """Return the parent-owned image-stage runner bound to this refresh."""

    return _CURRENT_PARALLEL_IMAGE_RUNNER.get()


def task_context_or_default(
    timeout_seconds: float = DEFAULT_LONG_TASK_TIMEOUT_SECONDS,
) -> TaskContext:
    context = current_task_context()
    if context is not None:
        return context
    timeout = max(0.01, min(DEFAULT_LONG_TASK_TIMEOUT_SECONDS, float(timeout_seconds)))
    return TaskContext.never_cancelled(
        deadline_monotonic=time.monotonic() + timeout,
    )


class LongTaskExecutor:
    """Run at most one child process with a strictly bounded waiting queue."""

    def __init__(
        self,
        tasks: Mapping[str, Any],
        *,
        max_workers: int = 1,
        max_queue: int = 1,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        terminate_grace_seconds: float = DEFAULT_TERMINATE_GRACE_SECONDS,
        start_method: str = "spawn",
        register_global: bool = False,
        resource_governor=None,
        multiprocessing_context=None,
    ):
        if int(max_workers) != 1:
            raise ValueError("LongTaskExecutor currently requires exactly one worker")
        if isinstance(max_queue, bool) or int(max_queue) < 0:
            raise ValueError("max_queue must be a non-negative integer")
        self._tasks = {
            str(name): _resolve_task(task)
            for name, task in dict(tasks).items()
        }
        if not self._tasks:
            raise ValueError("at least one isolated task must be registered")
        self._max_queue = int(max_queue)
        self._poll_interval = max(0.005, float(poll_interval_seconds))
        self._terminate_grace = max(0.01, float(terminate_grace_seconds))
        self._resource_governor = (
            resource_governor
            if resource_governor is not None
            else RuntimeResourceGovernor()
        )
        self._mp = (
            multiprocessing_context
            if multiprocessing_context is not None
            else multiprocessing.get_context(start_method)
        )
        self._slots = threading.BoundedSemaphore(1 + self._max_queue)
        self._queue: queue.Queue[_Job | object] = queue.Queue()
        self._lock = threading.Lock()
        self._jobs: dict[str, _Job] = {}
        self._active: dict[str, Any] = {}
        self._quarantined_leases: dict[str, tuple[Any, ...]] = {}
        self._closed = False
        self._coordinator = threading.Thread(
            target=self._coordinate,
            name="inkypi-long-task-executor",
            daemon=True,
        )
        self._coordinator.start()
        if register_global:
            with _GLOBAL_EXECUTORS_LOCK:
                _GLOBAL_EXECUTORS.add(self)

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    @property
    def active_processes(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(
                sorted(
                    process.pid
                    for process in self._active.values()
                    if process.pid is not None
                )
            )

    def submit(
        self,
        task_name: str,
        payload: Any,
        *,
        context: TaskContext,
        instance_identity: InstanceIdentity,
        identity_validator: Callable[[InstanceIdentity], bool] | None = None,
        resource_kinds=(),
    ) -> LongTaskHandle:
        task_name = str(task_name)
        task = self._tasks.get(task_name)
        if task is None:
            raise KeyError(f"unknown isolated task: {task_name}")
        if not isinstance(instance_identity, InstanceIdentity):
            raise TypeError("instance_identity must be an InstanceIdentity")
        if identity_validator is not None and not callable(identity_validator):
            raise TypeError("identity_validator must be callable")
        resource_kinds = self._normalize_resource_kinds(resource_kinds)
        payload = _copy_primitive(payload, max_bytes=MAX_PAYLOAD_BYTES)
        with self._lock:
            if self._closed:
                raise LongTaskExecutorClosed("isolated task executor is closed")
            if not self._slots.acquire(blocking=False):
                raise LongTaskQueueFull("isolated task queue is full")
            task_id = uuid4().hex
            handle = LongTaskHandle(self, task_id)
            job = _Job(
                task_name,
                task,
                payload,
                context,
                instance_identity,
                identity_validator,
                resource_kinds,
                handle,
            )
            self._jobs[task_id] = job
        self._queue.put(job)
        return handle

    def cancel(self, handle_or_id: LongTaskHandle | str) -> bool:
        task_id = (
            handle_or_id.id
            if isinstance(handle_or_id, LongTaskHandle)
            else str(handle_or_id)
        )
        with self._lock:
            job = self._jobs.get(task_id)
        return job.handle._request_cancel() if job is not None else False

    def shutdown(self, *, deadline_monotonic: float) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                jobs = tuple(self._jobs.values())
                self._queue.put(_STOP)
            else:
                jobs = tuple(self._jobs.values())
        for job in jobs:
            job.handle._request_cancel()

        remaining = max(0.0, float(deadline_monotonic) - time.monotonic())
        self._coordinator.join(remaining)
        if self._coordinator.is_alive():
            with self._lock:
                active = [
                    (self._jobs.get(task_id), process)
                    for task_id, process in self._active.items()
                ]
            for job, process in active:
                if job is not None:
                    self._terminate_process(job, process)
            remaining = max(0.0, float(deadline_monotonic) - time.monotonic())
            self._coordinator.join(remaining)
        if self._coordinator.is_alive():
            logger.error("Long-task executor did not stop before its shutdown deadline")

    def _coordinate(self) -> None:
        while True:
            item = self._queue.get()
            if item is _STOP:
                return
            job = item
            try:
                if job.handle.cancel_requested:
                    result = LongTaskResult(
                        "canceled",
                        error_code="task_canceled",
                        error="isolated task was canceled before it started",
                    )
                else:
                    result = self._run_job(job)
                job.handle._set_result(result)
            except Exception:
                logger.exception("Long-task coordinator failed safely")
                job.handle._set_result(
                    LongTaskResult(
                        "failed",
                        error_code="executor_failed",
                        error="isolated task executor failed",
                    )
                )
            finally:
                with self._lock:
                    self._jobs.pop(job.handle.id, None)
                self._slots.release()

    def _run_job(self, job: _Job) -> LongTaskResult:
        aborted = self._abort_result(job)
        if aborted is not None:
            return aborted

        admission_context = TaskContext(
            _JobCancellationEvent(job),
            job.context.deadline_monotonic,
            job.context.clock,
        )
        leases = []
        try:
            for kind in (
                HEAVY_CHILD,
                PROVIDER_IO_EXCLUSIVE,
                *job.resource_kinds,
            ):
                leases.append(
                    self._resource_governor.acquire(kind, {}, admission_context)
                )
            aborted = self._abort_result(job)
            if aborted is not None:
                return aborted
            return self._run_job_admitted(job)
        except LongTaskProcessLeakError as leak:
            # A live child still owns every resource admitted for this job.
            # Transfer those leases into a quarantine instead of publishing
            # success or allowing another heavy child to start. They are the
            # process-wide heavy-child and provider-exclusive capacity, so the
            # quarantine ends when the child does: a killed child on a small
            # board can outlive the reap window by a moment, and permits held
            # past its exit would starve every later fetch until a restart.
            with self._lock:
                self._quarantined_leases[job.handle.id] = tuple(leases)
            leases = []
            logger.error(
                "Isolated task child outlived its reap window; its capacity is held "
                "until it exits. | task: %s | pid: %s",
                job.task_name,
                leak.pid,
            )
            threading.Thread(
                target=self._release_quarantine_when_child_is_gone,
                args=(job.handle.id, job.task_name, leak.process, leak.process_group),
                name="inkypi-long-task-quarantine",
                daemon=True,
            ).start()
            return LongTaskResult(
                "failed",
                error_code="child_process_leaked",
                error="isolated task child could not be reaped",
            )
        except (TaskCancelled, TaskDeadlineExceeded):
            aborted = self._abort_result(job)
            if aborted is not None:
                return aborted
            return LongTaskResult(
                "canceled",
                error_code="task_canceled",
                error="isolated task was canceled during resource admission",
            )
        finally:
            for lease in reversed(leases):
                lease.release()

    def _run_job_admitted(self, job: _Job) -> LongTaskResult:
        """Start and reap one child after all parent-owned permits are held."""

        receiver, sender = self._mp.Pipe(duplex=False)
        cancel_event = self._mp.Event()
        process_group_ready_event = self._mp.Event()
        terminal_hold_event = self._mp.Event()
        process = self._mp.Process(
            target=_child_main,
            args=(
                job.task,
                job.payload,
                cancel_event,
                process_group_ready_event,
                terminal_hold_event,
                sender,
            ),
            name=f"inkypi-long-task-{job.task_name}",
        )
        try:
            process.start()
        except Exception:
            receiver.close()
            sender.close()
            return LongTaskResult(
                "failed",
                error_code="process_start_failed",
                error="isolated task process could not start",
            )
        sender.close()
        with self._lock:
            self._active[job.handle.id] = process

        try:
            while True:
                aborted = self._abort_result(job)
                if aborted is not None:
                    # Cancellation here is forced process termination. A child
                    # can be stopped while holding a multiprocessing.Event's
                    # semaphore; setting that event first can block forever
                    # and retain every parent-owned provider/resource permit.
                    # Signal the OS process directly, without a child-owned lock.
                    self._terminate_process(
                        job,
                        process,
                        process_group_ready_event,
                    )
                    return aborted

                if receiver.poll(self._poll_interval):
                    try:
                        message = receiver.recv()
                    except EOFError:
                        message = None
                    result = self._decode_message(message)
                    return self._validate_identity(job, result)

                if not process.is_alive():
                    process.join(timeout=0)
                    if receiver.poll(self._poll_interval):
                        try:
                            message = receiver.recv()
                        except EOFError:
                            message = None
                        return self._validate_identity(
                            job,
                            self._decode_message(message),
                        )
                    return LongTaskResult(
                        "failed",
                        error_code="child_exited",
                        error="isolated task process exited without a result",
                    )
        finally:
            receiver.close()
            reaped = self._reap_process_tree(
                job,
                process,
                process_group_ready_event,
            )
            if reaped:
                # shutdown can still be joining the same process while the
                # coordinator finishes reaping. Keep its OS handle alive until
                # that termination finishes (notably on Windows).
                with job.termination_lock:
                    with self._lock:
                        self._active.pop(job.handle.id, None)
                    try:
                        process.close()
                    except (OSError, ValueError):
                        pass
            else:
                raise LongTaskProcessLeakError(
                    getattr(process, "pid", None),
                    process,
                    self._claimed_child_process_group(
                        process,
                        process_group_ready_event,
                    ),
                )

    def _release_quarantine_when_child_is_gone(
        self,
        task_id: str,
        task_name: str,
        process,
        process_group: int | None,
    ) -> None:
        """Watch one leaked child and return its capacity once it has exited.

        Runs on its own thread because the owner may shut the executor down
        straight after the failure, which ends the coordinator. The child and
        its group were already sent SIGKILL; this only observes.
        """

        started = time.monotonic()
        pid = getattr(process, "pid", None)  # unreadable once the handle is closed
        interval = self._poll_interval
        while not self._quarantined_child_is_gone(process, process_group):
            time.sleep(interval)
            interval = min(QUARANTINE_POLL_MAX_SECONDS, interval * 2)
        with self._lock:
            leases = self._quarantined_leases.pop(task_id, ())
            self._active.pop(task_id, None)
        try:
            process.close()
        except (AttributeError, OSError, ValueError):
            pass
        for lease in reversed(leases):
            lease.release()
        logger.warning(
            "Isolated task child exited after its reap window; capacity released. "
            "| task: %s | pid: %s | waited_seconds: %.1f",
            task_name,
            pid,
            time.monotonic() - started,
        )

    def _quarantined_child_is_gone(self, process, process_group: int | None) -> bool:
        # Anything unexpected reads as "still there": holding capacity too long
        # is the safe side of this check.
        try:
            if process.is_alive():
                return False
            process.join(timeout=0)
            return process_group is None or not self._process_group_exists(
                process_group
            )
        except Exception:
            return False

    @staticmethod
    def _normalize_resource_kinds(resource_kinds) -> tuple[str, ...]:
        if resource_kinds is None:
            return ()
        if isinstance(resource_kinds, (str, bytes)):
            raise TypeError("resource_kinds must be an iterable of resource names")
        try:
            values = tuple(str(kind or "").strip() for kind in resource_kinds)
        except TypeError:
            raise TypeError(
                "resource_kinds must be an iterable of resource names"
            ) from None
        if any(not kind for kind in values):
            raise ValueError("resource kinds must be non-empty")
        if len(set(values)) != len(values):
            raise ValueError("resource kinds must be unique")
        unsupported = set(values) - _ADDITIONAL_CHILD_RESOURCE_KINDS
        if unsupported:
            raise ValueError(
                "unsupported child resource kinds: "
                + ", ".join(sorted(unsupported))
            )
        # Keep this fail-closed even though the current allowlist has one item;
        # adding another resource requires an explicit lock-order review.
        return tuple(sorted(values))

    @staticmethod
    def _decode_message(message) -> LongTaskResult:
        if not isinstance(message, tuple) or len(message) != 4:
            return LongTaskResult(
                "failed",
                error_code="invalid_child_result",
                error="isolated task returned an invalid result",
            )
        status, value, error_code, error = message
        if status not in {"succeeded", "failed", "canceled", "abandoned"}:
            return LongTaskResult(
                "failed",
                error_code="invalid_child_status",
                error="isolated task returned an invalid status",
            )
        return LongTaskResult(status, value, error_code, error)

    @staticmethod
    def _validate_identity(job: _Job, result: LongTaskResult) -> LongTaskResult:
        if result.status != "succeeded" or job.identity_validator is None:
            return result
        try:
            current = bool(job.identity_validator(job.identity))
        except Exception:
            logger.exception("Long-task identity validation failed safely")
            return LongTaskResult(
                "failed",
                error_code="identity_validation_failed",
                error="plugin identity could not be revalidated",
            )
        if current:
            return result
        return LongTaskResult(
            "stale",
            error_code="stale_instance",
            error="plugin instance changed while isolated work was running",
        )

    @staticmethod
    def _abort_result(job: _Job) -> LongTaskResult | None:
        if job.handle.cancel_requested:
            return LongTaskResult(
                "canceled",
                error_code="task_canceled",
                error="isolated task was canceled",
            )
        try:
            job.context.raise_if_cancelled()
        except TaskDeadlineExceeded as error:
            return LongTaskResult(
                "abandoned",
                error_code="deadline_expired",
                error=_sanitize_message(error),
            )
        except TaskCancelled as error:
            return LongTaskResult(
                "canceled",
                error_code="task_canceled",
                error=_sanitize_message(error),
            )
        return None

    def _reap_process_tree(
        self,
        job: _Job,
        process,
        process_group_ready_event,
    ) -> bool:
        process_group = self._claimed_child_process_group(
            process,
            process_group_ready_event,
        )
        if process_group is None:
            process.join(timeout=self._terminate_grace)
            try:
                if not process.is_alive():
                    process.join(timeout=0)
                    return True
            except (AssertionError, ValueError):
                return False
        return self._terminate_process(
            job,
            process,
            process_group_ready_event,
        )

    def _terminate_process(
        self,
        job: _Job,
        process,
        process_group_ready_event=None,
    ) -> bool:
        with job.termination_lock:
            process_group = self._claimed_child_process_group(
                process,
                process_group_ready_event,
            )
            if process_group is not None:
                return self._terminate_process_group(process, process_group)
            try:
                alive = process.is_alive()
            except (AssertionError, ValueError):
                return False
            if not alive:
                process.join(timeout=0)
                return True
            try:
                process.terminate()
            except (OSError, AttributeError):
                pass
            process.join(timeout=self._terminate_grace)
            if process.is_alive():
                try:
                    process.kill()
                except (OSError, AttributeError):
                    pass
                process.join(timeout=self._terminate_grace)
            try:
                return not process.is_alive()
            except (AssertionError, ValueError):
                return False

    @staticmethod
    def _claimed_child_process_group(
        process,
        process_group_ready_event=None,
    ) -> int | None:
        if not _is_posix_platform():
            return None
        ready = False
        if process_group_ready_event is not None:
            try:
                ready = bool(process_group_ready_event.is_set())
            except (AttributeError, OSError, ValueError):
                ready = False
        if not ready:
            return LongTaskExecutor._verified_child_process_group(process)
        try:
            process_group = int(process.pid)
            parent_group = int(os.getpgrp())
        except (AttributeError, OSError, TypeError, ValueError):
            return None
        if process_group <= 1 or process_group == parent_group:
            return None
        return process_group

    @staticmethod
    def _verified_child_process_group(process) -> int | None:
        if not _is_posix_platform():
            return None
        try:
            pid = int(process.pid)
            process_group = int(os.getpgid(pid))
            parent_group = int(os.getpgrp())
        except (AttributeError, OSError, TypeError, ValueError):
            return None
        if pid <= 1 or process_group != pid or process_group == parent_group:
            return None
        return process_group

    def _terminate_process_group(self, process, process_group: int) -> bool:
        try:
            os.killpg(process_group, signal.SIGTERM)
        except OSError:
            pass
        process.join(timeout=self._terminate_grace)

        # Always follow with a group SIGKILL. The direct child may honor TERM
        # before a Chromium grandchild does; checking only Process.is_alive()
        # would otherwise strand that descendant outside parent accounting.
        try:
            os.killpg(process_group, signal.SIGKILL)
        except OSError:
            pass
        process.join(timeout=self._terminate_grace)
        try:
            direct_child_reaped = not process.is_alive()
        except (AssertionError, ValueError):
            return False
        return bool(
            direct_child_reaped
            and self._wait_for_process_group_exit(process_group)
        )

    def _wait_for_process_group_exit(self, process_group: int) -> bool:
        deadline = time.monotonic() + self._terminate_grace
        while self._process_group_exists(process_group):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.005, remaining))
        return True

    @staticmethod
    def _process_group_exists(process_group: int) -> bool:
        try:
            os.killpg(process_group, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError as error:
            return error.errno != errno.ESRCH
        return True


def shutdown_long_task_executors(*, deadline_monotonic: float) -> None:
    with _GLOBAL_EXECUTORS_LOCK:
        executors = tuple(_GLOBAL_EXECUTORS)
    for executor in executors:
        executor.shutdown(deadline_monotonic=deadline_monotonic)
