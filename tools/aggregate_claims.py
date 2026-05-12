"""
tools/aggregate_claims.py — v8.5 WP-C · 确定性 Claims 聚合器

替代 Orchestrator LLM 自行合并 all_claims.json 的不稳定路径。
纯 Python，不调用 LLM，毫秒级返回。

CLI 用法:
    python aggregate_claims.py --sa-outputs-dir <path> --out <path>

扫描目录下的所有 JSON 文件，支持两种结构:
  1. all_claims.json — 旧版 LLM 合并的平铺 claim 列表（字段可能漂移）
  2. all_sa_outputs.json — 旧版 SA 输出聚合（含 imaging_citations 等字段）
  3. sa_outputs/<agent>_seq<N>.json — 新版 WP-B 落盘的单个 SA 输出
  4. [{"subagent": "...", "output": {...}}] — Orchestrator list 聚合格式

每条 claim 通过 CitedClaim.safe_validate 校验，缺字段补 default + 记 _schema_warnings。

输出:
  all_claims.json       — 字段完整的 claim 列表
  aggregation_report.json — 每个 SA 的 claim 数与 warning 统计
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

# 确保项目根目录在 sys.path，以便 import core / schemas
_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent
_SANDBOX_ROOT = _PROJECT_ROOT / "workspace" / "sandbox"
_ACTIVE_RUN_DIR_FILE = _SANDBOX_ROOT / "active_run_dir.txt"
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core.schema_utils import safe_validate, attach_warnings
from schemas.v6_expert_schemas import CitedClaim

# ──────────────────────────────────────────────────────────────
# 各 SA 中存放 cited_claims 的字段名（新格式 WP-B）
# ──────────────────────────────────────────────────────────────
_CITATION_FIELDS = [
    "cited_claims",
    "imaging_citations",
    "oncology_citations",
    "radiation_citations",
    "surgical_rationale",
    "molecular_citations",
    "citations",
]

# agent 名到规范短名的映射（用于 source_agent 推断）
_AGENT_SHORT = {
    "imaging-specialist": "imaging-specialist",
    "imaging_specialist": "imaging-specialist",
    "primary-oncology-specialist": "primary-oncology-specialist",
    "primary_oncology_specialist": "primary-oncology-specialist",
    "neurosurgery-specialist": "neurosurgery-specialist",
    "neurosurgery_specialist": "neurosurgery-specialist",
    "radiation-oncology-specialist": "radiation-oncology-specialist",
    "radiation_oncology_specialist": "radiation-oncology-specialist",
    "molecular-pathology-specialist": "molecular-pathology-specialist",
    "molecular_pathology_specialist": "molecular-pathology-specialist",
    "evidence-auditor": "evidence-auditor",
}


def _infer_agent_from_filename(filename: str) -> str:
    """从文件名推断 source_agent，如 imaging_seq1.json → imaging-specialist。"""
    stem = Path(filename).stem.lower()
    for key in _AGENT_SHORT:
        if key.replace("-", "_").split("_")[0] in stem:
            return _AGENT_SHORT[key]
    # 从 xxx_seq1 形式提取前缀
    m = re.match(r"^([a-z_]+?)_seq\d+", stem)
    if m:
        prefix = m.group(1)
        for key in _AGENT_SHORT:
            if prefix in key:
                return _AGENT_SHORT[key]
    return "unknown"


def _normalize_claim(
    raw_claim: dict,
    source_agent: str,
    source_file: str,
) -> tuple[dict, list[str]]:
    """
    将单条 raw claim 通过 CitedClaim 容错校验，补齐缺失字段。

    返回 (normalized_dict_with_warnings, warnings_list)
    """
    if not isinstance(raw_claim, dict):
        return {
            "claim": str(raw_claim),
            "citation": "",
            "source_agent": source_agent,
            "_schema_warnings": [f"[{source_file}] claim is not a dict; coerced"],
        }, [f"[{source_file}] claim is not a dict"]

    # 保证 source_agent 字段存在（优先使用数据中的值）
    if not raw_claim.get("source_agent") and not raw_claim.get("agent"):
        raw_claim = dict(raw_claim, source_agent=source_agent)
    elif raw_claim.get("agent") and not raw_claim.get("source_agent"):
        # 旧格式用 "agent" 字段，映射到 "source_agent"
        raw_claim = dict(raw_claim, source_agent=raw_claim["agent"])

    obj, warnings = safe_validate(CitedClaim, raw_claim, source=source_file)
    result = attach_warnings(obj, warnings)
    # 确保 source_agent 字段在最终输出中存在且有值
    if not result.get("source_agent"):
        result["source_agent"] = source_agent
        if source_agent != "unknown":
            result["_schema_warnings"].append(
                f"[{source_file}] source_agent overridden from '' to '{source_agent}'"
            )
    return result, warnings


def _extract_claims_from_sa_output(
    agent_name: str,
    agent_data: dict,
    source_file: str,
) -> list[tuple[dict, list[str]]]:
    """从单个 SA 输出 dict 提取所有 cited_claims，逐条 normalize。"""
    results = []
    for field in _CITATION_FIELDS:
        raw_list = agent_data.get(field, [])
        if not isinstance(raw_list, list):
            continue
        for raw_claim in raw_list:
            if isinstance(raw_claim, dict):
                normalized, warnings = _normalize_claim(raw_claim, agent_name, source_file)
                results.append((normalized, warnings))
    return results


def _process_all_claims_file(
    path: Path,
) -> list[tuple[dict, list[str]]]:
    """处理旧版 LLM 合并的 all_claims.json（平铺 claim 列表）。"""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, list):
        return []

    results = []
    for raw_claim in data:
        if not isinstance(raw_claim, dict):
            continue
        # 推断 source_agent：优先 source_agent 字段，然后 agent 字段
        sa = (
            raw_claim.get("source_agent")
            or raw_claim.get("agent")
            or "unknown"
        )
        sa = _AGENT_SHORT.get(sa, sa)
        normalized, warnings = _normalize_claim(raw_claim, sa, path.name)
        results.append((normalized, warnings))
    return results


def _process_sa_outputs_file(
    path: Path,
) -> list[tuple[dict, list[str]]]:
    """处理 all_sa_outputs.json（dict 或 list of {subagent, output}）。"""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, list):
        normalized_data = {}
        for item in data:
            if not isinstance(item, dict) or "output" not in item:
                continue
            agent_name = item.get("agent") or item.get("subagent") or item.get("name")
            if agent_name:
                normalized_data[agent_name] = item["output"]
        data = normalized_data

    if not isinstance(data, dict):
        return []

    results = []
    for agent_name, agent_data in data.items():
        if not isinstance(agent_data, dict):
            continue
        agent_short = _AGENT_SHORT.get(agent_name, agent_name)
        extracted = _extract_claims_from_sa_output(agent_short, agent_data, path.name)
        results.extend(extracted)
    return results


def _process_single_sa_file(
    path: Path,
) -> list[tuple[dict, list[str]]]:
    """处理新版 sa_outputs/<agent>_seq<N>.json 单 SA 输出文件。"""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    if not isinstance(data, dict):
        return []

    agent_name = _infer_agent_from_filename(path.name)
    return _extract_claims_from_sa_output(agent_name, data, path.name)


def aggregate(sa_outputs_dir: Path) -> tuple[list[dict], dict]:
    """
    主聚合逻辑。扫描 sa_outputs_dir 下所有 JSON，提取并 normalize 所有 claims。

    Returns:
        (all_claims: list[dict], report: dict)
    """
    sa_dir = Path(sa_outputs_dir)
    if not sa_dir.exists():
        raise FileNotFoundError(f"sa-outputs-dir not found: {sa_dir}")

    # 收集要处理的文件（按优先级分类）
    all_claims_files: list[Path] = []
    sa_output_files: list[Path] = []
    single_sa_files: list[Path] = []

    # 同时扫描根目录和 sa_outputs/ 子目录
    scan_paths = [sa_dir]
    sa_subdir = sa_dir / "sa_outputs"
    if sa_subdir.is_dir():
        scan_paths.append(sa_subdir)

    seen_files: set[Path] = set()
    for scan_path in scan_paths:
        for json_file in sorted(scan_path.glob("*.json")):
            if json_file in seen_files:
                continue
            seen_files.add(json_file)
            name = json_file.name
            if name == "all_claims.json":
                all_claims_files.append(json_file)
            elif name == "all_sa_outputs.json":
                sa_output_files.append(json_file)
            elif re.match(r".*_seq\d+\.json$", name):
                single_sa_files.append(json_file)
            elif name in (
                "votes.json",
                "votes_report.json",
                "aggregation_report.json",
                "audit_instruction.txt",
            ):
                pass  # skip non-SA files
            else:
                # 尝试作为单 SA 文件处理（如 imaging.json 等）
                single_sa_files.append(json_file)

    # 按优先级处理（避免重复：若有 all_claims.json 且有 sa_outputs 新格式文件，
    # 优先用新格式；若只有 all_claims.json，用它）
    raw_results: list[tuple[dict, list[str]]] = []

    has_new_format = bool(single_sa_files)

    if has_new_format:
        # 新格式：逐个 SA JSON 文件
        for f in single_sa_files:
            raw_results.extend(_process_single_sa_file(f))

    if sa_output_files:
        for f in sa_output_files:
            extracted = _process_sa_outputs_file(f)
            if extracted:
                raw_results.extend(extracted)

    # 如果从 SA 输出中没有提取到任何 claim，fallback 到 all_claims.json
    if not raw_results and all_claims_files:
        for f in all_claims_files:
            raw_results.extend(_process_all_claims_file(f))
    elif all_claims_files and not has_new_format and not sa_output_files:
        # 只有 all_claims.json
        for f in all_claims_files:
            raw_results.extend(_process_all_claims_file(f))
    elif all_claims_files and (has_new_format or sa_output_files):
        # 已有新格式数据，也处理 all_claims.json（取并集，去重）
        existing_keys = {(c.get("claim", ""), c.get("citation", "")) for c, _ in raw_results}
        for f in all_claims_files:
            for normalized, warnings in _process_all_claims_file(f):
                key = (normalized.get("claim", ""), normalized.get("citation", ""))
                if key not in existing_keys:
                    raw_results.append((normalized, warnings))
                    existing_keys.add(key)

    # 构建输出
    all_claims = [c for c, _ in raw_results]

    # 聚合报告
    agent_stats: dict[str, dict[str, Any]] = {}
    for normalized, warnings in raw_results:
        sa = normalized.get("source_agent", "unknown")
        if sa not in agent_stats:
            agent_stats[sa] = {"claim_count": 0, "warning_count": 0, "warnings": []}
        agent_stats[sa]["claim_count"] += 1
        agent_stats[sa]["warning_count"] += len(warnings)
        if warnings:
            agent_stats[sa]["warnings"].extend(warnings[:5])  # 最多记 5 条/agent

    total_warnings = sum(len(w) for _, w in raw_results)
    report = {
        "total_claims": len(all_claims),
        "total_warnings": total_warnings,
        "agents": agent_stats,
        "sources_scanned": [str(f) for f in (all_claims_files + sa_output_files + single_sa_files)],
    }

    return all_claims, report


def _resolve_run_dir(value: str | None) -> Path:
    if value:
        return Path(value).expanduser().resolve()
    env_value = os.environ.get("RUN_DIR")
    if env_value:
        return Path(env_value).expanduser().resolve()
    try:
        marker = _ACTIVE_RUN_DIR_FILE.read_text(encoding="utf-8").strip()
        if marker:
            return Path(marker).expanduser().resolve()
    except OSError:
        pass
    candidates = [p for p in _SANDBOX_ROOT.glob("run_*") if p.is_dir()]
    if candidates:
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates[0].resolve()
    return _SANDBOX_ROOT.resolve()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="TiantanBM aggregate_claims — 确定性 CitedClaim 聚合器 (WP-C)"
    )
    parser.add_argument(
        "--sa-outputs-dir",
        default=None,
        help="包含 SA 输出 JSON 的目录（或 case run 根目录）。默认读取 RUN_DIR/active_run_dir.txt/latest run_*",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="输出 all_claims.json 的路径（默认: RUN_DIR/all_claims.json）",
    )
    parser.add_argument(
        "--report-out",
        default=None,
        help="输出 aggregation_report.json 的路径（默认与 --out 同目录）",
    )
    args = parser.parse_args()

    sa_dir = _resolve_run_dir(args.sa_outputs_dir)
    out_path = Path(args.out) if args.out else sa_dir / "all_claims.json"
    report_out = Path(args.report_out) if args.report_out else out_path.parent / "aggregation_report.json"

    # 检查 legacy 模式（保留 escape hatch 供 A/B 对照）
    if os.environ.get("MDT_AGGREGATOR_MODE", "").lower() == "legacy":
        print(
            "[aggregate_claims] MDT_AGGREGATOR_MODE=legacy detected. "
            "Skipping deterministic aggregation — LLM-merge path active.",
            file=sys.stderr,
        )
        sys.exit(0)

    all_claims, report = aggregate(sa_dir)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(all_claims, f, ensure_ascii=False, indent=2)

    with open(report_out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(
        f"[aggregate_claims] Done. {report['total_claims']} claims written to {out_path}. "
        f"Warnings: {report['total_warnings']}. Report: {report_out}"
    )


if __name__ == "__main__":
    main()
