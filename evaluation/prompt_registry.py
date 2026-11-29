"""
evaluation/prompt_registry.py
==============================
V9 Prompt Registry

设计：
- get_current_prompt_hashes(): 扫描 V9 skill prompt files，计算每个 SKILL.md
  prompt body 的 SHA-256[:16] 指纹。
- append_to_registry(): 把 {timestamp, git_commit, prompt_hashes} 追加到
  workspace/evolution/prompt_registry.jsonl（append-only，不删历史记录）
- 每次 import / 启动时自动调用一次（lazy，但保证至少一行/启动）

Append-only 语义：prompt_registry.jsonl 只增不减，历史记录永不删除。
"""

from __future__ import annotations

import hashlib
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
_REGISTRY_PATH = _PROJECT_ROOT / "workspace" / "evolution" / "prompt_registry.jsonl"

# V9 prompt files.  key = stable prompt id; value = path relative to project root.
_PROMPT_FILE_MAP: Dict[str, str] = {
    "triage": "skills_orchestrator/triage_skill/SKILL.md",
    "imaging": "skills_sa/imaging_sa/SKILL.md",
    "primary_oncology": "skills_sa/primary_oncology_sa/SKILL.md",
    "neurosurgery": "skills_sa/neurosurgery_sa/SKILL.md",
    "radiation": "skills_sa/radiation_sa/SKILL.md",
    "molecular_pathology": "skills_sa/molecular_pathology_sa/SKILL.md",
    "evidence_auditor": "skills_sa/evidence_auditor_sa/SKILL.md",
}


# ──────────────────────────────────────────────────────────────────────────────
# 内部工具
# ──────────────────────────────────────────────────────────────────────────────

def _strip_yaml_frontmatter(content: str) -> str:
    """Return the prompt body after optional YAML frontmatter."""
    if not content.startswith("---"):
        return content
    end = content.find("---", 3)
    if end == -1:
        return content
    return content[end + 3:].lstrip("\n")


def _load_prompt_text(relative_path: str) -> str:
    """Read a V9 SKILL.md prompt body."""
    path = _PROJECT_ROOT / relative_path
    if not path.exists():
        raise FileNotFoundError(f"Prompt file not found: {path}")
    return _strip_yaml_frontmatter(path.read_text(encoding="utf-8"))


def _hash_prompt_text(text: str) -> str:
    """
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
    扫描 V9 skill prompts，计算 SHA-256[:16] 指纹。

    Returns:
        dict[sa_name, sha256_prefix_16]
        e.g. {"imaging": "b8265313bf259e5e", "triage": "...", ...}

    Notes:
        - 若某个 prompt 文件缺失，对应 key 的值为 "MISSING:<error>"
    """
    hashes: Dict[str, str] = {}
    for prompt_id, relative_path in _PROMPT_FILE_MAP.items():
        try:
            text = _load_prompt_text(relative_path)
            hashes[prompt_id] = _hash_prompt_text(text)
        except Exception as exc:
            hashes[prompt_id] = f"MISSING:{type(exc).__name__}"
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
