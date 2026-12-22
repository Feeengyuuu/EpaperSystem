import functools
import os
import re
import sys
import uuid
import weakref
from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runtime.runtime_state import RuntimeStateStore  # noqa: E402
from tests.tmp_cleanup import (  # noqa: E402
    PROJECT_TMP,
    child_names,
    is_scratch_path,
    module_state_roots,
    remove_tree,
    settle_runtime_stores,
    sweep_stale,
)


TEST_TMP_ROOT = PROJECT_TMP / "pytest-fixtures"
TMP_PATH_SLUG_MAX_CHARS = 32
WINDOWS_SAFE_PATH_CHARS = 240
NESTED_VENV_SUFFIX = Path(
    "opt/releases/current-release/venv_inkypi/Scripts/python.exe"
)
_PHASE_REPORTS = pytest.StashKey[dict]()
_SCRATCH_PATHS = pytest.StashKey[list]()
_KNOWN_ROOTS = pytest.StashKey[tuple]()

# Runtime stores debounce writes on daemon timers. Track them so a store a test leaves
# dirty is flushed before its directory is deleted, instead of failing seconds later.
_LIVE_RUNTIME_STORES = weakref.WeakSet()
_runtime_store_init = RuntimeStateStore.__init__


@functools.wraps(_runtime_store_init)
def _tracked_runtime_store_init(self, *args, **kwargs):
    _runtime_store_init(self, *args, **kwargs)
    _LIVE_RUNTIME_STORES.add(self)


RuntimeStateStore.__init__ = _tracked_runtime_store_init


def _tmp_root_with_windows_headroom(root: Path) -> Path:
    """Keep enough room for release/venv fixtures under a nested basetemp."""

    longest_leaf = "x" * (TMP_PATH_SLUG_MAX_CHARS + 1 + 32)
    nested = root / longest_leaf / NESTED_VENV_SUFFIX
    if len(str(nested)) <= WINDOWS_SAFE_PATH_CHARS:
        return root
    return TEST_TMP_ROOT


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    item.stash.setdefault(_PHASE_REPORTS, {})[report.when] = report
    return report


def _keep_for_debugging(node) -> bool:
    return any(report.failed for report in node.stash.get(_PHASE_REPORTS, {}).values())


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    result = yield
    # Runs after every fixture finalizer, including monkeypatch undo, so the real os/shutil apply.
    paths = item.stash.get(_SCRATCH_PATHS, [])
    if paths and not _keep_for_debugging(item):
        settle_runtime_stores(_LIVE_RUNTIME_STORES, paths)
        for path in paths:
            remove_tree(path)
    return result


@pytest.fixture(scope="session", autouse=True)
def _deduplicate_spawn_search_path():
    # Test modules prepend src and pytest adds the package root repeatedly.
    # Spawned children inherit the whole search path and pay for every duplicate
    # while importing their tasks. Keep the first occurrence of each entry.
    sys.path[:] = list(dict.fromkeys(sys.path))


def pytest_collection_finish(session):
    # Helper modules imported by other tests (e.g. tests.test_refresh_task) own roots too.
    roots = {TEST_TMP_ROOT}
    for name, module in list(sys.modules.items()):
        if name.startswith("tests."):
            roots.update(module_state_roots(module))
    session.config.stash[_KNOWN_ROOTS] = tuple(sorted(roots))


@pytest.fixture(autouse=True)
def _presentation_banks_remember_no_decodes():
    """The comic cover, magazine, newspaper and Pixiv banks remember for the whole process which
    stored files decoded: each test starts with nothing remembered."""
    from plugins.gcd_comic_covers import presentation_bank as gcd_bank
    from plugins.magazine_covers import presentation_bank as magazine_bank
    from plugins.newspaper import presentation_bank as newspaper_bank
    from plugins.pixiv_r18_ranking import presentation_bank as pixiv_bank

    gcd_bank._DECODED_MEDIA.clear()
    magazine_bank._DECODED_MEDIA.clear()
    newspaper_bank._DECODED_MEDIA.clear()
    pixiv_bank._DECODED_MEDIA.clear()
    from plugins.backtothedate import presentation_bank as backtothedate_bank

    backtothedate_bank._DECODED_MEDIA.clear()
    from plugins.daily_art import presentation_bank as daily_art_bank

    daily_art_bank._DECODED_MEDIA.clear()


@pytest.fixture(autouse=True)
def _no_page_is_noted_as_the_next_display(monkeypatch):
    """The scheduler notes the page shown next for the whole process: each test starts with none."""
    from runtime import source_refresh_scope

    monkeypatch.setattr(source_refresh_scope, "_next_display", None)


@pytest.fixture(autouse=True)
def _extra_sports_feeds_offline(monkeypatch):
    """The sports page's UFC, tennis and MotoGP feeds never reach the network in tests: their
    loader finds no client (and leaves the leagues out) unless a test gives it one."""
    from plugins.sports_dashboard import extra_feeds

    def offline():
        raise RuntimeError("extra sports feeds are offline in tests")

    monkeypatch.setattr(extra_feeds, "create_single_attempt_http_client", offline)


@pytest.fixture(autouse=True)
def _supercharger_news_offline(monkeypatch):
    """The vehicle page's Supercharger news never reaches the network in tests: its loader finds
    no client (and the page keeps its vehicle strip) unless a test gives it one."""
    from plugins.vehicle_status import superchargers

    def offline():
        raise RuntimeError("Supercharger news is offline in tests")

    monkeypatch.setattr(superchargers, "get_http_client", offline)


@pytest.fixture(autouse=True)
def _money_radar_rotating_feeds_offline(monkeypatch):
    """Money Radar's optional feeds (CBOE, China, chatter, Kalshi, the slow public figures) never reach
    the network in tests: their requests fail, which leaves the page as it was, unless a test
    stands in for them."""
    from plugins.money_radar import extras, kalshi, public_figures

    def offline(*_args, **_kwargs):
        raise RuntimeError("Money Radar's optional feeds are offline in tests")

    for module in (extras, kalshi, public_figures):
        monkeypatch.setattr(module, "_get", offline)


@pytest.fixture(autouse=True)
def _stock_tracker_market_feeds_offline(monkeypatch):
    """The stock page's Nasdaq extras never reach the network in tests: a refresh asks for no
    insider or short-interest reply, unless a test stands in for them."""
    from plugins.stocktracker import market_signals

    monkeypatch.setattr(market_signals, "FETCH_PER_REFRESH", 0)


@pytest.fixture(autouse=True)
def _local_events_feeds_offline(monkeypatch):
    """Local Events' keyless feeds (DoTheBay, Luma) never reach the network in tests: their
    loader finds no client (and leaves them out) unless a test gives it one."""
    from plugins.ticketmaster_events import local_sources

    def offline():
        raise RuntimeError("local events feeds are offline in tests")

    monkeypatch.setattr(local_sources, "get_http_client", offline)


@pytest.fixture(autouse=True)
def _calendar_season_schedule_offline(monkeypatch):
    """The calendar's Steam sale and GDQ schedule never reaches the network in tests: a refresh
    only replays what is stored, unless a test gives the provider a reader of its own."""
    from plugins.simple_calendar.season_events import SeasonEventProvider

    refresh = SeasonEventProvider.refresh

    def offline(self, settings, *, now=None):
        if self.fetch_text is None:
            return self.read(settings, now=now)
        return refresh(self, settings, now=now)

    monkeypatch.setattr(SeasonEventProvider, "refresh", offline)


@pytest.fixture(autouse=True)
def _tech_pulse_extra_boards_offline(monkeypatch):
    """Tech Pulse's LMArena board never reaches the network in tests: its
    loader finds no client (and keeps what it has) unless a test gives it one."""
    from plugins.tech_pulse import extras

    def offline():
        raise RuntimeError("Tech Pulse's extra boards are offline in tests")

    monkeypatch.setattr(extras, "get_http_client", offline)


@pytest.fixture(autouse=True)
def _steam_charts_offline_and_out_of_the_checkout(monkeypatch, request):
    """Steam Charts never reaches Steam in tests and keeps nothing beside its code: its loaders
    find no client unless a test gives them one, and with no cache root set what it keeps (covers,
    studio logos, rank state) goes under a scratch folder that the test's teardown removes. A
    test that sets INKYPI_CACHE_DIR or the plugin's cache_dir still decides for itself."""
    from plugins.steam_charts import steam_charts
    from plugins.steam_charts.steam_charts import SteamCharts

    def offline():
        raise RuntimeError("Steam is offline in tests")

    monkeypatch.setattr(steam_charts, "get_http_client", offline)
    beside_the_code = SteamCharts.cache_dir
    scratch = None

    def cache_dir(self, *args, **kwargs):
        nonlocal scratch
        if os.getenv("INKYPI_CACHE_DIR", "").strip():
            return beside_the_code(self, *args, **kwargs)
        if scratch is None:
            scratch = TEST_TMP_ROOT / f"steam-charts-{uuid.uuid4().hex}"
            request.node.stash.setdefault(_SCRATCH_PATHS, []).append(scratch)
        with pytest.MonkeyPatch.context() as cache_root:
            cache_root.setenv("INKYPI_CACHE_DIR", str(scratch))
            return beside_the_code(self, *args, **kwargs)

    monkeypatch.setattr(SteamCharts, "cache_dir", cache_dir)


@pytest.fixture(autouse=True)
def _collect_new_scratch_entries(request):
    """Discover scratch entries created by module-specific test helpers."""

    roots = request.config.stash.get(_KNOWN_ROOTS, (TEST_TMP_ROOT,))
    # tmp_path registers its own directory. A sibling created during this
    # test can belong to another pytest process still using its caches.
    before = {root: child_names(root) for root in roots if root != TEST_TMP_ROOT}
    yield
    created = request.node.stash.setdefault(_SCRATCH_PATHS, [])
    for root, existing in before.items():
        created.extend(root / name for name in sorted(child_names(root) - existing))


@pytest.fixture
def tmp_path(request, tmp_path_factory):
    configured_root = request.config.getoption("basetemp")
    root = tmp_path_factory.getbasetemp() if configured_root else TEST_TMP_ROOT
    root = _tmp_root_with_windows_headroom(root)
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", request.node.nodeid)
    slug = slug[-TMP_PATH_SLUG_MAX_CHARS:]
    path = root / f"{slug}-{uuid.uuid4().hex}"
    path.mkdir(parents=True, exist_ok=False)
    if is_scratch_path(path):
        request.node.stash.setdefault(_SCRATCH_PATHS, []).append(path)
    return path


def pytest_sessionfinish(session):
    sweep_stale(session.config.stash.get(_KNOWN_ROOTS, (TEST_TMP_ROOT,)))


@pytest.fixture(autouse=True)
def _lol_schedules_kept_per_test(tmp_path_factory, monkeypatch):
    """The Sports Dashboard keeps each league's schedule answer between renders. Kept beside the
    code, one test's answer would be the next test's schedule."""
    from plugins.sports_dashboard.sports_dashboard import SportsDashboard

    folder = tmp_path_factory.mktemp("lol-schedules")
    monkeypatch.setattr(SportsDashboard, "_lol_schedule_dir", lambda self: folder)
