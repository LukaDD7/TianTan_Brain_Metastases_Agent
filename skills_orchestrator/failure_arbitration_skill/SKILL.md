# Failure Arbitration Skill

Use this skill when the MDT Orchestrator reviews a workflow failure after the
normal deterministic retry budget has been exhausted.

## Authority

The orchestrator has the highest clinical workflow authority at this point. The
code reports the failure state and enforces a small override budget to prevent
infinite loops, but the orchestrator decides whether to continue, revise, or
stop.

## Decision Options

Choose exactly one action:

- `continue_with_warnings`: proceed only if a clinically useful report can still
  be produced with explicit limitations.
- `revise_report`: spend one override report rewrite when the defect is mostly
  synthesis, citation wording, formatting, or report structure.
- `revise_sa`: spend one override SA revision when a specific specialist must
  repair missing evidence or incomplete structured output.
- `stop`: end the workflow when continuing would produce an unsafe or
  meaningless MDT report.

## Review Criteria

Prefer continuation with warnings when the defect is non-critical and the report
can clearly disclose limitations.

Prefer report revision when the SA evidence is adequate but the final report
failed citation, evidence-level, support-consistency, or structure checks.

Prefer SA revision when the missing information belongs to one specialist and a
targeted instruction can realistically repair it.

Prefer stop when the patient record, SA output, or safety state is too degraded
to synthesize a clinically useful report, or when a critical safety violation
cannot be corrected within the remaining override budget.

## Budget

Normal retry budgets are exhausted when this skill is used. The system provides
only one override arbitration action per failure stage to prevent infinite loops
and runaway cost. A stale upstream failure does not consume a later report gate's
budget. Open source-repair and evidence-handoff tasks remain visible and are not
cancelled by continuing with warnings. `awaiting_clinical_review` is a submission,
not a new unresolved defect: the auditor must return an explicit resolution for
it. `blocked` means a persistent, disclosed clinical limitation; it must remain
visible in warnings, but cannot be recycled into another automatic SA revision.
A newly submitted revision must be checked and reviewed again before closure.

## Output

Return structured output only:

- `failure_stage`
- `action`
- `rationale`
- `warning_disclosure`
- `report_revision_instruction`
- `revision_requests`
