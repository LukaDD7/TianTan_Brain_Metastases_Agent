"""Regression cases for the audited failure boundaries, using synthetic data.

No patient data, live evidence calls or model API calls are used here.
"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from core.evidence_policy import (
    evidence_context, validate_context, bind_evidence_tool, current_context,
    make_evidence_middleware,
)
from core.evidence_receipts import ReceiptStore, fetch_evidence_receipt
from schemas.systemic_therapy import (
    SystemicAssessmentV1, CnsExposureAssessmentV1, RegimenComponent,
    TreatmentEpisode, systemic_gaps, validate_evidence_links,
)
from schemas.v6_expert_schemas import read_primary_oncology_output
from skills.molecular_evidence_tools.scripts import api_tools as api
from skills.clinical_evidence_retrieval.scripts import corpus_catalog as cat
from skills.clinical_evidence_retrieval.scripts.search_evidence import (
    list_evidence_corpora, search_evidence, fetch_evidence_passage,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills.universal_bm_mdt_skill.scripts.format_report import _render_systemic_contract
from nodes.node_citation_verify.scripts import verify_citations as verifier


def bundle():
    fact = {"statement": "未记录", "value": None, "observed_at": None, "fact_ref": None}
    return {
        "decision_context": {"clinical_question": "本次是否暂停", "treatment_goal": "症状控制",
                             "performance_status": fact, "patient_preferences": fact},
        "treatment_history": [], "current_regimen": {"components": [], "identity_uncertainty": "末次给药不清"},
        "disease_compartments": [],
        "systemic_options": [{"option_id": "o_hold", "action": "contingent", "title": "补资料后讨论",
                              "target_compartments": ["unknown"], "rationale": "处方状态未确认",
                              "when_to_choose": "确认本次处方后", "limitations": "不能给出下一周期处方",
                              "alternatives_and_rejections": "尚不能比较具体药物"}],
        "eligibility_and_safety": [], "monitoring_and_reassessment": [], "evidence_alignment": [],
        "decision_gaps": [{"gap_id": "g1", "gap_type": "current_regimen_unclear", "option_ids": ["o_hold"],
                           "known_information": "病史只有末次单药", "decision_impact": "不能假定继续三联",
                           "next_action": "核对本次用药医嘱及暂停原因", "responsible_party": "主内科",
                           "limitation_until_resolved": "仅作条件讨论", "branches_after_resolution": "按确认状态重新比较"}],
        "coverage_review": [{"slot": x, "status": "conditional", "rationale": "待核实", "gap_ids": ["g1"]}
                            for x in ["current_regimen", "prior_failure", "option_comparison", "safety_and_support",
                                      "monitoring_and_exit", "patient_preferences", "evidence_applicability"]],
    }


EXPOSURE = {"evidence_status": "not_assessed", "penetrance_category": None, "limitations": "本库未查"}


def saved_receipt_case(tool_name, tool_args, result, **claim):
    ctx = validate_context({"evidence_handoff_version": "1.0.0", "receipt_run_id": "test"})
    store = ReceiptStore(ctx, "test/agent")
    ctx["_receipt_store"] = store
    row = store.record(tool_name, tool_args, json.dumps(result))
    receipts = [row]
    if tool_name in {"drug_label_lookup_skill", "pharmacy_label_lookup"}:
        with evidence_context(ctx):
            read = json.loads(fetch_evidence_receipt(
                receipt_handle(row) + ":section:warnings_precautions"))
        row = store.get(read["evidence_receipt_id"])
        receipts.append(row)
    citation = {
        "claim_id": "saved-claim", "claim": "synthetic claim", "citation": "saved source",
        "evidence_handle": receipt_handle(row), "source_core_summary": "source passage", **claim,
    }
    return ctx, receipts, citation


def primary():
    return {"reasoning": "合成测试", "primary_tumor_type": "unknown", "histology": None,
            "systemic_control_status": "unknown", "has_targetable_mutation": False,
            "cns_penetrance_level": None, "recommended_systemic_drug": None,
            "oncology_citations": [], "local_rejected_alternatives": [], "payload_version": "2.0.0",
            "systemic_assessment": bundle(), "cns_exposure_assessment": deepcopy(EXPOSURE)}


def pinned_manifest(tmp_path, text=None, published="2024-01-01"):
    pdf = tmp_path / "original.pdf"
    pdf.write_bytes(b"synthetic source, not a clinical document")
    block = tmp_path / "page.txt"
    block.write_text(text or "Pemetrexed renal monitoring\nTable header\nFootnote: synthetic only\n")
    entry = {"corpus_id": "page1", "document_id": "doc1", "block_id": "block1",
             "text_path": block.name, "pdf_path": pdf.name,
             "source_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
             "text_sha256": hashlib.sha256(block.read_bytes()).hexdigest(), "pdf_page": 3,
             "title": "Synthetic fixture", "source_version": published, "tumor_scope": ["cns_general"],
             "tier": "practice", "quality_status": "accepted_block"}
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"manifest_version": "1.0.0", "manifest_id": "test",
                                "collection_kind": "doctor_collection", "corpora": [entry]}))
    return path, block, pdf


def test_two_payload_readers_and_future_version_rejection():
    v2 = primary()
    assert read_primary_oncology_output(v2).payload_version == "2.0.0"
    v1 = {k: v for k, v in v2.items() if k not in {"payload_version", "systemic_assessment", "cns_exposure_assessment"}}
    v1["cns_penetrance_level"] = "low"
    assert read_primary_oncology_output(v1).cns_penetrance_level == "low"
    with pytest.raises(ValueError, match="unsupported_contract_version"):
        read_primary_oncology_output({**v2, "payload_version": "3.0.0"})


def test_formal_repair_cannot_reconstruct_missing_systemic_assessment():
    from core.schema_repair import repair_specialist_output
    from schemas.v6_expert_schemas import PrimaryOncologyOutputV2

    candidate = primary()
    rejected = {key: value for key, value in candidate.items() if key != "systemic_assessment"}
    with pytest.raises(ValueError, match="systemic_assessment.systemic_options"):
        repair_specialist_output(
            {"systemic_assessment": candidate["systemic_assessment"]}, rejected,
            PrimaryOncologyOutputV2, projected=True,
            projection={"systemic_assessment": candidate["systemic_assessment"]},
            repairable_keys=["systemic_assessment"])


@pytest.mark.parametrize("state", ["not_assessed", "insufficient_evidence"])
def test_unknown_exposure_never_becomes_none(state):
    assert CnsExposureAssessmentV1(**{**EXPOSURE, "evidence_status": state}).penetrance_category is None
    with pytest.raises(ValidationError):
        CnsExposureAssessmentV1(**{**EXPOSURE, "evidence_status": state, "penetrance_category": "none"})


@pytest.mark.parametrize("change", ["missing_unit", "missing_basis", "recorded_without_fact", "proposed_without_evidence"])
def test_dose_origin_and_reference_required(change):
    c = {"drug_name": "synthetic", "status": "historical", "dose_value": 10, "dose_unit": "mg",
         "dose_basis": "patient_record", "fact_ref": "history#1"}
    if change == "missing_unit": c["dose_unit"] = None
    if change == "missing_basis": c["dose_basis"] = None
    if change == "recorded_without_fact": c.update(fact_ref=None, evidence_ids=["e1"])
    if change == "proposed_without_evidence": c["dose_basis"] = "proposed_standard"
    with pytest.raises(ValidationError): RegimenComponent(**c)


def test_gap_references_and_latest_source_replace_without_inventing_drugs():
    from core.v9_orchestrator_graph import _reconcile_systemic_source, _latest_sa_outputs
    old, new = primary(), primary()
    old["systemic_assessment"]["systemic_options"][0]["title"] = "旧建议"
    new["systemic_assessment"]["systemic_options"][0]["title"] = "新建议"
    records = [{"agent": "primary-oncology-specialist", "output": p,
                "status": "success", "extraction_method": "structured_response",
                "source_revision": n, "output_id": f"run/po/{n}"}
               for n, p in enumerate([old, new])]
    report = {"systemic_assessment": old["systemic_assessment"], "treatment_options": [
        {"option_id": "rank1", "domain": "systemic_therapy", "source_option_ids": ["o_hold"]}]}
    _reconcile_systemic_source(report, _latest_sa_outputs(records))
    assert report["systemic_assessment"]["source_revision"] == 1
    assert report["systemic_assessment"]["systemic_options"][0]["title"] == "新建议"
    report["systemic_assessment"]["systemic_options"][0]["title"] = "mutated"
    assert new["systemic_assessment"]["systemic_options"][0]["title"] == "新建议"
    assert any("主内科" in x for x in systemic_gaps(new))


def test_rejected_latest_systemic_bundle_cannot_replace_or_restore_clinical_content():
    from core.v9_orchestrator_graph import _latest_sa_outputs, _reconcile_systemic_source
    report = {"systemic_assessment": bundle(), "cns_exposure_assessment": deepcopy(EXPOSURE),
              "treatment_options": []}
    records = [{"agent": "primary-oncology-specialist", "status": "degraded",
                "extraction_method": "tool_calls", "error_type": "SystemicContractValidationError",
                "output": primary(), "source_revision": 1, "output_id": "rejected"}]
    warnings = _reconcile_systemic_source(report, _latest_sa_outputs(records))
    assert report["systemic_assessment"] is None
    assert report["cns_exposure_assessment"] is None
    assert any("No valid primary-oncology" in warning for warning in warnings)


def _incomplete_cns_candidate():
    return {
        "patient_summary": {"patient_demographics": "58F", "primary_diagnosis": "NSCLC",
                            "kps_score": 80},
        "imaging_assessment": {"lesion_count": 2, "max_diameter_cm": 2.3,
                               "mass_effect": "mild", "key_imaging_findings": "Two BM."},
        "primary_tumor_assessment": "合成", "molecular_profile": "合成",
        "surgical_assessment": "合成", "radiation_plan": "合成",
        "systemic_therapy_recommendation": "合成", "prognostic_assessment": "合成",
        "mdt_consensus": "合成", "follow_up_protocol": "合成", "overall_confidence": "合成",
        "claim_citations": [], "treatment_options": [],
        "cns_exposure_assessment": {
            "evidence_status": "supported", "penetrance_category": "high",
            "limitations": "r4 形态的缺失机械字段草稿",
        },
    }


def test_incomplete_chair_cns_draft_is_replaced_before_strict_final_validation(monkeypatch):
    from langchain_core.messages import AIMessage
    from core import v9_orchestrator_graph as graph

    source = primary()
    source["cns_exposure_assessment"] = {
        "evidence_status": "supported", "penetrance_category": "high",
        "category_basis": "agent_interpretation", "evidence_ids": ["po_e08", "po_e09"],
        "limitations": "合成上游 CNS 判断",
    }
    source["oncology_citations"] = [
        {"claim_id": "po_e08", "claim": "合成 CNS 证据 1", "citation": "Synthetic 1"},
        {"claim_id": "po_e09", "claim": "合成 CNS 证据 2", "citation": "Synthetic 2"},
    ]
    candidate = _incomplete_cns_candidate()
    with pytest.raises(ValidationError, match="needs evidence and its basis"):
        graph.MDTFinalReportV31.model_validate(candidate)
    assert graph.MDTFinalReportDraftV31.model_validate(candidate).cns_exposure_assessment == candidate[
        "cns_exposure_assessment"]

    bound_schemas = []

    class Structured:
        def invoke(self, *_args, **_kwargs):
            try:
                parsed = bound_schemas[0].model_validate(candidate)
                error = None
            except ValidationError as exc:
                parsed, error = None, exc
            return {"parsed": parsed, "parsing_error": error,
                    "raw": AIMessage(content="", response_metadata={"finish_reason": "tool_calls"})}

    class Model:
        def with_structured_output(self, schema, include_raw):
            assert include_raw is True
            bound_schemas.append(schema)
            return Structured()

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: Model())
    result = graph.node_orchestrator_review({
        "patient_input": "synthetic", "messages": [], "revision_count": 1,
        "run_contract_context": {
            "evidence_policy": "standard", "systemic_contract_v2": True,
            "evidence_handoff_version": "1.0.0",
        },
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "success",
            "extraction_method": "structured_response", "output": source,
            "source_revision": 2, "output_id": "run/primary/2",
        }],
    })
    assert bound_schemas == [graph.MDTFinalReportDraftV31]
    assert result["report_execution_receipt"]["status"] == "complete"
    final = json.loads(result["final_report"])
    assert final["contract_id"] == "TTBM-MDT-EVIDENCE"
    assert final["cns_exposure_assessment"] == CnsExposureAssessmentV1.model_validate(
        source["cns_exposure_assessment"]).model_dump()
    graph.MDTFinalReportV31.model_validate(final)


def test_handoff_without_systemic_backfill_keeps_strict_cns_failure_receipt(monkeypatch):
    from langchain_core.messages import AIMessage
    from core import v9_orchestrator_graph as graph
    candidate = _incomplete_cns_candidate()
    bound_schemas = []

    class Structured:
        def invoke(self, *_args, **_kwargs):
            try:
                parsed, error = bound_schemas[0].model_validate(candidate), None
            except ValidationError as exc:
                parsed, error = None, exc
            return {"parsed": parsed, "parsing_error": error,
                    "raw": AIMessage(content="", response_metadata={"finish_reason": "tool_calls"})}

    class Model:
        def with_structured_output(self, schema, include_raw):
            bound_schemas.append(schema)
            return Structured()

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: Model())
    result = graph.node_orchestrator_review({
        "patient_input": "synthetic", "messages": [], "sa_outputs": [],
        "run_contract_context": {
            "evidence_policy": "standard", "systemic_contract_v2": False,
            "evidence_handoff_version": "1.0.0",
        },
    })
    assert bound_schemas == [graph.MDTFinalReportV31]
    assert result["final_report"] is None
    assert result["report_execution_receipt"]["status"] == "incomplete"
    assert result["report_execution_receipt"]["error_kind"] == "structured_report_contract_failure"


@pytest.mark.parametrize("field", [
    "eligibility_and_safety", "monitoring_and_reassessment", "decision_gaps",
])
def test_unknown_option_reference_names_location_invalid_and_declared_ids(field):
    b = bundle()
    if field == "eligibility_and_safety":
        b[field] = [{"condition_id": "c1", "option_ids": ["o_hold", "never_created"],
                     "parameter": "synthetic", "patient_fact": bundle()["decision_context"]["performance_status"],
                     "prerequisite_action": "synthetic", "toxicity_adjustment_or_support": "synthetic"}]
    elif field == "monitoring_and_reassessment":
        b[field] = [{"option_ids": ["never_created"], "monitoring": "synthetic",
                     "continue_condition": "synthetic", "hold_or_switch_trigger": "synthetic"}]
    else:
        b[field][0]["option_ids"] = ["never_created"]
    with pytest.raises(ValidationError) as exc:
        SystemicAssessmentV1(**b)
    message = str(exc.value)
    assert f"{field}[0].option_ids" in message
    assert "'never_created'" in message
    assert "declared option_ids: ['o_hold']" in message


def test_dangling_option_gap_and_claim_ids_rejected():
    b = bundle()
    b["decision_gaps"][0]["option_ids"] = ["never_created"]
    with pytest.raises(ValidationError): SystemicAssessmentV1(**b)
    b = bundle()
    b["coverage_review"][0]["gap_ids"] = []
    with pytest.raises(ValidationError): SystemicAssessmentV1(**b)
    b = bundle()
    b["systemic_options"][0]["evidence_ids"] = ["missing_claim"]
    with pytest.raises(ValueError): validate_evidence_links(b, EXPOSURE, [])


def test_render_only_displays_authored_fields_and_does_not_mutate():
    b = bundle()
    before = deepcopy(b)
    text = "\n".join(_render_systemic_contract({"systemic_assessment": b}))
    assert "核对本次用药医嘱" in text and "仅作条件讨论" in text
    assert "mg" not in text and "培美曲塞" not in text
    assert b == before


def test_handoff_render_only_marks_pharmacy_review_when_it_actually_ran():
    b = bundle()
    plain = "\n".join(_render_systemic_contract({
        "systemic_assessment": b, "payload_version": "3.1.0",
        "contract_id": "TTBM-MDT-EVIDENCE",
    }))
    reviewed = "\n".join(_render_systemic_contract({
        "systemic_assessment": b, "payload_version": "3.1.0",
        "contract_id": "TTBM-MDT-PHARMACY",
    }))
    assert "药学另审" not in plain
    assert "药学另审" in reviewed


def test_render_unknown_treatment_line_never_exposes_python_none():
    b = bundle()
    b["treatment_history"] = [{
        "episode_id": "adjuvant_synthetic", "line_number": None,
        "line_certainty": "unknown", "components": [],
        "response_by_compartment": "疗效节点未提供",
    }]
    text = "\n".join(_render_systemic_contract({"systemic_assessment": b}))
    assert "线次：未能精确判定（unknown）" in text
    assert "线次：None" not in text
    assert "revision：None" not in text


def test_fixed_manifest_scope_hash_and_pdf_page(tmp_path):
    manifest, block, pdf = pinned_manifest(tmp_path)
    ctx = validate_context({"evidence_policy": "doctor_collection_only", "manifest_paths": [str(manifest)]})
    with evidence_context(ctx):
        listed = json.loads(list_evidence_corpora())
        assert listed["corpora_searched"] == ["page1"]
        assert not json.loads(fetch_evidence_passage("nccn_cns", 1, 2))["hits"]
        hit = json.loads(search_evidence("培美曲塞 renal", "page1"))["hits"][0]
        assert hit["provenance"]["pdf_pages"] == [3]
        pdf.write_bytes(b"source changed")
        assert json.loads(fetch_evidence_passage("page1", 1, 3))["stop"]["reason"] == "source_hash_mismatch"


def test_manifest_and_text_tamper_do_not_use_stale_summary(tmp_path):
    manifest, block, pdf = pinned_manifest(tmp_path)
    ctx = validate_context({"evidence_policy": "doctor_collection_only", "manifest_paths": [str(manifest)]})
    with evidence_context(ctx):
        block.write_text("edited extracted text")
        assert json.loads(search_evidence("edited", "page1"))["stop"]["reason"] == "source_hash_mismatch"
        manifest.write_text(manifest.read_text() + "\n")
        assert json.loads(list_evidence_corpora())["stop"]["reason"] == "source_hash_mismatch"
    with pytest.raises(ValueError, match="hash changed"): validate_context(ctx)


@pytest.mark.parametrize("published", ["2027-01-01", "2026", "unverified", None])
def test_knowledge_cutoff_excludes_future_or_unresolved_date(tmp_path, published):
    manifest, _, _ = pinned_manifest(tmp_path, published=published)
    ctx = validate_context({"evidence_policy": "doctor_collection_only", "manifest_paths": [str(manifest)], "knowledge_cutoff": "2026-06-01"})
    with evidence_context(ctx): assert cat.runtime_corpus() == {}


def test_full_table_continuation_keeps_footnote(tmp_path):
    manifest, _, _ = pinned_manifest(tmp_path, "Table title\n" + "\n".join(f"row {i}" for i in range(125)) + "\nFootnote LIMITATION")
    ctx = validate_context({"evidence_policy": "doctor_collection_only", "manifest_paths": [str(manifest)]})
    with evidence_context(ctx):
        first = json.loads(fetch_evidence_passage("page1", 1, 200))
        assert first["truncated"] and first["continuation_start_line"] == 101
        second = json.loads(fetch_evidence_passage("page1", first["continuation_start_line"], 200))
        assert "LIMITATION" in second["hits"][0]["text"] and not second["truncated"]


def test_mixed_query_preserves_drug_subject(tmp_path, monkeypatch):
    path = tmp_path / "fixture.md"
    path.write_text("Carboplatin renal function 45\n" * 4 + "\n" * 15 + "Pemetrexed renal function 45")
    monkeypatch.setattr(cat, "CORPUS", {"x": cat.CorpusEntry("x", path, "practice", ("cns_general",))})
    hits = json.loads(search_evidence("培美曲塞 renal 45", "x"))["hits"]
    assert hits and all("Pemetrexed" in hit["text"] for hit in hits)


def test_worker_threads_carry_isolated_policy_and_log_blocks():
    def pubmed_search_skill(): return "network would be called"
    ctx = {"evidence_policy": "doctor_collection_only", "policy_events": []}
    blocked = bind_evidence_tool(pubmed_search_skill, ctx)
    normal = bind_evidence_tool(pubmed_search_skill, {"evidence_policy": "standard"})
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.submit(blocked), pool.submit(normal)
        assert json.loads(a.result())["status"] == "blocked_by_policy"
        assert b.result() == "network would be called"
    assert len(ctx["policy_events"]) == 1 and current_context() == {}


@pytest.mark.parametrize("name", ["execute", "task", "write_todos", "read_file", "grep", "web_search"])
def test_injected_tool_bypass_is_blocked(name):
    middleware = make_evidence_middleware({"evidence_policy": "doctor_collection_only", "policy_events": []}, {"search_evidence"})
    request = SimpleNamespace(tool_call={"name": name, "id": "1"})
    def handler(_): pytest.fail("Unlisted tool handler must not execute")
    result = middleware.wrap_tool_call(request, handler)
    assert json.loads(result.content)["status"] == "blocked_by_policy"
    assert asyncio.run(middleware.awrap_tool_call(request, handler)).tool_call_id == "1"


def test_saved_receipt_never_calls_online_and_unbound_summary_fails(monkeypatch):
    def network(**_): pytest.fail("HTTP evidence must not execute")
    monkeypatch.setattr(api, "pubmed_search_skill", network)
    ctx, receipts, citation = saved_receipt_case(
        "pubmed_search_skill", {"queries": ["test"]},
        {"status": "success", "articles": [{"pmid": "123", "abstract": "source passage"}]},
        citation="PMID:123", evidence_level="Level 2",
    )
    with evidence_context(ctx):
        updated, verified, failed, _ = verifier.verify_citations([deepcopy(citation)], evidence_receipts=receipts)
        assert (verified, failed) == (1, 0)
        unbound = {key: value for key, value in citation.items() if key != "evidence_handle"}
        updated, verified, failed, _ = verifier.verify_citations([unbound], evidence_receipts=receipts)
        assert (verified, failed) == (0, 1)
        assert updated[0]["verification_warning"] == "missing_execution_handle"


def test_pinned_saved_receipt_does_not_verify_changed_hash():
    provenance = {"source_sha256": "new", "document_id": "d", "block_id": "b"}
    ctx, receipts, citation = saved_receipt_case(
        "fetch_evidence_passage", {"corpus_id": "x", "start_line": 1, "end_line": 2},
        {"status": "success", "hits": [{"text": "source passage", "provenance": provenance}]},
        citation="Guideline", source_provenance={**provenance, "source_sha256": "old"},
    )
    with evidence_context(ctx):
        updated, _, failed, _ = verifier.verify_citations([citation], evidence_receipts=receipts)
    assert failed == 1 and not updated[0]["verified"]


def spl(route="INTRAVENOUS", long=False):
    text = "FULL DOSE TABLE " + ("synthetic row " * 200 if long else "row")
    return f'''<document xmlns="urn:hl7-org:v3"><effectiveTime value="20250101"/><versionNumber value="3"/>
    <routeCode displayName="{route}"/>
    <component><section><title>2 DOSAGE AND ADMINISTRATION</title><text><table><tr><th>Header</th><td>{text}</td></tr></table><paragraph>Footnote retained</paragraph></text></section></component>
    <component><section><title>5 WARNINGS AND PRECAUTIONS</title><text><paragraph>Renal monitoring synthetic warning</paragraph></text></section></component></document>'''


def daily_fixture(monkeypatch, xml=None, body_error=False, fallback=None, title="PEMETREXED injection"):
    calls = []
    def get(url, **kwargs):
        calls.append(url)
        if url.endswith("spls.json"):
            return {"ok": True, "data": {"data": [{"setid": "set1", "title": title}]}}
        if url.endswith(".xml"):
            return {"ok": False, "error": "body unavailable"} if body_error else {"ok": True, "data": {"spl_xml": xml or spl()}}
        return {"ok": True, "data": {"results": fallback or []}}
    monkeypatch.setattr(api, "_safe_get", get)
    return calls


def test_dailymed_real_xml_format_preserves_long_table(monkeypatch):
    calls = daily_fixture(monkeypatch, spl(long=True))
    result = json.loads(api.drug_label_lookup_skill("培美曲塞", expected_route="iv"))
    assert result["retrieval_status"] == "content_available" and result["result_version"] == "2.0.0"
    assert len(result["safety_sections"]["dosage_administration"]) > 1600
    assert "Footnote retained" in result["safety_sections"]["dosage_administration"]
    assert any(url.endswith("/set1.xml") for url in calls)


def test_empty_details_reaches_fallback_not_false_success(monkeypatch):
    calls = daily_fixture(monkeypatch, body_error=True)
    result = json.loads(api.drug_label_lookup_skill("pemetrexed"))
    assert any("fda" in url for url in calls)
    assert result["retrieval_status"] == "metadata_only" and result["status"] != "success"


def test_label_fallback_body_identity_and_sections(monkeypatch):
    item = {"openfda": {"generic_name": ["pemetrexed"], "route": ["INTRAVENOUS"]},
            "effective_time": "20250101", "dosage_and_administration": ["Full dose chapter"],
            "warnings_and_precautions": ["Full warning chapter"]}
    daily_fixture(monkeypatch, body_error=True, fallback=[item])
    result = json.loads(api.drug_label_lookup_skill("pemetrexed", expected_route="iv"))
    assert result["retrieval_status"] == "content_available" and result["source"] == "openFDA drug label"
    assert result["identity"]["routes"] == ["INTRAVENOUS"]


@pytest.mark.parametrize("route,title", [("ORAL", "PEMETREXED injection"), ("INTRAVENOUS", "CARBOPLATIN injection")])
def test_wrong_route_or_product_not_accepted(monkeypatch, route, title):
    daily_fixture(monkeypatch, xml=spl(route), title=title)
    result = json.loads(api.drug_label_lookup_skill("pemetrexed", expected_route="iv"))
    assert result["status"] != "success" and not result["safety_sections"]


def test_missing_requested_section_is_explicit_and_network_errors_not_no_hits(monkeypatch):
    daily_fixture(monkeypatch)
    result = json.loads(api.drug_label_lookup_skill("pemetrexed", required_sections=["contraindications"]))
    assert result["retrieval_status"] == "partial_content" and result["missing_sections"] == ["contraindications"]
    calls = []
    def outage(url, **kwargs):
        calls.append(url)
        return {"ok": False, "error": "fixture outage https://example.test?api_key=secret"}
    monkeypatch.setattr(api, "_safe_get", outage)
    result = json.loads(api.drug_label_lookup_skill("pemetrexed"))
    assert result["retrieval_status"] == "error"
    assert len(calls) == 2 * len(result["aliases_tried"][:3])
    assert len({attempt["query"] for attempt in result["attempts"]}) == len(result["aliases_tried"][:3])
    assert {attempt["source"] for attempt in result["attempts"]} == {"DailyMed", "openFDA"}
    assert all(attempt["error"].endswith("api_key=<redacted>") for attempt in result["attempts"])
    assert "secret" not in json.dumps(result)


def test_dailymed_transport_failure_tries_next_bounded_alias(monkeypatch):
    monkeypatch.setattr(api, "_drug_name_alias_context", lambda _: {
        "canonical_drug_name": "canonical", "aliases_tried": ["canonical", "ALIAS"],
    })
    calls = []

    def transport(url, **kwargs):
        calls.append(url)
        if url.endswith("spls.json"):
            if kwargs["params"]["drug_name"] == "canonical":
                return {"ok": False, "error": "temporary outage"}
            return {"ok": True, "data": {"data": [{"setid": "set1", "title": "ALIAS injection"}]}}
        return {"ok": True, "data": {"spl_xml": spl()}}

    monkeypatch.setattr(api, "_safe_get", transport)
    result = json.loads(api.drug_label_lookup_skill("canonical", expected_route="iv"))
    assert result["retrieval_status"] == "content_available"
    assert [attempt["query"] for attempt in result["attempts"] if "query" in attempt] == [
        "canonical", "ALIAS"]
    assert len(calls) == 3


def test_openfda_transport_failure_tries_next_bounded_alias(monkeypatch):
    monkeypatch.setattr(api, "_drug_name_alias_context", lambda _: {
        "canonical_drug_name": "canonical", "aliases_tried": ["canonical", "ALIAS"],
    })

    def transport(url, **kwargs):
        if url.endswith("spls.json"):
            return {"ok": True, "data": {"data": []}}
        if kwargs["params"]["search"].startswith('openfda.generic_name:"canonical"'):
            return {"ok": False, "error": "temporary outage"}
        return {"ok": True, "data": {"results": [{
            "openfda": {"generic_name": ["ALIAS"], "route": ["INTRAVENOUS"]},
            "effective_time": "20250101", "dosage_and_administration": ["Full dose chapter"],
            "warnings_and_precautions": ["Full warning chapter"],
        }]}}

    monkeypatch.setattr(api, "_safe_get", transport)
    result = json.loads(api.drug_label_lookup_skill("canonical", expected_route="iv"))
    assert result["retrieval_status"] == "content_available"
    attempts = [attempt for attempt in result["attempts"] if attempt["source"] == "openFDA"]
    assert [attempt["request_ok"] for attempt in attempts] == [False, True]


def test_partial_alias_outage_is_not_misreported_as_complete_no_hits(monkeypatch):
    monkeypatch.setattr(api, "_drug_name_alias_context", lambda _: {
        "canonical_drug_name": "canonical", "aliases_tried": ["canonical", "ALIAS"],
    })

    def transport(url, **kwargs):
        candidate = (kwargs["params"].get("drug_name")
                     or ("canonical" if '"canonical"' in kwargs["params"].get("search", "") else "ALIAS"))
        if candidate == "canonical":
            return {"ok": False, "error": "temporary outage"}
        if url.endswith("spls.json"):
            return {"ok": True, "data": {"data": []}}
        return {"ok": True, "data": {"results": []}}

    monkeypatch.setattr(api, "_safe_get", transport)
    result = json.loads(api.drug_label_lookup_skill("canonical"))
    assert [attempt["request_ok"] for attempt in result["attempts"]] == [False, True, False, True]
    assert result["status"] == "error" and result["retrieval_status"] == "error"
    assert result["reason"] == "label_search_incomplete"


@pytest.mark.parametrize("partial_section", [False, True])
def test_incomplete_search_is_preserved_when_best_has_metadata_or_partial_content(
        monkeypatch, partial_section):
    monkeypatch.setattr(api, "_drug_name_alias_context", lambda _: {
        "canonical_drug_name": "canonical", "aliases_tried": ["canonical", "ALIAS"],
    })

    def transport(url, **kwargs):
        if url.endswith("spls.json"):
            if kwargs["params"]["drug_name"] == "canonical":
                return {"ok": False, "error": "temporary outage"}
            return {"ok": True, "data": {"data": [{"setid": "set1", "title": "ALIAS injection"}]}}
        if url.endswith(".xml"):
            return ({"ok": True, "data": {"spl_xml": "synthetic"}} if partial_section
                    else {"ok": False, "error": "detail outage"})
        return {"ok": True, "data": {"results": []}}

    monkeypatch.setattr(api, "_safe_get", transport)
    if partial_section:
        monkeypatch.setattr(api, "_spl_sections", lambda _: (
            {"warnings_precautions": "actual warning"}, {"source_version": "20250101"}))
    result = json.loads(api.drug_label_lookup_skill("canonical"))
    assert result["reason"] == "label_search_incomplete"
    if partial_section:
        assert result["status"] == "partial" and result["retrieval_status"] == "partial_content"
        assert result["safety_sections"] == {"warnings_precautions": "actual warning"}
    else:
        assert result["status"] == "error" and result["retrieval_status"] == "error"
        assert not result["safety_sections"]


@pytest.mark.parametrize("error", [
    "https://example.test?apikey=secret",
    "https://example.test?access_token=secret",
    "Authorization: Bearer secret-token",
])
def test_label_error_sanitizes_supported_credentials(error):
    sanitized = api._sanitize_error_text(error)
    assert "secret" not in sanitized
    assert "<redacted>" in sanitized


def test_doctor_only_label_and_raw_http_never_fall_back(monkeypatch):
    monkeypatch.setattr(api.requests, "get", lambda *a, **k: pytest.fail("offline network request"))
    with evidence_context({"evidence_policy": "doctor_collection_only"}):
        assert json.loads(api.drug_label_lookup_skill("pemetrexed"))["status"] == "blocked_by_policy"
        assert api._safe_get("https://example.test")["error"] == "blocked_by_policy"


def test_registry_v2_switches_prompt_and_keeps_global_registry_immutable(monkeypatch):
    from core import sa_configs
    monkeypatch.setattr(sa_configs, "get_subagent_client_langchain", lambda: "synthetic-model")
    original = sa_configs.SA_CONFIGS["primary-oncology-specialist"]["system_prompt"]
    with evidence_context({"systemic_contract_v2": True, "evidence_policy": "doctor_collection_only"}):
        config = sa_configs.get_sa_config("primary-oncology-specialist")
    assert "先读疾病方案" in config["system_prompt"] and "middleware" in config and "backend" not in config
    assert sa_configs.SA_CONFIGS["primary-oncology-specialist"]["system_prompt"] == original


def test_final_claim_ids_from_same_source_are_not_deduplicated():
    from core.v9_orchestrator_graph import _merge_report_citations
    citations = [{"claim_id": f"e{i}", "citation": "Same source", "claim": f"distinct claim {i}",
                  "source_agent": "primary-oncology-specialist", "evidence_level": "Level 1",
                  "source_provenance": {"pdf_pages": [3]},
                  "tool_name": "fetch_evidence_passage", "tool_args_json": '{"corpus_id":"x"}'} for i in range(2)]
    result = _merge_report_citations([], citations)
    assert {c["claim_id"] for c in result} == {"e0", "e1"}
    result[0]["source_provenance"]["pdf_pages"].append(99)
    assert citations[0]["source_provenance"]["pdf_pages"] == [3]


def test_actual_deepagent_middleware_blocks_injected_shell_and_allows_structured_output():
    from deepagents import create_deep_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from pydantic import BaseModel
    from core.schema_utils import make_tool_strategy

    class ToolModel(FakeMessagesListChatModel):
        def bind_tools(self, *args, **kwargs):
            return self

    class SyntheticResult(BaseModel):
        result: str

    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "execute", "args": {"command": "not executed"}, "id": "shell1", "type": "tool_call"}]),
        AIMessage(content="", tool_calls=[{"name": "SyntheticResult", "args": {"result": "completed"}, "id": "output1", "type": "tool_call"}]),
    ])
    ctx = {"evidence_policy": "doctor_collection_only", "policy_events": []}
    agent = create_deep_agent(model=model, middleware=[make_evidence_middleware(ctx, set())],
                              response_format=make_tool_strategy(SyntheticResult))
    result = agent.invoke({"messages": [HumanMessage(content="synthetic test")]})
    blocked = [m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "shell1"]
    assert json.loads(blocked[0].content)["status"] == "blocked_by_policy"
    assert result["structured_response"].result == "completed"


def test_label_after_cutoff_is_not_positive_evidence(monkeypatch):
    daily_fixture(monkeypatch)
    with evidence_context({"evidence_policy": "standard", "knowledge_cutoff": "2024-01-01"}):
        result = json.loads(api.drug_label_lookup_skill("pemetrexed"))
    assert result["status"] == "blocked_by_policy"
    assert result["retrieval_status"] == "error" and not result["safety_sections"]
    assert result["reason"] == "label_date_outside_or_unknown_at_knowledge_cutoff"


def test_label_body_network_failure_is_not_cutoff_policy_block(monkeypatch):
    daily_fixture(monkeypatch, body_error=True)
    with evidence_context({"evidence_policy": "standard", "knowledge_cutoff": "2024-01-01"}):
        result = json.loads(api.drug_label_lookup_skill("pemetrexed"))
    assert result["status"] == "error"
    assert result["retrieval_status"] == "error"
    assert result["reason"] == "label_date_unknown_at_knowledge_cutoff"
    assert not result["safety_sections"]


def test_alias_outage_with_unknown_cutoff_date_returns_typed_error(monkeypatch):
    monkeypatch.setattr(api, "_drug_name_alias_context", lambda _: {
        "canonical_drug_name": "canonical", "aliases_tried": ["canonical", "ALIAS"],
    })

    def transport(url, **kwargs):
        if url.endswith("spls.json"):
            if kwargs["params"]["drug_name"] == "canonical":
                return {"ok": False, "error": "metadata outage"}
            return {"ok": True, "data": {"data": [{"setid": "set1", "title": "ALIAS oral"}]}}
        if url.endswith(".xml"):
            return {"ok": False, "error": "body outage"}
        return {"ok": True, "data": {"results": []}}

    monkeypatch.setattr(api, "_safe_get", transport)
    with evidence_context({"evidence_policy": "standard", "knowledge_cutoff": "2026-10-20"}):
        result = json.loads(api.drug_label_lookup_skill("canonical"))
    assert result["status"] == "error"
    assert result["retrieval_status"] == "error"
    assert result["reason"] == "label_date_unknown_at_knowledge_cutoff"
    assert result["safety_sections"] == {}


def test_direct_legacy_schema_cannot_silently_consume_v2():
    from core.v9_orchestrator_graph import MDTFinalReport, read_final_report
    from schemas.v6_expert_schemas import PrimaryOncologyOutput
    with pytest.raises(ValidationError, match="unsupported_contract_version"):
        PrimaryOncologyOutput.model_validate(primary())
    with pytest.raises(ValidationError, match="unsupported_contract_version"):
        MDTFinalReport.model_validate({"payload_version": "2.0.0"})
    with pytest.raises(ValueError, match="unsupported_contract_version"):
        read_final_report({"payload_version": "9.0.0"})


def test_manifest_alias_pins_immutable_copy(tmp_path):
    manifest, _, _ = pinned_manifest(tmp_path)
    raw = manifest.read_bytes()
    snapshot = manifest.with_name(f"{manifest.stem}.{hashlib.sha256(raw).hexdigest()[:12]}{manifest.suffix}")
    snapshot.write_bytes(raw)
    ctx = validate_context({"evidence_policy": "doctor_collection_only", "manifest_paths": [str(manifest)]})
    assert ctx["manifest_paths"] == [str(snapshot)]
    manifest.write_text("changed active alias")
    with evidence_context(ctx):
        assert json.loads(list_evidence_corpora())["corpora_searched"] == ["page1"]


def test_sourced_historical_dose_stays_historical_and_current_identity_unknown():
    b = bundle()
    b["current_regimen"]["components"] = [{"drug_name": "synthetic", "status": "unknown", "fact_ref": "record:latest_single_drug"}]
    b["treatment_history"] = [{"episode_id": "old", "line_certainty": "ambiguous", "components": [
        {"drug_name": "synthetic", "status": "historical", "dose_value": 10, "dose_unit": "mg",
         "dose_basis": "patient_record", "fact_ref": "record:past_dose"}], "response_by_compartment": "未确定"}]
    model = SystemicAssessmentV1.model_validate(b)
    assert model.current_regimen.components[0].status == "unknown"
    assert model.current_regimen.components[0].dose_value is None
    assert model.treatment_history[0].components[0].dose_value == 10


def test_episode_dates_require_explicit_provenance_and_unknown_stop_stays_null():
    b = bundle()
    b["treatment_history"] = [{"episode_id": "old", "line_certainty": "ambiguous", "components": [],
                               "response_by_compartment": "后续方案开始时未知上一方案确切停药日"}]
    episode = SystemicAssessmentV1.model_validate(b).treatment_history[0]
    assert episode.end_date is None and episode.end_date_basis == "unknown"
    b["treatment_history"][0]["end_date"] = "2025-06-17"
    with pytest.raises(ValueError, match="basis and fact reference"):
        SystemicAssessmentV1.model_validate(b)
    b["treatment_history"][0].update(end_date_basis="observed", end_date_fact_ref="record:unsupported_example")
    assert SystemicAssessmentV1.model_validate(b).treatment_history[0].end_date_basis == "observed"


def test_last_recorded_administration_is_not_labeled_confirmed_stop():
    b = bundle()
    b["treatment_history"] = [{
        "episode_id": "pc", "line_certainty": "exact", "components": [],
        "response_by_compartment": "颅内PR；颅外SD。",
        "end_date": "2025-01-21", "end_date_basis": "last_recorded_administration",
        "end_date_fact_ref": "last_recorded_administration: 现病史：2024-10-23、2024-11-26、2024-12-20、2025-01-21接受4周期PC方案化疗",
        "end_date_is_confirmed_permanent_stop": False,
    }]
    episode = SystemicAssessmentV1.model_validate(b).treatment_history[0]
    assert episode.end_date_basis == "last_recorded_administration"
    rendered = "\n".join(_render_systemic_contract({"systemic_assessment": b}))
    assert "后者为末次记录给药，非确证永久停药" in rendered
    b["treatment_history"][0]["end_date_basis"] = "observed"
    with pytest.raises(ValueError, match="last_recorded_administration"):
        SystemicAssessmentV1.model_validate(b)
    b["treatment_history"][0].update(end_date_basis="last_recorded_administration", end_date_fact_ref="record:4周期给药")
    with pytest.raises(ValueError, match="explicit provenance marker"):
        SystemicAssessmentV1.model_validate(b)
    b["treatment_history"][0].update(start_date="2024-10-23", start_date_basis="last_recorded_administration",
                                    start_date_fact_ref="last_recorded_administration: first cycle")
    with pytest.raises(ValueError, match="start_date_basis"):
        SystemicAssessmentV1.model_validate(b)


def test_case20_chinese_last_dose_distinction_does_not_require_english_marker():
    """Observed SA wording was clinically explicit but rejected six times."""
    b = bundle()
    b["treatment_history"] = [{
        "episode_id": "pc", "line_certainty": "exact", "components": [],
        "response_by_compartment": "各区室疗效未知。",
        "end_date": "2025-11-17", "end_date_basis": "last_recorded_administration",
        "end_date_fact_ref": "last_recorded_administration: 现病史：行4周期PC方案化疗",
        "end_date_is_confirmed_permanent_stop": False,
    }]
    assert SystemicAssessmentV1.model_validate(b).treatment_history[0].end_date_basis == "last_recorded_administration"


@pytest.mark.parametrize("response", [
    "颅内：本线疗效未知；颅外：状态未知。末次给药为记录锚点，不等同已确证的永久停药日期。",
    "关于end_date=2023-04-16：该日仅为最后一次有记录的给药（last recorded administration），不是确认的永久停药（not a confirmed permanent stop）。",
    "CNS response unknown; extracranial response unknown. Last-recorded administration is not a confirmed permanent stop.",
])
def test_last_dose_structured_semantics_do_not_depend_on_response_wording(response):
    episode = TreatmentEpisode.model_validate({
        "episode_id": "pc", "line_certainty": "exact", "components": [],
        "response_by_compartment": response,
        "change_reason": "保留末次给药锚点，并非确认永久停药；既往毒性另列。",
        "end_date": "2025-11-17", "end_date_basis": "last_recorded_administration",
        "end_date_fact_ref": "last_recorded_administration: synthetic record quote",
        "end_date_is_confirmed_permanent_stop": False,
    })
    assert episode.end_date_is_confirmed_permanent_stop is False
    assert episode.response_by_compartment == response


@pytest.mark.parametrize("confirmed", [None, True])
def test_last_dose_schema_requires_explicit_non_permanent_stop_semantics(confirmed):
    with pytest.raises(ValueError, match="end_date_is_confirmed_permanent_stop=false"):
        TreatmentEpisode.model_validate({
            "episode_id": "pc", "line_certainty": "exact", "components": [],
            "response_by_compartment": "末次记录给药。",
            "end_date": "2025-11-17", "end_date_basis": "last_recorded_administration",
            "end_date_fact_ref": "last_recorded_administration: record quote",
            "end_date_is_confirmed_permanent_stop": confirmed,
        })


def test_renderer_projects_structured_stop_status_without_rewriting_narrative():
    b = bundle()
    b["treatment_history"] = [{
        "episode_id": "last-recorded", "line_certainty": "exact", "components": [],
        "response_by_compartment": "颅内PR；末次给药不是确证永久停药。",
        "change_reason": "保留末次给药锚点，并非确认永久停药。",
        "end_date": "2025-11-17", "end_date_basis": "last_recorded_administration",
        "end_date_fact_ref": "last_recorded_administration: record quote",
        "end_date_is_confirmed_permanent_stop": False,
    }, {
        "episode_id": "observed-stop", "line_certainty": "exact", "components": [],
        "response_by_compartment": "颅内PR；颅外SD。",
        "change_reason": "病历明确记录永久停药。",
        "end_date": "2025-11-17", "end_date_basis": "observed",
        "end_date_fact_ref": "record: permanent discontinuation",
        "end_date_is_confirmed_permanent_stop": True,
    }, {
        "episode_id": "observed-none", "line_certainty": "exact", "components": [],
        "response_by_compartment": "CNS response unknown.",
        "change_reason": "计划疗程结束。",
        "end_date": "2025-11-17", "end_date_basis": "observed",
        "end_date_fact_ref": "record: planned course complete",
        "end_date_is_confirmed_permanent_stop": None,
    }]
    SystemicAssessmentV1.model_validate(b)
    before = deepcopy(b)
    rendered = "\n".join(_render_systemic_contract({"systemic_assessment": b}))
    assert "后者为末次记录给药，非确证永久停药" in rendered
    assert "后者为已确证永久停药日期" in rendered
    assert "颅内PR；末次给药不是确证永久停药。" in rendered
    assert "保留末次给药锚点，并非确认永久停药。" in rendered
    neutral = next(line for line in rendered.splitlines() if "observed-none" in line)
    assert "确证" not in neutral
    assert b == before


def test_confirmed_permanent_stop_requires_observed_end_date_basis():
    payload = {
        "episode_id": "pc", "line_certainty": "exact", "components": [],
        "response_by_compartment": "颅内PR；颅外SD。",
        "change_reason": "病历明确记录永久停药日期。",
        "end_date": "2025-11-17", "end_date_basis": "observed",
        "end_date_fact_ref": "record: permanent discontinuation on 2025-11-17",
        "end_date_is_confirmed_permanent_stop": True,
    }
    assert TreatmentEpisode.model_validate(payload).end_date_is_confirmed_permanent_stop is True
    payload["end_date_is_confirmed_permanent_stop"] = False
    with pytest.raises(ValueError, match="false is only valid for last_recorded_administration"):
        TreatmentEpisode.model_validate(payload)
    payload["end_date_is_confirmed_permanent_stop"] = True
    payload["end_date_basis"] = "inferred"
    with pytest.raises(ValueError, match="confirmed permanent stop requires an observed"):
        TreatmentEpisode.model_validate(payload)


def test_nested_spl_sections_preserve_child_headings_and_footnotes():
    xml = '''<document xmlns="urn:hl7-org:v3"><effectiveTime value="20260921"/>
    <component><section><title>2 DOSAGE AND ADMINISTRATION</title>
      <component><section><title>2.1 Preparation</title><text><paragraph>Preparation detail</paragraph></text></section></component>
      <component><section><title>2.2 Adjustment</title><text><table><tr><th>Parameter</th><td>Adjustment detail</td></tr></table><paragraph>Footnote retained</paragraph></text></section></component>
    </section></component>
    <component><section><title>5 WARNINGS AND PRECAUTIONS</title>
      <component><section><title>5.1 Serious toxicity</title><text><paragraph>Warning detail</paragraph></text></section></component>
    </section></component></document>'''
    sections, _ = api._spl_sections({"spl_xml": xml})
    assert "Preparation detail" in sections["dosage_administration"]
    assert "2.2 Adjustment" in sections["dosage_administration"]
    assert "Footnote retained" in sections["dosage_administration"]
    assert "5.1 Serious toxicity" in sections["warnings_precautions"]
    assert "Warning detail" in sections["warnings_precautions"]


def test_spl_headings_without_body_are_not_content():
    xml = '''<document xmlns="urn:hl7-org:v3"><component><section><title>5 WARNINGS AND PRECAUTIONS</title>
    <component><section><title>5.1 Child heading only</title></section></component>
    </section></component></document>'''
    sections, _ = api._spl_sections({"spl_xml": xml})
    assert not sections


def test_fda_warnings_and_cautions_is_a_real_warning_body(monkeypatch):
    item = {"openfda": {"generic_name": ["pemetrexed"], "route": ["INTRAVENOUS"]},
            "effective_time": "20260921", "dosage_and_administration": ["Dose body"],
            "dosage_and_administration_table": ["<table><tr><th>Header</th><td>Separate FDA dose table</td></tr></table>"],
            "warnings_and_cautions": ["Warning body in the FDA field returned live"]}
    def get(url, **kwargs):
        return {"ok": True, "data": {"data": []}} if "dailymed" in url else {"ok": True, "data": {"results": [item]}}
    monkeypatch.setattr(api, "_safe_get", get)
    result = json.loads(api.drug_label_lookup_skill("pemetrexed", expected_route="iv"))
    assert result["retrieval_status"] == "content_available"
    assert "Warning body" in result["safety_sections"]["warnings_precautions"]
    assert "Separate FDA dose table" in result["safety_sections"]["dosage_administration"]
    assert result["source_provenance"]["source_sha256"] == result["content_hash"]


def test_standard_primary_agent_uses_aci_instead_of_generic_filesystem(monkeypatch):
    from core import sa_configs
    from deepagents import create_deep_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    class ToolModel(FakeMessagesListChatModel):
        def bind_tools(self, *args, **kwargs):
            return self

    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"file_path": "/guideline.md"}, "id": "file1", "type": "tool_call"}]),
        AIMessage(content="", tool_calls=[{"name": "PrimaryOncologyOutputV2", "args": primary(), "id": "output1", "type": "tool_call"}]),
    ])
    monkeypatch.setattr(sa_configs, "get_subagent_client_langchain", lambda: model)
    with evidence_context({"systemic_contract_v2": True, "evidence_policy": "standard", "policy_events": []}):
        config = sa_configs.get_sa_config("primary-oncology-specialist", resolve_model=True)
    config.pop("debug", None)
    config.pop("description", None)
    result = create_deep_agent(**config).invoke({"messages": [HumanMessage(content="synthetic ACI test")]})
    row = next(m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "file1")
    assert json.loads(row.content)["status"] == "blocked_by_policy"
    assert result["structured_response"].payload_version == "2.0.0"


def test_pinned_label_saved_receipt_accepts_identity_and_rejects_hash_drift():
    provenance = {"document_id": "dailymed_spl:set1", "source_sha256": "source_hash", "block_id": None}
    result = {"result_version": "2.0.0", "status": "success", "retrieval_status": "content_available",
              "safety_sections": {"dosage_administration": "body", "warnings_precautions": "body"},
              "source_provenance": provenance}
    ctx, receipts, cite = saved_receipt_case(
        "drug_label_lookup_skill", {"drug_name": "synthetic"}, result,
        citation="DailyMed", source_provenance=dict(provenance), evidence_level="Drug label",
    )
    with evidence_context(ctx):
        updated, verified, failed, _ = verifier.verify_citations([deepcopy(cite)], evidence_receipts=receipts)
        assert verified == 1 and failed == 0 and updated[0]["verified"]
        cite["source_provenance"]["source_sha256"] = "old_hash"
        assert verifier.verify_citations([cite], evidence_receipts=receipts)[2] == 1


def test_deepagent_can_read_approved_tool_offload_without_host_filesystem_access():
    from deepagents import create_deep_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langchain_core.tools import tool
    from pydantic import BaseModel
    from core.schema_utils import make_tool_strategy

    @tool
    def approved_evidence_tool() -> str:
        """Return a large synthetic approved evidence response."""
        return "APPROVED_RESULT_START\n" + "source line\n" * 9000

    class ToolModel(FakeMessagesListChatModel):
        def bind_tools(self, *args, **kwargs):
            return self

    class Result(BaseModel):
        result: str

    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "approved_evidence_tool", "args": {}, "id": "approved1", "type": "tool_call"}]),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"file_path": "/large_tool_results/approved1", "offset": 0, "limit": 10}, "id": "read1", "type": "tool_call"}]),
        AIMessage(content="", tool_calls=[{"name": "Result", "args": {"result": "done"}, "id": "out1", "type": "tool_call"}]),
    ])
    agent = create_deep_agent(model=model, tools=[approved_evidence_tool],
        middleware=[make_evidence_middleware({"evidence_policy": "doctor_collection_only"}, {"approved_evidence_tool"})],
        response_format=make_tool_strategy(Result))
    r = agent.invoke({"messages": [HumanMessage(content="synthetic offload test")]})
    msg = next(m for m in r["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "read1")
    assert "APPROVED_RESULT_START" in msg.content
    assert "blocked_by_policy" not in msg.content
    assert r["structured_response"].result == "done"


@pytest.mark.parametrize("path", ["/large_tool_results/not_created", "/large_tool_results/../../.env", "/.env"])
def test_virtual_read_allowance_does_not_accept_missing_or_host_paths(path):
    middleware = make_evidence_middleware({"evidence_policy": "standard"}, set())
    request = SimpleNamespace(tool_call={"name": "read_file", "id": "1", "args": {"file_path": path}},
                              state={"files": {"/large_tool_results/approved": {"content": ["body"]}}})
    result = middleware.wrap_tool_call(request, lambda _: pytest.fail("Unapproved read executed"))
    assert json.loads(result.content)["status"] == "blocked_by_policy"


def test_saved_receipt_is_reused_for_multiple_bound_claims_without_execution():
    ctx, receipts, template = saved_receipt_case(
        "fetch_evidence_passage", {"corpus_id": "doc", "start_line": 1, "end_line": 10},
        {"status": "success", "hits": [{"text": "source passage", "provenance": {}}]},
        citation="Guideline",
    )
    citations = [{**deepcopy(template), "claim_id": f"c{i}", "claim": f"claim {i}"} for i in range(3)]
    with evidence_context(ctx):
        updated, n_verified, _, _ = verifier.verify_citations(citations, evidence_receipts=receipts)
    assert n_verified == 3 and all(c["verified"] for c in updated)
    assert len({c["evidence_receipt_id"] for c in updated}) == 1
