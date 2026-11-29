from copy import deepcopy
import json

import pytest

from core.evidence_policy import evidence_context, validate_context
from core.evidence_receipts import ReceiptStore, fetch_evidence_receipt
from core.pharmacy_output_hydration import (
    _obligation_metadata,
    _options,
    hydrate_pharmacy_output,
    reject_new_unattempted_obligations,
    validate_obligation_withdrawals,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
    PHARMACY_AGENT,
    _obligation_execution_findings,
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
    if components is None:
        components = [("全身抗肿瘤治疗（暂缓启动）", None)]
    options = [_option("opt_hold", components, action="hold", non_drug=True)]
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


def test_case17_generic_and_brand_names_bind_to_their_unique_source_components():
    options = [
        _option("OPT-2", [("戈沙妥珠单抗（sacituzumab govitecan）", "IV")]),
        _option("OPT-3", [("艾立布林", "IV")]),
    ]
    table = _options(options)

    sacituzumab = _obligation_metadata({
        "obligation_id": "P-01", "option_ids": ["OPT-2"],
        "drug_or_regimen": "sacituzumab govitecan (Trodelvy)", "purpose": "safety",
    }, table, [])
    eribulin = _obligation_metadata({
        "obligation_id": "P-05", "option_ids": ["OPT-3"],
        "drug_or_regimen": "eribulin (Halaven)", "purpose": "implementation",
    }, table, [])

    assert sacituzumab == (["戈沙妥珠单抗（sacituzumab govitecan）"],
                           "sacituzumab govitecan", "intravenous")
    assert eribulin == (["艾立布林"], "eribulin", "intravenous")
    with pytest.raises(ValueError, match="obligation_has_no_selected_source_component"):
        _obligation_metadata({
            "obligation_id": "wrong", "option_ids": ["OPT-2"],
            "drug_or_regimen": "unrecognized single-agent lookalike", "purpose": "safety",
        }, table, [])
    for conflicting_name in ("sacituzumab govitecan (Halaven)", "eribulin (Trodelvy)"):
        with pytest.raises(ValueError, match="conflicting_drug_name_identities"):
            _obligation_metadata({
                "obligation_id": "conflict", "option_ids": ["OPT-2"],
                "drug_or_regimen": conflicting_name, "purpose": "safety",
            }, table, [])
    for formulation in (
            "注射用戈沙妥珠单抗（sacituzumab govitecan）",
            "戈沙妥珠单抗注射液（sacituzumab govitecan）"):
        formulation_table = _options([_option("OPT-2", [(formulation, "IV")])])
        names, canonical, route = _obligation_metadata({
            "obligation_id": "formulation", "option_ids": ["OPT-2"],
            "drug_or_regimen": formulation, "purpose": "safety",
        }, formulation_table, [])
        assert names == [formulation]
        assert canonical == formulation.split("（", 1)[0]
        assert route == "intravenous"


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


def test_r5_mixed_hold_monitoring_is_source_matched_and_cannot_be_withdrawn(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [{
        "option_id": "OPT-HOLD",
        "action": "hold",
        "title": "条件性暂缓换线",
        "components": [{
            "drug_name": "apatinib",
            "component_kind": "drug",
            "route": "口服",
            "status": "current",
            "fact_ref": "现病史·六线段：'阿帕替尼250mg qd'",
            "dose_value": 250.0,
            "dose_basis": "patient_record",
            "dose_unit": "mg",
            "administration_days": "qd",
            "cycle": "连续",
            "evidence_ids": [],
        }, {
            "drug_name": "camrelizumab",
            "component_kind": "drug",
            "route": "静脉",
            "status": "current",
            "fact_ref": "现病史·六线段：'卡瑞利珠单抗200mg d1 q3w'",
            "dose_value": 200.0,
            "dose_basis": "patient_record",
            "dose_unit": "mg",
            "administration_days": "d1",
            "cycle": "q3w",
            "evidence_ids": [],
        }, {
            "drug_name": "暂缓新增细胞毒治疗（规划占位，不指代具体药物）",
            "component_kind": "non_drug_placeholder",
            "route": None,
            "status": "held",
            "observed_at": "2023-04-16",
            "fact_ref": "现病史·六线段：'替莫唑胺 240mg d1-5 q4w'；'末次化疗结束时间2023-4-16'",
            "cycle": "q4w",
            "evidence_ids": ["po_e13", "po_e17"],
        }],
    }]
    output, upstream = _draft_output(options)
    obligation = {
        "obligation_id": "P-09",
        "option_ids": ["OPT-HOLD"],
        "drug_or_regimen": "non_drug_hold_monitoring",
        "purpose": "monitoring",
        "explanation": "r5 source-matched hold monitoring obligation",
    }
    output["pharmacy_assessment"]["evidence_obligations"] = [deepcopy(obligation)]

    assert _obligation_metadata(obligation, _options(options), upstream) == ([], None, None)
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "P-09")["status"] == "not_attempted"

    with pytest.raises(
            ValueError,
            match="evidence_obligation_withdrawal_requires_unmatched_source_component:P-09"):
        validate_obligation_withdrawals(
            {"pharmacy_assessment": {"evidence_obligations": [obligation]}},
            {"pharmacy_assessment": {"evidence_obligations": []}},
            authorized=True, upstream_outputs=upstream, source_options=options)


def test_hold_without_explicit_placeholder_cannot_use_non_drug_sentinel(r13_hydration):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft([])
    with pytest.raises(
            ValueError,
            match="non_drug_hold_monitoring_requires_hold_options:ob_monitoring"):
        hydrate_pharmacy_output(
            output, upstream_outputs=upstream, source_options=options,
            receipts=store.rows(), context=context, pharmacy_scope=SCOPE)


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


def test_external_medication_can_also_belong_to_an_unselected_supportive_option(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [
        _option("opt_A", [("osimertinib", "oral")]),
        _option("opt_B", [("sacituzumab govitecan", "IV")]),
        _option("opt_C", [("左乙拉西坦", "oral")]),
    ]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["medication_reconciliation"] = [{
        "drug_name": "左乙拉西坦", "component_kind": "drug", "status": "current",
        "fact_ref": "现病史：予左乙拉西坦抗癫痫治疗",
    }]
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-09", "option_ids": ["opt_A", "opt_B"],
        "drug_or_regimen": "左乙拉西坦", "purpose": "interaction",
        "explanation": "合并抗癫痫药需要与两个拟用方案分别核对",
    }]
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-09")
    assert obligation["option_ids"] == ["opt_A", "opt_B"]
    assert obligation["canonical_drug"] == "levetiracetam"
    assert obligation["regimen_components"] == []

    output["pharmacy_assessment"]["medication_reconciliation"] = []
    with pytest.raises(ValueError, match="external_interaction_medication_not_reconciled:P-09"):
        hydrate_pharmacy_output(
            output, upstream_outputs=upstream, source_options=options,
            receipts=store.rows(), context=context, pharmacy_scope=SCOPE)


def test_source_raw_drug_name_matches_english_label_execution(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("奥拉帕利", "oral"), ("他拉唑帕利", "oral")])]
    options[0]["components"][0]["raw_drug_name"] = "olaparib"
    options[0]["components"][1]["raw_drug_name"] = "talazoparib"
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-05", "option_ids": ["opt_A"],
        "drug_or_regimen": "奥拉帕利", "purpose": "implementation",
        "explanation": "英文标签回执必须按上游原始英文名承接",
    }, {
        "obligation_id": "P-06", "option_ids": ["opt_A"],
        "drug_or_regimen": "他拉唑帕利", "purpose": "safety",
        "explanation": "策略阻断不能被改写为未查询",
    }]
    olaparib = store.record("pharmacy_label_lookup", {
        "drug_name": "olaparib", "expected_route": "oral",
        "required_sections": "warnings_precautions",
    }, {
        "status": "success", "retrieval_status": "content_available",
        "identity": {
            "canonical_name": "olaparib", "active_ingredients": ["OLAPARIB"],
            "route": "oral", "jurisdiction": "US",
        },
        "safety_sections": {"warnings_precautions": "P" * 40},
    })
    _read_windows(store, context, olaparib, "warnings_precautions", 12000, 1)
    store.record("pharmacy_label_lookup", {
        "drug_name": "talazoparib", "expected_route": "oral",
        "required_sections": "warnings_precautions",
    }, {
        "status": "blocked_by_policy", "retrieval_status": "error",
        "reason": "label_date_outside_or_unknown_at_knowledge_cutoff",
        "identity": {
            "canonical_name": "talazoparib", "active_ingredients": ["TALAZOPARIB"],
            "route": "oral", "jurisdiction": "US",
        },
        "safety_sections": {},
    })
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    olaparib_row = _obligation(hydrated, "P-05")
    assert olaparib_row["canonical_drug"] == "olaparib"
    assert olaparib_row["status"] == "fulfilled"
    assert len(olaparib_row["receipt_ids"]) == 2
    talazoparib_row = _obligation(hydrated, "P-06")
    assert talazoparib_row["canonical_drug"] == "talazoparib"
    assert talazoparib_row["status"] == "blocked_by_policy"
    assert len(talazoparib_row["receipt_ids"]) == 1


@pytest.mark.parametrize("utidelone_name", ["乌替德隆", "优替德隆"])
def test_chinese_aliases_bind_english_failed_label_executions(r13_hydration, utidelone_name):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [(utidelone_name, "intravenous"), ("贝伐珠单抗", "intravenous")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-05", "option_ids": ["opt_A"],
        "drug_or_regimen": utidelone_name, "purpose": "implementation",
        "explanation": "英文失败回执必须承接中文源组件，并披露检索失败",
    }, {
        "obligation_id": "P-06", "option_ids": ["opt_A"],
        "drug_or_regimen": "贝伐珠单抗", "purpose": "implementation",
        "explanation": "英文失败回执必须承接中文源组件，并披露检索失败",
    }, {
        "obligation_id": "P-07", "option_ids": ["opt_A"],
        "drug_or_regimen": "贝伐珠单抗", "purpose": "safety",
        "explanation": "安全性义务不得因中文名称而误报为未执行",
    }]
    for drug_name, active in (("utidelone", "UTIDELONE"), ("bevacizumab", "BEVACIZUMAB")):
        store.record("pharmacy_label_lookup", {
            "drug_name": drug_name, "expected_route": "intravenous",
            "required_sections": "dosage_administration,warnings_precautions",
        }, {
            "status": "error", "retrieval_status": "error", "reason": "SSL EOF",
            "identity": {
                "canonical_name": drug_name, "active_ingredients": [active],
                "route": "intravenous", "jurisdiction": "US",
            },
            "safety_sections": {},
        })
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    for obligation_id, canonical in (
            ("P-05", "utidelone"), ("P-06", "bevacizumab"), ("P-07", "bevacizumab")):
        obligation = _obligation(hydrated, obligation_id)
        assert obligation["canonical_drug"] == canonical
        assert obligation["status"] == "attempted_failed"
        assert len(obligation["receipt_ids"]) == 1


def test_explicit_generic_development_code_example_binds_failed_execution(r13_hydration):
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import _target_names

    _, _, _, store, context = r13_hydration
    drug_name = "研究性非G12C KRAS抑制剂（试验方案指定，如daraxonrasib/RMC-6236类）"
    assert {"daraxonrasib", "RMC-6236"}.issubset(_target_names(drug_name))
    for unrelated_or_negated in (
            "研究性药物（如osimertinib/RMC-6236类）",
            "不采用研究性药物（如daraxonrasib/RMC-6236类）",
            "研究性药物（不采用；如daraxonrasib/RMC-6236类）",
            "研究性药物（禁用，如daraxonrasib/RMC-6236类）"):
        names = _target_names(unrelated_or_negated)
        assert "daraxonrasib" not in names and "RMC-6236" not in names
        assert "osimertinib" not in names
    options = [_option("opt_A", [(drug_name, None)])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-06", "option_ids": ["opt_A"],
        "drug_or_regimen": drug_name, "purpose": "implementation",
        "explanation": "真实查询已执行但标签正文不可得，不得误报为未执行",
    }]
    receipt = store.record("pharmacy_label_lookup", {
        "drug_name": "daraxonrasib", "expected_route": "oral",
        "required_sections": "dosage_administration,warnings_precautions",
    }, {
        "status": "error", "retrieval_status": "error", "reason": "label_search_incomplete",
        "identity": {
            "canonical_name": "daraxonrasib", "route": "oral", "jurisdiction": "US",
            "product": "RASONQUE (DARAXONRASIB) TABLET, FILM COATED",
        },
        "safety_sections": {},
    })
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-06")
    assert obligation["status"] == "attempted_failed"
    assert obligation["receipt_ids"] == [receipt_handle(receipt)]
    record = {
        "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success", "extraction_method": "structured_response", "output": hydrated,
    }
    assert not any(row["location"] == "evidence_obligations.P-06" for row in validate_review(
        "", [*upstream, record], store.rows(), context)["findings"])


@pytest.mark.parametrize("prefix", (
    "未使用", "未采用", "未曾使用", "不再使用", "不用", "不应使用", "不可使用"))
def test_negated_example_drug_does_not_inherit_execution(r13_hydration, prefix):
    _, _, _, store, context = r13_hydration
    drug_name = f"{prefix}研究性药物（如daraxonrasib/RMC-6236类）"
    options = [_option("opt_A", [(drug_name, None)])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-06", "option_ids": ["opt_A"],
        "drug_or_regimen": drug_name, "purpose": "implementation",
        "explanation": "排除药物不能承接该示例药的执行回执",
    }]
    store.record("pharmacy_label_lookup", {
        "drug_name": "daraxonrasib", "expected_route": "oral",
    }, {
        "status": "error", "retrieval_status": "error",
        "identity": {
            "canonical_name": "daraxonrasib", "active_ingredients": ["DARAXONRASIB"],
            "route": "oral", "product": "DARAXONRASIB",
        },
        "safety_sections": {},
    })
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-06")
    assert obligation["status"] == "not_attempted"
    assert obligation["receipt_ids"] == []
    record = {
        "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success", "extraction_method": "structured_response", "output": hydrated,
    }
    findings = [row for row in validate_review(
        "", [*upstream, record], store.rows(), context)["findings"]
        if row["location"] == "evidence_obligations.P-06"]
    assert any(row["closure_policy"] == "clinical_review" for row in findings)


def test_example_drug_success_does_not_erase_class_identity_finding(r13_hydration):
    _, _, _, store, context = r13_hydration
    drug_name = "研究性非G12C KRAS抑制剂（试验方案指定，如daraxonrasib/RMC-6236类）"
    options = [_option("opt_A", [(drug_name, "oral")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-06", "option_ids": ["opt_A"],
        "drug_or_regimen": drug_name, "purpose": "implementation",
        "explanation": "示例药正文不能替代未具名试验方案的组件身份确认",
    }]
    receipt = store.record("pharmacy_label_lookup", {
        "drug_name": "daraxonrasib", "expected_route": "oral",
        "required_sections": "dosage_administration,warnings_precautions",
    }, {
        "status": "success", "retrieval_status": "content_available",
        "identity": {
            "canonical_name": "daraxonrasib", "active_ingredients": ["DARAXONRASIB"],
            "route": "oral", "jurisdiction": "US",
            "product": "RASONQUE (DARAXONRASIB) TABLET, FILM COATED",
        },
        "safety_sections": {
            "dosage_administration": "D" * 40, "warnings_precautions": "W" * 40,
        },
    })
    for section in ("dosage_administration", "warnings_precautions"):
        _read_windows(store, context, receipt, section, 12000, 1)
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    record = {
        "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success", "extraction_method": "structured_response", "output": hydrated,
    }
    findings = [row for row in validate_review(
        "", [*upstream, record], store.rows(), context)["findings"]
        if row["location"] == "evidence_obligations.P-06"]
    assert _obligation(hydrated, "P-06")["status"] == "partial_content"
    assert any("身份" in row["description"] for row in findings)


def test_external_interaction_requires_every_selected_drug_component_pair(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [
        _option("opt_A", [("osimertinib", "oral"), ("camrelizumab", "IV")]),
        _option("opt_B", [("sacituzumab govitecan", "IV")]),
    ]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["medication_reconciliation"] = [{
        "drug_name": "左乙拉西坦", "component_kind": "drug", "status": "current",
        "fact_ref": "现病史：予左乙拉西坦抗癫痫治疗",
    }]
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-09", "option_ids": ["opt_A", "opt_B"],
        "drug_or_regimen": "左乙拉西坦", "purpose": "interaction",
        "explanation": "两个拟用方案必须分别完成相互作用取证",
    }]

    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_candidate_findings
    unattempted = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    unattempted_record = {
        "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
        "review_context_sha256": unattempted["pharmacy_assessment"]["source_context_sha256"],
        "status": "success", "extraction_method": "structured_response", "output": unattempted,
    }
    unattempted_formal = next(row for row in validate_review(
        "", [*upstream, unattempted_record], store.rows(), context)["findings"]
        if row["location"] == "evidence_obligations.P-09")
    unattempted_candidate = next(row for row in pharmacy_candidate_findings(
        output, "", upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
        if row["location"] == "evidence_obligations.P-09")
    assert unattempted_candidate == unattempted_formal
    assert unattempted_candidate["closure_policy"] == "clinical_review"

    def execute_pair(drug_name):
        pair = store.record("drug_interaction_skill", {
            "drug_a": "左乙拉西坦", "drug_b": drug_name,
        }, {"status": "success", "retrieval_status": "content_available",
            "text": "synthetic interaction evidence for " + drug_name})
        with evidence_context(context):
            assert json.loads(fetch_evidence_receipt(
                receipt_handle(pair), offset=0, max_chars=12000))["status"] == "success"

    execute_pair("osimertinib")
    execute_pair("sacituzumab govitecan")
    partial = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(partial, "P-09")["status"] == "partial_content"
    record = {
        "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
        "review_context_sha256": partial["pharmacy_assessment"]["source_context_sha256"],
        "status": "success", "extraction_method": "structured_response", "output": partial,
    }
    findings = validate_review("", [*upstream, record], store.rows(), context)["findings"]
    coverage_finding = next(row for row in findings if row["location"] == "evidence_obligations.P-09")
    assert "levetiracetam × camrelizumab" in coverage_finding["description"]
    assert "levetiracetam × osimertinib" not in coverage_finding["description"]
    assert "levetiracetam × sacituzumab govitecan" not in coverage_finding["description"]
    assert "drug_interaction_skill" in coverage_finding["repair_instruction"]

    candidate_findings = pharmacy_candidate_findings(
        output, "", upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    candidate_coverage = next(
        row for row in candidate_findings if row["location"] == "evidence_obligations.P-09")
    assert "levetiracetam × camrelizumab" in candidate_coverage["description"]
    assert "levetiracetam × osimertinib" not in candidate_coverage["description"]
    assert "levetiracetam × sacituzumab govitecan" not in candidate_coverage["description"]
    assert "drug_interaction_skill" in candidate_coverage["repair_instruction"]
    assert candidate_coverage == coverage_finding

    with_unknown = deepcopy(partial)
    _obligation(with_unknown, "P-09")["receipt_ids"].append("er_unknown")
    record["output"] = with_unknown
    findings = validate_review("", [*upstream, record], store.rows(), context)["findings"]
    coverage_finding = next(row for row in findings if row["location"] == "evidence_obligations.P-09")
    assert "levetiracetam × camrelizumab" in coverage_finding["description"]

    orphan = store.record("fetch_evidence_receipt", {
        "receipt_id": "er_missing_parent", "offset": 0, "max_chars": 12000,
    }, {"status": "success", "parent_receipt_id": "er_missing_parent", "text": "orphan read"})
    with_orphan = deepcopy(partial)
    _obligation(with_orphan, "P-09")["receipt_ids"] = [orphan["receipt_id"]]
    record["output"] = with_orphan
    findings = validate_review("", [*upstream, record], store.rows(), context)["findings"]
    coverage_finding = next(row for row in findings if row["location"] == "evidence_obligations.P-09")
    for drug_name in ("osimertinib", "camrelizumab", "sacituzumab govitecan"):
        assert f"levetiracetam × {drug_name}" in coverage_finding["description"]

    execute_pair("camrelizumab")
    complete = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(complete, "P-09")["status"] == "fulfilled"
    record["output"] = complete
    record["review_context_sha256"] = complete["pharmacy_assessment"]["source_context_sha256"]
    findings = validate_review("", [*upstream, record], store.rows(), context)["findings"]
    assert not any(row["location"] == "evidence_obligations.P-09" for row in findings)


def test_regimen_interaction_feedback_uses_actual_pair_roles(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [
        ("osimertinib", "oral"), ("camrelizumab", "IV"), ("sacituzumab govitecan", "IV"),
    ])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-10", "option_ids": ["opt_A"],
        "drug_or_regimen": "osimertinib + camrelizumab + sacituzumab govitecan",
        "purpose": "interaction", "explanation": "联合方案组件之间需要核对相互作用",
    }]
    pair = store.record("drug_interaction_skill", {
        "drug_a": "osimertinib", "drug_b": "camrelizumab",
    }, {"status": "success", "retrieval_status": "content_available",
        "text": "synthetic interaction evidence"})
    with evidence_context(context):
        assert json.loads(fetch_evidence_receipt(
            receipt_handle(pair), offset=0, max_chars=12000))["status"] == "success"
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    record = {
        "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success", "extraction_method": "structured_response", "output": hydrated,
    }
    findings = validate_review("", [*upstream, record], store.rows(), context)["findings"]
    coverage_finding = next(row for row in findings if row["location"] == "evidence_obligations.P-10")
    assert "camrelizumab × sacituzumab govitecan" in coverage_finding["description"]
    assert "osimertinib × sacituzumab govitecan" in coverage_finding["description"]
    assert "方案外药物" not in coverage_finding["repair_instruction"]
    assert "组合中第一个药物" in coverage_finding["repair_instruction"]


def test_label_only_interaction_feedback_requests_missing_component(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("osimertinib", "oral"), ("camrelizumab", "IV")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-11", "option_ids": ["opt_A"],
        "drug_or_regimen": "osimertinib + camrelizumab",
        "purpose": "interaction", "explanation": "仅有标签时不能把单组件缺口描述为药对",
    }]
    label = store.record("pharmacy_label_lookup", {
        "drug_name": "osimertinib", "expected_route": "oral",
        "required_sections": "drug_interactions",
    }, {
        "status": "success", "retrieval_status": "content_available",
        "identity": {
            "canonical_name": "osimertinib", "active_ingredients": ["OSIMERTINIB"],
            "route": "oral", "jurisdiction": "US", "source_version": "DailyMed-2026-01",
        },
        "safety_sections": {"drug_interactions": "synthetic interaction label section"},
    })
    _read_windows(store, context, label, "drug_interactions", 12000, 1)
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    record = {
        "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success", "extraction_method": "structured_response", "output": hydrated,
    }

    findings = validate_review("", [*upstream, record], store.rows(), context)["findings"]
    coverage_finding = next(row for row in findings if row["location"] == "evidence_obligations.P-11")

    assert "camrelizumab" in coverage_finding["description"]
    assert "pharmacy_label_lookup" in coverage_finding["repair_instruction"]
    assert "drug_a=" not in coverage_finding["repair_instruction"]

    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_candidate_findings
    candidate_coverage = next(row for row in pharmacy_candidate_findings(
        output, "", upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
        if row["location"] == "evidence_obligations.P-11")
    assert candidate_coverage == coverage_finding


@pytest.mark.parametrize("raw_name", [
    "talazoparib", "olaparib + talazoparib", "olaparib/talazoparib",
])
def test_unverified_raw_drug_name_cannot_borrow_another_drug_label(r13_hydration, raw_name):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("奥拉帕利", "oral")])]
    options[0]["components"][0]["raw_drug_name"] = raw_name
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-05", "option_ids": ["opt_A"],
        "drug_or_regimen": "奥拉帕利", "purpose": "implementation",
        "explanation": "错误原始名或组合名不能借用他拉唑帕利标签",
    }]
    store.record("pharmacy_label_lookup", {
        "drug_name": "talazoparib", "expected_route": "oral",
        "required_sections": "warnings_precautions",
    }, {
        "status": "blocked_by_policy", "retrieval_status": "error",
        "reason": "label_date_outside_or_unknown_at_knowledge_cutoff",
        "identity": {
            "canonical_name": "talazoparib", "active_ingredients": ["TALAZOPARIB"],
            "route": "oral", "jurisdiction": "US",
        },
        "safety_sections": {},
    })
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-05")
    assert obligation["canonical_drug"] == "olaparib"
    assert obligation["status"] == "not_attempted"
    assert obligation["receipt_ids"] == []


@pytest.mark.parametrize("execution_status", [None, "success", "error", "mixed", "empty_success"])
def test_external_medication_interaction_matches_selected_option_pair(
        r13_hydration, execution_status):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("osimertinib", "oral")])]
    output, upstream = _draft_output(options)
    external_name = "levetiracetam" if execution_status == "mixed" else "左乙拉西坦"
    output["pharmacy_assessment"]["medication_reconciliation"] = [{
        "drug_name": external_name, "component_kind": "drug", "status": "current",
        "fact_ref": "现病史：予左乙拉西坦抗癫痫治疗",
    }]
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-03",
        "option_ids": ["opt_A"],
        "drug_or_regimen": external_name,
        "purpose": "interaction",
        "explanation": "合并抗癫痫药与拟用方案的相互作用仍需核对",
    }]
    if execution_status:
        body = ({"status": "success", "retrieval_status": "content_available",
                 "text": "synthetic interaction evidence"}
                if execution_status == "success" else
                {"status": "success", "retrieval_status": "content_available"}
                if execution_status == "empty_success" else
                {"status": "error", "interaction_status": "unknown", "reason": "TimeoutError"})
        pair = store.record("drug_interaction_skill", {
            "drug_a": external_name, "drug_b": "osimertinib",
        }, body)
        if execution_status == "success":
            with evidence_context(context):
                read = json.loads(fetch_evidence_receipt(
                    receipt_handle(pair), offset=0, max_chars=12000))
            assert read["status"] == "success"
        if execution_status == "mixed":
            store.record("pharmacy_label_lookup", {
                "drug_name": "levetiracetam", "expected_route": "oral",
                "required_sections": "drug_interactions",
            }, {
                "status": "blocked_by_policy", "retrieval_status": "error",
                "reason": "label_date_outside_or_unknown_at_knowledge_cutoff",
                "identity": {
                    "canonical_name": "levetiracetam",
                    "active_ingredients": ["LEVETIRACETAM"],
                    "route": "oral", "jurisdiction": "US",
                },
                "safety_sections": {},
            })
    else:
        store.record("drug_interaction_skill", {
            "drug_a": "左乙拉西坦", "drug_b": "dexamethasone",
        }, {"status": "error", "interaction_status": "unknown"})
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-03")
    assert obligation["status"] == {
        None: "not_attempted", "success": "fulfilled", "error": "attempted_failed",
        "mixed": "attempted_failed", "empty_success": "attempted_failed",
    }[execution_status]
    assert obligation["canonical_drug"] == "levetiracetam"
    assert obligation["regimen_components"] == []
    assert len(obligation["receipt_ids"]) == {
        None: 0, "success": 2, "error": 1, "mixed": 2, "empty_success": 1,
    }[execution_status]
    if execution_status in {"mixed", "empty_success"}:
        pharmacy_record = {
            "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
            "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
            "status": "success", "extraction_method": "structured_response",
            "output": hydrated,
        }
        findings = validate_review("", [*upstream, pharmacy_record], store.rows(), context)["findings"]
        assert not any(row["location"] == "evidence_obligations.P-03" for row in findings)


@pytest.mark.parametrize("fact_ref", [None, "   ", "\u200b", "\ufeff"])
def test_external_interaction_requires_reconciled_patient_medication(
        r13_hydration, fact_ref):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("osimertinib", "oral")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["medication_reconciliation"] = [{
        "drug_name": "左乙拉西坦", "component_kind": "drug", "status": "current",
        "fact_ref": fact_ref,
    }]
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-03", "option_ids": ["opt_A"],
        "drug_or_regimen": "左乙拉西坦", "purpose": "interaction",
        "explanation": "不能把虚构或拼错的合并用药归为方案外药",
    }]
    with pytest.raises(ValueError) as exc_info:
        hydrate_pharmacy_output(
            output, upstream_outputs=upstream, source_options=options,
            receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    message = str(exc_info.value)
    assert message.startswith("external_interaction_medication_not_reconciled:P-03")
    assert "target=左乙拉西坦" in message
    assert 'option_ids=["opt_A"]' in message
    assert "status=current|recent|held" in message
    assert "unmet=row0:nonblank_fact_ref" in message


def test_external_interaction_feedback_does_not_merge_requirements_across_rows(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("osimertinib", "oral")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["medication_reconciliation"] = [{
        "drug_name": "左乙拉西坦", "component_kind": "non_drug_placeholder",
        "status": "current", "fact_ref": "现病史：予左乙拉西坦抗癫痫治疗",
    }, {
        "drug_name": "dexamethasone", "component_kind": "drug",
        "status": "current", "fact_ref": "unrelated medication",
    }, {
        "drug_name": "levetiracetam", "component_kind": "drug",
        "status": "stopped", "fact_ref": None,
    }]
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-03", "option_ids": ["opt_A"],
        "drug_or_regimen": "levetiracetam", "purpose": "interaction",
        "explanation": "同一行必须同时满足所有对账条件",
    }]
    with pytest.raises(ValueError) as exc_info:
        hydrate_pharmacy_output(
            output, upstream_outputs=upstream, source_options=options,
            receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    message = str(exc_info.value)
    assert "unmet=row0:component_kind=drug;row2:status=current|recent|held|nonblank_fact_ref" in message
    assert "unmet=;" not in message


@pytest.mark.parametrize("obligation_name,medication_name", [
    ("levetiracetam", "左乙拉西坦"),
    ("左乙拉西坦", "levetiracetam"),
])
def test_external_interaction_reconciles_case17_bilingual_identity(
        r13_hydration, obligation_name, medication_name):
    _, _, _, store, context = r13_hydration
    options = [_option("po_opt_a", [("sacituzumab govitecan", "IV")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["medication_reconciliation"] = [{
        "drug_name": medication_name, "raw_drug_name": "左乙拉西坦",
        "component_kind": "drug", "status": "current",
        "fact_ref": "现病史/2022-8-30突发癫痫，予左乙拉西坦抗癫痫治疗",
    }]
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-02", "option_ids": ["po_opt_a"],
        "drug_or_regimen": obligation_name, "purpose": "interaction",
        "explanation": "方案外合并用药与拟选方案的相互作用需取证",
    }]
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-02")
    assert obligation["canonical_drug"] == "levetiracetam"
    assert obligation["regimen_components"] == []


@pytest.mark.parametrize("include_real_drug", [False, True])
def test_non_drug_placeholder_cannot_complete_external_interaction_pair(
        r13_hydration, include_real_drug):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_hold", [("系统治疗暂缓（再评估窗口）", None)],
                       action="hold", non_drug=True)]
    if include_real_drug:
        options[0]["components"].append({
            "drug_name": "osimertinib", "component_kind": "drug",
            "route": "oral", "status": "held",
        })
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["medication_reconciliation"] = [{
        "drug_name": "左乙拉西坦", "component_kind": "drug", "status": "current",
        "fact_ref": "现病史：予左乙拉西坦抗癫痫治疗",
    }]
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-03", "option_ids": ["opt_hold"],
        "drug_or_regimen": "左乙拉西坦", "purpose": "interaction",
        "explanation": "非药物规划占位不能成为相互作用药物",
    }]
    pair = store.record("drug_interaction_skill", {
        "drug_a": "左乙拉西坦", "drug_b": "系统治疗暂缓（再评估窗口）",
    }, {"status": "success", "retrieval_status": "content_available",
        "text": "synthetic non-drug placeholder result"})
    with evidence_context(context):
        assert json.loads(fetch_evidence_receipt(
            receipt_handle(pair), offset=0, max_chars=12000))["status"] == "success"
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-03")
    assert obligation["status"] == "not_attempted"
    assert obligation["receipt_ids"] == []


def test_revision_alias_only_source_name_correction_is_not_a_new_obligation():
    def output(drug_name):
        return {"pharmacy_assessment": {"evidence_obligations": [{
            "obligation_id": "P-04", "option_ids": ["PO-OPT-1"],
            "drug_or_regimen": drug_name, "purpose": "safety",
            "status": "not_attempted",
        }]}}

    reject_new_unattempted_obligations(output("apatinib"), output("阿帕替尼"))
    with pytest.raises(
            ValueError, match="revision_introduces_unexecuted_obligations:P-04"):
        reject_new_unattempted_obligations(output("apatinib"), output("camrelizumab"))


@pytest.mark.parametrize("separator", ["/", "±", "+", "＋"])
def test_revision_combination_alias_correction_compares_component_identities(separator):
    def output(drug_name):
        return {"pharmacy_assessment": {"evidence_obligations": [{
            "obligation_id": "P-04", "option_ids": ["PO-OPT-1"],
            "drug_or_regimen": drug_name, "purpose": "safety",
            "status": "not_attempted",
        }]}}

    reject_new_unattempted_obligations(
        output(f"apatinib{separator}camrelizumab"),
        output(f"阿帕替尼{separator}卡瑞利珠单抗"))
    with pytest.raises(
            ValueError, match="revision_introduces_unexecuted_obligations:P-04"):
        reject_new_unattempted_obligations(
            output(f"apatinib{separator}camrelizumab"),
            output(f"阿帕替尼{separator}替莫唑胺"))


def test_revision_without_structured_prior_allows_honest_unattempted_obligation(r13_hydration):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == "not_attempted"

    reject_new_unattempted_obligations({"raw_text": "schema recovery failed"}, hydrated)
    with pytest.raises(ValueError, match="revision_introduces_unexecuted_obligations:ob_monitoring"):
        reject_new_unattempted_obligations({
            "pharmacy_assessment": {"evidence_obligations": []},
        }, hydrated)


def test_contingent_explicit_non_drug_placeholder_supports_hold_monitoring(r13_hydration):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    options[0]["action"] = "contingent"
    upstream[0]["output"]["systemic_assessment"]["systemic_options"] = options
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == "not_attempted"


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


def test_official_adc_generic_name_matches_real_partial_label_read(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("sv_tdxd", [("trastuzumab deruxtecan", "intravenous")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-02",
        "option_ids": ["sv_tdxd"],
        "drug_or_regimen": "trastuzumab deruxtecan",
        "purpose": "implementation",
        "explanation": "Only the first dosage window was read; continuation remains required.",
    }]
    parent = store.record("pharmacy_label_lookup", {
        "drug_name": "trastuzumab deruxtecan",
        "expected_route": "intravenous",
        "jurisdiction": "",
        "required_sections": "dosage_administration,warnings_precautions,boxed_warning",
    }, {
        "status": "success",
        "retrieval_status": "content_available",
        "identity": {
            "canonical_name": "trastuzumab deruxtecan",
            "generic_names": ["FAM-TRASTUZUMAB DERUXTECAN-NXKI"],
            "product": "Enhertu",
            "route": "intravenous",
            "jurisdiction": "US",
        },
        "safety_sections": {
            "dosage_administration": "D" * 13000,
            "warnings_precautions": "W" * 20,
        },
    })
    _read_windows(store, context, parent, "dosage_administration", 12000, 1)
    _read_windows(store, context, parent, "warnings_precautions", 12000, 1)
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-02")
    assert obligation["status"] == "partial_content"
    assert obligation["required_sections"] == ["dosage_administration", "warnings_precautions"]
    assert len(obligation["receipt_ids"]) == 3
    pharmacy_record = {
        "agent": PHARMACY_AGENT, "output_id": SCOPE + "/0", "source_revision": 0,
        "review_context_sha256": hydrated["pharmacy_assessment"]["source_context_sha256"],
        "status": "success", "extraction_method": "structured_response", "output": hydrated,
    }
    findings = validate_review("", [*upstream, pharmacy_record], store.rows(), context)["findings"]
    assert not any(row["location"] == "evidence_obligations.P-02" for row in findings)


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


@pytest.mark.parametrize("body,expected_status", [
    ({"hits": []}, "attempted_failed"),
    ({"hits": [{"text": ""}]}, "attempted_failed"),
    ({"metadata": {"total": 3}}, "attempted_failed"),
    ({"hits": [{"text": "preview exists but was never read"}]}, "partial_content"),
])
def test_non_label_without_actual_complete_body_read_is_not_fulfilled(
        r13_hydration, body, expected_status):
    _, _, _, store, context = r13_hydration
    output, upstream, options = _generic_monitoring_draft()
    store.record("search_evidence", {"query": "monitoring thresholds"}, {
        "status": "success", "retrieval_status": "content_available", **body})
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "ob_monitoring")["status"] == expected_status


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


def test_r34_blank_query_route_uses_actual_label_and_alias_identity(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [
        _option("opt_D", [("datopotamab deruxtecan", "intravenous")]),
        _option("opt_E", [("eribulin mesylate", "intravenous")]),
    ]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-07", "option_ids": ["opt_D"],
        "drug_or_regimen": "datopotamab deruxtecan", "purpose": "safety",
        "explanation": "The executed label query omitted its optional route.",
    }, {
        "obligation_id": "P-06", "option_ids": ["opt_E"],
        "drug_or_regimen": "eribulin", "purpose": "implementation",
        "explanation": "The salt name and generic name are one source component.",
    }]
    for drug_name, active in (
            ("datopotamab deruxtecan", "DATOPOTAMAB DERUXTECAN"),
            ("eribulin", "ERIBULIN MESYLATE")):
        parent = store.record("pharmacy_label_lookup", {
            "drug_name": drug_name,
            "expected_route": "" if drug_name.startswith("dato") else "intravenous",
            "required_sections": "dosage_administration",
        }, {
            "status": "success", "retrieval_status": "content_available",
            "identity": {
                "canonical_name": drug_name, "active_ingredients": [active],
                "route": "intravenous", "jurisdiction": "US",
            },
            "safety_sections": {"dosage_administration": "D" * 20},
        })
        _read_windows(store, context, parent, "dosage_administration", 12000, 1)

    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    assert _obligation(hydrated, "P-07")["status"] == "fulfilled"
    assert _obligation(hydrated, "P-06")["status"] == "fulfilled"
    assert _obligation(hydrated, "P-06")["canonical_drug"] == "eribulin"
    assert _obligation(hydrated, "P-06")["regimen_components"] == ["eribulin mesylate"]


def test_r34_failed_route_and_jurisdiction_queries_remain_attempts(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("apatinib", "oral")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-03", "option_ids": ["opt_A"],
        "drug_or_regimen": "apatinib", "purpose": "safety",
        "explanation": "No label was available; retain the real execution attempts.",
    }]
    for expected_route, jurisdiction, route in (
            ("", "", None), ("oral", "CN", "oral"),
            ("intravenous", "", "intravenous")):
        store.record("pharmacy_label_lookup", {
            "drug_name": "apatinib", "expected_route": expected_route,
            "jurisdiction": jurisdiction,
            "required_sections": "dosage_administration,warnings_precautions",
        }, {
            "status": "no_hits", "retrieval_status": "no_hits",
            **({"reason": "requested_jurisdiction_not_registered"} if jurisdiction else {}),
            "identity": {
                "canonical_name": "apatinib", "route": route, "jurisdiction": "US",
            },
            "safety_sections": {},
        })

    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-03")
    assert obligation["status"] == "attempted_failed"
    assert obligation["jurisdiction"] is None
    assert len(obligation["receipt_ids"]) == 2


@pytest.mark.parametrize("status,actual_route", [
    ("success", None),
    ("error", "intravenous"),
    ("no_hits", "intravenous"),
])
def test_r34_blank_query_route_does_not_relax_actual_route_identity(
        r13_hydration, status, actual_route):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("apatinib", "oral")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-03", "option_ids": ["opt_A"],
        "drug_or_regimen": "apatinib", "purpose": "safety",
        "explanation": "A blank query route must not admit a different or absent actual route.",
    }]
    parent = store.record("pharmacy_label_lookup", {
        "drug_name": "apatinib", "expected_route": "",
        "required_sections": "dosage_administration",
    }, {
        "status": status,
        "retrieval_status": "content_available" if status == "success" else status,
        "identity": {
            "canonical_name": "apatinib", "route": actual_route, "jurisdiction": "US",
        },
        "safety_sections": {"dosage_administration": "D" * 20} if status == "success" else {},
    })
    if status == "success":
        _read_windows(store, context, parent, "dosage_administration", 12000, 1)

    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=store.rows(), context=context, pharmacy_scope=SCOPE)
    obligation = _obligation(hydrated, "P-03")
    assert obligation["status"] == "not_attempted"
    assert obligation["receipt_ids"] == []


def test_cross_specialist_label_reuse_requires_and_recognizes_pharmacy_reads(r13_hydration):
    _, _, _, store, context = r13_hydration
    options = [_option("opt_A", [("奥希替尼 (osimertinib)（目标组件）", "oral")])]
    output, upstream = _draft_output(options)
    output["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "ob_osimertinib", "option_ids": ["opt_A"],
        "drug_or_regimen": "osimertinib", "purpose": "implementation",
        "explanation": "Reuse an upstream label only through an actual pharmacy read.",
    }]
    original = next(row for row in store.rows()
                    if row["tool_name"] == "pharmacy_label_lookup"
                    and json.loads(row["tool_args_json"]).get("drug_name") == "osimertinib")
    upstream_store = ReceiptStore(context, "r13/primary-oncology-specialist")
    parent = upstream_store.record(
        original["tool_name"], json.loads(original["tool_args_json"]),
        json.loads(original["result_json"]))
    pharmacy = ReceiptStore(context, SCOPE, [parent])

    unattempted = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=[parent], context=context, pharmacy_scope=SCOPE,
        require_complete_matrix=False, validate_contract=False)
    unattempted_obligation = _obligation(unattempted, "ob_osimertinib")
    assert unattempted_obligation["status"] == "not_attempted"
    unattempted_obligation["status"] = "fulfilled"
    findings, valid, _ = _obligation_execution_findings(
        unattempted_obligation, upstream, [parent], context, SCOPE)
    assert not valid and findings

    read_context = {**context, "_receipt_store": pharmacy}
    _read_windows(pharmacy, read_context, parent, "dosage_administration", 12000, 1)
    _read_windows(pharmacy, read_context, parent, "warnings_precautions", 12000, 1)
    hydrated = hydrate_pharmacy_output(
        output, upstream_outputs=upstream, source_options=options,
        receipts=pharmacy.rows(), context=context, pharmacy_scope=SCOPE,
        require_complete_matrix=False, validate_contract=False)

    obligation = _obligation(hydrated, "ob_osimertinib")
    assert obligation["status"] == "fulfilled"
    assert obligation["receipt_ids"][0] == receipt_handle(parent)
    assert len(obligation["receipt_ids"]) == 3
    findings, valid, _ = _obligation_execution_findings(
        obligation, upstream, pharmacy.rows(), context, SCOPE)
    assert valid and not findings


def test_legacy_context_uses_physical_receipt_ids(r13_hydration):
    legacy_context = {key: value for key, value in r13_hydration[-1].items()
                      if key != "evidence_handoff_version"}
    hydrated = _hydrate(r13_hydration, legacy_context)
    for obligation in hydrated["pharmacy_assessment"]["evidence_obligations"]:
        assert all(value.startswith("er_") for value in obligation["receipt_ids"])
