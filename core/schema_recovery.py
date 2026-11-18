"""Execution-only schema recovery budgets and routing targets."""
from __future__ import annotations

from core.revision_tracking import open_tasks, prepare_tasks


SCHEMA_REPAIR_ERRORS = {
    "SystemicContractValidationError", "PharmacyContractValidationError",
    "SchemaContractValidationError",
}
SCHEMA_RECOVERY_KIND = "one_bounded_schema_repair"
SCHEMA_RECOVERY_BUDGET = 1


def schema_repair_recovery_requests(state):
    """Return only formal, actionable schema failures after ordinary budget."""
    if state.get("sa_schema_recovery_count", 0) >= SCHEMA_RECOVERY_BUDGET:
        return []
    requests = []
    agents = {row.get("agent") for row in state.get("sa_revision_requests") or []
              if isinstance(row, dict) and row.get("agent")}
    for agent in agents:
        row = next(row for row in state.get("sa_revision_requests") or []
                   if isinstance(row, dict) and row.get("agent") == agent)
        records = [record for record in state.get("sa_outputs") or []
                   if record.get("agent") == row["agent"]]
        record = records[-1] if records else None
        # If a valid output arrived after the arbitration request, its ordinary
        # exact review/SA completion path owns it; no schema recovery is needed.
        if not record or record.get("error_type") not in SCHEMA_REPAIR_ERRORS:
            continue
        requests.append({
            **row,
            "finding_id": "schema_repair_" + row["agent"],
            "severity": "execution_schema_repair",
            "target_field": "structured_output",
            "acceptance_checks": [],
            "evaluate_current": True,
            "instruction": (
                "Correct only the recorded schema/tool-contract error using the "
                "rejected checkpoint Output and evidence already executed. Do not "
                "retrieve new evidence or invent clinical fields. Submit the complete "
                "schema-valid Output for mechanical admission and independent review."
            ),
        })
    return requests


def schema_repair_recovery_allows(state):
    """One ordinary graph attempt; no hidden per-agent/global counter."""
    if state.get("sa_schema_recovery_count", 0) >= SCHEMA_RECOVERY_BUDGET:
        return False
    if (state.get("failure_arbitration_decision") or {}).get("action") != "revise_sa":
        return False
    tasks = [task for task in open_tasks(state.get("sa_revision_tasks"))
             if task.get("status") == "awaiting_clinical_review"]
    if tasks:
        return False
    return bool(schema_repair_recovery_requests(state))


def schema_repair_recovery_plan(state):
    """Return the canonical one-pass task plus its worker projection."""
    candidates = schema_repair_recovery_requests(state)
    if not candidates or not schema_repair_recovery_allows(state):
        return {"authorized": False, "requests": [], "owner_tasks": {}}
    owners = {request["agent"] for request in candidates}
    requests = [{key: value for key, value in request.items()
                 if key not in {"reason", "description"}} for request in candidates]
    tasks = prepare_tasks({**state, "sa_revision_requests": requests},
                          state.get("sa_outputs") or [])
    # A failed source Output's old mechanical placeholder is not a second
    # clinical revision. Keep other owners and awaiting exact reviews intact.
    retained = {key: task for key, task in tasks.items()
                if task.get("owner") not in owners}
    return {
        "authorized": True, "requests": requests,
        "owner_tasks": {
            owner: {
                key: task for key, task in tasks.items()
                if task.get("owner") == owner
                and (schema_repair_task_identity(task)
                     or task.get("status") == "awaiting_clinical_review")
            } for owner in owners
        },
        "retained_tasks": retained,
    }


def schema_repair_task_identity(task):
    return task.get("finding_id", "").startswith("schema_repair_")
