"""Tests for pre-write snapshots and single-step restore (B-01)."""

from __future__ import annotations

import pytest

from gwb.files import history
from gwb.files.access import PathGuard, sensitive_paths
from gwb.files.edit import edit_file
from gwb.files.paths import PathError
from gwb.files.write import write_file


def test_overwrite_snapshot_matches_original_bytes_and_restores(tmp_path):
    cfg = tmp_path / "cfg"
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "notes.txt"
    original_bytes = b"\xef\xbb\xbfhello\r\nworld\r\n"
    target.write_bytes(original_bytes)

    write_file(
        str(target),
        "new content",
        overwrite=True,
        append=False,
        before_write=lambda p: history.record_snapshot(p, "s1", "write_file", base_dir=cfg),
    )
    assert target.read_text(encoding="utf-8") == "new content"

    entries = history.list_snapshots("s1", base_dir=cfg)
    assert len(entries) == 1
    snap = entries[0]
    assert snap.existed is True
    assert (snap.entry_dir / "original.bin").read_bytes() == original_bytes

    guard = PathGuard([str(ws)], sensitive_paths(cfg))
    msg = history.restore_snapshot(snap.id, guard=guard, base_dir=cfg)
    assert "restored" in msg
    assert target.read_bytes() == original_bytes

    # Restoring also creates a reversible 'restore' snapshot.
    entries_after = history.list_snapshots("s1", base_dir=cfg)
    assert len(entries_after) == 2
    assert entries_after[0].operation == "restore"


def test_edit_then_restore_reverts_to_pre_edit(tmp_path):
    cfg = tmp_path / "cfg"
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "app.py"
    target.write_text("x = 1\ny = 2\n", encoding="utf-8")

    edit_file(
        str(target),
        "x = 1",
        "x = 99",
        replace_all=False,
        before_write=lambda p: history.record_snapshot(p, "s1", "edit_file", base_dir=cfg),
    )
    assert "x = 99" in target.read_text(encoding="utf-8")

    snap = history.list_snapshots("s1", base_dir=cfg)[0]
    history.restore_snapshot(snap.id, base_dir=cfg)
    assert target.read_text(encoding="utf-8") == "x = 1\ny = 2\n"


def test_new_file_restore_deletes_created_file(tmp_path):
    cfg = tmp_path / "cfg"
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "created.txt"
    assert not target.exists()

    write_file(
        str(target),
        "brand new",
        overwrite=False,
        append=False,
        before_write=lambda p: history.record_snapshot(p, "s1", "write_file", base_dir=cfg),
    )
    assert target.exists()

    snap = history.list_snapshots("s1", base_dir=cfg)[0]
    assert snap.existed is False
    msg = history.restore_snapshot(snap.id, base_dir=cfg)
    assert "removed" in msg
    assert not target.exists()


def test_retention_prunes_oldest_without_touching_original(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "data.txt"
    target.write_text("live", encoding="utf-8")

    monkeypatch.setattr(history, "MAX_ENTRIES_PER_SESSION", 3)
    for i in range(5):
        target.write_text(f"v{i}", encoding="utf-8")
        history.record_snapshot(str(target), "s1", "write_file", base_dir=cfg)

    entries = history.list_snapshots("s1", base_dir=cfg)
    assert len(entries) == 3
    assert [e.seq for e in entries] == [5, 4, 3]
    assert target.read_text(encoding="utf-8") == "v4"


def test_retention_prunes_by_byte_cap(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "big.bin"

    monkeypatch.setattr(history, "MAX_BYTES_PER_SESSION", 1500)
    for i in range(3):
        target.write_bytes(b"x" * 600)
        history.record_snapshot(str(target), "s1", "write_file", base_dir=cfg)

    entries = history.list_snapshots("s1", base_dir=cfg)
    assert len(entries) < 3
    assert entries[0].seq == 3


def test_snapshot_paths_rejected_by_path_guard(tmp_path):
    cfg = tmp_path / "cfg"
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "a.txt"
    target.write_text("hi", encoding="utf-8")
    snap = history.record_snapshot(str(target), "s1", "write_file", base_dir=cfg)

    # Even if cfg were inside ws or beside it, PathGuard blocks sensitive cfg/history.
    guard = PathGuard([str(ws), str(cfg)], sensitive_paths(cfg))
    with pytest.raises(PathError):
        guard.resolve_read(str(snap.entry_dir / "original.bin"))
    with pytest.raises(PathError):
        guard.resolve_write(str(snap.entry_dir / "manifest.json"))


def test_sessions_cannot_see_each_others_snapshots(tmp_path):
    cfg = tmp_path / "cfg"
    ws = tmp_path / "ws"
    ws.mkdir()
    f1 = ws / "f1.txt"
    f2 = ws / "f2.txt"
    f1.write_text("1", encoding="utf-8")
    f2.write_text("2", encoding="utf-8")

    history.record_snapshot(str(f1), "sess_a", "write_file", base_dir=cfg)
    history.record_snapshot(str(f2), "sess_b", "write_file", base_dir=cfg)

    a_list = history.list_snapshots("sess_a", base_dir=cfg)
    b_list = history.list_snapshots("sess_b", base_dir=cfg)
    assert len(a_list) == 1 and a_list[0].path == str(f1)
    assert len(b_list) == 1 and b_list[0].path == str(f2)
