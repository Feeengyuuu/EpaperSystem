"""Ask systemd to replace this process if its supervisor thread stops running.

The restart monitor replaces a stuck worker, but it is a Python thread itself: a call that
never releases the interpreter lock stops it together with everything else. Only systemd can
end that.

The service arms the watchdog itself (``WATCHDOG_USEC``) instead of the unit setting
``WatchdogSec``, for two reasons. A release without this module, started under the same unit
by a rollback, must never be killed for not answering. And startup, including a panel
recovery, has no fixed duration, so nothing is armed until the supervisor loop runs. systemd
forgets the setting at every start, and without ``NOTIFY_SOCKET`` all of this does nothing.
"""

from __future__ import annotations

import logging
import os
import socket
import time

logger = logging.getLogger(__name__)

# No healthy process leaves a thread that only sleeps and compares numbers unscheduled this
# long; page renders, panel writes and card stalls all release the interpreter lock.
WATCHDOG_TIMEOUT_SECONDS = 600.0
BEAT_INTERVAL_SECONDS = 30.0
# A beat that could not be sent is repeated soon, but not at every poll with a warning each.
FAILED_BEAT_RETRY_SECONDS = 5.0


class ServiceWatchdog:
    def __init__(self, address=None, *, send=None, clock=time.monotonic):
        self._address = address
        self._send = send or self._send_datagram
        self._clock = clock
        self._next_beat = None

    @classmethod
    def from_environment(cls, environ=os.environ) -> "ServiceWatchdog":
        """Take the socket out of the environment: child processes must not answer for us."""

        address = environ.pop("NOTIFY_SOCKET", None)
        # systemd passes a filesystem path or "@" for the abstract namespace.
        if not address or address[0] not in "/@" or not hasattr(socket, "AF_UNIX"):
            address = None
        return cls(address)

    @property
    def armed(self) -> bool:
        return self._next_beat is not None

    def beat(self) -> None:
        """Arm on the first call, then answer at most every ``BEAT_INTERVAL_SECONDS``."""

        if self._address is None:
            return
        now = self._clock()
        if self._next_beat is None:
            # One message: systemd starts counting from it only if it arrived.
            if self._notify(f"WATCHDOG=1\nWATCHDOG_USEC={int(WATCHDOG_TIMEOUT_SECONDS * 1_000_000)}"):
                self._next_beat = now + BEAT_INTERVAL_SECONDS
                logger.info("Service watchdog armed. | timeout_seconds: %d", WATCHDOG_TIMEOUT_SECONDS)
            else:
                self._address = None
            return
        if now >= self._next_beat:
            sent = self._notify("WATCHDOG=1")
            self._next_beat = now + (BEAT_INTERVAL_SECONDS if sent else FAILED_BEAT_RETRY_SECONDS)

    def disarm(self) -> None:
        """The service is stopping on purpose; its own shutdown limits apply from here."""

        if self.armed:
            self._notify("WATCHDOG_USEC=0")
            self._address = None
            self._next_beat = None

    def _notify(self, message) -> bool:
        try:
            self._send(message.encode("ascii"))
        except OSError as error:
            logger.warning("Service watchdog message was not sent. | error_code: %s", type(error).__name__)
            return False
        return True

    def _send_datagram(self, payload) -> None:
        address = self._address
        if address.startswith("@"):
            address = "\0" + address[1:]
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
            # systemd busy for this long is no reason to hold the monitor; the next poll retries.
            connection.settimeout(5.0)
            connection.sendto(payload, address)
