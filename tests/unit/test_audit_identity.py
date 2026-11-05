"""Regression tests for bounded per-claim audit context and exact identities."""
import json

from core.audit_identity import audit_active_claims, claim_batch_report_projection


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
        "claim_id": claim_id, "claim": "synthetic claim", "citation": "synthetic citation",
        "physical_traceability": True, "support_consistency": True,
        "ebm_level_correctness": True, "semantic_support_status": "direct",
        "patient_applicability": "applicable", "audit_comments": "synthetic",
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


def test_claim_batch_audit_never_receives_unrelated_report_claims():
    report = {"claim_citations": [_claim(str(index)) for index in range(7)]}
    prompts = []

    def request_batch(targets, repair=False, batch_id=""):
        assert not repair
        prompt = audit_prompt = __import__("core.audit_identity", fromlist=["audit_claim_batch_prompt"]).audit_claim_batch_prompt(
            report, targets, "synthetic patient", "synthetic temporal")
        prompts.append(prompt)
        return {"audit_findings": [_finding(claim["claim_id"]) for claim in targets]}

    result = audit_active_claims(report, "synthetic patient", "synthetic temporal", request_batch)
    assert result["audit_coverage"]["status"] == "complete"
    assert len(result["audit_findings"]) == 7
    assert '"claim_id": "6"' not in prompts[0]
    assert '"claim_id": "0"' not in prompts[-1]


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
