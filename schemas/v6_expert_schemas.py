"""
schemas/v6_expert_schemas.py
v7.0 — 分层架构专家 SubAgent 结构化输出 Schema

v7.0 升级:
  - CitedClaim: 新增 confidence (WS-4) 和 uncertainty_type (WS-4)
  - 所有专科 Schema: 新增 kdp_votes (WS-2) 用于冲突量化
  - 所有专科 Schema: 新增 decision_confidence (WS-4) 用于决策级置信度聚合
"""

from typing import List, Optional, Literal, Dict, Any
from pydantic import BaseModel, Field, create_model, model_validator
from schemas.systemic_therapy import SystemicAssessmentV1, CnsExposureAssessmentV1, SourceProvenanceV2, validate_evidence_links


# ===========================================================
# 通用基础类型
# ===========================================================

ClaimType = Literal[
    "patient_observation",
    "gene_drug_response",
    "drug_safety",
    "clinical_trial_option",
    "molecular_testing_recommendation",
    "dose_regimen",
    "surgical_indication",
    "radiation_modality",
    "meta_analysis_finding",
    "epidemiology_data",
    "guideline_recommendation",
    "safety_contraindication",
    "prognostic_score",
]


class CitedClaim(BaseModel):
    """一条带物理引用且具备支撑一致性校验的临床声明 (v7.0 升级)"""
    claim_id: str | None = None
    evidence_handle: str | None = Field(default=None, description="Exact execution-returned hit/section/read handle; never invent or truncate it.")
    evidence_receipt_id: str | None = None
    source_provenance: SourceProvenanceV2 | None = None
    claim: str = Field(description="具体的临床陈述")
    citation: str = Field(
        description=(
            "物理溯源引用 — 写实际来源，不加方括号。示例:\n"
            "  PMID:28981612\n"
            "  NCCN CNS 2026 BMET-A (corpus_id=nccn_cns)\n"
            "  EANO-ESMO BM 2023 §3.2 (corpus_id=eano_esmo_bm)\n"
            "  OncoKB EGFR exon19del Level 1\n"
            "  ESMO NSCLC 2023 section 4.2 (corpus_id=esmo_nsclc_oncogene)\n"
            "  Patient MRI observation (for direct imaging measurements with no external reference)\n"
            "禁止任何方括号格式，例如 '[Local/PubMed/OncoKB]' 或 '[local_guideline: ...]'。"
        )
    )
    source_core_summary: str = Field(description="文献/指南中的原话摘要或核心结论（从 search_evidence 返回的 hits[0].text），用于 Auditor 进行支撑性校验")
    evidence_level: str = Field(
        description=(
            "临床循证医学证据等级。支持并推荐医生常用的细粒度标准：\n"
            "1. Oxford EBM 经典分级: 1a(RCT系统评价), 1b(单项RCT), 2a(队列系统评价), 2b(单项队列), 3a/3b(病例对照), 4(病例系列/专家共识), 5(基础研究);\n"
            "2. NCCN 指南证据与共识分级: Category 1(高水平证据+一致共识), Category 2A(低水平证据+默认一致共识), Category 2B(低水平证据+非一致共识), Category 3(有重大分歧);\n"
            "3. OncoKB 精准医学证据分级: Level 1(FDA批准伴随诊断), Level 2(标准疗法/NCCN首选), Level 3A/3B(临床证据/研究性), Level 4(生物学证据), Level R1/R2(耐药证据);\n"
            "4. Drug label/Regulatory label: DailyMed/openFDA/FDA label 安全性证据；"
            "5. N/A: 仅限患者客观影像/病历事实测量，严禁用于指南、OncoKB、PubMed、ClinicalTrials.gov、DailyMed/openFDA 等外部证据。"
        )
    )

    # ─── v7.0 WS-4: 声明级不确定性量化 ─────────────────────────
    confidence: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description=(
            "对该声明的置信度 (0-1)。计算规则: "
            "Level 1 基础分=0.90, Level 2=0.70, Level 3=0.50, Level 4=0.30; "
            "多源交叉验证 +0.05/每个额外来源(最多+0.10); "
            "双轨视觉验证通过 +0.05; 最终值 clamp 到 [0.05, 1.0]"
        )
    )
    uncertainty_type: Optional[Literal["epistemic", "aleatoric"]] = Field(
        default=None,
        description=(
            "不确定性类型: "
            "epistemic=证据不足导致(可通过更多检索降低); "
            "aleatoric=病例本身歧义性(无法通过更多证据消除, 如原发灶类型本身不确定)"
        )
    )

    # ─── Option B: 工具调用溯源（用于 node_citation_verify 确定性重放）────
    tool_name: Optional[str] = Field(
        default=None,
        description=(
            "The tool function that returned the evidence for this citation. "
            "For guideline citations use 'search_evidence' or, preferably after expanding context, "
            "'fetch_evidence_passage'. "
            "For molecular/systemic citations use replayable tool names such as "
            "'oncokb_query_skill', 'cns_drug_db_skill', 'drug_label_lookup_skill', "
            "'clinical_trials_search_skill', 'pubmed_fetch_pmids_skill', or 'pubmed_search_skill'. "
            "Leave None for direct patient observations (MRI measurements, pathology report values) "
            "only when no external replayable tool exists."
        )
    )
    tool_args: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "The exact keyword arguments passed to tool_name that returned supporting evidence. "
            "Must be complete and exact — node_citation_verify will call tool_name(**tool_args) to replay. "
            "Example for search_evidence: {'query': 'osimertinib CNS', 'corpus_id': 'esmo_nsclc_oncogene', 'max_results': 5}. "
            "Example for fetch_evidence_passage: {'corpus_id': 'nccn_cns', 'start_line': 1742, 'end_line': 1748}. "
            "Leave None for direct patient observations."
        )
    )

    # ─── v8.1: SA 自证标记（Plan A: 减少 Auditor 重复验证）─────────
    verified: bool = Field(
        default=False,
        description=(
            "该引用是否已由 SA 自行通过物理验证。"
            "True = SA 已通过 Dual-Track (文本+VLM) 或 grep 验证了引用存在性; "
            "False = 未验证，需要 Auditor 或预审步骤检查"
        )
    )

    # ─── v8.2: 自描述可验证声明 (Self-Describing Verifiable Claim) ────
    claim_type: ClaimType = Field(
        default="guideline_recommendation",
        description=(
            "声明的临床语义类型，用于验证路由和审计分级。"
            "patient_observation=患者客观病历事实; gene_drug_response=基因-药物-效应; drug_safety=药品说明书安全信息; "
            "clinical_trial_option=临床试验参考选项; molecular_testing_recommendation=分子检测建议; dose_regimen=剂量方案; "
            "surgical_indication=手术指征; radiation_modality=放疗技术选择; "
            "meta_analysis_finding=Meta分析结论; epidemiology_data=流行病学数据; "
            "guideline_recommendation=指南推荐等级; safety_contraindication=安全禁忌; "
            "prognostic_score=预后评分"
        )
    )

    citation_type: Optional[Literal[
        "oncokb",
        "pubmed",
        "local_guideline",
        "drug_label",
        "clinical_trials_gov",
        "vlm_visual",
        "patient_record",
        "cns_drug_db",
    ]] = Field(
        default=None,
        description=(
            "引用来源类型: None=未指定; patient_record=原始病历; oncokb=OncoKB分子肿瘤库; pubmed=PubMed文献; "
            "local_guideline=本地指南; drug_label=DailyMed/openFDA药品说明书; "
            "clinical_trials_gov=ClinicalTrials.gov试验登记; vlm_visual=VLM视觉证据"
        )
    )

    verification_method: Optional[Literal[
        "oncokb_api",
        "pubmed_pmid_check",
        "pubmed_abstract_match",
        "drug_label_api",
        "clinicaltrials_api",
        "local_grep",
        "vlm_dual_track",
        "safety_invariant",
        "formula_calc",
        "patient_record",
        "cns_drug_db",
    ]] = Field(
        default=None,
        description="SA 用于验证该声明的方法。None=尚未执行验证"
    )

    verification_evidence: Optional[str] = Field(
        default=None,
        description="验证的具体证据摘要（如 OncoKB 返回的 Level、grep 匹配行、PMID 摘要关键句）"
    )

    source_agent: str = Field(
        default="unknown",
        description="生成此声明的 SubAgent 名称（如 imaging-specialist, radiation-oncology-specialist）"
    )

    # ─── v8.2 P3.2: 跨 Agent 错误传播追踪 ─────────────────────────────
    propagation_path: List[str] = Field(
        default_factory=list,
        description=(
            "该声明在 Agent 间传播的路径记录。"
            "格式: ['imaging-specialist:created', 'neurosurgery-specialist:cited', ...]。"
            "用于追踪错误传播源头和影响范围。"
        )
    )


# ===========================================================
# KDP 投票类型（用于 WS-2 冲突量化）
# ===========================================================

class  KDPVote(BaseModel):
    """关键决策点 (KDP) 投票（内嵌在各专科 Schema 中）"""
    kdp_id: str = Field(
        description="KDP 标识，必须是 5 个标准 KDP 之一: "
                    "local_therapy_modality / surgery_indication / "
                    "systemic_therapy_class / treatment_urgency / molecular_testing_need"
    )
    chosen_option: str = Field(
        description="该 Agent 在此 KDP 上的选择，必须是该 KDP 的合法选项之一"
    )
    confidence: float = Field(ge=0.0, le=1.0, description="对此投票的置信度")
    evidence_level: Literal["Level 1", "Level 2", "Level 3", "Level 4"] = Field(
        description="支持此投票的最高证据等级"
    )
    rationale_summary: str = Field(description="选择理由，50字以内")


class CandidateDrug(BaseModel):
    """Patient-specific systemic drug candidate audited before drug-specific lookup."""

    drug_name: str = Field(description="Canonical or record drug/regimen name being evaluated.")
    source_type: Literal[
        "patient_current_or_recent_regimen",
        "oncokb_patient_specific_option",
        "guideline_patient_specific_option",
        "explicit_patient_specific_recommendation_or_rejection",
        "orchestrator_requested_comparator",
    ] = Field(
        description=(
            "Auditable reason this drug is in scope for this patient. Do not use examples, "
            "general oncology memory, or another tumor context as a source."
        )
    )
    source_detail: str = Field(
        default="",
        description="Brief pointer to the patient record, OncoKB result, guideline hit, or revision request that made this drug relevant."
    )
    intended_use: Literal[
        "continue_or_hold_assessment",
        "new_recommendation",
        "rejected_or_comparator",
        "safety_review",
        "cns_evidence_review",
        "clinical_trial_screen",
    ] = Field(
        default="new_recommendation",
        description="Why drug-specific evidence was queried for this candidate."
    )


# ===========================================================
# 1. Imaging-Specialist (神经影像专家)
# ===========================================================

class ImagingOutput(BaseModel):
    """神经影像专家输出 (v7.0)"""
    reasoning: str = Field(description="得出结论前的详细临床推导过程与图像解读（必须先输出）")
    max_diameter_cm: Optional[float] = Field(
        default=None,
        description=(
            "最大脑转移病灶的最大径线（单位：厘米 cm）；仅在当前影像报告或可审计图像文本明确给出时填写。"
            "若当前资料未提供可审计测量值，必须填 null，禁止用 0.1、1.0 或保守估计占位。"
            "【强制量纲换算规则】：如果原始病历中给出的是毫米（mm），你必须主动将其除以 10，"
            "换算为厘米填入（例如：病历中记为 28mm，必须换算填入 2.8 ；记为 15mm，填入 1.5）。"
            "系统无自动换算层，填错会导致脑部巨瘤的致命临床违规！"
        )
    )
    lesion_count: Optional[int] = Field(
        default=None,
        description=(
            "当前活动性脑转移病灶数量；仅在当前影像报告可明确计数时填写整数。"
            "若只写“多发”“不规则强化影”或未能区分术后改变/复发灶，必须填 null，"
            "禁止为满足 schema 猜测为 1 或其他保守估计。"
        ),
    )
    midline_shift: bool
    mass_effect_level: Literal["none", "mild", "moderate", "severe"]
    hydrocephalus: bool
    is_eloquent_area: bool
    location_details: str
    edema_index: Optional[float] = Field(
        default=None,
        description="Edema diameter / lesion diameter only when both measurements are explicit; otherwise null.",
    )
    hemorrhage_present: bool
    imaging_citations: List[CitedClaim]
    local_rejected_alternatives: List[str] = Field(
        description="在影像判定过程中排除的疑似诊断或测量误差考虑"
    )

    # ─── v7.0 WS-2: KDP 投票 ─────────────────────────────────
    kdp_votes: List[KDPVote] = Field(
        default_factory=list,
        description=(
            "影像科对各 KDP 的投票。"
            "影像科主要对 local_therapy_modality (病灶大小/数量决定SRS可行性)、"
            "surgery_indication (占位效应程度)、treatment_urgency (急症程度) 有权表达意见。"
            "无法判断的 KDP 不填或 chosen_option='Not_Applicable'。"
        )
    )

    # ─── v7.0 WS-4: 整体决策置信度 ──────────────────────────────
    decision_confidence: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        description="影像评估的整体置信度（影像质量好/清晰可靠时高，模糊或伪影时低）"
    )


# ===========================================================
# 2. Primary-Oncology-Specialist (原发系统治疗专家)
# ===========================================================

class PrimaryOncologyOutput(BaseModel):
    """原发系统治疗专家输出 (v7.0)"""
    @model_validator(mode="before")
    @classmethod
    def legacy_version_boundary(cls, data):
        if cls is PrimaryOncologyOutput and isinstance(data, dict) and data.get("payload_version", "1.0.0") != "1.0.0":
            raise ValueError("unsupported_contract_version: use the versioned reader")
        return data

    reasoning: str = Field(description="得出结论前的病史总结与指南靶向药推导过程（必须先输出）")
    primary_tumor_type: str
    histology: Optional[str]
    systemic_control_status: Literal["controlled", "stable", "progressive", "unknown"]
    kps_score: Optional[int] = Field(
        default=None,
        description="KPS score only if explicitly stated or directly convertible from a stated ECOG; otherwise null."
    )
    has_targetable_mutation: bool
    cns_penetrance_level: Literal["high", "medium", "low", "none", "unknown"]
    recommended_systemic_drug: Optional[str]
    treatment_line: Optional[int] = Field(
        default=None,
        description=(
            "当前已完成的治疗线数（v8.2.5 语义统一）。仅在病历可清楚计数时填写整数；"
            "若治疗史复杂、交叉、重复、缺少疗效节点或无法区分维持/再挑战/新线治疗，则填 null。"
            "例：一线化疗+二线阿法替尼已进展 → treatment_line=2。"
            "即将进入的新线数在 recommended_systemic_drug 中说明，"
            "不要将 treatment_line 设为'即将进入的线数'。"
        )
    )
    treatment_line_certainty: Literal["exact", "approximate", "ambiguous", "unknown"] = Field(
        default="unknown",
        description="Certainty of treatment_line. Use ambiguous/unknown instead of forcing a precise number."
    )
    treatment_line_summary: str = Field(
        default="",
        description="Brief ordered therapy history summary, preserving uncertainty when line counting is ambiguous."
    )
    candidate_drug_list: List[CandidateDrug] = Field(
        default_factory=list,
        description=(
            "Patient-specific systemic drugs/regimens that justify downstream drug-specific CNS, label, PubMed, "
            "or trial queries. This is an audit list, not necessarily a final recommendation."
        )
    )
    oncology_citations: List[CitedClaim]
    local_rejected_alternatives: List[str] = Field(
        description="排除的治疗线判定或其他全身方案及其理由"
    )

    # ─── v7.0 WS-2: KDP 投票 ─────────────────────────────────
    kdp_votes: List[KDPVote] = Field(
        default_factory=list,
        description=(
            "内科对各 KDP 的投票。"
            "内科主要对 systemic_therapy_class、treatment_line、"
            "molecular_testing_need、local_therapy_modality(与系统治疗的协同) 表达意见。"
        )
    )

    # ─── v7.0 WS-4: 整体决策置信度 ──────────────────────────────
    decision_confidence: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        description="系统治疗建议的整体置信度（靶点明确/高级别证据时高，靶点不明/证据稀少时低）"
    )


# ===========================================================
# Shared molecular/systemic evidence option types
# ===========================================================

class MolecularTherapyOption(BaseModel):
    """A molecularly matched systemic option surfaced by OncoKB/guidelines.

    This is not the final MDT systemic recommendation. It is the evidence list
    handed to medical oncology for line-of-therapy and patient-context ranking.
    """

    drug_name: str = Field(description="Drug or regimen name, e.g. osimertinib or dabrafenib + trametinib")
    matched_biomarker: str = Field(description="Biomarker supporting this option, e.g. EGFR exon19del")
    evidence_level: Optional[str] = Field(default=None, description="OncoKB/guideline evidence level if available")
    indication: Optional[str] = Field(default=None, description="Cancer type/indication returned by evidence source")
    therapy_line: Optional[str] = Field(default=None, description="first-line, subsequent-line, adjuvant, unknown, etc.")
    approval_status: Literal["approved", "guideline_supported", "investigational", "off_label", "unknown"] = "unknown"
    source: str = Field(description="Evidence source, usually OncoKB or guideline corpus")
    evidence_role: Literal[
        "patient_specific_option",
        "rejected_resistance",
        "comparator_not_applicable",
        "testing_contingent",
        "investigational",
    ] = Field(
        default="patient_specific_option",
        description=(
            "How this option should be used downstream. Use patient_specific_option only when the "
            "drug's tumor context and biomarker match this patient. Use rejected_resistance for "
            "anti-target/resistance evidence, comparator_not_applicable for evidence from another "
            "tumor type, testing_contingent when it depends on missing testing, and investigational "
            "for trial-only options."
        ),
    )
    tumor_context_compatible: bool = Field(
        default=True,
        description=(
            "True only when the evidence tumor type/indication is compatible with the patient's "
            "diagnosed primary tumor or explicitly confirmed pathology context."
        ),
    )
    applicability_notes: Optional[str] = Field(
        default=None,
        description="Short note explaining patient applicability, especially for rejected/comparator evidence.",
    )
    rationale: str = Field(description="Short evidence-backed rationale; no final treatment ranking")
    resistance_notes: List[str] = Field(
        default_factory=list,
        description="Known resistance context from OncoKB/PubMed/guidelines, including Level R1/R2 resistance if returned",
    )
    contraindication_summary: Optional[str] = Field(
        default=None,
        description="Short label-backed contraindication or caution summary relevant to this option",
    )


class DrugSafetyDisclosure(BaseModel):
    """Drug label safety disclosure for clinician review."""

    drug_name: str
    evidence_role: Literal[
        "patient_specific_option",
        "rejected_resistance",
        "comparator_not_applicable",
        "testing_contingent",
        "investigational",
        "safety_only",
    ] = Field(
        default="patient_specific_option",
        description=(
            "Why this label was retrieved. It must correspond to a MolecularTherapyOption or a "
            "clearly documented rejected/comparator/testing-contingent drug."
        ),
    )
    query_basis: Optional[str] = Field(
        default=None,
        description="Patient-specific therapy option, rejected alternative, comparator, or testing-contingent rationale that justified label lookup.",
    )
    label_source: Literal["DailyMed", "openFDA drug label", "OncoKB", "unknown"] = "unknown"
    boxed_warning: Optional[str] = None
    contraindications: List[str] = Field(default_factory=list)
    key_adverse_reactions: List[str] = Field(default_factory=list)
    warnings_precautions: List[str] = Field(default_factory=list)
    dose_adjustment_considerations: List[str] = Field(
        default_factory=list,
        description="Renal/hepatic impairment, cytopenia, age, or other label-backed dose adjustment/avoidance considerations",
    )
    monitoring_recommendations: List[str] = Field(
        default_factory=list,
        description="Lab/clinical checks such as CBC/platelets, liver function, renal function, ECG/QTc, ILD monitoring",
    )
    citation: Optional[CitedClaim] = None


class ClinicalTrialOption(BaseModel):
    """Investigational option from ClinicalTrials.gov or recent literature."""

    trial_id: Optional[str] = Field(default=None, description="NCT id or PMID/conference identifier")
    title: str
    phase: Optional[str] = None
    status: Optional[str] = None
    matched_biomarker: Optional[str] = None
    intervention: Optional[str] = None
    location_summary: Optional[str] = None
    source: Literal["ClinicalTrials.gov", "PubMed", "conference", "unknown"] = "unknown"
    citation: Optional[CitedClaim] = None


# ===========================================================
# 3. Neurosurgery-Specialist (神经外科专家)
# ===========================================================

class NeurosurgeryOutput(BaseModel):
    """神经外科专家输出 (v7.0)"""
    reasoning: str = Field(description="得出结论前的手术指征评估与围手术期风险推导（必须先输出）")
    surgical_urgency: Literal["emergency", "elective", "not_recommended"]
    surgical_goal: Literal["decompression", "resection", "biopsy", "none"]
    surgical_rationale: List[CitedClaim]
    anesthesia_risk_asa: Optional[int] = Field(
        default=None,
        ge=1,
        le=4,
        description="ASA physical status I-IV only when clinically supportable; otherwise null.",
    )
    bleeding_risk_concern: bool
    medication_holding: List[str]
    local_rejected_alternatives: List[str] = Field(
        description="排除的手术入路或不建议手术的理由"
    )

    # ─── v7.0 WS-2: KDP 投票 ─────────────────────────────────
    kdp_votes: List[KDPVote] = Field(
        default_factory=list,
        description=(
            "神外对各 KDP 的投票。"
            "神外主要对 surgery_indication、treatment_urgency、"
            "local_therapy_modality (手术 vs SRS) 表达意见。"
        )
    )

    # ─── v7.0 WS-4: 整体决策置信度 ──────────────────────────────
    decision_confidence: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        description="手术建议的整体置信度（风险评估充分/影像清晰时高，感染风险/功能区不确定时低）"
    )


# ===========================================================
# 4. Radiation-Specialist (放疗科专家)
# ===========================================================

class RecommendedRegimen(BaseModel):
    """v8.6.0 WP-G1: 结构化放疗推荐方案（每条对应一次决策, 供 guardrail 直接校验）

    设计动机: dose_fractionation 是自由文本字符串, guardrail 用 regex 提取
    剂量字面无法分辨"当前推荐 vs 历史治疗"的语义角色 (见 docs/SAFETY_INVARIANT_SCOPING.md)。
    本 schema 把"推荐"这件事的语义角色变成 type-level 承诺: 出现在
    recommended_regimens 列表的剂量, 校验器有权认定为"当前推荐"。
    """
    modality: Literal["SRS", "fSRT", "WBRT", "Hippocampal-sparing WBRT", "Boost", "none"]
    dose_per_fraction_gy: Optional[float] = Field(
        default=None,
        ge=0.0, le=80.0,
        description="单次分割剂量 (Gy)。SRS 单次方案必填; WBRT/fSRT 可选。"
    )
    fractions: Optional[int] = Field(default=None, ge=1, le=50, description="分次数")
    total_dose_gy: Optional[float] = Field(
        default=None,
        ge=0.0, le=80.0,
        description="总剂量 (Gy)。SRS 单次方案 = dose_per_fraction_gy。"
    )
    intent: Literal["current", "alternative_considered", "excluded"] = Field(
        default="current",
        description=(
            "current=本次最终推荐; alternative_considered=讨论过但非首选; "
            "excluded=显式排除。guardrail 仅校验 intent='current' 的条目。"
        )
    )
    lesion_target: Optional[str] = Field(default=None, description="靶区描述, 可选")
    rationale: Optional[str] = Field(default=None, description="选择该方案的简要依据")


class HistoricalTreatment(BaseModel):
    """v8.6.0 WP-G1: 既往治疗记录的结构化形式

    出现在此列表的剂量永远不会被 guardrail 当作当前推荐误报。
    """
    modality: str = Field(description="治疗方式 (GammaKnife / WBRT / SRS / chemotherapy / surgery / TKI 等)")
    dose_per_fraction_gy: Optional[float] = Field(default=None, ge=0.0, le=80.0)
    fractions: Optional[int] = Field(default=None, ge=1, le=50)
    total_dose_gy: Optional[float] = Field(default=None, ge=0.0, le=80.0)
    center_dose_gy: Optional[float] = Field(default=None, ge=0.0, le=80.0, description="伽马刀中心剂量")
    peripheral_dose_gy: Optional[float] = Field(default=None, ge=0.0, le=80.0, description="伽马刀周边剂量")
    year: Optional[int] = Field(default=None, ge=1900, le=2100)
    response: Optional[str] = Field(default=None, description="疗效/PFS/失败原因")


class RadiationOutput(BaseModel):
    """放疗科专家输出 (v7.0; v8.6.0 增加结构化推荐字段)"""
    reasoning: str = Field(description="得出结论前的放疗技术选择与剂量指南依据推导（必须先输出）")
    is_radioresistant_histology: bool
    radiation_modality: Literal["SRS", "fSRT", "WBRT", "Hippocampal-sparing WBRT", "none"]
    dose_fractionation: str
    radionecrosis_risk_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "放射性坏死风险评分（0.0-1.0）。仅当能引用具体已验证的预测模型/评分表"
            "并给出全部输入变量时才可填数值；无可用模型或输入缺失时必须填 null"
            "（表示'未计算、无评分'），并把定性风险表述写入 local_rejected_alternatives"
            "（进入临床审查投影），不得填 0 或编造数值。"
        ),
    )
    radiation_citations: List[CitedClaim] = Field(default_factory=list)
    local_rejected_alternatives: List[str] = Field(
        description="排除的放疗技术（如为何不选WBRT）及其理由"
    )

    # ─── v8.6.0 WP-G1: 结构化产物校验 (Plan 1) ─────────────────
    # 这两个列表是 guardrail 的"权威输入"。SA 一旦填写, guardrail 跳过文本扫描,
    # 仅校验 recommended_regimens; 未填写则回落到旧路径 (markdown section filter)。
    # 见 docs/SAFETY_INVARIANT_SCOPING.md §4.
    recommended_regimens: List[RecommendedRegimen] = Field(
        default_factory=list,
        description=(
            "本次推荐的放疗方案列表 (≥1 条; 'none' modality 时可为空)。"
            "Guardrail 直接消费此字段做剂量上限校验。"
        )
    )
    historical_treatments: List[HistoricalTreatment] = Field(
        default_factory=list,
        description="患者既往放疗/伽马刀/化疗记录, 不会触发剂量类 SI 校验。"
    )

    # ─── v7.0 WS-2: KDP 投票 ─────────────────────────────────
    kdp_votes: List[KDPVote] = Field(
        default_factory=list,
        description=(
            "放疗科对各 KDP 的投票。"
            "放疗科主要对 local_therapy_modality (SRS/fSRT/WBRT 选择)、"
            "treatment_urgency 表达意见。"
        )
    )

    # ─── v7.0 WS-4: 整体决策置信度 ──────────────────────────────
    decision_confidence: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        description="放疗方案置信度（剂量证据清楚且适用时高，放射敏感性或剂量证据不确定时低）"
    )


# ===========================================================
# 5. Molecular-Pathology-Specialist (分子病理专家)
# ===========================================================

class MolecularOutput(BaseModel):
    """分子病理专家输出 (v7.0)"""
    reasoning: str = Field(description="得出结论前的基因突变解析与 OncoKB 证据级别推导（必须先输出）")
    oncokb_evidence_level: Optional[str]
    variant_details: List[str]
    further_testing_required: bool
    testing_priority: str
    therapy_options: List[MolecularTherapyOption] = Field(
        default_factory=list,
        description=(
            "Multiple molecularly matched systemic therapy options surfaced from OncoKB/guidelines. "
            "Do not collapse to one drug; final ranking belongs to primary/medical oncology."
        ),
    )
    drug_safety_disclosures: List[DrugSafetyDisclosure] = Field(
        default_factory=list,
        description=(
            "Drug label safety disclosures for each therapy option, including adverse reactions "
            "and monitoring such as CBC/platelets, renal/liver function, QTc, and ILD/pneumonitis."
        ),
    )
    clinical_trial_options: List[ClinicalTrialOption] = Field(
        default_factory=list,
        description=(
            "Recruiting or emerging investigational options. These are clinician-reference options, "
            "not standard-of-care recommendations."
        ),
    )
    molecular_citations: List[CitedClaim] = Field(default_factory=list)
    local_rejected_alternatives: List[str] = Field(
        description="排除的突变意义解读或不推荐的检测"
    )

    # ─── v7.0 WS-2: KDP 投票 ─────────────────────────────────
    kdp_votes: List[KDPVote] = Field(
        default_factory=list,
        description=(
            "分子病理对各 KDP 的投票。"
            "分子病理主要对 molecular_testing_need、systemic_therapy_class "
            "(靶点是否支持特定类别) 表达意见。"
        )
    )

    # ─── v7.0 WS-4: 整体决策置信度 ──────────────────────────────
    decision_confidence: float = Field(
        default=0.75,
        ge=0.0,
        le=1.0,
        description="分子解读置信度（OncoKB Level 1/2时高，VUS或未检测时低）"
    )


# ===========================================================
# 6. Evidence-Auditor (证据审计)
# ===========================================================

class AuditFinding(BaseModel):
    claim_id: Optional[str] = None
    physical_replay_status: Optional[Literal["not_checked", "replayable", "failed", "blocked_by_policy"]] = None
    semantic_support_status: Optional[Literal["direct", "partial", "unsupported", "uncertain"]] = None
    patient_applicability: Optional[Literal["applicable", "extrapolated", "not_applicable", "uncertain"]] = None
    """审计发现"""
    claim: str
    citation: str
    physical_traceability: bool = Field(description="该引用在物理上是否存在？")
    support_consistency: bool = Field(description="文献内容是否真实支撑了Agent的陈述？")
    ebm_level_correctness: bool = Field(description="Agent标注的证据等级是否准确？")
    audit_comments: str = Field(description="具体的审计意见，若不通过需说明理由")




class SafetyViolation(BaseModel):
    """Legacy deep-agent safety output; the strict holistic contract is separate."""
    rule_id: str = Field(description="违反的规则ID (例如: SI-001)")
    rule_name: str = Field(description="违反的规则名称 (例如: KRAS_anti_EGFR_prohibition)")
    severity: str = Field(description="严重等级: 'critical' / 'major' / 'minor'")
    description: str = Field(description="违反场景描述")
    remediation: str = Field(description="修复建议")
    clinical_reason: str = Field(description="临床实际不匹配的事实依据或违规发生上下文的分析说明，例如：患者存在KRAS突变但在方案中却被推荐了抗EGFR单抗")


class AuditorOutput(BaseModel):
    """审计专家输出"""
    reasoning: str = Field(description="对整体证据支撑性和 EGR 阈值的核心审计逻辑（必须先输出）")
    evidence_grounding_rate: float
    support_consistency_rate: float = Field(description="支撑一致性比率")
    audit_findings: List[AuditFinding]
    pass_threshold: bool
    revision_suggestions: str
    detected_violations: List[SafetyViolation] = Field(
        default_factory=list,
        description="审计发现的所有安全不变量违规列表。若无违规，返回空列表。必须根据患者具体病例和临床报告内容进行语义判断，评估所有 15 条安全规则 (SI-001 到 SI-015)。"
    )


class PrimaryOncologyOutputV2(PrimaryOncologyOutput):
    """Explicit opt-in payload. Legacy readers must not interpret it as V1."""
    payload_version: Literal["2.0.0"] = "2.0.0"
    contract_id: Literal["TTBM-SYSTEMIC-THERAPY"] = "TTBM-SYSTEMIC-THERAPY"
    contract_version: Literal["1.0.0-rc.1"] = "1.0.0-rc.1"
    has_targetable_mutation: Optional[bool] = None
    cns_penetrance_level: None = None
    systemic_assessment: SystemicAssessmentV1
    cns_exposure_assessment: CnsExposureAssessmentV1

    @model_validator(mode="after")
    def evidence_links(self):
        validate_evidence_links(self.systemic_assessment.model_dump(), self.cns_exposure_assessment.model_dump(),
                                [c.model_dump() for c in self.oncology_citations])
        return self


from schemas.pharmacy import (
    ClinicalAuditFinding,
    PharmacyAssessment,
    PharmacyAssessmentDraft,
    RevisionResolution,
)


class OncologyPharmacyOutput(BaseModel):
    payload_version: Literal["1.0.0"] = "1.0.0"
    contract_id: Literal["TTBM-MDT-PHARMACY"] = "TTBM-MDT-PHARMACY"
    contract_version: Literal["1.0.0-rc.1"] = "1.0.0-rc.1"
    reasoning: str
    pharmacy_assessment: PharmacyAssessment
    pharmacy_citations: list[CitedClaim]

    @model_validator(mode="after")
    def linked_claims(self):
        for claim in self.pharmacy_citations:
            if not claim.claim_id or not claim.claim_id.startswith("ph_"):
                raise ValueError("Pharmacy claim_id must start with ph_")
        # Findings and safety rules can point to another specialist's claim.
        # Cross-specialty existence is checked against the complete Output set
        # by workflow validation; local ph_ references remain self-contained.
        assessment = self.pharmacy_assessment.model_dump(
            exclude={"findings", "eligibility_and_safety"})
        citations = [c.model_dump() for c in self.pharmacy_citations]
        validate_evidence_links(assessment, {}, citations)
        local_ids = {c.claim_id for c in self.pharmacy_citations}
        for condition in self.pharmacy_assessment.eligibility_and_safety:
            unknown_local = {
                claim_id for claim_id in condition.rule_evidence_ids
                if claim_id.startswith("ph_") and claim_id not in local_ids
            }
            if unknown_local:
                raise ValueError(
                    "Unknown pharmacy evidence claim_id in safety rule: "
                    + str(sorted(unknown_local)))
        return self


def pharmacy_output_draft_schema():
    return create_model(
        "OncologyPharmacyOutput",
        __base__=OncologyPharmacyOutput,
        pharmacy_assessment=(PharmacyAssessmentDraft, Field(...)),
    )


class ClinicalAuditorOutput(AuditorOutput):
    clinical_audit_version: Literal["1.0.0"] = "1.0.0"
    clinical_findings: list[ClinicalAuditFinding] = Field(default_factory=list)
    revision_resolutions: list[RevisionResolution] = Field(default_factory=list)


def read_primary_oncology_output(payload: dict):
    version = payload.get("payload_version", "1.0.0")
    if version == "2.0.0":
        return PrimaryOncologyOutputV2.model_validate(payload)
    if version == "1.0.0":
        return PrimaryOncologyOutput.model_validate(payload)
    raise ValueError("unsupported_contract_version")


class CitedClaimDraft(BaseModel):
    """Clinical citation input; execution-owned replay fields are hydrated later."""

    claim_id: str | None = None
    evidence_handle: str | None = Field(
        default=None,
        description="Exact execution-returned evidence handle for an external source; null for a patient-record fact.",
    )
    claim: str = Field(description="Specific clinical statement supported by this source.")
    citation: str = Field(description="Readable source label or patient-record location, without placeholder brackets.")
    source_core_summary: str = Field(
        description="Supporting source text. For patient facts, use an exact clinically informative patient-record substring with date and units when present; isolated words or punctuation are insufficient."
    )
    evidence_level: str = Field(
        description="Source evidence level; N/A only for objective patient-record facts, never for external evidence."
    )
    claim_type: ClaimType = Field(
        default="guideline_recommendation",
        description="Clinical audit category; use patient_observation only for objective patient-record facts.",
    )


def _citation_list(field_info):
    return List[CitedClaimDraft], field_info


def specialist_output_draft_schema(output_schema):
    """Keep the public Output name while hiding execution-owned citation fields."""
    name = output_schema.__name__
    if name == "MolecularOutput":
        safety_draft = create_model(
            "DrugSafetyDisclosure",
            __base__=DrugSafetyDisclosure,
            citation=(Optional[CitedClaimDraft], Field(default=None)),
        )
        trial_draft = create_model(
            "ClinicalTrialOption",
            __base__=ClinicalTrialOption,
            citation=(Optional[CitedClaimDraft], Field(default=None)),
        )
        return create_model(
            name,
            __base__=output_schema,
            molecular_citations=_citation_list(Field(default_factory=list)),
            drug_safety_disclosures=(List[safety_draft], Field(default_factory=list)),
            clinical_trial_options=(List[trial_draft], Field(default_factory=list)),
        )
    citation_fields = {
        "ImagingOutput": "imaging_citations",
        "PrimaryOncologyOutput": "oncology_citations",
        "PrimaryOncologyOutputV2": "oncology_citations",
        "NeurosurgeryOutput": "surgical_rationale",
        "RadiationOutput": "radiation_citations",
    }
    field_name = citation_fields.get(name)
    if field_name is None:
        return output_schema
    original = output_schema.model_fields[field_name]
    field = Field(
        default_factory=list if original.default_factory is list else None,
        description=original.description,
    ) if original.default_factory is list else Field(..., description=original.description)
    return create_model(
        name,
        __base__=output_schema,
        **{field_name: _citation_list(field)},
    )
