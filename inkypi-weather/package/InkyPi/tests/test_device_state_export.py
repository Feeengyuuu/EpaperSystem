"""Root-side device-state export: fixed allow-list, bounds and updater guards, on local fixtures."""

import errno
import hashlib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "install" / "lib"))
sys.path.insert(0, str(PACKAGE.parents[2] / "tools" / "release"))

import device_state_export as export_module  # noqa: E402
from release_state import ReleaseLayout  # noqa: E402
from release_state_backup import read_state  # noqa: E402

RELEASE = "deploy-20261221T120000Z-state-aaaaaaaa"
CONFIG = "/var/lib/inkypi/config/device.json"
ENV = "/etc/inkypi/inkypi.env"
DATA = "/var/lib/inkypi/data"


class PortableFiles(export_module.HostFiles):
    """The same interface where the host has no dir_fd or O_NOFOLLOW (Windows)."""

    def __init__(self, root, links=()):
        super().__init__(str(root))
        self.links = set(links)

    def _path(self, path):
        if any(path == link or path.startswith(link + "/") for link in self.links):
            raise OSError(errno.ELOOP, "symlink")
        return Path(self.root) / path.lstrip("/")

    def open_file(self, path):
        return os.open(self._path(path), os.O_RDONLY | getattr(os, "O_BINARY", 0))

    def list_directory(self, path):
        folder = self._path(path)
        entries = [(item.name, "symlink" if path + "/" + item.name in self.links
                    else "directory" if item.is_dir() else "file") for item in folder.iterdir()]
        return os.stat(folder), sorted(entries)


@pytest.fixture
def host(tmp_path):
    root = tmp_path / "host"

    def write(path, data=b"x"):
        target = root / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    write(CONFIG, b'{"playlist_config":{"playlists":[]},"key":"config-secret"}')
    write(ENV, b"API_KEY=env-secret\n")
    write(DATA + "/runtime_state.json", b"{}")
    write(DATA + "/fonts/sports-nba-score.ttf", b"font")
    return SimpleNamespace(root=root, write=write)


def collect(files, **kwargs):
    stream = io.BytesIO()
    pauses = []
    export_module.export(stream, files, sleep=pauses.append, **kwargs)
    with tarfile.open(fileobj=io.BytesIO(stream.getvalue()), mode="r:") as archive:
        members = archive.getmembers()
        contents = {item.name: archive.extractfile(item).read() for item in members if item.isreg()}
    assert members[-1].name == export_module.INDEX_NAME
    return json.loads(contents.pop(export_module.INDEX_NAME)), contents, members, pauses


def test_export_streams_the_allow_list_with_a_matching_final_index(host):
    host.write("/etc/passwd", b"not listed")
    host.write("/etc/inkypi/other.env", b"not listed")
    host.write("/boot/firmware/config.txt", b"dtoverlay=cma-64\n")
    host.write("/var/spool/cron/crontabs/owner", b"* * * * * true\n")
    host.write("/etc/systemd/journald.conf.d/90-inkypi.conf", b"[Journal]\n")
    host.write("/etc/NetworkManager/system-connections/Home WiFi.nmconnection", b"psk=wifi-secret\n")

    index, contents, members, _pauses = collect(PortableFiles(host.root))

    assert set(contents) == {
        CONFIG[1:], ENV[1:], "boot/firmware/config.txt", "var/spool/cron/crontabs/owner",
        "etc/systemd/journald.conf.d/90-inkypi.conf", "etc/NetworkManager/system-connections/Home WiFi.nmconnection",
        "var/lib/inkypi/data/runtime_state.json", "var/lib/inkypi/data/fonts/sports-nba-score.ttf"}
    assert {item["path"]: (item["size"], item["sha256"]) for item in index["files"]} == {
        name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in contents.items()}
    assert index["total_bytes"] == sum(map(len, contents.values()))
    assert "secret" not in json.dumps(index).replace("flask_secret", "").replace("/secrets", "")
    assert "var/lib/inkypi/data" in {item.name for item in members if item.isdir()}
    assert {"path": "/var/lib/inkypi/config/flask_secret", "reason": "missing"} in index["skipped"]


def test_the_release_toolkit_accepts_what_the_device_exports(host):
    stream = io.BytesIO()
    export_module.export(stream, PortableFiles(host.root), sleep=lambda seconds: None)
    index, contents = read_state(stream.getvalue())
    assert contents[ENV[1:]] == b"API_KEY=env-secret\n" and len(index["files"]) == len(contents) == 4


def test_caches_and_downloadable_pictures_are_left_out_but_history_and_uploads_stay(host):
    kept = ["/plugins/tech_pulse/state/trends.json", "/plugins/stocktracker/.stocktracker_history/a.json",
            "/telegram_account/telegram.session", "/uploads/photo.jpg"]
    dropped = ["/plugins/newspaper/presentation-media/a.jpg", "/plugins/x/cache/a.json",
               "/plugins/x/.daily_art_cache/a.json", "/plugins/x/state/cover.png"]
    for path in kept + dropped:
        host.write(DATA + path)

    index, contents, _members, _pauses = collect(PortableFiles(host.root))

    names = {"/" + name for name in contents}
    assert {DATA + path for path in kept} <= names
    assert not {DATA + path for path in dropped} & names
    assert index["excluded"]["cache_directories"] == 3 and index["excluded"]["cache_files"] == 1


def test_symlinks_are_reported_and_never_followed(host):
    host.write(DATA + "/stolen", b"root only")
    host.write(DATA + "/linked/inner", b"root only")

    index, contents, _members, _pauses = collect(
        PortableFiles(host.root, links=[DATA + "/stolen", DATA + "/linked"]))

    assert not any("stolen" in name or "linked" in name for name in contents)
    assert {"path": DATA + "/stolen", "reason": "symlink"} in index["skipped"]
    assert {"path": DATA + "/linked", "reason": "symlink"} in index["skipped"]


@pytest.mark.parametrize("path", [CONFIG, ENV])
@pytest.mark.parametrize("case", ["missing", "symlink", "large"])
def test_a_required_file_that_cannot_be_exported_fails_the_whole_export(host, path, case):
    links = [path] if case == "symlink" else []
    if case == "missing":
        (host.root / path[1:]).unlink()
    elif case == "large":
        host.write(path, b"x" * (export_module.SMALL_FILE_BYTES + 1))
    stream = io.BytesIO()
    with pytest.raises(export_module.ExportError, match="required file"):
        export_module.export(stream, PortableFiles(host.root, links=links))
    assert export_module.INDEX_NAME.encode() not in stream.getvalue()


def test_per_file_and_total_bounds_skip_and_report(host, monkeypatch):
    host.write(DATA + "/huge.json", b"x" * (export_module.SMALL_FILE_BYTES + 1))
    index, contents, _members, _pauses = collect(PortableFiles(host.root))
    assert DATA[1:] + "/huge.json" not in contents
    assert {"path": DATA + "/huge.json", "reason": "larger than the per-file bound"} in index["skipped"]

    host.write(DATA + "/fonts/big.ttf", b"x" * 5000)
    monkeypatch.setattr(export_module, "MAX_TOTAL_BYTES", 2000)
    index, contents, _members, _pauses = collect(PortableFiles(host.root))
    assert index["total_bytes"] <= 2000 and CONFIG[1:] in contents
    assert {"path": DATA + "/fonts/big.ttf", "reason": "total export bound reached"} in index["skipped"]


def test_large_files_are_streamed_and_the_transfer_is_paced(host):
    payload = os.urandom(9 * export_module.MIB)
    host.write(DATA + "/fonts/msyh.ttc", payload)
    _index, contents, _members, pauses = collect(PortableFiles(host.root))
    assert contents[DATA[1:] + "/fonts/msyh.ttc"] == payload
    assert pauses == [export_module.PACE_SECONDS] * 2


def test_a_file_changing_during_every_read_is_marked(host, monkeypatch):
    stamps = iter(range(1000))
    monkeypatch.setattr(export_module, "_identity", lambda info: (info.st_size, next(stamps)))
    monkeypatch.setattr(export_module.time, "sleep", lambda seconds: None)
    index, _contents, _members, _pauses = collect(PortableFiles(host.root))
    assert index["files"] and all(item["changed_while_reading"] for item in index["files"])


def test_a_large_file_written_while_it_is_streamed_is_marked(host, monkeypatch):
    """A Telegram session or history database over 1 MiB is streamed, not read twice."""
    path = host.root / (DATA + "/telegram_account/telegram.session")[1:]
    host.write(DATA + "/telegram_account/telegram.session", b"a" * (2 * export_module.MIB))
    host.write(DATA + "/history.db", b"b" * (2 * export_module.MIB))
    read = export_module._HashingReader.read

    def read_while_written(reader, size=-1):
        if not isinstance(reader.stream, io.BytesIO):
            info = os.fstat(reader.stream.fileno())
            if os.path.samestat(info, os.stat(path)):
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
        return read(reader, size)

    monkeypatch.setattr(export_module._HashingReader, "read", read_while_written)
    index, _contents, _members, _pauses = collect(PortableFiles(host.root))
    assert [item["path"] for item in index["files"] if item.get("changed_while_reading")] == [
        DATA[1:] + "/telegram_account/telegram.session"]


def test_helper_takes_no_arguments_and_refuses_a_terminal(monkeypatch):
    with pytest.raises(export_module.ExportError, match="no arguments"):
        export_module.main(["/etc/shadow"])
    monkeypatch.setattr(export_module.sys, "stdout", SimpleNamespace(isatty=lambda: True))
    with pytest.raises(export_module.ExportError, match="terminal"):
        export_module.main([])


def test_every_path_component_is_opened_without_following_links(monkeypatch):
    calls, closed = [], []

    def open_at(name, flags, **kwargs):
        calls.append((name, flags, kwargs))
        if name == "data":
            raise OSError(errno.ENOTDIR, "symlink refused")
        return 10 + len(calls)

    fake = SimpleNamespace(O_RDONLY=0, O_DIRECTORY=1, O_NOFOLLOW=2, O_CLOEXEC=4, O_NONBLOCK=8,
                           open=open_at, close=closed.append)
    monkeypatch.setattr(export_module, "os", fake)
    files = export_module.HostFiles()
    assert files.open_file("/etc/inkypi/inkypi.env") == 14
    assert [name for name, _flags, _kwargs in calls] == ["/", "etc", "inkypi", "inkypi.env"]
    assert [flags for _name, flags, _kwargs in calls] == [7, 7, 7, 14]
    assert [kwargs for _name, _flags, kwargs in calls] == [{}, {"dir_fd": 11}, {"dir_fd": 12}, {"dir_fd": 13}]
    assert closed == [11, 12, 13]

    calls.clear(), closed.clear()
    with pytest.raises(OSError, match="symlink"):
        files.open_file("/var/data/x")
    assert closed == [11, 12]


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX dir_fd and symlinks")
def test_real_posix_access_refuses_links_in_files_directories_and_parents(host):
    outside = host.root.parent / "outside"
    outside.mkdir()
    (outside / "shadow").write_bytes(b"root only")
    data = host.root / DATA[1:]
    (data / "link").symlink_to(outside / "shadow")
    (data / "folder").symlink_to(outside, target_is_directory=True)
    os.mkfifo(data / "pipe")

    index, contents, _members, _pauses = collect(export_module.HostFiles(str(host.root)))

    assert contents[ENV[1:]] == b"API_KEY=env-secret\n" and DATA[1:] + "/runtime_state.json" in contents
    assert b"root only" not in contents.values()
    reasons = {item["path"]: item["reason"] for item in index["skipped"]}
    assert reasons[DATA + "/link"] == reasons[DATA + "/folder"] == "symlink"
    assert reasons[DATA + "/pipe"] == "not a regular file"
    real_env_folder = host.root / "etc" / "inkypi"
    real_env_folder.rename(outside / "inkypi")
    real_env_folder.symlink_to(outside / "inkypi", target_is_directory=True)
    with pytest.raises(export_module.ExportError):
        export_module.export(io.BytesIO(), export_module.HostFiles(str(host.root)))


# --- the updater verb --------------------------------------------------------------------------------------------


def load_updater():
    loader = SourceFileLoader("device_state_updater_tests", str(PACKAGE / "install" / "inkypi-update"))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


@pytest.fixture
def updater(tmp_path, monkeypatch):
    module = load_updater()
    layout = ReleaseLayout(tmp_path / "opt", tmp_path / "state")
    layout.ensure()
    layout.history_dir.mkdir(exist_ok=True)
    root = layout.release_path(RELEASE)
    (root / "install" / "lib").mkdir(parents=True)
    (root / ".release-id").write_text(RELEASE)
    installed = tmp_path / "inkypi-update"
    installed.write_bytes(b"trusted updater")
    shutil.copyfile(installed, root / "install" / "inkypi-update")
    (root / "install" / "lib" / "device_state_export.py").write_text("# trusted helper\n")
    try:
        layout.current_link.symlink_to(root, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            pytest.skip("directory symlinks unavailable")
        import _winapi
        _winapi.CreateJunction(str(root), str(layout.current_link))
    (layout.history_dir / "committed.json").write_text(json.dumps({"release_id": RELEASE, "phase": "committed"}))
    monkeypatch.setattr(module, "ReleaseLayout", lambda *args: layout)
    monkeypatch.setattr(module, "INSTALLED_UPDATER", installed)
    monkeypatch.setattr(module, "__file__", str(installed))
    monkeypatch.setattr(module.os, "geteuid", lambda: 0, raising=False)
    return module, layout, root


def test_updater_runs_the_fixed_helper_under_the_lock_without_capturing_secrets(updater, monkeypatch, capsys):
    module, layout, root = updater
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert layout.lock_path.is_file()
        assert "stdout" not in kwargs and "stderr" not in kwargs and "capture_output" not in kwargs
        assert kwargs["stdin"] is subprocess.DEVNULL and kwargs["timeout"] > 0
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.main(["--export-device-state"]) == 0
    assert calls == [[str(root / "venv_inkypi" / "bin" / "python"), "-I", "-B",
                      str(root / "install" / "lib" / "device_state_export.py")]]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("case", ["journal", "identity", "updater", "helper", "history"])
def test_unverified_release_cannot_export(updater, monkeypatch, capsys, case):
    module, layout, root = updater
    monkeypatch.setattr(module.subprocess, "run", lambda *args, **kwargs: pytest.fail("export helper invoked"))
    if case == "journal":
        layout.journal_path.write_text("{}")
    elif case == "identity":
        (root / ".release-id").write_text("another")
    elif case == "updater":
        module.INSTALLED_UPDATER.write_bytes(b"old updater")
    elif case == "helper":
        (root / "install" / "lib" / "device_state_export.py").unlink()
    else:
        (layout.history_dir / "committed.json").unlink()
    assert module.main(["--export-device-state"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and json.loads(captured.err)["status"] == "refused"


@pytest.mark.parametrize("arguments", [["--export-device-state", "/etc/shadow"],
                                       ["--export-device-state", "--install-root", "/tmp"],
                                       ["--config", "x", "--export-device-state"]])
def test_export_verb_accepts_no_other_argument(updater, monkeypatch, arguments):
    module, _layout, _root = updater
    monkeypatch.setattr(module, "run_export_device_state", lambda: pytest.fail("export started"))
    with pytest.raises(SystemExit):
        module.main(arguments)


@pytest.mark.skipif(os.name == "nt", reason="the root check applies on the device only")
def test_export_verb_requires_root(updater, monkeypatch):
    module, _layout, _root = updater
    monkeypatch.setattr(module.os, "geteuid", lambda: 1000)
    with pytest.raises(SystemExit):
        module.main(["--export-device-state"])
