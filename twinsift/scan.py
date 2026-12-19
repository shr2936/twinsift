"""Walk the chosen folders and fingerprint what is found, using an on-disk cache."""
from __future__ import annotations

import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from . import docs, images, safety

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CACHE_VERSION = 1
BATCH = 16

Progress = Callable[[str, int, int], None]


@dataclass
class FileRecord:
    id: int
    path: str
    root: str
    size: int
    mtime_ns: int
    kind: str  # image | document | other
    sha: str | None = None
    image: images.ImagePrint | None = None
    embedding: np.ndarray | None = None
    doc: docs.DocPrint | None = None
    in_git: bool = False

    @property
    def rel(self) -> str:
        return os.path.relpath(self.path, self.root)


@dataclass
class ScanResult:
    roots: list[str]
    files: list[FileRecord]
    skipped: dict[str, int] = field(default_factory=dict)
    cache_hits: int = 0


def kind_of(name: str) -> str:
    suffix = os.path.splitext(name)[1].lower()
    if suffix in images.IMAGE_EXTENSIONS:
        return "image"
    return "document" if suffix in docs.DOC_EXTENSIONS else "other"


def prepare_roots(paths: list[str]) -> list[str]:
    """Validate the chosen folders and drop ones nested inside another."""
    roots: list[str] = []
    for root in sorted((safety.check_root(p) for p in paths), key=len):
        if not any(safety.is_within(root, existing) for existing in roots):
            roots.append(root)
    if not roots:
        raise safety.UnsafePath("Choose at least one folder to scan.")
    return roots


def walk(roots: list[str], progress: Progress = lambda *a: None) -> ScanResult:
    result = ScanResult(roots, [])
    seen: set[tuple[int, int]] = set()

    def skip(reason: str) -> None:
        result.skipped[reason] = result.skipped.get(reason, 0) + 1

    for root in roots:
        stack = [(root, False)]
        while stack:
            folder, in_git = stack.pop()
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
            except OSError:
                skip("unreadable folder")
                continue
            in_git = in_git or any(e.name.lower() == ".git" for e in entries)
            for entry in entries:
                try:
                    info = os.stat(entry.path, follow_symlinks=False)
                except OSError:
                    skip("unreadable")
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                reason = safety.skip_reason(entry.name, info, is_dir)
                if reason:
                    skip(reason)
                elif is_dir:
                    stack.append((entry.path, in_git))
                elif info.st_size == 0:
                    skip("empty file")
                else:
                    identity = (info.st_dev, info.st_ino)
                    if info.st_ino and identity in seen:
                        skip("hard link to a file already listed")
                        continue
                    seen.add(identity)
                    result.files.append(FileRecord(
                        len(result.files), entry.path, root, info.st_size, info.st_mtime_ns,
                        kind_of(entry.name), in_git=in_git))
                    if len(result.files) % 200 == 0:
                        progress("Listing files", len(result.files), 0)
    return result


class Cache:
    """Fingerprints keyed by path; an entry is stale once size or modified time differ."""

    def __init__(self, path: Path | str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS fp (path TEXT, model TEXT, size INT, mtime INT, sha TEXT,"
            " meta TEXT, phash BLOB, embedding BLOB, shingles BLOB, PRIMARY KEY (path, model))")
        self.db.execute("CREATE TABLE IF NOT EXISTS verdict (pair TEXT PRIMARY KEY, result TEXT)")
        if self.db.execute("PRAGMA user_version").fetchone()[0] != CACHE_VERSION:
            self.db.execute("DELETE FROM fp")
            self.db.execute("DELETE FROM verdict")
            self.db.execute(f"PRAGMA user_version = {CACHE_VERSION}")

    def load(self, record: FileRecord, model: str) -> bool:
        row = self.db.execute(
            "SELECT sha, meta, phash, embedding, shingles FROM fp "
            "WHERE path=? AND model=? AND size=? AND mtime=?",
            (record.path, model, record.size, record.mtime_ns)).fetchone()
        if row is None:
            return False
        sha, meta, phash, embedding, shingles = row
        meta = json.loads(meta)
        record.sha = sha
        if "image" in meta:
            record.image = images.ImagePrint(
                *meta["image"],
                None if phash is None else np.frombuffer(phash, np.uint64), None)
        if embedding is not None:
            record.embedding = np.frombuffer(embedding, np.float32)
        if "doc" in meta:
            record.doc = docs.DocPrint(
                meta["doc"][0], np.frombuffer(shingles, np.uint64), meta["doc"][1])
        return True

    def save(self, record: FileRecord, model: str) -> None:
        meta, phash, shingles = {}, None, None
        if record.image:
            meta["image"] = [record.image.width, record.image.height, record.image.pixel_hash]
            if record.image.phash is not None:
                phash = record.image.phash.tobytes()
        if record.doc:
            meta["doc"] = [record.doc.text_hash, record.doc.words]
            shingles = record.doc.shingles.tobytes()
        embedding = None if record.embedding is None else record.embedding.astype(np.float32).tobytes()
        self.db.execute("INSERT OR REPLACE INTO fp VALUES (?,?,?,?,?,?,?,?,?)",
                        (record.path, model, record.size, record.mtime_ns, record.sha,
                         json.dumps(meta), phash, embedding, shingles))

    def load_verdicts(self) -> dict:
        """Results of earlier pixel comparisons, keyed by the two content hashes."""
        return {key: json.loads(value) for key, value in self.db.execute("SELECT * FROM verdict")}

    def save_verdicts(self, verdicts: dict) -> None:
        self.db.executemany("INSERT OR IGNORE INTO verdict VALUES (?, ?)",
                            [(key, json.dumps(value)) for key, value in verdicts.items()])

    def close(self) -> None:
        self.db.commit()
        self.db.close()


def fingerprint(result: ScanResult, cache_path: Path | str | None = None,
                model: str = images.DEFAULT_MODEL, progress: Progress = lambda *a: None) -> None:
    """Hash everything that can matter and run the image model on new or changed images.

    Images and documents are always read. Other files are only hashed when another file
    has the same size, because a file with a unique size cannot have an exact twin.
    """
    size_counts: dict[int, int] = {}
    for record in result.files:
        size_counts[record.size] = size_counts.get(record.size, 0) + 1
    wanted = [r for r in result.files if r.kind != "other" or size_counts[r.size] > 1]
    cache = Cache(cache_path or DATA_DIR / "cache.sqlite")
    todo = [r for r in wanted if not cache.load(r, model)]
    result.cache_hits = len(wanted) - len(todo)
    embedder = images.Embedder(model) if any(r.kind == "image" for r in todo) else None

    def read(record: FileRecord) -> FileRecord:
        try:
            record.sha = safety.sha256_file(record.path)
        except OSError:
            return record  # locked or vanished: it takes no part in any group
        if record.kind == "image":
            record.image = images.fingerprint(record.path, model)
        elif record.kind == "document":
            record.doc = docs.fingerprint(record.path, record.size)
        return record

    done = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        for start in range(0, len(todo), BATCH):
            chunk = list(pool.map(read, todo[start:start + BATCH]))
            pictures = [r for r in chunk if r.image is not None]
            if pictures:
                for record, vector in zip(pictures, embedder.embed([r.image.tensor for r in pictures])):
                    record.embedding = vector
                    record.image.tensor = None
            for record in chunk:
                if record.sha:
                    cache.save(record, model)
            cache.db.commit()
            done += len(chunk)
            progress("Reading and fingerprinting", done, len(todo))
    cache.close()
