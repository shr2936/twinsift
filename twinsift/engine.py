"""The whole pipeline in one call, plus the list of groups marked intentional."""
from __future__ import annotations

import json
from pathlib import Path

from . import images, scan
from .group import Analysis, Thresholds, analyse

__all__ = ["Analysis", "run", "load_ignored", "set_ignored"]


def _ignore_file(data_dir: Path | None) -> Path:
    return Path(data_dir or scan.DATA_DIR) / "intentional.json"


def load_ignored(data_dir: Path | None = None) -> dict[str, list[str]]:
    """Group id -> the paths it covered when the user marked it intentional."""
    path = _ignore_file(data_dir)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def set_ignored(group_id: str, paths: list[str] | None, data_dir: Path | None = None) -> None:
    """Mark a group intentional, or forget the mark when `paths` is None."""
    ignored = load_ignored(data_dir)
    if paths is None:
        ignored.pop(group_id, None)
    else:
        ignored[group_id] = paths
    path = _ignore_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ignored, indent=1), encoding="utf-8")


def run(folders: list[str], prefer: list[str] | None = None, data_dir: Path | None = None,
        model: str = images.DEFAULT_MODEL, thresholds: Thresholds | None = None,
        progress=lambda *a: None) -> Analysis:
    roots = scan.prepare_roots(folders)
    result = scan.walk(roots, progress)
    cache = Path(data_dir or scan.DATA_DIR) / "cache.sqlite"
    scan.fingerprint(result, cache, model, progress)
    store = scan.Cache(cache)
    verdicts = store.load_verdicts()
    analysis = analyse(result, prefer, thresholds, set(load_ignored(data_dir)), progress, verdicts)
    store.save_verdicts(verdicts)
    store.close()
    return analysis
