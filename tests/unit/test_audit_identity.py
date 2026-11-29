"""Regression tests for bounded per-claim audit context and exact identities."""
import json

from core.audit_identity import (
    active_claim_batch_system_prompt,
    audit_active_claims,
    audit_claim_projection,
    claim_batches,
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


def test_claim_audit_model_schema_rejects_explanatory_physical_traceability():
    import pytest
    from pydantic import ValidationError
    from core.audit_identity import AuditBatchOutput, validate_batch_judgments
    from skills.evidence_reliability.scripts.report import audit_findings_schema_errors

    finding = {
        **_finding("one"),
        "physical_traceability": "handle_present_but_unverified_no_receipt",
    }
    for invalid in ["handle_present_but_unverified_no_receipt", "false", "yes", 1, 1.0, 0, 0.0]:
        finding["physical_traceability"] = invalid
        with pytest.raises(ValidationError):
            AuditBatchOutput.model_validate({"audit_findings": [finding]})
        assert audit_findings_schema_errors([finding])
    physical_schema = AuditBatchOutput.model_json_schema(
    )["$defs"]["RawAuditFinding"]["properties"]["physical_traceability"]
    assert physical_schema["type"] == "boolean"
    assert "anyOf" not in physical_schema

    finding["physical_traceability"] = "verified"
    validated = validate_batch_judgments(
        [_claim("one")], {"audit_findings": [finding]})
    assert validated[0]["physical_traceability"] is True


def test_claim_projection_contains_only_model_visible_evidence_fields():
    projected = audit_claim_projection(_claim("one"))
    assert projected["claim_id"] == "one"
    assert projected["source_core_summary"] == "synthetic source support"
    assert "tool_args_json" not in projected
    assert "verification_evidence" not in projected


def test_claim_batches_use_stable_request_order():
    claims = [_claim(str(index)) for index in range(5)]
    batches = claim_batches(claims, batch_size=4)
    assert [[claim["claim_id"] for claim in batch] for batch in batches] == [
        ["0", "1", "2", "3"], ["4"]]


def test_recovery_batches_keep_singleton_context_and_requested_order():
    shared = [{**_claim(str(index)), "citation": "source A"} for index in range(7)]
    other = [{**_claim(str(index)), "citation": "source B"} for index in (7, 8)]
    claims = [*shared, *other]
    report = {
        "patient_summary": "shared patient facts",
        "mdt_consensus": "shared role [source A]",
        "surgical_assessment": "separate role [source B]",
        "claim_citations": claims,
    }
    requested = ["7", "0", "1", "8", "2", "3", "4"]
    actual_batches = []

    def request_batch(targets, repair=False, batch_id=""):
        assert not repair
        actual_batches.append([claim["claim_id"] for claim in targets])
        assert len(targets) <= 4
        return {"audit_findings": [_finding(claim["claim_id"]) for claim in targets]}

    result = audit_active_claims(
        report, "synthetic patient", "synthetic temporal", request_batch,
        claim_ids=requested, batch_id_prefix="transport_recovery")
    assert [len(batch) for batch in actual_batches] == [4, 3]
    assert [finding["claim_id"] for finding in result["audit_findings"]] == requested
    assert result["audit_coverage"]["status"] == "complete"


def test_holistic_projection_preserves_separately_supplied_active_claim_identity():
    report = {
        "patient_summary": "synthetic",
        "claim_citations": [_claim("one"), _claim("two")],
        "proposed_actions": [{"action": "conditional review"}],
        "systemic_assessment": {"monitoring_and_reassessment": [{"monitoring": "current monitoring"}]},
        "pharmacy_assessment": {"limitations": "current pharmacy limitation"},
    }
    projected = holistic_report_projection(report)
    assert "claim_citations" not in projected
    assert projected["projection_contract"]["active_claim_count"] == 2
    assert projected["projection_contract"]["active_claim_ids"] == ["one", "two"]
    assert "active_claims_location" not in projected["projection_contract"]
    assert projected["current_actions"] == report["proposed_actions"]
    assert projected["systemic_assessment"] == report["systemic_assessment"]
    assert projected["pharmacy_assessment"] == report["pharmacy_assessment"]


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
    assert '"context_role": "active_claims"' in prompt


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


def test_non_direct_claim_requires_a_structured_revision_handoff():
    from core.audit_identity import validate_batch_judgments
    import pytest

    finding = {
        **_finding("one"), "semantic_support_status": "partial",
        "support_consistency": False,
    }
    with pytest.raises(ValueError, match="replace or withdraw"):
        validate_batch_judgments([_claim("one")], {"audit_findings": [finding]})

    finding.update(revision_action="replace", revision_claim="MRI shows enhancement.")
    result = validate_batch_judgments([_claim("one")], {"audit_findings": [finding]})
    assert result[0]["revision_action"] == "replace"
    assert result[0]["revision_claim"] == "MRI shows enhancement."


def test_identical_replacement_is_rejected_before_report_synthesis():
    from core.audit_identity import validate_batch_judgments
    import pytest

    finding = {
        **_finding("one"), "semantic_support_status": "partial",
        "support_consistency": False, "revision_action": "replace",
        "revision_claim": "synthetic claim",
    }
    with pytest.raises(ValueError, match="repeats the rejected claim"):
        validate_batch_judgments([_claim("one")], {"audit_findings": [finding]})


def test_oversized_revision_handoff_is_not_a_complete_audit():
    from core.audit_identity import AuditBatchOutput
    import pytest

    with pytest.raises(ValueError, match="revision_claim"):
        AuditBatchOutput.model_validate({"audit_findings": [{
            **_finding("one"), "semantic_support_status": "partial",
            "support_consistency": False, "revision_action": "replace",
            "revision_claim": "x" * 1601,
        }]})


def test_missing_revision_handoff_uses_the_existing_bounded_repair():
    report = {"claim_citations": [_claim("one")]}
    calls = []

    def request_batch(targets, repair=False, batch_id=""):
        calls.append(repair)
        finding = {
            **_finding("one"), "semantic_support_status": "partial",
            "support_consistency": False,
        }
        if repair:
            finding.update(revision_action="withdraw")
        return {"audit_findings": [finding]}

    result = audit_active_claims(report, "record", "cutoff", request_batch)
    assert calls == [False, True]
    assert result["audit_coverage"]["status"] == "complete"
    assert result["audit_findings"][0]["revision_action"] == "withdraw"
