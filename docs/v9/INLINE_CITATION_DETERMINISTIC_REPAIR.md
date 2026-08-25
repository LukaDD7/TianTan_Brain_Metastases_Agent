# Inline Citation Deterministic Repair

Date: 2026-06-09

Scope: design and implementation notes for replacing full-report rewrites with
deterministic citation-only repair when inline citation audit fails.

## Problem

Set-2 batch review showed many reports with `returncode=0` and saved HTML, but
without final Gate 1/2/3 completion. The common pattern was:

1. Orchestrator generated a clinically usable report.
2. `node_inline_citation_audit` flagged high-risk fields as missing inline
   citations, or flagged an inline label as not represented in
   `claim_citations`.
3. The graph routed back to Orchestrator for a full report rewrite.
4. The same citation-form issue often remained.
5. Failure arbitration eventually reached `Override budget exhausted`, while a
   readable report was still saved.

This behavior is too expensive and too unstable for citation-format fixes:
rewriting the full report can change clinical wording even when only one field
needs a citation label.

## Adopted Pattern

The repair loop now follows a validator-and-patch pattern:

- Validator emits a structured path:
  - local field path, e.g. `systemic_therapy_recommendation`;
  - JSON Pointer path, e.g. `/systemic_therapy_recommendation`;
  - reason, e.g. `high_risk_missing_inline`;
  - source error text.
- Deterministic repair builds JSON Patch-style requests:
  - `op=replace`
  - `path=/field_name`
  - `from_value=<old field text>`
  - `value=<field text with corrected inline citation>`
- Patch node applies only the exact target field if `from_value` still matches.
- The graph re-runs inline citation audit.
- Only if deterministic patch cannot close the issue does the graph fall back to
  Orchestrator report revision.

This follows the JSON Pointer / JSON Patch design pattern:

- JSON Pointer identifies a specific value inside a JSON document.
- JSON Patch expresses operations such as replacing a value at a path.

Reference standards:

- RFC 6901: JSON Pointer (`https://www.rfc-editor.org/rfc/rfc6901`).
- RFC 6902: JSON Patch (`https://www.rfc-editor.org/rfc/rfc6902`).

The broader guardrails pattern is also consistent with validation systems that
separate deterministic programmatic fixes from LLM re-asking. Guardrails AI, for
example, distinguishes `REASK` from programmatic `FIX` and structured-data
`FILTER` style failure handling. V9 now uses deterministic `FIX` first for
citation-format defects and reserves LLM revision for unresolved cases.

## Implemented Changes

### 1. Broader Inline Citation Recognition

Inline citation audit no longer relies only on a narrow hard-coded marker list.
It now accepts labels that can be matched against structured `claim_citations`
after normalization, including patient-record and local corpus labels such as:

- `Patient record: ...`
- `Patient MRI observation ...`
- `local_cns_penetration_db ...`
- `CNS drug DB ...`
- `review_breast_bcbm`
- `review_*`
- `Drug label: ...`

This reduces false failures where the citation was present and traceable but the
audit did not recognize the display label.

### 2. Inline Audit Status Classification

Inline citation audit now classifies failures instead of treating every failure
as a semantic blocker:

- `pass`: inline citations are structurally closed.
- `patchable_format_issue`: deterministic JSON-pointer repair can be attempted.
- `semantic_review_required`: inline citation form still has unresolved issues,
  but the report JSON is readable and should continue to evidence-auditor
  semantic review.
- `fatal_structure_issue`: the report is not valid JSON or otherwise cannot be
  safely audited.

This changes the clinical review order. Non-fatal inline citation issues no
longer prevent evidence-auditor review. The evidence auditor receives the inline
audit context and is asked to distinguish cosmetic citation-display problems
from real support gaps, misleading citations, missing-SA-evidence problems, or
safety-relevant issues.

### 3. Structured Audit Errors

`node_inline_citation_audit` now records structured errors internally with:

- `path`
- `json_pointer`
- `reason`
- `message`
- optional `ref`

The plain-text errors are still preserved for human logs and prompt feedback.

### 4. Deterministic Patch Node

New graph node:

- `node_inline_citation_patch`

Behavior:

- Reads `inline_citation_patch_requests`.
- Applies only `replace` operations.
- Requires `from_value` to match the current JSON value before replacement.
- Does not change clinical synthesis, treatment options, citations, or evidence
  content outside the targeted field.
- Returns to `node_inline_citation_audit` after patching.

If deterministic patching cannot close the inline issue, the graph now routes to
`node_evidence_audit` for semantic support review instead of immediately
rewriting the full report. Full Orchestrator rewrite is reserved for fatal
structure issues or downstream semantic/gate failures.

### 5. Batch Completion Status

`scripts/run_field_packet_batch.py` now records `completion_status` in each
summary entry:

- `gates_passed`
- `completed_with_warnings`
- `citation_audit_budget_exhausted_saved`
- `saved_no_completion_banner`
- `returncode_zero_without_report`
- `failed_or_incomplete`

This prevents `returncode=0` from being mistaken for a fully gate-passed report.

When `--resume` is used, the batch runner skips only cases whose latest summary
entry has a saved/completed report status:

- `gates_passed`
- `completed_with_warnings`
- `citation_audit_budget_exhausted_saved`
- `saved_no_completion_banner`

Older summaries are backfilled from their saved log files when possible. A bare
`returncode=0` without report-save confirmation is no longer enough to skip a
case.

### 6. Radiation Necrosis Risk-Score Cleanup

The existing cleanup for unsupported radiation necrosis risk scores now also
handles Chinese categorical wording such as `中等风险`, not only numeric score
phrases.

### 7. HTML/JSON Research Status Disclosure

The graph now writes deterministic `report_metadata` into `report.json` before
rendering. `report.html` displays the same metadata as a top status banner:

- `completion_status`
- Gate 1/2/3 pass state
- inline citation audit state
- inline patch count
- Gate 1 soft warnings
- unresolved warning reasons

This makes research-review packages explicit: a report can be readable and worth
clinical feedback even when it is not a clean production-style pass.

### 8. Support-Role Boundary Warnings

Deterministic code now detects a narrow but important citation-role pattern:
high-risk recommendation text whose visible citations are only patient-record
facts, drug labels, or CNS penetration context. This is not a hard failure. The
warning is passed to the evidence-auditor and Gate 1 soft-warning channel so the
semantic reviewer can decide whether guideline/literature/indication support is
actually required.

## Trade-Offs

Advantages:

- Lower token cost than full Orchestrator rewrites.
- Less clinical content drift.
- More transparent failure localization.
- Easier to test: a JSON path and replacement value are deterministic.
- Preserves research-review usability by saving reports while accurately
  classifying their completion status.

Limitations:

- First implementation is field-level, not sentence-level. It appends or
  replaces citation labels in a target field rather than doing deep sentence
  parsing.
- It only repairs citation-format failures where a verified structured citation
  already exists.
- If the real problem is missing evidence, incorrect clinical context, or
  unsupported therapy, deterministic patch should not hide it; those cases still
  need SA/Orchestrator revision after evidence-auditor semantic review.
- Support-role boundary warnings are intentionally conservative and soft. They
  do not prove a report is wrong; they only prevent context-only citations from
  silently looking like full treatment support.

## Routing Summary

Current routing:

```text
node_citation_verify
  -> node_inline_citation_audit
      pass -> node_evidence_audit
      patchable_format_issue -> node_inline_citation_patch -> node_inline_citation_audit
      semantic_review_required -> node_evidence_audit
      fatal_structure_issue -> node_orchestrator_review / failure_arbitration
```

Gate 1 records unresolved non-fatal inline citation problems as soft warnings
after evidence-auditor review. This keeps the report available for research
review while making the unresolved citation state explicit.

## Future Direction

Potential next refinements:

- Sentence-level patching by splitting fields into Chinese/English clinical
  sentences and adding the citation after the relevant sentence.
- Add `test` operations before `replace` if a standalone JSON Patch executor is
  introduced.
- Extend `AuditorOutput` with explicit inline-citation issue classification, for
  example `cosmetic_format_only`, `support_gap`, `wrong_or_misleading_citation`,
  `needs_sa_evidence`, and `safety_relevant`.
- Add deterministic routing from auditor-classified evidence/source problems to
  targeted SA revision.
- Preserve the structured patch log in session trace metadata without adding it
  to clinician-facing report content.
