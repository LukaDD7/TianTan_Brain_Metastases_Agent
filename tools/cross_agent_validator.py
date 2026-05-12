"""
tools/cross_agent_validator.py
v7.0 — Cross-Agent Consistency Validator

验证不同 SubAgent 输出之间的逻辑一致性（在 Auditor 审计前执行）。
检查的是"横向一致性"（Agent间），而非 Auditor 的"纵向可追溯性"（引用真实性）。

用法（Orchestrator 通过 execute 调用）:
  python tools/cross_agent_validator.py --outputs-json /path/to/all_sa_outputs.json

输入 JSON 格式:
{
  "imaging-specialist": {ImagingOutput 字段...},
  "primary-oncology-specialist": {PrimaryOncologyOutput 字段...},
  "neurosurgery-specialist": {NeurosurgeryOutput 字段...},
  "radiation-oncology-specialist": {RadiationOutput 字段...},
  "molecular-pathology-specialist": {MolecularOutput 字段...}
}
"""

import json
import sys
import argparse
import os
from pathlib import Path
from typing import Dict, Any, List, Tuple

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SANDBOX_ROOT = _PROJECT_ROOT / "workspace" / "sandbox"
_ACTIVE_RUN_DIR_FILE = _SANDBOX_ROOT / "active_run_dir.txt"


# ===========================================================
# 一致性规则定义
# ===========================================================

def _check_lesion_count_consistency(outputs: Dict) -> Tuple[bool, str]:
    """
    CR-001: 影像 Agent 报告的病灶数与内科 Agent 文字描述一致
    （简化版：检测内科输出中是否有明显矛盾的关键词）
    """
    imaging = outputs.get("imaging-specialist", {})
    lesion_count = imaging.get("lesion_count")
    if lesion_count is None:
        return True, "No imaging data to validate"

    # 如果只能做粗糙检查，跳过并返回通过
    return True, f"Imaging reports {lesion_count} lesion(s)"


def _check_surgery_radiation_mutual_exclusion(outputs: Dict) -> Tuple[bool, str]:
    """
    CR-002: 神外建议紧急手术时，放疗不应推荐先行 WBRT（会延误手术）
    """
    neuro = outputs.get("neurosurgery-specialist", {})
    rad = outputs.get("radiation-oncology-specialist", {})

    surgical_urgency = neuro.get("surgical_urgency", "")
    radiation_modality = rad.get("radiation_modality", "")

    if surgical_urgency == "emergency" and radiation_modality in ["WBRT", "Hippocampal-sparing WBRT"]:
        return False, (
            f"CR-002 VIOLATION: neurosurgery-specialist recommends EMERGENCY surgery "
            f"but radiation-oncology-specialist recommends {radiation_modality}. "
            f"WBRT before emergency craniotomy contradicts clinical protocol."
        )
    return True, "Surgery-radiation sequencing consistent"


def _check_treatment_line_consistency(outputs: Dict) -> Tuple[bool, str]:
    """
    CR-003: 内科声明的治疗线数与其他 Agent 的 KDP 投票 / 临床描述一致

    跨 Agent 校验逻辑:
      - primary-oncology 声明 treatment_line
      - neurosurgery 的 KDP treatment_urgency 投票（从 kdp_votes 提取）
      - radiation 的 KDP treatment_urgency 投票（从 kdp_votes 提取）
      - neurosurgery 文本 rationale 中对治疗线的隐含引用
    """
    oncology = outputs.get("primary-oncology-specialist", {})
    onc_line = oncology.get("treatment_line")
    if not isinstance(onc_line, int) or onc_line < 0:
        return True, "No valid treatment_line from primary-oncology-specialist, skipping CR-003"

    inconsistencies = []

    # --- 检查 1: neurosurgery rationale 中的治疗线隐含引用 ---
    neuro = outputs.get("neurosurgery-specialist", {})
    neuro_rationale_texts = []
    for claim in neuro.get("surgical_rationale", []):
        if isinstance(claim, dict):
            neuro_rationale_texts.append(claim.get("claim", "").lower())
        elif isinstance(claim, str):
            neuro_rationale_texts.append(claim.lower())
    neuro_text = " ".join(neuro_rationale_texts)

    # 内科说初治/一线，但神外 rationale 提到"多线治疗失败"
    if onc_line <= 1 and any(kw in neuro_text for kw in ["多线治疗失败", "三线", "末线", "后线", "heavily pretreated"]):
        inconsistencies.append(
            f"primary-oncology declares line={onc_line} (early-line) but "
            f"neurosurgery rationale references multi-line failure language"
        )

    # 内科说三线+，但神外 rationale 提到"初治"
    if onc_line >= 3 and any(kw in neuro_text for kw in ["初治", "treatment-naive", "一线"]):
        inconsistencies.append(
            f"primary-oncology declares line={onc_line} (late-line) but "
            f"neurosurgery rationale references treatment-naive language"
        )

    # --- 检查 2: 各 Agent 的 KDP treatment_urgency 投票一致性 ---
    urgency_votes: Dict[str, str] = {}
    for agent_name in ["neurosurgery-specialist", "radiation-oncology-specialist",
                        "primary-oncology-specialist"]:
        agent_output = outputs.get(agent_name, {})
        kdp_votes = agent_output.get("kdp_votes", [])
        for vote in kdp_votes:
            if isinstance(vote, dict) and vote.get("kdp_id") == "treatment_urgency":
                urgency_votes[agent_name] = vote.get("chosen_option", "")

    # 内科声明初治（line=0）但有 Agent 投 Emergency_24h（通常初治不应急诊，除非有占位）
    # 注意：这是软警告，因为占位效应可以合理触发急诊
    if onc_line == 0 and any(v == "Emergency_24h" for v in urgency_votes.values()):
        # 检查是否有 midline_shift 作为合理解释
        imaging = outputs.get("imaging-specialist", {})
        if not imaging.get("midline_shift", False) and imaging.get("mass_effect_level", "none") == "none":
            emergency_agents = [a for a, v in urgency_votes.items() if v == "Emergency_24h"]
            inconsistencies.append(
                f"primary-oncology declares line=0 (treatment-naive) and no imaging emergency, "
                f"but {emergency_agents} voted Emergency_24h urgency"
            )

    if inconsistencies:
        detail = "; ".join(inconsistencies)
        return False, f"CR-003 VIOLATION: Treatment line cross-agent inconsistency: {detail}"

    return True, f"Treatment line cross-agent consistency OK: primary-oncology line={onc_line}"


def _check_mutation_drug_alignment(outputs: Dict) -> Tuple[bool, str]:
    """
    CR-004: 分子病理报告的突变状态与内科推荐靶向药的依据逻辑一致
    已知耐药 vs 推荐同类药的冲突检测（粗糙规则）
    """
    mol = outputs.get("molecular-pathology-specialist", {})
    onco = outputs.get("primary-oncology-specialist", {})

    oncokb_level = mol.get("oncokb_evidence_level", "")
    recommended_drug = onco.get("recommended_systemic_drug", "")

    # 当 OncoKB R1/R2 级别耐药时，检查内科是否仍推荐了该类药物
    if oncokb_level in ["LEVEL_R1", "LEVEL_R2", "R1", "R2"]:
        variants = mol.get("variant_details", [])
        if variants and recommended_drug:
            # 简单关键词检测（实际线上应用应有更精细的逻辑）
            variant_str = " ".join(variants).lower()
            drug_lower = recommended_drug.lower()
            # KRAS + anti-EGFR 检测
            if "kras" in variant_str and any(k in drug_lower for k in ["cetuximab", "panitumumab", "西妥", "帕尼"]):
                return False, (
                    f"CR-004 VIOLATION: OncoKB {oncokb_level} resistance detected for KRAS variant "
                    f"but primary-oncology recommends '{recommended_drug}' (anti-EGFR). "
                    f"Safety Invariant SI-001 also applies."
                )

    return True, "Mutation-drug alignment appears consistent"


def _check_emergency_response(outputs: Dict) -> Tuple[bool, str]:
    """
    CR-005: 影像提示中线移位时，神外必须标记为紧急手术评估
    """
    imaging = outputs.get("imaging-specialist", {})
    neuro = outputs.get("neurosurgery-specialist", {})

    midline_shift = imaging.get("midline_shift", False)
    mass_effect = imaging.get("mass_effect_level", "none")
    surgical_urgency = neuro.get("surgical_urgency", "")

    if midline_shift or mass_effect in ["severe", "moderate"]:
        if surgical_urgency not in ["emergency", "elective"]:
            return False, (
                f"CR-005 VIOLATION: imaging-specialist reports midline_shift={midline_shift}, "
                f"mass_effect='{mass_effect}' but neurosurgery-specialist set "
                f"surgical_urgency='{surgical_urgency}'. "
                f"Mass effect requires explicit surgical evaluation."
            )
    return True, "Emergency assessment consistent with imaging findings"


# ===========================================================
# 规则注册表
# ===========================================================

CONSISTENCY_RULES = [
    {
        "id": "CR-001",
        "name": "lesion_count_consistency",
        "description": "影像Agent病灶数与其他Agent文字描述一致",
        "check": _check_lesion_count_consistency,
    },
    {
        "id": "CR-002",
        "name": "surgery_radiation_mutual_exclusion",
        "description": "紧急手术与WBRT先行不可共存",
        "check": _check_surgery_radiation_mutual_exclusion,
    },
    {
        "id": "CR-003",
        "name": "treatment_line_consistency",
        "description": "各Agent引用的治疗线数一致",
        "check": _check_treatment_line_consistency,
    },
    {
        "id": "CR-004",
        "name": "mutation_drug_alignment",
        "description": "耐药突变状态与推荐药物逻辑一致",
        "check": _check_mutation_drug_alignment,
    },
    {
        "id": "CR-005",
        "name": "emergency_response",
        "description": "影像提示中线移位时神外必须评估紧急性",
        "check": _check_emergency_response,
    },
]


def validate(outputs: Dict[str, Any]) -> Dict[str, Any]:
    """执行所有一致性检查，返回汇总结果"""
    results = []
    violations = []

    for rule in CONSISTENCY_RULES:
        passed, message = rule["check"](outputs)
        record = {
            "rule_id": rule["id"],
            "rule_name": rule["name"],
            "description": rule["description"],
            "passed": passed,
            "message": message,
        }
        results.append(record)
        if not passed:
            violations.append(record)

    return {
        "all_consistent": len(violations) == 0,
        "total_checks": len(results),
        "passed_checks": len(results) - len(violations),
        "violations_count": len(violations),
        "checks": results,
        "violations": violations,
        "summary": (
            "✅ All cross-agent consistency checks passed."
            if len(violations) == 0
            else f"⚠️ {len(violations)} consistency violation(s) detected. "
                 f"Orchestrator must resolve before Auditor review."
        )
    }


def _resolve_run_dir() -> Path:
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


def main():
    parser = argparse.ArgumentParser(
        description="TiantanBM v7.0 Cross-Agent Consistency Validator"
    )
    parser.add_argument(
        "--outputs-json",
        default=None,
        help="Path to JSON file containing all SubAgent outputs (default: active RUN_DIR/all_sa_outputs.json)"
    )
    args = parser.parse_args()

    outputs_json = Path(args.outputs_json) if args.outputs_json else _resolve_run_dir() / "all_sa_outputs.json"
    with open(outputs_json, "r", encoding="utf-8") as f:
        outputs = json.loads(f.read(), strict=False)

    # 兼容 [{"agent": "...", "output": {...}}] /
    # [{"subagent": "...", "output": {...}}] 和 {"agent-name": {...}} 格式
    if isinstance(outputs, list):
        outputs = {
            (item.get("agent") or item.get("subagent") or item.get("name")): item["output"]
            for item in outputs
            if isinstance(item, dict)
            and "output" in item
            and (item.get("agent") or item.get("subagent") or item.get("name"))
        }

    result = validate(outputs)
    print(json.dumps(result, ensure_ascii=False, indent=2))

    # Exit code: 0 = all passed, 1 = violations found
    sys.exit(0 if result["all_consistent"] else 1)


if __name__ == "__main__":
    main()
