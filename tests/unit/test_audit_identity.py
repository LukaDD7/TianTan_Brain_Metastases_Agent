"""Regression tests for bounded per-claim audit context and exact identities."""
import json

from core.audit_identity import (
    active_claim_batch_system_prompt,
    audit_active_claims,
    claim_batch_report_projection,
    holistic_report_projection,
)


def _claim(claim_id):
    return {
        "claim_id": claim_id,
        "claim": "synthetic claim",
        "citation": "synthetic citation",
        "source_core_summary": "synthetic source support",
        "evidence_level": "N/A",
        "tool_args_json": json.dumps({"large": "replay payload " * 1000}),
        "verification_evidence": "audit metadata " * 1000,
    }


def _finding(claim_id):
    return {
        "claim_id": claim_id,
        "physical_traceability": True, "support_consistency": True,
        "ebm_level_correctness": True, "semantic_support_status": "direct",
        "patient_applicability": "applicable", "physical_replay_status": "verified",
        "audit_comments": "synthetic source supports this exact bounded claim",
    }


def test_claim_batch_projection_excludes_other_claims_and_replay_payloads():
    claims = [_claim("one"), _claim("two"), _claim("three")]
    report = {
        "patient_summary": "synthetic",
        "systemic_therapy_recommendation": "synthetic current wording",
        "systemic_assessment": {"large_upstream_copy": "x" * 10000},
        "pharmacy_assessment": {"large_upstream_copy": "x" * 10000},
        "claim_citations": claims,
    }
    projected = claim_batch_report_projection(report, claims[:2])
    text = json.dumps(projected)
    assert projected["systemic_therapy_recommendation"] == "synthetic current wording"
    assert [claim["claim_id"] for claim in projected["claim_citations"]] == ["one", "two"]
    assert projected["claim_citations"][0]["source_core_summary"] == "synthetic source support"
    assert "replay payload" not in text
    assert "audit metadata" not in text
    assert "large_upstream_copy" not in text
    assert projected["projection_contract"]["active_claim_ids"] == ["one", "two"]


def test_holistic_projection_preserves_separately_supplied_active_claim_identity():
    report = {
        "patient_summary": "synthetic",
        "claim_citations": [_claim("one"), _claim("two")],
        "proposed_actions": [{"action": "conditional review"}],
    }
    projected = holistic_report_projection(report)
    assert "claim_citations" not in projected
    assert projected["projection_contract"]["active_claim_count"] == 2
    assert projected["projection_contract"]["active_claim_ids"] == ["one", "two"]
    assert projected["projection_contract"]["active_claims_location"] == (
        "CONTEXT 1.bounded_source_excerpts")
    assert projected["current_actions"] == report["proposed_actions"]


def test_claim_batch_audit_never_receives_unrelated_report_claims():
    report = {"claim_citations": [_claim(str(index)) for index in range(7)]}
    prompts = []

    def request_batch(targets, repair=False, batch_id=""):
        assert not repair
        prompt = __import__("core.audit_identity", fromlist=["audit_claim_batch_prompt"]).audit_claim_batch_prompt(
            report, targets, "synthetic patient", "synthetic temporal")
        prompts.append(prompt)
        return {"audit_findings": [_finding(claim["claim_id"]) for claim in targets]}

    result = audit_active_claims(report, "synthetic patient", "synthetic temporal", request_batch)
    assert result["audit_coverage"]["status"] == "complete"
    assert len(result["audit_findings"]) == 7
    assert all(f["claim"] == "synthetic claim" for f in result["audit_findings"])
    assert all(f["citation"] == "synthetic citation" for f in result["audit_findings"])
    assert '"claim_id": "6"' not in prompts[0]
    assert '"claim_id": "0"' not in prompts[-1]
    # Evidence appears only in its authoritative batch, not duplicated in the
    # much larger report-wording projection.
    assert prompts[0].count('synthetic source support') == 4
    assert prompts[0].count('synthetic citation') == 4


def test_batch_prompt_does_not_duplicate_large_batch_evidence():
    from core.audit_identity import audit_claim_batch_prompt
    prompt = audit_claim_batch_prompt(
        {"claim_citations": [_claim("one")]}, [_claim("one")], "record", "cutoff")
    assert prompt.count('synthetic source support') == 1
    assert '"projection_contract"' in prompt


def test_claim_batch_partial_output_stays_incomplete_after_one_repair():
    report = {"claim_citations": [_claim(str(index)) for index in range(4)]}
    calls = []

    def request_batch(targets, repair=False, batch_id=""):
        calls.append((batch_id, repair))
        return {"audit_findings": [_finding(targets[0]["claim_id"])]}

    result = audit_active_claims(report, "synthetic patient", "synthetic temporal", request_batch)
    assert result["audit_coverage"]["status"] == "incomplete"
    assert result["audit_findings"] == []
    assert calls == [("active_claims_001", False), ("active_claims_001", True)]


def test_batch_system_prompt_excludes_legacy_deepagent_and_holistic_duties():
    prompt = active_claim_batch_system_prompt()
    assert "one direct structured-output call" in prompt
    assert "not a holistic report/safety/revision audit" in prompt
    assert "nonempty claim-specific" in prompt
    assert "AuditorOutput" not in prompt
    assert "write_todos" not in prompt


def test_batch_prompt_distinguishes_conditional_claims_from_current_eligibility():
    from core.audit_identity import audit_claim_batch_prompt
    system = active_claim_batch_system_prompt()
    human = audit_claim_batch_prompt(
        {"claim_citations": [_claim("one")]}, [_claim("one")], "record", "cutoff")
    for prompt in (system, human):
        assert "exact claim as written" in prompt
        assert "conditional" in prompt
        assert "automatically" in prompt
        assert "not_applicable" in prompt


def test_empty_semantic_placeholder_is_not_an_audit():
    from core.audit_identity import validate_batch_judgments
    import pytest
    with pytest.raises(ValueError):
        validate_batch_judgments([_claim("one")], {"audit_findings": [{
            "claim_id": "one", "physical_traceability": True,
            "support_consistency": True,
        }]})
