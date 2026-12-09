"""只读桌面控制台：执行总览 / 费用 / 门禁记录 / 待重处理区。

环境没有 Rust/Node 构建链，这里用 tkinter 复刻 Tauri 控制台的“只读”语义：
只有 GET 与文件读取，没有任何写入口。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
V2 = ROOT / "v2"
sys.path.insert(0, str(V2))

from bandi.dispatch.models import Dispatch  # noqa: E402
from bandi.feishu.outbox import DeadletterStore  # noqa: E402
from bandi.governance.store import GovernanceStore  # noqa: E402
from bandi.m1client import HttpM1Client  # noqa: E402

CST = timezone(timedelta(hours=8))


class ConsoleData:
    def __init__(self, base_url: str | None = None, root: Path | None = None):
        self.root = root or ROOT
        self.client = HttpM1Client(base_url)
        self.queue_root = self.root / "var" / "v2" / "queue"
        self.governance = GovernanceStore(self.root / "var" / "v2" / "governance.db")
        self.deadletters = DeadletterStore(self.root / "var" / "v2" / "outbox.db")

    def overview(self) -> list[dict]:
        rows = []
        for status in ("running", "awaiting_approval", "done", "dead"):
            directory = self.queue_root / status
            if not directory.exists():
                continue
            for path in sorted(directory.glob("*.json")):
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    dispatch = Dispatch.from_dict(payload["dispatch"])
                except Exception:  # noqa: BLE001
                    continue
                run = None
                run_id = (payload.get("_queue") or {}).get("run_id")
                if run_id:
                    try:
                        run = self.client.get_run(str(run_id))
                    except Exception:  # noqa: BLE001
                        run = {"status": "unreachable", "run_id": run_id}
                rows.append({
                    "dispatch_id": dispatch.dispatch_id,
                    "queue_status": status,
                    "assignee": dispatch.assignee,
                    "title": dispatch.task_title(),
                    "priority": dispatch.priority,
                    "run": run,
                })
        return rows

    def costs(self) -> dict:
        return {
            "today": self.governance.metrics(),
            "by_assignee": self.governance.metrics_by_assignee(),
        }

    def gate(self) -> dict:
        latest = self.root / "var" / "delivery" / "latest.json"
        if not latest.exists():
            return {"verdict": "none"}
        return json.loads(latest.read_text(encoding="utf-8"))

    def pending(self) -> list[dict]:
        return self.deadletters.list()

    def close(self) -> None:
        self.governance.close()
        self.deadletters.close()


def run_gui(data: ConsoleData) -> None:
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title("小臭屋 · 只读控制台")
    root.geometry("1080x680")
    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True)

    def make_tree(parent, columns):
        tree = ttk.Treeview(parent, columns=columns, show="headings")
        for column in columns:
            tree.heading(column, text=column)
            tree.column(column, width=160)
        tree.pack(fill="both", expand=True)
        return tree

    overview_tab = ttk.Frame(notebook)
    overview_tree = make_tree(overview_tab, ("dispatch", "queue", "assignee", "title", "run"))
    overview_tab.pack(fill="both", expand=True)

    cost_tab = ttk.Frame(notebook)
    cost_text = tk.Text(cost_tab, height=20)
    cost_text.pack(fill="both", expand=True)
    cost_tab.pack(fill="both", expand=True)

    gate_tab = ttk.Frame(notebook)
    gate_text = tk.Text(gate_tab, height=20)
    gate_text.pack(fill="both", expand=True)
    gate_tab.pack(fill="both", expand=True)

    dead_tab = ttk.Frame(notebook)
    dead_tree = make_tree(dead_tab, ("id", "type", "receive", "attempts", "error"))
    dead_tab.pack(fill="both", expand=True)

    notebook.add(overview_tab, text="执行总览")
    notebook.add(cost_tab, text="费用与打回率")
    notebook.add(gate_tab, text="交付门禁")
    notebook.add(dead_tab, text="待重处理区")

    def refresh():
        overview_tree.delete(*overview_tree.get_children())
        for row in data.overview():
            overview_tree.insert("", "end", values=(
                row["dispatch_id"], row["queue_status"], row["assignee"], row["title"],
                (row.get("run") or {}).get("status", "-"),
            ))
        cost_text.delete("1.0", "end")
        cost_text.insert("1.0", json.dumps(data.costs(), ensure_ascii=False, indent=2))
        gate_text.delete("1.0", "end")
        gate_text.insert("1.0", json.dumps(data.gate(), ensure_ascii=False, indent=2))
        dead_tree.delete(*dead_tree.get_children())
        for item in data.pending():
            dead_tree.insert("", "end", values=(
                item["id"], item["card_type"], item["receive_id"], item["attempts"],
                (item.get("last_error") or "")[:80],
            ))

    ttk.Button(root, text="刷新（只读）", command=refresh).pack(fill="x")
    refresh()
    root.mainloop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="小臭屋只读控制台")
    parser.add_argument("--json", action="store_true", help="输出 JSON（无窗口）")
    parser.add_argument("--gui", action="store_true", help="打开 tkinter 只读窗口")
    parser.add_argument("--m1", default=None, help="M1 base url")
    args = parser.parse_args(argv)
    data = ConsoleData(args.m1)
    try:
        if args.gui:
            run_gui(data)
            return 0
        print(json.dumps({
            "overview": data.overview(),
            "costs": data.costs(),
            "gate": data.gate(),
            "pending": data.pending(),
        }, ensure_ascii=False, indent=2))
        return 0
    finally:
        data.close()


if __name__ == "__main__":
    raise SystemExit(main())
