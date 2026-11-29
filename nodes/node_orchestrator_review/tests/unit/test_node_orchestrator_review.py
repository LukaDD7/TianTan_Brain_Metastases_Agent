"""Unit tests for node_orchestrator_review.

No real LLM calls are made — get_brain_client_langchain is mocked throughout.

Run:
    PYTHONPATH=. python -m pytest nodes/node_orchestrator_review/tests/unit/ -v
"""

import json
import sys
import os
import unittest
from unittest.mock import MagicMock, patch

# Ensure project root is on path
_project_root = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")
)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from langchain_core.messages import HumanMessage, AIMessage, SystemMessage


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_sa_outputs_with_citations() -> list:
    return [
        {
            "agent": "imaging-specialist", "status": "success",
            "extraction_method": "structured_response",
            "output_id": "test/imaging/0", "source_revision": 0,
            "output": {
                "imaging_citations": [
                    {
                        "claim": "SRS for 1-4 BM ≤3 cm.",
                        "citation": "PMID:29145322",
                        "evidence_level": "Level 1",
                        "verified": True,
                    },
                    {
                        "claim": "PubMed search returned 0 results for RANO-BM follow-up.",
                        "citation": "PubMed search no_hits for RANO-BM follow-up",
                        "evidence_level": "Level 2",
                        "verified": False,
                    },
                ],
                "oncology_citations": [],
                "radiation_citations": [],
                "molecular_citations": [],
                "audit_findings": [],
            },
        },
        {
            "agent": "primary-oncology", "status": "success",
            "extraction_method": "structured_response",
            "output_id": "test/primary/0", "source_revision": 0,
            "output": {
                "imaging_citations": [],
                "oncology_citations": [
                    {
                        "claim": "Osimertinib CNS penetrance supports intracranial control.",
                        "citation": "PMID:31566091",
                        "evidence_level": "Level 2",
                        "verified": True,
                    }
                ],
                "radiation_citations": [],
                "molecular_citations": [],
                "audit_findings": [],
            },
        },
    ]


def _make_minimal_state(sa_outputs=None, conflict_records=None, messages=None) -> dict:
    return {
        "messages": messages or [
            HumanMessage(content="Patient: 58F NSCLC EGFR+ BM x2. KPS 80.")
        ],
        "sa_outputs": sa_outputs if sa_outputs is not None else _make_sa_outputs_with_citations(),
        "conflict_records": conflict_records or [],
    }


def _mock_mdt_final_report(claim_citations=None) -> MagicMock:
    """Build a MagicMock that mimics MDTFinalReport.model_dump()."""
    report_data = {
        "patient_summary": {
            "patient_demographics": "58F, NSCLC",
            "primary_diagnosis": "NSCLC adenocarcinoma EGFR+",
            "kps_score": 80,
        },
        "imaging_assessment": {
            "lesion_count": 2,
            "max_diameter_cm": 2.3,
            "mass_effect": "mild",
            "key_imaging_findings": "Two supratentorial BM.",
        },
        "primary_tumor_assessment": "Partial response on osimertinib.",
        "molecular_profile": "EGFR exon 19 del. OncoKB Level 1.",
        "surgical_assessment": "Not assessed — neurosurgery SA not invoked at triage.",
        "radiation_plan": "SRS 20 Gy in 1 fraction.",
        "systemic_therapy_recommendation": "Continue osimertinib.",
        "prognostic_assessment": "Lung-molGPA context was reviewed.",
        "mdt_consensus": "SRS + osimertinib continuation.",
        "dissenting_opinions": None,
        "follow_up_protocol": "MRI at 6 weeks per RANO-BM.",
        "overall_confidence": "High. Kendall's W > 0.8.",
        "claim_citations": claim_citations if claim_citations is not None else [],
    }
    mock_report = MagicMock()
    mock_report.model_dump.return_value = report_data
    mock_report.__class__ = type("MDTFinalReportV31", (), {})
    return mock_report


def _make_claim_revision_state() -> dict:
    claims = [
        {
            "claim_id": "partial", "claim": "MRI shows enhancement; active disease.",
            "citation": "Patient MRI observation", "evidence_level": "N/A",
            "verified": True, "tool_name": "patient_record",
            "source_core_summary": "MRI shows enhancement.",
        },
        {
            "claim_id": "withdraw", "claim": "Unsupported compound statement.",
            "citation": "PMID:12345678", "evidence_level": "Level 2",
            "verified": True, "tool_name": "pubmed_search_skill",
            "source_core_summary": "Only a narrower statement is supported.",
        },
    ]
    sa_outputs = [{
        "agent": "imaging-specialist", "status": "success",
        "extraction_method": "structured_response",
        "output_id": "test/imaging/0", "source_revision": 0,
        "output": {
            "imaging_citations": claims, "oncology_citations": [],
            "radiation_citations": [], "molecular_citations": [], "audit_findings": [],
        },
    }]
    previous_claims = [{
        **claim, "claim_id": f"report_{claim['claim_id']}",
        "source_claim_id": claim["claim_id"], "source_claim": claim["claim"],
        "source_agent": "imaging-specialist", "source_output_id": "test/imaging/0",
        "source_revision": 0,
    } for claim in claims]
    findings = [{
        "claim_id": claim["claim_id"], "claim": claim["claim"],
        "citation": claim["citation"], "support_consistency": True,
        "physical_traceability": True, "ebm_level_correctness": True,
        "physical_replay_status": "verified", "semantic_support_status": "partial",
        "patient_applicability": "applicable",
        "audit_comments": f"Narrow or withdraw {claim['claim_id']}.",
    } for claim in previous_claims]
    state = _make_minimal_state(sa_outputs=sa_outputs)
    state.update({
        "run_contract_context": {"evidence_handoff_version": "1.0.0"},
        "final_report": json.dumps({"claim_citations": previous_claims}),
        "audit_result": {
            "audit_execution_status": "complete", "audit_findings": findings,
            "support_consistency_rate": 0.0,
        },
        "gate_1_passed": False, "revision_count": 1,
    })
    return state


def _claim_revision_response(derived: bool) -> dict:
    report = _mock_mdt_final_report(claim_citations=[{
        "claim": "MRI shows enhancement." if derived else "MRI shows enhancement; active disease.",
        "citation": "REF-1", "evidence_level": "N/A",
    }])
    return {"parsed": report, "parsing_error": None, "raw": AIMessage(content="")}


def _add_same_id_radiation_source(state: dict) -> dict:
    state["sa_outputs"].append({
        "agent": "radiation-oncology-specialist", "status": "success",
        "extraction_method": "structured_response",
        "output_id": "test/radiation/0", "source_revision": 0,
        "output": {
            "imaging_citations": [], "oncology_citations": [],
            "radiation_citations": [{
                "claim_id": "partial", "claim": "MRI shows enhancement; active disease.",
                "citation": "Patient MRI observation", "evidence_level": "N/A",
                "verified": True, "tool_name": "patient_record",
                "source_core_summary": "Independent radiation interpretation.",
            }],
            "molecular_citations": [], "audit_findings": [],
        },
    })
    return state


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestCitationExtractionFromSaOutputs(unittest.TestCase):
    """Gate 7a: _extract_citations_from_sa_outputs collects citations from all SA fields."""

    def test_citation_extraction_from_sa_outputs(self):
        from core.v9_orchestrator_graph import _extract_citations_from_sa_outputs

        sa_outputs = _make_sa_outputs_with_citations()
        citations = _extract_citations_from_sa_outputs(sa_outputs)

        # Should collect 2 positive citations; failed/no-hit search logs are not
        # claim_citations and should not enter the final EGR denominator.
        self.assertEqual(len(citations), 2)

        pmids = [c["citation"] for c in citations]
        self.assertIn("PMID:29145322", pmids)
        self.assertNotIn("PubMed search no_hits for RANO-BM follow-up", pmids)
        self.assertIn("PMID:31566091", pmids)

    def test_citation_extraction_source_agent_tagged(self):
        from core.v9_orchestrator_graph import _extract_citations_from_sa_outputs

        sa_outputs = _make_sa_outputs_with_citations()
        citations = _extract_citations_from_sa_outputs(sa_outputs)

        source_agents = {c["source_agent"] for c in citations}
        self.assertIn("imaging-specialist", source_agents)
        self.assertIn("primary-oncology", source_agents)

    def test_citation_extraction_empty_sa_outputs(self):
        from core.v9_orchestrator_graph import _extract_citations_from_sa_outputs

        citations = _extract_citations_from_sa_outputs([])
        self.assertEqual(citations, [])

    def test_citation_extraction_skips_entries_without_citation_key(self):
        """Items without a 'citation' key must be silently skipped."""
        from core.v9_orchestrator_graph import _extract_citations_from_sa_outputs

        sa_outputs = [
            {
                "agent": "imaging-specialist", "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/imaging/0", "source_revision": 0,
                "output": {
                    "imaging_citations": [
                        {"claim": "No citation here"},  # missing 'citation' key
                        {"claim": "Valid claim", "citation": "PMID:12345678", "evidence_level": "Level 3"},
                    ],
                },
            }
        ]
        citations = _extract_citations_from_sa_outputs(sa_outputs)
        self.assertEqual(len(citations), 1)
        self.assertEqual(citations[0]["citation"], "PMID:12345678")

    def test_citation_extraction_non_dict_output_skipped(self):
        """SA entry with non-dict output must not raise."""
        from core.v9_orchestrator_graph import _extract_citations_from_sa_outputs

        sa_outputs = [
            {"agent": "imaging-specialist", "output": "some string output"},
        ]
        citations = _extract_citations_from_sa_outputs(sa_outputs)
        self.assertEqual(citations, [])

    def test_citation_extraction_includes_nested_molecular_citations(self):
        """Drug safety and trial option nested citations are positive evidence."""
        from core.v9_orchestrator_graph import _extract_citations_from_sa_outputs

        sa_outputs = [
            {
                "agent": "molecular-pathology-specialist", "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/molecular/0", "source_revision": 0,
                "output": {
                    "drug_safety_disclosures": [
                        {
                            "drug_name": "Dabrafenib",
                            "citation": {
                                "claim": "Dabrafenib label requires liver function monitoring.",
                                "citation": "DailyMed/openFDA Dabrafenib label",
                                "evidence_level": "Level 4",
                                "verified": True,
                                "tool_name": "drug_label_lookup_skill",
                                "tool_args": {"drug_name": "Dabrafenib"},
                            },
                        }
                    ],
                    "clinical_trial_options": [
                        {
                            "trial_id": "NCT00000000",
                            "citation": {
                                "claim": "ClinicalTrials.gov returned a recruiting melanoma trial.",
                                "citation": "ClinicalTrials.gov NCT00000000",
                                "evidence_level": "Level 4",
                                "verified": True,
                                "tool_name": "clinical_trials_search_skill",
                                "tool_args": {"condition": "melanoma", "biomarker": "BRAF V600E"},
                            },
                        }
                    ],
                },
            }
        ]

        citations = _extract_citations_from_sa_outputs(sa_outputs)
        self.assertEqual(len(citations), 2)
        self.assertEqual(citations[0]["source_agent"], "molecular-pathology-specialist")
        self.assertEqual(citations[0]["tool_name"], "drug_label_lookup_skill")
        self.assertIn('"drug_name": "Dabrafenib"', citations[0]["tool_args_json"])

    def test_patient_observation_citation_type_is_normalised(self):
        from core.v9_orchestrator_graph import _extract_citations_from_sa_outputs

        sa_outputs = [
            {
                "agent": "neurosurgery-specialist", "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/neurosurgery/0", "source_revision": 0,
                "output": {
                    "surgical_rationale": [
                        {
                            "claim": "头部MRI提示左侧脑室受压并中线结构右移。",
                            "citation": "Patient MRI observation (for direct imaging measurements with no external reference)",
                            "source_core_summary": "头部MRI：左侧脑室受压变形；中线结构右移。",
                            "evidence_level": "N/A",
                            "verified": True,
                            "tool_name": None,
                            "tool_args": None,
                            "claim_type": "guideline_recommendation",
                            "citation_type": "pubmed",
                        }
                    ]
                },
            }
        ]

        citations = _extract_citations_from_sa_outputs(sa_outputs)

        self.assertEqual(len(citations), 1)
        self.assertEqual(citations[0]["tool_name"], "patient_record")
        self.assertEqual(citations[0]["claim_type"], "patient_observation")
        self.assertEqual(citations[0]["citation_type"], "patient_record")
        self.assertEqual(citations[0]["verification_method"], "patient_record")
        self.assertTrue(citations[0]["verified"])

    def test_merge_report_citations_resolves_temporary_ref_entries(self):
        from core.v9_orchestrator_graph import _merge_report_citations

        source = [{
            "claim": "最大脑转移灶最大径约22mm。",
            "citation": "Patient MRI observation (for direct imaging measurements with no external reference)",
            "evidence_level": "N/A",
            "source_agent": "imaging-specialist",
            "verified": True,
            "tool_name": None,
            "tool_args_json": None,
        }]
        llm = [{
            "claim": "最大脑转移灶最大径约22mm。",
            "citation": "REF-1",
            "evidence_level": "N/A",
            "source_agent": "imaging-specialist",
            "verified": False,
        }]

        merged = _merge_report_citations(llm, source)

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["citation"], source[0]["citation"])
        self.assertTrue(merged[0]["verified"])

    def test_merge_report_citations_dedupes_same_external_source_across_agents(self):
        from core.v9_orchestrator_graph import _merge_report_citations

        source = [
            {
                "claim": "Capecitabine requires toxicity monitoring.",
                "citation": "DailyMed capecitabine label (queried via drug_label_lookup_skill)",
                "evidence_level": "Drug label",
                "source_agent": "primary-oncology-specialist",
                "verified": True,
                "tool_name": "drug_label_lookup_skill",
                "tool_args_json": '{"drug_name": "capecitabine"}',
            },
            {
                "claim": "Capecitabine has renal impairment considerations.",
                "citation": "DailyMed capecitabine label (queried via drug_label_lookup_skill)",
                "evidence_level": "Drug label",
                "source_agent": "molecular-pathology-specialist",
                "verified": True,
                "tool_name": "drug_label_lookup_skill",
                "tool_args_json": '{"drug_name": "capecitabine"}',
            },
        ]

        merged = _merge_report_citations([], source)

        self.assertEqual(len(merged), 1)
        self.assertEqual(
            merged[0]["citation"],
            "DailyMed capecitabine label (queried via drug_label_lookup_skill)",
        )

    def test_high_risk_inline_backfill_skips_evidence_gap_statement(self):
        from core.v9_orchestrator_graph import _ensure_high_risk_inline_citations

        report = {
            "primary_tumor_assessment": (
                "关于当前方案依沃西单抗、替莫唑胺、卡培他滨的血脑屏障穿透能力，"
                "本轮SA输出未提供可审计的CNS药代证据，因此不能做出高/中/低穿透判断；"
                "当前实际方案的CNS穿透证据缺口，不能据此推断其颅内药物学优势。"
            ),
            "claim_citations": [
                {
                    "claim": "Capecitabine requires toxicity monitoring.",
                    "citation": "DailyMed capecitabine label (queried via drug_label_lookup_skill)",
                    "evidence_level": "Drug label",
                    "source_agent": "primary-oncology-specialist",
                    "verified": True,
                    "tool_name": "drug_label_lookup_skill",
                    "source_core_summary": "Capecitabine label includes toxicity monitoring.",
                }
            ],
        }

        _ensure_high_risk_inline_citations(report)

        self.assertNotIn("DailyMed capecitabine label", report["primary_tumor_assessment"])

    def test_high_risk_inline_cleanup_removes_bad_refs_from_existing_gap_sentence(self):
        from core.v9_orchestrator_graph import _ensure_high_risk_inline_citations

        report = {
            "primary_tumor_assessment": (
                "当前方案卡培他滨相关毒性需监测[DailyMed capecitabine label (queried via drug_label_lookup_skill)]。"
                "关于当前方案依沃西单抗、替莫唑胺、卡培他滨的CNS穿透，本轮SA输出未提供可审计的CNS药代证据；"
                "当前实际方案的CNS穿透证据缺口，不能据此推断其颅内药物学优势"
                "[DailyMed capecitabine label (queried via drug_label_lookup_skill)]。"
            ),
            "claim_citations": [
                {
                    "claim": "Capecitabine requires toxicity monitoring.",
                    "citation": "DailyMed capecitabine label (queried via drug_label_lookup_skill)",
                    "evidence_level": "Drug label",
                    "source_agent": "primary-oncology-specialist",
                    "verified": True,
                    "tool_name": "drug_label_lookup_skill",
                    "source_core_summary": "Capecitabine label includes toxicity monitoring.",
                }
            ],
        }

        _ensure_high_risk_inline_citations(report)

        text = report["primary_tumor_assessment"]
        self.assertIn("毒性需监测[DailyMed capecitabine label", text)
        self.assertIn("CNS穿透证据缺口，不能据此推断其颅内药物学优势。", text)
        self.assertNotIn("优势[DailyMed capecitabine label", text)

    def test_inline_audit_accepts_patient_record_label_when_structured(self):
        from core.v9_orchestrator_graph import node_inline_citation_audit

        report = {
            "surgical_assessment": (
                "神经外科建议先完善影像并评估活检路径"
                "[Patient record: 复发病灶位于右侧颞叶；现有资料不足以确认切除可行性。]"
            ),
            "claim_citations": [
                {
                    "claim_id": "ns_patient_recurrence",
                    "claim": "复发病灶位于右侧颞叶，现有资料不足以确认切除可行性。",
                    "citation": "Patient record: 复发病灶位于右侧颞叶；现有资料不足以确认切除可行性。",
                    "evidence_level": "N/A",
                    "source_agent": "neurosurgery-specialist",
                    "verified": True,
                    "tool_name": "patient_record",
                    "source_core_summary": "复发病灶位于右侧颞叶。",
                }
            ],
        }

        out = node_inline_citation_audit({"final_report": json.dumps(report, ensure_ascii=False)})

        self.assertTrue(out["inline_citation_audit_passed"])
        self.assertEqual(out["inline_citation_patch_requests"], [])

    def test_inline_citation_patch_repairs_high_risk_field_without_rewrite(self):
        from core.v9_orchestrator_graph import node_inline_citation_audit, node_inline_citation_patch

        report = {
            "surgical_assessment": "神经外科建议择期手术活检以明确病理。",
            "claim_citations": [
                {
                    "claim_id": "ns_patient_biopsy",
                    "claim": "手术活检可用于明确病理。",
                    "citation": "Patient record: 右侧颞叶复发病灶，需进一步明确病理。",
                    "evidence_level": "N/A",
                    "source_agent": "neurosurgery-specialist",
                    "verified": True,
                    "tool_name": "patient_record",
                    "source_core_summary": "右侧颞叶复发病灶。",
                }
            ],
        }
        state = {"final_report": json.dumps(report, ensure_ascii=False)}

        audit = node_inline_citation_audit(state)
        self.assertFalse(audit["inline_citation_audit_passed"])
        self.assertEqual(audit["inline_citation_patch_requests"][0]["op"], "replace")
        self.assertEqual(audit["inline_citation_patch_requests"][0]["path"], "/surgical_assessment")

        patched = node_inline_citation_patch({
            "final_report": state["final_report"],
            "inline_citation_patch_requests": audit["inline_citation_patch_requests"],
            "inline_citation_patch_count": 0,
        })
        patched_report = json.loads(patched["final_report"])
        self.assertIn("[Patient record: 右侧颞叶复发病灶", patched_report["surgical_assessment"])

        reaudit = node_inline_citation_audit({"final_report": patched["final_report"]})
        self.assertTrue(reaudit["inline_citation_audit_passed"])

    def test_nonfatal_inline_audit_failure_routes_to_evidence_auditor(self):
        from core.v9_orchestrator_graph import route_after_inline_citation_audit

        route = route_after_inline_citation_audit({
            "final_report": json.dumps({"claim_citations": []}),
            "inline_citation_audit_passed": False,
            "inline_citation_audit_status": "semantic_review_required",
            "inline_citation_patch_requests": [],
            "inline_citation_patch_count": 2,
            "revision_count": 0,
        })

        self.assertEqual(route, "node_evidence_audit")

    def test_fatal_inline_audit_failure_still_routes_to_orchestrator(self):
        from core.v9_orchestrator_graph import route_after_inline_citation_audit

        route = route_after_inline_citation_audit({
            "final_report": json.dumps({"claim_citations": []}),
            "inline_citation_audit_passed": False,
            "inline_citation_audit_status": "fatal_structure_issue",
            "inline_citation_patch_requests": [],
            "inline_citation_patch_count": 0,
            "revision_count": 0,
        })

        self.assertEqual(route, "node_orchestrator_review")

    def test_remove_uncited_radionecrosis_chinese_risk_level(self):
        from core.v9_orchestrator_graph import _remove_uncited_radionecrosis_score

        report = {
            "radiation_plan": (
                "目前放疗科给出的放射性坏死风险评分约为中等风险。"
                "由于现有资料未提供剂量分布，需复核。"
            ),
            "claim_citations": [],
        }

        _remove_uncited_radionecrosis_score(report)

        self.assertNotIn("风险评分约为中等风险", report["radiation_plan"])
        self.assertIn("放射性坏死风险需结合既往剂量分布", report["radiation_plan"])

    def test_high_risk_support_boundary_warns_for_context_only_citation(self):
        from core.v9_orchestrator_graph import _high_risk_support_boundary_warnings

        report = {
            "systemic_therapy_recommendation": (
                "建议继续卡培他滨并严密监测毒性"
                "[DailyMed capecitabine label (queried via drug_label_lookup_skill)]。"
            ),
            "claim_citations": [
                {
                    "claim": "Capecitabine label includes toxicity monitoring.",
                    "citation": "DailyMed capecitabine label (queried via drug_label_lookup_skill)",
                    "evidence_level": "Drug label",
                    "source_agent": "primary-oncology-specialist",
                    "verified": True,
                    "tool_name": "drug_label_lookup_skill",
                }
            ],
        }

        warnings = _high_risk_support_boundary_warnings(report)

        self.assertEqual(len(warnings), 1)
        self.assertIn("context/safety sources", warnings[0])

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_orchestrator_review_does_not_reinject_bare_ref_citations(self, mock_llm_factory):
        """Regression for DEMO_PATIENT_003: restored citations must not be polluted by raw REF-X entries."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        mock_report = _mock_mdt_final_report(claim_citations=[
            {
                "claim": "SRS for 1-4 BM ≤3 cm.",
                "citation": "REF-1",
                "evidence_level": "Level 1",
                "source_agent": "imaging-specialist",
                "verified": False,
            },
            {
                "claim": "Osimertinib CNS penetrance supports intracranial control.",
                "citation": "REF-2",
                "evidence_level": "Level 2",
                "source_agent": "primary-oncology",
                "verified": False,
            },
        ])
        report_data = mock_report.model_dump.return_value
        report_data["radiation_plan"] = "推荐SRS局部治疗[REF-1]。"
        report_data["systemic_therapy_recommendation"] = "继续奥希替尼[REF-2]。"
        report_data["treatment_options"] = [
            {
                "option_id": "a",
                "domain": "local_therapy",
                "modality_or_action": "SRS",
                "rationale": "SRS evidence[REF-1]",
                "when_to_choose": "limited brain metastases",
                "risks_or_limitations": "requires planning",
                "evidence_citation_ids": ["REF-1"],
                "confidence": 0.8,
            },
            {
                "option_id": "b",
                "domain": "systemic_therapy",
                "modality_or_action": "osimertinib",
                "rationale": "CNS-active TKI[REF-2]",
                "when_to_choose": "EGFR-positive disease",
                "risks_or_limitations": "monitor toxicity",
                "evidence_citation_ids": ["REF-2"],
                "confidence": 0.7,
            },
        ]

        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        result = node_orchestrator_review(_make_minimal_state())
        final_report = json.loads(result["final_report"])
        final_citations = final_report["claim_citations"]

        self.assertGreaterEqual(len(final_citations), 2)
        self.assertFalse(any(
            str(c.get("citation", "")).startswith("REF-")
            for c in final_citations
        ))
        self.assertIn("PMID:29145322", {c["citation"] for c in final_citations})
        self.assertIn("PMID:31566091", {c["citation"] for c in final_citations})
        receipt = result["report_request_receipts"][0]
        self.assertEqual(receipt["status"], "complete")
        self.assertEqual(receipt["batch_id"], "orchestrator_final_report")
        self.assertEqual(result["report_execution_receipt"]["request_receipt_batch_id"],
                         receipt["batch_id"])

    def test_prognostic_context_extracts_age_and_extracranial_mets_from_record_text(self):
        from core.v9_orchestrator_graph import _derive_prognostic_context

        context = _derive_prognostic_context(
            {
                "patient_input": (
                    "住院号 DEMO_PATIENT_001。年龄 61。主诉 结肠癌术后6年，肺及颅内转移。"
                    "胸部CT 报告诊断:\"双肺多发转移\"。"
                )
            },
            [
                {
                    "agent": "primary-oncology-specialist", "status": "success",
                    "extraction_method": "structured_response",
                    "output_id": "test/primary/0", "source_revision": 0,
                    "output": {"primary_tumor_type": "Colorectal Cancer", "kps_score": None},
                },
                {"agent": "imaging-specialist", "status": "success",
                 "extraction_method": "structured_response",
                 "output_id": "test/imaging/0", "source_revision": 0,
                 "output": {"lesion_count": 4}},
            ],
        )

        factors = context["extracted_factors"]
        self.assertEqual(factors["age"], 61)
        self.assertTrue(factors["has_ecm"])
        self.assertEqual(context["scoring_result"]["missing_factors"], ["kps"])


class TestCitationReinjectWhenLlmDrops(unittest.TestCase):
    """Gate 7b: deterministic citation reinsertion when LLM returns empty claim_citations."""

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_citation_reinject_when_llm_drops(self, mock_llm_factory):
        """If structured_output returns empty claim_citations but SA citations exist,
        they must be reinjected into report_dict before serialisation."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        # LLM returns a report with empty claim_citations
        mock_report = _mock_mdt_final_report(claim_citations=[])
        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        state = _make_minimal_state()
        result = node_orchestrator_review(state)

        final_report_parsed = json.loads(result["final_report"])
        # SA had 2 positive citations; no-hit search logs are not EGR citations.
        self.assertGreater(len(final_report_parsed["claim_citations"]), 0)
        self.assertEqual(len(final_report_parsed["claim_citations"]), 2)

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_llm_only_citations_are_not_preserved_without_sa_provenance(self, mock_llm_factory):
        """The orchestrator cannot introduce new citations outside upstream SA evidence."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        llm_citations = [
            {
                "claim": "LLM-populated citation",
                "citation": "PMID:99999999",
                "evidence_level": "Level 1",
                "source_agent": "imaging-specialist",
                "verified": True,
            }
        ]
        mock_report = _mock_mdt_final_report(claim_citations=llm_citations)
        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        state = _make_minimal_state()
        result = node_orchestrator_review(state)

        final_report_parsed = json.loads(result["final_report"])
        self.assertEqual(len(final_report_parsed["claim_citations"]), 2)
        self.assertNotIn(
            "PMID:99999999",
            {c["citation"] for c in final_report_parsed["claim_citations"]},
        )


class TestEmptySaOutputsProducesValidReportStructure(unittest.TestCase):
    """Gate 7c: even with empty SA outputs, the node produces valid output structure."""

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_empty_sa_outputs_produces_valid_report_structure(self, mock_llm_factory):
        """With empty sa_outputs, node must return final_report (str) and messages (list)."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        # LLM returns a minimal valid report
        mock_report = _mock_mdt_final_report(claim_citations=[])
        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        state = _make_minimal_state(sa_outputs=[])
        result = node_orchestrator_review(state)

        # Must have final_report as a string
        self.assertIn("final_report", result)
        self.assertIsInstance(result["final_report"], str)

        # Must be valid JSON
        parsed = json.loads(result["final_report"])
        self.assertIsInstance(parsed, dict)

        # Must have messages list
        self.assertIn("messages", result)
        self.assertIsInstance(result["messages"], list)
        self.assertEqual(len(result["messages"]), 1)

        # Message must be AIMessage with name="orchestrator"
        msg = result["messages"][0]
        self.assertEqual(getattr(msg, "name", None), "orchestrator")

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_all_nine_modules_present_in_output(self, mock_llm_factory):
        """Output JSON must contain all 9 required module keys."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        mock_report = _mock_mdt_final_report(claim_citations=[])
        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        state = _make_minimal_state()
        result = node_orchestrator_review(state)
        parsed = json.loads(result["final_report"])

        required_modules = [
            "patient_summary",
            "imaging_assessment",
            "primary_tumor_assessment",
            "molecular_profile",
            "surgical_assessment",
            "radiation_plan",
            "systemic_therapy_recommendation",
            "mdt_consensus",
            "follow_up_protocol",
        ]
        for module in required_modules:
            self.assertIn(module, parsed, f"Module '{module}' missing from report")

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_exactly_one_llm_call_made(self, mock_llm_factory):
        """CLAUDE.md §5.3: node must invoke the LLM exactly once."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        mock_report = _mock_mdt_final_report(claim_citations=[])
        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        state = _make_minimal_state()
        node_orchestrator_review(state)

        self.assertEqual(mock_structured_llm.invoke.call_count, 1)

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_final_report_is_valid_json(self, mock_llm_factory):
        """final_report must always be parseable as JSON."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        mock_report = _mock_mdt_final_report(claim_citations=[])
        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        state = _make_minimal_state()
        result = node_orchestrator_review(state)

        try:
            json.loads(result["final_report"])
        except json.JSONDecodeError as exc:
            self.fail(f"final_report is not valid JSON: {exc}")

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_prognostic_context_is_injected_into_orchestrator_prompt(self, mock_llm_factory):
        """Module 7 closure: Orchestrator receives deterministic prognosis context."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        mock_report = _mock_mdt_final_report(claim_citations=[])
        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        state = _make_minimal_state(
            sa_outputs=[
                {
                    "agent": "primary-oncology-specialist", "status": "success",
                    "extraction_method": "structured_response",
                    "output_id": "test/primary/0", "source_revision": 0,
                    "output": {
                        "primary_tumor_type": "胃/贲门腺癌",
                        "kps_score": 60,
                        "systemic_control_status": "unknown",
                    },
                },
                {
                    "agent": "imaging-specialist", "status": "success",
                    "extraction_method": "structured_response",
                    "output_id": "test/imaging/0", "source_revision": 0,
                    "output": {"lesion_count": 2},
                },
            ],
            messages=[HumanMessage(content="57岁男性，胃/贲门腺癌，肺、肝及脑转移。")],
        )
        result = node_orchestrator_review(state)

        prompt = mock_structured_llm.invoke.call_args.args[0][0].content
        assert "Deterministic Prognostic Context" in prompt
        assert "GI-GPA" in prompt
        assert "Populate prognostic_assessment" in mock_structured_llm.invoke.call_args.args[0][1].content
        assert result["prognostic_context"]["scoring_result"]["normalized_tumor_type"] == "GI"

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_consensus_action_condition_consistency_block_in_prompt(self, mock_llm_factory):
        """Fix 4: synthesis prompt demands mdt_consensus/when_to_choose carry the
        same day-of-cycle execution gates as systemic_therapy_recommendation."""
        from core.v9_orchestrator_graph import node_orchestrator_review

        mock_report = _mock_mdt_final_report(claim_citations=[])
        mock_structured_llm = MagicMock()
        mock_structured_llm.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm = MagicMock()
        mock_llm.with_structured_output.return_value = mock_structured_llm
        mock_llm_factory.return_value = mock_llm

        state = _make_minimal_state(
            sa_outputs=[
                {
                    "agent": "primary-oncology-specialist", "status": "success",
                    "extraction_method": "structured_response",
                    "output_id": "test/primary/0", "source_revision": 0,
                    "output": {
                        "primary_tumor_type": "肺腺癌",
                        "kps_score": 80,
                        "systemic_control_status": "stable",
                    },
                },
            ],
            messages=[HumanMessage(content="58岁男性，肺腺癌脑转移。")],
        )
        node_orchestrator_review(state)

        prompt = mock_structured_llm.invoke.call_args.args[0][0].content
        assert "CONSENSUS/ACTION CONDITION CONSISTENCY" in prompt
        assert "mdt_consensus" in prompt
        assert "when_to_choose" in prompt
        assert "must NOT be more permissive than the safety floors" in prompt
        # The gate ordering: the consistency block sits after the option-set rule.
        assert prompt.index("6. OPTION SET") < prompt.index("CONSENSUS/ACTION CONDITION CONSISTENCY")
    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_arbitration_revision_is_bounded_by_report_authority_and_safety(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        mock_report = _mock_mdt_final_report(claim_citations=[])
        structured = MagicMock()
        structured.invoke.return_value = {
            "parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        state = _make_minimal_state()
        state.update({
            "revision_count": 1,
            "failure_arbitration_decision": {
                "failure_stage": "gate_1",
                "action": "revise_report",
                "rationale": "Synthetic replay of an overbroad arbitration instruction.",
                "warning_disclosure": "Keep unresolved evidence limits visible.",
                "report_revision_instruction": (
                    "Set source unknown to N/A, replace source_core_summary, and wait 2-4 weeks."),
                "revision_requests": [],
            },
        })

        from tempfile import TemporaryDirectory
        previous_cwd = os.getcwd()
        with TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                node_orchestrator_review(state)
            finally:
                os.chdir(previous_cwd)

        system_prompt, human_prompt = [
            message.content for message in structured.invoke.call_args.args[0]]
        assert "Set source unknown to N/A" in human_prompt
        assert "Apply this arbitration decision exactly" not in human_prompt
        assert "Apply this arbitration decision only within report/schema authority" in human_prompt
        assert "cannot authorize editing SA-owned" in human_prompt
        assert "Narrow or withdraw unsupported content" in human_prompt
        assert "Symptomatic Local-Therapy Timing" in system_prompt
        assert "routine reassessment in 2-4 weeks" in system_prompt
        assert "urgent radiation-oncology and neurosurgical assessment" in system_prompt


class TestMissingStructuredReport(unittest.TestCase):
    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_length_truncated_draft_is_discarded_fail_closed_not_published(self, mock_llm_factory):
        """A finish_reason='length' draft never publishes, even if its prefix parsed.

        The tail was never generated; a silently partial report is a clinical
        fabrication risk, so the receipt classifies the failure as a
        length-truncated execution and returns no report.
        """
        from core.v9_orchestrator_graph import node_orchestrator_review
        raw = AIMessage(content="", response_metadata={
            "finish_reason": "length", "id": "cut-off", "model_name": "test",
        })
        raw.usage_metadata = {"input_tokens": 5000, "output_tokens": 65536}
        structured = MagicMock()
        structured.invoke.return_value = {
            "parsed": _mock_mdt_final_report(), "parsing_error": None, "raw": raw}
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(_make_minimal_state())
        assert result["final_report"] is None
        assert result["gate_1_passed"] is False
        receipt = result["report_execution_receipt"]
        assert receipt["error_kind"] == "structured_report_output_truncated"
        assert receipt["retryable"] is True
        request_receipt = result["report_request_receipts"][0]
        assert request_receipt["status"] == "incomplete"
        assert request_receipt["response_metadata"]["finish_reason"] == "length"
        # No truncation instruction on the very first attempt.
        assert "OUTPUT LENGTH LIMIT" not in structured.invoke.call_args.args[0][1].content

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_length_truncated_failure_gets_one_concise_rewrite_retry(self, mock_llm_factory):
        """Truncation flows through the same bounded retry channel as transport.

        A truncation that survives its own concise rewrite must stop: the
        rewrite is a genuine second LLM response (finish_reason='length'
        again), not a hand-built receipt, so the bound is exercised for real.
        """
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
            route_after_failure_arbitration, END,
        )
        truncated = AIMessage(content="", response_metadata={"finish_reason": "length"})
        report = MagicMock()
        report.model_dump.return_value = {"claim_citations": []}
        structured = MagicMock()
        structured.invoke.side_effect = [
            # Attempt 1: truncation.
            {"parsed": report, "parsing_error": None, "raw": truncated},
            # Attempt 2 (authorized concise rewrite): truncates again.
            {"parsed": report, "parsing_error": None, "raw": truncated},
        ]
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        state = _make_minimal_state()
        first = node_orchestrator_review(state)
        assert first["final_report"] is None
        assert first["report_execution_receipt"]["error_kind"] == "structured_report_output_truncated"

        retry = node_orchestrator_failure_arbitration({**state, **first})
        assert retry["failure_arbitration_decision"]["action"] == "revise_report"
        assert "concisely" in retry["failure_arbitration_decision"]["rationale"]
        assert route_after_failure_arbitration({**state, **first, **retry}) == "node_orchestrator_review"

        # The rewrite attempt carries the deterministic concision instruction.
        second = node_orchestrator_review({**state, **first, **retry})
        prompt = structured.invoke.call_args.args[0][1].content
        assert "OUTPUT LENGTH LIMIT" in prompt
        assert "truncated by the provider" in prompt
        assert second["final_report"] is None
        assert second["report_execution_receipt"]["error_kind"] == "structured_report_output_truncated"
        assert second["report_execution_receipt"]["transport_retry_attempt"] == 1

        # The rewrite truncated too: its own retry is consumed, so arbitration
        # stops instead of minting a third authorization.
        stopped = node_orchestrator_failure_arbitration({**state, **first, **retry, **second})
        assert stopped["failure_arbitration_decision"]["action"] == "stop"
        assert route_after_failure_arbitration({**state, **first, **retry, **second, **stopped}) == END
        # Loop bound: only two paid synthesis calls for the whole sequence.
        assert structured.invoke.call_count == 2

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_length_truncated_parse_failure_keeps_truncation_classification(self, mock_llm_factory):
        """A truncated draft that also fails parsing is still truncation, not parse."""
        from core.v9_orchestrator_graph import node_orchestrator_review
        raw = AIMessage(content="", response_metadata={"finish_reason": "length"})
        structured = MagicMock()
        structured.invoke.return_value = {
            "parsed": None, "parsing_error": ValueError("incomplete JSON tail"), "raw": raw}
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(_make_minimal_state())
        assert result["final_report"] is None
        assert result["report_execution_receipt"]["error_kind"] == "structured_report_output_truncated"
        assert result["report_execution_receipt"]["retryable"] is True

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_schema_contract_failure_gets_one_field_fix_retry(self, mock_llm_factory):
        """A Pydantic ValidationError on a complete draft earns one targeted rewrite.

        Case21 regression: a Gate-1 rewrite emitted full clinical content but
        dropped `fact_ref` from four regimen components, and the old code
        classified the ValidationError as a non-retryable parse failure —
        hard stop with no final report. The contract failure now carries the
        exact field errors into a single authorized retry, bounded by the
        same entry_retry_authorized brake as truncation and transport.
        """
        from pydantic import BaseModel, ValidationError, model_validator
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
            route_after_failure_arbitration, END,
        )

        class _RecordedDose(BaseModel):
            drug_name: str
            fact_ref: str | None = None

            @model_validator(mode="after")
            def require_fact_ref(self):
                if self.drug_name and not self.fact_ref:
                    raise ValueError("Recorded dose needs a patient fact reference")
                return self

        class _SchemaReject(BaseModel):
            systemic_assessment: list[_RecordedDose]

        try:
            _SchemaReject(systemic_assessment=[{"drug_name": "tislelizumab"}])
            raise AssertionError("expected ValidationError")
        except ValidationError as exc:
            contract_error = exc

        raw = AIMessage(content="", response_metadata={
            "finish_reason": "tool_calls", "id": "schema-rejected", "model_name": "test"})
        raw.usage_metadata = {"input_tokens": 123870, "output_tokens": 47396}
        structured = MagicMock()
        structured.invoke.side_effect = [
            # Attempt 1: complete draft rejected by schema validation.
            {"parsed": None, "parsing_error": contract_error, "raw": raw},
            # Attempt 2 (authorized field-fix rewrite): violates again.
            {"parsed": None, "parsing_error": contract_error, "raw": raw},
        ]
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        state = _make_minimal_state()
        first = node_orchestrator_review(state)
        assert first["final_report"] is None
        receipt = first["report_execution_receipt"]
        assert receipt["error_kind"] == "structured_report_contract_failure"
        assert receipt["retryable"] is True
        assert receipt["entry_retry_authorized"] is False
        assert "Recorded dose needs a patient fact reference" in receipt["schema_remediation"]
        assert "systemic" in receipt["schema_remediation"]  # loc path is projected
        # No schema-fix instruction on the first attempt.
        assert "SCHEMA CONTRACT ERRORS" not in structured.invoke.call_args.args[0][1].content

        retry = node_orchestrator_failure_arbitration({**state, **first})
        assert retry["failure_arbitration_decision"]["action"] == "revise_report"
        assert "field-level" in retry["failure_arbitration_decision"]["rationale"]
        assert route_after_failure_arbitration({**state, **first, **retry}) == "node_orchestrator_review"

        # The rewrite carries the exact field-level contract errors.
        second = node_orchestrator_review({**state, **first, **retry})
        prompt = structured.invoke.call_args.args[0][1].content
        assert "SCHEMA CONTRACT ERRORS" in prompt
        assert "Recorded dose needs a patient fact reference" in prompt
        assert second["final_report"] is None
        assert second["report_execution_receipt"]["error_kind"] == "structured_report_contract_failure"
        assert second["report_execution_receipt"]["entry_retry_authorized"] is True

        # The rewrite still violates: its own retry is consumed, arbitration
        # stops instead of minting a third authorization.
        stopped = node_orchestrator_failure_arbitration({**state, **first, **retry, **second})
        assert stopped["failure_arbitration_decision"]["action"] == "stop"
        assert route_after_failure_arbitration(
            {**state, **first, **retry, **second, **stopped}) == END
        # Loop bound: only two paid synthesis calls for the whole sequence.
        assert structured.invoke.call_count == 2

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_non_pydantic_parse_failure_stays_non_retryable(self, mock_llm_factory):
        """JSON-shape and unknown-tool parse failures keep the historical stop.

        Only a Pydantic ValidationError (complete output, field-level defects)
        is a contract failure with a fix list. A generic parsing error on the
        same response shape must not silently gain a retry through the new
        classification.
        """
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
        )
        raw = AIMessage(content="", response_metadata={"finish_reason": "stop"})
        structured = MagicMock()
        structured.invoke.return_value = {
            "parsed": None, "parsing_error": ValueError("incomplete JSON tail"), "raw": raw}
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        state = _make_minimal_state()
        first = node_orchestrator_review(state)
        receipt = first["report_execution_receipt"]
        assert receipt["error_kind"] == "structured_report_parse_failure"
        assert receipt["retryable"] is False
        assert receipt.get("schema_remediation") in (None, "")
        stopped = node_orchestrator_failure_arbitration({**state, **first})
        assert stopped["failure_arbitration_decision"]["action"] == "stop"

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_missing_parsed_report_preserves_raw_transport_receipt(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review
        raw = AIMessage(content="", response_metadata={
            "finish_reason": "stop", "id": "empty-tool-response", "model_name": "test",
        })
        raw.usage_metadata = {"input_tokens": 123, "output_tokens": 45}
        structured = MagicMock()
        structured.invoke.return_value = {"parsed": None,
                                          "parsing_error": ValueError("synthetic parser details"),
                                          "raw": raw}
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(_make_minimal_state())
        assert result["final_report"] is None
        assert result["gate_1_passed"] is False
        assert result["audit_result"] == {}
        assert result["failure_arbitration_decision"] is None
        assert result["report_execution_receipt"]["error_kind"] == "structured_report_parse_failure"
        receipt = result["report_request_receipts"][0]
        assert receipt["status"] == "incomplete"
        assert receipt["response_metadata"]["finish_reason"] == "stop"
        assert receipt["response_metadata"]["tool_call_count"] == 0
        assert receipt["error_type"] == "ValueError"
        assert receipt["error"] == "synthetic parser details"
        assert len(receipt["messages"]) == 2

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_failed_rewrite_cannot_reaudit_an_incomplete_report(self, mock_llm_factory):
        import hashlib
        from core.v9_orchestrator_graph import node_orchestrator_review, route_after_failure_arbitration, END
        structured = MagicMock()
        structured.invoke.return_value = {
            "parsed": None, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        old_report = json.dumps({"claim_citations": []})
        state = _make_minimal_state()
        state["final_report"] = old_report
        state["revision_count"] = 2
        state["audit_result"] = {
            "audit_execution_status": "complete",
            "audited_report_sha256": hashlib.sha256(old_report.encode()).hexdigest(),
            "submitted_revision_review": {"status": "complete", "revision_resolutions": []},
            "submitted_revision_request_receipts": [{"batch_id": "source-review-1"}],
        }
        state["safety_audit_json"] = '{"critical_violations": [{"rule_id": "SI-old"}]}'
        state["gate_3_critical_violations"] = ["SI-old"]
        result = node_orchestrator_review(state)
        assert result["final_report"] is None
        assert result["audit_result"] == {
            "submitted_revision_review": state["audit_result"]["submitted_revision_review"],
            "submitted_revision_request_receipts": [{"batch_id": "source-review-1"}],
        }
        assert result["failure_arbitration_warning"] == ""
        assert result["safety_audit_json"] is None
        assert result["gate_3_critical_violations"] == []
        merged = {**state, **result}
        # The prior audit belongs to a report identity that no longer exists.
        # It cannot buy another audit or clinical admission for a missing report.
        for decision in (
            {"failure_stage": "gate_1", "action": "continue_with_warnings"},
            {"failure_stage": "gate_1", "action": "revise_report"},
        ):
            assert route_after_failure_arbitration({
                **merged, "failure_arbitration_decision": decision}) == END

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_synthesis_recovers_in_node_without_spending_arbitration_budget(self, mock_llm_factory):
        """A fourth provider request is bounded transport recovery, not a revision."""
        from core.v9_orchestrator_graph import node_orchestrator_review
        structured = MagicMock()
        structured.invoke.side_effect = [
            RuntimeError("APIConnectionError: Connection error."),
            RuntimeError("APIConnectionError: Connection error."),
            RuntimeError("APIConnectionError: Connection error."),
            {"parsed": _mock_mdt_final_report(), "parsing_error": None,
             "raw": AIMessage(content="")},
        ]
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        with patch("core.v9_orchestrator_graph.time.sleep", return_value=None) as sleep:
            result = node_orchestrator_review(_make_minimal_state())
        assert structured.invoke.call_count == 4
        assert [c.args[0] for c in sleep.call_args_list] == [5.0, 15.0, 30.0]
        assert result["final_report"]
        # A successful synthesis is one clinical draft, regardless of how many
        # disconnected provider requests were needed to obtain it.
        assert result["revision_count"] == 1
        assert not result.get("failure_arbitration_decision")
        assert result["report_execution_receipt"]["status"] == "complete"
        assert len(result["report_request_receipts"]) == 1

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_synthesis_transport_retry_stays_bounded_and_preserves_nontransport_stop(self, mock_llm_factory):
        """Four failed requests cannot mint another revision or swallow auth errors."""
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration)
        structured = MagicMock()
        structured.invoke.side_effect = RuntimeError("APIConnectionError: Connection error.")
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        with patch("core.v9_orchestrator_graph.time.sleep", return_value=None):
            result = node_orchestrator_review(_make_minimal_state())
        assert structured.invoke.call_count == 4
        assert result["final_report"] is None
        assert result["report_execution_receipt"]["error_type"] == "RuntimeError"
        assert result["report_execution_receipt"]["transport_retry_attempt"] == 0
        # One outer retry remains the safety-net for a request lineage that
        # survived all four transport attempts; it is not consumed by each retry.
        retry = node_orchestrator_failure_arbitration({**_make_minimal_state(), **result})
        assert retry["failure_arbitration_decision"]["action"] == "revise_report"

        structured.invoke.side_effect = RuntimeError("AuthenticationError: invalid credentials")
        structured.invoke.reset_mock()
        auth = node_orchestrator_review(_make_minimal_state())
        assert structured.invoke.call_count == 1
        assert auth["report_execution_receipt"]["retryable"] is False

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_message_only_transport_failure_preserves_bounded_retry_classification(self, mock_llm_factory):
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
            route_after_failure_arbitration, END,
        )
        structured = MagicMock()
        structured.invoke.side_effect = [
            RuntimeError("HTTP 503: service temporarily unavailable"),
            RuntimeError("HTTP 503: service temporarily unavailable"),
            RuntimeError("HTTP 503: service temporarily unavailable"),
            RuntimeError("HTTP 503: service temporarily unavailable"),
            RuntimeError("AuthenticationError: invalid credentials"),
        ]
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        state = _make_minimal_state()
        first = node_orchestrator_review(state)
        assert structured.invoke.call_count == 4
        assert first["report_execution_receipt"]["retryable"] is True
        assert "error" not in first["report_execution_receipt"]

        retry = node_orchestrator_failure_arbitration({**state, **first})
        assert retry["failure_arbitration_decision"]["action"] == "revise_report"
        assert route_after_failure_arbitration({**state, **first, **retry}) == "node_orchestrator_review"
        mock_llm_factory.return_value.with_structured_output.assert_called_once()

        changed = node_orchestrator_review({**state, **first, **retry})
        assert structured.invoke.call_count == 5
        assert "ORCHESTRATOR FAILURE ARBITRATION" not in structured.invoke.call_args.args[0][1].content
        assert changed["report_execution_receipt"]["retryable"] is False
        stopped = node_orchestrator_failure_arbitration({**state, **first, **retry, **changed})
        assert stopped["failure_arbitration_decision"]["action"] == "stop"
        assert route_after_failure_arbitration({**state, **first, **retry, **changed, **stopped}) == END
        # Two structured-report constructions, and no clinical arbitration LLM.
        assert mock_llm_factory.return_value.with_structured_output.call_count == 2

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_new_transient_after_successful_recovery_gets_its_own_bounded_retry(self, mock_llm_factory):
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
            route_after_failure_arbitration,
        )
        structured = MagicMock()
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        report = {"parsed": _mock_mdt_final_report(), "parsing_error": None,
                  "raw": AIMessage(content="")}
        state = _make_minimal_state()

        structured.invoke.side_effect = RuntimeError("APIConnectionError: Connection error.")
        with patch("core.v9_orchestrator_graph.time.sleep", return_value=None):
            first_failure = node_orchestrator_review(state)
        first_retry = node_orchestrator_failure_arbitration({**state, **first_failure})
        assert first_retry["failure_arbitration_decision"]["action"] == "revise_report"
        structured.invoke.side_effect = None
        structured.invoke.return_value = report
        recovered = node_orchestrator_review({**state, **first_failure, **first_retry})
        assert recovered["final_report"]
        assert recovered["report_execution_receipt"]["transport_retry_attempt"] == 1

        structured.invoke.side_effect = RuntimeError("HTTP 503: service temporarily unavailable")
        with patch("core.v9_orchestrator_graph.time.sleep", return_value=None):
            later_failure = node_orchestrator_review({**state, **first_failure, **first_retry, **recovered})
        second_retry = node_orchestrator_failure_arbitration({
            **state, **first_failure, **first_retry, **recovered, **later_failure})
        assert second_retry["failure_arbitration_decision"]["action"] == "revise_report"
        assert second_retry["failure_arbitration_stage_counts"] == {"report_execution": 2}
        assert route_after_failure_arbitration({
            **state, **first_failure, **first_retry, **recovered, **later_failure,
            **second_retry}) == "node_orchestrator_review"

        structured.invoke.side_effect = None
        structured.invoke.return_value = report
        second_recovery = node_orchestrator_review({
            **state, **first_failure, **first_retry, **recovered, **later_failure, **second_retry})
        assert second_recovery["final_report"]
        # The retry counter tracks the CURRENT request lineage, not a cumulative
        # total: after the first recovery completed, the second failure's retry
        # is its own lineage, so its receipt restarts at 1.
        assert second_recovery["report_execution_receipt"]["transport_retry_attempt"] == 1
        assert [receipt["request_id"] for receipt in second_recovery["report_request_receipts"]] == [
            "orchestrator_final_report:1", "orchestrator_final_report:2",
            "orchestrator_final_report:3", "orchestrator_final_report:4"]

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_transport_receipts_survive_successful_retry_without_prompt_payloads(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review
        structured = MagicMock()
        structured.invoke.side_effect = RuntimeError("APIConnectionError: Connection error.")
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        with patch("core.v9_orchestrator_graph.time.sleep", return_value=None):
            failed = node_orchestrator_review(_make_minimal_state())
        structured.invoke.side_effect = None
        structured.invoke.return_value = {
            "parsed": _mock_mdt_final_report(), "parsing_error": None,
            "raw": AIMessage(content=""),
        }
        recovered = node_orchestrator_review({**_make_minimal_state(), **failed})
        receipts = recovered["report_request_receipts"]
        assert len(receipts) == 2
        assert [receipt["status"] for receipt in receipts] == ["incomplete", "complete"]
        assert [receipt["request_id"] for receipt in receipts] == [
            "orchestrator_final_report:1", "orchestrator_final_report:2"]
        assert all(len(receipt["messages"]) == 2 for receipt in receipts)

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_transport_exception_invalidates_prior_report_and_safety(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review
        structured = MagicMock()
        structured.invoke.side_effect = RuntimeError("AuthenticationError: invalid credentials")
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        state = _make_minimal_state()
        state.update(final_report="stale prior report", gate_1_passed=True,
                     gate_3_passed=False, gate_3_critical_violations=["SI-old"],
                     safety_audit_json='{"critical_violations": [{"rule_id": "SI-old"}]}')
        result = node_orchestrator_review(state)
        assert result["final_report"] is None
        assert result["gate_1_passed"] is False
        assert result["gate_3_passed"] is None
        assert result["gate_3_critical_violations"] == []
        assert result["safety_audit_json"] is None
        assert result["report_execution_receipt"]["error_kind"] == "structured_report_transport_failure"
        assert result["report_execution_receipt"]["error_type"] == "RuntimeError"
        receipt = result["report_request_receipts"][0]
        assert receipt["status"] == "incomplete"
        assert receipt["error_type"] == "RuntimeError"
        assert len(receipt["messages"]) == 2


class TestBoundedSynthesisContext(unittest.TestCase):
    """Revision must not replay every old report and physical evidence payload."""

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_revision_prompt_uses_current_clinical_outputs_not_history_replay(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        replay_payload = "physical replay payload " * 1000
        historical_report = "historical full report " * 1000
        sa_outputs = [{
            "agent": "imaging-specialist", "output_id": "current-output", "source_revision": 2,
            "status": "success", "extraction_method": "structured_response", "output": {
                "reasoning": "Current comparison shows shrinkage; obtain prior images for confirmation.",
                "imaging_citations": [{
                    "claim_id": "image-current", "claim": "Current lesion is smaller.",
                    "citation": "Patient MRI observation", "source_core_summary": replay_payload,
                    "tool_args_json": replay_payload, "evidence_level": "N/A",
                }],
            },
        }]
        state = _make_minimal_state(sa_outputs=sa_outputs, messages=[
            SystemMessage(content="[SYSTEM] Triage Resolver selected current specialists."),
            AIMessage(content=historical_report, name="orchestrator"),
        ])
        state["patient_input"] = "synthetic current patient facts"
        mock_report = _mock_mdt_final_report(claim_citations=[])
        structured = MagicMock()
        structured.invoke.return_value = {"parsed": mock_report, "parsing_error": None, "raw": AIMessage(content="")}
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        node_orchestrator_review(state)

        prompt = structured.invoke.call_args.args[0][0].content
        assert "Current comparison shows shrinkage" in prompt
        assert "current-output" in prompt
        assert historical_report not in prompt
        assert replay_payload not in prompt
        assert "LATEST CLINICAL SA OUTPUTS" in prompt
        assert "SA CITATION REFERENCE MAP" in prompt
        assert "Full SA Claim Citations" not in prompt
        assert structured.invoke.call_count == 1

    def test_citation_projection_preserves_semantics_and_read_identity(self):
        from core.v9_orchestrator_graph import _synthesis_value_projection

        projected = _synthesis_value_projection({
            "claim_id": "c1", "claim": "Supported claim", "citation": "Source label",
            "source_core_summary": "long physical text", "tool_args_json": "replay arguments",
            "evidence_handle": "actual-handle", "source_agent": "imaging-specialist",
        })
        assert projected == {
            "claim_id": "c1", "claim": "Supported claim", "citation": "Source label",
            "evidence_level": None, "evidence_handle": "actual-handle",
            "evidence_receipt_id": None, "citation_type": None, "claim_type": None,
            "source_agent": "imaging-specialist",
        }


class TestRequiredClaimRevisionClosure(unittest.TestCase):
    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_revision_feedback_is_final_human_instruction(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        structured = MagicMock()
        structured.invoke.return_value = _claim_revision_response(derived=True)
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(_make_claim_revision_state())

        messages = structured.invoke.call_args.args[0]
        system_prompt = messages[0].content
        human_prompt = messages[1].content
        assert result["final_report"]
        assert "REMEDIATION AND REVISION REQUIRED" not in system_prompt
        assert "CLAIM-LEVEL AUDITOR OBSERVATIONS" not in system_prompt
        assert "REMEDIATION AND REVISION REQUIRED" in human_prompt
        assert "Narrow or withdraw report_partial." in human_prompt
        assert human_prompt.index("copying source claims verbatim by default") < human_prompt.index(
            "the default verbatim-copy rule is explicitly overridden")
        assert human_prompt.rstrip().endswith("=========================================")

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_exact_audited_replacement_repairs_verbatim_source_copy(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_claim_revision_state()
        state["audit_result"]["audit_findings"][0].update({
            "revision_action": "replace",
            "revision_claim": "MRI shows enhancement.",
        })
        structured = MagicMock()
        structured.invoke.return_value = _claim_revision_response(derived=False)
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(state)

        assert result["final_report"]
        claims = json.loads(result["final_report"])["claim_citations"]
        assert len(claims) == 1
        assert claims[0]["claim"] == "MRI shows enhancement."
        assert claims[0]["claim_origin"] == "derived"
        assert claims[0]["derived_from_claim_ids"] == ["partial"]
        assert result["report_execution_receipt"]["deterministic_claim_revision_ids"] == [
            "report_partial"]
        assert result["report_request_receipts"][-1][
            "deterministic_claim_revision_ids"] == ["report_partial"]
        human_prompt = structured.invoke.call_args.args[0][1].content
        assert "applies the audited replacement" in human_prompt
        assert "copy that row's exact old" not in human_prompt
        assert "MRI shows enhancement." not in human_prompt
        assert "claim_sha256" not in human_prompt
        assert "source_output_id" not in human_prompt
        assert structured.invoke.call_count == 1

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_exact_replacement_retry_uses_bounded_derived_claim_projection(self, mock_llm_factory):
        from core.v9_orchestrator_graph import (
            _bounded_audit_text, node_orchestrator_review,
            node_orchestrator_failure_arbitration,
        )

        state = _make_claim_revision_state()
        long_claim = "Derived old clinical claim. " + "x" * 2000
        previous_report = json.loads(state["final_report"])
        previous_report["claim_citations"][0]["claim"] = long_claim
        state["final_report"] = json.dumps(previous_report)
        import hashlib
        state["audit_result"]["audited_report_sha256"] = hashlib.sha256(
            state["final_report"].encode()).hexdigest()
        state["audit_result"]["audit_findings"][0].update({
            "claim": long_claim,
            "revision_action": "replace",
            "revision_claim": "MRI shows enhancement.",
        })
        first_response = _claim_revision_response(derived=False)
        first_response["parsed"].model_dump.return_value["claim_citations"] = []
        second_response = _claim_revision_response(derived=False)
        second_response["parsed"].model_dump.return_value["claim_citations"][0]["claim"] = (
            _bounded_audit_text(long_claim, 1600))
        structured = MagicMock()
        structured.invoke.side_effect = [first_response, second_response]
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        rejected = node_orchestrator_review(state)
        assert rejected["final_report"] is None
        assert len(rejected["report_execution_receipt"]["claim_remediation"][0]["claim"]) == 1600
        retry = node_orchestrator_failure_arbitration({**state, **rejected})
        recovered = node_orchestrator_review({**state, **rejected, **retry})

        retry_prompt = structured.invoke.call_args.args[0][1].content
        assert "do not copy any listed claim verbatim" not in retry_prompt
        assert "revision_action=replace" in retry_prompt
        assert recovered["final_report"]
        claims = json.loads(recovered["final_report"])["claim_citations"]
        assert len(claims) == 1
        assert claims[0]["claim"] == "MRI shows enhancement."
        assert recovered["report_execution_receipt"]["deterministic_claim_revision_ids"] == [
            "report_partial"]
        assert structured.invoke.call_count == 2

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_exact_replacement_overrides_model_derivation_in_temporary_handoff(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_claim_revision_state()
        state["audit_result"]["audit_findings"][0].update({
            "revision_action": "replace",
            "revision_claim": "MRI shows enhancement.",
        })
        response = _claim_revision_response(derived=False)
        response["parsed"].model_dump.return_value["claim_citations"][0]["claim"] = (
            "Another model-derived interpretation.")
        structured = MagicMock()
        structured.invoke.return_value = response
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(state)

        assert result["final_report"]
        claims = json.loads(result["final_report"])["claim_citations"]
        assert claims[0]["claim"] == "MRI shows enhancement."
        assert result["report_execution_receipt"]["unapplied_claim_revision_ids"] == []
        assert result["report_execution_receipt"]["deterministic_claim_revision_ids"] == [
            "report_partial"]
        handoff = result["report_request_receipts"][-1]["claim_revision_handoffs"][0]
        assert handoff["submitted_claim_forms"] == ["other_text"]
        assert handoff["handoff_status"] == "normalized_existing_ref"
        assert structured.invoke.call_count == 1

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_partial_deterministic_repair_is_visible_in_failure_receipts(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_claim_revision_state()
        for finding, replacement in zip(
                state["audit_result"]["audit_findings"],
                ["MRI shows enhancement.", "Only a narrower statement is supported."]):
            finding.update({"revision_action": "replace", "revision_claim": replacement})
        response = _claim_revision_response(derived=False)
        structured = MagicMock()
        structured.invoke.return_value = response
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(state)

        assert result["final_report"] is None
        assert result["report_execution_receipt"]["unapplied_claim_revision_ids"] == [
            "report_withdraw"]
        assert result["report_execution_receipt"]["deterministic_claim_revision_ids"] == [
            "report_partial"]
        assert result["report_request_receipts"][-1][
            "deterministic_claim_revision_ids"] == ["report_partial"]

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_stale_claim_audit_report_identity_stops_before_model_execution(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_claim_revision_state()
        state["audit_result"]["audited_report_sha256"] = "0" * 64
        structured = MagicMock()
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(state)

        assert result["final_report"] is None
        assert result["report_execution_receipt"]["error_kind"] == (
            "claim_revision_feedback_delivery_failure")
        assert "different report identity" in result[
            "report_execution_receipt"]["schema_remediation"]
        structured.invoke.assert_not_called()

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_unchanged_claim_gets_one_bounded_retry_then_derives_or_withdraws(self, mock_llm_factory):
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
            route_after_failure_arbitration,
        )

        structured = MagicMock()
        structured.invoke.side_effect = [
            _claim_revision_response(derived=False),
            _claim_revision_response(derived=True),
        ]
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        state = _make_claim_revision_state()

        rejected = node_orchestrator_review(state)

        assert rejected["final_report"] is None
        assert rejected["revision_count"] == 1
        receipt = rejected["report_execution_receipt"]
        assert receipt["error_kind"] == "structured_report_contract_failure"
        assert receipt["unapplied_claim_revision_ids"] == ["report_partial"]
        assert receipt["retryable"] is True
        assert len(receipt["claim_remediation"]) == 2
        retry = node_orchestrator_failure_arbitration({**state, **rejected})
        assert retry["failure_arbitration_decision"]["action"] == "revise_report"
        assert route_after_failure_arbitration({**state, **rejected, **retry}) == "node_orchestrator_review"

        recovered = node_orchestrator_review({**state, **rejected, **retry})

        retry_prompt = structured.invoke.call_args.args[0][1].content
        assert "PRESERVED CLAIM REVISION FEEDBACK" in retry_prompt
        assert "Narrow or withdraw report_partial." in retry_prompt
        assert "Narrow or withdraw report_withdraw." in retry_prompt
        assert recovered["final_report"]
        assert recovered["citation_ref_postprocess_errors"] == []
        claims = json.loads(recovered["final_report"])["claim_citations"]
        assert len(claims) == 1
        assert claims[0]["claim"] == "MRI shows enhancement."
        assert claims[0]["claim_origin"] == "derived"
        assert claims[0]["derived_from_claim_ids"] == ["partial"]
        assert claims[0]["source_output_id"] == "test/imaging/0"
        assert claims[0]["source_revision"] == 0
        assert all(claim["source_claim_id"] != "withdraw" for claim in claims)
        assert structured.invoke.call_count == 2

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_legacy_merge_cannot_reinsert_unchanged_or_withdrawn_required_claims(self, mock_llm_factory):
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
        )

        structured = MagicMock()
        structured.invoke.side_effect = [
            _claim_revision_response(derived=False),
            _claim_revision_response(derived=True),
        ]
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        state = _make_claim_revision_state()
        state["run_contract_context"] = {}
        rejected = node_orchestrator_review(state)
        assert rejected["final_report"] is None
        assert rejected["report_execution_receipt"]["unapplied_claim_revision_ids"] == [
            "report_partial"]
        retry = node_orchestrator_failure_arbitration({**state, **rejected})

        recovered = node_orchestrator_review({**state, **rejected, **retry})

        assert recovered["final_report"]
        claims = json.loads(recovered["final_report"])["claim_citations"]
        assert len(claims) == 1
        assert claims[0]["claim"] == "MRI shows enhancement."
        assert claims[0]["claim_origin"] == "derived"
        assert all(claim["source_claim_id"] != "withdraw" for claim in claims)

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_legacy_missing_prior_generation_rebinds_unique_current_source(self, mock_llm_factory):
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
        )

        state = _make_claim_revision_state()
        state["run_contract_context"] = {}
        previous_report = json.loads(state["final_report"])
        for claim in previous_report["claim_citations"]:
            claim.pop("source_output_id", None)
            claim.pop("source_revision", None)
        state["final_report"] = json.dumps(previous_report)
        structured = MagicMock()
        structured.invoke.side_effect = [
            _claim_revision_response(derived=False),
            _claim_revision_response(derived=True),
        ]
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        rejected = node_orchestrator_review(state)
        assert rejected["final_report"] is None
        retry = node_orchestrator_failure_arbitration({**state, **rejected})
        recovered = node_orchestrator_review({**state, **rejected, **retry})

        assert recovered["final_report"]
        claims = json.loads(recovered["final_report"])["claim_citations"]
        assert len(claims) == 1
        assert claims[0]["claim"] == "MRI shows enhancement."
        assert claims[0]["source_output_id"] == "test/imaging/0"
        assert claims[0]["source_revision"] == 0

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_legacy_missing_prior_generation_allows_complete_withdrawal(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_claim_revision_state()
        state["run_contract_context"] = {}
        previous_report = json.loads(state["final_report"])
        for claim in previous_report["claim_citations"]:
            claim.pop("source_output_id", None)
            claim.pop("source_revision", None)
        state["final_report"] = json.dumps(previous_report)
        report = _mock_mdt_final_report(claim_citations=[])
        structured = MagicMock()
        structured.invoke.return_value = {
            "parsed": report, "parsing_error": None, "raw": AIMessage(content=""),
        }
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(state)

        assert result["final_report"]
        assert json.loads(result["final_report"])["claim_citations"] == []

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_same_source_id_from_another_sa_is_not_mistaken_for_target(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _add_same_id_radiation_source(_make_claim_revision_state())
        report = _mock_mdt_final_report(claim_citations=[{
            "claim": "MRI shows enhancement; active disease.",
            "citation": "REF-3", "evidence_level": "N/A",
        }])
        structured = MagicMock()
        structured.invoke.return_value = {
            "parsed": report, "parsing_error": None, "raw": AIMessage(content=""),
        }
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(state)

        assert result["final_report"]
        claims = json.loads(result["final_report"])["claim_citations"]
        assert len(claims) == 1
        assert claims[0]["source_agent"] == "radiation-oncology-specialist"
        assert claims[0]["source_output_id"] == "test/radiation/0"

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_legacy_exclusion_is_scoped_to_exact_source_generation(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review, node_inline_citation_audit

        state = _add_same_id_radiation_source(_make_claim_revision_state())
        state["run_contract_context"] = {}
        structured = MagicMock()
        structured.invoke.return_value = _claim_revision_response(derived=True)
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        result = node_orchestrator_review(state)

        assert result["final_report"]
        claims = json.loads(result["final_report"])["claim_citations"]
        assert len(claims) == 2
        assert {(claim["source_agent"], claim["source_output_id"]) for claim in claims} == {
            ("imaging-specialist", "test/imaging/0"),
            ("radiation-oncology-specialist", "test/radiation/0"),
        }
        assert len({claim["claim_id"] for claim in claims}) == 2
        assert {claim["source_claim_id"] for claim in claims} == {"partial"}
        inline = node_inline_citation_audit({
            "final_report": result["final_report"],
            "citation_ref_postprocess_errors": result["citation_ref_postprocess_errors"],
        })
        assert inline["inline_citation_audit_status"] != "fatal_structure_issue"
        assert not any(error.get("reason") == "duplicate_claim_id"
                       for error in inline["inline_citation_audit_structured_errors"])

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_truncated_feedback_uses_full_claim_hash_across_retry(self, mock_llm_factory):
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
        )

        state = _make_claim_revision_state()
        long_claim = "MRI shows enhancement; active disease. " + "x" * 2000
        state["sa_outputs"][0]["output"]["imaging_citations"][0]["claim"] = long_claim
        previous_report = json.loads(state["final_report"])
        previous_report["claim_citations"][0]["claim"] = long_claim
        previous_report["claim_citations"][0]["source_claim"] = long_claim
        state["final_report"] = json.dumps(previous_report)
        state["audit_result"]["audit_findings"][0]["claim"] = long_claim
        responses = []
        for _ in range(2):
            response = _claim_revision_response(derived=False)
            response["parsed"].model_dump.return_value["claim_citations"][0]["claim"] = long_claim
            responses.append(response)
        structured = MagicMock()
        structured.invoke.side_effect = responses
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        first = node_orchestrator_review(state)
        assert first["final_report"] is None
        assert first["report_execution_receipt"]["unapplied_claim_revision_ids"] == [
            "report_partial"]
        feedback_row = first["report_execution_receipt"]["claim_remediation"][0]
        assert len(feedback_row["claim"]) == 1600
        assert len(feedback_row["claim_sha256"]) == 64
        retry = node_orchestrator_failure_arbitration({**state, **first})
        second = node_orchestrator_review({**state, **first, **retry})

        assert second["final_report"] is None
        assert second["report_execution_receipt"]["entry_retry_authorized"] is True
        assert second["report_execution_receipt"]["unapplied_claim_revision_ids"] == [
            "report_partial"]
        stopped = node_orchestrator_failure_arbitration({**state, **first, **retry, **second})
        assert stopped["failure_arbitration_decision"]["action"] == "stop"
        assert structured.invoke.call_count == 2

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_oversized_prompt_feedback_does_not_disable_machine_guard(self, mock_llm_factory):
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_claim_revision_state()
        template = state["audit_result"]["audit_findings"][0]
        for index in range(29):
            state["audit_result"]["audit_findings"].append({
                **template, "claim_id": f"extra_{index}",
                "claim": f"Additional unsupported claim {index}.",
            })
        structured = MagicMock()
        structured.invoke.return_value = _claim_revision_response(derived=False)
        mock_llm_factory.return_value.with_structured_output.return_value = structured

        rejected = node_orchestrator_review(state)

        assert rejected["final_report"] is None
        assert rejected["report_execution_receipt"]["unapplied_claim_revision_ids"] == [
            "report_partial"]
        assert len(rejected["report_execution_receipt"]["claim_remediation"]) == 31
        human_prompt = structured.invoke.call_args.args[0][1].content
        assert "AUDIT FEEDBACK DELIVERY INCOMPLETE" in human_prompt

    @patch("core.v9_orchestrator_graph.get_brain_client_langchain")
    def test_repeated_unchanged_claim_stops_without_third_synthesis(self, mock_llm_factory):
        from core.v9_orchestrator_graph import (
            node_orchestrator_review, node_orchestrator_failure_arbitration,
            route_after_failure_arbitration, END,
        )

        structured = MagicMock()
        structured.invoke.side_effect = [
            _claim_revision_response(derived=False),
            _claim_revision_response(derived=False),
        ]
        mock_llm_factory.return_value.with_structured_output.return_value = structured
        state = _make_claim_revision_state()
        first = node_orchestrator_review(state)
        retry = node_orchestrator_failure_arbitration({**state, **first})
        second = node_orchestrator_review({**state, **first, **retry})

        assert second["final_report"] is None
        assert second["report_execution_receipt"]["entry_retry_authorized"] is True
        stopped = node_orchestrator_failure_arbitration({**state, **first, **retry, **second})
        assert stopped["failure_arbitration_decision"]["action"] == "stop"
        assert route_after_failure_arbitration({
            **state, **first, **retry, **second, **stopped}) == END
        assert structured.invoke.call_count == 2


if __name__ == "__main__":
    unittest.main()
