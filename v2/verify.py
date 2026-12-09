"""两级验收：runtime 4 项 + policy 5 项；可离线、可重复执行。"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
V2 = ROOT / "v2"
sys.path.insert(0, str(V2))

from bandi import config  # noqa: E402
from bandi.dispatch.queue import FileDispatchQueue  # noqa: E402
from bandi.feishu.dedup import EventDedup  # noqa: E402
from bandi.feishu.gateway import FeishuGateway  # noqa: E402
from bandi.feishu.outbox import CardOutbox, DeadletterStore  # noqa: E402
from bandi.feishu.transport import FakeTransport  # noqa: E402
from bandi.governance.gate import GovernanceGate  # noqa: E402
from bandi.governance.store import GovernanceStore  # noqa: E402
from bandi.ledger import JsonlLedger  # noqa: E402
from bandi.m1client import HttpM1Client  # noqa: E402
from bandi.scheduler.scheduler import PendingStore, Scheduler  # noqa: E402
from bandi.worker.tools.executor import ToolExecutor  # noqa: E402

CST = timezone(timedelta(hours=8))
M1_JAR = ROOT / "m1" / "target" / "m1.jar"
VERIFY_DIR = ROOT / "var" / "verify"


class VerifyError(RuntimeError):
    pass


def _mvn(root: Path) -> str:
    local = root / "tools" / "apache-maven-3.9.9" / "bin" / "mvn.cmd"
    if local.exists():
        return str(local)
    found = shutil.which("mvn")
    if not found:
        raise VerifyError("Maven not found")
    return found


def _java_home() -> str | None:
    if os.environ.get("JAVA_HOME"):
        return os.environ["JAVA_HOME"]
    javac = shutil.which("javac")
    return str(Path(javac).resolve().parent.parent) if javac else None


def ensure_jar() -> Path:
    if M1_JAR.exists():
        return M1_JAR
    mvn = _mvn(ROOT)
    command = [mvn, "-B", "-q", "-DskipTests", "package"]
    if mvn.lower().endswith((".cmd", ".bat")):
        command = ["cmd", "/c", *command]
    env = dict(os.environ)
    java_home = _java_home()
    if java_home:
        env["JAVA_HOME"] = java_home
    completed = subprocess.run(command, cwd=str(ROOT / "m1"), env=env,
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
    if completed.returncode != 0 or not M1_JAR.exists():
        raise VerifyError("cannot build m1 jar: " + (completed.stderr or completed.stdout)[-500:])
    return M1_JAR


def _free_port() -> int:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stop_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                       capture_output=True, text=True)
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def start_m1(port: int | None, data_dir: Path) -> tuple[subprocess.Popen | None, str, str]:
    external = os.environ.get("BANDI_M1_URL")
    external_token = os.environ.get("BANDI_M1_TOKEN", "").strip()
    if external:
        try:
            HttpM1Client(external, timeout=2, token=external_token).health()
            return None, external.rstrip("/"), external_token
        except Exception:  # noqa: BLE001
            pass
    jar = ensure_jar()
    java = shutil.which("java")
    if not java:
        raise VerifyError("java not found")
    data_dir.mkdir(parents=True, exist_ok=True)
    VERIFY_DIR.mkdir(parents=True, exist_ok=True)
    port = port or _free_port()
    log_path = VERIFY_DIR / f"m1-{port}.log"
    log = log_path.open("a", encoding="utf-8")
    token = external_token or secrets.token_hex(16)
    env = dict(os.environ)
    env["BANDI_M1_TOKEN"] = token
    process = subprocess.Popen(
        [java, "-jar", str(jar), "--port", str(port), "--data", str(data_dir),
         "--contracts", str(config.CONTRACT_ROOT)],
        cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        if process.poll() is not None:
            raise VerifyError(f"M1 exited early with {process.returncode}; see {log_path}")
        try:
            HttpM1Client(base, timeout=1, token=token).health()
            return process, base, token
        except Exception:  # noqa: BLE001
            time.sleep(0.25)
    _stop_process(process)
    raise VerifyError(f"M1 did not become healthy; see {log_path}")


def feishu_event(event_id: str, text: str, chat_id: str = "oc_verify") -> dict:
    return {
        "schema": "2.0",
        "header": {"event_id": event_id, "event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_verify_owner"}},
            "message": {"chat_id": chat_id, "message_type": "text",
                        "content": json.dumps({"text": text}, ensure_ascii=False)},
        },
    }


def build_stack(base_url: str, work: Path, token: str = ""):
    work.mkdir(parents=True, exist_ok=True)
    (work / "README.md").write_text("verify workspace\n", encoding="utf-8")
    client = HttpM1Client(base_url, token=token)
    store = GovernanceStore(work / "governance.db")
    queue = FileDispatchQueue(work / "queue")
    ledger = JsonlLedger(work / "dedup.jsonl", max_bytes=config.DEDUP_MAX_BYTES)
    dedup = EventDedup(ledger)
    outbox_store = DeadletterStore(work / "outbox.db")
    outbox = CardOutbox(FakeTransport(), outbox_store)
    pending = PendingStore(work / "scheduler.db")
    gate = GovernanceGate(store)
    executor = ToolExecutor(work, allow=["README.md", "var/v2"], deny=[".git"])
    scheduler = Scheduler(queue, client, gate, outbox, store, pool_size=2,
                          pending_store=pending, run_agent=True, executor=executor)
    gateway = FeishuGateway(queue, gate, dedup, outbox, client=client, scheduler=scheduler)
    return client, store, queue, dedup, outbox, scheduler, gateway, pending


def _run_id_for(queue: FileDispatchQueue, dispatch_id: str) -> str:
    payload = queue.find(dispatch_id)
    if not payload:
        raise VerifyError(f"dispatch not found: {dispatch_id}")
    run_id = (payload.get("_queue") or {}).get("run_id")
    if not run_id:
        raise VerifyError(f"dispatch has no run id: {dispatch_id}")
    return str(run_id)


def runtime_checks(base_url: str, work: Path, token: str = "") -> list[dict]:
    client, store, queue, dedup, outbox, scheduler, gateway, pending = build_stack(
        base_url, work, token)
    checks: list[dict] = []
    try:
        health = client.health()
        checks.append({"name": "health", "passed": health.get("status") == "ok",
                       "detail": health})

        first = gateway.handle_message_event(feishu_event("evt-runtime-0001", "修复登录页的报错"))
        scheduler.tick()
        run_id = _run_id_for(queue, first["dispatch_id"])
        view = client.get_run(run_id)
        audit = client.audit(run_id)
        checks.append({"name": "full_flow", "passed": view.get("status") == "succeeded" and audit.get("ok"),
                       "detail": {"run_id": run_id, "status": view.get("status"),
                                  "audit_ok": audit.get("ok")}})

        duplicate = gateway.handle_message_event(feishu_event("evt-runtime-0001", "修复登录页的报错"))
        scheduler.tick()
        done = len(list((work / "queue" / "done").glob("*.json")))
        checks.append({"name": "duplicate_delivery", "passed": duplicate.get("dup") is True and done == 1,
                       "detail": {"dup": duplicate.get("dup"), "done": done}})

        denied = gateway.handle_message_event(feishu_event("evt-runtime-0002", "删掉旧日志"))
        scheduler.tick()
        payload = queue.find(denied["dispatch_id"])
        approval_id = str((payload.get("_queue") or {}).get("approval_id"))
        run_id = _run_id_for(queue, denied["dispatch_id"])
        waiting = client.get_run(run_id)
        resolution = client.resolve_approval(
            run_id, approval_id, "denied", "ou_verify_owner", f"verify-deny-{run_id}")
        scheduler.on_approval_resolved(run_id, approval_id, "denied", "ou_verify_owner")
        final = client.get_run(run_id)
        checks.append({"name": "approval_denied_zero_side_effect",
                       "passed": waiting.get("status") == "waiting_approval"
                       and final.get("status") == "cancelled"
                       and resolution.get("side_effects") == 0,
                       "detail": {"waiting": waiting.get("status"), "final": final.get("status"),
                                  "side_effects": resolution.get("side_effects")}})
        return checks
    finally:
        pending.close()
        store.close()
        outbox.store.close()


def _read_tree(path: Path, suffix: str) -> list[Path]:
    return sorted(path.rglob(f"*{suffix}")) if path.exists() else []


def policy_checks() -> list[dict]:
    checks: list[dict] = []
    java_files = _read_tree(ROOT / "m1" / "src" / "main" / "java", ".java")
    status_writers = [path.relative_to(ROOT).as_posix() for path in java_files
                      if "UPDATE runs SET status" in path.read_text(encoding="utf-8")]
    checks.append({"name": "R1_single_state_machine",
                   "passed": len(status_writers) == 1 and status_writers[0].endswith("RunRepository.java"),
                   "detail": {"writers": status_writers}})

    offenders = []
    for path in _read_tree(ROOT / "v2" / "bandi", ".py"):
        relative = path.relative_to(ROOT / "v2" / "bandi").as_posix()
        if path.name == "m1client.py" or relative.startswith("worker/providers/") or relative.startswith("worker/tools/"):
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"urllib\.request|http\.client|requests\.(get|post|put|delete)", text):
            offenders.append(path.relative_to(ROOT).as_posix())
    checks.append({"name": "R2_single_m1_entry", "passed": not offenders,
                   "detail": {"offenders": offenders}})

    reason = (ROOT / "v2" / "bandi" / "worker" / "reason.py").read_text(encoding="utf-8")
    runtime = (ROOT / "v2" / "bandi" / "worker" / "runtime.py").read_text(encoding="utf-8")
    r6_ok = ("outcome_for_reason(reason_kind)" in runtime
             and "if completed.stderr" not in runtime
             and "if result.stderr" not in runtime
             and "completed.returncode ==" not in runtime
             and "result.returncode ==" not in runtime)
    checks.append({"name": "R6_turn_end_only", "passed": r6_ok,
                   "detail": {"reason_is_pure_mapping": "REASON_OUTCOME" in reason,
                              "runtime_uses_turn_end": "outcome_for_reason(reason_kind)" in runtime}})

    results = sorted((ROOT / ".handoff").glob("RESULT-*.md"))
    receipts_ok = bool(results)
    missing = []
    for path in results:
        text = path.read_text(encoding="utf-8")
        for heading in ("改动文件", "测试", "花费"):
            if heading not in text:
                missing.append(f"{path.name}:{heading}")
                receipts_ok = False
    checks.append({"name": "receipts", "passed": receipts_ok,
                   "detail": {"results": [p.name for p in results], "missing": missing}})

    from delivery_gate import _scannable_files, scan_secrets_in_text  # noqa: PLC0415

    hits = []
    for path in _scannable_files(ROOT, []):
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (UnicodeDecodeError, OSError):
            continue
        for line in scan_secrets_in_text(text):
            hits.append(f"{path.relative_to(ROOT).as_posix()}:{line}")
    checks.append({"name": "touchstone_zero_secret", "passed": not hits,
                   "detail": {"hits": hits}})
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="小臭屋两级验收")
    parser.add_argument("--level", choices=["all", "runtime", "policy"], default="all")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args(argv)

    VERIFY_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(CST).strftime("%Y%m%d-%H%M%S")
    work = VERIFY_DIR / f"run-{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    result = {
        "level": args.level,
        "offline": args.offline,
        "machine": os.environ.get("COMPUTERNAME", "unknown"),
        "when": datetime.now(CST).isoformat(timespec="seconds"),
        "runtime": {"passed": 0, "total": 0, "checks": []},
        "policy": {"passed": 0, "total": 0, "checks": []},
        "touchstone": {"hits": 0},
    }
    process = None
    exit_code = 0
    try:
        if args.level in ("all", "runtime"):
            configured = os.environ.get("BANDI_VERIFY_M1_PORT")
            port = int(configured) if configured else 0
            process, base_url, token = start_m1(port, work / "m1")
            checks = runtime_checks(base_url, work / "v2", token)
            passed = sum(1 for check in checks if check["passed"])
            result["runtime"] = {"passed": passed, "total": len(checks), "checks": checks}
            if passed != len(checks):
                exit_code = 1
        if args.level in ("all", "policy"):
            checks = policy_checks()
            passed = sum(1 for check in checks if check["passed"])
            result["policy"] = {"passed": passed, "total": len(checks), "checks": checks}
            touchstone = next((check for check in checks if check["name"] == "touchstone_zero_secret"), None)
            if touchstone:
                result["touchstone"] = {"hits": len(touchstone["detail"].get("hits", []))}
            if passed != len(checks):
                exit_code = 1
        result["exit_code"] = exit_code
        (VERIFY_DIR / f"verify-{stamp}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8", newline="\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return exit_code
    except Exception as exc:  # noqa: BLE001
        result["exit_code"] = 2
        result["error"] = f"{type(exc).__name__}: {exc}"
        (VERIFY_DIR / f"verify-{stamp}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2
    finally:
        if process is not None:
            _stop_process(process)


if __name__ == "__main__":
    raise SystemExit(main())
