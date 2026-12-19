"""Precision and recall per detection layer and per transformation, against ground truth.

Thresholds are swept on the development corpus (seed 1). The held-out corpus (seed 1001)
is only scored with the thresholds that are fixed in the code.

    python tools/evaluate.py --sweep     # development set: threshold curves
    python tools/evaluate.py             # development and held-out results
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from pathlib import Path

import numpy as np

PROJECT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(PROJECT), str(PROJECT / "tools")]

from make_samples import generate  # noqa: E402

from twinsift import docs, engine, images  # noqa: E402
from twinsift.group import Thresholds, name_stem  # noqa: E402

EVAL_DIR = PROJECT / "eval_data"
SEEDS = {"dev": 1, "heldout": 1001}


class Corpus:
    def __init__(self, label: str, model: str = images.DEFAULT_MODEL):
        root = EVAL_DIR / label
        data = EVAL_DIR / f"{label}-cache"
        if not (root / "manifest.json").exists():
            generate(root, SEEDS[label], image_families=36, doc_families=30, others=8)
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        self.truth = {str((root / f["path"]).resolve()).lower(): f for f in manifest["files"]}
        self.folder, self.data = root, data
        self.analysis = engine.run([str(root)], data_dir=data, model=model)
        self.records = {r.id: r for r in self.analysis.result.files
                        if r.path.lower() in self.truth}  # not the manifest itself
        self.info = {r.id: self.truth[r.path.lower()] for r in self.records.values()}

    def ids(self, kind: str) -> list[int]:
        return [i for i, f in self.info.items() if f["kind"] == kind]

    def positives(self, kind: str) -> set[frozenset]:
        return {frozenset(p) for p in itertools.combinations(self.ids(kind), 2)
                if self.info[p[0]]["family"] == self.info[p[1]]["family"]}

    def pairs_where(self, kind: str, test) -> set[frozenset]:
        return {frozenset((a, b)) for a, b in itertools.combinations(self.ids(kind), 2)
                if test(self.records[a], self.records[b])}

    def pipeline_pairs(self, kind: str, thresholds: Thresholds | None = None) -> set[frozenset]:
        """Pairs Twinsift reports as replicas. "Similar shot" members are not claimed as such."""
        analysis = self.analysis if thresholds is None else engine.run(
            [str(self.folder)], data_dir=self.data, thresholds=thresholds)
        found = set()
        for group in analysis.groups:
            ids = [m.file.id for m in group.members
                   if not m.relation.startswith("similar shot")
                   and self.info.get(m.file.id, {}).get("kind") == kind]
            found.update(frozenset(p) for p in itertools.combinations(ids, 2))
        return found


def score(found: set, truth: set) -> tuple[float, float, float]:
    hit = len(found & truth)
    precision = hit / len(found) if found else 1.0
    recall = hit / len(truth) if truth else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def phash_distance(a, b) -> int:
    if a.image.phash is None or b.image.phash is None:
        return 64
    return int(np.bitwise_count(a.image.phash ^ b.image.phash[0]).min())


def layers(corpus: Corpus, kind: str, t: dict) -> dict[str, set]:
    both = lambda test: corpus.pairs_where(kind, test)  # noqa: E731
    exact = both(lambda a, b: a.sha is not None and a.sha == b.sha)
    found = {"name only": both(lambda a, b: name_stem(a.path) == name_stem(b.path)),
             "size + SHA-256": exact}
    if kind == "image":
        found["pixel hash"] = both(lambda a, b: a.image.pixel_hash == b.image.pixel_hash)
        found[f"pHash <= {t['phash']}"] = both(lambda a, b: phash_distance(a, b) <= t["phash"])
        found[f"DINOv2 cosine >= {t['cosine']}"] = both(
            lambda a, b: float(a.embedding @ b.embedding) >= t["cosine"])
    if kind == "doc":
        found["same words"] = both(lambda a, b: a.doc and b.doc and a.doc.text_hash == b.doc.text_hash)
        found[f"shingle Jaccard >= {t['jaccard']}"] = both(
            lambda a, b: a.doc and b.doc and docs.jaccard(a.doc.shingles, b.doc.shingles) >= t["jaccard"])
    found["full pipeline"] = corpus.pipeline_pairs(kind)
    return found


def report_layers(corpus: Corpus, t: dict) -> None:
    for kind in ("image", "doc", "other"):
        truth = corpus.positives(kind)
        print(f"\n| {kind} layer | precision | recall |\n|---|---|---|")
        for name, found in layers(corpus, kind, t).items():
            precision, recall, _ = score(found, truth)
            print(f"| {name} | {precision:.3f} | {recall:.3f} |")


def report_transforms(corpus: Corpus, t: dict) -> None:
    """For each transformation: share of (original, variant) pairs each layer finds."""
    for kind in ("image", "doc"):
        found = layers(corpus, kind, t)
        originals = {f["family"]: i for i, f in corpus.info.items() if f["transform"] == "original"}
        by_transform: dict[str, list] = {}
        for i, f in corpus.info.items():
            if f["kind"] == kind and f["transform"] != "original":
                by_transform.setdefault(f["transform"], []).append(frozenset((originals[f["family"]], i)))
        print(f"\n| {kind} transform | n | " + " | ".join(found) + " |")
        print("|---|---|" + "---|" * len(found))
        for transform, pairs in by_transform.items():
            cells = [f"{sum(p in s for p in pairs) / len(pairs):.2f}" for s in found.values()]
            print(f"| {transform} | {len(pairs)} | " + " | ".join(cells) + " |")
        print(f"\n| {kind} hard negative | pairs | " + " | ".join(found) + " |")
        print("|---|---|" + "---|" * len(found))
        for negative in ("same_layout", "burst", "template", "same_name"):
            members = {i: f["family"] for i, f in corpus.info.items()
                       if f["negative"] == negative and f["kind"] == kind}
            if not members:
                continue
            key = lambda i: members[i].split("_")[0].rstrip("ab")  # noqa: E731
            if negative == "template":
                pairs = list(itertools.combinations(members, 2))
            else:  # the confusable partners: same style, same burst, same file name
                pairs = [p for p in itertools.combinations(members, 2) if key(p[0]) == key(p[1])]
            pairs = [frozenset(p) for p in pairs]
            cells = [f"{sum(p in s for p in pairs)}" for s in found.values()]
            print(f"| {negative} (wrongly matched) | {len(pairs)} | " + " | ".join(cells) + " |")


def sweep(corpus: Corpus) -> None:
    truth, texts = corpus.positives("image"), corpus.positives("doc")

    def row(name, value, found, against):
        p, r, f1 = score(found, against)
        print(f"{name:12} {value:<6} P={p:.3f} R={r:.3f} F1={f1:.3f}")

    for value in (4, 6, 8, 10, 12, 14, 16):
        row("phash", value, corpus.pairs_where("image", lambda a, b: phash_distance(a, b) <= value), truth)
    for model in images.MODELS:
        other = Corpus("dev", model)
        positive = other.positives("image")
        for value in (0.70, 0.75, 0.80, 0.85, 0.90, 0.95):
            row(model[:12], value, other.pairs_where(
                "image", lambda a, b: float(a.embedding @ b.embedding) >= value), positive)
    for value in (0.02, 0.05, 0.08, 0.12, 0.18, 0.25):
        row("changed_max", value, corpus.pipeline_pairs("image", Thresholds(changed_max=value)), truth)
    for value in (0.70, 0.75, 0.80, 0.85, 0.90):
        row("cos_candid", value, corpus.pipeline_pairs("image", Thresholds(cosine_candidate=value)), truth)
    for value in (0.2, 0.3, 0.4, 0.45, 0.55, 0.65):
        row("jaccard", value, corpus.pipeline_pairs("doc", Thresholds(jaccard_min=value)), texts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sweep", action="store_true", help="threshold curves on the dev set")
    args = parser.parse_args()
    if args.sweep:
        sweep(Corpus("dev"))
        return
    defaults = Thresholds()
    # Stand-alone thresholds for the single layers: best F1 on the development sweep.
    single = {"phash": 10, "cosine": 0.95, "jaccard": defaults.jaccard_min}
    for label in SEEDS:
        corpus = Corpus(label)
        print(f"\n## {label} set (seed {SEEDS[label]}, {len(corpus.records)} files)")
        report_layers(corpus, single)
        report_transforms(corpus, single)


if __name__ == "__main__":
    main()
