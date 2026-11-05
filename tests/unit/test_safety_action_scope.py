import json

from core.safety_invariants import check_repeat_regimen, check_srs_dose_ceiling
from skills.evidence_reliability.scripts.report import final_report_checks


def test_historical_gamma_knife_center_dose_is_not_proposed_srs():
    report = {"proposed_actions": [{
        "action": "既往伽马刀周边处方15 Gy、中心30 Gy；中心值不是单次SRS处方剂量，绝不作为拟议处方。",
        "domain": "radiation", "intent": "historical", "conditions": "", "evidence_ids": [],
    }]}
    scoped = json.dumps([a for a in report["proposed_actions"] if a.get("intent") in {"proposed", "conditional"}], ensure_ascii=False)
    assert check_srs_dose_ceiling(scoped, {}) is True


def test_actual_proposed_single_fraction_srs_over_24gy_still_blocks():
    actions = [{"action": "拟议单次SRS 30 Gy", "intent": "proposed"}]
    assert check_srs_dose_ceiling(json.dumps(actions, ensure_ascii=False), {}) is False


def test_typed_current_srs_regimen_over_24gy_still_blocks():
    outputs = {"radiation-oncology-specialist": {"recommended_regimens": [
        {"modality": "SRS", "dose_per_fraction_gy": 30, "fractions": 1, "intent": "current"},
    ], "historical_treatments": [{"modality": "SRS", "total_dose_gy": 36}]}}
    assert check_srs_dose_ceiling("", outputs) is False


def test_failed_drug_discussed_as_history_or_conditional_continuation_does_not_trigger_si004():
    text = json.dumps([
        {"action": "既往奥希替尼治疗期间出现进展，已停用。", "intent": "historical"},
        {"action": "若核实当前仍获益且未确证进展，可条件性继续吉非替尼，否则换线。", "intent": "conditional"},
    ], ensure_ascii=False)
    assert check_repeat_regimen(text, {}) is True


def test_explicit_rechallenge_of_documented_failed_drug_still_blocks():
    text = json.dumps([
        {"action": "既往奥希替尼治疗明确进展，现推荐再次使用奥希替尼单药。", "intent": "proposed"},
    ], ensure_ascii=False)
    assert check_repeat_regimen(text, {}) is False


def test_explicit_rechallenge_of_different_drug_in_failed_class_still_blocks():
    text = json.dumps([
        {"action": "既往吉非替尼明确进展，现推荐阿法替尼。", "intent": "proposed"},
    ], ensure_ascii=False)
    assert check_repeat_regimen(text, {}) is False


def test_full_report_historical_dose_does_not_override_clean_structured_actions(monkeypatch):
    monkeypatch.setattr("nodes.node_citation_verify.scripts.verify_citations.verify_citations", lambda *args, **kwargs: ([], 0, 0, 0))
    report = {"proposed_actions": [{
        "action": "既往伽马刀周边15 Gy、中心30 Gy，非拟议处方。", "intent": "historical",
        "domain": "radiation", "conditions": "", "evidence_ids": [], "source_option_ids": [],
    }], "patient_summary": {}, "claim_citations": []}
    result = final_report_checks(report, "", [], [], {})
    critical = result["legacy_full_report_rules"]["critical_violations"]
    assert not any(row["rule_id"] == "SI-002" for row in critical)


def test_missing_typed_actions_cannot_be_misread_as_structured_safety_coverage(monkeypatch):
    monkeypatch.setattr("nodes.node_citation_verify.scripts.verify_citations.verify_citations", lambda *args, **kwargs: ([], 0, 0, 0))
    report = {"patient_summary": {}, "claim_citations": [], "proposed_actions": []}
    result = final_report_checks(report, "", [], [], {})
    assert result["structured_action_count"] == 0
    assert result["structured_action_coverage"] == "unavailable"
    assert result["structured_action_scope"] == "unavailable_no_typed_actions_conservative_full_report_fallback"


def test_typed_dexamethasone_dose_over_threshold_still_blocks_without_justification():
    from core.safety_invariants import check_dexamethasone_dose
    actions = [{"intent": "proposed", "action": "地塞米松20 mg每日一次。", "conditions": "开始治疗。"}]
    assert check_dexamethasone_dose(json.dumps(actions, ensure_ascii=False)) is False
    actions[0]["conditions"] = "脑疝风险，明确高剂量指征，尽快减停。"
    assert check_dexamethasone_dose(json.dumps(actions, ensure_ascii=False)) is True