"""Throughput on a few thousand generated files: a cold run, then a cached run."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(PROJECT), str(PROJECT / "tools")]

from make_samples import generate  # noqa: E402

from twinsift import engine, images  # noqa: E402

BENCH = PROJECT / "bench_data"


def run(label: str, root: Path, data: Path) -> None:
    marks: list[tuple[str, float]] = []

    def progress(stage, done, total):
        if not marks or marks[-1][0] != stage:
            marks.append((stage, time.perf_counter()))

    images.compare.cache_clear()
    images._work_image.cache_clear()
    images._features.cache_clear()
    start = time.perf_counter()
    analysis = engine.run([str(root)], data_dir=data, progress=progress)
    end = time.perf_counter()
    stamps = [start] + [t for _, t in marks[1:]] + [end]
    stages = ", ".join(f"{name} {stamps[i + 1] - stamps[i]:.1f}s" for i, (name, _) in enumerate(marks))
    count = len(analysis.result.files)
    print(f"{label}: {count} files in {end - start:.1f}s = {count / (end - start):.1f} files/s; "
          f"{len(analysis.groups)} groups; cache hits {analysis.result.cache_hits}. [{stages}]")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images", type=int, default=300, help="picture families")
    parser.add_argument("--docs", type=int, default=250, help="document families")
    args = parser.parse_args()
    root, data = BENCH / "files", BENCH / "cache"
    if not (root / "manifest.json").exists():
        generate(root, seed=99, image_families=args.images, doc_families=args.docs, others=100)
    if data.exists():
        shutil.rmtree(data)  # our own benchmark cache
    pictures = sum(p.suffix.lower() in images.IMAGE_EXTENSIONS for p in root.rglob("*"))
    total = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
    print(f"{pictures} pictures, {total / 1e6:.0f} MB, {os.cpu_count()} logical CPUs")
    run("cold", root, data)
    run("warm", root, data)


if __name__ == "__main__":
    main()
