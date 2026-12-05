"""SQLite 一致性备份：数据库用 backup API，其他文件按相对路径复制。

`tools/backup.ps1` 在服务运行时调用本模块；不要直接压缩 live 的 .db/-wal/-shm。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
from pathlib import Path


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


def backup_tree(source: str | Path, destination: str | Path) -> dict:
    source_path = Path(source).resolve()
    destination_path = Path(destination).resolve()
    if not source_path.is_dir():
        raise ValueError(f"source is not a directory: {source_path}")
    if destination_path == source_path or source_path in destination_path.parents:
        raise ValueError("destination must be outside source to avoid recursive backup")
    if destination_path.exists() and any(destination_path.iterdir()):
        raise ValueError(f"destination is not empty: {destination_path}")
    destination_path.mkdir(parents=True, exist_ok=True)

    files: list[str] = []
    databases: list[str] = []
    for path in sorted(source_path.rglob("*")):
        if not path.is_file():
            continue
        if path.name.endswith(("-wal", "-shm", "-journal")):
            continue
        relative = path.relative_to(source_path)
        target = destination_path / relative
        if path.suffix == ".db":
            _backup_db(path, target)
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
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-ops-backup")
    parser.add_argument("--source", required=True)
    parser.add_argument("--destination", required=True)
    args = parser.parse_args(argv)
    result = backup_tree(args.source, args.destination)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
