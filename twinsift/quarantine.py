"""Reversible cleanup. Files are only ever renamed; nothing here deletes a user's file.

Each chosen folder gets its own `_Twinsift_Quarantine` so a move is a same-volume
rename. A JSON journal is written before and after every move, so an interrupted
run can still be undone.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import safety
from .group import Analysis, Group, Member
from .safety import QUARANTINE_NAME, move_no_overwrite, sha256_file
from .scan import DATA_DIR, FileRecord

BATCH_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")


class Refused(Exception):
    """A whole request was rejected; nothing was moved."""


def batches_dir(data_dir: Path | None = None) -> Path:
    return Path(data_dir or DATA_DIR) / "batches"


def _write(journal: dict, data_dir: Path | None) -> None:
    folder = batches_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{journal['id']}.json"
    temporary = target.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(journal, handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)  # replaces our own journal only


def load_batch(batch_id: str, data_dir: Path | None = None) -> dict:
    if not BATCH_ID.match(batch_id or ""):
        raise Refused("Unknown batch id.")
    path = batches_dir(data_dir) / f"{batch_id}.json"
    if not path.is_file():
        raise Refused("Unknown batch id.")
    journal = json.loads(path.read_text(encoding="utf-8"))
    if journal.get("id") != batch_id:
        raise Refused("Journal does not match its file name.")
    return journal


def list_batches(data_dir: Path | None = None) -> list[dict]:
    folder = batches_dir(data_dir)
    found = []
    for path in sorted(folder.glob("*.json"), reverse=True) if folder.is_dir() else []:
        try:
            found.append(load_batch(path.stem, data_dir))
        except (Refused, ValueError):
            continue
    return found


def _unchanged(record: FileRecord) -> bool:
    """The file is still a plain file inside its folder, with the content we analysed."""
    try:
        info = os.stat(record.path, follow_symlinks=False)
        if safety.skip_reason(os.path.basename(record.path), info, False):
            return False
        return (safety.resolves_within(record.path, record.root)
                and sha256_file(record.path) == record.sha)
    except OSError:
        return False


def plan(analysis: Analysis, ids: set[int], include_similar: bool) -> list[tuple[Group, Member]]:
    """Check a selection against the keep-one rules before anything is touched."""
    members = {m.file.id: (g, m) for g in analysis.groups for m in g.members}
    unknown = ids - members.keys()
    if unknown:
        raise Refused("Selection includes a file that is not part of any duplicate group.")
    for group in analysis.groups:
        mine = {m.file.id for m in group.members}
        if mine <= ids:
            keeper = next(m.file.rel for m in group.members if m.file.id == group.keeper)
            raise Refused(f"Refusing to remove every copy: keep at least one of the group with {keeper}.")
    chosen = [members[i] for i in sorted(ids)]
    if not include_similar:
        for group, member in chosen:
            if not any(o.file.sha == member.file.sha and o.file.id not in ids for o in group.members):
                raise Refused(
                    f"{member.file.rel} is not byte-identical to any file being kept. "
                    "Removing a look-alike needs an explicit confirmation.")
    return chosen


def quarantine(analysis: Analysis, ids: set[int], include_similar: bool = False,
               data_dir: Path | None = None) -> dict:
    """Move the selected files into quarantine, re-verifying each one just before."""
    chosen = plan(analysis, set(ids), include_similar)
    if not chosen:
        raise Refused("Nothing selected.")
    batch_id = time.strftime("%Y%m%d-%H%M%S-") + os.urandom(3).hex()
    journal = {"id": batch_id, "created": time.strftime("%Y-%m-%d %H:%M:%S"), "entries": [],
               "skipped": []}
    for group, member in chosen:
        record = member.file

        def skip(why: str) -> None:
            journal["skipped"].append({"original": record.path, "reason": why})

        if not _unchanged(record):
            skip("the file changed, moved or became a link after the scan")
            continue
        survivors = [o.file for o in group.members if o.file.id not in ids]
        twin_needed = any(f.sha == record.sha for f in survivors)
        if twin_needed:  # an identical file must remain, not merely a look-alike
            survivors = [f for f in survivors if f.sha == record.sha]
        if not any(_unchanged(f) and not os.path.samefile(f.path, record.path) for f in survivors):
            skip("the copy that was going to be kept is missing or has changed")
            continue
        area = os.path.join(record.root, QUARANTINE_NAME, batch_id)
        destination = os.path.join(area, record.rel)
        entry = {"original": record.path, "quarantined": destination, "root": record.root,
                 "sha256": record.sha, "size": record.size, "status": "pending"}
        journal["entries"].append(entry)
        try:
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            if not safety.resolves_within(os.path.dirname(destination), record.root):
                raise OSError("quarantine folder leads outside the chosen folder")
            _write(journal, data_dir)
            move_no_overwrite(record.path, destination)
            if sha256_file(destination) != record.sha:  # changed between check and move
                move_no_overwrite(destination, record.path)
                raise OSError("the file changed while being moved; it was put back")
            entry["status"] = "moved"
        except OSError as error:
            entry["status"] = "failed"
            skip(str(error))
        _write(journal, data_dir)
    _write(journal, data_dir)
    for root in {e["root"] for e in journal["entries"] if e["status"] == "moved"}:
        copy = Path(root) / QUARANTINE_NAME / batch_id / "manifest.json"
        copy.write_text(json.dumps(journal, indent=1), encoding="utf-8")
    return journal


def _check_entry(entry: dict, batch_id: str) -> None:
    """A journal is a file on disk and may have been edited: trust none of its paths."""
    root = safety.check_root(entry["root"])
    area = os.path.join(root, QUARANTINE_NAME, batch_id)
    source, target = entry["quarantined"], entry["original"]
    if not (safety.is_within(source, area) and safety.resolves_within(source, area)):
        raise Refused("quarantined path is outside its batch folder")
    if not (safety.is_within(target, root) and safety.resolves_within(os.path.dirname(target), root)):
        raise Refused("original path is outside the chosen folder")
    if safety.is_within(target, os.path.join(root, QUARANTINE_NAME)):
        raise Refused("original path points into the quarantine")


def _free_name(path: str) -> str:
    stem, suffix = os.path.splitext(path)
    candidate, number = path, 1
    while os.path.lexists(candidate):
        candidate = f"{stem} (restored{'' if number == 1 else f' {number}'}){suffix}"
        number += 1
    return candidate


def undo(batch_id: str, data_dir: Path | None = None) -> dict:
    """Put a batch back. An occupied original path is never overwritten."""
    journal = load_batch(batch_id, data_dir)
    report = {"restored": [], "renamed": [], "problems": []}
    for entry in journal["entries"]:
        if entry["status"] not in ("moved", "pending"):
            continue
        try:
            _check_entry(entry, batch_id)
            source = entry["quarantined"]
            if not os.path.isfile(source):
                if entry["status"] == "pending":
                    continue  # interrupted before the move happened
                raise Refused("not in quarantine any more (if recycled, restore it from the Recycle Bin)")
            target = _free_name(entry["original"])
            os.makedirs(os.path.dirname(target), exist_ok=True)
            move_no_overwrite(source, target)
            entry["status"] = "restored"
            (report["restored"] if target == entry["original"] else report["renamed"]).append(target)
            if sha256_file(target) != entry["sha256"]:
                report["problems"].append(
                    {"path": target, "reason": "restored, but its content changed while quarantined"})
        except (Refused, safety.UnsafePath, OSError, KeyError) as error:
            report["problems"].append({"path": entry.get("original", "?"), "reason": str(error)})
        _write(journal, data_dir)
    return report


def recycle(batch_id: str, data_dir: Path | None = None) -> dict:
    """Send a batch's quarantine folders to the Windows Recycle Bin (never a hard delete)."""
    from .recyclebin import send_to_recycle_bin

    journal = load_batch(batch_id, data_dir)
    report = {"recycled": [], "problems": []}
    folders: dict[str, str] = {}
    for entry in journal["entries"]:
        if entry["status"] != "moved":
            continue
        try:
            _check_entry(entry, batch_id)
            folders[os.path.join(entry["root"], QUARANTINE_NAME, batch_id)] = entry["root"]
        except (Refused, safety.UnsafePath, KeyError) as error:
            report["problems"].append({"path": entry.get("original", "?"), "reason": str(error)})
    for folder in folders:
        try:
            send_to_recycle_bin(folder)
            report["recycled"].append(folder)
        except OSError as error:
            report["problems"].append({"path": folder, "reason": str(error)})
    return report
