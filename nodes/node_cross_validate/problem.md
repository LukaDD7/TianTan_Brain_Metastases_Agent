# Gate 1 — Problem

## Problem Statement

After all 5 SubAgent Specialists (SA) complete their independent analyses,
their outputs must be validated for **lateral (cross-agent) consistency**
before any statistical agreement measure is calculated or a debate is
triggered.  Inconsistencies — such as one SA recommending emergency surgery
while another recommends upfront whole-brain radiation — represent protocol
violations that must be surfaced deterministically, not inferred
probabilistically.

`node_cross_validate` applies 5 deterministic Consistency Rules (CR-001
through CR-005) across the SA output dictionary to produce an exact list of
violations.  It answers the question:

> "Are the 5 SA outputs logically compatible with each other, without any
> LLM interpretation?"

## CR Rules Covered

| Rule  | Name                             | Agents Involved                                      | Trigger |
|-------|----------------------------------|------------------------------------------------------|---------|
| CR-001 | lesion_count_consistency        | imaging-specialist vs all others                    | Imaging reports a lesion count that conflicts with other agents' descriptions |
| CR-002 | surgery_radiation_mutual_exclusion | neurosurgery-specialist + radiation-oncology-specialist | Neurosurgery marks `surgical_urgency="emergency"` while radiation recommends upfront WBRT or Hippocampal-sparing WBRT |
| CR-003 | treatment_line_consistency      | primary-oncology-specialist, neurosurgery-specialist, radiation-oncology-specialist | Treatment line declared by oncology conflicts with language or KDP urgency votes in other agents |
| CR-004 | mutation_drug_alignment         | molecular-pathology-specialist + primary-oncology-specialist | OncoKB R1/R2 resistance level detected, but oncology recommends a drug in the resistant class (e.g. KRAS variant + anti-EGFR) |
| CR-005 | emergency_response              | imaging-specialist + neurosurgery-specialist         | Imaging reports midline shift or moderate/severe mass effect, but neurosurgery does not classify as emergency or elective |

## Anti-Goals

- **NO LLM calls** — every rule is a deterministic Python function.  This
  node must never invoke any model, API, or embedding service.
- **NOT a probabilistic measure** — quantitative inter-rater agreement
  (Kendall's W, pairwise kappa) is computed separately by
  `node_conflict_calculate`.  This node only performs binary rule checks.
- **NOT a comprehensive clinical audit** — citation accuracy, evidence
  grading, and reference traceability are handled by `node_evidence_audit`.
- Does not replace or duplicate the Auditor's vertical (within-agent)
  consistency checks.

## Invariants

1. **Deterministic**: given the same `sa_outputs` list, the violation set is
   always identical.  There is no sampling, randomness, or model temperature
   involved.
2. **Binary results per rule**: each CR rule either passes or fails — there
   is no partial credit or confidence score.
3. **Zero side effects**: this node reads `state["sa_outputs"]` and writes
   `conflicts_detected`, `conflict_records`, and appends to `messages`.  It
   touches no files, no network, no global state.
4. **Fail-open for missing data**: if a required agent output is absent,
   rules that depend on it return `(True, "No data to validate")` and are
   counted as passed rather than failing with an error.
