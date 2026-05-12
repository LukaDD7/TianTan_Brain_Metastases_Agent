"""
tools/aggregate_votes.py — v8.5 WP-C · 确定性 KDP Votes 聚合器

替代 Orchestrator LLM 自行合并 votes.json 的不稳定路径。
纯 Python，不调用 LLM，毫秒级返回。

CLI 用法:
    python aggregate_votes.py --sa-outputs-dir <path> --out <path>

扫描目录下的 JSON 文件，抽取 kdp_votes 字段，
输出严格 KDP × SA 矩阵的 votes.json。

- 缺投票记为 "Not_Applicable"，不允许 LLM 自行填充
- 同时输出每个 KDP 的 per_kdp_summary

支持的 SA 格式:
  1. all_sa_outputs.json — 旧版聚合，dict of agent → output
  2. votes.json — 旧版 LLM 合并（字段可能不规范，重新规范化）
  3. sa_outputs/<agent>_seq<N>.json — 新版 WP-B 单 SA 输出
  4. [{"subagent": "...", "output": {...}}] — Orchestrator list 聚合格式
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent
_SANDBOX_ROOT = _PROJECT_ROOT / "workspace" / "sandbox"
_ACTIVE_RUN_DIR_FILE = _SANDBOX_ROOT / "active_run_dir.txt"
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# 5 个标准 KDP（来自 v6_expert_schemas.py KDPVote.kdp_id 描述）
STANDARD_KDPS = [
    "local_therapy_modality",
    "surgery_indication",
    "systemic_therapy_class",
    "treatment_urgency",
    "molecular_testing_need",
]

NOT_APPLICABLE = "Not_Applicable"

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
}


def _normalize_agent_name(name: str) -> str:
    return _AGENT_SHORT.get(name, name)


def _extract_votes_from_sa_output(
    agent_name: str,
    agent_data: dict,
) -> dict[str, str]:
    """从单个 SA 输出 dict 提取 kdp_votes，返回 {kdp_id: chosen_option}。"""
    votes: dict[str, str] = {}
    raw_votes = agent_data.get("kdp_votes", [])
    if not isinstance(raw_votes, list):
        return votes
    for vote_item in raw_votes:
        if not isinstance(vote_item, dict):
            continue
        kdp_id = vote_item.get("kdp_id", "")
        chosen = vote_item.get("chosen_option", NOT_APPLICABLE)
        if kdp_id:
            votes[kdp_id] = chosen if chosen else NOT_APPLICABLE
    return votes


def _build_matrix(
    agent_votes: dict[str, dict[str, str]],
    all_kdps: list[str],
) -> dict[str, dict[str, str]]:
    """
    构建严格 SA × KDP 矩阵。
    agent_votes: {agent_name: {kdp_id: chosen_option}}
    all_kdps: KDP 列表

    返回 {agent_name: {kdp_id: chosen_option_or_Not_Applicable}}
    """
    matrix: dict[str, dict[str, str]] = {}
    for agent, votes in agent_votes.items():
        matrix[agent] = {}
        for kdp in all_kdps:
            matrix[agent][kdp] = votes.get(kdp, NOT_APPLICABLE)
    return matrix


def aggregate_votes(sa_outputs_dir: Path) -> tuple[dict, dict]:
    """
    主聚合逻辑。扫描 sa_outputs_dir 下所有 JSON，提取并规范化 kdp_votes。

    Returns:
        (votes_matrix: dict, report: dict)
    """
    sa_dir = Path(sa_outputs_dir)
    if not sa_dir.exists():
        raise FileNotFoundError(f"sa-outputs-dir not found: {sa_dir}")

    # 收集文件
    scan_paths = [sa_dir]
    sa_subdir = sa_dir / "sa_outputs"
    if sa_subdir.is_dir():
        scan_paths.append(sa_subdir)

    agent_votes: dict[str, dict[str, str]] = {}
    seen_files: set[Path] = set()
    sources: list[str] = []
    warnings: list[str] = []

    for scan_path in scan_paths:
        for json_file in sorted(scan_path.glob("*.json")):
            if json_file in seen_files:
                continue
            seen_files.add(json_file)
            name = json_file.name

            if name == "all_sa_outputs.json":
                # 旧版聚合文件 (dict 或 list 格式均支持)
                try:
                    with open(json_file, encoding="utf-8") as f:
                        data = json.loads(f.read(), strict=False)
                except json.JSONDecodeError as e:
                    warnings.append(f"all_sa_outputs.json JSON parse error (skipped): {e}")
                    continue
                # 兼容 [{"agent":..., "output":...}] / [{"subagent":..., "output":...}] 列表格式
                if isinstance(data, list):
                    normalized_data = {}
                    for item in data:
                        if not isinstance(item, dict) or "output" not in item:
                            continue
                        agent_key = item.get("agent") or item.get("subagent") or item.get("name")
                        if agent_key:
                            normalized_data[agent_key] = item["output"]
                    data = normalized_data
                if isinstance(data, dict):
                    for agent_name, agent_data in data.items():
                        if not isinstance(agent_data, dict):
                            continue
                        an = _normalize_agent_name(agent_name)
                        if an not in agent_votes:
                            agent_votes[an] = {}
                        extracted = _extract_votes_from_sa_output(an, agent_data)
                        if extracted:
                            agent_votes[an].update(extracted)
                    sources.append(str(json_file))

            elif name == "votes.json":
                # 旧版 LLM 合并的 votes.json — 规范化
                try:
                    with open(json_file, encoding="utf-8") as f:
                        data = json.loads(f.read(), strict=False)
                except json.JSONDecodeError as e:
                    warnings.append(f"votes.json JSON parse error (skipped): {e}")
                    continue
                if isinstance(data, dict):
                    for agent_name, kdp_map in data.items():
                        if not isinstance(kdp_map, dict):
                            continue
                        an = _normalize_agent_name(agent_name)
                        if an not in agent_votes:
                            agent_votes[an] = {}
                        for kdp_id, chosen in kdp_map.items():
                            agent_votes[an][kdp_id] = chosen if chosen else NOT_APPLICABLE
                    sources.append(str(json_file))
                    warnings.append(f"votes.json (LLM-merged) re-normalized by deterministic aggregator")

            elif name in ("all_claims.json", "aggregation_report.json", "audit_instruction.txt"):
                pass  # skip

            elif re.match(r".*_seq\d+\.json$", name) or (
                name not in ("mdt_report.md", "mdt_report_draft.md", "mdt_report_final.md")
                and name.endswith(".json")
                and name not in ("NCCN_CNS_raw.json", "NCCN_CNS_image_page_map.json")
            ):
                # 新版单 SA 文件或未知 json，尝试提取 kdp_votes
                try:
                    with open(json_file, encoding="utf-8") as f:
                        data = json.loads(f.read(), strict=False)
                    if isinstance(data, dict) and "kdp_votes" in data:
                        # 从文件名推断 agent
                        from tools.aggregate_claims import _infer_agent_from_filename
                        an = _infer_agent_from_filename(name)
                        if an not in agent_votes:
                            agent_votes[an] = {}
                        extracted = _extract_votes_from_sa_output(an, data)
                        if extracted:
                            agent_votes[an].update(extracted)
                            sources.append(str(json_file))
                except Exception:
                    pass

    # 确定所有出现过的 KDP（标准 KDP 优先，附加非标准 KDP）
    observed_kdps: set[str] = set()
    for votes in agent_votes.values():
        observed_kdps.update(votes.keys())
    all_kdps = list(STANDARD_KDPS)
    for k in sorted(observed_kdps):
        if k not in all_kdps:
            all_kdps.append(k)

    # 构建矩阵
    matrix = _build_matrix(agent_votes, all_kdps)

    # per_kdp_summary: 每个 KDP 的选项分布
    per_kdp: dict[str, Any] = {}
    for kdp in all_kdps:
        option_counts: dict[str, int] = {}
        for agent, votes in matrix.items():
            opt = votes.get(kdp, NOT_APPLICABLE)
            option_counts[opt] = option_counts.get(opt, 0) + 1
        per_kdp[kdp] = {"option_counts": option_counts}

    report = {
        "agents": list(matrix.keys()),
        "kdps": all_kdps,
        "total_votes_filled": sum(
            1
            for agent_v in matrix.values()
            for v in agent_v.values()
            if v != NOT_APPLICABLE
        ),
        "per_kdp": per_kdp,
        "sources_scanned": sources,
        "warnings": warnings,
    }

    return matrix, report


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
        description="TiantanBM aggregate_votes — 确定性 KDP Votes 聚合器 (WP-C)"
    )
    parser.add_argument(
        "--sa-outputs-dir",
        default=None,
        help="包含 SA 输出 JSON 的目录（或 case run 根目录）。默认读取 RUN_DIR/active_run_dir.txt/latest run_*",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="输出 votes.json 的路径（默认: --sa-outputs-dir/votes.json）",
    )
    parser.add_argument(
        "--report-out",
        default=None,
        help="输出 votes_report.json 的路径（默认与 --out 同目录）",
    )
    args = parser.parse_args()

    sa_dir = _resolve_run_dir(args.sa_outputs_dir)
    # --out 省略时，输出到 sa_outputs_dir 同目录，避免 LLM 手写绝对路径拼写出错
    out_path = Path(args.out).resolve() if args.out else sa_dir / "votes.json"
    report_out = (
        Path(args.report_out)
        if args.report_out
        else out_path.parent / "votes_report.json"
    )

    # escape hatch: MDT_AGGREGATOR_MODE=legacy 时跳过
    if os.environ.get("MDT_AGGREGATOR_MODE", "").lower() == "legacy":
        print(
            "[aggregate_votes] MDT_AGGREGATOR_MODE=legacy detected. "
            "Skipping deterministic aggregation — LLM-merge path active.",
            file=sys.stderr,
        )
        sys.exit(0)

    matrix, report = aggregate_votes(sa_dir)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(matrix, f, ensure_ascii=False, indent=2)

    with open(report_out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(
        f"[aggregate_votes] Done. {len(matrix)} agents, {len(report['kdps'])} KDPs. "
        f"Votes filled: {report['total_votes_filled']}. Output: {out_path}"
    )


if __name__ == "__main__":
    main()
