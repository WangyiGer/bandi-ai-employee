"""小臭屋 V2 运维 CLI：配置校验、中断恢复、死信查看/重放、只读指标。

不启动飞书长连接；长连接由 `python -m bandi.feishu.service`（待接）或外部进程负责。
"""

from __future__ import annotations

import argparse
import json
import sys

from . import config
from .dispatch.queue import FileDispatchQueue
from .feishu.outbox import CardOutbox, DeadletterStore
from .feishu.transport import FakeTransport
from .governance.store import GovernanceStore
from .m1client import HttpM1Client, StubM1Client
from .observability import snapshot
from .scheduler.scheduler import PendingStore, Scheduler
from .startup import validate


def _client():
    return HttpM1Client() if config.M1_MODE == "http" else StubM1Client()


def _stack():
    config.ensure_dirs()
    store = GovernanceStore(config.GOVERNANCE_DB)
    queue = FileDispatchQueue(config.QUEUE_ROOT)
    deadletter = DeadletterStore(config.OUTBOX_DB)
    outbox = CardOutbox(FakeTransport(), deadletter)
    pending = PendingStore(config.SCHEDULER_DB)
    scheduler = Scheduler(queue, _client(), None, outbox, store,
                          pool_size=config.POOL_SIZE, pending_store=pending,
                          run_agent=False)
    return store, queue, deadletter, outbox, pending, scheduler


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-ops")
    sub = parser.add_subparsers(dest="command", required=True)

    p_validate = sub.add_parser("validate")
    p_validate.add_argument("--feishu", action="store_true")
    p_validate.add_argument("--model", action="store_true")

    sub.add_parser("recover")
    sub.add_parser("metrics")

    p_dead = sub.add_parser("deadletter")
    p_dead.add_argument("action", choices=["list", "replay"])
    p_dead.add_argument("--id", type=int)

    args = parser.parse_args(argv)

    if args.command == "validate":
        result = validate(require_feishu=args.feishu, require_model=args.model)
        _print(result)
        return 0 if result["ok"] else 1

    if args.command == "recover":
        store, _, _, _, pending, scheduler = _stack()
        try:
            _print(scheduler.recover_interrupted())
        finally:
            pending.close()
            store.close()
        return 0

    if args.command == "metrics":
        store, queue, deadletter, _, pending, _ = _stack()
        try:
            _print(snapshot(queue, deadletter, store))
        finally:
            pending.close()
            deadletter.close()
            store.close()
        return 0

    if args.command == "deadletter":
        _, _, deadletter, outbox, pending, _ = _stack()
        try:
            if args.action == "list":
                _print(deadletter.list())
                return 0
            if args.id is None:
                print("--id is required for replay", file=sys.stderr)
                return 2
            _print({"replayed": outbox.replay(args.id)})
        finally:
            pending.close()
            deadletter.close()
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
