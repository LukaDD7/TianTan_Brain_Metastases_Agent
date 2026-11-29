"""Shared execution boundary for specialist clinical payloads.

A rejected or empty structured Output remains available in MDTState for audit,
but is never a clinical observation, treatment option, citation, or safety fact.
"""
from copy import deepcopy


_ACCEPTED_EXTRACTION_METHODS = {
    "structured_response", "tool_calls", "direct_structured_completion",
}


def valid_clinical_output(record):
    """Only a validated, nonempty structured payload may supply clinical input."""
    if not isinstance(record, dict):
        return False
    revision = record.get("source_revision")
    output_id = record.get("output_id")
    return (
        record.get("status") == "success"
        and record.get("extraction_method") in _ACCEPTED_EXTRACTION_METHODS
        # A provenance-less dictionary is not a successful execution receipt.
        # Historical drafts remain inspectable in state and traces; they cannot
        # enter new synthesis, safety review, pharmacy, rendering or publication.
        and isinstance(output_id, str) and bool(output_id.strip())
        and isinstance(revision, int) and not isinstance(revision, bool)
        and revision >= 0
        and isinstance(record.get("output"), dict)
        and bool(record["output"])
    )


def valid_submitted_clinical_output(record):
    """Validate the exact specialist contract before independent clinical closure."""
    if not valid_clinical_output(record):
        return False
    from schemas.v6_expert_schemas import (
        ImagingOutput, MolecularOutput, NeurosurgeryOutput, OncologyPharmacyOutput,
        RadiationOutput, read_primary_oncology_output,
    )
    schemas = {
        "imaging-specialist": ImagingOutput,
        "neurosurgery-specialist": NeurosurgeryOutput,
        "radiation-oncology-specialist": RadiationOutput,
        "molecular-pathology-specialist": MolecularOutput,
        "oncology-pharmacy-specialist": OncologyPharmacyOutput,
    }
    try:
        if record.get("agent") == "primary-oncology-specialist":
            read_primary_oncology_output(record["output"])
        else:
            schema = schemas.get(record.get("agent"))
            if schema is None:
                return False
            schema.model_validate(record["output"])
    except (TypeError, ValueError):
        return False
    return True


def clinical_output_unavailability(record):
    """Execution metadata for a source that cannot supply a clinical payload."""
    if not isinstance(record, dict):
        return {"error_type": "missing_structured_output"}
    keys = (
        "agent", "output_id", "source_revision", "status", "extraction_method",
        "error_type", "error_message", "tool_calls_made", "binding_findings",
    )
    return {
        **{key: deepcopy(record[key]) for key in keys if key in record},
        "clinical_output_accepted": False,
        "execution_unavailable": True,
        "error_type": (
            record.get("error_type")
            or ("empty_structured_output" if record.get("extraction_method") in _ACCEPTED_EXTRACTION_METHODS
                and isinstance(record.get("output"), dict) and not record["output"]
                else "missing_structured_execution_provenance")
            if record.get("status") == "success" else
            record.get("error_type") or "unavailable_structured_output"
        ),
    }
