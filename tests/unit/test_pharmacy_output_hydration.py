from copy import deepcopy
import json

import pytest

from core.evidence_policy import evidence_context, validate_context
from core.evidence_receipts import ReceiptStore, fetch_evidence_receipt
from core.pharmacy_output_hydration import hydrate_pharmacy_output
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
    PHARMACY_AGENT,
    validate_review,
)
from skills_sa.oncology_pharmacy_sa.tests.fixtures import pharmacy_output
from tests.unit.test_pharmacy_execution_ledger import _read_windows


SCOPE = "r13/oncology-pharmacy-specialist"


def _option(option_id, components, action="contingent", non_drug=False):
    return {
        "option_id": option_id,
        "action": action,
        "title": option_id + " synthetic option",
        "components": [{
            "drug_name": name,
            **({"component_kind": "non_drug_placeholder"} if non_drug else {}),
            "route": route,
            "status": "held" if action == "hold" else "current",
        } for name, route in components],
    }


def _platinum_options():
    return [
        _option("opt_A", [("osimertinib", "oral")]),
        _option("opt_B", [
            ("pembrolizumab", "IV"),
            ("pemetrexed", "IV"),
            ("carboplatin or cisplatin", "IV"),
        ]),
        _option("opt_C", [("pemetrexed", "IV"), ("carboplatin or cisplatin", "IV")]),
        _option("opt_D", [], action="hold"),
    ]


def _draft_output(options):
    upstream = [{
        "agent": "primary-oncology-specialist",
        "output_id": "r13/primary/0",
        "source_revision": 0,
        "status": "success",
        "extraction_method": "structured_response",
        "output": {"systemic_assessment": {"systemic_options": deepcopy(options)}},
    }]
    output = pharmacy_output(upstream)
    assessment = output["pharmacy_assessment"]
    assessment["evidence_support_matrix"] = [{
        "clinical_question": "synthetic question " + option["option_id"],
        "option_ids": [option["option_id"]],
        "component_names": ["model-written-wrong-component"],
        "evidence_ids": [],
        "support": "uncertain",
        "patient_applicability": "unchanged clinical text",
        "limitations_and_next_step": "unchanged limitation",
    } for option in options]
    assessment["evidence_obligations"] = [{
        "obligation_id": "ob_osimertinib",
        "option_ids": ["opt_A"],
        "drug_or_regimen": "osimertinib",
        "purpose": "implementation",
        "status": "not_applicable",
        "canonical_drug": "wrong drug",
        "expected_route": "intrathecal",
        "jurisdiction": "US (DailyMed model prose)",
        "regimen_components": ["wrong component"],
        "required_sections": ["special_populations"],
        "receipt_ids": ["er_forged"],
        "explanation": "preserve osimertinib explanation",
    }, {
        "obligation_id": "ob_platinum",
        "option_ids": ["opt_B"],
        "drug_or_regimen": "卡铂或顺铂（含铂骨架，择一）",
        "purpose": "implementation",
        "status": "fulfilled",
        "receipt_ids": [],
        "explanation": "preserve platinum explanation",
    }, {
        "obligation_id": "ob_interaction",
        "option_ids": ["opt_A", "opt_B"],
        "drug_or_regimen": "osimertinib + dexamethasone",
        "purpose": "interaction",
        "status": "fulfilled",
        "receipt_ids": [],
        "explanation": "preserve interaction explanation",
    }, {
        "obligation_id": "ob_pembrolizumab",
        "option_ids": ["opt_D"],
        "drug_or_regimen": "pembrolizumab",
        "purpose": "safety",
        "status": "fulfilled",
        "receipt_ids": [],
        "explanation": "preserve pembrolizumab explanation",
    }, {
        "obligation_id": "ob_hold",
        "option_ids": ["opt_C"],
        "drug_or_regimen": "non_drug_hold_monitoring",
        "purpose": "monitoring",
        "status": "not_applicable",
        "receipt_ids": ["er_forged"],
        "explanation": "preserve generic monitoring explanation",
    }]
    return output, upstream


@pytest.fixture
def r13_hydration():
    options = [
        _option("opt_A", [("奥希替尼 (osimertinib)（目标组件）", "oral")]),
        _option("opt_B", [
            ("卡铂 (carboplatin)（含铂骨架）", "IV"),
            ("cisplatin", "intravenous"),
            ("dexamethasone（预处理）", "IV"),
        ]),
        _option("opt_C", [("暂缓系统治疗（opt_C）", None)], action="hold", non_drug=True),
        _option("opt_D", [("帕博利珠单抗 (pembrolizumab)（条件性组件）", "IV")]),
    ]
    output, upstream = _draft_output(options)
    context = validate_context({
        "pharmacy_review_v1": True,
        "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "r13",
        "knowledge_cutoff": "2026-06-01",
    })
    store = ReceiptStore(context, SCOPE)
    context["_receipt_store"] = store
    osimertinib = store.record("pharmacy_label_lookup", {
        "drug_name": "osimertinib",
        "expected_route": "oral",
        "required_sections": "dosage_administration,warnings_precautions",
    }, {
        "status": "success",
        "retrieval_status": "content_available",
        "identity": {
            "canonical_name": "osimertinib",
            "active_ingredients": ["OSIMERTINIB"],
            "route": "oral",
            "jurisdiction": "US",
            "source_version": "DailyMed-2026-01",
        },
        "safety_sections": {
            "dosage_administration": "osimertinib actual dosage window",
            "warnings_precautions": "unread warnings must not be derived as read",
        },
    })
    _read_windows(store, context, osimertinib, "dosage_administration", 12000, 1)
    for drug_name, active in (("carboplatin", "CARBOPLATIN"), ("cisplatin", "CISPLATIN")):
        store.record("pharmacy_label_lookup", {
            "drug_name": drug_name,
            "expected_route": "intravenous",
            "required_sections": "dosage_administration",
        }, {
            "status": "blocked_by_policy",
            "retrieval_status": "error",
            "reason": "label_date_outside_or_unknown_at_knowledge_cutoff",
            "identity": {
                "canonical_name": drug_name,
                "active_ingredients": [active],
                "route": "intravenous",
            },
            "safety_sections": {},
        })
    store.record("drug_interaction_skill", {
        "drug_a": "osimertinib",
        "drug_b": "dexamethasone",
    }, {"status": "error", "interaction_status": "unknown", "reason": "TimeoutError"})
    pembrolizumab = store.record("pharmacy_label_lookup", {
        "drug_name": "pembrolizumab",
        "expected_route": "intravenous",
        "required_sections": "warnings_precautions",
    }, {
        "status": "success",
        "retrieval_status": "content_available",
        "identity": {
            "canonical_name": "pembrolizumab",
            "active_ingredients": ["PEMBROLIZUMAB"],
            "route": "intravenous",
            "jurisdiction": "US",
        },
        "safety_sections": {
            "warnings_precautions": "P" * 40,
        },
    })
    _read_windows(store, context, pembrolizumab, "warnings_precautions", 10, 1)
    store.record("normalize_drug_name_skill", {"drug_name": "奥希替尼"}, {
        "status": "success",
        "normalization_status": "matched_alias",
        "canonical_drug_name": "osimertinib",
    })
    return output, upstream, options, store, context


def _hydrate(fixture, context=None):
    output, upstream, options, store, default_context = fixture
    return hydrate_pharmacy_output(
        output,
        upstream_outputs=upstream,
        source_options=options,
        receipts=store.rows(),
        context=context or default_context,
        pharmacy_scope=SCOPE,
    )


def _obligation(output, obligation_id):
    return next(row for row in output["pharmacy_assessment"]["evidence_obligations"]
                if row["obligation_id"] == obligation_id)


def _generic_monitoring_draft(components=None):
    options = [_option("opt_hold", components or [], action="hold", non_drug=True)]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_monitoring",
        "option_ids": ["opt_hold"],
        "drug_or_regimen": "non_drug_hold_monitoring",
        "purpose": "monitoring",
        "explanation": "only actual complete evidence reads can fulfil this task",
    }]
    return output, upstream, options


def _read_raw_windows(store, context, parent, max_chars, count):
    offset = 0
    results = []
    with evidence_context(context):
        for _ in range(count):
            result = json.loads(fetch_evidence_receipt(
                receipt_handle(parent), offset=offset, max_chars=max_chars))
            assert result["status"] == "success"
            results.append(result)
            offset = result["continuation_offset"]
    return results


def test_r13_status_receipts_identity_and_read_sections_are_mechanical(r13_hydration):
    output, upstream, _, store, context = r13_hydration
    hydrated = _hydrate(r13_hydration)
    from schemas.v6_expert_schemas import OncologyPharmacyOutput
    OncologyPharmacyOutput.model_validate(hydrated)

    osimertinib = _obligation(hydrated, "ob_osimertinib")
    assert osimertinib["jurisdiction"] == "US"
    assert osimertinib["status"] == "partial_content"
    assert osimertinib["required_sections"] == ["dosage_administration"]
    assert osimertinib["canonical_drug"] == "osimertinib"
    assert osimertinib["regimen_components"] == ["奥希替尼 (osimertinib)（目标组件）"]
    assert len(osimertinib["receipt_ids"]) == 2
    assert all(value.startswith("E") and len(value) == 17
               for value in osimertinib["receipt_ids"])

    platinum = _obligation(hydrated, "ob_platinum")
    assert platinum["status"] == "blocked_by_policy"
    assert len(platinum["receipt_ids"]) == 2
    assert platinum["regimen_components"] == [
        "卡铂 (carboplatin)（含铂骨架）", "cisplatin"]
    assert platinum["canonical_drug"] is None
    assert platinum["expected_route"] == "intravenous"

    interaction = _obligation(hydrated, "ob_interaction")
    assert interaction["status"] in {"attempted_failed", "partial_content"}
    assert interaction["receipt_ids"]
    assert interaction["regimen_components"] == [
        "奥希替尼 (osimertinib)（目标组件）", "dexamethasone（预处理）"]
    assert interaction["expected_route"] is None

    pembrolizumab = _obligation(hydrated, "ob_pembrolizumab")
    assert pembrolizumab["status"] == "partial_content"
    assert pembrolizumab["required_sections"] == ["warnings_precautions"]
    assert len(pembrolizumab["receipt_ids"]) == 2
    assert _obligation(hydrated, "ob_hold")["status"] == "not_attempted"
    assert _obligation(hydrated, "ob_hold")["regimen_components"] == []

    pharmacy_record = {
        "agent": PHARMACY_AGENT,
        "output_id": SCOPE + "/0",
        "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success",
        "extraction_method": "structured_response",
        "output": hydrated,
    }
    findings = validate_review("", [*upstream, pharmacy_record], store.rows(), context)["findings"]
    reviewed_locations = {row["location"] for row in findings}
    for obligation_id in ("ob_osimertinib", "ob_platinum", "ob_interaction", "ob_pembrolizumab"):
        assert "evidence_obligations." + obligation_id not in reviewed_locations


def test_matrix_exactly_copies_combination_and_hold_components(r13_hydration):
    hydrated = _hydrate(r13_hydration)
    matrix = {row["option_ids"][0]: row
              for row in hydrated["pharmacy_assessment"]["evidence_support_matrix"]}
    assert matrix["opt_B"]["component_names"] == [
        "卡铂 (carboplatin)（含铂骨架）",
        "cisplatin",
        "dexamethasone（预处理）",
    ]
    assert matrix["opt_C"]["component_names"] == ["暂缓系统治疗（opt_C）"]
    assert matrix["opt_B"]["patient_applicability"] == "unchanged clinical text"


@pytest.mark.parametrize("omitted_option_ids", [
    ("opt_A", "opt_B", "opt_C", "opt_D"),
    ("opt_B",),
])
def test_full_output_recovery_rejects_incomplete_matrix_before_review(
        r13_hydration, omitted_option_ids):
    output, _, _, _, _ = r13_hydration
    output["pharmacy_assessment"]["evidence_support_matrix"] = [
        row for row in output["pharmacy_assessment"]["evidence_support_matrix"]
        if not set(row["option_ids"]) & set(omitted_option_ids)
    ]
    with pytest.raises(ValueError) as caught:
        _hydrate(r13_hydration)
    assert str(caught.value) == (
        "evidence_support_matrix_missing_options:" + ",".join(omitted_option_ids))


def test_matrix_coverage_uses_the_validated_table_for_one_shot_sources(r13_hydration):
    output, upstream, options, store, context = r13_hydration
    output["pharmacy_assessment"]["evidence_support_matrix"] = []
    with pytest.raises(ValueError, match="evidence_support_matrix_missing_options:opt_A"):
        hydrate_pharmacy_output(
            output, upstream_outputs=upstream,
            source_options=(option for option in options),
            receipts=store.rows(), context=context, pharmacy_scope=SCOPE)


def test_unknown_option_unselected_drug_and_incomplete_combination_fail_closed(r13_hydration):
    output, _, _, _, _ = r13_hydration
    baseline = deepcopy(output)
    output["pharmacy_assessment"]["evidence_support_matrix"][0]["option_ids"] = ["unknown"]
    with pytest.raises(ValueError, match="unknown_source_option"):
        _hydrate(r13_hydration)

    output.clear()
    output.update(deepcopy(baseline))
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "wrong_selection",
        "option_ids": ["opt_A"],
        "drug_or_regimen": "cisplatin",
        "purpose": "implementation",
        "explanation": "must fail closed",
    }]
    with pytest.raises(ValueError, match="unselected_option"):
        _hydrate(r13_hydration)

    output.clear()
    output.update(deepcopy(baseline))
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "incomplete_combination",
        "option_ids": ["opt_A"],
        "drug_or_regimen": "osimertinib + cisplatin",
        "purpose": "interaction",
        "explanation": "must not borrow cisplatin from opt_B",
    }]
    with pytest.raises(ValueError, match="unselected_option"):
        _hydrate(r13_hydration)


@pytest.mark.parametrize("separator", ["/", " ± ", " ＋ "])
def test_explicit_combination_cannot_drop_unselected_components(r13_hydration, separator):
    output, _, _, _, _ = r13_hydration
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "cross_option_combination",
        "option_ids": ["opt_A"],
        "drug_or_regimen": "osimertinib" + separator + "cisplatin",
        "purpose": "implementation",
        "explanation": "every explicitly identified component must remain in scope",
    }]
    with pytest.raises(ValueError, match="unselected_option"):
        _hydrate(r13_hydration)


@pytest.mark.parametrize("option_id", ["opt_B", "opt_C"])
def test_ob_05_platinum_class_uses_concrete_selected_components(r13_hydration, option_id):
    _, _, _, store, context = r13_hydration
    options = _platinum_options()
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_05",
        "option_ids": [option_id],
        "drug_or_regimen": "pemetrexed + platinum",
        "purpose": "implementation",
        "explanation": "platinum is concretized by the selected option",
    }]
    hydrated = hydrate_pharmacy_output(
        output,
        upstream_outputs=upstream,
        source_options=options,
        receipts=store.rows(),
        context=context,
        pharmacy_scope=SCOPE,
    )
    obligation = _obligation(hydrated, "ob_05")
    assert obligation["regimen_components"] == ["pemetrexed", "carboplatin or cisplatin"]
    assert obligation["canonical_drug"] is None
    assert obligation["expected_route"] == "intravenous"


def test_ob_09_pembrolizumab_cannot_borrow_pemetrexed_platinum_option(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = _platinum_options()
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_09",
        "option_ids": ["opt_C"],
        "drug_or_regimen": "pembrolizumab + pemetrexed + platinum",
        "purpose": "safety",
        "explanation": "pembrolizumab belongs only to opt_B",
    }]
    with pytest.raises(
            ValueError,
            match="obligation_component_belongs_to_unselected_option:ob_09"):
        hydrate_pharmacy_output(
            output,
            upstream_outputs=upstream,
            source_options=options,
            receipts=store.rows(),
            context=context,
            pharmacy_scope=SCOPE,
        )
    assert output["pharmacy_assessment"]["evidence_obligations"][0]["option_ids"] == ["opt_C"]


def test_slash_names_keep_each_exact_source_component(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_slash", [("carboplatin", "IV"), ("cisplatin", "IV")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_slash",
        "option_ids": ["opt_slash"],
        "drug_or_regimen": "carboplatin/cisplatin",
        "purpose": "implementation",
        "explanation": "slash identity remains explicit",
    }]
    hydrated = hydrate_pharmacy_output(
        output,
        upstream_outputs=upstream,
        source_options=options,
        receipts=store.rows(),
        context=context,
        pharmacy_scope=SCOPE,
    )
    obligation = _obligation(hydrated, "ob_slash")
    assert obligation["regimen_components"] == ["carboplatin", "cisplatin"]
    assert obligation["status"] == "blocked_by_policy"
    assert obligation["expected_route"] == "intravenous"


def test_multiple_jurisdictions_fail_closed(r13_hydration):
    _, _, _, store, _ = r13_hydration
    store.record("pharmacy_label_lookup", {
        "drug_name": "osimertinib",
        "expected_route": "oral",
        "jurisdiction": "EU",
        "required_sections": "dosage_administration",
    }, {
        "status": "error",
        "identity": {
            "canonical_name": "osimertinib",
            "active_ingredients": ["OSIMERTINIB"],
            "route": "oral",
            "jurisdiction": "EU",
        },
    })
    with pytest.raises(ValueError, match="conflicting_label_jurisdictions"):
        _hydrate(r13_hydration)


def test_supportive_option_cannot_use_non_drug_hold_sentinel(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_supportive", [("支持治疗（按需）", None)], action="supportive")]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_supportive",
        "option_ids": ["opt_supportive"],
        "drug_or_regimen": "non_drug_hold_monitoring",
        "purpose": "monitoring",
        "explanation": "a future hypothetical medication is not a hold-monitoring task",
    }]
    with pytest.raises(
            ValueError,
            match="non_drug_hold_monitoring_requires_hold_options:ob_supportive"):
        hydrate_pharmacy_output(
            output, upstream_outputs=upstream, source_options=options,
            receipts=store.rows(), context=context, pharmacy_scope=SCOPE)


@pytest.mark.parametrize("component", [
    {"drug_name": "osimertinib", "route": None, "status": "held"},
    {"drug_name": "osimertinib", "component_kind": "non_drug_placeholder",
     "route": None, "status": "held"},
    {"drug_name": "repotrectinib", "route": None, "status": "held"},
    {"drug_name": "unregistered_investigational_drug", "route": "IV", "status": "held"},
    {"drug_name": "unregistered_investigational_drug", "route": None, "status": "held",
     "dose_value": 100},
])
def test_hold_with_actual_drug_attributes_cannot_use_non_drug_sentinel(
        r13_hydration, component):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_hold", [], action="hold")]
    options[0]["components"] = [component]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_disguised_drug",
        "option_ids": ["opt_hold"],
        "drug_or_regimen": "non_drug_hold_monitoring",
        "purpose": "monitoring",
        "explanation": "a real or administration-specific drug needs drug identity review",
    }]
    with pytest.raises(
            ValueError,
            match="non_drug_hold_monitoring_requires_hold_options:ob_disguised_drug"):
        hydrate_pharmacy_output(
            output, upstream_outputs=upstream, source_options=options,
            receipts=store.rows(), context=context, pharmacy_scope=SCOPE)


def test_structural_error_reports_other_unattempted_obligations_in_same_submission(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [
        _option("opt_bad", [("osimertinib", "oral")]),
        _option("opt_pending", [("pemetrexed", "IV")]),
    ]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_bad",
        "option_ids": ["opt_bad"],
        "drug_or_regimen": "cisplatin",
        "purpose": "implementation",
        "explanation": "structural mismatch",
    }, {
        "obligation_id": "ob_pending",
        "option_ids": ["opt_pending"],
        "drug_or_regimen": "pemetrexed",
        "purpose": "safety",
        "explanation": "already declared but not executed",
    }]
    with pytest.raises(ValueError) as caught:
        hydrate_pharmacy_output(
            output, upstream_outputs=upstream, source_options=options,
            receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    message = str(caught.value)
    assert "obligation_has_no_selected_source_component:ob_bad" in message
    assert "obligation_not_attempted:ob_pending" in message


def test_complete_schema_failure_is_not_silently_accepted(r13_hydration):
    output, _, _, _, _ = r13_hydration
    output["pharmacy_assessment"]["fact_checks"] = []
    with pytest.raises(ValueError, match="pharmacy_output_schema_validation_failed"):
        _hydrate(r13_hydration)


@pytest.mark.parametrize("error_type", [KeyError, TypeError, ValueError])
def test_contract_evaluation_errors_are_not_silently_accepted(r13_hydration, monkeypatch, error_type):
    import skills_sa.oncology_pharmacy_sa.scripts.review_contract as contract

    def broken_validate_review(*args, **kwargs):
        raise error_type("synthetic contract evaluation failure")

    monkeypatch.setattr(contract, "validate_review", broken_validate_review)
    with pytest.raises(ValueError, match="pharmacy_contract_validation_failed"):
        _hydrate(r13_hydration)


def test_hydration_is_non_mutating_idempotent_and_preserves_clinical_fields(r13_hydration):
    output, upstream, options, store, _ = r13_hydration
    original = deepcopy(output)
    original_upstream = deepcopy(upstream)
    original_options = deepcopy(options)
    original_receipts = store.rows()

    once = _hydrate(r13_hydration)
    twice = hydrate_pharmacy_output(
        once,
        upstream_outputs=upstream,
        source_options=options,
        receipts=store.rows(),
        context=r13_hydration[-1],
        pharmacy_scope=SCOPE,
    )

    assert once == twice
    assert output == original
    assert upstream == original_upstream
    assert options == original_options
    assert store.rows() == original_receipts
    assert once["pharmacy_assessment"]["source_context_sha256"] == (
        original["pharmacy_assessment"]["source_context_sha256"])
    assert once["pharmacy_assessment"]["option_reviews"] == (
        original["pharmacy_assessment"]["option_reviews"])
    assert once["pharmacy_assessment"]["fact_checks"] == (
        original["pharmacy_assessment"]["fact_checks"])
    assert [_obligation(once, row["obligation_id"])["explanation"]
            for row in original["pharmacy_assessment"]["evidence_obligations"]] == [
                row["explanation"]
                for row in original["pharmacy_assessment"]["evidence_obligations"]]


def test_fully_consumed_paginated_section_can_be_fulfilled(r13_hydration):
    _, _, options, store, context = r13_hydration
    options = [*deepcopy(options), _option("opt_E", [("pemetrexed（静脉）", "IV")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_complete",
        "option_ids": ["opt_E"],
        "drug_or_regimen": "pemetrexed",
        "purpose": "safety",
        "explanation": "complete section read",
    }]
    parent = store.record("pharmacy_label_lookup", {
        "drug_name": "pemetrexed",
        "expected_route": "intravenous",
        "required_sections": "warnings_precautions",
    }, {
        "status": "success",
        "retrieval_status": "content_available",
        "identity": {
            "canonical_name": "pemetrexed",
            "active_ingredients": ["PEMETREXED"],
            "route": "intravenous",
            "jurisdiction": "US",
        },
        "safety_sections": {"warnings_precautions": "W" * 25},
    })
    _read_windows(store, context, parent, "warnings_precautions", 10, 3)

    hydrated = hydrate_pharmacy_output(
        output,
        upstream_outputs=upstream,
        source_options=options,
        receipts=store.rows(),
        context=context,
        pharmacy_scope=SCOPE,
    )
    obligation = _obligation(hydrated, "ob_complete")
    assert obligation["status"] == "fulfilled"
    assert obligation["required_sections"] == ["warnings_precautions"]
    assert len(obligation["receipt_ids"]) == 4
    pharmacy_record = {
        "agent": PHARMACY_AGENT,
        "output_id": SCOPE + "/0",
        "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success",
        "extraction_method": "structured_response",
        "output": hydrated,
    }
    findings = validate_review("", [*upstream, pharmacy_record], store.rows(), context)["findings"]
    assert not any(row["location"] == "evidence_obligations.ob_complete" for row in findings)


def test_r13_plus_minus_concomitant_medication_label_keeps_explicit_drug(r13_hydration):
    output, _, _, _, _ = r13_hydration
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_12",
        "option_ids": ["opt_A"],
        "drug_or_regimen": "osimertinib ± 合并用药（激素/抗癫痫/抗栓）组合相互作用核查",
        "purpose": "interaction",
        "explanation": "preserve the actual concomitant-medication limitation",
    }]
    hydrated = _hydrate(r13_hydration)
    obligation = _obligation(hydrated, "ob_12")
    assert obligation["regimen_components"] == ["奥希替尼 (osimertinib)（目标组件）"]
    assert obligation["explanation"] == "preserve the actual concomitant-medication limitation"


def test_r13_patient_safety_parameter_monitoring_is_not_a_drug_task(r13_hydration):
    output, _, _, _, _ = r13_hydration
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_13",
        "option_ids": ["opt_A", "opt_B", "opt_C", "opt_D"],
        "drug_or_regimen": "给药前安全参数核验（血常规/肾功能/肝功能/ECG/妊娠状态）",
        "purpose": "monitoring",
        "status": "attempted_failed",
        "receipt_ids": ["er_forged"],
        "explanation": "patient measurements are unavailable; do not invent a label execution",
    }]
    hydrated = _hydrate(r13_hydration)
    obligation = _obligation(hydrated, "ob_13")
    assert obligation["status"] == "not_attempted"
    assert obligation["canonical_drug"] is None
    assert obligation["regimen_components"] == []
    assert obligation["receipt_ids"] == []


def test_drug_specific_safety_parameter_monitoring_is_not_generic(r13_hydration):
    output, _, _, _, _ = r13_hydration
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_drug_monitoring",
        "option_ids": ["opt_A"],
        "drug_or_regimen": "osimertinib（给药前安全参数核验）",
        "purpose": "monitoring",
        "explanation": "drug-specific monitoring must retain its source component",
    }]
    hydrated = _hydrate(r13_hydration)
    assert _obligation(hydrated, "ob_drug_monitoring")["regimen_components"] == [
        "奥希替尼 (osimertinib)（目标组件）"]


@pytest.mark.parametrize("tool_name", ["search_evidence", "pubmed_search_skill"])
@pytest.mark.parametrize("location,field,value", [
    ("body", "next_read", {"tool_name": "fetch_evidence_receipt", "args": {"offset": 1}}),
    ("body", "continuation_offset", 1),
    ("hit", "next_read", {"tool_name": "fetch_evidence_receipt", "args": {"offset": 1}}),
    ("hit", "continuation_offset", 1),
])
def test_non_label_continuation_is_not_fulfilled(
        r13_hydration, tool_name, location, field, value):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    body = {
        "status": "success",
        "retrieval_status": "content_available",
        "hits": [{"text": "synthetic monitoring excerpt"}],
    }
    target = body if location == "body" else body["hits"][0]
    target[field] = value
    store.record(tool_name, {"query": "monitoring thresholds"}, body)
    hydrated = hydrate_pharmacy_output(
        output,
        upstream_outputs=upstream,
        source_options=options,
        receipts=store.rows(),
        context=context,
        pharmacy_scope=SCOPE,
    )
    assert _obligation(hydrated, "ob_monitoring")["status"] == "partial_content"


@pytest.mark.parametrize("body", [
    {"hits": []},
    {"hits": [{"text": ""}]},
    {"metadata": {"total": 3}},
    {"hits": [{"text": "preview exists but was never read"}]},
])
def test_non_label_without_actual_complete_body_read_is_not_fulfilled(r13_hydration, body):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    store.record("search_evidence", {"query": "monitoring thresholds"}, {
        "status": "success", "retrieval_status": "content_available", **body})
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == "partial_content"


def test_non_label_failed_read_is_not_fulfilled(r13_hydration):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    parent = store.record("search_evidence", {"query": "monitoring thresholds"}, {
        "status": "success", "retrieval_status": "content_available",
        "hits": [{"text": "synthetic monitoring excerpt"}],
    })
    store.record("fetch_evidence_receipt", {
        "receipt_id": parent["receipt_id"], "offset": 0, "max_chars": 12000,
    }, {
        "status": "error", "reason": "synthetic_read_failure",
        "parent_receipt_id": parent["receipt_id"], "source_selector": "", "offset": 0,
    })
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == "partial_content"


@pytest.mark.parametrize("retrieval_status", ["content_available", None])
@pytest.mark.parametrize("components", [
    None,
    [("全身抗肿瘤治疗（暂缓启动）", None)],
])
def test_non_label_complete_contiguous_raw_read_can_be_fulfilled(
        r13_hydration, retrieval_status, components):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft(components)
    body = {"status": "success", "hits": [{"text": "synthetic monitoring excerpt " * 8}]}
    if retrieval_status is not None:
        body["retrieval_status"] = retrieval_status
    parent = store.record("search_evidence", {"query": "monitoring thresholds"}, body)
    read_count = (len(parent["result_json"]) + 39) // 40
    reads = _read_raw_windows(store, context, parent, 40, read_count)
    assert reads[-1]["continuation_offset"] is None
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == "fulfilled"
    pharmacy_record = {
        "agent": PHARMACY_AGENT,
        "output_id": SCOPE + "/0",
        "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success",
        "extraction_method": "structured_response",
        "output": hydrated,
    }
    findings = validate_review("", [*upstream, pharmacy_record], store.rows(), context)["findings"]
    assert not any(row["location"] == "evidence_obligations.ob_monitoring" for row in findings)


def test_non_label_partial_parent_is_not_fulfilled_after_complete_raw_read(r13_hydration):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    parent = store.record("search_evidence", {"query": "monitoring thresholds"}, {
        "status": "success", "retrieval_status": "partial_content",
        "hits": [{"text": "explicitly partial parent result"}],
    })
    reads = _read_raw_windows(store, context, parent, 12000, 1)
    assert reads[-1]["continuation_offset"] is None
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == "partial_content"


@pytest.mark.parametrize("container,content", [
    ("hits", {"text": "dict hit preview"}),
    ("articles", [{"abstract": "article preview"}]),
    ("trials", [{"summary": "trial preview"}]),
])
def test_nested_non_label_continuation_is_not_fulfilled_after_raw_read(
        r13_hydration, container, content):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    item = content if isinstance(content, dict) else content[0]
    item.update({
        "read_required": True,
        "next_read": {"tool_name": "fetch_evidence_receipt", "args": {"offset": 1}},
    })
    parent = store.record("search_evidence", {"query": "monitoring thresholds"}, {
        "status": "success", "retrieval_status": "content_available", container: content})
    reads = _read_raw_windows(store, context, parent, 12000, 1)
    assert reads[-1]["continuation_offset"] is None
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == "partial_content"


def test_non_label_incomplete_raw_read_is_not_fulfilled(r13_hydration):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    parent = store.record("search_evidence", {"query": "monitoring thresholds"}, {
        "status": "success", "retrieval_status": "content_available",
        "hits": [{"text": "synthetic monitoring excerpt " * 8}],
    })
    reads = _read_raw_windows(store, context, parent, 40, 2)
    assert reads[-1]["continuation_offset"] is not None
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == "partial_content"


def test_legacy_context_uses_physical_receipt_ids(r13_hydration):
    legacy_context = {key: value for key, value in r13_hydration[-1].items()
                      if key != "evidence_handoff_version"}
    hydrated = _hydrate(r13_hydration, legacy_context)
    for obligation in hydrated["pharmacy_assessment"]["evidence_obligations"]:
        assert all(value.startswith("er_") for value in obligation["receipt_ids"])
