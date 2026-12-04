import sys

import pytest

from runtime import bytecode_cache


@pytest.fixture
def interpreter_flags():
    before = sys.pycache_prefix, sys.dont_write_bytecode
    yield
    sys.pycache_prefix, sys.dont_write_bytecode = before


def test_the_service_keeps_bytecode_beside_its_data_and_drops_other_releases(tmp_path, interpreter_flags):
    source = tmp_path / "releases" / "deploy-new" / "src"
    source.mkdir(parents=True)
    data = tmp_path / "state" / "data"
    data.mkdir(parents=True)
    old = tmp_path / "state" / "pycache" / "deploy-old"
    old.mkdir(parents=True)
    (old / "module.pyc").write_bytes(b"old")
    stray = tmp_path / "state" / "pycache" / "note.txt"
    stray.write_text("kept")
    environ = {"INKYPI_DATA_DIR": str(data), "PYTHONDONTWRITEBYTECODE": "1"}

    target = bytecode_cache.enable(source, environ=environ)

    assert target == (tmp_path / "state" / "pycache" / "deploy-new").resolve()
    assert target.is_dir() and not old.exists() and stray.exists()
    assert sys.pycache_prefix == str(target) and sys.dont_write_bytecode is False
    assert environ == {"INKYPI_DATA_DIR": str(data), "PYTHONPYCACHEPREFIX": str(target)}


def test_without_a_data_directory_nothing_changes(tmp_path, interpreter_flags):
    before = sys.pycache_prefix, sys.dont_write_bytecode
    environ = {"PYTHONDONTWRITEBYTECODE": "1"}

    assert bytecode_cache.enable(tmp_path, environ=environ) is None
    assert (sys.pycache_prefix, sys.dont_write_bytecode) == before
    assert environ == {"PYTHONDONTWRITEBYTECODE": "1"}


def test_a_state_directory_it_cannot_write_leaves_it_off(tmp_path, interpreter_flags):
    blocker = tmp_path / "state"
    blocker.mkdir()
    (blocker / "pycache").write_text("a file where the directory would go")
    data = blocker / "data"
    data.mkdir()
    environ = {"INKYPI_DATA_DIR": str(data)}

    assert bytecode_cache.enable(tmp_path / "src", environ=environ) is None
    assert environ == {"INKYPI_DATA_DIR": str(data)}
