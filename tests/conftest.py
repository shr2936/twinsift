"""All test files are created inside the project (see pytest.ini --basetemp)."""
import sys
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(PROJECT), str(PROJECT / "tools")]

from twinsift import engine  # noqa: E402


@pytest.fixture
def folder(tmp_path):
    """a.bin and two copies of it, a unique file, and a copy in a backup folder."""
    root = tmp_path / "files"
    (root / "backup").mkdir(parents=True)
    (root / "sub").mkdir()
    payload = b"same bytes " * 100
    for name in ("a.bin", "a - Copy.bin", "sub/renamed.bin", "backup/a.bin"):
        (root / name).write_bytes(payload)
    (root / "unique.bin").write_bytes(b"only one")
    return root


@pytest.fixture
def data_dir(tmp_path):
    return tmp_path / "data"


@pytest.fixture
def analysis(folder, data_dir):
    return engine.run([str(folder)], data_dir=data_dir)


def ids_by_name(analysis) -> dict:
    return {m.file.rel.replace("\\", "/"): m.file.id for g in analysis.groups for m in g.members}
