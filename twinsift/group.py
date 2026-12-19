"""Turn fingerprints into groups, choose what to keep and what may safely be suggested."""
from __future__ import annotations

import dataclasses
import hashlib
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import docs, images
from .safety import is_within
from .scan import FileRecord, Progress, ScanResult


@dataclass
class Thresholds:
    """Tuned on the development seed only (see tools/evaluate.py)."""

    phash_candidate: int = 14  # Hamming bits out of 64, any rotation/flip
    cosine_candidate: float = 0.85
    neighbours: int = 8  # per image, per candidate source
    changed_max: float = 0.05  # visibly different area still counted as the same picture
    jaccard_min: float = 0.45  # shared word runs for "revision of the same document"


@dataclass
class Edge:
    relation: str  # short label shown to the user
    strength: str  # "content" (same pixels/words), "copy" (altered) or "similar"


def image_candidates(records: list[FileRecord], t: Thresholds) -> set[tuple[int, int]]:
    """Cheap shortlist of pairs worth looking at pixel by pixel. Indexes into `records`."""
    pairs: set[tuple[int, int]] = set()

    def take(i: int, scores: np.ndarray, passing: np.ndarray) -> None:
        found = np.flatnonzero(passing)
        found = found[found != i]
        for j in found[np.argsort(-scores[found], kind="stable")][: t.neighbours]:
            pairs.add((min(i, int(j)), max(i, int(j))))

    hashed = [i for i, r in enumerate(records) if r.image.phash is not None]
    if hashed:
        table = np.stack([records[i].image.phash for i in hashed])  # n x 8
        upright = table[:, 0]
        for row, i in enumerate(hashed):
            distance = np.bitwise_count(table ^ upright[row]).min(axis=1).astype(np.int16)
            scores = np.full(len(records), -999.0)
            scores[hashed] = -distance
            take(i, scores, scores >= -t.phash_candidate)
    vectors = [i for i, r in enumerate(records) if r.embedding is not None]
    if vectors:
        matrix = np.stack([records[i].embedding for i in vectors])
        for start in range(0, len(vectors), 512):
            similarity = matrix[start:start + 512] @ matrix.T
            for offset, row in enumerate(similarity):
                scores = np.full(len(records), -999.0)
                scores[vectors] = row
                take(vectors[start + offset], scores, scores >= t.cosine_candidate)
    return pairs


def image_edge(a: FileRecord, b: FileRecord, t: Thresholds, verdicts: dict) -> Edge | None:
    if a.image.pixel_hash == b.image.pixel_hash:
        return Edge("same pixels, different file", "content")
    key = ":".join(sorted((a.sha, b.sha)))  # keyed by content, so it cannot go stale
    if key not in verdicts:
        found = images.compare(a.path, a.mtime_ns, b.path, b.mtime_ns)
        verdicts[key] = None if found is None else dataclasses.astuple(found)
    match = None if verdicts[key] is None else images.Match(*verdicts[key])
    if match is None or match.changed > t.changed_max:
        return None
    if match.shifted and match.changed > 0.001:
        return Edge("similar shot (camera or subject moved)", "similar")
    notes = []
    if match.cropped:
        notes.append("cropped")
    if match.orientation:
        notes.append("rotated" if match.orientation < 4 else "mirrored")
    area_a, area_b = a.image.width * a.image.height, b.image.width * b.image.height
    if not match.cropped and abs(area_a - area_b) > 0.05 * max(area_a, area_b):
        notes.append("resized")
    if match.changed > 0.004:
        notes.append("edited (overlay or retouch)")
    if not notes:
        notes.append("re-saved (other compression or format)")
    return Edge(", ".join(notes), "similar" if match.changed > 0.004 else "copy")


def document_candidates(records: list[FileRecord]) -> set[tuple[int, int]]:
    """Pairs of documents that share a reasonable number of word runs."""
    postings: dict[int, list[int]] = {}
    for i, record in enumerate(records):
        for value in record.doc.shingles[record.doc.shingles % 4 == 0].tolist() or \
                record.doc.shingles[:16].tolist():
            postings.setdefault(value, []).append(i)
    shared: dict[tuple[int, int], int] = {}
    for holders in postings.values():
        if 2 <= len(holders) <= 200:  # ignore boilerplate that everything contains
            for x, i in enumerate(holders):
                for j in holders[x + 1:]:
                    shared[(i, j)] = shared.get((i, j), 0) + 1
    pairs = {pair for pair, count in shared.items() if count >= 2}
    by_text: dict[str, list[int]] = {}
    for i, record in enumerate(records):
        by_text.setdefault(record.doc.text_hash, []).append(i)
    for same in by_text.values():
        pairs.update((same[0], j) for j in same[1:])
    return pairs


def document_edge(a: FileRecord, b: FileRecord, t: Thresholds, verdicts: dict) -> Edge | None:
    if a.doc.text_hash == b.doc.text_hash:
        return Edge("same words, different file (format or punctuation may differ)", "content")
    score = docs.jaccard(a.doc.shingles, b.doc.shingles)
    if score < t.jaccard_min:
        return None
    return Edge(f"revision: {min(99, round(score * 100))}% shared wording", "similar")


# ---------------------------------------------------------------- what to keep

_COPY_MARKER = re.compile(r"(\(\d+\)$)|(\bcopy\b)|([_ -]copy\d*$)|(^copy of )", re.I)
_BACKUP = re.compile(r"(backups?|\bbak\b|archive[ds]?|snapshots?|originals?|\bold\b)", re.I)
_PROJECT = re.compile(r"(projects?|versions?|releases?|revisions?|(^|[ _.-])v\d+($|[ _.-]))", re.I)


def intent_flags(record: FileRecord) -> list[str]:
    """Signs that a copy was probably made on purpose."""
    folders = [Path(record.root).name, *Path(record.rel).parts[:-1]]
    flags = []
    if any(_BACKUP.search(f.replace("_", " ")) for f in folders):
        flags.append("backup or archive folder")
    if any(_PROJECT.search(f.replace("_", " ")) for f in folders):
        flags.append("project or version folder")
    if record.in_git:
        flags.append("inside a git repository")
    return flags


def _criteria(record: FileRecord, prefer: list[str]) -> list[tuple[float, str]]:
    """Ranking keys, most important first. Lower values are better keepers."""
    pixels = record.image.width * record.image.height if record.image else 0
    return [
        (0 if any(is_within(record.path, p) for p in prefer) else 1, "it is in your preferred folder"),
        (-pixels, "it has the highest resolution"),
        (1 if _COPY_MARKER.search(Path(record.path).stem) else 0, "its name has no copy marker"),
        (len(intent_flags(record)) > 0, "it is outside backup, project and repository folders"),
        (record.mtime_ns // 2_000_000_000, "it is the oldest copy"),
        (len(record.path), "it has the shortest path"),
        (record.path.lower(), "it sorts first (the copies are otherwise equivalent)"),
    ]


def rank(record: FileRecord, prefer: list[str]) -> tuple:
    return tuple(value for value, _ in _criteria(record, prefer))


def keep_reason(keeper: FileRecord, others: list[FileRecord], prefer: list[str]) -> str:
    if not others:
        return ""
    runner_up = min(others, key=lambda r: rank(r, prefer))
    for (mine, why), (theirs, _) in zip(_criteria(keeper, prefer), _criteria(runner_up, prefer)):
        if mine != theirs:
            return f"Keep because {why}."
    return "Keep: the copies are equivalent."


# ---------------------------------------------------------------- grouping

@dataclass
class Member:
    file: FileRecord
    relation: str
    flags: list[str]
    suggested: bool = False  # only ever true for a byte-identical copy of a retained file
    twin_of: int | None = None  # id of the file this one is byte-identical to


@dataclass
class Group:
    id: str
    kind: str
    category: str  # exact | copies | similar
    keeper: int
    reason: str
    members: list[Member]

    @property
    def reclaimable(self) -> int:
        return sum(m.file.size for m in self.members if m.suggested)


@dataclass
class Analysis:
    result: ScanResult
    groups: list[Group]
    name_clashes: list[list[FileRecord]] = field(default_factory=list)
    folder_twins: list[dict] = field(default_factory=list)
    ignored: int = 0


def signature(files: list[FileRecord]) -> str:
    """Identity of a group for "this is intentional". Any new or changed member alters it."""
    parts = sorted(f"{os.path.normcase(f.path)}|{f.sha}" for f in files)
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:20]


def _cluster(reps: list[FileRecord], edges: dict[tuple[int, int], Edge], prefer: list[str]):
    """Star clusters around the best file, so A~B~C never chains unrelated A and C.

    A second pass lets a leftover join through a neighbour only via a strict
    (same content or pure re-encode) link.
    """
    near: dict[int, dict[int, Edge]] = {}
    for (a, b), edge in edges.items():
        near.setdefault(a, {})[b] = edge
        near.setdefault(b, {})[a] = edge
    owner: dict[int, int] = {}
    clusters: dict[int, list[tuple[FileRecord, Edge | None]]] = {}
    by_id = {r.id: r for r in reps}
    order = sorted(reps, key=lambda r: rank(r, prefer))
    for centre in order:
        if centre.id in owner:
            continue
        owner[centre.id] = centre.id
        clusters[centre.id] = [(centre, None)]
        for other, edge in near.get(centre.id, {}).items():
            if other not in owner:
                owner[other] = centre.id
                clusters[centre.id].append((by_id[other], edge))
    for record in order:
        if owner[record.id] != record.id or len(clusters[record.id]) > 1:
            continue
        for other, edge in near.get(record.id, {}).items():
            if edge.strength != "similar" and owner[other] != record.id:
                clusters[owner[other]].append((record, edge))
                del clusters[record.id]
                owner[record.id] = owner[other]
                break
    return list(clusters.values())


def analyse(result: ScanResult, prefer: list[str] | None = None, thresholds: Thresholds | None = None,
            ignored: set[str] | None = None, progress: Progress = lambda *a: None,
            verdicts: dict | None = None) -> Analysis:
    t, prefer = thresholds or Thresholds(), prefer or []
    verdicts = {} if verdicts is None else verdicts
    twins: dict[str, list[FileRecord]] = {}
    for record in result.files:
        if record.sha:
            twins.setdefault(record.sha, []).append(record)
    for same in twins.values():
        same.sort(key=lambda r: rank(r, prefer))
    reps = [same[0] for same in twins.values()]

    edges: dict[tuple[int, int], Edge] = {}
    pictures = [r for r in reps if r.image is not None]
    texts = [r for r in reps if r.doc is not None]
    work = [(pictures, p, image_edge) for p in sorted(image_candidates(pictures, t))]
    work += [(texts, p, document_edge) for p in sorted(document_candidates(texts))]

    def check(item):
        pool, (i, j), make = item
        return (pool[i].id, pool[j].id), make(pool[i], pool[j], t, verdicts)

    with ThreadPoolExecutor(max_workers=4) as executor:  # OpenCV releases the GIL
        for n, (pair, edge) in enumerate(executor.map(check, work)):
            if edge:
                edges[pair] = edge
            if n % 25 == 0:
                progress("Verifying look-alikes", n, len(work))

    groups: list[Group] = []
    skipped = 0
    for cluster in _cluster(reps, edges, prefer):
        members: list[Member] = []
        for rep, edge in cluster:
            same = twins[rep.sha]
            label = edge.relation if edge else "reference copy"
            members.append(Member(rep, label, intent_flags(rep)))
            for extra in same[1:]:
                flags = intent_flags(extra)
                members.append(Member(extra, "byte-identical copy", flags,
                                      suggested=not flags, twin_of=rep.id))
        if len(members) < 2:
            continue
        files = [m.file for m in members]
        group_id = signature(files)
        if ignored and group_id in ignored:
            skipped += 1
            continue
        keeper = members[0].file
        strengths = {edge.strength for _, edge in cluster if edge}
        category = "similar" if "similar" in strengths else "copies" if strengths else "exact"
        groups.append(Group(group_id, keeper.kind, category, keeper.id,
                            keep_reason(keeper, files[1:], prefer), members))
    groups.sort(key=lambda g: (-g.reclaimable, -sum(m.file.size for m in g.members)))
    return Analysis(result, groups, name_clashes(result.files), folder_twins(result.files), skipped)


# ---------------------------------------------------------------- informational extras

def name_stem(path: str) -> str:
    """'Report (2) - Copy.docx' and 'report_v3.docx' both become 'report'."""
    stem = Path(path).stem.lower()
    previous = None
    while stem != previous:
        previous = stem
        stem = re.sub(r"(\s*\(\d+\)|[ _-]*(copy|final|new|old|v\d+)|^copy of )\s*$|^copy of ", "",
                      stem).strip(" _-")
    return stem


def name_clashes(files: list[FileRecord]) -> list[list[FileRecord]]:
    """Look-alike names with different content. A warning only, never a deletion hint."""
    by_name: dict[tuple[str, str], list[FileRecord]] = {}
    for record in files:
        stem = name_stem(record.path)
        if stem:
            by_name.setdefault((stem, Path(record.path).suffix.lower()), []).append(record)
    return [group for group in by_name.values()
            if len({r.sha or f"size{r.size}" for r in group}) > 1]


def folder_twins(files: list[FileRecord]) -> list[dict]:
    """Whole folders whose files and layout are byte-for-byte the same."""
    trees: dict[str, list[tuple[str, FileRecord]]] = {}
    for record in files:
        folder = os.path.dirname(record.path)
        while folder != record.root and is_within(folder, record.root):
            trees.setdefault(folder, []).append((os.path.relpath(record.path, folder).lower(), record))
            folder = os.path.dirname(folder)
    same: dict[str, list[str]] = {}
    for folder, content in trees.items():
        if len(content) >= 2 and all(r.sha for _, r in content):
            key = "\n".join(sorted(f"{rel}|{r.sha}" for rel, r in content))
            same.setdefault(key, []).append(folder)
    matched = [sorted(folders) for folders in same.values() if len(folders) > 1]
    every = {folder for folders in matched for folder in folders}
    found = []
    for folders in matched:
        if all(os.path.dirname(f) in every for f in folders):
            continue  # already covered by the parent folders
        content = trees[folders[0]]
        found.append({"folders": folders, "files": len(content),
                      "bytes": sum(r.size for _, r in content)})
    return sorted(found, key=lambda f: -f["bytes"])
