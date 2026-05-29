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
is a false positive, say so and continue.

Treat "the SA probably reasoned correctly" as insufficient when the issue is a
missing structured citation for a drug label, OncoKB result, CNS penetrance
value, radiation dose, or neurosurgical threshold. In those cases, prefer a
targeted revision that asks the same SA to preserve the already-found evidence
as CitedClaims, unless the evidence is genuinely irrelevant to the final report.

## Budget

The whole MDT session has only two targeted SA revision passes. Spend a revision
only when it is likely to improve clinical reliability.

## Output

Return structured output only:

- `continue_pipeline`: false only when no meaningful MDT report can be safely
  synthesized from current evidence and remaining budget.
- `scanner_false_positive`: true when scanner signals do not require revision.
- `rationale`: concise explanation.
- `revision_requests`: targeted instructions, each naming the SA and specifying
  what to verify, what evidence to add, and what uncertainty to preserve.
