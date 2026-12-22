from utils.resource_cache import resource_cache_metrics
import logging
import os
from copy import deepcopy
from plugins.base_plugin.presentation import PresentationMode
from plugins.base_plugin.theme_presentation import apply_media_theme_chrome
from plugins.plugin_registry import plugin_supports_day_night_theme
from plugins.plugin_settings import resolve_refresh_on_display_for_config
from runtime.refresh_contracts import thaw_payload
from utils.app_utils import resolve_path, get_fonts, resolve_dimensions
from utils.browser_renderer import get_browser_renderer
from utils.cache_manager import (
    CacheBudget,
    DEFAULT_CACHE_BUDGET,
    cache_namespace_for_directory,
)
from utils.image_loader import AdaptiveImageLoader
from utils.theme_utils import (
    EFFECTIVE_THEME_CONTEXT_INFO_KEY,
    is_valid_effective_theme_context,
    normalize_palette_colors,
    pinned_theme_context,
    resolve_plugin_theme,
)
from pathlib import Path

logger = logging.getLogger(__name__)

STATIC_DIR = resolve_path("static")
PLUGINS_DIR = resolve_path("plugins")
BASE_PLUGIN_DIR =  os.path.join(PLUGINS_DIR, "base_plugin")
BASE_PLUGIN_RENDER_DIR = os.path.join(BASE_PLUGIN_DIR, "render")

FRAME_STYLES = [
    {
        "name": "None",
        "icon": "frames/blank.png"
    },
    {
        "name": "Corner",
        "icon": "frames/corner.png"
    },
    {
        "name": "Top and Bottom",
        "icon": "frames/top_and_bottom.png"
    },
    {
        "name": "Rectangle",
        "icon": "frames/rectangle.png"
    }
]

class BasePlugin:
    """Base class for all plugins."""
    def __init__(self, config, **dependencies):
        self.config = config

        # Initialize adaptive image loader for device-aware image processing
        self.image_loader = AdaptiveImageLoader()

        self.render_dir = self.get_plugin_dir("render")
        if os.path.exists(self.render_dir):
            from jinja2 import Environment, FileSystemLoader, select_autoescape

            # instantiate jinja2 env with base plugin and current plugin render directories
            loader = FileSystemLoader([self.render_dir, BASE_PLUGIN_RENDER_DIR])
            self.env = Environment(
                loader=loader,
                autoescape=select_autoescape(['html', 'xml'])
            )

    def wants_refresh_on_display(self, settings):
        """Return whether cached playlist display should refresh this plugin instance."""
        return resolve_refresh_on_display_for_config(settings, self.config)

    def presentation_mode(self, settings) -> PresentationMode:
        """Return the safe default for plugins without an audited presentation bank."""
        return PresentationMode.NO_CHANGE

    def reconcile_presentation_receipt(self, settings, receipt) -> None:
        """Idempotent default for plugins without committed presentation state."""
        return None

    def reconcile_presentation_receipt_for_data(self, settings, receipt, device_config) -> None:
        """DATA may repair provider media before reconciling a committed receipt."""
        return self.reconcile_presentation_receipt(settings, receipt)

    def prepare_presentation(
        self,
        settings,
        device_config,
        *,
        request,
        resolved_theme_context,
    ):
        """Reject unsupported preparation without invoking the normal renderer."""
        raise NotImplementedError(
            "presentation preparation is not supported by this plugin"
        )

    def get_live_refresh_state(self, settings, current_dt):
        """Return live refresh state for scheduler cache refresh, or None when inactive."""
        return None

    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        """Redraw local cached values without providers, credentials or cache writes.

        Only explicitly audited manifest opt-ins may run on DISPLAY_CACHE.
        This does not attest DATA success or replace the last-good image.
        """
        raise NotImplementedError("local cached display redraw is not supported")

    def kept_theme_picture(self, settings, device_config, theme_mode):
        """A media page's own picture for ``theme_mode``, from local files only, or None.

        Without one a theme change reuses the picture drawn for the other theme.
        """
        return None

    def generate_image(self, settings, device_config):
        raise NotImplementedError("generate_image must be implemented by subclasses")

    def render_with_context(self, settings, device_config, *, execution_context, **render_options):
        """Explicit runtime boundary; existing plugins keep their theme renderer.

        New plugins may override this entry point to use the supplied task,
        instance identity and parent-owned image runner directly. The context
        rejects canceled or superseded results before they reach a commit.
        """
        return execution_context.run(
            lambda: self.render_themed_image(settings, device_config, **render_options)
        )

    def resolve_theme(self, settings, device_config, now=None, astronomy=None):
        """Resolve this plugin's theme using any manifest palette seeds."""
        manifest = self.config.get("_manifest")
        manifest_theme = getattr(manifest, "theme", None)
        palette = None
        if manifest_theme is not None:
            palette = {
                "day": manifest_theme.day,
                "night": manifest_theme.night,
            }
        return resolve_plugin_theme(
            settings,
            device_config,
            now=now,
            palette=palette,
            astronomy=astronomy,
        )

    def render_themed_image(
        self,
        settings,
        device_config,
        *,
        theme_render_only=False,
        resolved_theme_context=None,
    ):
        """Render through the shared plugin theme contract."""
        theme = (
            self.resolve_theme(settings, device_config)
            if resolved_theme_context is None
            else normalize_palette_colors(thaw_payload(resolved_theme_context))
        )
        render_settings = dict(settings or {})
        render_settings["_inkypi_theme"] = theme
        render_settings["_theme_render_only"] = bool(theme_render_only)
        if theme_render_only:
            render_settings.pop("forceRefresh", None)
            render_settings.pop("force_refresh", None)

        with resource_cache_metrics(self.get_plugin_id()), pinned_theme_context(theme):
            image = self.generate_image(render_settings, device_config)

        effective = getattr(image, "info", {}).get(
            EFFECTIVE_THEME_CONTEXT_INFO_KEY
        )
        accepts_effective = (
            self.get_plugin_id() == "weather"
            and not theme_render_only
            and is_valid_effective_theme_context(effective)
            and effective.get("requested_mode") == theme.get("requested_mode")
        )
        if accepts_effective:
            theme = deepcopy(dict(effective))
            image.info[EFFECTIVE_THEME_CONTEXT_INFO_KEY] = deepcopy(theme)
        else:
            image.info.pop(EFFECTIVE_THEME_CONTEXT_INFO_KEY, None)
        manifest = self.config.get("_manifest")
        manifest_theme = getattr(manifest, "theme", None)
        if (
            getattr(manifest_theme, "presentation", None) == "media"
            and theme["mode"] == "night"
        ):
            image = apply_media_theme_chrome(
                image,
                self.get_plugin_id(),
                theme,
                self.get_dimensions(device_config),
            )
        image.info["inkypi_theme_mode"] = theme["mode"]
        return image

    def get_dimensions(self, device_config):
        """Return the display resolution as (width, height), swapped for vertical orientation."""
        return resolve_dimensions(device_config)

    def cleanup(self, settings):
        """Optional cleanup method that plugins can override to delete associated resources.

        Called when a plugin instance is deleted. Plugins should override this to clean up
        any files, external resources, or other data associated with the plugin instance.

        Args:
            settings: The plugin instance's settings dict, which may contain file paths or other resources
        """
        pass  # Default implementation does nothing

    def get_plugin_id(self):
        return self.config.get("id")

    def get_plugin_dir(self, path=None):
        plugin_dir = os.path.join(PLUGINS_DIR, self.get_plugin_id())
        if path:
            plugin_dir = os.path.join(plugin_dir, path)
        return plugin_dir

    def cache_dir(self, env_var=None, leaf=None, create=True, strip=False):
        """Resolve a plugin cache directory, honoring an optional env-var override.

        env_var: name of an override environment variable (or None to skip)
        leaf:    subdirectory under the plugin dir used when no override is set
        create:  mkdir(parents=True, exist_ok=True) before returning
        strip:   strip() whitespace from the override value before using it
        """
        override = os.getenv(env_var) if env_var else None
        if strip and override is not None:
            override = override.strip()

        runtime_root_raw = os.getenv("INKYPI_CACHE_DIR", "").strip()
        runtime_root = Path(runtime_root_raw).expanduser() if runtime_root_raw else None
        if runtime_root is not None:
            plugin_root = runtime_root / "plugins" / self.get_plugin_id()
        else:
            plugin_root = Path(self.get_plugin_dir())

        if override:
            path = Path(override).expanduser()
            if runtime_root is not None and not path.is_absolute():
                path = plugin_root / path
        elif leaf is not None:
            path = plugin_root / leaf
        else:
            path = plugin_root
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def managed_cache_namespace(
        self,
        directory,
        budget: CacheBudget = DEFAULT_CACHE_BUDGET,
    ):
        """Return a budgeted namespace owning exactly ``directory``."""

        return cache_namespace_for_directory(directory, budget)

    def data_dir(
        self,
        env_var=None,
        leaf=None,
        create=True,
        strip=False,
        legacy_leaf=None,
    ):
        """Resolve durable per-plugin state outside the immutable release tree.

        ``legacy_leaf`` preserves an existing development location while
        production uses ``INKYPI_DATA_DIR/plugins/<plugin id>/<leaf>``.
        """
        override = os.getenv(env_var) if env_var else None
        if strip and override is not None:
            override = override.strip()

        runtime_root_raw = os.getenv("INKYPI_DATA_DIR", "").strip()
        runtime_root = Path(runtime_root_raw).expanduser() if runtime_root_raw else None
        if runtime_root is not None:
            plugin_root = runtime_root / "plugins" / self.get_plugin_id()
        else:
            plugin_root = Path(self.get_plugin_dir())

        if override:
            path = Path(override).expanduser()
            if runtime_root is not None and not path.is_absolute():
                path = plugin_root / path
        elif runtime_root is not None:
            path = plugin_root / leaf if leaf is not None else plugin_root
        else:
            fallback_leaf = legacy_leaf if legacy_leaf is not None else leaf
            path = plugin_root / fallback_leaf if fallback_leaf is not None else plugin_root
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def generate_settings_template(self):
        template_params = {
            "settings_template": "base_plugin/settings.html",
            "supports_day_night_theme": plugin_supports_day_night_theme(
                self.config
            ),
        }

        settings_path = self.get_plugin_dir("settings.html")
        if Path(settings_path).is_file():
            template_params["settings_template"] = f"{self.get_plugin_id()}/settings.html"

        template_params['frame_styles'] = FRAME_STYLES
        return template_params

    def render_image(
        self,
        dimensions,
        html_file,
        css_file=None,
        template_params=None,
        *,
        retry_once=False,
        abort_on_hard_pressure=False,
    ):
        template_params = dict(template_params or {})
        # load the base plugin and current plugin css files
        css_files = [os.path.join(BASE_PLUGIN_RENDER_DIR, "plugin.css")]
        if css_file:
            plugin_css = os.path.join(self.render_dir, css_file)
            css_files.append(plugin_css)

        template_params["style_sheets"] = css_files
        template_params["width"] = dimensions[0]
        template_params["height"] = dimensions[1]
        template_params["font_faces"] = get_fonts()
        template_params["static_dir"] = STATIC_DIR

        # load and render the given html template
        template = self.env.get_template(html_file)
        rendered_html = template.render(template_params)

        return get_browser_renderer().render_html(
            rendered_html,
            viewport=dimensions,
            failure_domain=f"{self.get_plugin_id()}:{html_file}",
            retry_once=retry_once,
            abort_on_hard_pressure=abort_on_hard_pressure,
        )
