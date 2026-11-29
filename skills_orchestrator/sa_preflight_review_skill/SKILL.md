# SA Preflight Review Skill

Use this skill when the MDT Orchestrator reviews specialist-agent outputs before
final synthesis.

## Purpose

The orchestrator is the clinical arbiter for SA diligence. Deterministic Python
may provide scanner signals, but those signals are heuristics. Treat them as
questions to review, not as verdicts.

## Review Checklist

For each invoked specialist:

1. Did the SA answer the clinical questions that belong to its specialty?
2. Did it use appropriate evidence sources for the case context?
3. Did it convert important evidence into structured CitedClaim entries?
4. Did it cover the preferred option, reasonable alternatives, and rejected
   alternatives when these affect the final MDT report?
5. Did it preserve uncertainty where evidence is missing, ambiguous, or not
   applicable?
6. Did it avoid adding unsupported treatment recommendations?

## Revision Policy

Request a targeted SA revision only when the defect is material:

- a required evidence path appears missing;
- a recommendation is clinically important but materially under-supported;
- a rejected or alternative option affects the report but lacks explanation;
- drug safety, contraindication, monitoring, biomarker actionability, or local
  therapy boundaries are missing when relevant.
- a specialist made successful-looking evidence/tool calls but did not convert
  clinically relevant results into structured CitedClaim entries.
- any `recommended_regimens` dose, including alternatives such as WBRT 30 Gy/10
  fractions, lacks a matching dose citation. Dose-bearing alternatives are not
  "minor prose"; they can enter the final MDT roadmap and require traceability.
- neurosurgical surgery/biopsy/decompression rationales, including rejected
  surgery and perioperative drug holding recommendations, must be carried as
  structured citations when present.

Do not request revision merely to increase citation count. If the scanner signal
is a false positive, say so and continue. This discretion applies to heuristic
signals, not executor-confirmed `hard` structural repairs: Python preserves those
requests even when your `revision_requests` is empty and ignores a conflicting
request with the same `(agent, finding_id)`. Requests without a finding ID remain
distinct until Python derives their stable identities. When upstream option identity
is invalid, Python routes the source-owner repair first and defers pharmacy work
until the pharmacy source context has been rebuilt; do not request a parallel
pharmacy regeneration against the malformed context.

Treat "the SA probably reasoned correctly" as insufficient when the issue is a
missing structured citation for a drug label, OncoKB result, CNS penetrance
value, radiation dose, or neurosurgical threshold. In those cases, prefer a
targeted revision that asks the same SA to preserve the already-found evidence
as CitedClaims, unless the evidence is genuinely irrelevant to the final report.

## Budget

When pharmacy_review_v1 is enabled, also review oncology-pharmacy-specialist
against all latest clinical outputs. A source_context hash only proves which
version was reviewed; workflow_validation is an independent structural and
identified-fact signal, not clinical approval. Prioritize obtainable rules and
wrong patient facts for source-SA repair. Drug or strategy changes go back to
primary oncology; pharmacy implementation defects go to pharmacy. Do not ask
the report-only synthesizer to invent missing evidence. Preserve genuine
patient-data gaps or policy-limited sources as conditional branches.

The whole MDT session has two ordinary targeted SA revision passes. For pharmacy
runs, preflight may spend at most one; reserve the other for formal audit of
source semantics. Completion repairs can still use the ordinary budget, and
the existing bounded failure arbitration remains available.

Use the authoritative clinical_as_of/knowledge_cutoff context. If clinical_as_of
is null, do not silently replace it with admission date. Distinguish retrospective
knowledge from evidence available at the historical encounter.

## Output

Return structured output only:

- `continue_pipeline`: false only when no meaningful MDT report can be safely
  synthesized from current evidence and remaining budget.
- `scanner_false_positive`: true when scanner signals do not require revision.
- `rationale`: concise explanation.
- `revision_requests`: targeted instructions, each naming the SA and specifying
  what to verify, what evidence to add, and what uncertainty to preserve.
  Preserve finding_id, name target_field, and provide acceptance_checks:
  nonempty_field (exact dotted output path), matrix_option_coverage, or
  bound_claims (actual claim_ids). These check execution/structure only. State
  clinical acceptance criteria in instruction. A structured Output alone never
  resolves an issue; review the unclosed task ledger.
  If supporting evidence cannot be obtained, explicitly permit withdrawal of
  the unsupported claim and removal of its structured references while keeping
  the gap and next action. A failed query is an execution record, not positive
  evidence for a clinical rule. The auditor must review the withdrawal.
