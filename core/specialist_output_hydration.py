"""Hydrate specialist citation metadata without asking the model to replay execution."""
from copy import deepcopy
import hashlib
import json
import re

from core.revision_context import iter_claim_collections
from core.schema_repair import validate_specialist_output
from schemas.v6_expert_schemas import (
    ImagingOutput,
    MolecularOutput,
    NeurosurgeryOutput,
    PrimaryOncologyOutput,
    PrimaryOncologyOutputV2,
    RadiationOutput,
)

_FINAL_SCHEMAS = {
    schema.__name__: schema
    for schema in (
        ImagingOutput,
        PrimaryOncologyOutput,
        PrimaryOncologyOutputV2,
        NeurosurgeryOutput,
        RadiationOutput,
        MolecularOutput,
    )
}

_EXTERNAL_SOURCE_MARKERS = (
    "oncokb", "pubmed", "pmid", "clinicaltrials", "clinical trials",
    "dailymed", "openfda", "guideline", "nccn", "esmo", "drug label",
    "pmcid", "isrctn", "chictr", "eudract", "arxiv", "指南", "说明书",
)
_EXTERNAL_SOCIETY_RE = re.compile(
    r"(?<![a-z])(?:asco|sno|astro|eano|fda|ema|cochrane)(?![a-z])",
    re.IGNORECASE)
_EXTERNAL_TRIAL_RE = re.compile(
    r"(?<![a-z0-9])nct\d{8}(?![a-z0-9])", re.IGNORECASE)
_EXTERNAL_PMC_RE = re.compile(
    r"(?<![a-z0-9])pmc\d+(?![a-z0-9])", re.IGNORECASE)
_EXTERNAL_DOI_RE = re.compile(
    r"(?<![a-z0-9])(?:doi\s*:\s*)?10\.\d{4,9}/[^\s]+", re.IGNORECASE)


def has_external_source_marker(claim):
    if not isinstance(claim, dict):
        return False
    if claim.get("source_provenance"):
        return True
    source_text = " ".join(
        str(claim.get(key) or "")
        for key in ("claim", "citation", "source_core_summary")
    ).lower()
    return (any(marker in source_text for marker in _EXTERNAL_SOURCE_MARKERS)
            or bool(_EXTERNAL_SOCIETY_RE.search(source_text))
            or bool(_EXTERNAL_TRIAL_RE.search(source_text))
            or bool(_EXTERNAL_PMC_RE.search(source_text))
            or bool(_EXTERNAL_DOI_RE.search(source_text)))


def resolve_unique_patient_record_quote(quote, patient_input):
    if not isinstance(quote, str) or not isinstance(patient_input, str):
        return None

    def has_multiple_matches(text, candidate):
        start = text.find(candidate)
        return start >= 0 and text.find(candidate, start + 1) >= 0

    normalized_quote = " ".join(quote.split())
    normalized_patient = " ".join(patient_input.split())
    if not normalized_quote or has_multiple_matches(normalized_patient, normalized_quote):
        return None
    patient_chars = []
    patient_offsets = []
    for offset, char in enumerate(patient_input):
        if not char.isspace():
            patient_chars.append(char)
            patient_offsets.append(offset)
    patient_without_whitespace = "".join(patient_chars)
    candidate_without_whitespace = "".join(quote.split())
    if (not candidate_without_whitespace
            or has_multiple_matches(patient_without_whitespace, candidate_without_whitespace)):
        return None
    if quote in patient_input:
        return quote
    start = patient_without_whitespace.find(candidate_without_whitespace)
    if start < 0:
        return None
    end = start + len(candidate_without_whitespace)
    return patient_input[patient_offsets[start]:patient_offsets[end - 1] + 1]


def _has_informative_quote_text(quote):
    quote = " ".join(quote.split())
    informative_chars = sum(char.isalnum() for char in quote)
    cjk_chars = sum("\u4e00" <= char <= "\u9fff" for char in quote)
    has_number = any(char.isdigit() for char in quote)
    has_latin = any("a" <= char.lower() <= "z" for char in quote)
    has_cjk = cjk_chars > 0
    return cjk_chars >= 3 or informative_chars >= 8 or (
        informative_chars >= 4 and (has_number or (has_latin and has_cjk))
    )


def resolve_unique_patient_record_excerpt(quote, patient_input):
    if not isinstance(quote, str) or not isinstance(patient_input, str):
        return None
    direct = resolve_unique_patient_record_quote(quote, patient_input)
    if direct is not None:
        return (direct,)
    segments = re.split(r"……|\.\.\.", quote)
    if len(segments) < 2 or any(not _has_informative_quote_text(segment) for segment in segments):
        return None
    resolved = []
    previous_end = -1
    for segment in segments:
        match = resolve_unique_patient_record_quote(segment, patient_input)
        if match is None:
            return None
        start = patient_input.find(match)
        if start < 0 or start < previous_end:
            return None
        if previous_end >= 0:
            omitted = patient_input[previous_end:start]
            left_boundary = (
                re.search(r"[。！？!?][\"'”’）)\]]*$", patient_input[:previous_end])
                or re.match(r"(?:\r?\n){2,}", omitted)
            )
            right_boundary = (
                re.search(r"[。！？!?][\"'”’）)\]]*\s*$", omitted)
                or re.search(r"(?:\r?\n){2,}\s*$", omitted)
            )
            if not (left_boundary and right_boundary):
                return None
        resolved.append(match)
        previous_end = start + len(match)
    return tuple(resolved)


def _is_informative_patient_quote(claim, patient_input):
    if not isinstance(claim, dict) or not isinstance(patient_input, str):
        return False
    source_summary = claim.get("source_core_summary")
    if not isinstance(source_summary, str):
        return False
    if resolve_unique_patient_record_excerpt(source_summary, patient_input) is None:
        return False
    if has_external_source_marker(claim):
        return False
    return _has_informative_quote_text(source_summary)


def iter_specialist_claim_collections(output):
    yield from iter_claim_collections(output)
    for field_name in ("drug_safety_disclosures", "clinical_trial_options"):
        for index, row in enumerate((output or {}).get(field_name) or []):
            citation = row.get("citation") if isinstance(row, dict) else None
            if isinstance(citation, dict):
                yield f"{field_name}[{index}].citation", [citation]


def hydrate_specialist_output(output, *, agent_name, output_schema, patient_input=""):
    """Restore the final persisted schema after draft validation has succeeded."""
    final_schema = _FINAL_SCHEMAS.get(getattr(output_schema, "__name__", ""))
    if final_schema is None:
        return output
    hydrated = deepcopy(output)
    for location, claims in iter_specialist_claim_collections(hydrated):
        for index, claim in enumerate(claims):
            if not claim.get("claim_id"):
                claim["claim_id"] = "cl_" + hashlib.sha256(json.dumps([
                    agent_name, location, index, claim.get("claim"), claim.get("citation"),
                ], ensure_ascii=False).encode()).hexdigest()[:16]
            claim["source_agent"] = agent_name
            claim["verified"] = False
            claim["propagation_path"] = [agent_name + ":created"]
            if location.startswith("drug_safety_disclosures"):
                claim["claim_type"] = "drug_safety"
            elif location.startswith("clinical_trial_options"):
                claim["claim_type"] = "clinical_trial_option"
            unbound_claim = (
                not (claim.get("evidence_handle") or claim.get("evidence_receipt_id"))
                and claim.get("tool_name") in {None, "", "patient_record"}
            )
            patient_fact_candidate = (
                unbound_claim
                and claim.get("evidence_level") == "N/A"
                and claim.get("claim_type") == "patient_observation"
            )
            verbatim_patient_fact = (
                patient_fact_candidate
                and _is_informative_patient_quote(claim, patient_input)
            )
            if verbatim_patient_fact:
                claim["citation_type"] = "patient_record"
                claim["verification_method"] = "patient_record"
            elif unbound_claim:
                claim["evidence_level"] = "unknown"
                claim["citation_type"] = None
                claim["verification_method"] = None
            else:
                claim.setdefault("citation_type", None)
    return validate_specialist_output(hydrated, final_schema)
