"""Bounded execution-only schema repair for rejected specialist candidates.

This module extracts actual rejected Output arguments and deterministic tool
feedback from the already executed checkpoint or bounded completion. It never
invents clinical fields or treats a fallback completion as an approved clinical
revision.
"""
from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, model_validator

from core.structured_revision import structured_output_acknowledgement_error
from schemas.pharmacy import EvidenceSupportRowDraft, PharmacyFactCheck, PharmacyOptionReview


MAX_SCHEMA_REPAIR_MESSAGES = 12
MAX_SCHEMA_REPAIR_CHARS = 6000
MAX_SCHEMA_REPAIR_RECORD_CHARS = 120000
EVIDENCE_REFERENCE_KEYS = {"evidence_ids", "rule_evidence_ids"}


class SchemaRepairEnvelope(BaseModel):
    output: dict[str, Any]


class PharmacyFactChecksCompletion(BaseModel):
    fact_checks: list[PharmacyFactCheck]

    @model_validator(mode="after")
    def complete_fact_check_set(self):
        expected = {"current_medications", "neutrophils", "platelets", "renal_function",
                    "hepatic_function", "prior_toxicity", "patient_preferences"}
        parameters = [row.parameter for row in self.fact_checks]
        if len(parameters) != len(expected) or set(parameters) != expected:
            raise ValueError("Pharmacy fact_checks must contain each of the seven parameters exactly once")
        return self


class PharmacyOptionReviewsCompletion(BaseModel):
    option_reviews: list[PharmacyOptionReview]

    @model_validator(mode="after")
    def unique_source_options(self):
        identities = [row.source_option_id for row in self.option_reviews]
        if not identities or len(identities) != len(set(identities)):
            raise ValueError("Pharmacy option_reviews must contain unique source option identities")
        return self


class PharmacyEvidenceSupportMatrixCompletion(BaseModel):
    evidence_support_matrix: list[EvidenceSupportRowDraft]


class SchemaContractValidationError(ValueError):
    """The structured submission exists but violates its execution contract."""


def _message_value(message, key, default=None):
    if isinstance(message, dict):
        return message.get(key, default)
    return getattr(message, key, default)


def rejected_output_attempts(messages, schema_name):
    """Return confirmed-rejected Output calls plus their immediate tool errors."""
    calls = {}
    results = {}
    for message in messages or []:
        for call in _message_value(message, "tool_calls", []) or []:
            if call.get("name") == schema_name and call.get("id"):
                calls[call["id"]] = call.get("args") or {}
        call_id = _message_value(message, "tool_call_id")
        if call_id in calls:
            # A later successful tool acknowledgement replaces an earlier error;
            # never repair a stale rejection after that Output was admitted.
            results[call_id] = structured_output_acknowledgement_error(
                _message_value(message, "content", "") or "",
                _message_value(message, "status", "success"))
    return [{
        "tool_call_id": call_id, "arguments": arguments,
        "tool_error": results[call_id][:MAX_SCHEMA_REPAIR_CHARS],
    } for call_id, arguments in calls.items() if results.get(call_id) is not None]


def _relevant_checkpoint_feedback(messages, attempts):
    """Keep the exact rejected Output feedback, not evidence-body replay.

    Evidence bodies, model reasoning and raw patient records remain in their
    checkpoint/receipts. Replaying truncated copies buys no schema correctness
    and cannot authorize a clinical value that was not in the rejected Output.
    """
    rejected_ids = {attempt["tool_call_id"] for attempt in attempts}
    evidence = []
    for message in messages or []:
        content = _message_value(message, "content", "")
        if not isinstance(content, str) or not content:
            continue
        if _message_value(message, "tool_call_id") in rejected_ids:
            if content not in evidence:
                evidence.append(content[:MAX_SCHEMA_REPAIR_CHARS])
    return evidence[-MAX_SCHEMA_REPAIR_MESSAGES:]


def _error_locations(validation_error, output):
    rows = getattr(validation_error, "errors", lambda: [])()
    locations = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        location = tuple(row.get("loc") or ())
        locations.append(location)
        # Explicit evidence-handle defects are tool-contract errors too. Keep
        # their target citation without copying its source evidence prose.
        text = str(row.get("msg") or "").lower()
        input_value = row.get("input")
        if isinstance(input_value, dict) and "claim_id" in input_value:
            locations.extend((name, index) for name, value in output.items()
                             if name.endswith("_citations") and isinstance(value, list)
                             for index, citation in enumerate(value)
                             if isinstance(citation, dict)
                             and citation.get("claim_id") == input_value.get("claim_id"))
        elif "evidence" in text and "handle" in text:
            locations.extend((name, index) for name, value in output.items()
                         if name.endswith("_citations") and isinstance(value, list)
                         for index in range(len(value)))
    return locations


def citation_claim_id_occurrences(output):
    return [
        claim.get("claim_id") for name, claims in (output or {}).items()
        if (name.endswith("_citations") or name == "citations") and isinstance(claims, list)
        for claim in claims if isinstance(claim, dict) and isinstance(claim.get("claim_id"), str)
        and claim["claim_id"]
    ]


def citation_claim_ids(output):
    return set(citation_claim_id_occurrences(output))


def _is_pharmacy_output(output):
    return isinstance(output, dict) and (
        output.get("contract_id") == "TTBM-MDT-PHARMACY"
        or "pharmacy_assessment" in output)


def _cross_specialty_finding_path(output, path):
    return (_is_pharmacy_output(output)
            and len(path) >= 2 and path[0] == "pharmacy_assessment" and path[1] == "findings")


def _cross_specialty_safety_path(output, path):
    return (_is_pharmacy_output(output)
            and len(path) >= 2 and path[0] == "pharmacy_assessment"
            and path[1] == "eligibility_and_safety")


def _reference_claim_ids(output, path, local_ids, external_ids, check_external):
    if (check_external and _is_pharmacy_output(output)
            and not (_cross_specialty_finding_path(output, path)
                     or _cross_specialty_safety_path(output, path))):
        return local_ids
    return local_ids | external_ids if check_external else local_ids


def upstream_claim_ids(upstream_outputs):
    from core.clinical_output_admission import valid_clinical_output
    from core.specialist_output_hydration import iter_specialist_claim_collections

    occurrences = [
        claim.get("claim_id")
        for record in upstream_outputs or []
        if valid_clinical_output(record) and record.get("agent") != "oncology-pharmacy-specialist"
        for _, claims in iter_specialist_claim_collections(record.get("output") or {})
        for claim in claims
        if isinstance(claim, dict) and isinstance(claim.get("claim_id"), str)
        and claim["claim_id"]
    ]
    return {claim_id for claim_id in occurrences if occurrences.count(claim_id) == 1}


def dangling_evidence_references(output, upstream_outputs=None):
    """Enumerate invalid local references and, when supplied, external claim identities."""
    external_ids = upstream_claim_ids(upstream_outputs)
    check_external = upstream_outputs is not None
    local_ids = citation_claim_ids(output)
    rows = []

    def walk(value, path):
        if isinstance(value, dict):
            for key, child in value.items():
                walk(child, (*path, key))
        elif isinstance(value, list):
            if path and path[-1] in EVIDENCE_REFERENCE_KEYS:
                if check_external or not _cross_specialty_finding_path(output, path):
                    safety_path = _cross_specialty_safety_path(output, path)
                    known = _reference_claim_ids(
                        output, path, local_ids, external_ids, check_external)
                    unknown = list(dict.fromkeys(
                        item for item in value if isinstance(item, str) and item not in known
                        and (check_external or not safety_path or item.startswith("ph_"))))
                    if unknown:
                        rows.append({"path": ".".join(str(part) for part in path),
                                     "unknown_claim_ids": unknown})
            else:
                for index, child in enumerate(value):
                    walk(child, (*path, index))

    walk(output, ())
    return rows


def prune_rejected_unknown_evidence_references(output, recovery_error, upstream_outputs=None):
    validation_error = getattr(recovery_error, "validation_error", None)
    errors = getattr(validation_error, "errors", lambda: [])()
    if (not isinstance(output, dict) or not errors
            or any("unknown" not in str(row.get("msg") or "").lower()
                   or "claim_id" not in str(row.get("msg") or "").lower()
                   for row in errors)):
        return None
    dangling = dangling_evidence_references(output, upstream_outputs)
    if not dangling:
        return None
    from copy import deepcopy
    candidate = deepcopy(output)
    for row in dangling:
        path = tuple(int(part) if part.isdigit() else part
                     for part in row["path"].split("."))
        parent = candidate
        for part in path[:-1]:
            parent = parent[part]
        key = path[-1]
        unknown = set(row["unknown_claim_ids"])
        parent[key] = [item for item in parent[key]
                       if not (isinstance(item, str) and item in unknown)]
    return candidate


def clinical_completion_required(output, schema, source_options=None):
    """Identify clinical content that an immutable-list patch cannot create."""
    schema_name = getattr(schema, "__name__", "")
    if not isinstance(output, dict):
        return None
    if schema_name == "StablePharmacyRevisionOutput":
        metadata_fields = {"revision_note", "withdraw_claim_ids", "withdrawal_disclosure"}
        clinical_fields = set(getattr(schema, "model_fields", {})) - metadata_fields
        if not output.get("withdraw_claim_ids") and all(
                output.get(field) is None for field in clinical_fields):
            return ("Stable pharmacy revision requires clinical completion of an authorized "
                    "field update or claim withdrawal; formal schema repair cannot create either")
        return None
    if schema_name != "OncologyPharmacyOutput":
        return None
    assessment = output.get("pharmacy_assessment")
    if not isinstance(assessment, dict):
        return ("Pharmacy assessment has an invalid clinical container type; "
                "formal schema repair cannot reconstruct it")
    expected = {"current_medications", "neutrophils", "platelets", "renal_function",
                "hepatic_function", "prior_toxicity", "patient_preferences"}
    checks = assessment.get("fact_checks") or []
    if not isinstance(checks, list) or any(
            not isinstance(row, dict)
            or not isinstance(row.get("parameter"), str)
            or not row.get("parameter").strip()
            for row in checks):
        return ("Pharmacy fact_checks require seven named clinical parameters; "
                "formal schema repair cannot reconstruct malformed parameter entries")
    actual = {row["parameter"] for row in checks}
    if actual != expected or len(checks) != len(actual):
        return ("Pharmacy fact_checks require clinical completion of all seven parameters; "
                "formal schema repair cannot add, remove, or reorder those items")
    reviews = assessment.get("option_reviews")
    if (not isinstance(reviews, list) or not reviews
            or any(not isinstance(row, dict) for row in reviews)):
        return ("Pharmacy option_reviews require clinical completion against current source options; "
                "formal schema repair cannot create or reconstruct those items")
    if any(not isinstance(row.get("source_option_id"), str) or not row["source_option_id"]
           for row in reviews):
        return ("Pharmacy option identities require clinical completion; formal schema repair "
                "cannot reconstruct malformed option_reviews")
    declared = {row["source_option_id"] for row in reviews}
    for field in ("eligibility_and_safety", "monitoring_and_reassessment", "findings", "evidence_obligations"):
        rows = assessment.get(field, [])
        if not isinstance(rows, list):
            return (f"Pharmacy {field} requires clinical completion; formal schema repair "
                    "cannot reconstruct a malformed clinical container")
        for row in rows:
            if not isinstance(row, dict):
                return (f"Pharmacy {field} requires clinical completion; formal schema repair "
                        "cannot reconstruct malformed clinical rows")
            option_ids = row.get("option_ids", [])
            if (not isinstance(option_ids, list)
                    or any(not isinstance(item, str) or not item for item in option_ids)
                    or not set(option_ids).issubset(declared)):
                return ("Pharmacy option references require clinical completion against the declared "
                        "option_reviews; formal schema repair cannot rename option identities")
    if source_options:
        expected_ids = [row.get("option_id") for row in source_options
                        if isinstance(row, dict) and isinstance(row.get("option_id"), str)
                        and row.get("option_id")]
        if not expected_ids or len(expected_ids) != len(set(expected_ids)):
            raise SchemaContractValidationError(
                "Pharmacy clinical completion requires unique execution-owned source option IDs")
        if len(reviews) != len(expected_ids) or declared != set(expected_ids):
            return ("Pharmacy option_reviews require clinical completion against every execution-owned "
                    "source option; formal schema repair cannot infer missing option reviews")
        matrix = assessment.get("evidence_support_matrix")
        if not isinstance(matrix, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("option_ids"), list)
                or any(not isinstance(option_id, str) or not option_id
                       for option_id in row["option_ids"])
                for row in matrix):
            return ("Pharmacy evidence_support_matrix requires clinical completion against every "
                    "execution-owned source option; formal schema repair cannot reconstruct support rows")
        covered = {option_id for row in matrix for option_id in row["option_ids"]}
        if covered != set(expected_ids):
            return ("Pharmacy evidence_support_matrix requires clinical completion against every "
                    "execution-owned source option; formal schema repair cannot infer support coverage")
    return None


def _repair_scope_locations(locations, preserve_linked_fields=False):
    scoped = []
    for location in locations:
        if not location:
            return [()]
        first_index = next((index for index, part in enumerate(location)
                            if isinstance(part, int)), None)
        path = (location[:first_index] if first_index is not None
                else (location[0],) if preserve_linked_fields else location)
        if not path or not all(isinstance(part, str) for part in path):
            return [()]
        if path not in scoped:
            scoped.append(path)
    return scoped


def project_rejected_output_for_repair(output, validation_error, schema):
    """Keep exact error paths and referenced identities, not evidence prose.

    The complete rejected Output remains in its checkpoint. Evidence prose
    stays in exact receipts. Unknown error shapes retain the whole Output;
    no deterministic clinical value is inferred from a field name.
    """
    from copy import deepcopy
    if not isinstance(output, dict):
        return deepcopy(output)
    locations = _error_locations(validation_error, output)
    if not locations:
        return deepcopy(output)
    dangling = dangling_evidence_references(output)
    errors = getattr(validation_error, "errors", lambda: [])()
    if (all(not location for location in locations) and dangling and errors
            and all("unknown" in str(row.get("msg") or "").lower()
                    and "claim_id" in str(row.get("msg") or "").lower()
                    for row in errors)):
        locations = [tuple(int(part) if part.isdigit() else part
                           for part in row["path"].split("."))
                     for row in dangling]
    locations = _repair_scope_locations(locations, preserve_linked_fields=True)
    selected = {}
    for location in locations:
        if not location:
            # Model-level cross-field validators need the complete Output. An
            # arbitrary top-level omission would be clinical reconstruction.
            return deepcopy(output)
        source = output
        target = selected
        for part in location[:-1]:
            if not isinstance(source, dict) or part not in source:
                return deepcopy(output)
            source = source[part]
            target = target.setdefault(part, {})
        key = location[-1]
        if not isinstance(source, dict) or key not in source:
            return deepcopy(output)
        target[key] = deepcopy(source[key])
    for key, value in output.items():
        if key in {"payload_version", "contract_id", "contract_version",
                   "cns_penetrance_level"} or key.endswith("_citations") or key == "citations":
            selected[key] = deepcopy(value)
    for key, value in list(selected.items()):
        if isinstance(value, str) and len(value) > 8000:
            raise SchemaContractValidationError(
                "Rejected clinical text exceeds the bounded repair projection limit")
    def compact(value, key=None):
        if isinstance(value, dict):
            return {k: compact(v, k) for k, v in value.items()
                    if k not in {"source_core_summary", "verification_evidence",
                                 "tool_args_json", "tool_args", "raw_text"}}
        if isinstance(value, list):
            if len(value) > 32:
                raise SchemaContractValidationError(
                    "Rejected Output list exceeds the bounded repair projection limit")
            return [compact(item) for item in value]
        if isinstance(value, str) and key in {"reasoning", "rationale", "description"}:
            if len(value) > 4000:
                raise SchemaContractValidationError(
                    "Rejected clinical prose exceeds the bounded repair projection limit")
        if isinstance(value, str) and len(value) > 8000:
            raise SchemaContractValidationError(
                "Rejected clinical text exceeds the bounded repair projection limit")
        return value
    result = compact(selected)
    text = json.dumps(result, ensure_ascii=False)
    if len(text) > 80000:
        raise SchemaContractValidationError(
            "Rejected Output exceeds the bounded repair projection limit")
    return result


def schema_repair_output_context(output, validation_error, schema, *, tool_error,
                                 recovery_kind="checkpoint_rejected_output_schema_repair"):
    from copy import deepcopy
    is_projection = validation_error is not None
    rejected_output = (project_rejected_output_for_repair(output, validation_error, schema)
                       if is_projection else deepcopy(output))
    repairable_keys = None
    repairable_paths = None
    if is_projection and isinstance(output, dict):
        locations = _repair_scope_locations(_error_locations(validation_error, output))
        roots = {location[0] for location in locations if location}
        paths = {".".join(location) for location in locations if location}
        repairable_keys = sorted(roots) if roots else None
        repairable_paths = sorted(paths) if paths else None
    return {
        "recovery_kind": recovery_kind,
        "rejected_output": rejected_output,
        "rejected_output_is_projection": is_projection,
        "rejected_output_repairable_keys": repairable_keys,
        "rejected_output_repairable_paths": repairable_paths,
        "dangling_evidence_references": dangling_evidence_references(output),
        "tool_contract_error": str(tool_error)[:MAX_SCHEMA_REPAIR_CHARS],
        "recent_checkpoint_messages": [],
        "recovery_limit": (
            "Correct the actual rejected Output using only its existing values and "
            "the shown deterministic tool error. Return {'output': {...}} with the corrected "
            "fields. When rejected_output_repairable_paths is present, return only those paths; "
            "all other clinical objects are immutable. Omitted fields are restored exactly "
            "from the rejected Output. Do not "
            "create new evidence, clinical facts, options, claims or claims of execution. "
            "Preserve exact IDs, unknowns, clinical object list lengths, and list item "
            "identities. Return complete ordered list items. For a conditional/unresolved "
            "coverage item whose gap_ids is empty, you may link existing decision_gaps by "
            "their exact gap_id or remove gap_ids not declared in decision_gaps; do not "
            "create gap objects or other list items. dangling_evidence_references enumerates "
            "every invalid evidence_ids/rule_evidence_ids path in one pass. At those paths only, "
            "you may remove exactly the listed unknown IDs; preserve every valid ID and its order. "
            "evidence_ids/rule_evidence_ids accept declared citation claim_id values only, never "
            "finding_id, obligation_id, condition_id or receipt_id values. Pharmacy findings and "
            "safety rules may reference real upstream claim IDs. Those external IDs are preserved; "
            "only undeclared local ph_ IDs are listed for safety-rule pruning. Do not call "
            "tools or reconstruct omitted history."
        ),
    }


def schema_repair_checkpoint_context(messages, schema_name, *, schema=None, validation_error=None):
    """Use the latest rejected tool contract, not fabricated unavailable output."""
    attempts = rejected_output_attempts(messages, schema_name)
    if not attempts:
        return None
    latest = attempts[-1]
    evidence = _relevant_checkpoint_feedback(messages, attempts)
    context = schema_repair_output_context(
        latest["arguments"], validation_error, schema, tool_error=latest["tool_error"])
    context["recent_checkpoint_messages"] = evidence
    return context


def serialized_schema_repair_context(context):
    text = json.dumps(context, ensure_ascii=False)
    if len(text) > MAX_SCHEMA_REPAIR_RECORD_CHARS:
        raise SchemaContractValidationError(
            "Schema repair checkpoint context exceeds bounded record limit")
    return text


def repair_specialist_output(repaired, rejected, schema, *, projected=False, projection=None,
                             repairable_keys=None, repairable_paths=None, upstream_outputs=None):
    """Reconcile a scoped correction with the immutable rejected Output.

    Omitted fields and top-level fields outside an authoritative projection are
    restored exactly from the rejected Output; evidence citations cannot be
    rewritten by the repair model. Coverage items may link existing decision
    gaps or drop undeclared gap references, subject to schema validation. No
    Python clinical defaults or conclusions are added.
    """
    from copy import deepcopy
    if isinstance(repaired, SchemaRepairEnvelope):
        repaired = repaired.output
    elif isinstance(repaired, dict) and set(repaired) == {"output"} and isinstance(repaired["output"], dict):
        repaired = repaired["output"]
    if hasattr(repaired, "model_dump"):
        repaired = repaired.model_dump(exclude_unset=True)
    candidate = deepcopy(repaired) if isinstance(repaired, dict) else repaired
    if isinstance(candidate, dict) and isinstance(rejected, dict):
        authoritative_keys = (set(repairable_keys) if repairable_keys is not None
                              else set(projection) if projected and isinstance(projection, dict) else None)
        authoritative_paths = None
        if repairable_paths is not None:
            authoritative_paths = [
                tuple(path.split(".")) if isinstance(path, str) else tuple(path)
                for path in repairable_paths]
        systemic_assessment = rejected.get("systemic_assessment") or {}
        known_gap_ids = {
            row.get("gap_id") for row in systemic_assessment.get("decision_gaps") or []
            if isinstance(row, dict) and isinstance(row.get("gap_id"), str)}
        check_external = upstream_outputs is not None
        local_citation_ids = citation_claim_ids(rejected)
        external_citation_ids = upstream_claim_ids(upstream_outputs)

        def merge(repair_value, original_value, path=()):
            if authoritative_paths is not None and path:
                in_scope = any(
                    path[:len(allowed)] == allowed or allowed[:len(path)] == path
                    for allowed in authoritative_paths)
                if not in_scope:
                    if repair_value != original_value:
                        raise SchemaContractValidationError(
                            "Schema repair cannot modify a field outside "
                            + ".".join(str(part) for part in path))
                    return deepcopy(original_value)
            nested_citation = (len(path) >= 3
                               and path[0] in {"drug_safety_disclosures", "clinical_trial_options"}
                               and path[2] == "citation")
            if nested_citation:
                if repair_value != original_value:
                    raise SchemaContractValidationError(
                        "Schema repair cannot rewrite clinical citations at "
                        + ".".join(str(part) for part in path))
                return deepcopy(original_value)
            if isinstance(repair_value, list) and not isinstance(original_value, list):
                raise SchemaContractValidationError(
                    "Schema repair cannot add, remove, or replace a clinical list at "
                    + (".".join(str(part) for part in path) or "<root>"))
            if isinstance(original_value, list):
                field_name = path[-1] if path else None
                if (field_name in EVIDENCE_REFERENCE_KEYS and isinstance(repair_value, list)
                        and (check_external or not _cross_specialty_finding_path(rejected, path))):
                    safety_path = _cross_specialty_safety_path(rejected, path)
                    known_citation_ids = _reference_claim_ids(
                        rejected, path, local_citation_ids, external_citation_ids, check_external)
                    expected = [item for item in original_value
                                if isinstance(item, str) and (item in known_citation_ids
                                    or (not check_external and safety_path
                                        and not item.startswith("ph_")))]
                    if repair_value == expected and repair_value != original_value:
                        return deepcopy(repair_value)
                    if repair_value != original_value:
                        raise SchemaContractValidationError(
                            "Schema repair may only prune unknown evidence references at "
                            + ".".join(str(part) for part in path))
                if not isinstance(repair_value, list) or len(repair_value) != len(original_value):
                    raise SchemaContractValidationError(
                        "Schema repair cannot add, remove, or replace a clinical list at "
                        + (".".join(str(part) for part in path) or "<root>"))
                if any(not isinstance(original_item, (dict, list)) and repair_item != original_item
                       for repair_item, original_item in zip(repair_value, original_value)):
                    raise SchemaContractValidationError(
                        "Schema repair cannot add, remove, or replace a clinical list at "
                        + (".".join(str(part) for part in path) or "<root>"))
                merged_items = []
                for repair_item, original_item in zip(repair_value, original_value):
                    if isinstance(repair_item, dict) and isinstance(original_item, dict):
                        identity_keys = [key for key, value in original_item.items()
                                         if (key == "id" or (key.endswith("_id")
                                             and key not in {"claim_id", "evidence_id"}))
                                         and isinstance(value, (str, int))]
                        if identity_keys:
                            if any(repair_item.get(key) != original_item[key] for key in identity_keys):
                                raise SchemaContractValidationError(
                                    "Schema repair cannot reorder or mix identified clinical list items at "
                                    + ".".join(str(part) for part in (*path, len(merged_items))))
                        else:
                            natural_identity_keys = [
                                key for key in ("drug_name", "raw_drug_name", "name", "parameter")
                                if isinstance(original_item.get(key), str) and original_item[key]]
                            if any(repair_item.get(key) != original_item[key]
                                   for key in natural_identity_keys):
                                raise SchemaContractValidationError(
                                    "Schema repair cannot reorder or mix identified clinical list items at "
                                    + ".".join(str(part) for part in (*path, len(merged_items))))
                            if set(original_item) - set(repair_item):
                                raise SchemaContractValidationError(
                                    "Unidentified clinical list items must be returned in full at "
                                    + ".".join(str(part) for part in (*path, len(merged_items))))
                    merged_items.append(merge(repair_item, original_item, (*path, len(merged_items))))
                return merged_items
            if isinstance(repair_value, dict) and isinstance(original_value, dict):
                merged = deepcopy(repair_value)
                if "gap_ids" in merged and "gap_ids" not in original_value:
                    original_value = {**original_value, "gap_ids": []}
                for key, value in original_value.items():
                    if key not in merged:
                        merged[key] = deepcopy(value)
                        continue
                    valid_gap_ids = (
                        key == "gap_ids" and isinstance(merged[key], list)
                        and all(isinstance(item, str) and item for item in merged[key])
                        and len(set(merged[key])) == len(merged[key]))
                    gap_completion = (
                        key == "gap_ids" and value == [] and valid_gap_ids and bool(merged[key])
                        and original_value.get("status") in {"conditional", "unresolved"})
                    gap_pruning = (
                        key == "gap_ids" and valid_gap_ids and isinstance(value, list)
                        and all(isinstance(item, str) for item in value)
                        and bool(set(value) - known_gap_ids)
                        and set(merged[key]).issubset(set(value))
                        and set(merged[key]).issubset(known_gap_ids))
                    if (key == "gap_ids" and merged[key] != value
                            and not gap_completion and not gap_pruning):
                        raise SchemaContractValidationError(
                            "Schema repair cannot add, remove, or replace a clinical list at "
                            + ".".join(str(part) for part in (*path, key)))
                    if not gap_completion and not gap_pruning:
                        merged[key] = merge(merged[key], value, (*path, key))
                for key, value in list(merged.items()):
                    if key not in original_value and isinstance(value, (dict, list)):
                        merged[key] = merge(value, {} if isinstance(value, dict) else [], (*path, key))
                return merged
            return deepcopy(repair_value)

        for key, value in rejected.items():
            is_citations = (key.endswith("_citations") or key in {
                "citations", "surgical_rationale"})
            if is_citations or key not in candidate or (
                    authoritative_keys is not None and key not in authoritative_keys):
                candidate[key] = deepcopy(value)
            else:
                candidate[key] = merge(candidate[key], value, (key,))
        for key in list(candidate):
            is_citations = (key.endswith("_citations") or key in {
                "citations", "surgical_rationale"})
            if (key not in rejected and not is_citations
                    and (authoritative_keys is None or key in authoritative_keys)
                    and isinstance(candidate[key], (dict, list))):
                candidate[key] = merge(
                    candidate[key], {} if isinstance(candidate[key], dict) else [], (key,))
            if key not in rejected and (is_citations or (
                    authoritative_keys is not None and key not in authoritative_keys)):
                del candidate[key]
    try:
        return validate_specialist_output(candidate, schema)
    except SchemaContractValidationError as exc:
        exc.repair_candidate = candidate
        raise


def validate_specialist_output(output, schema):
    """Use the exact schema offered to this SA; never substitute a legacy reader."""
    from pydantic import ValidationError
    validator = getattr(schema, "model_validate", None)
    if not callable(validator):
        return output
    try:
        clean = validator(output)
    except ValidationError as exc:
        error = SchemaContractValidationError(str(exc))
        error.validation_error = exc
        raise error from exc
    except (ValueError, TypeError) as exc:
        raise SchemaContractValidationError(str(exc)) from exc
    return clean.model_dump() if hasattr(clean, "model_dump") else dict(clean)


def rejected_output_validation_error(messages, schema_name, schema):
    """Return a typed error only for the newest still-rejected Output call."""
    attempts = rejected_output_attempts(messages, schema_name)
    if not attempts:
        return None
    from core.structured_revision import confirmed_structured_outputs
    confirmed = confirmed_structured_outputs(messages)
    if confirmed:
        latest = attempts[-1]
        confirmed_id = confirmed[-1][0]
        confirmed_position = max((index for index, message in enumerate(messages)
                                  if _message_value(message, "tool_call_id") == confirmed_id), default=-1)
        attempt_position = max((index for index, message in enumerate(messages)
                                for call in (_message_value(message, "tool_calls", []) or [])
                                if call.get("id") == latest["tool_call_id"]), default=-1)
        if attempt_position < confirmed_position:
            return None
    try:
        validate_specialist_output(attempts[-1]["arguments"], schema)
    except SchemaContractValidationError as exc:
        return exc
    # A different validation passed: no formal repair is authorized.
    return None


def schema_only_recovery_requested(state):
    """Only an explicitly formal request may skip clinical agent continuation."""
    tasks = state.get("revision_tasks") or []
    return bool(tasks) and all(
        isinstance(task, dict) and (
            task.get("target_field") == "structured_output"
            or str(task.get("finding_id", "")).startswith("schema_repair_")
        ) for task in tasks)
