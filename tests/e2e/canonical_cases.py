"""
Canonical E2E test cases for the V9 MDT graph.

Each case is a dict with:
  - patient_input: the raw clinical text fed into the graph
  - expected_phases: which phases should produce non-empty state
  - expect_gate_pass: whether all 3 gates should pass
  - expect_debate: whether conflict_detected > 0 is plausible
  - description: human-readable summary
"""

CASE_NSCLC_EGFR_SIMPLE = {
    "case_id": "E2E-001",
    "description": "NSCLC EGFR+ 单发脑转移，无紧急情况 — 标准流程，无辩论",
    "patient_input": (
        "患者女性，58岁。\n"
        "主诉：间断头痛3个月，加重1周。\n"
        "现病史：2年前确诊右肺腺癌（NSCLC，腺癌），行右肺下叶切除术。"
        "术后基因检测：EGFR外显子19缺失突变（Del19）。"
        "一线奥希替尼（Osimertinib 80mg/日）治疗1年后影像学进展。\n"
        "头部MRI（增强）：左顶叶单发转移灶，最大径1.8cm，无中线移位，"
        "无明显占位效应，周围轻度水肿。脑室系统正常。\n"
        "KPS评分：80分。\n"
        "入院诊断：1. 肺腺癌脑转移（左顶叶） 2. NSCLC术后（EGFR Del19突变） "
        "3. 奥希替尼一线进展\n"
        "当前用药：地塞米松 4mg/日，奥希替尼 80mg/日（拟调整方案）"
    ),
    # Gate 1 requires EGR≥0.85. Without citation infrastructure (PMID in SA outputs),
    # auditor returns EGR=0 and gate_1 correctly fails. Set True only when citations wired.
    "expect_gate_pass": False,
    "expect_debate": False,
    "min_stage_1_agents": 2,
}

CASE_MELANOMA_MASS_EFFECT = {
    "case_id": "E2E-002",
    "description": "黑色素瘤多发脑转移伴中线移位 — 可能触发辩论",
    "patient_input": (
        "患者男性，49岁。\n"
        "主诉：恶性肿瘤术后2年余，间断头晕头痛半年，加重伴右侧肢体无力1周。\n"
        "现病史：2年前颈部恶性黑色素瘤多次手术（颈前肿物切除术及双侧颈部淋巴结清扫）。"
        "分子检测：BRAF V600E突变阳性。\n"
        "头部MRI（增强）：右额叶可见半环形T1WI高、T2WI低信号病灶，最大径3.2cm，"
        "内信号不均匀提示坏死，伴明显中线移位5mm，占位效应显著。"
        "另见左枕叶0.8cm强化结节。\n"
        "KPS评分：70分。\n"
        "入院诊断：1. 颅内占位性病变（额，右；枕，左） 2. 颈恶性黑色素瘤术后 "
        "3. BRAF V600E突变阳性 4. 甲状腺乳头状癌术后"
    ),
    "expect_gate_pass": False,  # EGR=0 without citation infrastructure
    "expect_debate": True,
    "min_stage_1_agents": 2,
}
