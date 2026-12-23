from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import (
    SourceProvenance,
    attach_source_provenance,
)

from plugins.bambu_monitor import status_page

from PIL import Image, ImageDraw
from runtime.refresh_contracts import TaskCancelled
from utils.atomic_file import atomic_write_bytes
from utils.cache_manager import CacheError, cache_namespace_for_directory
from utils.safe_image import ImageLimits, safe_open_image
from datetime import datetime, timedelta
from contextvars import ContextVar
from pathlib import Path
import errno
import json
import logging
import os
import socket
import ssl
import struct
import time

logger = logging.getLogger(__name__)

_ACTIVE_COLORS = ContextVar("bambu_monitor_active_colors", default=None)


def _render_colors(theme):
    """The page's colours: its own on a day page, on the theme's ground and ink at night."""
    if not isinstance(theme, dict) or theme.get("mode") != "night":
        return dict(status_page.DAY)
    roles = theme.get("palette") if isinstance(theme.get("palette"), dict) else {}
    colours = dict(status_page.NIGHT)
    for name, role in (("paper", "background"), ("ink", "ink"), ("rule", "rule")):
        try:
            rgb = tuple(int(channel) for channel in roles[role])
        except (KeyError, TypeError, ValueError):
            continue
        if len(rgb) == 3:
            colours[name] = rgb
    return colours


MQTT_PROTOCOL_NAME = b"MQTT"
MQTT_PROTOCOL_LEVEL = 4
MQTT_KEEPALIVE = 30
MQTT_USERNAME = "bblp"
CAMERA_USERNAME = "bblp"
JPEG_START = b"\xff\xd8\xff"
JPEG_END = b"\xff\xd9"
CAMERA_WAITING_FAILURES = 3
CAMERA_FRAME_LIMITS = ImageLimits(max_bytes=4 * 1024 * 1024)
# A printer last seen switched off is given this long to accept the connection; one that is on
# answers on the local network at once, and the rest of the exchange keeps the configured timeout.
OFFLINE_PROBE_CONNECT_SECONDS = 2
# A theme-only redraw repaints the status snapshot of the last successful fetch,
# the same data the current image shows. cacheSeconds only spaces MQTT requests
# and is shorter than the DATA interval, so theme changes accept snapshots up to
# 900 s (the scheduler's stalled-DATA age for a 300 s interval) before going
# stale. A cacheSeconds above that is already covered by the fresh branch.
THEME_ONLY_STATUS_MAX_AGE_SECONDS = 900
SKIP_CACHE_IMAGE_INFO_KEY = "inkypi_skip_cache"
MACHINE_NAME_MAX_LENGTH = 28
MACHINE_MODEL_MAX_LENGTH = 16
_MACHINE_IDENTITY_UNSET = object()
# The printer's stg_cur sub-stage codes; others (and -1/255 idle) are not shown.
PRINT_STAGE_NAMES = {
    0: "正在打印",
    1: "自动调平",
    2: "加热热床",
    3: "振动补偿校准",
    4: "正在换料",
    5: "M400 暂停",
    6: "料用完了",
    7: "加热喷嘴",
    8: "校准挤出",
    9: "扫描打印板",
    10: "检查首层",
    11: "识别打印板",
    12: "校准激光雷达",
    13: "喷头归位",
    14: "清洁喷嘴",
    15: "检查喷嘴温度",
    16: "手动暂停",
    17: "前盖脱落",
    18: "校准激光雷达",
    19: "校准挤出流量",
    20: "喷嘴温度异常",
    21: "热床温度异常",
}

# What the page reads from a report: changed fields that add up to all of these are a full status.
REPORT_FIELDS = frozenset({"gcode_state", "mc_percent", "mc_remaining_time", "layer_num", "total_layer_num",
                           "subtask_name", "nozzle_temper", "bed_temper", "ams"})


class MqttProtocolError(RuntimeError):
    pass


# Socket errors that mean nothing answers at the printer's address: it is switched off.
PRINTER_OFFLINE_ERRNOS = frozenset(
    code for code in (getattr(errno, name, None) for name in ("EHOSTUNREACH", "ENETUNREACH", "EHOSTDOWN",
                                                             "ECONNREFUSED", "ETIMEDOUT", "ECONNRESET"))
    if code is not None
) | {113}  # EHOSTUNREACH on Linux, which the device runs


def _encode_utf8(value):
    raw = str(value).encode("utf-8")
    return len(raw).to_bytes(2, "big") + raw


def _encode_remaining_length(value):
    encoded = bytearray()
    while True:
        byte = value % 128
        value //= 128
        if value > 0:
            byte |= 128
        encoded.append(byte)
        if value == 0:
            break
    return bytes(encoded)


def _decode_remaining_length(sock):
    multiplier = 1
    value = 0
    while True:
        raw = sock.recv(1)
        if not raw:
            raise MqttProtocolError("MQTT connection closed while reading length")
        byte = raw[0]
        value += (byte & 127) * multiplier
        if (byte & 128) == 0:
            return value
        multiplier *= 128
        if multiplier > 128 * 128 * 128:
            raise MqttProtocolError("Malformed MQTT remaining length")


def _read_exact(sock, size):
    chunks = []
    remaining = size
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise MqttProtocolError("MQTT connection closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _send_packet(sock, packet_type, payload):
    sock.sendall(bytes([packet_type]) + _encode_remaining_length(len(payload)) + payload)


def _read_packet(sock):
    fixed = sock.recv(1)
    if not fixed:
        raise MqttProtocolError("MQTT connection closed")
    remaining = _decode_remaining_length(sock)
    payload = _read_exact(sock, remaining) if remaining else b""
    return fixed[0], payload


class BambuMqttClient:
    def __init__(self, host, port, serial, access_code, timeout, connect_timeout=None):
        self.host = host
        self.port = int(port)
        self.serial = serial
        self.access_code = access_code
        self.timeout = float(timeout)
        # Only the wait for the connection to open; everything after it uses ``timeout``.
        self.connect_timeout = self.timeout if connect_timeout is None else min(self.timeout, float(connect_timeout))
        self.sock = None

    def __enter__(self):
        raw_sock = socket.create_connection((self.host, self.port), timeout=self.connect_timeout)
        raw_sock.settimeout(self.timeout)
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        self.sock = context.wrap_socket(raw_sock, server_hostname=self.host)
        self._connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.sock:
                _send_packet(self.sock, 0xE0, b"")
        except Exception:
            pass
        try:
            if self.sock:
                self.sock.close()
        except Exception:
            pass

    def _connect(self):
        client_id = f"inkypi_bambu_{int(time.time())}"
        variable_header = (
            _encode_utf8(MQTT_PROTOCOL_NAME.decode("ascii"))
            + bytes([MQTT_PROTOCOL_LEVEL, 0xC2])
            + MQTT_KEEPALIVE.to_bytes(2, "big")
        )
        payload = (
            _encode_utf8(client_id)
            + _encode_utf8(MQTT_USERNAME)
            + _encode_utf8(self.access_code)
        )
        _send_packet(self.sock, 0x10, variable_header + payload)
        packet_type, body = _read_packet(self.sock)
        if packet_type != 0x20 or len(body) < 2:
            raise MqttProtocolError("Invalid MQTT CONNACK")
        if body[1] != 0:
            raise MqttProtocolError(f"MQTT auth/connect failed with code {body[1]}")

    def subscribe_report(self):
        topic = f"device/{self.serial}/report"
        packet_id = 1
        payload = packet_id.to_bytes(2, "big") + _encode_utf8(topic) + b"\x00"
        _send_packet(self.sock, 0x82, payload)
        end = time.time() + self.timeout
        while time.time() < end:
            packet_type, body = _read_packet(self.sock)
            if packet_type == 0x90:
                return
        raise MqttProtocolError("No MQTT SUBACK received")

    def request_full_update(self):
        topic = f"device/{self.serial}/request"
        message = {
            "pushing": {
                "sequence_id": "0",
                "command": "pushall",
            }
        }
        payload = _encode_utf8(topic) + json.dumps(message, separators=(",", ":")).encode("utf-8")
        _send_packet(self.sock, 0x30, payload)

    def wait_for_report(self):
        """The printer's full status report. While printing, a P1 or A1 also pushes the few fields
        that changed (``msg`` 1): one that comes in first is kept, never taken for the status."""
        end = time.time() + self.timeout
        last_error = None
        seen = {}
        while time.time() < end:
            try:
                packet_type, body = _read_packet(self.sock)
            except socket.timeout as exc:
                last_error = exc
                break
            packet_base = packet_type & 0xF0
            if packet_base == 0x30 and len(body) >= 2:
                topic_len = int.from_bytes(body[:2], "big")
                payload = body[2 + topic_len:]
                try:
                    data = json.loads(payload.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                part = data.get("print") if isinstance(data, dict) else None
                if not isinstance(part, dict) or part.get("command", "push_status") != "push_status":
                    continue
                seen.update(part)
                full = "gcode_state" in part and part.get("msg") != 1
                if full or REPORT_FIELDS <= seen.keys():
                    return {**data, "print": seen}
        if last_error:
            raise MqttProtocolError("Timed out waiting for printer report")
        raise MqttProtocolError("No printer report received")


class BambuCameraClient:
    def __init__(self, host, port, access_code, timeout):
        self.host = host
        self.port = int(port)
        self.access_code = access_code
        self.timeout = float(timeout)

    def capture_frame(self):
        auth = self._auth_packet()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as raw_sock:
            raw_sock.settimeout(self.timeout)
            with context.wrap_socket(raw_sock, server_hostname=self.host) as sock:
                sock.settimeout(self.timeout)
                sock.sendall(auth)
                return self._read_jpeg(sock)

    def _auth_packet(self):
        packet = bytearray()
        packet += struct.pack("<IIII", 0x40, 0x3000, 0, 0)
        packet += CAMERA_USERNAME.encode("ascii")[:32].ljust(32, b"\x00")
        packet += str(self.access_code).encode("ascii")[:32].ljust(32, b"\x00")
        return bytes(packet)

    def _read_jpeg(self, sock):
        deadline = time.monotonic() + self.timeout
        buffer = bytearray()
        while (remaining := deadline - time.monotonic()) > 0:
            sock.settimeout(remaining)
            chunk = sock.recv(16384)
            if not chunk:
                break
            buffer += chunk

            if len(buffer) >= 16:
                frame_size = struct.unpack("<I", buffer[:4])[0]
                if 0 < frame_size <= 4 * 1024 * 1024 and len(buffer) >= 16 + frame_size:
                    frame = bytes(buffer[16:16 + frame_size])
                    if frame.startswith(JPEG_START[:2]):
                        return frame

            start = buffer.find(JPEG_START)
            if start >= 0:
                end = buffer.find(JPEG_END, start + len(JPEG_START))
                if end >= 0:
                    return bytes(buffer[start:end + len(JPEG_END)])
                if start > 0:
                    del buffer[:start]
            if len(buffer) > 4 * 1024 * 1024:
                del buffer[:-1024]
        else:
            raise TimeoutError("Bambu camera frame deadline exceeded")
        raise RuntimeError("No camera JPEG frame received")


class BambuMonitor(BasePlugin):
    def generate_settings_template(self):
        template_params = super().generate_settings_template()
        template_params["api_key"] = {
            "required": False,
            "service": "Bambu Lab",
            "expected_key": "BAMBU_ACCESS_CODE",
        }
        template_params["style_settings"] = False
        return template_params

    def generate_image(self, settings, device_config):
        theme = settings.get("_inkypi_theme")
        if not isinstance(theme, dict):
            theme = self.resolve_theme(settings, device_config)
        token = _ACTIVE_COLORS.set(_render_colors(theme))
        try:
            return self._generate_image(settings, device_config)
        finally:
            _ACTIVE_COLORS.reset(token)
            self._discard_captured_frame()

    def _generate_image(self, settings, device_config):
        dimensions = self.get_dimensions(device_config)

        if self._bool_setting(settings, "_theme_render_only", False):
            return self._render_theme_only(settings, dimensions)

        if self._bool_setting(settings, "demoMode", False):
            status = self._demo_status()
            self._apply_machine_identity(status, settings)
            return attach_source_provenance(
                self._non_cacheable_image(self._render_status(status, dimensions)),
                SourceProvenance.LOCAL_FALLBACK,
            )

        host = str(settings.get("host") or "").strip()
        serial = str(settings.get("serialNumber") or "").strip()
        port = self._int_setting(settings, "port", 8883, 1, 65535)
        timeout = self._int_setting(settings, "timeoutSeconds", 6, 2, 20)
        cache_seconds = self._int_setting(settings, "cacheSeconds", 60, 0, 3600)
        camera_enabled = self._bool_setting(settings, "cameraEnabled", True)
        camera_port = self._int_setting(settings, "cameraPort", 6000, 1, 65535)
        camera_timeout = self._int_setting(settings, "cameraTimeoutSeconds", 18, 2, 20)
        env_key = str(settings.get("accessCodeEnv") or "BAMBU_ACCESS_CODE").strip()
        access_code = str(settings.get("accessCode") or "").strip()
        if not access_code and env_key:
            access_code = str(device_config.load_env_key(env_key) or "").strip()

        if not host or not serial or not access_code:
            return attach_source_provenance(
                self._render_setup_required(
                    dimensions,
                    host,
                    serial,
                    bool(access_code),
                    settings,
                ),
                SourceProvenance.LOCAL_FALLBACK,
            )

        cache_file = self._cache_file(host, serial)
        # Before the read: where reads update a file's access time, the read itself would pass
        # for the use and leave the modification time the device's noatime disk goes by untouched.
        camera_file = self._camera_file(host, serial)
        # For pre-upgrade frames only, keep the timestamp from before the LRU touch.
        try:
            prior_mtime = os.path.getmtime(camera_file) if camera_enabled else None
        except OSError:
            prior_mtime = None
        self._mark_in_use(cache_file, camera_file)
        cached = self._read_cache(cache_file)
        previous = (cached or {}).get("status") or {}
        if prior_mtime is not None:
            previous.setdefault("camera_captured_at", prior_mtime)
        now = time.time()
        force_refresh = any(
            self._bool_setting(settings, key, False)
            for key in ("forceRefresh", "force_refresh")
        )
        if not force_refresh and self._cache_entry_is_fresh(cached, cache_seconds, now):
            status = dict(previous)
            self._apply_machine_identity(status, settings, host=host, serial=serial)
            status["source"] = "cache"
            if camera_enabled:
                self._attach_camera_frame(status, host, camera_port, access_code, camera_timeout)
                self._write_cache(cache_file, {"fetched_at": cached.get("fetched_at", now), "status": status})
            return attach_source_provenance(
                self._render_status(status, dimensions),
                SourceProvenance.FRESH_CACHE,
            )

        try:
            probe = OFFLINE_PROBE_CONNECT_SECONDS if (cached or {}).get("offline_since") else None
            report = self._fetch_report(host, port, serial, access_code, timeout, settings, connect_timeout=probe)
            status = self._normalize_report(report, host, serial, settings)
            if camera_enabled:
                for key in ("camera_captured_at", "camera_failure_count", "camera_timeout_count"):
                    if key in previous:
                        status[key] = previous[key]
                self._attach_camera_frame(status, host, camera_port, access_code, camera_timeout)
            if (cached or {}).get("offline_since"):
                logger.info("Bambu printer is back online")
            self._write_cache(cache_file, {"fetched_at": now, "status": status})
            return attach_source_provenance(
                self._render_status(status, dimensions),
                SourceProvenance.LIVE,
            )
        except TaskCancelled:
            raise
        except Exception as exc:
            if self._is_printer_switched_off(exc):
                return self._render_switched_off(cached, cache_file, exc, settings, host, serial, dimensions, now)
            if self._is_expected_connection_failure(exc):
                logger.warning(f"Bambu printer unavailable; preserving previous cache: {exc}")
            else:
                logger.error(f"Bambu Monitor failed: {exc}", exc_info=True)
            if cached and cached.get("status"):
                status = dict(cached["status"])
                self._apply_machine_identity(status, settings, host=host, serial=serial)
                status["source"] = "stale"
                status["warning"] = str(exc)
                return attach_source_provenance(
                    self._non_cacheable_image(self._render_status(status, dimensions)),
                    SourceProvenance.STALE_CACHE,
                )
            return attach_source_provenance(
                self._render_error(
                    dimensions,
                    str(exc),
                    host=host,
                    serial=serial,
                    settings=settings,
                ),
                SourceProvenance.LOCAL_FALLBACK,
            )

    def _render_theme_only(self, settings, dimensions):
        if self._bool_setting(settings, "demoMode", False):
            status = self._demo_status()
            self._apply_machine_identity(status, settings)
            return attach_source_provenance(
                self._non_cacheable_image(self._render_status(status, dimensions)),
                SourceProvenance.LOCAL_FALLBACK,
            )

        host = str(settings.get("host") or "").strip()
        serial = str(settings.get("serialNumber") or "").strip()
        cache_seconds = self._int_setting(settings, "cacheSeconds", 60, 0, 3600)
        now = time.time()
        if host and serial:
            cached = self._read_cache(self._cache_file(host, serial, create=False))
            if cached and cached.get("status"):
                status = dict(cached["status"])
                self._apply_machine_identity(
                    status,
                    settings,
                    host=host,
                    serial=serial,
                )
                if cached.get("offline_since"):
                    # Switched off when last asked: the redraw keeps saying so (a reading, not a stale one).
                    status.update(source="offline", state="OFFLINE", offline_since=cached["offline_since"])
                    return attach_source_provenance(
                        self._render_status(status, dimensions),
                        SourceProvenance.LIVE,
                    )
                if self._cache_entry_is_fresh(cached, cache_seconds, now):
                    status["source"] = "cache"
                    return attach_source_provenance(
                        self._render_status(status, dimensions),
                        SourceProvenance.FRESH_CACHE,
                    )
                theme_max_age = max(cache_seconds, THEME_ONLY_STATUS_MAX_AGE_SECONDS)
                if self._cache_entry_is_fresh(cached, theme_max_age, now):
                    status["source"] = "cache"
                    return attach_source_provenance(
                        self._render_status(status, dimensions),
                        SourceProvenance.STALE_CACHE,
                    )
                status["source"] = "stale"
                status["warning"] = (
                    "Cached printer status is older than the theme redraw limit; "
                    "theme-only redraw kept it stale"
                )
                return attach_source_provenance(
                    self._non_cacheable_image(
                        self._render_status(status, dimensions)
                    ),
                    SourceProvenance.STALE_CACHE,
                )

        if not host or not serial:
            return attach_source_provenance(
                self._render_setup_required(
                    dimensions,
                    host,
                    serial,
                    bool(settings.get("accessCode") or settings.get("accessCodeEnv")),
                    settings,
                ),
                SourceProvenance.LOCAL_FALLBACK,
            )

        return attach_source_provenance(
            self._render_error(
                dimensions,
                "No cached printer status is available for theme redraw",
                host=host,
                serial=serial,
                settings=settings,
            ),
            SourceProvenance.LOCAL_FALLBACK,
        )

    def _fetch_report(self, host, port, serial, access_code, timeout, settings, connect_timeout=None):
        with BambuMqttClient(host, port, serial, access_code, timeout, connect_timeout) as client:
            client.subscribe_report()
            if self._bool_setting(settings, "requestFullUpdate", True):
                client.request_full_update()
            return client.wait_for_report()

    def _discard_captured_frame(self):
        captured, self._captured_frame = getattr(self, "_captured_frame", None), None
        if captured:
            captured[1].close()

    def _attach_camera_frame(self, status, host, camera_port, access_code, timeout):
        self._discard_captured_frame()
        decoded = None
        try:
            frame = BambuCameraClient(host, camera_port, access_code, timeout).capture_frame()
            path = self._camera_file(host, status.get("serial") or "printer")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            decoded = safe_open_image(frame, limits=CAMERA_FRAME_LIMITS)
            atomic_write_bytes(path, frame)
            # The picture decoded to check the frame is the one this refresh draws.
            self._captured_frame = (path, decoded)
            decoded = None
            status["camera_path"] = path
            status["camera_captured_at"] = time.time()
            status["camera_updated_at"] = datetime.fromtimestamp(status["camera_captured_at"]).strftime("%H:%M")
            status["camera_stale"] = False
            status["camera_failure_count"] = 0
            status["camera_timeout_count"] = 0
            status["camera_error"] = None
            status["camera_waiting"] = False
        except TaskCancelled:
            raise
        except Exception as exc:
            status["camera_error"] = type(exc).__name__
            failures = self._int_setting(status, "camera_failure_count", 0, 0, 1_000_000) + 1
            status["camera_failure_count"] = failures
            timeouts = self._int_setting(status, "camera_timeout_count", 0, 0, 1_000_000)
            status["camera_timeout_count"] = timeouts + int(isinstance(exc, TimeoutError))
            logger.warning("Bambu camera unavailable type=%s failures=%d timeouts=%d",
                           type(exc).__name__, failures, status["camera_timeout_count"])
            stale_path = self._camera_file(host, status.get("serial") or "printer")
            try:
                captured_at = status.get("camera_captured_at") or os.path.getmtime(stale_path)
                status["camera_updated_at"] = datetime.fromtimestamp(captured_at).strftime("%H:%M")
                status["camera_captured_at"] = captured_at
            except (OSError, TypeError, ValueError, OverflowError):
                status["camera_updated_at"] = None
            if os.path.exists(stale_path) and failures < CAMERA_WAITING_FAILURES:
                # The cached frame keeps the time it was captured, so it never passes for a live one.
                status["camera_path"] = stale_path
                status["camera_stale"] = True
                status["camera_waiting"] = False
            else:
                status["camera_path"] = None
                status["camera_waiting"] = True
        finally:
            if decoded is not None:
                decoded.close()

    def _normalize_report(self, report, host, serial, settings=None):
        data = report.get("print") or {}
        settings = settings or {}
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        status = {
            "updated_at": now,
            "source": "live",
            "state": str(data.get("gcode_state") or data.get("print_status") or data.get("stg_cur") or "UNKNOWN"),
            "stage": self._stage_text(data),
            "progress": self._num(data.get("mc_percent"), 0),
            "remaining_minutes": data.get("mc_remaining_time"),
            "finish_at": self._finish_at(data.get("mc_remaining_time")),
            "layer": self._positive_int(data.get("layer_num")),
            "total_layers": self._positive_int(data.get("total_layer_num")),
            "file": str(data.get("subtask_name") or data.get("gcode_file") or data.get("project_name") or ""),
            "nozzle": self._num(data.get("nozzle_temper")),
            "nozzle_target": self._num(data.get("nozzle_target_temper")),
            "bed": self._num(data.get("bed_temper")),
            "bed_target": self._num(data.get("bed_target_temper")),
            "chamber": self._num(data.get("chamber_temper")),
            "fan": self._fan_percent(data),
            "speed": str(data.get("spd_lvl") or data.get("speed_lvl") or ""),
            "error": data.get("print_error") or data.get("fail_reason") or 0,
            "ams": self._extract_ams(data),
            "camera_path": None,
            "camera_error": None,
            "camera_failure_count": 0,
            "camera_waiting": False,
        }
        return self._apply_machine_identity(
            status,
            settings,
            host=host,
            serial=serial,
        )

    @staticmethod
    def _stage_text(data):
        """A readable sub-stage from stg_cur, else a non-numeric mc_print_stage."""
        try:
            code = int(data.get("stg_cur"))
        except (TypeError, ValueError):
            code = None
        if code in PRINT_STAGE_NAMES:
            running = str(data.get("gcode_state") or "").upper() == "RUNNING"
            return PRINT_STAGE_NAMES[code] if code or running else ""
        text = str(data.get("mc_print_stage") or "").strip()
        return "" if not text or text.lstrip("-").isdigit() else text

    @staticmethod
    def _finish_at(remaining_minutes):
        try:
            minutes = int(float(remaining_minutes))
        except (TypeError, ValueError):
            return None
        return (datetime.now() + timedelta(minutes=minutes)).strftime("%H:%M") if minutes > 0 else None

    @staticmethod
    def _positive_int(value):
        try:
            number = int(float(value))
        except (TypeError, ValueError):
            return None
        return number if number > 0 else None

    @classmethod
    def _fan_percent(cls, data):
        """Part cooling fan as a percentage (cooling_fan_speed is 0-15)."""
        speed = cls._num(data.get("cooling_fan_speed"))
        if speed is not None and 0 <= speed <= 15:
            return round(speed / 15 * 100)
        return cls._num(data.get("fan_gear"))

    @staticmethod
    def _apply_machine_identity(
        status,
        settings,
        *,
        host=_MACHINE_IDENTITY_UNSET,
        serial=_MACHINE_IDENTITY_UNSET,
    ):
        settings = settings or {}
        name = str(settings.get("printerName") or "").strip()[:MACHINE_NAME_MAX_LENGTH]
        model = str(settings.get("printerModel") or "").strip()[:MACHINE_MODEL_MAX_LENGTH]
        if host is not _MACHINE_IDENTITY_UNSET:
            status["host"] = str(host or "").strip()
        if serial is not _MACHINE_IDENTITY_UNSET:
            status["serial"] = str(serial or "").strip()
        status["machine_name"] = name
        status["machine_model"] = model
        return status

    def _extract_ams(self, data):
        ams = data.get("ams")
        if not isinstance(ams, dict):
            return []
        active = str(ams.get("tray_now") or ams.get("tray_tar") or "")
        trays = []
        for unit in ams.get("ams", []) or []:
            unit_id = str(unit.get("id", ""))
            for tray in unit.get("tray", []) or []:
                tray_id = str(tray.get("id", tray.get("tray_id", "")))
                label = f"{unit_id}-{tray_id}" if unit_id else tray_id
                trays.append({
                    "id": label or "?",
                    "active": tray_id == active or label == active,
                    "type": str(tray.get("tray_type") or tray.get("tray_sub_brands") or tray.get("type") or "FIL"),
                    "color": str(tray.get("tray_color") or ""),
                    "remain": tray.get("remain"),
                })
        return trays[:8]

    def _demo_status(self):
        return {
            "host": "demo.local",
            "serial": "01P-DEMO",
            "machine_name": "Workshop Printer",
            "machine_model": "A1",
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "source": "demo",
            "state": "RUNNING",
            "stage": "正在打印",
            "progress": 63,
            "remaining_minutes": 147,
            "finish_at": self._finish_at(147),
            "layer": 87,
            "total_layers": 240,
            "file": "desk_organizer_v4_plate_1.3mf",
            "nozzle": 219,
            "nozzle_target": 220,
            "bed": 64,
            "bed_target": 65,
            "chamber": 35,
            "fan": 70,
            "speed": "2",
            "error": 0,
            "camera_image": self._demo_camera_image(),
            "camera_updated_at": datetime.now().strftime("%H:%M"),
            "ams": [
                {"id": "0-0", "active": False, "type": "PLA", "color": "FFFFFFFF", "remain": 92},
                {"id": "0-1", "active": True, "type": "PLA", "color": "111111FF", "remain": 54},
                {"id": "0-2", "active": False, "type": "PETG", "color": "E67E22FF", "remain": 71},
                {"id": "0-3", "active": False, "type": "SUP", "color": "CCCCCCFF", "remain": 38},
            ],
        }

    def _render_status(self, status, dimensions):
        colours = _ACTIVE_COLORS.get() or _render_colors(None)
        picture = self._load_camera_image(status)
        return status_page.StatusPage(status, dimensions, colours, picture).render()

    def _render_setup_required(self, dimensions, host, serial, has_code, settings=None):
        status = {
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "source": "setup",
            "state": "CONFIG",
            "stage": "",
            "progress": 0,
            "remaining_minutes": None,
            "file": "",
            "message": "还缺：" + "、".join(
                name for name, present in [
                    ("打印机 IP", bool(host)),
                    ("序列号", bool(serial)),
                    ("访问码", has_code),
                ] if not present
            ),
            "nozzle": None,
            "nozzle_target": None,
            "bed": None,
            "bed_target": None,
            "chamber": None,
            "fan": None,
            "speed": "",
            "error": 0,
            "ams": [],
        }
        self._apply_machine_identity(
            status,
            settings,
            host=host,
            serial=serial,
        )
        return self._render_status(status, dimensions)

    def _render_switched_off(self, cached, cache_file, exc, settings, host, serial, dimensions, now):
        """A printer that does not answer on the network is switched off: a reading, not a failing
        source. The page keeps its last job under an OFFLINE state (else an offline card), stays
        live and is kept like any reading: the runtime counts a page it may not keep as a failed
        refresh, and shows the page from before in its place. The change is logged once, when the
        printer goes away."""
        cached = dict(cached or {})
        if not cached.get("offline_since"):
            logger.warning(f"Bambu printer went offline (switched off or off the network): {exc}")
            cached["offline_since"] = now
            self._write_cache(cache_file, cached)
        if cached.get("status"):
            status = dict(cached["status"])
            self._apply_machine_identity(status, settings, host=host, serial=serial)
            status.update(source="offline", state="OFFLINE", offline_since=cached["offline_since"])
            image = self._render_status(status, dimensions)
        else:
            image = self._render_error(dimensions, "Printer offline", host=host, serial=serial, settings=settings,
                                       source="offline", switched_off_since=cached["offline_since"])
        return attach_source_provenance(image, SourceProvenance.LIVE)

    @staticmethod
    def _is_printer_switched_off(exc):
        """No answer on the network (refused, unreachable, timed out): the printer is off. A TLS or
        MQTT refusal (a wrong access code) is not."""
        if isinstance(exc, (ssl.SSLError, MqttProtocolError)):
            return False
        if isinstance(exc, (socket.timeout, TimeoutError, ConnectionRefusedError, ConnectionResetError)):
            return True
        return isinstance(exc, OSError) and exc.errno in PRINTER_OFFLINE_ERRNOS

    def _render_error(self, dimensions, message, host="", serial="", settings=None, source="error",
                      switched_off_since=None):
        """A card for a printer that gave no status. An error's card is not to be kept. With
        ``switched_off_since`` it is the card of a printer that is simply off, a reading: kept,
        and worded like the offline page (switched off, since when) instead of as an error."""
        status = {
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "source": source,
            "state": "UNREACHABLE",
            "stage": "",
            "progress": 0,
            "remaining_minutes": None,
            "file": "",
            "message": message[:120],
            "nozzle": None,
            "nozzle_target": None,
            "bed": None,
            "bed_target": None,
            "chamber": None,
            "fan": None,
            "speed": "",
            "error": 0,
            "ams": [],
        }
        if switched_off_since:
            status.update(state="OFFLINE", message="", offline_since=switched_off_since)
        self._apply_machine_identity(
            status,
            settings,
            host=host,
            serial=serial,
        )
        image = self._render_status(status, dimensions)
        return image if switched_off_since else self._non_cacheable_image(image)

    @staticmethod
    def _non_cacheable_image(image):
        image.info[SKIP_CACHE_IMAGE_INFO_KEY] = True
        return image

    @staticmethod
    def _cache_entry_is_fresh(cached, cache_seconds, now):
        if not isinstance(cached, dict) or cache_seconds <= 0:
            return False
        try:
            age_seconds = float(now) - float(cached.get("fetched_at"))
        except (TypeError, ValueError):
            return False
        return 0 <= age_seconds < cache_seconds

    @staticmethod
    def _is_expected_connection_failure(exc):
        return isinstance(exc, (OSError, socket.timeout, TimeoutError, MqttProtocolError, ssl.SSLError))

    def _cache_file(self, host, serial, *, create=True):
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in f"{host}_{serial}")
        return str(self.cache_dir(leaf="cache", create=create) / f"{safe}.json")

    def _camera_file(self, host, serial):
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in f"{host}_{serial}")
        return str(self.cache_dir(leaf="cache") / f"{safe}_camera.jpg")

    @staticmethod
    def _mark_in_use(*paths):
        """Count the printer's last status and frame as just used. They are the only record of the
        last job while the printer is off, and the cache drops its least recently used files
        first: read straight from disk they were never seen in use, and two days after the
        printer was switched off (2026-11-19) the status was dropped and the page lost the job."""
        for path in paths:
            target = Path(path)
            try:
                if target.is_file() and not target.is_symlink():
                    cache_namespace_for_directory(target.parent).get_path(target.name)
            except (OSError, CacheError, ValueError):
                continue

    def _read_cache(self, path):
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception as exc:
            logger.warning(f"Failed to read Bambu cache: {exc}")
        return None

    def _write_cache(self, path, data):
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            # One compact line, published by rename so a reader never sees half a file.
            atomic_write_bytes(path, json.dumps(data, separators=(",", ":")).encode("ascii"), mode=0o644)
        except Exception as exc:
            logger.warning(f"Failed to write Bambu cache: {exc}")

    def _load_camera_image(self, status):
        image = status.get("camera_image")
        if image:
            return image
        path = status.get("camera_path")
        captured = getattr(self, "_captured_frame", None)
        if captured:
            try:
                if path and captured[0] == path:
                    return captured[1].convert("RGB")
            finally:
                self._discard_captured_frame()
        if not path or not os.path.exists(path):
            return None
        try:
            with safe_open_image(path, limits=CAMERA_FRAME_LIMITS) as frame:
                return frame.convert("RGB")
        except Exception as exc:
            logger.warning(f"Failed to load Bambu camera image: {exc}")
            return None

    @staticmethod
    def _demo_camera_image():
        """A stand-in frame: a part under way on a dark plate."""
        frame = Image.new("RGB", (640, 400), (196, 203, 210))
        draw = ImageDraw.Draw(frame)
        draw.polygon(((90, 180), (550, 180), (640, 400), (0, 400)), fill=(58, 62, 68))
        draw.rectangle((0, 60, 640, 84), fill=(120, 128, 136))
        draw.rectangle((280, 40, 380, 150), fill=(38, 41, 46))
        draw.polygon(((318, 150), (342, 150), (334, 172), (326, 172)), fill=(176, 141, 87))
        for layer in range(12):
            tone = 200 - layer * 5
            draw.rectangle((230 - layer, 176 + layer * 9, 410 + layer, 184 + layer * 9), fill=(tone, tone // 2, 30))
        return frame

    @staticmethod
    def _bool_setting(settings, key, default=False):
        value = settings.get(key)
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() not in ("", "0", "false", "off", "no")

    @staticmethod
    def _int_setting(settings, key, default, minimum, maximum):
        try:
            value = int(float(settings.get(key, default)))
        except (TypeError, ValueError, OverflowError):
            value = default
        return max(minimum, min(maximum, value))

    @staticmethod
    def _num(value, default=None):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
