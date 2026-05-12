"""
evaluation/prompt_registry.py
==============================
WP-G: Prompt Registry — v8.5.0

设计：
- get_current_prompt_hashes(): 扫描 agents/*_prompt.py，计算每个 PROMPT 常量的 SHA-256
  复用 utils.subagent_full_logging._hash_prompt_texts 的同一算法（SHA-256[:16] 指纹）
- append_to_registry(): 把 {timestamp, git_commit, prompt_hashes} 追加到
  workspace/evolution/prompt_registry.jsonl（append-only，不删历史记录）
- 每次 import / 启动时自动调用一次（lazy，但保证至少一行/启动）

Append-only 语义：prompt_registry.jsonl 只增不减，历史记录永不删除。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict

# ──────────────────────────────────────────────────────────────────────────────
# 路径常量
# ──────────────────────────────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_AGENTS_DIR = _PROJECT_ROOT / "agents"
_REGISTRY_PATH = _PROJECT_ROOT / "workspace" / "evolution" / "prompt_registry.jsonl"

# 7 个 SA prompt 文件与其主常量的映射（不含 orchestrator/triage，与 WP-D D.4.5 对齐）
# key = sa_name (used in prompt_hashes dict), value = (module_file, constant_name)
_SA_PROMPT_MAP: Dict[str, tuple[str, str]] = {
    "imaging":             ("imaging_prompt.py",            "IMAGING_SYSTEM_PROMPT"),
    "medical_oncology":    ("medical_oncology_prompt.py",   "MEDICAL_ONCOLOGY_SYSTEM_PROMPT"),
    "neurosurgery":        ("neurosurgery_prompt.py",       "NEUROSURGERY_SYSTEM_PROMPT"),
    "radiation":           ("radiation_prompt.py",          "RADIATION_SYSTEM_PROMPT"),
    "molecular_pathology": ("molecular_pathology_prompt.py","MOLECULAR_PATHOLOGY_SYSTEM_PROMPT"),
    "auditor":             ("auditor_prompt.py",            "AUDITOR_SYSTEM_PROMPT"),
    "primary_oncology":    ("primary_oncology_prompt.py",   "PRIMARY_ONCOLOGY_SYSTEM_PROMPT"),
}


# ──────────────────────────────────────────────────────────────────────────────
# 内部工具
# ──────────────────────────────────────────────────────────────────────────────

def _load_prompt_text(module_file: str, constant_name: str) -> str:
    """动态加载 agents/*_prompt.py 并读取指定常量的文本值。"""
    path = _AGENTS_DIR / module_file
    if not path.exists():
        raise FileNotFoundError(f"Prompt file not found: {path}")

    spec = importlib.util.spec_from_file_location(module_file.replace(".py", ""), path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load spec for {path}")

    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[attr-defined]

    value = getattr(mod, constant_name, None)
    if value is None:
        raise AttributeError(
            f"Constant '{constant_name}' not found in {module_file}"
        )
    return str(value)


def _hash_prompt_text(text: str) -> str:
    """
    与 utils.subagent_full_logging._hash_prompt_texts 相同的算法：
    SHA-256 hex digest 前 16 字符。
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _get_git_commit() -> str:
    """读取 HEAD commit hash (short)，失败返回 'unknown'。"""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=str(_PROJECT_ROOT),
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return "unknown"


# ──────────────────────────────────────────────────────────────────────────────
# 公共 API
# ──────────────────────────────────────────────────────────────────────────────

def get_current_prompt_hashes() -> Dict[str, str]:
    """
    扫描 agents/*_prompt.py，计算 7 个 SA prompt 常量的 SHA-256[:16] 指纹。

    Returns:
        dict[sa_name, sha256_prefix_16]
        e.g. {"imaging": "b8265313bf259e5e", "medical_oncology": "...", ...}

    Notes:
        - 使用与 utils.subagent_full_logging._hash_prompt_texts 相同的算法
        - 若某个 prompt 文件缺失，对应 key 的值为 "MISSING:<error>"
    """
    hashes: Dict[str, str] = {}
    for sa_name, (module_file, constant_name) in _SA_PROMPT_MAP.items():
        try:
            text = _load_prompt_text(module_file, constant_name)
            hashes[sa_name] = _hash_prompt_text(text)
        except Exception as exc:
            hashes[sa_name] = f"MISSING:{type(exc).__name__}"
    return hashes


def append_to_registry(
    registry_path: Path | None = None,
    extra_meta: dict | None = None,
) -> dict:
    """
    计算当前 prompt hashes 并追加一行到 prompt_registry.jsonl。

    Args:
        registry_path: 覆盖默认路径（测试用）。
        extra_meta:    附加字段（测试用）。

    Returns:
        写入的 record dict（含 timestamp, git_commit, prompt_hashes）。
    """
    out_path = registry_path or _REGISTRY_PATH

    # 确保父目录存在
    out_path.parent.mkdir(parents=True, exist_ok=True)

    record = {
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        "git_commit": _get_git_commit(),
        "prompt_hashes": get_current_prompt_hashes(),
    }
    if extra_meta:
        record.update(extra_meta)

    # append-only：追加一行 JSONL，永不覆盖历史记录
    with open(out_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    return record


# ──────────────────────────────────────────────────────────────────────────────
# 启动时自动追加一行（lazy，保证每次 import 至少有一行）
# ──────────────────────────────────────────────────────────────────────────────

def _maybe_append_on_import() -> None:
    """
    在 import 时追加一行到 registry。
    设置环境变量 PROMPT_REGISTRY_SKIP=1 可跳过（用于测试隔离）。
    """
    if os.environ.get("PROMPT_REGISTRY_SKIP", "0") == "1":
        return
    try:
        append_to_registry()
    except Exception:
        # 注册失败不影响主流程，静默吞掉
        pass


_maybe_append_on_import()
