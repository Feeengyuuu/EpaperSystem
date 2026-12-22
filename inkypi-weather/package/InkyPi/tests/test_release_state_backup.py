"""PC side of device-backup: fake SSH and temporary repositories only, no device access."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tools" / "release"))
sys.path.insert(0, str(ROOT / "inkypi-weather/package/InkyPi/install/lib"))

import device_state_export  # noqa: E402
import epaper_release  # noqa: E402
import release_state_backup as state  # noqa: E402
from release_task import ReleaseError  # noqa: E402

SECRET = b"API_KEY=very-secret-value\n" * 20
CONFIG = json.dumps({"playlist_config": {"playlists": [1]}, "pad": "x" * 400}).encode()
FILES = {state.CONFIG_FILE: CONFIG, state.ENV_FILE: SECRET, "var/lib/inkypi/data/runtime_state.json": b"{}",
         "etc/NetworkManager/system-connections/Home.nmconnection": b"psk=wifi-secret"}
NOW = datetime(2026, 12, 21, 20, 0, 0, tzinfo=timezone.utc)
PASSPHRASE = "correct horse battery"


class FakeDpapi:
    """Reversible stand-in for the key wrap; the real DPAPI has its own Windows test."""

    available = True

    def protect(self, data):
        return b"wrapped:" + data[::-1]

    def unprotect(self, data):
        if not data.startswith(b"wrapped:"):
            raise ReleaseError("Windows DPAPI refused")
        return data[8:][::-1]


class NoDpapi:
    available = False


def make_tar(files, *, index=None, extra=(), with_index=True):
    stream = io.BytesIO()
    document = index or {"schema_version": 1, "created_at": NOW.isoformat(), "skipped": [], "excluded": {}, "files": [
        {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()} for name, data in files.items()]}
    with tarfile.open(fileobj=stream, mode="w|", format=tarfile.PAX_FORMAT) as archive:
        folder = tarfile.TarInfo("var/lib/inkypi/data")
        folder.type, folder.mode = tarfile.DIRTYPE, 0o750
        archive.addfile(folder)
        members = [*files.items(), *extra]
        if with_index:
            members.append((state.INDEX_NAME, json.dumps(document).encode()))
        for name, data in members:
            if isinstance(data, tarfile.TarInfo):
                archive.addfile(data)
                continue
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    return stream.getvalue()


class FakeDevice:
    def __init__(self, payload, *, capabilities=("delta_v1", state.CAPABILITY), returncode=0, stderr=b""):
        self.payload, self.capabilities = payload, capabilities
        self.returncode, self.stderr, self.commands = returncode, stderr, []

    def run(self, command, *, timeout):
        self.commands.append(command)
        if command == state.CAPABILITIES_COMMAND:
            answer = json.dumps({"capabilities": list(self.capabilities)}).encode()
            return SimpleNamespace(returncode=0, stdout=answer, stderr=b"")
        assert command == "sudo -n /usr/local/sbin/inkypi-update --export-device-state"
        return SimpleNamespace(returncode=self.returncode, stdout=self.payload, stderr=self.stderr)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    return root


def save(repo, files=FILES, *, at=NOW, payload=None, **options):
    device = FakeDevice(make_tar(files) if payload is None else payload)
    options.setdefault("dpapi", FakeDpapi())
    return state.backup(repo, lambda: device, clock=lambda: at, **options)


def store(repo):
    return repo / ".backups" / "device-state"


def names(repo):
    return sorted(item.name for item in store(repo).iterdir()) if store(repo).is_dir() else []


def test_backup_keeps_one_verified_encrypted_generation(repo):
    first = save(repo)
    assert names(repo) == ["device-state-20261221T200000Z.enc", "manifest.json"]
    second = save(repo, {**FILES, "var/lib/inkypi/data/new.json": b"{}"}, at=NOW + timedelta(days=1))

    assert names(repo) == ["device-state-20261222T200000Z.enc", "manifest.json"]
    assert second["replaced"] == Path(first["archive"]).name and second["file_count"] == 5
    for item in store(repo).iterdir():
        content = item.read_bytes()
        assert b"secret-value" not in content and b"wifi-secret" not in content
    manifest = json.loads((store(repo) / "manifest.json").read_text(encoding="utf-8"))
    assert {tuple(sorted(item)) for item in manifest["files"]} == {("path", "sha256", "size")}
    assert "secret-value" not in json.dumps(second)
    result = state.verify(repo, dpapi=FakeDpapi())
    assert result["status"] == "verified" and result["file_count"] == 5


@pytest.mark.parametrize("payload, reason", [
    (make_tar(FILES)[:3000], "complete tar|truncated"),
    (make_tar(FILES, with_index=False), "index is missing"),
    (make_tar({**FILES, state.CONFIG_FILE: b"{}"}), "no playlists"),
    (make_tar({**FILES, state.CONFIG_FILE: b"nope"}), "not JSON"),
    (make_tar({**FILES, state.ENV_FILE: b"\n"}), "no content for etc/inkypi/inkypi.env"),
    (make_tar({name: data for name, data in FILES.items() if name != state.ENV_FILE}), "no content"),
    (make_tar(FILES, extra=[("unlisted", b"x")]), "do not match their index"),
    (make_tar(FILES, extra=[("../escape", b"x")]), "unsafe member"),
    (make_tar(FILES, extra=[(state.ENV_FILE, SECRET)]), "duplicate"),
    (b"", "unexpected size"),
], ids=["truncated", "no-index", "no-playlists", "not-json", "empty-env", "no-env", "unlisted", "escape", "duplicate", "empty"])
def test_a_bad_export_never_replaces_the_old_backup(repo, payload, reason):
    save(repo)
    before = {item.name: item.read_bytes() for item in store(repo).iterdir()}
    with pytest.raises(ReleaseError, match=reason):
        save(repo, payload=payload, at=NOW + timedelta(days=1))
    assert {item.name: item.read_bytes() for item in store(repo).iterdir()} == before


def test_links_in_the_archive_are_refused():
    link = tarfile.TarInfo("etc/link")
    link.type, link.linkname = tarfile.SYMTYPE, "/etc/shadow"
    with pytest.raises(ReleaseError, match="unsafe member"):
        state.read_state(make_tar(FILES, extra=[("etc/link", link)]))


def test_failed_verification_keeps_the_old_backup_and_removes_staging(repo, monkeypatch):
    save(repo)
    before = names(repo)
    monkeypatch.setattr(state, "decrypt", lambda *args, **kwargs: b"different")
    with pytest.raises(ReleaseError, match="old backup retained"):
        save(repo, at=NOW + timedelta(days=1))
    assert names(repo) == before


def test_interrupted_runs_leave_a_readable_generation_and_are_cleaned_up(repo, monkeypatch):
    save(repo)
    real_replace = os.replace

    def interrupted(source, target):
        raise KeyboardInterrupt

    monkeypatch.setattr(state.os, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        save(repo, at=NOW + timedelta(days=1))
    monkeypatch.setattr(state.os, "replace", real_replace)
    assert names(repo) == ["device-state-20261221T200000Z.enc", "device-state-20261222T200000Z.enc", "manifest.json"]
    assert state.verify(repo, dpapi=FakeDpapi())["archive"].endswith("20261221T200000Z.enc")
    (store(repo) / (".staging-" + "a" * 32)).write_bytes(b"partial")

    save(repo, at=NOW + timedelta(days=2))
    assert names(repo) == ["device-state-20261223T200000Z.enc", "manifest.json"]


def test_first_archive_without_a_manifest_still_opens(repo):
    save(repo)
    (store(repo) / "manifest.json").unlink()
    assert state.verify(repo, dpapi=FakeDpapi())["file_count"] == len(FILES)


def test_unknown_entries_stop_the_command_before_the_device_is_contacted(repo):
    store(repo).mkdir(parents=True)
    (store(repo) / "notes.txt").write_text("mine")
    with pytest.raises(ReleaseError, match="Unexpected entry"):
        state.backup(repo, lambda: pytest.fail("contacted a device"), dpapi=FakeDpapi())


@pytest.mark.parametrize("smaller", [
    {**FILES, state.ENV_FILE: b"API_KEY=\n"},
    {**FILES, state.CONFIG_FILE: b'{"playlist_config":{"playlists":[1]}}'},
])
def test_a_reinstalled_device_does_not_replace_the_good_backup(repo, smaller):
    save(repo)
    with pytest.raises(ReleaseError, match="--accept-smaller"):
        save(repo, smaller, at=NOW + timedelta(days=1))
    assert names(repo)[0] == "device-state-20261221T200000Z.enc"
    save(repo, smaller, at=NOW + timedelta(days=1), accept_smaller=True)
    assert names(repo) == ["device-state-20261222T200000Z.enc", "manifest.json"]


def test_device_must_advertise_the_export_and_errors_do_not_quote_its_output(repo):
    old = FakeDevice(b"", capabilities=("delta_v1",))
    with pytest.raises(ReleaseError, match="deploy a release"):
        state.backup(repo, lambda: old, dpapi=FakeDpapi())
    assert old.commands == [state.CAPABILITIES_COMMAND]
    noisy = FakeDevice(b"partial secret", returncode=2, stderr=b"sudo: very-secret-value")
    with pytest.raises(ReleaseError) as refused:
        state.backup(repo, lambda: noisy, dpapi=FakeDpapi())
    assert "secret" not in str(refused.value) and "exit 2" in str(refused.value)
    reasoned = FakeDevice(b"", returncode=1, stderr=b'{"status":"refused","reason":"update running"}')
    with pytest.raises(ReleaseError, match="update running"):
        state.backup(repo, lambda: reasoned, dpapi=FakeDpapi())
    assert names(repo) == []


def test_a_timeout_is_a_refusal(repo):
    class Stalled(FakeDevice):
        def run(self, command, *, timeout):
            if command == state.EXPORT_COMMAND:
                raise subprocess.TimeoutExpired(command, timeout)
            return super().run(command, timeout=timeout)

    with pytest.raises(ReleaseError, match="timed out"):
        state.backup(repo, lambda: Stalled(b""), dpapi=FakeDpapi())


# --- encryption --------------------------------------------------------------------------------------------------


def test_either_key_opens_the_archive_and_the_passphrase_survives_the_windows_profile():
    blob = state.encrypt(b"payload", passphrase=PASSPHRASE, dpapi=FakeDpapi())
    assert state.key_types(blob) == ["dpapi-user", "scrypt-aes256gcm"]
    assert state.decrypt(blob, dpapi=FakeDpapi()) == b"payload"
    assert state.decrypt(blob, passphrase=PASSPHRASE, dpapi=NoDpapi()) == b"payload"
    with pytest.raises(ReleaseError, match="Wrong passphrase"):
        state.decrypt(blob, passphrase=PASSPHRASE + "x", dpapi=NoDpapi())
    with pytest.raises(ReleaseError, match="needs --passphrase"):
        state.decrypt(blob, dpapi=NoDpapi())
    dpapi_only = state.encrypt(b"payload", dpapi=FakeDpapi())
    with pytest.raises(ReleaseError, match="without a passphrase"):
        state.decrypt(dpapi_only, passphrase=PASSPHRASE, dpapi=NoDpapi())
    with pytest.raises(ReleaseError, match="needs --passphrase"):
        state.encrypt(b"payload", dpapi=NoDpapi())


def test_every_region_of_the_archive_is_authenticated():
    blob = state.encrypt(b"payload" * 10, dpapi=FakeDpapi())
    header_end = blob.index(b"}]") + 2
    for position in (0, len(state.MAGIC) + 1, header_end, len(blob) - 1):
        damaged = bytearray(blob)
        damaged[position] ^= 1
        with pytest.raises(ReleaseError):
            state.decrypt(bytes(damaged), dpapi=FakeDpapi())
    for length in (0, 10, len(state.MAGIC) + 4, len(blob) - 1):
        with pytest.raises(ReleaseError):
            state.decrypt(blob[:length], dpapi=FakeDpapi())


def test_two_archives_of_the_same_content_share_no_key_or_nonce():
    blobs = [state.encrypt(b"same", dpapi=FakeDpapi()) for _ in range(2)]
    headers = [state._split(blob)[1] for blob in blobs]
    assert headers[0]["nonce"] != headers[1]["nonce"] and headers[0]["keys"] != headers[1]["keys"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_real_dpapi_round_trip_and_tampering():
    blob = state.encrypt(b"payload")
    assert state.decrypt(blob) == b"payload"
    wrapped = bytearray(base64.b64decode(state._split(blob)[1]["keys"][0]["key"]))
    wrapped[-1] ^= 1
    with pytest.raises(ReleaseError, match="DPAPI refused"):
        state.Dpapi().unprotect(bytes(wrapped))


def test_passphrase_prompt_enforces_length_and_confirmation(monkeypatch):
    def answers(*values):
        remaining = iter(values)
        monkeypatch.setattr(state.getpass, "getpass", lambda prompt: next(remaining))

    answers(PASSPHRASE, PASSPHRASE)
    assert state.ask_passphrase(confirm=True) == PASSPHRASE
    answers("short", "short")
    with pytest.raises(ReleaseError, match="at least 12"):
        state.ask_passphrase(confirm=True)
    answers(PASSPHRASE, PASSPHRASE + "x")
    with pytest.raises(ReleaseError, match="differ"):
        state.ask_passphrase(confirm=True)


def test_dropping_the_passphrase_is_reported(repo):
    save(repo, passphrase=PASSPHRASE)
    assert save(repo, at=NOW + timedelta(days=1))["passphrase_dropped"] is True


# --- verify, extract and the command line ------------------------------------------------------------------------


def test_verify_detects_a_damaged_archive_or_manifest(repo):
    archive = Path(save(repo)["archive"])
    blob = archive.read_bytes()
    archive.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
    with pytest.raises(ReleaseError, match="does not match its manifest"):
        state.verify(repo, dpapi=FakeDpapi())
    archive.write_bytes(blob)
    manifest = store(repo) / "manifest.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    document["files"].pop()
    manifest.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ReleaseError, match="manifest does not match"):
        state.verify(repo, dpapi=FakeDpapi())


def test_extract_writes_the_exact_tar_and_readable_copies(repo):
    unsafe = {**FILES, "var/lib/inkypi/data/a:b.json": b"1", "var/lib/inkypi/data/X.json": b"2",
              "var/lib/inkypi/data/x.json": b"3"}
    payload = make_tar(unsafe)
    save(repo, payload=payload)
    result = state.extract(repo, Path(".retained-work/restore"), dpapi=FakeDpapi())
    target = repo / ".retained-work" / "restore"
    assert (target / "device-state.tar").read_bytes() == payload
    assert (target / "files" / state.ENV_FILE).read_bytes() == SECRET
    assert result["only_in_tar"] == ["var/lib/inkypi/data/a:b.json", "var/lib/inkypi/data/x.json"]
    with pytest.raises(ReleaseError, match="empty folder"):
        state.extract(repo, Path(".retained-work/restore"), dpapi=FakeDpapi())


@pytest.mark.parametrize("value", [".retained-work", "outputs/x", ".retained-work/../outputs", ".backups/device-state/x"])
def test_extract_refuses_other_folders(repo, value):
    save(repo)
    with pytest.raises(ReleaseError, match="inside .retained-work"):
        state.extract(repo, Path(value), dpapi=FakeDpapi())


def test_cli_needs_no_task_folder_and_verify_contacts_no_device(repo, monkeypatch, capsys):
    save(repo, passphrase=PASSPHRASE)
    monkeypatch.setattr("release_device.Device.connect", lambda *args: pytest.fail("contacted a device"))
    monkeypatch.setattr(state, "Dpapi", NoDpapi)
    monkeypatch.setattr(state.getpass, "getpass", lambda prompt: PASSPHRASE)
    assert epaper_release.main(["device-backup", "--verify", "--passphrase"], repo) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"
    assert epaper_release.main(["device-backup", "--verify"], repo) == 2
    assert "--passphrase" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        epaper_release.build_parser().parse_args(["device-backup", "--verify", "--extract", "x"])


def test_cli_backup_uses_the_pinned_device(repo, monkeypatch, capsys):
    monkeypatch.setattr("release_device.Device.connect", lambda *args: FakeDevice(make_tar(FILES)))
    monkeypatch.setattr(state, "Dpapi", FakeDpapi)
    assert epaper_release.main(["device-backup"], repo) == 0
    printed = capsys.readouterr().out
    assert json.loads(printed)["status"] == "saved_verified" and "very-secret" not in printed


def test_both_sides_agree_on_the_index_and_required_files():
    assert state.INDEX_NAME == device_state_export.INDEX_NAME
    assert set(state.REQUIRED_FILES) == {item.path[1:] for item in device_state_export.SOURCES if item.required}
    assert state.MAX_STREAM_BYTES > device_state_export.MAX_TOTAL_BYTES


def test_backup_and_extract_folders_are_git_ignored():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/.backups/" in ignored and "/.retained-work/" in ignored
