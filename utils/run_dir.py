"""
utils/run_dir.py — v8.5 WP-A · per-case 沙盒目录管理

为每个 case 创建独立的 run_<patient_id>_<timestamp>/ 目录,并提供 ContextVar 共享。
后续 WP-D 的 execution_log.jsonl / sa_outputs/ / input/ 均归档到该目录。

设计原则:
  - 物理隔离: 每个 case 一个目录,patient-centric 检索为基本权利 (§3.11)
  - 兼容旧路径: 已存在的 run_605525_143055 等目录保留可读
  - timestamp 格式 YYYYMMDD_HHMMSS,避免与历史 HHMMSS-only 命名歧义
"""

from __future__ import annotations

import os
import re
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Optional

__all__ = [
    "create_run_dir",
    "get_active_run_dir",
    "set_active_run_dir",
    "ACTIVE_RUN_DIR_FILE",
    "find_existing_run_dirs",
    "cleanup_init_logs",
    "SANDBOX_ROOT",
]


# 沙盒根目录 (与 interactive_main.py:58 SANDBOX_DIR 保持一致)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SANDBOX_ROOT = PROJECT_ROOT / "workspace" / "sandbox"
ACTIVE_RUN_DIR_FILE = SANDBOX_ROOT / "active_run_dir.txt"

_TIMESTAMP_FMT = "%Y%m%d_%H%M%S"

# 跨协程共享当前活跃 run_dir
_active_run_dir: ContextVar[Optional[Path]] = ContextVar("active_run_dir", default=None)


def _ensure_run_dir_layout(run_dir: Path) -> None:
    """Ensure the per-case sandbox layout exists.

    This function is intentionally idempotent. DeepAgents retries and resumed
    threads may restore an active run_dir from env/marker after the directory was
    cleaned or before create_run_dir() ran in the current context.
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "input").mkdir(exist_ok=True)
    (run_dir / "sa_outputs").mkdir(exist_ok=True)
    (run_dir / "state").mkdir(exist_ok=True)
    (run_dir / "execution_log.jsonl").touch(exist_ok=True)


def create_run_dir(patient_id: str, ts: Optional[str] = None) -> Path:
    """创建 workspace/sandbox/run_<pid>_<ts>/ 及其约定子目录.

    Args:
        patient_id: 患者编号 (字符串,允许字母数字)
        ts: 时间戳字符串 (YYYYMMDD_HHMMSS); 不传则自动生成

    Returns:
        创建好的 run_dir Path 对象 (绝对路径)

    Side effects:
        - 创建子目录 input/, sa_outputs/
        - 预创空文件 execution_log.jsonl
        - 设置 ContextVar (后续 get_active_run_dir 可读)
    """
    if not patient_id or not re.fullmatch(r"[A-Za-z0-9_\-]+", str(patient_id)):
        raise ValueError(f"invalid patient_id: {patient_id!r}")

    ts = ts or datetime.now().strftime(_TIMESTAMP_FMT)
    run_dir = SANDBOX_ROOT / f"run_{patient_id}_{ts}"
    _ensure_run_dir_layout(run_dir)

    set_active_run_dir(run_dir)
    return run_dir


def get_active_run_dir() -> Optional[Path]:
    """读取当前活跃 run_dir; ContextVar 未设置时从进程环境变量兜底.

    DeepAgents/LangChain 的 tool 调用可能跨线程或跨执行上下文, ContextVar
    不一定能传播到 execute() 所在线程。RUN_DIR 同步到 os.environ 后,
    子线程和 subprocess shell 都可以稳定读取同一个 per-case 沙盒路径。
    """
    path = _active_run_dir.get()
    if path is not None:
        return path

    env_path = os.environ.get("RUN_DIR")
    if env_path:
        return Path(env_path)

    try:
        marker_path = ACTIVE_RUN_DIR_FILE.read_text(encoding="utf-8").strip()
        return Path(marker_path) if marker_path else None
    except OSError:
        return None


def set_active_run_dir(path: Path | str) -> None:
    """设置当前活跃 run_dir (供子协程 / 子线程 / subprocess 读取)."""
    run_dir = Path(path).expanduser()
    if not run_dir.is_absolute():
        run_dir = PROJECT_ROOT / run_dir
    run_dir = run_dir.resolve()
    _ensure_run_dir_layout(run_dir)
    _active_run_dir.set(run_dir)
    os.environ["RUN_DIR"] = str(run_dir)
    SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)
    ACTIVE_RUN_DIR_FILE.write_text(str(run_dir), encoding="utf-8")


def find_existing_run_dirs(patient_id: Optional[str] = None) -> list[Path]:
    """枚举沙盒中所有历史 run_<pid>_<ts>/ 目录.

    Args:
        patient_id: 若提供,仅返回该患者的目录

    Returns:
        Path 列表,按目录修改时间倒序 (最新在前)
    """
    if not SANDBOX_ROOT.exists():
        return []

    pattern = f"run_{patient_id}_*" if patient_id else "run_*"
    candidates = [p for p in SANDBOX_ROOT.glob(pattern) if p.is_dir()]
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates


def cleanup_init_logs(dry_run: bool = True) -> list[Path]:
    """清理模块级 init logger 残留的 mdt_full_log_init_*.jsonl 文件.

    v8.4.x 在 import 时即创建空 init 日志,遗留 8+ 垃圾文件;
    v8.5 WP-D 改为 lazy,这里提供清理工具。

    Args:
        dry_run: 默认 True,仅列出不删除; False 时实际删除

    Returns:
        被识别为 init 残留的文件列表
    """
    log_dir = SANDBOX_ROOT / "execution_logs"
    if not log_dir.exists():
        return []

    init_logs = sorted(log_dir.glob("mdt_full_log_init_*.jsonl"))
    init_logs += sorted(log_dir.glob("mdt_audit_init_*.txt"))

    if not dry_run:
        for f in init_logs:
            try:
                f.unlink()
            except OSError:
                pass

    return init_logs
