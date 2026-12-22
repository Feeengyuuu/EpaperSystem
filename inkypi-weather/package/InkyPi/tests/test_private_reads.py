"""Anonymous reads must never carry a stored plugin setting or the service log."""

from pathlib import Path
import sys
from types import SimpleNamespace

from flask import Flask
from jinja2 import ChoiceLoader, FileSystemLoader
import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

import blueprints.plugin as plugin_blueprint
import plugins.ai_image_multiverse.ai_image_multiverse as multiverse
from blueprints.apikeys import apikeys_bp
from blueprints.auth import auth_bp
from blueprints.health import health_bp
from blueprints.main import main_bp
from blueprints.playlist import playlist_bp
from blueprints.plugin import plugin_bp
from blueprints.settings import settings_bp
from health import HealthPublisher, ReadinessEvaluator
from model import PlaylistManager, RefreshInfo
from security.credentials import CredentialStore
from security.request_guard import install_request_guards

PRIVATE = "private-feed-marker"
PAGE_LOAD = {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"}


class DeviceConfig:
    plugin_image_dir = "."

    def __init__(self):
        self.config = {
            "name": "Frame",
            "timezone": "UTC",
            "open_display_control": True,
            "private_note": PRIVATE,
        }
        self.manager = PlaylistManager.from_dict({"playlists": [{
            "name": "Default", "start_time": "00:00", "end_time": "24:00",
            "plugins": [{
                "plugin_id": "simple_calendar", "name": "Date",
                "plugin_settings": {
                    "personalCalendarURLs[]": [f"https://calendar.example/{PRIVATE}/basic.ics"],
                    "latitude": f"37.0-{PRIVATE}",
                },
                "refresh": {"interval": 300}, "instance_uuid": "date-uuid",
            }],
        }]})

    def get_config(self, key=None, default=None):
        return self.config if key is None else self.config.get(key, default)

    def get_playlist_manager(self):
        return self.manager

    def get_plugin(self, plugin_id):
        return next((item for item in self.get_plugins() if item["id"] == plugin_id), None)

    def get_plugins(self):
        manifest = SimpleNamespace(capabilities=SimpleNamespace(supports_day_night_theme=False))
        return [{"id": "simple_calendar", "display_name": "Calendar", "_manifest": manifest}]

    def get_refresh_info(self):
        return RefreshInfo(refresh_type="Playlist", plugin_id="simple_calendar", refresh_time=None, image_hash=None,
                           playlist="Default", plugin_instance="Date")


class Plugin:
    def generate_settings_template(self):
        return {"settings_template": "base_plugin/settings.html", "frame_styles": []}


class RefreshTask:
    error_code = "refresh_failed"

    def get_manual_update_job(self, job_id):
        if job_id != "job":
            return None
        return {"id": job_id, "status": "failed", "error_code": self.error_code,
                "error": f"404 with url: /ical/{PRIVATE}/basic.ics"}

    def cache_path_for_snapshot(self, _snapshot):
        return "missing.png"

    def runtime_status_snapshot(self):
        return {"instances": [PRIVATE], "recoveries": []}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_blueprint, "get_plugin_instance", lambda _config: Plugin())
    monkeypatch.setattr(multiverse, "_read_presets", lambda: [{"id": "a", "label": "A", "prompt": PRIVATE}])
    env_file = tmp_path / "inkypi.env"
    env_file.write_text(f"CUSTOM_KEY={PRIVATE}\n", encoding="utf-8")
    monkeypatch.setattr("blueprints.apikeys.get_env_path", lambda: str(env_file))
    app = Flask(__name__, template_folder=str(SRC / "templates"), static_folder=str(SRC / "static"))
    app.jinja_loader = ChoiceLoader([FileSystemLoader(SRC / "templates"), FileSystemLoader(SRC / "plugins")])
    app.secret_key = "private-read-secret"
    store = CredentialStore(tmp_path)
    store.consume_bootstrap_token(store.create_bootstrap_token(), "strong-password")
    config = DeviceConfig()
    app.config.update(DEVICE_CONFIG=config, REFRESH_TASK=RefreshTask(),
                      HEALTH_PUBLISHER=HealthPublisher(release_id="test"),
                      READINESS_EVALUATOR=ReadinessEvaluator())
    for blueprint in (main_bp, health_bp, settings_bp, plugin_bp, playlist_bp, apikeys_bp, auth_bp):
        app.register_blueprint(blueprint)
    install_request_guards(app, store, config)
    return app


def _sign_in(client):
    with client.session_transaction() as session:
        session["admin_identity"] = "admin"


def _get_paths(app):
    """Every registered GET route, the settings page also with its instance argument."""
    values = {"plugin_id": "simple_calendar", "instance_name": "Date", "playlist_name": "Default",
              "job_id": "job", "filename": "icon.png"}
    adapter = app.url_map.bind("localhost")
    paths = [adapter.build(rule.endpoint, {name: values[name] for name in rule.arguments})
             for rule in app.url_map.iter_rules() if "GET" in rule.methods]
    return [*paths, "/plugin/simple_calendar?instance=Date", "/plugin/ai_image_multiverse/presets/list"]


def test_no_anonymous_get_route_returns_a_stored_value(app):
    client = app.test_client()
    for path in _get_paths(app):
        for headers in (PAGE_LOAD, {"Accept": "application/json"}, {"Host": "rebound.example"}):
            assert PRIVATE.encode() not in client.get(path, headers=headers).data, path


@pytest.mark.parametrize("path", [
    "/plugin/simple_calendar?instance=Date",
    "/plugin/simple_calendar?instance=",
    "/plugin/simple_calendar?instance=Unknown",
    "/download-logs?hours=24",
])
def test_private_pages_send_a_browser_to_login_and_back(app, path):
    client = app.test_client()

    response = client.get(path, headers=PAGE_LOAD)
    assert response.status_code == 302
    assert response.headers["Cache-Control"] == "no-store"
    assert response.location.startswith("/auth/login?next=")

    form = client.get(response.location)
    assert form.status_code == 200
    with client.session_transaction() as session:
        token = session["csrf_token"]
    signed_in = client.post(response.location, data={"password": "strong-password", "_csrf_token": token})
    assert signed_in.status_code == 302
    assert signed_in.location == path

    plain = app.test_client().get(path)
    assert plain.status_code == 401
    assert plain.get_json()["error_code"] == "authentication_required"


def test_signed_in_owner_still_gets_the_prefilled_form(app):
    client = app.test_client()
    _sign_in(client)

    response = client.get("/plugin/simple_calendar?instance=Date")

    assert response.status_code == 200
    assert PRIVATE in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get("/plugin/ai_image_multiverse/presets/list").get_json()["presets"][0]["prompt"] == PRIVATE


def test_pages_used_without_a_login_stay_public(app):
    """The phone, the brief publisher, health probes and tools/release read these."""
    client = app.test_client()
    for path in ("/", "/playlist", "/plugins", "/plugin/simple_calendar", "/healthz", "/api/now-playing",
                 "/api/now-playing/previews", "/settings", "/api-keys"):
        response = client.get(path, headers={"Host": "192.0.2.77"})
        assert response.status_code == 200, path
    assert '<meta name="inkypi-csrf-token" content="' in client.get("/").text
    # No cache or committed display in this fixture: the routes answer, not the guard.
    assert client.get("/plugin_instance_image/Default/simple_calendar/Date").status_code == 404
    assert client.get("/api/current_image").status_code == 404


def test_only_a_plugins_own_error_text_is_hidden_from_anonymous_readers(app):
    client = app.test_client()
    task = app.config["REFRESH_TASK"]

    hidden = client.get("/refresh_job/job").get_json()["job"]
    assert hidden["error_code"] == "refresh_failed"
    assert hidden["error"] == "This page could not be refreshed. Sign in to see the reason."

    task.error_code = "presentation_display_failed"
    assert PRIVATE not in client.get("/refresh_job/job").text
    task.error_code = "cache_unavailable"
    assert PRIVATE in client.get("/refresh_job/job").text

    task.error_code = "refresh_failed"
    _sign_in(client)
    assert PRIVATE in client.get("/refresh_job/job").text
