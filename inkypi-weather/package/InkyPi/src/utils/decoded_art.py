"""Allow large, decoded copies of bundled artwork to yield RAM before Chromium."""

from functools import lru_cache
import logging
from threading import Lock
from weakref import WeakSet


logger = logging.getLogger(__name__)
_caches = WeakSet()
_lock = Lock()


def decoded_art_cache(*, maxsize):
    """Opt in only immutable local artwork that can be decoded again without I/O to a provider."""
    def decorate(load):
        cached = lru_cache(maxsize=maxsize)(load)
        with _lock:
            _caches.add(cached)
        return cached

    return decorate


def release_decoded_art():
    """Drop cache references only. A renderer still using an image owns its reference."""
    with _lock:
        caches = tuple(_caches)
    entries = 0
    for cached in caches:
        entries += cached.cache_info().currsize
        cached.cache_clear()
    if entries:
        logger.info("Released decoded artwork before Weather. | entries: %d", entries)
