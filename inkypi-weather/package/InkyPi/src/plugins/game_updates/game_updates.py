"""One page of official Steam posts, without account requests or display-time network I/O."""

from datetime import datetime, timezone
from functools import partial
import logging
import re
import time

from plugins.base_plugin.base_plugin import BasePlugin
from plugins.base_plugin.render_provenance import attach_source_provenance
from plugins.base_plugin.source_book import STALE_CACHE, Source, SourceBook, combined_provenance
from runtime.long_task_executor import task_context_or_default
from runtime.refresh_contracts import TaskCancelled, TaskContext
from utils.app_utils import coerce_bool
from utils.cache_manager import CacheBudget, CacheError
from utils.http_client import get_http_client
from utils.remote_thumbnails import collect_thumbnails, load_thumbnails

from . import sources
from .render import render_page

logger = logging.getLogger(__name__)
POPULAR = {"730": "反恐精英 2", "570": "Dota 2", "2767030": "漫威争锋", "2358720": "黑神话：悟空",
           "1091500": "赛博朋克 2077", "1938090": "使命召唤"}
MAX_GAMES = 6
MAX_POSTS = 7
# Fewer recently played games than this leave places for the popular ones.
MIN_GAMES = 4
TASK_SECONDS = 48
FEED_BUDGET = CacheBudget(14 * 86400, 32, 2 * 1024 * 1024)


def _valid_id(app):
    return bool(re.fullmatch(r"[1-9][0-9]{0,9}", app)) and int(app) < 2**32


def app_ids(raw):
    ids = list(dict.fromkeys(x for x in re.split(r"[,，;；\s]+", str(raw or "").strip()) if x))
    if len(ids) > MAX_GAMES or not all(map(_valid_id, ids)):
        raise ValueError("请填写最多 6 个有效的 Steam App ID，用空格或逗号分开。")
    return ids


def profile_games(device, dimensions):
    """Only read a matching, recent account snapshot. Never scan other players' files."""
    if not hasattr(device, "get_playlist_manager"):
        return {}
    try:
        from plugins.steam_profile_dashboard.steam_profile_dashboard import DEFAULT_STEAM_ID, SteamProfileDashboard

        snapshots = device.get_playlist_manager().snapshot_all_instances()
        profiles = [s for s in snapshots if s.plugin_id == "steam_profile_dashboard"]
        if len(profiles) != 1:
            return {}
        settings = dict(profiles[0].settings)
        steam_id = str(settings.get("steamId") or DEFAULT_STEAM_ID).strip()
        profile = SteamProfileDashboard({"id": "steam_profile_dashboard"})
        saved = profile._compatible_display_cache(settings, dimensions, steam_id, {"mode": "day"})
        if not saved or time.time() - saved["full_updated_at"] > 14 * 86400:
            return {}
        data = saved["data"]
        player = data["profile"]
        candidates = [{"appid": player.get("gameid"), "name": player.get("gameextrainfo")}]
        candidates.extend(data.get("recent_games") or [])
        games = {}
        for candidate in candidates:
            app = str(candidate.get("appid") or "")
            if _valid_id(app) and app not in games:
                label = profile._display_game_name(data, app, candidate.get("name"))
                games[app] = label[:90]
                if len(games) == MAX_GAMES:
                    break
        return games
    except TaskCancelled:
        raise
    except (ImportError, OSError, TypeError, ValueError, AttributeError, KeyError, RuntimeError) as exc:
        logger.info("Steam profile snapshot unavailable (%s)", type(exc).__name__)
        return {}


def _valid_choice(data):
    games = data.get("games")
    return (isinstance(games, dict) and 0 < len(games) <= MAX_GAMES and isinstance(data.get("origin"), str)
            and all(_valid_id(app) and (name is None or isinstance(name, str)) for app, name in games.items()))


# The games the last refresh read announcements for: a redraw in between shows the same ones,
# whatever the Steam profile page has learnt since.
CHOICE = Source("chosen_games", {"list": "automatic"}, None, 0, 0, validate=_valid_choice)


def choose_games(device, dimensions):
    """The recently played games, topped up with popular ones, and the header's words for them."""
    recent = profile_games(device, dimensions)
    if not recent:
        return dict(POPULAR), "热门游戏"
    if len(recent) >= MIN_GAMES:
        return recent, "最近游玩"
    popular = [(app, name) for app, name in POPULAR.items() if app not in recent]
    return {**recent, **dict(popular[:MAX_GAMES - len(recent)])}, "游玩+热门"


def _keep_choice(book, games, origin, now):
    try:
        book.write(CHOICE, {"schema": book.schema, "identity": dict(CHOICE.identity),
                            "fetched_at": now.astimezone(timezone.utc).isoformat(),
                            "data": {"games": games, "origin": origin}})
    except (OSError, ValueError, CacheError) as error:
        logger.warning("Game list not saved (%s)", type(error).__name__)


def select(rows):
    """One recent patch in focus, then one post per game, then other recent subjects."""
    ordered = sorted(rows, key=lambda r: r["at"], reverse=True)
    if not ordered:
        return []
    patches = [row for row in ordered if row["kind"] == "补丁"
               and ordered[0]["at"] - row["at"] <= 7 * 86400]
    # For releases within a day of the newest patch, favor engagement. Never put
    # a superseded patch for the same game above its latest one.
    leaders = {}
    for row in patches:
        if patches[0]["at"] - row["at"] < 86400:
            leaders.setdefault(row["game"], row)
    lead = max(leaders.values(), key=lambda r: r.get("up") or 0, default=ordered[0])
    selected, other, seen = [lead], [], {lead["game"]}
    for row in ordered:
        if row is lead:
            continue
        (other if row["game"] in seen else selected).append(row)
        seen.add(row["game"])
    while other and len(selected) < MAX_POSTS:
        covered = {item["kind"] for item in selected}
        index = next((i for i, row in enumerate(other)
                      if row["kind"] not in covered and other[0]["at"] - row["at"] < 3 * 86400), 0)
        selected.append(other.pop(index))
    return selected


def _images(posts, directory, context, offline):
    opts = dict(http=get_http_client(), context=context, cached_only=offline, safe_url=sources.safe_image_url,
                user_agent=sources.USER_AGENT, size=(420, 240), render_reserve_seconds=4,
                revalidate_seconds=7 * 86400)
    with collect_thumbnails() as images:
        images.update(load_thumbnails([p.get("image") or sources.cover(p["game"]) for p in posts],
                                      directory, **opts))
        fallback = [sources.cover(p["game"]) for p in posts if p.get("image") and p["image"] not in images
                    and sources.cover(p["game"]) not in images]
        if fallback:
            images.update(load_thumbnails(fallback, directory, **opts))
        images.update(load_thumbnails([sources.logo(p["game"]) for p in posts],
                                      directory, keep_alpha=True, **opts))
    return images


class GameUpdates(BasePlugin):
    def render_cached_display(self, settings, device_config, *, resolved_theme_context):
        return self.render_themed_image(settings, device_config, theme_render_only=True,
                                        resolved_theme_context=resolved_theme_context)

    def generate_image(self, settings, device_config):
        settings = settings or {}
        theme = settings.get("_inkypi_theme") or self.resolve_theme(settings, device_config)
        offline = any(coerce_bool(settings.get(k)) for k in (
            "_theme_render_only", "_cached_render_only", "cached_render_only"))
        parent = task_context_or_default(timeout_seconds=TASK_SECONDS)
        context = TaskContext(parent.cancel_event, min(parent.deadline_monotonic, parent.clock() + TASK_SECONDS),
                              parent.clock)
        context.raise_if_cancelled()
        dimensions = self.get_dimensions(device_config)
        ids = app_ids(settings.get("gameAppIds"))
        now = datetime.now(sources.PACIFIC)
        cache = self.cache_dir(env_var="GAME_UPDATES_CACHE_DIR", leaf="cache", create=False, strip=True)
        book = SourceBook(cache / "feeds", FEED_BUDGET, schema=1, max_bytes=64 * 1024, reserve_seconds=6)
        if ids:
            games, origin = {app: POPULAR.get(app) for app in ids}, "我的关注"
        elif offline and (kept := book.read(CHOICE)):
            games, origin = kept["data"]["games"], kept["data"]["origin"]
        else:
            games, origin = choose_games(device_config, dimensions)
        results, rows = [], []
        for app, name in games.items():
            spec = Source("steam_news", {"app": app}, partial(sources.fetch, app, name),
                          fresh_seconds=2 * 3600, usable_seconds=7 * 86400,
                          validate=partial(sources.valid, app=app), timeout_seconds=9)
            result = book.load(spec, now, allow_network=not offline, context=context,
                               force=not offline and coerce_bool(settings.get("forceRefresh")))
            results.append(result)
            data = result["data"]
            rows.extend({**row, "game": app, "name": data["name"], "stale": result["state"] == STALE_CACHE}
                        for row in data.get("rows", []))
        book.log_summary("game_updates", context)
        if not rows:
            raise RuntimeError("没有可用的 Steam 游戏公告，保留上次显示。")
        if not ids and not offline:
            _keep_choice(book, games, origin, now)
        posts = select(rows)
        images = _images(posts, cache / "covers", context, offline)
        try:
            context.raise_if_cancelled()
            image = render_page(dimensions, posts, images, theme.get("mode") == "night", now, origin, len(games))
        finally:
            for photo in images.values():
                photo.close()
        return attach_source_provenance(image, combined_provenance(results), detail="game_updates",
                                        transient_network_failure=book.transient_network_failure)
