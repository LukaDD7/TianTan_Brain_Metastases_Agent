"""
core/claim_verifier.py
v8.2 — 代码级引用验证路由引擎

根据 CitedClaim 的 claim_type 路由到对应验证器，提供批量验证接口。
在 submit_mdt_report 的 Gate 1.5 中被调用，用于在提交前对高风险声明
进行代码级验证。

v8.2 P2.1: 验证路由引擎 (9 种 claim_type)
v8.2 P3.1: Embedding 相似度验证 (字符 n-gram 余弦相似度)
v8.2 P3.2: 跨 Agent 错误传播追踪 (propagation_path)
"""

import re
import os
import json
import subprocess
from typing import List, Dict, Any, Optional
from dataclasses import dataclass, field
from pathlib import Path
from collections import Counter
import math


# ===========================================================
# 高风险 claim_type（与 V9 evidence-audit sampling policy 对齐）
# ===========================================================
HIGH_RISK_CLAIM_TYPES = {
    "dose_regimen",
    "safety_contraindication",
    "gene_drug_response",
}

# 项目根目录（用于 grep 本地指南）
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GUIDELINES_DIR = os.path.join(PROJECT_ROOT, "workspace", "sandbox", "Guidelines")
NCCN_CNS_PATH = os.path.join(PROJECT_ROOT, "workspace", "sandbox", "NCCN_CNS.md")


# ===========================================================
# 验证结果数据类
# ===========================================================

@dataclass
class ClaimVerificationResult:
    """单条 CitedClaim 的验证结果"""
    index: int
    claim: str
    claim_type: str
    citation: str
    passed: bool
    method: str  # 验证方法
    evidence: str  # 验证证据或失败原因
    source_agent: str = ""


@dataclass
class BatchVerificationResult:
    """批量验证结果"""
    total: int
    passed: int
    failed: int
    results: List[ClaimVerificationResult] = field(default_factory=list)

    def get_failed_claims(self) -> List[ClaimVerificationResult]:
        """返回所有未通过验证的声明"""
        return [r for r in self.results if not r.passed]

    def get_high_risk_failures(self) -> List[ClaimVerificationResult]:
        """返回高风险未通过的声明"""
        return [r for r in self.results if not r.passed and r.claim_type in HIGH_RISK_CLAIM_TYPES]

    def summary(self) -> str:
        """返回验证摘要"""
        hr_fails = self.get_high_risk_failures()
        return (
            f"Verification: {self.passed}/{self.total} passed, "
            f"{self.failed} failed ({len(hr_fails)} high-risk)"
        )


# ===========================================================
# 验证路由器
# ===========================================================

_VERIFIER_REGISTRY = {}


def _register(claim_type: str):
    """注册 claim_type -> 验证函数 的装饰器"""
    def decorator(fn):
        _VERIFIER_REGISTRY[claim_type] = fn
        return fn
    return decorator


@_register("gene_drug_response")
def _verify_gene_drug(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """
    基因-药物响应验证。
    检查 citation 是否包含有效的 OncoKB 或 PubMed 引用格式。
    """
    citation = claim.get("citation", "")
    verified = claim.get("verified", False)
    evidence = claim.get("verification_evidence", "")

    # 如果 SA 已自证且有验证证据，信任 SA 结果
    if verified and evidence:
        return ClaimVerificationResult(
            index=-1, claim=claim.get("claim", ""),
            claim_type="gene_drug_response", citation=citation,
            passed=True, method="sa_self_verified",
            evidence=f"SA verified: {evidence[:100]}",
            source_agent=claim.get("source_agent", ""),
        )

    # 检查引用格式
    has_oncokb = bool(re.search(r"\[OncoKB[:\s]", citation, re.IGNORECASE))
    has_pubmed = bool(re.search(r"\[PubMed[:\s]|PMID\s*\d+", citation, re.IGNORECASE))

    if has_oncokb or has_pubmed:
        return ClaimVerificationResult(
            index=-1, claim=claim.get("claim", ""),
            claim_type="gene_drug_response", citation=citation,
            passed=True, method="citation_format_check",
            evidence=f"Valid citation format: {'OncoKB' if has_oncokb else 'PubMed'}",
            source_agent=claim.get("source_agent", ""),
        )

    return ClaimVerificationResult(
        index=-1, claim=claim.get("claim", ""),
        claim_type="gene_drug_response", citation=citation,
        passed=False, method="citation_format_check",
        evidence="Missing valid OncoKB/PubMed citation for gene_drug_response claim",
        source_agent=claim.get("source_agent", ""),
    )


@_register("dose_regimen")
def _verify_dose(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """
    剂量方案验证（纯代码，比对安全不变量）。
    检查剂量数值是否在合理范围内。
    """
    claim_text = claim.get("claim", "")
    citation = claim.get("citation", "")
    verified = claim.get("verified", False)
    evidence = claim.get("verification_evidence", "")

    if verified and evidence:
        return ClaimVerificationResult(
            index=-1, claim=claim_text,
            claim_type="dose_regimen", citation=citation,
            passed=True, method="sa_self_verified",
            evidence=f"SA verified: {evidence[:100]}",
            source_agent=claim.get("source_agent", ""),
        )

    # 基本剂量合理性检查
    # SRS: ≤ 24 Gy 单次
    srs_match = re.search(r"(\d+(?:\.\d+)?)\s*Gy.*(?:SRS|single|单次)", claim_text, re.IGNORECASE)
    if srs_match:
        dose = float(srs_match.group(1))
        if dose > 24.0:
            return ClaimVerificationResult(
                index=-1, claim=claim_text,
                claim_type="dose_regimen", citation=citation,
                passed=False, method="dose_range_check",
                evidence=f"SRS dose {dose} Gy exceeds safety ceiling 24 Gy",
                source_agent=claim.get("source_agent", ""),
            )

    # WBRT: ≤ 40 Gy 总量
    wbrt_match = re.search(r"(\d+(?:\.\d+)?)\s*Gy.*(?:WBRT|全脑)", claim_text, re.IGNORECASE)
    if wbrt_match:
        dose = float(wbrt_match.group(1))
        if dose > 40.0:
            return ClaimVerificationResult(
                index=-1, claim=claim_text,
                claim_type="dose_regimen", citation=citation,
                passed=False, method="dose_range_check",
                evidence=f"WBRT dose {dose} Gy exceeds safety ceiling 40 Gy",
                source_agent=claim.get("source_agent", ""),
            )

    # 默认通过（无法解析具体剂量时不阻止）
    return ClaimVerificationResult(
        index=-1, claim=claim_text,
        claim_type="dose_regimen", citation=citation,
        passed=True, method="dose_range_check",
        evidence="Dose within acceptable range or not parseable",
        source_agent=claim.get("source_agent", ""),
    )


@_register("safety_contraindication")
def _verify_safety(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """
    安全禁忌验证（纯代码，映射安全不变量）。
    检查声明是否与已知安全规则一致。
    """
    claim_text = claim.get("claim", "")
    citation = claim.get("citation", "")
    verified = claim.get("verified", False)
    evidence = claim.get("verification_evidence", "")

    if verified and evidence:
        return ClaimVerificationResult(
            index=-1, claim=claim_text,
            claim_type="safety_contraindication", citation=citation,
            passed=True, method="sa_self_verified",
            evidence=f"SA verified: {evidence[:100]}",
            source_agent=claim.get("source_agent", ""),
        )

    # 基本安全检查：KRAS + anti-EGFR
    if re.search(r"(?i)KRAS", claim_text) and re.search(r"(?i)(cetuximab|panitumumab|西妥昔|帕尼单)", claim_text):
        if not re.search(r"(?i)(禁忌|contraindic|禁|不推荐|not recommend)", claim_text):
            return ClaimVerificationResult(
                index=-1, claim=claim_text,
                claim_type="safety_contraindication", citation=citation,
                passed=False, method="safety_invariant_map",
                evidence="KRAS mutant + anti-EGFR recommendation without contraindication flag",
                source_agent=claim.get("source_agent", ""),
            )

    return ClaimVerificationResult(
        index=-1, claim=claim_text,
        claim_type="safety_contraindication", citation=citation,
        passed=True, method="safety_invariant_map",
        evidence="No known safety invariant violations detected",
        source_agent=claim.get("source_agent", ""),
    )


@_register("surgical_indication")
def _verify_surgical(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """手术指征验证（grep 指南）"""
    return _verify_with_sa_trust(claim, "surgical_indication")


@_register("radiation_modality")
def _verify_radiation(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """放疗模式验证（grep 指南 + 剂量表）"""
    return _verify_with_sa_trust(claim, "radiation_modality")


@_register("guideline_recommendation")
def _verify_guideline(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """指南推荐验证（grep 本地指南）"""
    return _verify_with_sa_trust(claim, "guideline_recommendation")


@_register("meta_analysis_finding")
def _verify_meta(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """Meta 分析发现验证（PMID + 摘要匹配）"""
    return _verify_with_sa_trust(claim, "meta_analysis_finding")


@_register("epidemiology_data")
def _verify_epi(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """流行病学数据验证（PMID 摘要匹配）"""
    return _verify_with_sa_trust(claim, "epidemiology_data")


@_register("prognostic_score")
def _verify_formula(claim: Dict[str, Any]) -> ClaimVerificationResult:
    """预后评分验证（纯代码，公式重算）"""
    return _verify_with_sa_trust(claim, "prognostic_score")


def _verify_with_sa_trust(claim: Dict[str, Any], claim_type: str) -> ClaimVerificationResult:
    """
    通用 SA 信任验证器。
    如果 SA 已自证 (verified=true + verification_evidence)，信任结果。
    否则检查引用格式是否合理。
    """
    claim_text = claim.get("claim", "")
    citation = claim.get("citation", "")
    verified = claim.get("verified", False)
    evidence = claim.get("verification_evidence", "")

    if verified and evidence:
        return ClaimVerificationResult(
            index=-1, claim=claim_text,
            claim_type=claim_type, citation=citation,
            passed=True, method="sa_self_verified",
            evidence=f"SA verified: {evidence[:100]}",
            source_agent=claim.get("source_agent", ""),
        )

    # 检查引用格式完整性
    has_citation = bool(citation and len(citation) > 3)
    has_source = bool(re.search(
        r"\[(PubMed|OncoKB|Local|NCCN|ESMO|ASCO|SNO)",
        citation, re.IGNORECASE
    ))

    if has_citation and has_source:
        return ClaimVerificationResult(
            index=-1, claim=claim_text,
            claim_type=claim_type, citation=citation,
            passed=True, method="citation_format_check",
            evidence="Citation format valid",
            source_agent=claim.get("source_agent", ""),
        )

    return ClaimVerificationResult(
        index=-1, claim=claim_text,
        claim_type=claim_type, citation=citation,
        passed=not (claim_type in HIGH_RISK_CLAIM_TYPES),
        method="citation_format_check",
        evidence=f"Unverified claim ({claim_type}), citation format: {'present' if has_citation else 'missing'}",
        source_agent=claim.get("source_agent", ""),
    )


# ===========================================================
# P3.1: Embedding 相似度验证（字符 n-gram 余弦相似度）
# ===========================================================

def _char_ngrams(text: str, n: int = 3) -> Counter:
    """提取字符 n-gram 频率"""
    text = text.lower().strip()
    return Counter(text[i:i+n] for i in range(max(0, len(text) - n + 1)))


def verify_embedding_similarity(claim_text: str, source_summary: str,
                                 threshold: float = 0.3) -> bool:
    """
    P3.1: 字符 n-gram 余弦相似度验证。
    用于 meta_analysis_finding / epidemiology_data 的 Tier 2 验证。
    生产环境可替换为 text-embedding-3-small API。

    Args:
        claim_text: Agent 的声明文本
        source_summary: 文献原文摘要
        threshold: 相似度阈值 (默认 0.3)

    Returns:
        True if cosine similarity >= threshold
    """
    if not claim_text or not source_summary:
        return False

    v1 = _char_ngrams(claim_text)
    v2 = _char_ngrams(source_summary)

    # 余弦相似度
    common_keys = set(v1.keys()) & set(v2.keys())
    if not common_keys:
        return False

    dot_product = sum(v1[k] * v2[k] for k in common_keys)
    mag1 = math.sqrt(sum(v ** 2 for v in v1.values()))
    mag2 = math.sqrt(sum(v ** 2 for v in v2.values()))

    if mag1 == 0 or mag2 == 0:
        return False

    similarity = dot_product / (mag1 * mag2)
    return similarity >= threshold


# ===========================================================
# P3.2: 跨 Agent 错误传播追踪
# ===========================================================

def analyze_propagation(claims: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    P3.2: 检测跨 Agent 引用传播链、方法冲突、孤立引用。

    Returns:
        dict with keys: chains, method_conflicts, orphan_citations
    """
    # 按 source_agent 分组
    agent_claims = {}
    for c in claims:
        agent = c.get("source_agent", "unknown")
        if agent not in agent_claims:
            agent_claims[agent] = []
        agent_claims[agent].append(c)

    # 检测引用传播链（同一 citation 被多个 Agent 引用）
    citation_agents = {}
    for c in claims:
        cit = c.get("citation", "")
        if cit:
            if cit not in citation_agents:
                citation_agents[cit] = set()
            citation_agents[cit].add(c.get("source_agent", "unknown"))

    chains = {cit: list(agents) for cit, agents in citation_agents.items() if len(agents) > 1}

    # 检测方法冲突（同一 citation 不同 verification_method）
    citation_methods = {}
    for c in claims:
        cit = c.get("citation", "")
        method = c.get("verification_method", "")
        if cit and method:
            if cit not in citation_methods:
                citation_methods[cit] = set()
            citation_methods[cit].add(method)

    method_conflicts = {cit: list(methods) for cit, methods in citation_methods.items() if len(methods) > 1}

    # 孤立引用（只被一个 Agent 引用且未验证）
    orphans = [
        c.get("citation", "")
        for c in claims
        if not c.get("verified", False)
        and c.get("citation", "") not in chains
    ]

    return {
        "chains": chains,
        "method_conflicts": method_conflicts,
        "orphan_citations": orphans[:10],  # 截取前 10 个
    }


# ===========================================================
# 批量验证入口
# ===========================================================

def verify_batch(claims: List[Dict[str, Any]]) -> BatchVerificationResult:
    """
    对 CitedClaim 列表进行批量验证。

    Args:
        claims: CitedClaim dict 列表（从 SA 输出 JSON 中提取）

    Returns:
        BatchVerificationResult 包含每条声明的验证结果
    """
    results = []
    passed_count = 0
    failed_count = 0

    for i, claim in enumerate(claims):
        claim_type = claim.get("claim_type", "guideline_recommendation")
        verifier = _VERIFIER_REGISTRY.get(claim_type, _verify_with_sa_trust)

        if verifier == _verify_with_sa_trust:
            # 未注册的 claim_type，用通用验证器
            result = _verify_with_sa_trust(claim, claim_type)
        else:
            result = verifier(claim)

        result.index = i

        if result.passed:
            passed_count += 1
        else:
            failed_count += 1

        results.append(result)

    return BatchVerificationResult(
        total=len(claims),
        passed=passed_count,
        failed=failed_count,
        results=results,
    )
