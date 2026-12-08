from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import hashlib
import json
from pathlib import Path
import sys

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTALL_ROOT = PROJECT_ROOT / "install"
INSTALL_LIB = INSTALL_ROOT / "lib"
sys.path.insert(0, str(INSTALL_LIB))

from host_migration import (  # noqa: E402
    HostMigrationError,
    TrustedCmaCanary,
    TrustedGpuMemoryCanary,
    cma_trial_config,
)
import host_migration as host_migration_module  # noqa: E402
from release_state import ReleaseLayout  # noqa: E402


CONFIG = (
    b"# For more options see the firmware documentation\n"
    b"dtparam=spi=on\n"
    b"dtoverlay=spi0-2cs\n"
    b"# dtoverlay=vc4-kms-v3d,cma-128\n"
    b"dtoverlay=vc4-kms-v3d\n"
    b"max_framebuffers=2\n"
    b"[cm5]\n"
    b"dtoverlay=dwc2,dr_mode=host\n"
    b"[all]\n"
    b"gpu_mem=32\n"
)
TRIAL_CONFIG = CONFIG.replace(
    b"\ndtoverlay=vc4-kms-v3d\n", b"\ndtoverlay=vc4-kms-v3d,cma-64\n"
)
FIRST_BOOT = "11111111-1111-4111-8111-111111111111"
TRIAL_BOOT = "22222222-2222-4222-8222-222222222222"


def _load_updater_module(name="inkypi_update_cma_canary_test_module"):
    loader = SourceFileLoader(name, str(INSTALL_ROOT / "inkypi-update"))
    spec = spec_from_loader(loader.name, loader)
    assert spec is not None
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


class _Host:
    def __init__(self, tmp_path, *, config=CONFIG, cma_kib=262144):
        self.boot_root = tmp_path / "boot" / "firmware"
        self.boot_root.mkdir(parents=True)
        (self.boot_root / "config.txt").write_bytes(config)
        proc = tmp_path / "proc"
        proc.mkdir()
        self.model_path = proc / "model"
        self.model_path.write_bytes(b"Raspberry Pi Zero 2 W Rev 1.0\x00")
        self.boot_id_path = proc / "boot_id"
        self.tryboot_flag_path = proc / "tryboot"
        self.meminfo_path = proc / "meminfo"
        self.state_root = tmp_path / "state"
        self.calls = []
        self.boot(FIRST_BOOT, cma_kib=cma_kib)

    def boot(self, boot_id, *, tryboot=False, cma_kib=262144):
        self.boot_id_path.write_text(boot_id + "\n", encoding="ascii")
        self.tryboot_flag_path.write_bytes((1 if tryboot else 0).to_bytes(4, "big"))
        self.meminfo_path.write_bytes(
            b"MemTotal:         458780 kB\nCmaTotal:  %10d kB\nCmaFree:  1 kB\n" % cma_kib
        )

    def canary(self, cls=TrustedCmaCanary, **extra):
        kwargs = dict(
            state_root=self.state_root,
            boot_root=self.boot_root,
            board_model_path=self.model_path,
            boot_id_path=self.boot_id_path,
            tryboot_flag_path=self.tryboot_flag_path,
            identity={"release_id": "release-1", "updater_sha256": "a" * 64},
            mount_validator=lambda path: Path(path) == self.boot_root,
            runner=lambda command, **kwargs: self.calls.append(tuple(command)),
        )
        if cls is TrustedCmaCanary:
            kwargs["meminfo_path"] = self.meminfo_path
        kwargs.update(extra)
        return cls(**kwargs)

    @property
    def config(self):
        return (self.boot_root / "config.txt").read_bytes()

    @property
    def tryboot(self):
        return self.boot_root / "tryboot.txt"

    @property
    def state_path(self):
        return self.state_root / "cma-canary-v1.json"

    def state(self):
        return json.loads(self.state_path.read_text(encoding="ascii"))


def test_trial_config_changes_only_the_one_plain_overlay_line():
    assert cma_trial_config(CONFIG) == TRIAL_CONFIG
    crlf = CONFIG.replace(b"\n", b"\r\n")
    assert cma_trial_config(crlf) == TRIAL_CONFIG.replace(b"\n", b"\r\n")


@pytest.mark.parametrize(
    "config",
    [
        CONFIG.replace(b"dtoverlay=vc4-kms-v3d\nmax", b"max"),
        CONFIG + b"dtoverlay=vc4-kms-v3d\n",
        CONFIG.replace(b"\ndtoverlay=vc4-kms-v3d\n", b"\ndtoverlay=vc4-kms-v3d,cma-128\n"),
        CONFIG.replace(b"\ndtoverlay=vc4-kms-v3d\n", b"\ndtoverlay=vc4-fkms-v3d\n"),
        CONFIG.replace(b"\ndtoverlay=vc4-kms-v3d\n", b"\n[pi02]\ndtoverlay=vc4-kms-v3d\n"),
        CONFIG + b"dtparam=cma-96\n",
        CONFIG + b"include extra.txt\n",
        CONFIG + b"#" * (12 * 1024),
    ],
)
def test_trial_config_refuses_anything_but_one_unconditional_plain_line(config):
    with pytest.raises(HostMigrationError):
        cma_trial_config(config)


def test_start_writes_owned_trial_config_and_requests_one_tryboot(tmp_path):
    host = _Host(tmp_path)

    result = host.canary().start()

    config_sha256 = hashlib.sha256(CONFIG).hexdigest()
    header = (
        "# Managed by InkyPi cma_64_tryboot_v1\n"
        "# release_id=release-1\n"
        f"# updater_sha256={'a' * 64}\n"
        f"# config_sha256={config_sha256}\n"
    ).encode("ascii")
    assert host.tryboot.read_bytes() == header + TRIAL_CONFIG
    assert host.config == CONFIG
    assert host.state() == {
        "schema_version": 1,
        "canary": "cma_64_tryboot_v1",
        "phase": "armed",
        "release_id": "release-1",
        "updater_sha256": "a" * 64,
        "config_sha256": config_sha256,
        "tryboot_sha256": hashlib.sha256(header + TRIAL_CONFIG).hexdigest(),
        "committed_config_sha256": hashlib.sha256(TRIAL_CONFIG).hexdigest(),
        "start_boot_id": FIRST_BOOT,
        "phase_boot_id": FIRST_BOOT,
    }
    assert host.calls == [("/usr/sbin/reboot", "0 tryboot")]
    assert result == {"canary": "cma_64_tryboot_v1", "status": "reboot_requested"}


def test_start_refuses_an_unsuitable_config_before_writing_anything(tmp_path):
    host = _Host(tmp_path, config=CONFIG + b"dtparam=cma-96\n")

    with pytest.raises(HostMigrationError, match="already sets a CMA size"):
        host.canary().start()

    assert not host.tryboot.exists()
    assert not host.state_path.exists()
    assert host.calls == []


def test_status_follows_the_trial_and_its_automatic_fallback(tmp_path):
    host = _Host(tmp_path)
    canary = host.canary()
    canary.start()
    assert canary.status()["status"] == "armed"

    host.boot(TRIAL_BOOT, tryboot=True, cma_kib=65536)
    assert canary.status()["status"] == "testing"

    host.boot("33333333-3333-4333-8333-333333333333", tryboot=False)
    assert canary.status()["status"] == "auto_rolled_back"


def test_commit_needs_the_running_trial_boot_with_the_smaller_reservation(tmp_path):
    host = _Host(tmp_path)
    canary = host.canary()
    with pytest.raises(HostMigrationError):
        canary.commit()
    canary.start()

    with pytest.raises(HostMigrationError, match="running trial boot"):
        canary.commit()

    host.boot(TRIAL_BOOT, tryboot=False, cma_kib=65536)
    with pytest.raises(HostMigrationError, match="running trial boot"):
        canary.commit()

    host.boot(TRIAL_BOOT, tryboot=True, cma_kib=262144)
    with pytest.raises(HostMigrationError, match="64 MiB CMA"):
        canary.commit()

    assert host.config == CONFIG
    assert host.state()["phase"] == "armed"
    assert host.tryboot.exists()


def test_commit_writes_the_trial_config_and_releases_the_canary(tmp_path):
    host = _Host(tmp_path)
    canary = host.canary()
    canary.start()
    host.boot(TRIAL_BOOT, tryboot=True, cma_kib=65536)

    result = canary.commit()

    assert result == {"canary": "cma_64_tryboot_v1", "status": "committed"}
    assert host.config == TRIAL_CONFIG
    assert not host.tryboot.exists()
    assert not host.state_path.exists()
    assert host.calls == [("/usr/sbin/reboot", "0 tryboot")]
    assert canary.status() == {"canary": "cma_64_tryboot_v1", "status": "inactive"}
    with pytest.raises(HostMigrationError, match="already sets a CMA size|plain KMS overlay"):
        canary.start()


@pytest.mark.parametrize("failing_step", ["config", "unlink", "state"])
def test_commit_resumes_after_an_interruption_at_any_step(tmp_path, monkeypatch, failing_step):
    host = _Host(tmp_path)
    canary = host.canary()
    canary.start()
    host.boot(TRIAL_BOOT, tryboot=True, cma_kib=65536)

    if failing_step == "config":
        real_write = host_migration_module._atomic_write

        def failing_write(path, payload, **kwargs):
            if Path(path).name == "config.txt":
                raise OSError("power loss")
            return real_write(path, payload, **kwargs)

        monkeypatch.setattr(host_migration_module, "_atomic_write", failing_write)
    elif failing_step == "unlink":
        real_unlink = Path.unlink

        def failing_unlink(path, *args, **kwargs):
            if path.name == "tryboot.txt":
                raise OSError("power loss")
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", failing_unlink)
    else:
        monkeypatch.setattr(
            TrustedCmaCanary,
            "_remove_state",
            lambda self: (_ for _ in ()).throw(OSError("power loss")),
        )

    with pytest.raises(OSError):
        canary.commit()
    monkeypatch.undo()

    assert host.state()["phase"] == "committing"
    assert canary.status()["status"] == "commit_in_progress"
    with pytest.raises(HostMigrationError, match="commit is in progress"):
        canary.rollback()
    # A resumed commit no longer depends on which boot it runs in.
    host.boot("33333333-3333-4333-8333-333333333333", tryboot=False, cma_kib=65536)

    assert canary.commit()["status"] == "committed"
    assert host.config == TRIAL_CONFIG
    assert not host.tryboot.exists()
    assert not host.state_path.exists()


def test_rollback_drops_the_trial_and_leaves_the_config_alone(tmp_path):
    host = _Host(tmp_path)
    canary = host.canary()
    canary.start()
    host.boot(TRIAL_BOOT, tryboot=True, cma_kib=65536)

    assert canary.rollback()["status"] == "reboot_requested"
    assert not host.tryboot.exists()
    assert host.config == CONFIG
    assert host.calls[-1] == ("/usr/sbin/reboot",)

    host.boot("33333333-3333-4333-8333-333333333333")
    assert canary.rollback()["status"] == "inactive"
    assert not host.state_path.exists()


def test_commit_and_rollback_never_touch_a_changed_config_or_foreign_tryboot(tmp_path):
    host = _Host(tmp_path)
    canary = host.canary()
    canary.start()
    host.boot(TRIAL_BOOT, tryboot=True, cma_kib=65536)

    host.tryboot.write_bytes(b"gpu_mem=16\n")
    with pytest.raises(HostMigrationError, match="not owned"):
        canary.commit()
    with pytest.raises(HostMigrationError, match="not owned"):
        canary.rollback()
    assert host.tryboot.read_bytes() == b"gpu_mem=16\n"
    assert host.config == CONFIG

    host.tryboot.unlink()
    (host.boot_root / "config.txt").write_bytes(CONFIG + b"arm_boost=1\n")
    with pytest.raises(HostMigrationError, match="no longer matches"):
        canary.commit()
    assert host.config == CONFIG + b"arm_boost=1\n"


def test_the_two_boot_canaries_exclude_each_other(tmp_path):
    host = _Host(tmp_path)
    host.canary().start()

    with pytest.raises(HostMigrationError, match="another boot canary is active"):
        host.canary(TrustedGpuMemoryCanary).start()

    other = _Host(tmp_path / "other")
    other.canary(TrustedGpuMemoryCanary).start()
    with pytest.raises(HostMigrationError, match="another boot canary is active"):
        other.canary().start()


def test_cma_canary_cli_accepts_only_fixed_actions(monkeypatch):
    module = _load_updater_module()
    monkeypatch.setattr(module.os, "geteuid", lambda: 0, raising=False)
    actions = []
    monkeypatch.setattr(module, "run_cma_canary", lambda action: actions.append(action) or 0)

    for action in ("start", "status", "rollback", "commit"):
        assert module.main(["--cma-canary", action]) == 0
    assert actions == ["start", "status", "rollback", "commit"]

    with pytest.raises(SystemExit):
        module.main(["--cma-canary", "128"])
    with pytest.raises(SystemExit):
        module.main(["--cma-canary", "commit", "--systemctl", "/tmp/x"])
    monkeypatch.undo()
    with pytest.raises(RuntimeError):
        module.run_cma_canary("128")
    with pytest.raises(RuntimeError):
        module.run_gpu_memory_canary("commit")
    assert module.CMA_CANARY_STATE_NAME == host_migration_module.CMA_CANARY_STATE_NAME


def test_normal_update_refuses_while_the_cma_canary_is_active(tmp_path):
    module = _load_updater_module("inkypi_update_cma_block_test_module")
    layout = ReleaseLayout(tmp_path / "opt", tmp_path / "state")
    layout.state_root.mkdir(parents=True)
    module._ensure_gpu_memory_canary_inactive(layout)

    (layout.state_root / "cma-canary-v1.json").write_text("{}", encoding="ascii")

    with pytest.raises(RuntimeError, match="CMA canary is active"):
        module._ensure_gpu_memory_canary_inactive(layout)
