from __future__ import annotations

import sqlite3

import pytest

from bandi.ops_backup import backup_tree


def test_backup_tree_uses_sqlite_backup_and_copies_files(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    db = source / "tasks.db"
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO tasks (name) VALUES ('kept')")
    conn.commit()
    conn.close()
    (source / "tasks.db-wal").write_text("ignored", encoding="utf-8")
    (source / "notes").mkdir()
    (source / "notes" / "run.txt").write_text("hello", encoding="utf-8")

    destination = tmp_path / "backup"
    result = backup_tree(source, destination)

    assert "tasks.db" in result["databases"]
    assert not (destination / "tasks.db-wal").exists()
    assert (destination / "notes" / "run.txt").read_text(encoding="utf-8") == "hello"
    restored = sqlite3.connect(str(destination / "tasks.db"))
    try:
        assert restored.execute("SELECT name FROM tasks").fetchone() == ("kept",)
        assert restored.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        restored.close()


def test_backup_tree_skips_runtime_locks_and_secrets(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "feishu-service.lock").write_text("", encoding="utf-8")
    (source / "service.pid").write_text("123", encoding="utf-8")
    (source / ".env").write_text("SECRET=1", encoding="utf-8")
    (source / "notes.txt").write_text("kept", encoding="utf-8")

    destination = tmp_path / "backup"
    result = backup_tree(source, destination)

    assert not (destination / "feishu-service.lock").exists()
    assert not (destination / "service.pid").exists()
    assert not (destination / ".env").exists()
    assert (destination / "notes.txt").read_text(encoding="utf-8") == "kept"
    assert result["files"] == 1


def test_backup_tree_rejects_destination_inside_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with pytest.raises(ValueError, match="outside source"):
        backup_tree(source, source / "backup")


def test_backup_tree_skips_excluded_paths(tmp_path):
    source = tmp_path / "source"
    (source / "m1").mkdir(parents=True)
    kept = source / "m1" / "m1.db"
    conn = sqlite3.connect(str(kept))
    conn.execute("CREATE TABLE runs (id TEXT)")
    conn.commit()
    conn.close()

    (source / "local-web" / "chrome").mkdir(parents=True)
    skipped_db = source / "local-web" / "chrome" / "cache.db"
    conn = sqlite3.connect(str(skipped_db))
    conn.execute("CREATE TABLE cache (id INTEGER)")
    conn.commit()
    conn.close()
    (source / "release-smoke").mkdir()
    (source / "release-smoke" / "artifact.bin").write_bytes(b"x")

    destination = tmp_path / "backup"
    result = backup_tree(source, destination, excludes=["local-web", "release-smoke"])

    assert result["databases"] == ["m1/m1.db"]
    assert (destination / "m1" / "m1.db").exists()
    assert not (destination / "local-web").exists()
    assert not (destination / "release-smoke").exists()
    assert result["excludes"] == ["local-web", "release-smoke"]
