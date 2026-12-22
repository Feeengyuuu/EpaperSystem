#!/usr/bin/env python3

"""InkyPi application construction and command-line entry point."""

from __future__ import annotations

import _thread
import argparse
import logging
import logging.config
import os
import signal
import threading
import time
import warnings
from collections.abc import Sequence
from pathlib import Path

from runtime.bytecode_cache import enable as _enable_bytecode_cache

# The service's own start, and each child multiprocessing spawns from it (which gets -B from the
# unit's environment and imports this file as __mp_main__): before the imports it is to speed up.
if __name__ in {"__main__", "__mp_main__"}:
    _enable_bytecode_cache(Path(__file__).resolve().parent)

# Spawn replays this entry point before the child can set its memory priority.
# Keep the bytecode setup above, but let each worker import only its own task.
if __name__ != "__mp_main__":
    from flask import Flask
    from jinja2 import ChoiceLoader, FileSystemLoader

    from blueprints.apikeys import apikeys_bp
    from blueprints.auth import auth_bp
    from blueprints.health import health_bp
    from blueprints.main import main_bp
    from blueprints.playlist import playlist_bp
    from blueprints.plugin import plugin_bp
    from blueprints.settings import settings_bp
    from config import Config
    from display.display_manager import DisplayManager
    from health import HealthCollector, HealthPublisher, ReadinessEvaluator
    from plugins.plugin_registry import load_plugins, register_plugin_blueprints
    from plugins.registry import PluginRegistry
    from refresh_task import RefreshTask
    from runtime.long_task_executor import shutdown_long_task_executors
    from runtime.malloc_tuning import limit_malloc_arenas
    from runtime_paths import RuntimePaths
    from security.request_limits import (
        WAITRESS_MAX_REQUEST_BODY_BYTES,
        configure_request_limits,
    )
    from security.credentials import CredentialStore, UnavailableCredentialStore
    from security.request_guard import install_request_guards
    from utils.app_utils import generate_startup_image
    from utils.browser_renderer import close_browser_renderer
    from utils.cache_manager import configure_cache_manager
    from utils.http_client import close_http_session, sanitize_dead_local_proxy_environment
    from utils.network_utils import disable_wifi_powersave, start_wifi_reconnect_watchdog
    from utils.secret_key import load_or_create_secret_key


    # pi-heif ships only in the Pi runtime requirements; HEIF support is optional elsewhere.
    try:
        from pi_heif import register_heif_opener
    except ImportError:
        register_heif_opener = None


logger = logging.getLogger(__name__)

MEMORY_PRESSURE_RESTART_EXIT_CODE = 75
RESTART_REQUEST_POLL_SECONDS = 0.25
MEMORY_PRESSURE_WORKER_STOP_TIMEOUT_SECONDS = 5.0
ISOLATION_RECOVERY_EXIT_TIMEOUT_SECONDS = 15.0
FORCED_EXIT_RECOVERY_REASONS = frozenset({
    "isolated_worker_cleanup_failed", "refresh_worker_overrun", "refresh_worker_unavailable",
})
PLATFORM_OS_NAME = os.name


def _interrupt_waitress_for_restart() -> None:
    if PLATFORM_OS_NAME == "nt":
        _thread.interrupt_main()
        return
    os.kill(os.getpid(), signal.SIGINT)


def _monitor_restart_request(refresh_task, stop_event: threading.Event) -> None:
    from runtime import worker_liveness
    from runtime.overrun_recovery import guard_for_refresh_task, stage_worker_overrun
    from runtime.service_watchdog import ServiceWatchdog

    overrun_guard = guard_for_refresh_task(refresh_task)
    liveness_guard = worker_liveness.guard_for_refresh_task(refresh_task)
    watchdog = ServiceWatchdog.from_environment()
    check_failed = False
    while True:
        watchdog.beat()
        if stop_event.wait(RESTART_REQUEST_POLL_SECONDS):
            watchdog.disarm()
            return
        request = getattr(refresh_task, "restart_request", None)
        try:
            if not request:
                request = stage_worker_overrun(overrun_guard, refresh_task)
            if not request:
                request = worker_liveness.stage_unavailable_worker(liveness_guard, refresh_task)
            check_failed = False
        except Exception:
            # A broken check must not end the monitor, and with it the watchdog's beats.
            if not check_failed:
                logger.exception("Refresh worker check failed")
            check_failed = True
        if not request:
            continue
        # From here on nothing beats: a shutdown that hangs is ended by systemd.
        logger.error(
            "Runtime restart request reached the process supervisor. | "
            "reason: %s | available_mb: %s | swap_percent: %s",
            request.get("reason", "unknown"),
            request.get("available_mb", "unknown"),
            request.get("swap_percent", "unknown"),
        )
        if request.get("reason") in FORCED_EXIT_RECOVERY_REASONS:
            # Try normal shutdown first, but its child cleanup can encounter
            # the same stuck coordinator, and an overrunning worker will not
            # stop. Keep the recovery bound outside both.
            # systemd owns the complete service cgroup and reaps its children.
            watchdog = threading.Timer(
                ISOLATION_RECOVERY_EXIT_TIMEOUT_SECONDS,
                _force_exit_after_isolation_cleanup_failure,
            )
            watchdog.daemon = True
            watchdog.start()
        if not request.get("recorded"):
            from runtime.runtime_status import record_supervised_recovery
            record_supervised_recovery(getattr(refresh_task, "device_config", None), request.get("reason"))
        _interrupt_waitress_for_restart()
        return


def _force_exit_after_isolation_cleanup_failure():
    logger.critical(
        "Isolated worker recovery exceeded its shutdown deadline; forcing "
        "supervised process replacement. | exit_code: %s",
        MEMORY_PRESSURE_RESTART_EXIT_CODE,
    )
    os._exit(MEMORY_PRESSURE_RESTART_EXIT_CODE)


def _mark_startup_degraded(app: Flask, stage: str, error: Exception) -> None:
    reasons = dict(app.config.get("STARTUP_DEGRADED_REASONS") or {})
    reasons[stage] = f"{type(error).__name__}: {error}"[:512]
    app.config["STARTUP_DEGRADED"] = True
    app.config["STARTUP_DEGRADED_REASONS"] = reasons


def display_startup_image_best_effort(app: Flask) -> bool:
    """Attempt the one-shot startup image without blocking the control plane."""

    device_config = app.config["DEVICE_CONFIG"]
    if device_config.get_config("startup") is not True:
        return True
    try:
        logger.info("Startup flag is set, displaying startup image")
        image = generate_startup_image(device_config.get_resolution())
        app.config["DISPLAY_MANAGER"].display_image(image)
        device_config.update_value("startup", False, write=True)
    except Exception as error:
        logger.exception("Startup image could not be displayed; continuing degraded")
        _mark_startup_degraded(app, "startup_image", error)
        return False
    return True


def _configure_process_logging() -> None:
    logging.config.fileConfig(
        os.path.join(os.path.dirname(__file__), "config", "logging.conf"),
        disable_existing_loggers=False,
    )
    logging.getLogger("waitress.queue").setLevel(logging.ERROR)
    # Suppress the known noisy Inky hardware warning only when the process is
    # actually launched; importing the application remains side-effect free.
    warnings.filterwarnings("ignore", message=".*Busy Wait: Held high.*")


def build_application(
    *,
    dev_mode: bool,
    runtime_paths: RuntimePaths | None = None,
) -> Flask:
    """Construct the Flask application without starting background services."""

    sanitize_dead_local_proxy_environment()
    paths = runtime_paths or RuntimePaths.from_environment(dev_mode=dev_mode)

    app = Flask(__name__)
    template_dirs = [
        os.path.join(os.path.dirname(__file__), "templates"),
        os.path.join(os.path.dirname(__file__), "plugins"),
    ]
    app.jinja_loader = ChoiceLoader([FileSystemLoader(directory) for directory in template_dirs])

    # Preserve the established construction order: configuration, display,
    # refresh service, then plugin registration.
    device_config = Config(runtime_paths=paths)
    display_manager = DisplayManager(device_config)
    plugin_registry = PluginRegistry(Path(__file__).parent / "plugins")
    app.extensions["plugin_registry"] = plugin_registry
    refresh_task = RefreshTask(device_config, display_manager, plugin_registry=plugin_registry)
    runtime_plugins = getattr(
        device_config,
        "get_runtime_plugins",
        device_config.get_plugins,
    )()
    load_plugins(runtime_plugins, registry=plugin_registry)

    app.config["RUNTIME_PATHS"] = paths
    app.config["DEV_MODE"] = dev_mode
    app.config["DEVICE_CONFIG"] = device_config
    app.config["DISPLAY_MANAGER"] = display_manager
    app.config["REFRESH_TASK"] = refresh_task
    app.config["STARTUP_DEGRADED"] = False
    app.config["STARTUP_DEGRADED_REASONS"] = {}
    display_init_error = getattr(display_manager, "initialization_error", None)
    if display_init_error is not None:
        _mark_startup_degraded(app, "display_init", display_init_error)
    health_publisher = HealthPublisher(release_id=paths.release_id)
    try:
        cache_manager = configure_cache_manager(
            paths,
            health_publisher=health_publisher,
        )
    except Exception as error:
        logger.exception("Managed plugin cache could not be initialized")
        _mark_startup_degraded(app, "cache_manager", error)
        cache_manager = None
    app.config["CACHE_MANAGER"] = cache_manager
    health_collector = HealthCollector(
        health_publisher,
        refresh_task=refresh_task,
        device_config=device_config,
        runtime_paths=paths,
        dev_mode=dev_mode,
        startup_state=lambda: {
            "degraded": app.config.get("STARTUP_DEGRADED", False),
            "reasons": app.config.get("STARTUP_DEGRADED_REASONS", {}),
        },
        cache_manager=cache_manager,
    )
    app.config["HEALTH_PUBLISHER"] = health_publisher
    app.config["HEALTH_COLLECTOR"] = health_collector
    app.config["READINESS_EVALUATOR"] = ReadinessEvaluator()
    configure_request_limits(app)
    app.secret_key = load_or_create_secret_key(paths.flask_secret_file)
    try:
        credential_store = CredentialStore(paths)
    except Exception as error:
        logger.exception("Administrator credential store could not be initialized")
        _mark_startup_degraded(app, "credentials", error)
        credential_store = UnavailableCredentialStore()
    app.config["CREDENTIAL_STORE"] = credential_store

    app.register_blueprint(main_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(settings_bp)
    app.register_blueprint(plugin_bp)
    app.register_blueprint(playlist_bp)
    app.register_blueprint(apikeys_bp)
    app.register_blueprint(auth_bp)
    register_plugin_blueprints(app)
    install_request_guards(app, credential_store, device_config)

    if register_heif_opener:
        register_heif_opener()
    else:
        logger.warning("pi-heif is not installed; HEIF/HEIC images will not be supported")

    return app


def _web_server_threads(device_config: Config) -> int:
    raw_threads = device_config.get_config("web_server_threads", default=4)
    try:
        threads = int(raw_threads)
    except (TypeError, ValueError):
        threads = 4
    return max(1, min(16, threads))


def _log_development_url(port: int) -> None:
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            local_ip = sock.getsockname()[0]
        logger.info("Serving on http://%s:%s", local_ip, port)
    except OSError:
        pass


def run(app: Flask, *, dev_mode: bool, port: int) -> int:
    """Run background work and HTTP serving while preserving degraded access."""

    device_config = app.config["DEVICE_CONFIG"]
    refresh_task = app.config["REFRESH_TASK"]
    health_collector = app.config.get("HEALTH_COLLECTOR")
    restart_monitor_stop = threading.Event()
    restart_monitor = threading.Thread(
        target=_monitor_restart_request,
        args=(refresh_task, restart_monitor_stop),
        name="inkypi-restart-monitor",
        daemon=True,
    )

    try:
        if health_collector is not None:
            try:
                health_collector.start()
            except Exception as error:
                logger.exception("Health collector failed to start")
                _mark_startup_degraded(app, "health_collector", error)
        try:
            refresh_task.start()
        except Exception as error:
            logger.exception("Refresh task failed to start; continuing degraded")
            _mark_startup_degraded(app, "refresh_task", error)

        display_startup_image_best_effort(app)

        if dev_mode:
            _log_development_url(port)

        from waitress import serve

        restart_monitor.start()
        serve(
            app,
            host="0.0.0.0",
            port=port,
            threads=_web_server_threads(device_config),
            max_request_body_size=WAITRESS_MAX_REQUEST_BODY_BYTES,
        )
        restart_request = getattr(refresh_task, "restart_request", None)
        if restart_request:
            logger.error(
                "Exiting InkyPi for supervised memory-pressure recovery. | "
                "exit_code: %s",
                MEMORY_PRESSURE_RESTART_EXIT_CODE,
            )
            return MEMORY_PRESSURE_RESTART_EXIT_CODE
        return 0
    finally:
        restart_monitor_stop.set()
        if restart_monitor.is_alive():
            restart_monitor.join(timeout=1.0)
        restart_requested = bool(getattr(refresh_task, "restart_request", None))
        refresh_stopped = True
        try:
            try:
                try:
                    if restart_requested:
                        refresh_stopped = (
                            refresh_task.stop(
                                join_timeout=(
                                    MEMORY_PRESSURE_WORKER_STOP_TIMEOUT_SECONDS
                                )
                            )
                            is not False
                        )
                    else:
                        refresh_stopped = refresh_task.stop() is not False
                except Exception:
                    if not restart_requested:
                        raise
                    refresh_stopped = False
                    logger.exception(
                        "Refresh worker stop failed during memory-pressure recovery; "
                        "continuing bounded cleanup before forced exit."
                    )
            finally:
                if health_collector is not None:
                    health_collector.stop()
        finally:
            try:
                shutdown_long_task_executors(
                    deadline_monotonic=time.monotonic() + 5.0,
                )
            finally:
                try:
                    close_browser_renderer()
                finally:
                    try:
                        close_http_session()
                    finally:
                        if restart_requested and not refresh_stopped:
                            logger.critical(
                                "Refresh worker did not stop during memory-pressure "
                                "recovery; forcing process exit. | exit_code: %s",
                                MEMORY_PRESSURE_RESTART_EXIT_CODE,
                            )
                            os._exit(MEMORY_PRESSURE_RESTART_EXIT_CODE)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the InkyPi service and return its process exit status."""

    parser = argparse.ArgumentParser(description="InkyPi Display Server")
    parser.add_argument("-d", "--dev", action="store_true", help="Run in development mode")
    args = parser.parse_args(argv)
    dev_mode = bool(args.dev)
    port = 8080 if dev_mode else 80

    # Before any service thread exists, so every later allocation uses the bounded arenas.
    malloc_settings = limit_malloc_arenas()
    _configure_process_logging()
    if malloc_settings:
        logger.info("Bounded process malloc. | %s",
                    " | ".join(f"{name}: {value}" for name, value in malloc_settings.items()))
    if dev_mode:
        logger.info("Starting InkyPi in DEVELOPMENT mode on port %s", port)
    else:
        logger.info("Starting InkyPi in PRODUCTION mode on port %s", port)
        disable_wifi_powersave()
        start_wifi_reconnect_watchdog()

    app = build_application(dev_mode=dev_mode)
    return run(app, dev_mode=dev_mode, port=port)


if __name__ == "__main__":
    raise SystemExit(main())
