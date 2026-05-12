"""
tools/audit_sampler.py
v8.2 — 代码级审计抽检器

从 SA 输出的 CitedClaim 列表中，按 verified 状态和 claim_type 分层抽样，
生成具体的抽检指令供 Orchestrator 传给 Auditor。

v8.2 新增:
  - P3.3: 低 confidence 自动升级审计 (confidence < 0.5 → full_audit)

用法:
  python tools/audit_sampler.py --claims-json /path/to/claims.json --patient-id CASE-001
"""
import random
import json
import argparse
import os
from typing import List, Dict, Any, Optional
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SANDBOX_ROOT = _PROJECT_ROOT / "workspace" / "sandbox"
_ACTIVE_RUN_DIR_FILE = _SANDBOX_ROOT / "active_run_dir.txt"


# 高风险 claim_type，这些永远 100% 审计
HIGH_RISK_CLAIM_TYPES = {
    "dose_regimen",
    "safety_contraindication",
    "gene_drug_response",
}

# 抽检比例配置
SPOT_CHECK_RATIO = 0.15
MIN_SPOT_CHECK = 2
MAX_SPOT_CHECK = 5

# P3.3: 低 confidence 自动升级阈值
LOW_CONFIDENCE_THRESHOLD = 0.5


def stratified_sample(
    claims: List[Dict[str, Any]],
    spot_check_ratio: float = SPOT_CHECK_RATIO,
    min_spot_check: int = MIN_SPOT_CHECK,
    max_spot_check: int = MAX_SPOT_CHECK,
    seed: Optional[int] = None,
) -> Dict[str, Any]:
    """
    对 CitedClaim 列表做分层抽样。

    分层逻辑:
    - verified=false → full_audit (必须完整审计)
    - verified=true + 高风险 claim_type → full_audit
    - verified=true + confidence < 0.5 → full_audit (P3.3 低置信自动升级)
    - verified=true + 低风险 → 随机抽检 spot_check_ratio
    - 其余 → skip

    Returns:
        dict with keys: full_audit, spot_check, skip, summary, audit_instruction
    """
    if seed is not None:
        random.seed(seed)

    full_audit_indices = []
    spot_check_candidates = []
    low_confidence_escalated = []  # P3.3

    for i, claim in enumerate(claims):
        verified = claim.get("verified", False)
        claim_type = claim.get("claim_type", "guideline_recommendation")
        confidence = claim.get("confidence", 0.7)

        if not verified:
            full_audit_indices.append(i)
        elif claim_type in HIGH_RISK_CLAIM_TYPES:
            full_audit_indices.append(i)
        elif confidence < LOW_CONFIDENCE_THRESHOLD:
            # P3.3: 低置信度自动升级到完整审计
            full_audit_indices.append(i)
            low_confidence_escalated.append(i)
        else:
            spot_check_candidates.append(i)

    n_spot_check = max(
        min_spot_check,
        min(max_spot_check, int(len(spot_check_candidates) * spot_check_ratio)),
    )

    if spot_check_candidates and n_spot_check > 0:
        spot_check_indices = random.sample(
            spot_check_candidates, min(n_spot_check, len(spot_check_candidates))
        )
    else:
        spot_check_indices = []

    skip_indices = [i for i in spot_check_candidates if i not in spot_check_indices]

    def _claim_preview(index: int) -> str:
        return str(claims[index].get("claim") or "")[:80]

    # 生成审计指令
    instruction_parts = []
    if full_audit_indices:
        instruction_parts.append(
            f"以下 {len(full_audit_indices)} 条引用必须执行完整三重审计（物理溯源+支撑一致性+EBM等级）："
            + "\n".join(
                f"  [{i}] {_claim_preview(i)}..."
                for i in full_audit_indices
            )
        )
    if spot_check_indices:
        instruction_parts.append(
            f"\n以下 {len(spot_check_indices)} 条引用为随机抽检（已验证+低风险），请执行完整审计验证 SA 自证的准确性："
            + "\n".join(
                f"  [{i}] {_claim_preview(i)}..."
                for i in spot_check_indices
            )
        )
    if skip_indices:
        instruction_parts.append(
            f"\n以下 {len(skip_indices)} 条引用已验证且低风险，跳过审计。"
        )

    return {
        "full_audit": full_audit_indices,
        "spot_check": spot_check_indices,
        "skip": skip_indices,
        "summary": {
            "total_claims": len(claims),
            "full_audit_count": len(full_audit_indices),
            "spot_check_count": len(spot_check_indices),
            "skip_count": len(skip_indices),
            "high_risk_count": sum(
                1 for c in claims if c.get("claim_type") in HIGH_RISK_CLAIM_TYPES
            ),
            "low_confidence_escalated": len(low_confidence_escalated),
        },
        "audit_instruction": "\n".join(instruction_parts),
    }


def write_instruction_file(claims: List[Dict[str, Any]], patient_id: str, sandbox_dir: str, seed: Optional[int] = None) -> str:
    """将 audit_instruction 写入文件，供 Auditor 自行读取（不依赖 Orchestrator 传入）。

    写入路径: /workspace/sandbox/audit_instruction_{patient_id}.txt
    """
    result = stratified_sample(claims, seed=seed)
    instruction = result['audit_instruction']

    # 高风险 claim_type 列表（供 Auditor 参考）
    high_risk = ", ".join(sorted(HIGH_RISK_CLAIM_TYPES))

    full_text = f"""# 审计指令 — 患者 {patient_id}
(由 audit_sampler.py 自动生成，请严格遵守)

## 分层结果摘要
- 总引用数: {result['summary']['total_claims']}
- 必须完整审计（full_audit）: {result['summary']['full_audit_count']} 条
- 随机抽检（spot_check）: {result['summary']['spot_check_count']} 条
- 跳过（skip）: {result['summary']['skip_count']} 条
- 低置信度自动升级: {result['summary']['low_confidence_escalated']} 条

## 高风险 claim_type（100% 完整审计）: {high_risk}

## 审计指令（严格按此执行）
{instruction}

## 执行要求
1. full_audit 条目 → 执行完整三重审计（物理溯源 + 支撑一致性 + EBM等级校验）
2. spot_check 条目 → 执行完整三重审计（验证 SA 自证准确性）
3. skip 条目 → **必须跳过**，不要对 skip 条目执行任何工具调用
4. 遵守效率约束：同一 grep 命令执行不超过 2 次（空结果立即停止）；最多 50 次工具调用
5. 不要自行决定审计范围，严格按上述分层结果执行
"""
    from pathlib import Path
    path = Path(sandbox_dir) / f"audit_instruction_{patient_id}.txt"
    with open(path, 'w', encoding='utf-8') as f:
        f.write(full_text)
    return str(path)


def generate_auditor_task(
    claims: List[Dict[str, Any]],
    patient_id: str,
    seed: Optional[int] = None,
) -> str:
    """
    生成传给 Auditor 的完整任务描述，包含分层抽样结果。
    Orchestrator 调用此函数替代手动写抽检指令。
    """
    result = stratified_sample(claims, seed=seed)

    return f"""## 审计任务 — 患者 {patient_id}

### 分层抽样结果
- 总引用数: {result['summary']['total_claims']}
- 必须完整审计: {result['summary']['full_audit_count']} 条 (verified=false + 高风险声明 + 低置信度)
- 随机抽检: {result['summary']['spot_check_count']} 条 (verified=true 低风险，代码随机选取)
- 跳过: {result['summary']['skip_count']} 条 (verified=true 低风险，未被抽中)
- 低置信度升级: {result['summary']['low_confidence_escalated']} 条 (confidence < {LOW_CONFIDENCE_THRESHOLD}，自动升级为完整审计)

### 高风险 claim_type (100% 审计): dose_regimen, safety_contraindication, gene_drug_response

### 审计指令
{result['audit_instruction']}

### 要求
1. 对"必须完整审计"的引用执行三重审计（物理溯源 + 支撑一致性 + EBM等级校验）
2. 对"随机抽检"的引用同样执行完整审计，验证 SA 自证的准确性
3. 若抽检发现问题，扩大审计范围：对同 claim_type 的所有 verified=true 引用重新审计
4. 输出 AuditorOutput JSON，包含 EGR / SCR / pass_threshold
"""


def load_sa_outputs(sandbox_dir: str, patient_id: str) -> List[Dict[str, Any]]:
    """
    从 sandbox 目录加载所有 SA 输出的 CitedClaim。
    扫描 sa_output_*_{patient_id}.json 文件。
    """
    sandbox = Path(sandbox_dir)
    all_claims = []

    for sa_file in sandbox.glob(f"sa_output_*_{patient_id}.json"):
        try:
            with open(sa_file) as f:
                data = json.load(f)
            agent_name = data.get("agent_name", sa_file.stem)

            for key in [
                "imaging_citations", "oncology_citations", "surgical_rationale",
                "radiation_citations", "molecular_citations", "citations",
            ]:
                if key in data and isinstance(data[key], list):
                    for claim in data[key]:
                        if isinstance(claim, dict):
                            claim["source_agent"] = agent_name
                            all_claims.append(claim)
        except (json.JSONDecodeError, KeyError):
            continue

    return all_claims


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


def _infer_patient_id(run_dir: Path) -> str:
    if run_dir.name.startswith("run_"):
        parts = run_dir.name.split("_")
        if len(parts) >= 2:
            return parts[1]
    return "unknown"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="CitedClaim 分层审计抽检器")
    parser.add_argument("--claims-json", default=None, help="CitedClaim 列表 JSON 文件（默认: active RUN_DIR/all_claims.json）")
    parser.add_argument("--patient-id", default=None, help="患者 ID（默认从 active RUN_DIR 推断）")
    parser.add_argument("--seed", type=int, default=None, help="随机种子（可复现）")
    parser.add_argument("--write-instruction", action="store_true",
                        help="将 audit_instruction 写入 audit_instruction_{patient_id}.txt")
    args = parser.parse_args()

    run_dir = _resolve_run_dir()
    claims_json = Path(args.claims_json) if args.claims_json else run_dir / "all_claims.json"
    patient_id = args.patient_id or _infer_patient_id(run_dir)

    with open(claims_json) as f:
        claims = json.load(f)

    task = generate_auditor_task(claims, patient_id, seed=args.seed)
    print(task)

    if args.write_instruction:
        sandbox_dir = str(claims_json.parent)
        path = write_instruction_file(claims, patient_id, sandbox_dir, seed=args.seed)
        print(f"\n[audit_sampler] Instruction file written to: {path}")
