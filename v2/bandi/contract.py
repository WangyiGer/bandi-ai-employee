"""冻结契约的加载与机器校验。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .conformance import allowed_tools, pep_decision, transition_decision
from .errors import ContractError


@dataclass(frozen=True)
class Contract:
    root: Path
    version: str
    states: tuple[str, ...]
    initial: str
    terminal: tuple[str, ...]
    transitions: tuple[dict[str, Any], ...]
    forbidden: tuple[dict[str, Any], ...]
    tools: tuple[dict[str, Any], ...]
    manifest: dict[str, Any]

    def transition(self, from_status: str, to_status: str) -> dict[str, Any]:
        return transition_decision(
            {
                "states": list(self.states),
                "transitions": list(self.transitions),
                "forbidden": list(self.forbidden),
            },
            from_status,
            to_status,
        )

    def assert_transition(self, from_status: str, to_status: str) -> None:
        decision = self.transition(from_status, to_status)
        if not decision["allowed"]:
            raise ContractError(
                f"illegal transition {from_status} -> {to_status}: {decision['reason']}"
            )

    def pep(self, capability_tier: int, tool_name: str) -> dict[str, Any]:
        return pep_decision({"tools": list(self.tools)}, capability_tier, tool_name)

    def allowed_tools(self, capability_tier: int) -> list[str]:
        return allowed_tools({"tools": list(self.tools)}, capability_tier)

    def tool(self, name: str) -> dict[str, Any] | None:
        return next((tool for tool in self.tools if tool.get("name") == name), None)

    def is_terminal(self, status: str) -> bool:
        return status in self.terminal


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise ContractError(f"missing contract file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ContractError(f"invalid contract json: {path}: {exc}") from exc


def load_contract(root: str | Path) -> Contract:
    root = Path(root)
    status = _read_json(root / "status-transitions.json")
    tools = _read_json(root / "tools.json")
    manifest = _read_json(root / "manifest.json")
    version = status.get("version")
    if version != tools.get("version") or version != manifest.get("version"):
        raise ContractError("contract version mismatch across frozen files")
    if status.get("initial") not in status.get("states", []):
        raise ContractError("initial state is not in states")
    return Contract(
        root=root,
        version=version,
        states=tuple(status.get("states") or []),
        initial=status.get("initial"),
        terminal=tuple(status.get("terminal") or []),
        transitions=tuple(status.get("transitions") or []),
        forbidden=tuple(status.get("forbidden") or []),
        tools=tuple(tools.get("tools") or []),
        manifest=manifest,
    )


def compute_freeze(root: str | Path) -> dict[str, str]:
    """按 manifest 文件清单计算 sha256，不包含 FREEZE.sha256 自身。"""
    root = Path(root)
    manifest = _read_json(root / "manifest.json")
    result: dict[str, str] = {}
    for pattern in manifest.get("files") or []:
        matches = sorted(root.glob(pattern)) if any(ch in pattern for ch in "*?[") else [root / pattern]
        if not matches:
            raise ContractError(f"frozen file missing: {pattern}")
        for path in matches:
            if not path.is_file():
                raise ContractError(f"frozen file missing: {pattern}")
            relative = path.relative_to(root).as_posix()
            result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def parse_freeze_file(path: str | Path) -> dict[str, str]:
    path = Path(path)
    if not path.exists():
        raise ContractError(f"missing FREEZE file: {path}")
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        digest, _, relative = line.partition("  ")
        if len(digest) != 64 or not relative:
            raise ContractError(f"malformed FREEZE line: {line!r}")
        result[relative] = digest
    return result


def verify_freeze(root: str | Path, freeze_path: str | Path | None = None) -> list[str]:
    root = Path(root)
    freeze = parse_freeze_file(freeze_path or root / "FREEZE.sha256")
    actual = compute_freeze(root)
    drift = [name for name, digest in actual.items() if freeze.get(name) != digest]
    extra = [name for name in freeze if name not in actual]
    return sorted(drift + extra)
