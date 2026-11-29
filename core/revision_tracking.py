"""Execution checks for repair tasks; clinical closure belongs to the auditor."""
from copy import deepcopy

from core.clinical_output_admission import valid_clinical_output, valid_submitted_clinical_output
from core.evidence_receipts import digest
from core.specialist_output_hydration import iter_specialist_claim_collections
from skills.evidence_reliability.scripts.binding import is_patient_record_claim


# Human-readable explanations for machine binding-failure codes. The codes are
# transport identifiers, not clinical reasons; the SA needs to know what the
# check means in its own workflow vocabulary before it can act on the repair.
_BINDING_REASONS = {
    'missing_execution_handle':
        'The claim cites no executed evidence: no evidence_handle/evidence_receipt_id and no '
        'uniquely matching executed tool call. A claim cannot stand on the model\'s recollection.',
    'read_omitted_tool_body_then_cite_read_handle':
        'The claim cites a receipt whose tool body was omitted by transport; the full body must '
        'be read back with fetch_evidence_receipt before the claim can cite it.',
    'read_label_section_then_cite_returned_evidence_handle':
        'Label tools return section aliases; read the actual section via fetch_evidence_receipt '
        'and cite the read receipt\'s returned evidence_handle.',
    'retrieval_failure_is_not_clinical_evidence':
        'This receipt documents a failed retrieval with no readable label section. It cannot support '
        'a CitedClaim; disclose the failure in evidence_obligations, findings and limitations instead.',
    'read_truncated_passage_then_cite_read_handle':
        'The cited search hit is a truncated preview, not the full passage; read the full passage '
        'with fetch_evidence_receipt before citing it.',
    'claim_handle_owned_by_another_specialist':
        'The cited evidence handle belongs to another specialist\'s execution scope; re-execute '
        'or read the evidence within this specialist\'s own scope.',
    'parent_receipt_has_no_successful_evidence':
        'The read receipt\'s parent tool call did not return successful evidence; the underlying '
        'query must be re-executed successfully before reading and citing it.',
    'normalization_metadata_is_not_clinical_evidence':
        'Drug-name normalization is operational metadata, not clinical evidence. Do not read or '
        'query this receipt again; withdraw the unsupported claim and disclose the remaining '
        'source limitation instead.',
    'unknown_or_ambiguous_run_handle':
        'The cited run/owner handle does not resolve to exactly one receipt in this run; cite the '
        'receipt\'s exact handle from list_run_receipts instead.',
    'conflicting_execution_handles':
        'evidence_receipt_id and evidence_handle disagree; use the single exact handle returned by '
        'the executed read in this specialist scope for both fields.',
    'receipt_has_no_successful_evidence_body':
        'The cited receipt did not return a successful evidence body; it cannot license a claim.',
    'unknown_passage_handle':
        'The cited passage selector does not exist in that receipt; re-read the receipt and cite '
        'one of its actual hit/section handles.',
    'section_not_in_receipt':
        'The cited section alias is absent from that label receipt; use one of the receipt\'s '
        'returned section selectors.',
    'unknown_source_selector':
        'The cited source selector is not recognized for that receipt; cite a selector the '
        'receipt actually returned.',
    'choose_a_specific_passage_handle':
        'The receipt contains multiple passages; cite the specific hit selector instead of the '
        'generic receipt handle.',
    'read_a_label_section_then_use_its_read_handle':
        'A label section must be read via fetch_evidence_receipt and cited by the read receipt\'s '
        'returned evidence_handle, not by the section alias.',
    'read_remaining_section_before_citing_label_section':
        'Legacy whole-section requirement: the current contract binds the exact executed window. '
        'Continue only for a claim that explicitly needs whole-section coverage.',
}


def _migrate_window_citation_task(task):
    text = " ".join(str(task.get(key) or "") for key in (
        "finding_id", "description", "required_action", "instruction", "reason"))
    legacy = any(marker in text for marker in (
        "read_remaining_section_before_citing_label_section",
        "until continuation_offset is null",
        "Read complete label sections before citing",
        "被引用章节必须读完",
    ))
    if not legacy:
        return
    task["description"] = (
        "Legacy whole-section citation requirement migrated: the exact executed read window "
        "is eligible for binding; whole-section continuation is optional unless the claim needs it.")
    action = (
        "Bind the claim to the exact already-executed evidence_handle for the window that supports "
        "it. Do not reread old windows or complete the section merely to assemble a citation.")
    task["required_action"] = action
    if "instruction" in task:
        task["instruction"] = action
    if task.get("status") in {"pending", "unresolved"}:
        review = task.get("clinical_review")
        if isinstance(review, dict) and review.get("checked_revision") is not None:
            task.update(
                status="pending",
                baseline_output_id=review.get("checked_output_id"),
                baseline_revision=review["checked_revision"],
                superseded_clinical_review=deepcopy(review),
            )
            task.pop("clinical_review", None)
        else:
            task.update(status="pending", baseline_output_id=None, baseline_revision=-1)
        task.pop("checked_output_id", None)
        task.pop("checked_revision", None)
        task.pop("mechanical_failures", None)


def live_task_ledger(ledger):
    """Remove only explicit tombstones; malformed values must reach fail-closed validators."""
    return {key: task for key, task in (ledger or {}).items() if task is not None}


def open_tasks(ledger, owner=None):
    return [deepcopy(row) for row in live_task_ledger(ledger).values()
            if isinstance(row, dict) and row.get("status") not in {"resolved", "blocked"}
            and (owner is None or row.get("owner") == owner)]


def task_matches_output(task, record):
    review = task.get("clinical_review") or {}
    checked_output_id = task.get("checked_output_id") or review.get("checked_output_id")
    checked_revision = task.get("checked_revision")
    if checked_revision is None:
        checked_revision = review.get("checked_revision")
    output_id = record.get("output_id")
    revision = record.get("source_revision")
    if checked_output_id and output_id and checked_output_id != output_id:
        return False
    if checked_revision is not None and revision is not None and checked_revision != revision:
        return False
    return bool((checked_output_id and output_id and checked_output_id == output_id)
                or (checked_revision is not None and checked_revision == revision))


def contradictory_mechanical_closure(task):
    if not isinstance(task, dict):
        return False
    review = task.get("clinical_review")
    model_review = review.get("model_review") if isinstance(review, dict) else None
    return (
        task.get("status") == "resolved"
        and task.get("closure_policy") == "mechanical_absence"
        and task.get("current_workflow_finding_present") is False
        and isinstance(review, dict) and review.get("status") == "resolved"
        and isinstance(model_review, dict)
        and model_review.get("status") in {"unresolved", "blocked"}
    )


def _reopen_contradictory_mechanical_closure(task):
    if not contradictory_mechanical_closure(task):
        return
    _preserve_clinical_review(task)
    task.update(status="awaiting_clinical_review", mechanical_failures=[])
    task.pop("clinical_review", None)


def _migrate_binding_acceptance(task):
    finding_id = str(task.get("finding_id") or "")
    if not finding_id.startswith("binding_"):
        return
    checks = task.setdefault("acceptance_checks", [])
    if any(isinstance(check, dict) and check.get("kind") == "bound_claims"
           for check in checks):
        return
    claim_id = finding_id.removeprefix("binding_")
    if claim_id:
        checks.append({"kind": "bound_claims", "path": "", "claim_ids": [claim_id]})


def prepare_tasks(state, latest):
    ledger = deepcopy(state.get("sa_revision_tasks") or {})
    deleted = {key for key, task in ledger.items() if task is None}
    ledger = {key: task for key, task in ledger.items() if task is not None}
    for task in ledger.values():
        if str(task.get("finding_id") or "").startswith("binding_"):
            task["closure_policy"] = "mechanical_absence"
        _reopen_contradictory_mechanical_closure(task)
    records = {r["agent"]: r for r in latest}
    binding_claims = {
        (record.get("agent"), str(row.get("claim_id")))
        for record in latest
        for row in valid_binding_findings(record) or []
        if isinstance(row, dict) and row.get("claim_id")
    }
    for key, task in list(ledger.items()):
        if duplicate_receipt_workflow_finding(task, binding_claims):
            ledger.pop(key, None)
            deleted.add(key)
    requests = state.get("sa_revision_requests") or []
    agents = {r.get("agent") for r in requests}
    additions = [request for request in requests
                 if not duplicate_receipt_workflow_finding(request, binding_claims)]
    resolved_mechanical_observations = {
        key: _mechanical_observation(task, records.get(task.get("owner"), {}),
                                     state.get("workflow_validation") or {})
        for key, task in ledger.items()
        if isinstance(task, dict) and task.get("status") == "resolved"
        and task.get("closure_policy") == "mechanical_absence"
    }
    # An aggregate pharmacy envelope authorizes one new revision of its current
    # unresolved members. Without this expansion, an already reviewed task stays
    # bound to its rejected generation and never receives the later Output for
    # exact independent review. Awaiting submissions and blocked tasks retain
    # their identities; a clear resolved mechanical finding may only rebind to review.
    aggregate_repair_keys = set()
    for req in requests:
        if req.get("finding_id") != "pharmacy_current_findings":
            continue
        for task in open_tasks(ledger, req.get("agent")):
            if task.get("status") != "unresolved":
                continue
            aggregate_repair_keys.add(task["owner"] + ":" + task["finding_id"])
            additions.append({
                "agent": task["owner"], "finding_id": task["finding_id"],
                "reason": task.get("description"),
                "instruction": task.get("required_action") or task.get("description"),
                "target_field": task.get("target_field") or "",
                "acceptance_checks": task.get("acceptance_checks") or [],
                "closure_policy": task.get("closure_policy", "clinical_review"),
                "description": task.get("description"),
            })
    for record in latest:
        if record.get("agent") in agents and valid_clinical_output(record):
            for row in valid_binding_findings(record) or []:
                explanation = _BINDING_REASONS.get(row["reason"], row["reason"])
                additions.append({"agent": record["agent"], "finding_id": "binding_" + row["claim_id"],
                                  "reason": row["reason"], "instruction": row["recovery"] + " Source handle: " + str(row.get("source_handle")),
                                  "description": explanation, "evaluate_current": True,
                                  "closure_policy": "mechanical_absence",
                                  "target_field": row["claim_id"], "acceptance_checks": [
                                      {"kind": "bound_claims", "path": "", "claim_ids": [row["claim_id"]]}]})
    # A current workflow finding is a new observation, not a second execution
    # trigger. Include it whenever the agent is already being revised, or when
    # this owner has an existing open task (receipt recovery/reuse path).
    agents.update(task.get("owner") for task in open_tasks(ledger))
    for row in (state.get("workflow_validation") or {}).get("findings", []):
        if duplicate_receipt_workflow_finding(row, binding_claims):
            continue
        if row.get("owner") in agents:
            additions.append({**row, "agent": row["owner"], "reason": row["description"],
                              "instruction": row["repair_instruction"], "target_field": row["location"],
                              "evaluate_current": bool(row.get("evaluate_current"))})
    # Normalize only known legacy derivations. This runs even when there is no
    # new execution request, so an old checkpoint cannot bypass the migration.
    aggregate_key = "oncology-pharmacy-specialist:pharmacy_current_findings"
    if aggregate_key in ledger or aggregate_key in deleted:
        ledger.pop(aggregate_key, None)
        deleted.add(aggregate_key)
    for task in ledger.values():
        _migrate_window_citation_task(task)
        if str(task.get("finding_id") or "").startswith("binding_"):
            task["closure_policy"] = "mechanical_absence"
    for key, task in ledger.items():
        if task.get("owner") != "oncology-pharmacy-specialist":
            continue
        location = task.get("target_field") or ""
        if location == "evidence_support_matrix":
            task["target_field"] = "pharmacy_assessment.evidence_support_matrix"
            task["acceptance_checks"] = [{
                "kind": "matrix_option_coverage",
                "path": "pharmacy_assessment.evidence_support_matrix", "claim_ids": [],
            }]
        else:
            task["acceptance_checks"] = [check for check in task.get("acceptance_checks", [])
                                         if check.get("kind") != "matrix_option_coverage"]
    for req in additions:
        _migrate_window_citation_task(req)
        if req.get("finding_id") == "pharmacy_current_findings":
            # This aggregate is a routing envelope, not an independent clinical
            # defect. Its member findings own their checks and exact identities.
            continue
        owner = req.get("agent")
        if not owner:
            continue
        finding_id = req.get("finding_id") or "repair_" + digest([owner, req.get("reason"), req.get("instruction")])[:16]
        key = owner + ":" + finding_id
        prior = ledger.get(key, {})
        record = records.get(owner, {})
        if prior.get("status") == "resolved":
            same_output = task_matches_output(prior, record)
            if prior.get("closure_policy") == "mechanical_absence":
                present = resolved_mechanical_observations.get(key)
                if present is not True:
                    if present is False and not same_output and valid_clinical_output(record):
                        prior = deepcopy(prior)
                        prior["current_workflow_finding_present"] = False
                        _submit_mechanical_task(prior, record)
                        ledger[key] = prior
                    # A stale request, unknown observation or invalid Output cannot
                    # reopen an old mechanical closure or purchase a new revision.
                    continue
                current_mechanical_finding = True
            elif same_output and not isinstance(record.get("local_evidence_patch"), dict):
                continue
            else:
                current_mechanical_finding = False
            history = list(prior.get("superseded_clinical_reviews") or [])
            if prior.get("clinical_review"):
                history.append(deepcopy(prior["clinical_review"]))
            mechanical_supersession = same_output and prior.get("closure_policy") == "mechanical_absence"
            prior = {**prior,
                     "status": "unresolved" if mechanical_supersession else "pending",
                     "baseline_output_id": record.get("output_id"),
                     "baseline_revision": record.get("source_revision", -1),
                     "superseded_clinical_reviews": history}
            prior.pop("clinical_review", None)
            if mechanical_supersession:
                # Fresh deterministic evidence supersedes the old closure without
                # asking the auditor to write a conflicting verdict for the same generation.
                prior["mechanical_failures"] = ["Current mechanical workflow finding remains present"]
                prior["current_workflow_finding_present"] = True
            else:
                for field in ("checked_output_id", "checked_revision",
                              "mechanical_failures", "withdrawn_claim_ids"):
                    prior.pop(field, None)
        if prior.get("status") == "awaiting_clinical_review":
            # The exact submitted Output must be reviewed before another
            # generation can be purchased for the same finding.
            continue
        # Existing target identity is authoritative. Older ledgers left it
        # empty; never infer an output-wide matrix scope from an empty target
        # when the finding belongs to a specific claim/fact/obligation.
        target = prior.get("target_field") or req.get("target_field") or req.get("location") or ""
        if owner == "oncology-pharmacy-specialist" and target == "evidence_support_matrix":
            target = "pharmacy_assessment.evidence_support_matrix"
        checks = deepcopy(req.get("acceptance_checks") or [])
        if (owner == "oncology-pharmacy-specialist"
                and target == "pharmacy_assessment.evidence_support_matrix"):
            # Matrix coverage is one observed, output-wide defect. It is not an
            # implicit acceptance check on every unrelated citation/patient fact.
            checks.append({"kind": "matrix_option_coverage", "path": "pharmacy_assessment.evidence_support_matrix", "claim_ids": []})
        for check in prior.get("acceptance_checks", []):
            if (owner == "oncology-pharmacy-specialist"
                    and check.get("kind") == "matrix_option_coverage"
                    and target != "pharmacy_assessment.evidence_support_matrix"):
                # Older ledgers attached this global check to every pharmacy
                # task. Drop only that known stale derivation; a real matrix
                # finding retains it and remains mechanically unresolved.
                continue
            if check not in checks:
                checks.append(deepcopy(check))
        baseline_output_id = prior.get("baseline_output_id", record.get("output_id"))
        baseline_revision = prior.get("baseline_revision", record.get("source_revision", -1))
        if (prior.get("status") in {"pending", "unresolved"}
                and isinstance(prior.get("clinical_review"), dict)
                and prior["clinical_review"].get("checked_revision") is not None):
            # A deliberate new repair follows the reviewed generation, not the
            # initial SA baseline. Otherwise a rejected rev2 could be rebound
            # to rev4 as though every intermediate generation had been reviewed.
            baseline_output_id = prior["clinical_review"].get("checked_output_id")
            baseline_revision = prior["clinical_review"]["checked_revision"]
        if not prior and req.get("evaluate_current"):
            # Only a request built after the current physical rebind may opt
            # into a one-time mechanical submission check. Ordinary prepare/
            # evaluate replay stays bound to a genuinely new SA generation.
            baseline_output_id = None
            baseline_revision = -1
        ledger[key] = {**prior, "finding_id": finding_id, "owner": owner,
                       "target_field": target, "required_action": req.get("instruction") or req.get("reason", ""),
                       "description": req.get("description") or req.get("reason", ""),
                       "acceptance_checks": checks,
                       "closure_policy": req.get("closure_policy") or prior.get("closure_policy") or "clinical_review",
                       "status": ("unresolved" if key not in aggregate_repair_keys
                                  and prior.get("status") == "unresolved"
                                  and prior.get("closure_policy") == "mechanical_absence"
                                  and prior.get("current_workflow_finding_present") else "pending"),
                       "baseline_output_id": baseline_output_id,
                       "baseline_revision": baseline_revision,
                       "attempts": prior.get("attempts", 0)}
    for task in ledger.values():
        if isinstance(task, dict):
            _migrate_binding_acceptance(task)
    for key in deleted:
        if key not in ledger:
            ledger[key] = None
    return ledger


def _at_path(output, path):
    value = output
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _references_id(value, claim_id):
    if isinstance(value, dict):
        return any(_references_id(v, claim_id) for v in value.values())
    if isinstance(value, list):
        return any(_references_id(v, claim_id) for v in value)
    return value == claim_id


def duplicate_receipt_workflow_finding(row, binding_claims):
    owner = row.get("owner") or row.get("agent")
    if owner != "oncology-pharmacy-specialist":
        return False
    target = str(row.get("target_field") or row.get("location") or "")
    if not target.startswith("pharmacy_citations."):
        return False
    claim_id = target.removeprefix("pharmacy_citations.")
    return (owner, claim_id) in binding_claims and (
        row.get("kind") == "missing_evidence"
        or row.get("description") == "外部药学声明没有有效真实工具回执"
    )


def valid_binding_findings(record):
    findings = record.get("binding_findings")
    if not isinstance(findings, list):
        return None
    for row in findings:
        if not isinstance(row, dict) or any(
                not isinstance(row.get(field), str) or not row[field].strip()
                for field in ("claim_id", "reason", "recovery")):
            return None
        if (row.get("source_handle") is not None
                and not isinstance(row.get("source_handle"), str)):
            return None
    return findings


def pharmacy_mechanical_observation_valid(workflow_validation):
    if not isinstance(workflow_validation, dict):
        return False
    return not any(
        isinstance(row, dict)
        and row.get("owner") == "oncology-pharmacy-specialist"
        and row.get("kind") == "execution"
        and row.get("location") == "pharmacy_assessment"
        for row in workflow_validation.get("findings") or [])


def _mechanical_observation(task, record, workflow_validation):
    if not valid_clinical_output(record) or workflow_validation is None:
        return None
    finding_id = str(task.get("finding_id") or "")
    if str(finding_id).startswith("binding_"):
        findings = valid_binding_findings(record)
        if findings is None:
            return None
        claim_id = finding_id.removeprefix("binding_")
        return any(str(row.get("claim_id")) == claim_id
                   for row in findings if isinstance(row, dict))
    findings = [row for row in (workflow_validation or {}).get("findings") or []
                if isinstance(row, dict)]
    if (task.get("owner") == "oncology-pharmacy-specialist"
            and not pharmacy_mechanical_observation_valid(workflow_validation)):
        return None
    present = any((row.get("owner"), str(row.get("finding_id"))) == (task.get("owner"), finding_id)
                  for row in findings)
    if task.get("owner") == "oncology-pharmacy-specialist":
        return present
    return True if present else None


def _preserve_clinical_review(task):
    review = task.get("clinical_review")
    if review:
        history = list(task.get("superseded_clinical_reviews") or [])
        history.append(deepcopy(review))
        task["superseded_clinical_reviews"] = history


def _submit_mechanical_task(task, record):
    new_identity = (task.get("checked_output_id") != record.get("output_id")
                    or task.get("checked_revision") != record.get("source_revision"))
    if new_identity:
        _preserve_clinical_review(task)
        task.pop("legacy_withdrawal_reconciliation", None)
    attempts = task.get("attempts", 0)
    task.update(
        status="awaiting_clinical_review",
        checked_output_id=record.get("output_id"),
        checked_revision=record.get("source_revision"),
        mechanical_failures=[],
        attempts=attempts + 1 if new_identity else max(1, attempts),
    )


def _reopen_mechanical_task(task, record):
    _preserve_clinical_review(task)
    task.update(
        status="unresolved",
        baseline_output_id=record.get("output_id"),
        baseline_revision=record.get("source_revision", -1),
        checked_output_id=record.get("output_id"),
        checked_revision=record.get("source_revision"),
        mechanical_failures=["Current mechanical workflow finding remains present"],
        current_workflow_finding_present=True,
    )
    task.pop("clinical_review", None)


def reconcile_mechanical_resolution(task, resolution):
    if (task.get("closure_policy") != "mechanical_absence"
            or task.get("current_workflow_finding_present") is not False
            or resolution.get("resolution_source") == "deterministic_mechanical_absence"):
        return deepcopy(resolution)
    if resolution.get("status") != "resolved":
        return deepcopy(resolution)
    return {
        "owner": task.get("owner"), "finding_id": task.get("finding_id"),
        "status": "resolved",
        "rationale": (
            "Deterministic mechanical closure: the exact current valid Output no longer "
            f"contains finding {task.get('finding_id')}."
        ),
        "resolution_source": "deterministic_mechanical_absence",
        "model_review": deepcopy(resolution),
    }


def evaluate_tasks(ledger, latest, workflow_validation=None, attempt_keys=None):
    """A valid Output is a submission; current mechanical facts bound closure.

    Clinical findings still require exact independent review. A mechanical-absence
    finding is different: a fresh valid observation can reopen an old closure or
    submit an old open task for deterministic closure without buying a revision.
    """
    result = deepcopy(ledger or {})
    records = {r["agent"]: r for r in latest}
    for key, task in result.items():
        if not isinstance(task, dict):
            continue
        _migrate_binding_acceptance(task)
        _reopen_contradictory_mechanical_closure(task)
        record = records.get(task["owner"], {})
        legacy_identity = task.get("legacy_withdrawal_reconciliation")
        if legacy_identity and (
                not isinstance(legacy_identity, dict)
                or legacy_identity.get("checked_output_id") != record.get("output_id")
                or legacy_identity.get("checked_revision") != record.get("source_revision")):
            task.pop("legacy_withdrawal_reconciliation", None)
        disclosure_identity = task.get("withdrawal_disclosure_reconciliation")
        if disclosure_identity and (
                not isinstance(disclosure_identity, dict)
                or disclosure_identity.get("checked_output_id") != record.get("output_id")
                or disclosure_identity.get("checked_revision") != record.get("source_revision")):
            task.pop("withdrawal_disclosure_reconciliation", None)
            disclosure_identity = None
        disclosure_elements = None
        if disclosure_identity:
            if not valid_submitted_clinical_output(record):
                task.pop("withdrawal_disclosure_reconciliation", None)
                disclosure_identity = None
            else:
                from core.local_pharmacy_patch import (
                    _withdrawal_disclosure_elements, withdrawal_disclosure_visible,
                )
                disclosure_elements = _withdrawal_disclosure_elements(record["output"])
                claim_ids = disclosure_identity.get("claim_ids")
                if (not isinstance(claim_ids, list)
                        or disclosure_identity.get("disclosure_sha256") != digest(disclosure_elements)
                        or not all(isinstance(cid, str) and cid and withdrawal_disclosure_visible(
                            record["output"], cid, elements=disclosure_elements)
                                   for cid in claim_ids)):
                    task.pop("withdrawal_disclosure_reconciliation", None)
                    disclosure_identity = None
        reconciled_withdrawals = set((disclosure_identity or {}).get("claim_ids") or [])
        bound_claim_check = any(
            check.get("kind") == "bound_claims"
            for check in task.get("acceptance_checks") or []
            if isinstance(check, dict))
        same_record_identity = (
            task.get("checked_output_id") == record.get("output_id")
            and task.get("checked_revision") == record.get("source_revision"))
        withdrawal_reconciliation = (
            bound_claim_check
            and task.get("status") in {"resolved", "awaiting_clinical_review"}
            and same_record_identity
            and ("withdrawn_claim_ids" not in task
                 or (bool(task.get("withdrawn_claim_ids"))
                     and not reconciled_withdrawals.issuperset(task["withdrawn_claim_ids"]))))
        force_acceptance_evaluation = withdrawal_reconciliation
        legacy_withdrawal_check = False
        if task.get("closure_policy") == "mechanical_absence":
            present = _mechanical_observation(task, record, workflow_validation)
            if present is False:
                task["current_workflow_finding_present"] = False
                same_identity = (task.get("checked_output_id") == record.get("output_id")
                                 and task.get("checked_revision") == record.get("source_revision"))
                legacy_withdrawal_check = withdrawal_reconciliation
                if task.get("status") == "resolved" and same_identity and not withdrawal_reconciliation:
                    continue
                force_acceptance_evaluation = (
                    force_acceptance_evaluation or bool(task.get("acceptance_checks")))
                if not force_acceptance_evaluation:
                    _submit_mechanical_task(task, record)
                    continue
            if present is True:
                task["current_workflow_finding_present"] = True
                if task.get("status") == "resolved":
                    _reopen_mechanical_task(task, record)
                    continue
        if not force_acceptance_evaluation:
            if task.get("status") == "resolved" or record.get("source_revision", -1) <= task.get("baseline_revision", -1):
                continue
            reviewed_output_id = (task.get("clinical_review") or {}).get("checked_output_id")
            if reviewed_output_id:
                if task.get("status") == "blocked" and record.get("output_id") == reviewed_output_id:
                    continue
                if record.get("output_id") != reviewed_output_id and task.get("status") != "pending":
                    continue
            if task.get("checked_output_id") == record.get("output_id") and record.get("output_id"):
                continue
        failures = []
        withdrawn = []
        if record.get("status") != "success" or record.get("extraction_method") not in {"structured_response", "tool_calls", "direct_structured_completion"}:
            failures.append("No new successful structured output")
        output = record.get("output") or {}
        if not valid_clinical_output(record) or not isinstance(output, dict):
            output = {}
        elif (record.get("agent") == "oncology-pharmacy-specialist"
              and not isinstance(output.get("pharmacy_assessment"), dict)):
            output = {**output, "pharmacy_assessment": {}}
        for check in task.get("acceptance_checks", []):
            kind = check.get("kind")
            value = _at_path(output, check.get("path", ""))
            if kind == "nonempty_field":
                if not value:
                    failures.append("Missing required field: " + check.get("path", ""))
            elif kind == "matrix_option_coverage":
                expected = {r["source_option_id"] for r in (output.get("pharmacy_assessment") or {}).get("option_reviews", [])}
                covered = {oid for row in value or [] for oid in row.get("option_ids", [])}
                if not value or not expected.issubset(covered):
                    failures.append("Evidence matrix missing current options: " + ", ".join(sorted(expected - covered)))
                from skills_sa.oncology_pharmacy_sa.scripts.review_contract import matrix_gaps
                failures.extend(matrix_gaps(latest, value or []))
            elif kind == "bound_claims":
                claims = {c.get("claim_id"): c for _, rows in iter_specialist_claim_collections(output)
                          for c in rows if isinstance(c, dict)}
                failed_ids = {f.get("claim_id") for f in valid_binding_findings(record) or []}
                for cid in check.get("claim_ids", []):
                    if cid not in claims:
                        withdrawn.append(cid)
                        if _references_id(output, cid):
                            failures.append("Withdrawn claim is still referenced by the Output: " + cid)
                    elif ((not is_patient_record_claim(claims[cid])
                           and not claims[cid].get("evidence_handle")) or cid in failed_ids):
                        failures.append("Claim lacks a valid executed read/source binding: " + cid)
            else:
                failures.append("Unknown acceptance check: " + str(kind))
        if withdrawn:
            from core.local_pharmacy_patch import (
                _withdrawal_disclosure_elements, withdrawal_disclosure_visible,
            )
            if disclosure_elements is None:
                disclosure_elements = _withdrawal_disclosure_elements(output)
            for cid in sorted(set(withdrawn)):
                if not withdrawal_disclosure_visible(output, cid, elements=disclosure_elements):
                    failures.append(
                        f"withdrawal_disclosure_required:{cid}; restore the exact claim ID or "
                        "disclose its withdrawal in a separate local_rejected_alternatives entry")
        same_identity = (task.get("checked_output_id") == record.get("output_id")
                         and task.get("checked_revision") == record.get("source_revision"))
        if withdrawn and not failures:
            task["withdrawal_disclosure_reconciliation"] = {
                "checked_output_id": record.get("output_id"),
                "checked_revision": record.get("source_revision"),
                "claim_ids": sorted(set(withdrawn)),
                "disclosure_sha256": digest(disclosure_elements),
            }
        else:
            task.pop("withdrawal_disclosure_reconciliation", None)
        if task.get("status") == "resolved":
            _preserve_clinical_review(task)
            if legacy_withdrawal_check and same_identity:
                task["legacy_withdrawal_reconciliation"] = {
                    "checked_output_id": record.get("output_id"),
                    "checked_revision": record.get("source_revision"),
                }
        attempts = task.get("attempts", 0)
        charged_attempt = attempt_keys is None or key in attempt_keys
        updated_attempts = attempts
        if charged_attempt:
            updated_attempts = attempts + 1 if not same_identity else max(1, attempts)
        task.update(status="unresolved" if failures else "awaiting_clinical_review",
                    mechanical_failures=failures, checked_output_id=record.get("output_id"),
                    withdrawn_claim_ids=sorted(set(withdrawn)),
                    checked_revision=record.get("source_revision"),
                    attempts=updated_attempts)
    return result


def apply_audit_resolutions(ledger, resolutions):
    result = deepcopy(ledger or {})
    for resolution in resolutions or []:
        key = str(resolution.get("owner")) + ":" + str(resolution.get("finding_id"))
        task = result.get(key)
        if not task or not resolution.get("rationale"):
            continue
        resolution = reconcile_mechanical_resolution(task, resolution)
        status = resolution.get("status")
        if status == "resolved" and (task.get("status") != "awaiting_clinical_review" or (
                task.get("closure_policy") == "mechanical_absence"
                and task.get("current_workflow_finding_present"))):
            continue
        if status in {"resolved", "unresolved", "blocked"}:
            review = {**deepcopy(resolution), "checked_output_id": task.get("checked_output_id"),
                      "checked_revision": task.get("checked_revision")}
            task.update(status=status, clinical_review=review)
            task.pop("legacy_withdrawal_reconciliation", None)
    return result


def source_repair_requests(findings, citations, latest):
    """Route only unambiguous, unchanged source claims to their source owner."""
    from schemas.pharmacy import ClinicalAuditFinding
    source_claims = {
        (r.get("agent"), c.get("claim_id")): c for r in latest
        if valid_clinical_output(r)
        for _, values in iter_specialist_claim_collections(r["output"])
        for c in values if isinstance(c, dict) and c.get("claim_id")}
    by_id = {c.get("claim_id"): c for c in citations if c.get("claim_id")}
    requests = []
    for raw in findings:
        try:
            row = ClinicalAuditFinding.model_validate(raw)
        except ValueError:
            continue
        if row.severity != "major":
            continue
        owner = row.owner
        semantic = (row.kind in {"source_plan", "missing_evidence"} or
                    row.semantic_support in {"partial", "unsupported"} or row.patient_applicability == "not_applicable")
        linked = [by_id.get(cid) for cid in row.evidence_ids]
        if semantic and row.kind not in {"report_expression", "execution"} and linked and all(linked):
            unchanged = all(c.get("claim") == source_claims.get((c.get("source_agent"), c.get("source_claim_id") or c.get("claim_id")), {}).get("claim")
                            and c.get("evidence_level") == source_claims.get((c.get("source_agent"), c.get("source_claim_id") or c.get("claim_id")), {}).get("evidence_level") for c in linked)
            owners = {c.get("source_agent") for c in linked}
            if unchanged and len(owners) == 1 and str(next(iter(owners), "")).endswith("-specialist"):
                owner = next(iter(owners))
        if owner.endswith("-specialist"):
            requests.append({"agent": owner, "finding_id": row.finding_id, "reported_owner": row.owner,
                             "reason": row.description, "severity": "clinical_audit", "target_field": row.location,
                             "instruction": row.repair_instruction, "acceptance_checks": []})
    return requests
