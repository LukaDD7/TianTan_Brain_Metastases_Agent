"""Bounded clinical review of exact submitted source-repair Outputs.

This is a separate graph path from final-report holistic/claim auditing. It
must run after mechanical submission and before pharmacy/preflight can create
another repair generation. It never computes report EGR/SCR or invents closure.
"""
import hashlib
import json
from copy import deepcopy

from langchain_core.messages import HumanMessage, SystemMessage

from core.audit_identity import (
    REVIEW_IDENTITY_REPAIR_SUFFIX,
    RevisionResolutionBatchOutput,
    revision_review_input,
    revision_review_prompt,
    revision_review_system_prompt,
    submitted_review_identity,
    validate_revision_review_batch,
)
from core.revision_context import MAX_SUBMITTED_REVIEW_BATCH_CHARS
from core.revision_tracking import (
    _reopen_mechanical_task, apply_audit_resolutions, contradictory_mechanical_closure,
    evaluate_tasks, live_task_ledger, open_tasks, pharmacy_mechanical_observation_valid,
    reconcile_mechanical_resolution, valid_binding_findings,
)
from core.clinical_output_admission import valid_clinical_output, valid_submitted_clinical_output


SUBMITTED_REVIEW_EXECUTION_RETRY_BUDGET = 1


def submitted_review_execution_recovery(state):
    """Bounded transport recovery, never a clinical repair authorization.

    The per-call transport retry wrapper has already run. Only its recorded
    retryable transport failure permits one fresh graph-level review attempt;
    malformed projections, schemas, identities and verdict conflicts stop.
    """
    review = (state.get("audit_result") or {}).get("submitted_revision_review") or {}
    recorded_attempt = state.get("submitted_revision_review_retry_count", 0) or 0
    recovery = state.get("submitted_revision_review_recovery") or {}
    if (not isinstance(recorded_attempt, int) or isinstance(recorded_attempt, bool)
            or recorded_attempt < 0):
        return {"action": "stop", "attempt": recorded_attempt,
                "budget": SUBMITTED_REVIEW_EXECUTION_RETRY_BUDGET}
    attempt = 0
    pending_ids = {
        (task.get("owner"), task.get("finding_id"), task.get("checked_output_id"),
         task.get("checked_revision"))
        for task in (state.get("sa_revision_tasks") or {}).values()
        if isinstance(task, dict) and task.get("status") == "awaiting_clinical_review"
    } if isinstance(state.get("sa_revision_tasks"), dict) else set()
    consumed_ids = {
        (identity.get("owner"), identity.get("finding_id"),
         identity.get("checked_output_id"), identity.get("checked_revision"))
        for identity in recovery.get("submission_identities") or []
        if isinstance(identity, dict)
    }
    if recorded_attempt and consumed_ids and not pending_ids:
        # Retain exhaustion metadata when all reviewed generations have closed;
        # a new SA generation resets only when it actually reaches this node.
        consumed_ids = set()
    # The counter is graph history, not a global allowance. A later negative
    # clinical verdict and fresh SA generation has its own transport budget.
    # Never include an exhausted old generation in a new generation's retry.
    attempt = recorded_attempt if consumed_ids & pending_ids else 0
    exhausted_ids = consumed_ids & pending_ids if recorded_attempt else set()
    if (not isinstance(attempt, int) or isinstance(attempt, bool) or attempt < 0
            or not isinstance(review, dict) or review.get("status") != "incomplete"):
        return {"action": "stop", "attempt": attempt,
                "budget": SUBMITTED_REVIEW_EXECUTION_RETRY_BUDGET}
    if (any("history is malformed or inconsistent" in error
            for error in review.get("errors") or [] if isinstance(error, str))
            or any("conflicts with an already adjudicated exact generation" in error
                   for error in review.get("errors") or [] if isinstance(error, str))):
        # A later transport failure cannot erase a retained history defect and
        # turn the next successful attempt into a clean clinical review.
        return {"action": "stop", "attempt": attempt,
                "budget": SUBMITTED_REVIEW_EXECUTION_RETRY_BUDGET}
    receipts = review.get("audit_request_receipts")
    retryable = isinstance(receipts, list)
    current_ids = set()
    if retryable:
        for receipt in receipts:
            if (not isinstance(receipt, dict)
                    or receipt.get("status") not in {"complete", "incomplete"}):
                retryable = False
                break
            identities = receipt.get("reviewed_submission_identities")
            if not isinstance(identities, list) or any(
                    not _valid_submission_identity(identity) for identity in identities):
                retryable = False
                break
            if receipt.get("status") == "complete":
                if receipt.get("retryable_transport_failure") is True:
                    retryable = False
                    break
                continue
            if receipt.get("retryable_transport_failure") is not True:
                retryable = False
                break
            current_ids.update(
                (identity["owner"], identity["finding_id"],
                 identity["checked_output_id"], identity["checked_revision"])
                for identity in identities)
    if not current_ids:
        retryable = False
    elif not isinstance(state.get("sa_revision_tasks"), dict):
        retryable = False
    else:
        # Recovery must cover the entire awaited ledger, not merely the batches
        # that returned transport receipts. Otherwise a mixed transport/schema
        # failure can silently drop an unreviewed submission on resume.
        for task in state["sa_revision_tasks"].values():
            if not isinstance(task, dict) or not _valid_submission_identity(task):
                retryable = False
                break
            if task.get("status") != "awaiting_clinical_review":
                continue
            identity = (task.get("owner"), task.get("finding_id"),
                        task.get("checked_output_id"), task.get("checked_revision"))
            previous_verdict = next((
                row for row in (review.get("revision_resolutions") or [])
                if isinstance(row, dict) and submitted_review_identity(row) == submitted_review_identity(task)
            ), None)
            if identity in current_ids:
                # This exact generation already has a transport-failed receipt;
                # the resumed node must retry it, unless its own budget is spent.
                if identity in exhausted_ids:
                    retryable = False
                    break
                continue
            if previous_verdict is not None:
                # A successful earlier batch can be repeated idempotently on the
                # single resume; its retained verdict is still immutable.
                continue
            retryable = False
            break
    action = ("retry" if retryable and attempt < SUBMITTED_REVIEW_EXECUTION_RETRY_BUDGET
              else "stop")
    return {"action": action, "attempt": attempt,
            # Record only transport-failed exact generations. Successful or
            # uncovered submissions do not consume a retry on this attempt.
            "submission_identities": [{
                "owner": owner, "finding_id": finding_id,
                "checked_output_id": output_id, "checked_revision": revision,
            } for owner, finding_id, output_id, revision in sorted(current_ids)],
            "budget": SUBMITTED_REVIEW_EXECUTION_RETRY_BUDGET}


def submitted_tasks(state):
    return [task for task in open_tasks(state.get("sa_revision_tasks"))
            if task.get("status") == "awaiting_clinical_review"]


def _reviewed_submission_identities(tasks):
    return [{
        "owner": task["owner"], "finding_id": task["finding_id"],
        "checked_output_id": task.get("checked_output_id"),
        "checked_revision": task.get("checked_revision"),
    } for task in tasks]


def _pharmacy_citation_target_exists(task, record):
    target_field = task.get("target_field")
    prefix = "pharmacy_citations."
    if not isinstance(target_field, str) or not target_field.startswith(prefix):
        return False
    claim_id = target_field.removeprefix(prefix)
    return bool(claim_id) and any(
        isinstance(claim, dict) and claim.get("claim_id") == claim_id
        for claim in (record.get("output") or {}).get("pharmacy_citations") or [])


def _pharmacy_revision_context(state, tasks, latest):
    from core.revision_context import submitted_clinical_observation
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
        PHARMACY_AGENT, source_context,
    )
    stale = [task for task in tasks
             if task.get("owner") == PHARMACY_AGENT
             and task.get("target_field") == "source_context_sha256"]
    if not stale:
        return {}
    baselines = {(task.get("baseline_output_id"), task.get("baseline_revision"))
                 for task in stale}
    if len(baselines) != 1:
        raise ValueError("Stale pharmacy review requires one exact baseline generation")
    current = latest.get(PHARMACY_AGENT) or {}
    prior = next((record for record in reversed(state.get("sa_outputs") or [])
                  if isinstance(record, dict)
                  and record.get("agent") == PHARMACY_AGENT
                  and record.get("output_id") == stale[0].get("baseline_output_id")
                  and record.get("source_revision") == stale[0].get("baseline_revision")), None)
    if prior is None:
        raise ValueError("Stale pharmacy review requires its exact baseline Output")
    prior_output = submitted_clinical_observation(prior.get("output") or {})
    current_output = submitted_clinical_observation(current.get("output") or {})
    differences = []
    prior_assessment = prior_output.get("pharmacy_assessment") or {}
    current_assessment = current_output.get("pharmacy_assessment") or {}
    for field in sorted(set(prior_assessment) | set(current_assessment)):
        if prior_assessment.get(field) != current_assessment.get(field):
            differences.append({"field": "pharmacy_assessment." + field,
                                "prior": prior_assessment.get(field),
                                "current": current_assessment.get(field)})
    prior_claims = {row.get("claim_id"): row for row in prior_output.get("pharmacy_citations") or []}
    current_claims = {row.get("claim_id"): row for row in current_output.get("pharmacy_citations") or []}
    for claim_id in sorted(set(prior_claims) | set(current_claims)):
        if prior_claims.get(claim_id) != current_claims.get(claim_id):
            differences.append({"field": "pharmacy_citations." + str(claim_id),
                                "prior": prior_claims.get(claim_id),
                                "current": current_claims.get(claim_id)})
    return {PHARMACY_AGENT: {
        "purpose": "Reassess stale pharmacy conclusions against the current upstream; identical resubmission is not evidence of applicability.",
        "finding_ids": [task["finding_id"] for task in stale],
        "current_upstream": source_context(
            list(latest.values()), state.get("patient_input", "")),
        "prior_pharmacy_output": prior_output,
        "current_pharmacy_output": current_output,
        "prior_identity": {"output_id": prior.get("output_id"),
                           "source_revision": prior.get("source_revision")},
        "current_identity": {"output_id": current.get("output_id"),
                             "source_revision": current.get("source_revision")},
        "declared_stable_revision": deepcopy(current.get("stable_revision") or {}),
        "clinical_differences": differences,
    }}


def _task_source_reviewable(task, latest):
    owner = task.get("owner")
    if not valid_submitted_clinical_output(latest.get(owner) or {}):
        return False
    if owner == "oncology-pharmacy-specialist":
        return all(valid_submitted_clinical_output(record) for agent, record in latest.items()
                   if agent != owner)
    return True


def _reject_unreviewable_source(task, record, review_ledger):
    was_resolved = task.get("status") == "resolved"
    if was_resolved:
        _reopen_mechanical_task(task, record)
    failure = "Current source output is unavailable or failed exact specialist schema validation"
    failures = list(task.get("mechanical_failures") or [])
    if failure not in failures:
        failures.append(failure)
    task.update(status="unresolved", current_workflow_finding_present=True,
                mechanical_failures=failures)
    task.pop("withdrawal_disclosure_reconciliation", None)
    task.pop("legacy_withdrawal_reconciliation", None)
    review_ledger[f"{task['owner']}:{task['finding_id']}"] = deepcopy(task)


def review_submitted_revisions(state, *, auditor_config, invoke,
                               previous_receipts=None, transport_classifier=None):
    """Return a fail-closed ledger update and full request/transport receipts.

    ``previous_receipts`` is the receipt append-only ledger already in state.
    It lets a resumed node attempt use a fresh batch ID. The caller passes the
    full append-only receipt ledger and receives a delta with new receipts;
    the audit merge appends that delta exactly once.
    """
    latest = {}
    for record in state.get("sa_outputs") or []:
        if (isinstance(record, dict) and isinstance(record.get("agent"), str)
                and record["agent"].strip()):
            latest[record["agent"]] = record
    review_ledger = deepcopy(state.get("sa_revision_tasks") or {})
    mechanical_tasks = [task for task in review_ledger.values()
                        if isinstance(task, dict)
                        and task.get("closure_policy") == "mechanical_absence"]
    fresh_workflow_validation = None
    pharmacy_valid = _task_source_reviewable(
        {"owner": "oncology-pharmacy-specialist"}, latest)
    if pharmacy_valid and any(task.get("owner") == "oncology-pharmacy-specialist"
                              and not str(task.get("finding_id") or "").startswith("binding_")
                              for task in mechanical_tasks):
        from core.evidence_policy import current_context, evidence_context
        from skills_sa.oncology_pharmacy_sa.scripts.review_contract import validate_review
        with evidence_context(state.get("run_contract_context") or current_context()):
            fresh_workflow_validation = validate_review(
                state.get("patient_input", ""), list(latest.values()),
                state.get("evidence_receipts") or [], current_context())
    if fresh_workflow_validation is not None or any(
            str(task.get("finding_id") or "").startswith("binding_")
            for task in mechanical_tasks) or any(
            isinstance(task, dict) and any(
                check.get("kind") == "bound_claims"
                for check in task.get("acceptance_checks") or []
                if isinstance(check, dict))
            for task in review_ledger.values()):
        # Reconcile the full mechanical ledger before choosing this review's
        # submissions. A resolved old task can reopen; an absent old finding can
        # join this exact review. Unknown/invalid observations change neither.
        review_ledger = evaluate_tasks(
            review_ledger, list(latest.values()), fresh_workflow_validation or {})
    for task in review_ledger.values():
        if not isinstance(task, dict) or _task_source_reviewable(task, latest):
            continue
        if task.get("status") == "resolved" or valid_clinical_output(
                latest.get(task.get("owner")) or {}):
            _reject_unreviewable_source(task, latest.get(task.get("owner")) or {}, review_ledger)
    deterministic_resolutions = []
    deterministic_tasks = []
    for task in open_tasks(review_ledger):
        record = latest.get(task.get("owner")) or {}
        is_binding = str(task.get("finding_id") or "").startswith("binding_")
        observed = (valid_clinical_output(record)
                    and valid_binding_findings(record) is not None) if is_binding else (
                        task.get("owner") == "oncology-pharmacy-specialist"
                        and pharmacy_valid and pharmacy_mechanical_observation_valid(
                            fresh_workflow_validation))
        mechanically_absent = (
            observed and task.get("status") == "awaiting_clinical_review"
            and task.get("closure_policy") == "mechanical_absence"
            and task.get("current_workflow_finding_present") is False
            and not task.get("mechanical_failures")
            and not task.get("withdrawn_claim_ids")
            and not task.get("legacy_withdrawal_reconciliation"))
        persistent_patient_quote = (
            not is_binding and not task.get("acceptance_checks")
            and _pharmacy_citation_target_exists(task, record))
        if mechanically_absent and (is_binding or persistent_patient_quote):
            deterministic_resolutions.append({
                **_submission_identity(task),
                "status": "resolved",
                "rationale": (
                    "Deterministic mechanical closure: the exact current valid Output no longer "
                    f"contains finding {task.get('finding_id')}."
                ),
                "resolution_source": "deterministic_mechanical_absence",
            })
            deterministic_tasks.append(deepcopy(task))
    if deterministic_resolutions:
        review_ledger = apply_audit_resolutions(review_ledger, deterministic_resolutions)
    tasks = [task for task in open_tasks(review_ledger)
             if task.get("status") == "awaiting_clinical_review"]
    legacy_review_identities = {
        submitted_review_identity(task) for task in tasks
        if isinstance(task.get("legacy_withdrawal_reconciliation"), dict)
        and task["legacy_withdrawal_reconciliation"].get("checked_output_id")
        == task.get("checked_output_id")
        and task["legacy_withdrawal_reconciliation"].get("checked_revision")
        == task.get("checked_revision")}
    for task in tasks:
        if task.get("closure_policy") != "mechanical_absence":
            continue
        is_binding = str(task.get("finding_id") or "").startswith("binding_")
        record = latest.get(task.get("owner")) or {}
        observed = (valid_clinical_output(record)
                    and valid_binding_findings(record) is not None) if is_binding else (
                        task.get("owner") == "oncology-pharmacy-specialist"
                        and pharmacy_valid and pharmacy_mechanical_observation_valid(
                            fresh_workflow_validation))
        if not observed:
            task["current_workflow_finding_present"] = True
            review_ledger[f"{task['owner']}:{task['finding_id']}"] = deepcopy(task)
    result = {
        "status": ("complete" if deterministic_resolutions else "not_required") if not tasks else "incomplete",
        "expected_task_identities": [(task["owner"], task["finding_id"]) for task in tasks],
        "reviewed_submission_identities": _reviewed_submission_identities(deterministic_tasks),
        "revision_resolutions": deepcopy(deterministic_resolutions),
        "audit_request_receipts": [],
        "errors": [],
        **({"workflow_validation": fresh_workflow_validation}
           if fresh_workflow_validation is not None else {}),
        "sa_revision_tasks": review_ledger,
        "_mechanical_reconciled_sa_revision_tasks": deepcopy(review_ledger),
        "_pre_review_sa_revision_tasks": deepcopy(state.get("sa_revision_tasks") or {}),
    }
    if not tasks:
        return result

    try:
        batches = revision_review_input(
            list(latest.values()), tasks,
            supplemental_context=_pharmacy_revision_context(state, tasks, latest))
    except Exception as exc:
        result["errors"].append(f"Submitted revision projection failed: {type(exc).__name__}: {exc}")
        return result
    if [submitted_review_identity(task) for batch in batches for task in batch['tasks']] != [
            submitted_review_identity(task) for task in tasks]:
        raise ValueError("Submitted review batch identities must cover every exact task generation once in order")

    complete = True
    reviewed_tasks = []
    receipt_offset = len(previous_receipts or [])
    for batch_index, batch in enumerate(batches):
        batch_tasks = batch['tasks']
        expected = [(task["owner"], task["finding_id"]) for task in batch_tasks]
        receipt = {
            "receipt_version": "1.0.0",
            "batch_id": f"submitted_revision_review_{receipt_offset + batch_index + 1:03d}",
            "output_contract": "RevisionResolutionBatchOutput",
            "status": "incomplete",
            "expected_task_identities": expected,
            "reviewed_submission_identities": _reviewed_submission_identities(batch_tasks),
        }
        result["audit_request_receipts"].append(receipt)

        def request(repair=False):
            system_prompt = revision_review_system_prompt()
            human_prompt = revision_review_prompt(batch)
            if repair:
                human_prompt += REVIEW_IDENTITY_REPAIR_SUFFIX
            if len(human_prompt) > MAX_SUBMITTED_REVIEW_BATCH_CHARS:
                raise ValueError(
                    f"Submitted review prompt exceeds {MAX_SUBMITTED_REVIEW_BATCH_CHARS} chars; "
                    "no over-limit request may be sent"
                )
            messages = [SystemMessage(content=system_prompt), HumanMessage(content=human_prompt)]
            receipt["repair_messages" if repair else "messages"] = [{
                "role": "system" if isinstance(message, SystemMessage) else "human",
                "content": message.content,
                "content_sha256": hashlib.sha256(message.content.encode()).hexdigest(),
            } for message in messages]
            response = invoke(
                auditor_config["model"].with_structured_output(
                    RevisionResolutionBatchOutput, include_raw=True).invoke,
                messages, node_label="node_submitted_revision_review",
            )
            raw = response.get("raw") if isinstance(response, dict) else None
            metadata = getattr(raw, "response_metadata", {}) or {}
            receipt["repair_response_metadata" if repair else "response_metadata"] = {
                "finish_reason": metadata.get("finish_reason"),
                "model_name": metadata.get("model_name"),
                "response_id": metadata.get("id"),
                "token_usage": getattr(raw, "usage_metadata", {}) or metadata.get("token_usage", {}),
                "tool_call_count": len(getattr(raw, "tool_calls", []) or []),
                "invalid_tool_call_count": len(getattr(raw, "invalid_tool_calls", []) or []),
            }
            if not isinstance(response, dict) or response.get("parsing_error") is not None:
                raise ValueError(f"Structured revision-review parsing failed: {response.get('parsing_error')}")
            return response["parsed"]

        try:
            try:
                resolutions = validate_revision_review_batch(request(), batch_tasks)
            except (ValueError, TypeError, KeyError) as exc:
                receipt["initial_identity_error"] = str(exc)
                receipt["identity_repair_attempted"] = True
                resolutions = validate_revision_review_batch(request(repair=True), batch_tasks)
            resolutions = [reconcile_mechanical_resolution(task, resolution)
                           for task, resolution in zip(batch_tasks, resolutions)]
            for task, resolution in zip(batch_tasks, resolutions):
                if submitted_review_identity(task) in legacy_review_identities:
                    resolution["legacy_withdrawal_reconciliation"] = True
            if len(resolutions) != len(expected):
                raise ValueError(f"Incomplete submitted-revision review: expected={expected}")
            if any(not _valid_submission_identity(identity)
                   for identity in _reviewed_submission_identities(batch_tasks)):
                raise ValueError("Submitted resolution lacks exact source-generation identity")
            result["revision_resolutions"].extend([
                {**resolution, **identity}
                for resolution, identity in zip(
                    resolutions, _reviewed_submission_identities(batch_tasks))
            ])
            reviewed_tasks.extend(batch_tasks)
            receipt["status"] = "complete"
        except Exception as exc:
            complete = False
            receipt["error"] = f"{type(exc).__name__}: {exc}"
            # The graph supplies the same exception-type classifier as the
            # full-report audit. Error text alone can contain model-authored
            # "timeout" or "429" and must not authorize execution recovery.
            if transport_classifier is not None:
                receipt["retryable_transport_failure"] = bool(transport_classifier(exc))
            result["errors"].append(f"Submitted-revision review incomplete for {expected}: {receipt['error']}")

    result["expected_task_identities"] = [(task["owner"], task["finding_id"]) for task in tasks]
    result["reviewed_submission_identities"] = _reviewed_submission_identities(
        [*deterministic_tasks, *reviewed_tasks])
    if complete and len(result["revision_resolutions"]) == len(deterministic_tasks) + len(tasks) and [
            submitted_review_identity(task) for task in reviewed_tasks] == [
            submitted_review_identity(task) for task in tasks]:
        result["sa_revision_tasks"] = apply_audit_resolutions(
            review_ledger, result["revision_resolutions"])
        result["status"] = "complete"
    return result


def _submission_identity(task):
    return {
        "owner": task["owner"], "finding_id": task["finding_id"],
        "checked_output_id": task.get("checked_output_id"),
        "checked_revision": task.get("checked_revision"),
    }


def _valid_submission_resolution(row):
    return (
        isinstance(row, dict) and _valid_submission_identity(row)
        and isinstance(row.get("status"), str)
        and row["status"] in {"resolved", "unresolved", "blocked"}
        and isinstance(row.get("rationale"), str) and bool(row["rationale"].strip())
    )


def _submission_verdict(row):
    """Clinical identity is exact-generation owner/finding/status/rationale.

    Transport/receipt bookkeeping may differ between attempts; the clinical
    verdict may not. A changed rationale is not silently treated as idempotent.
    """
    return (row.get("owner"), row.get("finding_id"), row.get("checked_output_id"),
            row.get("checked_revision"), row.get("status"), row.get("rationale"))


def _submission_history_is_consistent(review):
    if not isinstance(review, dict):
        return False
    resolutions = review.get("revision_resolutions") or []
    identities = review.get("reviewed_submission_identities") or []
    errors = review.get("errors") or []
    if (not isinstance(resolutions, list) or not isinstance(identities, list)
            or not isinstance(errors, list)
            or any(not isinstance(error, str) for error in errors)):
        return False
    if (any(not _valid_submission_resolution(row) for row in resolutions)
            or any(not isinstance(row, dict) or not _valid_submission_identity(row)
                   for row in identities)):
        return False
    resolution_keys = [submitted_review_identity(row) for row in resolutions]
    identity_keys = [submitted_review_identity(row) for row in identities]
    if (len(set(resolution_keys)) != len(resolution_keys)
            or set(resolution_keys) != set(identity_keys)
            or len(set(identity_keys)) != len(identity_keys)):
        return False
    # Retained verdicts remain immutable. A resumed review may repeat the exact
    # same verdict, but must never overwrite it with a different status or
    # rationale for the same Output generation.
    verdicts = [_submission_verdict(row) for row in resolutions]
    return len(set(verdicts)) == len(verdicts)


def merge_submission_reviews(audit_result, review):
    """Keep immutable generation judgments across complete and failed reviews."""
    if not isinstance(review, dict):
        review = {"status": "incomplete", "errors": ["Submitted review event is malformed"]}
    current_errors = (list(review.get("errors") or [])
                      if isinstance(review.get("errors"), list)
                      and all(isinstance(error, str) for error in review["errors"])
                      else [])
    current_receipts = review.get("audit_request_receipts") or []
    previous = (audit_result or {}).get("submitted_revision_review") or {}
    if not isinstance(previous, dict) or not _submission_history_is_consistent(previous):
        return {
            **review, "status": "incomplete",
            "audit_request_receipts": current_receipts,
            "errors": current_errors + ["Submitted review history is malformed or inconsistent"],
            "revision_resolutions": [], "reviewed_submission_identities": [],
        }
    resolutions = list(previous.get("revision_resolutions") or [])
    identities = list(previous.get("reviewed_submission_identities") or [])
    if not _submission_history_is_consistent(review):
        return {
            **review, "status": "incomplete",
            "errors": current_errors + ["Submitted review event is malformed or inconsistent"],
            "revision_resolutions": resolutions, "reviewed_submission_identities": identities,
        }
    if review.get("status") in {"complete", "incomplete"}:
        rows = review.get("revision_resolutions") or []
        if not rows:
            # No empty event may inherit a previous clinical verdict and make
            # itself current. A genuinely empty graph review is not_required.
            return {
                **review, "status": "incomplete",
                "audit_request_receipts": current_receipts,
                "errors": list(review.get("errors") or [])
                + (["Complete submitted review contains no resolutions"]
                   if review.get("status") == "complete" else []),
                "revision_resolutions": resolutions,
                "reviewed_submission_identities": identities,
            }
        seen = {(row.get("owner"), row.get("finding_id"), row.get("checked_output_id"),
                 row.get("checked_revision")): _submission_verdict(row) for row in resolutions}
        indices = {(row.get("owner"), row.get("finding_id"), row.get("checked_output_id"),
                    row.get("checked_revision")): index for index, row in enumerate(resolutions)}
        for row in rows:
            if not _valid_submission_resolution(row):
                return {
                    **review, "status": "incomplete",
                    "errors": list(review.get("errors") or []) + ["Submitted resolution has invalid exact identity"],
                    "revision_resolutions": resolutions,
                    "reviewed_submission_identities": identities,
                }
            key = (row.get("owner"), row.get("finding_id"), row.get("checked_output_id"),
                   row.get("checked_revision"))
            if key in seen:
                if seen[key] != _submission_verdict(row):
                    previous_row = resolutions[indices[key]]
                    legacy_withdrawal_supersession = (
                        row.get("legacy_withdrawal_reconciliation") is True
                        and previous_row.get("resolution_source") == "deterministic_mechanical_absence")
                    if (legacy_withdrawal_supersession
                            or (row.get("resolution_source") == "deterministic_mechanical_absence"
                                and row.get("status") == "resolved")):
                        # Fresh mechanical evidence may change on the same Output.
                        row = {**row, "superseded_review": deepcopy(previous_row)}
                        resolutions[indices[key]] = row
                        seen[key] = _submission_verdict(row)
                        continue
                    return {
                        **review, "status": "incomplete",
                        "audit_request_receipts": current_receipts,
                        "errors": list(review.get("errors") or [])
                        + ["Submitted review conflicts with an already adjudicated exact generation"],
                        "revision_resolutions": resolutions,
                        "reviewed_submission_identities": identities,
                    }
                # Idempotent retry of a retained successful batch. Do not reject
                # it merely because another batch previously failed transport.
                continue
            indices[key] = len(resolutions)
            resolutions.append(row)
            identities.append(_submission_identity(row))
            seen[key] = _submission_verdict(row)
    return {
        **review, "audit_request_receipts": current_receipts,
        "revision_resolutions": resolutions,
        "reviewed_submission_identities": identities,
    }


def _valid_submission_identity(task):
    output_id = task.get("checked_output_id")
    revision = task.get("checked_revision")
    return (
        isinstance(task.get("owner"), str) and bool(task["owner"].strip())
        and isinstance(task.get("finding_id"), str) and bool(task["finding_id"].strip())
        and isinstance(output_id, str) and bool(output_id.strip())
        and isinstance(revision, int) and not isinstance(revision, bool) and revision >= 0
    )


def submitted_review_is_current(
        state, allow_stable_pharmacy_blocked=False, require_current_output=True):
    """The receipt covers exactly the submissions evaluated in this review.

    Resolutions are applied to the returned ledger only after every batch is
    complete. Closed tasks therefore disappear from ``submitted_tasks``; an
    explicitly negative review stays open and must not advance to pharmacy.
    """
    review = (state.get("audit_result") or {}).get("submitted_revision_review") or {}
    if not isinstance(review, dict) or review.get("status") != "complete":
        return False
    context = state.get("run_contract_context") or {}
    allow_blocked = (allow_stable_pharmacy_blocked
                     and context.get("pharmacy_review_v1")
                     and context.get("pharmacy_execution_mode") == "stable_v1")

    def closed(task, verdict):
        if verdict == "resolved" and task.get("status") == "resolved":
            return True
        return (allow_blocked and task.get("owner") == "oncology-pharmacy-specialist"
                and task.get("closure_policy") == "clinical_review"
                and verdict == "blocked" and task.get("status") == "blocked")
    raw_ledger = state.get("sa_revision_tasks") or {}
    if not isinstance(raw_ledger, dict) or any(
            task is not None and not isinstance(task, dict) for task in raw_ledger.values()):
        return False
    ledger = live_task_ledger(raw_ledger)
    latest = {}
    for record in state.get("sa_outputs") or []:
        if isinstance(record, dict) and isinstance(record.get("agent"), str):
            latest[record["agent"]] = record
    if any(contradictory_mechanical_closure(task) for task in ledger.values()):
        return False
    if not _submission_history_is_consistent(review) or not review.get("reviewed_submission_identities"):
        return False
    identities = review["reviewed_submission_identities"]
    by_identity = {
        (task["owner"], task["finding_id"], task.get("checked_output_id"),
         task.get("checked_revision")): task
        for task in ledger.values()
    }
    resolution_rows = review["revision_resolutions"]
    resolutions = {}
    for row in resolution_rows:
        key = (row["owner"], row["finding_id"], row.get("checked_output_id"),
               row.get("checked_revision"))
        if key in resolutions:
            return False
        resolutions[key] = row.get("status")
    for identity in identities:
        key = (identity["owner"], identity["finding_id"],
               identity.get("checked_output_id"), identity.get("checked_revision"))
        # An older negative exact-generation receipt must stay in the audit
        # history. Only the latest ledger row is the current submission.
        if key in by_identity:
            task = by_identity[key]
            if not closed(task, resolutions.get(key)):
                return False
    ledger = live_task_ledger(raw_ledger)
    if not ledger or len(identities) < len(ledger) or any(
            not _valid_submission_identity(task) for task in ledger.values()):
        return False
    # Historical receipts remain append-only when the same finding is repaired
    # again. The current ledger must be a subset of those exact identities;
    # requiring equal counts would make a negative -> resolved retry unclosable.
    receipt_keys = {
        (row["owner"], row["finding_id"], row.get("checked_output_id"),
         row.get("checked_revision")) for row in identities
    }
    if len(receipt_keys) != len(identities):
        return False
    current_closure_owners = set()
    for task in ledger.values():
        if (task.get("status") == "resolved"
                and task.get("closure_policy") == "mechanical_absence"
                and task.get("current_workflow_finding_present") is True):
            return False
        if require_current_output and not _task_source_reviewable(task, latest):
            return False
        record = latest.get(task.get("owner")) or {}
        if (task.get("checked_output_id") == record.get("output_id")
                and task.get("checked_revision") == record.get("source_revision")):
            current_closure_owners.add(task.get("owner"))
        key = (task["owner"], task["finding_id"], task.get("checked_output_id"),
               task.get("checked_revision"))
        if not closed(task, resolutions.get(key)):
            return False
        clinical_review = task.get("clinical_review") or {}
        if (not isinstance(clinical_review, dict)
                or clinical_review.get("checked_output_id") != task.get("checked_output_id")
                or clinical_review.get("checked_revision") != task.get("checked_revision")
                or clinical_review.get("status") != task.get("status")):
            return False
    if require_current_output and any(
            task.get("owner") not in current_closure_owners for task in ledger.values()):
        # Older findings may stay closed, but at least one exact current-generation
        # closure must anchor this owner's review before routing or recovery.
        return False
    return not submitted_tasks(state)


def submitted_review_audit_update(audit_result, review):
    """Return the full audit snapshot and reduced exact-generation task delta.

    The graph owns channel writes. This pure helper also reconstructs the
    reduced task ledger for direct tests/offline analysis; the caller must not
    merge the full reconstructed ledger a second time as an append event.
    """
    merged = merge_submission_reviews(audit_result, review)
    # Preserve deterministic reconciliation independently of model transport.
    # Only a complete merged review may apply clinical verdicts to this baseline.
    baseline = review.get("_mechanical_reconciled_sa_revision_tasks")
    if not isinstance(baseline, dict):
        baseline = review.get("_pre_review_sa_revision_tasks")
    tasks = deepcopy(baseline if isinstance(baseline, dict)
                     else review.get("sa_revision_tasks") or {})
    for key, current in tasks.items():
        observed = (review.get("sa_revision_tasks") or {}).get(key) or {}
        for field in ("closure_policy", "current_workflow_finding_present"):
            if field in observed and isinstance(current, dict):
                current[field] = deepcopy(observed[field])
    if merged.get("status") == "complete":
        for row in review.get("revision_resolutions") or []:
            key = str(row.get("owner")) + ":" + str(row.get("finding_id"))
            current = tasks.get(key) or {}
            if current.get("status") != "awaiting_clinical_review":
                continue
            if (submitted_review_identity(current)
                    != submitted_review_identity(row)):
                # An event cannot close another generation by owner/finding alone.
                continue
            tasks = apply_audit_resolutions(tasks, [row])
    updated = {
        **(audit_result or {}),
        "submitted_revision_review": {
            key: value for key, value in merged.items()
            if key not in {"sa_revision_tasks", "_pre_review_sa_revision_tasks",
                           "_mechanical_reconciled_sa_revision_tasks"}
        },
        "submitted_revision_request_receipts": (
            ((audit_result or {}).get("submitted_revision_request_receipts") or [])
            + (review.get("audit_request_receipts") or [])),
        "sa_revision_tasks": tasks,
    }
    if review.get("status") == "not_required" and not open_tasks(tasks):
        previous = (audit_result or {}).get("submitted_revision_review") or {}
        if (previous.get("status") == "complete" and submitted_review_is_current({
                "sa_revision_tasks": tasks, "audit_result": audit_result},
                require_current_output=False)):
            updated["submitted_revision_review"]["status"] = "complete"
    return updated


def review_message(review):
    status_counts = {}
    for row in review.get("revision_resolutions") or []:
        status_counts[row["status"]] = status_counts.get(row["status"], 0) + 1
    return (
        f"[Submitted Revision Clinical Review] status={review['status']}; "
        f"reviewed={len(review.get('revision_resolutions') or [])}/"
        f"{len(review.get('expected_task_identities') or [])}; "
        f"resolutions={json.dumps(status_counts, ensure_ascii=False)}; "
        f"errors={json.dumps(review.get('errors') or [], ensure_ascii=False)}"
    )
