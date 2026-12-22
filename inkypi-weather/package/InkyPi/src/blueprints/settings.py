from flask import Blueprint, request, jsonify, current_app, render_template, Response
from utils import privileged_actions
from utils.time_utils import calculate_seconds
from datetime import datetime, timedelta
import pytz
from itertools import chain
import logging
import os
from pathlib import Path

# Try to import cysystemd for journal reading (Linux only)
try:
    from cysystemd.reader import JournalReader, JournalOpenMode, Rule
    JOURNAL_AVAILABLE = True
except ImportError:
    JOURNAL_AVAILABLE = False
    # Define dummy classes for when cysystemd is not available
    class JournalOpenMode:
        SYSTEM = None
    class Rule:
        pass
    class JournalReader:
        def __init__(self, *args, **kwargs):
            pass


logger = logging.getLogger(__name__)
settings_bp = Blueprint("settings", __name__)

@settings_bp.route('/settings')
def settings_page():
    device_config = current_app.config['DEVICE_CONFIG']
    timezones = sorted(pytz.all_timezones_set)
    return render_template('settings.html', device_settings=device_config.get_config(), timezones = timezones)

@settings_bp.route('/save_settings', methods=['POST'])
def save_settings():
    device_config = current_app.config['DEVICE_CONFIG']

    try:
        form_data = request.form.to_dict()

        unit, interval, time_format = form_data.get('unit'), form_data.get("interval"), form_data.get("timeFormat")
        if not unit or unit not in ["second", "minute", "hour"]:
            return jsonify({"error": "Plugin cycle interval unit is required"}), 400
        if not interval or not interval.isnumeric():
            return jsonify({"error": "Refresh interval is required"}), 400
        if not form_data.get("timezoneName"):
            return jsonify({"error": "Time Zone is required"}), 400
        if not time_format or time_format not in ["12h", "24h"]:
            return jsonify({"error": "Time format is required"}), 400
        previous_interval_seconds = device_config.get_config("plugin_cycle_interval_seconds")
        plugin_cycle_interval_seconds = calculate_seconds(int(interval), unit)
        if plugin_cycle_interval_seconds > 86400 or plugin_cycle_interval_seconds <= 0:
            return jsonify({"error": "Plugin cycle interval must be less than 24 hours"}), 400

        settings = {
            "name": form_data.get("deviceName"),
            "orientation": form_data.get("orientation"),
            "inverted_image": form_data.get("invertImage"),
            "log_system_stats": form_data.get("logSystemStats"),
            "timezone": form_data.get("timezoneName"),
            "time_format": form_data.get("timeFormat"),
            "plugin_cycle_interval_seconds": plugin_cycle_interval_seconds,
            "image_settings": {
                "saturation": float(form_data.get("saturation", "1.0")),
                "brightness": float(form_data.get("brightness", "1.0")),
                "sharpness": float(form_data.get("sharpness", "1.0")),
                "contrast": float(form_data.get("contrast", "1.0"))
            }
        }
        if "inky_saturation" in form_data:
            settings["image_settings"]["inky_saturation"] = float(form_data.get("inky_saturation", "0.5"))
        device_config.update_config(settings)

        if plugin_cycle_interval_seconds != previous_interval_seconds:
            # wake the background thread up to signal interval config change
            refresh_task = current_app.config['REFRESH_TASK']
            refresh_task.signal_config_change()
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 500
    except Exception as e:
        return jsonify({"error": f"An error occurred: {str(e)}"}), 500
    return jsonify({"success": True, "message": "Saved settings."})

@settings_bp.route('/shutdown', methods=['POST'])
def shutdown():
    data = request.get_json() or {}
    try:
        if data.get("reboot"):
            logger.info("Reboot requested")
            privileged_actions.reboot()
        else:
            logger.info("Shutdown requested")
            privileged_actions.poweroff()
    except privileged_actions.PrivilegedActionError as error:
        logger.error("Privileged power action failed: %s", error)
        return jsonify({
            "success": False,
            "error": str(error),
            "error_code": "privileged_action_unavailable",
        }), 503
    return jsonify({"success": True})

LOG_HOURS_DEFAULT = 2
LOG_HOURS_MAX = 48
LOG_CHUNK_CHARS = 32 * 1024
JOURNAL_ROOTS = (Path("/var/log/journal"), Path("/run/log/journal"))


def _requested_log_hours():
    try:
        hours = int(request.args.get("hours", LOG_HOURS_DEFAULT))
    except ValueError:
        hours = LOG_HOURS_DEFAULT
    return max(1, min(LOG_HOURS_MAX, hours))


def _journal_access_denied():
    """Whether journal files exist and this account can read none of them.

    systemd opens an unreadable journal without an error and returns no entries,
    so an empty result alone does not say why it is empty.
    """
    files = [path for root in JOURNAL_ROOTS for path in root.glob("*/system.journal")]
    return bool(files) and not any(os.access(path, os.R_OK) for path in files)


def _format_log_record(record):
    """One line in the style of journalctl's default output."""
    try:
        ts = datetime.fromtimestamp(record.get_realtime_usec() / 1_000_000)
        formatted_ts = ts.strftime("%b %d %H:%M:%S")
    except Exception:
        formatted_ts = "??? ?? ??:??:??"
    data = record.data
    hostname = data.get("_HOSTNAME", "unknown-host")
    identifier = data.get("SYSLOG_IDENTIFIER") or data.get("_COMM", "?")
    pid = data.get("_PID", "?")
    msg = data.get("MESSAGE", "").rstrip()
    return f"{formatted_ts} {hostname} {identifier}[{pid}]: {msg}\n"


def _log_chunks(records):
    """Join formatted lines into bounded chunks; the whole log is never held in memory."""
    lines, size = [], 0
    try:
        for record in records:
            line = _format_log_record(record)
            lines.append(line)
            size += len(line)
            if size >= LOG_CHUNK_CHARS:
                yield "".join(lines)
                lines, size = [], 0
    except Exception as error:
        # The 200 status is already sent, so the file itself has to say it is incomplete.
        logger.exception("Reading the service log stopped early")
        lines.append(f"[log truncated: {type(error).__name__}]\n")
    if lines:
        yield "".join(lines)


def _log_message(text, status):
    return Response(text + "\n", status=status, mimetype="text/plain")


@settings_bp.route('/download-logs')
def download_logs():
    """Stream the service log as a file. The request guard requires a login."""
    hours = _requested_log_hours()
    if not JOURNAL_AVAILABLE:
        return _log_message(
            "Log download not available in development mode (cysystemd not installed).\n"
            f"Logs would normally show InkyPi service logs from the last {hours} hours.\n\n"
            "To see Flask development logs, check your terminal output.",
            200,
        )

    try:
        since = datetime.now() - timedelta(hours=hours)
        reader = JournalReader()
        reader.open(JournalOpenMode.SYSTEM)
        reader.add_filter(Rule("_SYSTEMD_UNIT", "inkypi.service"))
        reader.seek_realtime_usec(int(since.timestamp() * 1_000_000))
        records = iter(reader)
        first = next(records, None)
    except Exception as error:
        logger.exception("Could not open the service log")
        return _log_message(f"Could not read the service log: {error}", 500)

    if first is None:
        if _journal_access_denied():
            return _log_message(
                "The InkyPi service account is not allowed to read the system journal, "
                "so the log cannot be downloaded here.\n"
                "Read it over SSH as root instead:\n"
                f"  journalctl -u inkypi --since '{hours} hours ago' --no-pager",
                503,
            )
        return _log_message(f"No InkyPi log entries in the last {hours} hours.", 404)

    filename = f"inkypi_{datetime.now().strftime('%Y%m%d-%H%M%S')}.log"
    return Response(
        _log_chunks(chain((first,), records)),
        mimetype="text/plain",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
