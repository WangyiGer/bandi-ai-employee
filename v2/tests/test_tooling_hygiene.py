from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SKIP_PARTS = {".git", ".venv", "node_modules", "var", "__pycache__"}
BOM = b"\xef\xbb\xbf"


def _scripts() -> list[Path]:
    """按目录剪枝遍历：.venv 里有上万个文件，rglob 后再过滤会让整个用例慢几十秒。"""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = [name for name in dirnames if name not in SKIP_PARTS]
        for filename in filenames:
            if filename.endswith(".ps1"):
                found.append(Path(dirpath) / filename)
    return sorted(found)


def test_powershell_scripts_with_chinese_text_are_utf8_bom():
    """Windows PowerShell 5.1 按 ANSI 读无 BOM 脚本，中文注释会把函数体解析坏。"""
    offenders = []
    for path in _scripts():
        raw = path.read_bytes()
        if raw.startswith(BOM) or not any(byte > 0x7F for byte in raw):
            continue
        offenders.append(path.relative_to(REPO_ROOT).as_posix())
    assert offenders == [], f"缺少 UTF-8 BOM：{offenders}"


def test_python_probe_in_resolver_avoids_double_quotes():
    """PS 5.1 传参给原生 exe 时会剥掉双引号，探针只能用单引号包裹模块名。"""
    text = (REPO_ROOT / "tools" / "resolve-python.ps1").read_text(encoding="utf-8-sig")
    assert '"lark_oapi"' not in text
    assert "''lark_oapi''" in text