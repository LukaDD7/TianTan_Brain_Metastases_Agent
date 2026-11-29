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
failed citation, evidence-level, support-consistency, or structure checks, subject to the
Capability-Aware Repair limits below.

Prefer SA revision when the missing information belongs to one specialist and a
targeted instruction can realistically repair it.

Prefer stop when the patient record, SA output, or safety state is too degraded
to synthesize a clinically useful report, or when a critical safety violation
cannot be corrected within the remaining override budget.

## Capability-Aware Repair

A repair must be executable by the selected owner without creating another safety violation.
`revise_report` can change report prose, treatment options/actions and contract-permitted claim
wording using existing SA evidence. Python and the source SA own `source_core_summary`,
`citation_type`, `claim_type`, `verified`, replay metadata and source identity. A report rewrite
cannot repair those fields or convert source `evidence_level=unknown` to `N/A`.

If patient-record traceability requires a different source quotation or source evidence
classification, choose `revise_sa` when source generation is executable. Under a stable pharmacy
freeze, choose `stop` for that source-owned repair. After source-repair budget exhaustion, a
persistent pending/unresolved source task is not warning-admissible because it would retrigger the
same exhausted stage; do not purchase an unclosable `revise_report` or a warning route that cannot
close it.

Missing drug labels, investigator brochures, institutional approvals or patient data cannot be
obtained by wording alone. Preserve the affected treatment as non-executable or paused with its
explicit prerequisite. Never invent evidence or convert uncertainty into a higher evidence level.

For symptomatic brain metastases with severe edema, ventricular compression/midline shift or focal
neurological deficits, routine reassessment in 2-4 weeks is not a safe repair. Require current
urgent radiation-oncology and neurosurgical assessment, an antiedema plan and timely local therapy
or a specifically justified exception. If SA outputs contain no antiedema regimen or local
procedure, use `revise_sa` for the missing source plan when executable; otherwise preserve current
urgent assessment and an explicit execution prerequisite, and choose `stop` or a safe warning-based
route under the freeze rules rather than inventing a dose/procedure or purchasing report-only repair.
Future escalation thresholds cannot replace that assessment.
Do not retain an unsupported claim merely to preserve a claim/REF ID when withdrawal is necessary.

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
