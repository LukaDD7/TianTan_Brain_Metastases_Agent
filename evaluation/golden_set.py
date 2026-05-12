"""
evaluation/golden_set.py
========================
WP-G: Golden Eval Set 冻结 — v8.5.0

设计：
- GoldenCase: 描述每例 case 的 patient_id + 输入文件相对路径 + SHA-256
- load_golden_set_v1(): 读取 workspace/evolution/golden_set_v1.json
- verify_integrity(): 校验每例输入文件 SHA-256 未漂移；返回 (ok, drift_list)
- 启动时自动调用 verify_integrity()，若漂移 raise GoldenSetIntegrityError
- Append-only 文件夹结构：bump 时新建 golden_set_v2.json，保留 v1

使用：
    from evaluation.golden_set import load_golden_set_v1, verify_integrity
    ok, drifts = verify_integrity()   # 检查完整性
    cases = load_golden_set_v1()      # 获取所有 case
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple

# ──────────────────────────────────────────────────────────────────────────────
# 项目根目录（以本文件位置推算）
# ──────────────────────────────────────────────────────────────────────────────
_PROJECT_ROOT = Path(__file__).resolve().parent.parent

# golden_set_v1.json 的绝对路径
GOLDEN_SET_V1_PATH = _PROJECT_ROOT / "workspace" / "evolution" / "golden_set_v1.json"


# ──────────────────────────────────────────────────────────────────────────────
# 异常
# ──────────────────────────────────────────────────────────────────────────────

class GoldenSetIntegrityError(RuntimeError):
    """当 golden set 中至少一个输入文件的 SHA-256 与锁定值不符时抛出。"""

    def __init__(self, drift_list: list[str]) -> None:
        self.drift_list = drift_list
        super().__init__(
            f"Golden Set integrity check failed: {len(drift_list)} case(s) drifted.\n"
            + "\n".join(f"  - {d}" for d in drift_list)
        )


# ──────────────────────────────────────────────────────────────────────────────
# 数据模型
# ──────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class GoldenCase:
    """描述一例已冻结的 golden case。"""
    patient_id: str
    input_file: str   # 相对于项目根目录的路径
    sha256: str       # 完整 64 字符 hex SHA-256


# ──────────────────────────────────────────────────────────────────────────────
# 内部工具
# ──────────────────────────────────────────────────────────────────────────────

def _sha256_file(path: Path) -> str:
    """计算文件内容的 SHA-256 hex digest（完整 64 字符）。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ──────────────────────────────────────────────────────────────────────────────
# 公共 API
# ──────────────────────────────────────────────────────────────────────────────

def load_golden_set_v1() -> List[GoldenCase]:
    """
    读取 workspace/evolution/golden_set_v1.json，返回 GoldenCase 列表。

    Raises:
        FileNotFoundError: 若 golden_set_v1.json 不存在。
        KeyError / ValueError: 若 JSON 格式不符合预期。
    """
    if not GOLDEN_SET_V1_PATH.exists():
        raise FileNotFoundError(
            f"Golden set file not found: {GOLDEN_SET_V1_PATH}\n"
            "Run WP-G setup to generate it."
        )

    with open(GOLDEN_SET_V1_PATH, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    cases: List[GoldenCase] = []
    for entry in data["cases"]:
        cases.append(
            GoldenCase(
                patient_id=str(entry["patient_id"]),
                input_file=str(entry["input_file"]),
                sha256=str(entry["sha256"]),
            )
        )
    return cases


def verify_integrity(
    golden_set_path: Path | None = None,
    project_root: Path | None = None,
) -> Tuple[bool, List[str]]:
    """
    校验 golden set 中每例输入文件的 SHA-256 是否与锁定值一致。

    Args:
        golden_set_path: 覆盖默认的 golden_set_v1.json 路径（测试用）。
        project_root:    覆盖默认的项目根目录（测试用）。

    Returns:
        (ok, drift_list)
        - ok=True  表示全部一致；drift_list 为空列表。
        - ok=False 表示至少一例漂移；drift_list 含可读的漂移说明。
    """
    gs_path = golden_set_path or GOLDEN_SET_V1_PATH
    root = project_root or _PROJECT_ROOT

    if not gs_path.exists():
        raise FileNotFoundError(f"Golden set file not found: {gs_path}")

    with open(gs_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)

    drift_list: List[str] = []

    for entry in data["cases"]:
        pid = entry["patient_id"]
        rel = entry["input_file"]
        locked_sha = entry["sha256"]

        abs_path = root / rel
        if not abs_path.exists():
            drift_list.append(
                f"{pid} | file missing: {rel}"
            )
            continue

        actual_sha = _sha256_file(abs_path)
        if actual_sha != locked_sha:
            drift_list.append(
                f"{pid} | sha256 mismatch: locked={locked_sha[:16]}… actual={actual_sha[:16]}… | {rel}"
            )

    ok = len(drift_list) == 0
    return ok, drift_list


def assert_integrity(
    golden_set_path: Path | None = None,
    project_root: Path | None = None,
) -> None:
    """
    校验完整性，若漂移则 raise GoldenSetIntegrityError。
    可在系统启动时调用（lazy import 避免影响不相关模块）。
    """
    ok, drift_list = verify_integrity(
        golden_set_path=golden_set_path,
        project_root=project_root,
    )
    if not ok:
        raise GoldenSetIntegrityError(drift_list)


# ──────────────────────────────────────────────────────────────────────────────
# 启动时自动校验（import 时触发，lazy=True 可通过环境变量跳过）
# ──────────────────────────────────────────────────────────────────────────────

import os as _os

def _maybe_verify_on_import() -> None:
    """
    在 import 时检查完整性。
    设置环境变量 GOLDEN_SET_SKIP_VERIFY=1 可跳过（用于 CI seed 阶段）。
    """
    if _os.environ.get("GOLDEN_SET_SKIP_VERIFY", "0") == "1":
        return
    if not GOLDEN_SET_V1_PATH.exists():
        # golden_set 尚未初始化，静默跳过（WP-G 初始化前）
        return
    ok, drift_list = verify_integrity()
    if not ok:
        raise GoldenSetIntegrityError(drift_list)


_maybe_verify_on_import()
