"""隔离工作区：用 git worktree 给每次自开发开一个临时副本。

主工作区永远不被直接改写；自开发结束后只产出 `changes.patch` 和审查报告，
是否合入由人执行 `git apply` 决定。
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class WorkspaceError(RuntimeError):
    pass


@dataclass
class ChangeSet:
    worktree: str
    base_commit: str
    patch_path: str
    diff_stat: str
    diff_text: str
    changed_files: list[str]

    def to_dict(self) -> dict:
        return {
            "worktree": self.worktree,
            "base_commit": self.base_commit,
            "patch_path": self.patch_path,
            "diff_stat": self.diff_stat,
            "diff_text": self.diff_text,
            "changed_files": self.changed_files,
        }


def _git(root: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout)


def _require_git_repo(root: Path) -> None:
    result = _git(root, "rev-parse", "--is-inside-work-tree")
    if result.returncode != 0 or result.stdout.strip() != "true":
        raise WorkspaceError(f"not a git work tree: {root}")


def create_worktree(root: str | Path, task_id: str, *,
                    base_dir: str | Path | None = None,
                    require_clean: bool = True,
                    hydrate: tuple[str, ...] = ()) -> Path:
    """创建隔离 worktree；hydrate 里的相对路径会从主仓复制进副本。

    复制的是被 .gitignore 忽略、但测试必需的目录（例如本地 Maven）。
    `core.autocrlf=false` 保证冻结契约等按字节校验的文件不被换行转换。
    """
    root_path = Path(root).resolve()
    _require_git_repo(root_path)
    if require_clean:
        status = _git(root_path, "status", "--porcelain")
        if status.returncode != 0:
            raise WorkspaceError(f"git status failed: {status.stderr.strip()}")
        if status.stdout.strip():
            raise WorkspaceError("main worktree is dirty; commit or stash before self-development")
    base = Path(base_dir) if base_dir is not None else root_path / "var" / "selfdev" / "worktrees"
    target = (base / task_id).resolve()
    if target.exists():
        raise WorkspaceError(f"worktree already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    result = _git(root_path, "-c", "core.autocrlf=false", "worktree", "add", "--detach",
                  str(target), "HEAD")
    if result.returncode != 0:
        raise WorkspaceError(f"git worktree add failed: {result.stderr.strip()}")
    for relative in hydrate:
        source = root_path / relative
        destination = target / relative
        if not source.exists() or destination.exists():
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)
    return target


def base_commit(worktree: str | Path) -> str:
    result = _git(Path(worktree), "rev-parse", "HEAD")
    if result.returncode != 0:
        raise WorkspaceError(f"git rev-parse failed: {result.stderr.strip()}")
    return result.stdout.strip()


def capture_changes(worktree: str | Path, *, output_dir: str | Path,
                    max_diff_chars: int = 200_000) -> ChangeSet:
    work = Path(worktree).resolve()
    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    add = _git(work, "add", "-A")
    if add.returncode != 0:
        raise WorkspaceError(f"git add failed: {add.stderr.strip()}")
    stat = _git(work, "diff", "--cached", "--stat")
    names = _git(work, "diff", "--cached", "--name-only")
    text = _git(work, "diff", "--cached", "--no-ext-diff")
    if stat.returncode != 0:
        raise WorkspaceError(f"git diff --stat failed: {stat.stderr.strip()}")
    if names.returncode != 0:
        raise WorkspaceError(f"git diff --name-only failed: {names.stderr.strip()}")
    if text.returncode != 0:
        raise WorkspaceError(f"git diff failed: {text.stderr.strip()}")
    patch = subprocess.run(["git", "-C", str(work), "diff", "--cached", "--binary"],
                           capture_output=True, timeout=120)
    if patch.returncode != 0:
        raise WorkspaceError(f"git diff --binary failed: {patch.stderr.decode('utf-8', 'replace')}")
    patch_path = out / "changes.patch"
    patch_path.write_bytes(patch.stdout)
    changed = [line.strip() for line in names.stdout.splitlines() if line.strip()]
    return ChangeSet(
        worktree=str(work),
        base_commit=base_commit(work),
        patch_path=str(patch_path),
        diff_stat=stat.stdout.strip(),
        diff_text=text.stdout[:max_diff_chars],
        changed_files=changed,
    )


def remove_worktree(root: str | Path, worktree: str | Path, *, force: bool = True) -> None:
    root_path = Path(root).resolve()
    work = Path(worktree).resolve()
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    result = _git(root_path, *args, str(work))
    if result.returncode != 0:
        raise WorkspaceError(f"git worktree remove failed: {result.stderr.strip()}")
    _git(root_path, "worktree", "prune")
