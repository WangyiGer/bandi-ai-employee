"""CLI：自审查 / 自开发。

示例：
  python -m bandi.selfdev review --root E:\\Ai员工
  python -m bandi.selfdev review --no-tests --json
  python -m bandi.selfdev develop --requirement "给健康检查补一个测试" --model qwen3:4b --m1-mode http
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .. import config
from .agent import run_selfdev
from .review import review_repository, write_report


def _review(args) -> int:
    report = review_repository(args.root, run_tests=not args.no_tests, timeout=args.timeout)
    if args.out:
        write_report(report, args.out)
    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(report.to_markdown())
    return 0 if report.ok else 1


def _develop(args) -> int:
    result = run_selfdev(
        requirement=args.requirement, root=args.root, model=args.model,
        base_url=args.base_url, m1_mode=args.m1_mode, max_turns=args.max_turns,
        max_history_chars=args.max_history_chars, max_output_chars=args.max_output_chars,
        run_tests=not args.no_tests, timeout=args.timeout,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "succeeded" else 1


def _worktrees(args) -> int:
    root = Path(args.root).resolve()
    import subprocess
    result = subprocess.run(["git", "-C", str(root), "worktree", "list", "--porcelain"],
                            capture_output=True, text=True, encoding="utf-8")
    print(result.stdout)
    return 0 if result.returncode == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-selfdev")
    sub = parser.add_subparsers(dest="command", required=True)

    review = sub.add_parser("review", help="审查当前仓库")
    review.add_argument("--root", default=str(config.ROOT))
    review.add_argument("--no-tests", action="store_true", help="只做静态检查，不跑 pytest/mvn")
    review.add_argument("--json", action="store_true", help="输出 JSON 而不是 Markdown")
    review.add_argument("--out", default="", help="报告输出目录")
    review.add_argument("--timeout", type=float, default=180)
    review.set_defaults(func=_review)

    develop = sub.add_parser("develop", help="在隔离 worktree 中做一次自开发")
    develop.add_argument("--requirement", required=True)
    develop.add_argument("--root", default=str(config.ROOT))
    develop.add_argument("--model", default="qwen3:4b")
    develop.add_argument("--base-url", default="http://127.0.0.1:11434/v1")
    develop.add_argument("--m1-mode", choices=["stub", "http"], default=config.M1_MODE)
    develop.add_argument("--max-turns", type=int, default=12)
    develop.add_argument("--max-history-chars", type=int, default=6_000)
    develop.add_argument("--max-output-chars", type=int, default=3_000)
    develop.add_argument("--no-tests", action="store_true")
    develop.add_argument("--timeout", type=float, default=180)
    develop.set_defaults(func=_develop)

    worktrees = sub.add_parser("worktrees", help="列出隔离 worktree")
    worktrees.add_argument("--root", default=str(config.ROOT))
    worktrees.set_defaults(func=_worktrees)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
