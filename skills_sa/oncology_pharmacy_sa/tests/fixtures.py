"""Synthetic engineering cases; no private patient data or clinical claims."""
from copy import deepcopy
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context, FACT_PARAMETERS


def clinical_outputs():
    return [{"agent": "primary-oncology-specialist", "output_id": "test/primary/0", "source_revision": 0,
             "status": "success", "extraction_method": "structured_response", "output": {
                 "reasoning": "Synthetic primary oncology assessment", "primary_tumor_type": "synthetic",
                 "histology": None, "systemic_control_status": "unknown", "has_targetable_mutation": False,
                 "cns_penetrance_level": "unknown", "recommended_systemic_drug": None,
                 "oncology_citations": [], "local_rejected_alternatives": [], "systemic_assessment": {
                     "systemic_options": [{"option_id": "o1", "title": "await clarification", "components": []}]}}}]


def pharmacy_output(outputs=None, patient_input=""):
    outputs = outputs if outputs is not None else clinical_outputs()
    ctx = source_context(outputs, patient_input)
    return {"reasoning": "Synthetic engineering review; no treatment recommendation.",
            "pharmacy_citations": [], "pharmacy_assessment": {
                "source_context_sha256": ctx["source_context_sha256"], "medication_reconciliation": [],
                "option_reviews": [{"source_option_id": x, "status": "conditional", "assessment": "Clarify actual medication.",
                                    "limitations": "No established drug plan."} for x in ctx["source_option_ids"]],
                "eligibility_and_safety": [], "monitoring_and_reassessment": [], "findings": [],
                "fact_checks": [{"parameter": x, "status": "missing", "assessment": "Not in synthetic record."} for x in sorted(FACT_PARAMETERS)],
                "evidence_obligations": [], "limitations": "No dosing/efficacy assessment in this synthetic fixture."}}


def records(patient_input=""):
    rows = clinical_outputs()
    rows.append({"agent": "oncology-pharmacy-specialist", "output_id": "test/pharmacy/0", "source_revision": 0,
                 "review_context_sha256": source_context(rows, patient_input)["source_context_sha256"],
                 "status": "success", "extraction_method": "structured_response",
                 "output": pharmacy_output(rows, patient_input)})
    return deepcopy(rows)


def final_report():
    return {"payload_version": "3.0.0", "patient_summary": {"patient_demographics": "synthetic",
                "primary_diagnosis": "unknown", "kps_score": None},
            "imaging_assessment": {"lesion_count": None, "max_diameter_cm": None,
                "mass_effect": "not reported", "key_imaging_findings": "not assessed"},
            **{key: "Not assessed in this synthetic engineering record." for key in (
                "primary_tumor_assessment", "molecular_profile", "surgical_assessment", "radiation_plan",
                "systemic_therapy_recommendation", "mdt_consensus", "follow_up_protocol", "overall_confidence")}}
