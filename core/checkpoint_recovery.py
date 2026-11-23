"""Explicit, bounded recovery of a terminal reviewed-execution checkpoint.

The recovery marker authorizes routing only. It never supplies clinical text,
reopens a resolved task, manufactures a receipt or approves a submitted Output.
A normal graph replay consumes the marker before invoking the destination node.
"""
import subprocess
from copy import deepcopy
from pathlib import Path

from core.revision_review import _submission_history_is_consistent, submitted_review_is_current
from core.revision_tracking import evaluate_tasks, live_task_ledger, open_tasks
from core.run_artifacts import source_output_identities


SUBMITTED_REVIEW_RECOVERY = "review_current_exact_submissions"
PHARMACY_REVISION_RECOVERY = "one_bounded_pharmacy_revision"
REPORT_RECOVERY = "regenerate_current_report"


def _full_sha(value):
    return (isinstance(value, str) and len(value) == 40
            and all(character in "0123456789abcdef" for character in value.lower()))


def _identity(task):
    # An unchecked new binding may omit checked fields or store them as null.
    # Both representations mean that no source Output has been approved yet.
    return {
        key: task.get(key) for key in (
            "owner", "finding_id", "checked_output_id", "checked_revision",
            "baseline_output_id", "baseline_revision", "attempts",
        )
    }


def _source_identities(values):
    return source_output_identities(values.get("sa_outputs") or [])


def _open_identities(values, *, pending=False):
    return sorted([
        _identity(task) for task in open_tasks(values.get("sa_revision_tasks"))
        if not pending or task.get("status") == "pending"
    ], key=lambda row: (str(row["owner"]), str(row["finding_id"])))


def _awaiting_identities(values):
    return sorted([
        _identity(task) for task in (values.get("sa_revision_tasks") or {}).values()
        if isinstance(task, dict) and task.get("status") == "awaiting_clinical_review"
    ], key=lambda row: (str(row["owner"]), str(row["finding_id"])))


def _review_recovery_has_unsubmitted_work(tasks):
    for task in tasks:
        if task.get("status") == "pending":
            return True
        if task.get("status") == "unresolved":
            review = task.get("clinical_review") or {}
            if (review.get("status") != "unresolved"
                    or review.get("checked_output_id") != task.get("checked_output_id")
                    or review.get("checked_revision") != task.get("checked_revision")):
                return True
    return False


def rebase_current_output_review_tasks(tasks, outputs):
    """Evaluate a carried-forward finding on the already-submitted generation."""
    current = {row.get("output_id"): row.get("source_revision") for row in outputs}
    result = deepcopy(tasks)
    for task in result.values():
        if (not isinstance(task, dict) or task.get("status") != "pending"
                or task.get("clinical_review")
                or task.get("baseline_output_id") not in current
                or task.get("baseline_revision") != current[task["baseline_output_id"]]):
            continue
        history = task.get("superseded_clinical_reviews") or []
        prior = history[-1] if history else {}
        if (prior.get("status") == "resolved" and prior.get("checked_output_id")
                and prior.get("checked_revision") is not None):
            task["baseline_output_id"] = prior["checked_output_id"]
            task["baseline_revision"] = prior["checked_revision"]
    return result


def execution_recovery_plan(values, *, repair_commit, repair_sha256,
                            kind, baseline_values=None,
                            source_repair_requests=None, prepared_tasks=None):
    """Return a one-use state delta, or a fail-closed validation error.

    ``baseline_values`` is the projected ledger before consuming this recovery;
    it makes the no-new-generation review leg explicit rather than inferred from
    a caller-controlled counter. Only terminal checkpoints are admitted.
    """
    if kind not in {SUBMITTED_REVIEW_RECOVERY, PHARMACY_REVISION_RECOVERY, REPORT_RECOVERY}:
        raise ValueError("Unknown checkpoint recovery kind")
    if not _full_sha(repair_commit) or not _full_sha(repair_sha256):
        raise ValueError("Checkpoint recovery requires a full reviewed commit and tree identity")
    if not isinstance(values, dict) or not values.get("sa_revision_tasks"):
        raise ValueError("Checkpoint recovery requires an existing revision ledger")
    if not isinstance(baseline_values, dict):
        raise ValueError("Checkpoint recovery requires a fresh mechanical baseline")
    if kind == PHARMACY_REVISION_RECOVERY:
        # Fresh current mechanical findings are added only by the projection
        # consumed by the SA. No finding from the evaluated baseline may vanish
        # between admission and that projection.
        consumed = (baseline_values.get("sa_revision_tasks") or {}) if prepared_tasks is None else prepared_tasks
        if not isinstance(consumed, dict):
            raise ValueError("Checkpoint recovery requires the prepared task projection")
        removed = set(baseline_values.get("sa_revision_tasks") or {}) - set(consumed)
        if removed:
            raise ValueError("Checkpoint recovery baseline cannot remove clinical tasks")
    elif (baseline_values.get("sa_revision_tasks") or {}).keys() != values["sa_revision_tasks"].keys():
        raise ValueError("Checkpoint recovery baseline cannot add or remove clinical tasks")
    if any(baseline_values.get(key) != values.get(key) for key in (
            "patient_input", "run_contract_context", "sa_outputs", "evidence_receipts")):
        raise ValueError("Checkpoint recovery must use the exact saved patient and execution state")
    existing_recovery = values.get("pharmacy_execution_recovery") or {}
    if existing_recovery and not (
            kind == SUBMITTED_REVIEW_RECOVERY
            and existing_recovery.get("kind") == PHARMACY_REVISION_RECOVERY
            and existing_recovery.get("status") == "consumed"
            and existing_recovery.get("physical_rebind_count") == 1):
        raise ValueError("Checkpoint recovery has already been authorized")
    baseline_tasks = live_task_ledger(baseline_values["sa_revision_tasks"])
    if any(not isinstance(task, dict) for task in baseline_tasks.values()):
        raise ValueError("Checkpoint recovery requires a valid task ledger")
    if any(task.get("status") == "awaiting_clinical_review"
           for task in baseline_tasks.values()):
        # A partially admitted Output still needs review, but a separate current
        # mechanical failure cannot be bypassed merely because another task is
        # awaiting. Revision recovery refreshes the whole current pharmacy Output.
        if kind not in {SUBMITTED_REVIEW_RECOVERY, PHARMACY_REVISION_RECOVERY}:
            raise ValueError("An awaiting exact Output must be reviewed before another recovery")
        if kind == SUBMITTED_REVIEW_RECOVERY and _review_recovery_has_unsubmitted_work(
                baseline_tasks.values()):
            raise ValueError("Review recovery cannot skip an unreviewed mechanical failure")
    elif kind == SUBMITTED_REVIEW_RECOVERY:
        raise ValueError("Review recovery requires an exact current awaiting submission")
    if _source_identities(baseline_values) != _source_identities(values):
        raise ValueError("Checkpoint recovery baseline changed the source Output identities")
    context = values.get("run_contract_context") or {}
    if not context.get("pharmacy_review_v1"):
        raise ValueError("Checkpoint recovery requires the pharmacy review contract")
    tasks = list(live_task_ledger(values.get("sa_revision_tasks")).values())
    if not all(isinstance(task, dict) for task in tasks):
        raise ValueError("Checkpoint recovery requires a valid task ledger")
    if any(not task.get("owner") or not task.get("finding_id")
           or task.get("checked_revision") is not None
           and (not isinstance(task.get("checked_revision"), int)
                or isinstance(task.get("checked_revision"), bool)
                or task["checked_revision"] < 0)
           or (task.get("checked_output_id") is None) != (task.get("checked_revision") is None)
           or (task.get("checked_output_id") is not None
               and not task["checked_output_id"])
           or (task.get("checked_output_id") is None
               and not (task.get("status") == "pending"
                        and task.get("baseline_revision") == -1
                        and task.get("baseline_output_id") is None
                        and task.get("acceptance_checks")))
           for task in tasks):
        raise ValueError("Checkpoint recovery requires exact checked source-generation identities")
    source_by_identity = {
        (row["owner"], row["output_id"], row["source_revision"])
        for row in _source_identities(values)
    }
    if any(task.get("status") in {"pending", "awaiting_clinical_review"}
           and task.get("checked_output_id") is not None
           and (task["owner"], task["checked_output_id"], task["checked_revision"])
           not in source_by_identity for task in tasks):
        raise ValueError("Checkpoint recovery pending or awaiting task is not bound to a current source Output")
    review = (values.get("audit_result") or {}).get("submitted_revision_review") or {}
    resolutions = review.get("revision_resolutions") or []
    historical_sources = {
        (row["agent"], row["output_id"], row["source_revision"]): row
        for row in values.get("sa_outputs") or []
        if isinstance(row, dict)
    }
    if (review.get("status") != "complete" or not isinstance(resolutions, list)
            or not _submission_history_is_consistent(review)):
        raise ValueError("Checkpoint recovery requires a complete prior independent review")
    resolutions_by_identity = {
        tuple(row.get(key) for key in (
            "owner", "finding_id", "checked_output_id", "checked_revision")): row
        for row in resolutions
    }
    for task in tasks:
        identity = tuple(task.get(key) for key in (
            "owner", "finding_id", "checked_output_id", "checked_revision"))
        source_identity = (task["owner"], task.get("checked_output_id"), task.get("checked_revision"))
        resolution = resolutions_by_identity.get(identity)
        clinical = task.get("clinical_review") or {}
        if task.get("status") == "pending":
            # A prepared repair follows a negative verdict on an earlier exact
            # generation. It cannot erase a positive verdict for that same
            # generation, nor turn an existing closure into a new repair.
            if (resolution is not None and resolution.get("status") == "resolved"
                    or clinical and clinical.get("status") not in {"unresolved", "blocked"}):
                raise ValueError("Checkpoint recovery pending task has an invalid prior verdict")
            continue
        if task.get("status") == "awaiting_clinical_review":
            if resolution is not None or clinical:
                # A verdict already recorded for this generation must be applied,
                # not erased by a recovery review. Older rejected generations do
                # not appear here because their identities differ.
                raise ValueError("Checkpoint recovery cannot replace an exact-generation verdict")
            continue
        if task.get("status") in {"resolved", "blocked"}:
            # A resolved finding legitimately belongs to an earlier submitted
            # generation. Currentness applies to open work, not to immutable
            # clinical history. Validate the old Output and its exact verdict;
            # never rebind the closure to the latest generation to admit repair.
            if (source_identity not in historical_sources
                    or resolution is None or resolution.get("status") != task["status"]
                    or not isinstance(clinical, dict) or any(
                        clinical.get(key) != resolution.get(key) for key in (
                            "status", "rationale", "checked_output_id", "checked_revision"))):
                raise ValueError("Checkpoint recovery cannot reopen a resolved or admitted task")
        elif (task.get("status") == "unresolved"
              and kind == SUBMITTED_REVIEW_RECOVERY):
            if (resolution is None or resolution.get("status") != "unresolved"
                    or not isinstance(clinical, dict) or any(
                        clinical.get(key) != resolution.get(key) for key in (
                            "status", "rationale", "checked_output_id", "checked_revision"))):
                raise ValueError("Checkpoint recovery requires the exact recorded negative verdict")
        elif resolution is not None and resolution.get("status") == "resolved":
            raise ValueError("Checkpoint recovery refuses a resolution without its exact submission")

    sources = _source_identities(values)
    current_sources = {row["output_id"] for row in sources}
    marker = {
        "version": "1.0.0", "kind": kind,
        "reviewed_repair_commit": repair_commit,
        "reviewed_repair_sha256": repair_sha256,
        "source_output_identities": sources,
        "attempt": 1, "max_attempts": 1, "status": "pending",
        "clinical_approval": False,
    }
    if kind == SUBMITTED_REVIEW_RECOVERY:
        awaiting = [task for task in tasks if task.get("status") == "awaiting_clinical_review"]
        if not awaiting or any(task.get("checked_output_id") not in current_sources for task in awaiting):
            raise ValueError("Review recovery requires an exact current awaiting Output")
        if _review_recovery_has_unsubmitted_work(tasks):
            raise ValueError("Review recovery cannot skip an unreviewed mechanical failure")
        # The fresh baseline must also identify this exact submission. This
        # blocks a replayed old Output from being relabelled as a repair.
        if _awaiting_identities(values) != _awaiting_identities(baseline_values):
            raise ValueError("Review recovery requires a newly admitted exact mechanical submission")
        if existing_recovery:
            marker = {**deepcopy(existing_recovery), **marker,
                      "physical_rebind_count": 1,
                      "physical_rebind_repair_commit": existing_recovery.get(
                          "physical_rebind_repair_commit"),
                      "physical_rebind_repair_sha256": existing_recovery.get(
                          "physical_rebind_repair_sha256")}
        return {
            "pharmacy_execution_recovery": {
                **marker, "awaiting_task_identities": _awaiting_identities(values)},
            "sa_revision_requests": [],
            "failure_arbitration_warning": (
                "One reviewed execution-recovery review was authorized for an existing exact Output; "
                "it does not reset clinical, revision or arbitration budgets and is not approval."
            ),
        }
    if kind == PHARMACY_REVISION_RECOVERY:
        # Authorize the actual pending projection consumed by the SA, including
        # newly observed binding tasks whose first exact checked identity is
        # established only by evaluate_tasks(). Existing pending identities
        # still undergo the current-Output validation above.
        pending = _open_identities(values, pending=True)
        if not pending or any(row["owner"] != "oncology-pharmacy-specialist"
                              for row in pending):
            raise ValueError("Revision recovery requires a current pending pharmacy task")
        marker["pending_task_identities"] = pending
        marker["prior_sa_revision_count"] = values.get("sa_revision_count", 0) or 0
        marker["extra_revision_budget"] = 1
        return {
            "pharmacy_execution_recovery": marker,
            # prepare_sa_revisions consumes this marker before incrementing its
            # normal historical counter; the pre-recovery count is not erased.
            "sa_revision_count": max(0, marker["prior_sa_revision_count"] - 1),
            "sa_revision_tasks": baseline_values.get("sa_revision_tasks") or {},
            "workflow_validation": baseline_values.get("workflow_validation"),
            "failure_arbitration_warning": (
                "One additional pharmacy Output was authorized by reviewed execution recovery. "
                "It remains subject to mechanical checks and exact independent clinical review."
            ),
        }
    execution = values.get("report_execution_receipt") or {}
    if (execution.get("status") != "complete"
            or not values.get("final_report") or not isinstance(sources, list) or not sources):
        raise ValueError("Report recovery requires a complete prior report and current SA identities")
    if open_tasks(values.get("sa_revision_tasks")):
        raise ValueError("Report recovery cannot skip open clinical source tasks")
    if source_repair_requests is None or source_repair_requests:
        raise ValueError("Report recovery requires a fresh baseline without actionable source repairs")
    if not submitted_review_is_current(values):
        raise ValueError("Report recovery requires complete exact-generation source closure")
    from core.run_artifacts import report_source_is_current
    if report_source_is_current(values):
        raise ValueError("Report recovery requires a stale report after a newer source submission")
    marker["prior_revision_count"] = values.get("revision_count", 0) or 0
    return {
        "pharmacy_execution_recovery": marker,
        "revision_count": max(0, marker["prior_revision_count"] - 1),
        "failure_arbitration_warning": (
            "One current report synthesis was authorized by reviewed execution recovery; "
            "all citation, evidence and safety gates must run again."
        ),
    }


def physical_rebind_execution_recovery(state, *, repair_commit, repair_sha256,
                                       baseline_values, prepared_tasks):
    """Re-evaluate exact recovered reads of the current Output at a terminal stop.

    No pending/consumed generation authorization is changed. Awaiting tasks are
    never altered, and only an original consumed pharmacy recovery may use this
    bounded terminal entry point.
    """
    recovery = state.get("pharmacy_execution_recovery")
    if recovery is None:
        # A frozen run that stopped before the recovery framework has the same
        # no-new-generation physical replay slot, explicitly marked below.
        recovery = {"version": "1.0.0", "kind": PHARMACY_REVISION_RECOVERY,
                    "reviewed_repair_commit": repair_commit,
                    "reviewed_repair_sha256": repair_sha256,
                    "physical_rebind_repair_sha256": repair_sha256,
                "source_output_identities": _source_identities(state),
                    "attempt": 1, "max_attempts": 1, "extra_revision_budget": 0,
                    "status": "consumed", "consumed_by": "node_prepare_sa_revisions",
                    "clinical_approval": False}
    tasks = live_task_ledger(state.get("sa_revision_tasks"))
    if (not tasks or recovery.get("kind") != PHARMACY_REVISION_RECOVERY
            or recovery.get("status") != "consumed"
            or recovery.get("consumed_by") != "node_prepare_sa_revisions"
            or recovery.get("attempt") != 1 or recovery.get("max_attempts") != 1
            or recovery.get("extra_revision_budget") not in {0, 1}
            or recovery.get("clinical_approval") is not False):
        raise ValueError("Physical replay requires the original consumed pharmacy recovery")
    if any(not isinstance(task, dict) for task in tasks.values()):
        raise ValueError("Physical replay requires a valid task ledger")
    if any(task.get("status") == "awaiting_clinical_review" for task in tasks.values()):
        raise ValueError("Physical replay cannot replace an exact-generation verdict")
    if recovery.get("physical_rebind_count"):
        raise ValueError("Physical replay has already been consumed")
    if not _full_sha(repair_commit) or not _full_sha(repair_sha256):
        raise ValueError("Physical replay requires the original reviewed repair and sources")
    original_sources = {row["owner"]: row for row in recovery["source_output_identities"]}
    current_sources = {row["owner"]: row for row in _source_identities(state)}
    if (set(current_sources) != set(original_sources)
            or any(current_sources[owner] != row
                   for owner, row in original_sources.items()
                   if owner != "oncology-pharmacy-specialist")
            or current_sources.get("oncology-pharmacy-specialist", {}).get("source_revision", -1)
            < original_sources.get("oncology-pharmacy-specialist", {}).get("source_revision", -1)):
        raise ValueError("Physical replay cannot change non-pharmacy sources or rewind pharmacy")
    if not isinstance(prepared_tasks, dict):
        raise ValueError("Physical replay requires a prepared current ledger")
    current_ids = {row["output_id"] for row in current_sources.values()}
    current_revisions = {row["output_id"]: row["source_revision"]
                         for row in current_sources.values()}
    evaluated = evaluate_tasks(
        prepared_tasks, _latest_source_records(state["sa_outputs"]),
        baseline_values.get("workflow_validation"))
    for key, task in evaluated.items():
        if task is None:
            continue
        before = tasks.get(key)
        if before is not None and before.get("status") in {"resolved", "blocked"}:
            continue
        if before is not None and before.get("status") == "unresolved":
            # Replaying an identical rejected generation must not convert its
            # failure into a fresh submission without a new SA Output.
            if (task.get("checked_output_id"), task.get("checked_revision")) != (
                    before.get("checked_output_id"), before.get("checked_revision")):
                raise ValueError("Physical replay cannot bind another pharmacy generation")
            continue
        if before is not None and before.get("status") == "pending" and task.get(
                "checked_output_id") == before.get("checked_output_id"):
            # An already checked generation has no new evaluation to perform.
            continue
        if before is None and task.get("status") == "pending":
            # A newly observed workflow finding has no prior mechanical verdict
            # to rewrite; the destination node evaluates it before review.
            continue
        if task.get("status") not in {"pending", "awaiting_clinical_review"}:
            raise ValueError("Physical replay cannot auto-resolve a clinical task")
        if (task.get("checked_output_id") not in current_ids
                or task.get("checked_revision") != current_revisions.get(task["checked_output_id"])):
            raise ValueError("Physical replay cannot bind another pharmacy generation")
    return {"sa_revision_tasks": evaluated,
            "sa_revision_requests": [],
            "failure_arbitration_decision": None,
            "failure_arbitration_count": 0,
            "failure_arbitration_stage_counts": {},
            "pharmacy_execution_recovery": {**deepcopy(recovery),
                "source_output_identities": _source_identities(state),
                "physical_rebind_count": 1,
                "physical_rebind_repair_commit": repair_commit,
                "physical_rebind_repair_sha256": repair_sha256},
            "workflow_validation": baseline_values.get("workflow_validation"),
            "failure_arbitration_warning": (
                "Exact saved reads were rebound to the current pharmacy Output; no additional "
                "generation, verdict or clinical approval was granted.")}


def _latest_source_records(outputs):
    latest = {}
    for row in outputs or []:
        if isinstance(row, dict) and row.get("agent"):
            latest[row["agent"]] = row
    return list(latest.values())


def reconcile_execution_recovery(state, kind, *, repair_commit,
                                 repair_sha256, baseline_values,
                                 source_repair_requests=None,
                                 prepared_tasks=None):
    """Revalidate an unused authorization against its real destination projection.

    This cannot authorize a consumed marker or buy another generation. The
    original source identities, clinical history and one-use budget are pinned;
    only the pending projection used by the destination node may be refreshed.
    """
    recovery = state.get("pharmacy_execution_recovery") or {}
    if (not state.get("sa_revision_tasks") or not recovery
            or recovery.get("status") != "pending" or recovery.get("kind") != kind
            or recovery.get("attempt") != 1 or recovery.get("max_attempts") != 1
            or recovery.get("clinical_approval") is not False):
        raise ValueError("Recovery replay requires an existing unused one-use authorization")
    consumed_physical_repair = False
    if _source_identities(state) != recovery.get("source_output_identities"):
        raise ValueError("Recovery replay cannot change the authorized source Outputs")
    if kind != PHARMACY_REVISION_RECOVERY:
        if (recovery.get("reviewed_repair_commit") != repair_commit
                or recovery.get("reviewed_repair_sha256") != repair_sha256):
            raise ValueError("Recovery replay requires its original reviewed repair identity")
        return {}
    if _source_identities(baseline_values) != recovery.get("source_output_identities"):
        raise ValueError("Recovery replay baseline changed the source Output identities")
    if any(baseline_values.get(key) != state.get(key) for key in (
            "patient_input", "run_contract_context", "sa_outputs", "evidence_receipts")):
        raise ValueError("Recovery replay must use the exact saved patient and execution state")
    request = next((row for row in state.get("sa_revision_requests") or []
                    if row.get("finding_id") == "pharmacy_current_findings"), None)
    if request is None:
        raise ValueError("Recovery replay requires its current pharmacy repair request")
    if not isinstance(prepared_tasks, dict):
        raise ValueError("Recovery replay requires the real prepared destination projection")
    # The saved ledger was already admitted; only a newly observed, unchecked
    # current binding may be added to its prepared repair projection.
    old_pending = {row["finding_id"]: row for row in
                   recovery.get("pending_task_identities") or []
                   if isinstance(row, dict) and row.get("finding_id")}
    if (not old_pending
            or len(old_pending) != len(recovery.get("pending_task_identities") or [])
            or any(row.get("owner") != "oncology-pharmacy-specialist"
                   for row in old_pending.values())):
        raise ValueError("Recovery replay requires valid original pending identities")
    added = {key: row for key, row in prepared_tasks.items()
             if isinstance(row, dict) and row.get("finding_id") not in old_pending
             and row.get("status") == "pending"}
    if any(row.get("checked_output_id") is not None
           or row.get("checked_revision") is not None
           or row.get("status") != "pending"
           or row.get("baseline_revision") != -1
           or row.get("baseline_output_id") is not None
           or not row.get("acceptance_checks") for row in added.values()):
        raise ValueError("Recovery replay may add only unchecked current binding findings")
    # Re-run all original identity and exact-history invariants without relying
    # on a new authorization. Temporarily removing the marker does not change
    # the saved clinical ledger, generation history or independent verdicts.
    admitted_state = {key: value for key, value in state.items()
                      if key != "pharmacy_execution_recovery"}
    admitted_state["sa_revision_tasks"] = prepared_tasks
    admission = execution_recovery_plan(
        admitted_state,
        repair_commit=repair_commit, repair_sha256=repair_sha256, kind=kind,
        baseline_values=baseline_values, source_repair_requests=source_repair_requests,
        prepared_tasks=prepared_tasks)
    # Preserve all immutable history and the originally authorized budget. The
    # fresh marker is merely the checked projection of that same authorization.
    marker = {**admission["pharmacy_execution_recovery"], **recovery}
    marker["pending_task_identities"] = admission[
        "pharmacy_execution_recovery"]["pending_task_identities"]
    if (recovery.get("extra_revision_budget") != 1
            or (not consumed_physical_repair
                and recovery.get("prior_sa_revision_count")
                != (state.get("sa_revision_count", 0) or 0) + 1)):
        raise ValueError("Recovery replay cannot change the authorized generation budget")
    if marker.get("pending_task_identities") != _open_identities(
            {**baseline_values, "sa_revision_tasks": prepared_tasks}, pending=True):
        raise ValueError("Recovery replay cannot change the prepared pending projection")
    if consumed_physical_repair:
        # The original generation was already purchased. This path admits only
        # exact recovered reads and fresh mechanical evaluation of the same
        # Output; it never reopens the consumed generation budget.
        if recovery.get("consumed_by") != "node_prepare_sa_revisions":
            raise ValueError("Physical replay requires the original consumed pharmacy recovery")
        current_output_ids = {row["output_id"] for row in recovery["source_output_identities"]}
        if any(row.get("status") == "pending"
               and row.get("checked_output_id") is not None
               and row["checked_output_id"] not in current_output_ids
               for row in marker["pending_task_identities"]):
            raise ValueError("Physical replay cannot bind another pharmacy generation")
        update = {
            "pharmacy_execution_recovery": recovery,
            "sa_revision_tasks": prepared_tasks,
            "workflow_validation": baseline_values.get("workflow_validation"),
            "failure_arbitration_warning": (
                "Exact saved reads were rebound to the already-submitted pharmacy Output; "
                "no additional generation or clinical approval was granted."),
        }
        return update
    update = {
        "pharmacy_execution_recovery": recovery if consumed_physical_repair else marker,
        "sa_revision_count": state.get("sa_revision_count", 0) or 0,
        "sa_revision_tasks": prepared_tasks,
        "workflow_validation": baseline_values.get("workflow_validation"),
        "failure_arbitration_warning": (
            "The existing unused pharmacy recovery was revalidated against the current prepared "
            "findings; no additional generation or clinical approval was granted."
        ),
    }
    return update


def consume_execution_recovery(state, kind):
    """Consume a pending marker before running its authorized graph node."""
    recovery = state.get("pharmacy_execution_recovery") or {}
    if (recovery.get("status") != "pending" or recovery.get("kind") != kind
            or recovery.get("attempt") != 1 or recovery.get("max_attempts") != 1
            or recovery.get("clinical_approval") is not False):
        return {}
    if _source_identities(state) != recovery.get("source_output_identities"):
        raise ValueError("Recovered execution requires the exact authorized source Outputs")
    if kind == SUBMITTED_REVIEW_RECOVERY:
        if _awaiting_identities(state) != recovery.get("awaiting_task_identities"):
            raise ValueError("Recovered review tasks differ from the authorized exact submissions")
    if kind == PHARMACY_REVISION_RECOVERY:
        if _open_identities(state, pending=True) != recovery.get("pending_task_identities"):
            raise ValueError("Recovered revision tasks differ from the authorized current findings")
    consumed = {
        **deepcopy(recovery), "status": "consumed",
        "consumed_by": {
            SUBMITTED_REVIEW_RECOVERY: "node_submitted_revision_review",
            PHARMACY_REVISION_RECOVERY: "node_prepare_sa_revisions",
            REPORT_RECOVERY: "node_orchestrator_review",
        }[kind],
    }
    return {"pharmacy_execution_recovery": consumed}


def recovery_sha256(commit):
    """Bind admission to the reviewed commit's complete immutable tree."""
    if not _full_sha(commit):
        raise ValueError("Recovery commit must be a full Git commit SHA")
    root = Path(__file__).resolve().parents[1]
    tree = subprocess.run(
        ["git", "rev-parse", "--verify", commit + "^{tree}"], cwd=root,
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    if not _full_sha(tree):
        raise ValueError("Recovery commit did not resolve to a complete Git tree")
    return tree
