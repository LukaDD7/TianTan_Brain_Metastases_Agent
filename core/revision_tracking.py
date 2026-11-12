"""Execution checks for repair tasks; clinical closure belongs to the auditor."""
from copy import deepcopy

from core.clinical_output_admission import valid_clinical_output
from core.evidence_receipts import digest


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
    'read_truncated_passage_then_cite_read_handle':
        'The cited search hit is a truncated preview, not the full passage; read the full passage '
        'with fetch_evidence_receipt before citing it.',
    'claim_handle_owned_by_another_specialist':
        'The cited evidence handle belongs to another specialist\'s execution scope; re-execute '
        'or read the evidence within this specialist\'s own scope.',
    'parent_receipt_has_no_successful_evidence':
        'The read receipt\'s parent tool call did not return successful evidence; the underlying '
        'query must be re-executed successfully before reading and citing it.',
    'unknown_or_ambiguous_run_handle':
        'The cited run/owner handle does not resolve to exactly one receipt in this run; cite the '
        'receipt\'s exact handle from list_run_receipts instead.',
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
        'The cited label section was read only up to the current window; the remaining section '
        'text (continuation_offset onward) is unread. Continue reading the same source selector '
        'until continuation_offset is null before citing the section, or narrow the claim to the '
        'actually read window.',
}


def open_tasks(ledger, owner=None):
    return [deepcopy(row) for row in (ledger or {}).values()
            if row.get("status") not in {"resolved", "blocked"}
            and (owner is None or row.get("owner") == owner)]


def prepare_tasks(state, latest):
    ledger = deepcopy(state.get("sa_revision_tasks") or {})
    records = {r["agent"]: r for r in latest}
    requests = state.get("sa_revision_requests") or []
    agents = {r.get("agent") for r in requests}
    additions = list(requests)
    # An aggregate pharmacy envelope authorizes one new revision of its current
    # unresolved members. Without this expansion, an already reviewed task stays
    # bound to its rejected generation and never receives the later Output for
    # exact independent review. Awaiting submissions, resolved and blocked tasks
    # retain their existing state and exact identities.
    for req in requests:
        if req.get("finding_id") != "pharmacy_current_findings":
            continue
        for task in open_tasks(ledger, req.get("agent")):
            if task.get("status") != "unresolved":
                continue
            additions.append({
                "agent": task["owner"], "finding_id": task["finding_id"],
                "reason": task.get("description"),
                "instruction": task.get("required_action") or task.get("description"),
                "target_field": task.get("target_field") or "",
                "acceptance_checks": task.get("acceptance_checks") or [],
                "description": task.get("description"),
            })
    for record in latest:
        if record.get("agent") in agents:
            for row in record.get("binding_findings", []):
                explanation = _BINDING_REASONS.get(row["reason"], row["reason"])
                additions.append({"agent": record["agent"], "finding_id": "binding_" + row["claim_id"],
                                  "reason": row["reason"], "instruction": row["recovery"] + " Source handle: " + str(row.get("source_handle")),
                                  "description": explanation, "evaluate_current": True,
                                  "target_field": row["claim_id"], "acceptance_checks": [
                                      {"kind": "bound_claims", "path": "", "claim_ids": [row["claim_id"]]}]})
    # A current workflow finding is a new observation, not a second execution
    # trigger. Include it whenever the agent is already being revised, or when
    # this owner has an existing open task (receipt recovery/reuse path).
    agents.update(task.get("owner") for task in open_tasks(ledger))
    for row in (state.get("workflow_validation") or {}).get("findings", []):
        if row.get("owner") in agents:
            additions.append({**row, "agent": row["owner"], "reason": row["description"],
                              "instruction": row["repair_instruction"], "target_field": row["location"],
                              "evaluate_current": bool(row.get("evaluate_current"))})
    # Normalize only known legacy derivations. This runs even when there is no
    # new execution request, so an old checkpoint cannot bypass the migration.
    ledger.pop("oncology-pharmacy-specialist:pharmacy_current_findings", None)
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
        if prior.get("status") == "resolved":
            # A saved workflow snapshot can replay the finding that created an
            # already closed task. Clinical closure is terminal for this task
            # identity; a genuinely new defect must have its own finding ID.
            continue
        # Existing target identity is authoritative. Older ledgers left it
        # empty; never infer an output-wide matrix scope from an empty target
        # when the finding belongs to a specific claim/fact/obligation.
        target = prior.get("target_field") or req.get("target_field") or req.get("location") or ""
        if owner == "oncology-pharmacy-specialist" and target == "evidence_support_matrix":
            target = "pharmacy_assessment.evidence_support_matrix"
        checks = deepcopy(req.get("acceptance_checks") or [])
        record = records.get(owner, {})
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
                       "status": "pending", "baseline_output_id": baseline_output_id,
                       "baseline_revision": baseline_revision,
                       "attempts": prior.get("attempts", 0)}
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


def evaluate_tasks(ledger, latest):
    """A new valid Output is a submission, never proof of a clinical repair.

    The auditor is the only authority that can reopen an admitted limitation.
    A later Output evaluates only the revision submitted after that review;
    replaying the already reviewed Output must not undo a blocked/resolved state.
    """
    result = deepcopy(ledger or {})
    records = {r["agent"]: r for r in latest}
    for task in result.values():
        record = records.get(task["owner"], {})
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
        if not valid_clinical_output(record):
            output = {}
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
                claims = {c.get("claim_id"): c for name, rows in output.items()
                          if name.endswith("_citations") and isinstance(rows, list)
                          for c in rows if isinstance(c, dict)}
                failed_ids = {f.get("claim_id") for f in record.get("binding_findings", [])}
                for cid in check.get("claim_ids", []):
                    if cid not in claims and not _references_id(output, cid):
                        withdrawn.append(cid)
                    elif cid not in claims or not claims[cid].get("evidence_handle") or cid in failed_ids:
                        failures.append("Claim lacks a valid executed read/source binding: " + cid)
            else:
                failures.append("Unknown acceptance check: " + str(kind))
        task.update(status="unresolved" if failures else "awaiting_clinical_review",
                    mechanical_failures=failures, checked_output_id=record.get("output_id"),
                    withdrawn_claim_ids=sorted(set(withdrawn)),
                    checked_revision=record.get("source_revision"), attempts=task.get("attempts", 0) + 1)
    return result


def apply_audit_resolutions(ledger, resolutions):
    result = deepcopy(ledger or {})
    for resolution in resolutions or []:
        key = str(resolution.get("owner")) + ":" + str(resolution.get("finding_id"))
        task = result.get(key)
        if not task or not resolution.get("rationale"):
            continue
        status = resolution.get("status")
        if status == "resolved" and task.get("status") != "awaiting_clinical_review":
            continue
        if status in {"resolved", "unresolved", "blocked"}:
            review = {**deepcopy(resolution), "checked_output_id": task.get("checked_output_id"),
                      "checked_revision": task.get("checked_revision")}
            task.update(status=status, clinical_review=review)
    return result


def source_repair_requests(findings, citations, latest):
    """Route only unambiguous, unchanged source claims to their source owner."""
    from schemas.pharmacy import ClinicalAuditFinding
    source_claims = {
        (r.get("agent"), c.get("claim_id")): c for r in latest
        if valid_clinical_output(r)
        for name, values in r["output"].items()
        if name.endswith("_citations") and isinstance(values, list)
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
