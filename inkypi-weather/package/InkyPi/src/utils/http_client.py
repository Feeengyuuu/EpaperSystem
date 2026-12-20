"""Shared, deadline-aware HTTP transport with bounded response ownership."""

from __future__ import annotations

import codecs
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import json as json_module
import logging
import operator
import os
from pathlib import Path
import tempfile
import threading
import time
from types import MappingProxyType
from typing import Generic, Mapping, Optional, TypeVar
from urllib.parse import urlparse, urlsplit, urlunsplit

import requests
from urllib3.exceptions import ConnectTimeoutError
from urllib3.util.retry import Retry

from runtime.long_task_executor import current_task_context
from runtime.refresh_contracts import TaskContext, TaskDeadlineExceeded
from runtime.resource_governor import RuntimeResourceGovernor
from utils.atomic_file import fsync_directory


logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_JSON_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_RESPONSE_MAX_BYTES = 25 * 1024 * 1024
RETRYABLE_METHODS = frozenset({"GET", "HEAD"})
RETRYABLE_STATUSES = {429, 502, 503, 504}
_CHUNK_BYTES = 64 * 1024


class HttpClientError(RuntimeError):
    """Base class for bounded transport failures."""


class HttpStatusError(HttpClientError):
    def __init__(self, method, url, status):
        self.method = str(method).upper()
        self.url = _safe_url(url)
        self.status = int(status)
        super().__init__(f"{self.method} {self.url} returned HTTP {self.status}")


class ResponseTooLarge(HttpClientError):
    def __init__(self, max_bytes):
        self.max_bytes = int(max_bytes)
        super().__init__(f"HTTP response exceeded {self.max_bytes} bytes")


class HttpDecodeError(HttpClientError):
    pass


T = TypeVar("T")


@dataclass(frozen=True)
class HttpResult(Generic[T]):
    status: int
    data: T
    headers: Mapping[str, str]
    url: str


class TimeoutSession(requests.Session):
    """Compatibility Session that always applies a finite timeout.

    Inside a bound refresh task, direct session calls also honor that task's
    cancellation and deadline. HttpClient requests already carry their own
    bounded context and pass through unchanged.
    """

    def request(self, method, url, **kwargs):
        context = None if _OWNED_REQUEST.active else current_task_context()
        if context is None:
            kwargs.setdefault("timeout", DEFAULT_TIMEOUT_SECONDS)
            return super().request(method, url, **kwargs)
        kwargs["timeout"] = _bounded_timeout(kwargs.get("timeout"), context)
        with DeadlineRetry.for_context(context):
            return super().request(method, url, **kwargs)


class _OwnedRequestState(threading.local):
    active = False
    observation = None


_OWNED_REQUEST = _OwnedRequestState()


@dataclass
class ReadFailureObservation:
    """Evidence for one source fetch. Never retain URLs, response bodies or exceptions."""

    blocked: bool = False
    reading: bool = False
    connection_retry: bool = False

    def transient(self, error):
        if self.blocked or not self.reading:
            return False
        if isinstance(error, TaskDeadlineExceeded):
            # A slow resolver can consume the entire source deadline before a
            # successful adapter retry gets to read the response body.
            return self.connection_retry
        if type(error) is HttpClientError:
            error = error.__cause__
        return isinstance(error, (requests.Timeout, requests.ConnectionError)) and not isinstance(
            error, (requests.exceptions.SSLError, requests.exceptions.ProxyError)
        )


@contextmanager
def observe_http_reads():
    """Collect retry evidence for the caller without changing transport policy."""
    previous = _OWNED_REQUEST.observation
    _OWNED_REQUEST.observation = observation = ReadFailureObservation()
    try:
        yield observation
    finally:
        _OWNED_REQUEST.observation = previous


@contextmanager
def _owned_request():
    previous = _OWNED_REQUEST.active
    _OWNED_REQUEST.active = True
    try:
        yield
    finally:
        _OWNED_REQUEST.active = previous


class DeadlineRetry(Retry):
    """urllib3 retry policy whose waits cannot exceed the active TaskContext."""

    _state = threading.local()

    @classmethod
    @contextmanager
    def for_context(cls, context):
        previous = getattr(cls._state, "context", None)
        cls._state.context = context
        try:
            yield
        finally:
            cls._state.context = previous

    @classmethod
    @contextmanager
    def guard_retries(cls, check):
        """Let a shorter, optional operation decline a retry before urllib3 waits."""
        previous = getattr(cls._state, "retry_guard", None)
        cls._state.retry_guard = check
        try:
            yield
        finally:
            cls._state.retry_guard = previous

    def sleep(self, response=None):
        observation = _OWNED_REQUEST.observation
        if observation is not None and (self.history or response is not None):
            if response is None and isinstance(self.history[-1].error, ConnectTimeoutError):
                observation.connection_retry = True
            else:
                # Even a later DNS failure must not accelerate a status, TLS or proxy retry.
                observation.blocked = True
        delay = self.get_retry_after(response) if response is not None else None
        if delay is None:
            delay = self.get_backoff_time()
        guard = getattr(self._state, "retry_guard", None)
        if guard is not None:
            guard(delay or 0.0)
        context = getattr(self._state, "context", None)
        if context is not None:
            context.raise_if_cancelled()
        if not delay or delay <= 0:
            return
        if context is None:
            time.sleep(delay)
            return
        remaining = context.remaining_seconds()
        if delay >= remaining:
            raise TaskDeadlineExceeded("HTTP retry delay exceeds task deadline")
        context.cancel_event.wait(delay)
        context.raise_if_cancelled()


def _retry_policy():
    return DeadlineRetry(
        total=1,
        connect=1,
        read=0,
        status=1,
        allowed_methods=RETRYABLE_METHODS,
        status_forcelist=RETRYABLE_STATUSES,
        respect_retry_after_header=True,
        backoff_factor=0.5,
        raise_on_status=False,
    )


_HTTP_SESSION: Optional[requests.Session] = None
_HTTP_CLIENT = None
_HTTP_RESOURCE_GOVERNOR = RuntimeResourceGovernor()
_SESSION_LOCK = threading.RLock()
_PROXY_ENV_NAMES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
)
_DEAD_LOCAL_PROXY_HOSTS = {"127.0.0.1", "localhost", "::1"}
_DEAD_LOCAL_PROXY_PORTS = {0, 9}


def _safe_url(value):
    parsed = urlsplit(str(value or ""))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def _is_dead_local_proxy(value: str) -> bool:
    proxy = str(value or "").strip()
    if not proxy:
        return False
    candidate = proxy if "://" in proxy else f"http://{proxy}"
    try:
        parsed = urlparse(candidate)
        port = parsed.port
    except ValueError:
        return False
    host = str(parsed.hostname or "").strip().lower()
    return host in _DEAD_LOCAL_PROXY_HOSTS and port in _DEAD_LOCAL_PROXY_PORTS


def sanitize_dead_local_proxy_environment() -> dict[str, str]:
    """Remove known-dead local proxy variables from the process environment."""

    removed = {}
    for name in _PROXY_ENV_NAMES:
        value = os.environ.get(name)
        if _is_dead_local_proxy(value):
            removed[name] = value
            os.environ.pop(name, None)
    if removed:
        logger.warning(
            "Removed dead local proxy environment variables: %s",
            ", ".join(sorted(removed)),
        )
    return removed


def _disable_dead_local_proxy(session: requests.Session) -> None:
    removed = sanitize_dead_local_proxy_environment()
    if removed and session.trust_env:
        logger.warning("Ignoring dead local proxy environment for shared HTTP session")
        session.trust_env = False


def get_http_session() -> requests.Session:
    """Return the fully configured shared compatibility Session."""

    global _HTTP_SESSION

    session = _HTTP_SESSION
    if session is None:
        with _SESSION_LOCK:
            if _HTTP_SESSION is None:
                session = TimeoutSession()
                _disable_dead_local_proxy(session)
                session.headers.update(
                    {"User-Agent": "InkyPi/1.0 (https://github.com/fatihak/InkyPi/)"}
                )
                adapter = requests.adapters.HTTPAdapter(
                    pool_connections=10,
                    pool_maxsize=10,
                    max_retries=_retry_policy(),
                    pool_block=False,
                )
                session.mount("http://", adapter)
                session.mount("https://", adapter)
                session._inkypi_adapter_retries = True
                _HTTP_SESSION = session
            else:
                session = _HTTP_SESSION
    _disable_dead_local_proxy(session)
    return session


class HttpClient:
    """Consume, size-check, and close every response inside one adapter."""

    def __init__(
        self,
        *,
        session=None,
        owns_session=False,
        resource_governor=None,
        max_attempts=None,
    ):
        self.session = session if session is not None else get_http_session()
        self.owns_session = bool(owns_session)
        if max_attempts is not None and (type(max_attempts) is not int or max_attempts not in (1, 2)):
            raise ValueError("max_attempts must be 1, 2, or None")
        self.max_attempts = max_attempts
        self.resource_governor = (
            _HTTP_RESOURCE_GOVERNOR
            if resource_governor is None
            else resource_governor
        )
        if not callable(getattr(self.resource_governor, "acquire", None)):
            raise TypeError("resource_governor must provide acquire")
        self._closed = False

    def request_json(
        self,
        method,
        url,
        *,
        context=None,
        max_bytes=DEFAULT_JSON_MAX_BYTES,
        timeout=None,
        **kwargs,
    ):
        result = self.request_bytes(
            method,
            url,
            context=context,
            max_bytes=max_bytes,
            timeout=timeout,
            **kwargs,
        )
        try:
            data = json_module.loads(result.data)
        except (UnicodeDecodeError, json_module.JSONDecodeError, TypeError) as error:
            raise HttpDecodeError(
                f"invalid JSON response from {_safe_url(url)}"
            ) from error
        return HttpResult(result.status, data, result.headers, result.url)

    def request_text(
        self,
        method,
        url,
        *,
        context=None,
        max_bytes=DEFAULT_JSON_MAX_BYTES,
        timeout=None,
        encoding="utf-8",
        errors="strict",
        **kwargs,
    ):
        result = self.request_bytes(
            method,
            url,
            context=context,
            max_bytes=max_bytes,
            timeout=timeout,
            **kwargs,
        )
        try:
            data = result.data.decode(encoding, errors=errors)
        except UnicodeError as error:
            raise HttpDecodeError(
                f"invalid text response from {_safe_url(url)}"
            ) from error
        return HttpResult(result.status, data, result.headers, result.url)

    def request_text_head(
        self,
        method,
        url,
        *,
        context=None,
        max_bytes=DEFAULT_JSON_MAX_BYTES,
        timeout=None,
        encoding="utf-8",
        **kwargs,
    ):
        """The page's first ``max_bytes`` as text (a character cut at the end dropped), for a page
        whose useful part comes first; a longer page is cut there instead of refused."""
        result = self._request_owned(
            method,
            url,
            context=context,
            max_bytes=max_bytes,
            timeout=timeout,
            consumer=_read_response_head,
            **kwargs,
        )
        try:
            data = codecs.getincrementaldecoder(encoding)().decode(result.data, final=False)
        except UnicodeError as error:
            raise HttpDecodeError(
                f"invalid text response from {_safe_url(url)}"
            ) from error
        return HttpResult(result.status, data, result.headers, result.url)

    def request_bytes(
        self,
        method,
        url,
        *,
        context=None,
        max_bytes=DEFAULT_RESPONSE_MAX_BYTES,
        timeout=None,
        **kwargs,
    ):
        return self._request_owned(
            method,
            url,
            context=context,
            max_bytes=max_bytes,
            timeout=timeout,
            consumer=read_limited_response,
            **kwargs,
        )

    def stream_to_file(
        self,
        method,
        url,
        path,
        *,
        context=None,
        max_bytes=DEFAULT_RESPONSE_MAX_BYTES,
        timeout=None,
        mode=0o600,
        **kwargs,
    ):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        return self._request_owned(
            method,
            url,
            context=context,
            max_bytes=max_bytes,
            timeout=timeout,
            consumer=lambda response, limit, active_context: _stream_response_atomic(
                response,
                target,
                limit,
                active_context,
                mode,
            ),
            **kwargs,
        )

    def _request_owned(
        self,
        method,
        url,
        *,
        context,
        max_bytes,
        timeout,
        consumer,
        **kwargs,
    ):
        if self._closed:
            raise RuntimeError("HTTP client is closed")
        limit = _positive_bytes(max_bytes)
        context = _request_context(context, timeout)
        method = str(method).upper()
        with self.resource_governor.acquire(
            "provider_io",
            {"host": str(url)},
            context,
        ):
            return self._request_owned_admitted(
                method,
                url,
                context=context,
                max_bytes=limit,
                timeout=timeout,
                consumer=consumer,
                **kwargs,
            )

    def _request_owned_admitted(
        self,
        method,
        url,
        *,
        context,
        max_bytes,
        timeout,
        consumer,
        **kwargs,
    ):
        """Own one response while a central provider capacity token is held."""

        limit = max_bytes
        observation = _OWNED_REQUEST.observation
        if observation is not None:
            observation.reading = method in RETRYABLE_METHODS
            observation.connection_retry = False
            if not observation.reading:
                observation.blocked = True
        managed_retries = bool(
            getattr(self.session, "_inkypi_adapter_retries", False)
        )
        attempts = 1 if managed_retries or method not in RETRYABLE_METHODS else 2
        if self.max_attempts is not None:
            attempts = min(attempts, self.max_attempts)

        for attempt in range(attempts):
            context.raise_if_cancelled()
            request_kwargs = dict(kwargs)
            request_kwargs["stream"] = True
            request_kwargs["timeout"] = _bounded_timeout(timeout, context)
            retry_scope = (
                DeadlineRetry.for_context(context)
                if managed_retries
                else nullcontext()
            )
            try:
                with retry_scope, _owned_request():
                    response = self.session.request(method, url, **request_kwargs)
            except requests.RequestException as error:
                raise HttpClientError(
                    f"{method} {_safe_url(url)} transport failed"
                ) from error
            try:
                status = int(response.status_code)
                if observation is not None and not 200 <= status < 300:
                    observation.blocked = True
                if status in RETRYABLE_STATUSES and attempt + 1 < attempts:
                    delay = _manual_retry_delay(response, attempt)
                    _close_response(response)
                    _wait_for_retry(context, delay)
                    continue
                if not 200 <= status < 300:
                    raise HttpStatusError(method, url, status)
                data = consumer(response, limit, context)
                headers = MappingProxyType(
                    {str(key): str(value) for key, value in response.headers.items()}
                )
                final_url = _safe_url(getattr(response, "url", url))
                context.raise_if_cancelled()
                if observation is not None:
                    observation.reading = False
                return HttpResult(status, data, headers, final_url)
            finally:
                _close_response(response)
        raise HttpClientError("HTTP request exhausted retry policy")

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self.owns_session:
            self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def create_single_attempt_http_client():
    """Own a no-retry transport when the caller owns a shared retry budget."""
    session = TimeoutSession()
    _disable_dead_local_proxy(session)
    return HttpClient(session=session, owns_session=True, max_attempts=1)


@contextmanager
def provider_io_lease(
    url,
    *,
    context=None,
    timeout=None,
    resource_governor=None,
):
    """Bound direct third-party transports to the central provider capacity."""

    active_context = _request_context(context, timeout)
    governor = (
        _HTTP_RESOURCE_GOVERNOR
        if resource_governor is None
        else resource_governor
    )
    acquire = getattr(governor, "acquire", None)
    if not callable(acquire):
        raise TypeError("resource_governor must provide acquire")
    with acquire(
        "provider_io",
        {"host": str(url)},
        active_context,
    ):
        yield active_context


def _positive_bytes(value):
    try:
        number = operator.index(value)
    except TypeError:
        raise ValueError("max_bytes must be a positive integer") from None
    if number <= 0:
        raise ValueError("max_bytes must be a positive integer")
    return number


def _request_context(context, timeout):
    if context is not None:
        return context
    if timeout is None:
        seconds = DEFAULT_TIMEOUT_SECONDS
    elif isinstance(timeout, (tuple, list)):
        seconds = max(float(item) for item in timeout)
    else:
        seconds = float(timeout)
    seconds = max(0.001, min(900.0, seconds))
    task = current_task_context()
    if task is None:
        return TaskContext.never_cancelled(
            deadline_monotonic=time.monotonic() + seconds,
        )
    # Keep the per-request budget, but never outlive the bound refresh task.
    return TaskContext(
        task.cancel_event,
        min(task.deadline_monotonic, task.clock() + seconds),
        task.clock,
    )


def _bounded_timeout(timeout, context):
    context.raise_if_cancelled()
    remaining = max(0.001, context.remaining_seconds())
    requested = DEFAULT_TIMEOUT_SECONDS if timeout is None else timeout
    if isinstance(requested, (tuple, list)):
        if len(requested) != 2:
            raise ValueError("timeout tuple must contain connect and read values")
        return tuple(
            max(0.001, min(float(item), remaining))
            for item in requested
        )
    return max(0.001, min(float(requested), remaining))


def read_limited_response(response, limit, context):
    """Read a streamed response up to the decoded byte limit. The caller owns the response."""
    context.raise_if_cancelled()
    content_length = response.headers.get("Content-Length")
    if content_length is not None:
        try:
            if int(content_length) > limit:
                raise ResponseTooLarge(limit)
        except (TypeError, ValueError):
            pass
    payload = bytearray()
    for chunk in response.iter_content(chunk_size=_CHUNK_BYTES):
        context.raise_if_cancelled()
        if not chunk:
            continue
        if len(payload) + len(chunk) > limit:
            raise ResponseTooLarge(limit)
        payload.extend(chunk)
    return bytes(payload)


def _read_response_head(response, limit, context):
    """At most ``limit`` bytes from the body's start; the rest is never read."""
    payload = bytearray()
    for chunk in response.iter_content(chunk_size=_CHUNK_BYTES):
        context.raise_if_cancelled()
        if not chunk:
            continue
        payload.extend(chunk[: limit - len(payload)])
        if len(payload) >= limit:
            break
    return bytes(payload)


def _stream_response_atomic(response, target, limit, context, mode):
    content_length = response.headers.get("Content-Length")
    if content_length is not None:
        try:
            if int(content_length) > limit:
                raise ResponseTooLarge(limit)
        except ValueError:
            pass

    raw_fd = None
    stream = None
    temp_path = None
    try:
        raw_fd, temp_name = tempfile.mkstemp(
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
        )
        temp_path = Path(temp_name)
        if os.name != "nt":
            os.fchmod(raw_fd, operator.index(mode))
        stream = os.fdopen(raw_fd, "wb")
        raw_fd = None
        written = 0
        for chunk in response.iter_content(chunk_size=_CHUNK_BYTES):
            context.raise_if_cancelled()
            if not chunk:
                continue
            written += len(chunk)
            if written > limit:
                raise ResponseTooLarge(limit)
            stream.write(chunk)
        stream.flush()
        os.fsync(stream.fileno())
        stream.close()
        stream = None
        os.replace(temp_path, target)
        temp_path = None
        fsync_directory(target.parent)
        return target
    finally:
        if stream is not None:
            try:
                stream.close()
            except OSError:
                logger.warning("Could not close HTTP download temporary file")
        elif raw_fd is not None:
            try:
                os.close(raw_fd)
            except OSError:
                logger.warning("Could not close HTTP download descriptor")
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("Could not remove HTTP download temporary file")


def _close_response(response):
    try:
        response.close()
    except Exception:
        logger.warning("Could not close owned HTTP response", exc_info=True)


def _manual_retry_delay(response, attempt):
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            try:
                target = parsedate_to_datetime(retry_after).timestamp()
                return max(0.0, target - time.time())
            except (TypeError, ValueError, OverflowError):
                pass
    return 0.0 if attempt == 0 else 0.5 * (2 ** (attempt - 1))


def _wait_for_retry(context, delay):
    remaining = context.remaining_seconds()
    if delay >= remaining:
        raise TaskDeadlineExceeded("HTTP retry delay exceeds task deadline")
    if delay > 0 and context.cancel_event.wait(delay):
        context.raise_if_cancelled()
    context.raise_if_cancelled()


def get_http_client() -> HttpClient:
    global _HTTP_CLIENT

    client = _HTTP_CLIENT
    if client is None:
        with _SESSION_LOCK:
            if _HTTP_CLIENT is None:
                _HTTP_CLIENT = HttpClient(session=get_http_session())
            client = _HTTP_CLIENT
    return client


def close_http_session():
    """Close and forget the shared client/session during lifecycle shutdown."""

    global _HTTP_CLIENT, _HTTP_SESSION

    with _SESSION_LOCK:
        if _HTTP_CLIENT is not None:
            _HTTP_CLIENT._closed = True
            _HTTP_CLIENT = None
        if _HTTP_SESSION is not None:
            _HTTP_SESSION.close()
            _HTTP_SESSION = None
