"""Keep one encrypted copy of the device's irreplaceable state in ``.backups/device-state``.

This is separate from ``.backups/previous``, which holds the previous release's
source code. The device streams a tar of a fixed allow-list through its updater
(install/lib/device_state_export.py); the plain content exists only in this
process's memory. On disk there is exactly one AES-256-GCM archive plus a small
manifest with names, sizes and hashes.

The random archive key is stored inside the archive, wrapped by Windows DPAPI for
the current user and, with ``--passphrase``, a second time by a scrypt-derived
key. Either one opens the archive. A DPAPI-only archive cannot be opened after
this Windows profile is lost.
"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import getpass
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import unicodedata
import uuid

from release_build import file_sha256
from release_delta import CAPABILITIES_COMMAND, parse_capabilities
from release_task import ReleaseError, is_reparse_point, is_within, require, same_path

STATE_BACKUP_DIR = ".backups/device-state"
EXTRACT_ROOT = ".retained-work"
RETENTION = "exactly one encrypted device-state archive plus this manifest"
CAPABILITY = "device_state_export_v1"
EXPORT_COMMAND = "sudo -n /usr/local/sbin/inkypi-update --export-device-state"
EXPORT_TIMEOUT_SECONDS = 1200
INDEX_NAME = "DEVICE-STATE-INDEX.json"
CONFIG_FILE = "var/lib/inkypi/config/device.json"
ENV_FILE = "etc/inkypi/inkypi.env"
REQUIRED_FILES = (CONFIG_FILE, ENV_FILE)
MAX_STREAM_BYTES = 160 * 1024 * 1024  # the device bounds its content at 128 MiB

MANIFEST = "manifest.json"
ARCHIVE_NAME = re.compile(r"device-state-\d{8}T\d{6}Z\.enc")
STAGING_NAME = re.compile(r"\.staging-[0-9a-f]{32}")
MAGIC = b"INKYPI-DEVICE-STATE-1\n"
MAX_HEADER_BYTES = 64 * 1024
KEY_BYTES, NONCE_BYTES, SALT_BYTES = 32, 12, 16
SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1}
MIN_PASSPHRASE_LENGTH = 12
WINDOWS_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?")
MAX_EXTRACTED_PATH = 250


# --- encryption --------------------------------------------------------------------------------------------------


def _aesgcm(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as error:
        raise ReleaseError("device-backup needs the locked 'cryptography' package in this Python "
                           "environment") from error
    return AESGCM(key)


def _open_sealed(key: bytes, nonce: bytes, data: bytes, associated: bytes, message: str) -> bytes:
    from cryptography.exceptions import InvalidTag

    try:
        return _aesgcm(key).decrypt(nonce, data, associated)
    except (InvalidTag, ValueError) as error:
        raise ReleaseError(message) from error


class Dpapi:
    """Windows Data Protection API for the current user; the profile's credentials hold the key."""

    available = sys.platform == "win32"

    @staticmethod
    def _call(function_name: str, data: bytes) -> bytes:
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        function = getattr(crypt32, function_name)
        function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                             ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        function.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        buffer = ctypes.create_string_buffer(data, len(data))
        source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
        result = Blob()
        ui_forbidden = 0x1
        if not function(ctypes.byref(source), None, None, None, None, ui_forbidden, ctypes.byref(result)):
            raise ReleaseError(f"Windows DPAPI refused ({function_name}, error {ctypes.get_last_error()}); "
                               "the archive opens only for the Windows user that made it")
        try:
            return ctypes.string_at(result.data, result.size)
        finally:
            kernel32.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))

    def protect(self, data: bytes) -> bytes:
        return self._call("CryptProtectData", data)

    def unprotect(self, data: bytes) -> bytes:
        return self._call("CryptUnprotectData", data)


def _passphrase_key(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(unicodedata.normalize("NFC", passphrase).encode("utf-8"), salt=salt, dklen=KEY_BYTES,
                          maxmem=256 * 1024 * 1024, **SCRYPT)


def ask_passphrase(confirm: bool) -> str:
    """Read the passphrase from the terminal only: an argument or variable would leave traces."""
    passphrase = getpass.getpass("Device-state passphrase: ")
    if confirm:
        require(len(passphrase) >= MIN_PASSPHRASE_LENGTH,
                f"The passphrase needs at least {MIN_PASSPHRASE_LENGTH} characters")
        require(getpass.getpass("Repeat the passphrase: ") == passphrase, "The two passphrases differ")
    return passphrase


def encrypt(payload: bytes, *, passphrase: str | None = None, dpapi=None) -> bytes:
    dpapi = Dpapi() if dpapi is None else dpapi
    require(dpapi.available or passphrase, "Without Windows DPAPI, device-backup needs --passphrase")
    key = os.urandom(KEY_BYTES)
    wraps = []
    if dpapi.available:
        wraps.append({"type": "dpapi-user", "key": base64.b64encode(dpapi.protect(key)).decode()})
    if passphrase:
        salt, nonce = os.urandom(SALT_BYTES), os.urandom(NONCE_BYTES)
        sealed = _aesgcm(_passphrase_key(passphrase, salt)).encrypt(nonce, key, MAGIC)
        wraps.append({"type": "scrypt-aes256gcm", **SCRYPT, "salt": base64.b64encode(salt).decode(),
                      "nonce": base64.b64encode(nonce).decode(), "key": base64.b64encode(sealed).decode()})
    nonce = os.urandom(NONCE_BYTES)
    header = json.dumps({"cipher": "aes256gcm", "nonce": base64.b64encode(nonce).decode(), "keys": wraps},
                        sort_keys=True, separators=(",", ":")).encode()
    prefix = MAGIC + len(header).to_bytes(4, "big") + header
    # The whole prefix is authenticated, so an edited header cannot pass.
    return prefix + _aesgcm(key).encrypt(nonce, payload, prefix)


def _split(blob: bytes) -> tuple[bytes, dict, bytes]:
    start = len(MAGIC) + 4
    require(blob.startswith(MAGIC) and len(blob) > start, "Not a device-state archive")
    size = int.from_bytes(blob[len(MAGIC):start], "big")
    require(0 < size <= MAX_HEADER_BYTES and len(blob) > start + size, "Device-state archive header is damaged")
    try:
        header = json.loads(blob[start:start + size])
        require(header["cipher"] == "aes256gcm" and isinstance(header["keys"], list), "Unsupported archive cipher")
    except (ValueError, KeyError, TypeError) as error:
        raise ReleaseError("Device-state archive header is damaged") from error
    return blob[:start + size], header, blob[start + size:]


def key_types(blob: bytes) -> list[str]:
    return [str(wrap.get("type")) for wrap in _split(blob)[1]["keys"]]


def decrypt(blob: bytes, *, passphrase: str | None = None, dpapi=None) -> bytes:
    """Open with the passphrase when one is given, otherwise with this Windows user's DPAPI."""
    dpapi = Dpapi() if dpapi is None else dpapi
    prefix, header, sealed = _split(blob)
    wanted = "scrypt-aes256gcm" if passphrase else "dpapi-user"
    try:
        wrap = next((item for item in header["keys"] if item["type"] == wanted), None)
        require(wrap, "This archive was made without a passphrase" if passphrase
                else "This archive opens only with --passphrase")
        if passphrase:
            require({name: wrap.get(name) for name in SCRYPT} == SCRYPT, "Unsupported passphrase parameters")
            key = _open_sealed(_passphrase_key(passphrase, base64.b64decode(wrap["salt"])),
                               base64.b64decode(wrap["nonce"]), base64.b64decode(wrap["key"]), MAGIC,
                               "Wrong passphrase, or the archive is damaged")
        else:
            require(dpapi.available, "This archive needs --passphrase outside its Windows user")
            key = dpapi.unprotect(base64.b64decode(wrap["key"]))
        nonce = base64.b64decode(header["nonce"])
    except (ValueError, KeyError, TypeError) as error:
        raise ReleaseError("Device-state archive header is damaged") from error
    return _open_sealed(key, nonce, sealed, prefix, "Device-state archive failed authentication")


# --- content -----------------------------------------------------------------------------------------------------


def _safe_member(name: str) -> bool:
    parts = name.split("/")
    return bool(name) and "\0" not in name and all(part not in ("", ".", "..") for part in parts)


def read_state(payload: bytes) -> tuple[dict, dict[str, bytes]]:
    """Check the device's tar against its own index; return the index and every file's bytes."""
    contents: dict[str, bytes] = {}
    names: list[str] = []
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
            for member in archive:
                require(_safe_member(member.name) and (member.isreg() or member.isdir()),
                        "Device-state archive has an unsafe member")
                names.append(member.name)
                if member.isreg():
                    contents[member.name] = archive.extractfile(member).read()
    except (tarfile.TarError, EOFError, OSError) as error:
        raise ReleaseError("Device-state archive is not a complete tar") from error
    require(names and names[-1] == INDEX_NAME, "Device-state archive is truncated: its index is missing")
    require(len(set(names)) == len(names), "Device-state archive has duplicate members")
    try:
        index = json.loads(contents.pop(INDEX_NAME))
        listed = {item["path"]: (item["size"], item["sha256"]) for item in index["files"]}
        skipped = index["skipped"]
    except (ValueError, KeyError, TypeError) as error:
        raise ReleaseError("Device-state index is damaged") from error
    require(index.get("schema_version") == 1 and isinstance(skipped, list), "Unsupported device-state index")
    require(listed == {name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in contents.items()},
            "Device-state files do not match their index")
    for name in REQUIRED_FILES:
        require(contents.get(name, b"").strip(), f"Device-state archive has no content for {name}")
    try:
        config = json.loads(contents[CONFIG_FILE])
    except ValueError as error:
        raise ReleaseError("The device configuration in the archive is not JSON") from error
    require(isinstance(config, dict) and config.get("playlist_config"),
            "The device configuration in the archive has no playlists")
    return index, contents


def _file_list(index: dict) -> list[dict]:
    return sorted(({"path": item["path"], "size": item["size"], "sha256": item["sha256"]}
                   for item in index["files"]), key=lambda item: item["path"])


def refuse_shrunken_state(old: dict, files: list[dict]) -> None:
    """A freshly reinstalled device must not replace the good backup it should be restored from."""
    before = {item["path"]: item["size"] for item in old.get("files", [])}
    after = {item["path"]: item["size"] for item in files}
    shrunk = [name for name in REQUIRED_FILES if after[name] * 2 < before.get(name, 0)]
    if len(after) * 2 < len(before):
        shrunk.append(f"file count {len(before)} -> {len(after)}")
    require(not shrunk, "The device now holds far less than the retained backup (" + ", ".join(shrunk)
            + "); the old backup was kept. Check the device, then repeat with --accept-smaller")


# --- the retained generation -------------------------------------------------------------------------------------


def _store(repo: Path) -> Path:
    store = Path(os.path.abspath(Path(repo) / STATE_BACKUP_DIR))
    for path in (store.parent, store):
        require(not is_reparse_point(path), f"Refusing a backup folder that is a reparse point: {path}")
    return store


def retained(store: Path) -> tuple[Path | None, dict | None, list[Path]]:
    """Return the retained archive, its manifest, and leftovers of an interrupted run."""
    entries = sorted(store.iterdir()) if store.is_dir() else []
    for item in entries:
        require(item.is_file() and not is_reparse_point(item)
                and (item.name == MANIFEST or ARCHIVE_NAME.fullmatch(item.name) or STAGING_NAME.fullmatch(item.name)),
                f"Unexpected entry in {STATE_BACKUP_DIR}: {item.name}")
    archives = [item for item in entries if ARCHIVE_NAME.fullmatch(item.name)]
    manifest, archive = None, None
    if (store / MANIFEST).is_file():
        try:
            manifest = json.loads((store / MANIFEST).read_text(encoding="utf-8"))
            archive = next((item for item in archives if item.name == manifest["archive"]), None)
        except (ValueError, KeyError, TypeError) as error:
            raise ReleaseError("Device-state manifest is damaged") from error
        require(archive, "The archive named by the device-state manifest is missing")
    elif len(archives) == 1:  # interrupted before its first manifest; the archive authenticates itself
        archive = archives[0]
    else:
        require(not archives, "Several device-state archives but no manifest; check them by hand")
    return archive, manifest, [item for item in entries if item != archive and item.name != MANIFEST]


def _write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def fetch(device) -> bytes:
    """Receive the export into memory; the device's error text is never kept."""
    capabilities = parse_capabilities(device.run(CAPABILITIES_COMMAND, timeout=45))
    require(capabilities and CAPABILITY in capabilities,
            "The device's updater cannot export its state yet; deploy a release that contains it first")
    try:
        result = device.run(EXPORT_COMMAND, timeout=EXPORT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise ReleaseError("The device-state export timed out") from error
    if result.returncode:
        try:
            reason = json.loads(result.stderr).get("reason")
        except (ValueError, AttributeError, TypeError):
            reason = None
        raise ReleaseError(f"The device refused the state export (exit {result.returncode})"
                           + (f": {reason}" if isinstance(reason, str) else ""))
    require(0 < len(result.stdout) <= MAX_STREAM_BYTES, "The device-state export has an unexpected size")
    return result.stdout


def backup(repo: Path, connect, *, passphrase: str | None = None, accept_smaller: bool = False, dpapi=None,
           clock=lambda: datetime.now(timezone.utc)) -> dict:
    """Fetch, encrypt and verify a new generation, then replace the retained one."""
    dpapi = Dpapi() if dpapi is None else dpapi
    store = _store(repo)
    old_archive, old_manifest, _leftovers = retained(store)
    encrypt(b"", passphrase=passphrase, dpapi=dpapi)  # fail before contacting the device
    payload = fetch(connect())
    index, _contents = read_state(payload)
    files = _file_list(index)
    if old_manifest is not None and not accept_smaller:
        refuse_shrunken_state(old_manifest, files)
    now = clock()
    target = store / f"device-state-{now:%Y%m%dT%H%M%SZ}.enc"
    store.mkdir(parents=True, exist_ok=True)
    require(not target.exists(), "A device-state archive with this timestamp already exists")
    staged, staged_manifest = (store / (".staging-" + uuid.uuid4().hex) for _ in range(2))
    try:
        _write_new(staged, encrypt(payload, passphrase=passphrase, dpapi=dpapi))
        # Prove every way of opening it from the bytes on disk, before the old generation is touched.
        blob = staged.read_bytes()
        if dpapi.available:
            require(decrypt(blob, dpapi=dpapi) == payload, "Archive verification failed; old backup retained")
        if passphrase:
            require(decrypt(blob, passphrase=passphrase, dpapi=dpapi) == payload,
                    "Passphrase verification failed; old backup retained")
        manifest = {"schema_version": 1, "archive": target.name, "size": len(blob),
                    "sha256": hashlib.sha256(blob).hexdigest(), "created_at_utc": now.isoformat(),
                    "opens_with": key_types(blob), "retention": RETENTION, "files": files}
        _write_new(staged_manifest, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        os.rename(staged, target)
        os.replace(staged_manifest, store / MANIFEST)
    finally:
        for item in (staged, staged_manifest):
            item.unlink(missing_ok=True)
    published, published_manifest, stale = retained(store)
    require(published == target and published_manifest == manifest and file_sha256(target) == manifest["sha256"],
            "Published device-state backup failed verification; the old archive was kept")
    try:
        for item in stale:
            item.unlink()
    except OSError as error:
        raise ReleaseError(f"The new backup {target.name} is in place, but {item.name} could not be deleted") from error
    return {"status": "saved_verified", "archive": str(target), "size": manifest["size"],
            "sha256": manifest["sha256"], "opens_with": manifest["opens_with"], "file_count": len(files),
            "replaced": old_archive.name if old_archive else None,
            "changed_while_reading": [item["path"] for item in index["files"] if item.get("changed_while_reading")],
            "skipped": index["skipped"], "excluded": index.get("excluded"),
            "passphrase_dropped": bool(old_manifest and not passphrase
                                       and "scrypt-aes256gcm" in old_manifest.get("opens_with", []))}


def _open_retained(repo: Path, passphrase: str | None, dpapi) -> tuple[Path, bytes, dict, dict[str, bytes]]:
    archive, manifest, _leftovers = retained(_store(repo))
    require(archive, f"No device-state backup in {STATE_BACKUP_DIR}")
    blob = archive.read_bytes()
    if manifest is not None:
        require(hashlib.sha256(blob).hexdigest() == manifest.get("sha256"),
                "Device-state archive does not match its manifest")
    payload = decrypt(blob, passphrase=passphrase, dpapi=dpapi)
    index, contents = read_state(payload)
    if manifest is not None:
        require(manifest.get("files") == _file_list(index), "Device-state manifest does not match the archive")
    return archive, payload, index, contents


def verify(repo: Path, *, passphrase: str | None = None, dpapi=None) -> dict:
    """Decrypt the retained archive in memory and check every file; writes nothing."""
    archive, _payload, index, contents = _open_retained(repo, passphrase, dpapi)
    return {"status": "verified", "archive": str(archive), "exported_at": index.get("created_at"),
            "file_count": len(contents), "total_bytes": sum(map(len, contents.values()))}


def _extract_target(repo: Path, value: Path) -> Path:
    root = Path(os.path.abspath(Path(repo) / EXTRACT_ROOT))
    target = Path(os.path.abspath(value if value.is_absolute() else Path(repo) / value))
    require(is_within(target, root) and not same_path(target, root),
            f"--extract needs a folder inside {EXTRACT_ROOT}")
    for path in (target, *target.parents):
        require(not is_reparse_point(path), f"Refusing to extract through a reparse point: {path}")
        if same_path(path, root):
            break
    require(not target.exists() or (target.is_dir() and not any(target.iterdir())),
            f"--extract needs an empty folder: {target}")
    return target


def _windows_safe(name: str) -> bool:
    return not any(re.search(r'[<>:"\\|?*\x00-\x1f]', part) or part[-1] in " ." or WINDOWS_RESERVED.fullmatch(part)
                   for part in PurePosixPath(name).parts)


def extract(repo: Path, target: Path, *, passphrase: str | None = None, dpapi=None) -> dict:
    """Write the plain tar (for restoring on the device) and readable copies of its files."""
    target = _extract_target(repo, target)
    archive, payload, _index, contents = _open_retained(repo, passphrase, dpapi)
    target.mkdir(parents=True, exist_ok=True)
    _write_new(target / "device-state.tar", payload)
    only_in_tar, written = [], set()
    for name, data in sorted(contents.items()):
        # The tar always has everything; Windows cannot hold every Linux name beside another.
        path = target / "files" / name
        if not _windows_safe(name) or name.lower() in written or len(str(path)) > MAX_EXTRACTED_PATH:
            only_in_tar.append(name)
            continue
        written.add(name.lower())
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_new(path, data)
    return {"status": "extracted", "archive": str(archive), "folder": str(target), "file_count": len(contents),
            "only_in_tar": only_in_tar,
            "warning": "this folder holds plain API keys and Wi-Fi credentials; delete it after the restore"}


def run(args, repo: Path, connect) -> dict:
    passphrase = ask_passphrase(confirm=not (args.verify or args.extract)) if args.passphrase else None
    if args.verify:
        return verify(repo, passphrase=passphrase)
    if args.extract:
        return extract(repo, args.extract, passphrase=passphrase)
    return backup(repo, connect, passphrase=passphrase, accept_smaller=args.accept_smaller)
