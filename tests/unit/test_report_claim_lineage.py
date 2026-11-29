import json
from copy import deepcopy

from core.v9_orchestrator_graph import (
    CitationRef,
    _extract_citations_from_sa_outputs,
    _restore_ref_citations_and_substitute,
    node_inline_citation_audit,
    route_after_failure_arbitration,
    route_after_inline_citation_audit,
)
from skills.evidence_reliability.scripts.report import audit_metrics


def source_claim(claim_id="img_c1", claim="MRI shows one 2.5 cm lesion.", **overrides):
    source = {
        "claim_id": claim_id,
        "claim": claim,
        "citation": "Patient MRI observation",
        "evidence_level": "N/A",
        "source_agent": "imaging-specialist",
        "verified": True,
        "tool_name": "patient_record",
        "source_core_summary": "MRI shows one 2.5 cm lesion.",
        "source_output_id": "run/imaging-specialist/2",
        "source_revision": 2,
    }
    source.update(overrides)
    return source


def test_extraction_preserves_exact_generation_for_plain_and_nested_claims():
    rows = [
        {
            "agent": "imaging-specialist", "output_id": "run/imaging/0", "source_revision": 0,
            "output": {"imaging_citations": [source_claim("img_0")]},
        },
        {
            "agent": "imaging-specialist", "output_id": "run/imaging/1", "source_revision": 1,
            "output": {"clinical_trial_options": [{"citation": source_claim("img_1", "Trial claim.")}]},
        },
    ]

    citations = _extract_citations_from_sa_outputs(rows)

    assert [(c["claim_id"], c["source_output_id"], c["source_revision"]) for c in citations] == [
        ("img_0", "run/imaging/0", 0),
        ("img_1", "run/imaging/1", 1),
    ]


def test_ref_restore_marks_verbatim_derived_and_evidence_only_revision():
    sources = [
        source_claim("c1", "Verbatim claim."),
        source_claim("c2", "Source claim.", citation="PMID:2", tool_name="pubmed_search_skill"),
        source_claim("c3", "Level-only claim.", citation="PMID:3", tool_name="pubmed_search_skill"),
    ]
    original = deepcopy(sources)
    report = {
        "imaging_assessment": "One [REF-1]; two [REF-2]; three [REF-3].",
        "claim_citations": [
            {"claim": "Verbatim claim.", "citation": "REF-1", "evidence_level": "N/A"},
            {"claim": "Bounded derived claim.", "citation": "REF-2", "evidence_level": "N/A"},
            {"claim": "Level-only claim.", "citation": "REF-3", "evidence_level": "Level 2"},
        ],
    }

    processed, errors, _ = _restore_ref_citations_and_substitute(report, sources)

    assert errors == []
    verbatim, derived, level_only = processed["claim_citations"]
    assert verbatim["claim_origin"] == "verbatim"
    assert verbatim["derived_from_claim_ids"] == []
    assert verbatim["source_claim_id"] == "c1"
    assert verbatim["source_output_id"] == "run/imaging-specialist/2"
    assert verbatim["source_revision"] == 2
    assert derived["claim_origin"] == "derived"
    assert derived["derived_from_claim_ids"] == ["c2"]
    assert derived["source_claim"] == "Source claim."
    assert derived["report_claim_author"] == "orchestrator"
    assert level_only["claim_origin"] == "verbatim"
    assert level_only["derived_from_claim_ids"] == []
    assert level_only["source_evidence_level"] == "N/A"
    assert level_only["evidence_level"] == "Level 2"
    assert level_only["report_claim_author"] == "orchestrator"
    assert sources == original


def test_missing_generation_is_a_structural_block_before_semantic_audit():
    report = {
        "imaging_assessment": "MRI finding [REF-1].",
        "claim_citations": [{"claim": "Verbatim claim.", "citation": "REF-1", "evidence_level": "N/A"}],
    }
    processed, errors, _ = _restore_ref_citations_and_substitute(
        report, [source_claim("c1", "Verbatim claim.", source_output_id=None)]
    )
    assert any("missing source Output ID" in error for error in errors)

    audited = node_inline_citation_audit({
        "final_report": json.dumps(processed),
        "citation_ref_postprocess_errors": errors,
        "messages": [],
    })
    state = {**processed, **audited, "final_report": json.dumps(processed), "revision_count": 0}
    assert audited["inline_citation_audit_passed"] is False
    assert audited["inline_citation_audit_status"] == "fatal_structure_issue"
    assert route_after_inline_citation_audit(state) == "node_orchestrator_review"


def test_origin_metrics_use_existing_support_rule_without_changing_gate_thresholds():
    claims = [
        {"claim_id": "v", "claim": "same", "source_claim": "same", "source_claim_id": "sv",
         "claim_origin": "verbatim", "tool_name": "patient_record"},
        {"claim_id": "d", "claim": "derived", "source_claim": "source", "source_claim_id": "sd",
         "claim_origin": "derived", "tool_name": "patient_record"},
        {"claim_id": "l", "claim": "legacy derived", "source_claim": "legacy source",
         "source_claim_id": "sl", "tool_name": "patient_record"},
        {"claim_id": "u", "claim": "old verbatim", "tool_name": "patient_record"},
    ]
    findings = [
        {"claim_id": claim_id, "physical_traceability": True, "support_consistency": True,
         "semantic_support_status": "direct", "patient_applicability": "applicable"}
        for claim_id in ("v", "d", "l", "u")
    ]
    findings[1]["semantic_support_status"] = "partial"

    metrics = audit_metrics({"claim_citations": claims}, {"audit_findings": findings})

    assert metrics["claim_origin_metrics"] == {
        "total_claims": 4,
        "verbatim": {"total": 1, "supported": 1, "failed": 0},
        "derived": {"total": 2, "supported": 1, "failed": 1},
        "unclassified": {"total": 1, "supported": 1, "failed": 0},
    }
    assert metrics["derived_claim_count"] == 2
    assert metrics["derived_claim_support_failures"] == 1
    assert metrics["support_consistency_rate"] == 0.75


def test_legacy_citation_payload_remains_schema_compatible():
    citation = CitationRef(
        claim="Legacy claim", citation="PMID:1", evidence_level="Level 2",
        source_agent="primary-oncology-specialist",
    )
    assert citation.claim_origin is None
    assert citation.derived_from_claim_ids == []
    assert citation.source_output_id is None
    assert citation.source_revision is None


def test_synthesis_context_uses_one_canonical_claim_without_mutating_sources():
    from core.v9_orchestrator_graph import (
        _synthesis_citation_block,
        _synthesis_clinical_outputs,
        _synthesis_context,
    )

    rows = [
        {
            "agent": "imaging-specialist", "output_id": "run/imaging/0", "source_revision": 0,
            "status": "success", "extraction_method": "structured_response",
            "output": {"imaging_citations": [source_claim("shared_id", "Generation zero claim.")]},
        },
        {
            "agent": "imaging-specialist", "output_id": "run/imaging/1", "source_revision": 1,
            "status": "success", "extraction_method": "structured_response",
            "output": {"clinical_trial_options": [{
                "name": "nested evidence", "citation": source_claim("shared_id", "Generation one claim."),
            }]},
        },
    ]
    original = deepcopy(rows)
    citations = _extract_citations_from_sa_outputs(rows)

    projected = _synthesis_clinical_outputs(rows, citations)
    first = projected[0]["output"]["imaging_citations"][0]
    second = projected[1]["output"]["clinical_trial_options"][0]["citation"]
    assert first == {"claim_id": "shared_id", "citation_ref": "REF-1"}
    assert second == {"claim_id": "shared_id", "citation_ref": "REF-2"}

    full_context = _synthesis_context([], rows, citations) + _synthesis_citation_block(citations)
    assert full_context.count("Generation zero claim.") == 1
    assert full_context.count("Generation one claim.") == 1
    assert "source_core_summary" not in full_context
    assert rows == original


def test_unindexed_claim_is_not_silently_removed_from_synthesis_output():
    from core.v9_orchestrator_graph import _synthesis_clinical_outputs

    row = {
        "agent": "imaging-specialist", "output_id": "run/imaging/0", "source_revision": 0,
        "status": "success", "extraction_method": "structured_response",
        "output": {"imaging_citations": [source_claim("not_indexed", "Keep this fallback claim.")]},
    }
    projected = _synthesis_clinical_outputs([row], [])
    claim = projected[0]["output"]["imaging_citations"][0]
    assert claim["claim"] == "Keep this fallback claim."
    assert claim["citation"] == "Patient MRI observation"


def test_missing_revision_is_not_defaulted_to_zero():
    report = {
        "imaging_assessment": "MRI finding [REF-1].",
        "claim_citations": [{"claim": "Verbatim claim.", "citation": "REF-1", "evidence_level": "N/A"}],
    }
    _, errors, _ = _restore_ref_citations_and_substitute(
        report, [source_claim("c1", "Verbatim claim.", source_revision=None)]
    )
    assert any("missing or invalid source revision" in error for error in errors)


def test_duplicate_claim_id_uses_exact_text_instead_of_cross_linking_refs():
    from core.v9_orchestrator_graph import _synthesis_clinical_outputs

    row = {
        "agent": "imaging-specialist", "output_id": "run/imaging/0", "source_revision": 0,
        "status": "success", "extraction_method": "structured_response",
        "output": {"imaging_citations": [
            source_claim("duplicate", "First distinct claim."),
            source_claim("duplicate", "Second distinct claim.", citation="PMID:2"),
        ]},
    }
    citations = _extract_citations_from_sa_outputs([row])
    projected = _synthesis_clinical_outputs([row], citations)
    claims = projected[0]["output"]["imaging_citations"]
    assert claims == [
        {"claim_id": "duplicate", "citation_ref": "REF-1"},
        {"claim_id": "duplicate", "citation_ref": "REF-2"},
    ]


def test_duplicate_source_ids_fail_closed_without_semantic_claim_crash():
    from core.v9_orchestrator_graph import _merge_report_citations, _merged_citation_lineage_errors

    sources = [
        source_claim("duplicate", "First distinct claim."),
        source_claim("duplicate", "Second distinct claim.", citation="PMID:2"),
    ]
    report = {
        "imaging_assessment": "One [REF-1], two [REF-2].",
        "claim_citations": [
            {"claim": "First distinct claim.", "citation": "REF-1", "evidence_level": "N/A"},
            {"claim": "Second distinct claim.", "citation": "REF-2", "evidence_level": "N/A"},
        ],
    }
    processed, errors, _ = _restore_ref_citations_and_substitute(report, sources)
    assert errors == []
    assert [claim["claim_id"] for claim in processed["claim_citations"]] == ["duplicate", "duplicate"]

    audited = node_inline_citation_audit({
        "final_report": json.dumps(processed), "citation_ref_postprocess_errors": errors,
        "messages": [],
    })
    assert audited["inline_citation_audit_status"] == "fatal_structure_issue"
    assert any("duplicate active claim ID" in error for error in audited["inline_citation_audit_errors"])

    merged = _merge_report_citations([], sources)
    assert len(merged) == 2
    assert all(claim["claim_origin"] == "verbatim" for claim in merged)
    assert any("no unique SA generation" in error
               for error in _merged_citation_lineage_errors(merged, sources))


def test_fatal_lineage_cannot_be_admitted_by_arbitration_or_terminal_artifacts():
    from langgraph.graph import END
    from core.run_artifacts import artifact_checks_passed, terminal_execution_reasons

    state = {
        "failure_arbitration_decision": {
            "action": "continue_with_warnings", "failure_stage": "inline_citation_audit",
        },
        "final_report": "{}", "report_execution_receipt": {
            "status": "complete", "source_output_identities": [],
        },
        "inline_citation_audit_status": "fatal_structure_issue",
        "citation_ref_postprocess_errors": ["missing source Output ID"],
    }
    assert route_after_inline_citation_audit({
        **state, "inline_citation_audit_passed": False, "revision_count": 3,
    }) == "node_orchestrator_failure_arbitration"
    assert route_after_failure_arbitration(state) == END
    assert "fatal_claim_lineage_or_citation_structure" in terminal_execution_reasons(state)

    checks = {
        "current_draft_sha256": "current", "report_sha256": "artifact", "schema_valid": True,
        "physical_citation_counts": {"failed": 0}, "legacy_full_report_rules": {},
        "graph_audit_matches_current_draft": True, "structured_action_coverage": "available",
    }
    passing_state = {
        "final_report": "{}", "sa_outputs": [], "sa_revision_tasks": {},
        "report_execution_receipt": {"status": "complete", "source_output_identities": []},
        "audit_result": {"audited_report_sha256": "current", "audit_execution_status": "complete"},
        "gate_1_passed": True, "gate_2_passed": True, "gate_3_passed": True,
    }
    assert artifact_checks_passed(checks, passing_state) is True
    assert artifact_checks_passed(checks, {**passing_state, **state}) is False


def test_model_citation_input_does_not_require_source_agent():
    citation = CitationRef(claim="Atomic claim", citation="REF-1", evidence_level="Level 2")
    assert citation.source_agent == "unknown"
    assert "source_agent" not in CitationRef.model_json_schema().get("required", [])


def test_python_stage_binding_and_audit_entry_block_mislabelled_fatal(monkeypatch):
    from unittest.mock import MagicMock
    from langgraph.graph import END
    from core.v9_orchestrator_graph import (
        node_evidence_audit,
        node_orchestrator_failure_arbitration,
    )

    decision = MagicMock()
    decision.model_dump.return_value = {
        "failure_stage": "gate_1", "action": "continue_with_warnings",
        "rationale": "Model supplied the wrong stage.", "warning_disclosure": "unsafe admission",
        "report_revision_instruction": "", "revision_requests": [],
    }
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.return_value = decision
    monkeypatch.setattr("core.v9_orchestrator_graph.get_brain_client_langchain", lambda: llm)
    state = {
        "final_report": "{}", "report_execution_receipt": {
            "status": "complete", "source_output_identities": [],
        },
        "inline_citation_audit_passed": False,
        "inline_citation_audit_status": "fatal_structure_issue",
        "citation_ref_postprocess_errors": ["missing source Output ID"],
        "revision_count": 3, "gate_1_passed": False,
        "sa_outputs": [], "sa_revision_tasks": {},
    }

    result = node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["failure_stage"] == "inline_citation_audit"
    assert route_after_failure_arbitration({**state, **result}) == END
    forged = {**state, "failure_arbitration_decision": {
        "failure_stage": "gate_1", "action": "continue_with_warnings",
    }}
    assert route_after_failure_arbitration(forged) == END

    monkeypatch.setattr(
        "core.v9_orchestrator_graph.get_brain_client_langchain",
        MagicMock(side_effect=AssertionError("fatal structure must not invoke an audit model")),
    )
    blocked = node_evidence_audit(state)
    assert blocked["audit_passed"] is False
    assert blocked["audit_result"]["audit_execution_status"] == "incomplete"
    assert blocked["audit_result"]["audit_execution_error"]["kind"] == "fatal_citation_structure"
    assert blocked["audit_result"]["audit_request_receipts"] == []


def test_evidence_level_cannot_smuggle_an_additional_ref():
    for nested in ("REF-2", "[REF-2]", "ref-2"):
        report = {"claim_citations": [{
            "claim": "Verbatim claim.", "citation": "REF-1", "evidence_level": nested,
        }]}
        processed, errors, _ = _restore_ref_citations_and_substitute(report, [
            source_claim("c1", "Verbatim claim."),
            source_claim("c2", "Other source.", citation="PMID:2"),
        ])
        assert any("evidence level must be a literal level" in error for error in errors)
        assert len(processed["claim_citations"]) == 1
        audited = node_inline_citation_audit({
            "final_report": json.dumps(processed), "citation_ref_postprocess_errors": errors,
            "messages": [],
        })
        assert audited["inline_citation_audit_status"] == "fatal_structure_issue"
