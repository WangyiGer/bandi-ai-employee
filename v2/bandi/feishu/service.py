"""生产进程入口（v1）：飞书长连接 + 调度循环 + M1 HTTP。

当前 worker 仍使用确定性 scenario；真实 DeepSeek worker 通过 `worker.runner`
以库方式接入，调度器尚未切换，需在 M3 完成审批恢复后再启用。
"""

from __future__ import annotations

import argparse
import logging
import os
import threading
import time

from .. import config
from ..dispatch.queue import FileDispatchQueue
from ..errors import NotWiredError
from ..governance.gate import GovernanceGate
from ..governance.store import GovernanceStore
from ..ledger import JsonlLedger
from ..local_agent import run_task
from ..m1client import HttpM1Client
from ..scheduler.scheduler import PendingStore, Scheduler
from ..startup import validate
from ..worker.providers.base import ProviderError
from ..worker.providers.factory import build_provider
from .dedup import EventDedup
from .gateway import FeishuGateway
from .outbox import CardOutbox, DeadletterStore
from .transport import LarkTransport

logger = logging.getLogger("bandi.service")


def build_service():
    config.ensure_dirs()
    client = HttpM1Client()
    store = GovernanceStore(config.GOVERNANCE_DB)
    queue = FileDispatchQueue(config.QUEUE_ROOT)
    dedup = EventDedup(JsonlLedger(config.DEDUP_LEDGER, max_bytes=config.DEDUP_MAX_BYTES))
    transport = LarkTransport()
    deadletter = DeadletterStore(config.OUTBOX_DB)
    outbox = CardOutbox(transport, deadletter)
    pending = PendingStore(config.SCHEDULER_DB)
    scheduler = Scheduler(queue, client, GovernanceGate(store), outbox, store,
                          pool_size=config.POOL_SIZE, pending_store=pending,
                          run_agent=True)
    gateway = FeishuGateway(queue, GovernanceGate(store), dedup, outbox,
                            client=client, scheduler=scheduler)
    agent_provider_name = os.environ.get("FEISHU_AGENT_PROVIDER", "").strip()
    if agent_provider_name:
        agent_model = os.environ.get("FEISHU_AGENT_MODEL", "deepseek-chat")
        agent_base_url = os.environ.get("FEISHU_AGENT_BASE_URL", "https://api.deepseek.com")
        agent_key_env = os.environ.get("FEISHU_AGENT_API_KEY_ENV", "OPENAI_API_KEY")
        agent_timeout = float(os.environ.get("FEISHU_AGENT_TIMEOUT", "180"))
        agent_max_turns = int(os.environ.get("FEISHU_AGENT_MAX_TURNS", "12"))
        provider = build_provider(
            agent_provider_name, model=agent_model, base_url=agent_base_url,
            timeout=agent_timeout, api_key_env=agent_key_env,
        )
        gateway.enable_agent(
            agent_runner=run_task, agent_provider=provider, agent_model=agent_model,
            agent_base_url=agent_base_url, agent_max_turns=agent_max_turns,
        )
        logger.info("feishu agent mode enabled: provider=%s model=%s",
                    agent_provider_name, agent_model)
    return client, store, queue, dedup, outbox, pending, scheduler, gateway


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-service")
    parser.add_argument("--check", action="store_true", help="只校验配置，不连接飞书")
    parser.add_argument("--tick-interval", type=float, default=1.0)
    args = parser.parse_args(argv)

    result = validate(require_feishu=True, require_model=False)
    if not result["ok"]:
        for error in result["errors"]:
            logger.error("config: %s", error)
        return 1
    if args.check:
        print("config ok")
        return 0

    client = None
    store = queue = pending = scheduler = outbox = None
    try:
        client, store, queue, _, outbox, pending, scheduler, gateway = build_service()
        recovery = scheduler.recover_interrupted()
        logger.info("recovered: %s", recovery)
        stop = threading.Event()

        def tick_loop():
            while not stop.wait(args.tick_interval):
                try:
                    scheduler.tick()
                except Exception:  # noqa: BLE001
                    logger.exception("scheduler tick failed")

        worker = threading.Thread(target=tick_loop, name="bandi-scheduler", daemon=True)
        worker.start()
        try:
            gateway.run_long_connection()
        finally:
            stop.set()
            worker.join(timeout=5)
        return 0
    except ProviderError as exc:
        logger.error("provider: %s", exc)
        return 2
    except NotWiredError as exc:
        logger.error("not wired: %s", exc)
        return 2
    finally:
        if scheduler is not None:
            scheduler.pending.close()
        if store is not None:
            store.close()
        if outbox is not None:
            outbox.store.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    raise SystemExit(main())
