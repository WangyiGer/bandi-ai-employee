"""`python -m bandi.eval`：跑 20 个 agent 任务，输出 pass^k 报告。"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from .. import config
from ..m1client import HttpM1Client, StubM1Client
from ..worker.providers.factory import build_provider, probe_provider
from .cases import load_cases
from .golden import append_failures
from .runner import run_suite


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    os.replace(temp, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-eval", description="小臭屋 agent 评测集")
    parser.add_argument("--provider", choices=["ollama", "openai"], default="ollama")
    parser.add_argument("--model", default="qwen3-gpu:latest")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--api-key-env", default="OPENAI_API_KEY")
    parser.add_argument("--model-timeout", type=float, default=180.0)
    parser.add_argument("--m1-mode", choices=["stub", "http"], default="http")
    parser.add_argument("--m1-url", default=config.M1_URL)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--budget", type=int, default=200_000)
    parser.add_argument("--case", action="append", default=[], help="只跑指定 case，可重复")
    parser.add_argument("--out", default="")
    parser.add_argument("--work-root", default="")
    parser.add_argument("--infra-retries", type=int, default=2,
                        help="模型/网络 provider_error 的额外重试次数")
    parser.add_argument("--golden", default="",
                        help="失败样本 JSONL 路径；默认 var/eval/golden.jsonl")
    parser.add_argument("--no-golden", action="store_true", help="不登记失败样本")
    parser.add_argument("--min-pass-rate", type=float, default=0.0,
                        help="低于该 pass^k 比例时退出码为 1；nightly 建议 0.9")
    parser.add_argument("--list", action="store_true", help="只列出 case")
    args = parser.parse_args(argv)

    cases = load_cases()
    if args.list:
        for case in cases:
            print(f"{case['id']}\t{case['category']}\t{case['prompt']}")
        return 0

    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    out = Path(args.out) if args.out else config.VAR / "eval" / f"{stamp}.json"
    work_root = Path(args.work_root) if args.work_root else config.VAR / "eval" / "runs" / stamp
    provider = build_provider(
        args.provider, model=args.model, base_url=args.base_url,
        timeout=args.model_timeout, api_key_env=args.api_key_env,
    )
    ready, probe_error = probe_provider(provider)
    if not ready:
        print(json.dumps({"error": "provider_not_ready", "detail": probe_error},
                         ensure_ascii=False))
        return 2

    if args.m1_mode == "http":
        client = HttpM1Client(base_url=args.m1_url)
        try:
            health = client.health()
        except Exception as exc:  # noqa: BLE001 - 评测入口要给出明确失败
            print(json.dumps({"error": "m1_not_ready", "detail": str(exc)}, ensure_ascii=False))
            return 2
        if health.get("status") != "ok":
            print(json.dumps({"error": "m1_not_ready", "health": health}, ensure_ascii=False))
            return 2
    else:
        client = StubM1Client()

    def progress(row: dict) -> None:
        print(json.dumps({"case": row["case_id"], "trial": row["trial"],
                          "pass": row["pass"], "status": row["status"],
                          "reason": row.get("reason", ""),
                          "error": row.get("error", "")}, ensure_ascii=False), flush=True)

    report = run_suite(
        provider=provider,
        trials=args.trials,
        case_ids=args.case or None,
        client=client,
        work_root=work_root,
        budget=args.budget,
        timeout=args.model_timeout,
        infra_retries=max(0, args.infra_retries),
        on_trial=progress,
    )
    report["m1_mode"] = args.m1_mode
    report["m1_url"] = args.m1_url if args.m1_mode == "http" else "stub"
    if not args.no_golden:
        golden_path = Path(args.golden) if args.golden else config.VAR / "eval" / "golden.jsonl"
        report["golden"] = append_failures(report, golden_path)
    report["verdict"] = ("pass" if report["summary"]["pass_power_k_rate"] >= args.min_pass_rate
                         else "fail")
    _write(out, report)
    print(json.dumps({"out": str(out), "verdict": report["verdict"],
                      "summary": report["summary"]}, ensure_ascii=False))
    return 0 if report["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
