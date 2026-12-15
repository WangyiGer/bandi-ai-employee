"""生产进程入口（v1）：飞书长连接 + 调度循环 + M1 HTTP。

当前 worker 使用确定性 scenario，但工具副作用由真实 ToolExecutor 执行；
真实模型 worker 通过 `worker.runner` 以库方式接入，调度器可在后续替换。
"""

from __future__ import annotations

import argparse
import json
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
from ..local_web import LocalTaskService
from ..m1client import HttpM1Client
from ..scheduler.scheduler import PendingStore, Scheduler
from ..startup import validate
from ..worker.providers.base import ProviderError
from ..worker.providers.factory import build_provider
from ..worker.agent_worker import AgentWorker
from ..worker.tools.executor import ToolExecutor
from .dedup import EventDedup
from .gateway import FeishuGateway
from .instance_lock import AlreadyRunning, InstanceLock
from .log_quiet import install as install_log_quiet
from .outbox import CardOutbox, DeadletterStore
from .transport import LarkTransport

logger = logging.getLogger("bandi.service")


def write_heartbeat(path) -> None:
    """刷新服务心跳；本地控制台用它区分“进程活着”和“长连接真的在线”。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": os.getpid(), "ts": time.time()}),
                    encoding="utf-8")


def heartbeat_loop(path, stop: threading.Event, interval: float = 5.0) -> None:
    while not stop.is_set():
        try:
            write_heartbeat(path)
        except OSError:
            logger.warning("cannot write feishu heartbeat: %s", path)
        stop.wait(interval)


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
    scheduler_executor = ToolExecutor(
        config.ROOT,
        allow=["README.md", "var/v2"],
        deny=[".git"],
        command_allow=set(),
        timeout=30,
    )
    agent_provider_name = os.environ.get("FEISHU_AGENT_PROVIDER", "").strip()
    agent_model = os.environ.get("FEISHU_AGENT_MODEL", "deepseek-chat")
    agent_base_url = os.environ.get("FEISHU_AGENT_BASE_URL", "https://api.deepseek.com")
    agent_key_env = os.environ.get("FEISHU_AGENT_API_KEY_ENV", "OPENAI_API_KEY")
    agent_timeout = float(os.environ.get("FEISHU_AGENT_TIMEOUT", "180"))
    agent_max_turns = int(os.environ.get("FEISHU_AGENT_MAX_TURNS", "12"))
    agent_provider = None
    scheduler_agent = None
    if agent_provider_name:
        agent_provider = build_provider(
            agent_provider_name, model=agent_model, base_url=agent_base_url,
            timeout=agent_timeout, api_key_env=agent_key_env,
        )
        if os.environ.get("BANDI_SCHEDULER_AGENT", "").strip().lower() in ("1", "true", "yes"):
            scheduler_provider = build_provider(
                agent_provider_name, model=agent_model, base_url=agent_base_url,
                timeout=agent_timeout, api_key_env=agent_key_env,
            )
            scheduler_agent = AgentWorker(
                scheduler_provider, root=config.ROOT, max_turns=agent_max_turns,
                timeout=agent_timeout,
            )
    elif os.environ.get("BANDI_SCHEDULER_AGENT", "").strip().lower() in ("1", "true", "yes"):
        raise NotWiredError(
            "BANDI_SCHEDULER_AGENT=1 requires FEISHU_AGENT_PROVIDER and a provider config")
    scheduler = Scheduler(queue, client, GovernanceGate(store), outbox, store,
                          pool_size=config.POOL_SIZE, pending_store=pending,
                          run_agent=True, executor=scheduler_executor,
                          agent_worker=scheduler_agent)
    gateway = FeishuGateway(queue, GovernanceGate(store), dedup, outbox,
                            client=client, scheduler=scheduler)
    agent_service = None
    if agent_provider is not None:
        agent_service = LocalTaskService(
            model=agent_model, base_url=agent_base_url, m1_mode="http",
            max_turns=agent_max_turns, max_workers=config.POOL_SIZE,
            db_path=config.FEISHU_AGENT_DB, client=client, provider=agent_provider,
            provider_name=agent_provider_name,
        )
        gateway.enable_agent(agent_service=agent_service,
                             operator_allowlist=config.feishu_operator_allowlist())
        logger.info("feishu agent mode enabled: provider=%s model=%s scheduler_agent=%s",
                    agent_provider_name, agent_model, scheduler_agent is not None)
    return client, store, queue, dedup, outbox, pending, scheduler, gateway, agent_service


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bandi-service")
    parser.add_argument("--check", action="store_true", help="只校验配置，不连接飞书")
    parser.add_argument("--tick-interval", type=float, default=1.0)
    args = parser.parse_args(argv)

    install_log_quiet()

    result = validate(require_feishu=True, require_model=False,
                      require_m1_token=True)
    if not result["ok"]:
        for error in result["errors"]:
            logger.error("config: %s", error)
        return 1
    if args.check:
        print("config ok")
        return 0

    instance_lock = InstanceLock(config.ROOT / "var" / "feishu-service.lock")
    try:
        instance_lock.acquire()
    except AlreadyRunning:
        logger.error("another feishu service is already running: %s", instance_lock.path)
        return 3

    client = None
    store = queue = pending = scheduler = outbox = agent_service = None
    heartbeat_stop = None
    heartbeat_thread = None
    try:
        client, store, queue, _, outbox, pending, scheduler, gateway, agent_service = build_service()
        recovery = scheduler.recover_interrupted()
        logger.info("recovered: %s", recovery)
        stop = threading.Event()
        heartbeat_stop = threading.Event()
        try:
            write_heartbeat(config.FEISHU_HEARTBEAT)
        except OSError:
            logger.warning("cannot write feishu heartbeat: %s", config.FEISHU_HEARTBEAT)
        heartbeat_thread = threading.Thread(
            target=heartbeat_loop,
            args=(config.FEISHU_HEARTBEAT, heartbeat_stop),
            name="bandi-heartbeat",
            daemon=True,
        )
        heartbeat_thread.start()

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
        if heartbeat_stop is not None:
            heartbeat_stop.set()
        if heartbeat_thread is not None:
            heartbeat_thread.join(timeout=2)
        if scheduler is not None:
            scheduler.close(wait=False)
        if agent_service is not None:
            agent_service.close()
        if store is not None:
            store.close()
        if outbox is not None:
            outbox.store.close()
        instance_lock.release()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    raise SystemExit(main())
