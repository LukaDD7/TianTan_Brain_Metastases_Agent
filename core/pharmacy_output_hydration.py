"""Deterministic hydration of pharmacy execution-owned output fields."""
from copy import deepcopy
import json
import re
from types import SimpleNamespace
import unicodedata

from core.evidence_receipts import validate_receipt
from core.pharmacy_execution_ledger import (
    LABEL_TOOLS, build_pharmacy_execution_ledger, execution_body_present,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills.evidence_reliability.scripts.identity import SECTION_ALIASES, drug_key, route_key
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
    PHARMACY_AGENT,
    _execution_receipt_matches,
    _has_non_drug_hold_monitoring_label,
    _is_non_drug_hold_monitoring,
    _target_names,
)


FAILED = {"error", "no_hits", "metadata_only"}
BLOCKED = "blocked_by_policy"
UNKNOWN_ROUTES = {"", "unknown", "未知", "不详", "未明确", "未记录", "n/a", "none"}
DRUG_CLASS_COMPONENT_KEYS = {
    "platinum": {"carboplatin", "cisplatin", "oxaliplatin"},
}
COMBINATION_SEPARATOR_RE = re.compile(r"\s*(?:/|±|\+|＋)\s*")


def _object(value):
    try:
        result = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def _options(source_options):
    rows = list(source_options or ())
    table = {}
    for option in rows:
        option_id = option.get("option_id") if isinstance(option, dict) else None
        if not isinstance(option_id, str) or not option_id or option_id in table:
            raise ValueError("invalid_or_duplicate_source_option_id")
        table[option_id] = option
    return table


def _selected_options(option_ids, table, *, location):
    unknown = [option_id for option_id in option_ids if option_id not in table]
    if unknown:
        raise ValueError(f"unknown_source_option:{location}:{','.join(unknown)}")
    selected = []
    seen = set()
    for option_id in option_ids:
        if option_id not in seen:
            selected.append(table[option_id])
            seen.add(option_id)
    return selected


def _component_names(option_ids, table, location):
    names = []
    seen = set()
    for option in _selected_options(option_ids, table, location=location):
        for component in option.get("components") or []:
            name = component.get("drug_name") if isinstance(component, dict) else None
            if not isinstance(name, str) or not name:
                raise ValueError(f"invalid_source_component:{location}:{option['option_id']}")
            if name not in seen:
                names.append(name)
                seen.add(name)
    return names


def _name_keys(value):
    keys = {}
    names = [value]
    for part in COMBINATION_SEPARATOR_RE.split(str(value or "")):
        if part and part != value:
            names.append(part)
    for value in names:
        qualifiers = re.findall(r"[（(]([^()（）]*)[）)]", str(value or ""))
        base = re.sub(r"\s*[（(][^()（）]*[）)]", "", str(value or "")).strip()
        base_key, base_recognized = drug_key(base)
        if base_recognized and any(
                qualifier_recognized and qualifier_key != base_key
                for qualifier_key, qualifier_recognized in (
                    drug_key(qualifier.strip()) for qualifier in qualifiers)):
            raise ValueError("conflicting_drug_name_identities:" + str(value))
        for name in _target_names(value):
            key, recognized = drug_key(name)
            if key:
                keys[key] = keys.get(key, False) or recognized
    return keys


def _patient_parameter_monitoring(obligation):
    if obligation.get("purpose") != "monitoring":
        return False
    label = re.sub(r"\s+", "", str(obligation.get("drug_or_regimen") or "")).casefold()
    parameter_label = re.sub(r"[（(][^()（）]*[）)]", "", label)
    return parameter_label in {"给药前安全参数核验", "安全参数核验"}


def _has_visible_fact_ref(value):
    return isinstance(value, str) and any(
        not char.isspace() and unicodedata.category(char) != "Cf"
        for char in value)


def _external_interaction_reconciliation_error(obligation, external_key, rows):
    matches = [
        (index, row) for index, row in enumerate(rows or [])
        if isinstance(row, dict) and external_key in _name_keys(row.get("drug_name"))
    ]
    requirements = {
        "component_kind=drug": lambda row: row.get("component_kind", "drug") == "drug",
        "status=current|recent|held": lambda row: row.get("status") in {"current", "recent", "held"},
        "nonblank_fact_ref": lambda row: _has_visible_fact_ref(row.get("fact_ref")),
    }
    per_row = [
        f"row{index}:" + "|".join(
            name for name, satisfied in requirements.items() if not satisfied(row))
        for index, row in matches
    ]
    unmet = ["matching_drug_name"] if not matches else per_row
    return (
        "external_interaction_medication_not_reconciled:"
        + str(obligation.get("obligation_id"))
        + "; target=" + str(obligation.get("drug_or_regimen"))
        + "; option_ids=" + json.dumps(obligation.get("option_ids") or [])
        + "; required medication_reconciliation: drug_name identity=" + external_key
        + ", component_kind=drug, status=current|recent|held, nonblank fact_ref"
        + "; unmet=" + ";".join(unmet)
    )


def _obligation_metadata(obligation, table, upstream_outputs, medication_reconciliation=None):
    selected = _selected_options(
        obligation.get("option_ids") or [], table,
        location=f"evidence_obligations.{obligation.get('obligation_id')}")
    task = SimpleNamespace(**{
        **obligation,
        "canonical_drug": None,
        "expected_route": None,
        "jurisdiction": None,
        "regimen_components": [],
        "required_sections": [],
    })
    if _is_non_drug_hold_monitoring(task, upstream_outputs):
        return [], None, None
    if _has_non_drug_hold_monitoring_label(task):
        raise ValueError(
            "non_drug_hold_monitoring_requires_hold_options:"
            + str(obligation.get("obligation_id")))
    if _patient_parameter_monitoring(obligation):
        return [], None, None
    targets = _name_keys(obligation.get("drug_or_regimen"))
    source_keys = set()
    for option in table.values():
        for component in option.get("components") or []:
            name = component.get("drug_name") if isinstance(component, dict) else None
            if isinstance(name, str):
                source_keys.update(_name_keys(name))
    required_keys = {key for key, recognized in targets.items()
                     if key not in DRUG_CLASS_COMPONENT_KEYS
                     and (recognized or key in source_keys)}
    class_groups = [DRUG_CLASS_COMPONENT_KEYS[key] for key in targets
                    if key in DRUG_CLASS_COMPONENT_KEYS]
    match_keys = required_keys | set().union(*class_groups)
    matched = []
    matched_target_keys = set()
    for option in selected:
        for component in option.get("components") or []:
            name = component.get("drug_name") if isinstance(component, dict) else None
            if not isinstance(name, str) or not name:
                continue
            keys = set(_name_keys(name))
            common = match_keys & keys
            if common:
                matched.append(component)
                matched_target_keys.update(common)

    missing = required_keys - matched_target_keys
    unsatisfied_class_keys = set().union(*(
        group for group in class_groups if not group & matched_target_keys))
    selected_ids = {option["option_id"] for option in selected}
    unselected_keys = set()
    for option_id, option in table.items():
        if option_id in selected_ids:
            continue
        for component in option.get("components") or []:
            name = component.get("drug_name") if isinstance(component, dict) else None
            if isinstance(name, str):
                unselected_keys.update(_name_keys(name))
    missing_or_unsatisfied = missing | unsatisfied_class_keys
    combination = bool(COMBINATION_SEPARATOR_RE.search(str(obligation.get("drug_or_regimen"))))
    if (not matched and obligation.get("purpose") == "interaction" and selected
            and not combination and len(targets) == 1):
        external_key = next(iter(targets))
        reconciled = any(
            isinstance(row, dict)
            and row.get("component_kind", "drug") == "drug"
            and row.get("status") in {"current", "recent", "held"}
            and _has_visible_fact_ref(row.get("fact_ref"))
            and external_key in _name_keys(row.get("drug_name"))
            for row in medication_reconciliation or [])
        if reconciled:
            return [], external_key, None
        raise ValueError(_external_interaction_reconciliation_error(
            obligation, external_key, medication_reconciliation))
    if (missing_or_unsatisfied & unselected_keys
            and (combination or not matched)):
        raise ValueError(
            f"obligation_component_belongs_to_unselected_option:{obligation.get('obligation_id')}")
    if not matched:
        raise ValueError(f"obligation_has_no_selected_source_component:{obligation.get('obligation_id')}")
    if combination and missing_or_unsatisfied:
        raise ValueError(f"incomplete_combination_in_selected_options:{obligation.get('obligation_id')}")

    names = []
    seen = set()
    routes = set()
    for component in matched:
        name = component["drug_name"]
        if name not in seen:
            names.append(name)
            seen.add(name)
        route = route_key(component.get("route"))
        if route not in UNKNOWN_ROUTES:
            routes.add(route)
    expected_route = next(iter(routes)) if len(routes) == 1 else None
    raw_names = {
        component.get("raw_drug_name").strip() for component in matched
        if isinstance(component.get("raw_drug_name"), str)
        and component.get("raw_drug_name").strip()
    }
    canonical_drug = next(iter(matched_target_keys)) if len(matched_target_keys) == 1 else None
    if len(matched_target_keys) == 1 and len(raw_names) == 1:
        raw_name = next(iter(raw_names))
        raw_key, raw_recognized = drug_key(raw_name)
        same_component_identity = all(
            component_recognized and component_key == raw_key
            for component_key, component_recognized in (
                drug_key(component["drug_name"]) for component in matched))
        if (raw_recognized and same_component_identity
                and not COMBINATION_SEPARATOR_RE.search(raw_name)):
            canonical_drug = raw_name
    return names, canonical_drug, expected_route


def _jurisdiction(value):
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    if re.fullmatch(r"US(?:\s*\([^)]*\))?", value, flags=re.IGNORECASE):
        return "US"
    return value


def _matching_attempts(task, attempts, rows, upstream_outputs):
    return [(attempt, rows[attempt["receipt_id"]]) for attempt in attempts
            if _execution_receipt_matches(task, rows[attempt["receipt_id"]], upstream_outputs)]


def _canonical_section(value):
    return SECTION_ALIASES.get(value, value)


def _label_sections(body):
    sections = body.get("safety_sections")
    if not isinstance(sections, dict):
        return {}
    return {_canonical_section(str(name)): text for name, text in sections.items()
            if isinstance(text, str) and text}


def _continuation_pending(value):
    if isinstance(value, dict):
        if (value.get("truncated") or value.get("read_required")
                or value.get("next_read") or value.get("continuation_offset") is not None):
            return True
        return any(_continuation_pending(item) for item in value.values())
    if isinstance(value, list):
        return any(_continuation_pending(item) for item in value)
    return False


def _raw_body_complete(attempt, row, reads):
    selected = [read for read in reads if not read["source_selector"]]
    successful = [read for read in selected if read["status"] == "success" and read["chars"]]
    if not successful or len(successful) != len(selected):
        return False
    if attempt["covered_ranges"].get("") != [[0, len(row["result_json"])]]:
        return False
    terminal = max(successful, key=lambda read: read["offset"] + read["chars"])
    return not (terminal["read_required"] or terminal["truncated"]
                or terminal["continuation_offset"] is not None or terminal["next_read"])


def _section_complete(attempt, body, reads, section):
    text = _label_sections(body).get(section)
    if not text:
        return False
    key = "section:" + section
    if attempt["covered_ranges"].get(key) != [[0, len(text)]]:
        return False
    selected = [read for read in reads
                if read["source_selector"].startswith("section:")
                and _canonical_section(read["source_selector"].split(":", 1)[1]) == section]
    successful = [read for read in selected if read["status"] == "success" and read["chars"]]
    if not successful or len(successful) != len(selected):
        return False
    terminal = max(successful, key=lambda read: read["offset"] + read["chars"])
    return not (terminal["read_required"] or terminal["truncated"]
                or terminal["continuation_offset"] is not None or terminal["next_read"])


def _execution_shape(matches, reads_by_parent):
    required = set()
    complete = bool(matches)
    has_body = False
    for attempt, row in matches:
        body = _object(row.get("result_json"))
        reads = reads_by_parent.get(row["receipt_id"], [])
        if row["tool_name"] in LABEL_TOOLS:
            sections = _label_sections(body)
            has_body = has_body or execution_body_present(row, body)
            observed = set(attempt["observed_sections"])
            requested = set(attempt["required_sections"])
            required.update(observed & requested if requested else observed)
            needed = requested or observed
            if (body.get("status") != "success"
                    or body.get("retrieval_status") != "content_available"
                    or not sections or not needed):
                complete = False
                continue
            for section in needed:
                if not _section_complete(attempt, body, reads, section):
                    complete = False
        else:
            successful = (body.get("status") == "success"
                          and body.get("retrieval_status") not in FAILED | {"partial_content"})
            body_present = execution_body_present(row, body)
            has_body = has_body or body_present
            if (not successful or not body_present or _continuation_pending(body)
                    or not _raw_body_complete(attempt, row, reads)):
                complete = False
    return sorted(required), has_body, complete


def _receipt_ids(matches, reads_by_parent, context):
    handoff = context.get("evidence_handoff_version") == "1.0.0"
    values = []
    for attempt, row in matches:
        values.append(attempt["receipt_handle"] if handoff else row["receipt_id"])
        for read in reads_by_parent.get(row["receipt_id"], []):
            values.append(read["evidence_handle"] if handoff else read["receipt_id"])
    return values


def _status(matches, has_body, complete):
    if not matches:
        return "not_attempted"
    statuses = [attempt["status"] for attempt, _ in matches]
    if all(status == BLOCKED for status in statuses):
        return BLOCKED
    if all(status in FAILED for status in statuses):
        return "attempted_failed"
    if (not has_body and all(
            status in FAILED | {BLOCKED, "success", "partial"} for status in statuses)):
        return "attempted_failed"
    if any(status in FAILED | {BLOCKED} for status in statuses):
        return "partial_content"
    return "fulfilled" if has_body and complete else "partial_content"


def _contract_findings(hydrated, upstream_outputs, receipts, context, pharmacy_scope):
    from schemas.v6_expert_schemas import OncologyPharmacyOutput
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import validate_review
    try:
        OncologyPharmacyOutput.model_validate(hydrated)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"pharmacy_output_schema_validation_failed: {exc}") from exc
    assessment = hydrated["pharmacy_assessment"]
    record = {
        "agent": PHARMACY_AGENT,
        "output_id": pharmacy_scope + "/0",
        "source_revision": 0,
        "review_context_sha256": assessment.get("source_context_sha256"),
        "status": "success",
        "extraction_method": "structured_response",
        "output": hydrated,
    }
    upstream = [row for row in upstream_outputs if row.get("agent") != PHARMACY_AGENT]
    try:
        result = validate_review("", [*upstream, record], receipts, context)
        return {finding["location"] for finding in result["findings"]
                if finding["location"].startswith("evidence_obligations.")}
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("pharmacy_contract_validation_failed") from exc


def _obligation_clinical_identity(row):
    drug_parts = [part for part in COMBINATION_SEPARATOR_RE.split(
        str(row.get("drug_or_regimen") or "")) if part]
    drug_keys = set()
    for part in drug_parts:
        drug_keys.update(_name_keys(part))
    return (
        tuple(sorted(str(option_id) for option_id in row.get("option_ids") or [])),
        tuple(sorted(drug_keys)),
        str(row.get("purpose") or ""),
    )


def _obligation_rows(output, *, location):
    assessment = (output or {}).get("pharmacy_assessment") or {}
    rows = assessment.get("evidence_obligations") or []
    identities = []
    for row in rows:
        obligation_id = row.get("obligation_id") if isinstance(row, dict) else None
        if not isinstance(obligation_id, str) or not obligation_id.strip():
            raise ValueError("invalid_pharmacy_obligation_id:" + location)
        identities.append(obligation_id)
    duplicates = sorted({value for value in identities if identities.count(value) > 1})
    if duplicates:
        raise ValueError(
            "duplicate_pharmacy_obligation_id:" + location + ":" + ",".join(duplicates))
    return dict(zip(identities, rows))


def reject_new_unattempted_obligations(prior_output, candidate_output):
    prior_assessment = (prior_output or {}).get("pharmacy_assessment") or {}
    if not isinstance(prior_assessment.get("evidence_obligations"), list):
        return
    prior = {
        obligation_id: _obligation_clinical_identity(row)
        for obligation_id, row in _obligation_rows(
            prior_output, location="prior").items()
    }
    candidate = _obligation_rows(candidate_output, location="candidate")
    introduced = sorted(
        obligation_id
        for obligation_id, row in candidate.items()
        if row.get("status") == "not_attempted"
        and prior.get(obligation_id) != _obligation_clinical_identity(row)
    )
    if introduced:
        raise ValueError(
            "revision_introduces_unexecuted_obligations:" + ",".join(introduced))


def validate_obligation_withdrawals(prior_output, candidate_output, *, authorized,
                                    upstream_outputs, source_options):
    from core.local_pharmacy_patch import (
        disclosed_withdrawal_ids, require_complete_withdrawal_disclosure,
    )
    prior_assessment = (prior_output or {}).get("pharmacy_assessment") or {}
    candidate_assessment = (candidate_output or {}).get("pharmacy_assessment") or {}
    prior = _obligation_rows(prior_output, location="prior")
    current = _obligation_rows(candidate_output, location="candidate")
    removed = sorted(set(prior) - set(current))

    def complete_disclosure(output, obligation_id, *, explicit_next_step=False,
                            require_reason=True):
        assessment = (output or {}).get("pharmacy_assessment") or {}
        return require_complete_withdrawal_disclosure({
            "pharmacy_assessment": {"limitations": assessment.get("limitations") or ""},
        }, obligation_id, require_explicit_next_step=explicit_next_step,
            require_reason=require_reason)["complete"]

    historical = disclosed_withdrawal_ids(prior_assessment.get("limitations") or "")
    for obligation_id in historical:
        explicit_next_step = complete_disclosure(
            prior_output, obligation_id, explicit_next_step=True, require_reason=False)
        require_reason = not explicit_next_step or complete_disclosure(
            prior_output, obligation_id, explicit_next_step=explicit_next_step,
            require_reason=True)
        if not complete_disclosure(
                candidate_output, obligation_id, explicit_next_step=explicit_next_step,
                require_reason=require_reason):
            raise ValueError("withdrawal_disclosure_must_remain_visible:" + obligation_id)

    if not removed:
        return
    if not authorized:
        raise ValueError(
            "evidence_obligation_withdrawal_requires_output_wide_scope:" + ",".join(removed))
    if upstream_outputs is None or source_options is None:
        raise ValueError("evidence_obligation_withdrawal_requires_hydration_context")
    table = _options(source_options)
    for obligation_id in removed:
        try:
            _obligation_metadata(
                prior[obligation_id], table, upstream_outputs,
                prior_assessment.get("medication_reconciliation"))
        except ValueError as exc:
            if str(exc) != "obligation_has_no_selected_source_component:" + obligation_id:
                raise ValueError(
                    "evidence_obligation_withdrawal_requires_unmatched_source_component:"
                    + obligation_id) from exc
        else:
            raise ValueError(
                "evidence_obligation_withdrawal_requires_unmatched_source_component:"
                + obligation_id)


def hydrate_pharmacy_output(output, *, upstream_outputs, source_options, receipts,
                            context, pharmacy_scope, require_complete_matrix=True,
                            validate_contract=True) -> dict:
    """Hydrate mechanical fields without changing clinical text or source hash."""
    hydrated = deepcopy(output)
    assessment = hydrated["pharmacy_assessment"]
    table = _options(source_options)
    for index, row in enumerate(assessment.get("evidence_support_matrix") or []):
        row["component_names"] = _component_names(
            row.get("option_ids") or [], table, f"evidence_support_matrix.{index}")
    if require_complete_matrix:
        expected_option_ids = set(table)
        covered_option_ids = {
            option_id
            for row in assessment.get("evidence_support_matrix") or []
            for option_id in row.get("option_ids") or []
        }
        missing_option_ids = sorted(expected_option_ids - covered_option_ids)
        if missing_option_ids:
            raise ValueError(
                "evidence_support_matrix_missing_options:" + ",".join(missing_option_ids))

    ledger = build_pharmacy_execution_ledger(receipts, context, pharmacy_scope)
    rows = {row["receipt_id"]: row for row in receipts or ()
            if isinstance(row, dict) and validate_receipt(row, context)}
    reads_by_parent = {}
    for read in ledger["reads"]:
        reads_by_parent.setdefault(read["parent_receipt_id"], []).append(read)

    structural_errors = []
    unattempted = []
    for obligation in assessment.get("evidence_obligations") or []:
        try:
            components, canonical_drug, expected_route = _obligation_metadata(
                obligation, table, upstream_outputs,
                assessment.get("medication_reconciliation"))
        except ValueError as exc:
            structural_errors.append(str(exc))
            continue
        obligation.update({
            "canonical_drug": canonical_drug,
            "expected_route": expected_route,
            "jurisdiction": None,
            "regimen_components": components,
            "required_sections": [],
            "receipt_ids": [],
        })
        task = SimpleNamespace(**obligation)
        matches = _matching_attempts(task, ledger["attempts"], rows, upstream_outputs)
        jurisdictions = {}
        for attempt, row in matches:
            if row["tool_name"] not in LABEL_TOOLS:
                continue
            body = _object(row.get("result_json"))
            if "no_hits" in {body.get("status"), body.get("retrieval_status")}:
                continue
            identity = body.get("identity") or {}
            value = _jurisdiction(identity.get("jurisdiction"))
            if value:
                jurisdictions[value.casefold()] = value
        if len(jurisdictions) > 1:
            raise ValueError(f"conflicting_label_jurisdictions:{obligation.get('obligation_id')}")
        obligation["jurisdiction"] = next(iter(jurisdictions.values()), None)
        task = SimpleNamespace(**obligation)
        matches = _matching_attempts(task, ledger["attempts"], rows, upstream_outputs)
        required, has_body, complete = _execution_shape(matches, reads_by_parent)
        obligation["required_sections"] = required
        obligation["receipt_ids"] = _receipt_ids(matches, reads_by_parent, context)
        obligation["status"] = _status(matches, has_body, complete)
        if obligation["status"] == "not_attempted":
            unattempted.append("obligation_not_attempted:" + str(
                obligation.get("obligation_id")))
    if structural_errors:
        raise ValueError(";".join([*structural_errors, *unattempted]))

    if not validate_contract:
        return hydrated
    findings = _contract_findings(
        hydrated, upstream_outputs, receipts, context, pharmacy_scope)
    for obligation in assessment.get("evidence_obligations") or []:
        location = "evidence_obligations." + str(obligation.get("obligation_id"))
        if obligation["status"] == "fulfilled" and location in findings:
            obligation["status"] = "partial_content"
    return hydrated
