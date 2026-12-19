"""The paths that move files: keep-one rules, races, undo, collisions and path escapes."""
import json
import os
import subprocess

import pytest
from conftest import ids_by_name

from twinsift import engine, quarantine, safety


def suggested(analysis):
    return {m.file.id for g in analysis.groups for m in g.members if m.suggested}


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and safety.QUARANTINE_NAME not in p.parts}


def test_suggestions_keep_one_and_spare_intentional_copies(analysis):
    group, = analysis.groups
    names = {m.file.rel.replace("\\", "/"): m for m in group.members}
    assert not names["a.bin"].suggested and names["a.bin"].file.id == group.keeper
    assert names["a - Copy.bin"].suggested and names["sub/renamed.bin"].suggested
    assert not names["backup/a.bin"].suggested and names["backup/a.bin"].flags
    assert group.reason.startswith("Keep because")


def test_quarantine_then_undo_restores_everything(folder, data_dir, analysis):
    before = snapshot(folder)
    journal = quarantine.quarantine(analysis, suggested(analysis), data_dir=data_dir)
    assert [e["status"] for e in journal["entries"]] == ["moved", "moved"]
    assert not (folder / "a - Copy.bin").exists() and (folder / "a.bin").exists()
    report = quarantine.undo(journal["id"], data_dir)
    assert len(report["restored"]) == 2 and not report["problems"]
    assert snapshot(folder) == before
    assert quarantine.undo(journal["id"], data_dir)["restored"] == []  # second undo is a no-op


def test_refuses_to_remove_every_copy(folder, data_dir, analysis):
    before = snapshot(folder)
    with pytest.raises(quarantine.Refused, match="keep at least one"):
        quarantine.quarantine(analysis, set(ids_by_name(analysis).values()), data_dir=data_dir)
    assert snapshot(folder) == before


def test_refuses_files_outside_any_group(analysis, data_dir):
    with pytest.raises(quarantine.Refused):
        quarantine.quarantine(analysis, {9999}, data_dir=data_dir)


def test_file_changed_after_scan_is_left_alone(folder, data_dir, analysis):
    target = folder / "a - Copy.bin"
    info = target.stat()
    target.write_bytes(b"EDITED" + target.read_bytes()[6:])  # same size
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))  # and same timestamp
    journal = quarantine.quarantine(analysis, {ids_by_name(analysis)["a - Copy.bin"]}, data_dir=data_dir)
    assert target.read_bytes().startswith(b"EDITED") and not journal["entries"]
    assert "changed" in journal["skipped"][0]["reason"]


def test_change_between_check_and_move_is_put_back(folder, data_dir, analysis, monkeypatch):
    real_move = safety.move_no_overwrite
    state = {"raced": False}

    def racing_move(source, destination):
        if not state["raced"]:
            state["raced"] = True
            with open(source, "ab") as handle:
                handle.write(b"written at the last moment")
        real_move(source, destination)

    monkeypatch.setattr(quarantine, "move_no_overwrite", racing_move)
    journal = quarantine.quarantine(analysis, {ids_by_name(analysis)["a - Copy.bin"]}, data_dir=data_dir)
    assert (folder / "a - Copy.bin").read_bytes().endswith(b"last moment")
    assert journal["entries"][0]["status"] == "failed"


def test_nothing_moves_if_the_kept_copies_vanished(folder, data_dir, analysis):
    for name in ("a.bin", "sub/renamed.bin", "backup/a.bin"):
        (folder / name).write_bytes(b"something else now")
    journal = quarantine.quarantine(analysis, {ids_by_name(analysis)["a - Copy.bin"]}, data_dir=data_dir)
    assert (folder / "a - Copy.bin").exists() and not journal["entries"]
    assert "kept" in journal["skipped"][0]["reason"]


def test_restore_never_overwrites(folder, data_dir, analysis):
    journal = quarantine.quarantine(analysis, {ids_by_name(analysis)["a - Copy.bin"]}, data_dir=data_dir)
    (folder / "a - Copy.bin").write_bytes(b"new work at the old path")
    (folder / "a - Copy (restored).bin").write_bytes(b"and here too")
    report = quarantine.undo(journal["id"], data_dir)
    assert (folder / "a - Copy.bin").read_bytes() == b"new work at the old path"
    assert (folder / "a - Copy (restored).bin").read_bytes() == b"and here too"
    assert report["renamed"] == [str(folder / "a - Copy (restored 2).bin")]


def test_interrupted_batch_can_still_be_undone(folder, data_dir, analysis):
    journal = quarantine.quarantine(analysis, suggested(analysis), data_dir=data_dir)
    path = data_dir / "batches" / f"{journal['id']}.json"
    journal["entries"][0]["status"] = "pending"  # crashed after moving, before recording it
    path.write_text(json.dumps(journal))
    assert len(quarantine.undo(journal["id"], data_dir)["restored"]) == 2


@pytest.mark.parametrize("field, value", [
    ("original", "..\\..\\escaped.bin"),
    ("original", "{root}\\..\\escaped.bin"),
    ("quarantined", "{root}\\unique.bin"),
    ("quarantined", "{root}\\_Twinsift_Quarantine\\x\\..\\..\\unique.bin"),
])
def test_tampered_journal_cannot_escape(folder, data_dir, analysis, field, value):
    journal = quarantine.quarantine(analysis, {ids_by_name(analysis)["a - Copy.bin"]}, data_dir=data_dir)
    journal["entries"][0][field] = value.format(root=folder)
    (data_dir / "batches" / f"{journal['id']}.json").write_text(json.dumps(journal))
    before = snapshot(folder)
    report = quarantine.undo(journal["id"], data_dir)
    assert report["problems"] and not report["restored"] and not report["renamed"]
    assert snapshot(folder) == before and not (folder.parent / "escaped.bin").exists()


def test_batch_id_cannot_traverse(data_dir):
    with pytest.raises(quarantine.Refused):
        quarantine.undo("..\\..\\secrets", data_dir)


def test_lookalikes_need_explicit_confirmation(tmp_path, data_dir):
    root = tmp_path / "docs"
    root.mkdir()
    words = " ".join(f"word{i}" for i in range(80))
    (root / "v1.txt").write_text(words, encoding="utf-8")
    (root / "v2.txt").write_text(words + " and a new ending", encoding="utf-8")
    analysis = engine.run([str(root)], data_dir=data_dir)
    group, = analysis.groups
    assert group.category == "similar" and not suggested(analysis)
    other = next(m.file.id for m in group.members if m.file.id != group.keeper)
    with pytest.raises(quarantine.Refused, match="confirmation"):
        quarantine.quarantine(analysis, {other}, data_dir=data_dir)
    journal = quarantine.quarantine(analysis, {other}, include_similar=True, data_dir=data_dir)
    assert journal["entries"][0]["status"] == "moved"


def test_intentional_group_is_not_raised_again_until_it_changes(folder, data_dir, analysis):
    group, = analysis.groups
    engine.set_ignored(group.id, [m.file.path for m in group.members], data_dir)
    assert engine.run([str(folder)], data_dir=data_dir).groups == []
    (folder / "another.bin").write_bytes((folder / "a.bin").read_bytes())
    assert len(engine.run([str(folder)], data_dir=data_dir).groups) == 1


@pytest.mark.parametrize("path", ["C:\\", os.environ.get("SystemRoot", "C:\\Windows"),
                                  os.environ.get("ProgramFiles", "C:\\Program Files"),
                                  os.environ.get("USERPROFILE", "C:\\Users\\x"), "relative\\folder"])
def test_refuses_dangerous_roots(path):
    with pytest.raises(safety.UnsafePath):
        safety.check_root(path)


@pytest.mark.skipif(os.name != "nt", reason="Windows attributes and junctions")
def test_scan_skips_junctions_and_hidden_files(tmp_path, data_dir):
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.bin").write_bytes(b"x" * 50)
    (root / "a.bin").write_bytes(b"x" * 50)
    (root / "hidden.bin").write_bytes(b"x" * 50)
    subprocess.run(["attrib", "+h", str(root / "hidden.bin")], check=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "link"), str(outside)], check=True,
                   capture_output=True)
    try:
        analysis = engine.run([str(root)], data_dir=data_dir)
        assert [f.rel for f in analysis.result.files] == ["a.bin"]
        assert analysis.result.skipped == {"hidden or system": 1, "link or junction": 1}
    finally:
        os.rmdir(root / "link")  # removes the junction only


def test_hard_links_are_not_counted_as_duplicates(tmp_path, data_dir):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.bin").write_bytes(b"x" * 50)
    os.link(root / "a.bin", root / "b.bin")
    assert engine.run([str(root)], data_dir=data_dir).groups == []


def test_overlapping_roots_scan_each_file_once(folder, data_dir):
    analysis = engine.run([str(folder), str(folder / "sub")], data_dir=data_dir)
    assert len(analysis.result.files) == 5


def test_recycle_uses_recycle_bin_and_only_batch_folders(folder, data_dir, analysis, monkeypatch):
    from twinsift import recyclebin

    sent = []
    monkeypatch.setattr(recyclebin, "send_to_recycle_bin", sent.append)
    journal = quarantine.quarantine(analysis, suggested(analysis), data_dir=data_dir)
    quarantine.recycle(journal["id"], data_dir)
    assert sent == [os.path.join(str(folder), safety.QUARANTINE_NAME, journal["id"])]
