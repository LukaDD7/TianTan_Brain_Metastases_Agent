"""Bounded clinical review of exact submitted source-repair Outputs.

This is a separate graph path from final-report holistic/claim auditing. It
must run after mechanical submission and before pharmacy/preflight can create
another repair generation. It never computes report EGR/SCR or invents closure.
"""
import hashlib
import json

from langchain_core.messages import HumanMessage, SystemMessage

from core.audit_identity import (
    RevisionResolutionBatchOutput,
    revision_review_input,
    revision_review_system_prompt,
    validate_revision_review_batch,
)
from core.revision_tracking import apply_audit_resolutions, open_tasks


def submitted_tasks(state):
    return [task for task in open_tasks(state.get("sa_revision_tasks"))
            if task.get("status") == "awaiting_clinical_review"]


def review_submitted_revisions(state, *, auditor_config, invoke):
    """Return a fail-closed ledger update and full request/transport receipts."""
    tasks = submitted_tasks(state)
    result = {
        "status": "not_required" if not tasks else "incomplete",
        "expected_task_identities": [(task["owner"], task["finding_id"]) for task in tasks],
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
    try:
        prompts = revision_review_input(list(latest.values()), tasks)
    except Exception as exc:
        result["errors"].append(f"Submitted revision projection failed: {type(exc).__name__}: {exc}")
        return result

    complete = True
    for batch_index, prompt in enumerate(prompts):
        batch_tasks = tasks[batch_index * 2:batch_index * 2 + 2]
        expected = [(task["owner"], task["finding_id"]) for task in batch_tasks]
        receipt = {
            "receipt_version": "1.0.0",
            "batch_id": f"submitted_revision_review_{batch_index + 1:03d}",
            "output_contract": "RevisionResolutionBatchOutput",
            "status": "incomplete",
            "expected_task_identities": expected,
        }
        result["audit_request_receipts"].append(receipt)

        def request(repair=False):
            system_prompt = revision_review_system_prompt()
            human_prompt = prompt
            if repair:
                human_prompt += (
                    "\n\nBOUNDED IDENTITY REPAIR: The previous response omitted or changed "
                    "the exact requested owner/finding_id pairs. Return every pair in request "
                    "order; do not audit other tasks or invent closure."
                )
            messages = [SystemMessage(content=system_prompt), HumanMessage(content=human_prompt)]
            receipt["messages"] = [{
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
            result["revision_resolutions"].extend(resolutions)
            receipt["status"] = "complete"
        except Exception as exc:
            complete = False
            receipt["error"] = f"{type(exc).__name__}: {exc}"
            result["errors"].append(f"Submitted-revision review incomplete for {expected}: {receipt['error']}")

    if complete and len(result["revision_resolutions"]) == len(tasks):
        result["sa_revision_tasks"] = apply_audit_resolutions(
            state.get("sa_revision_tasks"), result["revision_resolutions"])
        result["status"] = "complete"
    return result


def submitted_review_audit_update(audit_result, review):
    """Keep source-review receipts distinct from report-wide/claim audit receipts."""
    return {
        **(audit_result or {}),
        "submitted_revision_review": {
            key: value for key, value in review.items() if key != "sa_revision_tasks"
        },
        "submitted_revision_request_receipts": review.get("audit_request_receipts") or [],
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
