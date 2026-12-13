"""SQLite 一致性备份：数据库用 backup API，其他文件按相对路径复制。

`tools/backup.ps1` 在服务运行时调用本模块；不要直接压缩 live 的 .db/-wal/-shm。
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import sqlite3
from pathlib import Path


def _excluded(relative: Path, patterns: list[str]) -> bool:
    """按路径片段或相对路径匹配排除项，避免备份浏览器缓存/测试产物。"""
    text = relative.as_posix()
    for pattern in patterns:
        if any(fnmatch.fnmatch(part, pattern) for part in relative.parts):
            return True
        if fnmatch.fnmatch(text, pattern):
            return True
    return False


def _backup_db(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    uri = "file:" + source.as_posix() + "?mode=ro"
    src = sqlite3.connect(uri, uri=True)
    dst = sqlite3.connect(str(target))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def backup_tree(source: str | Path, destination: str | Path,
                excludes: list[str] | None = None) -> dict:
    source_path = Path(source).resolve()
    destination_path = Path(destination).resolve()
    if not source_path.is_dir():
        raise ValueError(f"source is not a directory: {source_path}")
    if destination_path == source_path or source_path in destination_path.parents:
        raise ValueError("destination must be outside source to avoid recursive backup")
    if destination_path.exists() and any(destination_path.iterdir()):
        raise ValueError(f"destination is not empty: {destination_path}")
    destination_path.mkdir(parents=True, exist_ok=True)
    patterns = [item.strip() for item in (excludes or []) if item.strip()]

    files: list[str] = []
    databases: list[str] = []
    skipped = 0
    for current, dirs, names in os.walk(source_path):
        current_path = Path(current)
        relative_dir = current_path.relative_to(source_path)
        dirs[:] = sorted(
            name for name in dirs
            if not _excluded(relative_dir / name, patterns)
        )
        for name in sorted(names):
            path = current_path / name
            relative = path.relative_to(source_path)
            if _excluded(relative, patterns):
                skipped += 1
                continue
            if path.name.endswith(("-wal", "-shm", "-journal")):
                continue
            # 锁文件会被运行中的服务独占打开，CopyFile2 会返回 WinError 6；
            # .env 含凭据，不允许进入备份包。
            if path.name.endswith((".lock", ".pid")) or path.name == ".env" or path.name.startswith(".env."):
                skipped += 1
                continue
            target = destination_path / relative
            if path.suffix == ".db":
                try:
                    _backup_db(path, target)
                except sqlite3.Error as exc:
                    raise RuntimeError(f"backup failed for {relative}: {exc}") from exc
                databases.append(relative.as_posix())
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
                files.append(relative.as_posix())
    return {
        "source": str(source_path),
        "destination": str(destination_path),
        "databases": databases,
        "files": len(files),
        "skipped": skipped,
        "excludes": patterns,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-ops-backup")
    parser.add_argument("--source", required=True)
    parser.add_argument("--destination", required=True)
    parser.add_argument("--exclude", action="append", default=[],
                        help="排除的路径片段或相对路径，可重复")
    args = parser.parse_args(argv)
    result = backup_tree(args.source, args.destination, excludes=args.exclude)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
