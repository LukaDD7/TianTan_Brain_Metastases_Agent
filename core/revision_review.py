"""Bounded clinical review of exact submitted source-repair Outputs.

This is a separate graph path from final-report holistic/claim auditing. It
must run after mechanical submission and before pharmacy/preflight can create
another repair generation. It never computes report EGR/SCR or invents closure.
"""
import hashlib
import json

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
from core.revision_tracking import apply_audit_resolutions, open_tasks
from core.local_pharmacy_patch import require_complete_withdrawal_disclosure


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


def review_submitted_revisions(state, *, auditor_config, invoke,
                               previous_receipts=None, transport_classifier=None):
    """Return a fail-closed ledger update and full request/transport receipts.

    ``previous_receipts`` is the receipt append-only ledger already in state.
    It lets a resumed node attempt use a fresh batch ID. The caller passes the
    full append-only receipt ledger and receives a delta with new receipts;
    the audit merge appends that delta exactly once.
    """
    tasks = submitted_tasks(state)
    result = {
        "status": "not_required" if not tasks else "incomplete",
        "expected_task_identities": [(task["owner"], task["finding_id"]) for task in tasks],
        "reviewed_submission_identities": _reviewed_submission_identities(tasks),
        "revision_resolutions": [],
        "audit_request_receipts": [],
        "errors": [],
        "sa_revision_tasks": state.get("sa_revision_tasks") or {},
    }
    if not tasks:
        return result

    latest = {}
    for record in state.get("sa_outputs") or []:
        latest[record.get("agent")] = record
    # A withdrawn claim no longer exists as an active citation. Do not reject
    # the exact Output for lacking that claim; do require visible withdrawal
    # disclosure before the independent reviewer can judge the task.
    for task in tasks:
        withdrawn = task.get("withdrawn_claim_ids") or []
        if not withdrawn:
            continue
        output = (latest.get(task.get("owner")) or {}).get("output") or {}
        if any(not require_complete_withdrawal_disclosure(output, claim_id)["complete"]
               for claim_id in withdrawn):
            result["errors"].append(
                f"withdrawal_disclosure_required: {task.get('owner')}:{task.get('finding_id')}")
            return result
    try:
        batches = revision_review_input(list(latest.values()), tasks)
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
    result["reviewed_submission_identities"] = _reviewed_submission_identities(reviewed_tasks)
    if complete and len(result["revision_resolutions"]) == len(tasks) and [
            submitted_review_identity(task) for task in reviewed_tasks] == [
            submitted_review_identity(task) for task in tasks]:
        result["sa_revision_tasks"] = apply_audit_resolutions(
            state.get("sa_revision_tasks"), result["revision_resolutions"])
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


def submitted_review_is_current(state):
    """The receipt covers exactly the submissions evaluated in this review.

    Resolutions are applied to the returned ledger only after every batch is
    complete. Closed tasks therefore disappear from ``submitted_tasks``; an
    explicitly negative review stays open and must not advance to pharmacy.
    """
    review = (state.get("audit_result") or {}).get("submitted_revision_review") or {}
    if not isinstance(review, dict) or review.get("status") != "complete":
        return False
    ledger = state.get("sa_revision_tasks") or {}
    if not isinstance(ledger, dict):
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
            if resolutions.get(key) != "resolved" or task.get("status") != "resolved":
                return False
    ledger = state.get("sa_revision_tasks") or {}
    if not isinstance(ledger, dict) or not ledger or len(identities) < len(ledger) or any(
            not isinstance(task, dict) or not _valid_submission_identity(task) for task in ledger.values()):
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
    for task in ledger.values():
        key = (task["owner"], task["finding_id"], task.get("checked_output_id"),
               task.get("checked_revision"))
        if resolutions.get(key) != "resolved" or task.get("status") != "resolved":
            return False
        clinical_review = task.get("clinical_review") or {}
        if (not isinstance(clinical_review, dict)
                or clinical_review.get("checked_output_id") != task.get("checked_output_id")
                or clinical_review.get("checked_revision") != task.get("checked_revision")
                or clinical_review.get("status") != "resolved"):
            return False
    return not submitted_tasks(state)


def submitted_review_audit_update(audit_result, review):
    """Return the full audit snapshot and reduced exact-generation task delta.

    The graph owns channel writes. This pure helper also reconstructs the
    reduced task ledger for direct tests/offline analysis; the caller must not
    merge the full reconstructed ledger a second time as an append event.
    """
    merged = merge_submission_reviews(audit_result, review)
    # Partial review is observation history only. Keep the entire ledger open
    # until one complete event covers every awaited generation; otherwise the
    # next retry would omit successful tasks and evade the conflict check.
    tasks = review.get("sa_revision_tasks") or {}
    if review.get("status") == "complete":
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
    return {
        **(audit_result or {}),
        "submitted_revision_review": {
            key: value for key, value in merged.items() if key != "sa_revision_tasks"
        },
        "submitted_revision_request_receipts": (
            ((audit_result or {}).get("submitted_revision_request_receipts") or [])
            + (review.get("audit_request_receipts") or [])),
        "sa_revision_tasks": tasks,
    }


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
