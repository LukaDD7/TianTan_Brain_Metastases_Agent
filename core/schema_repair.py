"""Bounded execution-only schema repair after DeepAgents reaches its limit.

This module extracts actual rejected Output arguments and deterministic tool
feedback from the already executed checkpoint. It never invents clinical fields
or treats a fallback completion as an approved clinical revision.
"""
from __future__ import annotations

import json


MAX_SCHEMA_REPAIR_MESSAGES = 12
MAX_SCHEMA_REPAIR_CHARS = 6000
MAX_SCHEMA_REPAIR_RECORD_CHARS = 120000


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
            results[call_id] = str(_message_value(message, "content", "") or "")
    return [{
        "tool_call_id": call_id, "arguments": arguments,
        "tool_error": results[call_id][:MAX_SCHEMA_REPAIR_CHARS],
    } for call_id, arguments in calls.items()
        if "Error:" in results.get(call_id, "") or "Failed" in results.get(call_id, "")]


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
    selected = {}
    serialized_input = json.dumps(output, ensure_ascii=False)
    if len(serialized_input) > 80000:
        # A large rejected artifact is retained only in its checkpoint. Never
        # select a few fields and pretend that is the complete clinical Output.
        raise SchemaContractValidationError(
            "Rejected Output exceeds the bounded repair projection limit")
    for location in locations:
        if not location:
            # Model-level cross-field validators need the complete Output. An
            # arbitrary top-level omission would be clinical reconstruction.
            return deepcopy(output)
        if not isinstance(location[0], str):
            return deepcopy(output)
        root = location[0]
        if root in output:
            selected[root] = deepcopy(output[root])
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


def schema_repair_checkpoint_context(messages, schema_name, *, schema=None, validation_error=None):
    """Use the latest rejected tool contract, not fabricated unavailable output."""
    attempts = rejected_output_attempts(messages, schema_name)
    if not attempts:
        return None
    latest = attempts[-1]
    evidence = _relevant_checkpoint_feedback(messages, attempts)
    if validation_error is not None:
        rejected_output = project_rejected_output_for_repair(
            latest["arguments"], validation_error, schema)
    else:
        rejected_output = latest["arguments"]
    return {
        "recovery_kind": "checkpoint_rejected_output_schema_repair",
        "rejected_output": rejected_output,
        "rejected_output_is_projection": validation_error is not None,
        "tool_contract_error": latest["tool_error"],
        "recent_checkpoint_messages": evidence,
        "recovery_limit": (
            "Correct the actual rejected Output using only its existing values and "
            "the shown deterministic tool error. Return a complete Output, not a fragment. "
            "Do not create new evidence, clinical "
            "facts, options, claims or claims of execution. Preserve exact IDs and "
            "unknowns. Do not call tools or reconstruct omitted history."
        ),
    }


def serialized_schema_repair_context(context):
    text = json.dumps(context, ensure_ascii=False)
    if len(text) > MAX_SCHEMA_REPAIR_RECORD_CHARS:
        raise SchemaContractValidationError(
            "Schema repair checkpoint context exceeds bounded record limit")
    return text


def repair_specialist_output(repaired, rejected, schema, *, projected=False):
    """Reconcile a scoped correction with the immutable rejected Output.

    Full payloads are validated directly. For an explicitly scoped projection,
    omitted fields are restored exactly; evidence citations cannot be rewritten
    by the repair model. No Python clinical defaults or conclusions are added.
    """
    from copy import deepcopy
    candidate = deepcopy(repaired) if isinstance(repaired, dict) else repaired
    if projected and isinstance(candidate, dict) and isinstance(rejected, dict):
        projected_keys = set(candidate)
        for key, value in rejected.items():
            if key.endswith("_citations") or key == "citations":
                candidate[key] = deepcopy(value)
            elif key not in projected_keys:
                candidate[key] = deepcopy(value)
    return validate_specialist_output(candidate, schema)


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
    confirmed = {call_id for call_id, _ in confirmed_structured_outputs(messages)}
    if confirmed:
        # An admitted Output ends this schema-repair lineage. Any subsequent
        # formal error belongs to a fresh generation, never the admitted one.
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
